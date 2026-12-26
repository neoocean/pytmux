"""Claude 연동 서버 로직(토큰 리밋 자동재개·프롬프트 단위 클리어·auto-doc-clear·
권한모드 자동전환/구동)을 모은 믹스인 — **claude-code 플러그인** 소속.

`server.Server` 의 **정적 베이스**다 — 코어 `server.py` 가 이 모듈을 이름으로 import 한다
(pytmux-803 S04. 종전에는 레지스트리 `server_mixins()` 로 런타임에 합성했다).

무게: 이 모듈은 `pytmuxlib.model`/`claude` 등 **서버측** 코드를 import 하므로
플러그인 `__init__` 에서 module-top 으로 읽지 않는다(클라이언트도 features.import_all() 를 부르지만
서버 코드를 끌어오지 않게) — 읽는 것은 `server.py` 하나다.

`ServerClaudeMixin` 의 메서드는 Server 인스턴스(self)에서만 동작하며 self.* 상태와
다른 Server 메서드(`_all_panes`/`_save_opts` 등)를 그대로 참조한다(동작 불변)."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
import os
import threading
import time

import subprocess

from pytmuxlib import proc, pty_backend
# (토큰 회계 `tokens` · 토큰 DB `usagedb`·`usagelog` 는 pytmux-885(토큰 은퇴 B6)에서 걷었다 —
#  서버는 토큰을 세지 않고 DB 를 열지 않는다. 디스크에 남은 DB 파일은 건드리지 않는다.)
from . import fullscreen, transcript
from . import promptblocks, turns
from .claude import (claude_account, claude_account_full,
                     claude_busy_signal, claude_feedback_prompt,
                     fmt_unknown_update,
                     claude_input_box, claude_input_map,
                     claude_auto_yes_ready, claude_box_holds_cursor,
                     claude_select_panel,
                     claude_managed_settings_yes,
                     claude_model_badge, claude_model_from_id, ctx_tokens_text,
                     claude_prompt, claude_prompt_marks, claude_perm_mode,
                     claude_interrupted, claude_running_tokens, claude_state,
                     claude_usage, claude_welcome)
from pytmuxlib.model import Pane, Session
from pytmuxlib.protocol import FLUSH_HZ



# 권한모드 자동 오토모드 전환(§10): 한 번 idle 진입 후 auto 에 도달하지 못해도 이
# 횟수까지만 shift+tab 을 보낸다(footer 순환 순서가 고정이 아닐 수 있어 폐루프지만,
# 오검출 시 무한 순환을 막는 가드). cycle default→accept→plan→auto(4모드)를 다 돌아
# auto 유무를 확인하고(미존재면 acceptEdits 폴백) 정착할 때까지 덮을 만큼 넉넉히.
_CAM_MAX = 8


def screen_text(screen) -> str:
    """pyte 스크린을 줄바꿈 결합한 평문으로 — `"\\n".join(screen.display)` 의 경량
    대체(perf #11). `screen.display` 는 셀마다 `wcwidth()` 를 호출(폭 보정)하지만,
    이 텍스트는 claude.py 의 정규식 8~10개 입력으로만 쓰여 폭 보정이 무의미하다.
    pyte 는 와이드문자 연속셀을 `data==""` 로 저장하므로 셀 data 를 그대로 join 하면
    display 와 **셀 단위 동일**한 결과가 나오며(연속셀은 빈 문자열이라 자연 스킵),
    wcwidth 호출이 사라져 ~2.6× 빠르다(80×24 측정 267µs→101µs). busy Claude 패널은
    매 프레임 변경돼 30Hz 로 도는 핫패스다."""
    buf = screen.buffer
    cols = range(screen.columns)
    return "\n".join(
        "".join(buf[y][x].data for x in cols) for y in range(screen.lines))


def _live_screen_text(pane) -> str:
    """스크롤 위치와 무관한 라이브 화면. 클릭존도 맨 아래에서는 같은 글을 읽는다."""
    screen = pane.screen
    if not hasattr(pane, "_feed_seq"):
        return screen_text(screen)
    key = (screen, pane._feed_seq, screen.columns, screen.lines, pane.alt_active)
    cached = getattr(pane, "_claude_text_cache", None)
    if cached is None or cached[0] != key:
        cached = pane._claude_text_cache = (key, screen_text(screen))
    return cached[1]


def screen_input_map(screen, *, reverse_cursor=False):
    """서버 화면 모델(`p.screen` — `_claude_composer_text` 가 읽는 것과 같은 격자)에서
    `claude_input_map` 을 돌린다(pytmux-852). 미래의 프롬프트 직접 편집 엔진이 서버에
    살기 때문에(검토 `pytmux/claude-prompt-inline-edit-feasibility-2026-12-09` §5.1) 그 엔진의
    입구다.

    - 행은 **셀 객체**(`screen.buffer[y][x]`)로 넘긴다 — 폭 2 글자의 연속 칸(`""`)이 격자에서
      곧장 오므로 열이 정확하고, `reverse_cursor` 가 볼 `.reverse` 도 함께 간다.
    - `wrap` 은 화면 줄의 soft-wrap 태그(`.wrapped` + 마지막 칸이 아직 참 — `model.render`
      와 같은 판정)를 그대로 준다 — 「다음 줄로 넘어가는 줄」이고 `claude_input_map` 의
      규약도 그것이다.
    - 커서가 숨김(DECTCEM off)이면 열을 안 준다 — 행은 앵커로만 쓰고 인덱스는 `cursor_off`.
      숨긴 커서의 자리가 입력 위치라는 근거가 없다."""
    cols, n = screen.columns, screen.lines
    buf = screen.buffer
    rows = [[buf[y][x] for x in range(cols)] for y in range(n)]
    cur = screen.cursor
    xy = (None if cur.hidden else cur.x, cur.y)
    return claude_input_map(rows, screen_wrap_rows(screen), xy,
                            reverse_cursor=reverse_cursor)


def screen_wrap_rows(screen) -> list:
    """화면 줄 중 자동 줄바꿈으로 **다음 줄로 넘어가는** 줄의 인덱스 — `model.render` 의
    `_last_wrap` 과 같은 판정(태그 + 마지막 칸이 아직 참)이고, 입력박스 파서의 `wrap`
    규약 그대로다(pytmux-852)."""
    buf, last = screen.buffer, screen.columns - 1
    return [y for y in range(screen.lines - 1)
            if getattr(buf[y], "wrapped", False) and buf[y][last].data != " "]


# 처음 본 시각은 1번째 관측이다. 기존 30Hz 기준 N번째까지는 (N-1) 간격이다.
# 상태 지문에 남는 값도 같은 단위로 환산하되, 호출 수를 더하지 않는다.
_BACKGROUND_SCAN_SEC = 0.1


def _elapsed_frames(since, now):
    return 1 + int((now - since) * FLUSH_HZ + 1e-7)


def _watched_tabs(server, sess, win):
    # serverio의 화면 송신과 같은 기준이다. 원격을 보는 클라는 로컬 활성 창을
    # 받지 않는다. 미리보기 구독은 연결마다 따로 있고 활성 창과 독립이다.
    local = False
    previews = set()
    attached = False
    for client in getattr(server, "clients", ()):
        if client.session is sess:
            attached = True
            if not client.remote_view:
                local = True
            if client.preview_wid is not None:
                previews.add(client.preview_wid)
    # flush는 클라가 없는 세션을 건너뛴다. 직접 호출에는 전달받은 창을 쓴다.
    return (win if local or not attached else None), previews


# 한두 번의 footer 깜빡임이 헤더 예약과 PTY 크기를 흔들지 않도록 해제만 늦춘다.
_HDR_CLAUDE_MISS = 30

# 모델 배지 디바운스(2026-06-22): claude_model(txt) 는 화면 **아무 위치**의 모델명
# 토큰(opus/sonnet/haiku…)을 잡으므로, opus 세션 중 화면에 haiku 가 일시 등장하면
# (Haiku 서브에이전트/Task 실행 표시·출력 텍스트의 'haiku' 언급·/model 메뉴 잔상)
# 배지가 잠깐 haiku 로 튀었다가 탭 전환 시 정정되던 오탐이 있었다. 첫 확정은 즉시,
# 그 뒤 모델 *변경*은 같은 새 값이 이만큼 연속 관측될 때만 반영해 한두 프레임
# 깜빡임(서브에이전트 전환)을 흡수한다(_HDR_CLAUDE_MISS 디바운스와 동형).
_MODEL_DEBOUNCE = 3

# §3.7 포맷 미인식 가시화: Claude 가 실행 중(fg 명령에 'claude')인데 화면 파서가
# 상태를 못 읽는 상태가 _FMT_UNKNOWN_SEC 초 지속되면 "포맷 미인식" 경고를 세운다.
# fg 검사(ps)는 비싸므로 인식 실패 패널에 한해 _FMT_CHECK_INTERVAL 초 간격으로만 한다.
_FMT_CHECK_INTERVAL = 5.0
# 일시적 추적 불가(스크롤·ssh 단말 조각화·짧은 미인식 깜빡임)에 경고가 바로 뜨지
# 않게 지속 요건을 넉넉히 둔다 — 진짜 포맷 변경(추적 영구 중단)만 가시화(요청 2026-06-18).
_FMT_UNKNOWN_SEC = 60.0
# 경고 문구(상태줄 경고 세그먼트로 표시 — _claude_warn 재사용). 아이콘은 각 warn 문자열이
# 직접 갖는다(렌더는 비부가) — 장기턴·반복·미인식 모두 ⚠(노란 세모로 통일).
_FMT_UNKNOWN_MSG = "⚠ Claude 포맷 미인식 — 추적 중단(버전 업데이트?)"
# 포맷 미인식 1회 진단 로그에 남길 화면 footer tail(최하단 비어있지 않은 줄) 범위.
# 다음에 Claude footer 형식이 또 바뀌면 error.log 만으로 새 형식을 보고 claude.py
# _IDLE_ANCHORS 를 갱신하기 위함. 화면 전체가 아닌 tail 만(노출/스팸 가드).
_FMT_LOG_TAIL_LINES = 6
_FMT_LOG_TAIL_COLS = 160


# 비활성 탭 Claude 완료 알림(#22) 플리커 방지(§10 #18): busy→idle 후 idle 이 연속
# 이만큼의 스캔 프레임 동안 안정돼야 "완료"로 친다. raw busy↔idle 깜빡임(footer 가
# 한 프레임 안 잡혀 idle 로 보였다 다시 busy)에 done 이 잘못 서서 탭이 잠깐 녹색이
# 되는 것을 막는다. 30Hz flush 기준 ~0.1초 — 진짜 완료 알림 지연은 미미하다.
_DONE_IDLE_FRAMES = 3
# §10-I Claude 화면 깨짐 자동 완화의 디바운스 간격(초). busy→idle 완료 경계마다 무조건
# redraw(SIGWINCH→전체 repaint) 하면 멀쩡한 정상 턴까지 한 프레임 번쩍여 깨짐보다 더
# 거슬리므로, 마지막 자동 redraw 후 최소 이만큼 지나야 다시 유발한다(flicker·_send_full
# 비용 억제). 근본원인(pyte SU/SD 미구현)은 p4 61614 로 별도 해결됐고, 이 완화는 그 외
# 미구현 시퀀스로 인한 발산의 바닥 안전망이라 보수적으로(드물게) 둔다.
_AUTO_REDRAW_DEBOUNCE_SEC = 10.0
# 트랜스크립트 경로 캐시. _XC_RESOLVE_FRAMES = 패널→jsonl 경로 재해석 간격(조회 단위) —
# lsof/ps 가 비싸 한 번 잡은 경로를 이만큼 조회 동안 캐시한다(재기동 시 경로 변경만
# 재해석). 경로는 프롬프트 앵커(`_xc_refresh_prompt_anchors`)·GUI 트랜스크립트 꼬리
# (`claude_tail`)·새 세션 판정(`_xc_session_looks_new`)이 함께 쓴다. (토큰 회계용
# 증분 적재 `_XC_TAIL_FRAMES`·`_xc_tail_pane` 은 pytmux-885 에서 걷었다.)
_XC_RESOLVE_FRAMES = 60
_XC_ANCHOR_INTERVAL = 0.5
# (pytmux-525: auto-launch 의 `/rc` 자동 주입과 그 부속 — 관리 메뉴 자동 Esc·조직 정책
#  래치·`_RC_CONFIRM_FRAMES` — 은 걷었다. CLI 2.1.284 부터 대화형 세션은 권한모드 설정이
#  없으면 auto 로 시작하고, 원격 제어 자동 연결은 `remoteControlAtStartup` 이 한다.
#  세션 피드백 배너에도 키를 안 넣는다 — 그 규율은 `test_feedback_prompt_no_key_injection`.)
# 조직 관리 설정 승인 화면("Managed settings require approval")의 기본선택 확정 키
# = Enter(요청 2026-07-24). 조직 계정으로 `claude` 를 띄우면 부팅이 이 화면에서 멈춰
# 사람이 매번 "1. Yes, I trust these settings" 를 고르는 것 외에 선택지가 없다 —
# 화면에 **이미 선택돼 있는** 그 항목을 Enter 로 확정해 통과시킨다(선택을 바꾸는 키는
# 보내지 않는다). 그림자 /usage 프로브가 2026-07-15 부터 쓰던 처리를 사용자 패널로
# 넓힌 것으로, 판정(claude_managed_settings_yes)과 안전 게이트(SEC-1: ❯ 셀렉터가
# 'Yes…' 줄에 있을 때만)를 그대로 공유한다. _managed_ok_active 로 화면 인스턴스당
# 딱 한 번만 쏜다 — 두 번째 Enter 는 승인 뒤 뜬 Claude 컴포저에 빈 프롬프트를
# 제출하는 꼴이라(재주입 금지) /rc 메뉴 Esc 와 같은 디바운스 규율을 따른다.
_MANAGED_SETTINGS_ACCEPT_KEY = b"\r"
# auto mode 패널의 권한 확인(yes/no) 자동 «예» 확정 키(pytmux-475). 위 관리설정
# 승인과 **같은 규율·같은 키**다 — 화면에 이미 선택돼 있는 맨 `Yes` 를 Enter 로
# 확정할 뿐, 선택을 옮기는 키는 안 보낸다. _auto_yes_active 로 상자 인스턴스당 딱
# 한 번(재주입은 확정 뒤 컴포저에 빈 프롬프트를 제출한다).
_AUTO_YES_ACCEPT_KEY = b"\r"



class _ScanFrame:
    """`_scan_claude` 의 **한 패널·한 프레임** 스코프 상태(로드맵 #1 분할).

    phase 들이 주고받는 값만 담는다 — `txt`(그 프레임 화면 텍스트)·`old_cl`/`new_cl`
    (직전/현재 Claude 상태)·`old_hdr`(디바운스된 헤더 플래그의 갱신 **전** 값,
    거짓 종료 판별용)·`swap`(연속 busy 중 다음 응답이 시작됐다 → 프롬프트 승격이 응답
    경계로 읽음 · `_scan_response_swap` 이 세운다)·`changed`(상태 변화 → 호출부가 클라 갱신). 딕셔너리가 아니라 __slots__ 클래스인
    이유: 오타 필드가 조용히 생기지 않는다(이 코드의 실패 모드가 정확히 '조용한 무동작')."""
    __slots__ = ("txt", "old_cl", "new_cl", "old_hdr", "swap", "changed", "now")

    def __init__(self, txt, old_cl, new_cl, old_hdr, now=None):
        self.now = time.monotonic() if now is None else now
        self.txt = txt
        self.old_cl = old_cl
        self.new_cl = new_cl
        self.old_hdr = old_hdr
        self.swap = False
        self.changed = False

class ServerClaudeMixin:
    # ── 메서드 인덱스(LLM 부분 Read 용 — 이 단일 클래스는 큰 단일 클래스라 `grep '^    def '`
    #    의 class 축이 무력하다. 섹션→**앵커 메서드명**(정확한 위치는 그 이름을 `grep -n`
    #    으로 확정 — 행수/행범위는 드리프트가 잦아 일부러 안 적는다, 코드검수 2026-07-10):
    #    · 프롬프트 클리어/규칙 주입(#9/#27) set_prompt_clear … _pc_advance
    #    · 세션 상태·모델·auto 모드         _reset_claude_session … set_claude_perm_mode
    #    · ★ 화면 스캔 상태기계             _scan_claude(단일 최대 메서드)
    #    · 한도 배지 값                     _tab_claude … _week_sonnet_pct
    #    · OAuth 사용량 API 갱신            _usage_api_allowed … usage_api_loop
    #    · 프롬프트 추적                    _track_prompt · _init_claude_state
    #    · 트랜스크립트 경로·프롬프트 앵커  _xc_resolve_path … _xc_refresh_prompt_anchors
    #    (토큰 회계·토큰 DB·트랜스크립트 토큰 적재·토큰 진단 로그·한도 스냅샷·닫힌 패널
    #     토큰 이월은 pytmux-885 — 토큰 은퇴 B6 — 에서 걷었다.)
    # ---- 토큰 리밋 자동 재개 — 걷었다(pytmux-526) ----
    # Claude Code CLI 2.1.234 부터 CLI 가 한도 리셋 뒤 세션을 스스로 이어 간다
    # (`autoContinueAtUsageLimit`, 기본 true). 둘이 함께 있으면 서로 방해한다 — CLI 는
    # 대기 중에 프롬프트가 들어오면 대기를 버리고 그 프롬프트를 돌리므로, 리셋 시각에
    # 우리가 치던 'continue' 가 CLI 의 대기를 끝낸다. 그래서 화면 스크랩 + 키 주입으로
    # 하던 이 기능(예약·쿨다운·대역외 확인·알림·카운트다운)을 통째로 걷었다.
    # 계획 = 트래커 문서 `pytmux/claude_code_native_retirement_plan_2026-10-01` §4 R4.

    def _notice_fullscreen_off(self):
        """claude 가 스스로 끈 fullscreen 을 **한 번** 말한다(pytmux-415 ⑶).

        claude 는 fullscreen 을 끌 때 stderr 알림을 **딱 한 번** 내고 그 뒤로는
        조용히 classic 으로 돈다. 그래서 사용자는 스크롤 프롬프트 바와 「클릭해서
        점프」가 **없어진 것**만 겪고 이유를 못 본다(제보 2026-08-28). 여기서 그
        사실을 상태줄로 끌어올린다.

        ⛔ **고치지 않는다 — 세고 말한다.** 남의 설정 파일을 pytmux 가 쓰지 않는다.
        되살리는 것은 사용자가 claude 에서 `/tui fullscreen` 을 치는 일이다.

        래치는 기록의 `at`(끈 시각) **하나뿐**이다 — 그 시각을 한 번 말했으면 다시
        안 말하고, 시각이 바뀌면(=다시 트립) 다시 말한다. claude 를 여러 번 띄우는
        것이 정상 작업이라 새 세션마다 말하면 그것이 곧 소음이다.

        ⛔ **기록이 없을 때 래치를 «풀지» 않는다.** 처음엔 「걷으면 래치도 푼다」로
        적었는데, 뮤테이션 반증에서 그 줄을 지워도 아무 오라클이 안 울었다 — 재보니
        **이득이 없고 해가 있었다**. 진짜 새 트립은 `at` 이 새 밀리초라 래치 없이도
        말해지고(그것을 재는 것이 test_a_new_trip_speaks_again), 반대로
        `read_auto_disabled` 는 파일을 못 읽으면(claude 가 그 순간 다시 쓰는 중 등)
        **일시적으로 None** 을 준다 — 그때 래치를 풀면 다음 경계에서 **이미 말한 그
        트립을 또 말한다**. 없는 이득 대신 있는 소음만 남는 교환이었다.
        「걷으면 사라진다」는 래치가 아니라 아래 `rec is None → return` 이 만든다.

        알림 실패가 세션 경계 회계를 죽이면 안 되므로 전 경로 best-effort."""
        try:
            rec = fullscreen.read_auto_disabled()
            if rec is None:
                return                # 걷혔다(또는 못 읽었다) — 말할 것이 없다
            # ⛔ **판이 다른 기록은 claude 가 없는 셈 친다**(pytmux-415 ⓑ · 이진의
            # `if(K && K.version!==T.version) K=void 0`). 그것을 「꺼져 있다」로 읽으면
            # fullscreen 이 멀쩡히 도는데 경고가 뜨는 **없는 경보**다. 판을 못 알아본
            # 상자에서는 종전대로 말한다(거짓 침묵이 더 나쁘다 — 헬퍼 docstring).
            if not fullscreen.auto_disabled_is_effective(rec):
                return
            if self._fullscreen_off_said == rec["at_ms"]:
                return
            self._fullscreen_off_said = rec["at_ms"]
            note = getattr(self, "_notice_msg", None)
            if note is None:
                return
            # 서버발 표면이라 문구를 여기서 짓지 않고 **키+인자**로 보낸다(클라가
            # 번역 — [[server-pushed-surface-cannot-call-t]]). 인자는 전부 **값**이라
            # 로케일을 안 탄다(버전 문자열·시각·횟수).
            msg = note(
                "ccmsg.fullscreen_off",
                "Claude fullscreen 이 꺼져 있습니다 — 스크롤 프롬프트 바와 "
                "«클릭해서 점프»가 안 뜹니다. claude 에서 /tui fullscreen 으로 "
                "되살리세요(claude {ver} · {when} · 스트라이크 {strikes})",
                severity="warn", ver=rec["version"],
                when=self._fmt_fullscreen_at(rec["at_ms"]),
                strikes=rec["strikes"])
            for c in list(getattr(self, "clients", ())):
                if getattr(c, "session", None) is not None:
                    # 맨 create_task 금지(pytmux-410 · 검수 2026-09-05 S-4) — 서버가 든다.
                    self._spawn(self._send_to(c, dict(msg)), "fullscreen_notice")
        except Exception:       # noqa: BLE001 — 알림이 세션 경계를 죽이면 안 된다
            pass

    @staticmethod
    def _fmt_fullscreen_at(at_ms) -> str:
        """끈 시각(epoch ms)을 사람이 읽는 지역시로. 0/이상값이면 빈 문자열."""
        if not at_ms:
            return ""
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(at_ms / 1000.0))
        except (ValueError, OSError, OverflowError):
            return ""

    # (전송 에러 자동 재시도 — «계속» 주입 · 배지 · 알림 — 는 pytmux-882(토큰 은퇴 B3)
    #  에서 걷었다. 전송 에러 뒤 이어 가기는 Claude Code CLI 가 스스로 한다.)

    # ---- 프롬프트 점프(esc ctrl+↑/↓) ----
    def claude_jump_prompt(self, sess: Session, direction="up") -> bool:
        """활성 Claude 패널의 스크롤백에서 **이전/다음에 입력한 프롬프트** 위치로
        점프한다(사용자 요청 2026-07-15). 찾아서 스크롤했으면 True.

        찾은 프롬프트 줄은 뷰 **상단**에 놓는다 — 프롬프트는 한 턴의 시작이라 거기서
        아래로 읽어 내려가는 게 자연스럽다(검색이 히트를 가운데 두는 것과 다른 이유).

        앵커는 뷰에서 매번 다시 구하고 상태를 들지 않는다 — 검색(search_pane 의
        `_match_abs`)처럼 마지막 히트를 기억하면 사용자가 중간에 손으로 스크롤했을 때
        어긋난다. 규칙: 뷰 상단에 프롬프트가 **놓여 있으면**(=점프로 거기 서 있음)
        그 줄이 앵커고, 아니면(라이브 하단·손스크롤 중) 화면 **안**의 프롬프트도
        후보가 되도록 맨 아래를 앵커로 본다 — 안 그러면 하단에서 첫 ctrl+↑ 가 화면에
        보이는 **최신** 프롬프트를 건너뛰고 그 앞으로 가버린다.

        셸 패널은 대상이 아니다(`> ` 로 시작하는 인용·diff 를 프롬프트로 오인) —
        Claude 패널일 때만 동작한다."""
        win = sess.active_window
        if not win or not win.active_pane:
            return False
        p = win.active_pane
        if not getattr(p, "_claude", None):
            return False          # Claude 패널 아님 → 오점프 방지(셸 인용/diff)
        hist = p._history_len()
        if promptblocks.anchor_prompts(p) is None:
            texts = self._pane_text_lines(p)
            marks = claude_prompt_marks(texts)
            bottom = len(texts)
        else:
            marks = [row for row, _ in promptblocks.marks(p)]
            bottom = hist + p.screen.lines
        if not marks:
            return False
        view_top = max(0, hist - p.scroll)
        if direction == "up":
            # 뷰 상단에 서 있는 프롬프트가 있으면 그 앞, 아니면 화면 안 것부터.
            anchor = view_top if view_top in set(marks) else bottom
            cands = [i for i in reversed(marks) if i < anchor]
        else:
            cands = [i for i in marks if i > view_top]
        # 뷰가 실제로 움직이는 첫 후보로 간다. 맨 끝(라이브 화면) 근처 프롬프트는 그
        # 아래 줄이 한 화면보다 적어 상단까지 끌어올릴 수 없다(스크롤 클램프) — 그걸
        # '점프함' 으로 치면 ctrl+↑ 가 먹통처럼 보이므로 건너뛰고 다음 프롬프트로
        # 간다(어차피 그 프롬프트는 화면에 이미 보인다).
        for found in cands:
            scroll = max(0, min(hist, hist - found))
            if scroll != p.scroll:
                p.scroll = scroll
                p.dirty = True
                return True
        return False              # 그 방향에 갈 곳 없음(뷰 유지)

    # ---- 프롬프트 단위 클리어 모드(#9) ----
    def set_prompt_clear(self, sess: Session, value=None):
        """활성 패널의 프롬프트 단위 클리어 모드 토글. value 미지정 시 반전.
        끄면 진행 중인 상태기계도 리셋한다(다음 프롬프트는 평소대로)."""
        win = sess.active_window
        if not win or not win.active_pane:
            return None
        p = win.active_pane
        p.prompt_clear_mode = (not p.prompt_clear_mode) if value is None \
            else bool(value)
        if not p.prompt_clear_mode:
            p._pc_phase = None
            p.prompt_clear_queue.clear()   # 모드 끄면 쌓인 큐도 비운다(#4)
        return p.prompt_clear_mode

    def pc_queue_add(self, sess: Session, cmd: str):
        """활성 패널의 프롬프트 단위 클리어 큐에 명령을 쌓는다(#4). 각 명령은
        doc+/clear 사이클을 마칠 때마다 하나씩 Claude 에 투입된다. 큐잉은 이
        워크플로를 함의하므로 모드가 꺼져 있으면 켠다. 패널이 한가하고 진행 중인
        시퀀스가 없으면 곧장 첫 명령을 투입해 사이클을 시작한다."""
        win = sess.active_window
        if not win or not win.active_pane:
            return None
        p = win.active_pane
        cmd = (cmd or "").strip()
        if not cmd:
            return None
        p.prompt_clear_queue.append(cmd)
        if not p.prompt_clear_mode:
            p.prompt_clear_mode = True
        if p._pc_phase is None and p._claude == "idle":
            self._pc_drain(p)
        return len(p.prompt_clear_queue)

    def pc_queue_clear(self, sess: Session):
        """활성 패널의 프롬프트 단위 클리어 큐를 비운다(#4)."""
        win = sess.active_window
        if win and win.active_pane:
            win.active_pane.prompt_clear_queue.clear()

    def set_prompt_clear_message(self, msg: str):
        """① 문서화 지시문 문구를 바꾸고 opts.json 에 영속."""
        msg = (msg or "").strip()
        if msg:
            self.prompt_clear_message = msg
            self._save_opts()
        return self.prompt_clear_message

    def _pc_inject(self, pane: Pane, text: str):
        """패널 안 Claude 에게 한 줄 입력+Enter 주입.
        프롬프트 추적/히스토리를 거치지 않아 사용자 프롬프트와 섞이지 않는다."""
        if pane.pty is None:
            return
        try:
            pane.pty.write((text + "\r").encode("utf-8"))
        except OSError:
            pass

    def _pc_drain(self, pane: Pane):
        """큐(#4)의 다음 명령을 Claude 에 투입하고 새 사이클을 시작한다. last_prompt
        를 그 명령으로 갱신해 헤더가 '지금 처리 중인 명령'을 보이게 하고, phase 는
        None 으로 둬 그 명령 완료 시 다시 doc→/clear 사이클이 돌게 한다."""
        if not pane.prompt_clear_queue:
            return
        nxt = pane.prompt_clear_queue.pop(0)
        pane.last_prompt = nxt
        pane._pc_phase = None
        self._pc_inject(pane, nxt)

    def _xc_session_looks_new(self, pane) -> bool:
        """애매한 세션 경계에서 **대역외 근거**로 '진짜 새 Claude 프로세스'를 가른다.

        근거 = 트랜스크립트 경로의 파일명(Claude 가 부여한 sessionId). 새 프로세스는 새
        파일을 쓰므로 파일명이 바뀐다 — 화면 위조나 transient flap 으로는 바뀌지 않는다.
        판단 근거가 없으면(경로 미해석·예외) **True**(=종전 동작 유지: 경계를 인정)로
        떨어진다: 회계 미부착을 위조로 읽어 진짜 새 세션을 옛 세션에 붙이면 통계가 조용히
        섞이기 때문(F3 옵션 A 와 같은 안전 비대칭).
        """
        try:
            path = getattr(pane, "_xc_path", None) or self._xc_resolve_path(pane)
        except Exception:
            return True
        if not path:
            return True                     # 근거 없음 → 판단 포기(경계 인정)
        seen = getattr(pane, "_xc_session_seen", None)
        cur = os.path.basename(path)
        pane._xc_session_seen = cur
        return seen is None or cur != seen

    def _reset_claude_session(self, pane: Pane):
        """패널의 Claude 세션을 **새 세션으로 끊는다**(/clear 컨텍스트 경계, #5). 세션 id 를
        새로 부여하고 응답 교체 감지(`_scan_response_swap`)의 기준을 비운다. None→Claude 첫
        진입과 동일한 경계 처리지만, /clear 는 화면이 계속 Claude 라 그 경계 검출(new_cl and
        not old_cl)에 안 걸려 여기서 명시적으로 끊는다.

        (종전 이름 `_reset_token_session` — 토큰 누계를 0 으로 돌리던 일은 pytmux-885 에서
        토큰 회계와 함께 걷었다.)"""
        pane._swap_peak = 0
        pane._claude_usage = None   # pytmux-965: 옛 세션의 ctx% 를 새 세션으로 끌고 가지 않는다
        self._next_claude_session_id(pane)

    def _next_claude_session_id(self, pane: Pane):
        """새 Claude 세션 일련번호를 패널에 부여(+1). 두 경계가 공유한다: None→Claude 신규
        진입과 수동/auto `/clear`(_reset_claude_session).

        (종전에는 첫 부여 직전 토큰 DB 의 `max(session)` 으로 시드했다 — DB 와 함께 걷었다
        (pytmux-885). 번호는 이 서버 수명 안에서만 단조 증가한다.)"""
        self._claude_session_seq += 1
        pane._claude_session_id = self._claude_session_seq

    def _fg_is_claude(self, pane) -> bool:
        """패널 포그라운드 프로세스의 **전체 명령행**에 'claude' 가 있으면 True(§3.7
        앵커). comm 만으론 Claude Code(node CLI)를 'node'와 구분 못 하므로 명령행을
        본다(예: 'node …/claude/cli.js' · 'claude'). 화면 파서와 무관한 ground-truth
        라, 포맷이 바뀌어 claude_state 가 None 이어도 Claude 실행 여부를 독립 확인한다.
        실패·미상·다른 node 프로세스는 False(보수적 — 경고는 확실할 때만)."""
        if pty_backend.IS_WINDOWS:
            # Windows(ConPTY): fg pgrp 개념이 없어 자손 트리 comm 만 best-effort.
            # host 모드(Windows 기본)에선 child_pid=-1 이라 pty 프록시의 실제 셸 pid 로
            # 폴백한다(_pane_shell_pid) — 안 그러면 항상 None 으로 §3.7 미인식 판정이
            # 어긋난다.
            cmd = proc.foreground_command(self._pane_shell_pid(pane)) or ""
            return "claude" in cmd.lower()
        fd = getattr(pane, "master_fd", -1)
        try:
            pgid = os.tcgetpgrp(fd)
        except OSError:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:                    # 루프 밖(도구) — 동기로 물어도 된다
            return self._ps_says_claude(pgid)
        # ⛔ `ps` 는 **루프 스레드에서 돌지 않는다**(pytmux-34 #5). 인식 실패 패널마다
        # 5초에 한 번 동기 서브프로세스(타임아웃 1초)가 루프를 잡았다. executor 로 묻고
        # 답은 (pgid, 판정) 캐시로 받는다 — 같은 포그라운드 그룹이면 지난 답을 쓰고,
        # 아직 모르면 False(보수적 — 경고는 확실할 때만, 위 docstring 의 규칙 그대로).
        # 판정이 한 throttle 주기(5초) 늦을 수 있지만 경고 자체가 지속시간 문턱을 넘어야
        # 서므로 의미가 바뀌지 않는다.
        cached = getattr(pane, "_fg_claude_cache", None)
        if not getattr(pane, "_fg_claude_pending", False):
            pane._fg_claude_pending = True
            try:
                fut = loop.run_in_executor(None, self._ps_says_claude, pgid)
            except Exception:
                pane._fg_claude_pending = False
            else:
                def _done(f, pane=pane, pgid=pgid):
                    pane._fg_claude_pending = False
                    try:
                        pane._fg_claude_cache = (pgid, bool(f.result()))
                    except Exception:
                        pane._fg_claude_cache = (pgid, False)
                fut.add_done_callback(_done)
        if cached and cached[0] == pgid:
            return cached[1]
        return False

    @staticmethod
    def _ps_says_claude(pgid) -> bool:
        """(executor 스레드) 그 프로세스 그룹 리더의 명령행에 'claude' 가 있나."""
        try:
            out = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pgid)], capture_output=True,
                text=True, timeout=1, **proc.no_window_kwargs()).stdout
        except (subprocess.SubprocessError, OSError):
            # 프로세스 소멸·ps 부재·타임아웃 = 기대 가능한 실패 → False 폴백.
            return False
        return "claude" in (out or "").lower()

    def _update_fmt_unknown(self, pane, recognized: bool) -> bool:
        """§3.7: Claude 실행 중인데 화면 파서가 상태를 못 읽는 상태가 지속되면 패널에
        '포맷 미인식' 플래그(_fmt_unknown)를 세운다. 포맷이 바뀌어 토큰 추적·자동화가
        조용히 멈추는 것을 상태줄 ⚠ 로 가시화한다. 변경되면 True 반환(상태 재전송).

        fg 검사(ps)는 비싸므로 **인식 실패 패널에 한해** _FMT_CHECK_INTERVAL 초 간격
        throttle 한다. recognized=True(파서 인식)면 throttle 무시하고 즉시 해제.

        경고가 세워진(_fmt_unknown=True) 동안엔 _scan_claude 의 pending 게이트가 그
        패널을 계속 스캔 대상으로 잡아, Claude 가 종료돼 셸이 **정적**이어도(출력 없음)
        이 경로가 5s throttle 간격으로 계속 돌며 fg≠claude 를 관측해 해제한다 — 종전엔
        정적 셸이 dirty 게이트로 스캔에서 빠져 경고가 상태줄에 눌러앉았다(제보
        2026-07-18: Claude 종료 후에도 ⚠ 지속)."""
        now = time.monotonic()
        if recognized:
            # 파서가 다시 상태를 인식 → 의심 즉시 해제(throttle 무시).
            pane._fmt_check_mono = 0.0
            if pane._fmt_unknown or pane._fmt_first_mono is not None:
                pane._fmt_first_mono = None
                pane._fmt_logged = False
                was = pane._fmt_unknown
                pane._fmt_unknown = False
                return was
            return False
        if now < pane._fmt_check_mono:
            return False                       # throttle 창 — 상태 유지
        pane._fmt_check_mono = now + _FMT_CHECK_INTERVAL
        first, unknown = fmt_unknown_update(
            pane._fmt_first_mono, False, self._fg_is_claude(pane), now,
            _FMT_UNKNOWN_SEC)
        pane._fmt_first_mono = first
        if unknown and not pane._fmt_logged:
            pane._fmt_logged = True
            # 미인식 화면의 footer tail 도 함께 남긴다 — 다음에 Claude footer 형식이
            # 또 바뀌었을 때 error.log 만으로 새 형식을 파악해 claude.py _IDLE_ANCHORS
            # 를 갱신하기 위함(요청 2026-06-25). 1회만(_fmt_logged 스팸 가드).
            self._log_error("claude_format_unrecognized",
                            self._fmt_unrecognized_detail(pane))
        elif not unknown:
            pane._fmt_logged = False
        if unknown != pane._fmt_unknown:
            pane._fmt_unknown = unknown
            return True
        return False

    def _fmt_unrecognized_detail(self, pane) -> str:
        """포맷 미인식(claude_state 가 busy/limit/idle 어느 것도 못 잡음) 화면의 footer
        영역을 진단 문자열로 — 최하단 비어있지 않은 줄을 repr 로(특수·비출력 글자 보존)
        남긴다. 다음에 Claude footer 형식이 또 바뀌면 이 로그만 보고 새 형식을 파악해
        claude.py `_IDLE_ANCHORS` 에 한 줄 추가로 대응할 수 있다(요청 2026-06-25).
        화면 전체가 아닌 tail 만(노출/스팸 가드), best-effort(로그가 본동작을 막지 않음)."""
        try:
            lines = [ln for ln in _live_screen_text(pane).splitlines()
                     if ln.strip()]
            tail = lines[-_FMT_LOG_TAIL_LINES:]
            body = "\n".join("  " + repr(ln[:_FMT_LOG_TAIL_COLS]) for ln in tail)
            return ("screen tail (footer 형식 진단 — claude.py _IDLE_ANCHORS 갱신용):\n"
                    + body)
        except Exception:
            return ""

    def _pc_advance(self, pane: Pane):
        """프롬프트 단위 클리어 상태기계를 busy→idle 경계에서 한 단계 전진한다.

        phase None(사용자 프롬프트 완료) → 문서화 지시 주입(phase=doc)
        phase doc(문서화 응답 완료)      → /clear 주입(phase=clear)
        phase clear(/clear 완료)         → 큐(#4)에 다음 명령이 있으면 투입하고 새
                                           사이클로, 없으면 시퀀스 종료(phase=None)
        """
        ph = pane._pc_phase
        if ph is None:
            self._pc_inject(pane, self.prompt_clear_message)
            pane._pc_phase = "doc"
        elif ph == "doc":
            self._pc_inject(pane, "/clear")
            pane._pc_phase = "clear"
            # /clear 로 Claude 컨텍스트가 비워지므로 세션도 **새 세션으로 끊는다**(#5) —
            # 안 그러면 세션 id 가 실제 컨텍스트 경계와 어긋난다.
            self._reset_claude_session(pane)
        else:  # "clear"
            pane._pc_phase = None
            if pane.prompt_clear_queue:
                self._pc_drain(pane)

    def set_claude_auto_redraw(self, value=None):
        """§10-I Claude 화면 깨짐(부분갱신 발산) 자동 완화 3-state. opts.json(plugin_opts)
        영속, 기본 "off". 모드:
          - off        : 비활성.
          - idle       : claude 패널 busy→idle **완료 경계**(idle 이 _DONE_IDLE_FRAMES
                         안정)마다 무조건 1회 SIGWINCH(winsize 토글)로 전체 repaint 유발
                         (_auto_redraw_pane, 디바운스).
          - corruption : 같은 완료 경계에서 **깨짐 신호가 보일 때만** repaint
                         (_claude_corruption_signal — flicker/비용을 더 줄인 보수 모드).
        busy 중엔 절대 유발하지 않고(진행 출력과 SIGWINCH 레이스 방지) claude 패널에만
        적용한다. 깨진 부분갱신 스냅샷을 깨끗한 전체 출력으로 덮는 **완화**다 — 근본은
        외부(앱≠단말)·이미 SU/SD 로 해결(p4 61614), 이건 바닥 안전망. value 미지정/""=
        다음 모드로 순환(off→idle→corruption→off), 명시 시 정규화(구 bool 호환)."""
        from . import REDRAW_MODES, norm_redraw_mode
        cur = norm_redraw_mode(getattr(self, "claude_auto_redraw", "off"))
        if value is None or value == "":
            self.claude_auto_redraw = REDRAW_MODES[
                (REDRAW_MODES.index(cur) + 1) % len(REDRAW_MODES)]
        else:
            self.claude_auto_redraw = norm_redraw_mode(value)
        self._save_opts()
        return self.claude_auto_redraw

    # 박스(프롬프트 테두리) 모서리 글리프 — 깨짐 감지(_claude_corruption_signal)용.
    _BOX_TOP = ("╭", "┌", "┏")      # 둥근/각/굵은 좌상단(우상단도 함께 옴)
    _BOX_BOTTOM = ("╰", "└", "┗")   # 좌하단

    def _claude_corruption_signal(self, txt: str) -> bool:
        """corruption 모드 깨짐 감지(보수적, **완료 idle 경계에서만** 호출). 두 신호:
        ① U+FFFD(�) — 디코드/렌더 손상의 명백한 마커.
        ② 박스 테두리 찢김 — 위(╭┌┏)·아래(╰└┗) 모서리 글리프 중 한쪽만 존재. 정상
           프레임은 프롬프트 박스가 온전(둘 다)하거나 아예 없어(둘 다 없음) 둘이 같이
           존재/부재한다. idle 로 안정된 화면에서 한쪽만 남은 건 부분갱신 발산(테두리
           소실)의 징후다 — 스트리밍 중간이 아닌 완료 경계에서만 보므로 오탐이 낮다.
        근본 해결(SU/SD) 이후엔 거의 발화하지 않는 게 정상(바닥 안전망)."""
        if "�" in txt:   # U+FFFD replacement char(디코드/렌더 손상)
            return True
        has_top = any(c in txt for c in self._BOX_TOP)
        has_bottom = any(c in txt for c in self._BOX_BOTTOM)
        return has_top != has_bottom

    def _auto_redraw_pane(self, p):
        """§10-I: 한 claude 패널 PTY 에만 SIGWINCH(winsize 1줄 토글)를 유발해 alt-screen
        앱이 현재 화면을 전체 repaint 하게 한다. serverpersist._induce_redraw_all 의
        단일-패널판 — 비-claude 패널의 불필요한 flicker 를 피한다. 치수(rows/cols)는
        불변이라 레이아웃(탭바·분할·커서)은 안 흔들리고, 앱의 repaint 출력은 평소
        feed→flush 경로로 클라에 전달된다(별도 _send_full 불필요). pty 부재/OSError 는
        조용히 무시(종료 중 패널).

        토글 자체는 코어 `_nudge_winsize` 한 자리가 한다 — Windows(ConPTY)에서는 즉시
        되돌리면 앱이 크기 변화를 못 봐 다시 안 그리므로(pytmux-552) 간격을 두는데, 그
        규칙을 여기서 따로 들고 있으면 둘이 갈린다(종전 사본이 바로 그 무동작이었다)."""
        self._nudge_winsize(p)

    # (세션 종료 토큰 요약 주입 — `_usage_exit_lines`·`_emit_auto_token_log` — 은
    #  pytmux-882(토큰 은퇴 B3)에서 걷었다. 아래 셸 복귀 판정은 exitbang 이 쓴다.)

    # Claude 가 빠지고 셸로 돌아왔다고 보아도 되는 셸 포그라운드 이름들. _claude_really_exited
    # 가 거짓 종료(긴 출력이 Claude footer 를 샘플 밖으로 밀어 claude_state→None 30프레임)와
    # 진짜 종료를 교차검증하는 데 쓴다(소비자 = exitbang).
    # Windows 셸(cmd·powershell·pwsh)도 포함한다 — Windows 기본 셸은 COMSPEC(대개
    # cmd.exe)이고 foreground_command 가 `.exe` 를 떼 "cmd"/"powershell" 를 준다.
    # "cmd" 누락 시 Claude 종료 후 fg=cmd 를 셸로 못 알아봐 세션종료 토큰요약이 영영
    # 안 떴다(Windows 실박스 보고 2026-07-08).
    # 이름 표는 `proc.SHELL_FG_NAMES` 한 벌이다(탭 전환 넛지 건너뛰기와 같이 쓴다 · pytmux-939).
    _SHELL_FG = proc.SHELL_FG_NAMES

    def _claude_really_exited(self, pane: Pane) -> bool:
        """패널이 정말로 Claude→셸 로 복귀했는지 포그라운드 프로세스로 교차검증한다.
        화면 스크레이프(_hdr_claude 디바운스)만으론 거짓 종료가 난다 — 긴 출력이 Claude
        footer 를 샘플 화면 밖으로 밀면 살아있는 Claude 도 claude_state→None 이 30프레임
        이어져 '종료'로 확정되고, 그 순간 토큰 그래프가 살아있는 TUI 한가운데 주입돼 화면이
        깨진다(제보 2026-06-18). fg 가 알려진 셸이면 Claude 가 빠져 셸로 돌아온 것
        → 주입 안전(그래프가 새 프롬프트 위 스크롤백에 흐른다). fg 가 여전히 Claude
        (node/claude)거나 확인 불가(None)면 False → 주입 건너뜀(화면 보호 우선).

        **fg=셸 이라고 다 종료가 아니다**(제보 2026-07-29): Claude Code 안에서 `!` 로
        셸 명령을 실행하면 Claude 가 **자기 자식으로 셸을 띄운다** — 그 사이 화면엔
        Claude 앵커가 없어 `_hdr_claude` 가 내려가고, 포그라운드 판정은 그 자식 셸을
        보고 '셸 복귀'로 읽어 살아있는 Claude 위에 종료 요약을 주입했다. Windows 는
        fg 개념이 없어 **최심 자손**을 fg 로 삼으므로(`proc.foreground_command`) 이
        오판이 특히 잘 난다. 그래서 패널 프로세스 **트리**에 Claude 가 아직 살아 있으면
        종료가 아니다(_pane_tree_has_claude). 트리 조회는 fg 가 셸로 보일 때만 —
        즉 주입 직전 1회만 — 돌려 flush 루프 비용을 늘리지 않는다."""
        fg = self._fg_command(pane)
        if not (bool(fg) and os.path.basename(fg).lower() in self._SHELL_FG):
            return False
        return not self._pane_tree_has_claude(pane)

    def _pane_tree_has_claude(self, pane: Pane) -> bool:
        """패널 셸의 자손 프로세스 트리에 **살아 있는 Claude** 가 있으면 True.

        근거를 못 구하면(트리 조회 실패 = None) False — '모름'을 '살아 있음'으로 읽으면
        진짜 종료에도 요약이 영영 안 뜬다(종전 동작 유지 쪽으로 저하). 판정은
        `_fg_is_claude` 와 같은 앵커('claude' 문자열) — POSIX 는 명령행 전체라 npm 설치
        (`node …/claude/cli.js`)도 잡히고, Windows 는 exe 이름만이라 네이티브 설치
        (`claude.exe`)를 잡는다."""
        names = proc.tree_command_names(self._pane_shell_pid(pane))
        if names is None:
            return False
        return any("claude" in n for n in names)

    # ---- 권한모드 자동 오토모드 전환(§10) ----
    def set_claude_auto_yes(self, value=None):
        """auto mode 패널의 권한 확인(yes/no)을 자동으로 «예» 확정하는 모드 토글
        (pytmux-475). value 미지정 시 반전. opts.json 영속(기본 OFF).

        끄면 모든 패널의 상자 래치와 앵커드 관측을 비운다 — 다시 켤 때 «지금 떠 있는
        상자»가 아니라 **다음 상자**부터 발효한다(켜는 순간 눈앞의 선택이 확정되는
        놀라움을 안 만든다). 켤 때는 정적 화면으로 스캔이 게이팅된 패널을 한 번
        재스캔시켜, 그다음 상자를 놓치지 않게 한다."""
        self.claude_auto_yes = (not self.claude_auto_yes) if value is None \
            else bool(value)
        for p in self._all_panes():
            if self.claude_auto_yes:
                # 지금 떠 있는 상자에는 안 쏜다 — 무장된 채로 다음 프레임을 맞는다.
                p._auto_yes_active = True
                p._scan_seq = -1
            else:
                p._auto_yes_active = False
                p._perm_seen = None
        self._save_opts()
        return self.claude_auto_yes

    def set_claude_edit_exact(self, value=None):
        """정확 채널(pytmux-857) 토글. value 미지정 시 반전. opts.json 영속(기본 OFF).

        켜면 **다음에 뜨는 패널 셸**부터 `VISUAL` 에 도우미가 심긴다(떠 있는 셸의 env 는 못
        바꾼다 — 그런 패널은 종전 키 합성으로 간다). 끄면 서버가 새 일을 안 건다 — 이미 심은
        셸의 도우미는 걸린 일이 없으니 원래 편집기를 그대로 띄운다."""
        cur = bool(getattr(self, "claude_edit_exact", False))
        self.claude_edit_exact = (not cur) if value is None else bool(value)
        self._save_opts()
        return self.claude_edit_exact

    def _inject_keys(self, pane: Pane, data: bytes):
        """패널 PTY 로 raw 키 바이트를 보낸다(_pc_inject 와 달리 Enter 를 안 붙임).
        권한모드 순환(shift+tab=\\x1b[Z) 등 제어키 주입용."""
        if pane.pty is None:
            return
        try:
            pane.pty.write(data)
        except OSError:
            pass

    def _perm_reset(self, pane: Pane) -> None:
        """권한모드 폐루프 상태(시도 수·직전 모드·이번 드라이브에서 본 모드 집합)를 리셋."""
        pane._cam_tries = 0
        pane._cam_last = None
        pane._cam_seen = set()

    def _perm_step(self, pane: Pane, txt: str, target: str) -> bool:
        """idle 패널의 권한모드를 target 으로 한 단계 폐루프 구동한다(shift+tab=\\x1b[Z
        1회). Claude 의 순환 순서가 버전 의존이라 footer 를 매 프레임 재확인하며 도는
        폐루프다. 반환 True = 드라이브 종료(도달 또는 포기), False = 진행 중.

        핵심(제보 대응): target=="auto" 는 **진짜 auto 모드**("auto mode on")가
        목표다 — acceptEdits("accept edits on")는 다른 모드라 거기서 멈추지 않고 계속
        순환한다(cycle: default→accept→plan→auto). 단 auto 는 계정이 opt-in 돼야 cycle
        에 나타나므로, **한 바퀴를 다 돌았는데(이미 본 모드를 재방문) auto 를 못 만나면**
        acceptEdits 로 폴백한다 — auto 없는 계정이 plan/default 같은 엉뚱한 모드에 멈추지
        않게(가장 자동적이되 안전한 모드로 정착). bypass 는 명시적 위험 모드라 자동
        구동이 건드리지 않는다(이미 bypass 면 종료)."""
        # anchored: 본문 위조 footer 로 폐루프를 흔들지 못하게(F3 벡터 2).
        mode = claude_perm_mode(txt, anchored=True)
        if mode is None:
            return False                 # footer 안 보임 — 대기
        if mode == "bypass" and target != "bypass":
            self._perm_reset(pane)       # 위험 모드 — 자동 구동은 손대지 않음
            return True
        eff = target
        if target == "auto" and mode != "auto" and mode in pane._cam_seen:
            eff = "accept"               # 한 바퀴 돌았는데 auto 없음 → acceptEdits 폴백
        if mode == eff:
            self._perm_reset(pane)       # 도달
            return True
        if mode == pane._cam_last and pane._cam_tries > 0:
            return False                 # 화면 미갱신 — 대기
        if pane._cam_tries >= _CAM_MAX:
            # 못 맞춤 — 포기. _cam_tries 를 **높게 유지**해(리셋 안 함) idle-exit 전까지
            # 다시 안 쏜다(오검출에 shift+tab 무한 스팸 방지). 새 드라이브는 _perm_reset
            # (idle-exit·set_claude_perm_mode·perm_auto)에서만 시작된다.
            return True
        pane._cam_tries += 1
        pane._cam_last = mode
        pane._cam_seen.add(mode)
        self._inject_keys(pane, b"\x1b[Z")
        return False

    def _drive_perm_mode(self, pane: Pane, txt: str, target: str):
        """사용자가 고른 target(footer 클릭 팝업, §10 item 2)이 건 _perm_target 까지
        폐루프 구동. 도달/포기 시 _perm_target 해제."""
        if self._perm_step(pane, txt, target):
            pane._perm_target = None

    def set_claude_perm_mode(self, sess: Session, target: str, pane_id=None):
        """활성(또는 지정) 패널의 권한모드 목표를 설정한다(footer 클릭 팝업, §10 item 2).
        _scan_claude 가 idle 시 _drive_perm_mode 로 그 모드까지 폐루프 주입한다. accept
        (acceptEdits)·auto(진짜 auto)는 별개 모드다. bypass 는 명시적 위험 모드라 목록엔
        없지만 목표로는 허용한다(완결성)."""
        win = sess.active_window
        if not win:
            return
        p = (win.pane_by_id(pane_id) if pane_id is not None else None) \
            or win.active_pane
        if not p or target not in ("auto", "accept", "plan", "default", "bypass"):
            return
        p._perm_target = target
        self._perm_reset(p)
        p._scan_seq = -1   # 스캔 게이팅(B1) 무시하고 다음 프레임에 구동 시작

    def toggle_claude_remote(self, sess: Session, pane_id=None):
        """원격 제어 토글 — 그 패널의 Claude Code 에 `/rc` 한 줄을 넣는다(pytmux-2 잔여).

        정본 클라는 이 일을 자기가 한다(`_toggle_remote_control` 이 `input` 프레임으로
        `/rc\\r` 을 민다). 네이티브 클라는 그 자리를 **화면**으로 열고 `[r]` 을 여기로
        되돌려 보내므로, 같은 일을 서버 쪽에서 한 번 더 할 자리가 필요하다.

        치는 것은 사용자가 직접 친 것과 **같은 입력**이다 — 우리가 원격 제어의 켜짐/꺼짐을
        따로 세지 않는다는 뜻이기도 하다(그 상태의 주인은 Claude Code CLI 다). 그래서
        토글이 먹었는지는 다음 프레임의 패널 화면이 답한다.

        `set_claude_perm_mode` 와 같은 규약: 패널을 못 찾으면 활성 패널, 그것도 없으면
        조용히 아무 일도 안 한다(늦게 온 클릭은 버린다)."""
        win = sess.active_window if sess is not None else None
        if not win:
            return
        p = (win.pane_by_id(pane_id) if pane_id is not None else None) \
            or win.active_pane
        if not p:
            return
        self._pc_inject(p, "/rc")

    def _claude_composer_text(self, p):
        """Claude 라이브 입력박스(컴포저)에 지금 들어 있는 텍스트를 서버 화면에서
        긁는다(best-effort). 빈 박스면 "", 입력박스를 못 찾으면 None. 자동 주입
        (`/rename` 등) 전에 사용자가 타이핑 중인 입력을 덮지 않으려는 게이트로 쓴다
        — claude-code 의 클라측 client_prompt_text 와 같은 claude_input_box 파서를
        서버 스크린(screen_text 행 + 하드웨어 커서 행)으로 돌린다."""
        try:
            lines = _live_screen_text(p).split("\n")
            cy = p.screen.cursor.y
            wrap = screen_wrap_rows(p.screen)   # pytmux-852: 종전엔 () — 넘어간 줄이 개행으로 갈렸다
        except Exception:
            return None
        return claude_input_box(lines, wrap, cy)

    def _claude_composer_map(self, p, *, reverse_cursor=False):
        """`_claude_composer_text` 의 **셀 지도판**(pytmux-852) — 글 + 셀 지도 + 커서 인덱스 +
        lossy 사유(`claude.InputMap`). 화면을 못 읽으면 None."""
        try:
            return screen_input_map(p.screen, reverse_cursor=reverse_cursor)
        except Exception:
            return None

    def _update_claude_model(self, p, txt, now) -> bool:
        """모델 배지 감지 + 디바운스(_scan_claude 에서 추출 — 로드맵 God-함수 분할).
        근거는 **이 패널의 것**뿐이다: 이 패널 화면의 모델 서명(claude_model_badge). 첫 확정은
        즉시, 확정값 위의 *변경*은 _MODEL_DEBOUNCE 회 연속 관측으로 서브에이전트 깜빡임을
        흡수한다. 모델이 바뀌면 True. (statusline 다리의 모델 관측은 pytmux-880 에서 다리와
        함께 걷었다 — 화면 서명이 유일한 출처다.)

        ⛔ pytmux-910: 그림자 /usage 프로브의 모델(`self._usage["model"]`)은 **패널에 귀속하지
        않는다.** 프로브는 이 패널이 아니라 별도 숨은 세션이라 그 값은 사용자의 **기본**
        모델이고, Claude Code 의 `/model` 은 고른 모델을 기본값으로 저장한다 — 곧 «어느 탭에서든
        가장 최근에 고른 모델» 이다. 종전에는 화면 서명이 없는 패널(배너가 밀려난 패널 ·
        서버 재시작 뒤 복원된 패널 · idle 푸터)이 전부 이 값을 «약한» 모델로 받아, 탭을 옮겨도
        남의 탭에서 마지막으로 바꾼 모델이 상태줄에 남았다(제보 2026-12-10). 근거가 없으면
        모른다(None) — 상태줄은 모델 칸을 비운다. (이 값은 계정 단위 사용량 dict 에는 그대로
        남는다 — `usage_limits` 로 클라에 가지만 상태줄 모델 배지의 출처가 아니다.)"""
        ch = False
        mdl = claude_model_badge(txt)
        if mdl and mdl != p._claude_model:
            # 디바운스(2026-06-22, 모델 배지 haiku 튐 오탐 수정): opus 중
            # 화면에 haiku 가 한두 프레임 떠도(Haiku 서브에이전트/Task 출력·
            # 모델명 언급·/model 메뉴 잔상) 즉시 안 바꾼다.
            #  · 첫 확정(None) → 즉시 반영.
            #  · 확정값 위의 *변경*만 _MODEL_DEBOUNCE 회 연속 관측될 때 반영.
            if p._claude_model is None:
                p._claude_model = mdl
                ch = True
                p._claude_model_cand = None
                p._claude_model_cand_n = 0
            else:
                if mdl != p._claude_model_cand:
                    p._claude_model_cand = mdl
                    p._claude_model_since = now
                p._claude_model_cand_n = _elapsed_frames(p._claude_model_since, now)
                if p._claude_model_cand_n >= _MODEL_DEBOUNCE:
                    p._claude_model = mdl
                    ch = True
                    p._claude_model_cand = None
                    p._claude_model_cand_n = 0
        else:
            # 현재 확정값 재확인이거나(→ 후보 리셋: opus→haiku(1프레임)→opus 면 haiku 후보가
            # 1 에서 리셋) 이 프레임엔 모델 근거가 아예 없다(→ 연속 관측 스트릭을 끊는다,
            # 2026-07-30). 디바운스는 '**연속** 라이브 관측'을 세고, 후보 수명을 '화면이
            # 근거를 보이는 동안'으로 묶어야 후보를 pending 으로 삼는 _scan_claude 의 dirty
            # 게이트가 정적 패널을 영원히 재스캔하지 않는다.
            p._claude_model_cand = None
            p._claude_model_cand_n = 0
        return ch

    def _scan_warnings(self, p, new_cl) -> bool:
        """M17 표시 경고(grade0 — 알림만, 개입 없음) 갱신 phase.

        `_scan_claude` 에서 추출(로드맵 #1 God-분할). 남은 종류는 §3.7 포맷 미인식
        하나다 — S9 장기 턴·S8 반복 루프 경고는 pytmux-882(토큰 은퇴 B3)에서 걷었다.
        새 경고 **종류**의 onset 만 이력에 1건 남긴다(같은 kind 가 이어지는 동안 dedup).
        상태가 바뀌면 True.
        """
        changed = False
        warn = None
        warn_kind = None        # 구조적 종류(클라가 로케일별 렌더에 사용)
        warn_n = None           # 종류별 횟수(지금 남은 종류에는 없다 — 와이어 칸 유지)
        # §3.7: 포맷 미인식이면 ⚠ 경고로 가시화.
        if p._fmt_unknown:
            warn = _FMT_UNKNOWN_MSG
            warn_kind = "fmt_unknown"
        if (warn != p._claude_warn
                or warn_kind != p._claude_warn_kind):
            p._claude_warn = warn
            p._claude_warn_kind = warn_kind
            p._claude_warn_n = warn_n
            changed = True
            # (새 경고 종류의 onset 을 이력 JSONL 에 쌓던 일은 pytmux-884 — 토큰 은퇴 B5 ·
            #  시나리오 §13 Q4 — 에서 그 이력 화면과 함께 걷었다. 디스크에 남은 옛 이력 파일은
            #  지우지 않는다: DB 이주가 옆 파일로 함께 옮긴다(`_copy_db_companions`).)
        return changed

    def _scan_managed_settings(self, p, txt) -> None:
        """조직 관리 설정 승인 화면 자동 통과 phase(요청 2026-07-24).

        조직 계정으로 패널에서 `claude` 를 띄우면 부팅 직후 "Managed settings require
        approval"(❯ 1. Yes, I trust these settings / 2. No, exit Claude Code)에서 멈춰
        선다. 화면에 **이미 선택돼 있는** 1번을 Enter 로 확정해 통과시킨다 — 선택을
        옮기는 키(↑↓·숫자)는 보내지 않으므로, 기본선택이 긍정이 아닌 화면은 그대로
        사람에게 남는다(claude_managed_settings_yes 의 SEC-1 게이트).

        _managed_ok_active 로 화면 인스턴스당 1회만 주입한다(재주입 금지 — 승인 뒤
        컴포저에 빈 Enter 를 흘리게 된다). 화면이 사라지면 다음 인스턴스에 재무장.
        상태(changed)는 안 바꾼다 — 패널 내부 플래그라 클라 표시와 무관하다.

        ⛔ **재무장은 판정 하나에 매달려 있다** — 그래서 판정이 "화면 어딘가에 그
        문구가 있나"이면 이 래치가 영영 안 풀린다. Claude 는 승인 뒤 화면을 지우지
        않아 통과된 승인 화면이 그대로 남으므로, 같은 패널에서 claude 를 두 번째로
        띄우면 진짜 승인 화면이 떠도 여기 `if not p._managed_ok_active` 가 막았다
        (pytmux/pytmux-151 · 제보 2026-08-06). 지금은
        claude_managed_settings_yes 가 **마지막 인스턴스 구간의 미해결 화면**만 True
        로 세므로, 잔상만 남은 프레임에서 자연히 False → 재무장된다.
        """
        if claude_managed_settings_yes(txt):
            if not p._managed_ok_active:
                p._managed_ok_active = True
                if p.pty is not None:
                    try:
                        p.pty.write(_MANAGED_SETTINGS_ACCEPT_KEY)
                    except OSError:
                        pass
        else:
            p._managed_ok_active = False

    def _scan_auto_yes(self, p, txt) -> None:
        """auto mode 패널의 권한 확인(yes/no) 자동 «예» 확정 phase(pytmux-475).

        Claude Code 는 auto mode on 이어도 분류기가 위험하다고 본 동작은 사람에게
        묻는다 — 그 상자에서 패널이 서고, 자리를 비운 사이 진행이 통째로 멎는다.
        `claude_auto_yes` 가 켜져 있고 **넷이 모두 참일 때만** Enter 를 보낸다:
          ① 설정이 켜져 있다(기본 끔 — 이 기능은 auto mode 를 더 공격적으로 만든다).
          ② 이 패널이 Claude 다(`_hdr_claude` 디바운스) **그리고** 마지막으로 앵커드
             관측한 권한모드가 auto 다(`p._perm_seen`).
          ③ 지금 응답을 기다리는 상자가 있다(잔상이 아니다 — claude_auto_yes_ready).
          ④ 셀렉터가 «맨 Yes» 에 이미 놓여 있다(같은 판정 안 ③).

        ⛔ **②를 `claude_perm_mode(txt, anchored=True)` 로 그 자리에서 못 잰다** —
        실측(캡처 3건)으로 권한 확인 상자가 뜬 프레임에는 권한모드 footer 가 아예
        없다(`claude_state`도 None 이다). 그래서 그 값은 **footer 가 보이던 프레임에
        앵커드로 재 둔 것**을 쓴다. 값의 출처가 언제나 footer tail 이므로 본문에 위조
        footer 를 그려 판정을 흔드는 길(F3 벡터 2)은 여전히 막혀 있다. `_perm_mode`
        (팝업 표시용)를 안 쓰는 이유도 실측이다: 그 값은 `p._claude is None` 인 프레임
        에서 비워지는데, 상자가 뜬 프레임이 바로 그 프레임이다.

        ⛔ 설정이 꺼져 있으면 **아무것도 안 잰다** — 앵커드 관측조차 안 한다(안 켠
        사람에게 비용 0).
        """
        if not getattr(self, "claude_auto_yes", False):
            p._auto_yes_active = False
            return
        pm = claude_perm_mode(txt, anchored=True)
        if pm is not None:
            # 앵커드 관측만이 이 값을 세운다(F3 벡터 2). 확정 세션 종료·새 셸에서 비운다.
            p._perm_seen = pm
        if not (p._hdr_claude and p._perm_seen == "auto"):
            p._auto_yes_active = False
            return
        if claude_auto_yes_ready(txt):
            if not p._auto_yes_active:
                p._auto_yes_active = True
                if p.pty is not None:
                    try:
                        p.pty.write(_AUTO_YES_ACCEPT_KEY)
                    except OSError:
                        pass
        else:
            p._auto_yes_active = False

    def _scan_done_and_redraw(self, p, t, w, win, old_cl, new_cl, txt, now) -> bool:
        """idle 안정 시간이 지난 첫 검사에만 다시 그리고 비활성 탭의 완료를 알린다."""
        changed = False
        was_stable = p._idle_frames >= _DONE_IDLE_FRAMES
        if new_cl == "idle":
            if not p._idle_frames:
                p._idle_since = now
            p._idle_frames = _elapsed_frames(p._idle_since, now)
            if p._idle_frames >= _DONE_IDLE_FRAMES:
                p._turn_open = False
        else:
            p._idle_frames = 0
            if new_cl == "busy":
                p._turn_open = True
                p._was_busy = True   # 작업 중이었음 → 다음 안정 idle 이 '완료'
        # 검사 사이에 임계 시각을 지나칠 수 있다. 정확히 같은 값이 아니라
        # 경계를 처음 넘었는지 봐야 다시 그리기를 한 번만 한다.
        if (self.claude_auto_redraw != "off"
                and p._was_busy and new_cl == "idle"
                and not was_stable and p._idle_frames >= _DONE_IDLE_FRAMES):
            nowm = time.monotonic()
            if (nowm - p._auto_redraw_ts >= _AUTO_REDRAW_DEBOUNCE_SEC
                    and (self.claude_auto_redraw == "idle"
                         or self._claude_corruption_signal(txt))):
                p._auto_redraw_ts = nowm
                self._auto_redraw_pane(p)
        # 비활성 탭 완료 알림(#22, 위 주석): busy 를 본 적 있고 idle 이
        # _DONE_IDLE_FRAMES 안정되면 done 으로 확정(탭 녹색).
        if (w is not win and t.monitor_claude and not t.has_claude_done
                and p._was_busy and new_cl == "idle"
                and p._idle_frames >= _DONE_IDLE_FRAMES):
            t.has_claude_done = True
            p._was_busy = False
            changed = True
        return changed

    def _scan_idle_actions(self, p, txt, new_cl) -> bool:
        """idle 프레임의 자동개입 phase — 보류 리네임 주입·권한모드 관측/구동.

        `_scan_claude` 에서 추출(로드맵 #1 God-분할, 동작 불변). idle 이 아니면 권한모드
        시도 카운터만 리셋한다(다음 idle 진입에 재시도). 권한모드 관측값(pm)은 이 프레임
        내내 txt 가 불변이라 진입부에서 1회만 구해 모든 분기가 재사용한다(P1 CSE).
        상태가 바뀌면 True.
        """
        changed = False
        # 권한모드 자동전환 시도 카운터는 idle 이탈 시 리셋(다음 idle 진입에
        # 다시 시도).
        if new_cl != "idle":
            self._perm_reset(p)
        else:
            # P1 CSE: 권한모드 관측값(claude_perm_mode)은 txt 가 이 프레임 내내
            # 불변이라 idle 진입 시 1회만 구해 아래 모든 분기가 재사용한다
            # (예전엔 1138/1145/1161 에서 같은 txt 를 3번 재스캔).
            pm = claude_perm_mode(txt, anchored=True)
            # 탭→세션 리네임 보류분(servertree.rename_window): 리네임
            # 당시 busy 라 즉시 주입 못 한 `/rename` 을 입력 준비된 첫 idle 에
            # 발동한다. 1회성이라 발화 즉시 비운다. 단, 입력박스(컴포저)에
            # 사용자가 타이핑한 텍스트가 이미 있으면 주입을 **미룬다** — 사용자의
            # 입력 줄에 `/rename` 이 끼어들어 덮지 않도록 _pending_rename 을 유지해,
            # 컴포저가 빈 다음 idle(제출/클리어 후)에 재시도한다. 빈 박스("")·
            # 파싱 불가(None)면 기존대로 즉시 주입한다(추적 불가 시 보수적 진행).
            #
            # 화면 스크랩(_claude_composer_text)만으로는 레이스가 있다: 사용자가
            # 키를 쳐도 Claude 가 그걸 받아 **화면에 되그려야** 컴포저가 non-empty
            # 로 보인다 — PTY 왕복(서버→자식→재렌더) 지연 동안은 막 친 첫 글자가
            # 아직 반영 안 돼 "빈 박스"로 오판된다. Windows ConPTY 는 이 왕복이
            # 유독 느려(conhost 리페인트) 창이 넓어져, 그 틈에 주입되면 `/rename`
            # 이 사용자가 치던 글자와 섞여 그대로 제출된다(버그 리포트: 첫 글자를
            # 치는 순간 끼어들어 프롬프트가 섞임). `pane._inbuf`(_track_prompt 가
            # server_input 에서 키 입력을 화면 재렌더 없이 즉시 동기 누적)를 함께
            # 봐 이 레이스를 없앤다 — 키 입력 이벤트 자체가 이미 스캔 이전에
            # _inbuf 를 채워, 화면이 아직 못 따라온 프레임에도 정확히 걸린다.
            if (p._pending_rename and not self._claude_composer_text(p)
                    and not p._inbuf):
                nm = p._pending_rename
                p._pending_rename = None
                self._pc_inject(p, "/rename " + nm)
            # idle: 현재 권한모드를 관측해 저장(팝업 '현재 모드' 표시용 — status
            # 로 클라에 전달, §10 item 2). footer 가 안 보이면(None) 마지막 값 유지.
            # (pm 은 위 else 진입부에서 1회 계산 — P1 CSE.)
            if pm is not None and pm != p._perm_mode:
                p._perm_mode = pm
                changed = True
            # bypass 를 한 번이라도 관측하면(=시작 시 --dangerously-skip-
            # permissions 활성) sticky 로 기억해 팝업에 'Bypass' 항목 노출.
            if pm == "bypass" and not p._bypass_seen:
                p._bypass_seen = True
                changed = True
            # 권한모드 구동: 사용자가 footer 클릭 팝업으로 고른 수동 목표(_perm_target)
            # 까지 shift+tab 폐루프(§10 item 2). 상시 auto 강제(claude-auto-mode)는
            # 걷었다(pytmux-525 — CLI 2.1.284 부터 대화형 세션이 auto 로 시작한다).
            if p._perm_target:
                self._drive_perm_mode(p, txt, p._perm_target)
            # M11 디바운스 해제: 정리 후 잔량이 임계+여유(5%p) 위로 회복하면
            # 다음 저잔량 구간에 재발화할 수 있게 한다. 회복 전엔 재발화 금지
            # (compact 가 효과 없어도 매 응답 무한 정리하지 않게 — §5.5).
        return changed


    # ── _scan_claude phase 분할(로드맵 #1 마무리, 2026-07-25) ─────────────────
    # 앞서 뽑은 6개 phase 와 달리 아래 셋은 **루프 지역변수를 서로 주고받는다**
    # (응답 교체 감지가 세운 swap 을 프롬프트 승격이 "다음 응답 시작" 경계로 읽는다).
    # 그래서 파라미터/튜플 반환이 아니라 **프레임 스코프 상태객체**(_ScanFrame)로
    # 넘긴다 — 기계적으로 밀면 헬퍼에서 NameError 가 나고, 스캔 예외는 _flush 가
    # 삼켜 **조용히 상태가 멈춘다**(HANDOFF §10-4 가 경고한 지뢰가 정확히 여기다).
    def _scan_session_boundary(self, fr, p):
        """새 Claude 세션 경계(None→Claude) 리셋 phase."""
        # 새 Claude 세션 시작(None→Claude) 시 세션 id 를 새로 부여하고 응답 교체 감지의
        # 기준을 비운다. (종전에는 토큰 누계도 여기서 0 으로 돌렸다 — pytmux-885 에서 걷었다.)
        if fr.new_cl and not fr.old_cl:
            # **거짓 경계 게이트(F3 벡터 4 + transient flap)**: 여기 오는 경로는 둘이다 —
            # ① 진짜 새 세션(셸에서 claude 기동/재기동) ② 같은 세션인데 claude_state 가
            # 한두 프레임 None 이었던 것(긴 busy 출력이 footer 를 샘플 밖으로 밀거나,
            # Claude 가 위조 화면을 그린 경우). ②에서 세션을 끊으면 세션 id 가 갈려
            # 한 세션이 조용히 조각난다.
            # 모델 래치가 2026-07-18 에 같은 이유로 fr.old_hdr 게이트를 받았고(아래),
            # 회계는 그때 빠져 있었다. _hdr_claude 는 30프레임 디바운스라 flap 에선
            # 여전히 True 이고 진짜 재기동만 False 까지 갔다 온다.
            # (session_id 가 아직 없으면 = 진짜 첫 감지이므로 게이트와 무관하게 부여.)
            #
            # **왜 old_hdr 단독으론 안 되는가**(실측으로 배움): 셸 프롬프트가 한 프레임
            # 보인 뒤 곧바로 claude 가 다시 뜨는 **진짜 빠른 재기동**도 old_hdr=True 다
            # (디바운스 30프레임). old_hdr 만으로 막으면 그 경우 회계가 옛 세션에 계속
            # 붙어 두 세션이 하나로 **병합**된다(종전 test_token_usage_logging 이 정확히 이
            # 시나리오를 못박고 있었다 · 그 시험은 토큰 DB 와 함께 pytmux-885 에서 걷었다). 그래서 애매할 때만 **대역외 근거**를 본다 —
            # 트랜스크립트 파일명(=Claude 가 부여한 sessionId)이 바뀌었으면 진짜 새
            # 프로세스다. 근거를 못 얻으면(경로 미해석·구버전) **종전 동작으로 통과** —
            # 옵션 A 와 같은 안전 비대칭(회계 미부착을 위조로 읽지 않는다).
            if (not fr.old_hdr or getattr(p, "_claude_session_id", None) is None
                    or self._xc_session_looks_new(p)):
                p._swap_peak = 0
                # 새 Claude 세션 경계: 세션 id 부여(계정은 아래에서 재감지).
                self._next_claude_session_id(p)
            # 모델 래치는 **확정 세션 종료**(디바운스 _hdr_claude 가 False 까지
            # 갔던)를 지나온 새 세션에서만 푼다(2026-07-16 도입, 2026-07-18 게이트
            # 추가). 새 세션은 다른 모델로 뜰 수 있어(기본값 복귀·`--model` 기동)
            # 풀어야 재감지되지만, **transient flap 에선 풀면 안 된다**: 긴 busy
            # 출력이 footer 를 화면 샘플 밖으로 밀어 claude_state 가 한두 프레임 None
            # 이 됐다 돌아오면 fr.old_cl=None→fr.new_cl 로 이 블록에 오는데(같은 세션),
            # 그때 래치를 풀면 /model 로 확인한 라이브 모델(opus)을 잃는다(제보 2026-07-18
            # 당시엔 프로브 기본값으로 되돌아갔고, pytmux-910 뒤로는 «모름» 으로 빈다 —
            # 화면 서명은 지나가면 다시 안 뜨므로 둘 다 틀린 표시다). flap 은 _hdr_claude
            # 가 30프레임 미스 전이라 여전히 True 이고, 진짜 재기동만 이전 세션이
            # _hdr_claude False 까지 갔다 온다(=fr.old_hdr False) — 종료 토큰
            # 주입을 _claude_really_exited 로 가드하는 것과 같은 '거짓 종료' 방어.
            if not fr.old_hdr:
                p._claude_model = None
                p._claude_model_cand = None
                p._claude_model_cand_n = 0
            # pytmux-799: 새 claude — 사용량 API 를 곧장(다음 루프 바퀴 ≤2초) 부르게 한다.
            # (getattr: 세션 경계 블록만 빌려 쓰는 시험 대역에는 이 메서드가 없다)
            _kick = getattr(self, "_kick_usage_api", None)
            if callable(_kick):
                _kick()
            p._claude_account = None
            p._claude_account_full = None
            # pytmux-415 ⑶: claude 가 **스스로 끈** fullscreen 을 사용자에게 말한다.
            # 새 세션 경계에서만 본다 — 이 순간이 「지금 뜬 claude 가 classic 이다」가
            # 확정되는 자리고, 프레임마다 설정 파일을 읽을 이유가 없다.
            self._notice_fullscreen_off()

    def _scan_account_model(self, fr, p):
        """계정 래치·모델 배지 phase.

        (종전 이름 `_scan_token_accounting` — 토큰 step/누계·토큰 DB 적재·트랜스크립트 토큰
        적재·토큰 진단 로그는 pytmux-885 에서 걷었다. 남은 계정은 훅 `claude-limit` 의
        `PYTMUX_ACCOUNT` 가 status `claude_account` 로 읽는다.)"""
        if fr.new_cl:
            # 계정 단서를 세션 first-seen 으로 고정(§3.5③). 세션 경계에서
            # None 으로 리셋되므로, 그 세션에서 **처음** 검출된 신뢰 계정만
            # 래치하고 이후 프레임의 검출로는 덮지 않는다. 한 Claude 프로세스=한 계정
            # 이므로 first-seen 이 의미상 정확하다. (수동 지정 `claude-token-account` 는
            # pytmux-885 에서 은퇴했다 — 시나리오 §13 Q7.)
            if p._claude_account is None:
                acct = claude_account(fr.txt)
                # footer 전체 표시용 비별칭 계정(같은 판정).
                acct_full = claude_account_full(fr.txt)
                if not acct:
                    # 폴백(요청 2026-06-12): 패널 자체 화면엔 계정 라벨이 안 떠 미식별이면,
                    # 사용량 API 가 알려 준 계정으로 채운다(한 머신=한 로그인 가정). 그것도
                    # 없거나 'unknown' 이면 None.
                    pa = (self._usage.get("account")
                          if isinstance(self._usage, dict) else None)
                    if pa and pa != "unknown":
                        acct = pa
                        acct_full = None   # 별칭만 → 전체 미상
                if acct:
                    p._claude_account = acct
                    p._claude_account_full = acct_full
            # M14c: 모델 배지(Opus 4.8 등) 갱신 — 마지막 본 값 유지.
            # 배지 서명(‘(… context)’/‘/model’)이 붙은 매치만 인정한다
            # (claude_model_badge). 전체 화면 스크랩이라, 대화/온보딩 본문의
            # 모델명 언급(예 "claude-fable-5")을 활성 모델로 오인해 상태줄이
            # 엉뚱한 모델로 튀던 것 방지(2026-07-04). 배지 없으면 마지막 본 값을
            # 지키고, 한 번도 못 봤으면 None(모름) — 그림자 프로브의 모델은 이 패널의
            # 것이 아니라 끌어오지 않는다(pytmux-910 · _update_claude_model).
            if self._update_claude_model(p, fr.txt, fr.now):
                fr.changed = True

    def _scan_response_swap(self, fr, p):
        """연속 busy 중 **다음 응답이 시작됐나**를 가린다 → `fr.swap`.

        busy footer 의 `↑/↓ N tokens` 는 **지금 응답 한 건**의 진행 수라 응답이 바뀌면 작은
        값에서 다시 오른다. 그래서 busy 가 이어지는 동안 그 수가 직전 최댓값보다 크게
        줄면(절반 이하 · 최소 50) idle 갭 없이 다음 응답이 시작된 것이다 — 뒤의 프롬프트
        승격이 그 순간을 «지금 처리 중인 프롬프트» 를 넘기는 경계로 쓴다.

        ⛔ **세지 않는다.** 수는 이 프레임의 경계 판정에만 쓰고 어디에도 쌓거나 싣지
        않는다. 종전에는 토큰 회계(`tokens.step`)가 같은 규칙으로 응답별 최댓값을 누계에
        «확정» 하면서 그 확정을 이 경계로도 내놨다 — 회계를 걷으면서(pytmux-885) 경계 판정만
        여기 남겼다. busy 가 아니면 기준을 비운다(응답 종료는 busy→idle 경계가 맡는다)."""
        if fr.new_cl != "busy":
            p._swap_peak = 0
            return
        running = claude_running_tokens(fr.txt)
        if running is None:
            return
        peak = getattr(p, "_swap_peak", 0)
        if peak > 0 and running < peak - max(50, peak // 2):
            fr.swap = True
            peak = 0
        p._swap_peak = max(peak, running)

    def _scan_prompt_promotion(self, fr, p):
        """큐된 프롬프트 승격(#4)·화면 프롬프트 반영(§10 #19) phase.

        **fr.swap 을 읽는다**(연속 busy 중 급감 = 다음 응답 시작 경계)."""
        # 큐된 프롬프트 승격(#4): 헤더는 "지금 처리 중인 프롬프트"를 보여야
        # 한다. busy 중 입력한 프롬프트는 _track_prompt 가 pending_prompts 에
        # 쌓아 뒀다(last_prompt 즉시 안 바꿈). 응답 경계 — ① busy→non-busy(응답
        # 종료) 또는 ② 연속 busy 중 running 토큰 급감(fr.swap = 다음 응답
        # 시작) — 에서 큐의 다음 프롬프트를 last_prompt 로 승격한다.
        if p._claude is None:
            if p.pending_prompts:
                p.pending_prompts.clear()
            p._busy_exit_miss = 0   # §3.4 라치 해제(세션 종료)
            # Claude 세션 종료 → 권한모드 관측/목표 비움(§10 item 2)
            if p._perm_mode is not None or p._perm_target is not None:
                p._perm_mode = None
                p._perm_target = None
            # bypass 가용성도 리셋 — 다음 세션은 위험 플래그 없이 떴을 수 있다.
            p._bypass_seen = False
        else:
            # 잠깐 스피너가 사라진 경우와 실제 완료를 한 틱의 안정 시간으로 가른다.
            exit_now = (fr.old_cl == "busy" and fr.new_cl != "busy")
            if exit_now and fr.new_cl == "idle":
                p._busy_exit_miss = 1
                p._busy_exit_since = fr.now
                boundary = False
            elif p._busy_exit_miss and fr.new_cl == "idle":
                boundary = _elapsed_frames(p._busy_exit_since, fr.now) >= 2
                if boundary:
                    p._busy_exit_miss = 0
            else:
                p._busy_exit_miss = 0
                boundary = exit_now
            if not boundary and fr.swap and fr.new_cl == "busy":
                boundary = True
            if boundary and p.pending_prompts:
                p.last_prompt = p.pending_prompts.pop(0)
                fr.changed = True
        # 데스크탑 앱 원격제어 등 입력 경로(_track_prompt)를 안 거친 프롬프트
        # 반영(§10 #19): 화면 transcript 에서 최신 사용자 프롬프트를 best-effort
        # 추출해, 입력으로 안 잡힌(last_prompt 와 다르고 승격 대기 큐에도 없는)
        # 경우에만 헤더를 갱신한다. 로컬 입력은 _track_prompt 가 제출 즉시
        # last_prompt/pending 큐에 남기므로 여기 가드에 걸려 중복되지 않는다.
        # 화면 파싱은 best-effort 라 보수적으로 매칭한다.
        if fr.new_cl:
            sp = claude_prompt(fr.txt)
            if (sp and sp != p.last_prompt
                    and sp not in p.pending_prompts[-5:]):
                p.last_prompt = sp
                fr.changed = True

    def _scan_claude(self, sess, win, *, now=None) -> bool:
        """모든 탭 패널의 Claude 상태/사용량을 화면 텍스트(screen.display)로 갱신
        하고, **비활성 탭**의 busy→idle(작업 완료) 전이를 감지해 `has_claude_done`
        를 세운다(#22). 활성 윈도우만이 아니라 전체를 훑는 이유는 백그라운드 탭의
        완료를 알리기 위해서다. 상태가 바뀌면 True 반환."""
        changed = False
        now = time.monotonic() if now is None else now
        active, previews = _watched_tabs(self, sess, win)
        for t in sess.tabs:
            w = t.window
            visible = w is active or t.wid in previews
            for p in w.panes():
                # 기록은 PTY 출력이 멎은 뒤에도 자란다.
                if p._claude:
                    self._xc_refresh_prompt_anchors(p)
                if getattr(p, "_xc_meta_dirty", False):
                    p._xc_meta_dirty = False
                    changed = True
                # 출력이 멎어도 완료·헤더·프롬프트·모델의 확정과 경고 해제는 진행한다.
                pending = ((p._was_busy and p._claude == "idle"
                            and p._idle_frames < _DONE_IDLE_FRAMES)
                           or (p._hdr_claude and not p._claude)
                           or p._busy_exit_miss > 0 or p._fmt_unknown
                           or p._claude_model_cand is not None)
                if p._feed_seq == p._scan_seq and not pending:
                    continue
                # 기한까지 출력 차례를 소비하지 않는다. 탭을 다시 보거나 자동
                # 입력·확정이 걸린 경우에는 다음 flush에서 바로 최신 화면을 읽는다.
                if (not visible and p._claude and not pending and p._scan_seq >= 0
                        and not (self.claude_auto_yes or p.prompt_clear_mode
                                 or p._perm_target or p._pending_rename or p.pending_prompts)
                        and now + 1e-9 < getattr(p, "_claude_scan_after", 0.0)):
                    # 100ms 안에 시작하고 끝나는 턴도 있다. 작업 신호가 바뀌면
                    # 즉시 전체 판정을 거친다. 같은 출력의 예비 확인도 한 번만 한다.
                    if getattr(p, "_claude_deferred_seq", None) == p._feed_seq:
                        continue
                    txt = _live_screen_text(p)
                    if claude_busy_signal(txt, txt.lower()) == (p._claude == "busy"):
                        p._claude_deferred_seq = p._feed_seq
                        continue
                p._claude_scan_after = now + _BACKGROUND_SCAN_SEC
                p._scan_seq = p._feed_seq
                txt = _live_screen_text(p)
                old_cl = p._claude
                new_cl = claude_state(txt)
                if new_cl is None and old_cl == "idle":
                    # pytmux-861 결함 E — 자동완성 목록·붙여넣기 안내가 모드 footer 를 덮은 프레임. 커서가
                    # 아직 Claude 입력박스 안이면 입력 대기를 잇는다(새로 Claude 를 «만들지» 는 않는다).
                    try:
                        if claude_box_holds_cursor(txt.split("\n"), p.screen.cursor.y):
                            new_cl = "idle"
                    except Exception:
                        pass
                if (new_cl is None and p._turn_open and p._hdr_claude
                        and claude_select_panel(txt)):
                    # pytmux-724: 질문·권한 확인 화면이다. 턴은 안 끝났다. 여기서 놓치면 블록 행이
                    # 질문이 뜨기 전 자리에 얼고 상태줄 배지가 사라진다. idle 로 두지는 않는다 —
                    # idle 에 글자를 넣는 자동 동작이 질문에 답하게 된다.
                    new_cl = "busy"
                # 아래 _hdr_claude 갱신(new_cl→True) **전** 값 — '확정 세션 종료'
                # (디바운스 _hdr_claude=False)를 지나왔는지 판별용(모델 래치 해제 게이트,
                # 2026-07-18). 갱신 후엔 recovery 프레임에서 항상 True 라 flap↔재기동을
                # 못 가른다.
                old_hdr_claude = p._hdr_claude
                if not new_cl and not old_hdr_claude:
                    p._psel_vim = False
                elif new_cl and "-- " in txt and not getattr(p, "_psel_vim", False):
                    from .promptvim import UNKNOWN, screen_mode
                    p._psel_vim = screen_mode(txt.split("\n"), p.screen.cursor.y) != UNKNOWN
                # 분할된 phase 들이 주고받는 프레임 상태(위 지역변수와 같은 값 —
                # 아직 인라인으로 남은 코드가 지역변수를 쓰므로 둘을 함께 둔다).
                fr = _ScanFrame(txt, old_cl, new_cl, old_hdr_claude, now)
                # §3.7: 파서가 상태를 못 읽는데 Claude 가 실제 실행 중이면(throttle 된
                # fg 검사) '포맷 미인식' 경고를 세워 추적 중단을 가시화한다.
                if self._update_fmt_unknown(p, new_cl is not None):
                    changed = True
                # 조직 관리 설정 승인 화면(부팅 차단) 자동 통과 phase — Claude 로
                # 인식되기 **전**(footer 없음) 화면이라 new_cl 게이트 밖에 둔다.
                self._scan_managed_settings(p, txt)
                # auto mode 패널의 권한 확인 자동 «예» 확정 phase(pytmux-475) —
                # 그 상자가 뜬 프레임은 footer 가 없어 claude_state 가 None 이다.
                # new_cl 게이트 안에 두면 영영 안 돈다.
                self._scan_auto_yes(p, txt)
                # (화면에 뜬 /usage 패널·footer 인라인 한도를 `_usage` 로 긁던 phase 는
                #  pytmux-880 에서 걷었다 — 한도 배지의 출처는 OAuth 사용량 API 하나다.)
                # 사용량 표시는 Claude 세션이 살아 있는 동안 유지한다(#5): 화면에서
                # 토큰 문구가 잠시 사라져도(스크롤 등) 마지막 값을 보존하고, 세션이
                # 끝나면(claude None) 비운다.
                if new_cl:
                    # ctx% 는 이 패널 화면의 footer 표기에서만 읽는다(pytmux-880 · G3).
                    u = claude_usage(txt)
                    # pytmux-965: 환영 배너 = 빈 컨텍스트(/clear 직후). 그 화면에 ctx 문구가
                    # 없으면 붙든 옛 세션 값을 버린다(안 그러면 /clear 뒤에도 ctx:95% 가 남는다).
                    new_use = u if u is not None else (
                        None if claude_welcome(txt) else p._claude_usage)
                else:
                    new_use = None
                if new_cl != p._claude or new_use != p._claude_usage:
                    if new_cl != p._claude:
                        # 블록 프레임은 화면 dirty 경로에서 보낸다. 상태 스캔은 그 뒤에 돈다.
                        p.dirty = True
                    p._claude = new_cl
                    p._claude_usage = new_use
                    changed = True
                # pytmux-714: esc 로 끊긴 턴은 idle 로 보이지만 탭에는 「멈춤」을 보인다.
                intr = new_cl == "idle" and claude_interrupted(txt)
                if intr != getattr(p, "_claude_interrupted", False):
                    p._claude_interrupted = intr
                    changed = True
                # 헤더 예약(#1)용 디바운스: Claude 로 보이면 즉시 True, 아니면 연속
                # _HDR_CLAUDE_MISS 프레임 뒤에야 False. raw `_claude` 깜빡임이 헤더
                # 예약을 토글해 PTY 가 ±1 행 리사이즈를 반복(원격 화면 한 줄 떨림)
                # 하는 것을 막는다(API 에러 게이트 등 안정 신호 소비자가 읽음).
                if new_cl:
                    p._hdr_claude = True
                    p._hdr_claude_miss = 0
                elif p._hdr_claude:
                    if not p._hdr_claude_miss:
                        p._hdr_missing_since = now
                    p._hdr_claude_miss = _elapsed_frames(p._hdr_missing_since, now)
                    if p._hdr_claude_miss >= _HDR_CLAUDE_MISS:
                        p._hdr_claude = False
                        self._xc_apply_path(p, None)
                        p._xc_resolve_n = 0
                        p._xc_resolve_epoch = getattr(p, "_xc_resolve_epoch", 0) + 1
                        # pytmux-475: 다음 claude 는 다른 권한모드로 뜰 수 있다 —
                        # 앵커드 관측을 비워 새 세션이 제 footer 로 다시 무장하게 한다.
                        p._perm_seen = None
                # 세션 경계 phase(분할): 새 세션 리셋·종료 시 예약 해제.
                self._scan_session_boundary(fr, p)
                # 수동 /clear 감지: 이미 Claude 세션 중(old_cl)인데 환영 배너가 **새로**
                # 뜨면(빈 컨텍스트) 세션을 새 세션으로 끊는다(pytmux 자동화 _pc_advance 를
                # 안 타는 사용자 직접 /clear). 배너가 머무는 동안은 _welcome_seen 으로 1회만. 신규 시작(old_cl 없음)은 위 None→Claude 가 처리.
                wel = claude_welcome(txt)
                if wel and not p._welcome_seen and old_cl:
                    promptblocks.latch_clear(p)
                    # /clear 는 같은 프로세스에서 새 JSONL 을 열 수 있다.
                    p._xc_anchor_next = 0
                    p._xc_resolve_n = 0
                    p._xc_resolve_epoch = getattr(p, "_xc_resolve_epoch", 0) + 1
                    self._reset_claude_session(p)
                    changed = True
                p._welcome_seen = wel
                # 계정·모델 phase(분할).
                self._scan_account_model(fr, p)
                # 응답 교체 감지 phase — fr.swap 을 만든다(토큰은 세지 않는다 · pytmux-885).
                self._scan_response_swap(fr, p)
                # (M18-B 의 limit 진입 시 5h 상한 학습(_learned_5h_cap)은 S6 T3 에서
                #  분모 근사 폐기와 함께 제거 — 5h% 는 이제 /usage 실측만 따른다.)
                # 프롬프트 승격 phase(분할) — fr.swap 을 응답 경계로 읽는다.
                self._scan_prompt_promotion(fr, p)
                # 완료 감지(idle 안정)·자동 리드로우·완료 알림 phase — 로드맵 #1
                # God-분할로 _scan_done_and_redraw 추출(동작 불변).
                if self._scan_done_and_redraw(p, t, w, win, old_cl, new_cl, txt, now):
                    changed = True
                # idle 자동개입 phase(리네임/권한모드) — 로드맵 #1
                # God-분할로 _scan_idle_actions 추출(동작 불변).
                if self._scan_idle_actions(p, txt, new_cl):
                    changed = True
                # 프롬프트 단위 클리어 모드(#9): busy→idle(응답 완료) 경계에서
                # doc→/clear 상태기계를 한 단계 전진한다(사용자가 명시 활성화한 수동 모드).
                if old_cl == "busy" and new_cl == "idle" and p.prompt_clear_mode:
                    self._pc_advance(p)
                # M17(T7) 표시 경고 갱신 phase(로드맵 #1 God-분할 — _scan_warnings
                # 로 추출, 동작 불변).
                if self._scan_warnings(p, new_cl):
                    changed = True
                # 분할 phase 들이 세운 변화를 합류시킨다(프레임 끝에서 한 번).
                if fr.changed:
                    changed = True
        return changed

    @staticmethod
    def _tab_claude(tab) -> str | None:
        """탭 내 패널들의 Claude 상태를 합쳐 대표 상태 반환(limit>busy>interrupted>idle).

        `interrupted`(pytmux-714)는 탭 집계에만 있는 값이다 — 패널의 `_claude` 는 idle 이고
        `_claude_interrupted` 가 그 위에 「esc 로 끊긴 채」를 얹는다. 다른 패널이 아직
        돌고 있으면(busy) 그쪽이 앞선다 — 탭은 「지금 무엇이 일어나고 있나」를 먼저 말한다."""
        pri = {"limit": 4, "busy": 3, "interrupted": 2, "idle": 1}
        best, score = None, 0
        for p in tab.window.panes():
            s = p._claude
            if s == "idle" and getattr(p, "_claude_interrupted", False):
                s = "interrupted"
            if s and pri[s] > score:
                best, score = s, pri[s]
        return best

    # (상태줄 계정 Σ 의 재료 `_account_token_total`·`_account_token_total_xc` 는 pytmux-885
    #  에서 토큰 회계와 함께 걷었다 — status 에 `claude_tokens` 가 더는 없다.)

    def _usage_text(self, p):
        """M18-A: 상태줄 컨텍스트 표시 — 이 패널 화면의 footer 에서 읽은 그대로(`ctx:N%` ·
        `ctx:N%/1M` · 배지만 있으면 `1M ctx`). 상태줄 규칙(`statusbadges`)은 `ctx` 로 시작하는
        것만 그린다(G3 · pytmux-923).

        (배지만 있을 때 세션 토큰 누계/윈도우로 짓던 근사 `ctx:~N%/1M` 은 pytmux-885 에서 토큰
        회계와 함께 걷었다 — 시나리오 §2.1 «화면에서만 읽는다».)"""
        if p is None:
            return None
        seen = p._claude_usage or None
        if seen and seen.startswith("ctx"):
            return seen
        # 화면에 컨텍스트 글이 없다(전체화면 Claude 등 · pytmux-1107) — 이 패널 기록의 마지막 응답이
        # 실은 입력 토큰을 보인다(`ctx:184k`). 퍼센트가 아니다: 창 크기는 기록에 없다.
        meta = getattr(p, "_xc_meta", None)
        return (ctx_tokens_text(meta[1]) if meta else None) or seen

    def _model_text(self, p):
        """상태줄 모델 — 화면 서명으로 굳힌 값이 먼저이고, 한 번도 못 봤으면 이 패널 기록의 마지막
        응답이 말한 모델이다(pytmux-1107). 그림자 프로브의 모델은 끌어오지 않는다(pytmux-910)."""
        if p is None:
            return None
        if p._claude_model:
            return p._claude_model
        meta = getattr(p, "_xc_meta", None)
        return claude_model_from_id(meta[0]) if meta else None

    def _tok5h_pct(self, p, _total=None):
        """세션(5h) 한도 근접도 %(int)|None — **실측만**(S6 T3).
        OAuth 사용량 API 값(`self._usage` · pytmux-880 부터 유일한 출처)이 있으면 그 세션 %
        를 그대로, 없으면 None(지어내지 않음). 과거 ② 분모 근사(token_budget_5h 설정/
        limit 관측 학습 _learned_5h_cap 기반 total/cap)는 실측 1차화로 죽은 코드가
        돼 폐기했다(2026-06-10 사용자 결정, 시나리오 §7-3) — 근사가 실측과 섞여
        보이던 모순(999%/5h 류)도 함께 사라진다. 둘째 인자는 옛 호출부 호환용으로만 남고
        읽지 않는다(그 값 — 계정 토큰 합계 — 은 pytmux-885 에서 걷었다)."""
        if p is None or not p._claude:
            return None
        # ⛔ 패널별 5h%(statusline 다리)와 「계정이 다르면 숨김」은 pytmux-880 에서 걷었다
        #   (시나리오 §13 Q7 — 배지는 상태줄 한 곳에 서버 계정의 값 하나를 보인다).
        u = self._usage
        if not (u and isinstance(u.get("session"), dict)
                and u["session"].get("pct") is not None):
            return None
        return int(u["session"]["pct"])              # M19 실측 — 분자/분모 불필요

    def _week_sonnet_pct(self, p):
        """주간 **Sonnet only** 한도 % (int)|None — /usage 실측만. 활성 모델이
        Sonnet 일 때 5h 세션%(모델 통합값이라 모델별 측정 불가) 대신 보인다
        (2026-06-16 사용자 결정). Anthropic /usage 는 모델별 분리를 주간 'Sonnet
        only' 에만 제공한다(API 의 `seven_day_sonnet`)."""
        if p is None or not p._claude:
            return None
        u = self._usage
        if not (u and isinstance(u.get("week_sonnet"), dict)
                and u["week_sonnet"].get("pct") is not None):
            return None
        return int(u["week_sonnet"]["pct"])

    def _any_claude_pane(self) -> bool:
        """살아 있는 패널 중 Claude 세션이 하나라도 있으면 True(사용량 API 의 문지기)."""
        return any(getattr(p, "_claude", None) for p in self._all_panes())

    # 패널 밖(별도 터미널)에서 Claude 를 쓴 흔적을 «최근» 으로 보는 창(초). 종전에는 이 값이
    # 설정 `usage_refresh_sec`(기본 600)를 따랐다 — 그 설정은 숨은 프로브의 주기라 프로브와
    # 함께 은퇴했고(pytmux-880), 창은 그 기본값으로 굳혔다.
    _USAGE_API_ACTIVITY_WINDOW = 600.0

    @staticmethod
    def _usage_activity(window):
        # 파일 시스템 응답이 멎어도 asyncio.run의 기본 실행기 종료가 기다리지 않게
        # PTY 닫기와 같이 데몬 스레드에서 실행한다. 서버 객체는 건네지 않는다.
        result = Future()

        def read():
            try:
                cwd = transcript.recent_activity_cwd(window, time.time())
            except Exception:
                cwd = None
            result.set_result(cwd is not None)

        threading.Thread(target=read, name="claude-activity", daemon=True).start()
        return asyncio.wrap_future(result)

    async def _usage_api_allowed(self) -> bool:
        """사용량 API 를 불러도 되는가 — `usage_api_loop` 의 문지기(pytmux-880 에서 옛 이름
        `_usage_probe_allowed` 를 바꿨다). 살아 있는 로컬 Claude 패널이 있거나, 최근 창 안에
        트랜스크립트 활동이 있으면 True. 후자는 **패널 밖(별도 터미널)에서 Claude 를 쓰는
        경우**다. Claude 를 안 쓰는 사람의 토큰은 읽지 않는다."""
        if self._any_claude_pane():
            return True
        pending = getattr(self, "_usage_activity_pending", None)
        if pending is None or pending.done():
            pending = self._usage_activity_pending = self._usage_activity(
                self._USAGE_API_ACTIVITY_WINDOW)
        # 한 대기자의 취소가 나머지 대기자의 탐색을 취소하면 안 된다.
        recent = await asyncio.shield(pending)
        # 외부 활동은 패널·세션에 귀속되지 않는다. 로컬 상태는 지금 다시 본다.
        return self.running and (recent or self._any_claude_pane())

    # ---- pytmux-799: Anthropic OAuth 사용량 API(유일한 출처 · pytmux-880) ----
    # Claude 패널이 처음 보이는 순간 곧장 1회, 그 뒤 Claude 가 있는 동안 _USAGE_API_INTERVAL
    # 마다. 실패하면 물러서고 그동안 배지는 마지막 값(없으면 `?%`)으로 남는다 — ⛔ 폴백은
    # 없다(숨은 `/usage` 프로브 · statusline 다리 · 화면 스크랩은 pytmux-880 에서 걷었다).
    # 사용자가 직접 부른 갱신(`claude-usage` · action `refresh_usage`)은 `force` 로 주기·물러섬을
    # 무시한다. 토큰 규율은 usageapi 머리말.
    _USAGE_API_INTERVAL = 60.0       # 정상 갱신 주기(초) — 한도% 는 분 단위로 움직인다
    _USAGE_API_KICK_MIN = 10.0       # 새 세션 kick 사이 최소 간격(초) — flap 이 호출을 몰지 않게
    _USAGE_API_TICK = 2.0            # 루프가 «때가 됐나» 를 보는 간격(초)
    _USAGE_API_HOLD = {"no_token": 300.0, "expired": 30.0, "auth": 300.0,
                       "rate_limited": 300.0, "network": 60.0, "http": 120.0,
                       "shape": 1800.0, "disabled": 3600.0}
    _USAGE_API_HOLD_MAX = 1800.0

    def _usage_api_due(self, now=None) -> bool:
        now = time.monotonic() if now is None else now
        if getattr(self, "_usage_api_busy", False):
            return False
        if now < getattr(self, "_usage_api_hold_until", 0.0):
            return False
        last = getattr(self, "_usage_api_last", None)
        return last is None or (now - last) >= self._USAGE_API_INTERVAL

    def _kick_usage_api(self):
        """새 Claude 세션 경계 — 다음 루프 바퀴(≤2초)가 곧장 부르게 한다. 물러서 있으면
        (토큰 없음·429) 그 결정을 존중한다. footer 가 한두 프레임 사라졌다 돌아오는 flap 도
        이 자리를 지나므로, 방금(_USAGE_API_KICK_MIN 안) 불렀으면 당기지 않는다."""
        last = getattr(self, "_usage_api_last", None)
        if last is None or time.monotonic() - last >= self._USAGE_API_KICK_MIN:
            self._usage_api_last = None

    async def refresh_usage_api(self, force: bool = False) -> bool:
        """API 를 한 번 부른다. 값을 받았으면 True. `force` 는 주기·물러섬을 무시한다
        (사용자가 직접 부른 갱신). 중복 호출은 False."""
        from . import usageapi
        if usageapi.disabled() or getattr(self, "_usage_api_busy", False):
            return False
        if not force and not self._usage_api_due():
            return False
        self._usage_api_busy = True
        self._usage_api_last = time.monotonic()
        self._usage_api_calls = getattr(self, "_usage_api_calls", 0) + 1
        try:
            loop = asyncio.get_event_loop()
            u = await loop.run_in_executor(None, usageapi.query)
        except usageapi.UsageApiError as e:
            self._usage_api_fails = getattr(self, "_usage_api_fails", 0) + 1
            base = self._USAGE_API_HOLD.get(e.kind, 300.0)
            hold = min(self._USAGE_API_HOLD_MAX,
                       base * (2 ** min(self._usage_api_fails - 1, 5)))
            self._usage_api_hold_until = time.monotonic() + hold
            if getattr(self, "_usage_api_err_kind", None) != e.kind:
                self._usage_api_err_kind = e.kind     # 종류가 바뀔 때만 한 줄(토큰은 안 싣는다)
                if e.kind not in ("disabled", "no_token"):
                    self._log_error("usage_api", e.kind, exc=False)
            return False
        except Exception:
            self._usage_api_hold_until = time.monotonic() + 300.0
            self._log_error("usage_api")
            return False
        finally:
            self._usage_api_busy = False
        self._usage_api_fails = 0
        self._usage_api_hold_until = 0.0
        self._usage_api_err_kind = None
        prev = self._usage if isinstance(self._usage, dict) else {}
        if prev.get("model") and "model" not in u:
            u["model"] = prev["model"]
        if "account" not in u and prev.get("account"):
            u["account"] = prev["account"]
        # (값이 바뀐 순간을 토큰 DB 의 `limits` 표에 적던 `_record_usage_snapshot` 은 pytmux-885
        #  에서 DB 와 함께 걷었다 — 시나리오 §4 ⑧.)
        self._usage = u
        self._usage_ts = time.time()
        for s in list(self.sessions.values()):
            self._broadcast_session(s)
        return True

    async def usage_api_loop(self):
        """플러그인 server_background 의 곁 태스크. Claude 가 보이거나 최근 활동이 있는
        동안만 부른다 — 안 쓰는 사람의 토큰을 읽지 않는다."""
        from . import usageapi
        while self.running:
            try:
                if not usageapi.disabled() and self._usage_api_due() \
                        and await self._usage_api_allowed():
                    await self.refresh_usage_api()
            except asyncio.CancelledError:
                raise
            except Exception:                        # noqa: BLE001 — 한 바퀴가 루프를 죽이지 않게
                self._log_error("usage_api_loop")
            await asyncio.sleep(self._USAGE_API_TICK)

    @staticmethod
    def _track_prompt(pane: Pane, data: bytes):
        r"""입력 바이트에서 현재 (멀티라인) 프롬프트를 누적하고 **제출(Enter=\r)** 시
        last_prompt(헤더 표시)로 확정한다. CSI/ESC 시퀀스는 건너뛰고(화살표 등),
        bracketed paste 본문은 포함한다.

        멀티라인: Shift+Enter(또는 Ctrl+J)는 LF(`\n`)를 보내 **줄바꿈만** 하고 제출은
        안 한다 — 이때는 버퍼에 개행으로 이어 붙여, 한 번에 입력된 여러 줄이 **한 개의**
        제출 단위가 되게 한다. 제출은 오직 CR(`\r`)만(docs: Enter→`\r`, Shift+Enter→
        `\n`). Enter 가 `\r\n` 으로 와도 `\r` 에서 확정하고 뒤따르는 `\n` 은 빈 버퍼라
        무시된다."""
        text = data.decode("utf-8", "ignore")
        buf = pane._inbuf
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":                 # ESC: 제어 시퀀스 건너뜀
                i += 1
                if i < n and text[i] == "[":
                    i += 1
                    while i < n and not (0x40 <= ord(text[i]) <= 0x7e):
                        i += 1
                    i += 1
                else:
                    i += 1
                continue
            if ch == "\n":                   # Shift+Enter/Ctrl+J: 프롬프트 안 줄바꿈
                buf += "\n"                  # 제출 아님 — 누적만(멀티라인 한 항목 유지)
            elif ch == "\r":                 # Enter: 제출 경계 → 누적분을 한 항목으로 확정
                line = buf.strip()
                if line:
                    # 헤더용 last_prompt(#4): 이전 프롬프트가 아직 처리중(busy)이면
                    # 즉시 덮지 말고 pending 큐에 쌓는다 — _scan_claude 가 응답 경계에
                    # 다음 프롬프트를 승격한다(헤더 = "지금 처리 중인 프롬프트").
                    # busy 가 아니면(idle/None/limit) 곧장 확정. 헤더는 한 줄이라
                    # 개행을 공백으로 접어 셀 렌더가 깨지지 않게 한다.
                    head_line = line.replace("\n", " ")
                    if pane._claude == "busy":
                        pane.pending_prompts.append(head_line)
                    else:
                        pane.last_prompt = head_line
                buf = ""
            elif ord(ch) in (8, 127):        # backspace
                buf = buf[:-1]
            elif ord(ch) >= 32:
                buf += ch
            i += 1
        pane._inbuf = buf[-500:]

    # ---- 서버 런타임 상태(server_init 훅) ----
    # (토큰 사용량 영속 저장(#7, SQLite) — DB 경로 고르기 · 옛 자리 DB 이관 · 형제 임시 DB 청소 ·
    #  JSONL 일회 임포트 · 응답별 확정 토큰 적재 — 은 pytmux-885(토큰 은퇴 B6)에서 걷었다.
    #  서버는 DB 를 열지 않고 `db/` 디렉터리를 만들지 않으며, 옛 플러그인 디렉터리의 DB 를
    #  복사해 오지 않는다. 디스크에 남은 DB 파일은 사용자의 기록이라 지우지 않는다(시나리오 §5.5).)
    def _init_claude_state(self):
        """server_init 훅이 부른다 — Claude 서버 런타임 상태를 설치한다.

        (종전 이름 `_init_token_state` — 토큰 DB 연결·세션 번호 시드 플래그는 pytmux-885 에서
        걷었다.)"""
        # S6 T3: 마지막 실측(OAuth 사용량 API) 수신 시각 — 표시층 stale 표기(`usage_age_sec`).
        # _usage(값)는 코어 잔류 초기화(§1.4)지만 ts 는 플러그인 소유.
        self._usage_ts = None
        # pytmux-415 ⑶: claude 가 fullscreen 을 끈 기록 중 **이미 말한** 것의 at(ms).
        # None = 아직 안 말했다(또는 기록이 걷혀 되돌렸다). _notice_fullscreen_off 참조.
        self._fullscreen_off_said = None

    def _xc_resolve_path(self, pane, on_ready=None):
        """패널의 트랜스크립트(`~/.claude/projects/<proj>/*.jsonl`) 경로를 캐시·주기
        재해석한다(§10-D P3, 없으면 None). lsof/ps 후손 탐색이 비싸 한 번 잡은 경로를
        _XC_RESOLVE_FRAMES 조회 동안 패널에 캐시하고, 카운트가 0일 때만(첫 호출 포함)
        다시 해석한다 — claude 재기동으로 경로가 바뀌면 프롬프트 앵커를 비운다.
        1차=pid→열린 jsonl(견고), 2차=cwd→최신 mtime 폴백."""
        pid = self._pane_shell_pid(pane)
        if pid != getattr(pane, "_xc_resolve_pid", pid):
            self._xc_apply_path(pane, None)
            pane._xc_resolve_n = 0
        pane._xc_resolve_pid = pid
        n = getattr(pane, "_xc_resolve_n", 0)
        if n > 0:
            pane._xc_resolve_n = n - 1
            return getattr(pane, "_xc_path", None)
        if on_ready is not None:
            waiting = getattr(pane, "_xc_on_resolved", None)
            if waiting is None:
                waiting = pane._xc_on_resolved = []
            if on_ready not in waiting:
                waiting.append(on_ready)
        if getattr(pane, "_xc_resolving", False):
            return getattr(pane, "_xc_path", None)   # 해석 중 — 그동안은 캐시
        epoch = getattr(pane, "_xc_resolve_epoch", 0)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:                    # 루프 밖(도구·생성기) — 동기로 해도 된다
            return self._xc_apply_path(pane, self._xc_find_path(pane, pid))
        # ⛔ 해석은 **루프 스레드에서 돌지 않는다**(pytmux-34 #5). `find_transcript` 는
        # POSIX 에서 `ps`·`lsof` 를 동기로 부르고(각 타임아웃 3초) `lsof -p` 는 부하에서
        # 수백 ms~수 초가 걸린다 — 그동안 모든 클라의 프레임과 입력 에코가 멎었다
        # (Claude 패널 6개면 분당 6회). executor 로 넘기고, 결과는 루프 스레드의 완료
        # 콜백에서 반영한다.
        pane._xc_resolving = True
        try:
            fut = loop.run_in_executor(None, self._xc_find_path, pane, pid)
        except Exception:
            pane._xc_resolving = False
            return getattr(pane, "_xc_path", None)

        def _done(f, pane=pane):
            pane._xc_resolving = False
            if f.cancelled():
                return
            try:
                new = f.result()
            except Exception:
                new = None
            if (pid != self._pane_shell_pid(pane)
                    or epoch != getattr(pane, "_xc_resolve_epoch", 0)):
                return
            self._xc_apply_path(pane, new)
            for cb in getattr(pane, "_xc_on_resolved", None) or ():
                try:
                    cb()
                except Exception:
                    pass
            pane._xc_on_resolved = None
        fut.add_done_callback(_done)
        return getattr(pane, "_xc_path", None)

    def _xc_find_path(self, pane, pid):
        """(executor 스레드) 패널 cwd + 트랜스크립트 경로 해석 — 블로킹 부분 전부."""
        try:
            cwd = self._pane_cwd(pane)
        except Exception:
            cwd = None
        return transcript.find_transcript(pid, cwd)

    def _xc_apply_path(self, pane, new_path):
        """(루프 스레드) 해석 결과를 패널 캐시에 반영한다."""
        old = getattr(pane, "_xc_path", None)
        if new_path != old:
            pane._xc_anchor_file = None
            pane._xc_anchor_next = 0
            promptblocks.set_anchor_prompts(pane, None)
            # 다른 기록 = 다른 세션이다. 옛 세션의 모델·컨텍스트를 끌고 가지 않는다(pytmux-1107).
            if getattr(pane, "_xc_meta", None) is not None:
                pane._xc_meta = None
                pane._xc_meta_dirty = True
        pane._xc_path = new_path
        # 첫 제출 때 파일이 생기는 경우를 위해 경로가 없으면 더 일찍 재시도한다.
        pane._xc_resolve_n = _XC_RESOLVE_FRAMES if new_path else 4
        return new_path

    def _xc_refresh_prompt_anchors(self, pane):
        """패널별 증분 읽기. 파일을 읽는 동안 서버는 직전 스냅샷을 쓴다."""
        now = time.monotonic()
        if (now < getattr(pane, "_xc_anchor_next", 0)
                or getattr(pane, "_xc_anchor_job", None) is not None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        pane._xc_anchor_next = now + _XC_ANCHOR_INTERVAL
        path = self._xc_resolve_path(pane)
        if not path:
            return
        turnfile = getattr(pane, "_xc_anchor_file", None)
        pid = self._pane_shell_pid(pane)
        if turnfile is None:
            turnfile = pane._xc_anchor_file = turns.TurnFile(path)
        previous = promptblocks.anchor_prompts(pane)
        try:
            future = loop.run_in_executor(None, turnfile.refresh_prompts, previous)
        except RuntimeError:
            return
        pane._xc_anchor_job = future

        def apply(future):
            pane._xc_anchor_job = None
            if future.cancelled():
                return
            try:
                prompts = future.result()
            except Exception:
                return
            if (getattr(pane, "_xc_anchor_file", None) is turnfile
                    and self._pane_shell_pid(pane) == pid):
                promptblocks.set_anchor_prompts(pane, prompts)
                # 마지막 응답의 모델·컨텍스트(pytmux-1107) — 바뀌었으면 다음 스캔이 status 를 낸다.
                meta = turnfile.parser.meta
                if meta != getattr(pane, "_xc_meta", None):
                    pane._xc_meta = meta
                    pane._xc_meta_dirty = True

        future.add_done_callback(apply)

    # (트랜스크립트 토큰 증분 적재 `_xc_tail_pane`·`_xc_offload_read`·`_xc_apply_tail`·
    #  `_xc_backfill_accounts` · status 누계 `_xc_totals_for_status` · 토큰 진단 로그
    #  `set_token_debug`·`_log_token_debug` · 한도 스냅샷 `_record_usage_snapshot` · 닫힌 패널
    #  토큰 이월 `_carry_tokens_on_close` 는 pytmux-885(토큰 은퇴 B6)에서 걷었다.)

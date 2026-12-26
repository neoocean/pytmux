"""claude-code 플러그인 — Claude Code 관련 기능 모음.

기능은 늘 실린다(`features.FEATURE_PACKAGES`). 코어는 이 패키지를 `featurecalls_*`·
`clientfeatures` 의 모듈 함수 호출로만 닿는다. (종전 «디렉토리를 지우면 조용히 사라진다» delete-to-disable 계약은 플러그인 개념과 함께 걷혔다 — pytmux-812).

**단계적 추출(staged)**: Claude Code 기능은 매우 방대하고 30Hz 스캔 루프·렌더·토큰
회계·영속에 깊게 얽혀 있어 여러 단계로 나눠 옮긴다. 이 모듈은 그 첫 단계로 **명령 전용
팝업**과 그 메타데이터·디스패치를 담는다(옛 토큰 절감 설정 `token-saver`/`claude-settings`
팝업은 pytmux-882 에서 걷었다). 나머지(헤더 렌더·상태줄 토큰·서버 스캔 등)는 후속 단계에서 이리로
옮긴다.

무게: 이 모듈은 textual 을 import 하지 않는다(서버 프로세스도 features.import_all() 로 읽음).
화면(screens.py)은 실제로 열 때 지연 import 한다."""
from __future__ import annotations

import contextlib
import os
import time as _time

from pytmuxlib import i18n

# §6 ⑤ claude.* 카탈로그는 clientstatus 가 import 시점에 등록한다. 58659(헤더 제거)가
# 사용처 import 를 전부 함수 안으로 지연화하면서 features.import_all() 만으로는 등록이 안 되는
# 순서 의존이 생겼다(test_i18n 단독 실행 실패·전체 스위트에선 test_client 가 가림) —
# 모듈은 가볍다(textual 미사용, 자기 docstring) → 로드 시점 명시 import 로 보장한다.
from . import clientstatus  # noqa: F401  (i18n claude.* 등록 부수효과)
# 클라에 보낼 트랜스크립트 꼬리(§7 P5 ⓑ'). 파일 읽기·상한만 있고 textual 을 안 쓴다.
from . import clienttail

# ---- 명령 메타데이터 ----
# 명령·무인자·선택지·설정 줄은 정적 표 `pytmuxlib/tooltable.py` 에 있다(pytmux-807 S08).
# 아래 두 이름은 이 모듈이 i18n 시드(ko 원문 = 표의 설명 · 선택지 라벨)에 쓰는 몫이다.
from pytmuxlib.tooltable import TOOL_COMMAND_OPTIONS as _TOOL_COMMAND_OPTIONS  # noqa: E402
from pytmuxlib.tooltable import TOOL_COMMANDS_CLAUDE as COMMANDS  # noqa: E402

# §10-I claude_auto_redraw 3-state: off | idle(완료마다 무조건) | corruption(깨짐 신호
# 감지 시에만). 구 bool(True/False) opts·명령과 호환: True→idle, 그 외→off.
REDRAW_MODES = ("off", "idle", "corruption")


def norm_redraw_mode(v):
    """opts/명령에서 온 값을 3-state 모드 문자열로 정규화(구 bool 마이그레이션 포함)."""
    if isinstance(v, str) and v.lower() in REDRAW_MODES:
        return v.lower()
    if v is True:
        return "idle"
    return "off"


# §6 ⑤ 플러그인 명령 i18n: '?' 목록·힌트는 코어 CommandListScreen/_cmd_desc 가
# t("cmd.<name>", default=원본) 으로 번역한다. ko 는 위 COMMANDS(도구 표의 Claude 줄)에서 자동 시드(원본=ko),
# en 만 보강. 플러그인 명령이라 코어 cmd.* 키와 이름이 겹치지 않는다(delete-to-disable:
# 디렉토리를 지우면 이 등록도 사라짐).
i18n.register({
    "ko": {f"cmd.{n}": d for n, d, *_ in COMMANDS},
    "en": {
        "cmd.claude-usage": "Refresh usage now — call the OAuth usage API and update the status-bar limit badge (alias usage)",
        "cmd.prompt-clear": "Toggle per-prompt clear mode (document + /clear each completion) [on|off]",
        "cmd.prompt-clear-message": "Change the per-prompt-clear documentation directive",
        "cmd.prompt-clear-queue": "Queue commands for per-prompt clear (empty=list, -c=clear)",
        "cmd.claude-auto-redraw": "Auto-mitigate screen corruption — off | idle (repaint each completion) | corruption (repaint only when corruption is detected) (claude-auto-redraw off|idle|corruption|toggle, default off)",
        # turns 의 영어 짝 — 판 모듈(`turnspanel`)은 판을 열 때에야 import 되므로 여기 둔다.
        # 이 자리가 없으면 영어 UI 의 명령 목록에 한글이 샌다(test_i18n · 2026-12-07).
        "cmd.turns": "Claude turn list — browse past turns from the session transcript (alias claude-turns)",
        "cmd.claude-detail": "Claude plan / denied-call panel — the last plan and the last blocked call (alias plan-detail; GUI: esc v)",
        "cmd.claude-auto-yes": "In auto mode, auto-confirm a yes/no prompt whose selector already sits on the plain Yes on/off (claude-auto-yes on|off|toggle, default off)",
    },
})

# :settings 팝업 라벨 i18n — 'Claude' 카테고리와 그 줄(pytmux-882 가 옛 claude-settings 팝업에서
# 옮긴 토글 셋 — model/token-log 링크 줄은 pytmux-884 에서 화면과 함께 걷었다)이 코어 clientutil.SETTINGS/i18n 에서 플러그인으로
# 이전(완전분리, 2026-07-07). 코어 SettingsScreen 이 t("setcat.Claude")·t(f"setting.{key}")
# 로 조회한다 — 디렉토리 삭제 시 이 등록·항목·카테고리가 함께 사라진다.
i18n.register({
    "ko": {
        "setcat.Claude": "Claude",
        "setting.claude-auto-yes": "auto 모드에서 yes/no 자동 «예»",
        "setting.claude-auto-redraw": "Claude 화면 깨짐 자동 완화",
        "setting.prompt-clear": "프롬프트 단위 클리어(활성 패널)",
    },
    "en": {
        "setcat.Claude": "Claude",
        "setting.claude-auto-yes": "Auto-«Yes» on yes/no in auto mode",
        "setting.claude-auto-redraw": "Auto-mitigate Claude screen corruption",
        "setting.prompt-clear": "Per-prompt clear (active pane)",
    },
})

# §6 ⑤ 플러그인 토스트/InfoScreen 표면 문자열(i18n 전수조사 2026-06-19 — en 로케일
# 한글 누출 수정). 명령 핸들러의 display_message/InfoScreen 에 직접 박혀 있던 한글을
# 이리로 모아 ko/en 대칭화한다. 키 네임스페이스 "ccmsg.*".
i18n.register({
    "ko": {
        # pytmux-415 ⑶: claude 가 스스로 끈 fullscreen 은 stderr 로 **한 번**만
        # 말하고 사라진다 — 사용자는 스크롤 프롬프트 바가 없어진 것만 겪는다.
        "ccmsg.fullscreen_off":
            "Claude fullscreen 이 꺼져 있습니다 — 스크롤 프롬프트 바와 «클릭해서 "
            "점프»가 안 뜹니다. claude 에서 /tui fullscreen 으로 되살리세요"
            "(claude {ver} · {when} · 스트라이크 {strikes})",
        "ccmsg.perm_switching": "권한모드 → {target} 전환 중…",
        # pytmux-853: 프롬프트 직접 선택을 받을 수 없는 이유(패널마다 한 번 · `promptsel.NOTICE_KO` 와 같은 글).
        "ccmsg.psel_lossy": "입력박스를 정확히 읽을 수 없어(붙여넣기 자리표시자·넘친 입력·커서 밖 등) "
                            "직접 선택을 쓸 수 없습니다 — esc Ins 작성창에서 고치세요",
        "ccmsg.psel_empty": "프롬프트가 비어 있어 고를 글이 없습니다",
        "ccmsg.psel_vim": "vim 모드에서는 직접 선택을 쓰지 않습니다 — Claude 의 v 선택을 쓰세요",
        "ccmsg.psel_not_prompt": "Claude 가 프롬프트 입력 상태가 아니라(대화상자·메뉴) 직접 선택을 "
                                 "쓸 수 없습니다",
        "ccmsg.psel_sync": "입력 동기화 중에는 직접 선택을 쓸 수 없습니다",
        # pytmux-855: 직접 편집 M2 — 거절 사유 둘 + 편집 결과 알림(`promptedit.NOTICE_KO` 와 같은 글).
        "ccmsg.psel_popup": "자동완성 목록(/ 명령 · @ 파일)이 떠 있어 직접 선택을 쓰지 않습니다",
        "ccmsg.psel_off": "이 패널은 직접 편집이 연달아 어긋나 직접 선택을 껐습니다 — esc Ins 작성창을 쓰세요(새 Claude 세션이면 곧바로, 아니면 5분 뒤 다시 켜집니다)",
        "ccmsg.pedit_drift": "직접 편집이 어긋났습니다 — esc Ins 로 이어서 고치세요",
        "ccmsg.pedit_unverified": "직접 편집을 검증하지 못했습니다(화면이 늦게 따라옴) — 프롬프트를 확인하세요",
        "ccmsg.pedit_off": "이 패널에서 직접 편집이 연달아 어긋나 직접 선택을 껐습니다(키 번역은 그대로) — esc Ins 작성창을 쓰세요(새 Claude 세션이면 곧바로, 아니면 5분 뒤 다시 켜집니다)",
        "ccmsg.rc_title": "원격 제어(Remote Control)",
        "ccmsg.rc_body":
            "이 패널의 Claude Code 가 데스크탑 앱 '원격 제어'로 연결돼 있습니다.\n"
            "(패널 화면의 'Remote Control active' 표시)\n"
            "\n"
            "• 원격 제어는 Claude Code CLI 의 '/rc' 명령으로 켜고 끕니다.\n"
            "  → 이 화면에서 [r] 키로 바로 토글합니다(해당 패널에 /rc 주입).\n"
            "• 원격 제어로 입력된 프롬프트도 상단 프롬프트 헤더에 반영됩니다.\n"
            "\n"
            "[r] 원격 제어 토글(/rc)   ·   닫기: Esc 또는 바깥 클릭.",
        "ccmsg.usage_querying": "사용량을 다시 부릅니다… (OAuth 사용량 API)",
        # pytmux-930: 출력 캡처(REC)·replay 를 걷었다 — `capture-output`·`capture-toggle`·`replay`·
        # `record` 가 답하는 안내. REC 은퇴 표가 이 패키지에 살아 열쇠도 여기 둔다.
        "ccmsg.retired_rec":
            "출력 캡처(REC)와 replay 는 은퇴했습니다. 패널 출력을 파일로 기록하지 않습니다.",
        # pytmux-1056: 디렉토리별 이름 동기화(namesync)를 걷었다 — `namesync`·`nsync`·`namesync-auto`
        # 와 옛 클라의 `namesync_get`·`namesync_set`·`set_namesync_auto` 가 답하는 안내.
        "ccmsg.retired_namesync":
            "디렉토리별 이름 동기화(namesync)는 은퇴했습니다. 탭·패널·Claude 세션 이름을 자동으로 "
            "바꾸지 않습니다(저장해 둔 규칙은 지우지 않았습니다).",
        # pytmux-1057: Mdir III 풍 파일 관리자(`mdir` · 별칭 `m`)를 걷었다 — 그 이름과 옛 판 클라의
        # 요청(`request_mdir_*` · 그 판의 `plugin_action`)이 답하는 안내. 은퇴 표가 이 패키지에 산다.
        "ccmsg.retired_mdir":
            "파일 관리자(mdir)는 은퇴했습니다. 디렉터리 트리는 ncd 로 엽니다.",
        "ccmsg.pc_queue_title": "프롬프트 클리어 큐",
        "ccmsg.pc_queue_empty": "(큐 비어 있음)",
        "ccmsg.pc_cleared": "큐 비움",
    },
    "en": {
        "ccmsg.fullscreen_off":
            "Claude's fullscreen renderer is off — the scrolled-prompt bar and "
            "click-to-jump are gone. Run /tui fullscreen in claude to bring it "
            "back (claude {ver} · {when} · {strikes} strikes)",
        "ccmsg.perm_switching": "Switching permission mode → {target}…",
        "ccmsg.psel_lossy": "Can't read the input box exactly (paste placeholder, overflowing input, "
                            "cursor outside, …) — direct selection is off; fix it in the esc Ins composer",
        "ccmsg.psel_empty": "The prompt is empty — nothing to select",
        "ccmsg.psel_vim": "Direct selection is off in vim mode — use Claude's own v selection",
        "ccmsg.psel_not_prompt": "Claude isn't at its prompt (dialog or menu) — direct selection is off",
        "ccmsg.psel_sync": "Direct selection is off while input is synchronized",
        "ccmsg.psel_popup": "An autocomplete list (/ command · @ file) is open — direct selection is off",
        "ccmsg.psel_off": "Direct editing went wrong twice in a row in this panel, so direct selection is off — use the esc Ins composer (back on at once for a new Claude session, otherwise after 5 minutes)",
        "ccmsg.pedit_drift": "Direct edit went wrong — continue fixing it with esc Ins",
        "ccmsg.pedit_unverified": "Couldn't verify the direct edit (the screen lagged) — check the prompt",
        "ccmsg.pedit_off": "Direct editing went wrong twice in a row in this panel, so direct selection is off (key translation stays) — use the esc Ins composer (back on at once for a new Claude session, otherwise after 5 minutes)",
        "ccmsg.rc_title": "Remote Control",
        "ccmsg.rc_body":
            "This panel's Claude Code is connected to the desktop app's "
            "'Remote Control'.\n"
            "(the panel shows 'Remote Control active')\n"
            "\n"
            "• Remote control is toggled with the Claude Code CLI '/rc' command.\n"
            "  → Press [r] here to toggle it directly (injects /rc into the panel).\n"
            "• Prompts entered via remote control also appear in the top prompt "
            "header.\n"
            "\n"
            "[r] Toggle remote control (/rc)   ·   close: Esc or click outside.",
        "ccmsg.usage_querying": "Refreshing usage… (OAuth usage API)",
        "ccmsg.retired_rec":
            "Output capture (REC) and replay have been retired. Pane output is no longer recorded to files.",
        "ccmsg.retired_namesync":
            "Per-directory name sync (namesync) has been retired. Tab, pane and Claude session names "
            "are no longer changed automatically (your saved rules were not deleted).",
        "ccmsg.retired_mdir":
            "The file manager (mdir) has been retired. Open the directory tree with ncd.",
        "ccmsg.pc_queue_title": "Prompt-clear queue",
        "ccmsg.pc_queue_empty": "(queue empty)",
        "ccmsg.pc_cleared": "Queue cleared",
    },
})

# 턴 목록 판(`turnspanel`)의 글 — 판의 제목·꼬리줄·머리줄·줄의 덧말·상세의 구분줄과 알림.
#
# ⛔ **판 모듈이 아니라 여기서 등록한다.** `turnspanel` 은 서버가 판을 열 때에야 import 되므로
# 등록이 거기 있으면 **클라 프로세스의 카탈로그에 이 글들이 없다.** 클라는 서버가 지은 글을 제
# 카탈로그로 옮긴다 — 알림은 `key` 로(`client._notice_text`), 스펙 판의 글은 한국어 원문·재료로
# (`i18n.say` · `clientspec.say*`) — 그래서 없는 글은 영어 클라에 서버가 지은 한국어 그대로 뜬다.
# 같은 함정을 세 번 밟았다: `cmd.turns`(2026-12-07) · `turns.nothing_*`(pytmux-1046) · 판의
# 나머지 글 전부(그 후속 — 영어 정본 클라의 턴 판이 통째로 한국어였다). 재는 것은
# `tests/test_client_spec_i18n.py`(판 모듈을 안 읽은 클라 프로세스에서 서버 글 픽스처를 옮겨 본다).
#
# 빈 복사 알림은 갈래마다 **자리 없는 글 하나**다: 종전 «빈 {what}» 은 `what` 에 서버 로케일
# 낱말이 실려 영어 클라에 `Nothing to copy (empty 답)` 을 만들었다.
i18n.register({
    "ko": {
        "turns.title": "Claude 턴",
        "turns.hint": "↑↓ 이동 · Enter 상세 · c 턴 복사 · p 프롬프트 · r 답 · Esc 닫기",
        "turns.head_sure": "{file} · 이 패널의 세션",
        "turns.head_guess": "{file} · 세션 추정(입력 이력 없음)",
        "turns.head_unsure": "{file} · ⚠ 다른 패널의 세션일 수 있음",
        "turns.label_cut": "{label}  (중단됨)",
        "turns.detail_hint": "↑↓ 스크롤 · Esc 목록으로",
        "turns.detail_title": "턴 #{n}",
        "turns.answer": "──── 답 ────",
        "turns.tools": "──── 도구 {n} ────",
        "turns.interrupted": "(중단됨)",
        "turns.empty": "이 세션에는 아직 턴이 없다",
        "turns.no_pane": "Claude 패널이 아니다 — Claude 가 도는 패널에서 연다",
        "turns.no_file": "이 패널의 Claude 세션 기록을 못 찾았다",
        "turns.meta": "답 {chars}자 · 도구 {tools}",
        "turns.nothing_prompt": "복사할 글이 없다(빈 프롬프트)",
        "turns.nothing_answer": "복사할 글이 없다(빈 답)",
    },
    "en": {
        "turns.title": "Claude turns",
        "turns.hint": "↑↓ move · Enter detail · c copy turn · p prompt · r answer · Esc close",
        "turns.head_sure": "{file} · this pane's session",
        "turns.head_guess": "{file} · session guessed (no input history)",
        "turns.head_unsure": "{file} · ⚠ may be another pane's session",
        "turns.label_cut": "{label}  (interrupted)",
        "turns.detail_hint": "↑↓ scroll · Esc back to list",
        "turns.detail_title": "Turn #{n}",
        "turns.answer": "──── answer ────",
        "turns.tools": "──── tools {n} ────",
        "turns.interrupted": "(interrupted)",
        "turns.empty": "No turns in this session yet",
        "turns.no_pane": "Not a Claude pane — open this from a pane running Claude",
        "turns.no_file": "Couldn't find this pane's Claude session transcript",
        "turns.meta": "answer {chars} chars · tools {tools}",
        "turns.nothing_prompt": "Nothing to copy (empty prompt)",
        "turns.nothing_answer": "Nothing to copy (empty answer)",
    },
})

# 이 모듈 몫의 선택지 명령(도구 표 `TOOL_COMMAND_OPTIONS` 중 Claude 셋 — 라벨 시드 범위).
# (`claude-token-debug` 는 pytmux-885 에서 토큰 회계와 함께 은퇴했다.)
_OPTION_LABEL_NAMES = ("prompt-clear", "claude-auto-redraw", "claude-auto-yes")

# §6 ⑤ 플러그인 옵션 피커 라벨(키=원문 한국어, 코어 옵션 피커와 동일 방식). 선택지
# (토글/켜기/끄기)는 코어 _ONOFF 와 같은 원문이라 코어 카탈로그가 이미 번역한다.
i18n.register({
    "ko": {lab: lab for lab in
           (s["label"] for name, specs in _TOOL_COMMAND_OPTIONS.items()
            if name in _OPTION_LABEL_NAMES for s in specs)},
    "en": {
        "클리어모드": "Clear mode",
        "자동예": "Auto-yes",
        "깨짐완화": "Anti-corruption",
    },
})


# 토큰 팝업 [경고]·[한도] 탭의 글(경고 이력 트리 · 창 Σ · 남은 시간)은 pytmux-884(토큰 은퇴
# B5)에서 그 화면과 함께 걷었다. 경고 배지(포맷 미인식)의 글은 `clientstatus` 에 산다.


# (토큰 동기화 서버발 알림 `tsync.*` 는 pytmux-883 에서 동기화와 함께 걷었다.)


def _cmdmap():
    """명령→액션 표(`cmdmap`). 하이픈 디렉터리라 일반 import 가 안 돼 지연 로드한다.

    이 모듈이 UI 무의존인 이유와 왜 표가 한 벌이어야 하는지는 그 파일 머리말에 있다."""
    from . import cmdmap
    return cmdmap


# (모델·컨텍스트 후보 `MODEL_CHOICES`·`CTX_CHOICES` 는 그 고르개와 함께 pytmux-884 에서 걷었다 —
#  모델은 Claude Code 의 `/model` 로 바꾼다.)

# 권한모드 후보 — footer 를 눌러 여는 선택 팝업의 줄들(pytmux-2). `MODEL_CHOICES` 와
# **같은 이유로** 여기 산다: 이제 이 목록을 화면 스펙도 쓰고 그것을 짓는 것은 서버다.
#
# ⚠ 라벨이 **한국어 원문이 아니라 `pscreen.*` 키**인 것도 그래서다. 이 줄들은 이제 소켓을
# 건너 GUI 로 나가는데, 한국어 원문을 키로 쓰면(클라 전용 문자열의 관례다) 위 머리말이
# 적어 둔 그물(`gen_server_strings.py` 가 네임스페이스로 고른다)에 안 걸려 **영어
# 사용자에게 한국어로 뜬다**. 종전 자리(`screens.py` 의 클래스 속성)가 딱 그 모양이었다.
PERM_MODES = [
    ("auto", "pscreen.perm_auto"),
    ("accept", "pscreen.perm_accept"),
    ("default", "pscreen.perm_default"),
    ("plan", "pscreen.perm_plan"),
]
# 가용할 때만(또는 현재 모드일 때) 목록 끝에 덧붙는 위험 모드 — 서버가 idle footer 에서
# bypass 를 관측해 시작 시 `--dangerously-skip-permissions` 가 활성임을 안 경우에만
# 노출한다. 안 그러면 도달 불가 모드를 실수로 고르게 된다.
PERM_BYPASS = ("bypass", "pscreen.perm_bypass")

i18n.register({
    "ko": {
        "pscreen.perm_auto": "auto — 모든 동작 자동 수락, 안전검사 (⏵⏵ auto mode)",
        "pscreen.perm_accept": "accept — 편집·기본 FS 만 자동 수락 (⏵⏵ accept edits)",
        "pscreen.perm_default": "default — 매번 확인 (일반 모드)",
        "pscreen.perm_plan": "plan — 플랜 모드 (계획만, 실행 안 함)",
        "pscreen.perm_bypass": "bypass — 권한 우회, 확인 없음 ⚠️ (Bypass Permission Mode)",
        "pscreen.perm_now": "  ◀ 현재",
        "pscreen.perm_hint": "↑↓ 이동 · Enter 적용 · Esc 닫기",
        "pscreen.perm_title": "권한모드 선택 (현재: {current})",
    },
    "en": {
        "pscreen.perm_auto": "auto — auto-accept all, safety checks (⏵⏵ auto mode)",
        "pscreen.perm_accept":
            "accept — auto-accept edits·basic FS only (⏵⏵ accept edits)",
        "pscreen.perm_default": "default — confirm each time (normal)",
        "pscreen.perm_plan": "plan — plan mode (plan only, no run)",
        "pscreen.perm_bypass":
            "bypass — skip permissions, no confirm ⚠️ (Bypass Permission Mode)",
        "pscreen.perm_now": "  ◀ current",
        "pscreen.perm_hint": "↑↓ move · Enter apply · Esc close",
        "pscreen.perm_title": "Select permission mode (current: {current})",
    },
})

# (사용량 트리의 요일·시각 접미사·구역 구분선·머리줄 말과 그 쪼개기 `weekday_names`·
#  `hour_suffix` 는 그 트리와 함께 pytmux-884 에서 걷었다.)


def perm_modes(current, bypass_available=False):
    """이 패널에 보일 `(키, 라벨)` 목록 — 정본 팝업과 화면 스펙이 **같은 것**을 부른다.

    `bypass` 노출 규칙(가용하거나 이미 그 모드)이 두 벌이면 한쪽만 위험 모드를 숨긴다."""
    out = list(PERM_MODES)
    if bool(bypass_available) or current == "bypass":
        out.append(PERM_BYPASS)
    return out


def visible_lines(server, pane) -> list:
    """패널의 **보이는 행** 글 — 정본 클라가 받는 `pane_content` 와 같은 창(pytmux-603).

    정본은 서버가 보낸 행(= `Pane.render` 의 뷰포트 · 스크롤 반영)에서 footer 클릭존을
    잰다. 종전 서버(GUI 몫)는 `screen_text` 로 **라이브
    화면**을 재서, 위로 굴린 동안 GUI 만 안 보이는 footer 자리에 존이 섰다.

    ⛔ `render` 를 부르지 않는다 — 그 함수는 `_last_top`·행 캐시·`screen.dirty` 를 바꾼다
    (flush 의 빠른 경로가 그 dirty 를 먹는다). 창은 부수효과 없는 `viewport_window` 로
    고른다."""
    # ★ **같은 화면이면 다시 훑지 않는다**(pytmux-901). 이 함수는 flush 틱마다 **클라마다**
    #   Claude 패널마다 불린다(`plugin_triggers` · 클릭존은 주기를 안 탄다). 200x50 이면 한 번에
    #   1만 셀을 훑어 ~1.8 ms 였다 — 실측: 유휴 Claude 패널 하나 · 클라 하나에 틱 본문의 거의
    #   전부. 열쇠는 화면 글이 바뀔 수 있는 것 전부다: 출력 차례(`_feed_seq` — feed 마다 오른다)
    #   · 화면 객체 · 크기 · 스크롤 · 스크롤백 길이(clear-history) · 대체 화면. `server._pane_text_lines`
    #   (S5) 와 같은 규율이다.
    screen = pane.screen
    h = getattr(screen, "history", None)
    key = (id(screen), getattr(pane, "_feed_seq", 0), pane.scroll, screen.columns,
           screen.lines, len(h.top) if h is not None else 0, pane.alt_active)
    cached = getattr(pane, "_vis_lines_cache", None)
    if cached is not None and cached[0] == key:
        return cached[1]
    if pane.scroll == 0:
        from .servermixin import _live_screen_text
        out = _live_screen_text(pane).split("\n")
    else:
        window, _start = pane.viewport_window()
        cols = range(screen.columns)
        out = ["".join(line[x].data for x in cols) for line in window]
    pane._vis_lines_cache = (key, out)
    return out


#: 걷은 `claude_rules` 를 보존해 두는 옆 파일의 꼬리(상태 디렉터리의 `<base>` 뒤).
RETIRED_RULES_SUFFIX = ".claude-rules.retired.txt"


def _preserve_retired_rules(server, po, opts):
    """옛 opts.json 의 `claude_rules` 글을 **지워지기 전에** 옆 파일로 한 번 남긴다.

    시작 규칙 주입(`claude-rules`)은 pytmux-524 에서 걷었다 — CLI 의 `SessionStart`
    훅(matcher `startup|clear`)이 `additionalContext` 로 같은 글을 **턴 없이** 넣는다.
    키가 `_OPTS_KEYS` 에서 빠졌으니 다음 `_save_opts` 가 그 글을 조용히 지운다. 사람이
    훅이나 CLAUDE.md 로 옮길 수 있게 그 전에 `<state>/<base>.claude-rules.retired.txt` 에
    적어 둔다. 이미 있으면 덮지 않는다(첫 보존본이 원본이다). 실패해도 기동은 계속한다."""
    raw = po.get("claude_rules") if "claude_rules" in po else opts.get("claude_rules")
    text = raw.strip() if isinstance(raw, str) else ""
    sock = getattr(server, "sock_path", None)
    if not text or not sock:
        return None
    from pytmuxlib import ipc
    path = ipc.state_base(sock) + RETIRED_RULES_SUFFIX
    if os.path.exists(path):
        return path
    with contextlib.suppress(OSError):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        return path
    return None


def _tok7d_pct(server, p):
    """주간(전체 모델) 한도 %(int)|None — **실측만**. `_tok5h_pct` 와 같은 규칙이다: OAuth
    사용량 API 값(`server._usage` 의 `week_all`)이 유일한 출처다(pytmux-880 — 패널별 값과
    「계정이 다르면 숨김」은 시나리오 §13 Q7 대로 걷었다)."""
    if p is None or not getattr(p, "_claude", None):
        return None
    u = getattr(server, "_usage", None)
    w = u.get("week_all") if isinstance(u, dict) else None
    if not (isinstance(w, dict) and isinstance(w.get("pct"), (int, float))):
        return None
    return max(0, min(100, int(w["pct"])))


def _pane_claude_entry(p, full):
    """status 의 패널별 Claude 항목(헤더/권한모드 표시용). (serverio 코어에서 이리로
    이전.)"""
    return {"id": p.id, "claude": p._claude, "prompt": p.last_prompt,
            "perm_mode": p._perm_mode, "bypass_ok": p._bypass_seen}


# Claude Code 피드백 권유 문구(시작 팁 "Tip: Use /feedback …" + 세션 종료 평가 배너
# "How is Claude doing this session?")를 화면에서 가리던 별도 플러그인
# claude-disable-feedback 는 지웠다(pytmux-523) — CLI 설정이 같은 일을 한다:
# 팁은 `spinnerTipsEnabled: false`, 평가 배너는 `feedbackSurveyRate: 0`
# (또는 env `CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1`).


# ---- Claude 팝업(클라) — Phase 2a 에서 코어 client.py 에서 이리로 이전 ----
# textual 화면은 실제로 열 때 지연 import(플러그인 __init__ 은 서버도 읽어 가벼워야 함).
# (모델·컨텍스트 고르개 `_open_model_config`·`_apply_model_config` 는 pytmux-884 에서 걷었다 —
#  상태줄 모델 배지는 표시 전용이다.)


def _interrupt_pane(app, pane_id):
    """busy footer 의 'esc to interrupt' 클릭 → 그 패널에 ESC(\\x1b)를 주입한다.
    실행 중인 Claude 작업을 중단(키보드 ESC 와 동일). 활성 패널을 바꾸지 않도록
    send_input_pane 으로 클릭한 패널에 직접 보낸다(비활성 Claude 패널도 가능).

    ⚠ **치는 글자는 여기서 정하지 않는다** — [`footerzones.SENDS`](footerzones) 가 정본이다.
    서버가 GUI 에 그 자리를 실어 보낼 때 같은 표에서 글자를 꺼내므로, 여기 `\\x1b` 를
    따로 적어 두면 두 클라가 같은 자리에서 다른 것을 치게 된다."""
    from .footerzones import SENDS
    app.send_input_pane(pane_id, SENDS["interrupt"].encode("utf-8"))


def _open_perm_mode(app, pane_id):
    """Claude 권한모드 선택 팝업(하단 footer 클릭, §10 item 2). 현재 모드(서버 status
    perm_mode)를 표시하고, 고른 목표를 서버로 보내면 서버가 shift+tab 폐루프로 그
    모드까지 순환 주입한다."""
    from .screens import PermModeScreen
    info = app.pane_claude.get(pane_id) or {}
    current = info.get("perm_mode")
    # bypass 가 가용(시작 시 위험 플래그 활성)할 때만 팝업에 노출. 현재 모드가 이미
    # bypass 면 당연히 가용이므로 함께 친다(서버 관측이 한 프레임 늦어도 안전).
    bypass_ok = bool(info.get("bypass_ok")) or current == "bypass"
    zone = app._perm_zone.get(pane_id)
    anchor_y = zone[2] if zone else None   # 클릭한 footer 행 → 팝업 세로 위치 기준
    anchor_x = zone[0] if zone else None   # footer 시작 x → 팝업 좌측 정렬 기준(#2)
    # 클릭한 그 줄(auto mode on 등)은 팝업 dim 에서 제외해 밝게 둔다(#29).
    app._undim_rows = {anchor_y} if anchor_y is not None else set()

    def _chosen(target):
        app._undim_rows = set()            # 닫히면 dim 제외 해제
        if target:
            app.send_cmd("set_claude_perm_mode", id=pane_id, target=target)
            app.display_message(i18n.t("ccmsg.perm_switching", target=target))
    app.push_screen(PermModeScreen(current, anchor_y=anchor_y,
                                   anchor_x=anchor_x,
                                   bypass_available=bypass_ok), _chosen)


# (토큰 사용량 팝업 `_open_token_log`·`_on_token_log_msg` · 한도 팝업 `_open_usage_panel` ·
#  경고 배지 → 경고 탭 `_open_warn_info` 는 pytmux-884(토큰 은퇴 B5)에서 걷었다. 사용량 배지를
#  누르면 OAuth 사용량 API 를 지금 다시 부르고(`refresh_usage` · 시나리오 §13 Q2), 경고 배지는
#  그리기만 한다 — 그 클릭이 열던 경고 탭(§13 Q4)이 없어서다.)


def refresh_usage(app):
    """상태줄 사용량(·컨텍스트) 배지를 누르거나 esc 동선 «사용량» 에서 Enter — `:claude-usage`
    를 친 것과 **같은 길**이다(pytmux-884 · 시나리오 §13 Q2). 화면은 열지 않는다: 서버가 OAuth
    사용량 API 를 지금 한 번 부르고 회신은 status 로 반영된다. 이름은 `statusbadges.REFRESH`
    한 자리 — GUI 표식의 `do` 와 같은 글자다."""
    from . import statusbadges
    handle_command(app, statusbadges.REFRESH, [])


# ---- Claude 헤더/상태 (클라) — Phase 2c 에서 코어 client.py 에서 이리로 이전 ----
def _update_claude(app, panes_claude):
    """status 의 패널별 Claude 항목으로 app.pane_claude 를 갱신(헤더용)."""
    app.pane_claude = {e["id"]: e for e in panes_claude}


def _toggle_remote_control(app, pane_id):
    """원격 제어 토글: 해당 Claude 패널에 `/rc` 슬래시 명령+Enter 를 주입한다. Claude
    Code CLI 가 `/rc` 로 원격 제어를 켜고 끈다 — 사용자가 직접 친 것과 동일한 입력
    경로(서버가 그 패널 PTY 에 그대로 쓴다)."""
    import asyncio
    import base64
    from pytmuxlib.protocol import write_msg
    if app.writer and pane_id is not None:
        asyncio.create_task(write_msg(app.writer, {
            "t": "input", "pane": pane_id,
            "data": base64.b64encode(b"/rc\r").decode("ascii")}))


def _open_remote_control(app, pane_id):
    """Claude 원격제어('Remote Control active') 정보+토글 팝업(§10 item 3). 원격 제어는
    Claude Code CLI 의 `/rc` 슬래시 명령으로 켜고 끌 수 있으므로, 이 팝업에서 [r] 로
    바로 토글한다(해당 패널에 `/rc` 주입)."""
    from pytmuxlib.clientscreens import InfoScreen
    lines = i18n.t("ccmsg.rc_body").split("\n")
    app.push_screen(InfoScreen(
        lines, title=i18n.t("ccmsg.rc_title"),
        hide_key="r", max_width=92,   # 넓은 터미널에선 본문이 안 잘리게 확장(요청)
        # app._toggle_remote_control(attach_client 설치)을 거쳐 테스트 monkeypatch 도 존중.
        hide_cb=lambda: app._toggle_remote_control(pane_id)))


# (`:claude-token-sync` 서버측 처리 `_token_sync_cmd` 는 pytmux-883 에서 걷었다 — 그 이름은
#  이제 명령 표에서 빠졌다.)


# ---- 정본 클라 측 상태와 진입점(pytmux-811 S12) ----
# 종전에는 `attach_client` 가 앱 인스턴스에 람다 열넷을 붙였고 코어는 그것을 `getattr` 로만
# 불렀다(«플러그인이 없으면 메서드도 없다»). 이제 상태는 `init_client` 가 세우고, 진입점은
# 앱 클래스의 `FeatureAppMixin`(`pytmuxlib/clientfeatures.py`)이 같은 이름의 메서드로
# 아래 함수들을 부른다.


def init_client(app):
    """앱 인스턴스마다 1회 — Claude 헤더/상태 렌더 상태를 세운다."""
    # M16 토큰 절감 에스컬레이션 훅의 직전 전이 상태(상승 에지 1회 발화용, §8).
    # client_status 훅이 status 전이를 보고 _fire_hook 을 발화한다.
    app._saver_prev = {"pending_kind": None, "limit": False}
    app.pane_claude = {}            # id -> {"claude","prompt",…}
    app._perm_zone = {}             # id -> (x0,x1,y) 권한모드 footer 클릭존
    app._remote_zone = {}           # id -> (x0,x1,y) 원격제어 표시 클릭존
    app._interrupt_zone = {}        # id -> (x0,x1,y) busy footer 'esc to interrupt' 클릭존
    # (토큰 수치 클릭존 `_tokens_zone` 은 pytmux-884 에서 걷었다 — 열던 토큰 팝업이 없다.)


def footer_zone_at(app, x, y):
    from .clientrender import footer_zone_at as _at
    return _at(app, x, y)


NAME = "claude-code"
# 명령·선택지(+ 지금 값이 실리는 status 칸 · `command_option_current`)·설정 줄은 정적 표
# `pytmuxlib/tooltable.py` 와 `clientutil.tool_option_current` 로 옮겼다(pytmux-807 S08).


def server_init(server):
    """Server.__init__ 1회 훅 — Claude 서버 런타임 상태를 설치한다(`_init_claude_state`).
    형제 런타임 훅(server_input→_track_prompt 등)과 같은 불변식에 기댄다 — `Server` 는
    `ServerClaudeMixin` 을 정적 베이스로 갖는다(S04). (토큰 DB 연결 상태는 pytmux-885 에서
    걷었다 — 서버는 DB 를 열지 않는다.)"""
    server._init_claude_state()
    # pytmux-880: 은퇴한 statusline 다리가 상태 디렉터리에 남긴 것(심 · sl/ · 우리 --settings
    # 파일)을 **시작할 때 한 번** 치운다 — 심이 남으면 이미 떠 있는 셸이 claude 를 그것으로 띄운다.
    from . import issuehook
    issuehook.retire_statusline_bridge(issuehook.cc_dir(server))


def pane_env(server, env, pane_key=None):
    """패널 셸 env 에 정확 채널(pytmux-857)의 `VISUAL` 을 얹는다(opt off 면 흔적 0).

    (statusline 심 PATH 와 `PYTMUX_PANE_KEY` 를 얹던 다리는 pytmux-880 에서 걷었다.)"""
    from . import exactedit
    exactedit.pane_env(server, env, pane_key)


# (OSC 관찰자 `pane_osc` — SessionStart 훅의 띠 안 표식 `OSC 777 pytmux;cc-title;…` 을 받아
#  `pane._cc_titled` 를 세우던 것 · pytmux-529 C3-1 — 은 pytmux-1056 에서 걷었다. 그 표식을 읽던
#  것은 디렉토리별 이름 동기화(namesync)뿐이었고, 표식을 내던 훅은 pytmux-880 에서 이미 은퇴했다.
#  그 표식이 다시 와도 코어는 알림이 아닌 777 로 버린다 — `model.parse_osc_alert`.)

# ---- 토큰 설정 소유(S5 토큰 모듈화 T3) — 코어 server.py __init__·serverpersist
# _save_opts 에서 이전. 코어는 키의 의미를 모르고, opts.json 의 plugin_opts
# 네임스페이스를 불투명하게 저장만 한다. 디렉토리 삭제 시 이 훅들이 사라져 코어 server
# 엔 이 속성들이 안 생기고 opts.json plugin_opts 가 비어 설정이 통째로 사라진다.
# §7-4(2026-06-11): 절대 예산 token_budget_*(day/session/5h/account/resume_gate)
# deprecate — 목록에서 제거. 구 opts.json 에 남은 키는 로드 시 무시되고 다음
# _save_opts 에서 자연 소멸한다(마이그레이션 shim — S5 T3 선례와 같은 방식).
# pytmux-882(토큰 은퇴 B3): `claude_auto_retry`(전송 에러 자동 재시도) · `auto_token_on_exit`
# (세션 종료 토큰 요약) · `claude_long_turn_sec`·`claude_repeat_alert`(장기 턴·반복 루프 경고
# 임계)를 걷었다 — 같은 shim 이다(옛 opts.json 의 그 키는 안 읽히고 다음 저장에서 사라진다).
# pytmux-885(토큰 은퇴 B6): `token_debug`(토큰 회계 진단 로그)를 토큰 회계와 함께 걷었다 —
# 같은 shim 이다. 종전 기동 폴백이던 환경변수 `PYTMUX_TOKEN_DEBUG` 도 더 안 읽는다.
_OPTS_KEYS = (
              # §10-I: Claude 화면 깨짐(부분갱신 발산) 자동 완화. 3-state —
              # off|idle(busy→idle 완료마다 SIGWINCH 전체 repaint, 디바운스)|
              # corruption(완료 경계에서 깨짐 신호가 보일 때만 repaint, flicker 억제).
              # 기본 OFF — 근본원인(pyte SU/SD)은 p4 61614 로 해결됐고, 이건 그 외
              # 미구현 시퀀스 발산의 바닥 안전망이라 과도 완화를 피해 옵트인으로 둔다.
              # cast=norm_redraw_mode 가 구 bool opts(True→idle/False→off)를 마이그레이션.
              ("claude_auto_redraw", "off", norm_redraw_mode),
              # ↓ 코어 server.py __init__ 에서 이전(delete-to-disable 완전분리, 2026-07-07).
              # 프롬프트 단위 클리어 모드(#9)의 문서화 지시문(패널 Claude 에게 보낼 슬래시).
              ("prompt_clear_message",
               "이번 세션에서 얻은 정보·결정을 프로젝트 문서(CLAUDE.md/메모리)에 기록해줘.",
               str),
              # pytmux-475: auto mode 패널의 yes/no 확인 자동 «예» 확정. 기본 OFF —
              # 이 기능은 auto mode 를 더 공격적으로 만든다(켠 사람에게만 발효).
              ("claude_auto_yes", False, bool),
              # (여러 머신 간 토큰 동기화의 `token_sync*` 다섯은 pytmux-883 에서 동기화와 함께
              #  걷었다 — 옛 opts.json 의 그 키는 읽고 버린다: 아래 `_RETIRED_OPTS`.)
              # (pytmux-527 의 `claude_statusline_bridge` 는 pytmux-880 에서 다리와 함께 걷었다 —
              #  옛 opts.json 의 그 키는 이 표에 없으니 읽히지 않고, 다음 저장에서 사라진다.)
              # pytmux-857: Claude 프롬프트 정확 채널 — 새 패널 셸에 `VISUAL=<도우미>` 를 심어
              # 작성창 인계·적용이 Ctrl+G 외부 편집기로 정확한 버퍼를 읽고 통째로 바꾼다.
              # 기본 OFF — 사용자 환경(`VISUAL`)을 바꾸는 일이라 켤지는 사람이 정한다.
              # 토글: `pytmux cmd claude-edit-exact on|off`.
              ("claude_edit_exact", False, bool))


def server_opts_init(server, opts):
    """opts.json → server 속성 설치(코어 __init__ 의 _opts.get 들을 이전).
    **마이그레이션 shim**: plugin_opts 네임스페이스를 우선 읽되, 없으면 구 top-level
    키(이 CL 이전·타 머신 opts.json)로 폴백한다 → 업그레이드 무중단. 한 번 _save_opts
    가 돌면 top-level 키는 사라지고 plugin_opts 만 남는다(코어가 더는 top-level 로
    안 씀)."""
    po = opts.get("plugin_opts")
    po = po if isinstance(po, dict) else {}
    for key, default, cast in _OPTS_KEYS:
        raw = po[key] if key in po else opts.get(key, default)  # nested 우선, 구 키 폴백
        try:
            setattr(server, key, cast(raw))
        except (TypeError, ValueError):
            setattr(server, key, cast(default))
    _preserve_retired_rules(server, po, opts)
    # 은퇴한 옵션은 **이어받지도 않는다** — 코어는 읽어 온 plugin_opts 를 저장 때 통째로
    # 이어 쓰므로(`_plugin_opts_carry` · pytmux-801), 여기서 빼지 않으면 `_OPTS_KEYS` 에서
    # 지운 키가 opts.json 에 영영 남는다.
    carry = getattr(server, "_plugin_opts_carry", None)
    if isinstance(carry, dict):
        for key in _RETIRED_OPTS:
            carry.pop(key, None)


#: 은퇴한 plugin_opts 키 — 읽고 버린다(다음 저장에서 사라진다).
# 혼합 버전에서 받은 옵션과 옛 opts.json에서 폐기된 값이 되살아나는 것을 막는다.
_RETIRED_OPTS = (
    "claude_statusline_bridge",      # pytmux-880 B1 — statusline 다리
    # pytmux-882 B3 — 전송 에러 자동 재시도 · 세션 종료 토큰 요약 · 장기 턴/반복 루프 경고
    "claude_auto_retry", "auto_token_on_exit", "claude_long_turn_sec", "claude_repeat_alert",
    # pytmux-883 B4 — 여러 머신 간 토큰 동기화(주소 · 주기 · 계정 목록 · 암호화 · 모드).
    # ⚠ 값(주소 등)은 읽지도 로그에 적지도 않는다 — 키 이름으로만 거른다.
    "token_sync", "token_sync_url", "token_sync_sec", "token_sync_accounts",
    "token_sync_encrypt",
    # pytmux-885 B6 — 토큰 회계 진단 로그(`<sock>.tokendbg.jsonl` — 디스크의 옛 파일은 안 지운다).
    "token_debug",
)


async def server_background(server):
    """플러그인 소유 장기 작업 — OAuth 사용량 API 루프(pytmux-799 · 끈 환경 · Claude 없음이면 매
    바퀴 아무것도 안 한다).

    (종전에 이 태스크에서 곧바로 돌던 토큰 동기화 워커는 pytmux-883 에서 걷었다 — 서버는
    동기화 서버로 연결을 열지 않는다.)"""
    await server.usage_api_loop()


def server_opts_serialize(server):
    """server 속성 → opts.json plugin_opts 네임스페이스(코어 _save_opts 의
    해당 블록을 이전). 코어는 이 dict 를 plugin_opts 밑에 불투명하게 저장한다."""
    out = {key: getattr(server, key, default)
           for key, default, _cast in _OPTS_KEYS}
    out = {k: ("" if v is None else v) for k, v in out.items()}
    return out


# ---- 서버 런타임 훅(코어 serverio/server 가 `featurecalls_*` 로 부른다) ----
# 코어는 Claude 서버 로직을 이 모듈 함수들로 닿는다. 각 훅은 Server 의 정적 베이스
# ServerClaudeMixin 메서드(server.<method>)로 위임한다(종전 레지스트리 훅 — pytmux-812).
def server_scan(server, sess, win):
    """30Hz flush 스캔 — 상태/사용량/자동개입 갱신. 변화 있으면 True."""
    changed = server._scan_claude(sess, win)
    # 프롬프트 직접 선택 엔진의 화면 사건·타이머(pytmux-853) — 선택 상태가 있는 패널만 본다.
    from . import promptsel
    promptsel.server_tick(server, sess)
    return changed


def server_wants_tick(server, sess) -> bool:
    """이 세션에 **30Hz 틱이 있어야 도는 일**이 남았나(pytmux-901 · flush 루프 주차 판정).

    스캔의 안정 판정·트랜스크립트 꼬리·프롬프트 닻·종료 예약·프롬프트 직접 선택은 화면이
    조용해도 **틱 수나 시각으로** 돈다. 그런 것이 하나라도 걸린 패널이 있으면 True 다 — 그러면
    flush 루프는 종전대로 30Hz 로 돌고, 이 기능의 시간 전제(`_DONE_IDLE_FRAMES`
    · `clienttail.TAIL_FRAMES` 등)는 그대로다. (트랜스크립트 토큰 적재의 `_XC_TAIL_FRAMES`·
    `_xc_reading` 은 pytmux-885 에서 걷었다.) Claude 를 한 번도 안 띄운 셸 패널만 False 다.

    ⛔ 보수적으로 센다 — 빠뜨린 항은 «그 표시가 안전판 시한(`serverio.IDLE_PARK_MAX`)만큼
    늦는다» 로 나타난다. 새로 프레임/시각으로 도는 상태를 더하면 여기에도 더한다."""
    for t in sess.tabs:
        for p in t.window.panes():
            if (p._claude or p._hdr_claude or p._fmt_unknown
                    or p._busy_exit_miss > 0
                    or p._claude_model_cand is not None
                    or getattr(p, "_xc_resolving", False)
                    or getattr(p, "_xb_until", 0.0)):
                return True
            st = getattr(p, "_psel", None)
            if st is not None and (st.anchor is not None or st.wait is not None or st.queue):
                return True
    return False


def server_status(server, sess, win, msg, full):
    """status 메시지에 Claude 필드를 in-place 로 채운다(serverio._status_msg 에서
    이전). 코어가 만든 windows[] 항목에 탭 집계(claude)를 덧붙이고, 패널별 항목·
    컨텍스트·한도 배지 값·경고·설정 값을 추가한다.

    (토큰 수 칸 `claude_tokens` · 트랜스크립트 누계 `xc_totals`(호스트별 분해 포함) · full-only
    `token_debug` 는 pytmux-885 — 토큰 은퇴 B6 — 에서 걷었다. 옛 클라는 그 칸이 없으면
    기본값(0 · None · 직전 값)으로 지낸다: 정본 `clientstatus.absorb` 는 `get` 의 기본값으로,
    GUI 는 그 칸을 애초에 읽지 않는다.)"""
    ap = win.active_pane if win else None
    # 코어 windows[] 항목에 탭별 Claude 집계를 덧붙인다(순서=sess.tabs 와 일치).
    for wd, t in zip(msg.get("windows", ()), sess.tabs):
        wd["claude"] = server._tab_claude(t)
    # 활성 윈도우 패널별 Claude 상태/마지막 프롬프트(헤더용). history 는 변할 때만(§4.5).
    msg["panes_claude"] = [_pane_claude_entry(p, full)
                           for p in (win.panes() if win else ())]
    # 활성 패널이 Claude 패널인가(권위값) — 클라가 좌하단 토큰/사용량 표기를 게이트.
    msg["claude_active"] = bool(ap and ap._claude)
    # Claude 면 토큰/컨텍스트 사용량(best-effort; M18-A 근사 사용% 포함).
    msg["claude_usage"] = (server._usage_text(ap)
                           if ap and ap._claude else None)
    # M18-B: 5시간 한도 근접도 %(분모 미상이면 None). 단, 활성 모델이 Sonnet 이면
    # 5h 세션%(Anthropic 이 모델 통합값으로만 줘 모델별 측정 불가) 대신 주간
    # Sonnet only % 를 보낸다(2026-06-16 사용자 결정: sonnet 일 땐 측정 가능한
    # Sonnet 사용 비율만 표시, 5h 는 숨김). 둘은 상호배타(한쪽만 채움) — 클라가
    # 받은 쪽으로 라벨('%/5h' vs '%/주(Sonnet)')한다.
    _is_sonnet = bool(ap and ap._claude
                      and (server._model_text(ap) or "").startswith("sonnet"))
    if _is_sonnet:
        msg["tok5h_pct"] = None
        msg["week_sonnet_pct"] = server._week_sonnet_pct(ap)
    else:
        msg["tok5h_pct"] = server._tok5h_pct(ap)
        msg["week_sonnet_pct"] = None
    # 주간(전체 모델) 한도 % — 5h 옆에 함께 보인다(2026-11-30 요청 「5시간 한도 표시에
    # 주간 한도 표시도 추가」). Sonnet 갈래는 이미 주간(Sonnet) 값을 보이므로 싣지 않는다.
    msg["tok7d_pct"] = None if _is_sonnet else _tok7d_pct(server, ap)
    # M17(T7): 장기턴/반복루프 경고(없으면 None). 종류(kind)·반복수(n)도 함께
    # 보내 클라가 로케일별로 배지/안내를 렌더한다(i18n 전수조사 2026-06-19 — 한글
    # 부분문자열 판별 대체). claude_warn 문자열은 호환/장기턴 배지(언어중립)용 유지.
    msg["claude_warn"] = ap._claude_warn if ap else None
    msg["claude_warn_kind"] = getattr(ap, "_claude_warn_kind", None) if ap else None
    msg["claude_warn_n"] = getattr(ap, "_claude_warn_n", None) if ap else None
    # M19: 그림자 /usage 세션·주간 한도(없으면 None).
    msg["usage_limits"] = server._usage
    # S6 T3: 실측 경과(초) — 클라가 stale 표기("N분 전 실측")에 쓴다. 시계 동기
    # 가정 없이 서버가 경과로 환산해 보낸다. 실측 없으면 None.
    uts = getattr(server, "_usage_ts", None)
    msg["usage_age_sec"] = (max(0, int(_time.time() - uts))
                            if uts is not None else None)
    # (usage_shown_seq = 인패널 /usage 자동 팝업 신호는 2026-06-17 제거 — §3.9)
    # M14c: 활성 패널 모델 배지(없으면 None) + 계정 식별자.
    msg["claude_model"] = (server._model_text(ap)
                           if ap and ap._claude else None)
    msg["claude_account"] = ap._claude_account if ap else None
    # footer 전체 표시용 비별칭 계정(폭 충분 시 전체, 아니면 클라가 별칭으로 폴백).
    # 로그·이벤트는 위 별칭(claude_account)만 쓴다 — 이 키는 클라 표시 전용.
    msg["claude_account_full"] = (
        getattr(ap, "_claude_account_full", None) if ap else None)
    msg["prompt_clear"] = bool(ap.prompt_clear_mode) if ap else False
    # 프롬프트 단위 클리어 큐(#4): 활성 패널에 쌓인 명령들(표시·목록용).
    msg["prompt_clear_queue"] = (list(ap.prompt_clear_queue) if ap else [])
    msg["claude_auto_redraw"] = server.claude_auto_redraw
    msg["claude_auto_yes"] = server.claude_auto_yes
    # (pytmux-882: `auto_token_on_exit`·`claude_retry` 칸은 그 기능과 함께 걷었다.)
    # (pytmux-885: full 일 때만 싣던 정적 옵션 `token_debug` 도 토큰 회계 진단 로그와 함께 걷었다.)

#: 페더레이션: 이 서버가 업스트림에 붙을 때 광고할 능력. 이게 없으면 업스트림이
#: 트랜스크립트 꼬리를 안 보내고, 원격 탭을 보는 네이티브 클라는 Claude 뷰가 로컬
#: 탭에서만 보이는 비대칭을 겪는다(blocks 와 같은 구조 — `blocks`).
#: `blocks` 도 함께 광고한다 — 원격 탭의 Claude 패널도 턴 경계를 받아야 한다
#: (`promptblocks`). 셸 블록만 쓰던 때는 `blocks` 가 그 자리를 대신했지만,
#: 그 디렉터리를 지우면 Claude 턴까지 조용히 사라졌을 것이다.
upstream_caps = ("claude", "blocks")

# ---- 블록 경계: Claude 패널의 **턴**(pytmux-21) ----
#
# 같은 패널에 경계의 출처가 둘일 수 있다 — 셸 통합(OSC 133)과 프롬프트 마커다.
# Claude 패널에서 고르고 싶은 것은 **턴**이지 그 패널을 띄운 `claude` 명령 하나가
# 아니므로, 더 구체적인 이쪽이 이긴다(`blocks_rank`). 셸 패널에서는 `promptblocks`
# 가 스스로 빠진다(`> ` 로 시작하는 인용·diff 오인 방지).
blocks_rank = 10


# ⚠ `promptblocks` 는 **지연 import** 다. 그 모듈이 `pytmuxlib.model` 을 읽는데
#   model 은 `featurecalls_life` 를 거쳐 기능 패키지를 읽으므로, 여기서 최상단 import 를
#   하면 `features.import_all()` 한복판에서 순환이 될 수 있다(반쯤 초기화된 모듈을 잡는다).
def blocks_wire(pane):
    from . import promptblocks
    return promptblocks.wire(pane)


def blocks_dirty(pane):
    from . import promptblocks
    return promptblocks.dirty(pane)


def clear_blocks_dirty(pane):
    from . import promptblocks
    promptblocks.clear_dirty(pane)


def claude_tail(server, pane, force=False):
    """이 패널의 Claude 트랜스크립트 **꼬리 원문**. 보낼 것이 없으면 None.

    경로 해석은 이미 있는 캐시를 그대로 쓴다(`_xc_resolve_path` — lsof/ps 후손
    탐색이라 비싸다). 상한·변경 판정은 `clienttail` 참조.

    왜 항목이 아니라 원문인가: 파이썬에는 표시용 항목 파서가 없고, 새로 쓰면 러스트
    것과 의미가 어긋나는 순간 **같은 대화가 탭에 따라 달라 보인다**(clienttail
    모듈 주석 · 설계문서 §7 P5 의 비용 재측정).
    """
    # ⛔ **Claude 패널이 아니면 들여다보지 않는다**(pytmux-901). 종전에는 `claude` 를 광고한
    #   클라(GUI)가 붙으면 **모든** 패널이 15틱마다 경로 해석에 들어갔고, 못 찾은 패널은
    #   `_xc_resolve_n = 4` 라 약 2초마다 executor 로 후손 프로세스 탐색(Windows = 프로세스
    #   표 조회 · 자식 프로세스 생성)을 다시 돌렸다 — 실측: 셸 16개 · 유휴 · GUI 하나에 서버
    #   CPU 8.3%(틱 본문은 0.6%). 트랜스크립트 경로는 `_hdr_claude` 가 내려갈 때 어차피 비우므로
    #   (`_scan_claude`) 그 바깥에서 찾는 것은 뜻이 없다. 카운터도 안 건드린다 — Claude 가 뜨는
    #   첫 틱에 `due` 가 곧바로 참이라 첫 꼬리가 늦지 않는다.
    if not (pane._claude or pane._hdr_claude or pane._fmt_unknown):
        return None
    if not clienttail.due(pane, force):
        return None
    try:
        path = server._xc_resolve_path(pane)
    except Exception:
        return None                    # best-effort — 표시용이 본 흐름을 막지 않는다
    if not path:
        return None
    return clienttail.pane_tail(pane, path, force=force)


def server_pane_overview(server, pane, info):
    """트리/개요 패널 정보에 Claude 상태/사용량을 덧붙인다. (세션 누계 토큰 `tokens`(#18)는
    pytmux-885 에서 토큰 회계와 함께 걷었다.)"""
    info["claude"] = pane._claude
    info["usage"] = pane._claude_usage


def _track_typed(server, pane, data):
    """친 바이트로 프롬프트를 모으고, Enter 가 그것을 바꿨으면 status 로 알린다(pytmux-1097 ·
    Rust `note_fast_keys` 와 같은 규칙). 셸 패널의 명령은 화면 상태를 안 바꿔 스캔이 못 알린다."""
    was = pane.last_prompt
    server._track_prompt(pane, data)
    if pane.last_prompt != was:
        sess = server._session_of_pane(pane)
        if sess is not None:
            server._broadcast_status(sess, full=False)


def server_input(server, pane, data):
    """사용자 입력 1건의 Claude 부수효과: 프롬프트 추적(헤더용) + 프롬프트 직접 선택 해제."""
    _track_typed(server, pane, data)
    # 사용자가 직접 친 입력은 프롬프트 직접 선택을 지운다(pytmux-853 · 다른 클라가 쳐도).
    from . import promptsel
    promptsel.server_input(server, pane)
    # 사용자가 직접 친 Ctrl+G 는 정확 채널의 timeout 흔적을 걷는다(pytmux-857 결함 3) —
    # 흔적이 없으면(거의 언제나) 기능 모듈을 타지 않는다.
    if getattr(server, "_exact_stale", None):
        from . import exactedit
        exactedit.user_input(server, pane, data)


def server_paste(server, pane, data):
    """붙여넣기(모바일 받아쓰기·자동완성 포함)도 프롬프트 추적에 반영(헤더용)."""
    _track_typed(server, pane, data)
    from . import promptsel
    promptsel.server_input(server, pane)


def server_command(server, client, sess, action, msg):
    """Claude 명령 액션을 처리하고 코어가 따를 후속 지시를 반환한다(없으면 None).
    serverio._handle_cmd 의 Claude elif 분기에서 이전. 반환값 의미:
    'handled'=추가 회신 없음, 'send_full'=요청 클라에 _send_full,
    'broadcast'=_broadcast_session(sess) 후 _send_full(원래 동작과 동일)."""
    if action == "set_claude_perm_mode":
        # footer 클릭 팝업: 활성/지정 패널 권한모드 목표 설정.
        server.set_claude_perm_mode(sess, str(msg.get("target", "")),
                                    pane_id=msg.get("id"))
        return "handled"
    if action == "set_claude_auto_redraw":
        server.set_claude_auto_redraw(msg.get("value"))
        return "send_full"
    if action == "set_claude_auto_yes":
        server.set_claude_auto_yes(msg.get("value"))
        return "send_full"
    if action == "refresh_usage":
        # pytmux-880(시나리오 §13 Q1): 수동 갱신 = **OAuth 사용량 API 를 지금 한 번** 부른다 —
        # 주기·물러섬을 무시한다(force). 숨은 `/usage` 프로브는 걷었다(`claude` 를 안 띄운다).
        server._spawn(server.refresh_usage_api(force=True), "refresh_usage")
        return "send_full"
    # (`set_token_debug` — 토큰 회계 진단 로그 토글 — 은 pytmux-885 에서 걷었다. 옛 클라가
    #  보내면 이 훅이 None 을 돌려 코어가 「모르는 action」 으로 조용히 무시한다.)
    if action == "jump_prompt":
        # esc ctrl+↑/↓: 활성 Claude 패널을 이전/다음 프롬프트 위치로 스크롤.
        # 스크롤만 바뀌므로 그 패널 프레임만 다시 보내면 된다(send_full).
        server.claude_jump_prompt(sess, str(msg.get("direction", "up")))
        return "send_full"
    if action == "set_prompt_clear":
        server.set_prompt_clear(sess, msg.get("value"))
        return "send_full"
    if action == "set_prompt_clear_message":
        server.set_prompt_clear_message(str(msg.get("msg", "")))
        return "handled"
    if action == "pc_queue_add":
        server.pc_queue_add(sess, str(msg.get("cmd", "")))
        return "send_full"
    if action == "pc_queue_clear":
        server.pc_queue_clear(sess)
        return "send_full"
    return None

# 외부 CLI(`pytmux cmd <c> [on|off]`) 토글 → set_* 셋터 이름. 종전엔 코어
# server._ONOFF_CONTROLS 에 있어 플러그인 부재 시 setter 미존재로 크래시가 났다
# (delete-to-disable 위반). 이제 이 플러그인이 소유한다 — 부재 시 server_control
# 훅 자체가 사라져 코어가 'unknown' 을 깨끗이 회신한다.
_CLI_TOGGLES = {
    "claude-auto-yes": "set_claude_auto_yes",
    "auto-yes": "set_claude_auto_yes",
    # (`claude-statusline-bridge` 는 pytmux-880 에서 걷었다.)
    # pytmux-857: 정확 채널(기본 off) — 같은 결로 헤드리스 CLI 토글만 둔다.
    "claude-edit-exact": "set_claude_edit_exact",
}

# pytmux-926: `:settings` 의 Claude 줄 셋 중 나머지 둘 — 인자가 on/off 로 안 접히거나(3-state)
# 세션(활성 패널)이 필요해 위 표의 모양에 안 들어간다. 인자 풀이는 정본 `:` 명령과 같은 규칙
# (`cmdmap.redraw_arg` · `tooltable.onoff`)이라 CLI 와 명령 줄이 같은 값을 고른다.
def _cli_auto_redraw(server, sess, args):
    from . import cmdmap
    return server.set_claude_auto_redraw(cmdmap.redraw_arg(args))


def _cli_prompt_clear(server, sess, args):
    from pytmuxlib.tooltable import onoff
    return "on" if server.set_prompt_clear(sess, onoff(args)) else "off"


_CLI_SETTERS = {
    "claude-auto-redraw": _cli_auto_redraw,
    "auto-redraw": _cli_auto_redraw,
    "prompt-clear": _cli_prompt_clear,
    "prompt-clear-mode": _cli_prompt_clear,
}

# 원격 보기(federation) 릴레이 액션(Registry.relay_actions 가 코어 화이트리스트와
# 합집합). 코어 serverremote._REMOTE_RELAY_ACTIONS 에서 이전(delete-to-disable):
# 활성 패널 단위 Claude 토글. 각 액션의 상세 사유는 종전
# serverremote 주석 참조(엉뚱한 탭 AR 방지·원격 토큰 출처 일치 등).
# jump_prompt: 원격 탭을 보는 중엔 **그 원격** 패널의 스크롤백을 점프해야 한다 —
# 릴레이하지 않으면 보이지도 않는 로컬 패널이 조용히 스크롤된다(§1.7-c 동형 버그).
# (token_sync 는 pytmux-883 에서 동기화와 함께 걷었다 — 옛 클라가 보내면 서버는 테이블에 없는
#  action 의 규약대로 조용히 무시한다.)
# (원격 토큰 팝업 조회 `request_token_log` 는 pytmux-884 에서 그 팝업과 함께 걷었다 — 옛 클라가
#  보내면 서버는 테이블에 없는 action 의 규약대로 조용히 무시한다.)
relay_actions = {"set_prompt_clear", "jump_prompt"}


def server_control(server, sess, c, args):
    """외부 CLI 의 claude/token 토글 명령을 처리한다(코어 handle_control 이 자기
    표에 없을 때 위임). on/off 인자를 파싱해 플러그인 소유 셋터를 호출하고 결과
    상태 문자열('on'/'off')을 돌려준다. 아는 명령이 아니면 None(코어가 unknown)."""
    from . import cmdmap
    notice = cmdmap.retired(c)
    if notice is not None:
        return i18n.t(notice)          # 은퇴 안내(REC pytmux-930 · 이름 동기화 pytmux-1056)
    setter = _CLI_SETTERS.get(c)
    if setter is not None:
        return setter(server, sess, args)
    setter_name = _CLI_TOGGLES.get(c)
    if setter_name is None:
        return None
    val = True if "on" in args else (False if "off" in args else None)
    return "on" if getattr(server, setter_name)(val) else "off"


# (패널 종료 직전 훅 `pane_closing` — 닫히는 Claude 패널의 확정 토큰을 같은 계정 생존 패널로
#  이관(#20) — 은 pytmux-885 에서 토큰 회계와 함께 걷었다. 그 훅이 하던 일이 그것뿐이라 코어
#  servertree 의 호출 자리도 함께 걷었다.)


# ---- Pane Claude 상태 소유(S4) — panestate 모듈에 위임 ----
def pane_init(pane):
    from .panestate import init_pane
    init_pane(pane)


def pane_reset(pane):
    from .panestate import reset_pane
    reset_pane(pane)


def pane_serialize(pane):
    from .panestate import serialize
    return serialize(pane)


def pane_restore(pane, data):
    from .panestate import restore
    restore(pane, data)


# (서버 `token_log` 회신 → 토큰 팝업(`handle_message`)과 그 요청 `request_token_log` 의 서버 쪽
#  (`handle_server_request` → `token_log_payload`)은 pytmux-884(토큰 은퇴 B5)에서 걷었다. 옛 상류가
#  `token_log` 를 보내도 정본 `_dispatch` 의 기능 갈래가 아무도 안 집어 조용히 지나간다.)


def client_prompt_text(app, pane_id, rows=False):
    """패널 화면에서 라이브 입력박스의 현재 텍스트를 긁어 돌려준다(작성창
    open_compose 의 시드/비우기 fallback). **Claude 패널일 때만** — 셸 프롬프트
    (`~/dir ❯ `)를 입력 텍스트로 오긁지 않게 pane_claude 의 claude 상태로 게이트.
    클라가 이미 들고 있는 pane_content(렌더 셀)와 pane_wrap(soft-wrap 표식)에서
    행 문자열을 만들어 claude_input_box 로 파싱한다. 입력박스를 못 찾으면 None.

    `rows` 면 Claude 가 접은 자리마다 행을 나눈 글(`fold_rows_text` · pytmux-942)을 돌려준다 — 통째 대체가
    End·Ctrl+U 횟수를 **화면 행** 수로 세게(그 두 키는 접힌 행 단위로 움직인다)."""
    info = (getattr(app, "pane_claude", None) or {}).get(pane_id) or {}
    if not info.get("claude"):
        return None        # Claude 패널 아님 → 긁지 않음(셸 프롬프트 오긁기 방지)
    content = (getattr(app, "pane_content", None) or {}).get(pane_id)
    if not content:
        return None
    grid, cursor = content
    lines = ["".join(seg[0] for seg in row) for row in grid]
    wrap = (getattr(app, "pane_wrap", None) or {}).get(pane_id) or ()
    cy = cursor[1] if cursor else None
    from .claude import claude_input_map, fold_rows_text
    im = claude_input_map(lines, wrap, None if cy is None else (None, cy))
    return fold_rows_text(im) if rows and im.text is not None else im.text

# ---- 클라이언트 콘텐츠-레이어 렌더/상태 훅(Phase 2c) ----
# :settings 팝업의 'Claude' 카테고리와 링크 줄은 도구 표 `TOOL_SETTINGS` 로 옮겼다(S08).

# Claude Code 상태 아이콘(탭): 대기 ○ / 처리중 ◐ / esc 로 중단된 채 ⏸ / 리밋 멈춤 ⊘.
# 코어 clientwidgets.TabBar.CLAUDE_ICON 에서 이전(delete-to-disable, 2026-07-07).
# `interrupted`(pytmux-714)는 서버 탭 집계(`_tab_claude`)에만 있는 값이다.
_TAB_GLYPH = {"idle": "○", "busy": "◐", "interrupted": "⏸", "limit": "⊘"}


def client_tab_glyph(app, tab):
    """탭바 한 탭 앞에 붙일 Claude 상태 글리프(코어 TabBar 가 접두로 그린다).
    서버 status 가 실은 탭별 집계 tab['claude'](idle/busy/limit)를 이 아이콘으로
    매핑한다. 플러그인 부재 시 이 훅이 사라져 접두 글리프가 안 나온다."""
    return _TAB_GLYPH.get(tab.get("claude"))


def client_render(app, cells, W, H):
    """코어 _composite 가 콘텐츠를 그린 뒤 호출 — Claude 프롬프트 헤더를 그리고
    footer 클릭존(권한모드/원격제어)을 스캔해 app zone dict 를 채운다. 디렉토리를
    지우면 이 훅이 사라져 헤더·클릭존이 전혀 나타나지 않는다(delete-to-disable)."""
    from .clientrender import render
    render(app, cells, W, H)


def client_status(app, msg):
    """서버 status 의 Claude 필드를 클라가 흡수한다(코어 _dispatch status 에서 위임).
    패널별 Claude 상태(pane_claude) 갱신.

    (인패널 /usage 자동 팝업은 2026-06-17 제거 — §3.9. 사용자가 Claude 패널에서
    /usage 를 직접 띄워 보고 있는데 같은 내용을 전용 모달로 덮는 게 불필요·방해라서.
    수동 usage-panel/limits 명령과 그림자 /usage 질의·실측 캡처는 그대로 유지.)"""
    _update_claude(app, msg.get("panes_claude", []))
    # M16: 절감 신호 전이 → PTY 밖 에스컬레이션 훅(자리 비움 대응, §8). 코어
    # client._dispatch 에서 이리로 이전(S5a) — saver_hook_events 는 플러그인 소유
    # claude.py 의 함수라, 코어가 더는 claude 를 import 하지 않게 된다. _fire_hook 은
    # 코어의 범용 셸-훅 디스패처(after-new-window 등과 공유)라 그대로 호출한다.
    from .claude import saver_hook_events
    for ev, env in saver_hook_events(app._saver_prev, msg):
        app._fire_hook(ev, env=env)


def client_statusbar_init(app, status):
    """하단 상태줄 위젯 생성 직후 — Claude 상태 속성을 안전한 기본값으로 설치한다
    (코어 StatusBar.__init__ 에서 빼낸 claude_* 필드).
    흡수(absorb)·렌더(render_segs)가 이 속성들을 읽고 쓴다."""
    from .clientstatus import init_defaults
    init_defaults(status)


def client_statusbar_update(app, status, msg):
    """하단 상태줄 위젯에 status 메시지의 Claude 필드를 흡수(코어 StatusBar.
    update_status 의 Claude 블록 이전)."""
    from .clientstatus import absorb
    absorb(status, msg)


def client_statusbar(app, status, segs, w, w0=None):
    """하단 상태줄 좌측에 Claude 세그먼트(모델·컨텍스트·토큰Σ·예산·카운트다운·경고)를
    그리고 클릭존을 채운다(코어 StatusBar._render_main 의 Claude 블록 이전). w0=들어오는
    누적 셀폭(P6) → render_segs 가 ux0/left 재합산을 생략하고 새 누적 폭을 반환한다."""
    from .clientstatus import render_segs
    # 항목6: 활성 탭이 원격 병합 탭이면 배지를 분홍으로(원격 컨텍스트 신호).
    vr = getattr(app, "_viewing_remote", None)
    viewing_remote = bool(vr()) if callable(vr) else False
    return render_segs(status, segs, w, w0, viewing_remote=viewing_remote)


def plugin_badges(server, sess, msg):
    """상태줄 표식을 **자료로** 준다(Tier B ③ · P6 후반).

    위 `client_statusbar` 와 **같은 규칙**(`statusbadges.badges`)이고 다른 것은 도착
    방식뿐이다 — 정본은 자기 프로세스에서 그 목록으로 세그먼트를 만들고, 네이티브
    클라는 이 자료를 받아 칩으로 그린다. rec 배지가 먼저 밟은 길이다.

    값은 `server_status` 가 방금 채운 `msg` 를 그대로 읽는다 — 같은 것을 두 번
    계산하면 두 클라가 다른 것을 볼 수 있는 자리가 하나 생긴다.

    `kind` 는 **정본이 클릭존을 붙이는 데 쓰는 이름**이라 와이어에도 그대로 실린다.
    누르면 무엇을 하는지는 `do` 가 말한다 — `statusbadges` 가 `usage`·`ctx` 에
    `do="claude-usage"`(OAuth 사용량 API 를 지금 다시 부른다 · pytmux-884 §13 Q2)를 싣고,
    `model` 에는 안 싣는다(열던 고르개를 걷었다 · §13 Q3). 네이티브 클라도 그 칸을 누르면
    그 이름을 서버로 되돌려 보낸다(pytmux-604 · pytmux-626)."""
    from .statusbadges import badges
    return badges(msg)


def plugin_triggers(server, sess, req):
    """Claude 패널 **안**의 누르는 자리(pytmux-2 · pytmux-23).

    # 왜 서버가 내나

    규칙(어느 문구가 누르는 자리인가)은 오래 정본 클라 안에만 있었다 — 파이썬/
    Textual 모양이라 소켓을 못 건넜고, 그래서 GUI 에서는 권한모드 footer 를 눌러도
    아무 일이 없었다. 이제 규칙은 [`footerzones`](footerzones) 한 벌이고 정본과
    서버가 **같은 함수**를 부른다. 여기서 하는 일은 그 규칙을 이 클라의 화면 사정
    (패널 사각형)에 대고 돌려 자리로 옮기는 것뿐이다.

    # 이제 넷을 다 낸다 — 길이 둘이라서

    종전에는 `perm`·`tokens` 둘만 냈다. 나머지 둘은 **화면이 아니라 동작**이라
    (`do` 만 실어 두면 *"선언은 있고 배선이 없는 칸"* 이 된다는 pytmux-20 의 규율)
    빠져 있었는데, 그 둘은 성격이 서로 다르고 각자 갈 길이 있었다:

    - `remote` — 정본에서도 **판**이다(`_open_remote_control` = 원격 제어를 설명하는
      InfoScreen + `[r]` 토글). 그러니 나머지 화면과 같은 길이다: `opens` 를 싣고
      클라가 `plugin_open` 으로 되돌려 보낸다(`footerzones.OPENS`).
    - `interrupt` — 정본에서도 팝업이 아니라 `send_input_pane(pid, ESC)` 한 줄이다.
      그러니 **칠 글자를 자리와 함께** 싣는다(`footerzones.SENDS`). 클라는 그 뜻을
      모른 채 그 패널로 넘길 뿐이라 계약(설계 §4.4)은 그대로다.

    ⛔ **`plugin_overlay_action` 은 이 자리들의 길이 아니다.** 그 명령은 보낸 이름을
    넘기기 전에 *"그 클라가 그 오버레이를 켰나"* 를 본다(`servercmd` 의
    `state is None → return`). Claude footer 는 오버레이가 아니라 **패널 내용**에서
    나오는 자리라 그 상태가 영영 없고, 그래서 그리로 보낸 클릭은 **조용히 사라진다** —
    눌렀는데 아무 일도 안 나는, 이 저장소의 상습 결함 그대로다.

    # 차례가 곧 우선순위다

    `zones` 는 목록이고 클라는 **먼저 맞는 것**을 집는다. 그래서 싣는 차례가 그
    클라의 우선순위가 된다 — 정본이 자기 안에 갖고 있던 그 순서(`interrupt` 먼저)를
    `footerzones.PRIORITY` 한 벌로 옮겨 여기서도 같은 차례로 싣는다.
    """
    from .footerzones import OPENS, PRIORITY, SENDS, scan_pane
    win = getattr(sess, "active_window", None) if sess is not None else None
    if win is None:
        return {}
    zones = []
    for r in req.get("panes") or []:
        p = win.pane_by_id(r["id"])
        if p is None or not getattr(p, "_claude", None):
            continue
        try:
            lines = visible_lines(server, p)
        except Exception:
            continue
        found = scan_pane(lines[:r["h"]], r["x"], r["y"], r["w"], r["h"])
        for kind in PRIORITY:
            got = found.get(kind)
            if got is None:
                continue
            x0, x1, y = got
            opens, send = OPENS.get(kind, ""), SENDS.get(kind, "")
            # 둘 다 없으면 **자리를 안 만든다** — 누를 수는 있는데 아무 일도 안 나는
            # 칸이 그 순간 생긴다(pytmux-20 의 규율).
            if x1 <= x0 or not (opens or send):
                continue
            zone = {"x": x0, "y": y, "w": x1 - x0, "h": 1,
                    "pane": r["id"], "do": kind,
                    "opens": opens, "send": send}
            # 정본 esc 하단 동선은 활성 패널의 **권한모드 footer** 만 담는다
            # (`client._status_buttons` 의 `perm` · pytmux-604) — 그 판정을 서버가 선언한다.
            if kind == "perm":
                zone["nav"] = True
            zones.append(zone)
    return {"zones": zones}

def plugin_command_action(name, args):
    """명령 이름 + 인자 → `(서버 액션, 인자 dict)`(pytmux-35).

    # 무엇이 달라졌나

    종전에 네이티브 클라는 플러그인 명령을 **전부** `plugin_open`("화면을 다오")으로
    보냈다. 화면을 여는 명령에는 맞지만 **상태를 바꾸는 명령**에는 통째로 틀린 길이라
    서버가 거절했고, 사용자에게는 죽은 줄로 보였다(팔레트에 보이는데 안 먹는 열여덟).

    고치는 길은 리포트가 *"가장 옳은 길"* 로 적은 것이다 — **서버가 플러그인 명령을
    직접 받는다.** 이름을 액션으로 옮기는 규칙은 [`cmdmap`](cmdmap) 한 벌이고
    정본도 같은 표를 쓴다(`handle_command`).

    `None` 이면 **내 것이 아니다** — 부르는 쪽이 화면 스펙 경로로 넘어간다.

    ⚠ **실행하지 않는다.** 그 액션을 어느 표가 받는지는 서버가 안다(코어
    `_CMD_TABLE` → 플러그인 `server_command` 순). 여기서 우리 `server_command` 를
    직접 부르면 **코어 표가 받는 액션이 죽는다** — 은퇴한 `set_claude_account` 가 그랬다
    (2026-08-03 에 실제로 그렇게 만들었다가 골든이 잡았다 · 그 액션은 pytmux-885 에서 걷었다).
    """
    from . import cmdmap
    return cmdmap.to_action(name, args)


def plugin_screen(server, sess, req):
    """Tier C — claude-code 의 판을 **자료로** 준다(pytmux-20).

    턴 목록 판은 자기 모듈(`turnspanel`)이, 나머지(큐 목록 · 플랜/거부 · 권한모드 · 원격 제어)는
    `screenspec` 이 짓는다. 토큰 팝업의 GUI 대역(한도 판 `usage-panel` · 일별·기간·세션·머신·
    경고 이력 판 · 모델 고르개)은 pytmux-884(토큰 은퇴 B5)에서 걷었다.
    옛 판 id 로 늦게 온 동작은 `None`(「그 화면 없음」)이다.
    """
    from . import screenspec, turnspanel
    do = req.get("do")
    # 턴 목록 판(pytmux-705) — 자기 모듈이 열기·동작을 다 든다.
    if ((do == "open" and req.get("name") in turnspanel.NAMES)
            or (do != "open" and req.get("id") in turnspanel.IDS)):
        return turnspanel.screen(server, sess, req)
    if do == "open":
        return screenspec.open_spec(server, sess, req.get("name"),
                                    req.get("args") or (),
                                    req.get("state"))
    return screenspec.action(server, sess, req)

# (client_status_tabs 훅 — 통합 상태 팝업의 '토큰 사용량' 탭 — 은 token-log 통합
#  (2026-06-12)으로 제거. 통합 상태 팝업은 서버 탭 하나다 — REC 탭은 pytmux-930 에서 걷었다.)


def handle_command(app, c, args):
    # 팝업(명령 전용 + 클릭/ESC 겸용) — 클릭/렌더 경로의 open_* 는 아직 코어에 있어
    # (Phase 2 이전 예정) 여기선 그 메서드를 호출한다. 디렉토리를 지우면 명령 경로는
    # 사라지지만 클릭 경로는 Phase 2 까지 코어에 남는다(단계적 추출).
    _retired = _cmdmap().retired(c)
    if _retired is not None:
        # 은퇴 명령(REC pytmux-930 · 이름 동기화 pytmux-1056) — 화면도 액션도 없이 안내만.
        # 서버·GUI 와 같은 글이다.
        app.display_message(i18n.t(_retired), 6.0)
    elif c in ("claude-detail", "plan-detail"):
        # ★ **정본이 스펙을 청한다**(pytmux-468 걸음 4). 이 판의 글은 서버가 짓고
        #   (`screenspec._detail_spec` → `detail.detail_lines`) 회신을 코어의 Tier C
        #   렌더러(`_open_plugin_text`)가 그린다 — 그래서 두 클라가 **같은 글자**를
        #   보고, 같은 판을 위해 Textual 화면을 하나 더 쓰지 않는다.
        app.send_cmd("plugin_open", name="claude-detail")
    elif c in ("turns", "claude-turns"):
        # 턴 목록 판(pytmux-705) — claude-detail 과 같은 길: 서버가 스펙을 짓고 정본은
        # 범용 Tier C 렌더러(`clientspec`)로 그린다.
        app.send_cmd("plugin_open", name="claude-turns")
    # (`claude-token-log`·`usage-panel`·`model` 과 별칭은 pytmux-884 에서 은퇴했다 — 위
    # ★ 토글/주입 명령은 **표 한 벌**이 액션으로 옮긴다(`cmdmap` — pytmux-35).
    #   종전에는 이 `elif` 사슬이 그 규칙을 혼자 갖고 있었고, 그래서 네이티브 클라는
    #   같은 명령을 보낼 길이 없었다(액션 이름도, 인자 칸 이름도, 3-state 파싱도
    #   전부 여기 안에 있었다). 이제 서버가 같은 표로 푼다 — 규칙은 한 벌이다.
    elif _cmdmap().to_action(c, args) is not None:
        action, kw = _cmdmap().to_action(c, args)
        app.send_cmd(action, **kw)
        # 한 마디가 필요한 것만 여기서 덧붙인다(알림은 클라의 일이라 표가 못 나른다).
        if action == "refresh_usage":
            # 서버가 OAuth 사용량 API 를 지금 한 번 부른다(pytmux-880 · 주기·물러섬 무시).
            # 회신은 status 로 반영.
            app.display_message(i18n.t("ccmsg.usage_querying"), 4.0)
        elif action == "pc_queue_clear":
            app.display_message(i18n.t("ccmsg.pc_cleared"))
    elif c in ("prompt-clear-queue", "pc-queue"):
        # 여기 오는 것은 **무인자**뿐이다 — 인자가 있으면 위 `cmdmap` 이 이미
        # 액션으로 옮겼다(쌓기·비우기). 무인자는 화면이라 표가 못 나른다.
        _pc_queue(app)
    else:
        return False
    return True


def _pc_queue(app):
    # prompt-clear-queue(무인자) — 현재 큐 목록 팝업(#4). 인자가 있는 갈래
    # (`<명령>` 쌓기 · `-c|clear` 비우기)는 `cmdmap.pc_queue_arg` 가 정한다.
    from pytmuxlib.clientscreens import InfoScreen
    q = app.status.prompt_clear_queue
    lines = [f"{i + 1}. {cmd}" for i, cmd in enumerate(q)] or \
        [i18n.t("ccmsg.pc_queue_empty")]
    app.push_screen(InfoScreen(lines, title=i18n.t("ccmsg.pc_queue_title")))


# ★ 화면 스펙 모듈을 **로드 시점에** 물린다(지연 import 가 아니다). 스펙을 짓는 것은
#   화면을 열 때지만 그 안의 `i18n.register` 는 **그때 처음 돌면 늦다**: 정본 카탈로그를
#   훑어 ko→en 짝을 뽑는 자(`client/scripts/gen_server_strings.py`)는 `features.import_all()`
#   까지만 하므로, 등록이 지연 모듈에 있으면 그 짝이 아예 안 잡혀 **영어 사용자에게
#   한국어로 뜬다**.
#   무게 규칙은 지킨다 — 이 모듈은 최상단에서 `i18n` 만 읽는다(Textual 은 함수 안에서).
from . import screenspec  # noqa: E402,F401

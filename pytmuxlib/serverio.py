"""클라이언트 IPC·렌더 flush 루프·명령 디스패치 서버 로직 믹스인. `server.Server`
가 상속한다(§10 LLM 친화 리팩토링). 레이아웃/상태/트리 메시지 빌드(_layout_msg·
_status_msg·_tree_msg), 전체 동기화(_send_full)·브로드캐스트, flush 루프, 명령 처리
(_handle_cmd)·클라이언트 연결(handle_client)·입력/스크롤·서버 serve/shutdown 을 모은다.
동작 불변 — self.* 상태와 Server 의 다른 메서드를 그대로 참조한다."""
from __future__ import annotations

import asyncio
import base64
import binascii
import bisect
import contextlib
import hmac
import os
import secrets
import signal
import time
import traceback
from functools import partial

from . import closeask, featurecalls_io, featurecalls_life, foldview, ipc, pty_backend, ptyhostmgr, serverremote, version
from . import issue_focus, issue_pane_context, tooltable
from . import featurecalls_screens
from . import serveralert
from . import serverflood, serverperf
from .claude import sessionrestore
from .serverperf import _now as _pc
from .issue_registration import REQUEST_TYPE as ISSUE_LIFECYCLE_REQUEST
from .model import ClientConn, Pane, Session, highlight_segs
from .protocol import (FAST_MIN_GAP, FLUSH_HZ, HANDSHAKE_MAX_FRAME, HANDSHAKE_TIMEOUT, MAX_H,
                       MAX_W, MIN_H, MIN_W, PROTO_VERSION, SERVER_CAPS, SERVER_DIRECT_ACTIONS,
                       clamp_dim, frame_msg, read_msg, write_frames, write_msg)
from .ime import fix as _imefix
from .servercmd import DYNAMIC, FULL, HANDLED, _CMD_TABLE
from .ime.autoswitch import CAP_CHECK_LEFT, CAP_CHECK_PROMPT
from .serverremote import _REMOTE_BLOCK_ACTIONS, _REMOTE_RELAY_ACTIONS, upstream_knows

# 입력 빠른 길의 Windows 꼬리(pytmux-782 · 2026-12-07 실측): Windows 의 기본 타이머 해상도는
# ~15.6ms 라 `call_later(≤8ms)`(킥 최소 간격 FAST_MIN_GAP)와 `wait_for(…, 1/30)`(30Hz 틱)이
# **다음 15.6ms 눈금까지** 밀린다. 격리 서버 E1(키→screen 프레임, cmd.exe · N=600)에서 킥
# 켠 서버의 38% 가 12~20ms 덩어리에 몰렸고(p95 16.4ms), 해상도를 1ms 로 올리자 p95 7.5ms ·
# 평균 6.7→2.0ms 가 됐다. 그래서 flush 루프가 도는 동안만 이 프로세스의 해상도를 1ms 로
# 올린다(Windows 10 2004+ 는 프로세스 단위다 — 사용자의 다른 프로그램은 안 바뀐다).
# 다른 OS 는 아무것도 안 한다(그쪽 타이머는 이미 ms 미만이다).
HIRES_TIMER_MS = 1


def _winmm():
    """Windows 의 winmm(timeBeginPeriod/timeEndPeriod). 다른 OS·실패면 None.
    시험이 이 자리를 갈아끼워 «flush 루프가 실제로 부른다» 를 잰다."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        return ctypes.windll.winmm
    except (ImportError, OSError, AttributeError):
        return None


def _hires_timer(on: bool) -> None:
    """flush 루프 수명 동안 타이머 해상도를 1ms 로 올린다/되돌린다(짝을 맞춰 부른다)."""
    mm = _winmm()
    if mm is None:
        return
    try:
        (mm.timeBeginPeriod if on else mm.timeEndPeriod)(HIRES_TIMER_MS)
    except Exception:
        pass


# host 재연결 폭주 가드(옵션 C). host 가 '새 연결이 옛 연결을 대체'하므로 두 서버가 같은
# host 를 두고 다투면 백오프 없는 즉시 재연결이 무한 ping-pong → PTY 출력이 안 흐른다(빈
# 패널로 멈춤). 직전 연결이 STABLE 미만으로 끊기면 급속 churn 으로 보고 지수 백오프하며,
# 연속 급속 끊김이 MAX_BURST 를 넘으면 = 경쟁으로 판단한다. 자세한 처리는 _reconnect_host.
HOST_RECONNECT_STABLE_SEC = 5.0      # 이 시간 이상 붙어 있었으면 정상 → burst 리셋
HOST_RECONNECT_BACKOFF_BASE = 0.25   # 첫 급속 끊김 백오프(초); 이후 2배씩
HOST_RECONNECT_BACKOFF_CAP = 4.0     # 백오프 상한(초)
HOST_RECONNECT_MAX_BURST = 6         # 연속 급속 끊김 한계 → 경쟁 판단

# H-2 느린 소비자 가드: 한 클라의 송신버퍼가 이만큼 쌓이면(드레인을 못 따라옴)
# 그 클라를 떨궈 flush 루프가 전체를 끌고 멈추지 않게 한다. write 자체도 타임아웃으로
# 감싸 영구 hang 을 끊는다(백스톱).
_CLIENT_WRITE_HIGH_WATER = 8 * 1024 * 1024   # 8MiB 송신버퍼 백로그
_CLIENT_WRITE_TIMEOUT = 5.0                   # 한 배치 write+drain 상한(초)
# serve 가 내려갈 때 자기 루프들(flush·liveness…)이 취소를 끝내기를 기다리는 상한(초 · pytmux-838).
# 시험 하니스의 거두기 시한(2초 · `tests/harness._reap_serve`)보다 짧아야 한다.
_LOOP_REAP_TIMEOUT = 1.0
# 보안검수 2026-07-04 S1(레드팀 M2-c): 인증 전(핸드셰이크) 동시 연결수 상한. Windows
# 제어채널은 tcp:127.0.0.1 루프백이라 비인가 로컬 사용자가 토큰 없이 connect() 가능 —
# 각 연결이 최대 HANDSHAKE_TIMEOUT(10초) 동안 상주하므로 수천 개를 동시에 열어 단일스레드
# 데몬의 fd/메모리/이벤트루프를 고갈시키는 slowloris 를 이 캡으로 막는다. 인증된(attach된)
# 클라 수는 캡하지 않는다 — 핸드셰이크 읽기 구간만 카운트한다.
_MAX_PREAUTH_CONNS = 128
# hello 의 `caps`(클라 능력 광고) 개수 상한. 정상 클라는 한두 개다 — 상한은 상대가
# 프레임 상한(MAX_FRAME)까지 채운 목록을 서버가 집합으로 들고 있지 않게 한다.
_MAX_CAPS = 64
# `_handle_cmd` 가 `_CMD_TABLE` 을 보기 **전에** 직접 받고 돌아가는 action(페더레이션 진입/해제 ·
# 원격 새 탭). 표에 줄이 없으므로 서버 능력 광고(`server_caps_msg`)에 따로 더한다 — 빠뜨리면 새
# 클라가 «이 서버는 remote_attach 를 모른다» 로 읽는다. `_handle_cmd` 에 action 이름을 직접 비교하는
# 갈래를 더하면 여기도 더한다(`tests/test_server_caps.py` 가 소스를 긁어 표 ∪ 이 목록에 다 있는지 잰다).
# 값 정본은 스펙 `pytmuxlib/spec/server_caps.json` 의 `direct_actions`(`protocol.SERVER_DIRECT_ACTIONS`).
_DIRECT_ACTIONS = SERVER_DIRECT_ACTIONS


def server_caps_msg() -> dict:
    """서버 능력 광고 한 통(pytmux-865 · 와이어 계약 = `protocol.py` 의 «서버 능력 광고» 주석).

    `actions` 는 손으로 적지 않는다 — 지금 `_CMD_TABLE` 과 `_DIRECT_ACTIONS` 에서 뽑는다(이름순 —
    같은 서버면 같은 바이트). hello 한 번에 한 통이라 매번 지어도 싸다(캐시하면 늦게 등록된 줄을
    놓칠 길만 생긴다)."""
    return {"t": "server_caps",
            "actions": sorted(set(_CMD_TABLE) | set(_DIRECT_ACTIONS)),
            "caps": sorted(SERVER_CAPS)}


# 셀 픽셀 크기(`cw`·`ch` — pytmux-793 S2)의 상한. 장치 픽셀이라 고배율 화면의 큰 글꼴도 수십 대다.
_MAX_CELL_PX = 512


def _cell_px_of(msg):
    """hello/resize 의 ``cw``·``ch``(장치 픽셀 셀 크기) → (cw, ch) 또는 None.

    둘 다 1..``_MAX_CELL_PX`` 의 정수여야 한다(bool 은 정수가 아니다 — JSON true 가 1 로 새지
    않게). 하나라도 틀리면 통째로 None 이다(반쪽 값으로 배치를 셈하지 않는다)."""
    cw, ch = msg.get("cw"), msg.get("ch")
    if type(cw) is not int or type(ch) is not int:
        return None
    if not (1 <= cw <= _MAX_CELL_PX and 1 <= ch <= _MAX_CELL_PX):
        return None
    return (cw, ch)


_WINDOW_SWITCH_ACTIONS = {"select_window", "next_window", "prev_window", "last_window"}


def _switch_evidence(client, pane):
    arm = getattr(pane, "_switch_arm", None)
    if arm is not None:
        switch_id, requester, boundary = arm
        if (requester is client
                and switch_id != getattr(client, "_switch_full_id", None)
                and pane._fed_bytes + pane._coalesced_bytes > boundary):
            return switch_id
    return None


def _native_key(native):
    """네이티브 상태의 **비교용 열쇠**(pytmux-458).

    상태 dict 는 중첩이라 그대로는 튜플 비교에 못 넣는다. 여기서 한 겹 펴서 정렬한다 —
    ⛔ `str(native)` 로 접지 않는다: dict 의 문자열화는 **삽입 차례**를 타서 같은 내용이
    다른 열쇠가 되고, 그러면 30Hz 로 같은 그림을 흘린다(이 열쇠가 막으려는 그것).
    """
    return tuple(
        (name, tuple((pane, tuple(sorted(state.items())))
                     for pane, state in sorted(panes.items())))
        for name, panes in sorted(native.items())
    )


# 死-클라 회수(_liveness_loop): 클라는 net_ping_interval(기본 0.5초)마다 ping 을
# 보낸다. ping 을 한 번이라도 보낸(=ping 켜진) 클라가 이 시간 넘게 완전 무응답이면
# 반-열린 TCP/콘솔 닫힘/웨지로 死한 고아로 보고 회수한다. 핀(=세션 공유 크기는
# min)을 풀어 남은 클라가 제 크기로 다시 자라게 한다(빈 띠 해소). 기본 ping 주기의
# 60배라 정상 클라는 절대 걸리지 않고, 느리게 설정한 ping(수 초)도 넉넉히 견딘다.
CLIENT_IDLE_TIMEOUT = 30.0          # 이 시간(초) 넘게 무응답이면 死로 보고 회수
CLIENT_LIVENESS_SWEEP_SEC = 5.0     # 死-클라 회수 점검 주기(초)
# pytmux-663: resume 기동에서 연결을 붙잡는 상한(초). host 목록 조회가 멎어도 클라가
# 영영 매달리지 않게 — 넘기면 종전처럼 그냥 처리한다.
RESUME_GATE_TIMEOUT = 30.0
# 콜드 기동에서 pty-host 연결이 끝날 때까지 **패널을 만들 수 있는 연결**(hello·control)을
# 붙잡는 상한(초). 그 창에 온 attach 가 기본 세션을 만들면 첫 패널이 host 가 아니라
# in-process 로 떠서, 세션 유지 재시작(Windows)이 그 셸을 조용히 잃는다(2026-12-09
# test_blackbox_restart 실측: 단독 7회 중 6회). 실측 창은 70~80ms 다. 상한은 attach 기동 예산
# (`launcher.wait_server_authed` 4.0초)의 절반 — host 가 그보다 늦으면 종전처럼 in-process 로
# 간다(host 기동 예산 20초를 attach 에 물리지 않는다). `list`·`kill-server` 는 안 붙잡는다.
HOST_GATE_TIMEOUT = 2.0


def _scr_field(scroll):
    """screen/screen-delta 프레임에 실을 스크롤 위치 필드(`{"scr": N}`).

    **라이브(0)면 빈 dict** — 거의 모든 프레임이 라이브라 필드를 안 붙여야 대역폭과
    와이어 골든이 종전 그대로다. 클라는 필드 부재를 0(라이브)으로 읽는다."""
    return {"scr": scroll} if scroll else {}


# 유휴 틱 주차(pytmux-901 · 시나리오 `pytmux/server-latency-throughput-scenario-2026-12-09` M4).
# 실측(Windows · 격리 서버 · 셸만 · 출력 없음): flush 루프는 할 일이 없어도 초당 29회 깨서 틱
# 본문 한 번에 100~190 µs 를 썼다(그동안 render·serialize·write 는 0회). 그래서 «다음 틱이 할 일이
# 없다» 가 증명되면(`_flush_idle`) 루프를 **세운다** — 30Hz 타이머 대신 깨우개(`_FlushWaker`)만
# 기다린다. 깨우는 것: PTY 바이트(`_ingest_slice`) · 클라의 ping 아닌 메시지 · 붙음/떨어짐 · 킥.
# ⛔ 깨운 뒤에도 **박자는 종전 그대로다** — 깨움은 «일이 생겼다» 일 뿐이라 그 다음 틱은 정확히 한
# interval 뒤에 돈다(킥은 종전대로 곧바로). 그래서 첫 출력이 나가는 시각의 상한(한 interval)과
# 프레임 수로 세는 디바운스의 시간 전제는 안 바뀐다.
# `IDLE_PARK_MAX` 는 **안전판**이다: 깨우개를 안 지나고 상태를 바꾸는 길(지금 모르는 것)이 있어도
# 그 표시는 이 시간 안에 나간다. 이 상자에서 유휴 깨움은 초당 29 → 2 회가 된다.
IDLE_PARK = True
IDLE_PARK_MAX = 0.5
# 같은 틱 · 같은 패널 render 의 screen 프레임을 **바이트가 같은 클라끼리** 한 번만 인코딩한다
# (pytmux-901 · `_screen_frame` 의 `share`). 끄면 종전대로 클라마다 `frame_msg` 다 — 대조 시험이
# 두 값의 바이트를 견준다.
SHARE_FRAMES = True


class _FlushWaker:
    """flush 루프의 깨우개 — 종전 `asyncio.Event` + `asyncio.wait_for` 를 대신한다(pytmux-901).

    두 가지를 한다. ① **틱마다 태스크·취소·예외를 만들지 않는다** — `wait_for` 는 시간 초과마다
    현재 태스크를 취소해 `CancelledError`→`TimeoutError` 를 던지고 잡는다(유휴 틱은 전부 그
    길이다). 여기서는 퓨처 하나와 타이머 핸들 하나다. ② **주차**(`parked`) 중에는 `poke()` 도
    깨운다 — 주차하지 않았을 때의 `poke()` 는 표식만 남기고 박자를 안 건드린다(폭주 중 데이터가
    30Hz 틱을 앞당기면 안 된다 · 킥만 앞당긴다).

    `is_set`·`set`·`clear` 는 `asyncio.Event` 와 같은 얼굴이다 — `_kick_flush` 가 그대로 쓴다."""
    __slots__ = ("_loop", "_fut", "_kick", "_poke", "parked")

    def __init__(self, loop):
        self._loop = loop
        self._fut = None
        self._kick = False
        self._poke = False
        self.parked = False

    def is_set(self) -> bool:
        return self._kick

    def set(self) -> None:
        """킥 — 기다리는 중이면 곧바로 깨운다(주차 중이어도)."""
        self._kick = True
        self._resolve("kick")

    def clear(self) -> None:
        self._kick = False
        self._poke = False

    def poke(self) -> None:
        """«할 일이 생겼다» — 주차 중일 때만 깨운다."""
        self._poke = True
        if self.parked:
            self._resolve("poke")

    def _resolve(self, why: str) -> None:
        f = self._fut
        if f is not None and not f.done():
            f.set_result(why)

    async def wait(self, timeout: float) -> str:
        """`"kick"` · `"poke"`(주차 중에만) · `"tick"`(시간이 됐다) 중 하나."""
        if self._kick:
            return "kick"
        if self.parked and self._poke:
            return "poke"
        f = self._fut = self._loop.create_future()
        h = self._loop.call_later(timeout, self._resolve, "tick")
        try:
            return await f
        finally:
            h.cancel()
            self._fut = None


class ServerIOMixin:
    #: 돌고 있는 «떼어 놓은» 태스크들. ⛔ **이 집합이 있어야 하는 이유**(pytmux-410):
    #: `asyncio.create_task(...)` 의 반환값을 아무도 안 들면 이벤트 루프는 그 태스크를
    #: **약한 참조로만** 붙든다 — 파이썬 문서가 명시하는 함정이고, 실제로 GC 가
    #: **실행 도중에** 태스크를 거둬 간다. 증상은 「가끔 한 클라만 브로드캐스트를 못
    #: 받는다」이고, 부하가 높을수록(=GC 가 자주 돌수록) 자주 난다. QA 가 그것을
    #: 2026-08-26 에 한 번 잡았고(클라 3 중 1), 한가한 상자에서는 15/15 로 안 났다.
    #: 클래스 자리에 둔 것은 Server 가 여러 믹스인의 합성이라 `__init__` 이 한 곳이
    #: 아니어서다 — 인스턴스마다 따로 두려고 `_spawn` 이 처음 쓸 때 만든다.
    _bg_tasks = None
    #: 단계별 계측(pytmux-898 · `serverperf`) — 실제 서버는 `Server.__init__` 가 제 것을 쥔다.
    _perf = serverperf.FALLBACK

    def _spawn(self, coro, where: str):
        """코루틴을 떼어 놓고 돌린다 — **참조를 붙들고**, 터지면 로그를 남긴다.

        ⛔ 서버 코드에서 `asyncio.create_task(...)` 를 그냥 쓰지 않는다. 이유 둘:
        ⑴ 참조가 없으면 GC 가 실행 중인 태스크를 거둬 갈 수 있다(위 `_bg_tasks`).
        ⑵ 예외가 「Task exception was never retrieved」로 사라진다 — 데몬은 stderr 가
           /dev/null 이라 그 줄조차 안 보인다. 여기서 `_log_error` 로 받아 적는다.
        `tests/test_detached_tasks.py` 가 AST 로 이 규율을 지킨다.
        """
        if self._bg_tasks is None:
            self._bg_tasks = set()
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)

        def _done(t, where=where):
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            if t.exception() is not None:
                try:
                    raise t.exception()
                except Exception:
                    self._log_error(f"spawn({where})")

        task.add_done_callback(_done)
        return task

    @staticmethod
    def _content_rect(rect, bordered, border_status):
        """패널 박스 rect(x,y,w,h) → (cx,cy,cw,ch, box, titled). 테두리/상태줄을
        차감한 내용 영역을 돌려준다. box=테두리 좌표 [x,y,w,h] 또는 None,
        titled=상태줄 타이틀바를 그릴지. 표시 루프와 줌 중 숨은 패널 리사이즈
        (§2.6)가 같은 차감 규칙을 공유하도록 추출했다."""
        x, y, w, h = rect
        if bordered and w >= 3 and h >= 3:
            # 박스 테두리(상/하/좌/우) 안쪽이 내용 영역
            return x + 1, y + 1, w - 2, h - 2, [x, y, w, h], False
        if border_status and h > 1:
            return x, y + 1, w, h - 1, None, True
        return x, y, w, h, None, False

    def _advertised_mouse_track(self, p: Pane) -> int:
        """클라에 광고할 패널 마우스 트래킹 레벨. Windows 에서는 any-motion(3)을
        drag(2)로 캡한다 — ConPTY 가 주입된 any-motion SGR 리포트를 소비 못 하고
        프롬프트에 텍스트로 흘리기 때문(HANDOFF §10-H, win_mouse_motion 으로 복구).
        클릭/드래그(1000/1002)는 누출 증거 없어 그대로 둔다."""
        mt = p.mouse_track
        if (mt >= 3 and pty_backend.IS_WINDOWS
                and not getattr(self, "win_mouse_motion", False)):
            return 2
        return mt

    # ---- stale 마우스 트래킹 회수 -------------------------------------------
    # 마우스 트래킹은 **앱이 켜고 앱이 끈다**(DECSET ?1000/1002/1003/1006 h·l). 앱이
    # teardown 을 못 내고 죽으면(ssh 연결 끊김·SIGKILL) 패널 플래그가 켜진 채 남아,
    # 셸 프롬프트로 돌아온 뒤에도 클라가 마우스 리포트를 그 PTY 로 흘린다 → zsh 가
    # `\x1b[<35;61;31M` 을 텍스트로 받아 프롬프트에 `35;61;31M…` 이 박히고
    # `command not found: 31M35` 가 쏟아진다(실측 2026-07-30: `ssh playground-host`
    # 안의 Claude Code 가 `Connection reset by peer` 로 끊긴 패널. 그 패널만 계속 재발).
    # → 트래킹을 켠 프로세스 그룹을 기록해 두고, 그 그룹이 사라졌으면 stale 로 보고
    # 플래그를 회수한다. 판정에 `ps`(_fg_command, ~7ms)를 쓰지 않는다 — tcgetpgrp/
    # killpg 는 ioctl/시그널 검사 1회라 마우스 이벤트마다 불러도 무해하다.

    def _pane_fg_pgid(self, pane) -> int:
        """패널 PTY 의 포그라운드 프로세스 그룹 id(모르면 0). Windows(포그라운드 pgrp
        개념 없음)·host 모드(master_fd=-1)·렌더 전용 패널은 0 = 판정 불가."""
        if pty_backend.IS_WINDOWS or pane is None:
            return 0
        fd = getattr(pane, "master_fd", -1)
        if not isinstance(fd, int) or fd < 0:
            return 0
        try:
            pgid = os.tcgetpgrp(fd)
        except (OSError, AttributeError, ValueError):
            return 0
        # pgid 0/-1 은 절대 통과시키지 않는다 — POSIX 에서 kill/killpg 의 0 은
        # **호출자 자신의 그룹**(= pytmux 서버)이다(CLAUDE.md 2026-07-26 사고).
        return pgid if isinstance(pgid, int) and pgid > 1 else 0

    def _note_mouse_owner(self, pane) -> None:
        """지금 트래킹을 켠 앱(= 포그라운드 프로세스 그룹)을 소유자로 기록한다.
        _ingest_slice 가 '켜기 시퀀스를 본 슬라이스'에서만 부른다."""
        pgid = self._pane_fg_pgid(pane)
        if not pgid:
            return
        if (pgid == getattr(pane, "child_pid", -1)
                and getattr(pane, "_mouse_owner_pgid", 0) > 1):
            # 패널 셸이 전경인 순간에 도착한 '켜기'는 앱이 죽은 뒤 늦게 소화된 잔여
            # 출력일 공산이 크다(셸 자신은 마우스 트래킹을 켜지 않는다). 이미 있는
            # 소유자를 그걸로 덮으면 stale 판정이 통째로 무력화되므로 덮지 않는다.
            # (셸 없이 앱이 바로 도는 패널은 소유자가 아직 없어 첫 기록은 통과한다.)
            return
        pane._mouse_owner_pgid = pgid

    def _mouse_tracking_stale(self, pane) -> bool:
        """남은 마우스 트래킹이 stale(= 켠 앱이 더 이상 터미널을 안 읽는다)이면 True.
        모르면(소유자 미기록·Windows·EPERM) **False** — 살아 있는 앱의 마우스를
        빼앗지 않는 쪽으로 틀린다.

        판정 둘:
          ⓐ **패널 셸이 전경으로 돌아왔다**(fg == child_pid ≠ 소유자). 프롬프트 앞에선
            아무 앱도 리포트를 소비하지 않으니 남은 트래킹은 정의상 stale 이다.
            `owner != child_pid` 단서가 셸 없이 앱이 바로 도는 패널(팝업·명령 패널·
            `exec vim`)을 제외해 살아 있는 그 앱의 마우스를 뺏지 않는다.
          ⓑ 소유 그룹 **소멸**(killpg ESRCH) — fg 가 셸이 아닐 때(다른 앱이 떴다·
            판정 불가)의 폴백.
        ⓐ 가 따로 필요한 이유: 앱이 죽어도 셸이 거두기 전까지는 **좀비**로 남아
        killpg 가 여전히 성공한다 — ⓑ 만으로는 그 창에서 리포트가 프롬프트로 샌다
        (실측: test_stale_mouse_reaped_after_real_app_killed 가 이 구멍에 걸렸다)."""
        owner = getattr(pane, "_mouse_owner_pgid", 0)
        if pty_backend.IS_WINDOWS or not isinstance(owner, int) or owner <= 1:
            return False
        fg = self._pane_fg_pgid(pane)
        if fg and fg == owner:
            return False        # 그 앱이 아직 전경 = 확실히 살아 있다(시그널 불필요)
        shell = getattr(pane, "child_pid", -1)
        if (fg and isinstance(shell, int) and shell > 1
                and fg == shell and owner != shell):
            return True             # ⓐ 셸 프롬프트 복귀
        try:
            os.killpg(owner, 0)     # 시그널 0 = 존재 확인만(아무것도 보내지 않음)
        except ProcessLookupError:
            return True             # ⓑ 그룹 소멸 = 켠 앱이 teardown 없이 죽었다
        except OSError:
            return False            # EPERM 등 = 살아 있음/판정 불가
        return False

    def _drop_mouse_passthrough(self, pane) -> bool:
        """이 마우스 패스스루 바이트를 **버려야** 하면 True(그리고 stale 이면 회수).

        버리는 경우 둘:
          • 패널이 트래킹을 안 켰다(mouse_track 0) — 클라 레이아웃과 서버 상태가
            어긋난 순간(앱이 방금 껐는데 그 전에 출발한 이벤트가 도착)에도 리포트가
            셸에 텍스트로 박히지 않게 하는 최종 방어선이다.
          • 켠 앱이 이미 전경에서 사라졌다(_mouse_tracking_stale) → 플래그도 회수."""
        if pane is None:
            return True
        if not pane.mouse_track:
            return True
        return self._reap_stale_mouse(pane)

    def _reap_stale_mouse(self, pane) -> bool:
        """stale 이면 패널 마우스 플래그를 지우고 레이아웃을 다시 보낸다(클라가
        패스스루를 멈추게). 회수했으면 True."""
        if pane is None or not pane.mouse_track:
            return False
        if not self._mouse_tracking_stale(pane):
            return False
        pane.reset_mouse_modes()
        sess = self._session_of_pane(pane)
        if sess:
            self._broadcast_session(sess)
        return True

    def _sweep_stale_mouse(self) -> None:
        """마우스 이벤트가 오기 전에도 stale 트래킹을 걷어낸다(자동 리네임 루프에
        편승, 2초 주기). 트래킹이 켜진 패널만 검사한다.

        **팝업 패널도 돈다**(2026-08-01, §10-16ⓓ): `_all_panes()` 는 트리 전용이라
        `display-popup` 의 라이브 PTY 패널이 이 주기 밖에 있었다. 증상은 작았지만
        (입력 경로 `_drop_mouse_passthrough` 가 첫 마우스 움직임에서 그 자리 회수)
        그 첫 움직임까지 **휠 스크롤백이 늦게 돌아온다**. `_all_panes()` 자체는
        건드리지 않는다 — 그 의미(재시작 시 직렬화 대상)를 넓히면 팝업이 세션유지
        스냅샷에 딸려 들어간다."""
        for pane in self._all_panes():
            if pane.mouse_track:
                self._reap_stale_mouse(pane)
        for sess in self.sessions.values():
            popup = getattr(sess, "popup", None)
            pane = popup.get("pane") if popup else None
            if pane is not None and getattr(pane, "mouse_track", False):
                self._reap_stale_mouse(pane)

    def _layout_msg(self, sess: Session, cols: int = None, rows: int = None):
        win = sess.active_window
        if not win:
            return None
        if cols is None or rows is None:
            cols, rows = self._session_size(sess)
            # window_size=latest 재-미러 판정용: 지금 세션에 실제로 적용한 공유 크기를
            # 기록한다(_remirror_if_size_changed 가 이 값과 비교해 불필요한 방송을 건너뜀).
            sess._applied_size = (cols, rows)
        # 모든 패널 PTY 크기를 레이아웃에 맞춰 갱신
        panes, divs = win.compute_layout(0, 0, cols, rows)
        if win.zoomed and isinstance(win.active_pane, Pane):
            # 줌 중에는 활성 패널만 표시되지만(compute_layout 이 [active] 만 반환),
            # 숨은 패널도 정상 분할 크기로 **미리** 리사이즈해 둔다 — 안 그러면
            # (줌 중 창 리사이즈 + 숨은 패널 출력) 뒤 줌 해제 시점에야 옛 크기→새
            # 크기 reflow 가 한꺼번에 일어나 이미 출력된 줄이 깨진다(§2.6). win._layout
            # 은 모든 노드 rect 를 분할 좌표로 덮으므로(숨은 패널 select-pane-dir
            # 정확도엔 오히려 이로움) 활성 패널의 줌 표시용 full rect 만 복구한다.
            bg_panes = []
            win._layout(win.root, 0, 0, cols, rows, bg_panes, [])
            win.active_pane.rect = (0, 0, cols, rows)
            bg_bordered = len(bg_panes) >= 2 or self.single_border
            for p in bg_panes:
                if p is win.active_pane:
                    continue
                _, _, cw, ch, _, _ = self._content_rect(
                    p.rect, bg_bordered, win.border_status)
                p.resize(cw, ch)
        # 패널이 둘 이상이면 각 패널을 테두리 박스로 감싼다(활성=파랑, 비활성=회색).
        # 패널이 하나뿐이면 single_border 옵션이 켜져 있을 때만 아웃라인을 그린다
        # (off 면 단일 패널이 화면 전체를 내용으로 사용 — 사용자 요청).
        bordered = len(panes) >= 2 or self.single_border
        # 셀 픽셀 크기(pytmux-793 S2) — 뒷탭·팝업 패널까지 세션 전체에 꽂는다(새로 생긴 패널도
        # 이 자리를 지나며 받는다). 바뀐 패널만 pty 크기를 다시 알린다.
        self._apply_cell_px(sess)
        pane_msgs, titlebars = [], []
        for p in panes:
            cx, cy, cw, ch, box, titled = self._content_rect(
                p.rect, bordered, win.border_status)
            if titled:
                x, y, w, _h = p.rect
                titlebars.append({"x": x, "y": y, "w": w, "title": p.title,
                                  "active": p is win.active_pane})
            p.resize(cw, ch)
            mt = self._advertised_mouse_track(p)
            p._mouse_sent = (mt, p.mouse_sgr)
            pm = {"id": p.id, "x": cx, "y": cy, "w": cw, "h": ch,
                  "title": p.title, "box": box,
                  "active": p is win.active_pane,
                  "mouse": mt, "mouse_sgr": p.mouse_sgr}
            self._put_kbd(pm, p)   # kitty 키보드 플래그(pytmux-785) — 0 이면 칸 없음
            featurecalls_io.server_layout_pane(self, pm, p)   # Claude 프롬프트 선택 `psel`(pytmux-853)
            if featurecalls_io.claude_exact_armed(self, p):
                # 정확 채널이 서는 패널(pytmux-857) — 셸에 도우미가 심겼고 설정이 켜져 있다.
                # 아니면 칸 자체가 없다(옛 서버·기본 off 와 바이트 동일). 클라는 이 칸이 있을
                # 때만 `claude_exact` 를 보낸다 — 무장 안 된 패널에서 왕복을 안 쓴다.
                pm["exact"] = True
            if getattr(p, "content", None) is not None:
                # 콘텐츠 패널(pytmux-742): 셸 패널은 이 칸 자체가 없다(옛 서버와 바이트 동일).
                pm["content"] = {"kind": p.content.get("kind"),
                                 "args": p.content.get("args") or {}}
                if getattr(p, "_content_fb_size", None) != (p.cols, p.rows):
                    self._content_feed_fallback(p)    # 크기가 바뀌었으니 폴백 글을 다시
            pane_msgs.append(pm)
        return {
            "t": "layout",
            "cols": cols, "rows": rows,
            "panes": pane_msgs,
            "dividers": divs,
            "titlebars": titlebars,
            "bordered": bordered,
            "border_status": bool(win.border_status),
            "active": win.active_pane.id,
            "popup": self._popup_layout(sess, cols, rows),
        }

    # 패널이 원격 세션을 돌리는지 판정하는 fg 명령 이름들(소문자).
    _REMOTE_CMDS = {"ssh", "mosh", "mosh-client", "autossh", "sshpass",
                    "telnet", "et", "eternal-terminal", "kitten"}

    def _pane_overview(self, pane):
        """트리/개요용 패널 1건 정보: id·제목·fg 앱·로컬/원격. Claude 상태/사용량/토큰은
        claude 기능이 덧붙인다(`featurecalls_io.server_pane_overview` · pytmux-809 S10)."""
        # 표시용이라 캐시본을 쓴다 — `ps` 서브프로세스를 패널마다 루프에서 돌리면
        # 그동안 전 클라가 얼어붙는다(servertree._fg_command_cached).
        cmd = self._fg_command_cached(pane) or ""
        info = {"id": pane.id, "title": (pane.title or "").strip(),
                "cmd": cmd, "remote": cmd.lower() in self._REMOTE_CMDS}
        featurecalls_io.server_pane_overview(self, pane, info)
        return info

    def _switcher_panes(self, tab, panes=None):
        """탭 스위처 하위행용 **경량** 패널 요약. 패널이 2개 이상인 탭만 반환하고(스위처는
        ≥2 패널 탭에만 하위행을 그린다) 그 외엔 None — status 비대화를 최소화한다.

        용도: **원격 탭** 스위처. 원격 탭의 패널은 상류에 있어 다운스트림 로컬 tree
        (_tree_msg, 로컬 세션 전용)에 안 잡히므로, 상류가 status 창마다 이 요약을 실어
        보내면 다운스트림이 _remote_tabs 로 병합해 스위처 하위행을 그린다. 로컬 탭은
        클라가 여전히 lazy tree 로 채우므로 이 필드를 무시한다(id·앱·제목·로컬여부만 —
        격자/토큰 등 무거운 개요 필드는 뺀다)."""
        if panes is None:
            panes = tab.window.panes()
        if len(panes) < 2:
            return None
        out = []
        for p in panes:
            # status 는 스캔이 "바뀌었다"고 할 때마다 재전송된다(Claude 가 도는 패널이면
            # 사실상 매 프레임). 여기서 `ps` 를 포크하면 실측 2초/2패널에 920ms 를 루프에서
            # 태운다 — 표시용 이름이라 캐시본으로 충분하다.
            cmd = self._fg_command_cached(p) or ""
            out.append({"id": p.id, "cmd": cmd,
                        "title": (p.title or "").strip(),
                        "remote": cmd.lower() in self._REMOTE_CMDS})
        return out

    _FG_WAIT = 1.0       # 첫 이름을 기다리는 총 시한(초) — 넘으면 빈 이름으로 먼저 답한다

    async def _wait_fg(self, missing, alive):
        """`missing()` 이 빌 때까지 첫 이름 조회를 기다린다. `alive()` 가 거짓이 되면 False.

        프로세스 표 조회는 보통 0.1초 안이지만 보안 검사에 물리면 수 초도 걸린다 — 이름 하나
        때문에 접속과 트리가 멎으면 안 된다. 시한은 되풀이 전체에 한 번이고, 넘겨도 공유 조회는
        취소하지 않는다(끝나면 다음 status 가 이름을 싣는다)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._FG_WAIT
        while alive():
            tasks = self._queue_fg(missing())
            left = deadline - loop.time()
            if not tasks or left <= 0:
                return True
            await asyncio.wait(tasks, timeout=left)
        return False

    async def _warm_tree(self, client, sess):
        if late := getattr(client, "_late_tree", None):
            late.cancel()
        client._tree_request = request = object()
        # Python 클라는 첫 tree 응답에서 대기 플래그를 지운다. 새 패널이 생겼으면
        # 그 패널까지 채운 뒤 현재 트리를 한 번만 보낸다.
        def panes():
            return [p for s in self.sessions.values() for t in s.tabs
                    for p in t.window.panes() if p.content is None]

        def missing():
            return [p for p in panes() if not self._fg_cache_entry(p)[0]]

        def alive():
            return self.running and client in self.clients and client.session is sess

        async def send_late():
            while alive() and (late := self._queue_fg(missing())):
                await asyncio.wait(late)
            if alive():
                await self._send_to(client, self._tree_msg())

        if not await self._wait_fg(missing, alive):
            return False
        if client._tree_request is request and missing():
            # 시한을 넘겨 빈 이름으로 먼저 답한다 — 이름이 차면 열린 목록이 바꿔 그리게 한 번 더 보낸다.
            client._late_tree = self._spawn(send_late(), "late_tree")
        self._queue_fg(panes())
        return True

    def _missing_switcher_panes(self, sess):
        missing = []
        for tab in sess.tabs:
            panes = tab.window.panes()
            if len(panes) >= 2:
                missing.extend(p for p in panes if p.content is None and not self._fg_cache_entry(p)[0])
        return missing

    @staticmethod
    def _cancel_name_jobs(client):
        """끊긴 클라에게 이름을 마저 보내려던 작업을 거둔다 — 조회가 안 끝나면 연결 객체를 계속 쥔다.
        공유 조회(`_queue_fg`)는 shield 로 감싸 기다리므로 다른 클라의 것은 그대로 돈다."""
        for job in (getattr(client, "_late_tree", None),
                    getattr(client, "_fg_status", (None, None))[1]):
            if job is not None:
                job.cancel()

    async def _refresh_switcher_status(self, client, sess, tasks):
        try:
            while True:
                if tasks:
                    await asyncio.gather(*(asyncio.shield(t) for t in tasks))
                async with client.write_lock:
                    if not self.running or client not in self.clients or client.session is not sess:
                        return
                    # 기다리는 동안 분할·respawn이 더 있었으면 그 이름까지 담아 한 번 보낸다.
                    tasks = self._queue_fg(self._missing_switcher_panes(sess))
                    if not tasks:
                        client._fg_status_dirty = False
                        await write_msg(client.writer, self._status_msg(sess, full=False, client=client))
                        # drain 중 빈 이름을 보냈다면 조회가 이미 끝났어도 한 번 더 보낸다.
                        tasks = self._queue_fg(self._missing_switcher_panes(sess))
                        if not tasks and not client._fg_status_dirty:
                            return
        finally:
            if getattr(client, "_fg_status", (None, None))[1] is asyncio.current_task():
                del client._fg_status

    def _tree_msg(self):
        return {"t": "tree", "current": None, "sessions": [
            # 세션-레벨 active 는 이 계층에 개념이 없다(어느 클라가 어느 세션에 attach
            # 했는지는 클라마다 달라 서버 전역의 '활성 세션'이 없음) — 항상 False.
            # 윈도우-레벨 active(아래 t is s.active_tab)가 권위값이고 소비자(ChooseTreeScreen)
            # 도 그것만 읽는다. (과거 `s is None` 은 항상-False 를 우회 표현해, 미래의 트리
            # 소비자가 무심코 물려받을 오인 소지가 있었다 — 명시적 False 로 교체.)
            {"name": s.name, "active": False,
             "windows": [{"index": t.index, "name": t.name,
                          "active": (t is s.active_tab),
                          "pinned": getattr(t, "pinned", False),
                          "panes": [self._pane_overview(p)
                                    for p in t.window.panes()]}
                         for t in s.tabs]}
            for s in self.sessions.values()]}

    def _plugin_surface(self) -> dict:
        """플러그인이 기여한 **데이터 표면**을 소켓이 나를 수 있는 모양으로.

        정본 클라가 `clientutil.TOOL_*`(= `tooltable`)로 읽는 것과 **같은 표**다(pytmux-807 S08 —
        종전에는 레지스트리 메타 멤버가 기능마다 모았다). 그래서 이 함수가 두 클라의 공통
        원본이 된다 — 한쪽만 늘어나는 일이 구조적으로 안 생긴다(적합성 테스트가 그 동치를
        잰다). 와이어 모양·칸 이름(`plugin_*`)은 그대로다(사람 결정 D1).

        모양은 정본 훅의 튜플을 이름 붙인 dict 로 편 것뿐이다. 이름을 새로 짓지 않는다:
        `name`·`desc`·`cat` 은 `clientutil.COMMANDS` 의 세 칸과 같은 뜻이다.
        """
        commands = [{"name": name, "desc": desc, "cat": cat}
                    for name, desc, cat in tooltable.TOOL_COMMANDS]
        # 인자를 안 받는 명령(팔레트가 곧장 실행할지, 인자를 물을지 가른다).
        noarg = sorted(tooltable.TOOL_NOARG)
        menu_items = [{"key": key, "label": label}
                      for key, label in tooltable.TOOL_MENU_ITEMS]
        descs, cats = tooltable.TOOL_SETTINGS, tooltable.TOOL_SETTINGS_CATS
        return {
            "commands": commands,
            "noarg": noarg,
            "menu_items": menu_items,
            # 설정 줄은 코어 `clientutil.SETTINGS` 와 **같은 스키마**의 dict 다 —
            # 그대로 싣는다(키를 다시 지으면 두 스키마가 갈린다).
            "settings": list(descs),
            # 코어에 없던 카테고리(좌측 세로탭에 이어 붙일 것). 순서가 뜻이라 리스트다.
            "setting_cats": list(cats),
            # 패널 대상 명령(플러그인 몫 · pytmux-587). 정본 PromptScreen 은 `:` 첫 낱말이
            # 코어 `PANE_SCOPED_CMDS` ∪ 이것이면 대상 패널을 세우고, 프롬프트 이력 미리보기가
            # 그 패널 위에 선다 — GUI 가 같은 판정을 하려면 같은 표가 필요하다.
            "pane_scoped": sorted(tooltable.TOOL_PANE_SCOPED),
            # 선택지 인자 명령(플러그인 몫 · pytmux-634) — 정본 PromptScreen 은 `:` 에 그 이름만
            # 치면 인자 자리에 `‹ a  b ›` 를 띄우고 ←→ 로 고른다(첫 인자 스펙만 쓴다 · 정본과
            # 같다). `state` 는 지금 값이 실리는 status 칸 이름(정본 `command_option_current`
            # 가 읽는 그 속성 — 없으면 빈 글자 = 첫 선택지에서 시작).
            "command_options": self._plugin_command_options(),
        }

    def _plugin_command_options(self) -> list:
        """`tooltable.TOOL_COMMAND_OPTIONS` 를 소켓 모양으로(pytmux-634). 선택지는 `[보임, 값]` 쌍으로
        편다 — 플러그인이 낱 문자열로 적은 선택지(`ph-lines` 의 `"1"`)는 보임 = 값이다."""
        keys = tooltable.TOOL_OPTION_STATE_KEYS
        out = []
        for name, specs in sorted(tooltable.TOOL_COMMAND_OPTIONS.items()):
            if not specs:
                continue
            choices = []
            for c in specs[0].get("choices") or ():
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    choices.append([str(c[0]), str(c[1])])
                else:
                    choices.append([str(c), str(c)])
            if choices:
                out.append({"name": name, "choices": choices,
                            "state": str(keys.get(name) or "")})
        return out

    def _status_msg(self, sess: Session, full=True, client=None):
        # §1.7 Stage 3: 원격 탭을 보는 클라는 업스트림 status 기반 머지본(원격 탭
        # active 하이라이트 + Claude 헤더 등 부가필드)을 받는다 — per-client.
        if client is not None:
            rs = self._remote_status_override(sess, client)
            if rs is not None:
                # An upstream status is never a local GUI focus message.
                rs.pop(issue_focus.GUI_FIELD, None)
                rs.pop(issue_focus.GUI_COMMAND, None)
                if full and not issue_focus.GUI_CAPS.isdisjoint(getattr(client, "caps", ())):
                    rs[issue_focus.GUI_COMMAND] = True
                return rs
        win = sess.active_window
        atab = sess.tabs[sess.active_index] \
            if sess.tabs and 0 <= sess.active_index < len(sess.tabs) else None
        msg = {
            "t": "status",
            "session": sess.name,
            # boot_id: 이 서버 **인스턴스**의 부팅 식별자(F-1). 아래 wid 는 재시작 때
            # 1..N 으로 재발급되므로, 다운스트림이 sticky 키를 (boot_id, wid) 로
            # 네임스페이싱해야 상류 재시작 뒤 옛 키가 새 탭에 오매칭되지 않는다.
            # 추가 필드라 PROTO_VERSION 범프 불요 — 구버전 상류는 안 보내고, 그때
            # 다운스트림은 종전대로(=네임스페이싱 없이) 동작한다.
            "boot_id": getattr(self, "boot_id", None),
            "windows": [{"index": t.index, "name": t.name,
                         # wid: 안정 window id(위치값 index 와 별개). 다운스트림이 원격
                         # 단일-탭 분리를 상류 탭 close/reorder 로도 안 어긋나게 이걸로
                         # 키잉한다(M-1). 구버전 상류는 미전송 → 다운스트림이 index 폴백.
                         "wid": getattr(t, "wid", None),
                         "active": (i == sess.active_index),
                         "bell": t.has_bell, "activity": t.has_activity,
                         "claude_done": t.has_claude_done,
                         "pinned": getattr(t, "pinned", False)}
                        for i, t in enumerate(sess.tabs)],
            "active_pane": win.active_pane.id if win else None,
            "zoomed": bool(win.zoomed) if win else False,
            "sync": bool(win.sync) if win else False,
            "pane_title": win.active_pane.title if win and win.active_pane else "",
            "single_border": self.single_border,
            "win_mouse_motion": self.win_mouse_motion,
            # 통합 설정 화면(:settings)이 서버 옵션 현재값을 표시할 수 있게 권위값을
            # 함께 보낸다(전엔 클라가 못 읽어 '미상' 표시). 전역 옵션 + 활성 윈도우/탭의
            # per-window 옵션(auto-rename·border-status·monitor). 클라가 self.server_opts
            # 에 담아 SettingsScreen 행 현재값으로 쓴다. opts.json/per-window 권위 유지.
            "coalesce_repaints": self.coalesce_repaints,
            "nest_auto_attach": self.nest_auto_attach,
            "vt_parser": self.vt_parser,
            "window_size": self.window_size,
            # exit-empty 도 같은 이유(설정 화면 현재값)로 싣는다 — 이 칸만 빠져 있어
            # 두 클라 모두 '미상'을 보였다(2026-07-30). 추가 필드라 범프 불요.
            "exit_empty": bool(self.exit_empty),
            # Claude `exit!` 처리(pytmux-801) — 설정 화면 현재값. 추가 필드라 범프 불요.
            "exit_bang": bool(getattr(self, "exit_bang", True)),
            # 고정 프롬프트 바(pytmux-801 슬라이스 2) — 두 클라가 바를 그릴지의 근거이자 설정 화면
            # 현재값. 추가 필드라 범프 불요. (같이 실리던 이름 자동 통일 칸은 pytmux-1056 에서
            # 그 기능과 함께 빠졌다 — 옛 클라는 그 칸이 없으면 설정 줄을 «미상» 으로 그린다.)
            "prompt_history_bar": bool(getattr(self, "prompt_history_bar", True)),
            # 재시작 뒤 Claude 세션 자동 리줌(pytmux-974) — 설정 화면 현재값. 추가 필드라 범프 불요.
            "claude_restore": bool(getattr(self, "claude_restore", True)),
            # tmux history-limit 현재값(pytmux-789) — 새 패널부터 발효. 추가 필드라 범프 불요.
            "history_limit": int(self.history_limit),
            "auto_rename": bool(win.auto_rename) if win else True,
            "border_status": bool(win.border_status) if win else False,
            "monitor_activity": bool(atab.monitor_activity) if atab else False,
            "monitor_bell": bool(atab.monitor_bell) if atab else True,
            # 옛 플러그인 관리 칸 — 플러그인 단위 끄기는 pytmux-802 S03 에서 걷었다. 구판
            # 클라가 붙어도 깨지지 않게 **빈 목록으로** 한동안 싣는다(시나리오 R8 · 칸을
            # 걷는 것은 S19). 구판 클라는 이것을 「아무것도 안 꺼짐」 으로 읽는다.
            "disabled_plugins": [],
        }
        if full:
            if client is not None and not issue_focus.GUI_CAPS.isdisjoint(
                    getattr(client, "caps", ())):
                msg[issue_focus.GUI_COMMAND] = True
            # 옛 관리 화면의 전체 개요 칸 — 위 `disabled_plugins` 와 같은 까닭으로 빈 목록
            # (R8 · S19 에서 걷는다). 구판 GUI 의 관리 화면은 빈 목록을 그린다.
            msg["plugins"] = []
            # ★ 플러그인 **표면**(명령·메뉴·설정) — 광고한 클라에게만
            #   (PLUGIN_COMPAT_TEXTUAL_GUI_2026-08-01.md Tier A).
            #
            #   왜 필요한가: 이 훅들은 파이썬 **자료구조**를 돌려주므로 정본 클라는 자기
            #   프로세스에서 바로 부른다. 네이티브 GUI 는 파이썬을 못 읽어, 플러그인이
            #   기여한 명령·메뉴 줄·설정이 **통째로 안 보였다** — 그래서 ncd·p4changes 같은
            #   플러그인은 GUI 에서 입구조차 없었다. 서버는 어차피 플러그인을 로드하고
            #   있으니, 그 자료를 그대로 실어 준다.
            #
            #   full 에만 · caps 광고한 클라에만: 목록은 서버가 도는 동안 안 변하고,
            #   안 읽는 클라의 프레임을
            #   불리지 않는다(`blocks` 프레임과 같은 규칙).
            if client is not None and "plugin_surface" in getattr(client, "caps", ()):
                msg["plugin_surface"] = self._plugin_surface()
        # 기능 칸을 in-place 로 채운다(`featurecalls_io.server_status` · pytmux-809 S10 —
        # 차례 claude → prompthistory → ime 는 종전 레지스트리 순회 그대로):
        # Claude 필드(패널별 상태·history·사용량·한도·팝업·설정 값과
        # windows[].claude 탭 집계) · 프롬프트 이력 · ime_show. (토큰 수 `claude_tokens`·누계
        # `xc_totals` 는 pytmux-885, REC `capture`/`capture_path`/`capture_size` 는 pytmux-930 에서
        # 걷었다.)
        featurecalls_io.server_status(self, sess, win, msg, full, client=client)
        # 상태줄 표식(Tier B ③ · P6) — **자료로** 준다. 정본은 자기 프로세스에서
        # `client_statusbar_badges` 훅으로 그리지만, 네이티브 클라는 파이썬을 못 읽어
        # 같은 칸을 못 만든다(그래서 REC 배지가 GUI 에 아예 없었다). 위 server_status
        # 가 채워 둔 값을 플러그인이 그대로 다시 읽어 배지 목록을 만든다.
        # 빈 목록이면 키를 안 싣는다 — 플러그인 부재 시 status 가 종전과 한 바이트도
        # 다르지 않아야 한다(delete-to-disable · 추가 필드라 PROTO_VERSION 범프 불요).
        badges = featurecalls_screens.plugin_badges(self, sess, msg)
        if badges:
            msg["plugin_badges"] = badges
        # 탭 스위처 하위행용 경량 패널 요약(≥2 패널 탭만) — 원격 탭 스위처가 상류
        # status 로 하위 패널을 그릴 수 있게 한다(_switcher_panes docstring). 로컬
        # 클라는 이 필드를 무시(lazy tree 사용)하므로 다운스트림 원격 병합에만 쓰인다.
        switcher_panes = []
        for wd, t in zip(msg["windows"], sess.tabs):
            ck = self._tab_content_kind(t)
            if ck:
                # 콘텐츠 탭(pytmux-742): 셸 탭은 이 두 칸이 없다(옛 서버와 바이트 동일).
                wd["kind"] = "content"
                wd["content"] = ck
            panes = t.window.panes()
            ps = self._switcher_panes(t, panes)
            if ps is not None:
                wd["panes"] = ps
                switcher_panes.extend(panes)
        tasks = self._queue_fg(switcher_panes)
        if tasks and client is not None and any(
                p.content is None and not self._fg_cache_entry(p)[0] for p in switcher_panes):
            pending = getattr(client, "_fg_status", None)
            if pending is None or pending[0] is not sess or pending[1].done():
                client._fg_status = sess, self._spawn(
                    self._refresh_switcher_status(client, sess, tasks), "switcher_status")
            else:
                client._fg_status_dirty = True
        # §1.7: 원격 링크의 탭을 병합(⇄host:이름, 전역 index 는 로컬 뒤 연속) — 탭바에
        # 양쪽이 항상 보이고, select_window(전역 index)로 원격 탭에 진입한다.
        msg["windows"] += self._remote_tabs(len(sess.tabs), client)
        return msg

    async def _send_full(self, client: ClientConn, *, keep_dirty=False,
                         window_switch=None):
        """full 재동기 한 벌 — **시한이 있다**(pytmux-34 서버 검수 #5).

        종전엔 시한 없이 write_lock 을 쥐고 drain 했다. 소켓은 연 채 읽기를 멈춘 클라
        (Ctrl+Z · 잠든 노트북의 ssh 터널)가 있으면, 같은 세션의 **다른 클라** hello·resize·
        teardown 핸들러가 `await self._send_full(그 클라)` 에 무기한 묶였다(ping 을 안 보내는
        클라는 아무도 안 떨궈 영영). 넘기면 그 클라를 떼어 낸다 — 재접속하면 full 로 복구된다."""
        try:
            options = {}
            if keep_dirty:
                options["keep_dirty"] = True
            if window_switch is not None:
                options["window_switch"] = window_switch
            await asyncio.wait_for(self._send_full_inner(client, **options),
                                   _CLIENT_WRITE_TIMEOUT * 2)
        except asyncio.TimeoutError:
            self._drop_slow_client(
                client, f"full 재동기가 {_CLIENT_WRITE_TIMEOUT * 2:g}초를 넘었다")

    async def _send_full_inner(self, client: ClientConn, *, keep_dirty=False,
                               window_switch=None):
        sess = client.session
        if not sess:
            return
        # H-1: 다중-프레임 송신이라 write_lock 으로 flush 루프·다른 _send_full 과
        # 직렬화한다(await drain 사이로 프레임이 끼어드는 순서 역전 방지).
        async with client.write_lock:
            redraw = False
            if window_switch is not None:
                if client.session is not sess or client.remote_view:
                    return
                # 탭을 바꾸기 전에 송신 잠금을 잡아 주기 status와 진행 중인 full이
                # 새 탭을 먼저 알리지 못하게 한다. 전환 핸들러는 여기서 양보하지 않는다.
                redraw = await window_switch()
            # §1.7: 원격 탭을 보는 클라에겐 로컬 layout/screen 을 보내지 않는다(화면은
            # 업스트림 전달분이 권위) — 병합 탭바용 status 만 갱신한다. 모든 브로드캐스트
            # 경로(_broadcast_session·flush 헤더예약·resize 미러링)가 이 가드를 공유.
            if getattr(client, "remote_view", None):
                await write_msg(client.writer,
                                self._status_msg(sess, client=client))
                return
            lay = self._layout_msg(sess)  # 세션 공유 크기(최소)로 계산
            if not lay:
                return
            switch_status = None
            switch_id = None
            if redraw:
                # 레이아웃 크기를 적용한 뒤 넛지한다. 다른 클라가 drain 중 탭을 바꿔도
                # 이 full의 layout, screen, status는 이번 전환의 탭을 가리킨다.
                tab = sess.active_tab
                self._switch_redraw_id = getattr(self, "_switch_redraw_id", 0) + 1
                switch_id = self._switch_redraw_id
                nudged = self._nudge_window_for_switch(tab.window, switch_id, client)
                switch_status = self._status_msg(sess, client=client)
                # pytmux-939: `idle` = 다시 그릴 것이 없어 **안 흔든** 패널. 칸이 있다는 것 자체가
                # «이 서버는 건너뛴 것을 밝힌다» 이므로 넛지가 0 개여도 클라는 기다리지 않는다
                # (칸이 없는 옛 서버의 `nudged: []` 는 종전대로 폴백이다).
                shaken = set(nudged)
                switch_status["switch_redraw"] = {
                    "id": switch_id, "wid": tab.wid, "nudged": nudged,
                    "idle": [p.id for p in tab.window.panes() if p.id not in shaken],
                }
            # B2: full 재동기 — 이 클라의 델타 기준(_sent_rows)을 비우고 아래에서 보낸
            # full screen 으로 다시 채운다(이후 flush 가 이 기준 대비 델타를 보냄). 죽은
            # 패널의 stale 스냅샷도 함께 정리된다.
            # A3: 활성 패널을 가장 먼저 render·전송해 사용자가 보는 화면의 first-paint
            # 를 앞당긴다(분할이 많아도 포커스 패널이 비활성 패널 직렬화 뒤로 안 밀림).
            # 총량 동일, 순서만 활성 우선.
            # **기준 갱신은 송신 성공 뒤에**(검수 '화면델타 베이스라인 레이스').
            # 종전엔 write 전에 `_sent_rows[p.id]=rows` 를 찍었다 — 중간에 write 가
            # 깨지면(파이프 끊김·타임아웃) 클라는 그 프레임을 못 받았는데 서버는
            # 받은 것으로 기억한다. 이 경로는 대부분 `create_task(_send_full)` 라
            # 예외가 로그로만 끝나고 **클라는 살아남으므로**, 다음 flush 가 그
            # 허구의 기준 대비 델타를 보내 그 패널이 **조용히 어긋난 채로 굳는다**
            # (되돌린 줄이 영영 안 나간다). 실패 시엔 기준을 비워 다음 프레임이
            # full screen 으로 나가게 한다 — 기준 없음(prev=None)이 곧 full 경로다.
            # dirty 도 같은 이유로 성공 뒤에만 내린다(안 그러면 재렌더조차 안 된다).
            # 접힘 응답은 한 클라만 받으므로 다른 클라가 받을 출력은 flush 에 남겨 둔다.
            client._switch_full_id = switch_id
            panes = ()
            try:
                await write_msg(client.writer, lay)
                client._sent_rows.clear()
                # 새 배치 = 클라가 사라진 패널의 그림 배치를 버린다 → 다음 틱에 다시 보낸다
                # (pytmux-793 S2 · 광고 안 한 클라는 빈 dict 라 무동작).
                if getattr(client, "_img_place", None):
                    client._img_place.clear()
                win = tab.window if redraw else sess.active_window
                ap = win.active_pane
                panes = sorted(win.panes(), key=lambda p: p is not ap)
                for p in panes:
                    fed = p._fed_bytes
                    rows, cursor = p.render(p is ap)
                    screen = self._screen_frame(client, p.id, rows, cursor,
                                                p._last_wrap, p._last_top, p.scroll,
                                                alt=p.alt_active, pane=p, full=True,
                                                with_cursor=p is ap)
                    await write_msg(client.writer, screen)
                    if not keep_dirty and p._fed_bytes == fed:
                        p.dirty = False
                    if "view" not in screen:
                        client._sent_rows[p.id] = rows
                # 팝업 패널 화면도 함께(트리에 없으므로 별도로 보냄). 팝업은 항상
                # 포커스라 커서를 그린다(render(True)).
                if sess.popup and sess.popup.get("pane") is not None:
                    pp = sess.popup["pane"]
                    rows, cursor = pp.render(True)
                    screen = self._screen_frame(client, pp.id, rows, cursor,
                                                pp._last_wrap, pp._last_top, pp.scroll,
                                                pane=pp, full=True, with_cursor=True)
                    await write_msg(client.writer, screen)
                    if not keep_dirty:
                        pp.dirty = False
                    if "view" not in screen:
                        client._sent_rows[pp.id] = rows
                await write_msg(client.writer, switch_status if redraw else
                                self._status_msg(sess, client=client))
                # 초기 동기화: 광고한 클라에게 **현재** 블록 목록을 보낸다. 이게 없으면
                # 나중에 붙은 클라는 블록이 다시 바뀔 때까지 아무것도 못 본다(화면은
                # full 로 받는데 블록만 안 오는 비대칭).
                if "blocks" in getattr(client, "caps", ()):
                    for p in panes:
                        payload = featurecalls_io.pane_blocks(p)
                        # 빈 목록도 보낸다 — 제자리 재접속한 클라가 쥔 옛 목록을 비운다(pytmux-1015).
                        if payload is not None:
                            await write_msg(client.writer,
                                            {"t": "blocks", "pane": p.id,
                                             "blocks": payload})
                # cwd 도 같은 이유로 초기 1회. 이게 없으면 방금 붙은 클라는 사용자가
                # `cd` 를 한 번 칠 때까지 그 패널의 상대경로를 못 푼다(절대경로만 눌린다).
                # 값이 없는 패널은 건너뛴다 — 모른다는 것이 기본값이라 알릴 것이 없다.
                if "cwd" in getattr(client, "caps", ()):
                    for p in panes:
                        cwd = featurecalls_life.pane_cwd(p)
                        if cwd:
                            p._cwd_sent = cwd
                            await write_msg(client.writer,
                                            {"t": "cwd", "pane": p.id,
                                             "cwd": cwd})
                # Claude 트랜스크립트 꼬리도 같은 이유로 초기 1회 보낸다. force=True 인
                # 이유: 변경 판정을 그대로 타면 "안 바뀌었다"로 아무것도 안 가고, 방금
                # 붙은 클라는 다음 응답이 올 때까지 빈 구역을 본다.
                if "claude" in getattr(client, "caps", ()):
                    for p in panes:
                        tail = featurecalls_io.pane_claude_tail(self, p, force=True)
                        if tail:
                            await write_msg(client.writer,
                                            {"t": "claude", "pane": p.id,
                                             "tail": tail})
            except BaseException:
                client._sent_rows.clear()
                raise
            finally:
                client._switch_full_id = None
                if redraw:
                    # Output may have caught up during a drain. Send it again
                    # with evidence after the client has seen switch_redraw.
                    for p in panes:
                        if _switch_evidence(client, p) == switch_id:
                            client._sent_rows.pop(p.id, None)
                            p.dirty = True

    async def _remirror_if_size_changed(self, sess):
        """window_size=latest 전용 재-미러링: 사용자 조작(입력·스크롤)으로 '마지막
        조작 클라'가 바뀌면 세션 공유 크기가 달라질 수 있다. 새 _session_size 가 직전
        적용값(_applied_size)과 다를 때만 같은 세션 전 클라에 _send_full 을 다시 보내
        새 크기로 레이아웃한다(같으면 no-op — 매 키 입력마다 방송하지 않음). smallest/
        largest 는 입력으로 크기가 안 변하므로 사실상 항상 no-op(안전)."""
        if not sess:
            return
        new = self._session_size(sess)
        if getattr(sess, "_applied_size", None) == new:
            return
        sess._applied_size = new
        for c in [x for x in self.clients if x.session is sess]:
            try:
                await self._send_full(c)
            except Exception:
                self._log_error("send_full(remirror)")

    async def _advertise_server_caps(self, c: ClientConn) -> bool:
        """hello 직후 첫 프레임 — 서버가 아는 action·능력(pytmux-865 · `server_caps_msg`).
        시험은 이 메서드를 무동작으로 바꿔 «광고를 안 하는 옛 서버» 를 흉내 낸다."""
        return await self._send_to(c, server_caps_msg())

    async def _send_to(self, c: ClientConn, obj) -> bool:
        """단일 클라에 메시지 1건을 c.write_lock 하에 송신한다(H-1 확장). flush 루프의
        drain 과 같은 writer 에서 동시 drain 이 겹치면 CPython StreamWriter 가
        AssertionError(-O 에선 영구 hang)를 내므로, **모든** per-client write 가 이 lock 을
        공유해 직렬화한다. _send_full 처럼 이미 lock 을 잡은 경로에선 쓰지 않는다(비재진입)."""
        async with c.write_lock:
            return await write_msg(c.writer, obj)

    async def _send_frames_to(self, c: ClientConn, frames) -> bool:
        """_send_to 의 pre-framed 배치 버전(원격 전달 프레임용). 동일하게 write_lock 직렬화."""
        async with c.write_lock:
            return await write_frames(c.writer, frames)

    _DELTA_MAX_RATIO = 0.7   # 바뀐 행이 이 비율 초과면 full screen 으로 폴백

    def _screen_frame(self, client, pane_id, rows, cursor, wrap=None, top=None,
                      scroll=0, alt=None, *, pane=None, full=False, with_cursor=False,
                      share=None):
        """이 클라에 보낼 screen 프레임 bytes(B2). 직전 전송(_sent_rows) 대비 바뀐 행이
        적으면 screen-delta(바뀐 [y, segs] 목록), 아니면(행 수 변동·최초·임계 초과)
        full screen. full 재동기는 dict 를 받고, 송신 뒤에 델타 기준을 갱신한다.

        wrap(soft-wrap 연속원 행 인덱스)은 행 단위 델타 대상이 아니라 **매 프레임 전체
        리스트를 그대로** 싣는다(보통 빈 리스트~수개 정수라 작고, 델타 머지 복잡도를
        피한다). 클라는 메시지마다 자기 wrap 셋을 통째로 교체한다.

        top(뷰포트 첫 행의 **절대 인덱스**)도 매 프레임 그대로 싣는다 — 클라가 마우스
        선택을 절대 좌표로 들고 있어야 스크롤을 넘겨도 같은 텍스트를 가리킨다. 구 클라는
        모르는 필드를 무시하고, 구 서버에 붙은 신 클라는 top 이 없어 종전(화면 내) 선택
        으로 자동 폴백한다.

        scroll(라이브에서 위로 올라간 행수)은 **0 이 아닐 때만** `scr` 로 싣는다 —
        Rust GUI 의 **표시용** 스크롤바(pytmux-25)가 썸 위치를 계산하는 데 쓴다. 라이브
        (=거의 모든 프레임)에서는 필드가 아예 안 붙어 대역폭·와이어 골든이 불변이다."""
        switch_fields = {}
        switch_id = _switch_evidence(client, pane)
        if switch_id is not None:
            switch_fields["switch"] = switch_id
            pane._switch_arm = pane._switch_wait = None
        folded = (getattr(client, "fold", {}).get(pane_id)
                  if pane is not None and not pane.alt_active else None)
        if folded:
            screen = pane.screen
            history = screen.history.top
            live = len(history)
            total = live + screen.lines
            blocks = featurecalls_io.pane_blocks(pane) or []
            folded = foldview.invalidate(folded, blocks, total)
            if folded:
                client.fold[pane_id] = folded
            else:
                client.fold.pop(pane_id, None)
                client.fold_scroll.pop(pane_id, None)
            if folded:
                dmap = foldview.fold_map(total, folded)
                first_index, mapping = foldview.viewport(
                    dmap, screen.lines, client.fold_scroll.get(pane_id, 0))
                local_scroll = max(0, len(dmap) - screen.lines) - first_index
                if pane_id in client.fold_scroll:
                    client.fold_scroll[pane_id] = local_scroll
                starts = {first for first, _ in folded}
                commands = {b["start"]: b.get("cmd") for b in blocks
                            if isinstance(b, dict) and type(b.get("start")) is int}
                display, wrap = [], []
                rendered_wrap = set(wrap or ())
                for y, (first, last) in enumerate(mapping):
                    if first in starts:
                        cmd = commands.get(first)
                        summary = foldview.summary_text(cmd if isinstance(cmd, str) else "",
                                                        last - first, screen.columns)
                        display.append([[summary, {"f": "#808080"}]])
                        continue
                    # 공유 뷰에 없는 행은 원본 버퍼에서 읽는다.
                    row_index = first - top
                    if 0 <= row_index < len(rows):
                        display.append(rows[row_index])
                        wrapped = row_index in rendered_wrap
                    else:
                        line = history[first] if first < live else screen.buffer[first - live]
                        segs = pane._serialize_row(line, screen.columns)
                        if first == pane._match_abs:
                            segs = [[t, {**st, "rv": 1}] for t, st in segs]
                        if pane.search_rx() is not None:
                            segs = highlight_segs(segs, pane.search_rx())
                        display.append(segs)
                        wrapped = (getattr(line, "wrapped", False)
                                   and line[screen.columns - 1].data != " ")
                    if wrapped and y + 1 < len(mapping):
                        next_first, next_last = mapping[y + 1]
                        if next_first == next_last == first + 1 and next_first not in starts:
                            wrap.append(y)

                projected = None
                if scroll and with_cursor and not screen.cursor.hidden:
                    cursor = [screen.cursor.x, screen.cursor.y]
                if (not local_scroll and cursor is not None
                        and mapping[-1][0] == total - 1 and total - 1 not in starts):
                    raw_y = live + cursor[1]
                    y = foldview.display_index(mapping, raw_y)
                    if y is not None and mapping[y] == (raw_y, raw_y) and raw_y not in starts:
                        projected = [cursor[0], y]
                # 접힌 행은 델타 기준에 안 넣는다. 접힘이 풀리면 일반 화면도 full 로 다시 시작한다.
                client._sent_rows.pop(pane_id, None)
                msg = {"t": "screen", "pane": pane_id, "rows": display, "cursor": projected,
                       "wrap": wrap, "top": mapping[0][0], "alt": False,
                       "view": {"map": mapping, "folded": sorted(starts)},
                       **_scr_field(local_scroll), **switch_fields}
                return msg if full else self._perf.frame(msg)

        fields = {**_scr_field(scroll), **switch_fields}
        if full:
            if alt is not None:
                fields["alt"] = bool(alt)
            return {"t": "screen", "pane": pane_id, "rows": rows, "cursor": cursor,
                    "wrap": wrap or [], "top": top or 0, **fields}
        prev = client._sent_rows.get(pane_id)
        client._sent_rows[pane_id] = rows
        # pytmux-695: 대체 화면 여부(`alt`)는 full 에는 늘 싣고, 델타에는 **바뀐 때만** 싣는다
        # — 두 클라 모두 칸이 없는 델타는 직전 값을 유지한다(프레임마다 싣는 대역폭을 아낀다).
        if alt is not None:
            alt = bool(alt)
        sent_alt = client.__dict__.setdefault("_sent_alt", {})
        alt_changed = alt is not None and sent_alt.get(pane_id) is not alt
        if alt is not None:
            sent_alt[pane_id] = alt
        # ★ **클라 사이 인코딩 공유**(pytmux-901 · 시나리오 후보 H). 한 틱의 한 패널 render 는
        #   클라마다 같은 `rows`·`cursor`·`wrap`·`top`·`scroll` 을 넘긴다. 그러면 이 프레임의
        #   바이트를 가르는 **클라별 재료**는 셋뿐이다: ⓐ 직전에 보낸 행(`prev` — 델타의 기준 ·
        #   없으면 full) ⓑ `alt` 를 이번에 싣나(`alt_changed`) ⓒ 탭 전환 증거(`switch` — 있으면
        #   공유 안 함). 접힌 클라는 위 갈래에서 이미 제 것을 만들고 돌아갔다. 그래서 ⓐ 를 **객체
        #   동일성**으로(같은 render 결과를 받은 클라끼리는 `prev` 가 같은 리스트다), ⓑ 를 값으로
        #   열쇠에 넣으면 같은 열쇠 = 같은 바이트다. 기준 객체는 항목에 함께 쥐어(`is` 대조) 그 사이
        #   해제돼 같은 id 를 다른 객체가 받아도 섞이지 않는다.
        #   `share` 는 호출부(flush 틱)가 패널 render 하나마다 새로 만든다 — 틱을 넘지 않는다.
        skey = None
        if share is not None and not switch_fields:
            skey = (id(prev) if prev is not None else None, alt_changed)
            hit = share.get(skey)
            if hit is not None and hit[0] is prev:
                return hit[1]
        out = None
        if prev is not None and len(prev) == len(rows):
            changed = [[y, rows[y]] for y in range(len(rows))
                       if rows[y] != prev[y]]
            if len(changed) <= len(rows) * self._DELTA_MAX_RATIO:
                if alt_changed:
                    fields["alt"] = alt
                out = self._perf.frame({"t": "screen-delta", "pane": pane_id,
                                        "rows": changed, "cursor": cursor,
                                        "wrap": wrap or [], "top": top or 0, **fields})
        if out is None:
            if alt is not None:
                fields["alt"] = alt
            out = self._perf.frame({"t": "screen", "pane": pane_id, "rows": rows,
                                    "cursor": cursor, "wrap": wrap or [], "top": top or 0,
                                    **fields})
        if skey is not None:
            share[skey] = (prev, out)
        return out

    def _append_blocks_frames(self, frames_by_client, clients, pane):
        """블록이 바뀌었으면 **광고한 클라에게만** 보낸다(§10-11 P4).

        `caps` 에 `blocks` 가 없는 클라(= 파이썬 Textual 클라)는 이 프레임을 아예 받지
        않는다 — 새 기능이 기존 클라의 대역폭·파싱 비용을 건드리지 않게 하는 계약이다.
        플러그인이 없으면 훅이 None 을 돌려줘 여기도 무동작이다(delete-to-disable)."""
        # 바뀌었는지는 **클라 유무와 무관하게** 먼저 물어 표식을 내린다 — 안 그러면
        # 광고한 클라가 없는 동안 표식이 쌓였다가 나중에 한꺼번에 나간다.
        if not featurecalls_io.pane_blocks_changed(pane):
            return
        wanted = [c for c in clients
                  if "blocks" in getattr(c, "caps", ()) and not c.remote_view]
        if not wanted:
            return
        payload = featurecalls_io.pane_blocks(pane)
        if payload is None:
            return
        frame = frame_msg({"t": "blocks", "pane": pane.id, "blocks": payload})
        for c in wanted:
            frames_by_client[c].append(frame)

    def _append_cwd_frames(self, frames_by_client, clients, pane):
        """패널 cwd 가 바뀌었으면 **광고한 클라에게만** 보낸다(§10-21ⓧ2 / pytmux-24).

        클라는 이 값을 패널 글 안의 **상대경로를 푸는 기준**으로 쓴다. 못 풀면 존을
        안 만들므로, 이게 안 가면 그 패널에서는 절대경로만 눌린다.

        `_append_blocks_frames` 와 세 가지가 다르다:

        - **dirty 훅을 안 쓴다.** `pane_blocks_changed` 는 물어보면 표식을 내리는데,
          블록과 cwd 가 각자 물으면 먼저 부른 쪽이 표식을 지워 **다른 쪽이 영영 안
          나간다**. cwd 는 값이 문자열 하나라 마지막으로 보낸 것과 비교하는 게 제일
          싸고, 그 비교는 멱등이라 순서에 안 걸린다.
        - **패널이 dirty 하지 않아도 부른다** — `cd` 만 하고 화면이 조용할 수 있다.
        - **보낼 값이 없어져도 보낸다**(cwd=None). 셸 통합이 꺼지거나 패널이 다른 셸로
          바뀌면 클라가 옛 기준으로 계속 풀면 안 된다 — 조용히 틀린 경로를 복사하는 것은
          못 푸는 것보다 나쁘다.
        """
        wanted = [c for c in clients
                  if "cwd" in getattr(c, "caps", ()) and not c.remote_view]
        if not wanted:
            return              # 표식을 안 내린다 — 새로 붙는 클라는 _send_full 로 받는다
        cwd = featurecalls_life.pane_cwd(pane)
        if cwd == getattr(pane, "_cwd_sent", None):
            return              # 처음부터 모르는 패널에 빈 프레임을 흘리지 않는다
        pane._cwd_sent = cwd
        frame = frame_msg({"t": "cwd", "pane": pane.id, "cwd": cwd})
        for c in wanted:
            frames_by_client[c].append(frame)

    def _append_clipboard_frames(self, frames_by_client, clients, pane):
        """패널 안 앱이 OSC 52 로 넣어 달라 한 글을 **광고한 클라에게만** 넘긴다.

        `_append_cwd_frames` 와 두 가지가 다르다:

        - **패널이 dirty 하지 않아도 부른다.** 복사는 화면을 안 바꿀 수 있다(앱이 선택만
          바꾸고 다시 그리지 않는 경우). 화면 변경에 묶으면 그 복사가 영영 안 간다.
        - **마지막 값과 비교하지 않는다.** 같은 글을 두 번 복사하는 것은 정상이고,
          「같으니 안 보낸다」로 굴면 두 번째 Ctrl-C 가 조용히 안 먹는다. 대신 값을
          `take_clipboard()` 로 **걷어** 한 번만 나가게 한다.

        ⛔ 원격 보기(`remote_view`) 중인 클라에도 보낸다 — 그 클라가 보고 있는 것은
        상류 패널이고, 그 패널에서 한 복사가 **자기 기계의** 클립보드에 앉는 것이 맞다.
        (`cwd` 가 원격 보기를 빼는 이유는 «로컬 경로를 푸는 기준»이라 뜻이 어긋나서다 —
        클립보드는 그런 뜻 어긋남이 없다.)

        base64 는 **여기서 안 푼다.** 서버는 OS 클립보드가 없고, 푸는 자리는 클라다.
        """
        data = pane.take_clipboard()
        if not data:
            return
        wanted = [c for c in clients if "clipboard" in getattr(c, "caps", ())]
        if not wanted:
            return              # 걷은 값은 버린다 — 아무도 못 쓰는 것을 쌓아 두지 않는다
        frame = frame_msg({"t": "clipboard", "pane": pane.id, "data": data})
        for c in wanted:
            frames_by_client[c].append(frame)

    # ── kitty 그래픽 와이어(pytmux-793 S2) ────────────────────────────────────
    # 세 메시지(설계 SSOT = 트래커 pytmux-793 댓글 §3-3). **`caps` 에 `img` 를 광고한 클라에만**
    # 간다 — 정본 Textual 클라는 픽셀을 못 그리므로 광고하지 않고(허용 갈림 ⓑ), 그래서 그
    # 클라의 프레임은 한 바이트도 안 는다(`blocks` 와 같은 계약).
    #   img-put   {pane, hash, fmt, w, h, size}  그 클라에 처음 보이는 그림의 **메타만**
    #   img-place {pane, alt, placements:[{hash,row,col,cols,rows,z,x,y,src}]}  그 패널의
    #             배치 목록 **전체**(델타 아님 · 바뀐 때만 · 빈 목록 = 다 지워졌다)
    #             유니코드 플레이스홀더에서 푼 줄 띠는 `box:[C,R,줄,열]`(가상 배치 상자와 그 띠의
    #             상자 안 자리)을 더 싣는다 — 정본 TUI 의 호스트 통과용(pytmux-892) · GUI 는 무시한다
    #   img-data  {hash, off, total, data}  클라가 `{"t":"img-get","hash":…}` 로 청한 바이트
    #             (64KiB 조각 · base64). 해시 캐시라 재접속·여러 패널·반복 그림은 한 번이다.
    # 원격 보기 중인 클라에는 **여기서** 안 보낸다 — 그 클라는 상류의 패널을 보고 있고, 상류의
    #   `img-*` 는 `serverremote._remote_reader` 가 중계한다(S3 · id 재작성 없음 — 원격 보기의 화면
    #   상태는 통째로 상류 것이다). 그 클라의 `img-get` 도 상류로 릴레이한다(`_req_token` 으로 회신
    #   경로를 그 클라 하나로 좁힌다).
    # 접힌 패널(블록 접기 · S3): 배치 줄을 그 클라의 **표시 행 좌표**로 옮겨 보낸다
    #   (`_fold_img_wire`) — 그 클라의 `screen.top` 과 같은 계열이라 클라는 평소처럼 `row - top`.
    #   접힌 구간에 한 줄이라도 걸친 배치는 숨긴다(설계 §3-8).
    IMG_CHUNK = 64 * 1024

    def _gfx_display_ok(self) -> bool:
        """그림을 그릴 클라가 지금 붙어 있나 — kitty 질의 정직(`kittygfx` §질의 정직)."""
        return any("img" in getattr(c, "caps", ()) and not getattr(c, "remote_view", False)
                   for c in self.clients)

    def _gfx_anim_wake(self, pane):
        """kitty 애니메이션 자동 재생 시계를 깨운다(``Pane.gfx_anim_wake`` · `kittygfx` ★ 자동 재생).
        시계는 서버에 하나 · 처음 부를 때 만든다. 루프가 아직 없으면(기동 전·시험 스텁) 아무것도
        안 한다 — 그 패널은 다음 APC 에 다시 깨운다."""
        timer = getattr(self, "_gfx_anim", None)
        if timer is None:
            loop = getattr(self, "loop", None)
            if loop is None:
                return
            from .kittygfx import AnimTimer
            # 시계 = 루프의 시각(``call_later`` 와 같은 자 · asyncio 기본은 엔진의 ``time.monotonic`` 과 같다).
            timer = self._gfx_anim = AnimTimer(loop.call_later, self._gfx_anim_scope, clock=loop.time)
        timer.wake(pane)

    def _gfx_anim_scope(self):
        """시계가 깰 때마다 묻는다 → (살아 있는 패널 id 집합, 보이는 패널 id 집합).

        살아 있다 = 어느 세션의 트리(전 탭)나 라이브 팝업에 있다 — 아니면 시계가 그 패널을 놓는다.
        보인다 = 그림을 그릴 클라(``img`` 광고 · 원격 보기 아님)가 붙은 세션의 **활성 창** 패널과
        팝업 — flush 가 `_append_img_frames` 를 부르는 바로 그 집합이다. 서버가 멈췄으면 둘 다 비어
        시계가 전부 놓고 다시 안 건다(종료 경로를 따로 건드리지 않는다)."""
        alive, visible = set(), set()
        if not getattr(self, "running", False):
            return alive, visible
        for sess in list(self.sessions.values()):
            alive.update(id(p) for p in self._clipboard_panes(sess))
            if not any(c.session is sess and "img" in getattr(c, "caps", ())
                       and not getattr(c, "remote_view", False) for c in self.clients):
                continue
            win = sess.active_window
            if win:
                visible.update(id(p) for p in win.panes())
            pu = sess.popup
            if pu and pu.get("pane") is not None:
                visible.add(id(pu["pane"]))
        return alive, visible

    def _append_img_frames(self, frames_by_client, clients, pane):
        """그 패널의 배치 목록이 그 클라에 마지막으로 보낸 것과 다르면 보낸다(필요한
        `img-put` 을 앞에 붙여). 패널이 dirty 하지 않아도 부른다 — 배치는 화면 글과 따로
        바뀐다(``a=d`` 만 하고 글을 안 쓰는 앱)."""
        wanted = [c for c in clients
                  if "img" in getattr(c, "caps", ()) and not c.remote_view]
        if not wanted:
            return
        placements = None
        for c in wanted:
            folded = (getattr(c, "fold", {}) or {}).get(pane.id)
            if folded and not pane.alt_active:
                cur = self._fold_img_wire(c, pane, folded)
            else:
                if placements is None:
                    placements = pane.gfx_wire()
                cur = placements
            sent = c._img_place.get(pane.id)
            if sent == cur or (sent is None and not cur):
                continue
            c._img_place[pane.id] = cur
            eng = pane.gfx
            for pl in cur:
                h = pl["hash"]
                if h in c._img_announced or eng is None:
                    continue
                img = eng.image_by_hash(h)
                if img is None:
                    continue
                c._img_announced.add(h)
                frames_by_client[c].append(frame_msg(
                    {"t": "img-put", "pane": pane.id, "hash": h, "fmt": img.fmt,
                     "w": img.width, "h": img.height, "size": img.nbytes}))
            frames_by_client[c].append(frame_msg(
                {"t": "img-place", "pane": pane.id, "alt": bool(pane.alt_active),
                 "placements": cur}))

    @staticmethod
    def _fold_img_wire(client, pane, folded) -> list:
        """접힌 패널의 배치 목록 — 그 클라의 표시 행 좌표로 옮긴 것(S3).

        `_screen_frame` 의 접힘 갈래가 보내는 `top` 은 `mapping[0][0]`(뷰포트 첫 표시 행의 원본
        행)이고 클라는 배치를 `row - top` 줄에 그린다. 그래서 원본 행 `r` 을
        `top + (display_index(r) - first_index)` 로 옮겨 보내면 클라 산수는 그대로다.
        배치가 덮는 원본 행 `[row, row+rows)` 중 하나라도 접힌 구간에 있으면 **숨긴다** — 접힌
        구간은 요약 한 줄로 바뀌어 그림의 줄들이 이어지지 않는다(설계 §3-8 «접힌 줄의 배치는 숨김»)."""
        eng = pane.gfx
        if eng is None:
            return []
        scr = pane.screen
        live = len(scr.history.top)
        total = live + scr.lines
        dmap = foldview.fold_map(total, folded)
        first_index, mapping = foldview.viewport(dmap, scr.lines,
                                                 client.fold_scroll.get(pane.id, 0))
        if not mapping:
            return []
        top = mapping[0][0]
        starts = {first for first, _ in folded}
        hidden = [(a, b) for a, b in dmap if a in starts]     # 정렬돼 있다(dmap 차례)
        lo, hi = first_index - scr.lines, first_index + 2 * scr.lines
        out = []
        # 원본 행 전체에서 고른다(접힌 뷰는 스크롤백 아무 데나 보여 줄 수 있다). 유니코드
        # 플레이스홀더(pytmux-793 후속)는 셀을 읽어야 하므로 보이는 원본 행 ± 한 화면만 훑는다.
        placed = eng.wire_placements(False, scr.scrolled, live, 0, total)
        ph = getattr(pane, "gfx_placeholder_wire", None)
        if ph is not None:
            placed = placed + ph(mapping[0][0] - scr.lines, mapping[-1][1] + 1 + scr.lines)
        for pl in placed:
            row, end = pl["row"], pl["row"] + pl["rows"] - 1
            i = bisect.bisect_left(hidden, row, key=lambda r: r[1])
            if i < len(hidden) and hidden[i][0] <= end:
                continue                                      # 접힌 구간에 걸쳤다
            base = max(row, 0)
            if base >= total:
                continue
            idx = foldview.display_index(dmap, base)
            if idx is None:
                continue
            idx -= base - row                                  # 위로 잘려 나간 줄(음수 행)
            if idx + pl["rows"] <= lo or idx >= hi:
                continue
            out.append(dict(pl, row=top + idx - first_index))
        return out

    def _img_lookup(self, client, h):
        """``img-get`` 이 청한 해시의 그림 — **그 클라의 세션** 패널에서만 찾는다."""
        sess = client.session
        if sess is None or not isinstance(h, str):
            return None
        for p in self._clipboard_panes(sess):
            eng = getattr(p, "gfx", None)
            if eng is not None:
                img = eng.image_by_hash(h)
                if img is not None:
                    return img
        return None

    async def _handle_img_get(self, client, msg):
        """`{"t":"img-get","hash":…}` → `img-data` 조각들. 광고 안 한 클라·모르는 해시는
        조용히 무시한다(그림이 그 사이 지워졌을 수 있다 — 클라는 다음 `img-place` 를 따른다).
        조각마다 write_lock 을 잡고 drain 한다 — 큰 그림 한 장이 다른 클라 델타를 한 방에
        막지 않게(단일 스레드 루프)."""
        if "img" not in getattr(client, "caps", ()):
            return
        img = self._img_lookup(client, msg.get("hash"))
        if img is None:
            return
        # 하류 서버가 원격 보기 클라 대신 청한 것이면(S3) 그 클라의 표식을 되돌려 준다 — 하류의
        # `_remote_reader` 가 그 클라 하나에만 넘긴다(`request_buffers`·`copy_range` 회신과 같은 규칙). 정수만
        # 받는다(하류는 `id(client)` 를 싣는다) — 다른 값은 싣지 않는다.
        tok = msg.get("_req_token")
        echo = {"_req_token": tok} if type(tok) is int else {}
        data, total, n = img.data, img.nbytes, self.IMG_CHUNK
        for off in range(0, max(total, 1), n):
            ok = await self._send_to(client, {
                "t": "img-data", "hash": img.hash, "off": off, "total": total,
                "data": base64.b64encode(data[off:off + n]).decode("ascii"), **echo})
            if ok is False:
                return

    def _session_cell_px(self, sess):
        """세션의 셀 픽셀 크기 — 그 값을 알린 클라 중 **가장 최근에 조작한** 것(설계 §3-4 의
        «기준 클라»). 원격 보기 중인 클라는 이 세션의 패널을 안 보므로 뺀다. 아무도 안 알렸으면
        None(셀 픽셀을 아는 클라가 없다 — 배치 산수는 10×20 · 픽셀 칸 0)."""
        best = None
        for c in self.clients:
            if c.session is not sess or getattr(c, "remote_view", None):
                continue
            px = getattr(c, "cell_px", None)
            if px is None:
                continue
            if best is None or c.last_active > best.last_active:
                best = c
        return best.cell_px if best is not None else None

    def _apply_cell_px(self, sess) -> None:
        """세션의 기준 셀 크기를 그 세션의 모든 패널(뒷탭·라이브 팝업 포함)에 꽂는다."""
        if sess is None:
            return
        px = self._session_cell_px(sess)
        for p in self._clipboard_panes(sess):
            setter = getattr(p, "set_cell_px", None)
            if setter is not None:
                setter(px)

    @staticmethod
    def _clipboard_panes(sess):
        """OSC 52 를 걷을 패널 전부 — **활성 창이 아니라 세션 전체**다(검수 2026-09-05 S-3).

        뒷탭도 돈다: 클립보드는 시점이 뜻이라, 걷기를 활성 창에 묶으면 뒷탭의 복사가
        탭 전환 순간에 되살아나 **그때의 클립보드를 덮는다**. 트리 밖에 떠 있는 라이브
        PTY 팝업(`display-popup`)도 앱이 도는 진짜 패널이라 함께 돈다."""
        for tab in list(getattr(sess, "tabs", ())):
            win = getattr(tab, "window", None)
            if win is None:
                continue
            for p in win.panes():
                yield p
        pu = getattr(sess, "popup", None)
        if pu and pu.get("pane") is not None:
            yield pu["pane"]

    def _append_claude_frames(self, frames_by_client, clients, pane):
        """Claude 트랜스크립트가 자랐으면 **광고한 클라에게만** 원문 꼬리를 보낸다.

        `_append_blocks_frames` 와 두 가지가 다르다:

        - **패널이 dirty 하지 않아도 부른다.** 트랜스크립트는 우리가 쓰는 파일이 아니라
          Claude 가 밖에서 덧붙이는 파일이라, 화면이 조용한 동안에도 자란다(응답이
          끝난 직후가 그렇다). 화면 변경에 묶으면 마지막 항목이 영영 안 간다.
        - 변경 판정이 플러그인 안에 있다(파일 크기·mtime). 그래서 여기엔 dirty 훅이
          없고, 대신 플러그인이 프레임 카운터로 stat 빈도를 줄인다.

        광고 안 한 클라(= 파이썬 Textual 클라)는 한 바이트도 안 받는다 — 그 클라는 자기
        기계의 트랜스크립트를 직접 읽는 화면을 이미 갖고 있다.
        """
        wanted = [c for c in clients
                  if "claude" in getattr(c, "caps", ()) and not c.remote_view]
        if not wanted:
            return
        tail = featurecalls_io.pane_claude_tail(self, pane)
        if not tail:
            return
        frame = frame_msg({"t": "claude", "pane": pane.id, "tail": tail})
        for c in wanted:
            frames_by_client[c].append(frame)

    def _broadcast_session(self, sess: Session):
        """구조 변경 후 해당 세션의 모든 클라이언트에 전체 상태를 다시 보낸다."""
        for c in self.clients:
            if c.session is sess:
                self._spawn(self._send_full(c), "broadcast_session")
        # 활성 패널·탭이 바뀌었을 수 있다 = 포커스의 주인이 바뀌었다(pytmux-421).
        # 여기 한 자리에 두는 이유: 활성 패널을 옮기는 길이 여럿(키·마우스·명령·
        # 패널 종료)인데 **전부 이 함수로 모인다**. 자리마다 부르면 한 곳이 빠지고,
        # 빠진 곳의 증상은 「가끔 앱이 blur 인 줄 안다」라 눈으로 못 찾는다.
        self.sync_pane_focus(sess)

    def _notify_no_sessions(self):
        sessionrestore.stopping(self, "exit_empty")
        # ★ bye 는 **동기로** 각 writer 의 송신 버퍼에 넣고 그다음에 running=False 를 세운다
        # (pytmux-835). 종전처럼 `_spawn(self._send_to(...))` 로 미루면, 서버를 비운 명령을
        # 보낸 **그 클라**의 handle_client 루프(`while self.running`)가 이 호출 직후 끝나
        # finally 에서 writer 를 닫고, 미룬 송신은 닫힌 writer 에 닿는다 — 요청 클라만 bye
        # 없이 EOF 를 보고 «드롭» 으로 오독해 재접속을 되풀이하다 msg.server_lost 로 끝났다.
        # write() 는 버퍼에 넣을 뿐이고 transport.close() 는 버퍼를 비운 뒤 닫는다. drain 은
        # 안 기다리므로 write_lock 이 필요 없다 — 다른 코루틴이 같은 writer 를 drain 중이어도
        # 프레임 하나가 통째로 버퍼 끝에 붙을 뿐 끼어들어 쪼개지지 않는다.
        bye = frame_msg({"t": "bye"})
        for c in list(self.clients):
            w = getattr(c, "writer", None)
            if w is None:
                continue
            with contextlib.suppress(ConnectionError, RuntimeError, AttributeError, OSError):
                w.write(bye)
        self.running = False
        if self.loop:
            self.loop.call_later(0.2, self.shutdown)

    def _on_host_lost(self):
        """host 연결이 예기치 않게 끊겼다(host 크래시 등). 재연결을 시도한다(P6).
        로컬 host 라 '끊김 ≈ host 사망'이므로, 재연결은 보통 **새 host**가 떠 이후 새
        패널 spawn 이 동작하게 한다(옛 패널은 옛 host 와 함께 죽어 복구 불가 — 아웃오브
        프로세스 host 의 본질적 트레이드오프). 정상 재시작 종료(_host_restart_exit)는
        self.running=False 라 여기서 재연결하지 않는다."""
        host = self._pty_host
        restore = getattr(self, "_claude_session_restore", None)
        if restore is not None:
            restore.on_host_lost(host)
        if not self.running or self.loop is None:
            return
        if host is not None:
            for pane in self._all_panes():
                if getattr(getattr(pane, "pty", None), "client", None) is host:
                    pane._switch_wait = pane._switch_arm = None
        self._pty_host = None
        self._spawn(self._reconnect_host(), "reconnect_host")   # 검수 S-4 — 들고 돈다

    async def _reconnect_host(self):
        # 폭주 가드: 직전 연결이 곧바로(STABLE 미만) 끊겼으면 급속 churn 으로 보고
        # 지수 백오프한다. 연속 급속 끊김이 한계를 넘으면 = 다른 서버가 같은 host 를
        # 소유하며 경쟁 중(host 가 새 연결로 옛 연결을 대체) → 이 서버가 클라 없는
        # stale 중복이면 스스로 내려가(승자=클라를 가진 최신 서버), 클라가 붙어 있으면
        # 포기하지 않되 CAP 속도로 느리게 재시도해(이벤트 루프 기아·무한 ping-pong 방지)
        # 상대가 양보(stale 종료)하면 다음 시도에서 안정적으로 붙는다.
        now = self.loop.time()
        if now - self._host_last_connect_ts >= HOST_RECONNECT_STABLE_SEC:
            self._host_reconnect_burst = 0       # 직전 연결이 충분히 안정적이었다
        else:
            self._host_reconnect_burst += 1
        if self._host_reconnect_burst > HOST_RECONNECT_MAX_BURST:
            if not self.clients:
                # 클라 없는 stale 중복 서버 → 경쟁을 끝내려 스스로 종료. 이 시점
                # _pty_host 는 None(_on_host_lost 가 비웠고 재연결 안 함)이라 shutdown()
                # 이 공유 host 를 죽이지 않는다(승자가 계속 쓴다).
                self._log_error("ptyhost_reconnect_storm_stepdown")
                if self.loop:
                    self.loop.call_soon(self.shutdown)
                return
            # 클라가 붙은 서버: 포기하지 않고 CAP 속도로 느리게 재시도한다.
            self._log_error("ptyhost_reconnect_storm")
            self._host_reconnect_burst = HOST_RECONNECT_MAX_BURST   # delay 를 CAP 고정
        if self._host_reconnect_burst:
            delay = min(HOST_RECONNECT_BACKOFF_CAP,
                        HOST_RECONNECT_BACKOFF_BASE
                        * (2 ** (self._host_reconnect_burst - 1)))
            await asyncio.sleep(delay)
            if not self.running:
                return
        client = await ptyhostmgr.ensure_connected(self.loop, self.sock_path)
        if client is not None and self.running:
            client._on_lost = self._on_host_lost
            client.on_tree_closed = self._on_host_tree_closed   # pytmux-727
            self._pty_host = client
            self._host_last_connect_ts = self.loop.time()
        elif client is not None:
            with contextlib.suppress(Exception):
                await client.close()

    # ---- flush 루프 ----
    def _on_flush_done(self, task: "asyncio.Task"):
        """flush(렌더) 루프 태스크가 예외로 죽으면 로깅 후 재기동한다 — 무감시 태스크가
        조용히 멈춰 전 클라 화면이 영구히 얼어붙는 최악을 막는 안전망(§5 [H]). 정상
        경로에선 write_lock 직렬화 + protocol 백스톱으로 예외 자체가 안 나며, 취소/정상
        종료(서버 셧다운)는 재기동하지 않는다."""
        if task.cancelled() or not self.running or self.loop is None:
            return
        exc = task.exception()
        if exc is None:
            return
        self._log_error("flush_loop", repr(exc))
        self._flush_task = new = asyncio.create_task(self._flush_loop())
        new.add_done_callback(self._on_flush_done)

    def _kick_flush(self):
        """입력 빠른 길(pytmux-782 S2): 다음 30Hz 틱을 기다리지 않고 flush 를 한 번 당긴다.

        `_ingest_slice` 가 「방금 키를 받은 패널에 출력이 왔다」고 볼 때 부른다. 직전
        flush 로부터 FAST_MIN_GAP 이 안 지났으면 그만큼 뒤로 미뤄 **묶는다**(자동 반복
        키여도 ≤~125Hz · 에코가 두 읽기로 쪼개져 와도 한 flush). 루프가 아직 없으면
        (기동 전·테스트 스텁) 아무것도 안 한다 — 틱이 그대로 받친다.

        ☠ 간격은 **`perf_counter` 로 재고, 타이머가 일찍 울리면 남은 만큼 다시 건다**
        (pytmux-838 · CI windows 3.11·3.12 「15ms 에 10프레임(상한 3)」). 3.13 미만 Windows
        의 `time.monotonic`(= 이벤트 루프 시계)은 GetTickCount64 라 눈금이 ~15.6ms 다 —
        ⓐ 눈금 안에서는 「직전 flush 뒤 0ms」로 보여 늘 8ms 를 기다리려 하고 ⓑ 그
        `call_later(8ms)` 는 루프가 **다른 일로 깨는 순간** 울린다(`_run_once` 가 시계
        해상도 안의 타이머를 전부 「이미 됐다」로 친다). 그래서 이 상한이 통째로 꺼져
        있었다. 다시 거는 것은 헛돌기가 아니다 — 다음 select 가 남은 시간만큼 기다린다."""
        ev = getattr(self, "_flush_kick", None)
        if ev is None or ev.is_set() or getattr(self, "_kick_timer", None) is not None:
            return
        wait = FAST_MIN_GAP - (time.perf_counter() - self._last_flush_at)
        if wait <= 0:
            ev.set()
            return
        loop = asyncio.get_running_loop()
        armed_after = self._last_flush_at

        def fire():
            if self._last_flush_at != armed_after:    # 그새 틱이 이미 실어 보냈다
                self._kick_timer = None
                return
            left = FAST_MIN_GAP - (time.perf_counter() - self._last_flush_at)
            if left > 0:
                self._kick_timer = loop.call_later(left, fire)
                return
            self._kick_timer = None
            ev.set()
        self._kick_timer = loop.call_later(wait, fire)

    async def _flush_loop(self):
        # 루프가 도는 동안만 타이머 해상도를 올린다(위 `_hires_timer` · pytmux-782). 예외로
        # 죽어 `_on_flush_done` 이 새 루프를 세워도 finally 가 먼저 짝을 맞춘다.
        _hires_timer(True)
        try:
            await self._flush_ticks()
        finally:
            _hires_timer(False)

    def _poke_flush(self) -> None:
        """주차한 flush 루프를 깨운다(pytmux-901 · `_FlushWaker.poke`). 루프가 없으면 무동작."""
        ev = getattr(self, "_flush_kick", None)
        if ev is not None and ev.__class__ is _FlushWaker:
            ev.poke()

    def _flush_idle(self) -> bool:
        """다음 30Hz 틱이 **할 일이 없다**가 증명되나(pytmux-901 · 주차 판정).

        보수적으로 센다 — 하나라도 걸리면 종전대로 30Hz 다. 시간으로 도는 일이나 프레임 수로
        세는 디바운스가 걸린 것은 전부 «할 일 있음» 이다:
          · 붙은 클라가 있는 세션의 **보이는 패널**(활성 창 · 라이브 팝업)이 dirty 거나 드레인 중
            (동기화 출력으로 미뤄 둔 패널도 dirty 다 — 시한이 시간으로 풀린다)
          · 뒷탭 패널의 활동·벨 표식(틱이 걷는다)
          · 탭 미리보기 구독(0.25초 주기) · 원격 보기 · 켜 둔 오버레이(시계의 1초)
          · 기능이 틱을 원한다(`featurecalls_io.server_wants_tick` — Claude 패널 · 예약·선택 타이머)
          · kitty 애니메이션 시계가 걸려 있다 · 킥이 예약돼 있다"""
        if getattr(self, "_kick_timer", None) is not None:
            return False
        anim = getattr(self, "_gfx_anim", None)
        if anim is not None and anim.armed:
            return False
        live = set()
        for c in self.clients:
            if c.remote_view or c.preview_wid is not None:
                return False
            if (c.plugin_state or {}).get("overlays"):
                return False
            if c.session is not None:
                live.add(id(c.session))
        for sess in list(self.sessions.values()):
            if id(sess) not in live:
                continue                     # 틱이 그 세션을 아예 안 본다
            win = sess.active_window
            shown = {id(p) for p in win.panes()} if win else set()
            pu = sess.popup
            if pu and pu.get("pane") is not None:
                shown.add(id(pu["pane"]))
            for p in self._clipboard_panes(sess):
                if p._feed_task is not None or p._activity or p._bell:
                    return False
                if p.dirty and id(p) in shown:
                    return False
            if featurecalls_io.server_wants_tick(self, sess):
                return False
        return True

    async def _flush_ticks(self):
        interval = 1.0 / FLUSH_HZ
        # 틱(하한 박자)과 킥(입력 빠른 길) 둘 다 같은 본문을 지난다. 킥은 틱을 앞당길
        # 뿐이라, 킥 뒤의 다음 틱은 다시 한 interval 뒤다(빈도 상한 = 킥 + 30Hz).
        self._flush_kick = kick = _FlushWaker(asyncio.get_running_loop())
        self._kick_timer = None
        self._last_flush_at = 0.0
        perf = self._perf
        while self.running:
            waited = _pc()
            parked = kick.parked
            if parked:
                # 주차(pytmux-901 · `_flush_idle`): 깨우개만 기다린다. 깨움(poke)은 «일이
                # 생겼다» 라 박자를 다시 세운다 — 그 다음 틱은 한 interval 뒤다(첫 출력의 상한이
                # 종전과 같다). 킥은 종전대로 곧바로, 안전판 시한이 차면 틱 한 번.
                why = await kick.wait(IDLE_PARK_MAX)
                kick.parked = False
                if why == "poke":
                    waited = _pc()
                    parked = False
                    why = await kick.wait(interval)
            else:
                why = await kick.wait(interval)
            kicked = why == "kick"
            kick.clear()
            # 단계별 계측(pytmux-898): 시간 초과로 깬 틱은 «예정보다 얼마나 늦게 깼나» 가 곧
            # 이벤트 루프 지연이다(별도 타이머 없이 — 깨우기를 하나 더 늘리지 않는다).
            # 주차의 안전판 시한으로 깬 것은 박자가 아니라 뺀다.
            woke = _pc()
            if why == "tick" and not parked:
                perf.loop_lag(woke - waited - interval)
            wrote = perf.write.total
            self._last_flush_at = time.perf_counter()    # 킥 간격의 기준(`_kick_flush` ☠)
            for c in self.clients:
                if c.session is None:
                    c.preview_wid = None
            for sess in list(self.sessions.values()):
                clients = [c for c in self.clients if c.session is sess]
                if not clients:
                    continue
                win = sess.active_window
                if not win:
                    for c in clients:
                        c.preview_wid = None
                    continue
                status_changed = False
                # B2+B4: 패널은 1회 render 하고, 클라마다 직전 전송 대비 바뀐 행만
                # screen-delta(아니면 full screen)로 만들어, 그 클라의 프레임 bytes 를
                # 모아 한 번에 write+drain 한다(B4 배치). 클라별 _sent_rows 기준이라
                # 다중 클라·신규 attach 도 정합.
                frames_by_client = {c: [] for c in clients}
                fold_at_render = {c: c.fold for c in clients}
                screen_indices = {c: set() for c in clients}
                now = time.monotonic()
                for p in win.panes():
                    if not p.dirty:
                        continue
                    # 동기화 출력(DEC 2026): 프레임(?2026h…?2026l) 도중이면 송신을
                    # 미뤄(dirty 유지) 반쪽 화면을 클라에 안 보낸다 — 무작위 글자
                    # 겹침의 근본 해결. 단 ESU 안 오는 먹통 앱이 패널을 영구히 묶지
                    # 않게 SYNC_OUTPUT_MAX_DEFER 지나면 강제로 보낸다. 바이트가 계속
                    # 흘러도 SYNC_OUTPUT_MAX_HOLD 를 넘기면 보낸다(Pane.sync_holding).
                    if p.sync_holding(now):
                        continue
                    # 폭주 패널의 박자(pytmux-899 · 결정 §13-3): 출력이 MB/s 로 흐르는 패널은
                    # ≈15Hz 로만 그린다(dirty 유지 — 다음 틱이 줍는다). 입력이 오거나 바이트가
                    # 끊기면 곧바로 그린다. 다른 패널은 30Hz 그대로다(`serverflood` 머리말).
                    flood = serverflood.meter(p)
                    if flood.defer(now, p._input_at):
                        continue
                    flood.framed(now)
                    t0 = _pc()
                    rows, cursor = p.render(p is win.active_pane)
                    perf.render.add(_pc() - t0)
                    p.dirty = False
                    share = {} if SHARE_FRAMES else None   # 클라 사이 인코딩 공유(pytmux-901)
                    for c in clients:
                        if c.remote_view:   # §1.7 원격 보기 중 — 로컬 화면 미전송
                            continue
                        screen_indices[c].add(len(frames_by_client[c]))
                        t0 = _pc()
                        sf = self._screen_frame(c, p.id, rows, cursor,
                                                p._last_wrap, p._last_top,
                                                p.scroll, alt=p.alt_active, pane=p,
                                                with_cursor=p is win.active_pane,
                                                share=share)
                        perf.serialize.add(_pc() - t0)
                        frames_by_client[c].append(sf)
                    self._append_blocks_frames(frames_by_client, clients, p)
                # Claude 트랜스크립트는 **dirty 밖**이다. 우리가 쓰는 파일이 아니라
                # Claude 가 덧붙이는 파일이라 화면이 조용한 동안에도 자란다 — 응답이
                # 끝난 직후가 정확히 그 순간이고, 화면 변경에 묶으면 마지막 항목이
                # 영영 안 간다. 빈도는 플러그인의 프레임 카운터가 줄인다.
                for p in win.panes():
                    # 킥 flush 는 Claude 쪽 프레임을 건너뛴다 — 그 디바운스가 **프레임
                    # 수**로 세어져(_XC_RESOLVE_FRAMES 등) 킥이 벽시계를 당기면 안 된다.
                    if not kicked:
                        self._append_claude_frames(frames_by_client, clients, p)
                    self._append_cwd_frames(frames_by_client, clients, p)
                    # kitty 그래픽 배치(pytmux-793 S2) — 화면 프레임 **뒤**라야 클라가
                    # 같은 틱의 `top` 으로 화면 줄을 잰다. 광고 안 한 클라에는 무동작.
                    self._append_img_frames(frames_by_client, clients, p)
                # ⛔ 클립보드는 **활성 창 밖에서도** 걷는다(검수 2026-09-05 S-3).
                # 위 둘과 한 줄에 있었는데, 그 셋은 뜻이 같지 않다: cwd·claude 는
                # 멱등이라 탭을 전환할 때 따라잡아도 결과가 같지만 **클립보드는 시점이
                # 곧 뜻**이다. 뒷탭 앱(vim 의 `"+y`)이 OSC 52 로 넣은 값이 몇 분 뒤
                # 탭 전환 순간에야 나가면, 그 사이 사용자가 복사해 둔 것을 **옛 값이
                # 덮는다**. 그래서 세션의 전 패널(+ 라이브 팝업)에서 걷는다 — 창 수는
                # 적고 `panes()` 는 캐시라 값도 싸다.
                for p in self._clipboard_panes(sess):
                    self._append_clipboard_frames(frames_by_client, clients, p)
                # 알릴 일(pytmux-788 · OSC 9/777 · 보고 있는 탭의 벨) — 클립보드와 같은
                # 이유로 세션 전체에서 걷는다(시점이 뜻이다). 판정은 serveralert 머리말.
                serveralert.append_frames(frames_by_client, clients, sess, frame_msg)
                # 라이브 PTY 팝업 패널(트리 밖)도 dirty 면 스트리밍한다(동기화 출력
                # 프레임 도중이면 일반 패널과 동일하게 송신을 미룬다).
                pu = sess.popup
                if (pu and pu.get("pane") is not None and pu["pane"].dirty
                        and not pu["pane"].sync_holding(now)
                        and not serverflood.meter(pu["pane"]).defer(now, pu["pane"]._input_at)):
                    pp = pu["pane"]
                    serverflood.meter(pp).framed(now)
                    t0 = _pc()
                    rows, cursor = pp.render(True)
                    perf.render.add(_pc() - t0)
                    pp.dirty = False
                    share = {} if SHARE_FRAMES else None   # pytmux-901
                    for c in clients:
                        if c.remote_view:   # §1.7
                            continue
                        screen_indices[c].add(len(frames_by_client[c]))
                        t0 = _pc()
                        sf = self._screen_frame(c, pp.id, rows, cursor, pp._last_wrap,
                                                pp._last_top, pp.scroll, pane=pp, with_cursor=True,
                                                share=share)
                        perf.serialize.add(_pc() - t0)
                        frames_by_client[c].append(sf)
                # 팝업 패널의 그림 배치도(pytmux-793 S2) — 트리 패널과 같이 dirty 밖이고, 화면 프레임
                # **뒤**다(같은 틱의 `top`). 광고 안 한 클라에는 무동작.
                if pu and pu.get("pane") is not None:
                    self._append_img_frames(frames_by_client, clients, pu["pane"])
                # Claude Code 상태/사용량 갱신(+ 비활성 탭 완료 감지, #22).
                # 새 휴리스틱(프롬프트/토큰/권한모드)이 특정 화면에서 터져도 flush
                # 루프 전체(=모든 클라 렌더)가 죽지 않게 가드한다(§10 안정성).
                # 킥 flush 에서는 건너뛴다(pytmux-782 S2): 스캔의 안정 판정은 **프레임
                # 수**다(_DONE_IDLE_FRAMES 등 — 30Hz 를 전제로 한 시간). 스캔은 dirty 가
                # 아니라 _feed_seq 로 게이트하므로 다음 틱이 놓친 것을 그대로 줍는다.
                try:
                    if not kicked:
                        t0 = _pc()
                        scanned = featurecalls_io.server_scan(self, sess, win)
                        perf.scan.add(_pc() - t0)
                        if scanned:
                            status_changed = True
                except Exception:
                    self._log_error("scan_claude")
                # 활동/벨 모니터링: 비활성 윈도우의 출력/BEL 을 플래그로
                for t in sess.tabs:
                    w = t.window
                    for p in w.panes():
                        if w is win:
                            p._activity = p._bell = False  # 보고 있는 탭
                            continue
                        if p._bell:
                            p._bell = False
                            if t.monitor_bell and not t.has_bell:
                                t.has_bell = True
                                status_changed = True
                        if p._activity:
                            p._activity = False
                            if t.monitor_activity and not t.has_activity:
                                t.has_activity = True
                                status_changed = True
                if status_changed:
                    # 주기 status: history 는 변할 때만(§4.5, full=False). §1.7
                    # Stage 3: status 가 클라별(원격 보기 오버라이드)이라 프레임도
                    # 클라별로 만든다(클라 수는 보통 1~2 — 비용 미미).
                    for c in clients:
                        frames_by_client[c].append(frame_msg(
                            self._status_msg(sess, full=False, client=c)))
                # 플러그인 셀 기여(설계 Tier B · P3). 클라마다 다르다 — 오버레이를
                # 켠 것이 그 클라이기 때문이다. **틱은 서버가 판단한다**: 정본은
                # `client_tick` 으로 클라가 1초마다 재합성하는데, 네이티브 클라는
                # 프레임이 도착해야 다시 그린다(지금 화면 갱신과 같은 길).
                # 패널 사각형은 클라와 무관하다 — 클라마다 다시 세지 않는다.
                pane_rects = [{"id": p.id, "x": x, "y": y, "w": w, "h": h}
                              for p, (x, y, w, h)
                              in self._client_pane_rects(sess, win)]
                for c in clients:
                    frame = self._plugin_cells_frame(c, sess, win, now,
                                                     pane_rects)
                    if frame is not None:
                        frames_by_client[c].append(frame)
                # 클라마다 이 프레임의 모든 메시지를 한 번에 write+drain(B4).
                # H-2: 느린/먹통 클라가 flush 루프 전체를 막지 않게 가드한다.
                previews = self._tab_previews(clients, sess)
                for c in clients:
                    frames = frames_by_client[c]
                    if c not in previews:
                        await self._flush_to_client(c, frames, fold_at_render[c],
                                                    screen_indices[c])
                    else:
                        preview, sent_at = previews[c]
                        frames.append(frame_msg(preview))
                        await self._flush_to_client(
                            c, frames, fold_at_render[c], screen_indices[c],
                            preview_at_render=(sess, preview["wid"], sent_at))
            # flush 본문 한 번(pytmux-898) — 송신(write+drain)은 뺀다: drain 이 루프에 양보하는
            # 동안 도는 feed 가 두 칸에 겹쳐 세이지 않게(`serverperf` 머리말).
            (perf.flush_kick if kicked else perf.flush_tick).add(
                _pc() - woke - (perf.write.total - wrote))
            # 다음 틱이 할 일이 없으면 세운다(pytmux-901). 판정이 터져도 루프는 안 죽는다 —
            # 그때는 종전대로 30Hz 다.
            if IDLE_PARK:
                try:
                    kick.parked = self._flush_idle()
                except Exception:
                    self._log_error("flush_idle")
                    kick.parked = False

    def _tab_previews(self, clients, sess):
        # 첫 drain 전에 같은 시점의 화면을 읽는다. 다음 틱에는 행을 보관하지 않는다.
        rows = {}
        previews = {}
        for c in clients:
            preview = self._tab_preview_update(c, sess, rows)
            if preview is not None:
                previews[c] = preview, c._preview_last_at
        return previews

    def _tab_preview_update(self, c, sess, rows=None):
        if c.preview_wid is None or c.session is not sess:
            return None
        tab = sess.tab_by_wid(c.preview_wid)
        if tab is None or tab is sess.active_tab:
            c.preview_wid = None
            return None
        now = time.monotonic()
        if now - c._preview_last_at < 0.25:
            return None
        return self._tab_preview_msg(c, sess, tab, now, shared_rows=rows)

    def _tab_preview_msg(self, c, sess, tab, now, *, force=False, shared_rows=None):
        cols, rows = self._session_size(sess)
        rects = self._client_pane_rects(sess, tab.window, preview_size=(cols, rows))
        sig = tuple((p.id, rect, p._feed_seq) for p, rect in rects)
        if not force and sig == c._preview_last_sig:
            return None
        panes = []
        for p, (x, y, w, h) in rects:
            key = (p, w, h)
            if shared_rows is not None and key in shared_rows:
                runs = shared_rows[key]
            else:
                runs = p.preview_rows(w, h)
                if shared_rows is not None:
                    shared_rows[key] = runs
            panes.append({"id": p.id, "x": x, "y": y, "w": w, "h": h, "rows": runs})
        c._preview_last_at = now
        c._preview_last_sig = sig
        return {"t": "tab_preview", "wid": tab.wid, "cols": cols, "rows": rows,
                "panes": panes}

    # 셀 기여를 다시 만드는 주기(초). 시계가 초 단위라 1 이면 충분하고, 더 자주
    # 만들면 같은 그림을 다시 계산해 버린다(내용 비교가 걸러 주지만 계산은 이미 했다).
    _CELLS_PERIOD = 1.0

    def _plugin_cells_frame(self, c, sess, win, now, pane_rects=None):
        """이 클라의 셀 기여 프레임(없으면 None).

        `pane_rects` 는 flush 루프가 **클라 수만큼 다시 세지 않으려고** 미리 건네는
        것이다(패널 사각형은 클라와 무관하다). 생략하면 여기서 센다 — 한 클라만 놓고
        부르는 자리(테스트)가 계산을 손으로 챙기지 않아도 되게.

        **끄는 것도 프레임이다**: 오버레이를 닫으면 빈 런 목록이 한 번 나가야 클라가
        지운다. 그래서 "직전에 뭔가 보냈는데 지금 비었다"도 보낼 거리다 —
        `_cells_last` 가 그 판정을 한다(같으면 안 보낸다 · 30Hz 로 같은 그림을 흘리지
        않는다).

        ★ **두 갈래가 한 프레임에 실린다**(pytmux-2): 런·딤은 오버레이에서 나와 1초
        주기로 만들고, 클릭존은 패널 내용에서 나와 매 틱 다시 잰다. 그래서 런은
        만든 것을 들고 있다가(`_cells_runs`) 클릭존만 움직인 프레임에도 함께 싣는다 —
        안 그러면 자리만 바뀐 프레임이 그림을 지운다.

        ⛔ **그 주기는 시각에만 걸린다 — 재료가 바뀌면 안 기다린다**(pytmux-164).
        런의 자리는 **기하**에서 나온다(입력기 배지의 x = 활성 패널 오른쪽 끝 - 글자
        폭). 그래서 창을 키우면 캔버스는 그 프레임에 넓어지는데 배지만 **옛 폭으로 잰
        자리**에 최대 1초를 더 앉아 있었다 — 화면 나머지가 이미 새 크기라, 배지 하나가
        엉뚱한 데 떠 있다가 뛰는 것으로 보인다(Windows 이진을 띄운 직후의 제보 · GUI 는
        80x24 로 붙고 창 크기를 알게 되는 즉시 리사이즈를 보낸다).
        ⛔ **리사이즈 자리마다 `_cells_at = 0.0` 을 한 줄씩 더 적지 않는다** — 분할·
        닫기·줌·탭 전환·원격 크기까지 자리가 여럿이고 하나만 빠져도 같은 증상이 조용히
        돌아온다. 대신 그 재료를 캐시 키(`_cells_shape_key`)에 넣어 **빠질 자리 자체를
        없앤다**."""
        if pane_rects is None:
            pane_rects = [{"id": p.id, "x": x, "y": y, "w": w, "h": h}
                          for p, (x, y, w, h)
                          in self._client_pane_rects(sess, win)]
        overlays = (c.plugin_state or {}).get("overlays") or {}
        # 이 클라만 아는 사실들(Tier D · P7) — 오늘은 입력기 한/영 하나다.
        facts = (c.plugin_state or {}).get("facts") or {}
        if getattr(c, "remote_view", None):
            # §1.7 원격 보기 중 — 화면이 업스트림 것이라 그 위에 **로컬** 시계가 뜨면
            # 안 된다. 들고 있던 그림이 남지 않게 지우개는 한 번 내보낸다(아래 빈
            # 런 경로가 그 일을 한다). 입력기 배지도 같다 — 남의 화면 위에 내 한/영을
            # 얹으면 그 줄이 상류 것인지 내 것인지 알 수 없다. 클릭존도 마찬가지다:
            # 지금 보는 글은 상류 것이라 내 패널의 자리를 얹으면 엉뚱한 데를 누른다.
            overlays, facts = {}, {}
        cols, rows = self._session_size(sess)
        # ★ **네이티브 탈출구**(Tier D · pytmux-458): 「이 오버레이는 내가 그린다」고
        #   광고한 클라에게는 런 대신 **상태**를 싣는다. 광고 안 한 클라(정본)에게는
        #   `req["native"]` 가 False 이고 프레임에 `native` 칸이 **아예 안 붙는다** —
        #   그 바이트가 종전과 같아야 하는 것이 이 장치의 대조군이다.
        native_ok = "native_overlay" in getattr(c, "caps", ())
        req = {"panes": pane_rects, "overlays": overlays, "facts": facts,
               # 활성 패널 id — 배지처럼 **거기 하나에만** 붙는 기여가 쓴다(Tier D).
               "active": (win.active_pane.id
                          if win and win.active_pane else None),
               "cols": cols, "rows": rows, "native": native_ok}
        zones = keys = []
        if not getattr(c, "remote_view", None):
            try:
                # ⚠ **클릭존은 주기를 안 탄다**(런·딤과 다른 점 — pytmux-2): 자리가
                # 패널 **내용**에서 나오는 것이 생겼고(Claude footer), 내용이 움직이면
                # 자리도 움직인다. 1초를 기다리면 그 사이 사용자가 누른 곳이 **낡은
                # 자리**다. 달력 화살표는 종전대로 오버레이 상태에서 나오므로 이 경로가
                # 더 자주 돌아도 답이 같다.
                trig = featurecalls_screens.plugin_triggers(self, sess, req)
            except Exception:
                # 한 플러그인의 예외가 flush 루프 전체(=모든 클라 렌더)를 죽이지 않게
                # 가드한다(server_scan 과 같은 규율).
                self._log_error("plugin_triggers")
                return None
            zones = list(trig.get("zones") or [])
            keys = list(trig.get("keys") or [])
        if not overlays and not facts and not zones and not c._cells_last:
            return None                      # 켠 적도 없다 — 아무것도 안 만든다
        # 런·딤은 종전 주기 그대로 만든다(시계는 초 단위라 그 이상 자주 만들면 같은
        # 그림을 다시 계산할 뿐이다). 만들지 않는 틱에는 직전 것을 그대로 쓴다.
        # ★ 단, **자리를 정하는 재료가 바뀌었으면 주기를 안 기다린다**(pytmux-164 ·
        #   위 머리말). 값이 같으면 이 비교는 아무 일도 안 한다 — 시계의 1초 절약은
        #   그대로다. 가짜 클라(테스트)가 이 칸을 안 들고 있어도 되게 getattr 로 읽는다
        #   (같은 함수의 `remote_view` 와 같은 손버릇).
        shape = self._cells_shape_key(req)
        if (now - c._cells_at >= self._CELLS_PERIOD or not c._cells_last
                or shape != getattr(c, "_cells_shape", None)):
            c._cells_at = now
            c._cells_shape = shape
            try:
                c._cells_runs = featurecalls_screens.plugin_cells(self, sess, req)
                c._cells_dim = featurecalls_screens.plugin_dim_panes(self, sess, req)
                # 네이티브 상태도 런과 **같은 주기**로 만든다 — 시계의 초가 그 주기에
                # 걸려 있고, 둘을 다른 주기에 두면 같은 프레임에서 서로 다른 시각을
                # 말하게 된다.
                c._cells_native = (featurecalls_screens.plugin_native(self, sess, req)
                                   if native_ok else {})
            except Exception:
                self._log_error("plugin_cells")
                return None
        runs, dim = c._cells_runs, c._cells_dim
        native = c._cells_native or {}
        # 클릭존·키도 판정에 넣는다. 달력에서는 이것만으로 달라지는 프레임을 만들 수
        # 없지만(화살표는 제목 런과 같은 자리 셈에서 나온다), Claude footer 존은
        # **런 없이 자리만** 있으므로 여기가 그 유일한 신호다.
        key = (tuple(sorted(dim)),
               # 네이티브 상태도 판정에 넣는다 — 시계는 런이 없으므로 **이것만이**
               # 「초가 넘어갔다」의 신호다. 안 넣으면 그 클라의 시계가 멎는다.
               _native_key(native),
               tuple((r["x"], r["y"], r["text"]) for r in runs),
               tuple((z["x"], z["y"], z["w"], z["pane"], z["name"], z["do"],
                      z.get("opens", "")) for z in zones),
               tuple((k["key"], k["pane"], k["name"], k["do"]) for k in keys))
        if key == c._cells_last:
            return None
        c._cells_last = key
        msg = {"t": "plugin_cells", "layer": "overlay",
               "dim": dim, "runs": runs,
               "zones": zones, "keys": keys}
        # ⛔ **광고 안 한 클라의 프레임은 종전 바이트 그대로다** — 빈 칸도 안 붙인다.
        #   붙이면 정본 스위트의 와이어 골든과 Rust 픽스처가 함께 흔들린다.
        if native:
            msg["native"] = native
        return frame_msg(msg)

    @staticmethod
    def _cells_shape_key(req):
        """런의 **자리**가 딸린 재료(pytmux-164). 이 값이 바뀌면 1초 주기를 안 기다린다.

        `req` 에서 자리를 정하는 것만 고른다 — 패널 사각형·활성 패널·격자 크기다.
        ⛔ 오버레이·사실은 **안 넣는다**: 그 둘은 바뀌는 자리에서 이미 캐시를 무르고
        (`_cmd_plugin_overlay`·`_cmd_client_fact` 가 `_cells_at = 0.0`), 여기 또 넣으면
        같은 판정이 두 벌이 된다.
        ⚠ 반대로 **시각에서 나오는 것은 여기 없어야 한다** — 시계의 `%M` 을 이 키에
        넣으면 초마다 값이 달라져 1초 주기가 통째로 무의미해진다."""
        return (tuple((p["id"], p["x"], p["y"], p["w"], p["h"])
                      for p in (req.get("panes") or [])),
                req.get("active"), req.get("cols"), req.get("rows"))

    def _client_pane_rects(self, sess, win, *, preview_size=None):
        """`(pane, (x, y, w, h))` — **내용 영역**(테두리 안). 레이아웃 메시지가 클라에
        보내는 것과 같은 계산이라, 오버레이가 그 패널을 정확히 덮는다."""
        if preview_size is None:
            cols, rows = self._session_size(sess)
            panes, _divs = win.compute_layout(0, 0, cols, rows)
            boxes = [(p, p.rect) for p in panes]
        else:
            rect = (0, 0, *preview_size)
            if win.zoomed and isinstance(win.active_pane, Pane):
                boxes = [(win.active_pane, rect)]
            else:
                boxes = list(self._preview_pane_boxes(win.root, rect))
        bordered = len(boxes) >= 2 or self.single_border
        out = []
        for p, rect in boxes:
            cx, cy, cw, ch, _box, _titled = self._content_rect(
                rect, bordered, win.border_status)
            out.append((p, (cx, cy, cw, ch)))
        return out

    def _preview_pane_boxes(self, node, rect):
        # 비활성 탭의 레이아웃은 분할 좌표만 계산하고 노드에 기록하지 않는다.
        if isinstance(node, Pane):
            yield node, rect
            return
        ra, rb, _divider = node.child_rects(node.orient, node.ratio, *rect)
        yield from self._preview_pane_boxes(node.a, ra)
        yield from self._preview_pane_boxes(node.b, rb)

    async def _flush_to_client(self, c: ClientConn, frames, fold_at_render=None,
                               screen_indices=(), *, preview_at_render=None):
        """한 클라에 프레임 배치를 보낸다(H-2). 느린/먹통 클라(드레인 무한 대기)가
        flush 루프 전체(=모든 클라·세션 렌더)를 막지 않게: ① 송신버퍼가 이미
        high-water 를 넘으면 그 클라를 즉시 떨궈(전체 차단 회피) 재연결 시 full 재동기로
        복구시키고, ② 실제 write 는 write_lock(H-1, _send_full 과 직렬화) + 타임아웃으로
        감싸 영구 hang 을 끊는다. 클라를 통째 떨구므로 _sent_rows 베이스라인 불일치 없음."""
        if not frames:
            return
        tr = getattr(c.writer, "transport", None)
        if tr is not None:
            try:
                buffered = tr.get_write_buffer_size()
            except Exception:
                buffered = None
            if buffered is not None and buffered > _CLIENT_WRITE_HIGH_WATER:
                self._drop_slow_client(
                    c, f"송신 버퍼 {buffered}B > 상한 {_CLIENT_WRITE_HIGH_WATER}B")
                return
        # lock 획득 자체도 타임아웃으로 감싼다: _send_full 등이 먹통 클라의 drain 에서
        # write_lock 을 오래 쥐면(무제한 drain) 여기 acquire 가 무한 대기해 flush 루프
        # 전체가 프리즈한다. 타임아웃 시 클라를 떨구면 writer.close 로 쥔 쪽 drain 이
        # ConnectionError 로 풀려 lock 이 해제된다.
        try:
            await asyncio.wait_for(c.write_lock.acquire(), _CLIENT_WRITE_TIMEOUT)
        except asyncio.TimeoutError:
            self._drop_slow_client(
                c, f"write_lock 을 {_CLIENT_WRITE_TIMEOUT:g}초 안에 못 잡았다"
                   "(다른 쓰기가 그 클라의 drain 에 묶여 있다)")
            return
        try:
            if preview_at_render is not None:
                sess, wid, sent_at = preview_at_render
                tab = sess.tab_by_wid(wid)
                # 송신 잠금을 기다리는 동안 구독이나 활성 탭이 바뀔 수 있다.
                if (c.session is not sess or c.preview_wid != wid
                        or c._preview_last_at != sent_at
                        or tab is None or tab is sess.active_tab):
                    frames = frames[:-1]
            # 배치를 만든 뒤 fold 명령이 처리됐으면 옛 화면만 건너뛴다.
            if fold_at_render is not None and fold_at_render is not c.fold:
                frames = [frame for i, frame in enumerate(frames) if i not in screen_indices]
            if frames:
                t0 = _pc()
                try:
                    await asyncio.wait_for(
                        write_frames(c.writer, frames), _CLIENT_WRITE_TIMEOUT)
                finally:
                    self._perf.write.add(_pc() - t0, sum(map(len, frames)))   # pytmux-898
        except asyncio.TimeoutError:
            self._drop_slow_client(
                c, f"프레임 write+drain 이 {_CLIENT_WRITE_TIMEOUT:g}초를 넘었다")
        except (OSError, ConnectionError) as e:
            self._drop_slow_client(c, f"쓰기 실패: {type(e).__name__}: {e}")
        finally:
            c.write_lock.release()

    def _drop_slow_client(self, c: ClientConn, why: str = ""):
        """느린 소비자를 브로드캐스트 대상에서 즉시 제거하고 연결을 닫는다(H-2).
        handle_client 의 finally 가 곧 reader 정리를 마저 한다(close 는 멱등).

        ★ 기록은 **진단 한 줄**이지 트레이스백이 아니다(pytmux-515). 이 함수는 대개
        `except asyncio.TimeoutError:` 안에서 불려, 종전 `_log_error` 가 그 시한초과
        사슬(`CancelledError` → `TimeoutError`)을 **크래시처럼** 적었다 — QA 의
        `server/no_traceback` 오라클이 그것을 S1 결함으로 올렸다. 떼어 내기는 설계된
        경로(백프레셔)라 예외가 아니다. 대신 **왜·누구를** 적는다 — 종전 기록에는 그
        둘이 없어서 「누가 왜 느렸나」를 다음 판에 짚을 수 없었다."""
        if c in self.clients:
            self.clients.remove(c)
            self._cancel_name_jobs(c)
            # ⛔ 여기서 터지면 안 된다 — 이 함수는 쓰기 실패의 `except` 안에서 불린다.
            #    그래서 칸을 직접 안 읽고 getattr 로 읽는다(연결 객체의 모양이 달라도 산다).
            seen = getattr(c, "last_seen", 0) or 0
            age = time.monotonic() - seen if seen else None
            caps = sorted(str(x) for x in (getattr(c, "caps", None) or ()))
            self._log_error(
                "slow client dropped (write backpressure)",
                f"why={why or '미상'} · 크기 {getattr(c, 'cols', '?')}x"
                f"{getattr(c, 'rows', '?')} · 마지막 수신 "
                f"{f'{age:.1f}초 전' if age is not None else '없음'} · "
                f"능력 {len(caps)}개({', '.join(caps[:6])}{' …' if len(caps) > 6 else ''})",
                exc=False)
        with contextlib.suppress(OSError, ConnectionError):
            c.writer.close()

    async def _liveness_loop(self):
        """死-클라 회수: 반응 없는 고아 클라가 세션 공유 크기(_session_size=min)를
        영구히 작게 핀해, 정상 클라 화면 하단/우측에 빈 띠가 남아 "공간이 생겨
        안 사라진다"는 증상을 막는다(클라측 _composite 레터박스와 짝 — 핀이 풀리면
        그 띠도 사라진다). 클라는 net_ping_interval(기본 0.5초)마다 ping 을 보내므로,
        ping 을 한 번이라도 보낸(ever_pinged) 클라가 CLIENT_IDLE_TIMEOUT 넘게 완전
        무응답이면 반-열린 TCP/콘솔 닫힘/웨지로 死한 것으로 보고 떨군다. ping 을 끈
        (net_ping_interval=0) 클라는 ever_pinged 가 False 라 회수 대상이 아니다
        (오탐 방지) — 그 경우는 write 백프레셔 드롭(_flush_to_client)에 맡긴다.

        **앱 계층 한계(고칠 수 없는 잔여 경로)**: federation ingress(다운스트림 원격
        링크)가 **구버전/ping-off** 라 ever_pinged 가 안 서면, 그 링크가 반-열림으로 死해도
        이 회수기가 못 잡아 min 을 영구 핀한다. unix-소켓 ingress 는 중간 stdio-proxy 가
        다운스트림의 죽음을 가려(proxy 는 sshd 파이프가 EOF 나야 죽는다) 서버 소켓엔
        dead/alive 신호가 없고, hello 에 federation 표식도 없어(로컬 클라와 동일 프레임)
        ingress 만 특별 회수할 수도 없다 — 게다가 표식을 보낼 신버전은 이미 _remote_ping_loop
        로 ping 하므로(ever_pinged=True) 여기서 이미 잡힌다. 따라서 이 잔여는 **트랜스포트
        계층**에서만 닫힌다: remote-attach 를 받는 **호스트 sshd 의 ClientAliveInterval**
        이 반-열림 다운스트림 ssh 를 끊으면 → proxy EOF → 정상 teardown(ever_pinged 무관)
        으로 회수 + 고아 proxy/sshd 정리. 설정법은 docs/internal/REMOTE_ATTACH_TROUBLESHOOTING
        §8. (신버전 다운스트림은 p4 62568 keepalive 로 이 앱 경로가 이미 커버.)"""
        while self.running:
            await asyncio.sleep(CLIENT_LIVENESS_SWEEP_SEC)
            try:
                await self._evict_idle_clients()
            except Exception:
                self._log_error("liveness_sweep")

    async def _evict_idle_clients(self):
        """死-클라 회수 1회(_liveness_loop 본체 — 테스트가 직접 호출). 반환=떨군 수."""
        now = time.monotonic()
        dead = [c for c in self.clients
                if c.ever_pinged
                and now - c.last_seen > CLIENT_IDLE_TIMEOUT]
        if not dead:
            return 0
        sessions_hit = set()
        for c in dead:
            if c in self.clients:
                self.clients.remove(c)
                self._cancel_name_jobs(c)
                sessions_hit.add(c.session)
                self._log_error(
                    "idle client evicted (no msg in "
                    f"{now - c.last_seen:.0f}s)")
            with contextlib.suppress(OSError, ConnectionError):
                if c.writer is not None:
                    c.writer.close()
        # 미러링: 핀이 풀려 남은 클라는 공유 크기가 커질 수 있으니 갱신
        # (handle_client teardown 과 동일 경로). 세션이 아직 살아 있을 때만.
        for sess in sessions_hit:
            if sess and sess in self.sessions.values():
                for c in [x for x in self.clients if x.session is sess]:
                    try:
                        await self._send_full(c)
                    except Exception:
                        self._log_error("send_full(liveness)")
        return len(dead)

    # ---- 명령 처리 ----
    async def _handle_cmd(self, client: ClientConn, msg: dict):
        sess = client.session
        action = msg.get("action")
        if action == "plugin_cmd" and msg.get("name") == issue_focus.GUI_COMMAND:
            self._cmd_issue_focus_gui(client, msg)
            return
        if not sess:
            # exit_empty=off 로 서버가 세션 0개인 채 살아있으면(§10-10
            # REMOTE_SERVER_EXIT_EMPTY), 이미 붙어 있던 클라(대개 federation 링크)의
            # session 이 _drop_session 에서 None 으로 재배정된 채 남는다.
            # new_window(remote-new-tab 릴레이)만은 그 자리에서 새 세션을 만들어
            # 이어준다 — 다른 action 은 세션 없이 의미가 없어 그대로 무시한다.
            if action != "new_window":
                return
            sess = client.session = self.ensure_default_session(
                client.cols, client.rows)
        # §1.7 페더레이션 진입/해제·릴레이 — 다른 분기보다 먼저:
        # ① remote_attach/remote_detach 는 어디서든 로컬 처리.
        # ② select_window 는 병합 전역 index 공간 — 원격 index 면 보기 진입(릴레이),
        #    로컬 index 면 보기 해제 후 평소대로(아래로 진행 → 끝의 _send_full 이
        #    로컬 화면 복귀까지 처리).
        # ③ 보는 중엔 화이트리스트 action 을 업스트림으로 릴레이.
        if action == "remote_attach":
            # 다중홉(`remote-attach C via B`)이면 링크 이름이 `B>C` 다 — notice 의
            # target 도 그 이름이어야 사용자가 detach 할 때 그대로 쓸 수 있다.
            via = msg.get("via")
            target = serverremote._link_name(
                msg.get("host"), msg.get("endpoint"), via) or "?"
            ok = await self.remote_attach(sess, host=msg.get("host"),
                                          endpoint=msg.get("endpoint"), via=via)
            # 결과를 요청 클라에 알린다(notice) — 실패가 서버 로그에만 남아
            # "아무 일도 안 일어남"으로 보이던 갭(제보 2026-06-12) 해소.
            # key+ko 폴백으로 보내 클라가 자기 로케일로 번역(_notice_msg, i18n rnotice.*).
            if ok:
                # hello 는 받았지만 업스트림이 첫 status 를 안 보내는 웨지(원격 pty-host
                # 고장 등, 제보 2026-06-20)면 탭이 안 생기는데도 종전엔 즉시
                # "병합됨"으로 단정해 '성공인데 탭 없음'으로 보였다. 성공을 단정하기
                # 전에 첫 status(실제 탭 도착)를 잠깐 기다려 '병합됨'과 '연결됐지만
                # 무응답'을 가른다(링크는 유지 — 뒤늦은 status 면 그때 탭 출현).
                link = self._remotes_dict().get(target)
                got = (link is not None
                       and await self._remote_wait_first_status(link))
                if got:
                    self._remote_status_broadcast()
                    note = self._notice_msg("rnotice.attach_merged",
                        "remote-attach {target}: 원격 탭 병합됨",
                        severity="ok", target=target)
                else:
                    # pytmux-453: 이 알림은 sticky(수동 닫기)다 — 뒤늦게 status 가
                    # 와서 탭이 생겨도 종전엔 이 경고가 그대로 남아 «탭은 있는데
                    # 무응답» 으로 굳었다. 표식을 세워 두면 _remote_reader 가 첫
                    # status 를 받는 그 자리에서 「늦게 병합됨」을 말한다.
                    if link is not None:
                        link.silent_notified = True
                    note = self._notice_msg("rnotice.attach_silent",
                        "remote-attach {target}: 연결됐지만 원격이 응답 없음 — "
                        "원격 서버 점검", sticky=True, severity="warn",
                        target=target)
            else:
                # 핸드셰이크 실패는 놓치면 안 되는 알림 — 3초 유지 + 클릭/Enter 로
                # 수동 닫기(제보 2026-06-16: 너무 빨리 사라짐).
                detail = self._err_detail("rerr.see_log", "서버 error.log 참조")
                note = self._notice_msg("rnotice.attach_fail",
                    "remote-attach {target} 실패 — {why}",
                    sticky=True, severity="error", detail=detail, target=target)
            await self._send_to(client, note)
            return
        if action == "remote_detach":
            # index 가 실렸으면(탭 닫기[x]/esc x) 그 병합 전역 탭 **하나만** 분리한다.
            # 없으면(:remote-detach [host] 명령) 종전대로 호스트 전체를 끊는다.
            idx = msg.get("index")
            if idx is not None:
                self.remote_detach_tab(sess, idx)
            else:
                self.remote_detach(msg.get("host"))
            return
        if action == "remote_new_window":
            # remote-new-tab <host>: 원격에 새 터미널을 만들어 새 탭으로 보여준다
            # (필요하면 먼저 attach). 성공 시 화면·탭바는 업스트림 new_window→_send_full
            # 전달분(reader)이 그린다 — select_window 진입과 동형이라 여기서 따로
            # broadcast/_send_full 하지 않는다(로컬 화면이 끼어들면 깜빡임). 실패만 notice.
            target = msg.get("host") or msg.get("endpoint") or "?"
            ok = await self.remote_new_window(client, sess,
                                              host=msg.get("host"),
                                              endpoint=msg.get("endpoint"))
            if not ok:
                detail = self._err_detail("rerr.see_log", "서버 error.log 참조")
                await self._send_to(client, self._notice_msg(
                    "rnotice.newtab_fail",
                    "remote-new-tab {target} 실패 — {why}",
                    sticky=True, severity="error", detail=detail, target=target))
            return
        if action == "search_goto":
            # 전역 검색 결과가 **원격 탭**을 가리키면(route 가 있으면 · pytmux-27 ②)
            # 그 첫 홉 링크로 보기를 돌리고 나머지를 실어 릴레이한다 — 화면은 상류
            # _send_full 전달분이 그리므로 여기서 return 한다(_cmd_search_goto 는
            # FULL 이라 그대로 두면 보이지 않는 **로컬** 화면을 덮어써 원격 뷰를
            # 날린다). route 가 없으면 로컬 자리이므로 그냥 아래 표로 내려간다
            # (select_window 와 같은 모양 — 갈래는 여기, 수행은 표).
            # ⛔ 실패해도 로컬 폴백은 없다: 남의 서버 좌표를 우리 탭에 대고 뛰면
            # 엉뚱한 자리로 간다 — 못 갔으면 못 갔다고 말한다. select_window 와
            # 갈리는 지점이다(그쪽 index 는 처음부터 우리 공간이다).
            if msg.get("route"):
                if await self.remote_search_goto(client, sess, msg):
                    return
                await self._send_to(client, self._notice_msg(
                    "rnotice.search_goto_gone",
                    "그 원격 탭으로 갈 수 없습니다 — 링크가 끊겼거나 해제됐습니다",
                    severity="warn"))
                return
        window_switch = action in _WINDOW_SWITCH_ACTIONS and msg.get("redraw") is True
        if action in _WINDOW_SWITCH_ACTIONS and client.remote_view:
            # 원격 보기에서 시작한 전환은 복귀나 링크 유실 폴백도 종전대로 처리한다.
            if "redraw" in msg:
                msg = {key: value for key, value in msg.items() if key != "redraw"}
            window_switch = False
        if action == "select_window":
            idx = int(msg.get("index", 0))
            if idx >= len(sess.tabs):
                if await self.remote_select_window(client, sess, idx):
                    return     # 화면은 업스트림 _send_full 전달분이 그린다
                window_switch = False
            elif client.remote_view:
                client.remote_view = None   # 로컬 탭 복귀(아래 평소 경로)
        elif client.remote_view and action == _imefix.ACTION:
            # 한/영 교정(pytmux-961 · §13 Q4): 상류가 알면 통째로 중계한다 — 에코 대조·쓰기·회신은
            # 상류 서버가 자기 패널로 한다(회신은 `_req_token` 으로 요청 클라에게만). 상류가 모르면
            # (옛 판 · 광고에 없음) 아래 일반 갈래의 «알림만» 으로 가면 안 된다 — 이 명령은 사용자의
            # 스페이스를 싣고 있어 그것이 사라진다(I3). G11 거절로 떨어뜨려 `fallback` 을 평소 입력처럼
            # 상류로 한 번 보낸다. 링크가 없으면(죽음 직후 레이스) 판정은 일반 갈래처럼 `remote_relay`
            # 에 맡기고, 그것이 못 보내면(보기를 푼 뒤) 거절 바이트는 평소 `input` 이 갈 자리로 간다
            # (맨 `input` 프레임과 같은 결과).
            link = self._remote_link_for(client)
            caps = getattr(link, "server_caps", None)
            lacks = getattr(link, "upstream_view_lacks", ())
            checks_ok = all(
                not msg.get(field, False) or (upstream_knows(caps, cap) and cap not in lacks)
                for field, cap in (("check_left", CAP_CHECK_LEFT), ("check_prompt", CAP_CHECK_PROMPT))
            )
            if (checks_ok and (link is None or upstream_knows(caps, action))
                    and self.remote_relay(client, msg)):
                return
            await _imefix.refuse(self, client, msg, "remote")
            return
        elif (client.remote_view and action == "plugin_action"
                and msg.get("id") == closeask.ID):
            # 닫기 확인 판의 답(pytmux-1113): 원격 보기 중의 판은 **상류가** 냈고 닫을 대상도 상류가
            # 쥐고 있다. 로컬로 보내면 대기 중인 대상이 없어 «닫기» 가 조용히 사라진다. 대기가 없는
            # 서버는 이 답에 아무것도 안 하므로, 링크가 죽어 아래 로컬 길로 떨어져도 무해하다.
            if self.remote_relay(client, msg):
                return
        elif client.remote_view and action in _REMOTE_RELAY_ACTIONS:
            # 릴레이 화이트리스트(기능 액션 8개 포함 — 종전 플러그인 기여분을 pytmux-809 S10
            # 에서 정적 집합으로 옮겼다 · serverremote 참조).
            # 상류가 모르는 action 은 중계하지 않는다(pytmux-875): 옛 상류는 모르는 action 을
            # **조용히 버린다** — 그대로 보내면 사용자의 키가 사라진다. 알림으로 답하고 끝낸다
            # (로컬 폴백도 없다 — 원격 보기 중 로컬 트리를 건드리는 것은 §1.7-c 위반).
            # 판정은 상류의 광고(`link.server_caps`)로 — 광고 없음 = 옛 상류(`upstream_knows`).
            # 링크가 없으면(죽음 직후 레이스) 여기서 판정하지 않고 아래 `remote_relay` 의 종전
            # 폴백에 맡긴다.
            link = self._remote_link_for(client)
            if link is not None and not upstream_knows(getattr(link, "server_caps", None), action):
                await self._send_to(client, self._notice_msg(
                    "rnotice.relay_unknown",
                    "원격 서버({target})가 이 명령({action})을 모릅니다 — 원격 서버를 업데이트하세요",
                    severity="warn", target=link.host, action=action))
                return
            # A lost link must not apply a remote pane ID to the local session.
            if self.remote_relay(client, msg) or action == "fold":
                return
        elif client.remote_view and action in _REMOTE_BLOCK_ACTIONS:
            # §1.7-c 예외: **같은 호스트의 두 원격 탭** 합치기(join_pane)는 전역 src
            # index 를 원격 로컬 index 로 변환해 업스트림에 릴레이한다(원격 탭끼리
            # 드래그 머지). 로컬/타 호스트 src 면 False → 아래 거부로 폴백.
            if action == "join_pane" and self.remote_relay_join(client, sess, msg):
                return
            # §1.7-c 섞임 금지: 원격 보기 중 경계 횡단/로컬 트리 조작은 거부.
            # (조용한 로컬 실행도, index 공간이 안 맞는 릴레이도 모두 위험.)
            await self._send_to(client, self._notice_msg(
                "rnotice.mix_block_cmd",
                "원격 탭에서는 사용할 수 없는 명령입니다 — "
                "원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)", severity="warn"))
            return
        elif client.remote_view and action == "open_content":
            # 콘텐츠 탭(pytmux-747 · 시나리오 §4 S8): 원격 보기 중 `:about` 은 **로컬** 탭을
            # 연다 — new_window 와 같은 쪽. 릴레이도 차단도 아님(명시적으로 로컬).
            client.remote_view = None
        elif client.remote_view and action == "new_window":
            # 원격 보기 중 새 탭 = 로컬 새 탭 의도로 본다 — 보기를 해제하고 아래
            # 평소 경로로 진행해 사용자가 새 로컬 탭을 **보면서** 받게 한다(종전엔
            # 화면은 원격인 채 보이지 않는 로컬 탭이 생겼다).
            client.remote_view = None
        elif client.remote_view is None and action in (
                "join_pane", "move_pane_to_tab", "move_tab", "move_window",
                "swap_window"):
            # §1.7-c 섞임 금지(로컬 쪽): 병합 전역 index 의 원격 탭을 겨냥한 패널/탭
            # 이동을 거부한다(탭 드래그로 원격 탭 위에 드롭, 패널을 원격 탭으로 이동
            # 등). 원격 index 는 len(sess.tabs) 이상의 병합 공간이다.
            n = len(sess.tabs)
            refs = [msg.get(k) for k in ("src", "to", "index")
                    if msg.get(k) is not None]
            if any(isinstance(r, int) and r >= n for r in refs):
                await self._send_to(client, self._notice_msg(
                    "rnotice.mix_block_move",
                    "원격 탭으로/원격 탭을 이동할 수 없습니다 — "
                    "원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)", severity="warn"))
                return
        # ── 명령 디스패치(servercmd._CMD_TABLE) ──
        # 종전 67 분기 if/elif 체인(§10-4⑨ God-함수)을 action→핸들러 테이블로 대체.
        # disposition(FULL/HANDLED/DYNAMIC)은 제어흐름이 아니라 테이블이 **데이터로
        # 선언**한다 — 계약·근거는 servercmd 모듈 docstring 참조.
        entry = _CMD_TABLE.get(action)
        if entry is None:
            # 혼합 버전 호환: 옛 클라의 set_token_debug·set_claude_account·request_token_log는 조용히 버린다.
            # 모르는 action — 무시한다. 기능이 받는 액션도 이제 표의 줄이다(pytmux-809 S10:
            # 종전 `_dispatch_plugin_cmd` 가 레지스트리 훅 둘에 묻던 자리. 아무도 안 받으면
            # 그때도 조용히 끝났다).
            return
        if action == "request_tree" and not await self._warm_tree(client, sess):
            return
        handler, disp = entry
        if disp == FULL and window_switch:
            await self._send_full(
                client, window_switch=partial(handler, self, client, sess, msg))
            return
        decided = await handler(self, client, sess, msg)
        if disp == DYNAMIC:
            # 핸들러가 실행 시점에 결정(kill_pane). 유효하지 않은 반환은 "응답을 아예
            # 안 보냄"이라는 **새 침묵 경로**가 되므로(이 분할이 없애려던 바로 그 실패)
            # 조용히 넘기지 않고 던진다 — handle_client 가 잡아 error.log 에 남기고
            # 세션은 유지된다.
            if decided not in (FULL, HANDLED):
                raise RuntimeError(
                    f"DYNAMIC 핸들러 {action} 이 FULL/HANDLED 대신 {decided!r} 반환")
            disp = decided
        if disp == FULL:
            await self._send_full(client)

    def _log_error(self, where: str, detail: str = "", exc: bool = True):
        """방금 처리 중인 예외의 트레이스백을 `<sock>.error.log` 에 append 한다.

        detail 이 주어지면(예외 아닌 진단 로그 — claude_format_unrecognized 가 미인식
        화면의 footer tail 을 남길 때) 트레이스백 앞에 그 본문을 함께 적는다. 예외
        컨텍스트가 없으면 트레이스백은 "NoneType: None" 으로 무해하게 남는다.

        데몬은 stderr 가 /dev/null 이라, 클라이언트 처리(attach/_send_full/dispatch)
        나 flush 루프에서 난 예외가 **조용히 삼켜지면** 진단 단서가 없다. 한 클라
        attach 가 _send_full 에서 터지면 화면이 일부만 그려진 채 연결이 끊겨(클라가
        '일부 나타났다 바로 종료') 이후 모든 attach 가 같은 상태로 브릭되는데,
        호출부가 이걸 잡아 로그를 남기고 계속 진행하게 해 자가복구한다. 로깅 자체는
        절대 실패를 전파하지 않는다(best-effort).

        `exc=False` 면 트레이스백을 안 적는다 — **설계된 경로**(예: 느린 클라 떼어
        내기)가 `except` 안에서 부를 때 그 예외가 크래시처럼 남지 않게(pytmux-515)."""
        try:
            path = ipc.state_base(self.sock_path) + ".error.log"
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"\n==== {stamp} [{where}] ====\n")
                if detail:
                    f.write(detail + "\n")
                if exc:
                    f.write(traceback.format_exc())
        except Exception:
            pass

    async def handle_client(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter):
        # 인증 전(핸드셰이크) 읽기는 작은 상한(HANDSHAKE_MAX_FRAME) + 타임아웃으로
        # 감싼다: Windows 루프백 TCP 는 비인가 로컬 사용자가 connect() 가능하므로,
        # 큰 길이만 광고하거나(slowloris) 무한 대기시켜 단일스레드 데몬을 고갈시키는
        # 걸 막는다(보안검수 2026-07-03 M2). 인증 후 본 루프는 MAX_FRAME 을 쓴다.
        # S1(2026-07-04): 동시 핸드셰이크 수를 _MAX_PREAUTH_CONNS 로 캡한다(연결 개수
        # 고갈 방어) — 카운트는 핸드셰이크 읽기 구간만 감싸고(try/finally) 인증된 클라
        # 수명은 세지 않는다.
        if self._preauth_conns >= _MAX_PREAUTH_CONNS:
            writer.close()
            return
        self._preauth_conns += 1
        try:
            first = await asyncio.wait_for(
                read_msg(reader, max_frame=HANDSHAKE_MAX_FRAME),
                HANDSHAKE_TIMEOUT)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            writer.close()
            return
        finally:
            self._preauth_conns -= 1
        # 첫 프레임은 dict 여야 한다. 비-dict JSON(리스트/정수/문자열 등 악의·비정상
        # 클라)이면 이어지는 `first.get(...)` 가 AttributeError 로 핸들러 밖으로 새
        # (트레이스백 노이즈·비정상 드롭). None 과 동일하게 조용히 끊는다(SECURITY_REVIEW
        # F6 류 입력 가드 — 서버는 살아 있음). 회귀: test_security_runtime.py.
        if not isinstance(first, dict):
            writer.close()
            return
        # 와이어 프로토콜 버전 협상: 클라가 보낸 proto 가 서버와 다르면 명확히 거절한다
        # (구·신 버전 혼용 시 조용한 오작동 대신 명시적 실패). 필드가 없으면(구버전 클라)
        # 호환으로 간주해 통과시킨다 — 점진 롤아웃.
        t = first.get("t")
        pane_lookup = t in (issue_pane_context.REQUEST_TYPE, ISSUE_LIFECYCLE_REQUEST,
                            featurecalls_io.CLAUDE_EXACT_REQUEST)
        cproto = first.get("proto")
        if cproto is not None and cproto != PROTO_VERSION:
            try:
                await write_msg(writer, {"t": "error", "error": "proto_mismatch",
                                         "server_proto": PROTO_VERSION})
            except (OSError, ConnectionError):
                pass
            writer.close()
            return
        # 피어 UID 검증(F2): Unix 소켓이면 상대 프로세스의 UID 가 서버와 같은지 확인한다
        # (파일권한 0700/0600 위의 심층 방어). 다른 UID 면 거절. 검증 불가(None)면 통과
        # (TCP·미지원 OS — 토큰 F1 이 1차 방어). docs/internal/SECURITY_REVIEW.md F2.
        if not ipc.is_tcp(self.sock_path) and hasattr(os, "getuid"):
            puid = ipc.peer_uid(writer.get_extra_info("socket"))
            if puid is not None and puid != os.getuid():
                try:
                    await write_msg(writer, {"t": "error", "error": "auth_failed"})
                except (OSError, ConnectionError):
                    pass
                writer.close()
                return
        # 연결 인증(F1): 토큰이 설정돼 있으면(=실제 데몬) 첫 메시지의 token 을 상수시간
        # 비교로 검증한다. 토큰을 읽을 수 있는 건 0600 파일을 둔 같은 UID 뿐이므로,
        # Windows TCP 루프백에서 다른 로컬 사용자의 접속을 차단한다. 불일치/누락이면
        # 명확히 거절하고 연결을 끊는다(서버는 살아 있음).
        if self.auth_token is not None:
            tok = first.get("token")
            if (not isinstance(tok, str) or not tok.isascii()
                    or not hmac.compare_digest(tok, self.auth_token)):
                # 같은 UID(위 F2 를 지났다)가 내 토큰을 못 댔다 — 가장 흔한 까닭은 토큰
                # 파일이 OS 정리 작업에 지워진 것이다(pytmux-543). 엔드포인트를 아직 쥐고
                # 있으면 같은 토큰을 곧바로 다시 게시해, 재시도하는 클라가 붙게 한다.
                self._heal_endpoint_soon("auth_failed")
                try:
                    await write_msg(writer, {"t": "error", "error": "auth_failed"})
                except (OSError, ConnectionError):
                    pass
                writer.close()
                return
        if pane_lookup and not issue_pane_context.authorized(self, first, writer):
            response = ({"result": {"act": "skipped", "code": "context_unavailable"}}
                        if t == ISSUE_LIFECYCLE_REQUEST else
                        {"job": None, "ok": False} if t == featurecalls_io.CLAUDE_EXACT_REQUEST
                        else {"context": None})
            with contextlib.suppress(OSError):
                await write_msg(writer, {"t": t, **response})
            writer.close()
            return
        # 복원 전에 hello 가 기본 세션을 만들면 살아 있는 패널 채택을 건너뛴다(pytmux-663).
        # 종료 요청은 게이트를 통과시켜 복원 중에도 새 서버가 앞 주인을 내보낼 수 있게 한다.
        gate = getattr(self, "_resume_gate", None)
        if (gate is not None and not gate.is_set()
                and t not in ("kill-server", "cold-restart-stop")):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(gate.wait(), RESUME_GATE_TIMEOUT)
            if not self.running:
                writer.close()
                return
        if t == issue_focus.REQUEST_TYPE:
            try:
                result = await issue_focus.local_request(self, first, writer)
                await write_msg(writer, {"t": t, "result": result})
            finally:
                writer.close()
            return
        if pane_lookup:
            ref = first["pane_ref"]
            if t == ISSUE_LIFECYCLE_REQUEST:
                response = {"result": await self.issue_registrations.request(ref, first)}
            elif t == featurecalls_io.CLAUDE_EXACT_REQUEST:
                # Claude 의 Ctrl+G 가 띄운 도우미(pytmux-857) — 같은 설치 키 증명을 지났다.
                response = featurecalls_io.claude_exact_request(self, ref, first)
            else:
                response = {"context": issue_pane_context.resolve_pane_context(self, ref)}
            with contextlib.suppress(OSError):
                await write_msg(writer, {"t": t, **response})
            writer.close()
            return
        if t == "list":
            await write_msg(writer, {"t": "list", "sessions": [
                {"name": s.name, "windows": len(s.tabs),
                 "panes": sum(len(t.window.panes()) for t in s.tabs)}
                for s in self.sessions.values()]})
            writer.close()
            return
        if t == "cold-restart-ready":
            if self.auth_token and await self._wait_host_gate() and self.running:
                await write_msg(writer, {"t": t, "pid": os.getpid()})
            writer.close()
            return
        if t in ("kill-server", "cold-restart-stop"):
            if t == "cold-restart-stop":
                if not self.auth_token or first.get("pid") != os.getpid() or not self.running:
                    await write_msg(writer, {"t": "error", "error": "cold_restart_owner_changed"})
                    writer.close()
                    return
            preserve = t == "cold-restart-stop" or first.get("reason") == "evict-previous-owner"
            sessionrestore.stopping(self, "preserve" if preserve else "kill")
            await write_msg(writer, {"t": "ok"})
            if t == "cold-restart-stop":
                self._cold_restart_requested = True
            writer.close()
            self._notify_no_sessions()
            return
        if t in ("control", "hello") and not await self._wait_host_gate():
            writer.close()
            return
        if t == "control":
            result = self.handle_control(first.get("line", ""))
            await write_msg(writer, {"t": "ok", "result": result})
            writer.close()
            return
        if t != "hello":
            writer.close()
            return

        client = ClientConn(writer)
        client.last_seen = time.monotonic()   # 死-클라 회수 기준 시각 초기화
        client.cols = clamp_dim(first.get("cols", 80), MIN_W, MAX_W, 80)
        client.rows = clamp_dim(first.get("rows", 24), MIN_H, MAX_H, 24)
        # 모호폭 모드(cellwidth): 클라가 단말 자동감지로 wide 를 통지하면 서버 pyte
        # 격자 폭 계산도 모호폭=2 로 맞춘다(앱 레이아웃이 실 단말과 동일하게 격자에
        # 앉도록). 전역이라 마지막 통지가 이긴다(다중 클라·다중 단말은 한계 — 보통
        # 로컬 단일 클라). ⚠ hello 에 `ambig` 가 **없으면 narrow 로 되돌린다**(아래 한 줄이
        # 언제나 부른다 — 「현행 유지」가 아니다). 그래서 wide 인 클라는 hello 마다(재접속
        # 포함) `ambig:"wide"` 를 실어야 하고, narrow 클라가 붙으면 다른 클라의 wide 가
        # 풀린다(pytmux-578 — 두 클라 모두 이 규칙을 따른다).
        from . import cellwidth
        cellwidth.set_ambiguous_wide(first.get("ambig") == "wide")
        # 클라 능력 광고(§10-11 P4). 광고한 것만 보낸다 — 이걸 안 보내는 기존 클라는
        # 프레임이 한 바이트도 늘지 않는다. 목록이 아닌 값이 와도 죽지 않게 방어한다.
        # 방어가 **불완전했다**(검수 2026-07-27f): `isinstance(caps, list)` 만 보고
        # `set(caps)` 를 부르면 `caps=[{"a":1}]` 같은 **해시 불가 항목**에서 TypeError 가
        # 나고, 그건 handle_client 의 그물에 잡혀 error.log 만 남긴 채 **그 연결이 죽는다**
        # (사용자에겐 "화면이 안 뜬다"). 항목 타입까지 걸러야 주석대로 "안 죽는다"가 된다.
        # 개수 상한은 무의미한 큰 집합을 들고 있지 않기 위한 것(광고는 몇 개뿐이다).
        caps = first.get("caps")
        client.caps = ({c for c in caps[:_MAX_CAPS] if isinstance(c, str)}
                       if isinstance(caps, list) else set())
        # 셀 픽셀 크기(pytmux-793 S2) — 그림을 그리는 클라(GUI)만 싣는다. 없으면 None.
        client.cell_px = _cell_px_of(first)
        # 서버 능력 광고(pytmux-865) — **이 연결의 첫 프레임**이다. 클라는 첫 프레임일 때만 믿으므로
        # (protocol.py «서버 능력 광고») 아래에서 이 클라를 `self.clients` 에 넣기 **전에** 보낸다 —
        # 넣고 나면 방송·flush 가 먼저 끼어들 수 있다. 실패(끊긴 연결)는 다음 읽기의 EOF 가 정리한다.
        await self._advertise_server_caps(client)
        # 주의: append + 초기 _send_full 을 try 안에 둔다. 예전엔 try 밖이라
        # _send_full 이 한 번 터지면 ① 클라가 self.clients 에 남아 누수되고
        # ② 화면이 일부만 그려진 채 연결이 끊겨 클라가 즉시 종료, ③ 트레이스백도
        # 없이 이후 모든 attach 가 같은 상태로 브릭됐다(제보: "화면이 일부
        # 나타났다 바로 종료"). 이제 finally 가 항상 정리하고, _send_full 은 클라별로
        # 가드해 한 클라의 실패가 다른 클라 attach 를 막지 않게 한다.
        try:
            client.session = self.get_or_create_session(
                first.get("session"), client.cols, client.rows)
            # 원격 스위처는 첫 status에 실린 하위행으로 열 수 있다. 새 연결을 방송에
            # 넣기 전에 이름을 채워야 빈 행이 첫 프레임에 섞이지 않는다.
            sess = client.session
            if not await self._wait_fg(
                    lambda: self._missing_switcher_panes(sess),
                    lambda: self.running and self.sessions.get(sess.name) is sess):
                return
            self.clients.append(client)
            self._poke_flush()     # 붙음 — 주차한 flush 루프를 깨운다(pytmux-901)
            # 새 클라이언트가 붙으면 공유 크기가 바뀔 수 있어 같은 세션 전체를 갱신.
            # 한 클라의 _send_full 실패가 새 attach 를 죽이지 않게 개별 가드한다.
            for c in [x for x in self.clients if x.session is client.session]:
                try:
                    await self._send_full(c)
                except Exception:
                    self._log_error("send_full(initial)")
            # 재접속/신규 attach 직후 살아 있는 TUI(Claude·vim 등)가 idle 라 출력이
            # 없으면 pyte 스냅샷이 직전 리사이즈로 깨진 채 남아, 새 클라가 깨진 화면을
            # 받는다(제보: ssh 재접속 시 프롬프트 박스 테두리 소실·빈 입력칸 2줄,
            # 입력해도 안 돌아옴). 특히 **같은 크기 재접속**은 resize 가 SIGWINCH 를 안
            # 보내 idle 앱이 영영 다시 안 그린다(_induce_redraw_all 주석 참조 — 지금까진
            # 재시작 복원에서만 불렀다). attach 직후 한 번 SIGWINCH 를 유발해 앱이 현재
            # 크기로 전체 repaint → 스냅샷을 새로 써 깨끗한 프레임이 흐르게 한다.
            self._induce_redraw_all()

            while self.running:
                msg = await read_msg(reader)
                if msg is None:
                    break
                if not isinstance(msg, dict):
                    # 비-dict 프레임 하나가 연결을 끊지 않게(pytmux-34 서버 검수 #8) — 종전엔
                    # 아래 except 의 `msg.get` 이 다시 터져 handle_client 가 끝났다.
                    # 원격 리더(serverremote)가 이미 같은 가드를 둔다.
                    continue
                try:
                    mt = msg.get("t")
                    # 死-클라 회수용 생존 신호: 어떤 메시지든 받았으면 살아 있다.
                    client.last_seen = time.monotonic()
                    # ping 아닌 메시지는 상태를 바꿀 수 있다 — 주차한 flush 루프를 깨운다
                    # (pytmux-901). ping 은 깨우지 않는다(클라마다 0.5초 주기라 주차가 무의미해진다).
                    if mt != "ping":
                        self._poke_flush()
                    if mt == "ping":
                        # 네트워크 응답성 측정(§10): 클라가 RTT 를 재도록 즉시 echo.
                        client.ever_pinged = True   # ping 켜진 클라 — 회수 후보 자격
                        await self._send_to(client, {"t": "pong",
                                                     "ts": msg.get("ts")})
                    elif mt == "input":
                        # §1.7 원격 보기: 입력을 업스트림으로(릴레이 실패=링크 사망
                        # 직후 레이스 → 보기 해제돼 로컬 처리로 폴백).
                        if client.remote_view and self.remote_relay(client, msg):
                            continue
                        # window_size=latest: 키·붙여넣기·마우스(모두 input 프레임)는
                        # '마지막 조작'이므로 이 클라를 최신으로 표시하고, 그 결과 세션
                        # 공유 크기가 바뀌면 재-미러링한다(smallest/largest 는 no-op).
                        client.last_active = time.monotonic()
                        self._handle_input(client, msg)
                        await self._remirror_if_size_changed(client.session)
                        # 기준 클라가 바뀌었을 수 있다(셀 픽셀 · pytmux-793 S2) — 같으면 무동작.
                        if client.cell_px is not None:
                            self._apply_cell_px(client.session)
                    elif mt == "resize":
                        # §1.7: 보는 중이면 업스트림에도 리사이즈를 알려 원격이 이
                        # 크기로 다시 렌더하게 한다(로컬 갱신도 그대로 — 돌아올 때
                        # 정확한 로컬 레이아웃 유지. _send_full 의 보기 가드가 보는
                        # 클라에겐 status 만 보낸다).
                        if client.remote_view:
                            self.remote_relay(client, msg)
                        client.last_active = time.monotonic()  # 리사이즈=조작(latest)
                        client.cols = clamp_dim(msg.get("cols", 80),
                                                MIN_W, MAX_W, 80)
                        client.rows = clamp_dim(msg.get("rows", 24),
                                                MIN_H, MAX_H, 24)
                        # 셀 픽셀 크기(pytmux-793 S2): 실려 왔을 때만 바꾼다 — 칸이 없는
                        # resize(정본 TUI · 옛 GUI)가 이미 알린 값을 지우지 않게.
                        px = _cell_px_of(msg)
                        if px is not None:
                            client.cell_px = px
                        # 미러링: 세션 공유 크기가 바뀌므로 모든 클라이언트 갱신
                        for c in [x for x in self.clients
                                  if x.session is client.session]:
                            await self._send_full(c)
                    elif mt == "focus":
                        # 클라(창·단말)가 포커스를 얻거나 잃었다(pytmux-421). 사용자
                        # **조작이 아니므로** `last_active` 는 안 건드린다 — 창을 스쳐
                        # 지나가는 것만으로 window-size=latest 의 주인이 바뀌면 안 된다.
                        # §1.7 원격 보기 중이면 상류에도 알린다 — 그 화면을 그리는 것은
                        # 상류의 앱이고, 그 앱이 포커스를 알아야 한다.
                        on = bool(msg.get("on"))
                        if client.remote_view:
                            self.remote_relay(client, msg)
                        if on != client.has_focus:
                            client.has_focus = on
                            self.sync_pane_focus(client.session)
                        # window-size=focused(pytmux-671): 포커스 **획득**은 격자를 청한다 —
                        # 지금 보는 창의 크기로 다시 잡는다. 이미 True 였어도(기본값이 True
                        # 라 첫 획득은 변화가 아니다) 시각은 찍는다. 다른 규칙에서는
                        # _session_size 가 focus_at 을 안 읽어 no-op 이다.
                        if on:
                            client.focus_at = time.monotonic()
                            await self._remirror_if_size_changed(client.session)
                    elif mt == "scroll":
                        if client.remote_view and self.remote_relay(client, msg):
                            continue
                        client.last_active = time.monotonic()  # 스크롤=조작(latest)
                        self._handle_scroll(client, msg)
                        await self._remirror_if_size_changed(client.session)
                    elif mt == "set_ambig":
                        # 클라가 런타임 모호폭 모드를 바꿨다(:set ambiguous-width).
                        # 서버 pyte 격자 폭도 맞추고(hello 의 ambig 와 동형) 앱들을
                        # SIGWINCH repaint 시켜 새 폭으로 다시 그리게 한 뒤 전체 프레임을
                        # 다시 보낸다(같은 세션 클라 모두). 전역이라 마지막 통지가 이긴다.
                        from . import cellwidth
                        cellwidth.set_ambiguous_wide(bool(msg.get("wide")))
                        self._induce_redraw_all()
                        for c in [x for x in self.clients
                                  if x.session is client.session]:
                            try:
                                await self._send_full(c)
                            except Exception:
                                self._log_error("send_full(set_ambig)")
                    elif mt == "cmd":
                        await self._handle_cmd(client, msg)
                    elif mt == "img-get":
                        # kitty 그래픽 바이트 청구(pytmux-793 S2) — 명령 표가 아니라 자기
                        # 프레임 종류다(`scroll`·`focus` 와 같다). 조작이 아니라 `last_active` 무관.
                        # 원격 보기 중이면 그 그림은 상류 것이다 → 상류로 릴레이(S3 ·
                        # `serverremote.remote_relay_img_get`). 링크가 막 죽었으면 로컬로 폴백
                        # (모르는 해시는 조용히 무시된다).
                        if client.remote_view and self.remote_relay_img_get(client, msg):
                            continue
                        await self._handle_img_get(client, msg)
                except Exception:
                    # 한 메시지 처리 실패가 세션을 끊지 않게 잡아 로그만 남기고 계속.
                    self._log_error(f"dispatch({msg.get('t')})")
        except Exception:
            self._log_error("handle_client")
        finally:
            sess = client.session
            issue_focus.gui_disconnected(client)
            featurecalls_io.claude_exact_forget(self, client)
            if client in self.clients:
                self.clients.remove(client)
                self._cancel_name_jobs(client)
            self._poke_flush()     # 떨어짐 — 공유 크기가 바뀌어 패널이 dirty 일 수 있다(pytmux-901)
            try:
                writer.close()
            except (OSError, ConnectionError):
                pass
            # 미러링: 남은 클라이언트는 공유 크기가 커질 수 있으니 갱신(개별 가드)
            if sess and sess in self.sessions.values():
                for c in [x for x in self.clients if x.session is sess]:
                    try:
                        await self._send_full(c)
                    except Exception:
                        self._log_error("send_full(teardown)")
                # 이 클라가 갖고 있던 포커스가 사라졌다 — 마지막 클라가 떨어지면 그
                # 패널의 앱은 blur 를 받아야 한다(pytmux-421). 붙는 쪽은
                # `_broadcast_session` 이 덮는다.
                self.sync_pane_focus(sess)

    def _handle_key_release(self, sess: Session, pid, flags, data: bytes) -> None:
        """Deliver a release to the original PTY while its event mode is active."""
        if type(pid) is not int or type(flags) is not int or not flags & Pane.KBD_EVENT_TYPES:
            return
        mask = Pane.KBD_EVENT_TYPES | 8
        popup = sess.popup.get("pane") if sess.popup else None
        if popup is not None and popup.id == pid:
            targets = [popup]
        else:
            for tab in sess.tabs:
                pane = tab.window.pane_by_id(pid)
                if pane is not None:
                    targets = tab.window.panes() if tab.window.sync else [pane]
                    break
            else:
                return
            if pane.kbd_flags & mask != flags & mask:
                return
        for pane in targets:
            if pane.pty is not None and pane.kbd_flags & mask == flags & mask:
                try:
                    pane.pty.write(data)
                except OSError:
                    pass

    def _handle_input(self, client: ClientConn, msg: dict):
        sess = client.session
        win = sess.active_window if sess else None
        if not win:
            return
        # 입력 데이터 base64 디코드(F6): 손상·악의 base64 가 예외를 던지지 않게 한 곳에서
        # 가드한다(binascii.Error 는 ValueError 하위). 실패하면 그 입력만 무시.
        # **TypeError 도 잡는다**(검수 2026-07-27g): `data` 가 문자열이 아니면
        # (list/int/dict/None) b64decode 는 ValueError 가 아니라 TypeError 를 낸다 →
        # handle_client 그물이 잡아 error.log 만 남기고 **그 연결이 죽는다**. 실제로
        # 네이티브 클라의 `Input` 타입이 바이트열을 JSON 배열로 직렬화하고 있었다
        # (아직 아무도 안 보내던 코드라 드러나지 않았다). caps 결함과 같은 클래스 —
        # "한 필드가 이상하면 그 입력만 버리고 연결은 산다".
        try:
            data = base64.b64decode(msg.get("data", ""))
        except (binascii.Error, ValueError, TypeError):
            return
        # 사용자가 치는 중이다 — 폭주 드레인이 조각을 잘게 잘라 입력에 길을 내준다(pytmux-900 ·
        # `serverflood.slice_budget`).
        self._last_input_at = time.monotonic()
        # 팝업이 열려 있고 입력 대상이 팝업 패널이면 그 PTY 로만 직접 보낸다
        # (트리 밖이라 pane_by_id 로는 못 찾음; 동기화/프롬프트추적도 제외).
        pid = msg.get("pane")
        if "kbd_release" in msg:
            self._handle_key_release(sess, pid, msg["kbd_release"], data)
            return
        if sess.popup and sess.popup.get("pane") is not None \
                and pid == sess.popup["pane"].id:
            pp = sess.popup["pane"]
            # 마우스 리포트는 일반 패널과 같은 최종 방어선을 지난다 — 트래킹이
            # 꺼졌거나 켠 앱이 죽었으면(stale) 버린다. 안 그러면 팝업 셸 프롬프트에
            # SGR 리포트가 텍스트로 박힌다(아래 일반 경로 주석과 같은 사유).
            if msg.get("mouse") and self._drop_mouse_passthrough(pp):
                return
            try:
                if pp.pty is not None:
                    pp.pty.write(data)
                    if not msg.get("mouse"):
                        pp._input_at = time.monotonic()   # pytmux-782 S2
                        pp._input_by = id(client)         # 누가 쳤나(ime-fix G9 · pytmux-867)
            except OSError:
                pass
            return
        p = win.pane_by_id(pid) or win.active_pane
        if getattr(p, "content", None) is not None:
            return          # 콘텐츠 패널은 키·마우스·붙여넣기를 받지 않는다(pytmux-742)
        # 마우스 패스스루: 커서 아래 패널 PTY 로만 raw 전달. 입력 동기화 대상이
        # 아니고(위치 기반), 프롬프트 추적/scroll 복귀도 건드리지 않는다.
        if msg.get("mouse"):
            # 트래킹이 꺼졌거나 켠 앱이 이미 죽었으면(stale) 바이트를 **버린다** —
            # 안 그러면 셸이 SGR 리포트를 텍스트로 받아 프롬프트에 박힌다
            # (_drop_mouse_passthrough). 회수 시엔 레이아웃도 다시 나가 클라가
            # 패스스루를 멈춘다.
            if self._drop_mouse_passthrough(p):
                return
            try:
                if p.pty is not None:
                    p.pty.write(data)
            except OSError:
                pass
            return
        # 직접 편집 입력 게이트(pytmux-855): 그 패널에서 선택 편집이 도는 동안 온 입력은 세워 두었다가
        # 검증 뒤 **온 차례 그대로** 이 길로 다시 보낸다(상한 `promptedit.GATE_CAP`).
        if featurecalls_io.server_input_held(self, client, p, msg):
            return
        # 입력 재작성(`featurecalls_io.server_input_filter` · pytmux-679): exitbang 이 이 입력을
        # 바꾸거나(빈 바이트면 삼킴) 그대로 둔다 — Claude 패널의 `exit!`+Enter 를 입력칸
        # 지우기로 바꾸고 종료를 예약한다. 파이썬·Rust 클라가 같은 `input` 프레임으로 여기를
        # 지나므로 한 자리로 둘 다 덮는다. 입력 동기화 창은 한 패널의 입력칸으로 여러 패널을
        # 판정할 수 없어 부르지 않는다.
        if not win.sync:
            data = featurecalls_io.server_input_filter(self, p, data)
            if not data:
                return
        # 사용자 입력 1건의 부수효과(`featurecalls_io.server_input` — claude → exitbang →
        # prompthistory): 마지막 프롬프트 추적(헤더용)·자동재개 예약 해제(사용자가 키를
        # 쳤다 = 작업 이어받음 → 자동 개입/중복 주입 방지)·exit! 예약 해제·프롬프트 이력.
        featurecalls_io.server_input(self, p, data)
        # 입력 동기화 시 윈도우 내 모든 패널에 동일 입력 전달
        targets = win.panes() if win.sync else [p]
        for t in targets:
            if getattr(t, "content", None) is not None:
                continue            # 입력 동기화 대상에서도 콘텐츠 패널은 뺀다(pytmux-742)
            self._reset_view(t)
            self._reset_fold_view(t)
            try:
                if t.pty is not None:
                    t.pty.write(data)
                    t._input_at = time.monotonic()   # 입력 빠른 길 창(pytmux-782 S2)
                    t._input_by = id(client)          # 누가 쳤나(ime-fix G9 · pytmux-867)
            except OSError:
                pass

    def sync_pane_focus(self, sess=None) -> None:
        """포커스 리포트(DECSET 1004)를 켠 패널에 `ESC[I`/`ESC[O` 를 쓴다(pytmux-421).

        **규칙 한 줄**: 어떤 패널이 포커스를 갖는다 = 「포커스를 가진 클라가 그 패널을
        활성으로 보고 있다」. 여러 클라가 붙는 멀티플렉서라 클라 한 대의 창 포커스만으로는
        답이 안 나온다 — 두 사람이 다른 탭을 보고 있으면 **둘 다** 포커스다.

        ⛔ **1004 를 안 켠 패널에는 아무것도 안 쓴다.** 그 두 바이트는 앱이 안 읽으면
        화면에 **글자로 박힌다**(`ESC[I` → `[I`). 마우스 리포트가 셸 프롬프트에 텍스트로
        박히던 것과 같은 부류다.

        ⛔ **바뀔 때만 쓴다**(`_focus_sent`). 매 프레임 쓰면 앱이 포커스 전이를 그때마다
        처리해 다시 그린다 — 조용한 화면이 30Hz 로 깜빡인다.

        `sess` 를 주면 그 세션만, 안 주면 전부. 원격 보기 중인 클라는 **자기 로컬 패널의
        포커스 주인이 아니다** — 그 사람이 보고 있는 것은 상류 화면이라, 그동안 로컬
        패널은 아무도 안 보는 것이 맞다.
        """
        focused = set()
        for c in self.clients:
            # ⛔ `c.has_focus` 로 직접 읽지 않는다 — `self.clients` 에는 온전한
            # `ClientConn` 말고도 대역(테스트 스텁·릴레이 자리)이 들어온다. 없는 칸을
            # 곧바로 읽으면 그 자리에서 AttributeError 가 나고, 이 함수는 세션이 죽는
            # 경로에서도 불리므로 **정리 도중에** 터진다.
            # 기본이 True 인 것은 `ClientConn.has_focus` 와 같은 규칙이다 — 모르면
            # 종전과 같이(포커스 있음) 군다.
            if (not getattr(c, "has_focus", True)
                    or getattr(c, "remote_view", False)
                    or getattr(c, "session", None) is None):
                continue
            if sess is not None and c.session is not sess:
                continue
            win = c.session.active_window
            if win is not None and win.active_pane is not None:
                focused.add(win.active_pane.id)
        for s in ({c.session for c in self.clients if getattr(c, "session", None)}
                  if sess is None else {sess}):
            for t in s.tabs:
                for p in t.window.panes():
                    want = p.id in focused
                    # 앱이 방금 1004 를 켰으면(`_focus_armed`) 값이 안 바뀌었어도 한 번
                    # 알린다 — 켠 순간의 상태를 모르면 다음 전이까지 그림이 틀린다.
                    armed = p._focus_armed
                    p._focus_armed = False
                    if not p.focus_track:
                        p._focus_sent = None    # 껐으면 다음에 켤 때 다시 알린다
                        continue
                    if want == p._focus_sent and not armed:
                        continue
                    p._focus_sent = want
                    pty = getattr(p, "pty", None)
                    if pty is None:
                        continue
                    try:
                        pty.write(b"\x1b[I" if want else b"\x1b[O")
                    except OSError:
                        pass        # 종료 중인 패널 — 포커스 하나 때문에 안 죽는다

    def _reset_fold_view(self, pane: Pane):
        for client in self.clients:
            offsets = getattr(client, "fold_scroll", None)
            if offsets is not None and offsets.pop(pane.id, 0):
                pane.dirty = True

    def _fold_search_hit(self, client: ClientConn, pane: Pane, found: int):
        folded = client.fold.get(pane.id)
        if not folded or pane.alt_active:
            return
        remaining = [(start, last) for start, last in folded if not start <= found <= last]
        if remaining != folded:
            # 검색 응답보다 먼저 만든 flush 화면은 건너뛴다.
            client.fold = client.fold.copy()
            if not remaining:
                client.fold.pop(pane.id)
                client.fold_scroll.pop(pane.id, None)
                return
            client.fold[pane.id] = remaining
        # 접힘이 남으면 같은 히트를 표시 행 기준으로 가운데에 놓는다.
        height = pane.screen.lines
        dmap = foldview.fold_map(len(pane.screen.history.top) + height, remaining)
        index = foldview.display_index(dmap, found)
        if index is not None:
            client.fold_scroll[pane.id] = max(0, len(dmap) - height - max(0, index - height // 2))

    def _handle_scroll(self, client: ClientConn, msg: dict):
        sess = client.session
        win = sess.active_window if sess else None
        if not win:
            return
        p = win.pane_by_id(msg.get("pane")) or win.active_pane
        folded = client.fold.get(p.id)
        if folded:
            if p.alt_active:
                return
            height = p.screen.lines
            total = len(p.screen.history.top) + height
            folded = foldview.invalidate(folded, featurecalls_io.pane_blocks(p) or [], total)
            if folded:
                max_scroll = max(0, len(foldview.fold_map(total, folded)) - height)
                offset = min(client.fold_scroll.get(p.id, 0), max_scroll)
                if msg.get("bottom"):
                    offset = 0
                elif msg.get("top"):
                    offset = max_scroll
                else:
                    offset += int(msg.get("delta", 0))
                client.fold_scroll[p.id] = max(0, min(offset, max_scroll))
                p.dirty = True
                return
        if msg.get("bottom"):
            p.scroll_to("bottom")
        elif msg.get("top"):
            p.scroll_to("top")
        else:
            p.scroll_by(int(msg.get("delta", 0)))

    def shutdown(self):
        self.running = False
        self.remote_shutdown()   # §1.7: 링크/ssh/보류 재연결 동기 정리
        # (REC 캡처 파일 닫기 `featurecalls_life.server_shutdown` 은 pytmux-930 에서 걷었다.)
        for sess in self.sessions.values():
            for tab in sess.tabs:
                for p in tab.window.panes():
                    if p.pty is not None:
                        p.pty.terminate()       # SIGHUP
        # host 모드(옵션 C)의 '진짜' 종료: host 프로세스도 내려 고아(OpenConsole/셸)를
        # 막는다. **재시작은 이 경로가 아니라 _host_restart_exit 를 거치므로** host 가
        # 보존된다 — 여기서만 host 를 죽인다.
        if getattr(self, "_cold_restart_requested", False):
            # The launcher reaps only the authenticated orphan after this process exits.
            pass
        elif self._pty_host is not None:
            # ★ **바닥 소켓에 직접** 보내는 것이 먼저다(pytmux-435). 아래 비동기
            #   경로는 `writer.write()` 로 버퍼에 넣을 뿐이고 실제 전송은 루프가
            #   하는데, 이 함수는 몇 줄 뒤에 `loop.stop()` 을 부른다 — 실측으로 그
            #   프레임은 **한 번도 안 나갔고**, 그래서 서버가 살아 있는 채
            #   `kill-server` 를 하면 host 가 매번 새어 나갔다(대조군: 서버를 먼저
            #   죽인 뒤 같은 명령을 치면 동기 폴백 갈래가 host 를 내린다).
            #   사유·실측표는 `ptyhostclient.shutdown_host_now` 머리말.
            #   ⛔ 이 연결의 «바닥 소켓»에 직접 쓰는 길은 **막혀 있다** — asyncio 가
            #   주는 것은 `asyncio.trsock.TransportSocket` 이고 그 껍데기에는
            #   `sendall`·`send` 가 **없다**(3.11+ · `setblocking`·`shutdown` 은 있다).
            #   그래서 새 블로킹 소켓으로 붙는 `shutdown_host_sync` 를 쓴다 — 그 길이
            #   실측으로 host 를 실제로 내린 유일한 길이다.
            sent_now = False
            with contextlib.suppress(Exception):
                sent_now = ptyhostmgr.shutdown_host_sync(self.sock_path)
            with contextlib.suppress(Exception):
                if not sent_now:
                    self._pty_host.shutdown_host()
                # ★ 보낸 **뒤 쓰기단만 닫는다**(pytmux-134). 통째로 닫으면 host 가
                #   응답을 쓰다 RST 를 받아 **아직 안 읽은 shutdown 프레임을 버리고**,
                #   그걸 «연결만 끊김 = 재시작»으로 읽어 영원히 산다(고아 워치독도
                #   소유자가 살아 있으면 안 죽인다). 반쪽 닫기는 host 의 응답 쓰기를
                #   유효하게 둬 그 RST 를 안 만든다 — `shutdown_host_sync` 와 같은 모양.
                #   ⚠ 여기서 **기다리지는 않는다**(`shutdown_host_and_wait` 아님) — 이
                #   경로는 이미 루프를 멈추는 중이라 await 할 자리가 아니다. 반쪽으로
                #   닫아 두면 서버 프로세스가 실제로 끝나 소켓이 닫힐 때까지 host 의
                #   읽기단이 살아 있어 프레임이 안 버려진다.
                #   ⚠ `shutdown_host_now` 가 성공했으면 그것이 이미 `SHUT_WR` 까지
                #   했으므로 다시 걸지 않는다(두 번 걸어도 무해하지만, 이 줄이
                #   「반쪽 닫기는 저기서 한다」를 말한다).
                if not sent_now:
                    self._pty_host.half_close()
        elif ptyhostmgr.host_enabled():
            # 폴백 모드로 돌던 서버의 종료(PTYHOST_ORPHAN_2026-07-24 P3/R2): host 연결이
            # 6초 예산 안에 안 붙어 인프로세스 백엔드로 돌아섰는데, 그 사이 뒤늦게 뜬
            # host 가 **아무 소유자 없이** 남는다. 핸들이 없으니 shutdown_host() 를 못
            # 부르던 자리 — 동기 경로로 붙어 **패널 0개일 때만** 내린다(다른 서버가 쓰는
            # host 면 패널이 있으므로 손대지 않는다).
            with contextlib.suppress(Exception):
                ptyhostmgr.shutdown_host_sync(self.sock_path, idle_only=True)
        # 엔드포인트 영속 파일 정리(unix 소켓 + TCP 포트파일/토큰). 종전엔 unix
        # 소켓만 지우고 TCP 는 "다음 기동이 덮어쓴다"고 남겨뒀는데, Windows 는 죽은
        # 루프백 포트 connect 가 즉답 거절이 아니라 타임아웃이라 stale 포트파일이
        # 다음 기동의 probe/인증 폴을 폴마다 타임아웃시켜 첫 attach 가 "서버 기동
        # 실패"로 오판됐다(완전 재시작 후 한 번 실패, 2026-07-10). owned_only:
        # 내 포트/토큰일 때만 지워 좀비의 지연 shutdown 이 새 서버의 파일을 지우지
        # 않게 한다(_cleanup_endpoint_files 주석).
        self._cleanup_endpoint_files(owned_only=True)
        if self.loop:
            self.loop.stop()

    def _on_term_signal(self, signame: str):
        """외부 종료 시그널(SIGTERM/SIGHUP) 수신 시: 사실을 error.log 에 남기고 질서
        있게 종료한다. 핸들러가 없으면 기본동작 = 정리 없는 즉사라, master fd 가
        그대로 닫혀 pane 의 claude 들이 SIGHUP 으로 함께 죽는다(docs/INVESTIGATION
        §3.2 '서버 사망' 변종). 여기서 잡아 **흔적을 남기고**(평소 silent — 다음
        사후분석에서 외부 kill 여부 판별) shutdown() 으로 내려간다."""
        try:
            path = ipc.state_base(self.sock_path) + ".error.log"
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"\n==== {stamp} [signal {signame}] "
                        f"서버 종료 시그널 수신 → shutdown ====\n")
        except Exception:
            pass
        sessionrestore.stopping(self, "preserve")
        self.shutdown()

    def _install_signal_handlers(self) -> list:
        """외부 종료 시그널 핸들러(SIGTERM/SIGHUP)를 현재 루프에 설치하고, 설치한
        시그널 목록을 돌려준다(정리용). 핸들러가 없으면 SIGTERM/SIGHUP 은 '정리
        없는 즉사'라 pane claude 들이 SIGHUP 연쇄로 함께 죽는다(docs/INVESTIGATION
        §3.2/§8). 잡아서 로그를 남기고 깨끗이 정리 종료하게 한다.

        **프로덕션 엔트리(run_server)에서만** 켠다(self._handle_signals): 테스트는
        harness 가 한 프로세스에서 serve() 를 여러 번 띄우는데, 시그널 핸들러는
        프로세스 전역(self-pipe) 자원이라 루프 간 누수로 teardown 레이스를 만든다.
        Windows/미지원 환경은 조용히 패스."""
        installed = []
        if not getattr(self, "_handle_signals", False):
            return installed
        for signame in ("SIGTERM", "SIGHUP"):
            sig = getattr(signal, signame, None)
            if sig is None:
                continue
            try:
                self.loop.add_signal_handler(
                    sig, self._on_term_signal, signame)
                installed.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        return installed

    def _remove_signal_handlers(self, installed: list):
        """설치된 시그널 핸들러를 제거한다(serve 종료/취소 시 — 누수 방지)."""
        for sig in installed:
            try:
                self.loop.remove_signal_handler(sig)
            except (RuntimeError, ValueError):
                pass

    async def _capture_version(self):
        """실행 코드 버전(p4 CL)을 이벤트 루프 밖에서 캡처해 채운다(자리표시자 "…"
        대체). `p4 changes` 가 수백 ms 걸리므로 executor 로 돌려 listen·입출력을
        막지 않는다. 실패(취소 등)는 무시 — 버전은 best-effort 표기일 뿐."""
        try:
            loop = asyncio.get_running_loop()
            self._code_version = await loop.run_in_executor(
                None, version.code_version)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._log_error("code_version")   # #28: 버전 '미상' 폴백의 진단 단서

    async def _ensure_private_state(self) -> bool:
        """Verify Windows state ACLs before touching any server publications."""
        if not ipc.IS_WINDOWS:
            return True
        # TCP token path resolution may itself harden a cold default_state_dir.
        token_path = await asyncio.to_thread(ipc.token_path, self.sock_path)
        directory = os.path.dirname(os.path.abspath(token_path))
        ok, detail = await asyncio.to_thread(ipc.ensure_private_state_dir, directory)
        if not ok:
            self._log_error("acl_verify", f"{directory}: {detail}", exc=False)
            if os.environ.get("PYTMUX_STRICT_ACL") == "1":
                raise ipc.WinAclVerificationError(detail)
        return ok

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        signals = self._install_signal_handlers()
        restore = None
        try:
            try:
                private_state = await self._ensure_private_state()
            except ipc.WinAclVerificationError:
                return  # The ACL diagnostic above already explains the startup failure.
            # 연결 인증 토큰(F1)을 listen **전에** 게시한다. 클라이언트는 0600 토큰
            # 파일을 읽어 hello/control 에 실어 보내고, handle_client 가 검증한다. listen
            # 후에 쓰면 재시작 직후 클라가 빈/구토큰을 읽을 창이 생기므로 먼저 쓴다.
            self.auth_token = secrets.token_hex(32)
            if private_state:
                try:
                    self._issue_context_key = await asyncio.to_thread(
                        issue_pane_context.load_install_key, create=True)
                    self.issue_device_id = issue_pane_context.device_id(self._issue_context_key)
                except (OSError, ValueError, RuntimeError) as exc:
                    self._log_error("issue_pane_context", str(exc), exc=False)
            # pytmux-663: resume 할 상태 파일이 있으면 복원이 끝날 때까지 들어오는
            # 연결을 붙잡는다(handle_client 의 게이트). listen **전에** 세운다.
            restore = sessionrestore.controller(self)
            if ((self._resume_path and os.path.exists(self._resume_path))
                    or (restore is not None and self.claude_restore)):
                self._resume_gate = asyncio.Event()
            # host 모드면 pty-host 연결이 끝날 때까지 패널을 만드는 연결을 붙잡는다
            # (`HOST_GATE_TIMEOUT` 머리말). 이것도 listen **전에** 세운다 — listen 과
            # `ensure_connected` 사이에 온 attach 가 in-process 패널을 만들었다.
            if ptyhostmgr.host_enabled():
                self._host_gate = asyncio.Event()
            # 한 엔드포인트에는 서버가 **하나**다(pytmux-435). 이 자리에서 앞 주인을
            # 거둔다 — bind 는 어차피 성공하므로(unix=임시 경로 후 `os.replace` ·
            # TCP=에페메럴 포트) 그 뒤에 부르면 앞엣것은 **도달 불가인 채 영생**한다.
            # ⛔ 내 토큰을 쓰기 **전**이다: 앞 주인은 물러나며 `owned_only` 정리로
            # 「내용이 내 토큰인 파일」을 지운다. 여기서 먼저 거두면 그가 지우는 것은
            # **자기 토큰**이고, 그 뒤 내가 쓴 것은 안 건드린다. 순서를 뒤집어도
            # 내용 대조 덕에 안전하지만, 이 순서가 「죽는 자의 파일은 죽는 자가
            # 치운다」로 읽혀 다음 사람이 덜 헷갈린다.
            cold_start = os.environ.pop("PYTMUX_COLD_START_NO_EVICT", None) == "1"
            generation = os.environ.pop("PYTMUX_START_GENERATION", None)
            async with ipc.server_start_lock(self.sock_path, cold=cold_start):
                if not cold_start and (ipc.cold_reserved(self.sock_path)
                                       or (generation is not None and generation !=
                                           str(ipc.cold_generation(self.sock_path)))):
                    return
                if cold_start:
                    if (ipc.read_server_pid(self.sock_path) is not None
                            or ipc.read_token(self.sock_path) is not None
                            or ptyhostmgr.read_host_pid(self.sock_path) is not None
                            or ptyhostmgr._read_host_token(self.sock_path) is not None
                            or await asyncio.to_thread(ipc.probe, self.sock_path)):
                        raise RuntimeError("cold start endpoint acquired another server")
                elif getattr(self, "_evict_stale_owner", False):
                    self._evicted_owner = self._evict_previous_owner()
                try:
                    if ipc.IS_WINDOWS:
                        await asyncio.to_thread(ipc.write_token, self.sock_path, self.auth_token)
                    else:
                        ipc.write_token(self.sock_path, self.auth_token)
                except OSError:
                    if cold_start:
                        raise
                    self._log_error("write_token")
                # OS 별 listen 분기(Unix=AF_UNIX, Windows=TCP 루프백+포트파일)는 ipc 가 담당.
                # 확정 엔드포인트(TCP 면 실제 포트)를 패널 셸 $PYTMUX 에 게시한다.
                if cold_start:
                    server, self.resolved_endpoint = await ipc.start_server(
                        self.sock_path, self.handle_client, replace_stale=False)
                else:
                    server, self.resolved_endpoint = await ipc.start_server(
                        self.sock_path, self.handle_client)
                # bind 가 선 뒤에 pid 를 게시한다(다음 주인이 나를 찾는 주소).
                self._publish_server_pid()
                if not ipc.is_tcp(self.sock_path):
                    with contextlib.suppress(OSError):
                        self._sock_ino = os.stat(self.sock_path).st_ino
            # 그리고 부탁받은 앞 주인이 정말 죽는지는 **여기서부터** 지켜본다 —
            # bind 앞에서 기다리면 attach 의 4.0초 예산을 넘긴다(그 사유는
            # `_finish_eviction` 머리말). 백그라운드라 첫 프레임을 안 막는다.
            if getattr(self, "_evict_pid", None):
                self._spawn(self._finish_eviction(), "finish_eviction")
            # host가 있으면 그 프로세스가 풀을 채운다. 연결 지연·나중 끊김에도
            # spawn과 respawn이 처음 로컬로 넘어가는 순간에만 서버 풀을 켠다.
            warm_local = getattr(self, "_prewarm_session", False) and pty_backend.IS_WINDOWS
            if warm_local:
                local_spawn = self._start_local_spawn

                def enable_local_pool():
                    self._start_local_spawn = local_spawn
                    with contextlib.suppress(Exception):
                        from . import conpty
                        conpty.enable_pool()

                def first_local_spawn(*args, **kwargs):
                    enable_local_pool()
                    return local_spawn(*args, **kwargs)

                self._start_local_spawn = first_local_spawn
            # Windows 세션유지 재시작 host 모드(옵션 C): 장수명 pty-host 에 연결한다.
            # 이미 떠 있으면(서버 재시작) 재연결, 없으면 detached 로 띄워 연결. 실패하면
            # None → spawn_pane 이 인프로세스 백엔드로 폴백(host 버그가 기동을 막지 않게).
            # restore/prewarm(아래)이 spawn_pane 을 부르므로 그 **이전**에 연결한다.
            if ptyhostmgr.host_enabled():
                self._pty_host = await ptyhostmgr.ensure_connected(
                    self.loop, self.sock_path)
                if self._pty_host is None:
                    # 사유를 싣는다(pytmux-514) — 종전 기록은 라벨과 `NoneType: None` 뿐이었다.
                    self._log_error(
                        "ptyhost_connect",
                        ptyhostmgr.last_failure(self.sock_path) or "reason unknown",
                        exc=False)
                else:
                    # host 연결 끊김(크래시 등) 감지 → 재연결 시도(P6).
                    self._pty_host._on_lost = self._on_host_lost
                    self._pty_host.on_tree_closed = self._on_host_tree_closed  # pytmux-727
                    self._host_last_connect_ts = self.loop.time()
                    # 재시작 reattach 준비: host 가 살려 둔 패널 집합을 미리 조회한다
                    # (restore_resume_state 가 이 집합으로 생존 패널만 재바인딩).
                    try:
                        self._adopt_host_panes(
                            await self._pty_host.list_panes())
                    except Exception:
                        self._host_resume_alive = set()
            if warm_local and self._pty_host is None and self._start_local_spawn is first_local_spawn:
                enable_local_pool()
            # host 연결 시도가 끝났다(붙었든 폴백이든) — 붙잡아 둔 연결을 풀어 준다. 그들은
            # 다음 루프 차례에 돈다: 아래 복원·선생성은 await 없이 이어지므로 그보다 늦다.
            self._open_host_gate()
            # 작업 보존 재시작(re-exec) 후: 상속된 PTY 를 채택해 셸을 살린 채 복원.
            # 성공 시 상태 파일을 지워(다음 평범한 재시작이 stale 채택을 안 하게).
            resumed = False
            rp = self._resume_path
            if self.running and rp and os.path.exists(rp) and not self.sessions:
                resumed = self.restore_resume_state(rp)
                try:
                    os.unlink(rp)
                except OSError:
                    pass
            # 재부팅/재시작 후: 저장된 레이아웃이 있으면 구조 복원(셸은 새로 시작)
            if self.running and not resumed and os.path.exists(self.layout_path) \
                    and not self.sessions:
                self.restore_layout()
            # §1.7 Stage 3: re-exec 복원이 보관한 원격 링크 spec 재연결(비동기).
            if resumed:
                self.remote_restore_links()
            # 탭만 먼저 세우고 주입은 비동기로 보낸다(pytmux-974).
            if self.running and restore is not None:
                await restore.start(resumed)
            self._open_resume_gate()
            # 콜드 스타트 최적화: 첫 패널 ConPTY spawn(~190ms, Windows: OpenConsole
            # 호스트+셸 프로세스 2개 생성)을 클라이언트의 textual import 대기(~550ms)와
            # 겹친다. listen 직후·클라 접속 전에 기본 세션을 선제 생성해 첫 패널 셸을
            # 미리 띄워 두면, 클라가 import 를 마치고 attach 할 때 패널이 이미 준비돼
            # 있어 spawn 비용이 import 뒤로 숨는다(종전엔 handle_client 안
            # get_or_create_session 에서 attach 핸드셰이크 후 직렬 spawn). 크기는 기본
            # (80x24)으로 만들고, attach 시 _send_full→_layout_msg 가 클라 실제 크기로
            # 리사이즈한다(_session_size). 재시작/레이아웃 복원으로 이미 세션이 있으면
            # 건너뛴다. 프로덕션 데몬(run_server)에서만 — 테스트는 빈 상태를 기대.
            if self.running and getattr(self, "_prewarm_session", False) and not self.sessions:
                try:
                    self.ensure_default_session(80, 24)
                except Exception:
                    self._log_error("prewarm_session")
            # 복원/선생성이 끝난 뒤, host 에만 남아 있고 이 서버의 어떤 패널도 참조하지
            # 않는 패널(=죽은 서버가 남긴 고아 셸)을 회수한다(R5).
            if self.running:
                self._prune_unknown_host_panes()
            self._flush_task = flush = asyncio.create_task(self._flush_loop())
            flush.add_done_callback(self._on_flush_done)
            autoname = asyncio.create_task(self._autorename_loop())
            # (그림자 /usage 주기 루프 `_usage_loop` 는 pytmux-880 에서 걷었다 — 사용량은
            #  claude 기능의 `usage_api_loop`(OAuth API)가 `server_background` 안에서 갱신한다.)
            liveness = asyncio.create_task(self._liveness_loop())
            issue_liveness = asyncio.create_task(self.issue_registrations.run())
            # 게시 파일 지키기(pytmux-543): 토큰·pid 파일은 /tmp 의 일반 파일이라 OS 정리
            # 작업(macOS tmp_cleaner 3일)에 지워진다 — 지워지면 다음 attach 가 이 서버를
            # 「좀비」로 보고 교체해 탭들이 고아가 된다. 엔드포인트를 쥔 동안 지킨다.
            keeper = asyncio.create_task(self._endpoint_keeper_loop())
            # 플러그인 소유 장기 작업(주기·의미는 플러그인이 안다 — 토큰 동기화 워커
            # 등). 코어는 태스크 하나를 띄우고 종료 시 취소하는 것만 한다.
            background = asyncio.create_task(featurecalls_life.server_background(self))
            # 코드 버전(p4 CL) 캡처를 listen **이후** 백그라운드로 미룬다 — __init__
            # 에서 동기로 부르면 `p4 changes` 왕복(~수백 ms)이 클라 접속 임계경로에
            # 올라 콜드 기동이 느려졌다(server.__init__ 주석 참조). executor 로 돌려
            # 이벤트 루프를 막지 않고, 끝나면 self._code_version 을 갱신한다.
            self._spawn(self._capture_version(), "capture_version")
            async with server:
                try:
                    await server.serve_forever()
                except asyncio.CancelledError:
                    pass
            # flush 는 예외로 죽으면 `_on_flush_done` 이 새 태스크로 다시 세운다 — 지금 도는 것을 거둔다.
            flush = getattr(self, "_flush_task", None) or flush
            loops = (flush, autoname, liveness, issue_liveness, keeper)
            for t in loops:
                t.cancel()
            background.cancel()
            # ☠ 취소를 **청하고 끝내지 않고 거둔다**(pytmux-838 · CI ubuntu 3.11 「서버 루프가
            # 살아남았다: ['ServerIOMixin._flush_loop']」). `cancel()` 은 청할 뿐이라 serve 가
            # 먼저 끝나고 루프는 몇 바퀴 뒤에 죽는다 — 3.11 의 `wait_for` 는 안쪽 태스크의 취소를
            # 따로 기다려(`_cancel_and_wait`) 그 몇 바퀴가 더 길다. 그 사이 «serve 가 끝났다» 를
            # 본 쪽(같은 루프에서 서버를 다시 띄우는 시험 · pytmux-453)은 앞 서버의 루프를 이고
            # 간다. 시한을 거는 것은 못 거두는 형상이 있어도 종료가 매달리지 않게다(그때는 종전과
            # 같다). `background`(기능 곁 작업 — OAuth 사용량 API 루프)는 종전처럼 취소만 청하고
            # 여기서 기다리지 않는다(종전 사유였던 토큰 동기화 스레드 한 바퀴는 pytmux-883 에서 걷었다).
            await asyncio.wait(loops, timeout=_LOOP_REAP_TIMEOUT)
        finally:
            # 기동이 중간에 실패해도 붙잡힌 연결을 풀어 준다(그들은 running 을 보고 끊는다).
            self._open_resume_gate()
            self._open_host_gate()
            self._remove_signal_handlers(signals)
            if restore is not None:
                await asyncio.gather(*restore.cancel(), return_exceptions=True)

    def _open_resume_gate(self) -> None:
        """pytmux-663 게이트를 연다(없거나 이미 열렸으면 무동작)."""
        gate = getattr(self, "_resume_gate", None)
        if gate is not None:
            gate.set()

    def _open_host_gate(self) -> None:
        """콜드 기동 host 연결 게이트를 연다(없거나 이미 열렸으면 무동작)."""
        gate = getattr(self, "_host_gate", None)
        if gate is not None:
            gate.set()

    async def _wait_host_gate(self) -> bool:
        """host 연결 창이면 끝날 때까지(상한 `HOST_GATE_TIMEOUT`) 기다린다. 계속해도 되면 True.

        ⛔ 이 창에 hello 를 처리하면 `spawn_pane` 이 `_pty_host is None` 을 보고 첫 패널을
        **in-process** 로 띄운다. 그 서버는 곧 host 에 붙으므로 재시작은 host 경로로 가는데,
        그 패널은 host_pane_id 가 없어 후속 서버가 다시 못 붙고(`_build_resume_node` 가 조용히
        건너뛴다) 앞 서버와 함께 셸이 죽는다 — 사용자는 새 셸 하나를 받는다."""
        gate = getattr(self, "_host_gate", None)
        if gate is None or gate.is_set():
            return True
        try:
            await asyncio.wait_for(gate.wait(), HOST_GATE_TIMEOUT)
        except asyncio.TimeoutError:
            # 종전 동작(in-process 폴백)으로 간다 — 이 기동의 첫 패널은 재시작을 못 견딘다.
            self._log_error("host_gate_timeout",
                            f"pty-host not connected within {HOST_GATE_TIMEOUT:g}s;"
                            " this attach spawns in-process", exc=False)
        return self.running

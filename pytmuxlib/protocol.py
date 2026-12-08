"""공통: 상수 · 프로토콜 프레이밍 · 색/시각 헬퍼.

소켓 경로/엔드포인트 결정은 pytmuxlib.ipc 로 일원화됐다(구 default_socket_path
함수는 ipc.default_endpoint 로 대체되어 제거됨 — docs/internal/WINDOWS_PORT.md §6-4)."""
from __future__ import annotations

import asyncio
import json
import os
import struct
# fcntl/termios 는 POSIX 전용이라 모듈 최상단에서 import 하면 Windows 에서 이 모듈
# (그리고 이를 끌어오는 model/server 전체)이 깨진다. 실제로 쓰는 곳은 set_winsize
# 하나뿐이므로 함수 안에서 지연 import 한다 → Windows 에서도 protocol 이 import 된다.
# (PTY 크기 조절의 정식 위치는 pytmuxlib.pty_backend.PtyProcess.set_winsize 이며,
#  서버 리팩터가 끝나면 이 함수는 그쪽으로 흡수된다 — docs/internal/WINDOWS_PORT.md §6-1.)


MIN_W = 3       # 패널 최소 폭(열) — 테두리(좌/우) + 내용 1칸
MIN_H = 3       # 패널 최소 높이(행) — 테두리(상/하) + 내용 1칸
# 비정상·악의 클라가 거대 치수(예: 99999×99999)를 보내 레이아웃/셀 계산 메모리를
# 부풀리는 자원 고갈(F6, docs/internal/SECURITY_REVIEW.md)을 막는 상한. 실 단말보다 충분히 크다.
MAX_W = 2000
MAX_H = 2000
FLUSH_HZ = 30   # 서버 화면 push 주기
# 입력 빠른 길(pytmux-782 S2): 키(`input` 프레임 · 마우스 제외)를 받은 패널에 이 창(초)
# 안에 출력이 오면 다음 30Hz 틱을 기다리지 않고 flush 를 당긴다 — 에코가 평균 16ms ·
# 최악 33ms 를 틱 대기로 버리던 것을 없앤다. 30Hz 틱은 하한 박자로 그대로 남는다.
ECHO_WINDOW = 0.15
# 당긴 flush 사이의 최소 간격(초). 자동 반복 키여도 flush 는 ≤~125Hz 이고, 에코가 두
# 읽기로 쪼개져 와도 같은 flush 에 묶인다(반쯤 쓴 줄이 한 프레임 보이는 것을 줄인다).
FAST_MIN_GAP = 0.008
# 동기화 출력(DEC private 2026, BSU/ESU) 중인 패널의 flush 를 미루는 최대 시간(초).
# 한 프레임(?2026h…?2026l)을 원자적으로 보내려 그 사이엔 송신을 미루되, 먹통 앱이
# ESU 를 안 보내 패널이 영구히 묶이지 않게 이 시간이 지나면 강제로 보낸다(≈30 flush).
# 값 선정: 이 타임아웃은 '마지막 바이트 이후 침묵'을 잰다(update_sync_output 가 활성
# 피드 중 _sync_since 를 갱신 — CL 61736). 바이트가 끊긴 침묵만 남으므로, 0.15s 는
# **시스템 부하 시** 오탐이 잦았다: 옆 패널의 캐패시티 벤치마크가 8코어를 포화시키면
# Claude 의 프레임 방출이 BSU 뒤·ESU 앞에서 0.15s 넘게 굶어(바이트 자체가 안 와
# 61736 리셋도 못 함) _flush_loop 가 반쪽 격자(새 상단행 위에 옛 하단행이 남은 겹침)를
# 강제 송신했다. 디퍼는 반쪽이 아니라 '직전 완성 프레임'을 계속 보여 주므로, 잘 짠 앱엔
# 창을 늘릴수록 오히려 안전하다(오탐↓). 진짜 먹통(BSU 후 영원히 무음)은 여전히 1s 안에
# 강제 해제된다. 회귀: test_sync_output_defer_times_out / _active_feed_does_not_time_out
# (둘 다 이 상수를 심볼로 참조 — 값 변경에 무영향).
SYNC_OUTPUT_MAX_DEFER = 1.0
# 한 동기화 프레임(BSU 이후)을 묶어 둘 수 있는 **총 시간**의 상한(초) — pytmux-668.
# 위 MAX_DEFER 는 '마지막 바이트 이후 침묵'만 재므로, ESU 가 안 온 채 바이트가 계속
# 흐르면(끝 마커를 잃었거나 앱이 BSU 만 반복) **화면 송신이 끝없이 미뤄졌다**. 사용자가
# 치는 키의 에코 바이트가 그 타이머를 되감아, 치는 동안은 글자도 커서도 안 보였다
# (격리 실측: 키→화면 중앙값 5.7초·최대 7.1초, 정상 47ms). 이 상한을 넘기면 그 프레임은
# 깨진 것으로 보고 다음 BSU 전이까지 평소처럼 보낸다. 값은 부하 중의 큰 프레임
# (test_sync_output_active_feed_does_not_time_out 가 2.1초까지 지킨다)보다 넉넉히 크게.
SYNC_OUTPUT_MAX_HOLD = 3.0
HISTORY = 10000 # 패널당 스크롤백 보관 행 수(history-limit 기본값 — 새 패널부터 옵션이 덮는다)
HISTORY_MIN = 100      # history-limit 하한
HISTORY_MAX = 100000   # history-limit 상한(메모리 안전선 — 패널당 행×열 셀을 파이썬 객체로 쥔다)


def clamp_history_limit(value) -> int:
    """history-limit 값을 [HISTORY_MIN, HISTORY_MAX] 로 접는다. None·숫자 아님·bool → 기본 HISTORY."""
    if value is None or isinstance(value, bool):
        return HISTORY
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return HISTORY
    return max(HISTORY_MIN, min(HISTORY_MAX, n))
# 대량 출력(빌드 로그·cat 등) 시 PTY 한 읽기(최대 64KB)를 이 크기 슬라이스로 쪼개
# pyte 에 먹이고 슬라이스마다 이벤트 루프에 양보한다(server._feed_drain). pyte feed 는
# 순수 파이썬이라 64KB 를 한 번에 먹이면 ~50ms 동안 루프가 막혀 입력·flush 가 지연된다.
# 8KB(≈6ms/슬라이스)면 폭주 중에도 입력·렌더가 부드럽게 끼어든다. 데이터 손실 없음
# (reader 를 잠깐 떼어 커널 PTY 백프레셔 유지 — docs/internal/HANDOFF.md §9 의 CL 참조).
FEED_SLICE = 8192

# 한 프레임 페이로드의 상한(64MiB). 길이프리픽스는 4바이트(최대 4GiB)라, 손상되거나
# 악의적인(또는 비-pytmux 클라가 붙어 보낸) 헤더 하나가 `readexactly(length)` 로
# 수 GiB 할당을 요구해 서버/클라를 즉시 OOM 시킬 수 있다. 정상 메시지(레이아웃·화면
# 델타·status)는 이보다 훨씬 작으므로 상한 초과 프레임은 연결 종료로 처리한다.
MAX_FRAME = 64 * 1024 * 1024

# 인증 **이전**(핸드셰이크) 프레임 상한 + 타임아웃. Windows 제어채널은 루프백 TCP 라
# 같은 머신 임의 로컬 사용자가 토큰 없이 connect() 할 수 있다. 인증 전 read_msg 가
# MAX_FRAME(64MiB)까지·타임아웃 없이 버퍼링하면, 비인가 사용자가 큰 길이만 광고하고
# 천천히 흘리거나(slowloris) 연결을 늘려 단일스레드 데몬 메모리/루프를 고갈시킬 수 있다.
# hello/list/control 첫 프레임은 수백 B 라 64KiB 로 충분하고, 타임아웃으로 지연 연결을
# 끊는다(보안검수 2026-07-03 M2). 인증 후 본 루프는 MAX_FRAME 을 그대로 쓴다.
HANDSHAKE_MAX_FRAME = 64 * 1024
HANDSHAKE_TIMEOUT = 10.0

# 클라↔서버 와이어 프로토콜 버전. 프레이밍·메시지 스키마가 비호환으로 바뀔 때 올린다.
# 첫 프레임(hello/list/control 등)에 클라가 실어 보내고, 서버가 불일치를 명확히 거절해
# 구·신 버전 혼용 시 조용한 오작동/JSON 깨짐 대신 명시적 실패가 되게 한다. 필드가 아예
# 없으면(구버전 클라) 호환으로 간주해 받아들인다(점진 롤아웃 — docs IMPROVEMENT §5.3).
PROTO_VERSION = 1

# ── 와이어의 `plugin_*` 이름은 **역사적 이름**이다(S19 · pytmux/pytmux-818 · 결정 D1) ──
# 플러그인 개념은 2026-12 에 걷혔다(`pytmux/plugin_removal_scenario_2026-12-06`) — 기능은
# 코어 패키지이고 직접 호출이다. 그래도 소켓에 실리는 아래 이름은 **그대로 둔다**:
#   서버→클라 메시지·칸   plugin_surface · plugin_screen · plugin_screen_close · plugin_cells ·
#                          plugin_native · plugin_triggers · plugin_badges · plugin_dim_panes ·
#                          plugin_reopen · status 의 plugins · disabled_plugins(빈 칸 유지)
#   클라→서버 액션        plugin_cmd · plugin_open · plugin_action · plugin_overlay ·
#                          plugin_overlay_action
#   능력 낱말(hello caps) plugin_surface · plugin_screen · plugin_badges · plugin_action
#   저장 형식 키          패널 스냅샷 plugin_state · opts.json 의 plugin_opts · disabled_plugins
# 까닭: 판이 섞인다 — 원격 페더레이션은 **판이 다른 서버끼리** 이 이름으로 말하고, 구판
# 클라(파이썬 · Rust GUI)도 이 이름으로 붙는다. 이름의 «plugin» 은 지금 «서버가 실어 주는
# 기능 표면/화면/셀» 을 뜻할 뿐이다.
# ⛔ **능력 협상 없이 개명하지 말 것** — 새 이름을 더하고 능력 낱말로 협상해 옛 이름을 N 판
# 병행하는 길(818 의 선택지 (나))이 아니면 혼합 판이 조용히 깨진다. 같은 주석이 Rust 쪽
# `client/crates/proto/src/message.rs` 머리말에 있다.

# 정본(파이썬 Textual) 클라가 hello 에 실어 광고하는 능력. 서버는 여기 있는 것만
# 보낸다 — 광고 안 한 프레임은 한 바이트도 안 온다(§10-13 계약).
#
# ⛔ **그리지도 파싱하지도 않을 것을 넣지 말 것.** 이 목록은 "받고 싶다"가 아니라
# "이미 쓰는 곳이 있다"는 선언이다.
#
# ★ **여기 있는 것이 전부가 아니다** — 기능 모듈이 기여한 능력이 여기에 합쳐져 hello 에
# 실린다(`clientfeatures.caps()` · 종전 `Registry.client_caps`). `blocks` 가 그렇게 붙는다: 그 목록은
# 최대 500개라 안 그리는 클라에게는 순 비용인데, 그리는 코드와 그 대역폭이 **한
# 패키지에 함께** 있어야 한쪽만 남지 않는다(pytmux-469).
#
# cwd — 패널 셸의 작업 디렉터리. 패널 글 안의 **상대경로를 푸는 기준**이다
#       (§10-21ⓧ2). 없으면 절대경로만 눌린다.
# clipboard — 패널 안 앱이 OSC 52 로 「이 글을 클립보드에 넣어라」 한 것. **OS
#       클립보드를 가진 쪽은 클라**라 서버는 base64 를 풀지 않고 그대로 넘긴다
#       (pytmux-420 ①). 광고 안 한 클라에는 한 바이트도 안 간다.
# alert — 알릴 일(pytmux-788): 패널 앱의 OSC 9 / OSC 777 notify 와 **보고 있는 탭**의
#       BEL(뒷탭 벨은 종전대로 status 의 `bell` 칸이 나른다). 정본 TUI 는 `desktop-notify`
#       가 켜져 있으면 그것을 바깥 단말에 BEL·OSC 로 되쓰고(`clientalert`), GUI 는 OS
#       알림으로 띄운다.
#
# ⛔ `img`(kitty 그래픽 배치 · pytmux-793 S2 · `serverio._append_img_frames`)는 **일부러 없다** —
#       이 클라는 픽셀을 못 그린다(허용 갈림 ⓑ). 광고하면 서버가 `a=q` 에 «지원» 으로 답해 앱이
#       그림을 보내고 아무도 안 그리는 유령 그림이 된다(설계 §3-9). Rust GUI 만 광고한다.
CLIENT_CAPS = ("cwd", "clipboard", "alert")


async def read_msg(reader: asyncio.StreamReader, max_frame: int = MAX_FRAME):
    """길이-프리픽스(4바이트 빅엔디언) + JSON 한 프레임을 읽는다. EOF·비정상 프레임이면
    None(호출부가 연결 종료로 처리). 길이는 max_frame 으로 상한(기본 MAX_FRAME; 인증 전
    핸드셰이크는 HANDSHAKE_MAX_FRAME 을 넘겨 더 작게), 페이로드가 깨졌거나 비-JSON 이어도
    예외 대신 None 을 돌려 리더 루프가 죽지 않게 한다."""
    try:
        header = await reader.readexactly(4)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    length = int.from_bytes(header, "big")
    if length > max_frame:
        return None                     # 무제한 길이 → OOM 방지(연결 종료 신호)
    try:
        payload = await reader.readexactly(length)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    try:
        # json.loads 는 bytes 를 직접 받아 내부에서 utf-8 디코드한다(중간 str 할당 제거).
        return json.loads(payload)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # 손상·비-JSON 프레임은 조용히 버림(리더 보호).
        #
        # RecursionError(F4, 보안검수 2026-07-17): 깊게 중첩된 **유효** JSON
        # (`[`×20000 + `]`×20000 = 40KB)은 json.loads 에서 RecursionError 를 내는데,
        # 이건 ValueError 가 아니라 종전 계약을 탈출했다 — 40KB 는 **인증 전** 상한
        # (HANDSHAKE_MAX_FRAME=64KiB) 안이라 Windows 루프백에선 무토큰으로 도달한다.
        # 실측: fd 누수도 서버 사망도 없었지만(handle_client 밖에서 asyncio 가 트랜스포트를
        # 정리), 연결마다 미처리 트레이스백이 찍혀 error.log 를 무인가로 부풀렸다.
        # 이 docstring 이 약속한 "예외 대신 None" 계약을 지킨다(fuzz_targets 도 그렇게 단언).
        return None


def frame_msg(obj) -> bytes:
    """obj 를 길이프리픽스 JSON 프레임 bytes 로(write/drain 없음). 여러 메시지를 모아
    한 번에 write+drain 하려는 배치 송신용(B4)."""
    data = json.dumps(obj).encode("utf-8")
    return len(data).to_bytes(4, "big") + data


async def write_msg(writer: asyncio.StreamWriter, obj) -> bool:
    # 연결이 이미 끊겼거나 아직 안 맺힌 경우 writer 가 None 일 수 있다(종료/재연결
    # 레이스). 그대로 .write 를 부르면 AttributeError 가 ConnectionError/RuntimeError
    # catch 를 빠져나가 awaited 안 된 백그라운드 태스크가 터진다 → None 가드로 흡수.
    if writer is None:
        return False
    # 프레임 만들기는 **try 밖**이다 — 여기서 나는 오류(직렬화 불가 객체 등)는 진짜
    # 결함이라 아래 백스톱이 삼키면 안 된다.
    data = frame_msg(obj)
    try:
        writer.write(data)
        await writer.drain()
        return True
    except (ConnectionError, RuntimeError, AssertionError, AttributeError):
        # AssertionError: 같은 writer 에 두 코루틴이 동시 drain 하면 CPython
        # FlowControlMixin._drain_helper 가 assert 로 터진다(-O 에선 영구 hang).
        # 서버측은 _send_to/_flush_to_client 가 write_lock 으로 직렬화해 원천봉쇄하지만,
        # 여기서도 흡수해 무감시 태스크(flush 루프 등)가 죽지 않게 백스톱을 둔다.
        #
        # AttributeError: **writer 는 None 이 아닌데 그 «전송»이 이미 닫힌** 창이다
        # (pytmux-453 에서 실측). `transport.close()` 는 `_closing` 만 세우고 실제
        # `_sock = None` 은 다음 루프 턴의 `_call_connection_lost` 가 한다 — 그 사이의
        # write 는 `_SelectorSocketTransport.write` 안에서 `self._sock.send(data)` 로
        # 내려가 `'NoneType' object has no attribute 'send'` 가 된다. 위의 None 가드가
        # 겨눈 것과 **같은 부류의 종료 레이스**인데 한 겹 안쪽이라 안 잡혔다.
        # 값: 클라 하나가 떨어질 때 서버가 남은 클라에게 `_send_full` 을 다시 보내는데
        # (`handle_client` 의 finally), 둘이 거의 동시에 떨어지면 그 자리에서 이 예외가
        # 나고 서버는 그것을 `send_full(teardown)` 트레이스백으로 error.log 에 적었다 —
        # **정상적인 끊김이 「조용한 서버 크래시」로 기록되던 자리다.**
        return False


async def write_frames(writer: asyncio.StreamWriter, frames) -> bool:
    """이미 프레이밍된 bytes 들을 한 번에 write 하고 drain 1회(B4). flush 한 프레임에서
    한 클라로 갈 여러 screen+status 를 모아 보낼 때 await/drain 왕복을 줄인다."""
    if not frames:
        return True
    if writer is None:                  # write_msg 와 동일한 None 가드(종료 레이스)
        return False
    try:
        writer.write(b"".join(frames))
        await writer.drain()
        return True
    except (ConnectionError, RuntimeError, AssertionError, AttributeError):
        return False               # write_msg 와 동일 백스톱(그 머리말의 두 사유)


def clamp_dim(val, lo: int, hi: int, default: int) -> int:
    """클라가 보낸 치수(cols/rows) 필드를 [lo, hi] 로 자른다(F6). 정수로 못 바꾸면
    default — 음수/거대값/타입혼동으로 인한 자원 고갈·예외를 한곳에서 막는다."""
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def pack_winsize(rows: int, cols: int, xpix: int = 0, ypix: int = 0) -> bytes:
    """``struct winsize`` 바이트(rows, cols, xpixel, ypixel). 픽셀 칸은 셀 픽셀 크기를 아는
    클라가 있을 때만 0 이 아니다(pytmux-793 S2 — 그림 앱이 ``TIOCGWINSZ`` 로 셀 크기를 잰다).
    칸이 unsigned short 라 넘치는 값은 자른다."""
    def u16(n: int, lo: int) -> int:
        return max(lo, min(0xFFFF, int(n)))
    return struct.pack("HHHH", u16(rows, 1), u16(cols, 1), u16(xpix, 0), u16(ypix, 0))


def set_winsize(fd: int, rows: int, cols: int, xpix: int = 0, ypix: int = 0) -> None:
    import fcntl       # POSIX 전용 — Windows import 를 막기 위해 함수 안에서 import
    import termios
    fcntl.ioctl(fd, termios.TIOCSWINSZ, pack_winsize(rows, cols, xpix, ypix))


def conv_color(c):
    """pyte 색 이름 → Rich 색 토큰. 알 수 없으면 None(=기본색)."""
    if not c or c == "default":
        return None
    if c == "brown":
        return "yellow"
    if len(c) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in c):
        return "#" + c
    if c.startswith("bright"):
        return "bright_" + c[6:]
    return c


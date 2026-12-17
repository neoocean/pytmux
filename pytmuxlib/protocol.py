"""공통: 상수 · 프로토콜 프레이밍 · 색/시각 헬퍼.

소켓 경로/엔드포인트 결정은 pytmuxlib.ipc 로 일원화됐다(구 default_socket_path
함수는 ipc.default_endpoint 로 대체되어 제거됨 — docs/internal/WINDOWS_PORT.md §6-4)."""
from __future__ import annotations

import json
import os
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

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
# history-limit 상한(메모리 안전선). 스크롤백 행은 글자열 + 스타일 런(`nativescreen.PackedRow`)으로
# 담겨 실측 행당 약 0.2~1 KB 이고(pytmux-894 ① · 10만 행 plain 209 B · 촘촘한 SGR 987 B), 패널당
# 바이트 한도가 «행 한도 × `nativescreen.HISTORY_ROW_BUDGET`(1536 B)» 라 상한에서도 한 패널이
# 약 150 MB 를 못 넘는다(넘으면 옛 행부터 버린다 · ③). 종전 주석의 «행×열 셀을 파이썬 객체로
# 쥔다»(행당 약 3 KB)는 그 전의 꼴이다.
HISTORY_MAX = 100000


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
#       그림을 보내고 아무도 안 그리는 유령 그림이 된다(설계 §3-9). Rust GUI 는 늘 광고한다.
#       정본 TUI 는 **호스트 단말이 kitty 그래픽을 알 때만** hello 에서 덧붙인다(pytmux-892 ·
#       `clientgfx.host_supports` · `clientconn._hello_msg`) — 그때는 그림이 호스트에 실제로 선다.
CLIENT_CAPS = ("cwd", "clipboard", "alert")

# ── 서버 능력 광고(server_caps · pytmux/pytmux-865) — 위 `CLIENT_CAPS` 의 **반대 방향** ──
# 클라 → 서버 광고(hello `caps`)는 있었지만 서버 → 클라는 없었다. 그런데 `servercmd._CMD_TABLE`
# 에 없는 action 은 서버가 **조용히 버린다** — 새 클라가 새 action(계획: 한/영 자동 전환의
# `ime-fix` · Claude 프롬프트 직접 편집 `prompt_edit`)을 옛 서버에 보내면 사용자의 키(예: Space)가
# 소리 없이 사라진다. 그래서 서버가 «내가 아는 것» 을 한 번 알린다:
#
#   {"t": "server_caps", "actions": [...], "caps": [...]}
#
#   · 언제   hello 를 받은 **직후, 다른 어떤 프레임보다 먼저** 한 번(`serverio.server_caps_msg`).
#            연결당 한 번이다 — status 처럼 매 full 마다 싣지 않는다(목록이 2KB 쯤이라).
#   · actions  서버가 받는 action 이름 전부 = `_CMD_TABLE` ∪ `_handle_cmd` 가 표 앞에서 직접 받는
#            것(`serverio._DIRECT_ACTIONS`). **손으로 적지 않는다** — 표에서 뽑는다. 그래서 새
#            action 을 표에 더하면 광고에 저절로 실린다.
#   · caps   action 이 아닌 능력 낱말 — `prompt_edit`(pytmux-853) · `ime-fix-check-left` 등
#            아래 `SERVER_CAPS` 가 정본이다.
#            action 이름과 **한 이름공간**이다(겹치지 않게 시험이 잰다).
#
# 클라는 이 둘을 합친 집합 하나로 `server_knows(이름)` 한 가지만 묻는다(정본
# `clientconn.server_knows` · Rust `proto::SessionState::server_knows`).
#
# ⛔ **없으면 «옛 서버 — 새것은 하나도 모른다»** 다. 이 프레임을 안 보내는 옛 서버에서
# `server_knows` 는 모든 이름에 False 다 — 새 조작은 거기서 **새 action 을 보내지 말고 종전
# 거동**(예: 키를 그대로 패널로)을 해야 한다. 옛 클라는 모르는 `t` 를 버린다(정본 `_dispatch` →
# 기능 훅 → 아무도 안 집음 · Rust `ServerMessage::Unknown`) — 그래서 PROTO_VERSION 범프가 필요 없다.
#
# ⛔ **연결의 첫 프레임일 때만 믿는다.** 그 연결이 hello 를 보낸 그 서버의 것이라는 보증이 그
# 자리뿐이다 — 판이 옛 중간 서버(페더레이션)는 상류의 이 프레임을 모르는 `t` 로 보고 보는
# 클라에게 그대로 흘릴 수 있는데(`serverremote._relay_frame_ok` 는 미지 t 를 통과시킨다), 그걸
# 받아들이면 로컬 서버의 능력이 상류의 것으로 바뀐다. 새 서버는 상류의 것을 흡수만 하고
# 안 흘린다(`serverremote._remote_reader` → `RemoteLink.server_caps`).
# 재접속(hello 를 새로 보낸 연결)마다 들은 것을 버리고 다시 듣는다 — 재시작한 서버는 다른 판일 수 있다.
#
# ── 원격 보기의 실효 능력(`view_lacks` · pytmux/pytmux-875) ──
# 원격 탭을 보는 동안 일부 action 은 로컬 서버가 상류로 **중계**한다(`serverremote._REMOTE_RELAY_ACTIONS`).
# 로컬 서버는 그 action 을 알아도 상류가 옛 판이면 모를 수 있다 — 그래서 로컬 서버가 중계 전에
# 상류의 광고(`RemoteLink.server_caps`)로 가르고(`serverremote.upstream_knows`), 모르면 중계하지
# 않고 알림(`rnotice.relay_unknown`)으로 답한다(조용히 버리지 않는다).
# 클라가 그 사실을 **미리** 알 수 있게 서버는 원격 보기 클라의 status 에
#
#   "view_lacks": ["<이름>", ...]        # 이 보기에서 상류가 모르는 action·능력(없으면 칸 없음)
#
# 를 싣는다. 광고(`server_caps`)를 다시 보내지 않는 까닭: 광고는 «첫 프레임일 때만 믿는다» 가
# 보안 규칙이라 연결 도중의 재광고는 그 규칙과 부딪친다. 그래서 광고는 «이 서버가 받는 것»,
# `view_lacks` 는 «그중 지금 보기에서 빠진 것» 으로 나눴다.
#   · 클라는 **탭 목록(`windows`)이 실린 status** 마다 이 칸으로 통째로 갈아 끼운다(칸 없음 = 비움).
#     `windows` 없는 조각 status(예: `issue_focus` 의 GUI 포커스)는 건드리지 않는다.
#   · `server_knows(이름)` = 광고에 있고 **그리고** `view_lacks` 에 없다.
#   · 이 칸은 조언이다 — 권위는 서버의 판정(중계 거절 + 알림)이다. 칸을 늦게 받아도 키는
#     사라지지 않고 알림이 뜬다.
#   · 옛 서버는 이 칸을 안 싣는다(= 빈 목록 = 종전과 같다) · 옛 클라는 모르는 status 칸을
#     무시한다 — PROTO_VERSION 범프 불요.
#   · 캐스케이드(A→B→C): B 가 A 의 링크에 실어 보낸 `view_lacks` 를 A 가 자기 판정과 합친다.
#   · 칸 이름의 값 정본은 아래 스펙(`view_lacks_field`) → `VIEW_LACKS_FIELD`.

# 손 몫(`caps` 와 표 앞 직접 action)의 값 정본은 언어 중립 스펙 `pytmuxlib/spec/server_caps.json` 이다
# (pytmux-779 결 — GUI 픽스처 생성기가 정본 import 없이 같은 값을 읽는다).
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "spec", "server_caps.json"),
          encoding="utf-8") as _fh:
    _SERVER_CAPS_SPEC = json.load(_fh)
SERVER_CAPS: tuple = tuple(_SERVER_CAPS_SPEC["caps"])
# `serverio._handle_cmd` 가 `_CMD_TABLE` 을 보기 **전에** 직접 받고 돌아가는 action(페더레이션
# 진입/해제 · 원격 새 탭). 표에 줄이 없으므로 광고에 따로 더한다(`serverio.server_caps_msg`).
SERVER_DIRECT_ACTIONS: tuple = tuple(_SERVER_CAPS_SPEC["direct_actions"])
# 위 «원격 보기의 실효 능력» 칸 이름 — 값 정본은 같은 스펙이다(GUI 픽스처가 같은 값을 읽는다).
VIEW_LACKS_FIELD = _SERVER_CAPS_SPEC["view_lacks_field"]

# ── 한/영 교정 `ime-fix`(pytmux/pytmux-867 · 위 광고로 확인한 뒤에만 쓰는 첫 새 action) ──
# 클라가 스페이스 시점에 판정(`ime.autoswitch.judge`)이 `교정`이면, 스페이스를 `input` 으로 보내는
# 대신 명령 하나를 보낸다. 서버가 화면의 에코를 대조하고 게이트를 본 뒤 한 번에 쓴다:
#
#   클라 → {"t":"cmd","action":"ime-fix","pane":<id>,"expect":"dkssud","replace":"안녕",
#           "then":" ","wait_ms":150,["fallback":<str>],["id":<int|str>],["check_left":<bool>],["check_prompt":<bool>]}
#   서버 → 패널: 통과 = BS×len(expect) + replace + then  /  거절 = fallback(없으면 then)
#   서버 → 요청 클라: {"t":"ime_fix","ok":bool,"why":<낱말>,"pane":<id>,["id":…]}   (언제나 한 번)
#
#   · 사용자의 키(스페이스)는 **어느 갈래에서든 정확히 한 번** 간다 — 클라는 그것을 따로 보내지
#     않는다. 거절 갈래의 결과는 «기능이 없을 때 그 키를 `input` 으로 보낸 것» 과 바이트 단위로 같다.
#   · 응답 방식 HANDLED — full 재동기 없음. 에코를 기다리는 동안(최대 wait_ms, 상한 500) 이 클라의
#     뒤따르는 프레임은 줄을 선다(읽기 루프가 핸들러를 await 한다).
#   · `check_left: true` 면 화면에서 `expect` 의 왼쪽도 대조한다. `server_knows("ime-fix-check-left")` 로
#     지원을 확인한다. check_prompt 는 Claude 이외 패널에서 프롬프트 끝을 요구한다.
#     ime-fix-check-prompt 로 지원을 확인한다. 두 능력 모두 원격 view_lacks 및 중계 게이트에 반영한다.
#   · why 어휘·게이트 순서·되돌리기(`fallback` = 백스페이스)의 정본 = `pytmuxlib/ime/fix.py` 머리말.
#   · 원격(페더레이션) 보기(pytmux-961): 로컬 서버는 이 명령을 상류로 **통째로 중계**하고 에코 대조는
#     상류 서버가 자기 패널로 한다 — 회신은 `_req_token` 으로 요청 클라에게만 돌아온다. 상류가 모르면
#     (광고에 없음) 그 보기의 `view_lacks` 에 실려 클라가 애초에 안 보내고, 늦게 와도 로컬 서버가
#     `why:"remote"` 로 거절하며 `fallback` 을 평소 입력처럼 상류로 한 번 보낸다(I3).
#
# ⛔ **옛 서버 폴백**: `server_knows("ime-fix")` 가 False(광고가 없거나 표에 없다)면 이 명령을 보내지
# 않고 스페이스를 평소 `input` 으로 보낸다 — 옛 서버는 모르는 action 을 조용히 버려 스페이스가
# 사라진다(I3 위반). 회신 `ime_fix` 를 모르는 옛 클라는 그 `t` 를 버린다(PROTO_VERSION 범프 없음).

# 클라가 받아들이는 광고 낱말 수의 상한 — 정상 서버는 action 백수십 개다. 상대가 보낸 큰 목록을
# 통째로 들고 있지 않기 위한 것(hello `caps` 의 `_MAX_CAPS` 와 같은 부류).
SERVER_CAPS_MAX = 4096


def parse_server_caps(msg) -> frozenset:
    """`server_caps` 프레임 → 서버가 아는 이름의 집합(actions ∪ caps).

    상대가 준 값이라 모양을 믿지 않는다: 목록이 아니면 빈 것, 문자열이 아닌 항목은 버리고,
    `SERVER_CAPS_MAX` 를 넘는 꼬리는 자른다. 예외를 내지 않는다(리더 보호)."""
    if not isinstance(msg, dict):
        return frozenset()
    out = set()
    for key in ("actions", "caps"):
        items = msg.get(key)
        if not isinstance(items, list):
            continue
        for item in items[:SERVER_CAPS_MAX]:
            if isinstance(item, str):
                out.add(item)
    return frozenset(out)


def server_caps_known(caps, name) -> bool:
    """`server_knows` 의 판정 한 줄 — `caps` 가 None(= 이 연결에서 광고를 못 들음 = 옛 서버)
    이면 무엇이든 False 다."""
    return caps is not None and name in caps


def parse_view_lacks(msg) -> frozenset:
    """status 의 `view_lacks` 칸 → 이름 집합(pytmux-875). 모양을 믿지 않는다 — 목록이 아니면 빈 것,
    문자열이 아닌 항목은 버리고, `SERVER_CAPS_MAX` 를 넘는 꼬리는 자른다. 예외를 내지 않는다."""
    items = msg.get(VIEW_LACKS_FIELD) if isinstance(msg, dict) else None
    if not isinstance(items, list):
        return frozenset()
    return frozenset(i for i in items[:SERVER_CAPS_MAX] if isinstance(i, str))


def server_view_knows(caps, view_lacks, name) -> bool:
    """`server_knows` 의 판정 — 광고에 있고(`server_caps_known`) 지금 보기에서 빠지지 않았다."""
    return server_caps_known(caps, name) and name not in (view_lacks or ())


async def read_msg(reader: asyncio.StreamReader, max_frame: int = MAX_FRAME):
    """길이-프리픽스(4바이트 빅엔디언) + JSON 한 프레임을 읽는다. EOF·비정상 프레임이면
    None(호출부가 연결 종료로 처리). 길이는 max_frame 으로 상한(기본 MAX_FRAME; 인증 전
    핸드셰이크는 HANDSHAKE_MAX_FRAME 을 넘겨 더 작게), 페이로드가 깨졌거나 비-JSON 이어도
    예외 대신 None 을 돌려 리더 루프가 죽지 않게 한다."""
    import asyncio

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


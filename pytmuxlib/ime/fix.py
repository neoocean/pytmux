"""한/영 자동 전환 M1(서버) — `ime-fix` 명령의 실행부(pytmux-867).

설계 SSOT 는 트래커 문서(한/영 자동 전환 — 스페이스 시점 교정 시나리오) §4 불변식 · §6 교정 실행 ·
§12.4 실행 골든 X1~X12 다. **판정은 클라**(낱말 버퍼 + `autoswitch.judge`), **실행은 서버**다 —
화면 모델의 정본이 서버이고, `alt_active`·termios·다른 클라 입력은 서버만 알며, 단일 asyncio
루프라 «대조 → 쓰기» 가 원자적이다(그 사이에 `await` 가 없다 — `serve` 의 마지막 판정과 쓰기).

# 와이어 계약(정본 = 이 docstring + `protocol.py` «한/영 교정 `ime-fix`»)

요청(클라 → 서버, 명령표 `servercmd._CMD_TABLE["ime-fix"]` · 응답 방식 `HANDLED`)::

    {"t":"cmd","action":"ime-fix","pane":<id>,"expect":"dkssud","replace":"안녕",
     "then":" ","wait_ms":150,"fallback":<선택>,"id":<선택>,"check_left":<선택 bool>,"check_prompt":<선택 bool>}

회신(요청 클라에게만, 언제나 정확히 한 번)::

    {"t":"ime_fix","ok":<bool>,"why":<WHY 낱말>,"pane":<id>,"id":<요청의 id — 있었을 때만>}

서버가 패널에 보내는 바이트(`input` 프레임과 같은 길 — `serverio._handle_input`):

- 통과(`ok:true`, `why:"ok"`) → ``BS × len(expect) + replace + then`` 을 **한 번의 쓰기**로.
- 거절(`ok:false`) → ``fallback`` 만(없으면 ``then`` — 스페이스 교정에서는 둘이 같다). 요청이
  엉망이어도(`why:"bad"`) 그것은 간다.

★ **I3 — 사용자가 누른 키는 어느 갈래에서든 정확히 한 번 간다.** 교정에서 그 키는 `then`
(= `fallback`)이다: 통과면 교정 뒤에 한 번, 거절이면 그것만 한 번. 그래서 클라는 이 명령을 보낼 때
사용자의 경계 키를 **따로 보내지 않는다**(`then` 에 싣는다). 그 키는 **경계 글자 하나**다 — 스페이스
또는 문장부호 `. , ? !`(pytmux-960 · `autoswitch.BOUNDARY`). 서버는 `then` 을 검사하지 않으므로
(`then_of`) 경계가 넓어져도 여기는 바뀌지 않는다.

되돌리기(§10.1 · 골든 X9·X10)도 같은 명령이다 — `expect` = 교정 글 + 스페이스, `replace` = 원문,
`then` = 스페이스, **`fallback` = 백스페이스 바이트**. 통과면 ``BS × len(expect) + 원문 + " "``
(= 교정이 없었던 화면), 거절이면 사용자가 누른 Backspace 하나가 평소대로 간다. ⚠ `fallback` 칸은
시나리오의 «대조가 실패하면 평소 Backspace 로 떨어진다» 를 지키려고 더했다(`then` 하나로는 거절
갈래가 스페이스를 보내게 된다) — 잠정 계약(pytmux-867 · 사람 확인 전).

★ **입력 줄 세우기** — 서버의 읽기 루프는 명령 핸들러를 `await` 한다. 그러니 이 명령이 에코를
기다리는 동안(최대 `wait_ms`) **이 클라의 뒤따르는 프레임은 소켓에 남아** 교정분 뒤에 처리된다
(골든 X8 — 순서가 안 뒤집힌다). 다른 클라의 입력은 막지 않는다(대신 G9 가 교정을 거절시킨다).

⛔ **옛 서버**(`server_caps` 에 `ime-fix` 가 없거나 광고 자체가 없다)에는 이 명령을 보내지 않는다 —
옛 서버는 모르는 action 을 조용히 버려 `then`(스페이스)이 사라진다. 그때 클라는 스페이스를
평소 `input` 으로 보낸다(교정 없음). 판정 = `server_knows("ime-fix")`(정본 `clientconn` · Rust
`SessionState::server_knows`). 두 화면 검사 필드는 각각 대응하는 서버 능력이 있을 때 보낸다.
서버는 `expect` 앞에 공백이나 기호가 있거나 하드 줄 처음일 때만 허용한다.

# 게이트(`WHY` — 거절 사유 낱말, 이 순서로 본다)

``bad``     요청 모양이 틀렸다(`expect` 비었음·공백뿐·제어 문자·결합 문자·너무 김 · `replace` 같은 검사).
``remote``  G11 — 요청 클라가 원격(페더레이션) 화면을 보는데 **상류가 이 명령을 못 받는다**(광고에
            `ime-fix` 가 없는 옛 판 · 링크 유실). 거절 바이트는 평소 입력처럼 상류로 간다(`refuse`).
            상류가 알면 로컬 서버는 판정하지 않고 명령을 통째로 상류로 중계한다 — 에코 대조는
            **상류 서버가 자기 패널로** 하고 회신은 `_req_token` 으로 요청 클라에게만 돌아온다
            (§13 Q4 결정 · pytmux-961 · 갈래 = `serverio._handle_cmd`).
``popup``   팝업 패널이다(낱말 버퍼 대상이 아니다 — §6.3 G5 와 같은 결).
``pane``    그 id 의 패널이 활성 창에 없다. 거절 바이트는 평소 입력과 같은 자리(활성 패널)로 간다.
``content`` 콘텐츠 패널이다(PTY 가 없다 — G10).
``dead``    PTY 가 없다(G10).
``sync``    G8 — 입력 동기화(`synchronize-panes`) 창이다.
``alt``     G2 — 대체 화면(전체화면 앱). 허용 스위치는 `ALT_SCREEN_ALLOWED`(§13 Q2 · 기본 거절).
            ★ 단 **Claude 패널은 대체 화면이어도 통과한다**(pytmux-963 · 사용자 결정 ⓐ) — 전체화면
            Claude(`tui: fullscreen`)의 프롬프트는 줄 편집기라 vim 의 노멀 모드 같은 «키가 명령이
            되는» 상태가 없고, 지키는 일은 에코 대조가 그대로 한다. 판정 값은 `pane._claude`
            (= status `panes_claude[].claude` — 클라 `ime-autoswitch claude` 게이트와 같은 값).
``other``   G9 — 직전 `OTHER_CLIENT_MS` 안에 **다른 클라**의 키 입력이 그 패널에 갔다.
``noecho``  G3 — PTY 가 정규 모드(ICANON)인데 ECHO 가 꺼졌다 = 비밀번호 프롬프트(POSIX).
``erase``   정규 모드인데 지우기 문자(VERASE)가 우리 BS 와 다르다 — 지우기가 지우기가 아니다(POSIX).
``iutf8``   정규 모드인데 IUTF8 이 꺼졌고 `expect` 에 ASCII 밖 글자가 있다 — 커널이 BS 하나에 한
            바이트만 지워 한글이 깨진다(한글 → 영문 방향 · 골든 X11). 영문 → 한글은 안전하다(POSIX).
``echo``    에코 대조 실패 — 커서 바로 왼쪽 글이 `expect` 가 아니다(`wait_ms` 까지 기다린 뒤).
``wrap``    G7 — 낱말이 줄바꿈에 걸렸거나 `check_left` 의 앞 경계가 소프트 랩 줄 처음이다.
``tail``    G6 — 커서 자리부터 줄 끝 사이에 **흐리지 않은** 글자가 있다(줄 중간 편집).
            흐린 글자(dim · 회색 — fish/zsh 자동 제안)와 상자 그림 글자(U+2500–U+259F — 입력 상자
            테두리 `│`)는 글로 치지 않는다.

``left``    `check_left` 를 요청했고 `expect` 앞에 낱말 문자가 있다.
``prompt``  프롬프트 끝 문자가 없거나 Claude 패널이다.

통과는 ``ok`` 하나다.

⚠ **G3 를 «ECHO 꺼짐» 으로 읽으면 안 된다.** readline·zsh·fish·PSReadLine·vim·Claude Code(Ink)는
전부 원시 모드에서 ECHO 와 ICANON 을 **둘 다 끄고** 제 손으로 에코한다 — 「ECHO 꺼짐 = 차단」 이면
이 기능이 겨냥한 모든 줄편집기에서 꺼진다. 비밀번호(`read -s`·`sudo`·`ssh` 의 getpass)는
**정규 모드를 유지한 채** ECHO 만 끈다. 그래서 판정은 ``ICANON and not ECHO`` 다.

⚠ **termios 를 못 읽으면 에코 대조에만 기댄다** — Windows ConPTY(termios 가 없다)와 POSIX 의 pty-host
모드(`PYTMUX_PTY_HOST=1` · 서버가 master fd 를 안 쥔다)가 그렇다. 비밀번호는 에코가 없어 어차피
대조가 실패한다.

# 무게

표준 라이브러리만 쓴다(`ime/__init__.py` 머리말의 제약 — 서버 인터프리터도 이 패키지를 읽는다).
`termios` 는 POSIX 에서만, 부를 때 읽는다.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import unicodedata
from typing import NamedTuple, Optional

ACTION = "ime-fix"
REPLY = "ime_fix"

#: 에코를 기다리는 기본 상한(ms) — ssh 왕복을 위한 것. 넘으면 거절 바이트(스페이스)만 간다(§6.5).
WAIT_DEFAULT_MS = 150
#: 클라가 준 `wait_ms` 의 상한(ms). 기다리는 동안 **그 클라의 입력 전체가 멈춘다**(줄 세우기) —
#: 큰 값이 사용자의 타이핑을 얼리지 않게 자른다. ⚠ 잠정값(사람 결정 전 · pytmux-863).
WAIT_MAX_MS = 500
#: 에코를 다시 보는 간격(s). 출력은 `serverpty._ingest_slice` 가 루프 위에서 먹이므로 짧게 깨어 본다.
POLL_S = 0.01
#: G9 — 다른 클라의 키 입력이 이 시간(ms) 안에 그 패널에 갔으면 교정하지 않는다.
#: ⚠ 잠정값 — 「안 고친다」 쪽으로 넉넉히 잡았다(pytmux-863).
OTHER_CLIENT_MS = 2000
#: `expect`·`replace` 의 글자 수 상한 — 판정의 낱말 상한(64 · `autoswitch`) + 되돌리기의 스페이스에
#: 여유를 둔 위생 상한이다.
MAX_TEXT = 128
#: §13 Q2 — 대체 화면(vim 입력 모드 등)에서도 고칠 것인가. ⚠ 잠정 = 아니다(노멀 모드와 못 가린다).
ALT_SCREEN_ALLOWED = False

WHY = ("ok", "bad", "remote", "popup", "pane", "content", "dead", "sync", "alt", "other",
       "noecho", "erase", "iutf8", "echo", "wrap", "tail", "left", "prompt")


def _load_bs() -> bytes:
    """백스페이스 키가 평소 내는 바이트 — 키→바이트 표(`spec/key_bytes.json`)의 그 줄을 그대로 쓴다
    (§6.4 «여기서 0x7f 를 새로 박지 않는다»). 정본 클라 `clientutil.SPECIAL` 과 같은 원천이다."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "spec", "key_bytes.json")
    with open(path, encoding="utf-8") as fh:
        return bytes(json.load(fh)["keys"]["backspace"])


BS: bytes = _load_bs()


class Request(NamedTuple):
    pane: int
    expect: str
    replace: str
    then: str
    fallback: str               # 거절 갈래에서 보낼 것(없으면 `then`)
    wait_ms: int
    check_left: bool = False
    check_prompt: bool = False


class TtyModes(NamedTuple):
    """패널 PTY 의 줄 규율 상태(POSIX termios 에서 읽은 것). 못 읽으면 `tty_modes` 가 None."""
    canon: bool                 # ICANON — 커널이 줄을 편집한다(정규 모드)
    echo: bool                  # ECHO
    iutf8: Optional[bool]       # IUTF8(None = 이 플랫폼에 그 비트가 없다 → 모른다)
    verase: Optional[bytes]     # VERASE 한 바이트(None = 모른다)


def _clean(text) -> Optional[str]:
    """`expect`·`replace` 검사 — 문자열이고 · 상한 안이고 · 제어/결합 문자가 없어야 한다."""
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        return None
    for ch in text:
        o = ord(ch)
        if o < 0x20 or 0x7F <= o < 0xA0 or unicodedata.combining(ch):
            return None
    return text


def _int(v, default: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return default


def then_of(msg) -> str:
    """`then` — 문자열이 아니면 빈 것. **검사하지 않는다**: 이것은 사용자가 친 키(스페이스)이고,
    어느 갈래에서든 그대로 패널에 가야 한다(I3). 클라가 `input` 으로 보낼 수 있는 것과 같은 권한이다."""
    then = msg.get("then") if isinstance(msg, dict) else None
    return then if isinstance(then, str) else ""


def fallback_of(msg) -> str:
    """거절 갈래의 바이트 — `fallback` 이 문자열이면 그것, 아니면 `then`. 검사하지 않는다(`then_of`)."""
    fb = msg.get("fallback") if isinstance(msg, dict) else None
    return fb if isinstance(fb, str) else then_of(msg)


def parse(msg) -> tuple[Optional[Request], Optional[str]]:
    """요청 프레임 → (Request, None) 또는 (None, "bad")."""
    if not isinstance(msg, dict):
        return None, "bad"
    pane = msg.get("pane")
    if isinstance(pane, bool) or not isinstance(pane, int):
        return None, "bad"
    expect = _clean(msg.get("expect"))
    replace = msg.get("replace")
    replace = _clean("" if replace is None else replace)      # None = 안 실림 = 지우기만
    if expect is None or replace is None or not expect.strip():
        return None, "bad"
    wait = _int(msg.get("wait_ms"), WAIT_DEFAULT_MS)            # None·엉뚱한 값 = 기본
    wait = max(0, min(wait, WAIT_MAX_MS))
    check_left = msg.get("check_left", False)
    check_prompt = msg.get("check_prompt", False)
    if not isinstance(check_left, bool) or not isinstance(check_prompt, bool):
        return None, "bad"
    return Request(pane, expect, replace, then_of(msg), fallback_of(msg), wait, check_left, check_prompt), None


def fix_bytes(req: Request) -> bytes:
    """통과 갈래의 한 번의 쓰기 — ``BS × len(expect) + replace + then``(I4 — 그 이상은 없다)."""
    return BS * len(req.expect) + req.replace.encode("utf-8") + req.then.encode("utf-8")


# ── 화면 ────────────────────────────────────────────────────────────────────
def _is_frame(data: str) -> bool:
    """상자 그림·블록 글자(U+2500–U+259F) — 입력 상자의 테두리. 편집할 글이 아니다."""
    return len(data) == 1 and 0x2500 <= ord(data) <= 0x259F


def _gray_hex(fg: str) -> bool:
    """`rrggbb` 가 중간 밝기의 회색인가(256색 회색 계단·트루컬러 회색)."""
    if len(fg) != 6:
        return False
    try:
        r, g, b = int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16)
    except ValueError:
        return False
    return max(r, g, b) - min(r, g, b) <= 0x18 and 0x30 <= (r + g + b) // 3 <= 0xB8


def is_faint(cell) -> bool:
    """흐린 글자인가 — 자동 제안(fish·zsh-autosuggestions `fg=8` · Claude 의 회색 제안)."""
    if getattr(cell, "dim", False):
        return True
    fg = getattr(cell, "fg", "default") or "default"
    return fg in ("brightblack", "black") or _gray_hex(fg)


def _line(screen, y):
    """`y` 행 — 없는 행을 조회해도 버퍼에 행을 만들지 않는다(`Pane.preview_rows` 와 같은 규칙)."""
    get = getattr(screen.buffer, "get", None)
    line = get(y) if get is not None else screen.buffer[y]
    return line


def _cell_data(line, x) -> str:
    if line is None:
        return " "
    data = line[x].data
    return data


def check_screen(screen, expect: str, *, check_left: bool = False, check_prompt: bool = False,
                 prewrap: bool = False) -> Optional[str]:
    """에코 대조 + G7(줄바꿈) + G6(꼬리) — 통과면 None, 아니면 WHY 낱말.

    커서 바로 왼쪽의 칸들을 오른쪽에서 왼쪽으로 읽어 `expect` 의 글자 수만큼 모은다. 넓은 글자의
    뒤칸(`data == ""`)은 건너뛴다(앞칸이 그 글자다). 커서가 줄 끝을 넘겨 대기 중이면(`x == columns`)
    마지막 칸부터 읽는다. `check_left` 면 그 낱말의 앞 경계도 확인한다."""
    cols = screen.columns
    cy = screen.cursor.y
    cx = max(0, min(screen.cursor.x, cols))
    line = _line(screen, cy)
    need = len(expect)
    got = []
    n = 0
    x = cx - 1
    while n < need:
        if x < 0:
            # 커서 줄 안에 다 안 들어간다. 앞 줄이 소프트 랩이면 낱말이 줄바꿈에 걸린 것이다.
            prev = _line(screen, cy - 1) if cy > 0 else None
            return "wrap" if getattr(prev, "wrapped", False) else "echo"
        data = _cell_data(line, x)
        x -= 1
        if data == "":
            continue
        got.append(data)
        n += len(data)
    if "".join(reversed(got)) != expect:
        return "echo"
    for tail_x in range(cx, cols):
        cell = line[tail_x] if line is not None else None
        if cell is None:
            break
        data = cell.data
        if data in ("", " ") or _is_frame(data) or is_faint(cell):
            continue
        return "tail"
    if check_prompt:
        while x >= 0 and _cell_data(line, x) in (" ", ""):
            x -= 1
        if x < 0 or _cell_data(line, x) not in (">", "$", "#", "%"):
            return "prompt"
    if check_left:
        while x >= 0 and _cell_data(line, x) == "":
            x -= 1
        if x >= 0:
            left = _cell_data(line, x)
            if any(c.isalnum() or c == "_" or unicodedata.category(c).startswith("M")
                   for c in left):
                return "left"
        else:
            if cy > 0:
                prev = _line(screen, cy - 1)
            else:
                history = getattr(screen, "history", None)
                prev = history.top[-1] if history is not None and history.top else None
            # ConPTY may wrap before the emulator sees the text. A full previous row
            # can then be a continuation even without the emulator's wrapped flag.
            if getattr(prev, "wrapped", False) or (prewrap and _cell_data(prev, cols - 1) != " "):
                return "wrap"
    return None


# ── termios(POSIX) ──────────────────────────────────────────────────────────
def tty_modes(pane) -> Optional[TtyModes]:
    """패널 PTY 의 줄 규율 상태 — master fd 에 `tcgetattr`. 못 읽으면 None.

    Linux 의 pty master 에 대한 TCGETS 는 **짝 slave 의 termios** 를 돌려준다(커널 `tty_mode_ioctl`
    의 `tty->link`) — BSD/macOS 는 두 쪽이 한 tty 구조를 나눠 쓴다. Windows(ConPTY)와 pty-host
    모드(master_fd = -1)는 None 이다."""
    fd = getattr(pane, "master_fd", -1)
    if not isinstance(fd, int) or isinstance(fd, bool) or fd < 0:
        return None
    try:
        import termios
    except ImportError:
        return None
    try:
        iflag, _o, _c, lflag, _i, _s, cc = termios.tcgetattr(fd)
    except (OSError, ValueError, termios.error):
        return None
    iutf8_bit = getattr(termios, "IUTF8", None)
    verase = None
    try:
        v = cc[termios.VERASE]
        verase = v if isinstance(v, bytes) else bytes([v])
    except (IndexError, TypeError, ValueError, AttributeError):
        verase = None
    return TtyModes(canon=bool(lflag & termios.ICANON), echo=bool(lflag & termios.ECHO),
                    iutf8=None if iutf8_bit is None else bool(iflag & iutf8_bit),
                    verase=verase)


def tty_gate(modes: Optional[TtyModes], expect: str) -> Optional[str]:
    """G3 · 지우기 문자 · IUTF8 — 통과면 None. 원시 모드(줄편집기가 제 손으로 에코)는 여기서 안 막는다."""
    if modes is None or not modes.canon:
        return None
    if not modes.echo:
        return "noecho"
    if modes.verase is not None and modes.verase != BS:
        return "erase"
    if modes.iutf8 is not True and any(ord(ch) > 0x7F for ch in expect):
        return "iutf8"
    return None


# ── 서버 ────────────────────────────────────────────────────────────────────
def _find(srv, client, sess, req: Request):
    """(pane, None) 또는 (None, why) — 패널 갈래의 게이트(G11 · 팝업 · 없음 · 콘텐츠 · 죽음)."""
    if getattr(client, "remote_view", None):
        return None, "remote"
    popup = getattr(sess, "popup", None) if sess is not None else None
    if popup and popup.get("pane") is not None and popup["pane"].id == req.pane:
        return None, "popup"
    win = sess.active_window if sess is not None else None
    pane = win.pane_by_id(req.pane) if win is not None else None
    if pane is None:
        return None, "pane"
    if getattr(pane, "content", None) is not None:
        return None, "content"
    if getattr(pane, "pty", None) is None:
        return None, "dead"
    if win.sync:
        return None, "sync"
    return pane, None


def _alt_ok_for_claude(pane) -> bool:
    """대체 화면이지만 Claude 패널이라 통과시키나(pytmux-963). 모르면 False(종전대로 거절)."""
    return bool(getattr(pane, "_claude", None))


def judge(srv, client, sess, req: Request, now: float) -> Optional[str]:
    """한 번의 판정 — 통과면 None, 아니면 WHY 낱말. 상태를 바꾸지 않는다."""
    pane, why = _find(srv, client, sess, req)
    if why is not None:
        return why
    if req.check_prompt and getattr(pane, "_claude", None):
        return "prompt"
    if pane.alt_active and not ALT_SCREEN_ALLOWED and not _alt_ok_for_claude(pane):
        return "alt"
    # G9 의 재료 — `serverio._handle_input` 이 키 입력(마우스 아님)을 쓸 때 `_input_at`(시각)과
    # `_input_by`(id(client))를 함께 찍는다.
    by = getattr(pane, "_input_by", None)
    if (by is not None and by != id(client)
            and now - getattr(pane, "_input_at", -1.0) <= OTHER_CLIENT_MS / 1000.0):
        return "other"
    why = tty_gate(tty_modes(pane), req.expect)
    if why is not None:
        return why
    return check_screen(pane.screen, req.expect, check_left=req.check_left, check_prompt=req.check_prompt,
                        prewrap=getattr(pane, "_prewrap_heuristic", False))


async def feed(srv, client, pane_id, data: bytes) -> None:
    """`data` 를 **이 클라가 `input` 프레임으로 보낸 것과 똑같이** 처리한다 — 읽기 루프의 `input`
    갈래(원격 보기면 상류로 · 아니면 `_handle_input` → 크기 재미러링)를 그대로 따른다. 그래서 `then`
    만 가는 거절 갈래의 결과는 «기능이 없을 때 스페이스를 친 것» 과 바이트 단위로 같다."""
    if not data:
        return
    frame = {"t": "input", "pane": pane_id, "data": base64.b64encode(data).decode("ascii")}
    if getattr(client, "remote_view", None) and srv.remote_relay(client, frame):
        return
    client.last_active = time.monotonic()
    srv._handle_input(client, frame)
    await srv._remirror_if_size_changed(client.session)
    if getattr(client, "cell_px", None) is not None:
        srv._apply_cell_px(client.session)


async def serve(srv, client, sess, msg) -> tuple[bool, str]:
    """`ime-fix` 한 건 — 판정(필요하면 에코를 기다림) → 한 번의 쓰기 → 회신. (ok, why) 를 돌려준다."""
    req, why = parse(msg)
    pane_id = msg.get("pane") if isinstance(msg, dict) else None
    if req is not None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + req.wait_ms / 1000.0
        while True:
            why = judge(srv, client, sess, req, time.monotonic())
            # 에코 대조 실패만 기다린다 — 다른 사유는 기다려도 안 바뀌거나(게이트) 바뀌면 안 된다.
            if why != "echo" or loop.time() >= deadline:
                break
            await asyncio.sleep(min(POLL_S, max(0.0, deadline - loop.time())))
    ok = why is None
    if ok:
        why = "ok"
        data = fix_bytes(req)
    else:
        data = fallback_of(msg).encode("utf-8")
    # ⛔ 마지막 판정과 쓰기 사이에 await 가 없다 — `feed` 의 첫 await 전까지가 `_handle_input`
    # (쓰기)이다. 대조 뒤에 다른 입력이 끼어들 틈이 없다(단일 스레드 루프).
    await feed(srv, client, pane_id if req is None else req.pane, data)
    await srv._send_to(client, reply_of(msg, ok, why))
    return ok, why


def reply_of(msg, ok: bool, why: str) -> dict:
    """회신 한 프레임. 하류 서버가 중계한 요청이면(`_req_token` — 정수 `id(client)`) 그 표식을 되돌려
    하류의 `_remote_reader` 가 요청한 클라 하나에만 넘기게 한다(pytmux-961 · `request_content` 와 같은 규칙)."""
    pane_id = msg.get("pane") if isinstance(msg, dict) else None
    reply = {"t": REPLY, "ok": ok, "why": why, "pane": pane_id}
    rid = msg.get("id") if isinstance(msg, dict) else None
    if isinstance(rid, (int, str)) and not isinstance(rid, bool) and len(str(rid)) <= 64:
        reply["id"] = rid
    tok = msg.get("_req_token") if isinstance(msg, dict) else None
    if type(tok) is int:
        reply["_req_token"] = tok
    return reply


async def refuse(srv, client, msg, why: str) -> None:
    """판정 없이 거절한다 — 거절 바이트(`fallback`, 없으면 `then`)를 평소 입력처럼 보내고 회신 한 번.
    원격 보기인데 상류가 이 명령을 못 받을 때 쓴다(G11 · `serverio._handle_cmd`). I3 — 사용자의 키는
    여기서 정확히 한 번 간다."""
    pane_id = msg.get("pane") if isinstance(msg, dict) else None
    await feed(srv, client, pane_id, fallback_of(msg).encode("utf-8"))
    await srv._send_to(client, reply_of(msg, False, why))

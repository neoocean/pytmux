"""kitty 키보드 프로토콜 S2(pytmux-785) — 서버가 플래그를 layout 칸 `kbd` 로 알리고, 클라가 그
패널에 모호한 키를 `CSI u` 로 보낸다.

S1(서버 스택 · `test_kitty_kbd_stack.py`) 위에 얹는 것:
  ① 와이어 — layout 패널(·팝업) 항목의 `kbd` 칸(0 이면 칸 없음 = 옛 서버와 바이트 동일),
     바뀔 때만 다시 방송, 재시작 스냅샷 · 원격 릴레이에서 살아남음.
  ② 정본 인코더 — `clientutil.key_to_bytes(ev, kbd)` 가 kbd=0 이면 **종전과 바이트 동일**(대조군),
     kbd=1 이면 스펙 예와 같다. GUI 와의 칸별 대조는 Rust `key_bytes_conformance.rs`(격자 `kitty` 칸).
  ③ 클라 배선 — 정본이 키를 보낼 때 **그 패널의** `kbd` 를 읽는다(호출부 단언).
  ④ 죽은 앱이 남긴 플래그 회수(셸 프롬프트 복귀 = 레거시로).
  ⑤ 실 PTY 종단 — 패널 안 프로그램이 `CSI > 1 u` 를 내고 Shift+Enter 를 `ESC [ 13 ; 2 u` 로 받는다.
"""
import os
import sys
import tempfile

import harness  # noqa: F401
from harness import running_server
from run import skip
from textual import events

from pytmuxlib import clientutil
from pytmuxlib.clientutil import key_to_bytes


def _ev(key, ch=None):
    return events.Key(key, ch)


# ── ② 정본 인코더 ──────────────────────────────────────────────────────────────
async def test_encoder_flag_off_is_byte_identical():
    """대조군 — kbd=0 은 종전 `key_to_bytes` 그대로(키 표 전수 회귀 0)."""
    names = list(clientutil.SPECIAL) + [
        "ctrl+a", "alt+a", "ctrl+i", "ctrl+enter", "alt+enter", "shift+enter", "ctrl+backspace",
        "alt+backspace", "ctrl+slash", "alt+shift+a", "ctrl+shift+a", "a", "A", "space",
        "ctrl+space", "ctrl+up", "alt+f5", "shift+tab",
    ]
    for k in names:
        for ch in (None, "a"):
            ev = _ev(k, ch)
            assert key_to_bytes(ev, 0) == key_to_bytes(ev), k


async def test_encoder_disambiguates_per_spec():
    cases = {
        ("shift+enter", None): b"\x1b[13;2u",        # ★ 관문
        ("enter", "\r"): b"\r",                       # 수식 없는 Enter 는 레거시(스펙)
        ("tab", "\t"): b"\t",
        ("backspace", "\x7f"): b"\x7f",
        ("shift+tab", None): b"\x1b[9;2u",
        ("ctrl+enter", None): b"\x1b[13;5u",
        ("alt+backspace", None): b"\x1b[127;3u",
        ("ctrl+i", None): b"\x1b[105;5u",             # Ctrl+I ≠ Tab
        ("ctrl+a", "\x01"): b"\x1b[97;5u",            # 레거시 단말이 준 제어 문자도 이름에서
        ("alt+a", "a"): b"\x1b[97;3u",
        ("ctrl+shift+a", None): b"\x1b[97;6u",
        ("ctrl+space", None): b"\x1b[32;5u",
        ("shift+escape", None): b"\x1b[27u",          # «앱에 ESC» — Shift 를 뗀다
        ("a", "a"): b"a",                             # 글자는 그대로
        ("A", "A"): b"A",
        ("up", None): b"\x1b[A",                      # 화살표·F키는 레거시(이미 모호하지 않다)
        ("ctrl+up", None): b"\x1b[1;5A",
        ("f5", None): b"\x1b[15~",
    }
    for (k, ch), want in cases.items():
        assert key_to_bytes(_ev(k, ch), 1) == want, (k, key_to_bytes(_ev(k, ch), 1), want)
    # Textual 이 Alt+Backspace 를 `ctrl+w`(글자 없음)로 접는 자리 — kitty 에서도 Alt+Backspace 다.
    assert key_to_bytes(_ev("ctrl+w", None), 1) == b"\x1b[127;3u"
    assert key_to_bytes(_ev("ctrl+w", "\x17"), 1) == b"\x1b[119;5u"
    # 모르는 비트만(2·8 …) 켠 패널은 레거시 — 구현한 것은 비트 1 뿐이다.
    assert key_to_bytes(_ev("shift+enter", None), 0b10100) == b"\n"


# ── pytmux-893 · 대체 키(4) · xterm modifyOtherKeys 2 — 스펙에서 손으로 옮긴 표 ──────────────
# 출처: kitty «Report alternate keys»(`CSI 코드:Shift코드;N u` · Shift 가 수식에 있을 때만 · 이미
# 이스케이프로 가는 키에만) · xterm `input.c` ModifyOtherKeys case 2 · Ghostty `key_encode.zig` 시험값
# (`27;6;72~` Ctrl+Shift+H · `27;5;112~` Ctrl+P · `27;3;56~` Alt+8 · `27;3;27~` Alt+Esc ·
# `27;8;127~` Ctrl+Alt+Shift+Backspace). GUI 쪽 같은 표 = `base/src/keys_tests.rs`.
async def test_encoder_alternate_keys_flag4_per_spec():
    k5 = 0b101
    cases = {
        ("ctrl+shift+a", None): b"\x1b[97:65;6u",      # 단말이 Shift 를 수식으로 준다
        ("ctrl+A", None): b"\x1b[97:65;6u",            # 대문자로 준다
        ("alt+A", "A"): b"\x1b[97:65;4u",
        ("alt+a", "a"): b"\x1b[97;3u",                 # Shift 없음 = 짝 없음
        ("ctrl+shift+enter", None): b"\x1b[13;6u",     # 글자 아닌 키 = 짝 없음
        ("shift+enter", None): b"\x1b[13;2u",
        ("A", "A"): b"A",                              # 이스케이프로 안 가는 키는 그대로(4 는 형태만)
        ("shift+a", "A"): b"A",
        ("ctrl+shift+1", None): b"\x1b[49;6u",         # 구두점·숫자의 Shift 짝은 안 싣는다(배열 추측)
    }
    for (k, ch), want in cases.items():
        got = key_to_bytes(_ev(k, ch), k5)
        assert got == want, (k, got, want)
    # 1 없이 4 만 = 레거시(스펙: 4 는 이미 이스케이프로 가는 키의 형태만 바꾼다).
    assert key_to_bytes(_ev("ctrl+shift+a", None), 0b100) == key_to_bytes(_ev("ctrl+shift+a", None))
    # 4 없이 1 = 종전 바이트 그대로(회귀 0).
    assert key_to_bytes(_ev("ctrl+shift+a", None), 1) == b"\x1b[97;6u"


async def test_encoder_modify_other_keys_2_per_xterm_table():
    cases = {
        ("ctrl+shift+h", None): b"\x1b[27;6;72~",
        ("ctrl+p", "\x10"): b"\x1b[27;5;112~",         # 레거시 단말이 준 제어 문자도 이름에서
        ("alt+8", "8"): b"\x1b[27;3;56~",
        ("alt+escape", None): b"\x1b[27;3;27~",
        ("ctrl+alt+shift+backspace", None): b"\x1b[27;8;127~",
        ("alt+A", "A"): b"\x1b[27;4;65~",              # 대문자 = Shift 비트
        ("ctrl+space", None): b"\x1b[27;5;32~",
        ("shift+space", " "): b"\x1b[27;2;32~",        # Shift 만인데도 Space 는 수식형(xterm)
        ("shift+enter", None): b"\x1b[27;2;13~",
        ("ctrl+enter", None): b"\x1b[27;5;13~",
        ("shift+tab", None): b"\x1b[27;2;9~",
        ("alt+backspace", None): b"\x1b[27;3;127~",
        ("ctrl+w", None): b"\x1b[27;3;127~",           # Textual 이 Alt+Backspace 를 접은 이름
        ("ctrl+w", "\x17"): b"\x1b[27;5;119~",
        ("ctrl+backspace", None): b"\x08",             # Ctrl 단독 Backspace 는 레거시
        ("shift+escape", None): b"\x1b",               # «앱에 ESC» — Shift 를 뗀다
        ("shift+a", "A"): b"A",                        # Shift 만 + 글자 = 글자
        ("A", "A"): b"A",
        ("a", "a"): b"a",
        ("enter", "\r"): b"\r",
        ("escape", "\x1b"): b"\x1b",
        ("up", None): b"\x1b[A",
        ("ctrl+up", None): b"\x1b[1;5A",               # 커서·F키는 종전 xterm 형식
        ("alt+f5", None): b"\x1b[15;3~",
    }
    for (k, ch), want in cases.items():
        got = key_to_bytes(_ev(k, ch), 0, 2)
        assert got == want, (k, got, want)
    # kitty 플래그가 켜진 패널은 mok 를 안 본다(kitty 가 이긴다).
    assert key_to_bytes(_ev("ctrl+p", "\x10"), 1, 2) == b"\x1b[112;5u"
    # Ctrl+P는 레벨 1에서도 기존 제어 문자다.
    for mok in (0, 1):
        assert key_to_bytes(_ev("ctrl+p", "\x10"), 0, mok) == b"\x10"


async def test_parser_xtmodkeys_is_routed_and_never_painted():
    """`CSI ? 4 m`(XTQMODKEYS — vim 이 시작 때 묻는다)가 종전에 SGR 4 = **밑줄**로 새던 결함 ·
    XTMODKEYS 는 `kbd_hook` 의 `modkeys`/`modkeys_query` 로 간다(지금 `Pane` 은 그 op 를 버린다)."""
    from pytmuxlib.model import Pane
    from pytmuxlib.vtparse import VTTokenizer

    p = Pane(-1, -1, 20, 4, vt_parser="native")
    p.feed(b"\x1b[?4mX\x1b[>4;2mY\x1b[4mZ\x1b[?4;1mW")
    row = p.screen.buffer[0]
    assert [row[i].underscore for i in range(4)] == [False, False, True, True], \
        [(row[i].data, row[i].underscore) for i in range(4)]
    assert p.screen.display[0].startswith("XYZW")      # 글자로도 안 샌다

    seen = []
    tok = VTTokenizer(p.screen, kbd_hook=lambda op, args: seen.append((op, args)))
    tok.feed(b"\x1b[>4;2m\x1b[>4m\x1b[?4m\x1b[>4;0m\x1b[>1u\x1b[?m")
    assert seen == [("modkeys", [4, 2]), ("modkeys", [4]), ("modkeys_query", [4]),
                    ("modkeys", [4, 0]), ("push", [1])], seen


# ── ③ 클라 배선(호출부) ─────────────────────────────────────────────────────────
class _App:
    """`_input_target_kbd` 가 읽는 최소 앱(layout 만)."""
    from pytmuxlib.clientio import _InputMixin as _M  # noqa: N814
    _input_target_kbd = _M._input_target_kbd
    _input_target_mok = _M._input_target_mok          # pytmux-893
    _input_target_int = _M._input_target_int

    def __init__(self, layout):
        self.layout = layout


async def test_client_reads_kbd_of_the_input_target():
    lay = {"panes": [{"id": 1, "kbd": 1}, {"id": 2}], "active": 1}
    assert _App(lay)._input_target_kbd() == 1
    assert _App(dict(lay, active=2))._input_target_kbd() == 0        # 칸 없음 = 레거시
    assert _App(dict(lay, popup={"id": 9}))._input_target_kbd() == 0  # 팝업이 입력을 가져간다
    assert _App(dict(lay, popup={"id": 9, "kbd": 1}, active=2))._input_target_kbd() == 1
    assert _App({"panes": [{"id": 1, "kbd": "x"}], "active": 1})._input_target_kbd() == 0
    assert _App({"panes": [{"id": 1, "kbd": True}], "active": 1})._input_target_kbd() == 0


async def test_on_key_passes_the_pane_flag_to_the_encoder():
    """호출부 오라클 — `on_key` 가 `_input_target_kbd()` 를 인코더에 넘긴다(배선이 빠지면 운다)."""
    import inspect

    from pytmuxlib import clientio
    src = inspect.getsource(clientio)
    # pytmux-851: 키는 Claude 편집 키 번역(`src`)을 지나 인코더로 간다 — 플래그는 그대로 그 패널의 것.
    assert "key_to_bytes(src, self._input_target_kbd(), self._input_target_mok())" in src


async def test_client_reads_mok_of_the_input_target_and_mixed_versions():
    """pytmux-893 — layout 칸 `mok`. 혼합 버전 둘 다:
    · 옛 서버 ↔ 새 클라: 칸이 없다 → 0 → 종전 바이트(kbd 도 1 만 온다).
    · 새 서버 ↔ 옛 클라: 옛 클라는 `mok` 를 모르고 `kbd & 1` 만 본다 — 새 서버가 싣는 kbd=5 에서도
      옛 인코딩(대체 키 없는 `CSI 97;6u`)을 보낸다. 앱이 받는 것은 스펙의 «대체 키 생략» 꼴이라 깨지지 않는다."""
    lay = {"panes": [{"id": 1, "mok": 2}, {"id": 2, "kbd": 5}], "active": 1}
    assert _App(lay)._input_target_mok() == 2
    assert _App(dict(lay, active=2))._input_target_mok() == 0
    assert _App(dict(lay, popup={"id": 9, "mok": 2}, active=2))._input_target_mok() == 2
    assert _App({"panes": [{"id": 1, "mok": True}], "active": 1})._input_target_mok() == 0
    # 옛 서버 layout(칸 없음) → 새 클라는 종전 바이트
    old = {"panes": [{"id": 1, "kbd": 1}], "active": 1}
    app = _App(old)
    ev = _ev("ctrl+shift+a", None)
    assert key_to_bytes(ev, app._input_target_kbd(), app._input_target_mok()) == b"\x1b[97;6u"
    assert key_to_bytes(_ev("ctrl+p", "\x10"), 0, _App({"panes": [{"id": 1}], "active": 1})
                        ._input_target_mok()) == b"\x10"
    # 새 서버 ↔ 옛 클라(옛 인코더 = 비트 1 만 보는 `_kitty_key_bytes` 기본 인자 · mok 무시)
    assert clientutil._kitty_key_bytes({"ctrl", "shift"}, "a", None) == b"\x1b[97;6u"


# ── ① 와이어 ────────────────────────────────────────────────────────────────────
async def test_layout_carries_kbd_only_when_set_and_rebroadcasts_on_change():
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(40, 10)
        p = sess.active_window.active_pane
        pm = srv._layout_msg(sess)["panes"][0]
        assert "kbd" not in pm, pm                     # 꺼짐 = 칸 없음(옛 서버와 바이트 동일)
        sent = []
        orig = srv._broadcast_session
        srv._broadcast_session = lambda s, *a, **k: sent.append(s)
        try:
            srv._ingest_slice(p, b"\x1b[>1u")
            assert sent == [sess], "플래그가 켜졌는데 layout 을 다시 안 보냈다"
            assert srv._layout_msg(sess)["panes"][0].get("kbd") == 1
            srv._ingest_slice(p, b"hello")             # 안 바뀌면 다시 안 보낸다
            assert len(sent) == 1
            srv._ingest_slice(p, b"\x1b[?1049h")       # alt 화면 = 빈 스택 → 0
            assert len(sent) == 2 and "kbd" not in srv._layout_msg(sess)["panes"][0]
            srv._ingest_slice(p, b"\x1b[?1049l")       # 메인으로 돌아오면 다시 1
            assert len(sent) == 3 and srv._layout_msg(sess)["panes"][0].get("kbd") == 1
            srv._ingest_slice(p, b"\x1b[<u")
            assert len(sent) == 4 and "kbd" not in srv._layout_msg(sess)["panes"][0]
        finally:
            srv._broadcast_session = orig


async def test_layout_carries_mok_and_alternate_bit_and_rebroadcasts():
    """pytmux-893 — 서버가 대체 키(4)를 광고하고 modifyOtherKeys 2 를 layout 칸 `mok` 로 알린다."""
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(40, 10)
        p = sess.active_window.active_pane
        sent = []
        orig = srv._broadcast_session
        srv._broadcast_session = lambda s, *a, **k: sent.append(s)
        try:
            srv._ingest_slice(p, b"\x1b[>5u")
            assert srv._layout_msg(sess)["panes"][0].get("kbd") == 5 and len(sent) == 1
            srv._ingest_slice(p, b"\x1b[<u\x1b[>4;2m")      # 같은 슬라이스에서 kbd 0 · mok 2
            pm = srv._layout_msg(sess)["panes"][0]
            assert "kbd" not in pm and pm.get("mok") == 2 and len(sent) == 2
            srv._ingest_slice(p, b"hello")                 # 안 바뀌면 다시 안 보낸다
            assert len(sent) == 2
            srv._ingest_slice(p, b"\x1b[>4;1m")
            assert len(sent) == 3 and srv._layout_msg(sess)["panes"][0]["mok"] == 1
            srv._ingest_slice(p, b"\x1b[>4;0m")
            assert len(sent) == 4 and "mok" not in srv._layout_msg(sess)["panes"][0]
        finally:
            srv._broadcast_session = orig


async def test_popup_layout_carries_kbd():
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(40, 10)
        p = sess.active_window.active_pane
        sess.popup = {"pane": p, "title": "t"}
        try:
            assert "kbd" not in srv._popup_layout(sess, 40, 10)
            p.feed(b"\x1b[>1u")
            assert srv._popup_layout(sess, 40, 10).get("kbd") == 1
            assert "mok" not in srv._popup_layout(sess, 40, 10)
            p.feed(b"\x1b[>4;2m")
            assert srv._popup_layout(sess, 40, 10).get("mok") == 2
        finally:
            sess.popup = None


async def test_kbd_survives_restart_snapshot():
    """세션유지 재시작 — 스택이 스냅샷에 실려(S1) 새 서버의 첫 layout 에 다시 `kbd` 가 선다."""
    from pytmuxlib.model import Pane
    p = Pane(-1, -1, 20, 6, vt_parser="native")
    p.feed(b"\x1b[>1u")
    q = Pane(-1, -1, 20, 6, vt_parser="native")
    q.import_state(p.export_state())
    from pytmuxlib.serverpty import ServerPtyMixin
    msg = {}
    ServerPtyMixin._put_kbd(msg, q)
    assert msg == {"kbd": 1} and q._kbd_sent == 1
    p.feed(b"\x1b[>4;2m")
    q.import_state(p.export_state())
    msg = {}
    ServerPtyMixin._put_kbd(msg, q)
    assert msg == {"kbd": 1, "mok": 2} and q._mok_sent == 2


async def test_remote_relay_keeps_kbd():
    """원격 페더레이션 — 상류 layout 의 패널 칸은 그대로 중계된다(`content` 만 거른다)."""
    from pytmuxlib.serverremote import _sanitize_layout_content
    msg = {"t": "layout", "panes": [{"id": 1, "kbd": 1, "content": {"kind": "x"}},
                                    {"id": 2, "kbd": 5, "mok": 2}]}
    out = _sanitize_layout_content(msg)
    assert [p.get("kbd") for p in out["panes"]] == [1, 5]
    assert out["panes"][1].get("mok") == 2


# ── ④ 죽은 앱이 남긴 플래그 ─────────────────────────────────────────────────────
async def test_stale_kbd_is_reaped_when_the_shell_is_back():
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(40, 10)
        p = sess.active_window.active_pane
        fg = {"pgid": 4242}
        with harness.patched(type(srv), _pane_fg_pgid=lambda self, pane: fg["pgid"]), \
                harness.patched(sys.modules["pytmuxlib.serverpty"].pty_backend, IS_WINDOWS=False):
            p.child_pid = 1000
            srv._ingest_slice(p, b"\x1b[>1u")
            assert p.kbd_flags == 1 and p._kbd_owner_pgid == 4242
            assert srv._reap_stale_kbd(p) is False       # 그 앱이 아직 전경
            fg["pgid"] = 1000                             # 셸 프롬프트 복귀
            srv._sweep_stale_kbd()
            assert p.kbd_flags == 0 and p.kbd_main == []
            assert "kbd" not in srv._layout_msg(sess)["panes"][0]
            # modifyOtherKeys 만 남긴 채 죽은 앱도 같은 규칙으로 걷는다(pytmux-893).
            fg["pgid"] = 5151
            srv._ingest_slice(p, b"\x1b[>4;2m")
            assert p.mok == 2 and p._kbd_owner_pgid == 5151
            assert srv._reap_stale_kbd(p) is False
            fg["pgid"] = 1000
            srv._sweep_stale_kbd()
            assert p.mok == 0 and "mok" not in srv._layout_msg(sess)["panes"][0]


async def test_sweep_is_wired_into_the_periodic_loop():
    """호출부 오라클 — 2초 루프가 회수를 부른다(지우면 운다)."""
    import inspect

    from pytmuxlib import servertree
    assert "self._sweep_stale_kbd()" in inspect.getsource(servertree)


# ── ⑤ 실 PTY 종단 ──────────────────────────────────────────────────────────────
_DUMP = r'''
import os, sys, time
out = open(sys.argv[1], "ab", buffering=0)
if os.name == "nt":
    import ctypes
    k = ctypes.windll.kernel32
    k.SetConsoleMode(k.GetStdHandle(-10), 0x200)   # ENABLE_VIRTUAL_TERMINAL_INPUT 만(줄·에코 끔)
else:
    import tty
    tty.setraw(0)
sys.stdout.write("\x1b[>1u"); sys.stdout.flush()
out.write(b"READY\n")
end = time.time() + 15
while time.time() < end:
    data = os.read(0, 64)
    if not data:
        break
    out.write(data.hex().encode() + b"\n")
    if b"q" in data:
        break
sys.stdout.write("\x1b[<u"); sys.stdout.flush()
'''


async def _wait(cond, timeout):
    return await harness.wait_for(cond, timeout=timeout)


# pytmux-893: Claude Code 가 실제로 내는 둘(`CSI > 5 u` · `CSI > 4 ; 2 m`)을 청하는 앱. `P` 를 받으면 kitty 만
# 내리고(→ modifyOtherKeys 만 남는다) `q` 면 둘 다 내리고 끝난다. 질의 둘(`?u` · `?4m`)의 답도 stdin 으로 온다.
_DUMP_893 = r"""
import os, sys, time
out = open(sys.argv[1], "ab", buffering=0)
if os.name == "nt":
    import ctypes
    k = ctypes.windll.kernel32
    k.SetConsoleMode(k.GetStdHandle(-10), 0x200)
else:
    import tty
    tty.setraw(0)
sys.stdout.write("\x1b[>5u\x1b[>4;2m\x1b[?u\x1b[?4m"); sys.stdout.flush()
out.write(b"READY\n")
end = time.time() + 20
while time.time() < end:
    data = os.read(0, 64)
    if not data:
        break
    out.write(data.hex().encode() + b"\n")
    if b"P" in data:
        sys.stdout.write("\x1b[<u"); sys.stdout.flush()
    if b"q" in data:
        break
sys.stdout.write("\x1b[<u\x1b[>4;0m"); sys.stdout.flush()
"""


async def test_real_pty_app_receives_shift_enter_as_csi_u():
    """관문 — 패널 안 프로그램이 `CSI > 1 u` 를 내면 서버가 그 패널에 `kbd` 를 세우고, 정본
    인코더가 Shift+Enter 를 `ESC[13;2u` 로 내며, 그 바이트가 **프로그램의 stdin 에 그대로** 닿는다."""
    d = tempfile.mkdtemp(prefix="pytmux-kbd-")
    script, out = os.path.join(d, "dump.py"), os.path.join(d, "in.txt")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_DUMP)
    enter = "\r" if os.name == "nt" else "\n"
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        # 셸이 떠서 무언가를 그렸을 때까지(프롬프트) — 고정 대기 대신 조건 대기.
        await _wait(lambda: p._fed_bytes > 0, 20)
        p.pty.write(f'"{sys.executable}" "{script}" "{out}"{enter}'.encode())

        def text():
            try:
                with open(out, "rb") as fp:
                    return fp.read()
            except OSError:
                return b""
        assert await _wait(lambda: b"READY" in text(), 20), "덤프 프로그램이 안 떴다"
        got_flag = await _wait(lambda: p.kbd_flags == 1, 5)
        if not got_flag:
            p.pty.write(b"q")
            assert os.name == "nt", "POSIX PTY 에서 앱의 `CSI > 1 u` 가 서버에 안 닿았다"
            skip("ConPTY 가 앱의 `CSI > 1 u` 를 서버로 통과시키지 않는다(kbd 는 0 으로 남아 레거시 — 안전)")
            return
        lay = srv._layout_msg(sess)
        kbd = next(q for q in lay["panes"] if q["id"] == lay["active"]).get("kbd", 0)
        data = key_to_bytes(_ev("shift+enter", None), kbd)
        assert data == b"\x1b[13;2u"
        p.pty.write(data)
        ok = await _wait(lambda: b"1b5b31333b3275" in text(), 5)
        p.pty.write(b"q")
        popped = await _wait(lambda: p.kbd_flags == 0, 5)
        got = text()
    import shutil
    shutil.rmtree(d, ignore_errors=True)
    assert ok, f"앱이 받은 바이트: {got!r}"
    assert popped, "앱의 `CSI < u` 가 서버에 안 닿았다"


async def test_real_pty_app_gets_alternate_keys_then_modify_other_keys():
    """관문(pytmux-893) — 실 PTY 의 앱이 `CSI > 5 u` · `CSI > 4 ; 2 m` 을 내면 서버가 layout 에 kbd=5 ·
    mok=2 를 세우고(질의에 `CSI ? 5 u` · `CSI > 4 ; 2 m` 으로 답하고 — Windows 도), 정본 인코더가 그 칸으로
    Ctrl+Shift+A → `CSI 97:65;6u` 를, kitty 를 내린 뒤 Ctrl+P → `CSI 27;5;112~` 를 앱 stdin 에 닿게 한다."""
    d = tempfile.mkdtemp(prefix="pytmux-kbd893-")
    script, out = os.path.join(d, "dump.py"), os.path.join(d, "in.txt")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_DUMP_893)
    enter = "\r" if os.name == "nt" else "\n"

    def text():
        try:
            with open(out, "rb") as fp:
                return fp.read()
        except OSError:
            return b""

    def target(srv, sess):
        lay = srv._layout_msg(sess)
        pm = next(q for q in lay["panes"] if q["id"] == lay["active"])
        return pm.get("kbd", 0), pm.get("mok", 0)

    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        await _wait(lambda: p._fed_bytes > 0, 20)
        p.pty.write(f'"{sys.executable}" "{script}" "{out}"{enter}'.encode())
        assert await _wait(lambda: b"READY" in text(), 20), "덤프 프로그램이 안 떴다"
        if not await _wait(lambda: p.kbd_flags == 5 and p.mok == 2, 5):
            p.pty.write(b"q")
            assert os.name == "nt", f"POSIX PTY 에서 앱의 요청이 서버에 안 닿았다 ({p.kbd_flags}, {p.mok})"
            skip("ConPTY 가 앱의 `CSI > 5 u`·`CSI > 4;2m` 을 서버로 통과시키지 않는다(레거시로 남아 안전)")
            return
        assert target(srv, sess) == (5, 2)
        # 질의 둘의 답은 Windows(ConPTY)에서도 앱 stdin 에 닿는다(pytmux-893 3회차 ② — 종전에는
        # `if os.name != "nt"` 로 POSIX 만 쟀다). 이 앱은 VT 입력 모드라 원문 그대로 받는다.
        assert await _wait(lambda: b"1b5b3f3575" in text(), 5), text()              # ESC[?5u
        assert await _wait(lambda: b"1b5b3e343b326d" in text(), 5), text()          # ESC[>4;2m
        kbd, mok = target(srv, sess)
        data = key_to_bytes(_ev("ctrl+shift+a", None), kbd, mok)
        assert data == b"\x1b[97:65;6u"
        p.pty.write(data)
        ok_alt = await _wait(lambda: data.hex().encode() in text(), 5)
        p.pty.write(b"P")                                           # 앱이 kitty 만 내린다
        assert await _wait(lambda: target(srv, sess) == (0, 2), 5), target(srv, sess)
        kbd, mok = target(srv, sess)
        data2 = key_to_bytes(_ev("ctrl+p", "\x10"), kbd, mok)
        assert data2 == b"\x1b[27;5;112~"
        p.pty.write(data2)
        ok_mok = await _wait(lambda: data2.hex().encode() in text(), 5)
        p.pty.write(b"q")
        off = await _wait(lambda: p.kbd_flags == 0 and p.mok == 0, 5)
        got = text()
    import shutil
    shutil.rmtree(d, ignore_errors=True)
    assert ok_alt and ok_mok, f"앱이 받은 바이트: {got!r}"
    assert off, "앱이 나가며 낸 `CSI > 4 ; 0 m` 이 서버에 안 닿았다"


async def test_keyboard_extensions_tui_bytes():
    cases = [
        ("a", "a", 8, b"\x1b[97u"),
        ("shift+a", "A", 24, b"\x1b[97;2;65u"),
        ("shift+a", "A", 31, b"\x1b[97:65;2;65u"),
        ("enter", "\r", 8, b"\x1b[13u"),
        ("tab", "\t", 24, b"\x1b[9u"),
        ("backspace", "\x7f", 8, b"\x1b[127u"),
        ("f1", None, 8, b"\x1b[P"),
        ("f3", None, 2, b"\x1b[13~"),
        ("f13", None, 8, b"\x1b[57376u"),
        ("ctrl+left", None, 2, b"\x1b[1;5D"),
        ("한", "한", 24, b"\x1b[54620;;54620u"),
        ("a", "a", 16, b"a"),
        ("a", "a", 2, b"a"),
        ("enter", "\r", 2, b"\r"),
    ]
    for key, ch, flags, expected in cases:
        assert key_to_bytes(_ev(key, ch), flags) == expected, (key, flags)


async def test_modify_other_keys_1_preserves_control_aliases():
    cases = [
        ("ctrl+p", "\x10", b"\x10"),
        ("ctrl+bracketleft", "\x1b", b"\x1b"),
        ("ctrl+full_stop", None, b"\x1b[27;5;46~"),
        ("ctrl+shift+p", None, b"\x10"),
        ("alt+shift+a", "A", b"\x1b[27;4;65~"),
        ("ctrl+minus", None, b"\x1b[27;5;45~"),
        ("shift+tab", None, b"\x1b[Z"),
        ("alt+backspace", None, b"\x1b\x7f"),
        ("ctrl+enter", None, b"\x1b[27;5;13~"),
        ("ctrl+escape", None, b"\x1b"),
        ("alt+shift+escape", None, b"\x1b[27;4;27~"),
    ]
    for key, ch, expected in cases:
        assert key_to_bytes(_ev(key, ch), 0, 1) == expected, key


async def test_keyboard_extensions_keep_legacy_layout_flags():
    app = _App({"panes": [{"id": 1, "kbd": 5, "kbd_ext": 26}], "active": 1})
    assert app._input_target_kbd() == 31
    app = _App({"panes": [{"id": 1, "kbd": 5}], "active": 1})
    assert app._input_target_kbd() == 5
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        p.feed(b"\x1b[>26u\x1b[>4;2m")
        lay = srv._layout_msg(sess)
        pm = next(q for q in lay["panes"] if q["id"] == lay["active"])
        assert "kbd" not in pm and pm["kbd_ext"] == 26 and pm["mok"] == 2


async def test_real_pty_app_receives_all_keys_text_then_mok1():
    import base64
    from types import SimpleNamespace

    with tempfile.TemporaryDirectory(prefix="pytmux-kbd927-") as d:
        script, capture = os.path.join(d, "dump.py"), os.path.join(d, "in.txt")
        with open(script, "w", encoding="utf-8") as f:
            f.write(_DUMP_893.replace(">5u", ">31u").replace(">4;2m", ">4;1m"))
        enter = "\r" if os.name == "nt" else "\n"

        def received():
            try:
                with open(capture, "rb") as fp:
                    lines = fp.read().split(b"\n")[1:-1]
                return bytes.fromhex(b"".join(lines).decode("ascii"))
            except OSError:
                return b""

        async with running_server() as (srv, task, sock):
            sess = srv.ensure_default_session(80, 24)
            p = sess.active_window.active_pane

            def app():
                return _App(srv._layout_msg(sess))

            await _wait(lambda: p._fed_bytes > 0, 20)
            p.pty.write(f'"{sys.executable}" "{script}" "{capture}"{enter}'.encode())
            try:
                assert await _wait(lambda: app()._input_target_kbd() == 31, 20), p.kbd_flags
                assert app()._input_target_mok() == 1
                assert await _wait(lambda: b"\x1b[?29u" in received()
                                   and b"\x1b[>4;1m" in received(), 5), received()
                first = b"".join(key_to_bytes(_ev(key, ch), app()._input_target_kbd(), 1)
                                 for key, ch in (("enter", "\r"), ("shift+a", "A"), ("한", "한")))
                assert first == b"\x1b[13u\x1b[97:65;2;65u\x1b[54620;;54620u", first
                client = SimpleNamespace(session=sess)
                srv._handle_input(client, {"data": base64.b64encode(first)})
                assert await _wait(lambda: first in received(), 5), received()
                repeat = b"\x1b[97;2:2;65u"
                released = b"\x1b[97;1:3u"
                frame = {"pane": p.id, "kbd_release": 31, "data": base64.b64encode(released)}
                srv._handle_input(client, {"data": base64.b64encode(repeat)})
                srv._handle_input(client, frame)
                assert await _wait(lambda: repeat + released in received(), 5), received()
                p.pty.write(b"P")
                assert await _wait(lambda: app()._input_target_kbd() == 0, 5)
                srv._handle_input(client, frame)
                second = key_to_bytes(_ev("ctrl+full_stop", None), 0, app()._input_target_mok())
                assert second == b"\x1b[27;5;46~", second
                srv._handle_input(client, {"data": base64.b64encode(second)})
                assert await _wait(lambda: second in received(), 5), received()
                assert received().count(released) == 1, received()
            finally:
                p.pty.write(b"q")
            assert await _wait(lambda: p.mok == 0, 5)

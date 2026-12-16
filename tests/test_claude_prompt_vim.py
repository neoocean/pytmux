"""Golden screens and server command behavior for Claude's native Vim selection."""

import base64
import os
import time
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import harness
from _fake_prompt import FOOTER, FakePrompt
from test_claude_prompt_sel import _FakeChildPty

from pytmuxlib.claude import promptvim as vim
from pytmuxlib import featurecalls_io
from pytmuxlib.model import Pane, Session
from pytmuxlib.server import Server


def test_vim_mode_screen_golden():
    rule = "──────────────────────────────"
    narrow = "────────────"
    cases = (
        ("insert", [rule, "❯ fix it", rule, "-- INSERT --"], 1, False, "insert"),
        ("visual", [rule, "❯ fix it", rule, "-- VISUAL --  ? for shortcuts"], 1, False, "visual"),
        ("visual line", [rule, "❯ fix it", rule, "-- VISUAL LINE --"], 1, False, "visual_line"),
        ("normal no marker", [rule, "❯ fix it", rule, "? for shortcuts"], 1, True, "normal"),
        ("explicit normal", [rule, "❯ fix it", rule, "-- NORMAL --"], 1, False, "normal"),
        ("unidentified", [rule, "❯ fix it", rule, "? for shortcuts"], 1, False, "unknown"),
        ("spinner above composer", ["✻ Working…", rule, "❯ draft", rule, "-- INSERT --"], 2,
         False, "insert"),
        ("spinner without composer", ["✻ Working…", "-- INSERT --"], 0, True, "unknown"),
        ("long prompt", [rule, "❯ first", *["  more words"] * 20, rule, "-- INSERT --"], 18,
         False, "insert"),
        ("prompt lookalike", [rule, "❯ example", "  -- INSERT --", rule, "? for shortcuts"], 2,
         False, "unknown"),
        ("transcript lookalike", ["-- VISUAL --", rule, "❯ example", rule, ""], 2, False, "unknown"),
        ("footer lookalike", [rule, "❯ fix it", rule, "-- INSERT -- sample"], 1, True, "unknown"),
        ("narrow complete", [narrow, "❯ a", narrow, "-- INSERT --"], 1, False, "insert"),
        ("narrow truncated", [narrow, "❯ a", narrow, "-- VISUAL L"], 1, True, "unknown"),
        ("fullscreen", ["Claude Code", "⏵ transcript", rule, "❯ one", "  two", rule,
                        "-- VISUAL LINE --", "  custom status"], 4, False, "visual_line"),
        ("fullscreen clipped", [rule, "❯ one", "  two", "── ↓ 3 more ───", "-- INSERT --"], 2,
         True, "unknown"),
        ("ambiguous markers", [rule, "❯ fix it", rule, "-- VISUAL --", "-- INSERT --"], 1,
         True, "unknown"),
        ("other app", ["-- INSERT --", "some file open in Vim"], 1, False, "unknown"),
    )
    for name, lines, cursor, known, expected in cases:
        assert vim.screen_mode(lines, cursor, known) == expected, name


class _VimPrompt(FakePrompt):
    def __init__(self, text, cursor):
        super().__init__(text, cursor)
        self.mode = "insert"
        self.anchor = None
        self.count = 0
        self.footer = "-- INSERT --  " + FOOTER
        self.escaped_at = None

    @property
    def selected(self):
        if self.mode != "visual":
            return ""
        lo, hi = sorted((self.anchor, self.cur))
        return "".join(self.buf[lo:hi + 1])

    def feed(self, data):
        if self.escaped_at is not None:
            assert time.monotonic() - self.escaped_at >= vim.STAGE_SETTLE - 0.02
            self.escaped_at = None
        if data == b"\x1b":
            if self.mode == "insert":
                self.cur = max(0, self.cur - 1)
            self.mode = "normal"
            self.escaped_at = time.monotonic()
        elif self.mode == "insert":
            super().feed(data)
        elif len(data) == 1 and data.isdigit():
            self.count = 10 * self.count + int(data)
        elif data in (b"h", b"l"):
            n, self.count = self.count or 1, 0
            self.cur = max(0, min(len(self.buf) - 1, self.cur + (n if data == b"l" else -n)))
        elif data == b"v" and self.mode == "normal":
            self.anchor = self.cur
            self.mode = "visual"
        elif data in (b"c", b"d") and self.mode == "visual":
            lo, hi = sorted((self.anchor, self.cur))
            del self.buf[lo:hi + 1]
            self.mode = "insert" if data == b"c" else "normal"
            self.cur = lo if self.mode == "insert" else max(0, min(lo, len(self.buf) - 1))
        elif data in (b"i", b"a") and self.mode == "normal":
            self.cur = min(len(self.buf), self.cur + (data == b"a"))
            self.mode = "insert"
        modes = {"insert": "-- INSERT --", "visual": "-- VISUAL --", "normal": ""}
        self.footer = (modes[self.mode] + "  " + FOOTER).lstrip()


def _wire(action, pane, fallback=b"", **fields):
    return {"t": "cmd", "action": action, "pane": pane.id, **fields,
            "fallback": base64.b64encode(fallback).decode("ascii")}


@contextmanager
def _scene(fp):
    with TemporaryDirectory(prefix="pytmux-test-vim-") as tmp:
        server = Server(os.path.join(tmp, "test.sock"))
        p = Pane(-1, -1, 80, 24)
        p._claude = "idle"
        p.pty = _FakeChildPty(p, fp, None)
        session = Session("vim-test", p)
        server.sessions[session.name] = session
        client = SimpleNamespace(session=session, remote_view=None, last_active=0)
        frames = []

        async def send_to(target, msg):
            assert target is client
            frames.append(msg)

        with harness.patched(server, _send_to=send_to):
            yield server, client, p, frames


async def test_vim_shift_copy_delete_replace_and_cancel_on_server_commands():
    fp = _VimPrompt("abcdef", 2)
    with _scene(fp) as (server, client, p, frames):
        async def select(motion, fallback=b""):
            await server._handle_cmd(client, _wire("prompt_sel", p, fallback, motion=motion))

        async def copy(expect):
            frames.clear()
            await select("copy")
            assert [m["text"] for m in frames if m.get("t") == "selection"] == [expect]
            assert fp.selected == expect

        await select("right", b"\x1b[1;2C")
        await copy("c")
        assert p.pty.written == [b"\x1b", b"l", b"v"]
        layout = {}
        featurecalls_io.server_layout_pane(server, layout, p)
        assert layout["psel"] == [[3, 4, 5]]
        frames.clear()
        server._handle_input(client, {"t": "input", "pane": p.id, "data": "Aw=="})
        assert await harness.wait_for(lambda: bool(frames))
        assert [m["data"] for m in frames if m.get("src") == "user"] == ["Yw=="]
        assert fp.selected == "c"
        await select("line_end", b"\x1b[1;2F")
        await copy("cdef")
        await server._handle_cmd(client, _wire("prompt_edit_op", p, b"\x7f", op="delete"))
        assert fp.mode == "insert" and fp.text() == "ab"
        assert fp.cur == 2 and p.pty.written[-2:] == [b"d", b"a"]

        await select("left", b"\x1b[1;2D")
        await copy("b")
        await server._handle_cmd(client, _wire("prompt_edit_op", p, b"X", op="replace", text="X"))
        assert fp.text() == "aX"
        assert fp.mode == "insert" and p.pty.written[-2:] == [b"c", b"X"]

        await select("line_start", b"\x1b[1;2H")
        await copy("aX")
        await select("right")
        await copy("X")
        await select("right")
        assert fp.mode == "insert" and fp.cur == 2
        await select("left")
        await copy("X")
        await select("clear")
        server._handle_input(client, {"t": "input", "pane": p.id, "data": "G1tE"})
        assert fp.mode == "insert" and fp.cur == 0
        assert p.pty.written[-3:] == [b"\x1b", b"i", b"\x1b[D"]


async def test_vim_vertical_selection_and_byte_exact_fallback():
    fp = _VimPrompt("abc\ndef", 1)
    with _scene(fp) as (server, client, p, frames):
        await server._handle_cmd(client, _wire("prompt_sel", p, b"\x1b[1;2B", motion="down"))
        await server._handle_cmd(client, _wire("prompt_sel", p, motion="copy"))
        assert [m["text"] for m in frames if m.get("t") == "selection"] == ["bc\nd"]
        await server._handle_cmd(client, _wire("prompt_sel", p, b"\x1b[1;2A", motion="up"))
        assert fp.mode == "insert" and fp.cur == 1

        # An unreadable footer forwards even before the first Vim mode is observed.
        p._psel_vim = False
        fp.footer = "-- INS"
        p.pty.redraw()
        p.pty.written.clear()
        fallback = b"\x1b[1;2D"
        await server._handle_cmd(client, _wire("prompt_sel", p, fallback, motion="left"))
        assert p.pty.written == [fallback]

        # A fresh non-Vim prompt still gets the legacy plain Left byte sequence.
        p._psel_vim = False
        p.pty.fp = FakePrompt("abc", 2)
        p.pty.redraw()
        p.pty.written.clear()
        await server._handle_cmd(client, _wire("prompt_sel", p, fallback, motion="left"))
        assert p.pty.written == [b"\x1b[D"]

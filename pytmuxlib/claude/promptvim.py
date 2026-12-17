"""Translate prompt selection to Claude's native Vim editor."""

import asyncio
import base64
import re
from dataclasses import dataclass

from ..promptreplace import STAGE_SETTLE, VERIFY_DEADLINE, VERIFY_INTERVAL, is_empty_box
from .claude import claude_box_holds_cursor, claude_input_region
from . import promptsel as ps

UNKNOWN, INSERT, NORMAL, VISUAL, VISUAL_LINE = (
    "unknown", "insert", "normal", "visual", "visual_line",
)
_MARKERS = {"INSERT": INSERT, "NORMAL": NORMAL, "VISUAL": VISUAL,
            "VISUAL LINE": VISUAL_LINE}
_MARKER = re.compile(r"^-- (INSERT|NORMAL|VISUAL LINE|VISUAL) --(?=$| {2}| [⏵▶?])")
_MOTIONS = frozenset(("left", "right", "up", "down", "line_start", "line_end"))


def _footer(lines, cursor_y):
    if not claude_box_holds_cursor(lines, cursor_y):
        return None
    _, bottom = claude_input_region(lines, cursor_y)
    return [line.strip() for line in lines[bottom + 1:bottom + 3]] or None


def uncertain_footer(lines, cursor_y):
    """Recognize a clipped or ambiguous mode indicator without latching Vim."""
    footer = _footer(lines, cursor_y)
    return bool(footer and any(
        line.startswith("-- ") and any(
            f"-- {name} --".startswith(line) or line.startswith(f"-- {name}")
            for name in _MARKERS)
        for line in footer))


def screen_mode(lines, cursor_y, known_vim=False):
    """Read the first footer row of a complete Claude composer."""
    if not known_vim and not any("-- " in line for line in lines):
        return UNKNOWN
    footer = _footer(lines, cursor_y)
    if footer is None:
        return UNKNOWN
    footer = [line for line in footer if line]
    if not footer:
        return NORMAL if known_vim else UNKNOWN
    marker = _MARKER.match(footer[0])
    if marker and not any(line.startswith("-- ") for line in footer[1:]):
        return _MARKERS[marker[1]]
    if known_vim and footer[0].startswith(("⏵", "▶", "? for shortcuts")):
        return NORMAL
    return UNKNOWN


@dataclass(frozen=True)
class Selection:
    anchor: int
    head: int
    clusters: tuple

    @property
    def bounds(self):
        return min(self.anchor, self.head), max(self.anchor, self.head)

    @property
    def native(self):
        # An insertion point denotes a gap. Vim selects both endpoint characters.
        if self.anchor < self.head:
            return self.anchor, self.head - 1
        return self.anchor - 1, self.head

    def matches(self, im):
        return tuple(im.clusters) == self.clusters and im.cursor == self.native[1]


def motion_target(motion, im, head):
    nm = ps._Norm(im)
    if motion == "left":
        return max(0, head - 1)
    if motion == "right":
        return min(nm.n, head + 1)
    if motion in ("up", "down"):
        return ps._vertical(nm, head, None, -1 if motion == "up" else 1)
    line = nm.line_of(head)
    return nm.starts[line] if motion == "line_start" else nm.line_end(line)


def move_bytes(current, target):
    delta = target - current
    if not delta:
        return b""
    count = str(abs(delta)).encode("ascii") if abs(delta) > 1 else b""
    return count + (b"l" if delta > 0 else b"h")


def _usable(view):
    im = view.imap
    return (view.blocked == "vim" and im is not None and im.text is not None
            and im.cursor is not None and not im.lossy and not ps.autocomplete_open(im))


async def _observe(server, pane, win, mode, check):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + VERIFY_DEADLINE
    while True:
        view = ps.server_view(server, pane, win)
        if view.vim_mode == mode and _usable(view) and check(view.imap):
            return view.imap
        if loop.time() >= deadline:
            return None
        await asyncio.sleep(VERIFY_INTERVAL)


async def _send_until(server, pane, win, data, mode, check):
    # Claude must receive count digits as keypresses and Escape by itself.
    for i, byte in enumerate(data):
        ps._write(server, pane, bytes((byte,)))
        if byte == 0x1b or i + 1 < len(data):
            await asyncio.sleep(STAGE_SETTLE)
    return await _observe(server, pane, win, mode, check)


def _publish(server, pane, selection, im=None):
    pane._vim_selection = selection
    cells = ps.psel_cells(ps._Norm(im), *selection.bounds) if selection else ()
    if ps._set_cells(server, pane, cells):
        ps._broadcast(server, pane)


async def _insert_at(server, pane, win, im, at):
    if im.cursor == at:
        key = b"i"
    elif im.cursor == at - 1:
        key = b"a"
    else:
        return False
    return await _send_until(server, pane, win, key, INSERT, lambda m: m.cursor == at) is not None


async def _extend(server, pane, win, im, old, new):
    anchor, target = new.native
    if old is not None and old.native[0] == anchor:
        data = move_bytes(im.cursor, target)
    else:
        # Read the cursor after Escape, which can move it left.
        def same_text(m):
            return tuple(m.clusters) == new.clusters

        normal = await _send_until(server, pane, win, b"\x1b", NORMAL, same_text)
        if normal is None:
            return None
        data = move_bytes(normal.cursor, anchor)
        if data and await _send_until(server, pane, win, data, NORMAL,
                                      lambda m: same_text(m) and m.cursor == anchor) is None:
            return None
        if await _send_until(server, pane, win, b"v", VISUAL,
                             lambda m: same_text(m) and m.cursor == anchor) is None:
            return None
        data = move_bytes(anchor, target)
    if not data:
        return await _observe(server, pane, win, VISUAL, new.matches)
    return await _send_until(server, pane, win, data, VISUAL, new.matches)


async def select(server, client, pane, win, view, motion, req_token):
    """Handle an existing prompt_sel command when the pane is in Vim."""
    old = getattr(pane, "_vim_selection", None)
    im = view.imap
    if not (_usable(view) and (
            (old is None and view.vim_mode == INSERT)
            or (old is not None and view.vim_mode == VISUAL and old.matches(im)))):
        if old is not None and not getattr(pane, "_vim_busy", False):
            _publish(server, pane, None)
        return False
    if getattr(pane, "_pedit_gate", None) is not None:
        return False
    if motion == "copy" and old is not None:
        lo, hi = old.bounds
        await server._send_user_copy(client, ps._selection_msg("".join(im.clusters[lo:hi]), req_token))
        return True
    if motion == "clear" and old is None:
        return False
    at = old.head if old else im.cursor
    if motion in _MOTIONS:
        head = old.head if old else im.cursor
        anchor = old.anchor if old else head
        new = Selection(anchor, motion_target(motion, im, head), tuple(im.clusters))
        # Wraps can hide whitespace or a real newline. Don't guess across one.
        if new.head == head:
            return True
        if new.head == anchor:
            motion = "clear"
            at = anchor
        else:
            lo, hi = min(anchor, head, new.head), max(anchor, head, new.head)
            if (any(lo <= i <= hi for i, _, _ in im.folds)
                    or not ps.psel_cells(ps._Norm(im), *new.bounds)):
                return False
    elif motion != "clear":
        return False
    from . import promptedit
    pane._vim_busy = True
    pane._pedit_gate = []
    try:
        if motion == "clear":
            await _return_to_insert(server, pane, win, im.text, at)
            _publish(server, pane, None)
        else:
            visual = await _extend(server, pane, win, im, old, new)
            if visual is None:
                await _return_to_insert(server, pane, win, im.text, head)
            _publish(server, pane, new if visual is not None else None, visual)
    finally:
        pane._vim_busy = False
        promptedit._release(server, pane)
    return True


async def edit(server, client, pane, win, view, op, text):
    selection = getattr(pane, "_vim_selection", None)
    if (selection is None or not _usable(view) or view.vim_mode != VISUAL
            or not selection.matches(view.imap) or op not in ("delete", "replace")
            or getattr(pane, "_pedit_gate", None) is not None):
        return False
    if op == "replace" and (not isinstance(text, str) or not text.isprintable()):
        return False
    from . import promptedit
    pane._vim_busy = True
    pane._pedit_gate = []
    lo, hi = selection.bounds
    expected = "".join(selection.clusters[:lo] + selection.clusters[hi:])

    def text_matches(im):
        return im.text == expected or (not expected and is_empty_box(im.text))

    try:
        if op == "delete":
            normal = await _send_until(server, pane, win, b"d", NORMAL,
                                       text_matches)
            if normal is not None:
                await _insert_at(server, pane, win, normal, lo)
        else:
            insert = await _send_until(server, pane, win, b"c", INSERT,
                                       lambda im: text_matches(im) and im.cursor == lo)
            if insert is not None:
                # Use the validated text, including when a client sends a Kitty fallback.
                ps._write(server, pane, text.encode("utf-8"))
        _publish(server, pane, None)
    finally:
        pane._vim_busy = False
        promptedit._release(server, pane)
    return True


async def _return_to_insert(server, pane, win, text, at):
    view = ps.server_view(server, pane, win)
    if not _usable(view) or view.imap.text != text:
        return
    im = view.imap
    if view.vim_mode == VISUAL:
        im = await _send_until(server, pane, win, b"\x1b", NORMAL,
                               lambda m: m.text == text)
    elif view.vim_mode != NORMAL:
        return
    if im is None:
        return
    if im.cursor not in (at, at - 1):
        target = min(at, len(im.clusters) - 1)
        im = await _send_until(server, pane, win, move_bytes(im.cursor, target),
                               NORMAL, lambda m: m.text == text and m.cursor == target)
    if im is not None:
        await _insert_at(server, pane, win, im, at)


def hold_raw(server, client, pane, msg):
    """Return to INSERT before replaying a raw key that bypassed the client selection."""
    win = client.session.active_window
    view = ps.server_view(server, pane, win)
    old = pane._vim_selection
    if not (_usable(view) and view.vim_mode == VISUAL and old.matches(view.imap)):
        _publish(server, pane, None)
        return False
    data = msg.get("data")
    ctrl_c = (b"\x03", b"\x1b[99;5u", b"\x1b[99;5:1u")
    if isinstance(data, str) and data in tuple(base64.b64encode(k).decode("ascii") for k in ctrl_c):
        lo, hi = old.bounds
        encoded = base64.b64encode("".join(view.imap.clusters[lo:hi]).encode("utf-8"))
        server._spawn(server._send_user_copy(
            client, {"t": "clipboard", "pane": pane.id, "src": "user", "data": encoded.decode("ascii")},
            server._copy_order(client)), "vim_prompt_copy")
        return True
    from . import promptedit

    async def clear():
        try:
            await _return_to_insert(server, pane, win, view.imap.text, old.head)
        finally:
            _publish(server, pane, None)
            pane._vim_busy = False
            promptedit._release(server, pane)

    pane._vim_busy = True
    pane._pedit_gate = [("input", client, dict(msg))]
    server._spawn(clear(), "vim_prompt_clear")
    return True

"""실제 자식 없이 정본의 화면별 상태와 출력을 기록한다."""
import argparse
import ast
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
client = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--pytmux", type=Path, default=client.parent)
root = parser.parse_args().pytmux
sys.path[:0] = [str(root), str(root / "tests")]

from _fake_prompt import FakePrompt, FOOTER, PASTE_OPEN, PASTE_CLOSE
from pytmuxlib.claude import promptsel as ps, promptedit as pe, promptvim as vim
from pytmuxlib.claude.claude import claude_input_map


scenes = []


def scene(name, text, motions, *, cursor=None, op=None, typed="", undo=None,
          fault=None, drop=0, width=None, blocked=None, freeze=False,
          mouse=(0, False), lost=False, hidden=False, ignore_click=False,
          queued=False, jump=False, **options):
    fp = FakePrompt(text, cursor, fault=fault, width=width, **options)
    fp.mouse = bool(mouse[0])
    fp.honor_clicks = not ignore_click
    fp.drop_pastes = drop
    sel, ed, now = ps.Sel(), pe.Ed(), 0.0
    frames = []
    scenes.append(dict(name=name, frames=frames, mouse=mouse, typed=typed, undo=undo))

    def record(kind, arg=None, reason=blocked):
        nonlocal sel, ed, now, jump
        now = round(now + 0.06, 3)
        rows, xy = fp.rows(), fp.cursor_xy()
        if hidden:
            xy = (None, xy[1])
        im = claude_input_map(rows, (), xy)
        v = ps.View(im, reason, xy, mouse)
        if kind == "motion":
            event = (kind, arg, v, now)
        elif kind == "mouse":
            event = (kind, *arg, v, now)
        elif kind == "start":
            event = (kind, op, sel, v, now, dict(text=typed, undo=undo))
        elif kind == "hold":
            event = (kind, now)
        elif kind == "input":
            event = ("input",)
        else:
            event = ("screen", v, now)
        if kind in ("start", "hold", "edit"):
            ed, actions = pe.step(ed, event)
            state = [ed.phase, ed.before, ed.expected, ed.lo, ed.hi, ed.sent,
                     ed.branch, ed.failed, ed.held_since, ed.ambig]
        else:
            sel, actions = ps.step(sel, event)
            state = [sel.anchor, sel.head, sel.text, sel.psel, bool(sel.wait),
                     len(sel.queue), sel.armed, sel.probe, sorted(sel.exact),
                     sorted(sel.fhard), sorted(sel.fok), sel.lost]
        frames.append(dict(kind=kind, arg=arg, rows=rows, xy=xy, blocked=reason,
                           now=now, state=state, actions=actions))
        for a in actions:
            if freeze and kind in ("start", "edit"):
                continue
            if a[0] == "send":
                fp.feed(a[1])
                if jump and pe.BS in a[1]:
                    fp.feed(b"\x05Z")
                    jump = False
            if a[0] == "paste":
                fp.feed(PASTE_OPEN + a[1].encode() + PASTE_CLOSE)

    for index, m in enumerate(motions):
        record("mouse" if isinstance(m, tuple) else "input" if m == "input" else "motion", m)
        if queued and index + 1 < len(motions):
            continue
        for _ in range(200):
            if not sel.wait and not sel.queue:
                break
            record("screen")
        else:
            raise AssertionError(name)
    if lost:
        for _ in range(19):
            record("screen", reason="sync")
    if op:
        record("start", op)
        if typed:
            record("hold")
        for _ in range(60):
            if not ed.busy:
                break
            record("edit")
        assert not ed.busy, name


for m in [*ps.KEY_MOTIONS.values(), "select_all"]:
    scene(m, "앞줄  \nfix teh bug\n끝줄", [m, "copy", "clear"], cursor=10)
scene("smart", "hello world", ["ctrl_a", "ctrl_a", "copy"])
scene("tail", "first   \nsecond  \nthird", ["select_all", "copy"])
scene("lost", "abc", ["left"], lost=True)
scene("hidden", "abc", ["left"], hidden=True)
scene("no selection", "abc", ["copy"], op="cut")
for m, dest, start in [("point", (3, 4), None), ("drag", (3, 3), (3, 8)),
                       ("word", (3, 9), None), ("drag", (3, 15), (3, 2))]:
    scene(f"{m}-{dest}", "hello world  ", [(m, dest, start), "copy"],
          cursor=1, mouse=(1, True))
scene("legacy", "abc", [("point", (3, 3), None)], mouse=(1, False))
scene("ignored-click", "hello world", [("point", (3, 3), None)],
      mouse=(1, True), ignore_click=True)
scene("last-gesture", "hello world", ["left", ("point", (3, 3), None),
      ("drag", (3, 6), (3, 2))], queued=True)
scene("queue", "hello world", ["left", "left", "word_left", "right"], queued=True)
scene("copy-queue", "first  \nsecond\nthird", ["start", "copy"], queued=True)
scene("tail-drag", "first   \nsecond  ", [("drag", (4, 9), (3, 8)), "copy"])
scene("batch", "x" * 805, ["start", "copy"])
# test_claude_input_map.LOREM 과 test_claude_prompt_sel.LOREM_HARD
lorem = ("Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
         "incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam")
for name, s in [("soft", lorem), ("hard", lorem[:100] + "\n" + lorem[101:])]:
    scene(name, s, ["word_left"] * 4 + ["copy"], cursor=s.index("aliqua"), width=108)
for why in ps.NOTICE_KEYS:
    scene("refusal-" + why, "abc", ["left"], blocked=why, op="delete")
for name, s in [("slash", "/hello"), ("mention", "hi @file"), ("empty", ""),
                ("placeholder", "[Pasted text #1 +5 lines]"), ("tab", "a\tb")]:
    scene(name, s, ["right"], op="replace")
for op in ("delete", "replace", "cut"):
    scene(op, "fix teh bug", ["left"] * 3, cursor=7, op=op, typed="한" if op == "replace" else "")
scene("undo", "fix the bug", [], op="undo", undo="fix teh bug")
scene("undo-empty", "", [], op="undo", undo="before")
scene("extra", "hello world", ["left"] * 5, op="delete", fault=("few", 3))
for drop, name in enumerate(("chunk", "whole", "draft")):
    scene(name, "hello world", ["left"] * 5, fault=("many", 5),
          drop=drop, op="replace", typed="X")
scene("gate", "hello world", ["left"], op="replace", typed="X", freeze=True)
scene("deadline", "hello world", ["left"], op="delete", freeze=True)
scene("frozen", "hello world", ["select_all"], op="replace", typed="Y", freeze=True)
scene("multiline", "keep\nsecond\nthird", ["word_left"] * 2, op="delete")
scene("wide", "가나다라", ["left"] * 2, op="cut")
scene("combining", "a\u0301한글", ["select_all", "copy"], op="delete")
scene("fold-edit", lorem, ["word_left"] * 4, cursor=lorem.index("aliqua"), width=108, op="cut")
scene("input-cancel", "abc", ["left", "input", "copy"], queued=True)
scene("smart-cancel", "abc", ["ctrl_a", "input", "ctrl_a"])
scene("bottom", "first\nsecond\nthird", ["word_left"] * 2, op="cut", bottom=17)
scene("hint", "hello", ["select_all"], op="delete", hint=True)
scene("burst", "line\n" * 14 + "end", [], op="undo", undo="old", burst=(62, 3))
scene("invisible", "word " * 4 + "abcd next", ["left"] * 6 + ["copy"], width=28)
scene("queue-limit", "ab", ["left"] * 67, queued=True)
# 시험 948, 950, 951의 숨은 공백과 지우기 도중 외부 입력.
raw = lorem + (" Lorem amet consectetur adipiscing elit sed do eiusmod tempor "
               "incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam")
for name, text in [("full-soft", raw), ("full-hard", raw[:205] + "\n" + raw[206:])]:
    scene(name, text, ["word_left", "word_left", "copy"], cursor=216, width=108)
scene("hidden-left", raw, ["left"] * 3 + ["copy"], cursor=206, width=108)
scene("hidden-right", raw, ["right"] * 4 + ["copy"], cursor=203, width=108)
ambig = "ab " + "x" * 205 + " next words here"
scene("ambiguous", ambig, ["word_left"], cursor=3, width=108, op="delete")
scene("ambiguous-draft", ambig, ["word_left"], cursor=ambig.index("here"),
      width=108, op="delete", fault=("many", 6), drop=1)
scene("jump-past-end", "the quick brown fox jumps over the lazy dog",
      ["right"] * 6, cursor=10, op="replace", typed="Q", jump=True)


def gate_fixture():
    replay = []
    server = SimpleNamespace(
        _handle_input=lambda c, msg: replay.append(["input", c, msg]),
        paste_text=lambda session, text, pane: replay.append(["paste", session.client, text]),
        _popup_pane_for=lambda *_: None)
    pane = SimpleNamespace(_pedit_gate=[])
    session = SimpleNamespace(client=2, active_window=SimpleNamespace(active_pane=pane))
    for raw in ["x", "\x1b[200~한글\x1b[201~\x7f", "\x1b[D\r\n", "a\u0301\ue000\u0378"]:
        msg = dict(data=base64.b64encode(raw.encode()).decode())
        pe.server_hold_input(server, 1, pane, msg)
    pe.server_hold_paste(server, 2, session, "A\r\nB", 0)
    draft = pe.held_text(pane._pedit_gate)
    pe._release(server, pane)
    return dict(replay=replay, draft=draft)


def vim_fixture():
    # 서버 하네스를 불러오지 않고 시험의 가짜 자식만 쓴다.
    source = root / "tests/test_claude_prompt_vim.py"
    cls = next(n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
               if isinstance(n, ast.ClassDef) and n.name == "_VimPrompt")
    clock = SimpleNamespace(now=0.)
    clock.monotonic = clock.time = lambda: clock.now
    scope = dict(FakePrompt=FakePrompt, FOOTER=FOOTER, time=clock, vim=vim)
    exec(compile(ast.Module([cls], []), str(source), "exec"), scope)
    result = []

    async def sleep(delay):
        clock.now += delay

    for text, cursor, commands in [
        ("abcdef", 2, ["right", "line_end", "delete", "left", "replace",
                       "line_start", "right", "right", "left", "clear"]),
        ("abc\ndef", 1, ["down", "up"]),
        ("0123456789abcdef", 1, ["line_end", "clear"]),
    ]:
        fp = scope["_VimPrompt"](text, cursor)
        pane = SimpleNamespace()
        frames = []
        result.append(frames)

        def observe(*_):
            xy = fp.cursor_xy()
            im = claude_input_map(fp.rows(), (), xy)
            return ps.View(im, "vim", xy, (0, False), fp.mode)

        def write(_server, _pane, data):
            frames.append([command, fp.rows(), fp.cursor_xy(), clock.now, list(data)])
            fp.feed(data)

        # 가상 시계에서 정본의 await를 끝까지 진행한다.
        original = vim.ps, vim.asyncio
        vim.ps = SimpleNamespace(**vars(ps))
        vim.ps.server_view, vim.ps._write = observe, write
        vim.ps._broadcast = lambda *_: None
        vim.asyncio = SimpleNamespace(get_running_loop=lambda: clock, sleep=sleep)
        try:
            for command in commands:
                clock.now += 0.01
                args = (None, None, pane, None, observe(), command)
                coro = (vim.edit(*args, "X") if command in ("delete", "replace")
                        else vim.select(*args, None))
                try:
                    coro.send(None)
                except StopIteration as done:
                    assert done.value
                else:
                    raise AssertionError(command)
                frames.append([command, fp.rows(), fp.cursor_xy(), clock.now, [],
                               pane._psel_cells, fp.selected])
        finally:
            vim.ps, vim.asyncio = original
    return result

# 서버 시계와 세션 교체, 실패 횟수는 정본의 접착 함수로 판정한다.
rearm = []
for sid, now in [("A", 299.9), ("A", 300.0), ("B", 0.1)]:
    p = SimpleNamespace(_psel_off=True, _psel_off_at=("A", 0.0),
                        _claude_session_id=sid, _pedit_fails=2)
    changed = pe.rearm_if_due(p, now)
    rearm.append([sid, now, changed, p._pedit_fails])
rule = "─" * 30
screens = []
for footer in [["-- INSERT --"], ["-- VISUAL --  ? for shortcuts"], ["-- VISUAL LINE --"],
               ["? for shortcuts"], ["-- NORMAL --"], ["-- INSERT -- sample"],
               ["-- VISUAL L"], ["-- VISUAL --", "-- INSERT --"], [""]]:
    for known in (True, False):
        lines = [rule, "❯ fix it", rule, *footer]
        screens.append([lines, known, vim.screen_mode(lines, 1, known), vim.uncertain_footer(lines, 1)])

dest = client / "crates/server/tests/fixtures/claude/promptedit.json"
dest.parent.mkdir(parents=True, exist_ok=True)
data = dict(scenes=scenes, rearm=rearm, screens=screens, gate=gate_fixture(), vim=vim_fixture())
dest.write_text(json.dumps(data, ensure_ascii=False, default=list, separators=(",", ":"))
                .replace('},{"name":', '},\n{"name":').replace('},{"kind":', '},\n{"kind":')
                + "\n", encoding="utf-8", newline="\n")
print(len(scenes), sum(len(s["frames"]) for s in scenes))
print([(s["name"], a[1]) for s in scenes for a in s["frames"][-1]["actions"] if a[0] == "done"])

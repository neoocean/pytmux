#!/usr/bin/env python3
"""서버 Claude 스캔 상태 기계 픽스처 — 정본 `Server._scan_claude` 를 화면마다 돌려 뽑는다.

`client/crates/server/tests/claude_scan.rs` 가 읽는다. 화면은 `gen_srv_claude_fixture.harvest` 의 실제
화면과 시험 글이고, 차례·시각·명령은 씨앗을 고정한 난수다. PTY 는 쓴 바이트만 적는 가짜라 자식 프로세스가
없고, 기록 파일·사용량·전경은 안 본다.

    python3 scripts/gen_srv_claude_scan_fixture.py [--pytmux ..]
"""
import argparse
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "crates", "server", "tests", "fixtures", "claude")
COLS, ROWS = 100, 30

IDLE = "⏺ 끝\n\n─────\n❯ \n─────\n  ? for shortcuts"
AUTO = "⏺ 끝\n\n─────\n❯ \n─────\n  ⏵⏵ auto mode on (shift+tab to cycle)"
BUSY = "> 첫 질문\n\n✽ Crunching… (3s · ↑ 1.9k tokens · esc to interrupt)\n\n─────\n❯ \n─────\n  esc to interrupt"
# 난수로는 잘 안 이어지는 길. `(지난 시간, 화면 글 또는 명령)`.
STORIES = {
    "뒷탭의 턴이 끝난다": [(0, IDLE), (1, BUSY), (.05, None), (2, IDLE), (.03, None), (.04, None), (.1, None), (1, None)],
    "스피너가 한 프레임 사라진다": [(0, BUSY), (.05, ("typed", "다음 일\r")), (.05, IDLE), (.02, BUSY), (.5, IDLE), (.04, None), (.05, None)],
    "프롬프트마다 비운다": [(0, IDLE), (.1, ("clear", True)), (.1, ("queue", "하나")), (.1, ("queue", "둘")), (.1, BUSY), (2, IDLE),
                      (.1, BUSY), (2, IDLE), (.1, BUSY), (2, IDLE), (.1, BUSY), (1, ("clear", False)), (1, IDLE)],
    "권한 모드를 돌린다": [(0, IDLE), (.1, ("perm", "plan")), (.1, None), (.1, AUTO), (.1, None),
                     (.1, IDLE.replace("? for shortcuts", "⏸ plan mode on (shift+tab to cycle)")), (.1, None)],
    "auto 가 없는 계정": [(0, IDLE), (.1, ("perm", "auto")),
                    (.1, IDLE.replace("? for shortcuts", "⏵⏵ accept edits on (shift+tab to cycle)")),
                    (.1, IDLE.replace("? for shortcuts", "⏸ plan mode on (shift+tab to cycle)")),
                    (.1, IDLE), (.1, IDLE.replace("? for shortcuts", "⏵⏵ accept edits on (shift+tab to cycle)")), (.1, None)],
    "권한 확인을 대신 누른다": [(0, AUTO), (.1, ("auto_yes", True)), (.1, None),
                       (.1, "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel · Tab to amend"), (.1, None), (.1, AUTO), (.1, None),
                       (.1, "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel · Tab to amend")],
    "이름을 바꾼다": [(0, BUSY), (.1, ("rename", "새 이름")), (1, None), (.1, ("typed", "치는 중")), (.1, IDLE), (1, ("typed", "\x7f" * 4)), (.1, IDLE)],
    "모르는 화면이 오래 간다": [(0, ("fg", True)), (.1, "낯선 화면"), (3, None), (3, None), (30, None), (30, None), (6, None), (1, IDLE), (1, "낯선 화면")],
    "끝난 뒤 다시 뜬다": [(0, BUSY), (.1, "$ "), (.5, None), (.4, None), (.2, None), (1, "$ claude"), (3, IDLE)],
}


def scenario(name, events, front, redraw, ctx):
    """정본 한 패널. `front` 가 아니면 뒷탭이다."""
    sm, model, Server, clock = ctx
    server = Server("")
    server._save_opts = lambda: None
    server.claude_auto_redraw = redraw
    pane, other = model.Pane(-1, -1, COLS, ROWS), model.Pane(-1, -1, COLS, ROWS)
    writes, redrawn, fg = [], [], [False]

    class Pty:
        def write(self, data):
            writes.append(data.decode("utf-8"))

    pane.pty = Pty()
    sess = model.Session("scan", pane)
    back = model.Tab(1, "other", model.Window(other))
    sess.tabs.append(back)
    if not front:
        sess.active_index = 1
    tab = sess.tabs[0]
    server.sessions = {"scan": sess}
    server._fg_is_claude = lambda p: fg[0]
    server._xc_refresh_prompt_anchors = lambda p: None
    server._xc_resolve_path = lambda p: None
    server._notice_fullscreen_off = lambda: None
    server._auto_redraw_pane = lambda p: redrawn.append(1)
    server._log_error = lambda *a, **k: None
    base, steps = server._claude_session_seq, []
    now = 1000.0
    for wait, what in events:
        now = clock[0] = round(now + wait, 3)
        kind, arg = what if isinstance(what, tuple) else ("screen", what)
        del writes[:], redrawn[:]
        if kind == "screen" and arg is not None:
            row = arg["cursor"] if isinstance(arg, dict) else None
            text = arg["text"] if isinstance(arg, dict) else arg
            lines = text.split("\n")[-ROWS:]
            row = row if row is not None else next((i for i, x in enumerate(lines) if x.startswith("❯")), len(lines) - 1)
            data = "\x1b[2J\x1b[H" + "\r\n".join(lines) + f"\x1b[{min(row, ROWS - 1) + 1};3H"
            pane.feed(data.encode("utf-8"))
            arg = data
        elif kind == "typed":
            server._track_prompt(pane, arg.encode("utf-8"))
        elif kind == "perm":
            keep, sess.active_index = sess.active_index, 0
            server.set_claude_perm_mode(sess, arg)
            sess.active_index = keep
        elif kind in ("clear", "queue"):
            keep, sess.active_index = sess.active_index, 0
            server.set_prompt_clear(sess, arg) if kind == "clear" else server.pc_queue_add(sess, arg)
            sess.active_index = keep
        elif kind == "auto_yes":
            server.set_claude_auto_yes(arg)
        elif kind == "rename":
            pane._pending_rename = arg
        elif kind == "seen":
            tab.has_claude_done = False
        elif kind == "fg":
            fg[0] = arg
        # 한 시각에 두 번 살핀다 — 새 출력이 없는 두 번째는 아무것도 하면 안 된다.
        changed = server._scan_claude(sess, sess.active_window, now=now)
        again = server._scan_claude(sess, sess.active_window, now=now)
        p = pane
        steps.append({
            "at": now, "kind": kind, "arg": arg, "changed": bool(changed or again), "writes": list(writes),
            "redraw": len(redrawn), "done": bool(tab.has_claude_done),
            "state": [
                p._claude, bool(getattr(p, "_claude_interrupted", False)), p._claude_usage, p._claude_model,
                p.last_prompt, list(p.pending_prompts), p._inbuf, p._perm_mode, bool(p._bypass_seen), bool(p._hdr_claude),
                bool(p._fmt_unknown), p._claude_warn if hasattr(p, "_claude_warn") else None, p._pc_phase,
                bool(p.prompt_clear_mode), list(p.prompt_clear_queue), p._claude_account, p._claude_account_full,
                bool(getattr(p, "_psel_vim", False)), (getattr(p, "_claude_session_id", None) or base) - base,
                bool(p._turn_open), bool(p._was_busy), p._idle_frames, p._perm_target,
            ],
        })
    return {"name": name, "front": front, "redraw": redraw, "steps": steps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(HERE, "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    root = os.path.abspath(a.pytmux)
    # 정본은 import 만으로도 상태 경로를 정한다. 사용자의 것을 안 보게 먼저 돌려놓는다.
    os.environ.update(PYTMUX_HOME=tempfile.mkdtemp(prefix="pytmux-scan-"), PYTMUX_CLAUDE_USAGE_API="0")
    sys.dont_write_bytecode = True
    sys.path[:0] = [root, HERE, os.path.join(root, "client", "scripts")]
    import gen_srv_claude_fixture as shared
    from pytmuxlib import model
    from pytmuxlib.claude import claude, servermixin as sm
    from pytmuxlib.server import Server

    clock = [0.0]

    class Time:
        monotonic = staticmethod(lambda: clock[0])
        time = staticmethod(lambda: clock[0])

    sm.time = Time
    ctx = sm, model, Server, clock
    texts = [t for t in sorted(shared.harvest(root)) if len(t) <= 2500 and not any(c < " " and c != "\n" for c in t)]
    known = [t for t in texts if claude.claude_state(t)]
    rng = random.Random(1041)
    out = [scenario(n, e, front, redraw, ctx) for n, e in STORIES.items() for front, redraw in ((True, "off"), (False, "idle"))]
    commands = [("typed", "안녕 하세요\r"), ("typed", "exit!"), ("typed", "\x7f"), ("perm", "plan"), ("perm", "auto"), ("perm", "bypass"),
                ("clear", True), ("clear", False), ("queue", " 다음 "), ("auto_yes", True), ("auto_yes", False), ("rename", "이름"),
                ("seen", None), ("fg", True), ("fg", False)]
    for i in range(24):
        pool = rng.sample(known, 7) + rng.sample(texts, 3) + [IDLE, BUSY, AUTO]
        events = []
        for _ in range(45):
            wait = rng.choice([.01, .02, .034, .034, .05, .07, .12, .5, 1.1, 11])
            r = rng.random()
            if r < .5:
                t = rng.choice(pool)
                n = min(len(t.split("\n")), ROWS)
                events.append((wait, {"text": t, "cursor": rng.choice([None, None, rng.randrange(n)])}))
            else:
                events.append((wait, rng.choice(commands) if r < .68 else None))
        out.append(scenario(f"난수 {i}", events, rng.random() < .5, rng.choice(["off", "idle", "corruption"]), ctx))
    shared._write(a.out, "scan.json", {"cols": COLS, "rows": ROWS, "message": Server("").prompt_clear_message, "scenes": out})


if __name__ == "__main__":
    main()

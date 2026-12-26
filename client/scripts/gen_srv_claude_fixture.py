#!/usr/bin/env python3
"""서버 Claude 판독 픽스처 — **정본 함수를 직접 불러** 기대값을 뽑는다.

`client/crates/server/tests/claude_*.rs` 가 읽는다. 말뭉치는 셋이다:

⑴ `tests/fixtures/claude/*.txt` — 실제 Claude 화면.
⑵ `tests/test_claude*.py` 등에 적힌 글 상수(회귀 시험이 이름을 든 경계 사례 전부) — AST 로 걷는다.
⑶ 여기서 만드는 경계·난수 사례(씨앗 고정 — 다시 돌려도 같은 파일이 나온다).

    python3 scripts/gen_srv_claude_fixture.py [--pytmux ..]
"""
import argparse
import ast
import datetime as dt
import glob
import json
import os
import random
import re
import sys
import tempfile
from types import SimpleNamespace

OUT = os.path.join("crates", "server", "tests", "fixtures", "claude")
NOW = dt.datetime(2026, 12, 23, 10, 30, 15, 250000)


def _write(out, name, payload):
    path = os.path.join(out, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    print(f"{name}: {os.path.getsize(path)} 바이트")


# ---- 말뭉치 ----------------------------------------------------------------

def _fold(node):
    """상수 글 · 글 목록 · `"a" + "b"` · `"\\n".join([...])` 를 글 하나로."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        parts = [_fold(e) for e in node.elts]
        return None if None in parts else "\n".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _fold(node.left), _fold(node.right)
        return None if a is None or b is None else a + b
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        a = _fold(node.left)
        if a is not None and isinstance(node.right, ast.Constant) and isinstance(node.right.value, int):
            return a * min(node.right.value, 200)
    return None


def harvest(root):
    texts = {}
    for path in sorted(glob.glob(os.path.join(root, "tests", "fixtures", "claude", "*.txt"))):
        with open(path, encoding="utf-8") as fh:
            texts[fh.read()] = "real:" + os.path.basename(path)
    names = sorted(glob.glob(os.path.join(root, "tests", "test_claude*.py"))) + [
        os.path.join(root, "tests", n)
        for n in ("test_usage_api.py", "test_auto_mode.py", "test_context_hygiene.py", "test_prompt_replace.py")]
    for path in names:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)}
        for node in ast.walk(tree):
            text = None if id(node) in docs else _fold(node)
            if text and 4 <= len(text) <= 6000:
                texts.setdefault(text, os.path.basename(path))
    # 시험에 적힌 실제 계정은 픽스처에 안 싣는다(글자 수는 같다 - 별칭 규칙이 길이를 본다).
    return {re.sub(r'(?i)woojin', 'sample', t): src for t, src in texts.items()}


EXTRA = [
    "used 98% context used\n(1M context)", "Context left until auto-compact: 7%", "12% until auto-compact",
    "12% remaining 200k context", "auto compact in 3%", "150% context used", "999% remaining", "45k tokens (1M context)",
    "↑ 1.9k tokens ↓ 2.5k tokens", "↓ 0.5 tokens", "↓ 1.5 tokens ↑ 2.5 tokens", "↑ 1.2.3 tokens · ↓ 1,234 tokens", "1 token",
    "Opus 4.8 (1M context)", "claude-sonnet-4-5-20250929", "Sonnet 255", "Current week (Sonnet only)", "opus-4-10 /model",
    "Set the AI model for Claude Code (currently Opus 4.8)", "Set model to  claude-fable-5 now", "model: sonnet",
    "  Model:            Opus 4.8", "ANTHROPIC_MODEL:  opus", "Fable 5 · Claude Max", "ſonnet 4.5 (1M context)",
    "ab@corp.co's Organization", "abc@corp.co’s  Organization", "user@example.com's Organization",
    "Login: abcd@corp.io", "Account: git@github.com:u/r", "email someone at x@y.com", "E-mail: a.b+c@x.test",
    "logged in as qq@corp.kr", "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel · Tab to amend",
    "Do you want to proceed?\n> 1. Yes\n  2. No\n\nEsc to cancel", "Do you want to proceed?\n  1. Yes\n❯ 2. No\n\nEsc to cancel",
    "+ Do you want to proceed?\n+ ❯ 1. Yes\n+   2. No\n+ Esc to cancel", "Do you want to proceed?\n❯ 1. Yes, and don't ask\n  2. No\nEsc to cancel",
    "│ Do you want to run?  │\n│ ❯ 1. Yes │\n│ 2. No │\nesc to cancel", "limit reached", "You've hit your weekly limit", "> usage limit reached",
    "12 + usage limit reached", "/usage-credits hit a limit", "Context limit reached · /compact or /clear to continue",
    "✽ Crunching… (38s · ↑ 1.9k tokens)", "… (2m 17s", "* 생각…", "· Baking…", "still   thinking", "⏵⏵ x", "ctrl+t (interrupt)",
    "질문이 있나요？\n> \n? for shortcuts", "정말?\n────\n❯ \n────", "❯ 1) 네", "abc?\n│ > hi │", "a\x0bb?\x1c", "Interrupted · What\n❯ 새 글", "Interrupted by user\n────\n❯ 새 글",
    "⏸ plan", "line\n" * 5 + "plan mode on\n\n\n", "plan mode on\n1\n2\n3", "? for shortcuts", "/help for help", "shift+tab to cycle",
    "> 가\n1\n2\n3", "> 가나\n1\n2\n3\n", "│ > 네모  │\n1\n2\n3", "  >  두 칸  \n1\n2\n3",
]


def screens(root, claude):
    texts = harvest(root)
    for t in EXTRA:
        texts.setdefault(t, "extra")
    # 아무 데나 자르고 이어 붙인 것 — 문구가 섞인 화면에서도 같은 답이어야 한다.
    rng = random.Random(1041)
    pool = sorted(texts)
    for _ in range(400):
        lines = [ln for t in rng.sample(pool, 3) for ln in t.split("\n")]
        k = rng.randrange(1, 12)
        at = rng.randrange(len(lines))
        texts.setdefault("\n".join(lines[at:at + k]), "mix")
    cases, silent = [], 0
    for text, src in texts.items():
        acct = claude._resolve_account(text)
        r = {
            "limit": claude.claude_limit(text), "busy": claude.claude_busy_signal(text, text.lower()),
            "state": claude.claude_state(text), "interrupted": claude.claude_interrupted(text),
            "hardstop": claude.claude_context_hardstop(text), "usage": claude.claude_usage(text),
            "running": claude.claude_running_tokens(text), "model": claude.claude_model(text),
            "badge": claude.claude_model_badge(text), "ctx": claude.claude_context_pct(text),
            "feedback": claude.claude_feedback_prompt(text), "welcome": claude.claude_welcome(text),
            "managed": claude.claude_managed_settings_yes(text), "auto_yes": claude.claude_auto_yes_ready(text),
            "account": list(acct) if acct else None, "prompt": claude.claude_prompt(text),
            "marks": claude.claude_prompt_marks(text.splitlines()), "panel": claude.claude_select_panel(text),
            "awaiting": claude.claude_awaiting_answer(text), "perm": claude.claude_perm_mode(text),
            "perm_tail": claude.claude_perm_mode(text, anchored=True), "tail": claude.footer_tail(text, 2),
        }
        loud = {k: v for k, v in r.items() if not (v is None or v is False or v == []) and k != "tail"}
        if not loud:
            silent += 1
            if silent > 150:        # 아무 신호도 없는 글은 대조군으로 조금만
                continue
        loud["tail"] = r["tail"]
        cases.append({"src": src, "text": text, "want": loud})
    return {"cases": cases}


def misc(claude):
    resets = ["6:59pm (Asia/Seoul)", "7pm", "12am", "12pm", "10:30am", "10:31am", "14:30", "9:05", "99pm", "13pm", "Jun 13 at 3am (Asia/Seoul)",
              "Jan 2", "Jan 2 at 12am", "Feb 30 at 1am", "Feb 29", "December 24 at 11:59 PM", "Dec 1 at 25", "May 5 at 7:61am", "Jun. 7 at 9", "none", "",
              "resets Dec 22 at 9am", "JUL 1 AT 12PM"]
    out = []
    for now in (NOW, dt.datetime(2026, 1, 3, 23, 59, 59), dt.datetime(2028, 2, 29, 0, 0, 0)):
        for r in resets:
            ts = claude.parse_reset_ts(r, now)
            out.append([now.isoformat(), r, None if ts is None else dt.datetime.fromtimestamp(ts).isoformat()])
    fmt = [[list(a), list(claude.fmt_unknown_update(*a))] for a in (
        (None, True, True, 5.0, 3.0), (None, False, False, 5.0, 3.0), (None, False, True, 5.0, 3.0),
        (2.0, False, True, 5.0, 3.0), (2.5, False, True, 5.0, 3.0), (2.0, True, True, 5.0, 3.0), (None, False, True, 5.0, 0.0))]
    return {"resets": out, "fmt_unknown": fmt}


# ---- 입력칸 ----------------------------------------------------------------

def _map_out(m):
    return {"text": m.text, "clusters": list(m.clusters), "cells": [list(c) for c in m.cells], "cursor": m.cursor,
            "lossy": sorted(m.lossy), "folds": [list(f) for f in m.folds], "ambig": sorted(m.ambig)}


def _grid(claude, line, cols):
    """문자열 → 격자 칸(서버 화면 모델과 같은 폭 규칙) — 오른쪽을 빈 칸으로 채운다."""
    _line, col_at, starts, _rev = claude._row_grid(line)
    cells = [""] * col_at[-1]
    bounds = sorted(starts) + [len(line)]
    for a, b in zip(bounds, bounds[1:]):
        cells[col_at[a]] = line[a:b]
    return cells + [" "] * (cols - len(cells))


def input_maps(root, claude, cellwidth, fake):
    cases = []

    def add(lines, wrap, cursor, *, cells=False, reverse=None):
        rows = [_grid(claude, ln, 0) for ln in lines] if cells else lines
        kw = {}
        if reverse is not None:
            class Cell:
                def __init__(self, data, rev):
                    self.data, self.reverse = data, rev
            rows = [[Cell(d, [x, y] in reverse) for x, d in enumerate(r)] for y, r in enumerate(rows)]
            kw["reverse_cursor"] = True
        cy = cursor[1] if cursor else None
        cases.append({"lines": lines, "grid": cells, "reverse": reverse, "wrap": wrap, "cursor": cursor,
                      "want": _map_out(claude.claude_input_map(rows, wrap, tuple(cursor) if cursor else None, **kw)),
                      "box": claude.claude_input_box(lines, wrap, cy), "region": claude.claude_input_region(lines, cy),
                      "holds": claude.claude_box_holds_cursor(lines, cy)})

    with open(os.path.join(root, "tests", "fixtures", "claude", "input_map.json"), encoding="utf-8") as fh:
        for c in json.load(fh)["cases"]:
            cur, wrap = c.get("cursor"), list(c.get("wrap", ()))
            add(c["lines"], wrap, cur)
            add(c["lines"], wrap, cur, cells=True)
            if c.get("reverse"):
                add(c["lines"], wrap, cur, cells=True, reverse=[list(r) for r in c["reverse"]])
    sys.path.insert(0, os.path.join(root, "client", "scripts"))
    import gen_prompt_box_fixture as box
    for c in box.SYNTHETIC:
        cy = c["cursor"]
        for x in (None, 0, 3, 7, 30):
            add(c["lines"], c["wrap"], None if cy is None else [x, cy], cells=x == 7)
    for path in sorted(glob.glob(os.path.join(root, "tests", "fixtures", "claude", "*.txt"))):
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        for y in [None] + list(range(len(lines))):
            add(lines, [], None if y is None else [2, y])

    rng = random.Random(1041)
    words = ["a", "to", "the", "fix", "한글", "입력칸", "function", "⚠️", "👨‍👩‍👧", "x" * 9, "가" * 12, "y" * 30, "z" * 47, "", "é", "🇰🇷", "[Image #1]", "(b)"]
    aligns = []
    for n in range(180):
        width = rng.choice([24, 25, 26, 31, 40])
        text = "".join(rng.choice(words) + rng.choice([" ", " ", " ", "\n", "  "]) for _ in range(rng.randrange(1, 14)))
        if n % 3:
            text = text.rstrip()
        p = fake.FakePrompt(text, rng.randrange(len(text) + 1), width=width)
        rows = p.rows()
        add(rows, [], list(p.cursor_xy()), cells=n % 4 == 0)
        # 접힘 맞추기 — 편집 전후 화면을 흉내 낸다: 원래 글과, 접힌 자리만 흔든 기대 글.
        m = claude.claude_input_map(rows, (), p.cursor_xy())
        if m.text is None:
            continue
        exp = list(rng.choice([text, m.text]))
        for i in range(len(exp)):
            if exp[i] in " \n" and rng.random() < 0.15:
                exp[i] = rng.choice([" ", "\n", ""])
        exp = "".join(exp)
        xf = [[i, rng.choice([" ", "", "?"])] for i in range(len(exp)) if exp[i] in " \n" and rng.random() < 0.3]
        got, shift = claude.fold_align(m, exp, [tuple(x) for x in xf])
        offs = sorted(claude.fold_offsets(m).items())
        aligns.append({"case": len(cases) - 1, "expected": exp, "xfolds": xf, "text": got,
                       "shifts": [shift(o) for o in range(len(m.text) + 1)], "offsets": [list(o) for o in offs],
                       "ambig": sorted(claude.fold_ambig_offsets(m)), "rows_text": claude.fold_rows_text(m),
                       "spots": [[c, w] for c in range(len(m.clusters) + 1) for w in range(max(0, c - 2), c + 1)
                                 if claude.same_spot(m, c, w)]})
    joins = []
    code = {None: 0, " ": 1, "": 2}
    for w in (0, 20, 21):
        for uw in range(max(0, w - 6), w + 3):
            for lw in range(0, w + 3, 4):
                for uword in {0, 1, uw // 2, max(uw - 1, 0), uw, w}:
                    for a, b in ((1, 1), (2, 2), (1, 2), (1, 0)):
                        args = (uw, a, uword, lw, b, w)
                        joins.append([*args, code[claude.fold_join(*args)], int(claude.fold_ambiguous(*args))])
    widths = [[c, o, claude.claude_fold_width(c, o)] for c in (0, 5, 21, 22, 23, 24, 25, 108) for o in (0, 2, 4, 30)]
    return {"cases": cases, "aligns": aligns, "joins": joins, "widths": widths}


# ---- 누르는 자리 · 배지 · 판 -------------------------------------------------

def zones(root, claude, footerzones):
    lines = ["  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt", "  ⏸ plan mode on (shift+tab to cycle)", "⏵⏵ bypass  permissions on",
             "한글 앞 ⏵⏵ accept edits is on  · Remote Control active", "Remote Control active  ", "", "   ", "✽ 생각… (3s · ESC TO INTERRUPT)", "⏵⏵ auto mo",
             "  auto-accept edits", "shift+tab to cycle", "plan mode only", "👍 esc to interrupt", "auto mode once ⏵⏵", "\x1c⏵⏵ x"]
    rng = random.Random(7)
    cases = [[["" if k == i else ln for k, ln in enumerate(lines)], [1, 2, 80, 40]] for i in range(3)]
    for _ in range(120):
        cases.append([rng.choices(lines, k=rng.randrange(1, 5)), [rng.randrange(9), rng.randrange(9), rng.choice([6, 20, 80]), rng.randrange(1, 5)]])
    for path in sorted(glob.glob(os.path.join(root, "tests", "fixtures", "claude", "*.txt"))):
        with open(path, encoding="utf-8") as fh:
            cases.append([fh.read().splitlines(), [0, 1, 120, 100]])
    out = []
    for ls, box in cases:
        got = footerzones.scan_pane(ls, *box)
        out.append({"lines": ls, "box": box, "want": [[k, *got[k]] for k in footerzones.PRIORITY if k in got]})
    return {"cases": out, "opens": footerzones.OPENS, "sends": footerzones.SENDS}


def badges(i18n, statusbadges):
    rng = random.Random(11)
    pick = {
        "claude_active": [True, True, True, False, None, 1, 0], "claude_model": [None, "", "Opus 4.8", "Fable 5"],
        "claude_usage": [None, "", "ctx 45k", "12k tokens", "ctx", 3], "tok5h_pct": [None, 0, 3.9, 99.99, 140, -2, "7", 12],
        "tok7d_pct": [None, None, 0, 55, 100.5, "x"], "week_sonnet_pct": [None, None, 41.5, 0],
        "claude_warn": [None, None, "", "⚠ 토큰 경고", "그냥 경고", "⚠딱 붙음", "⚠ "], "claude_warn_kind": [None, "fmt_unknown", "limit"],
    }
    out = []
    for n in range(160):
        fields = {k: rng.choice(v) for k, v in pick.items() if rng.random() < 0.9}
        loc = ("ko", "en")[n % 2]
        i18n.set_locale(loc)
        out.append({"locale": loc, "fields": fields, "want": statusbadges.badges(fields)})
    i18n.set_locale("ko")
    return out


def specs(root, i18n, screenspec, detail):
    out = {"queue": [], "perm": [], "rc": [], "detail": [], "action": []}

    def session(**kw):
        pane = SimpleNamespace(id=3, **kw)
        return SimpleNamespace(active_window=SimpleNamespace(active_pane=pane, pane_by_id=lambda pid: pane if pid == 3 else None))

    with open(os.path.join(root, "client", "crates", "claude", "tests", "fixtures", "session.jsonl"), encoding="utf-8") as fh:
        log = fh.read().splitlines(keepends=True)
    for loc in ("ko", "en"):
        i18n.set_locale(loc)
        for queue, sel in (([], 0), (["/clear", "한글 명령"], 1), (["a"], -3)):
            out["queue"].append([loc, queue, sel, screenspec._pc_queue_spec(None, session(prompt_clear_queue=queue), sel)])
        for cur in (None, "", "auto", "accept", "default", "plan", "bypass", "딴것"):
            for seen in (False, True):
                out["perm"].append([loc, cur, seen, screenspec._perm_spec(None, session(_perm_mode=cur, _bypass_seen=seen), None)])
        out["rc"].append([loc, screenspec._rc_spec(None, None, None)])
        for n in range(len(log) + 1):
            out["detail"].append([loc, n, [t for t, _kind in detail.detail_lines("".join(log[:n]))]])
    i18n.set_locale("ko")
    calls = []
    server = SimpleNamespace(
        pc_queue_clear=lambda sess: calls.append(["clear"]),
        set_claude_perm_mode=lambda sess, target, pane: calls.append(["perm", target, pane]),
        toggle_claude_remote=lambda sess, pane: calls.append(["rc", pane]))
    for sid in (*screenspec.IDS, "claude-detail", "token-log", "prompt-clear-queue"):
        for do in ("close", "clear", "apply", "toggle", "", None):
            for picked in (None, "  plan ", "auto"):
                for state in ({}, {"claude_perm_pane": 7, "claude_rc_pane": 9}):
                    req = {"id": sid, "do": do, "row": 2, "input": picked, "state": state}
                    calls.clear()
                    got = screenspec.action(server, session(prompt_clear_queue=[]), req)
                    out["action"].append([req, None if got is None else
                                          {"calls": list(calls), "t": got["t"], "selected": got.get("selected")}])
    return out


def pane_state(panestate):
    fresh, dirty = SimpleNamespace(), SimpleNamespace()
    panestate.init_pane(fresh)
    panestate.init_pane(dirty)
    saved = {"_claude": "busy", "_claude_usage": "ctx 45k", "last_prompt": "한글", "_claude_session_id": 4,
             "prompt_clear_mode": True, "pending_prompts": ["a", "b"]}
    panestate.restore(dirty, {**saved, "_tok_state": 3})
    filled = panestate.serialize(dirty)
    panestate.reset_pane(dirty)
    return {"fresh": panestate.serialize(fresh), "saved": saved, "restored": filled, "after_reset": panestate.serialize(dirty)}


# ---- 세션 기록 ---------------------------------------------------------------

def _events(rng, n):
    texts = ["첫 프롬프트", "여러\n줄  글", "  ", "[Request interrupted by user]", "<system-reminder>안내</system-reminder>",
             "<command-name>/model</command-name><command-args> opus </command-args>", "<command-name> /clear </command-name>\n<command-args></command-args>",
             "<local-command-stdout>Set model\x1b[1m to opus</local-command-stdout>", "<local-command-stdout> </local-command-stdout>",
             "<task-notification><summary>\n 작업 \x07완료</summary></task-notification>", "<task-notification>요약 없음", "a\x1b[31mred\ttab", "긴" * 3,
             "<local-command-caveat>x</local-command-caveat>"]
    inputs = [{"command": "ls -la\nsecond"}, {"file_path": "/a/b", "description": "d"}, {"pattern": "  "}, {"query": "q" * 200}, {"plan": "1. 가\n2. 나"}, {}, "글", None]
    results = ["본문", "The user doesn't want to proceed with this", [{"type": "text", "text": " Permission for this action was denied"}],
               [{"type": "text", "text": "a"}, {"type": "image"}, "x"], None, "quoted: The user doesn't want to proceed"]
    ids, out = [], []
    for i in range(n):
        kind = rng.random()
        if kind < 0.45:
            text = rng.choice(texts)
            blocks = rng.choice([text, text, [{"type": "text", "text": text}], [{"type": "text", "text": text}, {"type": "image"}], 5])
            ev = {"type": "user", "message": {"content": blocks}, "timestamp": f"2026-12-01T00:00:{i % 60:02}Z"}
            ev.update(rng.choice([{}, {}, {}, {}, {"isMeta": True}, {"isSidechain": True}]))
        elif kind < 0.75:
            tid = f"t{i}"
            ids.append(tid)
            ev = {"type": "assistant", "message": {"content": rng.sample([
                {"type": "text", "text": rng.choice(["답 하나", " ", "둘째\n답\x00"])}, {"type": "thinking", "thinking": "x"},
                {"type": "tool_use", "id": tid, "name": rng.choice(["Bash", "N" * 70, "Re\x1bad"]), "input": rng.choice(inputs)}], rng.randrange(1, 4))}}
        else:
            tid = rng.choice(ids) if ids else "none"
            ev = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": rng.choice(results),
                                                           "is_error": rng.choice([True, False, None])}]}}
        out.append(json.dumps(ev, ensure_ascii=False))
        if rng.random() < 0.05:
            out.append(rng.choice(["{broken", "[]", "3", "", '{"type":"user"}', '{"type":"summary","message":{}}']))
    return out


def turn_logs(root, turns):
    with open(os.path.join(root, "client", "crates", "claude", "tests", "fixtures", "session.jsonl"), encoding="utf-8") as fh:
        logs = [fh.read().split("\n")]
    rng = random.Random(704)
    logs += [_events(rng, n) for n in (3, 8, 20, 20, 40, 40, 80, 700)]
    out = []
    for lines in logs:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.jsonl")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write("".join(ln + "\n" for ln in lines))
            f = turns.TurnFile(path)
            prompts = f.refresh_prompts(None)
            out.append({"lines": lines, "turns": [t.as_dict() for t in f.turns], "prompts": list(prompts)})
    return out


def metas(turns, claude):
    """기록의 마지막 응답이 말한 모델·컨텍스트(pytmux-1107). 화면이 말하지 않을 때 상태줄이 쓰는 값이다."""
    def said(model, sidechain=False, **usage):
        ev = {"type": "assistant", "message": {"model": model, "usage": usage, "content": [{"type": "text", "text": "답"}]}}
        if sidechain:
            ev["isSidechain"] = True
        return json.dumps(ev, ensure_ascii=False)

    ask = json.dumps({"type": "user", "message": {"content": "질문"}})
    logs = [
        [ask],
        [said("claude-fable-5-2", input_tokens=12, cache_creation_input_tokens=3000, cache_read_input_tokens=181309, output_tokens=900)],
        [ask, said("claude-opus-4-8", input_tokens=4), said("claude-haiku-4-5-20251001", input_tokens=1500, cache_read_input_tokens=0)],
        # 서브에이전트·합성 응답·깨진 값은 직전 값을 못 바꾼다.
        [ask, said("claude-sonnet-5", cache_read_input_tokens=999499), said("claude-haiku-4-5", True, input_tokens=77),
         said("<synthetic>", input_tokens=0, output_tokens=0), said("claude-opus-5", input_tokens="많다", cache_read_input_tokens=-5),
         json.dumps({"type": "assistant", "message": {"model": "claude-opus-5", "content": []}}),
         json.dumps({"type": "assistant", "message": {"model": 7, "usage": {"input_tokens": 9}, "content": []}}), "{broken"],
        [said("claude-opus-4-8[1m]", input_tokens=2, cache_read_input_tokens=1234565)],
        [said("gpt-oss", input_tokens=50000)],
        [said("claude-opus-5", input_tokens=True, cache_creation_input_tokens=2.5, cache_read_input_tokens=640)],
    ]
    out = []
    for lines in logs:
        p = turns.TurnParser()
        p.feed_lines(lines)
        m = p.meta
        out.append({"lines": lines, "meta": list(m) if m else None,
                    "model": claude.claude_model_from_id(m[0]) if m else None,
                    "ctx": claude.ctx_tokens_text(m[1]) if m else None})
    ids = ["claude-fable-5-2", "claude-opus-4-8", "claude-haiku-4-5-20251001", "claude-3-5-sonnet-20241022", "claude-opus-4-8[1m]",
           "claude-sonnet-5-20270101[1m]", "claude-opus-5[1m]-20270101", "claude-opus-5[]", "claude-opus-5[" + "x" * 17 + "]",
           "claude-opus-5-2027010", "claude-", "claude-zebra-9", "<synthetic>", "opus-5", "", "Claude-opus-5"]
    counts = [0, 1, 499, 500, 1499, 1500, 184321, 999499, 999500, 1049999, 1050000, 1234567, 19950000]
    return {"logs": out, "ids": [[i, claude.claude_model_from_id(i)] for i in ids],
            "counts": [[n, claude.ctx_tokens_text(n)] for n in counts]}


def encodes(transcript):
    trees = [[[10, 1, "zsh"], [11, 10, "node"], [12, 11, "Claude"], [13, 1, "claude"]], [[2, 1, "x"], [1, 2, "y"]], [[5, 1, "vim"], [6, 5, "claude.exe"], [7, 1, "claude"]], []]
    return {"names": [[p, transcript.encode_project_name(p)] for p in (
                "/Users/me/a.b", "C:\\Users\\me\\한글 폴더", "D:\\p4\\x_y-z", "", "//unc/share.v2", "C:/Users/LONGNA~1/x")],
            "trees": [[t, 1, transcript.claude_descendant_pid(1, lambda t=t: t)] for t in trees]}


def usage_api(api):
    now = 1_800_000_000.0
    times = [None, "", "2027-01-15T07:59:59Z", "2027-01-15T08:00:00Z", "2027-01-15T08:00:01+00:00", "2027-01-15T17:00:00.123456789+09:00",
             "2027-01-15T17:00:00.9+09:00", "2027-01-15 08:00:00", "2027-01-15T08:00:01", "2027-01-16", "bad", "2027-13-01T00:00:00Z", 5]
    pcts = [None, True, 0, 0.5, 1.5, 2.5, 41.4, 99.5, 100, 180, -3, "9", 1e18]
    usage = [[raw, api.to_usage(raw, now)] for raw in (
        [], None, "x", {}, {"other": 1}, {"five_hour": None}, {"five_hour": 3, "seven_day": {"utilization": 7}},
        {"seven_day_opus": {"utilization": 7}}, {"five_hour": {"utilization": 3}, "seven_day": {"utilization": 4}, "seven_day_sonnet": {"utilization": 5}})]
    usage += [[raw, api.to_usage(raw, now)] for raw in ({"five_hour": {"utilization": 33, "resets_at": t}} for t in times)]
    usage += [[raw, api.to_usage(raw, now)] for raw in ({"seven_day": {"utilization": p}} for p in pcts)]

    def kind(call):
        try:
            return ["ok", call()]
        except api.UsageApiError as e:
            return [e.kind, str(e)]

    creds = []
    oauth = [{"accessToken": "fake", "expiresAt": e} for e in ((now + 30) * 1000, (now + 30.5) * 1000, 0, -5, None, True, "x")]
    for raw in ["", "{", "[]", "{}", '{"claudeAiOauth":3}', '{"claudeAiOauth":{"accessToken":""}}', '{"claudeAiOauth":{"accessToken":7}}'] + [
            json.dumps({"claudeAiOauth": o}) for o in oauth]:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, ".credentials.json"), "w", encoding="utf-8") as fh:
                fh.write(raw)
            creds.append([raw, kind(lambda: api.access_token(now, tmp, keychain=lambda: None))])
    seen = {}

    class Reply:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return self.body

    def fetch(status, body):
        def opener(req, timeout):
            seen.update(url=req.full_url, timeout=timeout, headers={k.lower(): v for k, v in req.header_items()})
            if status != 200:
                raise api.urllib.error.HTTPError(req.full_url, status, "x", {}, None)
            return Reply(body.encode())

        def run():
            u = api.to_usage(api.fetch_raw("fake", opener=opener), now)
            if u is None:
                raise api.UsageApiError("shape", "no known window")
            return u
        return kind(run)
    replies = [[s, b, fetch(s, b)] for s, b in ((200, '{"five_hour":{"utilization":12}}'), (200, "<html>"), (200, "[1]"), (200, '{"x":1}'),
                                               (401, ""), (403, ""), (404, ""), (429, ""), (500, ""))]
    accounts = []
    for raw in ("", "[]", "{}", '{"oauthAccount":3}', '{"oauthAccount":{"emailAddress":" abcdef@corp.example.test "}}',
                '{"oauthAccount":{"emailAddress":"@x"}}', '{"oauthAccount":{"emailAddress":"a@"}}', '{"oauthAccount":{"emailAddress":"none"}}',
                '{"oauthAccount":{"emailAddress":"ab@c.test"}}'):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CLAUDE_CONFIG_DIR"] = tmp      # 이 상자의 진짜 계정 파일을 안 보게
            with open(os.path.join(tmp, ".claude.json"), "w", encoding="utf-8") as fh:
                fh.write(raw)
            alias, full = api.account_alias(tmp)
            accounts.append([raw, [full, alias] if full else None])
            del os.environ["CLAUDE_CONFIG_DIR"]
    return {"now": now, "usage": usage, "creds": creds, "request": seen, "replies": replies, "accounts": accounts}


# ---- 턴 경계 -----------------------------------------------------------------

def blocks(claude, pb, Screen, line_text):
    rng = random.Random(21)
    rule = "─" * 24
    pool = ["❯ 첫 번째 작업을 해줘", "> 인용", "❯ Compare the identically named file", "❯ Compare the identically wrong file", "❯ 1. Yes", "  2. No",
            "Enter to select · Esc to cancel", "⏺ 답", "● 끝", "  이어지는 줄", "", "", rule, "❯ ", "❯ 가", "❯ /model opus", "  ⎿  Interrupted · What should Claude do?",
            "Interrupted by user", "❯ 같은 글", "❯ 같은 글", "❯ a\x9fb " + "긴 글 " * 12, "⏺", "❯ 한글한글한글 한글한글한글 한글", "본문 " * 9, "❯ ab"]
    out = []
    for n in range(260):
        cols, lines = rng.choice([20, 26, 40]), rng.choice([5, 9, 16])
        screen = Screen(cols, lines, history=rng.choice([8, 200]))
        pane = SimpleNamespace(screen=screen, _claude=rng.choice(["idle", "busy", "limit", "idle", None if n % 9 == 0 else "idle"]), _feed_seq=0)

        def put(texts):
            for text in texts:
                screen.draw(text)
                screen.linefeed()
                screen.cursor.x = 0
        said = rng.choices(pool, k=rng.randrange(1, 30))
        put(said)
        if n % 4 == 0:
            pb.latch_clear(pane)
        more = rng.choices(pool, k=rng.randrange(0, 12))
        put(more)
        if n % 3 == 0:
            put(["", rule, "❯ 제안 글", rule, "  ? for shortcuts"][: rng.randrange(3, 6)])
        typed = [" ".join(t[1:].split()) for t in said + more if t[:1] in ("❯", ">") and len(t) > 2]
        prompts = None
        if n % 2:
            prompts = [t if rng.random() < 0.8 else t + " 더" for t in typed if rng.random() < 0.8]
            pane._claude_anchor_prompts = tuple(prompts)
        history = [t for t in typed if rng.random() < 0.9]
        pane._ph_history, pane._ph_ids = history, [100 + i for i in range(len(history))]
        screen.cursor.hidden = rng.random() < 0.5
        if rng.random() < 0.5:
            screen.cursor.y = rng.randrange(lines)
        want = pb._build_wire(pane)
        state = getattr(pane, pb._ATTR, None)
        grid = list(screen.history.top) + [screen.buffer[y] for y in range(lines)]
        rows = []
        for ln in grid:
            full = line_text(ln, 0, cols - 1)
            text = full.rstrip()
            rows.append([text, len(full) - len(text), int(bool(getattr(ln, "wrapped", False))), int(cols - 1 in ln and ln[cols - 1].data == " ")])
        base = len(screen.history.top)
        out.append({"rows": rows, "base": base, "cursor": None if screen.cursor.hidden else base + screen.cursor.y, "claude": pane._claude,
                    "prompts": prompts, "history": [[t, i] for t, i in zip(history, pane._ph_ids)],
                    "clear": sorted(r - state.origin for r in state.clear_rows) if state else [], "want": want})
    match = []
    for _ in range(300):
        words = [rng.choice(["가나", "가나다라", "가나다라마", "abcd", "abcd ef", "abcd ef gh", "x"]) for _ in range(rng.randrange(1, 8))]
        cands = []
        for _ in range(rng.randrange(0, 7)):
            text = rng.choice(words + ["없는 글", ""])
            cands.append([text, sorted({i for i, c in enumerate(text) if c == " " and rng.random() < 0.7})])
        match.append([cands, words, pb._unique_matches([(t, set(h)) for t, h in cands], words)])
    return {"cases": out, "match": match}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    if not os.path.isfile(os.path.join(root, "pytmuxlib", "claude", "claude.py")):
        sys.exit(f"pytmux 저장소를 못 찾았다: {root}")
    os.environ.pop("PYTMUX_CLAUDE_MODEL_FAMILIES", None)
    sys.path[:0] = [root, os.path.join(root, "tests")]
    from pytmuxlib import cellwidth
    from pytmuxlib.claude import claude
    import _fake_prompt as fake
    os.makedirs(args.out, exist_ok=True)
    _write(args.out, "screens.json", screens(root, claude))
    _write(args.out, "misc.json", misc(claude))
    _write(args.out, "input_map.json", input_maps(root, claude, cellwidth, fake))

    from pytmuxlib import i18n
    from pytmuxlib.claude import detail, footerzones, panestate, promptblocks, screenspec, statusbadges, transcript, turns, usageapi
    from pytmuxlib.model import line_text
    from pytmuxlib.nativescreen import NativeScrollbackScreen
    _write(args.out, "panels.json", {"zones": zones(root, claude, footerzones), "badges": badges(i18n, statusbadges),
                                     "specs": specs(root, i18n, screenspec, detail), "pane": pane_state(panestate)})
    _write(args.out, "records.json", {"turns": turn_logs(root, turns), "paths": encodes(transcript), "api": usage_api(usageapi),
                                      "meta": metas(turns, claude)})
    _write(args.out, "blocks.json", blocks(claude, promptblocks, NativeScrollbackScreen, line_text))


if __name__ == "__main__":
    main()
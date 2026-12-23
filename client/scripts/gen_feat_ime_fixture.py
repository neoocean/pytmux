#!/usr/bin/env python3
"""정본 한/영 기능(`pytmuxlib/ime`)의 서버 쪽 답을 뽑는다(pytmux-1040).

교정 요청 읽기·화면 대조·단말 모드 게이트·회신과 배지의 자리다. 화면은 바이트를 진짜 `Pane` 에 먹여
만든다. `crates/server/tests/feat_ime.rs` 가 같은 바이트로 맞댄다.

    python3 scripts/gen_feat_ime_fixture.py [--pytmux ..]
"""

import argparse
import itertools
import json
import os
import sys
import types

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "ime.json")

REQUESTS = [
    {"pane": 1, "expect": "dkssud", "replace": "안녕", "then": " "},
    {"pane": 1, "expect": "dkssud"},
    {"pane": 1, "expect": "a", "replace": None, "then": 5, "fallback": "\x7f"},
    {"pane": 1, "expect": "안녕 ", "replace": "dkssud", "then": " ", "fallback": "\x7f", "wait_ms": 9999},
    {"pane": 1, "expect": "a", "wait_ms": -4}, {"pane": 1, "expect": "a", "wait_ms": 20.9},
    {"pane": 1, "expect": "a", "wait_ms": True}, {"pane": 1, "expect": "a", "wait_ms": "3"},
    {"pane": 1, "expect": "a", "wait_ms": None}, {"pane": 1, "expect": "a", "wait_ms": 1e300},
    {"pane": 1, "expect": "a", "check_left": True, "check_prompt": True},
    {"pane": 1, "expect": "a", "check_left": 1}, {"pane": 1, "expect": "a", "check_prompt": None},
    {"pane": True, "expect": "a", "then": " "}, {"pane": "1", "expect": "a"}, {"pane": 1.0, "expect": "a"},
    {"expect": "a", "then": "x"}, {"pane": 1, "expect": ""}, {"pane": 1, "expect": "   ", "then": " "},
    {"pane": 1, "expect": "a\tb"}, {"pane": 1, "expect": "a\x7f"}, {"pane": 1, "expect": "a\x9f"},
    {"pane": 1, "expect": "a\xa0"}, {"pane": 1, "expect": "e\u0301"}, {"pane": 1, "expect": "a", "replace": "\x1b[A"},
    {"pane": 1, "expect": "a", "replace": 3}, {"pane": 1, "expect": "x" * 128}, {"pane": 1, "expect": "x" * 129},
    {"pane": 1, "expect": "가" * 128, "replace": "나" * 128}, {"pane": 1, "expect": ["a"]},
    {"pane": 1, "expect": "a", "id": 7}, {"pane": 1, "expect": "a", "id": "가" * 64},
    {"pane": 1, "expect": "a", "id": "x" * 65}, {"pane": 1, "expect": "a", "id": True},
    {"pane": 1, "expect": "a", "id": 1.5}, {"pane": 1, "expect": "a", "id": None},
    {"pane": 1, "expect": "a", "_req_token": 140000000001}, {"pane": 1, "expect": "a", "_req_token": True},
    {"pane": 1, "expect": "a", "_req_token": "9"}, {},
]

# (폭, 높이, 바이트, expect 들)
SCREENS = [
    (20, 4, "$ dkssud", ["dkssud", "ssud", "$ dkssud", "xkssud", "d", " dkssud", "  $ dkssud"]),
    (20, 4, "C:\\> dkssud", ["dkssud"]),
    (20, 4, "$ 안녕 ", ["안녕 ", "녕 ", "안녕"]),
    (20, 4, "$ 안녕", ["안녕", "녕", "$ 안녕"]),
    (20, 4, "가dk", ["dk"]), (20, 4, "_dk", ["dk"]), (20, 4, "-dk", ["dk"]), (20, 4, "Ⅷdk", ["dk"]),
    (20, 4, "\u00b2dk", ["dk"]), (20, 4, "e\u0301dk", ["dk"]),
    (20, 4, "dk", ["dk"]), (20, 4, "aaa\r\ndk", ["dk"]),
    (6, 3, "$ dkssudrk", ["dkssudrk", "udrk", "rk"]),       # 소프트 랩
    (6, 3, "$ dkss", ["dkss"]),                               # 줄바꿈 대기(커서 = 폭)
    (6, 3, "abcdef\r\ndk", ["dk"]), (6, 3, "abcde\r\ndk", ["dk"]),   # 꽉 찬 앞줄(이미 접힌 줄)
    (6, 2, "11\r\n22\r\nabcdefdk\x1b[1;3H", ["dk", "cd"]),
    (6, 1, "abcdefdk", ["dk"]), (6, 1, "abc\r\ndk", ["dk"]),        # 앞줄이 스크롤백
    (20, 4, "$ dk tail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[90m tail\x1b[1;5H", ["dk"]), (20, 4, "$ dk\x1b[2mtail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[30mtail\x1b[1;5H", ["dk"]), (20, 4, "$ dk\x1b[31mtail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[38;5;240mtail\x1b[1;5H", ["dk"]), (20, 4, "$ dk\x1b[38;5;255mtail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[38;2;100;110;120mtail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[38;2;100;110;130mtail\x1b[1;5H", ["dk"]),
    (20, 4, "$ dk\x1b[38;2;40;40;40mtail\x1b[1;5H", ["dk"]),
    (20, 4, "> dk              \u2502\x1b[1;5H", ["dk"]), (20, 4, "> dk  \u2595\u2592\x1b[1;5H", ["dk"]),
    (20, 4, "> dk 가\x1b[1;5H", ["dk"]), (20, 4, "%  dk", ["dk"]), (20, 4, "# dk", ["dk"]), (20, 4, "x dk", ["dk"]),
    (20, 4, "\x1b[3;1Hdk", ["dk"]), (20, 4, "", ["dk"]), (20, 4, "\x1b[2;5H", [" ", "a"]),
]

LABELS = ["한", "EN", "EN→한", "한→EN", "↶", "한?", "EN?", "日", "x" * 40]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.pytmux))
    from pytmuxlib import ime, model, protocol
    from pytmuxlib.ime import fix

    parsed = []
    for msg in REQUESTS:
        req, _ = fix.parse(msg)
        parsed.append({
            "msg": msg, "fallback": fix.fallback_of(msg),
            "req": None if req is None else {
                "pane": req.pane, "expect": req.expect, "replace": req.replace, "then": req.then,
                "wait_ms": req.wait_ms, "check_left": req.check_left, "check_prompt": req.check_prompt,
                "bytes": list(fix.fix_bytes(req))},
            "ok": fix.reply_of(msg, True, "ok"), "no": fix.reply_of(msg, False, "echo")})

    screens = []
    for cols, rows, data, expects in SCREENS:
        p = model.Pane(-1, -1, cols, rows)
        p.feed(data.encode("utf-8"))
        for expect in expects:
            for left, prompt, prewrap in itertools.product((False, True), repeat=3):
                why = fix.check_screen(p.screen, expect, check_left=left, check_prompt=prompt, prewrap=prewrap)
                screens.append([cols, rows, data, expect, left, prompt, prewrap, why])

    tty = []
    for canon, echo in itertools.product((False, True), repeat=2):
        for iutf8, erase in itertools.product((None, False, True), (None, b"\x7f", b"\x08")):
            for expect in ("abc", "안녕"):
                m = fix.TtyModes(canon=canon, echo=echo, iutf8=iutf8, verase=erase)
                tty.append([canon, echo, iutf8, erase[0] if erase else None, expect, fix.tty_gate(m, expect)])

    badges = []
    for label, (cx, cy, hidden), scroll, (x, y, w, h) in itertools.product(
            LABELS, [(3, 2, False), (0, 0, False), (3, 2, True)], [0, 1, 5, 9], [(1, 1, 30, 8), (0, 3, 3, 4)]):
        cur = types.SimpleNamespace(x=cx, y=cy, hidden=hidden)
        pane = types.SimpleNamespace(_main=types.SimpleNamespace(cursor=cur), scroll=scroll)
        sess = types.SimpleNamespace(active_window=types.SimpleNamespace(active_pane=pane))
        req = {"facts": {"ime": label}, "panes": [{"id": 1, "x": x, "y": y, "w": w, "h": h}], "active": 1}
        badges.append([label, None if hidden else cy, scroll, [x, y, w, h],
                       ime.plugin_cells(types.SimpleNamespace(ime_show=True), sess, req)])
    shown, pane.scroll = [], 0
    for show, facts in itertools.product((True, False), (
            {}, {"ime": " "}, {"ime": " 한 "}, {"ime": "EN", "ime_render": "client"},
            {"ime": "EN", "ime_render": " client "}, {"ime": "EN", "ime_render": "x"})):
        req = {"facts": facts, "panes": [{"id": 1, "x": 0, "y": 0, "w": 30, "h": 8}], "active": 1}
        got = ime.plugin_cells(types.SimpleNamespace(ime_show=show), sess, req)
        shown.append([show, facts, got[0]["text"] if got else None])

    whys = {s[-1] for s in screens} | {t[-1] for t in tty}
    if not {None, "echo", "wrap", "tail", "left", "prompt", "noecho", "erase", "iutf8"} <= whys:
        sys.exit(f"안 나온 까닭이 있다 — 공허한 픽스처: {whys}")
    doc = {"const": {"wait_default": fix.WAIT_DEFAULT_MS, "wait_max": fix.WAIT_MAX_MS, "poll": fix.POLL_S,
                     "other_ms": fix.OTHER_CLIENT_MS, "max_text": fix.MAX_TEXT, "bs": list(fix.BS),
                     "caps": [c for c in protocol.SERVER_CAPS if c.startswith("ime-fix")]},
           "requests": parsed, "screens": screens, "tty": tty, "badges": badges, "shown": shown}
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n")
        for i, (k, v) in enumerate(doc.items()):
            if isinstance(v, list):
                body = "[\n" + ",\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in v) + "\n]"
            else:
                body = json.dumps(v, ensure_ascii=False)
            f.write(f"{json.dumps(k)}: {body}{',' if i < len(doc) - 1 else ''}\n")
        f.write("}\n")
    print(f"{a.out}: 요청 {len(parsed)} · 화면 {len(screens)} · 단말 {len(tty)} · 배지 {len(badges)}")


if __name__ == "__main__":
    main()

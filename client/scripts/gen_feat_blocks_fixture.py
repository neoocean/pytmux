#!/usr/bin/env python3
"""정본 `pytmuxlib/blocks`(서버 쪽)의 답을 뽑는다(pytmux-1040).

패널 하나에 OSC·지움·스크롤백 탈락을 차례로 먹이고 걸음마다 와이어를 적는다. 셸 기동은 두 OS 의
갈래를 다 뽑는다(경로 모듈을 갈아 끼우므로 어느 상자에서 돌려도 같은 답이다).
`crates/server/tests/feat_blocks.rs` 가 같은 걸음을 Rust 에 먹여 맞댄다.

    python3 scripts/gen_feat_blocks_fixture.py [--pytmux ..]
"""

import argparse
import json
import ntpath
import os
import posixpath
import random
import sys
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "blocks.json")

A, B, C = ("133", "A"), ("133", "B"), ("133", "C")


def D(code=""):
    return ("133", "D" + code)


def E(text):
    return ("633", "E;" + text)


def URL(u):
    return ("7", u)


#: 이름 → 걸음. 걸음은 `(code, param)` · `("erase", history)` · `("drop", rows)` · `("at", 히스토리, y)`.
SEQS = {
    "기본 한 바퀴": [("at", 0, 0), URL("file:///home/u"), A, B, E("ls -al;nonce"), C, ("at", 3, 2),
                D(";0"), A, B],
    "빈 엔터": [A, B, ("at", 0, 1), A, B, ("at", 0, 2), A, E("x"), ("at", 0, 3), A],
    "D 없이 다음 프롬프트": [A, C, ("at", 0, 5), A, C, ("at", 2, 5), A],
    "A 없이 C": [("at", 7, 1), C, D(";1")],
    "블록 없이 D": [D(";1"), E("ls"), D()],
    "끝난 블록의 명령": [A, C, D(), E("late")],
    "같은 명령 두 번": [A, E("x"), E("x"), E("y")],
    "모르는 종류": [("133", "P;k=i"), ("633", "A"), ("633", "P;Cwd=/x"), ("0", "title"), ("133", ""),
              ("633", "E"), ("8", ";http://x")],
    "종료코드": [A] + [D(c) for c in (
        ";0", ";1", ";-1", ";130;x", "; 7 ", ";+3", ";1_0", ";_1", ";1__0", ";1_", ";", "", ";abc",
        ";4294967295", ";4294967296", ";-2147483648", ";-2147483649", ";" + "9" * 60, ";0x1", ";1.0",
        ";\u00a05\u001c", ";-", ";--1", ";00012")],
    "명령 풀기": [A] + [E(t) for t in (
        r"a\x3bb", r"a\\x3b", r"C:\path", r"\x1b[31m", r"end\\", "end\\", r"\x4", r"\xzz", r"\X41",
        r"\x 1", r"\x1 ", r"\x+1", r"\x-1", r"\x-0", r"\x1_", r"\x_1", r"\xe9", "탭\t글\x7f\x85끝",
        "가" * 1100, r"\\" * 600, "a;b")],
    "cwd": [A] + [URL(u) for u in (
        "file:///home/u", "file:///home/u", "file://host/a%20b", "file:///D:/p4/x", "file:///D:\\p4",
        "file:///D:", "FILE:///up", "http://h/x", "", "file://host", "file:/one", "file:rel",
        "file:///a?q#f", "file:///a#f?q", "file:///%1b]0;x%07y", "file:///%ea%b0%80/%zz%4", "  file:///sp",
        "file:///a\tb\nc", "file:///%ff%fe", "file:///가%ea%b0/나", "file://[::1]/v6", "file://[bad]/v6",
        "file://[::1/v6", "file://[v1.x]/f", "file://[vz.x]/f", "file://[1.2.3.4]/f", "file://a]b/f",
        "file://[fe80::1%25en0]/f", "file:///" + "d" * 1100, "/plain", "file:///tr ", "1file:///x",
        "file:////unc/share", "file:///a;p/b;q")],
    "cwd 소급": [A, URL("file:///one"), C, URL("file:///two"), ("at", 0, 4), A],
    "clear": [("at", 5, 0), A, E("ls"), C, D(";0"), ("at", 9, 3), A, E("clear"), C,
              ("erase", False), ("at", 9, 0), D(";0"), A, B],
    "clear 뒤 글을 냄": [A, E("c"), C, ("at", 4, 5), ("erase", False), ("at", 4, 2), D(";0"), A],
    "ctrl-l": [("at", 2, 6), A, ("erase", False), ("at", 2, 0), A],
    "clear 와 스크롤백": [("at", 5, 0), A, C, D(), ("at", 9, 3), A, ("erase", True), ("erase", True)],
    "지움으로 비움": [A, C, D(), ("erase", True), ("erase", False)],
    "세그멘터 없는 지움": [("erase", True), ("drop", 5)],
    "탈락": [("at", 0, 0), A, C, D(), ("at", 10, 0), A, C, D(), ("at", 20, 0), A, C, ("drop", 5),
           ("drop", 0), ("drop", -3), ("drop", 12), ("drop", 100), ("drop", 100)],
    "탈락으로 비움": [A, C, D(), ("drop", 3), ("drop", 3)],
    "끝 행도 당김": [A, C, ("at", 6, 0), A, ("drop", 2), ("drop", 9)],
}


def fuzz(rng):
    """규칙이 서로 얽히는 자리를 훑는 무작위 걸음(씨앗 고정)."""
    out, hist = [], 0
    for _ in range(30):
        k = rng.randrange(12)
        if k <= 2:
            hist = max(0, hist + rng.choice((0, 0, 1, 3, 8)))
            out.append(("at", hist, rng.randrange(5)))
        elif k <= 5:
            out.append(A)
        elif k == 6:
            out.append(E(rng.choice(("ls", "cd /", ""))))
        elif k == 7:
            out.append(C)
        elif k == 8:
            out.append(D(rng.choice((";0", ";1", ""))))
        elif k == 9:
            out.append(URL("file:///d%d" % rng.randrange(3)))
        elif k == 10:
            out.append(("erase", rng.random() < 0.3))
        else:
            rows = rng.randrange(1, 6)
            hist = max(0, hist - rows)
            out.append(("drop", rows))
    return out


def run(blocks, steps):
    pane = NS(screen=NS(history=NS(top=[]), cursor=NS(y=0)))
    pane._main = pane.screen
    out = []
    for step in steps:
        op = step[0]
        if op == "at":
            pane.screen.history.top = [None] * step[1]
            pane.screen.cursor.y = step[2]
        elif op == "erase":
            blocks.pane_erased(pane, history=step[1])
        elif op == "drop":
            blocks.pane_scrollback_dropped(pane, step[1])
        else:
            blocks.pane_osc(pane, *step)
        row = {"step": list(step), "dirty": blocks.blocks_dirty(pane),
               "cwd": blocks.pane_cwd(pane)}
        if row["dirty"] or op in ("erase", "drop"):
            row["wire"] = blocks.blocks_wire(pane)
        blocks.clear_blocks_dirty(pane)
        out.append(row)
    return out


LAUNCHES = [
    # (nt, argv, env, 켬, 없는 자산)
    (nt, argv, env, on, missing)
    for nt, argv, env, on, missing in [
        (True, ["powershell.exe"], {}, True, ()),
        (True, ["C:\\Program Files\\PowerShell\\7\\PWSH.EXE"], {}, True, ()),
        (True, ["pwsh"], {}, True, ("PS1_SCRIPT",)),
        (True, ["powershell.exe"], {}, False, ()),
        (True, ["cmd.exe"], {}, True, ()),
        (True, ["bash"], {}, True, ()),
        (True, ["bash.exe"], {}, True, ()),
        (True, ["C:\\Windows\\System32\\bash.exe"], {}, True, ()),
        (True, ["c:/windows/sysnative/bash.exe"], {}, True, ()),
        (True, ["C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps\\bash.exe"], {}, True, ()),
        (True, ["C:\\Program Files\\Git\\bin\\bash.exe"], {}, True, ()),
        (True, ["C:/msys64/usr/bin/bash"], {}, True, ()),
        (True, ["C:/msys64/usr/bin/bash"], {}, True, ("SCRIPT",)),
        (True, ["C:/msys64/usr/bin/bash"], {}, True, ("BASH_RCFILE",)),
        (True, ["C:/msys64/usr/bin/zsh.exe"], {}, True, ()),
        (True, ["C:/msys64/usr/bin/fish.exe"], {}, True, ()),
        (True, ["powershell.exe", "-NoLogo"], {}, True, ()),
        (True, [], {}, True, ()),
        (False, ["/bin/zsh"], {}, True, ()),
        (False, ["-zsh"], {"ZDOTDIR": "/z"}, True, ()),
        (False, ["/bin/zsh"], {"ZDOTDIR": "", "PYTMUX_ORIG_ZDOTDIR": "/old"}, True, ()),
        (False, ["/bin/zsh"], {"PYTMUX_ORIG_ZDOTDIR": "/old"}, True, ()),
        (False, ["/bin/zsh"], {}, True, ("ZSHENV",)),
        (False, ["/bin/zsh"], {}, True, ("SCRIPT",)),
        (False, ["bash"], {}, True, ()),
        (False, ["/usr/local/bin/bash"], {}, True, ("BASH_RCFILE",)),
        (False, ["fish"], {}, True, ()),
        (False, ["/opt/fish"], {}, True, ("FISH_SCRIPT",)),
        (False, ["/bin/sh"], {}, True, ()),
        (False, ["pwsh"], {}, True, ()),
        (False, ["bash.exe"], {}, True, ()),
        (False, ["/bin/bash"], {}, False, ()),
    ]
]


def launches(launch):
    out = []
    for nt, argv, env, on, missing in LAUNCHES:
        pm = ntpath if nt else posixpath
        here = "D:\\it's\\blocks" if nt else "/opt/it's/bl\\ocks"
        paths = {
            "SCRIPT": pm.join(here, "shell-integration.sh"),
            "PS1_SCRIPT": pm.join(here, "shell-integration.ps1"),
            "ZSH_DIR": pm.join(here, "shellinteg", "zsh"),
            "BASH_RCFILE": pm.join(here, "shellinteg", "bash", "rcfile.sh"),
            "FISH_SCRIPT": pm.join(here, "shell-integration.fish"),
        }
        gone = [paths[m] if m in paths else pm.join(paths["ZSH_DIR"], ".zshenv") for m in missing]
        for k, v in paths.items():
            setattr(launch, k, v)
        launch.ps_command.__defaults__ = (paths["PS1_SCRIPT"],)
        launch.fish_command.__defaults__ = (paths["FISH_SCRIPT"],)
        launch.os = NS(environ={}, path=NS(isfile=lambda p, g=gone: p not in g, join=pm.join,
                                          basename=pm.basename))
        after = dict(env)
        got = launch.shell_launch(NS(shell_integration=on), list(argv), after, is_windows=nt)
        out.append({"nt": nt, "dir": here, "argv": argv, "zdotdir": env.get("ZDOTDIR"), "on": on,
                    "gone": gone, "want": got,
                    "set": {k: v for k, v in after.items() if env.get(k) != v or k not in env},
                    "unset": [k for k in env if k not in after]})
    off = []
    for v in ("0", " OFF ", "false", "No", "1", "", "on", "00", None):
        launch.os = NS(environ={} if v is None else {launch.ENV_OFF: v})
        off.append([v, not launch.enabled(NS(shell_integration=True))])
    return out, off


def options(blocks):
    srv = NS(_save_opts=lambda: None)
    init = []
    for opts in ({}, {"plugin_opts": None}, {"plugin_opts": {}}, {"plugin_opts": {"x": 1}},
                 *({"plugin_opts": {"shell_integration": v}} for v in (True, False, None, 0, 1, "", "x"))):
        blocks.server_opts_init(srv, opts)
        msg, part = {}, {}
        blocks.server_status(srv, None, None, msg, True)
        blocks.server_status(srv, None, None, part, False)
        init.append({"opts": opts, "save": blocks.server_opts_serialize(srv), "full": msg,
                     "part": part})
    acts = []
    for start in (True, False):
        for args in ([], ["on"], ["off"], ["on", "off"], ["ON"], ["toggle"]):
            srv.shell_integration = start
            say = blocks.server_control(srv, None, "shell-integration", args)
            acts.append({"start": start, "args": args, "say": say, "now": srv.shell_integration})
        for msg in ({}, {"value": None}, {"value": True}, {"value": False}, {"value": 0},
                    {"value": "x"}):
            srv.shell_integration = start
            say = blocks.server_command(srv, None, None, "set_shell_integration", msg)
            acts.append({"start": start, "msg": msg, "say": say, "now": srv.shell_integration})
    assert blocks.server_control(srv, None, "ls", []) is None
    assert blocks.server_command(srv, None, None, "ls", {}) is None
    return {"init": init, "acts": acts}


def dump(path, doc):
    """목록은 한 사례 한 줄 — 갈린 사례가 diff 에 한 줄로 보인다."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n")
        for i, (k, v) in enumerate(doc.items()):
            f.write(json.dumps(k, ensure_ascii=False) + ": ")
            if isinstance(v, list):
                f.write("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in v) + "\n]")
            else:
                f.write(json.dumps(v, ensure_ascii=False))
            f.write(",\n" if i + 1 < len(doc) else "\n")
        f.write("}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.pytmux))
    from pytmuxlib import blocks
    from pytmuxlib.blocks import launch
    from pytmuxlib.blocks.segment import Segmenter

    rng = random.Random(1040)
    seqs = [{"name": n, "steps": run(blocks, s)} for n, s in SEQS.items()]
    seqs += [{"name": f"무작위 {i}", "steps": run(blocks, fuzz(rng))} for i in range(60)]
    seg = Segmenter(max_blocks=3)
    trim = []
    for row in range(6):
        seg.on_osc("133", "A", row)
        seg.on_osc("133", "C", row)
        trim.append(seg.to_wire())
    seg.drop_before(5)
    trim.append(seg.to_wire())
    launched, off = launches(launch)
    if not any(s.get("wire") for q in seqs for s in q["steps"]):
        sys.exit("블록이 하나도 안 생겼다 — 공허한 픽스처")
    dump(a.out, {"seqs": seqs, "trim": trim, "launch": launched, "env_off": off,
                 "opts": options(blocks), "caps": list(blocks.upstream_caps)})
    print(f"{a.out}: 걸음 묶음 {len(seqs)} · 기동 {len(launched)}")


if __name__ == "__main__":
    main()

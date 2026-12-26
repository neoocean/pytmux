#!/usr/bin/env python3
"""정본 ncd(`pytmuxlib/ncd`)의 서버 쪽 답을 뽑는다(pytmux-1040).

파일시스템은 **가짜 나무**다. 정본 모듈의 `os` 를 그 나무로 갈아 끼우므로 Windows·POSIX 두 갈래를
어느 상자에서나 같은 글자로 뽑는다. 경로 함수(`ntpath`·`posixpath`)의 답도 따로 적는다 — Rust 쪽
`ncd::pypath` 가 그 둘을 옮긴 것이라서다. `crates/server/tests/feat_ncd.rs` 가 맞댄다.

    python3 scripts/gen_feat_ncd_fixture.py [--pytmux ..]
"""

import argparse
import asyncio
import contextlib
import json
import ntpath
import os
import posixpath
import sys
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "ncd.json")

#: 나무 — 디렉터리마다 항목 이름. 끝의 `/` = 디렉터리 · `@` = 디렉터리로 가는 링크 · 나머지 = 파일.
NT_TREE = {
    "C:\\": ["Users/", "Windows/", "docs@", "a.txt", ".hid/"],
    "C:\\Users": ["kim/", "Public/", "alpha/"],
    "C:\\Users\\kim": ["work/", "Docs/", "beta gamma/", ".cache/", "note.md"],
    "C:\\Users\\kim\\work": ["pytmux/", "Alpha2/", "it's $x/"],
    "C:\\Users\\kim\\work\\pytmux": [],
    "C:\\Users\\kim\\.cache": ["deep/"],
    "C:\\Users\\kim\\.cache\\deep": ["alphabet/"],
    "C:\\Users\\kim\\Docs": ["work/"],
    "C:\\Users\\alpha": [],
    "C:\\docs": ["linked/"],
    "D:\\": ["p4/", "Work2/"],
    "D:\\p4": ["office/"],
    "D:\\p4\\office": ["alphax/"],
    "Z:\\": ["zed/"],
}
PX_TREE = {
    "/": ["home/", "usr/", "lib@", "etc/", "vmlinuz"],
    "/home": ["kim/", "Lee/"],
    "/home/kim": ["work/", "a b/", ".ssh/", "back\\slash/", "가나다/"],
    "/home/kim/work": ["x/", "Y/", "z@"],
    "/home/kim/work/x": ["deep/"],
    "/home/kim/work/x/deep": ["needle/", "xneedle/"],
    "/home/kim/work/z": ["loop/"],
    "/home/kim/.ssh": ["keys/"],
    "/usr": ["needles/"],
    "/usr/needles": [],
    "/lib": ["needle/"],
}


def big_tree():
    """형제가 상한을 넘는 자리 · 전체 줄이 상한을 넘는 자리 · 깊이 상한을 넘는 자리."""
    tree = {"/": ["big/", "deep/"] + [f"g{i}/" for i in range(9)]}
    tree["/big"] = [f"d{i:04d}/" for i in range(620)]
    tree["/big/d0600"] = ["in/"]
    for i in range(9):
        tree[f"/g{i}"] = [f"k{j:03d}/" for j in range(490)]
    path = "/deep"
    for i in range(15):
        tree[path] = [f"n{i}/"]
        path += f"/n{i}"
    return tree


WORLDS = {
    "nt": {"nt": True, "cwd": "C:\\Users\\kim", "drives": ["C:\\", "D:\\", "E:\\"], "tree": NT_TREE},
    "posix": {"nt": False, "cwd": "/home/kim", "drives": [], "tree": PX_TREE},
    "big": {"nt": False, "cwd": "/", "drives": [], "tree": None},
}


class Fake:
    """정본 모듈에 끼우는 `os`."""

    def __init__(self, world):
        self.nt = world["nt"]
        self.pm = ntpath if self.nt else posixpath
        self.name = "nt" if self.nt else "posix"
        self.sep = self.pm.sep
        self.cwd = world["cwd"]
        self.world = world
        self.dirs = {self.canon(k): v for k, v in world["tree"].items()}
        for k, v in list(world["tree"].items()):     # 안 적은 디렉터리는 비어 있다
            for n in v:
                if n[-1] in "/@":
                    self.dirs.setdefault(self.canon(self.pm.join(k, n[:-1])), [])
        self.path = NS(**{f: getattr(self.pm, f) for f in (
            "basename", "dirname", "normpath", "normcase", "join", "expanduser")},
            abspath=self.abspath, isdir=self.isdir, sep=self.sep)

    def canon(self, p):
        return self.pm.normcase(self.pm.normpath(p))

    def abspath(self, p):
        return self.pm.normpath(self.pm.join(self.cwd, p))

    def isdir(self, p):
        return self.canon(self.abspath(p)) in self.dirs

    def listdrives(self):
        return list(self.world["drives"])

    @contextlib.contextmanager
    def scandir(self, path):
        names = self.dirs.get(self.canon(self.abspath(path)))
        if names is None:
            raise FileNotFoundError(path)
        gap = "" if path.endswith(("/", "\\", ":") if self.nt else "/") else self.sep
        yield iter([self.entry(n, path + gap) for n in names])

    @staticmethod
    def entry(name, head):
        kind = name[-1] if name[-1] in "/@" else ""
        bare = name[:-1] if kind else name
        return NS(name=bare, path=head + bare,
                  is_dir=lambda follow_symlinks=True: kind == "/" or (kind == "@" and follow_symlinks))


SCREENS = {
    "nt": [
        ("cwd 까지 펼침", "C:\\Users\\kim\\work", ["open"]),
        ("다른 대소문자의 cwd", "c:/users/KIM", ["open", ("expand", "D:\\"), ("expand", "D:\\p4"),
                                        ("collapse", "D:\\p4"), ("collapse", "D:\\p4"),
                                        ("collapse", "D:\\")]),
        ("목록에 없는 드라이브", "Z:\\zed", ["open", ("collapse", "Z:\\"), ("collapse", "Z:\\")]),
        ("빈 드라이브", "C:\\", ["open", ("expand", "E:\\"), ("expand", "C:\\Windows"),
                             ("expand", "C:\\none"), ("expand", "")]),
        ("찾기", "C:\\Users\\kim", ["open", ("find", "alp"), ("find", "ALPHA2"), ("find", "nope"),
                                 ("find", ""), ("find", "  "), ("find", "linked"), ("find", "office")]),
        ("Enter", "C:\\Users\\kim", ["open", ("into", "C:\\Users\\kim\\beta gamma"), ("into", ""),
                                    ("expand", "D:\\"), ("cd", "D:\\p4"), ("cd", ""),
                                    ("into", 'C:\\a"b')]),
        ("새 패널", "C:\\Users\\kim", ["open", ("newpane", "D:\\p4"), ("newpane", ""), ("close", "")]),
        ("cwd 모름", None, ["open"]),
    ],
    "posix": [
        ("cwd 까지 펼침", "/home/kim/work", ["open", ("expand", "/home/kim/work/z"), ("collapse", "/home/kim"),
                                       ("expand", "/home/kim"), ("collapse", "/"), ("collapse", "/")]),
        ("숨김 자리의 cwd", "/home/kim/.ssh/keys", ["open", ("expand", "/home/kim/.ssh")]),
        ("찾기", "/home/kim", ["open", ("find", "needle"), ("find", "가나"), ("find", "loop")]),
        ("Enter", "/home/kim", ["open", ("into", "/home/kim/a b"), ("into", "/x$y"), ("into", "/x`y"),
                                ("into", "/it's"), ("into", "/a;b"), ("cd", ""), ("into", None)]),
        ("열기 전에 온 동작", "/home/kim", [("expand", "/home"), ("cd", ""), ("collapse", ""),
                                    ("zzz", "x"), "open", "open"]),
        ("없는 cwd", "/gone/away", ["open"]),
        ("cwd 모름", "", ["open"]),
    ],
    "big": [
        ("형제 상한 너머의 cwd", "/big/d0600", ["open", ("collapse", "/big"), ("expand", "/big")]),
        ("잘린 뒤 찾기", "/big", ["open", ("find", "d0610")]),
        ("줄 상한", "/", ["open"] + [("expand", f"/g{i}") for i in range(9)]),
        ("깊이", "/", ["open", ("find", "n11"), ("find", "n12"), ("find", "n14")]),
    ],
}


def pack(reply):
    """스펙의 줄을 짧게 접는다. 줄이 많으면 띄엄띄엄 적는다(수와 끝줄은 늘 적는다)."""
    if not isinstance(reply, dict) or "rows" not in reply:
        return reply
    rows = []
    for i, r in enumerate(reply["rows"]):
        assert r["find"] == r["label"] and r["cols"] == [] and len(r) == 7
        if len(reply["rows"]) <= 60 or i % 97 == 0 or i + 3 > len(reply["rows"]):
            rows.append([i, r["key"], r["label"], r["depth"], r["expand"], r["tag"]])
    return {**reply, "rows": {"n": len(reply["rows"]), "at": rows}}


def screens(ncd, world, fake):
    out = []
    real = {"os": os, "asyncio": asyncio}
    loop = NS(run_in_executor=lambda _pool, fn, *a: fn(*a))
    for name, cwd, steps in SCREENS[world]:
        typed = []
        pane = NS(pty=NS(write=lambda b: typed.append(["type", b.decode("utf-8")])))
        sess = NS(active_window=NS(active_pane=pane))
        server = NS(_resolve_start_cwd=lambda s, how: cwd,
                    split_pane=lambda s, orient, path: typed.append(["split-" + orient, path]),
                    _broadcast_session=lambda s: typed.append(["broadcast"]))
        # **빈 보관함**으로 시작한다 — 갓 붙은 연결의 `plugin_state` 가 그 모양이다. 종전 정본은
        # `req.get("state") or {}` 라 빈 것을 버려 첫 화면의 상태를 잃었고, 그래서 여기서
        # `{"facts": {}}` 로 피해 갔다. 정본을 고쳤으니 그 길을 그대로 밟는다(되돌리면 `open`
        # 다음 걸음의 답이 뿌리 한 줄이 되어 픽스처가 어긋난다).
        state, rows = {}, []
        for step in steps:
            req = {"do": "open", "name": "nc"} if step == "open" else \
                {"id": "ncd", "do": step[0], "input": step[1]}
            typed.clear()
            try:                     # 정본이 함수 안에서 import 하는 둘을 갈아 끼운다
                sys.modules["os"] = fake
                sys.modules["asyncio"] = NS(get_event_loop=lambda: loop)
                got = ncd.plugin_screen(server, sess, {**req, "state": state})
            finally:
                sys.modules.update(real)
            rows.append({"req": req, "effects": [list(t) for t in typed], "want": pack(got)})
        out.append({"world": world, "name": name, "cwd": cwd, "steps": rows})
    return out


NT_PATHS = [
    "", ".", "..", "a", "a\\b", "a/b/", "C:", "C:\\", "C:a", "C:/a//b/../c", "C:\\..\\x", "\\a\\b",
    "/a", "\\\\srv\\share", "\\\\srv\\share\\", "\\\\srv\\share\\a\\..\\..\\b", "//srv/share/x",
    "\\\\?\\C:\\a", "\\\\?\\UNC\\s\\h\\x", "\\\\.\\pipe", "a\\..\\..\\b", "C:..\\x", "C:\\a.txt\\.",
    "C:\\Ünï\\İX", "가\\나", "é:\\x", "C:\\a\\\\", "\\\\srv", "\\", "x:y:z", "C:\\ΑΣ",
]
PX_PATHS = ["", ".", "..", "/", "//", "///", "//a", "///a", "a", "a/b/", "/a//b/../c", "/../x", "a/../..",
            "/a/./b/", "a\\b", "/가/나", "../../x", "/a/", "/a//", "~", "a/.."]

#: `ntpath.normcase` 의 답이 **뽑는 OS 에 따라 갈리는** 경로와 그 Windows 값.
#:
#: Windows 의 정본은 `LCMapStringEx` 로 소문자를 만든다 — 글자 하나가 하나로 간다(`İ` 는 그대로 ·
#: 낱말 끝의 `Σ` 도 `σ`). 그 밖의 OS 에서 CPython 은 그것을 `str.lower()` 로 **흉내 낸다**(`İ` →
#: `i̇` 두 글자 · 끝의 `Σ` → `ς`). 그 흉내는 어느 서버도 내지 않는 값이다: POSIX 서버의 `os.path` 는
#: `posixpath` 라 `ntpath.normcase` 를 부를 일이 없다(`ncd/server.py` 의 `_pathmod = os.path`).
#: 그래서 이 픽스처의 `nt` 갈래는 언제나 **Windows 서버의 답**을 싣는다 — Windows 에서는 재고, 그
#: 밖에서는 이 표에서 읽는다. 종전에는 뽑은 상자의 값을 그대로 실어 맥에서 뽑으면 두 줄이 갈렸다
#: (`check_fixtures.py` 가 맥에서 늘 붉고, 맥에서 `--write` 하면 `feat_ncd` 가 떨어진다).
NT_CASE_WINDOWS = {"C:\\Ünï\\İX": "c:\\ünï\\İx", "C:\\ΑΣ": "c:\\ασ"}


#: «이 상자» 가 Windows 인가. 시험이 다른 상자를 흉내 내려고 이것과 `ntpath` 를 갈아 끼운다.
HOST_WINDOWS = os.name == "nt"


def nt_case(p):
    """`ntpath.normcase(p)` 를 **Windows 에서의 값**으로 — 어느 상자에서 뽑아도 같은 글자다.

    표가 낡았거나 갈리는 경로를 표 없이 더했으면 여기서 멈춘다 — Windows 에서는 잰 값과 표를,
    그 밖에서는 잰 값과 `str.lower()` 를 맞댄다."""
    got = ntpath.normcase(p)
    lowered = p.replace("/", "\\").lower()     # Windows 밖의 CPython 이 내는 값(`ntpath` 의 그 줄)
    want = NT_CASE_WINDOWS.get(p, lowered)
    if HOST_WINDOWS and got != want:
        sys.exit(f"ntpath.normcase({p!r}) = {got!r} 인데 Windows 밖에서 뽑으면 {lowered!r} 가 된다 — "
                 "NT_CASE_WINDOWS 에 Windows 값을 적어야 어느 OS 에서 뽑아도 같은 픽스처가 나온다")
    if not HOST_WINDOWS and got != lowered:
        sys.exit(f"ntpath.normcase({p!r}) = {got!r} — 이 OS 의 흉내가 `str.lower()` 가 아니다(nt_case 를 다시 본다)")
    return want


def splitroot(pm, p):
    """`pm.splitroot(p)` — 파이썬 3.11 에는 없다(3.12 신설 · pytmux-1094). 있으면 그것을 쓴다."""
    if hasattr(pm, "splitroot"):
        return pm.splitroot(p)
    if pm is posixpath:
        n = len(p) - len(p.lstrip("/"))
        n = n if n == 2 else min(n, 1)           # POSIX: 정확히 둘일 때만 `//` 가 뿌리다
        return "", p[:n], p[n:]
    drive, tail = pm.splitdrive(p)
    n = int(tail[:1] in ("\\", "/"))
    return drive, tail[:n], tail[n:]


def paths():
    out = []
    for nt, pm, items in ((True, ntpath, NT_PATHS), (False, posixpath, PX_PATHS)):
        for p in items:
            out.append({"nt": nt, "p": p, "split": list(splitroot(pm, p)), "norm": pm.normpath(p),
                        "case": nt_case(p) if nt else pm.normcase(p),
                        "base": pm.basename(p), "dir": pm.dirname(p),
                        "join": [pm.join(p, q) for q in ("x", "", "/r", "C:y", "c:\\z", "D:w")]})
    return out


def users():
    keep = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "USERNAME")}
    os.environ.update(HOME="/home/kim/", USERPROFILE="C:\\Users\\kim", USERNAME="kim")
    out = [{"nt": pm is ntpath, "p": p, "want": pm.expanduser(p)}
           for pm in (ntpath, posixpath)
           for p in ("~", "~/x", "~\\x", "~kim/x", "~lee-none/x", "a~", "", "~kim")
           # POSIX 의 `~이름` 은 암호 파일을 본다(그 상자마다 다르다) — 안 재는 갈래다.
           if pm is ntpath or not p.startswith("~k")]
    return out, keep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.pytmux))
    from pytmuxlib import ncd
    from pytmuxlib.ncd import server as srv

    WORLDS["big"]["tree"] = big_tree()
    for folder, names in NT_TREE.items():       # 나무의 이름도 두 규칙이 같은 글자여야 목록·화면이 안 갈린다
        for text in (folder, *names):
            nt_case(text)
    expand, keep = users()
    lists, shown = [], []
    for world, w in WORLDS.items():
        fake = Fake(w)
        srv.os, srv._pathmod = fake, fake.path
        if world != "big":
            for cwd in (("C:\\Users\\kim\\work", "c:\\users\\KIM\\Work", "C:\\Users\\kim\\.cache\\deep",
                         "Z:\\zed", "D:\\", None, "") if fake.nt else
                        ("/home/kim/work/x", "/home/kim/.ssh/keys", "/gone/x", "/", None)):
                got = srv.nc_list_fs(srv.nc_list_resolve_cwd(
                    NS(_resolve_start_cwd=lambda s, how, c=cwd: c), None))
                lists.append({"world": world, "cwd": cwd, "req": {}, "want": got})
            for path in (("C:\\Users", "~", "~/work", "work", "D:", "C:\\none", "C:/docs") if fake.nt
                         else ("/home/kim/", "~", "work/..", "/none", "/lib")):
                lists.append({"world": world, "cwd": "/x", "req": {"path": path},
                              "want": srv.nc_list_fs(None, path)})
        for query, root in ([("alpha", None), ("Alpha", "C:\\Users\\kim"), ("deep", None), ("zz", None),
                             ("", None), (None, None), ("p4", "D:\\"), ("x", "C:\\none"), ("a", "~")]
                            if fake.nt else
                            [("needle", None), ("NEEDLE", "/home"), ("needle", "/lib"), ("x", "~/work")]
                            if world == "posix" else [("n12", None), ("n13", None), ("k48", None)]):
            lists.append({"world": world, "find": True, "req": {"query": query, "root": root},
                          "want": srv.nc_find_msg(None, None, query, root)})
        shown += screens(ncd, world, fake)
    for k, v in keep.items():
        os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
    doc = {"paths": paths(), "users": expand, "lists": lists, "screens": shown}
    if not any(s["effects"] for q in shown for s in q["steps"]):
        sys.exit("효과가 하나도 없다 — 공허한 픽스처")
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n" + json.dumps("worlds") + ": " + json.dumps(WORLDS, ensure_ascii=False))
        for k, v in doc.items():
            rows = ",\n".join(json.dumps(c, ensure_ascii=False) for c in v)
            f.write(f",\n{json.dumps(k)}: [\n{rows}\n]")
        f.write("\n}\n")
    print(f"{a.out}: 경로 {len(doc['paths'])} · 목록 {len(lists)} · 화면 {len(shown)}")


if __name__ == "__main__":
    main()

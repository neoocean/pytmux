#!/usr/bin/env python3
"""기능 패키지의 접점 전수와 `plugin_surface` 를 정본에서 뽑는다(pytmux-1040).

접점 = `pytmuxlib/featurecalls_{life,io,screens}.py` 의 공개 함수 하나. 함수마다 «어느 기능을 부르나»
와 «코어의 어디서 불리나»(파일:함수)를 소스의 AST 에서 읽는다 — 손으로 적은 목록이 아니므로 정본에
접점이나 부르는 자리가 늘면 픽스처가 바뀐다. `crates/server/tests/feat_api.rs` 가 맞댄다.

    python3 scripts/gen_feat_api_fixture.py [--pytmux ..]
"""

import argparse
import ast
import base64
import glob
import json
import os
import sys
import types
import zlib

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "api.json")
MODULES = ("life", "io", "screens")


def functions(tree):
    return [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")]


def features_of(fn, routed):
    """그 함수가 부르는 기능 — 지연 import 한 이름, 또는 라우팅 표를 읽으면 그 표의 담당들."""
    out = []
    for n in ast.walk(fn):
        if isinstance(n, ast.ImportFrom) and n.level == 1:
            base = f"{n.module}." if n.module else ""
            out += [(n.lineno, n.col_offset, base + a.name) for a in n.names]
        elif isinstance(n, ast.Name) and n.id in routed:
            out += [(n.lineno, n.col_offset, name) for name in routed[n.id]]
    seen = []
    for name in (x[2] for x in sorted(out, key=lambda x: x[:2])):
        if name not in seen:
            seen.append(name)
    return seen


class Sites(ast.NodeVisitor):
    """`featurecalls_<m>.<함수>` 를 읽는 자리. 별칭(`import … as _fio`)도 따라간다."""

    def __init__(self, name, aliases, out):
        self.name, self.aliases, self.out, self.stack = name, aliases, out, []

    def _enter(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _enter

    def visit_Attribute(self, node):
        # `모듈.함수` 와, 모듈을 지연 import 해 돌려주는 함수의 `그것().함수`(model.py).
        base = node.value.func if isinstance(node.value, ast.Call) else node.value
        if isinstance(base, ast.Name) and base.id in self.aliases:
            key = (self.aliases[base.id], node.attr)
            where = self.stack[-1] if self.stack else "<module>"
            self.out.setdefault(key, []).append(f"{self.name}:{where}")
        self.generic_visit(node)


class Quiet:
    """그림 응답을 버리는 PTY."""

    pid = -1

    def write(self, _data):
        pass


def picture(i, keys):
    raw = bytes((i * 37 + n * 11) % 256 for n in range(20 * 40 * 3))
    data = base64.b64encode(zlib.compress(raw, 9)).decode()
    return f"\x1b_Ga=T,i={i},f=24,s=20,v=40,o=z,{keys};{data}\x1b\\"


def folds():
    """접힌 패널의 그림 배치(`_fold_img_wire`). 그림마다 줄 수와 자리가 다르다."""
    from pytmuxlib import foldview, model
    from pytmuxlib.serverio import ServerIOMixin

    text = "".join(f"line {i}\r\n" + (picture(i, f"c=4,r={1 + i % 4},C={i % 2}") if i % 5 == 2 else "")
                   for i in range(40))
    # 화면 맨 위로 잘려 나간 그림과 플레이스홀더도 하나씩.
    text += picture(90, "c=3,r=9") + "\r\n" * 6
    text += picture(7, "U=1,c=3,r=2,q=2") + "\x1b[38;2;0;0;7m" + "\U0010eeee\u0305" * 3 + "\x1b[39m\r\n"
    out = []
    pane = model.Pane(-1, -1, 30, 8, history_limit=200)
    pane.pty, pane.gfx_display_ok = Quiet(), lambda: True
    pane.feed(text.encode())
    total = len(pane.screen.history.top) + pane.screen.lines
    for folded in ([(0, 3)], [(5, 9), (10, 14)], [(2, 30)], [(20, 26), (24, 33)], [(total - 5, total - 1)],
                   [(0, total - 1)], [(11, 11)]):
        for scroll in (0, 1, 3, 7, 12, 25, 99):
            client = types.SimpleNamespace(fold_scroll={pane.id: scroll})
            dmap = foldview.fold_map(total, folded)
            first, shown = foldview.viewport(dmap, pane.screen.lines, scroll)
            out.append({"folded": folded, "dmap": dmap, "first": first, "shown": shown,
                        "want": ServerIOMixin._fold_img_wire(client, pane, folded)})
    if sum(len(c["want"]) for c in out) < 40:
        sys.exit("접힌 그림이 거의 없다 — 공허한 픽스처")
    return {"cols": 30, "rows": 8, "text": text, "cases": out}


def identity():
    """설치 키에서 나오는 값들."""
    from pytmuxlib import issue_focus, issue_pane_context as ctx
    key = bytes(range(32))
    target = {"gid": "rx/한글 \U0001f600\"\\\n\x7f", "registrationId": "r-1", "deviceId": ctx.device_id(key),
              "serverLifetimeId": "b" * 32, "generation": "g", "sessionRef": "0", "paneRef": "0123456789abcdef",
              "wid": 2**53 - 1}
    token = "ab" * 32
    bad = [{**target, k: v} for k, v in (
        ("wid", True), ("wid", 1.0), ("wid", -1), ("wid", 2**53), ("gid", ""), ("gid", "가" * 513), ("gid", 3),
        ("paneRef", "0123456789ABCDEF"), ("paneRef", "0123"), ("deviceId", "x" * 161), ("generation", None))]
    if any(issue_focus._valid_target(b) for b in bad) or not issue_focus._valid_target(target):
        sys.exit("이슈 목표의 판정이 바뀌었다")
    return {"device_id": ctx.device_id(key), "token": token, "target": target, "bad": bad,
            "local_proof": ctx.local_proof(key, token, target["paneRef"]),
            "focus_proof": issue_focus._proof(key, token, target)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    root = os.path.abspath(a.pytmux)
    sys.path.insert(0, root)
    from pytmuxlib import featurecalls_screens as fs
    from pytmuxlib import serverio

    lib = os.path.join(root, "pytmuxlib")

    def parse(path):
        with open(path, encoding="utf-8") as f:
            return ast.parse(f.read())

    short = {k: v.removeprefix("pytmuxlib.") for k, v in fs._MODULES.items()}
    owners = [short[r[0]] for r in fs.SCREEN_OWNERS]
    routed = {"SCREEN_BY_NAME": owners, "SCREEN_BY_ID": owners}
    for table in ("SCREEN_CLOSED", "CELLS", "DIM", "NATIVE", "TRIGGERS", "OVERLAY_ACTION", "BADGES"):
        routed[table] = [short[n] for n in getattr(fs, table)]

    sites = {}
    for path in sorted(glob.glob(os.path.join(lib, "*.py"))):
        name = os.path.splitext(os.path.basename(path))[0]
        if name.startswith("featurecalls_"):
            continue
        tree, aliases = parse(path), {}
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for x in n.names:
                    mod = x.name.rsplit(".", 1)[-1]
                    if mod.startswith("featurecalls_"):
                        aliases[x.asname or mod] = mod.removeprefix("featurecalls_")
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef) and isinstance(n.body[-1], ast.Return):
                got = n.body[-1].value
                if isinstance(got, ast.Name) and got.id in aliases:
                    aliases[n.name] = aliases[got.id]
        if aliases:
            Sites(name, aliases, sites).visit(tree)

    contacts = []
    for m in MODULES:
        for fn in functions(parse(os.path.join(lib, f"featurecalls_{m}.py"))):
            got = features_of(fn, routed)
            if not got:
                sys.exit(f"featurecalls_{m}.{fn.name}: 부르는 기능을 못 읽었다")
            contacts.append({"module": m, "hook": fn.name, "features": got,
                             "sites": sorted(sites.get((m, fn.name), []))})
    if len(contacts) < 40 or sum(len(c["sites"]) for c in contacts) < 40:
        sys.exit("접점을 거의 못 찾았다 — 공허한 픽스처")

    # `_plugin_surface` 는 상태를 안 읽는다 — 빈 객체로 부른다.
    surface = serverio.ServerIOMixin._plugin_surface(object.__new__(serverio.ServerIOMixin))
    if not surface["commands"] or not surface["settings"]:
        sys.exit("표면이 비었다 — 공허한 픽스처")
    unused = [c["hook"] for c in contacts if not c["sites"]]
    if unused:
        sys.exit(f"부르는 자리를 못 찾은 접점: {unused}")
    from pytmuxlib import featurecalls_life
    doc = {
        "contacts": contacts,
        "upstream_caps": featurecalls_life.upstream_caps(),
        "surface": surface,
        "folds": folds(),
        "identity": identity(),
    }
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{a.out}: 접점 {len(contacts)}개 · 부르는 자리 {sum(len(c['sites']) for c in contacts)}개")


if __name__ == "__main__":
    main()

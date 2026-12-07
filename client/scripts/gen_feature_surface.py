#!/usr/bin/env python3
"""정본의 **기능 표면 칸** 전수를 픽스처로 뽑는다 (pytmux-570 → pytmux-814 S15b).

# 왜 필요한가

정본 클라의 기능 진입점은 파이썬 객체를 주고받아 소켓을 못 건넌다. GUI 에는 ⓐ 서버가 지어 보내는
선언형 다리(`plugin_surface`·`plugin_cells`·`plugin_badges`·`plugin_screen` … — 와이어 이름은 D1 로
역사적 이름 그대로)로 건너온 것과 ⓑ 손으로 옮긴 것만 있다. `spec_screen_conformance` 같은 자는
«건너온 것이 맞나» 를 잰다 — **«안 건너온 것이 있나»** 를 재는 자가 이 대장이다
(`crates/proto/tests/feature_surface_ledger.rs`).

# 모집단 — «훅 칸» 에서 «기능 표면 칸» 으로

종전(`gen_plugin_hooks.py`)에는 «정본 플러그인이 구현한 레지스트리 훅 × 플러그인» 이었다. 레지스트리는
플러그인 제거 S13 에서 사라졌고, 그 자리를 이제 셋이 쥔다 — 그 셋을 **그대로** 센다:

1. **직접 호출 모듈**(AST · import 하지 않는다): `pytmuxlib/clientfeatures.py`(정본 클라 → 기능)와
   `pytmuxlib/featurecalls_{life,io,screens}.py`(서버 → 기능)의 최상위 공개 함수마다 그 함수가 부르는
   기능 모듈 → 칸 `(축, 함수, 기능)`. 기능이 하나도 안 걸리는 함수는 기능 `-` 한 칸이다.
   `clientfeatures.FeatureAppMixin` 의 메서드(기능 진입점)는 축 `entry` 다.
2. **S11 라우팅 표**(`featurecalls_screens` 의 `SCREEN_OWNERS`·`CELLS`·`DIM`·`NATIVE`·`TRIGGERS`·
   `OVERLAY_ACTION`·`BADGES`·`SCREEN_CLOSED`) → 칸 `(route, 표 이름, 기능)` 과 `(screen, 담당, 화면 id)`.
3. **S01 표면 골든**(`tests/fixtures/plugin_removal_surface.json` 의 `lines`) → 칸 `(golden, 종류, 줄)`.

기능 이름은 기능 모듈의 최상위 `NAME = "…"`(와이어 이름)에서 읽는다(AST).
⛔ 이 생성기는 레지스트리도 `pytmuxlib/plugins` 도 읽지 않는다 — 거기 기대면 그 디렉터리가 사라지는
순간 조용히 빈 픽스처를 낸다(대장의 하한이 그것을 잡지만, 애초에 기대지 않는다).

다리 이름(`bridges`): 서버 `serverio._plugin_surface` 가 싣는 칸(`plugin_surface.<칸>`) ∪
`featurecalls_*.py` 의 최상위 `def plugin_*`(서버가 클라에 나르는 선언형 기제 — 이름 = 와이어 훅).

    python3 scripts/gen_feature_surface.py [--pytmux ..]
"""

import argparse
import ast
import json
import os
import sys

OUT = os.path.join("crates", "proto", "tests", "fixtures", "feature_surface.json")

#: 직접 호출 모듈 → 축 이름.
CALL_MODULES = (
    ("clientfeatures.py", "client"),
    ("featurecalls_life.py", "life"),
    ("featurecalls_io.py", "io"),
    ("featurecalls_screens.py", "screens"),
)
#: S11 라우팅 표 중 «기능 이름 튜플» 인 것.
ROUTE_TUPLES = ("CELLS", "DIM", "NATIVE", "TRIGGERS", "OVERLAY_ACTION", "BADGES", "SCREEN_CLOSED")
GOLDEN = os.path.join("tests", "fixtures", "plugin_removal_surface.json")


class Features:
    """모듈 경로 → 기능 와이어 이름(모듈 또는 가장 가까운 상위 패키지의 `NAME`)."""

    def __init__(self, root):
        self.root = root
        self.cache = {}

    def _file(self, dotted):
        base = os.path.join(self.root, *dotted.split("."))
        for path in (os.path.join(base, "__init__.py"), base + ".py"):
            if os.path.isfile(path):
                return path
        return None

    def name_of(self, dotted):
        if dotted in self.cache:
            return self.cache[dotted]
        out = None
        parts = dotted.split(".")
        while len(parts) > 1 and out is None:
            path = self._file(".".join(parts))
            if path:
                for node in ast.parse(open(path, encoding="utf-8").read()).body:
                    if (isinstance(node, ast.Assign) and len(node.targets) == 1
                            and getattr(node.targets[0], "id", None) == "NAME"
                            and isinstance(node.value, ast.Constant)):
                        out = node.value.value
            parts.pop()
        self.cache[dotted] = out
        return out


def _imports(node, pkg):
    """`node` 아래 `from . import x as y` 류 → {별칭: 모듈 경로}."""
    out = {}
    for n in ast.walk(node):
        if isinstance(n, ast.ImportFrom) and n.level >= 1:
            base = pkg.split(".")[: len(pkg.split(".")) - (n.level - 1)]
            mod = ".".join(base + ([n.module] if n.module else []))
            for a in n.names:
                out[a.asname or a.name] = mod + "." + a.name
    return out


def _returners(tree, pkg):
    """`def f(): from .x import y; return y` 꼴 → {f: 모듈 경로}(`clientfeatures._blocks`)."""
    out = {}
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef):
            local = _imports(fn, pkg)
            for n in ast.walk(fn):
                if isinstance(n, ast.Return) and isinstance(n.value, ast.Name) and n.value.id in local:
                    out[fn.name] = local[n.value.id]
    return out


def _literal_tuples(tree):
    """모듈 최상위 `X = (…)` 튜플 → {X: 원소 노드들}."""
    out = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Tuple)):
            out[node.targets[0].id] = node.value.elts
    return out


def call_cells(path, axis, feats, known):
    """한 직접 호출 모듈의 `(축, 함수, 기능)` 칸들."""
    tree = ast.parse(open(path, encoding="utf-8").read())
    pkg = "pytmuxlib"
    top = _imports(ast.Module(body=[n for n in tree.body if not isinstance(
        n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], type_ignores=[]), pkg)
    returners = _returners(tree, pkg)
    tuples = _literal_tuples(tree)

    def refs(fn):
        alias = dict(top)
        alias.update(_imports(fn, pkg))
        for n in ast.walk(fn):  # b = _blocks()
            if (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                    and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", None) in returners):
                alias[n.targets[0].id] = returners[n.value.func.id]
        out = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Attribute):
                v = n.value
                if isinstance(v, ast.Name) and v.id in alias:
                    out.add(feats.name_of(alias[v.id]))
                elif isinstance(v, ast.Call) and getattr(v.func, "id", None) in returners:
                    out.add(feats.name_of(returners[v.func.id]))
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in alias:
                out.add(feats.name_of(alias[n.id]))  # `for feature in (claude, ime, …)`
            elif isinstance(n, ast.Name) and n.id in tuples:  # INIT_ORDER · CAPS · CELLS …
                for e in tuples[n.id]:
                    if isinstance(e, ast.Name) and e.id in alias:
                        out.add(feats.name_of(alias[e.id]))
                    elif isinstance(e, ast.Constant) and e.value in known:
                        out.add(e.value)
        out.discard(None)
        return out

    cells = []
    for node in tree.body:
        fns = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            fns = [(axis, node)]
        elif isinstance(node, ast.ClassDef) and axis == "client":
            fns = [("entry", m) for m in node.body
                   if isinstance(m, ast.FunctionDef) and not m.name.startswith("__")]
        for ax, fn in fns:
            got = refs(fn) or {"-"}
            cells += [(ax, fn.name, f) for f in sorted(got)]
    return cells


def route_cells(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    tuples = _literal_tuples(tree)
    cells = []
    for name in ROUTE_TUPLES:
        if name not in tuples:
            sys.exit(f"featurecalls_screens.{name} 를 못 찾았다 — S11 라우팅 표 모양이 바뀌었다")
        cells += [("route", name, e.value) for e in tuples[name]]
    if "SCREEN_OWNERS" not in tuples:
        sys.exit("featurecalls_screens.SCREEN_OWNERS 를 못 찾았다")
    for row in tuples["SCREEN_OWNERS"]:
        owner, _names, ids = ast.literal_eval(row)
        cells.append(("route", "SCREEN_OWNERS", owner))
        cells += [("screen", owner, i) for i in ids]
    return cells


def bridges(lib):
    out = []
    tree = ast.parse(open(os.path.join(lib, "serverio.py"), encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_plugin_surface":
            for ret in ast.walk(node):
                if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Dict):
                    out = ["plugin_surface." + k.value for k in ret.value.keys
                           if isinstance(k, ast.Constant)]
    if not out:
        sys.exit("serverio._plugin_surface 의 반환 dict 를 못 찾았다 — 정본 모양이 바뀌었다")
    names = set()
    for f, _axis in CALL_MODULES:
        tree = ast.parse(open(os.path.join(lib, f), encoding="utf-8").read())
        names |= {n.name for n in tree.body
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("plugin_")}
    return sorted(out) + sorted(names)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    lib = os.path.join(root, "pytmuxlib")
    feats = Features(root)

    # 라우팅 표의 글자(와이어 이름)를 «아는 기능 이름» 으로 먼저 모은다 — 튜플 안 문자열을 기능으로 읽을 때 쓴다.
    routes = route_cells(os.path.join(lib, "featurecalls_screens.py"))
    known = {f for ax, _k, f in routes if ax == "route"}
    for f, axis in CALL_MODULES:  # 첫 바퀴는 `NAME` 을 모으기만 한다(`CAPS = ("blocks",)` 같은 글자를 읽으려고)
        call_cells(os.path.join(lib, f), axis, feats, known)
    known |= set(feats.cache.values()) - {None}
    cells = list(routes)
    for f, axis in CALL_MODULES:
        cells += call_cells(os.path.join(lib, f), axis, feats, known)
    features = sorted({f for ax, _k, f in cells if ax in ("client", "entry", "life", "io", "screens", "route")}
                      - {"-"})
    if len(features) < 10:
        sys.exit(f"기능이 {len(features)} 개만 잡혔다 — 직접 호출 모듈 모양이 바뀌었을 것이다")

    golden = json.load(open(os.path.join(root, GOLDEN), encoding="utf-8"))["lines"]
    for line in golden:
        kind, _sep, item = line.partition(":")
        cells.append(("golden", kind, item))

    cells = sorted(set(cells))
    payload = {
        "_comment": "python3 scripts/gen_feature_surface.py 로 생성. 출처 = pytmuxlib/clientfeatures.py · "
                    "featurecalls_{life,io,screens}.py(AST — 직접 호출과 S11 라우팅 표) · "
                    "tests/fixtures/plugin_removal_surface.json(S01 골든) · serverio._plugin_surface.",
        "features": features,
        "cells": [{"axis": a, "key": k, "feature": f} for a, k, f in cells],
        "bridges": bridges(lib),
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    by_axis = {}
    for a, _k, _f in cells:
        by_axis[a] = by_axis.get(a, 0) + 1
    print(f"기능 {len(features)} · 칸 {len(cells)} {by_axis} → {args.out}")


if __name__ == "__main__":
    main()

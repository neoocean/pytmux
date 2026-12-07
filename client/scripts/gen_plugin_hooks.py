#!/usr/bin/env python3
"""정본 플러그인 **클라 훅 × 플러그인** 전수를 픽스처로 뽑는다 (pytmux-570).

# 왜 필요한가

정본 클라의 플러그인 훅은 파이썬 객체를 주고받아 소켓을 못 건넌다. GUI 에는 ⓐ 선언형 다리
(`plugin_surface`·`plugin_cells`·`plugin_badges`·`plugin_screen` …)로 건너온 것과 ⓑ 손으로 옮긴 것만 있다.
`plugin_screen_conformance` 같은 자는 «건너온 것이 맞나» 를 잰다 — **«안 건너온 것이 있나»** 를 재는 자가
없었고, 그래서 플러그인이 훅을 하나 더 쓰기 시작해도 아무도 울지 않았다.

# 어떻게 뽑나 (손으로 적은 이름 0)

- 훅 이름: `pytmuxlib/plugins/__init__.py` 의 `Registry` 를 **AST 로** 읽어 메서드마다 그 안의
  `getattr(p, "<이름>")`·`hasattr(p, "<이름>")` 문자열을 모은다(그 문자열이 플러그인 쪽 훅 이름이다).
- 클라 훅 판정: 정본 클라 모듈(`pytmuxlib/client*.py`)이 `.plugins.<메서드>` 로 부르는 메서드 ∪ 첫 인자가
  `app` 인 메서드(`client_overlay_covers` 처럼 렌더 모듈에서 부르는 것) ∪ `client_` 접두(`client_caps` —
  S12 뒤로 정본 클라는 레지스트리를 안 부른다). 나머지는 `server_hooks` 로 따로 싣는다.
- 칸: `_discover()` 의 기능 모듈마다 그 훅이 **있나**(S13a 에서 옮긴 자리는 `_lookup` 이 잇는다) — 호출 가능하면 등록, 자료(`commands` 등)는 비어 있지 않을
  때만, `settings` 는 불러서 비어 있지 않을 때만.
- 다리 이름: 서버 `serverio._plugin_surface` 가 싣는 칸(`plugin_surface.<칸>`) ∪ `Registry` 의 `plugin_*` 메서드
  ∪ `pytmuxlib/featurecalls_*.py` 의 최상위 `def plugin_*`(AST — 서버가 클라에 나르는 선언형 훅). GUI 대장의
  `Declared(<다리>)` 가 이 집합 안이어야 한다. 뒤엣것은 pytmux-810 S11 부터다: 디스패치가 레지스트리를 떠나
  `featurecalls_screens` 같은 모듈의 함수(이름 = 와이어 훅 이름)가 됐고, S13 이 `Registry` 를 지워도 다리
  이름은 그 함수들에서 그대로 나온다(합집합이라 지금은 두 출처가 같은 이름을 낸다 — 픽스처 차이 0).

    python3 scripts/gen_plugin_hooks.py [--pytmux ..]
"""

import argparse
import ast
import glob
import json
import os
import re
import sys

OUT = os.path.join("crates", "proto", "tests", "fixtures", "plugin_hooks.json")

# 레지스트리 메서드인데 훅이 아닌 것(관리용) — 이름 그대로 뺀다.
_NOT_HOOKS = {"__init__", "_blocks_sources", "_reopen"}


def registry_methods(src):
    tree = ast.parse(src)
    reg = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Registry")
    out = {}
    for fn in reg.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name in _NOT_HOOKS:
            continue
        names = set()
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("getattr", "hasattr")
                    and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)):
                names.add(node.args[1].value)
        names.discard("name")
        args = [a.arg for a in fn.args.args]
        if names:
            out[fn.name] = {"attrs": sorted(names), "app_arg": len(args) > 1 and args[1] == "app"}
    return out


def featurecall_bridges(lib):
    """`pytmuxlib/featurecalls_*.py` 의 **최상위** `def plugin_*` 이름들(AST — import 하지 않는다)."""
    out = set()
    for path in sorted(glob.glob(os.path.join(lib, "featurecalls_*.py"))):
        tree = ast.parse(open(path, encoding="utf-8").read())
        out |= {n.name for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("plugin_")}
    return out


def surface_keys(serverio_src):
    tree = ast.parse(serverio_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_plugin_surface":
            for ret in ast.walk(node):
                if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Dict):
                    return sorted(k.value for k in ret.value.keys if isinstance(k, ast.Constant))
    sys.exit("serverio._plugin_surface 의 반환 dict 를 못 찾았다 — 정본 모양이 바뀌었다")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    sys.path.insert(0, root)
    lib = os.path.join(root, "pytmuxlib")

    methods = registry_methods(open(os.path.join(lib, "plugins", "__init__.py"), encoding="utf-8").read())
    called = set()
    for path in glob.glob(os.path.join(lib, "client*.py")):
        called |= set(re.findall(r"\.plugins\.(\w+)", open(path, encoding="utf-8").read()))
    # `client_` 접두는 그 자체로 클라 훅이다(pytmux-811 S12): 정본 클라가 레지스트리를 안 거치고
    # `clientfeatures` 로 기능을 직접 부르면서 `.plugins.client_caps` 호출이 사라졌다 — 그 이름만
    # 첫 인자가 `app` 이 아니라, 접두가 없으면 서버 훅으로 잘못 갈린다.
    client = {m: v for m, v in methods.items()
              if m in called or v["app_arg"] or m.startswith("client_")}
    server = sorted(m for m in methods if m not in client)

    from pytmuxlib import plugins as P
    found = P._discover()
    names = sorted(getattr(p, "NAME") for p in found)
    if len(found) < 10:
        sys.exit(f"플러그인이 {len(found)} 개만 잡혔다 — import 가 깨졌을 것이다")

    # pytmux-812 S13a: 기능은 `PLUGIN` 객체가 아니라 **모듈**이고 정본 클라는 `clientfeatures` 로
    # 직접 부른다. 훅이 사는 자리가 둘 바뀌었다 — 칸의 뜻(그 기능이 그 훅을 쓰나)은 그대로라
    # 여기서 옛 이름을 새 자리로 잇는다(픽스처 차이 0):
    #   ⓐ `attach_client` → 기능 모듈의 `init_client`(`clientfeatures.init_state` 가 부른다).
    #   ⓑ blocks 의 클라 훅 → `blocks.clientside` 의 모듈 함수(종전 PLUGIN 메서드가 그리로 지연
    #      위임했다) · hello 능력 `client_caps` → `clientfeatures.CAPS`.
    import importlib
    _BLOCKS_CLIENT = {"handle_message": "handle_message", "handle_command": "handle_command",
                      "client_mode_key": "client_mode_key", "client_click": "client_click",
                      "client_band_click": "client_band_click", "client_hit": "client_hit",
                      "client_statusbar_badges": "client_statusbar_badges",
                      "client_render_after": "client_render",
                      "client_panes_changed": "forget_panes"}

    def _lookup(plugin, attr):
        if attr == "attach_client":
            return getattr(plugin, "init_client", None)
        if getattr(plugin, "NAME", None) == "blocks":
            if attr in _BLOCKS_CLIENT:
                side = importlib.import_module("pytmuxlib.blocks.clientside")
                return getattr(side, _BLOCKS_CLIENT[attr], None)
            if attr == "client_caps":
                return importlib.import_module("pytmuxlib.clientfeatures").CAPS
        return getattr(plugin, attr, None)

    def registers(plugin, attr):
        value = _lookup(plugin, attr)
        if value is None:
            return False
        if attr == "settings" and callable(value):
            descs, cats = value()
            return bool(descs) or bool(cats)
        return callable(value) or bool(value)

    cells = []
    hooks = []
    for method in sorted(client):
        for attr in client[method]["attrs"]:
            hooks.append(attr)
            for plugin in sorted(found, key=lambda p: p.NAME):
                if registers(plugin, attr):
                    cells.append({"hook": attr, "plugin": plugin.NAME})
    hooks = sorted(set(hooks))
    cells = sorted({(c["hook"], c["plugin"]) for c in cells})

    bridges = ["plugin_surface." + k for k in surface_keys(
        open(os.path.join(lib, "serverio.py"), encoding="utf-8").read())]
    bridges += sorted({m for m in methods if m.startswith("plugin_")} | featurecall_bridges(lib))

    payload = {
        "_comment": "python3 scripts/gen_plugin_hooks.py 로 생성. 출처 = pytmuxlib/plugins/__init__.py "
                    "Registry(AST) · pytmuxlib/client*.py 의 호출 · plugins._discover() · serverio._plugin_surface.",
        "plugins": names,
        "client_hooks": hooks,
        "server_hooks": server,
        "cells": [{"hook": h, "plugin": p} for h, p in cells],
        "bridges": bridges,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    print(f"플러그인 {len(names)} · 클라 훅 {len(hooks)} · 칸 {len(cells)} → {args.out}")


if __name__ == "__main__":
    main()

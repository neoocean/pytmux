"""플러그인 개념은 **없어졌다** — RETIRED 오라클 (pytmux-812 · 플러그인 제거 S13b).

시나리오 `pytmux/plugin_removal_scenario_2026-12-06` R2·R12·R16. 레지스트리
(`pytmuxlib/plugins/__init__.py` 의 `Registry`·`_discover`·`load`·`get`·`PLUGIN_MODULES`)와
기능 모듈의 `PLUGIN` 싱글턴은 지워졌다. 기능은 늘 실리고(`features.FEATURE_PACKAGES`), 코어는
기능의 모듈 함수를 직접 부른다(`featurecalls_*`·`clientfeatures`). 이 파일은 그 개념이 **조용히
돌아오면** 운다.

# ⚠ namespace 패키지 함정 — import 실패로 재지 않는다

`pytmuxlib/plugins/claude-code/db/`(옛 자리 토큰 DB — 사용자 데이터라 코드가 지우지 않는다,
`ipc.TOKENS_DB_OLD_DIR`)와 `__pycache__` 잔존물이 남아 있으면 `__init__.py` 가 없어도
`import pytmuxlib.plugins` 는 **namespace 패키지로 성공한다**. 그래서 «import 가 실패한다» 는
오라클이 못 된다. 대신 여섯 갈래를 소스로 잰다:

  ⓐ `pytmuxlib/plugins/` 아래에 `.py` 가 없다(있다면 namespace 가 아닌 진짜 모듈이다)
  ⓑ AST: `pytmuxlib.plugins` 를 import 하는 문장 · `Registry`/`_discover`/`PLUGIN_MODULES` 이름이
     `pytmuxlib/`·`scripts/`·`qa/`·`client/scripts/`·`tests/` 코드에 없다(주석·문자열은 안 센다 —
     `TOKENS_DB_OLD_DIR` 같은 **경로** 상수는 import 가 아니라서 걸리지 않는다)
  ⓒ `pytmuxlib/**` 모듈 최상위에 `PLUGIN` 이 없다
  ⓓ `pytmuxlib/**` 에 `pkgutil` 기반 발견 로더(`import pkgutil`·`iter_modules`·`walk_packages`)가 없다
  ⓔ 서버 import 경로(서버 모듈 + `features.import_all()`)가 `textual` 을 import 하지 않는다
  ⓕ 명령 표(정본 클라 명령·도구 표·자동완성·무인자·설정·서버 `_CMD_TABLE`)에 `plugins`·
     `plugin-manager` 가 없다

각 갈래는 **판정 함수**와 **대조군(뮤테이션)** 이 짝이다 — 대조군은 옛 모양을 임시 트리·표에
심어 같은 판정 함수가 실제로 무는지 잰다(판정이 공허하게 0 을 내는 것을 막는다).

(`test_plugin_manager_retired.py` 가 관리 표면 — 설정 링크·화면 클래스·`:plugins` 입력 — 을 따로 잰다.
여기 ⓕ 는 그 표들의 «이름 부재» 를 한 판정으로 묶은 것이다.)
"""
import ast
import os
import subprocess
import sys
import tempfile

import harness  # noqa: F401  (경로 설정)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: ⓑ 가 훑는 최상위 디렉터리(저장소 상대).
SCAN_DIRS = ("pytmuxlib", "scripts", "qa", os.path.join("client", "scripts"), "tests")
#: 코드에 다시 나타나면 안 되는 레지스트리 이름(이름 그대로 — `_discover_logs` 같은 다른 이름은 무관).
RETIRED_NAMES = frozenset({"Registry", "_discover", "PLUGIN_MODULES"})
RETIRED_MODULE = "pytmuxlib.plugins"
RETIRED_COMMANDS = ("plugins", "plugin-manager")

def _py_files(root, rel_dirs):
    for rel in rel_dirs:
        base = os.path.join(root, rel)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "target", ".git")]
            for fn in filenames:
                if fn.endswith(".py"):
                    path = os.path.join(dirpath, fn)
                    yield os.path.relpath(path, root).replace(os.sep, "/"), path


# ── ⓐ 레지스트리 모듈 파일 ─────────────────────────────────────────────────────

def plugin_py_files(root):
    """`<root>/pytmuxlib/plugins/` 아래의 `.py` (저장소 상대). `__pycache__` 의 `.pyc` 는 안 센다."""
    return sorted(rel for rel, _p in _py_files(root, (os.path.join("pytmuxlib", "plugins"),)))


def test_a_no_python_file_under_the_old_plugins_dir():
    found = plugin_py_files(ROOT)
    assert not found, f"`pytmuxlib/plugins/` 아래에 .py 가 돌아왔다(레지스트리 부활): {found}"
    # 남아 있어도 되는 것은 namespace 잔존물뿐이다 — 실린다면 파일 없는 namespace 여야 한다.
    import importlib.util
    spec = importlib.util.find_spec(RETIRED_MODULE)
    assert spec is None or spec.origin in (None, "namespace"), \
        f"`{RETIRED_MODULE}` 가 진짜 모듈로 실린다: {spec.origin}"


def test_a_control_a_revived_registry_file_is_caught():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "pytmuxlib", "plugins", "claude-code", "db")
        os.makedirs(d)                                   # 남아도 되는 잔존물(데이터 디렉터리)
        assert plugin_py_files(tmp) == [], "데이터 디렉터리만 있는데 울었다"
        with open(os.path.join(tmp, "pytmuxlib", "plugins", "__init__.py"), "w") as f:
            f.write("")                                  # 빈 `__init__.py` 하나로도 부활이다
        assert plugin_py_files(tmp) == ["pytmuxlib/plugins/__init__.py"]


# ── ⓑ AST: import · 이름 ──────────────────────────────────────────────────────

def _is_retired_module(name):
    return name == RETIRED_MODULE or name.startswith(RETIRED_MODULE + ".")


def retired_refs(src, rel):
    """소스 한 벌에서 레지스트리로 닿는 **코드** 자리를 `["<rel>:<줄>: <무엇>"]` 으로.

    잡는 것: `import pytmuxlib.plugins[.x]` · `from pytmuxlib.plugins[.x] import …` ·
    `from pytmuxlib import plugins` · (`pytmuxlib/` 안의) `from . import plugins`·`from .plugins …`·
    `from .. import plugins` · `importlib.import_module("pytmuxlib.plugins…")`/`__import__(…)` ·
    이름/속성 `Registry`·`_discover`·`PLUGIN_MODULES`. 주석·문자열(경로 상수 포함)은 안 센다."""
    tree = ast.parse(src, rel)
    in_pkg = rel.startswith("pytmuxlib/")
    pkg_parts = rel.split("/")[:-1]                       # 이 파일이 든 패키지 경로
    bad = []

    def hit(node, what):
        bad.append(f"{rel}:{node.lineno}: {what}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _is_retired_module(a.name):
                    hit(node, f"import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            elif in_pkg:
                up = pkg_parts[:len(pkg_parts) - (node.level - 1)] if node.level > 1 else pkg_parts
                base = ".".join(up + ([node.module] if node.module else []))
            else:
                continue
            if _is_retired_module(base):
                hit(node, f"from {base} import …")
            elif base and any(_is_retired_module(f"{base}.{a.name}") for a in node.names):
                hit(node, f"from {base} import plugins")
        elif isinstance(node, ast.Call):
            fn = node.func
            fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if fname in ("import_module", "__import__") and node.args \
                    and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str) \
                    and _is_retired_module(node.args[0].value):
                hit(node, f"{fname}({node.args[0].value!r})")
        elif isinstance(node, ast.Name) and node.id in RETIRED_NAMES:
            hit(node, node.id)
        elif isinstance(node, ast.Attribute) and node.attr in RETIRED_NAMES:
            hit(node, f".{node.attr}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and node.name in RETIRED_NAMES:
            hit(node, f"def/class {node.name}")
    return bad


def _scan_tree(root):
    out = {}
    for rel, path in _py_files(root, SCAN_DIRS):
        with open(path, encoding="utf-8") as f:
            src = f.read()
        refs = retired_refs(src, rel)
        if refs:
            out[rel] = refs
    return out


def test_b_nothing_reaches_for_the_registry():
    found = _scan_tree(ROOT)
    assert len(list(_py_files(ROOT, ("pytmuxlib",)))) > 100, "훑은 파일이 너무 적다 — 공허하다"
    bad = found
    assert not bad, "레지스트리로 닿는 코드가 돌아왔다:\n" + "\n".join(
        r for refs in bad.values() for r in refs)


def test_b_control_every_shape_is_caught_and_paths_are_not():
    caught = {
        "pytmuxlib/a.py": "import pytmuxlib.plugins\n",
        "pytmuxlib/b.py": "import pytmuxlib.plugins as plugins\n",
        "pytmuxlib/c.py": "from pytmuxlib import plugins\n",
        "pytmuxlib/d.py": "from . import plugins\n",
        "pytmuxlib/e.py": "from .plugins import Registry\n",
        "pytmuxlib/claude/f.py": "from .. import plugins\n",
        "pytmuxlib/claude/g.py": "from ..plugins import load\n",
        "scripts/h.py": "from pytmuxlib.plugins import load\n",
        "tests/i.py": "import importlib\nimportlib.import_module('pytmuxlib.plugins')\n",
        "qa/j.py": "x = reg._discover()\n",
        "client/scripts/k.py": "for m in PLUGIN_MODULES:\n    pass\n",
        "pytmuxlib/l.py": "class Registry:\n    pass\n",
    }
    for rel, src in caught.items():
        assert retired_refs(src, rel), f"대조군을 못 물었다: {rel}: {src!r}"
    clean = {
        # 경로 상수(옛 토큰 DB 자리) · 비슷한 다른 이름 · 문자열/주석 속 낱말은 안 문다.
        "pytmuxlib/ipc.py": ('TOKENS_DB_OLD_DIR = os.path.join(_PKG_DIR, "plugins", '
                             '"claude-code", "db")\n'),
        "scripts/m.py": "def _discover_logs():\n    pass\n# Registry · PLUGIN_MODULES 는 걷혔다\n",
        "tests/n.py": "s = 'from pytmuxlib import plugins'\n",
        "pytmuxlib/o.py": "from . import features\nmsg = {'plugins': []}\n",
    }
    for rel, src in clean.items():
        assert not retired_refs(src, rel), (rel, retired_refs(src, rel))
    # 트리 단위 대조군: 임시 트리에 한 줄을 심으면 `_scan_tree` 가 그 파일을 낸다.
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "pytmuxlib"))
        with open(os.path.join(tmp, "pytmuxlib", "server.py"), "w", encoding="utf-8") as f:
            f.write("from . import plugins\nplugins.load()\n")
        assert list(_scan_tree(tmp)) == ["pytmuxlib/server.py"]


# ── ⓒ 모듈 최상위 PLUGIN ──────────────────────────────────────────────────────

def module_level_plugin(src, rel):
    tree = ast.parse(src, rel)
    out = []
    for node in tree.body:
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        for t in targets:
            if isinstance(t, ast.Name) and t.id == "PLUGIN":
                out.append(f"{rel}:{node.lineno}")
    return out


def test_c_no_module_level_plugin_singleton():
    bad = []
    for rel, path in _py_files(ROOT, ("pytmuxlib",)):
        with open(path, encoding="utf-8") as f:
            bad += module_level_plugin(f.read(), rel)
    assert not bad, f"모듈 최상위 `PLUGIN` 이 돌아왔다: {bad}"


def test_c_control_a_singleton_is_caught():
    src = "class _ClockPlugin:\n    pass\n\nPLUGIN = _ClockPlugin()\n"
    assert module_level_plugin(src, "pytmuxlib/overlays/clock/__init__.py")
    assert module_level_plugin("PLUGIN: object = None\n", "pytmuxlib/x.py")
    # 함수 안의 지역 이름은 싱글턴이 아니다.
    assert not module_level_plugin("def f():\n    PLUGIN = 1\n", "pytmuxlib/x.py")


# ── ⓓ pkgutil 발견 로더 ───────────────────────────────────────────────────────

def pkgutil_discovery(src, rel):
    tree = ast.parse(src, rel)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == "pkgutil" for a in node.names):
            out.append(f"{rel}:{node.lineno}: import pkgutil")
        elif isinstance(node, ast.ImportFrom) and node.module == "pkgutil":
            out.append(f"{rel}:{node.lineno}: from pkgutil import …")
        elif isinstance(node, ast.Attribute) and node.attr in ("iter_modules", "walk_packages"):
            out.append(f"{rel}:{node.lineno}: .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in ("iter_modules", "walk_packages"):
            out.append(f"{rel}:{node.lineno}: {node.id}")
    return out


def test_d_no_pkgutil_discovery_in_the_core():
    bad = []
    for rel, path in _py_files(ROOT, ("pytmuxlib",)):
        with open(path, encoding="utf-8") as f:
            bad += pkgutil_discovery(f.read(), rel)
    assert not bad, f"디렉터리 훑기 발견 로더가 돌아왔다: {bad}"


def test_d_control_the_old_loader_is_caught():
    old = ("import pkgutil, importlib\n"
           "def _discover():\n"
           "    for m in pkgutil.iter_modules(__path__):\n"
           "        importlib.import_module(m.name)\n")
    assert len(pkgutil_discovery(old, "pytmuxlib/plugins/__init__.py")) == 2
    assert pkgutil_discovery("from pkgutil import walk_packages\n", "pytmuxlib/x.py")
    # 문서 속 낱말(`pkgutil.iter_modules` 를 설명하는 docstring)은 안 문다.
    assert not pkgutil_discovery('"""`pkgutil.iter_modules` 훑기는 걷혔다."""\n',
                                 "pytmuxlib/features.py")


# ── ⓔ 서버 import 경로에 textual 없음 ──────────────────────────────────────────

_PROBE = (
    "import sys\n"
    "sys.path.insert(0, %r)\n"
    "def leaked():\n"
    "    return sorted(m for m in sys.modules if m == 'textual' or m.startswith('textual.'))\n"
    "import pytmuxlib.server, pytmuxlib.serverio\n"
    "from pytmuxlib import features\n"
    "features.import_all()\n"
    "print('SERVER', len(leaked()), leaked()[:3])\n"
    # 대조군: 같은 탐침이 정본 클라 화면 모듈을 실으면 textual 을 **본다** — 탐침이 눈멀지 않았다.
    "import pytmuxlib.clientscreens\n"
    "print('CONTROL', len(leaked()))\n"
)


def test_e_the_server_import_path_does_not_import_textual():
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    r = subprocess.run([sys.executable, "-c", _PROBE % ROOT], capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    lines = dict(ln.split(" ", 1) for ln in r.stdout.splitlines() if " " in ln)
    assert lines.get("SERVER", "").startswith("0 "), f"서버 경로가 textual 을 실었다: {r.stdout}"
    assert int(lines.get("CONTROL", "0")) > 0, f"대조군이 textual 을 못 봤다(탐침이 공허): {r.stdout}"


# ── ⓕ 명령 표 ─────────────────────────────────────────────────────────────────

def _first(row):
    if isinstance(row, dict):
        return row.get("key") or row.get("name")
    if isinstance(row, (list, tuple)):
        return row[0] if row else None
    return row


def retired_in_tables(tables):
    """`{표 이름: 반복 가능한 줄}` 에서 걷은 이름이 든 자리를 `["<표>: <이름>"]` 으로."""
    out = []
    for tname, rows in tables.items():
        for row in rows:
            name = _first(row)
            if name in RETIRED_COMMANDS:
                out.append(f"{tname}: {name}")
            if isinstance(row, dict) and row.get("link") in RETIRED_COMMANDS:
                out.append(f"{tname}: link {row.get('link')}")
    return out


def _live_tables():
    from pytmuxlib import clientutil as cu
    from pytmuxlib.servercmd import _CMD_TABLE
    return {
        "COMMANDS": cu.COMMANDS, "TOOL_COMMANDS": cu.TOOL_COMMANDS,
        "ALL_COMMANDS": cu.ALL_COMMANDS,
        "COMPLETIONS": cu.COMPLETIONS, "COMMAND_NOARG": cu.COMMAND_NOARG,
        "TOOL_NOARG": cu.TOOL_NOARG, "SETTINGS": cu.SETTINGS, "TOOL_SETTINGS": cu.TOOL_SETTINGS,
        "MENU_ITEMS": cu.MENU_ITEMS, "TOOL_MENU_ITEMS": cu.TOOL_MENU_ITEMS,
        "_CMD_TABLE": list(_CMD_TABLE),
    }


def test_f_no_plugins_command_in_any_table():
    tables = _live_tables()
    assert len(tables["ALL_COMMANDS"]) >= 50, "명령 표가 너무 작다 — 공허하다"
    bad = retired_in_tables(tables)
    from pytmuxlib.servercmd import _CMD_TABLE
    bad += [f"_CMD_TABLE: {a}" for a in ("set_plugin_enabled", "plugin_overview")
            if a in _CMD_TABLE]
    assert not bad, f"걷은 관리 명령이 표로 돌아왔다: {bad}"


def test_f_control_a_revived_row_is_caught():
    tables = _live_tables()
    tables["COMMANDS"] = list(tables["COMMANDS"]) + [("plugins", "플러그인", "설정/기타")]
    tables["COMPLETIONS"] = list(tables["COMPLETIONS"]) + ["plugin-manager"]
    tables["SETTINGS"] = list(tables["SETTINGS"]) + [{"key": "x", "type": "link",
                                                       "link": "plugins"}]
    assert sorted(retired_in_tables(tables)) == sorted([
        "COMMANDS: plugins", "COMPLETIONS: plugin-manager", "SETTINGS: link plugins"])

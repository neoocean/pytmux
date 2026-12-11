"""내장 런타임 가지치기가 서버가 쓰는 모듈을 덜어내지 않는다 (pytmux-778).

`client/scripts/build_runtime.py` 의 `PRUNE_PREFIXES` 는 python-build-standalone 에서 덜어낼
경로의 머리 목록이다. 거기에 서버(`pytmux.py` · `pytmuxlib/**`)가 import 하는 stdlib 모듈이
걸리면, 줄인 이진은 파이썬 없는 상자에서 `ModuleNotFoundError` 로 조용히 죽는다(데몬이라
stderr 가 없다). 그래서 소스를 AST 로 훑어 **함수 안의 지연 import 까지** 모은 뒤, 목록의
어느 머리도 그 모듈 자리를 덮지 않는지 잰다 — 덩어리를 굽지 않고 도는 시험이다.

뮤테이션: `PRUNE_PREFIXES` 에 `"python/lib/python3.12/asyncio/"` 를 더하면 운다.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STDLIB = "python/lib/python3.12/"


def _build_runtime():
    path = os.path.join(REPO, "client", "scripts", "build_runtime.py")
    spec = importlib.util.spec_from_file_location("_build_runtime_778", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _server_sources():
    yield os.path.join(REPO, "pytmux.py")
    for base, dirs, files in os.walk(os.path.join(REPO, "pytmuxlib")):
        dirs[:] = [d for d in dirs if d != "__pycache__" and not d.startswith(".")]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(base, name)


def imported_top_names() -> set[str]:
    """서버 소스가 import 하는 절대 모듈의 최상위 이름(지연 import 포함)."""
    names: set[str] = set()
    for path in _server_sources():
        with open(path, "rb") as f:
            tree = ast.parse(f.read(), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


def _paths_for(name: str) -> list[str]:
    return [f"{STDLIB}{name}/__init__.py", f"{STDLIB}{name}.py",
            f"{STDLIB}lib-dynload/{name}.cpython-312-darwin.so"]


def pruned_imports(prefixes, names) -> list[str]:
    hit = []
    for name in sorted(names):
        for p in _paths_for(name):
            if any(p.startswith(pre) for pre in prefixes):
                hit.append(f"{name} ← {p}")
                break
    return hit


def test_server_imports_are_not_pruned():
    br = _build_runtime()
    names = imported_top_names()
    # 양성 대조: 훑기가 실제로 무언가를 잡는다(빈 집합이면 아래 단언이 공허해진다).
    # (`sqlite3` 는 토큰 DB 와 함께 pytmux-885 에서 서버 import 에서 빠졌다 — 대조군을 `shlex` 로.)
    for must in ("asyncio", "json", "shlex", "socket", "wcwidth"):
        assert must in names, f"AST 훑기가 {must} 를 못 잡았다 — 훑기가 고장났다"
    hit = pruned_imports(br.PRUNE_PREFIXES, names)
    assert not hit, "가지치기가 서버가 import 하는 모듈을 덜어낸다:\n  " + "\n  ".join(hit)


def test_the_check_bites_when_a_needed_module_is_pruned():
    br = _build_runtime()
    names = imported_top_names()
    bad = tuple(br.PRUNE_PREFIXES) + (f"{STDLIB}asyncio/",)
    assert pruned_imports(bad, names) == [f"asyncio ← {STDLIB}asyncio/__init__.py"]


def test_libpython_dylib_is_pruned_but_the_interpreter_is_not():
    br = _build_runtime()
    pre = br.PRUNE_PREFIXES
    assert any("python/lib/libpython3.12.dylib".startswith(p) for p in pre)
    interp = br.TARGETS["macos-arm64"]["interpreter"]          # python/bin/python3 → python3.12
    for keep in (interp, "python/bin/python3.12", f"{STDLIB}os.py", f"{STDLIB}encodings/__init__.py"):
        assert not any(keep.startswith(p) for p in pre), f"꼭 있어야 할 {keep} 가 걸린다"


def _is_main_guard(stmt) -> bool:
    return isinstance(stmt, ast.If) and "__name__" in ast.unparse(stmt.test)


def _module_level_imports(path: str) -> set[str]:
    """함수·클래스 몸과 `if __name__ == ...` 밖, 곧 import 하는 순간 도는 import 만."""
    try:
        with open(path, "rb") as f:
            tree = ast.parse(f.read())
    except (SyntaxError, ValueError):
        return set()
    out: set[str] = set()
    for stmt in tree.body:
        if _is_main_guard(stmt) or isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Import):
                out.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                out.add(node.module.split(".")[0])
    return out


def _stdlib_files(stdroot: str, name: str):
    p = os.path.join(stdroot, name)
    if os.path.isdir(p):
        for base, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in ("test", "tests", "idle_test", "__pycache__")]
            for f in files:
                if f.endswith(".py"):
                    yield os.path.join(base, f)
    elif os.path.isfile(p + ".py"):
        yield p + ".py"


def stdlib_closure(roots) -> dict[str, str]:
    """roots 에서 모듈 수준 import 로 닿는 stdlib 이름 → 처음 끌어온 파일. 시험을 돌리는
    파이썬의 stdlib 을 대리로 쓴다(덩어리의 3.12 와 판이 달라도 이 관계는 거의 안 움직인다)."""
    stdroot = os.path.dirname(os.__file__)
    seen, via, stack = set(), {}, list(roots)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        for path in _stdlib_files(stdroot, name):
            for m in _module_level_imports(path):
                if m not in seen:
                    via.setdefault(m, os.path.relpath(path, stdroot))
                    stack.append(m)
    return {n: via.get(n, "(직접)") for n in seen}


def reached_drops(drop, roots) -> list[str]:
    reach = stdlib_closure(roots)
    return [f"{n} ← {reach[n]}" for n in sorted(set(drop) & set(reach))]


def test_dropped_stdlib_is_not_reached_through_module_level_imports():
    br = _build_runtime()
    hit = reached_drops(br.STDLIB_DROP, imported_top_names())
    assert not hit, "덜어낸 stdlib 을 서버가 쓰는 stdlib 이 import 때 끌어온다:\n  " + "\n  ".join(hit)


def test_the_closure_check_bites():
    br = _build_runtime()
    # linecache 는 서버가 직접 안 부르지만 traceback 이 import 때 끌어온다.
    assert "linecache" not in imported_top_names()
    hit = reached_drops(tuple(br.STDLIB_DROP) + ("linecache",), imported_top_names())
    assert [h.split(" ")[0] for h in hit] == ["linecache"], hit


def test_windows_drops_are_data_and_not_imported():
    br = _build_runtime()
    names = imported_top_names()
    assert set(br.STDLIB_DROP).isdisjoint(names)
    for pyd in br.WIN_NATIVE_DROP:
        assert pyd.endswith(".pyd") and pyd[:-4] not in names, pyd
    # 덜어낼 확장은 덜어낼 모듈만 쓰는 것이어야 한다(_msi ← msilib).
    assert {p[:-4] for p in br.WIN_NATIVE_DROP} <= {"_msi"}


def test_server_sources_compile_without_syntax_warnings():
    """덩어리는 `.pyc` 를 안 싣는다 — 첫 기동이 전부 컴파일하고 경고는 boot.log 에 남는다.
    778 의 실측 한 바퀴에서 ncd 의 `C:\\` 독스트링이 그렇게 찍혔다(3.12 SyntaxWarning ·
    더 뒤 판에서는 SyntaxError 가 될 자리)."""
    import warnings
    found = []
    for path in _server_sources():
        with open(path, encoding="utf-8") as f:
            src = f.read()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SyntaxWarning)
            compile(src, path, "exec")
        found += [f"{os.path.relpath(path, REPO)}:{w.lineno}: {w.message}"
                  for w in caught if issubclass(w.category, SyntaxWarning)]
    assert not found, "서버 소스가 SyntaxWarning 을 낸다:\n  " + "\n  ".join(found)


if __name__ == "__main__":
    for fn in (test_dropped_stdlib_is_not_reached_through_module_level_imports,
               test_the_closure_check_bites,
               test_windows_drops_are_data_and_not_imported,
               test_server_sources_compile_without_syntax_warnings,
               test_server_imports_are_not_pruned,
               test_the_check_bites_when_a_needed_module_is_pruned,
               test_libpython_dylib_is_pruned_but_the_interpreter_is_not):
        fn()
        print("ok", fn.__name__)
    sys.exit(0)

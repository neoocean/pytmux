"""기능 목록은 정적이고 Server 의 베이스도 정적이다 (pytmux-803 · 플러그인 제거 S04).

# 무엇을 재나

- **정적 목록**: `features.FEATURE_PACKAGES` 가 실리는 것의 전부이고, `pytmuxlib` 아래에서 모듈
  최상위에 `NAME = "<기능 이름>"` 을 두는 패키지와 정확히 같다(새 기능 패키지를 만들고 목록에 안
  적으면 운다 — 조용히 안 실리는 길을 막는다). 값은 모듈 경로다(pytmux-805 S06).
- **싱글턴 없음**(pytmux-812 S13a): 기능 모듈은 `PLUGIN` 객체도 `…Plugin` 클래스도 두지 않는다 —
  훅은 모듈 함수이고 코어는 `featurecalls_*` 로 직접 부른다. AST 로 잰다(import 없이).
- **시끄러운 실패**: 목록에 적힌 기능의 import 가 깨지면(문법 오류·없는 이름) `features.import_all()`
  이 예외를 올린다. 종전 `_discover()` 는 그것을 삼켜 그 기능만 조용히 빠졌다.
- **정적 상속**: `Server` 의 베이스에 Claude 믹스인이 이름으로 서 있다(REC 믹스인은 pytmux-930 에서
  출력 캡처와 함께 은퇴했다). 기능 모듈에는
  `server_mixin` 훅이 없다.
- **R16**: 서버 프로세스는 `textual` 을 import 하지 않는다 — 별 프로세스에서 서버 모듈을 싣고
  `Server` 를 하나 지은 뒤 `sys.modules` 를 본다.
"""
import os
import subprocess
import sys
import tempfile

import harness
from pytmuxlib import features

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(ROOT, "pytmuxlib")

#: S04 가 굳힌 훅 순회 차례(옛 `plugins/` 디렉터리 이름 정렬). 이사(S06·S07)는 이 차례를 못 바꾼다.
_HOOK_ORDER = [
    "blocks", "calendar", "claude-code", "claude-exit-bang",
    "claude-prompt-history", "claude-resume", "clock",
    "ime-indicator", "ncd", "p4-show-submitted-changelists",
]   # (`rec` 은 pytmux-930 에서, `mdir` 은 pytmux-1057 에서, `claude-name-sync` 는 pytmux-1056 에서 은퇴)


def _module_level_names(path):
    """`__init__.py` 의 모듈 최상위에서 묶이는 이름 → 그 AST 노드(대입·클래스·함수)."""
    import ast
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    out[t.id] = node
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = node
    return out


def _feature_packages_on_disk():
    """`pytmuxlib` 아래에서 모듈 최상위에 `NAME = "<문자열>"` 을 둔 패키지의 모듈 경로."""
    import ast
    found = []
    for dirpath, dirnames, filenames in os.walk(PKG_DIR):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        if "__init__.py" not in filenames or os.path.samefile(dirpath, PKG_DIR):
            continue
        node = _module_level_names(os.path.join(dirpath, "__init__.py")).get("NAME")
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            continue
        rel = os.path.relpath(dirpath, ROOT)
        found.append(rel.replace(os.sep, "."))
    return sorted(found)


async def test_the_static_list_is_exactly_the_feature_packages():
    on_disk = _feature_packages_on_disk()
    assert sorted(features.FEATURE_PACKAGES) == on_disk, (
        "정적 목록과 기능 패키지가 갈렸다 — 새 기능이면 FEATURE_PACKAGES 에 적을 것",
        features.FEATURE_PACKAGES, on_disk)
    # 차례는 종전 훑기(옛 디렉터리 이름 정렬)와 같다 — 생성기·픽스처 차례가 그 위에 서 있다.
    names = [m.NAME for m in features.import_all()]
    assert names == _HOOK_ORDER, names
    # (옛 레지스트리 목록 `PLUGIN_MODULES` 와의 대조는 S13b · pytmux-812 에서 레지스트리와 함께
    #  걷었다 — 목록은 이제 이것 하나다. 부활은 `test_plugins_retired.py` 가 막는다.)


async def test_no_feature_module_exposes_a_plugin_singleton():
    """pytmux-812 S13a — 기능 모듈은 `PLUGIN` 싱글턴도, 그것을 찍어 낼 `…Plugin` 클래스도
    안 둔다. 훅은 모듈 함수이고 코어는 `featurecalls_*` 로 직접 부른다(이름 바꾸기가 아니다 —
    `FEATURE = _X()` 같은 다른 이름의 싱글턴도 클래스 쪽에서 잡힌다)."""
    bad = []
    for mod in features.FEATURE_PACKAGES:
        path = os.path.join(ROOT, *mod.split("."), "__init__.py")
        names = _module_level_names(path)
        if "PLUGIN" in names:
            bad.append((mod, "PLUGIN"))
        bad += [(mod, n) for n in names if n.endswith("Plugin")]
    assert not bad, f"기능 모듈에 플러그인 싱글턴이 돌아왔다: {bad}"
    # 뮤테이션 대조군: 같은 판정이 실제로 무는지 — 임시 파일에 옛 모양을 심어 본다.
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "__init__.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write("class _ClockPlugin:\n    pass\n\nPLUGIN = _ClockPlugin()\n")
        names = _module_level_names(p)
        assert "PLUGIN" in names and "_ClockPlugin" in names


async def test_the_loader_does_not_scan_the_directory():
    import inspect
    src = inspect.getsource(features)
    assert "iter_modules" not in src.replace("`pkgutil.iter_modules`", ""),         "디렉터리 훑기가 돌아왔다"
    assert "import pkgutil" not in src


def _with_extra_package(body):
    """`sys.path` 에 임시 디렉터리를 얹어 `body(tmp)` 를 부르고 되돌린다."""
    with tempfile.TemporaryDirectory() as tmp:
        sys.path.insert(0, tmp)
        try:
            body(tmp)
        finally:
            sys.path.remove(tmp)
            for m in [m for m in sys.modules if m.startswith("zz_s13_broken")]:
                sys.modules.pop(m, None)


async def test_a_broken_feature_fails_loudly():
    """뮤테이션: 목록에 적힌 기능 하나에 문법 오류를 심으면 `features.import_all()` 이 넘어진다
    (종전 `_discover()` 처럼 삼키면 그 기능만 조용히 빠진다)."""
    def body(tmp):
        pkg = os.path.join(tmp, "zz_s13_broken")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w", encoding="utf-8") as f:
            f.write("def oops(:\n    pass\n")
        with harness.patched(features, FEATURE_PACKAGES=features.FEATURE_PACKAGES
                             + ("zz_s13_broken",)):
            try:
                features.import_all()
            except SyntaxError:
                pass
            else:
                raise AssertionError("깨진 기능이 조용히 건너뛰어졌다")
    _with_extra_package(body)


async def test_a_feature_raising_at_import_fails_loudly():
    """import 중 예외(문법 오류가 아닌 실행 실패)도 그대로 올라온다 — 차례 뒤쪽 기능이
    안 실린 채 서버가 기동하는 길을 막는다."""
    def body(tmp):
        pkg = os.path.join(tmp, "zz_s13_broken")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w", encoding="utf-8") as f:
            f.write("raise RuntimeError('zz-s13 boom')\n")
        with harness.patched(features, FEATURE_PACKAGES=("zz_s13_broken",)
                             + features.FEATURE_PACKAGES):
            try:
                features.import_all()
            except RuntimeError as e:
                assert "zz-s13 boom" in str(e), e
            else:
                raise AssertionError("import 예외가 삼켜졌다")
    _with_extra_package(body)


async def test_a_listed_name_without_a_package_fails_loudly():
    with harness.patched(features, FEATURE_PACKAGES=features.FEATURE_PACKAGES
                         + ("pytmuxlib.no_such_feature",)):
        try:
            features.import_all()
        except ImportError:
            pass
        else:
            raise AssertionError("목록의 없는 이름이 조용히 건너뛰어졌다")


async def test_server_boot_reads_every_feature_and_fails_loudly():
    """호출부 오라클 — `Server.__init__` 이 `features.import_all()` 을 부른다(SC9). 호출 자리는
    기능을 지연 import 하므로, 이 한 줄이 빠지면 깨진 기능이 **첫 호출까지** 숨는다(뮤테이션
    「호출 제거」가 다른 시험을 전부 통과했다 — 그래서 이 시험이 있다)."""
    from pytmuxlib import server
    with harness.patched(features, FEATURE_PACKAGES=features.FEATURE_PACKAGES
                         + ("pytmuxlib.no_such_feature",)):
        try:
            server.Server("s13-boot-probe")
        except ImportError:
            pass
        else:
            raise AssertionError("서버 기동이 기능 목록을 안 읽었다(깨진 기능이 숨었다)")


async def test_client_boot_reads_every_feature_and_fails_loudly():
    """같은 호출부 오라클의 정본 클라 쪽 — 앱 생성자가 `features.import_all()` 을 부른다."""
    with harness.patched(features, FEATURE_PACKAGES=features.FEATURE_PACKAGES
                         + ("pytmuxlib.no_such_feature",)):
        try:
            harness.make_app("s13-boot-probe")
        except ImportError:
            pass
        else:
            raise AssertionError("클라 기동이 기능 목록을 안 읽었다(깨진 기능이 숨었다)")


async def test_import_all_registers_the_feature_catalogs():
    """S14 ② — 종전 `plugins.load()` 의 import 부수효과(기능 i18n 카탈로그 등록)를
    `features.import_all()` 이 그대로 낸다. 별 프로세스에서 재서 앞 모듈의 import 에 안 기댄다."""
    code = (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "from pytmuxlib import i18n\n"
        "before = set(i18n._CATALOG.get('en', {}))\n"
        "from pytmuxlib import features\n"
        "features.import_all()\n"
        "after = set(i18n._CATALOG.get('en', {}))\n"
        "new = after - before\n"
        "print('NEW', len(new), sorted(k for k in new if k.startswith('claude.'))[:1])\n"
    ) % ROOT
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    line = next(ln for ln in r.stdout.splitlines() if ln.startswith("NEW"))
    n = int(line.split()[1])
    assert n > 0 and "claude." in line, line


async def test_server_mixins_are_static_bases():
    from pytmuxlib import server
    names = [c.__name__ for c in server.Server.__mro__]
    assert names[1] == "ServerClaudeMixin", names[:6]
    assert "ServerRecMixin" not in names, "은퇴한 REC 믹스인(pytmux-930)이 돌아왔다"
    assert not hasattr(server, "_PLUGIN_SERVER_MIXINS")
    for m in features.import_all():
        assert not hasattr(m, "server_mixin"), m.NAME


async def test_server_process_does_not_import_textual():
    """R16 — 서버 모듈을 싣고 Server 를 지어도 textual 이 sys.modules 에 없다(별 프로세스)."""
    with tempfile.TemporaryDirectory(prefix="p803-") as home:
        env = dict(os.environ)
        env["PYTMUX_HOME"] = home
        env["PYTMUX_CONFIG"] = os.path.join(home, "config")
        open(env["PYTMUX_CONFIG"], "w").close()
        env.pop("NO_COLOR", None)
        code = (
            "import os, sys\n"
            "sys.path.insert(0, %r)\n"
            "from pytmuxlib import ipc\n"
            "state = ipc.default_state_dir()\n"
            "assert state.startswith(os.environ['PYTMUX_HOME']), state\n"
            "import pytmuxlib.server as s\n"
            "srv = s.Server(os.path.join(os.environ['PYTMUX_HOME'], 't.sock'))\n"
            "leaked = sorted(m for m in sys.modules if m == 'textual' or m.startswith('textual.'))\n"
            "print('LEAKED', leaked[:5])\n"
        ) % ROOT
        out = subprocess.run([sys.executable, "-c", code], env=env, cwd=home,
                             capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr[-2000:]
        assert "LEAKED []" in out.stdout, out.stdout[-500:]

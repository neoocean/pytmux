"""기능 목록은 정적이고 Server 의 베이스도 정적이다 (pytmux-803 · 플러그인 제거 S04).

# 무엇을 재나

- **정적 목록**: `plugins.PLUGIN_MODULES` 가 실리는 것의 전부이고, `pytmuxlib` 아래에서 `PLUGIN` 을
  정의하는 패키지와 정확히 같다(새 기능 패키지를 만들고 목록에 안 적으면 운다 — 조용히 안 실리는
  길을 막는다). 기능이 `pytmuxlib/<이름>/` 으로 이사한 뒤(pytmux-805 S06)로 값은 모듈 경로다.
- **시끄러운 실패**: 목록에 적힌 기능의 import 가 깨지면(문법 오류) `load()` 가 예외를 올린다.
  종전 `_discover()` 는 그것을 삼켜 그 기능만 조용히 빠졌다.
- **정적 상속**: `Server` 의 베이스에 Claude·REC 믹스인이 이름으로 서 있고, 레지스트리를 갈아끼워도
  빠지지 않는다. 레지스트리에는 `server_mixins` 훅이 없다.
- **R16**: 서버 프로세스는 `textual` 을 import 하지 않는다 — 별 프로세스에서 서버 모듈을 싣고
  `Server` 를 하나 지은 뒤 `sys.modules` 를 본다.
"""
import os
import subprocess
import sys
import tempfile

import harness
from pytmuxlib import plugins

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(ROOT, "pytmuxlib")

#: S04 가 굳힌 훅 순회 차례(옛 `plugins/` 디렉터리 이름 정렬). 이사(S06·S07)는 이 차례를 못 바꾼다.
_HOOK_ORDER = [
    "blocks", "calendar", "claude-code", "claude-exit-bang", "claude-name-sync",
    "claude-prompt-history", "claude-resume", "claude-token-usage-view", "clock",
    "ime-indicator", "mdir", "ncd", "p4-show-submitted-changelists", "rec",
]


def _feature_packages_on_disk():
    """`pytmuxlib` 아래에서 모듈 최상위에 `PLUGIN =` 을 둔 패키지의 모듈 경로."""
    found = []
    for dirpath, dirnames, filenames in os.walk(PKG_DIR):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        if "__init__.py" not in filenames:
            continue
        with open(os.path.join(dirpath, "__init__.py"), encoding="utf-8") as f:
            if not any(line.startswith(("PLUGIN =", "PLUGIN=")) for line in f):
                continue
        rel = os.path.relpath(dirpath, ROOT)
        found.append(rel.replace(os.sep, "."))
    return sorted(found)


async def test_the_static_list_is_exactly_the_feature_packages():
    on_disk = _feature_packages_on_disk()
    assert sorted(plugins.PLUGIN_MODULES) == on_disk, (
        "정적 목록과 기능 패키지가 갈렸다 — 새 기능이면 PLUGIN_MODULES 에 적을 것",
        plugins.PLUGIN_MODULES, on_disk)
    # 차례는 종전 훑기(옛 디렉터리 이름 정렬)와 같다 — 훅 순회 차례가 그 위에 서 있다.
    names = [getattr(p, "name", "") for p in plugins.load().plugins]
    assert names == _HOOK_ORDER, names


async def test_the_loader_no_longer_scans_the_directory():
    import inspect
    src = inspect.getsource(plugins)
    assert "iter_modules" not in src.replace("`pkgutil.iter_modules`", ""), \
        "디렉터리 훑기가 돌아왔다"
    assert "import pkgutil" not in src


async def test_a_broken_feature_fails_loudly():
    """뮤테이션: 목록에 적힌 기능 하나에 문법 오류를 심으면 `load()` 가 넘어진다."""
    with tempfile.TemporaryDirectory() as tmp:
        pkg = os.path.join(tmp, "zz-broken")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w", encoding="utf-8") as f:
            f.write("def oops(:\n    pass\n")
        path = list(plugins.__path__)
        try:
            plugins.__path__.append(tmp)
            with harness.patched(plugins,
                                 PLUGIN_MODULES=plugins.PLUGIN_MODULES
                                 + ("pytmuxlib.plugins.zz-broken",)):
                try:
                    plugins.load()
                except SyntaxError:
                    pass
                else:
                    raise AssertionError("깨진 기능이 조용히 건너뛰어졌다")
        finally:
            plugins.__path__[:] = path
            sys.modules.pop("pytmuxlib.plugins.zz-broken", None)


async def test_a_listed_name_without_a_package_fails_loudly():
    with harness.patched(plugins, PLUGIN_MODULES=plugins.PLUGIN_MODULES
                         + ("pytmuxlib.no_such_feature",)):
        try:
            plugins.load()
        except ImportError:
            pass
        else:
            raise AssertionError("목록의 없는 이름이 조용히 건너뛰어졌다")


async def test_server_mixins_are_static_bases():
    from pytmuxlib import server
    names = [c.__name__ for c in server.Server.__mro__]
    assert names[1:3] == ["ServerClaudeMixin", "ServerRecMixin"], names[:6]
    assert not hasattr(plugins.Registry, "server_mixins")
    assert not hasattr(server, "_PLUGIN_SERVER_MIXINS")
    for p in plugins.load().plugins:
        assert not hasattr(p, "server_mixin"), getattr(p, "name", p)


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

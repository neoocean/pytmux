"""기능 목록은 정적이고 Server 의 베이스도 정적이다 (pytmux-803 · 플러그인 제거 S04).

# 무엇을 재나

- **정적 목록**: `plugins.PLUGIN_NAMES` 가 실리는 것의 전부이고, 디렉터리에 있는 기능 패키지와
  정확히 같다(새 디렉터리를 만들고 목록에 안 적으면 운다 — 조용히 안 실리는 길을 막는다).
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
PLUGIN_DIR = os.path.join(ROOT, "pytmuxlib", "plugins")


async def test_the_static_list_is_exactly_the_feature_packages():
    on_disk = sorted(
        name for name in os.listdir(PLUGIN_DIR)
        if os.path.isfile(os.path.join(PLUGIN_DIR, name, "__init__.py")))
    assert list(plugins.PLUGIN_NAMES) == on_disk, (
        "정적 목록과 디렉터리가 갈렸다 — 새 기능이면 PLUGIN_NAMES 에 적을 것",
        plugins.PLUGIN_NAMES, on_disk)
    # 차례는 종전 훑기(이름 정렬)와 같다 — 훅 순회 차례가 그 위에 서 있다.
    assert list(plugins.PLUGIN_NAMES) == sorted(plugins.PLUGIN_NAMES)
    names = [getattr(p, "name", "") for p in plugins.load().plugins]
    assert names == list(plugins.PLUGIN_NAMES), names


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
                                 PLUGIN_NAMES=plugins.PLUGIN_NAMES + ("zz-broken",)):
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
    with harness.patched(plugins, PLUGIN_NAMES=plugins.PLUGIN_NAMES + ("no-such-feature",)):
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

"""플러그인 관리 표면은 **없어졌다** — RETIRED 오라클(pytmux-802 · 플러그인 제거 S03).

# 무엇을 재나

종전 이 파일은 관리 팝업(`PluginManagerScreen`)·`set_plugin_enabled`·`disabled_plugins` 가
**도는가** 를 쟀다. 시나리오 `pytmux/plugin_removal_scenario_2026-12-06` R3 이 그 표면을
걷었다 — 상시 동작의 끄기는 S02(pytmux-801)가 개별 옵션으로 옮겼다. 이제 이 파일은 반대
방향을 잰다: 그 표면이 **되살아나면** 운다(S13 RETIRED 오라클의 일부).

R4·R8(옛 상태와 혼합 판)도 여기서 잰다:

- 옛 `opts.json` 의 `disabled_plugins` 로 기동이 되고, 플러그인은 전부 켜진 채 뜨며,
  저장은 그 키를 떨군다(이관 기록 키는 남긴다 — 안 남기면 재기동마다 다시 이관한다).
- `status` 는 구판 클라를 위해 `disabled_plugins`·`plugins` 칸을 **빈 목록으로** 싣는다(S19 까지).
- 구판 서버가 비어 있지 않은 `disabled_plugins` 를 보내도 신판 정본 클라는 무시한다.
"""
import json
import os

from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import clientscreens, clientutil, features
from pytmuxlib.servercmd import _CMD_TABLE

#: 걷은 이름. 하나라도 명령·설정·화면으로 돌아오면 운다.
RETIRED_COMMANDS = ("plugins", "plugin-manager")
RETIRED_REGISTRY_MEMBERS = ("set_disabled", "default_disabled", "plugin_overview",
                            "disabled", "_all")


async def _with_app(coro, size=(100, 30)):
    srv, task, sock = await server_only()
    app = make_app(sock, None, None)
    try:
        async with app.run_test(size=size) as pilot:
            await wait_until(pilot, lambda: app.status is not None)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


# ── 표면: 명령 · 설정 · 화면 · 서버 액션 ─────────────────────────────────────
async def test_management_commands_are_gone_from_every_table():
    names = {n for (n, *_r) in clientutil.ALL_COMMANDS}      # 코어 + 도구 표(pytmux-807 S08)
    for name in RETIRED_COMMANDS:
        assert name not in names, f"걷은 명령 `{name}` 이 명령 표로 돌아왔다"
        assert name not in clientutil.ALL_COMPLETIONS, name
        assert name not in clientutil.ALL_COMMAND_NOARG, name
    # 번역 카탈로그에서도 빠졌다(남으면 표 밖 유령 줄이다).
    from pytmuxlib import i18n
    for loc, cat in i18n._CATALOG.items():
        for key in ("cmd.plugins", "setting.plugins", "plugins.title", "plugins.hint"):
            assert key not in cat, (loc, key)


async def test_settings_screen_has_no_plugins_link():
    keys = {row.get("key") for row in clientutil.SETTINGS}
    assert "plugins" not in keys, "설정 화면의 `plugins` 링크 줄이 돌아왔다"
    links = {row.get("link") for row in clientutil.SETTINGS if row.get("type") == "link"}
    assert "plugins" not in links, links


async def test_manager_screen_class_is_gone():
    assert not hasattr(clientscreens, "PluginManagerScreen"), \
        "관리 화면 클래스가 돌아왔다 — R3"


async def test_registry_has_no_disable_machinery():
    """S13b(pytmux-812) 에서 승격 — 레지스트리 자체가 없어졌다. 끌 장치는 그 후신(`features`)
    에도 없고, 실리는 기능은 전부 켜져 있다(끌 길이 없다). 레지스트리 파일의 부재·import
    부재는 `test_plugins_retired.py` 가 따로 잰다."""
    assert not os.path.exists(os.path.join(os.path.dirname(features.__file__),
                                           "plugins", "__init__.py")), \
        "레지스트리 모듈(`pytmuxlib/plugins/__init__.py`)이 돌아왔다"
    for member in RETIRED_REGISTRY_MEMBERS:
        assert not hasattr(features, member), f"features.{member} 가 돌아왔다"
    # 목록의 전부가 실린다 — 끌 길이 없다.
    found = {getattr(m, "NAME", "") for m in features.import_all()}
    assert {"clock", "claude-code"} <= found, found
    assert "rec" not in found, "은퇴한 rec(pytmux-930)가 기능 목록에 돌아왔다"


async def test_server_no_longer_takes_the_toggle_action():
    assert "set_plugin_enabled" not in _CMD_TABLE


async def test_typing_plugins_is_an_unknown_command():
    """`:plugins` 는 이제 모르는 명령이다 — 정본은 모르는 명령을 조용히 무시한다(화면을
    안 올리고 예외도 없다). 서버 예외는 teardown 가드가 센다."""
    async def body(app, pilot, srv):
        before = list(app.screen_stack)
        for name in RETIRED_COMMANDS:
            app._run_command(name)
            await pilot.pause(0)
            assert app.screen_stack == before, (name, app.screen_stack)
    await _with_app(body)


# ── 와이어(R8): status 칸은 빈 목록으로 남는다 ───────────────────────────────
async def test_status_carries_empty_legacy_fields_for_old_clients():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        assert srv._status_msg(sess).get("disabled_plugins") == []
        full = srv._status_msg(sess, full=True)
        assert full.get("disabled_plugins") == [] and full.get("plugins") == [], \
            (full.get("disabled_plugins"), full.get("plugins"))
        # 델타에는 개요 칸을 안 싣는다(종전과 같다).
        assert "plugins" not in srv._status_msg(sess, full=False)
    finally:
        _unlink(srv.opts_path)
        await teardown(srv, task, sock)


async def test_client_ignores_disabled_plugins_from_an_old_server():
    """구판 서버는 `disabled_plugins: ["clock"]` 를 보낼 수 있다. 신판 정본 클라에는 그것을
    받아 줄 레지스트리 장치가 없고, 받아서도 안 된다 — 명령이 그대로 남아야 한다."""
    async def body(app, pilot, srv):
        sess = srv.ensure_default_session(80, 24)
        msg = srv._status_msg(sess, full=True)
        msg["disabled_plugins"] = ["clock", "rec"]   # 구판 서버의 모양
        app._dispatch(msg)   # 동기 처리 — 종전 `set_disabled` 도 이 안에서 바로 돌았다
        from pytmuxlib import clientutil as cu   # 명령 줄은 도구 표다(pytmux-807 S08)
        # 기능은 늘 실린다(S12 · pytmux-811 — 정본 클라는 레지스트리를 안 든다): 진입점이 그대로다.
        assert callable(app.toggle_clock)
        names = {n for (n, *_r) in cu.ALL_COMMANDS}
        assert "clock-mode" in names and "ncd" in names, sorted(names)[:20]
    await _with_app(body)


# ── 옛 상태(R4): disabled_plugins 가 든 opts.json 으로 기동 ───────────────────
async def test_boot_with_legacy_disabled_plugins_keeps_everything_on():
    srv, task, sock = await server_only()
    opts_path = srv.opts_path
    try:
        with open(opts_path, "w", encoding="utf-8") as f:
            json.dump({"disabled_plugins": ["clock", "ncd", "rec"]}, f)
        import pytmux
        srv2 = pytmux.Server(sock)
        # 서버 표면(GUI 의 정본)이 그 명령들을 그대로 싣는다(pytmux-807 S08 — 자료는 정적 표).
        cmds = {c["name"] for c in srv2._plugin_surface()["commands"]}
        assert {"clock-mode", "ncd"} <= cmds
        assert "capture-output" not in cmds, "은퇴한 REC 명령(pytmux-930)이 표면에 실렸다"
        srv2._save_opts()
        saved = json.load(open(opts_path, encoding="utf-8"))
        assert "disabled_plugins" not in saved, "저장이 옛 키를 다시 썼다"
        # 이관 기록은 이관 표에 있는 이름만 남는다 — clock·ncd 는 표에 없고, 종전 예였던 rec 는
        # pytmux-930 에서 은퇴해 표에서 빠졌다(이관할 캡처 옵션이 없다).
        from pytmuxlib.serverpersist import MIGRATED_KEY
        assert "rec" not in saved.get(MIGRATED_KEY, []), saved
        assert "capture" not in saved.get("plugin_opts", {}), saved
    finally:
        _unlink(opts_path)
        await teardown(srv, task, sock)


async def test_a_user_config_that_still_names_plugins_boots_and_the_key_is_inert():
    """사용자 설정 파일에 옛 `bind p plugins` · `bind m plugin-manager` 가 남아 있어도
    읽기가 실패하지 않고, 앱이 뜨고, 그 키를 눌러도 판이 안 선다(정본은 모르는 명령을
    조용히 무시한다 — GUI 의 `cmdline::run_line` 도 `None` 으로 같다)."""
    import tempfile
    from pytmuxlib import keymap
    fd, path = tempfile.mkstemp(suffix=".conf")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("bind p plugins\nbind m plugin-manager\n")
        cfg = keymap.load_config(path)
        assert set(cfg["bindings"].values()) >= {"plugins", "plugin-manager"}, cfg["bindings"]
    finally:
        _unlink(path)

    srv, task, sock = await server_only()
    app = make_app(sock, cfg, None)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            await wait_until(pilot, lambda: app.status is not None)
            before = list(app.screen_stack)
            for line in cfg["bindings"].values():
                app._run_command(line)
                await pilot.pause(0)
            assert app.screen_stack == before, app.screen_stack
    finally:
        await teardown(srv, task, sock)

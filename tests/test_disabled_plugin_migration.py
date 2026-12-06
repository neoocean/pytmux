"""플러그인 끄기 → 개별 옵션 이관 + `exit-bang` 옵션 (pytmux-801 · 플러그인 제거 S02).

관문(이슈 본문): `disabled_plugins` 에 상시 동작 기능을 넣은 `opts.json` 으로 기동하면 그
동작이 꺼진 채이고, 사용자가 개별 옵션으로 다시 켠 뒤 재기동해도 켜진 채다.
"""

import json
import os

import harness  # noqa: F401  (경로 설정)
from harness import server_only, teardown

from pytmuxlib import serverpersist as sp


def test_migration_table_points_at_real_options():
    """표의 값이 «지금 있는 옵션» 을 가리킨다 — 철자가 틀리면 이관은 조용히 허공에 쓴다."""
    from pytmuxlib import clientutil as cu
    import surface_golden as sg
    golden = set(sg.load_golden()["lines"])
    for name, spec in sp.DISABLED_PLUGIN_MIGRATION.items():
        for k, v in spec.items():
            if k == "plugin_opts":
                for pk in v:
                    assert f"plugin-opts:{pk}" in golden, (name, pk)
            else:
                assert k in sp.ServerPersistMixin._PERSISTED_OPT_KEYS, (name, k)
    # 새 옵션은 설정 화면에 선다.
    assert any(d["key"] == "exit-bang" and d["backend"] == "server" for d in cu.SETTINGS)


def test_migration_is_per_name_and_idempotent():
    opts = {"disabled_plugins": ["ime-indicator", "claude-exit-bang", "mdir",
                                 "claude-prompt-history"],
            "plugin_opts": {"ime_show": True}}
    assert sp.migrate_disabled_plugins(opts) is True
    assert opts["exit_bang"] is False
    assert opts["plugin_opts"]["ime_show"] is False
    # 불러야 뜨는 기능(mdir)·아직 옵션이 없는 기능(prompt-history)은 «이관함» 에 안 오른다
    # — 다음 슬라이스가 표에 한 줄을 더하면 그때 이관된다.
    assert opts[sp.MIGRATED_KEY] == ["claude-exit-bang", "ime-indicator"]
    # 사용자가 다시 켰다 → 두 번째 이관은 덮지 않는다.
    opts["exit_bang"] = True
    opts["plugin_opts"]["ime_show"] = True
    assert sp.migrate_disabled_plugins(opts) is False
    assert opts["exit_bang"] is True and opts["plugin_opts"]["ime_show"] is True
    # 나중에 꺼진 이름만 새로 이관된다.
    opts["disabled_plugins"].append("rec")
    assert sp.migrate_disabled_plugins(opts) is True
    assert opts["plugin_opts"]["capture"] is False
    assert opts["exit_bang"] is True
    # 키가 없거나 망가졌으면 아무것도 안 한다.
    for bad in ({}, {"disabled_plugins": "rec"}, {"disabled_plugins": None}):
        assert sp.migrate_disabled_plugins(dict(bad)) is False


def test_claude_code_migration_turns_off_interventions_not_scanning():
    """D2: Claude 통째 끄기는 없다 — 패널에 써 넣는 개입 넷만 끈다."""
    opts = {"disabled_plugins": ["claude-code"]}
    sp.migrate_disabled_plugins(opts)
    assert opts["plugin_opts"] == {"claude_auto_retry": False, "auto_token_on_exit": False,
                                   "claude_auto_yes": False, "claude_auto_redraw": "off"}


async def test_boot_with_disabled_plugins_then_user_reenables():
    import pytmux
    srv, task, sock = await server_only()
    try:
        assert srv.exit_bang is True, "새 설치 기본은 종전 동작(on)"
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"disabled_plugins": ["claude-exit-bang", "ime-indicator",
                                            "blocks"]}, f)
        s2 = pytmux.Server(sock)                       # 재기동 흉내
        assert s2.exit_bang is False
        # 플러그인 소유 값은 그 플러그인이 아직 꺼져 있어(S03 전) 속성으로는 안 선다 —
        # 저장본에 남아 있어야 S03 이 다시 켤 때 꺼진 채로 선다.
        saved = json.load(open(srv.opts_path, encoding="utf-8"))
        assert saved["plugin_opts"]["ime_show"] is False
        assert saved["plugin_opts"]["shell_integration"] is False
        assert saved[sp.MIGRATED_KEY] == ["blocks", "claude-exit-bang", "ime-indicator"]
        assert saved["exit_bang"] is False, "이관 결과가 기동 즉시 저장된다"
        # 사용자가 개별 옵션으로 다시 켠다 → 재기동해도 켜진 채.
        assert s2.set_exit_bang(True) is True
        s3 = pytmux.Server(sock)
        assert s3.exit_bang is True
        s3._save_opts()
        po = json.load(open(srv.opts_path, encoding="utf-8"))["plugin_opts"]
        assert po["ime_show"] is False, "다시 켜지 않은 것은 저장을 거듭해도 꺼진 채"
        # 플러그인을 다시 켜면(S03 이 할 일) 이관한 값으로 선다.
        s3.plugins.set_disabled(set())
        s3.plugins.server_opts_init(s3, json.load(open(srv.opts_path, encoding="utf-8")))
        assert s3.ime_show is False and s3.shell_integration is False
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_exit_bang_option_wire_and_status():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        assert srv._status_msg(sess)["exit_bang"] is True
        from pytmuxlib.servercmd import _CMD_TABLE
        assert "set_exit_bang" in _CMD_TABLE
        assert srv.handle_control("exit-bang off") == "off"
        assert srv._status_msg(sess)["exit_bang"] is False
        assert json.load(open(srv.opts_path, encoding="utf-8"))["exit_bang"] is False
        assert srv.handle_control("exit-bang on") == "on"
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


def test_exit_bang_filter_respects_the_option():
    """호출부 단언: 옵션이 꺼지면 `exit!`+Enter 가 그대로 지나간다(삼키지 않는다)."""
    import importlib
    xb = importlib.import_module("pytmuxlib.plugins.claude-exit-bang")

    class _Srv:
        exit_bang = False
        loop = object()

        def _claude_really_exited(self, p):
            return False

    class _Pane:
        _claude = {"state": "idle"}
        _inbuf = ""
        _xb_dirty = False

    data = b"exit!\r"
    assert xb.filter_input(_Srv(), _Pane(), data) is data

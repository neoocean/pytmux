"""Issue pane references through the real PTY and IPC entry points."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys

import harness
from harness import pane_text, patched, running_server, wait_for
from pytmuxlib import claude as claude_feature, ipc, issue_pane_context as context, protocol
from pytmuxlib.model import Pane, Session
from test_ptyhost_integration import _connect, _kill_host, _spawn_real_host


def _query(endpoint, pane):
    return context.query_pane_context(endpoint, pane.pane_key)


async def _request(endpoint, **fields):
    reader, writer = await ipc.open_connection(endpoint)
    try:
        await protocol.write_msg(writer, {"t": context.REQUEST_TYPE, **fields})
        return await asyncio.wait_for(protocol.read_msg(reader), 5)
    finally:
        writer.close()
        await writer.wait_closed()


def _env_probe():
    if ipc.IS_WINDOWS:
        return "echo ref=%PYTMUX_PANE_REF% device=%PYTMUX_DEVICE_ID%"
    return 'echo "ref=$PYTMUX_PANE_REF device=$PYTMUX_DEVICE_ID"'


def _has_env(pane, device):
    screen = pane_text(pane).replace("\n", "")
    return f"ref={pane.pane_key} device={device}" in screen


async def _check_launch_paths(server):
    sess = server.ensure_default_session(120, 30)
    shell = sess.active_window.active_pane
    assert await wait_for(lambda: shell.pty is not None)
    shell.pty.write((_env_probe() + ("\r\n" if ipc.IS_WINDOWS else "\n")).encode())
    assert await wait_for(lambda: _has_env(shell, server.issue_device_id), timeout=8), (
        pane_text(shell)
    )
    server.new_window(sess, cmd=_env_probe())
    command = sess.active_window.active_pane
    assert await wait_for(lambda: _has_env(command, server.issue_device_id), timeout=8), (
        pane_text(command)
    )
    assert shell.pane_key != command.pane_key
    for pane in (shell, command):
        assert (pane.host_pane_id is not None) == (server._pty_host is not None)
        result = await _query(server.resolved_endpoint, pane)
        assert result["pane_ref"] == pane.pane_key
        assert result["device_id"] == server.issue_device_id


async def test_in_process_shell_and_gui_command_inherit_same_contract():
    shell = os.environ.get("COMSPEC", "cmd.exe") if ipc.IS_WINDOWS else "/bin/sh"
    with patched(os, environ={**os.environ, "PYTMUX_SHELL": shell, "SHELL": shell}):
        async with running_server() as (server, _, _):
            assert server.claude_statusline_bridge is False
            await _check_launch_paths(server)


async def test_host_shell_and_gui_command_inherit_same_contract(tmp_path):
    shell = os.environ.get("COMSPEC", "cmd.exe") if ipc.IS_WINDOWS else "/bin/sh"
    with patched(os, environ={**os.environ, "PYTMUX_SHELL": shell, "SHELL": shell}):
        # Start the private host before the server, then use its real spawn
        # transport for this test's panes without touching the default host.
        pid, endpoint = await _spawn_real_host(str(tmp_path))
        host = None
        try:
            host = await _connect(asyncio.get_running_loop(), endpoint)
            async with running_server() as (server, _, _):
                with patched(server, _pty_host=host):
                    await _check_launch_paths(server)
        finally:
            if host is None:
                await _kill_host(pid)
            else:
                await _kill_host(pid, host)


async def test_bridge_switch_and_failed_hook_leave_core_reference():
    async with running_server(allow_errors=("pane_env",)) as (server, _, _):
        ref = "a" * 16

        called = []

        def broken_hook(_plugin, server, env, pane_key):
            called.append(pane_key)
            env[context.ENV_PANE_REF] = "foreign"
            raise RuntimeError("simulated statusline failure")

        for enabled in (False, True):
            server.claude_statusline_bridge = enabled
            env = server._panel_env(ref)
            assert env[context.ENV_PANE_REF] == ref
            assert env[context.ENV_DEVICE_ID] == server.issue_device_id
        # 코어는 기능을 직접 부른다(pytmux-808 S09) — 실패를 심는 자리는 claude 의 pane_env 다.
        with patched(type(claude_feature.PLUGIN), pane_env=broken_hook):
            env = server._panel_env(ref)
            assert called == [ref], "심은 pane_env 가 안 불렸다 — 시험이 공허하다"
            assert env[context.ENV_PANE_REF] == ref
            assert env[context.ENV_DEVICE_ID] == server.issue_device_id


async def test_lookup_follows_split_break_move_join_and_rename():
    async with running_server() as (server, _, endpoint):
        sess = server.ensure_default_session(80, 24)
        original = sess.active_tab
        server.split_pane(sess, "tb")
        pane = sess.active_window.active_pane
        assert (await _query(endpoint, pane))["wid"] == original.wid

        server.break_pane(sess)
        detached = sess.active_tab
        assert detached.wid != original.wid
        assert (await _query(endpoint, pane))["wid"] == detached.wid
        server.rename_window(sess, "issue work")
        server.rename_session(sess, "project")
        server.move_window(sess, 0)
        result = await _query(endpoint, pane)
        assert (result["session_ref"], result["wid"], result["tab_name"]) == (
            "project", detached.wid, "issue work"
        )

        server.select_window(sess, original.index)
        server.join_pane(sess, detached.index)
        assert (await _query(endpoint, pane))["wid"] == original.wid
        server.new_window(sess)
        target = sess.active_tab
        server.select_window(sess, original.index)
        assert server.move_pane_to_tab(sess, pane.id, target.index)
        assert (await _query(endpoint, pane))["wid"] == target.wid


async def test_only_local_authenticated_lookup_returns_context():
    async with running_server() as (server, _, endpoint):
        sess = server.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        ref, token = pane.pane_key, server.auth_token
        proof = context.local_proof(server._issue_context_key, token, ref)
        for fields in (
            {},
            {"token": "wrong", "local_proof": proof},
            {"token": "\u2603", "local_proof": proof},
            {"token": token},
            {"token": token, "local_proof": "\u2603"},
        ):
            assert (await _request(endpoint, pane_ref=ref, **fields)).get("context") is None
        # Federation can authenticate with the ordinary token but has no
        # install proof. Even a valid proof cannot cross a nonlocal transport.
        with patched(context, local_transport=lambda _: False):
            result = await _request(endpoint, token=token, pane_ref=ref, local_proof=proof)
            assert result["context"] is None
        assert await _query(endpoint, pane) is not None
        assert await context.query_pane_context(endpoint, "0" * 16) is None


async def test_module_entry_point_reads_inherited_environment():
    async with running_server() as (server, _, endpoint):
        sess = server.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pytmuxlib.issue_pane_context",
            env=server._panel_env(pane.pane_key), stdout=asyncio.subprocess.PIPE,
        )
        output, _ = await child.communicate()
        assert child.returncode == 0
        assert json.loads(output) == await _query(endpoint, pane)


async def test_restarted_server_resolves_restored_ref_with_new_lifetime():
    name = harness._next_endpoint_name()
    with patched(harness, _next_endpoint_name=lambda: name):
        async with running_server() as (server, _, old_endpoint):
            sess = server.ensure_default_session(80, 24)
            pane = sess.active_window.active_pane
            snapshot = pane.export_state()
            original = await _query(old_endpoint, pane)

        async with running_server() as (server, _, new_endpoint):
            restored = Pane(-1, -1, 80, 24)
            restored.import_state(snapshot)
            server.sessions["restored"] = Session("restored", restored)
            # TCP children retain the old port after a preserved restart.
            endpoint = old_endpoint if ipc.is_tcp(old_endpoint) else new_endpoint
            result = await _query(endpoint, restored)
            assert result["pane_ref"] == original["pane_ref"]
            assert result["device_id"] == original["device_id"]
            assert result["server_lifetime_id"] != original["server_lifetime_id"]
            assert result["session_ref"] == "restored"


async def test_concurrent_first_boots_publish_one_install_key(tmp_path):
    path = tmp_path / "issue-context.key"
    with patched(context, _key_path=lambda: path):
        with ThreadPoolExecutor(max_workers=4) as workers:
            keys = list(workers.map(lambda _: context.load_install_key(create=True), range(8)))
        assert len(set(keys)) == 1
        assert context.load_install_key() == keys[0]
        assert context.device_id(keys[0]) != keys[0].hex()
        assert list(tmp_path.iterdir()) == [path]

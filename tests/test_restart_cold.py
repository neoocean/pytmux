"""Cold restart tests with simulated lifetimes and a scratch integration server."""
import asyncio
import builtins
import errno
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir, mkdtemp
from types import SimpleNamespace
from unittest.mock import patch

import harness
from pytmuxlib import client, clientutil, i18n, ipc, launcher, proc, ptyhost, ptyhostmgr
from pytmuxlib import protocol, ptyhostproto as host_proto
from pytmuxlib.clientscreens import ConfirmScreen
from run import skip


ENDPOINT = "tcp:cold-test@127.0.0.1:0"


@contextmanager
def _scratch_home():
    # 맥의 기본 TMPDIR(`/var/folders/…/T`)는 길어서 그 아래 홈의 pty-host 소켓
    # (`<홈>/state/<이름>.ptyhost.sock`)이 AF_UNIX 상한 104 바이트를 넘었다(pytmux-1010~1012 ·
    # 실측 114). POSIX 에서는 짧은 `/tmp` 를 쓴다 — `test_redteam` 의 short_base 와 같은 규칙.
    short = os.name == "posix" and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK)
    root = Path("/tmp" if short else gettempdir()).resolve()
    home = Path(mkdtemp(prefix="pytmux-restart-cold-", dir=root)).resolve()
    assert home.parent == root
    try:
        with patch.dict(os.environ, {"PYTMUX_HOME": str(home)}):
            os.environ.pop("PYTMUX_COLD_RESTART_TOKEN", None)
            os.environ["PYTMUX_CODE_VERSION"] = "restart-cold-test"
            yield
    finally:
        # Windows can still hold the boot log briefly after the child has exited.
        harness._discard_temp(str(home), "pytmux-restart-cold-")


def _unexpected(*args, **kwargs):
    raise AssertionError((args, kwargs))


def _cli(args):
    try:
        launcher.main(["--socket", ENDPOINT, "restart-cold", *args])
    except SystemExit as exc:
        return exc.code
    raise AssertionError("restart-cold did not return an exit code")


def test_cli_requires_confirmation_and_defaults_to_cancel():
    with _scratch_home():
        with (harness.patched(launcher, restart_cold=_unexpected),
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()),
              harness.patched(launcher.sys, stdin=SimpleNamespace(isatty=lambda: False))):
            assert _cli([]) == 2
            assert out.getvalue() == ""
        with (harness.patched(launcher, restart_cold=_unexpected),
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()),
              harness.patched(launcher.sys, stdin=SimpleNamespace(isatty=lambda: True)),
              harness.patched(builtins, input=lambda prompt: "")):
            assert _cli([]) == 2
            assert out.getvalue() == ""


def test_cli_connected_mode_requires_the_token_without_rereading_publication():
    with (_scratch_home(), redirect_stderr(StringIO()) as error,
          harness.patched(ipc, read_token=_unexpected),
          harness.patched(launcher, restart_cold=_unexpected)):
        assert _cli(["--yes", "--require-token"]) == 2
        assert "requires the connected server identity" in error.getvalue()


def test_cli_yes_passes_pinned_endpoint_and_reports_status():
    with _scratch_home():
        for ok in (True, False):
            calls = []

            def restart(endpoint, *, expected_token):
                assert expected_token == "server-token"
                calls.append(endpoint)
                return ok, "result"

            with (harness.patched(launcher, restart_cold=restart,
                                  _confirm_kill_server=_unexpected),
                  harness.patched(ipc, read_token=lambda endpoint: "server-token"),
                  redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
                assert _cli(["--yes"]) == (0 if ok else 1)
                assert out.getvalue() == ("result\n" if ok else "")
                assert err.getvalue() == ("" if ok else "result\n")
            assert calls == [ENDPOINT]


def _fake_shutdown(*, server_exit, host_exit, cleanup, timeout, reply="ok",
                   start_rc=0, have_server=True):
    now = 0.0
    calls = []

    def delay(seconds):
        nonlocal now
        now += seconds

    def request(endpoint, frame, *, timeout):
        assert endpoint == ENDPOINT
        assert frame == {"t": "cold-restart-stop", "token": "server-token", "pid": 111}
        assert timeout > 0
        calls.append("kill")
        return {"t": reply} if reply is not None else None

    def reap(endpoint, *, orphan_token, expected_owner, query=False):
        if query:
            assert "kill" not in calls and "reap" not in calls
            return True
        assert expected_owner == (111 if have_server else None)
        assert endpoint == ENDPOINT and now >= server_exit
        assert orphan_token == "host-token"
        calls.append("reap")
        return True

    def start(endpoint, *, quiet, cold):
        assert endpoint == ENDPOINT and quiet and cold
        assert now >= max(server_exit, host_exit, cleanup)
        calls.append("start")
        return start_rc

    with ExitStack() as stack:
        stack.enter_context(harness.patched(
            launcher, time=SimpleNamespace(monotonic=lambda: now, sleep=delay),
            control_request=request, run_start_server=start,
            _cold_restart_file_present=lambda path: (
                ("kill" in calls or "reap" in calls) and now < cleanup)))
        stack.enter_context(harness.patched(
            ipc, read_server_pid=lambda endpoint: 111 if have_server and now == 0 else None,
            read_token=lambda endpoint: "server-token" if have_server and now == 0 else None,
            probe=lambda endpoint: now < server_exit or (have_server and now == 0)))
        stack.enter_context(harness.patched(
            ptyhostmgr, read_host_pid=lambda endpoint: 222 if now < host_exit else None,
            _read_host_token=lambda endpoint: "host-token" if now < host_exit else None,
            shutdown_orphan_sync=reap))
        stack.enter_context(harness.patched(
            proc, watch_process_exit=lambda pid: nullcontext(
                lambda: now >= {111: server_exit, 222: host_exit}[pid])))
        ok, msg = launcher.restart_cold(ENDPOINT, timeout=timeout,
                                        expected_orphan_token=None if have_server else "host-token")
        assert not os.path.exists(ipc.cold_reservation_path(ENDPOINT))
    return ok, msg, calls


def test_starts_only_after_exit_and_publication_cleanup():
    with _scratch_home():
        ok, msg, calls = _fake_shutdown(server_exit=0.1, host_exit=0.2, cleanup=0.3,
                                        timeout=0.5)
        assert ok and msg == i18n.t("restart_cold.started", endpoint=ENDPOINT)
        assert calls == ["kill", "reap", "start"]


def test_orphan_host_is_recovered_even_with_no_server():
    with _scratch_home():
        ok, msg, calls = _fake_shutdown(server_exit=0, host_exit=0.2, cleanup=0.3,
                                        timeout=0.5, have_server=False)
        assert ok and msg == i18n.t("restart_cold.started", endpoint=ENDPOINT)
        assert calls == ["reap", "start"]


def test_each_shutdown_condition_can_block_startup():
    with _scratch_home():
        for server_exit, host_exit, cleanup, expected in (
            (1, 0, 0, ["kill"]),
            (0, 1, 0, ["kill", "reap"]),
            (0, 0, 1, ["kill"]),
        ):
            ok, msg, calls = _fake_shutdown(server_exit=server_exit, host_exit=host_exit,
                                            cleanup=cleanup, timeout=0.2)
            assert not ok and msg == i18n.t("restart_cold.timeout", endpoint=ENDPOINT)
            assert calls == expected


def test_live_server_with_no_pid_is_left_alone():
    with _scratch_home():
        with (harness.patched(ipc, read_token=lambda endpoint: None,
                              read_server_pid=lambda endpoint: None,
                              probe=lambda endpoint: True),
              harness.patched(ptyhostmgr, read_host_pid=lambda endpoint: None,
                              shutdown_orphan_sync=_unexpected),
              harness.patched(launcher, control_request=_unexpected, run_start_server=_unexpected)):
            assert launcher.restart_cold(ENDPOINT) == (
                False, i18n.t("restart_cold.no_pid", endpoint=ENDPOINT))


def test_shutdown_rejection_prevents_start_and_start_error_is_reported():
    with _scratch_home():
        ok, msg, calls = _fake_shutdown(server_exit=0, host_exit=0, cleanup=0,
                                        timeout=0.5, reply="error")
        assert not ok and msg == i18n.t("restart_cold.stop_failed", endpoint=ENDPOINT)
        assert calls == ["kill"]
        ok, msg, calls = _fake_shutdown(server_exit=0, host_exit=0, cleanup=0,
                                        timeout=0.5, start_rc=1)
        assert not ok and msg == i18n.t("restart_cold.start_failed", endpoint=ENDPOINT)
        assert calls == ["kill", "start"]


async def test_tui_hook_defaults_to_cancel_and_keeps_screen_on_failure():
    from threading import Event

    with _scratch_home():
        app = harness.make_app(ENDPOINT)
        entered = Event()
        release = Event()
        shown = []

        async def no_connection(self):
            pass

        def restart(endpoint, *, expected_token):
            assert endpoint == ENDPOINT and expected_token == "server-token"
            entered.set()
            assert release.wait(5)
            return False, "replacement failed"

        def display(self, message, **kwargs):
            shown.append((message, kwargs.get("severity")))

        with (harness.patched(type(app), on_mount=no_connection, display_message=display),
              harness.patched(launcher, restart_cold=restart)):
            async with app.run_test(size=(100, 30)) as pilot:
                app._connected_server_token = "server-token"
                app.hooks["test"] = "restart-cold --yes"
                app._fire_hook("test")
                await pilot.pause()
                assert isinstance(app.screen, ConfirmScreen)
                assert app.screen._message == i18n.t("dialog.restart_cold_msg")
                await pilot.press("enter")
                assert not isinstance(app.screen, ConfirmScreen)
                assert not entered.is_set()

                app._run_command("restart-cold")
                await pilot.pause()
                await pilot.press("y")
                try:
                    await harness.wait_for(entered.is_set, timeout=3)
                    assert app.is_running and app._restart_cold_done is not None
                finally:
                    release.set()
                await harness.wait_for(lambda: app._restart_cold_done is None, timeout=3)
                assert app.is_running and not app._restart_cold_succeeded
                assert ("replacement failed", "error") in shown


async def test_tui_cold_success_is_the_only_path_that_exits_to_reattach():
    with _scratch_home():
        app = harness.make_app(ENDPOINT)

        async def no_connection(self):
            pass

        with (harness.patched(type(app), on_mount=no_connection),
              harness.patched(launcher, restart_cold=lambda *a, **k: (True, "ready"))):
            async with app.run_test(size=(100, 30)) as pilot:
                app._connected_server_token = "server-token"
                app.confirm_restart_cold()
                await pilot.pause()
                await pilot.press("y")
                await harness.wait_for(lambda: app._restart_cold_succeeded, timeout=3)

        calls = []

        def build(endpoint, config, session):
            calls.append(session)
            return SimpleNamespace(run=lambda: None, _restart_cold_succeeded=len(calls) == 1)

        with (harness.patched(client, build_client_app=build, load_config=dict),
              harness.patched(launcher, detect_ambiguous_width=lambda mode: "narrow")):
            client.run_client(ENDPOINT, "old")
        assert calls == ["old", None]


def test_remote_targets_are_rejected_and_command_is_listed():
    with _scratch_home():
        with harness.patched(launcher, control_request=_unexpected, run_start_server=_unexpected):
            for endpoint in ("ssh:other", "tcp:other:1234"):
                assert launcher.restart_cold(endpoint) == (False, i18n.t("restart_cold.remote"))
        app = harness.make_app(ENDPOINT)
        shown = []

        def display(self, message, *, severity):
            shown.append((message, severity))

        with harness.patched(type(app), _active_remote_host=lambda self: "other",
                             confirm_popup=_unexpected, display_message=display):
            app._run_command("restart-cold")
        assert shown == [(i18n.t("restart_cold.remote"), "error")]
        assert "restart-cold" in {name for name, *_ in clientutil.COMMANDS}
        assert "restart-cold" in clientutil.COMPLETIONS


def test_replaced_server_is_left_alone():
    with _scratch_home():
        with (harness.patched(ipc, read_server_pid=lambda endpoint: 111,
                              read_token=lambda endpoint: "new-token", probe=_unexpected),
              harness.patched(launcher, control_request=_unexpected, run_start_server=_unexpected)):
            assert launcher.restart_cold(ENDPOINT, expected_token="old-token") == (
                False, i18n.t("restart_cold.stop_failed", endpoint=ENDPOINT))


async def test_start_lock_serializes_ordinary_publishers_and_rejects_cold_contention():
    with TemporaryDirectory() as directory:
        endpoint = os.path.join(directory, "server.sock")
        entered = asyncio.Event()
        acquired = asyncio.Event()

        async def ordinary_start():
            entered.set()
            async with ipc.server_start_lock(endpoint, cold=False):
                acquired.set()

        async with ipc.server_start_lock(endpoint, cold=False):
            contender = asyncio.create_task(ordinary_start())
            await entered.wait()
            assert not acquired.is_set()
            try:
                async with ipc.server_start_lock(endpoint, cold=True):
                    raise AssertionError("cold startup acquired an occupied endpoint")
            except OSError:
                pass
        await asyncio.wait_for(contender, timeout=2)
        assert acquired.is_set()


async def test_ordinary_start_goes_on_when_the_start_lock_is_unavailable():
    with _scratch_home():
        endpoint = ENDPOINT
        async with ipc.server_start_lock(endpoint, cold=True):
            with harness.patched(ipc, START_LOCK_WAIT=0.05):
                entered = False
                async with ipc.server_start_lock(endpoint, cold=False):
                    entered = True
                assert entered

        def denied(lock):
            raise OSError(errno.ENOLCK, "no locks")

        with harness.patched(ipc, _try_start_lock=denied):
            entered = False
            async with ipc.server_start_lock(endpoint, cold=False):
                entered = True
            assert entered
            try:
                async with ipc.server_start_lock(endpoint, cold=True):
                    raise AssertionError("cold start ran without the lock")
            except OSError:
                pass
        try:
            async with ipc.server_start_lock(endpoint, cold=False):
                raise OSError("body error")
        except OSError as exc:
            assert str(exc) == "body error"
        else:
            raise AssertionError("body error was swallowed")


def test_cold_start_requires_authenticated_reply_from_spawned_server():
    with _scratch_home():
        with (harness.patched(ipc, probe=lambda endpoint: True),
              harness.patched(launcher, spawn_server=_unexpected)):
            assert launcher.run_start_server(ENDPOINT, quiet=True, cold=True) == 1

        replies = iter(({"t": "cold-restart-ready", "pid": 999},
                        {"t": "cold-restart-ready", "pid": 111}))
        started = False

        def spawn(endpoint, *, cold):
            nonlocal started
            assert endpoint == ENDPOINT and cold
            started = True
            return 111

        def readiness(endpoint, frame, *, timeout):
            assert endpoint == ENDPOINT and frame == {"t": "cold-restart-ready"}
            return next(replies)

        def poll(check, **kwargs):
            assert not check()
            return check()

        with (harness.patched(ipc, probe=lambda endpoint: False,
                              read_server_pid=lambda endpoint: 111 if started else None),
              harness.patched(launcher, spawn_server=spawn, control_request=readiness,
                              _poll_until=poll)):
            assert launcher.run_start_server(ENDPOINT, quiet=True, cold=True) == 0


def test_legacy_in_process_server_uses_the_original_token():
    calls = []
    alive = True

    def request(endpoint, frame, *, timeout):
        nonlocal alive
        assert endpoint == ENDPOINT and frame["token"] == "old-token"
        calls.append(frame["t"])
        if frame["t"] == "list":
            return {"t": "list"}
        if frame["t"] == "kill-server":
            alive = False
            return {"t": "ok"}
        assert frame == {"t": "cold-restart-stop", "token": "old-token", "pid": 111}
        return None

    with (_scratch_home(),
          harness.patched(ipc, probe=lambda endpoint: alive,
                          read_server_pid=lambda endpoint: 111 if alive else None,
                          read_token=lambda endpoint: "old-token" if alive else None),
          harness.patched(proc, watch_process_exit=lambda pid: nullcontext(lambda: not alive)),
          harness.patched(launcher, control_request=request, run_start_server=lambda *a, **k: 0)):
        ok, msg = launcher.restart_cold(ENDPOINT, expected_token="old-token")
        assert ok, msg
        assert calls == ["cold-restart-stop", "list", "kill-server"]


def test_legacy_host_is_left_alone_if_cold_stop_is_unknown():
    with _scratch_home():
        ok, msg, calls = _fake_shutdown(server_exit=1, host_exit=1, cleanup=1,
                                        timeout=0.5, reply=None)
        assert not ok and msg == i18n.t("restart_cold.stop_failed", endpoint=ENDPOINT)
        assert calls == ["kill"]


@contextmanager
def _server_children(host_mode):
    children = []

    popen = subprocess.Popen
    server_args = proc.server_argv(ENDPOINT)[1:]

    def record_spawn(argv, *args, **kwargs):
        child = popen(argv, *args, **kwargs)
        # Keep handles even if startup fails before the endpoint is published.
        if isinstance(argv, (list, tuple)) and list(argv[1:]) == server_args:
            children.append(child)
        return child

    with (_scratch_home(), patch.dict(os.environ, {"PYTMUX_PTY_HOST": host_mode}),
          harness.patched(subprocess, Popen=record_spawn)):
        try:
            yield children
        finally:
            pid = ipc.read_server_pid(ENDPOINT)
            token = ipc.read_token(ENDPOINT)
            host_pid = ptyhostmgr.read_host_pid(ENDPOINT) if host_mode == "1" else None
            if token and any(child.pid == pid and child.poll() is None for child in children):
                launcher.control_request(ENDPOINT, {
                    "t": "kill-server", "token": token}, timeout=3.0)
            for child in reversed(children):
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            if host_pid is not None:
                if ptyhostmgr.read_host_pid(ENDPOINT) == host_pid:
                    token = ptyhostmgr._read_host_token(ENDPOINT)
                    if token:
                        ptyhostmgr.shutdown_orphan_sync(
                            ENDPOINT, orphan_token=token, expected_owner=pid)
                assert ptyhostmgr._wait_gone(host_pid, 10), f"test host {host_pid} survived cleanup"


def _restart_real_server():
    assert launcher.run_start_server(ENDPOINT, quiet=True) == 0
    old_pid = ipc.read_server_pid(ENDPOINT)
    old_token = ipc.read_token(ENDPOINT)
    assert old_pid and old_token
    with proc.watch_process_exit(old_pid) as exited:
        ok, msg = launcher.restart_cold(ENDPOINT, expected_token=old_token)
        assert ok, msg
        assert exited()
    new_pid = ipc.read_server_pid(ENDPOINT)
    new_token = ipc.read_token(ENDPOINT)
    assert new_pid and new_token and new_token != old_token
    response = launcher.control_request(ENDPOINT, {
        "t": "cold-restart-ready", "token": new_token}, timeout=2.0)
    assert response == {"t": "cold-restart-ready", "pid": new_pid}


def test_cold_restart_replaces_a_real_in_process_server():
    with _server_children("0"):
        _restart_real_server()


async def test_host_reap_connection_never_adopts_or_disconnects_an_owner():
    with _scratch_home(), harness.patched(proc, spawned_alive=lambda pid: False):
        host = ptyhost.PtyHost()
        host._stop = asyncio.Event()
        host._token = "host-test-token"
        listener = await asyncio.start_server(host._handle_conn, "127.0.0.1", 0)
        port = listener.sockets[0].getsockname()[1]

        async def connect():
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            assert await host_proto.read_frame(reader) == ("json", {"op": "hello"})
            await host_proto.write_frame(writer, host_proto.encode_json({
                "op": "auth", "token": host._token}))
            return reader, writer

        async def reap(owner):
            reader, writer = await connect()
            try:
                await host_proto.write_frame(writer, host_proto.encode_json({
                    "op": "shutdown-if-orphan", "owner": owner}))
                return await asyncio.wait_for(host_proto.read_frame(reader), 2)
            finally:
                writer.close()
                await writer.wait_closed()

        async with listener:
            reader, writer = await connect()
            try:
                await host_proto.write_frame(writer, host_proto.encode_json({
                    "op": "owner", "pid": 111}))
                await host_proto.write_frame(writer, host_proto.encode_json({"op": "ping"}))
                assert await host_proto.read_frame(reader) == ("json", {"op": "caps", "caps": ["tree"]})
                assert await host_proto.read_frame(reader) == ("json", {"op": "pong"})
                owner_writer = host._writer
                assert await reap(111) == ("json", {"op": "shutdown_reply", "ok": False})
                assert host._writer is owner_writer and not host._stop.is_set()
            finally:
                writer.close()
                await writer.wait_closed()
            await harness.wait_for(lambda: host._writer is None, timeout=2)
            assert await reap(222) == ("json", {"op": "shutdown_reply", "ok": False})
            assert await reap(111) == ("json", {"op": "shutdown_reply", "ok": True})
            assert host._stop.is_set()


async def test_shutdown_orphan_sync_over_real_pty_host_socket():
    with _scratch_home():
        host = ptyhost.PtyHost()
        task = asyncio.create_task(host.serve(
            ptyhostmgr.listen_endpoint(ENDPOINT), ptyhostmgr.host_portfile(ENDPOINT),
            ptyhostmgr.host_tokenfile(ENDPOINT), ptyhostmgr.host_pidfile(ENDPOINT)))
        try:
            await harness.wait_for(lambda: ptyhostmgr.read_host_pid(ENDPOINT), timeout=5)
            token = ptyhostmgr._read_host_token(ENDPOINT)
            assert token
            assert await asyncio.to_thread(ptyhostmgr.shutdown_orphan_sync, ENDPOINT,
                                           orphan_token=token, expected_owner=None, query=True)
            assert not host._stop.is_set()
            assert await asyncio.to_thread(ptyhostmgr.shutdown_orphan_sync, ENDPOINT,
                                           orphan_token=token, expected_owner=None)
            await asyncio.wait_for(task, 5)
            assert ptyhostmgr.read_host_pid(ENDPOINT) is None
        finally:
            if not task.done():
                host._stop.set()
                await asyncio.wait_for(task, 5)


async def test_legacy_host_socket_rejects_restart_and_real_server_survives():
    with _server_children("0"):
        assert await asyncio.to_thread(launcher.run_start_server, ENDPOINT, quiet=True) == 0
        pid = ipc.read_server_pid(ENDPOINT)
        token = ipc.read_token(ENDPOINT)
        assert pid and token
        received = asyncio.Event()
        host_path = ptyhostmgr.listen_endpoint(ENDPOINT)
        host_token = "legacy-host-token"
        with ipc.open_private(ptyhostmgr.host_tokenfile(ENDPOINT)) as f:
            f.write(host_token)

        async def legacy(reader, writer):
            try:
                await host_proto.write_frame(writer, host_proto.encode_json({"op": "hello"}))
                assert await host_proto.read_frame(reader) == ("json", {"op": "auth", "token": host_token})
                assert await host_proto.read_frame(reader) == ("json", {"op": "probe"})
                frame = await host_proto.read_frame(reader)
                assert frame[0] == "json" and frame[1]["op"] == "shutdown-if-orphan-supported"
                received.set()
                # Older hosts ignore this opcode after probe and keep reading.
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        if ipc.is_tcp(host_path):
            listener = await asyncio.start_server(legacy, "127.0.0.1", 0)
            ipc._write_portfile(ptyhostmgr.host_portfile(ENDPOINT),
                                listener.sockets[0].getsockname()[1])
        else:
            listener = await asyncio.start_unix_server(legacy, host_path)
        try:
            async with listener:
                ok, message = await asyncio.to_thread(
                    launcher.restart_cold, ENDPOINT, expected_token=token)
                assert not ok and message == i18n.t("restart_cold.host_unsupported", endpoint=ENDPOINT)
                assert received.is_set()
                assert ipc.read_server_pid(ENDPOINT) == pid
                assert ipc.read_token(ENDPOINT) == token
                assert await asyncio.to_thread(launcher.server_auth_ok, ENDPOINT)
                assert not ipc.cold_reserved(ENDPOINT)
        finally:
            for path in (ptyhostmgr.host_portfile(ENDPOINT), ptyhostmgr.host_tokenfile(ENDPOINT)):
                Path(path).unlink(missing_ok=True)
            if not ipc.is_tcp(host_path):
                Path(host_path).unlink(missing_ok=True)


async def test_cold_restart_replaces_real_server_host_and_pane():
    async def attach_one_pane(token):
        reader, writer = await ipc.open_connection(ENDPOINT)
        try:
            await protocol.write_msg(writer, {"t": "hello", "token": token,
                                               "proto": protocol.PROTO_VERSION,
                                               "cols": 80, "rows": 24})
            while (message := await protocol.read_msg(reader)) is not None:
                if message.get("t") == "layout":
                    assert message.get("active") is not None, message
                    return
            raise AssertionError("server closed the connection before sending a pane layout")
        finally:
            writer.close()
            await writer.wait_closed()

    with _server_children("1"):
        assert await asyncio.to_thread(launcher.run_start_server, ENDPOINT, quiet=True) == 0
        old_pid = ipc.read_server_pid(ENDPOINT)
        old_token = ipc.read_token(ENDPOINT)
        assert old_pid and old_token
        await asyncio.wait_for(attach_one_pane(old_token), 25)
        old_host = ptyhostmgr.read_host_pid(ENDPOINT)
        old_host_token = ptyhostmgr._read_host_token(ENDPOINT)
        assert old_host and old_host_token
        with (proc.watch_process_exit(old_pid) as server_exited,
              proc.watch_process_exit(old_host) as host_exited):
            ok, message = await asyncio.to_thread(
                launcher.restart_cold, ENDPOINT, expected_token=old_token)
            assert ok, message
            assert server_exited() and host_exited()
        new_token = ipc.read_token(ENDPOINT)
        assert new_token and new_token != old_token
        assert ptyhostmgr._read_host_token(ENDPOINT) not in (None, old_host_token)
        await asyncio.wait_for(attach_one_pane(new_token), 25)


async def test_cold_restart_clears_the_socket_an_old_host_left_behind():
    """pytmux-1093 — 이미 떠 있던 옛 판 pty-host(파이썬 3.12 이하)는 소켓 파일을 남기고 끝난다.
    host 가 끝난 순간 같은 inode 를 되살려 그 상태를 만든다."""
    if sys.platform == "win32":
        skip("유닉스 소켓 파일이 없다")
    real_watch = proc.watch_process_exit
    left = []

    @contextmanager
    def watch(pid):
        with real_watch(pid) as exited:
            def probe():
                done = exited()
                if done and pid == old_host and not left:
                    left.append(pid)
                    if not os.path.lexists(sock):
                        os.link(side, sock)
                return done
            yield probe

    with _server_children("1"):
        assert await asyncio.to_thread(launcher.run_start_server, ENDPOINT, quiet=True) == 0
        old, old_host = ipc.read_server_pid(ENDPOINT), ptyhostmgr.read_host_pid(ENDPOINT)
        sock = ptyhostmgr.listen_endpoint(ENDPOINT)
        side = sock + ".side"
        os.link(sock, side)
        with harness.patched(proc, watch_process_exit=watch):
            ok, message = await asyncio.to_thread(
                launcher.restart_cold, ENDPOINT, expected_token=ipc.read_token(ENDPOINT))
        assert left, "옛 host 가 끝나는 것을 못 봤다"
        assert ok, message
        assert ipc.read_server_pid(ENDPOINT) not in (None, old)


async def test_cold_restart_from_another_process_while_the_parent_never_reaps():
    """pytmux-1093 — 서버를 띄운 쪽이 거두지 않는 동안 **다른 프로세스**가 콜드 재시작을 시킨다.
    옛 서버는 좀비로 남고, pty-host 가 그것을 «산다» 로 보면 서버 없이 시간 초과로 끝난다."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pytmuxlib import ipc, launcher; "
            "ok, msg = launcher.restart_cold(sys.argv[2], timeout=10, "
            "expected_token=ipc.read_token(sys.argv[2])); print(msg.encode('ascii', 'replace')); "
            "sys.exit(not ok)")
    root = str(Path(launcher.__file__).resolve().parent.parent)
    with _server_children("1"):
        assert await asyncio.to_thread(launcher.run_start_server, ENDPOINT, quiet=True) == 0
        old = ipc.read_server_pid(ENDPOINT)
        done = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", code, root, ENDPOINT],
                                       capture_output=True, timeout=60)
        new = ipc.read_server_pid(ENDPOINT)
        # 새 서버는 우리 자식이 아니다 — 여기서 내린다(그 pty-host 까지 거둔다).
        if new and new != old:
            await asyncio.to_thread(launcher.control_request, ENDPOINT, {
                "t": "kill-server", "token": ipc.read_token(ENDPOINT)}, timeout=3.0)
            assert await harness.wait_for(lambda: not proc.is_alive(new))
        assert done.returncode == 0, done.stdout + done.stderr
        assert new and new != old


def test_cold_reservation_waits_and_rechecks_without_spawning():
    from threading import Event, Thread

    with _scratch_home():
        checked = Event()
        results = []
        original = ipc.cold_reserved

        def reserved(endpoint):
            active = original(endpoint)
            if active:
                checked.set()
            return active

        with (harness.patched(ipc, cold_reserved=reserved),
              harness.patched(launcher, server_auth_ok=lambda _: not original(ENDPOINT),
                              spawn_server=_unexpected)):
            with ipc.reserve_cold_start(ENDPOINT) as acquired:
                assert acquired
                worker = Thread(target=lambda: results.append(launcher.run_start_server(ENDPOINT, quiet=True)))
                worker.start()
                assert checked.wait(2)
                assert not results
            worker.join(3)
            assert results == [0]
        assert not Path(ipc.cold_reservation_path(ENDPOINT)).exists()


def test_cold_reservation_ignores_dead_stale_and_clears_after_exception():
    import time

    with _scratch_home():
        path = Path(ipc.cold_reservation_path(ENDPOINT))
        path.write_text(f"{os.getpid()} {time.time() - ipc.COLD_RESERVATION_WAIT - 1}",
                        encoding="ascii")
        assert not ipc.cold_reserved(ENDPOINT)
        path.write_text(f"222 {time.time()}", encoding="ascii")
        generation = ipc.cold_generation(ENDPOINT)
        # 222 는 이 상자에 실제로 있는 pid 일 수 있다 — 예약이 그 표식을 볼 때도 «죽었다» 여야 한다.
        real = proc.spawned_alive
        try:
            with (harness.patched(proc, spawned_alive=lambda pid: pid != 222 and real(pid)),
                  ExitStack() as stack):
                assert not ipc.cold_reserved(ENDPOINT)
                acquired = stack.enter_context(ipc.reserve_cold_start(ENDPOINT))
                assert acquired and ipc.cold_reserved(ENDPOINT)
                assert ipc.cold_generation(ENDPOINT) != generation
                raise ValueError("startup failed")
        except ValueError:
            pass
        assert not path.exists()


def test_cold_server_environment_drops_pane_markers():
    keys = ("PYTMUX", "PYTMUX_PANE_REF", "LC_PYTMUX", "PYTMUX_SSHWRAP_TOK", "PYTMUX_DEVICE_ID")
    envs = []

    def spawn(argv, *, env, **kwargs):
        envs.append(env)
        return 42

    with (_scratch_home(), patch.dict(os.environ, dict.fromkeys(keys, "pane")),
          harness.patched(proc, spawn_detached=spawn)):
        assert launcher.spawn_server(ENDPOINT, cold=True) == 42
        assert all(os.environ[key] == "pane" for key in keys)
    assert envs[0]["PYTMUX_COLD_START_NO_EVICT"] == "1"
    assert all(key not in envs[0] for key in keys)
    assert envs[0]["PYTMUX_HOME"]


def test_late_ordinary_start_reuses_the_published_replacement():
    with _scratch_home():
        observed = ipc.cold_generation(ENDPOINT)
        with ipc.reserve_cold_start(ENDPOINT) as acquired:
            assert acquired
        with (harness.patched(launcher, server_auth_ok=lambda endpoint: endpoint == ENDPOINT),
              harness.patched(proc, spawn_detached=_unexpected)):
            assert launcher.spawn_server(ENDPOINT, generation=observed) is None


async def test_tui_defers_bye_until_cold_failure_is_reported():
    from threading import Event

    with _scratch_home():
        app = harness.make_app(ENDPOINT)
        release = Event()
        shown = []
        exits = []

        async def no_connection(self):
            pass

        def restart(*args, **kwargs):
            assert release.wait(5)
            return False, "cold failure"

        def exit_app(self, **kwargs):
            exits.append(kwargs["message"])

        with (harness.patched(type(app), on_mount=no_connection, exit=exit_app,
                              display_message=lambda self, msg, **kwargs: shown.append(msg)),
              harness.patched(launcher, restart_cold=restart)):
            async with app.run_test(size=(100, 30)) as pilot:
                app._connected_server_token = "server-token"
                app.confirm_restart_cold()
                await pilot.pause()
                await pilot.press("y")
                try:
                    assert app._restart_cold_done is not None
                    app._dispatch({"t": "bye"})
                    assert not exits
                finally:
                    release.set()
                await harness.wait_for(lambda: "cold failure" in shown, timeout=3)
                assert not exits
                await harness.wait_for(lambda: bool(exits), timeout=3)
                assert "cold failure" in exits[0]
                assert i18n.t("msg.server_terminated") in exits[0]

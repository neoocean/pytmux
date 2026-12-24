"""Windows state-directory ACL verification and server startup policy."""
import asyncio
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from harness import patched
from pytmuxlib import ipc
from pytmuxlib.serverio import ServerIOMixin
from run import skip


def _windows_only():
    if not ipc.IS_WINDOWS:
        skip("Windows 전용")


def _ensure_private(directory):
    ok, detail = ipc.ensure_private_state_dir(directory)
    assert ok, detail


def test_private_directory_verifies():
    _windows_only()
    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, LOCALAPPDATA=home):
        directory = Path(home) / "state"
        directory.mkdir()
        _ensure_private(directory)
        assert ipc.verify_private_dir(directory) == (True, "")

        def unexpected_hardening(*args, **kwargs):
            raise AssertionError("A token in the verified directory was hardened again")

        endpoint = str(directory / "server.sock")
        with patched(ipc, _harden_win_acl=unexpected_hardening):
            ipc.write_token(endpoint, "first")
            ipc.write_token(endpoint, "replacement")
        assert ipc.read_token(endpoint) == "replacement"


def test_everyone_ace_fails_verification():
    _windows_only()
    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, LOCALAPPDATA=home):
        directory = Path(home) / "state"
        directory.mkdir()
        _ensure_private(directory)
        subprocess.run(
            ["icacls", str(directory), "/grant", "*S-1-1-0:(R)"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        ok, detail = ipc.verify_private_dir(directory)
        assert not ok and "S-1-1-0" in detail, (ok, detail)
        # The already attempted path and its marker must not hide the explicit ACE.
        ok, detail = ipc.ensure_private_state_dir(directory)
        assert not ok and "S-1-1-0" in detail, (ok, detail)


async def test_acl_check_leaves_loop_responsive():
    _windows_only()
    with tempfile.TemporaryDirectory() as home:
        server = ServerIOMixin()
        server.sock_path = os.path.join(home, "server.sock")
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def slow_ensure(directory):
            assert directory == home
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5), "Event loop did not release the ACL worker"
            return True, ""

        async def run_while_checking():
            await entered.wait()
            release.set()

        with patched(ipc, ensure_private_state_dir=slow_ensure):
            await asyncio.wait_for(asyncio.gather(
                server._ensure_private_state(), run_while_checking()), timeout=8)


async def test_acl_failure_startup_policy():
    _windows_only()

    class ReachedBind(Exception):
        pass

    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, PYTMUX_HOME=home):
        server = ServerIOMixin()
        server.sock_path = os.path.join(home, "server.sock")
        server._resume_path = None
        server._evict_stale_owner = True
        events = []
        detail = "unexpected trustee in DACL"

        async def stop_before_bind(*args):
            events.append("bind")
            raise ReachedBind

        with (patched(ipc, ensure_private_state_dir=lambda path: (False, detail),
                      write_token=lambda *args: events.append("token"),
                      start_server=stop_before_bind),
              patched(server, _evict_previous_owner=lambda: events.append("evict"),
                      _log_error=lambda *args, **kwargs: events.append((args, kwargs)))):
            warning = (("acl_verify", f"{home}: {detail}"), {"exc": False})
            os.environ["PYTMUX_STRICT_ACL"] = "1"
            try:
                await server._ensure_private_state()
            except ipc.WinAclVerificationError as exc:
                assert str(exc) == detail
            else:
                raise AssertionError("Strict ACL verification did not raise")
            assert events == [warning], events

            events.clear()
            await server.serve()
            assert not hasattr(server, "auth_token")
            assert events == [warning], events

            events.clear()
            os.environ.pop("PYTMUX_STRICT_ACL")
            try:
                await server.serve()
            except ReachedBind:
                pass
            assert events == [warning, "evict", "token", "bind"], events


def test_native_acl_keeps_explicit_aces():
    _windows_only()
    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, LOCALAPPDATA=home):
        user = ipc._win_current_user_grantee()

        def icacls(path, *args):
            return subprocess.check_output(
                ["icacls", str(path), *args], timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)

        for is_dir in (True, False):
            path = Path(home) / ("state" if is_dir else "token")
            if is_dir:
                path.mkdir()
            else:
                path.touch()
            # 두 측정의 출발점을 같게 한다(pytmux-1060). 파이썬 3.12.4+ 의 mkdtemp 는 보호
            # DACL 인데 auto-inherited 표시가 없는 디렉터리를 만든다. 그 아래에서는 첫
            # `/grant` 가 상속 ACE 를 명시 ACE 로 한 벌 굳히고, 아래 기준값은 `/reset` 뒤에
            # 재므로 그 사본이 없다 — 제품이 아니라 출발점이 달라서 갈린다.
            icacls(path, "/reset")
            icacls(path, "/grant", "*S-1-5-18:(R)", "*S-1-1-0:(R)", user + ":(R)",
                   "/deny", "*S-1-5-19:(W)")
            with patch.object(subprocess, "run") as run:
                ipc._harden_win_acl(str(path), is_dir, force=True)
                run.assert_not_called()
            native = icacls(path)
            if is_dir:
                ok, detail = ipc.verify_private_dir(path)
                assert not ok and "S-1-1-0" in detail, detail
            icacls(path, "/reset")
            icacls(path, "/grant", "*S-1-5-18:(R)", "*S-1-1-0:(R)", user + ":(R)",
                   "/deny", "*S-1-5-19:(W)")
            icacls(path, "/inheritance:r", "/grant:r", user + (":(OI)(CI)F" if is_dir else ":F"))
            assert sorted(native.split()) == sorted(icacls(path).split())


def test_native_acl_falls_back_to_icacls():
    _windows_only()
    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, LOCALAPPDATA=home):
        path = str(Path(home) / "state")
        os.mkdir(path)
        with patch.object(ipc, "_set_private_dacl", side_effect=OSError("API failure")), \
                patch.object(subprocess, "run", wraps=subprocess.run) as run:
            ipc._harden_win_acl(path, is_dir=True, force=True)
            run.assert_called_once()
            assert run.call_args.args[0] == ["icacls", path, "/inheritance:r", "/grant:r",
                                             ipc._win_current_user_grantee() + ":(OI)(CI)F"]
        assert ipc.verify_private_dir(path) == (True, "")

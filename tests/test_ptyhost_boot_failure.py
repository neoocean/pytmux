"""부팅 실패가 pty-host 고아를 남기지 않는다(pytmux-829).

launcher 는 콜드 스타트를 겹치려고 `Server()` 를 만들기 **전에** pty-host 를 띄운다(레버 H ·
`ptyhostmgr.prespawn_host`). 그 뒤 `Server.__init__` 이 터지면(예: `features.import_all()` 이
깨진 기능에서 `ModuleNotFoundError` — SC9) 아무도 그 host 에 안 붙어, 종전에는
`kill-server --yes` 가 「남아 있던 pty-host 를 정리했습니다」로 거둘 때까지 남았다.

여기서는 **진짜 분리 host 프로세스**를 띄우고(상태 파일은 전부 임시 디렉터리 — 서버는 띄우지
않는다: `Server` 를 터지는 대역으로 갈아 끼운다) 판정은 **pid 로만** 한다.
"""
import os
import shutil
import subprocess
import sys
import tempfile

from harness import patched
from pytmuxlib import proc, pty_backend, ptyhostmgr, server


class _BrokenFeature(ModuleNotFoundError):
    pass


class _BootFails:
    """`Server.__init__` 이 기능 import 에서 터지는 것의 대역."""

    def __init__(self, *a, **kw):
        raise _BrokenFeature("No module named 'pytmuxlib.broken_feature' (test)")


def _gone(pid: int) -> bool:
    """pid 가 사라졌나. Windows 는 핸들 대기(tasklist 실패를 «죽음»으로 읽지 않게), POSIX 는
    내 자식이라 좀비를 거둬 판정한다."""
    if pty_backend.IS_WINDOWS:
        return proc._win_wait_dead(pid, 0)
    else:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return True
        except ChildProcessError:
            return True
        except OSError:
            pass
    return not proc.is_alive(pid)


class _HostEnv:
    """임시 상태 디렉터리 + host 모드 ON + 모듈 기록 복원. 끝나면 남은 host 를 **pid 로만** 내린다."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="pytmux-829-")
        self.sock = os.path.join(self.dir, "x.sock")
        self._env = os.environ.get("PYTMUX_PTY_HOST")
        os.environ["PYTMUX_PTY_HOST"] = "1"
        self._spawned = set(ptyhostmgr._spawned_hosts)
        self._own = dict(ptyhostmgr._own_spawned_pid)
        self.pids: list[int] = []
        return self

    def prespawn(self) -> int:
        ptyhostmgr.prespawn_host(self.sock)
        pid = ptyhostmgr._own_spawned_pid.get(self.sock)
        assert pid and pid > 0, ("prespawn 이 내 host pid 를 기록하지 않았다",
                                 ptyhostmgr._own_spawned_pid)
        self.pids.append(pid)
        return pid

    def wait_published(self, pid: int, timeout: float = 10.0) -> bool:
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ptyhostmgr.read_host_pid(self.sock) == pid:
                return True
            time.sleep(0.05)
        return False

    def __exit__(self, *exc):
        for pid in self.pids:            # 실패한 시험이 남긴 host — 내 pid 만 겨냥한다
            if not _gone(pid):
                proc.terminate(pid, force=True)
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(self._spawned)
        ptyhostmgr._own_spawned_pid.clear()
        ptyhostmgr._own_spawned_pid.update(self._own)
        if self._env is None:
            os.environ.pop("PYTMUX_PTY_HOST", None)
        else:
            os.environ["PYTMUX_PTY_HOST"] = self._env
        shutil.rmtree(self.dir, ignore_errors=True)
        return False


def test_boot_failure_in_feature_import_leaves_no_ptyhost():
    """게이트 — 기능 import 에서 부팅이 터지면 prespawn 한 host 가 내려가고 pidfile 도 없다.
    부팅 실패 자체는 그대로 시끄럽다(같은 예외가 run_server 밖으로 나간다 → boot.log)."""
    with _HostEnv() as h:
        pid = h.prespawn()
        with patched(server, Server=_BootFails):
            try:
                server.run_server(h.sock)
            except _BrokenFeature:
                pass
            else:
                raise AssertionError("부팅 실패가 삼켜졌다 — 시끄러운 실패(SC9)를 회귀시켰다")
        # run_server 가 돌아왔을 때 이미 내려가 있어야 한다(기다려 주지 않는다).
        assert _gone(pid), ("부팅 실패 뒤 pty-host 가 살아 있다(고아)", pid)
        leftovers = [f for f in os.listdir(h.dir) if f.endswith(".ptyhost.pid")]
        assert not leftovers, ("부팅 실패 뒤 ptyhost.pid 가 남았다", leftovers)
        assert h.sock not in ptyhostmgr._own_spawned_pid


async def test_connected_host_is_not_reaped_but_kill_server_path_still_is():
    """대조군 — 서버가 한 번 붙은 host(정상 부팅)는 «안 쓴 host» 가 아니므로 거두지 않는다.
    그 host 는 종전대로 `kill-server --yes`(서버 부재 시 `shutdown_host_sync`)가 거둔다."""
    import asyncio
    with _HostEnv() as h:
        pid = h.prespawn()
        client = await ptyhostmgr.ensure_connected(asyncio.get_running_loop(), h.sock)
        assert client is not None, ("host 에 못 붙었다", ptyhostmgr.last_failure(h.sock))
        await client.close()
        assert h.sock not in ptyhostmgr._own_spawned_pid, "붙은 뒤에도 «내가 띄운 안 쓴 host» 로 남았다"
        assert ptyhostmgr.reap_unused_prespawned_host(h.sock, publish_wait=0.5) is False
        assert not _gone(pid), "정상 부팅 경로의 host 를 부팅-실패 회수가 죽였다"
        # kill-server(서버 없음) 경로 — 종전 그대로 거둔다.
        assert ptyhostmgr.shutdown_host_sync(h.sock) is True
        assert _wait_gone(pid, 5.0), ("kill-server 경로가 host 를 못 내렸다", pid)


def _wait_gone(pid: int, timeout: float) -> bool:
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _gone(pid):
            return True
        time.sleep(0.05)
    return _gone(pid)


def test_reap_never_kills_an_unconfirmed_pid():
    """안전 — 기록된 pid 가 pidfile 로 «내 host» 임을 확인해 주지 않으면 죽이지 않는다(pid
    재사용·남의 프로세스 보호). 대역은 내가 띄운 잠자는 자식이다."""
    d = tempfile.mkdtemp(prefix="pytmux-829-")
    sock = os.path.join(d, "x.sock")
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               **proc.no_window_kwargs())
    saved = dict(ptyhostmgr._own_spawned_pid)
    try:
        ptyhostmgr._own_spawned_pid[sock] = sleeper.pid
        assert ptyhostmgr.reap_unused_prespawned_host(sock, publish_wait=0.3) is False
        assert sleeper.poll() is None, "확인 안 된 pid 를 죽였다"
        assert sock not in ptyhostmgr._own_spawned_pid
    finally:
        ptyhostmgr._own_spawned_pid.clear()
        ptyhostmgr._own_spawned_pid.update(saved)
        sleeper.kill()
        sleeper.wait(5)
        shutil.rmtree(d, ignore_errors=True)

def test_launcher_reaps_when_server_module_import_fails():
    """`import pytmuxlib.server` 자체가 깨진 경우(claude·rec 기능은 그 import 가 먼저 읽는다)에도
    launcher 의 server 분기가 미리 띄운 host 를 거두고 같은 예외를 올린다. 뮤테이션: launcher 의
    거두기 호출을 지우면 `calls` 가 비어 떨어진다."""
    from pytmuxlib import launcher
    calls = []
    saved = sys.modules.get("pytmuxlib.server")
    sys.modules["pytmuxlib.server"] = None   # → `from .server import run_server` 가 ImportError
    try:
        with patched(ptyhostmgr, prespawn_host=lambda sp: None,
                     reap_unused_prespawned_host=lambda sp, **k: calls.append(sp) or True):
            try:
                launcher.main(["--socket", "/tmp/t829.sock", "server"])
            except ImportError:
                pass
            else:
                raise AssertionError("server 모듈 import 실패가 삼켜졌다")
    finally:
        if saved is None:
            sys.modules.pop("pytmuxlib.server", None)
        else:
            sys.modules["pytmuxlib.server"] = saved
    assert calls == ["/tmp/t829.sock"], f"launcher 가 host 를 거두지 않았다: {calls}"

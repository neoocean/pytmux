"""블랙박스 하니스의 **안전장치**가 무는가(pytmux-780 후속 · `tests/blackbox.py` 머리말 ⑴~⑶).

각 시험은 그 장치 하나를 지우면 운다(뮤테이션 반증):

  ⑴ `blackbox_server` 에 Windows skip 을 되살리면 → `test_blackbox_server_runs_on_this_platform`
  ⑵ `_alive` 를 `os.kill(pid, 0)` 으로 되돌리면 → `test_alive_asks_without_killing`(Windows)
     `stop` 의 신원 확인을 지우면 → `test_stop_does_not_shoot_a_pid_that_is_not_ours`
     `CmdServer.alive` 를 `_qa_alive` 하나로 되돌리면 → `test_cmd_alive_does_not_take_a_slow_tasklist_for_death`
     (pytmux-839 ③ — 부하로 tasklist 가 시한을 넘기면 `kill_hard` 가 산 서버를 쏘지 않았다)
  ⑶ `_guard_endpoint`(두 하니스의 `connect` 가 함께 부른다)를 지우면 → `test_connect_ignores_the_live_home_in_this_process_env`
     (Windows) · `test_connect_refuses_endpoints_outside_scratch`
     · `test_connect_raw_refuses_endpoints_outside_scratch`(hello 없이 첫 프레임을 보내는 `connect_raw`)
     `_assert_isolated` 를 지우면 → `test_start_refuses_when_state_would_land_outside_scratch`

⛔ 여기서 «라이브» 는 전부 **이 시험이 만든 가짜**다(스크래치 디렉터리 + 이 프로세스의 리스너).
   사용자의 진짜 상태 디렉터리·서버에는 아무것도 하지 않는다.
"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time

import harness  # noqa: F401 (경로 설정)
import blackbox
from blackbox import BlackboxError, BlackboxServer, blackbox_server
from run import SkipTest

_SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def _spawn_sleeper():
    """시험용 «서버 대역» — **진짜 서버처럼 제 세션에서** 띄운다(`proc.spawn_detached` 와 같다).

    ☠ pytmux-838: 같은 그룹에 띄우면 그것을 «쏘는» 시험(`kill_hard`)이 POSIX 에서
    `killpg(getpgid(pid))` 로 **러너의 그룹 전체**(러너 · CI 스텝 셸)를 SIGKILL 했다 —
    ubuntu 세 칸이 출력 없이 45분 시한까지 멎었다. 제품 쪽 `proc.terminate` 도 이제 내 그룹을
    안 쏘지만, 대역은 대상의 모양을 흉내 내야 하므로 여기서도 세션을 나눈다."""
    return subprocess.Popen(_SLEEPER, stdin=subprocess.DEVNULL,
                            start_new_session=(os.name != "nt"))


class _FakeLive:
    """«사용자의 라이브 서버» 흉내 — 이 프로세스의 TCP 리스너 + 그 포트를 게시한 가짜 홈.
    붙은 연결 수를 센다(0 이어야 한다)."""

    def __init__(self):
        self.home = tempfile.mkdtemp(prefix="pbb-fakelive-")
        self.state = os.path.join(self.home, "state")
        os.makedirs(self.state)
        self.hits = 0
        self.server = None
        self.port = None

    async def __aenter__(self):
        async def on_conn(reader, writer):
            self.hits += 1
            writer.close()
        self.server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self._saved = {k: os.environ.get(k) for k in ("PYTMUX_HOME", "LOCALAPPDATA")}
        # 이 박스처럼 PYTMUX_HOME 을 상시 세워 쓰는 환경을 흉내낸다 — 가드가 없으면 ipc 가 여기를 본다.
        os.environ["PYTMUX_HOME"] = self.home
        for name, body in (("default.port", str(self.port)), ("default.token", "f" * 64)):
            with open(os.path.join(self.state, name), "w", encoding="ascii") as f:
                f.write(body)
        return self

    async def __aexit__(self, *exc):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.server.close()
        await self.server.wait_closed()
        shutil.rmtree(self.home, ignore_errors=True)


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0.05)


def _harnesses():
    """가드를 지켜야 하는 하니스 둘 — 종전 `BlackboxServer` 와 `blackbox_server()` 가 실제로 쓰는
    `blackbox_cmd.CmdServer`(연결 경로가 따로다). 둘 다 띄우지 않고 만들기만 한다."""
    from blackbox_cmd import CmdServer
    return (BlackboxServer, CmdServer)


async def test_connect_ignores_the_live_home_in_this_process_env():
    """⑶ 기본 엔드포인트로 붙을 때 포트파일·토큰을 **이 프로세스의 환경**(= 사용자의 홈)에서
    찾지 않는다. 스크래치에는 서버가 없으니 연결은 실패해야 하고, 가짜 라이브에는 0 번 닿아야 한다."""
    for cls in _harnesses():
        bb = cls()
        try:
            async with _FakeLive() as live:
                bb.endpoint = bb._assert_isolated()
                try:
                    c = await bb.connect()
                except (OSError, ConnectionError, BlackboxError):
                    c = None
                await _settle()
                if c is not None:
                    c.close()
                assert live.hits == 0, ("%s 가 스크래치 밖(이 프로세스 환경의 홈)의 서버에 붙었다 — "
                                        "hits=%d endpoint=%s" % (cls.__name__, live.hits, bb.endpoint))
                assert c is None, "%s: 스크래치에 서버가 없는데 연결이 섰다: %s" % (cls.__name__, bb.endpoint)
        finally:
            bb.cleanup()


async def test_connect_refuses_endpoints_outside_scratch():
    """⑶ 명시 엔드포인트도 스크래치 밖이면 연결 **전에** 거부한다 — 고정 포트 TCP 와 밖의 소켓 경로."""
    for cls in _harnesses():
        bb = cls()
        try:
            async with _FakeLive() as live:
                outside = [
                    "tcp:127.0.0.1:%d" % live.port,              # 고정 포트 = 라이브 포트와 구분 불가
                    os.path.join(live.state, "default.sock"),    # 스크래치 밖 소켓 경로
                ]
                for ep in outside:
                    bb.endpoint = ep
                    try:
                        c = await bb.connect()
                    except BlackboxError:
                        continue
                    except (OSError, ConnectionError):
                        raise AssertionError("%s: 가드 없이 연결을 시도했다: %s" % (cls.__name__, ep))
                    c.close()
                    raise AssertionError("%s: 스크래치 밖 엔드포인트에 연결했다: %s" % (cls.__name__, ep))
                await _settle()
                assert live.hits == 0, "%s: 가짜 라이브에 %d 번 닿았다" % (cls.__name__, live.hits)
        finally:
            bb.cleanup()


async def test_connect_raw_refuses_endpoints_outside_scratch():
    """⑶ hello 를 만들지 않는 `CmdServer.connect_raw`(핸드셰이크·단발 요청 시험용)도 같은 가드를
    지난다 — 기본 엔드포인트(이 프로세스 환경의 홈을 보지 않는다)와 스크래치 밖 명시 엔드포인트 둘 다."""
    from blackbox_cmd import CmdServer
    bb = CmdServer()
    try:
        async with _FakeLive() as live:
            bb.endpoint = bb._assert_isolated()
            try:
                c = await bb.connect_raw({"t": "list"})
            except (OSError, ConnectionError, BlackboxError):
                c = None
            if c is not None:
                c.close()
            for ep in ("tcp:127.0.0.1:%d" % live.port, os.path.join(live.state, "default.sock")):
                try:
                    c2 = await bb.connect_raw({"t": "list"}, endpoint=ep)
                except BlackboxError:
                    continue
                except (OSError, ConnectionError):
                    raise AssertionError("connect_raw: 가드 없이 연결을 시도했다: %s" % ep)
                c2.close()
                raise AssertionError("connect_raw: 스크래치 밖 엔드포인트에 연결했다: %s" % ep)
            await _settle()
            assert live.hits == 0, "connect_raw 가 가짜 라이브에 %d 번 닿았다" % live.hits
            assert c is None, "connect_raw: 스크래치에 서버가 없는데 연결이 섰다: %s" % bb.endpoint
    finally:
        bb.cleanup()


async def test_start_refuses_when_state_would_land_outside_scratch():
    """⑶ `start()` 는 상태가 스크래치 밖에 쓰일 환경이면 CLI 를 **부르기 전에** 멈춘다.
    (`_cli` 를 갈아 끼워 둬서 가드가 없어도 실제 서버는 안 뜬다 — 반증이 안전하다.)"""
    bb = BlackboxServer()
    other = tempfile.mkdtemp(prefix="pbb-other-")
    calls = []
    bb._cli = lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", "")
    try:
        bb.env["PYTMUX_HOME"] = other
        try:
            await bb.start()
        except BlackboxError:
            pass
        else:
            raise AssertionError("스크래치 밖 상태 디렉터리로 start() 가 진행했다")
        assert calls == [], "격리 실패인데 CLI 를 불렀다: %r" % calls
    finally:
        bb.cleanup()
        shutil.rmtree(other, ignore_errors=True)


def test_alive_asks_without_killing():
    """⑵ «살아 있나» 가 그 프로세스에 신호를 쏘지 않고 바르게 답한다(Windows 의 `os.kill(pid, 0)` 은
    `CTRL_C_EVENT` 발사이고, 끝난 프로세스에도 예외 없이 지나가 «살아 있다» 로 답한다 — 실측)."""
    p = _spawn_sleeper()
    try:
        assert BlackboxServer._alive([p.pid]) == [p.pid], "산 프로세스를 죽었다고 봤다"
        time.sleep(0.5)
        assert p.poll() is None, "살아 있는지 물었더니 죽었다(rc=%r)" % p.returncode
    finally:
        p.kill()
        p.wait(10)
    assert BlackboxServer._alive([p.pid]) == [], "끝난 프로세스를 살아 있다고 봤다"


def test_cmd_alive_does_not_take_a_slow_tasklist_for_death():
    """⑵ pytmux-839 ③: `CmdServer.alive` 는 정확한 답(`_exact_alive` = `proc.spawned_alive`)을
    먼저 쓰고, 모를 때만 `qa/env._alive` 로 물러선다. 폴백을 «죽었다» 로 고정해 «부하로
    tasklist 가 5초 시한을 넘긴» 상자를 흉내 낸다 — 종전에는 그때 `kill_hard` 가 산 서버를 쏘지 않고 0 을 돌려줬다."""
    import blackbox_cmd
    from blackbox_cmd import CmdServer
    bb = CmdServer()
    p = _spawn_sleeper()
    try:
        with harness.patched(blackbox_cmd, _qa_alive=lambda pid: False):
            assert CmdServer.alive(p.pid) is True, "느린 폴백의 «죽었다» 를 믿었다"
            # 호출부: kill_hard 가 그 판정으로 실제로 쏜다(신원 확인은 이 시험의 대상이 아니다 —
            # 그 장치는 `test_stop_does_not_shoot_a_pid_that_is_not_ours` 가 잰다).
            os.makedirs(bb.state_dir, exist_ok=True)
            with open(bb.pidfile(bb.endpoint_named("default")), "w", encoding="ascii") as f:
                f.write(str(p.pid))
            with harness.patched(blackbox_cmd._HomeSlot, _still_ours=lambda self, pid, kind: True):
                assert bb.kill_hard(bb.endpoint_named("default")) == p.pid, "산 서버를 쏘지 않았다"
        p.wait(15)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(10)
        bb.cleanup()
    # 끝난 프로세스는 폴백이 «살아 있다» 라 해도 정확한 답(죽음)을 쓴다.
    with harness.patched(blackbox_cmd, _qa_alive=lambda pid: True):
        assert CmdServer.alive(p.pid) is False, "끝난 프로세스를 살아 있다고 봤다"
    # 정확한 답을 모르면(None) 종전 판정 그대로.
    with harness.patched(blackbox_cmd, _exact_alive=lambda pid: None):
        with harness.patched(blackbox_cmd, _qa_alive=lambda pid: True):
            assert CmdServer.alive(12345) is True
        with harness.patched(blackbox_cmd, _qa_alive=lambda pid: False):
            assert CmdServer.alive(12345) is False
    assert CmdServer.alive(0) is False and CmdServer.alive(None) is False


def test_stop_does_not_shoot_a_pid_that_is_not_ours():
    """⑵ pid 파일에 적힌 번호라도 이 홈의 프로세스가 아니면(재사용된 번호) 쏘지 않는다."""
    bb = BlackboxServer()
    p = _spawn_sleeper()
    try:
        os.makedirs(bb.state_dir, exist_ok=True)
        with open(os.path.join(bb.state_dir, "default.server.pid"), "w", encoding="ascii") as f:
            f.write(str(p.pid))
        bb._cli = lambda *a, **k: None          # 실제 kill-server 는 부르지 않는다
        left = bb.stop()
        assert p.poll() is None, "신원을 확인하지 않고 남의 pid 를 쐈다"
        assert left == [p.pid], "남은 pid 를 보고하지 않았다: %r" % left
    finally:
        p.kill()
        p.wait(10)
        bb.cleanup()


async def test_blackbox_server_runs_on_this_platform():
    """⑴ `blackbox_server` 가 이 플랫폼(Windows 포함)에서 실제로 서고, 스크래치 서버에 붙고,
    끝나면 홈과 pid 를 남기지 않는다."""
    try:
        async with blackbox_server() as bb:
            c = await bb.connect()
            got = await c.wait_for(lambda m: m.get("t") == "layout", 20)
            assert got, "attach 후 layout 이 안 왔다: %r" % [m.get("t") for m in c.seen]
            pid = bb.published_pid()
            assert pid and bb.alive(pid), "스크래치에 게시된 서버 pid 가 없다"
            assert blackbox._inside(bb.state_dir, bb.home)
            home = bb.home
    except SkipTest as e:
        raise AssertionError("blackbox_server 가 이 플랫폼에서 건너뛰었다: %s" % e)
    assert not BlackboxServer._alive([pid]), "정리 뒤에도 서버 pid %d 가 살아 있다" % pid
    assert not os.path.exists(os.path.join(home, "state")), "스크래치 홈이 남았다: %s" % home

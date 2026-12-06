"""PTY 를 닫으면 루프 selector 에 그 fd 의 키가 **남지 않아야** 한다(pytmux-776).

닫힌 fd 의 키가 asyncio selector 맵에 남으면, 커널(kqueue/epoll)은 close 와 함께 등록을
지웠는데 asyncio 는 그것을 모른다. 같은 루프에서 다음에 그 번호를 받은 소켓의
`add_reader` 는 events 가 같으니 **콜백만 갈아 끼우고 커널에는 등록하지 않는다** — 그 소켓은
데이터가 와 있어도 영원히 못 읽는다. 실측: 서버는 1ms 안에 답을 썼는데 같은 루프의 클라가
5초 타임아웃(`test_issue_pane_context`). 등록을 남긴 쪽은 하네스 `cleanup` 이었고
(kill → close, `stop_reader` 없음), 토큰 동기화가 sqlite 연결을 닫아 fd 번호가 바뀌자
그 낡은 번호가 다음 소켓에 걸렸다.

⛔ 여기서 재는 것은 「키가 없나」만이 아니라 **그 번호를 받은 소켓이 실제로 읽히나**다.
"""
import asyncio
import os
import socket
import sys

import harness
from run import skip

from pytmuxlib import pty_backend


def _key(loop, fd):
    try:
        return loop._selector.get_key(fd)
    except (KeyError, ValueError):
        return None


async def _reads_on_reused_fd(loop, fd):
    """`fd` 번호를 다시 받은 소켓이 같은 루프에서 읽히는가. 번호를 못 받으면 None."""
    pairs = []
    try:
        for _ in range(64):            # 가장 낮은 빈 번호부터 배정된다 — 보통 첫 판에 맞는다
            a, b = socket.socketpair()
            pairs.append((a, b))
            if a.fileno() == fd or b.fileno() == fd:
                break
        else:
            return None
        a, b = pairs[-1]
        if b.fileno() == fd:
            a, b = b, a
        a.setblocking(False)
        got = loop.create_future()
        loop.add_reader(a.fileno(), lambda: got.done() or got.set_result(a.recv(16)))
        try:
            b.send(b"ping")
            try:
                return await asyncio.wait_for(got, 2.0) == b"ping"
            except asyncio.TimeoutError:
                return False
        finally:
            loop.remove_reader(a.fileno())
    finally:
        for a, b in pairs:
            a.close()
            b.close()


async def test_closing_a_unix_pty_drops_its_reader_from_the_loop():
    if pty_backend.IS_WINDOWS:
        skip("POSIX PTY 전용 — Windows 리더는 스레드라 selector 를 안 쓴다")
        return
    loop = asyncio.get_running_loop()
    pty = pty_backend.spawn([sys.executable, "-c", "import time; time.sleep(30)"],
                            cols=80, rows=24, cwd=os.getcwd(), env=dict(os.environ))
    try:
        fd = pty.fileno()
        pty.start_reader(loop, lambda _d: None, lambda: None)
        assert _key(loop, fd) is not None, "리더가 안 걸렸다 — 시험이 재는 것이 없다"
        pty.kill()
        pty.close()                    # stop_reader 를 **안** 부른다 — 하네스가 그랬다
        assert _key(loop, fd) is None, "닫힌 PTY fd 의 키가 루프 selector 에 남았다"
        assert await _reads_on_reused_fd(loop, fd) is not False, \
            "닫힌 PTY 의 번호를 받은 소켓이 같은 루프에서 못 읽는다"
    finally:
        pty.close()
        pty.reap(block=True)


async def test_harness_teardown_leaves_no_stale_pty_key_for_the_next_socket():
    if pty_backend.IS_WINDOWS:
        skip("POSIX PTY 전용 — Windows 리더는 스레드라 selector 를 안 쓴다")
        return
    loop = asyncio.get_running_loop()
    async with harness.running_server() as (srv, _, _):
        pane = srv.ensure_default_session(80, 24).active_window.active_pane
        assert await harness.wait_for(lambda: pane.pty is not None)
        fd = pane.pty.fileno()
        assert _key(loop, fd) is not None, "패널 리더가 안 걸렸다 — 시험이 재는 것이 없다"
    assert _key(loop, fd) is None, "teardown 뒤 닫힌 패널 PTY fd 의 키가 루프에 남았다"
    ok = await _reads_on_reused_fd(loop, fd)
    assert ok is not False, "teardown 이 닫은 PTY 의 번호를 받은 소켓이 같은 루프에서 못 읽는다"

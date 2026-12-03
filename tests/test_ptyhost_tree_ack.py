"""pytmux-727 갈래 1·4 — host 능력 목록(caps) · 패널별 tree 지원 · tree_closed 확인 · 재연결 재전송."""
import asyncio
import os
import shutil
import tempfile

from harness import wait_for
from pytmuxlib import ptyhost, pty_backend, ptyhostclient
from pytmuxlib import ptyhostproto as proto
from pytmuxlib.ptyhostclient import PtyHostClient


async def _start_host():
    d = tempfile.mkdtemp(prefix="pytmux-tree-")
    endpoint = os.path.join(d, "host.sock")
    host = ptyhost.PtyHost()
    task = asyncio.ensure_future(host.serve(endpoint))
    await wait_for(lambda: os.path.exists(endpoint), timeout=3.0, step=0.01)
    return host, task, endpoint, d


async def _stop(host, task, d, *clients):
    for c in clients:
        await c.close()
    if host._server is not None:
        host._server.close()
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    for pid in list(host.panes):
        host._close_pane(pid)
    shutil.rmtree(d, ignore_errors=True)


async def test_old_host_without_caps_is_not_tree_capable():
    """옛 host 흉내: caps 를 안 보내고 spawned 에 tree 도 없다 → tree_capable False."""
    if pty_backend.IS_WINDOWS:
        return
    d = tempfile.mkdtemp(prefix="pytmux-tree-old-")
    endpoint = os.path.join(d, "old.sock")

    async def handle(r, w):
        w.write(proto.encode_json({"op": "hello"}))
        await w.drain()
        while True:
            f = await proto.read_frame(r)
            if f is None:
                break
            if f[0] == "json" and f[1].get("op") == "spawn":
                w.write(proto.encode_json({"op": "spawned", "pane": f[1]["pane"], "pid": 7}))
                await w.drain()
        w.close()

    srv = await asyncio.start_unix_server(handle, endpoint)
    os.chmod(endpoint, 0o600)
    client = PtyHostClient()
    try:
        await client.connect(endpoint)
        proc = client.make_pane(1, 80, 24)
        client.spawn(1, ["/bin/sh"], 80, 24)
        await wait_for(lambda: proc.pid > 0, timeout=3.0, step=0.02)
        assert proc.tree_capable() is False
        assert "tree" not in client.host_caps
    finally:
        await client.close()
        srv.close()
        shutil.rmtree(d, ignore_errors=True)


async def test_new_host_announces_tree_and_pane_support():
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    client = PtyHostClient()
    try:
        await client.connect(endpoint)
        await wait_for(lambda: "tree" in client.host_caps, timeout=3.0, step=0.02)
        # 패널의 pty 가 tree 를 지원한다고 답하게 한다(pty_backend 쪽 구현과 무관하게 재기 위함).
        host._pty_tree_capable = lambda pty: True
        proc = client.make_pane(1, 80, 24)
        client.spawn(1, ["/bin/sh", "-c", "sleep 30"], 80, 24)
        await wait_for(lambda: proc.pid > 0, timeout=3.0, step=0.02)
        assert proc.tree_capable() is True
        # 지원 안 하는 패널은 False
        host._pty_tree_capable = lambda pty: False
        proc2 = client.make_pane(2, 80, 24)
        client.spawn(2, ["/bin/sh", "-c", "sleep 30"], 80, 24)
        await wait_for(lambda: proc2.pid > 0, timeout=3.0, step=0.02)
        assert proc2.tree_capable() is False
    finally:
        await _stop(host, task, d, client)


async def test_tree_closed_clears_unconfirmed_and_fires_callback():
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    client = PtyHostClient()
    got = []
    try:
        await client.connect(endpoint)
        client.on_tree_closed = lambda pane, ok: got.append((pane, ok))
        proc = client.make_pane(3, 80, 24)
        client.spawn(3, ["/bin/sh", "-c", "sleep 30"], 80, 24)
        await wait_for(lambda: proc.pid > 0, timeout=3.0, step=0.02)
        proc.kill_tree()
        assert 3 in client.unconfirmed_tree()
        await wait_for(lambda: not client.unconfirmed_tree(), timeout=4.0, step=0.02)
        assert got and got[0][0] == 3
        assert got[0][1] in (True, False, None)
        assert 3 not in host.panes
    finally:
        await _stop(host, task, d, client)


async def test_unconfirmed_tree_is_resent_after_reconnect():
    """링크가 끊긴 사이의 tree 요청은 유실된다 — 재연결 때 다시 보내고, 패널이 이미
    없으면 host 가 ok=None 으로 답해 집합이 빈다."""
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    c1 = PtyHostClient()
    c2 = PtyHostClient()
    got = []
    try:
        await c1.connect(endpoint)
        await c1.close()                       # 링크 단절(writer 없음 → 보내도 유실)
        c1.tree_requested(5)
        assert c1.unconfirmed_tree() == {5}
        c2.on_tree_closed = lambda pane, ok: got.append((pane, ok))
        await c2.connect(endpoint)             # 재연결 → 재전송
        await wait_for(lambda: not c2.unconfirmed_tree(), timeout=4.0, step=0.02)
        assert got == [(5, None)], got
    finally:
        await _stop(host, task, d, c1, c2)


def test_tree_ok_falls_back_to_pty_tree_result():
    # Windows 닫기 Future 는 None 을 돌려준다 — ok 는 pty.tree_result 에서 와야 한다.
    import concurrent.futures
    from types import SimpleNamespace
    from pytmuxlib.ptyhost import PtyHost
    f = concurrent.futures.Future()
    f.set_result(None)
    assert PtyHost._tree_ok(f, SimpleNamespace(tree_result=False)) is False
    assert PtyHost._tree_ok(f, SimpleNamespace(tree_result=True)) is True
    assert PtyHost._tree_ok(f, SimpleNamespace()) is None
    g = concurrent.futures.Future()
    g.set_result(True)
    assert PtyHost._tree_ok(g, SimpleNamespace(tree_result=False)) is True

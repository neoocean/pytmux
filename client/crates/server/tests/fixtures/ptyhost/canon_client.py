"""정본 파이썬 클라로 Rust 호스트를 부린다(`tests/ptyhost_live.rs` 가 부른다).

    python canon_client.py <저장소> <포트파일 또는 소켓> <토큰파일>

앞 연결에서 셸을 띄우고 끊은 뒤, 새 연결로 목록과 끊긴 사이의 출력을 받는다. 결과를 JSON 한 줄로 찍는다.
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, sys.argv[1])
from pytmuxlib import ptyhostclient  # noqa: E402

WINDOWS = os.name == "nt"
SHELL = ["cmd.exe", "/d"] if WINDOWS else ["/bin/sh"]


def endpoint():
    if not WINDOWS:
        return sys.argv[2]
    with open(sys.argv[2], encoding="ascii") as f:
        return "tcp:127.0.0.1:" + f.read().strip()


async def until(cond, what, timeout=40.0):
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise SystemExit("시한 초과: " + what)


async def connect():
    with open(sys.argv[3], encoding="ascii") as f:
        token = f.read().strip()
    c = ptyhostclient.PtyHostClient(asyncio.get_running_loop())
    await c.connect(endpoint(), token=token)
    return c


async def main():
    out = {}
    got = bytearray()
    eof = asyncio.Event()

    c = await connect()
    pane = c.make_pane(5, 100, 30)
    c.spawn(5, SHELL, 100, 30, cwd=None, env=dict(os.environ))
    pane.start_reader(c.loop, got.extend, eof.set)
    await until(lambda: pane.pid > 0, "spawned")
    out["pid"] = pane.pid
    out["tree"] = pane.tree_capable()
    pane.write(b"echo ONE-^O^K\r" if WINDOWS else b"echo ONE-\"O\"K\n")
    await until(lambda: b"ONE-OK" in got, "첫 출력")
    acks = []
    c._resize_ack[5] = acks.append
    pane.set_winsize(31, 101, switch=9)
    await until(lambda: acks == [9], "resize_ack")
    pane.write(b"ping -n 4 127.0.0.1 >nul & echo GAP-^O^K\r" if WINDOWS
               else b"sleep 3; echo GAP-\"O\"K\n")
    await asyncio.sleep(0.5)
    await c.close()
    assert b"GAP-OK" not in got
    await asyncio.sleep(5)

    got.clear()
    c = await connect()
    pane = c.make_pane(5, 101, 31)
    pane.start_reader(c.loop, got.extend, eof.set)
    out["panes"] = await c.list_panes()
    await until(lambda: b"GAP-OK" in got, "끊긴 사이의 출력")
    pane.write(b"echo TWO-^O^K\r" if WINDOWS else b"echo TWO-\"O\"K\n")
    await until(lambda: b"TWO-OK" in got, "다시 붙은 뒤의 출력")
    pane.write(b"exit 3\r" if WINDOWS else b"exit 3\n")
    await asyncio.wait_for(eof.wait(), 40)
    out["status"] = pane.reap()
    out["shutdown"] = await c.shutdown_host_and_wait()
    print(json.dumps(out))


asyncio.run(main())

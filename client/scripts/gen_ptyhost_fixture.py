#!/usr/bin/env python3
"""Rust pty-host(`crates/server/src/ptyhost`)의 픽스처 — 정본을 직접 불러 답을 뽑는다(pytmux-1038).

- `to_host`   : 정본 `PtyHostClient` 가 실제로 쓴 프레임.
- `to_server` : 정본 `PtyHost` 가 가짜 PTY 를 부리며 실제로 쓴 프레임.
- `frames`    : 받는 쪽이 푸는 규칙(깨진 프레임 포함).
- `reconnect` : 정본 `_reconnect_host` 를 가짜 시계로 돌린 백오프.
- 상태 파일 이름, 환경 변수 읽기, 상수.

프로세스도 소켓도 안 만든다. OS 분기는 갈아 끼우므로 어느 상자에서 돌려도 같은 파일이 나온다.

    python3 scripts/gen_ptyhost_fixture.py [--pytmux ..] [--out <경로>]
"""

import argparse
import asyncio
import json
import os
import sys
import types

OUT = os.path.join("crates", "server", "tests", "fixtures", "ptyhost", "ptyhost_canon.json")
SERVER_PID = 4242


class Wire:
    """쓴 바이트만 모으는 StreamWriter 대역."""

    def __init__(self):
        self.raw = b""

    def write(self, data):
        self.raw += data

    async def drain(self):
        pass

    def close(self):
        pass

    def take(self):
        raw, self.raw = self.raw, b""
        return raw


async def read_all(proto, raw, **kw):
    r = asyncio.StreamReader()
    r.feed_data(raw)
    r.feed_eof()
    out = []
    while True:
        f = await proto.read_frame(r, **kw)
        if f is None:
            return out
        out.append({"json": f[1]} if f[0] == "json" else {"pane": f[1], "data": f[2].hex()})


async def to_host_cases(proto, ptyhostclient):
    c = ptyhostclient.PtyHostClient(asyncio.get_running_loop())
    c.writer = Wire()
    calls = [
        ("spawn", lambda: c.spawn(7, ["bash", "-l", "한글 \"q\""], 80, 24, cwd="/tmp/한",
                                  env={"A": "1", "ㄱ": "나"})),
        ("spawn_bare", lambda: c.spawn(1, ["cmd.exe"], 120, 30)),
        ("input", lambda: c.send_input(7, b"ls\r\x00\xff")),
        ("input_top_id", lambda: c.send_input(0xFFFFFFFF, b"")),
        ("resize", lambda: c.resize(7, 100, 40)),
        ("resize_px", lambda: c.resize(7, 100, 40, pixels=(1000, 800))),
        ("resize_switch", lambda: c.resize(7, 100, 40, switch=3)),
        ("pause", lambda: c.pause(7)),
        ("resume", lambda: c.resume(7)),
        ("terminate", lambda: c.signal(7, "terminate")),
        ("kill", lambda: c.signal(7, "kill")),
        ("tree", lambda: c.tree_requested(7)),
        ("close", lambda: c.close_pane(7)),
        ("shutdown", c.shutdown_host),
    ]
    out = []
    for name, call in calls:
        call()
        raw = c.writer.take()
        out.append({"name": name, "hex": raw.hex(), "frames": await read_all(proto, raw)})
    # 메서드 없이 그 자리에서 짓는 것들(connect · keepalive · ptyhostmgr 의 단발 연결).
    for msg in [
        {"op": "auth", "token": "ab" * 32}, {"op": "owner", "pid": SERVER_PID}, {"op": "list"},
        {"op": "ping"}, {"op": "probe"}, {"op": "shutdown-if-orphan", "owner": SERVER_PID},
        {"op": "shutdown-if-orphan", "owner": None},
    ]:
        raw = proto.encode_json(msg)
        out.append({"name": msg["op"], "hex": raw.hex(), "frames": await read_all(proto, raw)})
    return out


class FakePty:
    def __init__(self, pid, tree, fwdq):
        self.pid, self._tree, self.forwards_queries = pid, tree, fwdq

    def tree_capable(self):
        return self._tree

    def start_reader(self, loop, on_data, on_eof):
        self.on_data, self.on_eof = on_data, on_eof

    def stop_reader(self):
        pass

    def set_winsize(self, rows, cols, pixels=None):
        return True

    def kill_tree(self):
        return True

    def terminate(self):
        pass

    def close(self):
        pass

    def reap(self, *, block=False):
        return 0xC000013A


async def to_server_cases(proto, ptyhost):
    """가짜 PTY 로 정본 호스트를 부려, 쓴 프레임을 차례대로 담는다."""
    host = ptyhost.PtyHost(asyncio.get_running_loop())
    host._stop = asyncio.Event()
    w = host._writer = Wire()
    out = []
    made = {}

    async def settle():
        for _ in range(200):
            await asyncio.sleep(0.005)
            if not host._spawn_tasks:
                return

    def spawn(argv, **kw):
        if argv[0] == "missing":
            raise OSError("no such program")
        made[argv[0]] = FakePty(1000 + len(made), "tree" in argv, "fwdq" in argv)
        return made[argv[0]]

    async def step(name, *msgs):
        for m in msgs:
            await host._on_control(m, w)
        await settle()
        raw = w.take()
        out.append({"name": name, "hex": raw.hex(), "frames": await read_all(proto, raw)})

    old = ptyhost.pty_backend.spawn, ptyhost.pty_backend.IS_WINDOWS, ptyhost.proc.is_alive
    old_err, sys.stderr = sys.stderr, open(os.devnull, "w", encoding="utf-8")
    ptyhost.pty_backend.spawn = spawn
    ptyhost.pty_backend.IS_WINDOWS = False
    ptyhost.proc.is_alive = lambda pid: False
    try:
        await step("owner", {"op": "owner", "pid": 11})
        await step("spawned_plain", {"op": "spawn", "pane": 1, "argv": ["a"], "cols": 80, "rows": 24})
        await step("spawned_flags", {"op": "spawn", "pane": 2, "argv": ["b", "tree", "fwdq"]})
        await step("spawned_again", {"op": "spawn", "pane": 1, "argv": ["zz"]})
        await step("spawn_failed", {"op": "spawn", "pane": 3, "argv": ["missing"]})
        await step("resize_ack", {"op": "resize", "pane": 1, "cols": 90, "rows": 30, "switch": 5})
        await step("list_first_owner", {"op": "list"})
        await step("owner_changed", {"op": "owner", "pid": 12})
        host._spawn_dims[9] = (70, 20)
        await step("list", {"op": "list"})
        host._spawn_dims.clear()
        made["a"].on_data(b"\x1b[31mhi\xff")
        await step("output")
        await step("tree_unknown", {"op": "signal", "pane": 77, "how": "tree"})
        await step("tree_true", {"op": "signal", "pane": 2, "how": "tree"})
        made["a"].on_eof()
        await asyncio.sleep(0.2)
        await step("exit")
        await step("tree_after_exit", {"op": "signal", "pane": 1, "how": "tree"})
        await step("ping", {"op": "ping"})
        await host._shutdown_if_orphan({"owner": 1}, w)
        await step("shutdown_reply")
    finally:
        sys.stderr.close()
        sys.stderr = old_err
        (ptyhost.pty_backend.spawn, ptyhost.pty_backend.IS_WINDOWS, ptyhost.proc.is_alive) = old
    for name, msg in [("hello", {"op": "hello"}), ("shutdown_supported", {"op": "shutdown_supported"})]:
        raw = proto.encode_json(msg)
        out.append({"name": name, "hex": raw.hex(), "frames": await read_all(proto, raw)})
    return out


async def frame_cases(proto):
    pong = proto.encode_json({"op": "pong"})
    raws = {
        "two": pong + proto.encode_data(3, b"x"),
        "zero_length": b"\0\0\0\0" + pong,
        "too_long": (proto.MAX_FRAME + 1).to_bytes(4, "big") + b"J{}",
        "unknown_type": b"\0\0\0\x01X" + pong,
        "short_data": b"\0\0\0\x04D\0\0\0",
        "empty_data": proto.encode_data(5, b""),
        "not_an_object": b"\0\0\0\x03J[]",
        "bad_json": b"\0\0\0\x03J{x",
        "bad_utf8": b"\0\0\0\x03J\xff\xff",
        "cut_short": pong[:-1],
        "good_then_cut": pong + b"\0\0",
        "empty_object": b"\0\0\0\x03J{}",
        "surrogate_pair": proto.encode_json({"a": "\U0001f600"}),
    }
    return [{"name": k, "hex": v.hex(), "frames": await read_all(proto, v)} for k, v in raws.items()]


async def reconnect_cases(serverio, ptyhostmgr):
    """끊길 때마다 (붙어 있던 시간, 클라가 있나) → 쉰 시간 · 경쟁 로그 · 물러섬."""
    runs = [
        [(0.1, True)] * 10,
        [(0.1, False)] * 9,
        [(9.0, False), (0.1, False), (4.9, False), (5.0, False), (1.0, False)],
        [(0.1, True)] * 8 + [(6.0, True), (0.1, True), (0.1, False)],
    ]
    out = []
    for run in runs:
        clock = [1000.0]
        slept, logs, down = [], [], []
        loop = types.SimpleNamespace(time=lambda: clock[0], call_soon=lambda f: down.append(f))
        srv = types.SimpleNamespace(
            loop=loop, running=True, clients=[], sock_path="x", shutdown=None, _pty_host=None,
            _host_last_connect_ts=0.0, _host_reconnect_burst=0,
            _on_host_lost=None, _on_host_tree_closed=None,
            _log_error=lambda tag, *a: logs.append(tag))

        async def fake_sleep(d):
            slept.append(d)
            clock[0] += d

        async def fake_ensure(_loop, _path):
            return types.SimpleNamespace()

        old = serverio.asyncio, ptyhostmgr.ensure_connected
        serverio.asyncio = types.SimpleNamespace(sleep=fake_sleep)
        ptyhostmgr.ensure_connected = fake_ensure
        steps = []
        try:
            srv._host_last_connect_ts = clock[0]
            for up, clients in run:
                clock[0] += up
                srv.clients = [1] if clients else []
                slept.clear(), logs.clear(), down.clear()
                await serverio_reconnect(serverio)(srv)
                steps.append({"up": up, "clients": clients, "delay": slept[0] if slept else 0.0,
                              "storm": "ptyhost_reconnect_storm" in logs, "step_down": bool(down)})
        finally:
            serverio.asyncio, ptyhostmgr.ensure_connected = old
        out.append(steps)
    return out


def serverio_reconnect(serverio):
    for obj in vars(serverio).values():
        if isinstance(obj, type) and "_reconnect_host" in vars(obj):
            return vars(obj)["_reconnect_host"]
    sys.exit("정본에서 _reconnect_host 를 못 찾았다")


def env_cases(ptyhost, ptyhostmgr):
    def with_env(name, value, fn):
        old = os.environ.pop(name, None)
        try:
            if value is not None:
                os.environ[name] = value
            return fn()
        finally:
            os.environ.pop(name, None)
            if old is not None:
                os.environ[name] = old

    numbers = [None, "", " 2.5 ", "0", "-3", "x", "90"]
    enabled = []
    old = ptyhostmgr.pty_backend.IS_WINDOWS
    try:
        for win in (True, False):
            ptyhostmgr.pty_backend.IS_WINDOWS = win
            for v in [None, "", "0", " OFF", "no", "False", "1", "on", "YES", "true", "wat"]:
                enabled.append({"raw": v, "windows": win,
                                "out": with_env("PYTMUX_PTY_HOST", v, ptyhostmgr.host_enabled)})
    finally:
        ptyhostmgr.pty_backend.IS_WINDOWS = old
    return {
        "grace": [{"raw": v, "out": with_env("PYTMUX_PTYHOST_GRACE", v, ptyhost.orphan_grace)}
                  for v in numbers],
        "budget": [{"raw": v,
                    "out": with_env("PYTMUX_PTY_HOST_BUDGET", v, ptyhostmgr._connect_budget)}
                   for v in numbers],
        "enabled": enabled,
    }


def file_names(ptyhostmgr):
    """엔드포인트의 상태 파일 앞부분에 붙는 접미사."""
    base = "BASE"
    old = ptyhostmgr.ipc.state_base, ptyhostmgr.pty_backend.IS_WINDOWS
    ptyhostmgr.ipc.state_base = lambda p: base
    ptyhostmgr.pty_backend.IS_WINDOWS = False
    try:
        return {
            "port": ptyhostmgr.host_portfile("x")[len(base):],
            "pid": ptyhostmgr.host_pidfile("x")[len(base):],
            "token": ptyhostmgr.host_tokenfile("x")[len(base):],
            "sock": ptyhostmgr.listen_endpoint("x")[len(base):],
            "spawnlock": ptyhostmgr._spawn_lockfile("x")[len(base):],
            "stderr": ptyhostmgr.host_stderrfile("x")[len(base):],
        }
    finally:
        ptyhostmgr.ipc.state_base, ptyhostmgr.pty_backend.IS_WINDOWS = old


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    if not os.path.isdir(root):
        sys.exit(f"pytmux 저장소를 못 찾았다: {root}")
    sys.path.insert(0, root)
    from pytmuxlib import ptyhost, ptyhostclient, ptyhostmgr, ptyhostproto, serverio

    # 픽스처에 이 프로세스의 pid 가 들어가지 않는다 — 정본은 `owner` 만 connect() 에서 짓는다.
    payload = {
        "_comment": "python3 scripts/gen_ptyhost_fixture.py 로 생성. 출처 = pytmuxlib 의 ptyhost ·"
                    " ptyhostproto · ptyhostclient · ptyhostmgr · serverio.",
        "constants": {
            "version": ptyhostproto.PROTO_VERSION,
            "max_frame": ptyhostproto.MAX_FRAME,
            "pending_max": ptyhost._PENDING_MAX,
            "max_preauth": ptyhost._MAX_PREAUTH_CONNS,
            "orphan_grace": ptyhost._ORPHAN_GRACE_DEFAULT,
            "connect_budget": ptyhostmgr._CONNECT_BUDGET_DEFAULT,
            "spawn_lock_ttl": ptyhostmgr._SPAWN_LOCK_TTL,
            "reconnect_stable": serverio.HOST_RECONNECT_STABLE_SEC,
            "reconnect_base": serverio.HOST_RECONNECT_BACKOFF_BASE,
            "reconnect_cap": serverio.HOST_RECONNECT_BACKOFF_CAP,
            "reconnect_max_burst": serverio.HOST_RECONNECT_MAX_BURST,
        },
        "files": file_names(ptyhostmgr),
        "env": env_cases(ptyhost, ptyhostmgr),
        "to_host": asyncio.run(to_host_cases(ptyhostproto, ptyhostclient)),
        "to_server": asyncio.run(to_server_cases(ptyhostproto, ptyhost)),
        "frames": asyncio.run(frame_cases(ptyhostproto)),
        "reconnect": asyncio.run(reconnect_cases(serverio, ptyhostmgr)),
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1)
        fp.write("\n")
    print(f"{args.out} — 표 {len(payload) - 1}개")


if __name__ == "__main__":
    main()

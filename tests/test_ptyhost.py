"""PTY host 데몬 테스트(옵션 C P1/P2) — 백엔드 중립이라 POSIX 에서 전 기능 검증.

host↔서버 프로토콜·spawn·스트리밍·입력 에코·list·**재연결 갭 출력 flush**·exit 프레임을
실제 `pytmuxlib.ptyhost.PtyHost` + 셸로 검증한다. Windows 의 ConPTY primitive 는 이미 라이브
검증(Phase 0 스파이크)이므로 여기선 OS 독립 기계만 본다 → Windows 에선 스킵."""
import asyncio
import contextlib
import os
import tempfile

from harness import wait_for   # 폴링 규약(고정 sleep 금지)
from pytmuxlib import ptyhost, ptyhostproto as proto
from pytmuxlib import pty_backend


async def _start_host():
    d = tempfile.mkdtemp(prefix="pytmux-ptyhost-")
    endpoint = os.path.join(d, "host.sock")
    host = ptyhost.PtyHost()
    task = asyncio.ensure_future(host.serve(endpoint))
    for _ in range(100):                 # 소켓이 뜰 때까지 대기
        if os.path.exists(endpoint):
            break
        await asyncio.sleep(0.01)
    return host, task, endpoint, d


async def _stop_host(host, task, endpoint, d):
    if host._server is not None:
        host._server.close()
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    for pid in list(host.panes):
        host._close_pane(pid)
    import shutil
    shutil.rmtree(d, ignore_errors=True)


async def _connect(endpoint):
    reader, writer = await asyncio.open_unix_connection(endpoint)
    # hello 수신 확인
    f = await asyncio.wait_for(proto.read_frame(reader), 2.0)
    assert f and f[0] == "json" and f[1]["op"] == "hello", f
    return reader, writer


async def _read_until(reader, pane_id, needle: bytes, timeout=4.0):
    """pane_id 의 'D' 데이터를 needle 이 보일 때까지 모은다(다른 op 는 수집해 반환)."""
    buf = bytearray()
    others = []
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        f = await asyncio.wait_for(proto.read_frame(reader),
                                   max(0.05, deadline - loop.time()))
        if f is None:
            break
        if f[0] == "data" and f[1] == pane_id:
            buf += f[2]
            if needle in buf:
                return bytes(buf), others
        elif f[0] == "json":
            others.append(f[1])
    return bytes(buf), others


class _SlowFakePty:
    """만드는 데 시간이 걸리는 가짜 PTY — 루프가 막히는지 재는 용도(pytmux-136)."""

    SPAWN_SECONDS = 0.4

    def __init__(self):
        import time
        time.sleep(self.SPAWN_SECONDS)     # ConPTY 생성이 느린 것을 흉내낸다
        self.pid = 4242
        self.closed = False

    def start_reader(self, loop, on_data, on_eof):
        pass

    def stop_reader(self):
        pass

    def close(self):
        self.closed = True

    def reap(self, *, block=False):
        return None


async def test_spawn_does_not_block_the_event_loop():
    """패널을 만드는 동안에도 **이벤트 루프가 돈다**(pytmux-136).

    ★ 이게 없어서 새 패널 하나를 여는 값을 **열려 있는 모든 패널이 함께** 치렀다.
    실측(2026-08-04 · Windows): `spawn` op 처리가 0.138s→1.659s, 그 1.5초 동안 host 는
    어떤 프레임도 안 읽고 안 썼다 — 그 순간 전 세션의 입출력이 멎는다. [[pytmux-134]]
    의 경합도 이 창이 열어 준 것이었다.

    재는 방법: 만드는 데 시간이 걸리는 가짜 PTY 를 물리고, 그 사이 **루프가 콜백을
    몇 번 돌리는지** 센다. 동기로 돌면 0 이다(루프 자체가 멈추므로).
    OS 를 안 탄다 — 느린 것은 백엔드가 아니라 우리가 심은 가짜다.

    ⚠ 재는 자에 **고정 대기를 안 쓴다**(폴링 규약). `call_soon` 사슬은 "루프가 도는가"를
    시간이 아니라 **사건 수**로 재므로 느린 러너에서도 안 흔들린다.
    """
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()           # serve 밖이라 직접 세운다(종료 판정에 쓰인다)
    loop = asyncio.get_event_loop()
    ticks = 0
    beating = True

    def _beat():
        nonlocal ticks
        if not beating:
            return
        ticks += 1
        loop.call_soon(_beat)              # 루프가 살아 있는 한 계속 이어진다

    loop.call_soon(_beat)
    try:
        with patched(pty_backend, spawn=lambda *a, **k: _SlowFakePty()):
            await host._spawn({"pane": 1, "argv": ["/bin/sh"], "cols": 80, "rows": 24})
    finally:
        beating = False

    assert 1 in host.panes, "패널이 안 세워졌다"
    # 동기로 돌면 정확히 0 이다(루프가 멈추므로 사슬이 한 번도 안 이어진다).
    assert ticks >= 3, (
        f"패널을 만드는 동안 루프가 멎었다(콜백 {ticks}회) — 그 시간만큼 "
        "**열려 있는 모든 패널의 입출력이 함께 멈춘다**")


async def test_spawn_in_flight_does_not_survive_a_shutdown():
    """만드는 중에 `shutdown` 이 오면 그 패널은 **등록되지 않고 스스로 닫힌다**(pytmux-136).

    비동기로 바꾸면서 새로 생긴 창이다: 예전엔 spawn 이 한 호흡에 끝나 이런 사이가
    없었다. 등록해 버리면 이미 지나간 정리 루프가 그 패널을 못 봐서 **자식이 고아로
    남는다** — 이 슬라이스가 없애려던 것과 같은 부류를 새로 만드는 셈이다.
    """
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    made = []

    def _make(*a, **k):
        pty = _SlowFakePty()
        made.append(pty)
        return pty

    with patched(pty_backend, spawn=_make):
        task = asyncio.ensure_future(
            host._spawn({"pane": 7, "argv": ["/bin/sh"], "cols": 80, "rows": 24}))
        # 고정 대기가 아니라 **예약이 실제로 잡힐 때까지** 기다린다(폴링 규약).
        await wait_for(lambda: 7 in host._spawning, timeout=4.0, step=0.01)
        host._stop.set()                   # = shutdown op 가 세우는 그 표식
        await task

    assert 7 not in host.panes, "내려가는 중인데 패널을 등록했다 — 자식이 고아로 남는다"
    assert made and made[0].closed, "등록도 안 하고 닫지도 않았다 — PTY 가 통째로 샌다"


async def test_spawn_drops_corrupt_argv_without_touching_backend():
    """손상 `argv` 는 **백엔드를 건드리기 전에** 드롭한다(레드팀 2026-07-31).

    종전 `list(msg.get("argv") or [])` 는 문자열을 받으면 `list("not-a-list")` =
    글자별 리스트로 펼쳐 **실제 spawn** 으로 이어졌다. 그 spawn 은 루프에서 동기로
    돌아, Windows 실측에서 인증 후 그 한 프레임이 host 를 **응답 정지**시켰다
    (프로세스는 생존 · ping 무응답 → host 가 모든 패널 셸 I/O 를 들고 있으므로 세션
    전체 정지). 문서화된 손상-프레임 드롭 계약이 `list(str)` 성공 때문에 못 걸렀다.
    (그 "루프에서 동기로" 는 pytmux-136 에서 executor 로 내려갔다 — **검증은 여전히
    루프에서** 하므로 이 테스트가 재는 계약은 그대로다.)

    `pty_backend.spawn` 을 폭탄으로 갈아 끼워 **호출 자체가 없음**을 단언한다 —
    소켓·셸이 필요 없는 순수 경로라 OS 무관으로 돈다(Windows 도 실행)."""
    from harness import patched
    host = ptyhost.PtyHost()

    def _boom(*a, **k):
        raise AssertionError("손상 argv 로 backend spawn 이 호출됐다")

    with patched(pty_backend, spawn=_boom):
        for bad in ("not-a-list", {"a": 1}, 5, ["ok", 7], [None], []):
            await host._spawn({"pane": 9, "argv": bad})
            assert host.panes == {}, (bad, host.panes)
        await host._spawn({"pane": 9})    # argv 부재 = 종전대로 무동작
        assert host.panes == {}


# ---- pytmux-718: spawn 이 연결 리더를 붙잡지 않는다 ----------------------------------

class _GatedFakePty:
    """문(gate)이 열릴 때까지 생성이 끝나지 않는 가짜 PTY — 받은 쓰기·크기를 기록한다.

    ⚠ 대기는 **작업 스레드**에서 한다(executor). 시험의 루프는 그동안 돌아야 한다."""

    def __init__(self, gate, log, pid=5151):
        if gate is not None:
            assert gate.wait(10), "시험 문이 안 열렸다"
        self.pid = pid
        self.log = log
        self.closed = False

    def start_reader(self, loop, on_data, on_eof):
        pass

    def stop_reader(self):
        pass

    def write(self, data):
        self.log.append(("w", bytes(data)))

    def set_winsize(self, rows, cols):
        self.log.append(("r", rows, cols))

    def close(self):
        self.closed = True

    def reap(self, *, block=False):
        return None


class _FakeWriter:
    """서버 쪽 연결 대역 — 보낸 바이트를 모은다."""

    def __init__(self):
        self.buf = bytearray()

    def write(self, raw):
        self.buf += raw

    async def drain(self):
        pass

    def close(self):
        pass


def _spawn_msg(pane):
    return {"op": "spawn", "pane": pane, "argv": ["/bin/sh"], "cols": 80, "rows": 24}


async def test_a_spawn_does_not_hold_up_other_panes_input():
    """패널을 만드는 동안 **다른 패널의 입력이 곧장 들어간다**(pytmux-718).

    종전 `_on_control` 은 spawn op 에서 생성(Windows ConPTY ~1.5초)이 끝나기를 기다렸다 —
    연결 리더가 거기 서 있어 **같은 연결의 다른 패널 입력·ping 이 전부 뒤에 섰다**.
    """
    import threading
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    host._writer = _FakeWriter()
    gate = threading.Event()
    other_log = []
    host.panes[2] = ptyhost._PaneEntry(2, _GatedFakePty(None, other_log), 80, 24, 2)
    try:
        with patched(pty_backend, spawn=lambda *a, **k: _GatedFakePty(gate, [])):
            # 생성이 문에 막혀 있어도 op 처리는 곧장 돌아와야 한다.
            await asyncio.wait_for(host._on_control(_spawn_msg(1), host._writer), 1.0)
            host._on_data_frame(2, b"hi")
            assert other_log == [("w", b"hi")], (
                "새 패널을 만드는 동안 다른 패널 입력이 막혔다 — "
                "그 시간만큼 열린 패널이 모두 멎는다")
            assert 1 not in host.panes            # 아직 만드는 중이다(문이 닫혀 있다)
            gate.set()
            await wait_for(lambda: 1 in host.panes, timeout=4.0, step=0.01)
    finally:
        gate.set()


async def test_frames_for_a_pane_being_made_arrive_after_it_in_order():
    """만드는 중인 패널에 온 입력·크기는 **버려지지 않고 순서대로** 들어간다(pytmux-718).

    리더를 풀면 그 패널의 첫 입력이 등록보다 먼저 온다 — `_on_input` 은 없는 패널의
    입력을 조용히 버리므로, 대기열이 없으면 사용자가 친 첫 글자가 사라진다."""
    import threading
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    host._writer = _FakeWriter()
    gate = threading.Event()
    log = []
    try:
        with patched(pty_backend, spawn=lambda *a, **k: _GatedFakePty(gate, log)):
            await host._on_control(_spawn_msg(1), host._writer)
            host._on_data_frame(1, b"A")
            await host._on_control({"op": "resize", "pane": 1, "cols": 90, "rows": 30},
                                   host._writer)
            host._on_data_frame(1, b"B")
            await host._on_control({"op": "resize", "pane": 1, "cols": 100, "rows": 40},
                                   host._writer)
            gate.set()
            await wait_for(lambda: 1 in host.panes and not host._spawn_tasks,
                           timeout=4.0, step=0.01)
    finally:
        gate.set()
    assert log == [("w", b"A"), ("r", 30, 90), ("w", b"B"), ("r", 40, 100)], log
    assert (host.panes[1].cols, host.panes[1].rows) == (100, 40)
    spawned = proto.encode_json({"op": "spawned", "pane": 1, "pid": 5151})
    assert spawned in host._writer.buf, "spawned 회신이 없다"


async def test_a_pane_closed_while_being_made_is_not_left_behind():
    """만드는 중에 `close` 가 오면 다 만든 뒤 **바로 닫힌다**(pytmux-718)."""
    import threading
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    host._writer = _FakeWriter()
    gate = threading.Event()
    made = []

    def _make(*a, **k):
        pty = _GatedFakePty(gate, [])
        made.append(pty)
        return pty

    try:
        with patched(pty_backend, spawn=_make):
            await host._on_control(_spawn_msg(3), host._writer)
            await host._on_control({"op": "close", "pane": 3}, host._writer)
            gate.set()
            await wait_for(lambda: not host._spawn_tasks, timeout=4.0, step=0.01)
    finally:
        gate.set()
    assert 3 not in host.panes, "닫으라고 했는데 패널이 남았다"
    assert made and made[0].closed, "만든 PTY 를 안 닫았다 — 자식이 샌다"


async def test_a_failed_spawn_reports_exit_for_that_pane_only():
    """생성이 실패하면 **그 패널에만** `exit` 를 보낸다(pytmux-718).

    종전에는 그 예외가 연결 루프까지 올라가 연결이 통째로 끊겼다(모든 패널이 재연결)."""
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    host._writer = _FakeWriter()

    def _boom(*a, **k):
        raise OSError("CreatePseudoConsole 실패 흉내")

    import io
    import sys as _sys
    with patched(pty_backend, spawn=_boom), patched(_sys, stderr=io.StringIO()):
        await host._on_control(_spawn_msg(4), host._writer)
        host._on_data_frame(4, b"lost")       # 실패할 패널에 온 입력 — 조용히 버린다
        await wait_for(lambda: not host._spawn_tasks, timeout=4.0, step=0.01)
    assert 4 not in host.panes and 4 not in host._spawn_queue
    exit_frame = proto.encode_json({"op": "exit", "pane": 4, "status": None})
    assert exit_frame in host._writer.buf, "실패를 서버에 안 알렸다 — 패널이 빈 채로 남는다"
    spawned = proto.encode_json({"op": "spawned", "pane": 4, "pid": -1})
    assert spawned not in host._writer.buf, "실패한 패널에 spawned 를 보냈다"


async def test_list_reports_a_pane_while_it_is_being_made():
    """만드는 중인 패널도 list 에 살아 있는 패널로 보인다(pytmux-718)."""
    import threading
    from harness import patched
    host = ptyhost.PtyHost()
    host._stop = asyncio.Event()
    writer = host._writer = _FakeWriter()
    gate = threading.Event()

    with patched(pty_backend, spawn=lambda *a, **k: _GatedFakePty(gate, [])):
        try:
            await asyncio.wait_for(host._on_control(_spawn_msg(5), writer), 4.0)
            await host._on_control({"op": "list"}, writer)
            reader = asyncio.StreamReader()
            reader.feed_data(writer.buf)
            reader.feed_eof()
            frame = await proto.read_frame(reader)
            assert frame and frame[0] == "json" and frame[1]["op"] == "list_reply", frame
            assert frame[1]["panes"] == [
                {"pane": 5, "pid": -1, "cols": 80, "rows": 24, "alive": True}
            ], frame
        finally:
            gate.set()
            try:
                assert await wait_for(lambda: not host._spawn_tasks, timeout=4.0, step=0.01)
            finally:
                host._close_pane(5)


async def test_serve_shutdown_closes_a_pane_while_it_is_being_made():
    """serve 종료가 만들던 PTY 를 기다려 닫고 등록된 패널도 걷는다(pytmux-718)."""
    import threading
    from harness import patched
    host = ptyhost.PtyHost()
    gate = threading.Event()
    started = threading.Event()
    made = []

    def _make(*a, **k):
        if made:
            started.set()
        pty = _GatedFakePty(gate if made else None, [])
        made.append(pty)
        return pty

    writer = None
    with patched(pty_backend, spawn=_make):
        task = asyncio.create_task(host.serve("tcp:127.0.0.1:0"))
        try:
            assert await wait_for(lambda: host._server is not None or task.done())
            if task.done():
                await task
            port = host._server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), 4.0)
            hello = await asyncio.wait_for(proto.read_frame(reader), 4.0)
            assert hello == ("json", {"op": "hello"}), hello
            await proto.write_frame(writer, proto.encode_json(_spawn_msg(6)))
            spawned = await asyncio.wait_for(proto.read_frame(reader), 4.0)
            assert spawned == ("json", {"op": "spawned", "pane": 6, "pid": 5151}), spawned
            await proto.write_frame(writer, proto.encode_json(_spawn_msg(7)))
            assert await wait_for(started.is_set), "만드는 중인 PTY 가 없다"
            host._stop.set()
            # 리스너와 워치독을 걷는 동안에도 생성은 문에 막아 둔다.
            assert await wait_for(lambda: host._watchdog is None)
            gate.set()
            await asyncio.wait_for(task, 8.0)
            assert len(made) == 2 and made[1].closed, "만드는 중이던 PTY 를 안 닫았다"
            assert not host.panes and made[0].closed, "등록된 패널을 안 닫았다"
        finally:
            gate.set()
            if writer is not None:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await wait_for(lambda: not host._spawn_tasks)
            for pane in list(host.panes):
                host._close_pane(pane)


async def test_ptyhost_spawn_and_stream():
    if pty_backend.IS_WINDOWS:
        return                            # ConPTY 는 Phase 0 스파이크로 검증
    host, task, endpoint, d = await _start_host()
    try:
        reader, writer = await _connect(endpoint)
        await proto.write_frame(writer, proto.encode_json({
            "op": "spawn", "pane": 1, "cols": 80, "rows": 24,
            "argv": ["/bin/sh", "-c", "echo STREAM_MARKER_42; sleep 0.2"]}))
        buf, others = await _read_until(reader, 1, b"STREAM_MARKER_42")
        assert b"STREAM_MARKER_42" in buf, buf
        assert any(o.get("op") == "spawned" and o.get("pane") == 1
                   for o in others), others
        writer.close()
    finally:
        await _stop_host(host, task, endpoint, d)


async def test_ptyhost_write_echo():
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    try:
        reader, writer = await _connect(endpoint)
        await proto.write_frame(writer, proto.encode_json({
            "op": "spawn", "pane": 7, "cols": 80, "rows": 24,
            "argv": ["/bin/cat"]}))       # cat = 입력을 그대로 에코
        await asyncio.sleep(0.2)
        await proto.write_frame(writer, proto.encode_data(7, b"PING_ECHO\n"))
        buf, _ = await _read_until(reader, 7, b"PING_ECHO")
        assert b"PING_ECHO" in buf, buf
        writer.close()
    finally:
        await _stop_host(host, task, endpoint, d)


async def test_ptyhost_list_reports_pane():
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    try:
        reader, writer = await _connect(endpoint)
        await proto.write_frame(writer, proto.encode_json({
            "op": "spawn", "pane": 3, "cols": 100, "rows": 30,
            "argv": ["/bin/cat"]}))
        await asyncio.sleep(0.2)
        await proto.write_frame(writer, proto.encode_json({"op": "list"}))
        # list_reply 가 올 때까지 프레임 수집
        reply = None
        for _ in range(50):
            f = await asyncio.wait_for(proto.read_frame(reader), 2.0)
            if f and f[0] == "json" and f[1].get("op") == "list_reply":
                reply = f[1]
                break
        assert reply is not None, "list_reply 미수신"
        panes = {p["pane"]: p for p in reply["panes"]}
        assert 3 in panes and panes[3]["alive"] and panes[3]["cols"] == 100, reply
        writer.close()
    finally:
        await _stop_host(host, task, endpoint, d)


async def test_ptyhost_reconnect_replays_pending():
    """★핵심: 서버(클라) 끊김 동안 자식이 낸 출력을 host 가 버퍼링했다가 재연결 시
    flush 한다 = 재시작 갭 출력 무손실. 옵션 C 세션유지 재시작의 토대."""
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    try:
        reader, writer = await _connect(endpoint)
        # 끊긴 뒤(0.4s 후) 출력이 나오고, 패널은 계속 살아 있도록(실제 세션 셸처럼)
        # 뒤에 sleep 을 붙인다 — 갭 중 자식이 종료하는 경우는 P6(장애처리) 범위.
        await proto.write_frame(writer, proto.encode_json({
            "op": "spawn", "pane": 5, "cols": 80, "rows": 24,
            "argv": ["/bin/sh", "-c", "sleep 0.4; echo GAP_OUTPUT_99; sleep 5"]}))
        await asyncio.sleep(0.1)
        writer.close()                    # 서버 '재시작' 모사 — host 는 생존
        await asyncio.sleep(0.5)          # 이 사이 자식이 GAP_OUTPUT_99 출력 → pending
        # 새 서버가 재연결
        reader2, writer2 = await _connect(endpoint)
        buf, _ = await _read_until(reader2, 5, b"GAP_OUTPUT_99")
        assert b"GAP_OUTPUT_99" in buf, ("재연결 후 갭 출력 flush 실패", buf)
        writer2.close()
    finally:
        await _stop_host(host, task, endpoint, d)


async def test_ptyhost_exit_frame_on_child_exit():
    if pty_backend.IS_WINDOWS:
        return
    host, task, endpoint, d = await _start_host()
    try:
        reader, writer = await _connect(endpoint)
        await proto.write_frame(writer, proto.encode_json({
            "op": "spawn", "pane": 9, "cols": 80, "rows": 24,
            "argv": ["/bin/sh", "-c", "echo BYE; exit 0"]}))
        got_exit = False
        for _ in range(80):
            f = await asyncio.wait_for(proto.read_frame(reader), 2.0)
            if f is None:
                break
            if f[0] == "json" and f[1].get("op") == "exit" and f[1].get("pane") == 9:
                got_exit = True
                break
        assert got_exit, "자식 종료 후 exit 프레임 미수신"
        assert 9 not in host.panes, "종료 패널이 host 에서 정리 안 됨"
        writer.close()
    finally:
        await _stop_host(host, task, endpoint, d)


async def test_read_loop_isolates_callback_exception():
    """H2: 한 패널 데이터 콜백이 던져도 PtyHostClient._read_loop 가 끊기지 않고 이후
    프레임을 계속 처리한다. 종전엔 콜백 예외가 루프를 break → _handle_lost 로 host 는
    멀쩡한데 전 패널이 끊긴 것으로 오인(+무로깅)하던 증폭. 진짜 단절(read_frame→None)
    에서만 _handle_lost 가 1회 호출된다."""
    from pytmuxlib import ptyhostclient
    cli = ptyhostclient.PtyHostClient()
    cli.reader = object()                    # read_frame 은 아래서 가로챔
    seen = []

    def _cb(data):
        seen.append(data)
        if len(seen) == 1:
            raise RuntimeError("콜백 버그(첫 프레임)")

    cli._cb[1] = (_cb, None)
    lost = []
    cli._on_lost = lambda: lost.append(True)
    frames = [("data", 1, b"A"), ("data", 1, b"B"), None]

    async def _fake_read_frame(_r):
        return frames.pop(0)

    orig = proto.read_frame
    proto.read_frame = _fake_read_frame
    try:
        await cli._read_loop()
    finally:
        proto.read_frame = orig
    assert seen == [b"A", b"B"], ("첫 콜백 예외 후에도 둘째 프레임 처리", seen)
    assert lost == [True], ("EOF(None)에서만 _handle_lost 1회", lost)


async def test_on_eof_offloads_blocking_reap():
    """M1: _on_eof 가 reap(block=True)를 이벤트 루프에서 직접 부르지 않고 executor 로
    오프로드한다 — 자식이 EOF 후 늦게 끝나도 루프가 안 막힌다. 느린 reap 가짜 pty 로
    _on_eof 가 즉시 반환(동기 블로킹 X)되고, 이후 비동기로 exit 처리(alive=False·
    exit 프레임·패널 정리)가 완료됨을 확인."""
    import threading
    import types
    host = ptyhost.PtyHost()
    reap_started = threading.Event()
    reap_release = threading.Event()
    sink = []

    class _SlowPty:
        def reap(self, block=False):
            reap_started.set()
            reap_release.wait(2)
            return 7

        def stop_reader(self):
            pass

        def close(self):
            pass

    class _W:
        def write(self, b):
            sink.append(b)

    host._writer = _W()
    pe = types.SimpleNamespace(pty=_SlowPty(), alive=True, exit_status=None)
    host.panes[1] = pe
    host._on_eof(1)                            # 태스크만 생성 — 동기 블로킹 X
    assert pe.alive is True, "reap 전 — _on_eof 가 동기로 막지 않음"
    for _ in range(100):                      # executor reap 시작까지 양보(루프 비차단)
        if reap_started.is_set():
            break
        await asyncio.sleep(0.01)
    assert reap_started.is_set(), "reap 이 executor 에서 시작(루프 비차단)"
    reap_release.set()                        # 자식 종료
    await wait_for(lambda: 1 not in host.panes, timeout=3.0, step=0.01)
    assert pe.alive is False and pe.exit_status == 7, "비동기 exit 처리 완료"
    assert 1 not in host.panes, "패널 정리됨"
    assert any(b"exit" in bytes(x) for x in sink), "exit 프레임 송신"


async def test_keepalive_declares_idle_host_lost():
    """M2: ptyhostclient keepalive 가 idle(프레임 무수신)이 _IDLE_TIMEOUT 을 넘으면
    연결을 끊긴 것으로 간주해 reader 에 EOF 를 넣어 read 루프를 깨운다(half-open
    좀비/웨지의 영구 hang 방지). 건강한 host 는 pong 으로 _last_recv 를 갱신해 안 끊김."""
    import time
    from pytmuxlib import ptyhostclient as P
    cli = P.PtyHostClient()
    cli.reader = asyncio.StreamReader()
    closed = []

    class _W:
        def close(self):
            closed.append(True)

    cli.writer = _W()
    cli._last_recv = time.monotonic() - 100.0      # 오래 전 = idle
    orig = (P._PING_INTERVAL, P._IDLE_TIMEOUT)
    P._PING_INTERVAL, P._IDLE_TIMEOUT = 0.02, 0.01
    try:
        await asyncio.wait_for(cli._keepalive_loop(), 2)
    finally:
        P._PING_INTERVAL, P._IDLE_TIMEOUT = orig
    assert cli.reader.at_eof(), "idle → reader EOF(read 루프 깨움)"
    assert closed == [True], "writer 닫힘"


async def test_ensure_connected_spawn_failure_short_circuits():
    """M7: host spawn 자체가 실패하면 _spawn_host 가 False 를 돌려, ensure_connected 가
    6초 폴링 없이 즉시 None(인프로세스 폴백)으로 빠진다(실패가 묵살되지 않음)."""
    import time as _t
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    loop = asyncio.get_running_loop()
    d = tempfile.mkdtemp(prefix="pytmux-mgr-")
    sock = os.path.join(d, "x.sock")

    def _boom(_argv, **_kw):
        raise OSError("spawn fail (test)")

    orig = _proc.spawn_detached
    _proc.spawn_detached = _boom
    try:
        assert ptyhostmgr._spawn_host(sock) is False, "spawn 실패→False"
        t0 = _t.monotonic()
        client = await ptyhostmgr.ensure_connected(loop, sock)
        dt = _t.monotonic() - t0
    finally:
        _proc.spawn_detached = orig
    assert client is None
    assert dt < 3.0, ("6초 폴링 회피(spawn 실패 즉시 폴백)", dt)


async def test_prespawn_dedup_and_gating():
    """레버 H: prespawn_host 가 (1) host 모드 OFF 면 no-op, (2) 이미 떠 있는 host(소켓/
    portfile 존재)면 skip, (3) 처음이면 딱 한 번 spawn 하고, 뒤이은 _spawn_host 는
    **중복 spawn 하지 않는다**(host 하나만 뜨게 보장)."""
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    d = tempfile.mkdtemp(prefix="pytmux-prespawn-")
    sock = os.path.join(d, "x.sock")

    calls = []
    orig_spawn = _proc.spawn_detached
    _proc.spawn_detached = lambda argv, **kw: calls.append(argv) or 4242
    orig_env = os.environ.get("PYTMUX_PTY_HOST")
    saved_spawned = set(ptyhostmgr._spawned_hosts)
    ptyhostmgr._spawned_hosts.discard(sock)
    try:
        # (1) host 모드 OFF → no-op.
        os.environ["PYTMUX_PTY_HOST"] = "0"
        ptyhostmgr.prespawn_host(sock)
        assert calls == [], "host OFF 면 prespawn no-op"

        # (2) 이미 리스닝 중인 host → skip. 리스닝 여부 가늠은 OS 마다 다르다
        # (prespawn_host: Windows=portfile 존재·POSIX=소켓 경로 존재)이므로 그에 맞게
        # 마커를 만든다 — Windows 의 listen_endpoint 는 파일 경로가 아닌 `tcp:...` 라
        # open() 할 수 없다.
        os.environ["PYTMUX_PTY_HOST"] = "1"
        if pty_backend.IS_WINDOWS:
            marker = ptyhostmgr.host_portfile(sock)
            with open(marker, "w", encoding="utf-8") as f:
                f.write("4242")
        else:
            marker = ptyhostmgr.listen_endpoint(sock)   # <base>.ptyhost.sock
            open(marker, "w").close()
        ptyhostmgr.prespawn_host(sock)
        assert calls == [], "기존 host 존재 시 prespawn skip(재시작 host 보존·무중복)"
        os.unlink(marker)

        # (3) 처음 → 딱 한 번 spawn.
        ptyhostmgr.prespawn_host(sock)
        assert len(calls) == 1, ("첫 prespawn 은 1회 spawn", calls)
        assert sock in ptyhostmgr._spawned_hosts

        # 뒤이은 _spawn_host(ensure_connected 경로)는 중복 spawn 안 함.
        assert ptyhostmgr._spawn_host(sock) is True
        assert len(calls) == 1, ("prespawn 뒤 _spawn_host 는 no-op(무중복)", calls)
    finally:
        _proc.spawn_detached = orig_spawn
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(saved_spawned)
        if orig_env is None:
            os.environ.pop("PYTMUX_PTY_HOST", None)
        else:
            os.environ["PYTMUX_PTY_HOST"] = orig_env
        import shutil
        shutil.rmtree(d, ignore_errors=True)


async def test_ensure_connected_no_upfront_poll_delay():
    """레버 G: host 가 곧바로 접속 가능해지면 ensure_connected 가 **고정 100ms 선(先)sleep
    없이** 즉시 연결한다(종전 `await asyncio.sleep(0.1)` 이 첫 시도 앞에 있어 최소 100ms
    허비하던 것 제거). _try_connect 를 재연결 1회 실패→spawn 직후 성공으로 흉내내 계측."""
    import time as _t
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    loop = asyncio.get_running_loop()
    d = tempfile.mkdtemp(prefix="pytmux-mgr-g-")
    sock = os.path.join(d, "x.sock")

    n = {"c": 0}
    sentinel = object()

    async def _fake_try_connect(_loop, _sock, _timeout):
        n["c"] += 1
        # 1회차 = 재연결(기존 host 없음)→None, 2회차 = spawn 직후 첫 폴→성공.
        return None if n["c"] == 1 else sentinel

    orig_try = ptyhostmgr._try_connect
    orig_spawn = _proc.spawn_detached
    ptyhostmgr._try_connect = _fake_try_connect
    _proc.spawn_detached = lambda argv, **kw: 4242
    saved_spawned = set(ptyhostmgr._spawned_hosts)
    ptyhostmgr._spawned_hosts.discard(sock)
    try:
        t0 = _t.monotonic()
        client = await ptyhostmgr.ensure_connected(loop, sock)
        dt = _t.monotonic() - t0
    finally:
        ptyhostmgr._try_connect = orig_try
        _proc.spawn_detached = orig_spawn
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(saved_spawned)
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    assert client is sentinel, "spawn 직후 첫 폴에서 연결"
    assert n["c"] == 2, ("재연결 1 + 폴 1 = 2회 시도", n["c"])
    assert dt < 0.05, ("첫 폴 앞 고정 100ms sleep 제거(즉시 시도)", dt)


async def test_prespawn_guard_cleared_allows_respawn_after_host_loss():
    """레버 H 회귀 가드: prespawn 뒤 ensure_connected 가 연결에 성공하면 `_spawned_hosts`
    가드를 **해제**해, 뒤이어 host 가 죽어 _on_host_lost→ensure_connected 가 다시 불릴 때
    죽은 host 를 **새로 띄운다**(가드가 남으면 _spawn_host 가 no-op → 죽은 host 재기동
    불가 회귀). ①콜드스타트=1회 spawn(dedup) ②host-loss=재-spawn 을 함께 검증."""
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    loop = asyncio.get_running_loop()
    d = tempfile.mkdtemp(prefix="pytmux-mgr-h2-")
    sock = os.path.join(d, "x.sock")

    spawns = []
    calls = {"c": 0}
    sentinel = object()

    async def _fake_try_connect(_loop, _sock, _timeout):
        # 매 ensure_connected 는 (재연결 None → 폴 성공) 2회를 소비한다.
        calls["c"] += 1
        return None if calls["c"] % 2 == 1 else sentinel

    orig_try = ptyhostmgr._try_connect
    orig_spawn = _proc.spawn_detached
    orig_env = os.environ.get("PYTMUX_PTY_HOST")
    saved = set(ptyhostmgr._spawned_hosts)
    ptyhostmgr._spawned_hosts.discard(sock)
    ptyhostmgr._try_connect = _fake_try_connect
    _proc.spawn_detached = lambda argv, **kw: spawns.append(argv) or 1
    os.environ["PYTMUX_PTY_HOST"] = "1"
    try:
        # 콜드 스타트: prespawn(1회 spawn) → ensure_connected(재연결 실패→dedup→폴 성공).
        ptyhostmgr.prespawn_host(sock)
        assert len(spawns) == 1, ("prespawn 1회", spawns)
        c1 = await ptyhostmgr.ensure_connected(loop, sock)
        assert c1 is sentinel
        assert len(spawns) == 1, ("prespawn 뒤 중복 spawn 없음(dedup)", spawns)
        assert sock not in ptyhostmgr._spawned_hosts, "연결 성공 시 가드 해제"

        # host 죽음 → 재연결: 이번엔 가드가 없어 새 host 를 띄워야 한다.
        c2 = await ptyhostmgr.ensure_connected(loop, sock)
        assert c2 is sentinel
        assert len(spawns) == 2, ("host-loss 후 재-spawn(죽은 host 재기동)", spawns)
    finally:
        ptyhostmgr._try_connect = orig_try
        _proc.spawn_detached = orig_spawn
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(saved)
        if orig_env is None:
            os.environ.pop("PYTMUX_PTY_HOST", None)
        else:
            os.environ["PYTMUX_PTY_HOST"] = orig_env
        import shutil
        shutil.rmtree(d, ignore_errors=True)



def test_host_argv_imports_pytmuxlib_from_a_foreign_cwd():
    """pytmux-721: 서버를 저장소 밖(cwd=홈 등)에서 띄워도 host 명령줄이 pytmuxlib 을 찾는다.

    종전 `python -m pytmuxlib.ptyhost` 는 모듈 탐색을 cwd 에서 시작해 홈에서 띄운 서버의
    host 가 ModuleNotFoundError 로 곧장 죽었다(라이브 기동 전부가 in-process 로 떨어짐).
    host 의 `--help` 를 **저장소 밖 cwd** 에서 실제로 돌려 argparse 까지 닿는지 잰다."""
    import subprocess
    import sys
    from pytmuxlib import ptyhostmgr
    d = tempfile.mkdtemp(prefix="pytmux-721-")
    try:
        argv = ptyhostmgr.host_argv(os.path.join(d, "x.sock"))
        assert "-m" not in argv[:3], ("cwd 의존 -m 기동으로 돌아갔다", argv[:3])
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        r = subprocess.run(argv[:3] + ["--help"], cwd=d, env=env,
                           capture_output=True, encoding="utf-8", errors="replace",
                           timeout=60)   # 도움말에 한국어 — 로캘(cp949) 디코딩이면 stdout=None
        assert r.returncode == 0, ("저장소 밖 cwd 에서 host 가 못 떴다", r.stderr[-500:])
        assert "--endpoint" in r.stdout, r.stdout[-500:]
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_host_argv_keeps_cwd_and_env_untouched():
    """host 가 띄우는 셸이 물려받지 않게 — cwd·PYTHONPATH 를 바꾸지 않고 명령줄로만 해결한다."""
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    d = tempfile.mkdtemp(prefix="pytmux-721-")
    sock = os.path.join(d, "x.sock")
    seen = []
    orig = _proc.spawn_detached
    saved = set(ptyhostmgr._spawned_hosts)
    _proc.spawn_detached = lambda argv, **kw: seen.append((argv, kw)) or 4242
    try:
        ptyhostmgr._spawned_hosts.discard(sock)
        assert ptyhostmgr._spawn_host(sock) is True
    finally:
        _proc.spawn_detached = orig
        ptyhostmgr._release_spawn_lock(sock)
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(saved)
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    assert len(seen) == 1
    argv, kw = seen[0]
    assert kw.get("cwd") is None and kw.get("env") is None, kw
    assert kw.get("stderr_path") == ptyhostmgr.host_stderrfile(sock), kw


async def test_host_boot_death_reason_reaches_the_failure_line():
    """pytmux-721: host 가 부팅 중 죽으면 그 stderr 가 실패 사유에 실린다(종전엔 「portfile
    없음」 한 줄뿐이라 원인을 두 달 못 봤다)."""
    from pytmuxlib import proc as _proc
    from pytmuxlib import ptyhostmgr
    loop = asyncio.get_running_loop()
    d = tempfile.mkdtemp(prefix="pytmux-721-")
    sock = os.path.join(d, "x.sock")

    def _dies(argv, **kw):            # 진짜 host 처럼 stderr 에 사유를 남기고 죽는다
        with open(kw["stderr_path"], "w", encoding="utf-8") as f:
            f.write("Traceback (most recent call last):\n"
                    "ModuleNotFoundError: No module named 'pytmuxlib'\n")
        return 4242

    orig = _proc.spawn_detached
    orig_budget = os.environ.get("PYTMUX_PTY_HOST_BUDGET")
    saved = set(ptyhostmgr._spawned_hosts)
    _proc.spawn_detached = _dies
    os.environ["PYTMUX_PTY_HOST_BUDGET"] = "0.3"
    try:
        ptyhostmgr._spawned_hosts.discard(sock)
        client = await ptyhostmgr.ensure_connected(loop, sock)
        why = ptyhostmgr.last_failure(sock) or ""
    finally:
        _proc.spawn_detached = orig
        if orig_budget is None:
            os.environ.pop("PYTMUX_PTY_HOST_BUDGET", None)
        else:
            os.environ["PYTMUX_PTY_HOST_BUDGET"] = orig_budget
        ptyhostmgr._spawned_hosts.clear()
        ptyhostmgr._spawned_hosts.update(saved)
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    assert client is None
    assert "did not come up" in why, why
    assert "ModuleNotFoundError" in why, ("host stderr 가 사유에 안 실렸다", why)



async def test_serve_shutdown_bounds_wait_for_a_blocked_close():
    import threading
    from harness import patched

    host = ptyhost.PtyHost()
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocked_close():
        started.set()
        release.wait(8)
        finished.set()

    pty = _SlowFakePty()
    pty.close = blocked_close
    host.panes[1] = ptyhost._PaneEntry(1, pty, 80, 24, pty.pid)
    with patched(pty_backend, IS_WINDOWS=True, CLOSE_SETTLE_TIMEOUT=0.1):
        serving = asyncio.create_task(host.serve("tcp:127.0.0.1:0"))
        try:
            assert await wait_for(lambda: host._server is not None)
            host._stop.set()
            assert await wait_for(started.is_set, step=0.01)
            assert await wait_for(serving.done, timeout=2, step=0.01)
            await serving
            assert not finished.is_set()
        finally:
            release.set()
            host._stop.set()
            await asyncio.wait_for(serving, 5)
        assert await wait_for(finished.is_set, step=0.01)


async def test_closed_pane_does_not_report_eof_for_its_replacement():
    import threading
    from harness import patched

    host = ptyhost.PtyHost()
    host._writer = _FakeWriter()
    started = threading.Event()
    release = threading.Event()
    pty = _SlowFakePty()

    def reap(*, block=False):
        if block:
            started.set()
            assert release.wait(4)
        return 0

    pty.reap = reap
    host.panes[1] = ptyhost._PaneEntry(1, pty, 80, 24, pty.pid)
    replacement = ptyhost._PaneEntry(1, _SlowFakePty(), 80, 24, 5152)
    with patched(pty_backend, IS_WINDOWS=True):
        finishing = asyncio.create_task(host._finish_eof(1))
        try:
            assert await wait_for(started.is_set, step=0.01)
            host._close_pane(1)
            host.panes[1] = replacement
        finally:
            release.set()
            await asyncio.wait_for(finishing, 5)
            await pty_backend.settle_pty_closes(host.loop, host._closes)
    assert pty.closed
    assert host.panes[1] is replacement
    assert not host._writer.buf

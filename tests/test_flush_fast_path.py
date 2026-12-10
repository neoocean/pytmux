"""입력 빠른 길(pytmux-782 S2) — 키를 받은 패널의 에코는 다음 30Hz 틱을 기다리지 않는다.

틱을 1Hz 로 늦춰(`serverio.FLUSH_HZ`) 「틱이 아니라 킥으로 왔다」를 결정적으로 가른다:
직전 flush 직후에 출력을 먹이면 다음 틱은 ~1초 뒤라, 0.3초 안의 screen 은 킥뿐이다.
"""
import asyncio
import base64
import math
import time

import harness
from harness import server_only, teardown
from pytmuxlib import ipc, serverio
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg
from pytmuxlib.serverpty import BURST_RUN

FAST = 0.3     # 킥이면 이 안에 온다(틱은 ~1초 뒤)


async def _attach(srv, sock):
    reader, writer = await ipc.open_connection(sock)
    await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION,
                             "cols": 80, "rows": 24, "token": srv.auth_token})
    return reader, writer


async def _collect(reader, window):
    got = []
    end = time.monotonic() + window
    while True:
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            m = await asyncio.wait_for(read_msg(reader), max(0.01, left))
        except asyncio.TimeoutError:
            break
        if m is None:
            break
        got.append(m)
    return got


async def _settle(reader, quiet=1.3, limit=10.0):
    """attach 버스트와 셸 프롬프트가 잦아들 때까지 비운다(틱이 1초라 조용함도 길게 잰다)."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not await _collect(reader, quiet):
            return
    raise AssertionError("서버 출력이 잦아들지 않았다")


async def _just_after_tick(srv):
    """직전 flush 가 방금 끝난 순간으로 맞춘다 — 그러면 다음 틱은 ~1초 뒤다."""
    last = srv._last_flush_at
    await harness.wait_for(lambda: srv._last_flush_at != last, timeout=3.0, step=0.002)
    assert srv._last_flush_at != last, "틱이 안 돈다"


async def _until_pong(reader, limit=3.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        m = await asyncio.wait_for(read_msg(reader), max(0.01, end - time.monotonic()))
        if m is None:
            break
        if m.get("t") == "pong":
            return
    raise AssertionError("pong 이 안 왔다")


def _screens(msgs, pane):
    return [m for m in msgs
            if m.get("t") in ("screen", "screen-delta") and m.get("pane") == pane.id]


async def _setup():
    srv, task, sock = await server_only()
    sess = srv.ensure_default_session(80, 24)
    p = sess.active_window.active_pane
    reader, writer = await _attach(srv, sock)
    await _settle(reader)
    # 조용해진 뒤 실제로 오는 첫 청크는 간격이 BURST_IDLE 를 넘어 serverpty 가 버스트 장부를 0 으로
    # 되돌린다. 이 시험들은 `_ingest_slice` 를 바로 불러 그 도착 장부를 건너뛰므로 같은 상태를 손으로
    # 세운다 — 안 세우면 셸 시작 출력이 «빠른 청크 셋»으로 끝난 호스트(번들 OpenConsole 이 핸드셰이크에
    # 제때 답을 받은 경우 · pytmux-908)에서 패널이 버스트로 남아 킥 시험이 엉뚱하게 운다.
    p._burst_run = 0
    return srv, task, sock, p, reader, writer


async def test_echo_right_after_input_is_flushed_without_waiting_for_the_tick():
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            await _just_after_tick(srv)
            p._input_at = time.monotonic()
            srv._ingest_slice(p, b"echo")
            got = _screens(await _collect(reader, FAST), p)
            assert got, "키 직후 에코가 다음 틱(~1초)까지 묶였다 — 킥이 없다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_output_without_recent_input_waits_for_the_tick():
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            await _just_after_tick(srv)
            p._input_at = time.monotonic() - 5.0      # 창(ECHO_WINDOW) 밖
            srv._ingest_slice(p, b"spontaneous")
            assert not _screens(await _collect(reader, FAST), p), \
                "입력 없는 출력이 킥으로 나갔다 — 빠른 길은 에코에만"
            later = _screens(await _collect(reader, 1.2), p)
            assert later, "틱(하한 박자)이 그 출력을 안 보냈다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_input_frame_stamps_the_pane_and_mouse_does_not():
    """호출부 오라클: `input` 프레임이 실제로 패널에 창을 연다(마우스 리포트는 안 연다)."""
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            p.mouse_track = True
            p._mouse_on_seen = False
            before = p._input_at
            await write_msg(writer, {"t": "input", "pane": p.id, "mouse": True,
                                     "data": base64.b64encode(b"\x1b[<0;1;1M").decode()})
            # 서버는 한 연결의 메시지를 차례로 처리한다 — pong 이 오면 마우스는 이미 지났다.
            await write_msg(writer, {"t": "ping", "ts": 1})
            await _until_pong(reader)
            assert p._input_at == before, "마우스 리포트가 빠른 길 창을 열었다"
            await write_msg(writer, {"t": "input", "pane": p.id,
                                     "data": base64.b64encode(b"z").decode()})
            await harness.wait_for(lambda: p._input_at != before, timeout=2.0, step=0.01)
            assert p._input_at != before, "키 입력이 패널에 빠른 길 창을 안 열었다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_sync_frame_is_not_kicked_until_it_closes():
    """DEC 2026 프레임 도중의 에코는 킥하지 않고, ESU 가 온 슬라이스에서 당긴다."""
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            await _just_after_tick(srv)
            p._input_at = time.monotonic()
            srv._ingest_slice(p, b"\x1b[?2026h\x1b[Hhalf")
            assert not _screens(await _collect(reader, 0.15), p), \
                "동기화 프레임 도중에 반쪽 화면이 킥으로 나갔다"
            p._input_at = time.monotonic()
            srv._ingest_slice(p, b" done\x1b[?2026l")
            assert _screens(await _collect(reader, FAST), p), \
                "ESU 뒤 완성 프레임이 킥으로 안 나왔다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_bursting_pane_is_kicked_once_per_input_not_per_slice():
    """버스트(대량 출력) 중인 패널: 키 하나에 킥 한 번(pytmux-900) — 그 뒤 슬라이스는 안 당긴다.
    (종전에는 아예 안 당겨서 폭주하는 패널에 친 키가 다음 틱을 기다렸다.)"""
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            await _just_after_tick(srv)
            p._input_at = time.monotonic()
            p._burst_run = BURST_RUN
            srv._ingest_slice(p, b"flood")
            await _next_screen(reader, p)   # 못 오면 «킥 flush 의 screen 이 안 왔다» 로 운다
            # 같은 키의 에코 창(ECHO_WINDOW) 안에서 슬라이스를 더 먹인다 — 킥 직후라 다음 틱은 ~1초 뒤다.
            assert time.monotonic() - p._input_at < 0.1, "자극이 에코 창 밖으로 밀렸다"
            for _ in range(5):
                srv._ingest_slice(p, b"more flood")
            assert not _screens(await _collect(reader, FAST), p), \
                "같은 입력으로 슬라이스마다 킥을 걸었다 — 대량 출력 중 빈도가 올라간다"
            writer.close()
        finally:
            p._burst_run = 0
            await teardown(srv, task, sock)


async def test_kicks_are_spaced_by_the_minimum_gap():
    """1ms 간격 에코 20번 → flush 는 최소 간격(8ms)으로 묶여 몇 번뿐이다."""
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            await _just_after_tick(srv)
            # 간격은 perf_counter 로 잰다(pytmux-838): 3.13 미만 Windows 의 monotonic 은 ~15.6ms 눈금이라
            # 20번의 자극이 «0ms» 로 재져 상한이 실제보다 좁아진다.
            t0 = time.perf_counter()
            for i in range(20):
                p._input_at = time.monotonic()
                srv._ingest_slice(p, b"%d" % (i % 10))
                # 시간이 입력이다(1ms 간격 자극) — 폴링으로 바꿀 대기가 아니다(대기 규약 상한 1).
                await asyncio.sleep(0.001)
            span = time.perf_counter() - t0
            got = _screens(await _collect(reader, FAST), p)
            assert got, "킥이 하나도 안 나갔다"
            cap = int(span / 0.008) + 2      # 설계값 8ms(상수를 0 으로 되돌리는 뮤테이션도 잡게 고정)
            assert len(got) <= cap, \
                f"킥이 최소 간격을 안 지켰다: {span*1000:.0f}ms 에 {len(got)}프레임(상한 {cap})"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_kicks_are_spaced_even_on_a_coarse_loop_clock():
    """위 시험을 **3.13 미만 Windows 의 시계**에서 다시 잰다(pytmux-838).

    그 파이썬들의 `time.monotonic`(= 이벤트 루프 시계)은 GetTickCount64 라 눈금이 15.625ms 다.
    CI windows 3.11·3.12 에서 위 시험이 「15ms 에 10프레임(상한 3)」으로 붉었다 — 눈금 안에서는
    간격이 늘 0 으로 보이고, `call_later(8ms)` 는 루프가 다른 일로 깨는 순간 울린다(루프는
    시계 해상도 안의 타이머를 전부 「이미 됐다」로 친다). 그 시계를 흉내내 어느 상자에서나
    잰다 — `_kick_flush` 의 조기 울림 재무장(`fire` 의 `left > 0`)을 지우면 운다(뮤테이션 실측 ·
    `perf_counter` 를 monotonic 으로 되돌리는 것만으로는 이 시험이 못 가른다 — 재무장이 눈금
    단위로라도 간격을 지켜 주기 때문이다)."""
    tick = 0.015625
    real = time.monotonic
    loop = asyncio.get_running_loop()
    old_res = loop._clock_resolution
    loop._clock_resolution = tick
    try:
        with harness.patched(time, monotonic=lambda: math.floor(real() / tick) * tick):
            await test_kicks_are_spaced_by_the_minimum_gap()
    finally:
        loop._clock_resolution = old_res


class _FakeWinmm:
    def __init__(self):
        self.calls = []

    def timeBeginPeriod(self, ms):
        self.calls.append(("begin", ms))

    def timeEndPeriod(self, ms):
        self.calls.append(("end", ms))


async def test_flush_loop_raises_timer_resolution_while_it_runs():
    """호출부 오라클(pytmux-782 Windows 꼬리): flush 루프가 도는 동안 해상도를 1ms 로 올리고,
    내려갈 때 짝을 맞춰 되돌린다. winmm 을 가짜로 바꿔 어느 OS 에서나 잰다 — 루프의
    `_hires_timer(True)` 호출을 지우면 운다."""
    fake = _FakeWinmm()
    with harness.patched(serverio, _winmm=lambda: fake):
        srv, task, sock = await server_only()
        try:
            await harness.wait_for(lambda: fake.calls, timeout=3.0, step=0.01)
            assert fake.calls == [("begin", 1)], f"flush 루프가 해상도를 안 올렸다: {fake.calls}"
        finally:
            await teardown(srv, task, sock)
        await harness.wait_for(lambda: len(fake.calls) >= 2, timeout=3.0, step=0.01)
        assert fake.calls == [("begin", 1), ("end", 1)], \
            f"루프가 내려갈 때 해상도를 짝 맞춰 안 되돌렸다: {fake.calls}"


async def test_spaced_kick_fires_near_the_minimum_gap_not_the_os_timer_tick():
    """최소 간격으로 미룬 킥(`call_later(≤FAST_MIN_GAP)`)이 ~8ms 에 나간다.

    Windows 기본 타이머(~15.6ms)에서는 이것이 다음 눈금까지 밀렸다(2026-12-07 실측 —
    해상도를 안 올리면 두 프레임 사이가 ~15.6ms). 킥 하나를 보낸 **직후** 다시 먹여
    둘째 킥이 반드시 미뤄지는 길을 타게 하고, 두 screen 이 **도착한 간격**의 중앙값을
    잰다(소켓 도착은 IOCP 완료라 타이머 해상도와 무관하다). 7회 중앙값이라 부하 한두 번은
    견딘다. 다른 OS 에서는 원래 통과한다(타이머가 이미 정밀) — 이 시험의 이빨은 Windows 다."""
    with harness.patched(serverio, FLUSH_HZ=1):
        srv, task, sock, p, reader, writer = await _setup()
        try:
            gaps = []
            for _ in range(7):
                await _just_after_tick(srv)
                await asyncio.sleep(0.02)     # 첫 킥이 최소 간격 밖이게(곧장 나가게)
                p._input_at = time.monotonic()
                srv._ingest_slice(p, b"a")
                first = await _next_screen(reader, p)
                t1 = time.perf_counter()
                p._input_at = time.monotonic()
                srv._ingest_slice(p, b"b")    # 방금 flush → 이 킥은 최소 간격만큼 미뤄진다
                await _next_screen(reader, p)
                gaps.append((time.perf_counter() - t1) * 1000)
                assert first is not None
            gaps.sort()
            med = gaps[len(gaps) // 2]
            assert med < 12.5, (f"미룬 킥이 최소 간격(8ms)이 아니라 OS 타이머 눈금에 나갔다: "
                                f"중앙값 {med:.1f}ms · {[round(g, 1) for g in gaps]}")
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def _next_screen(reader, pane, limit=FAST):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            m = await asyncio.wait_for(read_msg(reader), max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m is None:
            break
        if m.get("t") in ("screen", "screen-delta") and m.get("pane") == pane.id:
            return m
    raise AssertionError("킥 flush 의 screen 이 안 왔다")

"""pytmux-898 — `debug-stats` 서버 절반의 단계별 시간·이벤트 루프 지연(`pytmuxlib/serverperf.py`).

시나리오 `pytmux/server-latency-throughput-scenario-2026-12-09` M0-b. 라이브 서버가 «어디에 시간을
쓰나»를 py-spy 없이 보이려고 서버가 단계마다 시간을 센다. 이 시험은 그 계측이 **실제 경로에서
움직이고, 실제로 회신되고, 실제로 판에 그려지는가**를 잰다.

되돌리면 실패해야 하는 오라클(호출부 — 값 만드는 함수만 재면 「호출 제거」 뮤테이션에 공허 통과한다):
  · `_ingest_slice` 의 feed 계측 · `_on_pane_data` 의 읽기 계측 · flush 의 render/serialize/scan/
    틱 본문 · `_screen_frame` 의 json · `_flush_to_client` 의 write · 틱의 루프 지연 중 하나라도
    지우면 → test_a_live_workload_moves_every_counter
  · `collect_stats` 가 `perf` 를 안 실으면 → 같은 시험(회신을 소켓으로 받는다)
  · 정본 판이 `perf` 줄을 안 그리면 → test_the_canon_panel_draws_the_perf_rows
  · 옛 서버(칸 없음)를 0 으로 그리면 → test_an_old_server_reads_not_measured
  · 계측이 비싸지면 → test_the_instrument_is_cheap_next_to_a_feed_slice
"""
import asyncio
import time

import harness
from harness import running_server
from pytmuxlib import clientdiag, i18n, ipc, serverdiag, serverperf
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg

# W2(color) 축소판 — 256색 · truecolor 를 섞은 줄. 시나리오 §5.1.
_LINE = ("".join(f"\x1b[38;5;{i % 256}m#" for i in range(60))
         + "".join(f"\x1b[38;2;{i};{255 - i};9m*" for i in range(0, 200, 10))
         + "\x1b[0m\r\n").encode()


async def _attach(srv, sock):
    reader, writer = await ipc.open_connection(sock)
    await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION,
                             "cols": 80, "rows": 24, "token": srv.auth_token})
    return reader, writer


async def _until(reader, pred, limit=6.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            m = await asyncio.wait_for(read_msg(reader), max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m is None:
            break
        if pred(m):
            return m
    return None


async def test_a_live_workload_moves_every_counter():
    """격리 서버에 W2 를 흘리고 붙은 클라가 `debug_stats` 를 물으면 회신의 `perf` 칸이 전부 움직였다."""
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        harness.hush_pane(pane)            # 진짜 셸의 배너가 섞이지 않게(바이트 수를 잰다)
        reader, writer = await _attach(srv, sock)
        drained = []
        pump = asyncio.ensure_future(harness.drain(reader, drained, timeout=30.0,
                                                   until=lambda s: False))
        try:
            fed = 0
            perf = srv._perf
            for _ in range(4):
                for _ in range(10):
                    srv._on_pane_data(pane, _LINE * 4)
                    fed += len(_LINE) * 4
                # 틱 하나가 돌 때까지 — 읽기 사이사이에 flush 가 끼게(고정 대기 대신 조건).
                ticks = perf.flush_tick.n
                await harness.wait_for(lambda: perf.flush_tick.n > ticks, timeout=4.0,
                                       step=0.005)
            await harness.wait_for(lambda: perf.flush_tick.n >= 3 and perf.write.n >= 1
                                   and perf.lag_n >= 3 and not pane.dirty
                                   and pane._feed_task is None, timeout=8.0)
        finally:
            pump.cancel()
        # 회신(소켓) — `collect_stats` 가 `perf` 를 싣는다(호출부).
        reader2, writer2 = await _attach(srv, sock)
        await write_msg(writer2, {"t": "cmd", "action": "debug_stats"})
        reply = await _until(reader2, lambda m: m.get("t") == "debug_stats")
        writer.close()
        writer2.close()
    assert reply is not None, "debug_stats 회신이 안 왔다"
    p = reply["stats"].get("perf")
    assert isinstance(p, dict), reply["stats"].keys()
    ph = p["phases"]
    assert ph["feed"]["n"] >= 1 and ph["feed"]["bytes"] >= fed, ph["feed"]
    assert ph["feed"]["p50_ms"] is not None and ph["feed"]["total_s"] > 0, ph["feed"]
    assert p["reads"] >= 40 and p["read_bytes"] >= fed, (p["reads"], p["read_bytes"])
    for name in ("render", "serialize", "json", "scan", "flush_tick", "write"):
        assert ph[name]["n"] >= 1, (name, ph[name])
        assert ph[name]["total_s"] >= 0 and ph[name]["p95_ms"] is not None, (name, ph[name])
    assert ph["write"]["bytes"] > 0, ph["write"]
    assert p["loop_lag"]["n"] >= 3 and p["loop_lag"]["p95_ms"] is not None, p["loop_lag"]
    assert p["cpu_s"] is not None and p["cpu_s"] >= 0, p
    # 숫자만(라벨은 클라가 짓는다 — serverdiag 머리말).
    for name, v in ph.items():
        assert all(not isinstance(x, str) for x in v.values()), (name, v)


def test_a_stub_server_reports_none_not_a_shared_fallback():
    """`__init__` 를 안 거친 인형 서버는 제 계측이 없다 — 클래스 기본값을 그 서버 값인 척 싣지 않는다."""
    class _Srv:
        sessions = {}
        clients = []
        sock_path = "/nonexistent/x.sock"
        _perf = serverperf.FALLBACK
    assert serverdiag.collect_stats(_Srv())["perf"] is None


def test_the_canon_panel_draws_the_perf_rows():
    """정본 판(`render_server`)이 `perf` 칸을 줄로 그린다 — 칸 차례는 `PERF_TOP` 뒤 `PERF_SUB`."""
    perf = serverperf.Perf()
    perf.feed.add(0.002, 4096)
    perf.render.add(0.001)
    perf.write.add(0.0005, 100)
    perf.read(4096)
    perf.loop_lag(0.004)
    old = i18n._locale
    try:
        i18n.set_locale("ko")
        lines = clientdiag.render_server({"pid": 1, "perf": perf.snapshot()})
    finally:
        i18n.set_locale(old)
    joined = "\n".join(lines)
    assert "단계별 시간" in joined and "이벤트 루프 지연" in joined, joined
    names = [ln.split()[0] for ln in lines if ln.startswith("    ") and ln.split()
             and ln.split()[0] in serverperf.PHASES]
    assert names == list(clientdiag.PERF_TOP + clientdiag.PERF_SUB), names
    assert clientdiag.PERF_TOP + clientdiag.PERF_SUB == serverperf.PHASES
    assert "p95 4.00ms" in joined, joined
    assert "4,096 B" in joined, joined


def test_an_old_server_reads_not_measured():
    """옛 서버는 `perf` 칸이 없다 — «못 쟀다» 한 줄이지 0 이 아니다(시나리오 §8)."""
    old = i18n._locale
    try:
        i18n.set_locale("en")
        lines = clientdiag.render_server({"pid": 1})
    finally:
        i18n.set_locale(old)
    assert "  Phase timings: not measured" in lines, lines
    assert not any(ln.strip().startswith("feed ") for ln in lines), lines


def test_empty_phases_say_unknown_not_zero():
    s = serverperf.Perf().snapshot()
    assert s["phases"]["feed"]["p50_ms"] is None and s["loop_lag"]["max_ms"] is None, s
    lines = clientdiag.render_perf(s)
    assert any("p50 ?" in ln for ln in lines), lines


def test_early_wakes_fold_to_zero_lag():
    """3.13 미만 Windows 의 루프 시계 눈금(~15.6ms)으로 일찍 깬 틱은 음수 지연이 아니라 0 이다."""
    perf = serverperf.Perf()
    perf.loop_lag(-0.01)
    perf.loop_lag(0.02)
    s = perf.snapshot()["loop_lag"]
    assert s["n"] == 2 and s["max_ms"] == 20.0 and s["p50_ms"] in (0.0, 20.0), s


def _instrument_cost(n=20000):
    """계측 한 번(perf_counter 두 번 + `Phase.add`)의 비용(초) — 중앙값 셋."""
    ph = serverperf.Phase()
    now = serverperf._now
    runs = []
    for _ in range(3):
        t = time.perf_counter()
        for _ in range(n):
            t0 = now()
            ph.add(now() - t0, 64)
        runs.append((time.perf_counter() - t) / n)
    return sorted(runs)[1]


def test_the_instrument_is_cheap_next_to_a_feed_slice():
    """관문(이슈): 계측을 켠 채 feed 처리량 손실 ≤ 2%. 한 슬라이스(8KiB · W2) feed 시간 대비 계측
    한 번의 비용이 2% 를 넘으면 실패한다. 실측(2026-12-10 · Windows 3.13)은 0.1% 안팎이다."""
    from pytmuxlib.model import Pane
    from pytmuxlib.protocol import FEED_SLICE
    pane = Pane(pid=-1, fd=-1, cols=200, rows=50)
    chunk = (_LINE * (FEED_SLICE // len(_LINE) + 1))[:FEED_SLICE]
    pane.feed(chunk)
    reps = []
    for _ in range(5):
        t = time.perf_counter()
        pane.feed(chunk)
        reps.append(time.perf_counter() - t)
    feed_slice = sorted(reps)[2]
    cost = _instrument_cost()
    assert cost / feed_slice < 0.02, (cost, feed_slice)
    # 작은 읽기(키 에코 한 바이트)에서도 절대 비용은 수 µs 안이다 — 넉넉한 상한(느린 CI).
    assert cost < 20e-6, cost

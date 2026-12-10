"""출력 폭주 중 flush 예산(pytmux-899) — 폭주 판정 · 그 패널만 낮춘 프레임 박자 · 줄 캐시.

시간이 자극인 판정은 **시계를 주입해** 잰다(`FloodMeter.note/defer` 는 `now` 를 받는다) —
실제 시간을 흘려 재면 느린 러너에서 창 경계가 흔들린다(`test_wait_convention` 규약). 서버를
띄우는 시험은 틱을 1Hz 로 늦춰(`serverio.FLUSH_HZ`) 「이 틱에 나갔나」를 결정적으로 가른다
(`test_flush_fast_path` 와 같은 수법).

줄 캐시는 차분 오라클이다 — 무작위 VT 조각을 먹일 때마다 빠른 경로 render 가 **캐시 없이
직렬화한 행**과 같아야 한다. 스크롤에서 dirty 를 «다 찍지 않고 민다»(`nativescreen.index` ·
`dirty_shift`)가 이번 변경이라, 그 밀기를 빼거나 render 가 밀린 만큼을 안 보면 붉어진다.
"""
import asyncio
import json
import random
import time

import harness
from harness import server_only, teardown
from pytmuxlib import ipc, serverflood, serverio
from pytmuxlib.model import Pane
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg
from pytmuxlib.serverflood import (FLOOD_RATE, SLICE_BUDGET, SLICE_MAX, SLICE_MIN, FloodMeter,
                                   next_slice)


# ── 폭주 판정(주입한 시계) ─────────────────────────────────────────────────────
def _pour(m, t0, secs, rate, step=0.005):
    """`t0` 부터 `secs` 동안 `step` 마다 `rate`(B/s) 로 먹인다. 끝 시각을 돌려준다."""
    t = t0
    chunk = max(1, int(rate * step))
    while t < t0 + secs:
        m.note(chunk, t)
        t += step
    return t


async def test_meter_flags_a_flood_but_not_a_trickle_or_an_echo():
    flood = FloodMeter()
    _pour(flood, 0.0, 0.35, FLOOD_RATE * 4)
    assert flood.flooding, "초당 1MB 의 출력을 폭주로 안 봤다"

    trickle = FloodMeter()                      # tail -f · 스피너 · Claude 의 잔잔한 갱신
    _pour(trickle, 0.0, 1.0, 20 * 1024)
    assert not trickle.flooding, "초당 20KB 를 폭주로 봤다 — 박자가 쓸데없이 내려간다"

    echo = FloodMeter()                         # 키 하나의 에코
    for i in range(20):
        echo.note(64, i * 0.15)
    assert not echo.flooding


async def test_meter_clears_once_the_rate_drops():
    m = FloodMeter()
    t = _pour(m, 0.0, 0.3, FLOOD_RATE * 4)
    assert m.flooding
    _pour(m, t, 0.4, 2 * 1024)
    assert not m.flooding, "출력이 잦아들었는데 폭주 판정이 남았다"


# ── 박자(주입한 시계) ─────────────────────────────────────────────────────────
def _flooding_meter():
    """1초 동안 폭주해 온 판정기 — 마지막 먹이기가 t=1.0 바로 앞이다(시험은 t=1.0 부터 잰다)."""
    m = FloodMeter()
    _pour(m, 0.0, 1.0, FLOOD_RATE * 4)
    assert m.flooding
    return m


async def test_flooding_pane_draws_at_most_once_per_gap():
    m = _flooding_meter()
    t = 1.0
    m.framed(t)
    m.note(8192, t + 0.01)
    assert m.defer(t + 1 / 30, -1.0), "폭주 패널이 다음 틱(33ms)에 또 그렸다"
    m.note(8192, t + 0.05)
    assert not m.defer(t + 2 / 30, -1.0), "간격(≈15Hz)이 지났는데도 미뤘다"


async def test_last_screen_goes_out_on_the_tick_after_the_bytes_stop():
    """폭주가 끝나면 마지막 화면은 33ms + 한 틱 안 — 판정 창이 닫히길 기다리지 않는다."""
    m = _flooding_meter()
    t = 1.0
    m.framed(t)
    m.note(8192, t + 0.01)                      # 마지막 바이트
    assert m.defer(t + 1 / 30, -1.0)            # 그 바이트를 먹인 틱은 미룰 수 있다
    assert m.flooding                           # 창은 아직 안 닫혔다(다음 바이트가 없다)
    assert not m.defer(t + 1 / 30 + 0.034, -1.0), \
        "바이트가 끊겼는데 그 다음 틱에도 미뤘다 — 마지막 화면이 늦는다"


async def test_input_after_the_last_frame_draws_right_away():
    m = _flooding_meter()
    t = 1.0
    m.framed(t)
    m.note(8192, t + 0.01)
    assert not m.defer(t + 0.02, t + 0.015), "입력이 왔는데 폭주 박자로 미뤘다"
    m.framed(t + 0.02)
    m.note(8192, t + 0.03)
    assert m.defer(t + 0.04, t + 0.015), "이미 그린 입력으로 다시 박자를 깼다"


async def test_quiet_pane_is_never_deferred():
    m = FloodMeter()
    m.framed(1.0)
    m.note(10, 1.001)
    assert not m.defer(1.002, -1.0)


async def test_drain_slice_follows_the_time_budget():
    # 예산의 두 배가 걸린 조각(색 · 트루컬러) → 반으로(다음 조각이 예산 안)
    slow = 2 * SLICE_BUDGET
    color = next_slice(8192, 8192, slow)
    assert SLICE_MIN <= color <= 8192 // 2 + 1
    assert abs(color * slow / 8192 - SLICE_BUDGET) < SLICE_BUDGET * 0.05
    # 평문처럼 싼 조각 → 크게(양보 횟수가 준다) · 상한
    assert next_slice(8192, 8192, SLICE_BUDGET / 20) == SLICE_MAX
    assert next_slice(8192, 8192, 0.0) == SLICE_MAX
    # 아주 비싼 조각 → 하한
    assert next_slice(8192, 8192, 1.0) == SLICE_MIN
    assert next_slice(4096, 0, 0.001) == 4096


# ── 서버: flush 본문이 판정을 묻는다(호출부 오라클) ────────────────────────────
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
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not await _collect(reader, quiet):
            return
    raise AssertionError("서버 출력이 잦아들지 않았다")


async def _just_after_tick(srv):
    last = srv._last_flush_at
    await harness.wait_for(lambda: srv._last_flush_at != last, timeout=3.0, step=0.002)
    assert srv._last_flush_at != last, "틱이 안 돈다"


def _screens(msgs, pane):
    return [m for m in msgs
            if m.get("t") in ("screen", "screen-delta") and m.get("pane") == pane.id]


def _arm_flood(p):
    """이 패널을 «폭주 중 · 방금 그렸다» 로 세운다(창은 방금 열려 다음 먹이기가 판정을 안 바꾼다)."""
    m = serverflood.meter(p)
    now = time.monotonic()
    m.flooding = True
    m.win_at = now
    m.win_bytes = 0
    m.framed(now)
    return m


async def _setup(split=False):
    srv, task, sock = await server_only()
    sess = srv.ensure_default_session(80, 24)
    if split:
        srv.split_pane(sess, "lr")
    win = sess.active_window
    reader, writer = await _attach(srv, sock)
    await _settle(reader)
    return srv, task, sock, win, reader, writer


async def test_flush_defers_only_the_flooding_pane_and_draws_it_when_bytes_stop():
    """폭주 패널은 간격 안의 틱을 건너뛰고(dirty 유지), 같은 틱에 다른 패널은 나간다.
    바이트가 끊긴 다음 틱에는 폭주 패널도 나간다. flush 본문의 `defer` 호출을 지우면 운다."""
    with harness.patched(serverio, FLUSH_HZ=1), \
            harness.patched(serverflood, FLOOD_FRAME_GAP=30.0):
        srv, task, sock, win, reader, writer = await _setup(split=True)
        try:
            flood, calm = win.panes()[0], win.panes()[1]
            await _just_after_tick(srv)
            _arm_flood(flood)
            srv._ingest_slice(flood, b"flood " * 50)
            srv._ingest_slice(calm, b"calm")
            got = await _collect(reader, 1.4)          # 다음 틱 하나(1Hz)
            assert _screens(got, calm), "폭주 아닌 패널이 그 틱에 안 나갔다"
            assert not _screens(got, flood), "폭주 패널이 박자 간격 안에서 또 그려졌다"
            assert flood.dirty, "미룬 패널의 dirty 를 지웠다 — 다음 틱이 못 줍는다"
            later = await _collect(reader, 1.4)        # 바이트가 끊긴 다음 틱
            assert _screens(later, flood), "바이트가 끊겼는데 폭주 패널의 마지막 화면이 안 나갔다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


def _merge(state, msgs, pane):
    """클라가 하는 대로 screen(통째)·screen-delta(바뀐 행)를 합친다."""
    for m in msgs:
        if m.get("pane") != pane.id:
            continue
        if m.get("t") == "screen":
            state[:] = m["rows"]
        elif m.get("t") == "screen-delta":
            for y, segs in m["rows"]:
                state[y] = segs
    return state


async def test_final_screen_is_the_same_when_the_cadence_skips_frames():
    """등가: 박자가 프레임을 건너뛰어도 폭주가 끝난 뒤 클라가 가진 화면은 패널 화면과 같다
    (박자는 «언제» 만 바꾸고 «무엇» 은 안 바꾼다)."""
    with harness.patched(serverflood, FLOOD_RATE=1000):
        srv, task, sock, win, reader, writer = await _setup()
        try:
            p = win.active_pane
            # 정착 뒤 클라가 가진 화면 = 지금 패널 화면(와이어 왕복 모양으로) — 그 위에 델타를 합친다.
            await harness.wait_for(lambda: not p.dirty, timeout=3.0, step=0.01)
            state = _merge(json.loads(json.dumps(_reference_rows(p))),
                           _screens(await _collect(reader, 0.2), p), p)
            frames = flooded = 0
            for batch in range(40):
                for j in range(6):
                    c = 31 + (batch + j) % 7
                    srv._ingest_slice(p, f"\x1b[{c}mb{batch:02d} l{j}\x1b[0m tail\r\n".encode())
                got = _screens(await _collect(reader, 0.02), p)
                frames += len(got)
                flooded += serverflood.meter(p).flooding
                _merge(state, got, p)
            assert flooded, "폭주 판정이 한 번도 안 섰다 — 이 시험이 박자를 안 탔다"
            # 마지막 조각은 «방금 그린 직후» 에 넣는다 — 그 조각을 본 틱은 반드시 미루고(간격 안),
            # 그다음 틱이 마지막 화면을 낸다. 미룬 패널의 dirty 를 잃으면 여기서 낡은 화면이 남는다.
            m = serverflood.meter(p)
            m.flooding = True
            m.win_at = time.monotonic()
            m.framed(time.monotonic())
            srv._ingest_slice(p, b"\x1b[35mthe very last line\x1b[0m\r\n")
            await harness.wait_for(lambda: not p.dirty, timeout=3.0, step=0.01)
            _merge(state, _screens(await _collect(reader, 0.3), p), p)
            assert state == _reference_rows(p), "박자가 건너뛴 뒤 클라 화면이 패널과 다르다"
            writer.close()
        finally:
            await teardown(srv, task, sock)


async def test_input_to_the_flooding_pane_forces_a_frame_right_away():
    """폭주하는 **그 패널**에 키가 오면(pytmux-900 · 결정 §13-3) 박자 간격 안이어도, 틱을
    기다리지 않고 한 번 그린다 — 킥(`_ingest_slice` 의 «입력 하나에 킥 한 번»)과 박자의 입력
    우선(`FloodMeter.defer`)이 둘 다 있어야 나간다. 둘 중 하나를 지우면 운다."""
    with harness.patched(serverio, FLUSH_HZ=1), \
            harness.patched(serverflood, FLOOD_FRAME_GAP=30.0, FLOOD_RATE=1):
        srv, task, sock, win, reader, writer = await _setup()
        try:
            p = win.active_pane
            await _just_after_tick(srv)
            _arm_flood(p)
            p._burst_run = 3                       # 버스트(대량 출력) 중
            srv._ingest_slice(p, b"flood " * 40)
            assert not _screens(await _collect(reader, 0.3), p), "자극 전에 이미 나갔다(대조군)"
            p._input_at = time.monotonic()         # 키를 쳤다
            srv._ingest_slice(p, b"flood " * 40)
            got = _screens(await _collect(reader, 0.3), p)
            assert got, "폭주 패널에 친 키가 다음 틱·박자까지 묶였다"
            writer.close()
        finally:
            p._burst_run = 0
            await teardown(srv, task, sock)


async def test_slice_budget_shrinks_while_the_user_types():
    assert serverflood.slice_budget(10.0, 9.8) == serverflood.SLICE_BUDGET_INPUT
    assert serverflood.slice_budget(10.0, 10.0 - serverflood.INPUT_PRIORITY_WINDOW - 0.01) \
        == serverflood.SLICE_BUDGET
    assert serverflood.slice_budget(10.0, float("-inf")) == serverflood.SLICE_BUDGET
    assert serverflood.SLICE_BUDGET_INPUT < serverflood.SLICE_BUDGET


async def test_drain_uses_the_input_budget_after_an_input_frame():
    """호출부 오라클(pytmux-900): `input` 프레임이 서버에 «최근 입력» 을 찍고, 드레인이 그것을 보고
    조각 예산을 고른다. 둘 중 하나(찍기 · 고르기)를 지우면 운다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        reader, writer = await _attach(srv, sock)
        budgets = []
        real = serverflood.next_slice

        def spy(size, nbytes, elapsed, budget=None):
            budgets.append(budget)
            return real(size, nbytes, elapsed, budget)

        async def drain():
            budgets.clear()
            p._feedbuf = b"\x1b[31mred\x1b[0m and \x1b[1;32mgreen\x1b[0m line\r\n" * 3000
            pty, p.pty = p.pty, None            # 드레인 끝의 resume_reader 를 안 부르게
            try:
                await srv._feed_drain(p)
            finally:
                p.pty = pty
            return set(budgets)

        with harness.patched(serverflood, next_slice=spy):
            assert await drain() == {serverflood.SLICE_BUDGET}, "아무도 안 치는데 입력 예산을 썼다"
            await write_msg(writer, {"t": "input", "pane": p.id, "data": "",
                                     "mouse": True})   # 바이트 없는 마우스 — PTY 에는 아무것도 안 간다
            await harness.wait_for(lambda: srv._last_input_at > float("-inf"), timeout=3.0, step=0.01)
            assert await drain() == {serverflood.SLICE_BUDGET_INPUT}, "입력 직후 드레인이 조각을 안 줄였다"
        writer.close()
    finally:
        await teardown(srv, task, sock)


async def test_ingest_feeds_the_meter():
    """호출부 오라클: `_ingest_slice` 가 먹인 바이트를 판정기에 넣는다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        before = serverflood.meter(p).fed
        srv._ingest_slice(p, b"x" * 300)
        assert serverflood.meter(p).fed - before == 300
    finally:
        await teardown(srv, task, sock)


# ── 줄 캐시: 스크롤은 dirty 를 «민다» ─────────────────────────────────────────
def _reference_rows(p):
    """캐시 없이 지금 뷰포트를 직렬화한다(상태를 안 바꾼다)."""
    window, _ = p.viewport_window()
    cols = p.screen.columns
    rows = [p._serialize_row(line, cols) for line in window]
    while len(rows) < p.screen.lines:
        rows.append([[" " * cols, {}]])
    return rows


def _chunk(rng, cols, lines):
    y, x = rng.randrange(1, lines + 1), rng.randrange(1, cols + 1)
    k = rng.randrange(16)
    if k <= 4:                                   # 줄 출력(스크롤의 대부분)
        c = 31 + rng.randrange(7)
        return "".join(f"\x1b[{c}mrow{rng.randrange(1000)}\x1b[0m tail\r\n"
                       for _ in range(rng.randrange(1, 4))).encode()
    if k == 5:
        return f"\x1b[{y};{x}H\x1b[1;4{rng.randrange(8)}mX\x1b[0m".encode()
    if k == 6:
        return f"\x1b[{y};1H\x1b[K".encode()
    if k == 7:
        return f"\x1b[{y};1H\x1b[{rng.randrange(1, 3)}L".encode()
    if k == 8:
        return f"\x1b[{y};1H\x1b[{rng.randrange(1, 3)}M".encode()
    if k == 9:                                   # 영역 스크롤 + 그 안의 개행
        top = rng.randrange(1, lines)
        return (f"\x1b[{top};{rng.randrange(top + 1, lines + 1)}r\x1b[{lines};1H"
                f"in-region\r\n\x1b[r").encode()
    if k == 10:
        return rng.choice([b"\x1bM", b"\x1bD", b"\x1bE", b"\x1b[2S", b"\x1b[T"])
    if k == 11:
        return rng.choice([b"\x1b[?1049h", b"\x1b[?1049l"])
    if k == 12:
        return rng.choice([b"\x1b[?5h", b"\x1b[?5l"])          # DECSCNM — 화면 전체 반전
    if k == 13:
        return b"\x1b[2J"
    if k == 14:                                  # 가장자리 와이드 문자 · 자동 줄바꿈
        return ("가" * rng.randrange(1, cols)).encode()
    return f"\x1b[{lines};1H\n\n".encode()        # 맨 아랫줄에서 개행만


async def test_row_cache_matches_uncached_rows_under_random_scrolling():
    for seed in range(60):
        rng = random.Random(seed)
        cols, lines = rng.choice([(20, 6), (40, 10), (13, 4)])
        p = Pane(-1, -1, cols, lines)
        p.render(True)
        for step in range(60):
            p.feed(_chunk(rng, cols, lines))
            if rng.random() < 0.1:
                cols2, lines2 = max(5, cols + rng.randrange(-3, 4)), max(3, lines + rng.randrange(-2, 3))
                p.resize(cols2, lines2)
                cols, lines = cols2, lines2
            if rng.random() < 0.7:                   # 몇 조각씩 모았다가 그리기도 한다
                got = p.render(True)[0]
                assert got == _reference_rows(p), f"seed={seed} step={step}: 줄 캐시가 낡은 행을 냈다"


async def test_one_line_scroll_reserializes_only_the_new_rows():
    """200x50 에서 한 줄 스크롤한 프레임은 행 둘(방금 쓴 줄 · 새 맨 아랫줄)만 다시 만든다."""
    p = Pane(-1, -1, 200, 50)
    p.feed("".join(f"\x1b[3{i % 7 + 1}mline {i}\x1b[0m\r\n" for i in range(80)).encode())
    p.render(True)
    calls = []
    real = p._serialize_row

    def counting(line, cols):
        calls.append(1)
        return real(line, cols)

    p._serialize_row = counting
    p.feed(b"\x1b[32mone more line\x1b[0m\r\n")
    rows = p.render(True)[0]
    assert len(calls) <= 2, f"한 줄 스크롤에 {len(calls)}행을 다시 직렬화했다(전체 50)"
    del p._serialize_row
    assert rows == _reference_rows(p)

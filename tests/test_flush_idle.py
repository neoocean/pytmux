"""pytmux-901 — 유휴 30Hz 틱 주차 · 클라 사이 screen 인코딩 공유 · 유휴 Claude/GUI 비용.

시나리오 `pytmux/server-latency-throughput-scenario-2026-12-09` M4. 무엇을 재나:

  · 할 일 없는 서버는 틱 본문을 **안 돈다**(주차) — `_flush_idle` 를 늘 False 로 바꾸면(= 늘 틱)
    test_an_idle_server_parks_and_runs_no_tick_body 가 운다.
  · 주차를 깨우는 길(PTY 바이트 · ping 아닌 메시지)이 실제로 깨우고, 깬 뒤의 박자는 종전과 같다
    (한 interval 뒤) — `_ingest_slice`·`handle_client` 의 poke 한 줄을 지우면 운다.
  · 시간으로 도는 일은 주차를 막는다(Claude 패널 · 미리보기 · 오버레이 · 원격 보기 · 애니메이션 ·
    뒷탭 활동) — 판정에서 한 항을 빼면 test_time_driven_work_blocks_parking 이 운다. Claude 패널이
    있는 서버는 30Hz 로 계속 돈다(test_a_claude_pane_keeps_the_30hz_tick).
  · 공유 인코딩은 **클라마다 종전과 같은 바이트**다 — 공유 열쇠에서 한 재료(기준 행 · alt 변화 ·
    전환 증거)를 빼면 test_shared_encoding_is_byte_identical_per_client 가 운다.
  · 유휴 Claude 패널의 클릭존은 화면이 그대로면 다시 훑지 않고(`visible_lines` 캐시), GUI(`claude`
    광고)가 붙어도 Claude 아닌 패널은 트랜스크립트 경로를 찾지 않는다.
"""
import asyncio
import json
import time

import harness
from harness import running_server
from pytmuxlib import claude as claude_feature
from pytmuxlib import ipc, serverio
from pytmuxlib.model import Pane
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg
from pytmuxlib.serverio import ServerIOMixin


async def _attach(srv, sock, caps=None, cols=80, rows=24):
    reader, writer = await ipc.open_connection(sock)
    hello = {"t": "hello", "proto": PROTO_VERSION, "cols": cols, "rows": rows,
             "token": srv.auth_token}
    if caps:
        hello["caps"] = list(caps)
    await write_msg(writer, hello)
    return reader, writer


def _pump(reader, store):
    return asyncio.ensure_future(harness.drain(reader, store, timeout=60.0,
                                               until=lambda s: False))


async def _parked(srv, timeout=10.0):
    await harness.wait_for(lambda: getattr(srv, "_flush_kick", None) is not None
                           and srv._flush_kick.parked, timeout=timeout, step=0.01)
    return srv._flush_kick.parked


async def _settled_idle_server(srv):
    """기본 세션 하나 · 셸을 입 막고(배너가 섞이지 않게) 주차할 때까지."""
    sess = srv.ensure_default_session(80, 24)
    pane = sess.active_window.active_pane
    harness.hush_pane(pane)
    return sess, pane


# ── 주차 ────────────────────────────────────────────────────────────────────

async def test_an_idle_server_parks_and_runs_no_tick_body():
    """출력도 입력도 없으면 flush 루프는 세워지고, 그동안 틱 본문(render·scan·셀 기여)이 0회다."""
    with harness.patched(serverio, IDLE_PARK_MAX=30.0):
        async with running_server() as (srv, task, sock):
            sess, pane = await _settled_idle_server(srv)
            reader, writer = await _attach(srv, sock)
            got = []
            pump = _pump(reader, got)
            try:
                assert await _parked(srv), "유휴인데 flush 루프가 주차하지 않았다(늘 30Hz 로 돈다)"
                perf = srv._perf
                ticks, kicks, scans = perf.flush_tick.n, perf.flush_kick.n, perf.scan.n
                # 부정 단언 — 30Hz 면 18틱이 돌았을 창. 어기면 곧바로 깬다(고정 대기가 아니다).
                await harness.wait_for(lambda: (perf.flush_tick.n, perf.flush_kick.n, perf.scan.n)
                                       != (ticks, kicks, scans), timeout=0.6, step=0.02)
                assert perf.flush_tick.n == ticks and perf.flush_kick.n == kicks, \
                    "주차 중에 틱 본문이 돌았다: %d → %d" % (ticks, perf.flush_tick.n)
                assert perf.scan.n == scans, "주차 중에 기능 스캔이 돌았다"
            finally:
                pump.cancel()
                writer.close()


async def test_pty_bytes_wake_the_loop_and_keep_the_cadence():
    """주차 중 PTY 바이트 → 그 화면은 **한 interval 뒤** 틱에 나간다(종전 박자의 상한 그대로 ·
    안전판 시한을 30초로 늘려 «깨움 없이 안전판이 받쳤다» 를 가른다)."""
    with harness.patched(serverio, IDLE_PARK_MAX=30.0, FLUSH_HZ=4):
        async with running_server() as (srv, task, sock):
            sess, pane = await _settled_idle_server(srv)
            reader, writer = await _attach(srv, sock)
            got = []
            pump = _pump(reader, got)
            try:
                assert await _parked(srv)
                pane._input_at = time.monotonic() - 60.0     # 에코 아님 — 킥이 아니라 틱으로
                mark = len(got)
                t0 = time.monotonic()
                srv._ingest_slice(pane, b"PARKED-WAKE-901")
                await harness.wait_for(
                    lambda: any(m.get("t") in ("screen", "screen-delta")
                                and "PARKED-WAKE-901" in json.dumps(m) for m in got[mark:]),
                    timeout=3.0, step=0.005)
                dt = time.monotonic() - t0
                hits = [m for m in got[mark:] if m.get("t") in ("screen", "screen-delta")]
                assert hits, "주차 중 들어온 출력이 안 나갔다 — PTY 바이트가 루프를 안 깨운다"
                # 박자: interval(0.25초) 뒤 틱. 너무 이르면 «깨움이 곧바로 그렸다»(박자 변경)다.
                assert dt >= 0.18, "깨움이 박자를 건너뛰고 곧바로 그렸다(%.3fs)" % dt
                assert dt < 1.5, "깨운 뒤 틱이 한 interval 안에 안 돌았다(%.3fs)" % dt
            finally:
                pump.cancel()
                writer.close()


async def test_a_client_message_wakes_the_loop_but_a_ping_does_not():
    with harness.patched(serverio, IDLE_PARK_MAX=30.0):
        async with running_server() as (srv, task, sock):
            sess, pane = await _settled_idle_server(srv)
            reader, writer = await _attach(srv, sock)
            got = []
            pump = _pump(reader, got)
            try:
                assert await _parked(srv)
                ticks = srv._perf.flush_tick.n
                await write_msg(writer, {"t": "ping", "ts": 1})
                await harness.wait_for(lambda: any(m.get("t") == "pong" for m in got),
                                       timeout=3.0)
                await harness.wait_for(lambda: srv._perf.flush_tick.n != ticks, timeout=0.2,
                                       step=0.01)
                assert srv._perf.flush_tick.n == ticks, "ping 이 주차를 깨웠다(0.5초마다 깨게 된다)"
                # 스크롤 — 패널을 dirty 로 만드는 메시지. 틱이 돌아 화면이 나가야 한다.
                pane.feed(b"\r\n".join(b"line %d" % i for i in range(60)))
                pane.dirty = False
                mark = len(got)
                await write_msg(writer, {"t": "scroll", "pane": pane.id, "delta": 5})
                await harness.wait_for(
                    lambda: any(m.get("t") in ("screen", "screen-delta") for m in got[mark:]),
                    timeout=3.0, step=0.005)
                assert any(m.get("t") in ("screen", "screen-delta") for m in got[mark:]), \
                    "주차 중 클라 메시지가 루프를 안 깨워 그 결과 화면이 안 나갔다"
            finally:
                pump.cancel()
                writer.close()


async def test_an_osc9_alert_still_goes_out_while_parked():
    """시간이 뜻인 알림(OSC 9 · pytmux-788)은 주차 중에도 한 interval 안에 나간다."""
    with harness.patched(serverio, IDLE_PARK_MAX=30.0):
        async with running_server() as (srv, task, sock):
            sess, pane = await _settled_idle_server(srv)
            reader, writer = await _attach(srv, sock, caps=["alert"])
            got = []
            pump = _pump(reader, got)
            try:
                assert await _parked(srv)
                srv._ingest_slice(pane, b"\x1b]9;parked-alert-901\x07")
                await harness.wait_for(lambda: any("parked-alert-901" in json.dumps(m)
                                                   for m in got), timeout=3.0, step=0.01)
                assert any("parked-alert-901" in json.dumps(m) for m in got), \
                    "주차 중 OSC 9 알림이 안 나갔다"
            finally:
                pump.cancel()
                writer.close()


async def test_a_claude_pane_keeps_the_30hz_tick():
    """Claude 패널(스캔 디바운스 · 트랜스크립트 꼬리가 틱 수로 돈다)이 있으면 주차하지 않는다."""
    async with running_server() as (srv, task, sock):
        sess, pane = await _settled_idle_server(srv)
        reader, writer = await _attach(srv, sock)
        got = []
        pump = _pump(reader, got)
        try:
            assert await _parked(srv)
            srv._ingest_slice(pane, "\x1b[2J\x1b[H> \r\n\r\n  ⏵⏵ auto mode on "
                                    "(shift+tab to cycle)\r\n".encode())
            await harness.wait_for(lambda: pane._claude == "idle", timeout=3.0)
            assert pane._claude == "idle", "시험 화면이 Claude 로 안 읽혔다(전제)"
            assert not srv._flush_idle(), "Claude 패널이 있는데 주차 판정이 참이다"
            # 30Hz 면 8틱은 0.27초 — 1초 안에 못 채우면 주차한 것이다(주차면 1초에 2틱).
            ticks = srv._perf.flush_tick.n
            await harness.wait_for(lambda: srv._perf.flush_tick.n - ticks >= 8, timeout=1.0,
                                   step=0.02)
            assert srv._perf.flush_tick.n - ticks >= 8, \
                "Claude 패널이 있는데 30Hz 틱이 멎었다(%d틱/1s)" % (srv._perf.flush_tick.n - ticks)
        finally:
            pump.cancel()
            writer.close()


async def test_time_driven_work_blocks_parking():
    """주차 판정의 항 하나하나 — 시간으로 도는 일이 하나라도 걸리면 False."""
    async with running_server() as (srv, task, sock):
        sess, pane = await _settled_idle_server(srv)
        reader, writer = await _attach(srv, sock)
        got = []
        pump = _pump(reader, got)
        try:
            assert await _parked(srv)
            assert srv._flush_idle()
            c = srv.clients[0]

            def blocked(label, on, off):
                on()
                try:
                    assert not srv._flush_idle(), "%s 인데 주차 판정이 참이다" % label
                finally:
                    off()
                assert srv._flush_idle(), "%s 를 거둔 뒤에도 주차 판정이 거짓이다" % label

            blocked("보이는 패널 dirty", lambda: setattr(pane, "dirty", True),
                    lambda: setattr(pane, "dirty", False))
            blocked("드레인 중", lambda: setattr(pane, "_feed_task", object()),
                    lambda: setattr(pane, "_feed_task", None))
            blocked("활동 표식", lambda: setattr(pane, "_activity", True),
                    lambda: setattr(pane, "_activity", False))
            blocked("벨 표식", lambda: setattr(pane, "_bell", True),
                    lambda: setattr(pane, "_bell", False))
            blocked("탭 미리보기 구독", lambda: setattr(c, "preview_wid", 1),
                    lambda: setattr(c, "preview_wid", None))
            blocked("원격 보기", lambda: setattr(c, "remote_view", "up"),
                    lambda: setattr(c, "remote_view", None))
            saved = c.plugin_state
            blocked("켜 둔 오버레이(시계)",
                    lambda: setattr(c, "plugin_state", {"overlays": {"clock": {}}}),
                    lambda: setattr(c, "plugin_state", saved))
            blocked("킥 예약", lambda: setattr(srv, "_kick_timer", object()),
                    lambda: setattr(srv, "_kick_timer", None))

            class _Armed:
                armed = True
            blocked("kitty 애니메이션 시계", lambda: setattr(srv, "_gfx_anim", _Armed()),
                    lambda: setattr(srv, "_gfx_anim", None))
            for attr, val, back in (("_claude", "idle", None), ("_hdr_claude", True, False),
                                    ("_fmt_unknown", True, False), ("_busy_exit_miss", 1, 0),
                                    ("_exit_token_pending", 2, 0),
                                    ("_claude_model_cand", "opus", None),
                                    ("_xc_resolving", True, False), ("_xb_until", 9e9, 0.0)):
                old = getattr(pane, attr, back)
                blocked("Claude 패널 상태 %s" % attr, lambda a=attr, v=val: setattr(pane, a, v),
                        lambda a=attr, o=old: setattr(pane, a, o))
        finally:
            pump.cancel()
            writer.close()


# ── 클라 사이 인코딩 공유 ───────────────────────────────────────────────────

class _Srv:
    """`_screen_frame` 만 쓰는 최소 서버(test_wire_delta_fuzz 와 같은 꼴)."""
    _DELTA_MAX_RATIO = ServerIOMixin._DELTA_MAX_RATIO
    _perf = ServerIOMixin._perf
    _screen_frame = ServerIOMixin._screen_frame


class _Conn:
    def __init__(self, name):
        self.name = name
        self._sent_rows = {}


def _run_sequence(share_on):
    """같은 화면 차례를 클라 다섯에게 — 클라마다 «뷰» 가 다르다. 클라별 바이트 목록을 돌려준다.

      A 처음부터 붙어 있다(델타)           B 2번째 차례에 붙는다(기준 없음 → full)
      C 1번째 차례에 원격 보기라 건너뛴다(2번째 차례의 기준이 남과 다르다 — 델타가 다르다)
      D 8번째 차례 전에 alt 기준을 잃는다(그 차례에만 `alt` 칸)   E 9번째 차례에 탭 전환 증거"""
    srv = _Srv()
    pane = Pane(-1, -1, 40, 10)
    pane.id = 901                     # 두 회차의 바이트를 견주므로 id 를 고정한다
    conns = {n: _Conn(n) for n in "ABCDE"}
    out = {n: [] for n in conns}
    shared_hits = 0
    steps = [b"hello\r\n", b"\x1b[31mred\x1b[0m\r\n", b"x", b"\x1b[2J\x1b[Hcleared\r\n",
             b"more\r\n", b"\x1b[?1049h\x1b[Halt screen", b"\x1b[5;5Hmid", b"\x1b[?1049l",
             b"back\r\n", b"tail\r\n" * 12, b"end"]
    for i, data in enumerate(steps):
        pane.feed(data)
        rows, cursor = pane.render(True)
        if i == 8:
            conns["D"].__dict__.get("_sent_alt", {}).pop(pane.id, None)
        if i == 9:
            pane._switch_arm = (77, conns["E"], -1)
        share = {} if share_on else None
        frames = []
        for n, c in conns.items():
            if n == "B" and i < 2:
                continue
            if n == "C" and i == 1:
                continue
            f = srv._screen_frame(c, pane.id, rows, cursor, pane._last_wrap, pane._last_top,
                                  pane.scroll, alt=pane.alt_active, pane=pane,
                                  with_cursor=True, share=share)
            out[n].append((i, f))
            frames.append(f)
        shared_hits += len(frames) - len({id(f) for f in frames})
    return out, shared_hits


async def test_shared_encoding_is_byte_identical_per_client():
    """공유를 켜도 클라마다 받는 바이트가 종전(클라마다 인코딩)과 한 바이트도 안 다르다."""
    ref, ref_hits = _run_sequence(False)
    got, hits = _run_sequence(True)
    assert ref_hits == 0
    for n in ref:
        assert [i for i, _ in got[n]] == [i for i, _ in ref[n]]
        for (i, a), (_, b) in zip(ref[n], got[n]):
            assert a == b, "클라 %s 의 %d번째 차례 바이트가 달라졌다:\n종전 %s\n공유 %s" % (
                n, i, a[4:300], b[4:300])
    # 공허 통과가 아님 — 실제로 공유했고, 뷰가 다른 클라는 제 것을 받았다.
    assert hits >= 10, "공유가 한 번도 안 일어났다(%d)" % hits
    kinds = {n: [json.loads(f[4:])["t"] for _, f in got[n]] for n in got}
    assert kinds["B"][0] == "screen", "늦게 붙은 클라가 full 을 못 받았다"
    a2, b2, c2 = (json.loads(dict(got[n])[2][4:]) for n in "ABC")
    assert a2["t"] == "screen-delta" and b2["t"] == "screen", "전제: 2번째 차례는 A 델타 · B full"
    assert c2["t"] == "screen-delta" and c2["rows"] != a2["rows"],         "전제: 한 차례를 건너뛴 C 의 델타는 A 의 것과 달라야 한다"
    d8 = json.loads(dict(got["D"])[8][4:])
    a8 = json.loads(dict(got["A"])[8][4:])
    assert a8["t"] == "screen-delta", "전제: 8번째 차례는 델타다"
    assert "alt" in d8 and "alt" not in a8, "alt 기준을 잃은 클라만 alt 칸을 받아야 한다"
    e9 = json.loads(dict(got["E"])[9][4:])
    assert e9.get("switch") == 77 and "switch" not in json.loads(dict(got["A"])[9][4:])


async def test_two_clients_of_different_sizes_each_see_the_pane():
    """끝단: 크기가 다른 두 클라가 같은 출력을 받는다 — 각자 재구성한 화면이 패널의 글과 같다."""
    async with running_server() as (srv, task, sock):
        sess, pane = await _settled_idle_server(srv)
        ra, wa = await _attach(srv, sock, cols=80, rows=24)
        rb, wb = await _attach(srv, sock, cols=100, rows=30)
        ga, gb = [], []
        pa, pb = _pump(ra, ga), _pump(rb, gb)
        try:
            await _parked(srv)
            json_before = srv._perf.json.n

            def text(msgs):
                from blackbox_cmd import screen_text
                return screen_text(msgs, pane.id)
            for k in range(6):
                srv._ingest_slice(pane, b"shared-901 line %d\r\n" % k)
                # 줄마다 따로 나가게 — 두 클라가 그 줄을 받은 뒤에 다음 줄을 먹인다.
                await harness.wait_for(lambda k=k: "shared-901 line %d" % k in text(ga)
                                       and "shared-901 line %d" % k in text(gb), timeout=5.0,
                                       step=0.01)
            want = harness.pane_text(pane)
            await harness.wait_for(lambda: "shared-901 line 5" in text(ga)
                                   and "shared-901 line 5" in text(gb), timeout=5.0)
            for name, msgs in (("80x24", ga), ("100x30", gb)):
                assert "shared-901 line 5" in text(msgs), "%s 클라가 마지막 줄을 못 받았다" % name
                for k in range(6):
                    assert ("shared-901 line %d" % k) in want
            # 두 클라가 같은 기준을 들고 있으면 인코딩은 render 한 번에 한 번이다.
            renders = srv._perf.render.n
            assert renders >= 1 and srv._perf.json.n - json_before <= 2 * renders
        finally:
            pa.cancel()
            pb.cancel()
            wa.close()
            wb.close()


# ── 유휴 Claude · GUI 비용 ───────────────────────────────────────────────────

async def test_claude_footer_scan_reuses_an_unchanged_screen():
    pane = Pane(-1, -1, 60, 8)
    pane.feed(b"> \r\n\r\n  auto mode on (shift+tab to cycle)\r\n")
    a = claude_feature.visible_lines(None, pane)
    assert claude_feature.visible_lines(None, pane) is a, "같은 화면을 다시 훑었다"
    pane.feed(b"x")
    b = claude_feature.visible_lines(None, pane)
    assert b is not a and "x" in "".join(b), "출력 뒤에도 옛 글을 돌려준다(캐시 열쇠에 출력 차례가 없다)"
    pane.resize(50, 8)
    c = claude_feature.visible_lines(None, pane)
    assert c is not b and len(c[0]) == 50, "크기가 바뀌었는데 옛 글을 돌려준다"


async def test_a_gui_does_not_make_shell_panes_hunt_for_transcripts():
    """`claude` 를 광고한 클라가 붙어도 Claude 아닌 패널은 트랜스크립트 경로를 찾지 않는다."""
    async with running_server() as (srv, task, sock):
        sess, pane = await _settled_idle_server(srv)
        calls = []
        real = srv._xc_resolve_path
        srv._xc_resolve_path = lambda p, *a, **kw: calls.append(p.id) or real(p, *a, **kw)
        try:
            reader, writer = await _attach(srv, sock, caps=["claude"])
            got = []
            pump = _pump(reader, got)
            try:
                # 부정 단언 — 종전이면 15틱마다 한 번씩(이 창에 2번 이상). 어기면 곧바로 깬다.
                await harness.wait_for(lambda: calls, timeout=1.2)
                assert not calls, "셸 패널이 트랜스크립트 경로를 찾았다: %r" % calls[:5]
                pane._hdr_claude = True           # Claude 패널이면 종전대로 찾는다(대조군)
                await harness.wait_for(lambda: calls, timeout=3.0)
                assert calls, "Claude 패널인데 트랜스크립트 꼬리를 안 본다"
            finally:
                pane._hdr_claude = False
                pump.cancel()
                writer.close()
        finally:
            srv._xc_resolve_path = real

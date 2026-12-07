"""pytmux-788 2조각 — 벨·OSC 9/777 을 클라의 알림까지 나른다(`t:"alert"` · cap `alert`).

관문: 격리 서버에서 벨을 울리면 알림 요청이 나간다 · 설정으로 꺼진다. 서버 절반과 정본
TUI 절반을 여기서 재고, GUI 절반(프레임 → OS 알리미 대역)은
`client/crates/gui/src/session_view_tests.rs` 의 `alert_*` 가 잰다.

되돌리면 실패해야 하는 오라클:
  · 파서가 실행한 BEL 을 안 모으면       → test_an_executed_bel_is_collected 실패
  · OSC 종결자 BEL 까지 벨로 세면         → test_a_title_osc_ended_by_bel_is_not_a_bell 실패
  · OSC 9 / 777 notify 를 안 모으면       → test_osc9_and_osc777_are_collected 실패
  · ConEmu `9;4` 진행 표시를 알림으로 읽으면 → test_parse_rejects_non_alerts 실패
  · 제어 문자를 안 걷으면                → test_parse_strips_control_characters 실패
  · 뒷탭 벨까지 보내면(가장자리와 겹침)   → test_only_the_viewed_tab_bell_goes_out 실패
  · 광고 안 한 클라에 보내면              → test_only_advertised_clients_get_it 실패
  · **flush 에서 부르는 줄을 지우면**     → test_flush_calls_the_appender ·
                                             test_a_bell_on_an_isolated_server_reaches_the_client 실패
  · TUI 가 `desktop-notify off` 를 안 보면 → test_tui_writes_nothing_when_off 실패
"""
import harness  # noqa: F401  (스위트 공통 부트스트랩)

from pytmuxlib import clientalert, protocol, serveralert
from pytmuxlib.model import (ALERT_BODY_MAX, ALERT_MAX_PENDING, Pane, Tab, Window,
                             parse_osc_alert)


def _pane(cols=80, rows=24):
    return Pane(pid=0, fd=-1, cols=cols, rows=rows)


# ---- 코어: 패널이 알릴 일을 모은다 ----

def test_an_executed_bel_is_collected():
    p = _pane()
    p.feed(b"hello\x07")
    assert p.take_alerts() == [("bell", "", "")]
    assert p.take_alerts() == [], "걷은 것은 다시 안 나온다"


def test_bells_between_takes_count_once():
    p = _pane()
    p.feed(b"\x07\x07\x07")
    assert p.take_alerts() == [("bell", "", "")]


def test_a_title_osc_ended_by_bel_is_not_a_bell():
    """셸은 프롬프트마다 `ESC]0;제목 BEL` 을 낸다 — 그것을 벨로 세면 알림이 프롬프트마다 뜬다."""
    p = _pane()
    p.feed(b"\x1b]0;user@host: ~\x07\x1b]7;file://h/tmp\x07")
    assert p.take_alerts() == []


def test_a_bel_on_the_alt_screen_is_collected():
    p = _pane()
    p.feed(b"\x1b[?1049h\x07")
    assert p.take_alerts() == [("bell", "", "")]


def test_osc9_and_osc777_are_collected():
    p = _pane()
    p.feed("\x1b]9;빌드 끝\x07".encode("utf-8"))
    p.feed(b"\x1b]777;notify;make;done; 0 errors\x1b\\")
    assert p.take_alerts() == [("osc", "", "빌드 끝"), ("osc", "make", "done; 0 errors")]


def test_pending_alerts_are_capped():
    p = _pane()
    for i in range(ALERT_MAX_PENDING + 5):
        p.feed(("\x1b]9;n%d\x07" % i).encode())
    got = p.take_alerts()
    assert len(got) == ALERT_MAX_PENDING
    assert got[-1] == ("osc", "", "n%d" % (ALERT_MAX_PENDING + 4)), "최근 것이 남는다"


def test_parse_rejects_non_alerts():
    assert parse_osc_alert("9", "4;1;50") is None          # ConEmu 진행 표시
    assert parse_osc_alert("9", "9;C:\\") is None           # ConEmu cwd
    assert parse_osc_alert("9", "") is None
    assert parse_osc_alert("777", "pytmux;cc-title;k;a2V5") is None   # claude 표식
    assert parse_osc_alert("777", "notify;;") is None
    assert parse_osc_alert("7", "file://h/x") is None
    # 숫자로 시작해도 `;` 가 안 붙으면 글이다.
    assert parse_osc_alert("9", "3 tests failed") == ("", "3 tests failed")


def test_parse_strips_control_characters():
    """이 글은 정본 TUI 가 바깥 단말에 OSC 로 되쓴다 — ESC 가 남으면 주입 통로다."""
    title, body = parse_osc_alert("777", "notify;a\x1b]52;c;x\x07b;c\x9bd")
    assert "\x1b" not in title + body and "\x07" not in title + body
    assert "\x9b" not in body
    _t, long_body = parse_osc_alert("9", "x" * 5000)
    assert len(long_body) == ALERT_BODY_MAX


# ---- 서버: 걷어 광고한 클라에게 ----

class _Client:
    def __init__(self, caps=()):
        self.caps = tuple(caps)


class _Sess:
    def __init__(self, tabs, active=0):
        self.tabs = tabs
        self.active_index = active
        self.popup = None

    @property
    def active_window(self):
        return self.tabs[self.active_index].window


def _two_tabs():
    front, back = _pane(), _pane()
    tabs = [Tab(0, "front", Window(front)), Tab(1, "back", Window(back))]
    return _Sess(tabs), front, back


def test_only_the_viewed_tab_bell_goes_out():
    """뒷탭 벨은 status `bell` 가장자리가 나른다 — 여기서도 보내면 같은 벨이 두 번 뜬다.
    뒷탭의 OSC 알림은 보낸다(앱이 명시적으로 요청한 것이다)."""
    sess, front, back = _two_tabs()
    front.feed(b"\x07")
    back.feed(b"\x07\x1b]9;back done\x07")
    got = serveralert.collect(sess)
    assert [(m["pane"], m["kind"], m["tab"], m["body"]) for m in got] == [
        (front.id, "bell", "front", ""), (back.id, "osc", "back", "back done")]
    assert back.take_alerts() == [], "뒷탭 벨도 걷는다(쌓아 두지 않는다)"


def test_monitor_bell_off_silences_the_viewed_tab_bell():
    sess, front, _back = _two_tabs()
    sess.tabs[0].monitor_bell = False
    front.feed(b"\x07")
    assert serveralert.collect(sess) == []


def test_only_advertised_clients_get_it():
    sess, front, _back = _two_tabs()
    front.feed(b"\x07")
    yes, no = _Client(("alert",)), _Client(("cwd",))
    frames = {yes: [], no: []}
    serveralert.append_frames(frames, [yes, no], sess, lambda m: m)
    assert len(frames[yes]) == 1 and frames[no] == []
    assert frames[yes][0]["t"] == "alert"


def test_dropped_when_nobody_advertised():
    sess, front, _back = _two_tabs()
    front.feed(b"\x07")
    serveralert.append_frames({}, [_Client(("cwd",))], sess, lambda m: m)
    assert front.take_alerts() == []


def test_flush_calls_the_appender():
    """**호출 제거** 뮤테이션 — flush 루프에서 이 줄을 지워도 위 시험은 전부 통과한다."""
    import ast
    import inspect

    from pytmuxlib import serverio
    tree = ast.parse(inspect.getsource(serverio))
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "append_frames"
             and isinstance(n.func.value, ast.Name) and n.func.value.id == "serveralert"]
    assert len(calls) == 1, "flush 가 부르는 자리가 정확히 하나여야 한다"


def test_the_cap_is_advertised():
    assert "alert" in protocol.CLIENT_CAPS


async def test_a_bell_on_an_isolated_server_reaches_the_client():
    """관문 — 격리 서버(harness.server_only)의 실제 flush 루프를 돌린다. 보고 있는 탭 패널에
    BEL 을 먹이고 `alert` 프레임이 오는지 본다. 광고 안 한 클라에는 안 온다(대조군)."""
    import asyncio
    import contextlib
    import time as _time

    from pytmuxlib import ipc
    from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg

    async def hello(caps):
        r, w = await ipc.open_connection(sock)
        await write_msg(w, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                            "token": srv.auth_token, "caps": caps})
        return r, w

    async def alerts(reader, seconds):
        got = []
        end = _time.monotonic() + seconds
        while _time.monotonic() < end:
            try:
                m = await asyncio.wait_for(read_msg(reader),
                                           max(0.01, end - _time.monotonic()))
            except asyncio.TimeoutError:
                break
            if m is None:
                break
            got += [fr for fr in (m.get("frames") or ([m] if m.get("t") else []))
                    if fr.get("t") == "alert"]
            if got:
                break
        return got

    srv, task, sock = await harness.server_only()
    writers = []
    try:
        sess = srv.ensure_default_session(80, 24)
        front = Pane(pid=0, fd=-1, cols=80, rows=24)
        sess.tabs.append(Tab(len(sess.tabs), "front", Window(front)))
        sess.active_index = len(sess.tabs) - 1     # 그 탭을 «보고 있다»
        r1, w1 = await hello(["alert"])
        r2, w2 = await hello(["cwd"])
        writers += [w1, w2]
        # 두 연결이 서버에 붙은 뒤에 울린다(고정 대기 대신 조건 대기 — test_wait_convention).
        await harness.wait_for(lambda: len(srv.clients) >= 2)
        assert len(srv.clients) >= 2, "두 연결이 서버에 안 붙었다: %d" % len(srv.clients)
        front.feed(b"\x07")
        got = await alerts(r1, 5)
        assert got, "격리 서버에서 울린 벨이 alert 프레임으로 안 나갔다"
        assert (got[0]["pane"], got[0]["kind"], got[0]["tab"]) == (front.id, "bell", "front")
        assert await alerts(r2, 0.5) == [], "광고 안 한 클라에도 갔다"
    finally:
        for w in writers:
            with contextlib.suppress(Exception):
                w.close()
        await harness.teardown(srv, task, sock)


# ---- 정본 TUI: 바깥 단말에 되쓴다(패스스루) ----

class _App:
    def __init__(self, on):
        self.desktop_notify = on
        self.out = []

    def _term_write(self, s):
        self.out.append(s)


def test_tui_passes_bell_and_osc_through_when_on():
    app = _App(True)
    clientalert.on_alert(app, {"t": "alert", "kind": "bell"})
    clientalert.on_alert(app, {"t": "alert", "kind": "osc", "title": "", "body": "hi"})
    clientalert.on_alert(app, {"t": "alert", "kind": "osc", "title": "a;b", "body": "c;d"})
    assert app.out == ["\a", "\x1b]9;hi\x1b\\", "\x1b]777;notify;a,b;c;d\x1b\\"]


def test_tui_writes_nothing_when_off():
    app = _App(False)
    clientalert.on_alert(app, {"t": "alert", "kind": "bell"})
    clientalert.on_alert(app, {"t": "alert", "kind": "osc", "body": "hi"})
    assert app.out == []


def test_tui_scrubs_an_untrusted_upstream():
    """원격 보기 상류는 신뢰 불가 — 서버가 걷었더라도 클라가 한 번 더 막는다."""
    seq = clientalert.term_sequence({"kind": "osc", "title": "", "body": "x\x1b]52;c;AA\x07"})
    assert seq.count("\x1b") == 2 and "\x07" not in seq  # 여는 OSC + 닫는 ST 뿐


def test_tui_dispatch_routes_alert():
    """**호출 제거** 뮤테이션 — `_dispatch` 에서 부르는 줄을 지우면 위 셋은 그대로 통과한다."""
    import inspect

    from pytmuxlib import client
    src = inspect.getsource(client)
    assert 't == "alert"' in src and "clientalert.on_alert(self, msg)" in src

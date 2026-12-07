"""정본 클라가 **제 손으로** 서버를 비우면 재접속 없이 `msg.server_terminated` 로 끝난다(pytmux-835).

짝: `test_blackbox_requester_bye.py` 는 같은 결함을 와이어에서 잰다(요청 클라가 `bye` 를 받는가).
여기서는 그 와이어가 **사용자에게** 어떻게 보이는가를 잰다 — 진짜 서버(in-process) + 진짜 Textual 클라.

종전: 마지막 창을 닫은 클라만 `bye` 없이 EOF 를 봤다 → `_ending` 가 안 서 있으니 EOF 를 «드롭» 으로
읽고 `_reconnect_after_drop` 을 부르고, 서버가 이미 물러났으니 실패해 `msg.server_lost`(«외부에서
강제 종료됐는지 확인») 로 끝났다. 제 손으로 닫은 사용자에게 엉뚱한 원인을 의심하게 한 것이다.

호출부까지 단언한다(값을 만드는 i18n 만 보면 인자를 지워도 통과): `exit` 를 가로채 실제로 실린
문구를 보고, 재접속 함수를 가로채 **불리지 않았음**을 본다. 판정은 reader 태스크가 EOF 를 처리하고
**끝난 뒤**에 한다(끝나기 전에 보면 «아직 재접속을 안 불렀다» 와 «안 부른다» 를 못 가른다).

뮤테이션 반증: `serverio._notify_no_sessions` 의 동기 write 를 종전 `_spawn(_send_to(...))` 으로
되돌리면 문구가 `msg.server_lost` 가 되고 재접속이 불려 운다(pytmux-835 보고).
"""
import harness  # noqa: F401 (경로 설정)
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import i18n


async def _closing_the_last_window_from_the_client(action: str):
    srv, task, sock = await server_only()
    app = make_app(sock)
    calls, tried, done = [], [], []
    orig_reader = app._reader_task

    async def _reader(reader, gen):
        try:
            await orig_reader(reader, gen)
        finally:
            done.append(gen)

    async def _record_reconnect(*_a, **_k):
        tried.append(1)
        return False                       # 서버는 이미 물러났다 — 실제로도 실패한다

    # 인스턴스 속성은 run_test 가 _start_reader 를 부르기 **전에** 건다(그때 조회된다).
    app._reader_task = _reader
    app._reconnect_after_drop = _record_reconnect
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            assert await wait_until(pilot, lambda: srv.clients and app.layout.get("panes"),
                                    timeout=10), "선행 조건: 클라가 붙어 레이아웃을 받아야"
            app.exit = lambda *a, **k: calls.append(k.get("message"))
            # 서버의 지연 shutdown(call_later 0.2초)은 loop.stop() 으로 끝난다 — in-process 라
            # 그 루프가 이 시험의 루프다. 그래서 이 서버 객체에서는 **끝까지** 무력화해 둔다
            # (블록으로 가두면 블록이 끝난 뒤 늦게 도는 콜백이 진짜 shutdown 을 부른다).
            # 정리는 teardown 이 한다. 모듈 전역이 아니라 이 시험이 만든 객체라 새지 않는다.
            srv.shutdown = lambda: None
            gen = app._conn_gen
            app.send_cmd(action)
            assert await wait_until(pilot, lambda: gen in done, timeout=15), (
                f"{action}: 서버가 비었는데 클라 reader 가 EOF 로 끝나지 않았다")
            assert not srv.running, f"{action}: 서버가 비지 않았다(시험 전제)"
            assert calls == [i18n.t("msg.server_terminated")], (
                f"{action}: 제 손으로 서버를 비운 클라가 «의도된 종료» 로 안 끝났다: {calls!r}")
            assert not tried, f"{action}: bye 없는 EOF 를 드롭으로 읽어 재접속을 불렀다"
            del app.exit                    # 클래스 메서드 복원(teardown 정상화)
    finally:
        app.__dict__.pop("_reconnect_after_drop", None)
        app.__dict__.pop("_reader_task", None)
        await teardown(srv, task, sock)


async def test_closing_the_last_window_ends_with_server_terminated_not_reconnect():
    await _closing_the_last_window_from_the_client("kill_window")


async def test_kill_server_from_the_client_ends_with_server_terminated_not_reconnect():
    await _closing_the_last_window_from_the_client("kill_server")

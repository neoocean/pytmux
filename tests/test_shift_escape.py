"""pytmux-972 — 정본 클라가 호스트 단말에 Shift+마우스를 달라고 한다(XTSHIFTESCAPE).

Ghostty 의 기본값은 Shift+마우스를 단말 자신의 선택에 쓰고 앱에 안 보낸다. 그런데
pytmux 에서 Shift+끌기는 «마우스를 켠 패널 앱에 넘김»(`mouse-drag-copy on`)이나 «복사»
(`shift`) 몸짓이라, 요청하지 않으면 그 끌기가 한 바이트도 안 온다(2026-12-17 실측).
판정과 **호출부**(마운트 때 `CSI > 1 s` · 드라이버가 멈추기 전에 `CSI > 0 s` · 옵션을
고치면 맞춰 켜고 끔)를 함께 잰다 — 판정만 재면 호출을 지워도 초록이다.
"""
import harness  # noqa: F401  (경로 설정)
from harness import make_app, patched, server_only, teardown, wait_until

from pytmuxlib.clientutil import SHIFT_ESCAPE_OFF, SHIFT_ESCAPE_ON, shift_escape_wanted

_STOP = "<driver.stop_application_mode>"


def test_wanted_only_when_shift_is_a_pytmux_gesture():
    assert shift_escape_wanted(True, "on") is True
    assert shift_escape_wanted(True, "shift") is True
    # 대조군 — Shift 가 pytmux 의 몸짓이 아니면 단말의 선택으로 남긴다
    assert shift_escape_wanted(True, "off") is False
    assert shift_escape_wanted(False, "on") is False
    assert shift_escape_wanted(False, "shift") is False


async def _run(body=None):
    """앱을 올렸다 내리며 드라이버에 쓴 것을 모은다. body(app, wrote) 는 마운트 뒤에 돈다."""
    from textual.drivers import headless_driver
    wrote = []
    hd = headless_driver.HeadlessDriver
    with patched(hd, write=lambda self, data: wrote.append(data),
                 stop_application_mode=lambda self: wrote.append(_STOP)):
        srv, task, sock = await server_only()
        app = make_app(sock)
        try:
            async with app.run_test(size=(100, 30)) as pilot:
                assert await wait_until(pilot, lambda: app.layout.get("panes")), \
                    "첫 레이아웃이 안 왔다"
                mounted = list(wrote)
                if body is not None:
                    body(app, wrote)
        finally:
            await teardown(srv, task, sock)
    return mounted, wrote


async def test_client_requests_shift_on_mount_and_releases_before_driver_stops():
    mounted, wrote = await _run()
    assert mounted.count(SHIFT_ESCAPE_ON) == 1, f"마운트 때 CSI > 1 s 를 안 썼다: {mounted!r}"
    assert SHIFT_ESCAPE_OFF in wrote, "내릴 때 CSI > 0 s 를 안 썼다(단말에 요청이 남는다)"
    assert _STOP in wrote, "드라이버 멈춤이 안 불렸다(시험 전제)"
    assert wrote.index(SHIFT_ESCAPE_OFF) < wrote.index(_STOP), \
        "CSI > 0 s 가 드라이버 멈춤 뒤에 나갔다"


async def test_option_changes_toggle_the_request_once_each():
    def body(app, wrote):
        wrote.clear()
        app.apply_option("mouse-drag-copy", "off")
        assert wrote == [SHIFT_ESCAPE_OFF], wrote
        app.apply_option("mouse-drag-copy", "off")
        assert wrote == [SHIFT_ESCAPE_OFF], "같은 값을 다시 썼다"
        app.apply_option("mouse-drag-copy", "shift")
        assert wrote == [SHIFT_ESCAPE_OFF, SHIFT_ESCAPE_ON], wrote
        app.apply_option("mouse", "off")
        assert wrote == [SHIFT_ESCAPE_OFF, SHIFT_ESCAPE_ON, SHIFT_ESCAPE_OFF], wrote
        app.apply_option("mouse", "on")
        assert wrote[-1] == SHIFT_ESCAPE_ON, wrote
    await _run(body)


async def test_released_request_is_not_released_twice():
    """끈 채로 내리면 `CSI > 0 s` 를 또 쓰지 않는다(이미 돌려줬다)."""
    def body(app, wrote):
        app.apply_option("mouse", "off")
        wrote.clear()
    _mounted, wrote = await _run(body)
    assert SHIFT_ESCAPE_OFF not in wrote, wrote

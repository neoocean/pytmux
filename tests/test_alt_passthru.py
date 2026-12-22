"""pytmux-688 — Windows+ssh(ConPTY) 클라가 바깥 단말에 대체 화면을 따로 알린다.

office1 의 conhost 는 Textual 의 `ESC[?1049h` 를 삼키고 `?1047h`·`?47h` 는 넘긴다(2026-12-01 실측).
대체 화면 진입을 못 본 Warp 는 pytmux 를 평범한 출력 블록으로 그려 맨 윗줄(탭바)을 가렸다.
처음 고침(86779)은 `?1047h` 를 썼는데 Warp 는 그것을 무시했다 — `?47h` 라야 바뀐다(2026-12-22 실측).
여기서는 판정 함수와 **호출부**(마운트 때 `?47h` · 내릴 때 `?47l`)를 함께 잰다 —
판정만 재면 호출을 지워도 초록이다."""
import contextlib
import os

import harness  # noqa: F401  (경로 설정)
from harness import make_app, patched, server_only, teardown, wait_until

from pytmuxlib.clientutil import (ALT_SCREEN_PASSTHRU_OFF, ALT_SCREEN_PASSTHRU_ON,
                                  alt_screen_passthrough)


def test_passthrough_uses_mode_47_which_warp_honours():
    """Warp 는 `?1047h` 를 대체 화면으로 안 받는다(2026-12-22 실측) — `?47` 이어야 한다.
    `?1049` 는 conhost 가 삼키니 쓸모가 없다."""
    assert ALT_SCREEN_PASSTHRU_ON == "\x1b[?47h"
    assert ALT_SCREEN_PASSTHRU_OFF == "\x1b[?47l"


def test_passthrough_only_for_windows_inside_ssh():
    ssh = {"SSH_CONNECTION": "1.2.3.4 5 6.7.8.9 22"}
    assert alt_screen_passthrough("win32", ssh) is True
    assert alt_screen_passthrough("win32", {"SSH_TTY": "windows-pty"}) is True
    # 대조군 — 로컬 Windows 와 ssh 안의 POSIX 는 `?1049h` 가 그대로 간다
    assert alt_screen_passthrough("win32", {}) is False
    assert alt_screen_passthrough("darwin", ssh) is False
    assert alt_screen_passthrough("linux", ssh) is False
    # 환경변수가 판정을 덮는다
    assert alt_screen_passthrough("linux", {"PYTMUX_ALT_PASSTHRU": "1"}) is True
    assert alt_screen_passthrough("win32", dict(ssh, PYTMUX_ALT_PASSTHRU="0")) is False
    # 모르는 값은 무시하고 판정으로 간다
    assert alt_screen_passthrough("win32", dict(ssh, PYTMUX_ALT_PASSTHRU="yes")) is True


@contextlib.contextmanager
def _env(name, value):
    old = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old


_STOP = "<driver.stop_application_mode>"   # 드라이버가 `?1049l` 을 쓰는 자리


async def _run_and_record(flag):
    """`PYTMUX_ALT_PASSTHRU=flag` 로 앱을 올렸다 내리며 드라이버에 쓴 것을 모은다."""
    from textual.drivers import headless_driver
    wrote = []
    hd = headless_driver.HeadlessDriver
    with _env("PYTMUX_ALT_PASSTHRU", flag), \
            patched(hd, write=lambda self, data: wrote.append(data),
                    stop_application_mode=lambda self: wrote.append(_STOP)):
        srv, task, sock = await server_only()
        app = make_app(sock)
        try:
            async with app.run_test(size=(100, 30)) as pilot:
                assert await wait_until(pilot, lambda: app.layout.get("panes")), \
                    "첫 레이아웃이 안 왔다"
                mounted = list(wrote)
        finally:
            await teardown(srv, task, sock)
    return mounted, wrote


async def test_client_announces_alt_screen_on_mount_and_restores_on_exit():
    mounted, wrote = await _run_and_record("1")
    assert ALT_SCREEN_PASSTHRU_ON in mounted, "마운트 때 ?47h 를 안 썼다"
    assert ALT_SCREEN_PASSTHRU_OFF in wrote, "내릴 때 ?47l 을 안 썼다"
    assert wrote.index(ALT_SCREEN_PASSTHRU_OFF) > wrote.index(ALT_SCREEN_PASSTHRU_ON)
    # ★ 순서 — 드라이버가 `?1049l` 을 쓰기 **전에** 바깥을 본 화면으로 돌려야 한다
    # (Textual 8 은 드라이버를 멈춘 뒤에 Unmount 를 보낸다 — on_unmount 에서 쓰면 늦다).
    assert _STOP in wrote, "드라이버 멈춤이 안 불렸다(시험 전제)"
    assert wrote.index(ALT_SCREEN_PASSTHRU_OFF) < wrote.index(_STOP), \
        "?47l 이 드라이버 멈춤(?1049l) 뒤에 나갔다"


async def test_client_leaves_alt_screen_alone_when_not_needed():
    _mounted, wrote = await _run_and_record("0")
    assert ALT_SCREEN_PASSTHRU_ON not in wrote
    assert ALT_SCREEN_PASSTHRU_OFF not in wrote


# ── pytmux-734 — 하드웨어 커서의 보임을 패널 커서에 맞춘다 ─────────────────────────
# ConPTY 는 숨긴 커서(`?25l`)의 이동을 바깥으로 안 보낸다(2026-12-04 office1 실측). 숨긴 채로
# 두면 바깥 커서가 줄 끝(줄바꿈 대기)에 남고, 맥 Terminal.app 은 IME 조합 글자를 거기 그리다
# 크래시했다. 그래서 Windows+ssh 판정일 때는 패널 커서가 보이면 `?25h` 를 쓴다.
_SHOW, _HIDE = "\x1b[?25h", "\x1b[?25l"


async def test_passthru_client_shows_hw_cursor_where_the_pane_cursor_is():
    mounted, wrote = await _run_and_record("1")
    # 셸 패널은 커서를 보인다 → 첫 레이아웃이 그려질 때까지 `?25h` 가 나가야 한다
    assert _SHOW in mounted, "패널 커서가 보이는데 하드웨어 커서를 안 보였다(?25h 없음)"
    # 같은 값이면 다시 안 쓴다 — 프레임마다 `?25h` 를 흘리지 않는다
    assert mounted.count(_SHOW) == 1, f"?25h 를 {mounted.count(_SHOW)}번 썼다"


async def test_hw_cursor_follows_pane_cursor_visibility():
    """패널이 커서를 숨기면(`_active_cursor_xy is None`) 다시 숨기고, 보이면 다시 보인다."""
    from textual.drivers import headless_driver
    wrote = []
    hd = headless_driver.HeadlessDriver
    with _env("PYTMUX_ALT_PASSTHRU", "1"), \
            patched(hd, write=lambda self, data: wrote.append(data)):
        srv, task, sock = await server_only()
        app = make_app(sock)
        try:
            async with app.run_test(size=(100, 30)) as pilot:
                assert await wait_until(pilot, lambda: app.layout.get("panes"))
                assert await wait_until(pilot, lambda: _SHOW in wrote)
                wrote.clear()
                app._sync_hw_cursor(False)
                assert wrote == [_HIDE]
                app._sync_hw_cursor(False)
                assert wrote == [_HIDE], "같은 값을 다시 썼다"
                app._sync_hw_cursor(True)
                assert wrote == [_HIDE, _SHOW]
        finally:
            await teardown(srv, task, sock)


async def test_hw_cursor_left_alone_when_not_needed():
    """대조군 — 로컬·POSIX 판정에서는 Textual 의 커서 숨김을 건드리지 않는다."""
    _mounted, wrote = await _run_and_record("0")
    assert _SHOW not in wrote

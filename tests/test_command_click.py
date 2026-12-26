"""Claude 의 `! 명령` 줄 — 올리면 강조 · 누르면 복사 · 끌면 종전 선택(pytmux-1114).

판정(`clientutil.shell_command_at`)의 표는 `gen_spans_fixture.py` 가 뜨고 Rust 적합성이 맞댄다.
여기는 실제 화면 셀 위에서 마우스 사건을 넣어 클라가 하는 일을 잰다.
"""
from unittest.mock import patch

from harness import make_app, server_only, teardown, wait_until
from textual import events

LINES = ["  ! cd /srv/app && bash tools/home1/drill-net.sh --all",
         "    --verbose B", "", "  docs/x.md 를 보라"]
WANT = "! cd /srv/app && bash tools/home1/drill-net.sh --all --verbose B"


def _ev(kind, app, x, y, **mods):
    return kind(app.view, x=x, y=y, delta_x=0, delta_y=0, button=1,
                **{"shift": False, "meta": False, "ctrl": False, **mods})


async def _with_claude(coro, claude="idle"):
    srv, task, sock = await server_only()
    try:
        app = make_app(sock)
        async with app.run_test(size=(62, 14)) as pilot:
            assert await wait_until(pilot, lambda: app.layout and app.layout.get("panes")
                                    and app.view._cells)
            pane = app.layout["active"]
            rect = next(p for p in app.layout["panes"] if p["id"] == pane)
            app.pane_claude = {pane: {"id": pane, "claude": claude}}
            app._dispatch({"t": "screen", "pane": pane, "top": 0,
                           "rows": [[[t, {}]] for t in LINES]})
            app._composite()
            with patch.object(app, "copy_text") as copy, patch.object(app, "send_mouse") as sent:
                await coro(app, rect["x"], rect["y"], copy, sent)
    finally:
        await teardown(srv, task, sock)


def _lit(app, y):
    """그 줄에서 배경까지 칠해진 글."""
    return "".join(s.text for s in app.view.render_line(y)
                   if s.style and s.style.underline and s.style.bgcolor)


async def test_hover_lights_the_whole_command_and_a_click_copies_it():
    async def body(app, x, y, copy, sent):
        view = app.view
        assert _lit(app, y) == ""
        # 둘째 줄(접힌 줄)에 올려도 명령 전체가 켜진다 — 들여쓰기는 안 칠한다.
        view.on_mouse_move(_ev(events.MouseMove, app, x + 6, y + 1))
        assert _lit(app, y) == LINES[0].strip() and _lit(app, y + 1) == LINES[1].strip()
        # 명령 안의 경로 위라도 명령이 답이다.
        for dx, dy in ((30, 0), (6, 1)):
            copy.reset_mock()
            view.on_mouse_down(_ev(events.MouseDown, app, x + dx, y + dy))
            assert not copy.called, "떼기 전에 복사했다 — 끌어 고를 수 없다"
            view.on_mouse_up(_ev(events.MouseUp, app, x + dx, y + dy))
            copy.assert_called_once_with(WANT)
        assert not sent.called, "명령을 누른 것이 앱에도 갔다"
        view.on_mouse_move(_ev(events.MouseMove, app, x + 6, y + 2))
        assert _lit(app, y) == "" == _lit(app, y + 1), "벗어났는데 강조가 남았다"
    await _with_claude(body)


async def test_the_highlight_goes_when_the_text_under_the_pointer_changes():
    async def body(app, x, y, copy, sent):
        app.view.on_mouse_move(_ev(events.MouseMove, app, x + 6, y))
        assert _lit(app, y)
        app._dispatch({"t": "screen", "pane": app.layout["active"], "top": 0,
                       "rows": [[["", {}]], [["새 출력", {}]]]})
        app._composite()
        assert _lit(app, y) == "" == _lit(app, y + 1), "글이 바뀌었는데 강조가 남았다"
    await _with_claude(body)


async def test_dragging_over_a_command_still_selects():
    async def body(app, x, y, copy, sent):
        view = app.view
        view.on_mouse_down(_ev(events.MouseDown, app, x + 4, y))
        view.on_mouse_move(_ev(events.MouseMove, app, x + 12, y))
        assert view._sel is not None, "끌었는데 선택이 안 섰다"
        view.on_mouse_up(_ev(events.MouseUp, app, x + 12, y))
        assert WANT not in [c.args[0] for c in copy.call_args_list]
    await _with_claude(body)


async def test_a_plain_pane_has_no_commands():
    async def body(app, x, y, copy, sent):
        span = app.view._span_at(x + 4, y)
        assert span is None or span[4] != "cmd", span
    await _with_claude(body, claude=None)

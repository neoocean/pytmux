"""접힌 격자의 원본 좌표와 블록 모드 키(pytmux-699)."""
from unittest.mock import call, patch

from textual import events

from test_blocks_select import _seed, _with_app


def _screen(app, pane, mapping, folded, *, alt=False, scr=0, feed=None):
    view = {"map": mapping, "folded": folded}
    (feed or app._dispatch)({"t": "screen", "pane": pane, "top": mapping[0][0],
                   "rows": [[["요약" if first in folded else "원본", {}]]
                            for first, _ in mapping],
                   "view": view, "alt": alt, "scr": scr})
    return view


def _hold_server_frames(app, pane):
    """그 패널로 오는 **실 서버**의 화면·블록 프레임을 버리고, 시험이 직접 먹일 길을 돌려준다.

    ☠ 이 시험들은 클라 상태(대체 화면 여부 · 접힌 뷰 · 블록 목록)를 손으로 세우고 키를 누른다.
    그런데 `_with_app` 은 실 서버에 붙어 있어 셸이 아직 무언가를 그리면 그 패널의 full
    `screen`(alt=False · view 없음)이 아무 때나 와서 세운 상태를 덮는다(pytmux-838 · CI windows
    3.11 「z·Z 중 경고가 한 번뿐」 — 이 상자에서 재니 시험 몸통 140ms 무렵에 실 screen 둘이
    왔고, 서버 패널에 출력을 흘리자 5/5 가 같은 메시지로 붉었다). 재는 것은 «키가 그 상태에서
    어떻게 구나» 라 실 프레임은 잡음이다 — 버려서 시험이 세운 전제를 권위로 삼는다."""
    feed = app._dispatch

    def gate(msg):
        if msg.get("pane") == pane and msg.get("t") in ("screen", "screen-delta", "blocks"):
            return None
        return feed(msg)
    app._dispatch = gate
    return feed


async def test_screen_stores_fold_view_and_delta_or_layout_clears_it():
    async def body(app, pilot, srv):
        pane = app.layout["active"]
        view = _screen(app, pane, [[10, 18], [19, 19]], [10])
        assert app.pane_view[pane] == view
        app._dispatch({"t": "screen-delta", "pane": pane, "rows": []})
        assert app.pane_view[pane] is None

        _screen(app, pane, [[10, 18]], [10])
        app._dispatch({"t": "screen", "pane": pane, "rows": [], "top": 10})
        assert app.pane_view[pane] is None

        _screen(app, pane, [[10, 18]], [10])
        other = pane + 1
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        app._dispatch(dict(app.layout, t="layout", panes=[dict(rect, id=other)], active=other))
        assert pane not in app.pane_view

    await _with_app(body)


async def test_fold_keys_toggle_shell_and_claude_blocks_and_warn_in_alt():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "shell", "state": "done", "start": 4, "end": 9},
            {"cmd": "Claude", "state": "turn", "start": 9, "end": 17},
        ])
        feed = _hold_server_frames(app, pane)
        feed({"t": "screen", "pane": pane, "top": 0, "rows": [], "alt": False})
        app._run_command("select-blocks")
        with patch.object(app, "send_cmd") as send:
            await pilot.press("z")
            _screen(app, pane, [[4, 4], [9, 16], [17, 17]], [9], feed=feed)
            await pilot.press("z")
            await pilot.press("Z")
            feed({"t": "screen", "pane": pane, "top": 0, "rows": [], "alt": False})
            await pilot.press("up", "z")
            # 접기 명령만 센다(pytmux-773 · CI windows 3.11·3.12): 느린 러너에서는 그 창에 클라의
            # 주기 명령(ping 등)이 같은 `send_cmd` 로 끼어들어 목록 전체 비교가 빈 메시지로 붉었다.
            def folds():
                return [c for c in send.call_args_list if c.args[:1] == ("fold",)]
            assert folds() == [
                call("fold", pane=pane, op="set", start=9, folded=True),
                call("fold", pane=pane, op="set", start=9, folded=False),
                call("fold", pane=pane, op="clear"),
                call("fold", pane=pane, op="set", start=4, folded=True),
            ], send.call_args_list
            send.reset_mock()
            feed({"t": "screen", "pane": pane, "top": 0, "rows": [], "alt": True})
            with patch.object(app, "display_message") as notice:
                await pilot.press("z", "Z")
                assert notice.call_count == 2, notice.call_args_list
            assert folds() == [], send.call_args_list

    await _with_app(body)


async def test_drag_across_summary_copies_raw_rows_in_both_directions():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[{"cmd": "shell", "start": 10, "end": 19}])
        _screen(app, pane, [[9, 9], [10, 18], [19, 19]], [10])
        app._composite()
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y, w = rect["x"], rect["y"] + 1, rect["w"]
        assert (pane, y) in app._block_bands
        app.mouse_enabled = True
        app.mouse_drag_copy = True
        app.mouse_drag_threshold = 3

        def mouse(kind, px, py):
            return kind(app.view, x=px, y=py, delta_x=0, delta_y=0, button=1,
                        shift=False, meta=False, ctrl=False)

        with patch.object(app, "send_cmd") as send:
            for start, end, expected in [
                ((x + 2, y), (x + 8, y), (10, 0, 18, w - 1)),
                ((x + 8, y), (x + 2, y), (10, 0, 18, w - 1)),
                ((x + 8, y + 1), (x + 2, y), (10, 0, 19, 8)),
                ((x + 8, y), (x + 2, y - 1), (9, 2, 18, w - 1)),
                ((x + 8, y), (x + 2, y + 2), (10, 0, 19, w - 1)),
            ]:
                app.view.on_mouse_down(mouse(events.MouseDown, *start))
                app.view.on_mouse_move(mouse(events.MouseMove, *end))
                app.view.on_mouse_up(mouse(events.MouseUp, *end))
                y0, x0, y1, x1 = expected
                send.assert_called_once_with("copy_range", pane=pane,
                                             y0=y0, x0=x0, y1=y1, x1=x1)
                send.reset_mock()

            # 한 줄짜리 블록은 first == last 여도 요약 줄이다.
            _screen(app, pane, [[9, 9], [10, 10], [11, 11]], [10])
            app._composite()
            app.view.on_mouse_down(mouse(events.MouseDown, x + 2, y))
            app.view.on_mouse_move(mouse(events.MouseMove, x + 8, y))
            app.view.on_mouse_up(mouse(events.MouseUp, x + 8, y))
            send.assert_called_once_with("copy_range", pane=pane, y0=10, x0=0, y1=10, x1=w - 1)
        app.view.on_mouse_down(mouse(events.MouseDown, x + 2, y))
        app.view.on_mouse_up(mouse(events.MouseUp, x + 2, y))
        assert app._block_pick == (pane, 0)

    await _with_app(body)


async def test_bands_and_pick_use_summary_row_and_folded_move_does_not_scroll():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "earlier", "start": 0, "end": 4},
            {"cmd": "shell", "start": 12, "end": 17},
        ])
        # 아래 `press("up")` 의 await 동안 실 screen 이 접힌 뷰를 지우면 이동이 스크롤로 샌다.
        _screen(app, pane, [[9, 9], [10, 18], [19, 19]], [10], feed=_hold_server_frames(app, pane))
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y = rect["x"], rect["y"]
        app._run_command("select-blocks")
        app._composite()
        assert app._block_bands[pane, y + 1][2] == 1
        assert [bool(app.view._cells[y + i][x][1].reverse) for i in range(3)] == [
            False, True, False]
        with patch.object(app, "send_scroll") as scroll:
            await pilot.press("up")
            assert app._block_pick == (pane, 0)
            scroll.assert_not_called()

    await _with_app(body)


async def test_summary_at_top_suppresses_sticky_bar():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[{"cmd": "shell", "start": 10, "end": 19}])
        app._dispatch({"t": "screen", "pane": pane, "top": 11, "scr": 5,
                       "rows": [], "alt": False})
        app._composite()
        assert pane in app._block_sticky

        # 스티키가 그려질 스크롤 위치를 유지한 채 첫 줄만 요약으로 바꿔 본다.
        _screen(app, pane, [[11, 18], [19, 19]], [11], scr=5)
        app._composite()
        assert pane not in app._block_sticky

    await _with_app(body)

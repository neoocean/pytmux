"""블록 고르기(pytmux-469 · 449 ⑴) — 정본 클라가 블록을 **고르고 강조하고 복사한다**.

# 이 시험이 무엇을 붙드나

이 표면은 GUI 에 먼저 섰고([[pytmux-18]]), 갈림 대장이 그 줄을 **할 일**로 들고 있었다.
[[pytmux-185]] 가 GUI 의 최소 요건으로 못박은 셋이 여기서는 반대 방향으로 걸린다 —
정본이 GUI 와 **같게 굴어야** 한다: 키 반응 · 취소 조건 · 포커스 이동.

⛔ **값을 만드는 함수만 재면 안 된다.** 그 값을 화면에 붙이는 호출을 지워도 통과하는
시험을 이 저장소가 두 번 겪었다(공허 통과). 그래서 아래는 `_composite` 를 실제로 돌려
**셀이 반전됐는지**를 보고, 복사는 **서버로 나간 명령**을 본다.
"""
from unittest.mock import patch

from textual.events import Key

import harness
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import clientfeatures
from pytmuxlib.blocks.segment import row_span


async def _with_app(coro, size=(60, 20)):
    srv, task, sock = await server_only()
    app = make_app(sock)
    try:
        async with app.run_test(size=size) as pilot:
            # 첫 레이아웃이 올 때까지 — 고정 대기는 느린 러너에서 플레이크다(대기 규약).
            assert await wait_until(pilot, lambda: app.layout.get("panes")), \
                "첫 레이아웃이 안 왔다"
            # 셸이 프롬프트를 그려 커서가 0열을 떠날 때까지. 아래 시험들은 패널 왼쪽 위
            # 셀의 반전을 보는데, 셸이 아직 안 떴으면 거기 **커서**(반전)가 있어 블록
            # 강조와 구분이 안 된다 — Windows 인프로세스 spawn 이 비동기가 된 뒤(pytmux-718)
            # 실제로 그 창이 열렸다. 커서가 안 움직이는 셸이면 시한 뒤 그대로 진행한다.
            def _prompted():
                content = app.pane_content.get(app.layout.get("active"))
                cur = content[1] if content else None
                return bool(cur) and cur[0] > 0
            await wait_until(pilot, _prompted)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


def _seed(app, pane=None, blocks=None, top=0, scr=0):
    """그 패널에 블록 목록을 심고 좌표를 세운다. 심은 패널 id 를 돌려준다."""
    pane = pane if pane is not None else app.layout.get("active")
    app._dispatch({"t": "blocks", "pane": pane,
                   "blocks": blocks if blocks is not None else
                   [{"cmd": "ls", "state": "done", "exit": 0, "start": 0, "end": 3},
                    {"cmd": "make", "state": "running", "start": 4}]})
    app.pane_top[pane] = top
    app.pane_scroll[pane] = scr
    return pane


async def test_the_client_asks_the_server_for_blocks():
    """⛔ **여기가 이 슬라이스의 첫 걸음**이다. 정본은 이제껏 `blocks` 능력을 안
    광고했고, 그래서 서버는 프레임을 **한 바이트도** 안 보냈다 — 나머지가 다 있어도
    이 한 줄이 없으면 화면에 아무 일도 안 일어난다.

    ★ 그 능력은 **기능 쪽이 싣는다**(`clientfeatures.caps()` · 종전 `Registry.client_caps`).
    코어 목록에 박으면 기능 코드와 대역폭의 소유가 갈린다."""
    from pytmuxlib import clientfeatures, protocol
    caps = clientfeatures.caps()
    assert "blocks" in caps, f"기능 쪽이 blocks 를 안 광고한다: {caps}"
    assert "blocks" not in protocol.CLIENT_CAPS, (
        "코어 목록에 박으면 blocks/ 를 지워도 프레임이 계속 온다 — 플러그인이 실을 것")


async def test_esc_b_enters_the_mode_and_the_status_bar_says_so():
    """입구와 **취소 조건**. GUI 의 `esc b` 와 같은 자리이고, 나가는 키는 셋 다 같은
    뜻이다(스크롤 모드의 `q`·`Esc`·`Enter` 와 같은 배정).

    ⛔ 배지까지 본다 — 모드가 서 있는데 화면이 아무 말도 안 하면 사용자는 자기가 어느
    모드에 있는지 알 길이 없다(pytmux-467 이 `[prefix]` 에서 세운 근거)."""
    async def body(app, pilot, srv):
        _seed(app)
        await pilot.press("escape")
        await pilot.press("b")
        assert app.mode == "block", "esc b 가 블록 모드를 안 세웠다"
        assert app._block_pick is not None
        segs = []
        clientfeatures.statusbar_badges(app, app.status, segs, 60, 0)
        assert any("[block]" in s.text for s in segs), f"배지가 없다: {segs}"
        # 나가는 키 셋. ⚠ 재진입은 **팔레트 쪽 입구**로 한다 — `esc b` 를 다시 쓰면
        #    방금 나가며 누른 ESC 와 붙어 ESC 오토리핏 디바운스(`_ESC_DEBOUNCE`)에
        #    먹히고, 그건 제품의 의도된 동작이라 시험이 피해 가야 한다. 두 입구가 같은
        #    모드를 세운다는 것도 여기서 함께 재진다.
        for leave in ("escape", "enter", "q"):
            if app.mode != "block":
                app._run_command("select-blocks")
            assert app.mode == "block", f"{leave} 회차: 재진입 실패"
            await pilot.press(leave)
            assert app.mode == "normal", f"{leave} 로 안 나갔다"
            assert app._block_pick is None, f"{leave} 로 나갔는데 고른 자리가 남았다"
    await _with_app(body)


async def test_the_first_pick_is_the_last_block_and_arrows_walk_it():
    """첫 선택이 **마지막 블록**인 이유: 방금 친 명령의 출력을 집으려는 것이 이 기능의
    첫 쓰임이고 그것이 목록의 끝이다. `↓` 가 더 최근 — 화면에서 아래로 가는 것과 같은
    방향이라야 손이 안 어긋난다(GUI `block_key` 와 같은 배정).

    ⛔ 끝에서 더 가려 해도 **감기지 않는다**. 감기면 `↑` 을 길게 눌렀을 때 선택이
    목록 끝으로 튀어, 복사한 것이 보고 있던 것과 달라진다."""
    async def body(app, pilot, srv):
        pane = _seed(app)
        await pilot.press("escape")
        await pilot.press("b")
        assert app._block_pick == (pane, 1), "첫 선택은 마지막 블록"
        await pilot.press("up")
        assert app._block_pick == (pane, 0)
        await pilot.press("up")
        assert app._block_pick == (pane, 0), "맨 위에서 더 위로 안 감긴다"
        await pilot.press("down")
        assert app._block_pick == (pane, 1)
        await pilot.press("down")
        assert app._block_pick == (pane, 1), "맨 아래에서 더 아래로 안 감긴다"
    await _with_app(body)


async def test_arrows_send_scroll_for_offscreen_prompts_only():
    async def body(app, pilot, srv):
        pane = app.layout["active"]
        height = next(p["h"] for p in app.layout["panes"] if p["id"] == pane)
        top = 10
        starts = (5, top, top + height - 1, top + height)
        _seed(app, pane, [{"cmd": "ls", "state": "done", "start": row} for row in starts],
              top=top, scr=height)
        app._run_command("select-blocks")

        with patch("pytmuxlib.client.write_msg") as write:
            # 초기 리사이즈 응답이 심어 둔 좌표를 덮기 전에 키를 처리한다.
            app.on_key(Key("up", None))
            app.on_key(Key("up", None))
            assert app._block_pick == (pane, 1)
            assert not any(c.args[1]["t"] == "scroll" for c in write.call_args_list)

            for key in ("up", "down", "down", "down"):
                app.on_key(Key(key, None))
            assert app._block_pick == (pane, 3)
            sent = [c.args[1] for c in write.call_args_list if c.args[1]["t"] == "scroll"]
            assert sent == [
                {"t": "scroll", "pane": pane, "delta": 5},
                {"t": "scroll", "pane": pane, "delta": -height},
            ], sent
    await _with_app(body)


async def test_scroll_b_selects_the_block_containing_the_top_row():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "ls", "state": "done", "start": 2, "end": 8},
            {"cmd": "make", "state": "running", "start": 12},
        ], top=8, scr=10)
        app.mode = "scroll"
        app.on_key(Key("b", "b"))
        assert app.mode == "scroll"
        assert getattr(app, "_block_pick", None) is None

        app.pane_top[pane] = 5
        app.on_key(Key("b", "b"))
        assert app.mode == "block"
        assert app._block_pick == (pane, 0)
    await _with_app(body)


async def test_keys_that_are_not_ours_do_not_reach_the_shell():
    """⛔ **모드 안의 글자를 패널로 흘리지 않는다.** 흘리면 블록을 고르는 동안 친 글자가
    셸에 찍힌다 — 정본의 esc·스크롤 모드와 같은 규율이고 GUI 도 같다."""
    async def body(app, pilot, srv):
        _seed(app)
        sent = []
        app.send_input = lambda data: sent.append(data)
        await pilot.press("escape")
        await pilot.press("b")
        for key in ("x", "z", "left", "right", "tab"):
            await pilot.press(key)
        assert sent == [], f"블록 모드에서 패널로 샜다: {sent}"
        assert app.mode == "block", "우리 것 아닌 키가 모드를 풀어선 안 된다"
    await _with_app(body)


async def test_an_empty_pane_says_why_instead_of_entering():
    """빈 목록에서 모드에 들여보내면 배지만 켜진 채 키가 통째로 죽는다 — 사용자에게는
    "고장났다"로 보이고 진짜 원인(셸 통합)은 화면 어디에도 안 적혀 있다.

    ⚠ **그 한 줄이 패널마다 달라야 한다**(pytmux-21). Claude 패널에서 "셸 통합을 켜라"고
    말하면 **고칠 수 없는 것을 고치라는 안내**가 된다 — Claude 는 OSC 를 안 보낸다."""
    async def body(app, pilot, srv):
        seen = []
        app.display_message = lambda text, **kw: seen.append(text)
        await pilot.press("escape")
        await pilot.press("b")
        assert app.mode == "normal", "빈 패널에서 모드에 들어갔다"
        assert seen and "OSC 133" in seen[-1], f"셸 문구가 아니다: {seen}"
        _seed(app, blocks=[], top=10)
        app.is_claude_pane = lambda pid: True
        app._run_command("select-blocks")
        assert app.mode == "normal"
        assert "OSC 133" not in seen[-1] and "transcript" not in seen[-1] and seen[-1] != seen[0], (
            f"Claude 패널인데 셸 통합 안내가 나왔다: {seen[-1]}")
    await _with_app(body)


async def test_an_empty_claude_pane_with_no_scrollback_mentions_transcript():
    async def body(app, pilot, srv):
        _seed(app, blocks=[])
        app.is_claude_pane = lambda pid: True
        seen = []
        app.display_message = lambda text, **kw: seen.append(text)

        app._run_command("select-blocks")

        assert app.mode == "normal"
        assert seen and "transcript" in seen[-1], seen
    await _with_app(body)


async def test_the_picked_block_is_actually_inverted_on_screen():
    """⛔ **호출부까지 잰다.** `row_span` 만 재면 강조를 붙이는 훅을 지워도 통과한다 —
    이 저장소가 두 번 겪은 공허 통과다. 그래서 `_composite` 를 돌려 **셀**을 본다."""
    async def body(app, pilot, srv):
        pane = _seed(app)
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        app._composite()
        before = app.view._cells[rect["y"]][rect["x"]][1]
        await pilot.press("escape")
        await pilot.press("b")
        await pilot.press("up")            # 0..3 행 블록(뷰포트 안)
        app._composite()
        after = app.view._cells[rect["y"]][rect["x"]][1]
        assert bool(after.reverse) and not bool(before.reverse), (
            f"고른 블록이 화면에서 안 밝다: {before!r} → {after!r}")
        # 블록 밖(4행 이후)은 그대로다 — 안 그러면 패널 전체가 밝아진 것이다.
        outside = app.view._cells[rect["y"] + 5][rect["x"]][1]
        assert not bool(outside.reverse), "블록 밖까지 밝다"
    await _with_app(body)


async def test_the_highlight_follows_the_scroll_and_is_clipped_to_the_pane():
    """블록은 스크롤백 좌표라 화면보다 길 수 있다(수백 줄짜리 빌드 로그가 흔하다).
    안 자르면 강조가 패널 밖으로 새어 이웃 패널·크롬 위에 그려진다."""
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[{"cmd": "build", "state": "done",
                                   "start": 0, "end": 10000}], top=5000)
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        await pilot.press("escape")
        await pilot.press("b")
        app._composite()
        H = len(app.view._cells)
        for y in range(H):
            inside = rect["y"] <= y < rect["y"] + rect["h"]
            got = bool(app.view._cells[y][rect["x"]][1].reverse)
            assert got == inside, f"{y}행: 패널 안={inside} 인데 반전={got}"
        # 통째로 화면 위로 지나간 블록은 아무것도 안 그린다(선택이 풀린 것은 아니다).
        app.pane_top[pane] = 99999
        app._composite()
        assert not any(bool(app.view._cells[y][rect["x"]][1].reverse)
                       for y in range(H)), \
            "화면 밖 블록을 그렸다"
        assert app._block_pick is not None, "화면 밖이라고 선택이 풀리면 안 된다"
    await _with_app(body)


async def test_copy_goes_through_the_same_path_as_a_drag_copy():
    """**드래그 복사와 같은 길**이라야 한다 — 같은 `copy_range` 를 보내고 회신이 오면
    접힘 되돌리기·클립보드·"N자 복사됨" 한 줄까지 그 경로가 그대로 한다. 여기서 따로
    클립보드를 건드리면 두 복사가 서로 다른 규칙(`copy-unwrap`)을 타기 시작한다."""
    async def body(app, pilot, srv):
        pane = _seed(app)
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        await pilot.press("escape")
        await pilot.press("b")
        await pilot.press("up")
        await pilot.press("ctrl+c")
        assert sent, "복사가 서버에 아무것도 안 청했다"
        action, kw = sent[-1]
        assert action == "copy_range", action
        # 끝은 와이어 `end`(3) **한 줄 앞**이다 — 그 줄은 다음 프롬프트 줄이라 딸려 오면
        # 안 된다(`segment.row_span` · 네이티브 클라와 같은 답).
        assert (kw["pane"], kw["y0"], kw["y1"]) == (pane, 0, 2), kw
        # 블록은 **줄 단위**라 열은 패널 폭 끝까지다.
        assert (kw["x0"], kw["x1"]) == (0, rect["w"] - 1), kw
        assert app._copy_unwrap_geom == (rect["w"], 0), "접힘 되돌리기 기하가 없다"
    await _with_app(body)


async def test_y_p_and_r_copy_the_expected_rows_of_a_claude_turn():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"state": "turn", "start": 2, "body": 5, "end": 9},
        ])
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        await pilot.press("escape", "b")
        with patch.object(app, "send_cmd") as send:
            for key, y0, y1 in (("y", 2, 8), ("p", 2, 4), ("r", 5, 8)):
                await pilot.press(key)
                send.assert_called_once_with("copy_range", pane=pane,
                                             y0=y0, x0=0, y1=y1, x1=rect["w"] - 1)
                send.reset_mock()
    await _with_app(body)


async def test_partial_copy_warns_when_the_block_has_no_body():
    from pytmuxlib import i18n

    async def body(app, pilot, srv):
        _seed(app, blocks=[{"cmd": "ls", "state": "done", "start": 0, "end": 3}])
        await pilot.press("escape", "b")
        with (patch.object(app, "send_cmd") as send,
              patch.object(app, "display_message") as notice):
            for key in ("p", "r"):
                await pilot.press(key)
                send.assert_not_called()
                notice.assert_called_once_with(i18n.t("blocks.no_body"), severity="warn")
                notice.reset_mock()
    await _with_app(body)


async def test_slash_search_sends_the_selected_block_rows():
    async def body(app, pilot, srv):
        _seed(app, blocks=[
            {"state": "done", "start": 20, "end": 24},
            {"state": "done", "start": 24, "end": 28},
        ], top=20)
        with patch.object(app, "send_cmd") as send:
            for keys, y0 in (((), 24), (("shift+up",), 20)):
                app._run_command("select-blocks")
                await pilot.press(*keys, "slash", "x", "enter")
                assert app.mode == "scroll"
                send.assert_called_once_with("search", query="x", direction="up", y0=y0, y1=27)
                send.reset_mock()
            app._run_command("select-blocks")
            await pilot.press("slash", "escape")
            send.assert_not_called()
            assert app.mode == "scroll"
    await _with_app(body)


async def test_shift_arrows_extend_and_shrink_the_copied_block_range():
    from pytmuxlib import i18n

    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"state": "turn", "start": 0, "body": 1, "end": 3},
            {"state": "turn", "start": 4, "body": 5, "end": 7},
            {"state": "turn", "start": 8, "body": 9, "end": 11},
        ])
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)

        def reversed_rows():
            x, y = rect["x"], rect["y"]
            return [row for row in range(12) if app.view._cells[y + row][x][1].reverse]

        # ⚠ 반전 셀은 키 처리 뒤 **다음 그리기**에서 칠해진다 — `_block_pick` 이 맞는 순간에
        # 화면은 아직 옛 프레임일 수 있다(pytmux-838 · win 3.11 러너에서 결정론적으로 밟음).
        # 그래서 화면 단언은 전부 그 그림이 올 때까지 기다린 뒤 한다.
        await pilot.press("escape", "b", "up", "up", "shift+down", "shift+down")
        assert app._block_pick == (pane, 2)
        await wait_until(pilot, lambda: reversed_rows() == list(range(11)))
        assert reversed_rows() == list(range(11)), "처음부터 마지막 블록 끝까지 밝아야 한다"
        with (patch.object(app, "send_cmd") as send,
              patch.object(app, "display_message") as notice):
            for key in ("y", "ctrl+c"):
                await pilot.press(key)
                send.assert_called_once_with("copy_range", pane=pane, y0=0, x0=0,
                                             y1=10, x1=rect["w"] - 1)
                send.reset_mock()
            for key in ("p", "r"):
                await pilot.press(key)
                send.assert_not_called()
                notice.assert_called_once_with(i18n.t("blocks.range_copy_all"), severity="warn")
                notice.reset_mock()

            await pilot.press("shift+up")
            assert app._block_pick == (pane, 1)
            await wait_until(pilot, lambda: reversed_rows() == list(range(7)))
            assert reversed_rows() == list(range(7)), "앵커는 두고 커서 쪽만 줄인다"
            await pilot.press("down")
            assert app._block_pick == (pane, 2)
            await wait_until(pilot, lambda: reversed_rows() == [8, 9, 10])
            assert reversed_rows() == [8, 9, 10], "그냥 화살표는 한 블록만 고른다"
            await pilot.press("p")
            send.assert_called_once_with("copy_range", pane=pane, y0=8, x0=0,
                                         y1=8, x1=rect["w"] - 1)
    await _with_app(body)


async def test_the_pick_is_dropped_when_the_list_shrinks_under_it():
    """목록은 상한(500)에서 잘리고 스크롤백 회전으로도 줄어든다. **읽을 때마다** 접지
    않으면 `↑↓` 가 없는 자리를 가리키고 `Ctrl+C` 가 엉뚱한 글을 담는다."""
    async def body(app, pilot, srv):
        pane = _seed(app)
        await pilot.press("escape")
        await pilot.press("b")
        assert app._block_pick == (pane, 1)
        app._dispatch({"t": "blocks", "pane": pane,
                       "blocks": [{"cmd": "ls", "state": "done", "start": 0, "end": 3}]})
        assert app._block_pick == (pane, 0), "줄어든 목록으로 안 접혔다"
        app._dispatch({"t": "blocks", "pane": pane, "blocks": []})
        assert app._block_pick is None and app.mode == "normal", \
            "목록이 비었는데 모드가 남았다"
    await _with_app(body)


async def test_moving_the_focus_to_another_pane_ends_the_selection():
    """☠ 검수 2026-09-05 T-1 — **다른 패널을 고르면 블록 모드가 끝난다.**

    블록 목록은 패널마다 따로다. 모드를 붙잡고 있으면 `↑`/`↓` 는 **안 보이는 패널**의
    자리를 옮기고 `Ctrl+C` 는 그 패널의 글을 담는데, 화면에는 아무 반응이 없다 —
    `client_render` 가 활성 아닌 패널은 «그리기만» 건너뛰기 때문이다(배지는 남는다).

    GUI 는 이 계약을 이미 갖고 있다(`session_view::drop_block_pick_unless_selecting`
    · `moving_the_focus_to_another_pane_ends_the_selection`). [[pytmux-185]] 는
    정본이 **같게 굴 것**을 요구하므로 이 갈림은 결함이다."""
    async def body(app, pilot, srv):
        pane = _seed(app)
        await pilot.press("escape")
        await pilot.press("b")
        assert app._block_pick == (pane, 1) and app.mode == "block"
        sent = []
        app.send_command = lambda *a, **kw: sent.append((a, kw))
        # 서버가 «다른 패널이 활성이다» 를 알려 온다(클릭·분할 뒤 포커스 이동).
        other = pane + 1
        app._dispatch({"t": "layout", "active": other, "cols": 60, "rows": 20,
                       "dividers": [],
                       "panes": [
                           {"id": pane, "x": 0, "y": 0, "w": 30, "h": 20,
                            "title": "sh", "active": False},
                           {"id": other, "x": 30, "y": 0, "w": 30, "h": 20,
                            "title": "sh", "active": True}]})
        assert app.mode == "normal", "포커스가 옮겨갔는데 [block] 배지가 남았다"
        assert app._block_pick is None, "안 보는 패널의 선택이 남았다"
        # 그 뒤의 `↑`·`Ctrl+C` 는 블록의 것이 아니다 — 옛 패널의 글을 복사하지 않는다.
        await pilot.press("up")
        await pilot.press("ctrl+c")
        assert not any("copy" in str(a).lower() for a, _ in sent), \
            f"옛 패널의 블록을 복사했다: {sent}"
    await _with_app(body)


async def test_a_hostile_blocks_frame_cannot_crash_the_client():
    """블록의 값은 애초에 **패널 안 아무 프로그램**이 보낸 OSC 이고, 원격 링크 너머의
    서버는 이 버전이 아닐 수 있다. 여기서 접지 않으면 `range()` 가 TypeError 로 클라를
    죽인다."""
    async def body(app, pilot, srv):
        pane = app.layout.get("active")
        for bad in ("nope", 3, [{"start": "x"}], [{"start": -5}], [None, 7],
                    [{"start": 1, "end": "y"}]):
            app._dispatch({"t": "blocks", "pane": pane, "blocks": bad})
            app._composite()
        assert app.mode == "normal"
    await _with_app(body)


async def test_the_row_span_matches_what_the_native_client_computes():
    """⛔ **강조를 그리는 자리와 복사할 범위를 정하는 자리가 각자 세면** 화면에 밝은
    것과 클립보드에 담기는 것이 조용히 어긋난다. 그래서 판정은 한 함수이고, 그 함수는
    네이티브 클라의 `proto::blocks::row_span` 과 **같은 답**을 내야 한다.

    아래 넷은 그쪽 시험이 든 값 그대로다(`crates/proto/src/blocks.rs` 의 `#[test]`).

    ⛔ 첫 값은 종전에 `(10, 15)` 였다 — 와이어 `end` 가 **다음 프롬프트 줄**이라는 사실을
    정본만 빠뜨려 한 줄이 딸려 왔고, 그쪽 시험(`the_end_row_is_the_next_prompt_so_the_block_
    stops_one_line_earlier`)은 처음부터 `(10, 14)` 였다. 「같은 값 그대로」라고 적힌 채 둘이
    달랐던 것이고, 스티키 바 픽스처(pytmux-520)가 그것을 잡았다."""
    assert row_span([{"start": 10, "end": 15}], 0, 999) == (10, 14)
    # `D`(끝)만 오고 `A`가 아직 안 온 블록은 **다음 블록의 시작 한 줄 앞**까지다.
    assert row_span([{"start": 0}, {"start": 7}], 0, 999) == (0, 6)
    # 마지막 블록은 지금도 자라는 중이라 물어볼 데가 없다 — 지금까지 찬 데까지.
    assert row_span([{"start": 0}, {"start": 7}], 1, 20) == (7, 20)
    # 한 줄짜리 블록에서 **범위가 뒤집히면** 엉뚱한 데가 복사된다.
    assert row_span([{"start": 5, "end": 5}], 0, 999) == (5, 5)


async def test_deleting_the_plugin_leaves_no_stranded_mode():
    """delete-to-disable 이 「조용히 사라진다」가 아니라 「조용히 망가진다」가 되는
    자리다 — 플러그인 없이 그 모드가 서 있으면 클라가 **키를 하나도 안 먹는 상태로
    갇힌다**. 코어가 그 복구를 든다(아무도 안 받으면 모드를 푼다)."""
    async def body(app, pilot, srv):
        _seed(app)
        await pilot.press("escape")
        await pilot.press("b")
        assert app.mode == "block"
        sent = []
        app.send_input = lambda data: sent.append(data)
        with harness.patched(clientfeatures, mode_key=lambda a, e: False):
            await pilot.press("x")
        assert app.mode == "normal", "아무도 안 받았는데 모드가 남았다"
        assert sent == [], "모드를 푸는 그 키까지 셸에 찍혔다"
    await _with_app(body)


# ── 스티키 바(pytmux-520 · 사용자 제보 2026-09-26) ──────────────────────────────
#
# *"화면을 위쪽으로 스크롤해도 이전 프롬프트가 나타나지 않습니다. 위로 한 번 스크롤하면
# 이전 프롬프트가 보이고 클릭하면 그 프롬프트 위치까지 스크롤 되어야 합니다."*
# 정본에도 없던 표면이라 **정본에 먼저**(pytmux-185 · INV1) — GUI 는 같은 CL 에서
# 같은 규칙(`proto::blocks::sticky_at`)으로 선다.

from pytmuxlib.blocks.segment import sticky_at  # noqa: E402

_TWO = [{"cmd": "ls", "state": "done", "exit": 0, "start": 0, "end": 3},
        {"cmd": "make", "state": "running", "start": 4}]


async def test_sticky_at_names_the_block_the_viewport_starts_inside():
    """규칙 셋 — 라이브면 없다 · 블록 **안**이면 그 블록 · 첫 줄이 곧 시작 줄이면 없다.
    아래 값은 GUI 쪽 픽스처(`blocks_sticky.json`)와 같은 사례다."""
    assert sticky_at(_TWO, 10, 0, 30) is None, "라이브에서는 바가 없다"
    assert sticky_at(_TWO, 10, 20, 30) == 1, "둘째 블록의 답 가운데가 첫 줄"
    assert sticky_at(_TWO, 4, 26, 30) is None, "첫 줄이 곧 프롬프트 줄이면 두 번 안 보인다"
    assert sticky_at(_TWO, 1, 29, 30) == 0, "첫 블록 안"
    assert sticky_at(_TWO, 2, 28, 30) == 0, "블록의 마지막 줄(end 한 줄 앞)도 안이다"
    assert sticky_at(_TWO, 3, 27, 30) is None, "어느 블록에도 안 속하는 줄(합성 자료의 틈)"
    assert sticky_at([], 10, 5, 30) is None
    assert sticky_at(_TWO, "x", 5, 30) is None, "신뢰 못 할 값에 죽지 않는다"


async def test_a_scrolled_pane_shows_the_prompt_it_is_inside_as_a_sticky_bar():
    """⛔ 호출부까지 — `_composite` 를 돌려 **셀**을 본다. 라이브로 돌아오면 사라진다."""
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=_TWO, top=10, scr=20)
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        app._composite()
        row = app.view._cells[rect["y"]][rect["x"]:rect["x"] + rect["w"]]
        text = "".join(ch for ch, _ in row)
        assert "make" in text and "▲" in text, f"스티키 바가 없다: {text!r}"
        assert all(st.bold for _ch, st in row if st is not None), "띠가 한 줄을 통째로 안 칠했다"
        # 그 아래 줄은 그대로다 — 바는 한 줄이다.
        below = "".join(ch for ch, _ in app.view._cells[rect["y"] + 1][rect["x"]:rect["x"] + 6])
        assert "make" not in below
        # 라이브로 돌아오면 사라진다 — 바가 라이브 글을 가리면 안 된다.
        app.pane_scroll[pane] = 0
        app._composite()
        text2 = "".join(ch for ch, _ in app.view._cells[rect["y"]][rect["x"]:rect["x"] + rect["w"]])
        assert "make" not in text2, "라이브인데 바가 남았다"
        # 첫 줄이 곧 프롬프트 줄이면 안 그린다.
        app.pane_scroll[pane] = 26
        app.pane_top[pane] = 4
        app._composite()
        text3 = "".join(ch for ch, _ in app.view._cells[rect["y"]][rect["x"]:rect["x"] + rect["w"]])
        assert "▲" not in text3, "프롬프트 줄이 보이는데 바까지 그렸다"
    await _with_app(body)


async def test_clicking_the_sticky_bar_scrolls_to_that_prompt():
    """바를 누르면 그 프롬프트 줄이 첫 줄에 오게 굴린다 — Δ = top − 시작 행(과거 +).
    바 밖은 안 먹는다. 코어의 캔버스 클릭이 그 훅을 **실제로 부르는지**까지 본다."""
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=_TWO, top=10, scr=20)
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        app._composite()
        sent = []
        app.send_scroll = lambda pid, **kw: sent.append((pid, kw))
        assert clientfeatures.click(app, rect["x"] + 1, rect["y"], 1), "바 위 클릭을 안 먹었다"
        assert sent == [(pane, {"delta": 10 - 4})], sent
        assert not clientfeatures.click(app, rect["x"] + 1, rect["y"] + 1, 1), "바 밖을 먹었다"
        assert not clientfeatures.click(app, rect["x"] + 1, rect["y"], 3), "오른쪽 버튼을 먹었다"
        # 코어 캔버스가 그 훅을 부른다 — 훅만 재면 배선을 지워도 통과한다(공허 통과).
        sent.clear()
        from textual import events
        ev = events.MouseDown(app.view, x=rect["x"] + 1, y=rect["y"], delta_x=0,
                              delta_y=0, button=1, shift=False, meta=False, ctrl=False)
        app.view.on_mouse_down(ev)
        assert sent == [(pane, {"delta": 6})], f"캔버스 클릭이 훅을 안 거쳤다: {sent}"
    await _with_app(body)


async def test_clicking_the_command_text_on_the_bar_scrolls_instead_of_copying():
    """pytmux-541 — 바의 **명령 글자 위**를 누르면 스크롤이다(경로 복사가 아니다).

    종전 오라클은 바 왼쪽 여백(`rect["x"] + 1`, 글자 없음)을 눌러 이 갈래를 못 밟았다.
    바는 밑줄 탐지가 읽는 셀 위에 그려져서 `./build.sh` 가 경로로 잡혔고, 코어가 밑줄을
    플러그인 클릭보다 먼저 봐서 스크롤 대신 복사가 일어났다. GUI 는 반대 순서였다."""
    async def body(app, pilot, srv):
        blocks = [{"cmd": "ls", "state": "done", "exit": 0, "start": 0, "end": 3},
                  {"cmd": "./build.sh", "state": "running", "start": 4}]
        pane = _seed(app, blocks=blocks, top=10, scr=20)
        app.pane_cwds[pane] = "/home/user/projects/webapp"
        rect = [p for p in app.layout["panes"] if p["id"] == pane][0]
        app._composite()
        row = rect["y"]
        text = "".join(ch for ch, _ in app.view._cells[row][rect["x"]:rect["x"] + rect["w"]])
        assert "./build.sh" in text, text
        x = rect["x"] + text.index("build")
        # 대조군: 플러그인이 그 칸을 안 받는다고 치면 그 글자는 경로로 풀린다 — 이 장면이
        # 정말 밑줄 갈래를 밟는다는 증거다(안 밟으면 아래 단언은 공허하다).
        with harness.patched(clientfeatures, hit=lambda *a: False):
            assert app.view._span_at(x, row) is not None, "장면이 경로 갈래를 못 밟는다"
        # 바 위는 밑줄 후보가 아니다(hover 밑줄도 같은 함수를 읽는다).
        assert app.view._span_at(x, row) is None, "바 글자에 경로 밑줄이 선다"
        sent, copied = [], []
        app.send_scroll = lambda pid, **kw: sent.append((pid, kw))
        app.copy_text = lambda t: copied.append(t)
        from textual import events
        ev = events.MouseDown(app.view, x=x, y=row, delta_x=0, delta_y=0, button=1,
                              shift=False, meta=False, ctrl=False)
        app.view.on_mouse_down(ev)
        assert sent == [(pane, {"delta": 6})], f"바를 눌렀는데 안 굴렀다: {sent}"
        assert copied == [], f"바를 눌렀는데 경로를 복사했다: {copied}"
    await _with_app(body)


# ── 요약 판(pytmux-538 · 449 ⑴ 의 «판은 뒤 CL») ──────────────────────────────────

async def test_summary_opens_a_read_panel_listing_the_blocks_with_the_same_badges():
    """`summary` 는 활성 패널의 블록을 **읽는 판**(InfoScreen)으로 띄운다 — 네이티브 클라의
    `Screen::Summary` 와 같은 손(아무 키나 닫기 · ↑↓ 굴리기)이고 표식도 같은 표다
    (`proto::blocks::badge` — ok · err · ?? · ··· · … · ❯)."""
    from pytmuxlib.blocks.clientside import _badge, summary_lines
    assert _badge({"state": "done", "exit": 0}) == "ok"
    assert _badge({"state": "done", "exit": 2}) == "err"
    assert _badge({"state": "done"}) == "??"
    assert _badge({"state": "running"}) == "···"
    assert _badge({"state": "prompt"}) == "…"
    assert _badge({"state": "turn"}) == "❯"

    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "ls", "state": "done", "exit": 0, "start": 0, "end": 3, "cwd": "/tmp"},
            {"cmd": "make", "state": "running", "start": 4}])
        lines = summary_lines(app, pane)
        assert lines[0].endswith("2개") or "2" in lines[0], lines[0]
        assert lines[1].startswith("ok ") and "ls" in lines[1] and "/tmp" in lines[1], lines
        assert lines[2].startswith("···") and "make" in lines[2], lines
        assert app._run_command("summary") is not False
        await wait_until(pilot, lambda: len(app.screen_stack) > 1)
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoScreen", scr
        assert scr._lines == lines
        # 읽는 판 — 아무 키나 닫는다(정본 InfoScreen · 네이티브 `Screen::Summary` 와 같다).
        await pilot.press("f5")
        await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        # 블록이 없으면 판 대신 한 줄.
        app._dispatch({"t": "blocks", "pane": pane, "blocks": []})
        shown = []
        app.display_message = lambda msg, **kw: shown.append(msg)
        app._run_command("summary")
        assert shown and len(app.screen_stack) == 1, shown
    await _with_app(body)


async def test_blocks_message_normalizes_only_invalid_turn_fields():
    from types import SimpleNamespace
    from pytmuxlib.blocks import clientside

    app = SimpleNamespace()
    clientside.init_client(app)
    valid = {"cmd": "a", "start": 0, "body": 1, "state": "turn",
             "turn_state": "responding", "clear_before": True, "history_id": 0}
    invalid = {"cmd": "b", "start": 2, "end": 5, "body": 5, "state": "turn",
               "turn_state": "done", "clear_before": "true", "history_id": True}
    assert clientside.handle_message(
        app, {"t": "blocks", "pane": 1, "blocks": [valid, invalid]})
    assert clientside.blocks_of(app, 1) == [
        valid, {"cmd": "b", "start": 2, "end": 5, "state": "turn", "turn_state": "done"}]
    assert invalid["body"] == 5



# ---- 블록 시작 띠 ────────────────────────────────────────────────────────────
def _band_mouse_down(app, x, y, **modifiers):
    from textual import events
    keys = dict.fromkeys(("shift", "meta", "ctrl"), False) | modifiers
    event = events.MouseDown(app.view, x=x, y=y, delta_x=0, delta_y=0, button=1, **keys)
    app.view.on_mouse_down(event)
    return event


async def test_block_bands_follow_screen_alt_and_change_only_background():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "shell", "state": "done", "start": 10, "end": 13},
            {"cmd": "Claude", "state": "turn", "start": 14}], top=10)
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y, w = rect["x"], rect["y"], rect["w"]
        rows = [[("A가 ./build.sh", {"fg": "red", "bold": True})] for _ in range(5)]
        screen = {"t": "screen", "pane": pane, "rows": rows, "top": 10}
        app._dispatch(screen)
        app._composite()
        assert app.pane_alt[pane] is None and not app._block_bands
        before = [app.view._cells[y + i][x:x + w] for i in range(5)]
        assert [c for c, _ in before[0][:3]] == ["A", "가", ""]
        app._dispatch(dict(screen, alt=False))
        app._composite()
        assert app._block_bands == {(pane, y): (x, x + w, 0),
                                    (pane, y + 4): (x, x + w, 1)}
        for i, base in enumerate(before):
            painted = app.view._cells[y + i][x:x + w]
            for (ch, style), (old_ch, old_style) in zip(painted, base):
                assert ch == old_ch
                if i in (0, 4):
                    assert style.bgcolor != old_style.bgcolor
                    assert style == old_style + type(style)(bgcolor=style.bgcolor)
                else:
                    assert style == old_style
        delta = {"t": "screen-delta", "pane": pane, "rows": []}
        app._dispatch(delta)
        app._composite()
        assert app.pane_alt[pane] is False and len(app._block_bands) == 2
        app._dispatch(dict(delta, alt=True))
        app._composite()
        assert app.pane_alt[pane] is True and not app._block_bands
        assert [app.view._cells[y + i][x:x + w] for i in range(5)] == before
        app._dispatch(dict(delta, alt=False))
        app._dispatch(screen)
        app._composite()
        assert app.pane_alt[pane] is None and not app._block_bands
    await _with_app(body)


async def test_band_press_picks_the_clicked_block_without_scrolling_or_copying():
    async def body(app, pilot, srv):
        pane = _seed(app, blocks=[
            {"cmd": "old", "state": "done", "start": 0, "end": 3},
            {"cmd": "same row", "state": "done", "start": 0, "end": 3},
            {"cmd": "new", "state": "turn", "start": 4}])
        app.pane_alt[pane] = False
        app.pane_cwds[pane] = "/home/user/projects"
        app.pane_content[pane] = ([[("./build.sh", {})]], None)
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y = rect["x"] + 2, rect["y"]
        app._composite()
        with patch.object(clientfeatures, "hit", return_value=False):
            assert app.view._span_at(x, y) is not None
        assert app.view._span_at(x, y) is None

        with (patch.object(app, "send_cmd") as send,
              patch.object(app, "send_scroll") as scroll,
              patch.object(app, "copy_text") as copy):
            # 수정키는 기존 마우스 경로로 간다. 눌림 상태는 매 회차 되돌린다.
            for key in ("shift", "meta", "ctrl"):
                _band_mouse_down(app, x, y, **{key: True})
                assert app.mode == "normal" and app._block_pick is None
                app.view._sel_pending = None
                app.view.release_mouse()
            _band_mouse_down(app, x, y)
            assert app.mode == "block" and app._block_pick == (pane, 1)
            _band_mouse_down(app, x, y + 4)
            assert app._block_pick == (pane, 2)
            assert app.view._sel_pending is None
            send.assert_not_called()
            scroll.assert_not_called()
            copy.assert_not_called()
    await _with_app(body)


async def test_band_press_in_another_pane_waits_for_layout_and_discards_stale_picks():
    async def body(app, pilot, srv):
        pane = _seed(app)
        other = pane + 1

        def layout(active):
            app._dispatch({"t": "layout", "active": active, "cols": 60, "rows": 19,
                           "dividers": [], "panes": [
                               {"id": pid, "x": x, "y": 0, "w": 29, "h": 19,
                                "title": "sh", "active": pid == active}
                               for pid, x in ((pane, 0), (other, 30))]})

        with (patch.object(app, "send_cmd") as send,
              patch.object(app, "send_scroll") as scroll,
              patch.object(app, "copy_text") as copy):
            for change in ("blocks", "mode", "layout", None):
                layout(pane)
                _seed(app, pane)
                _seed(app, other)
                app.pane_alt[other] = False
                app._run_command("select-blocks")
                assert app._block_pick == (pane, 1)
                send.reset_mock()
                _band_mouse_down(app, 32, 0)
                send.assert_called_once_with("select_pane_id", id=other)
                assert app._block_pick == (pane, 1)
                if change == "blocks":
                    _seed(app, other, blocks=[{"cmd": "changed", "start": 0}])
                elif change == "mode":
                    app.mode = "normal"
                    app.mode = "block"
                elif change == "layout":
                    layout(pane)
                layout(other)
                if change is None:
                    assert app.mode == "block" and app._block_pick == (other, 0)
                else:
                    assert app.mode == "normal" and app._block_pick is None
            scroll.assert_not_called()
            copy.assert_not_called()
    await _with_app(body)


async def test_sticky_and_pinned_prompt_bars_win_over_block_bands():
    async def body(app, pilot, srv):
        # 앞 블록 안에 뷰포트가 걸치고 다른 블록은 바로 그 줄에서 시작한다.
        blocks = [{"cmd": "sticky prompt", "state": "done", "start": 0, "end": 9},
                  {"cmd": "same row", "state": "done", "start": 5, "end": 8},
                  {"cmd": "below", "state": "running", "start": 9}]
        pane = _seed(app, blocks=blocks, top=5, scr=10)
        app.pane_alt[pane] = False
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y = rect["x"], rect["y"]
        app._composite()
        assert (pane, y) in app._block_bands or pane in app._block_sticky
        # 스티키 판정에 같은 시작 행이 걸치면 바가 비킨다. 바가 실제로 덮는
        # 행의 우선순위는 같은 프레임에 그린 바 표를 기준으로 잰다.
        with patch("pytmuxlib.blocks.clientside.sticky_at", return_value=0):
            app._composite()
        assert (pane, y) not in app._block_bands and (pane, y + 4) in app._block_bands
        assert "▲" in "".join(ch for ch, _ in app.view._cells[y][x:x + rect["w"]])
        with patch.object(app, "send_scroll") as scroll:
            _band_mouse_down(app, x + 1, y)
            scroll.assert_called_once_with(pane, delta=5)
        assert app._block_pick is None

        _seed(app, pane, blocks=blocks, top=5)
        app.ph_panes = {pane: {"h": ["첫 줄\n다음 줄"]}}
        app._composite()
        assert app._ph_pinned[pane][:2] == (y, y + 2)
        assert (pane, y) not in app._block_bands and (pane, y + 4) in app._block_bands

        app.toggle_clock(pane)
        app._composite()
        assert not app._block_bands
    await _with_app(body)

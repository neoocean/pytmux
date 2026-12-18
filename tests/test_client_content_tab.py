"""콘텐츠 탭 ④ TUI(pytmux-745) — 콘텐츠 패널 그리기 · 키 표 · 탭 띠 표식 · 회신 길.

실 서버(`server_only`) 위에 헤드리스 Textual 클라를 붙여 `open_content about` 을 **직접**
보낸다(`about` 명령 표면은 ⑧ 의 몫). 그림은 합성 화면(`app.view._cells`)으로 잰다.
"""
import harness
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import clientcontent as cc
from pytmuxlib import mdtext


async def _with_app(coro, size=(110, 16)):
    srv, task, sock = await server_only()
    app = make_app(sock, None, None)
    try:
        async with app.run_test(size=size) as pilot:
            await wait_until(pilot, lambda: app.layout.get("panes") and app.view._cells)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


def _screen(app):
    return "\n".join("".join(c for c, _ in row) for row in app.view._cells)


def _state(app):
    p = cc.active_pane(app)
    return (getattr(app, "_content_states", {}) or {}).get(p["id"]) if p else None


async def _open_about(app, pilot):
    app.send_cmd("open_content", kind="about")
    await wait_until(pilot, lambda: _state(app) is not None and _state(app).data is not None)
    return cc.active_pane(app)


class _Sink:
    """서버로 나가는 것을 모은다(0바이트 단언용)."""

    def __init__(self, app):
        self.inputs, self.cmds = [], []
        app.send_input = lambda data: self.inputs.append(data)
        orig = app.send_cmd
        app.send_cmd = lambda action, **kw: (self.cmds.append(action), orig(action, **kw))[1]


async def test_about_sections_drawn_and_fallback_hidden():
    async def body(app, pilot, srv):
        p = await _open_about(app, pilot)
        await wait_until(pilot, lambda: "MIT" in _screen(app))
        scr = _screen(app)
        assert "pytmux" in scr and "웹사이트" in scr, scr
        # 폴백 셀은 서버가 부었다(양성) — 그런데 화면에는 안 그려진다(음성).
        fb = " ".join(t for row in app.pane_content[p["id"]][0] for t, _ in row)
        assert "License: MIT" in fb, fb
        assert "License: MIT" not in scr, scr
        # 마지막 절은 스크롤로 닿는다.
        _state(app).apply("bottom")
        app._composite()
        assert "의존성 라이선스" in _screen(app) or "textual" in _screen(app)
    await _with_app(body)


async def test_shell_pane_unchanged_control():
    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        app.pane_content[pid] = ([[("CTRLMARK", {})]], None)
        app._composite()
        assert "CTRLMARK" in _screen(app)
        assert not getattr(app, "_content_states", {})
    await _with_app(body)


async def test_content_reply_pairs_by_pane_and_carries_license():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        st = _state(app)
        assert st.data["app"]["license"] == "MIT", st.data
        assert st.kind == "about" and not st.failed
        # 모르는 패널 id 의 회신은 무시된다.
        assert cc.on_content(app, {"pane": 99999, "kind": "about", "data": {}}) is False
    await _with_app(body)


async def test_request_content_sent_once_when_first_visible():
    async def body(app, pilot, srv):
        sink = _Sink(app)
        await _open_about(app, pilot)
        assert sink.cmds.count("request_content") == 1, sink.cmds
        app._composite()
        app._composite()
        assert sink.cmds.count("request_content") == 1, sink.cmds
    await _with_app(body)


async def test_keys_table_moves_scroll_exhaustively():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        st = _state(app)
        await wait_until(pilot, lambda: len(st.lines) > st.rows + 6)
        sink = _Sink(app)
        for key, (act, arg) in cc.CONTENT_KEYS.items():
            if act == "close":
                continue
            st.scroll = {"line": 3 if arg < 0 else 1,
                         "page": st.max_scroll() if arg < 0 else 0,
                         "top": st.max_scroll(), "bottom": 0}[act]
            before = st.scroll
            await pilot.press(key)
            await wait_until(pilot, lambda: st.scroll != before)
            moved = st.scroll - before
            if act == "line":
                assert moved == arg, (key, moved)
            elif act == "page":
                assert (moved > 0) == (arg > 0) and abs(moved) == max(1, st.rows - 1), (key, moved)
            elif act == "top":
                assert st.scroll == 0, key
            else:
                assert st.scroll == st.max_scroll(), key
        assert sink.inputs == [], sink.inputs          # 서버로 0바이트
    await _with_app(body)


async def test_unlisted_keys_are_swallowed_zero_bytes():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        st = _state(app)
        await wait_until(pilot, lambda: len(st.lines) > st.rows)
        sink = _Sink(app)
        st.scroll = 2
        for key in ("x", "z", "A", "left", "right", "enter", "1", "backspace"):
            await pilot.press(key)
        # 음성 단언(아무 일도 없다) — 끝나길 기다릴 조건이 없어 키를 다 흘려보낸 뒤 센다.
        await harness.wait_until(pilot, lambda: True)
        assert sink.inputs == [], sink.inputs
        assert [c for c in sink.cmds if c != "request_content"] == [], sink.cmds
        assert st.scroll == 2
    await _with_app(body)


async def test_q_closes_tab_via_confirm_path():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        called = []
        app.confirm_kill_tab = lambda: called.append(1)
        await pilot.press("q")
        await wait_until(pilot, lambda: called)
    await _with_app(body)


async def test_closing_an_unpinned_content_tab_asks_nothing():
    # 시나리오 §3.6: 셸 없는 탭이라 「탭의 셸이 끝납니다」 확인 없이 바로 닫는다(pytmux-750 S5).
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        await wait_until(pilot, lambda: any(t.get("active") and t.get("kind") == "content"
                                            for t in app.tabbar.tabs))
        sink = _Sink(app)
        screens = len(app.screen_stack)
        app.confirm_kill_tab()
        await wait_until(pilot, lambda: "kill_window" in sink.cmds)
        assert len(app.screen_stack) == screens, "콘텐츠 탭 닫기가 확인 팝업을 열었다"
    await _with_app(body)


async def test_esc_then_tab_switch_still_works():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        sink = _Sink(app)
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.mode == "esc")
        await pilot.press("1")
        await wait_until(pilot, lambda: "select_window" in sink.cmds)
        await wait_until(pilot, lambda: cc.active_pane(app) is None)   # 셸 탭으로 돌아왔다
        assert sink.inputs == []
    await _with_app(body)


async def test_tab_bar_marks_content_tab():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        ct = [t for t in app.status.windows if t.get("kind") == "content"]
        assert len(ct) == 1 and ct[0]["name"] == "about", app.status.windows
        labels = app.tabbar._labels()
        marked = [lb for lb in labels if f" {cc.CONTENT_GLYPH} " in lb]
        assert len(marked) == 1 and "about" in marked[0], labels
    await _with_app(body)


async def test_resize_refolds_to_new_width():
    async def body(app, pilot, srv):
        await _open_about(app, pilot)
        st = _state(app)
        # pytmux-978: 자료가 와도 `st.lines` 는 다음 합성에서야 지어진다 — 그 전에 재면 `wide` 가
        # 「불러오는 중」 한 줄이고, 그러면 아래 대기가 **옛 폭(110)** 으로 지은 첫 문서에 풀려
        # 67칸 줄을 50칸 상한에 댔다(부하가 있는 전체 스위트에서만). 넓은 폭으로 지어진 뒤에 재고,
        # 줄인 뒤에는 **새 폭으로 지어진 것**(`_sig[0]` = 접은 폭)을 기다린다.
        assert await wait_until(pilot, lambda: st._sig and st._sig[0] > 50 and len(st.lines) > 1), \
            "넓은 폭의 문서가 안 지어졌다"
        wide = len(st.lines)
        await pilot.resize_terminal(50, 16)
        assert await wait_until(pilot, lambda: st._sig and st._sig[0] <= 50 and len(st.lines) > wide), \
            f"좁힌 폭으로 다시 안 접었다: sig={st._sig} · {len(st.lines)} ≤ {wide}"
        for ln in st.lines:
            assert sum(mdtext.cells(t) for t, _r, _u in ln) <= 50, ln
    await _with_app(body)


def test_fold_wraps_wide_chars_and_tables():
    md = ("한글 " * 30 + "\n| a | b |\n|---|---|\n| " + "x" * 40 + " | y |\n"
          "| | |\n|---|---|\n| k | " + "v " * 40 + "|\n- " + "**굵게** " * 10 + "\n")
    lines = cc.fold(md, 20)
    assert len(lines) > 5
    for ln in lines:
        assert sum(mdtext.cells(t) for t, _r, _u in ln) <= 20, ln
    assert cc.fold(None, 20) == [] and cc.fold([None, 3], 20) == []
    assert cc.fold("junk", 20) == [[("junk", "text", None)]]


async def test_about_command_opens_content_tab_not_version_popup():
    """⑧ `:about` → `open_content kind=about` 이 나가고 `request_version` 은 안 나간다.
    `:version` 은 종전 팝업(대조군). 호출부 단언 — send_cmd 를 지우면 죽는다."""
    async def body(app, pilot, srv):
        sink = _Sink(app)
        app._run_command("version")
        assert "request_version" in sink.cmds and app._want_version is True
        sink.cmds.clear()
        app._want_version = False
        app._run_command("about")
        assert sink.cmds == ["open_content"], sink.cmds
        assert app._want_version is False
        await wait_until(pilot, lambda: _state(app) is not None and _state(app).data is not None)
    await _with_app(body)


def test_about_in_command_palette_ko_en():
    from pytmuxlib import clientutil as cu, i18n
    names = [c[0] for c in cu.COMMANDS]
    assert "about" in names
    row = next(c for c in cu.COMMANDS if c[0] == "about")
    assert "정보 탭" in row[1]
    assert "별칭 about" not in next(c for c in cu.COMMANDS if c[0] == "version")[1]
    old = i18n.get_locale() if hasattr(i18n, "get_locale") else None
    i18n.set_locale("en")
    try:
        assert "info tab" in i18n.t("cmd.about")
    finally:
        i18n.set_locale(old or "ko")

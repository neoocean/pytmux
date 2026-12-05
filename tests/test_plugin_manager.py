"""플러그인 관리 — Registry disabled 필터 + 서버 토글/영속/status + 클라 팝업.
docs/internal/PLUGIN_MANAGER_SCENARIO.md."""
import json
import os

from harness import (make_app, server_only, teardown, wait_mounted,
                     wait_until, wait_until_settled)
from pytmuxlib import plugins
from textual.widgets import Input, ListView


async def _with_app(coro, size=(100, 30)):
    srv, task, sock = await server_only()
    app = make_app(sock, None, None)
    try:
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.4)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


# ── Registry: disabled 부분집합 + overview + default_disabled ────────────────
async def test_registry_set_disabled_filters_everything():
    reg = plugins.load()
    names_all = {getattr(p, "name", "") for p in reg._all}
    assert "rec" in names_all and "clock" in names_all
    # 비활성 적용 → plugins(활성 부분집합)에서 빠지고, 명령/자동완성에서도 빠진다.
    reg.set_disabled({"rec"})
    assert "rec" not in {getattr(p, "name", "") for p in reg.plugins}
    cmd_names = {n for (n, *_rest) in reg.commands}
    assert "capture-output" not in cmd_names, "비활성 플러그인 명령이 남음"
    assert "capture-output" not in reg.completions
    # overview 는 전체(_all)를 enabled 플래그와 함께 보여준다.
    ov = {name: enabled for (name, _d, _c, enabled) in reg.plugin_overview()}
    assert ov["rec"] is False and ov["clock"] is True
    # 재활성 → 복귀.
    reg.set_disabled(set())
    assert "capture-output" in {n for (n, *_r) in reg.commands}


async def test_registry_default_disabled_empty():
    # 현재 어떤 플러그인도 default_enabled=False 가 아니다(rec 는 capture-opt 로 OFF).
    assert plugins.load().default_disabled() == set()


# ── 서버: 토글 + opts 영속 + status 필드 + 명령 필터 ─────────────────────────
async def test_server_set_plugin_enabled_persists_and_filters():
    srv, task, sock = await server_only()
    try:
        # 끄기: disabled 에 추가 + opts.json 영속 + 명령 사라짐.
        assert srv.set_plugin_enabled("rec", False) is False
        assert "rec" in srv.plugins.disabled
        assert "capture-output" not in {n for (n, *_r) in srv.plugins.commands}
        saved = json.load(open(srv.opts_path))["disabled_plugins"]
        assert "rec" in saved, saved
        # 켜기(반전): disabled 에서 빠짐 + 명령 복귀.
        assert srv.set_plugin_enabled("rec", None) is True
        assert "rec" not in srv.plugins.disabled
        assert "capture-output" in {n for (n, *_r) in srv.plugins.commands}
        assert "rec" not in json.load(open(srv.opts_path))["disabled_plugins"]
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_server_status_carries_disabled_plugins():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        srv.set_plugin_enabled("clock", False)
        msg = srv._status_msg(sess)
        assert "clock" in msg.get("disabled_plugins", []), msg.get("disabled_plugins")
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_full_status_carries_the_whole_plugin_overview():
    """네이티브 클라(pytmux-gui)는 파이썬 패키지를 못 읽어 설치 목록을 자기 힘으로
    만들 수 없다 — disabled_plugins(꺼진 이름만)로는 관리 화면이 성립하지 않는다.
    그래서 full status 가 이름·설명·카테고리·활성을 함께 싣는다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        srv.set_plugin_enabled("clock", False)
        full = srv._status_msg(sess, full=True)
        rows = {p["name"]: p for p in full.get("plugins", [])}
        assert rows, "full status 에 plugins 개요가 없다"
        assert rows["clock"]["enabled"] is False, rows["clock"]
        assert rows["clock"]["description"], "설명이 비면 화면에 이름만 남는다"
        # 델타(full=False)에는 안 싣는다 — 목록은 안 변하고, 매 틱 보내면 설명
        # 문자열이 그대로 흐른다(켜짐/꺼짐은 disabled_plugins 가 매번 나른다).
        assert "plugins" not in srv._status_msg(sess, full=False)
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_server_seeds_default_disabled_when_opts_absent(tmp_path=None):
    """opts.json 에 disabled_plugins 키가 없으면 default_enabled=False 플러그인을 시드.
    현재는 그런 플러그인이 없어 빈 집합이지만, 키가 생기면 그 값이 권위임을 확인한다."""
    srv, task, sock = await server_only()
    try:
        # 새 서버(opts 없음) → 시드 = default_disabled() = 빈 집합.
        assert srv.plugins.disabled == set()
        # 토글로 키를 만든 뒤 같은 sock 새 서버 → 저장된 값을 읽는다(시드 아님).
        srv.set_plugin_enabled("ncd", False)
        import pytmux
        srv2 = pytmux.Server(sock)
        assert "ncd" in srv2.plugins.disabled, "저장된 disabled_plugins 가 권위"
        assert "ncd" not in {n for (n, *_r) in srv2.plugins.commands}
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


# ── 클라 팝업: 토글 → set_plugin_enabled cmd ────────────────────────────────
async def test_plugin_manager_popup_toggle_sends_cmd():
    from pytmuxlib.clientscreens import PluginManagerScreen

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.push_screen(PluginManagerScreen())
        scr = await wait_mounted(pilot, "PluginManagerScreen", child="#plgbox")
        assert scr.__class__.__name__ == "PluginManagerScreen"
        # 목록 채우기는 on_mount 가 asyncio.create_task 로 미루므로, 채워지기
        # 전에 Space 를 누르면 highlighted_child 가 없어 토글이 조용히 안 먹는다.
        lv = scr.query_one(ListView)
        await wait_until(pilot, lambda: lv.highlighted_child is not None)
        # 첫 항목(활성) 위에서 Space → set_plugin_enabled(on=False) 전송.
        await pilot.press("space")
        await wait_until(pilot, lambda: bool(sent))
        assert sent and sent[0][0] == "set_plugin_enabled", sent
        assert sent[0][1].get("on") is False, sent
        # Esc 로 닫힘.
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.screen_stack[-1] is not scr)
        assert app.screen_stack[-1] is not scr
    await _with_app(body)


async def test_plugin_manager_click_outside_closes():
    """플러그인 관리 팝업(PluginManagerScreen) 박스(#plgbox) 바깥(백드롭) 클릭/터치 시
    dismiss(None) 로 닫힌다. 박스 안(목록 항목 등) 클릭은 닫지 않는다(InfoScreen·토큰
    팝업과 동일한 inside-box 판정)."""
    from pytmuxlib.clientscreens import PluginManagerScreen

    async def body(app, pilot, srv):
        app.push_screen(PluginManagerScreen())
        scr = await wait_mounted(pilot, "PluginManagerScreen", child="#plgbox")
        assert scr.__class__.__name__ == "PluginManagerScreen"

        class _W:
            def __init__(self, wid, parent=None):
                self.id = wid
                self.parent = parent

        class _Ev:
            def __init__(self, widget):
                self.widget = widget
                self.stopped = False

            def stop(self):
                self.stopped = True

        # 박스 안 클릭(목록 항목 → … → #plgbox) → 닫히지 않음
        ev_in = _Ev(_W("plg_clock", parent=_W("plgbox", parent=_W("screen"))))
        scr.on_click(ev_in)
        await pilot.pause(0.05)
        assert app.screen_stack[-1] is scr, "박스 안 클릭은 닫지 않는다"
        # 박스 바깥(백드롭) 클릭 → 닫힘
        ev_out = _Ev(_W("backdrop", parent=None))
        scr.on_click(ev_out)
        await wait_until(pilot, lambda: app.screen_stack[-1] is not scr)
        assert app.screen_stack[-1] is not scr, "바깥 클릭은 팝업을 닫는다"
        assert ev_out.stopped
    await _with_app(body)


async def test_plugin_manager_typing_filters_list():
    """플러그인 목록에 타이핑 찾기 — 글자를 치면 플러그인 이름으로 필터링."""
    from pytmuxlib.clientscreens import PluginManagerScreen

    async def body(app, pilot, srv):
        app.push_screen(PluginManagerScreen())
        scr = await wait_mounted(pilot, "PluginManagerScreen", child="#plgbox")
        lv = scr.query_one("#plglist", ListView)
        search_input = scr.query_one("#plgsearch", Input)
        # ⛔ **「하나라도 붙었다」로도, 「수가 멎었다」로도 세면 안 된다**(pytmux-473).
        #    ① 첫 고침 이전: `len(lv.children) > 0` 은 **첫 항목**에서 참이 되고 그때 센
        #       수는 아직 자라는 중인 값이었다(초기 11 · 필터 뒤 14 = 「필터링 후 늘었다」).
        #    ② 첫 고침(「수가 멎을 때까지」)도 모자랐다 — `_rebuild` 는 항목을 하나씩
        #       `await lv.append(...)` 로 붙이므로 **붙는 도중에도 수가 한 프레임 멎어
        #       보인다.** 그 뒤로는 간헐이 아니라 **매번** 떨어졌다(실측: 14 중 7·8·9 에서
        #       멎었다고 읽었다).
        #    ⇒ 「몇 개여야 하나」를 **화면 자신의 필터에게 묻는다.** `_matches` 는
        #       `_query` 의 순수 함수라 `_rebuild` 가 도는 중에도 안 낡는다(`_filtered` 는
        #       `_rebuild` 첫 줄에서야 갱신돼 그 창에서 옛 값이다 — 그래서 그걸 안 쓴다).
        #    ③ 수만 맞춰 보는 것도 모자랐다(pytmux-773 · CI windows 3.11: 「14 < 14」) — 새 질의의
        #       `_rebuild` 가 옛 줄을 다 거두기 전에는 **옛 줄 수가 새 기대와 같아 보이는** 창이
        #       있다. 그래서 수가 아니라 **붙은 줄의 id 가 기대 목록과 같아질 때까지** 기다린다.
        def _want_ids():
            names = [m[0] for m in scr._matches(scr._all_plugins)]
            return [f"plg_{n}" for n in names] or [None]   # 빈 결과 = id 없는 '결과 없음' 한 줄

        def _ids():
            return [c.id for c in lv.children]

        async def _rows():
            ok, snap = await wait_until_settled(
                pilot,
                lambda: _ids() == _want_ids(),
                lambda: (_ids(), _want_ids()),
            )
            assert ok, f"목록이 안 찼다(멎은 값 {snap} — (붙은 줄, 기대))"
            return len(lv.children)

        # 초기: 모든 플러그인 표시
        initial_count = await _rows()
        assert initial_count > 1, "최소 2개 이상 플러그인 있어야 함"

        # 'c' 입력 → clock, claude 등 c로 시작하는 플러그인만 필터링
        await pilot.press("c")
        # `_query` 와 이 칸의 값은 **같은 줄에서** 바뀐다 — 그걸 봐야 `_want()` 가 새 질의를
        # 가리킨다(안 그러면 옛 목록 수와 옛 기대가 맞아떨어져 조용히 통과한다).
        await wait_until(pilot, lambda: search_input.value == "c")
        filtered_count = await _rows()
        assert filtered_count < initial_count, f"필터링 후 줄어야 함: {filtered_count} < {initial_count}"

        # 다시 'l' 입력 → clock 정도만 남음
        await pilot.press("l")
        await wait_until(pilot, lambda: search_input.value == "cl")
        more_filtered = await _rows()
        assert more_filtered <= filtered_count, f"더 필터링되어야 함: {more_filtered} <= {filtered_count}"

        # Backspace → 'c' 로 돌아감
        await pilot.press("backspace")
        await wait_until(pilot, lambda: search_input.value == "c")
        back_count = await _rows()
        assert back_count == filtered_count, f"Backspace 후 이전 상태로: {back_count} == {filtered_count}"

        # Escape → 창 닫힘
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.screen_stack[-1] is not scr)
        assert app.screen_stack[-1] is not scr, "Escape 로 팝업 닫혀야 함"
    await _with_app(body)

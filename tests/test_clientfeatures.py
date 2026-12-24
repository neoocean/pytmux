"""정본 클라 → 기능 직접 호출(`pytmuxlib/clientfeatures.py` · pytmux-811 S12).

종전 `Registry.client_*` 순회를 기능 이름의 직접 호출로 풀었다. 의미가 바뀌면 안 되는 것이
셋이다 — 그래서 셋을 잰다:

- **차례** — 키·클릭은 «첫 처리자가 먹는다» 라 차례가 곧 결과다. 훅마다 실제로 불리는 차례를
  `features.FEATURE_PACKAGES` 순회(종전 레지스트리 차례)와 대조한다(차례 오라클). S13 이 레지스트리를
  지우면 이 오라클의 기대값도 고정 목록으로 옮겨야 한다.
- **끊지 않는 OR** — 오버레이 닫기와 1초 틱은 앞이 True 여도 뒤가 돈다.
- **메시지 위임** — 코어 `_dispatch` 가 모르는 `t` 일곱 종이 제 기능에 닿는다.

그리고 정적 게이트 둘: 정본 클라 모듈이 레지스트리(`.plugins.`)와 `attach_client(` 를 더는 안
부르고, 서버 프로세스는 `clientfeatures`·textual 을 안 읽는다.
"""
from __future__ import annotations

import contextlib
import importlib
import os
import re
import subprocess
import sys
from unittest.mock import patch

from harness import wait_mounted
from pytmuxlib import clientfeatures, features

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIB = os.path.join(_ROOT, "pytmuxlib")

#: `clientfeatures` 훅 → (종전 레지스트리 훅 이름들, 기록기가 돌려줄 «아무도 안 먹음» 값, 인자).
_HOOKS = {
    "handle_command": (("handle_command",), False, ("x", [])),
    "handle_message": (("handle_message",), False, ({"t": "?"},)),
    "render": (("client_render", "client_render_after"), None, (None, 0, 0)),
    "overlay": (("client_overlay",), None, (None, 0, 0, None)),
    "overlay_covers": (("client_overlay_covers",), False, (1,)),
    "overlay_key": (("client_overlay_key",), False, (None,)),
    "close_overlay": (("client_close_overlay",), False, (1,)),
    "tick": (("client_tick",), False, ()),
    "key": (("client_key",), None, (None,)),
    "mode_key": (("client_mode_key",), False, (None,)),
    "click": (("client_click",), False, (0, 0, 1)),
    "band_click": (("client_band_click",), False, (0, 0, 1)),
    "hit": (("client_hit",), False, (0, 0)),
    "panes_changed": (("client_panes_changed",), None, (set(),)),
    "status": (("client_status",), None, ({},)),
    "statusbar_init": (("client_statusbar_init",), None, (None,)),
    "statusbar_update": (("client_statusbar_update",), None, (None, {})),
    "statusbar_badges": (("client_statusbar_badges",), None, (None, [], 80, 0)),
    "statusbar": (("client_statusbar",), None, (None, [], 80, 0)),
    # (`status_tabs` — 통합 상태 팝업의 기능 탭 — 은 유일한 기여자 REC 와 함께 pytmux-930 에서 걷었다.)
    "tab_glyph": (("client_tab_glyph",), None, ({},)),
    "prompt_text": (("client_prompt_text",), None, (1,)),
    "input_badge": (("client_input_badge",), None, ()),
    "unload": (("client_unload",), None, ()),
}

#: 블록의 클라 훅은 `blocks.clientside` 의 모듈 함수다(정본 클라는 `clientfeatures` 로 그것을 직접 부른다).
_BLOCKS_SIDE = {
    "handle_command": "handle_command", "handle_message": "handle_message",
    "client_mode_key": "client_mode_key", "client_render_after": "client_render",
    "client_click": "client_click", "client_band_click": "client_band_click",
    "client_hit": "client_hit", "client_statusbar_badges": "client_statusbar_badges",
    "client_panes_changed": "forget_panes",
}


def _expected(attrs):
    """종전 레지스트리가 그 훅을 부르던 차례 — `FEATURE_PACKAGES`(옛 `PLUGIN_MODULES`) 차례에서 그 훅을 가진 것."""
    out = []
    for attr in attrs:
        for modname in features.FEATURE_PACKAGES:
            if modname == "pytmuxlib.blocks":
                # 블록의 옛 PLUGIN 메서드는 `clientside` 로 지연 위임하던 얇은 껍데기였다 — 그
                # 껍데기는 pytmux-812 S13a 에서 걷혔고, 훅 목록이 곧 `_BLOCKS_SIDE` 다.
                has = attr in _BLOCKS_SIDE
            else:
                has = callable(getattr(importlib.import_module(modname), attr, None))
            if has:
                out.append((modname, attr))
    return out


@contextlib.contextmanager
def _recording(ret, answer=None):
    """기능 쪽 훅 이름을 전부 기록기로 바꾼다. `answer(modname, attr)` 가 값을 주면 그것을,
    아니면 `ret` 를 돌려준다."""
    calls = []
    from pytmuxlib.blocks import clientside

    def rec(modname, attr):
        def fn(*a, **k):
            calls.append((modname, attr))
            got = answer(modname, attr) if answer else None
            return ret if got is None else got
        return fn

    with contextlib.ExitStack() as st:
        for modname in features.FEATURE_PACKAGES:
            mod = importlib.import_module(modname)
            for attrs, _r, _a in _HOOKS.values():
                for attr in attrs:
                    if modname == "pytmuxlib.blocks":
                        side = _BLOCKS_SIDE.get(attr)
                        if side:
                            st.enter_context(patch.object(clientside, side, rec(modname, attr)))
                    elif callable(getattr(mod, attr, None)):
                        st.enter_context(patch.object(mod, attr, rec(modname, attr)))
        yield calls


def test_every_hook_calls_features_in_the_old_registry_order():
    """차례 오라클 — 훅마다 불린 (기능, 훅) 열이 종전 레지스트리 순회와 **같다**."""
    for name, (attrs, ret, args) in _HOOKS.items():
        with _recording(ret) as calls:
            getattr(clientfeatures, name)(object(), *args)
        want = _expected(attrs)
        assert want, f"{name}: 기대가 비었다 — 오라클이 공허하다"
        assert calls == want, f"{name}: 차례가 갈렸다\n  got  {calls}\n  want {want}"


def test_init_state_follows_the_old_attach_client_order():
    # 옛 `attach_client` 는 모든 기능에서 `init_client` 한 줄이었다(S13a 에서 걷었다) — 그 차례 =
    # `init_client` 를 가진 기능의 `FEATURE_PACKAGES` 차례.
    want = [m for m in features.FEATURE_PACKAGES
            if callable(getattr(importlib.import_module(m), "init_client", None))]
    got = [m.__name__ for m in clientfeatures.INIT_ORDER]
    assert got == want, (got, want)


def test_caps_match_the_old_registry():
    # 종전 `Registry.client_caps()` 는 blocks 의 `client_caps = ("blocks",)` 하나였다 — 그 값은
    # 이제 `clientfeatures.CAPS` 한 자리에만 있다(S13a).
    assert clientfeatures.caps() == ["blocks"]


def test_close_overlay_and_tick_do_not_short_circuit():
    """앞이 True 여도 뒤가 돈다 — 같은 패널의 오버레이를 전부 닫고, IME 폴링은 매 틱 돈다."""
    first = lambda m, a: True if m == "pytmuxlib.overlays.calendar" else None  # noqa: E731
    with _recording(False, first) as calls:
        assert clientfeatures.close_overlay(object(), 1) is True
    assert [m for m, _ in calls] == ["pytmuxlib.overlays.calendar",
                                    "pytmuxlib.overlays.clock"], calls
    with _recording(False, first) as calls:
        assert clientfeatures.tick(object()) is True
    assert calls[-1] == ("pytmuxlib.ime", "client_tick"), \
        f"앞 기능이 True 라고 IME 틱을 건너뛰었다: {calls}"
    # 대조군: 끊는 훅은 첫 True 에서 멈춘다.
    blocks_eats = lambda m, a: True if m == "pytmuxlib.blocks" else None  # noqa: E731
    with _recording(False, blocks_eats) as calls:
        assert clientfeatures.handle_command(object(), "x", []) is True
    assert calls == [("pytmuxlib.blocks", "handle_command")], calls


def test_width_chaining_keeps_the_previous_width_on_none():
    seen = []

    def badges(modname, attr):
        seen.append(modname)
        return 7 if modname == "pytmuxlib.blocks" else None
    with _recording(None, badges):
        assert clientfeatures.statusbar_badges(object(), None, [], 80, 3) == 7
    with _recording(None):
        assert clientfeatures.statusbar(object(), None, [], 80, 5) == 5


def test_guards_swallow_feature_errors_where_the_registry_did():
    def boom(*a, **k):
        raise RuntimeError("x")
    from pytmuxlib import claude, ime
    with patch.object(claude, "client_prompt_text", boom):
        assert clientfeatures.prompt_text(object(), 1) is None
    with patch.object(ime, "client_input_badge", boom):
        assert clientfeatures.input_badge(object()) is None
    with patch.object(ime, "client_unload", boom):
        clientfeatures.unload(object())          # 예외 없음 — 종료 경로
    with patch.object(claude, "client_tab_glyph", lambda a, t: ""):
        assert clientfeatures.tab_glyph(object(), {}) is None, "빈 글리프는 없는 것"


#: 코어 `_dispatch` 가 모르는 `t` → 그것을 먹는 기능(종전 `handle_message` 구현 일곱).
_MESSAGES = {
    "blocks": "pytmuxlib.blocks",
    # (`token_log` — 토큰 팝업 회신 — 은 pytmux-884 에서 그 팝업과 함께 걷었다.)
    # (`namesync_config` — 이름 동기화 편집기 회신 — 은 pytmux-1056 에서 그 기능과 함께 걷었다.)
    "claude_sessions": "pytmuxlib.claude.resume",
    # (`mdir_list` — 파일 관리자 목록 회신 — 은 pytmux-1057 에서 그 기능과 함께 걷었다.)
    "nc_list": "pytmuxlib.ncd",
    "p4_changes": "pytmuxlib.p4changes",
}


async def test_dispatch_routes_each_feature_message_kind():
    """`_dispatch` 의 else 갈래가 일곱 종을 제 기능에 넘긴다 — 진짜 기능 판정(`t` 비교)을
    지나는지는 기록기가 아니라 **처리자 자신**이 답하게 해서 잰다(먹는 것은 제 `t` 뿐)."""
    from test_client import _with_app

    async def body(app, pilot, srv):
        for t, owner in _MESSAGES.items():
            got = []

            def answer(modname, attr, t=t, got=got):
                if attr == "handle_message":
                    got.append(modname)
                    return True if modname == owner else None
                return None
            with _recording(False, answer):
                app._dispatch({"t": t, "pane": 1, "blocks": []})
            assert got and got[-1] == owner, f"{t}: {got}"
            assert owner in got and got.index(owner) == len(got) - 1, \
                f"{t}: 제 기능에서 멈추지 않았다: {got}"
        # 진짜 처리자 — 블록 프레임은 블록 표를 채운다(기록기 없이).
        app._dispatch({"t": "blocks", "pane": 99, "blocks": [{"cmd": "a", "start": 0}]})
        assert app.pane_blocks.get(99), "blocks 프레임이 블록 표에 안 닿았다"
    await _with_app(body)


async def test_status_popup_has_only_the_server_tab():
    """통합 상태 팝업 = 서버 탭 하나 — 종전에는 REC(기능) 탭이 앞에 섰고 그 기여자가 pytmux-930 에서
    은퇴했다(`test_claude_token_wiring` 의 «claude 없이 클라» 시험에서 옮겨 온 단언)."""
    from test_client import _with_app

    async def body(app, pilot, srv):
        app._status_tab_initial = 2          # host 클릭 = 서버 탭 의도
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        names = [t[0] for t in scr._tabs]
        assert names == ["서버"], names
        assert scr._ti == 0, "initial=2 가 마지막 탭=서버(인덱스 0)로 클램프"
        await pilot.press("escape")
    await _with_app(body)


async def test_feature_entry_points_are_class_methods_and_state_is_set():
    """종전 `attach_client` 가 붙이던 진입점 서른둘은 앱 **클래스**의 메서드다(인스턴스 dict
    에 없다)이고, 상태는 `init_state` 가 세웠다."""
    from test_client import _with_app
    names = [n for n in vars(clientfeatures.FeatureAppMixin) if not n.startswith("__")]
    # pytmux-881: open_usage_view · pytmux-882: open_token_saver·_saver_display·_saver_action 은퇴 ·
    # pytmux-884: open_model_config·_apply_model_config·open_usage_panel·open_token_log·
    # open_claude_warn_info 은퇴, refresh_claude_usage(사용량 배지 · §13 Q2) 추가 ·
    # pytmux-930: show_capture_info(REC 정보 판) 은퇴 ·
    # pytmux-1057: request_mdir_list·_op·_view·_arc(파일 관리자) 은퇴 ·
    # pytmux-1056: open_namesync(규칙 편집기) 은퇴.
    assert len(names) == 18, names
    assert not [n for n in names if "mdir" in n], names
    assert "show_capture_info" not in names and "open_namesync" not in names

    async def body(app, pilot, srv):
        for n in names:
            assert n not in vars(app), f"{n} 가 인스턴스에 붙어 있다(옛 attach_client 모양)"
            assert callable(getattr(app, n)), n
        for attr in ("clock_panes", "calendar_panes", "_calendar_nav_zones", "pane_claude",
                     "_perm_zone", "_remote_zone", "_interrupt_zone",
                     "ph_panes", "ime_show", "pane_blocks"):
            assert hasattr(app, attr), attr
        # 토큰 수치 클릭존은 그 팝업과 함께 걷었다(pytmux-884).
        assert not hasattr(app, "_tokens_zone")
        # 진입점이 실제로 돈다 — 상태줄 시각 클릭과 같은 길.
        pid = app.layout.get("active")
        app.toggle_clock(pid)
        assert pid in app.clock_panes
        app.toggle_calendar(pid)
        assert pid in app.calendar_panes and pid not in app.clock_panes, "한 패널엔 한 오버레이"
        assert app._close_overlay(pid) and not app.calendar_panes
    await _with_app(body)


# ── 정적 게이트 ────────────────────────────────────────────────────────────────
_ENTRY = ("toggle_clock|set_clock|toggle_calendar|set_calendar|calendar_nav|request_nc_list|"
          "request_nc_find|"
          "request_p4_changes|request_p4_describe|"
          "open_prompt_history|request_claude_sessions|"
          "_update_claude|interrupt_pane|_toggle_remote_control|"
          "open_remote_control|_footer_zone_at|open_perm_mode|refresh_claude_usage")


def test_canonical_client_no_longer_reaches_the_registry():
    files = sorted(f for f in os.listdir(_LIB) if f.startswith("client") and f.endswith(".py"))
    files.append(os.path.join("blocks", "clientside.py"))
    assert len(files) > 8, files
    bad = []
    for rel in files:
        src = open(os.path.join(_LIB, rel), encoding="utf-8").read()
        for pat in (r"\.plugins\.", r"attach_client\(", r"\bplugins\.load\b",
                    r"getattr\((?:self|self\.app|app), \"(?:%s)\"" % _ENTRY):
            for m in re.finditer(pat, src):
                line = src.count("\n", 0, m.start()) + 1
                bad.append(f"{rel}:{line}: {m.group(0)}")
    assert not bad, "정본 클라가 레지스트리·getattr 방어를 아직 쓴다:\n" + "\n".join(bad)


def test_server_process_does_not_import_clientfeatures_or_textual():
    code = ("import sys; import pytmuxlib.server, pytmuxlib.serverio; "
            "from pytmuxlib import features; features.import_all(); "
            "bad = sorted(m for m in sys.modules if m == 'pytmuxlib.clientfeatures' "
            "or m.split('.')[0] == 'textual'); print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=_ROOT, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, f"서버 프로세스가 읽었다: {r.stdout} {r.stderr[-400:]}"


def test_clientfeatures_itself_does_not_import_textual():
    code = ("import sys; import pytmuxlib.clientfeatures; "
            "bad = sorted(m for m in sys.modules if m.split('.')[0] == 'textual'); "
            "print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=_ROOT, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, f"clientfeatures 가 textual 을 읽는다: {r.stdout} {r.stderr[-400:]}"


async def test_status_and_tab_glyph_are_wired_at_their_call_sites():
    """붙이는 자리까지 단언한다(값을 만드는 함수만 재면 호출을 지워도 통과한다):
    ① 코어 `_dispatch` 의 status 가 기능 흡수(`clientfeatures.status`)를 부른다 — IME 표시
    여부·프롬프트 히스토리 줄 수가 앱에 닿는다. ② 탭바 라벨이 Claude 상태 글리프를 접두로 단다."""
    from test_client import _with_app

    async def body(app, pilot, srv):
        sess = srv.ensure_default_session(80, 24)
        msg = srv._status_msg(sess, full=True)
        msg["ime_show"] = not app.ime_show
        want = not app.ime_show
        app._dispatch(msg)
        assert app.ime_show is want, "status 의 ime_show 가 앱에 안 닿았다(흡수 호출 없음)"
        tabs = [{"index": 0, "name": "w", "active": True, "claude": "busy"}]
        app.tabbar.set_tabs(tabs, 0)
        labels = app.tabbar._labels()
        assert any("◐" in s for s in labels), f"탭 라벨에 Claude 글리프가 없다: {labels}"
    await _with_app(body)

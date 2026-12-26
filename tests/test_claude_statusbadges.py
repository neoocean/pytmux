"""claude-code 상태줄 표식을 **한 벌로 합친 것**이 종전 출력을 재현하는가 (M4 P6 후반).

# 왜 골든이 먼저인가

이 자리는 "없는 것을 만든다"가 아니라 **"두 벌을 합친다"** 였다. 정본(`clientstatus.
render_segs`)과 네이티브(GUI 가 날 필드로 자기가 조립하던 `claude_badge`)가 같은 것을
서로 다르게 그리고 있었고, 합치면 **둘 중 하나가 조용히 바뀐다**. 시계·달력에서 배운
규율이 그래서 "합치기 전 대조 + 골든"이다(08-02b: *"합치면 오라클을 하나 잃는다 —
두 벌이 서로를 검증하던 것"*).

여기 적힌 기대값은 **합치기 전 정본이 실제로 그리던 글**이다. 규칙을 옮긴 뒤에도
글자 하나까지 같아야 한다.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pytmuxlib import i18n  # noqa: E402
from pytmuxlib import features  # noqa: E402

features.import_all()   # 기능 import → i18n 카탈로그 등록(종전 `plugins.load()` 의 부수효과)


def _mod():
    """플러그인 디렉토리 이름에 `-` 가 있어 평범한 `import` 문이 안 된다 — 파일 경로로
    직접 물린다(플러그인 모듈을 재는 다른 테스트와 같은 방식)."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "pytmuxlib", "claude", "statusbadges.py")
    spec = importlib.util.spec_from_file_location("_cc_statusbadges", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _texts(fields, lang="ko"):
    i18n.set_locale(lang)
    try:
        return [(b["kind"], b["text"]) for b in _mod().badges(fields)]
    finally:
        i18n.set_locale("ko")


def test_the_merged_rule_reproduces_what_the_canonical_used_to_draw():
    # 합치기 전 정본이 그리던 것 — 모델 배지 + 5시간 사용률.
    got = _texts({"claude_active": True, "claude_model": "opus-5", "tok5h_pct": 12})
    assert got == [("model", "opus-5"), ("usage", "12%/5h 사용")], got


def test_the_weekly_limit_sits_next_to_the_5h_limit():
    # 2026-11-30 요청 「최하단의 5시간 한도 표시에 주간 한도 표시도 추가」 — **같은 배지**에
    # 잇는다(클릭존·esc 동선이 그대로). 두 로케일 다, 재료(i18n)도 함께.
    f = {"claude_active": True, "claude_model": "opus-5", "tok5h_pct": 42, "tok7d_pct": 18}
    assert _texts(f) == [("model", "opus-5"), ("usage", "42%/5h · 18%/주 사용")]
    assert _texts(f, lang="en")[1] == ("usage", "42%/5h · 18%/wk used")
    usage = [b for b in _mod().badges(f) if b["kind"] == "usage"][0]
    assert usage["i18n"]["text"]["fmt"] == "{pct}%/5h · {wk}%/주 사용", usage
    # 대조군 — 주간 실측이 없으면 종전 글 그대로(지어내지 않는다).
    assert _texts({"claude_active": True, "tok5h_pct": 42, "tok7d_pct": None}) == [
        ("usage", "42%/5h 사용")]


def test_the_server_fills_the_weekly_field_from_the_usage_api():
    # 서버 쪽 재료 — OAuth 사용량 API 의 week_all 이 `tok7d_pct` 가 된다.
    # pytmux-880(Q7): 배지는 서버 계정의 값 하나 — 패널 계정이 달라도 숨기지 않는다.
    import importlib
    cc = importlib.import_module("pytmuxlib.claude")

    class P:
        _claude = True
        _claude_account = None

    class S:
        _usage = {"session": {"pct": 42}, "week_all": {"pct": 18}, "account": "a"}

    p = P()
    assert cc._tok7d_pct(S(), p) == 18
    p._claude_account = "b"
    assert cc._tok7d_pct(S(), p) == 18, "계정 불일치 숨김이 남아 있다(Q7 로 걷었다)"
    p._claude = False
    assert cc._tok7d_pct(S(), p) is None

def test_a_sonnet_pane_shows_the_weekly_number_instead():
    # 5h ↔ 주간 Sonnet 은 상호배타다(서버가 한쪽만 채운다).
    got = _texts({"claude_active": True, "week_sonnet_pct": 40})
    assert got == [("usage", "40%/주(Sonnet)")], got


def test_an_unmeasured_pane_still_takes_the_spot():
    # ★ 비워 두면 사용자는 "사용량 표시가 없는 클라"를 본다(제보 2026-06-18).
    got = _texts({"claude_active": True})
    assert got == [("usage", "?%/5h 사용")], got


def test_nothing_is_drawn_for_a_pane_that_is_not_claude():
    assert _texts({"claude_active": False, "claude_model": "opus-5"}) == []


def test_the_warning_comes_after_the_usage_and_no_countdown_is_drawn():
    # 순서는 뜻의 일부다 — 정본의 종전 순서 그대로.
    # ⏳ 자동재개 카운트다운(`pending`)은 pytmux-526 에서 기능째 걷었다 — 옛 서버가
    # `claude_pending` 을 실어 보내도 그 배지는 다시 안 선다.
    got = _texts({
        "claude_active": True, "tok5h_pct": 5,
        "claude_pending": {"eta": 30},
        "claude_warn": "⚠ 동일 결과 3회 반복 — 루프 의심",
        "claude_warn_kind": "repeat", "claude_warn_n": 3,
    })
    assert [k for k, _ in got] == ["usage", "warn"], got
    # ⚠ 뒤 공백 하나가 더 붙는다(컬러 이모지가 다음 칸을 먹는다 — 제보 2026-06-17).
    assert got[1][1] == " ⚠  동일 결과 3회 반복 — 루프 의심 ", got[1]


def test_every_composed_badge_carries_the_ingredients_to_be_retranslated():
    """자리가 있는 글은 **전부** 재료를 싣는다 — 안 실으면 영어 클라에 한국어가 뜬다.

    GUI 는 종전에 이 줄을 자기가 조립해 그 문제가 없었으므로, 재료 없이 옮기는 것은
    회귀다(로케일 ⓑ)."""
    for fields in (
        {"claude_active": True, "tok5h_pct": 12},
        {"claude_active": True, "week_sonnet_pct": 40},
        {"claude_warn": "⚠ x", "claude_warn_kind": "repeat", "claude_warn_n": 2},
    ):
        for b in _mod().badges(fields):
            if "{" in b["text"] or any(c.isdigit() for c in b["text"]):
                assert "i18n" in b, f"재료 없이 나간다: {b}"
                assert b["i18n"]["text"]["fmt"], b


def test_the_english_locale_is_actually_reachable():
    """정본 카탈로그에 en 이 있으니 서버가 en 이면 영어가 나온다 — 재료의 전제다."""
    assert _texts({"claude_active": True, "tok5h_pct": 12}, lang="en") == [
        ("usage", "12%/5h used")
    ]


# ---- 누르는 자리 (pytmux-20) ------------------------------------------------
#
# 이 칸은 오래 비어 있었고 그 이유가 적혀 있었다: *"`do` 를 실어 두면 선언은 있고 배선이
# 없는 칸이 하나 더 생긴다."* 한도 판(`usage-panel`)이 Tier C 화면을 내면서 조건이 섰다.
# pytmux-884(토큰 은퇴 B5): 그 판과 토큰 팝업·모델 고르개를 걷었다 — 사용량·컨텍스트 배지는
# 이제 **동작**(`claude-usage` → OAuth 사용량 API 를 지금 다시 부른다 · §13 Q2)을 싣고, 모델·경고
# 배지는 아무것도 안 싣는다(§13 Q3 · Q4).


def test_only_the_badge_with_somewhere_to_go_is_clickable():
    """`do` 는 **누르면 실제로 무언가 일어나는 표식에만** 실린다.

    넓게 실으면 눌리는 것처럼 보이고 아무 일도 안 나는 칸이 생긴다 — 종전에 이 칸을
    통째로 비워 둔 바로 그 이유다."""
    got = _mod().badges({"claude_active": True, "claude_model": "opus-5",
                         "tok5h_pct": 12,
                         "claude_warn": "⚠ x"})
    opens = {b["kind"]: b.get("do") for b in got}
    # ★ 목적지는 **정본 클릭과 같은 일**이다(pytmux-884 · 604): 사용량 배지 = 사용량 다시
    #   부르기(정본 `refresh_claude_usage` = `:claude-usage`). 모델·경고 배지는 누르는 자리가 아니다.
    assert opens["usage"] == "claude-usage", opens
    # 정본 하단 동선(`_status_buttons`)에 드는 배지만 `nav` 다 — 모델·경고 배지는 아니다.
    navs = {b["kind"] for b in got if b.get("nav")}
    assert navs == {"usage"}, navs
    for kind in ("model", "warn"):
        assert opens[kind] is None, f"{kind} 에 갈 곳이 없는데 누를 자리를 만들었다: {opens}"


def test_the_name_it_carries_is_one_the_plugin_actually_runs():
    """실어 보내는 이름이 **그 기능이 실제로 도는 이름**이라야 한다.

    한 글자만 달라도 눌러도 아무 일이 안 난다(그리고 그건 조용하다) — 죽은 명령
    (pytmux-35)이 정확히 그 부류다. 그래서 표를 눈으로 옮기지 않고 **양쪽에 물어** 맞춘다.
    """
    import importlib
    plug = importlib.import_module("pytmuxlib.claude")
    got = _mod().badges({"claude_active": True, "tok5h_pct": 12})
    name = next(b["do"] for b in got if b["kind"] == "usage")
    # 그 이름은 명령 표가 **서버 액션**으로 옮기는 이름이다(`refresh_usage`) — 서버의
    # `plugin_cmd`·`plugin_open` 이 같은 표로 푼다(pytmux-884 · 배포된 GUI 이진은 `plugin_open`).
    assert plug.plugin_command_action(name, []) == ("refresh_usage", {}), name
    from pytmuxlib.servercmd import _CMD_TABLE
    assert "refresh_usage" in _CMD_TABLE
    # 정본의 명령 갈래도 같은 이름을 받는다(팔레트에서 되는 것이 여기서도 돼야 한다).
    # (무인자 표는 도구 표 `TOOL_NOARG` 다 — pytmux-807 S08.)
    from pytmuxlib.tooltable import TOOL_NOARG
    assert name in TOOL_NOARG, name


def _cmdmap():
    import importlib
    return importlib.import_module("pytmuxlib.claude.cmdmap")


def test_the_table_never_names_an_action_the_server_does_not_accept():
    """⛔ **이 오라클이 이 표의 존재 이유다.** 서버가 안 받는 액션을 표가 이름 대면 그
    명령은 눌러도 **조용히 아무 일도 안 한다** — 종전(거절 알림)보다 더 조용하다.

    ⚠ **받는 자리가 둘이다**: 코어 명령표(`servercmd._CMD_TABLE`)와 플러그인
    `server_command`. 한쪽만 보면 산 명령을 죽은 것으로 읽는다 — 2026-08-03 에 실제로
    그렇게 오판해 `claude-token-account`(주인은 코어 표였다 · pytmux-885 에서 은퇴)를 표에서
    뺄 뻔했다."""
    import json, io, os
    from pytmuxlib.servercmd import _CMD_TABLE
    fx = json.load(io.open(os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "client", "crates", "proto", "tests", "fixtures",
        "server_actions.json"), encoding="utf-8"))
    known = set(fx["actions"]) | set(_CMD_TABLE)
    cm = _cmdmap()
    bad = []
    # ⚠ 인자에 따라 **액션이 갈리는** 이름이 있다(`prompt-clear-queue`: 무인자면 화면,
    #    인자가 있으면 쌓기·비우기 — pytmux-35). 무인자 하나만 물으면 그 이름의 액션을
    #    통째로 안 재게 되므로 몇 가지 인자로 눌러 본다. `None` 은 *"이번엔 액션이
    #    아니다"* 이지 실패가 아니다.
    for name in cm.names():
        got = [cm.to_action(name, a) for a in ([], ["-c"], ["아무 말"])]
        assert any(g is not None for g in got), \
            f"{name}: 어떤 인자로도 액션이 안 나온다 — 표에 이름만 있고 뜻이 없다"
        for g in got:
            if g is not None and g[0] not in known:
                bad.append((name, g[0]))
    assert not bad, f"서버가 안 받는 액션을 표가 이름 댄다: {bad}"


def test_a_core_table_action_is_reachable_through_the_new_path():
    """★ 위 오판의 회귀 가드 — **코어 표가 받는 액션**도 `plugin_cmd` 로 닿아야 한다.

    종전 설계는 플러그인 `server_command` 만 물어서, 주인이 코어 표인 액션
    (`set_claude_account` — pytmux-885 에서 은퇴)은 새 길에서 죽었다. 지금은 서버가 **코어 표를
    먼저** 본다. 기능 액션도 표의 줄이다(pytmux-809 S10) — 인자를 실은 이름 하나로 잰다."""
    from pytmuxlib.servercmd import _CMD_TABLE
    cm = _cmdmap()
    action, kw = cm.to_action("prompt-clear-message", ["나"])
    assert action == "set_prompt_clear_message" and kw == {"msg": "나"}, (action, kw)
    assert action in _CMD_TABLE, "코어 표가 이 액션을 안 받는다(전제가 바뀌었다)"
    # 미등록 이름은 액션으로 풀리지 않는다.
    assert cm.to_action("claude-token-account", ["나"]) is None


def test_the_server_runs_the_same_command_the_canonical_sends():
    """정본이 `send_cmd(action, **kw)` 로 치는 것을 서버가 **같은 표로** 푼다.

    두 소비자가 같은 표를 쓴다는 것이 이 슬라이스의 전부다 — 갈리면 네이티브에서만
    죽는 명령이 다시 생긴다."""
    import importlib
    plug = importlib.import_module("pytmuxlib.claude")
    # 3-state 인자가 실제로 파싱돼 넘어가는지까지 본다(무인자 토글로 걸면 반쪽이 된다).
    cm = _cmdmap()
    assert cm.to_action("claude-auto-redraw", ["corruption"]) == (
        "set_claude_auto_redraw", {"value": "corruption"})
    # 걷은 이름(pytmux-526)은 표에 없다 — 서버가 화면 경로로 넘기고 거기서도 안 산다.
    assert cm.to_action("claude-resume-verify", ["strict"]) is None
    assert cm.to_action("auto-resume", ["on"]) is None
    assert cm.to_action("prompt-clear-message", ["작업", "끝"]) == (
        "set_prompt_clear_message", {"msg": "작업 끝"})
    # 플러그인 훅은 **옮기기만** 한다 — 실행은 서버가 한다(그래야 코어 표가 받는
    # 액션도 산다). 그 훅이 정본과 같은 표를 쓰는지 본다.
    assert plug.plugin_command_action("claude-auto-redraw", ["idle"]) == (
        "set_claude_auto_redraw", {"value": "idle"})
    # 내 것이 아니면 None — 서버가 화면 경로로 넘어간다.
    assert plug.plugin_command_action("ncd", []) is None


def test_a_screen_command_still_reaches_its_screen_through_the_new_path():
    """`plugin_cmd` 는 못 알아들으면 **화면 경로로 넘어간다** — 그래야 클라가 갈래를
    안 정해도 된다(갈래를 클라가 들면 서버와 갈리고, 갈린 순간 조용히 죽는다).
    (종전에는 한도 판 `usage-panel` 로 쟀다 — pytmux-884 에서 은퇴해 권한모드 판으로 옮겼다.)"""
    import importlib
    plug = importlib.import_module("pytmuxlib.claude")
    # 권한모드 판은 명령 표에 없다(화면이다) → 훅은 None 을 돌려준다.
    assert plug.plugin_command_action("claude-perm-mode", []) is None

    class _Pane:
        id = 1
        _claude = "idle"
        _claude_perm_mode = "default"

    class _Win:
        active_pane = _Pane()

        def panes(self):
            return [self.active_pane]

        def pane_by_id(self, pid):
            return self.active_pane if pid == 1 else None

    class _Sess:
        active_window = _Win()
        windows = [active_window]

    spec = plug.plugin_screen(object(), _Sess(), {"do": "open", "name": "claude-perm-mode",
                                                  "args": ["1"]})
    assert spec and spec["id"] == "claude-perm-mode", spec


async def test_the_new_command_actually_moves_server_state():
    """★ **호출부 오라클** — 표가 맞아도 서버가 안 부르면 명령은 여전히 죽어 있다.

    라이브 서버에 `plugin_cmd` 를 먹여 상태가 실제로 움직이는지 본다. 종전에는 이 이름이
    `plugin_open` 으로 가서 *"화면 스펙을 제공하지 않습니다"* 로 거절당했다."""
    from harness import server_only, teardown
    from pytmuxlib.servercmd import _CMD_TABLE
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)

        class _C:
            def __init__(self):
                self.plugin_state = {}
                self._cells_at = 1.0
                self.notices = []

            def notice(self, *a, **kw):
                self.notices.append(a)

        client = _C()
        handler, _disp = _CMD_TABLE["plugin_cmd"]
        # 3-state 인자가 그 줄에서 이어 쳐 온 모양 그대로.
        await handler(srv, client, sess,
                      {"name": "claude-auto-redraw", "args": ["corruption"]})
        assert srv.claude_auto_redraw == "corruption", srv.claude_auto_redraw
        await handler(srv, client, sess,
                      {"name": "claude-auto-redraw", "args": ["off"]})
        assert srv.claude_auto_redraw == "off", srv.claude_auto_redraw
        # 인자를 실은 액션도 같은 길로 닿는다(2026-08-03 오판의 회귀 가드 · 종전 예였던
        # `claude-token-account` 는 pytmux-885 에서 은퇴했다).
        await handler(srv, client, sess,
                      {"name": "prompt-clear-message", "args": ["나"]})
        assert srv.prompt_clear_message == "나", srv.prompt_clear_message
    finally:
        await teardown(srv, task, sock)


# ── pytmux-923: 컨텍스트 사용률(`ctx:N%`)도 규칙 한 벌에 싣는다 ─────────────────────
#
# 정본은 `ctx:N%` 를 모델과 한도 사이(` opus-5 · ctx:98% · 12%/5h 사용 `)에 그렸는데, 그 글은
# 규칙 밖에서 `status.claude_usage` 를 직접 읽었다 — 그래서 `plugin_badges` 에 안 실렸고 GUI 는
# 그 자리를 아예 몰랐다. 이제 규칙이 `ctx` 표식을 내고 두 클라가 같은 목록을 그린다.
#
# 되돌리면 실패해야 하는 오라클:
#   · `badges` 의 `ctx` append 를 지우면 → 아래 셋(규칙 · 서버 와이어 · 정본 상태줄 — 음성 시험은 그대로 통과)
#   · `_fields_of` 의 `claude_usage` 를 지우면 → test_the_canonical_bar_still_draws_ctx_between_model_and_limit
#   · `render_segs` 의 `_rule["ctx"]` 읽기를 지우면 → 같은 시험

def test_the_context_badge_sits_between_the_model_and_the_limit():
    f = {"claude_active": True, "claude_model": "opus-5", "claude_usage": "ctx:42%",
         "tok5h_pct": 12}
    assert _texts(f) == [("model", "opus-5"), ("ctx", "ctx:42%"), ("usage", "12%/5h 사용")]
    ctx = [b for b in _mod().badges(f) if b["kind"] == "ctx"][0]
    # 정본은 이 글을 한도 글과 한 클릭존(`_usage_zone`)으로 묶는다 — 누르면 같은 일(사용량
    # 다시 부르기 · pytmux-884 §13 Q2).
    assert ctx.get("do") == "claude-usage", ctx
    # 정본 esc 하단 동선의 «사용량» 한 칸이 둘을 함께 덮는다 — 여기에 `nav` 를 또 실으면
    # GUI 동선에만 칸이 하나 는다.
    assert not ctx.get("nav"), ctx
    assert ctx["theme"] == {"b": "secondary"}, ctx
    # 화면에서 읽은 그대로 — 근사(`~`)·창 크기 꼬리도 글자 하나 안 바꾼다.
    f["claude_usage"] = "ctx:~7%/1M"
    assert _texts(f)[1] == ("ctx", "ctx:~7%/1M")


def test_no_context_badge_without_a_ctx_value():
    base = {"claude_active": True, "tok5h_pct": 12}
    # 값 없음 · 토큰 폴백 · 배지만 있는 값 — 정본이 안 그리던 셋이다.
    for cu in (None, "", "12k tok", "1M ctx"):
        kinds = [k for k, _ in _texts(dict(base, claude_usage=cu))]
        assert kinds == ["usage"], (cu, kinds)
    # Claude 패널이 아니면 값이 남아 있어도 안 그린다(`claude_active` 가 문이다).
    assert _texts({"claude_active": False, "claude_usage": "ctx:42%"}) == []


def test_the_canonical_bar_still_draws_ctx_between_model_and_limit():
    """★ 골든은 **옮기기 전 정본이 그리던 글**이다(2026-12-11 · 같은 입력으로 HEAD 에서 뜸)."""
    import importlib
    cs = importlib.import_module("pytmuxlib.claude.clientstatus")

    class _S:
        pass

    st = _S()
    cs.init_defaults(st)
    st.focus_btn = None
    cs.absorb(st, {"active_pane": 1, "claude_active": True, "claude_model": "opus-5",
                   "claude_usage": "ctx:98%", "tok5h_pct": 12})
    segs = []
    cs.render_segs(st, segs, 100, w0=0)
    assert "".join(s.text for s in segs) == " opus-5 · ctx:98% · 12%/5h 사용 ", segs
    # 정본의 «지속 표시» — 같은 패널에서 값이 잠깐 비어 와도 지킨다(규칙이 그 값을 읽는다).
    cs.absorb(st, {"active_pane": 1, "claude_active": True, "claude_model": "opus-5",
                   "claude_usage": None, "tok5h_pct": 12})
    segs = []
    cs.render_segs(st, segs, 100, w0=0)
    assert "ctx:98%" in "".join(s.text for s in segs), segs


async def test_the_server_ships_the_context_badge_read_from_the_footer():
    """footer `98% context used` → 서버 `claude_usage` → **와이어의 `plugin_badges`**(GUI 가 그리는 것).
    호출부까지 잰다 — 규칙만 재면 서버가 그 목록을 안 실어도 통과한다."""
    from harness import server_only, teardown
    fix = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "claude",
                       "ctx_used.txt")
    raw = open(fix, "rb").read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        p.pty.write = lambda b: None
        # 대조군 — Claude 화면 전에는 표식이 없다.
        st = srv._status_msg(sess, full=True)
        assert not any(b.get("kind") == "ctx" for b in st.get("plugin_badges", [])), st
        srv._ingest_slice(p, raw)
        srv._scan_claude(sess, win)
        assert p._claude, "fixture 가 Claude 화면으로 안 읽혔다"
        st = srv._status_msg(sess, full=True)
        kinds = [(b.get("kind"), b.get("text")) for b in st.get("plugin_badges", [])]
        assert ("ctx", "ctx:98%") in kinds, kinds
        # 차례는 뜻의 일부다 — 한도 글 앞.
        assert [k for k, _ in kinds].index("ctx") < [k for k, _ in kinds].index("usage"), kinds
    finally:
        await teardown(srv, task, sock)


# ── pytmux-928: esc «사용량» 포커스가 덮는 묶음을 규칙이 선언한다(`zone`) ────────────────
#
# 정본은 ctx 글과 한도 글을 한 세그먼트(`render_segs` 의 `rest`)로 그려 «사용량» 포커스가 둘을
# 함께 칠한다. GUI 는 칩 여럿이라 그 묶음을 서버가 `zone` 으로 선언한다 — 그 선언이 **정본이
# 실제로 칠하는 것과 같은가**를 정본을 그려서 잰다(선언을 옮겨 적지 않는다).
#
# 되돌리면 실패해야 하는 오라클:
#   · ctx 배지의 `zone` 을 지우면 → test_the_declared_zone_is_what_the_canon_lights_up(ctx 두 경우)
#   · 한도 배지의 `zone` 을 지우면 → 같은 시험(모든 경우)

def _canon_lit(fields):
    import importlib
    cs = importlib.import_module("pytmuxlib.claude.clientstatus")

    def render(focus):
        class _S:
            pass

        st = _S()
        cs.init_defaults(st)
        st.focus_btn = focus
        cs.absorb(st, dict(fields, active_pane=1))
        segs = []
        cs.render_segs(st, segs, 100, w0=0)
        return segs

    plain, hot = render(None), render("usage")
    assert [s.text for s in plain] == [s.text for s in hot]
    lit = [h.text for p, h in zip(plain, hot) if p.style != h.style]
    return [part for seg in lit for part in seg.split(" · ")]


def test_the_declared_zone_is_what_the_canon_lights_up():
    # 세 경우와 «정본이 칠하는 배지 번호» 는 GUI 오라클(`session_view_tests.rs` 의
    # `usage_focus_cases`)이 먹이는 것과 같다 — 거기 적힌 번호가 정본 답이라는 근거가 여기다.
    for fields, want in (
        ({"claude_active": True, "claude_model": "opus-5", "claude_usage": "ctx:42%",
          "tok5h_pct": 12}, [1, 2]),
        ({"claude_active": True, "claude_model": "opus-5", "tok5h_pct": 12}, [1]),
        ({"claude_active": True, "claude_usage": "ctx:42%", "tok5h_pct": 12}, [0, 1]),
    ):
        i18n.set_locale("ko")
        got = _mod().badges(fields)
        nav = [b for b in got if b.get("nav")]
        assert len(nav) == 1, got
        lit = _canon_lit(fields)
        assert [i for i, b in enumerate(got) if b["text"] in lit] == want, (fields, lit, got)
        zoned = [b["text"] for b in got if nav[0].get("zone") and b.get("zone") == nav[0]["zone"]]
        assert zoned == lit, (fields, zoned, lit)
    # 묶음은 «사용량» 존뿐이다 — 모델·경고는 혼자다(누르는 자리도 동선의 칸도 아니다).
    got = _mod().badges({"claude_active": True, "claude_model": "opus-5", "claude_usage": "ctx:1%",
                         "tok5h_pct": 1, "claude_warn": "⚠ x"})
    assert {b["kind"] for b in got if b.get("zone")} == {"ctx", "usage"}, got


# ── pytmux-1107: 화면이 모델·컨텍스트를 말하지 않는 Claude(전체화면 Claude) ─────────────────
#
# 제보(2026-12-26): 상태줄에 한도 배지 하나만 있었다. 모델과 컨텍스트는 화면 글자에서만 읽는데
# 그 화면에는 모델 서명도 `ctx:N%` 도 없다. 그때는 그 패널 기록의 마지막 응답이 말하는 것을 쓴다.
#
# 되돌리면 실패해야 하는 오라클(손으로 확인):
#   · `_model_text` 의 기록 폴백을 지우면 → …gets_its_model_and_context_from_the_record(모델)
#   · `_usage_text` 의 기록 폴백을 지우면 → 같은 시험(ctx)
#   · `_scan_claude` 의 `_xc_meta_dirty` 를 지우면 → 같은 시험(«기록이 자랐다» — status 가 안 나간다)
#   · 화면 우선을 뒤집으면 → test_what_the_screen_says_wins_over_the_record

def _said(model, read):
    import json
    usage = {"input_tokens": 12, "cache_creation_input_tokens": 3000,
             "cache_read_input_tokens": read, "output_tokens": 9}
    return json.dumps({"type": "assistant", "message": {
        "model": model, "usage": usage, "content": [{"type": "text", "text": "답"}]}}) + "\n"


def _kinds(st):
    return [(b.get("kind"), b.get("text")) for b in st.get("plugin_badges", [])]


async def _claude_pane_with_record(tmp):
    """Claude 화면(모델·ctx 글 없음)이 뜬 패널 + 그 패널의 기록 파일."""
    import json
    from harness import server_only
    fix = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "claude", "idle.txt")
    raw = open(fix, "rb").read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    record = os.path.join(tmp, "s1.jsonl")
    with open(record, "w", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        fh.write(_said("claude-fable-5-2", 181_309))
    srv, task, sock = await server_only()
    srv._xc_find_path = lambda pane, pid: record       # 프로세스 탐색 대신 이 파일
    sess = srv.ensure_default_session(80, 24)
    win = sess.active_window
    p = win.active_pane
    p.pty.write = lambda b: None
    srv._ingest_slice(p, raw)
    srv._scan_claude(sess, win)
    assert p._claude, "fixture 가 Claude 화면으로 안 읽혔다"
    assert not p._claude_model and not p._claude_usage, "이 화면은 모델·ctx 를 말하지 않아야 한다"
    return srv, task, sock, sess, win, p, record


async def test_a_claude_that_names_nothing_on_screen_gets_its_model_and_context_from_the_record():
    import tempfile
    from harness import teardown, wait_for
    with tempfile.TemporaryDirectory() as tmp:
        srv, task, sock, sess, win, p, record = await _claude_pane_with_record(tmp)
        try:
            def kinds():
                srv._scan_claude(sess, win)
                return _kinds(srv._status_msg(sess, full=True))
            want = [("model", "fable-5.2"), ("ctx", "ctx:184k")]
            assert await wait_for(lambda: kinds()[:2] == want), kinds()
            st = srv._status_msg(sess, full=True)
            assert (st["claude_model"], st["claude_usage"]) == ("fable-5.2", "ctx:184k"), st

            # 화면은 그대로인데 기록이 자랐다 — 스캔이 «바뀌었다» 고 답해야 status 가 나간다.
            with open(record, "a", encoding="utf-8", newline="") as fh:
                fh.write(_said("claude-haiku-4-5-20251001", 40_488))
            changed = []

            def grew():
                changed.append(srv._scan_claude(sess, win))
                return getattr(p, "_xc_meta", None) == ("claude-haiku-4-5-20251001", 43_500)
            assert await wait_for(grew, timeout=8.0), getattr(p, "_xc_meta", None)
            changed.append(srv._scan_claude(sess, win))
            assert any(changed), "기록이 자랐는데 스캔이 «안 바뀌었다» 고 했다 — status 가 안 나간다"
            assert _kinds(srv._status_msg(sess, full=True))[:2] == [("model", "haiku-4.5"), ("ctx", "ctx:44k")]
        finally:
            await teardown(srv, task, sock)


async def test_what_the_screen_says_wins_over_the_record():
    import tempfile
    from harness import teardown, wait_for
    with tempfile.TemporaryDirectory() as tmp:
        srv, task, sock, sess, win, p, _record = await _claude_pane_with_record(tmp)
        try:
            def meta():
                srv._scan_claude(sess, win)
                return getattr(p, "_xc_meta", None)
            assert await wait_for(lambda: meta() is not None)
            p._claude_model, p._claude_usage = "opus-5", "ctx:42%"
            st = srv._status_msg(sess, full=True)
            assert _kinds(st)[:2] == [("model", "opus-5"), ("ctx", "ctx:42%")], _kinds(st)
            # 배지만 있는 값(`1M ctx`)은 정본이 안 그리던 글이다 — 그때는 기록의 수가 그려진다.
            p._claude_usage = "1M ctx"
            assert srv._usage_text(p) == "ctx:184k"
            # Claude 가 아니게 된 패널은 기록이 남아 있어도 아무것도 안 그린다.
            p._claude = None
            st = srv._status_msg(sess, full=True)
            assert st["claude_model"] is None and not _kinds(st), st
        finally:
            await teardown(srv, task, sock)

"""Claude 토큰 배선 계약 — 코어는 토큰 서브시스템을 기능 모듈 함수로만 닿는다.

종전에는 «플러그인 계약(delete-to-disable)» 시험이었다: 레지스트리에서 claude-code 를
필터로 빼 부재를 흉내 내고 훅이 no-op 인지 쟀다. 플러그인 개념이 걷히면서(pytmux-812 S13b ·
레지스트리 삭제) 그 «부재 시뮬» 단언은 재던 대상과 함께 사라졌고(개념 소멸 — 부활은
`test_plugins_retired.py` 가 막는다), 남은 것은 **있는 쪽** 계약이다: Claude 명령·설정이
`featurecalls_*`·`clientfeatures` 를 거쳐 claude 기능에 닿는다. (토큰 누계·토큰 DB 는
pytmux-885 — 토큰 은퇴 B6 — 에서 걷었다. 그 부재는 `test_token_retire_b6.py` 가 잰다.)
"""
import os

import harness  # noqa: F401  (sys.path 주입)
from harness import server_only, teardown

from pytmuxlib import clientfeatures, featurecalls_io, featurecalls_life
from pytmuxlib.serverremote import _REMOTE_RELAY_ACTIONS

# claude-code 가 코어에 노출하는 명령(도구 표에 있어야 한다 — 헛검증 방지 전제).
# (`claude-token-log`·`usage-panel`·`model` 은 pytmux-884 에서 은퇴했다.)
_CLAUDE_CMDS = {
    "claude-usage", "prompt-clear",
    "auto-doc-clear", "auto-compact", "claude-auto-yes",
}


def _sanity_claude_present():
    """전제 확인: Claude 명령이 실제로 노출된다(도구 표 `TOOL_COMMANDS` · pytmux-807 S08) —
    아래 시험들이 '원래도 없던 것'을 검증하는 헛검증이 되지 않게 한다."""
    from pytmuxlib import clientutil as cu
    names = {n for (n, *_rest) in cu.TOOL_COMMANDS}
    return _CLAUDE_CMDS & names


async def test_contract_sanity_claude_present_when_loaded():
    """전제: 플러그인이 있을 때 Claude 명령이 노출돼 있어야(헛검증 방지)."""
    present = _sanity_claude_present()
    assert "claude-usage" in present and "claude-auto-yes" in present, \
        "claude-code 플러그인이 로드되지 않음 — 계약 테스트 전제 실패"


async def test_new_hooks_present_when_loaded():
    """전제(헛검증 방지): 플러그인이 있을 때 새 훅들이 Claude 값을 기여한다 —
    relay_actions(3종)·client_tab_glyph(상태 아이콘)·settings('Claude' 카테고리+4항목)."""
    # 릴레이 액션은 `serverremote._REMOTE_RELAY_ACTIONS` 정적 집합이다(pytmux-809 S10 —
    # 종전 `reg.relay_actions()` 합집합), 탭 글리프는 `clientfeatures.tab_glyph`(S12).
    assert {"set_prompt_clear", "jump_prompt"} <= _REMOTE_RELAY_ACTIONS
    # 원격 토큰 팝업 조회는 그 팝업과 함께 걷었다(pytmux-884).
    assert "request_token_log" not in _REMOTE_RELAY_ACTIONS
    # 걷은 자동재개(pytmux-526)의 토글은 원격으로도 안 간다.
    assert "set_autoresume" not in _REMOTE_RELAY_ACTIONS
    assert clientfeatures.tab_glyph(None, {"claude": "busy"}) == "◐"
    assert clientfeatures.tab_glyph(None, {"claude": "idle"}) == "○"
    assert clientfeatures.tab_glyph(None, {}) is None      # Claude 아님 → 글리프 없음
    # 설정 줄은 도구 표다(pytmux-807 S08 · 종전 `reg.settings()` 훅).
    from pytmuxlib import clientutil as cu
    assert "Claude" in cu.TOOL_SETTINGS_CATS
    # pytmux-882: 옛 «Claude 설정…» 링크 대신 그 팝업에서 남은 셋이 제 줄로 선다.
    # pytmux-884: 링크 줄 `model`·`claude-token-log` 는 그 화면과 함께 걷었다.
    assert {d["key"] for d in cu.TOOL_SETTINGS} == {
        "claude-auto-yes", "claude-auto-redraw", "prompt-clear"}


async def test_cli_toggle_goes_to_the_feature_hook():
    """① server_control: 외부 CLI(`pytmux cmd claude-auto-yes …`)가 코어 표가 아니라
    claude 기능 훅(`featurecalls_io.server_control`)으로 처리된다 — 'on'/'off' 왕복.
    (종전 끝 단언 «레지스트리에서 빼면 None» 은 개념 소멸 — pytmux-812 S13b.)"""
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)         # handle_control 은 세션이 있어야 진행(동기)
        # 플러그인 존재 — on/off 왕복(코어 _ONOFF_CONTROLS 가 아니라 server_control 훅).
        assert srv.handle_control("claude-auto-yes on") == "on"
        assert srv.claude_auto_yes is True
        assert srv.handle_control("claude-auto-yes off") == "off"
        assert srv.claude_auto_yes is False
        # 걷은 토글(pytmux-525)은 플러그인이 있어도 모른다 — 코어가 'unknown' 을 회신한다.
        assert srv.handle_control("claude-auto-mode on") != "on"
        assert srv.handle_control("auto-launch on") != "on"
        # 토큰 진단 로그는 pytmux-885 에서 은퇴했다 — 켜지지 않고 안내로 답한다.
        assert srv.handle_control("claude-token-debug on") != "on"
        assert not hasattr(srv, "token_debug")
        # 코어 _ONOFF_CONTROLS 에는 더는 claude/token 엔트리가 없다(플러그인 소유).
        assert "claude-auto-yes" not in srv._ONOFF_CONTROLS
        assert "token-debug" not in srv._ONOFF_CONTROLS
    finally:
        await teardown(srv, task, sock)


async def test_core_no_longer_imports_token_db_backend():
    """T2(토큰 모듈화): 코어 server.py·serverio.py 가 토큰 DB 백엔드(usagedb/usagelog)를
    모듈 전역에 두지 않는다(탈토큰). (그 백엔드 자체를 pytmux-885 에서 걷었다 — 이 단언은
    코어→토큰 결합이 되살아나는 회귀를 계속 잡는다.)"""
    import pytmuxlib.server as server
    import pytmuxlib.serverio as serverio
    assert not hasattr(server, "usagedb"), "코어 server.py 가 아직 usagedb 를 import 함"
    assert not hasattr(server, "usagelog"), "코어 server.py 가 아직 usagelog 를 import 함"
    assert not hasattr(serverio, "usagedb"), "코어 serverio 가 아직 usagedb 를 import 함"
    # Claude 런타임 상태를 설치하는 경로는 `featurecalls_life.server_init` 이다(종전 레지스트리 훅).
    assert callable(featurecalls_life.server_init)


async def test_plugin_opts_namespace_and_migration_shim():
    """T3(토큰 모듈화)+§7-4: 플러그인 소유 설정(claude_auto_yes 등)이 코어가 아니라
    claude-code 플러그인 소유로 opts.json 의 plugin_opts 네임스페이스에 저장/로드된다.
    **마이그레이션 shim**: 구 top-level 키는 폴백으로 읽고, plugin_opts 가 있으면
    그쪽을 우선한다. §7-4 deprecate shim: 구 opts.json 의 token_budget_* 키는 로드
    시 무시(속성 미설치)되고 serialize 에서 빠져 다음 저장에서 자연 소멸한다.
    (종전 ④ «플러그인 부재 시 init no-op·serialize {}» 는 개념 소멸 — pytmux-812 S13b.)"""
    reg = featurecalls_life

    class _S:
        pass

    # (§10-D token_debug 의 env 폴백 `PYTMUX_TOKEN_DEBUG` 는 pytmux-885 에서 걷었다 — 켜 둬도
    #  옵션이 생기지 않는 것까지 잰다.)
    _old_td = os.environ.get("PYTMUX_TOKEN_DEBUG")
    os.environ["PYTMUX_TOKEN_DEBUG"] = "1"
    try:
        return await _opts_namespace_body(reg, _S)
    finally:
        if _old_td is None:
            os.environ.pop("PYTMUX_TOKEN_DEBUG", None)
        else:
            os.environ["PYTMUX_TOKEN_DEBUG"] = _old_td


async def _opts_namespace_body(reg, _S):
    # ① 구 포맷(top-level only, plugin_opts 없음) → 폴백으로 읽힘(타 머신 업그레이드).
    s1 = _S()
    reg.server_opts_init(s1, {"claude_auto_yes": True})
    assert s1.claude_auto_yes is True
    assert s1.claude_auto_redraw == "off"        # 없는 키는 기본값
    # ② 신 포맷(plugin_opts) 우선 — 같은 키가 top-level 에도 있어도 nested 가 이긴다.
    s2 = _S()
    reg.server_opts_init(s2, {"claude_auto_yes": True,
                              "plugin_opts": {"claude_auto_yes": False,
                                              "claude_auto_redraw": "idle"}})
    assert s2.claude_auto_yes is False and s2.claude_auto_redraw == "idle"
    # ③ serialize 는 현재 server 값을 돌려준다(코어가 plugin_opts 밑에 불투명 저장).
    out = reg.server_opts_serialize(s2)
    assert out["claude_auto_yes"] is False
    # ph_max_lines(claude-prompt-history)·capture(rec · 은퇴)·namesync_rules(claude-name-sync · 은퇴 —
    # pytmux-1056 부터 직렬화가 내지 않는다. 코어의 `_plugin_opts_carry` 가 읽은 그대로 싣는다)·
    # ime_show(ime-indicator, pytmux-35 — 배지 표시 여부가 서버 옵션이 됐다)는
    # 다른 플러그인 소유 opt(별개) — claude-code 계약을 엄격히 검증하기 위해 그 키들만 빼고
    # 비교한다. 2026-07-07: prompt_clear_message·claude_auto_mode·claude_auto_launch·
    # claude_rules·claude_long_turn_sec·claude_repeat_alert 6종을 코어에서 plugin_opts 로
    # 이전(완전분리). claude_rules 는 pytmux-524, claude_auto_mode·claude_auto_launch 는
    # pytmux-525 에서 걷었다(CLI 의 SessionStart 훅 · 기본 auto 모드가 대신한다).
    # ime_autoswitch(ime-indicator, pytmux-868 — 한/영 자동 전환 값도 서버 옵션이다)도 같은 부류다.
    assert set(out) - {"ph_max_lines", "capture", "namesync_rules", "ime_show", "ime_autoswitch",
                       "ime_autoswitch_mode",
                       "shell_integration"} == {
        # (claude_auto_retry·auto_token_on_exit·claude_long_turn_sec·claude_repeat_alert 는
        #  pytmux-882 — 토큰 은퇴 B3 — 에서, token_debug 는 pytmux-885 — B6 — 에서 걷었다.)
        "claude_auto_redraw", "prompt_clear_message",
        # (F3 옵션A 자동재개 대역외 확인 claude_resume_verify 는 pytmux-526 에서 걷었다.)
        # pytmux-475: auto mode 패널의 yes/no 자동 «예» 확정(기본 끔). 같은 이유로
        # 이 골든에 선다 — serialize 에 안 실리면 설정이 재시작을 못 넘긴다.
        "claude_auto_yes",
        # (2026-07-23 토큰 동기화(P2)의 전송 설정 token_sync* 다섯은 pytmux-883 — 토큰 은퇴
        #  B4 — 에서 동기화와 함께 걷었다.)
        # (pytmux-527 의 statusline 다리 옵션 `claude_statusline_bridge` 는 pytmux-880 에서 걷었다.)
        # pytmux-857: 정확 채널(Ctrl+G 도우미 · 기본 끔). plugin_opts 소유.
        "claude_edit_exact"}
    # (과사용 완화 설정 usage_gate_*·claude_model_hint 는 2026-06-22 제거됨.)
    # §7-4 deprecate shim: 구 opts.json 에 남은 token_budget_* 는 무시(속성 미설치).
    s4 = _S()
    reg.server_opts_init(s4, {"token_budget_day": 111,
                              "plugin_opts": {"token_budget_day": 222,
                                              "token_budget_resume_gate": True}})
    assert not hasattr(s4, "token_budget_day"), "deprecate 키가 설치됨"
    assert not hasattr(s4, "token_budget_resume_gate"), "deprecate 키가 설치됨"
    # 기본값: claude_auto_yes OFF·claude_auto_redraw off. 옛 token_debug 는 읽고 버린다.
    assert s4.claude_auto_yes is False and s4.claude_auto_redraw == "off"
    assert not hasattr(s4, "token_debug")
    s5 = _S()
    reg.server_opts_init(s5, {"token_debug": True, "plugin_opts": {"token_debug": True}})
    assert not hasattr(s5, "token_debug"), "은퇴한 옵션이 설치됨"
    assert "token_debug" not in reg.server_opts_serialize(s5)


async def test_pane_has_no_token_accumulator():
    """T4(토큰 모듈화)의 끝: 토큰 누계(_tok_state/_session_tokens)는 pytmux-885 에서 걷었다 —
    claude 기능의 pane_init 이 더는 설치하지 않고 코어 재시작 슬롯에도 없다. 대신 응답 교체
    감지의 기준(`_swap_peak`)만 둔다(세지 않는다)."""
    import pytmuxlib.model as model
    reg = featurecalls_life
    assert "_tok_state" not in model.Pane._RESUME_FIELDS
    assert "_session_tokens" not in model.Pane._RESUME_FIELDS
    assert "_claude_account_manual" not in model.Pane._RESUME_FIELDS

    class _P:
        pass

    p = _P()
    reg.pane_init(p)
    assert not hasattr(p, "_tok_state") and not hasattr(p, "_session_tokens")
    assert p._swap_peak == 0


# (토큰 DB 옛 자리 이관 시험 `test_token_db_legacy_location_migration` 은 그 이관과 함께
#  pytmux-885 에서 걷었다 — 서버가 옛 자리의 DB 를 복사해 오지 않는다는 것은
#  `test_token_retire_b6.py` 가 잰다.)

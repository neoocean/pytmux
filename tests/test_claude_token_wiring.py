"""Claude 토큰 배선 계약 — 코어는 토큰 서브시스템을 기능 모듈 함수로만 닿는다.

종전에는 «플러그인 계약(delete-to-disable)» 시험이었다: 레지스트리에서 claude-code 를
필터로 빼 부재를 흉내 내고 훅이 no-op 인지 쟀다. 플러그인 개념이 걷히면서(pytmux-812 S13b ·
레지스트리 삭제) 그 «부재 시뮬» 단언은 재던 대상과 함께 사라졌고(개념 소멸 — 부활은
`test_plugins_retired.py` 가 막는다), 남은 것은 **있는 쪽** 계약이다: 토큰 명령·설정·누계·
로그 요청이 `featurecalls_*`·`clientfeatures` 를 거쳐 claude 기능에 닿고, 코어 모듈은 토큰
DB 백엔드를 import 하지 않는다.
"""
import os

import harness  # noqa: F401  (sys.path 주입)
from harness import server_only, teardown

from pytmuxlib import clientfeatures, featurecalls_io, featurecalls_life
from pytmuxlib.serverremote import _REMOTE_RELAY_ACTIONS

# claude-code 가 코어에 노출하는 명령(도구 표에 있어야 한다 — 헛검증 방지 전제).
_CLAUDE_CMDS = {
    "claude-settings", "auto-retry",
    "claude-token-log", "claude-usage",
    "usage-panel", "claude-token-account", "prompt-clear", "model",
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
    assert "model" in present and "claude-settings" in present, \
        "claude-code 플러그인이 로드되지 않음 — 계약 테스트 전제 실패"


async def test_new_hooks_present_when_loaded():
    """전제(헛검증 방지): 플러그인이 있을 때 새 훅들이 Claude 값을 기여한다 —
    relay_actions(3종)·client_tab_glyph(상태 아이콘)·settings('Claude' 카테고리+4항목)."""
    # 릴레이 액션은 `serverremote._REMOTE_RELAY_ACTIONS` 정적 집합이다(pytmux-809 S10 —
    # 종전 `reg.relay_actions()` 합집합), 탭 글리프는 `clientfeatures.tab_glyph`(S12).
    assert {"set_prompt_clear",
            "request_token_log"} <= _REMOTE_RELAY_ACTIONS
    # 걷은 자동재개(pytmux-526)의 토글은 원격으로도 안 간다.
    assert "set_autoresume" not in _REMOTE_RELAY_ACTIONS
    assert clientfeatures.tab_glyph(None, {"claude": "busy"}) == "◐"
    assert clientfeatures.tab_glyph(None, {"claude": "idle"}) == "○"
    assert clientfeatures.tab_glyph(None, {}) is None      # Claude 아님 → 글리프 없음
    # 설정 줄은 도구 표다(pytmux-807 S08 · 종전 `reg.settings()` 훅).
    from pytmuxlib import clientutil as cu
    assert "Claude" in cu.TOOL_SETTINGS_CATS
    assert {d["key"] for d in cu.TOOL_SETTINGS} == {"claude-settings", "model",
                                                    "claude-token-log"}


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
        assert srv.handle_control("claude-token-debug on") == "on"
        # 코어 _ONOFF_CONTROLS 에는 더는 claude/token 엔트리가 없다(플러그인 소유).
        assert "claude-auto-yes" not in srv._ONOFF_CONTROLS
        assert "token-debug" not in srv._ONOFF_CONTROLS
    finally:
        await teardown(srv, task, sock)


async def test_token_log_request_handled_by_plugin_hook():
    """T1(토큰 모듈화): `request_token_log` 가 코어 serverio 의 elif 분기가 아니라
    claude 기능의 `handle_server_request`(`featurecalls_io.claude_request`)로 처리된다 —
    serverio 가 더는 usagedb 를 import 하지 않게(탈토큰) 옮긴 뒤의 회귀."""
    import os
    import tempfile

    import pytmuxlib.serverio as serverio
    from pytmuxlib import usagedb, usagelog

    # 코어 serverio 가 모듈 전역에 usagedb 를 더는 두지 않는다(탈토큰).
    assert not hasattr(serverio, "usagedb"), "serverio 가 아직 usagedb 를 import 함"

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = None
    try:
        conn = usagedb.connect(path)
        usagedb.insert(conn, usagelog.make_record(
            ts=1.0, tab=0, pane=1, session=1, account="me@x", tokens=1234))

        class _FakeServer:
            def _tokens_db_conn(self):
                return conn

        resp = featurecalls_io.claude_request(
            _FakeServer(), None, "request_token_log", {"limit": 10})
        assert resp and resp["t"] == "token_log", "토큰 로그 회신이 없음"
        assert resp["total_all"] == 1234, resp
        assert resp["records"] and resp["records"][0]["tokens"] == 1234
        # 계정별 합(accounts_total)은 머신-로컬 표시로 전환돼 페이로드에서 제거됨(2026-06-19).
        assert "accounts_total" not in resp, resp
        # 시각 집계(hourly)를 함께 싣는다 — 팝업 트리의 시각 행이 최근 N 건 raw 창에
        # 갇히지 않게(제보 2026-07-27). 여기선 usage_xc 가 비어 스크랩판이 응답한다.
        assert resp.get("hourly"), resp.keys()
        assert resp["hourly"][0]["tokens"] == 1234
        assert len(resp["hourly"][0]["hour"]) == 16, resp["hourly"]   # 'YYYY-MM-DD HH:00'
    finally:
        # Windows: 열린 SQLite 연결이 파일을 잡고 있으면 unlink 가 WinError 32 로
        # 실패한다(POSIX 는 열린 파일도 unlink 가능). 연결을 먼저 닫는다.
        if conn is not None:
            conn.close()
        os.unlink(path)


async def test_core_no_longer_imports_token_db_backend():
    """T2(토큰 모듈화): 코어 server.py·serverio.py 가 토큰 DB 백엔드(usagedb/usagelog)를
    더는 모듈 전역에 두지 않는다(탈토큰). DB 연결·기록·예산 추적은 claude-code 플러그인
    servermixin 으로 이전됐고, 코어는 server_init 훅으로 런타임 상태만 설치하게 한다.
    이 단언이 코어→토큰 결합이 되살아나는 회귀를 잡는다."""
    import pytmuxlib.server as server
    import pytmuxlib.serverio as serverio
    assert not hasattr(server, "usagedb"), "코어 server.py 가 아직 usagedb 를 import 함"
    assert not hasattr(server, "usagelog"), "코어 server.py 가 아직 usagelog 를 import 함"
    assert not hasattr(serverio, "usagedb"), "코어 serverio 가 아직 usagedb 를 import 함"
    # 토큰 런타임 상태를 설치하는 경로는 `featurecalls_life.server_init` 이다(종전 레지스트리 훅).
    assert callable(featurecalls_life.server_init)


async def test_plugin_opts_namespace_and_migration_shim():
    """T3(토큰 모듈화)+§7-4: 플러그인 소유 설정(claude_auto_retry 등)이 코어가 아니라
    claude-code 플러그인 소유로 opts.json 의 plugin_opts 네임스페이스에 저장/로드된다.
    **마이그레이션 shim**: 구 top-level 키는 폴백으로 읽고, plugin_opts 가 있으면
    그쪽을 우선한다. §7-4 deprecate shim: 구 opts.json 의 token_budget_* 키는 로드
    시 무시(속성 미설치)되고 serialize 에서 빠져 다음 저장에서 자연 소멸한다.
    (종전 ④ «플러그인 부재 시 init no-op·serialize {}» 는 개념 소멸 — pytmux-812 S13b.)"""
    reg = featurecalls_life

    class _S:
        pass

    # §10-D token_debug 는 opts.json 부재 시 env PYTMUX_TOKEN_DEBUG 로 폴백하므로
    # 본 계약(기본 OFF)을 env 와 무관하게 검증하려면 이 테스트 동안 env 를 비운다.
    _old_td = os.environ.pop("PYTMUX_TOKEN_DEBUG", None)
    try:
        return await _opts_namespace_body(reg, _S)
    finally:
        if _old_td is not None:
            os.environ["PYTMUX_TOKEN_DEBUG"] = _old_td


async def _opts_namespace_body(reg, _S):
    # ① 구 포맷(top-level only, plugin_opts 없음) → 폴백으로 읽힘(타 머신 업그레이드).
    s1 = _S()
    reg.server_opts_init(s1, {"claude_auto_retry": False})
    assert s1.claude_auto_retry is False
    assert s1.auto_token_on_exit is True         # 없는 키는 기본값
    # ② 신 포맷(plugin_opts) 우선 — 같은 키가 top-level 에도 있어도 nested 가 이긴다.
    s2 = _S()
    reg.server_opts_init(s2, {"claude_auto_retry": True,
                              "plugin_opts": {"claude_auto_retry": False,
                                              "auto_token_on_exit": False}})
    assert s2.claude_auto_retry is False and s2.auto_token_on_exit is False
    # ③ serialize 는 현재 server 값을 돌려준다(코어가 plugin_opts 밑에 불투명 저장).
    out = reg.server_opts_serialize(s2)
    assert out["claude_auto_retry"] is False
    # ph_max_lines(claude-prompt-history)·capture(rec)·namesync_rules(claude-name-sync)·
    # ime_show(ime-indicator, pytmux-35 — 배지 표시 여부가 서버 옵션이 됐다)는
    # 다른 플러그인 소유 opt(별개) — claude-code 계약을 엄격히 검증하기 위해 그 키들만 빼고
    # 비교한다. 2026-07-07: prompt_clear_message·claude_auto_mode·claude_auto_launch·
    # claude_rules·claude_long_turn_sec·claude_repeat_alert 6종을 코어에서 plugin_opts 로
    # 이전(완전분리). claude_rules 는 pytmux-524, claude_auto_mode·claude_auto_launch 는
    # pytmux-525 에서 걷었다(CLI 의 SessionStart 훅 · 기본 auto 모드가 대신한다).
    # ime_autoswitch(ime-indicator, pytmux-868 — 한/영 자동 전환 값도 서버 옵션이다)도 같은 부류다.
    assert set(out) - {"ph_max_lines", "capture", "namesync_rules", "ime_show", "ime_autoswitch",
                       "shell_integration"} == {
        "claude_auto_retry", "token_debug", "auto_token_on_exit",
        "claude_auto_redraw", "prompt_clear_message",
        # (F3 옵션A 자동재개 대역외 확인 claude_resume_verify 는 pytmux-526 에서 걷었다.)
        # pytmux-475: auto mode 패널의 yes/no 자동 «예» 확정(기본 끔). 같은 이유로
        # 이 골든에 선다 — serialize 에 안 실리면 설정이 재시작을 못 넘긴다.
        "claude_auto_yes",
        "claude_long_turn_sec",
        "claude_repeat_alert",
        # 2026-07-23 토큰 동기화(P2): 전송 설정도 plugin_opts 소유다 — 코어는
        # token_sync* 의 의미를 모른다(플러그인을 지우면 통째로 사라진다).
        "token_sync", "token_sync_url", "token_sync_sec",
        "token_sync_accounts", "token_sync_encrypt",
        # pytmux-527 S1: statusline 다리(기본 끔). plugin_opts 소유 — 플러그인을 지우면
        # 키째 사라진다(아래 ④).
        "claude_statusline_bridge",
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
    # 기본값: claude_auto_retry ON·token_debug OFF·auto_token_on_exit ON.
    assert s4.claude_auto_retry is True and s4.auto_token_on_exit is True
    assert s4.token_debug is False


async def test_pane_token_accumulator_owned_by_plugin():
    """T4(토큰 모듈화): 토큰 누계(_tok_state/_session_tokens)는 코어 Pane 이 아니라
    claude-code 의 pane_init(panestate)가 설치한다. 코어 model.Pane._RESUME_FIELDS 슬롯
    에서 빠진다(직렬화는 plugin_state 가 담당)."""
    import pytmuxlib.model as model
    reg = featurecalls_life
    # 코어 재시작 슬롯에서 빠졌다(plugin_state 가 담당).
    assert "_tok_state" not in model.Pane._RESUME_FIELDS
    assert "_session_tokens" not in model.Pane._RESUME_FIELDS

    class _P:
        pass

    # pane_init 훅이 토큰 누계를 설치한다(기본값 = 이전 코어 model.py 정의와 동일).
    p = _P()
    reg.pane_init(p)
    assert p._tok_state == {"peak": 0, "total": 0}
    assert p._session_tokens == 0


async def test_token_db_legacy_location_migration():
    """T5(토큰 모듈화): DB 파일을 claude-code 플러그인 하위(db/)로 옮긴 뒤, 이전 위치
    (프로젝트 루트 db/)에 있던 토큰 DB 를 첫 연결 시 새 위치로 1회 이전한다 — 타 머신·
    구버전 업그레이드에서 이력 무중단. WAL 사이드카도 따라 옮기고, 새 위치가 이미 있으면
    멱등(재이전 안 함). _migrate_legacy_db 를 직접 검증한다(PYTMUX_TOKENS_DB 미설정 경로)."""
    import importlib
    import os
    import tempfile

    from pytmuxlib import usagedb, usagelog
    sm = importlib.import_module("pytmuxlib.claude.servermixin")

    tmp = tempfile.mkdtemp()
    old = os.path.join(tmp, "old", "claude-tokens.db")
    new = os.path.join(tmp, "new", "claude-tokens.db")
    os.makedirs(os.path.dirname(old))
    conn = usagedb.connect(old)
    usagedb.insert(conn, usagelog.make_record(
        ts=1.0, tab=0, pane=1, session=1, account="me@x", tokens=777))
    conn.close()
    with open(old + "-wal", "w"):       # WAL 사이드카 존재 시뮬
        pass

    class _Fake(sm.ServerClaudeMixin):
        def __init__(self, oldp):
            self._oldp = oldp

        def _legacy_tokens_db_path(self):
            return self._oldp

        def _plugin_tokens_db_path(self):
            # 옛 플러그인 실 자리(ipc.TOKENS_DB_OLD_DIR · pytmux-804)를 복사 원본으로
            # 집지 않게 — 실 DB 가 시험 임시 디렉터리로 복사된다.
            return os.path.join(tmp, "no-plugin-db", "claude-tokens.db")

        def _code_tokens_db_path(self):
            return os.path.join(tmp, "no-code-db", "claude-tokens.db")

    env = os.environ.pop("PYTMUX_TOKENS_DB", None)   # 마이그레이션은 강제경로 시 건너뜀
    try:
        _Fake(old)._migrate_legacy_db(new)
        assert os.path.exists(new) and not os.path.exists(old), "DB 가 새 위치로 이전 안 됨"
        assert os.path.exists(new + "-wal"), "WAL 사이드카 미이전"
        assert usagedb.total_all(usagedb.connect(new)) == 777, "이전 중 이력 유실"
        # 멱등: 새 위치가 이미 있으면 구 파일을 건드리지 않는다(재이전 안 함).
        old2 = os.path.join(tmp, "old2.db")
        with open(old2, "w"):
            pass
        _Fake(old2)._migrate_legacy_db(new)
        assert os.path.exists(old2), "이미 새 DB 가 있는데 또 이전함(멱등 위반)"
    finally:
        if env is not None:
            os.environ["PYTMUX_TOKENS_DB"] = env


# (S12 · pytmux-811) `test_contract_client_app_runs_without_claude_plugin` 은퇴 — 정본 클라는
# 더는 레지스트리를 들지 않는다. 상태 팝업 «REC·서버» 탭 단언은
# test_clientfeatures.test_status_popup_has_rec_and_server_tabs 로 옮겼다.
# (S13b · pytmux-812) 레지스트리 삭제와 함께 은퇴: `test_contract_server_hooks_noop_without_plugin`
# · `test_contract_client_hooks_noop_without_plugin`(«개념 소멸» — 기능이 없는 상태를 더는 만들 수
# 없다) · `test_token_subsystem_fully_disabled_without_plugin`(⑥ 코어 탈토큰 불변식은
# `test_core_no_longer_imports_token_db_backend` 가 그대로 잰다). 부활은 `test_plugins_retired.py`.


async def test_cli_token_sync_configures_and_persists():
    """`pytmux cmd claude-token-sync on <URL>` — UI 없는 머신에서도 켤 수 있어야 한다.

    설정을 opts.json 으로 직접 고치는 우회는 **서버가 다음 저장 때 덮어써** 조용히
    되돌아간다(실기동에서 두 번 물렸다). 그래서 설정 변경은 코드 경로를 지나야 하고,
    그 경로가 CLI 에도 있어야 헤드리스 머신을 붙일 수 있다."""
    from pytmuxlib import syncrypto
    if not syncrypto.available():
        from run import skip
        skip("cryptography 미설치 — configure(mode=server) 가 설계상 즉시 거부")
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)
        out = srv.handle_control(
            "claude-token-sync on https://sync.example.org")
        assert out == "server https://sync.example.org", out
        assert srv.token_sync == "server"
        assert srv.token_sync_url == "https://sync.example.org"
        # status 는 설정과 진행 상태를 함께 준다.
        assert "server" in srv.handle_control("claude-token-sync status")
        # 평문 URL 은 거부되고 **사유가 보인다**(조용한 실패 금지).
        bad = srv.handle_control("claude-token-sync on http://sync.example.org")
        assert bad.startswith("error:") and "https" in bad
        assert srv.token_sync_url == "https://sync.example.org"   # 안 바뀜
        # off 는 URL 을 지우지 않고 모드만 끈다(다시 켤 때 주소를 또 치지 않게).
        assert srv.handle_control("claude-token-sync off").startswith("off")
        assert srv.token_sync_url == "https://sync.example.org"
        # 등록 전에는 enroll 이 사유를 돌려준다(크래시 아님).
        assert srv.handle_control("claude-token-sync enroll ABCD").startswith(
            ("error:", "enrolled"))
    finally:
        await teardown(srv, task, sock)


async def test_token_sync_notices_carry_severity():
    """§10-8 N4: 동기화 알림이 **등급**을 싣는다 — 실패는 `error`(빨강·5초·수동 닫기),
    "꺼져 있음"처럼 요청한 일을 못 한 안내는 `warn`. 이 표면이 등급 기능을 요청하게
    만든 바로 그 자리다(성공도 실패도 같은 노란색이라 실패가 실패로 안 보였다)."""
    import importlib
    cc = importlib.import_module("pytmuxlib.claude")
    srv, task, sock = await server_only()
    try:
        sent = []

        async def _send_to(c, m):
            sent.append(m)

        srv._send_to = _send_to
        srv._tokens_db = None            # 토큰 DB 없음 → 실패
        await cc._token_sync_cmd(srv, object(), "now", "")
        assert sent[-1].get("sev") == "error", sent[-1]
        srv._tokens_db = object()        # DB 는 있지만 동기화가 꺼짐 → 주의
        srv.token_sync = "off"
        await cc._token_sync_cmd(srv, object(), "now", "")
        assert sent[-1].get("sev") == "warn", sent[-1]
    finally:
        await teardown(srv, task, sock)


async def test_token_sync_is_relayed_to_remote_tab():
    """원격 탭을 보는 중 `:claude-token-sync …` 는 **그 원격 머신**이 처리해야 한다.
    릴레이 목록에 없으면 보고 있지도 않은 로컬 머신이 조용히 등록된다(jump_prompt 와
    같은 종류의 버그)."""
    assert "token_sync" in _REMOTE_RELAY_ACTIONS
    # 다른 활성-패널 액션들도 함께 유지된다(회귀로 같이 못박는다).
    assert {"set_prompt_clear", "request_token_log", "jump_prompt"} <= _REMOTE_RELAY_ACTIONS

"""pytmux-884 (토큰 은퇴 B5) — 토큰 사용량 팝업(TokenLogScreen)·한도 판·모델 고르개·경고 이력 트리와
GUI 의 그 화면 스펙들(TOKEN_LOG · MACHINES · LIMITS · WARNS · PERIOD · SESSIONS · MODEL)·
`request_token_log` 를 걷은 뒤.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7.2 B5 와 이슈 댓글의 사용자
결정(§13 Q2 · Q3 · Q4 · Q7)의 정본 쪽을 이 파일이 잰다(GUI 쪽은 Rust — `base/src/cmdline.rs` 의
`RETIRED_COMMANDS` · 픽스처 `client_cmds.json` 의 `retired` 칸 · `session_view_tests.rs`):

- 걷은 이름은 정본 클라 · 서버(`plugin_cmd` **와** `plugin_open`) · CLI 에서 **같은 안내**로 답하고
  아무 화면도 안 연다. 모델 셋(`model` · `model-config` · `claude-model`)은 «Claude Code 의 /model
  로 바꾼다» 는 제 안내(`ccmsg.retired_model`)다(§13 Q3 — 공유 은퇴 경로의 다른 열쇠).
- 사용량·컨텍스트 배지 클릭 = OAuth 사용량 API 를 **지금** 다시 부른다(§13 Q2) — 화면은 없다.
  배포된 옛 GUI 이진은 배지 이름을 `plugin_open` 으로 보내므로 서버의 그 길도 같은 일을 한다.
- 옛 클라가 `request_token_log` 를 보내도 서버가 안 넘어진다(표에 없는 action = 조용히 무시 ·
  예외 가드가 매 시험 끝에 잰다). 옛 상류가 `token_log` 를 내려보내도 새 정본 클라가 안 넘어진다.

(B1~B4 · 사용량 API 회귀 오라클은 `test_token_retire_b1..b4.py` · `test_usage_api.py` 가 그대로 잰다.)
"""
import importlib
import os

import harness  # noqa: F401  (러너 위생 · 경로 설정)
from harness import running_server, wait_for

from pytmuxlib import clientfeatures, featurecalls_io, featurecalls_screens, i18n, tooltable
from pytmuxlib import claude as CC
from pytmuxlib.claude import cmdmap, statusbadges
from pytmuxlib.servercmd import _CMD_TABLE
from pytmuxlib.serverremote import _REMOTE_RELAY_ACTIONS

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RETIRED_USAGE = (
    "claude-token-log", "token-usage", "claude-token-period", "token-period",
    "claude-token-sessions", "token-sessions", "claude-token-machines", "token-machines",
    "claude-warn-history", "claude-warns", "warn-history",
    "usage-panel", "usage-limits", "limits", "claude-usage-panel",
)
RETIRED_MODEL = ("model", "model-config", "claude-model")


def _notice_key(name):
    return "ccmsg.retired_model" if name in RETIRED_MODEL else "ccmsg.retired_usage"


class _App:
    """정본 클라의 기능 디스패치가 만지는 것만 흉내 — 무엇이 «열렸나» 를 다 기록한다."""

    def __init__(self):
        self.msgs, self.sent, self.opened = [], [], []

    def display_message(self, text, *a, **k):
        self.msgs.append(text)

    def send_cmd(self, *a, **k):
        self.sent.append((a, k))

    def push_screen(self, *a, **k):
        self.opened.append(("push_screen", a))


# ---- 은퇴 이름 — 한 표 · 두 안내 ------------------------------------------------------
async def test_the_retired_names_answer_with_a_notice_and_reach_neither_action_nor_screen():
    """뮤테이션: `cmdmap.RETIRED` 에서 한 이름을 빼면 `retired()` 가 None 이 돼 운다."""
    for name in RETIRED_USAGE + RETIRED_MODEL:
        assert cmdmap.retired(name) == _notice_key(name), name
        assert cmdmap.to_action(name, []) is None, (name, "이름이 아직 액션으로 풀린다")
        resp = featurecalls_screens.plugin_screen(
            object(), None, {"do": "open", "name": name, "args": [], "state": {}})
        assert not isinstance(resp, dict), (name, "이름이 아직 화면 스펙을 낸다", resp)
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    gone = set(RETIRED_USAGE + RETIRED_MODEL)
    assert not advertised & gone, advertised & gone
    assert not {d["key"] for d in tooltable.TOOL_SETTINGS} & {"model", "claude-token-log"}
    # 두 안내는 서로 다른 글이고 둘 다 번역돼 있다(키가 그대로 새어 나오지 않는다).
    for loc in ("ko", "en"):
        a = i18n._CATALOG[loc]["ccmsg.retired_usage"]
        b = i18n._CATALOG[loc]["ccmsg.retired_model"]
        assert a and b and a != b, (loc, a, b)
        assert "/model" in b, (loc, b)


async def test_the_canonical_client_answers_each_name_with_its_notice_and_opens_nothing():
    for name in RETIRED_USAGE + RETIRED_MODEL:
        for args in ([], ["hour"], ["opus"]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is True, (name, args)
            assert app.msgs == [i18n.t(_notice_key(name))], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)


class _W:
    def write(self, b):
        pass

    def is_closing(self):
        return False


def _client(srv, sess):
    from pytmuxlib.model import ClientConn
    client = ClientConn(_W())
    client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
    return client


async def test_the_server_and_the_cli_answer_with_the_same_text_on_both_gui_paths():
    """옛 판 GUI(pytmux-934 이전)는 이 이름들을 `plugin_cmd`(`:` 줄 · `RETIRED_COMMANDS`)로, 더 옛 판은 `:settings`
    링크·배지로 `plugin_open` 으로 보낸다 — 두 길 다 같은 notice 로 끝난다(«화면 스펙 없음» 이 아니다).

    뮤테이션: `_cmd_plugin_open` 이 `_plugin_name_as_command` 를 안 부르면 `plugin_open` 갈래가
    `plugin_screen_none` 류 알림으로 떨어져 운다."""
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(srv, sess)
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        for name in RETIRED_USAGE + RETIRED_MODEL:
            key = _notice_key(name)
            want = {"t": "notice", "sev": "info", "key": key, "kw": {}, "text": i18n.t(key)}
            for action in ("plugin_cmd", "plugin_open"):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": action,
                                               "name": name, "args": []})
                assert await wait_for(lambda: sent, 2.0), (name, action)
                assert sent == [want], (name, action, sent)
            assert CC.server_control(srv, sess, name, []) == i18n.t(key), name
            assert srv.handle_control(name) == i18n.t(key), name


# ---- request_token_log — 옛 클라 · 옛 상류 -----------------------------------------------
async def test_an_old_client_asking_for_the_token_log_gets_nothing_and_breaks_nothing():
    """표에 없는 action 의 규약 그대로 — 조용히 끝나고(회신 0) 서버 예외도 0 이다(`running_server`
    가 끝에 error.log 트레이스백을 단언한다). 원격 보기 중이어도 상류로 중계하지 않는다."""
    assert "request_token_log" not in _CMD_TABLE
    assert "request_token_log" not in _REMOTE_RELAY_ACTIONS
    assert not hasattr(featurecalls_io, "claude_request")
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(srv, sess)
        sent, relayed = [], []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        srv.remote_relay = lambda c, m: relayed.append(m.get("action")) or True
        for view in (None, "host"):
            client.remote_view = view
            await srv._handle_cmd(client, {"t": "cmd", "action": "request_token_log",
                                           "limit": 10, "period": "hour"})
        client.remote_view = None
        assert sent == [] and relayed == [], (sent, relayed)
        # 서버는 계속 산다 — 다음 명령이 평소대로 돈다.
        await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                       "name": "claude-token-log", "args": []})
        assert await wait_for(lambda: sent, 2.0)


async def test_an_old_upstream_token_log_frame_is_ignored_by_the_new_canonical_client():
    """옛 서버(원격 보기의 상류)가 `token_log` 를 내려보내도 새 정본 클라의 기능 위임이 «내 것
    아님» 으로 끝난다 — 넘어지지 않고 아무것도 열지 않는다."""
    app = _App()
    msg = {"t": "token_log", "rows": [{"ts": 1.0, "tokens": 5}], "period": "hour",
           "machines": [], "limits": {}, "warns": []}
    assert clientfeatures.handle_message(app, msg) is False
    assert not app.msgs and not app.sent and not app.opened


# ---- 배지 클릭 = 사용량 다시 부르기 (§13 Q2 · Q7) --------------------------------------
async def test_the_usage_and_ctx_badges_refresh_usage_and_the_others_carry_nothing():
    """뮤테이션: 사용량 배지의 `do=REFRESH` 를 빼면 GUI 에서 그 배지가 눌리지 않아 운다."""
    got = statusbadges.badges({
        "claude_active": True, "claude_model": "opus-5", "claude_usage": "ctx:41%",
        "claude_warn": "x", "claude_warn_kind": "fmt_unknown"})
    by = {b["kind"]: b for b in got}
    assert set(by) == {"model", "ctx", "usage", "warn"}, by
    assert statusbadges.REFRESH == "claude-usage"
    for kind in ("usage", "ctx"):
        assert by[kind].get("do") == "claude-usage", by[kind]
    assert "do" not in by["warn"], by["warn"]
    assert "do" not in by["model"], by["model"]
    assert {b["kind"] for b in got if b.get("nav")} <= {"usage"}, got
    # 그 이름은 명령 표의 `refresh_usage` 액션이고, 그 액션은 서버 표의 줄이다.
    assert cmdmap.to_action("claude-usage", []) == ("refresh_usage", {})
    assert "refresh_usage" in _CMD_TABLE


async def test_the_canonical_badge_click_sends_refresh_usage_and_opens_no_screen():
    app = _App()
    CC.refresh_usage(app)
    assert not app.opened, app.opened
    actions = [k.get("action") or (a[0] if a else None) for a, k in app.sent]
    assert "refresh_usage" in actions, app.sent
    assert app.msgs == [i18n.t("ccmsg.usage_querying")], app.msgs


async def test_a_deployed_gui_sending_the_badge_name_by_plugin_open_refreshes_usage():
    """배포된 GUI 이진은 배지 `do` 가 자기 명령이 아니면 `plugin_open` 으로 보낸다 — 서버가 그 길에서도
    `claude-usage` 를 동작으로 푼다(OAuth 를 force 로 한 번 · 화면 회신 없음 · full 재동기).

    뮤테이션: `_cmd_plugin_open` 의 `_plugin_name_as_command` 호출을 빼면 호출 0 회로 운다."""
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(srv, sess)
        calls, sent, fulls = [], [], []

        async def _fake_refresh(force=False):
            calls.append(force)
            return True

        async def _to(c, obj):
            sent.append(obj)
            return True

        async def _full(c, *a, **k):
            fulls.append(c)
        srv.refresh_usage_api = _fake_refresh
        srv._send_to = _to
        srv._send_full = _full
        await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_open",
                                       "name": "claude-usage", "args": []})
        assert await wait_for(lambda: calls, 2.0), "사용량을 다시 부르지 않았다"
        assert calls == [True], calls
        assert fulls == [client], fulls
        assert not [m for m in sent if str(m.get("t", "")).startswith("plugin_screen")], sent


# ---- 걷은 모듈 · 스펙 --------------------------------------------------------------------
async def test_the_retired_screens_modules_and_specs_are_gone():
    for mod in ("pytmuxlib.claude.usagehead", "pytmuxlib.claude.usagetree",
                "pytmuxlib.claude.warntree", "pytmuxlib.usagebar"):
        try:
            importlib.import_module(mod)
        except ImportError:
            continue
        raise AssertionError(f"{mod} 가 아직 import 된다")
    screens = importlib.import_module("pytmuxlib.claude.screens")
    for cls in ("TokenLogScreen", "ModelCtxScreen", "UsagePanelScreen"):
        assert not hasattr(screens, cls), cls
    spec = importlib.import_module("pytmuxlib.claude.screenspec")
    for name in ("TOKEN_LOG", "MACHINES", "LIMITS", "WARNS", "PERIOD", "SESSIONS", "MODEL"):
        assert not hasattr(spec, name), name
    assert not hasattr(CC, "_USAGE_PANEL")
    for attr in ("open_token_log", "open_model_config", "open_usage_panel",
                 "open_claude_warn_info"):
        assert not hasattr(clientfeatures.FeatureAppMixin, attr), attr
    # 걷은 파일은 디스크에도 없다(사본이 남아 다시 물리지 않게).
    for rel in (("pytmuxlib", "claude", "usagehead.py"), ("pytmuxlib", "claude", "usagetree.py"),
                ("pytmuxlib", "claude", "warntree.py"), ("pytmuxlib", "usagebar.py")):
        assert not os.path.exists(os.path.join(_ROOT, *rel)), rel

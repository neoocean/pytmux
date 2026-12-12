"""pytmux-882 (토큰 은퇴 B3) — 자동 재시도 · 세션 종료 토큰 요약 · 토큰 절감 설정 팝업 ·
장기 턴/반복 루프 경고를 걷은 뒤.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7.2 B3 의 관문 중 정본
쪽을 이 파일이 잰다(GUI 쪽은 Rust — `base/src/cmdline.rs` 의 `RETIRED_COMMANDS`):

- 전송 에러 화면에서 아무것도 주입하지 않는다(pane 에 간 바이트 0 · 나중에 발화할 예약도 0).
- Claude 세션이 끝나도 요약이 안 붙는다(pane 에 간 바이트 0 · 화면에 덧붙는 글 0).
- 은퇴한 이름(`auto-retry`·`retry`·`auto-token-on-exit`·`auto-token`·`token-on-exit`·
  `claude-settings`·`token-saver`)은 정본 클라 · 서버(옛 판 GUI 의 `plugin_cmd`) · 헤드리스 CLI 에서
  **같은 안내**로 답한다. 화면은 안 열린다.
- token-saver 에서 남는 셋(`claude-auto-yes`·`claude-auto-redraw`·`prompt-clear`)은 각자의
  명령과 `:settings` 로 닿는다.
- 옛 opts.json 의 네 키는 읽고 버린다. 옛 서버가 실은 `claude_retry` 칸은 배지를 안 낸다.
- 장기 턴 · 반복 루프 경고가 서지 않는다(포맷 미인식 경고는 그대로다 — 대조군).

(G1~G3 회귀 오라클은 B1·B2 가 세운 `test_token_retire_b1.py` · `test_token_retire_b2.py` ·
`test_usage_api.py` 가 그대로 잰다.)
"""
import contextlib
import importlib
import json
import os
import types

import harness  # noqa: F401  (경로 설정)
from harness import running_server, server_only, teardown, wait_for, wait_until

from pytmuxlib import clientfeatures, i18n, tooltable
from pytmuxlib import claude as CC
from pytmuxlib.claude import cmdmap, statusbadges

RETIRED_B3 = ("auto-retry", "retry", "auto-token-on-exit", "auto-token", "token-on-exit",
              "claude-settings", "token-saver")
_OLD_OPTS = ("claude_auto_retry", "auto_token_on_exit", "claude_long_turn_sec",
             "claude_repeat_alert")
_BUSY = "\x1b[2J\x1b[H✽ Crunching… (3s · ↑ 1k tokens)\r\n".encode("utf-8")


class _FakeLoop:
    """`call_later` 로 무엇을 예약하는지 다 기록한다 — 나중에 **전부 발화**시켜 본다
    (지연 주입은 예약 시점이 아니라 발화 시점에 바이트를 낸다)."""

    def __init__(self):
        self.scheduled = []

    def call_later(self, delay, fn, *a):
        self.scheduled.append((delay, fn, a))
        return types.SimpleNamespace(cancel=lambda: None)

    def fire_all(self):
        while self.scheduled:
            _d, fn, a = self.scheduled.pop(0)
            fn(*a)


# ---- 전송 에러 — 주입 0 ---------------------------------------------------------
async def test_a_transport_error_screen_injects_nothing_now_or_later():
    """B3 관문 ①: 전송 에러 화면에서 pane 에 간 바이트 0.

    종전에는 `_scan_claude` 가 1분 뒤 `_fire_retry` 를 예약했고 그것이 «계속»+Enter 를 넣었다
    — 그래서 예약된 것까지 **전부 발화시킨 뒤** 바이트를 센다.
    뮤테이션: `_scan_claude` 에 `self.loop.call_later(60, p.pty.write, b"x")` 를 심으면 운다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        writes = []
        p.pty.write = lambda b: writes.append(b)
        loop = _FakeLoop()
        srv.loop = loop
        p.feed(_BUSY)
        srv._scan_claude(sess, win)
        assert p._hdr_claude is True and p._claude == "busy", "Claude 패널 확립 전제"
        for frame in ("⎿ API Error: Connection error.\r\n",
                      "⏺ API Error: 529 Overloaded.\r\n? for shortcuts\r\n",
                      "API Error (500 internal_server_error)\r\n> \r\n"):
            p.feed(("\x1b[2J\x1b[H" + frame).encode("utf-8"))
            for _ in range(3):
                srv._scan_claude(sess, win)
        loop.fire_all()
        assert writes == [], writes
        st = srv._status_msg(sess, full=True)
        assert "claude_retry" not in st and "claude_auto_retry" not in st, sorted(st)
        assert not hasattr(srv, "_fire_retry") and not hasattr(p, "_retry_handle")
    finally:
        await teardown(srv, task, sock)


# ---- 세션 종료 — 요약 0 ---------------------------------------------------------
async def test_a_claude_session_ending_appends_no_summary():
    """B3 관문 ②: Claude 세션이 끝나도 요약이 안 붙는다.

    종전 `_emit_auto_token_log` 는 종료 확정 프레임에 사용량 표를 **패널 화면에 덧그렸다**
    (`_inject_pane_output` = `pane.feed`) — 그래서 pty 바이트와 `feed` 둘 다 센다.
    뮤테이션: 종료 확정 갈래(`_hdr_claude` True→False)에 `p.feed(b"tokens")` 를 심으면 운다."""
    smod = importlib.import_module("pytmuxlib.claude.servermixin")
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        srv._fg_command = lambda _p: "zsh"           # 진짜 종료 — fg 가 셸
        writes, fed = [], []
        p.pty.write = lambda b: writes.append(b)
        loop = _FakeLoop()
        srv.loop = loop
        p.feed(_BUSY)
        srv._scan_claude(sess, win)
        assert p._hdr_claude is True
        p.feed(b"\x1b[2J\x1b[H$ \r\n")
        real_feed = p.feed
        p.feed = lambda data, *a, **k: (fed.append(data), real_feed(data, *a, **k))[1]
        for _ in range(smod._HDR_CLAUDE_MISS + 3):
            srv._scan_claude(sess, win)
        assert p._hdr_claude is False, "종료가 확정돼야 이 시험이 무엇을 잰다"
        loop.fire_all()
        assert writes == [] and fed == [], (writes, fed)
        assert not hasattr(srv, "_emit_auto_token_log")
        assert "auto_token_on_exit" not in srv._status_msg(sess, full=True)
    finally:
        await teardown(srv, task, sock)


# ---- 은퇴 안내 --------------------------------------------------------------------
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


async def test_the_retired_names_share_the_one_notice_and_are_not_advertised():
    for name in RETIRED_B3:
        assert cmdmap.retired(name) == cmdmap.RETIRED_NOTICE, name
        assert cmdmap.to_action(name, ["on"]) is None, (name, "이름이 아직 액션으로 풀린다")
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    assert not advertised & set(RETIRED_B3), advertised & set(RETIRED_B3)
    # 대조군 — 남는 셋은 은퇴가 아니고 광고된다.
    for name in ("claude-auto-yes", "claude-auto-redraw", "prompt-clear"):
        assert cmdmap.retired(name) is None and name in advertised, name


async def test_the_canonical_client_answers_each_name_with_the_notice_and_opens_nothing():
    """뮤테이션: `cmdmap.RETIRED` 에서 `claude-settings` 를 빼면 아무도 안 먹어 False 가 된다."""
    for name in RETIRED_B3:
        for args in ([], ["on"]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is True, (name, args)
            assert app.msgs == [i18n.t("ccmsg.retired_usage")], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)


async def test_the_server_and_the_cli_answer_with_the_same_text():
    """옛 판 GUI(pytmux-934 이전)는 이 이름을 `plugin_cmd` 로 보낸다(`base::cmdline::RETIRED_COMMANDS`) — 서버가
    notice 로 답한다. 헤드리스 CLI(`pytmux cmd auto-retry`)도 같은 글이다."""
    from pytmuxlib.model import ClientConn

    class _W:
        def write(self, b):
            pass

        def is_closing(self):
            return False
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = ClientConn(_W())
        client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        want = {"t": "notice", "sev": "info", "key": "ccmsg.retired_usage",
                "kw": {}, "text": i18n.t("ccmsg.retired_usage")}
        before = (srv.claude_auto_yes, srv.claude_auto_redraw)
        for name in RETIRED_B3:
            sent.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                           "name": name, "args": ["on"]})
            assert await wait_for(lambda: sent, 2.0), name
            assert sent == [want], (name, sent)
            assert CC.server_control(srv, sess, name, ["on"]) == i18n.t("ccmsg.retired_usage"), name
        assert (srv.claude_auto_yes, srv.claude_auto_redraw) == before, "은퇴 이름이 무엇을 바꿨다"


# ---- 남는 셋 — 제 명령과 :settings ------------------------------------------------
async def test_the_three_kept_options_answer_their_own_commands_on_the_server():
    """명령 → 액션(`cmdmap`) → 서버 상태. 옛 판 GUI 가 보내는 `plugin_cmd` 길 그대로다."""
    from pytmuxlib.model import ClientConn

    class _W:
        def write(self, b):
            pass

        def is_closing(self):
            return False
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        client = ClientConn(_W())
        client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None

        async def _to(c, obj):
            return True
        srv._send_to = _to
        assert (srv.claude_auto_yes, srv.claude_auto_redraw, p.prompt_clear_mode) == \
            (False, "off", False), "기본값 전제"
        for name, arg in (("claude-auto-yes", "on"), ("claude-auto-redraw", "idle"),
                          ("prompt-clear", "on")):
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                           "name": name, "args": [arg]})
        assert await wait_for(lambda: (srv.claude_auto_yes, srv.claude_auto_redraw,
                                       p.prompt_clear_mode) == (True, "idle", True), 2.0), \
            (srv.claude_auto_yes, srv.claude_auto_redraw, p.prompt_clear_mode)
        st = srv._status_msg(sess, full=True)
        assert (st["claude_auto_yes"], st["claude_auto_redraw"], st["prompt_clear"]) == \
            (True, "idle", True), st


async def test_the_three_kept_options_are_settings_rows_that_show_and_change_the_value():
    """`:settings` 의 Claude 줄 — 지금 값을 보이고(`setting_current`) 바꾸면 서버가 바뀐다
    (`apply_setting` = `f"{cmd} {value}"`). 옛 «Claude 설정…» 링크는 없다.
    뮤테이션: `client.setting_current` 의 세 갈래를 지우면 None 이 돌아와 운다."""
    from test_client import _with_app
    rows = {d["key"]: d for d in tooltable.TOOL_SETTINGS}
    assert "claude-settings" not in rows, "옛 팝업 링크가 남았다"
    assert rows["claude-auto-redraw"]["choices"] == ["off", "idle", "corruption"]
    assert {rows[k]["type"] for k in ("claude-auto-yes", "prompt-clear")} == {"bool"}

    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        p = sess.active_window.active_pane
        assert app.setting_current("claude-auto-yes") == "off"
        assert app.setting_current("claude-auto-redraw") == "off"
        assert app.setting_current("prompt-clear") == "off"
        for key, value in (("claude-auto-yes", "on"), ("claude-auto-redraw", "corruption"),
                           ("prompt-clear", "on")):
            app.apply_setting(rows[key], value)
        assert await wait_until(pilot, lambda: (srv.claude_auto_yes, srv.claude_auto_redraw,
                                                p.prompt_clear_mode) == (True, "corruption", True))
        assert await wait_until(pilot, lambda: (
            app.setting_current("claude-auto-yes"), app.setting_current("claude-auto-redraw"),
            app.setting_current("prompt-clear")) == ("on", "corruption", "on"))
    await _with_app(body)


# ---- 옛 opts.json · 옛 서버 ---------------------------------------------------------
async def test_old_opts_keys_are_read_then_dropped_on_save():
    """뮤테이션: `_RETIRED_OPTS` 에서 B3 넷을 빼면 이어받기(`_plugin_opts_carry`)가 그 키를
    다음 저장에 그대로 남겨 운다."""
    import pytmux
    srv, task, sock = await server_only()
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"plugin_opts": {"claude_auto_retry": True, "auto_token_on_exit": True,
                                       "claude_long_turn_sec": 42, "claude_repeat_alert": 7,
                                       "claude_auto_yes": True}}, f)
        s2 = pytmux.Server(sock)                     # 재기동 흉내 — 옛 키로도 뜬다
        for k in _OLD_OPTS:
            assert not hasattr(s2, k), k
        s2._save_opts()
        saved = json.load(open(srv.opts_path, encoding="utf-8"))["plugin_opts"]
        assert not set(_OLD_OPTS) & set(saved), sorted(saved)
        assert saved["claude_auto_yes"] is True, "대조군 — 남는 키는 이어진다"
    finally:
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)


async def test_an_old_servers_retry_field_draws_no_badge():
    """혼합 버전 — 옛 서버가 `claude_retry` 를 실어 와도 상태줄에 재시도 배지가 안 선다.
    대조군으로 같은 칸 묶음의 사용량 배지는 선다(규칙이 통째로 죽어 빈 것이 아니다)."""
    fields = {"claude_active": True, "tok5h_pct": 12,
              "claude_retry": {"n": 2, "eta": 41, "self": False}}
    kinds = [b["kind"] for b in statusbadges.badges(fields)]
    assert "retry" not in kinds and "usage" in kinds, kinds


# ---- 장기 턴 · 반복 루프 경고 ---------------------------------------------------------
async def test_long_turn_and_repeat_loop_warnings_do_not_rise():
    """종전 기본 임계(장기 턴 600초 · 반복 3회)를 넘겨도 경고가 서지 않는다. 대조군 — 포맷
    미인식 경고는 그대로 선다(경고 단계가 통째로 죽은 것이 아니다)."""
    smod = importlib.import_module("pytmuxlib.claude.servermixin")
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        # 반복 루프 — 같은 완료 화면이 다섯 번.
        for _ in range(5):
            p.feed(_BUSY)
            srv._scan_claude(sess, win)
            assert p._claude == "busy", p._claude
            p.feed(b"\x1b[2J\x1b[HError: same failure\r\n? for shortcuts\r\n")
            srv._scan_claude(sess, win)
            assert p._claude == "idle", p._claude
        assert p._claude_warn_kind is None and p._claude_warn is None, p._claude_warn
        # 장기 턴 — busy 로 두고 시계를 하루 앞으로.
        p.feed(_BUSY)
        srv._scan_claude(sess, win)
        real = smod.time
        fake = types.SimpleNamespace(monotonic=lambda: real.monotonic() + 86400,
                                     time=lambda: real.time() + 86400,
                                     sleep=real.sleep, strftime=real.strftime,
                                     localtime=real.localtime)
        with harness.patched(smod, time=fake):
            p.feed(_BUSY)
            srv._scan_claude(sess, win)
        assert p._claude == "busy" and p._claude_warn_kind is None, p._claude_warn
        st = srv._status_msg(sess, full=True)
        assert not {"claude_long_turn_sec", "claude_repeat_alert"} & set(st), sorted(st)
        # 대조군 — 포맷 미인식은 선다.
        p._fmt_unknown = True
        assert srv._scan_warnings(p, "idle") is True
        assert p._claude_warn_kind == "fmt_unknown"
    finally:
        await teardown(srv, task, sock)


async def test_the_scenario_popup_and_its_entry_points_are_gone_from_the_canonical_client():
    """정본 토큰 팝업의 `시나리오` 액션 탭과 `s` 키가 열던 `ClaudeSaverScreen` 이 없다 — 그리고
    `s` 는 예약 글자로 소비된다(팝업이 안 닫힌다 · 옛 머슬메모리)."""
    import inspect
    screens = importlib.import_module("pytmuxlib.claude.screens")
    assert not hasattr(screens, "ClaudeSaverScreen")
    assert not hasattr(CC, "SAVER_ROWS") and not hasattr(CC, "open_token_saver")
    # 그 팝업 자체(`TokenLogScreen`)와 힌트 줄은 pytmux-884(B5)에서 통째로 걷었다 — 띠의
    # 시나리오 배지·`s` 예약 글자를 재던 단언은 대상이 사라졌다. 돌아오면 운다.
    assert not hasattr(screens, "TokenLogScreen")
    for key in ("cusage.hint", "cusage.hint_mc"):
        for loc in ("ko", "en"):
            text = i18n._CATALOG[loc].get(key, "")
            assert "시나리오" not in text and "scenario" not in text, (loc, key, text)

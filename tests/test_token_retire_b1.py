"""pytmux-880 (토큰 은퇴 B1) — 사용량 출처를 OAuth API 하나로 줄인 뒤에도 남는 것이 사는지.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7 의 관문 중 이 파일이 재는 것:

- G2 — 한도 화면 → `claude_state == "limit"` → 탭 집계 → 탭 글리프 `⊘` → `claude-limit` 훅 1회.
- G3 — footer 의 컨텍스트 표기 → 서버 `claude_usage`(`ctx:N%`) → 정본 상태줄. statusline 다리 없이.
- 시작 정리 — 은퇴한 다리의 심(`bin/claude`)·`sl/` 이 시작 한 번에 사라지고, 사용자가 쓴
  파일(우리 표식 없는 `settings.json` · `~/.claude/settings.json`)과 이슈 탭 훅은 남는다.
- 은퇴 안내 — `claude-statusline-bridge` 가 정본 클라 · 서버(옛 판 GUI 가 보내는 `plugin_cmd`) ·
  헤드리스 CLI 에서 **같은 글**로 답한다.
- 옛 opts.json — `usage_refresh_sec`·`claude_statusline_bridge` 가 있어도 뜨고, 저장하면 사라진다.

(사용량 API 쪽 — G1 배지 · 수동 갱신 · API=0 — 은 `test_usage_api.py` 가 잰다.)
"""
import contextlib
import json
import os
import shutil
import tempfile

import harness  # noqa: F401  (경로 설정)
from harness import running_server, server_only, teardown, wait_for

from pytmuxlib import i18n
from pytmuxlib import claude as CC
from pytmuxlib.claude import issuehook
from pytmuxlib.claude.claude import saver_hook_events

FIXDIR = os.path.join(os.path.dirname(__file__), "fixtures", "claude")


def _fix_bytes(name):
    with open(os.path.join(FIXDIR, name), encoding="utf-8") as f:
        text = f.read()
    return b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode("utf-8")


# ---- G2 ----------------------------------------------------------------------
async def test_g2_limit_screen_reaches_the_tab_glyph_and_fires_the_hook_once():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        p.pty.write = lambda b: None
        srv._ingest_slice(p, b"\x1b[2J\x1b[HClaude usage limit reached. Your limit will "
                             b"reset at 3pm.\r\n? for shortcuts\r\n")
        srv._scan_claude(sess, win)
        assert p._claude == "limit", p._claude
        st = srv._status_msg(sess, full=True)
        tab = st["windows"][0]
        assert tab["claude"] == "limit", tab
        assert CC.client_tab_glyph(None, tab) == "⊘"

        class _App:
            _saver_prev = {"limit": False}
            pane_claude = None

            def __init__(self):
                self.fired = []

            def _fire_hook(self, ev, env=None):
                self.fired.append(ev)
        app = _App()
        CC.client_status(app, st)
        CC.client_status(app, st)                  # 같은 화면 두 프레임 — 한 번만
        assert app.fired == ["claude-limit"], app.fired
        assert saver_hook_events({"limit": False}, st)[0][0] == "claude-limit"
    finally:
        await teardown(srv, task, sock)


# ---- G3 ----------------------------------------------------------------------
async def test_g3_context_badge_comes_from_the_screen_alone():
    """`98% context used` footer → 서버 `claude_usage == "ctx:98%"` → 정본 상태줄 글.
    statusline 다리(`ccsl.pane_ctx`)가 먼저 서던 자리를 걷은 뒤에도 값이 온다."""
    from pytmuxlib.claude import clientstatus
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        p.pty.write = lambda b: None
        srv._ingest_slice(p, _fix_bytes("ctx_used.txt"))
        srv._scan_claude(sess, win)
        assert p._claude, "fixture 가 Claude 화면으로 안 읽혔다"
        st = srv._status_msg(sess, full=True)
        assert st["claude_usage"] == "ctx:98%", st.get("claude_usage")

        class _Status:
            pass
        status = _Status()
        clientstatus.init_defaults(status)
        clientstatus.absorb(status, st)
        assert status.claude_usage == "ctx:98%"
    finally:
        await teardown(srv, task, sock)


# ---- 시작 정리 ---------------------------------------------------------------
def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


async def test_startup_removes_the_bridge_leftovers_and_keeps_user_files():
    """`server_init`(시작 한 번) → 심·`sl/`·`titled/`·다리의 settings·namesync 사본이 사라진다.
    사용자 것(표식 없는 settings · CLAUDE_CONFIG_DIR 의 settings.json)과 이슈 탭 훅은 남는다.
    뮤테이션: `server_init` 의 `retire_statusline_bridge` 호출을 지우면 운다."""
    d = tempfile.mkdtemp(prefix="pytmux-b1-cc-")
    user_cfg = tempfile.mkdtemp(prefix="pytmux-b1-user-")
    try:
        cc = os.path.join(d, "cc")
        _write(os.path.join(cc, "bin", "claude"), "#!/bin/sh\nexec claude\n")
        _write(os.path.join(cc, "sl", "abcd.json"), "{}")
        _write(os.path.join(cc, "titled", "abcd"), "k")
        _write(os.path.join(cc, "settings.json"),
               json.dumps({"statusLine": {"type": "command",
                                          "command": "python /x/ccbridge.py statusline"}}))
        _write(os.path.join(cc, "namesync.json"), "[]")
        _write(os.path.join(cc, "issue-lifecycle.json"), "{}")
        user_settings = os.path.join(user_cfg, "settings.json")
        user_text = json.dumps({"statusLine": {"type": "command", "command": "my-sl.sh"}})
        _write(user_settings, user_text)

        class _Srv:
            _cc_dir_path = cc

            def _init_claude_state(self):   # (종전 이름 `_init_token_state` — pytmux-885)
                pass
        CC.server_init(_Srv())
        for gone in ("bin/claude", "bin", "sl", "titled", "settings.json", "namesync.json"):
            assert not os.path.exists(os.path.join(cc, gone)), gone
        assert os.path.exists(os.path.join(cc, "issue-lifecycle.json")), "이슈 탭 훅을 지웠다"
        assert open(user_settings, encoding="utf-8").read() == user_text
        # 두 번째 시작은 아무것도 안 지운다(멱등) · 우리 표식 없는 settings 는 사용자 것이다.
        _write(os.path.join(cc, "settings.json"), user_text)
        assert issuehook.retire_statusline_bridge(cc) == []
        assert os.path.exists(os.path.join(cc, "settings.json"))
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(user_cfg, ignore_errors=True)


# ---- 은퇴 안내 ---------------------------------------------------------------
_RETIRED = "claude-statusline-bridge"


def test_retired_notice_in_the_canonical_client():
    class _App:
        def __init__(self):
            self.msgs, self.sent = [], []

        def display_message(self, text, *a, **k):
            self.msgs.append(text)

        def send_cmd(self, *a, **k):
            self.sent.append(a)
    app = _App()
    assert CC.handle_command(app, _RETIRED, ["on"]) is True
    assert app.msgs == [i18n.t("ccmsg.retired_usage")] and not app.sent, (app.msgs, app.sent)


async def test_retired_notice_from_the_server_and_the_cli_is_the_same_text():
    """옛 판 GUI(pytmux-934 이전)는 이 이름을 `plugin_cmd` 로 보낸다 — 서버가 notice 로 답한다(문구 열쇠 + 글).
    뮤테이션: servercmd 의 은퇴 갈래를 지우면 화면 경로의 «스펙 없음» 경고로 떨어진다."""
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
        await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                       "name": _RETIRED, "args": ["on"]})
        assert await wait_for(lambda: sent, 2.0)
        assert sent == [{"t": "notice", "sev": "info", "key": "ccmsg.retired_usage",
                         "kw": {}, "text": i18n.t("ccmsg.retired_usage")}], sent
        cli = CC.server_control(srv, sess, _RETIRED, ["on"])
        assert cli == i18n.t("ccmsg.retired_usage"), cli
    assert "은퇴" in i18n.t("ccmsg.retired_usage")
    with _locale("en"):
        assert "retired" in i18n.t("ccmsg.retired_usage")


@contextlib.contextmanager
def _locale(loc):
    old = i18n.get_locale()
    i18n.set_locale(loc)
    try:
        yield
    finally:
        i18n.set_locale(old)


# ---- 옛 opts.json ------------------------------------------------------------
async def test_old_opts_keys_are_read_then_dropped_on_save():
    import pytmux
    srv, task, sock = await server_only()
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"usage_refresh_sec": 300, "single_border": False,
                       "plugin_opts": {"claude_statusline_bridge": True,
                                       "claude_auto_yes": True}}, f)
        s2 = pytmux.Server(sock)                    # 재기동 흉내 — 옛 키로도 뜬다
        assert not hasattr(s2, "usage_refresh_sec")
        assert not hasattr(s2, "claude_statusline_bridge")
        s2._save_opts()
        saved = json.load(open(srv.opts_path, encoding="utf-8"))
        assert "usage_refresh_sec" not in saved, sorted(saved)
        assert "claude_statusline_bridge" not in saved["plugin_opts"], sorted(saved["plugin_opts"])
        # 대조군 — 살아 있는 키는 그대로 이어진다.
        assert saved["single_border"] is False
        assert saved["plugin_opts"]["claude_auto_yes"] is True
    finally:
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)


def test_the_retired_modules_are_gone():
    """G9 의 정적 반쪽 — 숨은 `claude` 를 띄우던 모듈과 다리가 없다(실 서버 실측은 CL 보고)."""
    import importlib.util
    for name in ("usageprobe", "ccsl", "ccbridge"):
        assert importlib.util.find_spec(f"pytmuxlib.claude.{name}") is None, name

"""pytmux-885 (토큰 은퇴 B6) — 토큰 회계와 토큰 DB 를 걷은 뒤.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7.2 B6 와 §13 사용자 결정
(Q7 — 계정 수동 지정 없음)의 정본 쪽을 이 파일이 잰다(GUI 쪽은 Rust — `base/src/cmdline.rs` 의
`RETIRED_COMMANDS` · 픽스처 `client_cmds.json` 의 `retired` 칸 · `category_conformance`):

- 모듈 `tokens`·`usagelog`·`usagedb` 가 없다. 서버는 **DB 를 열지 않고**(`sqlite3.connect` 0 회),
  `db/` 디렉터리를 만들지 않으며, 옛 자리(플러그인 디렉터리 · 코드 옆)의 DB 를 복사해 오지 않는다.
  ⛔ 디스크에 남은 DB·키 파일은 사용자의 기록이라 **건드리지 않는다** — 크기·수정 시각이 그대로다.
- status 에 `claude_tokens`·`xc_totals`·`token_debug` 가 없다. 옛 상류가 그 칸을 실어 보내도 다운스트림이
  누적하지 않고(미지 키 예산도 안 쓴다), 옛 서버가 실어 보내도 새 정본 클라가 흡수하지 않는다.
- 걷은 이름(`claude-token-account`·`token-account`·`claude-token-debug`·`token-debug`)은 정본 클라 ·
  서버(`plugin_cmd` 와 `plugin_open`) · CLI 에서 **같은 안내**(`ccmsg.retired_usage`)로 답한다.
- 옛 클라의 `set_token_debug`·`set_claude_account` 는 표에 없는 action 의 규약대로 조용히 무시된다.
- 옛 opts.json 의 `token_debug` 는 읽고 버린다. 옛 재시작 상태의 `_tok_state`·`_session_tokens`·
  `_claude_account_manual` 도 읽지 않는다.
- 남는 것: 연속 busy 중 응답 교체 경계(`_scan_response_swap` → 프롬프트 승격) · 계정 스크랩(훅
  `claude-limit` 의 `PYTMUX_ACCOUNT`) · `ctx:N%` 배지 · OAuth 사용량 배지.

(B1~B5 · 사용량 API 회귀 오라클은 `test_token_retire_b1..b5.py` · `test_usage_api.py` 가 그대로 잰다.)
"""
import contextlib
import importlib
import json
import os
import sqlite3
import tempfile
import types

import harness
from harness import running_server, server_only, teardown, wait_for

from pytmuxlib import clientfeatures, featurecalls_life, i18n, ipc, tooltable
from pytmuxlib import claude as CC
from pytmuxlib.claude import clientstatus, cmdmap
from pytmuxlib.servercmd import _CMD_TABLE

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RETIRED = ("claude-token-account", "token-account", "claude-token-debug", "token-debug")
GONE_STATUS = ("claude_tokens", "xc_totals", "token_debug")
_BUSY = "\x1b[2J\x1b[H me@woojinkim.org's Organization\r\n✽ Crunching… (3s · ↓ {} tokens)\r\n"
_IDLE = b"\x1b[2J\x1b[H? for shortcuts\r\n"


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


class _W:
    def write(self, b):
        pass

    def is_closing(self):
        return False


def _client(sess):
    from pytmuxlib.model import ClientConn
    client = ClientConn(_W())
    client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
    return client


def _drive_claude(srv, sess, turns=3):
    """합성 Claude 패널 한 바퀴 — 계정 라벨 · busy(진행 수가 자라다 급감) · idle. 실 대화 없음."""
    win = sess.active_window
    p = win.active_pane
    for _ in range(turns):
        for n in ("0.5k", "2.4k", "120"):
            p.feed(_BUSY.format(n).encode("utf-8"))
            srv._scan_claude(sess, win)
        p.feed(_IDLE)
        srv._scan_claude(sess, win)
        srv._scan_claude(sess, win)
    return p


# ---- 모듈 · DB ---------------------------------------------------------------------------
async def test_the_token_modules_and_scripts_are_gone():
    for mod in ("pytmuxlib.claude.tokens", "pytmuxlib.claude.usagelog", "pytmuxlib.claude.usagedb"):
        try:
            importlib.import_module(mod)
        except ImportError:
            continue
        raise AssertionError(f"{mod} 가 아직 import 된다")
    for rel in (("pytmuxlib", "claude", "tokens.py"), ("pytmuxlib", "claude", "usagelog.py"),
                ("pytmuxlib", "claude", "usagedb.py"), ("scripts", "import_token_jsonl.py"),
                ("scripts", "import_transcript_tokens.py"),
                ("scripts", "migrate_token_accounts.py"),
                # B5 가 남긴 GUI 토큰 모양 잔재(사용자 결정 2026-12-11): 정본 소비자가 없는 위젯 의미색 표 ·
                # 비율 등급 눈금 스펙과 그 생성기·픽스처 · GUI 칸 색 어휘.
                ("pytmuxlib", "chromecolor.py"), ("pytmuxlib", "spec", "pct_levels.json"),
                ("client", "scripts", "gen_pct_levels.py"),
                ("client", "crates", "proto", "tests", "fixtures", "pct_levels.json"),
                ("client", "crates", "proto", "src", "celltag.rs")):
        assert not os.path.exists(os.path.join(_ROOT, *rel)), rel
    sm = importlib.import_module("pytmuxlib.claude.servermixin")
    for name in ("tokens_db_path", "_tokens_db_conn", "_migrate_legacy_db", "_copy_db_tree",
                 "_harden_db_dir", "_sweep_stale_token_dbs", "_log_tokens", "_xc_tail_pane",
                 "_xc_totals_for_status", "set_token_debug", "_record_usage_snapshot",
                 "_carry_tokens_on_close", "_account_token_total_xc", "_scan_token_accounting"):
        assert not hasattr(sm.ServerClaudeMixin, name), name
    assert not hasattr(ipc, "TOKENS_DB_DIR") and not hasattr(ipc, "TOKENS_DB_OLD_DIR")
    # 토큰 팝업 [세션] 탭의 «활성 세션» 색은 명세에도 없다(GUI 표 `rowtag` 는 그 명세에서 뽑는다).
    spec = json.load(open(os.path.join(_ROOT, "pytmuxlib", "spec", "row_tags.json"), encoding="utf-8"))
    assert "active" not in spec["tags"] and "rich_names" not in spec, sorted(spec)
    # 걷은 기능 훅(닫히는 패널의 토큰 이관)이 되살아나지 않는다.
    assert not hasattr(featurecalls_life, "pane_closing")


def _snapshot(paths):
    out = {}
    for p in paths:
        try:
            st = os.stat(p)
            out[p] = (True, st.st_size, st.st_mtime_ns)
        except OSError:
            out[p] = (False, None, None)
    return out


async def test_the_server_opens_no_db_creates_no_db_dir_and_leaves_disk_data_alone():
    """뮤테이션: 서버 어디서든 sqlite3 로 DB 를 열면 `opened` 가 차서 운다 · `<home>/db` 를 만들면
    목록이 늘어 운다 · 옛 DB 를 고치거나 지우면 크기·시각이 달라져 운다.

    ⛔ 코드 옆 두 자리(`pytmuxlib/claude/db` · 옛 `pytmuxlib/plugins/claude-code/db`)는 **이 상자의 실
    데이터**가 있을 수 있는 곳이라 읽기만 한다(stat) — 만들지도 쓰지도 않는다."""
    code_dbs = [os.path.join(_ROOT, "pytmuxlib", "claude", "db"),
                os.path.join(_ROOT, "pytmuxlib", "plugins", "claude-code", "db")]
    code_files = []
    for d in code_dbs:
        if os.path.isdir(d):
            code_files += [os.path.join(d, n) for n in sorted(os.listdir(d))]
    before_code = _snapshot(code_dbs + code_files)
    with tempfile.TemporaryDirectory() as old_home, tempfile.TemporaryDirectory() as home:
        # old_home = 옛 판이 DB 를 두던 홈(파일이 있다) · home = 이번 서버의 `PYTMUX_HOME`(비었다).
        old_db = os.path.join(old_home, "db", "claude-tokens.db")
        os.makedirs(os.path.dirname(old_db))
        for suffix, body in (("", b"OLD_USER_DB"), ("-wal", b"WAL"), (".key", b"K" * 32)):
            with open(old_db + suffix, "wb") as f:
                f.write(body)
        before_home = _snapshot([old_db, old_db + "-wal", old_db + ".key"])
        opened = []
        real_connect = sqlite3.connect

        def _spy(*a, **k):
            opened.append(a)
            return real_connect(*a, **k)
        saved = {k: os.environ.get(k) for k in ("PYTMUX_TOKENS_DB", "PYTMUX_NO_DB_MIGRATE")}
        os.environ["PYTMUX_TOKENS_DB"] = old_db          # 옛 판의 스위치 — 새 판은 안 읽는다
        os.environ.pop("PYTMUX_NO_DB_MIGRATE", None)
        try:
            with harness.patched(sqlite3, connect=_spy):
                async with running_server() as (srv, _task, _sock):
                    with harness.patched(ipc, pytmux_home=lambda: home):
                        sess = srv.ensure_default_session(80, 24)
                        srv.split_pane(sess, "tb")
                        _drive_claude(srv, sess)
                        srv._status_msg(sess, full=True)
                        srv._status_msg(sess, full=False)
                        srv.kill_pane(sess, sess.active_window.active_pane)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        assert opened == [], ("서버가 DB 를 열었다", opened)
        assert "db" not in os.listdir(home), ("서버가 <home>/db 를 만들었다", os.listdir(home))
        assert sorted(os.listdir(os.path.dirname(old_db))) == sorted(
            os.path.basename(old_db + s) for s in ("", "-wal", ".key"))
        assert _snapshot([old_db, old_db + "-wal", old_db + ".key"]) == before_home, \
            "디스크의 옛 DB·키 파일이 바뀌었다"
    assert _snapshot(code_dbs + code_files) == before_code, "코드 옆 DB 자리가 바뀌었다"


# ---- 남는 것 — 응답 교체 경계 · 계정 스크랩 ----------------------------------------------
async def test_the_response_swap_still_promotes_the_next_queued_prompt():
    """토큰을 세지 않고도 «연속 busy 중 다음 응답 시작» 경계가 산다 — 큐의 다음 프롬프트가 헤더로
    올라온다. 뮤테이션: `_scan_claude` 에서 `_scan_response_swap` 호출을 빼면 승격이 안 돼 운다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        p.feed(_BUSY.format("0.5k").encode("utf-8"))
        srv._scan_claude(sess, win)
        assert p._claude == "busy"
        p.last_prompt = "첫 프롬프트"
        p.pending_prompts = ["둘째 프롬프트", "셋째 프롬프트"]
        p.feed(_BUSY.format("2.4k").encode("utf-8"))
        srv._scan_claude(sess, win)
        assert p.last_prompt == "첫 프롬프트", "같은 응답이 자라는데 승격했다"
        p.feed(_BUSY.format("120").encode("utf-8"))          # 급감 = 다음 응답
        srv._scan_claude(sess, win)
        assert p.last_prompt == "둘째 프롬프트", p.last_prompt
        assert p.pending_prompts == ["셋째 프롬프트"], p.pending_prompts
        # 세지 않는다 — 누계 칸이 없다. 계정은 화면에서 읽는다(훅 `claude-limit` 이 쓴다).
        assert not hasattr(p, "_session_tokens") and not hasattr(p, "_tok_state")
        assert p._claude_account and p._claude_account.endswith("@woojinkim.org"), \
            p._claude_account
        m = srv._status_msg(sess)
        assert m["claude_account"] == p._claude_account
    finally:
        await teardown(srv, task, sock)


# ---- status · 혼합 판 ---------------------------------------------------------------------
async def test_status_carries_no_token_fields_and_old_peers_are_absorbed_harmlessly():
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        p = _drive_claude(srv, sess, turns=1)
        for full in (True, False):
            m = srv._status_msg(sess, full=full)
            for k in GONE_STATUS:
                assert k not in m, (full, k)
        info = {}
        CC.server_pane_overview(srv, p, info)
        assert "tokens" not in info and "claude" in info, info
        # 옛 상류(원격 보기)가 걷은 칸을 실어 보내도 누적하지 않는다 — 미지 키 예산도 안 쓴다.
        link = types.SimpleNamespace(last_status={})
        srv._merge_upstream_status(link, {"t": "status", "claude_usage": "ctx:12%",
                                          "claude_tokens": 4321, "xc_totals": {"full": 9},
                                          "token_debug": True})
        assert link.last_status == {"t": "status", "claude_usage": "ctx:12%"}, link.last_status
    # 옛 서버가 걷은 칸을 실어 보내도 새 정본 클라는 흡수하지 않는다(넘어지지도 않는다).
    st = types.SimpleNamespace()
    clientstatus.init_defaults(st)
    clientstatus.absorb(st, {"t": "status", "claude_tokens": 4321, "xc_totals": {"full": 9},
                             "token_debug": True, "claude_auto_yes": True})
    for k in GONE_STATUS:
        assert not hasattr(st, k), k
    assert st.claude_auto_yes is True, "대조군 — 남는 칸은 흡수한다"


# ---- 은퇴 이름 -----------------------------------------------------------------------------
async def test_the_retired_names_answer_with_the_notice_everywhere():
    """뮤테이션: `cmdmap.RETIRED` 에서 한 이름을 빼면 `retired()` 가 None 이 돼 운다 — 그때 정본은
    «모르는 명령» 으로, 서버는 «화면 스펙 없음» 으로 떨어진다."""
    key = "ccmsg.retired_usage"
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    assert not advertised & set(RETIRED), advertised & set(RETIRED)
    assert not set(RETIRED) & set(tooltable.TOOL_COMMAND_OPTIONS)
    assert not set(RETIRED) & set(tooltable.TOOL_OPTION_STATE_KEYS)
    for name in RETIRED:
        assert cmdmap.retired(name) == key, name
        assert cmdmap.to_action(name, ["나"]) is None, (name, "이름이 아직 액션으로 풀린다")
        for args in ([], ["on"], ["나"]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is True, (name, args)
            assert app.msgs == [i18n.t(key)], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(sess)
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        want = {"t": "notice", "sev": "info", "key": key, "kw": {}, "text": i18n.t(key)}
        for name in RETIRED:
            for action in ("plugin_cmd", "plugin_open"):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": action,
                                               "name": name, "args": ["on"]})
                assert await wait_for(lambda: sent, 2.0), (name, action)
                assert sent == [want], (name, action, sent)
            assert CC.server_control(srv, sess, name, ["on"]) == i18n.t(key), name
            assert srv.handle_control(name + " on") == i18n.t(key), name
        assert not hasattr(srv, "token_debug")


async def test_old_clients_retired_actions_are_ignored_without_a_crash():
    """옛 클라가 `set_token_debug`·`set_claude_account` 를 보내도 서버는 조용히 넘긴다(회신 0 ·
    예외 0 — `running_server` 가 끝에 error.log 트레이스백을 단언한다) · 계정이 안 바뀐다."""
    for action in ("set_token_debug", "set_claude_account"):
        assert action not in _CMD_TABLE, action
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        client = _client(sess)
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        await srv._handle_cmd(client, {"t": "cmd", "action": "set_token_debug", "value": True})
        await srv._handle_cmd(client, {"t": "cmd", "action": "set_claude_account",
                                       "name": "team-acct"})
        assert sent == [], sent
        assert p._claude_account is None and not hasattr(p, "_claude_account_manual")
        assert not hasattr(srv, "token_debug")
        # 서버는 계속 산다 — 다음 명령이 평소대로 돈다.
        await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                       "name": "claude-token-debug", "args": []})
        assert await wait_for(lambda: sent, 2.0)


# ---- 옛 상태 파일 — 읽고 버린다 -----------------------------------------------------------
async def test_old_opts_token_debug_is_read_then_dropped():
    """뮤테이션: `_RETIRED_OPTS` 에서 `token_debug` 를 빼면 이어받기(`_plugin_opts_carry`)가 그 키를
    다음 저장에 그대로 남겨 운다."""
    import pytmux
    srv, task, sock = await server_only()
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"token_debug": True,
                       "plugin_opts": {"token_debug": True, "claude_auto_yes": True}}, f)
        s2 = pytmux.Server(sock)                     # 재기동 흉내 — 옛 키로도 뜬다
        assert not hasattr(s2, "token_debug")
        assert s2.claude_auto_yes is True, "대조군 — 남는 키는 읽힌다"
        s2._save_opts()
        data = json.load(open(srv.opts_path, encoding="utf-8"))
        assert "token_debug" not in data and "token_debug" not in data["plugin_opts"], data
        assert data["plugin_opts"]["claude_auto_yes"] is True
    finally:
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)


async def test_old_restart_state_token_fields_are_not_restored():
    from pytmuxlib.model import Pane
    old = Pane(-1, -1, 20, 5).export_state()
    old["_claude_account_manual"] = True
    old["plugin_state"] = dict(old.get("plugin_state") or {}, _session_tokens=99,
                               _tok_state={"peak": 1, "total": 99})
    p = Pane(-1, -1, 20, 5)
    p.import_state(old)
    for gone in ("_session_tokens", "_tok_state", "_claude_account_manual"):
        assert not hasattr(p, gone), gone
    new = p.export_state()
    assert "_claude_account_manual" not in new
    assert not {"_session_tokens", "_tok_state"} & set(new.get("plugin_state") or {})

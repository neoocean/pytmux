"""pytmux-1056 — 디렉토리별 이름 동기화(namesync)를 걷은 뒤.

namesync 는 미리 정한 (머신·OS·경로) 규칙에 맞는 디렉토리에서 Claude Code 가 뜨면 그 패널이 든
탭 이름과 패널 제목을 키워드로 바꾸고 Claude 세션에도 `/rename <키워드>` 를 넣었다. 규칙은
`:namesync` 편집기로 고쳐 `opts.json` 의 `plugin_opts.namesync_rules` 에 저장했고, 자동 통일을
끄는 토글 `namesync-auto` 가 있었다. 그것을 걷은 뒤 이 파일이 재는 것:

- **아무 이름도 바꾸지 않는다** — 규칙이 저장돼 있고 그 디렉토리에서 Claude 가 떠도 탭 이름 ·
  패널 제목이 그대로고 `/rename` 이 패널에 들어가지 않는다(실 서버 · 스캔 호출 자리).
- **저장된 규칙은 지우지 않는다** — 서버가 그 opts.json 으로 떠서 설정을 다시 써도
  `plugin_opts.namesync_rules` 가 읽은 그대로 남는다(정제도 하지 않는다 — 사용자의 기록이다).
  아주 옛 판의 최상위 `namesync_rules` 는 `plugin_opts` 밑으로 옮겨 쥔다. 토글 `namesync_auto`
  는 기록이 아니라 설정값이라 다음 저장에서 사라진다.
- 걷은 이름(`namesync`·`nsync`·`namesync-auto`)은 정본 클라 · 서버(`plugin_cmd`·`plugin_open`) ·
  CLI(`handle_control`)에서 **같은 안내**(`ccmsg.retired_namesync`)로 답한다. GUI 는 같은 표
  (`base::cmdline::RETIRED_NAMESYNC_COMMANDS`)로 그 안내를 띄운다.
- 혼합 판: 옛 클라의 `namesync_get`·`namesync_set`·`set_namesync_auto` 는 넘어지지 않고 안내로
  답한다(규칙을 저장하지 않는다) · 옛 재시작 스냅숏의 `_ns_synced`·`_ns_last_kw` 는 안 읽는다 ·
  옛 상류의 `namesync_auto` 칸은 다운스트림이 버린다 · 옛 `disabled_plugins` 의
  `claude-name-sync` 는 아무것도 이관하지 않는다.

뮤테이션(실측은 이 이슈의 보고에): `cmdmap.RETIRED_NAMESYNC_COMMANDS` 에서 이름을 빼면 안내 시험이
운다 · `servercmd` 의 은퇴 안내 핸들러(`_cmd_namesync_get` 등)를 지우면 옛 클라 시험이 운다 ·
`_save_opts` 가 `_plugin_opts_carry` 를 안 실으면(= `namesync_rules` 를 버리면) 규칙 보존 시험이 운다.
"""
import asyncio
import contextlib
import importlib.util
import json
import os
import types

import harness  # noqa: F401  (sys.path 주입)
from harness import make_app, running_server, server_only, teardown, wait_for, wait_until

from pytmuxlib import clientfeatures, clientutil, featurecalls_io, features, i18n, tooltable
from pytmuxlib.claude import cmdmap
from pytmuxlib.servercmd import _CMD_TABLE, FULL, HANDLED

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "ccmsg.retired_namesync"
RETIRED = ("namesync", "nsync", "namesync-auto")
#: 옛 클라가 보내는 전용 액션 → 종전 disposition(그대로 남긴다 — 클라 픽스처 · 명령 적합성 게이트가 재는 값).
OLD_ACTIONS = {"namesync_get": HANDLED, "namesync_set": HANDLED, "set_namesync_auto": FULL}
#: 사용자가 편집기로 저장해 둔 규칙 — **정제하면 모양이 바뀌는** 줄을 일부러 섞었다(양끝 공백 ·
#: 모르는 칸 · 빈 키워드). 지우지도 다듬지도 않고 그대로 남아야 한다.
RULES = [
    {"host": "", "os": "", "path": "/w/proj", "keyword": "KW1056"},
    {"host": " hostA ", "os": "darwin", "path": " ~/blog ", "keyword": "blog", "note": "mine"},
    {"path": "/half", "keyword": ""},
]


class _App:
    """정본 클라의 기능 디스패치가 만지는 것만 흉내 — 무엇이 «열렸나·보냈나» 를 다 기록한다."""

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


def _ko_en(key=KEY):
    """그 키의 (한국어, 영어) 글 — 언어를 바꿔 읽고 되돌린다."""
    saved = i18n.get_locale()
    try:
        i18n.set_locale("ko")
        ko = i18n.t(key)
        i18n.set_locale("en")
        en = i18n.t(key)
    finally:
        i18n.set_locale(saved)
    return ko, en


def _notice():
    return {"t": "notice", "sev": "info", "key": KEY, "kw": {}, "text": i18n.t(KEY)}


def _capture(srv):
    """`srv` 가 클라에 보내는 것을 가로챈다 — (보낸 프레임 목록)."""
    sent = []

    async def _to(c, obj):
        sent.append(obj)
        return True

    async def _full(c, **_k):
        sent.append({"t": "<full>"})
    srv._send_to = _to
    srv._send_full = _full
    return sent


# ── ① 규칙이 있어도 아무 이름도 바꾸지 않는다 ─────────────────────────────────────────────
async def test_saved_rules_rename_nothing_when_claude_appears():
    """실 서버 · 규칙이 그 패널의 디렉토리에 **맞는데도** Claude 가 뜰 때 탭 이름 · 패널 제목이 그대로고
    `/rename` 이 들어가지 않는다.

    스캔은 flush 가 부르는 자리(`featurecalls_io.server_scan`) 그대로 돌린다 — 값을 만드는 헬퍼가 아니라
    호출부를 잰다. 대조군(은퇴 전 트리에서 같은 몸통을 돌리면 탭 이름이 `KW1056` 으로 바뀐다)은
    이슈 보고에 실측으로 적었다: 옛 판은 서버 속성 `_namesync_rules`·`namesync_auto` 를 읽었으므로
    여기서도 그 둘을 세워 둔다(새 판에서는 아무도 안 읽는 죽은 속성이다)."""
    import pytmux
    cwd = os.path.join(os.path.expanduser("~"), "pytmux-1056-probe")
    rules = [{"host": "", "os": "", "path": cwd, "keyword": "KW1056"}]
    async with running_server() as (srv, _task, _sock):
        try:
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"namesync_auto": True, "plugin_opts": {"namesync_rules": rules}}, f)
            again = pytmux.Server(srv.sock_path)      # 그 opts.json 을 읽은 서버(listen 안 함)
            assert again._plugin_opts_carry["namesync_rules"] == rules, "규칙을 읽어 쥐지 못했다"
            # 은퇴 전 판이 규칙을 두던 자리 — 새 판은 세우지 않는다(읽어 동작에 쓰지 않는다).
            assert not hasattr(again, "_namesync_rules") and not hasattr(again, "namesync_auto")
            srv._namesync_rules, srv.namesync_auto = [dict(r) for r in rules], True
            srv._plugin_opts_carry = dict(again._plugin_opts_carry)
            sess = srv.ensure_default_session(80, 24)
            win, tab = sess.active_window, sess.active_tab
            pane = win.active_pane
            name, title, auto = tab.name, pane.title, win.auto_rename
            injected = []
            srv._pc_inject = lambda p, text: injected.append(text)
            srv._pane_cwd = lambda p: cwd             # 규칙이 맞는 디렉토리(다른 기능도 이것을 묻는다)
            # Claude 가 그 패널에 뜬다 — 입력 준비된 idle 화면(코어 스캔이 `_claude` 를 세운다).
            pane.feed(b"\x1b[2J\x1b[H? for shortcuts\r\n")
            for _ in range(3):
                featurecalls_io.server_scan(srv, sess, win)
                await asyncio.sleep(0.15)             # 옛 판의 지연 태스크(executor cwd 조회)가 돌 틈
            assert pane._claude == "idle", "대조군 — Claude 가 뜬 것으로 보이지 않으면 이 시험은 공허하다"
            assert tab.name == name != "KW1056", ("탭 이름이 규칙 키워드로 바뀌었다", tab.name)
            assert pane.title == title, ("패널 제목이 바뀌었다", pane.title)
            assert win.auto_rename is auto, "탭의 자동 이름이 꺼졌다(이름을 고정했다)"
            assert pane._pending_rename is None and injected == [], (pane._pending_rename, injected)
            assert not hasattr(pane, "_ns_synced") and not hasattr(pane, "_ns_last_kw")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(srv.opts_path)


# ── ② 저장된 규칙은 지우지 않는다 ─────────────────────────────────────────────────────────
async def test_saved_rules_survive_a_server_start_and_every_save():
    """뮤테이션: `_save_opts` 가 `_plugin_opts_carry` 를 안 실으면(또는 `namesync_rules` 를 은퇴한
    칸으로 빼면) 첫 저장에서 규칙이 사라져 운다. 규칙은 **읽은 그대로**다 — 정제하지 않는다."""
    import pytmux
    async with running_server() as (srv, _task, _sock):
        try:
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"namesync_auto": False, "exit_bang": False,
                           "plugin_opts": {"namesync_rules": RULES, "ime_show": False,
                                           "namesync_auto": True}}, f)
            s2 = pytmux.Server(srv.sock_path)             # 재기동 흉내 — 옛 키로도 뜬다
            assert s2.ime_show is False and s2.exit_bang is False, "대조군 — 남는 키는 읽힌다"
            s2.set_exit_bang(True)                        # 설정을 다시 쓰는 평범한 길(`_save_opts`)
            data = json.load(open(srv.opts_path, encoding="utf-8"))
            assert data["exit_bang"] is True, "대조군 — 저장이 실제로 일어났다"
            assert data["plugin_opts"]["namesync_rules"] == RULES, data["plugin_opts"]
            assert "namesync_auto" not in data and "namesync_auto" not in data["plugin_opts"], data
            # 한 번 더 — 그 파일을 읽은 다음 서버가 또 저장해도 그대로다.
            s3 = pytmux.Server(srv.sock_path)
            s3._save_opts()
            again = json.load(open(srv.opts_path, encoding="utf-8"))
            assert again["plugin_opts"]["namesync_rules"] == RULES, again["plugin_opts"]
            assert again["plugin_opts"]["ime_show"] is False
        finally:
            with contextlib.suppress(OSError):
                os.unlink(srv.opts_path)


async def test_a_very_old_top_level_rules_key_is_kept_under_plugin_opts():
    """`plugin_opts` 네임스페이스가 생기기 전 판은 규칙을 최상위 `namesync_rules` 에 썼다. `_save_opts`
    는 아는 최상위 키만 쓰므로 옮겨 쥐지 않으면 첫 저장에서 사라진다. 둘 다 있으면 `plugin_opts` 가
    이긴다(은퇴 전 판의 읽기 차례 그대로)."""
    import pytmux
    async with running_server() as (srv, _task, _sock):
        try:
            for opts, want in (
                    ({"namesync_rules": RULES}, RULES),
                    ({"namesync_rules": [{"path": "/old", "keyword": "old"}],
                      "plugin_opts": {"namesync_rules": RULES}}, RULES),
                    ({"namesync_rules": "손상된 값"}, "손상된 값")):
                with open(srv.opts_path, "w", encoding="utf-8") as f:
                    json.dump(opts, f)
                s2 = pytmux.Server(srv.sock_path)
                s2._save_opts()
                data = json.load(open(srv.opts_path, encoding="utf-8"))
                assert data["plugin_opts"]["namesync_rules"] == want, (opts, data)
            # 규칙이 없던 사용자에게 빈 칸을 지어 넣지 않는다.
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"plugin_opts": {"ime_show": False}}, f)
            s2 = pytmux.Server(srv.sock_path)
            s2._save_opts()
            data = json.load(open(srv.opts_path, encoding="utf-8"))
            assert "namesync_rules" not in data["plugin_opts"], data
        finally:
            with contextlib.suppress(OSError):
                os.unlink(srv.opts_path)


# ── ③ 걷은 이름은 어디서나 같은 안내로 답한다 ───────────────────────────────────────────────
async def test_the_namesync_notice_is_its_own_text_in_both_languages():
    assert cmdmap.RETIRED_NAMESYNC_NOTICE == KEY
    texts = dict(zip(("ko", "en"), _ko_en()))
    for lang, text in texts.items():
        assert text and text != KEY, (lang, text)
        assert "namesync" in text, (lang, text)
    assert texts["ko"] != texts["en"]
    assert texts != dict(zip(("ko", "en"), _ko_en("ccmsg.retired_rec"))), "REC 안내와 같은 글이다"


async def test_the_retired_names_answer_with_the_notice_everywhere():
    """뮤테이션: `cmdmap.RETIRED_NAMESYNC_COMMANDS` 에서 한 이름을 빼면 `retired()` 가 None 이 돼 운다 —
    그때 정본은 «모르는 명령» 으로, 서버는 «화면 스펙 없음» 으로, CLI 는 unknown 으로 떨어진다."""
    from pytmuxlib import claude as CC
    advertised = {row[0] for row in clientutil.ALL_COMMANDS}
    assert not advertised & set(RETIRED), advertised & set(RETIRED)
    assert not set(RETIRED) & set(clientutil.ALL_COMMAND_OPTIONS)
    assert not set(RETIRED) & set(clientutil.ALL_COMMAND_NOARG)
    assert not [s for s in [*clientutil.SETTINGS, *tooltable.TOOL_SETTINGS]
                if s["key"] in RETIRED or s.get("cmd") in RETIRED]
    assert set(RETIRED) == set(cmdmap.RETIRED_NAMESYNC_COMMANDS)
    assert set(cmdmap.RETIRED_NAMESYNC_COMMANDS) <= set(cmdmap.RETIRED_COMMANDS)
    for name in RETIRED:
        assert cmdmap.retired(name) == KEY, name
        assert cmdmap.to_action(name, ["on"]) is None, (name, "이름이 아직 액션으로 풀린다")
        for args in ([], ["on"], ["off"]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is True, (name, args)
            assert app.msgs == [i18n.t(KEY)], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(sess)
        sent = _capture(srv)
        for name in RETIRED:
            for action in ("plugin_cmd", "plugin_open"):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": action,
                                               "name": name, "args": ["on"]})
                assert await wait_for(lambda: sent, 2.0), (name, action)
                assert sent == [_notice()], (name, action, sent)
            assert CC.server_control(srv, sess, name, ["on"]) == i18n.t(KEY), name
            assert srv.handle_control(name + " off") == i18n.t(KEY), name
        assert not hasattr(srv, "namesync_auto") and not hasattr(srv, "set_namesync_auto")


async def test_the_canon_client_answers_the_typed_names_with_the_notice():
    """실 Textual 앱의 명령줄 — `:namesync`·`:nsync`·`:namesync-auto off` 가 편집기를 열지도 서버에
    무엇을 보내지도 않고 안내를 띄운다(`_run_command` → `clientfeatures.handle_command` 의 차례를 잰다)."""
    srv, task, sock = await server_only()
    app = make_app(sock)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            assert await wait_until(pilot, lambda: app.layout.get("active") is not None)
            for line in ("namesync", "nsync", "namesync-auto off"):
                sent, shown = [], []
                app.send_cmd = lambda action, **kw: sent.append((action, kw))
                app.display_message = lambda text, *a, **k: shown.append(text)
                depth = len(app.screen_stack)
                app._run_command(line)
                await pilot.pause(0.1)                # 부정 단언 정착 — 화면이 «안 열렸다»
                assert shown == [i18n.t(KEY)], (line, shown)
                assert not sent, (line, sent)
                assert len(app.screen_stack) == depth, (line, "화면이 열렸다")
            assert not hasattr(app, "open_namesync")
    finally:
        await teardown(srv, task, sock)


# ── ④ 혼합 판 — 옛 클라 · 옛 스냅숏 · 옛 상류 · 옛 설정 ──────────────────────────────────────
async def test_an_old_clients_namesync_actions_get_the_notice_without_a_crash():
    """옛 정본 클라의 `:namesync`(→ `namesync_get`) · 편집기 저장(→ `namesync_set`) · 설정 판의
    자동 통일 줄(→ `set_namesync_auto`). 서버는 넘어지지 않고(`running_server` 가 끝에 error.log
    트레이스백을 단언한다) 안내로 답하며, 실린 규칙을 저장하지 않는다.

    뮤테이션: `servercmd` 의 세 핸들러를 지우면 표에 없는 action 의 규약대로 조용히 무시돼 운다."""
    for action, disp in OLD_ACTIONS.items():
        assert action in _CMD_TABLE, (action, "옛 클라의 액션이 조용히 무시된다 — 안내가 없다")
        assert _CMD_TABLE[action][1] == disp, (action, _CMD_TABLE[action][1])
    async with running_server() as (srv, _task, _sock):
        try:
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"plugin_opts": {"namesync_rules": RULES}}, f)
            before = open(srv.opts_path, "rb").read()
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            sent = _capture(srv)
            new_rules = [{"host": "", "os": "", "path": "/other", "keyword": "other"}]
            for action, msg in (("namesync_get", {}),
                                ("namesync_set", {"rules": new_rules}),
                                ("namesync_set", {"rules": "x", "_req_token": "z"}),
                                ("set_namesync_auto", {"value": False}),
                                ("set_namesync_auto", {})):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": action, **msg})
                assert await wait_for(lambda: sent, 2.0), (action, msg)
                assert sent[0] == _notice(), (action, sent)
                assert not [m for m in sent if m.get("t") in ("namesync_config", "namesync_saved")], sent
                tail = [m["t"] for m in sent[1:]]
                assert tail == (["<full>"] if OLD_ACTIONS[action] == FULL else []), (action, sent)
            assert open(srv.opts_path, "rb").read() == before, "옛 클라의 요청이 opts.json 을 다시 썼다"
            st = srv._status_msg(sess, full=True)
            assert "namesync_auto" not in st, "status 에 은퇴한 칸이 실린다"
        finally:
            with contextlib.suppress(OSError):
                os.unlink(srv.opts_path)


async def test_a_key_from_the_retired_rule_editor_gets_the_notice_and_closes_that_screen():
    """은퇴 전 판 GUI 가 규칙 편집기(`namesync` · 그 폼/물음 `namesync-form`)를 띄운 채 새 서버에 붙어
    그 판에서 키를 보낸다(`plugin_action`). 서버는 안내 하나로 답하고 그 판을 걷는다 — 죽은 판이 남아
    키마다 «화면 스펙 없음» 경고를 띄우지 않게. 실린 `do`·`input` 은 읽지 않는다(저장하지 않는다).

    뮤테이션: `cmdmap.RETIRED_NAMESYNC_SCREENS` 에서 id 하나를 빼면 `retired_screen()` 이 None 이 돼 운다."""
    assert set(cmdmap.RETIRED_NAMESYNC_SCREENS) == {"namesync", "namesync-form"}
    async with running_server() as (srv, _task, _sock):
        try:
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"plugin_opts": {"namesync_rules": RULES}}, f)
            before = open(srv.opts_path, "rb").read()
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            sent = _capture(srv)
            for sid in cmdmap.RETIRED_NAMESYNC_SCREENS:
                assert cmdmap.retired_screen(sid) == KEY, sid
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_action", "id": sid,
                                               "do": "apply", "row": 0, "input": "/other"})
                assert await wait_for(lambda: len(sent) >= 2, 2.0), (sid, sent)
                assert sent == [_notice(), {"t": "plugin_screen_close", "id": sid}], (sid, sent)
            assert open(srv.opts_path, "rb").read() == before, "은퇴한 판의 키가 opts.json 을 다시 썼다"
        finally:
            with contextlib.suppress(OSError):
                os.unlink(srv.opts_path)


async def test_the_retirement_tables_are_one_frame_shared_by_every_retired_feature():
    """은퇴한 기능은 **한 틀**로 답한다(pytmux-930 REC · 1057 파일 관리자 · 1056 이름 동기화) — 이름은
    `RETIRED_COMMANDS` · 화면 id 는 `RETIRED_SCREENS` · 옛 요청 액션은 `RETIRED_REQUESTS` 한 벌이고,
    칸마다 **제 기능의 안내 열쇠**다. 표가 서로 겹치거나(뒤의 것이 앞의 이름을 덮는다) 열쇠가 섞이면 운다."""
    parts = {
        "commands": (cmdmap.RETIRED_COMMANDS, [cmdmap.RETIRED_REC_COMMANDS, cmdmap.RETIRED_MDIR_COMMANDS,
                                               cmdmap.RETIRED_NAMESYNC_COMMANDS]),
        "screens": (cmdmap.RETIRED_SCREENS, [cmdmap.RETIRED_MDIR_SCREENS, cmdmap.RETIRED_NAMESYNC_SCREENS]),
        "requests": (cmdmap.RETIRED_REQUESTS, [cmdmap.RETIRED_MDIR_REQUESTS, cmdmap.RETIRED_NAMESYNC_REQUESTS]),
    }
    for what, (whole, tables) in parts.items():
        assert sum(len(t) for t in tables) == len(whole), (what, "은퇴 표끼리 이름이 겹친다")
        for table in tables:
            assert len(set(table.values())) == 1, (what, table)
            for name, key in table.items():
                assert whole[name] == key and i18n.t(key) != key, (what, name, key)
    assert {cmdmap.RETIRED_REC_NOTICE, cmdmap.RETIRED_MDIR_NOTICE, cmdmap.RETIRED_NAMESYNC_NOTICE} == set(
        cmdmap.RETIRED_COMMANDS.values()), "기능마다 제 안내가 아니다"
    for name, key in cmdmap.RETIRED_NAMESYNC_REQUESTS.items():
        assert cmdmap.retired_request(name) == key == KEY and name in _CMD_TABLE, name
    assert set(cmdmap.RETIRED_NAMESYNC_REQUESTS) == set(OLD_ACTIONS)
    # 대조군 — 표 밖의 이름·id·액션은 은퇴가 아니다(안내가 모든 것을 삼키지 않는다).
    assert cmdmap.retired("ncd") is None and cmdmap.retired_screen("ncd") is None
    assert cmdmap.retired_screen("NameSync") is None and cmdmap.retired_request("request_tree") is None
    assert cmdmap.retired_screen(None) is None and cmdmap.retired_request(5) is None


async def test_an_old_restart_snapshot_with_ns_fields_restores_cleanly():
    """새 서버 ← 옛 스냅숏: 패널의 `plugin_state` 에 `_ns_synced`·`_ns_last_kw` 가 남아 있어도
    복원이 깨지지 않고, 그 칸은 패널에 서지 않으며 다음 스냅숏에 실리지 않는다. 같은 스냅숏의
    다른 기능 칸(프롬프트 이력)은 그대로 읽힌다."""
    from pytmuxlib.model import Pane
    old = Pane(-1, -1, 20, 5).export_state()
    old["plugin_state"] = dict(old.get("plugin_state") or {},
                               _ns_synced=True, _ns_last_kw="proj", _cc_titled="proj",
                               _ph_history=["first"], _ph_ids=[0], _ph_next_id=1)
    old["_pending_rename"] = "proj"                  # 코어 칸 — 탭 이름 바꾸기의 보류분은 남는 기능이다
    p = Pane(-1, -1, 20, 5)
    p.import_state(old)
    assert p._ph_history == ["first"], "대조군 — 같은 스냅숏의 남는 칸은 읽힌다"
    assert p._pending_rename == "proj"
    for gone in ("_ns_synced", "_ns_last_kw", "_cc_titled"):
        assert not hasattr(p, gone), gone
    state = p.export_state()
    assert not [k for k in state["plugin_state"] if k.startswith("_ns_") or k == "_cc_titled"], \
        state["plugin_state"].keys()
    # 새 셸(respawn)도 그 칸을 되살리지 않는다.
    p.reinit(-1, -1, 20, 5)
    assert not hasattr(p, "_ns_synced") and not hasattr(p, "_ns_last_kw")


async def test_an_old_upstreams_namesync_auto_field_is_dropped():
    """옛 상류의 status 에 실려 오는 `namesync_auto`(그 서버의 설정값)는 누적하지 않는다 — 원격
    보기의 하류 클라로 흘러가지 않는다. 로컬 권위 키 목록에서도 빠졌다."""
    from pytmuxlib import serverremote
    assert "namesync_auto" not in serverremote._LOCAL_AUTHORITY_STATUS_KEYS
    async with running_server() as (srv, _task, _sock):
        link = types.SimpleNamespace(last_status={})
        srv._merge_upstream_status(link, {"t": "status", "ime_show": True, "namesync_auto": False})
        assert "namesync_auto" not in link.last_status, link.last_status
        assert link.last_status["ime_show"] is True, "대조군 — 남는 칸은 받는다"


async def test_an_old_disabled_plugins_entry_migrates_nothing():
    """옛 opts.json 의 `disabled_plugins: ["claude-name-sync"]` — 끌 기능이 없으니 이관할 값도 없다.
    `namesync_auto` 를 지어 쓰지 않고 «이관함» 목록에도 올리지 않는다(같은 줄의 다른 이름은 이관된다)."""
    from pytmuxlib import serverpersist as sp
    assert "claude-name-sync" not in sp.DISABLED_PLUGIN_MIGRATION
    opts = {"disabled_plugins": ["claude-name-sync", "claude-exit-bang"]}
    assert sp.migrate_disabled_plugins(opts) is True
    assert "namesync_auto" not in opts and opts["exit_bang"] is False, opts
    assert opts[sp.MIGRATED_KEY] == ["claude-exit-bang"], opts


# ── ⑤ 걷은 자리 ─────────────────────────────────────────────────────────────────────────
async def test_the_namesync_package_and_its_hooks_are_gone():
    assert importlib.util.find_spec("pytmuxlib.claude.namesync") is None
    assert not os.path.exists(os.path.join(_ROOT, "pytmuxlib", "claude", "namesync"))
    assert not [m for m in features.FEATURE_PACKAGES if "namesync" in m]
    from pytmuxlib import claude as CC
    from pytmuxlib import featurecalls_life, featurecalls_screens
    from pytmuxlib.claude import sessionrestore
    from pytmuxlib.server import Server
    assert "namesync_auto" not in Server._PERSISTED_OPT_KEYS
    assert "namesync-auto" not in Server._ONOFF_CONTROLS
    assert not hasattr(Server, "set_namesync_auto")
    assert not hasattr(featurecalls_io, "namesync_request")
    assert not hasattr(sessionrestore, "namesync")
    # SessionStart 훅 표식(`OSC 777 pytmux;cc-title`)을 읽던 것은 이름 동기화뿐이었다.
    assert not hasattr(CC, "pane_osc"), "claude 의 cc-title 관찰자가 남아 있다"
    assert "claude-name-sync" not in featurecalls_screens._MODULES
    assert not [k for k in (*featurecalls_screens.SCREEN_BY_NAME, *featurecalls_screens.SCREEN_BY_ID)
                if "namesync" in k or k == "nsync"]
    assert not [n for n in dir(featurecalls_life) if "namesync" in n]
    # 편집기의 글(`nsync.*`)과 저장 알림(`nsmsg.saved`)은 카탈로그에 없다 — 은퇴 안내 하나만 남는다.
    for lang in ("ko", "en"):
        left = sorted(k for k in i18n._CATALOG[lang]
                      if "namesync" in k or k.startswith(("nsync.", "nsmsg.")))
        assert left == [KEY], (lang, left)


async def test_a_real_pane_ignores_the_old_cc_title_mark():
    """옛 SessionStart 훅의 띠 안 표식이 다시 와도 패널에 아무 칸도 서지 않는다. 같은 관찰자의 남은
    몫(blocks 의 OSC 7 → cwd)은 그대로 닿는다."""
    import base64
    from pytmuxlib import featurecalls_life as fc
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        kw = base64.b64encode("제목".encode()).decode()
        pane.feed(f"\x1b]777;pytmux;cc-title;{pane.pane_key};{kw}\x1b\\".encode())
        pane.feed(b"\x1b]7;file://host/tmp/p1056\x1b\\")
        assert not hasattr(pane, "_cc_titled")
        cwd = fc.pane_cwd(pane)
        assert cwd and cwd.replace("\\", "/").endswith("/tmp/p1056"), cwd


async def test_the_gui_retired_table_and_translation_carry_the_namesync_names():
    """GUI 쪽 — 같은 이름을 `RETIRED_NAMESYNC_COMMANDS` 로 받아 안내를 띄우고, 그 글의 영문 짝이 있다.
    (표 전체의 정본 대조는 Rust `category_conformance` · 픽스처 `client_cmds.json` 의 `retired` 칸.)"""
    cmdline = os.path.join(_ROOT, "client", "crates", "base", "src", "cmdline.rs")
    en_server = os.path.join(_ROOT, "client", "crates", "base", "src", "i18n", "en_server.rs")
    if not os.path.exists(cmdline):
        from run import skip
        skip("client/ 가 없는 트리(python-tui 미러)")
        return
    src = open(cmdline, encoding="utf-8").read()
    block = src[src.index("pub const RETIRED_NAMESYNC_COMMANDS"):]
    block = block[:block.index("];")]
    for name in RETIRED:
        assert f'"{name}"' in block, name
    ko, en = _ko_en()
    assert f'"{ko}"' in src, "GUI 의 안내 원문이 정본과 다르다"
    assert f'"{en}"' in open(en_server, encoding="utf-8").read(), en

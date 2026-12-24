"""pytmux-1057 — Mdir III 풍 파일 관리자(`:mdir` · `:m`)를 걷은 뒤.

파일 관리자는 다열 판 · 태그 · 복사/이동/삭제/이름 변경/새 디렉터리 · 보기 · 압축 보기를 가졌고,
서버가 **파일시스템을 고쳤다**(`request_mdir_op`). 걷은 뒤 이 파일이 재는 것:

- **은퇴한 이름은 조용히 죽지 않는다** — `mdir`·`m` 은 정본 클라 · 서버(`plugin_cmd` · `plugin_open`) ·
  CLI(`handle_control`) 어디서나 **같은 안내**(`ccmsg.retired_mdir`)로 답한다. 별칭 `m` 이 다른
  명령의 접두로 풀리지 않는다(안내가 이긴다).
- **옛 판 클라의 와이어도 안내로 답한다** — `request_mdir_list/_op/_view/_arc` 와 그 판들의
  `plugin_action`(`mdir`·`mdir-arc`·`mdir-ow`)에 서버는 넘어지지 않고(`running_server` 가 끝에
  error.log 트레이스백을 단언한다) 안내 하나로 답한다. 옛 `mdir_*` 꼴로는 답하지 않는다(그러면 옛
  클라가 빈 판을 연다).
- ☠ **파일시스템에 아무 일도 없다** — `request_mdir_op` 가 삭제·이동·복사·이름 변경·새 디렉터리를
  실어 와도 임시 디렉터리의 목록·내용이 그대로다.
- **저장된 것은 지우지 않는다** — 연결 보관함(`plugin_state`)과 `opts.json` 의 `plugin_opts` 에 남은
  mdir 것은 그대로 둔다.
- **`:ncd` 는 산다** — 트리가 열리고 `Enter` 가 패널에 `cd` 를 친다.

뮤테이션(실측은 이 이슈의 보고에): `cmdmap.RETIRED_MDIR_COMMANDS` 에서 이름을 빼면 이름 시험이 운다 ·
`servercmd` 의 `request_mdir_op` 줄을 지우면(= 조용한 무시) 와이어 시험이 운다 · 그 핸들러가 실린
경로를 지우게 되살리면 파일시스템 시험이 운다 · ncd 의 `into` 가 `cd` 를 안 치면 ncd 시험이 운다.
"""
import importlib.util
import json
import os
import tempfile

import harness
from harness import running_server, wait_for

from pytmuxlib import clientfeatures, features, i18n, tooltable
from pytmuxlib.claude import cmdmap
from pytmuxlib.servercmd import _CMD_TABLE, HANDLED

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "ccmsg.retired_mdir"
RETIRED = ("mdir", "m")
SCREENS = ("mdir", "mdir-arc", "mdir-ow")
REQUESTS = ("request_mdir_list", "request_mdir_op", "request_mdir_view", "request_mdir_arc")
#: 옛 정본 클라가 그 요청의 회신으로 받던 프레임 — 이 꼴로 답하면 은퇴한 판이 되살아난다.
OLD_REPLIES = ("mdir_list", "mdir_result", "mdir_view", "mdir_arc", "mdir_conflict")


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
    """그 서버가 클라에게 보내는 것을 전부 모은다(`_send_to` · 재동기 `_send_full`)."""
    sent = []

    async def _to(c, obj):
        sent.append(obj)
        return True

    async def _full(c, **_k):
        sent.append({"t": "<full>"})
    srv._send_to = _to
    srv._send_full = _full
    return sent


def _snapshot(root):
    """`root` 아래 (상대경로 → 디렉터리면 None · 파일이면 내용). 임시 디렉터리 전용."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs:
            out[os.path.relpath(os.path.join(d, n), root)] = None
        for n in files:
            p = os.path.join(d, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = f.read()
    return out


def _mktree(td):
    os.makedirs(os.path.join(td, "sub", "deep"))
    os.makedirs(os.path.join(td, "dst"))
    for rel, body in (("a.txt", b"alpha"), ("b.txt", b"beta"),
                      (os.path.join("sub", "c.txt"), b"gamma"),
                      (os.path.join("sub", "deep", "d.txt"), b"delta")):
        with open(os.path.join(td, rel), "wb") as f:
            f.write(body)


# ── ① 은퇴한 이름은 어디서나 같은 안내로 답한다 ─────────────────────────────────────────────
async def test_the_mdir_notice_is_its_own_text_in_both_languages():
    assert cmdmap.RETIRED_MDIR_NOTICE == KEY
    texts = dict(zip(("ko", "en"), _ko_en()))
    for lang, text in texts.items():
        assert text and text != KEY, (lang, text)
        assert "mdir" in text and "ncd" in text, (lang, text)   # 무엇이 갔고 무엇이 남았나
    assert texts["ko"] != texts["en"]
    assert texts["ko"] != _ko_en("ccmsg.retired_rec")[0], "REC 안내를 빌려 쓴다"


async def test_the_retired_names_answer_with_the_notice_everywhere():
    """뮤테이션: `cmdmap.RETIRED_MDIR_COMMANDS` 에서 한 이름을 빼면 `retired()` 가 None 이 돼 운다 —
    그때 정본은 «모르는 명령» 으로, 서버는 «화면 스펙 없음» 으로, CLI 는 unknown 으로 떨어진다."""
    from pytmuxlib import claude as CC
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    assert not advertised & set(RETIRED), advertised & set(RETIRED)
    assert not set(RETIRED) & set(tooltable.TOOL_COMMAND_OPTIONS)
    assert not set(RETIRED) & set(tooltable.TOOL_NOARG)
    assert set(RETIRED) == set(cmdmap.RETIRED_MDIR_COMMANDS)
    assert set(cmdmap.RETIRED_COMMANDS) >= set(RETIRED) | {"capture-output"}, "REC 가 표에서 밀려났다"
    for name in RETIRED + ("MDIR", " M "):
        assert cmdmap.retired(name) == KEY, name
        assert cmdmap.to_action(name, []) is None, (name, "이름이 아직 액션으로 풀린다")
        for args in ([], ["some-dir"], ["on"]):
            app = _App()
            assert clientfeatures.handle_command(app, name.strip().lower(), args) is True, (name, args)
            assert app.msgs == [i18n.t(KEY)], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(sess)
        sent = _capture(srv)
        for name in RETIRED:
            for action in ("plugin_cmd", "plugin_open"):
                for args in ([], ["some-dir"]):
                    sent.clear()
                    await srv._handle_cmd(client, {"t": "cmd", "action": action,
                                                   "name": name, "args": args})
                    assert await wait_for(lambda: sent, 2.0), (name, action)
                    assert sent == [_notice()], (name, action, sent)
            assert CC.server_control(srv, sess, name, []) == i18n.t(KEY), name
            assert srv.handle_control(name) == i18n.t(KEY), name
            assert srv.handle_control(name + " some-dir") == i18n.t(KEY), name


async def test_the_alias_m_does_not_shadow_the_commands_that_start_with_m():
    """별칭 `m` 은 **그 글자 하나**일 때만 은퇴 안내다 — `m` 으로 시작하는 산 이름은 그대로 산다."""
    from pytmuxlib import clientutil
    alive = sorted({row[0].split()[0] for row in clientutil.COMMANDS if row[0].startswith("m")})
    assert alive, "대조군이 비었다 — `m` 으로 시작하는 명령이 하나도 없다"
    for name in alive:
        assert cmdmap.retired(name) is None, name
    for name in ("ncd", "nc", "p4-changes"):
        assert cmdmap.retired(name) is None, name


# ── ② 옛 판 클라의 와이어 ─────────────────────────────────────────────────────────────────
async def test_an_old_clients_mdir_requests_get_the_notice_and_nothing_else():
    """옛 정본 클라의 `:mdir` 와 그 판 안의 조작이 보내는 `request_mdir_*` — 서버는 안내 **하나**로
    답한다. 옛 `mdir_*` 프레임이 나가면 그 클라가 빈 판을 열거나 목록을 다시 청한다.

    뮤테이션: `servercmd` 에서 `@_cmd("request_mdir_op", …)` 줄을 지우면 표에 없는 action 이 돼
    조용히 무시된다 → `sent` 가 비어 운다."""
    for action in REQUESTS:
        assert action in _CMD_TABLE, f"{action}: 옛 클라의 액션이 조용히 무시된다 — 안내가 없다"
        assert _CMD_TABLE[action][1] is HANDLED, (action, _CMD_TABLE[action])
        assert cmdmap.retired_request(action) == KEY, action
    assert cmdmap.retired_request("request_ncd") is None
    with tempfile.TemporaryDirectory(prefix="pytmux-1057-wire-") as td:
        _mktree(td)                      # ⛔ 실리는 경로는 전부 이 임시 디렉터리 안이다
        before = _snapshot(td)
        j = lambda *p: os.path.join(td, *p)                         # noqa: E731
        async with running_server() as (srv, _task, _sock):
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            client.plugin_state = {"mdir": {"path": td, "tags": [j("a.txt")]}}
            kept = json.loads(json.dumps(client.plugin_state))
            sent = _capture(srv)
            bodies = {
                "request_mdir_list": ({"path": td}, {"path": None}, {}),
                "request_mdir_op": ({"op": "bogus", "src": [j("a.txt")]}, {"op": "bogus"}, {}),
                "request_mdir_view": ({"path": j("a.txt")}, {}),
                "request_mdir_arc": ({"path": j("no-such.zip"), "sub": ""}, {}),
            }
            for action in REQUESTS:
                for body in bodies[action]:
                    sent.clear()
                    await srv._handle_cmd(client, {"t": "cmd", "action": action, **body})
                    assert await wait_for(lambda: sent, 2.0), (action, body)
                    assert sent == [_notice()], (action, body, sent)
                    assert not [m for m in sent if m.get("t") in OLD_REPLIES], sent
            assert client.plugin_state == kept, "연결 보관함의 mdir 것을 건드렸다"
        assert _snapshot(td) == before


async def test_a_key_from_an_old_mdir_panel_gets_the_notice_and_the_panel_closes():
    """은퇴 전 판을 띄운 채 새 서버에 붙은 클라가 그 판에서 키를 누른다(`plugin_action`). 안내로
    답하고 그 판을 걷는다 — 죽은 판이 남아 키마다 같은 안내를 띄우지 않게."""
    for sid in SCREENS:
        assert cmdmap.retired_screen(sid) == KEY, sid
    for sid in ("ncd", "MDIR", "mdir ", "", None, 7, ["mdir"]):
        assert cmdmap.retired_screen(sid) is None, sid      # 글자 그대로만 — 느슨히 맞추지 않는다
    with tempfile.TemporaryDirectory(prefix="pytmux-1057-key-") as td:
        _mktree(td)                      # ⛔ 실리는 경로는 전부 이 임시 디렉터리 안이다
        before = _snapshot(td)
        async with running_server() as (srv, _task, _sock):
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            sent = _capture(srv)
            for sid in SCREENS:
                for do in ("into", "delete", "apply", "close", ""):
                    sent.clear()
                    await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_action",
                                                   "id": sid, "do": do, "row": 0,
                                                   "input": os.path.join(td, "a.txt")})
                    assert await wait_for(lambda: len(sent) >= 2, 2.0), (sid, do, sent)
                    assert sent == [_notice(), {"t": "plugin_screen_close", "id": sid}], \
                        (sid, do, sent)
        assert _snapshot(td) == before


async def test_in_a_remote_view_the_old_requests_are_answered_here_not_relayed():
    """페더레이션 — 원격 탭을 보는 옛 판 하류가 `request_mdir_*` 를 보내도 상류로 넘기지 않는다
    (중계 목록에서 걷었다). 이 서버가 제 손으로 안내한다."""
    from pytmuxlib import serverremote
    for action in REQUESTS:
        assert action not in serverremote._REMOTE_RELAY_ACTIONS, action
        assert action not in serverremote._RELAY_ACTIONS_BEFORE_CAPS, action
    assert "split" in serverremote._REMOTE_RELAY_ACTIONS, "대조군 — 산 action 은 중계된다"
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(sess)
        client.remote_view = "probe-host"
        sent = _capture(srv)
        relayed = []
        srv.remote_relay = lambda c, m: relayed.append(m) or True
        for action in REQUESTS:
            sent.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": action})
            assert await wait_for(lambda: sent, 2.0), action
            assert sent == [_notice()], (action, sent)
        assert relayed == [], relayed
        await srv._handle_cmd(client, {"t": "cmd", "action": "split", "dir": "h"})
        assert [m.get("action") for m in relayed] == ["split"], "대조군 — 중계 길이 살아 있다"
        assert client.remote_view == "probe-host", "원격 보기가 풀렸다"


# ── ③ 파일시스템에 아무 일도 없다 ───────────────────────────────────────────────────────────
async def test_an_old_clients_file_operations_touch_nothing_on_disk():
    """☠ 종전의 `request_mdir_op` 는 **실제로 지우고 옮겼다**. 은퇴한 뒤에는 같은 프레임이 와도
    임시 디렉터리의 목록·내용이 한 바이트도 안 바뀐다 — 판의 키(`plugin_action`)로 와도 같다.

    뮤테이션: `_cmd_request_mdir_op` 가 `msg["src"]` 를 지우게 되살리면 `a.txt` 가 사라져 운다."""
    with tempfile.TemporaryDirectory(prefix="pytmux-1057-") as td:
        _mktree(td)                      # ⛔ 실리는 경로는 전부 이 임시 디렉터리 안이다
        before = _snapshot(td)
        assert before and before["a.txt"] == b"alpha", before
        j = lambda *p: os.path.join(td, *p)                         # noqa: E731
        ops = (
            {"op": "delete", "src": [j("a.txt"), j("sub")]},
            {"op": "delete", "src": [j("a.txt")], "confirmed": True},
            {"op": "move", "src": [j("b.txt")], "dst": j("dst")},
            {"op": "copy", "src": [j("a.txt")], "dst": j("dst"), "overwrite": True},
            {"op": "rename", "src": [j("a.txt")], "dst": "z.txt"},
            {"op": "mkdir", "src": [], "dst": j("new-dir")},
            {"op": "mkdir", "path": j("new-dir-2"), "name": "new-dir-2"},
        )
        async with running_server() as (srv, _task, _sock):
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            sent = _capture(srv)
            for op in ops:
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": "request_mdir_op", **op})
                assert await wait_for(lambda: sent, 2.0), op
                assert sent == [_notice()], (op, sent)
                assert _snapshot(td) == before, f"{op}: 은퇴한 조작이 파일시스템을 건드렸다"
            for sid, do in (("mdir", "delete"), ("mdir", "newdir"), ("mdir-ow", "apply"),
                            ("mdir", "move"), ("mdir-arc", "into")):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_action", "id": sid,
                                               "do": do, "row": 0, "input": j("a.txt"),
                                               "state": {"cwd": td, "tagged": [j("b.txt")]}})
                assert await wait_for(lambda: len(sent) >= 2, 2.0), (sid, do)
                assert _snapshot(td) == before, f"{sid}/{do}: 은퇴한 판의 키가 파일시스템을 건드렸다"
            for line in ("mdir " + td, "m " + j("a.txt")):
                assert srv.handle_control(line) == i18n.t(KEY), line
                assert _snapshot(td) == before, line
        assert _snapshot(td) == before


# ── ④ 저장된 것은 지우지 않는다 ─────────────────────────────────────────────────────────────
async def test_saved_mdir_leftovers_are_left_alone():
    """`opts.json` 의 `plugin_opts` 밑에 mdir 이름의 칸이 남아 있어도(손으로 넣었든 옛 판이든) 읽어
    이어 쓴다 — 은퇴는 사용자의 저장물을 치우는 일이 아니다. REC 의 `capture` 는 «읽고 버리는» 쪽이라
    (켜 두면 기록하던 옵션) 대조군으로 둔다."""
    from pytmuxlib import server as server_mod
    assert "mdir" not in server_mod._RETIRED_PLUGIN_OPTS, server_mod._RETIRED_PLUGIN_OPTS
    assert "capture" in server_mod._RETIRED_PLUGIN_OPTS, "대조군 — REC 옵션은 버린다"
    async with running_server() as (srv, _task, _sock):
        srv.ensure_default_session(80, 24)
        srv._plugin_opts_carry["mdir"] = {"hidden": True, "sort": "ext"}
        srv._save_opts()
        with open(srv.opts_path, encoding="utf-8") as f:
            saved = json.load(f)
        assert (saved.get("plugin_opts") or {}).get("mdir") == {"hidden": True, "sort": "ext"}, saved
    # 옛 재시작 스냅숏의 패널에 mdir 이름의 칸이 있어도 읽다가 넘어지지 않는다.
    from pytmuxlib.model import Pane
    state = Pane(-1, -1, 20, 5).export_state()
    state["plugin_state"] = dict(state.get("plugin_state") or {}, mdir={"path": "gone"})
    pane = Pane(-1, -1, 20, 5)
    pane.import_state(state)


# ── ⑤ `:ncd` 는 산다 ───────────────────────────────────────────────────────────────────────
async def test_ncd_still_opens_its_tree_and_enter_types_the_cd():
    """파일 관리자의 `F10` 이 빌려 쓰던 «자리만 고르는 트리» 는 걷었다. `:ncd` 자체는 그대로다 —
    실 서버에서 트리가 열리고, 고른 줄에서 `Enter`(`into`)가 그 패널에 `cd` 를 치고 판을 닫는다.

    뮤테이션: `ncd` 의 `into` 갈래에서 `pane.pty.write` 를 빼면 `typed` 가 비어 운다."""
    assert "pytmuxlib.ncd" in features.FEATURE_PACKAGES
    assert {"ncd", "nc"} & {row[0] for row in tooltable.TOOL_COMMANDS}, "ncd 가 광고에서 빠졌다"
    assert cmdmap.retired("ncd") is None
    with tempfile.TemporaryDirectory(prefix="pytmux-1057-ncd-") as td:
        target = os.path.join(td, "into-here")
        os.makedirs(target)
        async with running_server() as (srv, _task, _sock):
            sess = srv.ensure_default_session(80, 24)
            client = _client(sess)
            sent = _capture(srv)
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_open",
                                           "name": "ncd", "args": []})
            assert await wait_for(lambda: sent, 4.0), "ncd 가 답이 없다"
            spec = sent[-1]
            assert (spec.get("t"), spec.get("id")) == ("plugin_screen", "ncd"), spec
            assert spec.get("rows"), "트리가 비었다"
            assert spec["keys"].get("enter") == "into", spec["keys"]
            pane = sess.active_window.active_pane
            typed = []
            real_write = pane.pty.write
            pane.pty.write = lambda data: typed.append(bytes(data))
            try:
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_action", "id": "ncd",
                                               "do": "into", "row": 0, "input": target})
                assert await wait_for(lambda: sent, 4.0), "into 가 답이 없다"
            finally:
                pane.pty.write = real_write
            assert sent[-1] == {"t": "plugin_screen_close", "id": "ncd"}, sent
            text = b"".join(typed).decode("utf-8")
            assert text.startswith("cd ") and target in text and text.endswith("\r"), text


# ── ⑥ 걷은 자리 ─────────────────────────────────────────────────────────────────────────
async def test_the_mdir_package_and_its_surface_are_gone():
    assert importlib.util.find_spec("pytmuxlib.mdir") is None
    assert not os.path.exists(os.path.join(_ROOT, "pytmuxlib", "mdir"))
    assert "pytmuxlib.mdir" not in features.FEATURE_PACKAGES
    from pytmuxlib import featurecalls_screens as fs
    owned = {n for row in fs.SCREEN_OWNERS for n in (row[0], *row[1], *row[2])}
    assert "ncd" in owned and not [n for n in owned if n in RETIRED or n.startswith("mdir")], owned
    assert not hasattr(fs, "SCREEN_CLOSED") and not hasattr(fs, "plugin_screen_closed")
    for row in tooltable.TOOL_COMMANDS:
        assert row[0] not in RETIRED, row
    assert not [k for k in tooltable.TOOL_DESC_EN if k in RETIRED]
    for meth in ("request_mdir_list", "request_mdir_op", "request_mdir_view", "request_mdir_arc"):
        assert not hasattr(clientfeatures.FeatureAppMixin, meth), meth
    # 정본 클라는 옛 서버가 `mdir_*` 프레임을 보내도 판을 열지 않는다(받는 손이 없다).
    for t in OLD_REPLIES:
        app = _App()
        clientfeatures.handle_message(app, {"t": t, "path": "x", "rows": []})
        assert not app.opened, (t, app.opened)
    # 서버가 가진 다열 판·줄 태그는 mdir 만 썼다 — 남은 태그는 ncd 의 «지금 자리» 하나다.
    with open(os.path.join(_ROOT, "pytmuxlib", "spec", "row_tags.json"), encoding="utf-8") as f:
        assert json.load(f)["tags"] == {"cwd": "#ffff55"}


async def test_the_gui_and_the_rust_server_carry_the_same_retirement():
    """GUI 는 같은 이름을 `RETIRED_MDIR_COMMANDS` 로 받아 제 손으로 안내하고, Rust 서버는 같은 이름·
    판 id·요청을 같은 글로 답한다. (행동 대조는 Rust `category_conformance` · `cmd_dispatch` ·
    `core_features` 와 블랙박스 `test_blackbox_cmd_table` — 여기서는 표가 갈리지 않았는지만 본다.)"""
    base = os.path.join(_ROOT, "client", "crates")
    cmdline = os.path.join(base, "base", "src", "cmdline.rs")
    if not os.path.exists(cmdline):
        from run import skip
        skip("client/ 가 없는 트리(python-tui 미러)")
        return
    ko, en = _ko_en()
    src = open(cmdline, encoding="utf-8").read()
    block = src[src.index("pub const RETIRED_MDIR_COMMANDS"):]
    block = block[:block.index("];")]
    for name in RETIRED:
        assert f'"{name}"' in block, name
    assert f'"{ko}"' in src, "GUI 의 안내 원문이 정본과 갈렸다"
    en_server = open(os.path.join(base, "base", "src", "i18n", "en_server.rs"), encoding="utf-8").read()
    assert f'("{ko}", "{en}")' in en_server
    names = open(os.path.join(base, "server", "src", "cmd", "names.rs"), encoding="utf-8").read()
    assert f'key: "{KEY}"' in names and f'en: "{en}"' in names
    for sid in SCREENS:
        assert f'"{sid}"' in names, sid
    for action in REQUESTS:
        assert f'"{action}"' in names, action
    assert not os.path.exists(os.path.join(base, "server", "src", "features", "mdir"))


_ = harness  # (경로 설정)

"""pytmux-930 — 출력 캡처(REC)·replay 를 걷은 뒤.

REC 는 패널 PTY 출력을 날것 그대로 `captures/<머신>/…log(.gz)` 에 쓰고 하단 상태줄에 «REC» 배지를
세웠다. replay(`pytmuxlib/replay.py` · `pytmux.py record|replay`)는 그 파일을 다시 그렸다. 둘을
걷은 뒤 이 파일이 재는 것:

- **아무것도 기록하지 않는다** — 옛 opts.json 에 `capture: true` 가 켜져 있어도(`plugin_opts` 밑이든
  최상위든), 옛 override `PYTMUX_CAPTURE_DIR` 가 서 있어도, 격리한 `PYTMUX_HOME` 아래에도 그 override
  자리에도 캡처 디렉터리·파일이 생기지 않는다. 저장소의 `captures/` 는 **목록·수정 시각만** 본다
  (⛔ 내용은 읽지 않는다 — 다른 머신의 실 화면 기록이 있을 수 있는 자리다).
- 옛 `capture` 옵션은 **읽고 버린다**(다음 저장에서 사라진다).
- 걷은 이름(`capture-output`·`capture-toggle`·`replay`·`record`)은 정본 클라 · 서버(`plugin_cmd` ·
  `plugin_open`) · CLI(`handle_control` · `pytmux.py record|replay`) 에서 **같은 안내**
  (`ccmsg.retired_rec` — 토큰 묶음의 안내와 다른 제 문구)로 답한다. GUI 는 같은 표
  (`base::cmdline::RETIRED_COMMANDS`)로 서버의 안내를 받는다(그 대조는 Rust `category_conformance`).
- 혼합 판: 옛 클라의 `set_capture` 는 넘어지지 않고 안내로 답한다 · 옛 상류의 `capture*` 칸과 rec
  배지는 다운스트림이 버린다.

뮤테이션(실측은 이 이슈의 보고에): 캡처 쓰기를 되살리면 ① 이 운다 · `cmdmap.RETIRED` 에서 이름을
빼면 안내 시험이 운다 · `server._RETIRED_PLUGIN_OPTS` 의 pop 을 지우면 옵션 시험이 운다.
"""
import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types

import harness
from harness import running_server, server_only, teardown, wait_for

from pytmuxlib import clientfeatures, features, i18n, tooltable
from pytmuxlib.claude import cmdmap
from pytmuxlib.servercmd import _CMD_TABLE

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "ccmsg.retired_rec"
RETIRED = ("capture-output", "capture-toggle", "replay", "record")
GONE_STATUS = ("capture", "capture_path", "capture_size")
#: 옛 캡처 파일명은 세션·탭 이름을 실었다(`<날짜>_<시각>_<세션>_<탭>_p<패널>.log`) — 이 표식으로 «내 것» 을 가른다.
MARK = "rec930probe"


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


def _listing(root, depth=2):
    """`root` 아래 (상대경로 → (mtime_ns, 크기)) — **stat 만** 한다(⛔ 내용을 열지 않는다)."""
    out = {}
    if not os.path.isdir(root):
        return out

    def walk(d, level):
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            rel = os.path.relpath(e.path, root)
            out[rel] = (st.st_mtime_ns, st.st_size)
            if level < depth and e.is_dir(follow_symlinks=False):
                walk(e.path, level + 1)
    walk(root, 1)
    return out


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


def _names_under(root):
    """`root` 아래 모든 이름(디렉터리·파일) — 스크래치 홈 전용(내 것만 있다)."""
    got = []
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            got.append(os.path.relpath(os.path.join(d, n), root))
    return got


# ── ① 아무것도 기록하지 않는다 ───────────────────────────────────────────────────────────
_CHILD = r'''
import asyncio, json, os, sys
root = sys.argv[1]
mark = sys.argv[2]
sys.path.insert(0, root)
from pytmuxlib import ipc
home = os.path.abspath(os.environ["PYTMUX_HOME"])
# ⛔ 띄우기 전에 «어디에 쓸 것인가» 를 묻는다(CLAUDE.md · pytmux-508) — 스크래치 밖이면 안 띄운다.
sd = os.path.abspath(ipc.default_state_dir())
if not sd.startswith(home + os.sep):
    print("NOT-ISOLATED " + sd)
    sys.exit(3)
import pytmux
ep = ipc.default_endpoint()          # 기본 엔드포인트 — 옛 REC 가 «프로젝트 captures/» 로 가던 갈래
opts_path = os.path.abspath(pytmux.Server(ep).opts_path)
if not opts_path.startswith(home + os.sep):
    print("NOT-ISOLATED " + opts_path)
    sys.exit(3)
with open(opts_path, "w", encoding="utf-8") as f:
    json.dump({"capture": True, "plugin_opts": {"capture": True}}, f)


async def main():
    srv = pytmux.Server(ep)          # 옛 «캡처 켬» 으로 기동 — listen 은 안 한다(엔드포인트 파일 0)
    # start() 를 안 거치므로 루프를 손으로 묶는다 — POSIX 리더는 loop.add_reader 로 선다
    # (Windows ConPTY 리더는 스레드라 None 이어도 지나가서 Linux CI 에서만 울었다).
    srv.loop = asyncio.get_running_loop()
    out ={"attrs": sorted(a for a in ("capture", "capture_dir", "set_capture", "_capfiles")
                           if hasattr(srv, a))}
    sess = srv.ensure_default_session(80, 24)
    srv.rename_session(sess, mark)
    sess.tabs[0].name = mark
    pane = sess.active_window.active_pane
    for _ in range(5):
        srv._ingest_slice(pane, b"rec-930 probe line\r\n")
    st = srv._status_msg(sess, full=True)
    out["status"] = sorted(k for k in st if k.startswith("capture"))
    out["badges"] = [b.get("kind") or b.get("name") for b in st.get("plugin_badges") or ()
                     if isinstance(b, dict)]
    srv._save_opts()
    with open(opts_path, encoding="utf-8") as f:
        saved = json.load(f)
    out["saved_top"] = "capture" in saved
    out["saved_po"] = "capture" in (saved.get("plugin_opts") or {})
    for s in list(srv.sessions.values()):
        for t in s.tabs:
            for p in t.window.panes():
                if p.pty is not None:
                    p.pty.kill()
                    p.pty.stop_reader()
                    p.pty.close()
    print("RESULT " + json.dumps(out))

asyncio.run(main())
'''


async def test_old_capture_opts_record_nothing_anywhere():
    """격리한 `PYTMUX_HOME` 의 자식 프로세스가 옛 «캡처 켬» 옵션으로 기본 엔드포인트 서버를 짓고 패널
    출력을 흘린다 — 홈 아래 · 옛 override 자리 · 저장소 `captures/` 어디에도 캡처가 생기지 않는다.

    뮤테이션: `_ingest_slice` 에 «받은 바이트를 `<home>/captures/…` 에 쓰기» 를 되살리면 홈 목록에
    `captures` 가 서서 운다."""
    project_caps = os.path.join(_ROOT, "captures")
    before = _listing(project_caps)
    with tempfile.TemporaryDirectory(prefix="pytmux-930-") as scratch:
        home = os.path.join(scratch, "home")
        override = os.path.join(scratch, "capdir-override")
        os.makedirs(home)
        cfg = os.path.join(scratch, "config")
        open(cfg, "w").close()                # 빈 설정 파일 — 사용자의 진짜 config 를 안 읽는다
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTMUX_")}
        env.update(PYTMUX_HOME=home, PYTMUX_CAPTURE_DIR=override, PYTMUX_PTY_HOST="0",
                   PYTMUX_CONFIG=cfg)
        r = subprocess.run([sys.executable, "-c", _CHILD, _ROOT, MARK], cwd=scratch, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0, (r.returncode, r.stdout[-800:], r.stderr[-2000:])
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), None)
        assert line, (r.stdout[-800:], r.stderr[-2000:])
        got = json.loads(line[len("RESULT "):])
        assert got["attrs"] == [], ("서버에 캡처 상태가 섰다", got["attrs"])
        assert got["status"] == [], ("status 에 캡처 칸이 실렸다", got["status"])
        assert "rec" not in got["badges"], got["badges"]
        assert not got["saved_top"] and not got["saved_po"], ("옛 capture 옵션을 이어 썼다", got)
        names = _names_under(home)
        assert names, "홈이 비었다 — 자식이 상태 디렉터리를 안 썼으면 이 시험이 공허하다"
        caps = [n for n in names
                if "captures" in n.split(os.sep) or MARK in n or n.endswith((".log.gz", ".capture"))]
        assert not caps, ("격리 홈 아래에 캡처가 생겼다", caps)
        assert not os.path.exists(override), ("옛 override 자리에 캡처가 생겼다", _names_under(override))
    after = _listing(project_caps)
    new = sorted(set(after) - set(before))
    assert not [n for n in new if MARK in n], ("저장소 captures/ 에 이 시험의 캡처가 생겼다", new)
    assert not [n for n in new if os.sep not in n], ("저장소 captures/ 에 새 머신 폴더가 섰다", new)


# ── ② 옛 옵션은 읽고 버린다 ─────────────────────────────────────────────────────────────
async def test_old_capture_option_is_read_then_dropped():
    """뮤테이션: `server._RETIRED_PLUGIN_OPTS` 의 pop 을 지우면 이어받기(`_plugin_opts_carry`)가 그 칸을
    다음 저장에 그대로 남겨 운다."""
    import pytmux
    srv, task, sock = await server_only()
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"capture": True,
                       "plugin_opts": {"capture": True, "ime_show": False}}, f)
        s2 = pytmux.Server(sock)                     # 재기동 흉내 — 옛 키로도 뜬다
        assert not hasattr(s2, "capture")
        assert s2.ime_show is False, "대조군 — 남는 키는 읽힌다"
        s2._save_opts()
        data = json.load(open(srv.opts_path, encoding="utf-8"))
        assert "capture" not in data and "capture" not in data["plugin_opts"], data
        assert data["plugin_opts"]["ime_show"] is False
    finally:
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)


async def test_old_restart_state_has_nothing_capture_shaped_to_restore():
    """옛 재시작 상태(`serverpersist`)는 캡처 칸을 싣지 않았다 — 캡처 파일 핸들은 프로세스 안에만
    있었다. 그래서 «읽고 버릴» 칸이 없다는 것을 못박는다: 패널 직렬화에 capture 모양의 칸이 없다."""
    from pytmuxlib.model import Pane
    state = Pane(-1, -1, 20, 5).export_state()
    assert not [k for k in state if "capture" in k or k.startswith("_cap")], state.keys()
    assert not [k for k in (state.get("plugin_state") or {}) if "capture" in k]


# ── ③ 걷은 이름은 어디서나 같은 안내로 답한다 ───────────────────────────────────────────────
async def test_the_rec_notice_is_its_own_text_in_both_languages():
    assert cmdmap.RETIRED_REC_NOTICE == KEY
    token_keys = {v for k, v in cmdmap.RETIRED.items() if k not in RETIRED}
    assert KEY not in token_keys, "REC 안내가 토큰 묶음의 안내 키를 빌려 썼다"
    texts = dict(zip(("ko", "en"), _ko_en()))
    for lang, text in texts.items():
        assert text and text != KEY, (lang, text)
    for other in token_keys:
        assert set(_ko_en(other)).isdisjoint(texts.values()), other
    assert texts["ko"] != texts["en"]
    assert "REC" in texts["ko"] and "replay" in texts["ko"], texts["ko"]
    assert "REC" in texts["en"] and "replay" in texts["en"], texts["en"]


async def test_the_retired_names_answer_with_the_notice_everywhere():
    """뮤테이션: `cmdmap.RETIRED` 에서 한 이름을 빼면 `retired()` 가 None 이 돼 운다 — 그때 정본은
    «모르는 명령» 으로, 서버는 «화면 스펙 없음» 으로, CLI 는 unknown 으로 떨어진다."""
    from pytmuxlib import claude as CC
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    assert not advertised & set(RETIRED), advertised & set(RETIRED)
    assert not set(RETIRED) & set(tooltable.TOOL_COMMAND_OPTIONS)
    assert not set(RETIRED) & set(tooltable.TOOL_NOARG)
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
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True
        srv._send_to = _to
        want = {"t": "notice", "sev": "info", "key": KEY, "kw": {}, "text": i18n.t(KEY)}
        for name in RETIRED:
            for action in ("plugin_cmd", "plugin_open"):
                sent.clear()
                await srv._handle_cmd(client, {"t": "cmd", "action": action,
                                               "name": name, "args": ["on"]})
                assert await wait_for(lambda: sent, 2.0), (name, action)
                assert sent == [want], (name, action, sent)
            assert CC.server_control(srv, sess, name, ["on"]) == i18n.t(KEY), name
            assert srv.handle_control(name + " on") == i18n.t(KEY), name
        assert not hasattr(srv, "capture")


async def test_the_cli_record_and_replay_answer_with_the_notice():
    """`pytmux.py record|replay …` 는 녹화·재생 없이 안내를 찍고 2 로 끝난다(인자는 무엇이든 받는다)."""
    ko, en = _ko_en()
    with tempfile.TemporaryDirectory(prefix="pytmux-930-cli-") as scratch:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTMUX_")}
        env["PYTMUX_HOME"] = os.path.join(scratch, "home")
        for argv in (["replay", os.path.join(scratch, "x.log"), "--cols", "80"],
                     ["record", "--cols", "80", os.path.join(scratch, "x.raw"), "--", "echo", "x"]):
            r = subprocess.run([sys.executable, os.path.join(_ROOT, "pytmux.py"), *argv],
                               cwd=scratch, env=env, capture_output=True, text=True,
                               encoding="utf-8", timeout=60)
            assert r.returncode == 2, (argv, r.returncode, r.stdout, r.stderr)
            assert ko in r.stderr or en in r.stderr, (argv, r.stderr)
            assert not os.path.exists(os.path.join(scratch, "x.raw")), "record 가 아직 녹화한다"


# ── ④ 혼합 판 — 옛 클라 · 옛 상류 ─────────────────────────────────────────────────────────
async def test_an_old_clients_set_capture_gets_the_notice_without_a_crash():
    """옛 정본 클라의 `capture-output` · 옛 GUI 정보 판 REC 탭의 `[c]` 가 보내는 `set_capture` —
    서버는 넘어지지 않고(`running_server` 가 끝에 error.log 트레이스백을 단언한다) 안내로 답하며,
    캡처는 켜지지 않는다."""
    assert "set_capture" in _CMD_TABLE, "옛 클라의 액션이 조용히 무시된다 — 안내가 없다"
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        client = _client(sess)
        sent = []

        async def _to(c, obj):
            sent.append(obj)
            return True

        async def _full(c, **_k):
            sent.append({"t": "<full>"})
        srv._send_to = _to
        srv._send_full = _full
        for msg in ({"value": True}, {"value": None}, {}):
            sent.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": "set_capture", **msg})
            assert await wait_for(lambda: sent, 2.0), msg
            assert sent[0] == {"t": "notice", "sev": "info", "key": KEY, "kw": {},
                               "text": i18n.t(KEY)}, sent
        assert not hasattr(srv, "capture")
        st = srv._status_msg(sess, full=True)
        assert not [k for k in GONE_STATUS if k in st], st.keys()


async def test_an_old_upstreams_capture_fields_and_rec_badge_are_dropped():
    async with running_server() as (srv, _task, _sock):
        link = types.SimpleNamespace(last_status={})
        srv._merge_upstream_status(link, {
            "t": "status", "ime_show": True,
            "capture": True, "capture_path": "/x/pane-1.log", "capture_size": 9,
            "plugin_badges": [{"kind": "rec", "text": "REC"},
                              {"name": "rec", "text": "REC"},
                              {"kind": "claude", "text": "ctx:12%"}],
        })
        assert not [k for k in GONE_STATUS if k in link.last_status], link.last_status
        assert link.last_status["plugin_badges"] == [{"kind": "claude", "text": "ctx:12%"}], \
            link.last_status["plugin_badges"]
        assert link.last_status["ime_show"] is True, "대조군 — 남는 칸은 받는다"


# ── ⑤ 걷은 자리 ─────────────────────────────────────────────────────────────────────────
async def test_the_rec_package_replay_and_capture_scripts_are_gone():
    for mod in ("pytmuxlib.rec", "pytmuxlib.replay", "pytmuxlib.servercapture"):
        assert importlib.util.find_spec(mod) is None, mod
    assert "pytmuxlib.rec" not in features.FEATURE_PACKAGES
    for rel in ("scripts/compress_captures.py", "scripts/audit_scrape.py",
                "scripts/extract_frame.py", "pytmuxlib/replay.py"):
        assert not os.path.exists(os.path.join(_ROOT, rel)), rel
    import pytmux
    assert not hasattr(pytmux, "replay")
    from pytmuxlib import panetext                      # 남은 그리기 몫(옮겨 남겼다)
    assert pytmux.render_pane_lines is panetext.render_pane_lines
    assert [ln.rstrip() for ln in panetext.render_bytes(b"ab\r\ncd", 10, 3)][:2] == ["ab", "cd"]
    from pytmuxlib.server import Server
    for attr in ("capture_dir", "set_capture", "_capture_write", "_close_all_capfiles"):
        assert not hasattr(Server, attr), attr
    assert "ServerRecMixin" not in [c.__name__ for c in Server.__mro__]
    for row in tooltable.TOOL_COMMANDS:
        assert "capture-output" != row[0] and "capture-toggle" != row[0], row
    assert not hasattr(clientfeatures, "status_tabs")


async def test_the_canonical_status_bar_has_no_rec_badge():
    """옛 서버가 `capture: true` 를 실어 보내도 새 정본 상태줄에는 REC 배지가 서지 않는다."""
    from test_client import _with_app

    async def body(app, pilot, srv):
        sess = srv.ensure_default_session(80, 24)
        msg = srv._status_msg(sess, full=True)
        msg.update(capture=True, capture_path="/x/pane-1.log", capture_size=9)
        app._dispatch(msg)
        strip = app.status.render_line(0)
        assert not any(s.text.strip() == "REC" for s in strip), [s.text for s in strip]
        assert getattr(app.status, "_rec_zone", None) is None
        assert "rec" not in app._status_buttons()
    await _with_app(body)


async def test_the_gui_retired_table_and_translation_carry_the_rec_names():
    """GUI 쪽 — 같은 이름을 `RETIRED_COMMANDS` 로 받아 서버의 안내를 띄우고, 그 글의 영문 짝이 있다.
    (표 전체의 정본 대조는 Rust `category_conformance` · 픽스처 `client_cmds.json` 의 `retired` 칸.)"""
    cmdline = os.path.join(_ROOT, "client", "crates", "base", "src", "cmdline.rs")
    en_server = os.path.join(_ROOT, "client", "crates", "base", "src", "i18n", "en_server.rs")
    if not os.path.exists(cmdline):
        from run import skip
        skip("client/ 가 없는 트리(python-tui 미러)")
        return
    src = open(cmdline, encoding="utf-8").read()
    block = src[src.index("pub const RETIRED_COMMANDS"):]
    block = block[:block.index("];")]
    for name in RETIRED:
        assert f'"{name}"' in block, name
    ko, en = _ko_en()
    pair = f'("{ko}", "{en}")'
    assert pair in open(en_server, encoding="utf-8").read(), pair
    # 옛 서버의 «REC» 배지를 GUI 도 버린다(정본 다운스트림 `_RETIRED_BADGE_KINDS` 와 같은 이름).
    # 행동 오라클은 Rust `an_old_servers_rec_badge_and_capture_fields_are_dropped` 다.
    session = open(os.path.join(_ROOT, "client", "crates", "proto", "src", "session.rs"),
                   encoding="utf-8").read()
    assert 'pub const RETIRED_BADGES: &[&str] = &["rec"];' in session
    from pytmuxlib import serverremote
    assert "rec" in serverremote.ServerRemoteMixin._RETIRED_BADGE_KINDS


_ = harness  # (경로 설정)

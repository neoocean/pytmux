"""pytmux-883 (토큰 은퇴 B4) — 여러 머신 간 토큰 동기화(tokensync · syncrypto · tools/synserver)를
걷은 뒤.

시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §7.2 B4 의 관문 중 정본
쪽을 이 파일이 잰다(GUI 쪽은 Rust — `base/src/cmdline.rs` 의 `RETIRED_COMMANDS` 와 픽스처
`client_cmds.json` 의 `retired` 칸):

- 옛 opts.json 에 동기화 주소·키가 있어도 서버가 **바깥으로 연결을 열지 않는다** — 이름 풀이
  (`socket.getaddrinfo`)를 가로채 루프백 밖은 0 회. 서버 곁 태스크 · 헤드리스 CLI · 옛 판 GUI 의
  `plugin_cmd` 세 길을 다 지난다. 가로채기가 실제로 무는지는 같은 창에서 대조군으로 잰다.
- 동기화 모듈이 저장소에 없다(시험이 실 동기화 서버에 닿는 길 = «token_sync HTTP 530» 실패군이
  사라진다).
- `claude-token-sync` · `claude-tokens-sync` 는 정본 클라 · 서버(GUI) · CLI 에서 **같은 안내**로
  답한다. 하위 명령(on · enroll · now …)이 무엇이든 같다.
- 옛 키는 읽고 버린다. 저장 뒤 `token_sync*` 가 없다. **키 값(비밀)이 로그·저장 파일에 안 남는다.**

(G1~G3 회귀 오라클은 `test_token_retire_b1.py` · `test_token_retire_b2.py` · `test_usage_api.py` 가
그대로 잰다.)
"""
import asyncio
import contextlib
import glob
import importlib.util
import json
import os
import socket
import urllib.request

import harness
from harness import running_server, server_only, teardown, wait_for

from pytmuxlib import clientfeatures, featurecalls_io, featurecalls_life, i18n, ipc, tooltable
from pytmuxlib import claude as CC
from pytmuxlib.claude import cmdmap

RETIRED_B4 = ("claude-token-sync", "claude-tokens-sync")
_OLD_KEYS = ("token_sync", "token_sync_url", "token_sync_sec", "token_sync_accounts",
             "token_sync_encrypt")
_SECRET = "b4-SECRET-do-not-log-7f3a"
_HOST = "sync-b4.invalid"
_URL = "https://%s:8443/k/%s" % (_HOST, _SECRET)
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOOPBACK = {None, "", "127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}


@contextlib.contextmanager
def _outbound_guard():
    """루프백 밖으로 가는 이름 풀이를 **전부** 기록하고 막는다(실 네트워크에 안 나간다).

    `urllib` · `http.client` · `socket.create_connection` · asyncio 의 `getaddrinfo` 가 다
    `socket.getaddrinfo` 를 지난다 — 옛 동기화 클라(`http_transport` → `urlopen`)도 그랬다."""
    seen = []
    real = socket.getaddrinfo

    def guard(host, *a, **k):
        h = host.decode() if isinstance(host, bytes) else host
        if h not in _LOOPBACK:
            seen.append(h)
            raise socket.gaierror(socket.EAI_NONAME, "blocked by test_token_retire_b4")
        return real(host, *a, **k)
    with harness.patched(socket, getaddrinfo=guard):
        yield seen


def _old_opts():
    """옛 판이 남긴 opts.json — 새 자리(plugin_opts)와 옛 자리(top-level) 둘 다에 둔다."""
    keys = {"token_sync": "server", "token_sync_url": _URL, "token_sync_sec": 30,
            "token_sync_accounts": "secret-%s@example.invalid" % _SECRET,
            "token_sync_encrypt": True}
    return dict(keys, plugin_opts=dict(keys, claude_auto_yes=True))


def _state_files(sock):
    base = ipc.state_base(sock)
    return [p for p in glob.glob(base + "*") if os.path.isfile(p)]


# ---- 연결 0 ----------------------------------------------------------------------
async def test_old_sync_opts_open_no_outbound_connection_on_any_path():
    """B4 관문 ①: 옛 opts.json 에 주소·키가 있어도 서버가 그 주소(그리고 루프백 밖 어디로도)
    연결을 열지 않는다. 지나는 길 셋 — 서버 곁 태스크(옛 동기화 워커가 돌던 자리) · 헤드리스 CLI
    (`pytmux cmd claude-token-sync enroll …`) · 옛 판 GUI 의 `plugin_cmd`.

    대조군: 같은 가로채기 창 안에서 `urlopen(_URL)` 은 **기록된다** — 가로채기가 무는 것을 보인
    뒤에야 0 회가 뜻을 갖는다.
    뮤테이션: 이 CL 을 되돌리면(동기화 코드 복원) `enroll` 이 등록 요청을 보내 `seen` 에 주소가
    남아 운다(2026-12-11 실측). `_outbound_guard` 에서 기록을 지우면 대조군이 운다."""
    import pytmux
    from pytmuxlib.model import ClientConn
    srv, task, sock = await server_only()
    s2 = None
    bg = None
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump(_old_opts(), f)
        s2 = pytmux.Server(sock)                     # 재기동 흉내 — 옛 키로도 뜬다
        sess = srv.ensure_default_session(80, 24)
        with _outbound_guard() as seen:
            # ① 서버 곁 태스크 — 옛 워커는 기동 직후 첫 바퀴를 돌았다(주기 30초 하한).
            bg = asyncio.ensure_future(featurecalls_life.server_background(s2))
            await asyncio.sleep(1.0)
            assert not bg.done() or bg.exception() is None, bg
            # ② 헤드리스 CLI — 하위 명령마다. 옛 키를 읽은 서버(s2)는 기능 몫으로 곧장,
            #    세션이 있는 서버(srv)는 `pytmux cmd` 의 입구(`handle_control`)로.
            for line in ("claude-token-sync enroll ABCD-1234", "claude-token-sync now",
                         "claude-tokens-sync on " + _URL, "claude-token-sync status"):
                c, *args = line.split()
                assert featurecalls_io.server_control(s2, None, c, args) ==                     i18n.t(cmdmap.RETIRED_NOTICE), line
                assert srv.handle_control(line) == i18n.t(cmdmap.RETIRED_NOTICE), line
            # ③ 옛 판 GUI 의 plugin_cmd(서버가 안내로 답한다).

            class _W:
                def write(self, b):
                    pass

                def is_closing(self):
                    return False
            client = ClientConn(_W())
            client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
            sent = []

            async def _to(c, obj):
                sent.append(obj)
                return True
            srv._send_to = _to
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                           "name": "claude-token-sync",
                                           "args": ["enroll", "ABCD-1234"]})
            assert await wait_for(lambda: sent, 2.0)
            # 옛 클라가 액션 이름(`token_sync`)을 직접 보내도 조용히 무시된다.
            await srv._handle_cmd(client, {"t": "cmd", "action": "token_sync",
                                           "sub": "enroll", "arg": "ABCD-1234"})
            await asyncio.sleep(0.5)
            assert seen == [], ("서버가 바깥으로 연결을 열려 했다", seen)
            # 대조군 — 가로채기가 실제로 문다.
            with contextlib.suppress(Exception):
                urllib.request.urlopen(_URL, timeout=1)
            assert seen == [_HOST], seen
    finally:
        if bg is not None:
            bg.cancel()
            with contextlib.suppress(BaseException):
                await bg
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)


async def test_sync_modules_and_server_are_gone():
    """B4 관문 ②: 시험이 실 동기화 서버에 닿는 길이 없다 — 동기화 모듈과 서버가 저장소에 없고,
    코어·기능 어디서도 그 이름을 import 하지 않는다(«token_sync HTTP 530» 실패군의 뿌리)."""
    import ast
    for mod in ("pytmuxlib.claude.tokensync", "pytmuxlib.claude.syncrypto"):
        assert importlib.util.find_spec(mod) is None, mod
    assert not os.path.exists(os.path.join(_ROOT, "tools", "synserver", "app.py"))
    bad = []
    for path in glob.glob(os.path.join(_ROOT, "pytmuxlib", "**", "*.py"), recursive=True):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            if any(n.split(".")[-1] in ("tokensync", "syncrypto") for n in names):
                bad.append(os.path.relpath(path, _ROOT))
    assert not bad, bad
    # 시험 러너가 더는 «닿지 않는 동기화 주소» 를 세울 일이 없다(그 변수를 읽는 코드가 없다).
    src = open(os.path.join(_ROOT, "tests", "run.py"), encoding="utf-8").read()
    assert 'os.environ["PYTMUX_TOKEN_SYNC_URL"]' not in src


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
    for name in RETIRED_B4:
        assert cmdmap.retired(name) == cmdmap.RETIRED_NOTICE, name
        assert cmdmap.to_action(name, ["status"]) is None, (name, "이름이 아직 액션으로 풀린다")
    advertised = {row[0] for row in tooltable.TOOL_COMMANDS}
    assert not advertised & set(RETIRED_B4), advertised & set(RETIRED_B4)
    # 동기화 알림 글(`tsync.*`)이 카탈로그에 없다.
    for loc in ("ko", "en"):
        assert not [k for k in i18n._CATALOG[loc] if k.startswith("tsync.")], loc


async def test_the_canonical_client_answers_each_name_with_the_notice_and_sends_nothing():
    """뮤테이션: `cmdmap.RETIRED` 에서 `claude-token-sync` 를 빼면 아무도 안 먹어 False 가 된다."""
    for name in RETIRED_B4:
        for args in ([], ["status"], ["enroll", "ABCD-1234"], ["on", _URL]):
            app = _App()
            assert clientfeatures.handle_command(app, name, args) is True, (name, args)
            assert app.msgs == [i18n.t("ccmsg.retired_usage")], (name, app.msgs)
            assert not app.sent and not app.opened, (name, app.sent, app.opened)


async def test_the_server_and_the_cli_answer_with_the_same_text():
    """옛 판 GUI(pytmux-934 이전)는 이 이름을 `plugin_cmd` 로 보낸다(`base::cmdline::RETIRED_COMMANDS`) — 서버가
    notice 로 답한다. 헤드리스 CLI(`pytmux cmd claude-token-sync …`)도 같은 글이다."""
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
        for name in RETIRED_B4:
            sent.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": "plugin_cmd",
                                           "name": name, "args": ["now"]})
            assert await wait_for(lambda: sent, 2.0), name
            assert sent == [want], (name, sent)
            assert CC.server_control(srv, sess, name, ["status"]) == \
                i18n.t("ccmsg.retired_usage"), name
            assert srv.handle_control(name + " status") == i18n.t("ccmsg.retired_usage"), name
        assert not any(hasattr(srv, k) for k in _OLD_KEYS), "동기화 속성이 서버에 섰다"


# ---- 옛 opts.json — 읽고 버린다 · 비밀이 안 남는다 ------------------------------------
async def test_old_opts_keys_are_read_then_dropped_and_the_secret_is_not_kept():
    """뮤테이션: `_RETIRED_OPTS` 에서 B4 다섯을 빼면 이어받기(`_plugin_opts_carry`)가 그 키와
    값(주소에 실린 비밀)을 다음 저장에 그대로 남겨 운다."""
    import pytmux
    srv, task, sock = await server_only()
    try:
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump(_old_opts(), f)
        s2 = pytmux.Server(sock)                     # 재기동 흉내 — 옛 키로도 뜬다
        for k in _OLD_KEYS:
            assert not hasattr(s2, k), k
        assert s2.claude_auto_yes is True, "대조군 — 남는 키는 읽힌다"
        s2._save_opts()
        data = json.load(open(srv.opts_path, encoding="utf-8"))
        assert not set(_OLD_KEYS) & set(data), sorted(data)
        assert not set(_OLD_KEYS) & set(data["plugin_opts"]), sorted(data["plugin_opts"])
        assert data["plugin_opts"]["claude_auto_yes"] is True, "대조군 — 남는 키는 이어진다"
        # 비밀(주소·계정에 실린 값)이 상태 파일 어디에도 안 남는다 — opts.json · error.log 포함.
        leaked = [p for p in _state_files(sock)
                  if _SECRET in open(p, encoding="utf-8", errors="replace").read()]
        assert not leaked, leaked
    finally:
        with contextlib.suppress(OSError):
            os.unlink(srv.opts_path)
        await teardown(srv, task, sock)

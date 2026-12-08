"""close-tab 의 «셸만 끝났다» 알림(pytmux-727).

재는 것:
  · tree 를 못 거는 패널(`tree_capable()` False · 메서드 없음 · 예외)이 있으면
    `close_window` 가 그 수를 돌려주고, 명령 핸들러가 요청 클라에게 경고 notice
    (`msg.close_tab_shell_only` · kw n)를 보낸다 — 조용한 강등 0.
  · 전부 tree 가능하면 알림이 없다(대조군).
  · kill-tab(`kill_window` tree=False)은 세지 않는다.
  · 카탈로그 ko/en 양쪽에 그 키가 있다(서버발 표면은 클라가 키로 번역).
"""
import asyncio
from types import SimpleNamespace

from harness import wait_for
from pytmuxlib import i18n, pty_backend
from pytmuxlib.model import Pane, Session, Tab, Window
from pytmuxlib.server import Server


class _Pty(pty_backend.PtyProcess):
    def __init__(self, capable):
        self.pid = 4243
        self.closed = False
        self._capable = capable

    def tree_capable(self):
        if isinstance(self._capable, Exception):
            raise self._capable
        return self._capable

    def start_reader(self, loop, on_data, on_eof):
        pass

    def stop_reader(self):
        pass

    def write(self, data):
        pass

    def set_winsize(self, rows, cols):
        pass

    def terminate(self):
        pass

    def kill(self):
        pass

    def kill_tree(self):
        return True

    def close(self):
        self.closed = True

    def reap(self, *, block=False):
        return 0 if self.closed else None


class _NoMethodPty(_Pty):
    tree_capable = None   # 옛 객체 흉내 — 메서드가 없다


def _server():
    srv = Server.__new__(Server)
    srv.loop = asyncio.get_running_loop()
    srv.running = True
    srv._pty_host = None
    srv._session_seq = 0
    srv.sessions = {}
    srv.clients = []
    srv.exit_empty = False
    # 패널 닫기의 기능 몫(pane_closing)은 코어가 직접 부른다(pytmux-808 S09) — 스텁 자리가 없다.
    return srv


def _pane(pty):
    pane = Pane(pty.pid, -1, 80, 24)
    pane.pty = pty
    return pane


def _tab_with(srv, *ptys):
    keep = _pane(_Pty(True))
    sess = Session("t727", keep)
    sess.tabs.append(Tab(1, "app", Window(_pane(ptys[0]))))
    sess.active_index = 1
    srv.sessions[sess.name] = sess
    return sess, ptys


async def _settle(srv, ptys):
    await wait_for(lambda: all(p.closed for p in ptys), step=0.01)
    closes = getattr(srv, "_pty_closes", set())
    await wait_for(lambda: not closes, step=0.01)


async def _run_cmd(srv, sess):
    sent = []

    async def _send_to(client, msg):
        sent.append(msg)

    async def _after(client, sess):
        pass

    srv._send_to = _send_to
    srv._after_window_closed = _after
    client = SimpleNamespace(session=sess)
    await srv._cmd_close_window(client, sess, {"action": "close_window"})
    return [m for m in sent if m.get("key") == "msg.close_tab_shell_only"]


async def test_shell_only_pane_triggers_notice():
    srv = _server()
    sess, ptys = _tab_with(srv, _Pty(False))
    notes = await _run_cmd(srv, sess)
    await _settle(srv, ptys)
    assert len(notes) == 1, notes
    assert notes[0]["kw"] == {"n": 1}, notes
    assert notes[0]["sev"] == "warn"


async def test_missing_method_or_raising_counts_as_shell_only():
    for pty in (_NoMethodPty(True), _Pty(RuntimeError("boom"))):
        srv = _server()
        sess, ptys = _tab_with(srv, pty)
        assert srv.close_window(sess) == 1
        await _settle(srv, ptys)


async def test_all_tree_capable_no_notice():
    # 대조군 — 위가 적색이고 이것이 녹색이면 판정이 거꾸로가 아니다.
    srv = _server()
    sess, ptys = _tab_with(srv, _Pty(True))
    notes = await _run_cmd(srv, sess)
    await _settle(srv, ptys)
    assert notes == [], notes


async def test_kill_tab_does_not_count():
    srv = _server()
    sess, ptys = _tab_with(srv, _Pty(False))
    assert srv.kill_window(sess) == 0
    await _settle(srv, ptys)


def test_catalog_has_both_languages():
    for lang in ("ko", "en"):
        text = i18n._CATALOG[lang]["msg.close_tab_shell_only"]
        assert "{n}" in text, (lang, text)


async def test_host_tree_closed_false_notifies_all_clients():
    srv = _server()
    sent = []

    async def _send_to(client, msg):
        sent.append((client, msg))

    srv._send_to = _send_to
    spawned = []

    def _spawn(coro, name):
        spawned.append(name)
        return asyncio.ensure_future(coro)

    srv._spawn = _spawn
    srv.clients = ["c1", "c2"]
    srv._on_host_tree_closed(7, None)
    srv._on_host_tree_closed(7, True)
    assert spawned == [], spawned   # 알림 코루틴을 아예 안 띄운다(대기 없이 판정)
    srv._on_host_tree_closed(7, False)
    await wait_for(lambda: len(sent) == 2, step=0.01)
    assert {c for c, _ in sent} == {"c1", "c2"}
    assert all(m["key"] == "msg.close_tab_shell_only" for _, m in sent)


def test_serverio_wires_tree_closed_on_both_connect_paths():
    # 호출부 단언 — 콜백 함수만 있고 거는 자리가 빠지면 알림이 안 뜬다.
    import pathlib
    src = pathlib.Path(__file__).resolve().parent.parent / "pytmuxlib" / "serverio.py"
    assert src.read_text(encoding="utf-8").count(
        "on_tree_closed = self._on_host_tree_closed") == 2

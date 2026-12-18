"""명령으로 친 kill-pane · kill-tab · close-tab 의 «앱이 돌면 묻는다»(pytmux-1006).

재는 것:
  · `ask: true` + 셸이 아닌 포그라운드 → 닫지 않고 그 클라에게 확인 판(`plugin_screen`
    kind `confirm` · id `close-busy`)을 보낸다 — 판 글에 앱 이름이 들어간다.
  · 셸뿐이거나 포그라운드를 못 구하면(None) 묻지 않고 종전대로 닫는다(대조군).
  · `ask` 가 없으면(키·[x]·옛 클라) 포그라운드를 재지도 않고 닫는다.
  · 답 `apply` 는 **판을 연 순간의 대상**을 닫는다 — 그 사이 활성 탭이 바뀌어도 그 탭이다.
    대기 중인 대상이 없거나 사라졌으면 아무것도 안 닫는다. `apply` 가 아니면 안 닫는다.
  · 정본 클라: 친 명령이 `ask=True` 를 싣고, `confirm` 판을 확인 팝업으로 그려 「닫기」면
    `plugin_action{do: apply, input: "y"}` 를 보낸다(종전에는 글 판으로 떨어졌다).
"""
import asyncio
from types import SimpleNamespace

from pytmuxlib import closeask, i18n
from pytmuxlib.model import Pane, Session, Tab, Window
from pytmuxlib.server import Server


def _server(fg):
    """`fg` = 패널 → 포그라운드 이름. 재는 길(`_queue_fg`)은 비워 캐시 값만 읽게 한다."""
    srv = Server.__new__(Server)
    srv.loop = asyncio.get_running_loop()
    srv.running = True
    srv.sessions = {}
    srv.clients = []
    srv.exit_empty = False
    srv.calls = []
    srv.sent = []
    srv.fg_asked = []

    def _queue_fg(panes):
        srv.fg_asked.extend(panes)
        return set()

    srv._queue_fg = _queue_fg
    srv._fg_command_cached = lambda p: fg.get(p)

    async def _send_to(client, msg):
        srv.sent.append(msg)

    async def _send_full(client):
        srv.calls.append(("full",))

    async def _after(client, sess):
        srv.calls.append(("after",))

    async def _close_now(client, sess):
        srv.calls.append(("close_window", sess.active_tab.wid))

    srv._send_to = _send_to
    srv._send_full = _send_full
    srv._after_window_closed = _after
    srv._close_window_now = _close_now
    srv.kill_pane = lambda sess, pane: srv.calls.append(("kill_pane", pane.id))
    srv.kill_window = lambda sess, **kw: srv.calls.append(("kill_window", sess.active_tab.wid))
    return srv


def _pane(pid):
    return Pane(pid, -1, 80, 24)


def _session(srv):
    a, b = _pane(1), _pane(2)
    sess = Session("s1006", a)
    sess.tabs.append(Tab(1, "work", Window(b)))
    sess.active_index = 1
    srv.sessions[sess.name] = sess
    return sess, a, b


def _client(sess):
    return SimpleNamespace(session=sess, plugin_state={})


def _asks(srv):
    return [m for m in srv.sent if m.get("t") == "plugin_screen" and m.get("id") == closeask.ID]


async def test_busy_pane_asks_instead_of_closing():
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: {b: "python"}.get(p)
    client = _client(sess)
    disp = await srv._cmd_kill_pane(client, sess, {"action": "kill_pane", "ask": True})
    assert srv.calls == [], srv.calls                       # 닫지 않았다
    asks = _asks(srv)
    assert len(asks) == 1, srv.sent
    spec = asks[0]
    assert spec["kind"] == "confirm" and spec["keys"] == {"enter": "apply"}, spec
    assert "python" in spec["title"], spec["title"]
    assert spec["i18n"]["title"]["args"] == {"procs": "python"}, spec["i18n"]
    assert disp == "handled"
    assert client.plugin_state[closeask.ID]["pane"] == b.id


async def test_shell_or_unknown_foreground_closes_at_once():
    # 대조군 — 셸(경로·대소문자 섞임)과 «못 구함»(None)은 바쁨이 아니다.
    for name in ("pwsh", "/bin/zsh", "CMD", None):
        srv = _server({})
        sess, a, b = _session(srv)
        srv._fg_command_cached = lambda p, name=name: name
        await srv._cmd_kill_pane(_client(sess), sess, {"action": "kill_pane", "ask": True})
        assert srv.calls == [("kill_pane", b.id)], (name, srv.calls)
        assert _asks(srv) == [], (name, srv.sent)


async def test_without_ask_nothing_is_measured():
    # 키·[x]·옛 클라 — 이미 확인을 거쳤거나 이 기능을 모른다: 재지도 묻지도 않는다.
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: "python"
    await srv._cmd_kill_pane(_client(sess), sess, {"action": "kill_pane"})
    await srv._cmd_kill_window(_client(sess), sess, {"action": "kill_window"})
    assert srv.fg_asked == [], srv.fg_asked
    assert _asks(srv) == []
    assert [c[0] for c in srv.calls] == ["kill_pane", "kill_window", "after"], srv.calls


async def test_apply_closes_the_pane_that_was_asked_about():
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: "claude"
    client = _client(sess)
    await srv._cmd_kill_pane(client, sess, {"action": "kill_pane", "ask": True})
    sess.active_index = 0                        # 묻는 사이 다른 탭으로 갔다
    await srv._cmd_plugin_action(client, sess, {"id": closeask.ID, "do": "apply",
                                                "row": 0, "input": "y"})
    assert srv.calls == [("kill_pane", b.id)], srv.calls
    # 두 번째 apply 는 대기 중인 대상이 없다 — 아무것도 안 닫는다.
    await srv._cmd_plugin_action(client, sess, {"id": closeask.ID, "do": "apply"})
    assert srv.calls == [("kill_pane", b.id)], srv.calls


async def test_other_answers_and_strangers_close_nothing():
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: "vim"
    client = _client(sess)
    await srv._cmd_kill_pane(client, sess, {"action": "kill_pane", "ask": True})
    await srv._cmd_plugin_action(client, sess, {"id": closeask.ID, "do": "cancel"})
    assert srv.calls == [], srv.calls
    # 판을 받지 않은 클라(보관함이 빈)의 apply — 남의 패널을 닫지 않는다.
    await srv._cmd_plugin_action(_client(sess), sess, {"id": closeask.ID, "do": "apply"})
    assert srv.calls == [], srv.calls


async def test_apply_after_the_pane_vanished_closes_nothing():
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: "node"
    client = _client(sess)
    await srv._cmd_kill_pane(client, sess, {"action": "kill_pane", "ask": True})
    sess.tabs.pop()                              # 그 탭이 그새 닫혔다
    sess.active_index = 0
    await srv._cmd_plugin_action(client, sess, {"id": closeask.ID, "do": "apply"})
    assert srv.calls == [("full",)], srv.calls


async def test_busy_tab_asks_then_closes_that_tab():
    for action, verb, key in (("kill_window", "kill_window", "close.busy_tab"),
                              ("close_window", "close_window", "close.busy_close_tab")):
        srv = _server({})
        sess, a, b = _session(srv)
        wid = sess.tabs[1].wid
        srv._fg_command_cached = lambda p, b=b: "cargo" if p is b else "bash"
        client = _client(sess)
        handler = getattr(srv, f"_cmd_{action}")
        await handler(client, sess, {"action": action, "ask": True})
        assert srv.calls == [], (action, srv.calls)
        asks = _asks(srv)
        assert len(asks) == 1 and "cargo" in asks[0]["title"], (action, srv.sent)
        assert asks[0]["title"] == i18n.t(key, procs="cargo"), asks[0]["title"]
        sess.active_index = 0                    # 묻는 사이 다른 탭으로 갔다
        await srv._cmd_plugin_action(client, sess, {"id": closeask.ID, "do": "apply"})
        assert srv.calls[0] == (verb, wid), (action, srv.calls)


async def test_shell_only_tab_closes_without_asking():
    srv = _server({})
    sess, a, b = _session(srv)
    srv._fg_command_cached = lambda p: "bash"
    await srv._cmd_close_window(_client(sess), sess, {"action": "close_window", "ask": True})
    assert _asks(srv) == []
    assert srv.calls == [("close_window", sess.tabs[1].wid)], srv.calls


def test_busy_names_dedups_and_drops_shells():
    assert closeask.busy_names(["python3", "/usr/bin/python3", "zsh", None, "vim"]) \
        == ["python3", "vim"]


def test_spec_shortens_a_long_list():
    spec = closeask.spec("kill_pane", ["a", "b", "c", "d", "e"])
    assert spec["i18n"]["title"]["args"]["procs"] == "a, b, c, d …", spec


def test_catalog_has_both_languages():
    for lang in ("ko", "en"):
        for key in ("close.busy_pane", "close.busy_tab", "close.busy_close_tab"):
            assert "{procs}" in i18n._CATALOG[lang][key], (lang, key)


def test_canon_client_sends_ask_for_typed_close_commands():
    # 호출부 단언 — 친 명령 세 갈래가 `ask=True` 를 싣는다(GUI 쪽은 command_lines 픽스처가 잰다).
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "pytmuxlib" / "clientcmd.py") \
        .read_text(encoding="utf-8")
    for line in ('self.send_cmd("kill_pane", ask=True)',
                 'self.send_cmd("kill_window", ask=True)',
                 'self.send_cmd("close_window", ask=True)'):
        assert line in src, line


def test_canon_client_draws_confirm_spec_and_answers_apply():
    from pytmuxlib.client import _ChooseScreensMixin
    popups, sent = [], []
    stub = SimpleNamespace(
        confirm_popup=lambda text, action=None, **kw: popups.append((text, action, kw)),
        send_cmd=lambda action, **kw: sent.append((action, kw)))
    spec = closeask.spec("kill_pane", ["python"])
    _ChooseScreensMixin._open_plugin_confirm(stub, spec)
    assert len(popups) == 1 and "python" in popups[0][0], popups
    assert sent == []                            # 고르기 전에는 아무것도 안 보낸다
    popups[0][1]()                               # 「닫기」
    assert sent == [("plugin_action", {"id": closeask.ID, "do": "apply",
                                       "row": 0, "input": "y"})], sent


def test_canon_client_routes_confirm_kind_to_the_popup():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "pytmuxlib" / "client.py") \
        .read_text(encoding="utf-8")
    assert 'elif msg.get("kind") == "confirm":\n                    self._open_plugin_confirm(msg)' \
        in src.replace("\r\n", "\n")

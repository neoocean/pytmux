"""M3 correction and agent protocol tests with synthetic input and a fake OS writer."""
import socket
from types import SimpleNamespace
from unittest.mock import patch

from pytmuxlib import ime
from pytmuxlib.ime import agentwire, autoswitch_client as client, imeagent, oskbd
from test_ime_autoswitch_client import _App


def request(app, word="dkssud ", ok=True):
    app.type(word)
    action, args = app.cmds[-1]
    assert action == "ime-fix"
    return dict(id=args["id"], pane=1, ok=ok)


async def test_local_switch_success_duplicate_and_refusal():
    for word, target in (("dkssud ", "ko"), ("ㅗ디ㅣㅐ ", "en")):
        app = _App()
        with patch.object(oskbd, "composition_active", return_value=False), \
                patch.object(oskbd, "select_mode", return_value="ok") as write:
            client.set_os_mode(app, "on")
            rejected = request(app, word, ok=False)
            client.reply(app, rejected)
            client.tick_os_mode(app, remote=False)
            write.assert_not_called()
            accepted = request(app, word)
            client.reply(app, accepted)
            client.reply(app, accepted)
            client.tick_os_mode(app, remote=False)
            client.tick_os_mode(app, remote=False)
            write.assert_called_once_with(target)


async def test_local_switch_preedit_and_cancellations():
    for cancel in ("none", "off_before_reply", "off_while_waiting", "focus", "panel", "expired"):
        app = _App()
        client.set_os_mode(app, "on")
        msg = request(app)
        if cancel == "off_before_reply":
            client.set_os_mode(app, "off")
        client.reply(app, msg)
        with patch.object(oskbd, "composition_active", return_value=True) as active, \
                patch.object(oskbd, "select_mode", return_value="ok") as write:
            client.tick_os_mode(app, remote=False)
            write.assert_not_called()
            if cancel == "off_while_waiting":
                client.set_os_mode(app, "off")
            if cancel == "focus":
                client.reset(app)
            if cancel == "panel":
                app.layout["active"] = 2
            if cancel == "expired":
                app._ime_mode_change.until = 0
            active.return_value = False
            client.tick_os_mode(app, remote=False)
            if cancel == "none":
                write.assert_called_once_with("ko")
            else:
                write.assert_not_called()


async def test_unknown_composition_shows_failure_once_without_writing():
    app = _App()
    app.notices = []
    app.display_message = app.notices.append
    client.set_os_mode(app, "on")
    with patch.object(oskbd, "composition_active", return_value=None), \
            patch.object(oskbd, "select_mode") as write:
        for _ in range(2):
            client.reply(app, request(app))
            client.tick_os_mode(app, remote=False)
            if not _:
                assert client.current_feedback(app) == "한!"
        write.assert_not_called()
    assert len(app.notices) == 1


async def test_default_off_keeps_the_agent_read_only():
    sock, agent = socket.socketpair()
    with sock, agent:
        sock.setblocking(False)
        app = _App()
        app._ime_sock = sock
        client.reply(app, request(app))
        agent.sendall(b"com.apple.inputmethod.Korean.2SetKorean\n")
        ime._poll(app)
        assert app.ime_state == "\ud55c"
        assert app._ime_agent_wire.hello_until is None
        assert app._ime_agent_wire.next_id == 0


async def test_server_option_defaults_and_roundtrips():
    server = SimpleNamespace(_save_opts=lambda: None)
    ime.server_opts_init(server, {})
    status = {}
    ime.server_status(server, None, None, status, True)
    # 저장된 값이 없으면 켜져 있다(pytmux-1110) — 낱말 교정(`ime_autoswitch`)도 함께 on 이다.
    assert status["ime_autoswitch_mode"] == "on"
    assert status["ime_autoswitch"] == "on"
    # 저장된 `off` 는 기본값이 덮지 않는다.
    action, args = ime.plugin_command_action("ime-autoswitch-mode", ["off"])
    assert ime.server_command(server, None, None, action, args) == "broadcast"
    saved = ime.server_opts_serialize(server)
    assert saved["ime_autoswitch_mode"] == "off"
    ime.server_opts_init(server, {"plugin_opts": saved})
    assert server.ime_autoswitch_mode == "off"
    action, args = ime.plugin_command_action("ime-autoswitch-mode", ["on"])
    assert ime.server_command(server, None, None, action, args) == "broadcast"
    saved = ime.server_opts_serialize(server)
    assert saved["ime_autoswitch_mode"] == "on"
    ime.server_opts_init(server, {"plugin_opts": saved})
    ime.server_status(server, None, None, status, True)
    app = _App()
    ime.client_status(app, status)
    assert app.ime_autoswitch_mode == "on"


async def test_agent_requires_negotiation_and_runs_one_request():
    calls = []
    peer = agentwire.AgentPeer()
    backend = lambda target: calls.append(target) or "busy"
    peer.queue(b"com.apple.keylayout.ABC")
    peer.receive(b"select 1 ko", backend)
    assert peer.outgoing == b"com.apple.keylayout.ABC\n"
    peer.receive(b"ime-control 2", backend)
    peer.receive(b"select 1 ko", backend)
    assert calls == []
    peer.receive(agentwire.HELLO, backend)
    peer.receive(b"select 1 ko", backend)
    peer.receive(b"select 1 ko", backend)
    assert calls == ["ko"]
    assert peer.outgoing.endswith(b"ime-control 1\nresult 1 busy\n")
    with patch.object(oskbd, "composition_active", return_value=True), \
            patch.object(oskbd, "select_mode") as write:
        assert imeagent._select_mode("ko") == "busy"
        write.assert_not_called()


async def test_partial_write_and_bounded_reads():
    class ShortWriter:
        def __init__(self):
            self.output = b""
            self.calls = 0

        def send(self, data):
            self.calls += 1
            if self.calls == 2:
                raise BlockingIOError
            self.output += data[:3]
            return min(3, len(data))

    peer = agentwire.ClientPeer()
    peer.negotiate(0)
    writer = ShortWriter()
    while peer.outgoing:
        peer.flush(writer)
    assert writer.output == agentwire.HELLO + b"\n"

    reader, sender = socket.socketpair()
    with reader, sender:
        sender.sendall(b"x" * (agentwire.MAX_FRAME + 1))
        try:
            peer.recv(reader)
        except ValueError:
            pass
        else:
            raise AssertionError("oversized frame accepted")


async def test_reply_cannot_move_a_request_to_another_agent():
    old, old_peer = socket.socketpair()
    new, new_peer = socket.socketpair()
    with old, old_peer, new, new_peer:
        new.setblocking(False)
        new_peer.setblocking(False)
        app = _App()
        app._ime_sock = old
        client.set_os_mode(app, "on")
        msg = request(app)
        app._ime_sock = new
        client.reply(app, msg)
        ime._poll(app)
        assert new_peer.recv(1024) == b"ime-control 1\n"
        new_peer.sendall(b"ime-control 1\n")
        ime._poll(app)
        assert not app._ime_agent_wire.outgoing and app._ime_agent_wire.next_id == 0
        assert client.current_feedback(app) == "\ud55c!"


async def test_server_reconnect_cancels_pending_switch():
    app = _App()
    app.writer = object()
    client.set_os_mode(app, "on")
    client.reply(app, request(app))
    app.writer = object()
    with patch.object(oskbd, "composition_active", return_value=False), \
            patch.object(oskbd, "select_mode") as write:
        client.tick_os_mode(app, remote=False)
    write.assert_not_called()


async def test_agent_result_is_not_lost_between_source_frames():
    sock, agent = socket.socketpair()
    with sock, agent:
        sock.setblocking(False)
        app = _App()
        app._ime_sock = sock
        client.set_os_mode(app, "on")
        ime._poll(app)
        assert agent.recv(1024) == b"ime-control 1\n"
        client.reply(app, request(app))
        agent.sendall(b"ime-control 1\ncom.apple.keylayout.ABC\n")
        ime._poll(app)
        assert agent.recv(1024) == b"select 1 ko\n"
        agent.sendall(b"result 1 o")
        ime._poll(app)
        assert app._ime_mode_change is not None
        agent.sendall(b"k\ncom.apple.inputmethod.Korean.2SetKorean\n")
        ime._poll(app)
        assert app.ime_state == "한" and app._ime_mode_change is None
        assert client.current_feedback(app) == "EN→한"


async def test_legacy_and_disconnected_agents_do_not_get_select_or_replay():
    for negotiated in (False, True):
        sock, agent = socket.socketpair()
        with sock, agent:
            sock.setblocking(False)
            agent.setblocking(False)
            app = _App()
            app._ime_sock = sock
            client.set_os_mode(app, "on")
            ime._poll(app)
            assert agent.recv(1024) == b"ime-control 1\n"
            client.reply(app, request(app))
            if negotiated:
                agent.sendall(b"ime-control 1\n")
                ime._poll(app)
                assert agent.recv(1024) == b"select 1 ko\n"
                agent.close()
            else:
                app._ime_agent_wire.hello_until = 0
                agent.sendall(b"com.apple.keylayout.ABC\n")
            ime._poll(app)
            assert app._ime_mode_change is None
            assert client.current_feedback(app) == "한!"
        fresh, replacement = socket.socketpair()
        with fresh, replacement:
            fresh.setblocking(False)
            replacement.setblocking(False)
            app._ime_sock = fresh
            app._ime_agent_wire = None
            ime._poll(app)
            assert replacement.recv(1024) == b"ime-control 1\n"

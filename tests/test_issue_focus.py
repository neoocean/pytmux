"""External issue focus selects a live registration through one running GUI."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

from harness import running_server, wait_for
from pytmuxlib import ipc, issue_focus as focus, protocol
from pytmuxlib.issue_registration import IssueRegistrations, Lease, Run
from pytmuxlib.model import ClientConn, Pane, Session, Tab, Window
from pytmuxlib.servertree import ServerTreeMixin


GENERATION = "claude-run"


def register(server, session, tab, pane):
    manager = server.issue_registrations
    badge = {"gid": "issue/5963", "registrationId": "registration-1"}
    manager.runs[pane.pane_key] = Run(42, GENERATION, Lease(
        badge, {}, manager.clock() + 100, manager.clock() + 30,
    ))
    return {**badge, "deviceId": server.issue_device_id, "serverLifetimeId": server.boot_id,
            "generation": GENERATION, "sessionRef": session.name, "paneRef": pane.pane_key,
            "wid": tab.wid}


def selection(session):
    return session.active_tab, session.active_window.active_pane


class GuiWriter:
    def __init__(self):
        self.frame = None
        self.closed = False

    def get_extra_info(self, name):
        return ("127.0.0.1", 1234) if name == "peername" else None

    def is_closing(self):
        return self.closed

    def write(self, data):
        self.frame = data

    async def drain(self):
        pass


class Fixture(ServerTreeMixin):
    def __init__(self):
        self.running = True
        self.auth_token = "server-token"
        self.issue_device_id = "device"
        self.boot_id = "boot"
        self.pane = Pane(-1, -1, 80, 24)
        self.pane.pane_key = "a" * 16
        self.session = Session("registered", self.pane)
        self.original = self.session.active_tab
        self.original.name = "duplicate"
        self.other = Tab(1, "duplicate", Window(Pane(-1, -1, 80, 24)))
        self.session.tabs.append(self.other)
        self.other_session = Session("another-session", Pane(-1, -1, 80, 24))
        self.sessions = {session.name: session for session in (self.session, self.other_session)}
        self.clients = []
        self.offers = asyncio.Queue()
        self.redraw = []
        self.tasks = []
        self.issue_registrations = IssueRegistrations(
            self, identity=SimpleNamespace(still_running=lambda pids: dict.fromkeys(pids, GENERATION)),
        )
        self.target = register(self, self.session, self.original, self.pane)
        self.select_window(self.session, 1)

    def attach(self, session, recent, registered=True):
        client = ClientConn(GuiWriter())
        client.session = session
        client.focus_at = recent
        self.clients.append(client)
        if registered:
            focus.gui_command(self, client, ["register"])
        return client

    async def _send_to(self, client, frame):
        self.offers.put_nowait((client, frame[focus.GUI_FIELD]))
        return True

    async def _send_full(self, client):
        self.redraw.append(client)

    def _spawn(self, coro, _):
        self.tasks.append(asyncio.create_task(coro))


async def test_current_wid_and_exact_pane_follow_move_rename_reorder_and_split():
    fixture = Fixture()
    session = fixture.session
    fixture.select_window(session, 0)
    assert fixture.move_pane_to_tab(session, fixture.pane.id, 1)
    assert fixture.original not in session.tabs
    spare = Tab(1, "duplicate", Window(Pane(-1, -1, 80, 24)))
    session.tabs.append(spare)
    fixture.rename_window(session, "renamed")
    fixture.move_window(session, 1)
    fixture.select_window(session, 0)
    older = fixture.attach(session, 1)
    newest = fixture.attach(session, 2)
    wrong_session = fixture.attach(fixture.other_session, 4)
    terminal = fixture.attach(session, 9, registered=False)
    task = asyncio.create_task(focus.focus_verified_target(fixture, fixture.target))
    gui, offer = await asyncio.wait_for(fixture.offers.get(), 2)
    assert gui is newest
    for client in (older, wrong_session, terminal):
        focus.gui_command(fixture, client, [offer["id"], "ready"])
    assert selection(session)[0] is spare
    focus.gui_command(fixture, newest, [offer["id"], "ready"])
    assert await wait_for(lambda: newest.writer.frame, timeout=2), "GUI 에 activate 프레임이 안 갔다"
    activate = json.loads(newest.writer.frame[4:])[focus.GUI_FIELD]
    assert activate["phase"] == "activate"
    assert (activate["wid"], activate["pane"]) == (fixture.other.wid, fixture.pane.id)
    assert selection(session) == (fixture.other, fixture.pane)
    assert not any(client.writer.frame for client in (older, wrong_session, terminal))
    focus.gui_command(fixture, newest, [offer["id"], "foreground_denied"])
    assert await task == "foreground_denied"
    await asyncio.gather(*fixture.tasks)
    assert wrong_session not in fixture.redraw


async def test_inactive_device_boot_session_registration_or_run_leaves_selection_alone():
    fixture = Fixture()
    gui = fixture.attach(fixture.session, 1)
    before = selection(fixture.session)
    for key in ("deviceId", "serverLifetimeId", "sessionRef", "registrationId", "generation", "gid"):
        assert await focus.focus_verified_target(fixture, {**fixture.target, key: "old"}) == "ended"
    run = fixture.issue_registrations.runs[fixture.pane.pane_key]
    lease = run.lease
    run.pending = object()
    assert await focus.focus_verified_target(fixture, fixture.target) == "ended"
    run.pending = None
    lease.expires = 0
    assert await focus.focus_verified_target(fixture, fixture.target) == "ended"
    lease.expires = fixture.issue_registrations.clock() + 100
    fixture.session.tabs.remove(fixture.original)
    fixture.session.active_index = 0
    assert await focus.focus_verified_target(fixture, fixture.target) == "ended"
    assert selection(fixture.session) == before and not gui.writer.frame
    assert fixture.offers.empty()


async def test_no_gui_and_races_during_readiness_or_process_lookup():
    fixture = Fixture()
    fixture.attach(fixture.other_session, 5)
    fixture.attach(fixture.session, 4, registered=False)
    assert await focus.focus_verified_target(fixture, fixture.target) == "no_gui"
    gui = fixture.attach(fixture.session, 1)
    for race in ("disconnect", "selection", "move", "dead_generation", "replace_registration"):
        fixture.select_window(fixture.session, 1)
        task = asyncio.create_task(focus.focus_verified_target(fixture, fixture.target))
        _, offer = await asyncio.wait_for(fixture.offers.get(), 2)
        assert await focus.focus_verified_target(fixture, fixture.target) == "busy"
        if race == "disconnect":
            focus.gui_disconnected(gui)
            assert await task == "no_gui"
            continue
        if race == "selection":
            fixture.select_window(fixture.session, 0)
        if race == "move":
            other_pane = fixture.other.window.active_pane
            fixture.original.window, fixture.other.window = fixture.other.window, fixture.original.window
        if race == "dead_generation":
            fixture.issue_registrations.identity.still_running = lambda _: {42: "new-process"}
        if race == "replace_registration":
            run = fixture.issue_registrations.runs[fixture.pane.pane_key]
            fixture.issue_registrations.identity.still_running = lambda _: {42: GENERATION}
            run.lease.registration["registrationId"] = "replacement"
        before = selection(fixture.session)
        focus.gui_command(fixture, gui, [offer["id"], "ready"])
        assert await task == "ended"
        assert selection(fixture.session) == before
        if race == "move":
            fixture.original.window, fixture.other.window = fixture.other.window, fixture.original.window
            assert fixture.other.window.active_pane is other_pane
    assert not gui.writer.frame and not fixture.redraw


async def test_move_during_process_lookup_with_unchanged_selection_is_rejected():
    fixture = Fixture()
    spare = Tab(2, "also duplicate", Window(Pane(-1, -1, 80, 24)))
    fixture.session.tabs.append(spare)
    gui = fixture.attach(fixture.session, 1)
    started, finish = threading.Event(), threading.Event()

    def still_running(_):
        started.set()
        assert finish.wait(4)
        return {42: GENERATION}

    fixture.issue_registrations.identity.still_running = still_running
    task = asyncio.create_task(focus.focus_verified_target(fixture, fixture.target))
    _, offer = await asyncio.wait_for(fixture.offers.get(), 2)
    focus.gui_command(fixture, gui, [offer["id"], "ready"])
    before = selection(fixture.session)
    try:
        assert await asyncio.to_thread(started.wait, 2)
        fixture.original.window, spare.window = spare.window, fixture.original.window
    finally:
        finish.set()
    assert await task == "ended"
    assert selection(fixture.session) == before and not gui.writer.frame


async def test_the_gui_offer_goes_to_both_names_and_to_nobody_else():
    """`native_overlay` 는 `issue_focus` 라는 이름이 따로 없던 때의 GUI 다(pytmux-1098)."""
    async with running_server() as (server, _, endpoint):
        for cap, want in (("issue_focus", True), ("native_overlay", True), ("img", False)):
            reader, writer = await ipc.open_connection(endpoint)
            try:
                await protocol.write_msg(writer, {"t": "hello", "token": server.auth_token,
                                                  "caps": [cap]})
                status = await _read_until(reader, lambda msg: msg.get("t") == "status")
                assert (status.get(focus.GUI_COMMAND) is True) == want, cap
            finally:
                writer.close()


async def _read_until(reader, predicate):
    async with asyncio.timeout(4):
        while (message := await protocol.read_msg(reader)) is not None:
            if predicate(message):
                return message
    raise AssertionError("GUI connection ended")


async def test_authenticated_ipc_handshake_and_ordinary_selection_fallback():
    async with running_server() as (server, _, endpoint):
        session = server.ensure_default_session(80, 24)
        pane, tab = session.active_window.active_pane, session.active_tab
        target = register(server, session, tab, pane)
        server.new_window(session)
        other = session.active_tab
        unauthorized = await focus.context._exchange(endpoint, {
            "t": focus.REQUEST_TYPE, "token": server.auth_token, "target": target,
        })
        assert unauthorized["result"] == "forbidden" and session.active_tab is other
        proof = focus._proof(server._issue_context_key, server.auth_token, target)
        tampered = await focus.context._exchange(endpoint, {
            "t": focus.REQUEST_TYPE, "token": server.auth_token, "local_proof": proof,
            "target": {**target, "wid": other.wid},
        })
        assert tampered["result"] == "forbidden" and session.active_tab is other
        with patch.object(server, "_remote_status_override", return_value={
            "t": "status", focus.GUI_FIELD: {"phase": "activate"}, focus.GUI_COMMAND: True,
        }):
            assert server._status_msg(session, full=False, client=object()) == {"t": "status"}
        reader, writer = await ipc.open_connection(endpoint)
        try:
            await protocol.write_msg(writer, {"t": "hello", "token": server.auth_token,
                                               "caps": ["issue_focus"]})
            await _read_until(reader, lambda msg: msg.get(focus.GUI_COMMAND) is True)

            async def gui_reply(*args):
                await protocol.write_msg(writer, {"t": "cmd", "action": "plugin_cmd",
                                                  "name": focus.GUI_COMMAND, "args": list(args)})

            await gui_reply("register")
            await protocol.write_msg(writer, {"t": "ping", "ts": 1})
            await _read_until(reader, lambda msg: msg.get("t") == "pong")
            identity = SimpleNamespace(still_running=lambda _: {42: GENERATION})
            with patch.object(server.issue_registrations, "identity", identity), \
                    patch.object(server, "_handle_input", side_effect=AssertionError("input")), \
                    patch.object(server, "spawn_pane", side_effect=AssertionError("new pane")):
                task = asyncio.create_task(focus.request_focus(endpoint, target))
                offer = (await _read_until(reader, lambda msg: focus.GUI_FIELD in msg))[focus.GUI_FIELD]
                assert offer["phase"] == "offer" and session.active_tab is other
                await gui_reply(offer["id"], "ready")
                await _read_until(reader, lambda msg: msg.get("t") == "layout" and msg["active"] == pane.id)
                activate = (await _read_until(reader, lambda msg: focus.GUI_FIELD in msg))[focus.GUI_FIELD]
                assert activate["phase"] == "activate" and activate["wid"] == tab.wid
                await gui_reply(activate["id"], "focused")
                assert await task == "focused"
            assert selection(session) == (tab, pane) and len(session.tabs) == 2
            await protocol.write_msg(writer, {"t": "cmd", "action": "select_window",
                                               "index": other.index, "wid": 10**9})
            await _read_until(reader, lambda msg: msg.get("t") == "status" and any(
                entry["wid"] == other.wid and entry["active"] for entry in msg.get("windows", ())))
            assert session.active_tab is other
        finally:
            writer.close()
            await writer.wait_closed()

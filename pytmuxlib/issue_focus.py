"""Apply an issue target already consumed by the trusted device receiver."""
from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import subprocess
import time

from . import ipc, issue_pane_context as context, protocol

REQUEST_TYPE = "issue-focus"
GUI_COMMAND = "__pytmux_issue_focus_v1"
GUI_FIELD = "_issue_focus_v1"
#: 이 기능을 받는 GUI 의 광고. 둘째는 이 이름이 따로 없던 때의 GUI 다(pytmux-1098).
GUI_CAPS = frozenset({"issue_focus", "native_overlay"})
TIMEOUT = 8
_TARGET_FIELDS = {
    "gid": 512, "registrationId": 160, "deviceId": 160,
    "serverLifetimeId": 160, "generation": 160, "sessionRef": 512, "paneRef": 16,
}


def _valid_target(target):
    return (
        isinstance(target, dict)
        and all(isinstance(value := target.get(key), str) and 0 < len(value) <= limit
                for key, limit in _TARGET_FIELDS.items())
        and re.fullmatch("[0-9a-f]{16}", target["paneRef"]) is not None
        and type(target.get("wid")) is int and 0 <= target["wid"] < 2**53
    )


def _proof(key, token, target):
    body = {field: target[field] for field in (*_TARGET_FIELDS, "wid")}
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hmac.digest(key, f"pytmux-issue-focus-v1:{token}:{payload}".encode("ascii"),
                       "sha256").hex()


async def request_focus(endpoint: str, target: dict) -> str:
    """Send the consumed target to an existing local server; never start one."""
    if not _valid_target(target):
        return "invalid"
    try:
        kind = ipc.parse_endpoint(endpoint)
        if kind[0] == "tcp" and kind[1].lower() != "localhost" and not context._loopback(kind[1]):
            return "forbidden"
        token = await asyncio.to_thread(ipc.read_token, endpoint)
        if not token:
            return "unavailable"
        key = await asyncio.to_thread(context.load_install_key)
        reply = await asyncio.wait_for(context._exchange(endpoint, {
            "t": REQUEST_TYPE, "token": token, "target": target,
            "local_proof": _proof(key, token, target),
        }), TIMEOUT + 1)
        if isinstance(reply, dict) and reply.get("t") == REQUEST_TYPE:
            status = reply.get("result")
            if status in ("focused", "ended", "no_gui", "foreground_denied",
                          "busy", "unavailable", "invalid", "forbidden"):
                return status
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
        pass
    return "unavailable"


async def local_request(server, request, writer):
    target = request.get("target")
    proof = request.get("local_proof")
    key, token = server._issue_context_key, server.auth_token
    if not key or not token or not context.local_transport(writer):
        return "forbidden"
    if not _valid_target(target):
        return "invalid"
    if not (isinstance(proof, str) and proof.isascii()
            and hmac.compare_digest(proof, _proof(key, token, target))):
        return "forbidden"
    return await focus_verified_target(server, target)


def gui_command(server, client, args):
    if not server.auth_token or not context.local_transport(client.writer):
        return
    if args == ["register"]:
        client.issue_focus_gui = True
        return
    pending = getattr(client, "issue_focus_reply", None)
    if (pending and isinstance(args, list) and len(args) == 2
            and args[0] == pending[0] and args[1] in pending[1] and not pending[2].done()):
        pending[2].set_result(args[1])


def gui_disconnected(client):
    pending = getattr(client, "issue_focus_reply", None)
    if pending and not pending[2].done():
        pending[2].set_result("no_gui")


def _resolve(server, target):
    registrations = server.issue_registrations
    if (not server.running or registrations.closing or not server.issue_device_id
            or server.issue_device_id != target["deviceId"]
            or server.boot_id != target["serverLifetimeId"]):
        return None
    ref = target["paneRef"]
    registration = registrations.active(ref)
    run = registrations.runs.get(ref)
    if (not registration or not run or registration.get("endedAt")
            or registration["registrationId"] != target["registrationId"]
            or registration["gid"] != target["gid"] or run.generation != target["generation"]):
        return None
    session = server.sessions.get(target["sessionRef"])
    if session:
        # The consumed wid may predate a move. Resolve by pane key within the exact
        # registered session and retain the resulting object identities until commit.
        for tab in session.tabs:
            for pane in tab.window.panes():
                if pane.pane_key == ref:
                    return run, session, tab, tab.window, pane
    return None


def _selection(session):
    window = session.active_window
    return session.active_tab, window.active_pane if window else None


def _matches(current, snapshot):
    return current is not None and all(a is b for a, b in zip(current, snapshot))


async def focus_verified_target(server, target: dict) -> str:
    """Route one consumed target on the running server's event loop (also used by relay)."""
    if not _valid_target(target):
        return "invalid"
    found = _resolve(server, target)
    if not found:
        return "ended"
    run, session, tab, window, pane = found
    if getattr(session, "issue_focus_pending", False) or session.popup:
        return "busy"
    candidates = [client for client in server.clients if client.session is session
                  and getattr(client, "issue_focus_gui", False) and not client.writer.is_closing()]
    if not candidates:
        return "no_gui"
    client = max(candidates, key=lambda c: max(c.focus_at, c.last_active))
    if getattr(client, "issue_focus_reply", None):
        return "busy"
    selection = _selection(session)
    remote = client.remote_view
    request_id = secrets.token_hex(16)
    deadline = int((time.time() + TIMEOUT) * 1000)
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    session.issue_focus_pending = True
    client.issue_focus_reply = request_id, ("ready", "busy"), ready
    try:
        async with asyncio.timeout(TIMEOUT):
            offer = {"id": request_id, "phase": "offer", "deadline": deadline}
            if not await server._send_to(client, {"t": "status", GUI_FIELD: offer}):
                return "no_gui"
            response = await ready
            if response != "ready":
                return response
            try:
                identity = server.issue_registrations._identity()
                alive = await asyncio.to_thread(identity.still_running, {run.pid})
            except (ImportError, OSError, subprocess.SubprocessError):
                return "ended"
            # Recheck and mutate without giving up the server event loop.
            if (client not in server.clients or client.session is not session
                    or client.writer.is_closing()):
                return "no_gui"
            if (alive.get(run.pid) != target["generation"]
                    or not _matches(_resolve(server, target), found)
                    or not _matches(_selection(session), selection)
                    or client.remote_view != remote or session.popup
                    or int(time.time() * 1000) >= deadline):
                return "ended"
            if not server.select_issue_pane(session, tab.wid, pane):
                return "ended"
            client.remote_view = None
            # Session selection is shared. Only the elected window receives the
            # activation frame; the other viewers get their normal redraw.
            for other in server.clients:
                if other is not client and other.session is session:
                    server._spawn(server._send_full(other), "issue_focus_redraw")
            await server._send_full(client)
            async with client.write_lock:
                if (client.session is not session or client.remote_view or session.popup
                        or not _matches(_resolve(server, target), found)
                        or not _matches(_selection(session), (tab, pane))):
                    return "ended"
                reply = loop.create_future()
                client.issue_focus_reply = request_id, ("focused", "foreground_denied", "ended"), reply
                frame = {**offer, "phase": "activate", "boot": server.boot_id,
                         "session": session.name, "wid": tab.wid, "pane": pane.id}
                if not await protocol.write_msg(client.writer, {"t": "status", GUI_FIELD: frame}):
                    return "unavailable"
            response = await reply
            if response == "no_gui":
                return "unavailable"
            if response in ("focused", "foreground_denied") and (
                    client.session is not session or client.remote_view or session.popup
                    or not _matches(_resolve(server, target), found)
                    or not _matches(_selection(session), (tab, pane))):
                return "ended"
            return response
    except (OSError, asyncio.TimeoutError):
        return "unavailable"
    finally:
        session.issue_focus_pending = False
        client.issue_focus_reply = None

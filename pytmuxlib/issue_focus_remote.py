"""Receive an approved issue focus request on the existing Windows server."""
from __future__ import annotations

import asyncio
import http.client
import json
import re
import time
import urllib.error
import urllib.request

from . import ipc, issue_focus
from .issue_focus_win import _load_config, _NoRedirect, _read_object

_RECEIPT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MAX_FOCUS_MS = 9000


def _post(origin, credential, body, timeout):
    request = urllib.request.Request(
        origin + "/issue-focus/consume", data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {credential}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            return response.status, _read_object(response) if response.status == 200 else None
    except urllib.error.HTTPError as response:
        with response:
            return response.code, None


async def apply_delivery(server, delivery):
    """Apply one delivery in this server lifetime and report its outcome."""
    if not isinstance(delivery, dict) or not _RECEIPT.fullmatch(str(delivery.get("receipt", ""))):
        return None
    receipt = delivery["receipt"]
    target = delivery.get("target")
    start_by, expires = delivery.get("startBy"), delivery.get("expiresAt")
    if (not issue_focus._valid_target(target) or target["deviceId"] != server.issue_device_id
            or target["serverLifetimeId"] != server.boot_id
            or type(start_by) is not int or type(expires) is not int):
        return None
    now = int(time.time() * 1000)
    if now >= min(start_by, expires):
        return {"op": "result", "receipt": receipt, "status": "expired", "focusMs": 0}
    if expires - now > _MAX_FOCUS_MS or start_by - now > 4000:
        return None
    if not server.running or server.issue_registrations.closing:
        return {"op": "result", "receipt": receipt, "status": "no_gui", "focusMs": 0}
    started = time.monotonic()
    try:
        async with asyncio.timeout((expires - now) / 1000):
            status = await issue_focus.focus_verified_target(server, target)
    except TimeoutError:
        status = "expired"
    elapsed = min(_MAX_FOCUS_MS, round((time.monotonic() - started) * 1000))
    return {"op": "result", "receipt": receipt, "status": status, "focusMs": elapsed}


async def receive_issue_focus(server):
    """Hold one outbound HTTPS poll. An idle poll carries no focus request."""
    if not ipc.IS_WINDOWS:
        return
    while server.running and not server.issue_registrations.closing:
        try:
            origin, credential, endpoint = await asyncio.to_thread(_load_config)
            if server.issue_device_id and ipc.parse_endpoint(endpoint) == ipc.parse_endpoint(server.sock_path):
                poll = {"op": "receive", "deviceId": server.issue_device_id, "serverLifetimeId": server.boot_id}
                status, delivery = await asyncio.to_thread(_post, origin, credential, poll, 25)
                if status == 200:
                    result = await apply_delivery(server, delivery)
                    if result:
                        await asyncio.to_thread(_post, origin, credential, result, 5)
                    continue
                if status == 204:
                    await asyncio.sleep(0.25)
                    continue
        except (OSError, KeyError, ValueError, http.client.HTTPException, RecursionError):
            pass
        await asyncio.sleep(5)

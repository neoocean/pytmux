"""Receive Windows OS links and hand verified targets to the local focus IPC.

Provision %LOCALAPPDATA%/pytmux/issue-focus.json for the signed-in user with
`origin` (the HTTPS issue web origin) and `deviceCredential` (from device
approval). `endpoint` is optional for a non-default local pytmux server.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import ipc, issue_focus


_URI = re.compile(r"pytmux://focus/v1/([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
_MAX_TOKEN = 8192
_MAX_RESPONSE = 16_384
_CONSUME_ERRORS = {
    (400, "invalid"), (403, "forbidden"), (403, "device_unapproved"),
    (409, "inactive"), (409, "replayed"), (410, "expired"),
}


def _parse_uri(uri: str) -> tuple[str, str]:
    if len(uri) <= len("pytmux://focus/v1/") + _MAX_TOKEN and (match := _URI.fullmatch(uri)):
        token = match[1]
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        gid = claims.get("gid") if isinstance(claims, dict) else None
        if (isinstance(gid, str) and gid.strip() and len(gid.encode("utf-16-le")) <= 1024
                and not re.search(r"[\x00-\x1f\x7f]", gid)):
            # This claim is only a routing hint. The issue server verifies it against the token.
            return token, gid
    raise ValueError("invalid issue focus link")


def _load_config() -> tuple[str, str, str]:
    path = Path(os.environ["LOCALAPPDATA"]) / "pytmux" / "issue-focus.json"
    with path.open("rb") as file:
        settings = _read_object(file)
    origin = settings.get("origin")
    credential = settings.get("deviceCredential")
    endpoint = settings.get("endpoint", ipc.default_endpoint())
    if (not isinstance(origin, str)
            or not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?/?", origin)
            or not isinstance(credential, str) or not re.fullmatch(r"ifd_[A-Za-z0-9_-]{43}", credential)
            or not isinstance(endpoint, str)):
        raise ValueError("invalid issue focus settings")
    port = urllib.parse.urlsplit(origin).port
    transport = ipc.parse_endpoint(endpoint)
    if port == 0 or transport[0] != "tcp" or not 0 <= transport[2] <= 65535:
        raise ValueError("invalid issue focus endpoints")
    if (transport[1].lower() != "localhost" and
            not ipaddress.ip_address(transport[1]).is_loopback):
        raise ValueError("issue focus requires local IPC")
    return origin.rstrip("/"), credential, endpoint


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_object(stream) -> dict:
    data = stream.read(_MAX_RESPONSE + 1)
    if len(data) > _MAX_RESPONSE:
        raise ValueError("oversize issue focus JSON")
    body = json.loads(data)
    if not isinstance(body, dict):
        raise ValueError("invalid issue focus JSON")
    return body


def _consume(origin: str, credential: str, token: str, gid: str) -> tuple[str, dict | None]:
    request = urllib.request.Request(
        origin + "/issue-focus/consume",
        data=json.dumps({"gid": gid, "token": token}).encode("utf-8"),
        headers={"Authorization": f"Bearer {credential}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=5) as response:
            if response.status == 200:
                target = _read_object(response).get("target")
                if issue_focus._valid_target(target) and target["gid"] == gid:
                    return "accepted", target
    except urllib.error.HTTPError as response:
        with response:
            if response.code in {status for status, _ in _CONSUME_ERRORS}:
                error = _read_object(response).get("error")
                if isinstance(error, str) and (response.code, error) in _CONSUME_ERRORS:
                    return error, None
    return "unavailable", None


async def receive_focus_url(uri: str) -> str:
    try:
        token, gid = _parse_uri(uri)
    except (ValueError, RecursionError):
        return "invalid"
    try:
        origin, credential, endpoint = _load_config()
    except (OSError, KeyError, ValueError, RecursionError):
        return "unconfigured"
    try:
        status, target = await asyncio.to_thread(_consume, origin, credential, token, gid)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return "unavailable"
    if target is None:
        return status
    result = await issue_focus.request_focus(endpoint, target)
    return "local_unavailable" if result == "unavailable" else result


_MESSAGES = {
    "invalid": "올바른 pytmux 포커스 링크가 아닙니다. 이슈 상세에서 다시 시도하세요.",
    "unconfigured": "이 Windows 사용자에 pytmux 수신 주소 또는 승인 자격을 설정하세요.",
    "no_gui": "실행 중인 pytmux GUI가 없습니다.",
    "local_unavailable": "실행 중인 pytmux GUI를 찾을 수 없거나 연결에 실패했습니다.",
    "foreground_denied": "탭을 선택했지만 Windows가 창 전면화를 허용하지 않았습니다. 기존 창을 확인하세요.",
    "busy": "pytmux GUI가 다른 작업을 처리 중입니다. 이슈 상세에서 다시 시도하세요.",
    "device_unapproved": "이 기기의 pytmux 포커스 승인을 확인하세요.",
    "forbidden": "이 기기 또는 계정에는 요청 권한이 없습니다. 이슈 상세를 확인하세요.",
    "unavailable": "이슈 서버에서 포커스 요청을 확인할 수 없습니다. 이슈 상세에서 다시 시도하세요.",
}


def _report(status: str) -> None:
    message = _MESSAGES.get(status, "탭이 종료되었거나 링크가 만료되었습니다. 이슈 상세에서 다시 시도하세요.")
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    else:
        from ctypes import windll

        windll.user32.MessageBoxW(None, message, "pytmux", 0x30)


def main(args: list[str]) -> int:
    status = asyncio.run(receive_focus_url(args[0])) if len(args) == 1 else "invalid"
    if status == "focused":
        return 0
    _report(status)
    return 1

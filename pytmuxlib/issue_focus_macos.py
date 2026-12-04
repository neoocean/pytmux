"""Receive macOS issue links using the same consume and local IPC as Windows.

Set origin (HTTPS) and deviceCredential in
~/Library/Application Support/pytmux/issue-focus.json after device approval.
Set endpoint only to select a different local server.
"""

from __future__ import annotations

import asyncio
import http.client
from pathlib import Path
import posixpath
import re
from urllib.parse import urlsplit

from . import ipc, issue_focus, issue_focus_win as receiver
from .issue_pane_context import _loopback


def _config_path() -> Path:
    return Path.home() / "Library" / "Application Support" / "pytmux" / "issue-focus.json"


def _load_config() -> tuple[str, str, str]:
    with _config_path().open("rb") as file:
        settings = receiver._read_object(file)
    origin = settings.get("origin")
    credential = settings.get("deviceCredential")
    if (not isinstance(origin, str)
            or not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?/?", origin)
            or urlsplit(origin).port == 0
            or not isinstance(credential, str)
            or not re.fullmatch(r"ifd_[A-Za-z0-9_-]{43}", credential)):
        raise ValueError("invalid issue focus settings")

    endpoint = settings["endpoint"] if "endpoint" in settings else ipc.default_endpoint()
    if not isinstance(endpoint, str) or "\0" in endpoint:
        raise ValueError("invalid issue focus endpoint")
    transport = ipc.parse_endpoint(endpoint)
    if transport[0] == "unix":
        if not posixpath.isabs(transport[1]):
            raise ValueError("issue focus requires an absolute socket path")
    elif not (0 <= transport[2] <= 65535
              and (transport[1].lower() == "localhost" or _loopback(transport[1]))):
        raise ValueError("issue focus requires local IPC")
    return origin.rstrip("/"), credential, endpoint


async def receive_focus_url(uri: str) -> str:
    try:
        token, gid = receiver._parse_uri(uri)
    except (ValueError, RecursionError):
        return "invalid"
    try:
        origin, credential, endpoint = _load_config()
    except (OSError, ValueError, RecursionError):
        return "unconfigured"
    try:
        status, target = await asyncio.to_thread(receiver._consume, origin, credential, token, gid)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return "unavailable"
    if target is None:
        return status
    result = await issue_focus.request_focus(endpoint, target)
    return "local_unavailable" if result == "unavailable" else result


def main(args: list[str]) -> int:
    status = asyncio.run(receive_focus_url(args[0])) if len(args) == 1 else "invalid"
    if status == "focused":
        return 0

    # The app reads this fixed text from stdout. It discards interpreter stderr.
    if status == "unconfigured":
        print("이 macOS 사용자에 pytmux 수신 주소와 승인 자격을 설정하세요.")
    elif status == "foreground_denied":
        print("탭을 선택했지만 macOS가 창 전면화를 허용하지 않았습니다. 기존 창을 확인하세요.")
    else:
        print(receiver._MESSAGES.get(
            status, "탭이 종료되었거나 링크가 만료되었습니다. 이슈 상세에서 다시 시도하세요.",
        ))
    return 1

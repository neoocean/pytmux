"""Local, read-only lookup for an issue integration running inside a pytmux pane."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import tempfile

from . import ipc, protocol


REQUEST_TYPE = "issue-pane-context"
ENV_DEVICE_ID = "PYTMUX_DEVICE_ID"
ENV_PANE_REF = "PYTMUX_PANE_REF"
_REF = re.compile(r"[0-9a-f]{16}")


def _key_path() -> Path:
    if ipc.IS_WINDOWS or ipc.pytmux_home():
        directory = Path(ipc.default_state_dir())
        if ipc.IS_WINDOWS:
            ok, detail = ipc.ensure_private_state_dir(str(directory))
            if not ok:
                raise PermissionError(detail)
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        directory = base / "pytmux"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        ipc._validate_state_dir(str(directory))
        directory.chmod(0o700)
    return directory / "issue-context.key"


def _read_key(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (
        not ipc.IS_WINDOWS and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise PermissionError(f"Invalid issue context key permissions: {path}")
    with path.open("rb") as stream:
        key = stream.read(33)
    if len(key) != 32:
        raise ValueError(f"Invalid issue context key: {path}")
    return key


def load_install_key(*, create: bool = False) -> bytes:
    """Read the private install key, atomically publishing it on first server boot."""
    path = _key_path()
    try:
        return _read_key(path)
    except FileNotFoundError:
        if not create:
            raise
    fd, temporary = tempfile.mkstemp(prefix=".issue-context-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(secrets.token_bytes(32))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            if ipc.IS_WINDOWS:
                os.rename(temporary, path)  # Windows rename fails if the target exists.
            else:
                os.link(temporary, path)
        except FileExistsError:
            pass
        return _read_key(path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def device_id(key: bytes) -> str:
    return hmac.digest(key, b"pytmux-device-id-v1", "sha256").hex()


def local_proof(key: bytes, token: str, pane_ref: str) -> str:
    # The ordinary IPC token is also sent across SSH by stdio-proxy. The
    # install key stays on disk. Bind the proof to this boot's token and pane.
    message = f"pytmux-issue-pane-context-v1:{token}:{pane_ref}".encode("ascii")
    return hmac.digest(key, message, "sha256").hex()


def _loopback(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return addr.is_loopback or (
        isinstance(addr, ipaddress.IPv6Address)
        and addr.ipv4_mapped is not None and addr.ipv4_mapped.is_loopback
    )


def local_transport(writer: asyncio.StreamWriter) -> bool:
    sock = writer.get_extra_info("socket")
    if sock is not None and sock.family == getattr(socket, "AF_UNIX", None):
        return True
    peer = writer.get_extra_info("peername")
    return isinstance(peer, tuple) and bool(peer) and _loopback(peer[0])


def authorized(server, request: dict, writer: asyncio.StreamWriter) -> bool:
    """Check local authorization after the normal IPC handshake checks."""
    key = server._issue_context_key
    ref = request.get("pane_ref")
    proof = request.get("local_proof")
    return (
        key is not None and bool(server.auth_token) and local_transport(writer)
        and isinstance(ref, str) and _REF.fullmatch(ref) is not None
        and isinstance(proof, str) and proof.isascii()
        and hmac.compare_digest(proof, local_proof(key, server.auth_token, ref))
    )


def resolve_pane_context(server, pane_ref: str) -> dict | None:
    """Read the live session tree on the server event loop."""
    if server.issue_device_id is None:
        return None
    for session in server.sessions.values():
        for tab in session.tabs:
            if any(pane.pane_key == pane_ref for pane in tab.window.panes()):
                return {
                    "device_id": server.issue_device_id,
                    "server_lifetime_id": server.boot_id,
                    "session_ref": session.name,
                    "wid": tab.wid,
                    "tab_name": tab.name,
                    "pane_ref": pane_ref,
                }
    return None


async def _exchange(endpoint: str, request: dict):
    reader, writer = await ipc.open_connection(endpoint)
    try:
        if not local_transport(writer):
            return None
        await protocol.write_msg(writer, request)
        return await protocol.read_msg(reader)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


async def query_pane_context(endpoint: str, pane_ref: str) -> dict | None:
    """Resolve a pane using its inherited PYTMUX endpoint and pane reference."""
    if not endpoint or not isinstance(pane_ref, str) or not _REF.fullmatch(pane_ref):
        return None
    try:
        kind = ipc.parse_endpoint(endpoint)
        if kind[0] == "tcp":
            host = kind[1]
            if host.lower() != "localhost" and not _loopback(host):
                return None
            # A surviving Windows shell retains the previous resolved port.
            # Re-read the named endpoint's portfile on every query.
            endpoint = ipc.tcp_endpoint(ipc.endpoint_name(endpoint), host)
        key = await asyncio.to_thread(load_install_key)
        token = await asyncio.to_thread(ipc.read_token, endpoint)
        if not token:
            return None
        request = {
            "t": REQUEST_TYPE, "token": token, "pane_ref": pane_ref,
            "local_proof": local_proof(key, token, pane_ref),
        }
        response = await asyncio.wait_for(_exchange(endpoint, request), 5)
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
        return None
    if not isinstance(response, dict) or response.get("t") != REQUEST_TYPE:
        return None
    context = response.get("context")
    if (isinstance(context, dict) and context.get("device_id") == device_id(key)
            and context.get("pane_ref") == pane_ref):
        return context
    return None


if __name__ == "__main__":
    print(json.dumps(asyncio.run(query_pane_context(
        os.environ.get("PYTMUX", ""), os.environ.get(ENV_PANE_REF, ""),
    ))))

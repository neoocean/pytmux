"""Server-owned issue tab leases and their authenticated local IPC."""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import datetime
import importlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from . import ipc, issue_pane_context as context

REQUEST_TYPE = "issue-tab-lifecycle"
RENEW_INTERVAL = 30
RETRY_INTERVAL = 5
LEASE_SECONDS = 120
COMMAND = Path(__file__).resolve().parents[2] / "issue" / "src" / "issuebadgeclaim.mjs"


def result(act, code):
    return {"act": act, "code": code}


async def local_request(operation, *, env=os.environ, **fields):
    endpoint, ref = env.get("PYTMUX"), env.get(context.ENV_PANE_REF)
    if not endpoint or not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{16}", ref):
        return result("skipped", "no_context")
    try:
        kind = ipc.parse_endpoint(endpoint)
        if kind[0] == "tcp":
            host = kind[1]
            if host.lower() != "localhost" and not context._loopback(host):
                return result("skipped", "no_context")
            endpoint = ipc.tcp_endpoint(ipc.endpoint_name(endpoint), host)
        key = await asyncio.to_thread(context.load_install_key)
        token = await asyncio.to_thread(ipc.read_token, endpoint)
        if token:
            reply = await asyncio.wait_for(context._exchange(endpoint, {
                **fields, "t": REQUEST_TYPE, "token": token, "pane_ref": ref,
                "local_proof": context.local_proof(key, token, ref),
                "operation": operation, "caller_pid": os.getpid(),
            }), 5)
            if isinstance(reply, dict) and reply.get("t") == REQUEST_TYPE:
                answer = reply.get("result")
                if isinstance(answer, dict):
                    return answer
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
        pass
    return result("unknown", "context_unavailable")


async def call_badge(operation, args, credentials):
    # Child input carries the token. Arguments, output and server logs omit it.
    child = None
    try:
        child = await asyncio.create_subprocess_exec(
            "node", str(COMMAND), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=subprocess.DEVNULL,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
        )
        payload = dict(operation=operation, args=args, **credentials)
        output, _ = await asyncio.wait_for(child.communicate(json.dumps(payload).encode()), 9)
        reply = json.loads(output)
        if child.returncode == 0 and isinstance(reply, dict):
            return reply
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
        pass
    finally:
        if child and child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            await child.wait()
    return result("unknown", "request_failed")


@dataclass
class Lease:
    registration: dict
    credentials: dict
    expires: float
    next_attempt: float

    def target(self, device, generation):
        return {
            "gid": self.registration["gid"],
            "registrationId": self.registration["registrationId"],
            "deviceId": device,
            "generation": generation,
        }


@dataclass
class Pending:
    args: dict
    credentials: dict
    deadline: float
    next_attempt: float
    task: asyncio.Task | None = None
    release_when_confirmed: bool = False


@dataclass
class Run:
    pid: int
    generation: str
    lease: Lease | None = None
    pending: Pending | None = None


class IssueRegistrations:
    def __init__(self, server, *, call=call_badge, clock=time.time, identity=None):
        self.server = server
        self.call = call
        self.clock = clock
        self.identity = identity
        self.runs = {}
        self.tasks = set()
        self.closing = False

    def _identity(self):
        return self.identity or importlib.import_module(
            "pytmuxlib.plugins.claude-code.issue_lifecycle")

    def _start(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def _lease(self, reply, credentials, sent, gid, registration_id=None):
        try:
            registration = reply["registration"]
            if (registration["gid"] != gid or registration.get("endedAt")
                    or not isinstance(registration["registrationId"], str)
                    or (registration_id and registration["registrationId"] != registration_id)):
                return None
            expires = datetime.fromisoformat(
                registration["expiresAt"].replace("Z", "+00:00")).timestamp()
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            return None
        # A slow response or a clock difference may shorten local validity.
        expires = min(expires, sent + LEASE_SECONDS)
        if expires > self.clock():
            return Lease(registration, credentials, expires, sent + RENEW_INTERVAL)
        return None

    async def _release(self, run, lease):
        return await self.call("release", lease.target(
            self.server.issue_device_id, run.generation), lease.credentials)

    def pane_closed(self, ref, *, release=True):
        run = self.runs.pop(ref, None)
        if not run:
            return None
        # In-flight register responses can still be cleaned up by _register.
        lease, run.lease = run.lease, None
        run.pending = None
        if release and lease:
            return self._start(self._release(run, lease))
        return None

    def active(self, ref):
        run = self.runs.get(ref)
        if not run or run.pending or not run.lease or run.lease.expires <= self.clock():
            return None
        return run.lease.registration

    async def _register(self, ref, run, pending):
        sent = self.clock()
        reply = await self.call("register", pending.args, pending.credentials)
        lease = self._lease(reply, pending.credentials, sent, pending.args["gid"])
        if self.runs.get(ref) is not run or run.pending is not pending:
            if lease:
                await self._release(run, lease)
            return result("skipped", "inactive")
        if lease and reply.get("act") == "registered":
            if pending.release_when_confirmed:
                try:
                    return await self._release(run, lease)
                finally:
                    if run.pending is pending:
                        run.pending = None
            previous, run.lease = run.lease, lease
            run.pending = None
            # Switching actor or home may leave an independent previous lease.
            if previous and previous.registration["registrationId"] != lease.registration["registrationId"]:
                await self._release(run, previous)
                if self.runs.get(ref) is not run or run.lease is not lease:
                    return result("skipped", "inactive")
            return reply
        if reply.get("act") in {"failed", "skipped", "ended"}:
            run.pending = None
            if reply["act"] == "ended":
                run.lease = None
            return reply
        pending.next_attempt = self.clock() + RETRY_INTERVAL
        return result("pending", "request_failed")

    async def _renew(self, ref, run, lease, pane):
        sent = self.clock()
        lease.next_attempt = sent + RENEW_INTERVAL
        target = lease.target(self.server.issue_device_id, run.generation)
        reply = await self.call("renew", {
            **target, "wid": pane["wid"], "tabName": pane["tab_name"],
        }, lease.credentials)
        if self.runs.get(ref) is not run or run.lease is not lease:
            return
        if reply.get("act") == "renewed":
            run.lease = self._lease(reply, lease.credentials, sent, target["gid"], target["registrationId"])
        elif reply.get("code") in {"inactive", "disabled", "forbidden", "state"}:
            run.lease = None
        else:
            lease.next_attempt = self.clock() + RETRY_INTERVAL

    async def sweep(self):
        if self.closing or not self.runs:
            return
        runs = list(self.runs.items())
        try:
            alive = await asyncio.to_thread(self._identity().still_running, {run.pid for _, run in runs})
        except (ImportError, OSError, subprocess.SubprocessError):
            return
        renewals = []
        now = self.clock()
        for ref, run in runs:
            if self.runs.get(ref) is not run:
                continue
            pane = context.resolve_pane_context(self.server, ref)
            releasing = run.pending and run.pending.release_when_confirmed
            if not releasing and (not pane or alive.get(run.pid) != run.generation):
                self.pane_closed(ref, release=not pane)
                continue
            if run.lease and run.lease.expires <= now:
                run.lease = None
            pending = run.pending
            if pending:
                if pending.task and not pending.task.done():
                    continue
                if pending.deadline <= now:
                    run.pending = run.lease = None
                elif pending.next_attempt <= now:
                    pending.task = self._start(self._register(ref, run, pending))
            elif run.lease and run.lease.next_attempt <= now:
                renewals.append(self._renew(ref, run, run.lease, pane))
            elif not run.lease:
                self.runs.pop(ref)
        if renewals:
            await asyncio.gather(*renewals)

    async def run(self):
        while not self.closing:
            await asyncio.sleep(RETRY_INTERVAL)
            await self.sweep()

    async def request(self, ref, request):
        operation = request.get("operation")
        if self.closing:
            return result("skipped", "inactive")
        pane = context.resolve_pane_context(self.server, ref)
        caller_pid = request.get("caller_pid")
        if not pane or type(caller_pid) is not int or caller_pid < 1:
            return result("skipped", "context_unavailable")
        shell = next((self.server._pane_shell_pid(p) for p in self.server._all_panes()
                      if p.pane_key == ref), -1)
        try:
            identity = await asyncio.to_thread(self._identity().find_run, caller_pid, shell)
        except (ImportError, OSError, subprocess.SubprocessError):
            identity = None
        if self.closing or not identity or not context.resolve_pane_context(self.server, ref):
            return result("skipped", "no_generation")
        pid, generation = identity
        run = self.runs.get(ref)
        if operation in {"release", "session-end", "status"}:
            if not run or run.generation != generation:
                return result("skipped", "inactive")
            if operation == "status":
                active = self.active(ref)
                if active:
                    return {"act": "registered", "registration": active}
                return result("pending" if run.pending else "skipped", "inactive")
            if run.pending:
                run.pending.release_when_confirmed = True
                previous, run.lease = run.lease, None
                if previous:
                    self._start(self._release(run, previous))
                if run.pending.task and not run.pending.task.done():
                    return await self._reply(run.pending.task)
                return result("pending", "request_pending")
            task = self.pane_closed(ref)
            return await self._reply(task) if task else result("skipped", "inactive")
        if operation == "session-start":
            # A late hook from another run cannot evict a current registration.
            return result("ok", "session_started")
        if operation != "claim":
            return result("failed", "invalid_operation")
        gid, alias, token, base = (request.get(k) for k in ("gid", "deviceAlias", "mcpToken", "base"))
        if not all(isinstance(v, str) and v for v in (gid, alias, token)) or (base is not None and not isinstance(base, str)):
            return result("failed", "invalid_context")
        if run and run.generation != generation:
            self.pane_closed(ref)
            run = None
        if not run:
            run = self.runs[ref] = Run(pid, generation)
        credentials = {"token": token, "base": base}
        if run.pending:
            if (not run.pending.release_when_confirmed and run.pending.args["gid"] == gid
                    and run.pending.credentials == credentials):
                if run.pending.task and not run.pending.task.done():
                    return await self._reply(run.pending.task)
                if run.pending.next_attempt <= self.clock():
                    run.pending.task = self._start(self._register(ref, run, run.pending))
                    return await self._reply(run.pending.task)
            return result("pending", "transition_pending")
        active = self.active(ref)
        if active and active["gid"] == gid and run.lease.credentials == credentials:
            return {"act": "registered", "registration": active}
        pane = context.resolve_pane_context(self.server, ref)
        args = {"gid": gid, "idempotencyKey": secrets.token_hex(24), "context": {
            "deviceId": pane["device_id"], "paneRef": ref, "serverLifetimeId": pane["server_lifetime_id"],
            "sessionRef": pane["session_ref"], "wid": pane["wid"], "tabName": pane["tab_name"],
            "deviceAlias": alias, "generation": generation,
        }}
        now = self.clock()
        pending = run.pending = Pending(args, credentials, now + LEASE_SECONDS, now)
        pending.task = self._start(self._register(ref, run, pending))
        return await self._reply(pending.task)

    async def _reply(self, task):
        done, _ = await asyncio.wait({task}, timeout=3)
        return task.result() if done else result("pending", "request_pending")

    async def close(self):
        self.closing = True
        for ref in list(self.runs):
            self.pane_closed(ref)
        if self.tasks:
            await asyncio.wait(self.tasks, timeout=3)


if __name__ == "__main__":
    command = json.loads(sys.stdin.buffer.read())
    operation = command.pop("operation")
    print(json.dumps(asyncio.run(local_request(operation, **command))))

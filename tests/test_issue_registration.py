"""Claude run identity, issue lease transitions and local IPC authorization."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import importlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

from harness import running_server, wait_for
from pytmuxlib import issue_registration as registration
from pytmuxlib import serverpty


REF = "a" * 16
CLAIM = {"operation": "claim", "gid": "issue/first", "deviceAlias": "device", "mcpToken": "imt_fake"}


def test_default_windows_claude_tab_installs_session_end_without_statusline(tmp_path):
    ccbridge = importlib.import_module("pytmuxlib.plugins.claude-code.ccbridge")
    srv = serverpty.ServerPtyMixin()
    srv._panel_env = lambda key: {"COMSPEC": "cmd.exe", "PYTMUX_PANE_REF": key}
    srv._cc_dir_path = str(tmp_path / "cc with spaces")
    srv.plugins = SimpleNamespace(plugins=[SimpleNamespace(name="claude-code")])

    with ExitStack() as stack:
        stack.enter_context(patch.object(serverpty.pty_backend, "IS_WINDOWS", True))
        stack.enter_context(patch.object(ccbridge.shutil, "which", return_value="claude.exe"))
        argv, env = srv._shell_argv_env("claude", pane_key=REF, keep_shell=True)
        assert argv == ["cmd.exe", "/k", "claude.exe --settings %PYTMUX_CC_ISSUE_SETTINGS%"]
        assert srv._shell_argv_env("claude --settings mine.json", pane_key=REF)[0][-1] == "claude --settings mine.json"
        srv.plugins.plugins.clear()
        assert srv._shell_argv_env("claude", pane_key=REF)[0][-1] == "claude"
    path = Path(env["PYTMUX_CC_ISSUE_SETTINGS"].strip('"'))
    hook, = json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionEnd"][0]["hooks"]
    assert hook["command"] == ccbridge.hook_python()
    assert hook["args"] == [ccbridge.__file__, "session-end"]
    assert not Path(ccbridge.settings_path(srv._cc_dir_path)).exists()
    with patch.object(ccbridge, "report_issue_lifecycle") as report:
        for reason in ("clear", "resume", "prompt_input_exit"):
            payload = json.dumps({"reason": reason}).encode()
            with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(payload))):
                assert ccbridge.main(hook["args"][1:]) == 0
        report.assert_called_once_with("session-end")


class Fixture:
    def __init__(self):
        self.now = 20000
        self.context = dict(device_id="device", server_lifetime_id="boot", session_ref="s",
                            wid=1, tab_name="one", pane_ref=REF)
        self.calls = []
        self.generation = "run1"
        self.alive = True
        self.reply = None
        pane = SimpleNamespace(pane_key=REF)
        self.server = SimpleNamespace(
            issue_device_id="device", _all_panes=lambda: [pane], _pane_shell_pid=lambda p: 10,
        )
        self.identity = SimpleNamespace(
            find_run=lambda pid, shell: (pid, self.generation) if self.alive and shell == 10 else None,
            still_running=lambda pids: {pid: self.generation for pid in pids} if self.alive else {},
        )
        self.manager = registration.IssueRegistrations(
            self.server, call=self.call, clock=lambda: self.now, identity=self.identity,
        )

    def scope(self):
        return patch.object(registration.context, "resolve_pane_context", return_value=self.context)

    def badge(self, gid, id):
        return dict(gid=gid, registrationId=id, endedAt=None, expiresAt=datetime.fromtimestamp(
            self.now + 120, timezone.utc).isoformat())

    async def call(self, operation, args, credentials):
        self.calls.append((operation, args))
        if self.reply:
            override = await self.reply(operation, args)
            if override is not None:
                return override
        act = {"register": "registered", "renew": "renewed", "release": "released"}[operation]
        return {"act": act, "registration": self.badge(args["gid"], args.get("registrationId", args["gid"]))}

    async def request(self, operation, **args):
        return await self.manager.request(REF, {"operation": operation, "caller_pid": 123, **args})

async def test_idle_renewal_follows_moved_tab_and_release_is_exact():
    fixture = Fixture()
    with fixture.scope():
        first = await fixture.manager.request(REF, {**CLAIM, "caller_pid": 123})
        assert first["act"] == "registered"
        fixture.context.update(wid=3, tab_name="moved")
        fixture.now += 30
        await fixture.manager.sweep()
        assert fixture.calls[-1] == ("renew", {
            "gid": "issue/first", "registrationId": "issue/first", "deviceId": "device",
            "generation": "run1", "wid": 3, "tabName": "moved",
        })
        assert (await fixture.request("release"))["act"] == "released"
        assert fixture.manager.active(REF) is None
        assert fixture.calls[-1][1]["registrationId"] == first["registration"]["registrationId"]


async def test_unconfirmed_switch_hides_old_link_and_reuses_key_and_context():
    fixture = Fixture()
    next_claim = {**CLAIM, "gid": "issue/next", "caller_pid": 123}
    lost = 1

    async def lose_once(operation, args):
        nonlocal lost
        if operation == "register" and args["gid"] == "issue/next" and lost:
            lost -= 1
            return {"act": "unknown"}

    with fixture.scope():
        await fixture.manager.request(REF, {**CLAIM, "caller_pid": 123})
        fixture.reply = lose_once
        assert (await fixture.manager.request(REF, next_claim))["act"] == "pending"
        assert fixture.manager.active(REF) is None
        original = fixture.calls[-1][1]
        fixture.context.update(wid=99)
        fixture.now += 5
        await fixture.manager.sweep()
        await fixture.manager.runs[REF].pending.task
        assert fixture.calls[2] == ("register", original)
        assert fixture.manager.active(REF)["gid"] == "issue/next"
        await asyncio.gather(*fixture.manager.tasks)
        assert fixture.calls[-1][1]["registrationId"] == "issue/first"


async def test_expiry_resume_and_different_run_do_not_renew_the_old_lease():
    fixture = Fixture()
    claim = {**CLAIM, "caller_pid": 123}
    with fixture.scope():
        await fixture.manager.request(REF, claim)
        fixture.now += 121
        assert fixture.manager.active(REF) is None
        await fixture.manager.sweep()
        assert len(fixture.calls) == 1
        fixture.generation = "run2"
        assert (await fixture.manager.request(REF, claim))["act"] == "registered"
        assert fixture.calls[-1][1]["context"]["generation"] == "run2"
        fixture.alive = False
        await fixture.manager.sweep()
        assert fixture.manager.active(REF) is None
        assert [op for op, _ in fixture.calls] == ["register", "register"]


async def test_late_renewal_cannot_overwrite_the_registration_after_a_switch():
    fixture = Fixture()
    sent = asyncio.Event()
    respond = asyncio.Event()

    async def delay(operation, args):
        if operation == "renew":
            sent.set()
            await respond.wait()

    fixture.reply = delay
    with fixture.scope():
        await fixture.manager.request(REF, {**CLAIM, "caller_pid": 123})
        fixture.now += 30
        sweep = asyncio.create_task(fixture.manager.sweep())
        await sent.wait()
        await fixture.manager.request(REF, {**CLAIM, "caller_pid": 123, "gid": "issue/next"})
        respond.set()
        await sweep
        assert fixture.manager.active(REF)["gid"] == "issue/next"
        await asyncio.gather(*fixture.manager.tasks)


async def test_process_identity_requires_claude_ancestry_and_changes_on_pid_reuse():
    lifecycle = importlib.import_module("pytmuxlib.plugins.claude-code.issue_lifecycle")
    table = {31: (30, "python", "p"), 30: (20, "claude", "first"), 20: (1, "shell", "s")}
    with patch.object(lifecycle, "_processes", return_value=table), \
         patch.object(lifecycle.proc, "is_alive", return_value=True), \
         patch.object(lifecycle, "_windows_birth", side_effect=lambda pid: table[pid][2]):
        first = lifecycle.find_run(31, 20)
        assert first[0] == 30
        assert lifecycle.find_run(31, 40) is None
        assert lifecycle.find_run(20, 20) is None
        table[30] = (20, "claude", "second")
        assert lifecycle.still_running([30])[30] != first[1]


async def test_normal_end_and_restart_release_and_require_new_claim():
    fixture = Fixture()
    claim = {**CLAIM, "caller_pid": 123}
    with fixture.scope():
        await fixture.manager.request(REF, claim)
        fixture.generation = "old-run"
        assert (await fixture.request("session-end"))["code"] == "inactive"
        fixture.generation = "run1"
        assert (await fixture.request("session-end"))["act"] == "released"
        assert fixture.manager.active(REF) is None
        await fixture.manager.request(REF, claim)
        await fixture.manager.close()
        assert (await fixture.manager.request(REF, claim))["act"] == "skipped"
        assert [op for op, _ in fixture.calls] == ["register", "release", "register", "release"]


async def test_release_during_registration_keeps_the_transition_fenced():
    fixture = Fixture()
    sent = asyncio.Event()
    respond = asyncio.Event()

    async def delay(operation, args):
        if operation == "register":
            sent.set()
            await respond.wait()

    fixture.reply = delay
    with fixture.scope():
        claim = asyncio.create_task(fixture.manager.request(REF, {**CLAIM, "caller_pid": 123}))
        await sent.wait()
        release = asyncio.create_task(fixture.request("release"))
        assert await wait_for(lambda: fixture.manager.runs[REF].pending.release_when_confirmed,
                              step=0.001), "release 가 확정 대기로 안 들어갔다"
        switch = await fixture.manager.request(REF, {**CLAIM, "caller_pid": 123, "gid": "issue/next"})
        assert switch["code"] == "transition_pending"
        respond.set()
        assert (await release)["act"] == "released"
        await claim
        assert fixture.manager.active(REF) is None
        assert [op for op, _ in fixture.calls] == ["register", "release"]


async def test_lifecycle_ipc_requires_the_install_proof_and_a_live_run():
    from test_issue_pane_context import _request

    async with running_server() as (server, _, endpoint):
        session = server.ensure_default_session(80, 24)
        ref = session.active_window.active_pane.pane_key
        env = {"PYTMUX": endpoint, "PYTMUX_PANE_REF": ref}
        unauthorized = await _request(endpoint, t=registration.REQUEST_TYPE,
                                      token=server.auth_token, pane_ref=ref, operation="status")
        assert unauthorized["result"] == {"act": "skipped", "code": "context_unavailable"}
        with patch.object(server.issue_registrations, "identity", SimpleNamespace(find_run=lambda *_: None)):
            reply = await registration.local_request("status", env=env)
        assert reply == {"act": "skipped", "code": "no_generation"}

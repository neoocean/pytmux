"""Exercise the OS receiver with fake consume and focus endpoints.

Office1 acceptance (5968): install as the logged-in browser user, approve the
device, set issue-focus.json, and click a fresh link from an active badge.
Record the browser's external-app prompt (allow and cancel). Repeat with the
registered GUI minimized, with two GUI windows, and if Windows denies raising
the chosen window. With the GUI closed, check the message and verify that no
server, GUI, or Claude starts. Uninstall as the same user and record what the
browser displays for a fresh link with the receiver absent.
"""

import asyncio
import base64
from contextlib import contextmanager
import http.server
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import AsyncMock, Mock, patch

from pytmuxlib import ipc, issue_focus_win as receiver, launcher


GID = "example/issue-1"
CREDENTIAL = "ifd_" + "a" * 43
PAYLOAD = base64.urlsafe_b64encode(json.dumps({"gid": GID}).encode()).decode().rstrip("=")
TOKEN = f"test.{PAYLOAD}.test"
URI = f"pytmux://focus/v1/{TOKEN}"
ENDPOINT = "tcp:focus@127.0.0.1:0"
ORIGIN = "https://issues.example.test:8443"
TARGET = {
    "gid": GID, "registrationId": "registration", "deviceId": "device",
    "serverLifetimeId": "boot", "generation": "generation", "sessionRef": "session",
    "paneRef": "0123456789abcdef", "wid": 3,
}


async def test_launcher_dispatches_before_attach_and_rejects_extra_arguments():
    with (patch.object(ipc, "IS_WINDOWS", True),
          patch.object(ipc, "resolve_default_endpoint", side_effect=AssertionError("attach path")),
          patch.object(receiver, "receive_focus_url", new_callable=AsyncMock, return_value="focused") as receive,
          patch.object(receiver, "_report") as report):
        for args, expected in (([URI], 0), ([], 1), ([URI, "attach"], 1), ([URI, "--socket", ENDPOINT], 1)):
            try:
                await asyncio.to_thread(launcher.main, ["--issue-focus-url", *args])
            except SystemExit as error:
                assert error.code == expected
            else:
                raise AssertionError("OS receiver must exit before regular CLI dispatch")
        receive.assert_awaited_once_with(URI)
        assert [call.args for call in report.call_args_list] == [("invalid",)] * 3


async def test_malformed_links_never_reach_configuration_http_or_ipc():
    with (patch.object(receiver, "_load_config") as config,
          patch.object(receiver, "_consume") as consume,
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock) as focus):
        for malformed in (URI.replace("pytmux:", "https:"), URI.replace("//focus/", "//attach/"),
                          URI.replace("/v1/", "/v2/"), URI + "/", URI + "?arg=x", URI + "#x",
                          URI + "\n", URI + '"', URI + "%22", " " + URI, "pytmux://focus/v1/a.b.c",
                          "pytmux://focus/v1/a.e30.c", URI + "x" * 8192):
            assert await receiver.receive_focus_url(malformed) == "invalid", malformed[:32]
        config.assert_not_called()
        consume.assert_not_called()
        focus.assert_not_awaited()


async def test_configuration_is_local_and_requires_an_https_origin_and_credential(tmp_path):
    config = tmp_path / "pytmux" / "issue-focus.json"
    config.parent.mkdir()
    settings = {"origin": ORIGIN + "/", "deviceCredential": CREDENTIAL, "endpoint": ENDPOINT}
    with (patch.dict(receiver.os.environ, {"LOCALAPPDATA": str(tmp_path)}),
          patch.object(ipc, "IS_WINDOWS", True), patch.object(receiver, "_consume") as consume):
        assert await receiver.receive_focus_url(URI) == "unconfigured"
        config.write_text(json.dumps(settings), encoding="utf-8")
        assert receiver._load_config() == (ORIGIN, CREDENTIAL, ENDPOINT)
        config.write_text(json.dumps({k: v for k, v in settings.items() if k != "endpoint"}), encoding="utf-8")
        assert receiver._load_config() == (ORIGIN, CREDENTIAL, "tcp:127.0.0.1:0")
        for change in ({"origin": "http://127.0.0.1"}, {"origin": ORIGIN + "/elsewhere"},
                       {"origin": "https://issues.example.test@elsewhere.test"},
                       {"origin": ORIGIN + "?query"}, {"origin": ORIGIN + "\n"},
                       {"deviceCredential": "bad"}, {"endpoint": "tcp:example.test:55"},
                       {"endpoint": "tcp:192.168.2.1:55"}, {"endpoint": "remote.sock"}):
            config.write_text(json.dumps({**settings, **change}), encoding="utf-8")
            assert await receiver.receive_focus_url(URI) == "unconfigured", change
        consume.assert_not_called()


def _opener_response(body, status=200):
    response = io.BytesIO(json.dumps(body).encode())
    response.status = status
    return response


async def test_consume_posts_only_gid_and_token_then_delivers_server_target():
    opener = Mock()
    opener.open.return_value = _opener_response({"target": TARGET})
    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, ENDPOINT)),
          patch.object(receiver.urllib.request, "build_opener", return_value=opener),
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock, return_value="focused") as focus):
        assert await receiver.receive_focus_url(URI) == "focused"
        request = opener.open.call_args.args[0]
        assert (request.full_url, request.get_method()) == (ORIGIN + "/issue-focus/consume", "POST")
        assert dict(request.header_items()) == {
            "Authorization": f"Bearer {CREDENTIAL}", "Content-type": "application/json",
        }
        assert json.loads(request.data) == {"gid": GID, "token": TOKEN}
        focus.assert_awaited_once_with(ENDPOINT, TARGET)


async def test_bad_consume_responses_do_not_touch_ipc():
    cases = [
        (_opener_response({"target": {**TARGET, "gid": "other/issue-1"}}), "unavailable"),
        (_opener_response({"target": {**TARGET, "paneRef": "wrong"}}), "unavailable"),
        (_opener_response({"target": TARGET}, 201), "unavailable"),
        (_opener_response({"target": TARGET, "extra": "x" * receiver._MAX_RESPONSE}), "unavailable"),
        (TimeoutError(), "unavailable"),
    ]
    for code, error in sorted(receiver._CONSUME_ERRORS):
        body = _opener_response({"error": error})
        cases.append((receiver.urllib.error.HTTPError(ORIGIN, code, "", {}, body), error))

    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, ENDPOINT)),
          patch.object(receiver.urllib.request, "build_opener") as builder,
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock) as focus):
        for response, status in cases:
            builder.return_value.open.side_effect = [response]
            assert await receiver.receive_focus_url(URI) == status
        focus.assert_not_awaited()


async def test_no_gui_and_foreground_refusal_report_without_fallback():
    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, ENDPOINT)),
          patch.object(receiver, "_consume", return_value=("accepted", TARGET)),
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock) as focus):
        for result, expected in (("no_gui", "no_gui"), ("foreground_denied", "foreground_denied"),
                                 ("unavailable", "local_unavailable"), ("ended", "ended")):
            focus.reset_mock()
            focus.return_value = result
            assert await receiver.receive_focus_url(URI) == expected
            focus.assert_awaited_once_with(ENDPOINT, TARGET)
    with patch.object(receiver.sys, "stderr", io.StringIO()) as stderr:
        receiver._report("no_gui")
        assert stderr.getvalue().strip() == "실행 중인 pytmux GUI가 없습니다."


@contextmanager
def _redirect_origin(events):
    class Handler(http.server.BaseHTTPRequestHandler):
        def redirect(self):
            events.append((self.command, self.path))
            # Drain the request body before replying. Closing a socket with unread
            # received bytes aborts it (RST); on Windows that RST can reach the client
            # before it reads the 302 and surfaces as WinError 10053 instead of the
            # redirect this probe is about (~20% of runs before this read).
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = redirect
        do_GET = redirect

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_consume_does_not_follow_redirects_or_resend_device_credential():
    events = []
    # The direct transport probe uses an ephemeral HTTP fixture; user settings require HTTPS.
    with _redirect_origin(events) as origin:
        assert receiver._consume(origin, CREDENTIAL, TOKEN, GID) == ("unavailable", None)
    assert events == [("POST", "/issue-focus/consume")]


def test_windows_registration_lifecycle_in_temporary_hkcu():
    if sys.platform != "win32":
        from run import skip
        skip("Windows 레지스트리(HKCU) 전용")
    repo = Path(__file__).resolve().parents[1]
    script = r"""
$ErrorActionPreference = 'Stop'
foreach ($entry in @(@('install.ps1', 'Register-PytmuxIssueFocus'), @('uninstall.ps1', 'Unregister-PytmuxIssueFocus'))) {
    $file = Join-Path (Get-Location) $entry[0]
    $tokens = $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw ($errors | Out-String) }
    $definition = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $entry[1]}, $false)
    . ([scriptblock]::Create($definition.Extent.Text))
}
$key = 'HKCU:\Software\pytmux-focus-test-' + [guid]::NewGuid().ToString('N')
$commandKey = Join-Path $key 'shell\open\command'
$owner = 'C:\example with spaces\pytmux.cmd'
$command = '"C:\Python with spaces\pythonw.exe" -E -s "C:\repo with spaces\pytmux.py" --issue-focus-url "%1"'
try {
    Register-PytmuxIssueFocus $key $owner 'C:\Python with spaces\pythonw.exe' 'C:\repo with spaces\pytmux.py'
    if ((Get-ItemProperty -LiteralPath $key).'URL Protocol' -cne '') { throw 'registration marker missing' }
    if ((Get-ItemProperty -LiteralPath $commandKey).'(default)' -cne $command) { throw 'wrong command' }
    $updated = $command.Replace('C:\repo with spaces', 'D:\new repo')
    Register-PytmuxIssueFocus $key $owner 'C:\Python with spaces\pythonw.exe' 'D:\new repo\pytmux.py'
    if ((Get-ItemProperty -LiteralPath $commandKey).'(default)' -cne $updated) { throw 'update failed' }
    Unregister-PytmuxIssueFocus $key 'C:\another\pytmux.cmd'
    if (-not (Test-Path -LiteralPath $key)) { throw 'removed another installation' }
    Set-Item -LiteralPath $commandKey -Value 'foreign command'
    Register-PytmuxIssueFocus $key $owner 'C:\Python with spaces\pythonw.exe' 'C:\repo with spaces\pytmux.py'
    Unregister-PytmuxIssueFocus $key $owner
    if ((Get-ItemProperty -LiteralPath $commandKey).'(default)' -cne 'foreign command') { throw 'foreign command overwritten or removed' }
    Set-Item -LiteralPath $commandKey -Value $updated
    Unregister-PytmuxIssueFocus $key $owner
    Unregister-PytmuxIssueFocus $key $owner
    if (Test-Path -LiteralPath $key) { throw 'removal failed' }
} finally {
    if (Test-Path -LiteralPath $key) {
        $resolved = Resolve-Path -LiteralPath $key
        if ($resolved.Provider.Name -eq 'Registry' -and $resolved.Path -eq $key -and $key -match '^HKCU:\\Software\\pytmux-focus-test-[0-9a-f]{32}$') {
            Remove-Item -LiteralPath $resolved.Path -Recurse -Force
        }
    }
}
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            cwd=repo, capture_output=True, timeout=35)
    assert result.returncode == 0, (result.stdout + result.stderr).decode(errors="replace")

"""Exercise the macOS launcher, shared consume, and local IPC on any host."""

import asyncio
import io
import json
from pathlib import Path
import plistlib
from unittest.mock import AsyncMock, Mock, patch

from pytmuxlib import ipc, issue_focus_macos as receiver, launcher
from test_issue_focus_win import CREDENTIAL, GID, ORIGIN, TARGET, TOKEN, URI, _opener_response


SOCKET = "/tmp/pytmux-focus-test/default.sock"
SETTINGS = {"origin": ORIGIN, "deviceCredential": CREDENTIAL}


async def test_darwin_launcher_only_dispatches_the_receiver():
    with (patch.object(ipc, "IS_WINDOWS", False),
          patch.object(launcher.sys, "platform", "darwin"),
          patch.object(ipc, "resolve_default_endpoint", side_effect=AssertionError("attach")),
          patch.object(receiver, "receive_focus_url", new_callable=AsyncMock, return_value="focused") as receive,
          patch("builtins.print")):
        for args, expected in (([URI], 0), ([], 1), ([URI, "attach"], 1)):
            try:
                await asyncio.to_thread(launcher.main, ["--issue-focus-url", *args])
            except SystemExit as error:
                assert error.code == expected
            else:
                raise AssertionError("URL receiver must exit before ordinary dispatch")
    receive.assert_awaited_once_with(URI)


async def test_config_only_accepts_local_ipc_and_a_trusted_issue_origin():
    with patch.object(ipc, "default_endpoint", return_value=SOCKET) as default:
        with patch.object(Path, "open", return_value=io.BytesIO(json.dumps(SETTINGS).encode())):
            assert receiver._load_config() == (ORIGIN, CREDENTIAL, SOCKET)
        default.assert_called_once_with()

        settings = {**SETTINGS, "origin": ORIGIN + "/", "endpoint": "tcp:focus@127.0.0.1:0"}
        with patch.object(Path, "open", return_value=io.BytesIO(json.dumps(settings).encode())):
            assert receiver._load_config() == (ORIGIN, CREDENTIAL, settings["endpoint"])

    with patch.object(receiver.receiver, "_consume") as consume:
        for change in ({"origin": "http://issues.example.test"}, {"origin": ORIGIN + "/elsewhere"},
                       {"origin": "https://trusted@other.example.test"},
                       {"deviceCredential": "bad"}, {"endpoint": "relative.sock"},
                       {"endpoint": "tcp:127.attacker.example.test:9"}, {"endpoint": None}):
            settings = {**SETTINGS, **change}
            with patch.object(Path, "open", return_value=io.BytesIO(json.dumps(settings).encode())):
                assert await receiver.receive_focus_url(URI) == "unconfigured", change
        with patch.object(Path, "open", side_effect=FileNotFoundError):
            assert await receiver.receive_focus_url(URI) == "unconfigured"
    consume.assert_not_called()
    assert receiver._config_path().parts[-4:] == ("Library", "Application Support", "pytmux", "issue-focus.json")


async def test_consumed_target_is_the_only_input_to_local_focus():
    opener = Mock()
    opener.open.return_value = _opener_response({"target": TARGET})
    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, SOCKET)),
          patch.object(receiver.receiver.urllib.request, "build_opener", return_value=opener),
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock, return_value="focused") as focus):
        assert await receiver.receive_focus_url(URI) == "focused"
        request = opener.open.call_args.args[0]
        assert request.full_url == ORIGIN + "/issue-focus/consume"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == f"Bearer {CREDENTIAL}"
        assert json.loads(request.data) == {"gid": GID, "token": TOKEN}
        focus.assert_awaited_once_with(SOCKET, TARGET)


async def test_invalid_expired_replayed_and_mismatched_links_cannot_focus():
    opener = Mock()
    http_error = receiver.receiver.urllib.error.HTTPError
    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, SOCKET)) as config,
          patch.object(receiver.receiver.urllib.request, "build_opener", return_value=opener),
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock) as focus):
        for link in (URI + "?endpoint=elsewhere", URI + "\n", URI + "%22", "pytmux://attach/v1/a.b.c"):
            assert await receiver.receive_focus_url(link) == "invalid"
        config.assert_not_called()
        opener.open.assert_not_called()
        for code, status in ((403, "device_unapproved"), (409, "replayed"), (410, "expired")):
            opener.open.side_effect = http_error(ORIGIN, code, "", {}, _opener_response({"error": status}))
            assert await receiver.receive_focus_url(URI) == status
        opener.open.side_effect = None
        opener.open.return_value = _opener_response({"target": {**TARGET, "gid": "other/issue-1"}})
        assert await receiver.receive_focus_url(URI) == "unavailable"
    focus.assert_not_awaited()


async def test_mac_receiver_reports_gui_fallback_and_foreground_denial():
    with (patch.object(receiver, "_load_config", return_value=(ORIGIN, CREDENTIAL, SOCKET)),
          patch.object(receiver.receiver, "_consume", return_value=("accepted", TARGET)),
          patch.object(receiver.issue_focus, "request_focus", new_callable=AsyncMock) as focus):
        for status, result, message in (
                ("no_gui", "no_gui", "실행 중인 pytmux GUI가 없습니다."),
                ("unavailable", "local_unavailable", "실행 중인 pytmux GUI를 찾을 수 없거나 연결에 실패했습니다."),
                ("foreground_denied", "foreground_denied", "macOS가 창 전면화를 허용하지 않았습니다.")):
            focus.return_value = status
            assert await receiver.receive_focus_url(URI) == result
            with patch("builtins.print") as output:
                assert await asyncio.to_thread(receiver.main, [URI]) == 1
            assert message in output.call_args.args[0]
    assert [call.args for call in focus.await_args_list] == [(SOCKET, TARGET)] * 6


def test_app_bundle_declares_only_pytmux_scheme():
    sources = Path(__file__).resolve().parents[1] / "tools" / "pytmux-focus-macos"
    with (sources / "Info.plist").open("rb") as file:
        bundle = plistlib.load(file)
    assert bundle["CFBundleExecutable"] == "FocusReceiver"
    assert bundle["LSUIElement"] is True
    assert [scheme for item in bundle["CFBundleURLTypes"] for scheme in item["CFBundleURLSchemes"]] == ["pytmux"]

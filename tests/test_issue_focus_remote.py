"""The relay accepts only fresh targets for its own existing server."""
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pytmuxlib.issue_focus_remote import apply_delivery


def _server(device):
    return SimpleNamespace(
        issue_device_id=device, boot_id="server-" + device, running=True,
        issue_registrations=SimpleNamespace(closing=False),
    )


def _delivery():
    now = int(time.time() * 1000)
    return {
        "receipt": "b00b0000-0000-0000-0000-000000000000",
        "startBy": now + 1000, "expiresAt": now + 2000,
        "target": {
            "gid": "example/issue-1", "deviceId": "B", "serverLifetimeId": "server-B",
            "generation": "run", "registrationId": "registration-B",
            "sessionRef": "session", "paneRef": "0000000000000001", "wid": 2,
        },
    }


async def test_only_the_selected_server_receives_one_strict_focus():
    a, b = _server("A"), _server("B")
    delivery = _delivery()
    with patch("pytmuxlib.issue_focus.focus_verified_target", new=AsyncMock(return_value="focused")) as focus:
        assert await apply_delivery(a, delivery) is None
        result = await apply_delivery(b, delivery)
        assert result["receipt"] == delivery["receipt"]
        assert result["status"] == "focused"
        assert result["focusMs"] >= 0
        focus.assert_awaited_once_with(b, delivery["target"])


async def test_disconnected_lifetime_and_delayed_delivery_cannot_select():
    b = _server("B")
    delivery = _delivery()
    with patch("pytmuxlib.issue_focus.focus_verified_target", new=AsyncMock()) as focus:
        b.boot_id = "new-lifetime"
        assert await apply_delivery(b, delivery) is None
        b.boot_id = "server-B"
        b.running = False
        assert (await apply_delivery(b, delivery))["status"] == "no_gui"
        b.running = True
        delivery["startBy"] = int(time.time() * 1000) - 1
        assert (await apply_delivery(b, delivery))["status"] == "expired"
        focus.assert_not_awaited()


async def test_receiver_reports_gui_absence_and_foreground_denial():
    b = _server("B")
    focus = AsyncMock(side_effect=["no_gui", "foreground_denied"])
    with patch("pytmuxlib.issue_focus.focus_verified_target", new=focus):
        assert (await apply_delivery(b, _delivery()))["status"] == "no_gui"
        assert (await apply_delivery(b, _delivery()))["status"] == "foreground_denied"

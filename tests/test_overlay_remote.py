"""시계·달력 오버레이 — 원격(페더레이션) 탭에서도 뜬다(pytmux/pytmux-1108).

제보(2026-12-26): 원격 탭을 보는 동안 우하단 시각·날짜를 눌러도 아무 일이 없었다. 명령
`plugin_overlay` 가 중계 목록에 없어 **로컬** 표로 떨어졌고, 로컬 서버는 원격 보기 중에는
오버레이를 안 그린다(`serverio._plugin_cells_frame`) — 그래서 클릭이 조용히 사라졌다.

고친 길: 켜기·끄기(`plugin_overlay`)와 달력의 ‹ ›(`plugin_overlay_action`)를 상류로 중계한다.
패널 자리를 아는 쪽이 상류라 **상류가 그리고**, 그 `plugin_cells` 는 보는 클라에게 그대로 온다.

서버 둘(로컬 A · 원격 B)을 한 프로세스에 띄워 실 소켓으로 잰다(`test_ime_fix_remote.Fed`).

  ⑴ 원격 탭에서 시계를 켜면 그림(`plugin_cells` 의 런)이 오고, 끄면 지우개(빈 런)가 온다.
     로컬 A 의 클라 상태에는 아무것도 안 적힌다(섞기 금지 §1.7-c).
  ⑵ 달력도 같은 길이고, ‹ › 동작이 상류의 달을 넘긴다(그림이 바뀐다).
  ⑶ 옛 판 상류(광고 없음)에는 보내지 않고 알림으로 답한다 — 조용히 사라지지 않는다.

뮤테이션(손으로 확인 · pytmux-1108): 중계 목록에서 `plugin_overlay` 를 빼면 ⑴⑵ 가 시한 초과로
운다 · `plugin_overlay_action` 을 빼면 ⑵ 의 «달이 넘어간다» 가 운다.
"""
from pytmuxlib import serverremote
from pytmuxlib.protocol import write_msg

from test_ime_fix_remote import Fed, _quiet, _until


def _cells(m):
    return m.get("t") == "plugin_cells"


def _drawn(m):
    return _cells(m) and bool(m.get("runs"))


def _erased(m):
    return _cells(m) and not m.get("runs")


def _picture(m):
    return tuple((r["x"], r["y"], r["text"]) for r in m["runs"])


async def _overlay(fed, name, on):
    await write_msg(fed.writer, {"t": "cmd", "action": "plugin_overlay", "name": name,
                                 "pane": fed.rid, "on": on})


def _local_overlays(fed):
    return [(c.plugin_state or {}).get("overlays") for c in fed.srvA.clients]


async def test_the_overlay_commands_are_relayed_to_the_upstream():
    assert {"plugin_overlay", "plugin_overlay_action"} <= serverremote._REMOTE_RELAY_ACTIONS
    # 광고가 생긴 뒤에 더한 것이다 — 옛 상류가 안다고 가정하는 집합에는 넣지 않는다.
    assert "plugin_overlay" not in serverremote._RELAY_ACTIONS_BEFORE_CAPS
    assert "plugin_overlay_action" not in serverremote._RELAY_ACTIONS_BEFORE_CAPS


async def test_clock_on_a_remote_tab_is_drawn_by_the_upstream_and_erased_when_closed():
    fed = await Fed().start()
    try:
        assert "plugin_overlay" in fed.link.server_caps, "새 상류가 plugin_overlay 를 광고하지 않았다"
        await _overlay(fed, "clock", True)
        frame = await _until(fed.reader, _drawn, what="원격 탭의 시계 그림")
        assert fed.rid in frame.get("dim", []), frame.get("dim")
        # 상류가 그린다 — 로컬 서버의 클라 상태에는 원격 패널 번호가 안 적힌다.
        assert not any(_local_overlays(fed)), _local_overlays(fed)
        await _overlay(fed, "clock", False)
        await _until(fed.reader, _erased, what="시계를 끈 뒤의 지우개 프레임")
    finally:
        await fed.close()


async def test_calendar_on_a_remote_tab_follows_its_arrows():
    fed = await Fed().start()
    try:
        await _overlay(fed, "calendar", True)
        first = await _until(fed.reader, _drawn, what="원격 탭의 달력 그림")
        await write_msg(fed.writer, {"t": "cmd", "action": "plugin_overlay_action",
                                     "name": "calendar", "pane": fed.rid, "do": "next"})
        moved = await _until(fed.reader, lambda m: _drawn(m) and _picture(m) != _picture(first),
                             what="다음 달로 넘어간 달력")
        assert _picture(moved) != _picture(first)
        assert not any(_local_overlays(fed)), _local_overlays(fed)
    finally:
        await fed.close()


async def test_an_old_upstream_gets_a_notice_instead_of_a_silent_drop():
    fed = await Fed().start()
    try:
        fed.link.server_caps = None         # 광고를 안 한 상류 = 옛 판
        await _overlay(fed, "clock", True)
        note = await _until(fed.reader, lambda m: m.get("t") == "notice", what="알림")
        assert note.get("key") == "rnotice.relay_unknown", note
        await _quiet(fed.reader, _drawn, window=0.4)
        assert not any(_local_overlays(fed)), _local_overlays(fed)
    finally:
        await fed.close()

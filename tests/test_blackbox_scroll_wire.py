"""스크롤 위치 `scr` 의 와이어 — 블랙박스(pytmux-1043 · 두 서버가 같은 시험을 받는다).

짝지은 프로세스 안 시험: `test_scroll_wire.py` — `pane.feed()` 로 줄을 채우고 `srv._screen_frame`·
`srv._send_full` 을 직접 불러 프레임을 뜯어 본다. 여기서는 서버를 별 프로세스로 띄우고 실 셸에
줄을 내게 한 뒤 **소켓으로 받은 프레임만** 본다:

  ⑴ 라이브(맨 아래)의 `screen`·`screen-delta` 에는 `scr` 칸이 **없다**(종전과 같은 바이트).
  ⑵ `{"t":"scroll","pane":P,"delta":N}` 뒤의 그 패널 프레임은 `scr == N` 을 싣고, 화면은
     스크롤백의 앞 줄을 보여 준다(라이브에서 안 보이던 줄이 보인다).
  ⑶ 올라가 있는 동안 **늦게 붙은 클라**의 첫 full `screen` 도 같은 `scr` 을 싣는다 —
     한쪽(델타)만 배선하면 attach 직후의 스크롤 막대가 죽는다.
  ⑷ `{"t":"scroll","bottom":true}` 뒤에는 다시 칸이 없다.

못 옮긴 것(와이어로 못 잰다): 정본 클라가 그 값을 따라가는가(`app.pane_scroll` — Textual 앱 상태) ·
layout 이 클라의 스크롤 캐시를 가지치는가 · 악의적 상류 값의 방어(`_wire_int` — 순수 함수) ·
키보드 스크롤 모드의 상태줄(클라 위젯).
"""
import sys

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import ENTER, cmd_server, last, ready, screens, wait_after, wait_text

LINES = 70


def _many_lines() -> str:
    """셸이 `PBBL000` … 을 한 줄씩 내게 하는 입력 줄 — 입력 에코에는 합친 글이 없다."""
    return ('"%s" -c "for i in range(%d): print(\'PBB\'+\'L%%03d\' %% i)"%s'
            % (sys.executable, LINES, ENTER))


def _active_pane(c):
    lay = last(c.seen, "layout")
    assert lay and lay.get("panes"), f"layout 이 없다: {[m.get('t') for m in c.seen]}"
    act = [p["id"] for p in lay["panes"] if p.get("active")]
    return act[0] if act else lay["panes"][0]["id"]


def _pane_frames(msgs, pane):
    return [m for m in msgs if m.get("t") in ("screen", "screen-delta") and m.get("pane") == pane]


async def _filled(bb):
    c = await bb.connect()
    await ready(c)
    pane = _active_pane(c)
    await c.send_input(_many_lines())
    assert await wait_text(c, "PBBL%03d" % (LINES - 1), 30, pane), "셸 출력이 안 왔다(시험 전제)"
    await c.quiet(1.0)
    return c, pane


async def test_screen_frames_carry_scr_only_while_scrolled_up():
    async with cmd_server() as bb:
        c, pane = await _filled(bb)
        live = _pane_frames(c.seen, pane)
        assert live, "패널 프레임이 하나도 없다"
        assert not [m for m in live if "scr" in m], (
            "라이브(맨 아래) 프레임에 scr 칸이 있다", [m.get("scr") for m in live if "scr" in m][:3])
        shown = "\n".join(screens(c.seen).get(pane, []))
        assert "PBBL000" not in shown, "70줄을 냈는데 첫 줄이 아직 화면에 있다(스크롤백이 안 쌓였다)"

        mark = len(c.seen)
        await c.send({"t": "scroll", "pane": pane, "delta": 30})
        up = await wait_after(c, mark, lambda m: m.get("pane") == pane and m.get("scr"), 10)
        assert up is not None, (f"스크롤을 올렸는데 scr 을 실은 프레임이 없다: "
                                f"{[m.get('t') for m in c.seen[mark:]]}")
        assert up["scr"] == 30, f"scr 이 올린 줄 수가 아니다: {up['scr']}"
        await c.quiet(0.6)
        after = "\n".join(screens(c.seen).get(pane, []))
        assert "PBBL%03d" % (LINES - 1) not in after, f"30줄을 올렸는데 마지막 줄이 그대로 보인다:\n{after}"
        assert "PBBL030" in after, f"올린 화면에 스크롤백의 줄이 없다:\n{after}"

        # 맨 아래로 — 칸이 다시 사라진다(0 을 싣는 것이 아니라 없다).
        mark = len(c.seen)
        await c.send({"t": "scroll", "pane": pane, "bottom": True})
        down = await wait_after(c, mark, lambda m: m.get("t") in ("screen", "screen-delta")
                                and m.get("pane") == pane, 10)
        assert down is not None, "맨 아래로 내렸는데 그 패널 프레임이 안 왔다"
        await c.quiet(0.6)
        tail = _pane_frames(c.seen[mark:], pane)[-1]
        assert "scr" not in tail, f"맨 아래인데 scr 칸이 남았다: {tail.get('scr')!r}"
        assert "PBBL%03d" % (LINES - 1) in "\n".join(screens(c.seen).get(pane, [])), (
            "맨 아래로 내렸는데 마지막 줄이 안 보인다")


async def test_a_late_client_gets_scr_in_its_first_full_screen():
    async with cmd_server() as bb:
        c, pane = await _filled(bb)
        mark = len(c.seen)
        await c.send({"t": "scroll", "pane": pane, "delta": 12})
        assert await wait_after(c, mark, lambda m: m.get("pane") == pane and m.get("scr") == 12, 10), (
            "스크롤을 올렸는데 scr 을 실은 프레임이 없다(시험 전제)")
        late = await bb.connect()
        await ready(late)
        fulls = [m for m in late.seen if m.get("t") == "screen" and m.get("pane") == pane]
        assert fulls, f"늦게 붙은 클라가 full screen 을 못 받았다: {[m.get('t') for m in late.seen]}"
        assert fulls[0].get("scr") == 12, (
            f"늦게 붙은 클라의 첫 full screen 에 scr 이 없다/다르다: {fulls[0].get('scr')!r}")

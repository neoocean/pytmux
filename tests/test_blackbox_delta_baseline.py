"""델타 기준(baseline)과 탭 이름 세정 — 블랙박스(pytmux-1043 · 두 서버가 같은 시험을 받는다).

짝지은 프로세스 안 시험: `test_delta_baseline_race.py` — `ClientConn._sent_rows` 를 들여다보고
송신을 일부러 실패시켜 «기준이 안 남는가» 를 본다. 그 자리(쓰기 중간 실패 주입)는 와이어로 못
만든다. 그 시험들이 지키는 **바깥 약속**은 와이어로 보인다:

  ⑴ 붙은 클라가 그 패널에 대해 처음 받는 것은 full `screen` 이고(기준 없음 = full), 그 뒤의
     출력은 `screen-delta` 로 온다. 델타를 순서대로 적용한 화면에 셸의 출력이 있다.
  ⑵ 다른 클라가 붙어 full 재동기를 받아도 **먼저 있던 클라의 기준은 안 흔들린다** — 그 뒤의
     출력을 두 클라가 각자의 프레임(한쪽은 델타 누적 · 한쪽은 방금 받은 full + 델타)으로 다시
     짠 화면이 **같다**. 기준이 어긋나면(다른 클라의 full 을 제 기준으로 삼으면) 여기서 갈린다.
  ⑶ `rename_window` 는 제어 문자를 걸러 탭 이름에 싣는다 — `"탭\\r\\n이름\\x1b]0;x\\x07"` → `"탭이름]0;x"`.
     탭 이름은 모든 클라의 `status` 에 실려 상태줄에 그려지므로 ESC·CR·BEL 이 남으면 주입이다.
  ⑷ 거대한 이름은 128자로 잘린다(탭바 파괴 · 매 status 대역 낭비).

못 옮긴 것(와이어로 못 잰다): 쓰기 실패 뒤 기준이 안 남는가 · 실패한 full 뒤 패널이 dirty 로
남는가 · flush 경로가 클라를 떨구는가(셋 다 쓰기 실패 주입) · 자동 이름(`_autorename_apply`)의
세정 — 포그라운드 프로세스 이름이 재료라 제어 문자를 밖에서 넣을 길이 없다.
"""
import sys

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import ENTER, cmd_server, last, ready, screens, wait_after, wait_text

TAB_NAME_MAX = 128


def _print_line(a: str, b: str) -> str:
    return '"%s" -c "print(\'%s\'+\'%s\')"%s' % (sys.executable, a, b, ENTER)


def _active_pane(c):
    lay = last(c.seen, "layout")
    assert lay and lay.get("panes"), f"layout 이 없다: {[m.get('t') for m in c.seen]}"
    act = [p["id"] for p in lay["panes"] if p.get("active")]
    return act[0] if act else lay["panes"][0]["id"]


def _pane_types(msgs, pane):
    return [m["t"] for m in msgs if m.get("t") in ("screen", "screen-delta") and m.get("pane") == pane]


def _active_tab_name(c):
    st = last(c.seen, "status")
    assert st and st.get("windows"), f"status 에 탭 목록이 없다: {st}"
    act = [w for w in st["windows"] if w.get("active")]
    return (act[0] if act else st["windows"][0]).get("name")


async def test_the_first_frame_is_full_and_later_output_comes_as_deltas():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        pane = _active_pane(c)
        kinds = _pane_types(c.seen, pane)
        assert kinds and kinds[0] == "screen", f"그 패널의 첫 프레임이 full screen 이 아니다: {kinds[:5]}"
        mark = len(c.seen)
        await c.send_input(_print_line("PBB", "DELTA1"))
        assert await wait_text(c, "PBBDELTA1", 20, pane), "델타를 적용한 화면에 셸 출력이 없다"
        await c.quiet(0.6)
        later = _pane_types(c.seen[mark:], pane)
        assert "screen-delta" in later, f"기준이 선 뒤의 출력이 델타로 오지 않았다: {later[:8]}"


async def test_another_clients_full_resync_does_not_disturb_the_first_clients_baseline():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        pane = _active_pane(a)
        await a.send_input(_print_line("PBB", "BASE1"))
        assert await wait_text(a, "PBBBASE1", 20, pane), "셸 출력이 첫 클라에 안 왔다(시험 전제)"
        await a.quiet(0.6)

        b = await bb.connect()                   # b 는 full 재동기를 받는다
        await ready(b)
        await a.quiet(0.6)
        for n in range(3):
            await a.send_input(_print_line("PBB", "AFTER%d" % n))
            assert await wait_text(a, "PBBAFTER%d" % n, 20, pane), f"출력 {n} 이 먼저 있던 클라에 안 왔다"
            assert await wait_text(b, "PBBAFTER%d" % n, 20, pane), f"출력 {n} 이 늦게 붙은 클라에 안 왔다"
        await a.quiet(1.0)
        await b.quiet(1.0)
        await a.quiet(0.3)
        sa, sb = screens(a.seen).get(pane, []), screens(b.seen).get(pane, [])
        strip = lambda rows: [r.rstrip() for r in rows]          # noqa: E731
        assert strip(sa) == strip(sb), (
            "두 클라가 다시 짠 화면이 다르다 — 델타 기준이 어긋났다:\n--- 먼저 있던 클라\n"
            + "\n".join(sa) + "\n--- 늦게 붙은 클라\n" + "\n".join(sb))
        assert "PBBBASE1" in "\n".join(sa), "먼저 있던 클라의 화면에서 앞 출력이 사라졌다"


async def test_rename_window_strips_control_characters_from_the_tab_name():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        mark = len(c.seen)
        await c.send({"t": "cmd", "action": "rename_window", "name": "탭\r\n이름\x1b]0;x\x07"})
        st = await wait_after(c, mark, lambda m: m.get("t") == "status", 10)
        assert st is not None, "이름을 바꿨는데 status 가 다시 오지 않았다"
        await c.quiet(0.5)
        name = _active_tab_name(c)
        assert name == "탭이름]0;x", f"탭 이름에 제어 문자가 남았거나 글자가 빠졌다: {name!r}"


async def test_rename_window_caps_the_tab_name_length():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        mark = len(c.seen)
        await c.send({"t": "cmd", "action": "rename_window", "name": "y" * 5000})
        st = await wait_after(c, mark, lambda m: m.get("t") == "status", 10)
        assert st is not None, "이름을 바꿨는데 status 가 다시 오지 않았다"
        await c.quiet(0.5)
        name = _active_tab_name(c)
        assert name == "y" * TAB_NAME_MAX, f"탭 이름 길이가 {TAB_NAME_MAX} 이 아니다: {len(name or '')}"

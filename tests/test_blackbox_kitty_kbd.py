"""키보드 프로토콜 플래그(`kbd` · `mok`)의 와이어 — 블랙박스(pytmux-1043 · 두 서버가 같은 시험을 받는다).

짝지은 프로세스 안 시험: `test_kitty_kbd_wire.py` — `pane.feed()` 로 `CSI > 1 u` 를 먹이고
`srv._layout_msg(sess)` 를 직접 부르며, 실 PTY 시험도 `p.kbd_flags` 를 들여다본다. 여기서는
패널 안 프로그램이 그 시퀀스를 **실제로 내게** 하고 소켓으로 받은 layout 만 본다:

  ⑴ 패널 안 프로그램이 `CSI > 1 u`(kitty 키보드 프로토콜 올림)를 내면 서버가 layout 을 **다시
     방송**하고 그 패널 항목에 `kbd` 가 실린다. `CSI < u`(내림) 뒤에는 그 칸이 **없다**
     (0 을 싣지 않는다 — 옛 클라에게 종전과 같은 바이트).
  ⑵ `CSI > 4 ; 2 m`(modifyOtherKeys 2)는 `mok == 2` 로, `CSI > 4 ; 0 m` 뒤에는 칸이 없다.

플래그를 켠 프로그램은 시험이 끝날 때까지 **살아 있어야 한다** — 정본 서버는 POSIX 에서 켠 앱이
사라진 패널의 플래그를 2초 주기로 회수한다(`serverpty._kbd_stale` — 앱이 내리지 않고 죽어도 다음
키부터 레거시로 돌아가게). ☠ 첫 판은 한 줄짜리 프로그램이 시퀀스만 내고 끝났고, macOS 에서 늦게
붙은 클라의 layout 에 칸이 없었다(회수가 먼저 돌았다 · 실측 2026-12-24). 그래서 프로그램은 올리고 →
엔터를 기다리고 → 내리고 → 엔터를 기다린다(표식 `PBBON`·`PBBOFF` 로 어디까지 갔는지 본다).

⚠ Windows 에서는 ConPTY 가 가운데에 있다 — 그것이 이 시퀀스를 서버로 넘기지 않으면 서버는 볼 길이
없다(`kbd` 는 0 으로 남아 레거시 = 안전). **번들 ConPTY**(pywinpty 의 conpty.dll + OpenConsole.exe —
두 서버가 기본으로 쓰는 것)는 넘긴다(실측 2026-12-24 · 두 서버). 그래서 SKIP 은 «번들이 없어 시스템
conhost 로 도는 Windows» 에서만이다 — 번들이 있는데 안 오면 **실패**다. ☠ 첫 판은 Windows 면 무조건
SKIP 이었고, 그러면 `msg["kbd"]` 를 지운 뮤턴트(`kbd-not-in-layout`·`mok-not-in-layout`)가 «통과(0)»
로 **살아남았다**.

  ⑶ **켠 앱이 내리지 않고 사라지면 서버가 걷는다**(POSIX · 정본 `serverpty._sweep_stale_kbd`·
     `serverio._sweep_stale_mouse` — 2초 주기). 안 걷으면 셸 프롬프트의 Ctrl+C 가 `CSI 99;5 u` 로
     가고(kbd·mok), 마우스 보고가 프롬프트에 글자로 박힌다(mouse). 프로그램이 플래그를 올린 채
     끝나면 몇 초 안에 layout 이 다시 오고 그 칸이 꺼져 있다. 대조도 함께 잰다 — **살아 있는** 앱의
     플래그는 주기가 몇 번 지나도 남는다(걷는 쪽으로만 틀린 서버를 가른다).
     Windows 에는 PTY 의 전경 프로세스 그룹이 없어 정본도 걷지 않는다 — 명시 SKIP.
     ☠ Rust 서버에는 이 회수가 없었다(실측 2026-12-24 · macOS: 정본은 앱이 끝나고 2초 안팎에 걷었고,
     Rust 서버는 20초 상한까지 `kbd`·`mok`·`mouse` 셋 다 남았다 — 세 번씩 다시 돌려도 같았다).

못 옮긴 것(와이어로 못 잰다): 정본 인코더가 그 칸으로 키를 어떻게 부호화하는가(`key_to_bytes` —
클라 쪽 순수 함수) · 대체 화면에서의 플래그 스택 분리(`kbd_alt` — 영속 스냅샷 칸) · 클라 배선.
"""
import os
import sys

import harness  # noqa: F401 (경로 설정)
from blackbox import bundled_conpty_dir
from blackbox_cmd import ENTER, IS_WINDOWS, cmd_server, last, ready, screen_text, wait_after, wait_text
from run import skip

#: 패널 안에서 도는 프로그램 — 올리고(`PBBON`) 엔터를 기다리고, 내리고(`PBBOFF`) 엔터를 기다린다.
#: 표식은 둘로 쪼개 적는다(명령줄 에코에 합친 글이 없게 — 화면의 표식은 프로그램의 출력이다).
_PROBE = r'''
import sys
on, off = sys.argv[1].replace("ESC", "\x1b"), sys.argv[2].replace("ESC", "\x1b")
w = sys.stdout.write
w(on); w("PBB" + "ON\n"); sys.stdout.flush()
sys.stdin.readline()
w(off); w("PBB" + "OFF\n"); sys.stdout.flush()
sys.stdin.readline()
'''


#: 플래그를 올리고(`PBBUP`) 엔터를 기다렸다가 **내리지 않고** 끝나는 프로그램(`PBBDEAD`). 서버가
#: 보는 것은 SIGKILL·ssh 끊김으로 죽은 앱과 같다 — 모드는 켜진 채이고 전경은 셸로 돌아온다.
_ORPHAN = r'''
import os, sys
on = sys.argv[1].replace("ESC", "\x1b")
w = sys.stdout.write
w(on); w("PBB" + "UP\n"); sys.stdout.flush()
sys.stdin.readline()
w("PBB" + "DEAD\n"); sys.stdout.flush()
os._exit(0)
'''

#: 살아 있는 앱을 지켜보는 시간(초) — 정본의 회수 주기(2초)가 두 번은 돈다.
_ALIVE_WATCH = 5.0
#: 앱이 사라진 뒤 회수를 기다리는 상한(초). 주기는 2초지만 부하가 높은 상자를 본다. 회수가 없는
#: 서버에서는 영영 안 오므로 상한이 길어도 판정은 같다.
_REAP_LIMIT = 20.0


def _active(c):
    lay = last(c.seen, "layout")
    assert lay and lay.get("panes"), f"layout 이 없다: {[m.get('t') for m in c.seen]}"
    act = [p for p in lay["panes"] if p.get("active")]
    return act[0] if act else lay["panes"][0]


def _has(pane, key, want):
    """그 패널을 다룬 layout 인가 — `want` 가 None 이면 **칸이 없어야** 한다(0 을 싣는 것도 아니다)."""
    def hit(m):
        if m.get("t") != "layout":
            return False
        ent = [p for p in m.get("panes", ()) if p.get("id") == pane]
        return bool(ent) and (key not in ent[0] if want is None else ent[0].get(key) == want)
    return hit


async def _flag_roundtrip(key, on, value, off):
    async with cmd_server() as bb:
        script = os.path.join(bb.home, "kbdprobe.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(_PROBE)
        c = await bb.connect()
        await ready(c)
        pane = _active(c)["id"]
        assert key not in _active(c), f"아무것도 안 켰는데 {key} 칸이 있다: {_active(c)}"
        mark = len(c.seen)
        await c.send_input('"%s" "%s" "%s" "%s"%s' % (
            sys.executable, script, on.replace("\x1b", "ESC"), off.replace("\x1b", "ESC"), ENTER))
        assert await wait_text(c, "PBBON", 30, pane), "플래그를 올리는 프로그램이 안 떴다(시험 전제)"
        got = await wait_after(c, mark, _has(pane, key, value), 15)
        if got is None:
            await c.send_input(ENTER + ENTER)            # 프로그램을 끝낸다
            system_conhost = IS_WINDOWS and bundled_conpty_dir() is None
            assert system_conhost, (f"패널의 {on!r} 뒤에도 layout 에 {key} 가 없다: "
                                    f"{key}={_active(c).get(key)!r}")
            skip(f"번들 ConPTY 가 없다 — 시스템 conhost 가 패널의 {on!r} 를 서버로 넘기지 않는다"
                 f"({key} 는 0 으로 남는다 — 레거시)")
            return
        # 늦게 붙은 클라도 같은 칸을 받는다(layout 은 패널의 현재 플래그를 싣는다).
        late = await bb.connect()
        await ready(late)
        assert _active(late).get(key) == value, f"늦게 붙은 클라의 layout 에 {key} 가 없다: {_active(late)}"
        mark = len(c.seen)
        await c.send_input(ENTER)                        # 프로그램이 내린다
        assert await wait_text(c, "PBBOFF", 20, pane), "프로그램이 내리는 데까지 못 갔다(시험 전제)"
        down = await wait_after(c, mark, _has(pane, key, None), 15)
        assert down is not None, f"{off!r} 뒤에도 {key} 칸이 남았다: {_active(c).get(key)!r}"
        await c.send_input(ENTER)                        # 프로그램을 끝낸다


async def test_an_app_pushing_kitty_keyboard_flags_shows_up_as_kbd_in_layout():
    await _flag_roundtrip("kbd", "\x1b[>1u", 1, "\x1b[<u")


async def test_an_app_setting_modify_other_keys_shows_up_as_mok_in_layout():
    await _flag_roundtrip("mok", "\x1b[>4;2m", 2, "\x1b[>4;0m")


async def _orphaned_flag_is_reaped(key, on, value, off_value, then=None):
    """`on` 을 낸 프로그램이 살아 있는 동안은 `key == value` 가 남고, 내리지 않고 끝나면 꺼진다.
    `off_value` 는 꺼진 모양이다 — None 이면 칸이 없고(`kbd`·`mok`), 0 이면 0 이 실린다(`mouse`)."""
    if IS_WINDOWS:
        skip("Windows 에는 PTY 의 전경 프로세스 그룹이 없다 — 켠 앱이 사라졌는지 물을 길이 없어 "
             "정본도 회수하지 않는다(serverio._pane_fg_pgid 가 0)")
    async with cmd_server() as bb:
        script = os.path.join(bb.home, "kbdorphan.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(_ORPHAN)
        c = await bb.connect()
        await ready(c)
        pane = _active(c)["id"]
        assert not _active(c).get(key), f"아무것도 안 켰는데 {key} 가 켜져 있다: {_active(c)}"
        mark = len(c.seen)
        await c.send_input('"%s" "%s" "%s"%s' % (sys.executable, script, on.replace("\x1b", "ESC"), ENTER))
        assert await wait_text(c, "PBBUP", 30, pane), "플래그를 올리는 프로그램이 안 떴다(시험 전제)"
        got = await wait_after(c, mark, _has(pane, key, value), 15)
        assert got is not None, f"패널의 {on!r} 뒤에도 layout 에 {key} 가 없다: {_active(c).get(key)!r}"
        # 대조: 켠 앱이 살아 있으면 주기가 지나도 그대로다.
        mark = len(c.seen)
        await c.pump(_ALIVE_WATCH)
        early = [m for m in c.seen[mark:] if _has(pane, key, off_value)(m)]
        assert not early, f"켠 앱이 살아 있는데 {key} 를 걷었다: {early[-1]}"
        alive = await bb.connect()
        await ready(alive)
        assert _active(alive).get(key) == value, f"켠 앱이 살아 있는데 {key} 가 꺼졌다: {_active(alive)}"
        # 앱이 내리지 않고 끝난다 → 서버가 걷고 layout 을 다시 보낸다.
        mark = len(c.seen)
        await c.send_input(ENTER)
        assert await wait_text(c, "PBBDEAD", 20, pane), "프로그램이 끝나는 데까지 못 갔다(시험 전제)"
        down = await wait_after(c, mark, _has(pane, key, off_value), _REAP_LIMIT)
        assert down is not None, (f"켠 앱이 사라지고 {_REAP_LIMIT:.0f}초가 지나도 {key} 가 남았다: "
                                  f"{_active(c).get(key)!r} — 죽은 앱의 모드를 서버가 안 걷는다")
        # 그 뒤에 붙는 클라도 꺼진 것을 받는다(화면 모델이 꺼진 것이지 한 번 보낸 프레임이 아니다).
        late = await bb.connect()
        await ready(late)
        assert not _active(late).get(key), f"회수 뒤에 붙은 클라의 layout 에 {key} 가 있다: {_active(late)}"
        if then is not None:
            await then(c, pane)


async def _a_late_mouse_report_is_not_typed_into_the_shell(c, pane):
    """추적이 꺼진 패널로 온 마우스 보고(회수 전에 출발한 것)는 버린다 — 셸에 글자로 박히지 않는다."""
    import base64
    await c.send({"t": "input", "mouse": True, "data": base64.b64encode(b"\x1b[<0;7;3M").decode()})
    await c.send_input("echo PBB''AFT" + ENTER)
    ran = await wait_text(c, "PBBAFT", 20, pane)
    text = screen_text(c.seen, pane)
    # 셸에 닿은 보고는 글자로 남거나(`7;3M`) 줄 편집기가 삼키면서 뒤이은 명령을 망친다.
    assert ran and "7;3M" not in text, ("추적이 꺼진 패널의 셸에 마우스 보고가 들어갔다"
                                        f"(뒤이은 명령이 돌았나 = {ran}):\n" + text)


async def test_kitty_keyboard_flags_left_by_a_dead_app_are_reaped():
    await _orphaned_flag_is_reaped("kbd", "\x1b[>1u", 1, None)


async def test_modify_other_keys_left_by_a_dead_app_is_reaped():
    await _orphaned_flag_is_reaped("mok", "\x1b[>4;2m", 2, None)


async def test_mouse_tracking_left_by_a_dead_app_is_reaped():
    await _orphaned_flag_is_reaped("mouse", "\x1b[?1000h", 1, 0,
                                   then=_a_late_mouse_report_is_not_typed_into_the_shell)

"""attach·재접속 때 받는 **full 스냅샷** — 블랙박스(pytmux-780).

짝지은 프로세스 안 시험: `test_server.py` 의 attach/full 재동기 시험들 — `srv._send_full(client)` 를
직접 부르거나 `pane.feed()` 로 화면을 채운 뒤 `ClientConn._sent_rows` 를 들여다본다. 여기서는
서버를 별 프로세스로 띄우고 실 셸에 출력을 내게 한 뒤 **소켓으로 받은 프레임만** 본다:

  · 늦게 붙은 클라는 **그 패널에 새 출력이 없어도** 첫 `screen`(full) 프레임에 이미 화면에 있는
    글을 받는다 — 델타 기준이 없는 클라에게 서버가 현재 화면 전체를 보낸다는 계약.
  · 모든 클라가 떠나도 세션·셸은 살아 있고, 다시 붙은 클라는 **같은 패널**(같은 pane id)의
    화면을 첫 full 프레임으로 받으며 그 셸에 계속 칠 수 있다.
  · full 묶음의 **꼬리**(`status` 뒤에 붙는 `blocks`·`cwd`)는 패널마다가 아니라 **종류마다** 묶여
    온다 — blocks(전 패널) 다음에 cwd(전 패널). 패널이 둘이어야 갈린다(pytmux-1036 후속 · Rust
    서버가 패널마다 엮어 보내던 것). `claude` 꼬리까지의 순서는 Claude 패널이 있어야 나와서
    Rust 쪽 `tests/core_full_tail.rs` 가 잰다.

출력은 `파이썬 -c "print('PBB'+'…')"` 로 낸다 — 입력 줄 자체에는 합친 글이 없어서, 화면에서
그 글을 보면 그것은 **셸의 출력**이다(입력 에코와 구분된다). cmd·sh 둘 다 같은 줄로 돈다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `attach-no-snapshot` · `reattach-no-snapshot`
(full 재동기가 패널 화면을 빼고 보낸다) · `full-tail-interleaved`(꼬리를 패널마다 엮어 보낸다).
"""
import sys

import harness  # noqa: F401 (경로 설정)
from blackbox import IS_WINDOWS, py_write_line
from blackbox_cmd import ENTER, cmd_server, last, ready, screens, wait_text


def _print_line(a: str, b: str) -> str:
    """셸이 `a+b` 를 출력하게 하는 입력 줄 — 화면의 `a+b` 는 입력 에코가 아니라 출력이다."""
    return '"%s" -c "print(\'%s\'+\'%s\')"%s' % (sys.executable, a, b, ENTER)


def _first_full(c, pane):
    """attach 의 **full 재동기 묶음 안에서** 그 패널에 대해 받은 `screen` 프레임의 글 — 없으면 None.

    full 재동기는 한 송신 잠금 안에서 `layout` → 패널마다 `screen` → `status` 순으로 나간다. 그
    `status` 뒤에 오는 화면은 flush(출력 방송)의 것이다 — attach 때 서버가 셸에 다시 그리기를
    청하므로(SIGWINCH·ConPTY 재그림) flush 도 곧 화면을 보내고, 그것까지 세면 스냅샷이 빠져도
    통과한다(실측: 첫 판의 뮤턴트가 살아남았다)."""
    started = False
    for m in c.seen:
        t = m.get("t")
        if t == "layout":
            started = True
        elif started and t == "status":
            return None
        elif started and t == "screen" and m.get("pane") == pane:
            return "\n".join(screens([m]).get(pane, []))
    return None


def _active_pane(c):
    lay = last(c.seen, "layout")
    assert lay and lay.get("panes"), f"layout 이 없다: {[m.get('t') for m in c.seen]}"
    act = [p["id"] for p in lay["panes"] if p.get("active")]
    return act[0] if act else lay["panes"][0]["id"]


async def test_a_late_client_gets_the_current_screen_in_its_first_full_frame():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        pane = _active_pane(a)
        await a.send_input(_print_line("PBB", "SNAP1"))
        assert await wait_text(a, "PBBSNAP1", 20, pane), "셸 출력이 첫 클라에 안 왔다(시험 전제)"
        await a.quiet(0.8)

        late = await bb.connect()
        await ready(late)
        assert _active_pane(late) == pane, "늦게 붙은 클라가 다른 패널을 받았다(같은 세션이 아니다)"
        first = _first_full(late, pane)
        assert first is not None, (f"늦게 붙은 클라가 그 패널의 full screen 을 못 받았다: "
                                   f"{[m.get('t') for m in late.seen]}")
        assert "PBBSNAP1" in first, f"첫 full 프레임에 이미 있던 출력이 없다:\n{first}"


async def test_reattach_after_every_client_left_restores_the_same_pane():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        pane = _active_pane(a)
        await a.send_input(_print_line("PBB", "KEEP2"))
        assert await wait_text(a, "PBBKEEP2", 20, pane), "셸 출력이 첫 클라에 안 왔다(시험 전제)"
        await a.quiet(0.5)
        await bb.close_clients()                 # 모두 떠난다(서버만 남는다)
        assert a.eof, "클라 연결이 닫히지 않았다"

        b = await bb.connect()
        await ready(b)
        assert _active_pane(b) == pane, f"재접속이 다른 패널을 받았다: {pane} → {_active_pane(b)}"
        first = _first_full(b, pane)
        assert first is not None and "PBBKEEP2" in first, (
            f"재접속 첫 full 프레임에 떠나기 전 화면이 없다:\n{first}")
        # 같은 셸이 살아 있어 계속 칠 수 있다.
        await b.send_input(_print_line("PBB", "AGAIN3"))
        assert await wait_text(b, "PBBAGAIN3", 20, pane), "재접속 뒤 입력이 셸에 닿지 않았다"


# ── full 묶음의 꼬리 순서 ────────────────────────────────────────────────────────
#: full 묶음에서 `status` 뒤에 붙어 오는 프레임 종류.
_TAIL = ("blocks", "cwd", "claude")


def _mark_line(cwd: str) -> str:
    """셸이 블록 하나(OSC 133 A·C·D)와 cwd(OSC 7)를 내게 하는 입력 줄 — 그 패널에 꼬리 두 종류가 생긴다."""
    if IS_WINDOWS:
        return py_write_line("\x1b]133;A\x07\x1b]133;C\x07\x1b]133;D;0\x07"
                             "\x1b]7;file://host%s\x1b\\" % cwd)
    return ("printf '\\033]133;A\\033\\\\\\033]133;C\\033\\\\\\033]133;D;0\\033\\\\"
            "\\033]7;file://host%s\\033\\\\'\n" % cwd)


def _full_tail(c):
    """attach 의 full 묶음에서 `status` **바로 뒤에 이어 오는** 꼬리 프레임들 `(종류, 패널)`.

    묶음은 한 송신 잠금 안에서 나가므로 꼬리는 `status` 에 붙어 있다. 꼬리가 아닌 프레임이 나오면
    거기서 끊는다 — 그 뒤의 `blocks`·`cwd` 는 flush(변경 방송)의 것이라 세지 않는다."""
    types = [m.get("t") for m in c.seen]
    assert "layout" in types and "status" in types[types.index("layout"):], f"full 묶음이 없다: {types}"
    at = types.index("status", types.index("layout"))
    out = []
    for m in c.seen[at + 1:]:
        if m.get("t") not in _TAIL:
            break
        out.append((m["t"], m.get("pane")))
    return out


async def _mark_pane(c, cwd: str) -> int:
    """활성 패널에 블록과 cwd 를 만들고 그 패널 id 를 돌려준다(둘 다 와이어로 온 것을 본 뒤)."""
    await c.send_input(_mark_line(cwd))
    got = await c.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == cwd, 20)
    assert got, f"cwd {cwd} 가 안 왔다(시험 전제): {[m.get('t') for m in c.seen]}"
    pane = got["pane"]
    assert await c.wait_for(lambda m: m.get("t") == "blocks" and m.get("pane") == pane
                            and m.get("blocks"), 20), f"패널 {pane} 의 블록이 안 왔다(시험 전제)"
    return pane


async def test_the_tail_of_a_full_resync_goes_out_kind_by_kind():
    async with cmd_server() as bb:
        a = await bb.connect(caps=["blocks", "cwd"])
        await ready(a)
        one = await _mark_pane(a, "/pbb/one")
        await a.send({"t": "cmd", "action": "split", "orient": "lr"})
        assert await a.wait_for(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 2, 15), \
            "split 뒤 패널 둘 layout 이 안 왔다"
        await a.quiet(0.8)
        two = await _mark_pane(a, "/pbb/two")          # 새 패널이 활성이다
        assert two != one, "두 번째 표식이 같은 패널에 갔다(분할한 패널이 활성이 아니다)"
        await a.quiet(0.8)

        late = await bb.connect(caps=["blocks", "cwd"])
        await ready(late)
        tail = _full_tail(late)
        # 종류마다 묶고, 그 안에서는 화면과 같은 차례(활성 패널 먼저)다. 패널마다 엮으면
        # blocks·cwd·blocks·cwd 가 된다.
        want = [("blocks", two), ("blocks", one), ("cwd", two), ("cwd", one)]
        assert tail == want, f"full 묶음의 꼬리 순서가 다르다: {tail} != {want}"

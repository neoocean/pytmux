"""블록 와이어 계약의 **블랙박스** 판(pytmux-780) — `test_blocks_wire.py` 짝.

별 프로세스 서버 + 소켓만 쓴다(`tests/blackbox.py`). 원본은 `pane.feed(OSC 133)` 로 패널에 직접
먹였지만 여기서는 **실 셸에 `printf` 를 쳐 넣어** 같은 시퀀스가 패널 출력으로 나오게 한다.
계약: blocks 는 `caps:["blocks"]` 를 광고한 클라에게만 가고, 안 바뀌면 다시 안 보내고,
늦게 붙은 광고 클라는 기존 블록을 받는다. 원본 9개 전부(alt 화면 전이 시험 포함)를 옮겼다.

Windows 에서도 돈다(pytmux-780 후속): 셸이 cmd 라 `printf` 대신 `py_write_line` 으로 같은 바이트를
출력하고 엔터는 `\\r` 이다. Windows 판이 A·C·D 를 BEL 종결로 내는 것은 무해한 잔재다 — 한때
«ConPTY 가 ST 연속 OSC 의 첫 것만 넘긴다»고 적었지만 재현 스크립트의 리터럴 실수(ESC 가 빠진
`\\x1b]`) 탓이었고, 바른 ST 연속은 전부 온다(pytmux-831 · test_shell_integration_osc_terminator).
"""
import harness  # noqa: F401 (경로 설정)
from blackbox import ENTER, IS_WINDOWS, blackbox_server, py_write_line

if IS_WINDOWS:
    OSC133 = py_write_line("\x1b]133;A\x07\x1b]133;C\x07\x1b]133;D;0\x07")
else:
    OSC133 = ("printf '\\033]133;A\\033\\\\\\033]133;C\\033\\\\\\033]133;D;0\\033\\\\'\n")


def _blocks(msgs):
    return [m for m in msgs if m.get("t") == "blocks"]


async def _ready(c):
    first = await c.wait_for(lambda m: m.get("t") in ("layout", "full", "screen"), 15)
    assert first is not None, "attach 후 초기 프레임이 안 왔다: %r" % [m.get("t") for m in c.seen]
    await c.quiet(0.8)


async def test_client_without_caps_never_receives_blocks():
    async with blackbox_server() as bb:
        c = await bb.connect()
        await _ready(c)
        await c.send_input(OSC133)
        await c.quiet(1.5)
        assert any(m.get("t", "").startswith("screen") for m in c.seen), "화면 프레임이 없다(시험이 공허)"
        assert not _blocks(c.seen), "광고하지 않은 클라에 blocks 가 갔다"


async def test_client_that_advertises_caps_receives_blocks():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["blocks"])
        await _ready(c)
        await c.send_input(OSC133)
        got = await c.wait_for(lambda m: m.get("t") == "blocks" and m.get("blocks")
                               and m["blocks"][-1].get("state") == "done", 10)
        assert got, "광고한 클라가 완료된 blocks 를 못 받았다: %r" % [m.get("t") for m in c.seen]
        assert got["blocks"][-1]["exit"] == 0


async def test_two_clients_get_different_frames_by_capability():
    async with blackbox_server() as bb:
        old = await bb.connect()
        new = await bb.connect(caps=["blocks"])
        await _ready(old)
        await _ready(new)
        await old.send_input(OSC133)
        assert await new.wait_for(lambda m: m.get("t") == "blocks", 10), "신 클라가 blocks 를 못 받았다"
        await old.quiet(1.0)
        assert not _blocks(old.seen), "구 클라에 blocks 가 샜다"


async def test_malformed_caps_does_not_break_the_handshake():
    async with blackbox_server() as bb:
        c = await bb.connect(caps="blocks")        # 목록이 아닌 문자열
        got = await c.wait_for(lambda m: m.get("t") == "layout", 15)
        assert got, "잘못된 caps 에서 핸드셰이크가 깨졌다: %r" % [m.get("t") for m in c.seen]
        await c.send_input(OSC133)
        await c.quiet(1.5)
        assert not _blocks(c.seen), "목록이 아닌 caps 를 능력으로 인정했다"


async def test_no_shell_integration_means_no_blocks_even_when_advertised():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["blocks"])
        await _ready(c)
        mark = len(c.seen)
        await c.send_input("echo hi" + ENTER)
        await c.quiet(1.5)
        assert len(c.seen) > mark, "출력 프레임이 안 왔다(시험이 공허)"
        assert not _blocks(c.seen), "셸 통합이 없는데 블록이 생겼다"


async def test_blocks_are_not_resent_every_frame():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["blocks"])
        await _ready(c)
        await c.send_input(OSC133)
        assert await c.wait_for(lambda m: m.get("t") == "blocks", 10)
        await c.quiet(1.0)
        n, mark = len(_blocks(c.seen)), len(c.seen)
        for _ in range(3):
            await c.send_input("echo x" + ENTER)
        await c.quiet(1.0)
        assert any(m.get("t", "").startswith("screen") for m in c.seen[mark:]), \
            "화면 프레임이 안 왔다 — 시험이 공허하다"
        assert len(_blocks(c.seen)) == n, "블록이 안 바뀌었는데 다시 보냈다"


async def test_a_client_attaching_later_receives_existing_blocks():
    async with blackbox_server() as bb:
        first = await bb.connect(caps=["blocks"])
        await _ready(first)
        await first.send_input(OSC133)
        assert await first.wait_for(lambda m: m.get("t") == "blocks", 10)
        late = await bb.connect(caps=["blocks"])
        got = await late.wait_for(lambda m: m.get("t") == "blocks" and m.get("blocks"), 10)
        assert got, "늦게 붙은 클라가 기존 블록을 못 받았다: %r" % [m.get("t") for m in late.seen]


async def test_a_late_client_without_caps_still_gets_nothing():
    async with blackbox_server() as bb:
        first = await bb.connect(caps=["blocks"])
        await _ready(first)
        await first.send_input(OSC133)
        assert await first.wait_for(lambda m: m.get("t") == "blocks", 10)
        late = await bb.connect()
        await _ready(late)
        await late.quiet(1.5)
        assert not _blocks(late.seen), "초기 동기화에서 구 클라에 blocks 가 샜다"


async def test_screen_and_delta_report_alt_screen_transitions():
    async with blackbox_server() as bb:
        c = await bb.connect()
        first = await c.wait_for(lambda m: m.get("t") == "screen" and m.get("alt") is False, 15)
        assert first, "alt=False 첫 화면이 안 왔다: %r" % [m.get("t") for m in c.seen]
        for seq, raw, alt in (("\\033[?1049h", "\x1b[?1049h", True),
                              ("\\033[?1049l", "\x1b[?1049l", False)):
            mark = len(c.seen)
            await c.send_input(py_write_line(raw) if IS_WINDOWS else "printf '%s'\n" % seq)
            got = await c.wait_for(
                lambda m: m.get("t") == "screen-delta" and m.get("alt") is alt
                and c.seen.index(m) >= mark, 10)
            assert got, "screen-delta 에 alt=%s 가 안 왔다" % alt

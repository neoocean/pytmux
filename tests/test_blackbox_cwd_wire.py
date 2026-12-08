"""패널 cwd 와이어 계약의 **블랙박스** 판(pytmux-780 2단계 파일럿).

`test_cwd_wire.py` 와 같은 계약을 **별 프로세스 서버 + 소켓**만으로 잰다(`tests/blackbox.py`).
서버 내부(`srv`·`pane.feed`)는 안 만진다 — 패널에 `OSC 7` 을 먹이는 방법은 **실 셸에 `printf` 를
쳐 넣는 것**(= 사용자가 `cd` 한 것과 같은 와이어 경로)뿐이다.

옮긴 것(원본 7개 중 6개): caps 없는 클라 침묵 · caps 광고 클라 수신(값·패널 id) · 값 불변 시 재전송
없음 · 값 변경 시 재전송 · 늦게 붙은 클라 초기 수신 · 늦게 붙은 caps 없는 클라 침묵.
안 옮긴 것: `test_blocks_and_cwd_do_not_starve_each_other` — OSC 133(블록) 수신은 같은 방식으로
셸에서 낼 수 있어 다음 슬라이스(test_blocks_wire 변환)와 함께 옮긴다.

Windows 에서도 돈다(pytmux-780 후속): 셸이 cmd 라 `printf` 대신 `py_write_line` 으로 같은 OSC 7
바이트를 출력하고 엔터는 `\\r` 이다(POSIX 입력은 원본 그대로).
"""
import harness  # noqa: F401 (경로 설정)
from blackbox import ENTER, IS_WINDOWS, blackbox_server, py_write_line

CWD = "/home/me/proj"


def _cwds(msgs):
    return [m for m in msgs if m.get("t") == "cwd"]


async def _cd(client, path=CWD):
    """셸이 OSC 7 을 출력하게 한다(= 사용자가 cd 를 쳤다). ESC 는 printf 가 만든다."""
    if IS_WINDOWS:
        await client.send_input(py_write_line("\x1b]7;file://host%s\x1b\\" % path))
    else:
        await client.send_input("printf '\\033]7;file://host%s\\033\\\\'\n" % path)


async def _ready(c):
    """첫 layout/화면 프레임이 올 때까지(= 세션이 섰다)."""
    first = await c.wait_for(lambda m: m.get("t") in ("layout", "full", "screen"), 15)
    assert first is not None, "attach 후 초기 프레임이 안 왔다: %r" % [m.get("t") for m in c.seen]
    await c.quiet(0.8)


async def test_client_without_caps_never_receives_cwd():
    async with blackbox_server() as bb:
        c = await bb.connect()
        await _ready(c)
        await _cd(c)
        await c.quiet(1.5)
        assert any(m.get("t") not in ("cwd",) for m in c.seen), "서버가 아무것도 안 보냈다(시험이 공허)"
        assert not _cwds(c.seen), "광고하지 않은 클라에 cwd 가 갔다"


async def test_client_that_advertises_caps_receives_cwd():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["cwd"])
        await _ready(c)
        await _cd(c)
        got = await c.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == CWD, 10)
        assert got, "광고한 클라가 cwd 를 못 받았다: %r" % [m.get("t") for m in c.seen]
        assert isinstance(got.get("pane"), int), got


async def test_cwd_is_not_resent_every_frame():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["cwd"])
        await _ready(c)
        await _cd(c)
        assert await c.wait_for(lambda m: m.get("t") == "cwd", 10), "첫 값이 안 왔다"
        await c.quiet(1.0)
        n = len(_cwds(c.seen))
        mark = len(c.seen)
        for _ in range(3):                       # 화면만 바꾼다(cwd 는 그대로)
            await c.send_input("echo hello" + ENTER)
        await c.quiet(1.0)
        assert len(c.seen) > mark, "화면 갱신 프레임조차 안 왔다(시험이 공허)"
        assert len(_cwds(c.seen)) == n, "안 바뀐 cwd 를 다시 보냈다: %r" % _cwds(c.seen[mark:])


async def test_changed_cwd_is_sent_again():
    async with blackbox_server() as bb:
        c = await bb.connect(caps=["cwd"])
        await _ready(c)
        await _cd(c)
        assert await c.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == CWD, 10)
        await _cd(c, "/home/me/other")
        got = await c.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == "/home/me/other", 10)
        assert got, "바뀐 cwd 가 안 왔다: %r" % _cwds(c.seen)


async def test_a_client_attaching_later_receives_cwd():
    async with blackbox_server() as bb:
        first = await bb.connect(caps=["cwd"])
        await _ready(first)
        await _cd(first)
        assert await first.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == CWD, 10)

        late = await bb.connect(caps=["cwd"])
        got = await late.wait_for(lambda m: m.get("t") == "cwd" and m.get("cwd") == CWD, 10)
        assert got, "늦게 붙은 클라가 현재 cwd 를 못 받았다: %r" % [m.get("t") for m in late.seen]


async def test_a_late_client_without_caps_still_gets_nothing():
    async with blackbox_server() as bb:
        first = await bb.connect(caps=["cwd"])
        await _ready(first)
        await _cd(first)
        assert await first.wait_for(lambda m: m.get("t") == "cwd", 10)

        late = await bb.connect()
        await _ready(late)
        await late.quiet(1.5)
        assert not _cwds(late.seen), "초기 동기화 경로로 샜다"

"""PTY 를 닫은 뒤에도 서버가 새 소켓을 읽는다 — 블랙박스 판(pytmux-776 회귀 · pytmux-780).

`test_pty_close_selector.py` 는 루프 selector 맵을 직접 들여다본다. 여기서는 **결과만** 잰다:
실 서버(별 프로세스)에서 패널 PTY 를 여럿 열었다 닫은 뒤, 새로 붙는 소켓 여럿이 모두 `hello`
에 답을 받아야 한다. 닫힌 PTY fd 의 selector 키가 남으면 그 번호를 받은 새 연결은 서버가 영원히
못 읽어 `layout` 이 안 온다(원 증상: 서버는 썼는데 같은 루프 클라가 5초 타임아웃).
"""
import harness  # noqa: F401 (경로 설정)
from blackbox import ENTER, blackbox_server


async def _ready(c):
    got = await c.wait_for(lambda m: m.get("t") == "layout", 15)
    assert got is not None, "attach 후 layout 이 안 왔다: %r" % [m.get("t") for m in c.seen]
    await c.quiet(0.5)


async def _probe(bb, n=6):
    """새 연결 n 개를 **동시에 열어 둔 채** 각각 layout 을 받는지 본다(낮은 fd 번호를 연달아 먹는다)."""
    cs = [await bb.connect() for _ in range(n)]
    for i, c in enumerate(cs):
        got = await c.wait_for(lambda m: m.get("t") == "layout", 8)
        assert got, "PTY 를 닫은 뒤 새 소켓 #%d 가 서버에서 답을 못 받았다(selector 잔존키?): %r" % (
            i, [m.get("t") for m in c.seen])
    for c in cs:
        c.close()


async def test_sockets_still_read_after_ptys_are_killed_by_command():
    async with blackbox_server() as bb:
        a = await bb.connect()
        await _ready(a)
        for _ in range(4):
            await a.send({"t": "cmd", "action": "new_window"})
            await a.quiet(0.6)
        for _ in range(4):
            await a.send({"t": "cmd", "action": "kill_window"})
            await a.quiet(0.6)
        await _probe(bb)


async def test_sockets_still_read_after_shells_exit_by_themselves():
    async with blackbox_server() as bb:
        a = await bb.connect()
        await _ready(a)
        for _ in range(3):
            await a.send({"t": "cmd", "action": "new_window"})
            await a.quiet(0.6)
            await a.send_input("exit" + ENTER)     # 셸이 스스로 끝난다 → 서버의 EOF 정리 경로
            await a.quiet(0.8)
        await _probe(bb)

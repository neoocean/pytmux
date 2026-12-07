"""서버를 비운 **요청 클라 자신**도 `bye` 를 받는다 — 블랙박스(pytmux-835).

짝: `test_blackbox_session_end.py` 는 서버가 빌 때 **다른** 클라가 `bye` 를 받고 서버가 물러나는
것을 잰다. 여기서는 그 명령을 **보낸** 클라를 잰다. 종전에는 그 클라만 `bye` 없이 EOF 를 봤다
(Windows 실측 — 다른 클라는 받았다): `_notify_no_sessions` 가 `running=False` 를 **동기로** 세우면
요청 클라의 `handle_client` 루프(`while self.running`)가 명령 처리 직후 끝나 `finally` 에서 writer
를 닫고, `_spawn` 으로 미룬 `bye` 송신은 이미 닫힌 writer 에 닿았다. 파이썬 클라는 `bye` 없는 EOF
를 «드롭» 으로 읽어 재접속을 되풀이한 뒤 `msg.server_lost`(«강제 종료됐는지 확인»)로 끝났다 —
제 손으로 서버를 비운 사용자에게 «밖에서 죽었다» 고 말한 셈이다.

서버를 비우는 길 넷(마지막 `kill_window` · 마지막 패널의 `kill_pane` · 마지막 `kill_session` ·
`kill_server`)을 각각 재고, 다른 클라도 여전히 받는지 함께 본다(고치다 반대쪽을 잃지 않게).

뮤테이션 반증: `serverio._notify_no_sessions` 의 동기 write 를 종전 `_spawn(_send_to(...))` 으로
되돌리면 요청 클라 쪽 단언이 운다(pytmux-835 보고).
"""
import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import cmd_server, ready


def _bye(m):
    return m.get("t") == "bye"


def _types(c, mark):
    return [m.get("t") for m in c.seen[mark:]]


async def _empty_the_server_with(cmd: dict):
    async with cmd_server() as bb:
        me = await bb.connect()
        await ready(me)
        other = await bb.connect()
        await ready(other)
        mm, mo = len(me.seen), len(other.seen)
        await me.send(cmd)
        # EOF 까지 받은 것은 전부 seen 에 쌓인다 — bye 가 왔다면 그 안에 있다(고정 대기 없음).
        for who, c in (("요청 클라", me), ("다른 클라", other)):
            assert await c.wait_eof(20), f"{cmd['action']}: 서버가 비었는데 {who} 연결이 안 닫혔다"
        assert any(_bye(m) for m in other.seen[mo:]), (
            f"{cmd['action']}: 다른 클라가 bye 를 못 받았다: {_types(other, mo)}")
        assert any(_bye(m) for m in me.seen[mm:]), (
            f"{cmd['action']}: 서버를 비운 요청 클라가 bye 없이 EOF 만 봤다: {_types(me, mm)}")


async def test_requester_of_the_last_kill_window_gets_bye():
    await _empty_the_server_with({"t": "cmd", "action": "kill_window"})


async def test_requester_of_the_last_kill_pane_gets_bye():
    await _empty_the_server_with({"t": "cmd", "action": "kill_pane"})


async def test_requester_of_the_last_kill_session_gets_bye():
    await _empty_the_server_with({"t": "cmd", "action": "kill_session"})


async def test_requester_of_kill_server_gets_bye():
    await _empty_the_server_with({"t": "cmd", "action": "kill_server"})

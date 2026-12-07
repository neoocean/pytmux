"""세션이 끝날 때의 와이어 — `bye` · 서버 퇴장 · `detach_others` — 블랙박스(pytmux-780).

짝지은 프로세스 안 시험: `test_server.py` 의 kill-window/마지막 패널 종료/detach 시험들 —
`srv.kill_window(sess)` 를 직접 부르고 `srv.running`·`srv.sessions` 를 단언한다. 여기서는 그 결과가
**소켓과 프로세스에서** 어떻게 보이는가를 잰다(`exit-empty` 기본값 = on):

  · 마지막 창을 `kill_window` 로 닫으면 **다른** 클라는 `bye` 를 받고, 서버가 모든 연결을 닫고
    물러난다(게시했던 pid 가 죽는다).
  · 마지막 셸이 **스스로** 끝나도(`exit`) 붙은 클라가 `bye` 를 받고 서버가 물러난다 — 명령이
    아니라 PTY EOF 정리 경로다.
  · `detach_others` 는 **다른** 클라에게만 `bye` 를 보낸다. 요청한 클라는 그대로 살고 서버도 산다.

⚠ 재서 드러난 갈림(이 시험이 아직 단언하지 않는 것): 서버를 비우는 명령(`kill_window`·`kill_pane`·
`kill_session` 의 마지막 것 · `kill_server`)을 **보낸 클라 자신**은 `bye` 를 못 받고 EOF 만 본다
(Windows 실측 2/2 — 다른 클라는 받는다). `_notify_no_sessions` 가 `running=False` 를 세우면
그 클라의 `handle_client` 루프(`while self.running`)가 곧장 끝나 `finally` 에서 writer 를 닫고,
`_spawn` 으로 미룬 bye 송신은 닫힌 writer 에 닿는다. 파이썬 클라는 bye 없는 EOF 를 «드롭» 으로 읽어
재접속을 되풀이한 뒤 `msg.server_lost`(«강제 종료됐는지 확인») 로 끝난다. 고쳐지면 아래
`_REQUESTER_GETS_BYE` 를 참으로 바꿔 그 단언을 켠다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `end-no-bye`(빈 서버가 `bye` 없이 물러난다) ·
`end-shell-exit-keeps-server`(마지막 셸이 끝나도 서버가 안 물러난다) · `detach-others-wrong-side`
(`bye` 가 요청 클라에게 간다).
"""
import time

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import ENTER, cmd_server, ready, wait_after

#: 서버를 비우는 명령을 보낸 클라도 bye 를 받는가 — 지금은 아니다(머리말 ⚠).
_REQUESTER_GETS_BYE = False


def _bye(m):
    return m.get("t") == "bye"


def _types(c, mark):
    return [m.get("t") for m in c.seen[mark:]]


async def _gone(bb, pid, c, timeout=20.0):
    """그 서버 pid 가 죽었는가 — 우리가 띄운 pid 하나의 생존만 본다(스코프 안 판정)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not bb.alive(pid):
            return True
        await c.pump(0.2)
    return not bb.alive(pid)


async def test_killing_the_last_window_says_bye_and_the_server_leaves():
    async with cmd_server() as bb:
        me = await bb.connect()
        await ready(me)
        other = await bb.connect()
        await ready(other)
        pid = bb.published_pid()
        assert pid and bb.alive(pid), "서버 pid 가 이 홈에 게시되지 않았다(시험 전제)"
        mm, mo = len(me.seen), len(other.seen)
        await me.send({"t": "cmd", "action": "kill_window"})
        got = await wait_after(other, mo, _bye, 15)
        assert got is not None, f"마지막 창을 닫았는데 다른 클라가 bye 를 못 받았다: {_types(other, mo)}"
        for who, c in (("요청 클라", me), ("다른 클라", other)):
            assert await c.wait_eof(15), f"서버가 비었는데 {who} 연결이 닫히지 않았다"
        if _REQUESTER_GETS_BYE:
            assert any(_bye(m) for m in me.seen[mm:]), f"요청 클라가 bye 를 못 받았다: {_types(me, mm)}"
        assert await _gone(bb, pid, me), "빈 서버가 물러나지 않았다(게시한 pid 가 산다)"


async def test_the_last_shell_exiting_by_itself_ends_the_server():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        pid = bb.published_pid()
        assert pid and bb.alive(pid), "서버 pid 가 이 홈에 게시되지 않았다(시험 전제)"
        mark = len(a.seen)
        await a.send_input("exit" + ENTER)
        got = await wait_after(a, mark, _bye, 20)
        assert got is not None, f"마지막 셸이 끝났는데 bye 가 안 왔다: {_types(a, mark)}"
        assert await a.wait_eof(15), "bye 뒤 연결이 닫히지 않았다"
        assert await _gone(bb, pid, a), "마지막 셸이 끝났는데 서버가 물러나지 않았다"


async def test_detach_others_says_bye_only_to_the_other_clients():
    async with cmd_server() as bb:
        me = await bb.connect()
        await ready(me)
        other = await bb.connect()
        await ready(other)
        mm, mo = len(me.seen), len(other.seen)
        await me.send({"t": "cmd", "action": "detach_others"})
        got = await wait_after(other, mo, _bye, 10)
        assert got is not None, f"다른 클라가 bye 를 못 받았다: {_types(other, mo)}"
        await me.quiet(0.8)
        assert not any(_bye(m) for m in me.seen[mm:]), "요청한 클라까지 bye 를 받았다"
        await me.send({"t": "ping", "ts": 11})
        pong = await me.wait_for(lambda m: m.get("t") == "pong" and m.get("ts") == 11, 5)
        assert pong is not None, "detach_others 뒤 요청 클라의 연결이 죽었다"
        pid = bb.published_pid()
        assert pid and bb.alive(pid), "detach_others 가 서버를 내렸다"

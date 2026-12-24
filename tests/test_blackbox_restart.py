"""영역 ① 세션 유지 재시작의 **블랙박스** 짝(pytmux-780).

짝지은 프로세스 안 시험: `test_restart.py`·`test_ptyhost_restart.py` — 그쪽은 `save_resume_state` 가 쓴
JSON 과 복원된 `srv.sessions` 를 단언한다. 여기서는 소켓이 약속하는 결과만 잰다:

  재시작 명령(`cmd restart_server`)을 받은 서버는 ⓐ 붙은 클라에 `restarting` 을 알리고 ⓑ 같은
  엔드포인트에 다시 서며 ⓒ **같은 셸**이 살아 있다 — 재시작 전에 셸 변수에 넣은 값을 재시작 뒤
  같은 패널에서 다시 읽을 수 있고, 재시작 전 화면 글자도 남아 있다.

셸 변수로 «같은 셸» 을 재는 까닭: 새 셸이 떠도 프롬프트와 `echo` 는 똑같이 동작한다. 변수는 그
프로세스의 메모리에만 있으므로 새 셸이면 빈 값이 나온다. `echo [%V%][$V]` 는 cmd(앞 칸)와
sh(뒤 칸) 어느 쪽에서도 한 칸만 펼쳐진다.

Windows 의 세션 유지 재시작은 pty-host 가 있어야 하므로(`serverpersist.restart_server`) 하니스를
`pty_host=True` 로 띄운다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `restart-host-reattach`(Windows) ·
`restart-execv-noresume`(POSIX).
"""
import asyncio
import time

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import (IS_WINDOWS, cmd_server, last, ready, screen_text, type_line,
                          wait_text)

MARK = "PBB_BEFORE_RESTART"


async def _wait_row(c, word, timeout=20.0) -> bool:
    """화면에 `word` **하나만** 있는 행(= 명령 출력 줄)이 생길 때까지."""
    from blackbox_cmd import screens
    end = time.monotonic() + timeout
    while True:
        if any(r.strip() == word for rows in screens(c.seen).values() for r in rows):
            return True
        if time.monotonic() >= end:
            return False
        await c.pump(0.2)


async def _reconnect(bb, timeout=40.0):
    """재시작 뒤 같은 엔드포인트에 다시 붙는다(포트·pid 는 바뀔 수 있다).

    ⚠ 붙자마자 layout 이 온다고 끝이 아니다 — 앞 주인은 `restarting` 을 보낸 뒤에도 잠깐
    listen 을 쥐고 있어(실측 0.2초) 그 틈의 hello 를 받는다(이 시험 첫 실측이 그랬다). 그래서
    붙은 뒤 1초를 두고 ping 에 pong 이 오는 연결만 «새 주인» 으로 친다."""
    end = time.monotonic() + timeout
    last_err = None
    while time.monotonic() < end:
        try:
            c = await bb.connect(cols=80, rows=24)
            got = await c.wait_for(lambda m: m.get("t") in ("layout", "error"), 8)
            if got is not None and got.get("t") == "layout":
                await c.quiet(1.0, cap=3.0)
                await c.send({"t": "ping", "ts": 1})
                if await c.wait_for(lambda m: m.get("t") == "pong", 5):
                    return c
            last_err = got
            c.close()
        except (OSError, ConnectionError) as e:
            last_err = e
        await asyncio.sleep(0.5)
    raise AssertionError(f"재시작 뒤 {timeout}s 안에 다시 붙지 못했다: {last_err!r}")


async def test_restart_keeps_the_same_shell_and_screen():
    async with cmd_server(pty_host=IS_WINDOWS) as bb:
        c = await bb.connect(cols=80, rows=24)
        await ready(c)
        # ☠ **한 줄로 친다**(pytmux-838 · CI ubuntu 3.12): 두 줄을 연달아 치면 느린 러너에서 둘째
        # 줄이 셸의 다음 프롬프트보다 먼저 닿는다 — tty 가 그 줄을 미리 메아리하고, 셸은 그 뒤에
        # 찍은 `$ ` 바로 옆에 출력을 내서 출력 줄이 `$ PBB_BEFORE_RESTART` 가 된다(실측 화면).
        # 그러면 「그 낱말만 있는 행」을 기다리는 아래가 영영 못 찾는다. 한 줄이면 앞 명령이
        # 끝나기를 기다릴 일이 없다(`ready` 가 첫 프롬프트까지는 기다린다).
        await type_line(c, ("set PBBV=kept& echo " if IS_WINDOWS else "PBBV=kept; echo ") + MARK)
        # 명령줄(`echo PBB_…`)이 아니라 **출력 줄**(그 낱말만 있는 행)을 기다린다.
        out_line = await _wait_row(c, MARK)
        assert out_line, "재시작 전 표식이 화면에 안 떴다(시험이 공허):\n" + screen_text(c.seen)
        before = last(c.seen, "status")
        n_windows = len(before["windows"]) if before else 1
        old_pid = bb.published_pid()

        await c.send({"t": "cmd", "action": "restart_server"})
        note = await c.wait_for(lambda m: m.get("t") == "restarting", 15)
        assert note is not None, "재시작 통지(restarting)가 안 왔다: %r" % [m.get("t") for m in c.seen[-20:]]
        assert await c.wait_eof(), "재시작 통지 뒤에도 앞 서버가 연결을 안 닫았다"
        c.close()

        c2 = await _reconnect(bb)
        bb.note_pids()
        await c2.quiet(1.0)
        st = last(c2.seen, "status")
        assert st is not None and len(st["windows"]) == n_windows, (n_windows, st)
        assert MARK in screen_text(c2.seen), \
            "재시작 뒤 화면에 재시작 전 글자가 없다:\n" + screen_text(c2.seen)
        await type_line(c2, "echo [%PBBV%][$PBBV]")
        assert await wait_text(c2, "[kept]", 20), (
            "재시작 뒤 셸 변수가 사라졌다 — 같은 셸이 아니다:\n" + screen_text(c2.seen))
        # 서버 프로세스가 실제로 바뀌었는가(Windows host 모드) 또는 같은 pid 로 re-exec 했는가(POSIX).
        new_pid = bb.published_pid()
        assert new_pid is not None, "재시작 뒤 엔드포인트에 pid 가 게시되지 않았다"
        if IS_WINDOWS:
            assert new_pid != old_pid, ("host 모드 재시작은 후속 프로세스여야 한다", old_pid, new_pid)


async def test_restart_all_tells_attached_clients_to_relaunch():
    """밖에서 친 `restart-all`(단발 control)은 붙은 클라의 `restarting` 통지에 `relaunch: true` 를
    싣는다 — 클라가 제자리 재접속 대신 **자기를 다시 띄우게** 하는 유일한 신호다(외부 트리거라 클라가
    제 손으로 그 모드를 세울 수 없다). 패널 안에서 친 `cmd restart_server` 는 그 칸을 싣지 않는다
    (위 시험이 그 길이다 — 여기서 대조로 다시 본다). 짝: `test_restart.py`
    `test_restart_server_relaunch_flag_on_wire`(POSIX 전용 · fake writer) · pytmux-1043."""
    async with cmd_server(pty_host=IS_WINDOWS) as bb:
        c = await bb.connect(cols=80, rows=24)
        await ready(c)
        ctl = await bb.connect_raw({"t": "control", "line": "restart-all", "token": bb.read_token()})
        note = await c.wait_for(lambda m: m.get("t") == "restarting", 15)
        assert note is not None, "restart-all 뒤 재시작 통지가 안 왔다: %r" % [m.get("t") for m in c.seen[-20:]]
        assert note.get("relaunch") is True, f"restart-all 의 통지에 relaunch 가 없다: {note}"
        await ctl.wait_eof(15)
        ok = last(ctl.seen, "ok")
        assert ok is not None and ok.get("result") == "restarting", (
            "restart-all 단발의 답이 `restarting` 이 아니다", ctl.seen)
        assert await c.wait_eof(), "재시작 통지 뒤에도 앞 서버가 연결을 안 닫았다"
        c.close()
        c2 = await _reconnect(bb)
        bb.note_pids()

        # 대조 — 패널 안에서 친 재시작은 relaunch 를 싣지 않는다.
        await c2.send({"t": "cmd", "action": "restart_server"})
        plain = await c2.wait_for(lambda m: m.get("t") == "restarting", 15)
        assert plain is not None, "restart_server 뒤 재시작 통지가 안 왔다"
        assert not plain.get("relaunch"), f"제자리 재시작의 통지에 relaunch 가 실렸다: {plain}"
        assert await c2.wait_eof(), "재시작 통지 뒤에도 앞 서버가 연결을 안 닫았다"
        c2.close()
        await _reconnect(bb)
        bb.note_pids()

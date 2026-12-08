"""history-limit — 패널당 스크롤백 한도 옵션 (pytmux-789 · tmux history-limit 동형).

  · 한도는 **새 패널부터** 먹는다 — 이미 있는 패널은 제 값을 지킨다.
  · [HISTORY_MIN, HISTORY_MAX] 로 접힌다(메모리 안전선) · 숫자 아님은 무시.
  · opts.json 에 영속되고 status 로 클라에 실린다.
  · 정본 표(COMMANDS/COMMAND_OPTIONS/SETTINGS)에 한 줄씩 있다 — 두 클라 설정 화면의 근거.

되돌리면 실패해야 하는 오라클:
  · `_make_main_screen` 이 HISTORY 상수를 도로 쓰면 → test_new_pane_honours_limit_old_pane_keeps_its_own
  · 상·하한 접기를 지우면 → test_limit_is_clamped_to_the_memory_safety_bounds
  · status 에서 칸을 빼면 → test_status_and_persistence
"""
import json
import os

import harness
from harness import server_only, teardown


async def test_new_pane_honours_limit_old_pane_keeps_its_own():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        old = sess.active_window.active_pane
        assert old.history_limit == 10000
        assert old.screen.history.top.maxlen == 10000
        assert srv.set_history_limit(2500) == 2500
        new = srv.spawn_pane(80, 24)
        try:
            assert new.history_limit == 2500, "새 패널은 바뀐 한도를 쓴다"
            assert new.screen.history.top.maxlen == 2500
            # 실제로 넘치면 그 한도에서 회전한다.
            new.feed(b"".join(b"line %d\r\n" % i for i in range(3000)))
            assert len(new.screen.history.top) == 2500
        finally:
            if new.child_pid > 0:     # 내가 띄운 셸만 pid 로 거둔다(이름 일괄 kill 금지)
                try:
                    os.kill(new.child_pid, 9)
                except OSError:
                    pass
        assert old.screen.history.top.maxlen == 10000, "이미 있는 패널은 제 한도를 지킨다"
        assert old.history_limit == 10000
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_limit_is_clamped_to_the_memory_safety_bounds():
    from pytmuxlib.protocol import HISTORY_MAX, HISTORY_MIN, clamp_history_limit
    assert (HISTORY_MIN, HISTORY_MAX) == (100, 100000)
    assert clamp_history_limit(10**9) == HISTORY_MAX
    assert clamp_history_limit(1) == HISTORY_MIN
    assert clamp_history_limit("20000") == 20000
    for bad in (None, "abc", True, "", object()):
        assert clamp_history_limit(bad) == 10000, bad
    srv, task, sock = await server_only()
    try:
        assert srv.set_history_limit(10**9) == HISTORY_MAX
        assert srv.set_history_limit("junk") == HISTORY_MAX, "숫자 아님은 현행 유지"
        assert srv.set_history_limit(5) == HISTORY_MIN
        srv.set_history_limit(None)
        assert srv.history_limit == HISTORY_MIN, "None 은 조회 — 값을 안 바꾼다"
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_status_and_persistence():
    import pytmux
    from pytmuxlib import serverpersist
    assert "history_limit" in serverpersist.ServerPersistMixin._PERSISTED_OPT_KEYS
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        assert srv._status_msg(sess)["history_limit"] == 10000
        srv.set_history_limit(7000)
        assert srv._status_msg(sess)["history_limit"] == 7000
        assert json.load(open(srv.opts_path))["history_limit"] == 7000
        assert pytmux.Server(sock).history_limit == 7000, "재시작 왕복"
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


def test_surface_tables_carry_the_option():
    from pytmuxlib import clientutil as cu
    assert any(c[0] == "history-limit" for c in cu.COMMANDS)
    assert "history-limit" in cu.COMMAND_OPTIONS
    row = next(s for s in cu.SETTINGS if s["key"] == "history-limit")
    assert row["backend"] == "server" and row["type"] == "enum"
    assert "10000" in row["choices"]

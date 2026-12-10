"""하네스가 **자기 임시물을 거두는가**(pytmux-435 ④).

`server_only` 은 서버마다 임시 토큰 DB 하나와 캡처 디렉터리 하나를 만든다 — 그것이
격리의 값이다. 그런데 종전 `teardown` 은 **환경변수만 풀고 파일은 뒀다.** 스위트가
서버를 수백 곳에서 띄우므로 한 바퀴가 그만큼을 상자에 남긴다. 이 상자 실측
(2026-09-02): `pytmux-db-*` **2393개** · `pytmux-cap-*` **2847개**. 아무도 세지 않았고
아무도 지우지 않았다.

⛔ **여기서 재는 것은 「지우는 코드가 있나」가 아니라 「남았나」다.** 435 ③ 이 같은 교훈을
   QA 층에서 말한다 — 정리 코드가 있다는 것만 재고 결과를 안 재면, 정리는 실패한 채로
   조용히 산다.
"""
import os
import tempfile
import time

import harness  # noqa: F401  (sys.path 주입)


async def test_teardown_takes_its_own_temp_files_with_it():
    """서버 한 바퀴가 끝나면 그 서버가 쓰던 임시 DB·캡처 디렉터리가 **없어야** 한다."""
    # 진단(pytmux-773): 누가 그 DB 를 열었나 — 스레드·호출 자리. CI windows 3.13 에서만
    # 남는데 거기서 쥔 프로세스가 **이 프로세스 자신**이었다(Restart Manager 실측).
    import importlib
    import threading
    import traceback
    udb = importlib.import_module("pytmuxlib.claude.usagedb")
    opened, orig = [], udb.connect

    def _spy(path):
        c = orig(path)
        opened.append((threading.current_thread().name, c,
                       "".join(traceback.format_stack(limit=7)[:-1])))
        return c
    udb.connect = _spy
    try:
        await _run_and_check(opened)
    finally:
        udb.connect = orig


def _opened_report(opened):
    rows = []
    for thread, conn, stack in opened:
        try:
            conn.close()
            state = "close 됨"
        except Exception as e:
            state = f"close 실패 {e!r}"
        rows.append(f"[{thread} · {state}]\n{stack}")
    return f"연 연결 {len(opened)}개:\n" + "\n".join(rows)


async def _run_and_check(opened):
    async with harness.running_server() as (_srv, _task, _sock):
        db = os.environ["PYTMUX_TOKENS_DB"]
        cap = os.environ["PYTMUX_CAPTURE_DIR"]
        assert os.path.isdir(cap), cap
        # DB 는 서버가 토큰을 적을 때 생긴다 — 있으면 있고 없으면 없다. 재는 것은
        # 「끝난 뒤에 남았나」이므로 여기서는 경로만 쥔다.
    # Windows 는 아직 쥔 파일을 teardown 이 미뤄 둔다(harness `_DEFERRED_TEMP`) — 서버 객체를
    # 놓은 뒤 미룬 것을 거두는 데까지가 하네스의 몫이다. 거기까지 하고 「남았나」를 잰다.
    _srv = None
    harness.flush_deferred_temp(collect=True)
    assert not os.path.exists(cap), f"캡처 디렉터리가 남았다: {cap}"
    for suffix in ("", "-wal", "-shm"):
        assert not os.path.exists(db + suffix), (
            f"임시 토큰 DB 가 남았다: {db + suffix} — {_why_held(db + suffix)}\n"
            f"{_opened_report(opened)}")


def _why_held(path):
    """남은 파일을 **누가** 쥐었나(Windows Restart Manager) + 지우기 시도의 오류.

    CI windows 3.13 에서만 남는다(pytmux-773) — 그 상자가 이 맥에 없어서 실패 메시지가
    증거를 싣게 했다. 다른 OS·API 실패면 아는 만큼만 말한다."""
    out = []
    try:
        os.remove(path)
        return "다시 지우니 지워졌다(늦게 놓임)"
    except OSError as e:
        out.append(f"remove: {e!r}")
    if os.name != "nt":
        return "; ".join(out)
    try:
        import ctypes
        from ctypes import wintypes
        rm = ctypes.WinDLL("rstrtmgr")

        class _PU(ctypes.Structure):
            _fields_ = [("pid", wintypes.DWORD), ("start", wintypes.FILETIME)]

        class _INFO(ctypes.Structure):
            _fields_ = [("proc", _PU), ("app", ctypes.c_wchar * 256),
                        ("svc", ctypes.c_wchar * 64), ("type", ctypes.c_int),
                        ("status", ctypes.c_ulong), ("session", wintypes.DWORD),
                        ("restartable", wintypes.BOOL)]
        h = wintypes.DWORD()
        key = ctypes.create_unicode_buffer(64)
        if rm.RmStartSession(ctypes.byref(h), 0, key):
            return "; ".join(out + ["RmStartSession 실패"])
        try:
            files = (ctypes.c_wchar_p * 1)(path)
            rm.RmRegisterResources(h, 1, files, 0, None, 0, None)
            need, n, why = wintypes.UINT(0), wintypes.UINT(16), wintypes.DWORD()
            infos = (_INFO * 16)()
            rc = rm.RmGetList(h, ctypes.byref(need), ctypes.byref(n), infos, ctypes.byref(why))
            held = [f"{infos[i].proc.pid}:{infos[i].app}" for i in range(n.value)]
            out.append(f"쥔 프로세스(rc={rc}) {held} · 나={os.getpid()}")
        finally:
            rm.RmEndSession(h)
    except Exception as e:                 # 진단이 시험을 넘어뜨리지 않는다
        out.append(f"진단 실패: {e!r}")
    return "; ".join(out)


async def test_teardown_does_not_take_a_file_the_test_itself_named():
    """⛔ **접두사 밖으로 넓히지 않는다** — 캡처 override 자체를 재는 시험의 파일까지
    지우면 그 시험을 망친다. 남의 이름은 안 건드린다."""
    mine = tempfile.mkdtemp(prefix="somebody-elses-")
    try:
        harness._discard_temp(mine, "pytmux-cap-")
        assert os.path.isdir(mine), "우리 접두사가 아닌데 지웠다"
    finally:
        os.rmdir(mine)


async def test_the_sweep_reaps_only_what_is_ours_and_old():
    """묵은 것에만 수명이 있다 — **우리 접두사 · 나이 초과** 둘을 다 만족할 때만.

    ⚠ 나이 조건이 없으면 **병렬로 도는 다른 런**이 지금 쥔 파일을 지워 그 런을 망친다.
    그래서 세 부류를 한 자리에 놓고 하나만 사라지는지 본다."""
    tmp = tempfile.gettempdir()
    old_stamp = time.time() - 48 * 3600
    made = {}
    for key, name in (("ours_old", "pytmux-db-selftest-old.tokens.db"),
                      ("ours_new", "pytmux-db-selftest-new.tokens.db"),
                      ("theirs_old", "notpytmux-selftest-old.db")):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write("x")
        if key.endswith("_old"):
            os.utime(p, (old_stamp, old_stamp))
        made[key] = p
    try:
        harness.sweep_stale_temp(hours=24.0)
        assert not os.path.exists(made["ours_old"]), "우리 것이고 묵었는데 안 거뒀다"
        assert os.path.exists(made["ours_new"]), "아직 젊은 것을 거뒀다 — 병렬 런을 망친다"
        assert os.path.exists(made["theirs_old"]), "우리 접두사가 아닌 것을 거뒀다"
    finally:
        for p in made.values():
            if os.path.exists(p):
                os.remove(p)


async def test_teardown_actually_reaps_the_server(harness_mod=None):
    """`teardown` 은 서버를 **취소만 하지 않고 거둔다**(pytmux-453).

    종전에는 `cancel()` 만 하고 `asyncio.run` 의 마무리에 맡겼다. 그러면 `serve()` 가
    자기 `async with server:` 를 못 빠져나와 listen 소켓이 안 닫히고, 그 안의 루프
    다섯도 안 죽는다 — 한 이벤트 루프에서 서버를 여러 번 띄우는 테스트(페더레이션
    E2E)가 회차마다 앞 서버를 통째로 이고 갔다. 실측(macOS · 14회차):
    **fd 10 → 30 · 산 태스크 7 → 15**. 그 조건이 곧 pytmux-453 의 「간헐 병합 실패」가
    나던 조건이다(별 프로세스로 띄우면 20/20 병합).

    ⛔ **"teardown 이 안 터진다"로는 이걸 못 잡는다** — 그건 종전에도 참이었다.
       그래서 «정말 끝났는가»를 태스크의 상태로 잰다.
    """
    import asyncio

    from harness import server_only, teardown

    srv, task, sock = await server_only()
    await teardown(srv, task, sock)
    assert task.done(), \
        "teardown 이 serve 태스크를 안 거뒀다 — listen 소켓과 루프 다섯이 그대로 남는다"

    # 그리고 그 안에서 띄운 루프들도 남지 않아야 한다(이름으로 확인 — 그것이 쌓이던 것).
    alive = [t for t in asyncio.all_tasks()
             if not t.done()
             and any(n in getattr(t.get_coro(), "__qualname__", "")
                     for n in ("_flush_loop", "_liveness_loop",
                               "_autorename_loop"))]
    assert not alive, "서버 루프가 살아남았다: %r" % [
        t.get_coro().__qualname__ for t in alive]


async def test_serve_waits_for_its_loops_to_finish_cancelling():
    """serve 는 자기 루프를 **취소만 청하고 먼저 끝나지 않는다**(pytmux-838).

    위 시험은 루프가 한두 바퀴 안에 죽는 형상에서만 이빨이 있다 — CI ubuntu 3.11 에서
    `_flush_loop` 가 살아남아 붉어졌는데(3.11 의 `wait_for` 는 안쪽 태스크의 취소를 따로
    기다려 그 몇 바퀴가 더 길다) 3.13 상자에서는 같은 코드가 늘 초록이었다. 그래서 여기서는
    취소를 끝내는 데 **여러 바퀴가 걸리는 루프**를 심어 «serve 가 끝났다 ⇒ 루프도 끝났다» 를
    어느 파이썬에서나 잰다 — serve 끝의 거두기(`asyncio.wait(loops …)`)를 지우면 운다."""
    import asyncio
    from unittest.mock import patch

    from harness import server_only, teardown
    from pytmuxlib import serverio

    finished = []

    async def _liveness_loop(self):
        # (종전에는 `_usage_loop` 를 갈아 끼웠다 — 그 루프는 pytmux-880 에서 걷혔다.)
        # 3.11 `wait_for` 의 꼴 그대로: 안쪽 태스크를 기다리다 취소되면 **그 안쪽의 취소를
        # 따로 기다린다**(`_cancel_and_wait`) — 그래서 취소가 끝나는 데 여러 바퀴가 걸린다.
        inner = asyncio.ensure_future(asyncio.Event().wait())
        try:
            await asyncio.wait({inner})
        except asyncio.CancelledError:
            inner.cancel()
            await asyncio.wait({inner})
            finished.append(True)
            raise

    # «serve 가 돌아온 그 순간» 에 루프가 끝나 있었나를 잰다. 나중에 보면 못 가른다 —
    # teardown 의 뒤쪽 대기(토큰 동기화 한 바퀴)와 Windows `Server.serve` 의 수신기 거두기
    # (`server.py`)가 바퀴를 벌어 줘서다(그래서 CI 에서도 windows 3.11 은 초록 · ubuntu 3.11 만
    # 붉었다 — 뮤테이션 실측). 그래서 루프를 띄우고 거두는 `ServerIOMixin.serve` 의 출구에서 본다.
    at_serve_done = []
    orig_serve = serverio.ServerIOMixin.serve

    async def serve(self):
        try:
            await orig_serve(self)
        finally:
            at_serve_done.append(bool(finished))

    with patch.object(serverio.ServerIOMixin, "_liveness_loop", _liveness_loop),             patch.object(serverio.ServerIOMixin, "serve", serve):
        srv, task, sock = await server_only()
        await teardown(srv, task, sock)
    assert task.done(), "teardown 이 serve 태스크를 안 거뒀다"
    assert at_serve_done == [True],         "serve 가 자기 루프의 취소가 끝나기 전에 먼저 끝났다 — 루프를 이고 간다"

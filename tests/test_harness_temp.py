"""하네스가 **자기 임시물을 거두는가**(pytmux-435 ④).

`server_only` 은 서버마다 캡처 디렉터리 하나를 만들었다(임시 토큰 DB 는 pytmux-885, 캡처 디렉터리는
pytmux-930 에서 그 기능과 함께 걷었다 — 지금 하네스는 서버마다 임시물을 세우지 않는다). 그런데 종전 `teardown` 은 **환경변수만 풀고 파일은 뒀다.** 스위트가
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


async def test_a_server_round_leaves_no_capture_dir_behind():
    """서버 한 바퀴가 우리 접두사 임시물을 **새로 남기지 않는다**.

    종전에는 하네스가 서버마다 캡처 디렉터리(`PYTMUX_CAPTURE_DIR` = `pytmux-cap-*`)를 세우고
    teardown 이 그것을 거두는지 쟀다. 출력 캡처(REC)가 pytmux-930 에서 은퇴해 하네스는 그 값을
    세우지 않는다 — 그러니 「남았나」는 «새 `pytmux-cap-*` 가 하나도 없다» 로 잰다(임시 디렉터리
    이름만 본다 · 내용은 안 읽는다)."""
    tmp = tempfile.gettempdir()

    def ours():
        return {n for n in os.listdir(tmp) if n.startswith("pytmux-cap-")}

    before = ours()
    async with harness.running_server() as (_srv, _task, _sock):
        assert "PYTMUX_CAPTURE_DIR" not in os.environ, "하네스가 은퇴한 캡처 격리를 다시 세웠다"
        assert "PYTMUX_TOKENS_DB" not in os.environ
    assert not (ours() - before), f"서버 한 바퀴가 캡처 디렉터리를 남겼다: {sorted(ours() - before)}"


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

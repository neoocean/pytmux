"""§10-D P3/P4 servermixin 배선: 패널→트랜스크립트 매핑 캐시 + _scan_claude 증분
적재(usage_xc) 테스트.

스크랩 footer 누계(usage 테이블)와 **병행**으로, 응답 종료 시 패널의 Claude
트랜스크립트(~/.claude/projects/*.jsonl)에서 4항목 토큰을 usage_xc 로 멱등 적재한다.
실 ps/lsof·실 파일은 transcript.find_transcript 와 _pane_cwd 를 몽키패치해 헤드리스로
검증한다(부수효과 주입은 transcript 모듈 설계의 일부).
"""
import json
import os
import tempfile

import harness  # noqa: F401  (경로 설정 + 플러그인 별칭 등록)
from harness import server_only, teardown
from pytmuxlib import transcript, usagedb

_BUSY = "\x1b[2J\x1b[H✽ Crunching… (3s · ↑ 1k tokens)\r\n".encode("utf-8")
_IDLE = b"\x1b[2J\x1b[H? for shortcuts\r\n"
_ORIG_FIND = transcript.find_transcript   # 몽키패치 후 복원(다른 스위트 누출 방지)


def _evt(msg_id, req, inp=100, out=50, cc=0, cr=0, model="claude-opus-4-8"):
    return json.dumps({
        "type": "assistant", "uuid": f"u-{msg_id}", "requestId": req,
        "timestamp": "2026-06-22T10:00:00.000Z", "sessionId": "sess-1",
        "message": {"id": msg_id, "model": model, "usage": {
            "input_tokens": inp, "output_tokens": out,
            "cache_creation_input_tokens": cc,
            "cache_read_input_tokens": cr}}}) + "\n"


def _append(path, *lines):
    with open(path, "a", encoding="utf-8") as fh:
        for ln in lines:
            fh.write(ln)


async def _settle(pane, timeout=5.0):
    """경로 해석·큰 읽기가 executor 에서 끝나고 그 완료 콜백(꼬리 테일)까지 돌 때까지
    기다린다(pytmux-34 #5 — 해석은 더 이상 루프 스레드에서 동기로 돌지 않는다)."""
    import asyncio
    import harness
    done = await harness.wait_for(
        lambda: not getattr(pane, "_xc_resolving", False)
        and not getattr(pane, "_xc_reading", False), timeout=timeout, step=0.01)
    assert done, "트랜스크립트 해석이 끝나지 않았다"
    await asyncio.sleep(0)          # 완료 콜백이 예약한 꼬리 테일까지 한 바퀴 양보


async def _turn(srv, sess, win, pane):
    """busy → idle 한 턴 구동(committed>0 → 강제 트랜스크립트 테일)."""
    pane.feed(_BUSY)
    srv._scan_claude(sess, win)
    pane.feed(_IDLE)
    srv._scan_claude(sess, win)
    await _settle(pane)


async def test_commit_force_tails_transcript_into_usage_xc():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()
            transcript.find_transcript = lambda pid, cwd: jp   # 매핑 주입
            srv._pane_cwd = lambda pane: d                      # 느린 subprocess 회피
            # 턴이 끝나기 전 Claude 가 usage 레코드를 jsonl 에 기록한 상태를 모사.
            _append(jp, _evt("m1", "r1", inp=10, out=5, cr=985))   # full 1000
            await _turn(srv, sess, win, p)
            conn = srv._tokens_db_conn()
            assert usagedb.xc_count(conn) == 1
            t = usagedb.xc_totals(conn)
            assert t["full"] == 1000 and t["cache_read"] == 985
            assert t["footer"] == 15                            # in+out 근사
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_incremental_tail_no_double_count():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()
            transcript.find_transcript = lambda pid, cwd: jp
            srv._pane_cwd = lambda pane: d
            _append(jp, _evt("m1", "r1", cr=1000))
            await _turn(srv, sess, win, p)
            conn = srv._tokens_db_conn()
            assert usagedb.xc_count(conn) == 1
            # 새 줄 없이 한 턴 더 → offset 으로 재읽기 없음(중복 없음).
            await _turn(srv, sess, win, p)
            assert usagedb.xc_count(conn) == 1
            # 새 레코드 1건 추가 → 증분으로 그것만 적재.
            _append(jp, _evt("m2", "r2", cr=2000))
            await _turn(srv, sess, win, p)
            assert usagedb.xc_count(conn) == 2
            # 같은 xkey 중복 줄이 들어와도 멱등(INSERT OR IGNORE).
            _append(jp, _evt("m2", "r2", cr=2000))
            await _turn(srv, sess, win, p)
            assert usagedb.xc_count(conn) == 2
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_no_transcript_path_is_noop_and_safe():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        transcript.find_transcript = lambda pid, cwd: None   # 매핑 실패
        srv._pane_cwd = lambda pane: None
        await _turn(srv, sess, win, p)                        # 예외 없이 무동작
        conn = srv._tokens_db_conn()
        assert usagedb.xc_count(conn) == 0
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_path_resolution_is_cached_not_per_scan():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        # 셸 pid 가 배정된 뒤에 센다(pytmux-773 · CI windows 3.13 실측: 첫 해석은 pid -1 로,
        # 다음은 실제 pid 로 돌았다 — pid 가 바뀌면 캐시를 버리는 것이 맞는 동작이다).
        # Windows 패널은 실제 pid 가 생성 뒤에 온다(`_pane_shell_pid` 머리말).
        assert await harness.wait_for(lambda: srv._pane_shell_pid(p) > 0, timeout=15.0), \
            "패널 셸 pid 가 15초 안에 안 왔다"
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()
            calls = {"n": 0}
            seen = []

            def _find(pid, cwd):
                calls["n"] += 1
                seen.append(pid)
                return jp
            transcript.find_transcript = _find
            srv._pane_cwd = lambda pane: d
            _append(jp, _evt("m1", "r1", cr=1000))
            # 여러 턴(강제 테일 다회) — lsof/ps 해석은 캐시로 1회만(첫 해석).
            for _ in range(4):
                await _turn(srv, sess, win, p)
            # 진단(pytmux-773 · CI windows 3.13 에서만 2회): 해석마다 받은 pid 와 지금 패널 셸 pid ·
            # 캐시 상태를 싣는다 — 그 상자가 이 맥에 없다.
            assert calls["n"] == 1, (
                f"경로 해석은 캐시돼야(호출 {calls['n']}회) — 해석 pid {seen} · 지금 셸 pid "
                f"{srv._pane_shell_pid(p)} · _xc_path={getattr(p, '_xc_path', None)!r} · "
                f"epoch={getattr(p, '_xc_resolve_epoch', None)} · n={getattr(p, '_xc_resolve_n', None)}")
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_path_resolution_and_big_reads_stay_off_the_loop_thread():
    """pytmux-34 #5: `find_transcript`(POSIX ps·lsof, 각 타임아웃 3초)와 커서 없는 첫
    테일(트랜스크립트 전체 읽기)이 루프 스레드에서 돌아 모든 클라의 프레임이 멎었다.
    느린 해석(0.5초)을 심어 ① 스캔이 그만큼 안 막히고 ② 해석·큰 읽기가 루프 밖
    스레드에서 돌며 ③ 끝나면 결과가 그대로 적재되는지 잰다."""
    import threading
    import time
    srv, task, sock = await server_only()
    orig_tail = transcript.tail_file
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        # Windows 인프로세스 spawn 은 비동기다(pytmux-718) — 셸 pid 가 서기 전에 훑으면
        # 경로 해석 자체가 안 걸린다. Claude 가 도는 패널에는 언제나 pid 가 있다.
        assert await harness.wait_for(lambda: srv._pane_shell_pid(p) > 0, timeout=15.0), \
            "셸 pid 가 서지 않았다"
        loop_thread = threading.current_thread()
        seen = {"find": None, "tail": []}
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()

            def _slow_find(pid, cwd):
                seen["find"] = threading.current_thread()
                time.sleep(0.5)
                return jp

            def _tail(path, off=0):
                seen["tail"].append(threading.current_thread())
                return orig_tail(path, off)
            transcript.find_transcript = _slow_find
            transcript.tail_file = _tail
            srv._pane_cwd = lambda pane: d
            srv._XC_LOOP_READ_MAX = 10          # 이 시험에선 어떤 첫 테일이든 «크다»
            _append(jp, _evt("m1", "r1", inp=10, out=5, cr=985))
            p.feed(_BUSY)
            srv._scan_claude(sess, win)
            p.feed(_IDLE)
            t0 = time.monotonic()
            srv._scan_claude(sess, win)
            took = time.monotonic() - t0
            assert took < 0.3, f"스캔이 해석을 기다렸다({took:.2f}s) — 루프 블로킹"
            await _settle(p)
            assert seen["find"] is not None and seen["find"] is not loop_thread
            assert seen["tail"] and all(t is not loop_thread for t in seen["tail"]), \
                "큰 첫 테일을 루프 스레드에서 읽었다"
            conn = srv._tokens_db_conn()
            assert usagedb.xc_count(conn) == 1, "해석이 끝난 뒤 적재가 안 됐다"
    finally:
        transcript.find_transcript = _ORIG_FIND
        transcript.tail_file = orig_tail
        await teardown(srv, task, sock)


async def test_cursor_persisted_resumes_across_reconnect():
    # set_xc_cursor 가 offset 을 영속 → 새 패널이 같은 경로를 0 부터 재적재하지 않는다.
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()
            transcript.find_transcript = lambda pid, cwd: jp
            srv._pane_cwd = lambda pane: d
            _append(jp, _evt("m1", "r1", cr=1000))
            await _turn(srv, sess, win, p)
            conn = srv._tokens_db_conn()
            cur = usagedb.get_xc_cursor(conn, jp)
            assert cur is not None and cur[0] == os.path.getsize(jp)
            # 패널 offset 캐시를 잃은(재접속) 패널을 모사 — DB 커서로 이어 받아
            # 같은 줄을 재적재하지 않는다.
            p._xc_offset = None
            await _turn(srv, sess, win, p)
            assert usagedb.xc_count(conn) == 1
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_account_carried_into_xc_and_status_total_cache_inclusive():
    # v8 표시층 캐시포함: 적재 시점 패널 계정이 usage_xc 에 실리고, 상태줄 계정 Σ
    # (_account_token_total_xc)가 스크랩 footer 근사(~15)가 아니라 cache 포함 full
    # (1000)을 돌려준다.
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        # 계정을 고정(manual)해 None→Claude 전환 시 재감지로 지워지지 않게 한다.
        p._claude_account = "wo@x.org"
        p._claude_account_manual = True
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()
            transcript.find_transcript = lambda pid, cwd: jp
            srv._pane_cwd = lambda pane: d
            _append(jp, _evt("m1", "r1", inp=10, out=5, cr=985))   # full 1000
            await _turn(srv, sess, win, p)
            conn = srv._tokens_db_conn()
            assert usagedb.xc_totals_by_account(conn) == {"wo@x.org": 1000}
            assert srv._account_token_total_xc(p) == 1000
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)

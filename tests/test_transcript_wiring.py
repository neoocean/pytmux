"""§10-D P3 servermixin 배선: 패널→트랜스크립트 매핑 캐시 테스트.

패널의 Claude 트랜스크립트(~/.claude/projects/*.jsonl) 경로를 잡아 캐시한다 — 프롬프트
앵커(`_xc_refresh_prompt_anchors`)·GUI 트랜스크립트 꼬리·새 세션 판정(`_xc_session_looks_new`)이
그 경로를 쓴다. 실 ps/lsof·실 파일은 transcript.find_transcript 와 _pane_cwd 를 몽키패치해
헤드리스로 검증한다(부수효과 주입은 transcript 모듈 설계의 일부).

(응답 종료마다 그 트랜스크립트에서 4항목 토큰을 토큰 DB 의 usage_xc 로 증분 적재하던 §10-D P4 —
강제 테일·증분 무중복·커서 영속·계정 귀속·status `xc_totals` — 는 pytmux-885(토큰 은퇴 B6)에서
토큰 DB 와 함께 걷었다. 그 시험 다섯도 함께 걷었다.)
"""
import json
import os
import tempfile

import harness  # noqa: F401  (경로 설정 + 플러그인 별칭 등록)
from harness import server_only, teardown
from pytmuxlib import transcript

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
    """경로 해석이 executor 에서 끝날 때까지 기다린다(pytmux-34 #5 — 해석은 더 이상 루프
    스레드에서 동기로 돌지 않는다)."""
    import asyncio
    import harness
    done = await harness.wait_for(
        lambda: not getattr(pane, "_xc_resolving", False), timeout=timeout, step=0.01)
    assert done, "트랜스크립트 해석이 끝나지 않았다"
    await asyncio.sleep(0)          # 완료 콜백까지 한 바퀴 양보


async def _turn(srv, sess, win, pane):
    """busy → idle 한 턴 구동(Claude 패널이면 스캔이 프롬프트 앵커를 갱신하며 경로를 잡는다)."""
    pane.feed(_BUSY)
    srv._scan_claude(sess, win)
    pane.feed(_IDLE)
    srv._scan_claude(sess, win)
    await _settle(pane)


async def test_no_transcript_path_is_noop_and_safe():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        transcript.find_transcript = lambda pid, cwd: None   # 매핑 실패
        srv._pane_cwd = lambda pane: None
        await _turn(srv, sess, win, p)                        # 예외 없이 무동작
        assert getattr(p, "_xc_path", None) is None
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)


async def test_path_resolution_is_cached_not_per_scan():
    # 임시 디렉터리는 서버를 내린 «뒤에» 지운다(pytmux/pytmux-980): 서버가 살아 있으면
    # executor 스레드가 그 트랜스크립트를 읽는 중일 수 있고, Windows 는 열린 파일을 못
    # 지워 `with TemporaryDirectory()` 의 끝이 WinError 32 로 시험을 떨어뜨렸다(단언은 통과).
    tmp = tempfile.TemporaryDirectory()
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
        if True:
            d = tmp.name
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
        try:
            tmp.cleanup()
        except OSError:
            pass    # 그래도 남으면 OS 임시 정리에 맡긴다 — 이 시험이 재는 것이 아니다


async def test_path_resolution_stays_off_the_loop_thread():
    """pytmux-34 #5: `find_transcript`(POSIX ps·lsof, 각 타임아웃 3초)가 루프 스레드에서 돌아
    모든 클라의 프레임이 멎었다. 느린 해석(0.5초)을 심어 ① 스캔이 그만큼 안 막히고 ② 해석이
    루프 밖 스레드에서 돌며 ③ 끝나면 경로가 패널에 실리는지 잰다. (커서 없는 큰 첫 테일을
    executor 로 읽던 갈래는 토큰 적재와 함께 pytmux-885 에서 걷었다.)"""
    import threading
    import time
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        p = win.active_pane
        # Windows 인프로세스 spawn 은 비동기다(pytmux-718) — 셸 pid 가 서기 전에 훑으면
        # 경로 해석 자체가 안 걸린다. Claude 가 도는 패널에는 언제나 pid 가 있다.
        assert await harness.wait_for(lambda: srv._pane_shell_pid(p) > 0, timeout=15.0), \
            "셸 pid 가 서지 않았다"
        loop_thread = threading.current_thread()
        seen = {"find": None}
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, "sess-1.jsonl")
            open(jp, "w").close()

            def _slow_find(pid, cwd):
                seen["find"] = threading.current_thread()
                time.sleep(0.5)
                return jp
            transcript.find_transcript = _slow_find
            srv._pane_cwd = lambda pane: d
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
            assert p._xc_path == jp, "해석이 끝난 뒤 경로가 안 실렸다"
    finally:
        transcript.find_transcript = _ORIG_FIND
        await teardown(srv, task, sock)

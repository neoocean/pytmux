"""pytmux-34 플러그인·인프라 검수 — claude-code 쪽 회귀 시험.

되돌리면 실패해야 하는 오라클:
  · `_fg_is_claude` 의 ps 를 루프 스레드로 되돌리면 → test_fg_is_claude_ps_runs_off_the_loop_thread
  (토큰 DB 디렉터리 하드닝 #1 · 스크래치 홈이 실 DB 를 복사해 오지 않게 하는 스위치 #9 와 드라이버
   호출부 시험은 토큰 DB 와 함께 pytmux-885 에서 걷었다 — 서버가 DB 를 열지도, 디렉터리를 만들지도,
   옛 자리에서 복사해 오지도 않는다. 그 부재는 `test_token_retire_b6.py` 가 잰다.)
  (동기화 신원·키 파일 시험 — `ensure_host_id`·`save_master` — 은 그 계층과 함께 pytmux-883 에서 걷었다.)
  (그림자 /usage 프로브의 캡·바쁨·물러섬 시험은 프로브와 함께 pytmux-880 에서 걷었다.)
"""
import importlib
import os
import time

import harness  # noqa: F401  (경로 설정 + 플러그인 별칭 등록)

sm = importlib.import_module("pytmuxlib.claude.servermixin")


# ── #5 _fg_is_claude 의 ps 가 루프 스레드에서 돌지 않는다 ────────────────────

async def test_fg_is_claude_ps_runs_off_the_loop_thread():
    """pytmux-34 #5: 인식 실패 패널마다 5초에 한 번 `ps`(타임아웃 1초)를 루프에서 동기로
    불렀다. 이제 executor 로 묻고 (pgid, 판정) 캐시로 받는다 — 첫 물음은 «모른다 = False»
    (보수적), 답이 오면 같은 포그라운드 그룹에 그 답을 쓴다. 그룹이 바뀌면 다시 모른다."""
    import threading
    loop_thread = threading.current_thread()
    seen = []

    class _Srv(sm.ServerClaudeMixin):
        @staticmethod
        def _ps_says_claude(pgid):
            seen.append((threading.current_thread(), pgid))
            time.sleep(0.2)
            return True

    class _Pane:
        master_fd = 7

    had = hasattr(os, "tcgetpgrp")
    old_tc = getattr(os, "tcgetpgrp", None)
    old_win = sm.pty_backend.IS_WINDOWS
    pg = {"v": 4242}
    os.tcgetpgrp = lambda fd: pg["v"]
    sm.pty_backend.IS_WINDOWS = False
    try:
        s, p = _Srv(), _Pane()
        t0 = time.monotonic()
        assert s._fg_is_claude(p) is False            # 아직 모른다
        assert time.monotonic() - t0 < 0.1, "ps 를 기다렸다 — 루프 블로킹"
        await harness.wait_for(lambda: not getattr(p, "_fg_claude_pending", False),
                               timeout=5.0)
        assert s._fg_is_claude(p) is True              # 같은 그룹 → 받은 답
        assert seen and all(th is not loop_thread for th, _ in seen), seen
        pg["v"] = 5151                                 # 포그라운드가 바뀌면 다시 모른다
        assert s._fg_is_claude(p) is False
    finally:
        sm.pty_backend.IS_WINDOWS = old_win
        if had:
            os.tcgetpgrp = old_tc
        else:
            del os.tcgetpgrp
        await harness.wait_for(lambda: not getattr(p, "_fg_claude_pending", False),
                               timeout=5.0)

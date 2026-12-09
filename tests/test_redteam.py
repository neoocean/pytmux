"""Tier 3 라이브 레드팀 코어 회귀 — docs/internal/SECURITY_REVIEW.md §9.3.

`scripts/redteam.py` 의 배터리·자원 표본 헬퍼를 **하네스 서버**에 붙여 가볍게 검증한다
(풀 spawn/attach CLI 는 로컬/Windows 수동 — 헤드리스 macOS CI wedge 회피). 단언:
  · 적대 배터리의 무인가/손상 프레임은 전부 거절(auth_failed)·드롭되고 **무인가 수용 0**,
  · 플러드 뒤에도 서버 생존 + **fd 누수 없음**,
  · 자원 표본 헬퍼가 정수를 돌려준다.
"""
import asyncio
import gc
import os
import sys
import tempfile
import time

import harness  # noqa: F401 (sys.path 주입)
from harness import server_only, teardown
from pytmuxlib import ipc

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, "scripts"))
import redteam  # noqa: E402
import contextlib  # noqa: E402


@contextlib.contextmanager
def fast_loopback_cap():
    """루프백 connect 캡을 **프로덕션 기본값**으로 되돌린 채 배터리를 돌린다.

    러너(run.py)는 위생을 위해 넉넉한 캡을 심는다(서버·클라가 한 루프라 동기 stall 이
    거짓 타임아웃을 만든다 — 2026-07-31). 반면 이 모듈의 배터리는 **거절·죽은 엔드포인트를
    대량으로** 두드리는 게 목적이라, 넉넉한 캡을 그대로 쓰면 시도마다 그만큼 기다려 테스트
    예산(90초)을 넘긴다 — 실측: 같은 실패가 어서션(≈10초)에서 **TIMEOUT** 으로 바뀌어
    원인이 가려졌다. 캡의 의미가 정반대로 필요한 구간이므로 여기서만 되돌린다."""
    saved = os.environ.pop(ipc._LOOPBACK_CAP_ENV, None)
    try:
        yield
    finally:
        if saved is not None:
            os.environ[ipc._LOOPBACK_CAP_ENV] = saved


async def test_redteam_battery_rejects_unauth_and_keeps_alive():
    srv, task, ep = await server_only()
    try:
        counts = await redteam.run_battery(ep, rounds=15)
        # 무인가 hello/wrong-token 은 거절, 손상 프레임은 드롭, 수용은 0.
        assert counts["sent"] == 15 * 6, counts
        assert counts["accepted_unexpected"] == 0, counts
        assert counts["rejected"] >= 15 * 2, counts        # unauth_hello + wrong_token
        assert counts["dropped"] >= 15 * 3, counts         # oversized/non_json/non_dict/truncated
        assert counts["rejected"] + counts["dropped"] == counts["sent"], counts
        tok = ipc.read_token(ep)
        assert await redteam.authed_list_alive(ep, tok)
    finally:
        await teardown(srv, task, ep)


async def test_redteam_no_fd_leak_under_flood():
    srv, task, ep = await server_only()
    try:
        gc.collect()
        fd0 = redteam.count_fds()
        await redteam.run_battery(ep, rounds=40)
        gc.collect()
        fd1 = redteam.count_fds()
        if fd0 >= 0:                                        # /proc·/dev/fd 가용 플랫폼
            assert fd1 <= fd0 + 8, (fd0, fd1)              # 연결당 fd 미반환이면 누적
    finally:
        await teardown(srv, task, ep)


async def test_redteam_concurrent_flood_survives_no_unauth():
    # 동시 폭주(웨이브당 width 연결을 진짜 동시에) 뒤에도 서버 생존·무인가 수용 0·
    # fd 회수. 순차 배터리가 못 보는 동시 연결 처리(accept 루프·연결당 태스크)를 친다.
    srv, task, ep = await server_only()
    try:
        gc.collect()
        fd0 = redteam.count_fds()
        counts = await redteam.run_concurrent_flood(ep, waves=4, width=12)
        assert counts["sent"] == 4 * 12, counts
        assert counts["accepted_unexpected"] == 0, counts
        assert counts["peak_inflight"] == 12, counts        # 진짜 동시 폭주
        # 거절/드롭/연결오류로만 귀결(수용 없음). 동시성에서도 합이 보존돼야.
        assert (counts["rejected"] + counts["dropped"]
                + counts["errors"]) == counts["sent"], counts
        gc.collect()
        fd1 = redteam.count_fds()
        if fd0 >= 0:                                         # /proc·/dev/fd 가용 플랫폼
            assert fd1 <= fd0 + 8, (fd0, fd1)               # 동시 연결 후 fd 회수
        tok = ipc.read_token(ep)
        assert await redteam.authed_list_alive(ep, tok)     # 폭주 뒤 생존
    finally:
        await teardown(srv, task, ep)


async def test_redteam_slowloris_keeps_server_responsive():
    # half-open 연결을 잡아둔 채(불완전 프레임, 서버 read 매달림) 정상 클라 list 가
    # 굶지 않아야 한다(연결당 독립 태스크 = HOL 차단 없음). 잡아둔 뒤 서버 생존.
    srv, task, ep = await server_only()
    try:
        tok = ipc.read_token(ep)
        gc.collect()
        fd0 = redteam.count_fds()
        rep = await redteam.run_slowloris(ep, tok, n_conns=20, hold_sec=0.3,
                                          probes=5)
        assert rep["held"] >= 15, rep                       # 대부분 잡힘
        assert rep["probe_ok"] > 0, rep                     # 정상 클라 안 굶김
        assert rep["probe_fail"] == 0, rep
        assert rep["alive_after"] is True, rep              # 잡아둔 뒤 생존
        gc.collect()
        fd1 = redteam.count_fds()
        if fd0 >= 0:                                         # half-open 닫힌 뒤 fd 회수
            assert fd1 <= fd0 + 8, (fd0, fd1)
    finally:
        await teardown(srv, task, ep)


async def test_redteam_authed_fuzz_survives():
    # 인증 통과 후(post-auth) 악성 프레임(control/resize/input/scroll/cmd/unknown)에도
    # 서버 프로세스가 살아 있어야 한다(디스패치 가드 + R3 handle_control 비-str 가드).
    srv, task, ep = await server_only()
    try:
        tok = ipc.read_token(ep)
        rep = await redteam.run_authed_fuzz(ep, tok)
        assert rep["sent"] >= 10, rep                       # top 5 + loop 7
        assert rep["alive_after"] is True, rep              # 어떤 인증 악성에도 생존
    finally:
        await teardown(srv, task, ep, allow_errors=("dispatch",))


async def test_redteam_resource_samplers_return_ints():
    assert isinstance(redteam.count_fds(), int)
    me = os.getpid()
    assert isinstance(redteam.pid_fds(me), int)
    assert isinstance(redteam.pid_rss_kb(me), int)
    # 자원 표본은 모든 지원 플랫폼에서 양수다 — Linux=/proc, macOS/BSD=/dev/fd,
    # Windows=프로세스 핸들 수(count_fds/pid_fds)·tasklist 작업셋(pid_rss_kb, §10 W3).
    # 열거 불가 환경만 -1.
    fds = redteam.count_fds()
    assert fds > 0 or fds == -1
    if ipc.IS_WINDOWS:                                  # §10 W3: -1 폴백이 아니라 실측
        assert redteam.count_fds() > 0
        assert redteam._win_handle_count(me) > 0
        assert redteam.pid_rss_kb(me) > 0


async def test_pid_listening_on_returns_int():
    # §10 W5: 디스커버리 헬퍼는 항상 int 를 돌려준다(못 찾으면 -1, 예외 누출 없음).
    p = redteam._pid_listening_on("127.0.0.1", 1)     # 1 번 포트는 거의 항상 비어있음
    assert isinstance(p, int)
    assert p == -1


async def test_redteam_attach_resource_verdict():
    # §10 W5: attach verdict 가 자원 표본(fd/핸들 증가)을 실제로 반영한다 — 종전엔
    # 표본을 떠도 verdict 가 무시했다. 하네스 서버(=이 프로세스)를 self PID 로 표본해
    # 비파괴 배터리 뒤 핸들 누수 0·무인가 수용 0·생존을 단언.
    srv, task, ep = await server_only()
    try:
        rep = await redteam.redteam_attach(ep, os.getpid(), rounds=12,
                                           destructive=False)
        assert rep["server_alive"] is True, rep
        assert rep["battery"]["accepted_unexpected"] == 0, rep
        assert rep["verdict_ok"] is True, rep
        if ipc.IS_WINDOWS:                             # 표본이 실측되는 플랫폼
            assert rep["resource_growth"] is not None, rep
            assert "fd_growth" in rep["resource_growth"], rep
    finally:
        await teardown(srv, task, ep)


async def test_win_external_pid_handle_sample():
    # §10 W5: 외부-PID 핸들/RSS 표본이 *다른 프로세스*에 대해 실측된다(--spawn 은 self).
    # 짧은 자식(sleeper)을 띄워 OpenProcess 핸들 수·tasklist RSS 가 양수인지 본다.
    if not ipc.IS_WINDOWS:
        return
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert redteam._win_handle_count(child.pid) > 0, "외부 PID 핸들 표본 실패"
        assert redteam._win_rss_kb(child.pid) > 0, "외부 PID RSS 표본 실패"
        assert redteam.pid_fds(child.pid) > 0, "pid_fds(외부) 실패"
    finally:
        child.terminate()
        child.wait(timeout=10)


async def test_attach_selftest_socket_path_within_af_unix_limit():
    """redteam --attach-selftest 는 격리 자식 서버를 PYTMUX_HOME 아래 AF_UNIX 소켓으로
    띄운다. macOS sun_path 한계(~104바이트)를 넘으면 자식이 bind 실패(rc=1)로 조기
    종료해 selftest 가 pytmux 결함이 아닌 harness 경로버그로 죽었다(코드검수 2026-07-10).
    수정: 짧은 base(/tmp)+짧은 prefix. 실제 소켓 경로가 한계 안인지 회귀로 못박는다.
    (POSIX 전용 — Windows 는 TCP 라 경로길이 무관.)"""
    if os.name == "nt":
        return
    import tempfile
    short_base = "/tmp" if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK) else None
    home = tempfile.mkdtemp(prefix="rt-st-", dir=short_base)
    try:
        # ipc.state_dir/state_base 가 PYTMUX_HOME 아래 소켓 경로를 어떻게 만드는지 그대로
        # 재현: <home>/state/default.sock (server_only 과 동일 레이아웃).
        sock = os.path.join(home, "state", "default.sock")
        assert len(sock) < 104, f"AF_UNIX 경로 초과({len(sock)}): {sock}"
    finally:
        import shutil
        shutil.rmtree(home, ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────────
# 루프-생존 배터리 (blocking-on-loop 을 코드리뷰 산물이 아니라 런타임 단언으로)
# ─────────────────────────────────────────────────────────────────────────────
# 이 저장소는 blocking-on-loop 을 **네 번** 겪었다: claude-name-sync(S-3, 2026-07-10)·
# autorename _fg_command(P8)·mdir(LIV, 2026-07-16)·그리고 2026-07-17 검수에서 코어
# `_pane_cwd`(split/새탭마다 lsof 321ms) + ncd 재귀검색(1.44s×키스트로크, **릴레이라
# 상류까지 얼림**) + p4 describe(20s). 매번 **사람이 코드를 읽어야** 발견됐고, 고칠 땐
# 그 자리만 고쳐 형제가 남았다 — serverio 가 awaitable 을 await 하는 탈출구는 2026-07-16
# 부터 있었는데 mdir 만 채택했다. 아래 배터리는 그 패턴을 **실행으로** 잡는다: 훅의
# 실작업을 느리게 스텁하고 구동하면서 이벤트 루프가 멎는지 본다. 오프로드돼 있으면
# 작업이 400ms 여도 루프 gap 은 ~5ms, 인라인이면 gap≈400ms — 60배 차라 임계값이 둔감하다.

_SLOW = 0.4          # 스텁 작업 시간
_GAP_MAX = 0.15      # 허용 루프 정지(오프로드면 ~0.005s, 인라인이면 ~0.4s)


class _FakeSrvCwd:
    """훅이 cwd 추정에 쓰는 최소 서버(세션 읽기 부분만)."""
    def _resolve_start_cwd(self, sess, path):
        return tempfile.gettempdir()


async def test_loop_alive_ncd_find_offloaded():
    """[LOOP-1 회귀] ncd 재귀검색은 이벤트 루프를 막지 않는다.

    회귀 전: 훅이 dict 를 곧바로 반환해 BFS(최대 20000 디렉토리, 실측 1.44s/회)가
    루프에서 돌았다. 스피드서치는 **키스트로크마다** 요청하므로 'documents' 한 번
    타이핑에 누적 ~11초 전면 정지. 게다가 request_nc_find 는 `_REMOTE_RELAY_ACTIONS`
    라 하류 사용자의 타이핑이 **상류 서버 전체**를 얼렸다(신뢰경계를 넘는 DoS)."""
    import pytmuxlib.ncd.server as ncds
    from pytmuxlib import ncd as FEATURE

    orig = ncds.nc_find_msg
    ncds.nc_find_msg = lambda *a, **k: (time.sleep(_SLOW),
                                        {"t": "nc_found", "target": None,
                                         "chain": []})[1]
    try:
        gap = await harness.max_loop_gap(
            lambda: FEATURE.handle_server_request(
                _FakeSrvCwd(), None, "request_nc_find",
                {"query": "x", "root": tempfile.gettempdir()}))
        assert gap < _GAP_MAX, (
            f"ncd find 가 이벤트 루프를 {gap*1000:.0f}ms 막았다 — 훅이 executor 로 "
            f"오프로드하지 않고 루프에서 실행(LOOP-1 회귀)")
    finally:
        ncds.nc_find_msg = orig


async def test_loop_alive_ncd_list_offloaded():
    """[LOOP-1 회귀] ncd 목록(초기 진입·노드 펼치기)도 루프를 막지 않는다."""
    import pytmuxlib.ncd.server as ncds
    from pytmuxlib import ncd as FEATURE

    orig = ncds.nc_list_fs
    ncds.nc_list_fs = lambda *a, **k: (time.sleep(_SLOW),
                                       {"t": "nc_list", "root": "/", "path": None,
                                        "chain": []})[1]
    try:
        for msg in ({}, {"path": tempfile.gettempdir()}):
            gap = await harness.max_loop_gap(
                lambda m=msg: FEATURE.handle_server_request(
                    _FakeSrvCwd(), None, "request_nc_list", m))
            assert gap < _GAP_MAX, (
                f"ncd list{msg} 가 루프를 {gap*1000:.0f}ms 막았다(LOOP-1 회귀)")
    finally:
        ncds.nc_list_fs = orig


async def test_loop_alive_p4_hooks_offloaded():
    """[LOOP-2 회귀] p4 서브프로세스는 루프를 막지 않는다.

    회귀 전: describe 타임아웃이 20초라 느린/불통 P4PORT 하나면 **공격자 없이도**
    서버가 최대 20초 정지했다(list 는 8초×2)."""
    import importlib
    p4mod = importlib.import_module(
        "pytmuxlib.p4changes")
    p4srv = importlib.import_module(
        "pytmuxlib.p4changes.server")

    o_list, o_desc = p4srv.list_changes_msg, p4srv.describe_msg
    p4srv.list_changes_msg = lambda *a, **k: (time.sleep(_SLOW),
                                              {"t": "p4_changes", "rows": [],
                                               "err": None, "info": {}})[1]
    p4srv.describe_msg = lambda *a, **k: (time.sleep(_SLOW),
                                          {"t": "p4_describe", "change": "1",
                                           "text": "", "err": None})[1]
    try:
        for action, msg in (("request_p4_changes", {"count": 3}),
                            ("request_p4_describe", {"change": "1"})):
            gap = await harness.max_loop_gap(
                lambda a=action, m=msg: p4mod.handle_server_request(
                    _FakeSrvCwd(), None, a, m))
            assert gap < _GAP_MAX, (
                f"p4 {action} 가 루프를 {gap*1000:.0f}ms 막았다(LOOP-2 회귀)")
    finally:
        p4srv.list_changes_msg, p4srv.describe_msg = o_list, o_desc


async def test_loop_alive_mdir_offloaded():
    """[LIV-1/2 회귀, 2026-07-16] mdir fs I/O 는 루프를 막지 않는다(이미 고쳐진 것을
    배터리에 편입해 되돌아가지 못하게 못박는다)."""
    import pytmuxlib.mdir.server as mds
    from pytmuxlib import mdir as FEATURE

    orig = mds.mdir_list_fs
    mds.mdir_list_fs = lambda *a, **k: (time.sleep(_SLOW),
                                        {"t": "mdir_list", "path": "/",
                                         "entries": []})[1]
    try:
        gap = await harness.max_loop_gap(
            lambda: FEATURE.handle_server_request(
                _FakeSrvCwd(), None, "request_mdir_list",
                {"path": tempfile.gettempdir()}))
        assert gap < _GAP_MAX, f"mdir list 가 루프를 {gap*1000:.0f}ms 막았다(LIV 회귀)"
    finally:
        mds.mdir_list_fs = orig


async def test_loop_alive_pane_cwd_core_paths():
    """[blocking-on-loop 4회차 회귀] 코어의 cwd 추정(split/새탭/popup/respawn 이 쓰는
    `_pane_cwd`)이 루프를 막지 않는다.

    회귀 전: macOS 폴백이 `lsof` 서브프로세스(실측 중앙값 **321ms**, 상한 2s)였고
    호출부가 전부 sync `def` 라 await 오프로드가 구조적으로 불가했다 → 분할/새 탭
    한 번마다 전 클라 동결. 수정=플랫폼 빠른 경로(libproc/proc/PEB, ~1µs).

    같은 헬퍼를 빌려 쓰는 플러그인(name-sync)엔 S-3 회귀가 있었는데 코어엔 없었다 —
    그 비대칭이 이 결함을 반년 살려뒀다."""
    from pytmuxlib.model import Pane
    srv, task, ep = await server_only()
    try:
        class _Pty:
            pid = os.getpid()
        pane = Pane(-1, -1, 80, 24)
        pane.pty = _Pty()

        async def _drive():
            # 새 탭/분할 20번이 부르는 만큼 그대로 부른다(sync 경로라 루프 위에서 돈다).
            for _ in range(20):
                srv._pane_cwd(pane)

        gap = await harness.max_loop_gap(_drive)
        # 20회 합계가 임계 안. 회귀(lsof)면 20×321ms=6.4초.
        assert gap < _GAP_MAX, (
            f"_pane_cwd 20회가 루프를 {gap*1000:.0f}ms 막았다 — 서브프로세스 폴백 "
            f"회귀(blocking-on-loop 4회차)")
    finally:
        await teardown(srv, task, ep)


async def test_loop_alive_status_build_does_not_fork_per_frame():
    """[blocking-on-loop 5회차 회귀] status 메시지를 만드는 것이 패널마다 `ps` 를
    포크하지 않는다.

    회귀 전: `_status_msg` → `_switcher_panes`/`_pane_overview` 가 패널마다
    `_fg_command`(POSIX `ps` 서브프로세스, Windows 프로세스 트리 순회)를 **동기로**
    불렀다. status 는 스캔이 "바뀌었다"고 할 때마다 재전송되므로 Claude 가 도는
    패널에서는 사실상 매 프레임이다 — 실측 2초/2패널에서 `ps` 125회·**920ms**
    (루프 시간의 46%)였고 패널 수에 비례한다. 앞선 네 번과 달리 **코어의 가장 뜨거운
    경로**이고, 그 값은 다운스트림 원격 병합에만 쓰이는 표시용 이름이다.

    오라클이 둘인 이유: gap 만 보면 빠른 머신에서 60번의 짧은 포크가 임계값 아래로
    숨는다. **호출 횟수**가 캐시 제거를 직접 겨눈다(뮤테이션: serverio 의
    `_fg_command_cached` 를 `_fg_command` 로 되돌리면 0~2 회가 60 회가 된다).
    gap 쪽은 **절대 임계값이 아니라 대조 라운드와의 차분**이다 — 이유는 아래 주석
    (러너 속도가 그대로 실려 GHA windows 가 포크 0회에도 314·359ms 였다)."""
    srv, task, ep = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        srv.split_pane(sess, "h")
        panes = sess.active_window.panes()
        assert len(panes) >= 2, "스위처 하위행은 패널 2개 이상인 탭에만 붙는다"
        # 캐시를 실제 값으로 덥힌다 — 계약은 "패널 수명당 1회"이지 "0회"가 아니다.
        # **서버가 아는 패널 전부**를 덥힌다: `_status_msg` 는 이 탭만이 아니라 세션의
        # 모든 탭을 훑으므로, 안 덥힌 패널이 하나라도 있으면 `_fg_command_cached` 가
        # 그 패널에서만 동기 경로(`ts` 가 0 → 패널 수명당 1회 인라인)를 타 gap 이
        # 통째로 _SLOW 가 된다 — GHA windows 3.12 가 407ms(≈_SLOW)로 여기 걸렸다.
        # 캐시 계약을 재는 자리이지 "누가 패널을 더 만들었나"를 재는 자리가 아니다.
        for _s in srv.sessions.values():
            for _t in _s.tabs:
                for _p in _t.window.panes():
                    srv._fg_command_cached(_p)
        calls = []
        slow = True     # 아래 대조 라운드에서만 끈다(스텁의 나머지는 동일)
        srv._fg_command = lambda pane: (calls.append(1),
                                        slow and time.sleep(_SLOW), "zsh")[2]

        async def _build():
            # 30회 = 30Hz flush 루프의 1초치.
            for _ in range(30):
                srv._status_msg(sess, full=False, client=None)

        # gap 을 **절대 임계값**과 비교하면 이 테스트는 "status 30회가 얼마나 걸리나"를
        # 재게 된다 — `_build` 는 30회를 await 없이 도므로 fg 를 한 번도 안 불러도 그
        # 시간만큼 루프가 멎는다. 빠른 머신에선 <150ms 지만 GHA windows 러너에선
        # **포크가 0회여도** 314ms(3.13)·359ms(3.12)가 나왔다(호출 횟수 오라클은 통과 =
        # 캐시는 멀쩡했다). 값이 실행마다 비슷한 것이 단서다: 일시적 스톨이 아니라
        # 그 러너의 상시 속도다 → 재시도로는 안 갈린다.
        #
        # 그래서 재는 것을 **fg 기여분**으로 바꾼다: 같은 머신에서 스텁의 sleep 만
        # 뺀 대조 라운드를 돌려 차분을 본다. 머신 속도는 양쪽에 똑같이 실리므로
        # 상쇄되고, 인라인 포크는 1회만 있어도 차분을 _SLOW(400ms) 올린다(프레임마다면
        # 30×=12초). 남은 노이즈(한쪽 라운드에만 얹힌 스톨)는 재시도로 턴다.
        deltas = []
        for _round in range(3):
            before = len(calls)
            slow = False
            base = await harness.max_loop_gap(_build)     # 대조: fg 는 즉시 반환
            slow = True
            gap = await harness.max_loop_gap(_build)      # 측정: fg 1회당 _SLOW
            deltas.append(gap - base)
            assert len(calls) - before <= 2 * len(panes), (
                f"status 60회(대조 30 + 측정 30)가 fg 조회를 {len(calls) - before}회 "
                f"했다(패널 {len(panes)}개) — 프레임마다 포크하고 있다(캐시 미적용)")
            # 대조 라운드 자체의 상한은 넉넉하게 둔다 — 여긴 "머신이 얼마나 느린가"가
            # 아니라 "status 빌드가 **병적으로** 막는가"를 본다(GHA 최악이 30회에
            # 359ms ≈ 12ms/회였으니 1초는 3배 여유이고, 프레임마다 포크하면 12초다).
            assert base < 1.0, (
                f"fg 를 한 번도 안 부르는 대조 라운드가 루프를 {base*1000:.0f}ms "
                f"막았다 — status 빌드 경로에 새 동기 작업이 들어왔다")
            if deltas[-1] < _SLOW / 2:
                break
        assert deltas[-1] < _SLOW / 2, (
            f"status 빌드가 루프를 대조보다 {deltas[-1]*1000:.0f}ms 더 막았다 — fg "
            f"조회가 루프에서 돌고 있다(blocking-on-loop 5회차). 라운드별 차분(ms)="
            f"{[round(d*1000) for d in deltas]}")
    finally:
        await teardown(srv, task, ep)


async def test_loop_alive_token_sync_client_for():
    """[blocking-on-loop 6회차 회귀 · pytmux-838] 토큰 동기화 워커가 회차를 executor 로
    밀기 **전에** 루프 위에서 부르는 `_client_for`(와 `:claude-token-sync` 명령)가 TLS
    컨텍스트를 만들지 않는다.

    회귀 전: `_client_for` → `http_transport` 가 그 자리에서 `_ssl_context()`(인증서 저장소 +
    certifi 묶음 읽기 · Windows 실측 0.19초)를 불렀다. 프로세스당 한 번이지만 그 한 번이
    **서버 기동 직후 첫 동기화 회차**라, 시험 서버를 처음 띄운 시험의 루프 간극 오라클에
    얹혔다 — CI windows 3.11/3.12 「Security E2E」 의 `test_loop_alive_pane_cwd_core_paths`
    가 188~203ms 로 넘어진 원인이다(3.13 미만 Windows 의 15.6ms 루프 시계에서만 그 정지가
    잼 구간 안으로 들어왔다 · 3.13 은 QPC 라 비켜 갔다). 여기서는 시계와 무관하게 재려고
    인증서 읽기를 느리게 스텁하고 `_client_for` 만 돌린다."""
    from pytmuxlib.claude import tokensync

    d = tempfile.mkdtemp(prefix="pytmux-tsync-loop-")

    class _Srv:
        token_sync_url = "https://127.0.0.1:9"
        token_sync_accounts = ""
        token_sync_encrypt = True
        tokens_db_path = os.path.join(d, "claude-tokens.db")

        def _migrate_legacy_db(self, path):
            pass

    real = tokensync._ssl_context
    try:
        with harness.patched(tokensync, _ssl_context=lambda: (time.sleep(_SLOW), real())[1]):
            async def _drive():
                tokensync._client_for(_Srv())

            gap = await harness.max_loop_gap(_drive)
        assert gap < _GAP_MAX, (
            f"_client_for 가 루프를 {gap*1000:.0f}ms 막았다 — TLS 컨텍스트(인증서 읽기)를 "
            f"루프 위에서 만든다(blocking-on-loop 6회차 · pytmux-838)")
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


async def test_redteam_ptyhost_battery_finds_no_unauth_and_host_survives():
    """pty-host 는 **메인 서버와 다른 표면**이다(자기 프레임 포맷 `<len><kind>` · 자기
    인증 `{"op":"auth"}`) — 그래서 종전 배터리가 한 번도 안 던졌다(검수 2026-07-27g).

    무인가로 제어가 통하면 **남의 셸에 입력을 넣거나 출력을 훔칠 수 있다**(host 가 자식
    셸 I/O 를 들고 있다). 실제 분리 프로세스를 띄워 무인가·손상·post-auth 프레임을 던지고
    ①무인가 수용 0 ②host 생존을 단언한다. 실효는 뮤테이션으로 확인했다 — host 의 인증
    게이트를 끄면 `accepted_unexpected` 가 3 이 되고 unauth `shutdown` 으로 host 가
    실제로 죽는다(`alive_after=False`).

    라운드는 작게(2) 준다 — 이 회귀의 목적은 배터리 배선·분류이고, 대량 반복은 수동 CLI
    (`python scripts/redteam.py`)가 한다."""
    with fast_loopback_cap():      # 죽은/거절 엔드포인트를 대량 두드린다(위 주석)
        rep = await redteam.run_ptyhost_battery(rounds=2)
    if rep.get("skipped"):
        from run import skip
        skip("pty-host 기동/토큰 게시 불가: %s" % rep["skipped"])
    assert rep["sent"] >= 20, rep                    # 공격 12종 × 2라운드
    assert rep["accepted_unexpected"] == 0, rep      # 무인가 제어가 통하면 치명
    assert rep["dropped"] + rep["rejected"] >= rep["sent"] - rep["errors"], rep
    assert rep["authed_sent"] >= 10, rep             # post-auth 손상 op 도 던졌다
    assert rep["alive_after"] is True, rep           # 그래도 host 는 살아 있다
    # fd 누수: POSIX 는 `/proc/<pid>/fd` 라 연결 26개의 미반환(≈26)이 임계 16 을 넘어
    # 실제로 잡힌다. Windows 는 표본이 전 커널 핸들이라 고정 잡음(≈20)이 신호(≈26)와
    # 겹쳐 **이 규모에선 판별력이 없다** — 임계도 그 잡음을 덮게 잡혀 있다(_FD_SLACK
    # 주석). 그래서 Windows 의 누수 계약은 연결 1200개를 도는 CLI 배터리가 지킨다.
    if rep["fd_growth"] is not None:
        assert rep["fd_growth"] <= redteam._FD_SLACK, rep

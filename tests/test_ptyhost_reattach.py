"""host 모드 재시작 reattach 테스트(옵션 C P5a) — 서버 재시작을 가로질러 세션 유지.

핵심 시나리오: 서버 A 가 host 에 패널을 띄우고(살아있는 셸) resume 상태를 직렬화 →
서버 B(새 서버=재시작 후 이미지)가 **같은 host 에 재연결**해 resume 를 복원하면, host 가
살려 둔 같은 원격 PTY 에 host_pane_id 로 재바인딩되어 셸이 계속 살아 동작한다. 이게
Windows 세션유지 재시작의 본질(POSIX execv 대신 host 상주 + 재연결). POSIX 검증 / Win 스킵."""
import asyncio
import os
import shutil
import tempfile

import harness
from harness import server_only, teardown, wait_for
from pytmuxlib import ptyhost, pty_backend
from pytmuxlib.ptyhostclient import PtyHostClient


async def _inproc_host():
    d = tempfile.mkdtemp(prefix="pytmux-reattach-")
    endpoint = os.path.join(d, "host.sock")
    host = ptyhost.PtyHost()
    htask = asyncio.ensure_future(host.serve(endpoint))
    await wait_for(lambda: os.path.exists(endpoint), timeout=3.0, step=0.01)
    return host, htask, endpoint, d


async def _stop_host(host, htask, d, *clients):
    for c in clients:
        await c.close()
    if host._server is not None:
        host._server.close()
    htask.cancel()
    try:
        await htask
    except (asyncio.CancelledError, Exception):
        pass
    for pid in list(host.panes):
        host._close_pane(pid)
    shutil.rmtree(d, ignore_errors=True)


async def _pane_has(pane, needle: str, timeout=4.0):
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if needle in harness.pane_text(pane):
            return True
        await asyncio.sleep(0.03)
    return needle in harness.pane_text(pane)


async def test_host_resume_reattach_keeps_session():
    if pty_backend.IS_WINDOWS:
        return
    host, htask, endpoint, d = await _inproc_host()
    srvA, taskA, sockA = await server_only()
    srvB, taskB, sockB = await server_only()
    clientA = PtyHostClient(srvA.loop)
    clientB = PtyHostClient(srvB.loop)
    state_path = tempfile.mktemp(suffix=".resume.json")
    try:
        # ── 서버 A: host 모드로 패널 생성(장수명 cat 셸), resume 상태 직렬화 ──
        await clientA.connect(endpoint)
        srvA._pty_host = clientA
        sessA = srvA.ensure_default_session(80, 24)
        paneA = sessA.active_window.active_pane
        hpid = paneA.host_pane_id
        assert hpid is not None
        paneA.pty.write(b"echo BEFORE_RESTART_55\n")
        assert await _pane_has(paneA, "BEFORE_RESTART_55"), harness.pane_text(paneA)
        assert srvA.save_resume_state(state_path), "resume 직렬화 실패"
        # 서버 A 종료(셸은 host 가 계속 소유 — 끊겨도 죽지 않음).
        await clientA.close()
        srvA.sessions.clear()

        # ── 서버 B(=재시작 후 새 이미지): 같은 host 재연결 + resume 복원 ──
        await clientB.connect(endpoint)
        srvB._pty_host = clientB
        panes = await clientB.list_panes()
        srvB._host_resume_alive = {p["pane"] for p in panes if p["alive"]}
        assert hpid in srvB._host_resume_alive, "host 가 패널을 못 살림"
        # reattach 후엔 'spawned' 프레임이 다시 오지 않으므로 list_reply 가 실제 셸
        # pid 를 재구성해야 한다 — 안 그러면 pane.pty.pid=-1 이라 _pane_cwd(ncd·
        # default-path=current)가 재시작 후 기존 패널에서 cwd 를 못 찾는다.
        shell_pid = clientB.pid(hpid)
        assert shell_pid > 0, f"reattach 후 셸 pid 미복구: {shell_pid}"
        ok = srvB.restore_resume_state(state_path)
        assert ok, "resume 복원 실패"
        # 복원된 패널이 같은 host_pane_id 로 재바인딩됐는지.
        paneB = next(iter(srvB.sessions.values())).active_window.active_pane
        assert paneB.host_pane_id == hpid, (paneB.host_pane_id, hpid)
        assert type(paneB.pty).__name__ == "_RemotePtyProcess"
        # 재바인딩된 프록시가 재구성된 실제 셸 pid 를 돌려주고, host 모드(child_pid=-1)
        # 에서도 그 pid 로 셸 cwd 를 구할 수 있다(POSIX /proc).
        assert paneB.pty.pid == shell_pid
        assert srvB._pane_cwd(paneB) is not None
        # ★살아 있는 같은 셸이 계속 동작 — 재시작 후 새 입력이 먹는다.
        paneB.pty.write(b"echo AFTER_RESTART_66\n")
        assert await _pane_has(paneB, "AFTER_RESTART_66"), harness.pane_text(paneB)
        # _pane_seq 가 reattach id 위로 보정돼 새 spawn 이 충돌하지 않는다.
        assert srvB._pane_seq >= hpid
        new_pane = srvB.spawn_pane(80, 24)
        assert new_pane.host_pane_id != hpid
    finally:
        try:
            os.unlink(state_path)
        except OSError:
            pass
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)
        await _stop_host(host, htask, d, clientA, clientB)


class _StubHost:
    """host 클라 대역 — make_pane 은 가짜 프록시, close_pane 호출을 적는다."""

    def __init__(self):
        self.closed = []

    def make_pane(self, hpid, cols, rows):
        class _Proc:
            pid = -1

            def close(_self):
                self.closed.append(hpid)

            def stop_reader(_self):
                pass

            def set_winsize(_self, rows, cols):
                pass

            def write(_self, data):
                pass
        return _Proc()

    def close_pane(self, hpid):
        self.closed.append(hpid)


def _resume_state(tabs):
    """tabs = [(이름, 루트 spec)] → resume 상태 dict(version 1)."""
    from pytmuxlib.model import Pane

    def leaf(hpid):
        p = Pane(-1, -1, 80, 24)
        p.host_pane_id = hpid
        return {"type": "pane", "pane": p.export_state()}

    def build(spec):
        if isinstance(spec, int):
            return leaf(spec)
        orient, a, b = spec
        return {"type": "split", "orient": orient, "ratio": 0.37,
                "a": build(a), "b": build(b)}
    return {"version": 1, "sessions": [{"name": "0", "tabs": [
        {"index": i, "name": name, "window": {"root": build(root), "active_pid": None}}
        for i, (name, root) in enumerate(tabs)]}]}


async def test_host_resume_collapses_dead_leaf_keeps_tab():
    """pytmux-663: 분할의 리프 하나가 host 생존 목록에 없으면 그 리프만 접는다.

    종전에는 리프 하나의 실패가 예외로 올라가 **탭 전체**가 버려졌고, 이미 재바인딩한
    형제의 close() 가 host 의 실제 패널까지 닫았다(2 tabs·3 panes → 1 tab·1 pane)."""
    import json
    srv, task, sock = await server_only()
    state_path = tempfile.mktemp(suffix=".resume.json")
    try:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(_resume_state([("split", ("tb", 1, 2)), ("single", 3)]), f)
        stub = _StubHost()
        srv._pty_host = stub
        srv._attach_reader = lambda pane: None          # 가짜 프록시라 리더는 안 단다
        srv._host_resume_alive = {1, 3}                 # 2 만 갭 중에 죽었다
        assert srv.restore_resume_state(state_path)
        tabs = next(iter(srv.sessions.values())).tabs
        assert [t.name for t in tabs] == ["split", "single"], [t.name for t in tabs]
        assert [[p.host_pane_id for p in t.window.panes()] for t in tabs] == [[1], [3]]
        assert stub.closed == [], f"살아 있는 형제를 닫았다: {stub.closed}"

        # 대조군: 셋 다 살아 있으면 분할이 그대로 돌아온다.
        srv.sessions.clear()
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(_resume_state([("split", ("tb", 1, 2)), ("single", 3)]), f)
        srv._host_resume_alive = {1, 2, 3}
        assert srv.restore_resume_state(state_path)
        tabs = next(iter(srv.sessions.values())).tabs
        root = tabs[0].window.root
        assert (root.orient, root.ratio) == ("tb", 0.37)
        got = [sorted(p.host_pane_id for p in t.window.panes()) for t in tabs]
        assert got == [[1, 2], [3]], got
        assert (root.a.host_pane_id, root.b.host_pane_id) == (1, 2)
    finally:
        srv._pty_host = None
        srv.sessions.clear()
        try:
            os.unlink(state_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


async def test_resume_gate_holds_hello_until_restore_done():
    """pytmux-663: resume 기동에서 복원 전에 온 연결은 게이트에서 기다린다.

    게이트가 없으면 자동 재접속 클라의 hello 가 기본 세션을 먼저 만들어
    `not self.sessions` 로 resume 이 통째로 건너뛰어진다."""
    srv, task, sock = await server_only()
    try:
        gate = srv._resume_gate = asyncio.Event()
        from pytmuxlib import ipc
        reader, writer = await ipc.open_connection(sock)
        from pytmuxlib.protocol import read_msg, write_msg
        await write_msg(writer, {"t": "list", "token": srv.auth_token})
        reply = asyncio.ensure_future(read_msg(reader))
        done, _ = await asyncio.wait({reply}, timeout=0.3)
        assert not done, "게이트가 닫혀 있는데 요청이 처리됐다"
        srv._open_resume_gate()
        msg = await asyncio.wait_for(reply, 5)
        assert msg["t"] == "list", msg
        assert gate.is_set()
        writer.close()
    finally:
        srv._resume_gate = None
        await teardown(srv, task, sock)


# ── 콜드 기동의 host 연결 창(2026-12-09 · test_blackbox_restart 플레이크의 원인) ──────────
# 서버는 listen 을 연 **뒤에** pty-host 에 붙는다(`ensure_connected` · 실측 70~80ms). 그 창에
# 온 attach 가 기본 세션을 만들면 `spawn_pane` 이 `_pty_host is None` 을 보고 첫 패널을
# in-process 로 띄웠고, 그 서버는 곧 host 에 붙어 재시작을 host 경로로 했다 — host_pane_id 가
# 없는 그 패널은 후속 서버가 못 붙어 셸이 죽었다(사용자는 새 셸 하나를 받는다).
# 아래 시험은 host 연결을 «대역이 풀어 줄 때까지» 멈춰 그 창을 결정적으로 연다.

class _UnwiredHost(PtyHostClient):
    """소켓 없는 host 대역 — 서버가 보낸 spawn 을 세기만 한다(셸은 안 뜬다)."""

    def __init__(self, loop):
        super().__init__(loop)
        self.spawned = []

    def spawn(self, pane_id, argv, cols, rows, cwd=None, env=None):
        self.spawned.append(int(pane_id))

    async def list_panes(self):
        return []


async def _cold_boot_with_a_slow_host():
    """host 연결이 `release` 될 때까지 멈춘 콜드 기동 서버. (srv, task, sock, release, box)."""
    from pytmuxlib import ptyhostmgr
    release = asyncio.Event()
    box = {}

    async def slow_connect(loop, sock_path):
        await release.wait()
        box["host"] = _UnwiredHost(loop)
        return box["host"]

    with harness.patched(ptyhostmgr, host_enabled=lambda: True,
                         ensure_connected=slow_connect):
        srv, task, sock = await server_only()
    return srv, task, sock, release, box


async def _send_first(sock, frame):
    from pytmuxlib import ipc
    from pytmuxlib.protocol import write_msg
    reader, writer = await ipc.open_connection(sock)
    await write_msg(writer, frame)
    return reader, writer


def _hello(srv):
    from pytmuxlib.protocol import PROTO_VERSION
    return {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
            "token": srv.auth_token}


def _held_at_host_gate(srv) -> bool:
    gate = getattr(srv, "_host_gate", None)
    return gate is not None and bool(getattr(gate, "_waiters", None))


def _all_panes(srv):
    return [p for s in srv.sessions.values() for t in s.tabs for p in t.window.panes()]


async def test_cold_boot_attach_waits_for_the_host_and_spawns_there():
    """host 연결 창에 온 attach 는 연결이 끝날 때까지 기다리고, 첫 패널은 host 에 뜬다.

    되돌리면: 게이트가 없으면 hello 가 곧장 세션(in-process 패널)을 만든다 → 첫 단언.
    게이트를 여는 호출(`_open_host_gate`)이 빠지면 상한(여기서는 30초)까지 안 풀린다 → 둘째."""
    from pytmuxlib import serverio
    with harness.patched(serverio, HOST_GATE_TIMEOUT=30.0):
        srv, task, sock, release, box = await _cold_boot_with_a_slow_host()
        writer = None
        try:
            assert srv._pty_host is None          # 아직 host 에 붙는 중이다
            _reader, writer = await _send_first(sock, _hello(srv))
            # 서버가 그 hello 를 붙잡았거나(고친 뒤) 이미 세션을 만들었거나(결함) — 둘 중 하나까지.
            assert await wait_for(lambda: srv.sessions or _held_at_host_gate(srv),
                                  timeout=10.0), "서버가 hello 를 읽지 않았다"
            assert not srv.sessions, (
                "host 연결 창에 온 attach 가 세션을 만들었다 — 첫 패널이 in-process 다: "
                f"{[type(p.pty).__name__ for p in _all_panes(srv)]}")
            release.set()
            assert await wait_for(lambda: srv.sessions, timeout=10.0), \
                "host 가 붙은 뒤에도 붙잡힌 attach 가 풀리지 않았다"
            panes = _all_panes(srv)
            assert panes and all(p.host_pane_id is not None for p in panes), \
                [(p.host_pane_id, type(p.pty).__name__) for p in panes]
            assert box["host"].spawned == [p.host_pane_id for p in panes], box["host"].spawned
        finally:
            release.set()
            if writer is not None:
                writer.close()
            await teardown(srv, task, sock)


async def test_cold_boot_list_is_not_held_by_the_host_gate():
    """`list`(start-server·attach 의 인증 폴)은 host 를 기다리지 않는다 — attach 기동 예산.

    되돌리면(게이트가 모든 요청을 붙잡으면): 상한 30초 동안 답이 없다 → 5초 시한에 걸린다."""
    from pytmuxlib import serverio
    from pytmuxlib.protocol import read_msg
    with harness.patched(serverio, HOST_GATE_TIMEOUT=30.0):
        srv, task, sock, release, _box = await _cold_boot_with_a_slow_host()
        writer = None
        try:
            reader, writer = await _send_first(sock, {"t": "list", "token": srv.auth_token})
            msg = await asyncio.wait_for(read_msg(reader), 5)
            assert msg and msg.get("t") == "list", msg
            assert srv._pty_host is None          # 그동안 host 연결은 여전히 멈춰 있었다
        finally:
            if writer is not None:
                writer.close()
            await teardown(srv, task, sock)


async def test_cold_boot_attach_falls_back_after_the_host_gate_limit():
    """host 가 상한 안에 안 붙으면 종전처럼 in-process 로 간다(attach 가 매달리지 않는다).

    그 사실은 진단 줄(`host_gate_timeout` · 트레이스백 없음)로 남는다."""
    from pytmuxlib import ipc, serverio
    # 상한 자체가 입력이다(시간이 지나야 일어나는 일) — 폴링으로 바꿀 대기가 아니다.
    with harness.patched(serverio, HOST_GATE_TIMEOUT=0.2):
        srv, task, sock, _release, _box = await _cold_boot_with_a_slow_host()
        writer = None
        try:
            _reader, writer = await _send_first(sock, _hello(srv))
            assert await wait_for(lambda: srv.sessions, timeout=10.0), \
                "상한이 지나도 attach 가 풀리지 않았다"
            assert all(p.host_pane_id is None for p in _all_panes(srv))
            with open(ipc.state_base(sock) + ".error.log", encoding="utf-8") as f:
                text = f.read()
            assert "[host_gate_timeout]" in text and "Traceback" not in text, text
        finally:
            if writer is not None:
                writer.close()
            await teardown(srv, task, sock)


async def test_host_resume_skips_dead_pane():
    """갭 중 죽은(host 가 안 들고 있는) 패널은 복원에서 건너뛴다(_host_resume_alive 부재)."""
    if pty_backend.IS_WINDOWS:
        return
    host, htask, endpoint, d = await _inproc_host()
    srvA, taskA, sockA = await server_only()
    srvB, taskB, sockB = await server_only()
    clientA = PtyHostClient(srvA.loop)
    clientB = PtyHostClient(srvB.loop)
    state_path = tempfile.mktemp(suffix=".resume.json")
    try:
        await clientA.connect(endpoint)
        srvA._pty_host = clientA
        sessA = srvA.ensure_default_session(80, 24)
        paneA = sessA.active_window.active_pane
        assert srvA.save_resume_state(state_path)
        await clientA.close()
        srvA.sessions.clear()

        await clientB.connect(endpoint)
        srvB._pty_host = clientB
        srvB._host_resume_alive = set()        # host 가 아무 패널도 안 살림(전부 죽음)
        srvB.restore_resume_state(state_path)
        # 생존 패널이 없으니 세션 복원이 비어야 한다(죽은 노드 스킵 → 빈 탭 제외).
        assert not srvB.sessions, "죽은 패널이 복원됨"
    finally:
        try:
            os.unlink(state_path)
        except OSError:
            pass
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)
        await _stop_host(host, htask, d, clientA, clientB)


async def test_server_conpty_pool_follows_local_spawn():
    from unittest.mock import patch
    from pytmuxlib import conpty, ptyhostmgr
    from pytmuxlib.server import Server

    for mode in ("host", "disabled", "failed"):
        async def connect(loop, sock):
            return _UnwiredHost(loop) if mode == "host" else None

        with patch.object(pty_backend, "IS_WINDOWS", True), \
                patch.object(Server, "_prewarm_session", True, create=True), \
                patch.object(Server, "ensure_default_session") as ready, \
                patch.object(Server, "_start_local_spawn") as local, \
                patch.object(ptyhostmgr, "host_enabled", return_value=mode != "disabled"), \
                patch.object(ptyhostmgr, "ensure_connected", connect), \
                patch.object(conpty, "enable_pool") as enable:
            srv, task, sock = await server_only(tcp=True)
            try:
                assert await wait_for(lambda: ready.called, timeout=8)
                assert enable.call_count == (0 if mode == "host" else 1), mode
                if mode == "host":
                    assert srv._pty_host is not None
                    srv._on_host_lost()
                    assert srv._pty_host is None
                srv._start_local_spawn(None, "first", None)
                srv._start_local_spawn(None, "next", None)
                assert local.call_count == 2
                enable.assert_called_once()
            finally:
                await teardown(srv, task, sock, allow_errors=mode == "failed")

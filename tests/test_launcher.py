"""런처 단위 테스트 — 중첩 실행 거부 등(서버/클라 기동 불필요)."""
import os
import tempfile

import harness  # 경로 설정 + harness.patched
from pytmuxlib import launcher, sshwrap
from pytmuxlib.launcher import NEST_MARKER, main, nesting_blocked


async def test_nesting_blocked_helper():
    # liveness 게이트: 마커 *존재* 만으로 거부하지 않는다. $PYTMUX 는 소켓이 실제로
    # 살아 있을 때만, $LC_PYTMUX 는 SSH 세션일 때만 권위를 가진다(잔재 마커 오탐 방지).
    old = os.environ.get("PYTMUX")
    old_m = os.environ.get(NEST_MARKER)
    old_sc = os.environ.get("SSH_CONNECTION")
    old_st = os.environ.get("SSH_TTY")
    real_probe = launcher.ipc.probe
    try:
        for k in ("PYTMUX", NEST_MARKER, "SSH_CONNECTION", "SSH_TTY"):
            os.environ.pop(k, None)

        # $PYTMUX 가 살아있는 소켓을 가리키면 → 로컬 중첩 거부.
        launcher.ipc.probe = lambda *a, **k: True
        os.environ["PYTMUX"] = "/tmp/some.sock"
        assert nesting_blocked() is True, "살아있는 로컬 패널 → 중첩 거부"

        # 같은 $PYTMUX 라도 소켓이 죽었으면 → 잔재이므로 거부 안 함(오탐 수정).
        launcher.ipc.probe = lambda *a, **k: False
        assert nesting_blocked() is False, "죽은 소켓 잔재 → 정상 실행"

        os.environ.pop("PYTMUX", None)
        assert nesting_blocked() is False, "패널 밖 → 정상"

        # $LC_PYTMUX 단독: 비-ssh 로컬 셸이면 잔재 → 무시, ssh 세션이면 원격 중첩 거부.
        os.environ[NEST_MARKER] = "1"
        assert nesting_blocked() is False, "비-ssh 로컬 잔재 표식 → 정상 실행"
        os.environ["SSH_CONNECTION"] = "1.2.3.4 5 6.7.8.9 22"
        assert nesting_blocked() is True, "ssh 세션의 원격 표식 → 중첩 거부"
    finally:
        launcher.ipc.probe = real_probe
        for k, v in (("PYTMUX", old), (NEST_MARKER, old_m),
                     ("SSH_CONNECTION", old_sc), ("SSH_TTY", old_st)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def test_sshwrap_marker_and_path():
    """sshwrap.panel_env: 표식 env + ssh 래퍼 PATH 앞단 주입. 래퍼는 SendEnv 전파."""
    if os.name == "nt":
        return  # POSIX 전용
    state = tempfile.mkdtemp(prefix="pytmux-sshwrap-")
    env = {"PATH": "/usr/bin:/bin"}
    out = sshwrap.panel_env(env, state)
    assert out[sshwrap.NEST_MARKER] == "1", "표식 env 주입"
    assert out is env
    wd = os.path.join(state, "sshwrap")
    assert out["PATH"].startswith(wd + os.pathsep), "래퍼 디렉터리가 PATH 앞단"
    # ssh/autossh 래퍼가 실행 가능하게 생성되고 SendEnv 표식을 끼운다.
    for name in ("ssh", "autossh"):
        p = os.path.join(wd, name)
        assert os.access(p, os.X_OK), f"{name} 래퍼 실행권한"
        body = open(p).read()
        assert f"SendEnv={sshwrap.NEST_MARKER}" in body, "SendEnv 표식 전파"
        # NESTED_ATTACH §4 NEST_DEST: argv b64 를 DCS 로 발신(목적지 기록) —
        # /dev/tty 한정(파이프/리다이렉트 오염 금지), 부재 시 조용히 생략.
        assert "pytmux-ssh;" in body, "NEST_DEST DCS 발신"
        assert "/dev/tty" in body, "DEST 는 /dev/tty 로만"
        assert "base64" in body and "tr -d" in body, "argv b64(개행 제거) 인코딩"
    # 표식 이름은 launcher 와 일치해야 한다(로컬·원격 공통 판정).
    assert sshwrap.NEST_MARKER == NEST_MARKER


async def test_parse_dest_extracts_ssh_destination():
    """NESTED_ATTACH §4: parse_dest 가 ssh argv 에서 목적지(첫 비옵션 인자)를
    사용자가 친 그대로 추출 — 값 옵션 분리/결합형 스킵, `--`, autossh -M, 도메인
    계정 백슬래시 보존, 원격 명령 미포함. 실패는 ""(자동 승격만 비활성)."""
    pd = sshwrap.parse_dest
    assert pd(["ssh", "office1"]) == "office1"
    assert pd(["ssh", "-p", "2222", "-o", "X=y", "user@host", "echo", "hi"]) \
        == "user@host", "분리형 값 옵션 스킵 + 원격 명령 미포함"
    assert pd(["ssh", "-p2222", "-oStrictHostKeyChecking=no", "host"]) == "host", \
        "결합형 값 옵션 스킵"
    assert pd(["ssh", "-J", "jump1,jump2", "-l", "user", "host"]) == "host"
    assert pd(["ssh", "-4A", "host"]) == "host", "묶음 무값 플래그"
    assert pd(["ssh", "-At", "-i", "/k", "h"]) == "h"
    assert pd(["autossh", "-M", "20000", "host"]) == "host", "autossh -M 은 값 옵션"
    assert pd(["ssh", "-M", "host"]) == "host", "ssh -M 은 무값(master 모드)"
    assert pd(["ssh", "--", "-odd"]) == "-odd", "-- 뒤는 무조건 목적지"
    assert pd(["ssh", "NATGAMES\\woojinkim@office1"]) \
        == "NATGAMES\\woojinkim@office1", "도메인 백슬래시 보존"
    assert pd(["ssh"]) == "" and pd([]) == "" and pd(["ssh", "-p", "22"]) == ""


async def test_request_nest_promotion_inband():
    """NESTED_ATTACH §4: 승격 요청이 NEST_ATTACH_REQ(user@host b64)를 단말에 쓰고
    ① NEST_ACK 수신 → True ② 무관 출력만 → 타임아웃 False ③ 무응답 → False.
    무응답 폴백 = 현행 거부 메시지(열화 없음)."""
    if os.name == "nt":
        return  # POSIX 전용(함수 자체가 nt 에서 False)
    import asyncio
    import base64
    import pty
    from pytmuxlib.launcher import request_nest_promotion

    async def attempt(reply, timeout=1.0):
        m, s = pty.openpty()
        try:
            fut = asyncio.create_task(asyncio.to_thread(
                request_nest_promotion, timeout, s, s))
            req = await asyncio.wait_for(asyncio.to_thread(os.read, m, 512), 5)
            assert sshwrap.NEST_REQ_PRE in req, ("승격 요청 DCS", req)
            payload = req.split(sshwrap.NEST_REQ_PRE, 1)[1].split(b"\x1b")[0]
            assert b"@" in base64.b64decode(payload), "self-report=user@hostname"
            if reply is not None:
                os.write(m, reply)
            return await asyncio.wait_for(fut, 5)
        finally:
            os.close(m)
            os.close(s)

    assert await attempt(sshwrap.NEST_ACK) is True, "ack → 위임 성공"
    assert await attempt(b"plain noise\r\n", timeout=0.2) is False, \
        "무관 출력 → 타임아웃 폴백"
    assert await attempt(None, timeout=0.15) is False, "무응답 → 폴백"


async def test_sshwrap_windows_has_no_cmd_wrapper():
    """pytmux-34 #8: Windows 는 `.cmd` 래퍼를 깔지 않는다(표식 env 만).

    `.cmd` 는 cmd.exe 가 `%*` 를 다시 토큰화해 인자 안의 `&`·`|`·`%VAR%` 가 **로컬에서**
    실행됐다(BatBadBut 부류 — PowerShell 패널의 `ssh h 'a|b'` 가 로컬 파이프). 옛 래퍼가
    남아 있으면 떠 있는 패널의 PATH 가 그것을 계속 잡으므로 지워야 한다."""
    state = tempfile.mkdtemp(prefix="pytmux-sshwrap-")
    wd = os.path.join(state, "sshwrap")
    os.makedirs(wd)
    stale = os.path.join(wd, "ssh.cmd")
    with open(stale, "w", encoding="utf-8") as f:
        f.write('@echo off\r\n"%_real%" -o SendEnv=LC_PYTMUX %*\r\n')
    saved = sshwrap.IS_WINDOWS
    try:
        sshwrap.IS_WINDOWS = True         # 분기만 재는 것이라 OS 와 무관하게 돈다
        env = {"PATH": r"C:\Windows\System32"}
        out = sshwrap.panel_env(env, state)
    finally:
        sshwrap.IS_WINDOWS = saved
    assert out[sshwrap.NEST_MARKER] == "1", "표식 env 주입"
    assert out["PATH"] == r"C:\Windows\System32", "Windows 에 래퍼 디렉터리를 PATH 앞단에 깔았다"
    assert not os.path.exists(stale), "옛 ssh.cmd 래퍼가 남아 떠 있는 패널이 계속 잡는다"
    assert not hasattr(sshwrap, "_WRAPPER_CMD"), "배치 래퍼 본문이 되살아났다"
    assert sshwrap.NEST_MARKER == NEST_MARKER


async def test_host_terminal_probe_inband_detection():
    """§1.7 in-band 중첩 감지: 단말에 XTVERSION 을 질의해 ① pytmux 응답이면 True,
    ② 타 단말의 완결 DCS 응답이면 조기 False, ③ 무응답이면 타임아웃 False.
    env 마커가 전파되지 않는 원격 경로의 중첩(→ 재접속 루프)을 전송 무관 차단."""
    if os.name == "nt":
        return  # POSIX 전용(프로브 자체가 nt 에서 False)
    import asyncio
    import pty
    from pytmuxlib.launcher import host_terminal_is_pytmux
    from pytmuxlib.serverpty import NEST_QUERY, NEST_REPLY

    async def probe(reply, timeout=1.0):
        m, s = pty.openpty()
        try:
            fut = asyncio.create_task(asyncio.to_thread(
                host_terminal_is_pytmux, timeout, s, s))
            q = await asyncio.wait_for(asyncio.to_thread(os.read, m, 64), 5)
            assert NEST_QUERY in q, ("프로브가 XTVERSION 질의를 쓴다", q)
            if reply is not None:
                os.write(m, reply)
            return await asyncio.wait_for(fut, 5)
        finally:
            os.close(m)
            os.close(s)

    assert await probe(NEST_REPLY) is True, "pytmux 응답 → 중첩"
    assert await probe(b"\x1bP>|iTerm2 3.5.0\x1b\\") is False, \
        "타 단말 완결 응답 → 조기 비중첩"
    assert await probe(None, timeout=0.15) is False, "무응답 → 타임아웃 비중첩"


async def test_stdio_proxy_token_and_frame_roundtrip():
    """§1.7 페더레이션 Stage 1·3: `pytmux stdio-proxy` 가 ① 서버 인증 토큰을
    `TOKEN <hex>` 첫 줄로 알리고 ② stdio↔서버소켓을 스플라이스해 와이어 프레임
    (list 요청→sessions 응답)이 무손상 왕복한다 — `ssh -T` exec 채널 전송 모델.
    스레드 스플라이스라 **POSIX·Windows 공통**(Windows 원격 = office 박스, 사용자
    보고 2026-06-12). Windows 는 TCP 루프백+포트파일(ipc.control_socket) 경로."""
    import asyncio
    import json
    import sys
    from harness import server_only, teardown
    from pytmuxlib import protocol
    srv, task, sock = await server_only()
    p = None
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = await asyncio.create_subprocess_exec(
            sys.executable, os.path.join(root, "pytmux.py"),
            "--socket", sock, "stdio-proxy",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        line = await asyncio.wait_for(p.stdout.readline(), 10)
        assert line.startswith(b"TOKEN "), line
        tok = line.split(b" ", 1)[1].strip().decode()
        frame = {"proto": protocol.PROTO_VERSION, "t": "list"}
        if tok:
            frame["token"] = tok
        payload = json.dumps(frame).encode()
        p.stdin.write(len(payload).to_bytes(4, "big") + payload)
        await p.stdin.drain()
        hdr = await asyncio.wait_for(p.stdout.readexactly(4), 10)
        body = await asyncio.wait_for(
            p.stdout.readexactly(int.from_bytes(hdr, "big")), 10)
        assert "sessions" in json.loads(body), body
        p.stdin.close()                      # 로컬 측 종료 → 프록시 정리
        await asyncio.wait_for(p.wait(), 10)
    finally:
        if p is not None and p.returncode is None:
            p.kill()
        await teardown(srv, task, sock)


async def test_stdio_proxy_autostarts_when_no_server():
    """원격 서버 부재 시 stdio-proxy 가 분리 서버를 **자동 기동**한다(reliability):
    원격 재부팅 후·최초 접속에 attach 가 즉시 실패하던 가장 흔한 케이스를 없앤다.
    spawn_detached 호출만 확인하고 wait_server_authed 를 False 로 두어 splice 전에
    return(실서버/실소켓 불필요한 단위 테스트)."""
    import pytmuxlib.launcher as L
    calls = []
    real_probe, real_spawn = L.ipc.probe, L.proc.spawn_detached
    real_argv, real_wait = L.proc.server_argv, L.wait_server_authed
    old_env = os.environ.pop("PYTMUX_NO_REMOTE_AUTOSTART", None)
    try:
        L.ipc.probe = lambda *a, **k: False           # 원격에 서버 없음
        L.proc.server_argv = lambda sp: ["argv", sp]
        L.proc.spawn_detached = lambda argv, **kw: calls.append(argv)
        L.wait_server_authed = lambda *a, **k: False  # 인증 대기 실패 → splice 전 return 1
        assert L.run_stdio_proxy("/tmp/nope.sock") == 1
        assert calls == [["argv", "/tmp/nope.sock"]], calls   # 자동 기동을 시도함
    finally:
        L.ipc.probe, L.proc.spawn_detached = real_probe, real_spawn
        L.proc.server_argv, L.wait_server_authed = real_argv, real_wait
        if old_env is not None:
            os.environ["PYTMUX_NO_REMOTE_AUTOSTART"] = old_env


async def test_stdio_proxy_autostart_optout_env():
    """PYTMUX_NO_REMOTE_AUTOSTART=1 이면 종전대로 자동 기동 없이 1 로 실패(탈출구)."""
    import pytmuxlib.launcher as L
    calls = []
    real_probe, real_spawn = L.ipc.probe, L.proc.spawn_detached
    try:
        L.ipc.probe = lambda *a, **k: False
        L.proc.spawn_detached = lambda argv, **kw: calls.append(argv)
        os.environ["PYTMUX_NO_REMOTE_AUTOSTART"] = "1"
        assert L.run_stdio_proxy("/tmp/nope.sock") == 1
        assert calls == [], "opt-out 시 자동 기동 안 함"
    finally:
        L.ipc.probe, L.proc.spawn_detached = real_probe, real_spawn
        os.environ.pop("PYTMUX_NO_REMOTE_AUTOSTART", None)


async def test_server_auth_ok_detects_tokenless_zombie():
    """server_auth_ok: 정상 서버(토큰 게시됨)는 True, 토큰 파일이 사라진 좀비는
    False. probe 는 둘 다 True 라 구분 못 한다 — 옛 서버가 default 소켓을 붙든 채
    /tmp 토큰만 정리돼 attach 가 auth_failed 로 화면만 깜빡이던 회귀(2026-06-16).
    control_request 는 동기 블로킹이라 in-loop 서버와 데드락하지 않게 to_thread."""
    import asyncio
    from harness import server_only, teardown
    from pytmuxlib import ipc
    from pytmuxlib.launcher import server_auth_ok
    srv, task, sock = await server_only()
    try:
        assert ipc.probe(sock) is True, "정상 서버는 connectable"
        assert await asyncio.to_thread(server_auth_ok, sock) is True, \
            "토큰 정상 → auth 통과"
        # 좀비 재현: 서버는 그대로 listen 중이나 토큰 파일만 사라짐 → 클라가 읽을
        # 토큰이 없어 서버가 auth_failed 로 거절(서버 auth_token 은 살아 있음).
        os.unlink(ipc.token_path(sock))
        assert ipc.probe(sock) is True, "토큰 없어도 여전히 connectable(좀비)"
        assert await asyncio.to_thread(server_auth_ok, sock) is False, \
            "토큰 분실 → auth_failed → 좀비로 판정"
    finally:
        await teardown(srv, task, sock)


class _AttachTripwire(AssertionError):
    """중첩 가드를 지나 attach 경로(서버 확인·기동)에 닿았다 — 가드 회귀."""


def _nested_attach_attempt(scratch):
    """살아있는 $PYTMUX 아래에서 `main(["attach"])` 를 부르고 종료코드를 돌려준다.

    ⛔ pytmux-830 ⑴: probe 를 «살아 있다» 로 고정하므로 가드가 회귀하면 종전에는
    `ipc.resolve_default_endpoint()` 가 **기본 엔드포인트**(= 사용자의 라이브 서버)를 돌려주고
    attach 가 그리로 갔다. 그래서 ① 기본 엔드포인트 해석을 스크래치 엔드포인트로 고정하고
    ② attach 경로의 첫 두 걸음(`existing_server_usable`·`spawn_server`)에 덫을 놓아
    회귀하면 **어디에도 붙지 않고 시끄럽게** 실패하게 한다."""
    endpoint = os.path.join(scratch, "nested-attach.sock")
    seen = []

    def trip(sock, *a, **k):
        seen.append(sock)
        raise _AttachTripwire(f"중첩 가드 회귀 — attach 경로에 닿았다: {sock}")

    saved_env = {k: os.environ.get(k) for k in ("PYTMUX", "SSH_CONNECTION", "SSH_TTY")}
    with harness.patched(launcher.ipc, probe=lambda *a, **k: True,
                         resolve_default_endpoint=lambda: endpoint), \
            harness.patched(launcher, existing_server_usable=trip, spawn_server=trip):
        try:
            os.environ["PYTMUX"] = "/tmp/some.sock"
            # 원격(ssh) 갈래는 단말 질의·승격 요청을 한다 — 로컬 중첩만 잰다.
            os.environ.pop("SSH_CONNECTION", None)
            os.environ.pop("SSH_TTY", None)
            try:
                main(["attach"])
            except SystemExit as e:
                return e.code, seen
            return None, seen
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


async def test_main_refuses_nested_attach():
    # 살아있는 $PYTMUX(=로컬 패널 안)에서 attach → SystemExit(1)(ensure_server 도달
    # 전 차단). probe 를 살아있다고 고정해 마커를 권위화한다(liveness 게이트).
    with tempfile.TemporaryDirectory() as scratch:
        code, seen = _nested_attach_attempt(scratch)
    assert not seen, seen
    assert code == 1, f"중첩 attach 는 거부(exit 1), got {code}"


async def test_nested_attach_guard_regression_cannot_reach_live():
    """pytmux-830 ⑴ 관문 — 가드를 무력화한 뮤턴트가 라이브가 아니라 **스크래치를 향한 채
    덫에 걸려** 시끄럽게 실패한다(위 시험이 회귀를 잡을 때 사용자 서버에 붙지 않는다)."""
    with tempfile.TemporaryDirectory() as scratch, \
            harness.patched(launcher, nesting_blocked=lambda: False):
        try:
            _nested_attach_attempt(scratch)
        except _AttachTripwire as e:
            # 덫이 받은 엔드포인트는 스크래치 엔드포인트다(기본 엔드포인트가 아니다).
            assert os.path.join(scratch, "nested-attach.sock") in str(e), e
        else:
            raise AssertionError("가드가 꺼졌는데 attach 경로의 덫이 안 걸렸다")


# ── 네이티브 클라 진입점(§7 P7 슬라이스 4) ────────────────────────────────────

# ⚠ 2026-08-01: `--native`(러스트 TUI) 테스트 셋을 지웠다 — 그 플래그와 이진이 함께
# 사라졌다(사용자 결정: 클라는 정본 Textual 과 warp GUI 둘). GUI 는 `pytmux-gui` 를
# 직접 실행하므로 런처가 대신 찾아 주는 경로가 없다.


async def test_server_boot_error_names_the_missing_dependency():
    """데몬이 import 실패로 즉사하면 **어느 인터프리터에 무엇이 없는지** 를 뽑아낸다.

    실측(2026-07-28 원격 탭 실패): 원격의 homebrew `python3` 가 3.13→3.14 로 옮겨가
    requirements 없는 인터프리터를 가리켰고, 데몬은 ModuleNotFoundError 로 즉사했다.
    당시 데몬 stderr 는 /dev/null 이라 사용자가 본 것은 '인증 대기 시한 초과' 뿐 —
    원인이 인터프리터에 있다는 단서가 어디에도 없었다.
    """
    import io
    import contextlib
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        with open(L.server_boot_log(sock), "w") as f:
            f.write("Traceback (most recent call last):\n"
                    '  File "pytmuxlib/vtconst.py", line 15, in <module>\n'
                    "    from wcwidth import wcwidth as _wcwidth_base\n"
                    "ModuleNotFoundError: No module named 'wcwidth'\n")
        detail = L.server_boot_error(sock)
        assert "wcwidth" in detail, detail
        assert "pip install" in detail, f"설치 방법을 안내하지 않는다: {detail}"
        # 보고 경로까지 — 값을 만드는 헬퍼만 맞고 호출부가 빠지면 사용자는 못 본다.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            L.report_server_start_failure(sock, "pytmux: 서버 기동 실패")
        assert "wcwidth" in err.getvalue(), err.getvalue()


async def test_server_boot_error_in_tree_module_is_not_a_pip_problem():
    """저장소 안 기능 모듈의 import 결함에 pip 를 처방하지 않는다(pytmux-828).

    종전에는 `No module named` 면 무엇이든 «필수 의존성 … pip install» 이었다 — 기능
    패키지가 깨진 것을 사용자가 설치 문제로 오인한다. 대조군: requirements 의 'textual'
    은 여전히 pip 안내. (뮤테이션: `missing_module_hint` 의 분류 호출을 지워 무조건 pip
    문구를 내면 첫 단언이, 무조건 결함 문구를 내면 대조군이 떨어진다.)"""
    import io
    import contextlib
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        log = L.server_boot_log(sock)
        for mod in ("pytmuxlib.overlays.nosuchfeature", "nosuch_intree_mod"):
            with open(log, "w") as f:
                f.write("Traceback (most recent call last):\n"
                        f"ModuleNotFoundError: No module named '{mod}'\n")
            detail = L.server_boot_error(sock)
            assert "pip install" not in detail, f"코드 결함에 pip 처방: {detail}"
            assert mod in detail and log in detail, detail
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                L.report_server_start_failure(sock, "pytmux: 서버 기동 실패")
            assert mod in err.getvalue() and "pip install" not in err.getvalue(), \
                err.getvalue()
        # 대조군 — 진짜 외부 의존성(점 붙은 하위 모듈 포함)은 pip 안내가 남는다.
        for mod in ("textual", "textual.app", "rich"):
            with open(log, "w") as f:
                f.write(f"ModuleNotFoundError: No module named '{mod}'\n")
            detail = L.server_boot_error(sock)
            assert "pip install" in detail and mod in detail, detail


async def test_external_requirement_modules_reads_requirements_txt():
    """외부 의존성 집합은 requirements.txt 에서 온다(배포→import 이름 매핑 포함)."""
    from pytmuxlib import launcher as L
    mods = L.external_requirement_modules()
    for name in ("textual", "wcwidth", "winpty"):
        assert name in mods, mods
    assert "pytmuxlib" not in mods and "pywinpty" not in mods, mods
    assert L.is_external_dependency("textual.widgets")
    assert not L.is_external_dependency("pytmuxlib.blocks")


async def test_tcp_endpoint_boot_log_lives_in_the_state_dir():
    """TCP 엔드포인트의 boot.log 는 상태 디렉터리에 **쓸 수 있는 이름**으로 간다(pytmux-827).

    종전 `f"{sock}.boot.log"` 는 `tcp:127.0.0.1:0.boot.log` 라 Windows 에서 못 만들었고,
    그래서 기동 실패 사유가 사라진 채 «서버 기동 실패» 한 줄만 남았다(S20 리허설 SC9)."""
    import io
    import contextlib
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        with harness.patched(L.ipc, default_state_dir=lambda: d):
            sock = "tcp:127.0.0.1:0"
            path = L.server_boot_log(sock)
            assert os.path.dirname(os.path.abspath(path)) == os.path.abspath(d), path
            assert ":" not in os.path.basename(path), path
            # 실제로 쓸 수 있고, 써 둔 사유가 보고까지 닿는다(호출부 단언).
            with open(path, "w") as f:
                f.write("ModuleNotFoundError: No module named 'wcwidth'\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                L.report_server_start_failure(sock, "pytmux: 서버 기동 실패")
            assert "wcwidth" in err.getvalue(), err.getvalue()
            # spawn_server 도 같은 경로로 stderr 를 돌린다.
            seen = {}
            with harness.patched(L.proc, spawn_detached=lambda argv, **kw: seen.update(kw) or 0):
                L.spawn_server(sock)
            assert seen.get("stderr_path") == path, seen


async def test_server_boot_error_is_empty_without_a_log():
    """로그가 없으면 빈 문자열 — 호출부가 종전 문구만 찍도록(없는 원인 지어내지 않음)."""
    import io
    import contextlib
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        assert L.server_boot_error(sock) == ""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            L.report_server_start_failure(sock, "pytmux: 서버 기동 실패")
        assert err.getvalue().strip() == "pytmux: 서버 기동 실패", err.getvalue()


async def test_spawn_server_routes_daemon_stderr_to_the_boot_log():
    """자동 기동은 **반드시** boot.log 로 stderr 를 돌린다(진단의 단일 지점).

    '호출 제거' 뮤테이션 방어: spawn_server 가 stderr_path 를 안 넘기면 데몬의 죽는
    이유가 다시 /dev/null 로 사라진다.
    """
    import harness
    from pytmuxlib import launcher as L
    seen = {}
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        with harness.patched(L.proc,
                             spawn_detached=lambda argv, **kw: seen.update(kw) or 4242):
            pid = L.spawn_server(sock)
        assert seen.get("stderr_path") == L.server_boot_log(sock), seen
        # pytmux-839: 띄운 pid 를 돌려줘야 호출부가 «부팅 중» 과 «죽음» 을 가른다.
        assert pid == 4242, pid


async def test_stdio_proxy_autostart_failure_reports_the_real_reason():
    """원격 자동 기동이 실패하면 stderr 에 **사유**가 실린다(ssh 로 로컬 notice 까지).

    종전엔 '인증 대기 시한 초과' 만 나가서 원격 탭 실패를 진단할 수 없었다.
    """
    import io
    import contextlib
    import harness
    from pytmuxlib import launcher as L
    old_env = os.environ.pop("PYTMUX_NO_REMOTE_AUTOSTART", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            sock = os.path.join(d, "s.sock")
            with open(L.server_boot_log(sock), "w") as f:
                f.write("ModuleNotFoundError: No module named 'pyte'\n")
            err = io.StringIO()
            with harness.patched(L, wait_server_authed=lambda *a, **k: False,
                                 spawn_server=lambda sp, **_: None):
                with harness.patched(L.ipc, probe=lambda *a, **k: False):
                    with contextlib.redirect_stderr(err):
                        assert L.run_stdio_proxy(sock) == 1
            out = err.getvalue()
            assert "pyte" in out, out
    finally:
        if old_env is not None:
            os.environ["PYTMUX_NO_REMOTE_AUTOSTART"] = old_env


async def test_start_server_starts_without_attaching():
    """`pytmux start-server`: 서버만 띄우고 attach 하지 않는다(0). 이미 떠 있으면 멱등."""
    import io
    import contextlib
    import harness
    from pytmuxlib import launcher as L
    spawned = []
    # ① 서버 없음 → 기동 시도 후 성공 보고.
    with harness.patched(L, spawn_server=lambda sp, **_: spawned.append(sp),
                         server_auth_ok=lambda *a, **k: False,
                         wait_server_authed=lambda *a, **k: True):
        with harness.patched(L.ipc, probe=lambda *a, **k: False):
            with contextlib.redirect_stdout(io.StringIO()):
                assert L.run_start_server("/tmp/x.sock") == 0
    assert spawned == ["/tmp/x.sock"], spawned
    # ② 이미 인증 정상인 서버가 있으면 아무것도 띄우지 않는다(멱등).
    spawned.clear()
    with harness.patched(L, spawn_server=lambda sp, **_: spawned.append(sp),
                         server_auth_ok=lambda *a, **k: True):
        with contextlib.redirect_stdout(io.StringIO()):
            assert L.run_start_server("/tmp/x.sock") == 0
    assert spawned == [], "이미 실행 중인데 또 띄웠다"


async def test_start_server_reports_failure_reason():
    """기동에 실패하면 rc=1 + boot.log 의 사유를 stderr 로 알린다(조용한 실패 금지)."""
    import io
    import contextlib
    import harness
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        with open(L.server_boot_log(sock), "w") as f:
            f.write("ModuleNotFoundError: No module named 'textual'\n")
        err = io.StringIO()
        with harness.patched(L, spawn_server=lambda sp, **_: None,
                             server_auth_ok=lambda *a, **k: False,
                             wait_server_authed=lambda *a, **k: False):
            with harness.patched(L.ipc, probe=lambda *a, **k: False):
                with contextlib.redirect_stderr(err):
                    assert L.run_start_server(sock) == 1
        assert "textual" in err.getvalue(), err.getvalue()


# ── pytmux-839: 기동 대기는 시계가 아니라 «띄운 프로세스» 로 판정한다 ─────────────────
# 실측(2026-12-08 · 부하 아래): `start-server` 가 고정 4초에 rc=1 · 사유 0줄을 찍고 나간
# 3.5초 뒤 그 서버가 멀쩡히 인증을 받았다(블랙박스 federation 시험의 첫 시도 실패).

def _clock_check(after: float):
    """`after` 초가 지나야 참이 되는 check — «부팅이 기본 예산보다 느린 서버» 흉내."""
    import time
    t0 = time.monotonic()
    calls = []

    def check():
        calls.append(1)
        return time.monotonic() - t0 >= after
    return check, calls


async def test_boot_wait_keeps_waiting_while_the_spawned_server_is_alive():
    """살아 있는(=부팅 중) 서버는 기본 예산 뒤에도 `alive_cap` 까지 기다려 성공한다.
    뮤테이션 반증: 연장 조건(`alive and now < hard`)을 지우면 기본 예산(0.1s)에서 False."""
    from pytmuxlib import launcher as L
    check, _ = _clock_check(0.4)
    with harness.patched(L.proc, spawned_alive=lambda pid: True):
        assert L._poll_until(check, polls=5, interval=0.02, pid=4242, alive_cap=5.0) is True
    # 생사를 모르면(pid 없음) 종전 그대로 기본 예산에서 끝난다.
    check, _ = _clock_check(0.4)
    assert L._poll_until(check, polls=5, interval=0.02, pid=None, alive_cap=5.0) is False


async def test_boot_wait_stops_at_once_when_the_spawned_server_died():
    """죽은 서버는 예산이 남았어도 바로 끝낸다 — 단 끝내기 전에 한 번 더 묻는다(다른 주인이
    그 엔드포인트에 섰을 수 있다)."""
    import time
    from pytmuxlib import launcher as L
    check, calls = _clock_check(999)
    t0 = time.monotonic()
    with harness.patched(L.proc, spawned_alive=lambda pid: False):
        assert L._poll_until(check, polls=500, interval=0.02, pid=4242, alive_cap=30.0) is False
    assert time.monotonic() - t0 < 2.0, "죽은 서버를 예산 끝까지 기다렸다"
    assert len(calls) == 2, calls
    answers = iter([False, True])
    with harness.patched(L.proc, spawned_alive=lambda pid: False):
        assert L._poll_until(lambda: next(answers), polls=500, interval=0.02, pid=4242) is True


async def test_start_server_waits_on_the_spawned_pid_and_names_it_on_failure():
    """호출부 단언: `run_start_server` 가 띄운 pid 와 상한을 대기에 넘기고, 실패하면 boot.log 가
    비었어도 그 프로세스의 생사를 사유로 싣는다(종전 = 「서버 기동 실패」 한 줄)."""
    import io
    import contextlib
    from pytmuxlib import launcher as L
    seen = {}

    def wait(sp, **kw):
        seen.update(kw)
        return False
    with tempfile.TemporaryDirectory() as d:
        sock = os.path.join(d, "s.sock")
        for alive, needle in ((True, "아직 살아 있습니다"), (False, "인증 전에 종료됐습니다")):
            seen.clear()
            err = io.StringIO()
            with harness.patched(L, spawn_server=lambda sp, **_: 4242,
                                 server_auth_ok=lambda *a, **k: False, wait_server_authed=wait):
                with harness.patched(L.proc, spawned_alive=lambda pid: alive):
                    with harness.patched(L.ipc, probe=lambda *a, **k: False):
                        with contextlib.redirect_stderr(err):
                            assert L.run_start_server(sock) == 1
            assert seen.get("pid") == 4242 and seen.get("alive_cap") == L._BOOT_ALIVE_CAP, seen
            assert "pid 4242" in err.getvalue() and needle in err.getvalue(), err.getvalue()


async def test_other_autostart_paths_pass_the_spawned_pid_to_the_wait():
    """호출부 단언(pytmux-839): `ensure_server` 는 pid 와 상한을, 원격 `stdio-proxy` 는 pid 만
    (상한 없이 — 로컬 측 핸드셰이크 15s 가 그 예산 위에 있다) 대기에 넘기고, 실패 문구에
    그 프로세스의 생사를 싣는다."""
    import io
    import contextlib
    from pytmuxlib import launcher as L
    seen = {}

    def wait(sp, **kw):
        seen.update(kw)
        return False
    old_env = os.environ.pop("PYTMUX_NO_REMOTE_AUTOSTART", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            sock = os.path.join(d, "s.sock")
            err = io.StringIO()
            with harness.patched(L, spawn_server=lambda sp, **_: 4242, wait_server=wait):
                with harness.patched(L.proc, spawned_alive=lambda pid: False):
                    with harness.patched(L.ipc, probe=lambda *a, **k: False):
                        with contextlib.redirect_stderr(err):
                            try:
                                L.ensure_server(sock)
                            except SystemExit as e:
                                assert e.code == 1, e.code
                            else:
                                raise AssertionError("ensure_server 가 실패에 나가지 않았다")
            assert seen.get("pid") == 4242 and seen.get("alive_cap") == L._BOOT_ALIVE_CAP, seen
            assert "pid 4242" in err.getvalue(), err.getvalue()
            seen.clear()
            err = io.StringIO()
            with harness.patched(L, spawn_server=lambda sp, **_: 4242, wait_server_authed=wait):
                with harness.patched(L.proc, spawned_alive=lambda pid: False):
                    with harness.patched(L.ipc, probe=lambda *a, **k: False):
                        with contextlib.redirect_stderr(err):
                            assert L.run_stdio_proxy(sock) == 1
            assert seen.get("pid") == 4242 and not seen.get("alive_cap"), seen
            assert "pid 4242" in err.getvalue(), err.getvalue()
    finally:
        if old_env is not None:
            os.environ["PYTMUX_NO_REMOTE_AUTOSTART"] = old_env


async def test_spawned_alive_tracks_a_real_child_and_reaps_it():
    """`proc.spawned_alive` 를 진짜 자식으로 잰다: 살아 있으면 True, 끝나면 False.
    POSIX 에서 거두지 않은 자식은 좀비라 `is_alive`(kill 0)는 끝난 뒤에도 True 다 — 그 함정을
    여기서 잰다(그러면 죽은 서버를 상한 30초 내내 기다린다)."""
    import sys
    import time
    from pytmuxlib import proc
    assert proc.spawned_alive(None) is None and proc.spawned_alive(0) is None
    pid = proc.spawn_detached([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert proc.spawned_alive(pid) is True
    finally:
        proc.terminate(pid, force=True)          # 방금 내가 띄운 pid 하나만
    deadline = time.monotonic() + 15
    while proc.spawned_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert proc.spawned_alive(pid) is False, "끝난 자식을 살아 있다고 본다"
    # 스스로 곧 끝나는 자식(좀비가 되는 쪽)
    pid = proc.spawn_detached([sys.executable, "-c", "pass"])
    deadline = time.monotonic() + 15
    while proc.spawned_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert proc.spawned_alive(pid) is False, "스스로 끝난 자식을 살아 있다고 본다(좀비?)"


async def test_start_server_is_wired_into_the_cli():
    """CLI 하위명령으로 실제 연결돼 있는지(파서만 늘고 dispatch 가 빠지는 실수 방지)."""
    import harness
    from pytmuxlib import launcher as L
    calls = []
    with harness.patched(L, run_start_server=lambda sp: calls.append(sp) or 0):
        try:
            L.main(["--socket", "/tmp/t.sock", "start-server"])
        except SystemExit as e:
            assert e.code == 0, f"exit {e.code}"
    assert calls == ["/tmp/t.sock"], calls


async def test_spawn_server_creates_the_socket_directory():
    """명시 `--socket` 이 없는 디렉터리를 가리켜도 기동한다(0o700 으로 생성).

    종전엔 서버가 bind 에서 죽고 error.log 도 같은 없는 디렉터리라 못 써서, 사유
    한 줄 없이 rc=0 으로 사라졌다 — 런처는 '서버 기동 실패' 만 찍었다.
    """
    import harness
    from pytmuxlib import launcher as L
    with tempfile.TemporaryDirectory() as d:
        sub = os.path.join(d, "made", "up")
        sock = os.path.join(sub, "s.sock")
        with harness.patched(L.proc, spawn_detached=lambda argv, **kw: 0):
            L.spawn_server(sock)
        assert os.path.isdir(sub), "소켓 상위 디렉터리를 만들지 않았다"
        if os.name != "nt":
            assert oct(os.stat(sub).st_mode & 0o777) == "0o700", "소유자 전용이 아님"


async def test_server_boot_error_falls_back_to_the_socket_directory():
    """로그가 비면(=데몬이 stderr 도 못 남김) 디렉터리 상태를 마지막 단서로 준다."""
    from pytmuxlib import launcher as L
    detail = L.server_boot_error("/nonexistent-dir-for-pytmux-test/s.sock")
    assert "디렉터리" in detail, detail


async def test_relay_proxy_splices_through_a_fake_ssh():
    """§10-15 P1: `pytmux relay-proxy <host>` 가 **실제 서브프로세스로** 안쪽
    `pytmux stdio-proxy` 를 띄워 TOKEN 줄 + 와이어 프레임을 그대로 통과시킨다.

    실 3대(A→B→C)는 CI 가 없으므로 **PATH 앞단에 가짜 `ssh`** 를 깔아 "2홉 모양"만
    그대로 태운다 — 가짜 ssh 는 인자를 무시하고 로컬 `pytmux stdio-proxy` 를 exec 한다.
    이 테스트가 지키는 계약: A 입장에서 파이프 반대편은 여전히 "TOKEN 줄을 먼저 뱉는
    무언가"이고 **와이어 프로토콜은 한 바이트도 안 바뀐다**."""
    import asyncio
    import json
    import stat
    import sys
    from harness import server_only, teardown
    from run import skip
    from pytmuxlib import protocol
    if os.name == "nt":
        skip("POSIX 전용(가짜 ssh 셸 스크립트를 PATH 앞단에 깐다)")
    srv, task, sock = await server_only()
    p = None
    tmpdir = tempfile.mkdtemp(prefix="pytmux-relay-")
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fake = os.path.join(tmpdir, "ssh")
        with open(fake, "w", encoding="utf-8") as f:
            # 인자를 통째로 무시하고 로컬 stdio-proxy 를 exec — B→C ssh 자리를 대신한다.
            f.write("#!/bin/sh\nexec %s %s --socket %s stdio-proxy\n"
                    % (sys.executable, os.path.join(root, "pytmux.py"), sock))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC | stat.S_IXGRP
                 | stat.S_IXOTH)
        # 중계는 **B 가 허락한 목적지만** 나간다(fail-closed, 2026-08-01 §10-16ⓔ).
        # 그래서 이 상자의 정책 파일에 목적지 `C` 를 먼저 적어 둔다 — 전에는 빈 목록이
        # 곧 전부 허용이라 이 줄이 필요 없었다.
        from pytmuxlib import ipc
        with open(ipc.state_base(sock) + ".opts.json", "w", encoding="utf-8") as f:
            json.dump({"remote_allowed_hosts": ["C"]}, f)
        env = dict(os.environ, PATH=tmpdir + os.pathsep + os.environ.get("PATH", ""))
        p = await asyncio.create_subprocess_exec(
            sys.executable, os.path.join(root, "pytmux.py"),
            "--socket", sock, "relay-proxy", "C",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env)
        line = await asyncio.wait_for(p.stdout.readline(), 20)
        assert line.startswith(b"TOKEN "), line
        tok = line.split(b" ", 1)[1].strip().decode()
        frame = {"proto": protocol.PROTO_VERSION, "t": "list"}
        if tok:
            frame["token"] = tok
        payload = json.dumps(frame).encode()
        p.stdin.write(len(payload).to_bytes(4, "big") + payload)
        await p.stdin.drain()
        hdr = await asyncio.wait_for(p.stdout.readexactly(4), 20)
        body = await asyncio.wait_for(
            p.stdout.readexactly(int.from_bytes(hdr, "big")), 20)
        assert "sessions" in json.loads(body), body
    finally:
        if p is not None and p.returncode is None:
            p.kill()
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
        await teardown(srv, task, sock)


async def test_relay_proxy_rejects_bad_host_and_denied_hop():
    """중계자는 **자기 입력을 자기가 검증**한다(A 를 믿지 않는다): 선행 `-`·공백
    목적지는 ssh 를 띄우기 전에 거부하고, 이 상자의 `remote_allowed_hosts` 에 없는
    목적지도 거부한다 — B 에 로그인할 수 있다는 것과 B 를 통해 아무 데나 갈 수 있다는
    것은 다른 권한이다. 에러 줄에는 홉 귀속용 `relay-proxy(<host>): ` 접두가 붙는다."""
    import json
    from pytmuxlib import ipc, launcher as L
    from run import skip
    if os.name == "nt":
        skip("POSIX 전용(허용목록 파일 경로가 상태 디렉터리 규칙을 탄다)")
    tmpdir = tempfile.mkdtemp(prefix="pytmux-relayopt-")
    sock = os.path.join(tmpdir, "s.sock")
    try:
        assert L._relay_host_ok("C") is True
        for bad in ("", "-oProxyCommand=x", "a b", " "):
            assert L._relay_host_ok(bad) is False, bad
        # ★ 허용목록이 없으면 **거부**한다(fail-closed, 2026-08-01 §10-16ⓔ).
        #   종전에는 통과였다 — "정책 미설정"을 "전부 허용"으로 읽으면 B 는 자기가
        #   도약대로 쓰이는 줄도 모른 채 아무 데나 나간다. 이 함수가 지키는 것이 B 의
        #   egress 라, 모르면 안 나가는 쪽이 맞는 기본값이다. 평범한 원격 attach 는
        #   이 경로를 안 지나므로(다중홉 릴레이 전용) 기존 동선은 그대로다.
        assert L._relay_allowed(sock, "C") is False
        # 파일이 있어도 목록이 없거나 비면 같은 판정이다(모르면 안 나간다).
        with open(ipc.state_base(sock) + ".opts.json", "w", encoding="utf-8") as f:
            json.dump({"remote_allowed_hosts": []}, f)
        assert L._relay_allowed(sock, "C") is False
        with open(ipc.state_base(sock) + ".opts.json", "w", encoding="utf-8") as f:
            json.dump({}, f)
        assert L._relay_allowed(sock, "C") is False
        with open(ipc.state_base(sock) + ".opts.json", "w", encoding="utf-8") as f:
            json.dump({"remote_allowed_hosts": ["onlythis"]}, f)
        assert L._relay_allowed(sock, "onlythis") is True
        assert L._relay_allowed(sock, "C") is False
        # 문자열 하나로 적어도 받아들인다(서버 로더와 같은 관용)
        with open(ipc.state_base(sock) + ".opts.json", "w", encoding="utf-8") as f:
            json.dump({"remote_allowed_hosts": "onlythis"}, f)
        assert L._relay_allowed(sock, "onlythis") is True
        assert L._relay_allowed(sock, "C") is False
        # 거부는 **ssh 를 띄우기 전에** 난다 — spawn 을 가로채 호출 0 을 확인한다.
        import subprocess
        spawned = []
        with harness.patched(subprocess, Popen=lambda *a, **k: spawned.append(a)):
            assert L.run_relay_proxy(sock, "C") == 1
            assert L.run_relay_proxy(sock, "-oProxyCommand=x") == 1
        assert not spawned, spawned
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

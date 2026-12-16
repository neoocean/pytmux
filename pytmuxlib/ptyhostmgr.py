"""서버측 PTY host 모드 관리 — 게이팅·host 기동·연결 (Windows 세션유지 재시작 옵션 C P4).

서버가 host 모드일 때, 장수명 pty-host 프로세스(`python -m pytmuxlib.ptyhost`)를 **detached**
로 띄워(서버보다 오래 산다) endpoint 를 통해 `PtyHostClient` 로 연결한다. host 가 이미 떠
있으면(서버 재시작) 그것에 재연결한다 — 이게 세션 유지의 핵심.

게이팅: Windows 기본 ON(롤백 `PYTMUX_PTY_HOST=0`). POSIX 기본 OFF지만 `PYTMUX_PTY_HOST=1`
로 강제할 수 있다(host 가 백엔드 중립이라 POSIX 에서 _UnixPty 로 전 경로 테스트 가능).

엔드포인트: POSIX=AF_UNIX 경로(결정적). Windows=TCP 루프백(포트는 host 가 동적 바인드 후
portfile 에 기록 → 서버가 읽어 연결). 연결 실패 시 서버는 host 모드를 끄고 인프로세스 백엔드
로 폴백한다(host 버그가 Windows 를 벽돌로 만들지 않게 — 기존 owned-ConPTY 폴백과 동일 철학).
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import time

from . import ipc, proc, pty_backend, ptyhostclient, ptyhostproto as _proto


# 콜드 스타트 host 연결 폴 백오프 상수(WINDOWS_SLOWNESS_..._2026-07-06 §5 레버 G).
# 종전엔 고정 0.1s 폴이라 spawn 직후 무조건 100ms 를 허비하고 host 준비를 최대 100ms
# 늦게 알아챘다. 첫 시도를 곧바로 하고 촘촘히(5ms~) 지수 백오프 후 상한(0.1s)까지 폴하면
# host 가 준비되는 즉시(≈현재 폴 간격 이내) 잡아 콜드 스타트 임계경로를 줄인다. 총 예산
# (~6s)은 종전과 동일하게 유지(spawn 실패·웨지 시의 폴백 지연 상한 불변).
#
# ☠ 6초는 느린 Windows 상자에서 부족했다(pytmux-565). 실시간 검사가 프로세스 생성마다
# 5~8초를 붙이는 상자에서 로그인 직후 기동하면 host 가 6초 안에 portfile 을 못 내고
# (`endpoint not published yet`) 서버가 in-process 로 떨어진다. 그 서버는 `:restart-server`
# 로 코드를 못 바꾸므로 고친 누수(CL 81764)가 열흘 동안 반영되지 않았다(2026-09-28 이후
# 기동 6회 전부 이 사유). spawn 자체가 실패하면 폴링 없이 곧바로 폴백하므로 예산을 늘려도
# 늦어지는 것은 «떴는데 느린 host» 뿐이고, 서버는 이미 bind 뒤라 attach 예산과 무관하다.
_CONNECT_BUDGET_DEFAULT = 20.0


def _connect_budget() -> float:
    """폴링 총 예산(초). `PYTMUX_PTY_HOST_BUDGET` 로 덮는다(잘못된 값은 기본값)."""
    raw = (os.environ.get("PYTMUX_PTY_HOST_BUDGET") or "").strip()
    try:
        v = float(raw) if raw else _CONNECT_BUDGET_DEFAULT
    except ValueError:
        return _CONNECT_BUDGET_DEFAULT
    return v if v > 0 else _CONNECT_BUDGET_DEFAULT
_CONNECT_POLL_INITIAL = 0.005
_CONNECT_POLL_BACKOFF = 1.6
_CONNECT_POLL_CAP = 0.1

# 이 프로세스에서 이미 detached 로 띄운 host 의 sock_path 집합(레버 H prespawn 과
# ensure_connected 의 중복 spawn 방지). launcher 의 prespawn_host 가 미리 띄우면 여기에
# 기록되고, 뒤이어 serve()→ensure_connected 가 (host 가 아직 리스닝 전이라) 재연결에
# 실패해도 여기 있으면 다시 spawn 하지 않고 폴링으로 넘어간다 — host 하나만 뜬다.
_spawned_hosts: set[str] = set()

# sock_path → 이 프로세스가 **실제로** spawn_detached 로 띄운 host 의 pid(pytmux-829).
# `_spawned_hosts` 는 「남이 띄우는 중이라 기다린다」(락 실패)일 때도 들어가므로 «내 것»
# 판정에 못 쓴다. 부팅 실패 경로(`reap_unused_prespawned_host`)가 **내가 띄운 것만** 거둔다.
_own_spawned_pid: dict[str, int] = {}


def host_enabled() -> bool:
    v = (os.environ.get("PYTMUX_PTY_HOST") or "").strip().lower()
    if v in ("0", "off", "no", "false"):
        return False
    if v in ("1", "on", "yes", "true"):
        return True
    return pty_backend.IS_WINDOWS


def _state_base(sock_path: str) -> str:
    return ipc.state_base(sock_path)


def host_portfile(sock_path: str) -> str:
    return _state_base(sock_path) + ".ptyhost.port"


def host_pidfile(sock_path: str) -> str:
    """host 가 게시하는 자기 pid 파일(R3). "host 가 이미 떠 있나" 판정을 파일 존재가
    아니라 **pid 생존**으로 하기 위한 것 — 종전엔 죽은 host 의 잔재 소켓/포트파일을
    보고 '떠 있다'고 오판해 prespawn 을 건너뛰거나, 반대로 아직 bind 전인 host 를 못 보고
    **중복 spawn** 했다(고아 host 의 주요 원인 중 하나)."""
    return _state_base(sock_path) + ".ptyhost.pid"


def _spawn_lockfile(sock_path: str) -> str:
    return _state_base(sock_path) + ".ptyhost.spawnlock"


def read_host_pid(sock_path: str) -> int | None:
    try:
        with open(host_pidfile(sock_path), encoding="ascii") as f:
            pid = int(f.read().strip())
        return pid if pid > 0 else None
    except (OSError, ValueError):
        return None


def host_running(sock_path: str) -> bool:
    """살아있는 host 가 이 endpoint 를 소유하고 있나. pidfile 이 있으면 pid 생존으로,
    없으면(구버전 host·게시 실패) 종전처럼 소켓/포트파일 존재로 가늠한다."""
    pid = read_host_pid(sock_path)
    if pid is not None:
        return proc.is_alive(pid)
    try:
        if pty_backend.IS_WINDOWS:
            return _read_portfile(sock_path) is not None
        return os.path.exists(listen_endpoint(sock_path))
    except Exception:
        return False


def host_tokenfile(sock_path: str) -> str:
    """host 가 게시하는 연결 인증 토큰 파일(0600). 메인 채널의 default.token 과 충돌하지
    않도록 sock_path 파생 고유 경로를 쓴다(M1)."""
    return _state_base(sock_path) + ".ptyhost.token"


def _read_host_token(sock_path: str) -> str | None:
    try:
        with open(host_tokenfile(sock_path), encoding="ascii") as f:
            return f.read().strip() or None
    except OSError:
        return None


def listen_endpoint(sock_path: str) -> str:
    """host 에게 --endpoint 로 넘길 리슨 주소."""
    if pty_backend.IS_WINDOWS:
        return "tcp:127.0.0.1:0"            # 에페메럴 → portfile 로 실제 포트 보고
    return _state_base(sock_path) + ".ptyhost.sock"


def _read_portfile(sock_path: str) -> int | None:
    try:
        with open(host_portfile(sock_path), encoding="utf-8") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


async def _connect_endpoint(sock_path: str) -> str | None:
    """현재 연결해야 할 endpoint. POSIX=unix 경로(존재하면), Windows=portfile 의 포트."""
    if pty_backend.IS_WINDOWS:
        port = _read_portfile(sock_path)
        return f"tcp:127.0.0.1:{port}" if port else None
    path = listen_endpoint(sock_path)
    return path if os.path.exists(path) else None


# spawn 직렬화 락(R3). 서버 두 개가 같은 endpoint 로 동시에 콜드 스타트하면, 종전엔
# "소켓/포트파일이 아직 없다"는 이유로 **둘 다** host 를 띄웠다 — 후발 host 가 unix 경로를
# unlink 후 재bind(Windows 는 portfile 덮어쓰기)해 **선발 host 는 도달 불가한 고아**가 됐다.
# TTL 은 크래시로 남은 락을 스스로 풀기 위한 것(락 소유자가 죽어도 20초 뒤 재개).
_SPAWN_LOCK_TTL = 20.0


def _acquire_spawn_lock(sock_path: str) -> bool:
    """spawn 권한을 얻으면 True. 다른 프로세스가 spawn 중이면 False(호출부는 폴링으로
    그 host 를 기다린다). 락 파일을 만들 수 없는 환경이면 True(무락 = 종전 거동)."""
    path = _spawn_lockfile(sock_path)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                fresh = (time.time() - os.path.getmtime(path)) < _SPAWN_LOCK_TTL
            except OSError:
                fresh = False
            if fresh:
                return False
            with contextlib.suppress(OSError):
                os.unlink(path)          # stale(크래시 잔재) → 스틸 후 재시도
        except OSError:
            return True
    return False


def _release_spawn_lock(sock_path: str) -> None:
    """내가 건 락만 푼다(TTL 로 스틸당한 뒤 남의 락을 지우지 않게)."""
    path = _spawn_lockfile(sock_path)
    try:
        with open(path, encoding="ascii") as f:
            if f.read().strip() != str(os.getpid()):
                return
    except OSError:
        return
    with contextlib.suppress(OSError):
        os.unlink(path)


# 패키지 뿌리(= pytmuxlib 의 부모 디렉터리). host 를 `python -m pytmuxlib.ptyhost` 로
# 띄우면 모듈 탐색이 **서버의 cwd** 에서 시작한다 — 서버를 저장소 밖(예: 홈)에서 띄우면
# host 가 `ModuleNotFoundError` 로 곧장 죽고(stderr 는 devnull) portfile 이 영영 안 생겨
# 서버가 in-process 로 떨어진다. 그 서버는 `restart-server` 를 못 한다(pytmux-721 ·
# 2026-10-28 이후 라이브 기동 전부가 이 사유였다). cwd 나 PYTHONPATH 를 바꾸면 host 가 띄우는
# 셸이 그것을 물려받으므로, 부트 한 줄이 sys.path 에 뿌리를 얹고 runpy 로 같은 모듈을 돈다.
_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def host_argv(sock_path: str) -> list[str]:
    """pty-host 를 띄우는 명령줄 — 서버의 cwd 와 무관하게 pytmuxlib 을 찾는다(pytmux-721)."""
    boot = (f"import sys; sys.path.insert(0, {_PKG_ROOT!r}); import runpy; "
            "runpy.run_module('pytmuxlib.ptyhost', run_name='__main__', alter_sys=True)")
    return [sys.executable, "-c", boot,
            "--endpoint", listen_endpoint(sock_path),
            "--portfile", host_portfile(sock_path),
            "--tokenfile", host_tokenfile(sock_path),
            "--pidfile", host_pidfile(sock_path)]


def host_stderrfile(sock_path: str) -> str:
    """host 의 stderr 를 받는 파일(매 기동 truncate). 부팅 중 죽으면 이유가 여기 남는다."""
    return _state_base(sock_path) + ".ptyhost.stderr"


def _host_stderr_tail(sock_path: str, limit: int = 300) -> str | None:
    """host stderr 의 마지막 의미 있는 줄들(없거나 비면 None) — 실패 사유에 싣는다."""
    try:
        with open(host_stderrfile(sock_path), "rb") as f:
            # 끝 4 KiB 만 읽는다 — 살아 있는 host 의 경고가 쌓여 커도 전부 올리지 않는다.
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            data = f.read()
    except OSError:
        return None
    # 비 UTF-8 모드 한국어 Windows 에서는 리디렉트된 stderr 가 로캘(cp949)로 쓰인다.
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        text = data.decode(locale.getpreferredencoding(False) or "utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    return " | ".join(lines[-3:])[-limit:]


def _spawn_host(sock_path: str) -> bool:
    """pty-host 데몬을 detached 로 띄운다(서버보다 오래 산다). 성공 여부를 돌려준다.

    이 프로세스에서 같은 sock_path 로 이미 띄웠으면(예: launcher prespawn) **중복 spawn
    하지 않고** True 를 돌려준다 — host 하나만 뜨게 보장한다(레버 H). host 는 detached 라
    이 프로세스가 죽어도 살아, 한 번 띄운 사실은 프로세스 수명 동안 유효하다."""
    if sock_path in _spawned_hosts:
        return True
    argv = host_argv(sock_path)
    if not _acquire_spawn_lock(sock_path):
        # 다른 프로세스가 지금 host 를 띄우는 중(R3) — 중복 spawn 대신 그 host 를
        # 기다린다. True 를 돌려 ensure_connected 가 폴링 단계로 넘어가게 한다.
        _spawned_hosts.add(sock_path)
        return True
    try:
        pid = proc.spawn_detached(argv, stderr_path=host_stderrfile(sock_path))
        _spawned_hosts.add(sock_path)
        if isinstance(pid, int) and pid > 0:
            _own_spawned_pid[sock_path] = pid
        return True
    except Exception as e:
        _release_spawn_lock(sock_path)
        # M7: 종전엔 무로깅 suppress 라 spawn 실패 시 6초 폴링 낭비 후 인프로세스
        # 폴백하면서 원인이 0 로그였다. 실패를 stderr 에 남기고 False 를 돌려
        # ensure_connected 가 헛된 폴링을 건너뛰게 한다(폴백 자체는 그대로).
        # (데몬의 stderr 는 /dev/null 이라 사유를 따로 쥔다 — pytmux-514)
        _note_failure(sock_path, f"spawning pty-host failed: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return False


def prespawn_host(sock_path: str) -> None:
    """콜드 스타트 조기 host 기동(WINDOWS_SLOWNESS_..._2026-07-06 §5 레버 H).

    launcher 가 서버 하위명령에서 **무거운 `from .server import run_server`(pyte/model
    ~140ms) 직전**에 호출한다. host 인터프리터 startup(~400ms)을 서버 자신의 import·부팅과
    **겹쳐** 콜드 스타트 임계경로에서 빼는 게 목적이다(종전엔 serve()→ensure_connected 가
    서버 import 를 다 치른 뒤에야 host 를 띄워, host 준비가 클라 attach 뒤에 직렬로 남았다).

    이미 리스닝 중인 host(서버 재시작 경로)면 **건드리지 않는다** — 세션유지 host 를 죽이거나
    중복 spawn 하지 않는다. best-effort(실패해도 serve() 가 정상 경로로 폴백). host 모드가
    꺼진 환경(POSIX 기본·`PYTMUX_PTY_HOST=0`)에선 no-op."""
    if not host_enabled():
        return
    # 이미 떠 있는 host 면 prespawn 하지 않는다(재시작 = 기존 host 재사용). 판정은
    # **pid 생존**(host_running) — 종전의 파일 존재 판정은 죽은 host 의 잔재를 '살아있음'
    # 으로 오판했다(R3). stale 이면 여기서 띄우고, 그래도 못 붙으면 ensure_connected 가
    # 폴링→폴백으로 흡수한다.
    if host_running(sock_path):
        return
    _spawn_host(sock_path)


_REAP_PUBLISH_WAIT = 5.0     # 막 띄운 host 가 pidfile 을 게시할 때까지(인터프리터 기동 ~0.4s)
_REAP_EXIT_WAIT = 3.0        # shutdown 을 보낸 뒤 실제로 내려갈 때까지


def _wait_gone(pid: int, timeout: float) -> bool:
    """내 자식 pid 가 timeout 안에 사라지면 True(timeout 0 = 지금 사라졌나).

    Windows 는 핸들 대기(`_win_wait_dead`)로 잰다 — `is_alive` 는 tasklist 왕복이라 폴링에
    못 쓴다. POSIX 는 좀비로 남으면 `kill(pid, 0)` 이 계속 살아 있다고 답하므로 내 자식인
    김에 거둔다(WNOHANG)."""
    if pty_backend.IS_WINDOWS:
        return proc._win_wait_dead(pid, timeout)
    deadline = time.monotonic() + timeout
    while True:
        with contextlib.suppress(ChildProcessError, OSError):
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return True
        if not proc.is_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def reap_unused_prespawned_host(sock_path: str, *,
                                publish_wait: float = _REAP_PUBLISH_WAIT,
                                exit_wait: float = _REAP_EXIT_WAIT) -> bool:
    """서버 부팅이 host 에 붙기도 전에 실패했을 때, **이 프로세스가 띄운** host 를 거둔다
    (pytmux-829). 거뒀으면 True.

    launcher 는 콜드 스타트를 겹치려고 `Server()` 를 만들기 **전에** host 를 띄운다(레버 H ·
    `prespawn_host`). 그 뒤 `Server.__init__` 이 실패하면(예: `features.import_all()` 이 깨진
    기능에서 터짐) 아무도 그 host 에 안 붙어, 고아 워치독 grace(60s) 또는 `kill-server --yes`
    가 올 때까지 남았다.

    ⛔ 겨냥은 **pid 로만**, 그것도 내가 `spawn_detached` 로 받은 pid 이고 그 host 가 pidfile
    에 **같은 pid** 를 게시했을 때만이다. 이미 떠 있던 host(재시작 경로 — 사용자의 셸을 쥐고
    있다)는 prespawn 이 건너뛰므로 여기 기록이 없어 손대지 않는다. 그 host 에 패널이 있으면
    (누가 붙어 쓰는 중 · `idle_only`) 내리지 않는다."""
    pid = _own_spawned_pid.pop(sock_path, None)
    _spawned_hosts.discard(sock_path)
    if pid is None:
        return False
    try:
        deadline = time.monotonic() + publish_wait
        while read_host_pid(sock_path) != pid:
            if _wait_gone(pid, 0) or time.monotonic() >= deadline:
                # 이미 죽었거나 끝내 «내 host» 임을 게시하지 않았다 — 확인 못 한 pid 는
                # 죽이지 않는다(워치독 grace 가 남은 몫을 거둔다).
                return False
            time.sleep(0.05)
        # 게시는 listen 뒤에 하므로(ptyhost.serve) 여기서는 붙을 수 있다. 질서 종료가 우선 —
        # host 가 자기 port/token/pid 파일을 스스로 지운다.
        sent = shutdown_host_sync(sock_path, idle_only=True)
        if sent and _wait_gone(pid, exit_wait):
            return True
        if read_host_pid(sock_path) != pid:
            return sent              # 그새 다른 host 가 게시했다 — 남의 것은 안 건드린다
        if not sent:
            return False             # 패널이 있다(누가 붙었다) — 쓰는 중인 host 는 안 죽인다
        proc.terminate(pid, force=True)
        if _wait_gone(pid, exit_wait):
            with contextlib.suppress(OSError):   # 강제 종료는 제 pidfile 을 못 지운다
                if read_host_pid(sock_path) == pid:
                    os.unlink(host_pidfile(sock_path))
            return True
        return False
    finally:
        _release_spawn_lock(sock_path)


# ─────────────────────────────────────────────────────────────────────────────
# 동기 회수 경로(R2/R4) — 이벤트 루프 없이 host 를 내린다
# ─────────────────────────────────────────────────────────────────────────────
_SYNC_TIMEOUT = 1.0


def _sync_connect(sock_path: str, *, token: str | None = None) -> socket.socket | None:
    """host endpoint 에 blocking 소켓으로 붙어 인증까지 마친 소켓을 돌려준다."""
    if pty_backend.IS_WINDOWS:
        port = _read_portfile(sock_path)
        if not port:
            return None
        fam, addr = socket.AF_INET, ("127.0.0.1", port)
    else:
        path = listen_endpoint(sock_path)
        if not os.path.exists(path):
            return None
        fam, addr = socket.AF_UNIX, path
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        s.settimeout(_SYNC_TIMEOUT)
        s.connect(addr)
        if token is None:
            token = _read_host_token(sock_path)
        if token is not None:
            s.sendall(_proto.encode_json({"op": "auth", "token": token}))
        # 단발 probe 선언: host 가 이 연결을 '새 서버'로 채택하지 않게 한다. 없으면
        # 회수 판정을 위한 조회 한 번이 살아있는 서버를 host 에서 떼어낸다(R2 주석).
        s.sendall(_proto.encode_json({"op": "probe"}))
        return s
    except OSError:
        with contextlib.suppress(OSError):
            s.close()
        return None


def _sync_read_frame(s: socket.socket):
    """blocking 소켓에서 프레임 하나를 읽는다(ptyhostproto 와 같은 프레이밍)."""
    def _recvn(n: int) -> bytes | None:
        buf = b""
        while len(buf) < n:
            try:
                chunk = s.recv(n - len(buf))
            except OSError:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf

    hdr = _recvn(4)
    if hdr is None:
        return None
    (ln,) = _proto._LEN.unpack(hdr)
    if ln < 1 or ln > _proto.MAX_FRAME:
        return None
    body = _recvn(ln)
    if body is None or body[:1] != _proto.TYPE_JSON:
        return None
    try:
        import json
        return json.loads(body[1:].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def shutdown_orphan_sync(sock_path: str, *, orphan_token: str,
                         expected_owner: int | None, query: bool = False) -> bool:
    """Ask the captured host to shut down, or check support without stopping it."""
    op = "shutdown-if-orphan-supported" if query else "shutdown-if-orphan"
    conn = _sync_connect(sock_path, token=orphan_token)
    if conn is None:
        return False
    with conn:
        try:
            conn.sendall(_proto.encode_json({"op": op, "owner": expected_owner}))
            for _ in range(4):
                msg = _sync_read_frame(conn)
                if msg is None:
                    return False
                if isinstance(msg, dict):
                    if query and msg.get("op") == "shutdown_supported":
                        return True
                    if not query and msg.get("op") == "shutdown_reply":
                        return msg.get("ok") is True
        except OSError:
            pass
    return False


def shutdown_host_sync(sock_path: str, *, idle_only: bool = False) -> bool:
    """남아 있는 host 에 `shutdown` op 를 보내 내린다. 실제로 보냈으면 True.

    이벤트 루프 없이(=서버 shutdown 마지막 단계·CLI 에서) 도는 best-effort 경로다
    (PTYHOST_ORPHAN_2026-07-24 R2/R4). 두 호출처:

    ① 서버가 **폴백 모드**(`_pty_host is None`)로 돌다가 정상 종료할 때 — 뒤늦게 뜬
       host 는 아무도 소유하지 않는데 `shutdown_host()` 를 부를 핸들이 없어 영구 잔존했다.
       이 경우 `idle_only=True` 로 **패널이 0개인 host 만** 내린다. 패널이 있으면 다른
       서버가 쓰는 host 일 수 있으므로 손대지 않는다(남의 셸 파괴 금지).
    ② `pytmux kill-server` 인데 서버가 없을 때 — 사용자의 명시 종료 명령이므로
       `idle_only=False`(패널이 있어도 내린다. 그 셸들은 어차피 고아다)."""
    s = _sync_connect(sock_path)
    if s is None:
        return False
    try:
        if idle_only:
            s.sendall(_proto.encode_json({"op": "list"}))
            for _ in range(4):        # hello/list_reply 순서 무관하게 몇 프레임 읽는다
                msg = _sync_read_frame(s)
                if msg is None:
                    return False
                if msg.get("op") == "list_reply":
                    if msg.get("panes"):
                        return False          # 사용 중 — 손대지 않는다
                    break
            else:
                return False
        s.sendall(_proto.encode_json({"op": "shutdown"}))
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_WR)
        with contextlib.suppress(OSError):    # host 가 닫을 때까지(=수신 확인) 짧게 대기
            s.recv(4096)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            s.close()


# sock_path → 마지막 연결 실패의 **사유**(pytmux-514). 종전에는 실패가 라벨만 남아
# (`[ptyhost_connect]` + `NoneType: None`) 「왜 못 붙었나」가 어디에도 없었다 — 포트파일
# 없음·시한 초과·spawn 실패·인증 거절이 전부 같은 줄이었다. 글은 **기술 진단**이라 영어다
# (서버가 재시작 드라이런 회신 `host_fail` 로도 싣는다 — 번역 대상이 아니다).
_LAST_FAILURE: dict[str, str] = {}


def _note_failure(sock_path: str, why: str) -> None:
    _LAST_FAILURE[sock_path] = why


def last_failure(sock_path: str) -> str | None:
    """그 엔드포인트에서 마지막으로 pty-host 에 못 붙은 까닭. 붙었거나 시도 전이면 None."""
    return _LAST_FAILURE.get(sock_path)


async def _try_connect(loop, sock_path: str, timeout: float
                       ) -> ptyhostclient.PtyHostClient | None:
    endpoint = await _connect_endpoint(sock_path)
    if endpoint is None:
        _note_failure(sock_path, "endpoint not published yet (no portfile/socket)")
        return None
    client = ptyhostclient.PtyHostClient(loop)
    try:
        token = _read_host_token(sock_path)
        await asyncio.wait_for(client.connect(endpoint, token=token), timeout)
        _LAST_FAILURE.pop(sock_path, None)
        return client
    except asyncio.TimeoutError:
        _note_failure(sock_path, f"connect to {endpoint} timed out after {timeout:g}s")
    except Exception as e:
        _note_failure(sock_path, f"connect to {endpoint} failed: {type(e).__name__}: {e}")
    with contextlib.suppress(Exception):
        await client.close()
    return None


async def ensure_connected(loop, sock_path: str
                           ) -> ptyhostclient.PtyHostClient | None:
    """host 에 연결한다. 없으면 detached 로 띄우고 portfile/소켓이 뜰 때까지 기다려 연결.
    실패하면 None(서버는 인프로세스 백엔드로 폴백)."""
    # 1) 이미 떠 있는 host(서버 재시작 경로)에 우선 재연결 시도.
    client = await _try_connect(loop, sock_path, 1.5)
    if client is not None:
        # 연결됐으면 prespawn 가드는 소임을 다했다 — 지워 둬야 이후 host 크래시
        # (_on_host_lost)로 이 함수가 다시 불릴 때 죽은 host 를 새로 띄울 수 있다
        # (가드가 남아 있으면 _spawn_host 가 no-op → 죽은 host 재기동 불가·회귀).
        _spawned_hosts.discard(sock_path)
        _own_spawned_pid.pop(sock_path, None)   # 붙었다 = 더는 «안 쓴» host 가 아니다
        _release_spawn_lock(sock_path)
        return client
    # 2) 없으면 새로 띄우고(이미 prespawn 됐으면 재-spawn 안 함), 리슨이 뜰 때까지
    #    폴링 후 연결. spawn 자체가 실패하면 6초 폴링은 무의미하므로 즉시 폴백(M7).
    if not _spawn_host(sock_path):
        _spawned_hosts.discard(sock_path)
        return None
    # G: 고정 0.1s 폴 대신 즉시 1회 시도 후 촘촘히(5ms~) 지수 백오프하며 상한(0.1s)까지
    #    폴한다 — host 준비를 ≈현재 폴 간격 이내로 잡는다(종전 최대 100ms 지연 제거). 총
    #    예산은 `_connect_budget()`(기본 20s · pytmux-565)이 웨지/느린 host 의 폴백 상한이다.
    budget = _connect_budget()
    deadline = loop.time() + budget
    delay = _CONNECT_POLL_INITIAL
    try:
        while True:
            client = await _try_connect(loop, sock_path, 1.0)
            if client is not None:
                return client
            if loop.time() >= deadline:
                why = (f"pty-host did not come up within {budget:g}s — last attempt: "
                       f"{_LAST_FAILURE.get(sock_path, 'unknown')}")
                tail = _host_stderr_tail(sock_path)
                if tail:                 # 부팅 중 죽은 host 의 진짜 사유(pytmux-721)
                    why += f" — host stderr: {tail}"
                _note_failure(sock_path, why)
                return None
            await asyncio.sleep(min(delay, _CONNECT_POLL_CAP))
            delay *= _CONNECT_POLL_BACKOFF
    finally:
        # 성공/타임아웃 무관하게 가드 해제 — 다음 host-loss 재연결이 죽은 host 를
        # 새로 띄울 수 있게(가드는 prespawn→직후 콜드스타트 connect 의 1회 중복만 막는 용도).
        _spawned_hosts.discard(sock_path)
        _own_spawned_pid.pop(sock_path, None)
        _release_spawn_lock(sock_path)      # spawn 직렬화 락도 여기서 푼다(R3)

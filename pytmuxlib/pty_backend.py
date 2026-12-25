"""크로스플랫폼 PTY 백엔드 추상층 (docs/internal/WINDOWS_PORT.md §6-1 ①②).

`server.py` 가 OS 별 PTY/프로세스 분기를 직접 알지 않고 이 모듈의 `spawn()` 과
반환된 `PtyProcess` 의 메서드만 부르도록 갇히는 곳이다. 세 백엔드를 제공한다.

  * **Unix** (`_UnixPty`): 기존과 동일하게 `pty.fork()` 로 fork+exec+PTY 를 한 번에
    만들고, master fd 를 asyncio `add_reader` 로 읽는다. `fcntl`/`termios`/`os.killpg`
    /`os.waitpid` 의미를 그대로 보존한다.
  * **Windows 기본** (`_OwnedConPty`): 직접 소유 ConPTY(§1.1② 돌파 레시피 — 숨은 콘솔
    + 동기 128KB 명명 파이프 + 블로킹 read). raw 바이트를 읽어 winpty-rs 의 32KB
    청크경계 디코드 손상을 구조적으로 회피한다(2026-06-12 기본 전환).
  * **Windows 롤백** (`_WinPty`): `PYTMUX_PTY_BACKEND=pywinpty` 일 때 쓰는 저수준
    `winpty.PTY` 경로. Proactor 루프가 ConPTY 핸들에 `add_reader` 를 못 거는 한계(§6②)
    때문에, 양 Windows 백엔드 모두 **전용 리더 스레드**가 read 후
    `loop.call_soon_threadsafe` 로 바이트를 이벤트 루프에 펌프한다.

두 백엔드는 동일한 표면을 노출한다:

    pty = spawn(argv, cols=.., rows=.., cwd=.., env=..)
    pty.start_reader(loop, on_data, on_eof)   # on_data(bytes), on_eof()
    pty.write(b"...")
    pty.set_winsize(rows, cols)
    pty.terminate()     # graceful  (Unix: SIGHUP / Windows: TerminateProcess)
    pty.kill()          # force     (Unix: SIGKILL / Windows: TerminateProcess)
    pty.reap(block=..)  # 좀비 회수 → 종료코드 또는 None
    pty.close()         # fd/핸들 해제

`on_data`/`on_eof` 는 **항상 이벤트 루프 스레드에서** 호출된다(Windows 도
`call_soon_threadsafe` 경유). 따라서 server.py 의 기존 콜백 코드가 스레드 안전성을
신경 쓸 필요 없이 그대로 옮겨온다.
"""
from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import Future
import contextlib
import os
import select
import threading
import time
from typing import Callable, Optional

from .protocol import FEED_SLICE  # PTY feed 슬라이스 크기(순환 import 없음)


IS_WINDOWS = os.name == "nt"

# owned ConPTY → pywinpty 폴백을 처음 한 번만 stderr 로 알리는 가드(H3, 매 탭 spam 방지).
_OWNED_FALLBACK_LOGGED: list = []

DEFAULT_READ = 65536

# 직접 소유 ConPTY 리더의 한 read 상한(#1.5). 64KB 대신 FEED_SLICE 로 끊어 읽으면 ①
# 백프레셔로 pause 가 걸렸을 때 in-flight read 가 최대 이 크기만 비집고 들어와(64KB 가
# 아니라) pause 가 더 빨리 듣고, ② 전달 청크가 서버 인라인 처리 한계(FEED_SLICE) 이하라
# 64KB 드레인 태스크 없이 곧장 ingest 된다.
_OWNED_READ_CHUNK = FEED_SLICE

# 자식 종료 감시 폴링 간격(ms). 동기 ReadFile 은 conhost(OpenConsole)가 살아있는 한
# 자식이 죽어도 EOF 를 주지 않으므로(_WinPty 는 pywinpty 의 주기적 빈 read + isalive
# 폴백으로 공짜로 감지하지만 owned 는 그게 없다), 전용 감시 스레드가 자식 프로세스
# 핸들을 이 간격으로 기다렸다가 종료를 보면 콘솔을 hangup 해 블로킹 read 를 EOF 로
# 깨운다. WaitForSingleObject 타임아웃이라 유휴 CPU 0(폴링이 아니라 대기).
_OWNED_EXIT_POLL_MS = 200

# 셸이 스스로 끝난 패널의 Job 핸들을 쥐고 있는 시간(초 · pytmux-727 갈래 2). 서버가 그
# 종료를 아직 못 본 채 close-tab 을 보내는 경합 창(실측 수~수십 ms)을 넉넉히 덮는다.
# Job 에 KILL_ON_JOB_CLOSE 가 없어 쥐고 있는 동안에도 놓은 뒤에도 아무것도 안 죽는다.
REAPED_TREE_GRACE = 10.0

# Unix 시그널 상수(Windows 에는 SIGHUP 이 없어 자리표시자). 메서드 본문에서
# 전역으로 참조하므로 호출 시점(=Unix 런타임)에만 의미를 가진다.
try:
    import signal as _signal_mod
    _SIGHUP = _signal_mod.SIGHUP
    _SIGKILL = _signal_mod.SIGKILL
except (ImportError, AttributeError):
    _SIGHUP, _SIGKILL = 1, 9

OnData = Callable[[bytes], None]
OnEof = Callable[[], None]

__all__ = ["IS_WINDOWS", "PtyProcess", "spawn", "adopt"]


def adopt(fd: int, pid: int, *, cols: int, rows: int) -> "PtyProcess":
    """이미 살아 있는 셸의 master fd + 자식 pid 를 fork 없이 새 PtyProcess 로 감싼다.

    작업 보존 재시작(re-exec) 후 상속된 master fd 를 다시 채택하는 경로
    (docs/internal/RESTART_SCENARIO.md ⓓ). PID 가 그대로라 reap/killpg 의미가 유효하다.
    POSIX 전용 — Windows ConPTY 핸들은 execv 상속 모델이 없어 지원하지 않는다(§6).
    """
    if IS_WINDOWS:
        raise NotImplementedError("fd adoption 은 POSIX 전용(ConPTY 핸들 비상속)")
    return _UnixPty.adopt(fd, pid, cols=cols, rows=rows)


def spawn(argv, *, cols: int, rows: int,
          cwd: Optional[str] = None, env: Optional[dict] = None) -> "PtyProcess":
    """셸/프로그램을 의사 터미널에 띄우고 핸들을 돌려준다.

    argv: 실행할 명령 토큰 리스트(예: ["/bin/zsh"], ["cmd.exe"]).
    cols/rows: 초기 터미널 크기.
    cwd: 시작 디렉터리(None=상속). env: 환경(None=현재 프로세스 환경 상속).
    """
    if IS_WINDOWS:
        # **기본 백엔드 = 직접 소유 ConPTY(_OwnedConPty)** — §1.1② 돌파 레시피(숨은 콘솔
        # AllocConsole + 동기 128KB 명명 파이프 + 블로킹 read). raw 바이트를 읽어 pyte 에
        # 그대로 먹이므로 winpty-rs 의 32KB 청크경계 no-carry 디코드 손상(U+FFFD 폭주)을
        # 구조적으로 회피한다. 실 Claude 패널 + 250KB CJK/이모지/박스 버스트 라이브 검증
        # (2026-06-12): 안정 화면 손상이 pywinpty 와 동등(잔여 일시 FFFD 는 번들 OpenConsole
        # 공통이라 양 백엔드 1:1 동일) + 청크경계 무손상 우위. detached(데몬) 조건에서
        # 대화형 cmd 완전 스트리밍 실증.
        #   롤백: PYTMUX_PTY_BACKEND=pywinpty(또는 winpty) → 검증된 _WinPty 강제.
        #   안전망: owned 가 미지원이거나 spawn 이 던지면 조용히 _WinPty 로 폴백.
        choice = (os.environ.get("PYTMUX_PTY_BACKEND") or "").strip().lower()
        if choice not in ("pywinpty", "winpty"):
            try:
                from . import conpty as _conpty
                if _conpty.conpty_supported():
                    return _OwnedConPty(argv, cols=cols, rows=rows, cwd=cwd, env=env)
            except Exception:
                # H3: 종전엔 무로깅 pass 라 owned 백엔드의 영구 실패(매 spawn 폴백 +
                # 누수)가 은폐됐다. 첫 폴백 1회만 stderr 에 원인을 남긴다(매 탭 spam
                # 방지) — 폴백 자체는 정상 동작이므로 동작은 그대로 pywinpty 로 이어간다.
                if not _OWNED_FALLBACK_LOGGED:
                    _OWNED_FALLBACK_LOGGED.append(True)
                    import sys as _sys
                    import traceback as _tb
                    print("pytmux: owned ConPTY 백엔드 실패 → pywinpty 폴백",
                          file=_sys.stderr)
                    _tb.print_exc()
        return _WinPty(argv, cols=cols, rows=rows, cwd=cwd, env=env)
    return _UnixPty(argv, cols=cols, rows=rows, cwd=cwd, env=env)


class PtyProcess:
    """백엔드 공통 표면. 구체 구현은 `_UnixPty`/`_WinPty`."""

    pid: int = -1
    # 이 pty 의 호스트가 자식의 단말 질의(DA1·DSR·CPR)를 **스스로 답하지 않고 넘기나**
    # (pytmux-919). True 면 패널 파서가 그 셋에 답한다(`model.Pane._host_forwards_queries` —
    # Windows 에서 그 밖의 pty 는 답이 막혀 있다). 기본 False — 아는 백엔드만 밝힌다.
    forwards_queries = False
    # 이 pty 의 호스트가 크기를 바꾸면 제 버퍼를 다시 접나(ConPTY — 번들·시스템 둘 다 · pytmux-1075).
    # True 면 패널이 같게 접고 줄바꿈 가드를 끈다(`model.Pane._host_reflows`). 기본 False(Unix pty).
    reflows_on_resize = False

    def start_reader(self, loop, on_data: OnData, on_eof: OnEof) -> None:
        raise NotImplementedError

    def stop_reader(self) -> None:
        raise NotImplementedError

    def pause_reader(self) -> None:
        """읽기를 일시 중단한다(콜백/핸들은 보존 — resume_reader 로 재개).

        대량 출력 드레인 중(server._feed_drain) 더 읽지 않게 막아 커널 PTY 버퍼가
        producer 를 백프레셔하게 한다. 기본은 no-op(백엔드별 선택 구현 — POSIX 만
        의미가 있고 Windows 리더 스레드는 미지원이라 best-effort)."""

    def resume_reader(self) -> None:
        """pause_reader 로 멈춘 읽기를 재개한다. 기본 no-op."""

    def write(self, data: bytes) -> None:
        raise NotImplementedError

    def set_winsize(self, rows: int, cols: int, pixels=None) -> bool | None:
        """Resize the PTY. Return False when the size was not applied.

        ``pixels`` = (xpixel, ypixel) — 셀 픽셀 크기를 아는 클라가 있을 때만 온다(pytmux-793 S2).
        POSIX 는 ``TIOCSWINSZ`` 의 픽셀 칸에 싣고, Windows(ConPTY) 는 그 칸이 없어 버린다."""
        raise NotImplementedError

    def terminate(self) -> None:
        """graceful 종료 요청(Unix SIGHUP)."""
        raise NotImplementedError

    def kill(self) -> None:
        """강제 종료(Unix SIGKILL)."""
        raise NotImplementedError

    def kill_tree(self) -> Optional[bool]:
        """셸과 그 자손까지 끝낸다(pytmux-722 close-tab). True = 전부 끝남을 확인 ·
        False = 셸만 끝냈다(자손이 남았을 수 있다) · None = 확인할 길이 없다.
        기본은 kill() 로 떨어진다. 블로킹일 수 있어 서버 루프에서 부르지 않는다."""
        with contextlib.suppress(Exception):
            self.kill()
        return None

    def tree_capable(self) -> bool:
        """close-tab 이 셸의 자손·앱까지 끝낼 수 있나(pytmux-727). 기본 False —
        kill_tree() 가 셸만 끝낸다. 서버가 «셸만 끝났다» 알림 여부를 이 값으로 정한다."""
        return False

    def reap(self, *, block: bool = False) -> Optional[int]:
        """자식 좀비 회수. 종료됐으면 상태값, 아직이면 None."""
        raise NotImplementedError

    def close(self) -> None:
        """master fd / ConPTY 핸들 해제(이미 닫혔으면 무시)."""
        raise NotImplementedError


def run_in_daemon(fn, *args):
    """막힐 수 있는 읽기를 데몬 스레드에서 돌린다. 기본 실행기는 `asyncio.run` 이 끝날 때
    기다려 주므로, 느린 드라이브·프로세스 조회 하나가 서버 종료를 붙잡는다."""
    result = Future()
    result.set_running_or_notify_cancel()

    def run():
        try:
            result.set_result(fn(*args))
        except BaseException as exc:
            result.set_exception(exc)

    threading.Thread(target=run, name="pytmux-read", daemon=True).start()
    return asyncio.wrap_future(result)


# Shutdown waits for these workers once, with a shared deadline. A stuck native
# close can outlive that deadline without keeping the process alive.
CLOSE_SETTLE_TIMEOUT = 3.0


def _start_close_worker(done, close, name):
    def run():
        try:
            close()
        except BaseException as exc:
            done.set_exception(exc)
        else:
            done.set_result(None)

    done.set_running_or_notify_cancel()
    threading.Thread(target=run, name=name, daemon=True).start()


def begin_pty_close(pty, *, reap=True, terminate=False, tree=False):
    if isinstance(pty, _OwnedConPty):
        return pty.begin_close(terminate=terminate, tree=tree)
    if isinstance(pty, _WinPty):
        # The fallback can have callbacks queued before its worker cancels the read.
        pty._on_data = pty._on_eof = None

    def close():
        if tree:
            with contextlib.suppress(Exception):
                pty.kill_tree()
        elif terminate:
            with contextlib.suppress(Exception):
                pty.terminate()
        with contextlib.suppress(Exception):
            pty.stop_reader()
        with contextlib.suppress(Exception):
            pty.close()
        if reap:
            with contextlib.suppress(Exception):
                pty.reap(block=False)

    done = Future()
    _start_close_worker(done, close, "pty-close")
    return done


def track_pty_close(loop, closes, done):
    future = asyncio.wrap_future(done, loop=loop)
    closes.add(future)

    def finished(future):
        closes.discard(future)
        if not future.cancelled():
            future.exception()

    future.add_done_callback(finished)
    return future


async def settle_pty_closes(loop, closes):
    deadline = loop.time() + CLOSE_SETTLE_TIMEOUT
    while closes:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        _, pending = await asyncio.wait(closes, timeout=remaining)
        if pending:
            return


class PendingPty(PtyProcess):
    """생성 중인 Windows 패널. 큐와 reader 상태는 루프 스레드가 소유한다."""

    _QUEUE_LIMIT = 1024 * 1024
    _OP_COST = 64  # resize 와 짧은 입력도 큐 용량을 차지한다.

    def __init__(self, on_overflow):
        self._queue = deque()
        self._queued = 0
        self._on_overflow = on_overflow
        self._reader = None
        self._paused = False
        # executor 결과가 루프에 배달되기 전에 취소되거나 루프가 멎을 수 있다.
        self._lock = threading.Lock()
        self._result = None
        self.closed = False
        self._tree = False   # close-tab 의도(pytmux-727) — 결과가 늦게 와도 tree 로 처분

    def spawn(self, argv, **kwargs) -> None:
        """작업 스레드에서 생성하고, 닫힌 패널이면 여기서 PTY를 회수한다."""
        with self._lock:
            if self.closed:
                return
        pty = spawn(argv, **kwargs)
        with self._lock:
            if not self.closed:
                self._result = pty
                return
            tree = self._tree
        self._dispose(pty, tree)

    def kill_tree(self) -> Optional[bool]:
        """생성 중 close-tab(pytmux-727): tree 의도를 락 아래 적고 닫는다. 결과가 이미
        있으면 close() 가, 늦게 오면 spawn() 이 같은 의도로 처분한다."""
        with self._lock:
            self._tree = True
        self.close()
        return None

    def tree_capable(self) -> bool:
        # 결과가 있으면 그 값. 없으면(생성 중) 의도를 싣고 처분하므로 «예상 백엔드»:
        # Windows 기본(owned ConPTY · Job)이면 True, pywinpty 강제면 False.
        with self._lock:
            pty = self._result
        if pty is not None:
            return bool(getattr(pty, "tree_capable", lambda: False)())
        if not IS_WINDOWS:
            return True
        choice = (os.environ.get("PYTMUX_PTY_BACKEND") or "").strip().lower()
        return choice not in ("pywinpty", "winpty")

    def take_result(self) -> Optional[PtyProcess]:
        with self._lock:
            pty, self._result = self._result, None
            return pty

    @staticmethod
    def _dispose(pty: PtyProcess, tree: bool = False) -> None:
        if tree:
            # 블로킹 확인 대기가 있어 닫기 작업 스레드에서 돌린다(호출자는 루프일 수 있다).
            begin_pty_close(pty, terminate=True, tree=True)
            return
        with contextlib.suppress(Exception):
            pty.terminate()
        with contextlib.suppress(Exception):
            pty.close()

    def _enqueue(self, op, args, payload_size=0) -> None:
        if self.closed:
            return
        cost = self._OP_COST + payload_size
        self._queue.append((op, args, cost))
        self._queued += cost
        if self._queued > self._QUEUE_LIMIT:
            while self._queued > self._QUEUE_LIMIT:
                self._queued -= self._queue.popleft()[2]
            if self._on_overflow is not None:
                report, self._on_overflow = self._on_overflow, None
                report()

    def write(self, data: bytes) -> None:
        if data:
            self._enqueue("write", (data,), len(data))

    def set_winsize(self, rows: int, cols: int, pixels=None) -> bool:
        self._enqueue("set_winsize", (rows, cols, pixels) if pixels else (rows, cols))
        return False

    def start_reader(self, loop, on_data: OnData, on_eof: OnEof) -> None:
        self._reader = (loop, on_data, on_eof)

    def stop_reader(self) -> None:
        self._reader = None

    def pause_reader(self) -> None:
        self._paused = True

    def resume_reader(self) -> None:
        self._paused = False

    def activate(self, pty: PtyProcess) -> None:
        if self._reader is not None:
            pty.start_reader(*self._reader)
            if self._paused:
                pty.pause_reader()
        while self._queue:
            op, args, cost = self._queue.popleft()
            self._queued -= cost
            with contextlib.suppress(OSError):
                getattr(pty, op)(*args)

    def terminate(self) -> None:
        self.close()

    kill = terminate

    def reap(self, *, block: bool = False) -> Optional[int]:
        return None

    def close(self) -> None:
        with self._lock:
            self.closed = True
            pty, self._result = self._result, None
            tree = self._tree
        self._queue.clear()
        self._queued = 0
        self._on_overflow = None
        self.stop_reader()
        if pty is not None:
            self._dispose(pty, tree)


# ─────────────────────────────────────────────────────────────────────────────
# Unix: pty.fork() + fcntl + add_reader
# ─────────────────────────────────────────────────────────────────────────────
class _UnixPty(PtyProcess):
    def __init__(self, argv, *, cols: int, rows: int, cwd, env):
        import pty

        self._fd = -1
        self.pid = -1
        self._loop = None
        self._on_data: Optional[OnData] = None
        self._on_eof: Optional[OnEof] = None
        self._reading = False

        pid, fd = pty.fork()
        if pid == 0:  # 자식: 프로그램으로 교체
            try:
                if cwd:
                    os.chdir(cwd)
            except OSError:
                pass
            child_env = dict(os.environ if env is None else env)
            try:
                os.execvpe(argv[0], list(argv), child_env)
            except Exception:
                os._exit(127)
        # 부모: master fd 를 쥔다.
        self.pid = pid
        self._fd = fd
        # close-on-exec: 이후 새 패널을 fork 할 때 자식 셸이 형제 패널들의 master fd 를
        # 상속해 fd 가 여러 프로세스에 살아남으면 패널 간 출력이 섞인다. 각 master 생성
        # 직후 CLOEXEC 를 걸어 다음 fork 의 자식이 어떤 형제 master 도 못 물려받게 한다.
        try:
            import fcntl
            flags = fcntl.fcntl(fd, fcntl.F_GETFD)
            fcntl.fcntl(fd, fcntl.F_SETFD, flags | fcntl.FD_CLOEXEC)
        except OSError:
            pass
        try:
            self.set_winsize(rows, cols)
        except OSError:
            pass
        os.set_blocking(fd, False)

    @classmethod
    def adopt(cls, fd: int, pid: int, *, cols: int, rows: int) -> "_UnixPty":
        """fork 없이 기존 fd+pid 를 감싸는 _UnixPty 를 만든다(재시작 후 fd 채택).

        re-exec 직전 넘길 fd 의 CLOEXEC 를 해제했으므로(서버 ⓐ), 여기서 다시 걸어
        §6 불변식(형제 패널 fd 누수 방지)을 복구한다. fd 는 상속돼 이미 열려 있다.
        """
        self = cls.__new__(cls)
        self._fd = fd
        self.pid = pid
        self._loop = None
        self._on_data = None
        self._on_eof = None
        self._reading = False
        try:
            import fcntl
            flags = fcntl.fcntl(fd, fcntl.F_GETFD)
            fcntl.fcntl(fd, fcntl.F_SETFD, flags | fcntl.FD_CLOEXEC)
        except OSError:
            pass
        try:
            self.set_winsize(rows, cols)
        except OSError:
            pass
        try:
            os.set_blocking(fd, False)
        except OSError:
            pass
        return self

    def fileno(self) -> int:
        return self._fd

    def start_reader(self, loop, on_data: OnData, on_eof: OnEof) -> None:
        self._loop = loop
        self._on_data = on_data
        self._on_eof = on_eof
        loop.add_reader(self._fd, self._readable)
        self._reading = True

    def _readable(self) -> None:
        import errno
        try:
            data = os.read(self._fd, DEFAULT_READ)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as e:
            # macOS/BSD 는 슬레이브(자식)가 끝나면 master 읽기에서 EIO 를 던진다 →
            # 정상 EOF 로 처리. 그 외 일시적 오류는 패널을 닫지 않고 무시한다.
            if e.errno == errno.EIO:
                self._fire_eof()
            return
        if not data:
            self._fire_eof()
            return
        if self._on_data:
            self._on_data(data)

    def _fire_eof(self) -> None:
        self.stop_reader()
        cb, self._on_eof = self._on_eof, None
        if cb:
            cb()

    def stop_reader(self) -> None:
        if self._reading and self._loop is not None:
            try:
                self._loop.remove_reader(self._fd)
            except (OSError, ValueError):
                pass
        self._reading = False

    def pause_reader(self) -> None:
        # stop_reader 와 달리 콜백(_on_data/_on_eof/_loop)을 보존해 resume 가능.
        if self._reading and self._loop is not None:
            try:
                self._loop.remove_reader(self._fd)
            except (OSError, ValueError):
                pass
            self._reading = False

    def resume_reader(self) -> None:
        if (not self._reading and self._loop is not None
                and self._on_data is not None and self._fd >= 0):
            self._loop.add_reader(self._fd, self._readable)
            self._reading = True

    # PTY 입력버퍼 포화(자식이 stdin 을 안 읽음) 시 잔여 write 가 쓰기 가능해질
    # 때까지 기다리는 총 상한(초). 병적 상황의 이벤트 루프 stall 을 막는 안전망 —
    # 초과하면 best-effort 로 남은 입력을 버린다(무한 블록보다 안전).
    _WRITE_DEADLINE = 2.0

    def write(self, data: bytes) -> None:
        """입력 fd 에 data **전체**를 쓴다. fd 가 논블로킹(set_blocking False)이라
        os.write 가 일부만 쓰거나 BlockingIOError(EAGAIN)/InterruptedError(EINTR)를
        낼 수 있다 — 큰 페이스트나 자식이 입력을 안 읽어 PTY 입력버퍼가 포화일 때
        입력이 조용히 잘리던 것(안정성 H1)을 막는다. 부분 write 는 잔여를 이어 쓰고,
        EAGAIN 은 select 로 쓰기 가능까지 짧게 기다려 재시도한다."""
        if not data:
            return
        mv = memoryview(data)
        off, total, deadline = 0, len(data), None
        while off < total:
            try:
                off += os.write(self._fd, mv[off:])
                continue
            except InterruptedError:        # EINTR — 즉시 재시도
                continue
            except BlockingIOError:         # EAGAIN — 버퍼 포화, 아래서 대기
                pass
            except OSError:
                return                      # fd 닫힘/끊김 — 조용히 중단(기존 거동)
            if deadline is None:
                deadline = time.monotonic() + self._WRITE_DEADLINE
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                return                      # 안전망: 병적 포화 — 잔여 버림
            try:
                select.select([], [self._fd], [], timeout)
            except (OSError, ValueError):
                return

    def set_winsize(self, rows: int, cols: int, pixels=None) -> None:
        import fcntl
        import termios
        from .protocol import pack_winsize
        xpix, ypix = pixels or (0, 0)
        fcntl.ioctl(self._fd, termios.TIOCSWINSZ, pack_winsize(rows, cols, xpix, ypix))

    def terminate(self) -> None:
        self._signal_group(_SIGHUP)

    def kill(self) -> None:
        self._signal_group(_SIGKILL)

    def tree_capable(self) -> bool:
        return True    # 셸 그룹 + 전경 작업 그룹 SIGHUP

    def kill_tree(self) -> Optional[bool]:
        """셸 그룹에 더해 **전경 작업 그룹**(셸이 띄운 앱)에도 SIGHUP(pytmux-722).
        작업 제어 셸은 앱을 제 그룹에 띄워 셸 그룹만 치면 앱이 남는다. SIGKILL 로
        시작하지 않는 까닭은 `_retire_pty` 와 같다(종료 훅 · fullscreenBootPending).
        확인 사살은 서버의 종전 길이 한다 — 여기서는 확인할 길이 없어 None."""
        with contextlib.suppress(OSError, ValueError):
            fg = os.tcgetpgrp(self._fd) if self._fd >= 0 else -1
            if fg > 0 and fg != os.getpgid(0):
                os.killpg(fg, _SIGHUP)
        self._signal_group(_SIGHUP)
        return None

    def _signal_group(self, sig: int) -> None:
        """자식 셸의 **프로세스 그룹**에 시그널. 자기 그룹은 절대 쏘지 않는다.

        `pty.fork()` 자식은 `setsid()` 로 자기 세션/그룹을 갖지만, **fork 가 부모에
        돌아온 뒤 자식이 setsid 를 끝내기 전까지의 창**에서는 아직 부모 그룹에 속한다.
        그 창에 `terminate()`/`kill()` 이 들어오면 `getpgid(자식)` 이 **내 그룹**을
        돌려주고, 종전 코드는 그대로 `killpg` 해서 **자기 자신을 죽였다**:
        서버 프로세스 그룹 전체가 SIGHUP/SIGKILL 을 맞는다(테스트에서는 러너와 그
        부모 셸까지 함께 사라져 "출력도 트레이스백도 없이 종료" 로 보였다 —
        2026-07-26 실측, 패널을 만들자마자 kill 하는 경로에서 간헐 재현).
        종전 가드 `self.pid < 0` 은 pid 0 도 통과시켜(=`getpgid(0)` 은 호출자 자신의
        그룹) 같은 자살을 한 번 더 열어 뒀다.

        처방: 대상 pgid 가 내 것과 같으면 그룹 대신 **그 pid 하나만** 겨눈다. 자식은
        정상적으로 죽고(레이스라 곧 setsid 를 마치더라도 시그널은 그 프로세스에
        전달된다) 우리는 안 죽는다. pid<=0 은 애초에 대상이 아니다.
        """
        if self.pid <= 0:
            return
        try:
            pgid = os.getpgid(self.pid)
        except (OSError, ProcessLookupError):
            return                      # 이미 거둬진 자식 — 보낼 곳이 없다
        try:
            if pgid == os.getpgid(0):
                os.kill(self.pid, sig)  # 내 그룹 → 그룹 금지, 자식 단독 타격
            else:
                os.killpg(pgid, sig)
        except (OSError, ProcessLookupError):
            pass

    def reap(self, *, block: bool = False) -> Optional[int]:
        # 0 도 제외한다 — `waitpid(0, …)` 은 '내 프로세스 그룹의 아무 자식'이라
        # 엉뚱한 자식을 거둬 그 소유자의 reap 을 굶긴다(_signal_group 과 같은 결).
        if self.pid <= 0:
            return None
        try:
            flags = 0 if block else os.WNOHANG
            pid, status = os.waitpid(self.pid, flags)
            if pid == 0:
                return None  # 아직 종료 안 됨(WNOHANG)
            return status
        except ChildProcessError:
            return None

    def close(self) -> None:
        # 리더가 걸린 채 fd 를 닫지 않는다(pytmux-776). 닫힌 fd 의 키가 루프 selector 맵에
        # 남으면, 같은 번호를 받은 다음 소켓의 `add_reader` 는 콜백만 바꾸고 커널
        # (kqueue/epoll)에는 등록하지 않아 그 소켓이 영원히 못 읽는다. 이미 뗐으면 무동작.
        self.stop_reader()
        if self._fd >= 0:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = -1


# ─────────────────────────────────────────────────────────────────────────────
# Windows: pywinpty(ConPTY) + 리더 스레드 펌프
# ─────────────────────────────────────────────────────────────────────────────
class _WinPty(PtyProcess):
    reflows_on_resize = True    # ConPTY 호스트(pytmux-1075)
    """ConPTY 백엔드 — **저수준 `winpty.PTY` 직접** 사용 + 리더-스레드 펌프(#1.1① 일부·#1.5).

    주의: #1.1②(멀티바이트 경계 손상)는 **미해결**이다 — 아래 멀티바이트 절 참조.

    과거엔 고수준 `winpty.PtyProcess` 를 썼는데, 그건 내부에 **자체 리더 스레드 +
    localhost 소켓**을 두고 ConPTY 바이트를 `str→소켓 bytes→str` 로 나르며, 우리
    리더가 그 위에서 다시 `str→bytes` 로 재인코딩했다(패널당 스레드 2개·소켓 1개 +
    트랜스코드 4회, §1.1①). 저수준 `winpty.PTY` 로 내려가면 그 여분 스레드·소켓·
    트랜스코드 홉이 사라지고(C 디코드 1 + 우리 인코드 1), 리더 스레드가 read 전에
    백프레셔 게이트(_resume_evt)를 확인해 #1.5(in-flight 64KB read 가 드레인 중 끼어듦)도
    완화된다 — 저수준 read 는 보통 ConPTY 화면 diff 단위(작음)라 청크가 작다(단, CJK
    플러드처럼 producer 가 리더를 앞지르면 read 가 32768B 상한까지 차며, 이때 §1.1②
    경계 손상이 난다).

    멀티바이트 경계 손상(§1.1② — **미해결, 실측 재현됨 2026-06-11**): 이전 주석은
    `PTY.read()` 가 "완결 디코드한 유효 str" 이라 경계 절단이 없다고 했으나 **틀렸다**.
    pywinpty 가 래핑하는 winpty-rs 의 `read()` 는 `ReadFile` 로 **최대 32768 바이트**를
    읽어 `MultiByteToWideChar(CP_UTF8)` 로 디코드하는데, **read 경계를 넘는 미완결
    멀티바이트를 carry 하지 않는다**(청크마다 독립 디코드). 따라서 CJK/이모지가 32768B
    경계에 걸리면 winpty-rs 가 우리에게 str 을 넘기기 전에 이미 U+FFFD 로 영구 손상한다.
    실측(office 박스): CJK 플러드 시 **연속 읽기에서도** U+FFFD 발생(348KB→24개, 696KB
    →50개; max 청크 ~11k자 ≈ 33KB > 32768). 손상은 winpty-rs 안에서 일어나 우리 층에서
    carry 로 복구 불가(이미 U+FFFD). pywinpty 의 `PTY.read()` 는 str 전용이고 conout
    핸들도 미노출이라 raw 바이트 우회가 불가능하다. **진짜 해결책 = ConPTY 를 직접
    소유**(ctypes CreatePseudoConsole + overlapped 명명 파이프로 raw 바이트 읽기 → 서버
    `vtparse.VTTokenizer` 의 incremental decoder 가 경계 carry, Unix 와 동일). 익명 CreatePipe
    로는 이 빌드에서 conhost 출력이 read 단에 도달하지 않아 winpty-rs 처럼 overlapped
    명명 파이프가 필요함을 실측 확인. 상세·진행은 docs/internal/IMPROVEMENT_OPPORTUNITIES.md §1.1.

    참고(검토 완료·기각, 2026-06-11): pywinpty `PTY(...,backend=1)` 의 **WinPTY agent
    백엔드**(콘솔 화면버퍼 스크랩)는 32KB 경계 CJK 손상은 피하지만 ① 아스트랄/이모지(서로게이트
    쌍)를 100% U+FFFD 로 파괴(`ReadConsoleOutputW` 셀당 WCHAR 1개 한계, AgentConfig 무관)하고
    ② 대량 플러드 스크롤백을 합쳐 CJK 도 일부만 포착(손실성 화면 모델)한다 — 순 열화라 쓰지
    않는다. 남은 진짜 후보는 번들 OpenConsole 경로 재현뿐(§1.1 (a)).

    write(§1.1③): `PTY.write` 는 str 만 받으므로 입력은 `bytes→utf-8 디코드` 한다 —
    정상 UTF-8(한글 붙여넣기 포함)은 무손실이고, **순수 비-UTF-8 raw 바이트 전송은
    pywinpty 한계상 불가**(라이브러리가 str 전용). 위 ConPTY 직접 소유 시 raw WriteFile
    로 함께 해소된다.

    종료(§1.2): close() 가 ConPTY 핸들을 드롭하면 **콘솔 hangup 이 attach 된 자식
    트리(셸+손주)를 정리**한다(실측 확인 — 고아 없음). terminate/kill 은 직접 자식
    셸을 TerminateProcess 로 즉시 내리고, 손주 정리는 close() 가 맡는다.
    """

    def __init__(self, argv, *, cols: int, rows: int, cwd, env):
        import shutil
        import subprocess
        from winpty import PTY  # 지연 import(POSIX 에 winpty 부재)

        self._pty = None
        self._loop = None
        self._on_data: Optional[OnData] = None
        self._on_eof: Optional[OnEof] = None
        self._reader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # 백프레셔용 게이트: set=읽기 허용(기본), clear=리더 스레드를 다음 read 전에
        # 멈춤(pause_reader). POSIX 의 remove_reader 와 같은 역할 — 대량 출력 드레인
        # 중(server._feed_drain) 더 읽지 않아 ConPTY 버퍼가 producer 를 막게 한다.
        self._resume_evt = threading.Event()
        self._resume_evt.set()
        self._eof_fired = False
        self._exit: Optional[int] = None

        # 고수준 PtyProcess.spawn 의 인자 구성을 그대로 재현: argv[0] 을 PATH 에서
        # 해석하고, 나머지를 cmdline 으로, env 는 "K=V\0...\0" 문자열로 넘긴다.
        appname = shutil.which(argv[0]) or argv[0]
        # cmd.exe + 사용자 명령 꼴(`proc.is_cmd_raw_argv`)은 꼬리를 날것으로(pytmux-1077).
        from . import proc as _proc
        if _proc.is_cmd_raw_argv(list(argv)):
            cmdline = " " + " ".join(argv[1:])
        else:
            cmdline = (" " + subprocess.list2cmdline(list(argv[1:]))
                       if len(argv) > 1 else None)
        env_str = None
        if env is not None:
            env_str = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0"

        self._pty = PTY(max(1, cols), max(1, rows))  # 주의: (cols, rows) 순서
        if cmdline is None:
            self._pty.spawn(appname, cwd=cwd, env=env_str)
        else:
            self._pty.spawn(appname, cmdline=cmdline, cwd=cwd, env=env_str)
        self.pid = self._pty.pid

    def start_reader(self, loop, on_data: OnData, on_eof: OnEof) -> None:
        self._loop = loop
        self._on_data = on_data
        self._on_eof = on_eof
        self._reader = threading.Thread(
            target=self._read_loop, name=f"conpty-{self.pid}", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        pty = self._pty
        while not self._stop.is_set():
            # 백프레셔: pause_reader 로 게이트가 닫히면 드레인이 끝날 때까지 read 를
            # 멈춘다(게이트를 read *전에* 확인하므로 일시정지 중엔 read 가 아예 안 일어남
            # — POSIX remove_reader 와 동치). stop_reader/close 가 게이트+_stop 으로 깨운다.
            if not self._resume_evt.is_set():
                self._resume_evt.wait()
                if self._stop.is_set():
                    break
            try:
                # blocking=True: 데이터 올 때까지 블록(유휴 CPU 0). 저수준 read 는
                # ConPTY 화면 diff 단위라 청크가 작아, in-flight read 1건이 드레인에
                # 끼어들어도 무해·유한(#1.5). cancel_io()/EOF 는 WinptyError 로 깨운다.
                s = pty.read(blocking=True)
            except Exception:  # WinptyError(EOF/닫힘/cancel_io) 등 — 정리로 본다
                break
            if not s:
                if not pty.isalive():
                    break
                continue
            # winpty C 레이어가 완결 디코드한 유효 str → utf-8 인코드는 무손실.
            b = s.encode("utf-8", "replace")
            loop = self._loop
            if loop is not None:
                loop.call_soon_threadsafe(self._deliver, b)
        # EOF: 루프 스레드에서 콜백을 직접 부르지 않고 이벤트 루프로 넘긴다.
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._fire_eof)

    def _deliver(self, b: bytes) -> None:
        if not self._stop.is_set() and self._on_data:
            self._on_data(b)

    def _fire_eof(self) -> None:
        if self._eof_fired:
            return
        self._eof_fired = True
        cb, self._on_eof = self._on_eof, None
        if cb and not self._stop.is_set():
            cb()

    def stop_reader(self) -> None:
        self._stop.set()       # daemon 스레드는 다음 read/EOF 에서 빠져나감
        self._resume_evt.set()  # 백프레셔로 멈춰 있던 리더를 깨워 _stop 을 보게 한다
        self._cancel_read()     # 블로킹 read 를 깨워 즉시 빠져나가게 한다

    def pause_reader(self) -> None:
        # 리더 스레드를 다음 read 전에 멈춰 ConPTY 버퍼가 백프레셔하게 한다(메모리
        # 폭증·이벤트 루프 플러딩 방지). POSIX _UnixPty.pause_reader(remove_reader)와
        # 동일 의도. 과거 Windows 는 base no-op 이라 드레인 중에도 리더가 계속 읽어
        # _feedbuf 가 무한정 커지고 loop 가 _deliver 콜백으로 포화됐다(§10 ②).
        self._resume_evt.clear()

    def resume_reader(self) -> None:
        self._resume_evt.set()

    def _cancel_read(self) -> None:
        """진행 중인 블로킹 read 를 취소해 리더 스레드를 깨운다(best-effort)."""
        pty = getattr(self, "_pty", None)  # __new__ 인스턴스(테스트) 안전
        if pty is not None:
            try:
                pty.cancel_io()
            except Exception:
                pass

    def write(self, data: bytes) -> None:
        # PTY.write 는 str 전용 → bytes 를 utf-8 디코드(§1.1③ 멀티바이트 주의).
        pty = self._pty
        if pty is None:
            return
        try:
            pty.write(data.decode("utf-8", "replace"))
        except Exception:
            pass  # 이미 닫힘/죽음 — 무해(연결 끊긴 정상 경로)

    def set_winsize(self, rows: int, cols: int, pixels=None) -> bool:
        pty = self._pty          # pixels: ConPTY 에는 픽셀 칸이 없다(버린다)
        if pty is None:
            return False
        try:
            pty.set_size(max(1, cols), max(1, rows))  # 주의: (cols, rows) 순서
        except Exception:
            return False
        return True

    # NOTE(#28): 아래 정리 경로의 광역 `except Exception` 은 의도적이다 — pywinpty 는
    # OSError 가 아닌 자체 `winpty.WinptyError` 를 던질 수 있어, 좁히면 종료/정리 중
    # 그 예외가 새어 teardown 을 깨뜨린다. 정리 경로라 best-effort 로 삼킨다.
    def _terminate_child(self) -> None:
        """직접 자식 셸을 즉시 종료(TerminateProcess). 손주는 close() 의 콘솔
        hangup 이 정리한다(§1.2). Windows 엔 콘솔 외부에서 보낼 graceful 시그널이
        없어 graceful/force 가 사실상 동일하다."""
        if self.pid and self.pid > 0:
            try:
                import signal
                os.kill(self.pid, signal.SIGTERM)  # Windows: TerminateProcess
            except (OSError, ProcessLookupError, ValueError):
                pass

    def terminate(self) -> None:
        self._terminate_child()

    def kill(self) -> None:
        self._terminate_child()

    def reap(self, *, block: bool = False) -> Optional[int]:
        # Windows 프로세스는 좀비가 없어(회수 불필요) 생존/종료코드만 본다. close()
        # 후엔 _pty 가 없으니 pid 로 종료를 기다린다(WaitForSingleObject — 효율적).
        if block and self.pid and self.pid > 0:
            try:
                from . import proc
                proc._win_wait_dead(self.pid, 5.0)
            except Exception:
                pass
        pty = self._pty
        if pty is None:
            return self._exit
        try:
            if pty.isalive():
                return None
            return pty.get_exitstatus()
        except Exception:
            return self._exit

    def close(self) -> None:
        self._stop.set()
        self._resume_evt.set()  # 멈춘 리더를 깨워 빠져나가게 한다(teardown 교착 방지)
        pty, self._pty = self._pty, None
        if pty is not None:
            try:
                self._exit = pty.get_exitstatus()
            except Exception:
                pass
            self._cancel_read_on(pty)  # 블로킹 read 깨우기
        # pty 로컬 참조가 소멸하고 리더 스레드의 지역 ref 도 빠져나가면 refcount=0 →
        # Cython __dealloc__ 가 pseudoconsole 을 해제 → 콘솔 hangup 으로 attach 된
        # 자식 트리(셸+손주)가 종료된다(§1.2 — 고아 방지, 실측 확인).

    @staticmethod
    def _cancel_read_on(pty) -> None:
        try:
            pty.cancel_io()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Windows: 직접 소유 ConPTY(raw 바이트) — §1.1② 멀티바이트 손상 해결
# ─────────────────────────────────────────────────────────────────────────────
class _OwnedConPty(PtyProcess):
    reflows_on_resize = True    # ConPTY 호스트(pytmux-1075)
    """우리가 직접 소유하는 ConPTY 백엔드 — **raw 바이트** 입출력으로 §1.1②(멀티바이트
    경계 손상)·§1.1③(비-UTF-8 write 손상)을 동시에 해결한다.

    `conpty._ConPty`(ctypes `CreatePseudoConsole`)가 의사 콘솔을 소유하고 우리 파이프로
    raw 바이트를 읽고 쓴다. pywinpty(`_WinPty`)와 달리 **read 경로에서 디코드를 전혀 하지
    않는다** — winpty-rs 가 ReadFile 청크마다 carry 없이 `MultiByteToWideChar` 하던 손상
    원점을 우회한다. 받은 raw 바이트는 서버 feed 경로(`vtparse.VTTokenizer`)의 영속 incremental
    decoder 가 경계 carry 해 Unix PTY 와 동일하게 무손상으로 처리된다.

    리더 모델은 `_WinPty` 와 동일(Proactor 가 콘솔 핸들에 add_reader 불가 → 전용 스레드가
    블로킹 read 후 `call_soon_threadsafe` 로 이벤트 루프에 펌프). `close()` 가
    `ClosePseudoConsole` 로 conhost 를 내리면 출력 쓰기단이 닫혀 블로킹 read 가 EOF(0)로
    빠져나오므로 별도 취소가 필요 없다.

    파이프는 동기 명명 파이프(128KB 버퍼) — write 는 keystroke·중소 paste 는 블로킹 없이
    들어가고, 버퍼를 넘는 대량 paste 버스트만 conhost 드레인까지 블록할 수 있다(opt-in 한계).
    """

    _close_lock = threading.Lock()
    _close_done = None
    _close_tree = False
    _reader = None
    # 셸이 스스로 끝난 해체가 Job 핸들을 남긴 의사 콘솔(pytmux-727 갈래 2) — 유예 동안만.
    _kept_cp = None
    tree_result = None

    def __init__(self, argv, *, cols: int, rows: int, cwd, env):
        from . import conpty

        self._close_lock = threading.Lock()
        self._close_done = None
        self._cp = None
        self._loop = None
        self._on_data: Optional[OnData] = None
        self._on_eof: Optional[OnEof] = None
        self._reader: Optional[threading.Thread] = None
        self._watcher: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # 백프레셔 게이트(_WinPty 와 동일): set=읽기 허용(기본), clear=다음 read 전에 멈춤.
        self._resume_evt = threading.Event()
        self._resume_evt.set()
        self._eof_fired = False
        self._exit: Optional[int] = None

        # 워밍 풀(§6A): 미리 만든 의사콘솔이 있으면 꺼내 요청 크기로 resize 후 셸을
        # attach 한다 — CreatePseudoConsole(OpenConsole 호스트 spawn ~90ms)을 건너뛰어
        # 새 탭 비용이 ~절반. cwd/argv 는 여기서 주므로 풀 객체는 내용 무관해 안전하다.
        # 풀이 비었거나 꺼져 있으면 종전대로 새로 만든다. 어느 쪽이든 비동기 리필을
        # 트리거해 다음 spawn 이 적중하게 한다.
        cp = conpty._pool_take()
        if cp is not None:
            cp.resize(max(1, cols), max(1, rows))
        else:
            cp = conpty._ConPty(max(1, cols), max(1, rows))
        conpty._pool_refill_async()
        try:
            cp.spawn(list(argv), cwd=cwd, env=env)
        except BaseException:
            # H3: spawn(CreateProcessW 등) 실패 시 cp(HPCON + conin/conout 파이프 +
            # OpenConsole 호스트)를 닫아 핸들/프로세스 누수를 막는다. self._cp 가 아직
            # 미설정이라 close() 정리 경로가 안 닿으므로 여기서 직접 회수한다.
            try:
                cp.close()
            except Exception:
                pass
            raise
        self._cp = cp
        self.pid = cp.pid

    def start_reader(self, loop, on_data: OnData, on_eof: OnEof) -> None:
        with self._close_lock:
            if self._close_done is not None or self._reader is not None:
                return
            self._loop = loop
            self._on_data = on_data
            self._on_eof = on_eof
            self._reader = threading.Thread(
                target=self._read_loop, name=f"owned-conpty-{self.pid}", daemon=True)
            self._reader.start()
            # A dead child does not produce pipe EOF while conhost is still alive.
            self._watcher = threading.Thread(
                target=self._watch_exit, name=f"owned-conpty-wait-{self.pid}", daemon=True)
            self._watcher.start()

    def _watch_exit(self) -> None:
        """자식 프로세스 종료를 기다렸다가 ConPTY 를 hangup 해 블로킹 read 를 EOF 로
        깨운다(_WinPty 가 pywinpty isalive 폴백으로 공짜로 얻는 자식-종료 감지를 owned
        에도 부여). `cp.wait` 는 WaitForSingleObject 타임아웃이라 살아있는 동안 유휴
        CPU 0 으로 대기하고, 종료되면 종료코드(≠None)를 돌려준다. 정상 teardown
        (stop_reader/close 가 _stop set)일 땐 그쪽이 read 를 깨우므로 관여하지 않는다."""
        cp = self._cp
        if cp is None:
            return
        while not self._stop.is_set():
            try:
                ec = cp.wait(_OWNED_EXIT_POLL_MS)
            except OSError:
                ec = None
            if ec is not None:
                break                       # 자식 종료 감지
        if self._stop.is_set():
            return                          # teardown 경로가 이미 처리
        self._exit = ec
        self.begin_close(natural=True)

    def _read_loop(self) -> None:
        cp = self._cp
        while True:
            self._resume_evt.wait()
            try:
                data = cp.read(_OWNED_READ_CHUNK)
            except OSError:
                break
            if not data:
                break
            # 자식이 스스로 끝난 닫기(natural)는 마지막 출력을 그대로 건넨다. 명시적
            # 닫기(_stop)만 남은 출력을 버리며 파이프를 비운다.
            if not self._stop.is_set():
                self._post(self._deliver, data)
        if not self._stop.is_set():
            self._post(self._fire_eof)

    def _post(self, fn, *args) -> None:
        """리더 스레드 → 이벤트 루프로 콜백 전달. teardown 중 루프가 이미 닫혔으면
        (call_soon_threadsafe 가 RuntimeError) 조용히 버린다 — daemon 리더가 블로킹
        read 에서 늦게 깨어 닫힌 루프에 post 하는 정상적 경쟁이라 스택트레이스가
        무의미하다(테스트 teardown 노이즈 + 진짜 오류 가림)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass   # is_closed 체크와 호출 사이의 TOCTOU 경쟁

    def _deliver(self, b: bytes) -> None:
        if not self._stop.is_set() and self._on_data:
            self._on_data(b)

    def _fire_eof(self) -> None:
        if self._eof_fired:
            return
        self._eof_fired = True
        cb, self._on_eof = self._on_eof, None
        if cb and not self._stop.is_set():
            cb()

    def stop_reader(self) -> None:
        # Detach callbacks and stop the watcher while continuing to drain the pipe.
        with self._close_lock:
            self._stop.set()
            self._resume_evt.set()

    def pause_reader(self) -> None:
        with self._close_lock:
            if self._close_done is None and not self._stop.is_set():
                self._resume_evt.clear()

    def resume_reader(self) -> None:
        self._resume_evt.set()

    def write(self, data: bytes) -> None:
        cp = self._cp
        if cp is None:
            return
        try:
            cp.write(data)   # raw 바이트(§1.1③ — 디코드/재인코드 없음)
        except OSError:
            pass

    def set_winsize(self, rows: int, cols: int, pixels=None) -> bool:
        cp = self._cp            # pixels: ConPTY 에는 픽셀 칸이 없다(버린다)
        if cp is None:
            return False
        try:
            # 주의: (cols, rows) 순서. 적용 여부는 탭 전환 증거(710)가 쓴다.
            return cp.resize(cols, rows) is not False
        except OSError:
            return False

    def terminate(self) -> None:
        cp = self._cp
        if cp is not None:
            cp.terminate()

    def kill(self) -> None:
        cp = self._cp
        if cp is not None:
            cp.terminate()   # Windows 엔 graceful/force 구분이 없음

    @property
    def forwards_queries(self) -> bool:
        """의사 콘솔이 밝힌 값(번들 OpenConsole = True · `conpty._ConPty.forwards_queries`)."""
        cp = self._cp
        return cp is not None and getattr(cp, "forwards_queries", False) is True

    def _tree_cp(self):
        """tree 닫기에 쓸 의사 콘솔 — 살아 있는 것, 없으면 셸이 스스로 끝난 해체가 Job
        핸들을 남겨 둔 것(pytmux-727 갈래 2 · 유예 동안만)."""
        cp = self._cp
        return cp if cp is not None else self._kept_cp

    def tree_capable(self) -> bool:
        cp = self._tree_cp()
        try:
            return bool(cp is not None and cp.has_job())
        except Exception:
            return False

    def kill_tree(self) -> Optional[bool]:
        cp = self._tree_cp()
        if cp is None:
            return None
        self.tree_result = cp.kill_tree()
        return self.tree_result

    def release_kept_job(self) -> None:
        """자연 해체가 남긴 Job 핸들을 놓는다(유예 타이머 · tree 격상 뒤 · pytmux-727)."""
        with self._close_lock:
            cp, self._kept_cp = self._kept_cp, None
        if cp is not None:
            with contextlib.suppress(Exception):
                cp.release_job()

    def reap(self, *, block: bool = False) -> Optional[int]:
        cp = self._cp
        if cp is None:
            return self._exit
        try:
            return cp.wait(5000) if block else cp.exit_code()
        except OSError:
            return self._exit

    def begin_close(self, *, natural=False, terminate=False, tree=False) -> Future:
        """Start teardown once and share its completion with every caller."""
        with self._close_lock:
            if not natural:
                self._stop.set()
            if self._close_done is not None:
                first = self._close_done
                if not tree or self._close_tree:
                    return first
                # 격상(pytmux-727): 자연 해체가 먼저 돌고 있다 — Job 핸들이 닫히기 전에
                # Job 종료를 수행한다(핸들 닫기는 _proc_lock 아래라 kill_tree 와 직렬).
                self._close_tree = True
                done = self._close_done = Future()
                # 자연 해체가 이미 끝났으면 `_cp` 는 없고 남겨 둔 Job 이 있다(갈래 2).
                cp = self._tree_cp()
            else:
                self._close_tree = tree
                done = self._close_done = Future()
                self._resume_evt.set()
                first = cp = None
        if first is None:
            _start_close_worker(done, lambda: self._close(terminate, tree, natural),
                                "owned-conpty-close")
            return done

        def escalate():
            # ★ 결과는 언제나 bool 이다(pytmux-727): 끝낼 Job 이 없거나(유예 지남 · Job
            #   배정 실패) 확인을 못 하면 False = «셸만 끝났다» — None 으로 두면 host 가
            #   «확인 못 함» 으로 회신해 서버가 알림 없이 넘어간다(조용한 강등).
            r = None
            if cp is not None:
                with contextlib.suppress(Exception):
                    r = cp.kill_tree()
            self.tree_result = r if isinstance(r, bool) else False
            try:
                first.result()
            finally:
                self.release_kept_job()   # 끝냈으니 더 쥘 까닭이 없다

        _start_close_worker(done, escalate, "owned-conpty-close-tree")
        return done

    def close(self) -> None:
        self.begin_close().result()
        self._reader = self._watcher = None

    def _close(self, terminate: bool, tree: bool = False, natural: bool = False) -> None:
        cp = self._cp
        # 셸이 스스로 끝난 해체(natural)는 Job 핸들을 유예 동안 남긴다(pytmux-727 갈래 2) —
        # 서버가 그 종료를 보기 전에 보낸 close-tab 이 뒤늦게 와도 손자까지 끝내게.
        keep = False
        if natural and not tree and cp is not None and hasattr(cp, "release_job"):
            with contextlib.suppress(Exception):
                keep = bool(cp.has_job())
        if tree and cp is not None:
            # 앱·셸·손자 전부(패널 Job) — 그 뒤 의사 콘솔 해체는 종전 길 그대로.
            with contextlib.suppress(Exception):
                self.tree_result = cp.kill_tree()
        elif terminate:
            with contextlib.suppress(Exception):
                self.terminate()
        reader = self._reader
        if cp is not None and reader is None:
            # Spawns can be discarded before their callbacks have been attached.
            reader = threading.Thread(target=self._read_loop, daemon=True)
            reader.start()

        def join_io():
            for thread in (reader, self._watcher):
                if thread is not None:
                    thread.join()

        try:
            if cp is None:
                join_io()
            elif hasattr(cp, "close_with_reader"):
                if keep:
                    cp.close_with_reader(join_io, keep_job=True)
                else:
                    cp.close_with_reader(join_io)
            else:
                # Lightweight backends can close their pipe without native handles.
                try:
                    cp.close()
                finally:
                    join_io()
        finally:
            if cp is not None and self._exit is None:
                self._exit = getattr(cp, "_exit", None)
            if keep:
                # `_cp` 를 비우기 **전에** 남긴다 — 그 사이에 오는 격상이 둘 다 못 보는 틈이 없게.
                self._kept_cp = cp
                timer = threading.Timer(REAPED_TREE_GRACE, self.release_kept_job)
                timer.daemon = True
                timer.start()
            self._cp = None

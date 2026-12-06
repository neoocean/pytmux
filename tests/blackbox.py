"""블랙박스 하니스(pytmux-780 2단계) — 서버를 **별 프로세스**로 띄우고 소켓으로만 말한다.

# 왜 `harness.running_server` 가 아닌가

`harness.running_server` 는 서버를 **같은 프로세스의 asyncio 태스크**로 돌린다. 그래서 시험이
`srv.ensure_default_session()`·`pane.feed()` 처럼 서버 내부를 직접 만지고, 서버를 다시 쓰면
(다른 언어·다른 구조) 그 시험들이 통째로 못 돈다. 이 모듈은 반대로 **와이어 프로토콜과 CLI 만**
쓴다 — 같은 시험이 미래의 서버 재작성에도 그대로 돌아야 한다는 것이 목표다.

# 이 모듈이 서버 내부를 건드리는 유일한 자리 (교체 대상)

  · `pytmuxlib.ipc` / `pytmuxlib.protocol` — **프레이밍·코덱·토큰 읽기** 한 층뿐이다(아래
    `_wire_*` 와 `ipc.*` 호출). 이게 이 파일에서 pytmuxlib 에 닿는 전부이고, 서버 재작성 뒤에는
    같은 길이-프리픽스 JSON 프레임을 다시 구현해 이 층만 바꾸면 된다.
  · 서버 기동/종료는 CLI(`pytmux.py start-server` / `kill-server --yes`)로 한다.

# 격리 (사용자의 라이브 서버·실 상태를 못 건드리게)

`PYTMUX_HOME`(스크래치) · `PYTMUX_CONFIG`(실제로 만든 빈 파일) · `XDG_STATE_HOME`(issue-context.key,
pytmux-777) · `PYTMUX_NO_DB_MIGRATE` · `PYTMUX_TOKEN_SYNC_URL`(닿지 않는 주소) · `PYTMUX_TOKENS_DB`
· `PYTMUX_CAPTURE_DIR` · `PYTMUX_PTY_HOST=0` · `ZDOTDIR`/`HISTFILE`(셸 히스토리) · `NO_COLOR` 제거.
⛔ 띄우기 **전에** `ipc.default_state_dir()` 이 스크래치 안인지 묻는다(driver `_assert_isolated`).
정리는 `kill-server --yes` 후 남은 것을 **상태 디렉터리의 pid 파일로만** 죽인다 — 이름 매칭 금지.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# ── 교체 대상 층: 와이어 프레이밍·코덱 (서버 내부가 아니다) ──────────────────────
from pytmuxlib import ipc as _wire_ipc                          # noqa: E402
from pytmuxlib.protocol import (PROTO_VERSION as _WIRE_PROTO,   # noqa: E402
                                read_msg as _wire_read,
                                write_msg as _wire_write)

PYTMUX_PY = os.path.join(_ROOT, "pytmux.py")


class BlackboxError(RuntimeError):
    pass


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


class Client:
    """소켓 클라이언트 하나. `hello` 를 보내고 프레임을 읽는다."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.seen: list = []        # 지금까지 받은 모든 프레임(시간순)

    async def send(self, obj: dict):
        await _wire_write(self.writer, obj)

    async def send_input(self, text: str):
        """활성 패널에 키 입력을 보낸다(= 사용자가 친다)."""
        import base64
        await self.send({"t": "input",
                         "data": base64.b64encode(text.encode()).decode()})

    async def pump(self, seconds: float = 0.2) -> list:
        """`seconds` 동안 도착한 프레임을 `seen` 에 쌓고 새 것만 돌려준다."""
        new = []
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                msg = await asyncio.wait_for(_wire_read(self.reader), left)
            except asyncio.TimeoutError:
                break
            if msg is None:
                break
            new.append(msg)
        self.seen.extend(new)
        return new

    async def wait_for(self, pred, timeout: float = 10.0, step: float = 0.15):
        """`pred(msg)` 가 참인 프레임이 올 때까지 폴링. 이미 받은 것도 본다(마지막 것을 돌려줌).
        못 오면 None(호출부가 단언한다)."""
        end = time.monotonic() + timeout
        while True:
            hits = [m for m in self.seen if pred(m)]
            if hits:
                return hits[-1]
            if time.monotonic() >= end:
                return None
            await self.pump(step)

    async def quiet(self, quiet_for: float = 1.0, cap: float = 8.0) -> list:
        """`quiet_for` 초 동안 새 프레임이 없을 때까지 읽는다(\"안 온다\" 단언용 · 상한 `cap`)."""
        got, last = [], time.monotonic()
        end = last + cap
        while time.monotonic() < end:
            new = await self.pump(0.15)
            if new:
                got.extend(new)
                last = time.monotonic()
            elif time.monotonic() - last >= quiet_for:
                break
        return got

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass


class BlackboxServer:
    def __init__(self):
        # AF_UNIX 경로 한계(104B) 때문에 짧은 /tmp 아래에 만든다(macOS TMPDIR 은 길다).
        base = "/tmp" if os.name != "nt" else None
        self.home = tempfile.mkdtemp(prefix="pbb-", dir=base)
        self.config = os.path.join(self.home, "config")
        with open(self.config, "w", encoding="utf-8") as f:
            f.write("# blackbox 하니스가 만든 빈 설정 파일\n")
        self._aux = tempfile.mkdtemp(prefix="pbb-aux-", dir=base)
        self.env = self._make_env()
        self._saved: dict = {}
        self.endpoint: str | None = None
        self.clients: list[Client] = []

    # ── 환경 ─────────────────────────────────────────────────────────────
    def _make_env(self) -> dict:
        e = dict(os.environ)
        e.pop("NO_COLOR", None)
        e.pop("PYTMUX", None)
        e.pop("LC_PYTMUX", None)
        e.update({
            "PYTMUX_HOME": self.home,
            "PYTMUX_CONFIG": self.config,
            "XDG_STATE_HOME": os.path.join(self._aux, "state"),   # issue-context.key (pytmux-777)
            "PYTMUX_NO_DB_MIGRATE": "1",
            "PYTMUX_TOKEN_SYNC_URL": "https://127.0.0.1:9",       # 닿지 않는 주소
            "PYTMUX_TOKENS_DB": os.path.join(self._aux, "tokens.db"),
            "PYTMUX_CAPTURE_DIR": os.path.join(self._aux, "captures"),
            "PYTMUX_PTY_HOST": "0",
            "ZDOTDIR": self._aux, "HISTFILE": os.devnull, "SAVEHIST": "0",
            "SHELL": "/bin/sh", "PS1": "$ ",
        })
        os.makedirs(e["XDG_STATE_HOME"], exist_ok=True)
        if os.name == "nt":
            e["LOCALAPPDATA"] = self._aux
        return e

    @property
    def state_dir(self) -> str:
        return os.path.join(self.home, "state")

    def _assert_isolated(self):
        """⛔ 「무엇을 세웠나」가 아니라 「어디에 쓸 것인가」를 묻는다(pytmux-508)."""
        saved = {k: os.environ.get(k) for k in self.env}
        try:
            os.environ.update(self.env)
            state = _wire_ipc.default_state_dir()
            ep = _wire_ipc.default_endpoint()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        if not _inside(state, self.home):
            raise BlackboxError(f"격리 실패 — 상태 디렉터리가 스크래치 밖이다: {state} (home={self.home}). "
                                "서버를 띄우지 않았다.")
        return ep

    # ── 수명 ─────────────────────────────────────────────────────────────
    def _cli(self, *args, timeout=30):
        return subprocess.run([sys.executable, PYTMUX_PY, *args], env=self.env,
                              capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)

    async def start(self):
        self.endpoint = self._assert_isolated()
        r = await asyncio.get_running_loop().run_in_executor(
            None, lambda: self._cli("start-server", timeout=60))
        if r.returncode != 0:
            raise BlackboxError("start-server 실패 rc=%s\n%s\n%s" % (r.returncode, r.stdout, r.stderr))

    def server_pids(self) -> list[int]:
        """이 홈의 상태 디렉터리에 게시된 pid 들(서버·pty-host). 전역 프로세스 목록은 안 본다."""
        pids = []
        try:
            names = os.listdir(self.state_dir)
        except OSError:
            return pids
        for n in names:
            if n.endswith(".pid"):
                try:
                    with open(os.path.join(self.state_dir, n), encoding="ascii") as f:
                        pids.append(int(f.read().strip()))
                except (OSError, ValueError):
                    pass
        return pids

    def pidfiles(self) -> list[str]:
        try:
            return [n for n in os.listdir(self.state_dir) if n.endswith(".pid")]
        except OSError:
            return []

    async def connect(self, caps=None, cols=80, rows=24) -> Client:
        token = _wire_ipc.read_token(self.endpoint)
        reader, writer = await _wire_ipc.open_connection(self.endpoint)
        hello = {"t": "hello", "proto": _WIRE_PROTO, "cols": cols, "rows": rows, "token": token}
        if caps is not None:
            hello["caps"] = caps if isinstance(caps, str) else list(caps)   # str = 잘못된 caps 시험용
        await _wire_write(writer, hello)
        c = Client(reader, writer)
        self.clients.append(c)
        return c

    def error_log_tracebacks(self) -> list[str]:
        """`<state>/*.error.log` · `*.client.crash.log` 의 트레이스백(만능 가드)."""
        out = []
        try:
            names = os.listdir(self.state_dir)
        except OSError:
            return out
        for n in names:
            if n.endswith(".error.log") or n.endswith(".client.crash.log"):
                try:
                    with open(os.path.join(self.state_dir, n), encoding="utf-8", errors="replace") as f:
                        txt = f.read()
                except OSError:
                    continue
                if "Traceback" in txt:
                    out.append(f"{n}: {txt[-1500:]}")
        return out

    def stop(self) -> list[int]:
        """`kill-server --yes` → 남은 것은 **pid 파일의 pid 로만** 죽인다. 남은 pid 목록을 돌려준다."""
        for c in self.clients:
            c.close()
        try:
            self._cli("kill-server", "--yes", timeout=30)
        except Exception:
            pass
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self._alive(self.server_pids()):
            time.sleep(0.1)
        for pid in self._alive(self.server_pids()):
            try:
                os.kill(pid, signal.SIGKILL if os.name != "nt" else signal.SIGTERM)
            except OSError:
                pass
        time.sleep(0.2)
        return self._alive(self.server_pids())

    @staticmethod
    def _alive(pids):
        out = []
        for p in pids:
            try:
                os.kill(p, 0)
                out.append(p)
            except OSError:
                pass
        return out

    def cleanup(self):
        for d in (self.home, self._aux):
            shutil.rmtree(d, ignore_errors=True)


@asynccontextmanager
async def blackbox_server(allow_errors: bool = False):
    """`async with blackbox_server() as bb:` — 별 프로세스 서버 + 소켓 클라 팩토리.

    끝에서 서버를 내리고, 남은 pid 가 있으면 실패, error.log 에 트레이스백이 있으면 실패한다
    (`allow_errors=True` 는 의도적으로 예외를 내는 시험 전용)."""
    if os.name == "nt":
        from run import skip
        skip("blackbox 하니스는 아직 Unix 전용(Windows 는 TCP 포트파일 경로 미검증)")
    bb = BlackboxServer()
    err = None
    try:
        await bb.start()
        yield bb
    except BaseException as e:
        err = e
        raise
    finally:
        tb = bb.error_log_tracebacks()
        left = bb.stop()
        bb.cleanup()
        if err is None:
            if left:
                raise AssertionError(f"서버 정리 뒤에도 pid 가 남았다: {left}")
            if tb and not allow_errors:
                raise AssertionError("서버가 예외를 로그로만 삼켰다:\n" + "\n".join(tb))

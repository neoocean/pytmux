"""블랙박스 하니스 — **서버 실행 명령을 인자로 받는** 판(pytmux-780 4단계).

`tests/blackbox.py`(2단계)는 서버를 `sys.executable pytmux.py` 로만 띄웠고 Windows 는 건너뛰었다
(지금은 그 `blackbox_server` 가 이 모듈의 `cmd_server` 로 접혔다 — pytmux-780 후속).
이 모듈은 그 위에 얹어(새로 짓지 않는다 — `BlackboxServer`·`Client` 를 물려받는다) 세 가지를 더한다.

  ⑴ **서버 실행 명령이 인자다.** `cmd_server(server_cmd=[...])` 또는 환경변수
     `PYTMUX_BLACKBOX_SERVER`(JSON 배열 또는 셸 낱말). 그 명령은 CLI 하위명령
     `start-server` · `kill-server --yes` · `ls` 와 머리 옵션 `--socket <엔드포인트>` 를
     알아야 한다 — 이것이 «다른 구현을 같은 시험에 꽂는» 계약의 전부다. 뮤테이션 반증도 이
     자리를 쓴다: 저장소를 스크래치에 복사해 한 줄을 고치고 그 사본의 `pytmux.py` 를 서버 명령으로
     준다(`scripts/blackbox_mutants.py`).
  ⑵ **Windows 에서 돈다.** 종전 하니스의 `_alive` 는 `os.kill(pid, 0)` 인데 Windows 에서 그것은
     «살아 있나» 가 아니라 `TerminateProcess` 다. 여기서는 `qa/env.py` 의 `_alive`
     (`proc.is_alive` = 정확 pid 대조)와 `HomeSlot._still_ours`(명령줄 + 생성 시각 신원 확인)를
     그대로 쓴다.
  ⑶ **한 홈에 이름 붙은 엔드포인트 여럿**(`start_peer(name)`) — 페더레이션(서버 둘)과
     엔드포인트 퇴거(같은 이름에 두 번째 주인) 시험용.

# 격리 · 정리 (루트 CLAUDE.md ⛔)

격리는 `BlackboxServer` 와 같다 — `PYTMUX_HOME` 까지 세우고 **띄우기 전에**
`ipc.default_state_dir()` 이 스크래치 안인지 묻는다(`_assert_isolated`). 여기에
`PYTMUX_CLAUDE_USAGE_API=0`·`PYTMUX_CLAUDE_USAGE_PROBE=0`(qa/env.py 와 같은 줄 · pytmux-841)을 더한다.
정리는 `kill-server --yes`(엔드포인트마다) → 남은 것은 **이 홈의 pid 파일에서 본 적이 있는 pid**
만, 그것도 `_still_ours` 로 신원을 확인한 뒤에만 죽인다. 이름 매칭은 한 줄도 없다.
판정도 스코프 안에서 한다 — `left_pids()` 는 우리가 본 pid 중 살아 있는 것뿐이다.
"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import time
from contextlib import asynccontextmanager

import blackbox as _bb
from blackbox import BlackboxError, Client, PYTMUX_PY  # noqa: F401  (재노출)

#: 이 하니스가 hello 에 싣는 와이어 프로토콜 버전(교체 대상 층의 값 — 핸드셰이크 시험이 «다른 버전» 을 만들 때 쓴다).
WIRE_PROTO = _bb._WIRE_PROTO

from qa.env import HomeSlot as _HomeSlot      # 신원 확인(명령줄 + 생성 시각)의 정본
from qa.env import _alive as _qa_alive        # Windows 에서도 안전한 «살아 있나»
from pytmuxlib.proc import spawned_alive as _exact_alive  # 정확한 «살아 있나»(모르면 None · pytmux-839 ③)

#: 서버 실행 명령을 바꾸는 환경변수. 값은 JSON 배열(`["python", "x/pytmux.py"]`) 또는
#: 셸 낱말(`python x/pytmux.py`).
SERVER_ENV = "PYTMUX_BLACKBOX_SERVER"
IS_WINDOWS = os.name == "nt"
#: 엔터. POSIX pty 는 ICRNL 로 \r 을 \n 으로 바꾸고, ConPTY 셸은 \r 을 받는다 — 둘 다 산다.
ENTER = "\r"


def server_command(explicit=None) -> list:
    """쓸 서버 명령(argv 머리). 명시 > 환경변수 > 이 저장소의 `pytmux.py`."""
    if explicit:
        return list(explicit)
    raw = (os.environ.get(SERVER_ENV) or "").strip()
    if raw:
        if raw.startswith("["):
            cmd = json.loads(raw)
            if not (isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd)):
                raise BlackboxError(f"{SERVER_ENV} 는 문자열 배열이어야 한다: {raw!r}")
            return cmd
        return shlex.split(raw, posix=not IS_WINDOWS)
    return [sys.executable, PYTMUX_PY]


# ── 화면 재구성 (screen / screen-delta) ─────────────────────────────────────────

def _row_text(row) -> str:
    out = []
    for seg in row or ():
        if isinstance(seg, (list, tuple)) and seg and isinstance(seg[0], str):
            out.append(seg[0])
    return "".join(out)


def screens(msgs) -> dict:
    """받은 프레임을 순서대로 적용해 `{pane_id: [행 텍스트...]}` 를 돌려준다."""
    rows: dict = {}
    for m in msgs:
        t = m.get("t")
        if t == "screen" and isinstance(m.get("rows"), list):
            rows[m.get("pane")] = [_row_text(r) for r in m["rows"]]
        elif t == "screen-delta" and isinstance(m.get("rows"), list):
            cur = rows.setdefault(m.get("pane"), [])
            for item in m["rows"]:
                if not (isinstance(item, (list, tuple)) and len(item) == 2):
                    continue
                y, r = item
                if isinstance(y, int) and y >= 0:
                    while len(cur) <= y:
                        cur.append("")
                    cur[y] = _row_text(r)
    return rows


def screen_text(msgs, pane=None) -> str:
    """한 패널(없으면 모든 패널)의 현재 화면 글자."""
    sc = screens(msgs)
    if pane is not None:
        return "\n".join(sc.get(pane, []))
    return "\n".join("\n".join(v) for v in sc.values())


def last(msgs, t):
    hits = [m for m in msgs if m.get("t") == t]
    return hits[-1] if hits else None


class QClient(Client):
    """읽기를 **백그라운드 태스크 하나**가 맡는 클라이언트.

    ⚠ 종전 `Client.pump` 는 `wait_for(read_msg, left)` 로 읽어 시한마다 읽기를 **취소**한다.
    Windows 프로액터 루프에서 겹친 읽기(overlapped)를 취소하면 그 뒤 완료가 이미 취소된 퓨처에
    값을 넣으려다 `InvalidStateError` 로 **이벤트 루프 자체가** 죽는다(이 파일 첫 실측 — 클라가
    둘일 때 거의 매번). 그래서 읽기는 끊지 않고 큐만 시한으로 기다린다."""

    def __init__(self, reader, writer):
        super().__init__(reader, writer)
        self._q: asyncio.Queue = asyncio.Queue()
        self.eof = False
        self._task = asyncio.get_running_loop().create_task(self._read_loop())

    async def _read_loop(self):
        try:
            while True:
                msg = await _bb._wire_read(self.reader)
                if msg is None:
                    break
                self._q.put_nowait(msg)
        except (OSError, ConnectionError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            self.eof = True
            self._q.put_nowait(None)

    async def pump(self, seconds: float = 0.2) -> list:
        new = []
        end = time.monotonic() + seconds
        while True:
            if not self._q.empty():
                msg = self._q.get_nowait()
            else:
                left = end - time.monotonic()
                if left <= 0 or self.eof and self._q.empty():
                    break
                try:
                    msg = await asyncio.wait_for(self._q.get(), left)
                except asyncio.TimeoutError:
                    break
            if msg is None:
                self._q.put_nowait(None)      # EOF 표식은 남겨 둔다(다음 pump 도 곧장 끝나게)
                break
            new.append(msg)
        self.seen.extend(new)
        return new

    async def wait_eof(self, timeout: float = 20.0) -> bool:
        """서버가 이 연결을 닫을 때까지(받은 것은 `seen` 에 쌓는다)."""
        end = time.monotonic() + timeout
        while not self.eof and time.monotonic() < end:
            await self.pump(0.2)
        await self.pump(0)
        return self.eof


class CmdServer(_bb.BlackboxServer):
    """서버 명령을 인자로 받는 별 프로세스 서버. `BlackboxServer` 의 격리·연결을 그대로 쓴다."""

    def __init__(self, server_cmd=None, *, pty_host: bool = False):
        self.server_cmd = server_command(server_cmd)
        self.pty_host = pty_host
        #: 이 홈에 들어선 시각 — Windows 신원 확인(`_still_ours`)이 «그 뒤에 만든 프로세스»만 우리 것으로 본다.
        self.entered_at = time.time()
        self._seen_pids: dict = {}      # pid -> kind("spawned"|"ptyhost")
        self.peers: dict = {}           # name -> endpoint
        super().__init__()

    # ── 환경 ─────────────────────────────────────────────────────────────
    def _make_env(self) -> dict:
        e = super()._make_env()
        e["PYTMUX_CLAUDE_USAGE_API"] = "0"
        e["PYTMUX_CLAUDE_USAGE_PROBE"] = "0"     # pytmux-841: 숨은 실 claude 프로브도 끈다
        # 세션 유지 재시작은 Windows 에서 pty-host 가 있어야 한다(serverpersist.restart_server).
        e["PYTMUX_PTY_HOST"] = "1" if self.pty_host else "0"
        return e

    def _in_env(self, fn):
        """이 홈의 환경을 잠깐 세우고 `fn()` — 경로 규약(ipc)을 **제품에게 묻는** 자리."""
        saved = {k: os.environ.get(k) for k in self.env}
        try:
            os.environ.update(self.env)
            return fn()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def endpoint_named(self, name: str) -> str:
        """이 홈 안의 이름 붙은 엔드포인트(Windows = 이름 붙은 TCP · POSIX = state 아래 소켓)."""
        if IS_WINDOWS:
            return f"tcp:{name}@127.0.0.1:0"
        return os.path.join(self.state_dir, f"{name}.sock")

    def pidfile(self, endpoint=None) -> str:
        ep = endpoint or self.endpoint
        return self._in_env(lambda: _bb._wire_ipc.server_pidfile(ep))

    def published_pid(self, endpoint=None):
        """엔드포인트에 게시된 서버 pid(없으면 None)."""
        try:
            with open(self.pidfile(endpoint), encoding="ascii") as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    def portfile(self, endpoint=None) -> str:
        ep = endpoint or self.endpoint
        return self._in_env(lambda: _bb._wire_ipc.portfile_for(ep))

    def token_file(self, endpoint=None) -> str:
        ep = endpoint or self.endpoint
        return self._in_env(lambda: _bb._wire_ipc.token_path(ep))

    def read_token(self, endpoint=None):
        ep = endpoint or self.endpoint
        return self._in_env(lambda: _bb._wire_ipc.read_token(ep))

    # ── CLI ──────────────────────────────────────────────────────────────
    def _cli(self, *args, timeout=30, endpoint=None):
        import subprocess
        head = list(self.server_cmd)
        if endpoint:
            head += ["--socket", endpoint]
        return subprocess.run([*head, *args], env=self.env, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace")

    async def cli(self, *args, timeout=60, endpoint=None):
        return await asyncio.get_running_loop().run_in_executor(
            None, lambda: self._cli(*args, timeout=timeout, endpoint=endpoint))

    async def start(self):
        await super().start()
        self.note_pids()

    async def start_peer(self, name: str) -> str:
        """같은 홈에 이름 붙은 두 번째 서버를 띄운다. 엔드포인트를 돌려준다."""
        ep = self.endpoint_named(name)
        r = await self.cli("start-server", endpoint=ep)
        if r.returncode != 0:
            raise BlackboxError("start-server(%s) 실패 rc=%s\n%s\n%s%s"
                                % (name, r.returncode, r.stdout, r.stderr,
                                   self.start_failure_context()))
        self.peers[name] = ep
        self.note_pids()
        return ep

    async def ls(self, endpoint=None) -> str:
        r = await self.cli("ls", endpoint=endpoint, timeout=30)
        return (r.stdout or "") + (r.stderr or "")

    async def connect(self, caps=None, cols=80, rows=24, endpoint=None, token=None) -> Client:
        ep = endpoint or self.endpoint
        # ⛔ 포트파일·토큰·소켓을 **지금 여기서, 이 홈의 환경으로** 짚고 스크래치 안인지 확인한다
        #    (`BlackboxServer._guard_endpoint` 한 자리 — 고정 포트 TCP 도 거부한다).
        #    `open_connection(ep)` 만 넘기면 포트파일을 코루틴이 도는 시점의 환경으로 찾는데,
        #    그때는 **사용자의 라이브 상태 디렉터리**의 포트로 붙는다(이 파일 첫 실측에서
        #    그렇게 라이브 서버에 hello 가 갔다 — 토큰이 달라 auth_failed 로 끝났다).
        pf, scoped_tok = self._guard_endpoint(ep)
        tok = token if token is not None else scoped_tok
        reader, writer = await _bb._wire_ipc.open_connection(ep, portfile=pf)
        hello = {"t": "hello", "proto": _bb._WIRE_PROTO, "cols": cols, "rows": rows, "token": tok}
        if caps is not None:
            hello["caps"] = caps if isinstance(caps, str) else list(caps)
        await _bb._wire_write(writer, hello)
        c = QClient(reader, writer)
        self.clients.append(c)
        return c

    async def connect_raw(self, first, endpoint=None) -> "QClient":
        """hello 를 **만들지 않고** `first` 를 첫 프레임으로 그대로 보낸다(핸드셰이크 계약 시험 ·
        단발 요청 `control`/`list`). 토큰을 실을지는 호출부가 정한다 — 그래서 «토큰 없음» 도 잰다.
        ⛔ 엔드포인트 가드(`_guard_endpoint`)는 `connect` 와 같다 — 스크래치 밖에는 안 붙는다."""
        ep = endpoint or self.endpoint
        pf, _tok = self._guard_endpoint(ep)
        reader, writer = await _bb._wire_ipc.open_connection(ep, portfile=pf)
        await _bb._wire_write(writer, first)
        c = QClient(reader, writer)
        self.clients.append(c)
        return c

    def error_blocks(self, allow=()) -> list:
        """이 홈의 `*.error.log`·`*.client.crash.log` 에서 **트레이스백이 든 블록**만 돌려준다.
        `allow` 는 허용할 where 라벨 **접두**들(`harness.assert_no_server_errors` 와 같은 규칙 —
        본문 부분문자열이 아니라 라벨 접두여야 `expected_x` 허용이 `unexpected_x` 를 안 삼킨다)."""
        import harness
        allowed = (allow,) if isinstance(allow, str) else tuple(allow or ())
        out = []
        try:
            names = os.listdir(self.state_dir)
        except OSError:
            return out
        for n in sorted(names):
            if not (n.endswith(".error.log") or n.endswith(".client.crash.log")):
                continue
            try:
                with open(os.path.join(self.state_dir, n), encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            for chunk in text.split("\n==== "):
                if harness._TB_HEAD not in chunk:
                    continue
                block = ("==== " + chunk).strip()
                if any(harness._block_where(block).startswith(a) for a in allowed):
                    continue
                out.append(f"{n}: {block[-1500:]}")
        return out

    def kill_hard(self, endpoint=None) -> int:
        """그 엔드포인트의 서버를 **질서 없이** 죽인다(크래시·네트워크 단절 흉내). 게시된 pid 하나만,
        신원(`_still_ours`)을 확인한 뒤에만 쏜다. 쏜 pid 를 돌려준다(못 쐈으면 0)."""
        pid = self.published_pid(endpoint)
        if not pid or not self.alive(pid):
            return 0
        self._seen_pids.setdefault(pid, "spawned")
        if not _HomeSlot._still_ours(self, pid, "spawned"):
            raise BlackboxError(f"pid {pid} 가 이 홈의 서버인지 확인하지 못했다 — 쏘지 않는다")
        from pytmuxlib import proc
        proc.terminate(pid, force=True)
        return pid

    # ── pid · 정리 ───────────────────────────────────────────────────────
    def note_pids(self):
        """이 홈의 pid 파일에 지금 적힌 pid 를 «본 적 있다» 로 기록한다(정리 대상의 전부)."""
        try:
            names = os.listdir(self.state_dir)
        except OSError:
            return
        for n in names:
            if not n.endswith(".pid"):
                continue
            try:
                with open(os.path.join(self.state_dir, n), encoding="ascii") as f:
                    pid = int(f.read().strip())
            except (OSError, ValueError):
                continue
            self._seen_pids.setdefault(pid, "ptyhost" if n.endswith(".ptyhost.pid") else "spawned")

    @staticmethod
    def alive(pid) -> bool:
        """그 pid 가 살아 있나 — 정확한 답(`proc.spawned_alive`)을 먼저 묻고, 모를 때만(None)
        `qa/env._alive` 로 물러선다(pytmux-839 ③).

        종전에는 `_qa_alive` 만 물었는데 Windows 에서 그것은 `tasklist` 를 띄우고 그 5초 시한이
        넘으면 «죽었다» 로 답한다(`proc._win_is_alive`). 부하가 크면 산 서버를 죽었다고 봐
        `kill_hard` 가 쏘지 않고 0 을 돌려준다(크래시 흉내 시험이 엉뚱하게 운다).
        `spawned_alive` 는 Windows 에서 OpenProcess + GetExitCodeProcess 한 번이다(우리 자식이
        아니어도 된다 — 서버는 `start-server` CLI 가 띄운 손자다). POSIX 에서 남의 자식이면
        `is_alive`(kill 0)로 답한다."""
        if not pid:
            return False
        known = _exact_alive(pid)
        if known is not None:
            return known
        return _qa_alive(pid)

    def left_pids(self) -> list:
        return [p for p in self._seen_pids if self.alive(p)]

    def cleanup(self):
        """스크래치 홈을 지운다. Windows 는 막 물러난 프로세스가 파일(boot.log 등)을 잠깐 쥐고 있어
        첫 `rmtree` 가 조용히 반쯤 실패한다(실측: 시험 뒤 `pbb-*` 가 수십 개 남았다) — 몇 번 다시 한다."""
        import shutil
        for d in (self.home, self._aux):
            for _ in range(25):
                shutil.rmtree(d, ignore_errors=True)
                if not os.path.exists(d):
                    break
                time.sleep(0.2)

    async def close_clients(self):
        """클라 연결을 **이벤트 루프 안에서** 닫고 읽기 태스크가 끝나기를 잠깐 기다린다.

        ⚠ `stop()` 은 실행기 스레드에서 돈다 — 거기서 `writer.close()` 를 부르면 다른 스레드가
        프로액터 트랜스포트를 만져 겹친 읽기 완료와 경합하고 `InvalidStateError` 로 루프가
        죽는다(이 파일 실측 · 클라 둘일 때 간헐). 그래서 닫기는 여기, 루프 스레드에서만 한다."""
        for c in self.clients:
            c.close()
        tasks = [c._task for c in self.clients if isinstance(c, QClient)]
        if tasks:
            await asyncio.wait(tasks, timeout=3)

    def stop(self) -> list:
        """서버를 내리고 남은 pid 를 돌려준다(클라는 먼저 `close_clients` 로 닫는다)."""
        self.note_pids()
        for ep in [*self.peers.values(), self.endpoint]:
            if not ep:
                continue
            try:
                self._cli("kill-server", "--yes", timeout=30, endpoint=ep)
            except Exception:
                pass
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and self.left_pids():
            time.sleep(0.2)
        for pid in self.left_pids():
            kind = self._seen_pids.get(pid, "spawned")
            # ⛔ 쏘기 전에 그 번호가 아직 우리 것인지 묻는다(qa/env.py 와 같은 판정).
            if not _HomeSlot._still_ours(self, pid, kind):
                continue
            try:
                from pytmuxlib import proc
                proc.terminate(pid, force=True)
            except Exception:
                pass
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.left_pids():
            time.sleep(0.2)
        return self.left_pids()


@asynccontextmanager
async def cmd_server(server_cmd=None, *, pty_host: bool = False, allow_errors=(),
                     start: bool = True):
    """`async with cmd_server() as bb:` — 서버 명령을 인자로 받는 별 프로세스 서버.

    끝에서 서버(와 `start_peer` 로 띄운 것)를 내리고, 본 적 있는 pid 가 남으면 실패,
    error.log 에 트레이스백이 있으면 실패한다. `allow_errors` 는 허용할 where 라벨 접두
    (문자열 하나 또는 여럿) — 전면 `True` 는 진단 스크립트 전용이다(루트 CLAUDE.md 만능가드)."""
    bb = CmdServer(server_cmd, pty_host=pty_host)
    err = None
    try:
        if start:
            await bb.start()
        else:
            bb.endpoint = bb._assert_isolated()
        yield bb
    except BaseException as e:
        err = e
        raise
    finally:
        tb = [] if allow_errors is True else bb.error_blocks(allow_errors)
        await bb.close_clients()
        left = await asyncio.get_running_loop().run_in_executor(None, bb.stop)
        bb.cleanup()
        if err is None:
            if left:
                raise AssertionError(f"서버 정리 뒤에도 pid 가 남았다: {left}")
            if tb:
                raise AssertionError("서버가 예외를 로그로만 삼켰다:\n" + "\n".join(tb))


async def ready(c: QClient, timeout: float = 20.0):
    """첫 layout 이 올 때까지(= 세션이 섰다) 기다리고 잠잠해질 때까지 읽는다."""
    first = await c.wait_for(lambda m: m.get("t") == "layout", timeout)
    assert first is not None, "attach 후 layout 이 안 왔다: %r" % [m.get("t") for m in c.seen]
    await c.quiet(0.8)
    return first


async def wait_after(c: Client, mark: int, pred, timeout: float = 10.0):
    """`c.seen[mark:]` 안에서 `pred` 가 참인 프레임을 기다린다(마지막 것 · 못 오면 None)."""
    end = time.monotonic() + timeout
    while True:
        hits = [m for m in c.seen[mark:] if pred(m)]
        if hits:
            return hits[-1]
        if time.monotonic() >= end:
            return None
        await c.pump(0.15)


async def type_line(c: Client, text: str):
    await c.send_input(text + ENTER)


async def wait_text(c: Client, needle: str, timeout: float = 20.0, pane=None) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if needle in screen_text(c.seen, pane):
            return True
        await c.pump(0.2)
    return needle in screen_text(c.seen, pane)

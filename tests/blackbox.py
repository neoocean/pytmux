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

# 접힘 (pytmux-780 후속)

`blackbox_server()` 는 이제 `blackbox_cmd.cmd_server()` 의 얇은 별칭이다 — 하니스가 두 벌이면
안전장치도 두 벌을 지켜야 하는데 실제로 한 벌만 지켜졌다(아래 ⑴~⑶). 이 모듈에는 두 하니스가
**함께 쓰는 층**(격리 환경 · 와이어 · 엔드포인트 가드 · 정리)이 남는다.

  ⑴ **Windows 에서도 돈다.** 종전에는 `blackbox_server` 가 Windows 를 통째로 건너뛰었다.
  ⑵ **«살아 있나» 가 신호를 쏘지 않는다.** 종전 `_alive` 는 `os.kill(pid, 0)` 이었는데 Windows 의
     `os.kill` 은 «묻기» 가 아니다 — 0 은 `signal.CTRL_C_EVENT` 라 그 pid 를 그룹 id 로 보고
     콘솔 Ctrl-C 를 쏘고(`GenerateConsoleCtrlEvent`), 그 밖의 번호는 `TerminateProcess` 다.
     실측(2026-12-07): 산 자식이 그 Ctrl-C 로 죽었고(rc 0xC000013A = STATUS_CONTROL_C_EXIT),
     다른 회차에는 끝난 자식에게도 예외 없이 지나가 «살아 있다» 로 답했다. 이제
     `qa/env.py` 의 `_alive`(Windows = `proc.is_alive` 정확 pid 대조)를 쓰고, 쏘기 전에는
     `HomeSlot._still_ours`(명령줄 + 생성 시각)로 그 번호가 아직 우리 것인지 묻는다.
  ⑶ **스크래치 밖 엔드포인트에는 붙지 않는다.** 종전 `connect` 는 토큰과 포트파일을 **이
     프로세스의 환경**(= 사용자의 `PYTMUX_HOME`/`LOCALAPPDATA`)으로 찾아, Windows 에서는
     사용자의 라이브 서버에 hello 를 보낼 수 있었다(직전 회차가 실제로 1회 보냈다). 이제 연결은
     `_guard_endpoint` 를 거친다 — 포트파일·토큰·소켓이 **스크래치 안의 명시 경로**여야 하고,
     고정 포트 TCP(스크래치 안이라고 증명할 수 없다)는 거부한다.

# 격리 (사용자의 라이브 서버·실 상태를 못 건드리게)

`PYTMUX_HOME`(스크래치) · `PYTMUX_CONFIG`(실제로 만든 빈 파일) · `XDG_STATE_HOME`(issue-context.key,
pytmux-777) · `PYTMUX_PTY_HOST=0` · `PYTMUX_CLAUDE_USAGE_API=0`
(실 Claude 계정 무접촉 · pytmux-841 — 숨은 프로브 폴백은 pytmux-880 에서 걷혔다) · `ZDOTDIR`/`HISTFILE`(셸 히스토리) · `NO_COLOR` 제거.
⛔ 띄우기 **전에** `ipc.default_state_dir()` 과 기본 엔드포인트의 상태 파일이 스크래치 안인지
묻는다(driver `_assert_isolated`). 정리는 `kill-server --yes` 후 남은 것을 **상태 디렉터리의
pid 파일로만**, 신원을 확인한 뒤에만 죽인다 — 이름 매칭 금지.
"""
from __future__ import annotations

import asyncio
import os
import shutil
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
IS_WINDOWS = os.name == "nt"
#: 셸에 한 줄을 치는 엔터. 종전 POSIX 시험은 `\n` 을 쳤고(그대로 둔다), ConPTY 의 cmd 는 `\r` 을 받는다.
ENTER = "\r" if IS_WINDOWS else "\n"


class BlackboxError(RuntimeError):
    pass


# ── 서버 구현 스위치 (pytmux-1043) ─────────────────────────────────────────────
#: 서버 기동 스위치. 정본 `proc.server_argv` 가 이 값을 보면 그 이진을 서버로 띄운다(pytmux-1026).
#: 하니스는 CLI(`pytmux.py start-server`)로 서버를 띄우므로 이 변수 하나로 두 구현이 같은 시험을 받는다.
SERVER_BIN_ENV = "PYTMUX_SERVER_BIN"
#: Rust 서버가 번들 ConPTY(`conpty.dll`·`OpenConsole.exe`)를 찾는 폴더(Windows).
CONPTY_DIR_ENV = "PYTMUX_CONPTY_DIR"


def bundled_conpty_dir():
    """번들 ConPTY 폴더. 못 찾으면 None. 정본이 번들을 찾는 그 자리(pywinpty 패키지 폴더 ·
    `conpty._load_bundled_conpty_dll`)를 `winpty` 를 import 하지 않고 묻는다."""
    import importlib.util
    try:
        spec = importlib.util.find_spec("winpty")
    except (ImportError, ValueError):
        return None
    if not spec or not spec.origin:
        return None
    pkg = os.path.dirname(spec.origin)
    if all(os.path.isfile(os.path.join(pkg, n)) for n in ("conpty.dll", "OpenConsole.exe")):
        return pkg
    return None


def describe_server(env=None) -> dict:
    """그 환경에서 뜰 서버 — `{"impl": "python"|"rust", "bin", "bin_size", "bin_mtime", "bin_sha256"}`.

    성능 리포트의 `env` 에 싣는 값이다(pytmux-1043): 수치만 남고 «어느 이진을 쟀나» 가 없으면
    다음 사람이 그 수치를 다시 댈 수 없다. 해시는 앞 16자만 싣는다(식별용 — 무결성 검증이 아니다).
    파이썬 서버면 `bin` 은 이 저장소의 `pytmux.py` 다(해시는 안 낸다 — 서버는 그 파일 하나가 아니다)."""
    env = os.environ if env is None else env
    raw = (env.get(SERVER_BIN_ENV) or "").strip()
    if not raw:
        return {"impl": "python", "bin": PYTMUX_PY}
    out = {"impl": "rust", "bin": os.path.abspath(raw)}
    try:
        import hashlib
        st = os.stat(out["bin"])
        h = hashlib.sha256()
        with open(out["bin"], "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        out.update(bin_size=st.st_size,
                   bin_mtime=time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(st.st_mtime)) + "Z",
                   bin_sha256=h.hexdigest()[:16])
    except OSError as e:
        out["bin_error"] = str(e)
    if os.name == "nt":
        out["conpty_dir"] = (env.get(CONPTY_DIR_ENV) or "").strip() or None
    return out


def impl_of_image(image, server_bin=None) -> str:
    """실행 파일 경로(또는 명령줄)가 가리키는 구현 — `"rust"` · `"python"` · `"unknown"`.

    스위치로 준 이진(`server_bin`)과 같은 파일이면 rust, 이름이 python 으로 시작하면 python 이다.
    모르면 unknown 이다 — 「아마 맞다」로 접지 않는다(이 값으로 «무엇을 쟀나» 를 말한다)."""
    text = (image or "").strip()
    if not text:
        return "unknown"
    want = os.path.basename(server_bin.replace("\\", "/")).lower() if server_bin else None
    # 후보 둘: 명령줄의 첫 낱말, 그리고 통째로 경로인 경우(Windows 이미지 경로 — 빈칸이 들 수 있다).
    first = text[1:].split('"')[0] if text.startswith('"') else text.split()[0]
    for cand in (first, text):
        base = os.path.basename(cand.replace("\\", "/")).lower()
        if (want and base == want) or base.startswith("pytmux-server"):
            return "rust"
        if base.startswith("python"):
            return "python"
    return "unknown"


async def probe_server_identity() -> dict:
    """서버를 한 번 띄워 **어느 구현이 답하는지** 보고 내린다 — `BlackboxServer.server_identity()` 의 값.

    `scripts/blackbox_servers.py` 가 시험을 돌기 전에 부른다: 스위치가 안 먹으면 같은 시험이 파이썬
    서버를 상대로 통과하고, 그 초록은 다른 구현에 대해 아무 말도 안 한 것이다."""
    from blackbox_cmd import cmd_server       # 지연 import — blackbox_cmd 가 이 모듈을 import 한다
    async with cmd_server() as bb:
        c = await bb.connect()
        got = await c.wait_for(lambda m: m.get("t") == "layout", 30)
        ident = bb.server_identity()
        ident["attached"] = got is not None
        return ident


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def py_write_line(raw: str) -> str:
    """패널의 셸이 `raw` 를 **그대로** 출력하게 하는 입력 한 줄(엔터 포함).

    POSIX 시험은 `printf` 를 친다. Windows 의 셸(cmd)에는 ESC 를 내는 내장 명령이 없어 이
    인터프리터로 쓴다 — 출력 경로(셸 → PTY → 서버 파서 → 와이어)는 같다."""
    return '"%s" -c "import sys;sys.stdout.write(%r);sys.stdout.flush()"%s' % (
        sys.executable, raw, ENTER)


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
        #: 이 홈에 들어선 시각 — Windows 신원 확인(`_still_ours`)이 «그 뒤에 만든 프로세스»만 우리 것으로 본다.
        if not hasattr(self, "entered_at"):
            self.entered_at = time.time()
        #: 서버 구현 스위치(pytmux-1043). `PYTMUX_SERVER_BIN` 이 서 있으면 그 이진의 **절대경로**,
        #: 아니면 None(= 파이썬 정본). ⛔ 스크래치를 만들기 **전에** 본다 — 없는 파일이면 여기서
        #: 시끄럽게 떨어진다(런처의 「서버 기동 실패」 한 줄로는 까닭이 안 보인다).
        self.server_bin = self._resolve_server_bin(os.environ)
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
    @staticmethod
    def _resolve_server_bin(env):
        raw = (env.get(SERVER_BIN_ENV) or "").strip()
        if not raw:
            return None
        path = os.path.abspath(raw)
        if not os.path.isfile(path):
            raise BlackboxError(f"{SERVER_BIN_ENV} 가 가리키는 서버 이진이 없다: {path} "
                                "(서버를 띄우지 않았다)")
        return path

    def _server_switch_env(self, e: dict) -> None:
        """서버 구현 스위치를 자식 환경에 **명시로** 싣는다(pytmux-1043).

        - 이진은 절대경로로 넘긴다 — CLI 는 cwd 가 어디든 뜨고, 상대경로면 런처가 못 찾는다.
        - Windows 의 Rust 서버는 번들 ConPTY 가 있어야 제 동작이 난다(시스템 conhost 는 `?1049h` 를
          삼키고 출력을 15ms 단위로 내보낸다). 호출자가 `PYTMUX_CONPTY_DIR`/`PYTMUX_CONPTY_DLL` 로
          정했으면 그대로 두고, 이진 옆에 번들이 있으면(배포 모양) 서버가 스스로 찾으니 그대로 둔다.
          둘 다 아니면 정본이 쓰는 그 번들(pywinpty)을 가리킨다 — 두 서버가 같은 호스트 위에서 잰다.
        - 스위치가 없으면 빈 값도 지운다(런처는 빈 값을 «없음» 으로 읽지만 손자에게 흘릴 까닭이 없다)."""
        if not self.server_bin:
            e.pop(SERVER_BIN_ENV, None)
            return
        e[SERVER_BIN_ENV] = self.server_bin
        if os.name != "nt" or (e.get(CONPTY_DIR_ENV) or "").strip() \
                or (e.get("PYTMUX_CONPTY_DLL") or "").strip():
            return
        beside = os.path.dirname(self.server_bin)
        for d in (beside, os.path.join(beside, "conpty")):
            if all(os.path.isfile(os.path.join(d, n)) for n in ("conpty.dll", "OpenConsole.exe")):
                return
        found = bundled_conpty_dir()
        if found:
            e[CONPTY_DIR_ENV] = found

    def server_identity(self, endpoint=None) -> dict:
        """이 홈의 엔드포인트에 **실제로 떠 있는** 서버 — `{"impl", "expected", "pid", "image"}`.

        게시된 pid(`….server.pid`)의 실행 파일을 본다(Windows = 이미지 경로 · POSIX = 명령줄).
        `expected` 는 스위치가 말한 것이고 `impl` 은 본 것이다 — 둘이 다르면 스위치가 안 먹은 것이다.
        ⛔ 이 홈의 pid 파일만 읽는다(전역 프로세스 목록은 안 본다) · 신호를 쏘지 않는다."""
        from pytmuxlib import proc as _proc
        ep = endpoint or self.endpoint
        pid = self._with_env(lambda: _wire_ipc.read_server_pid(ep)) if ep else None
        image = None
        if pid:
            if os.name == "nt":
                ident = _proc.win_process_identity(pid)
                image = ident[0] if ident else None
            else:
                image = _proc.command_line(pid)
        return {"impl": impl_of_image(image, self.server_bin),
                "expected": "rust" if self.server_bin else "python", "pid": pid, "image": image}

    def _make_env(self) -> dict:
        e = dict(os.environ)
        e.pop("NO_COLOR", None)
        e.pop("PYTMUX", None)
        e.pop("LC_PYTMUX", None)
        self._server_switch_env(e)
        e.update({
            "PYTMUX_HOME": self.home,
            "PYTMUX_CONFIG": self.config,
            "XDG_STATE_HOME": os.path.join(self._aux, "state"),   # issue-context.key (pytmux-777)
            "PYTMUX_PTY_HOST": "0",
            # 실 Claude 계정에 안 닿는다 — OAuth 사용량 API(pytmux-799)와 숨은 실 `claude`
            # 프로브(pytmux-841) 둘 다. 러너가 이미 세웠어도 이 하니스를 따로 쓸 때를 위해 명시.
            "PYTMUX_CLAUDE_USAGE_API": "0",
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

    def _with_env(self, fn):
        """이 홈의 환경을 잠깐 세우고 `fn()` — 경로 규약(ipc)을 **제품에게 묻는** 자리.
        ⛔ 그 밖에서 ipc 의 경로 함수를 부르면 사용자의 라이브 상태 디렉터리를 가리킨다."""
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

    def _endpoint_files(self, ep: str) -> list:
        """그 엔드포인트가 쓰는 상태 파일(포트파일·토큰·소켓) — **이 홈의 환경으로** 짚는다."""
        def probe():
            files = [_wire_ipc.portfile_for(ep), _wire_ipc.token_path(ep)]
            if not _wire_ipc.is_tcp(ep):
                files.append(ep)
            return files
        return self._with_env(probe)

    def _assert_isolated(self):
        """⛔ 「무엇을 세웠나」가 아니라 「어디에 쓸 것인가」를 묻는다(pytmux-508)."""
        def probe():
            return _wire_ipc.default_state_dir(), _wire_ipc.default_endpoint()
        state, ep = self._with_env(probe)
        if not _inside(state, self.home):
            raise BlackboxError(f"격리 실패 — 상태 디렉터리가 스크래치 밖이다: {state} (home={self.home}). "
                                "서버를 띄우지 않았다.")
        for f in self._endpoint_files(ep):
            if not _inside(f, self.home):
                raise BlackboxError(f"격리 실패 — 엔드포인트 상태 파일이 스크래치 밖이다: {f} "
                                    f"(home={self.home}). 서버를 띄우지 않았다.")
        return ep

    def _guard_endpoint(self, ep: str):
        """연결 **전에** 그 엔드포인트가 이 스크래치의 것인지 확인하고 `(포트파일|None, 토큰)` 을
        돌려준다. 호출부는 그 포트파일을 `open_connection(..., portfile=)` 에 **명시로** 넘긴다 —
        그래야 ipc 가 연결 시점의 환경(= 사용자의 것)으로 포트파일을 다시 찾지 않는다.

        ⛔ 고정 포트 TCP(`tcp:…:<n>` · n≠0)는 거부한다: 그 포트가 스크래치 서버의 것이라는
        증거가 어디에도 없다(사용자의 라이브 서버 포트와 구분되지 않는다)."""
        if not ep:
            raise BlackboxError("엔드포인트가 없다 — start() 전에 연결하려 했다")
        if _wire_ipc.is_tcp(ep):
            try:
                port = _wire_ipc.parse_endpoint(ep)[2]
            except ValueError as e:
                raise BlackboxError(f"잘못된 엔드포인트: {ep!r}") from e
            if port != 0:
                raise BlackboxError(f"격리 실패 — 고정 포트 엔드포인트는 스크래치 안이라고 증명할 수 "
                                    f"없다: {ep} (포트파일로 찾는 `:0` 만 받는다)")
        files = self._endpoint_files(ep)
        for f in files:
            if not _inside(f, self.home):
                raise BlackboxError(f"격리 실패 — 엔드포인트 상태 파일이 스크래치 밖이다: {f} "
                                    f"(home={self.home}). 연결하지 않았다.")
        portfile, token_file = files[0], files[1]
        try:
            with open(token_file, "r", encoding="ascii") as f:
                token = f.read().strip() or None
        except (OSError, ValueError):
            token = None
        return (portfile if _wire_ipc.is_tcp(ep) else None), token

    # ── 수명 ─────────────────────────────────────────────────────────────
    def _cli(self, *args, timeout=30):
        # UTF-8 로 읽는다 — `text=True` 만 주면 Windows 는 로케일(cp1252)로 읽다가 CLI 의 한글
        # 출력에서 리더 스레드가 UnicodeDecodeError 로 죽는다(pytmux-897 끝단 벤치 실측).
        return subprocess.run([sys.executable, PYTMUX_PY, *args], env=self.env,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL)

    async def start(self):
        self.endpoint = self._assert_isolated()
        r = await asyncio.get_running_loop().run_in_executor(
            None, lambda: self._cli("start-server", timeout=60))
        if r.returncode != 0:
            raise BlackboxError("start-server 실패 rc=%s\n%s\n%s%s" % (
                r.returncode, r.stdout, r.stderr, self.start_failure_context()))

    def start_failure_context(self) -> str:
        """`start-server` 가 rc≠0 일 때 실패 메시지에 덧붙일 증거(pytmux-839).

        실패 뒤에는 `cmd_server` 의 정리가 홈을 지우므로 그 자리에서 찍지 않으면 사라진다 —
        종전 메시지는 `pytmux: 서버 기동 실패` 한 줄뿐이라 «느려서 시한 초과» 와 «죽음» 과
        «엔드포인트 잔재» 를 가를 수 없었다. 이 홈의 상태 디렉터리 목록과 `*.boot.log`·
        `*.error.log` 꼬리를 싣는다(이 홈 밖은 안 본다)."""
        try:
            names = sorted(os.listdir(self.state_dir))
        except OSError as e:
            return f"\n[상태 디렉터리 없음: {e}]"
        out = [f"\n[상태 디렉터리 {self.state_dir}: {names}]"]
        for n in names:
            if n.endswith((".boot.log", ".error.log")):
                try:
                    with open(os.path.join(self.state_dir, n), encoding="utf-8", errors="replace") as f:
                        txt = f.read()
                except OSError:
                    continue
                out.append(f"[{n} 꼬리]\n{txt[-1500:]}" if txt.strip() else f"[{n}: 비었음]")
        return "\n".join(out)

    def _pid_entries(self) -> list:
        """이 홈의 상태 디렉터리에 게시된 `(pid, kind)` 들. 전역 프로세스 목록은 안 본다."""
        out = []
        try:
            names = os.listdir(self.state_dir)
        except OSError:
            return out
        for n in names:
            if n.endswith(".pid"):
                try:
                    with open(os.path.join(self.state_dir, n), encoding="ascii") as f:
                        pid = int(f.read().strip())
                except (OSError, ValueError):
                    continue
                out.append((pid, "ptyhost" if n.endswith(".ptyhost.pid") else "spawned"))
        return out

    def server_pids(self) -> list[int]:
        """이 홈의 상태 디렉터리에 게시된 pid 들(서버·pty-host). 전역 프로세스 목록은 안 본다."""
        return [p for p, _ in self._pid_entries()]

    def pidfiles(self) -> list[str]:
        try:
            return [n for n in os.listdir(self.state_dir) if n.endswith(".pid")]
        except OSError:
            return []

    async def connect(self, caps=None, cols=80, rows=24) -> Client:
        portfile, token = self._guard_endpoint(self.endpoint)
        reader, writer = await _wire_ipc.open_connection(self.endpoint, portfile=portfile)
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
        """`kill-server --yes` → 남은 것은 **pid 파일의 pid 로만**, 그 번호가 아직 이 홈의
        프로세스인지(`_still_ours`) 확인한 뒤에만 죽인다. 남은 pid 목록을 돌려준다."""
        from qa.env import HomeSlot as _HomeSlot
        from pytmuxlib import proc as _proc
        for c in self.clients:
            c.close()
        entries = self._pid_entries()          # kill-server 가 pid 파일을 지우기 전에 적어 둔다
        try:
            self._cli("kill-server", "--yes", timeout=30)
        except Exception:
            pass
        entries += [e for e in self._pid_entries() if e not in entries]
        pids = [p for p, _ in entries]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self._alive(pids):
            time.sleep(0.1)
        kinds = dict(entries)
        for pid in self._alive(pids):
            # ⛔ 쏘기 전에 그 번호가 아직 우리 것인지 묻는다(qa/env.py 와 같은 판정) — 못 물으면 안 쏜다.
            if not _HomeSlot._still_ours(self, pid, kinds.get(pid, "spawned")):
                continue
            try:
                _proc.terminate(pid, force=True)
            except Exception:
                pass
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self._alive(pids):
            time.sleep(0.1)
        return self._alive(pids)

    @staticmethod
    def _alive(pids):
        """살아 있는 것만. ⛔ `os.kill(pid, 0)` 금지 — Windows 에서 그것은 묻기가 아니라 신호 발사다
        (0 = `CTRL_C_EVENT` · 그 밖 = `TerminateProcess`)."""
        from qa.env import _alive as _qa_alive
        return [p for p in pids if p and _qa_alive(p)]

    def cleanup(self):
        for d in (self.home, self._aux):
            shutil.rmtree(d, ignore_errors=True)


@asynccontextmanager
async def blackbox_server(allow_errors: bool = False):
    """`async with blackbox_server() as bb:` — 별 프로세스 서버 + 소켓 클라 팩토리.

    `blackbox_cmd.cmd_server()` 로 접었다(pytmux-780 후속 — 모듈 머리말 ⑴~⑶). 끝에서 서버를
    내리고, 남은 pid 가 있으면 실패, error.log 에 트레이스백이 있으면 실패한다
    (`allow_errors=True` 는 의도적으로 예외를 내는 시험 전용)."""
    from blackbox_cmd import cmd_server       # 지연 import — blackbox_cmd 가 이 모듈을 import 한다
    async with cmd_server(allow_errors=True if allow_errors else ()) as bb:
        yield bb

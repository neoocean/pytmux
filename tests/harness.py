"""테스트 공용 하니스: 서버 기동 / 클라이언트(headless) / 정리 헬퍼.

화면 없이 동작을 검증하기 위한 도구. 각 테스트는 자체 asyncio 루프(asyncio.run)
에서 실행되며, 서버를 띄우고 PTY 패널을 만든 뒤 텍스트로 결과를 확인한다.
"""
import asyncio
import contextlib
import inspect
import itertools
import os
import shutil
import signal
import sys
import tempfile
import time

# 상위 디렉토리(pytmux 패키지/진입점)를 import 경로에 추가
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 이 디렉토리(tests/)도 넣는다 — `run.py` 로 돌 때는 이미 sys.path[0] 이지만,
# 하니스를 **직접 import 하는 경로**(임시 진단 스크립트)에서는 없을 수 있다.
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import hermetic  # noqa: E402
import pytmux  # noqa: E402
from pytmuxlib import ipc  # noqa: E402

# ⛔ **설정 파일 격리는 pytmux 를 물기 전에 세운다**(pytmux/pytmux-135). `server_only()`
# 는 아래에서 `PYTMUX_HOME` 을 거두는데, 그러면 설정 탐색이 **사용자의 진짜
# `~/.config/pytmux/config`** 로 떨어진다(읽기만이 아니라 `:settings` 경로의 쓰기까지).
# `run.py` 도 같은 격리를 하지만, 여기 두는 이유는 그 §PYTMUX_HOME pop 주석과 같다 —
# **하니스를 직접 import 하는 경로**(임시 진단 스크립트·에디터 러너)까지 덮기 위해서다.
# 이미 세워져 있으면(러너가 먼저 돌았으면) 그 파일을 그대로 쓴다.
HERMETIC_CONFIG = hermetic.isolate_config()
HERMETIC_STATE = hermetic.isolate_state_home()  # pytmux-777 · hermetic.py 맨 아래
HERMETIC_RUNTIME = hermetic.isolate_runtime_dir()  # pytmux-830 · 런타임 상태 디렉터리

IS_WINDOWS = os.name == "nt"

# ── TCP 전송(=Windows 경로) 격리 ────────────────────────────────────────────────
# TCP 엔드포인트의 상태파일은 **상태 디렉터리 + 이름**으로 정해진다(ipc.state_base).
# 격리축이 둘이라는 뜻이고, 둘을 나눠 쓴다:
#   · 디렉터리 = **프로세스당 한 벌**. 실사용 상태 디렉터리(`%LOCALAPPDATA%\pytmux` ·
#     `$XDG_RUNTIME_DIR`)를 안 밟기 위한 것이라 테스트마다 갈 이유가 없다.
#     ⛔ 종전에는 `server_only()` 가 **호출마다** 새 디렉터리로 갈아 끼웠다. 경로 해석이
#     호출 시점의 env 를 보므로, 한 테스트가 서버를 둘 띄우면 **먼저 뜬 서버의**
#     토큰·포트파일이 나중 서버의 디렉터리에서 조회돼 클라 attach 가 `auth_failed` 로
#     끊겼다(pytmux/pytmux-152 · 실측 2026-08-08 alienware). Windows 는 그 시나리오를
#     통째로 못 쟀다.
#   · 이름 = **서버당 하나**. Unix 가 `tempfile.mktemp(".sock")` 로 하는 것과 같은 규율
#     (공유 디렉터리 + 유니크 이름)을 TCP 에 그대로 옮긴 것이다.
_TCP_STATE_DIR_ENV = "LOCALAPPDATA" if IS_WINDOWS else "XDG_RUNTIME_DIR"
_tcp_state_dir = None
_endpoint_seq = itertools.count(1)


def _isolated_tcp_state_dir():
    """이 프로세스의 TCP 상태 디렉터리(처음 필요할 때 한 번 만든다)."""
    global _tcp_state_dir
    if _tcp_state_dir is None:
        # pytmux-830 ⑶: 러너·하니스가 기동 때 세운 **그 한 벌**을 쓴다. 종전에는 여기서
        # 따로 mkdtemp 했는데, 그러면 server_only() 전의 env(= 사용자 자리)를 저장해 뒀다가
        # 되돌리는 시험이 토큰·포트파일 조회를 엉뚱한 자리(라이브)로 돌려놓을 수 있었다.
        _tcp_state_dir = HERMETIC_RUNTIME
    return _tcp_state_dir


def _next_endpoint_name():
    """서버마다 다른 상태파일 이름. pid 를 섞어 다른 러너 프로세스와도 안 겹친다."""
    return f"t{os.getpid()}x{next(_endpoint_seq)}"


def tcp_forced() -> bool:
    """`server_only()` 가 TCP 전송을 쓰는가(Windows 기본 · 그 밖은 opt-in).

    `PYTMUX_TEST_TCP=1` 은 **Windows 전송을 다른 상자에서 리허설하는** 스위치다 —
    ipc 의 TCP 경로는 플랫폼 독립이라 macOS/Linux 에서 그대로 돌아간다(test_ipc 가
    이미 같은 전제를 쓴다). 「저쪽 상자에서 초록이면 끝」이 이 부류의 구멍을 3주간
    안 보이게 했다(pytmux/pytmux-152 ⑵)."""
    return IS_WINDOWS or os.environ.get("PYTMUX_TEST_TCP") == "1"


@contextlib.contextmanager
def tcp_state_dir():
    """`server_only(tcp=True)` 를 쓰는 블록 동안 상태 디렉터리를 임시로 돌린다.

    Windows·`PYTMUX_TEST_TCP=1` 에서는 `server_only` 가 알아서 돌리므로 필요 없고,
    **평상시 POSIX 스위트에서 TCP 를 강제로 쓰는 테스트**가 실사용
    `$XDG_RUNTIME_DIR`(= 사용자의 라이브 데몬이 사는 곳)를 안 밟게 하는 자리다.
    블록을 벗어나면 원래 값으로 되돌린다 — 같은 프로세스의 뒤 모듈에 안 샌다."""
    global _tcp_state_dir
    d = tempfile.mkdtemp(prefix="pytmux-test-tcp-")
    old = os.environ.get(_TCP_STATE_DIR_ENV)
    old_cached = _tcp_state_dir
    os.environ[_TCP_STATE_DIR_ENV] = d
    # ★ **프로세스 공용 캐시도 이 블록 동안 이 디렉터리로 겹쳐 둔다**(2026-08-25).
    #   `server_only()` 는 `tcp_forced()`(=Windows) 면 env 를 `_isolated_tcp_state_dir()`
    #   로 **다시 덮는다** — 그러면 이 블록이 세운 `d` 는 무시되고 포트/토큰이 딴 데
    #   생겨, `d` 안에서 그 파일을 찾는 시험이 이 상자에서만 붉었다
    #   (test_the_resolved_endpoint_still_carries_the_name). 캐시를 같은 값으로 두면
    #   두 경로가 **같은 자리**를 가리켜 시험이 플랫폼과 무관하게 선다.
    _tcp_state_dir = d
    try:
        # ★ **돌려주는 것은 «상태 디렉터리»지 그 환경변수 값이 아니다**(2026-08-25).
        #   Unix 는 `$XDG_RUNTIME_DIR` 가 곧 상태 디렉터리라 둘이 같지만 Windows 는
        #   `%LOCALAPPDATA%\pytmux` 라 «\pytmux» 한 조각이 더 붙는다 — 그 차이 때문에
        #   `os.path.join(d, "srvA")` 로 견주는 test_endpoint_isolation 4건이 이 상자에서
        #   상시 붉었다(경로 규약이 틀린 게 아니라 시험이 POSIX 모양이었다).
        #   ⛔ 환경변수를 돌려주면 시험이 플랫폼 분기를 스스로 다시 써야 한다.
        from pytmuxlib import ipc as _ipc
        yield _ipc.default_state_dir()
    finally:
        _tcp_state_dir = old_cached
        if old is None:
            os.environ.pop(_TCP_STATE_DIR_ENV, None)
        else:
            os.environ[_TCP_STATE_DIR_ENV] = old

# ── 셸 히스토리 격리(테스트 잔재가 사용자 히스토리를 오염시키지 않게) ──────────────
# 테스트/벤치는 진짜 자식 셸을 띄워 `echo PY=$$`(test_restart)·`echo PYTMUX_B8_DELTA_OK`
# (test_ptyshot) 같은 프로브를 흘려보낸다. 패널 셸은 serverpty 에서 `env=dict(os.environ)`
# 로 사용자 환경을 상속하므로, 그 zsh 가 명령을 **공유 `~/.zsh_history`** 에 append 해
# pytmux 를 나온 뒤 ↑(히스토리 호출)에 테스트 프로브가 떠오른다. macOS `/etc/zshrc` 는
# `HISTFILE=${ZDOTDIR:-$HOME}/.zsh_history` 로 잡으므로, `ZDOTDIR` 를 빈 임시 디렉터리로
# 돌리면 히스토리가 그 안에 갇혀 사용자 파일을 건드리지 않는다(+ HISTFILE/SAVEHIST 도
# 비워 bash 등 다른 셸을 커버). 모듈 import 시 **1회** 설정 → 이 프로세스가 spawn 하는
# 서버/클라/셸(test_ptyshot 가 띄우는 별도 프로세스 포함, os.environ 상속)이 전부 격리된다.
# 프로덕션(실사용 pytmux 데몬)은 이 모듈을 import 하지 않으므로 패널 히스토리 공유를 유지한다.
_HIST_ISOLATE_DIR = tempfile.mkdtemp(prefix="pytmux-test-zdot-")
os.environ["ZDOTDIR"] = _HIST_ISOLATE_DIR
os.environ["HISTFILE"] = os.devnull
os.environ["SAVEHIST"] = "0"


async def server_only(*, tcp=None):
    """서버를 기동하고 listen 이 뜰 때까지 대기. (srv, task, endpoint) 반환.

    Unix: 임시 `.sock`(AF_UNIX). Windows: asyncio 의 AF_UNIX 지원이 불완전해
    `ipc` 가 TCP 루프백으로 분기하므로 여기서도 TCP 에페메럴(포트 0)을 쓴다.
    TCP 상태파일은 `<상태 디렉터리>/<이름>` 이라(ipc.state_base) **디렉터리는 프로세스
    당 한 벌, 이름은 서버당 하나**로 격리한다 — 위 `_TCP_STATE_DIR_ENV` 주석 참조.
    반환값은 **확정 엔드포인트**(TCP 면 실제 포트 · 이름 포함)라 클라이언트가 그대로
    접속하고, 같은 문자열로 토큰·포트파일을 찾는다.

    `tcp=True` 면 플랫폼과 무관하게 TCP 전송을 쓴다(Windows 경로 리허설). 그때
    상태 디렉터리는 호출부가 `tcp_state_dir()` 로 감싸 격리한다.
    """
    # ⚠ **PYTMUX_HOME 을 먼저 무력화한다**(2026-07-31 실측 사고). 아래 LOCALAPPDATA
    # 격리만으로는 부족하다 — `ipc.default_state_dir()` 는 **PYTMUX_HOME 을 우선**하므로,
    # 사용자가 그 변수를 쓰는 박스(§10-E #1 통합을 켠 환경)에서는 테스트 서버가 전부
    # **실사용 상태 디렉터리**에 자기 포트/토큰을 게시한다 → 라이브 데몬의
    # `default.port`·`default.token` 이 덮어써져 (a) 새 attach 가 죽은 포트로 가고
    # (b) 토큰 불일치로 auth_failed 가 되며, (c) teardown 의 서버-예외 가드가 **실사용**
    # `error.log`(수개월치)를 읽어 무관한 트레이스백으로 오탐한다. 실제로 이 박스에서
    # 라이브 서버 포트파일이 테스트 포트로 바뀌었다.
    # **설정하지 않고 제거한다**(run.py 의 위생 규약과 동일) — 임시 홈으로 *설정*하면
    # captures/db 기본 경로까지 `<home>/…` 로 옮겨가 "기본 소켓 → 프로젝트 captures/"
    # 를 단언하는 테스트가 깨진다(실측). 제거하면 종전 기본값(Windows=LOCALAPPDATA,
    # Unix=XDG)으로 돌아가고, 그 둘은 아래에서 임시 디렉터리로 격리된다.
    # run.py 는 이미 같은 pop 을 하지만, 여기 두는 이유는 **harness 를 직접 import 하는
    # 경로**(임시 진단 스크립트·에디터 러너)까지 덮기 위해서다 — 실제로 이 세션의
    # 진단 스크립트가 그 구멍으로 라이브 상태를 덮어썼다.
    os.environ.pop("PYTMUX_HOME", None)
    if tcp is None:
        tcp = tcp_forced()
    if tcp:
        if tcp_forced():
            # 실사용 상태 디렉터리를 안 밟기 위한 리다이렉트(프로세스당 한 벌).
            # tcp=True 를 명시한 호출은 `tcp_state_dir()` 이 이미 돌려놨다.
            os.environ[_TCP_STATE_DIR_ENV] = _isolated_tcp_state_dir()
        endpoint = ipc.tcp_endpoint(_next_endpoint_name())
    else:
        endpoint = tempfile.mktemp(suffix=".sock")
    # 상태 디렉터리를 **서버 기동 전에** 미리 만들고 조인다(warm-up, 2026-07-31 진단).
    # 첫 호출에서 Windows 는 `ipc._harden_win_acl` 의 icacls
    # 서브프로세스로 **0.4~0.6초**를 태운다(실측). 그게 `serve()` 도중에 터지면 이벤트
    # 루프가 그만큼 멎고, 테스트는 서버와 **같은 루프**를 쓰므로 곧이어 하는
    # `ipc.open_connection` 이 커널 handshake(<1ms)와 무관하게
    # `ipc._LOOPBACK_CONNECT_TIMEOUT`(0.5s)에 걸려 **거짓 TimeoutError** 를 냈다 —
    # 원인이 안 보이는 hang 으로 나타나 test_server 연결 테스트 10건이 TIMEOUT 이었다
    # (실측: 같은 조건에서 첫 connect 0.608s, 두 번째부터 0.001s). 연결 창에서 치운다.
    # ⚠ 디렉터리가 프로세스당 한 벌이 되면서 이 비용도 **런당 한 번**으로 줄었다.
    ipc.default_state_dir()
    # 캡처(REC) 출력 격리: 종전 테스트 엔드포인트 "tcp:127.0.0.1:0" 는 default_endpoint()
    # 와 같아 server.capture_dir 가 **공유 프로젝트 captures/default** 를 가리켰다
    # (지금은 이름이 붙어 그 자리는 아니지만, 격리는 전송과 무관하게 유지한다).
    # 그러면 실사용 pytmux 데몬이 같은 파일을 캡처 중일 때 test_capture_output 이 그
    # 17MB 짜리 실제 세션 로그를 읽어 깨진다(테스트 격리 결함). PYTMUX_CAPTURE_DIR 를
    # 매 서버마다 유니크 임시 디렉터리로 주입해 캡처를 격리한다(capture_dir 가 이
    # override 를 우선한다). 실사용 captures/ 오염도 막는다.
    os.environ["PYTMUX_CAPTURE_DIR"] = tempfile.mkdtemp(prefix="pytmux-cap-")
    # 토큰 SQLite DB 격리: 기본적으로 server.tokens_db_path 는 공유 프로젝트
    # db/claude-tokens.db 를 가리킨다. 매 서버마다 유니크 임시 파일로 주입해
    # 실사용 DB 오염·테스트 간섭을 막는다(tokens_db_path 가 이 override 를 우선).
    os.environ["PYTMUX_TOKENS_DB"] = tempfile.mktemp(suffix=".tokens.db",
                                                     prefix="pytmux-db-")
    # PTY host 모드(옵션 C)는 Windows 기본 ON이라, 그냥 두면 serve()가 매 테스트마다
    # detached pty-host 서브프로세스를 띄우고 모든 패널을 그 경유로 라우팅한다(Windows
    # 스위트가 인프로세스 PTY 가정과 어긋나 깨짐). 표준 server_only 는 host 모드를 강제
    # OFF 해 결정론적 인프로세스 백엔드를 쓴다 — host 모드 자체는 전용 테스트(test_ptyhost*)
    # 가 인프로세스 host 를 주입해 검증한다. 프로덕션 run_server 기본값(Windows ON)은 무변경.
    os.environ["PYTMUX_PTY_HOST"] = "0"
    srv = pytmux.Server(endpoint)
    task = asyncio.create_task(srv.serve())
    # listen 준비 신호: Unix=소켓 파일 생성, TCP=resolved_endpoint 가 실제 포트로 확정.
    for _ in range(300):
        if ipc.is_tcp(endpoint):
            re = srv.resolved_endpoint
            if ipc.is_tcp(re) and not re.endswith(":0"):
                break
        elif os.path.exists(endpoint):
            break
        await asyncio.sleep(0.01)
    return srv, task, srv.resolved_endpoint


def _killpg_not_self(child_pid):
    """자식 프로세스 그룹을 SIGKILL 하되 **내 그룹이면 절대 안 쏜다**(자살 방지).

    종전 코드는 `os.killpg(os.getpgid(p.child_pid), SIGKILL)` 였다. 여기엔 러너를
    통째로 죽이는 함정이 둘 있다:
      · `child_pid` 가 0 이면 `os.getpgid(0)` = **내 프로세스 그룹**이다(POSIX 규약:
        0=호출자). 그대로 killpg 하면 러너와 **부모 셸까지** SIGKILL 된다.
      · 자식이 setsid 를 안 했거나(=부모 그룹 상속) pid 가 이미 거둬져 재사용됐으면
        역시 내 그룹이 나온다.
    SIGKILL 이라 트레이스백도 종료 메시지도 없이 프로세스가 사라진다 — 실제로
    "출력 없이 exit 1 로 러너가 죽는" 미해결 증상의 후보다. 그래서 대상 pgid 를
    내 것과 대조하고, 같으면 쏘지 않고 진단만 남긴다(PYTMUX_TEST_SELFKILL_LOG).
    """
    if not isinstance(child_pid, int) or child_pid <= 0:
        return                       # 0=내 그룹, 음수=렌더 전용(-1) — 둘 다 대상 아님
    pgid = os.getpgid(child_pid)
    if pgid == os.getpgid(0):
        path = os.environ.get("PYTMUX_TEST_SELFKILL_LOG")
        msg = (f"[selfkill-guard] child_pid={child_pid} 의 pgid={pgid} 가 러너 자신의 "
               f"그룹이라 SIGKILL 을 취소했다(pid={os.getpid()})\n")
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(msg)
                f.flush()
                os.fsync(f.fileno())
        print("  " + msg.rstrip(), file=sys.stderr, flush=True)
        return
    os.killpg(pgid, signal.SIGKILL)


def cleanup(srv, endpoint):
    """패널 자식 프로세스를 정리하고 (Unix) 소켓 파일 제거(루프는 중단하지 않음)."""
    srv.running = False
    for s in list(srv.sessions.values()):
        for t in s.tabs:
            for p in t.window.panes():
                try:
                    if p.pty is not None:
                        # 크로스플랫폼: pty_backend 가 OS 별 종료를 추상화(Unix
                        # SIGKILL / Windows TerminateProcess).
                        p.pty.kill()
                        # ☠ 닫기 전에 리더를 뗀다(pytmux-776). 안 떼면 루프 selector 맵에
                        # **닫힌 fd 의 키**가 남는다 — 커널(kqueue/epoll)은 close 와 함께
                        # 등록을 지우지만 asyncio 는 모른다. 같은 루프에서 다음에 그 번호를
                        # 받은 소켓은 `add_reader` 가 events 가 같다고 콜백만 갈아 끼우고
                        # 커널에는 등록하지 않아 **영원히 못 읽는다**(서버는 답을 썼는데
                        # 클라가 5초 타임아웃 — test_issue_pane_context 실측).
                        p.pty.stop_reader()
                        p.pty.close()
                        # ⛔ SIGKILL 만 쏘고 안 거두면 좀비로 남는다 — 프로덕션 킬
                        # 경로(servertree.py·serverpty.py)는 전부 kill 직후
                        # reap(block=…)을 잇는다(serverpty.py:228 "SIGKILL 이므로
                        # 블로킹 회수 안전"과 동형). 여기만 빠져 있었다: run.py 는
                        # **한 프로세스**에서 수백 개 테스트를 돌리므로(§모듈 경계
                        # 전역 누출 가드 주석 참조) 안 거둔 좀비가 스위트 내내
                        # 프로세스 테이블에 쌓이고, 그 누적이 claude-code 플러그인의
                        # 동기 `ps`/`lsof` 서브프로세스 호출(transcript.py
                        # _default_ps_list/_default_open_jsonl — 이벤트 루프를
                        # 직접 블록한다)을 점점 느리게 만들어 무관해 보이는 다른
                        # 무거운 federation 테스트(test_remote_no_mixing_guards
                        # 등)를 90초 타임아웃으로 떨어뜨렸다(pytmux/pytmux-220 실측:
                        # 그 테스트를 매단 스레드가 바로 그 subprocess.communicate
                        # select() 안에 있었다).
                        p.pty.reap(block=True)
                    elif not IS_WINDOWS:
                        _killpg_not_self(p.child_pid)
                        if isinstance(p.child_pid, int) and p.child_pid > 0:
                            try:
                                os.waitpid(p.child_pid, 0)
                            except ChildProcessError:
                                pass
                except Exception:
                    pass
    # 서버가 게시한 자기 pid(pytmux-435). 전송 종류와 무관하게 남으므로 여기서
    # 함께 치운다 — 안 치우면 한 러너가 띄우는 수백 대의 pid 파일이 상태 디렉터리에
    # 그대로 쌓인다(아래 포트파일·토큰과 같은 사유).
    with contextlib.suppress(OSError, ValueError):
        os.unlink(ipc.server_pidfile(endpoint))
    if not ipc.is_tcp(endpoint):
        try:
            if os.path.exists(endpoint):
                os.unlink(endpoint)
        except OSError:
            pass
        return
    # TCP: 소켓 파일 대신 포트파일·토큰이 그 자리다. 이름이 서버마다 달라 충돌은
    # 없지만, 한 러너가 수백 대를 띄우므로 안 치우면 상태 디렉터리에 그만큼 쌓인다.
    # ⛔ error.log 는 **안 지운다** — teardown 이 정리 뒤에 그걸 읽어 단언한다.
    for path in (ipc.portfile_for(endpoint), ipc.token_path(endpoint)):
        with contextlib.suppress(OSError, ValueError):
            os.unlink(path)


# ── 서버 예외 로그 가드(§10-3⑤) ────────────────────────────────────────────
# 서버는 데몬이라 stderr 가 /dev/null 이고, 예외를 삼킨 뒤 `_log_error` 로
# `<state_base>.error.log` 에만 남긴다(그게 그 설계의 의도다 — 한 클라의 실패가 서버를
# 죽이지 않게). 그래서 **테스트가 초록불인데 서버가 매 프레임 터지고 있는** 상태가
# 성립한다: 실제로 그런 결함을 여러 번 사람이 로그를 읽어야 발견했다(§9.1 델타
# 베이스라인 레이스가 그 예 — 예외가 로그로만 끝나고 클라는 살아남았다).
# 이 가드는 그걸 **모든 테스트에 자동으로** 붙인다: teardown 시점에 error.log 에
# 트레이스백 블록이 있으면 그 테스트를 실패시킨다.
#
# 의도적으로 예외를 내는 테스트는 `teardown(..., allow_errors=True)` 또는
# `allow_errors=("where 조각", …)` 로 **좁게** 예외 처리한다(전면 off 금지 —
# 그러면 가드가 있으나 마나다).
_TB_HEAD = "Traceback (most recent call last):"


def server_error_blocks(sock) -> list:
    """서버가 남긴 예외 블록 목록(`==== 시각 [where] ====` 단위).

    `_log_error` 는 진단 로그(claude_format_unrecognized 등 예외 없는 호출)에도
    쓰이는데 그때 트레이스백 자리는 `NoneType: None` 이다 — **그건 예외가 아니므로
    세지 않는다**(안 그러면 정상 진단이 전 스위트를 빨갛게 만든다)."""
    out = []
    base = ipc.state_base(sock)
    for path in (base + ".error.log", base + ".client.crash.log"):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for chunk in text.split("\n==== "):
            if _TB_HEAD in chunk:
                out.append(("==== " + chunk).strip())
    return out


def _block_where(block: str) -> str:
    """블록 헤더 `==== <시각> [<where>] ====` 에서 where 라벨만 뽑는다(없으면 "")."""
    head = block.split("\n", 1)[0]
    if "[" in head and "]" in head:
        return head[head.index("[") + 1:head.rindex("]")]
    return ""


def assert_no_server_errors(sock, allow=False):
    """error.log 에 트레이스백이 남았으면 실패시킨다.

    allow=True 면 전부 허용(권장하지 않음), 문자열/시퀀스면 그 **where 라벨의 접두**와
    맞는 블록만 허용한다. 왜 '블록 본문 부분문자열'이 아니라 '라벨 접두'인가 —
    부분문자열이면 `expected_thing` 허용이 `unexpected_thing` 까지 허용한다(실제로
    자기검증 테스트에서 밟았다). 접두 매칭은 `remote_attach` 로
    `remote_attach(/tmp/x.sock)` 를, `slow client dropped` 로
    `slow client dropped (write backpressure)` 를 덮으면서 다른 라벨은 안 덮는다."""
    if allow is True:
        return
    allowed = (allow,) if isinstance(allow, str) else tuple(allow or ())
    bad = [b for b in server_error_blocks(sock)
           if not any(_block_where(b).startswith(a) for a in allowed)]
    if bad:
        head = bad[0].splitlines()
        raise AssertionError(
            "서버가 예외를 로그로만 삼켰다(%d블록) — 조용한 실패:\n%s"
            % (len(bad), "\n".join(head[:14])))


def _discard_temp(path, prefix):
    r"""`server_only` 가 만든 임시물을 지운다 — **우리 접두사인 것만.**

    종전엔 teardown 이 환경변수만 풀고 파일은 뒀다. 서버 하나당 임시 토큰 DB 하나와
    캡처 디렉터리 하나가 상자의 `TMP` 에 **영구히** 쌓인다는 뜻이고, 스위트는 서버를
    수백 곳에서 띄운다. 이 상자 실측(2026-09-02): `pytmux-db-*` **2393개** ·
    `pytmux-cap-*` **2847개**. 아무도 그것을 세지 않았고 아무도 지우지 않았다
    (pytmux-435 ④ 가 같은 부류를 playground 에서 1463개로 셌다).

    ⛔ **접두사를 확인하고 지운다.** 테스트가 **자기 값을 세운** 회차(캡처 override
    자체를 재는 시험 등)의 파일을 대신 지우면 그 시험을 망친다. SQLite WAL 사이드카
    (`-wal`/`-shm`)도 함께 거둔다 — 안 그러면 이름만 다른 잔여가 남는다."""
    if not path or prefix not in os.path.basename(path):
        return
    for p in (path, path + "-wal", path + "-shm"):
        _remove_or_defer(p)


# Windows 는 열린 파일을 못 지운다(WinError 32). 서버가 내려간 직후에도 SQLite 연결이 아직
# 거둬지지 않아 쥐고 있을 수 있다(CI windows 3.13 · pytmux-773). ⛔ 그 자리에서 기다리지 않는다 —
# 한때 teardown 마다 gc.collect + 20×50ms 를 기다리게 했더니, 서버 객체를 테스트가 끝까지 쥐는
# test_client 에서는 **매번** 상한까지 기다려 시험 하나가 0.5→3.5초가 됐고 Windows 스위트가
# 15분 상한에 잘렸다. 못 지운 것은 여기 적어 두고 다음 teardown·프로세스 끝에 다시 친다.
_DEFERRED_TEMP: list = []


def _remove_or_defer(p) -> None:
    try:
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
        elif os.path.exists(p):
            os.remove(p)
    except PermissionError:
        if os.name == "nt" and p not in _DEFERRED_TEMP:
            _DEFERRED_TEMP.append(p)   # 나중에 다시 — 그래도 남으면 sweep_stale_temp 가 본다
    except OSError:
        pass


def flush_deferred_temp(collect: bool = False) -> None:
    """미뤄 둔 임시물을 다시 친다. `collect` 면 먼저 가비지를 한 번 거둔다(프로세스 끝·측정용)."""
    if not _DEFERRED_TEMP:
        return
    if collect:
        import gc
        gc.collect()
    pending = list(_DEFERRED_TEMP)
    _DEFERRED_TEMP.clear()
    for p in pending:
        _remove_or_defer(p)


import atexit  # noqa: E402
atexit.register(flush_deferred_temp, True)


def sweep_stale_temp(hours: float = 24.0) -> int:
    r"""**이전** 런들이 남긴 우리 접두사 임시물을 거둔다(스위트 시작 1회). 지운 수.

    teardown 이 자기 것을 거두게 된 뒤에도 **이미 쌓인 것**은 그대로 남는다 — 그것이
    이 함수다(pytmux-435 ④ 「임시 토큰 DB 에 수명을 준다」의 시험 쪽 몫).

    ⛔ **나이로 가른다.** 병렬로 도는 다른 런이 지금 쥐고 있는 것을 지우면 그 런을
    망친다 — `hours` 보다 오래된 것만 본다. 그리고 **우리가 지은 이름만** 본다
    (`pytmux-db-`·`pytmux-cap-`) — 접두사 밖으로 넓히지 않는다(저장소 안전 규율의
    「이름 매칭으로 넓히지 않는다」와 같은 결이다)."""
    cutoff = time.time() - hours * 3600
    tmp = tempfile.gettempdir()
    gone = 0
    try:
        names = os.listdir(tmp)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith("pytmux-db-") or name.startswith("pytmux-cap-")):
            continue
        p = os.path.join(tmp, name)
        try:
            if os.path.getmtime(p) > cutoff:
                continue
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)
            gone += 1
        except OSError:
            continue                  # 남의 것·권한·경합은 그냥 넘긴다
    return gone


async def _reap_serve(task, timeout=2.0):
    """취소한 `serve` 태스크를 **실제로 거둔다**(pytmux-453).

    ⛔ 종전에는 `cancel()` 만 하고 끝냈다. 그러면 `serve()` 는 자기 `async with
    server:` 를 못 빠져나와 **listen 소켓이 안 닫히고**, 그 안에서 띄운 루프 다섯
    (`_flush_loop`·`_autorename_loop`·`_usage_loop`·`_liveness_loop`·
    `server_background`)도 취소되지 않는다. 한 이벤트 루프에서 서버를 여러 번 띄우는
    테스트(페더레이션 E2E)에서는 그것이 **회차마다 쌓인다** — 실측(2026-09-03 ·
    macOS · 14회차): **fd 10 → 30 · 산 태스크 7 → 15**, 그중 `_capture_version`
    (executor 로 `p4 changes` 를 부르는 태스크)이 여덟까지 겹쳤다.

    그 누적이 곧 pytmux-453 의 「`remote_attach` 가 간헐적으로 병합에 실패한다」가
    나던 **조건**이다: 같은 이슈의 실측이 서버 둘을 «별 프로세스»로 띄우면 20/20
    병합이고, **한 프로세스에 서버가 쌓인 조건**에서만 1/4~3/4 로 실패한다고 갈라
    놓았다. 제품이 아니라 이 자리가 그 조건을 만들고 있었다.

    ⚠ **그래도 맨 `await task` 는 안 된다** — 거두지 못하는 형상이 실제로 있고(무엇이
    막는지는 `_close_client_conns` 머리말), 그 자리에서 무한정 기다리면 스위트가
    통째로 매단다. 그래서 시한을 걸고, **못 거두면 그냥 두고 간다** — 그것이 곧 종전
    거동이라 나빠지지 않는다.
    """
    # ⛔ `asyncio.wait_for` 를 쓰지 않는다(실측으로 **매달렸다**): 시한이 끝나면 그것은
    # 안쪽 태스크를 취소하고 **그 취소가 끝나기를 무한정 기다린다**.
    # `asyncio.wait` 는 취소도 안 하고 예외도 안 던진다 — 시한 안에 끝나면 거두고,
    # 안 끝나면 **그냥 두고 간다**(그것이 곧 종전 거동이라 나빠지지 않는다).
    await asyncio.wait({task}, timeout=timeout)


def _close_client_conns(srv) -> None:
    """서버에 붙어 있는 클라 연결을 닫는다 — **거두기 전에** 해야 한다.

    ☠ 여기가 이 고침의 진짜 관문이었다(2026-09-03 · Python 3.13.13 실측). `serve()` 는
    `async with server:` 안에서 도는데, 그 블록을 나갈 때 3.12+ 의 `Server.wait_closed()`
    는 **살아 있는 클라 핸들러가 끝나기를 기다린다**. 그래서 클라가 붙은 채로 serve
    태스크를 거두려 하면 영영 안 끝난다 — 전체 스위트에서 `test_client` 여러 건이
    90초 타임아웃(hang)으로 떨어졌고, 그것이 종전 코드가 **await 를 피한** 진짜 이유다
    (그 주석은 증상만 알고 기제는 몰랐다).

    대조군까지 재서 못 박았다: 같은 형상에서 클라를 끊자 그 자리에서 끝난다.
    ⇒ 그러니 «먼저 클라를 끊고, 그다음 거둔다». 실제 종료(kill-server)가 하는 순서와
    같다 — 서버가 죽으면 클라 연결은 어차피 끊긴다.
    """
    for c in list(getattr(srv, "clients", ()) or ()):
        with contextlib.suppress(Exception):
            if getattr(c, "writer", None) is not None:
                c.writer.close()


async def teardown(srv, task, sock, allow_errors=False):
    # ⛔ **먼저 멈추고, 그다음 해체한다**(pytmux-453). 순서가 중요하다:
    # 종전에는 `cleanup`(패널 PTY 를 SIGKILL) 이 먼저였고 serve 는 취소만 해 뒀다 —
    # 취소된 코루틴이 **나중에** 돌기 때문에 그 순서로도 사고가 안 났다. 그런데
    # 아래처럼 취소를 **그 자리에서 거두면** 남은 코루틴이 곧바로 한 걸음 더 도는데,
    # 그때 패널 PTY 는 이미 죽어 있어 `_induce_redraw_all → pty.set_winsize` 가
    # 터진다(실측: test_remote 8건이 「서버가 예외를 로그로만 삼켰다」로 붉어졌다).
    # 그러니 서버를 **먼저** 세우고, 아무도 안 도는 상태에서 PTY 를 거둔다.
    srv.running = False
    _close_client_conns(srv)            # ⛔ 거두기 전에(_close_client_conns 머리말)
    task.cancel()
    # 취소한 것을 **거둔다**. 종전엔 여기서 멈추고 asyncio.run 의 마무리에 맡겼는데,
    # 그러면 한 루프 안에서 서버를 여러 번 띄우는 테스트가 회차마다 앞 서버를 통째로
    # 이고 간다(`_reap_serve` 머리말의 실측).
    await _reap_serve(task)
    cleanup(srv, sock)
    # server_only 가 주입한 캡처 격리 override 를 해제 — 같은 프로세스의 다른
    # 테스트(capture_dir 의 비-override 동작을 검증하는 test_capture_dir_project_and_override
    # 등)에 새지 않게 한다.
    # ⛔ 값을 버리지 말고 **그 자리에서 거둔다** — 종전엔 환경변수만 풀어서 파일이
    #    상자에 영구히 쌓였다(`_discard_temp` 주석의 실측 5240건).
    # 서버가 쥔 토큰 DB 연결을 **닫고** 지운다 — Windows 는 열린 파일을 못 지운다. 종전엔
    # 연결이 가비지로 거둬지길 기다렸는데, 3.13 에서는 gc.collect 뒤에도 남아 매번
    # 「임시 토큰 DB 가 남았다」였다(pytmux-773 · CI windows 3.13).
    # 취소가 못 멈춘 토큰 동기화 한 바퀴(스레드)가 아직 돌면 끝나기를 기다린다 — 그 바퀴가 연
    # DB 연결은 바퀴 끝에서 닫힌다(pytmux-776 · CI windows 3.13 「임시 토큰 DB 가 남았다」).
    # `_reap_serve` 의 2초 시한보다 그 바퀴가 길 수 있다.
    inflight = getattr(srv, "_token_sync_inflight", None)
    if inflight is not None:
        await asyncio.wait({inflight}, timeout=20.0)
    db = getattr(srv, "_tokens_db", None)
    if db is not None and hasattr(db, "close"):
        try:
            db.close()
        except Exception:
            pass
        srv._tokens_db = None
    flush_deferred_temp()              # 앞 회차가 못 지운 것(Windows) — 기다리지 않고 한 번만
    _discard_temp(os.environ.pop("PYTMUX_CAPTURE_DIR", None), "pytmux-cap-")
    _discard_temp(os.environ.pop("PYTMUX_TOKENS_DB", None), "pytmux-db-")
    os.environ.pop("PYTMUX_PTY_HOST", None)
    # 정리 **뒤에** 검사한다 — 종료 경로에서 나는 예외까지 잡는다. 소켓 파일은 이미
    # 지워졌지만 error.log 는 남아 있다(경로가 다르다).
    assert_no_server_errors(sock, allow=allow_errors)


@contextlib.asynccontextmanager
async def running_server(allow_errors=False):
    """서버를 기동하고 블록 종료 시 정리하는 컨텍스트 매니저(1-6). 스위트 전반의
    `srv, task, sock = await server_only()` + try/finally `await teardown(...)`
    보일러플레이트(214곳)를 `async with running_server() as (srv, task, sock):`
    한 줄로 줄인다 — 예외 경로에서도 teardown 누락이 없다. 신규/리팩터 테스트 권장."""
    srv, task, sock = await server_only()
    try:
        yield srv, task, sock
    finally:
        await teardown(srv, task, sock, allow_errors=allow_errors)


def _feature_modules_from_canon():
    """기능 이름(기능 모듈의 `NAME` — 와이어 글자) → 모듈 경로. 정본 `features.FEATURE_PACKAGES`
    의 차례 그대로, 각 패키지 `__init__.py` 의 `NAME = "…"` 줄을 **AST 로** 읽는다(import 하지
    않는다 — harness 가 기능을 미리 실어 두면 지연 import·무게 시험이 공허해진다).

    ⛔ 한 패키지라도 `NAME` 을 못 읽으면 크게 넘어진다(빈 표로 모집단이 조용히 줄지 않게)."""
    import ast
    from pytmuxlib import features
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = {}
    for mod in features.FEATURE_PACKAGES:
        path = os.path.join(root, *mod.split("."), "__init__.py")
        with open(path, encoding="utf-8") as fp:
            tree = ast.parse(fp.read())
        names = [node.value.value for node in tree.body
                 if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                 and any(isinstance(t, ast.Name) and t.id == "NAME" for t in node.targets)]
        if len(names) != 1:
            raise RuntimeError(f"{path}: 모듈 최상위 `NAME = \"…\"` 를 하나 못 읽었다 ({names!r})")
        out[names[0]] = mod
    return out


#: 기능 이름(옛 `pytmuxlib/plugins/<이름>` 디렉터리 이름 = 기능 모듈의 `NAME`) → 모듈 경로.
#: 이름으로 모듈을 짓던 시험들이 이 표 한 곳을 본다. 정본은 `features.FEATURE_PACKAGES`
#: 이고(플러그인 제거 S13b · pytmux-812) 이 표는 그 파생이다 — 손으로 줄을 적지 않는다.
FEATURE_MODULES = _feature_modules_from_canon()


def feature_dir(name) -> str:
    """기능 이름 → 그 패키지 디렉터리(절대 경로). `plugins/` 밖으로 이사한 기능도 맞는다."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, *FEATURE_MODULES[name].split("."))


def feature_modname(name, sub=None) -> str:
    """기능 이름(+ 하위 모듈) → import 경로."""
    return FEATURE_MODULES[name] + (f".{sub}" if sub else "")


def feature_module(name, sub=None):
    """기능 이름(+ 하위 모듈) → import 한 모듈."""
    import importlib
    return importlib.import_module(feature_modname(name, sub))


@contextlib.contextmanager
def patched(mod, **attrs):
    """모듈 전역을 **이 블록 동안만** 갈아끼운다(끝나면 예외가 나도 되돌린다).

    테스트가 `mod.func = lambda …` 로 모듈 전역을 덮고 안 되돌리면, run.py 는 전
    모듈을 **한 프로세스**에서 돌리므로 그 치환이 뒤따르는 **모든 테스트 모듈**에
    그대로 남는다. 실측(2026-07-26): test_claude_resume_transparency/-verify 가
    servermixin.screen_text/claude_state 를 영구 치환해 그 뒤의 test_server(56) ·
    test_token_saver(5) · test_transcript_wiring(5) **66건**이 깨졌다 — 화면이 늘
    "화면"·상태가 늘 "limit" 이 되니 스크랩 계열 오라클이 통째로 무너진다. 각 모듈을
    격리 실행하면 초록이라 "기존 결함"으로 오해되기 쉬웠다(전체=적색/격리=녹색이면
    결함이 아니라 **오염**을 의심할 것).

    원래 값이 없던 속성은 블록이 끝나면 지운다(덮어쓴 게 아니라 새로 만든 것이므로).
    """
    sentinel = object()
    saved = {k: getattr(mod, k, sentinel) for k in attrs}
    for k, v in attrs.items():
        setattr(mod, k, v)
    try:
        yield mod
    finally:
        for k, v in saved.items():
            if v is sentinel:
                delattr(mod, k)
            else:
                setattr(mod, k, v)


def pane_text(pane):
    """패널의 현재 렌더 결과를 텍스트로(스타일 제외)."""
    rows, _ = pane.render(False)
    return "\n".join("".join(seg[0] for seg in row) for row in rows)


def hush_pane(pane) -> bool:
    """패널에 붙은 **진짜 셸이 화면에 더 못 쓰게** 한다 → 붙어 있었나(pytmux/pytmux-384).

    스크롤백을 심어 두고 재는 시험(`pane.feed(...)`)은 그 패널에 **진짜 PTY 가 붙어
    있다**는 것을 잊기 쉽다. `serverpty._shell_argv_env` 가 띄우는 것이 OS 마다 다르다:
    POSIX 는 `$SHELL`→`/bin/sh`(대개 조용하다), Windows 는
    `PYTMUX_SHELL`→`COMSPEC`→`cmd.exe`(**배너를 찍고 ConPTY 가 화면을 정리한다**).
    그래서 같은 시험이 리눅스에서는 늘 초록이고 Windows 에서는 늘 빨갛다 — 회귀가
    아니라 «처음부터 그랬다».

    덮이는 순간은 **양보 지점**이다: `search_all_panes` 는 단일 스레드 루프에 숨 쉴
    틈을 주려고 패널마다 `await asyncio.sleep(0)` 을 한다. 그 틈에 루프가 pty 를
    드레인하고, 배너가 심어 둔 줄을 지운다(실측 2026-08-23: 심은 줄 셋이 전부
    `Microsoft Windows [Version …]` 으로 바뀌거나 빈 화면이 됐다).
    ⛔ **그 `sleep(0)` 을 걷어서 고치지 마라** — 그것은 제품의 장치이고, 그것을 재는
    시험이 바로 옆에 있다(`test_search_all_yields_the_loop_between_panes`).

    ★ 그래서 «리더»를 끊는다. 이 한 줄이면 그 뒤로 **어느 OS에서도** 셸의 바이트가
    화면에 닿지 않는다:
      · POSIX(`pty_backend._UnixPty`)  — `loop.remove_reader(fd)`. 콜백이 안 걸린다.
      · Windows(`pty_backend._WinPty`) — `_stop` 을 세운다. 리더 **스레드**가 이미
        `call_soon_threadsafe` 로 넘겨 둔 조각까지 `_deliver` 가 그 깃발을 보고
        버린다(그 파일의 `_deliver`). ⇒ «이미 큐에 든 것»도 안 샌다.
    ⚠ 그러니 **심기 전에** 부른다 — 뒤에 부르면 이미 덮인 것을 못 되돌린다.
    ⚠ 그리고 패널이 **생긴 직후**(그 사이에 `await` 가 없게) 부르는 것이 가장 싸다.
      그러면 리더가 한 번도 안 돌아 배너가 아예 화면에 못 닿는다.

    ⛔ 셸을 죽이지도 pty 를 닫지도 않는다 — `cleanup()` 이 그대로 회수한다
    (`stop_reader` 는 멱등이라 그쪽에서 다시 불러도 무해하다).
    ⛔ 「조용한 셸을 골라 주기」로 고치지 않는다 — `PYTMUX_SHELL` 을 세우면 그 값이
      **제품 코드가 읽는 손잡이**라, 시험이 재는 대상을 시험이 바꾸는 자리가 된다.
    """
    stop = getattr(getattr(pane, "pty", None), "stop_reader", None)
    if stop is None:            # host 모드·가짜 pty — 막을 입이 없다
        return False
    stop()
    return True


async def _poll(sleep, cond, timeout, step, snapshot=None, settle=8):
    """폴링 코어 — `wait_until`/`wait_for`(+ settled 변형) 넷의 **단일 구현**.

    sleep(step) 만 다르다(Textual 은 `pilot.pause` 로 프레임을 돌려야 렌더가 진행되고,
    서버측 테스트는 `asyncio.sleep`). snapshot 이 있으면 스톨 감지(정착-오답) 변형.
    반환 = (성공?, 마지막 스냅샷 repr 또는 None)."""
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout
    prev, stable, snap = object(), 0, None   # prev=센티넬(첫 비교는 반드시 '변함')
    while True:
        try:
            if cond():
                return True, None
        except Exception:
            pass
        if snapshot is not None:
            try:
                snap = snapshot()
            except Exception:
                snap = None
            if snap == prev:
                stable += 1
                if stable >= settle:
                    return False, repr(snap)   # 수렴했는데 조건 미충족 = 스톨
            else:
                stable, prev = 0, snap
        if loop.time() >= end:
            return False, repr(snap) if snapshot is not None else None
        await sleep(step)


async def wait_for(cond, timeout=4.0, step=0.05):
    """`wait_until` 의 **pilot 없는** 판(서버측 테스트용). cond() 참이면 True.

    Textual 앱이 없는 테스트(`server_only()`·소켓 왕복·pty-host)는 종전에 고정
    `asyncio.sleep(N)` 뒤 단언했다 — 느린/부하 높은 러너에서 정확히 같은 플레이크가
    난다(클라측 고정 `pilot.pause` 와 동형). 조건 대기는 이걸 쓴다. 호출부는 반환 후에도
    동일 조건을 단언해 실패 메시지를 보존한다.

    주의: **의미 있는 지연**(grace 타이머 만료·디바운스 경과를 *일으키는* 대기)은
    폴링으로 바꾸면 안 된다 — 그건 조건 대기가 아니라 시간 자체가 입력이다."""
    ok, _ = await _poll(asyncio.sleep, cond, timeout, step)
    return ok


async def wait_for_settled(cond, snapshot, timeout=4.0, step=0.05, settle=8):
    """`wait_until_settled`(스톨 워치독)의 pilot 없는 판 — (성공?, 진단).

    resume/재시작/페더레이션처럼 "진행하다 멈추는" 서버측 절차에서, 관측치가 연속
    불변인데 조건 미충족이면 timeout 을 다 쓰지 않고 **무엇에 멈췄는지** 돌려준다."""
    return await _poll(asyncio.sleep, cond, timeout, step, snapshot, settle)


async def wait_until(pilot, cond, timeout=4.0, step=0.05):
    """cond() 가 참이 될 때까지 pilot.pause(step) 로 폴링한다(최대 timeout). 참이 되면
    True, 시간 초과면 False. 고정 `pilot.pause(N)` + 단언 패턴의 CI 플레이크(느린
    Windows 러너에서 모달 push·키 처리·렌더가 N 초 안에 안 끝남)를 없앤다 — Unix 에선
    조건 충족 즉시 빠르고, 느린 환경에선 timeout 까지 인내한다. 호출부는 반환 후에도
    동일 조건을 단언해(실패 메시지 보존) 의미를 유지한다."""
    ok, _ = await _poll(pilot.pause, cond, timeout, step)
    return ok


async def wait_until_settled(pilot, cond, snapshot, timeout=4.0, step=0.05,
                             settle=8):
    """`wait_until` 의 **스톨 감지** 변형(로드맵 #3 test-infra 스톨 워치독).

    cond() 참까지 폴링하되, 관측 상태 `snapshot()` 이 `settle` 회 **연속 불변**인데도
    cond 가 아직 거짓이면 = 화면/상태가 **수렴했는데 조건이 안 맞음**(정착-오답 스톨)
    으로 보고, timeout 까지 안 기다리고 즉시 `(False, repr(snapshot))` 을 돌려준다 —
    바 타임아웃과 달리 **무엇에 수렴했는지** 진단을 준다. 상태가 계속 변하면(진행 중)
    timeout 까지 인내(느린 CI 흡수). cond 참이면 `(True, None)`. 호출부는 반환 후에도
    동일 조건을 단언해 실패 메시지를 보존한다.

    '수렴-오답'과 '느려서 아직'을 가르는 게 핵심: 렌더가 멈췄는데 조건 미충족이면
    더 기다려도 소용없으니 빠르게 진단 실패시키고, 아직 프레임이 흐르면 인내한다."""
    return await _poll(pilot.pause, cond, timeout, step, snapshot, settle)


async def wait_mounted(pilot, screen=None, child=None, timeout=4.0, step=0.05):
    """맨 위 화면이 `screen` 이고 **자식까지 마운트될 때까지** 기다린 뒤 그 화면을 돌려준다.

    이게 왜 따로 필요한가 — `push_screen` 직후 `len(screen_stack) > 1` 은 **이미 참**이라
    그걸로 폴링하면 0회 대기가 되고, 곧이어 `query_one(...)` 이 `NoMatches` 로 깨진다
    (실측 3건). 그래서 이 저장소는 마운트 대기를 **"폴링으로 못 옮기는 부류"** 로 분류하고
    고정 `pilot.pause(0.1~0.4)` 를 남겨 뒀다.

    그런데 못 옮기는 것이 아니라 **폴링 조건이 틀렸던 것**이다(2026-07-27j 실측): 화면
    자체가 아니라 **자식이 생겼는가**(`screen.query(child)`)를 보면 정확히 그 대기다.
    확인 방법 = 뮤테이션 — 이 대기를 통째로 지우면 `No nodes match 'TextArea' on
    ComposePromptScreen()` 로 깨지고, 이 대기로 바꾸면 통과한다. 즉 고정 pause 부채의
    가장 큰 덩어리가 이주 가능하다.

    `screen` = 클래스 또는 클래스 이름(문자열). `child` = 위젯 타입/셀렉터(생략하면
    화면 마운트까지만). 실패해도 예외를 던지지 않는다 — 호출부가 반환된 화면으로
    단언해 실패 메시지를 자기 문맥으로 남긴다(다른 wait_* 헬퍼와 같은 규약)."""
    def _ok():
        top = pilot.app.screen_stack[-1]
        if screen is not None:
            name = screen if isinstance(screen, str) else screen.__name__
            if top.__class__.__name__ != name:
                return False
        if not top.is_mounted:
            return False
        return bool(top.query(child)) if child is not None else True

    await _poll(pilot.pause, _ok, timeout, step)
    return pilot.app.screen_stack[-1]


def info_shown(scr):
    """InfoScreen 목록이 **지금 실제로 들고 있는** 표시 줄(제목·닫기 `[x]` 는 뺀다).

    ListItem 마다 마운트된 Label 이 하나씩 있어야 그 줄이 「보인다」 — 없는 항목은 None
    으로 남겨, 아래 `info_settled` 가 그 창을 정착으로 읽지 않게 한다."""
    from textual.widgets import Label
    shown = []
    for item in scr.query("#info ListItem"):
        labels = [lb for lb in item.query(Label) if lb.is_mounted]
        shown.append(str(labels[0].render()) if len(labels) == 1 else None)
    return shown


def info_settled(scr):
    """InfoScreen 이 **의도한 표시 줄을 다 그렸나**(pytmux-876).

    ⛔ `#info ListItem` 이 있다는 것은 본문이 있다는 뜻이 아니다. InfoScreen 은 compose 로
    원본 줄을 한 번 짓고, 마운트 뒤 `_rewrap` 이 박스 폭에 맞춰 `clear()` → `extend()` 로
    다시 짓는다 — 그 사이에 **ListItem 은 있는데 Label 이 없는** 프레임이 몇 개 지나간다
    (로컬 실측: 지우는 쪽은 Label 이 먼저 빠지고, 붙이는 쪽은 ListItem 이 먼저 선다).
    그 창에서 `query(Label)` 은 제목과 `[x]` 만 준다 — `"version [x]"`(pytmux-773) ·
    `"플랜 · 거부 [x]"`(pytmux-838) · `"키 · 마우스 [x]"`(pytmux-876)가 전부 그 한 창이다.
    그래서 「목록이 들고 있는 줄 == 화면이 지금 폭에서 보이려는 줄」 을 묻는다."""
    try:
        want = scr._wrap_lines(scr._lines)
        shown = info_shown(scr)
    except Exception:
        return False
    if not want:                       # 빈 판은 `screen.empty` 한 줄을 그린다
        return len(shown) == 1 and shown[0] is not None
    return shown == [str(w) for w in want]


async def wait_info_settled(pilot, timeout=4.0, step=0.05):
    """맨 위 InfoScreen 이 마운트되고 **표시 줄까지 정착할 때까지** 기다린 뒤 그 화면을
    돌려준다(pytmux-876). 본문을 읽는 InfoScreen 시험은 `wait_mounted(child=…)` 대신 이것을
    쓴다. 실패해도 던지지 않는다 — 호출부가 자기 문맥으로 단언한다(`wait_mounted` 규약)."""
    scr = await wait_mounted(pilot, "InfoScreen", timeout=timeout, step=step)
    if scr.__class__.__name__ == "InfoScreen":
        await _poll(pilot.pause, lambda: info_settled(scr), timeout, step)
    return scr


async def drain(reader, store, timeout=0.8, until=None):
    """소켓에서 timeout 동안 들어오는 메시지를 store(list)에 모은다.

    until(store) 술어를 주면 만족 즉시 반환한다. Windows(TCP+ConPTY)는 메시지
    왕복이 느려 고정 창이 빠듯하므로, 호출부는 넉넉한 timeout + until 로 "조건 충족
    시 조기 반환"을 쓰면 Unix 에선 빠르고 Windows 에선 인내한다.
    """
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        try:
            msg = await asyncio.wait_for(pytmux.read_msg(reader),
                                         timeout=max(0.01, end - loop.time()))
        except asyncio.TimeoutError:
            break
        if msg is None:
            break
        store.append(msg)
        if until is not None and until(store):
            break


async def first_session(srv, timeout=1.0):
    """세션이 생길 때까지 대기 후 첫 세션 반환."""
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if srv.sessions:
            return next(iter(srv.sessions.values()))
        await asyncio.sleep(0.02)
    return next(iter(srv.sessions.values())) if srv.sessions else None


def make_app(sock, cfg=None, session=None):
    # 테스트 UI 단언은 한국어 라벨 기준(§6 i18n 이전 작성)이다. 앱은 환경 LANG 으로
    # 로케일을 정하므로(CI 는 ko 가 아닐 수 있음) cfg 에 lang=ko 를 기본 주입해
    # 결정론적으로 만든다(테스트가 명시 lang 을 주면 그대로 둔다).
    cfg = dict(cfg or {})
    cfg.setdefault("lang", "ko")
    return pytmux.build_client_app(sock, cfg, session)


async def max_loop_gap(awaitable_factory, *, step=0.005, settle=0.02):
    """`awaitable_factory()` 를 await 하는 동안 **이벤트 루프가 최대 몇 초 멈췄는지** 잰다.

    서버는 단일 스레드 asyncio 라, 어떤 경로가 동기 I/O(서브프로세스·대형 fs 스캔·
    느린 소켓)를 루프에서 돌리면 그동안 전 클라의 프레임·입력·ping 이 모두 멎는다.
    이 저장소는 그 결함(blocking-on-loop)을 **네 번** 겪었고(claude-name-sync S-3,
    autorename P8, mdir LIV, 그리고 코어 _pane_cwd/ncd/p4 — 2026-07-17), 매번 코드
    리뷰로만 잡았다. 이 헬퍼는 그걸 **런타임 단언**으로 바꾼다.

    원리: 5ms 마다 깨는 하트비트 태스크를 띄우고 실제 깬 간격의 최댓값을 본다.
    루프가 X 초 막히면 하트비트도 X 초 못 깨므로 gap≈X 가 된다. 오프로드된 경로는
    작업이 아무리 길어도 gap 이 step 수준에 머문다(실측: 400ms 작업 → 인라인
    408ms vs executor 6.5ms — 60배 넘게 벌어져 임계값 선택이 둔감하다).

    반환: 최대 gap(초). 호출부는 `assert gap < 0.15` 같은 넉넉한 상한을 건다."""
    gaps: list[float] = []
    stop = False

    async def _hb():
        last = asyncio.get_event_loop().time()
        while not stop:
            await asyncio.sleep(step)
            now = asyncio.get_event_loop().time()
            gaps.append(now - last)
            last = now

    t = asyncio.create_task(_hb())
    await asyncio.sleep(settle)          # 하트비트가 자리잡을 시간
    try:
        r = awaitable_factory()
        if inspect.isawaitable(r):
            await r
    finally:
        stop = True
        with contextlib.suppress(Exception):
            await t
    return max(gaps) if gaps else 0.0

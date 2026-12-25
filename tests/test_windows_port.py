"""Windows 네이티브 포팅 회귀 가드(docs/internal/WINDOWS_PORT.md).

POSIX 전용 모듈(fcntl/termios 등)이 없는 환경을 시뮬레이션해, 포팅으로 이식한
모듈들이 Windows 에서도 import 되는지 못박는다. 실제 Windows 박스가 없어도 이
머신(macOS)에서 "그 모듈이 없을 때" 를 흉내 내 깨짐을 잡는다.
"""
import builtins
import importlib
import os
import sys

import harness  # noqa: F401 (sys.path 설정)


class _BlockImport:
    """주어진 모듈 이름들의 import 를 ModuleNotFoundError 로 막는 컨텍스트.

    이미 import 된 캐시도 비우고, __import__ 를 가로채 해당 이름을 차단한다.
    Windows 에 fcntl/termios 가 없는 상황을 macOS 에서 재현하기 위함.
    """

    def __init__(self, *names):
        self.names = set(names)
        self._saved_modules = {}
        self._orig_import = None

    def __enter__(self):
        # 차단 대상 + 그를 캐시한 protocol 을 sys.modules 에서 치워 fresh import 유도.
        for n in list(sys.modules):
            if n in self.names or n == "pytmuxlib.protocol":
                self._saved_modules[n] = sys.modules.pop(n)
        self._orig_import = builtins.__import__

        def guard(name, *a, **k):
            root = name.split(".")[0]
            if name in self.names or root in self.names:
                raise ModuleNotFoundError(f"No module named {name!r} (simulated)")
            return self._orig_import(name, *a, **k)

        builtins.__import__ = guard
        return self

    def __exit__(self, *exc):
        builtins.__import__ = self._orig_import
        # 시뮬레이션 중 새로 캐시된 모듈을 비우고 원래 모듈을 복원.
        for n in list(sys.modules):
            if n in self.names or n == "pytmuxlib.protocol":
                sys.modules.pop(n, None)
        sys.modules.update(self._saved_modules)
        return False


async def test_protocol_imports_without_fcntl_termios():
    """fcntl/termios 가 없어도 pytmuxlib.protocol 이 import 돼야 한다(Windows 차단점).

    과거: protocol.py 가 모듈 최상단에서 import fcntl/termios → Windows 에서 model/
    server 까지 연쇄로 깨졌다. 이제 set_winsize 안에서 지연 import 하므로 모듈 import
    자체는 성립한다.
    """
    with _BlockImport("fcntl", "termios"):
        mod = importlib.import_module("pytmuxlib.protocol")
        # 모듈이 실제로 로드됐고 핵심 심볼이 노출되는지 확인.
        assert hasattr(mod, "set_winsize")
        assert hasattr(mod, "read_msg") and hasattr(mod, "write_msg")
        assert mod.MIN_W >= 1 and mod.MIN_H >= 1
    # 컨텍스트를 벗어나면 정상 protocol 이 복원돼 set_winsize 가 동작해야 한다(Unix).
    import pytmuxlib.protocol as proto
    assert callable(proto.set_winsize)


async def test_control_path_skips_heavy_imports():
    """경량 진입점(`import pytmux`)이 pyte/wcwidth/model/server 를 안 끌어와야 한다(A4).

    과거: pytmux.py 가 model/replay(지금 panetext)/server 를, launcher.py 가 server 를 모듈 최상단에서
    즉시 import → ls/cmd/kill 경량 명령도 pyte/wcwidth(~20ms) 를 지불했다. 이제 이들은
    PEP 562 지연 재노출(pytmux)·필요 시점 지연 import(launcher) 로 미뤄, 제어 경로가
    pyte 를 로드하지 않는다. attach·server 명령에서만 로드된다.

    fresh 인터프리터(subprocess)로 sys.modules 를 검사한다 — 같은 프로세스 import 는
    다른 테스트가 이미 끌어온 pyte 캐시에 오염되기 때문.
    """
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    probe = (
        "import sys, pytmux\n"
        "heavy = [m for m in ('pyte','wcwidth','pytmuxlib.model',"
        "'pytmuxlib.server','pytmuxlib.panetext') if m in sys.modules]\n"
        "print(','.join(heavy))\n"
        # 지연 재노출은 접근 시 로드돼야 한다(외부/테스트 호환).
        "assert pytmux.Server.__name__ == 'Server'\n"
        "assert pytmux.Pane.__name__ == 'Pane'\n"
    )
    out = subprocess.run([sys.executable, "-c", probe], cwd=root,
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    leaked = out.stdout.strip()
    assert leaked == "", f"경량 진입점이 무거운 모듈을 로드함: {leaked}"


async def test_shell_argv_os_branch():
    """proc.shell_argv 가 OS 별 셸로 분기한다(server pipe-pane / client run-shell 공용).

    POSIX 는 /bin/sh -c 리스트, Windows(nt)는 명령 줄 **문자열** `"cmd" /s /c "<cmd>"`
    (pytmux-1072 — 리스트면 subprocess 가 따옴표를 `\"` 로 바꿔 cmd.exe 가 못 읽는다 · 실기 실측은
    아래 `test_windows_shell_line_runs_quoted_commands`). IS_WINDOWS 를 패치해 양쪽을 검증한다.
    """
    from unittest import mock
    from pytmuxlib import proc

    with mock.patch.object(proc, "IS_WINDOWS", False):
        assert proc.shell_argv("echo hi") == ["/bin/sh", "-c", "echo hi"]
    with mock.patch.object(proc, "IS_WINDOWS", True), mock.patch.dict(
            "os.environ", {"COMSPEC": r"C:\Windows\System32\cmd.exe"}):
        assert proc.shell_argv("dir") == r'"C:\Windows\System32\cmd.exe" /s /c "dir"'
        q = r'"C:\Program Files\x.exe" -u "a b"'
        assert proc.shell_argv(q) == r'"C:\Windows\System32\cmd.exe" /s /c "' + q + '"'
    # COMSPEC 미설정 Windows → cmd.exe 폴백.
    with mock.patch.object(proc, "IS_WINDOWS", True), \
            mock.patch.dict("os.environ", {}, clear=True):
        assert proc.shell_argv("dir") == '"cmd.exe" /s /c "dir"'


async def test_windows_shell_line_runs_quoted_commands():
    """실 cmd.exe 에서 — 따옴표로 시작하는 명령 · 안쪽 따옴표 · stdin 을 친 그대로 돌린다(pytmux-1072).

    종전 리스트 꼴은 이 셋 중 «따옴표로 시작»·«stdin» 을 아예 못 띄웠고 «안쪽 따옴표» 를 `\"a b\"`
    로 망가뜨렸다(2026-12-25 alienware 실측). 이 시험이 그 실기 판정을 그대로 되풀이한다.
    """
    import subprocess
    import tempfile
    from pytmuxlib import proc
    if not proc.IS_WINDOWS:
        from run import skip
        skip("실 cmd.exe 가 있어야 한다(Windows 전용)")
        return
    d = tempfile.mkdtemp(prefix="pt1072-")
    a, b, c = (os.path.join(d, n) for n in ("a.txt", "b.txt", "c.txt"))
    py = sys.executable
    cases = (
        (f'"{py}" -c "open(r\'{a}\',\'w\').write(\'ok\')"', None, a, "ok"),
        (f'echo "a b"> "{b}"', None, b, '"a b"'),
        (f'"{py}" -c "import sys; open(r\'{c}\',\'w\').write(sys.stdin.read())"', b"hello", c, "hello"),
    )
    for cmd, data, out, want in cases:
        r = subprocess.run(proc.shell_argv(cmd), input=data or b"", capture_output=True, timeout=60)
        assert r.returncode == 0, (cmd, r.stderr)
        with open(out, encoding="utf-8") as f:
            assert f.read().strip() == want, cmd


async def test_client_shell_argv_delegates_to_proc():
    """client._shell_argv 는 proc.shell_argv 로 위임한다(중복 제거 회귀 가드)."""
    from unittest import mock
    from pytmuxlib import proc
    from pytmuxlib.client import _shell_argv

    with mock.patch.object(proc, "IS_WINDOWS", False):
        assert _shell_argv("echo hi") == ["/bin/sh", "-c", "echo hi"]
    with mock.patch.object(proc, "IS_WINDOWS", True), \
            mock.patch.dict("os.environ", {}, clear=True):
        assert _shell_argv("dir") == '"cmd.exe" /s /c "dir"'


# (`test_replay_record_guarded_on_windows` — `replay.run_record` 의 Windows 거부 — 는 pytmux-930
#  에서 REC·replay 와 함께 걷었다. `pytmux record` 는 이제 어느 OS 에서나 은퇴 안내로 답한다.)


async def test_fg_command_windows_uses_process_tree():
    """Windows(#7): _fg_command 는 os.tcgetpgrp 대신 proc.foreground_command(shell_pid).

    ConPTY 엔 포그라운드 pgrp 가 없어 셸 자손 트리로 추정한다 — Windows 분기가
    tcgetpgrp 를 절대 호출하지 않고(없어서 AttributeError) 셸 pid 를 넘기는지 확인.
    host 모드(Windows 기본, child_pid=-1)에선 pty 프록시의 실제 셸 pid 로 폴백해야
    한다(_pane_shell_pid) — 안 그러면 fg=None 으로 세션종료 토큰요약이 죽는다
    (실박스 보고 2026-07-08). None 패널은 None 으로 폴백."""
    from types import SimpleNamespace
    from unittest import mock
    from pytmuxlib import proc, pty_backend
    from pytmuxlib.server import Server

    class _Srv:                          # 실제 두 메서드만 섞은 최소 self
        _pane_shell_pid = Server._pane_shell_pid
        _fg_command = Server._fg_command
    srv = _Srv()

    inproc = SimpleNamespace(child_pid=4321, master_fd=-1, pty=None)
    host = SimpleNamespace(child_pid=-1, master_fd=-1,
                           pty=SimpleNamespace(pid=777))   # host 모드

    with mock.patch.object(pty_backend, "IS_WINDOWS", True), \
            mock.patch.object(proc, "foreground_command",
                              return_value="ssh") as fg, \
            mock.patch("os.tcgetpgrp",
                       side_effect=AssertionError("Windows 는 tcgetpgrp 미호출"),
                       create=True):
        assert srv._fg_command(inproc) == "ssh"
        fg.assert_called_once_with(4321)
        fg.reset_mock()
        assert srv._fg_command(host) == "ssh"    # child_pid=-1 → pty.pid 폴백
        fg.assert_called_once_with(777)
    assert srv._fg_command(None) is None


async def test_render_only_resize_without_fcntl():
    """렌더 전용 패널(pty=None) resize 는 fcntl 없는 Windows 에서도 안 깨진다.

    set_winsize 는 fcntl/termios 를 지연 import 하므로 ModuleNotFoundError(=
    ImportError 하위)가 날 수 있다. resize 폴백이 이를 삼켜야 한다.
    """
    from pytmuxlib.model import Pane

    pane = Pane(-1, -1, 80, 24)  # pty=None → 렌더 전용 폴백 경로
    with _BlockImport("fcntl", "termios"):
        pane.resize(30, 100)  # 예외 없이 통과해야 함
    assert (pane.cols, pane.rows) == (30, 100)


async def test_winpty_backpressure_gate():
    """_WinPty.pause_reader/resume_reader 가 리더 게이트(Event)를 제대로 여닫고,
    stop/close 가 멈춘 리더를 깨우는지(§10 ② Windows 백프레셔).

    실제 winpty 없이 __new__ 로 인스턴스를 만들어 게이트 상태만 검증한다 — 과거
    Windows 는 pause/resume 가 base no-op 이라 드레인 중에도 리더가 무한정 읽어
    _feedbuf 가 폭증하고 loop 가 _deliver 로 포화됐다.
    """
    import threading
    from pytmuxlib.pty_backend import _WinPty

    wp = _WinPty.__new__(_WinPty)        # __init__(winpty.spawn) 우회
    wp._stop = threading.Event()
    wp._resume_evt = threading.Event()
    wp._resume_evt.set()

    assert wp._resume_evt.is_set(), "기본은 읽기 허용"
    wp.pause_reader()
    assert not wp._resume_evt.is_set(), "pause → 게이트 닫힘(리더 멈춤)"
    wp.resume_reader()
    assert wp._resume_evt.is_set(), "resume → 게이트 열림"
    # stop_reader 는 _stop 을 세우고 게이트도 열어(멈춘 리더가 _stop 을 보게) 깨운다.
    wp.pause_reader()
    wp.stop_reader()
    assert wp._stop.is_set() and wp._resume_evt.is_set(), \
        "stop 은 멈춘 리더를 깨워 빠져나가게 해야(교착 방지)"


async def test_process_cwd_reads_own_cwd_on_windows():
    """proc.process_cwd 가 대상 프로세스의 cwd 를 구한다 — ncd 현재 디렉토리 강조의
    토대(Windows 는 /proc·lsof 가 없어 종전엔 항상 None → ncd 가 루트에서 시작).

    Windows: 자기 자신의 pid 로 PEB 를 읽어 os.getcwd() 와 일치해야 한다(실제 PEB
    경로 검증 — 권한이 보장되는 self 라 항상 성공). macOS: libproc(_mac_process_cwd,
    p4 65320) 로 self cwd 를 읽어 os.getcwd() 와 일치해야 한다(Windows 와 동급의
    직접 읽기 경로). 그 외 POSIX(Linux): 호출부(servertree)의 /proc 에 위임하므로
    헬퍼는 None. 잘못된 pid 는 어느 OS 에서나 None.
    """
    import sys
    from pytmuxlib import proc

    assert proc.process_cwd(-1) is None
    assert proc.process_cwd(0) is None
    got = proc.process_cwd(os.getpid())
    if proc.IS_WINDOWS:
        assert got is not None, "Windows self-pid cwd 를 읽지 못함(PEB 경로 회귀)"
        assert os.path.normcase(os.path.normpath(got)) == \
            os.path.normcase(os.path.normpath(os.getcwd()))
    elif sys.platform == "darwin":
        # macOS: libproc 가 self cwd 를 직접 읽는다(성능상 lsof 서브프로세스 제거,
        # p4 65320 BLOCK-4). libproc 미가용 등 실패 시에만 None 폴백이 허용된다.
        assert got is None or os.path.normpath(got) == os.path.normpath(os.getcwd()), \
            f"macOS self-pid cwd 불일치: {got!r}"
    else:
        # 그 외 POSIX(Linux): 헬퍼는 None, 호출부가 /proc 로 처리.
        assert got is None


async def test_resolve_default_endpoint_attaches_across_xdg_mismatch():
    """ssh 로그인으로 XDG_RUNTIME_DIR 유무가 갈려 소켓 경로가 어긋나도 떠 있는 서버를
    찾아 attach 한다. 서버가 없으면 canonical default 로 폴백(종전 동작).
    """
    from unittest import mock
    from pytmuxlib import ipc

    # Unix 분기: XDG 설정 시 두 후보(/run/user/<uid>, /tmp/pytmux-<uid>) 순서.
    with mock.patch.object(ipc, "IS_WINDOWS", False), \
            mock.patch("os.getuid", return_value=1000, create=True), \
            mock.patch.dict("os.environ",
                            {"XDG_RUNTIME_DIR": "/run/user/1000"}, clear=False):
        assert ipc.default_endpoint_candidates() == [
            "/run/user/1000/pytmux/default.sock",
            "/tmp/pytmux-1000/default.sock"]
        # 서버가 /tmp 후보에만 떠 있으면 그 후보를 고른다(XDG 경로가 아닌데도 attach).
        live = "/tmp/pytmux-1000/default.sock"
        with mock.patch.object(ipc, "probe", side_effect=lambda e, **k: e == live):
            assert ipc.resolve_default_endpoint() == live
        # 어디에도 서버가 없으면 canonical default 로 폴백(새로 기동할 위치).
        with mock.patch.object(ipc, "probe", return_value=False), \
                mock.patch.object(ipc, "default_endpoint",
                                  return_value="/run/user/1000/pytmux/default.sock"):
            assert ipc.resolve_default_endpoint() == \
                "/run/user/1000/pytmux/default.sock"

    # XDG 미설정 Unix → /tmp 후보만.
    with mock.patch.object(ipc, "IS_WINDOWS", False), \
            mock.patch("os.getuid", return_value=1000, create=True), \
            mock.patch.dict("os.environ", {}, clear=True):
        assert ipc.default_endpoint_candidates() == ["/tmp/pytmux-1000/default.sock"]

    # Windows → LOCALAPPDATA 안정적이라 단일 후보(= default_endpoint).
    with mock.patch.object(ipc, "IS_WINDOWS", True), \
            mock.patch.object(ipc, "default_endpoint", return_value="tcp:127.0.0.1:0"):
        assert ipc.default_endpoint_candidates() == ["tcp:127.0.0.1:0"]


async def test_render_only_resize_without_fcntl():
    """렌더 전용 패널(pty=None) resize 는 fcntl 없는 Windows 에서도 안 깨진다.

    set_winsize 는 fcntl/termios 를 지연 import 하므로 ModuleNotFoundError(=
    ImportError 하위)가 날 수 있다. resize 폴백이 이를 삼켜야 한다.
    """
    from pytmuxlib.model import Pane

    pane = Pane(-1, -1, 80, 24)  # pty=None → 렌더 전용 폴백 경로
    with _BlockImport("fcntl", "termios"):
        pane.resize(30, 100)  # 예외 없이 통과해야 함
    assert (pane.cols, pane.rows) == (30, 100)


def _win_pane_line(comspec, cmd, keep):
    """Windows 패널의 ConPTY 명령 줄 — `_shell_argv_env` 가 만든 argv 를 `proc.win_cmdline` 으로 잇는다."""
    from unittest import mock
    from pytmuxlib import proc, pty_backend, serverpty

    srv = serverpty.ServerPtyMixin()
    srv._panel_env = lambda key=None: {"COMSPEC": comspec}
    with mock.patch.object(pty_backend, "IS_WINDOWS", True):
        argv, _env = srv._shell_argv_env(cmd, keep_shell=keep)
    return proc.win_cmdline(argv)


async def test_windows_cmd_pane_line_is_raw_slash_s(tmp_path=None):
    """pytmux-1077 — cmd.exe 패널은 `"<셸>" /s /k|/c "<명령>"` 날것이다(list2cmdline 이 `\\"` 로 깨던 자리).

    따옴표 없음 · 따옴표로 시작 · 안쪽 따옴표만, 셋을 `/k`(탭)·`/c`(팝업) 둘 다로 단언한다.
    """
    sh = r"C:\Windows\System32\cmd.exe"
    cases = [
        "echo hi",
        r'"C:\Program Files\x.exe" -u "a b"',
        r'echo "a b"> "C:\t\b.txt"',
    ]
    for cmd in cases:
        for keep, flag in ((True, "/k"), (False, "/c")):
            want = f'"{sh}" /s {flag} "{cmd}"'
            assert _win_pane_line(sh, cmd, keep) == want, (cmd, flag)
    # 셸 경로에 공백이 있어도 같은 꼴.
    sp = r"C:\Program Files\sh\cmd.exe"
    assert _win_pane_line(sp, "echo hi", True) == f'"{sp}" /s /k "echo hi"'


async def test_windows_non_cmd_shells_and_default_pane_unchanged():
    """cmd.exe 가 아닌 셸(pwsh)·명령 없는 기본 셸·POSIX 는 종전 줄 그대로다(pytmux-1077)."""
    import subprocess
    from pytmuxlib import proc

    # 명령 없음 = 인자 없는 셸 한 줄.
    assert _win_pane_line(r"C:\W\cmd.exe", None, False) == r"C:\W\cmd.exe"
    # cmd.exe 가 아니면 `list2cmdline` 그대로(안쪽 따옴표는 `\"`).
    pw = r"C:\W\pwsh.exe"
    assert _win_pane_line(pw, 'echo "a"', False) == subprocess.list2cmdline([pw, "/c", 'echo "a"'])
    # 꼴이 아닌 argv 는 `win_cmdline` 이 건드리지 않는다.
    argv = ["cmd.exe", "/k", 'echo "x"']
    assert proc.win_cmdline(argv) == subprocess.list2cmdline(argv)

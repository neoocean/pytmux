"""셸 통합 자동 주입(pytmux-791) — 서버가 띄운 zsh/bash 가 OSC 133/7 을 스스로 낸다.

격리 서버를 **진짜 셸**로 띄운다. HOME 은 표식 rc 를 둔 임시 디렉터리라 사용자의 진짜 rc 는
읽히지 않고, 「사용자 rc 가 여전히 읽힌다」는 그 표식 파일로 잰다. 관찰은 서버의 기존 파싱
(블록 세그멘터)으로 한다 — 새 패널의 `cwd`(OSC 7)와 친 명령의 블록(OSC 133/633)이 서야 한다.
"""
import contextlib
import os
import shutil
import sys
import tempfile

import harness  # noqa: F401 (경로 설정)
from harness import running_server, wait_for
from run import skip
from pytmuxlib import featurecalls_io
from pytmuxlib.blocks import launch


@contextlib.contextmanager
def _env(**kv):
    """프로세스 환경을 이 블록 동안만 바꾼다(None = 지움)."""
    saved = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _fake_home(rc_name, extra=""):
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    with open(os.path.join(home, rc_name), "w") as f:
        f.write(f'echo "zdotdir=${{ZDOTDIR-unset}}" > "{home}/rc_ran"\n{extra}\nPS1="$ "\n')
    return home


def _seg(pane):
    return getattr(pane, "_blocks_segmenter", None)


async def _run_in(shell_name, home, *, off=False, extra_env=None, run_cmd=True):
    """진짜 셸을 띄워 (cwd 관찰 여부, 블록 목록)을 돌려준다."""
    if run_cmd and sys.platform == "win32":
        # 명령을 치려면 POSIX master_fd 에 써야 한다 — Windows 패널엔 없다(os.write 가 EBADF).
        # 끈 설정을 재는 갈래(run_cmd=False)는 쓰지 않으니 Windows 에서도 돈다.
        skip("POSIX pty 와 bash/zsh 가 필요하다(Windows 패널엔 master_fd 가 없다)")
    shell = shutil.which(shell_name)
    if shell is None:
        skip(f"{shell_name} 이 없다")
    env = dict(HOME=home, SHELL=shell, ZDOTDIR=None, PYTMUX_SHELL_INTEGRATION=None,
               ENV=None, BASH_ENV=None, PROMPT_COMMAND=None)
    env.update(extra_env or {})
    async with running_server() as (srv, task, sock):
        with _env(**env):
            if off:
                srv.shell_integration = False
            sess = srv.new_session(80, 24)
            pane = sess.active_window.active_pane
            await wait_for(lambda: os.path.exists(os.path.join(home, "rc_ran")), timeout=10)
            seen_cwd = False
            if not off:
                seen_cwd = await wait_for(
                    lambda: _seg(pane) is not None and _seg(pane).cwd, timeout=10)
            else:
                await wait_for(lambda: False, timeout=1.0)
            blocks = []
            if run_cmd:
                os.write(pane.master_fd, b"echo pytmux791\n")
                await wait_for(
                    lambda: _seg(pane) is not None
                    and any("pytmux791" in b.cmd for b in _seg(pane).blocks), timeout=6)
            seg = _seg(pane)
            if seg is not None:
                blocks = list(seg.blocks)
            return bool(seen_cwd), blocks, pane


def _rc_line(home):
    with open(os.path.join(home, "rc_ran")) as f:
        return f.read().strip()


async def test_zsh_gets_osc7_and_blocks_and_user_rc_runs():
    home = _fake_home(".zshrc")
    try:
        cwd, blocks, _ = await _run_in("zsh", home)
        assert _rc_line(home) == "zdotdir=unset", _rc_line(home)   # rc 가 읽혔고 ZDOTDIR 는 되돌려졌다
        assert cwd, "OSC 7 cwd 가 안 왔다"
        hit = [b for b in blocks if "pytmux791" in b.cmd]
        assert hit, f"명령 블록이 없다: {blocks}"
        assert hit[-1].exit == 0, hit[-1]
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_zsh_respects_users_own_zdotdir():
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    zd = os.path.join(home, "zd")
    os.makedirs(zd)
    with open(os.path.join(zd, ".zshrc"), "w") as f:
        f.write(f'echo "zdotdir=$ZDOTDIR" > "{home}/rc_ran"\nPS1="$ "\n')
    try:
        cwd, blocks, _ = await _run_in("zsh", home, extra_env={"ZDOTDIR": zd})
        assert _rc_line(home) == f"zdotdir={zd}", _rc_line(home)
        assert cwd and any("pytmux791" in b.cmd for b in blocks)
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_bash_gets_osc7_and_blocks_and_user_rc_runs():
    home = _fake_home(".bashrc")
    try:
        cwd, blocks, _ = await _run_in("bash", home)
        assert _rc_line(home).startswith("zdotdir="), _rc_line(home)
        assert cwd, "OSC 7 cwd 가 안 왔다"
        hit = [b for b in blocks if "pytmux791" in b.cmd]
        assert hit, f"명령 블록이 없다: {blocks}"
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_setting_off_injects_nothing_but_rc_still_runs():
    for name, rc in (("zsh", ".zshrc"), ("bash", ".bashrc")):
        home = _fake_home(rc)
        try:
            cwd, blocks, pane = await _run_in(name, home, off=True, run_cmd=False)
            assert _rc_line(home).startswith("zdotdir=")
            assert not cwd and not blocks, (name, cwd, blocks)
        finally:
            shutil.rmtree(home, ignore_errors=True)


async def test_env_var_off_injects_nothing():
    # 환경변수 경로는 argv/env 단위로 잰다(셸을 또 띄우지 않는다).
    class S:
        shell_integration = True
    env = {}
    with _env(PYTMUX_SHELL_INTEGRATION="0"):
        assert launch.shell_launch(S(), ["/bin/zsh"], env, is_windows=False) == ["/bin/zsh"]
    assert "ZDOTDIR" not in env


async def test_existing_osc133_integration_is_not_doubled():
    # 사용자 rc 가 iTerm2 식 훅을 이미 걸었다 — 우리 통합은 올라오면 안 된다(블록 0).
    home = _fake_home(".zshrc", extra="iterm2_precmd() { :; }\nprecmd_functions+=(iterm2_precmd)")
    try:
        shell = shutil.which("zsh")
        if shell is None:
            skip("zsh 이 없다")
        async with running_server() as (srv, task, sock):
            with _env(HOME=home, SHELL=shell, ZDOTDIR=None, PYTMUX_SHELL_INTEGRATION=None):
                sess = srv.new_session(80, 24)
                pane = sess.active_window.active_pane
                await wait_for(lambda: os.path.exists(os.path.join(home, "rc_ran")), timeout=10)
                os.write(pane.master_fd, b"echo pytmux791\n")
                await wait_for(lambda: False, timeout=1.5)
                seg = _seg(pane)
                assert seg is None or (not seg.blocks and not seg.cwd), seg and seg.blocks
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_non_interactive_and_other_shells_are_untouched():
    class S:
        shell_integration = True
    env = {}
    with _env(PYTMUX_SHELL_INTEGRATION=None):   # 러너가 기본으로 꺼 둔다 — 켠 채로 재야 공허하지 않다
        pos = {}
        launch.shell_launch(S(), ["/bin/zsh"], pos, is_windows=False)
        assert pos.get("ZDOTDIR") == launch.ZSH_DIR, pos   # 양성 대조 — 대화형 zsh 에는 싣는다
        assert launch.shell_launch(S(), ["/bin/zsh", "-c", "ls"], env, is_windows=False) == \
            ["/bin/zsh", "-c", "ls"]
        assert launch.shell_launch(S(), ["/bin/tcsh"], env, is_windows=False) == ["/bin/tcsh"]
        assert launch.shell_launch(S(), ["/usr/bin/fish", "-c", "ls"], env, is_windows=False) == \
            ["/usr/bin/fish", "-c", "ls"]
        assert launch.shell_launch(S(), ["/bin/zsh"], env, is_windows=True) == ["/bin/zsh"]
    assert not env
    # 서버 경로: cmd 가 있으면(`셸 -c`) 주입하지 않는다.
    async with running_server() as (srv, task, sock):
        with _env(SHELL=shutil.which("zsh") or "/bin/sh", PYTMUX_SHELL_INTEGRATION=None):
            argv, e = srv._shell_argv_env("echo hi")
            # Windows 분기는 `<COMSPEC|cmd.exe> /c <cmd>` (POSIX 는 `<SHELL> -c <cmd>`).
            want = ["/s", "/c", '"echo hi"'] if sys.platform == "win32" else ["-c", "echo hi"]
            assert argv[1:] == want and "PYTMUX_SHELL_INTEGRATION_SH" not in e
            argv, e = srv._shell_argv_env(None)
            if os.path.basename(argv[0]) == "zsh":
                assert e["PYTMUX_SHELL_INTEGRATION_SH"] == launch.SCRIPT
                assert e["ZDOTDIR"] == launch.ZSH_DIR


async def test_control_command_toggles_and_persists():
    async with running_server() as (srv, task, sock):
        r = featurecalls_io.server_control(srv, None, "shell-integration", ["off"])
        assert r == "off" and srv.shell_integration is False
        assert srv._load_opts()["plugin_opts"]["shell_integration"] is False
        r = featurecalls_io.server_control(srv, None, "shell-integration", [])
        assert r == "on" and srv.shell_integration is True


# ── Windows · PowerShell · Git Bash (pytmux-791 후속) ───────────────────────────
#
# 명령줄·환경 구성은 OS 와 무관하게 `is_windows=True` 로 잰다. 진짜 셸 실측은 Windows 에서만
# (ConPTY) 돌고, HOME·USERPROFILE 은 스크래치로 돌린다 — 사용자의 진짜 rc 를 안 읽게.
# ⚠ PowerShell `$PROFILE` 은 USERPROFILE 이 아니라 Known Folder(문서)를 따른다 — 그 파일에
# 표식을 둘 수 없으므로(사용자 환경) 「프로필이 읽힌다」는 argv 에 `-NoProfile` 이 **없다**는
# 것과, 프로필이 먼저 깐 것(`prompt`)을 통합이 감싸 지킨다는 것으로 잰다.

_GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


class _On:
    shell_integration = True


def _ps_exe():
    return shutil.which("powershell") or shutil.which("pwsh")


async def test_windows_argv_for_powershell_and_git_bash():
    with _env(PYTMUX_SHELL_INTEGRATION=None):
        for exe in (r"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe",
                    "powershell", r"C:\Program Files\PowerShell\7\pwsh.exe", "PWSH.EXE"):
            env = {}
            argv = launch.shell_launch(_On(), [exe], env, is_windows=True)
            assert argv == [exe, "-NoExit", "-Command", launch.ps_command()], argv
            assert not any(a.lower() == "-noprofile" for a in argv), argv   # 사용자 $PROFILE 은 읽힌다
            assert not any("executionpolicy" in a.lower() for a in argv), argv
            assert env == {}, env
        # 스크립트 블록 싣기 — 파일 실행이 아니라 실행 정책(Restricted)에 안 걸린다.
        assert launch.ps_command(r"D:\a'b\x.ps1") == \
            ". ([ScriptBlock]::Create([IO.File]::ReadAllText('D:\\a''b\\x.ps1')))"
        env = {}
        argv = launch.shell_launch(_On(), [_GIT_BASH], env, is_windows=True)
        assert argv == [_GIT_BASH, "--rcfile", launch.BASH_RCFILE.replace("\\", "/")], argv
        assert "\\" not in argv[2] and "\\" not in env["PYTMUX_SHELL_INTEGRATION_SH"]
        assert env["PYTMUX_SHELL_INTEGRATION_SH"] == launch.SCRIPT.replace("\\", "/")
        # 건드리지 않는 것: WSL 런처 · 맨 이름 bash(System32 가 먼저) · cmd.exe · zsh · 인자 붙은 셸.
        for argv0 in (r"C:\Windows\System32\bash.exe",
                      r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\bash.exe",
                      "bash", "bash.exe", r"C:\WINDOWS\system32\cmd.exe", "zsh",
                      "powershell -NoLogo"):
            env = {}
            assert launch.shell_launch(_On(), [argv0], env, is_windows=True) == [argv0], argv0
            assert env == {}, (argv0, env)
        # 비대화형(`/c`)은 안 건드린다.
        assert launch.shell_launch(_On(), ["powershell", "/c", "dir"], {}, is_windows=True) == \
            ["powershell", "/c", "dir"]

        class Off:
            shell_integration = False
        assert launch.shell_launch(Off(), ["powershell"], {}, is_windows=True) == ["powershell"]
    with _env(PYTMUX_SHELL_INTEGRATION="0"):
        assert launch.shell_launch(_On(), ["powershell"], {}, is_windows=True) == ["powershell"]


# ── fish (pytmux-896) ────────────────────────────────────────────────────────────
#
# 주입은 `fish --init-command 'source <shell-integration.fish>'` — fish 가 설정(config.fish ·
# conf.d)을 다 읽은 **뒤** 도는 자리라 사용자 설정은 그대로다. env 는 건드리지 않는다
# (`XDG_DATA_DIRS` 의 vendor_conf.d 길을 안 고른 이유 — launch.py 머리말).

async def test_fish_argv_gets_init_command_and_nothing_else_does():
    with _env(PYTMUX_SHELL_INTEGRATION=None):   # 러너가 기본으로 꺼 둔다 — 켠 채로 재야 공허하지 않다
        for exe in ("/usr/bin/fish", "/opt/homebrew/bin/fish", "fish", "-fish"):
            env = {}
            argv = launch.shell_launch(_On(), [exe], env, is_windows=False)
            assert argv == [exe, "--init-command", launch.fish_command()], argv
            assert env == {}, env                                   # env 는 안 건드린다
            # 사용자 설정을 건너뛰는 플래그가 없다(`-N`/`--no-config`).
            assert not any(a in ("-N", "--no-config", "--private") for a in argv), argv
        assert launch.fish_command() == "source '%s'" % launch.FISH_SCRIPT.replace(
            "\\", "\\\\").replace("'", "\\'")
        # fish 작은따옴표 규칙 — 백슬래시와 작은따옴표만 escape(백슬래시 먼저).
        assert launch.fish_command("/a b/it's\\x.fish") == "source '/a b/it\\'s\\\\x.fish'"
        assert os.path.isfile(launch.FISH_SCRIPT)
        # 대조군 — fish 가 아닌 셸은 그 인자를 안 받고, fish 라도 비대화형·인자 붙은 것·Windows 는 그대로.
        for argv0 in ("/bin/zsh", "/bin/bash"):
            got = launch.shell_launch(_On(), [argv0], {}, is_windows=False)
            assert "--init-command" not in got, got
        for argv in (["/bin/sh"], ["/bin/tcsh"], ["/usr/bin/fish", "-c", "ls"],
                     ["/usr/bin/fish", "-l"], ["/usr/bin/fishy"]):
            env = {}
            assert launch.shell_launch(_On(), list(argv), env, is_windows=False) == argv, argv
            assert env == {}, (argv, env)
        assert launch.shell_launch(_On(), [r"C:\msys64\usr\bin\fish.exe"], {}, is_windows=True) \
            == [r"C:\msys64\usr\bin\fish.exe"]

        class Off:
            shell_integration = False
        assert launch.shell_launch(Off(), ["/usr/bin/fish"], {}, is_windows=False) == ["/usr/bin/fish"]
    for v in ("0", "off", "false", "no"):
        with _env(PYTMUX_SHELL_INTEGRATION=v):
            assert launch.shell_launch(_On(), ["/usr/bin/fish"], {}, is_windows=False) == \
                ["/usr/bin/fish"], v


async def test_server_spawns_interactive_fish_with_the_integration():
    """호출부까지 — 서버의 셸 argv 만들기(`_shell_argv_env`)가 fish 에 주입을 싣는다."""
    if sys.platform == "win32":
        skip("POSIX 셸 분기($SHELL)는 POSIX 에서만 탄다")
    async with running_server() as (srv, task, sock):
        with _env(SHELL="/usr/bin/fish", PYTMUX_SHELL_INTEGRATION=None):
            argv, e = srv._shell_argv_env(None)
            assert argv == ["/usr/bin/fish", "--init-command", launch.fish_command()], argv
            argv, e = srv._shell_argv_env("echo hi")
            assert argv == ["/usr/bin/fish", "-c", "echo hi"], argv     # 팝업·명령 탭은 그대로
            srv.shell_integration = False
            argv, e = srv._shell_argv_env(None)
            assert argv == ["/usr/bin/fish"], argv


def _fish_home(extra=""):
    home = tempfile.mkdtemp(prefix="pytmux-896-")
    cfg = os.path.join(home, ".config", "fish")
    os.makedirs(cfg)
    with open(os.path.join(cfg, "config.fish"), "w") as f:
        f.write(f'echo ran > "{home}/rc_ran"\n'
                'function fish_prompt; echo -n "F> "; end\n'
                'function fish_greeting; end\n' + extra)
    return home


async def _fish_run(home, lines, *, off=False, want=None):
    """진짜 fish 한 판 — (세그멘터 cwd, 블록 목록). fish 가 없으면 skip."""
    if sys.platform == "win32":
        skip("POSIX pty 와 fish 가 필요하다")
    shell = shutil.which("fish")
    if shell is None:
        skip("fish 이 없다")
    env = dict(HOME=home, SHELL=shell, XDG_CONFIG_HOME=None, XDG_DATA_HOME=None,
               PYTMUX_SHELL_INTEGRATION=None)
    async with running_server() as (srv, task, sock):
        with _env(**env):
            if off:
                srv.shell_integration = False
            sess = srv.new_session(120, 30)
            pane = sess.active_window.active_pane
            assert await wait_for(lambda: os.path.exists(os.path.join(home, "rc_ran")),
                                  timeout=15), "사용자 config.fish 가 안 읽혔다"
            if not off:
                assert await wait_for(lambda: _seg(pane) is not None and _seg(pane).cwd
                                      and _seg(pane).blocks, timeout=15), "첫 프롬프트(7·A)가 안 왔다"
            else:
                await wait_for(lambda: False, timeout=1.5)
            for line in lines:
                os.write(pane.master_fd, line)
                await wait_for(lambda: False, timeout=0.6)
            if want is not None:
                await wait_for(lambda: _seg(pane) is not None and want(list(_seg(pane).blocks)),
                               timeout=10)
            seg = _seg(pane)
            return (seg.cwd if seg else None), (list(seg.blocks) if seg else [])


async def test_fish_pane_emits_blocks_with_exit_codes_and_cwd():
    home = _fish_home()
    try:
        cwd, blocks = await _fish_run(
            home, [b"true\n", b"false\n", b"\n", b"cd /tmp\n", b"echo pytmux896 \\\n", b"multi\n"],
            want=lambda bs: any("multi" in b.cmd and b.exit is not None for b in bs))
        done = [(b.cmd, b.exit) for b in blocks if b.state == "done"]
        assert ("true", 0) in done and ("false", 1) in done, blocks
        multi = [b for b in blocks if "pytmux896" in b.cmd]
        assert multi and "multi" in multi[-1].cmd and multi[-1].exit == 0, blocks
        # 빈 Enter · fish 4 자체 표식과 겹친 A 가 빈 블록을 만들지 않는다.
        assert not [b for b in blocks if b.state == "done" and not b.cmd], blocks
        assert os.path.realpath(cwd) == os.path.realpath("/tmp"), cwd
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_fish_double_injection_is_harmless_and_off_injects_nothing():
    # 사용자가 config.fish 에서 이미 같은 통합을 싣고 있다 — 블록은 한 벌.
    home = _fish_home(extra="source '%s'\n" % launch.FISH_SCRIPT)
    try:
        _cwd, blocks = await _fish_run(
            home, [b"echo once896\n"],
            want=lambda bs: any("once896" in b.cmd and b.exit is not None for b in bs))
        assert len([b for b in blocks if "once896" in b.cmd]) == 1, blocks
        assert not [b for b in blocks if b.state == "done" and not b.cmd], blocks
    finally:
        shutil.rmtree(home, ignore_errors=True)
    # 끈 서버 — 사용자 설정은 읽히고, 우리 통합의 몫(명령줄 633;E)은 없다. (fish 4 는 통합 없이도
    # 133·7 을 스스로 내므로 «블록 0» 은 우리가 약속할 수 있는 것이 아니다.)
    home = _fish_home()
    try:
        _cwd, blocks = await _fish_run(home, [b"echo off896\n"], off=True)
        assert not any(b.cmd for b in blocks), blocks
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_windows_server_path_injects_only_interactive_powershell():
    if sys.platform != "win32":
        skip("Windows 셸 분기(PYTMUX_SHELL→COMSPEC)는 Windows 에서만 탄다")
    async with running_server() as (srv, task, sock):
        with _env(PYTMUX_SHELL="powershell.exe", PYTMUX_SHELL_INTEGRATION=None):
            argv, _ = srv._shell_argv_env(None)
            assert argv == ["powershell.exe", "-NoExit", "-Command", launch.ps_command()], argv
            argv, _ = srv._shell_argv_env("echo hi")
            assert argv == ["powershell.exe", "/c", "echo hi"], argv
            srv.shell_integration = False
            argv, _ = srv._shell_argv_env(None)
            assert argv == ["powershell.exe"], argv


async def _win_shell_run(shell, home, *, off=False, typed=b"echo pytmux791\r", extra=None):
    """Windows 진짜 셸 한 판 — (세그멘터 cwd, 블록 목록, 화면 글)."""
    if sys.platform != "win32":
        skip("ConPTY 실측은 Windows 에서만")
    from harness import pane_text
    env = dict(PYTMUX_SHELL=shell, HOME=home, USERPROFILE=home,
               PYTMUX_SHELL_INTEGRATION=None, BASH_ENV=None, ENV=None, PROMPT_COMMAND=None)
    env.update(extra or {})
    async with running_server() as (srv, task, sock):
        with _env(**env):
            if off:
                srv.shell_integration = False
            sess = srv.new_session(250, 30)
            pane = sess.active_window.active_pane
            # 셸이 입력을 받을 수 있을 때까지(통합이 있으면 첫 OSC 7 이, 없으면 그냥 시간이 신호다).
            if off:
                await wait_for(lambda: False, timeout=5.0)
            else:
                await wait_for(lambda: _seg(pane) is not None and _seg(pane).cwd, timeout=25)
            pane.pty.write(typed)
            await wait_for(lambda: "pytmux791" in pane_text(pane).split(
                "echo pytmux791", 1)[-1], timeout=15)
            if not off:
                await wait_for(
                    lambda: _seg(pane) is not None
                    and any("pytmux791" in b.cmd and b.exit is not None
                            for b in _seg(pane).blocks), timeout=15)
            seg = _seg(pane)
            return (seg.cwd if seg else None), (list(seg.blocks) if seg else []), pane_text(pane)


async def test_powershell_pane_emits_osc133_and_osc7():
    exe = _ps_exe()
    if exe is None:
        skip("PowerShell 이 없다")
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    try:
        cwd, blocks, text = await _win_shell_run(exe, home)
        assert cwd and ":" in cwd and not cwd.startswith("/"), cwd          # OSC 7 — Windows 경로
        hit = [b for b in blocks if "echo pytmux791" in b.cmd]
        assert len(hit) == 1, (blocks, text)                                # 133;C/633;E + D
        assert hit[0].exit == 0, hit[0]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _ps_exes():
    """이 상자에 있는 PowerShell 둘(5.1 · pwsh 7) — 없는 것은 뺀다."""
    out = []
    for name in ("powershell", "pwsh"):
        exe = shutil.which(name)
        if exe:
            out.append(exe)
    return out


async def _ps_command_set(exe):
    """명령 셋(성공 · 실패 · 여러 줄)을 한 줄씩 쳐서 패널이 세운 블록을 돌려준다(pytmux-896)."""
    from harness import pane_text
    home = tempfile.mkdtemp(prefix="pytmux-896-")
    try:
        env = dict(PYTMUX_SHELL=exe, HOME=home, USERPROFILE=home, PYTMUX_SHELL_INTEGRATION=None)
        async with running_server() as (srv, task, sock):
            with _env(**env):
                sess = srv.new_session(200, 40)
                pane = sess.active_window.active_pane
                await wait_for(lambda: _seg(pane) is not None and _seg(pane).cwd, timeout=30)

                def done_with(word):
                    return lambda: any(word in b.cmd and b.exit is not None
                                       for b in _seg(pane).blocks)
                pane.pty.write(b"echo ok896\r")
                await wait_for(done_with("ok896"), timeout=20)
                pane.pty.write(b'cmd /c "exit 3"\r')
                await wait_for(done_with("exit 3"), timeout=20)
                # 여러 줄 — 열린 중괄호에서 Enter 는 이어 받기(PSReadLine · 5.1 콘솔 호스트 둘 다).
                pane.pty.write(b"if ($true) {\r")
                await wait_for(lambda: ">>" in pane_text(pane).split("if ($true) {", 1)[-1],
                               timeout=10)
                pane.pty.write(b"echo multi896\r")
                pane.pty.write(b"}\r")
                await wait_for(done_with("multi896"), timeout=20)
                return list(_seg(pane).blocks), pane_text(pane)
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_powershell_command_set_blocks_carry_exit_codes():
    """pytmux-896 관문 — 5.1 · pwsh 7 각각에서 성공 0 · 실패 3 · 여러 줄 하나가 블록 하나씩 선다."""
    if sys.platform != "win32":
        skip("ConPTY 실측은 Windows 에서만")
    exes = _ps_exes()
    if not exes:
        skip("PowerShell 이 없다")
    for exe in exes:
        blocks, text = await _ps_command_set(exe)
        done = [(b.cmd, b.exit) for b in blocks if b.state == "done"]
        ok = [d for d in done if "ok896" in d[0]]
        bad = [d for d in done if "exit 3" in d[0]]
        multi = [d for d in done if "multi896" in d[0]]
        assert len(ok) == 1 and ok[0][1] == 0, (exe, done, text[-1500:])
        assert len(bad) == 1 and bad[0][1] == 3, (exe, done, text[-1500:])
        # 여러 줄은 블록 **하나**이고, 명령 글이 줄 셋을 다 싣는다(줄바꿈은 escape 되어 왔다가 복원).
        assert len(multi) == 1 and multi[0][1] == 0, (exe, done, text[-1500:])
        assert multi[0][0].startswith("if ($true) {") and multi[0][0].rstrip().endswith("}"), multi
        # 명령마다 블록이 하나뿐이고, 빈 «끝남» 블록이 끼지 않는다.
        assert not any(not c for c, _ in done), (exe, done)


async def _ps_users_prompt_then_integration(exe):
    """사용자 `$PROFILE` 이 `prompt` 를 다시 정의한 뒤 통합이 실리는 순서를 손으로 재현한다.

    서버는 `-NoExit -Command <통합>` 으로 띄우므로 사용자 프로필이 **먼저** 돈다. 그 프로필을
    여기서 건드릴 수는 없어(사용자의 진짜 Documents 아래다) 통합을 끈 패널에 같은 순서로 친다."""
    from harness import pane_text
    home = tempfile.mkdtemp(prefix="pytmux-896-")
    try:
        env = dict(PYTMUX_SHELL=exe, HOME=home, USERPROFILE=home, PYTMUX_SHELL_INTEGRATION=None)
        async with running_server() as (srv, task, sock):
            with _env(**env):
                srv.shell_integration = False
                sess = srv.new_session(200, 40)
                pane = sess.active_window.active_pane
                await wait_for(lambda: "PS " in pane_text(pane), timeout=30)
                pane.pty.write(b'function global:prompt { "STAR896> " }\r')
                await wait_for(lambda: "STAR896> " in pane_text(pane), timeout=15)
                pane.pty.write((". '%s'\r" % launch.PS1_SCRIPT).encode())
                await wait_for(lambda: _seg(pane) is not None and _seg(pane).cwd, timeout=15)
                pane.pty.write(b"echo ok896\r")
                await wait_for(lambda: any("ok896" in b.cmd and b.exit is not None
                                           for b in _seg(pane).blocks), timeout=15)
                return list(_seg(pane).blocks), pane_text(pane)
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_powershell_keeps_the_users_own_prompt():
    """pytmux-896 — 통합이 사용자 `prompt`(oh-my-posh·starship 자리)를 덮지 않고 감싼다.

    종전 코드는 `Get-Item function:global:prompt` 로 찾았는데 그 경로는 5.1·7 둘 다 언제나 못
    찾아, 통합을 싣는 순간 사용자 프롬프트가 기본 `PS 경로>` 로 바뀌었다."""
    if sys.platform != "win32":
        skip("ConPTY 실측은 Windows 에서만")
    exes = _ps_exes()
    if not exes:
        skip("PowerShell 이 없다")
    for exe in exes:
        blocks, text = await _ps_users_prompt_then_integration(exe)
        after = text.split("ok896", 1)[-1]
        assert "STAR896> " in after, (exe, text[-1500:])            # 통합을 실은 뒤에도 그 프롬프트다
        assert "PS " not in after.replace("STAR896> ", ""), (exe, text[-1500:])
        hit = [b for b in blocks if "ok896" in b.cmd]
        assert len(hit) == 1 and hit[0].exit == 0, (exe, blocks)


async def test_powershell_double_injection_is_harmless():
    """사용자가 `$PROFILE` 에서 이미 같은 통합을 싣는 경우 — 한 번 더 실어도 블록은 한 벌이다."""
    exe = _ps_exe()
    if exe is None:
        skip("PowerShell 이 없다")
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    try:
        typed = (launch.ps_command() + "; echo pytmux791\r").encode()
        cwd, blocks, text = await _win_shell_run(exe, home, typed=typed)
        hit = [b for b in blocks if "pytmux791" in b.cmd]
        assert len(hit) == 1, (blocks, text)
        assert "pytmux791" in text
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_powershell_setting_off_injects_nothing():
    exe = _ps_exe()
    if exe is None:
        skip("PowerShell 이 없다")
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    try:
        cwd, blocks, text = await _win_shell_run(exe, home, off=True)
        assert "pytmux791" in text, text                     # 셸은 살아서 명령을 돌렸다
        assert not cwd and not blocks, (cwd, blocks)         # 통합은 안 실렸다
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _git_bash_home():
    home = tempfile.mkdtemp(prefix="pytmux-791-")
    marker = os.path.join(home, "rc_ran").replace("\\", "/")
    with open(os.path.join(home, ".bashrc"), "w", newline="\n") as f:
        f.write(f'echo ran > "{marker}"\nPS1="$ "\n')
    return home


async def test_git_bash_pane_emits_osc133_and_windows_cwd_and_reads_user_rc():
    if not os.path.isfile(_GIT_BASH):
        skip("Git Bash 가 없다")
    home = _git_bash_home()
    try:
        cwd, blocks, text = await _win_shell_run(_GIT_BASH, home)
        assert os.path.exists(os.path.join(home, "rc_ran")), "사용자 ~/.bashrc 가 안 읽혔다"
        # MSYS `$PWD`(/d/…)가 아니라 Windows 경로로 와야 새 패널 시작 경로로 쓸 수 있다.
        assert cwd and cwd[1:2] == ":" and os.path.isdir(cwd), cwd
        hit = [b for b in blocks if "pytmux791" in b.cmd]
        assert hit and hit[-1].exit == 0, (blocks, text)
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_git_bash_setting_off_injects_nothing_but_rc_still_runs():
    if not os.path.isfile(_GIT_BASH):
        skip("Git Bash 가 없다")
    home = _git_bash_home()
    try:
        cwd, blocks, text = await _win_shell_run(_GIT_BASH, home, off=True)
        assert os.path.exists(os.path.join(home, "rc_ran")), "끈 상태에서도 사용자 rc 는 읽혀야 한다"
        assert not cwd and not blocks, (cwd, blocks)
    finally:
        shutil.rmtree(home, ignore_errors=True)


async def test_clients_toggle_reaches_the_server_and_status():
    """클라 명령(정본 `shell-integration` · GUI ServerOption) → `set_shell_integration` → 서버값 ·
    영속 · full status 의 `shell_integration`(두 클라 설정 화면의 현재값)."""
    from pytmuxlib import servercmd
    assert "set_shell_integration" in servercmd._CMD_TABLE, "servercmd 기능 표에 줄이 없다"
    handler, _disp = servercmd._CMD_TABLE["set_shell_integration"]
    async with running_server() as (srv, task, sock):
        sess = srv.new_session(80, 24)
        await handler(srv, None, sess, {"value": False})
        assert srv.shell_integration is False
        assert srv._load_opts()["plugin_opts"]["shell_integration"] is False
        assert srv._status_msg(sess)["shell_integration"] is False
        await handler(srv, None, sess, {"value": None})          # toggle
        assert srv.shell_integration is True
        assert srv._status_msg(sess)["shell_integration"] is True

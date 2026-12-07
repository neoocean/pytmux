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
        assert launch.shell_launch(S(), ["/usr/bin/fish"], env, is_windows=False) == ["/usr/bin/fish"]
        assert launch.shell_launch(S(), ["/bin/zsh"], env, is_windows=True) == ["/bin/zsh"]
    assert not env
    # 서버 경로: cmd 가 있으면(`셸 -c`) 주입하지 않는다.
    async with running_server() as (srv, task, sock):
        with _env(SHELL=shutil.which("zsh") or "/bin/sh", PYTMUX_SHELL_INTEGRATION=None):
            argv, e = srv._shell_argv_env("echo hi")
            # Windows 분기는 `<COMSPEC|cmd.exe> /c <cmd>` (POSIX 는 `<SHELL> -c <cmd>`).
            flag = "/c" if sys.platform == "win32" else "-c"
            assert argv[1:] == [flag, "echo hi"] and "PYTMUX_SHELL_INTEGRATION_SH" not in e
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

"""패널 셸에 셸 통합(OSC 133/7)을 자동으로 싣는다(pytmux-791).

Ghostty·kitty 식 주입이다 — 사용자의 rc 를 **고치지 않고** 셸이 읽는 길목만 우리 shim 으로
돌린다. 모든 shim 이 사용자의 진짜 rc 를 먼저 읽고, 그 뒤에 통합 스크립트를 올린다.

* zsh  — `ZDOTDIR` 를 `shellinteg/zsh` 로 돌린다. 그 `.zshenv` 가 곧바로 원래 ZDOTDIR 로
  되돌리므로 나머지 rc 는 원래 자리에서 읽힌다. 통합은 첫 precmd 에 올라온다. (POSIX 만)
* bash — `--rcfile shellinteg/bash/rcfile.sh`. shim 이 시스템 bashrc 와 ~/.bashrc 를 읽는다.
  Windows 의 Git Bash·MSYS2 bash 도 같은 길이다 — 경로만 `/` 로 넘긴다(MSYS 가 `D:/…` 를
  읽는다). ⛔ WSL 런처(`System32\\bash.exe`·`WindowsApps`)와 경로 없는 `bash` 는 건드리지
  않는다 — CreateProcess 는 맨 이름을 **System32 먼저** 찾으므로 그것이 WSL 일 수 있고, WSL
  안에서는 `D:/…` 가 없는 경로다.
* PowerShell(`powershell.exe`·`pwsh.exe`) — `-NoExit -Command <통합 싣기>`. 사용자 `$PROFILE`
  은 **그대로** 먼저 읽힌다(`-NoProfile` 을 안 붙인다 — PowerShell 은 `-Command` 앞에 프로필을
  돈다). 싣기는 파일 dot-source 가 아니라 **스크립트 블록**이다 — Windows 기본 실행 정책
  (`Restricted`)은 `.ps1` 파일 실행을 막지만 명령줄 스크립트 블록은 안 막는다. 그 정책을 바꾸는
  `-ExecutionPolicy` 는 사용자 프로필에도 번지므로 쓰지 않는다.
* fish — `--init-command 'source shell-integration.fish'`(pytmux-896). fish 는 그 명령을 설정
  (`config.fish`·`conf.d`)을 **다 읽은 뒤** 돌리므로 사용자 설정은 그대로다. `XDG_DATA_DIRS` 의
  `vendor_conf.d` 길은 안 쓴다 — 그 변수는 패널 안의 모든 자식(데스크톱 앱 · 다른 셸)이 물려받고,
  사용자 `conf.d` 보다 **먼저** 읽혀 사용자가 건 통합을 우리가 못 본다. (POSIX 만 — Windows 의
  MSYS2·Cygwin fish 는 건드리지 않는다.) fish 4 는 133 표식을 스스로 내므로 스크립트가 그때는
  명령줄(633;E)·cwd(7)만 낸다 — 판정은 스크립트 머리말.

이중 주입은 무해하다: `.sh`·`.fish` 는 `__pytmux_shell_integration`, `.ps1` 은
`$global:__pytmux_shell_integration` 가드가 두 번째를 빠져나간다(사용자가 rc·`$PROFILE` 에 이미
수동으로 싣고 있어도 블록이 두 번 안 생긴다). bash shim 은 남의 OSC 133 통합에도 양보한다.

⛔ 건드리지 않는 것: 비대화형(`셸 -c <cmd>`·`cmd /c` — 팝업·명령 탭) · cmd.exe 등 그 밖의 셸 ·
인자가 붙은 셸 문자열 · 옵션이 꺼진 서버.
끄는 길: `shell-integration off`(클라 명령·설정 화면 · `pytmux cmd` — 영속) 또는 서버 환경의
`PYTMUX_SHELL_INTEGRATION=0`. 새로 여는 패널부터 적용된다(이미 뜬 셸은 그대로).
"""
import ntpath
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(_HERE, "shell-integration.sh")
PS1_SCRIPT = os.path.join(_HERE, "shell-integration.ps1")
ZSH_DIR = os.path.join(_HERE, "shellinteg", "zsh")
BASH_RCFILE = os.path.join(_HERE, "shellinteg", "bash", "rcfile.sh")
FISH_SCRIPT = os.path.join(_HERE, "shell-integration.fish")

ENV_OFF = "PYTMUX_SHELL_INTEGRATION"

#: Windows 에서 bash 로 이름은 같지만 WSL 로 가는 자리(소문자 경로 조각).
_WSL_BASH_DIRS = ("\\windows\\system32", "\\windows\\sysnative", "\\windowsapps")


def enabled(server) -> bool:
    if os.environ.get(ENV_OFF, "").strip().lower() in ("0", "off", "false", "no"):
        return False
    return bool(getattr(server, "shell_integration", True))


def _shell_name(argv0, is_windows):
    base = ntpath.basename(argv0) if is_windows else os.path.basename(argv0)
    name = base.lstrip("-").lower()
    if is_windows and name.endswith(".exe"):
        name = name[:-4]
    return name


def ps_command(script=PS1_SCRIPT):
    """`-Command` 에 실을 한 줄 — 통합 스크립트를 스크립트 블록으로 dot-source 한다.

    작은따옴표 문자열이라 경로의 `'` 만 `''` 로 늘린다(PowerShell 규칙)."""
    lit = script.replace("'", "''")
    return f". ([ScriptBlock]::Create([IO.File]::ReadAllText('{lit}')))"


def fish_command(script=FISH_SCRIPT):
    """`--init-command` 에 실을 한 줄 — 통합 스크립트를 source 한다.

    fish 작은따옴표 문자열 안에서 escape 는 백슬래시와 작은따옴표 둘뿐이다 — 그 둘 앞에
    백슬래시를 붙인다(백슬래시 먼저)."""
    lit = script.replace("\\", "\\\\").replace("'", "\\'")
    return f"source '{lit}'"


def _fwd(path):
    return path.replace("\\", "/")


def _windows_bash_ok(argv0):
    if not ntpath.dirname(argv0):
        return False            # 맨 `bash` — CreateProcess 가 System32(WSL)를 먼저 고른다
    low = ntpath.normcase(argv0)
    return not any(d in low for d in _WSL_BASH_DIRS)


def shell_launch(server, argv, env, is_windows=None):
    """argv(셸 하나, 대화형)·env 를 통합이 실린 모양으로. 해당 없으면 argv 를 그대로 돌려준다."""
    if is_windows is None:
        from .. import pty_backend
        is_windows = pty_backend.IS_WINDOWS
    if len(argv) != 1 or not enabled(server):
        return argv
    name = _shell_name(argv[0], is_windows)
    if is_windows:
        if name in ("powershell", "pwsh") and os.path.isfile(PS1_SCRIPT):
            return [argv[0], "-NoExit", "-Command", ps_command()]
        if name == "bash" and _windows_bash_ok(argv[0]) \
                and os.path.isfile(BASH_RCFILE) and os.path.isfile(SCRIPT):
            env["PYTMUX_SHELL_INTEGRATION_SH"] = _fwd(SCRIPT)
            return [argv[0], "--rcfile", _fwd(BASH_RCFILE)]
        return argv
    if name == "zsh" and os.path.isfile(os.path.join(ZSH_DIR, ".zshenv")) \
            and os.path.isfile(SCRIPT):
        if "ZDOTDIR" in env:
            env["PYTMUX_ORIG_ZDOTDIR"] = env["ZDOTDIR"]
        else:
            env.pop("PYTMUX_ORIG_ZDOTDIR", None)
        env["PYTMUX_SHELL_INTEGRATION_SH"] = SCRIPT
        env["ZDOTDIR"] = ZSH_DIR
        return argv
    if name == "bash" and os.path.isfile(BASH_RCFILE) and os.path.isfile(SCRIPT):
        env["PYTMUX_SHELL_INTEGRATION_SH"] = SCRIPT
        return [argv[0], "--rcfile", BASH_RCFILE]
    if name == "fish" and os.path.isfile(FISH_SCRIPT):
        return [argv[0], "--init-command", fish_command()]
    return argv

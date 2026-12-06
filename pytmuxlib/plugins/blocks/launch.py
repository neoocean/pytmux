"""패널 셸에 셸 통합(OSC 133/7)을 자동으로 싣는다(pytmux-791).

Ghostty·kitty 식 주입이다 — 사용자의 rc 를 **고치지 않고** 셸이 읽는 길목만 우리 shim 으로
돌린다. 두 shim 모두 사용자의 진짜 rc 를 먼저 읽고, 그 뒤에 `shell-integration.sh` 를 올린다.

* zsh  — `ZDOTDIR` 를 `shellinteg/zsh` 로 돌린다. 그 `.zshenv` 가 곧바로 원래 ZDOTDIR 로
  되돌리므로 나머지 rc 는 원래 자리에서 읽힌다. 통합은 첫 precmd 에 올라온다.
* bash — `--rcfile shellinteg/bash/rcfile.sh`. shim 이 시스템 bashrc 와 ~/.bashrc 를 읽는다.

⛔ 건드리지 않는 것: 비대화형(`셸 -c <cmd>` — 팝업·명령 탭) · Windows · zsh/bash 가 아닌 셸 ·
옵션이 꺼진 서버. PowerShell 은 계획만 있다(`shell-integration.ps1` 을 사용자가 직접 `$PROFILE`
에 건다 — `-NoExit -Command` 주입은 사용자 프로필 로드·종료코드를 건드려 별도 설계가 필요).
끄는 길: `pytmux cmd shell-integration off`(영속) 또는 서버 환경의 `PYTMUX_SHELL_INTEGRATION=0`.
"""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(_HERE, "shell-integration.sh")
ZSH_DIR = os.path.join(_HERE, "shellinteg", "zsh")
BASH_RCFILE = os.path.join(_HERE, "shellinteg", "bash", "rcfile.sh")

ENV_OFF = "PYTMUX_SHELL_INTEGRATION"


def enabled(server) -> bool:
    if os.environ.get(ENV_OFF, "").strip().lower() in ("0", "off", "false", "no"):
        return False
    return bool(getattr(server, "shell_integration", True))


def shell_launch(server, argv, env, is_windows=None):
    """argv(셸 하나, 대화형)·env 를 통합이 실린 모양으로. 해당 없으면 argv 를 그대로 돌려준다."""
    if is_windows is None:
        from ... import pty_backend
        is_windows = pty_backend.IS_WINDOWS
    if is_windows or len(argv) != 1 or not enabled(server):
        return argv
    name = os.path.basename(argv[0]).lstrip("-").lower()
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
    return argv

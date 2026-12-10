"""Claude Code **훅 명령**의 남은 몫 — 이슈 탭 수명 보고 + 은퇴한 statusline 다리의 뒤치다꺼리.

# 왜 있나 (pytmux-880 · 토큰 은퇴 B1)

종전 `ccbridge.py` 는 두 가지를 한 파일에 지고 있었다.

  ⓐ statusLine 다리(pytmux-527) — 패널 PATH 의 `claude` 심 + `--settings` 로 statusLine JSON 을
     받아 `<state>/cc/sl/` 에 떨구고, 서버의 `ccsl` 이 그것을 읽어 5h%·주간%·ctx%·모델을 댔다.
  ⓑ 이슈 탭 수명 훅(pytmux-751) — Windows `claude` 탭에 `--settings <cc>/issue-lifecycle.json`
     을 얹어 SessionEnd 가 `issue_lifecycle.report` 를 부르게 했다(이 길은 **항상 켜져** 있었다).

B1 은 ⓐ 를 걷는다(사용량 출처 = OAuth API 하나). ⓑ 는 사용량과 무관한 이슈 탭 기능이라
그대로 살려 이 파일로 옮겼다. 함께 옮긴 것: 훅 인터프리터 고르기(`hook_python` — 정확 채널
`exactedit` 도 쓴다)와 원자적 비공개 쓰기.

그리고 ⓐ 가 상태 디렉터리에 남긴 것을 **시작할 때 한 번** 치운다(`retire_statusline_bridge`).

# 무게

이 파일은 **훅 프로세스에서 단독으로** 돈다(`python issuehook.py session-end`). 최상단 import 는
표준 라이브러리만 둔다 — 서버 쪽 것(`ipc`)은 함수 안에서 늦게 읽는다.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

# 훅 하나가 claude 를 붙잡아 두는 최대 시간(초).
HOOK_TIMEOUT = 5

# 은퇴한 다리가 지은 `--settings` 파일에 들어 있던 표식 — 그 파일이 **우리 것**임을 가린다.
_BRIDGE_MARKER = "ccbridge.py"


def cc_dir(srv) -> str:
    """`<state>/cc` — 시험은 `srv._cc_dir_path` 로 돌린다."""
    path = getattr(srv, "_cc_dir_path", None)
    if path:
        return path
    from pytmuxlib import ipc
    return os.path.join(ipc.default_state_dir(), "cc")


# ---- 파일 쓰기(원자 · 0600) ----
def _write_private(path: str, data: bytes) -> None:
    """tmp → rename 으로 원자적으로 쓴다(0600). 읽는 쪽이 반쯤 쓴 파일을 안 본다."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = os.path.join(d, ".%s.%d.tmp" % (os.path.basename(path), os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def write_if_changed(path: str, data: bytes) -> None:
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return
    except OSError:
        pass
    _write_private(path, data)


def hook_python() -> str:
    """훅 명령에 쓸 인터프리터. Windows 의 pythonw 는 stdout 이 없어 python 으로 바꾼다."""
    exe = sys.executable or "python3"
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        alt = os.path.join(os.path.dirname(exe), base.replace("pythonw", "python", 1))
        if os.path.exists(alt):
            return alt
    return exe


# ---- 이슈 탭 수명(pytmux-751) ----
def windows_issue_command(cc_dir_: str, env: dict) -> str:
    """Scope the lifecycle settings to the default Windows Claude tab."""
    if not shutil.which("claude.exe", path=env.get("PATH", "")):
        return "claude"
    path = os.path.abspath(os.path.join(cc_dir_, "issue-lifecycle.json"))
    # Expand the quoted path in cmd, after the PTY backend has encoded argv.
    if any(char in path for char in '"%!\r\n'):
        return "claude"
    hook = {
        "type": "command", "command": hook_python(),
        "args": [os.path.abspath(__file__), "session-end"],
        "timeout": HOOK_TIMEOUT,
    }
    try:
        write_if_changed(path, json.dumps({"hooks": {"SessionEnd": [{"hooks": [hook]}]}}).encode("utf-8"))
    except OSError:
        return "claude"
    env["PYTMUX_CC_ISSUE_SETTINGS"] = f'"{path}"'
    return "claude.exe --settings %PYTMUX_CC_ISSUE_SETTINGS%"


def report_issue_lifecycle(event, env=None):
    env = os.environ if env is None else env
    if not env.get("PYTMUX_PANE_REF"):
        return
    import importlib
    from pathlib import Path

    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        lifecycle = importlib.import_module("pytmuxlib.claude.issue_lifecycle")
        lifecycle.report(event, env)
    except Exception:
        pass  # A hook failure must leave Claude and title handling available.


# ---- 은퇴한 statusline 다리 치우기(pytmux-880) ----
def _owned_settings(path: str) -> bool:
    """`<cc>/settings.json` 이 은퇴한 다리가 지은 것인가 — 우리 표식이 든 명령이 있으면 True.

    그 파일은 다리만 쓰던 자리라 사용자가 둘 일이 없지만, **우리 것이라고 가릴 수 있을 때만**
    지운다(읽지 못하거나 표식이 없으면 그대로 둔다)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        return False
    return _BRIDGE_MARKER in text


def retire_statusline_bridge(cc_dir_: str) -> list:
    """은퇴한 다리가 `<state>/cc` 에 남긴 것을 치운다. 지운 이름들을 돌려준다(시험·진단용).

    치우는 것: 심 `bin/claude`(남으면 이미 떠 있는 셸이 claude 를 그것으로 띄운다 — 심은
    settings 가 없으면 주입 없이 진짜 claude 로 가지만, 심 자체를 남길 이유가 없다) ·
    관측 디렉터리 `sl/`·`titled/` · 다리의 `--settings` 파일(우리 표식이 있을 때만) ·
    이름 규칙 사본 `namesync.json`.

    ⛔ 건드리지 않는 것: 사용자의 `~/.claude/settings.json`(다리는 처음부터 그것을 쓰지
    않았다 — `--settings` 로 덧얹었을 뿐이다) · 이슈 탭 훅 `issue-lifecycle.json`(살아 있는
    기능이다). 멱등이다 — 두 번째 부름은 아무것도 안 지운다."""
    removed = []
    if not cc_dir_ or not os.path.isdir(cc_dir_):
        return removed
    shim = os.path.join(cc_dir_, "bin", "claude")
    if os.path.lexists(shim):
        try:
            os.unlink(shim)
            removed.append("bin/claude")
        except OSError:
            pass
    try:
        os.rmdir(os.path.join(cc_dir_, "bin"))      # 비었을 때만 지워진다
    except OSError:
        pass
    for sub in ("sl", "titled"):
        d = os.path.join(cc_dir_, sub)
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d, ignore_errors=True)
            if not os.path.exists(d):
                removed.append(sub + "/")
    settings = os.path.join(cc_dir_, "settings.json")
    if _owned_settings(settings):
        try:
            os.unlink(settings)
            removed.append("settings.json")
        except OSError:
            pass
    ns = os.path.join(cc_dir_, "namesync.json")
    if os.path.isfile(ns):
        try:
            os.unlink(ns)
            removed.append("namesync.json")
        except OSError:
            pass
    return removed


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    sub = argv[0] if argv else ""
    try:
        raw = sys.stdin.buffer.read()
    except (OSError, ValueError, AttributeError):
        raw = b""
    if sub == "session-end":
        try:
            data = json.loads(raw)
        except ValueError:
            return 0
        # /clear and interactive /resume keep the Claude process alive.
        reason = data.get("reason") if isinstance(data, dict) else None
        if isinstance(reason, str) and reason not in ("clear", "resume"):
            report_issue_lifecycle("session-end")
        return 0
    return 0


if __name__ == "__main__":
    # 단독 실행이면 sys.path[0] 이 이 패키지 디렉터리다 — 그 안의 모듈 이름(tokens·
    # claude …)이 표준 라이브러리·코어를 가리지 않게 뺀다.
    _here = os.path.dirname(os.path.abspath(__file__))
    if sys.path and os.path.abspath(sys.path[0] or ".") == _here:
        sys.path.pop(0)
    sys.exit(main())

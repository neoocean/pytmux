"""bash 셸 통합의 DEBUG 트랩 가드(pytmux-834).

# 무엇을 지키나

bash 갈래는 preexec 이 없어 DEBUG 트랩으로 「명령 실행 시작」을 흉내 낸다. 그 트랩은
**PROMPT_COMMAND 의 명령에도** 걸린다. 종전 스크립트는 「프롬프트 뒤 첫 명령」 플래그 하나만
봐서, 트랩이 안 걸리는 줄(서브셸 `(exit 3)` 같은 복합 명령)·빈 Enter 뒤에 PROMPT_COMMAND 의
`__pytmux_prompt` 를 사용자 명령으로 찍었다(Git Bash 실측:
`[('done','__pytmux_prompt',3), ('done','__pytmux_prompt',3), ('done','true',0), prompt]`).

관문:
  ① 빈 Enter 는 블록을 늘리지 않는다.
  ② `(exit 3)` 블록의 명령 글은 `(exit 3)`, exit 3.
  ③ 일반 명령(echo·false) 블록은 종전대로.
  ⓧ 사용자의 PROMPT_COMMAND 원소(`history -a`)도 명령으로 찍히지 않는다.

두 층으로 잰다.
  ⑴ 파이프 — `bash --rcfile <rc> -i` 에 줄을 흘려 낸 바이트를 진짜 패널 파서에 먹인다. 서버·PTY
     없이 빠르고, **뮤턴트(가드를 뺀 스크립트)에 같은 오라클을 대 운다는 것**도 여기서 잰다.
  ⑵ 실측 — 서버가 자동 주입한 bash 를 진짜 PTY(Windows 는 ConPTY 위 Git Bash)로 띄워 친다.

사용자의 실제 ~/.bashrc 는 읽지도 쓰지도 않는다 — HOME 은 매번 새 임시 디렉터리다.
"""
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile

import harness  # noqa: F401 (경로 설정)
from harness import patched, running_server, wait_for
from run import skip
from pytmuxlib import featurecalls_life
from pytmuxlib.blocks import launch
from pytmuxlib.blocks.segment import Segmenter
from pytmuxlib.model import Pane

_GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"

#: 친 줄 → 기대한 done 블록(명령 글, exit). 빈 줄은 블록이 없어야 한다(①).
_LINES = ["(exit 3)", "", "", "echo pytmux834", "", "false"]
_WANT = [("(exit 3)", 3), ("echo pytmux834", 0), ("false", 1)]


def _bash():
    if sys.platform == "win32":
        if not os.path.isfile(_GIT_BASH):
            skip("Git Bash 가 없다")
        return _GIT_BASH
    exe = shutil.which("bash")
    if exe is None:
        skip("bash 가 없다")
    return exe


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _blocks_of(data: bytes):
    pane = Pane(-1, -1, 120, 40)
    pane.osc_handler = featurecalls_life.pane_osc
    pane.feed(data)
    seg = getattr(pane, "_blocks_segmenter", None)
    return [(b.state, b.cmd, b.exit) for b in (seg.blocks if seg is not None else [])]


def _pipe_run(script_text: str, lines, *, user_prompt_command=None):
    """`script_text` 를 rc 로 싣은 대화형 bash 에 줄을 흘리고 패널이 세운 블록을 돌려준다."""
    bash = _bash()
    # bash 3.x(맥 기본 /bin/bash 3.2.57)는 stdin 이 파이프이면 `HISTCMD` 가 1 에서 안 움직인다
    # (2026-12-12 macOS 실측: 줄을 넷 흘려도 프롬프트마다 HC=1). 그러면 ⑶「트랩이 못 본 줄」
    # 갈래가 번호 차이를 못 봐 이 층으로는 잴 것이 없다. 같은 상자에서 진짜 PTY 로 재는
    # ⑵ 실측 시험은 `(exit 3)` 를 exit 3 블록으로 잡아 통과한다 — 제품이 아니라 이 층의 한계다.
    ver = subprocess.run([bash, "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True,
                         text=True, timeout=30).stdout.strip()
    if ver.isdigit() and int(ver) < 4:
        skip(f"bash {ver}.x 는 파이프 입력에서 HISTCMD 를 안 올린다 — 실측 층(⑵)이 잰다")
    home = tempfile.mkdtemp(prefix="pytmux-834-")
    try:
        integ = os.path.join(home, "integ.sh")
        with open(integ, "w", encoding="utf-8", newline="\n") as f:
            f.write(script_text.replace("\r\n", "\n"))
        rc = os.path.join(home, "rc.sh")
        with open(rc, "w", encoding="utf-8", newline="\n") as f:
            f.write('PS1="$ "\n')
            if user_prompt_command:
                f.write("PROMPT_COMMAND=%s\n" % _shq(user_prompt_command))
            f.write(". %s\n" % _shq(integ.replace("\\", "/")))
        env = {k: v for k, v in os.environ.items()
               if k not in ("BASH_ENV", "ENV", "PROMPT_COMMAND", "HISTCONTROL", "HISTFILE",
                            "__pytmux_shell_integration")}
        env.update(HOME=home, USERPROFILE=home, HISTFILE=os.path.join(home, ".hist"))
        stdin = "".join(ln + "\n" for ln in lines).encode()
        proc = subprocess.run([bash, "--noprofile", "--rcfile", rc.replace("\\", "/"), "-i"],
                              input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=env, cwd=home, timeout=60)
        return _blocks_of(proc.stdout), proc.stdout
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _shq(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def _assert_gates(blocks, raw=b"", lines=None):
    done = [(b[1], b[2]) for b in blocks if b[0] == "done"]
    assert done == _WANT, (done, blocks, raw[-2000:])
    assert blocks[-1] == ("prompt", "", None), blocks
    # ① 를 **바이트에서도** 잰다 — 빈 Enter 는 `133;A` 를 다시 내지 않는다(첫 프롬프트 + 명령마다
    # 하나). 서버(`segment._on_prompt_start`)가 명령 없는 프롬프트 블록에 다시 온 A 를 흡수하게
    # 된 뒤로(pytmux-896) 블록 목록만으로는 이 가드가 빠진 것이 안 보인다.
    if lines is not None:
        want_a = 1 + sum(1 for ln in lines if ln.strip())
        got_a = raw.count(b"\x1b]133;A")
        assert got_a == want_a, ("133;A 개수", got_a, want_a, raw[-2000:])


# ── ⑴ 파이프 ─────────────────────────────────────────────────────────────────

async def test_bash_debug_trap_ignores_prompt_command_and_empty_enter():
    blocks, raw = _pipe_run(_read(launch.SCRIPT), _LINES)
    _assert_gates(blocks, raw, _LINES)


async def test_bash_user_prompt_command_items_are_not_commands():
    """ⓧ 사용자 PROMPT_COMMAND(`history -a`)가 우리 것 뒤에 붙어 돌아도 블록이 안 된다."""
    blocks, raw = _pipe_run(_read(launch.SCRIPT), _LINES, user_prompt_command="history -a")
    _assert_gates(blocks, raw, _LINES)


async def test_bash_unrecorded_line_gets_a_block_without_a_wrong_command():
    """히스토리에 안 드는 줄(ignorespace)은 블록은 서되 엉뚱한 명령 글을 대지 않는다."""
    blocks, raw = _pipe_run(_read(launch.SCRIPT),
                            ["HISTCONTROL=ignorespace", " (exit 6)", "", "true"])
    done = [(b[1], b[2]) for b in blocks if b[0] == "done"]
    assert done == [("HISTCONTROL=ignorespace", 0), ("", 6), ("true", 0)], (done, raw[-2000:])


def _mutants(text: str):
    """가드를 하나씩 뺀 스크립트들(이름, 본문)."""
    t = text.replace("\r\n", "\n")
    guard_pc = "\t\t\t__pytmux_in_prompt_command && return\n"
    guard_self = "\t\t\t__pytmux_prompt|__pytmux_prompt\\;*) return ;;\n"
    guard_no = '[ "$no" != "$__pytmux_last_no" ]'
    out = [
        ("PROMPT_COMMAND 원소 가드 제거", t.replace(guard_pc, "")),
        ("__pytmux_prompt 자기 가드 + 원소 가드 제거",
         t.replace(guard_pc, "").replace(guard_self, "\t\t\t__pytmux_never__) return ;;\n")),
        ("명령 번호 비교 제거(빈 Enter 도 줄로 셈)", t.replace(guard_no, "true")),
        ("빈 Enter 갈래 제거(프롬프트를 다시 냄)",
         t.replace("\t\t\t__pytmux_at_prompt=1\n\t\t\treturn 0\n", "\t\t\t:\n")),
    ]
    for name, m in out:
        assert m != t, f"뮤턴트 치환 실패: {name}"
    return out


async def test_oracle_bites_when_a_guard_is_removed():
    """오라클 자가검사 — 가드를 빼면 위 관문 중 하나가 운다."""
    text = _read(launch.SCRIPT)
    survived = []
    for name, mutant in _mutants(text):
        caught = False
        for pc in (None, "history -a"):
            blocks, raw = _pipe_run(mutant, _LINES, user_prompt_command=pc)
            try:
                _assert_gates(blocks, raw, _LINES)
            except AssertionError:
                caught = True
                break
        if not caught:
            survived.append(name)
    assert not survived, f"가드를 빼도 시험이 안 운다: {survived}"


# ── ⑵ 실측: 서버가 주입한 bash 를 진짜 PTY 로 ────────────────────────────────────

def _record_osc():
    log = []
    orig = Segmenter.on_osc

    def on_osc(self, code, param, row=0):
        log.append(code if code != "133" else "133;" + param.split(";")[0])
        return orig(self, code, param, row)
    return log, on_osc


@contextlib.contextmanager
def _env(**kv):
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


async def test_live_injected_bash_blocks_skip_prompt_command_and_empty_enter():
    bash = _bash()
    from harness import pane_text
    home = tempfile.mkdtemp(prefix="pytmux-834-")
    try:
        with open(os.path.join(home, ".bashrc"), "w", newline="\n") as f:
            f.write('PS1="$ "\nPROMPT_COMMAND="history -a"\n')
        log, on_osc = _record_osc()
        env = dict(PYTMUX_SHELL=bash, HOME=home, USERPROFILE=home, APPDATA=home,
                   HISTFILE=os.path.join(home, ".hist"),
                   PYTMUX_SHELL_INTEGRATION=None, BASH_ENV=None, ENV=None,
                   PROMPT_COMMAND=None, HISTCONTROL=None)

        def blocks():
            seg = getattr(pane, "_blocks_segmenter", None)
            return [(b.state, b.cmd, b.exit) for b in (seg.blocks if seg is not None else [])]

        def done():
            return [(b[1], b[2]) for b in blocks() if b[0] == "done"]

        def diag():
            return f"OSC={log} blocks={blocks()!r}\n{pane_text(pane)}"

        with patched(Segmenter, on_osc=on_osc):
            async with running_server() as (srv, task, sock):
                with _env(**env):
                    sess = srv.new_session(200, 30)
                    pane = sess.active_window.active_pane
                    ok = await wait_for(lambda: blocks() and blocks()[-1][0] == "prompt",
                                        timeout=30)
                    assert ok, "첫 프롬프트가 안 섰다: " + diag()
                    want_iter = iter(_WANT)
                    for line in _LINES:
                        pane.pty.write(line.encode() + b"\r")
                        if not line:
                            # 빈 Enter 는 고친 뒤로 OSC 를 하나도 안 낸다 — 기다릴 신호가 없다.
                            # 셸은 줄을 차례로 읽으므로 다음 명령의 블록이 그 뒤를 보증한다.
                            continue
                        want = next(want_iter)
                        ok = await wait_for(lambda: want in done()
                                            and blocks()[-1][0] == "prompt", timeout=30)
                        assert ok, f"{line!r} 뒤 블록이 안 섰다: " + diag()
                    _assert_gates(blocks(), diag().encode())
    finally:
        shutil.rmtree(home, ignore_errors=True)

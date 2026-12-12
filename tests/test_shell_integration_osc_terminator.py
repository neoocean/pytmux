"""셸 통합 스크립트의 OSC 종결자와 ConPTY 연속 전달(pytmux-831).

# 무엇을 지키나

pytmux-780 의 Windows 블랙박스 판을 쓰면서 «ConPTY 는 ST(`ESC \\`)로 끝나는 OSC 가 틈 없이
이어 오면 첫 것만 넘긴다» 는 관찰이 남았다. 우리 셸 통합(`shell-integration.sh`·`.ps1`)은
**ST 로 끝내고** 한 프롬프트 주기에 `D` → `7` → `A`, `633;E` → `C` 를 틈 없이 붙여 내므로, 그
관찰이 맞다면 Windows 셸 통합의 블록이 `prompt` 에 멈춘다.

831 실측(2026-12-07) 결론: **그 관찰은 시험 스크립트의 리터럴 실수였다.** 재현 스크립트의
`"\\x1b]133;A\\x1b\\\\x1b]133;C…"` 는 파이썬에서 `ESC \\` 뒤에 ESC 없이 글자 `x1b]133;C` 가
오는 문자열이라 OSC 시작이 **하나뿐**이었다(나머지는 화면 글자). 바르게 짠 ST 연속 OSC 는
ConPTY 를 지나 전부 온다(cmd·PowerShell·Git Bash 실측).

그래서 이 파일은 셋을 잰다.
  ⑴ 정적 — 스크립트마다 OSC 를 내는 길이 `__pytmux_osc` **한 곳**이고, 그 종결자가 파서가
     받는 것(ST 또는 BEL)이다. 종결자는 스크립트에서 **뽑아 쓴다**(고정값 비교가 아니다) —
     BEL 로 바꿔도 맞고, 깨진 것으로 바꾸면 운다.
  ⑵ 파서 — 그 종결자로 짠 한 주기의 바이트를 **틈 없이** 패널에 먹이면 모든 OSC 가 블록에
     닿는다(ConPTY 와 무관한 서버 쪽 보증).
  ⑶ Windows 실측 — 진짜 ConPTY 위에서 ST 연속 OSC 가 전부 온다(cmd + 파이썬 출력), 그리고
     자동 주입된 PowerShell·Git Bash 가 A→C→D→A 를 차례로 낸다(파서가 받은 OSC 열을 기록).
"""
import contextlib
import os
import re
import shutil
import sys
import tempfile

import harness  # noqa: F401 (경로 설정)
from harness import patched, running_server, wait_for
from run import skip
from pytmuxlib import featurecalls_life
from pytmuxlib.blocks import launch
from pytmuxlib.blocks.segment import Segmenter
from pytmuxlib.model import Pane

ST = "\x1b\\"
BEL = "\x07"
#: 서버 파서(vtparse)가 OSC 를 닫는 종결자. C1 ST(0x9c)는 UTF-8 스트림에서 쓰지 않는다.
ACCEPTED = {ST: "ST", BEL: "BEL"}

_BLOCKS_DIR = os.path.dirname(launch.SCRIPT)


# ── ⑴ 정적: 스크립트의 OSC 종결자 표 ───────────────────────────────────────────

#: OSC 시작(ESC ]) 을 적는 표기들 — sh printf(`\033]`·`\e]`·`\x1b]`), PowerShell
#: (`$([char]27)]`·`` `e] ``·`[char]0x1b`).
_OSC_INTRO = re.compile(r"(\\033\]|\\e\]|\\x1b\]|\\u001b\]|\[char\]\s*(?:27|0x1[bB])\s*\)?\]|`e\])")


def _decode_sh_printf(fmt: str) -> str:
    """printf 형식 문자열의 이스케이프를 바이트로(우리가 쓰는 것만)."""
    out, i = [], 0
    while i < len(fmt):
        ch = fmt[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        nxt = fmt[i + 1:i + 2]
        if fmt.startswith("033", i + 1):
            out.append("\x1b"); i += 4
        elif fmt.startswith("007", i + 1):
            out.append("\x07"); i += 4
        elif nxt == "e":
            out.append("\x1b"); i += 2
        elif nxt == "a":
            out.append("\x07"); i += 2
        elif nxt == "\\":
            out.append("\\"); i += 2
        else:
            out.append(ch); i += 1
    return "".join(out)


def sh_terminator(text: str) -> str:
    """`.sh` 의 `__pytmux_osc` 가 OSC 뒤에 붙이는 바이트."""
    m = re.search(r"^__pytmux_osc\(\)\s*\{\s*printf\s+'([^']*)'", text, re.M)
    assert m, "shell-integration.sh 에 __pytmux_osc() { printf '…' } 정의가 없다"
    fmt = _decode_sh_printf(m.group(1))
    assert fmt.startswith("\x1b]%s"), f"OSC 형식이 ESC ] %s 로 시작하지 않는다: {fmt!r}"
    return fmt[len("\x1b]%s"):]


def ps1_terminator(text: str) -> str:
    """`.ps1` 의 `__pytmux_osc` 가 OSC 뒤에 붙이는 바이트."""
    m = re.search(r'function global:__pytmux_osc\b[^{]*\{\s*\[Console\]::Write\("([^"]*)"\)',
                  text)
    assert m, "shell-integration.ps1 에 __pytmux_osc 의 [Console]::Write(\"…\") 가 없다"
    body = m.group(1)
    body = re.sub(r"\$\(\[char\]\s*27\s*\)", "\x1b", body)
    body = re.sub(r"\$\(\[char\]\s*7\s*\)", "\x07", body)
    body = body.replace("`e", "\x1b").replace("`a", "\x07")
    assert body.startswith("\x1b]$payload"), f"OSC 형식이 ESC ] $payload 로 시작하지 않는다: {body!r}"
    return body[len("\x1b]$payload"):]


def _fish_unquote(lit: str) -> str:
    """fish 작은따옴표 문자열의 값 — 그 안의 escape 는 백슬래시 둘 · 백슬래시+따옴표 둘뿐이다."""
    return re.sub(r"\\([\\'])", r"\1", lit)


def fish_terminator(text: str) -> str:
    """`.fish` 의 `__pytmux_osc` 가 OSC 뒤에 붙이는 바이트(pytmux-896)."""
    m = re.search(r"^\s*function __pytmux_osc\b[^\n]*\n\s*printf\s+'((?:[^'\\]|\\.)*)'",
                  text, re.M)
    assert m, "shell-integration.fish 에 function __pytmux_osc / printf '…' 정의가 없다"
    fmt = _decode_sh_printf(_fish_unquote(m.group(1)))
    assert fmt.startswith("\x1b]%s"), f"OSC 형식이 ESC ] %s 로 시작하지 않는다: {fmt!r}"
    return fmt[len("\x1b]%s"):]


def _code_lines(text: str, comment: str = "#"):
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s and not s.startswith(comment):
            yield n, line


def check_script(text: str, kind: str) -> str:
    """스크립트 하나를 재고 종결자를 돌려준다. 어기면 AssertionError."""
    term = {"sh": sh_terminator, "ps1": ps1_terminator, "fish": fish_terminator}[kind](text)
    assert term in ACCEPTED, (
        f"{kind}: OSC 종결자 {term!r} 는 파서가 받는 ST/BEL 이 아니다 — 블록이 안 선다")
    # OSC 를 직접 적는 줄은 helper 정의 한 줄뿐이어야 한다(우회 출력이 있으면 그 종결자는
    # 이 표가 안 잰다).
    defs = [n for n, ln in _code_lines(text) if re.search(r"__pytmux_osc\s*(\(\)|\()", ln)
            and ("function" in ln or ln.lstrip().startswith("__pytmux_osc()"))
            or re.match(r"\s*function __pytmux_osc\s*$", ln)]
    assert len(defs) == 1, f"{kind}: __pytmux_osc 정의가 하나가 아니다: {defs}"
    raw = [(n, ln.strip()) for n, ln in _code_lines(text) if _OSC_INTRO.search(ln)]
    # 정의 줄 또는 그 바로 아래 줄(PowerShell 은 본문이 다음 줄이다) 한 곳뿐.
    assert len(raw) == 1 and defs[0] <= raw[0][0] <= defs[0] + 1, (
        f"{kind}: OSC 를 __pytmux_osc 밖에서 직접 낸다: {raw}")
    # 133·633·7 은 전부 그 helper 를 거친다.
    for n, ln in _code_lines(text):
        if re.search(r'["\'](?:133;|633;|7;file)', ln):
            assert "__pytmux_osc" in ln, f"{kind}:{n}: OSC 를 helper 없이 낸다: {ln.strip()}"
    return term


def _read(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def terminator_table():
    """(파일, OSC 를 내나, 종결자 이름) — 보고·시험 공용."""
    rows = []
    for root, _dirs, files in os.walk(_BLOCKS_DIR):
        for fn in sorted(files):
            if not (fn.endswith((".sh", ".ps1", ".fish")) or fn.startswith(".z")):
                continue
            path = os.path.join(root, fn)
            text = _read(path)
            rel = os.path.relpath(path, _BLOCKS_DIR).replace("\\", "/")
            if fn == "shell-integration.sh":
                rows.append((rel, True, ACCEPTED[check_script(text, "sh")]))
            elif fn == "shell-integration.ps1":
                rows.append((rel, True, ACCEPTED[check_script(text, "ps1")]))
            elif fn == "shell-integration.fish":
                rows.append((rel, True, ACCEPTED[check_script(text, "fish")]))
            else:
                rows.append((rel, bool(_OSC_INTRO.search(
                    "\n".join(ln for _n, ln in _code_lines(text)))), None))
    return rows


async def test_every_shell_script_terminates_osc_with_st_or_bel():
    rows = terminator_table()
    names = {r[0] for r in rows}
    # 공허 통과 방지 — 아는 넷이 다 걸렸다.
    assert {"shell-integration.sh", "shell-integration.ps1", "shell-integration.fish",
            "shellinteg/bash/rcfile.sh", "shellinteg/zsh/.zshenv"} <= names, rows
    for rel, emits, term in rows:
        if rel.startswith("shellinteg/"):
            # shim 은 통합 스크립트를 싣기만 한다 — OSC 를 스스로 내면 이 표 밖이 된다.
            assert not emits, f"{rel} 가 OSC 를 직접 낸다(종결자를 이 시험이 안 잰다)"
        else:
            assert emits and term in ("ST", "BEL"), (rel, term)


async def test_static_check_bites_on_a_broken_terminator():
    """오라클 자가검사 — 깨진 종결자·우회 출력을 실제로 잡는다."""
    sh = _read(launch.SCRIPT)
    ps = _read(launch.PS1_SCRIPT)
    fish = _read(launch.FISH_SCRIPT)
    src = {"sh": sh, "ps1": ps, "fish": fish}
    bad = [
        ("fish", fish.replace(r"printf '\e]%s\e\\\\'", r"printf '\e]%s\e'")),
        ("fish", fish + "\nprintf '\\e]133;A\\a'\n"),
        ("sh", sh.replace(r"printf '\033]%s\033\\'", r"printf '\033]%s\033'")),
        ("ps1", ps.replace('$([char]27)]$payload$([char]27)\\")',
                           '$([char]27)]$payload$([char]27)")')),
        ("sh", sh + '\nprintf \'\\033]133;A\\033\\\\\'\n'),
    ]
    for kind, text in bad:
        assert text != src[kind], "뮤턴트가 원본과 같다(치환 실패)"
        try:
            check_script(text, kind)
        except AssertionError:
            continue
        raise AssertionError(f"{kind} 뮤턴트를 못 잡았다")


# ── ⑵ 파서: 한 주기를 틈 없이 ────────────────────────────────────────────────────

def _cycle_bytes(term: str, cwd: str = "/tmp/w") -> bytes:
    """스크립트가 한 명령 주기에 내는 OSC 를 **사이 글자 없이** 이어 붙인 것.
    (첫 프롬프트: 7 → A · Enter: 633;E → C · 끝: D → 7 → A)."""
    osc = lambda p: "\x1b]" + p + term  # noqa: E731
    seq = (osc("7;file://h" + cwd) + osc("133;A") + osc("633;E;echo hi") + osc("133;C")
           + osc("133;D;3") + osc("7;file://h" + cwd) + osc("133;A"))
    return seq.encode()


def _fed_pane(data: bytes):
    pane = Pane(-1, -1, 40, 10)
    pane.osc_handler = featurecalls_life.pane_osc
    pane.feed(data)
    return getattr(pane, "_blocks_segmenter", None)


async def test_back_to_back_osc_with_the_scripts_terminator_all_reach_the_segmenter():
    for kind, path in (("sh", launch.SCRIPT), ("ps1", launch.PS1_SCRIPT),
                       ("fish", launch.FISH_SCRIPT)):
        term = check_script(_read(path), kind)
        seg = _fed_pane(_cycle_bytes(term))
        assert seg is not None, kind
        got = [(b.state, b.cmd, b.exit) for b in seg.blocks]
        # D;3 의 3 이 남아야 D 가 왔다는 뜻이다(A 만 와도 앞 블록은 exit=None 으로 닫힌다).
        assert got == [("done", "echo hi", 3), ("prompt", "", None)], (kind, got)
        assert seg.cwd == "/tmp/w", (kind, seg.cwd)


# ── ⑶ Windows 실측: ConPTY 를 지나서 ─────────────────────────────────────────────

def _record_osc():
    """파서가 세그멘터에 넘긴 OSC 열을 기록하는 on_osc 대체(원본은 그대로 부른다)."""
    log = []
    orig = Segmenter.on_osc

    def on_osc(self, code, param, row=0):
        log.append(code if code != "133" else "133;" + param.split(";")[0])
        return orig(self, code, param, row)
    return log, on_osc


def _seg(pane):
    return getattr(pane, "_blocks_segmenter", None)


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


async def _conpty_run(shell, typed_lines, *, home, want, integrated=True, timeout=30):
    """`shell` 패널을 띄워 줄들을 치고, (파서가 받은 OSC 열, 블록) 을 돌려준다.
    `want(blocks)` 가 참이 될 때까지 기다린다(못 오면 그 자리에서 실패)."""
    if sys.platform != "win32":
        skip("ConPTY 실측은 Windows 에서만")
    from harness import pane_text
    log, on_osc = _record_osc()
    env = dict(PYTMUX_SHELL=shell, HOME=home, USERPROFILE=home, APPDATA=home,
               PYTMUX_SHELL_INTEGRATION=None, BASH_ENV=None, ENV=None, PROMPT_COMMAND=None)

    def blocks():
        seg = _seg(pane)
        return seg.blocks if seg is not None else []

    def diag():
        return f"OSC={log} blocks={blocks()!r}\n{pane_text(pane)}"

    with patched(Segmenter, on_osc=on_osc):
        async with running_server() as (srv, task, sock):
            with _env(**env):
                sess = srv.new_session(200, 30)
                pane = sess.active_window.active_pane
                if integrated:
                    ok = await wait_for(lambda: blocks() and blocks()[-1].state == "prompt",
                                        timeout=timeout)
                else:
                    ok = await wait_for(lambda: ">" in pane_text(pane), timeout=timeout)
                assert ok, "첫 프롬프트가 안 섰다: " + diag()
                for line in typed_lines:
                    n = len(blocks())
                    pane.pty.write(line.encode() + b"\r")
                    if integrated:
                        # 다음 프롬프트(= 이 줄의 D 다음 A)가 설 때까지.
                        ok = await wait_for(lambda: len(blocks()) > n
                                            and blocks()[-1].state == "prompt", timeout=timeout)
                        assert ok, f"{line!r} 뒤 프롬프트가 안 섰다: " + diag()
                ok = await wait_for(lambda: want(blocks()), timeout=timeout)
                assert ok, "기대한 블록이 안 왔다: " + diag()
                return list(log), [(b.state, b.cmd, b.exit) for b in blocks()]


def _emit_line(raw: str) -> str:
    return '"%s" -c "import sys;sys.stdout.write(%r);sys.stdout.flush()"' % (sys.executable, raw)


async def test_conpty_passes_back_to_back_st_terminated_osc133():
    """831 의 가설 자체 — 바르게 짠 ST 연속 OSC 133 이 ConPTY 를 지나 전부 온다.
    (재현 스크립트의 리터럴 실수 `\\x1b\\\\x1b]` 는 OSC 시작이 하나뿐이라 «첫 것만» 이 났다.)"""
    home = tempfile.mkdtemp(prefix="pytmux-831-")
    try:
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        seq = "\x1b]133;D;0" + ST + "\x1b]133;A" + ST + "\x1b]133;C" + ST + "\x1b]133;D;7" + ST
        log, blocks = await _conpty_run(
            comspec, [_emit_line(seq)], home=home, integrated=False,
            want=lambda b: any(x.exit == 7 for x in b))
        assert ["133;D", "133;A", "133;C", "133;D"] == [c for c in log if c.startswith("133;")][-4:], log
        assert ("done", "", 7) in blocks, blocks
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _assert_full_cycles(log, blocks, cmds):
    """명령마다 E→C→D→7→A 가 **빠짐없이 차례로** 왔다(ST 가 틈 없이 붙어 나가는 자리:
    `633;E`+`133;C`, `133;D`+`7`+`133;A`)."""
    want = ["7", "133;A"] + ["633", "133;C", "133;D", "7", "133;A"] * len(cmds)
    assert log[-len(want):] == want, (log, blocks)
    done = [b for b in blocks if b[0] == "done"]
    assert [(b[1], b[2]) for b in done[-len(cmds):]] == cmds, blocks
    assert blocks[-1] == ("prompt", "", None), blocks


async def test_powershell_auto_injected_integration_emits_every_transition_over_conpty():
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if sys.platform == "win32" and exe is None:
        skip("PowerShell 이 없다")
    home = tempfile.mkdtemp(prefix="pytmux-831-")
    try:
        cmds = [("echo pytmux831", 0), ('cmd /c "exit 3"', 3)]
        log, blocks = await _conpty_run(
            exe or "powershell", [c for c, _ in cmds], home=home,
            want=lambda b: any(x.exit == 3 for x in b))
        _assert_full_cycles(log, blocks, cmds)
    finally:
        shutil.rmtree(home, ignore_errors=True)


_GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


async def test_git_bash_auto_injected_integration_emits_every_transition_over_conpty():
    if sys.platform == "win32" and not os.path.isfile(_GIT_BASH):
        skip("Git Bash 가 없다")
    home = tempfile.mkdtemp(prefix="pytmux-831-")
    try:
        with open(os.path.join(home, ".bashrc"), "w", newline="\n") as f:
            f.write('PS1="$ "\n')
        cmds = [("echo pytmux831", 0), ("false", 1)]
        log, blocks = await _conpty_run(
            _GIT_BASH, [c for c, _ in cmds], home=home,
            want=lambda b: any(x.exit == 1 for x in b))
        _assert_full_cycles(log, blocks, cmds)
    finally:
        shutil.rmtree(home, ignore_errors=True)

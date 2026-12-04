"""pytmux-699 — 실 Textual 클라에서 셸 블록을 접고 다시 펼친다."""
from __future__ import annotations

import re
import shlex
import time
from pathlib import Path

from pytmuxlib.nativescreen import NativeScreen
from pytmuxlib.vtparse import VTTokenizer

from .. import screens
from ..session import ROOT, ptyshot

NAME = "T2-fold"
TIER = "T2"
TITLE = "셸 블록 접기 · 요약 · 본문 복원"

STEPS = ("attach", "shell-blocks", "fold", "unfold", "kill-server")
TIMEOUT = 25.0
SETTLE = 0.6
PROMPT = "qafold$"
KEEP_CMD = r"printf 'QA_KEEP_%s\n' 1 2"
FOLD_CMD = r"printf 'QA_FOLD_%s\n' 1 2"
KEEP_ROWS = ("QA_KEEP_1", "QA_KEEP_2")
FOLD_ROWS = ("QA_FOLD_1", "QA_FOLD_2")
KEEP_BLOCK = (f"{PROMPT} {KEEP_CMD}", *KEEP_ROWS)
BEFORE = (*KEEP_BLOCK, f"{PROMPT} {FOLD_CMD}", *FOLD_ROWS, PROMPT)
SUMMARY = f"{FOLD_CMD} «… 2줄 접힘»"
AFTER = (*KEEP_BLOCK, SUMMARY, PROMPT)
LIST_TITLES = ("블록 요약", "Block summary")
NO_BLOCKS = ("이 패널에는 블록이 없다", "No blocks in this pane")


class _Frames:
    """Textual 의 증분 ANSI 출력을 재생해 그 순간의 화면 행을 읽는다."""

    def __init__(self, client, cols, rows):
        self.client = client
        self.screen = NativeScreen(cols, rows)
        self.parser = VTTokenizer(self.screen)
        self.offset = 0
        self.rows = tuple(self.screen.display)

    def send(self, keys):
        self.client.feed(0, keys)

    def wait(self, predicate, timeout=TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.client.pump(0.05)
            raw = self.client.raw(0)
            self.parser.feed(raw[self.offset:])
            self.offset = len(raw)
            self.rows = tuple(row.rstrip() for row in self.screen.display)
            if self.broken():
                break
            if predicate(self.rows):
                return True
        return False

    def settle(self, quiet=SETTLE):
        """프레임이 ``quiet`` 초 동안 안 바뀔 때까지 펌프한다(상한 TIMEOUT).

        pytmux-731: 요약 판을 닫는 도중의 프레임(모달 잔상이 남은 행)을 «접기 전» 기준으로
        잡아, 펼친 뒤의 올바른 화면이 기준과 안 맞았다(2026-12-04 04:00 실측).
        """
        deadline = time.monotonic() + TIMEOUT
        last, since = self.rows, time.monotonic()
        while time.monotonic() < deadline and not self.broken():
            self.wait(lambda rows: rows != last, timeout=quiet)
            if self.rows != last:
                last, since = self.rows, time.monotonic()
            elif time.monotonic() - since >= quiet:
                return True
        return False

    def broken(self):
        return not self.client.alive(0) or screens.has_traceback(self.client.text(0))

    def expect(self, ctx, predicate, key, expected):
        if self.wait(predicate):
            return True
        self.fail(ctx, key, expected)
        return False

    def fail(self, ctx, key, expected):
        actual = "\n".join(row for row in self.rows if row.strip())
        if not self.client.alive(0):
            actual = "클라가 스스로 종료했다\n" + actual
        ctx.fail(oracle="client/fold_frame", key=key, severity="S2",
                 title=f"블록 접기 시나리오에서 기대한 화면이 안 보인다 — {key}",
                 expected=expected, actual=actual[-2400:] +
                 ctx.evidence(f"fold-{key}", self.client.raw(0)))


def _contains(rows, *needles):
    return any(needle in row for row in rows for needle in needles)


#: 활성 패널 오른쪽 테두리 위에 그려지는 IME 배지(`[EN]`·`[한]`). 커서 줄에만 붙어서
#: 그대로 비교하면 프롬프트 줄이 절대 안 맞는다(macOS 실측 2026-12-03).
_IME_BADGE = re.compile(r"\s*\[(?:EN|한)\]$")


def _norm(row):
    return _IME_BADGE.sub("", row.strip(" │")).strip(" │")


def _has_rows(rows, block):
    # 패널 테두리·양끝 여백·IME 배지를 걷은 뒤 인접한 행을 비교한다.
    body = tuple(_norm(row) for row in rows)
    return any(body[i:i + len(block)] == block for i in range(len(body)))


def _has_completed_block(rows, command):
    # 요약 판은 화면 가운데 뜨는 모달(InfoScreen)이라 그 줄이 행 맨 앞에 오지 않는다 —
    # `│QA_KEEP_2       │ ok  printf …` 처럼 뒤에 깔린 패널 글 다음에 선다(macOS 실측
    # 2026-12-03: startswith 로 보면 블록 3개가 다 와 있는데도 「완료 블록 없음」이 됐다).
    # 그래서 모달 테두리 `│` 바로 뒤에 선 줄을 찾는다.
    needle = f"ok  {command}"
    return any(cell.strip().startswith(needle) for row in rows for cell in row.split("│"))


def _shell_blocks(ctx, step, frames):
    frames.send(b"exec /usr/bin/env HISTFILE=/dev/null PROMPT_COMMAND= PS1='qafold$ ' "
                b"BASH_SILENCE_DEPRECATION_WARNING=1 "
                b"/bin/bash --noprofile --norc -i\n")
    ready = lambda rows: _has_rows(rows, (PROMPT,))
    if not frames.wait(ready):
        if frames.broken():
            frames.fail(ctx, "shell-start", "클라에 QA 셸 프롬프트가 보인다")
        else:
            step.skip("QA 패널에서 Bash 프롬프트를 확인하지 못해 셸 블록을 만들 수 없다")
        return False

    integration = Path(ROOT) / "pytmuxlib/plugins/blocks/shell-integration.sh"
    # 체크아웃 줄바꿈에 관계없이 배포하는 통합 스크립트를 패널의 Bash 에서 읽는다.
    # ⛔ 명령을 한 번에 몰아 보내지 않는다 — 앞 명령이 도는 동안 친 줄은 터미널 에코가
    #    출력 사이에 끼어 화면이 뒤섞인다(macOS 실측 2026-12-03). 하나씩 보내고 끝나기를 기다린다.
    # ⛔ `source <(…)` 는 쓰지 않는다 — macOS 의 /bin/bash 3.2 는 프로세스 치환을 source 하면
    #    **아무것도 안 읽고** 성공한다(실측 2026-12-03: 블록 0). eval 은 버전과 무관하다.
    frames.send((f"eval \"$(/usr/bin/tr -d '\\r' < {shlex.quote(str(integration))})\"; "
                 "clear\n").encode("utf-8"))
    if not frames.expect(ctx, lambda rows: (_has_rows(rows, (PROMPT,))
                                            and not _contains(rows, "eval \"$(")),
                         "integration", "셸 통합을 읽고 지운 화면의 프롬프트"):
        return False
    frames.send(f"{KEEP_CMD}\n".encode("utf-8"))
    if not frames.expect(ctx, lambda rows: _has_rows(rows, (*KEEP_BLOCK, PROMPT)),
                         "keep-block", "첫 명령의 출력 두 줄과 다음 프롬프트"):
        return False
    frames.send(f"{FOLD_CMD}\n".encode("utf-8"))
    baseline = lambda rows: _has_rows(rows, BEFORE)
    if not frames.expect(ctx, baseline, "baseline", "두 명령의 출력 두 줄씩과 다음 프롬프트"):
        return False

    # Ctrl+B : 로 명령 입력을 열고, 블록 목록에서 두 명령이 완료됐는지 확인한다.
    frames.send(b"\x02:")
    if not frames.expect(ctx, lambda rows: any(row.lstrip(" │").startswith(":") for row in rows),
                         "command-prompt", "summary 를 입력할 명령 프롬프트"):
        return False
    frames.send(b"summary\r")
    def completed(rows):
        return all(_has_completed_block(rows, command) for command in (KEEP_CMD, FOLD_CMD))

    if not frames.wait(lambda rows: completed(rows) or _contains(rows, *NO_BLOCKS)):
        if frames.broken() or not _contains(frames.rows, *LIST_TITLES, *NO_BLOCKS):
            frames.fail(ctx, "block-list", "블록 요약 판 또는 셸 블록이 없다는 안내")
            return False
    if not completed(frames.rows):
        step.skip("두 명령의 완료 블록을 확인할 수 없다(OSC 133 셸 통합)")
        return False

    # 요약 판을 닫고 덮개가 없는 원래 프레임을 잡는다.
    frames.send(b"q")
    return frames.expect(ctx, lambda rows: baseline(rows) and not _contains(rows, *LIST_TITLES),
                         "before-fold", "두 블록의 명령과 본문이 보이는 패널")


def _fold(ctx, frames):
    # Esc 는 Textual 이 단독 키로 인식한 것을 화면에서 확인한 뒤 b 를 보낸다.
    frames.send(b"\x1b")
    if not frames.expect(ctx, lambda rows: _contains(rows, "CMD("),
                         "escape-mode", "Esc 모드 표시"):
        return False
    frames.send(b"b")
    if not frames.expect(ctx, lambda rows: _contains(rows, "[block]"),
                         "block-mode", "블록 모드 표시 [block]"):
        return False

    # 블록 모드는 맨 끝의 입력 대기 프롬프트부터 고른다. ↑ 로 직전 완료 블록을 고른다.
    frames.send(b"\x1b[Az")
    return frames.expect(
        ctx,
        lambda rows: (_has_rows(rows, AFTER) and not _contains(rows, *FOLD_ROWS)
                      and sum("줄 접힘»" in row for row in rows) == 1),
        "collapsed", f"앞 블록과 다음 프롬프트 사이에 요약 한 줄만 보인다\n{SUMMARY}")


def _interior(rows):
    """탭바·패널 위 테두리·상태줄을 뺀 행 — 패널 본문과 아래 테두리."""
    return rows[2:-1]


def _skip(ctx, names, reason):
    for name in names:
        with ctx.step(name) as step:
            step.skip(reason)


def _exercise(ctx, frames):
    with ctx.step("attach"):
        attached = frames.expect(ctx, lambda rows: screens.tabbar("\n".join(rows)),
                                 "attach", "격리 세션의 탭바가 보인다")
    if not attached:
        _skip(ctx, STEPS[1:4], "클라의 초기 화면을 확인할 수 없다")
        return

    with ctx.step("shell-blocks") as step:
        prepared = _shell_blocks(ctx, step, frames)
    if not prepared:
        _skip(ctx, STEPS[2:4], "접기 전 두 셸 블록을 확인할 수 없다")
        return

    # 화면이 멎은 뒤 패널 본문과 아래 테두리를 기억한다(탭바·위 테두리·상태줄 제외).
    # 위 테두리는 활성 탭의 밑줄(`▀`)을 품어 탭 이름 길이를 따라가는데, 자동 이름짓기가
    # 시험 도중 `win`→`bash` 로 바꿀 수 있다(pytmux-731 · 부하 56 실측) — 접기와 무관하다.
    frames.settle()
    before = _interior(frames.rows)
    with ctx.step("fold"):
        folded = _fold(ctx, frames)
    if not folded:
        _skip(ctx, ("unfold",), "접힌 화면을 확인할 수 없다")
        return

    with ctx.step("unfold"):
        frames.send(b"z")
        frames.expect(ctx, lambda rows: _interior(rows) == before,
                      "expanded", "펼친 패널의 모든 행이 접기 전과 같다")


def run(ctx) -> None:
    if ptyshot.IS_WINDOWS:
        _skip(ctx, STEPS, "ptyshot 은 POSIX 전용(stdlib pty)")
        return

    session = ctx.session
    # Session.clients() 는 다중 클라 전용이므로 같은 PTY 하네스에 한 클라만 넘긴다.
    with ptyshot.Multi([session.client_argv()], cols=session.cols, rows=session.rows,
                       env={"PYTMUX_HOME": ctx.slot.home}) as client:
        _exercise(ctx, _Frames(client, session.cols, session.rows))

    with ctx.step("kill-server"):
        session.stop()
        if left := ctx.slot.residue():
            ctx.fail(oracle="lifecycle/clean_exit", key="fold-residue", severity="S3",
                     title="서버 종료 뒤에도 슬롯에 살아 있는 것이 남는다",
                     expected="슬롯 데몬과 pty-host 가 모두 내려간다",
                     actual="\n".join(left))

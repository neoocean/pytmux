#!/usr/bin/env python3
"""qa/fake_claude.py — **가짜 Claude 입력기**(pytmux/pytmux-856). 표준 라이브러리만 쓴다.

실 Claude 패널은 자동 검증 밖이다(루트 CLAUDE.md *"실 Claude 패널은 driver 검증 불가"*).
그래서 «Claude 입력칸을 다루는 pytmux 의 폐루프»(작성창 통째 대체 · 앞으로의 직접 편집)를
실 PTY 에서 재려면 **진짜 버퍼를 털어놓는 대역**이 있어야 한다. 이 파일이 그 대역이다:

- 그림: Claude Code 의 입력 상자와 같은 모양(`╭─…─╮` · `│ > 글 │` · `╰─…─╯`)에 긴 글은
  상자 폭에서 접고, 여러 줄을 받으며, 아래에 `? for shortcuts` 를 그린다(이 한 줄이 있어야
  서버가 이 패널을 Claude 로 알아본다 — `claude.claude_state` 의 idle 앵커).
- 커서: **하드웨어 커서**를 편집 자리에 둔다(작성창이 그 행에 맞춰 뜬다 · 긁기 파서가 그
  행을 앵커로 쓴다).
- 키: readline 류(Claude 문서 interactive-mode §Text editing 이 약속한 것과 그 언저리) —
  글자/UTF-8(한글 넓은 글자 포함) · Backspace · Delete · ←/→ · Home/End · Ctrl+A/E ·
  Alt+B/F · Alt+D · Ctrl+U/K/W/Y · Alt+Backspace · Ctrl+H(=Windows Ctrl+Backspace) ·
  Ctrl+D · Ctrl+C · Ctrl+J/Alt+Enter(줄바꿈) · bracketed paste · Enter(제출 — 상자 위에
  `SUBMITTED:<글>` 을 찍고 비운다).
- **Ctrl+G 외부 편집기**(pytmux-857) — 실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09`
  §5)한 꼴 그대로: `<임시>/claude/claude-prompt-<UUID>.md` 에 **펼친** 버퍼를 쓰고(UTF-8 · LF ·
  끝 줄바꿈 없음) `$VISUAL`(없으면 `$EDITOR`)을 **따옴표를 존중해** 나눈 토큰 + 경로로 돌린다.
  종료 코드 ≠ 0 이면 적용 안 함 · 끝나면 파일을 다시 읽어 **줄바꿈이 정확히 하나로 끝날 때만**
  그것을 떼고(안 고친 파일에도 · 실측 2026-12-12 `pytmux/pytmux-857`) 그 글이 지금 버퍼와
  같으면 버퍼·커서 무변, 다르면 통째 대체 · 커서는 끝, 붙여넣기 본문이 그대로 남았으면 같은
  자리표시자로 다시 접는다 · 파일은 지운다.
  편집기가 도는 동안 화면을 비운다(실 Claude 의 빈 화면). 고장 `--ignore-key ctrl-g` 는
  «Ctrl+G 를 못 받은 Claude»(권한 상자 등)다.
- **진짜 버퍼를 털어놓는다** — `--state <경로>` 에 JSON 을 원자적으로 쓴다(키 하나마다).
  오라클은 그것을 «화면에서 긁은 것» 과 대조한다. 그것이 이 대역의 존재 이유다.

고장 주입(인자 또는 `PYTMUX_FAKE_CLAUDE_*` 환경변수 — 인자가 이긴다):

| 인자 | 환경변수 | 무엇 |
| --- | --- | --- |
| `--drop-every N` | `…_DROP_EVERY` | N 번째 키마다 하나를 버린다(받기는 했다고 센다) |
| `--echo-delay-ms N` | `…_ECHO_DELAY_MS` | 버퍼는 곧바로 바뀌고 **화면만** N ms 늦게 그린다 |
| `--soft-cursor` | `…_SOFT_CURSOR=1` | 하드웨어 커서를 숨기고 커서 칸을 반전으로 그린다 |
| `--paste-collapse N` | `…_PASTE_COLLAPSE` | 줄바꿈이 N 개 이상인 붙여넣기를 `[Pasted text #k +M lines]` 로 접는다(화면에서 손실) |
| `--ignore-key K[,K…]` | `…_IGNORE_KEY` | 그 키를 못 들은 척한다(예: `ctrl-u`) |
| `--no-footer` | `…_NO_FOOTER=1` | `? for shortcuts` 를 안 그린다(→ 서버가 Claude 로 못 알아본다) |
| `--word-wrap` | `…_WORD_WRAP=1` | 실 Claude 처럼 **낱말로** 접는다(pytmux-942 · `wrap-ansi` `hard:true, trim:false` — 접힌 공백은 윗행 끝에 남는다). 기본은 글자 접기. ⚠ End·Ctrl+U 는 그대로 논리 줄 단위다(실 Claude 는 화면 행) |
| `--bs-fault few:K` · `many:K` | `…_BS_FAULT` | K 번째(1부터) Backspace 를 삼킨다(few · «한 글자 덜 지움») · 두 글자를 지운다(many · «한 글자 더 지움») — 직접 편집 폐루프(pytmux-855)의 복구 길 |

⚠ **실 Claude Code 와의 충실도는 검증되지 않았다** — 상자 모양·키 동작은 버전마다
다르다(현행 Claude 는 모서리 상자 대신 가로줄 구획을 그린다 · `claude.py` `_is_box_rule`).
여기 고른 것은 긁기 파서가 둘 다 받는 «구 UI» 모양이다. 단어 경계·Home/End·자리표시자의
`+M lines` 세는 법도 문서가 정한 범위 안에서의 추정이다.

⛔ 이 파일은 **자식 프로세스로 돈다**(격리 슬롯 서버의 패널 명령). pytmux 를 import 하지
   않는다 — 제품과 같은 코드로 대역을 지으면 같은 결함을 함께 가져서 오라클이 눈이 먼다.
"""
from __future__ import annotations

import argparse
import codecs
import json
import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field

ESC = "\x1b"
PASTE_START = ESC + "[200~"
PASTE_END = ESC + "[201~"
PROMPT = "> "
FOOTER = "? for shortcuts"
EMPTY_HINT = 'Try "edit <filepath> to…"'
SUBMIT_PREFIX = "SUBMITTED:"
STATE_VERSION = 1
#: 홀로 온 ESC 를 «Esc 키» 로 확정하기까지 기다리는 시간(초). 시퀀스가 두 번의 read 로
#: 쪼개져 와도 그 사이가 이보다 짧으면 한 시퀀스로 읽는다.
ESC_TIMEOUT = 0.05
#: 창 크기를 다시 재는 주기(초). SIGWINCH 를 안 쓴다 — Windows 에는 없다.
SIZE_POLL = 0.2
ENV_PREFIX = "PYTMUX_FAKE_CLAUDE_"


# ── 고장 주입 ────────────────────────────────────────────────────────────────

@dataclass
class Faults:
    drop_every: int = 0
    echo_delay_ms: int = 0
    soft_cursor: bool = False
    paste_collapse: int = 0
    ignore: tuple = ()
    no_footer: bool = False
    #: `("few"|"many", K)` 또는 `()` — K 번째 Backspace 에 거는 결함(pytmux-855).
    bs_fault: tuple = ()
    #: 실 Claude 매트릭스(pytmux-861 코멘트 251401)의 꼴 — 한 번에 읽은 덩어리가 이 바이트를 넘고 지우기 키가
    #: 들어 있으면 Ctrl+U 를 흘리고 Backspace 가 앞 `burst_keep` 글자를 못 지운다(실측: 62B 정상 · 66B 부터
    #: 앞 3글자가 남았다). `empty_hint` = 빈 입력칸에 `Try "…"` 안내 글자를 그린다. 0/False = 끔.
    burst_limit: int = 0
    burst_keep: int = 3
    empty_hint: bool = False
    word_wrap: bool = False      # 고장이 아니라 충실도 손잡이(pytmux-942) — `active()` 에 안 든다

    def active(self) -> bool:
        return bool(self.drop_every or self.echo_delay_ms or self.soft_cursor
                    or self.paste_collapse or self.ignore or self.no_footer or self.bs_fault
                    or self.burst_limit or self.empty_hint)

    def lossy(self, chunk: str) -> bool:
        """이 덩어리가 넘쳤나(`burst_limit`) — 지우기 키가 든 큰 덩어리만."""
        return bool(self.burst_limit and len(chunk.encode("utf-8")) > self.burst_limit
                    and ("\x7f" in chunk or "\x15" in chunk))


def parse_bs_fault(text: str) -> tuple:
    """`few:2` · `many:5` → `("few", 2)`. 빈 글은 `()`. 모양이 틀리면 ValueError(조용히 끄지 않는다)."""
    text = (text or "").strip().lower()
    if not text:
        return ()
    kind, _, k = text.partition(":")
    if kind not in ("few", "many") or not k.strip().isdigit() or int(k) < 1:
        raise ValueError("--bs-fault 는 few:K 또는 many:K(K ≥ 1)다: %r" % text)
    return kind, int(k)


def _norm_key(name: str) -> str:
    """키 이름 표기를 하나로 — `Ctrl+U` · `ctrl_u` · `C-u` 가 전부 `ctrl-u` 다."""
    n = name.strip().lower().replace("+", "-").replace("_", "-")
    if n.startswith("c-") and len(n) == 3:
        n = "ctrl-" + n[2]
    if n.startswith("m-") and len(n) == 3:
        n = "alt-" + n[2]
    return n


# ── 키 해독 ──────────────────────────────────────────────────────────────────
#
# 사건은 셋이다: ("text", 글자) · ("key", 이름) · ("paste", 글). 해독기는 **문자열**을
# 받는다(POSIX 는 UTF-8 점진 디코더 뒤, Windows 는 ReadConsoleW 가 이미 문자열이다).

_CTRL = {
    "\r": "enter", "\n": "ctrl-j", "\t": "tab", "\x7f": "backspace",
    "\x08": "ctrl-h", "\x01": "ctrl-a", "\x05": "ctrl-e", "\x15": "ctrl-u",
    "\x0b": "ctrl-k", "\x17": "ctrl-w", "\x19": "ctrl-y", "\x04": "ctrl-d",
    "\x03": "ctrl-c", "\x02": "ctrl-b", "\x06": "ctrl-f", "\x1f": "ctrl-_",
}
_CSI_LETTER = {"A": "up", "B": "down", "C": "right", "D": "left",
               "H": "home", "F": "end"}
_CSI_TILDE = {"1": "home", "7": "home", "4": "end", "8": "end", "3": "delete",
              "2": "insert"}
_MOD = {"2": "shift-", "3": "alt-", "5": "ctrl-", "6": "ctrl-shift-"}


def _parse_escape(buf: str):
    """`buf[0] == ESC` 인 머리를 읽는다. `(이름, 먹은 길이)` · 모자라면 `(None, 0)`."""
    if len(buf) < 2:
        return None, 0
    b = buf[1]
    if b == "[":
        for j in range(2, len(buf)):
            if 0x40 <= ord(buf[j]) <= 0x7E:
                params, final = buf[2:j], buf[j]
                return _csi_name(params, final), j + 1
        if len(buf) > 32:                      # 끝나지 않는 쓰레기 — 통째로 버린다
            return "unknown", len(buf)
        return None, 0
    if b == "O":
        if len(buf) < 3:
            return None, 0
        return _CSI_LETTER.get(buf[2], "unknown"), 3
    if b in ("\x7f", "\x08"):
        return "alt-backspace", 2
    if b == "\r":
        return "alt-enter", 2
    if b == ESC:
        return "esc", 1
    return "alt-" + b.lower(), 2


def _csi_name(params: str, final: str) -> str:
    if final == "~":
        if params == "200":
            return "paste-start"
        head, _, mod = params.partition(";")
        base = _CSI_TILDE.get(head)
        return (_MOD.get(mod, "") + base) if base else "unknown"
    base = _CSI_LETTER.get(final)
    if base is None:
        return "unknown"
    mod = params.split(";")[1] if ";" in params else ""
    return _MOD.get(mod, "") + base


class KeyDecoder:
    def __init__(self):
        self.buf = ""
        self.paste: str | None = None

    def pending(self) -> bool:
        """홀로 남은 ESC(또는 덜 온 시퀀스)를 쥐고 있나. 붙여넣기 중이면 아니다."""
        return bool(self.buf) and self.paste is None

    def feed(self, s: str) -> list:
        self.buf += s
        return self._drain(final=False)

    def flush(self) -> list:
        """입력이 멎었다 — 쥐고 있던 ESC 를 «Esc 키» 로 확정한다."""
        return self._drain(final=True)

    def _drain(self, final: bool) -> list:
        out = []
        while self.buf:
            if self.paste is not None:
                i = self.buf.find(PASTE_END)
                if i < 0:
                    keep = _suffix_prefix(self.buf, PASTE_END)
                    self.paste += self.buf[:len(self.buf) - keep]
                    self.buf = self.buf[len(self.buf) - keep:]
                    break
                self.paste += self.buf[:i]
                self.buf = self.buf[i + len(PASTE_END):]
                out.append(("paste", self.paste))
                self.paste = None
                continue
            c = self.buf[0]
            if c == ESC:
                name, n = _parse_escape(self.buf)
                if n == 0:
                    if not final:
                        break
                    name, n = "esc", 1
                self.buf = self.buf[n:]
                if name == "paste-start":
                    self.paste = ""
                    continue
                out.append(("key", name))
                continue
            self.buf = self.buf[1:]
            if c in _CTRL:
                out.append(("key", _CTRL[c]))
            elif ord(c) < 0x20:
                out.append(("key", "ctrl-%s" % chr(ord(c) + 0x60)))
            else:
                out.append(("text", c))
        return out


def _suffix_prefix(s: str, marker: str) -> int:
    """`s` 의 꼬리 중 `marker` 의 머리와 겹치는 가장 긴 길이(쪼개져 온 끝 표식 대비)."""
    for k in range(min(len(s), len(marker) - 1), 0, -1):
        if marker.startswith(s[-k:]):
            return k
    return 0


# ── 편집기(진짜 버퍼) ────────────────────────────────────────────────────────

def _is_word(ch: str) -> bool:
    """Claude 문서: 글자·숫자 런이 단어다(`_ . /` 는 경계). 한글은 글자다."""
    return ch.isalnum()


@dataclass
class Editor:
    faults: Faults = field(default_factory=Faults)
    text: str = ""
    cur: int = 0
    kill: str = ""
    pastes: dict = field(default_factory=dict)
    paste_n: int = 0
    submitted: list = field(default_factory=list)
    keys: int = 0
    dropped: int = 0
    ignored: int = 0
    #: 받은 Backspace 수 · 결함이 실제로 걸린 횟수(`bs_fault`).
    bs_seen: int = 0
    bs_faulted: int = 0
    seq: int = 0
    log: deque = field(default_factory=lambda: deque(maxlen=200))
    #: Ctrl+G 를 받았다 — 본체 루프가 외부 편집기를 돌린다(해독기·편집기는 순수하게 둔다).
    want_editor: bool = False
    #: 외부 편집기를 돌린 횟수 · 마지막 종료 코드 · 마지막 결과(`applied`/`unchanged`/`rc`/`none`).
    editor_runs: int = 0
    editor_rc: int | None = None
    editor_result: str = ""
    #: 지금 처리하는 덩어리가 넘쳤다(`Faults.burst_limit`) · 그래서 흘린 지우기 키 수.
    lossy: bool = False
    burst_dropped: int = 0

    # ── 사건 ─────────────────────────────────────────────────────────────────
    def handle(self, ev) -> None:
        kind, val = ev
        name = val if kind == "key" else kind
        self.keys += 1
        f = self.faults
        if f.drop_every and self.keys % f.drop_every == 0:
            self.dropped += 1
            self.log.append("drop:" + _log_name(kind, val))
            return
        if name in f.ignore:
            self.ignored += 1
            self.log.append("ignore:" + _log_name(kind, val))
            return
        if self.lossy and kind == "key" and (
                val == "ctrl-u" or (val == "backspace" and self.cur <= f.burst_keep)):
            self.burst_dropped += 1
            self.log.append("burst:" + _log_name(kind, val))
            self.seq += 1
            return
        if kind == "key" and val == "backspace" and f.bs_fault:
            self.bs_seen += 1
            if self.bs_seen == f.bs_fault[1]:
                self.bs_faulted += 1
                self.log.append("bsfault:%s:%s" % (f.bs_fault[0], _log_name(kind, val)))
                if f.bs_fault[0] == "many":
                    self.k_backspace()
                    self.k_backspace()
                self.seq += 1
                return
        self.log.append(_log_name(kind, val))
        if kind == "text":
            self.insert(val)
        elif kind == "paste":
            self.paste_in(val)
        else:
            fn = _KEYS.get(val)
            if fn is not None:
                fn(self)
        self.seq += 1

    # ── 원시 연산 ─────────────────────────────────────────────────────────────
    def insert(self, s: str) -> None:
        self.text = self.text[:self.cur] + s + self.text[self.cur:]
        self.cur += len(s)

    def delete(self, a: int, b: int, keep: bool = False) -> None:
        a, b = max(0, min(a, b)), min(len(self.text), max(a, b))
        if a == b:
            return
        if keep:
            self.kill = self.text[a:b]
        self.text = self.text[:a] + self.text[b:]
        if self.cur > b:
            self.cur -= b - a
        elif self.cur > a:
            self.cur = a

    def paste_in(self, s: str) -> None:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        n = s.count("\n")
        if self.faults.paste_collapse and n >= self.faults.paste_collapse:
            self.paste_n += 1
            token = "[Pasted text #%d +%d lines]" % (self.paste_n, n)
            self.pastes[token] = s
            s = token
        self.insert(s)

    def expanded(self) -> str:
        """제출하면 나갈 글 — 자리표시자를 원래 글로 되돌린 것(= 진짜 내용)."""
        out = self.text
        for token, body in self.pastes.items():
            out = out.replace(token, body)
        return out

    def _token_before(self) -> int:
        for token in self.pastes:
            if self.text[:self.cur].endswith(token):
                return len(token)
        return 0

    def _token_after(self) -> int:
        for token in self.pastes:
            if self.text[self.cur:].startswith(token):
                return len(token)
        return 0

    # ── 경계 ─────────────────────────────────────────────────────────────────
    def line_start(self, i=None) -> int:
        i = self.cur if i is None else i
        return self.text.rfind("\n", 0, i) + 1

    def line_end(self, i=None) -> int:
        i = self.cur if i is None else i
        j = self.text.find("\n", i)
        return len(self.text) if j < 0 else j

    def word_left(self) -> int:
        i = self.cur
        while i > 0 and not _is_word(self.text[i - 1]):
            i -= 1
        while i > 0 and _is_word(self.text[i - 1]):
            i -= 1
        return i

    def word_right(self) -> int:
        i, n = self.cur, len(self.text)
        while i < n and not _is_word(self.text[i]):
            i += 1
        while i < n and _is_word(self.text[i]):
            i += 1
        return i

    def space_left(self) -> int:
        """Ctrl+W — 앞 공백까지(unix-word-rubout)."""
        i = self.cur
        while i > 0 and self.text[i - 1].isspace():
            i -= 1
        while i > 0 and not self.text[i - 1].isspace():
            i -= 1
        return i

    # ── 키 ───────────────────────────────────────────────────────────────────
    def k_backspace(self):
        t = self._token_before()
        self.delete(self.cur - (t or 1), self.cur)

    def k_delete(self):
        t = self._token_after()
        self.delete(self.cur, self.cur + (t or 1))

    def k_left(self):
        self.cur = max(0, self.cur - 1)

    def k_right(self):
        self.cur = min(len(self.text), self.cur + 1)

    def k_home(self):
        """실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §2): 줄 처음 — **이미
        줄 처음이면 윗줄 처음**. 반복하면 버퍼 처음까지 걸어간다(Ctrl+A 는 그 줄에 머문다)."""
        ls = self.line_start()
        if ls < self.cur:
            self.cur = ls
        elif self.cur > 0:
            self.cur = self.line_start(self.cur - 1)

    def k_end(self):
        """실측 §2: 줄 끝 — **이미 줄 끝이면 아랫줄 끝**. 버퍼 끝에서는 무동작(Ctrl+E 는 그
        줄에 머문다). pytmux-854 의 «통째 대체» 가 이 넘어감에 기대어 버퍼 끝으로 간다."""
        le = self.line_end()
        if le > self.cur:
            self.cur = le
        elif self.cur < len(self.text):
            self.cur = self.line_end(self.cur + 1)

    def k_line_start(self):
        self.cur = self.line_start()

    def k_line_end(self):
        self.cur = self.line_end()

    def k_word_left(self):
        self.cur = self.word_left()

    def k_word_right(self):
        self.cur = self.word_right()

    def k_kill_word_forward(self):
        self.delete(self.cur, self.word_right(), keep=True)

    def k_kill_word_back(self):
        self.delete(self.word_left(), self.cur, keep=True)

    def k_ctrl_w(self):
        self.delete(self.space_left(), self.cur, keep=True)

    def k_ctrl_u(self):
        """줄 처음까지 지운다. **줄 처음에서 다시 누르면 앞 줄바꿈을 지운다** — 문서가
        「반복하면 여러 줄을 건너 비운다」고 약속한 동작이고, 실측(§2.1)으로 한 번에 반 줄씩
        (줄 내용 · 줄바꿈 교대)이라 버퍼 끝에서 N 줄에 2N−1 번이 든다."""
        ls = self.line_start()
        if ls < self.cur:
            self.delete(ls, self.cur, keep=True)
        elif self.cur > 0:
            self.delete(self.cur - 1, self.cur, keep=True)

    def k_ctrl_k(self):
        le = self.line_end()
        if le > self.cur:
            self.delete(self.cur, le, keep=True)
        elif self.cur < len(self.text):
            self.delete(self.cur, self.cur + 1, keep=True)

    def k_yank(self):
        if self.kill:
            self.insert(self.kill)

    def k_ctrl_d(self):
        if self.text:                              # 빈 프롬프트의 Ctrl+D 는 종료 신호 — 무시
            self.k_delete()

    def k_ctrl_c(self):
        self.text, self.cur = "", 0
        self.pastes = {}

    def k_newline(self):
        self.insert("\n")

    def k_up(self):
        ls = self.line_start()
        if ls == 0:
            return                                 # 실 Claude 는 여기서 히스토리로 간다
        col = self.cur - ls
        pls = self.line_start(ls - 1)
        self.cur = min(pls + col, ls - 1)

    def k_down(self):
        le = self.line_end()
        if le >= len(self.text):
            return
        col = self.cur - self.line_start()
        nls = le + 1
        self.cur = min(nls + col, self.line_end(nls))

    def k_enter(self):
        self.submitted.append(self.expanded())
        self.text, self.cur = "", 0
        self.pastes = {}

    def k_ctrl_g(self):
        self.want_editor = True


def editor_tokens(env=None, nt=None) -> list:
    """Claude 처럼 `VISUAL` → `EDITOR` 를 나눈다 — **따옴표를 존중한다**(실측 2026-12-12:
    `"…\\sp ace\\rec.cmd" --x` 를 그대로 실행). 없으면 빈 목록.

    도우미(`exact_helper.split_command`)와 **따로** 짠다 — 같은 함수를 쓰면 그 함수의 결함이 이
    대역에도 그대로 들어가 시험이 공허해진다. Windows 는 `shlex.split(posix=False)` 로 토큰을
    가른 뒤 감싼 따옴표를 벗긴다(공백 든 따옴표 경로까지만 흉내 낸다)."""
    env = os.environ if env is None else env
    nt = (os.name == "nt") if nt is None else nt
    for name in ("VISUAL", "EDITOR"):
        v = (env.get(name) or "").strip()
        if v:
            if not nt:
                return shlex.split(v)
            out = []
            for tok in shlex.split(v, posix=False):
                if len(tok) >= 2 and tok[0] == tok[-1] == '"':
                    tok = tok[1:-1]
                out.append(tok)
            return out
    return []


def reread(new: str) -> str:
    """Claude 가 편집기 뒤 파일을 되읽어 버퍼로 삼는 글(실측 2026-12-12 · pytmux-857):
    줄바꿈 **정확히 하나**로 끝날 때만 뗀다 — `Q⏎`→`Q` · `Q⏎⏎`→`Q⏎⏎` · `A⏎B⏎`→`A⏎B` ·
    `Q␍⏎`→`Q`. (도우미의 `claude_reads` 와 따로 짠 대역 — 위 `editor_tokens` 와 같은 까닭.)"""
    for nl in ("\r\n", "\n"):
        if new.endswith(nl):
            body = new[:-len(nl)]
            return new if body.endswith("\n") else body
    return new


def external_edit(ed: Editor, tokens, tmpdir=None, run=None) -> str:
    """Ctrl+G 한 번 — 실측 §5 의 규칙대로 편집기를 돌리고 버퍼에 반영한다. 결과 낱말을 돌려준다.

    `run(argv) -> 종료 코드` 를 주면 그것으로 돌린다(시험) · 없으면 `subprocess.call`."""
    ed.want_editor = False
    if not tokens:
        ed.editor_result = "none"
        return ed.editor_result
    d = os.path.join(tmpdir or tempfile.gettempdir(), "claude")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "claude-prompt-%s.md" % uuid.uuid4())
    original = ed.expanded()
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(original)
    ed.editor_runs += 1
    try:
        argv = list(tokens) + [path]
        try:
            rc = (run or subprocess.call)(argv)
        except OSError:
            rc = 127
        ed.editor_rc = rc
        if rc != 0:
            ed.editor_result = "rc"
            return ed.editor_result
        with open(path, encoding="utf-8", newline="") as fh:
            new = fh.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    new = reread(new)
    if new == original:
        # 되읽은 글이 지금 버퍼와 같다 — 버퍼·커서 무변. ⚠ 안 고친 파일이라도 버퍼가 줄바꿈
        # «하나»로 끝났으면 여기 안 온다(그 줄바꿈을 떼어 아래에서 통째 대체 · 커서 끝 — 실측).
        ed.editor_result = "unchanged"
        return ed.editor_result
    # 붙여넣기 본문이 그대로 남아 있으면 같은 자리표시자로 다시 접는다(실측 §5).
    pastes = {}
    for token, body in ed.pastes.items():
        if body and body in new:
            new = new.replace(body, token, 1)
            pastes[token] = body
    ed.text, ed.cur, ed.pastes = new, len(new), pastes
    ed.seq += 1
    ed.editor_result = "applied"
    return ed.editor_result


def _log_name(kind, val) -> str:
    if kind == "text":
        return "text:" + val
    if kind == "paste":
        return "paste:%d" % len(val)
    return val


_KEYS = {
    "backspace": Editor.k_backspace, "delete": Editor.k_delete,
    "left": Editor.k_left, "right": Editor.k_right, "ctrl-b": Editor.k_left,
    "ctrl-f": Editor.k_right, "home": Editor.k_home, "end": Editor.k_end,
    "ctrl-a": Editor.k_line_start, "ctrl-e": Editor.k_line_end,
    "alt-b": Editor.k_word_left, "alt-f": Editor.k_word_right,
    "ctrl-left": Editor.k_word_left, "ctrl-right": Editor.k_word_right,
    "alt-d": Editor.k_kill_word_forward,
    "alt-backspace": Editor.k_kill_word_back, "ctrl-h": Editor.k_kill_word_back,
    "ctrl-w": Editor.k_ctrl_w, "ctrl-u": Editor.k_ctrl_u, "ctrl-k": Editor.k_ctrl_k,
    "ctrl-y": Editor.k_yank, "ctrl-d": Editor.k_ctrl_d, "ctrl-c": Editor.k_ctrl_c,
    "ctrl-j": Editor.k_newline, "alt-enter": Editor.k_newline,
    "up": Editor.k_up, "down": Editor.k_down, "enter": Editor.k_enter,
    "ctrl-g": Editor.k_ctrl_g,
}


# ── 그림 ─────────────────────────────────────────────────────────────────────

def cell_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    if ord(ch) < 0x20:
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def text_width(s: str) -> int:
    return sum(cell_width(c) for c in s)


@dataclass
class Frame:
    lines: list
    cursor: tuple            # (행, 열) 0 기준 — 화면 절대 좌표
    box_top: int             # 상자 윗변의 행


def layout(text: str, cur: int, width: int):
    """상자 안쪽 폭 `width` 에서 글을 접는다. `(행 문자열 목록, (커서 행, 커서 열))`.

    접기는 **글자 단위**다(넓은 글자가 걸치면 통째로 다음 행). 줄바꿈은 새 행을 연다.
    커서가 꽉 찬 행의 끝에 오면 다음 행의 처음으로 간다."""
    width = max(1, width)
    rows = [""]
    r = c = 0
    pos = None
    for i, ch in enumerate(text):
        if i == cur:
            pos = (r, c)
        if ch == "\n":
            rows.append("")
            r, c = r + 1, 0
            continue
        w = cell_width(ch)
        if c + w > width:
            rows.append("")
            r, c = r + 1, 0
            if i == cur:
                pos = (r, c)
        rows[r] += ch
        c += w
    if pos is None:
        if c >= width:
            rows.append("")
            r, c = r + 1, 0
        pos = (r, c)
    return rows, pos


def layout_words(text: str, cur: int, width: int):
    """실 Claude 의 낱말 접기(pytmux-942 · v2.1.337 번들 판독 — `wrap-ansi(…, {hard:true, trim:false})`).
    `layout` 과 같은 꼴을 돌려준다. 낱말이 안 들어가면 다음 행으로 가고 그 앞 공백은 윗행 끝에 남는다 ·
    꽉 찬 행 뒤 공백은 아랫행 머리로 · 폭보다 긴 낱말은 칸으로 자른다. 커서가 접힌 자리(윗행 끝 다음)면
    아랫행 처음이다 — 논리 줄 끝만 그 행 끝에 선다. ★ 접힌 행(논리 줄 첫 행이 아닌 행)은 **머리 공백을 안
    그린다**(Claude `displayText = text.trimStart()` · pytmux-948) — 꽉 찬 행 뒤 공백은 화면에 없고 그 공백에
    선 커서는 아랫행 0열이다."""
    width = max(1, width)
    rows, pos, base = [], None, 0
    for ln in text.split("\n"):
        spans, a, w = [], 0, 0           # 행마다 (시작, 끝) — 이 논리 줄 안 오프셋
        i = 0
        for k, word in enumerate(ln.split(" ")):
            if k:
                if w >= width:
                    spans.append((a, i))
                    a, w = i, 0
                i, w = i + 1, w + 1
            wl = sum(cell_width(ch) for ch in word)
            if wl > width:
                for ch in word:
                    if w + cell_width(ch) > width:
                        spans.append((a, i))
                        a, w = i, 0
                    i, w = i + 1, w + cell_width(ch)
                continue
            if w + wl > width and w > 0 and wl > 0:
                spans.append((a, i))
                a, w = i, 0
            i, w = i + len(word), w + wl
        spans.append((a, i))
        for n, (a, b) in enumerate(spans):
            d = a
            while n and d < b and ln[d] == " ":
                d += 1                       # 그림 시작(`displayStartOffset`)
            if pos is None and base + a <= cur and (cur < base + b or (n == len(spans) - 1
                                                                     and cur == base + b)):
                pos = (len(rows), text_width(ln[d:max(d, cur - base)]))
            rows.append(ln[d:b])
        base += len(ln) + 1
    return rows, pos or (len(rows) - 1, text_width(rows[-1]))


def render(ed: Editor, cols: int, rows: int, footer: bool = True, word_wrap: bool = False) -> Frame:
    cols = max(cols, 12)
    inner = cols - 6                     # "│ " + "> " + 글 + " │"
    body, (cr, cc) = (layout_words if word_wrap else layout)(ed.text, ed.cur, inner)
    if not ed.text and ed.faults.empty_hint:
        body = [_clip(EMPTY_HINT, inner)]        # 빈 칸의 안내 글자(커서는 0 자리 그대로 · pytmux-861)
    box = ["╭" + "─" * (cols - 2) + "╮"]
    for i, row in enumerate(body):
        lead = PROMPT if i == 0 else " " * len(PROMPT)
        box.append("│ " + lead + row + " " * max(0, inner - text_width(row)) + " │")
    box.append("╰" + "─" * (cols - 2) + "╯")
    tail = ["  " + FOOTER] if footer else []
    hist = [_clip(SUBMIT_PREFIX + s.replace("\n", "\\n"), cols) for s in ed.submitted]
    room = max(0, rows - len(box) - len(tail) - 1)
    hist = hist[-room:] if room else []
    lines = hist + [""] + box + tail
    top = len(hist) + 1
    return Frame(lines=lines, cursor=(top + 1 + cr, 4 + cc), box_top=top)


def _clip(s: str, cols: int) -> str:
    out, w = "", 0
    for ch in s:
        cw = cell_width(ch)
        if w + cw > cols:
            break
        out += ch
        w += cw
    return out


def paint(frame: Frame, soft_cursor: bool, cols: int = 0) -> str:
    """화면 전체를 다시 그리는 바이트(문자열). 깜박임은 상관없다 — 정확함이 전부다.

    ⛔ **폭을 꽉 채운 줄 뒤에는 `EL`(`ESC[K`)을 안 낸다.** 마지막 칸을 쓰면 커서가
       «줄바꿈 대기» 자리에 서는데, 거기서 낸 EL 은 **그 마지막 글자를 지운다**(xterm 규약 ·
       ConPTY 도 같다). 실측(2026-12-09 첫 런): 상자의 오른쪽 테두리 `╮`·`│` 가 통째로
       사라졌다 — 긁기 파서는 그래도 읽었지만 «같은 그림» 이 아니었다."""
    out = ["\x1b[?25l\x1b[H"]
    cr, cc = frame.cursor
    for i, line in enumerate(frame.lines):
        full = bool(cols) and text_width(line) >= cols
        if soft_cursor and i == cr:
            line = _reverse_at(line, cc)
        out.append(line if full else line + "\x1b[K")
        if i < len(frame.lines) - 1:
            out.append("\r\n")
    out.append("\x1b[J")
    out.append("\x1b[%d;%dH" % (cr + 1, cc + 1))
    if not soft_cursor:
        out.append("\x1b[?25h")
    return "".join(out)


def _reverse_at(line: str, col: int) -> str:
    w = 0
    for i, ch in enumerate(line):
        if w >= col:
            return line[:i] + "\x1b[7m" + ch + "\x1b[27m" + line[i + 1:]
        w += cell_width(ch)
    return line + " " * max(0, col - w) + "\x1b[7m \x1b[27m"


# ── 진짜 버퍼를 털어놓는다 ───────────────────────────────────────────────────

def snapshot(ed: Editor, frame: Frame | None, size, ready=True, error="") -> dict:
    return {
        "v": STATE_VERSION, "pid": os.getpid(), "ready": ready, "seq": ed.seq,
        "buffer": ed.text, "cursor": ed.cur, "expanded": ed.expanded(),
        "pastes": dict(ed.pastes), "submitted": list(ed.submitted),
        "keys": ed.keys, "dropped": ed.dropped, "ignored": ed.ignored,
        "bs_seen": ed.bs_seen, "bs_faulted": ed.bs_faulted,
        "log": list(ed.log),
        # 화면에 **지금 그려져 있는** 커서 칸(echo 지연이면 버퍼보다 늦다)과 그 판의 seq.
        "cursor_cell": list(frame.cursor) if frame else None,
        "rendered_seq": getattr(frame, "seq", None),
        "box_top": frame.box_top if frame else None,
        # 그린 판의 행(반전 표식 없는 글자만) — «클라가 본 화면 == 자식이 그린 화면» 재료.
        "frame": list(frame.lines) if frame else None,
        "cols": size[0], "rows": size[1],
        "faults": asdict(ed.faults), "error": error,
        "editor_runs": ed.editor_runs, "editor_rc": ed.editor_rc,
        "editor_result": ed.editor_result,
    }


def write_state(path: str, data: dict) -> None:
    """원자적으로 쓴다(tmp → replace). Windows 는 읽는 쪽이 파일을 쥐고 있으면 replace 가
    잠깐 거절되므로 몇 번 다시 한다 — 못 쓰면 다음 키에 또 쓴다(버리지 않는다)."""
    if not path:
        return
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.01)


def read_state(path: str) -> dict:
    """오라클 쪽 읽기. 반쯤 쓴 파일·없는 파일은 `{}` 다(부르는 쪽이 다시 묻는다)."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


# ── 오프라인 모형(메타 QA · 오라클의 기대값) ─────────────────────────────────

def run_keys(data, faults: Faults | None = None, editor: Editor | None = None) -> Editor:
    """바이트(또는 문자열)를 해독기+편집기에 흘린 결과. **실 PTY 없이** 같은 코드를 탄다 —
    실 PTY 에서 잰 진짜 버퍼와 이것이 다르면 키가 오는 길(pytmux·ConPTY)이 바꾼 것이다."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    ed = editor or Editor(faults=faults or Faults())
    dec = KeyDecoder()
    ed.lossy = ed.faults.lossy(data)          # 한 덩어리로 읽는다(본체 루프의 한 번 읽기와 같다)
    for ev in dec.feed(data) + dec.flush():
        ed.handle(ev)
    ed.lossy = False
    return ed


#: readline 적합성 표 — `(이름, 입력, 기대 버퍼, 기대 커서)`. 메타 QA 가 돌리고, 고장
#: 주입(`--ignore-key ctrl-u`)이 이 표를 실제로 깨는지로 표가 무는지를 잰다.
READLINE_CASES = (
    ("type", "hello", "hello", 5),
    ("korean-wide", "한글 ok", "한글 ok", 5),
    ("backspace", "hello\x7f\x7f", "hel", 3),
    ("left-insert-delete", "helo\x1b[Dl\x1b[3~", "hell", 4),
    ("ss3-arrows", "ac\x1bODb\x1bOC!", "abc!", 4),
    ("ctrl-arrows-words", "one two\x1b[1;5DX\x1b[1;5CY", "one XtwoY", 9),
    ("home-end", "abc\x1b[Hx\x1b[Fy", "xabcy", 5),
    # 실측 §2: Home/End 는 줄 가장자리에서 윗/아랫줄로 넘어가고, Ctrl+A/E 는 그 줄에 머문다.
    ("end-walks-lines", "ab\ncd\nef\x1b[A\x1b[A\x1b[D\x1b[F\x1b[F\x1b[FZ", "ab\ncd\nefZ", 9),
    ("home-walks-lines", "ab\ncd\x1b[H\x1b[HZ", "Zab\ncd", 1),
    ("ctrl-e-stays", "ab\ncd\x1b[A\x1b[D\x05\x05\x05Z", "abZ\ncd", 3),
    ("ctrl-a-e", "ab\ncd\x01X\x05Y", "ab\nXcdY", 7),
    ("alt-b-f", "foo bar.baz\x1bb\x1bbX\x1bfY", "foo XbarY.baz", 9),
    ("ctrl-u", "hello world\x1b[D\x1b[D\x1b[D\x1b[D\x1b[D\x15", "world", 0),
    ("ctrl-u-multiline", "ab\ncd\x15\x15", "ab", 2),
    ("ctrl-k", "hello world\x01\x1bf\x0b", "hello", 5),
    ("ctrl-w", "git commit -m\x17", "git commit ", 11),
    ("alt-backspace", "foo.bar\x1b\x7f", "foo.", 4),
    ("ctrl-h-word", "foo bar\x08", "foo ", 4),
    ("alt-d", "foo bar\x01\x1bd", " bar", 0),
    ("yank", "abc def\x17\x01\x19", "defabc ", 3),
    ("ctrl-d", "abc\x01\x04", "bc", 0),
    ("ctrl-c", "abc\x03", "", 0),
    ("newline", "a\nb\x1b\rc", "a\nb\nc", 5),
    ("paste", "x\x1b[200~a\r\nb\x1b[201~y", "xa\nby", 5),
    ("paste-split-marker", "\x1b[200~q\x1b[20", "", 0),
    ("enter-submits", "hi\r", "", 0),
    ("lone-esc-is-not-alt", "ab\x1b", "ab", 2),
)


def conformance(faults: Faults | None = None) -> list[str]:
    """적합성 표를 돌려 어긋난 줄을 돌려준다(빈 목록 = 전부 맞다)."""
    bad = []
    for name, data, want, cur in READLINE_CASES:
        ed = run_keys(data, faults)
        if (ed.text, ed.cur) != (want, cur):
            bad.append("%s: 기대 %r@%d · 실제 %r@%d" % (name, want, cur, ed.text, ed.cur))
    return bad


# ── 단말 ─────────────────────────────────────────────────────────────────────

class _PosixTerm:
    def __init__(self):
        import termios
        import tty
        self.fd = sys.stdin.fileno()
        self._termios = termios
        self.saved = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        self.dec = codecs.getincrementaldecoder("utf-8")("replace")

    def read(self) -> str | None:
        try:
            b = os.read(self.fd, 4096)
        except OSError:
            return None
        if not b:
            return None
        return self.dec.decode(b)

    def write(self, s: str) -> None:
        os.write(sys.stdout.fileno(), s.encode("utf-8"))

    def restore(self) -> None:
        try:
            self._termios.tcsetattr(self.fd, self._termios.TCSADRAIN, self.saved)
        except Exception:
            pass


class _WinTerm:
    """Windows 콘솔(ConPTY 아래). VT 입력 모드를 켜서 ←·Alt+B·bracketed paste 가
    **VT 시퀀스 그대로** 오게 한다 — 그래야 POSIX 와 같은 해독기를 탄다."""

    ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
    ENABLE_PROCESSED_OUTPUT = 0x0001
    ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
    DISABLE_NEWLINE_AUTO_RETURN = 0x0008

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        k = self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetStdHandle.restype = wintypes.HANDLE
        self.hin = k.GetStdHandle(-10)
        self.hout = k.GetStdHandle(-11)
        self.saved_in = wintypes.DWORD()
        self.saved_out = wintypes.DWORD()
        k.GetConsoleMode(self.hin, ctypes.byref(self.saved_in))
        k.GetConsoleMode(self.hout, ctypes.byref(self.saved_out))
        self.saved_cp = (k.GetConsoleCP(), k.GetConsoleOutputCP())
        k.SetConsoleCP(65001)
        k.SetConsoleOutputCP(65001)
        k.SetConsoleMode(self.hin, self.ENABLE_VIRTUAL_TERMINAL_INPUT)
        k.SetConsoleMode(self.hout, self.ENABLE_PROCESSED_OUTPUT
                         | self.ENABLE_VIRTUAL_TERMINAL_PROCESSING
                         | self.DISABLE_NEWLINE_AUTO_RETURN)
        self.buf = ctypes.create_unicode_buffer(4096)
        self.hold = ""

    def read(self) -> str | None:
        n = self.ctypes.c_ulong(0)
        ok = self.k32.ReadConsoleW(self.hin, self.buf, 4095, self.ctypes.byref(n), None)
        if not ok:
            return None
        s = self.hold + self.buf[:n.value]
        self.hold = ""
        if s and "\ud800" <= s[-1] <= "\udbff":      # 반쪽 대리쌍은 다음 read 와 잇는다
            s, self.hold = s[:-1], s[-1]
        try:
            return s.encode("utf-16", "surrogatepass").decode("utf-16")
        except UnicodeError:
            return s

    def write(self, s: str) -> None:
        sys.stdout.buffer.write(s.encode("utf-8"))
        sys.stdout.buffer.flush()

    def restore(self) -> None:
        k = self.k32
        k.SetConsoleMode(self.hin, self.saved_in.value)
        k.SetConsoleMode(self.hout, self.saved_out.value)
        k.SetConsoleCP(self.saved_cp[0])
        k.SetConsoleOutputCP(self.saved_cp[1])


def _term_size() -> tuple:
    try:
        sz = os.get_terminal_size(sys.stdout.fileno())
        return sz.columns, sz.lines
    except OSError:
        return 80, 24


# ── 본체 ─────────────────────────────────────────────────────────────────────

def faults_from(args) -> Faults:
    def env(name, default=""):
        return os.environ.get(ENV_PREFIX + name, default)

    def pick_int(v, name):
        if v is not None:
            return int(v)
        e = env(name)
        return int(e) if e.strip() else 0

    def pick_flag(v, name):
        return bool(v) or env(name).strip() not in ("", "0")

    ignore = args.ignore_key if args.ignore_key is not None else env("IGNORE_KEY")
    keys = tuple(sorted({_norm_key(k) for k in ignore.split(",") if k.strip()}))
    return Faults(
        drop_every=pick_int(args.drop_every, "DROP_EVERY"),
        echo_delay_ms=pick_int(args.echo_delay_ms, "ECHO_DELAY_MS"),
        soft_cursor=pick_flag(args.soft_cursor, "SOFT_CURSOR"),
        paste_collapse=pick_int(args.paste_collapse, "PASTE_COLLAPSE"),
        ignore=keys,
        no_footer=pick_flag(args.no_footer, "NO_FOOTER"),
        word_wrap=pick_flag(args.word_wrap, "WORD_WRAP"),
        bs_fault=parse_bs_fault(args.bs_fault if args.bs_fault is not None else env("BS_FAULT")),
        burst_limit=pick_int(args.burst_limit, "BURST_LIMIT"),
        empty_hint=pick_flag(args.empty_hint, "EMPTY_HINT"))


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="가짜 Claude 입력기(QA 대역)")
    ap.add_argument("--state", default=os.environ.get(ENV_PREFIX + "STATE", ""),
                    help="진짜 버퍼를 털어놓을 JSON 경로")
    ap.add_argument("--drop-every", type=int)
    ap.add_argument("--echo-delay-ms", type=int)
    ap.add_argument("--soft-cursor", action="store_true", default=None)
    ap.add_argument("--paste-collapse", type=int)
    ap.add_argument("--ignore-key")
    ap.add_argument("--no-footer", action="store_true", default=None)
    ap.add_argument("--word-wrap", action="store_true", default=None)
    ap.add_argument("--bs-fault", help="few:K | many:K — K 번째 Backspace 결함(pytmux-855)")
    ap.add_argument("--burst-limit", type=int, help="넘친 덩어리의 지우기 결함 문턱(바이트 · pytmux-861)")
    ap.add_argument("--empty-hint", action="store_true", default=None,
                    help='빈 입력칸에 Try "…" 안내 글자(pytmux-861)')
    ap.add_argument("--selftest", action="store_true",
                    help="적합성 표만 돌리고 끝낸다(단말 없이)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    faults = faults_from(args)
    if args.selftest:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
        bad = conformance(faults)
        for b in bad:
            print(b)
        print("fake_claude selftest: %d/%d" % (len(READLINE_CASES) - len(bad),
                                              len(READLINE_CASES)))
        return 1 if bad else 0
    term = _WinTerm() if os.name == "nt" else _PosixTerm()
    ed = Editor(faults=faults)
    q: queue.Queue = queue.Queue()

    def reader():
        while True:
            s = term.read()
            q.put(s)
            if s is None:
                return

    threading.Thread(target=reader, daemon=True).start()
    dec = KeyDecoder()
    size = _term_size()
    frame = None
    render_at = 0.0                      # 0 = 그릴 것 없음
    last_input = time.monotonic()
    err = ""
    try:
        term.write("\x1b[?2004h\x1b[2J")
        frame = render(ed, size[0], size[1], footer=not faults.no_footer, word_wrap=faults.word_wrap)
        frame.seq = ed.seq
        term.write(paint(frame, faults.soft_cursor, size[0]))
        write_state(args.state, snapshot(ed, frame, size))
        while True:
            now = time.monotonic()
            timeout = SIZE_POLL
            if render_at:
                timeout = min(timeout, max(0.0, render_at - now))
            if dec.pending():
                timeout = min(timeout, max(0.0, last_input + ESC_TIMEOUT - now))
            try:
                chunk = q.get(timeout=timeout)
            except queue.Empty:
                chunk = ""
            if chunk is None:
                break
            now = time.monotonic()
            events = []
            if chunk:
                last_input = now
                events = dec.feed(chunk)
                ed.lossy = faults.lossy(chunk)
            elif dec.pending() and now - last_input >= ESC_TIMEOUT:
                events = dec.flush()
            for ev in events:
                ed.handle(ev)
                if ed.want_editor:
                    # 실 Claude 처럼 편집기가 도는 동안 화면을 비우고, 끝나면 통째로 다시 그린다.
                    term.write("\x1b[2J\x1b[H")
                    external_edit(ed, editor_tokens())
                    term.write("\x1b[2J")
                    render_at = render_at or time.monotonic()
            ed.lossy = False
            if events:
                # ★ 진짜 버퍼는 **곧바로** 쓴다 — 화면이 늦는(echo 지연) 고장에서도
                #   오라클은 진실을 본다. 화면은 아래에서 따로 그린다.
                write_state(args.state, snapshot(ed, frame, size))
                due = now + faults.echo_delay_ms / 1000.0
                render_at = min(render_at, due) if render_at else due
            new_size = _term_size()
            if new_size != size:
                size = new_size
                term.write("\x1b[2J")
                render_at = render_at or now
            if render_at and time.monotonic() >= render_at:
                render_at = 0.0
                frame = render(ed, size[0], size[1], footer=not faults.no_footer,
                               word_wrap=faults.word_wrap)
                frame.seq = ed.seq
                term.write(paint(frame, faults.soft_cursor, size[0]))
                write_state(args.state, snapshot(ed, frame, size))
    except Exception as e:                                # noqa: BLE001
        import traceback
        err = "%s: %s\n%s" % (type(e).__name__, e, traceback.format_exc())
        write_state(args.state, snapshot(ed, frame, size, ready=False, error=err))
    finally:
        try:
            term.write("\x1b[?2004l")
        except Exception:
            pass
        term.restore()
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())

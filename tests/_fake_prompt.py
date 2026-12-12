"""가짜 Claude 프롬프트 — 프롬프트 직접 선택 엔진(pytmux-853)의 골든·변이 시험이 쓰는 자식 모형.

실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` · Claude v2.1.337)의 반응만 흉내 낸다:
←/→ 는 한 글자(가장자리에서 무반응) · `ESC b`/`ESC f` 는 단어(글자·숫자 런 · `_`·공백은 경계 ·
줄을 건넌다) · `^A`/`^E` 는 **현재 논리 줄** 처음/끝 · ☠ `CSI 1;2A/B`(Shift+↑/↓)는 입력을 안 바꾸고
**effort 를 바꾼다**(`effort_changes` 에 센다). 그 밖의 바이트는 글자로 끼워 넣는다(`typed`).

화면은 Claude 의 일반 렌더러 꼴이다 — 구획선 · `❯`+NBSP 첫 줄 · 공백 2칸 연속 줄 · 구획선 · footer.
하드웨어 커서가 논리 커서 자리에 선다. 파일 이름이 `test_` 로 시작하지 않으므로 러너가 모듈로 돌리지 않는다.
"""
import re

from pytmuxlib.cellwidth import line_cells

#: SGR 마우스(1006) 한 사건 — Claude fullscreen 은 프롬프트 클릭을 커서 이동으로 받는다(pytmux-859).
_SGR = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")

RULE = "─" * 40
FOOTER = "  ⏵⏵ auto mode on (shift+tab to cycle)"
TOP = 2          # 박스 윗 구획선 행(그 위 두 줄은 대화)

_SEQS = {b"\x1b[D": "left", b"\x1b[C": "right", b"\x1bb": "wl", b"\x1bf": "wr",
         b"\x01": "home", b"\x05": "end", b"\x1b[1;2A": "effort", b"\x1b[1;2B": "effort",
         b"\x1b[1;2D": "left", b"\x1b[1;2C": "right", b"\x1b[1;2H": "home",
         b"\x1b[1;2F": "end", b"\x03": "ctrlc",
         # 직접 편집 M2(pytmux-855): Backspace · Delete · End(현재 줄 끝 — 거기서 또 누르면 다음 줄 끝) ·
         # Ctrl+U(줄 처음까지 — 줄 처음이면 앞 개행). 통째 대체(`promptreplace.clear_bytes`)가 이 셋이다.
         b"\x7f": "bs", b"\x08": "bs", b"\x1b[3~": "del", b"\x1b[F": "endkey", b"\x15": "ctrlu"}
PASTE_OPEN, PASTE_CLOSE = b"\x1b[200~", b"\x1b[201~"


def _word(ch):
    return ch.isalnum()


class FakePrompt:
    def __init__(self, text="", cursor=None, *, fault=None):
        """`fault` = 결함 주입(pytmux-855) `("few"|"many", k)` — k 번째(1부터) Backspace 를 삼킨다(few ·
        한 글자 덜 지움) · 두 글자를 지운다(many · 한 글자 더 지움)."""
        self.fault = fault
        self.bs_seen = 0
        self.drop_pastes = 0          # 결함 주입 — 앞으로 올 붙여넣기 N 개를 삼킨다
        self.buf = list(text)
        self.cur = len(self.buf) if cursor is None else cursor
        self.effort_changes = 0
        self.typed = []
        self.received = b""
        # 마우스(pytmux-859): `mouse=True` 면 fullscreen 흉내 — SGR 누름을 그 셀의 커서 이동으로 받는다.
        # `honor_clicks=False` 는 결함 주입(합성 클릭을 안 받는 앱 — 엔진은 ←/→ 로 맞춰야 한다).
        self.mouse = False
        self.honor_clicks = True
        self.clicks = 0

    # ── 화면 ──
    def rows(self):
        lines = "".join(self.buf).split("\n")
        out = ["● 이전 대답", "", RULE]
        for i, ln in enumerate(lines):
            out.append(("❯\xa0" if i == 0 else "  ") + ln)
        out += [RULE, FOOTER]
        return out

    def cursor_xy(self):
        before = "".join(self.buf[:self.cur]).split("\n")
        li, part = len(before) - 1, before[-1]
        return 2 + line_cells(part), TOP + 1 + li

    def text(self):
        return "".join(self.buf)

    # ── 키 ──
    def _line_start(self):
        i = self.cur
        while i > 0 and self.buf[i - 1] != "\n":
            i -= 1
        return i

    def _line_end(self):
        i = self.cur
        while i < len(self.buf) and self.buf[i] != "\n":
            i += 1
        return i

    def feed(self, data: bytes):
        self.received += data
        i = 0
        while i < len(data):
            if data.startswith(PASTE_OPEN, i):
                j = data.find(PASTE_CLOSE, i)
                j = len(data) if j < 0 else j
                body = data[i + len(PASTE_OPEN):j].decode("utf-8")
                if self.drop_pastes > 0:
                    self.drop_pastes -= 1          # 결함 주입 — 이 붙여넣기를 삼킨다
                    body = ""
                self.buf[self.cur:self.cur] = list(body)
                self.cur += len(body)
                i = j + len(PASTE_CLOSE)
                continue
            m = _SGR.match(data, i)
            if m is not None:
                self.clicks += 1
                if self.mouse and self.honor_clicks and m.group(4) == b"M" and m.group(1) == b"0":
                    self._click(int(m.group(2)) - 1, int(m.group(3)) - 1)
                i = m.end()
                continue
            for s, what in _SEQS.items():
                if data.startswith(s, i):
                    self._do(what)
                    i += len(s)
                    break
            else:
                n = _utf8_len(data[i])
                ch = data[i:i + n].decode("utf-8", "replace")
                self.typed.append(ch)
                self.buf.insert(self.cur, ch)
                self.cur += 1
                i += n

    def _click(self, col, row):
        """그 셀 앞의 위치로 커서를 옮긴다 — 그 행에서 열이 col 이하인 마지막 위치(행 밖이면 무반응)."""
        keep = self.cur
        best = None
        for i in range(len(self.buf) + 1):
            self.cur = i
            x, y = self.cursor_xy()
            if y == row and x <= col:
                best = i
        self.cur = keep if best is None else best

    def _do(self, what):
        b = self.buf
        if what == "left":
            self.cur = max(0, self.cur - 1)
        elif what == "right":
            self.cur = min(len(b), self.cur + 1)
        elif what == "wl":
            i = self.cur
            while i > 0 and not _word(b[i - 1]):
                i -= 1
            while i > 0 and _word(b[i - 1]):
                i -= 1
            self.cur = i
        elif what == "wr":
            i = self.cur
            while i < len(b) and not _word(b[i]):
                i += 1
            while i < len(b) and _word(b[i]):
                i += 1
            self.cur = i
        elif what == "home":
            self.cur = self._line_start()
        elif what == "end":
            self.cur = self._line_end()
        elif what == "effort":
            self.effort_changes += 1
        elif what == "ctrlc":
            self.buf, self.cur = [], 0
        elif what == "bs":
            self.bs_seen += 1
            k = 1
            if self.fault and self.fault[1] == self.bs_seen:
                k = 0 if self.fault[0] == "few" else 2
            for _ in range(k):
                if self.cur > 0:
                    del b[self.cur - 1]
                    self.cur -= 1
        elif what == "del":
            if self.cur < len(b):
                del b[self.cur]
        elif what == "endkey":
            e = self._line_end()
            if e == self.cur and e < len(b):
                self.cur += 1
                e = self._line_end()
            self.cur = e
        elif what == "ctrlu":
            s0 = self._line_start()
            if s0 == self.cur:
                if self.cur > 0:
                    del b[self.cur - 1]
                    self.cur -= 1
            else:
                del b[s0:self.cur]
                self.cur = s0


def _utf8_len(b0):
    return 1 if b0 < 0x80 else 2 if b0 >> 5 == 0b110 else 3 if b0 >> 4 == 0b1110 else \
        4 if b0 >> 3 == 0b11110 else 1

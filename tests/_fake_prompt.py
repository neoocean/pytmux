"""가짜 Claude 프롬프트 — 프롬프트 직접 선택 엔진(pytmux-853)의 골든·변이 시험이 쓰는 자식 모형.

실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` · Claude v2.1.337)의 반응만 흉내 낸다:
←/→ 는 한 글자(가장자리에서 무반응) · `ESC b`/`ESC f` 는 단어(글자·숫자 런 · `_`·공백은 경계 ·
줄을 건넌다) · `^A`/`^E` 는 **현재 논리 줄** 처음/끝 · ☠ `CSI 1;2A/B`(Shift+↑/↓)는 입력을 안 바꾸고
**effort 를 바꾼다**(`effort_changes` 에 센다). 그 밖의 바이트는 글자로 끼워 넣는다(`typed`).

화면은 Claude 의 일반 렌더러 꼴이다 — 구획선 · `❯`+NBSP 첫 줄 · 공백 2칸 연속 줄 · 구획선 · footer.
하드웨어 커서가 논리 커서 자리에 선다. 파일 이름이 `test_` 로 시작하지 않으므로 러너가 모듈로 돌리지 않는다.

`width`(패널 폭)를 주면 실 Claude 처럼 **긴 줄을 스스로 접는다**(pytmux-942) — 접는 폭 = 폭 − 4,
`wrap-ansi(…, {hard:true, trim:false})` 꼴(`claude_wrap`): 낱말이 안 들어가면 다음 행으로 가고 그 앞 공백은
윗행 끝에 남는다 · 꽉 찬 행 뒤의 공백은 아랫행 머리로 · 폭보다 긴 낱말은 칸으로 자른다. ★ 접힌 행(개행 뒤가
아닌 행)은 Claude 처럼 **머리 공백을 안 그린다**(`displayText = text.trimStart()` · pytmux-948) — 꽉 찬 행 뒤
공백은 화면 어디에도 없고, 그 공백에 선 커서는 아랫행 처음(0열)에 그려진다. 그때 End·Ctrl+U 는
**화면 행** 단위다(번들 판독 — `endOfLine`·`deleteToLineStart`) · Ctrl+A/E 는 그대로 논리 줄이다.

실 Claude 매트릭스(pytmux-861 코멘트 251401)가 드러낸 꼴 셋을 켤 수 있다(기본은 전부 꺼짐 — 종전 그대로):

- ``burst=(limit, keep)`` — 결함 A. 자식은 **그리기 사이에 온 바이트를 한 덩어리로** 읽는다(`rows`·
  `cursor_xy`·`text` 가 그리기 · 그 전까지 `feed` 는 쌓기만 한다). 한 덩어리가 ``limit`` 바이트를 넘고
  지우기 키(Backspace·Ctrl+U)가 들어 있으면 Ctrl+U 를 흘리고 Backspace 가 버퍼 앞 ``keep`` 글자를 못
  지운다. 실측의 겉꼴만 흉내 낸 모형이다 — 62 바이트까지 정상 · 66 바이트부터 앞 3글자가 남았다
  (`fix the bug in parser` → `fixfix teh bug in parser`) · 144자 비우기만으로 `Lor` 가 남았다.
- ``hint`` — 결함 B. 버퍼가 비면 Claude 처럼 ``❯ Try "…"`` 안내 글자를 그리고 커서는 0 자리에 선다.
- ``bottom`` — 결함 C. fullscreen 렌더러처럼 입력박스가 화면 **아래에** 붙는다(위를 빈 줄로 채워 높이
  ``bottom`` 행) — 논리 줄이 줄면 박스가 그만큼 내려온다.
"""
import re

from pytmuxlib.cellwidth import line_cells

#: SGR 마우스(1006) 한 사건 — Claude fullscreen 은 프롬프트 클릭을 커서 이동으로 받는다(pytmux-859).
_SGR = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")

RULE = "─" * 40


def claude_wrap(line, W):
    """논리 줄 하나를 Claude 처럼 접는다 → 행마다 `(시작, 끝)` 오프셋(행이 글을 빈틈없이 덮는다).
    `wrap-ansi` 의 `hard:true, trim:false` 를 옮긴 것(pytmux-942 · Claude Code v2.1.337 번들 판독)."""
    from pytmuxlib.cellwidth import cluster_cells
    rows = [[0, 0, 0]]                       # [시작, 끝, 폭]
    pos = 0
    for k, word in enumerate(line.split(" ")):
        cur = rows[-1]
        if k:
            if cur[2] >= W:
                rows.append([pos, pos, 0])
                cur = rows[-1]
            cur[1] += 1
            cur[2] += 1
            pos += 1
        wl = sum(cluster_cells(ch) for ch in word)
        if wl > W:
            for ch in word:
                cw = cluster_cells(ch)
                if cur[2] + cw > W:
                    rows.append([pos, pos, 0])
                    cur = rows[-1]
                cur[1] += 1
                cur[2] += cw
                pos += 1
            continue
        if cur[2] + wl > W and cur[2] > 0 and wl > 0:
            rows.append([pos, pos, 0])
            cur = rows[-1]
        cur[1] += len(word)
        cur[2] += wl
        pos += len(word)
    return [(a, b) for a, b, _w in rows]


def ambiguous_hidden(text, W):
    """pytmux-948 — 화면이 **못 가르는** 숨은 공백의 자리(글 오프셋 집합). 꽉 찬 행 뒤 낱말 경계의 공백은 화면에
    없고(trimStart), 긁기는 그것을 «칸으로 자름» 과 낱말 길이로 가른다(`claude.fold_join`): 윗행 마지막 낱말
    (전체) + 아랫행 첫 낱말 조각 ≤ 폭 이거나 조각이 폭 − 1(윗행에 사이 공백이 있다)이면 공백이다. 그 밖(폭보다 긴 낱말이 정확히 행 끝에서
    끝난 꼴 등)은 자름과 그림이 같다 — 거기서는 글자는 같고 공백만 다를 수 있다(뒤 행의 폭 셈까지 번진다)."""
    from pytmuxlib.cellwidth import cluster_cells

    def width(s):
        return sum(cluster_cells(ch) for ch in s)
    drop = set()
    base = 0
    for ln in text.split("\n"):
        spans = claude_wrap(ln, W)
        for k in range(1, len(spans)):
            a, b = spans[k]
            pa, pb = spans[k - 1]
            if a < b and ln[a] == " " and width(ln[pa:pb]) >= W:      # 숨은 공백(행 폭에 센 머리 공백)
                up = ln[:a].rsplit(" ", 1)[-1]
                low = ln[a:b].lstrip(" ").split(" ", 1)[0]
                if not (width(up) + width(low) <= W or (width(low) == W - 1 and " " in ln[pa:pb].lstrip(" "))):
                    drop.add(base + a)
        base += len(ln) + 1
    return drop


FOOTER = "  ⏵⏵ auto mode on (shift+tab to cycle)"
TOP = 2          # 박스 윗 구획선 행(그 위 두 줄은 대화)
HINT = 'Try "edit <filepath> to…"'     # 빈 입력칸의 안내 글자(실측 꼴 · pytmux-861 결함 B)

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
    def __init__(self, text="", cursor=None, *, fault=None, burst=None, hint=False, bottom=None,
                 width=None):
        """`fault` = 결함 주입(pytmux-855) `("few"|"many", k)` — k 번째(1부터) Backspace 를 삼킨다(few ·
        한 글자 덜 지움) · 두 글자를 지운다(many · 한 글자 더 지움). `burst`·`hint`·`bottom` = 모듈 문서."""
        self.fault = fault
        self.burst = burst
        self.hint = hint
        self.bottom = bottom
        self.footer = FOOTER           # 결함 E — 붙여넣기 안내 등이 모드 footer 를 덮는 꼴을 심는다
        self._queued = b""            # burst — 아직 안 읽은 덩어리
        self._lossy = False           # burst — 지금 처리하는 덩어리가 넘쳤다
        self.bursts = []              # burst — 읽은 덩어리의 (바이트 수, 넘쳤나)
        self.width = width            # 패널 폭 — 주면 긴 줄을 접는다(pytmux-942)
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
    def vrows(self):
        """화면 행마다 `(버퍼 시작, 버퍼 끝, 논리 줄 끝인가, 그림 시작)` — 접지 않으면 논리 줄 하나가 행
        하나다. 그림 시작 = 접힌 행이면 머리 공백을 건너뛴 자리(Claude `displayStartOffset` · pytmux-948)."""
        out, base = [], 0
        for ln in "".join(self.buf).split("\n"):
            spans = claude_wrap(ln, self.width - 4) if self.width else [(0, len(ln))]
            for k, (a, b) in enumerate(spans):
                d = a
                while k and d < b and ln[d] == " ":
                    d += 1
                out.append((base + a, base + b, k == len(spans) - 1, base + d))
            base += len(ln) + 1
        return out

    def _box(self):
        text = "".join(self.buf)
        rule = "─" * self.width if self.width else RULE
        out = ["● 이전 대답", "", rule]
        if self.hint and not self.buf:
            out.append("❯\xa0" + HINT)
        else:
            for i, (_a, b, _last, d) in enumerate(self.vrows()):
                out.append(("❯\xa0" if i == 0 else "  ") + text[d:b])
        out += [rule, self.footer]
        return out

    def _pad(self):
        """bottom — 박스를 아래에 붙이려고 위에 채운 빈 줄 수."""
        return max(0, self.bottom - len(self._box())) if self.bottom else 0

    def rows(self):
        self._drain()
        return [""] * self._pad() + self._box()

    def _vrow(self, pos):
        """버퍼 위치 pos 가 그려지는 화면 행과 그 행의 그림 시작 — 행 끝(접힌 자리)은 다음 행 머리다 · 논리 줄
        끝은 그 행이다."""
        rows = self.vrows()
        for k, (a, b, last, d) in enumerate(rows):
            if a <= pos < b or (pos == b and last):
                return k, d
        return len(rows) - 1, rows[-1][3]

    def cursor_xy(self):
        """그림 시작 앞(숨은 공백 위)의 커서는 0열이다(Claude `getPositionFromOffset` · pytmux-948)."""
        self._drain()
        k, d = self._vrow(self.cur)
        return 2 + line_cells("".join(self.buf[d:max(d, self.cur)])), self._pad() + TOP + 1 + k

    def text(self):
        self._drain()
        return "".join(self.buf)

    def _drain(self):
        """burst — 쌓인 덩어리를 한 번에 읽는다(그리기 직전)."""
        data, self._queued = self._queued, b""
        if not data:
            return
        limit = self.burst[0]
        self._lossy = len(data) > limit and (b"\x7f" in data or b"\x15" in data)
        self.bursts.append((len(data), self._lossy))
        try:
            self._process(data)
        finally:
            self._lossy = False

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
        if self.burst:
            self._queued += data
            return
        self._process(data)

    def _process(self, data: bytes):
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
            if self._lossy and self.cur <= self.burst[1]:
                return                     # burst — 넘친 덩어리의 Backspace 가 앞 글자를 못 지운다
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
        elif what == "endkey" and self.width:
            rows = self.vrows()
            k, _a = self._vrow(self.cur)
            e = rows[k][1] if rows[k][2] else rows[k][1] - 1     # 접힌 행 끝 = 그 행 마지막 글자 앞
            if e <= self.cur and k + 1 < len(rows):
                nb = rows[k + 1]
                e = nb[1] if nb[2] else nb[1] - 1
            self.cur = max(self.cur, e)
        elif what == "ctrlu" and self.width:
            if self._lossy:
                return                     # burst — 넘친 덩어리의 Ctrl+U 는 흘린다(접는 폭에서도)
            _k, a = self._vrow(self.cur)
            if a >= self.cur:
                if self.cur > 0:
                    del b[self.cur - 1]
                    self.cur -= 1
            else:
                del b[a:self.cur]
                self.cur = a
        elif what == "endkey":
            e = self._line_end()
            if e == self.cur and e < len(b):
                self.cur += 1
                e = self._line_end()
            self.cur = e
        elif what == "ctrlu":
            if self._lossy:
                return                     # burst — 넘친 덩어리의 Ctrl+U 는 흘린다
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

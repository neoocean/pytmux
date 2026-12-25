#!/usr/bin/env python3
"""화면 모델 오라클 픽스처 생성기 — Rust 서버 `crates/vt` 의 화면·스크롤백·와이어·패널.

정본 `pytmuxlib.model.Pane(-1, -1, cols, rows)` 에 바이트를 먹이고, 그때그때의 상태를
`crates/vt/tests/fixtures/vt_screen.json` 으로 떠 둔다. Rust 시험(`tests/screen_fixture.rs`)이 같은
단계를 밟아 **전부 같은지** 본다.

# 꼴

    {"cases": [{"name", "cols", "rows", "opts": {...}, "steps": [단계, …]}]}

단계는 첫 칸이 이름인 배열이다:

    ["feed", base64]           ["resize", cols, rows]        ["clock", 초]
    ["scroll", delta]          ["scroll_to", "top"|"live"]   ["render"]
    ["search", 검색어, "up"|"down", [lo, hi]|null]
    ["extract", y0, x0, y1, x1, 글]                          ["preview", w, h, 행들]
    ["export", 상태]           ["import"]  (직전 export 를 새 패널에 되살려 갈아탄다)
    ["dump", {...}]

덤프의 격자·스크롤백 행은 `[wrapped, [글, 스타일 번호], …]` 다. 글 안의 표지: `\\x00` = 넓은 글자의
뒤칸, `\\x01…\\x01` = 글자 둘 이상의 군집, `\\x02` = 한 번도 안 쓴 칸. 스타일은 덤프마다 표(`st`)로
묶는다: `전경|배경|깃발(biusrkd)|밑줄종류|밑줄색|링크`.

# 고정하는 것

모호폭(기본 narrow) · 줄 접힘 어림(`_prewrap_heuristic`) · 질의에 답하는지(`REPLY_TO_CHILD`) · 시계
(폭 축소 뒤 0.4초 가드와 동기화 출력의 시한). 어느 OS 에서 돌려도 같은 파일이 나온다.

    python3 scripts/gen_vt_fixture.py [--pytmux ..] [--fuzz 40] [--seed 0]
    python3 scripts/gen_vt_fixture.py --workloads <폴더>   # 벤치 입력만 만든다

`--fuzz` 를 크게 주고 `--out` 을 다른 데로 돌리면 큰 대조를 한 번 할 수 있다(Rust 쪽은
`VT_SCREEN_FIXTURE=<파일>` 로 읽는다).
"""

import argparse
import base64
import hashlib
import json
import os
import random
import sys
import types


# ── 말뭉치 ──────────────────────────────────────────────────────────────────

# tests/test_vt_parser_equivalence.py 의 `_CORPUS`·`_COLON_CSI` 사본. 그 모듈을 import 하면 시험
# 하니스가 딸려 와 상태 디렉터리를 건드리므로 옮겨 적는다.
CORPUS = [
    b"\x1b[2J\x1b[Hplain text line\r\nsecond line\r\n",
    b"\x1b[1mBOLD\x1b[0m \x1b[3mITAL\x1b[0m \x1b[4mUNDER\x1b[0m \x1b[7mREV\x1b[0m",
    b"\x1b[31mred\x1b[42mgreenbg\x1b[0m \x1b[38;5;82m256\x1b[0m \x1b[38;2;1;2;3mtrue\x1b[0m",
    b"\x1b[4:3mcurly\x1b[4:0moff \x1b[38:2::10:20:30mcolonRGB\x1b[0m",
    b"\x1b[58:2::1:2:3munderlinecolor\x1b[0m",
    b"\x1b[>4;2mXTMOD\x1b[>4;0m \x1b[>1ukittyA\x1b[<u \x1b[?1ukittyQ",
    "와이드 가나다 ABC 漢字\r\n".encode(),
    b"\x1b[5;10HX\x1b[A\x1b[A\x1b[2DY\x1b[1;1Htop",
    b"abcdefgh\x1b[1;2H\x1b[3X\x1b[1;5H\x1b[2@ins\x1b[1;5H\x1b[2P",
    b"\x1b[3;6r\x1b[6;1Hscroll\r\nregion\r\ntest\r\nlines\r\n",
    b"\x1b[?6h\x1b[1;1Horigin\x1b[?6l",
    b"\x1b7\x1b[5;5Hsaved\x1b8restored",
    b"line scroll\r\n" * 30,
    b"\x1b[?1049h\x1b[2J\x1b[Halt content here\x1b[3;1Hmore",
    b"\x1b[?1049lback to main",
    b"tab\there\tcols\x1b[1;1H\x1bH\tHTS",
    b"\x1b[2J\x1b[Habc\r\ndef\r\nghi\r\njkl\r\n\x1b[1;1H\x1b[2L\x1b[4;1H\x1b[1M",
    b"\x1b[2J\x1b[Hnormal\x1b[?5h reverse-screen \x1b[?5l back",
    b"\x1b[2J\x1b[H\x1b(0lqk\x0ex y\x0fmqj\x1b(B ascii",
    b"\x1b[2J\x1b[H" + b"".join(b"L%02d\r\n" % i for i in range(8))
    + b"\x1b[3;1H\x1b[2M\x1b[2;1H\x1b[3L\x1b[5;1H\x1b[2@ins\x1b[5;1H\x1b[2P",
    b"\x1b[2J\x1b[Hfirst\x1b[3:1;4:2:2Hsecond\x1b[1:7H|\x1b[2;1H",
    b"\x1b[3:1Jcleared?\x1b[1:2K tail\x1b[:3C>\x1b[2:9;3:1r\x1b[?25:1l after",
    b"\x1b[4;1H\x1b[1:1:1L\x1b[2:5@ins\x1b[1:9P\x1b[?25:0h end",
]

# gen_wire_fixture.py 와 같은 표본.
SYNTH = {
    "wide_at_right_edge": "가나다라마바사아자차카타파하" * 8,
    "wide_split_by_cr": "한글ABC\r漢字\r\n두번째 줄 가나다\r\n",
    "scroll_up_su": "".join(f"line{i}\r\n" for i in range(40)) + "\x1b[5S" + "after",
    "alt_screen": "main\r\n\x1b[?1049halt screen 내용\r\n\x1b[?1049lback",
    "combining_zero_width": "é̀x 조합문자 ​ zw\r\n",
    "emoji_and_box": "⏺ ✻ ⚠️ 🚀 │├─┤ 완료\r\n",
    "cursor_addressing": "\x1b[2J\x1b[H\x1b[5;10HX\x1b[A\x1b[2DY\x1b[1;1Htop",
    "long_wrap": ("가" * 60) + ("A" * 60) + "\r\n",
}

# 화면 메서드마다 겨눈 표본(20x6 에서 돈다).
AIMED = {
    "sgr_all": "\x1b[1;2;3;4;5;7;9mA\x1b[22mB\x1b[23;24;25;27;29mC\x1b[21mD\x1b[4:4mE\x1b[4:1mF"
               "\x1b[58;5;9;4mG\x1b[59mH\x1b[0;33;103mI\x1b[105mJ\x1b[95;44mK\x1b[39;49mL"
               "\x1b[38;5;300mM\x1b[38;5;16;48;5;231mN\x1b[38;5;255mO\x1b[38;2;300;1;2mP"
               "\x1b[38;2;1mQ\x1b[38mR\x1b[48;7;1mS\x1b[mT\x1b[6;8;26;53mU",
    "bce": "\x1b[44mAAAA\x1b[K\r\n\x1b[41;1;4mBB\x1b[2;4H\x1b[3X\x1b[J\x1b[7mrev\x1b[1K\x1b[0m\x1b[5;5Hq\x1b[45m\x1b[1J",
    "ed_only_written": "abc\r\n\r\nde\x1b[42m\x1b[2J\x1b[1;1Hx",
    "ich_dch_wide": "가나다라마바사\x1b[1;2H\x1b[@\x1b[1;5H\x1b[3P\x1b[2;1H가나다라마바사아자차\x1b[2;1H\x1b[@"
                    "\x1b[3;1Habcde가나\x1b[3;7H\x1b[P",
    "ich_past_edge": "ab\x1b[1;19H\x1b[50@Z\x1b[2;1Hxyz\x1b[2;2H\x1b[9999P\x1b[3;20Hw\x1b[@",
    "irm": "abcdef\x1b[1;3H\x1b[4hXY가\x1b[4lZ",
    "nowrap": "\x1b[?7labcdefghijklmnopqrstuvwxyz가나\x1b[?7h!!\r\n다음",
    "pending_wrap": "abcdefghijklmnopqrst\x1b[D|\x1b[1;20Hz\x1b[Cy\x1b[6n",
    "pending_wrap_bs": "abcdefghijklmnopqrst\bX\x1b[2;1H12345678901234567890\tT\x1b[KU",
    "regions": "\x1b[2;4r\x1b[4;1Ha\nb\nc\nd\x1b[2;1H\x1bM\x1bMtop\x1b[3S\x1b[2T\x1b[1;1H\x1bMup\x1b[6;1Hbottom\nx\x1b[r"
               "\x1b[3;3r\x1b[0;0r\x1b[5r\x1b[;3r",
    "origin": "\x1b[2;5r\x1b[?6h\x1b[1;1HA\x1b[9;9HB\x1b[3dC\x1b[6n\x1b[?6lD\x1b[6n",
    "il_dl": "1\r\n2\r\n3\r\n4\r\n5\r\n6\x1b[2;5r\x1b[3;4H\x1b[2Lin\x1b[M\x1b[1;1H\x1b[Lout\x1b[5;1H\x1b[99Mq\x1b[2;1H\x1b[99L",
    "tabs": "\ta\tb\tc\x1b[3g\r\tq\r\x1b[5C\x1bH\r\tz\x1b[g\r\ty",
    "save_restore": "\x1b[31;1m\x1b[3;4H\x1b7\x1b[?7l\x1b[?6h\x1b[0m\x1b[1;1H\x1b7\x1b8a\x1b8b\x1b8c",
    "ris": "abc\x1b[31m\x1b7\x1b[2;4r\x1b[?5h\x1bcdef\x1b8g",
    "decscnm": "ab\x1b[?5hcd\x1b[Kef\x1b[0mgh\r\n\x1b[31mij\x1b[2;8Hq\x1b[@\x1b[5lz\x1b[160lw",
    "decscnm_history": "\x1b[?5h" + "".join(f"r{i}\x1b[{i % 7 + 3}Cx\r\n" for i in range(9)) + "\x1b[?5l",
    "decaln": "\x1b[31mab\x1b#8\x1b[2;2Hz\x1b[?5h\x1b#8",
    "deccolm": "ab\x1b[?3hwide\x1b[2;130Hzz\x1b[?3lback",
    "lnm": "ab\x1b[20hcd\nef\x1b[20lgh\nij\x0bkl\x0cmn",
    "nel_ind": "ab\x1bEcd\x1bDef\x1b[6;3H\x1bDgh\x1bEij",
    "cursor_moves": "\x1b[3;5H\x1b[AU\x1b[2BD\x1b[9CR\x1b[99DL\x1b[EE\x1b[FF\x1b[7GG\x1b[2dV\x1b[99;99HZ\x1b[3aq\x1b[2ew\x1b[5;5fx",
    "charset_vt100": "\x1b%@\x0elqkx`~_+,-.0\x0flqk\x1b%Gq",
    "c1": "a\u009b31mb\u009d0;title\u009cc\x1b]2;t2\x07\x1b]1;ic\x07",
    "links": "\x1b]8;;https://a.example/x\x1b\\link\x1b[31mred\x1b[0mstill\x1b]8;id=1;http://b/\x07b\x1b[K\x1b]8;;\x07plain가"
             "\x1b]8;;https://a.example/x\x07가나\x1b]8;;not a url\x07q",
    "combining": "e\u0301a\u0300\u0301\u200bx\r\n\u0301y\x1b[2;1H\u0301\r\n가\u0301\u1100\u1161\u11a8 \u1161\ud7b0",
    "combining_prev_row": "12345678901234567890\r\n\u0301q\x1b[1;1H\u0301\x1b[3;1H가\x1b[3;1H\u0301",
    "emoji": "👨\u200d👩\u200d👧 👍🏽 🇰🇷🇯🇵🇺 ❤\ufe0f| ☀\ufe0f\ufe0f \u2764",
    "emoji_edge": "123456789012345678❤\ufe0f\r\n1234567890123456789❤\ufe0f|\r\n123456789012345678👨\u200d👩x\r\n1234567890123456789👍🏽",
    "vs16_over_wide": "❤가\x1b[1;2H\ufe0f\x1b[2;1H❤나\x1b[2;2H\ufe0fz",
    "zwj_alone": "\u200d👩a\u200d👩b\u200dc",
    "wide_break": "가나다라\x1b[1;2Hx\x1b[1;5Hy\x1b[2;1H가나\x1b[2;2H라\x1b[3;1H가나\x1b[3;2H\x1b[K\x1b[4;1H가나다\x1b[4;4H\x1b[1K",
    "box_blocks": "─│█▓░▲●…“”\x1b[1;30m■",
    "controls": "a\x00b\x7fc\x01d\x1b*Be\x1b=f\x1b[5\x08;6Hg\u0085h\u00adi\u2028j",
    "ed3": "".join(f"l{i}\r\n" for i in range(12)) + "\x1b[3J\x1b[Hq\x1b[3J",
    "ed_home": "abc\r\ndef\x1b[H\x1b[J\x1b[2;2Hq\x1b[J\x1b[?2J\x1b[?K\x1b[?1;2K\x1b[9J\x1b[9K",
    "reports": "\x1b[c\x1b[0c\x1b[?1c\x1b[1c\x1b[>c\x1b[5n\x1b[6n\x1b[?6n\x1b[7n\x1b[3;5H\x1b[6n\x1b[14t\x1b[16t\x1b[?u\x1b[?4m\x1b[?5m",
    "kbd": "\x1b[>1u\x1b[>31u\x1b[?u\x1b[<u\x1b[?u\x1b[=5;2u\x1b[?u\x1b[=1;3u\x1b[?u\x1b[=9u\x1b[=3;7u\x1b[<9u\x1b[<u\x1b[=2;2u\x1b[?u"
           "\x1b[?1049h\x1b[>5u\x1b[>4;2m\x1b[?4m\x1b[?u\x1b[?1049l\x1b[?u\x1b[>4;1m\x1b[>4m\x1b[?4m\x1b[>4;7m",
    "kbd_ris": "\x1b[>1u\x1b[>4;2m\x1b[?1049h\x1b[>5u\x1bc\x1b[?u",
    "osc": "\x1b]133;A\x07$ \x1b]133;B\x07ls\r\n\x1b]133;C\x07out\r\n\x1b]7;file:///x\x1b\\\x1b]52;c;aGk=\x07\x1b]52;c;?\x07\x1b]52;c;\x07"
           "\x1b]9;hello\x07\x1b]9;4;1;50\x07\x1b]9;12\x07\x1b]9;12x\x07\x1b]777;notify;T;a;b\x07\x1b]777;notify\x07\x1b]777;x;y\x07\x07\x07"
           "\x1b]777;notify;\u0001a\u0085;\x07\x1b]1337;q\x07",
    "alt_modes": "main\x1b[?1049h\x1b[2;2Halt\x1b[3J\x1b[?1049hagain\n\n\n\n\n\n\nz\x1b[?47l+\x1b[?1047hq\x1b[?1049;25h\x1b[?1049;25lw",
    "claude_bar": "\x1b[38;2;80;80;80;48;2;55;55;55m› hello\x1b[39;49m\r\n\x1b[38;2;80;80;80;48;2;70;70;70m›\x1b[39;49m\r\n"
                  "\x1b[38;2;175;175;175;48;2;240;240;240mbar\x1b[7mrev\x1b[0m",
    "gap_fill": "\x1b[48;2;70;70;70mab\x1b[49m    \x1b[48;2;70;70;70mcd\x1b[49m \x1b[44me\x1b[49;7m \x1b[27;44mf\x1b[49;4m \x1b[24;44mg",
}

TEXTS = [
    "a", "Zq", "hello world", "0123456789abcdefghijklmnop", " ", "   ", "가", "한글 텍스트", "漢字かなカナ",
    "─", "│┌┐█▒", "…", "·", "é", "e\u0301", "\u0301", "\u200d", "\ufe0f", "❤", "❤\ufe0f", "👍", "🏽", "👍🏽",
    "👨\u200d👩\u200d👧", "🇰", "🇰🇷", "\u1100\u1161\u11a8", "\u1161", "ㅎㅏ", "\u200b", "\u00ad", "①Ω±", "ﾊﾝｶｸ", "Ａ", "\u3000",
    "\u2028", "⏺ ✻", "\t", "~`!@#$%^&*()",
]


def fuzz_bytes(rng, cols, rows):
    """무작위 조작 한 묶음(바이트). 화면 밖 값과 이상한 조합을 일부러 섞는다."""
    def n(hi):
        return rng.choice([0, 1, 1, 2, 3, rng.randint(0, hi), hi, hi + 1, 9999 if rng.random() < .1 else 2])

    out = []
    for _ in range(rng.randint(3, 25)):
        k = rng.random()
        if k < .34:
            out.append("".join(rng.choice(TEXTS) for _ in range(rng.randint(1, 4))))
        elif k < .42:
            out.append(rng.choice(["\r\n", "\n", "\r", "\r\n\r\n", "\x1bD", "\x1bE", "\x1bM", "\b", "\t", "\n" * rows]))
        elif k < .56:
            out.append("\x1b[%d;%dH" % (n(rows), n(cols)))
        elif k < .72:
            codes = []
            for _ in range(rng.randint(0, 4)):
                codes.append(rng.choice([
                    str(rng.choice([0, 0, 1, 2, 3, 4, 5, 7, 9, 21, 22, 23, 24, 25, 27, 29, 39, 49, 59])),
                    str(rng.choice([30, 40, 90, 100]) + rng.randint(0, 7)),
                    "%d;5;%d" % (rng.choice([38, 48, 58]), rng.randint(0, 260)),
                    "%d;2;%d;%d;%d" % (rng.choice([38, 48, 58]), rng.choice([70, 80, 300]), 70, 70),
                    "4:%d" % rng.randint(0, 6),
                ]))
            out.append("\x1b[%sm" % ";".join(codes))
        elif k < .88:
            fin = rng.choice("@PXLMKJSTABCDEFGdgr")
            if fin == "r":
                out.append(rng.choice(["\x1b[r", "\x1b[%d;%dr" % (n(rows), n(rows)), "\x1b[%dr" % n(rows)]))
            elif fin in "JK":
                out.append("\x1b[%d%s" % (rng.choice([0, 0, 1, 2, 3, 4]) if fin == "J" else rng.randint(0, 3), fin))
            elif fin == "g":
                out.append(rng.choice(["\x1b[g", "\x1b[3g", "\x1bH"]))
            else:
                out.append("\x1b[%d%s" % (n(max(cols, rows)), fin))
        elif k < .95:
            m = rng.choice(["4", "20", "?5", "?6", "?7", "?25", "?6;7", "?2004", "?1002;1006", "?1004", "?2026", "?80"])
            out.append("\x1b[%s%s" % (m, rng.choice("hl")))
        else:
            out.append(rng.choice([
                "\x1b7", "\x1b8", "\x1b8", "\x1b#8", "\x1b[?1049h", "\x1b[?1049l", "\x1b[?1049l", "\x1bc",
                "\x1b[6n", "\x1b[c", "\x1b]8;;http://x/\x07", "\x1b]8;;http://y/\x07", "\x1b]8;;\x07",
                "\x1b]133;A\x07", "\x1b[?3h", "\x1b[?3l", "\x07", "\x1b[>5u", "\x1b[<u", "\x1b]2;t\x07",
            ]))
    return "".join(out).encode()


# ── 정본 운전 ───────────────────────────────────────────────────────────────

#: 덤프에 글로 싣는 스크롤백 끝 줄 수(나머지는 해시로만 견준다). 갈린 행을 찾을 때 `--tail` 로 늘린다.
TAIL = 8


class NoAnswer(Exception):
    """정본의 답이 견줄 것이 못 되는 표본(`build_cases` 의 fuzz 절)."""


def check_inside(screen, rows):
    """화면 폭 밖에 칸을 든 행이 있으면 그 표본을 버린다."""
    if any(x >= screen.columns for row in rows for x in row):
        raise NoAnswer


def watch(nativescreen, model):
    """«의도한 차이»가 생기는 자리를 지켜본다 — 돌려주는 목록의 첫 칸이 화면 전환 횟수다."""
    main, base = nativescreen.NativeScrollbackScreen, nativescreen._NativeBase
    collect, resize = main._collect, base.resize
    enter = model.Pane._enter_alt
    switches = [0]

    def _collect(self, row, *a, **k):
        if row is not None:
            check_inside(self, [row])
        return collect(self, row, *a, **k)

    def _resize(self, *a, **k):
        check_inside(self, self.buffer.values())
        return resize(self, *a, **k)

    def _enter_alt(self):
        switches[0] += 1
        return enter(self)

    main._collect, base.resize, model.Pane._enter_alt = _collect, _resize, _enter_alt
    return switches


class Clock:
    def __init__(self):
        self.t = 1.0

    def monotonic(self):
        return self.t

    def __getattr__(self, name):
        import time
        return getattr(time, name)


class FakePty:
    forwards_queries = False

    def __init__(self, sink):
        self.sink = sink

    def write(self, data):
        self.sink.append(bytes(data))

    def set_winsize(self, *_a):
        pass


class Features:
    """`_featurecalls()` 자리 — 패널이 기능에 알리는 일을 차례대로 적는다."""

    def __init__(self):
        self.events = []

    def pane_init(self, _p):
        pass

    pane_reset = pane_init

    def pane_serialize(self, _p):
        return {}

    def pane_restore(self, _p, _d):
        pass

    def pane_scrollback_dropped(self, _p, n):
        self.events.append(["dropped", n])

    def pane_erased(self, _p, history=False):
        self.events.append(["erased", history])


#: 화면에 속하는 상태 칸(나머지는 서버 몫).
STATE_KEYS = ("cols", "rows", "mouse_modes", "mouse_sgr", "kbd_main", "kbd_alt", "mok", "history",
              "viewport", "cursor", "bracketed", "alt_active", "alt_viewport", "alt_cursor")


class Driver:
    def __init__(self, mods, cols, rows, **opts):
        self.m = mods
        self.opts = opts
        self.steps = []
        self.clock = mods.clock
        self.clock.t = 1.0
        self.pane = self.make(cols, rows)
        self.case = {"cols": cols, "rows": rows, "opts": opts, "steps": self.steps}

    def make(self, cols, rows):
        m = self.m
        m.model.REPLY_TO_CHILD = not self.opts.get("windows", False)
        m.cellwidth.set_ambiguous_wide(bool(self.opts.get("wide", False)))
        # 정본의 전환은 `char_cells` 만 비운다 — 앞 표본의 폭이 남은 군집 값을 여기서 비운다.
        m.cellwidth.cluster_cells.cache_clear()
        self.feat = Features()
        m.model._featurecalls = lambda: self.feat
        p = m.model.Pane(-1, -1, cols, rows, history_limit=self.opts.get("history"))
        p._prewrap_heuristic = bool(self.opts.get("prewrap", False))
        self.replies = []
        p.pty = FakePty(self.replies)
        p.pty.forwards_queries = bool(self.opts.get("forwards", False))
        p.pty.reflows_on_resize = bool(self.opts.get("reflows", False))
        p.gfx_display_ok = lambda: bool(self.opts.get("display", False))
        px = self.opts.get("cell_px")
        p.cell_px = tuple(px) if px else None

        def osc(pane, code, param):
            c = pane.screen.cursor
            self.feat.events.append(["osc", code, param, pane._history_len(), c.x, c.y, pane.alt_active])
        p.osc_handler = osc
        return p

    # 서버가 조각마다 하는 일(serverpty `_on_pane_data` · `_ingest_slice`)의 화면 몫.
    def feed(self, data):
        p, sp = self.pane, self.m.serverpty
        for q, r, carry in ((sp.NEST_QUERY, sp.NEST_REPLY, "_nestq_carry"),
                            (sp.SYNC_QUERY, sp.SYNC_REPLY, "_syncq_carry")):
            old = getattr(p, carry)
            if sp._has_query(data, old, q):
                self.replies.append(r)
            setattr(p, carry, (old + data)[-(len(q) - 1):])
        up, self.m.switches[0] = p.scroll > 0 and not p.alt_active, 0
        p.feed(data)
        check_inside(p.screen, p.screen.buffer.values())
        if up and self.m.switches[0]:
            raise NoAnswer
        if b"\x1b[?2004h" in data:
            p.bracketed = True
        if b"\x1b[?2004l" in data:
            p.bracketed = False
        p.update_sync_output(data)
        p.update_mouse_modes(data)
        p._focus_armed = False
        self.steps.append(["feed", base64.b64encode(data).decode()])

    def resize(self, cols, rows):
        self.pane.resize(cols, rows)
        self.steps.append(["resize", cols, rows])

    def tick(self, secs):
        self.clock.t += secs
        self.steps.append(["clock", secs])

    def scroll(self, delta):
        self.pane.scroll_by(delta)
        self.steps.append(["scroll", delta])

    def scroll_to(self, where):
        self.pane.scroll_to(where)
        self.steps.append(["scroll_to", where])

    def render(self):
        self.pane.render(True)
        self.steps.append(["render"])

    def search(self, q, direction, rows=None):
        sess = types.SimpleNamespace(active_window=types.SimpleNamespace(active_pane=self.pane))
        srv = types.SimpleNamespace(_fold_search_hit=lambda *_a: None)
        for _ in self.m.server.Server._pane_search_steps(srv, sess, q, direction, rows=rows, client=None):
            pass
        self.steps.append(["search", q, direction, list(rows) if rows else None])

    def extract(self, *a):
        self.steps.append(["extract", *a, self.pane.extract_range(*a)])

    def preview(self, w, h):
        self.steps.append(["preview", w, h, self.pane.preview_rows(w, h)])

    def export(self):
        d = self.pane.export_state()
        self.state = d
        self.steps.append(["export", {k: d[k] for k in STATE_KEYS if k in d}])

    def reimport(self):
        self.pane = self.make(self.state["cols"], self.state["rows"])
        self.pane.import_state(json.loads(json.dumps(self.state)))
        self.replies.clear()
        self.feat.events.clear()
        self.pane.take_alerts()
        self.pane.take_clipboard()
        self.pane._bell = False
        self.steps.append(["import"])

    # ── 덤프 ──
    def dump(self):
        p, scr = self.pane, self.pane.screen
        table = {}

        def style(ch):
            flags = "".join(c for c, on in zip("biusrkd", (
                ch.bold, ch.italics, ch.underscore, ch.strikethrough, ch.reverse, ch.blink, ch.dim)) if on)
            key = "%s|%s|%s|%d|%s|%s" % (ch.fg, ch.bg, flags, ch.ul_kind, ch.ul_color, ch.link or "")
            return table.setdefault(key, len(table))

        def text(ch):
            d = ch.data
            return "\x00" if d == "" else d if len(d) == 1 else "\x01" + d + "\x01"

        def encode(line, n, written):
            out, prev = [int(bool(getattr(line, "wrapped", False)))], None
            for x in range(n):
                if written(x):
                    ch = line[x]
                    t, s = text(ch), style(ch)
                else:
                    t, s = "\x02", -1
                if s == prev:
                    out[-1][0] += t
                else:
                    out.append([t, s])
                    prev = s
            return out

        dirty = sorted(y for y in scr.dirty if 0 <= y < scr.lines)
        grid = []
        for y in range(scr.lines):
            line = scr.buffer.get(y)
            if line is None:
                grid.append([0])
                continue
            have = {x for x in list(line) if x < scr.columns}
            n = max(have, default=-1) + 1
            grid.append(encode(line, n, have.__contains__))
        top = p._main.history.top
        tail_from = max(0, len(top) - TAIL)
        tail, sha = [], hashlib.sha256()
        for i, row in enumerate(top):
            cells = [row[x] for x in range(len(row))]
            line = "%d" % bool(row.wrapped) + "".join(
                "\x1f%s\x1e%s" % (text(c), "%s|%s|%d%d%d%d%d%d%d|%d|%s|%s" % (
                    c.fg, c.bg, c.bold, c.italics, c.underscore, c.strikethrough, c.reverse, c.blink,
                    c.dim, c.ul_kind, c.ul_color, c.link or "")) for c in cells)
            sha.update(line.encode() + b"\n")
            if i >= tail_from:
                tail.append(encode(row, len(row), lambda _x: True))
        cur = scr.cursor
        pen = style(cur.attrs)
        shift = scr.dirty_shift
        rows, cursor = p.render(True)
        d = {
            "wire": rows, "cursor": cursor, "wrap": p._last_wrap, "top": p._last_top,
            "dirty": dirty, "grid": grid, "st": list(table),
            "scr": {
                "columns": scr.columns, "lines": scr.lines, "x": cur.x, "y": cur.y,
                "hidden": bool(cur.hidden), "pen": pen,
                "margins": list(scr.margins) if scr.margins else None,
                "modes": [m in scr.mode for m in (20, 4, 6 << 5, 7 << 5, 5 << 5, 80 << 5)],
                "title": scr.title, "icon": scr.icon_name, "scrolled": scr.scrolled,
                "shift": shift, "tabs": sorted(scr.tabstops),
            },
            "hist": {"len": len(top), "dropped": top.dropped, "sha": sha.hexdigest(), "tail": tail},
            "pane": {
                "alt": p.alt_active, "scroll": p.scroll, "kbd_main": p.kbd_main, "kbd_alt": p.kbd_alt,
                "kbd_flags": p.kbd_flags, "mok": p.mok, "mouse": p.mouse_track, "mouse_sgr": p.mouse_sgr,
                "focus": p.focus_track, "bracketed": p.bracketed, "sync": p.sync_output,
                "holding": p.sync_holding(self.clock.t), "match": p._match_abs,
            },
            "replies": base64.b64encode(b"".join(self.replies)).decode(),
            "events": list(self.feat.events),
            "clipboard": p.take_clipboard(),
            "alerts": [list(a) for a in p.take_alerts()],
            "bell": p._bell,
        }
        p._bell = False
        self.replies.clear()
        self.feat.events.clear()
        self.steps.append(["dump", json.loads(json.dumps(d))])


def build_cases(mods, root, fuzz, seed):
    cases = []

    def case(name, cols, rows, **opts):
        d = Driver(mods, cols, rows, **opts)
        d.case["name"] = name
        cases.append(d.case)
        return d

    for cols, rows in ((40, 12), (80, 24), (24, 8)):
        d = case(f"corpus@{cols}x{rows}", cols, rows)
        for chunk in CORPUS:
            d.feed(chunk)
        d.dump()
        d.export()
        d.reimport()
        d.dump()
    d = case("corpus_steps@40x12", 40, 12, prewrap=True)
    for chunk in CORPUS:            # 단계마다 덤프 — 행 캐시와 dirty 를 매번 견준다
        d.feed(chunk)
        d.dump()
    d = case("corpus_bytes@24x8", 24, 8)
    blob = b"".join(CORPUS)
    for i in range(0, len(blob), 7):
        d.feed(blob[i:i + 7])
    d.dump()

    items = [(f"synth_{k}", v.encode()) for k, v in sorted(SYNTH.items())]
    fixtures = os.path.join(root, "tests", "fixtures", "claude")
    for name in sorted(os.listdir(fixtures)):
        if name.endswith((".txt", ".ansi")):
            with open(os.path.join(fixtures, name), "rb") as fp:
                items.append((f"claude_{name}", fp.read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")))
    for name, data in items:
        for cols, rows, prewrap in ((80, 24, True), (40, 10, False)):
            d = case(f"{name}@{cols}x{rows}", cols, rows, prewrap=prewrap)
            d.feed(data)
            d.dump()

    for name, text in sorted(AIMED.items()):
        d = case(f"aimed_{name}", 20, 6)
        d.feed(text.encode())
        d.dump()
        d.export()
        d.reimport()
        d.dump()
        d = case(f"aimed_{name}_wide", 9, 4, wide=True, windows=True, prewrap=True,
                 forwards=name == "origin", display=True, cell_px=[9, 18])
        d.feed(text.encode())
        d.dump()
    d = case("reports_px", 20, 6, display=True, cell_px=[9, 18])
    d.feed(AIMED["reports"].encode())
    d.dump()

    # 크기 바꾸기 — 가드 창 안팎, 커서가 넘칠 때, 옛 폭의 스크롤백.
    blob = "\x1b[2J\x1b[H".encode() + b"".join(
        ("line %02d wide 가나다 漢字 ABCDEFGH\r\n" % i).encode() for i in range(20)) + b"\x1b[1mBOLD\x1b[0m tail"
    after = "\r\nafter-resize 추가 X 가나다라마바사아자차카타파하 abcdefghijklmnopqrstuvwxyz\r\n".encode()
    for cols, rows in ((60, 10), (100, 30), (20, 6), (13, 24), (80, 5), (1, 1)):
        for wait in (0.1, 0.5):
            d = case(f"resize_{cols}x{rows}_{wait}", 80, 24)
            d.feed(blob)
            d.render()
            d.resize(cols, rows)
            d.dump()
            d.tick(wait)
            d.feed(after)
            d.dump()
            d.resize(50, 12)
            d.feed(after)
            d.dump()
    # 다시 칠하지 않는 호스트의 리플로(pytmux-1069) — 실 OpenConsole 1.24 의 차례(alienware
    # 2026-12-25): 접힌 프롬프트를 넓혔다 줄였다 · 넓은 글자의 경계 · 넘쳐 스크롤백으로 · 글 뒤
    # 빈 자리의 커서 · 배경색 끝 빈칸 · 다시 그린 줄의 낡은 표식 · 높이와 함께 · 대체 화면 중.
    # 같은 입력을 «넘기지 않는 호스트»(forwards=False)로도 한 번 — 종전처럼 자르는 대조군이다.
    prompt = "user@HOST C:\\Users\\user\\work\\tree>"
    session = ("Microsoft Windows [Version 10.0.26300.9974]\r\n(c) Microsoft Corporation."
               " All rights reserved.\r\n\r\n" + prompt + "echo " + "A" * 50 + "\r\n" + "A" * 50
               + "\r\n\r\n" + prompt + "echo BBBBBBBBBB").encode()
    wide = ("가나다라마바사아자차카타파하 漢字 ABC 가나다라마바\r\n"
            "x가나다라마바사아자차카타파하거너더러머버서어\r\n> ").encode()
    flood = b"".join((("%02d " % i) + "0123456789" * 3 + "\r\n").encode() for i in range(7)) + b"$ "
    restyled = ("\x1b[44m" + "W" * 30 + "\x1b[K\x1b[0m\r\nshort\x1b[42m\x1b[K\x1b[0m\r\n"
                "\x1b[1;1Hredrawn\x1b[K\r\n\x1b[4;1H$ \x1b[4;12H").encode()
    for forwards in (True, False):
        tag = "" if forwards else "_plain"
        d = case(f"reflow_prompt{tag}", 28, 20, forwards=forwards)
        d.feed(session)
        d.dump()
        for cols, text in ((118, b"X"), (28, b"Y"), (60, b"\r\n"), (17, b"echo Z\r\n")):
            d.resize(cols, 20)
            d.dump()
            d.feed(text)
            d.dump()
        d = case(f"reflow_wide{tag}", 15, 10, forwards=forwards)
        d.feed(wide)
        d.dump()
        for cols in (9, 20, 7, 2, 1, 31):
            d.resize(cols, 10)
            d.dump()
        d = case(f"reflow_overflow{tag}", 40, 8, forwards=forwards)
        d.feed(flood)
        d.dump()
        for cols, rows in ((10, 8), (40, 8), (12, 5), (33, 11)):
            d.resize(cols, rows)
            d.dump()
        d.feed(b"after\r\n")
        d.dump()
        d = case(f"reflow_restyled{tag}", 20, 6, forwards=forwards)
        d.feed(restyled)
        d.dump()
        for cols in (8, 30, 5, 20):
            d.resize(cols, 6)
            d.dump()
        # 높이(pytmux-1071): 커서 아래에 글이 있다 · 접힌 줄 · 커서 행이 맨 윗줄이 되는 자리 · 넓은 글자.
        d = case(f"reflow_height{tag}", 30, 16, history=50, forwards=forwards)
        d.feed(b"".join(("%02d " % i + "h" * 12 + "\r\n").encode() for i in range(14))
               + "가나다라마바사아자차카타파하 끝".encode() + b"\r\n" + b"\x1b[6;4H")
        d.dump()
        for cols, rows in ((30, 10), (13, 7), (30, 16), (9, 4), (40, 3), (30, 12)):
            d.resize(cols, rows)
            d.dump()
        d.feed(b"\x1b[Kafter")
        d.dump()
        d = case(f"reflow_alt{tag}", 30, 6, forwards=forwards)
        d.feed(("main " + "M" * 40 + "\x1b[?1049h\x1b[H" + "alt " + "Q" * 20).encode())
        d.dump()
        d.resize(12, 6)
        d.dump()
        d.feed(b"\x1b[?1049l")
        d.dump()
        d.resize(30, 6)
        d.dump()
    # 줄잇기 어림은 진짜 접힘 표식을 받은 패널에서 꺼진다(pytmux-1073). 처음엔 표식이 없어 폭을 꽉 채운
    # 하드 줄을 잇고 · 넘치는 줄(진짜 표식)을 받은 뒤로는 같은 모양의 줄을 더는 안 잇는다 · 표식이 든
    # 줄이 화면에서 사라져도 꺼진 채다.
    d = case("prewrap_latch", 20, 8, history=20, prewrap=True)
    d.feed(b"A" * 20 + b"\r\nBnext\r\n")
    d.dump()
    d.feed(b"L" * 30 + b"\r\n" + b"C" * 20 + b"\r\nDnext\r\n")
    d.dump()
    d.feed(b"\x1b[2J\x1b[3J\x1b[H" + b"E" * 20 + b"\r\nFnext\r\n")
    d.dump()
    # 시스템 conhost(질의를 안 넘기지만 제 버퍼를 다시 접는 호스트 · pytmux-1075): 크기마다 보이는 행을
    # 논리 줄 전체 + `ESC[K` + CRLF 로 다시 칠하고 접기를 우리 autowrap 에 맡긴다(alienware 캡처의 꼴).
    # 가드를 걸면 그 넘침이 잘린다 — `reflows=False` 판이 그 대조군이다.
    longs = [("long %02d " % i) + "y" * 40 for i in range(6)]
    for reflows in (True, False):
        d = case("reflow_conhost" + ("" if reflows else "_plain"), 50, 10, reflows=reflows)
        d.feed(("\r\n".join(longs) + "\r\n$ ").encode())
        d.dump()
        for cols, rows in ((30, 10), (20, 8), (50, 10)):
            d.resize(cols, rows)
            d.feed(("\x1b[?25l\x1b[H" + "".join(l + "\x1b[K\r\n" for l in longs[-3:])
                    + "$ \x1b[K" + "\x1b[?25h").encode())
            d.dump()
    d = case("resize_before_output", 80, 24)
    d.resize(20, 24)
    d.feed(after)
    d.dump()
    d = case("resize_alt", 40, 10)
    d.feed(blob + b"\x1b[?1049h" + blob)
    d.resize(31, 7)
    d.tick(1)
    d.feed(b"\x1b[?1049l" + after)
    d.dump()

    # 스크롤백: 보기 고정 · 상한 밀림 · 추출 · 검색 · 미리보기.
    d = case("scrollback", 24, 6, history=100, prewrap=True)
    line = "row %03d 가나다 needle\x1b[3%dm Ünï tail wrapping past the edge\x1b[0m\r\n"
    d.feed(b"".join((line % (i, i % 8)).encode() for i in range(30)))
    d.scroll(9)
    d.dump()
    d.feed(b"".join((line % (i, i % 8)).encode() for i in range(30, 34)))
    d.dump()
    for a in ((0, 0, 5, 23), (50, 3, 53, 9), (95, 4, 90, 7), (-5, -1, 999, 999), (92, 9, 92, 10)):
        d.extract(*a)
    d.search("NEEDLE", "up")
    d.dump()
    d.search("", "up")
    d.search("", "up")
    d.search("", "down")
    d.dump()
    d.search("ünï", "down", (10, 20))
    d.dump()
    d.search("", "down")
    d.search("없는 말", "up")
    d.dump()
    d.search("가나", "up", (3, 30))
    d.feed(b"".join((line % (i, i % 8)).encode() for i in range(34, 60)))
    d.dump()
    d.feed(b"".join((line % (i, i % 8)).encode() for i in range(60, 95)))
    d.dump()
    d.scroll_to("top")
    d.dump()
    d.scroll_to("live")
    d.dump()
    for w, h in ((10, 3), (12, 6), (11, 6), (500, 500), (0, 2)):
        d.preview(w, h)
    d.export()
    d.reimport()
    d.dump()
    d.feed(b"\x1b[3J")
    d.dump()

    # 원시 바이트 추적 — 조각 경계.
    d = case("mode_tracking", 20, 4)
    for chunk in (b"\x1b[?1000;1002;10", b"06h\x1b[?100", b"4hx", b"\x1b[?2004", b"h", b"\x1b[?2004h",
                  b"\x1b[?20", b"26h", b"mid", b"\x1b[?2026l\x1b[?2026h", b"\x1b[?1000;1002;1003;1006l",
                  b"\x1b[?1003h", b"\x1b[>0", b"q\x1b[?2026", b"$p\x1b[?2026$p", b"\x1b[?2026l\x1b[?1004l"):
        d.feed(chunk)
        d.tick(0.9)
        d.dump()
    d.feed(b"\x1b[?2026h")
    for _ in range(4):
        d.tick(0.8)
        d.feed(b".")
        d.dump()

    # Rust 가 일부러 다르게 하는 셋은 견줄 답이 없으므로 그 표본을 버리고 다음 씨앗을 쓴다:
    # ① 원점 모드인데 여백이 없을 때의 VPA·CPR — 정본은 단언에서 죽는다(Rust 는 위 여백 0 으로 본다)
    # ② 폭을 줄여 커서가 화면 밖에 남은 채 찍은 글자 — 정본의 행 dict 는 그 칸을 화면 밖에 간직한다
    #    (Rust 는 버린다)
    # ③ 위로 올려 보던 중 한 조각 안에서 대체 화면에 들어갔다 나온 출력 — 정본은 라이브로 되돌린 뒤
    #    밀려난 줄 수를 또 더해 보기가 라이브에서 떨어진다(Rust 는 라이브에 둔다)
    i, want = -1, len(cases) + fuzz
    while len(cases) < want:
        i += 1
        rng = random.Random(seed * 100003 + i)
        try:
            fuzz_case(case, rng, seed, i)
        except (AssertionError, NoAnswer):
            cases.pop()
    return cases


def fuzz_case(case, rng, seed, i):
    cols, rows = rng.choice([(20, 6), (13, 5), (9, 4), (40, 10), (2, 3), (1, 2), (3, 1)])
    d = case(f"fuzz_{seed}_{i}", cols, rows, prewrap=rng.random() < .5, wide=rng.random() < .3,
             windows=rng.random() < .3)
    for _ in range(rng.randint(2, 4)):
        for _ in range(rng.randint(1, 3)):
            d.feed(fuzz_bytes(rng, cols, rows))
            k = rng.random()
            if k < .3:
                d.render()
            elif k < .45:
                cols, rows = rng.randint(1, 30), rng.randint(1, 9)
                d.resize(cols, rows)
            elif k < .55:
                d.tick(rng.choice([.1, .5, 2]))
            elif k < .65:
                d.scroll(rng.randint(-5, 9))
        d.dump()
    if rng.random() < .3:
        d.export()
        d.reimport()
        d.dump()


def write_workloads(root, out, nbytes):
    """벤치 입력(`scripts/poc/perf_workloads.py`)을 파일로 떠 둔다."""
    sys.path.insert(0, os.path.join(root, "scripts", "poc"))
    import perf_workloads
    os.makedirs(out, exist_ok=True)
    for name in ("plain", "color-ansi16", "color-256", "color-truecolor", "color-dense", "wide",
                 "claude_busy"):
        data = perf_workloads.generate(name, nbytes)
        with open(os.path.join(out, name + ".bin"), "wb") as fp:
            fp.write(data)
        print(f"{name}: {len(data)} 바이트")


def main():
    global TAIL
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pytmux", default="..", help="pytmux 저장소 경로")
    ap.add_argument("--out", default=os.path.join("crates", "vt", "tests", "fixtures", "vt_screen.json"))
    ap.add_argument("--fuzz", type=int, default=40, help="무작위 표본 수")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workloads", help="벤치 입력을 이 폴더에 만들고 끝낸다")
    ap.add_argument("--workload-bytes", type=int, default=4 << 20)
    ap.add_argument("--tail", type=int, default=TAIL, help="글로 싣는 스크롤백 끝 줄 수")
    args = ap.parse_args()
    TAIL = args.tail

    root = os.path.abspath(args.pytmux)
    sys.path.insert(0, root)
    if args.workloads:
        return write_workloads(root, args.workloads, args.workload_bytes)

    from pytmuxlib import cellwidth, model, nativescreen, server, serverpty
    clock = Clock()
    nativescreen.time = model.time = clock
    mods = types.SimpleNamespace(cellwidth=cellwidth, model=model, server=server, serverpty=serverpty,
                                 clock=clock, switches=watch(nativescreen, model))
    cases = build_cases(mods, root, args.fuzz, args.seed)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        fp.write('{"cases":[\n')
        fp.write(",\n".join(json.dumps(c, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                            for c in cases))
        fp.write("\n]}\n")
    dumps = sum(s[0] == "dump" for c in cases for s in c["steps"])
    print(f"{len(cases)} 표본 · 덤프 {dumps} → {args.out} ({os.path.getsize(args.out) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()

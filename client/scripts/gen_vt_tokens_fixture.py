#!/usr/bin/env python3
"""서버 `vt` 크레이트의 대조 픽스처 — 토크나이저 호출 열과 글자 폭.

정본 `VTTokenizer` 에 **기록용 화면 대역**을 물려 「입력 바이트 → 불린 핸들러와 인자」를 뽑는다.
대역의 메서드는 `NativeScreen` 의 시그니처를 그대로 가진다 — 정본은 인자가 안 맞으면 `TypeError`
를 삼키고 시퀀스를 버리므로, 시그니처가 다르면 정본과 다른 것을 재게 된다.

# `crates/vt/tests/fixtures/vt_tokens.json`

    {"cases": [{"name", "data", "at", "calls", "same", "diff"}]}

  · `data` — 입력. 바이트를 latin-1 글자로 적은 조각의 목록이고 `[글, n]` 은 n 번 되풀이다.
  · `at` — 잘라 먹이는 자리(없으면 통째로). `calls` 는 그렇게 먹였을 때의 호출 열 **그대로**.
  · `same` — 이 폭으로 잘라 먹여도 (이웃한 `draw`·`dcs_feed` 를 이으면) `calls` 와 같다.
  · `diff` — 폭 → 이은 호출 열. 잘라 먹이면 정본이 다르게 구는 경우다(`ESC % @` 등).
  · 호출 = `[이름, 인자…]`. 긴 글은 `{"n": 글자 수, "sha256": …}` 로 접는다.

말뭉치: 렌더 골든의 합성 입력(소스에서 그대로 읽는다 — 베끼지 않는다), 퍼즈 씨앗, 실 Claude
화면, 시퀀스를 하나씩 덮는 손으로 쓴 사례, 씨앗 고정 무작위.

# `crates/vt/tests/fixtures/vt_widths.json`

정본 **함수**에서 뽑은 유니코드 전수 구간과 군집·정규화 사례. 표(`tables.rs`)를 만든
`gen_vt_width_tables.py` 와 길이 달라 서로를 잰다. 그 표와 판이 다르면 rc 3 으로 못 잰다.

    python3 scripts/gen_vt_tokens_fixture.py [--pytmux ..] [--out-dir …]
"""

import argparse
import ast
import hashlib
import inspect
import json
import os
import pathlib
import random
import re
import sys
import unicodedata

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "vt" / "tests" / "fixtures"

LONG = 200          # 이보다 긴 글 인자는 길이 + 해시로 접는다
WIDTHS = (1, 2, 3, 7, 64)
#: DCS 머리 첫 매개변수가 이 값이면 대역이 sink 를 안 준다(정본의 `dcs_hook → None` 갈래).
REFUSE_DCS = 99


# ── 기록용 화면 대역 ──────────────────────────────────────────────────────────

def text_arg(s):
    if s is None or len(s) <= LONG:
        return s
    return {"n": len(s), "sha256": hashlib.sha256(s.encode("utf-8")).hexdigest()}


class Recorder:
    """`NativeScreen` 의 시그니처로 부르는 대로 적는다."""

    def __init__(self, vtconst, vtparse, native):
        self.calls = []
        names = set()
        for table in (vtconst.BASIC, vtconst.ESCAPE, vtconst.SHARP, vtconst.CSI_TABLE,
                      vtparse._SU_SD):
            names |= set(table.values())
        names |= {"draw", "set_title", "set_icon_name", "set_link"}
        for name in names:
            setattr(self, name, self._method(name, getattr(native, name)))

    def _method(self, name, original):
        # self 를 뗀 시그니처 — 바인딩이 안 맞으면 정본처럼 TypeError 다.
        params = list(inspect.signature(original).parameters.values())[1:]
        sig = inspect.Signature(params)

        def call(*args, **kwargs):
            sig.bind(*args, **kwargs)
            self.calls.append(self._row(name, args, kwargs.get("private") is True))
        call.__signature__ = sig
        return call

    @staticmethod
    def _row(name, args, private):
        if name in ("draw", "set_title", "set_icon_name", "set_link"):
            return [name, text_arg(args[0])]
        if name == "select_graphic_rendition":
            return [name, list(args)]
        if name in ("set_mode", "reset_mode"):
            return [name, list(args), private]
        if name in ("erase_in_display", "erase_in_line", "report_device_attributes"):
            return [name, args[0], private]
        if name in ("cursor_position", "set_margins"):
            return [name, args[0], args[1] if len(args) > 1 else None]
        return [name, *args]

    # 콜백
    def hooks(self):
        rec = self.calls.append
        outer = self

        class Sink:
            def feed(self, s):
                rec(["dcs_feed", text_arg(s)])
                outer.raw_feeds.append((len(outer.calls) - 1, s))

            def finish(self):
                rec(["dcs_finish"])

        def dcs(params):
            rec(["dcs_hook", [min(p, 0xFFFFFFFF) for p in params]])
            return None if params[0] == REFUSE_DCS else Sink()

        return dict(
            alt_hook=lambda enter: rec(["alt_hook", enter]),
            osc_hook=lambda code, param: rec(["osc_hook", text_arg(code), text_arg(param)]),
            kbd_hook=lambda op, args: rec(["kbd_hook", op, list(args)]),
            apc_hook=lambda body, cut: rec(["apc_hook", text_arg(body), cut]),
            winop_hook=lambda params: rec(["winop_hook", list(params)]),
            dcs_hook=dcs)


class Runner:
    def __init__(self, pytmux):
        from pytmuxlib import nativescreen, vtconst, vtparse
        self.mods = (vtconst, vtparse, nativescreen.NativeScreen)
        self.vtparse = vtparse

    def run(self, data, cuts, join=False):
        """`cuts` 자리에서 잘라 먹인 호출 열. `join` 이면 이웃한 글 조각을 잇는다."""
        rec = Recorder(*self.mods)
        raw = []                       # (이름, 글) — 접기 전의 글을 이으려고 따로 든다
        rec.raw_feeds = []
        draw = rec.draw

        def keep_draw(s):
            draw(s)
            raw.append((len(rec.calls) - 1, s))
        rec.draw = keep_draw
        tok = self.vtparse.VTTokenizer(rec, **rec.hooks())
        prev = 0
        for at in list(cuts) + [len(data)]:
            tok.feed(data[prev:at])
            prev = at
        if not join:
            return rec.calls
        texts = dict(raw + rec.raw_feeds)
        out, pending = [], None
        for i, call in enumerate(rec.calls):
            if i in texts:
                if pending is not None and pending[0] == call[0]:
                    pending[1].append(texts[i])
                    continue
                if pending is not None:
                    out.append([pending[0], text_arg("".join(pending[1]))])
                pending = (call[0], [texts[i]])
                continue
            if pending is not None:
                out.append([pending[0], text_arg("".join(pending[1]))])
                pending = None
            out.append(call)
        if pending is not None:
            out.append([pending[0], text_arg("".join(pending[1]))])
        return out


# ── 말뭉치 ────────────────────────────────────────────────────────────────────

def literal(path, name):
    """시험 소스의 대입 하나를 평가한다(시험 모듈은 import 하지 않는다 — harness 가 딸려 온다)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            code = compile(ast.Expression(node.value), os.fspath(path), "eval")
            return eval(code, {"__builtins__": {"range": range}})  # noqa: S307
    raise SystemExit(f"{path.name} 에 {name} 이 없다 — 말뭉치 자리가 옮겨졌다")


def corpus_from_tests(root):
    tests = root / "tests"
    out = []
    equiv = tests / "test_vt_parser_equivalence.py"
    for name in ("_CORPUS", "_COLON_CSI"):
        for i, data in enumerate(literal(equiv, name)):
            out.append((f"equiv{name}_{i}", data))
    for key, text in sorted(literal(tests / "test_replay_golden.py", "_SYNTH").items()):
        out.append((f"synth_{key}", text.encode()))
    sys.path.insert(0, os.fspath(tests))
    import fuzz_targets
    for i, data in enumerate(fuzz_targets.seed_corpus()):
        out.append((f"seed_{i}", data))
    files = sorted((tests / "fixtures" / "claude").glob("*.txt"))
    if not files:
        raise SystemExit("실 화면 픽스처가 없다")
    for path in files:
        # 줄끝을 PTY 모양으로 맞춘다(gen_wire_fixture 와 같은 까닭).
        data = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        out.append((f"claude_{path.name}", data))
    return out


def handwritten():
    E = b"\x1b"
    ST = b"\x1b\\"
    out = []

    def add(name, *parts):
        out.append((name, b"".join(parts)))

    # C0 전부 — 지면 · CSI 안 · OSC 안 · DCS 안
    for o in list(range(0x20)) + [0x7F]:
        c = bytes([o])
        add(f"c0_{o:02x}", b"a" + c + b"b" + E + b"[3" + c + b"4Cz" + E + b"]7;x" + c + b"y\x07",
            E + b"Pq#0" + c + b"!~" + ST + b"end")
    # C1(UTF-8 로 온 것)
    for o in range(0x80, 0xA0):
        c = chr(o).encode()
        add(f"c1_{o:02x}", b"a", c, b"31mb;c\x07d", c, b"0;t", "\x9c".encode(), b"e")
    # ESC + 모든 글자
    for o in range(0x80):
        add(f"esc_{o:02x}", b"x", E, bytes([o]), b"yz\x07", ST, b"w")
    for intro in b"()%#*+-. ":
        add(f"esc_two_{intro:02x}", b"".join(E + bytes([intro, o]) + b"q" for o in range(0x20, 0x7F)))
    add("charset_mode", "가\x0e나\x0f".encode(), E + b"%@", "가\x0e나\x0f\x9b31m".encode("utf-8"),
        E + b"%G", "다\x0e".encode(), E + b"%@\xc3\xa9\x9b1m\xff", E + b"%8\xc3\xa9")
    add("charset_mode_pending", E + b"%@\xe3", b"\x81\x82", E + b"%G", b"\xe3\x81\x82")
    # CSI: 마커 × 종결 글자 × 매개변수 모양
    for marker in (b"", b"?", b">", b"<", b"=", b"!", b"$", b" ", b"'", b'"', b"*"):
        for fin in range(0x40, 0x7F):
            f = bytes([fin])
            mid = marker in (b"!", b"$", b" ", b"'", b'"', b"*")
            seqs = []
            for p in (b"", b"3", b"0;4", b"1;2;3", b"1:2;7", b"12345;", b";;5"):
                seqs.append(E + b"[" + (p + marker if mid else marker + p) + f)
            add(f"csi_{marker.decode()}_{f.decode()}", b"-".join(seqs))
    for n in (47, 1047, 1048, 1049, 1, 6, 7, 25, 1000, 1004, 2004, 2026):
        add(f"mode_{n}", b"".join(E + b"[?%d%s" % (n, x) for x in (b"h", b"l")),
            E + b"[%dh" % n, E + b"[?%d;25hx" % n, E + b"[?25;%dlx" % n, E + b"[?0%dhx" % n,
            E + b"[?%d:1hx" % n)
    add("csi_marker_order", E + b"[?>5u", E + b"[5?u", E + b"[$?6n", E + b"[?$p", E + b"[1$2A",
        E + b"[ ?1049h", E + b"[?>4;2m", E + b"[>?4m")
    add("csi_ignored_inside", E + b"[3\x1b[4mA", E + b"[1\x9b2A".decode("latin-1").encode(),
        E + b"[\xc2\xb2m", E + "[１;２H".encode(), E + b"[3\x7f1m")
    add("csi_raw_cap", E + b"[" + b"1;" * 3000 + b"m", E + b"[" + b"9" * 5000 + b"C",
        E + b"[" + b"0" * 4095 + b"77A", E + b"[?" + b"1;" * 2050 + b"25h")
    add("c1_csi", "\x9b31mred\x9b0m\x9b?25l".encode())
    # SGR
    for p in ("", "0", "1;3;4", "4:0", "4:", "4:1", "4:2", "4:3", "4:4", "4:5", "4:6", "4:01",
              "4:3:1", "04:3", "38:5:82", "38:5:", "38:5", "38:2::1:2:3", "38:2:1:2:3",
              "38:2:0:1:2:3", "38:2:1:2", "38:2:1:2:3:4:5", "48:5:1;1", "58:2::1:2:3", "58:5:9",
              "038:5:1", "38:6:1:2:3", "38:3:1:2:3", "39:1", ":", ":4", "4:0;1", "38;5;82",
              "38;2;1;2;3", "58;5;1", "99999", "10043", "4:3;38:5:99999", ";", ";1;", "21;59",
              "0000000000000000000000000001", "99999999999999999999"):
        add(f"sgr_{p}", E + b"[" + p.encode() + b"mx")
    # OSC
    for body in (b"", b";", b"0", b"0;t", b"1;i", b"2;t;u", b"00;t", b"3;x", b"7;file://h/p",
                 b"9;hi", b"777;notify;a;b", b"133;A", b"133;D;0", b"633;E;ls", b"10;?", b"4;1;?",
                 b"52;c;aGk=", b"52;c;?", b"52", b"52;", b"5", b"8;;http://a.b/c", b"8;;", b"8",
                 b"8;id=1;https://x/y;z", b"8;id=1:k=v;x-y+z.1:rest", b"8;;noscheme",
                 b"8;;1http://x", b"8;;:x", b"8;;http://a b", b"8;;http://a\tb",
                 "8;;http://한글/경로".encode(), "8;;http://a\x85b".encode(), "0;제목 가나".encode(),
                 b"8;;h\xc3\xa9://x", b"0;a\x1bb", b"0;a\x1b\x1b", "가;x".encode()):
        for i, end in enumerate((b"\x07", ST, "\x9c".encode())):
            add(f"osc_{body.decode('utf-8', 'replace')!a}_{i}", b"<", E + b"]", body, end, b">")
    add("c1_osc", "\x9d2;c1 title\x9cafter".encode())
    for name, body in (("title_4096", b"2;" + b"t" * 4094), ("title_4097", b"2;" + b"t" * 4095),
                       ("title_wide_cap", b"2;" + "가".encode() * 5000),
                       ("other_cap", b"133;" + b"z" * 9000),
                       ("clip_ok", b"52;c;" + b"QUJD" * 32000),
                       ("clip_at_cap", b"52;c;" + b"Q" * (128 * 1024 - 5)),
                       ("clip_cut", b"52;c;" + b"Q" * (128 * 1024 - 4)),
                       ("link_2048", b"8;;http://" + b"u" * 2041),
                       ("link_2049", b"8;;http://" + b"u" * 2042),
                       ("link_wide_2048", b"8;;http://" + "가".encode() * 2041),
                       ("link_cut", b"8;;http://" + b"u" * 5000),
                       ("esc_at_cap", b"2;" + b"t" * 4093 + E + b"zz")):
        add(f"osc_{name}", E + b"]", body, b"\x07ok")
    # DCS / APC / SOS / PM
    for head in (b"q", b"0;1;0q", b"1;2q", b"99q", b"7", b"", b"$qm", b"+q544e", b"1$q", b"!|x",
                 b"q\"1;1;4;4#0", b"tmux;", b"tmux", b"t", b"tq", b"1tmux;", b"0" * 32 + b"q",
                 b"0" * 31 + b"1q", b"0" * 33 + b"q", b"1" * 400, b";q", b";;5;q", b">|v", b"\x00q",
                 "가q".encode(), b"4294967295;4294967296q"):
        for i, end in enumerate((ST, "\x9c".encode())):
            add(f"dcs_{head[:12]!r}{len(head)}_{i}", b"<", E + b"P", head, b"~~@\x07$-\x1bA\x1b\x1bB",
                end, b">")
            add(f"dcs_bare_{head[:12]!r}{len(head)}_{i}", b"<", E + b"P", head, end, b">")
    for intro in (b"_", b"^", b"X"):
        for body in (b"", b"G", b"Ga=q,i=1;AAAA", b"Xno", b"Ga=t;\x1bZ\x1b\x1b", "G한글".encode(),
                     b"\x07G", b"Gx\x07y"):
            for i, end in enumerate((ST, "\x9c".encode())):
                add(f"str_{intro.decode()}_{body.decode()!a}_{i}", b"<", E + intro, body, end, b">")
    mib = 1 << 20
    add("apc_at_cap", E + b"_G", b"A" * (mib - 1), ST, b"ok")
    add("apc_over_cap", E + b"_G", b"A" * mib, ST, b"ok")
    add("apc_long_not_graphics", E + b"_X", b"A" * 9000, ST, b"ok")
    # tmux 통과
    def wrap(inner):
        return E + b"Ptmux;" + inner.replace(E, E + E) + ST
    gfx = E + b"_Ga=T,f=24;AAAA" + ST
    six = E + b"P0;1q#0!5~" + ST
    for name, data in (
            ("gfx", wrap(gfx)), ("six", wrap(six)), ("both", wrap(gfx + six + gfx)),
            ("no_inner_st", E + b"Ptmux;" + E + E + b"_Gi=1;QQ" + ST),
            ("text", wrap(b"hello")), ("mixed", wrap(gfx + b"x")), ("csi", wrap(E + b"[31m")),
            ("osc", wrap(E + b"]52;c;QQ==\x07")), ("nested", wrap(wrap(gfx))), ("empty", wrap(b"")),
            ("inner_esc", wrap(E + b"_Gab" + E + b"cd" + ST)),
            ("inner_c1st", wrap(E + b"_Gab" + "\x9c".encode() + ST)),
            ("other_dcs", wrap(E + b"P$qm" + ST)), ("refused", wrap(E + b"P99q~~" + ST)),
            ("c1_end", wrap(gfx)[:-2] + "\x9c".encode()),
            ("st_only", wrap(gfx + ST)), ("bare_head", wrap(E + b"_G")),
            ("over_cap", E + b"Ptmux;" + E + E + b"_G" + b"A" * ((4 << 20) + 5000) + ST),
            ("at_cap", E + b"Ptmux;" + E + E + b"P9q" + b"~" * ((4 << 20) + 4096 - 5) + ST),
            ("one_over", E + b"Ptmux;" + E + E + b"P9q" + b"~" * ((4 << 20) + 4096 - 4) + ST)):
        add(f"passthrough_{name}", b"<", data, b">")
    # 깨진 UTF-8
    seconds = (0x00, 0x1B, 0x41, 0x7F, 0x80, 0x8F, 0x90, 0x9B, 0x9F, 0xA0, 0xBF, 0xC0, 0xC2, 0xE0,
               0xED, 0xF0, 0xF4, 0xFF)
    for lead in range(0x80, 0x100):
        add(f"utf8_{lead:02x}", b"".join(bytes([lead, s]) + t + b"|" for s in seconds
                                         for t in (b"", b"\x80", b"\xbf\x80", b"\xc3")))
    add("utf8_truncated_tail", b"ok\xf0\x9f\x98")
    add("utf8_overlong_and_surrogate", b"\xc0\x80\xe0\x80\x80\xed\xa0\x80\xf4\x90\x80\x80\xf5a")
    # 조사 보고 1절의 응용 흔적
    add("vim_start", E + b"[?1049h" + E + b"[22;0;0t" + E + b"[?4m" + E + b"[>4;2m" + E + b"[?1h"
        + E + b"=" + E + b"[?2004h" + E + b"[?1004h" + E + b"[1;24r" + E + b"[?12h" + E + b"[>c")
    add("kitty_keys", E + b"[?u" + E + b"[>1u" + E + b"[=5;1u" + E + b"[<1u" + E + b"[<u"
        + E + b"[?0u" + E + b"[u" + E + b"[1:2u" + E + b"[>1:2u" + E + b"c")
    add("xtwinops", E + b"[14t" + E + b"[16t" + E + b"[8;24;80t" + E + b"[>1t" + E + b"[t")
    return out


def random_cases():
    """씨앗 고정 무작위 — 시퀀스 조각을 섞고 아무 데서나 자른다(호출 열을 그대로 잰다)."""
    rng = random.Random(1028)

    def below(n):                       # `random()` 만 쓴다(판이 바뀌어도 열이 같다)
        return int(rng.random() * n)

    pool = [b"\x1b", b"\x1b[", b"\x1b]", b"\x1bP", b"\x1b_", b"\x1b_G", b"\x1b\\", b"\x1bPq",
            b"\x1bPtmux;", b"\x1b\x1b", b"\xc2\x9b", b"\xc2\x9d", b"\xc2\x9c", b"\x07", b"\r\n",
            b"\t", b"\x08", b"?", b">", b"<", b"=", b";", b":", b"0", b"1", b"25", b"1049", b"38",
            b"2", b"5", b"4:3", b"58:2::1:2:3", b"m", b"H", b"h", b"l", b"u", b"t", b"r", b"K",
            b"J", b"8;;http://x", b"52;c;QQ==", b"2;title", b"133;A", b"%@", b"%G", b"(0", b"#8",
            "가".encode(), "👨‍👩‍👧".encode(), b"abc", b" ", b"$", b"q", b"~", b"\xf0\x9f", b"\x98",
            b"\xe3", b"\x81", b"\xff", b"\x00", b"\x7f"]
    out = []
    for i in range(1500):
        data = b"".join(pool[below(len(pool))] if below(8) else bytes([below(256)])
                        for _ in range(3 + below(28)))
        cuts = sorted({below(len(data) + 1) for _ in range(below(6))} - {0, len(data)})
        out.append((f"random_{i}", data, cuts))
    return out


_REPEAT = re.compile(r"(.{1,4}?)\1{60,}", re.S)


def pack(data):
    """바이트 → latin-1 조각 목록. 긴 되풀이는 `[글, n]`."""
    text, out, pos = data.decode("latin-1"), [], 0
    for m in _REPEAT.finditer(text):
        if m.start() > pos:
            out.append(text[pos:m.start()])
        unit = m.group(1)
        out.append([unit, len(m.group()) // len(unit)])
        pos = m.end()
    if pos < len(text):
        out.append(text[pos:])
    back = "".join(p if isinstance(p, str) else p[0] * p[1] for p in out)
    assert back == text
    return out


def tokens(runner, root):
    cases = []
    for name, data in corpus_from_tests(root) + handwritten():
        whole = runner.run(data, ())
        joined = runner.run(data, (), join=True)
        same, diff = [], {}
        widths = WIDTHS if len(data) <= 50_000 else (4093, 65536)
        for w in widths:
            if w >= len(data):
                continue
            got = runner.run(data, range(w, len(data), w), join=True)
            if got == joined:
                same.append(w)
            else:
                diff[str(w)] = got
        case = {"name": name, "data": pack(data), "calls": whole, "same": same}
        if diff:
            case["diff"] = diff
        cases.append(case)
    for name, data, cuts in random_cases():
        cases.append({"name": name, "data": pack(data), "at": cuts,
                      "calls": runner.run(data, cuts)})
    names = {row[0] for c in cases for row in c["calls"]}
    return cases, names


# ── 폭 ────────────────────────────────────────────────────────────────────────

CLUSTERS = [
    "", "a", "가", "⚠", "⚠️", "⚠︎", "A️", "©️", "®️", "‼️", "✈️", "☀", "☀️", "🚀", "🚀️", "👨‍👩‍👧", "🧑‍💻",
    "👍🏿", "🇰🇷", "🇰🇷🇯🇵", "🇰", "é", "e\u0301", "क्‍ष", "1️⃣", "#️⃣", "\u200d", "\ufe0f", "→", "·", "─", "█",
    "°", "\u0301", "\u1100\u1161\u11a8", "\u1161", "\x07", "\x85", "ﾊﾟ", "❤️‍🔥", "🏳️‍🌈", "🏴‍☠️",
    "한글 mixed → text ⚠️ 🇰🇷🇯🇵 👩🏽‍🚀!", "a\u200b b\u200c\u200d", "♀️♂️", "ㅎㅏㄴ", "\u00ad", "①②③",
]


def widths(cellwidth, nativescreen):
    def clear():
        # 정본은 모호폭을 바꿀 때 `char_cells` 의 메모만 비운다. 여기서는 설정의 «뜻» 을 재므로
        # 나머지 메모도 비운다.
        for fn in (cellwidth.char_cells, cellwidth.cluster_cells, cellwidth.char_advance):
            fn.cache_clear()

    def scan(wide):
        cellwidth.set_ambiguous_wide(wide)
        clear()
        rows = {}
        for a, b in ((0, 0xD800), (0xE000, 0x110000)):
            for o in range(a, b):
                ch = chr(o)
                rows[o] = (nativescreen._wcwidth(ch), cellwidth.char_cells(ch),
                           cellwidth.char_advance(ch))
        texts = [(cellwidth.cluster_cells(t), cellwidth.line_cells(t)) for t in CLUSTERS]
        pairs = {}
        for prev in CLUSTERS:
            for nxt in CLUSTERS:
                if not nxt:
                    continue
                ch = nxt[0] if len(nxt) == 1 else nxt[-1]
                pairs[(prev, ch)] = (cellwidth.joins_previous(prev, ch),
                                     cellwidth.widens(prev, ch), cellwidth.attaches(prev, ch))
        return rows, texts, pairs

    try:
        narrow = scan(False)
        wide = scan(True)
    finally:
        cellwidth.set_ambiguous_wide(False)
        clear()

    runs = []
    for o in narrow[0]:
        ch = chr(o)
        v = [*narrow[0][o], *wide[0][o], int(cellwidth.is_ambiguous(ch)),
             int(nativescreen._attaches_to_previous(ch)), int(cellwidth.is_pictographic(ch))]
        if runs and runs[-1][1] == o - 1 and runs[-1][2:] == v:
            runs[-1][1] = o
        else:
            runs.append([o, o, *v])
    if len(runs) < 400 or narrow[0] == wide[0]:
        raise SystemExit("폭 훑기가 헛돌았다")

    # NFC: 표준 분해가 있는 글자 전부(두 꼴), 결합 문자 조합, 한글.
    samples = []
    for a, b in ((0, 0xAC00), (0xF900, 0x110000)):
        for o in range(a, b):
            if 0xD800 <= o < 0xE000:
                continue
            ch = chr(o)
            nfd = unicodedata.normalize("NFD", ch)
            if nfd != ch:
                samples += [ch, nfd]
    rng = random.Random(1028)
    marks = [chr(o) for o in range(0x300, 0x20000) if not 0xD800 <= o < 0xE000
             and unicodedata.combining(chr(o))]
    bases = [chr(o) for o in range(0x41, 0x250)] + list("가각힣ᄀ하ᅵᆨᇂかハ\u0915\u09c7\u0b47\u1100\u1161\u11a7\u11a8\u11c3")
    for _ in range(4000):
        n = 1 + int(rng.random() * 5)
        samples.append("".join(pick(rng, marks if rng.random() < 0.6 else bases)
                               for _ in range(n)))
    # 같은 클래스가 가로막는 자리(`a` + 합쳐지지 않는 230 + U+0301)는 무작위로 잘 안 나온다.
    few = "".join(map(chr, (0x301, 0x308, 0x33D, 0x323, 0x327, 0x331, 0x345)))
    samples += [b + x + y + z for b in "aeouα" for x in few for y in few for z in ("", *few)]
    nfc = [[s, unicodedata.normalize("NFC", s)] for s in dict.fromkeys(samples)]
    return {
        "columns": ["처음", "끝", "격자 폭(좁게)", "char_cells", "char_advance", "격자 폭(넓게)",
                    "char_cells", "char_advance", "모호폭", "앞 칸에 얹힘", "그림 글자"],
        "runs": runs,
        "clusters": [[t, *n, *w] for t, n, w in zip(CLUSTERS, narrow[1], wide[1])],
        "pairs": [[p, c, *narrow[2][(p, c)], *wide[2][(p, c)]] for p, c in narrow[2]],
        "nfc": nfc,
    }


def pick(rng, seq):
    return seq[int(rng.random() * len(seq))]


def dump(path, value):
    """목록 하나를 한 줄씩 — 갈린 자리를 diff 로 볼 수 있게. ASCII 만 쓴다."""
    parts = []
    for key, rows in value.items():
        body = ",\n".join(json.dumps(r, separators=(",", ":")) for r in rows)
        parts.append(f"{json.dumps(key)}: [\n{body}\n]")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")
    print(f"{os.fspath(path)}: {path.stat().st_size / 1024:.0f} KB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    root = args.pytmux.resolve()
    sys.path.insert(0, os.fspath(root))
    sys.path.insert(0, os.fspath(pathlib.Path(__file__).resolve().parent))
    from gen_vt_width_tables import RC_WRONG_VERSION, wrong_version
    from pytmuxlib import cellwidth, nativescreen, vtconst, vtparse  # noqa: E402

    cases, names = tokens(Runner(root), root)
    # 표의 핸들러가 하나라도 안 불렸으면 말뭉치가 그 자리를 안 덮는다.
    want = (set(vtconst.BASIC.values()) | set(vtconst.ESCAPE.values())
            | set(vtconst.SHARP.values()) | set(vtconst.CSI_TABLE.values())
            | set(vtparse._SU_SD.values())
            | {"draw", "set_title", "set_icon_name", "set_link", "alt_hook", "osc_hook", "kbd_hook",
               "apc_hook", "winop_hook", "dcs_hook", "dcs_feed", "dcs_finish"})
    if names != want:
        raise SystemExit(f"말뭉치가 핸들러를 다 안 덮는다: 빠짐 {want - names} · 모름 {names - want}")
    dump(args.out_dir / "vt_tokens.json", {"cases": cases})
    print(f"토큰 사례 {len(cases)}개 · 핸들러 {len(names)}종")

    why = wrong_version()
    if why:
        print(why, file=sys.stderr)
        return RC_WRONG_VERSION
    dump(args.out_dir / "vt_widths.json", widths(cellwidth, nativescreen))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

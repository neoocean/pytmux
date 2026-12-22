#!/usr/bin/env python3
"""그래픽 저장소·해독기의 오라클을 정본에서 뽑는다(pytmux-1031 · Rust 서버 `vt::gfx`).

정본 `kittygfx.ImageEngine` 에 명령 열을 먹이고 단계마다 「돌려준 값 · 응답 · 저장소 상태」를 적는다.
Rust 쪽(`crates/vt/tests/gfx_oracle.rs`)은 같은 명령 열을 되돌려 단계마다 견준다. 함께 뽑는 것:

  · `scenarios` — 손으로 쓴 줄거리(상태 전문)와 의사난수 줄거리(상태는 sha256 앞 16 자)
  · `png`       — 색 유형 × 비트 깊이 × 인터레이스 × 필터의 정상 PNG 와 깨뜨린 PNG 의 답
  · `sixel`     — 본문 조각열의 픽셀 해시 또는 오류
  · `tile`      — 플레이스홀더 상자의 칸 → 그림 조각(실수 셈이라 따로 많이 잰다)
  · `timer`     — 자동 재생 시계가 깨는 때

⛔ 규칙을 여기서 다시 적지 않는다 — 전부 정본을 **돌려서** 뽑는다. 의사난수는 씨앗이 고정이라 정본이
안 바뀌면 결과도 안 바뀐다.

    python3 scripts/gen_vt_gfx_fixture.py [--pytmux ..] [--print]
"""

import argparse
import base64
import hashlib
import json
import os
import pathlib
import random
import struct
import sys
import zlib

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "vt" / "tests" / "fixtures" / "vt_gfx.json"

PH = "\U0010EEEE"


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def sha16(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


# ── PNG 만들기 ──────────────────────────────────────────────────────────────
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def ihdr(w, h, depth, color, inter=0) -> bytes:
    return chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, inter))


SIG = b"\x89PNG\r\n\x1a\n"


def make_png(rng, w, h, depth, color, inter=0, trns=None, filters=(0, 1, 2, 3, 4), entries=None,
             split=1, flat=False) -> bytes:
    """임의 표본의 PNG. 필터 바이트 뒤의 값은 «이미 걸러진» 임의 바이트로 둔다 — 풀이가 맞는지만 보면
    되므로 부호기는 필요 없다. 팔레트는 풀린 값이 표를 넘을 수 있어 필터 0 만 쓴다."""
    bits = depth * CHANNELS[color]
    raw = bytearray()
    for x, y, dx, dy in (ADAM7 if inter else ((0, 0, 1, 1),)):
        pw, ph = (w - x + dx - 1) // dx, (h - y + dy - 1) // dy
        if pw <= 0 or ph <= 0:
            continue
        for _ in range(ph):
            raw.append(rng.choice(filters))
            n = (pw * bits + 7) // 8
            raw += bytes(n) if flat else bytes(rng.getrandbits(8) for _ in range(n))
    out = SIG + ihdr(w, h, depth, color, inter)
    if color == 3:
        k = entries or (1 << depth)
        out += chunk(b"PLTE", bytes(rng.getrandbits(8) for _ in range(3 * k)))
    if trns is not None:
        out += chunk(b"tRNS", trns)
    z = zlib.compress(bytes(raw), 9)
    step = max(1, -(-len(z) // split))
    for i in range(0, len(z), step):
        out += chunk(b"IDAT", z[i:i + step])
    return out + chunk(b"IEND", b"")


def png_cases(P) -> list:
    rng = random.Random(1031)
    blobs = []
    for color, depths in ((0, (1, 2, 4, 8, 16)), (2, (8, 16)), (3, (1, 2, 4, 8)), (4, (8, 16)), (6, (8, 16))):
        for depth in depths:
            for inter in (0, 1):
                for w, h in ((1, 1), (5, 3), (9, 10)):
                    trns = None
                    if rng.random() < 0.6 and color in (0, 2, 3):
                        trns = bytes(rng.getrandbits(8) for _ in range(
                            rng.randint(0, 1 << min(depth, 3)) if color == 3 else 2 * CHANNELS[color]))
                    blobs.append(make_png(rng, w, h, depth, color, inter, trns,
                                          filters=(0,) if color == 3 else (0, 1, 2, 3, 4),
                                          split=rng.randint(1, 3)))
    # 투명색이 실제로 걸리는 것 — 표본을 0 으로 눕힌다.
    for color, depth in ((0, 1), (0, 8), (0, 16), (2, 8), (2, 16)):
        blobs.append(make_png(rng, 3, 2, depth, color, 0, bytes(2 * CHANNELS[color]), flat=True))
        blobs.append(make_png(rng, 3, 2, depth, color, 0, b"\1" * (2 * CHANNELS[color]), flat=True))
    good = [b for b in blobs if len(b) < 400]
    blobs.append(make_png(rng, 3, 3, 8, 3, entries=7))                          # 표 밖 번호
    blobs.append(make_png(rng, 300, 300, 8, 6, filters=(4,), flat=True))        # 느린 필터 상한
    blobs.append(make_png(rng, 300, 300, 8, 6, filters=(1, 2), flat=True))
    blobs.append(make_png(rng, 4, 4, 8, 6, filters=(5,)))
    for w, h in ((0, 1), (1, 0), (4097, 1), (1025, 1024), (0xFFFFFFFF, 0xFFFFFFFF), (1024, 1024)):
        blobs.append(SIG + ihdr(w, h, 8, 6) + chunk(b"IDAT", zlib.compress(b"\0" * 9)) + chunk(b"IEND", b""))
    for depth, color in ((3, 0), (16, 3), (4, 2), (8, 1), (8, 7)):
        blobs.append(SIG + ihdr(1, 1, depth, color) + chunk(b"IDAT", b"") + chunk(b"IEND", b""))
    row = zlib.compress(b"\0" + bytes(4))
    head, idat, iend = ihdr(1, 1, 8, 6), chunk(b"IDAT", row), chunk(b"IEND", b"")
    pal = chunk(b"PLTE", bytes(6))
    blobs += [
        b"", SIG, SIG[:5], SIG + head, SIG + head + iend, SIG + head + idat, SIG + idat + iend,
        SIG + head + idat + iend + chunk(b"tEXt", b"x"), SIG + head + idat + iend + b"junk",
        SIG + head + idat + chunk(b"IEND", b"x"),
        SIG + head + idat + chunk(b"tEXt", b"x") + idat + iend,
        SIG + head + idat + idat + iend, SIG + head + idat + chunk(b"IDAT", b"") + iend,
        SIG + head + chunk(b"IDAT", b"") + idat + iend,
        SIG + head + chunk(b"IDAT", row + b"z") + iend,
        SIG + head + chunk(b"IDAT", zlib.compress(bytes(5000))) + iend,
        SIG + head + chunk(b"IDAT", zlib.compress(bytes(6))) + iend,
        SIG + head + chunk(b"IDAT", zlib.compress(bytes(4))) + iend,
        SIG + head + chunk(b"IDAT", row[:-1]) + iend, SIG + head + chunk(b"IDAT", row[:-1] + b"\0") + iend,
        SIG + head + chunk(b"IDAT", b"garbage!") + iend,
        SIG + head + pal + pal + idat + iend, SIG + head + idat + pal + iend,
        SIG + head + chunk(b"PLTE", b"1234") + idat + iend, SIG + head + chunk(b"PLTE", b"") + idat + iend,
        SIG + head + pal + idat + iend, SIG + head + chunk(b"tRNS", b"12") + idat + iend,
        SIG + head + chunk(b"ABCD", b"") + idat + iend, SIG + head + chunk(b"aBCD", b"") + idat + iend,
        SIG + ihdr(1, 1, 8, 0) + pal + chunk(b"IDAT", zlib.compress(b"\0\0")) + iend,
        SIG + ihdr(1, 1, 8, 3) + chunk(b"IDAT", zlib.compress(b"\0\0")) + iend,
        SIG + ihdr(1, 1, 8, 3) + chunk(b"tRNS", b"1") + pal + chunk(b"IDAT", zlib.compress(b"\0\0")) + iend,
        SIG + ihdr(1, 1, 8, 3) + pal + chunk(b"tRNS", b"123") + chunk(b"IDAT", zlib.compress(b"\0\0")) + iend,
        SIG + ihdr(1, 1, 8, 2) + chunk(b"tRNS", bytes(6)) + chunk(b"tRNS", bytes(6)) + idat + iend,
        SIG + ihdr(1, 1, 1, 3) + chunk(b"PLTE", bytes(9)) + chunk(b"IDAT", zlib.compress(b"\0\0")) + iend,
    ]
    # 깨뜨리기: 바이트 뒤집기(절반은 CRC 를 고쳐 안쪽까지 들어가게) · 자르기.
    for _ in range(260):
        b = bytearray(rng.choice(good))
        how = rng.random()
        if how < 0.25:
            b = b[:rng.randrange(len(b))]
        else:
            b[rng.randrange(8, len(b))] ^= 1 << rng.randrange(8)
            if how < 0.8:
                b = refix(bytes(b))
        blobs.append(bytes(b))

    def ask(fn, *a, **k):
        try:
            return fn(*a, **k)
        except P.PNGTooLarge as e:
            return "EFBIG:%s" % e
        except P.PNGError as e:
            return "EINVAL:%s" % e

    out = []
    for b in blobs:
        px = ask(P.decode_rgba, b)
        out.append([b64(b), ask(P.size, b), ask(P.size, b, animation=True),
                    px if isinstance(px, str) else [sha16(px), len(px)]])
    return out


def refix(b: bytes) -> bytes:
    """청크 CRC 를 다시 세운다(길이 칸이 깨졌으면 거기서 멈춘다)."""
    out, pos = bytearray(b), 8
    while pos + 12 <= len(b):
        n = struct.unpack_from(">I", b, pos)[0]
        end = pos + 8 + n
        if end + 4 > len(b):
            break
        struct.pack_into(">I", out, end, zlib.crc32(b[pos + 4:end]))
        pos = end + 4
    return bytes(out)


# ── sixel ───────────────────────────────────────────────────────────────────
def sixel_cases(S, G) -> list:
    rng = random.Random(793)
    cases = []          # (params, [[글, 되풀이], …], 조각 크기(0 = 통째))

    def add(params, *parts, step=0):
        cases.append((params, [[p, 1] if isinstance(p, str) else list(p) for p in parts], step))

    add([], "#0~~@@vv@@~~$-")
    add([7, 1], '"1;1;12;12#1;2;100;0;0#1!12~-!6~')
    add([0, 0], '"1;1;20;30#2!4N')
    add([0, 1], '"1;1;20;30#2!4N')
    add([2], "#3~"), add([3], "#3~"), add([9], "#3~"), add([5], "#3~")
    add([], '"9;9;1;1#4~"1;1;3;3#5~')
    add([], ""), add([], "$-$-"), add([], "???"), add([], "#1;2;3"), add([], "#1;3;1;1;1~")
    add([0, 1], "??~#1~$-#2???~")
    for h in range(0, 400, 23):
        add([7, 1], "#9;1;%d;%d;%d~" % (h, rng.randint(0, 110), rng.randint(0, 110)))
    add([7, 1], "#9;1;120;50;0~"), add([7, 1], "#300;2;10;20;30~#44@")
    add([], "!4097@"), add([], "!4096@"), add([], "!2048~!2048~"), add([], "!0@!@!5")
    add([], "!1234567890@"), add([], "!999999999@"), add([], "#1234567890~"), add([], '"1;1;4097;1~')
    add([], "#" + "1;" * 25 + "~"), add([], "#" + "1;" * 24 + "~"), add([], "#1;" + "0" * 60, step=7)
    add([7], ["-", 682], "~"), add([7], ["-", 683], "~"), add([2], ["-", 137])
    add([2], ["!9~$", 250000]), add([7], ["?$", 2200000], step=65536), add([7], ["\n", (4 << 20) + 1], step=1 << 20)
    add([7], "~\x07\x00é~ ~")
    toks = ["#%d", "~", "?", "@", "N", "!%d~", "!%d?", "$", "-", "#%d;2;%d;%d;%d", "#%d;1;%d;%d;%d", "\n", "x{"]
    for _ in range(120):
        s = '"%d;%d;%d;%d' % tuple(rng.randint(0, 6) for _ in range(4)) if rng.random() < 0.5 else ""
        for _ in range(rng.randint(1, 40)):
            t = rng.choice(toks)
            s += t % tuple(rng.randint(0, 120 if ";" in t else 20) for _ in range(t.count("%")))
        add([rng.randint(0, 9), rng.randint(0, 2), 0], s, step=rng.choice((0, 0, 1, 2, 3, 7)))

    out = []
    for params, parts, step in cases:
        text = "".join(p * n for p, n in parts)
        d = S.SixelDecoder(params)
        for i in range(0, len(text), step or max(1, len(text))):
            d.feed(text[i:i + (step or len(text))])
        d.finish()
        try:
            r = d.result()
            r = None if r is None else [r[0], r[1], sha16(r[2])]
        except G.GfxError as e:
            r = str(e)
        out.append([params, parts, step, r])
    return out


def tile_cases(K) -> list:
    rng = random.Random(892)
    out = []
    for _ in range(700):
        src = (rng.randint(0, 40), rng.randint(0, 40), rng.randint(1, rng.choice((3, 40, 900))),
               rng.randint(1, rng.choice((3, 40, 900))))
        box = (rng.randint(1, 30), rng.randint(1, 12))
        cell = rng.choice(((10, 20), (9, 18), (7, 15), (1, 1), (12, 25)))
        row, col, n = rng.randint(-1, box[1]), rng.randint(-2, box[0]), rng.randint(1, 12)
        t = K.tile(src, box, cell, row, col, n)
        out.append([src, box, cell, row, col, n, None if t is None else [t[0], t[1], t[2]]])
    return out


# ── 저장소 ──────────────────────────────────────────────────────────────────
class Cell:
    __slots__ = ("data", "fg", "ul_color")

    def __init__(self, data, fg, ul):
        self.data, self.fg, self.ul_color = data, fg, ul


class Rig:
    """엔진 하나와 그 곁의 사정(응답·시계·셀 크기). 연산 하나를 돌려 답과 상태를 적는다."""

    def __init__(self, G, S, pane_limit=None, total=None):
        self.G, self.S = G, S
        self.pane_limit = pane_limit or G.MAX_PANE_BYTES
        self.total = total or G.MAX_TOTAL_BYTES
        self.ctx = [0, 0, 0, 0, 24, 80, 1, 10, 20, 0]
        self.replies: list = []
        self.eng = self.fresh()

    def fresh(self):
        return self.G.ImageEngine(
            reply=self.replies.append, display_ok=lambda: bool(self.ctx[6]),
            budget=self.G.ByteBudget(self.total), pane_limit=self.pane_limit,
            cell_px=lambda: (self.ctx[7], self.ctx[8]), clock=lambda: self.ctx[9] / 1000.0)

    def _ctx(self):
        alt, x, y, scrolled, lines, cols = self.ctx[:6]
        return self.G.Ctx(alt=bool(alt), x=x, y=y, scrolled=scrolled, lines=lines, columns=cols)

    def run(self, op: list):
        e, name, a = self.eng, op[0], op[1:]
        if name == "ctx":
            self.ctx = list(a[0])
            return None
        if name == "apc":
            del self.replies[:]
            mv = e.handle(a[0], self._ctx(), bool(a[1]))
            assert len(self.replies) <= 1
            return [self.replies[0] if self.replies else None, [mv.cols, mv.rows] if mv else None]
        if name == "repeat":                     # 본문의 {n} 을 1..=N 으로 바꿔 되풀이 — 마지막 답만
            del self.replies[:]
            for i in range(1, a[1] + 1):
                e.handle(a[0].replace("{n}", str(i)), self._ctx())
            return [len(self.replies), self.replies[-1] if self.replies else None]
        if name == "sixel":
            d = self.S.SixelDecoder(a[0])
            d.feed(a[1])
            d.finish()
            try:
                r = d.result()
                return None if r is None else list(e.put_sixel(*r, self._ctx(), clip_rows=a[2]))
            except self.G.GfxError as err:
                return str(err)
        if name in ("scroll_down", "scroll_up_region", "region_scroll_up"):
            return getattr(e, name)(bool(a[0]), *a[1:])
        if name == "prune":
            return e.prune(bool(a[0]), a[1], a[2])
        if name == "clear_sixel_area":
            return e.clear_sixel_area(bool(a[0]), *a[1:])
        if name == "clear_display":
            return e.clear_display(bool(a[0]), a[1], a[2], history=bool(a[3]))
        if name in ("drop_alt", "reset"):
            return getattr(e, name)()
        if name == "anim_step":
            budget = [a[2]]
            changed, wait = e.anim_step(bool(a[0]), a[1] / 1000.0, budget)
            return [changed, None if wait is None else round(wait * 1000), budget[0], e.anim_live(bool(a[0]))]
        if name == "wire":
            return e.wire_placements(bool(a[0]), *a[1:])
        if name == "cells":                      # 플레이스홀더 행들 → 와이어 · 빈칸 · 지문
            alt, cols, rows = bool(a[0]), a[1], a[2]
            lines = [(r, {x: Cell(d, fg, ul) for x, d, fg, ul in cells}) for r, cells in rows]
            blanks = [sorted(e.placeholder_blanks(alt, line, cols) or ()) for _, line in lines]
            return [e.wire_placeholders(alt, lines, cols), blanks,
                    [list(k) for k in e.placeholder_sig(alt)]]
        if name == "find":                       # 모든 그림·프레임을 해시로 되찾는다
            hs = [h for y in (e.main, e.alt) for i in y.images.values()
                  for h in [i.hash] + [f.hash for f in (i.anim.frames if i.anim else ())]]
            return [[h, e.image_by_hash(h).nbytes] for h in hs] + [e.image_by_hash("0" * 32)]
        if name == "roundtrip":                  # 재시작: 내보내고 새 엔진이 되살린다
            sm, sa, budget, nm, na = a
            left = [budget]
            scr = {"main": sm} if sa is None else {"main": sm, "alt": sa}
            d = e.export_state(scr, left)
            self.eng = self.fresh()
            n = self.eng.restore_state(d, {"main": nm} if na is None else {"main": nm, "alt": na})
            return [d, left[0], n]
        if name == "restore":
            return e.restore_state(a[0], {"main": a[1], "alt": a[2]})
        raise SystemExit("모르는 연산: " + name)

    def state(self) -> list:
        def img(i):
            a = i.anim
            return [i.id, i.number, i.fmt, i.width, i.height, i.hash, i.nbytes, int(i.sixel), int(i.indexed),
                    None if a is None else [[f.hash for f in a.frames], list(a.gaps), a.current, a.state,
                                            a.max_loops, a.loop, round(a.shown_at * 1000)]]

        def layer(y):
            return [[img(i) for i in y.images.values()],
                    [[p.image_id, p.pid, p.abs_row, p.col, p.cols, p.rows, p.z, p.x_off, p.y_off,
                      list(p.src), p.uid, p.parent, *p.rel] for p in y.placements],
                    [[v.image_id, v.pid, v.cols, v.rows, v.z, list(v.src), v.uid] for v in y.virtual.values()]]

        e = self.eng
        return [layer(e.main), layer(e.alt), e.used, int(e.pending is not None), int(e.has_anim),
                int(e.has_sixel(False)), int(e.has_sixel(True)), int(e.empty)]


def digest(state) -> str:
    return sha16(json.dumps(state, separators=(",", ":")).encode())


def pix(fmt, w, h, *vals) -> str:
    """`fmt` 그림의 본문 — `vals`(정수)를 되풀이한 바이트를 압축한다(키에 `o=z`)."""
    n = w * h * {8: 1, 16: 2, 24: 3, 32: 4}[fmt]
    return b64(zlib.compress((bytes(vals) * (n // len(vals) + 1))[:n], 9))


def img(fmt, w, h, *vals, **keys) -> str:
    k = "".join(",%s=%s" % kv for kv in keys.items())
    return "f=%d,s=%d,v=%d,o=z%s;%s" % (fmt, w, h, k, pix(fmt, w, h, *vals))


def hand_scenarios(G) -> list:
    rng = random.Random(5)
    png = make_png(rng, 12, 9, 8, 6, 1)
    pngs = [make_png(rng, 12, 9, 8, c) for c in (0, 2)]
    A = lambda body, cut=0: ["apc", body, cut]                                  # noqa: E731
    C = lambda **k: ["ctx", [k.get(n, d) for n, d in (                          # noqa: E731
        ("alt", 0), ("x", 0), ("y", 0), ("scrolled", 0), ("lines", 24), ("columns", 80), ("ok", 1),
        ("cw", 10), ("ch", 20), ("now", 0))]]
    out = []

    out.append(("전송과 오류", {}, [
        A("a=t,i=1," + img(24, 2, 2, 1, 2, 3)), A("i=2,s=1,v=1;AAAA/w=="), A("i=2,s=1,v=1;AAAA/w"),
        A("i=2,s=1,v=1;AAAA/x=="), A("i=2,s=1,v=1;AAAA/w==AAAA"), A("i=2,s=1,v=1;AA=A"), A("i=2,s=1,v=1;A"),
        A("i=2,s=1,v=1;====") , A("i=2,s=1,v=1;AAAA\n/w=="), A("i=2,s=1,v=1;AAAAé"), A("i=2,s=1,v=1;"),
        A("i=2,s=1,v=1;AAAAAAAA"), A("i=2,s=0,v=1;AAAA"), A("i=2,s=4097,v=1;AAAA"), A("i=2,f=7,s=1,v=1;AAAA"),
        A("i=2,o=y,s=1,v=1;AAAA"), A("i=2,o=z,s=1,v=1;AAAA"), A("i=2,t=f,s=1,v=1;L2V0Yw=="),
        A("i=2,t=s;AAAA"), A("i=2,I=3,s=1,v=1;AAAA/w=="), A("I=3,s=1,v=1;AAAA/w=="), A("I=3,p=9,s=1,v=1;AAAA/w=="),
        A("s=1,v=1;AAAA/w=="), A("i=2,q=1,s=1,v=1;AAAA/w=="), A("i=2,q=2,s=1,v=1;"), A("i=2,q=1,s=1,v=1;"),
        A("a=z,i=1"), A("a=tt,i=1"), A("a,i=1"), A("a=,i=1"), A("=1"), A("i=4294967296,s=1"), A("i=-1"),
        A("i=+7,s= 1,v=1_0,o=z;" + pix(32, 1, 10, 9)), A("i=1__0,s=1,v=1;AAAA/w=="), A("i=_1"), A("i=8,z=-2147483649"),
        A("i=8,s=01,v=1;AAAA/w=="), A(",,i=9,,s=1,v=1;AAAA/w=="), A(""), A(";"), A("i=9;x;y"), A("b=4,i=1,a=p"),
        A("i=9," + img(8, 4, 4, 0, 7, 16, 231, 232, 247, 248, 250, 255)), A("i=9," + img(16, 2, 2, 3, 128)),
        A("i=9,s=2,v=2,o=z;" + b64(zlib.compress(bytes(17)))), A("i=9,s=2,v=2,o=z;" + b64(zlib.compress(bytes(200000)))),
        A("i=9,s=2,v=2,o=z;" + b64(zlib.compress(bytes(16))[:-2])), A("i=9,s=2,v=2,o=z;" + b64(zlib.compress(bytes(15)))),
        A("i=9,s=2,v=2,o=z;" + b64(zlib.compress(bytes(16)) + b"tail")),
        A("i=1,s=1,v=1;AAAA/w==", 1), ["find"]]))
    out.append(("PNG", {}, [
        A("a=T,i=1,f=100;" + b64(png)), A("a=t,i=2,f=100,o=z;" + b64(zlib.compress(png))),
        A("a=t,i=3,f=100;" + b64(png[:-3])), A("a=t,i=3,f=100;" + b64(b"nope")), A("a=q,i=3,f=100;" + b64(png)),
        A("a=f,i=1,f=100;" + b64(pngs[0])), A("a=f,i=1,r=1,f=100,X=1;" + b64(pngs[1])), A("a=c,i=2,r=1,c=1,w=2,h=2,x=5,y=5"),
        A("a=f,i=2,f=100;" + b64(png[:60])), ["find"]]))
    out.append(("청크", {}, [
        A("a=T,i=1,s=1,v=2,m=1,q=1;AAAA"), A("m=1;/wAA"), A("m=1,q=0;"), C(x=5, y=6), A("m=0;AP8="),
        A("a=t,i=2,s=1,v=1,m=1;AA"), A("bad"), A("m=0;AA"), A("a=t,i=2,s=1,v=1,m=1;AA"), A("m=1;AA", 1), A("m=1;AA"), A("m=0;"),
        A("a=t,i=2,s=1,v=1,m=1;AA"), A("a=q,i=5,e=T,C=1"), A("m=1,a=d;AA"), A("a=d;/w=="),
        C(alt=1), A("a=t,i=3,s=1,v=1,m=1;AA"), ["drop_alt"], A("m=0;AA/w=="), A("a=t,i=3,s=1,v=1,m=1;AA"), ["reset"]]))
    out.append(("질의", {}, [
        A("a=q,i=31,s=1,v=1,f=24;AAAA"), C(ok=0), A("a=q,i=31,s=1,v=1,f=24;AAAA"), A("a=T,i=1,s=1,v=1;AAAA/w=="),
        A("a=p,i=1,q=1"), A("a=p,i=1,q=2"), A("a=q,i=1,e=t"), C(),
        A("a=q,i=1,e=t,t=d,o=z,f=8,s=4096,v=4097,N=1"), A("a=q,i=1,e=f,t=f,f=8,x=1,y=2,c=3,r=4,z=-5,Y=6,X=2"),
        A("a=q,i=1,e=f,f=100,X=1"), A("a=q,i=1,e=T,x=1,w=2,h=3,X=4,Y=5,c=6,r=7,C=1,U=1,z=-1,P=2,Q=3,H=-4,V=5,p=9"),
        A("a=q,i=1,e=p,C=2,U=0"), A("a=q,i=1,e=d,d=F,x=1,y=2,z=3"), A("a=q,i=1,e=d,d=k"), A("a=q,i=1,e=a,s=4,v=2,r=3,c=4,z=5"),
        A("a=q,i=1,e=a,s=3"), A("a=q,i=1,e=c,r=1,c=2,x=3,y=4,w=5,h=6,X=7,Y=8,C=1"), A("a=q,i=1,e=y,s=1"),
        A("a=q,I=1,e=T"), A("a=q,i=1,q=1,e=T"), A("a=q,i=1,e=q,s=5")]))
    out.append(("배치", {}, [
        A("a=T,i=1," + img(32, 25, 45, 1, 2, 3, 4)), C(x=70, y=20, scrolled=7), A("a=p,i=1,p=2,z=-3,X=6,Y=16"),
        A("a=p,i=1,p=2,c=3,r=4,C=1,x=5,y=6,w=7,h=8"), A("a=p,i=1,x=99,y=99"), A("a=p,i=1,c=1001"), A("a=p,i=1,r=1001"),
        A("a=p,i=77"), A("a=p,I=77"), A("a=p"), A("a=t,I=5," + img(24, 1, 1, 9)), A("a=t,I=5," + img(24, 1, 1, 8)),
        A("a=p,I=5,p=1"), ["wire", 0, 7, 3, 0, 24], ["wire", 0, 7, 0, 60, 24], ["prune", 0, 40, 10],
        ["prune", 0, 40, 100], A("a=T,i=1," + img(24, 3, 3, 5)), C(cw=1, ch=1), A("a=T,i=6," + img(8, 3, 3, 5))]))
    out.append(("삭제", {}, [
        *[A("a=T,i=%d,p=%d,z=%d,C=1,c=2,r=2,I=0," % (i, i, i % 3) + img(24, 1, 1, i)) for i in range(1, 7)],
        A("a=d,d=z,z=1"), A("a=d,d=Z,z=2"), A("a=d,d=i,i=3,p=9"), A("a=d,d=I,i=3,p=3"), A("a=p,i=6,C=1"), A("a=d,d=I,i=6,p=6"),
        A("a=d,d=I,i=1"), A("a=d,d=R,x=4,y=6"), A("a=t,I=8," + img(24, 1, 1, 1)), A("a=p,I=8,p=1"), A("a=d,d=n,I=8"),
        A("a=d,d=N,I=8"), A("a=d,d=N,I=8"), C(x=10, y=10), A("a=T,i=1,C=1,c=3,r=3," + img(24, 1, 1, 2)),
        A("a=d,d=p,x=11,y=11,z=5"), A("a=d,d=x,x=10"), A("a=d,d=x,x=14"), A("a=d,d=y,y=10"), A("a=d,d=p,x=13,y=13"),
        A("a=p,i=1,C=1,c=3,r=3"), C(x=11, y=12), A("a=d,d=c"), A("a=p,i=1,C=1"), A("a=d,d=Y,y=13"), A("a=T,i=1," + img(24, 1, 1, 2)),
        C(scrolled=90), A("a=d"), C(), A("a=d,d=A"), A("a=d,d=k,i=1"), A("a=d,d=q")]))
    out.append(("상대 배치", {}, [
        A("a=T,i=1,p=1,C=1," + img(24, 20, 20, 1)), A("a=t,i=2," + img(24, 20, 20, 2)), A("a=p,i=2,p=1,P=1,Q=1,H=3,V=2"),
        A("a=p,i=2,p=2,P=2,Q=1,H=-9,V=1"), A("a=p,i=2,p=1,P=2,Q=1"), A("a=p,i=2,p=1,P=2,Q=2"), A("a=p,i=2,P=7"), A("a=p,i=2,P=1,Q=7"),
        A("a=p,i=2,P=1,U=1"), ["wire", 0, 0, 0, 0, 24], C(x=8, y=4), A("a=p,i=1,p=1,C=1"), ["wire", 0, 0, 0, 0, 24],
        *[A("a=p,i=2,p=%d,P=2,Q=%d" % (k, k - 1)) for k in range(3, 11)],
        A("a=d,d=c"), A("a=d,d=p,x=1,y=8"), A("a=T,i=3,C=1," + img(24, 1, 1, 3)), A("a=t,i=4," + img(24, 1, 1, 4)), A("a=p,i=4,P=3"),
        ["clear_display", 0, 0, 24, 0], A("a=p,i=1,p=1,C=1"), A("a=p,i=2,p=1,P=1"), A("a=d,d=I,i=1"), ["clear_display", 0, 0, 24, 1]]))
    fr = [A("a=t,i=1," + img(24, 4, 4, 10, 20, 30)), A("a=p,i=1,C=1")]
    out.append(("애니메이션", {}, [
        *fr, A("a=f,i=1," + img(32, 2, 2, 200, 100, 50, 128, x=1, y=1)), A("a=f,i=1,c=2,z=70," + img(32, 4, 4, 1, 2, 3, 0, 9, 8, 7, 255)),
        A("a=f,i=1,Y=4278255615,z=-1," + img(24, 1, 4, 7, x=3)), A("a=f,i=1,r=2,z=5," + img(32, 1, 1, 9, 9, 9, 77, x=0, y=0)),
        A("a=f,i=1,r=1,X=1," + img(32, 4, 1, 1, 2, 3, 4)), A("a=f,i=1,c=9," + img(24, 1, 1, 1)), A("a=f,i=1," + img(24, 5, 1, 1)),
        A("a=f,i=9," + img(24, 1, 1, 1)), A("a=f,i=1," + img(8, 1, 1, 1)), A("a=f,i=1,x=4000000000," + img(24, 1, 1, 1)),
        A("a=c,i=1,r=2,c=3,w=2,h=2,x=1,y=1,X=2,Y=2"), A("a=c,i=1,r=2,c=1"), A("a=c,i=1,r=3,c=3"), A("a=c,i=1,r=3,c=3,w=2,h=4,x=2,C=1"),
        A("a=c,i=1,r=9,c=1"), A("a=c,i=1,r=1,c=9"), A("a=c,i=1,r=1,c=2,x=1"), A("a=c,i=1,r=1,c=2,w=2,X=3"), A("a=c,i=7,r=1,c=1"),
        A("a=a,i=1,s=3,v=3"), ["anim_step", 0, 0, 32], ["anim_step", 0, 10, 32], ["anim_step", 0, 60, 0], *[["anim_step", 0, t, 32] for t in range(60, 900, 60)],
        A("a=a,i=1,s=2,v=1,c=1"), *[["anim_step", 0, t, 32] for t in range(1000, 1400, 80)], C(now=1500), A("a=a,i=1,s=1"), A("a=a,i=1,s=3,r=4,z=30"),
        ["anim_step", 0, 1700, 1], A("a=a,i=1,c=4,r=99,z=4"), A("a=a,i=9"), ["wire", 0, 0, 0, 0, 24], ["roundtrip", 0, None, 1 << 24, 5, None],
        A("a=d,d=f,i=1,r=2"), A("a=d,d=f,i=1,r=99"), A("a=d,d=F,i=1"), A("a=d,d=f,i=1"), A("a=d,d=F,i=1"), A("a=d,d=F,i=1"),
        A("a=t,i=2," + img(8, 2, 2, 1)), A("a=f,i=2," + img(24, 1, 1, 1)), A("a=a,i=2,s=3"), A("a=c,i=2,r=1,c=1"), ["find"]]))
    big = img(32, 1100, 1000, 9, 9, 9, 100)
    out.append(("섞기 상한과 프레임 수", {}, [
        A("a=t,i=1," + img(24, 1100, 1000, 0)), A("a=f,i=1," + big), A("a=f,i=1,X=1," + big), A("a=t,i=2," + img(24, 1, 1, 5)),
        ["repeat", "a=f,i=2,q=1,f=24,s=1,v=1;AAAA", 511], A("a=f,i=2,f=24,s=1,v=1;AAAA"), A("a=f,i=2,r=512,f=24,s=1,v=1;AAAA")]))
    out.append(("축출", {"pane_limit": 4000, "total": 9000}, [
        A("a=T,i=1,C=1," + img(24, 20, 20, 1)), A("a=T,i=2,C=1," + img(24, 20, 20, 2)), A("a=T,i=3,C=1," + img(24, 20, 20, 3)), A("a=p,i=2"),
        A("a=T,i=4,P=2," + img(24, 20, 20, 4)), A("a=T,i=5," + img(24, 20, 20, 5)), A("a=t,i=6," + img(24, 40, 40, 5)),
        C(alt=1), A("a=t,i=7," + img(24, 20, 20, 7)), C(), A("a=t,i=8," + img(24, 20, 20, 8)), A("a=t,i=9," + img(24, 20, 20, 9)),
        A("a=t,i=1," + img(24, 20, 20, 1)), A("a=f,i=1," + img(24, 20, 20, 1)), A("a=f,i=1," + img(24, 20, 20, 1)), A("a=f,i=1,r=1," + img(24, 1, 1, 1))]))
    out.append(("전체 예산", {"total": 2500}, [
        A("a=t,i=1," + img(24, 20, 20, 1)), A("a=t,i=2," + img(24, 20, 20, 2)), A("a=t,i=1," + img(24, 20, 20, 2)), A("a=f,i=1," + img(24, 20, 20, 2)),
        A("a=f,i=1,r=1," + img(24, 1, 1, 2)), A("a=t,i=2," + img(24, 5, 5, 2))]))
    out.append(("개수 상한", {}, [
        ["repeat", "a=t,i={n},f=24,s=1,v=1;AAAA", 300], ["repeat", "a=p,i=300,C=1,z={n}", 1100],
        ["repeat", "a=p,i=300,U=1,p={n},c=1,r=1", 1100], ["repeat", "a=t,f=24,s=1,v=1;AAAA", 3], ["roundtrip", 0, None, 1 << 24, 0, None]]))
    six = '"1;1;30;50#1!30~-!30~'
    out.append(("sixel", {}, [
        C(x=3, y=2), ["sixel", [7, 1], six, 0], ["sixel", [7, 1], six, 0], C(x=4, y=2), ["sixel", [0, 0], six, 0], C(y=9), A("a=T,i=1,C=1," + img(24, 30, 50, 1)),
        ["sixel", [7], "#2!10~", 0], ["clear_sixel_area", 0, 2, 3, 0, 3], ["clear_sixel_area", 0, 2, 3, 0, 4], ["clear_sixel_area", 0, 5, 5, 0, 80],
        ["clear_sixel_area", 0, 0, 90, 0, 80], ["sixel", [7], ["#2!10~-"][0] * 20, 3], ["sixel", [7], "!5000~", 0], ["sixel", [7], "", 0],
        A("a=f,i=16777216," + img(24, 1, 1, 1)), A("a=p,i=1,P=16777216"), ["clear_display", 0, 0, 24, 0], C(cw=1), ["sixel", [7], "!1001~", 0]]))
    scr = [A("a=T,i=1,C=1,c=2,r=3," + img(24, 1, 1, 1))]
    for y in (0, 3, 6, 9, 14, 20):
        scr += [C(y=y, x=y, ch=6), A("a=p,i=1,C=1,c=2,r=3"), ["sixel", [7, 1], "#%d!10~-!10~-!10~" % y, 0]]
    out.append(("영역 스크롤", {}, scr + [
        A("a=p,i=1,C=1,c=1,r=1,P=1"), ["scroll_down", 0, 0, 3, 12, 1], ["scroll_up_region", 0, 0, 5, 23, 2], ["region_scroll_up", 0, 2, 4, 15, 2],
        ["region_scroll_up", 0, 5, 0, 10, 3], ["scroll_down", 0, 5, 0, 23, 40], ["scroll_down", 0, 5, 0, 23, 0], ["region_scroll_up", 0, 5, 0, 10, 0],
        ["scroll_up_region", 0, 5, 0, 23, -1]]))
    d = G_DIACRITICS = __import__("pytmuxlib.kittyplaceholder", fromlist=["DIACRITICS"]).DIACRITICS
    ch = lambda *n: PH + "".join(chr(d[i]) for i in n)                          # noqa: E731
    row = lambda r, *c: [r, [list(x) for x in c]]                               # noqa: E731
    full = lambda r, n, fg, ul="default": row(r, *[(x, ch(r, x), fg, ul) for x in range(n)])   # noqa: E731
    out.append(("플레이스홀더", {}, [
        A("a=T,i=42,U=1,c=6,r=3," + img(24, 40, 30, 1, 2, 3)), A("a=p,i=42,U=1,p=7,c=4,x=5,y=5,w=20,h=10,z=-1"), A("a=p,i=42,U=1,p=8,r=4"),
        A("a=p,i=42,U=1,p=9"), A("a=p,i=42,U=1,x=30,w=30"), A("a=p,i=42,U=1,c=1001,r=1"), A("a=p,i=42,U=1,c=1000,w=1"),
        A("a=T,i=33554474,U=1,c=2,r=2," + img(24, 9, 9, 7)), A("a=T,i=1,U=1,c=2,r=1," + img(24, 9, 9, 6)), A("a=p,i=1,p=5,P=42,H=-1,V=1,c=2,r=2"),
        ["cells", 0, 80, [full(0, 8, "00002a"), full(1, 8, "00002a", "000007"), full(2, 8, "00002a", "brown")]],
        ["cells", 0, 80, [row(5, (3, ch(1), "00002a", "default"), (4, PH, "00002a", "default"), (5, PH, "00002a", "default"), (6, ch(2), "00002a", "default"),
                              (7, ch(2, 1), "00002a", "default"), (9, PH, "00002a", "default"), (10, "x", "00002a", "default"), (11, PH + "x", "00002a", "default"),
                              (12, ch(0, 0, 2), "00002a", "default"), (13, PH, "00002a", "default"), (14, ch(0, 0, 3), "00002a", "default"),
                              (15, ch(0, 0, 296), "00002a", "default"), (16, PH, "red", "default"), (17, PH, "red", "default"), (18, PH, "cd0000", "default"),
                              (19, PH, "brightblue", "default"), (20, PH, "default", "default"), (90, PH, "00002a", "default"))]],
        A("a=d,d=a"), A("a=d,d=i,i=42,p=7"), A("a=d,d=I,i=42"), ["cells", 0, 80, [full(0, 3, "00002a")]], A("a=d,d=R,x=1,y=1"), ["roundtrip", 0, None, 1 << 24, 9, None],
        A("a=d,d=I,i=33554474"), ["cells", 0, 80, [full(0, 3, "00002a")]]]))

    # 변조된 상태 파일 — 틀린 항목만 버린다.
    g = {"id": 5, "number": 0, "fmt": 24, "w": 1, "h": 1, "data": "AAAA"}
    p = {"image_id": 5, "pid": 0, "srow": 1, "col": 2, "cols": 3, "rows": 4, "z": 0, "x": 0, "y": 0, "src": [0, 0, 1, 1]}
    v = {"image_id": 5, "pid": 1, "cols": 3, "rows": 4, "z": 0, "src": [0, 0, 1, 1]}
    an = {"frames": ["AAAAAA=="], "gaps": [0, 40], "current": 2, "state": 3, "max_loops": 0, "loop": 0}
    mut = lambda b, *ks: [b] + [dict(b, **k) for k in ks]                       # noqa: E731
    bad = {"main": {
        "images": [None, 3, *mut(g, {"id": 0}, {"id": 6, "fmt": 8}, {"id": 6, "w": 2}, {"id": 6, "w": True}, {"id": 6, "data": "A"}, {"id": 6, "data": 5},
                                 {"id": 7, "indexed": 1, "anim": an}, {"id": 8, "sixel": 1}, {"id": 9, "fmt": 100, "data": b64(png)},
                                 {"id": 10, "fmt": 100, "w": 12, "h": 9, "data": b64(png)}, {"id": 11, "anim": an}, {"id": 12, "anim": dict(an, current=3)},
                                 {"id": 13, "anim": dict(an, gaps=[0])}, {"id": 14, "anim": dict(an, frames=["AAAA"])}, {"id": 1 << 25, "number": 9})],
        "placements": mut(p, {"image_id": 6}, {"cols": 0}, {"rows": 1001}, {"col": -1}, {"src": [0, 0, 1]}, {"uid": 50}, {"uid": 50}, {"uid": 51, "parent": 50, "h": -2},
                          {"uid": 52, "parent": 99}, {"uid": 53, "parent": 54}, {"uid": 54, "parent": 53}, {"uid": 55, "parent": 55}, {"uid": -1}, {"srow": 1.5}, {"z": 1 << 31}),
        "virtual": mut(v, {"src": [0, 0, 2, 1]}, {"src": [0, 0, 0, 1]}, {"pid": 2, "uid": 50}, {"pid": 1, "cols": 9}, {"pid": 3, "image_id": 99})}, "alt": 5}
    out.append(("변조된 상태", {}, [["restore", bad, 10, 0], A("a=t," + img(24, 1, 1, 1)), ["restore", bad, 10, 0], ["restore", [], 0, 0],
                                ["restore", {"alt": {"images": [dict(g, id=77)], "placements": [dict(p, image_id=77)]}}, 0, 3]]))
    out.append(("재시작 예산", {}, [
        A("a=T,i=1," + img(24, 10, 10, 1)), A("a=T,i=2," + img(24, 10, 10, 2)), A("a=p,i=2,p=3,P=1,H=1,V=-2"), A("a=f,i=2," + img(24, 1, 1, 2)),
        C(alt=1, scrolled=2), A("a=T,i=3," + img(32, 10, 10, 3)), ["sixel", [7, 1], six, 0], ["roundtrip", 4, 2, 7600, 1, 1], ["roundtrip", 1, None, 500, 0, None]]))
    return out


def random_ops(rng, G, S, n: int, small: bool):
    """의사난수 줄거리 하나 → (한도, 연산들). 엔진을 따라가며 짓지 않는다 — 스크롤 카운터만 쥔다."""
    limits = {"pane_limit": rng.choice((400, 900, 2500)), "total": rng.choice((1200, 5000))} if small else {}
    ops: list = []
    scr = [0, 0]
    alt = now = 0
    d = __import__("pytmuxlib.kittyplaceholder", fromlist=["DIACRITICS"]).DIACRITICS
    colors = ["default", "red", "000001", "000002", "000003", "brightred", "cd0000", "00cd00"]
    R = rng.randint

    def some(keys: dict, p=0.35) -> str:
        return "".join(",%s=%d" % (k, R(*r)) for k, r in keys.items() if rng.random() < p)

    def who(p=0.85) -> str:
        return "i=%d" % R(1, 5) if rng.random() < p else "I=%d" % R(1, 3)

    def picture() -> str:
        fmt = rng.choice((24, 24, 32, 32, 8, 16))
        w, h = R(1, 14), R(1, 14)
        return img(fmt, w, h, *[rng.choice((0, 255, R(0, 255))) for _ in range(R(1, 9))])

    put = {"c": (0, 6), "r": (0, 6), "C": (0, 1), "z": (-2, 2), "X": (0, 6), "Y": (0, 6), "x": (0, 9), "y": (0, 9),
           "w": (0, 9), "h": (0, 9), "p": (0, 3)}
    rel = {"P": (1, 5), "Q": (0, 3), "H": (-6, 6), "V": (-6, 6)}
    for _ in range(n):
        now += R(0, 60)
        ops.append(["ctx", [alt, R(0, 79), R(0, 23), scr[alt], 24, 80, int(rng.random() < 0.9), *rng.choice(((4, 4), (4, 4), (3, 7))), now]])
        k = rng.random()
        quiet = rng.choice(("", "", "", ",q=1", ",q=2"))
        if k < 0.17:
            body = "a=T,%s%s%s," % (who(), some(put), quiet) + picture()
            if rng.random() < 0.25:
                head, _, pay = body.partition(";")
                cut = R(0, len(pay))
                ops.append(["apc", head + ",m=1;" + pay[:cut], 0])
                body = rng.choice(("m=0;", "m=0;", "m=0,q=1;", "x;")) + pay[cut:]
            ops.append(["apc", body, 0])
        elif k < 0.22:
            ops.append(["apc", "a=t,%s," % who() + picture(), 0])
        elif k < 0.36:
            ops.append(["apc", "a=p,%s%s%s%s" % (who(), some(put), some(rel, 0.6) if rng.random() < 0.6 else "", quiet), 0])
        elif k < 0.41:
            ops.append(["apc", "a=p,%s,U=1%s" % (who(), some({"c": (0, 6), "r": (0, 6), "p": (0, 3), "z": (-2, 2), "x": (0, 3), "w": (0, 5)})), 0])
        elif k < 0.51:
            ops.append(["apc", "a=f,%s%s," % (who(), some({"r": (0, 4), "c": (0, 3), "x": (0, 6), "y": (0, 6), "X": (0, 1), "z": (-50, 90), "Y": (0, 1 << 31)})) + picture(), 0])
        elif k < 0.56:
            ops.append(["apc", "a=a,%s%s" % (who(), some({"s": (1, 3), "v": (0, 4), "r": (0, 4), "z": (-9, 60), "c": (0, 4)}, 0.6)), 0])
        elif k < 0.60:
            ops.append(["apc", "a=c,%s%s" % (who(), some({"r": (1, 3), "c": (1, 3), "C": (0, 1)}, 0.9) + some({"w": (0, 5), "h": (0, 5), "x": (0, 5), "y": (0, 5), "X": (0, 5), "Y": (0, 5)}, 0.6)), 0])
        elif k < 0.68:
            m = rng.choice("aAiInNcCpPxXyYzZrRfF")
            ops.append(["apc", "a=d,d=%s,%s%s" % (m, who(), some({"p": (0, 3), "x": (0, 40), "y": (0, 24), "z": (-2, 2), "r": (0, 4)}, 0.5)), 0])
        elif k < 0.76:
            s = "#%d!%d~" % (R(1, 9), R(1, 20)) + "-!%d~" % R(1, 20) * R(0, 3)
            ops.append(["sixel", [7, R(0, 1)], s, rng.choice((0, 0, 0, 2))])
        elif k < 0.90:
            top = R(0, 12)
            bottom, m = R(top, 23), R(1, 5)
            what = rng.choice(("scroll_down", "scroll_up_region", "region_scroll_up", "plain", "clear_sixel_area", "clear_display", "prune"))
            if what in ("plain", "region_scroll_up"):
                scr[alt] += m
            if what == "clear_sixel_area":
                r, c = scr[alt] + R(0, 23), R(0, 70)
                ops.append([what, alt, r, r + R(0, 3), c, c + R(0, 9)])
            elif what == "clear_display":
                if rng.random() < 0.4:
                    ops.append([what, alt, scr[alt], 24, R(0, 1)])
            elif what == "prune":
                ops.append([what, alt, scr[alt], 0 if alt else R(0, 10)])
            elif what != "plain":
                ops.append([what, alt, scr[alt], top, bottom, m])
        elif k < 0.92:
            alt ^= 1
            ops.append(["drop_alt"])
            scr[1] = 0
        elif k < 0.95:
            ops.append(["anim_step", alt, now, R(0, 3)])
        elif k < 0.97:
            hist = R(0, 9)
            ops.append(["wire", alt, scr[alt], hist, hist - R(0, hist), 24])
        elif k < 0.99:
            rows = [[r, [[x, PH + "".join(chr(d[R(0, 4)]) for _ in range(R(0, 2))), rng.choice(colors), rng.choice(colors[:5])]
                         for x in range(R(0, 5), 14)]] for r in range(3)]
            ops.append(["cells", alt, 80, rows])
        else:
            nm = R(0, 9)
            ops.append(["roundtrip", scr[0], scr[1] if alt else None, R(0, 6000), nm, 0 if alt else None])
            scr = [nm, 0]
    ops += [["wire", alt, scr[alt], 5, 5, 24], ["find"]]
    return limits, ops


def scenarios(G, S) -> list:
    out = []
    for name, limits, ops in hand_scenarios(G):
        rig = Rig(G, S, **limits)
        steps = []
        for op in ops:
            ret = rig.run(op)
            st = rig.state()
            steps.append([op, ret, st if len(json.dumps(st)) < 3000 else digest(st)])
        out.append({"name": name, **limits, "steps": steps})
    dropped = 0
    for seed in range(60):
        rng = random.Random(9000 + seed)
        limits, ops = random_ops(rng, G, S, 70, small=seed % 3 == 0)
        rig = Rig(G, S, **limits)
        steps = []
        for op in ops:
            try:
                ret = rig.run(op)
            except KeyError:
                # 정본의 알려진 틈: 프레임 자리를 만드느라 대상 그림까지 놓이면 `move_to_end` 가 죽는다.
                # Rust 는 ENOENT 로 답한다(의도한 차이) — 그 줄거리는 여기서 끊는다.
                dropped += 1
                break
            steps.append([op, ret, digest(rig.state())])
        out.append({"name": "난수 %d" % seed, **limits, "steps": steps})
    if dropped > 6:
        raise SystemExit("끊긴 난수 줄거리가 너무 많다: %d" % dropped)
    return out


def timer_cases(G) -> list:
    """시계 — 정본 `AnimTimer` 에 가짜 루프를 물려 «깨는 때» 만 적는다."""
    class Eng:
        wait = None

        def anim_step(self, alt, now, budget):
            return False, self.wait

    class Pane:
        def __init__(self):
            self.gfx = Eng()

    class Handle:
        def cancel(self):
            pass

    out = []
    for seed in range(12):
        rng = random.Random(seed)
        panes = [Pane() for _ in range(3)]
        now = [0]
        t = G.AnimTimer(lambda s, fn: Handle(), lambda: ({id(p) for p in panes},) * 2, clock=lambda: now[0] / 1000.0)
        steps = []
        for _ in range(25):
            now[0] += rng.randint(0, 40)
            if t.armed and rng.random() < 0.5:
                waits = [rng.choice((None, 0, 5, 30, 400)) for _ in panes]
                for p, w in zip(panes, waits):
                    p.gfx.wait = None if w is None else w / 1000.0
                t._fire()
                op = ["fire", now[0], waits]
            else:
                k = rng.randrange(3)
                t.wake(panes[k])
                op = ["wake", now[0], k]
            steps.append([op, t._due * 1000 if t.armed else None, len(t)])
        out.append(steps)
    return out


def collect(pytmux_root: pathlib.Path) -> dict:
    sys.path.insert(0, os.fspath(pytmux_root))
    from pytmuxlib import kittygfx as G, kittyplaceholder as K, pngdecode as P, sixelgfx as S
    from pytmuxlib.vtpalette import FG_BG_256

    return {
        "limits": {k: getattr(G, k) for k in (
            "MAX_APC_BODY", "MAX_SIDE", "MAX_IMAGE_BYTES", "MAX_PANE_BYTES", "MAX_TOTAL_BYTES", "MAX_IMAGES",
            "MAX_PLACEMENTS", "MAX_CELLS", "MAX_ENCODED", "PERSIST_MAX_BYTES", "MAX_REL_DEPTH", "MAX_FRAMES",
            "DEFAULT_GAP", "MAX_BLEND_PIXELS", "MIN_ANIM_GAP", "MAX_LIVE_ANIMS")},
        "palette": FG_BG_256,
        "diacritics": list(K.DIACRITICS),
        "png": png_cases(P),
        "sixel": sixel_cases(S, G),
        "tile": tile_cases(K),
        "timer": timer_cases(G),
        "scenarios": scenarios(G, S),
    }


def render(data: dict) -> str:
    """목록은 항목마다 한 줄 — 바뀐 자리가 diff 에 보이게."""
    dump = lambda v: json.dumps(v, ensure_ascii=True, separators=(",", ":"))    # noqa: E731
    parts = []
    for k, v in data.items():
        if k in ("png", "sixel", "timer", "scenarios"):
            parts.append("%s: [\n%s\n]" % (dump(k), ",\n".join(dump(i) for i in v)))
        else:
            parts.append("%s: %s" % (dump(k), dump(v)))
    return "{\n" + ",\n".join(parts) + "\n}\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--print", action="store_true", help="파일 대신 표준출력으로")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    data = collect(args.pytmux)
    text = render(data)
    if args.print:
        sys.stdout.write(text)
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print("%s: 줄거리 %d(단계 %d) · PNG %d · sixel %d · %d 바이트" % (
        os.fspath(args.out), len(data["scenarios"]), sum(len(s["steps"]) for s in data["scenarios"]),
        len(data["png"]), len(data["sixel"]), len(text)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

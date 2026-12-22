#!/usr/bin/env python3
"""그림이 든 패널 오라클 — 정본 `model.Pane` 에 kitty·sixel 시퀀스와 보통 출력을 섞어 먹인다.

`gen_vt_gfx_fixture.py` 가 그림 저장소만 따로 잰다면, 이것은 **패널에 이은 자리**를 잰다: 커서를 옮기고
스크롤하고 지우고 크기를 바꾸고 대체 화면을 오갈 때 배치가 어디로 가나. Rust 쪽은
`crates/vt/tests/paneimg_oracle.rs`.

    {"cases": [{"name", "cols", "rows", "history", "steps": [단계, …]}]}

    ["feed", 글]            ["resize", 열, 행]        ["scroll", 줄]      ["clock", 초]
    ["display", 0|1]        ["cell_px", [w, h] | null]                     ["anim", 예산, 답]
    ["restart"]             (상태를 내보내 새 패널에 되살린다)
    ["dump", {"wire", "cursor", "top", "place", "images", "replies", "gfx", "scrolled", "live"}]

`place` = `gfx_wire()` 그대로, `images` = 그 해시마다 (꼴, 폭, 높이, 바이트), `gfx` = 재시작에 싣는 그림
상태의 sha256 앞 16자. 응답은 단말 질의의 답까지 전부다.

    python3 scripts/gen_vt_paneimg_fixture.py [--pytmux ..] [--fuzz 60] [--seed 0] [--out …]
"""

import argparse
import base64
import hashlib
import json
import os
import random
import sys
import zlib

PH = "\U0010EEEE"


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


class Quiet:
    """기능 훅 자리 — 여기서는 안 견준다."""

    def __getattr__(self, name):
        return (lambda *_a, **_k: {}) if name == "pane_serialize" else (lambda *_a, **_k: None)


def apc(keys, payload=""):
    return "\x1b_G%s%s\x1b\\" % (keys, ";" + payload if payload else "")


def picture(w, h, seed=1, fmt=24, **_):
    n = {24: 3, 32: 4}[fmt]
    raw = bytes((seed * 37 + i * 11) % 256 for i in range(w * h * n))
    return "f=%d,s=%d,v=%d,o=z" % (fmt, w, h), base64.b64encode(zlib.compress(raw, 9)).decode()


def put(i, w=20, h=40, keys="", **k):
    meta, data = picture(w, h, i, **k)
    return apc("a=T,i=%d,%s%s" % (i, meta, "," + keys if keys else ""), data)


def six(color=1, cols=20, bands=4, raster=""):
    return "\x1bPq%s#%d" % (raster, color) + "-".join("!%d~" % cols for _ in range(bands)) + "\x1b\\"


def held(diacritics, fg, rows, cols, at=(1, 1), ul=None):
    """플레이스홀더 글 `rows`×`cols`."""
    out = "\x1b[38;2;0;0;%dm" % fg + ("\x1b[58;2;0;0;%dm" % ul if ul else "")
    for r in range(rows):
        out += "\x1b[%d;%dH" % (at[0] + r, at[1])
        out += "".join(PH + chr(diacritics[r]) + (chr(diacritics[c]) if c % 3 == 0 else "") for c in range(cols))
    return out + "\x1b[39;59m"


class Driver:
    def __init__(self, mods, name, cols, rows, history=200):
        self.m, self.steps = mods, []
        self.case = {"name": name, "cols": cols, "rows": rows, "history": history, "steps": self.steps}
        self.history = history
        self.px, self.ok = None, True
        mods["clock"].t = 1.0
        self.pane = self.make(cols, rows)

    def make(self, cols, rows):
        p = self.m["model"].Pane(-1, -1, cols, rows, history_limit=self.history)
        p._prewrap_heuristic = False
        self.replies = []
        p.pty = FakePty(self.replies)
        p.gfx_display_ok = lambda: self.ok
        p.cell_px = self.px
        self.woken = [False]
        woken = self.woken
        p.gfx_anim_wake = lambda _p: woken.__setitem__(0, True)
        return p

    def feed(self, *texts):
        text = "".join(texts)
        self.pane.feed(text.encode())
        self.steps.append(["feed", text])
        return self

    def resize(self, cols, rows):
        self.pane.resize(cols, rows)
        self.steps.append(["resize", cols, rows])

    def scroll(self, n):
        self.pane.scroll_by(n)
        self.steps.append(["scroll", n])

    def tick(self, secs):
        self.m["clock"].t += secs
        self.steps.append(["clock", secs])

    def display(self, on):
        self.ok = bool(on)
        self.steps.append(["display", int(on)])

    def cell_px(self, px):
        self.px = px
        self.pane.set_cell_px(px)
        self.steps.append(["cell_px", px])

    def anim(self, budget=32):
        left, e = [budget], self.pane.gfx
        r = [False, None] if e is None else list(e.anim_step(self.pane.alt_active, self.m["clock"].t, left))
        r[1] = None if r[1] is None else round(r[1] * 1000)
        self.steps.append(["anim", budget, r + [left[0], self.woken[0]]])
        self.woken[0] = False

    def restart(self):
        d = json.loads(json.dumps(self.pane.export_state()))
        old = self.pane
        self.pane = self.make(old.cols, old.rows)
        self.pane.import_state(d)
        self.replies.clear()
        self.steps.append(["restart"])

    def dump(self):
        p = self.pane
        rows, cursor = p.render(True)
        place = p.gfx_wire()
        images = {}
        for pl in place:
            i = p.gfx.image_by_hash(pl["hash"])
            images[pl["hash"]] = [i.fmt, i.width, i.height, i.nbytes]
        state = p.gfx_export([1 << 24])
        d = {
            "wire": rows, "cursor": cursor, "top": p._last_top, "place": place, "images": images,
            "replies": b"".join(self.replies).decode("latin1"), "scrolled": p.screen.scrolled,
            "gfx": None if state is None else hashlib.sha256(
                json.dumps(state, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16],
            "live": bool(p.gfx is not None and p.gfx.anim_live(p.alt_active)),
        }
        self.replies.clear()
        self.steps.append(["dump", json.loads(json.dumps(d))])
        return self


def build(mods, fuzz, seed):
    dia = mods["dia"]
    cases = []

    def case(name, cols=30, rows=8, **k):
        d = Driver(mods, name, cols, rows, **k)
        cases.append(d.case)
        return d

    lines = lambda n, w="line": "".join("%s %d\r\n" % (w, i) for i in range(n))    # noqa: E731

    d = case("kitty 커서와 스크롤")
    d.feed("ab", put(1, 25, 50), "after").dump()
    d.feed("\x1b[7;28H", put(2, 40, 60), "x").dump()
    d.feed(put(3, 10, 20, "C=1"), "y", put(4, 10, 20, "c=5,r=2"), "z").dump()
    d.feed("\r\n", lines(12)).dump()
    d.scroll(9)
    d.dump()
    d.scroll(-99)
    d.feed(lines(3)).dump()
    d = case("스크롤백 밖으로", history=100)
    d.feed(put(1), lines(90)).dump()
    d.scroll(95)
    d.dump()
    d.feed(lines(20)).dump()
    d.feed(lines(200)).dump()

    d = case("질의와 응답")
    d.feed("\x1b[c", apc("a=q,i=31,s=1,v=1,f=24", "AAAA"), "\x1b[c", apc("a=p,i=9"), apc("a=t,i=5,s=1,v=1", "AAAA/w==")).dump()
    d.display(0)
    d.feed("\x1b[c", apc("a=q,i=31,s=1,v=1,f=24", "AAAA"), put(6), "q\x1b[c", six()).dump()
    d.display(1)
    d.feed("\x1b[14t\x1b[16t")
    d.cell_px([9, 18])
    d.feed("\x1b[14t\x1b[16t", put(7, 27, 36), "k", six(2, 18, 6), "s").dump()
    d.cell_px(None)
    d.feed(put(8, 30, 40), "k").dump()

    d = case("지우기")
    for what in ("\x1b[2J", "\x1b[3J", "\x1b[H\x1b[J", "\x1b[4;1H\x1b[J", "\x1b[1J", "\x1b[K", "\x1b[2K", "\x1bc", "\x1b[?3h", "\x1b#8"):
        d.feed("\x1b[2;3H", put(1), "\x1b[2;12H", six(3, 30, 6), lines(2), what).dump()
        d.feed("\x1b[r\x1b[H", apc("a=d,d=A"), "\x1b[2J")
    d = case("삭제 명령")
    d.feed(put(1), put(2), "\r\n", put(3, keys="z=5"), apc("a=d,d=i,i=1")).dump()
    d.feed(apc("a=d,d=z,z=5")).dump()
    d.feed(apc("a=d")).dump()
    d.feed(apc("a=p,i=2"), apc("a=d,d=A")).dump()

    d = case("sixel 덮어쓰기")
    d.feed("\x1b[2;4H", six(1, 50, 10), "p$ ").dump()
    d.feed("\x1b[3;1Habc").dump()
    d.feed("\x1b[3;4HX").dump()
    d.feed("\x1b[H", six(2, 40, 8), "\x1b[2;2H", six(3, 40, 4)).dump()
    d.feed("\x1b[1;1H\x1b[4X").dump()
    d.feed("\x1b[5;1H", six(4, 20, 4), "\x1b[5;1H\x1b[2@").dump()
    d.feed(six(5, 20, 4), "\x1b[1A\x1b[2P", put(9), "\x1b[H", lines(3, "over")).dump()
    d.feed("\x1b[?80h\x1b[5;5H", six(6, 60, 60), "here\x1b[?80l").dump()
    d.feed("\x1b[8;1H", six(7, 20, 12), "tail").dump()
    d.feed("\x1bPq!99999~\x1b\\\x1bPq\x1b\\\x1bPq#1", "x" * 40, "~~\x1b\\end\x1bPq#1~\x18cut").dump()

    d = case("영역과 역스크롤", 30, 10)
    d.feed("\x1b[3;1H", put(1, keys="C=1"), "\x1b[7;10H", six(2, 20, 6), "\x1b[2;8r").dump()
    for what in ("\x1b[2;1H\x1bM", "\x1b[8;1H\n\n", "\x1b[2S", "\x1b[1T", "\x1b[3;1H\x1b[2L", "\x1b[3;1H\x1b[M", "\x1b[r\x1b[H\x1bM\x1bM",
                 "\x1b[10;1H\n", "\x1b[5;9r\x1b[9;1H\n\x1b[r"):
        d.feed(what).dump()

    d = case("대체 화면")
    d.feed("main\r\n", put(1), "\r\n", six(1), "\x1b[?1049h", "alt").dump()
    d.feed(put(2), six(2), "\x1b[3;3H", lines(9)).dump()
    d.resize(24, 6)
    d.dump()
    d.feed("\x1b[?1049lback").dump()
    d.feed("\x1b[?1049h").dump()
    d.feed(put(3), "\x1bc").dump()
    d.feed("\x1b[?1049l").dump()

    d = case("크기 바꾸기", 40, 12)
    d.feed(lines(8), put(1, 200, 60, "C=1"), six(2, 60, 8), "\x1b[4;30H", put(2, 100, 40)).dump()
    for cols, rows in ((40, 5), (20, 5), (12, 14), (50, 20), (3, 2)):
        d.resize(cols, rows)
        d.dump()
        d.tick(1)
        d.feed("more\r\n").dump()

    d = case("플레이스홀더", 24, 8)
    d.feed(put(42, 60, 60, "U=1,c=6,r=3"), held(dia, 42, 3, 6, (2, 3)), "txt").dump()
    d.feed("\x1b[3;4Hzz").dump()
    d.feed("\x1b[8;1H", lines(5)).dump()
    d.scroll(4)
    d.dump()
    d.scroll(-9)
    d.feed(apc("a=p,i=42,U=1,p=7,c=4,r=2,z=-1"), held(dia, 42, 2, 4, (6, 10), ul=7), apc("a=p,i=42,p=9,P=42,Q=7,H=1,V=1,c=2,r=1")).dump()
    d.restart()
    d.dump()
    d.feed("\x1b[?1049h", held(dia, 42, 2, 4), put(43, 40, 40, "U=1,c=4,r=2"), held(dia, 43, 2, 4, (4, 1))).dump()
    d.feed("\x1b[?1049l", apc("a=d,d=I,i=42")).dump()

    d = case("애니메이션")
    meta, data = picture(8, 8, 5)
    d.feed(put(1, 8, 8)).dump()
    d.anim()
    d.feed(apc("a=f,i=1,z=50," + meta, data), apc("a=f,i=1,z=70," + picture(8, 8, 6)[0], picture(8, 8, 6)[1])).dump()
    d.anim()
    d.feed(apc("a=a,i=1,s=3,v=1,r=1,z=30")).dump()
    for t in (0, .02, .02, .06, .08, .5):
        d.tick(t)
        d.anim()
        d.dump()
    d.anim(0)
    d.restart()
    d.dump()
    d.anim()
    d.tick(.2)
    d.anim()
    d.feed("\x1b[?1049h")
    d.anim()
    d.feed("\x1b[?1049l", apc("a=a,i=1,c=2,s=1")).dump()
    d.anim()

    d = case("재시작", 30, 8)
    d.feed(lines(20), put(1), "\r\n", six(3, 40, 6), lines(2), "\x1b[5;20H", put(2, 40, 40, "C=1,z=-2"))
    d.dump()
    d.restart()
    d.dump()
    d.feed("\x1b[4;1Hoverwrite!!", lines(6)).dump()
    d.feed("\x1b[?1049h", put(3), "x", six(4))
    d.restart()
    d.dump()
    d.feed("\x1b[2;1Hover the sixel\r\n and more").dump()
    d.feed("\x1b[?1049l").dump()

    d = case("조각난 청크")
    meta, data = picture(20, 40, 8)
    d.feed(apc("a=T,i=8,m=1," + meta, data[:8]), "text", apc("m=1", data[8:16]), "\r\n")
    d.feed("\x1b[c", apc("m=0", data[16:]), "end").dump()
    d.feed(apc("a=t,i=8,m=1," + meta, data[:8]), "\x1bc", apc("m=0", data[8:]), "z").dump()
    d.feed("\x1b_X not graphics\x1b\\\x1b_Gi=1,a=T\x07 tail\x1b\\ok").dump()

    for i in range(fuzz):
        rng = random.Random(seed * 100003 + i)
        fuzz_case(case, rng, dia, "난수 %d_%d" % (seed, i))
    return cases


def fuzz_case(case, rng, dia, name):
    R = rng.randint
    cols, rows = rng.choice(((30, 8), (20, 6), (12, 5), (40, 12)))
    d = case(name, cols, rows, history=rng.choice((100, 200)))
    if rng.random() < .4:
        d.cell_px([R(3, 12), R(5, 22)])

    def one():
        k = rng.random()
        if k < .16:
            keys = ",".join("%s=%d" % (n, R(*r)) for n, r in (("c", (1, 9)), ("r", (1, 4)), ("C", (0, 1)), ("z", (-2, 2)), ("p", (0, 3)),
                                                               ("X", (0, 5)), ("Y", (0, 5))) if rng.random() < .35)
            return put(R(1, 4), R(1, 90), R(1, 90), keys, fmt=rng.choice((24, 32)))
        if k < .27:
            return six(R(1, 9), R(1, 90), R(1, 14), rng.choice(("", "", '"1;1;%d;%d' % (R(1, 60), R(1, 60)))))
        if k < .32:
            return apc("a=p,i=%d,p=%d%s" % (R(1, 5), R(0, 3), rng.choice(("", ",C=1", ",P=%d,H=%d,V=%d" % (R(1, 4), R(-4, 4), R(-3, 3))))))
        if k < .37:
            return apc("a=d,d=%s,i=%d,x=%d,y=%d,z=%d" % (rng.choice("aAiIcCpPxXyYzZ"), R(1, 4), R(1, cols), R(1, rows), R(-2, 2)))
        if k < .43:
            return put(R(5, 6), R(9, 60), R(9, 60), "U=1,c=%d,r=%d" % (R(1, 6), R(1, 3))) + held(
                dia, R(5, 6), R(1, 3), R(1, 7), (R(1, rows), R(1, cols)))
        if k < .60:
            return "".join(rng.choice(("a", "hello ", "가나", "0123456789", "\r\n", "\r\n", "\x1b[7m \x1b[0m")) for _ in range(R(1, 6)))
        if k < .72:
            return "\x1b[%d;%dH" % (R(1, rows), R(1, cols))
        if k < .76:
            top = R(1, rows)
            return rng.choice(("\x1b[r", "\x1b[%d;%dr" % (top, R(top, rows + 1))))
        if k < .95:
            return rng.choice(("\n" * R(1, rows), "\x1bM" * R(1, 3), "\x1b[%dS" % R(1, 4), "\x1b[%dT" % R(1, 4), "\x1b[%dL" % R(1, 3), "\x1b[%dM" % R(1, 3),
                               "\x1b[%dJ" % R(0, 3), "\x1b[%dK" % R(0, 2), "\x1b[%dX" % R(1, 9), "\x1b[%d@" % R(1, 5), "\x1b[%dP" % R(1, 5)))
        return rng.choice(("\x1b[?1049h", "\x1b[?1049l", "\x1b[?1049l", "\x1bc", "\x1b[?80h", "\x1b[?80l", "\x1b[c", "\x1b[6n", "\x1b[?6h", "\x1b[?6l"))

    for _ in range(R(4, 7)):
        for _ in range(R(1, 3)):
            text = "".join(one() for _ in range(R(1, 7)))
            # 의도한 차이(vscreen): 원점 모드인데 여백이 없으면 정본은 CPR 에서 단언으로 죽는다.
            d.feed(text.replace("\x1b[6n", "") if "\x1b[?6h" in "".join(s[1] for s in d.steps if s[0] == "feed") + text else text)
        k = rng.random()
        if k < .2:
            cols, rows = R(4, 45), R(2, 13)
            d.resize(cols, rows)
            d.tick(1)
        elif k < .3:
            d.scroll(R(-4, 12))
        elif k < .4:
            d.restart()
        elif k < .45:
            d.display(rng.random() < .5)
        d.dump()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pytmux", default="..", help="pytmux 저장소 경로")
    ap.add_argument("--out", default=os.path.join("crates", "vt", "tests", "fixtures", "vt_paneimg.json"))
    ap.add_argument("--fuzz", type=int, default=60, help="무작위 표본 수")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, os.path.abspath(args.pytmux))
    from pytmuxlib import cellwidth, kittygfx, kittyplaceholder, model, nativescreen
    clock = Clock()
    nativescreen.time = model.time = kittygfx.time = clock
    # 엔진은 시계 함수를 만들 때 기본값으로 집는다 — 가짜 시계를 물린다.
    init = kittygfx.ImageEngine.__init__
    kittygfx.ImageEngine.__init__ = lambda self, *a, **k: init(self, *a, **{"clock": clock.monotonic, **k})
    model.REPLY_TO_CHILD = True
    model._featurecalls = lambda _q=Quiet(): _q
    cellwidth.set_ambiguous_wide(False)
    cases = build({"model": model, "clock": clock, "dia": kittyplaceholder.DIACRITICS}, args.fuzz, args.seed)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fp:
        fp.write('{"cases":[\n')
        fp.write(",\n".join(json.dumps(c, ensure_ascii=True, sort_keys=True, separators=(",", ":")) for c in cases))
        fp.write("\n]}\n")
    dumps = [s[1] for c in cases for s in c["steps"] if s[0] == "dump"]
    print(f"표본 {len(cases)} · 덤프 {len(dumps)}(배치 있는 것 {sum(bool(d['place']) for d in dumps)}) → {args.out} "
          f"({os.path.getsize(args.out) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()

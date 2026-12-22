#!/usr/bin/env python3
"""서버 `vt` 크레이트의 폭·결합·정규화 표를 파이썬에서 뽑아 Rust 소스로 굽는다.

# 왜 크레이트가 아니라 이 표인가

격자의 폭은 정본(`wcwidth` · `unicodedata`)이 정한다. Rust 크레이트는 유니코드 판이 달라
글자 몇 개에서 갈리고, 갈린 글자가 든 줄은 통째로 밀린다. 그래서 정본이 쓰는 표를 그대로
싣는다. 표가 정본과 같은지는 `crates/vt/tests/width_conformance.rs` 가 유니코드 전수로 잰다
(그 픽스처는 표가 아니라 정본 **함수**에서 뽑는다 — `gen_vt_tokens_fixture.py`).

# 무엇을 만드나

`crates/vt/src/width/tables.rs`:

  · `PROPS` — `(처음, 끝, 비트)`. 비트 0-1 = `wcwidth + 1`, 2 = 모호폭(선·블록 제외),
    3 = 앞 칸에 얹히는 글자(`nativescreen._attaches_to_previous`). 값이 2(폭 1 뿐)인 글자는 뺀다.
  · `COMBINING_CLASS` · `DECOMPOSE` · `COMPOSE` — NFC 재료(한글 음절은 산식이라 뺀다).

# 판

표의 판은 아래 두 상수다. 다른 판이 깔린 상자에서는 **못 뽑는다**(rc 3 —
`check_fixtures.py` 가 사유와 함께 건너뛴다). 판을 올릴 때는 `--repin` 으로 새 판을 확인하고
상수를 고친 뒤, 이 생성기와 `gen_vt_tokens_fixture.py` 를 함께 다시 돌린다.

    python3 scripts/gen_vt_width_tables.py [--pytmux ..] [--out …] [--repin]
"""

import argparse
import os
import pathlib
import sys
import unicodedata

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "vt" / "src" / "width" / "tables.rs"

#: 표를 뽑은 판. ⚠ `gen_char_widths.WCWIDTH_PIN`(GUI 픽스처 · 0.9.6)과 다르다 — 서버 표는
#: 지금 이 저장소의 파이썬 서버가 도는 상자의 판을 따른다.
WCWIDTH_PIN = "0.7.0"
UNIDATA_PIN = "15.0.0"
RC_WRONG_VERSION = 3

HANGUL = range(0xAC00, 0xD7A4)


def scalars():
    """서로게이트를 뺀 유니코드 전체."""
    yield from range(0xD800)
    yield from range(0xE000, 0x110000)


def wrong_version():
    """기준 판이 아니면 사유, 맞으면 None."""
    import wcwidth
    have = (wcwidth.__version__, unicodedata.unidata_version)
    if have == (WCWIDTH_PIN, UNIDATA_PIN):
        return None
    return (f"wcwidth {have[0]} · unidata {have[1]} 가 깔려 있다 — vt 폭 표는 "
            f"{WCWIDTH_PIN} · {UNIDATA_PIN} 기준이라 여기서는 못 뽑는다")


def runs(value, default):
    """`value(코드포인트)` 가 같은 연속 구간. `default` 인 구간은 뺀다."""
    out = []
    for o in scalars():
        v = value(o)
        if v == default:
            continue
        if out and out[-1][1] == o - 1 and out[-1][2] == v:
            out[-1][1] = o
        else:
            out.append([o, o, v])
    return out


def char_lit(o):
    return f"'\\u{{{o:X}}}'"


def render(cellwidth, nativescreen):
    from wcwidth import wcwidth

    def props(o):
        ch = chr(o)
        return ((wcwidth(ch) + 1)
                | (4 if cellwidth.is_ambiguous(ch) else 0)
                | (8 if nativescreen._attaches_to_previous(ch) else 0))

    prop_rows = runs(props, 2)
    ccc_rows = runs(lambda o: unicodedata.combining(chr(o)), 0)

    decomp, comp = [], []
    for o in scalars():
        ch = chr(o)
        if o in HANGUL:
            continue
        nfd = unicodedata.normalize("NFD", ch)
        if nfd != ch:
            decomp.append((o, nfd))
        spec = unicodedata.decomposition(ch)
        if not spec or spec.startswith("<"):
            continue
        pair = [int(x, 16) for x in spec.split()]
        # 합성 제외 글자는 NFC 가 되돌려 주지 않는다 — 정본에 물어서 거른다.
        if len(pair) == 2 and unicodedata.normalize("NFC", "".join(map(chr, pair))) == ch:
            comp.append((pair[0], pair[1], o))
    comp.sort()
    if len(prop_rows) < 300 or len(decomp) < 1500 or len(comp) < 800:
        raise SystemExit("뽑힌 표가 너무 작다 — 훑기가 헛돌았다")

    def table(name, ty, rows):
        lines, line = [], "   "
        for r in rows:
            if len(line) + len(r) + 2 > 100:
                lines.append(line)
                line = "   "
            line += " " + r + ","
        lines.append(line)
        return f"pub(super) static {name}: &[{ty}] = &[\n" + "\n".join(lines) + "\n];\n"

    return "\n".join([
        "//! 폭·결합·정규화 표. ⛔ 손으로 고치지 않는다 — `python3 scripts/gen_vt_width_tables.py`\n"
        f"//! 가 찍은 것이다(wcwidth {WCWIDTH_PIN} · unidata {UNIDATA_PIN}).\n",
        "/// `(처음, 끝, 비트)` — 비트 0-1 = wcwidth + 1 · 2 = 모호폭 · 3 = 앞 칸에 얹힘.\n"
        + table("PROPS", "(u32, u32, u8)",
                [f"(0x{a:X}, 0x{b:X}, {v})" for a, b, v in prop_rows]),
        "/// `(처음, 끝, 표준 결합 클래스)`.\n"
        + table("COMBINING_CLASS", "(u32, u32, u8)",
                [f"(0x{a:X}, 0x{b:X}, {v})" for a, b, v in ccc_rows]),
        "/// 끝까지 푼 표준 분해(한글 음절 제외).\n"
        + table("DECOMPOSE", "(char, &str)",
                [f"({char_lit(o)}, \"" + "".join(f"\\u{{{ord(c):X}}}" for c in s) + "\")"
                 for o, s in decomp]),
        "/// `(밑글자, 얹는 글자, 합친 글자)`(한글 음절 제외).\n"
        + table("COMPOSE", "(char, char, char)",
                [f"({char_lit(a)}, {char_lit(b)}, {char_lit(c)})" for a, b, c in comp]),
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--repin", action="store_true", help="판이 달라도 뽑는다(판을 올릴 때)")
    args = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")

    why = wrong_version()
    if why and not args.repin:
        print(why, file=sys.stderr)
        return RC_WRONG_VERSION
    sys.path.insert(0, os.fspath(args.pytmux.resolve()))
    from pytmuxlib import cellwidth, nativescreen  # noqa: E402

    text = render(cellwidth, nativescreen)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"{os.fspath(args.out)}: {len(text) / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

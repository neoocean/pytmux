#!/usr/bin/env python3
"""**OSC 8 링크** 픽스처 — 정본이 무엇을 와이어에 싣고 무엇을 여는가(pytmux-783).

# 무엇을 재나

1. **와이어** — 정본 서버(`model.Pane`)에 OSC 8 바이트를 먹여 `render(True)` 가 내는 행을 그대로
   싣는다. Rust 는 그 행을 받아 같은 칸에 같은 링크 범위를 짚어야 한다(`links_conformance.rs`).
   관문의 printf 가 첫 표본이다.
2. **허용 목록** — 정본 TUI 의 `links.is_openable` 이 주소마다 내는 답. Rust 의
   `base::spans::is_openable` 이 같은 답을 내야 한다. 두 구현이 갈리면 한 클라에서만 열리는
   주소가 생긴다 — 허용 목록에서 그 갈림은 곧 통로다.

    python3 scripts/gen_links_fixture.py [--pytmux ..]
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join("crates", "proto", "tests", "fixtures", "links.json")

# (이름, 패널 폭, 바이트). 경계 사례가 요점이다.
WIRE = [
    ("gate_printf", 20, b"a\x1b]8;;https://example.com\x1b\\x\x1b]8;;\x1b\\b"),
    ("sgr_reset_inside", 20, b"\x1b]8;id=1;https://x.dev/a\x07\x1b[31mR\x1b[0mN\x1b]8;;\x07 z"),
    ("wide_and_neighbour", 20, "\x1b]8;;https://x.dev/k\x1b\\한b\x1b]8;;https://x.dev/o\x1b\\c"
                               "\x1b]8;;\x1b\\".encode()),
    ("refused_scheme", 20, b"\x1b]8;;file:///etc/passwd\x1b\\https://x.dev/v\x1b]8;;\x1b\\"),
]

URLS = [
    "https://example.com", "http://x.dev/a", "https://", "http://",
    "file:///etc/passwd", "javascript:alert(1)", "vscode://x/y", "mailto:a@b.c",
    "ftp://h/f", "HTTPS://x.dev", "x.dev", "",
]


def _utf8_stdout():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(HERE, ".."))
    ap.add_argument("--out", default=os.path.join(HERE, OUT))
    args = ap.parse_args()

    sys.path.insert(0, os.path.abspath(args.pytmux))
    from pytmuxlib import cellwidth, links
    from pytmuxlib.model import Pane
    if cellwidth.ambiguous_wide():
        cellwidth.set_ambiguous_wide(False)

    wire = []
    for name, cols, data in WIRE:
        pane = Pane(-1, -1, cols, 2)
        pane.feed(data)
        rows, _cursor = pane.render(True)
        wire.append({"name": name, "cols": cols, "row": rows[0]})
    if not any("ln" in st for case in wire for _t, st in case["row"]):
        sys.exit("링크를 하나도 못 실었다 — 빈 결과는 통과가 아니라 고장이다")

    payload = {
        "_comment": "python3 scripts/gen_links_fixture.py 로 생성. 출처 = pytmuxlib/model.Pane"
                    ".render · pytmuxlib/links.is_openable. 손으로 고치지 말 것.",
        "wire": wire,
        "openable": [{"url": u, "ok": links.is_openable(u)} for u in URLS],
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"{args.out} — 와이어 {len(wire)}개 · 주소 {len(URLS)}개")


if __name__ == "__main__":
    main()

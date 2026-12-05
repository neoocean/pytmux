#!/usr/bin/env python3
"""콘텐츠 탭 키 표·스크롤 **답지** 생성기(pytmux-748).

정본 `pytmuxlib/clientcontent.py` 의 `CONTENT_KEYS`·`WHEEL_LINES`·`CONTENT_GLYPH` 와
`ContentState.apply` 를 **직접 import** 해 뜬다. Rust `proto::content` 의 같은 표·같은 스크롤
산수가 정본과 같은지 `crates/proto/tests/content_keys_conformance.rs` 가 잰다.

사용: python3 scripts/gen_content_keys.py [--out 경로]
출력: crates/proto/tests/fixtures/content_keys.json
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

from pytmuxlib import clientcontent  # noqa: E402

# (전체 접은 줄 수, 뷰포트 높이, 시작 자리) — 짧은 문서·긴 문서·끝 근처·뷰포트 1줄
SHAPES = [(0, 5, 0), (3, 5, 0), (40, 10, 0), (40, 10, 15), (40, 10, 30), (40, 10, 31), (7, 1, 3)]


def build():
    keys = {k: list(v) for k, v in clientcontent.CONTENT_KEYS.items()}
    cases = []
    for total, rows, start in SHAPES:
        for key, (action, arg) in clientcontent.CONTENT_KEYS.items():
            st = clientcontent.ContentState("about")
            st.lines = [[("x", "text")]] * total
            st.rows = rows
            st.scroll = start
            st.clamp()
            before = st.scroll
            st.apply(action, arg)
            cases.append({"key": key, "total": total, "rows": rows,
                          "start": before, "expect": st.scroll})
    return {
        "_comment": "python3 scripts/gen_content_keys.py 로 생성. 출처 = "
                    "pytmuxlib/clientcontent.py CONTENT_KEYS · ContentState.apply (pytmux-748).",
        "keys": keys,
        "wheel_lines": clientcontent.WHEEL_LINES,
        "glyph": clientcontent.CONTENT_GLYPH,
        "cases": cases,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        HERE, "..", "crates", "proto", "tests", "fixtures", "content_keys.json"))
    args = ap.parse_args()
    data = build()
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"{args.out}: 키 {len(data['keys'])} · 사례 {len(data['cases'])}")


if __name__ == "__main__":
    main()

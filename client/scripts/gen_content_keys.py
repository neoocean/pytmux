#!/usr/bin/env python3
"""콘텐츠 탭 키 표·스크롤 **답지** 생성기(pytmux-748).

키 표(`CONTENT_KEYS`·`WHEEL_LINES`·`CONTENT_GLYPH`)는 그 정본 표의 투영인 언어 중립 명세
`pytmuxlib/spec/surface_tables.json` 에서 읽고(`spec_tables()` · pytmux-779 슬라이스 8 —
`tests/test_spec_tables.py` 가 «명세 ↔ `clientcontent`» 을 대조한다), 스크롤 답지만 정본
`pytmuxlib/clientcontent.py` 의 `ContentState.apply` 를 **직접 불러** 뜬다(행동 탐침). Rust
`proto::content` 의 같은 표·같은 스크롤 산수가 정본과 같은지
`crates/proto/tests/content_keys_conformance.rs` 가 잰다.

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


def spec_tables(root=PYTMUX):
    """표 몫 — `pytmuxlib/spec/surface_tables.json` 만 읽는다(정본 import 없음 · pytmux-779)."""
    with open(os.path.join(root, "pytmuxlib", "spec", "surface_tables.json"),
              encoding="utf-8") as fp:
        doc = json.load(fp)
    return {"keys": {k: list(v) for k, v in doc["content_keys"].items()},
            "wheel_lines": doc["content_wheel_lines"],
            "glyph": doc["content_glyph"]}


def build():
    tables = spec_tables()
    keys = tables["keys"]
    cases = []
    for total, rows, start in SHAPES:
        for key, (action, arg) in keys.items():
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
        "wheel_lines": tables["wheel_lines"],
        "glyph": tables["glyph"],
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

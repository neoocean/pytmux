#!/usr/bin/env python3
"""정본 카탈로그의 **글 전수**(ko/en)를 픽스처로 뽑는다 (pytmux-595 · 말투).

GUI 가 스스로 쓴 한국어 문구는 두 규칙을 따른다(사람 결정 2026-11-12):

1. 정본에 **같은 뜻의 글**이 있으면 그 글을 **글자까지 그대로** 쓴다(영어 짝도 정본 en).
2. 정본에 없는 GUI 전용 글은 **합니다체**다.

둘을 Rust 가 재려면 정본 글이 손에 있어야 한다 — 그래서 정본 카탈로그 전수(코어 + 기능·클라
모듈 `register`)를 통째로 싣는다. `proto/tests/canon_phrase_conformance.rs` 가 읽는다:

- 확인 판 물음 · 빈 판 글 · 재시작 점검 머리줄 등 «정본 글 그대로» 자리가 정본 ko/en 과 같은가.
- GUI 카탈로그(`base/src/i18n/en_*.rs`)의 한국어 열쇠 가운데 해라체로 끝나는 것은 **정본 글일 때만**.

★ 언어 중립 명세만 읽는다(pytmux-779) — 파이썬 정본을 import 하지 않는다. 코어 카탈로그는
`pytmuxlib/spec/i18n_core.json`(정본 `i18n.py` 가 import 때 그것을 읽는다), 기능·클라 모듈이
`register` 로 더하는 글은 `pytmuxlib/spec/i18n_modules.json`(정본은 아직 각 모듈의 dict 이고
`tests/test_spec_tables.py` 가 «명세 ↔ 파이썬» 을 대조한다). 앞의 것 위에 뒤의 것을 덮어 얹으면
종전 «플러그인까지 로드한 `_CATALOG`» 와 같다.

    python3 scripts/gen_canon_phrases.py [--pytmux ..]
"""

import argparse
import json
import os
import sys

OUT = os.path.join("crates", "proto", "tests", "fixtures", "canon_phrases.json")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    spec = os.path.join(os.path.abspath(args.pytmux), "pytmuxlib", "spec")
    ko, en = {}, {}
    for name in ("i18n_core.json", "i18n_modules.json"):
        with open(os.path.join(spec, name), encoding="utf-8") as fp:
            doc = json.load(fp)
        ko.update(doc["ko"])
        en.update(doc["en"])
    if len(ko) < 300 or len(en) < 300:
        sys.exit(f"카탈로그가 너무 작다(ko {len(ko)} · en {len(en)}) — 명세가 비었거나 한쪽만 읽혔다")
    # `_comment` 글은 명세 이관 전 그대로 둔다 — 픽스처 바이트가 같아야 한다(pytmux-779 관문).
    payload = {
        "_comment": "python3 scripts/gen_canon_phrases.py 로 생성. 출처 = 정본 pytmuxlib/i18n.py "
                    "카탈로그(플러그인 register 포함)의 ko/en 전수.",
        "ko": ko,
        "en": en,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1, sort_keys=True)
        fp.write("\n")
    print(f"ko {len(ko)} · en {len(en)} → {args.out}")


if __name__ == "__main__":
    main()

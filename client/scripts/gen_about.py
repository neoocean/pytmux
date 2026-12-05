#!/usr/bin/env python3
"""`about` 문서 지음새 **답지** 생성기(pytmux-743).

정본 `pytmuxlib/about.py` 의 `doc()` 를 **직접 import** 해 고정 입력으로 ko/en 두 언어의
블록 목록을 뜬다. Rust `proto` 의 같은 함수가 같은 절 차례·이름·문구를 내는지
`crates/proto/tests/about_conformance.rs`(pytmux-746)가 잰다.

사용: python3 scripts/gen_about.py [--out 경로]
출력: crates/proto/tests/fixtures/about.json
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

from pytmuxlib import about, i18n  # noqa: E402

# 고정 입력 — 설치 상태·시각·LICENSE 판에 흔들리지 않는다.
DATA = {
    "app": {"name": "pytmux", "author": "Woojin Kim", "email": "me@woojinkim.org",
            "website": "https://pytmux.woojinkim.org/",
            "source": "https://github.com/neoocean/pytmux", "license": "MIT",
            "copyright": "Copyright (c) 2026 Woojin Kim",
            "license_text": "MIT License\n\nCopyright (c) 2026 Woojin Kim\n\n"
                            "Permission is hereby granted."},
    "server": {"version": "p4:12345", "uptime": 93784.0, "pid": 4242,
               "python": "3.12.0", "platform": "Linux-x86_64"},
    "deps": [
        {"name": "textual", "version": "1.0.0", "license": "MIT", "optional": False},
        {"name": "wcwidth", "version": "0.2.13", "license": "MIT", "optional": False},
        {"name": "pywinpty", "version": None, "license": None, "optional": True},
    ],
}
CLIENT = {"version": "p4:12345",
          "build": "pytmux (Textual) · Linux-x86_64 · python 3.12.0",
          "uptime": 61.0}


def build():
    cases = {}
    saved = i18n.get_locale()
    try:
        for loc in i18n.LOCALES:
            i18n.set_locale(loc)
            cases[loc] = about.doc(DATA, CLIENT, i18n.t)
    finally:
        i18n.set_locale(saved)
    if not any(b["type"] == "heading" for b in cases["ko"]):
        sys.exit("about.doc 가 제목을 못 냈다")
    return {
        "_comment": "python3 scripts/gen_about.py 로 생성. 출처 = "
                    "pytmuxlib/about.py doc() (pytmux-743).",
        "data": DATA, "client_info": CLIENT, "docs": cases,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        HERE, "..", "crates", "proto", "tests", "fixtures", "about.json"))
    args = ap.parse_args()
    data = build()
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"{args.out}: 언어 {len(data['docs'])}")


if __name__ == "__main__":
    main()

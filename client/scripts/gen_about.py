#!/usr/bin/env python3
"""콘텐츠 탭 문서 지음새 **답지** 생성기 — `about`(pytmux-743) · `release-note`(pytmux-843).

정본 `pytmuxlib/about.py` 의 `doc()` 를 **직접 import** 해 고정 입력으로 ko/en 두 언어의
블록 목록을 뜬다. Rust `proto` 의 같은 함수가 같은 절 차례·이름·문구를 내는지
`crates/proto/tests/about_conformance.rs`(pytmux-746)가 잰다.

같은 자리에서 `pytmuxlib/releasenotes.py` 의 `doc()` 답지도 뜬다(`release_notes_conformance.rs`).
생성기를 따로 두지 않은 까닭: 정본에 기대는 생성기 수는 래칫이다(`tests/test_spec_generator_ratchet.py`
· pytmux-779) — 콘텐츠 탭 문서는 한 부류라 한 생성기가 둘 다 뜬다. 릴리스 노트 입력은 실제 피드가
아니라 **고정 자료**다(피드는 날마다 자라 픽스처가 매일 낡는다) — 불신 모양(불·상한 넘는·음수 depth ·
비문자열 글 · 제어문자 · 상한 넘는 길이 · dict 아닌 판)을 일부러 싣는다.

사용: python3 scripts/gen_about.py [--out 경로] [--release-notes-out 경로]
출력: crates/proto/tests/fixtures/about.json · crates/proto/tests/fixtures/release_notes.json
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

from pytmuxlib import about, i18n, releasenotes  # noqa: E402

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

# release-note 고정 입력(pytmux-843).
RN_DATA = {
    "site": "https://pytmux.woojinkim.org/changes",
    "versions": [
        {
            "date": "2026-12-07",
            "label": "월요일",
            "links": [
                {
                    "text": "pytmux zip ⬇",
                    "url": "https://example.invalid/a.zip"
                },
                {
                    "text": "pytmux-gui.zip ⬇",
                    "url": "https://example.invalid/b.zip"
                }
            ],
            "items": [
                {
                    "text": "[구조] 첫 항목",
                    "depth": 0
                },
                {
                    "text": "하위",
                    "depth": 1
                },
                {
                    "text": "하위의 하위",
                    "depth": 2
                },
                {
                    "text": "둘째 항목 — 두 칸 폭 글자 한글",
                    "depth": 0
                }
            ],
            "notes": []
        },
        {
            "date": "2026-06-03",
            "label": "",
            "links": [],
            "items": [
                {
                    "text": "불 depth\u001b[31m",
                    "depth": True
                },
                {
                    "text": "너무 깊다",
                    "depth": 99
                },
                {
                    "text": "음수",
                    "depth": -2
                },
                {
                    "text": 12345,
                    "depth": 0
                },
                {
                    "text": {
                        "a": 1
                    },
                    "depth": 1
                },
                {
                    "text": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
                    "depth": 0
                }
            ],
            "notes": [
                "덧말\n둘째 줄",
                7
            ]
        },
        {
            "date": "2026-06-02",
            "label": "화요일 · pytmux 탄생 🌱",
            "items": [
                {
                    "text": "pytmux 첫 구현.",
                    "depth": 0
                }
            ],
            "notes": [
                "2026-06-02 가 pytmux 의 첫 커밋입니다."
            ]
        },
        "not a dict"
    ]
}
RN_EMPTY = {
    "versions": [],
    "site": ""
}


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


def build_release_notes():
    cases, empty = {}, {}
    saved = i18n.get_locale()
    try:
        for loc in i18n.LOCALES:
            i18n.set_locale(loc)
            cases[loc] = releasenotes.doc(RN_DATA, None, i18n.t)
            empty[loc] = releasenotes.doc(RN_EMPTY, None, i18n.t)
    finally:
        i18n.set_locale(saved)
    if not any(b["type"] == "heading" for b in cases["ko"]):
        sys.exit("releasenotes.doc 가 제목을 못 냈다")
    return {
        "_comment": "python3 scripts/gen_about.py 로 생성. 출처 = "
                    "pytmuxlib/releasenotes.py doc() (pytmux-843).",
        "data": RN_DATA, "docs": cases, "empty_data": RN_EMPTY, "empty_docs": empty,
    }


def _write(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"{path}: 언어 {len(data['docs'])}")


def main():
    fixtures = os.path.join(HERE, "..", "crates", "proto", "tests", "fixtures")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(fixtures, "about.json"))
    ap.add_argument("--release-notes-out", default=os.path.join(fixtures, "release_notes.json"))
    args = ap.parse_args()
    _write(args.out, build())
    _write(args.release_notes_out, build_release_notes())


if __name__ == "__main__":
    main()

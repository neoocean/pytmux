#!/usr/bin/env python3
"""콘텐츠 탭 문서 지음새 **답지** 생성기 — `about`(pytmux-743) · `release-note`(pytmux-843) ·
한정 마크다운(pytmux-844).

정본 `pytmuxlib/about.py` 의 `doc()` 를 **직접 import** 해 고정 입력으로 ko/en 두 언어의
**마크다운 텍스트**와, 그것을 `pytmuxlib/mdtext.py::fold` 로 폭 다섯(`WIDTHS`)에서 접은 줄을 뜬다. Rust `proto` 의 같은 함수가 같은 절 차례·이름·문구를 내는지
`crates/proto/tests/about_conformance.rs`(pytmux-746)가 잰다.

같은 자리에서 `pytmuxlib/releasenotes.py` 의 `doc()` 답지도 뜬다(`release_notes_conformance.rs`).
생성기를 따로 두지 않은 까닭: 정본에 기대는 생성기 수는 래칫이다(`tests/test_spec_generator_ratchet.py`
· pytmux-779) — 콘텐츠 탭 문서는 한 부류라 한 생성기가 둘 다 뜬다. 릴리스 노트 입력은 실제 피드가
아니라 **고정 자료**다(피드는 날마다 자라 픽스처가 매일 낡는다) — 불신 모양(불·상한 넘는·음수 depth ·
비문자열 글 · 제어문자 · 상한 넘는 길이 · dict 아닌 판)을 일부러 싣는다.

마크다운 문법 자체의 답지(`markdown.json`)도 여기서 뜬다 — 문법 사례(굵게·코드·링크·escape·표·목록·
코드 블록·불신 모양)를 폭 몇 개에서 접은 줄. 접은 줄 = `[[글, 역할, 주소|null], …]`.

사용: python3 scripts/gen_about.py [--out 경로] [--release-notes-out 경로] [--markdown-out 경로]
출력: crates/proto/tests/fixtures/{about,release_notes,markdown}.json
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

from pytmuxlib import about, i18n, mdtext, releasenotes  # noqa: E402

# 접기 폭 — 좁은 패널(표 줄임·글자 단위 자름)부터 넓은 창까지.
WIDTHS = (8, 20, 40, 80, 120)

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
                    "text": "[구조] 첫 항목 set x 안내",
                    "md": "**\\[구조\\]** 첫 항목 `set x` [안내](https://pytmux.woojinkim.org/guide/gui)",
                    "depth": 0
                },
                {
                    "text": "하위",
                    "md": "하위\n# 줄바꿈은 블록이 못 된다\u001b[0m",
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
            "notes": ["덧말 **굵게**", "둘째 덧말"],
            "notes_md": ["덧말 **굵게**", {"x": 1}]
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


def _lines(md):
    """마크다운 → 폭마다 접은 줄(JSON 모양)."""
    return {str(w): [[list(seg) for seg in ln] for ln in mdtext.fold(md, w)] for w in WIDTHS}


def build():
    docs, folds = {}, {}
    saved = i18n.get_locale()
    try:
        for loc in i18n.LOCALES:
            i18n.set_locale(loc)
            docs[loc] = about.doc(DATA, CLIENT, i18n.t)
            folds[loc] = _lines(docs[loc])
    finally:
        i18n.set_locale(saved)
    if docs["ko"].count("\n# ") < 4:
        sys.exit("about.doc 가 제목을 못 냈다")
    return {
        "_comment": "python3 scripts/gen_about.py 로 생성. 출처 = "
                    "pytmuxlib/about.py doc() (pytmux-743 · 마크다운 pytmux-844).",
        "data": DATA, "client_info": CLIENT, "docs": docs, "folds": folds,
    }


def build_release_notes():
    docs, empty, folds = {}, {}, {}
    saved = i18n.get_locale()
    try:
        for loc in i18n.LOCALES:
            i18n.set_locale(loc)
            docs[loc] = releasenotes.doc(RN_DATA, None, i18n.t)
            empty[loc] = releasenotes.doc(RN_EMPTY, None, i18n.t)
            folds[loc] = _lines(docs[loc])
    finally:
        i18n.set_locale(saved)
    if not docs["ko"].startswith("# "):
        sys.exit("releasenotes.doc 가 제목을 못 냈다")
    return {
        "_comment": "python3 scripts/gen_about.py 로 생성. 출처 = "
                    "pytmuxlib/releasenotes.py doc() (pytmux-843 · 마크다운 pytmux-844).",
        "data": RN_DATA, "docs": docs, "folds": folds, "empty_data": RN_EMPTY, "empty_docs": empty,
    }


# 한정 마크다운 문법 사례(pytmux-844) — 정본 `mdtext` 가 무엇을 어떻게 접는지의 답지.
MD_CASES = [
    "plain text",
    "a **b** `c` [d](https://x.org/) <mailto:e@f.g> h",
    "a ** b",
    "**open bold only",
    "`` empty code and `unclosed",
    "[a](javascript x) [b](c d) [e]() [f](g <ftp://x> <https://a b>",
    "[](https://x.org/) [a\\]b](https://x.org/)",
    "\\*not\\* \\`code\\` \\[x\\](y) \\<z\\> \\| \\\\ \\# \\- \\_ \\+",
    "# 제목 **굵게** `코드`",
    "###### 여섯",
    "####### 일곱은 제목이 아니다",
    "#붙은 것도 아니다",
    "---\n***\n___\n----",
    "- 하나\n  - 둘\n    - 셋\n      - 넷\n        - 다섯은 넷으로\n* 별\n+ 더하기\n-붙음\n-",
    "- " + "가나다 " * 12,
    "x" * 50,
    "      - 가나",
    "한글 " * 30,
    "| | |\n|---|---|\n| 이름 | **값** |\n| 주소 | <https://x.org/> |\n| 긴 | " + "v " * 40 + "|",
    "| a | b |\n|---|---|\n| " + "x" * 30 + " | `y\\|z` |\n| 짧은 |",
    "| a | b | c |\n| :--- | :-: | ---: |\n| 1 | 2 | 3 | 4 |",
    "| a |\n| b |",
    "|a|b|\n|--|--|\n|가|나|",
    "```\n**not bold** [x](https://x.org/)\n ``` 안 닫힘\n```\n뒤",
    "```\n" + "y" * 30 + "\n안 닫힌 블록",
    "앞\r\n뒤\n\n\n끝\n",
    "  들여 쓴 문단  **굵게**   여러 칸  ",
    "[" * 40 + "`" * 3 + "*" * 40,
]


def build_markdown():
    cases = [{"md": md, "folds": _lines(md)} for md in MD_CASES]
    esc = ["a*b", "**x**", "`c`", "[a](https://x.org/)", "<https://x.org/>", "a|b",
           "# 제목 아님", "- 목록 아님", "  - 들여 쓴 목록 아님", "  ---", "   # x", "+ x", "_x", "\\", "C:\\path\\*", "줄\n바꿈\t탭"]
    return {
        "_comment": "python3 scripts/gen_about.py 로 생성. 출처 = pytmuxlib/mdtext.py (pytmux-844).",
        "widths": list(WIDTHS), "cases": cases,
        "escape": [{"in": x, "out": mdtext.escape(x)} for x in esc],
        "code_line": [{"in": x, "out": mdtext.code_line(x)} for x in ("```x", "a```", " ```")],
    }


def _write(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"{path}: {'사례 ' + str(len(data['cases'])) if 'cases' in data else '언어 ' + str(len(data['docs']))}")


def main():
    fixtures = os.path.join(HERE, "..", "crates", "proto", "tests", "fixtures")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(fixtures, "about.json"))
    ap.add_argument("--release-notes-out", default=os.path.join(fixtures, "release_notes.json"))
    ap.add_argument("--markdown-out", default=os.path.join(fixtures, "markdown.json"))
    args = ap.parse_args()
    _write(args.out, build())
    _write(args.release_notes_out, build_release_notes())
    _write(args.markdown_out, build_markdown())


if __name__ == "__main__":
    main()

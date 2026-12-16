#!/usr/bin/env python3
"""입력 소스 ID → 한/영 판정 답지 생성기(pytmux-590).

정본 `pytmuxlib/ime/oskbd.py` 의 `is_korean`·`parse_fcitx5`·`parse_ibus`·`win32_source_id`
를 **직접 호출**한다. GUI 는 같은 판정을 `base::ime_source` 로 하고(OS 에 묻는 것만 gui `ime.rs`),
둘이 같은 답을 내는지 `proto/tests/ime_source_conformance.rs` 가 잰다.

사용: python3 scripts/gen_ime_source.py [--out 경로]
출력: crates/proto/tests/fixtures/ime_source.json
"""
import argparse
import importlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

oskbd = importlib.import_module("pytmuxlib.ime.oskbd")

SOURCE_IDS = [
    "com.apple.keylayout.ABC",
    "com.apple.keylayout.US",
    "com.apple.inputmethod.Korean.2SetKorean",
    "com.apple.inputmethod.Korean.390Sebulshik",
    "com.apple.inputmethod.Kotoeri.RomajiTyping.Japanese",
    "org.youknowone.inputmethod.Gureum.han2",
    "org.youknowone.inputmethod.Gureum.han3final",
    "org.youknowone.inputmethod.Gureum.qwerty",
    "windows.ime.hangul",
    "windows.ime.latin",
    "fcitx5:hangul",
    "fcitx5:keyboard-us",
    "ibus:hangul",
    "ibus:xkb:us::eng",
    "HANGUL",
    "",
]

FCITX5_OUTPUTS = ["hangul\n", "keyboard-us\n", "", "\n  \n", "  hangul  \nextra\n"]
IBUS_OUTPUTS = ["hangul\n", "xkb:us::eng\n", "", "\n"]

# 윈도 IMM (열림, 변환모드) — pytmux-837 실측값 포함(0x9 = 닫혔는데 NATIVE 가 남은 Alt+Tab 직후,
# 0xfbb = 같은 왕복 뒤 열린 채 돌아온 값).
WIN32_IMM = [(0, 0x0), (1, 0x0), (1, 0x1), (0, 0x1), (0, 0x9), (1, 0x9), (1, 0xfbb), (0, 0xfbb)]


def selection_cases():
    abc = "com.apple.keylayout.ABC"
    us = "com.apple.keylayout.US"
    korean = "com.apple.inputmethod.Korean.2SetKorean"
    japanese = "com.apple.inputmethod.Kotoeri.RomajiTyping.Japanese"
    for mode, current, remembered, candidates in (
        ("ko", korean, None, []),
        ("en", korean, us, [abc, us]),
        ("en", korean, us, [japanese, abc]),
        ("en", japanese, japanese, [japanese]),
        ("en", korean, korean, [korean, abc]),
        ("ko", abc, None, [abc, korean]),
        ("ko", abc, korean, ["org.youknowone.inputmethod.Gureum.han2", korean]),
        ("en", None, None, [japanese, "windows.ime.latin"]),
        ("ko", abc, None, []),
        ("invalid", korean, korean, [korean]),
    ):
        action, sid = oskbd.select_source(mode, current, remembered, candidates)
        yield dict(mode=mode, current=current, remembered=remembered, candidates=candidates,
                   action=action, id=sid)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        HERE, "..", "crates", "proto", "tests", "fixtures", "ime_source.json"))
    args = ap.parse_args(argv)
    out = {
        "selection": list(selection_cases()),
        "is_korean": [{"id": s, "korean": oskbd.is_korean(s)} for s in SOURCE_IDS]
        + [{"id": None, "korean": oskbd.is_korean(None)}],
        "fcitx5": [{"out": o, "id": oskbd.parse_fcitx5(o)} for o in FCITX5_OUTPUTS],
        "ibus": [{"out": o, "id": oskbd.parse_ibus(o)} for o in IBUS_OUTPUTS],
        "win32": [{"open": bool(o), "conversion": c, "id": oskbd.win32_source_id(o, c)}
                  for o, c in WIN32_IMM],
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

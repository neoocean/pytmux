#!/usr/bin/env python3
"""Claude 프롬프트 직접 선택(pytmux-853)·직접 편집(pytmux-855)의 키 표를 GUI 픽스처로 옮긴다.

표의 정본은 언어 중립 스펙 `pytmuxlib/spec/claude_prompt_sel.json` 하나다 — 정본 클라·서버
(`pytmuxlib/claude/promptsel.py`)가 import 때 읽고, GUI 는 이 사본을 **런타임에** 읽는다
(`crates/proto/src/prompt_sel.rs` 의 `include_str!`). 엔진은 서버에 한 벌이라 GUI 가 맞출 것은
«키 → 걸음 이름» · 설정 낱말 · 능력 낱말뿐이다.

    python3 scripts/gen_claude_prompt_sel.py [--pytmux ..] [--out …]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PYTMUX = HERE.parent.parent
DEFAULT_OUT = HERE.parent / "crates" / "proto" / "tests" / "fixtures" / "claude_prompt_sel.json"


def collect(pytmux_root: pathlib.Path) -> dict:
    spec = pytmux_root / "pytmuxlib" / "spec" / "claude_prompt_sel.json"
    doc = json.loads(spec.read_text(encoding="utf-8"))
    return {
        "_comment": "생성물 — client/scripts/gen_claude_prompt_sel.py 가 스펙 "
                    "claude_prompt_sel.json 에서 옮긴다. 손으로 고치지 말 것.",
        "cap": doc["cap"],
        "settings": doc["settings"],
        "keys": doc["keys"],
        "ctrl_a": doc["ctrl_a"],
        "copy": doc["copy"],
        # 직접 편집 M2(pytmux-855) — 선택이 있을 때 편집 연산이 되는 키 · 되돌리기 키 · action · 회신.
        "edit": {k: v for k, v in doc["edit"].items() if k != "_comment"},
        # 직접 편집 M3(pytmux-859) — 입력박스 안 마우스 몸짓 이름 · 클릭의 몸짓 · 더블클릭 창.
        "mouse": {k: v for k, v in doc["mouse"].items() if k != "_comment"},
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    data = collect(args.pytmux)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{args.out}: 키 {len(data['keys'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Claude 프롬프트 편집 키 번역 표를 GUI 픽스처로 옮긴다(pytmux-851).

표의 정본은 언어 중립 스펙 `pytmuxlib/spec/claude_edit_keys.json` 하나다 — 정본 클라
(`pytmuxlib/claude/editkeys.py`)가 import 때 읽고, GUI 는 이 사본을 **런타임에** 읽는다
(`crates/proto/src/claude_edit.rs` 의 `include_str!`). 그래서 목적지를 바꾸는 자리는 스펙 한 곳이고
(M0-측정 pytmux-850 이 확정하면 그 JSON 만 고친다), 이 생성기가 사본을 맞춘다.

바이트는 여기서 안 뜬다 — 두 클라가 같은 바이트를 보내는지는 `gen_key_grid.py` 의 `claude_edit`
칸(정본 `on_key` 의 판정 + 인코더를 실제로 부른다)과 `key_bytes_conformance.rs` 가 잰다.

    python3 scripts/gen_claude_edit_keys.py [--pytmux ..] [--out …]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PYTMUX = HERE.parent.parent
DEFAULT_OUT = HERE.parent / "crates" / "proto" / "tests" / "fixtures" / "claude_edit_keys.json"


def collect(pytmux_root: pathlib.Path) -> dict:
    spec = pytmux_root / "pytmuxlib" / "spec" / "claude_edit_keys.json"
    doc = json.loads(spec.read_text(encoding="utf-8"))
    return {
        "_comment": "생성물 — client/scripts/gen_claude_edit_keys.py 가 스펙 "
                    "claude_edit_keys.json 에서 옮긴다. 손으로 고치지 말 것.",
        "menu_rows_above": doc["menu_rows_above"],
        "groups": doc["groups"],
        "rows": [{k: r[k] for k in ("from", "to", "group", "measured")} for r in doc["rows"]],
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
    print(f"{args.out}: 줄 {len(data['rows'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

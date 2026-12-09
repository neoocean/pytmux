#!/usr/bin/env python3
"""서버 능력 광고 픽스처 — 정본 서버가 hello 직후 보내는 `server_caps` 프레임(pytmux-865).

# 왜 필요한가

서버는 hello 를 받으면 «내가 아는 action·능력» 을 첫 프레임으로 한 번 알린다(계약 =
`pytmuxlib/protocol.py` 의 «서버 능력 광고» 주석). 우리는 그것으로 `server_knows` 를 답한다 —
옛 서버에 새 action 을 보내 사용자의 키가 조용히 사라지지 않게.

그 프레임을 Rust 쪽에서 손으로 흉내 내면 «서버가 실제로 무엇을 싣나» 와 «우리가 무엇을 읽나» 가
조용히 갈린다(칸 이름 하나만 달라도 우리는 언제나 «옛 서버» 로 읽는다). 적합성 시험
(`server_caps_conformance.rs`)이 이 픽스처를 실제 와이어 프레임으로 읽는다.

# 어떻게 뽑나 — 정본 import 없이 언어 중립 스펙만 (pytmux-779 래칫)

프레임 = `{"t": 스펙 type, "actions": 명령표 ∪ 직접 action (이름순), "caps": 스펙 caps (이름순)}`.
명령표는 `pytmuxlib/spec/surface_tables.json` 의 `command_dispositions`(= `servercmd._CMD_TABLE` ·
`tests/test_spec_tables.py` 가 대조), 나머지는 `pytmuxlib/spec/server_caps.json` 이다. 이렇게 지은
프레임이 정본 `serverio.server_caps_msg()` 와 **바이트까지 같은지**는 파이썬 쪽
`tests/test_server_caps.py` 가 잰다 — 그래서 이 픽스처는 서버가 실제로 싣는 그 프레임이다.

    python3 scripts/gen_server_caps.py [--pytmux ..]
"""

import argparse
import json
import os
import sys

OUT = os.path.join("crates", "proto", "tests", "fixtures", "server_caps.json")


def _spec(root, name):
    with open(os.path.join(root, "pytmuxlib", "spec", name), encoding="utf-8") as fp:
        return json.load(fp)


def build(root):
    """스펙 두 장에서 서버가 싣는 프레임을 짓는다(정본 `serverio.server_caps_msg` 와 같은 규칙)."""
    table = _spec(root, "surface_tables.json")["command_dispositions"]
    caps = _spec(root, "server_caps.json")
    if not table:
        sys.exit("명세의 command_dispositions 가 비었다 — 빈 결과는 통과가 아니라 고장이다")
    return {"t": caps["type"],
            "actions": sorted(set(table) | set(caps["direct_actions"])),
            "caps": sorted(caps["caps"])}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()

    root = os.path.abspath(args.pytmux)
    if not os.path.isdir(root):
        sys.exit(f"pytmux 저장소를 못 찾았다: {root}")
    frame = build(root)
    view_lacks_field = _spec(root, "server_caps.json")["view_lacks_field"]
    payload = {
        "_comment": "python3 scripts/gen_server_caps.py 로 생성. hello 직후 첫 프레임 = 정본 "
                    "serverio.server_caps_msg() (같음은 tests/test_server_caps.py 가 잰다). 출처 = "
                    "spec/surface_tables.json 의 command_dispositions ∪ spec/server_caps.json. "
                    "계약 = protocol.py «서버 능력 광고».",
        "frame": frame,
        # 원격 보기의 실효 능력(pytmux-875) — 서버가 원격 보기 클라의 status 에 싣는 칸 이름.
        # 정본 = protocol.VIEW_LACKS_FIELD(스펙 server_caps.json 의 view_lacks_field).
        "view_lacks_field": view_lacks_field,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    print(f"{args.out} — action {len(frame['actions'])}개 · 능력 낱말 {len(frame['caps'])}개")


if __name__ == "__main__":
    main()

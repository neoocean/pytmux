#!/usr/bin/env python3
"""비율의 **의미 등급** 어휘를 정본에서 뽑는다(pytmux-419 ⑥).

# 왜 이 표가 필요한가

정본 토큰 팝업의 `[기간]` 탭은 `5h%`·`1w%` 칸을 비율에 따라 초록·노랑·빨강으로
칠한다(≥50 주의 · ≥80 위험 — 상태줄 한도 배지와 같은 임계). 그 **눈금**은
`usagehead.pct_level` 한 벌이 쥐고, 소켓을 건너는 것은 색이 아니라 **이름**이다
(색을 실으면 서버가 UI 를 알게 된다 — 설계 §10 위험표).

남은 위험은 **어휘가 갈리는 것**이다: 정본이 등급을 하나 더 내면(예: `warn2`) 클라의
표에 없는 이름이 오고, 그 칸은 조용히 **기본색**으로 뜬다 — 예외도 로그도 없다.
`pytmux-16`(ime 배지가 `primary` 를 몰라 안 보였다)이 정확히 그 부류였다. 그래서
어휘를 여기서 뽑아 `crates/proto/src/celltag_tests.rs` 가 전수를 잰다.

# 무엇을 읽나 (pytmux-779)

언어 중립 스펙 `pytmuxlib/spec/pct_levels.json` **만** 읽는다 — 정본(`usagehead`)을
import 하지도, 그 소스를 AST 로 걷지도 않는다. 정본 `usagehead.PCT_LEVELS`·`PCT_WARN`·
`PCT_CRIT` 도 같은 파일을 읽어 만든다. 종전에 여기 있던 「선언과 `pct_level` 이 실제로
내는 이름이 어긋나면 떨어뜨린다」 가드는 정본 쪽 시험으로 옮겼다 —
`tests/test_spec_tables.py::test_pct_levels_canon_equals_spec` 가 `pct_level` 을 **실제로
돌려** 낸 이름·눈금이 스펙과 같은지 잰다(소스 걷기보다 강하다: 갈래를 어떻게 적든 잡힌다).

⛔ **0건이면 실패**다. 빈 표를 내면 소비자 쪽 오라클이 "빈 것 == 빈 것"으로 통과한다.

    python3 scripts/gen_pct_levels.py [--pytmux ..] [--print]
"""

import argparse
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "proto" / "tests" / "fixtures" / "pct_levels.json"

SPEC = ("pytmuxlib", "spec", "pct_levels.json")


def collect(pytmux_root: pathlib.Path) -> dict:
    path = pytmux_root.joinpath(*SPEC)
    doc = json.loads(path.read_text(encoding="utf-8"))
    levels = list(doc.get("levels") or ())
    if not levels:
        raise SystemExit(f"{path.name}: levels 가 비었다")
    if len(set(levels)) != len(levels):
        raise SystemExit(f"{path.name}: levels 에 겹치는 이름이 있다({levels})")
    warn, crit = doc.get("warn_at"), doc.get("crit_at")
    if not isinstance(warn, int) or not isinstance(crit, int) or not 0 < warn < crit:
        raise SystemExit(f"{path.name}: 눈금을 못 읽었다(warn_at={warn} crit_at={crit})")
    # 차례는 **낮은 것부터**다 — 소비자가 등급의 대소를 이 차례로 잰다.
    return {"levels": levels, "warn_at": warn, "crit_at": crit}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--print", action="store_true", help="파일 대신 표준출력으로")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    data = collect(args.pytmux)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.print:
        sys.stdout.write(text)
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{os.fspath(args.out)}: 등급 {len(data['levels'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

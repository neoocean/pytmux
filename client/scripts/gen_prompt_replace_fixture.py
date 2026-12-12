#!/usr/bin/env python3
"""프롬프트 «통째 대체» 픽스처(pytmux-854) — 언어 중립 스펙을 GUI 대조 표로 옮긴다.

# 무엇을 고정하나

작성창 적용이 자식(Claude Code) 입력칸을 비우는 바이트(`End`×M · `Ctrl+U`×N · `DEL`×글자 수)
와, 적용 뒤 재긁기 한 번의 판정(`ok`·`pending`·`unknown`)이다. 두 클라가 **같은 바이트**를
보내야 한다(pytmux-185 — 같은 기능은 같게 군다). 줄 수 → `End`·`Ctrl+U` 횟수 규칙·상한·글자 수
(바이트가 아니다)·줄 끝 공백 무시 집합이 한쪽만 바뀌면 GUI 에서만 잔여가 남거나 거짓 경보가 뜬다.

# 무엇을 읽나 (pytmux-779)

언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` **만** 읽는다 — 정본(`promptreplace`)을
import 하지 않는다. 정본은 같은 파일에서 상수를 읽고, 정본이 스펙의 사례를 그대로 내는지는
`tests/test_compose_prompt.py::test_prompt_replace_canon_equals_spec` 가 **실제로 돌려** 잰다.
GUI 쪽은 `crates/proto/tests/prompt_replace_conformance.rs` 가 이 픽스처로 잰다.

⛔ **사례가 0건이면 실패**다. 빈 표를 내면 소비자 쪽 오라클이 "빈 것 == 빈 것"으로 통과한다.

    python3 scripts/gen_prompt_replace_fixture.py [--pytmux ..]
"""

import argparse
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PYTMUX = HERE.parent
DEFAULT_OUT = HERE / "crates" / "proto" / "tests" / "fixtures" / "prompt_replace.json"

SPEC = ("pytmuxlib", "spec", "prompt_replace.json")

KEYS = ("end", "ctrl_u", "del", "ends_extra", "max_ends", "kills_per_line", "kills_extra",
        "max_kills", "verify_deadline_ms", "paste_placeholder", "ws")

EXACT_KEYS = ("action", "msg", "ops", "ok", "changed", "reasons", "guard_ms")   # pytmux-857
STAGE_KEYS = ("max_bytes", "settle_ms")      # pytmux-861 결함 A — 단계 비우기
HINT_KEYS = ("prefix", "suffix")             # pytmux-861 결함 B — 빈 칸 안내 글자


def collect(pytmux_root: pathlib.Path) -> dict:
    path = pytmux_root.joinpath(*SPEC)
    doc = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in KEYS if k not in doc]
    if missing:
        raise SystemExit(f"{path.name}: 값이 없다 {missing}")
    clear = list(doc.get("clear_cases") or ())
    verdict = list(doc.get("verdict_cases") or ())
    if not clear or not verdict:
        raise SystemExit(f"{path.name}: 사례가 비었다(clear {len(clear)} · verdict {len(verdict)})")
    exact = doc.get("exact")
    if not isinstance(exact, dict) or not exact.get("reasons"):
        raise SystemExit(f"{path.name}: 정확 채널(exact) 칸이 없다 — pytmux-857")
    stage, hint = doc.get("stage"), doc.get("empty_hint")
    stage_cases = list(doc.get("stage_cases") or ())
    if not isinstance(stage, dict) or not isinstance(hint, dict) or not stage_cases:
        raise SystemExit(f"{path.name}: 단계 비우기(stage · stage_cases)·안내 글자(empty_hint) 칸이 "
                         f"없다 — pytmux-861")
    out = {k: doc[k] for k in KEYS}
    out["exact"] = {k: exact[k] for k in EXACT_KEYS}
    out["stage"] = {k: stage[k] for k in STAGE_KEYS}
    out["empty_hint"] = {k: hint[k] for k in HINT_KEYS}
    out["clear_cases"] = clear
    out["verdict_cases"] = verdict
    out["stage_cases"] = stage_cases
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    payload = {
        "_comment": "python3 scripts/gen_prompt_replace_fixture.py 로 생성. 원천은 언어 중립 스펙 "
                    "pytmuxlib/spec/prompt_replace.json 이고, 정본 promptreplace.py 가 그 사례를 "
                    "그대로 내는지는 정본 쪽 시험이 잰다.",
    }
    payload.update(collect(args.pytmux.resolve()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    text = text.replace("\u00a0", "\\u00a0").replace("\u3000", "\\u3000")
    with open(args.out, "w", encoding="utf-8") as fp:
        fp.write(text + "\n")
    print(f"{args.out} — 비우기 {len(payload['clear_cases'])}개 · "
          f"판정 {len(payload['verdict_cases'])}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())

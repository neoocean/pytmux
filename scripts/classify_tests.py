#!/usr/bin/env python3
"""시험 파일을 «어떻게 서버를 재는가» 로 셋으로 나누고 비율 표를 낸다(pytmux-780 ①).

  (가) 소켓만 — 서버를 **별 프로세스**로 띄우고 와이어·CLI 로만 잰다(`tests/blackbox*.py` 하니스).
       서버 구현이 바뀌어도(리팩터·언어 이전) 그대로 쓸 수 있는 안전망이다.
  (나) 서버를 띄우되 내부를 들여다봄 — 서버를 프로세스 안에서 띄우거나(`running_server`·
       `server_only`·`Server(`·`run_server`) 별 프로세스로 띄우고도 `pytmuxlib` 내부를 import 한다.
  (다) 프로세스 안 단위 — 서버를 안 띄운다. 하위 분류: `ui`(Textual pilot·`make_app`) ·
       `meta`(게이트·정적/AST 검사·러너·스크립트 — pytmuxlib 를 import 하지 않음) · `unit`(나머지).

판정은 **AST** 로만 한다(시험을 import 하지 않는다 — 부작용 없음). 휴리스틱이라 경계에서 틀릴 수
있다: 헬퍼 안에서 서버를 띄우는 시험(`harness` 밖의 자기 헬퍼)은 그 헬퍼 이름이 아래 `_INPROC_NAMES`
에 없으면 (다)로 떨어진다. 그래서 (가)의 정의는 일부러 **좁게** 잡았다 — 블랙박스 하니스를 쓰고,
`pytmuxlib`·`pytmux`(루트 모듈)를 import 하지 않고, 프로세스 안 서버 이름을 하나도 안 부르는 파일.

    python scripts/classify_tests.py            # 비율 표
    python scripts/classify_tests.py --files    # 분류별 파일 목록까지
    python scripts/classify_tests.py --json     # 기계용

래칫: `tests/test_blackbox_ratchet.py` 가 (가) 의 수가 줄면 운다.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")

#: 별 프로세스 블랙박스 하니스 모듈(시험이 import 하면 «서버를 소켓 너머에 둔다»).
BLACKBOX_MODULES = {"blackbox", "blackbox_cmd"}
#: 서버를 **프로세스 안에서** 띄우는 이름들.
_INPROC_NAMES = {"running_server", "server_only", "run_server", "Server", "_serve_in_process"}
#: Textual 클라 시험의 신호.
_UI_NAMES = {"make_app", "run_test", "pilot", "build_client_app", "run_client"}

LABELS = {"ga": "(가) 소켓만", "na": "(나) 서버+내부", "da": "(다) 프로세스 안"}


def _imports(tree) -> set:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(a.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
            for a in node.names:
                out.add(f"{node.module}.{a.name}")
    return out


def _names(tree) -> set:
    """쓰인 이름·속성 이름 전부(`harness.running_server` → `running_server` 도 든다)."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.alias):
            out.add((node.asname or node.name).split(".")[-1])
    return out


def classify_file(path: str) -> dict:
    with open(path, encoding="utf-8", errors="replace") as f:
        src = f.read()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # 시험 파일의 SyntaxWarning(잘못된 이스케이프)은 잡음
            tree = ast.parse(src, filename=path)
    except SyntaxError as e:
        return {"cls": "da", "sub": "meta", "why": [f"구문 오류 {e.lineno}"]}
    imps = _imports(tree)
    names = _names(tree)
    internal = sorted(i for i in imps if i == "pytmux" or i.startswith("pytmux.")
                      or i == "pytmuxlib" or i.startswith("pytmuxlib"))
    blackbox = sorted(m for m in BLACKBOX_MODULES if m in imps or any(i.startswith(m + ".") for i in imps))
    inproc = sorted(_INPROC_NAMES & names)
    ui = sorted(_UI_NAMES & names)
    why = []
    if blackbox:
        why.append("하니스 " + ",".join(blackbox))
    if inproc:
        why.append("프로세스 안 서버 " + ",".join(inproc))
    if internal:
        why.append("내부 import " + ",".join(sorted({i.split(".")[0] if i.startswith("pytmux.") else
                                                     ".".join(i.split(".")[:2]) for i in internal}))[:120])
    if blackbox and not internal and not inproc:
        return {"cls": "ga", "sub": "", "why": why}
    if inproc or blackbox:
        return {"cls": "na", "sub": "", "why": why}
    if ui:
        return {"cls": "da", "sub": "ui", "why": why + ["UI " + ",".join(ui)]}
    if not internal:
        return {"cls": "da", "sub": "meta", "why": why or ["pytmuxlib import 없음"]}
    return {"cls": "da", "sub": "unit", "why": why}


def classify(root: str = ROOT) -> dict:
    """`{파일명: {cls, sub, why}}` — `tests/test_*.py` 전부."""
    tdir = os.path.join(root, "tests")
    out = {}
    for n in sorted(os.listdir(tdir)):
        if n.startswith("test_") and n.endswith(".py"):
            out[n] = classify_file(os.path.join(tdir, n))
    return out


def counts(result: dict) -> dict:
    c = {"ga": 0, "na": 0, "da": 0, "da.ui": 0, "da.meta": 0, "da.unit": 0}
    for v in result.values():
        c[v["cls"]] += 1
        if v["cls"] == "da":
            c["da." + v["sub"]] += 1
    c["total"] = len(result)
    return c


def table(result: dict) -> str:
    c = counts(result)
    tot = c["total"] or 1
    lines = ["| 분류 | 파일 수 | 비율 |", "|---|---:|---:|"]
    for k in ("ga", "na", "da"):
        lines.append(f"| {LABELS[k]} | {c[k]} | {100 * c[k] / tot:.1f}% |")
    for k, lab in (("da.ui", "  └ UI(Textual pilot)"), ("da.unit", "  └ 단위"),
                   ("da.meta", "  └ 메타(게이트·정적 검사·러너)")):
        lines.append(f"| {lab} | {c[k]} | {100 * c[k] / tot:.1f}% |")
    lines.append(f"| 합계 | {c['total']} | 100% |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="시험 파일 (가)/(나)/(다) 분류")
    ap.add_argument("--files", action="store_true", help="분류별 파일 목록")
    ap.add_argument("--json", action="store_true", help="JSON 출력")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 콘솔 cp1252 에서 한글 표가 죽지 않게
        except (AttributeError, ValueError):
            pass
    res = classify()
    if a.json:
        json.dump({"counts": counts(res), "files": res}, sys.stdout, ensure_ascii=False, indent=1)
        print()
        return 0
    print(table(res))
    if a.files:
        for k in ("ga", "na", "da"):
            items = [n for n, v in res.items() if v["cls"] == k]
            print(f"\n## {LABELS[k]} — {len(items)}")
            for n in items:
                v = res[n]
                sub = f" [{v['sub']}]" if v["sub"] else ""
                print(f"- {n[5:-3]}{sub} — {'; '.join(v['why'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

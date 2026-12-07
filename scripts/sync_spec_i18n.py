#!/usr/bin/env python3
"""파이썬 정본에 아직 사는 i18n 몫을 언어 중립 명세로 다시 뜬다 (pytmux-779 슬라이스 6).

코어 카탈로그(`pytmuxlib/spec/i18n_core.json`)는 명세가 **정본**이라 여기서 안 건드린다 — 고칠
때는 그 JSON 을 직접 고친다. 아래 둘은 정본이 아직 파이썬 쪽이고 명세는 그 투영이다:

  · `pytmuxlib/spec/i18n_modules.json` — i18n.py 밖 모듈(clientutil·clientdiag·기능 패키지)이
    import 때 `i18n.register` 로 더하는 글(코어와 값이 다른 줄만 · 열쇠 정렬).
  · `pytmuxlib/spec/setting_values.json` — 설정 표(`SETTINGS` + `TOOL_SETTINGS`)가 화면에
    내보내는 값 낱말과 재시작 발효 줄.

모듈 쪽 글을 고쳤으면 `tests/test_spec_tables.py` 가 운다 — 그때 이것을 `--write` 로 돌리고
`python3 client/scripts/check_fixtures.py --write` 로 픽스처를 따라 맞춘다.

    python3 scripts/sync_spec_i18n.py           # 다르면 rc 1 (쓰지 않는다)
    python3 scripts/sync_spec_i18n.py --write
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "pytmuxlib", "spec")

MODULES_COMMENT = (
    "pytmux-779 · i18n.py 밖 모듈(clientutil·clientdiag·기능 패키지)이 import 때 i18n.register 로 "
    "더하는 글 — 코어 명세 i18n_core.json 위에 덮어 얹으면 정본 전체 카탈로그가 된다. "
    "정본은 아직 각 모듈의 파이썬 dict 이고, tests/test_spec_tables.py 가 둘을 대조한다.")
VALUES_COMMENT = (
    "pytmux-779 · 설정 표(clientutil.SETTINGS + TOOL_SETTINGS)의 투영 — 화면에 오는 값 낱말 전부"
    "(bool 은 on/off)와 재시작 발효 줄. 정본은 아직 설정 표이고 tests/test_spec_tables.py 가 대조한다.")


def build():
    os.environ.pop("NO_COLOR", None)
    sys.path.insert(0, ROOT)
    from pytmuxlib import i18n
    from pytmuxlib import clientdiag, clientutil, features  # noqa: F401 (import 때 register)
    features.import_all()
    with open(os.path.join(SPEC, "i18n_core.json"), encoding="utf-8") as fp:
        core = json.load(fp)
    mods = {"_comment": MODULES_COMMENT}
    for loc in ("ko", "en"):
        mods[loc] = {k: v for k, v in sorted(i18n._CATALOG[loc].items())
                     if core[loc].get(k) != v}
    rows = list(clientutil.SETTINGS) + list(clientutil.TOOL_SETTINGS)
    used = set()
    for s in rows:
        if s.get("type") == "bool":
            used.update(("on", "off"))
        used.update(s.get("choices", ()))
    values = {"_comment": VALUES_COMMENT, "used_values": sorted(used),
              "restart_keys": sorted(s["key"] for s in rows if s.get("restart"))}
    return {"i18n_modules.json": mods, "setting_values.json": values}


def render(doc):
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    stale = []
    for name, doc in build().items():
        path = os.path.join(SPEC, name)
        text = render(doc)
        with open(path, encoding="utf-8", newline="") as fp:
            cur = fp.read()
        if cur == text:
            continue
        stale.append(name)
        if args.write:
            with open(path, "w", encoding="utf-8", newline="\n") as fp:
                fp.write(text)
    verb = "썼다" if args.write else "낡았다"
    print(f"{verb}: {stale}" if stale else "명세가 정본과 같다")
    return 1 if stale and not args.write else 0


if __name__ == "__main__":
    sys.exit(main())

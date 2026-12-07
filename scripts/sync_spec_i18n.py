#!/usr/bin/env python3
"""파이썬 정본에 아직 사는 i18n 몫을 언어 중립 명세로 다시 뜬다 (pytmux-779 슬라이스 6).

코어 카탈로그(`pytmuxlib/spec/i18n_core.json`)는 명세가 **정본**이라 여기서 안 건드린다 — 고칠
때는 그 JSON 을 직접 고친다. 아래 둘은 정본이 아직 파이썬 쪽이고 명세는 그 투영이다:

  · `pytmuxlib/spec/i18n_modules.json` — i18n.py 밖 모듈(clientutil·clientdiag·기능 패키지)이
    import 때 `i18n.register` 로 더하는 글(코어와 값이 다른 줄만 · 열쇠 정렬).
  · `pytmuxlib/spec/setting_values.json` — 설정 표(`SETTINGS` + `TOOL_SETTINGS`)가 화면에
    내보내는 값 낱말과 재시작 발효 줄.
  · `pytmuxlib/spec/categories.json` — 화면을 나누는 분류 표(명령·설정의 카테고리, 메뉴
    낱줄·그룹·최상위 차례 + 도구 표 `TOOL_*`). 이름은 i18n 이 아니지만 «정본이 아직 파이썬인
    명세 투영» 을 한 자리에서 다시 뜨려고 여기 둔다(슬라이스 7).

모듈 쪽 글이나 분류 표를 고쳤으면 `tests/test_spec_tables.py` 가 운다 — 그때 이것을 `--write` 로 돌리고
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
CATEGORIES_COMMENT = (
    "pytmux-779 · 화면을 나누는 분류 표의 투영 — clientutil 의 COMMANDS·SETTINGS·SETTINGS_CATS·"
    "MENU_* 와 tooltable 의 TOOL_* (차례 그대로). 정본은 아직 파이썬 표이고 "
    "tests/test_spec_tables.py 가 대조한다. client/scripts/gen_categories.py 가 이것만 읽는다.")


def categories(cu):
    """분류 표 투영 — `gen_categories.py` 가 쓰는 칸만, 정본의 차례 그대로.

    파생(첫 등장 차례 · '키' 앞 끼우기 · 영어 표기)은 생성기 몫이다 — 여기는 날 표만 싣는다.
    """
    return {
        "_comment": CATEGORIES_COMMENT,
        "commands": [[name, cat] for name, _desc, cat in cu.COMMANDS],
        "tool_commands": [[name, desc, cat] for name, desc, cat in cu.TOOL_COMMANDS],
        "tool_noarg": sorted(cu.TOOL_NOARG),
        "settings": [[s["key"], s["cat"]] for s in cu.SETTINGS],
        "settings_cats": list(cu.SETTINGS_CATS),
        "tool_settings": [{"key": s["key"], "cat": s["cat"], "type": s.get("type", ""),
                           "values": list(s.get("values", []))} for s in cu.TOOL_SETTINGS],
        "tool_settings_cats": list(cu.TOOL_SETTINGS_CATS),
        "menu_items": [[key, label] for key, label in cu.MENU_ITEMS],
        "menu_toggles": sorted(cu.MENU_TOGGLES),
        "menu_groups": {g: list(keys) for g, keys in cu.MENU_GROUPS.items()},
        "menu_toplevel": list(cu.MENU_TOPLEVEL),
        "menu_group_labels": dict(cu.MENU_GROUP_LABELS),
        "tool_menu_items": [[key, label] for key, label in cu.TOOL_MENU_ITEMS],
    }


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
    return {"i18n_modules.json": mods, "setting_values.json": values,
            "categories.json": categories(clientutil)}


def render(doc):
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def render_rows(doc):
    """표 모양 명세용 — 줄(행) 하나가 한 줄이라 사람이 diff 로 읽기 쉽다(값은 같은 JSON)."""
    def one(v):
        return json.dumps(v, ensure_ascii=False)
    parts = []
    for k, v in doc.items():
        if isinstance(v, list) and v and all(isinstance(x, (list, dict)) for x in v):
            body = ",\n  ".join(one(x) for x in v)
            parts.append(f" {one(k)}: [\n  {body}\n ]")
        elif isinstance(v, dict) and v:
            body = ",\n  ".join(f"{one(a)}: {one(b)}" for a, b in v.items())
            parts.append(f" {one(k)}: {{\n  {body}\n }}")
        else:
            parts.append(f" {one(k)}: {one(v)}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


RENDER = {"categories.json": render_rows}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    stale = []
    for name, doc in build().items():
        path = os.path.join(SPEC, name)
        text = RENDER.get(name, render)(doc)
        cur = None
        if os.path.exists(path):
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

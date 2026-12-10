"""언어 중립 스펙 `pytmuxlib/spec/{box_bits,key_bytes,notice_levels,pct_levels,row_tags,i18n_core,
i18n_modules,setting_values,categories,surface_tables}.json` (pytmux-779 슬라이스 3·4·5·6·7·8).

정본 모듈 상수가 스펙 JSON 과 같고(값·순서), GUI 픽스처 이름·값이 스펙에서 나온다는 것을 잰다.
"""

import json
import os
import subprocess
import sys
import textwrap

import harness  # noqa: F401  (경로 설정)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FX = os.path.join(ROOT, "client", "crates", "proto", "tests", "fixtures")


def _spec(name):
    with open(os.path.join(ROOT, "pytmuxlib", "spec", name), encoding="utf-8") as fp:
        return json.load(fp)


def _fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as fp:
        return json.load(fp)


async def test_box_bits_canon_equals_spec():
    from pytmuxlib import clientutil
    spec = _spec("box_bits.json")["bits"]
    assert clientutil._BOX_BITS == spec and list(clientutil._BOX_BITS) == list(spec)
    assert len(spec) == 11
    assert clientutil._BOX_REV[0b1111] == "┼"
    assert _fx("box_chars.json")["bits"] == spec


async def test_key_bytes_canon_equals_spec():
    from pytmuxlib import clientutil
    spec = _spec("key_bytes.json")["keys"]
    assert list(clientutil.SPECIAL) == list(spec)
    assert all(isinstance(v, bytes) for v in clientutil.SPECIAL.values())
    assert {k: list(v) for k, v in clientutil.SPECIAL.items()} == spec
    assert len(spec) == 38
    assert _fx("key_bytes.json") == dict(sorted(spec.items()))


async def test_notice_levels_canon_equals_spec():
    from pytmuxlib import clientnotices as cn
    doc = _spec("notice_levels.json")
    assert cn.SEVERITIES == tuple(doc["severities"])
    assert cn.DEFAULT_SEVERITY == doc["default"]
    assert cn._SPEC == doc["levels"]
    assert len(cn.SEVERITIES) == 4
    fx = _fx("notice_levels.json")
    assert [r["name"] for r in fx["levels"]] == doc["severities"]
    for r in fx["levels"]:
        lv = doc["levels"][r["name"]]
        assert (r["symbol"], r["theme"], r["dismissable"]) == (lv["sym"], lv["theme"], lv["dismissable"])
        assert r["auto_close_ms"] == int(round(lv["secs"] * 1000))


async def test_pct_levels_canon_equals_spec():
    """정본 `usagehead` 의 눈금·어휘가 스펙과 같고, `pct_level` 이 **실제로** 그 눈금대로 판정한다.

    생성기(`gen_pct_levels.py`)는 이제 스펙만 읽으므로 «함수가 선언과 다른 이름을 낸다» 를
    잡던 AST 가드가 여기로 옮겨 왔다 — 소스를 걷지 않고 함수를 돌려 잰다.
    """
    from pytmuxlib.claude import usagehead as uh
    doc = _spec("pct_levels.json")
    levels, warn, crit = doc["levels"], doc["warn_at"], doc["crit_at"]
    assert uh.PCT_LEVELS == tuple(levels) and len(levels) == 3
    assert (uh.PCT_WARN, uh.PCT_CRIT) == (warn, crit)
    # 함수가 내는 이름 전부 == 스펙 어휘(빈 문자열 = 값 없음 · 등급 아님).
    seen = {uh.pct_level(x / 2) for x in range(0, 2 * 150 + 1)}
    assert seen == set(levels), seen
    # 눈금 경계: 낮은 것부터의 차례 그대로 넘어간다.
    lo, mid, hi = levels
    assert uh.pct_level(warn - 0.01) == lo and uh.pct_level(warn) == mid
    assert uh.pct_level(crit - 0.01) == mid and uh.pct_level(crit) == hi
    assert uh.pct_level(None) == "" and uh.pct_level("x") == ""
    fx = _fx("pct_levels.json")
    assert fx == {"levels": levels, "warn_at": warn, "crit_at": crit}


async def test_row_tags_canon_equals_spec():
    """정본 화면 셋(mdir·ncd·claude)이 실제로 칠하는 색이 명세 `row_tags.json` 과 같다.

    생성기(`gen_row_tags.py`)는 명세만 읽으므로, 정본 쪽 상수를 명세 밖에서 고치면 여기서 운다.
    """
    from rich.color import Color
    from pytmuxlib.mdir import rowtag
    from pytmuxlib.mdir import screen as mdir
    from pytmuxlib.ncd import screen as ncd
    from pytmuxlib.claude import screens as cc
    doc = _spec("row_tags.json")
    tags, rich_names = doc["tags"], doc["rich_names"]

    def hx(style):
        return style.color.get_truecolor().hex

    got = {t: hx(st) for t, st in mdir._TAG_STYLES.items()}
    got["cwd"] = hx(ncd._CWD)
    assert cc._ACTIVE_SESSION_COLOR == rich_names["active"]
    got["active"] = Color.parse(cc._ACTIVE_SESSION_COLOR).get_truecolor().hex
    assert got == tags, {k: (got.get(k), tags.get(k)) for k in set(got) | set(tags)
                         if got.get(k) != tags.get(k)}
    # 서버가 싣는 판정 어휘(rowtag.TAGS · ncd 의 cwd 포함) 전부에 명세가 색을 갖는다.
    assert set(rowtag.TAGS) <= set(tags), set(rowtag.TAGS) - set(tags)
    # 확장자별 색(줄 태그 아님)도 명세의 태그 색에서 나온다.
    assert mdir._EXT_COLORS["exe"] == tags["exe"] and mdir._EXT_COLORS["com"] == tags["com"]
    assert {mdir._EXT_COLORS[e] for e in ("bat", "btm", "cmd", "sh")} == {tags["script"]}
    assert _fx("row_tags.json") == {"tags": dict(sorted(tags.items()))}


# ── i18n 카탈로그(슬라이스 6) ────────────────────────────────────────────────
# 정본 `_CATALOG` 은 프로세스 전역이고 다른 시험(`test_i18n` 등)이 `register` 로 덧붙인다 —
# 그래서 새 프로세스에서 정본이 import 때 짓는 카탈로그만 떠서 잰다.
_CATALOG_PROBE = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    os.environ.pop("NO_COLOR", None)
    from pytmuxlib import i18n
    core = {loc: list(i18n._CATALOG[loc].items()) for loc in ("ko", "en")}
    # 코어 밖에서 register 하는 정본 모듈 + 기능 전부(종전 생성기가 싣던 그대로).
    from pytmuxlib import clientdiag, clientutil, features
    features.import_all()
    full = {loc: dict(i18n._CATALOG[loc]) for loc in ("ko", "en")}
    sys.stdout.write(json.dumps({"core": core, "full": full}))
""")


def _catalog_probe():
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    out = subprocess.run([sys.executable, "-c", _CATALOG_PROBE, ROOT], capture_output=True,
                         text=True, encoding="utf-8", env=env, timeout=180)
    assert out.returncode == 0, f"탐침이 죽었다:\n{out.stderr}"
    return json.loads(out.stdout)


def _merged_spec():
    core, mods = _spec("i18n_core.json"), _spec("i18n_modules.json")
    return {loc: {**core[loc], **mods[loc]} for loc in ("ko", "en")}


async def test_i18n_catalog_canon_equals_spec():
    """정본 카탈로그 == 명세(`i18n_core.json` 위에 `i18n_modules.json`).

    · 코어: `i18n.py` 가 import 때 짓는 카탈로그가 `i18n_core.json` 과 값·순서까지 같다
      (코어 글의 값 정본은 그 JSON 이다 — `i18n.py` 에 리터럴을 다시 들이면 여기서 운다).
    · 모듈 몫: 기능·클라 모듈이 `register` 로 더한 뒤의 전체 카탈로그에서 코어와 다른 줄만
      추린 것이 `i18n_modules.json` 과 같다 — 모듈 쪽 dict 의 글 하나만 고쳐도 운다.
    생성기(`gen_canon_phrases.py`·`gen_setting_labels.py`)는 명세만 읽으므로 이 시험이 둘을 잇는다.
    """
    got = _catalog_probe()
    core = _spec("i18n_core.json")
    for loc in ("ko", "en"):
        assert [k for k, _ in got["core"][loc]] == list(core[loc]), f"{loc} 코어 열쇠 순서"
        assert dict(got["core"][loc]) == core[loc], loc
    assert len(core["ko"]) >= 300 and set(core["ko"]) == set(core["en"])
    assert set(core["notes"]) <= set(core["ko"]), "notes 가 없는 열쇠를 가리킨다"
    mods = _spec("i18n_modules.json")
    for loc in ("ko", "en"):
        full, base = got["full"][loc], core[loc]
        delta = {k: v for k, v in full.items() if base.get(k) != v}
        diff = {k: (delta.get(k), mods[loc].get(k)) for k in set(delta) | set(mods[loc])
                if delta.get(k) != mods[loc].get(k)}
        assert not diff, (f"{loc}: 정본 모듈 register 와 spec/i18n_modules.json 이 갈렸다 "
                          f"(정본, 명세) {dict(list(diff.items())[:5])} — 모듈 글을 고쳤으면 "
                          f"`python3 scripts/sync_spec_i18n.py --write` 뒤 "
                          f"`python3 client/scripts/check_fixtures.py --write`")
        assert list(mods[loc]) == sorted(mods[loc])
    # 기능 몫이 실제로 실려 있다(빠지면 설정 판의 Claude 줄이 통째로 사라진다).
    # (종전 예 `setting.claude-settings` 는 pytmux-882 에서 그 팝업과 함께 걷었다.)
    assert "setting.claude-auto-yes" in mods["ko"]


async def test_i18n_fixtures_equal_spec():
    merged = _merged_spec()
    fx = _fx("canon_phrases.json")
    assert fx["ko"] == merged["ko"] and fx["en"] == merged["en"]
    sl = _fx("setting_labels.json")
    for loc in ("ko", "en"):
        for pre, field in (("setting.", "setting_"), ("setval.", "setval_")):
            want = {k[len(pre):]: v for k, v in merged[loc].items() if k.startswith(pre)}
            assert sl[field + loc] == want, field + loc
    vals = _spec("setting_values.json")
    assert sl["used_values"] == vals["used_values"]
    assert sl["restart_keys"] == vals["restart_keys"]


async def test_setting_values_canon_equals_spec():
    """설정 표(정본 `clientutil.SETTINGS` + `TOOL_SETTINGS`)의 투영 == `setting_values.json`."""
    from pytmuxlib import clientutil as cu
    rows = list(cu.SETTINGS) + list(cu.TOOL_SETTINGS)
    used = set()
    for s in rows:
        if s.get("type") == "bool":
            used.update(("on", "off"))
        used.update(s.get("choices", ()))
    doc = _spec("setting_values.json")
    assert doc["used_values"] == sorted(used), (set(used) ^ set(doc["used_values"]),
                                                "python3 scripts/sync_spec_i18n.py --write")
    assert doc["restart_keys"] == sorted(s["key"] for s in rows if s.get("restart"))
    assert {"on", "off"} <= used and doc["restart_keys"]


# ── 분류 표(슬라이스 7) ─────────────────────────────────────────────────────
async def test_categories_canon_equals_spec():
    """정본 분류 표(`clientutil` 의 COMMANDS·SETTINGS·SETTINGS_CATS·MENU_* + `tooltable` 의
    TOOL_*) 투영 == `spec/categories.json` — 값과 **차례** 모두.

    생성기(`gen_categories.py`)는 명세만 읽으므로, 정본 표에서 줄 하나의 카테고리·차례·라벨만
    바꿔도 여기서 운다. 투영은 다시 뜨는 스크립트와 **같은 함수**를 쓰지 않고 여기서 따로
    짓는다 — 같은 함수면 그 함수의 실수가 양쪽에 똑같이 들어가 대조가 공허해진다.
    """
    from pytmuxlib import clientutil as cu
    doc = _spec("categories.json")
    assert doc["commands"] == [[n, c] for n, _d, c in cu.COMMANDS]
    assert doc["tool_commands"] == [list(r) for r in cu.TOOL_COMMANDS]
    assert doc["tool_noarg"] == sorted(cu.TOOL_NOARG)
    assert doc["settings"] == [[s["key"], s["cat"]] for s in cu.SETTINGS]
    assert doc["settings_cats"] == list(cu.SETTINGS_CATS)
    assert doc["tool_settings"] == [
        {"key": s["key"], "cat": s["cat"], "type": s.get("type", ""),
         "values": list(s.get("values", s.get("choices", [])))} for s in cu.TOOL_SETTINGS]
    assert doc["tool_settings_cats"] == list(cu.TOOL_SETTINGS_CATS)
    assert doc["menu_items"] == [list(r) for r in cu.MENU_ITEMS]
    assert doc["menu_toggles"] == sorted(cu.MENU_TOGGLES)
    assert list(doc["menu_groups"]) == list(cu.MENU_GROUPS)
    assert doc["menu_groups"] == {g: list(k) for g, k in cu.MENU_GROUPS.items()}
    assert doc["menu_toplevel"] == list(cu.MENU_TOPLEVEL)
    assert list(doc["menu_group_labels"].items()) == list(cu.MENU_GROUP_LABELS.items())
    assert doc["tool_menu_items"] == [list(r) for r in cu.TOOL_MENU_ITEMS]
    # 투영이 실제로 실려 있다(빈 표는 통과가 아니라 고장).
    assert len(doc["commands"]) >= 50 and len(doc["settings"]) >= 20
    assert doc["tool_commands"] and doc["tool_settings"]
    # 다시 뜨는 스크립트와 이 대조가 같은 투영을 말한다(스크립트 쪽 칸이 빠지면 운다).
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import sync_spec_i18n
    finally:
        sys.path.remove(os.path.join(ROOT, "scripts"))
    assert sync_spec_i18n.categories(cu) == doc


async def test_categories_fixture_follows_spec():
    """픽스처 `categories.json` 의 날 표 칸이 명세에서 나온다(파생 칸은 check_fixtures 가 바이트로 잰다)."""
    doc, fx = _spec("categories.json"), _fx("categories.json")
    assert fx["menu_toplevel"] == doc["menu_toplevel"]
    assert fx["menu_order"] == [k for k, _l in doc["menu_items"]]
    assert fx["plugin_commands"] == [{"name": n, "desc": d, "cat": c}
                                     for n, d, c in doc["tool_commands"]]
    assert fx["settings_order"] == ([k for k, _c in doc["settings"]]
                                    + [s["key"] for s in doc["tool_settings"]])


# ── 혼합 생성기의 표 몫(슬라이스 8 · 사용자 결정 2026-12-08) ────────────────────
async def test_surface_tables_canon_equals_spec():
    """정본 표(`clientutil`·`keymap`·`clientcontent`·`servercmd`) 투영 == `spec/surface_tables.json`
    — 값과 **차례** 모두. 혼합 생성기 여덟이 표 몫을 이 명세에서 읽으므로, 정본 표에서 줄 하나만
    바꿔도 여기서 운다. 투영은 다시 뜨는 스크립트와 따로 짓는다(같은 함수면 대조가 공허하다).
    """
    from pytmuxlib import clientcontent, clientutil as cu, keymap, servercmd
    doc = _spec("surface_tables.json")

    def lists(v):  # 튜플 → 리스트(깊이 전부) — JSON 이 튜플을 모른다
        if isinstance(v, (list, tuple)):
            return [lists(x) for x in v]
        if isinstance(v, dict):
            return {k: lists(x) for k, x in v.items()}
        return v

    assert doc["commands"] == [list(r) for r in cu.COMMANDS]
    assert doc["prefix_keys"] == [list(r) for r in cu.PREFIX_KEYS]
    assert doc["esc_mode_keys"] == [list(r) for r in cu.ESC_MODE_KEYS]
    assert doc["settings"] == [lists(dict(s)) for s in cu.SETTINGS]
    assert [list(r) for r in doc["settings"]] == [list(s) for s in cu.SETTINGS], "칸 차례"
    assert doc["set_option_names"] == list(cu._SET_OPTION_NAMES)
    assert list(doc["set_option_choices"].items()) == [
        (k, list(v)) for k, v in cu.SET_OPTION_CHOICES.items()]
    assert list(doc["command_arghist"].items()) == list(cu.COMMAND_ARGHIST.items())
    assert list(doc["command_options"]) == list(cu.COMMAND_OPTIONS)
    assert doc["command_options"] == lists({c: [dict(s) for s in v]
                                            for c, v in cu.COMMAND_OPTIONS.items()})
    assert list(doc["jamo"].items()) == list(cu._JAMO.items())
    assert list(doc["mac_opt_number_row"].items()) == list(cu.MAC_OPT_NUMBER_ROW.items())
    assert list(doc["named_keys"].items()) == list(keymap._NAMED_KEYS.items())
    assert list(doc["content_keys"].items()) == [
        (k, list(v)) for k, v in clientcontent.CONTENT_KEYS.items()]
    assert doc["content_wheel_lines"] == clientcontent.WHEEL_LINES
    assert doc["content_glyph"] == clientcontent.CONTENT_GLYPH
    assert doc["disposition_kinds"] == [servercmd.FULL, servercmd.HANDLED, servercmd.DYNAMIC]
    assert doc["command_dispositions"] == {a: d for a, (_f, d) in servercmd._CMD_TABLE.items()}
    assert list(doc["command_dispositions"]) == sorted(doc["command_dispositions"])
    # 투영이 실제로 실려 있다(빈 표는 통과가 아니라 고장).
    for key in ("commands", "prefix_keys", "esc_mode_keys", "settings", "set_option_names",
                "set_option_choices", "command_arghist", "command_options", "jamo",
                "mac_opt_number_row", "named_keys", "content_keys", "command_dispositions"):
        assert doc[key], key
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import sync_spec_i18n
    finally:
        sys.path.remove(os.path.join(ROOT, "scripts"))
    assert sync_spec_i18n.surface_tables(cu, keymap, clientcontent, servercmd) == doc, (
        "python3 scripts/sync_spec_i18n.py --write")


def _gen(name):
    """`client/scripts/<name>.py` 를 모듈로 싣는다(`main()` 은 안 돈다)."""
    import importlib.util
    path = os.path.join(ROOT, "client", "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location("_spec_gen_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_surface_tables_fixtures_follow_spec():
    """혼합 생성기마다 `spec_tables()`(명세만 읽는 표 몫)가 낸 값 == 픽스처의 그 칸.

    정본 ↔ 명세는 위 시험이, 생성기가 그 몫을 정본 대신 `spec_tables()` 로 짓는지는
    `test_spec_generator_ratchet.TABLES_FROM_SPEC` 가 잰다 — 여기는 그 사이(명세 ↔ 픽스처)다.
    """
    cs = _gen("gen_client_surface_fixture").spec_tables(ROOT)
    fx = _fx("client_surface.json")
    assert cs and all(fx[k] == v for k, v in cs.items()), [k for k, v in cs.items() if fx[k] != v]

    disp, kinds = _gen("gen_command_fixture").spec_tables(ROOT)
    fx = _fx("commands.json")["dispositions"]
    assert disp and all(fx[a] == d for a, d in disp.items())
    assert set(fx.values()) <= set(kinds)

    ck = _gen("gen_content_keys").spec_tables(ROOT)
    fx = _fx("content_keys.json")
    assert {k: fx[k] for k in ck} == ck and {c["key"] for c in fx["cases"]} == set(ck["keys"])

    pa = _gen("gen_prompt_args").spec_tables(ROOT)
    fx = _fx("prompt_args.json")
    assert {k: fx[k] for k in pa} == pa

    rows = _gen("gen_setting_effects").spec_tables(ROOT)
    fx = _fx("setting_effects.json")
    assert fx["rows"] == [{"key": d["key"], "type": d["type"], "backend": d.get("backend", "")}
                          for d in rows]
    assert set(fx["defaults"]) == {d["key"] for d in rows}

    cg = _gen("gen_config_grammar_fixture").spec_tables(ROOT)
    assert _fx("config_grammar.json")["named_key_table"] == cg["named_key_table"]

    sk = _gen("gen_session_keys_fixture").spec_tables(ROOT)
    fx = _fx("session_keys.json")
    assert {k: fx[k] for k in sk} == sk

    sc = _gen("gen_screen_contents").spec_tables(ROOT)
    fx = _fx("screen_contents.json")
    assert fx["options"] == sc["options"]
    titled = 0
    for row in fx["screens"].values():
        for kind in ("title", "hint"):
            assert row[kind] == sc["both"](row[kind + "_key"]), row
            titled += row[kind + "_key"] is not None
    assert titled >= 10

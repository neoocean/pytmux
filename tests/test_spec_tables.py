"""언어 중립 스펙 `pytmuxlib/spec/{box_bits,key_bytes,notice_levels,pct_levels,row_tags}.json` (pytmux-779 슬라이스 3·4·5).

정본 모듈 상수가 스펙 JSON 과 같고(값·순서), GUI 픽스처 이름·값이 스펙에서 나온다는 것을 잰다.
"""

import json
import os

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

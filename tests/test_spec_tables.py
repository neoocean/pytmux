"""언어 중립 스펙 `pytmuxlib/spec/{box_bits,key_bytes,notice_levels}.json` (pytmux-779 슬라이스 3).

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

"""언어 중립 스펙 `pytmuxlib/spec/theme_fallback.json` (pytmux-779 슬라이스 2 파일럿).

정본(`clientutil._THEME_FALLBACK`)과 GUI 픽스처 생성기가 **같은 파일**을 읽는다는 것,
그리고 그 파일이 배포 런타임에도 실린다는 것을 잰다.
"""

import json
import os
import sys
import tempfile

import harness  # noqa: F401  (경로 설정)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "pytmuxlib", "spec", "theme_fallback.json")
FIXTURE = os.path.join(ROOT, "client", "crates", "proto", "tests", "fixtures", "theme_names.json")
GEN_DIR = os.path.join(ROOT, "client", "scripts")


def _spec_colors():
    with open(SPEC, encoding="utf-8") as fp:
        return json.load(fp)["colors"]


async def test_canon_theme_fallback_equals_spec_values_and_order():
    from pytmuxlib import clientutil
    spec = _spec_colors()
    assert dict(clientutil._THEME_FALLBACK) == spec
    assert list(clientutil._THEME_FALLBACK) == list(spec)   # 순서까지
    assert len(spec) == 12   # 표가 조용히 줄지 않았나


async def test_fixture_names_are_exactly_the_spec_keys():
    with open(FIXTURE, encoding="utf-8") as fp:
        fx = json.load(fp)
    assert fx["names"] == sorted(_spec_colors())


async def test_runtime_copier_ships_the_spec_but_not_other_json():
    if GEN_DIR not in sys.path:
        sys.path.insert(0, GEN_DIR)
    import build_runtime
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "lib")
        os.makedirs(os.path.join(src, "spec"))
        os.makedirs(os.path.join(src, "plug"))
        for rel in ("spec/a.json", "plug/data.json", "x.py"):
            with open(os.path.join(src, rel), "w") as fp:
                fp.write("{}")
        dest = os.path.join(tmp, "out")
        build_runtime.copy_source_tree(src, dest)
        got = sorted(os.path.relpath(os.path.join(b, n), dest).replace(os.sep, "/")
                     for b, _, fs in os.walk(dest) for n in fs)
        assert got == ["spec/a.json", "x.py"], got

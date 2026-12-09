"""about 자료·문서 지음새(pytmux-743) — 순수 모듈이라 서버/클라 기동 불필요."""
import os
import re
import sys
import subprocess

import harness  # noqa: F401  (경로 설정)
from pytmuxlib import about, i18n, mdtext

ROOT = about.PROJECT_DIR


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _t(loc):
    i18n.set_locale(loc)
    return i18n.t


async def test_constants_match_source_files():
    lic = _read("LICENSE")
    m = re.search(r"^Copyright \(c\) .*$", lic, re.M)
    assert m and m.group(0) == about.COPYRIGHT
    assert about.AUTHOR in about.COPYRIGHT
    assert about.SPDX == "MIT" and "MIT License" in lic
    readme = _read("README.md")
    assert about.WEBSITE in readme and about.SOURCE in readme
    assert about.EMAIL in _read("docs/landing/index.html")
    assert about.license_text().startswith("MIT License")


async def test_dep_names_match_requirements():
    req = _read("requirements.txt")
    names = set()
    for ln in req.splitlines():
        ln = ln.split("#")[0].strip()
        if ln:
            names.add(re.split(r"[<>=;\[ ]", ln)[0].lower())
    table = {n for n, _ in about.DEP_TABLE}
    assert names <= table, f"requirements 의존성이 about 표에 없다: {names - table}"
    extra = table - names
    opt = {n for n, o in about.DEP_TABLE if o}
    assert extra <= opt and all(e in req for e in extra), extra


async def test_deps_shape_and_uninstalled():
    ds = about.deps()
    assert [d["name"] for d in ds] == [n for n, _ in about.DEP_TABLE]
    from importlib import metadata
    for d in ds:
        try:
            metadata.metadata(d["name"])
        except metadata.PackageNotFoundError:
            assert d["version"] is None
        else:
            assert d["version"]


async def test_license_text_unreadable_falls_back():
    old = about.PROJECT_DIR
    about.PROJECT_DIR = os.path.join(old, "no-such-dir")
    try:
        assert about.license_text() == about.SPDX
    finally:
        about.PROJECT_DIR = old


async def test_doc_sections_in_order_ko_en():
    data = {"app": {"website": "w", "source": "s", "email": "e@x", "author": "A",
                    "license": "MIT", "copyright": "c", "license_text": "l1\nl2"},
            "server": {"version": "v", "uptime": 5, "pid": 1}, "deps": about.deps()}
    try:
        for loc in ("ko", "en"):
            t = _t(loc)
            heads = [ln[2:] for ln in about.doc(data, {"version": "v"}, t).splitlines()
                     if ln.startswith("# ")]
            want = [t(k) for k in ("about.sec_app", "about.sec_web", "about.sec_author",
                                   "about.sec_license", "about.sec_deps")]
            assert heads == want, (loc, heads)
            assert not any(h.startswith("about.") for h in heads)
        # en 에 빠진 키 0
        miss = [k for k in i18n._CATALOG["ko"] if k.startswith("about.")
                and k not in i18n._CATALOG["en"]]
        assert not miss, miss
    finally:
        i18n.set_locale("ko")


async def test_doc_survives_hostile_input():
    t = _t("ko")
    try:
        for bad in (None, 5, "x", [], {"app": 3, "server": [], "deps": "zz"},
                    {"app": {"license_text": "a\x1b[31m" + "z" * 100000,
                             "email": "\x00\x07" + "m" * 5000},
                     "server": {"uptime": "nan?", "pid": {"a": 1}},
                     "deps": [None, 3, {"name": "\x1b]0;x\x07" + "n" * 999},
                              {"name": ""}] + [{"name": "d"}] * 1000}):
            md = about.doc(bad, None, t)
            src = md.splitlines()
            assert sum(ln.startswith("# ") for ln in src) == 5
            assert "\x1b" not in md and "\x00" not in md and "\x07" not in md
            # 한 필드는 한 줄 — 상한(200 + 표식)을 넘는 줄이 없다
            assert max(len(ln) for ln in src) <= 700, max(len(ln) for ln in src)
            # 의존성 표: 머리·구분 두 줄 + 행 200 이하
            dep = [ln for ln in src if ln.startswith("| ") and ln.count(" | ") == 2]
            assert len(dep) <= 201, len(dep)
            # 접기도 예외 없이 선다(그리는 쪽 = mdtext.fold)
            assert mdtext.fold(md, 40)
    finally:
        i18n.set_locale("ko")


async def test_server_data_and_fallback():
    class S:
        _code_version = "p4:1"
        _boot_time = 0

    d = about.server_data(S())
    assert d["app"]["author"] == about.AUTHOR and d["server"]["version"] == "p4:1"
    import json
    json.dumps(d)
    lines = about.fallback_lines(S(), 40)
    assert lines and all(len(ln) <= 40 for ln in lines)


async def test_import_without_content_module():
    r = subprocess.run([sys.executable, "-c", "import pytmuxlib.about"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

"""`about` 콘텐츠 탭의 자료와 문서 지음새 — 한 자리(Textual 을 import 하지 않는다).

설계 정본 = 트래커 문서 `pytmux/info-tab-scenario-2026-12-05` §3.4(about `data`)·§3.5
(블록 목록·절 차례). 값의 출처는 저장소 파일이다(새로 짓지 않는다):
  · 만든 사람·저작권 = `LICENSE` 의 저작권 줄 · 웹사이트·소스 = `README.md`
  · 이메일 = 공개 랜딩 `docs/landing/index.html` §contact · 의존성 = `requirements.txt`
`tests/test_about.py` 가 이 상수들을 출처 파일을 읽은 값과 맞댄다.

블록 종류: heading · kv · text · link · table · blank (`doc` 이 돌려주는 dict 목록).
"""
from __future__ import annotations

import os
import platform
import re
import sys
import time

from . import mdtext

APP_NAME = "pytmux"
AUTHOR = "Woojin Kim"
EMAIL = "me@woojinkim.org"
WEBSITE = "https://pytmux.woojinkim.org/"
SOURCE = "https://github.com/neoocean/pytmux"
SPDX = "MIT"
COPYRIGHT = "Copyright (c) 2026 Woojin Kim"

# 파이썬 의존성 표(requirements.txt 와 맞물린다 — 시험이 이름 집합을 댄다).
# (배포 이름, optional)
DEP_TABLE = (
    ("textual", False),
    ("wcwidth", False),
    ("pywinpty", True),       # Windows 만
    # (토큰 동기화를 켤 때만 쓰던 `cryptography` 는 pytmux-883 에서 동기화와 함께 걷었다.)
)

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 불신 입력 상한.
_MAX_FIELD = 200
_MAX_LICENSE_CHARS = 20000
_MAX_LICENSE_LINE = 200
_MAX_DEPS = 200

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")


def clean(s, limit: int = _MAX_FIELD) -> str:
    """불신 글자열을 거른다 — 제어문자 제거(탭·줄바꿈은 공백) · 길이 자름. 비문자열 컨테이너는 빈 글."""
    if s is None or isinstance(s, (dict, list, tuple, set)):
        return ""
    s = str(s).replace("\t", " ").replace("\r", "").replace("\n", " ")
    s = _CTRL_RE.sub("", s)
    return s if len(s) <= limit else s[:limit] + "…"


def license_text() -> str:
    """저장소 `LICENSE` 전문. 못 읽으면 SPDX 이름만."""
    try:
        with open(os.path.join(PROJECT_DIR, "LICENSE"), encoding="utf-8") as fh:
            txt = fh.read(_MAX_LICENSE_CHARS)
        return txt if txt.strip() else SPDX
    except (OSError, UnicodeError):
        return SPDX


def _dist_license(md):
    expr = md.get("License-Expression")
    if expr:
        return clean(expr, 80)
    lic = md.get("License")
    if lic and lic.strip() and lic.strip().upper() != "UNKNOWN" and len(lic.strip()) <= 80:
        return clean(lic.strip().splitlines()[0], 80)
    for c in md.get_all("Classifier") or []:
        if c.startswith("License ::"):
            name = c.split("::")[-1].strip()
            return clean(name[:-8].strip() if name.endswith(" License") else name, 80)
    return None


def deps() -> list:
    """설치된 판·라이선스. 안 깔린 것은 `version: None`."""
    from importlib import metadata
    out = []
    for name, optional in DEP_TABLE:
        ver = lic = None
        try:
            md = metadata.metadata(name)
            ver = clean(md.get("Version"), 40) or None
            lic = _dist_license(md)
        except Exception:  # PackageNotFoundError · 깨진 메타데이터
            pass
        out.append({"name": name, "version": ver, "license": lic,
                    "optional": optional})
    return out


def server_data(server) -> dict:
    """문서 §3.4 의 about `data`(JSON 가능). `server` 는 `_code_version`·`_boot_time` 을 가진다."""
    from . import version as _v
    boot = getattr(server, "_boot_time", None)
    return {
        "app": {"name": APP_NAME, "author": AUTHOR, "email": EMAIL,
                "website": WEBSITE, "source": SOURCE, "license": SPDX,
                "copyright": COPYRIGHT, "license_text": license_text()},
        "server": {
            "version": getattr(server, "_code_version", None) or _v.code_version(),
            "uptime": (time.time() - boot) if boot else 0.0,
            "pid": os.getpid(),
            "python": platform.python_version(),
            "platform": f"{platform.system()}-{platform.machine()}"},
        "deps": deps(),
    }


# content.register 가 요구하는 provider 면(title · data · fallback_lines).
# ⚠ content.py 계약은 `title: str`(속성)이다 — 함수로 두면 탭 이름이 `<function title …>` 이 된다.
title = "about"


def data(server) -> dict:
    return server_data(server)


def fallback_lines(server, cols: int = 80) -> list:
    """콘텐츠 탭을 모르는 클라가 보통 패널로 읽는 평문(값 위주)."""
    d = server_data(server)
    a, s = d["app"], d["server"]
    lines = [f"{a['name']} {s['version']}", f"{a['website']}",
             f"{a['source']}", f"{a['author']} <{a['email']}>",
             f"License: {a['license']} — {a['copyright']}", ""]
    for x in d["deps"]:
        lines.append(f"{x['name']} {x['version'] or '-'} {x['license'] or '-'}")
    cols = max(10, int(cols or 80))
    return [ln if len(ln) <= cols else ln[:cols - 1] + "…" for ln in lines]


# ── 문서(블록 목록) ─────────────────────────────────────────────────────────
def _fmt_uptime(sec) -> str:
    from . import version as _v
    try:
        return _v.fmt_uptime(float(sec))
    except (TypeError, ValueError, OverflowError):
        return "-"


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _dep_rows(lst, na: str) -> list:
    rows = []
    for x in (lst if isinstance(lst, list) else [])[:_MAX_DEPS]:
        x = _dict(x)
        name = clean(x.get("name"), 80)
        if not name:
            continue
        rows.append([name, clean(x.get("version"), 40) or na,
                     clean(x.get("license"), 80) or na])
    return rows


def doc(data, client_info, t) -> str:
    """about 문서 — **마크다운 텍스트**(pytmux-844 · 그리기는 `mdtext.fold`). 절 차례(문서 §3.5):
    pytmux · 웹사이트 · 만든 사람 · 라이선스 · 의존성 라이선스. 이름·값 줄은 머리 없는 표,
    주소는 자동 링크, 라이선스 본문은 코드 블록이다. `data` 는 서버 회신(불신 — 여기서 거른다),
    `client_info` = {"version","build","uptime","deps"(선택)}, `t` = 번역 함수."""
    data = _dict(data)
    ci = _dict(client_info)
    app, srv = _dict(data.get("app")), _dict(data.get("server"))
    na = "-"
    md = []
    esc = mdtext.escape

    def head(key):
        md.append("# " + esc(clean(t(key))))

    def table(rows):
        md.append("| | |")
        md.append("|---|---|")
        for k, v in rows:
            md.append(f"| {esc(clean(t(k)))} | {v} |")

    def val(x):
        return esc(clean(x) or na)

    def link(url):
        url = clean(url)
        return f"<{url}>" if mdtext.autolink_ok(url) else esc(url or na)

    # 1. pytmux
    head("about.sec_app")
    table([
        ("about.client", val(ci.get("build") or ci.get("version"))),
        ("about.client_version", val(ci.get("version"))),
        ("about.client_uptime", val(_fmt_uptime(ci["uptime"]) if "uptime" in ci else na)),
        ("about.server_version", val(srv.get("version"))),
        ("about.server_uptime", val(_fmt_uptime(srv["uptime"]) if "uptime" in srv else na)),
        ("about.server_pid", val(srv.get("pid"))),
        ("about.server_python", val(srv.get("python"))),
        ("about.server_os", val(srv.get("platform"))),
    ])
    md.append("")
    # 2. 웹사이트
    head("about.sec_web")
    table([("about.website", link(app.get("website"))),
           ("about.source", link(app.get("source")))])
    md.append("")
    # 3. 만든 사람
    head("about.sec_author")
    mail = clean(app.get("email"))
    table([("about.name", val(app.get("author"))),
           ("about.email", link(("mailto:" + mail) if mail else ""))])
    md.append("")
    # 4. 라이선스
    head("about.sec_license")
    table([("about.license", val(app.get("license"))),
           ("about.copyright", val(app.get("copyright")))])
    md.append("")
    lt = app.get("license_text")
    lt = lt[:_MAX_LICENSE_CHARS] if isinstance(lt, str) else ""
    if lt.strip():
        md.append("```")
        md.extend(mdtext.code_line(clean(ln, _MAX_LICENSE_LINE)) for ln in lt.splitlines())
        md.append("```")
        md.append("")
    # 5. 의존성 라이선스
    head("about.sec_deps")
    cols = " | ".join(esc(clean(t(k))) for k in ("about.col_name", "about.col_version",
                                                   "about.col_license"))

    def dep_table(lst):
        md.append(f"| {cols} |")
        md.append("|---|---|---|")
        for r in _dep_rows(lst, na):
            md.append("| " + " | ".join(esc(x) for x in r) + " |")

    md.append(esc(clean(t("about.deps_server"))))
    dep_table(data.get("deps"))
    cd = ci.get("deps")
    if isinstance(cd, list) and cd:
        md.append("")
        md.append(esc(clean(t("about.deps_client"))))
        dep_table(cd)
    return "\n".join(md) + "\n"


def _register() -> None:
    try:
        from . import content  # ① 이 아직 없어도 import 가 서야 한다
    except ImportError:
        return
    reg = getattr(content, "register", None)
    if reg is None:
        return
    try:
        reg("about", sys.modules[__name__])
    except Exception:  # 등록 실패가 import 를 막지 않는다
        pass


_register()

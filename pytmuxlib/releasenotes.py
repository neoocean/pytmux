"""`release-note` 콘텐츠 탭 — 판(날짜 스냅샷)별 변경 내역, 최신이 위(pytmux-843).

pytmux 에는 semver 가 없다. 사용자에게 보이는 «판»은 **날짜 스냅샷**이고, 그 정본은 공개 변경
피드 `docs/landing/changes.html` 하나다(`<section class="cl-day" id="d-YYYY-MM-DD">` 한 덩이 = 한 판).
이 모듈은 그 파일을 서버에서 읽어 평문 자료로 바꾼다 — **노트를 두 번째로 손으로 적지 않는다.**

자료(`data`)::

    {"versions": [{"date": "YYYY-MM-DD", "label": "월요일 · …",
                   "links": [{"text", "url"}],
                   "items": [{"text": str, "md": str, "depth": 0|1|2…}],   # 평평한 목록 — 중첩은 depth
                   "notes": [str], "notes_md": [str]}, …],          # 날짜 내림차순(코드가 정렬한다 — 피드 차례를 믿지 않는다)
     "site": "https://pytmux.woojinkim.org/changes"}

항목을 중첩 트리가 아니라 **평평한 목록 + depth** 로 싣는 까닭: 피드에는 3겹(항목 → 하위 → 하위의 하위)이
있는데, 와이어의 불신 경계가 깊이를 자른다(원격 릴레이 `serverremote._REMOTE_CONTENT_DEPTH_MAX` = 6 ·
Rust `proto::content::sanitize_data` 의 8). 트리로 실으면 맨 아래 겹이 조용히 사라진다.

`md` 는 같은 글의 **마크다운**이다(pytmux-844) — 피드의 `<strong>`·`<code>`·`<a>`·이름표(pill)를
`**굵게**`·`` `코드` ``·`[글](주소)`·`**[이름표]**` 로 옮긴 것. `text`(평문)는 그대로 남긴다 — 콘텐츠 탭을
모르는 폴백과 `md` 를 모르는 옛 클라가 읽는다(새 클라는 `md` 가 없으면 `text` 를 escape 해 쓴다).

파일이 없거나 못 읽으면 예외 없이 `versions: []` — 문서는 짧은 안내와 사이트 주소를 낸다.
내장 서버 런타임(`client/scripts/build_runtime.py`)도 같은 상대 경로로 이 파일을 싣는다.

문서 지음새(`doc` — 마크다운 텍스트)는 두 클라가 같다 — Rust 짝은 `client/crates/proto/src/content.rs::release_notes_doc`,
답지는 `client/scripts/gen_about.py`.
"""
from __future__ import annotations

import os
import re
import sys
from html.parser import HTMLParser

from . import mdtext
from .about import PROJECT_DIR, clean

KIND = "release-note"
#: 탭 이름(content.py 계약 — 속성 `title: str`).
title = KIND
SITE = "https://pytmux.woojinkim.org/changes"
#: 저장소 뿌리(= 런타임 덩어리의 `pytmux/`) 기준 피드 자리.
FEED_REL = ("docs", "landing", "changes.html")

# 불신 입력 상한(피드는 저장소 파일이지만 회신은 원격 상류가 릴레이한 것일 수 있다).
_MAX_FEED_BYTES = 8 << 20
_MAX_VERSIONS = 1000
_MAX_ITEMS = 500          # 판 하나의 항목 수(중첩 포함 — 평평한 목록)
_MAX_DEPTH = 3            # 항목 중첩 깊이 상한(맨 위 = 0) — 넘는 것은 이 깊이로 눌러 싣는다
_MAX_LINKS = 8
_MAX_NOTES = 20
_MAX_TEXT = 4000
_MAX_MD = 8000            # 같은 글의 마크다운(표식만큼 길다)
_MAX_LABEL = 120
_MAX_URL = 500
# 폴백(평문)은 패널에 **그대로 부어진다** — 패널 높이보다 길면 터미널이 밀어 올려 최신 판이 화면
# 밖으로 사라진다(실측: 400줄을 부었더니 30줄 패널에 가장 오래된 쪽 끝이 남았다). 그래서 판 하나 =
# 한 줄 요약으로, 흔한 패널 높이 안에 들게 줄 수를 묶는다. 전문은 콘텐츠 탭을 아는 클라의 몫이다.
_FALLBACK_LINES = 20

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_RE = re.compile(r"^d-(\d{4}-\d{2}-\d{2})$")
_HEAD_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_SITE_ROOT = "https://pytmux.woojinkim.org"


def feed_path() -> str:
    return os.path.join(PROJECT_DIR, *FEED_REL)


def _squash(parts) -> str:
    return " ".join("".join(parts).split())


def _abs_url(href: str) -> str:
    """피드 안 링크 → 절대 주소(사이트 뿌리 `/…` · 이 페이지 `#…`). 못 옮기면 ''."""
    href = (href or "").strip()
    if href.startswith(("https://", "http://", "mailto:")):
        url = href
    elif href.startswith("/"):
        url = _SITE_ROOT + href
    elif href.startswith("#"):
        url = SITE + href
    else:
        return ""
    url = clean(url, _MAX_URL)
    return url if mdtext.autolink_ok(url) else ""


def _sink_new() -> dict:
    """항목·덧말 하나의 글 — 평문과 마크다운을 나란히 모은다."""
    return {"plain": [], "md": [], "code": None, "link": None, "strong": 0}


def _md_text(data: str) -> str:
    """피드의 글 조각 → 마크다운 글자 그대로(줄 안 표식만 막는다 — 조각은 줄 가운데에 붙는다)."""
    out = []
    for ch in mdtext.one_line(data):
        if ch in "\\`*[]<>|":
            out.append("\\")
        out.append(ch)
    return "".join(out)


class _FeedParser(HTMLParser):
    """`cl-day` 섹션만 걷는다. 머리말의 `<ul>`(안내 상자) 같은 섹션 밖 글은 안 본다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.versions = []
        self.cur = None          # 지금 걷는 판
        self.sec_depth = 0       # cur 안의 <section> 깊이
        self.in_h2 = False
        self.h2_text = []
        self.label = []
        self.span_stack = []     # span 마다 pill 인가
        self.link = None         # h2 안의 <a> — {"url", "text": []}
        self.li_stack = []       # (item 또는 None, text 조각)
        self.note = None         # 섹션 바로 밑 <p> 의 글 조각

    # ── 글이 어디로 가나 ───────────────────────────────────────────────
    def _sink(self):
        if self.cur is None:
            return None
        if self.in_h2:
            if self.link is not None:
                return self.link["text"]
            if "pill" in self.span_stack:
                return self.label
            return self.h2_text
        if self.li_stack:
            return self.li_stack[-1][1]
        if self.note is not None:
            return self.note
        return None

    def _rich(self):
        """지금 글을 받는 항목·덧말(dict) — h2 안이거나 받는 데가 없으면 None."""
        if self.cur is None or self.in_h2:
            return None
        if self.li_stack:
            return self.li_stack[-1][1]
        return self.note

    @staticmethod
    def _put(sink, plain, md):
        if isinstance(sink, dict):
            sink["plain"].append(plain)
            sink["md"].append(md)
        else:
            sink.append(plain)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "section":
            if self.cur is not None:
                self.sec_depth += 1
                return
            cls = (a.get("class") or "").split()
            if "cl-day" in cls:
                m = _ID_RE.match(a.get("id") or "")
                self.cur = {"date": m.group(1) if m else "", "label": "", "links": [],
                            "items": [], "notes": [], "notes_md": []}
                self.sec_depth = 1
            return
        if self.cur is None:
            return
        if tag == "h2":
            self.in_h2 = True
            self.h2_text, self.label = [], []
        elif tag == "span":
            cls = (a.get("class") or "").split()
            kind = None
            if "pill" in cls:
                kind = "pill"
                if not self.in_h2 and self.li_stack:
                    self._put(self.li_stack[-1][1], "[", "**\\[")
            elif "inline-code" in cls and self._rich() is not None:
                # 피드는 코드를 `<code>` 가 아니라 이 span 으로 쓴다(474곳 대 3곳 · 2026-12-09 실측).
                r = self._rich()
                if r["code"] is None and r["link"] is None:
                    r["code"] = []
                    kind = "code"
            self.span_stack.append(kind)
        elif tag == "a" and self.in_h2:
            self.link = {"url": a.get("href") or "", "text": []}
        elif tag in ("strong", "b") and self._rich() is not None:
            r = self._rich()
            if r["code"] is None and r["link"] is None:
                r["md"].append("**")
            r["strong"] += 1
        elif tag == "code" and self._rich() is not None:
            r = self._rich()
            if r["code"] is None and r["link"] is None:
                r["code"] = []
        elif tag == "a" and self._rich() is not None:
            r = self._rich()
            url = _abs_url(a.get("href") or "")
            if url and r["link"] is None and r["code"] is None:
                r["link"] = url
                r["md"].append("[")
        elif tag == "li":
            # 부모가 자식보다 앞에 서도록 **여는 자리**에서 목록에 넣고, 글은 닫을 때 채운다.
            item = None
            if len(self.cur["items"]) < _MAX_ITEMS:
                item = {"text": "", "md": "", "depth": min(len(self.li_stack), _MAX_DEPTH)}
                self.cur["items"].append(item)
            self.li_stack.append((item, _sink_new()))
        elif tag == "p" and not self.li_stack and not self.in_h2:
            self.note = _sink_new()
        elif tag == "br":
            sink = self._sink()
            if sink is not None:
                self._put(sink, " ", " ")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.cur is None:
            return
        if tag == "section":
            self.sec_depth -= 1
            if self.sec_depth <= 0:
                self._close_version()
            return
        if tag == "h2" and self.in_h2:
            self.in_h2 = False
            self.link = None
            self.span_stack.clear()
            self.cur["label"] = clean(_squash(self.label), _MAX_LABEL)
            if not self.cur["date"]:
                m = _HEAD_DATE_RE.search(_squash(self.h2_text))
                self.cur["date"] = m.group(1) if m else ""
        elif tag == "span":
            if self.span_stack:
                kind = self.span_stack.pop()
                if kind == "pill" and not self.in_h2 and self.li_stack:
                    self._put(self.li_stack[-1][1], "] ", "\\]** ")
                elif kind == "code" and self._rich() is not None:
                    self._close_code(self._rich())
        elif tag == "a" and self.link is not None:
            text = clean(_squash(self.link["text"]), _MAX_LABEL)
            url = clean(self.link["url"].strip(), _MAX_URL)
            if url and len(self.cur["links"]) < _MAX_LINKS:
                self.cur["links"].append({"text": text, "url": url})
            self.link = None
        elif tag in ("strong", "b") and self._rich() is not None:
            r = self._rich()
            if r["strong"] > 0:
                r["strong"] -= 1
                if r["code"] is None and r["link"] is None:
                    r["md"].append("**")
        elif tag == "code" and self._rich() is not None:
            self._close_code(self._rich())
        elif tag == "a" and self._rich() is not None:
            r = self._rich()
            if r["link"] is not None:
                r["md"].append("](" + r["link"] + ")")
                r["link"] = None
        elif tag == "li" and self.li_stack:
            self._close_li()
        elif tag == "p" and self.note is not None:
            text, md = self._finish(self.note)
            if text and len(self.cur["notes"]) < _MAX_NOTES:
                self.cur["notes"].append(text)
                self.cur["notes_md"].append(md)
            self.note = None

    def handle_data(self, data):
        sink = self._sink()
        if sink is None:
            return
        if isinstance(sink, dict):
            sink["plain"].append(data)
            if sink["code"] is not None:
                sink["code"].append(data)
            else:
                sink["md"].append(_md_text(data))
        else:
            sink.append(data)

    @staticmethod
    def _close_code(r):
        """열린 코드(`<code>` 또는 `span.inline-code`)를 `` `…` `` 로 닫는다 — 열린 게 없으면 아무 일도 없다."""
        if r["code"] is None:
            return
        body = " ".join("".join(r["code"]).split())
        r["code"] = None
        if body and "`" not in body:
            r["md"].append("`" + body + "`")
        else:
            r["md"].append(mdtext.escape(body))

    @staticmethod
    def _finish(sink):
        """모은 글 → (평문, 마크다운). 열린 채 끝난 코드·링크·굵게는 닫는다(깨진 마크업)."""
        if sink["code"] is not None:
            sink["md"].append(mdtext.escape(" ".join("".join(sink["code"]).split())))
        if sink["link"] is not None:
            sink["md"].append("](" + sink["link"] + ")")
        if sink["strong"] > 0 and sink["md"].count("**") % 2:
            sink["md"].append("**")
        text = clean(_squash(sink["plain"]), _MAX_TEXT)
        md = clean(_squash(sink["md"]), _MAX_MD)
        return text, md

    def _close_li(self):
        item, sink = self.li_stack.pop()
        if item is not None:
            item["text"], item["md"] = self._finish(sink)

    def _close_version(self):
        v = self.cur
        # 닫히지 않은 li 를 마무리한다(깨진 마크업이 글을 잃지 않게).
        while self.li_stack:
            self._close_li()
        self.cur, self.sec_depth, self.in_h2, self.link, self.note = None, 0, False, None, None
        self.span_stack.clear()
        if _DATE_RE.match(v["date"]) and len(self.versions) < _MAX_VERSIONS:
            self.versions.append(v)


def parse(html_text: str) -> list:
    """피드 HTML → 판 목록(**날짜 내림차순**). 깨진 입력도 예외 없이 읽은 데까지."""
    p = _FeedParser()
    try:
        p.feed(html_text if isinstance(html_text, str) else "")
        p.close()
    except Exception:                       # noqa: BLE001 — 깨진 피드가 서버를 못 건드린다
        pass
    if p.cur is not None:
        p._close_version()
    vs = p.versions
    for v in vs:
        v["items"] = [it for it in v["items"] if it["text"]]   # 빈 글 항목(글 없는 li)은 뺀다
    # 피드 차례를 믿지 않는다 — 최신이 위.
    vs.sort(key=lambda v: v["date"], reverse=True)
    return vs


_CACHE = {"key": None, "versions": []}


def load_versions(path: str | None = None) -> list:
    """피드 파일을 읽어 판 목록. 파일의 (경로·mtime·크기)가 같으면 프로세스 캐시를 쓴다.
    없거나 못 읽으면 `[]`."""
    path = path or feed_path()
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime_ns, st.st_size)
    if _CACHE["key"] == key:
        return _CACHE["versions"]
    try:
        if st.st_size > _MAX_FEED_BYTES:
            raise ValueError("feed too large")
        with open(path, encoding="utf-8") as fh:
            text = fh.read(_MAX_FEED_BYTES)
        versions = parse(text)
    except (OSError, UnicodeError, ValueError):
        versions = []
    _CACHE["key"], _CACHE["versions"] = key, versions
    return versions


# ── provider 면(content.register 계약) ───────────────────────────────────────
def data(server) -> dict:
    return {"versions": load_versions(), "site": SITE}


def fallback_lines(server, cols: int = 80) -> list:
    """콘텐츠 탭을 모르는 클라·capture-pane 이 읽는 평문 — 최신 판부터 판마다 한 줄
    (`날짜  이름표 · 첫 항목`), 맨 끝은 사이트 주소."""
    vs = load_versions()
    lines = []
    for v in vs[:_FALLBACK_LINES - 1]:
        head = f"{v['date']}  {v['label']}".rstrip()
        first = next((it["text"] for it in v["items"] if it["depth"] == 0), "")
        lines.append(f"{head} · {first}" if first else head)
    lines.append(SITE)
    if not vs:
        lines.insert(0, title)
    cols = max(10, int(cols or 80))
    return [_fit(ln, cols) for ln in lines]


def _fit(text: str, cols: int) -> str:
    """셀 폭으로 자른다 — 글자 수로 자르면 한글 줄이 패널 폭을 넘어 접히고, 접힌 만큼 줄이
    늘어 최신 판이 화면 위로 밀려난다."""
    from .cellwidth import char_cells
    if sum(char_cells(c) for c in text) <= cols:
        return text
    out, w = [], 0
    for ch in text:
        cw = char_cells(ch)
        if w + cw > cols - 1:
            break
        out.append(ch)
        w += cw
    return "".join(out) + "…"


# ── 문서(블록 목록) ─────────────────────────────────────────────────────────
def _list(x) -> list:
    return x if isinstance(x, list) else []


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _depth(x) -> int:
    """불신 depth — 정수(불 제외)만, 0.._MAX_DEPTH 로 자른다. 그 밖은 0."""
    if isinstance(x, bool) or not isinstance(x, int):
        return 0
    return max(0, min(x, _MAX_DEPTH))


def _link_md(url: str) -> str:
    return f"<{url}>" if mdtext.autolink_ok(url) else mdtext.escape(url)


def _md_or_text(md, text, limit: int) -> str:
    """서버가 준 마크다운(불신 — 한 줄로 · 제어문자 제거 · 상한) — 없으면 평문을 escape."""
    if isinstance(md, str) and md.strip():
        return clean(mdtext.one_line(md), _MAX_MD)
    return mdtext.escape(clean(text, limit))


def doc(data, client_info, t) -> str:
    """릴리스 노트 문서 — **마크다운 텍스트**(pytmux-844). 판마다 `# 날짜  이름표` 제목 · 내려받기 줄
    (`이름 <주소>`) · 항목(`-`, 중첩은 두 칸씩) · 덧말, 판 사이 빈 줄. 차례는 **자료 그대로**(서버가
    최신이 위로 정렬해 보낸다). `data` 는 서버 회신(불신 — 여기서 거른다). `client_info` 는 안 쓴다."""
    data = _dict(data)
    esc = mdtext.escape
    md = []
    versions = _list(data.get("versions"))[:_MAX_VERSIONS]
    site = clean(data.get("site"), _MAX_URL) or SITE
    if not versions:
        md.append(esc(clean(t("relnote.empty"))))
        md.append(esc(clean(t("relnote.site"))) + " " + _link_md(site))
        return "\n".join(md) + "\n"
    for i, v in enumerate(versions):
        v = _dict(v)
        if i:
            md.append("")
        date = clean(v.get("date"), 20)
        label = clean(v.get("label"), _MAX_LABEL)
        md.append("# " + esc(f"{date}  {label}" if label else date))
        for ln in _list(v.get("links"))[:_MAX_LINKS]:
            ln = _dict(ln)
            text = clean(ln.get("text"), _MAX_LABEL)
            url = clean(ln.get("url"), _MAX_URL)
            md.append((esc(text) + " " if text else "") + _link_md(url))
        for it in _list(v.get("items"))[:_MAX_ITEMS]:
            it = _dict(it)
            body = _md_or_text(it.get("md"), it.get("text"), _MAX_TEXT)
            md.append("  " * _depth(it.get("depth")) + "- " + body)
        notes_md = _list(v.get("notes_md"))
        for j, n in enumerate(_list(v.get("notes"))[:_MAX_NOTES]):
            md.append(_md_or_text(notes_md[j] if j < len(notes_md) else None, n, _MAX_TEXT))
    return "\n".join(md) + "\n"


def _register() -> None:
    try:
        from . import content
    except ImportError:
        return
    reg = getattr(content, "register", None)
    if reg is None:
        return
    try:
        reg(KIND, sys.modules[__name__])
    except Exception:  # 등록 실패가 import 를 막지 않는다
        pass


_register()

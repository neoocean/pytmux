"""콘텐츠 탭(셸 없는 탭)의 TUI 쪽 — 상태 · 문서 접기 · 키 표 · 그리기(pytmux-745).

설계 정본 = 트래커 문서 `pytmux/info-tab-scenario-2026-12-05` §3.2·§3.5·§3.6.
서버는 «무슨 종류의 내용인가»(kind)와 서버만 아는 자료(`data`)를 나르고, **문서 모양은
클라가 짓는다**(`about.doc` → 블록 목록). 이 모듈은 그 블록 목록을 폭에 맞춰 줄로 접고
패널 rect 에 그린다. 합성기(`clientio._composite`)는 `content` 가 실린 패널의 셀을 **안
그리고** 여기 `paint` 를 부른다 — 셀(서버가 부은 폴백 글)은 이 클라에서 안 보인다.

`CONTENT_KEYS` 는 두 클라 공통 표다(GUI 의 적합성 픽스처가 이 표를 읽는다).
"""
from __future__ import annotations

import time

from rich.style import Style

from . import about, clientrender, i18n, releasenotes
from .cellwidth import char_advance
from .clientutil import DEFAULT_STYLE, _char_cells

# kind → 문서 지음새(`about.doc(data, client_info, t)` 와 같은 모양). 새 kind 는 여기 한 줄.
DOC_BUILDERS = {"about": about.doc, releasenotes.KIND: releasenotes.doc}

# 키 → (동작, 인자). 동작: line(±줄) · page(±쪽) · top · bottom · close(탭 닫기).
# 키 이름은 Textual 의 `event.key`(없으면 `event.character`)다.
CONTENT_KEYS = {
    "up": ("line", -1), "k": ("line", -1),
    "down": ("line", 1), "j": ("line", 1),
    "pageup": ("page", -1), "b": ("page", -1),
    "pagedown": ("page", 1), "space": ("page", 1),
    "home": ("top", 0), "g": ("top", 0),
    "end": ("bottom", 0), "G": ("bottom", 0),
    "q": ("close", 0),
}
WHEEL_LINES = 3          # 마우스 휠 한 칸
CONTENT_GLYPH = "i"      # 탭 띠·탭 전환기 표식(ASCII — 핀 글리프 `*` 와 같은 이유)

_MAX_BLOCKS = 5000       # 불신 입력 상한(서버 회신은 상류가 릴레이한 것일 수 있다)
_TICKING_KINDS = {"about"}   # 문서에 시각이 드는(매초 다시 짓는) kind


def known(content) -> bool:
    """이 클라가 그릴 줄 아는 kind 인가(모르면 폴백 셀을 보통 패널처럼 그린다)."""
    return isinstance(content, dict) and content.get("kind") in DOC_BUILDERS


class ContentState:
    """패널 하나의 콘텐츠 상태 — kind · 서버 자료 · 스크롤 자리(클라마다 따로)."""

    def __init__(self, kind):
        self.kind = kind
        self.data = None          # 서버 `content` 회신의 data. None = 아직(불러오는 중)
        self.failed = False       # 회신이 왔는데 data 가 null
        self.recv = time.time()   # 회신 수신 시각(서버 업타임 외삽 기준)
        self.scroll = 0           # 첫 줄의 절대 인덱스
        self.rows = 1             # 마지막 그린 뷰포트 높이(쪽 단위 이동·끝 계산)
        self.lines = []           # 접은 줄(마지막으로 지은 것)
        self._sig = None

    def max_scroll(self) -> int:
        return max(0, len(self.lines) - self.rows)

    def clamp(self):
        self.scroll = max(0, min(self.scroll, self.max_scroll()))

    def apply(self, action, arg=0) -> bool:
        """키 표의 동작을 스크롤 자리에 적용. 자리가 움직였으면 True."""
        before = self.scroll
        if action == "line":
            self.scroll += arg
        elif action == "page":
            self.scroll += arg * max(1, self.rows - 1)
        elif action == "top":
            self.scroll = 0
        elif action == "bottom":
            self.scroll = self.max_scroll()
        self.clamp()
        return self.scroll != before


# ── 접기 ──────────────────────────────────────────────────────────────────
def _cells(s: str) -> int:
    return sum(_char_cells(c) for c in s)


def _wrap(text: str, width: int) -> list:
    """셀 폭에 맞춰 접는다(공백에서 우선, 긴 토큰은 글자 단위로 자른다)."""
    width = max(1, width)
    if _cells(text) <= width:
        return [text]
    out, cur, curw = [], "", 0
    for tok in _split_keep_space(text):
        tw = _cells(tok)
        if curw + tw <= width:
            cur += tok
            curw += tw
            continue
        if tok.isspace():
            continue
        if cur.strip():
            out.append(cur.rstrip())
        cur, curw = "", 0
        while tw > width:           # 토큰 하나가 한 줄보다 길다 — 글자 단위
            piece, pw = "", 0
            for i, ch in enumerate(tok):
                cw = _char_cells(ch)
                if pw + cw > width:
                    tok = tok[i:]
                    break
                piece += ch
                pw += cw
            else:
                tok = ""
            out.append(piece)
            tw = _cells(tok)
        cur, curw = tok, tw
    if cur.strip() or not out:
        out.append(cur.rstrip())
    return out


def _split_keep_space(text: str) -> list:
    toks, cur, sp = [], "", None
    for ch in text:
        s = ch == " "
        if sp is None or s == sp:
            cur += ch
        else:
            toks.append(cur)
            cur = ch
        sp = s
    if cur:
        toks.append(cur)
    return toks


def _trunc(text: str, width: int) -> str:
    if _cells(text) <= width:
        return text
    out, w = "", 0
    for ch in text:
        cw = _char_cells(ch)
        if w + cw > max(0, width - 1):
            break
        out += ch
        w += cw
    return out + "…"


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _cells(text))


def fold(blocks, width: int) -> list:
    """블록 목록 → 줄 목록. 줄 = [(글, 역할), …]. 역할: heading · key · value · text · link ·
    url · th · td · dim. 표는 폭이 모자라면 가장 넓은 칸부터 줄인다(말줄임)."""
    width = max(8, width)
    lines = []
    blocks = blocks if isinstance(blocks, list) else []
    i, n = 0, min(len(blocks), _MAX_BLOCKS)
    while i < n:
        b = blocks[i]
        i += 1
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "heading":
            lines.append([("# " + str(b.get("text", "")), "heading")])
        elif t == "blank":
            lines.append([])
        elif t == "text":
            for ln in _wrap(str(b.get("text", "")), width):
                lines.append([(ln, "text")])
        elif t == "kv":
            # 이어지는 kv 묶음은 이름 칸 폭을 맞춘다.
            run = [b]
            while i < n and isinstance(blocks[i], dict) and blocks[i].get("type") == "kv":
                run.append(blocks[i])
                i += 1
            kw = min(max(_cells(str(r.get("key", ""))) for r in run), max(4, width // 3))
            for r in run:
                key = _trunc(str(r.get("key", "")), kw)
                val = _wrap(str(r.get("value", "")), max(4, width - kw - 2))
                for j, v in enumerate(val):
                    lines.append([(_pad(key if j == 0 else "", kw) + "  ", "key"),
                                  (v, "value")])
        elif t == "link":
            text, url = str(b.get("text", "")), str(b.get("url", ""))
            head = _pad(text, 12) + "  " if text else ""
            lines.append([(head, "key"), (_trunc(url, max(4, width - _cells(head))), "link")])
        elif t == "table":
            lines.extend(_fold_table(b, width))
    return lines


def _fold_table(b, width):
    cols = [str(c) for c in (b.get("cols") or [])]
    rows = [[str(x) for x in r] for r in (b.get("rows") or []) if isinstance(r, (list, tuple))]
    k = max([len(cols)] + [len(r) for r in rows] or [0])
    if k == 0:
        return []
    cols += [""] * (k - len(cols))
    rows = [r + [""] * (k - len(r)) for r in rows]
    ws = [max([_cells(cols[c])] + [_cells(r[c]) for r in rows]) for c in range(k)]
    gap = 2
    budget = max(k, width - gap * (k - 1))
    while sum(ws) > budget:
        m = max(range(k), key=lambda c: ws[c])
        if ws[m] <= 3:
            break
        ws[m] -= 1
    def line(cells, role):
        segs = []
        for c, txt in enumerate(cells):
            segs.append((_pad(_trunc(txt, ws[c]), ws[c]) + (" " * gap if c < k - 1 else ""),
                         role))
        return segs
    out = [line(cols, "th"), [("─" * min(width, sum(ws) + gap * (k - 1)), "dim")]]
    out.extend(line(r, "td") for r in rows)
    return out


# ── 상태·문서 짓기 ────────────────────────────────────────────────────────
_LOCAL_DEPS = None


def _local_deps():
    global _LOCAL_DEPS
    if _LOCAL_DEPS is None:
        try:
            _LOCAL_DEPS = about.deps()
        except Exception:        # noqa: BLE001 — 메타데이터 결함이 그림을 막지 않는다
            _LOCAL_DEPS = []
    return _LOCAL_DEPS


def _client_info(app, data) -> dict:
    from . import version
    ver = str(getattr(app, "_code_version", "") or "")
    info = {"version": ver[3:] if ver.startswith("p4:") else ver,
            "build": version.client_build(),
            "uptime": time.time() - getattr(app, "_boot_time", time.time())}
    # 서버와 같은 파이썬 환경이면 «이 클라이언트» 표를 접는다(문서 §3.5).
    mine = _local_deps()
    theirs = (data or {}).get("deps")
    if mine and [(d.get("name"), d.get("version"), d.get("license")) for d in mine] != \
            [(d.get("name"), d.get("version"), d.get("license"))
             for d in (theirs if isinstance(theirs, list) else []) if isinstance(d, dict)]:
        info["deps"] = mine
    return info


def build_lines(app, st: ContentState, width: int) -> list:
    """상태의 자료로 문서를 짓고 접는다. 업타임이 든 kind 는 초가 바뀌면 다시 짓는다."""
    # 시각을 서명에 넣는 것은 업타임 줄이 있는 kind 뿐이다 — release-note 는 접기 한 번이 수십 ms
    # (피드 전체 · 2026-12-09 실측 31ms)라 매초 다시 지으면 1초 틱마다 그만큼 UI 를 붙잡는다.
    tick = int(time.time()) if st.kind in _TICKING_KINDS else 0
    sig = (width, tick, id(st.data), i18n.get_locale())
    if sig == st._sig:
        return st.lines
    st._sig = sig
    t = i18n.t
    if st.data is None:
        key = "content.unavailable" if st.failed else "content.loading"
        st.lines = [[(t(key), "dim")]]
        return st.lines
    data = st.data
    srv = data.get("server") if isinstance(data, dict) else None
    if isinstance(srv, dict) and isinstance(srv.get("uptime"), (int, float)):
        data = dict(data)
        data["server"] = dict(srv, uptime=srv["uptime"] + (time.time() - st.recv))
    builder = DOC_BUILDERS.get(st.kind)
    try:
        blocks = builder(data, _client_info(app, data), t) if builder else []
    except Exception:            # noqa: BLE001 — 불신 자료가 합성을 죽이지 않는다
        blocks = []
    st.lines = fold(blocks, width)
    return st.lines


def state_for(app, pane_id, content=None):
    sts = getattr(app, "_content_states", None)
    if sts is None:
        sts = app._content_states = {}
    st = sts.get(pane_id)
    if st is not None and content is not None and st.kind != content.get("kind"):
        st = None
    if st is None and content is not None:
        st = sts[pane_id] = ContentState(content.get("kind"))
        # 처음 보이는 콘텐츠 패널 — 서버 자료를 달라(문서 §3.4).
        app.send_cmd("request_content", pane=pane_id)
    return st


def sync_panes(app, panes):
    """합성 때 부른다: 콘텐츠 패널이 처음 보이면 `request_content` 를 보내고, 사라진 패널의
    상태를 버린다."""
    live = set()
    for p in panes:
        c = p.get("content")
        if known(c):
            live.add(p["id"])
            state_for(app, p["id"], c)
    sts = getattr(app, "_content_states", None)
    if sts:
        for pid in [k for k in sts if k not in live]:
            del sts[pid]


def on_content(app, msg):
    """서버 `{"t":"content","pane","kind","data"}` 회신을 패널 id 로 짝지어 상태에 싣는다."""
    pid = msg.get("pane")
    sts = getattr(app, "_content_states", None) or {}
    st = sts.get(pid)
    if st is None or msg.get("kind") != st.kind:
        return False
    data = msg.get("data")
    st.data = data if isinstance(data, dict) else None
    st.failed = st.data is None
    st.recv = time.time()
    st._sig = None
    app._request_composite()
    return True


def active_pane(app):
    """활성 패널이 **이 클라가 그리는** 콘텐츠 패널이면 그 레이아웃 항목."""
    lay = app.layout
    if lay.get("popup"):
        return None
    act = lay.get("active")
    for p in lay.get("panes", []):
        if p.get("id") == act and known(p.get("content")):
            return p
    return None


def pane_at(app, x, y):
    for p in app.layout.get("panes", []):
        if known(p.get("content")) and p["x"] <= x < p["x"] + p["w"] \
                and p["y"] <= y < p["y"] + p["h"]:
            return p
    return None


def scroll(app, pane_id, delta) -> bool:
    st = (getattr(app, "_content_states", None) or {}).get(pane_id)
    if st is None:
        return False
    if st.apply("line", delta):
        app._request_composite()
    return True


def handle_key(app, event) -> bool:
    """활성 패널이 콘텐츠 패널이면 키를 여기서 먹는다 — `CONTENT_KEYS` 의 키는 스크롤·닫기,
    표에 없는 키는 **삼킨다**(`input` 을 안 보낸다). 먹었으면 True."""
    p = active_pane(app)
    if p is None:
        return False
    st = (getattr(app, "_content_states", None) or {}).get(p["id"])
    act = None
    for tok in (event.key, event.character):
        if tok and tok in CONTENT_KEYS:
            act = CONTENT_KEYS[tok]
            break
    if act is None or st is None:
        return True                       # 삼킨다
    if act[0] == "close":
        app.confirm_kill_tab()
    elif st.apply(act[0], act[1]):
        app._request_composite()
    return True


def tick(app) -> bool:
    """1초 틱 — 콘텐츠 패널이 보이면 업타임 줄이 늘도록 재합성하게 True."""
    return active_pane(app) is not None


# ── 그리기 ────────────────────────────────────────────────────────────────
def _role_style(app, role):
    from .clientutil import theme_color
    if role == "heading":
        return Style(color=theme_color(app, "primary"), bold=True)
    if role in ("key", "dim"):
        return Style(color="grey58")
    if role == "link":
        return Style(color=theme_color(app, "primary"), underline=True)
    if role == "th":
        return Style(bold=True)
    return DEFAULT_STYLE


def paint(app, cells, p, W, H):
    """패널 rect 를 비우고 문서를 그린다. 폴백 셀은 이 패널에서 안 그려진다."""
    x0, y0, w, h = p["x"], p["y"], p["w"], p["h"]
    for gy in range(max(0, y0), min(y0 + h, H)):
        for gx in range(max(0, x0), min(x0 + w, W)):
            cells[gy][gx] = (" ", DEFAULT_STYLE)
    st = state_for(app, p["id"], p["content"])
    st.rows = max(1, h)
    lines = build_lines(app, st, max(8, w - 1))
    st.clamp()
    styles = {}
    for ry in range(h):
        li = st.scroll + ry
        gy = y0 + ry
        if li >= len(lines) or not (0 <= gy < H):
            continue
        cx = x0
        for text, role in lines[li]:
            sty = styles.get(role)
            if sty is None:
                sty = styles[role] = _role_style(app, role)
            for ch in text:
                if char_advance(ch) == 0:
                    continue
                cw = _char_cells(ch)
                if cx + cw > x0 + w:
                    break
                if 0 <= cx < W:
                    clientrender.put_cell(cells, cx, gy, ch, sty, W, H)
                    if cw == 2 and cx + 1 < W:
                        cells[gy][cx + 1] = ("", sty)
                cx += cw
    # 스크롤바 흔적(맨 오른쪽 열): 넘칠 때만.
    if len(lines) > h and w >= 2 and 0 <= x0 + w - 1 < W:
        total = len(lines)
        thumb_h = max(1, h * h // total)
        top = (h - thumb_h) * st.scroll // max(1, total - h)
        for ry in range(h):
            gy = y0 + ry
            if 0 <= gy < H:
                ch = "█" if top <= ry < top + thumb_h else "│"
                cells[gy][x0 + w - 1] = (ch, Style(color="grey42"))

"""콘텐츠 탭의 한정 마크다운 — 짓는 쪽(escape)과 그리는 쪽(fold) (pytmux-844).

about · release-note 문서는 마크다운 텍스트로 짓고, 두 클라가 **같은 규칙**으로 접는다.
정본은 이 모듈이고 Rust `proto::content` 가 같은 규칙을 옮긴다 — 적합성 답지는
`client/scripts/gen_about.py` 가 이 모듈을 직접 불러 뜬다.

CommonMark 전체가 아니라 문서 지음새가 쓰는 만큼만이다(그래야 두 언어가 한 줄 한 줄 같게 접는다).

블록(줄 단위 · 소스 한 줄 = 화면 한 줄 이상 — 이어진 줄을 한 문단으로 합치지 않는다):
  ``# 글``(``#``~``######``) 제목 · 빈 줄 · ``---``/``***``/``___`` 구분선 ·
  ``- 글``(``*``·``+`` 도) 목록 — 앞 공백 두 칸이 한 단계(최대 3) ·
  ``|`` 로 시작하는 줄 묶음 + 둘째 줄이 ``|---|`` 이면 표 — 머리 칸이 전부 비면 머리 없는 표
  (첫 칸 = 이름 칸) · 첫 칸에서 시작하는 `````` 로 여닫는 코드 블록 · 나머지는 문단.
줄 안: ``**굵게**`` · `` `코드` `` · ``[글](주소)`` · ``<https://…>``(``http:``·``mailto:`` 도) ·
  ``\\`` 뒤의 ``\\`*[]<>|#-+_`` 는 글자 그대로.

서버가 준 글은 불신이다 — HTML 을 해석하지 않고, 줄 수에 상한을 두고, 링크는 보이기·누르기만 한다.
"""
from __future__ import annotations

from .cellwidth import char_cells as _char_cells

ESCAPABLE = "\\`*[]<>|#-+_"
MAX_LINES = 20000            # 소스 줄 상한(불신 입력)
MAX_CHARS = 4 << 20          # 소스 글자 상한
MAX_DEPTH = 3                # 목록 들여쓰기 단계 상한
_GAP = 2                     # 표 칸 사이
_SCHEMES = ("https://", "http://", "mailto:")


# ── 짓는 쪽 ───────────────────────────────────────────────────────────────
def one_line(s) -> str:
    """필드 하나를 한 줄로 — 줄바꿈·탭이 블록 문법(제목·표·목록)을 만들지 못하게 공백으로."""
    return str(s).replace("\r", " ").replace("\n", " ").replace("\t", " ")


def escape(s) -> str:
    """평문 → 마크다운 글자 그대로. 줄 안 표식과, 줄머리에서 블록이 될 수 있는 글자를 막는다."""
    s = one_line(s)
    out = []
    for ch in s:
        if ch in "\\`*[]<>|":
            out.append("\\")
        out.append(ch)
    r = "".join(out)
    # 줄머리 = 앞 공백 뒤 첫 글자(`  - x` 도 목록, `  ---` 도 구분선이 된다).
    k = len(r) - len(r.lstrip(" "))
    if r[k:k + 1] in ("#", "-", "+", "_"):
        r = r[:k] + "\\" + r[k:]
    return r


def autolink_ok(url) -> bool:
    """``<url>`` 로 써도 링크로 읽히나 — 아니면 짓는 쪽이 평문으로 낸다."""
    return isinstance(url, str) and url.startswith(_SCHEMES) and _url_ok(url)


def code_line(s) -> str:
    """코드 블록 안에 넣을 줄 — 첫 칸의 ``````` 가 블록을 닫지 못하게 한 칸 민다."""
    s = one_line(s)
    return " " + s if s.startswith("```") else s


# ── 줄 안 ────────────────────────────────────────────────────────────────
def _unescape(s: str) -> str:
    out, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n and s[i + 1] in ESCAPABLE:
            out.append(s[i + 1])
            i += 2
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _url_ok(u: str) -> bool:
    return bool(u) and not any(c.isspace() or c in "<>()" for c in u)


def inline(s: str, base: str) -> list:
    """한 줄 → 조각 [(글, 역할, 주소|None)]. 역할: base · bold · code · link."""
    out, buf = [], []
    bold = False
    i, n = 0, len(s)

    def flush():
        if buf:
            role = "bold" if bold and base != "th" else base
            out.append(("".join(buf), role, None))
            buf.clear()

    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in ESCAPABLE:
            buf.append(s[i + 1])
            i += 2
            continue
        if c == "`":
            j = s.find("`", i + 1)
            if j > i:
                flush()
                if j > i + 1:
                    out.append((s[i + 1:j], "code", None))
                i = j + 1
                continue
        if c == "*" and s.startswith("**", i):
            if bold:
                flush()
                bold = False
                i += 2
                continue
            if s.find("**", i + 2) != -1:
                flush()
                bold = True
                i += 2
                continue
        if c == "[":
            k = i + 1
            while k < n and s[k] != "]":
                k += 2 if (s[k] == "\\" and k + 1 < n) else 1
            if k + 1 < n and s[k] == "]" and s[k + 1] == "(":
                e = s.find(")", k + 2)
                url = s[k + 2:e] if e != -1 else ""
                if e != -1 and _url_ok(url):
                    flush()
                    text = _unescape(s[i + 1:k]) or url
                    out.append((text, "link", url))
                    i = e + 1
                    continue
        if c == "<":
            e = s.find(">", i + 1)
            url = s[i + 1:e] if e != -1 else ""
            if e != -1 and url.startswith(_SCHEMES) and _url_ok(url):
                flush()
                out.append((url, "link", url))
                i = e + 1
                continue
        buf.append(c)
        i += 1
    flush()
    return out


def plain(s: str) -> str:
    return "".join(t for t, _r, _u in inline(s, "text"))


# ── 접기 ──────────────────────────────────────────────────────────────────
def cells(s: str) -> int:
    return sum(_char_cells(c) for c in s)


def _merge(line: list) -> list:
    """이웃한 같은 (역할, 주소) 조각을 붙이고 빈 조각을 버린다."""
    out = []
    for t, r, u in line:
        if not t:
            continue
        if out and out[-1][1] == r and out[-1][2] == u:
            out[-1] = (out[-1][0] + t, r, u)
        else:
            out.append((t, r, u))
    return out


def _tokens(spans: list) -> list:
    """조각 → 공백 덩어리·낱말 덩어리 토큰(역할·주소를 지닌다)."""
    toks = []
    for text, role, url in spans:
        cur, sp = "", None
        for ch in text:
            s = ch == " "
            if sp is None or s == sp:
                cur += ch
            else:
                toks.append((cur, role, url))
                cur = ch
            sp = s
        if cur:
            toks.append((cur, role, url))
    return toks


def _rstrip(line: list) -> list:
    line = list(line)
    while line:
        t, r, u = line[-1]
        s = t.rstrip(" ")
        if s:
            line[-1] = (s, r, u)
            break
        line.pop()
    return line


def _cut(text: str, avail: int):
    """앞에서 셀 폭 avail 만큼 — 한 글자도 안 들어가면 한 글자는 낸다(무한 루프 방지)."""
    w = 0
    for i, ch in enumerate(text):
        cw = _char_cells(ch)
        if w + cw > avail:
            return (text[:i], text[i:]) if i else (text[:1], text[1:])
        w += cw
    return text, ""


def wrap(spans: list, width: int, prefix: str = "", prefix_role: str = "text") -> list:
    """조각 목록 → 접은 줄들. 첫 줄 앞에 prefix, 이어진 줄은 그 폭만큼 들여 쓴다."""
    lead = cells(prefix)
    avail = max(1, width - lead)
    rows, cur, curw = [], [], 0
    for text, role, url in _tokens(spans):
        tw = cells(text)
        if curw + tw <= avail:
            cur.append((text, role, url))
            curw += tw
            continue
        if not text.strip(" "):
            continue
        if any(t.strip(" ") for t, _r, _u in cur):
            rows.append(cur)
        cur, curw = [], 0
        while tw > avail:
            piece, text = _cut(text, avail)
            rows.append([(piece, role, url)])
            tw = cells(text)
        if text:
            cur, curw = [(text, role, url)], tw
    if any(t.strip(" ") for t, _r, _u in cur) or not rows:
        rows.append(cur)
    out = []
    for j, row in enumerate(rows):
        head = prefix if j == 0 else " " * lead
        out.append(_merge(([(head, prefix_role, None)] if head else []) + _rstrip(row)))
    return out


def _trunc_spans(spans: list, w: int) -> list:
    """조각을 셀 폭 w 로 — 넘치면 w-1 까지 담고 그 자리 역할로 «…»."""
    if sum(cells(t) for t, _r, _u in spans) <= w:
        return list(spans)
    out, used = [], 0
    for t, r, u in spans:
        acc = ""
        for ch in t:
            cw = _char_cells(ch)
            if used + cw > max(0, w - 1):
                out.append((acc + "…", r, u))
                return out
            acc += ch
            used += cw
        out.append((acc, r, u))
    return out


def _split_row(line: str) -> list:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells_, cur, i = [], [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            # `\|` 는 칸 안의 글자 `|`(코드 조각 안에서도 — GFM 과 같다). 나머지 escape 는 줄 안이 푼다.
            cur.append("|" if s[i + 1] == "|" else s[i:i + 2])
            i += 2
            continue
        if s[i] == "|":
            cells_.append("".join(cur).strip())
            cur = []
        else:
            cur.append(s[i])
        i += 1
    cells_.append("".join(cur).strip())
    return cells_


def _is_sep(line: str) -> bool:
    cs = _split_row(line)
    return bool(cs) and all(c.strip(":") and set(c.strip(":")) == {"-"} for c in cs)


def _fold_table(rows_src: list, width: int) -> list:
    head = _split_row(rows_src[0])
    body = [_split_row(r) for r in rows_src[2:]]
    k = max([len(head)] + [len(r) for r in body])
    head += [""] * (k - len(head))
    body = [r + [""] * (k - len(r)) for r in body]
    headless = not any(head)

    def base(c):
        return ("key" if c == 0 else "value") if headless else "td"

    hspans = [[(plain(h), "th", None)] if h else [] for h in head]
    bspans = [[inline(x, base(c)) for c, x in enumerate(r)] for r in body]
    ws = [max([0 if headless else cells(plain(head[c]))]
              + [sum(cells(t) for t, _r, _u in r[c]) for r in bspans]) for c in range(k)]
    budget = max(k, width - _GAP * (k - 1))
    while sum(ws) > budget:
        m = max(range(k), key=lambda c: ws[c])
        if ws[m] <= 3:
            break
        ws[m] -= 1

    def line(row, roles):
        segs = []
        for c, sp in enumerate(row):
            sp = _trunc_spans(sp, ws[c])
            used = sum(cells(t) for t, _r, _u in sp)
            pad = ws[c] - used + (_GAP if c < k - 1 else 0)
            segs.extend(sp)
            if pad > 0:
                segs.append((" " * pad, roles(c), None))
        return _merge(_rstrip(segs))

    out = []
    if not headless:
        out.append(line(hspans, lambda c: "th"))
        out.append([("─" * min(width, sum(ws) + _GAP * (k - 1)), "dim", None)])
    out.extend(line(r, base) for r in bspans)
    return out


def _list_item(line: str):
    """``  - 글`` → (단계, 글) — 목록이 아니면 None."""
    n = len(line) - len(line.lstrip(" "))
    rest = line[n:]
    if len(rest) >= 2 and rest[0] in "-*+" and rest[1] == " ":
        return min(n // 2, MAX_DEPTH), rest[2:]
    if rest in ("-", "*", "+"):
        return min(n // 2, MAX_DEPTH), ""
    return None


def _heading(line: str):
    n = len(line) - len(line.lstrip("#"))
    if 1 <= n <= 6 and (len(line) == n or line[n] == " "):
        return line[n:].strip(" ")
    return None


def bullet(depth: int) -> str:
    return "  " * depth + ("• " if depth == 0 else "– ")


def fold(md, width: int) -> list:
    """마크다운 → 줄 목록. 줄 = [(글, 역할, 주소|None), …].
    역할: heading · text · bold · code · pre(코드 블록 줄) · link · key · value · th · td · dim."""
    width = max(8, int(width))
    if not isinstance(md, str):
        return []
    src = md[:MAX_CHARS].replace("\r\n", "\n").split("\n")
    if src and src[-1] == "":
        src.pop()                        # 끝 줄바꿈은 빈 줄이 아니다
    src = src[:MAX_LINES]
    lines = []
    i, n = 0, len(src)
    while i < n:
        ln = src[i]
        i += 1
        if ln.startswith("```"):
            while i < n and not src[i].startswith("```"):
                for piece in wrap([(src[i], "pre", None)], width):
                    lines.append(piece)
                i += 1
            i += 1                       # 닫는 줄(없으면 끝)
            continue
        st = ln.strip(" ")
        if not st:
            lines.append([])
            continue
        h = _heading(ln)
        if h is not None:
            lines.append([("# " + plain(h), "heading", None)])
            continue
        if st in ("---", "***", "___"):
            lines.append([("─" * width, "dim", None)])
            continue
        if st.startswith("|"):
            j = i
            while j < n and src[j].strip(" ").startswith("|"):
                j += 1
            if j - i >= 1 and _is_sep(src[i]):
                lines.extend(_fold_table([ln] + src[i:j], width))
                i = j
                continue
        li = _list_item(ln)
        if li is not None:
            depth, rest = li
            lines.extend(wrap(inline(rest, "text"), width, bullet(depth)))
            continue
        lines.extend(wrap(inline(ln, "text"), width))
    return lines

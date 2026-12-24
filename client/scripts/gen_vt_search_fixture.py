#!/usr/bin/env python3
"""스크롤백 검색 오라클 — 정본 `model.compile_search`·`search_spans` 와 서버의 행 찾기에서 뽑는다.

Rust 쪽(`crates/vt/tests/search_oracle.rs`)이 같은 검색어를 같은 글·같은 패널에 넣어 견준다.

    {"tables":  {"assigned"|"word"|"digit"|"space": [[처음, 끝], …], "fold": [글자 묶음, …]},
     "texts":   [글, …],
     "queries": [[검색어, 오류 글 | null, [[글 번호, [[시작, 끝], …]], …]], …],
     "panes":   [{"cols", "rows", "data": base64, "searches": [[검색어, "up"|"down", 맞은 절대 행들], …]}, …]}

구간은 글자(코드포인트) 자리다. 맞은 데가 없는 글은 안 적는다. `tables` 는 글자 분류와 «대소문자를 무시하면
같은 글자» 의 전수다(`fold` = 묶음마다 코드포인트 차례로 이은 글).

정본이 `OverflowError` 를 던지는 검색어(되풀이 수가 2^32 이상)는 오류 글을 `"overflow"` 로 적는다.

    python3 scripts/gen_vt_search_fixture.py [--pytmux ..] [--fuzz 700] [--seed 0] [--out …]
"""

import argparse
import base64
import json
import os
import random
import re
import sys
import types
import unicodedata
import warnings

TEXTS = [
    "", " ", "a", "aaa", "aab", "abab", "ab", "b", "abcabc", "ABC abc AbC", "foo bar_baz 42", "x=1; y=22; z=333",
    "error: file not found (code 404)", "Warning: 3 tests FAILED, 12 passed", "C:\\Users\\x\\a.txt", "/usr/local/bin/python3.12",
    "2026-12-23 04:05:06.789 [INFO] 시작", "https://example.org/a?b=c&d=e#f", "{\"key\": [1, 2, {}]}", "a{2} a{,3} a{x} {}", "^$.*+?()[]|",
    "한글 텍스트와 English 섞임", "가나다가나다 라마바", "漢字かなカナ ｶﾅ", "👨\u200d👩\u200d👧 이모지 👍🏽", "e\u0301 é É E\u0301", "ǅ ǆ Ǆ ĳ",
    "STRASSE straße ẞ", "İstanbul ıslak I i", "ſtop Stop K Kelvin Å å Ω ω ϴ θ ϑ", "µ μ Μ ς σ Σ", "ͅ ι Ι \u1fbe", "ﬅ ﬆ ᾳ ᾼ ᲀ В в",
    "٣ ３ 3 ² Ⅷ ① ⅓", "a\u00a0b\u2003c\u3000d\u001ce", "line1\nline2\n", "\n", "a\n", "\ta\x0bb\x0c", "__init__ _x x_ -x-", "ⓐⒶ 🄰 𝐀 𐐀𐐨",
    "aaaaaaaaaab", "a-b_c.d e", "0x1F 0b10 1e-9", "tail   spaces", "क्षि नमस्ते १२", "\u00aa\u00ba ʰ ⁿ",
]

# 손으로 고른 식 — 뒤의 묶음은 틀렸거나(정본의 오류 글까지 견준다) 우리가 거절하는 문법이다.
PATTERNS = r"""
a|A|.|..|a.c|abc|\w+|\W+|\d+|\D+|\s+|\S+|\bfoo\b|\b|\B|\Ba\B|^|$|^a|a$|^a*$|^\s*$|\Aa|b\Z|\A\w+\Z
[abc]|[a-c]+|[^a-c]+|[A-C]|[]a]|[^]a]|[a-]|[-a]|[a\-c]|[\w.]+|[\W]|[^\w]+|[^\W\d]+|[\d-]+|[\s\S]+|[\]\[]|[.]|[\\]|[\b]|[^a]|[^\d\s]+
a*|a+|a?|a*?|a+?|a??|a{2}|a{2,}|a{,2}|a{1,2}|a{2}?|a{1,2}?|a{0}|a{0,0}b|(ab)+|(?:ab)+|(ab)*|(a|b)*|(a|b)+?c|(?:a|ab)(?:c|bcd)?|(a|ab)(c|bcd)(d*)
a|b|c|abc|ab|a||b||a|ab|abc|(|a)+|(a|)+|(|a)*b|(a*)*|(a*)+|(a*?)*|(a??)*b|(|a){0,3}b|(|ab|a){0,2}|(|ab|a){2,3}|(?:|ab|a){1,4}?b|(\b|a)*|(^|a)+|($|a)*
(a+)+$|(a|aa)+$|(a|a?)+$|(\w+\s?)*$|([a-z]+)*=|(.*)*x|(.*?,){3}|(x+x+)+y|((a*)*)*|((a?){3}){2}b|(()|a)+|(){5}|((){3}){4}a|(?:a?){20}a{20}
a{|a{}|a{x}|a{1|a{1,|a{,}|a{,x}|{|{}|{a|x{2}{|a{2}b{3}|a\{2\}|[{}]+|}|]|a]
가|가나|[가-힣]+|[가-나]|[^가-힣]+|한글.*섞임|(?:가나다){2}|\w+와|漢|[一-龥]+|[ぁ-ヿ]+|👍|👨.👩|é|e.|[À-Ö]+|[à-ö]+|ǆ|ß|ẞ|[ß]|[ẞ]|i|I|ı|İ|[ı]|[i]|[H-J]+|[h-j]+|[İ-ı]
k|K|[j-l]|[J-L]|[\u2100-\u2200]|s|ſ|[r-t]|å|Å|ω|Ω|θ|ϴ|ϑ|µ|μ|ς|Σ|[α-ω]+|[Α-Ω]+|[^α-ω]+|ι|ͅ|ﬅ|ﬆ|в|ᲀ|[Ꭰ-Ᏼ]|𐐀|[𐐀-𐐧]|[𐐨-𐑏]|[\U00010000-\U0010ffff]+|[\x00-\uffff]+|[^\x00-\x7f]+
\x41|\x61+|\u0041|\U00000041|\101|\060|\0|\07|[\101]|[\x41-\x43]+|[\n]|\n|\t|\v|\f|\r|\a|\.|\*|\/|\-|\ |\_|\"|\가|\\|\ud800|[\ud800-\udfff]|[\ud000-\ue000]+
(?i)a|(?i)|(?s).|(?s).+|.+|(?m)^|(?m)^l\w+|(?m)\w+$|line\d$|(?ms)^.*$|(?u)\w|(?im)(?s)^.|(?#note)a|a(?#note)+|(?P<n>a)b|(?P<n>a)(?P<m>b)|(?P<이름>가)
(|)|()|a)|(a|((a)|(?|(?P|(?P<|(?P<>a)|(?P<1>a)|(?P<a b>a)|(?P<a'b>a)|(?P<n|(?P<n>a)(?P<n>b)|(?P=n)|(?P=|(?P=n|(?Px)|(?P\d)|(?z)|(?\d)|(?<a)|(?<|(?#abc
[|[]|[^]|[^|[a|[a-|[z-a]|[\d-z]|[a-\d]|[a-\q]|[\q]|[\8]|[\400]|[\x]|[\xg]|[\x1|[\u12]|[\U0011ffff]|[\A]|[\Z]|[\B]|[\N]|[a\
*|+|?|{1}|{1,2}|^*|$+|\b*|\A?|a**|a*+*|a+*|a{1}{2}|a{2,1}|a???|a?*|(*|(*a)|(|*)|a|*|(?:+)|(a)**|(?i)*
\|a\|\q|\8|\9a|\1|\12|\400|\777|(a)\2|(a\1)|\xg|\x1|\u12|\U0011ffff|\U123|\N|\NX|\c|\Q|\e|\p{L}|\z|\_\k
(?L)a|(?au)a|(?ua)a|(?iz)a|(?i|(?i;)a|(?i\d)a|a(?i)|a(?i)b|(a(?i))|b|(?i)a|(?s)a|(?i)b
""".strip("\n")

# 우리 엔진에 없는 문법 — 파이썬에서는 맞거나 틀린다. Rust 는 늘 RegexUnsupported 다.
UNSUPPORTED = [
    r"(a)\1", r"(?P<n>a)(?P=n)", r"a(?=b)", r"a(?!b)", r"(?<=a)b", r"(?<!a)b", r"a*+", r"a++b", r"a?+", r"a{1,2}+",
    r"(?>a+)b", r"(a)?(?(1)b|c)", r"\N{EM DASH}", r"[\N{DIGIT ONE}]", r"(?i:a)b", r"(?-i:A)", r"(?s-i:a.)", r"(?a)\w", r"(?x) a b",
]

ODD = ["re:", "re:" + "a" * 200, "re:" + "a" * 201, "re:" + "가" * 200, "re:" + "[" * 201, "re:a{4294967295}", "re:a{4294967294,}b",
       "re:a{99999999999999999999}", "re:a{0,4294967296}", "re:a\nb(", "re:\n\n*", "re:x\n[z-a]", "re:line1\nline2", "re:re:", "RE:a", "re", ":"]

LITERALS = ["a", "ABC", "가나", "é", "É", "ß", "ẞ", "i", "I", "ı", "İ", "K", "k", "ſ", "μ", "µ", "σ", "ς", "θ", "ϴ", "ι", "ﬆ", "В", "ǅ", "𐐀",
            ".*", "a{2}", "(", "\\", "^$", " ", "", "   ", "\u200d", "👩", "ASS", "ss", "tail   spaces", "not found", "aa", "abab"]


def split_patterns(block):
    """줄마다 `|` 로 이은 식들. 식 안의 `|` 와 헷갈리므로 **괄호·대괄호 밖**의 것만 가르고, 줄 전체도 하나로 쓴다."""
    out = []
    for line in block.split("\n"):
        out.append(line[:200])
        depth, cls, cur, i = 0, False, "", 0
        while i < len(line):
            c = line[i]
            if c == "\\" and i + 1 < len(line) and line[i + 1] != "|":
                cur += line[i:i + 2]
                i += 2
                continue
            if cls:
                cls = c != "]" or cur.endswith(("[", "[^"))
            elif c == "[":
                cls = True
            elif c in "()":
                depth = max(0, depth + (1 if c == "(" else -1))
            elif c == "|" and not depth:
                out.append(cur)
                cur, i = "", i + 1
                continue
            if cls and c == "|":             # 안 닫힌 묶음은 줄 끝까지 먹는다 — 거기서 끊는다
                out.append(cur)
                cur, cls, depth, i = "", False, 0, i + 1
                continue
            cur += c
            i += 1
        out.append(cur)
        out += line.split("|")               # 안 닫힌 괄호까지 낱개로도
    return [p for p in dict.fromkeys(out) if p]


ATOMS = ["a", "b", "c", "ab", "A", "가", "나", ".", r"\w", r"\d", r"\s", r"\W", "[ab]", "[^a]", "[a-c]", "[가-나]", r"[\d\s]", " ", "1", "-", "é", "s", "k", ""]
EDGES = ["^", "$", r"\b", r"\B", r"\A", r"\Z"]
QUANT = ["*", "+", "?", "*?", "+?", "??", "{2}", "{0,2}", "{1,3}", "{,2}?", "{2,}", "{0}"]
BROKEN = ["(", ")", "[", "]", "{", "}", "*", "+", "?", "|", "\\", "-", "^", "(?", "(?:", "(?P<x>", "\\x", "{1", ",", "\\1", "(?i)", "\\Q", "[^", "a-"]


def fuzz_pattern(rng, depth=0):
    parts = []
    for _ in range(rng.randint(1, 3)):
        k = rng.random()
        if k < .3 and depth < 3:
            p = rng.choice(("(", "(?:")) + fuzz_pattern(rng, depth + 1) + ")"
        elif k < .4:
            parts.append(rng.choice(EDGES))
            continue
        else:
            p = rng.choice(ATOMS)
        if p and rng.random() < .45:
            p = (p if len(p) == 1 or p[0] in "([\\" else "(?:%s)" % p) + rng.choice(QUANT)
        parts.append(p)
    s = "".join(parts)
    return s + "|" + fuzz_pattern(rng, depth + 1) if depth < 3 and rng.random() < .3 else s


def fuzz_text(rng):
    return "".join(rng.choice("aaabbc A가나1 -éSk_\n") for _ in range(rng.randint(0, 12)))


def explodes(query):
    """정본이 긴 글에서 끝나지 않을 수 있는 식인가 — 안에 갈래나 되풀이가 든 묶음을 되풀이한다."""
    bare = re.sub(r"\((?:\?:)?[^()*+?{|]*\)[*+{]", "", query)
    return re.search(r"\)[*+{]", bare) is not None


def tables():
    import _sre
    from re._casefix import _EXTRA_CASES
    chars = [c for c in map(chr, [*range(0xD800), *range(0xE000, 0x110000)])
             if unicodedata.category(c) not in ("Cn", "Co")]

    def runs(ok):
        out = []
        for n in (ord(c) for c in chars if ok(c)):
            if out and out[-1][1] + 1 == n:
                out[-1][1] = n
            else:
                out.append([n, n])
        return out

    groups = {}
    for c in chars:
        lo = _sre.unicode_tolower(ord(c))
        groups.setdefault(min((lo, *_EXTRA_CASES.get(lo, ()))), []).append(c)
    return {
        "assigned": runs(lambda c: True),
        "word": runs(lambda c: c.isalnum() or c == "_"),
        "digit": runs(str.isdecimal),
        "space": runs(str.isspace),
        "fold": sorted("".join(g) for g in groups.values() if len(g) > 1),
    }


def ask(model, query, texts):
    try:
        rx, err = model.compile_search(query)
    except OverflowError:
        return [query, "overflow", []]
    if rx is None:
        return [query, err, []]
    hits = [(i, model.search_spans(rx, t)) for i, t in enumerate(texts)]
    return [query, None, [[i, s] for i, s in hits if s]]


PANE_QUERIES = ["needle", "re:need\\w+", "re:^row 0[0-4]\\d", "re:가나다$", "re:\\bNEEDLE\\b.*\\d", "re:[가-힣]+ [a-z]+", "re:x*", "re:^$", "re:한.|漢字",
                "re:(\\d)+ (?:가|나)+", "re:edge\\s*$", "re:🚀+", "re:[^ -~]+$", "re:없는말", "re:(", "re:(a)\\1", "re:e\\u0301"]


def pane_cases(model, server):
    """진짜 패널의 스크롤백·화면에 걸쳐 `search` 로 걸어간 자리. 넓은 글자·접힌 줄·색이 섞인다."""
    out = []
    for cols, rows, n in ((24, 6, 40), (40, 10, 25), (13, 4, 30)):
        lines = []
        for i in range(n):
            lines.append("row %03d \x1b[3%dm가나다\x1b[0m needle %s" % (i, i % 8, ["", "한글 漢字", "past the edge", "🚀🚀 é", "e\u0301"][i % 5]))
            if i % 7 == 3:
                lines.append("")
        data = "\r\n".join(lines).encode()
        p = model.Pane(-1, -1, cols, rows)
        p.feed(data)
        srv = types.SimpleNamespace(_fold_search_hit=lambda *_a: None)
        sess = types.SimpleNamespace(active_window=types.SimpleNamespace(active_pane=p))
        walks = []
        for q in PANE_QUERIES:
            for way in ("up", "down"):
                p.search_query, p._match_abs, p.scroll = "", None, 0 if way == "up" else p._history_len()
                hits = []
                for k in range(6):
                    for _ in server.Server._pane_search_steps(srv, sess, "" if k else q, way, rows=None, client=None):
                        pass
                    hits.append([p._match_abs, p.scroll])
                marked = [p.render(True)[0]] if p._match_abs is not None else []
                walks.append([q, way, hits, marked])
        out.append({"cols": cols, "rows": rows, "data": base64.b64encode(data).decode(), "searches": walks})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pytmux", default="..", help="pytmux 저장소 경로")
    ap.add_argument("--out", default=os.path.join("crates", "vt", "tests", "fixtures", "vt_search.json"))
    ap.add_argument("--fuzz", type=int, default=700, help="무작위 식 수")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, os.path.abspath(args.pytmux))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    # `tables` 의 글자 분류(assigned·word …)는 이 파이썬의 유니코드 표를 그대로 뜬다 — 판이 다르면
    # 구간이 갈린다(15.0 → 15.1 에서 U+2FFC..2FFF 가 배정됐다). 폭 표와 같은 기준 판에서만 뽑고,
    # 다른 상자에서는 「못 잰다」(rc 3)로 답한다 — 신선도 게이트가 낡음으로 읽지 않게(pytmux-224).
    from gen_vt_width_tables import RC_WRONG_VERSION, wrong_version
    why = wrong_version()
    if why:
        print(why, file=sys.stderr)
        return RC_WRONG_VERSION
    warnings.simplefilter("ignore")          # 「Possible nested set」 류
    from pytmuxlib import cellwidth, model, server
    cellwidth.set_ambiguous_wide(False)

    rng = random.Random(args.seed)
    texts = TEXTS + [fuzz_text(rng) for _ in range(60)]
    queries = ["re:" + p for p in split_patterns(PATTERNS) + UNSUPPORTED] + ODD + LITERALS
    small = [i for i, t in enumerate(texts) if len(t) <= 12]
    fuzzed = []
    for i in range(args.fuzz):
        p = fuzz_pattern(rng)
        if i % 4 == 0:                       # 넷에 하나는 깨뜨린다
            at = rng.randint(0, len(p))
            p = p[:at] + rng.choice(BROKEN) + p[at + rng.randint(0, 2):]
        fuzzed.append("re:" + p[:200])
    answers, brief = [], set(fuzzed)
    for q in dict.fromkeys(queries + fuzzed):
        if q in brief or explodes(q):
            a = ask(model, q, [t if i in small else "" for i, t in enumerate(texts)])
            answers.append(a + [1])          # 넷째 칸 = 짧은 글만 견준다
        else:
            answers.append(ask(model, q, texts))
    doc = {"tables": tables(), "texts": texts, "small": small, "queries": answers, "panes": pane_cases(model, server)}
    dump = lambda v: json.dumps(v, ensure_ascii=True, separators=(",", ":"))    # noqa: E731
    parts = ['"%s": %s' % (k, "[\n%s\n]" % ",\n".join(map(dump, v)) if k in ("queries", "panes") else dump(v))
             for k, v in doc.items()]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fp:
        fp.write("{\n%s\n}\n" % ",\n".join(parts))
    bad = sum(a[1] is not None for a in answers)
    print(f"검색어 {len(answers)}(오류 {bad}) · 글 {len(texts)} → {args.out} ({os.path.getsize(args.out) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

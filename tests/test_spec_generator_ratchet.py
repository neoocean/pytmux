"""GUI 픽스처 생성기의 **정본 의존 수** 래칫(pytmux-779 관문).

`client/scripts/gen_*.py` 가 파이썬 정본(`pytmuxlib`)에 기대는 수를 센다. 표가 언어 중립 스펙
(`pytmuxlib/spec/*.json`)으로 올라갈 때마다 이 수가 줄고, **늘면 운다**(래칫 — 올리지 않는다).

«기댄다» 는 import 만이 아니다(1단계 분류 표의 관찰 — 소스 걷기 생성기는 import 없이
`pytmuxlib/…py` 를 파일로 읽는다). 그래서 토큰으로 판정한다. 독스트링·주석은 빼고:

  · 이름 토큰 `pytmuxlib`(import 문·속성 접근) → 기댄다.
  · 문자열에 `pytmuxlib` 이 들어 있으면 기댄다 — 단 두 모양만 스펙 읽기로 봐준다:
    ⓐ 문자열이 정확히 `"pytmuxlib"` 이고 바로 다음 문자열 토큰이 `"spec"`
       (`os.path.join(root, "pytmuxlib", "spec", …)`),
    ⓑ 문자열이 `pytmuxlib/spec/` 로 시작.
    공백이 든 문자열은 **글**(픽스처 `_comment` 의 출처 표기 · 오류 문구)이라 세지 않는다 —
    경로·모듈 이름(`pytmuxlib/claude/x.py`·`pytmuxlib.ime.oskbd`)은 공백이 없다.
  · 기대는 형제 생성기를 `import gen_X` 하면 기댄다(전이).

스펙만 읽게 옮겼으면 `CEILING` 을 새 수로 **내린다**.
"""
import ast
import glob
import io
import os
import tokenize

import harness  # noqa: F401 (경로 설정)

#: 2026-12-08 · 55개 중 theme_names·box_fixture·key_bytes·notice_levels·pct_levels·row_tags·
#: canon_phrases·setting_labels·categories 가 스펙만 읽는다.
CEILING = 46

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_GEN = os.path.join(_ROOT, "client", "scripts")

#: 스펙만 읽는다고 약속한 생성기 — 이 목록은 줄지 않는다(되돌아가면 운다).
SPEC_ONLY = ("gen_theme_names", "gen_box_fixture", "gen_key_bytes",
             "gen_notice_levels", "gen_pct_levels", "gen_row_tags",
             "gen_canon_phrases", "gen_setting_labels", "gen_categories")


def _docstring_starts(src):
    starts = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                starts.add((body[0].lineno, body[0].col_offset))
    return starts


def _strings(src):
    """(종류, 값) 차례 — 독스트링·주석 제외. f-string 조각은 ("f", 원문)."""
    skip = _docstring_starts(src)
    out = []
    fstart = getattr(tokenize, "FSTRING_START", None)
    fmid = getattr(tokenize, "FSTRING_MIDDLE", None)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.NAME:
            out.append(("n", tok.string))
        elif tok.type == tokenize.STRING:
            if tok.start in skip:
                continue
            try:
                val = ast.literal_eval(tok.string)
            except (ValueError, SyntaxError):
                val = tok.string
            out.append(("s", val if isinstance(val, str) else str(val)))
        elif fstart is not None and tok.type == fmid:
            out.append(("f", tok.string))
    return out


def _own_dependency(src):
    """정본에 기대는 첫 증거(없으면 None) + 이 파일이 import 하는 형제 생성기 이름들."""
    toks = _strings(src)
    siblings = set()
    reason = None
    for i, (kind, val) in enumerate(toks):
        if kind == "n":
            if val == "pytmuxlib" and reason is None:
                reason = "이름 pytmuxlib(import/속성)"
            if val == "import" and i + 1 < len(toks) and toks[i + 1][1].startswith("gen_"):
                siblings.add(toks[i + 1][1])
            continue
        if "pytmuxlib" not in val or reason is not None:
            continue
        if any(c.isspace() for c in val):
            continue  # 글(출처 표기·오류 문구)이지 경로가 아니다
        if kind == "s" and val == "pytmuxlib":
            nxt = next((v for k, v in toks[i + 1:] if k == "s"), None)
            if nxt == "spec":
                continue
        if kind == "s" and val.replace("\\", "/").startswith("pytmuxlib/spec/"):
            continue
        reason = f"문자열 {val[:60]!r}"
    return reason, siblings


def classify(gen_dir=_GEN):
    """{생성기 이름: 기대는 이유 또는 None}."""
    own = {}
    for path in sorted(glob.glob(os.path.join(gen_dir, "gen_*.py"))):
        name = os.path.splitext(os.path.basename(path))[0]
        with open(path, encoding="utf-8") as fp:
            own[name] = _own_dependency(fp.read())
    res = {n: r for n, (r, _) in own.items()}
    changed = True
    while changed:  # 형제 import 전이
        changed = False
        for n, (_, sibs) in own.items():
            if res[n] is None:
                dep = next((s for s in sorted(sibs) if res.get(s)), None)
                if dep:
                    res[n] = f"형제 {dep} 를 import"
                    changed = True
    return res


def test_generator_canon_dependency_does_not_grow():
    res = classify()
    assert len(res) >= 50, f"생성기를 못 찾았다({len(res)}) — 경로가 옮겨졌나?"
    dep = sorted(n for n, r in res.items() if r)
    free = sorted(n for n, r in res.items() if not r)
    assert len(dep) <= CEILING, (
        f"정본에 기대는 생성기가 {len(dep)}개로 래칫 {CEILING} 위다.\n"
        f"  스펙만 읽는 것: {free}")
    assert len(dep) == CEILING, (
        f"정본에 기대는 생성기가 {len(dep)}개로 줄었다 — CEILING 을 {len(dep)} 로 내리고 "
        f"SPEC_ONLY 에 더할 것. 스펙만 읽는 것: {free}")


def test_spec_only_generators_stay_spec_only():
    res = classify()
    back = {n: res.get(n, "파일이 없다") for n in SPEC_ONLY if res.get(n, "x")}
    assert not back, f"스펙만 읽던 생성기가 정본에 다시 기댄다: {back}"


def test_classifier_bites():
    """오라클 자가검사 — 합성 생성기로 판정이 무는지 잰다."""
    import tempfile
    cases = {
        "gen_a_import": "import json\nfrom pytmuxlib import clientutil\n",
        "gen_b_spec": '"""pytmuxlib 을 문서에서 말해도 된다."""\nimport os\n'
                      'p = os.path.join("r", "pytmuxlib", "spec", "x.json")\n',
        "gen_c_walk": 'import os\np = os.path.join("r", "pytmuxlib", "claude", "x.py")\n',
        "gen_d_impmod": 'import importlib\nm = importlib.import_module("pytmuxlib.ime.oskbd")\n',
        "gen_e_sibling": "import gen_c_walk\n",
        "gen_f_specpath": 'p = "pytmuxlib/spec/x.json"\n',
        "gen_g_fstr": 'r = "x"\np = f"{r}/pytmuxlib/claude/x.py"\n',
        "gen_h_prose": 'out = {"_comment": "출처 = pytmuxlib/clientutil.py::_X"}\n',
    }
    with tempfile.TemporaryDirectory() as d:
        for n, body in cases.items():
            with open(os.path.join(d, n + ".py"), "w", encoding="utf-8") as fp:
                fp.write(body)
        res = classify(d)
    got = {n: bool(r) for n, r in res.items()}
    assert got == {"gen_a_import": True, "gen_b_spec": False, "gen_c_walk": True,
                   "gen_d_impmod": True, "gen_e_sibling": True, "gen_f_specpath": False,
                   "gen_g_fstr": True, "gen_h_prose": False}, res

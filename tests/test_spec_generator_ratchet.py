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

★ **혼합 생성기**(표 + 행동 탐침/소스 걷기)는 위 수로는 안 줄어든다 — 탐침·AST 몫이 정본에 계속
기댄다. 그 생성기들의 **표 몫**이 명세를 읽는다는 것은 `TABLES_FROM_SPEC` 이 따로 잰다(슬라이스 8 ·
사용자 결정 2026-12-08: 혼합의 표 몫까지 옮기면 이슈를 닫는다 · 행동 탐침·소스 걷기는 범위 밖).
"""
import ast
import glob
import io
import os
import tokenize

import harness  # noqa: F401 (경로 설정)

#: 2026-12-08 · 55개 중 theme_names·box_fixture·key_bytes·notice_levels·pct_levels·row_tags·
#: canon_phrases·setting_labels·categories 가 스펙만 읽는다.
#: 2026-12-09 · +1 = `gen_ime_autoswitch`(pytmux-866). ⚠ 래칫을 올린 유일한 예외다 — 옮길 «표»가
#: 없다: 판정의 데이터는 처음부터 언어 중립 파일(`pytmuxlib/ime/data/*.txt`)이라 Rust 가 그대로 읽고,
#: 그 생성기가 정본에 기대는 몫은 **순수 함수의 행동**(to_hangul·judge 의 답)뿐이다(사용자 승인 2026-12-09).
#: 2026-12-10 · +1 = `gen_pane_input_state`(pytmux-858). 두 번째 예외 — 이것도 옮길 «표»가 없다: 정본
#: `on_key` 를 실제로 눌러 «선택 중 제 것 아닌 키» 의 반응을 뽑는 **행동 탐침**이다(사용자 승인 2026-12-10).
CEILING = 48

#: Rust **서버** 이식(pytmux-1026~1044)의 **정본 오라클** 생성기 — 위 래칫과 따로 센다(pytmux-1050).
#:
#: 이 래칫이 재는 것은 «GUI 픽스처 생성기가 정본에 기대는 수» 다(pytmux-779): GUI 가 읽는 **표**가
#: 언어 중립 명세로 올라가면 줄어든다. 서버 이식의 생성기는 그 축이 아니다 — 정본 서버의 **행동**
#: (바이트 열을 먹인 뒤의 격자 · 명령의 회신 · 판독 결과)을 그대로 떠서 Rust 서버가 같은 값을 내는지
#: 대조하는 오라클이고(pytmux-1027 「R02 정본 오라클 픽스처」), 옮길 «표» 가 없다. 정본에서 떼는
#: 순간 대조할 것이 사라진다. 2026-12-23 에 이 스물다섯이 한꺼번에 들어오면서 48 → 73 으로 울었다.
#:
#: ⛔ 이름을 적는 것만으로는 빠지지 못한다 — `test_server_oracle_set_is_exact` 가 **구조 판정**
#: (그 생성기가 `crates/{vt,pty,server}` 의 픽스처 자리를 가리키는가)과 이 목록이 정확히 같은지를
#: 잰다. GUI 쪽(`crates/proto`·`crates/claude`) 픽스처만 쓰는 생성기는 여기 넣어도 운다.
SERVER_ORACLE = (
    "gen_feat_api_fixture", "gen_feat_blocks_fixture", "gen_feat_ime_fixture",
    "gen_feat_ncd_fixture", "gen_feat_overlays_fixture",
    "gen_feat_p4changes_fixture", "gen_ipc_fixture", "gen_layout_fixture",
    "gen_pty_fixture", "gen_ptyhost_fixture",
    "gen_srv_claude_fixture", "gen_srv_claude_promptedit_fixture",
    "gen_srv_claude_restore_fixture", "gen_srv_claude_scan_fixture",
    "gen_srv_cmd_fixture", "gen_srv_diag_fixture", "gen_srv_persist_fixture",
    "gen_srv_remote_fixture",
    "gen_vt_fixture", "gen_vt_gfx_fixture", "gen_vt_paneimg_fixture",
    "gen_vt_search_fixture", "gen_vt_tokens_fixture", "gen_vt_width_tables",
)

#: 서버 쪽 크레이트 — 이 셋의 `tests/fixtures`(와 vt 의 생성 표)는 Rust **서버**만 읽는다.
_SERVER_CRATES = ("vt", "pty", "server")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_GEN = os.path.join(_ROOT, "client", "scripts")

#: 스펙만 읽는다고 약속한 생성기 — 이 목록은 줄지 않는다(되돌아가면 운다).
SPEC_ONLY = ("gen_theme_names", "gen_box_fixture", "gen_key_bytes",
             "gen_notice_levels", "gen_row_tags",   # gen_pct_levels — pytmux-885 에서 생성기째 걷었다
             "gen_canon_phrases", "gen_setting_labels", "gen_categories",
             "gen_prompt_replace_fixture",   # pytmux-854 — 처음부터 스펙만 읽는다
             "gen_claude_edit_keys")          # pytmux-851


#: 혼합 생성기 → 표 몫으로 **정본에서 읽으면 안 되는** 표 이름. 그 생성기는
#:   ⓐ 최상위 `def spec_tables(...)` 를 갖고, 그 함수 소스는 정본에 기대지 않으며(위 판정 그대로)
#:      `spec` 을 읽고, 그 함수를 실제로 부른다.
#:   ⓑ 아래 이름을 정본 모듈의 속성·이름·`from … import`·`getattr(…, "이름")` 으로 쓰지 않는다
#:      (탐침·AST 몫이 그 정본 모듈을 계속 import 하더라도).
#: 이 목록은 줄지 않는다(되돌아가면 운다). 표 몫이 없는 혼합은 `MIXED_WITHOUT_TABLES` 에 사유와 함께.
TABLES_FROM_SPEC = {
    "gen_client_surface_fixture": ("COMMANDS", "PREFIX_KEYS", "ESC_MODE_KEYS", "MENU_ITEMS",
                                   "SETTINGS", "_SET_OPTION_NAMES", "_CATALOG"),
    "gen_command_fixture": ("FULL", "HANDLED", "DYNAMIC"),
    "gen_content_keys": ("CONTENT_KEYS", "WHEEL_LINES", "CONTENT_GLYPH"),
    "gen_prompt_args": ("COMMAND_ARGHIST", "SET_OPTION_CHOICES"),
    "gen_setting_effects": ("SETTINGS",),
    "gen_config_grammar_fixture": ("_NAMED_KEYS",),
    "gen_session_keys_fixture": ("_JAMO", "MAC_OPT_NUMBER_ROW"),
    "gen_screen_contents": ("COMMAND_OPTIONS", "_CATALOG"),
}

#: 표 이름이지만 탐침이 **이름 → 함수** 조회로만 쓰는 것: `X.<이름>[…][0]` 모양만 허락한다.
#: (`gen_command_fixture` 는 `_CMD_TABLE` 에서 핸들러를 꺼내 `inspect.getsource` 로 읽는다 —
#: disposition(`[1]`)을 거기서 다시 읽으면 운다.)
HANDLER_LOOKUP_ONLY = {"gen_command_fixture": ("_CMD_TABLE",)}

#: 1단계 분류 표의 «혼합» 중 표 몫이 없는 것 — 옮길 것이 없어 TABLES_FROM_SPEC 밖이다.
MIXED_WITHOUT_TABLES = {
    "gen_hook_events": "`_fire_hook` 리터럴 AST 전수 + `saver_hook_events` 호출 — 표가 없다",
    "gen_command_line_fixture": "표 몫은 이미 픽스처 `client_surface.json`(명세에서 뽑힘)을 읽는다 · "
                                "`TAB_SWITCH_ACTIONS` 는 정본 `send_cmd` 를 흉내 내는 스텁의 일부(탐침)",
}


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


def _names_server_crate(src):
    """이 생성기가 서버 쪽 크레이트(`crates/{vt,pty,server}`)의 자리를 가리키는가.

    독스트링·주석은 안 본다(`_strings`). 두 모양을 본다:
      ⓐ 경로 문자열(f-string 조각 포함)에 `crates/<서버 크레이트>` 가 들어 있다,
      ⓑ 문자열 `"crates"` 바로 다음 문자열이 서버 크레이트 이름이다
         (`os.path.join(root, "crates", "server", "tests", …)`).
    공백이 든 문자열은 글이라 세지 않는다(`_own_dependency` 와 같은 규칙).
    """
    toks = [(k, v) for k, v in _strings(src) if k in ("s", "f")]
    for i, (_kind, val) in enumerate(toks):
        if any(c.isspace() for c in val):
            continue
        norm = val.replace("\\", "/")
        for crate in _SERVER_CRATES:
            at = norm.find("crates/" + crate)
            if at >= 0 and norm[at + len("crates/" + crate):][:1] in ("", "/"):
                return True
        if val == "crates" and i + 1 < len(toks) and toks[i + 1][1] in _SERVER_CRATES:
            return True
    return False


def server_side(gen_dir=_GEN):
    """구조 판정으로 고른 서버 오라클 생성기 이름들(정렬)."""
    out = []
    for path in sorted(glob.glob(os.path.join(gen_dir, "gen_*.py"))):
        with open(path, encoding="utf-8") as fp:
            if _names_server_crate(fp.read()):
                out.append(os.path.splitext(os.path.basename(path))[0])
    return out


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


def _table_violations(src, banned, handler_only=()):
    """혼합 생성기 하나의 표 몫 위반 목록(빈 목록 = 지킨다)."""
    tree = ast.parse(src)
    out = []
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "spec_tables"),
              None)
    if fn is None:
        out.append("최상위 spec_tables() 가 없다")
    else:
        body = ast.get_source_segment(src, fn)
        reason, _sibs = _own_dependency(body)
        if reason:
            out.append(f"spec_tables() 가 정본에 기댄다: {reason}")
        if not any(isinstance(n, ast.Constant) and n.value in ("spec", "pytmuxlib/spec")
                   or isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value.replace("\\", "/").startswith("pytmuxlib/spec/")
                   for n in ast.walk(fn)):
            out.append("spec_tables() 가 pytmuxlib/spec 를 안 읽는다")
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "spec_tables"]
        if not calls:
            out.append("spec_tables() 를 아무도 안 부른다")
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.alias):
            name = node.name.rsplit(".", 1)[-1]
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "getattr" and len(node.args) >= 2
              and isinstance(node.args[1], ast.Constant)):
            name = node.args[1].value
        if name in banned:
            out.append(f"{getattr(node, 'lineno', '?')}행: 정본 표 {name} 를 읽는다")
        if name in handler_only and isinstance(node, ast.Attribute):
            sub = parents.get(node)
            top = parents.get(sub)
            ok = (isinstance(sub, ast.Subscript) and sub.value is node
                  and isinstance(top, ast.Subscript) and top.value is sub
                  and isinstance(top.slice, ast.Constant) and top.slice.value == 0)
            if not ok:
                out.append(f"{node.lineno}행: {name} 를 «이름 → 핸들러»([…][0]) 밖으로 읽는다")
    return out


def test_mixed_generators_read_tables_from_spec():
    """혼합 생성기의 표 몫이 명세를 읽는다(행동 탐침·소스 걷기 몫은 그대로 정본)."""
    bad = {}
    for name, banned in TABLES_FROM_SPEC.items():
        path = os.path.join(_GEN, name + ".py")
        if not os.path.exists(path):
            bad[name] = ["파일이 없다"]
            continue
        with open(path, encoding="utf-8") as fp:
            got = _table_violations(fp.read(), banned, HANDLER_LOOKUP_ONLY.get(name, ()))
        if got:
            bad[name] = got
    assert not bad, f"혼합 생성기가 표를 다시 정본에서 읽는다: {bad}"
    assert not set(TABLES_FROM_SPEC) & set(SPEC_ONLY) & set(MIXED_WITHOUT_TABLES)
    assert len(TABLES_FROM_SPEC) >= 8


def test_table_rule_bites():
    """오라클 자가검사 — 합성 생성기로 `_table_violations` 가 무는지 잰다."""
    head = "import json, os\n"
    ok_fn = ('def spec_tables(root):\n'
             '    return json.load(open(os.path.join(root, "pytmuxlib", "spec", "s.json")))\n')
    use = "t = spec_tables('.')\n"
    cases = {
        "ok": (head + ok_fn + use + "from pytmuxlib import clientutil as cu\nx = cu.ContentState\n",
               ()),
        "attr": (head + ok_fn + use + "from pytmuxlib import clientutil as cu\nx = cu.COMMANDS\n",
                 ()),
        "fromimp": (head + ok_fn + use + "from pytmuxlib.clientutil import COMMANDS\n", ()),
        "getattr": (head + ok_fn + use + "import m\nx = getattr(m, 'COMMANDS')\n", ()),
        "no_fn": (head + "x = 1\n", ()),
        "fn_canon": (head + 'def spec_tables(root):\n    from pytmuxlib import clientutil\n'
                     '    return clientutil.X\n' + use, ()),
        "fn_nospec": (head + 'def spec_tables(root):\n    return {}\n' + use, ()),
        "uncalled": (head + ok_fn, ()),
        "handler_ok": (head + ok_fn + use + "import s\nf = s._CMD_TABLE[a][0]\n", ("_CMD_TABLE",)),
        "handler_bad": (head + ok_fn + use + "import s\nd = s._CMD_TABLE[a][1]\n", ("_CMD_TABLE",)),
        "handler_iter": (head + ok_fn + use + "import s\nd = list(s._CMD_TABLE.items())\n",
                         ("_CMD_TABLE",)),
    }
    got = {n: bool(_table_violations(src, ("COMMANDS",), ho)) for n, (src, ho) in cases.items()}
    assert got == {"ok": False, "attr": True, "fromimp": True, "getattr": True, "no_fn": True,
                   "fn_canon": True, "fn_nospec": True, "uncalled": True, "handler_ok": False,
                   "handler_bad": True, "handler_iter": True}, got


def test_generator_canon_dependency_does_not_grow():
    res = classify()
    assert len(res) >= 50, f"생성기를 못 찾았다({len(res)}) — 경로가 옮겨졌나?"
    # 서버 이식의 정본 오라클은 따로 센다(`SERVER_ORACLE` · `test_server_oracle_set_is_exact`).
    dep = sorted(n for n, r in res.items() if r and n not in SERVER_ORACLE)
    free = sorted(n for n, r in res.items() if not r)
    assert len(dep) <= CEILING, (
        f"정본에 기대는 생성기가 {len(dep)}개로 래칫 {CEILING} 위다.\n"
        f"  스펙만 읽는 것: {free}")
    assert len(dep) == CEILING, (
        f"정본에 기대는 생성기가 {len(dep)}개로 줄었다 — CEILING 을 {len(dep)} 로 내리고 "
        f"SPEC_ONLY 에 더할 것. 스펙만 읽는 것: {free}")


def test_server_oracle_set_is_exact():
    """서버 오라클 목록 = 구조 판정(서버 쪽 크레이트 픽스처를 가리키는 생성기) — 양쪽으로 정확히.

    · 목록에만 있다 → GUI 쪽 생성기를 래칫 밖으로 빼돌린 것이다.
    · 구조에만 있다 → 새 서버 오라클을 목록에 안 적었다(그러면 GUI 래칫이 대신 운다 — 여기서
      먼저 까닭을 말한다).
    그리고 목록의 생성기는 실제로 정본에 기댄다(스펙만 읽게 됐으면 목록에서 빼고 `SPEC_ONLY` 로).
    """
    res = classify()
    listed, found = set(SERVER_ORACLE), set(server_side())
    assert len(SERVER_ORACLE) == len(listed), "SERVER_ORACLE 에 같은 이름이 두 번 있다"
    assert listed == found, (
        f"서버 오라클 목록과 구조 판정이 갈린다.\n"
        f"  목록에만(서버 쪽 크레이트를 안 가리킨다): {sorted(listed - found)}\n"
        f"  구조에만(SERVER_ORACLE 에 안 적었다): {sorted(found - listed)}")
    idle = sorted(n for n in listed if not res.get(n))
    assert not idle, f"서버 오라클인데 정본에 안 기댄다 — 목록에서 뺄 것: {idle}"
    mixed = listed & (set(SPEC_ONLY) | set(TABLES_FROM_SPEC) | set(MIXED_WITHOUT_TABLES))
    assert not mixed, f"서버 오라클이 GUI 쪽 분류에도 있다: {sorted(mixed)}"


def test_server_side_rule_bites():
    """오라클 자가검사 — 합성 생성기로 `_names_server_crate` 가 무는지 잰다."""
    cases = {
        "join": 'import os\np = os.path.join("r", "crates", "server", "tests", "fixtures")\n',
        "slash": 'p = "crates/vt/tests/fixtures/x.json"\n',
        "fstr": 'r = "x"\np = f"{r}/crates/pty/tests/fixtures/x.json"\n',
        "backslash": 'p = "crates\\\\server\\\\tests"\n',
        "gui_join": 'import os\np = os.path.join("r", "crates", "proto", "tests", "fixtures")\n',
        "gui_slash": 'p = "crates/claude/tests/fixtures/x.json"\n',
        "prefix_only": 'p = "crates/vtx/tests"\n',
        "doc_only": '"""crates/server/tests 를 문서에서 말해도 된다."""\nx = 1\n',
        "prose": 'c = {"_comment": "출처 = crates/server/tests 의 픽스처"}\n',
        "not_adjacent": 'a = ["crates", "proto"]\nb = "server"\n',
    }
    got = {n: _names_server_crate(src) for n, src in cases.items()}
    assert got == {"join": True, "slash": True, "fstr": True, "backslash": True,
                   "gui_join": False, "gui_slash": False, "prefix_only": False,
                   "doc_only": False, "prose": False, "not_adjacent": False}, got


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

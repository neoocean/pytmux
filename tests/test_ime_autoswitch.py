"""한/영 자동 전환 M0 — 두벌식 판정 순수 함수(pytmux-866).

재는 것:
  · 골든(시나리오 §12.1–12.3 의 60줄 + M0 보강) — 기대값은 `client/scripts/gen_ime_autoswitch.py`
    의 `GOLDEN` 한 표이고, 정본 `judge` 가 그와 `kind`·`text`·`why` 까지 같아야 한다. 같은 표를
    생성기가 답지로 옮기고 Rust(`proto/tests/ime_autoswitch_conformance.rs`)가 대조한다.
  · 왕복 성질 — `to_qwerty(to_hangul(k)) == k` · `to_hangul(to_qwerty(x)) == x`.
  · 파생 데이터(`en_bigrams.txt` · `ksx1001_hangul.txt`)가 원천·계산과 같은가(낡음 게이트).
  · 판정 데이터의 sha256 이 문턱을 맞춘 판과 같은가(pytmux-864 — 목록을 바꾸고 θ 재조정을 잊으면
    여기가 먼저 운다).
  · 「유지 줄 하나를 지우면 어느 골든이 우는가」 뮤테이션 — 판정 함수의 규칙 줄을 AST 로 하나씩
    지운 사본을 돌려 **빈칸이 없음**을 단언한다(공허한 골든을 막는다).
  · 종전 한영 오타 복원(`clientutil.hangul_to_qwerty` · `_JAMO`)과 한 벌인가.
  · 서버 인터프리터 무게 — import 가 textual/rich 를 안 끈다.
"""
import ast
import os
import random
import subprocess
import sys
import types

import harness  # noqa: F401  (경로 설정)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN_DIR = os.path.join(ROOT, "client", "scripts")
if GEN_DIR not in sys.path:
    sys.path.insert(0, GEN_DIR)
import gen_ime_autoswitch  # noqa: E402

from pytmuxlib.ime import autoswitch as A  # noqa: E402

GOLDEN = gen_ime_autoswitch.GOLDEN
SRC_PATH = A.__file__


def _expected(row):
    gid, word, user_keep, kind, text, why = row
    return kind, (word if text is None else text), why


def _golden_failures(judge):
    bad = []
    for row in GOLDEN:
        gid, word, user_keep = row[0], row[1], row[2]
        try:
            v = judge(word, user_keep)
            got = (v.kind, v.text, v.why)
        except Exception as e:  # 뮤턴트가 터지는 것도 「골든이 울었다」로 센다
            got = ("crash", type(e).__name__, "")
        if got != _expected(row):
            bad.append((gid, word, got, _expected(row)))
    return bad


def test_golden_rows_match_the_scenario_table():
    ids = [r[0] for r in GOLDEN]
    assert len(ids) == len(set(ids)), "골든 id 가 겹친다"
    assert {str(i) for i in range(1, 61)} <= set(ids), "§12 의 60줄이 다 있지 않다"
    bad = _golden_failures(A.judge)
    assert not bad, "골든이 갈렸다:\n" + "\n".join(map(repr, bad))
    # to_mode 는 kind 에서 정해진다(keep → None · (가) → ko · (나) → en).
    for gid, word, uk, kind, text, why in GOLDEN:
        v = A.judge(word, uk)
        if kind == "keep":
            assert v.to_mode is None, gid
        else:
            assert v.to_mode == ("ko" if any(A.is_syllable(c) for c in text) else "en"), gid


def test_every_why_token_is_reached_by_a_golden():
    """`why` 토막마다 그것을 내는 골든이 있다 — 아무도 안 내는 토막은 답지로 안 묶인 갈래다."""
    seen = {A.judge(w, uk).why for _, w, uk, *_ in GOLDEN}
    seen.add(A.judge("약", at_prompt=True).why)
    assert seen == set(A.WHY_TOKENS), set(A.WHY_TOKENS) - seen


def test_keys_round_trip_through_hangul():
    rnd = random.Random(866)
    keys = "qwertyuiopasdfghjklzxcvbnmQWERTOP"
    for _ in range(20000):
        k = "".join(rnd.choice(keys) for _ in range(rnd.randint(1, 12)))
        h = A.to_hangul(k)
        assert A.to_qwerty(h) == k, (k, h)
        # x = to_hangul(k) 는 IME 가 실제로 낼 수 있는 글이다 → to_hangul(to_qwerty(x)) == x
        assert A.to_hangul(A.to_qwerty(h)) == h, (k, h)


def test_syllable_strings_round_trip():
    rnd = random.Random(1866)
    for _ in range(20000):
        x = "".join(chr(rnd.randint(A.SYL_FIRST, A.SYL_LAST)) for _ in range(rnd.randint(1, 6)))
        assert A.to_hangul(A.to_qwerty(x)) == x, x


def test_automaton_edge_rules():
    h = A.to_hangul
    assert h("rtrt") == "ㄱㅅㄱㅅ"          # 받침 없는 자음 연타는 겹자음으로 안 묶는다
    assert h("dkE") == "아ㄸ"               # ㄸ 은 받침이 못 된다
    assert h("rkfrk") == "갈가"             # 겹받침 도깨비불 — 뒤 낱자만 옮긴다
    assert h("rkrtk") == "각사"
    assert h("hk") == "ㅘ"
    assert h("Hello") == "ㅗ디ㅣㅐ"          # QWERTOP 밖의 대문자는 소문자 자모
    assert h("a1b") == "ㅁ1ㅠ"
    assert A.to_qwerty("vm론트") is None
    assert A.to_qwerty("ㄳ") == "rt"


def test_derived_data_is_fresh():
    """`--write-data` 를 잊으면 Rust 와 정본이 다른 표를 읽는다 — 여기서 운다."""
    with open(os.path.join(A.DATA_DIR, A.EN_BIGRAMS_FILE), encoding="utf-8") as f:
        assert f.read().replace("\r\n", "\n") == A.build_bigram_text(), \
            "en_bigrams.txt 가 낡았다: python -m pytmuxlib.ime.autoswitch --write-data"
    with open(os.path.join(A.DATA_DIR, A.KSX1001_FILE), encoding="utf-8") as f:
        assert f.read().replace("\r\n", "\n") == A.ksx1001_text(), \
            "ksx1001_hangul.txt 가 낡았다: python -m pytmuxlib.ime.autoswitch --write-data"


#: 판정이 읽는 데이터의 sha256(줄끝 LF 로 맞춘 내용) — 골든의 기대값과 문턱(θ · unseen_max ·
#: seen_min)은 **이 판의 데이터에 맞춘 것**이다(pytmux-864 재조정). 데이터를 바꾸면 여기가 먼저
#: 운다 → 골든 §12 를 다시 돌리고 문턱을 다시 쓸어(sweep) 맞춘 뒤에 이 값을 옮긴다. 골든이
#: 우연히 초록이라고 값만 옮기지 말 것 — 오탐·놓침 분포는 골든 77줄 밖에서 움직인다.
#: en_words.txt 는 `scripts/gen_ime_data.py` 로만 다시 뽑는다(입력 판·sha256 은 그 스크립트의 PINNED).
DATA_SHA256 = {
    "en_words.txt": "5a3f94ff56572db36507f10bea6332b007772432afb38e99408c74f02f1c4463",
    "slash_commands.txt": "6a5c39fba7d74c0f24bfc21d271a83a9f32ee37edea34b5368d83c2313a9ba87",
    "en_bigrams.txt": "3316fa5a1701e470d375caab0a5915aa3494b3d0a74338b84703bc888c1cc5c2",
    "commands.txt": "77c04ec1fab231fe976884a0e0d3dd865b4a93acb8232e29ec2df4190bb414bf",
    "chat_jamo.txt": "4d1fbdbe39c9ecc9ebf9a5febd35088ac985ff8c4c3bc11e475362daf6078694",
}


def test_data_files_are_the_tuned_version():
    import hashlib
    got = {}
    for name in DATA_SHA256:
        with open(os.path.join(A.DATA_DIR, name), encoding="utf-8") as f:
            got[name] = hashlib.sha256(f.read().replace("\r\n", "\n").encode("utf-8")).hexdigest()
    moved = {n: got[n] for n in DATA_SHA256 if got[n] != DATA_SHA256[n]}
    assert not moved, ("판정 데이터가 문턱을 맞춘 판과 다르다 — 골든 §12 재실행 + θ/seen_min 재조정 후 "
                       f"DATA_SHA256 을 옮긴다: {moved}")


def test_slash_commands_require_a_single_slash_and_hangul():
    for word, fixed in (("/칟ㅁㄱ", "/clear"), ("/해미", "/goal"), ("/ㄱ드ㅐㅅㄷ!", "/remote!"),
                        ("/ㅡ체", "/mcp")):
        verdict = A.judge(word)
        assert (verdict.kind, verdict.text) == (A.FIX, fixed), (word, verdict)
    for word in ("/홈/문서", "//", "그리고/또는", "/해미2", "/gksrmf", "//해미", "/해미-해미"):
        assert A.judge(word).kind == A.KEEP, word
    for entry in ("해미", "/해미"):
        assert A.judge("/해미", [entry]).why == A.WHY_USER


def test_new_shell_names_do_not_classify_isolated_hangul_outside_the_prompt():
    assert (A.judge("친").kind, A.judge("약").kind) == (A.KEEP, A.KEEP)
    assert A.judge("앾").kind == A.SUGGEST
    assert A.judge("앾", at_prompt=True).text == "diR"
    assert A.judge("그").why == A.WHY_K_AMBIGUOUS


def test_bigram_thresholds_are_the_tuned_values():
    """문턱은 데이터 파일에 실려 Rust 도 같은 값을 읽는다 — 재조정한 값이 그대로 실렸나."""
    b = A.lexicon().bigrams
    assert (b.theta, b.unseen_max) == (A.DEFAULT_THETA, A.DEFAULT_UNSEEN_MAX) == (-520, 0)
    assert A.DEFAULT_SEEN_MIN == 2
    # seen_min 이 실제로 «드문 바이그램 = 못 본 것»을 만든다: `dk` 는 1만 낱말 중 하나에서만 난다.
    table = A.build_bigram_table(["handkerchief", "the", "this"], seen_min=2)
    assert table[("d", "k")][1] is False and table[("t", "h")][1] is True
    assert A.build_bigram_table(["handkerchief"], seen_min=1)[("d", "k")][1] is True


def test_ksx1001_is_computed_by_two_byte_euc_kr():
    common = A.ksx1001_syllables()
    assert len(common) == 2350
    # 함정: euc_kr 인코딩 «성공»은 11,172자 전부다(8바이트 조합 열). 2바이트로 가른다.
    ok = sum(1 for o in range(A.SYL_FIRST, A.SYL_LAST + 1) if chr(o).encode("euc_kr"))
    assert ok == 11172
    # 부록 B-1 을 실측으로 고정한다.
    assert {c: c in common for c in "햣솓뮻툨해뭉꿔"} == {
        "햣": False, "솓": False, "뮻": False, "툨": False, "해": True, "뭉": True, "꿔": True}


def test_one_letter_words_are_never_certain():
    lex = A.lexicon()
    assert not [w for w in lex.en_words | lex.commands if len(w) < 2]


def test_legacy_restore_is_the_same_implementation():
    from pytmuxlib import clientutil
    assert clientutil._JAMO == A.JAMO_TO_KEY
    for t in ("ㅏㅑㅣㅣ", "네ㅣㅑㅅ", "kill", "ㄱㄷㅇㄱㅁㅈ", "ㆍ", "ㅃㅉㄸㄲㅆㅒㅖ", "새 창"):
        assert clientutil.hangul_to_qwerty(t) == A.restore_qwerty(t), t
    assert clientutil.hangul_to_qwerty("ㅏㅑㅣㅣ") == "kill"
    assert clientutil.hangul_to_qwerty("ㄱㄷㅇㄱㅁㅈ") == "redraw"


def test_import_stays_light():
    code = ("import sys; import pytmuxlib.ime.autoswitch as a; a.judge('dkssud');"
            "bad=[m for m in ('textual','rich') if m in sys.modules]; print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


# ---------------------------------------------------------------------------
# 뮤테이션 — 판정 규칙 줄을 하나씩 지운다
# ---------------------------------------------------------------------------
_RULE_FUNCS = ("judge", "_judge_ascii", "_judge_hangul")


def _rule_ifs(tree):
    """판정 함수 본문의 `if …: return …` 문 — (함수, 줄 번호, 그 줄이 내는 why 또는 kind)."""
    out = []
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef) and fn.name in _RULE_FUNCS:
            for st in fn.body:
                if (isinstance(st, ast.If) and not st.orelse and len(st.body) == 1
                        and isinstance(st.body[0], ast.Return)):
                    label = ast.unparse(st.body[0].value)
                    out.append((fn.name, st.lineno, label))
    return out


def _load_mutant(tree):
    mod = types.ModuleType("pytmuxlib.ime._autoswitch_mutant")
    mod.__file__ = SRC_PATH
    # dataclass 는 장식하는 순간 `sys.modules[모듈 이름]` 을 본다 — 그동안만 올려 두고 바로 내린다.
    sys.modules[mod.__name__] = mod
    try:
        exec(compile(tree, SRC_PATH, "exec"), mod.__dict__)
    finally:
        sys.modules.pop(mod.__name__, None)
    return mod


def _without_if(src, fn_name, lineno):
    tree = ast.parse(src)
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef) and fn.name == fn_name:
            fn.body = [st for st in fn.body if not (isinstance(st, ast.If) and st.lineno == lineno)]
    return tree


# `e_plausible` 의 두 신호(안쪽 대문자 · 못 본 바이그램)는 식 안에 있어 문장 단위로 못 지운다 —
# 글로 바꿔 지운다.
_EXPR_MUTANTS = (
    ("e_plausible: 안쪽 대문자 = 영어 아님",
     "if not _letters_only(w) or any(c.isupper() for c in w[1:]):",
     "if not _letters_only(w):"),
    ("e_plausible: 못 본 바이그램 상한",
     "return unseen <= lex.bigrams.unseen_max and total",
     "return total"),
    ("e_plausible: 평균 문턱",
     "and total >= lex.bigrams.theta * (len(w) + 1)",
     ""),
    ("(나) 교정: 낱자 + 4자 + 그럴듯",
     "if not k_valid(w) and len(e) >= 4 and e_plausible(e, lex):",
     "if False:"),
)


def mutation_table():
    """[(뮤턴트 이름, 그 뮤턴트에서 갈린 골든 id 목록)]. 보고서용으로도 쓴다."""
    with open(SRC_PATH, encoding="utf-8") as f:
        src = f.read()
    rows = []
    for fn_name, lineno, label in _rule_ifs(ast.parse(src)):
        mod = _load_mutant(_without_if(src, fn_name, lineno))
        bad = _golden_failures(mod.judge)
        rows.append((f"{fn_name}:{lineno} → {label}", [b[0] for b in bad]))
    for name, old, new in _EXPR_MUTANTS:
        assert src.count(old) == 1, f"뮤턴트 자리를 못 찾았다(소스가 바뀌었나): {name}"
        mod = _load_mutant(ast.parse(src.replace(old, new)))
        bad = _golden_failures(mod.judge)
        rows.append((name, [b[0] for b in bad]))
    return rows


def test_every_rule_line_is_guarded_by_a_golden():
    rows = mutation_table()
    rule_ifs = [r for r in rows if "→" in r[0]]
    # 유지 줄이 실제로 다 잡혔나(줄이 몇 개인지가 아니라 why 토막이 다 들어 있나로 잰다).
    keep_whys = {"WHY_EMPTY", "WHY_TOO_LONG", "WHY_NOT_WORD", "WHY_UPPER", "WHY_USER",
                 "WHY_E_CERTAIN", "WHY_K_INVALID", "WHY_ONE_SYL", "WHY_K_RARE", "WHY_CHAT",
                 "WHY_K_VALID"}
    covered = {w for name, _ in rule_ifs for w in keep_whys if f"_keep(word, {w})" in name}
    assert covered == keep_whys, keep_whys - covered
    survivors = [name for name, failed in rows if not failed]
    assert not survivors, "골든이 하나도 안 우는 뮤턴트(공허한 규칙 줄): " + ", ".join(survivors)


if __name__ == "__main__":  # 보고용: 뮤테이션 표를 찍는다
    for name, failed in mutation_table():
        print(f"{name}\t{len(failed)}\t{' '.join(failed[:8])}")

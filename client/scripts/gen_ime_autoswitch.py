#!/usr/bin/env python3
"""한/영 자동 전환 M0 답지 생성기(pytmux-866) + M1 상태 기계 답지(pytmux-868 · 869).

정본 `pytmuxlib/ime/autoswitch.py` 의 `to_hangul`·`to_qwerty`·`restore_qwerty`·`judge` 를 **직접
호출**한다. GUI 는 같은 판정을 `base::ime_autoswitch` 로 하고, 둘이 같은 답을 내는지
`proto/tests/ime_autoswitch_conformance.rs` 가 잰다.

`GOLDEN` 은 시나리오 문서 §12.1–12.3 의 골든 표(60줄) + M0 보강 줄이다 — **기대값을 손으로 적은
표**이고 정본이 그와 같은지는 `tests/test_ime_autoswitch.py` 가 잰다(이 생성기는 정본이 낸 답을
그대로 적는다 — 생성기가 기대값을 덮어쓰면 답지는 아무것도 안 잰다).

KS X 1001 음절 집합은 여기서 **계산해** 답지에 싣는다(`autoswitch.ksx1001_syllables` — 2바이트
euc_kr). Rust 는 같은 집합의 파생 사본(`pytmuxlib/ime/data/ksx1001_hangul.txt`)을 읽고, 그것이
이 계산과 같은지를 대조 시험이 잰다.

사용: python3 scripts/gen_ime_autoswitch.py [--out 경로]
출력: crates/proto/tests/fixtures/ime_autoswitch.json
"""
import argparse
import importlib
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTMUX = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, PYTMUX)

autoswitch = importlib.import_module("pytmuxlib.ime.autoswitch")

# (id, 낱말, 사용자 예외, 기대 kind, 기대 text(keep 이면 None = 낱말 그대로), 기대 why)
# id 의 숫자는 시나리오 §12 의 번호, `S` 는 M0 보강(규칙 줄마다 그 줄로만 나오는 골든이 있게 —
# 「유지 줄 하나를 지우면 어느 골든이 우는가」 뮤테이션이 빈칸 없이 서도록).
GOLDEN = [
    # §12.1 영문 모드로 친 한국어 → 교정
    ("1", "dkssudgktpdy", (), "fix", "안녕하세요", "e-implausible"),
    ("2", "rkatkgkqslek", (), "fix", "감사합니다", "e-implausible"),
    ("3", "dhsmf", (), "fix", "오늘", "e-implausible"),
    ("4", "gksrmf", (), "fix", "한글", "e-implausible"),
    ("5", "xptmxm", (), "fix", "테스트", "e-implausible"),
    ("6", "ghkrdls", (), "fix", "확인", "e-implausible"),
    ("7", "dhksfy", (), "fix", "완료", "e-implausible"),
    ("8", "dlfrrh", (), "fix", "읽고", "e-implausible"),
    ("9", "djqtdj", (), "fix", "없어", "e-implausible"),
    ("10", "goTek", (), "fix", "했다", "e-implausible"),
    ("11", "qkRnj", (), "fix", "바꿔", "e-implausible"),
    ("12", "tnwjd", (), "fix", "수정", "e-implausible"),
    ("13", "rmflrh", (), "fix", "그리고", "e-implausible"),
    ("14", "qlalfqjsgh", (), "fix", "비밀번호", "e-implausible"),
    ("15", "dksl", (), "fix", "아니", "e-implausible"),
    ("16", "ekdma", (), "fix", "다음", "e-implausible"),
    ("17", "dkssud!", (), "fix", "안녕!", "e-implausible"),
    ("18", "rkatkgkqslek.", (), "fix", "감사합니다.", "e-implausible"),
    # §12.2 한글 모드로 친 영어 → 교정(입력은 손으로 유도 — 실제 IME 의 분절은 미검증)
    ("19", "ㅗ디ㅣㅐ", (), "fix", "hello", "e-certain"),
    ("20", "ㅣㄴ", (), "fix", "ls", "e-certain"),
    ("21", "ㅊㅇ", (), "fix", "cd", "e-certain"),
    ("22", "ㅎㄱ데", (), "fix", "grep", "e-certain"),
    ("23", "ㅅㄷㄴㅅ", (), "fix", "test", "e-certain"),
    ("24", "ㅔㅕ노", (), "fix", "push", "e-certain"),
    ("25", "ㅡ맏", (), "fix", "make", "e-certain"),
    ("26", "채ㅜ럏", (), "fix", "config", "e-certain"),
    ("27", "애찯ㄱ", (), "fix", "docker", "e-certain"),
    ("28", "ㅑㅜㄴㅅ미ㅣ", (), "fix", "install", "e-certain"),
    ("29", "ㄱㄷㅁ읃", (), "fix", "readme", "e-certain"),
    # §12.3 오탐 방지 — 유지
    ("30", "hello", (), "keep", None, "e-certain"),
    ("31", "them", (), "keep", None, "e-certain"),
    ("32", "then", (), "keep", None, "e-certain"),
    ("33", "when", (), "keep", None, "e-certain"),
    ("34", "go", (), "keep", None, "e-certain"),
    ("35", "sudo", (), "keep", None, "e-certain"),
    ("36", "rm", (), "keep", None, "e-certain"),
    ("37", "git", (), "keep", None, "e-certain"),
    ("38", "ls", (), "keep", None, "e-certain"),
    ("39", "kubectl", (), "keep", None, "e-certain"),
    ("40", "pytmux", (), "keep", None, "e-certain"),
    ("41", "README", (), "keep", None, "upper"),
    ("42", "HTTP", (), "keep", None, "upper"),
    ("43", "sp", (), "keep", None, "one-syllable"),
    ("44", "-rf", (), "keep", None, "not-word"),
    ("45", "./run.sh", (), "keep", None, "not-word"),
    ("46", "foo.py", (), "keep", None, "not-word"),
    ("47", "i18n", (), "keep", None, "not-word"),
    ("48", "https://example.com", (), "keep", None, "not-word"),
    ("49", "snake_case", (), "keep", None, "not-word"),
    ("50", "안녕하세요", (), "keep", None, "k-valid"),
    ("51", "해", (), "keep", None, "k-valid"),
    ("52", "뭉", (), "keep", None, "k-valid"),
    ("53", "소드", (), "keep", None, "k-valid"),
    ("54", "ㅋㅋㅋ", (), "keep", None, "chat-jamo"),
    ("55", "ㅇㅇ", (), "keep", None, "chat-jamo"),
    ("56", "ㅠㅠ", (), "keep", None, "chat-jamo"),
    ("57", "ㄱㅅ", (), "keep", None, "chat-jamo"),
    ("58", "vm론트", (), "keep", None, "mixed-script"),
    ("59", "", (), "keep", None, "empty"),
    ("60", "a" * 65, (), "keep", None, "too-long"),
    # M0 보강 — 규칙 줄마다 그 줄로만 나오는 답
    ("S1", "dkssud", ("dkssud",), "keep", None, "user-keep"),        # (가) 사용자 예외
    ("S2", "ㅗ디ㅣㅐ", ("ㅗ디ㅣㅐ",), "keep", None, "user-keep"),      # (나) 사용자 예외
    ("S3", "zxcv", (), "keep", None, "k-invalid"),                   # 한글로 읽으면 낱자뿐
    ("S4", "xyzzy", (), "keep", None, "k-rare"),                     # 툨쿄 — 툨 은 KS X 1001 밖(계산)
    ("S5", "thek", (), "suggest", "소다", "e-plausible"),             # 영어로도 그럴듯 → 제안만
    ("S6", "햣", (), "fix", "git", "e-certain"),                      # 햣 은 KS X 1001 밖(계산) → 교정
    ("S7", "솓", (), "fix", "the", "e-certain"),                      # 솓 도 밖(계산)
    ("S8", "뮻", (), "suggest", "abc", "e-uncertain"),                # 뮻 도 밖 · abc 는 목록에 없다
    ("S9", "ㅠㅣㅁㅗ", (), "fix", "blah", "stray-jamo"),               # 낱자 + 4자 + 영어로 그럴듯
    ("S10", "ㅋㅌ", (), "suggest", "zx", "e-uncertain"),
    ("S11", "Test", (), "keep", None, "e-certain"),                  # QWERTOP 대문자는 «대문자» 아님
    ("S12", "ㅁ", (), "suggest", "a", "e-uncertain"),                 # 한 글자 낱말은 «확실» 아님
    ("S13", "!!!", (), "keep", None, "not-word"),                    # 꼬리 문장부호뿐
    ("S14", "ㄴㄴ", (), "keep", None, "chat-jamo"),                   # 명령 `ss` 보다 앞선다
    ("S15", "ㅋ", (), "keep", None, "chat-jamo"),                     # `ㅋ+` 의 한 번
    ("S16", "dksl?", (), "fix", "아니?", "e-implausible"),
    ("S17", "ㅎㄱ데,", (), "fix", "grep,", "e-certain"),
]


# ---------------------------------------------------------------------------
# M1 — 낱말 버퍼 · 되돌리기 상태 기계(pytmux-868 · 869) 사건 열 → 출력 열
# ---------------------------------------------------------------------------
# (id, 설정, 사건 열). 사건: ("t", 글[, preedit[, can_fix]]) · ("bs"[, can_fix]) · ("o",) ·
# ("r", id, ok) · ("cfg", mode, undo). 정본 `Tracker` 를 **실제로 돌려** 출력 열을 적는다 —
# 기대값은 `tests/test_ime_autoswitch_tracker.py` 가 손으로 적은 표로 따로 잰다.
BS = ""


def _typed(word):
    return [("t", c) for c in word]


TRACKER = [
    ("off-passthrough", ("off", True, ()), _typed("dkssud ") + [("bs",), ("r", 1, True), ("t", "ㅗ디ㅣㅐ 가")]),
    ("fix-ko", ("on", True, ()), _typed("dkssud ")),
    ("fix-then-undo", ("on", True, ()), _typed("dkssud ") + [("bs",), ("bs",)]),
    ("undo-closed-by-other", ("on", True, ()), _typed("dkssud ") + [("o",), ("bs",)]),
    ("undo-closed-by-text", ("on", True, ()), _typed("dkssud ") + [("t", "a"), ("bs",), ("bs",)]),
    ("undo-closed-by-space", ("on", True, ()), _typed("dkssud ") + [("t", " "), ("bs",)]),
    ("result-ok-notes", ("on", True, ()), _typed("dkssud ") + [("r", 1, True), ("r", 1, True), ("r", 9, True)]),
    ("result-refused-closes", ("on", True, ()), _typed("dkssud ") + [("r", 1, False), ("bs",)]),
    ("undo-result-note", ("on", True, ()), _typed("dkssud ") + [("bs",), ("r", 1, True), ("r", 2, True)]),
    ("late-result-other-window", ("on", True, ()), _typed("dkssud ") + _typed("gksrmf ") + [("r", 1, False), ("bs",)]),
    ("suggest-mode", ("suggest", True, ()), _typed("dkssud ") + [("bs",)]),
    ("suggest-verdict", ("on", True, ()), _typed("thek ")),
    ("cannot-fix", ("on", True, ()), [("t", c, False, False) for c in "dkssud "] + [("bs", False)]),
    ("cannot-undo", ("on", True, ()), _typed("dkssud ") + [("bs", False)]),
    ("preedit-chunk", ("on", True, ()), [("t", "ㅗ디ㅣㅐ ", True)]),
    ("chunk-splits", ("on", True, ()), [("t", "ㅗ디ㅣㅐ 가")]),
    ("chunk-two-words", ("on", True, ()), [("t", "dkssud gksrmf ")]),
    ("keep-english", ("on", True, ()), _typed("hello world ")),
    ("keep-chat", ("on", True, ()), [("t", "ㅋㅋㅋ ")]),
    ("user-keep", ("on", True, ("dkssud",)), _typed("dkssud ")),
    ("trail-punct", ("on", True, ()), _typed("dkssud! ")),
    ("overflow", ("on", True, ()), _typed("a" * 64 + "dkssud ") + _typed("dkssud ")),
    ("bs-mid-word", ("on", True, ()), _typed("dkssudx") + [("bs",)] + _typed(" ")),
    ("bs-into-previous-word", ("on", True, ()), _typed("dkssud") + [("o",)] + [("bs",)] + _typed("gktpdy ") + _typed("dkssud ")),
    ("control-in-chunk", ("on", True, ()), [("t", "ab	dkssud ")]),
    ("undo-off", ("on", False, ()), _typed("dkssud ") + [("bs",)]),
    ("configure-resets", ("on", True, ()), _typed("dks") + [("cfg", "suggest", None)] + _typed("sud ")
     + [("cfg", "on", None)] + _typed("dkssud ") + [("cfg", None, False), ("bs",)]),
    ("off-to-on", ("off", True, ()), _typed("dks") + [("cfg", "on", None)] + _typed("sud ") + _typed("dkssud ")),
    ("empty-and-double-space", ("on", True, ()), _typed("  ") + [("bs",)] + _typed("x ")),
    ("en-direction", ("on", True, ()), [("t", "ㅣㄴ"), ("t", " ")] + [("bs",)]),
]


def _run_tracker(cfg, events):
    mode, undo, keep = cfg
    t = autoswitch.Tracker(mode, undo, keep)
    steps = []
    for ev in events:
        kind = ev[0]
        if kind == "t":
            pre = ev[2] if len(ev) > 2 else False
            can = ev[3] if len(ev) > 3 else True
            out = t.text(ev[1], preedit=pre, can_fix=can)
            rec = {"ev": "text", "s": ev[1], "preedit": pre, "can_fix": can}
        elif kind == "bs":
            can = ev[1] if len(ev) > 1 else True
            out = t.backspace(BS, can_fix=can)
            rec = {"ev": "bs", "bs": BS, "can_fix": can}
        elif kind == "o":
            out = t.other()
            rec = {"ev": "other"}
        elif kind == "r":
            out = t.result(ev[1], ev[2])
            rec = {"ev": "result", "id": ev[1], "ok": ev[2]}
        elif kind == "cfg":
            t.configure(mode=ev[1], undo=ev[2])
            out = []
            rec = {"ev": "configure", "mode": ev[1], "undo": ev[2]}
        else:
            raise ValueError(ev)
        rec["out"] = out
        steps.append(rec)
    return steps


def tracker_rows():
    return [{"id": tid, "mode": cfg[0], "undo": cfg[1], "user_keep": list(cfg[2]),
             "steps": _run_tracker(cfg, events)} for tid, cfg, events in TRACKER]


def _row(gid, word, user_keep, v):
    return {"id": gid, "word": word, "user_keep": list(user_keep), "kind": v.kind,
            "text": v.text, "to_mode": v.to_mode, "why": v.why}


def _samples():
    """정본과 Rust 가 같은 답을 내는지 넓게 잴 입력(결정적)."""
    rnd = random.Random(866)
    lex = autoswitch.lexicon()
    keys = "qwertyuiopasdfghjklzxcvbnmQWERTOP"
    cons, vows = "qwertasdfgzxcvQWERT", "yuiophjklbnmOP"
    rand_keys = ["".join(rnd.choice(keys) for _ in range(rnd.randint(1, 10))) for _ in range(120)]
    # 한글로 읽히는 모양(자음 키 + 모음 키 [+ 자음 키])을 넉넉히 — 판정의 뒷줄까지 닿게.
    shaped = []
    for _ in range(150):
        shaped.append("".join(rnd.choice(cons) + rnd.choice(vows) + rnd.choice(["", "", rnd.choice(cons)])
                              for _ in range(rnd.randint(1, 4))))
    words = sorted(lex.en_words | lex.commands)
    lex_sample = rnd.sample(words, 120)
    syllables = ["".join(chr(rnd.randint(autoswitch.SYL_FIRST, autoswitch.SYL_LAST))
                         for _ in range(rnd.randint(1, 4))) for _ in range(80)]
    return rand_keys, shaped, lex_sample, syllables


def build():
    a = autoswitch
    lex = a.lexicon()
    rand_keys, shaped, lex_sample, syllables = _samples()
    golden_keys = [w for _, w, _, _, _, _ in GOLDEN]

    to_hangul_in = sorted(set(rand_keys + shaped + lex_sample
                              + [w for w in golden_keys if w.isascii()]))
    to_hangul_rows = [{"keys": k, "out": a.to_hangul(k)} for k in to_hangul_in]

    to_qwerty_in = sorted(set([r["out"] for r in to_hangul_rows] + syllables
                              + ["vm론트", "ㄳ", "ㆍ", "abc", "", "가 나"]
                              + [w for w in golden_keys if not w.isascii()]))
    to_qwerty_rows = [{"text": t, "out": a.to_qwerty(t)} for t in to_qwerty_in]

    restore_in = ["ㅏㅑㅣㅣ", "네ㅣㅑㅅ", "kill", "ㄱㄷㅇㄱㅁㅈ", "ㅏㅑㅣㅣ -9", "ㆍ", "새 창", "ㅃㅉㄸㄲㅆㅒㅖ", ""]
    restore_rows = [{"text": t, "out": a.restore_qwerty(t)} for t in restore_in]

    judge_in = sorted(set(lex_sample + [w.upper() for w in lex_sample[:20]]
                          + [w.capitalize() for w in lex_sample[20:40]]
                          + shaped + rand_keys
                          + [a.to_hangul(w) for w in lex_sample] + [a.to_hangul(k) for k in shaped]
                          + syllables
                          + [w + p for w in shaped[:30] for p in ("!", "?.")]))
    judge_rows = [_row(None, w, (), a.judge(w)) for w in judge_in]

    plaus_in = sorted(set(lex_sample + shaped + rand_keys))
    plaus_rows = []
    for w in plaus_in:
        total, unseen = a.bigram_score(w, lex)
        plaus_rows.append({"word": w, "sum": total, "unseen": unseen,
                           "plausible": a.e_plausible(w, lex)})

    lay = a.DUBEOLSIK
    return {
        "layout": {
            "name": lay.name,
            "keys": [list(p) for p in lay.keys],
            "vowel_pairs": [list(t) for t in lay.vowel_pairs],
            "final_pairs": [list(t) for t in lay.final_pairs],
            "no_final": lay.no_final,
        },
        "limits": {"max_word": a.MAX_WORD, "trail_punct": a.TRAIL_PUNCT,
                   "theta": lex.bigrams.theta, "unseen_max": lex.bigrams.unseen_max},
        "why_tokens": list(a.WHY_TOKENS),
        "common_syllables": "".join(sorted(a.ksx1001_syllables())),
        "golden": [_row(gid, w, uk, a.judge(w, uk)) for gid, w, uk, _, _, _ in GOLDEN],
        "judge": judge_rows,
        "to_hangul": to_hangul_rows,
        "to_qwerty": to_qwerty_rows,
        "restore": restore_rows,
        "plausibility": plaus_rows,
        # M1(pytmux-868 · 869) — 상태 기계 답지 · 피드백 낱말 · 상수.
        "tracker": tracker_rows(),
        "tracker_consts": {"modes": list(a.MODES), "then": a.FIX_THEN, "wait_ms": a.FIX_WAIT_MS,
                           "pending_max": a.PENDING_MAX, "action": a.ACTION_FIX},
        "feedback_labels": [[w, m, label] for w, m, label in a.FEEDBACK_LABELS],
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        HERE, "..", "crates", "proto", "tests", "fixtures", "ime_autoswitch.json"))
    args = ap.parse_args(argv)
    out = build()
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

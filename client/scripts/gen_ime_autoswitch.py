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

# 상호작용 계약 답지(pytmux-872) — 같은 생성기의 둘째 출력

정본 클라의 `on_key` 를 실제로 눌러 뽑는 답지를 **이 생성기가 함께** 쓴다(`--contract-out`). 따로 생성기를
두지 않은 까닭: 생성기의 정본 의존 수는 래칫이다(`tests/test_spec_generator_ratchet.py` · 올리지 않는다) —
같은 기능의 답지는 이미 정본에 기대는 이 한 자리에서 뽑는다.

## 왜 따로 재나

위 `tracker` 칸은 **상태 기계**(`autoswitch.Tracker`)의 사건 열 → 출력 열이다. 그 자는 「스페이스가 오면
무엇을 판정하나」는 재지만 **그 스페이스가 상태 기계까지 오나**는 안 잰다 — 프리픽스 대기 · 복사 모드 ·
esc(명령) 모드 · 판(명령줄·메뉴)이 키를 먼저 먹고, 패널 전환이 버퍼를 비우는 것은 전부 상태 기계
**바깥**(정본 `clientio.on_key` 의 if 사슬 · `ime/autoswitch_client` 의 키 번호 · 활성 패널 대조)의 일이다.
시나리오 §11.6 의 계약 항목 ①~④ 가 그 자리를 잰다.

## 어떻게 뽑나 (서버·Textual 실행 없이)

정본 앱을 `build_client_app(...)` 으로 **짓기만** 하고(`gen_setting_effects.py` 와 같은 길 · 스크래치
`PYTMUX_HOME` · 빈 `PYTMUX_CONFIG` · 짓기 전에 `ipc.default_state_dir()` 가 스크래치 안인지 확인), 키마다
**정본 `on_key` 를 그대로 부른다**. 바꿔 끼우는 것은 밖으로 나가는 두 문(`send_input` · `send_cmd` → 기록) ·
그리기 두 문(`_composite` · `call_after_refresh` → 아무것도 안 함) · Textual 의 화면 스택(앱을 안 띄웠으니
`push_screen` 은 가짜 스택에 쌓는다 — 정본 `_RenderMixin.push_screen` 의 덮어쓰기는 **그대로 돈다**)뿐이다.
ESC 오토리핏 창은 키마다 비운다(사람이 하나씩 누른 키 — GUI 시험도 시계를 안 세운 시험은 디바운스를 안 잰다).

시나리오마다 세 벌을 뽑는다:

- `on`  — `ime-autoswitch on` · 서버가 `ime-fix` 를 안다.
- `off` — `ime-autoswitch off`.
- `absent` — 기능이 **없는** 정본(`clientfeatures.autoswitch_key` 를 «안 먹었다»로 갈아 끼움). 불변식
  I5(꺼짐 = 기능이 없을 때와 바이트 단위로 같다)를 정본 위에서 재는 대조군이다.

⚠ 손으로 적는 것은 **입력**(시나리오의 키 열)과 **주장**(`claim` — 그 시나리오가 계약의 어느 줄을
재나)뿐이다. 출력은 전부 정본이 낸다. 주장이 정본 출력과 맞나는 `proto/tests/interaction.rs` 가 재고,
GUI 가 같은 출력을 내나는 `gui/src/session_view_autoswitch_contract_tests.rs` 가 잰다.

사용: python3 scripts/gen_ime_autoswitch.py [--out 경로] [--contract-out 경로]
출력: crates/proto/tests/fixtures/ime_autoswitch.json · crates/proto/tests/fixtures/ime_autoswitch_contract.json
"""
import argparse
import importlib
import json
import os
import random
import sys
import tempfile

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
    ("43", "sp", (), "suggest", "네", "e-plausible"),
    ("44", "-rf", (), "keep", None, "not-word"),
    ("45", "./run.sh", (), "keep", None, "not-word"),
    ("46", "foo.py", (), "keep", None, "not-word"),
    ("47", "i18n", (), "keep", None, "not-word"),
    ("48", "https://example.com", (), "keep", None, "not-word"),
    ("49", "snake_case", (), "keep", None, "not-word"),
    ("50", "안녕하세요", (), "keep", None, "k-valid"),
    ("51", "해", (), "keep", None, "k-valid"),
    ("52", "뭉", (), "suggest", "and", "k-ambiguous"),
    ("53", "소드", (), "suggest", "them", "k-ambiguous"),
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
    # M4 — allowlist, attested pair with an English collision, and punctuation.
    ("M4-1", "dks", (), "fix", "안", "e-implausible"),
    ("M4-2", "dhk", (), "keep", None, "one-syllable"),
    ("M4-3", "재가", (), "keep", None, "k-valid"),  # also maps to work
    ("M4-4", "!([“dkssud”])", (), "fix", "!([“안녕”])", "e-implausible"),
    ("M4-5", '"ㅗ디ㅣㅐ"', (), "fix", '"hello"', "e-certain"),
    ("M4-6", "'dkssud-x'", (), "keep", None, "not-word"),
    ("M4-7", "“dkssud”", ("DKSSUD",), "keep", None, "user-keep"),
    ("M4-8", ".dkssud", (), "keep", None, "not-word"),
    ("shell-alias-without-prompt", "앾", (), "suggest", "diR", "e-uncertain"),
    ("shell-alias-in-prose", "친", (), "keep", None, "k-valid"),
    ("slash-clear", "/칟ㅁㄱ", (), "fix", "/clear", "slash-command"),
    ("slash-goal", "/해미", (), "fix", "/goal", "slash-command"),
    ("slash-remote", "/ㄱ드ㅐㅅㄷ!", (), "fix", "/remote!", "slash-command"),
    ("slash-mcp", "/ㅡ체", (), "fix", "/mcp", "slash-command"),
    ("slash-keep", "/해미", ("해미",), "keep", None, "user-keep"),
    ("slash-ascii", "/gksrmf", (), "keep", None, "not-word"),
    ("slash-path", "/홈/문서", (), "keep", None, "not-word"),
]


# ---------------------------------------------------------------------------
# M1 — 낱말 버퍼 · 되돌리기 상태 기계(pytmux-868 · 869) 사건 열 → 출력 열
# ---------------------------------------------------------------------------
# (id, 설정, 사건 열). 사건: ("t", 글[, preedit[, can_fix[, can_check_left[, can_check_prompt]]]]) · ("bs"[, can_fix]) · ("o",) ·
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
    ("bs-retype-after-undo", ("on", True, ()), _typed("gksrmf ") + [("bs",)] * 8
     + [("t", "gksrmf ", False, True, True)]),
    ("bs-empty-prompt", ("on", True, ()), [("bs",)] * 3
     + [("t", "gksrmf ", False, True, True)]),
    ("shell-first-word", ("on", True, ()), [("t", "  약 ", False, True, False, True),
        ("r", 1, True), ("bs",), ("r", 2, True), ("t", "echo 친 약 ", False, True, False, True)]),
    ("shell-user-keep", ("on", True, ("친",)), [("t", "친 ", False, True, False, True)]),
    ("shell-old-server", ("on", True, ()), [("t", "약 ")]),
    ("bs-old-server", ("on", True, ()), [("bs",)] * 3 + _typed("gksrmf gksrmf ")),
    ("bs-suggest", ("suggest", True, ()), [("bs",)]
     + [("t", "gksrmf ", False, True, True)]),
    ("bs-partial-refused", ("on", True, ()), [("bs",)]
     + [("t", "rmf ", False, True, True), ("r", 1, False), ("bs",)]),
    ("bs-overflow", ("on", True, ()), [("bs",), ("t", "a" * 65), ("bs",)]
     + [("t", "gksrmf ", False, True, True)]),
    ("control-in-chunk", ("on", True, ()), [("t", "ab	dkssud ")]),
    ("undo-off", ("on", False, ()), _typed("dkssud ") + [("bs",)]),
    ("configure-resets", ("on", True, ()), _typed("dks") + [("cfg", "suggest", None)] + _typed("sud ")
     + [("cfg", "on", None)] + _typed("dkssud ") + [("cfg", None, False), ("bs",)]),
    ("off-to-on", ("off", True, ()), _typed("dks") + [("cfg", "on", None)] + _typed("sud ") + _typed("dkssud ")),
    ("empty-and-double-space", ("on", True, ()), _typed("  ") + [("bs",)] + _typed("x ")),
    ("en-direction", ("on", True, ()), [("t", "ㅣㄴ"), ("t", " ")] + [("bs",)]),
    # ── 문장부호 경계(pytmux-960 · 863 Q3) — 교정 · 유지 각각. 경계 글자가 `then` 에 실린다.
    ("punct-fix-period", ("on", True, ()), _typed("dkssud.")),
    ("punct-fix-comma-then-undo", ("on", True, ()), _typed("dkssud,") + [("bs",), ("bs",)]),
    ("punct-fix-question", ("on", True, ()), _typed("dksl?") + [("r", 1, True)]),
    ("punct-fix-en-bang", ("on", True, ()), [("t", "ㅗ디ㅣㅐ"), ("t", "!")] + [("bs",)]),
    ("punct-run", ("on", True, ()), _typed("dkssud?! ") + [("bs",)]),
    ("punct-chunk", ("on", True, ()), [("t", "dkssud.gksrmf,")]),
    ("punct-preedit", ("on", True, ()), [("t", "ㅗ디ㅣㅐ.", True)]),
    ("punct-keep-english", ("on", True, ()), _typed("hello, world. ok? yes!")),
    ("punct-keep-number", ("on", True, ()), _typed("3.14 v1.2 ")),
    ("punct-suggest-mode", ("suggest", True, ()), _typed("dkssud.") + [("bs",)]),
    ("punct-cannot-fix", ("on", True, ()), [("t", c, False, False) for c in "dkssud,"]),
    ("punct-undo-keeps-punct", ("on", True, ()), _typed("dkssud.") + [("t", "."), ("bs",)]),
    ("m4-quoted-fix", ("on", True, ()), _typed("!“dkssud” ") + [("bs",), ("r", 2, True)]),
    ("m4-dotfile", ("on", True, ()), _typed("dkssud .dkssud ")),
    ("m4-undo-closing-punctuation", ("on", True, ()), _typed('"dkssud,")! ') + [("bs",)]),
    ("m4-learn", ("on", True, ()), _typed('“dkssud” ') + [("bs",), ("r", 1, True), ("r", 2, True)]
     + _typed("dkssud ") + [("bs",), ("r", 3, True), ("r", 4, True)] + _typed("dkssud ")),
    ("m4-certain", ("on", True, ()), [("t", "ㅗ디ㅣㅐ "), ("bs",), ("r", 1, True), ("r", 2, True),
                                      ("t", "ㅗ디ㅣㅐ "), ("bs",), ("r", 3, True), ("r", 4, True),
                                      ("t", "ㅗ디ㅣㅐ ")]),
    ("m4-ambiguous", ("on", True, ()), [("t", "sp 뭉 소드 재가 dks ")]),
    ("enter-is-not-a-boundary", ("on", True, ()), _typed("dkssud") + [("t", "\r")] + _typed(" ")),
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
            check = ev[4] if len(ev) > 4 else False
            prompt = ev[5] if len(ev) > 5 else False
            out = t.text(ev[1], preedit=pre, can_fix=can, can_check_left=check, can_check_prompt=prompt)
            rec = {"ev": "text", "s": ev[1], "preedit": pre, "can_fix": can}
            if check:
                rec["can_check_left"] = True
            if prompt:
                rec["can_check_prompt"] = True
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
    return {"steps": steps, "why_counts": dict(t.why_counts)}


def tracker_rows():
    return [{"id": tid, "mode": cfg[0], "undo": cfg[1], "user_keep": list(cfg[2]),
             **_run_tracker(cfg, events)} for tid, cfg, events in TRACKER]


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
        "tracker_consts": {"modes": list(a.MODES), "then": a.FIX_THEN, "boundary": a.BOUNDARY,
                           "wait_ms": a.FIX_WAIT_MS,
                           "pending_max": a.PENDING_MAX, "action": a.ACTION_FIX,
                           # pytmux-962 — 설정 값(`claude` 포함)과 그 풀이(설정 × Claude 패널인가).
                           "settings": list(a.SETTINGS),
                           "resolve": [[m, c, a.resolve_mode(m, c)]
                                       for m in list(a.SETTINGS) + ["bogus"] for c in (False, True)]},
        "feedback_labels": [[w, m, label] for w, m, label in a.FEEDBACK_LABELS],
    }


# ══ 상호작용 계약 답지(pytmux-872) — 정본 `clientio.on_key` 를 실제로 누른다 ══════════════════════════

# 키 이름 → (정본 이벤트 key, character, GUI 키). GUI 키는 `{"key": 이름, "ch": 글자?, 수식…}` —
# Rust 시험이 `base::keys::Key` 로 편다. 정본 이벤트는 Textual 표기다(실제 단말이 주는 이름).
CONTRACT_KEYS = {
    "space": ("space", " ", {"key": "char", "ch": " "}),
    "backspace": ("backspace", "\x7f", {"key": "backspace"}),
    "a": ("a", "a", {"key": "char", "ch": "a"}),
    "가": ("가", "가", {"key": "char", "ch": "가"}),
    "left": ("left", None, {"key": "left"}),
    "up": ("up", None, {"key": "up"}),
    "home": ("home", None, {"key": "home"}),
    "enter": ("enter", "\r", {"key": "enter"}),
    "tab": ("tab", "\t", {"key": "tab"}),
    "escape": ("escape", "\x1b", {"key": "escape"}),
    "delete": ("delete", None, {"key": "delete"}),
    "f5": ("f5", None, {"key": "f5"}),
    "f10": ("f10", None, {"key": "f10"}),
    "f12": ("f12", None, {"key": "f12"}),
    "ctrl+c": ("ctrl+c", "\x03", {"key": "char", "ch": "c", "ctrl": True}),
    "alt+b": ("alt+b", None, {"key": "char", "ch": "b", "alt": True}),
    "ctrl+backspace": ("ctrl+backspace", None, {"key": "backspace", "ctrl": True}),
    "ctrl+b": ("ctrl+b", "\x02", {"key": "char", "ch": "b", "ctrl": True}),
    "[": ("left_square_bracket", "[", {"key": "char", "ch": "["}),
    "q": ("q", "q", {"key": "char", "ch": "q"}),
    "o": ("o", "o", {"key": "char", "ch": "o"}),
    # 문장부호 경계(pytmux-960) — Textual 이 단말에서 주는 이름 그대로.
    ".": ("full_stop", ".", {"key": "char", "ch": "."}),
    ",": ("comma", ",", {"key": "char", "ch": ","}),
    '"': ("quotation_mark", '"', {"key": "char", "ch": '"'}),
}
for _c in "dkssud":
    CONTRACT_KEYS.setdefault(_c, (_c, _c, {"key": "char", "ch": _c}))

CONTRACT_WORD = [("key", c) for c in "dkssud"]          # 영문 자판으로 친 「안녕」 — 스페이스면 교정 감이다


def _ck(*names):
    return [("key", n) for n in names]


#: 되돌리기 창 안에서 누를 «제 것 아닌 키»(계약 ① · `interaction.rs` 의 `UNDO_STRAYS` 와 같은 격자).
CONTRACT_UNDO_STRAYS = ["a", "가", "space", "left", "up", "home", "enter", "tab", "escape", "delete", "f5",
               "ctrl+c", "alt+b", "ctrl+backspace"]

# (이름, 무리, 주장, 단계). 단계 = ("key", 이름) · ("key_closes", 이름 — 떠 있는 판을 닫는 키) ·
# ("focus", 패널). 주장은 `interaction.rs` 가 정본 출력 위에서 재는 계약 줄이다:
#   fix=N        — `on` 이 교정(`ime-fix`)을 정확히 N 번 낸다(그 뒤의 키는 평소대로)
#   undo         — `on` 의 둘째 교정이 되돌리기다(fallback = Backspace 바이트)
#   no_ride      — `on` 이 `off` 와 **통째로** 같다(그 모드에서는 기능을 안 탄다 · 교정 0)
#   measured     — 주장 없이 정본 출력만 싣는다(GUI 는 그래도 같아야 한다)
CONTRACT_SCENARIOS = [
    # ── 대조군 — 이것이 없으면 아래 「안 탄다」가 공허하다(버퍼가 원래 안 쌓였을 수도 있다)
    ("control-fix", "control", "fix=1", CONTRACT_WORD + _ck("space")),
    ("control-undo", "control", "undo", CONTRACT_WORD + _ck("space", "backspace")),
    # 문장부호 경계(pytmux-960) — 스페이스와 같은 반응 · 같은 되돌리기 · Enter 는 경계가 아니다.
    ("control-fix-period", "control", "fix=1", CONTRACT_WORD + _ck(".")),
    ("control-undo-comma", "control", "undo", CONTRACT_WORD + _ck(",", "backspace")),
    ("control-undo-quoted", "control", "undo",
     _ck(",", '"') + CONTRACT_WORD + _ck('"', "space", "backspace")),
    ("control-empty-backspaces", "control", "fix=1",
     _ck("backspace", "backspace", "backspace") + CONTRACT_WORD + _ck("space")),
    ("control-retype-after-undo", "control", "fix=3",
     CONTRACT_WORD + _ck("space") + _ck(*(["backspace"] * 8)) + CONTRACT_WORD + _ck("space")),
    ("boundary:leading-dot", "boundary", "no_ride", _ck(".") + CONTRACT_WORD + _ck("space")),
    ("boundary:enter-is-not", "boundary", "fix=0", CONTRACT_WORD + _ck("enter", "space")),
] + [
    # ── ① 되돌리기 창의 제 것 아닌 키: 평소대로 가고 창을 닫는다 → 다음 Backspace 는 평소대로
    (f"undo-stray:{s}", "undo-stray", "fix=1", CONTRACT_WORD + _ck("space", s, "backspace"))
    for s in CONTRACT_UNDO_STRAYS
] + [
    # ── ③ 모드별 무반응 — 그 모드의 반응은 꺼진 것과 같고, 모드를 나온 뒤 첫 스페이스는 평소 스페이스다
    ("mode:prefix-pending", "mode", "no_ride", CONTRACT_WORD + _ck("ctrl+b", "space", "space")),
    ("mode:copy", "mode", "no_ride", CONTRACT_WORD + _ck("ctrl+b", "[", "space", "q", "space")),
    ("mode:esc", "mode", "no_ride", CONTRACT_WORD + _ck("escape", "space", "space")),
    ("mode:command-line", "mode", "no_ride",
     CONTRACT_WORD + _ck("f12", "space") + [("key_closes", "escape")] + _ck("space")),
    ("mode:menu-screen", "mode", "no_ride", CONTRACT_WORD + _ck("f10") + [("key_closes", "escape")] + _ck("space")),
    # 되돌리기 창이 열린 채 프리픽스 — 프리픽스가 먹은 키 뒤의 Backspace 는 되돌리기가 아니다
    ("mode:prefix-in-undo-window", "mode", "fix=1", CONTRACT_WORD + _ck("space", "ctrl+b", "space", "backspace")),
    # ── ④ 포커스 이동이 버퍼를 비운다 — 패널 전환 뒤 첫 스페이스는 `유지`
    ("focus:server-moves", "focus", "fix=0", CONTRACT_WORD + [("focus", 2)] + _ck("space")),
    ("focus:prefix-o", "focus", "fix=0", CONTRACT_WORD + _ck("ctrl+b", "o") + [("focus", 2)] + _ck("space")),
    ("focus:in-undo-window", "focus", "fix=1", CONTRACT_WORD + _ck("space") + [("focus", 2)] + _ck("backspace")),
    # 갔다가 키 없이 돌아왔다 — 정본은 «다음 키에서» 패널을 대조하므로 버퍼가 산다(그 낱말은 여전히
    # 패널 1 의 입력줄에 있다). 주장 없이 정본 출력만 싣는다.
    ("focus:away-and-back", "focus", "measured", CONTRACT_WORD + [("focus", 2), ("focus", 1)] + _ck("space")),
]

CONTRACT_PANES = [{"id": 1}, {"id": 2}]


def _contract_item(rec):
    kind = rec[0]
    if kind == "in":
        return {"input": list(rec[1])}
    action, kw = rec[1], rec[2]
    if action == "ime-fix":
        fix = {"pane": kw.get("pane"), "expect": kw["expect"], "replace": kw["replace"],
               "then": kw["then"], "fallback": kw.get("fallback")}
        if kw.get("check_left"):
            fix["check_left"] = True
        return {"fix": fix}
    return {"cmd": action}


def _contract_merge(items):
    """한 단계 안의 이어진 패널 입력은 한 덩어리로 — 두 클라가 바이트를 몇 조각으로 보내는지는 계약 밖이다."""
    out = []
    for it in items:
        if "input" in it and out and "input" in out[-1]:
            out[-1]["input"].extend(it["input"])
        else:
            out.append(it)
    return out


def _contract_run(build_app, Key, C, clientfeatures, steps, mode):
    """시나리오 하나를 정본 앱 한 벌에 돌린다 — 단계마다 나간 것."""
    app = build_app()
    sent = []
    app.send_input = lambda d: sent.append(("in", bytes(d)))
    app.send_cmd = lambda action, **kw: sent.append(("cmd", action, kw))
    app.display_message = lambda *a, **kw: None
    # 그리기만 하는 두 문 — 키의 길(모드·판·버퍼)과 무관하고, 안 띄운 앱에는 그릴 화면이 없다.
    app._composite = lambda *a, **kw: None
    app.call_after_refresh = lambda *a, **kw: None
    app.layout = {"active": 1, "panes": [dict(p) for p in CONTRACT_PANES], "popup": None}
    app.server_knows = lambda name: True
    absent = mode == "absent"
    C.set_mode(app, "off" if absent else mode)
    real_key = clientfeatures.autoswitch_key
    if absent:
        clientfeatures.autoswitch_key = lambda *_a, **_k: False
    rows = []
    try:
        for kind, val in steps:
            del sent[:]
            if kind == "focus":
                app.layout = dict(app.layout, active=val)
            else:
                name, ch, _gui = CONTRACT_KEYS[val]
                app._last_esc_ts = -1e9            # 사람이 하나씩 누른 키(오토리핏 창 밖)
                app.on_key(Key(name, ch))
                if kind == "key_closes":
                    stack = app._contract_stack
                    if len(stack) < 2:
                        sys.exit(f"{val}: 닫을 판이 없다 — 시나리오가 틀렸다")
                    stack.pop()
            rows.append(_contract_merge([_contract_item(r) for r in sent]))
    finally:
        clientfeatures.autoswitch_key = real_key
    return rows


def contract_collect(root):
    scratch = tempfile.mkdtemp(prefix="pytmux-ime-contract-")
    cfg_path = os.path.join(scratch, "config")
    keep_path = os.path.join(scratch, "ime-keep.txt")
    open(cfg_path, "x").close()
    open(keep_path, "x").close()
    assert os.path.isfile(cfg_path) and os.path.isfile(keep_path)
    # ⛔ 이 상자의 진짜 상태·설정을 읽지도 쓰지도 않는다 — import 전에 세운다(루트 CLAUDE.md ⛔).
    os.environ["PYTMUX_HOME"] = scratch
    os.environ["PYTMUX_CONFIG"] = cfg_path
    os.environ.pop("NO_COLOR", None)
    for var in ("LANG", "LC_ALL", "LC_MESSAGES"):
        os.environ[var] = "C"
    sys.path.insert(0, root)
    from pytmuxlib import ipc
    state = os.path.abspath(ipc.default_state_dir())
    if not state.startswith(os.path.abspath(scratch)):
        sys.exit(f"상태 디렉터리가 스크래치 밖이다({state}) — 안 짓는다")
    from textual.app import App
    from textual.events import Key
    from pytmuxlib import clientfeatures, keymap
    from pytmuxlib.client import build_client_app
    from pytmuxlib.ime import autoswitch_client as C
    from pytmuxlib.tooltable import TOOL_COMMANDS

    # 앱을 띄우지 않았으니 Textual 의 화면 스택은 가짜다. 정본의 `push_screen` 덮어쓰기
    # (`_RenderMixin` — 판이 열리면 낱말 버퍼를 비운다)는 그대로 돌고, 그 아래 Textual 몫만 쌓는다.
    def _stack(self):
        st = self.__dict__.get("_contract_stack")
        if st is None:
            st = self.__dict__["_contract_stack"] = ["base"]
        return st

    App.screen_stack = property(_stack)
    App.push_screen = lambda self, screen, *a, **kw: _stack(self).append(screen)

    def build_app():
        return build_client_app(os.path.join(scratch, "x.sock"), keymap.load_config(cfg_path))

    rows = []
    for name, group, claim, steps in CONTRACT_SCENARIOS:
        outs = {mode: _contract_run(build_app, Key, C, clientfeatures, steps, mode)
                for mode in ("on", "off", "absent")}
        rows.append({
            "name": name, "group": group, "claim": claim,
            "steps": [{"kind": kind, "key": val} if kind != "focus" else {"kind": kind, "pane": val}
                      for kind, val in steps],
            "on": outs["on"], "off": outs["off"], "absent": outs["absent"],
        })
    names = [t[0] for t in TOOL_COMMANDS]
    if "ime-autoswitch" not in names:
        sys.exit("정본 도구 표에 `ime-autoswitch` 가 없다 — 표면이 사라졌으면 이 답지와 계약을 걷을 것")
    keys = {n: {"event": [ev, ch], "gui": gui} for n, (ev, ch, gui) in sorted(CONTRACT_KEYS.items())}
    return {"reactions": ["ime-autoswitch"], "keys": keys, "undo_strays": CONTRACT_UNDO_STRAYS,
            "layout_panes": [p["id"] for p in CONTRACT_PANES], "scenarios": rows}


def write_contract(path):
    data = contract_collect(PYTMUX)
    fixes = sum(1 for r in data["scenarios"] for st in r["on"] for it in st if "fix" in it)
    if not fixes:
        sys.exit("어느 시나리오도 교정을 안 냈다 — 정본을 헛돌렸다(대조군이 공허하다)")
    payload = {
        "_comment": "python3 scripts/gen_ime_autoswitch.py 로 생성(pytmux-872 · 계약 몫). 출처 = 빈 설정으로 "
                    "지은 정본 앱의 clientio.on_key 를 키마다 그대로 부른 값(send_input · send_cmd 기록).",
        **data,
    }
    with open(path, "w", encoding="utf-8") as fp:
        fp.write("{\n")
        items = list(payload.items())
        for i, (key, val) in enumerate(items):
            sep = "," if i + 1 < len(items) else ""
            if key == "scenarios":
                fp.write(' "scenarios": [\n')
                fp.write(",\n".join("  " + json.dumps(r, ensure_ascii=False, sort_keys=True,
                                                       separators=(",", ":")) for r in val))
                fp.write("\n ]" + sep + "\n")
            else:
                fp.write(f" {json.dumps(key)}: "
                         + json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                         + sep + "\n")
        fp.write("}\n")
    print(f"wrote {path} — 시나리오 {len(data['scenarios'])}개 · 교정 {fixes}건")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    fixtures = os.path.join(HERE, "..", "crates", "proto", "tests", "fixtures")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(fixtures, "ime_autoswitch.json"))
    ap.add_argument("--contract-out", default=os.path.join(fixtures, "ime_autoswitch_contract.json"))
    args = ap.parse_args(argv)
    out = build()
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    print(f"wrote {args.out}")
    # 계약 몫은 **맨 뒤**다 — 이 프로세스의 환경(스크래치 PYTMUX_HOME · 빈 설정)과 Textual 화면 스택을
    # 고쳐 놓으므로 위 순수 답지를 뽑은 다음에 돈다.
    write_contract(args.contract_out)


if __name__ == "__main__":
    main()

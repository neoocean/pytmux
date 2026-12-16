"""한/영 자동 전환 M0 — 두벌식 판정 순수 함수(pytmux-866).

설계 SSOT 는 트래커 문서(한/영 자동 전환 — 스페이스 시점 교정 시나리오) §2·§4·§5·§11 M0·§12 다.
두벌식 변환과 판정(`to_hangul` · `to_qwerty` · `judge`), 클라의 입력 상태와 예외 학습을 맡는다.
답지(`client/scripts/gen_ime_autoswitch.py` →
`client/crates/proto/tests/fixtures/ime_autoswitch.json`)로 Rust `base::ime_autoswitch` 와 묶인다.

# 무게

textual/rich 를 import 하지 않는다(모듈 최상단은 물론 어디서도). 서버 인터프리터도 `pytmuxlib.ime`
패키지를 읽는다(`ime/__init__.py` 머리말의 그 제약) — 표준 라이브러리만 쓴다. 데이터는 **처음 판정할
때** 읽는다(`lexicon()` · 캐시). import 만으로는 파일을 열지 않는다.

# 자판은 데이터다(§14)

`Layout` 하나가 자판 하나다 — 키↔자모 표 · 두 키 겹모음 · 두 키 겹받침 · 받침이 못 되는 자음.
`to_hangul`·`to_qwerty` 는 자판을 인자로 받는다(기본 `DUBEOLSIK`). 세벌식은 초·중·종성 키가 따로라
오토마타가 다르다 — 그때는 `Layout` 에 갈래를 하나 더하면 되고, 지금은 만들지 않는다.

# 종전 자모 → QWERTY 복원과 한 벌(pytmux-176)

명령 팔레트·명령줄의 한영 오타 복원(`clientutil.hangul_to_qwerty` · `_JAMO`)은 이 모듈의
`restore_qwerty` · `JAMO_TO_KEY` 를 다시 내보낸다. 표가 둘이면 SSOT 가 아니다.
"""
from __future__ import annotations

import os
from collections import Counter
import logging
from pathlib import Path
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple

from . import keep

# ---------------------------------------------------------------------------
# 한글 유니코드 산술(KS X 1001 이 아니라 유니코드 표준의 사실)
# ---------------------------------------------------------------------------
SYL_FIRST, SYL_LAST = 0xAC00, 0xD7A3
# 호환 자모 중 현대 자모(U+3131 ㄱ … U+3163 ㅣ). 옛 자모(U+3165~)는 키가 없다.
JAMO_FIRST, JAMO_LAST = 0x3131, 0x3163
CONS_LAST = 0x314E                       # ㅎ — 여기까지 자음, 그 뒤(ㅏ~)는 모음

CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"                         # 초성 19
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"                       # 중성 21
JONG = "\0ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"     # 종성 28(0 = 없음)


def is_syllable(ch: str) -> bool:
    return SYL_FIRST <= ord(ch) <= SYL_LAST


def is_jamo(ch: str) -> bool:
    """현대 호환 자모(U+3131–U+3163) 한 글자인가 — 「낱자」."""
    return JAMO_FIRST <= ord(ch) <= JAMO_LAST


def is_consonant(ch: str) -> bool:
    return JAMO_FIRST <= ord(ch) <= CONS_LAST


def is_vowel(ch: str) -> bool:
    return CONS_LAST < ord(ch) <= JAMO_LAST


def compose(cho: str, jung: str, jong: str = "") -> str:
    return chr(SYL_FIRST + (CHO.index(cho) * 21 + JUNG.index(jung)) * 28
               + (JONG.index(jong) if jong else 0))


def decompose(ch: str) -> Tuple[str, str, str]:
    """완성형 음절 → (초, 중, 종). 종성이 없으면 `""`."""
    s = ord(ch) - SYL_FIRST
    jong = JONG[s % 28]
    return CHO[s // 588], JUNG[(s // 28) % 21], ("" if jong == "\0" else jong)


# ---------------------------------------------------------------------------
# 자판(데이터)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Layout:
    """한글 자판 하나. 표는 전부 «자모 → 키»/«(앞, 뒤) → 합친 것» 모양의 데이터다.

    - `keys`: (자모, 키) — 한 키로 나는 자모. 대문자 키는 Shift(쌍자음·ㅒㅖ).
    - `vowel_pairs`: (앞, 뒤, 겹모음) — 두 키로 만드는 겹모음.
    - `final_pairs`: (앞, 뒤, 겹받침) — 두 키로 만드는 겹받침.
    - `no_final`: 받침이 못 되는 자음(두벌식의 ㄸㅃㅉ).
    """
    name: str
    keys: Tuple[Tuple[str, str], ...]
    vowel_pairs: Tuple[Tuple[str, str, str], ...]
    final_pairs: Tuple[Tuple[str, str, str], ...]
    no_final: str
    # 파생 색인(생성 때 한 번 짓는다).
    key_to_jamo: Dict[str, str] = field(init=False, repr=False, compare=False)
    jamo_to_key: Dict[str, str] = field(init=False, repr=False, compare=False)
    split: Dict[str, str] = field(init=False, repr=False, compare=False)
    vowel_join: Dict[Tuple[str, str], str] = field(init=False, repr=False, compare=False)
    final_join: Dict[Tuple[str, str], str] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        put = object.__setattr__
        put(self, "jamo_to_key", {j: k for j, k in self.keys})
        put(self, "key_to_jamo", {k: j for j, k in self.keys})
        put(self, "vowel_join", {(a, b): c for a, b, c in self.vowel_pairs})
        put(self, "final_join", {(a, b): c for a, b, c in self.final_pairs})
        put(self, "split", {c: a + b for a, b, c in self.vowel_pairs + self.final_pairs})

    @property
    def shift_keys(self) -> str:
        """Shift 로만 나는 키(대문자) — 두벌식의 `QWERTOP`."""
        return "".join(k for _, k in self.keys if k.isupper())

    def jamo_for_key(self, key: str) -> Optional[str]:
        """키 하나 → 자모. 표에 없는 대문자는 소문자와 같은 자모(§5.1)."""
        j = self.key_to_jamo.get(key)
        if j is None and key.isascii() and key.isupper():
            j = self.key_to_jamo.get(key.lower())
        return j


# 두벌식 표준(KS X 5002). 표준의 사실이라 저작물이 아니다(시나리오 §3.6).
DUBEOLSIK = Layout(
    name="dubeolsik",
    keys=(
        ("ㅂ", "q"), ("ㅈ", "w"), ("ㄷ", "e"), ("ㄱ", "r"), ("ㅅ", "t"), ("ㅛ", "y"),
        ("ㅕ", "u"), ("ㅑ", "i"), ("ㅐ", "o"), ("ㅔ", "p"), ("ㅁ", "a"), ("ㄴ", "s"),
        ("ㅇ", "d"), ("ㄹ", "f"), ("ㅎ", "g"), ("ㅗ", "h"), ("ㅓ", "j"), ("ㅏ", "k"),
        ("ㅣ", "l"), ("ㅋ", "z"), ("ㅌ", "x"), ("ㅊ", "c"), ("ㅍ", "v"), ("ㅠ", "b"),
        ("ㅜ", "n"), ("ㅡ", "m"),
        # Shift — 쌍자음 · ㅒㅖ
        ("ㅃ", "Q"), ("ㅉ", "W"), ("ㄸ", "E"), ("ㄲ", "R"), ("ㅆ", "T"), ("ㅒ", "O"),
        ("ㅖ", "P"),
    ),
    vowel_pairs=(
        ("ㅗ", "ㅏ", "ㅘ"), ("ㅗ", "ㅐ", "ㅙ"), ("ㅗ", "ㅣ", "ㅚ"), ("ㅜ", "ㅓ", "ㅝ"),
        ("ㅜ", "ㅔ", "ㅞ"), ("ㅜ", "ㅣ", "ㅟ"), ("ㅡ", "ㅣ", "ㅢ"),
    ),
    final_pairs=(
        ("ㄱ", "ㅅ", "ㄳ"), ("ㄴ", "ㅈ", "ㄵ"), ("ㄴ", "ㅎ", "ㄶ"), ("ㄹ", "ㄱ", "ㄺ"),
        ("ㄹ", "ㅁ", "ㄻ"), ("ㄹ", "ㅂ", "ㄼ"), ("ㄹ", "ㅅ", "ㄽ"), ("ㄹ", "ㅌ", "ㄾ"),
        ("ㄹ", "ㅍ", "ㄿ"), ("ㄹ", "ㅎ", "ㅀ"), ("ㅂ", "ㅅ", "ㅄ"),
    ),
    no_final="ㄸㅃㅉ",
)

# 종전 이름(`clientutil._JAMO`) — 키 정규화가 쓰는 자모 → 키 표.
JAMO_TO_KEY: Dict[str, str] = DUBEOLSIK.jamo_to_key


# ---------------------------------------------------------------------------
# 정방향 — 키 열 → 한글(두벌식 오토마타 · §5.2)
# ---------------------------------------------------------------------------
def to_hangul(keys: str, layout: Layout = DUBEOLSIK) -> str:
    """키 열을 자판대로 조립한다. 실제 IME 와 같은 규칙만 쓴다:

    - 자음: 초성 자리 → 받침 자리(받침이 못 되는 `no_final` 은 새 음절) → 겹받침 → 새 음절.
    - 모음: 초성 뒤 중성 → 겹모음(받침이 없을 때만) → 받침이 있으면 **도깨비불**(받침, 겹받침이면
      뒤 낱자를 떼어 새 음절의 초성으로).
    - 초성만·모음만 남은 것은 **호환 자모 낱자**로 낸다. 받침 없는 자음 연타는 겹자음으로 안 묶는다
      (`rtrt` → `ㄱㅅㄱㅅ`).
    - 자판에 없는 글자는 음절을 끝내고 그대로 지나간다.
    """
    out: List[str] = []
    cho = jung = jong = ""

    def flush():
        nonlocal cho, jung, jong
        if cho and jung:
            out.append(compose(cho, jung, jong))
        elif cho:
            out.append(cho)
        elif jung:
            out.append(jung)
        cho = jung = jong = ""

    for key in keys:
        j = layout.jamo_for_key(key)
        if j is None:
            flush()
            out.append(key)
        elif is_consonant(j):
            if cho and jung and not jong:
                if j in layout.no_final or j not in JONG:
                    flush()
                    cho = j
                else:
                    jong = j
            elif jong:
                both = layout.final_join.get((jong, j))
                if both:
                    jong = both
                else:
                    flush()
                    cho = j
            else:                       # 빈 상태 · 초성만 · 모음만
                flush()
                cho = j
        else:                           # 모음
            if jong:
                parts = layout.split.get(jong)
                if parts:               # 겹받침이면 뒤 낱자만 옮긴다
                    jong, carry = parts[0], parts[1]
                else:
                    jong, carry = "", jong
                flush()
                cho, jung = carry, j
            elif jung:
                both = layout.vowel_join.get((jung, j))
                if both:
                    jung = both
                else:
                    flush()
                    jung = j
            else:                       # 빈 상태 또는 초성만
                jung = j
    flush()
    return "".join(out)


# ---------------------------------------------------------------------------
# 역방향 — 한글 → 키 열(§5.3)
# ---------------------------------------------------------------------------
def _jamo_keys(j: str, layout: Layout) -> Optional[str]:
    k = layout.jamo_to_key.get(j)
    if k is not None:
        return k
    parts = layout.split.get(j)
    if parts is None:
        return None
    a, b = layout.jamo_to_key.get(parts[0]), layout.jamo_to_key.get(parts[1])
    return a + b if a is not None and b is not None else None


def _hangul_keys(ch: str, layout: Layout) -> Optional[str]:
    """한글 한 글자(완성형 음절 · 현대 호환 자모) → 키. 한글이 아니면 None."""
    if is_syllable(ch):
        return "".join(_jamo_keys(j, layout) or "" for j in decompose(ch) if j)
    if is_jamo(ch):
        return _jamo_keys(ch, layout)
    return None


def to_qwerty(text: str, layout: Layout = DUBEOLSIK) -> Optional[str]:
    """한글을 그 글을 낸 키 열로 되돌린다. 한글이 아닌 글자가 **하나라도** 섞이면 None(후보 없음).

    쌍자음·ㅒㅖ 는 대문자 한 키, 나머지 겹자모는 두 키다 — 역사상이 한 갈래로 정해진다."""
    out = []
    for ch in text:
        k = _hangul_keys(ch, layout)
        if k is None:
            return None
        out.append(k)
    return "".join(out)


def restore_qwerty(text: str, layout: Layout = DUBEOLSIK) -> str:
    """`to_qwerty` 의 관대판 — 한글만 키로 되돌리고 나머지는 그대로 둔다(pytmux-176 의 명령
    팔레트·명령줄 한영 오타 복원). 예: `ㅏㅑㅣㅣ` → `kill`, `네ㅣㅑㅅ` → `split`."""
    return "".join(_hangul_keys(ch, layout) or ch for ch in text)


# ---------------------------------------------------------------------------
# 데이터(`pytmuxlib/ime/data/`) — 두 언어가 같은 파일을 읽는다
# ---------------------------------------------------------------------------
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# 파일 이름(Rust `base::ime_autoswitch` 가 같은 이름을 `include_str!` 한다).
EN_WORDS_FILE = "en_words.txt"
COMMANDS_FILE = "commands.txt"
SLASH_COMMANDS_FILE = "slash_commands.txt"
CHAT_JAMO_FILE = "chat_jamo.txt"
EN_BIGRAMS_FILE = "en_bigrams.txt"        # 파생 — `build_bigram_text` 가 짓는다
KSX1001_FILE = "ksx1001_hangul.txt"       # 파생 — `ksx1001_text` 가 짓는다

# 바이그램 기호: 낱말 시작 `^` · 끝 `$`. 행 = 앞 글자(^ a…z), 열 = 뒤 글자(a…z $).
BIGRAM_ROWS = "^abcdefghijklmnopqrstuvwxyz"
BIGRAM_COLS = "abcdefghijklmnopqrstuvwxyz$"
# 「그럴듯」 문턱의 기본값 — `en_bigrams.txt` 의 `theta` 줄로 실린다(더 큰 표가 오면 제 문턱을
# 같이 가져온다). 단위는 log2 확률 × 100 의 바이그램 평균.
# pytmux-864 재조정(Google Books 상위 1만 · seen_min 2): 골든이 서는 창은 -460…-550 이고, -520 에서
# 평가용 한국어 231개 중 놓침 26 · 목록 밖 영어(LOO 175 · SCOWL<=60 표본 615) 오교정 0 · 22 였다
# (종전 -500 · seen_min 1 이면 골든 §12 #17 `dkssud!` 가 갈린다). 쓸기 표는 트래커 이슈 코멘트.
DEFAULT_THETA = -520
# 「원천에서 못 본(= 출현 수가 `seen_min` 미만인) 바이그램」을 몇 개까지 봐줄까. 두벌식으로 친
# 한국어는 `dk`(ㅇㅏ) · `hk`(ㅗㅏ) · `gk`(ㅎㅏ) 처럼 영어에 없는 연쇄를 거의 늘 낸다 — 평균보다 이 신호가 세다.
DEFAULT_UNSEEN_MAX = 0
# 「본 적 있다」의 최소 출현 수(원천 목록 전체에서 그 바이그램이 나온 횟수 · 유형 가중이라 대개 낱말
# 수와 같다) — 목록이 커지면(1만) 두벌식 연쇄 일부가 드문 영어 낱말 한두 개에서
# «본 것»이 된다(`dk` ← handkerchief 류). 그 몇 개짜리 바이그램은 못 본 것으로 친다(pytmux-864 재조정).
DEFAULT_SEEN_MIN = 2


def read_lines(text: str) -> List[str]:
    """`#` 부터 줄 끝을 지우고 빈 줄을 버린 줄들(앞뒤 공백 제거). 줄끝은 CRLF 여도 된다
    (p4 가 Windows 에 CRLF 로 푼다)."""
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def read_entries(text: str) -> List[str]:
    """목록 파일 형식: 항목은 **공백(줄바꿈 포함)으로 가른다** · `#` 부터 줄 끝은 주석."""
    return [e for line in read_lines(text) for e in line.split()]


def _read(name: str, data_dir: str) -> str:
    with open(os.path.join(data_dir, name), encoding="utf-8") as f:
        return f.read()


def ksx1001_syllables() -> FrozenSet[str]:
    """KS X 1001 완성형 한글 2,350자 — **계산**한다(들여온 표가 아니다).

    ⚠ `ch.encode("euc_kr")` 의 **성공 여부로는 못 가른다**: CPython 의 euc_kr 코덱은 표에 없는
    음절도 KS X 1001 부속서의 8바이트 조합 열(`0xA4D4` + 자모)로 인코딩해 11,172자 전부가
    성공한다(실측 2026-12-09). 표 안의 글자만 **2바이트**가 된다 — 그것으로 가른다."""
    return _ksx1001()


@lru_cache(maxsize=1)
def _ksx1001() -> FrozenSet[str]:
    out = []
    for o in range(SYL_FIRST, SYL_LAST + 1):
        ch = chr(o)
        try:
            if len(ch.encode("euc_kr")) == 2:
                out.append(ch)
        except UnicodeEncodeError:
            pass
    return frozenset(out)


def ksx1001_text() -> str:
    """`ksx1001_hangul.txt` 의 내용(파생). 유니코드 차례로 한 줄에 50자."""
    syl = sorted(ksx1001_syllables())
    lines = [
        "# KS X 1001 완성형 한글 음절(파생 데이터 — 손으로 고치지 않는다).",
        "# 짓는 법: python -m pytmuxlib.ime.autoswitch --write-data",
        "# 정본은 이 파일이 아니라 계산이다(`autoswitch.ksx1001_syllables`) — Rust 가 런타임에",
        "# 코덱이 없어 이 사본을 읽는다. 낡았는지는 tests/test_ime_autoswitch.py 가 잰다.",
        f"# {len(syl)}자",
    ]
    for i in range(0, len(syl), 50):
        lines.append("".join(syl[i:i + 50]))
    return "\n".join(lines) + "\n"


def _letters_only(w: str) -> bool:
    return w.isascii() and w.isalpha()


def build_bigram_table(words: Iterable[str], seen_min: int = DEFAULT_SEEN_MIN
                       ) -> Dict[Tuple[str, str], Tuple[int, bool]]:
    """낱말 목록 → 바이그램 표 `{(앞, 뒤): (점수, 본 적 있나)}`.

    점수 = round(100·log2((n(ab)+1)/(n(a·)+27))) — 더하기-하나 평활. 정수라 두 언어가 같은 합을
    낸다(부동소수 비교를 피한다 — 파이썬만 로그를 계산하고 Rust 는 정수를 읽는다).
    「본 적 있다」 = 그 바이그램의 출현 수가 `seen_min` 이상(드문 바이그램은 «안 본 것»)."""
    import math
    counts: Dict[Tuple[str, str], int] = {}
    for w in words:
        w = w.lower()
        if not _letters_only(w):
            continue
        seq = "^" + w + "$"
        for a, b in zip(seq, seq[1:]):
            counts[(a, b)] = counts.get((a, b), 0) + 1
    table = {}
    for a in BIGRAM_ROWS:
        row_total = sum(counts.get((a, b), 0) for b in BIGRAM_COLS)
        for b in BIGRAM_COLS:
            n = counts.get((a, b), 0)
            p = (n + 1) / (row_total + len(BIGRAM_COLS))
            table[(a, b)] = (int(round(100 * math.log2(p))), n >= seen_min)
    return table


def build_bigram_text(data_dir: str = DATA_DIR, theta: int = DEFAULT_THETA,
                      unseen_max: int = DEFAULT_UNSEEN_MAX,
                      seen_min: int = DEFAULT_SEEN_MIN) -> str:
    """`en_bigrams.txt` 의 내용(파생) — `en_words.txt` + `commands.txt` 에서 짓는다."""
    words = (read_entries(_read(EN_WORDS_FILE, data_dir))
             + read_entries(_read(COMMANDS_FILE, data_dir)))
    table = build_bigram_table(words, seen_min)
    lines = [
        "# 영어 글자 바이그램 점수(파생 데이터 — 손으로 고치지 않는다).",
        "# 짓는 법: python -m pytmuxlib.ime.autoswitch --write-data (en_words.txt 를 다시 뽑을 때는",
        "#         scripts/gen_ime_data.py 가 이것까지 쓴다).",
        "# 원천: 같은 디렉터리의 en_words.txt(Google Books Ngram v3 파생 · CC BY 3.0 — 출처·저작자",
        "#       표시·수정 내용은 en_words.txt 머리말과 client/PROVENANCE.md §2-b) + commands.txt",
        "#       (저장소 안에서 쓴 목록). 가중 = 유형(낱말마다 1) · 이 표는 그 목록에서 계산한 파생물이다.",
        "# 점수 = round(100 * log2((n(ab)+1) / (n(a*)+27))). 행 = 앞 글자(^ = 낱말 시작),",
        "# 열 = 뒤 글자 a..z 다음 $(= 낱말 끝). 점수 뒤 `*` = 「못 본」 바이그램 — 원천 전체에서의",
        f"# 출현 수가 {seen_min} 미만(seen_min = {seen_min} · 드문 바이그램도 못 본 것으로 친다).",
        "# 「그럴듯」 = 못 본 바이그램 수 <= unseen_max 이고 점수 합 >= theta * (글자 수 + 1).",
        "# 더 큰 표로 갈아끼울 때는 이 형식을 지키고 theta · unseen_max 를 같이 싣는다(문턱 재조정 ·",
        "# 골든 시험의 sha256 고정 — tests/test_ime_autoswitch.py).",
        f"theta {theta}",
        f"unseen_max {unseen_max}",
        "cols " + BIGRAM_COLS,
    ]
    for a in BIGRAM_ROWS:
        cells = []
        for b in BIGRAM_COLS:
            score, seen = table[(a, b)]
            cells.append(str(score) + ("" if seen else "*"))
        lines.append(a + " " + " ".join(cells))
    return "\n".join(lines) + "\n"


class Bigrams(NamedTuple):
    theta: int
    unseen_max: int
    table: Dict[Tuple[str, str], Tuple[int, bool]]


def parse_bigrams(text: str) -> Bigrams:
    theta = unseen_max = None
    cols = None
    table: Dict[Tuple[str, str], Tuple[int, bool]] = {}
    for line in read_lines(text):
        head, _, rest = line.partition(" ")
        if head == "theta":
            theta = int(rest)
        elif head == "unseen_max":
            unseen_max = int(rest)
        elif head == "cols":
            cols = rest.strip()
        else:
            if cols is None:
                raise ValueError("en_bigrams: cols 줄보다 행이 먼저 왔다")
            vals = rest.split()
            if len(head) != 1 or len(vals) != len(cols):
                raise ValueError(f"en_bigrams: 행 모양이 틀렸다: {line[:20]}")
            for b, v in zip(cols, vals):
                seen = not v.endswith("*")
                table[(head, b)] = (int(v.rstrip("*")), seen)
    if theta is None or unseen_max is None:
        raise ValueError("en_bigrams: theta · unseen_max 줄이 없다")
    return Bigrams(theta, unseen_max, table)


def parse_chat(entries: Iterable[str]) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """채팅 자모 목록 → (그대로 맞는 것, `X+` 의 X — 한 자모의 1회 이상 반복)."""
    exact, runs = set(), set()
    for e in entries:
        if len(e) == 2 and e.endswith("+"):
            runs.add(e[0])
        else:
            exact.add(e)
    return frozenset(exact), frozenset(runs)


@dataclass(frozen=True)
class Lexicon:
    en_words: FrozenSet[str]
    commands: FrozenSet[str]
    chat_exact: FrozenSet[str]
    chat_runs: FrozenSet[str]
    bigrams: Bigrams
    common: FrozenSet[str]          # KS X 1001 음절
    ko_syllables: FrozenSet[str] = frozenset()
    ko_bigrams: FrozenSet[str] = frozenset()
    slash_commands: FrozenSet[str] = frozenset()
    prompt_commands: FrozenSet[str] = frozenset()


def load_lexicon(data_dir: str = DATA_DIR) -> Lexicon:
    """데이터 디렉터리를 읽어 판정 사전을 짓는다. 더 큰 목록은 **같은 이름의 파일을 갈아끼우면**
    된다(형식 = `read_entries` · 영어 바이그램은 `parse_bigrams`). 1음절과 한글 바이그램은
    내장 목록을 사용한다."""
    exact, runs = parse_chat(read_entries(_read(CHAT_JAMO_FILE, data_dir)))
    commands = _read(COMMANDS_FILE, data_dir)
    prompt_commands = (line for line in commands.splitlines() if line.rstrip().endswith("# shell-prompt"))
    return Lexicon(
        en_words=frozenset(w.lower() for w in read_entries(_read(EN_WORDS_FILE, data_dir))),
        commands=frozenset(w.lower() for w in read_entries(commands)),
        prompt_commands=frozenset(w.lower() for line in prompt_commands for w in read_entries(line)),
        chat_exact=exact,
        chat_runs=runs,
        bigrams=parse_bigrams(_read(EN_BIGRAMS_FILE, data_dir)),
        common=ksx1001_syllables(),
        ko_syllables=frozenset(read_entries(_read("ko_syllables.txt", DATA_DIR))),
        ko_bigrams=frozenset(read_entries(_read("ko_bigrams.txt", DATA_DIR))),
        slash_commands=frozenset(w.lower() for w in read_entries(_read(SLASH_COMMANDS_FILE, DATA_DIR))),
    )


@lru_cache(maxsize=1)
def lexicon() -> Lexicon:
    """내장 사전(처음 부를 때 한 번 읽는다)."""
    return load_lexicon()


# ---------------------------------------------------------------------------
# 점수(§5.4)
# ---------------------------------------------------------------------------
def e_certain(w: str, lex: Lexicon) -> bool:
    """내장 영어 낱말 · 명령 이름 목록에 있다(소문자로 대조)."""
    lw = w.lower()
    return lw in lex.en_words or lw in lex.commands


def bigram_score(w: str, lex: Lexicon) -> Tuple[int, int]:
    """(점수 합, 못 본 바이그램 수) — 낱말 시작·끝 표지 포함, 소문자로."""
    seq = "^" + w.lower() + "$"
    total = unseen = 0
    for a, b in zip(seq, seq[1:]):
        score, seen = lex.bigrams.table[(a, b)]
        total += score
        unseen += 0 if seen else 1
    return total, unseen


def e_plausible(w: str, lex: Lexicon) -> bool:
    """영어로 그럴듯한가 — 못 본 바이그램이 `unseen_max` 이하이고 점수 평균이 `theta` 이상.

    낱말 **안쪽의 대문자**는 영어가 아니다(`goTek` 의 `T` 는 Shift 쌍자음 키다 — 첫 글자
    대문자만 문장 첫머리로 봐준다)."""
    if not _letters_only(w) or any(c.isupper() for c in w[1:]):
        return False
    total, unseen = bigram_score(w, lex)
    return unseen <= lex.bigrams.unseen_max and total >= lex.bigrams.theta * (len(w) + 1)


def k_valid(h: str) -> bool:
    """전부 완성형 음절이다(낱자 없음)."""
    return bool(h) and all(is_syllable(c) for c in h)


def k_common(h: str, lex: Lexicon) -> bool:
    return all(c in lex.common for c in h)


def k_plausible(w: str, lex: Lexicon) -> bool:
    if len(w) == 1:
        return w in lex.ko_syllables
    return all(w[i:i + 2] in lex.ko_bigrams for i in range(len(w) - 1))


def is_chat_jamo(w: str, lex: Lexicon) -> bool:
    if w in lex.chat_exact:
        return True
    return len(set(w)) == 1 and w[0] in lex.chat_runs


# ---------------------------------------------------------------------------
# 판정(§5.5)
# ---------------------------------------------------------------------------
MAX_WORD = 64                 # 길이 상한(자) — 넘으면 유지
TRAIL_PUNCT = ".,?!"          # 두 자판에서 같은 키 — 떼고 판정한 뒤 다시 붙인다

LEAD_BOUNDARY_PUNCT = ",?!"
LEAD_PUNCT = LEAD_BOUNDARY_PUNCT + "\"'“‘([{〈《「『"
END_PUNCT = TRAIL_PUNCT + "\"'”’)]}〉》」』"


def word_parts(word: str) -> Tuple[str, str, str]:
    unprefixed = word.lstrip(LEAD_PUNCT)
    core = unprefixed.rstrip(END_PUNCT)
    return word[:len(word) - len(unprefixed)], core, unprefixed[len(core):]


KEEP, SUGGEST, FIX = "keep", "suggest", "fix"

# `why` 토막(답지에 함께 고정한다 — 「같은 답을 다른 이유로」 내는 드리프트를 잡는다).
WHY_EMPTY = "empty"
WHY_TOO_LONG = "too-long"
WHY_NOT_WORD = "not-word"           # 숫자·기호가 섞였다(경로·옵션·URL·식별자)
WHY_MIXED = "mixed-script"          # 한글과 ASCII 가 한 낱말에
WHY_UPPER = "upper"                 # QWERTOP 밖의 대문자(약어·식별자·Caps)
WHY_USER = "user-keep"              # 사용자 예외 사전
WHY_E_CERTAIN = "e-certain"         # 영어 낱말·명령 목록에 있다
WHY_K_INVALID = "k-invalid"         # 한글로 읽으면 낱자가 남는다
WHY_ONE_SYL = "one-syllable"        # 한글로 1음절
WHY_K_RARE = "k-rare"               # 한글로 읽으면 KS X 1001 밖 음절
WHY_E_IMPLAUSIBLE = "e-implausible"  # 영어로 볼 수 없고 한글로는 멀쩡하다 → 교정
WHY_E_PLAUSIBLE = "e-plausible"     # 영어로도 그럴듯하다 → 제안만
WHY_CHAT = "chat-jamo"              # ㅋㅋ ㅇㅇ ㅠㅠ …
WHY_K_VALID = "k-valid"             # 멀쩡한 한글
WHY_K_AMBIGUOUS = "k-ambiguous"     # 한글 근거가 약하고 확실한 영어와 겹친다 → 제안만
WHY_STRAY = "stray-jamo"            # 낱자가 섞였고 영어로 그럴듯하다 → 교정
WHY_E_UNCERTAIN = "e-uncertain"     # 그 밖 → 제안만

WHY_SLASH_COMMAND = "slash-command"
WHY_SHELL_COMMAND = "shell-command"

WHY_TOKENS = (
    WHY_EMPTY, WHY_TOO_LONG, WHY_NOT_WORD, WHY_MIXED, WHY_UPPER, WHY_USER, WHY_E_CERTAIN,
    WHY_K_INVALID, WHY_ONE_SYL, WHY_K_RARE, WHY_E_IMPLAUSIBLE, WHY_E_PLAUSIBLE, WHY_CHAT,
    WHY_K_VALID, WHY_K_AMBIGUOUS, WHY_STRAY, WHY_E_UNCERTAIN, WHY_SLASH_COMMAND, WHY_SHELL_COMMAND,
)


class Verdict(NamedTuple):
    kind: str                   # "keep" | "suggest" | "fix"
    text: str                   # keep 이면 받은 낱말 그대로, 아니면 후보(+ 꼬리 문장부호)
    to_mode: Optional[str]      # "ko" | "en" | None(keep)
    why: str                    # WHY_* 토막


def _keep(word: str, why: str) -> Verdict:
    return Verdict(KEEP, word, None, why)


def judge(word: str, user_keep: Iterable[str] = (), *, lex: Optional[Lexicon] = None,
          layout: Layout = DUBEOLSIK, at_prompt: bool = False) -> Verdict:
    """낱말 하나(마지막 경계 이후의 확정 글자열)를 판정한다 — 순수 함수(I1).

    규칙은 위에서 아래로 첫 줄이 이긴다. 「유지」 줄이 전부 앞에 있는 것이 설계다
    (틀린 교정 한 번은 놓친 교정 열 번보다 나쁘다)."""
    lex = lex or lexicon()
    if not word:
        return _keep(word, WHY_EMPTY)
    if len(word) > MAX_WORD:
        return _keep(word, WHY_TOO_LONG)
    if word.startswith("/"):
        core = word[1:].rstrip(END_PUNCT)
        if core and all(is_syllable(c) or is_jamo(c) for c in core):
            if any(entry in (core, "/" + core) for entry in user_keep):
                return _keep(word, WHY_USER)
            e = restore_qwerty(core, layout)
            if e_certain(e, lex) or e.lower() in lex.slash_commands:
                return Verdict(FIX, "/" + e + word[1 + len(core):], "en", WHY_SLASH_COMMAND)
        return _keep(word, WHY_NOT_WORD)
    head, core, tail = word_parts(word)
    if at_prompt and len(word) == 1 and is_syllable(word):
        if word in user_keep:
            return _keep(word, WHY_USER)
        # 전체 명령 목록을 쓰면 «그»(rm)·«해»(go)·«여»(du) 같은 흔한 말까지 바뀐다.
        e = restore_qwerty(word, layout)
        if e.lower() in lex.prompt_commands:
            return Verdict(FIX, e, "en", WHY_SHELL_COMMAND)
    if not core:
        return _keep(word, WHY_NOT_WORD)
    ascii_letters = all(c.isascii() and c.isalpha() for c in core)
    hangul = all(is_syllable(c) or is_jamo(c) for c in core)
    if ascii_letters:
        return _judge_ascii(word, head, core, tail, user_keep, lex, layout)
    if hangul:
        return _judge_hangul(word, head, core, tail, user_keep, lex, layout)
    letters = all((c.isascii() and c.isalpha()) or is_syllable(c) or is_jamo(c) for c in core)
    return _keep(word, WHY_MIXED if letters else WHY_NOT_WORD)


def _judge_ascii(word, head, w, tail, user_keep, lex, layout) -> Verdict:
    """(가) 영문 모드로 친 한국어인가."""
    shift = layout.shift_keys
    if any(c.isupper() and c not in shift for c in w):
        return _keep(word, WHY_UPPER)
    if w.lower() in {u.lower() for u in user_keep}:
        return _keep(word, WHY_USER)
    if e_certain(w, lex):
        return _keep(word, WHY_E_CERTAIN)
    h = to_hangul(w, layout)
    if not k_valid(h):
        return _keep(word, WHY_K_INVALID)
    if len(h) == 1 and not k_plausible(h, lex):
        return _keep(word, WHY_ONE_SYL)
    if not k_common(h, lex):
        return _keep(word, WHY_K_RARE)
    if not e_plausible(w, lex):
        return Verdict(FIX, head + h + tail, "ko", WHY_E_IMPLAUSIBLE)
    return Verdict(SUGGEST, head + h + tail, "ko", WHY_E_PLAUSIBLE)


def _judge_hangul(word, head, w, tail, user_keep, lex, layout) -> Verdict:
    """(나) 한글 모드로 친 영어인가."""
    if is_chat_jamo(w, lex):
        return _keep(word, WHY_CHAT)
    if w in set(user_keep):
        return _keep(word, WHY_USER)
    e = restore_qwerty(w, layout)       # w 는 한글뿐이라 to_qwerty 와 같다(None 이 없다)
    common = k_valid(w) and k_common(w, lex)
    # Windows 별칭을 추가해도 문장 속 한 음절은 프롬프트 규칙 없이 그 별칭으로 판정하지 않는다.
    lower = e.lower()
    certain = lower in lex.en_words or (lower in lex.commands and (len(w) != 1 or lower not in lex.prompt_commands))
    if common and certain and not k_plausible(w, lex):
        return Verdict(SUGGEST, head + e + tail, "en", WHY_K_AMBIGUOUS)
    if common:
        return _keep(word, WHY_K_VALID)
    if certain:
        return Verdict(FIX, head + e + tail, "en", WHY_E_CERTAIN)
    if not k_valid(w) and len(e) >= 4 and e_plausible(e, lex):
        return Verdict(FIX, head + e + tail, "en", WHY_STRAY)
    return Verdict(SUGGEST, head + e + tail, "en", WHY_E_UNCERTAIN)


# ---------------------------------------------------------------------------
# M1 — 낱말 버퍼 · 되돌리기 창의 **순수 상태 기계**(pytmux-868 정본 · pytmux-869 GUI)
# ---------------------------------------------------------------------------
# 시나리오 §8.1(조합과 스페이스) · §8.3(낱말 버퍼의 수명) · §10.1(되돌리기) · §10.3(두 클라의 동일성).
# 입력 사건을 받아 「보낼 것」의 목록을 돌려준다. 예외 사전 경로를 받은 경우에만 파일을 읽고 쓴다. 두 클라(정본
# `ime/autoswitch_client.py` · GUI `session_view.rs`)는 키를 사건으로 옮기고 나온 것을 보내기만 한다.
# Rust `base::ime_autoswitch::Tracker` 가 같은 사건 열에 같은 출력 열을 내는지는 답지
# (`client/scripts/gen_ime_autoswitch.py` 의 `tracker` 칸)가 잰다.
#
# 출력(dict 하나가 한 가지 일):
#   {"do": "send", "text": s}                 평소 입력으로 보낸다(이어진 send 는 하나로 합친다)
#   {"do": "fix", "id", "expect", "replace", "then", "fallback", "undo", "to_mode"}
#                                             서버 `ime-fix` 한 줄(계약 = `ime/fix.py` 머리말)
#   {"do": "note", "what", "to_mode"}         배지 피드백만(`suggest` · 회신 뒤 `fix`/`undo`)
#
# ★ I5 — `off` 면 상태를 하나도 안 갖고 받은 것을 그대로 `send` 한다(기능이 없을 때와 바이트가 같다).
# ★ I3 — 교정 줄의 사용자 경계 글자(스페이스 또는 문장부호 — `BOUNDARY`)는 `then` 에 실린다(따로
#   `send` 하지 않는다). 되돌리기 줄의 사용자 Backspace 는 `fallback` 에 실린다(거절이면 그것이 평소대로 간다).
# ★ 되돌리기 창은 **교정을 보낸 순간** 연다(회신을 안 기다린다) — 회신 전에 Backspace 가 와도
#   서버가 같은 클라의 입력을 줄 세워 교정 뒤에 대조하므로(`fix.py` X8), 교정이 거절됐으면 그
#   되돌리기의 에코 대조가 실패해 Backspace 하나가 평소대로 간다. 회신이 거절이면 창을 닫는다.
MODE_OFF, MODE_SUGGEST, MODE_ON = "off", "suggest", "on"
MODES = (MODE_OFF, MODE_SUGGEST, MODE_ON)
#: 설정 값 `claude`(pytmux-962 · 시나리오 부록 C Q9) — 상태 기계의 모드가 **아니라** 설정이다. 클라가
#: 키마다 활성 패널이 Claude 패널인지(서버 status `panes_claude[].claude`) 보고 [`resolve_mode`] 로
#: `on`/`off` 로 풀어 `Tracker` 에 먹인다. 그래서 Claude 아닌 패널은 `off` 와 **같은 갈래**(I5)를 탄다.
#: `Tracker` 에 이 값이 그대로 오면 `off` 다(모르는 값 = `off` — 「모르면 안 켠다」).
MODE_CLAUDE = "claude"
#: 설정이 가질 수 있는 값 전부(서버 옵션 `ime-autoswitch` · `cmdmap.AUTOSWITCH_MODES` 와 같다).
SETTINGS = MODES + (MODE_CLAUDE,)


def resolve_mode(setting: str, is_claude: bool) -> str:
    """설정 값 → 이 패널에서 `Tracker` 가 쓸 모드. `claude` 는 Claude 패널에서만 `on`, 그 밖은 `off`.
    모르는 값은 `off`."""
    if setting == MODE_CLAUDE:
        return MODE_ON if is_claude else MODE_OFF
    return setting if setting in MODES else MODE_OFF
#: 서버 명령 이름(`ime/fix.py` 의 `ACTION` — 이 모듈은 서버 모듈을 안 읽는다).
ACTION_FIX = "ime-fix"
CAP_CHECK_LEFT = "ime-fix-check-left"
CAP_CHECK_PROMPT = "ime-fix-check-prompt"
#: 교정 뒤에 붙는 사용자의 키의 기본 — 스페이스 하나(I3). 실제 `then` 은 교정을 건 경계 글자다.
FIX_THEN = " "
#: 낱말 경계 = 교정을 거는 사용자의 키 하나(pytmux-960 · 863 Q3 결정): 스페이스 + 문장부호 `. , ? !`.
#: ⛔ Enter 는 안 건다(실행 직전에 명령이 바뀐다 — 제어 문자라 버퍼를 비울 뿐이다). 문장부호는 두벌식
#: 두 자판에서 같은 키라 어느 모드로 쳐도 같은 글자다 — 경계로 떼어 내므로 역변환에 안 섞인다.
BOUNDARY = " " + TRAIL_PUNCT


def is_boundary(c: str) -> bool:
    """교정을 거는 낱말 경계 글자인가(`BOUNDARY`)."""
    return len(c) == 1 and c in BOUNDARY

#: 에코를 기다릴 상한(ms) — 서버 기본값과 같다(`fix.WAIT_DEFAULT_MS` · §6.5).
FIX_WAIT_MS = 150
#: 회신을 기다리는 교정의 수 상한 — 회신이 안 오는 옛 경로에서도 장부가 자라지 않게.
PENDING_MAX = 32

#: 배지 피드백 낱말(§9.3) — 두 클라가 **같은 낱말**을 쓴다(답지에 고정). 그림은 클라의 것이다.
FEEDBACK_LABELS = (
    ("fix", "ko", "EN→한"),
    ("fix", "en", "한→EN"),
    ("suggest", "ko", "한?"),
    ("suggest", "en", "EN?"),
    ("undo", None, "↶"),
)


def feedback_label(what: str, to_mode: Optional[str]) -> Optional[str]:
    """피드백 낱말 — 모르는 짝이면 None(안 그린다)."""
    for w, m, label in FEEDBACK_LABELS:
        if w == what and (m == to_mode or w == "undo"):
            return label
    return None


def is_control(c: str) -> bool:
    """C0 · DEL · C1 제어 문자 — 낱말을 끊고 버퍼를 비운다(Tab · Enter · ESC …)."""
    o = ord(c)
    return o < 0x20 or o == 0x7F or 0x80 <= o <= 0x9F


def classify_key(key: str, character: Optional[str], data: Optional[bytes]) -> Tuple[str, str]:
    """패널로 가는 키 한 건 → 상태 기계 사건 `(종류, 값)`. 종류는 `text` · `bs` · `other`.

    - `text` — 글자 한 개이고, 보낼 바이트가 **그 글자의 UTF-8 그대로**일 때만(kitty 패널이 CSI u 로
      바꾼 키 · 편집 키 번역이 바꾼 키는 `other`).
    - `bs` — 수식 없는 Backspace(값 = 보낼 바이트를 latin-1 로 편 글 — 거절 갈래가 그것을 그대로 보낸다).
    - `other` — 그 밖 전부(버퍼를 비운다).

    키 이름은 정본(Textual) 표기다. GUI 는 같은 판정을 `base::ime_autoswitch::classify_key` 로 한다."""
    if not data:
        return ("other", "")
    if key == "backspace":
        return ("bs", data.decode("latin-1"))
    if character and len(character) == 1 and not is_control(character) \
            and data == character.encode("utf-8"):
        return ("text", character)
    return ("other", "")


class Tracker:
    """낱말 버퍼 + 되돌리기 창(§8.3 · §10.1). 패널 하나가 아니라 **클라 하나**에 하나다 — 패널이
    바뀌면 클라가 `reset` 한다(「의심스러우면 비운다」)."""

    def __init__(self, mode: str = MODE_OFF, undo: bool = True, user_keep: Iterable[str] = (),
                 *, lex: Optional[Lexicon] = None, keep_path: Optional[Path] = None):
        self.mode = mode if mode in MODES else MODE_OFF
        self.undo = bool(undo)
        self.user_keep = {w.lower() for w in user_keep}
        self.keep_path = keep_path
        self._keep_stamp: Optional[Tuple[int, int]] = None
        self._file_keep: set[str] = set()
        self._undone_once: set[str] = set()
        self.why_counts: Counter[str] = Counter()
        self._lex = lex
        self.buf = ""
        self.overflow = False
        # 빈 버퍼에서 지웠으면 화면에서 다음 낱말의 앞 경계를 확인해야 한다.
        self.check_left = False
        self.first_word = True
        #: 되돌리기 창 `(id, 원문, 교정 글, 경계 글자, 학습 가능 여부)` — 닫는 문장부호와 그 뒤 첫 공백까지 이어진다.
        self.window: Optional[Tuple[int, str, str, str, bool]] = None
        self.next_id = 1
        #: 회신을 기다리는 교정 `id → (what, to_mode, learning)` — `reset` 과 무관하다(회신은 늦게 온다).
        self.pending: Dict[int, Tuple[str, Optional[str], Optional[Tuple[int, str]]]] = {}

    # ---- 설정 ----------------------------------------------------------
    def configure(self, mode: Optional[str] = None, undo: Optional[bool] = None) -> None:
        if mode is not None:
            mode = mode if mode in MODES else MODE_OFF
            if mode != self.mode:
                self.mode = mode
                self.reset()
        if undo is not None:
            self.undo = bool(undo)
            if not self.undo:
                self.window = None

    def reset(self) -> None:
        """버퍼 · 넘침 · 되돌리기 창을 비운다(그 밖의 키 · 마우스 · 포커스 · 패널 전환 · 붙여넣기 ·
        모드 전환 · 재접속 — §8.3)."""
        self.buf = ""
        self.overflow = False
        self.check_left = False
        self.first_word = True
        self.window = None

    # ---- 사건 ----------------------------------------------------------
    def text(self, s: str, preedit: bool = False, can_fix: bool = True,
             *, can_check_left: bool = False, can_check_prompt: bool = False) -> List[dict]:
        """확정 글자열(키 한 개의 글자 또는 IME 확정 덩어리). `preedit` = 조합이 아직 남았다(§8.1 ④ —
        그 덩어리의 스페이스는 교정하지 않는다). `can_fix` = 지금 `ime-fix` 를 보낼 수 있다(서버가
        안다 · 대상이 평범한 패널이다). `can_check_left` = 서버가 낱말 앞 경계도 확인할 수 있다."""
        if self.mode == MODE_OFF:
            return [_send(s)] if s else []
        out: List[dict] = []
        for c in s:
            if self.window is not None and not preedit:
                fid, orig, fixed, suffix, learnable = self.window
                if (not suffix.endswith(" ") and len(suffix) < MAX_WORD
                        and (c in END_PUNCT or c == " ")):
                    self.window = (fid, orig, fixed, suffix + c, learnable)
                    _push_send(out, c)
                    continue
            # Keep a leading dot in the buffer as part of a filename or path.
            leading = (c in TRAIL_PUNCT and not self.overflow
                       and (c == "." or self.window is None)
                       and all(p == "." or p in LEAD_PUNCT for p in self.buf))
            if is_boundary(c) and not leading:
                self._boundary(c, out, preedit, can_fix, can_check_left, can_check_prompt)
            elif is_control(c):
                self.reset()
                _push_send(out, c)
            else:
                self.window = None
                if self.overflow or len(self.buf) >= MAX_WORD:
                    self.overflow = True
                else:
                    self.buf += c
                _push_send(out, c)
        return out

    def backspace(self, bs: str, can_fix: bool = True) -> List[dict]:
        """수식 없는 Backspace. `bs` = 평소 경로가 보낼 바이트(글)."""
        if self.mode == MODE_OFF:
            return [_send(bs)]
        win, self.window = self.window, None
        if win is not None and self.undo and can_fix and self.mode == MODE_ON:
            fid, orig, fixed, then, learnable = win
            self.reset()
            learning = (fid, word_parts(orig)[1].lower()) if learnable else None
            return [self._fix(fixed + then, orig, bs, True, None, "undo", then, learning)]
        if self.buf:
            self.buf = self.buf[:-1]
        else:
            # 빈 버퍼에서 지우면 화면의 앞 낱말로 들어간다 — 버퍼가 그 낱말을 모른다.
            self.check_left = True
        return [_send(bs)]

    def other(self) -> List[dict]:
        """그 밖의 키 — 버퍼를 비운다. 키 자체는 클라가 평소대로 보낸다(여기서는 아무것도 안 낸다)."""
        self.reset()
        return []

    def result(self, fid, ok: bool) -> List[dict]:
        """`ime_fix` 회신. 통과면 피드백 한 줄(`fix`/`undo`), 거절이면 그 교정의 되돌리기 창을 닫는다."""
        meta = self.pending.pop(fid, None) if isinstance(fid, int) else None
        if meta is None:
            return []
        if not ok:
            if self.window is not None and self.window[0] == fid:
                self.window = None
            for pending_id, (what, to_mode, learning) in self.pending.items():
                if learning is not None and learning[0] == fid:
                    self.pending[pending_id] = (what, to_mode, None)
            return []
        what, to_mode, learning = meta
        if learning is not None:
            self._learn(learning[1])
        return [{"do": "note", "what": what, "to_mode": to_mode}]

    def _learn(self, word: str) -> None:
        if word in self.user_keep or word in self._file_keep:
            return
        if word not in self._undone_once:
            self._undone_once.add(word)
            return
        if self.keep_path is None:
            self.user_keep.add(word)
        else:
            try:
                self._file_keep = keep.add(self.keep_path, word)
                self._keep_stamp = None
            except (OSError, UnicodeError) as exc:
                logging.getLogger(__name__).error("IME dictionary save failed: %s", exc)
                return  # 다음 성공한 되돌림에서 다시 저장한다.
        self._undone_once.discard(word)

    # ---- 안 --------------------------------------------------------------
    def _boundary(self, b: str, out: List[dict], preedit: bool, can_fix: bool,
                  can_check_left: bool, can_check_prompt: bool) -> None:
        """경계 글자 `b`(스페이스 · `. , ? !`) — 앞 낱말을 판정한다. `b` 는 어느 갈래에서든 한 번 간다(I3)."""
        word, overflow, check_left = self.buf, self.overflow, self.check_left
        first_word = self.first_word
        self.reset()
        self.first_word = first_word and not (word or overflow) and b == " "
        if preedit or overflow or not word:
            _push_send(out, b)
            return
        self._reload_keep()
        at_prompt = first_word and b == " " and can_check_prompt and can_fix and self.mode == MODE_ON
        v = judge(word, self.user_keep | self._file_keep, lex=self._lex or lexicon(), at_prompt=at_prompt)
        check_prompt = v.why == WHY_SHELL_COMMAND
        self.why_counts[v.why] += 1
        if v.kind == FIX and self.mode == MODE_ON and can_fix and (not check_left or can_check_left or check_prompt):
            fix = self._fix(word, v.text, None, False, v.to_mode, "fix", b)
            if check_prompt:
                fix["check_prompt"] = True
            elif check_left:
                fix["check_left"] = True
            out.append(fix)
            if self.undo:
                self.window = (fix["id"], word, v.text, b, v.why != WHY_E_CERTAIN)
            return
        _push_send(out, b)
        if v.kind != KEEP and not check_left:
            out.append({"do": "note", "what": "suggest", "to_mode": v.to_mode})

    def _reload_keep(self) -> None:
        if self.keep_path is None:
            return
        try:
            st = self.keep_path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            if stamp != self._keep_stamp:
                self._file_keep = keep.load(self.keep_path)
                self._keep_stamp = stamp
        except FileNotFoundError:
            self._file_keep.clear()
            self._keep_stamp = None
        except (OSError, UnicodeError):
            pass  # Keep the previous entries and retry at the next word boundary.

    def _fix(self, expect, replace, fallback, undo, to_mode, what, then=FIX_THEN,
             learning=None) -> dict:
        fid = self.next_id
        self.next_id += 1
        self.pending[fid] = (what, to_mode, learning)
        while len(self.pending) > PENDING_MAX:
            self.pending.pop(next(iter(self.pending)))
        return {"do": "fix", "id": fid, "expect": expect, "replace": replace, "then": then,
                "fallback": fallback, "undo": undo, "to_mode": to_mode}


def _send(s: str) -> dict:
    return {"do": "send", "text": s}


def _push_send(out: List[dict], s: str) -> None:
    """이어진 `send` 를 하나로 합친다 — 한 덩어리로 온 입력이 한 덩어리로 나가게."""
    if out and out[-1]["do"] == "send":
        out[-1]["text"] += s
    else:
        out.append(_send(s))


# ---------------------------------------------------------------------------
# 파생 데이터 갱신 — `python -m pytmuxlib.ime.autoswitch --write-data`
# ---------------------------------------------------------------------------
def write_data(data_dir: str = DATA_DIR) -> List[str]:
    wrote = []
    for name, text in ((EN_BIGRAMS_FILE, build_bigram_text(data_dir)),
                       (KSX1001_FILE, ksx1001_text())):
        path = os.path.join(data_dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        wrote.append(path)
    return wrote


if __name__ == "__main__":  # pragma: no cover
    import sys
    if "--write-data" in sys.argv[1:]:
        for p in write_data():
            print("wrote", p)
    else:
        print("usage: python -m pytmuxlib.ime.autoswitch --write-data")

//! 한/영 자동 전환 M0 — 두벌식 판정 순수 함수(pytmux-866). UI·OS 무의존.
//!
//! 정본 `pytmuxlib/ime/autoswitch.py` 의 `to_hangul` · `to_qwerty` · `restore_qwerty` · `judge`
//! 와 같은 답을 낸다(답지 = `scripts/gen_ime_autoswitch.py` →
//! `proto/tests/fixtures/ime_autoswitch.json`, 대조 = `proto/tests/ime_autoswitch_conformance.rs`).
//! 이 단계는 **행동을 하나도 바꾸지 않는다** — 함수와 데이터뿐이고 답지로 묶인다.
//!
//! # 데이터는 한 벌
//!
//! 낱말·명령·채팅 자모·바이그램·KS X 1001 음절은 정본과 **같은 파일**
//! (`pytmuxlib/ime/data/*.txt`)을 `include_str!` 로 읽는다. 표가 둘이면 SSOT 가 아니다.
//! 바이그램 점수와 KS X 1001 표는 정본이 짓는 **파생 데이터**다(파이썬만 로그와 euc_kr 코덱을
//! 쓰고, 여기서는 정수와 글자만 읽는다 — 부동소수·코덱 차이로 두 클라가 갈릴 자리가 없다).
//!
//! # 자판은 데이터다
//!
//! [`Layout`] 하나가 자판 하나다(키↔자모 · 두 키 겹모음 · 두 키 겹받침 · 받침이 못 되는 자음).
//! 세벌식은 오토마타가 달라 지금은 두지 않는다 — 자리만 열어 둔다(시나리오 §14).

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

// ---------------------------------------------------------------------------
// 한글 유니코드 산술
// ---------------------------------------------------------------------------
const SYL_FIRST: u32 = 0xAC00;
const SYL_LAST: u32 = 0xD7A3;
const JAMO_FIRST: u32 = 0x3131;
const JAMO_LAST: u32 = 0x3163;
const CONS_LAST: u32 = 0x314E;

const CHO: [char; 19] = [
    'ㄱ', 'ㄲ', 'ㄴ', 'ㄷ', 'ㄸ', 'ㄹ', 'ㅁ', 'ㅂ', 'ㅃ', 'ㅅ', 'ㅆ', 'ㅇ', 'ㅈ', 'ㅉ', 'ㅊ', 'ㅋ', 'ㅌ',
    'ㅍ', 'ㅎ',
];
const JUNG: [char; 21] = [
    'ㅏ', 'ㅐ', 'ㅑ', 'ㅒ', 'ㅓ', 'ㅔ', 'ㅕ', 'ㅖ', 'ㅗ', 'ㅘ', 'ㅙ', 'ㅚ', 'ㅛ', 'ㅜ', 'ㅝ', 'ㅞ', 'ㅟ',
    'ㅠ', 'ㅡ', 'ㅢ', 'ㅣ',
];
/// 종성 27(0 번째 «없음»은 뺐다 — 인덱스는 +1).
const JONG: [char; 27] = [
    'ㄱ', 'ㄲ', 'ㄳ', 'ㄴ', 'ㄵ', 'ㄶ', 'ㄷ', 'ㄹ', 'ㄺ', 'ㄻ', 'ㄼ', 'ㄽ', 'ㄾ', 'ㄿ', 'ㅀ', 'ㅁ', 'ㅂ',
    'ㅄ', 'ㅅ', 'ㅆ', 'ㅇ', 'ㅈ', 'ㅊ', 'ㅋ', 'ㅌ', 'ㅍ', 'ㅎ',
];

pub fn is_syllable(c: char) -> bool {
    (SYL_FIRST..=SYL_LAST).contains(&(c as u32))
}

/// 현대 호환 자모(U+3131–U+3163) 한 글자 — 「낱자」.
pub fn is_jamo(c: char) -> bool {
    (JAMO_FIRST..=JAMO_LAST).contains(&(c as u32))
}

fn is_consonant(c: char) -> bool {
    (JAMO_FIRST..=CONS_LAST).contains(&(c as u32))
}

fn index_of(tab: &[char], c: char) -> Option<usize> {
    tab.iter().position(|&x| x == c)
}

fn compose(cho: char, jung: char, jong: Option<char>) -> char {
    let (Some(i), Some(m)) = (index_of(&CHO, cho), index_of(&JUNG, jung)) else {
        unreachable!("오토마타가 초성·중성 밖의 자모를 조립하려 했다")
    };
    let f = jong.and_then(|j| index_of(&JONG, j)).map_or(0, |x| x + 1);
    char::from_u32(SYL_FIRST + ((i * 21 + m) * 28 + f) as u32).expect("음절 범위")
}

/// 완성형 음절 → (초, 중, 종).
pub fn decompose(c: char) -> (char, char, Option<char>) {
    let s = (c as u32 - SYL_FIRST) as usize;
    let f = s % 28;
    (CHO[s / 588], JUNG[(s / 28) % 21], if f == 0 { None } else { Some(JONG[f - 1]) })
}

// ---------------------------------------------------------------------------
// 자판(데이터)
// ---------------------------------------------------------------------------

/// 한글 자판 하나(정본 `autoswitch.Layout`).
pub struct Layout {
    pub name: &'static str,
    /// (자모, 키) — 한 키로 나는 자모. 대문자 키는 Shift(쌍자음·ㅒㅖ).
    pub keys: &'static [(char, char)],
    /// (앞, 뒤, 겹모음)
    pub vowel_pairs: &'static [(char, char, char)],
    /// (앞, 뒤, 겹받침)
    pub final_pairs: &'static [(char, char, char)],
    /// 받침이 못 되는 자음.
    pub no_final: &'static [char],
}

/// 두벌식 표준(KS X 5002)의 자모 → 키. `keys::JAMO_QWERTY` 가 이 표를 그대로 쓴다(한 벌).
pub const DUBEOLSIK_KEYS: &[(char, char)] = &[
    ('ㅂ', 'q'), ('ㅈ', 'w'), ('ㄷ', 'e'), ('ㄱ', 'r'), ('ㅅ', 't'), ('ㅛ', 'y'), ('ㅕ', 'u'),
    ('ㅑ', 'i'), ('ㅐ', 'o'), ('ㅔ', 'p'), ('ㅁ', 'a'), ('ㄴ', 's'), ('ㅇ', 'd'), ('ㄹ', 'f'),
    ('ㅎ', 'g'), ('ㅗ', 'h'), ('ㅓ', 'j'), ('ㅏ', 'k'), ('ㅣ', 'l'), ('ㅋ', 'z'), ('ㅌ', 'x'),
    ('ㅊ', 'c'), ('ㅍ', 'v'), ('ㅠ', 'b'), ('ㅜ', 'n'), ('ㅡ', 'm'),
    ('ㅃ', 'Q'), ('ㅉ', 'W'), ('ㄸ', 'E'), ('ㄲ', 'R'), ('ㅆ', 'T'), ('ㅒ', 'O'), ('ㅖ', 'P'),
];

pub static DUBEOLSIK: Layout = Layout {
    name: "dubeolsik",
    keys: DUBEOLSIK_KEYS,
    vowel_pairs: &[
        ('ㅗ', 'ㅏ', 'ㅘ'), ('ㅗ', 'ㅐ', 'ㅙ'), ('ㅗ', 'ㅣ', 'ㅚ'), ('ㅜ', 'ㅓ', 'ㅝ'),
        ('ㅜ', 'ㅔ', 'ㅞ'), ('ㅜ', 'ㅣ', 'ㅟ'), ('ㅡ', 'ㅣ', 'ㅢ'),
    ],
    final_pairs: &[
        ('ㄱ', 'ㅅ', 'ㄳ'), ('ㄴ', 'ㅈ', 'ㄵ'), ('ㄴ', 'ㅎ', 'ㄶ'), ('ㄹ', 'ㄱ', 'ㄺ'),
        ('ㄹ', 'ㅁ', 'ㄻ'), ('ㄹ', 'ㅂ', 'ㄼ'), ('ㄹ', 'ㅅ', 'ㄽ'), ('ㄹ', 'ㅌ', 'ㄾ'),
        ('ㄹ', 'ㅍ', 'ㄿ'), ('ㄹ', 'ㅎ', 'ㅀ'), ('ㅂ', 'ㅅ', 'ㅄ'),
    ],
    no_final: &['ㄸ', 'ㅃ', 'ㅉ'],
};

impl Layout {
    /// 키 하나 → 자모. 표에 없는 대문자는 소문자와 같은 자모(§5.1).
    pub fn jamo_for_key(&self, key: char) -> Option<char> {
        let find = |k: char| self.keys.iter().find(|(_, x)| *x == k).map(|(j, _)| *j);
        find(key).or_else(|| if key.is_ascii_uppercase() { find(key.to_ascii_lowercase()) } else { None })
    }

    pub fn key_for_jamo(&self, jamo: char) -> Option<char> {
        self.keys.iter().find(|(j, _)| *j == jamo).map(|(_, k)| *k)
    }

    /// Shift 로만 나는 키인가(두벌식의 `QWERTOP`).
    pub fn is_shift_key(&self, c: char) -> bool {
        c.is_ascii_uppercase() && self.keys.iter().any(|(_, k)| *k == c)
    }

    fn vowel_join(&self, a: char, b: char) -> Option<char> {
        self.vowel_pairs.iter().find(|(x, y, _)| *x == a && *y == b).map(|t| t.2)
    }

    fn final_join(&self, a: char, b: char) -> Option<char> {
        self.final_pairs.iter().find(|(x, y, _)| *x == a && *y == b).map(|t| t.2)
    }

    /// 겹자모 → 두 낱자.
    fn split(&self, c: char) -> Option<(char, char)> {
        self.vowel_pairs.iter().chain(self.final_pairs).find(|t| t.2 == c).map(|t| (t.0, t.1))
    }
}

// ---------------------------------------------------------------------------
// 정방향 — 키 열 → 한글(두벌식 오토마타)
// ---------------------------------------------------------------------------

/// 키 열을 자판대로 조립한다(정본 `to_hangul` 과 같은 규칙 — 그쪽 독스트링 참조).
pub fn to_hangul(keys: &str, layout: &Layout) -> String {
    let mut out = String::with_capacity(keys.len() * 3);
    let (mut cho, mut jung, mut jong): (Option<char>, Option<char>, Option<char>) = (None, None, None);

    fn flush(out: &mut String, cho: &mut Option<char>, jung: &mut Option<char>, jong: &mut Option<char>) {
        match (*cho, *jung) {
            (Some(c), Some(v)) => out.push(compose(c, v, *jong)),
            (Some(c), None) => out.push(c),
            (None, Some(v)) => out.push(v),
            (None, None) => {}
        }
        *cho = None;
        *jung = None;
        *jong = None;
    }

    for key in keys.chars() {
        let Some(j) = layout.jamo_for_key(key) else {
            flush(&mut out, &mut cho, &mut jung, &mut jong);
            out.push(key);
            continue;
        };
        if is_consonant(j) {
            if cho.is_some() && jung.is_some() && jong.is_none() {
                if layout.no_final.contains(&j) || !JONG.contains(&j) {
                    flush(&mut out, &mut cho, &mut jung, &mut jong);
                    cho = Some(j);
                } else {
                    jong = Some(j);
                }
            } else if let Some(f) = jong {
                if let Some(both) = layout.final_join(f, j) {
                    jong = Some(both);
                } else {
                    flush(&mut out, &mut cho, &mut jung, &mut jong);
                    cho = Some(j);
                }
            } else {
                flush(&mut out, &mut cho, &mut jung, &mut jong);
                cho = Some(j);
            }
        } else if let Some(f) = jong {
            // 도깨비불 — 겹받침이면 뒤 낱자만 옮긴다.
            let carry = match layout.split(f) {
                Some((keep, moved)) => {
                    jong = Some(keep);
                    moved
                }
                None => {
                    jong = None;
                    f
                }
            };
            flush(&mut out, &mut cho, &mut jung, &mut jong);
            cho = Some(carry);
            jung = Some(j);
        } else if let Some(v) = jung {
            if let Some(both) = layout.vowel_join(v, j) {
                jung = Some(both);
            } else {
                flush(&mut out, &mut cho, &mut jung, &mut jong);
                jung = Some(j);
            }
        } else {
            jung = Some(j);
        }
    }
    flush(&mut out, &mut cho, &mut jung, &mut jong);
    out
}

// ---------------------------------------------------------------------------
// 역방향 — 한글 → 키 열
// ---------------------------------------------------------------------------

fn jamo_keys(j: char, layout: &Layout, out: &mut String) -> bool {
    if let Some(k) = layout.key_for_jamo(j) {
        out.push(k);
        return true;
    }
    match layout.split(j) {
        Some((a, b)) => match (layout.key_for_jamo(a), layout.key_for_jamo(b)) {
            (Some(x), Some(y)) => {
                out.push(x);
                out.push(y);
                true
            }
            _ => false,
        },
        None => false,
    }
}

/// 한글 한 글자(완성형 음절 · 현대 호환 자모) → 키. 한글이 아니면 false(출력은 안 건드린다).
fn hangul_keys(c: char, layout: &Layout, out: &mut String) -> bool {
    if is_syllable(c) {
        let (i, m, f) = decompose(c);
        jamo_keys(i, layout, out);
        jamo_keys(m, layout, out);
        if let Some(f) = f {
            jamo_keys(f, layout, out);
        }
        true
    } else if is_jamo(c) {
        let mark = out.len();
        if jamo_keys(c, layout, out) {
            true
        } else {
            out.truncate(mark);
            false
        }
    } else {
        false
    }
}

/// 한글을 그 글을 낸 키 열로 되돌린다. 한글이 아닌 글자가 **하나라도** 섞이면 `None`.
pub fn to_qwerty(text: &str, layout: &Layout) -> Option<String> {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if !hangul_keys(c, layout, &mut out) {
            return None;
        }
    }
    Some(out)
}

/// `to_qwerty` 의 관대판 — 한글만 키로 되돌리고 나머지는 그대로(pytmux-176 의 명령 팔레트·명령줄
/// 한영 오타 복원. `screens::hangul_to_qwerty` 가 이것을 쓴다).
pub fn restore_qwerty(text: &str, layout: &Layout) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if !hangul_keys(c, layout, &mut out) {
            out.push(c);
        }
    }
    out
}

// ---------------------------------------------------------------------------
// 데이터
// ---------------------------------------------------------------------------
const EN_WORDS: &str = include_str!("../../../../pytmuxlib/ime/data/en_words.txt");
const COMMANDS: &str = include_str!("../../../../pytmuxlib/ime/data/commands.txt");
const CHAT_JAMO: &str = include_str!("../../../../pytmuxlib/ime/data/chat_jamo.txt");
const EN_BIGRAMS: &str = include_str!("../../../../pytmuxlib/ime/data/en_bigrams.txt");
const KO_SYLLABLES: &str = include_str!("../../../../pytmuxlib/ime/data/ko_syllables.txt");
const KO_BIGRAMS: &str = include_str!("../../../../pytmuxlib/ime/data/ko_bigrams.txt");
const KSX1001: &str = include_str!("../../../../pytmuxlib/ime/data/ksx1001_hangul.txt");

/// `#` 부터 줄 끝을 지우고 빈 줄을 버린 줄들(정본 `read_lines` · CRLF 도 된다).
fn read_lines(text: &str) -> impl Iterator<Item = &str> {
    text.lines()
        .map(|l| l.split('#').next().unwrap_or("").trim())
        .filter(|l| !l.is_empty())
}

/// 목록 파일 — 항목은 공백(줄바꿈 포함)으로 가른다(정본 `read_entries`).
fn read_entries(text: &str) -> impl Iterator<Item = &str> {
    read_lines(text).flat_map(str::split_whitespace)
}

/// 바이그램 표(정본 `Bigrams`).
pub struct Bigrams {
    pub theta: i64,
    pub unseen_max: u32,
    table: HashMap<(char, char), (i64, bool)>,
}

impl Bigrams {
    pub fn parse(text: &str) -> Result<Bigrams, String> {
        let (mut theta, mut unseen_max, mut cols) = (None, None, None::<Vec<char>>);
        let mut table = HashMap::new();
        for line in read_lines(text) {
            let (head, rest) = line.split_once(' ').unwrap_or((line, ""));
            match head {
                "theta" => theta = Some(rest.trim().parse::<i64>().map_err(|e| e.to_string())?),
                "unseen_max" => unseen_max = Some(rest.trim().parse::<u32>().map_err(|e| e.to_string())?),
                "cols" => cols = Some(rest.trim().chars().collect()),
                _ => {
                    let cols = cols.as_ref().ok_or("en_bigrams: cols 줄보다 행이 먼저 왔다")?;
                    let vals: Vec<&str> = rest.split_whitespace().collect();
                    let mut hc = head.chars();
                    let (Some(a), None) = (hc.next(), hc.next()) else {
                        return Err(format!("en_bigrams: 행 머리가 한 글자가 아니다: {head}"));
                    };
                    if vals.len() != cols.len() {
                        return Err(format!("en_bigrams: 행 {a} 의 칸 수가 틀렸다"));
                    }
                    for (b, v) in cols.iter().zip(vals) {
                        let seen = !v.ends_with('*');
                        let n = v.trim_end_matches('*').parse::<i64>().map_err(|e| e.to_string())?;
                        table.insert((a, *b), (n, seen));
                    }
                }
            }
        }
        Ok(Bigrams {
            theta: theta.ok_or("en_bigrams: theta 줄이 없다")?,
            unseen_max: unseen_max.ok_or("en_bigrams: unseen_max 줄이 없다")?,
            table,
        })
    }
}

/// 판정 사전(정본 `Lexicon`).
pub struct Lexicon {
    en_words: HashSet<String>,
    commands: HashSet<String>,
    slash_commands: HashSet<String>,
    prompt_commands: HashSet<String>,
    chat_exact: HashSet<String>,
    chat_runs: HashSet<char>,
    pub bigrams: Bigrams,
    common: HashSet<char>,
    ko_syllables: HashSet<char>,
    ko_bigrams: HashSet<(char, char)>,
}

impl Lexicon {
    /// 데이터 파일 다섯의 **내용**으로 짓는다(파일을 읽는 것은 호출자 — 내장은 [`Lexicon::builtin`]).
    pub fn parse(en_words: &str, commands: &str, chat_jamo: &str, en_bigrams: &str, ksx1001: &str) -> Result<Lexicon, String> {
        let lower = |t: &str| read_entries(t).map(str::to_lowercase).collect::<HashSet<_>>();
        let (mut chat_exact, mut chat_runs) = (HashSet::new(), HashSet::new());
        for e in read_entries(chat_jamo) {
            let cs: Vec<char> = e.chars().collect();
            if cs.len() == 2 && cs[1] == '+' {
                chat_runs.insert(cs[0]);
            } else {
                chat_exact.insert(e.to_string());
            }
        }
        Ok(Lexicon {
            en_words: lower(en_words),
            commands: lower(commands),
            prompt_commands: commands.lines()
                .filter(|line| line.trim_end().ends_with("# shell-prompt"))
                .flat_map(read_entries)
                .map(str::to_lowercase)
                .collect(),
            slash_commands: lower(include_str!("../../../../pytmuxlib/ime/data/slash_commands.txt")),
            chat_exact,
            chat_runs,
            bigrams: Bigrams::parse(en_bigrams)?,
            common: read_lines(ksx1001).flat_map(str::chars).filter(|c| is_syllable(*c)).collect(),
            ko_syllables: read_entries(KO_SYLLABLES).flat_map(str::chars).collect(),
            ko_bigrams: read_entries(KO_BIGRAMS)
                .filter_map(|pair| {
                    let mut chars = pair.chars();
                    Some((chars.next()?, chars.next()?))
                })
                .collect(),
        })
    }

    /// 내장 사전(`pytmuxlib/ime/data/` — 처음 부를 때 한 번 짓는다).
    pub fn builtin() -> &'static Lexicon {
        static LEX: OnceLock<Lexicon> = OnceLock::new();
        LEX.get_or_init(|| {
            Lexicon::parse(EN_WORDS, COMMANDS, CHAT_JAMO, EN_BIGRAMS, KSX1001).expect("내장 한/영 자동 전환 데이터")
        })
    }

    /// KS X 1001 음절 — 답지의 계산값과 대조하려고 연다.
    pub fn common_syllables(&self) -> &HashSet<char> {
        &self.common
    }

    pub fn e_certain(&self, w: &str) -> bool {
        let lw = w.to_lowercase();
        self.en_words.contains(&lw) || self.commands.contains(&lw)
    }

    /// (점수 합, 못 본 바이그램 수) — 시작·끝 표지 포함, 소문자로.
    /// 「못 본」은 표의 `*` 칸이다 — 정본이 표를 지을 때 `seen_min` 규칙(원천에서 그 바이그램의 출현
    /// 수가 모자라면 못 본 것)으로 찍으므로 여기는 규칙을 다시 세우지 않고 표만 읽는다(pytmux-864).
    pub fn bigram_score(&self, w: &str) -> (i64, u32) {
        let seq: Vec<char> = std::iter::once('^')
            .chain(w.chars().map(|c| c.to_ascii_lowercase()))
            .chain(std::iter::once('$'))
            .collect();
        let (mut total, mut unseen) = (0i64, 0u32);
        for p in seq.windows(2) {
            let (score, seen) = self.bigrams.table.get(&(p[0], p[1])).copied().unwrap_or((0, true));
            total += score;
            unseen += u32::from(!seen);
        }
        (total, unseen)
    }

    /// 영어로 그럴듯한가(정본 `e_plausible`).
    pub fn e_plausible(&self, w: &str) -> bool {
        if !letters_only(w) || w.chars().skip(1).any(|c| c.is_ascii_uppercase()) {
            return false;
        }
        let (total, unseen) = self.bigram_score(w);
        unseen <= self.bigrams.unseen_max && total >= self.bigrams.theta * (w.chars().count() as i64 + 1)
    }

    fn k_common(&self, h: &str) -> bool {
        h.chars().all(|c| self.common.contains(&c))
    }

    fn k_plausible(&self, word: &str) -> bool {
        let mut chars = word.chars();
        let Some(first) = chars.next() else { return false };
        if chars.as_str().is_empty() {
            return self.ko_syllables.contains(&first);
        }
        std::iter::once(first).chain(chars.clone()).zip(chars)
            .all(|pair| self.ko_bigrams.contains(&pair))
    }

    fn is_chat_jamo(&self, w: &str) -> bool {
        if self.chat_exact.contains(w) {
            return true;
        }
        let mut cs = w.chars();
        match cs.next() {
            Some(first) => cs.all(|c| c == first) && self.chat_runs.contains(&first),
            None => false,
        }
    }
}

fn letters_only(w: &str) -> bool {
    !w.is_empty() && w.chars().all(|c| c.is_ascii_alphabetic())
}

fn k_valid(h: &str) -> bool {
    !h.is_empty() && h.chars().all(is_syllable)
}

// ---------------------------------------------------------------------------
// 판정
// ---------------------------------------------------------------------------

/// 길이 상한(자) — 넘으면 유지.
pub const MAX_WORD: usize = 64;
/// 두 자판에서 같은 키 — 떼고 판정한 뒤 다시 붙인다.
pub const TRAIL_PUNCT: &[char] = &['.', ',', '?', '!'];
const LEAD_PUNCT: &str = ",?!\"'“‘([{〈《「『";
const END_PUNCT: &str = ".,?!\"'”’)]}〉》」』";

fn word_parts(word: &str) -> (&str, &str, &str) {
    let unprefixed = word.trim_start_matches(|c| LEAD_PUNCT.contains(c));
    let core = unprefixed.trim_end_matches(|c| END_PUNCT.contains(c));
    (&word[..word.len() - unprefixed.len()], core, &unprefixed[core.len()..])
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Keep,
    Suggest,
    Fix,
}

impl Kind {
    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Keep => "keep",
            Kind::Suggest => "suggest",
            Kind::Fix => "fix",
        }
    }
}

/// `why` 토막(정본 `WHY_*` — 답지에 함께 고정한다).
pub mod why {
    pub const EMPTY: &str = "empty";
    pub const TOO_LONG: &str = "too-long";
    pub const NOT_WORD: &str = "not-word";
    pub const MIXED: &str = "mixed-script";
    pub const UPPER: &str = "upper";
    pub const USER: &str = "user-keep";
    pub const E_CERTAIN: &str = "e-certain";
    pub const K_INVALID: &str = "k-invalid";
    pub const ONE_SYL: &str = "one-syllable";
    pub const K_RARE: &str = "k-rare";
    pub const E_IMPLAUSIBLE: &str = "e-implausible";
    pub const E_PLAUSIBLE: &str = "e-plausible";
    pub const CHAT: &str = "chat-jamo";
    pub const K_VALID: &str = "k-valid";
    pub const K_AMBIGUOUS: &str = "k-ambiguous";
    pub const STRAY: &str = "stray-jamo";
    pub const E_UNCERTAIN: &str = "e-uncertain";
    pub const SLASH_COMMAND: &str = "slash-command";
    pub const SHELL_COMMAND: &str = "shell-command";
    pub const ALL: &[&str] = &[
        EMPTY, TOO_LONG, NOT_WORD, MIXED, UPPER, USER, E_CERTAIN, K_INVALID, ONE_SYL, K_RARE, E_IMPLAUSIBLE,
        E_PLAUSIBLE, CHAT, K_VALID, K_AMBIGUOUS, STRAY, E_UNCERTAIN, SLASH_COMMAND, SHELL_COMMAND,
    ];
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Verdict {
    pub kind: Kind,
    /// keep 이면 받은 낱말 그대로, 아니면 후보(+ 꼬리 문장부호).
    pub text: String,
    /// "ko" | "en" — keep 이면 None.
    pub to_mode: Option<&'static str>,
    pub why: &'static str,
}

fn keep(word: &str, why: &'static str) -> Verdict {
    Verdict { kind: Kind::Keep, text: word.to_string(), to_mode: None, why }
}

/// 낱말 하나를 내장 사전 · 두벌식으로 판정한다(정본 `judge`).
pub fn judge(word: &str, user_keep: &[&str]) -> Verdict {
    judge_with(word, user_keep, Lexicon::builtin(), &DUBEOLSIK)
}

/// 위에서 아래로 첫 줄이 이긴다 — 「유지」 줄이 전부 앞에 있다(틀린 교정 한 번은 놓친 교정 열
/// 번보다 나쁘다).
pub fn judge_with(word: &str, user_keep: &[&str], lex: &Lexicon, layout: &Layout) -> Verdict {
    judge_in_context(word, user_keep, lex, layout, false)
}

fn judge_in_context(word: &str, user_keep: &[&str], lex: &Lexicon, layout: &Layout, at_prompt: bool) -> Verdict {
    if word.is_empty() {
        return keep(word, why::EMPTY);
    }
    if word.chars().count() > MAX_WORD {
        return keep(word, why::TOO_LONG);
    }
    if let Some(rest) = word.strip_prefix('/') {
        let core = rest.trim_end_matches(|c| END_PUNCT.contains(c));
        if !core.is_empty() && core.chars().all(|c| is_syllable(c) || is_jamo(c)) {
            if user_keep.contains(&core) || user_keep.contains(&&word[..1 + core.len()]) {
                return keep(word, why::USER);
            }
            let e = restore_qwerty(core, layout);
            if lex.e_certain(&e) || lex.slash_commands.contains(&e.to_lowercase()) {
                let tail = &rest[core.len()..];
                return Verdict { kind: Kind::Fix, text: format!("/{e}{tail}"), to_mode: Some("en"), why: why::SLASH_COMMAND };
            }
        }
        return keep(word, why::NOT_WORD);
    }
    if at_prompt && word.chars().count() == 1 && word.starts_with(is_syllable) {
        if user_keep.contains(&word) {
            return keep(word, why::USER);
        }
        // 전체 명령 목록을 쓰면 «그»(rm)·«해»(go)·«여»(du) 같은 흔한 말까지 바뀐다.
        let e = restore_qwerty(word, layout);
        if lex.prompt_commands.contains(&e.to_lowercase()) {
            return Verdict { kind: Kind::Fix, text: e, to_mode: Some("en"), why: why::SHELL_COMMAND };
        }
    }
    let parts @ (_, core, _) = word_parts(word);
    if core.is_empty() {
        return keep(word, why::NOT_WORD);
    }
    let is_ascii_letter = |c: char| c.is_ascii_alphabetic();
    let is_hangul = |c: char| is_syllable(c) || is_jamo(c);
    if core.chars().all(is_ascii_letter) {
        return judge_ascii(word, parts, user_keep, lex, layout);
    }
    if core.chars().all(is_hangul) {
        return judge_hangul(word, parts, user_keep, lex, layout);
    }
    let letters = core.chars().all(|c| is_ascii_letter(c) || is_hangul(c));
    keep(word, if letters { why::MIXED } else { why::NOT_WORD })
}

/// (가) 영문 모드로 친 한국어인가.
fn judge_ascii(word: &str, parts: (&str, &str, &str), user_keep: &[&str], lex: &Lexicon, layout: &Layout) -> Verdict {
    let (head, w, tail) = parts;
    if w.chars().any(|c| c.is_ascii_uppercase() && !layout.is_shift_key(c)) {
        return keep(word, why::UPPER);
    }
    let lw = w.to_lowercase();
    if user_keep.iter().any(|u| u.to_lowercase() == lw) {
        return keep(word, why::USER);
    }
    if lex.e_certain(w) {
        return keep(word, why::E_CERTAIN);
    }
    let h = to_hangul(w, layout);
    if !k_valid(&h) {
        return keep(word, why::K_INVALID);
    }
    if h.chars().count() == 1 && !lex.k_plausible(&h) {
        return keep(word, why::ONE_SYL);
    }
    if !lex.k_common(&h) {
        return keep(word, why::K_RARE);
    }
    let text = format!("{head}{h}{tail}");
    if !lex.e_plausible(w) {
        return Verdict { kind: Kind::Fix, text, to_mode: Some("ko"), why: why::E_IMPLAUSIBLE };
    }
    Verdict { kind: Kind::Suggest, text, to_mode: Some("ko"), why: why::E_PLAUSIBLE }
}

/// (나) 한글 모드로 친 영어인가.
fn judge_hangul(word: &str, parts: (&str, &str, &str), user_keep: &[&str], lex: &Lexicon, layout: &Layout) -> Verdict {
    let (head, w, tail) = parts;
    if lex.is_chat_jamo(w) {
        return keep(word, why::CHAT);
    }
    if user_keep.contains(&w) {
        return keep(word, why::USER);
    }
    // w 는 한글뿐이라 to_qwerty 와 같다(실패가 없다).
    let e = restore_qwerty(w, layout);
    let common = k_valid(w) && lex.k_common(w);
    // Added Windows aliases need prompt context for a single Hangul syllable.
    let lower = e.to_lowercase();
    let certain = lex.en_words.contains(&lower)
        || (lex.commands.contains(&lower) && (w.chars().count() != 1 || !lex.prompt_commands.contains(&lower)));
    if common {
        if certain && !lex.k_plausible(w) {
            return Verdict {
                kind: Kind::Suggest,
                text: format!("{head}{e}{tail}"),
                to_mode: Some("en"),
                why: why::K_AMBIGUOUS,
            };
        }
        return keep(word, why::K_VALID);
    }
    let text = format!("{head}{e}{tail}");
    if certain {
        return Verdict { kind: Kind::Fix, text, to_mode: Some("en"), why: why::E_CERTAIN };
    }
    if !k_valid(w) && e.chars().count() >= 4 && lex.e_plausible(&e) {
        return Verdict { kind: Kind::Fix, text, to_mode: Some("en"), why: why::STRAY };
    }
    Verdict { kind: Kind::Suggest, text, to_mode: Some("en"), why: why::E_UNCERTAIN }
}

// ---------------------------------------------------------------------------
// M1·M2 — 낱말 버퍼 · 되돌리기 상태 기계(pytmux-868 · 869)
// ---------------------------------------------------------------------------
#[path = "ime_autoswitch_keep.rs"]
mod keep_file;
#[path = "ime_autoswitch_tracker.rs"]
mod tracker;
pub use tracker::{
    ACTION_FIX, CAP_CHECK_LEFT, CAP_CHECK_PROMPT, Action, FEEDBACK_LABELS, FIX_THEN, FIX_WAIT_MS, Fix, KeyEvent, Mode, PENDING_MAX, Tracker,
    classify_key, feedback_label, is_boundary, is_control,
};

#[cfg(test)]
#[path = "ime_autoswitch_tests.rs"]
mod tests;

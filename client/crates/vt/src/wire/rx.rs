//! 검색용 정규식 엔진. 파이썬 `re.compile(식, re.IGNORECASE)` 의 `finditer` 와 같은 자리를 찾는다.
//!
//! 되짚기지만 (명령, 위치) 를 한 번씩만 밟는다 — 한 번 찾는 값이 `명령 수 × 글자 수` 를 못 넘어서
//! `(a+)+$` 같은 식도 폭발하지 않는다. 캡처를 안 재므로(검색은 구간만 쓴다) 그렇게 기억해도 답이 같다.
//!
//! 오류 글과 자리는 `re._parser` 의 것이다. 파이썬은 받지만 여기 없는 문법은 틀린 답 대신
//! [`SearchError::RegexUnsupported`] 를 낸다.
//!
//! 의도한 차이:
//! - 되풀이를 펼친 명령이 [`PROG_MAX`] 를 넘으면 `too complex` 다(파이썬은 받는다).
//! - 글자 분류는 파이썬 3.12(유니코드 15.0)의 표에 맞췄다. 그 뒤에 생긴 글자는 Rust 표를 따른다.

use std::collections::HashMap;

use super::search::SearchError;

/// 프로그램 길이 상한. 행 하나를 훑는 값이 이것 × 열 수로 묶인다.
const PROG_MAX: usize = 4096;
/// 파이썬 `MAXREPEAT`.
const MAXREPEAT: u64 = u32::MAX as u64;

/// 글자 하나짜리 소문자.
fn lower(c: char) -> char {
    c.to_lowercase().next().unwrap_or(c)
}

/// 대소문자를 접은 글자. 파이썬처럼 글자 하나는 글자 하나로만 접고, 소문자끼리 같은 것으로 치는
/// 묶음(`re._casefix`)은 대표 하나로 모은다.
pub(super) fn fold(c: char) -> char {
    if c.is_ascii() {
        return c.to_ascii_lowercase();
    }
    // 한중일 글자에는 대소문자가 없다 — 표를 안 뒤진다.
    if ('\u{2e80}'..'\u{a640}').contains(&c) || ('\u{ac00}'..'\u{d7a4}').contains(&c) {
        return c;
    }
    let l = lower(c);
    match l {
        'ı' => 'i',
        'ſ' => 's',
        '\u{b5}' => '\u{3bc}',
        '\u{345}' | '\u{1fbe}' => '\u{3b9}',
        '\u{1fd3}' => '\u{390}',
        '\u{1fe3}' => '\u{3b0}',
        'ϐ' => 'β',
        'ϵ' => 'ε',
        'ϑ' => 'θ',
        'ϰ' => 'κ',
        'ϖ' => 'π',
        'ϱ' => 'ρ',
        'ς' => 'σ',
        'ϕ' => 'φ',
        '\u{1c80}' => 'в',
        '\u{1c81}' => 'д',
        '\u{1c82}' => 'о',
        '\u{1c83}' => 'с',
        '\u{1c84}' | '\u{1c85}' => 'т',
        '\u{1c86}' => 'ъ',
        '\u{1c87}' => '\u{463}',
        '\u{1c88}' => '\u{a64b}',
        '\u{1e9b}' => '\u{1e61}',
        '\u{fb05}' => '\u{fb06}',
        _ => l,
    }
}

/// 파이썬 `str.isalnum` 이 아닌 결합 기호·동그라미 글자. Rust `is_alphanumeric` 은 그 일부를 글자로
/// 친다. 사이에 글자가 없는 구간끼리는 붙여 적었다.
#[rustfmt::skip]
const NOT_WORD: &[(u32, u32)] = &[
    (0x300, 0x36f), (0x483, 0x489), (0x591, 0x5c7), (0x610, 0x61a), (0x64b, 0x65f), (0x670, 0x670),
    (0x6d6, 0x6e4), (0x6e7, 0x6ed), (0x711, 0x711), (0x730, 0x74a), (0x7a6, 0x7b0), (0x7eb, 0x7f3),
    (0x7fd, 0x7fd), (0x816, 0x819), (0x81b, 0x823), (0x825, 0x827), (0x829, 0x82d), (0x859, 0x85b),
    (0x898, 0x89f), (0x8ca, 0x903), (0x93a, 0x93c), (0x93e, 0x94f), (0x951, 0x957), (0x962, 0x963),
    (0x981, 0x983), (0x9bc, 0x9bc), (0x9be, 0x9cd), (0x9d7, 0x9d7), (0x9e2, 0x9e3), (0x9fe, 0xa03),
    (0xa3c, 0xa51), (0xa70, 0xa71), (0xa75, 0xa83), (0xabc, 0xabc), (0xabe, 0xacd), (0xae2, 0xae3),
    (0xafa, 0xb03), (0xb3c, 0xb3c), (0xb3e, 0xb57), (0xb62, 0xb63), (0xb82, 0xb82), (0xbbe, 0xbcd),
    (0xbd7, 0xbd7), (0xc00, 0xc04), (0xc3c, 0xc3c), (0xc3e, 0xc56), (0xc62, 0xc63), (0xc81, 0xc83),
    (0xcbc, 0xcbc), (0xcbe, 0xcd6), (0xce2, 0xce3), (0xcf3, 0xd03), (0xd3b, 0xd3c), (0xd3e, 0xd4d),
    (0xd57, 0xd57), (0xd62, 0xd63), (0xd81, 0xd83), (0xdca, 0xddf), (0xdf2, 0xdf3), (0xe31, 0xe31),
    (0xe34, 0xe3a), (0xe47, 0xe4e), (0xeb1, 0xeb1), (0xeb4, 0xebc), (0xec8, 0xece), (0xf18, 0xf19),
    (0xf35, 0xf3f), (0xf71, 0xf87), (0xf8d, 0xfc6), (0x102b, 0x103e), (0x1056, 0x1059), (0x105e, 0x1060),
    (0x1062, 0x1064), (0x1067, 0x106d), (0x1071, 0x1074), (0x1082, 0x108d), (0x108f, 0x108f),
    (0x109a, 0x109d), (0x135d, 0x135f), (0x1712, 0x1715), (0x1732, 0x1734), (0x1752, 0x1753),
    (0x1772, 0x1773), (0x17b4, 0x17d3), (0x17dd, 0x17dd), (0x180b, 0x180f), (0x1885, 0x1886),
    (0x18a9, 0x18a9), (0x1920, 0x193b), (0x1a17, 0x1a1b), (0x1a55, 0x1a7f), (0x1ab0, 0x1b04),
    (0x1b34, 0x1b44), (0x1b6b, 0x1b82), (0x1ba1, 0x1bad), (0x1be6, 0x1bf3), (0x1c24, 0x1c37),
    (0x1cd0, 0x1ce8), (0x1ced, 0x1ced), (0x1cf4, 0x1cf4), (0x1cf7, 0x1cf9), (0x1dc0, 0x1dff),
    (0x20d0, 0x20f0), (0x24b6, 0x24e9), (0x2cef, 0x2cf1), (0x2d7f, 0x2d7f), (0x2de0, 0x2dff),
    (0x302a, 0x302f), (0x3099, 0x309a), (0xa66f, 0xa67d), (0xa69e, 0xa69f), (0xa6f0, 0xa6f1),
    (0xa802, 0xa802), (0xa806, 0xa806), (0xa80b, 0xa80b), (0xa823, 0xa82c), (0xa880, 0xa881),
    (0xa8b4, 0xa8c5), (0xa8e0, 0xa8f1), (0xa8ff, 0xa8ff), (0xa926, 0xa92d), (0xa947, 0xa953),
    (0xa980, 0xa983), (0xa9b3, 0xa9c0), (0xa9e5, 0xa9e5), (0xaa29, 0xaa36), (0xaa43, 0xaa43),
    (0xaa4c, 0xaa4d), (0xaa7b, 0xaa7d), (0xaab0, 0xaab0), (0xaab2, 0xaab4), (0xaab7, 0xaab8),
    (0xaabe, 0xaabf), (0xaac1, 0xaac1), (0xaaeb, 0xaaef), (0xaaf5, 0xaaf6), (0xabe3, 0xabed),
    (0xfb1e, 0xfb1e), (0xfe00, 0xfe2f), (0x101fd, 0x101fd), (0x102e0, 0x102e0), (0x10376, 0x1037a),
    (0x10a01, 0x10a0f), (0x10a38, 0x10a3f), (0x10ae5, 0x10ae6), (0x10d24, 0x10d27), (0x10eab, 0x10eac),
    (0x10efd, 0x10eff), (0x10f46, 0x10f50), (0x10f82, 0x10f85), (0x11000, 0x11002), (0x11038, 0x11046),
    (0x11070, 0x11070), (0x11073, 0x11074), (0x1107f, 0x11082), (0x110b0, 0x110c2), (0x11100, 0x11102),
    (0x11127, 0x11134), (0x11145, 0x11146), (0x11173, 0x11173), (0x11180, 0x11182), (0x111b3, 0x111c0),
    (0x111c9, 0x111cf), (0x1122c, 0x1123e), (0x11241, 0x11241), (0x112df, 0x112ea), (0x11300, 0x11303),
    (0x1133b, 0x1133c), (0x1133e, 0x1134d), (0x11357, 0x11357), (0x11362, 0x11374), (0x11435, 0x11446),
    (0x1145e, 0x1145e), (0x114b0, 0x114c3), (0x115af, 0x115c0), (0x115dc, 0x115dd), (0x11630, 0x11640),
    (0x116ab, 0x116b7), (0x1171d, 0x1172b), (0x1182c, 0x1183a), (0x11930, 0x1193e), (0x11940, 0x11940),
    (0x11942, 0x11943), (0x119d1, 0x119e0), (0x119e4, 0x119e4), (0x11a01, 0x11a0a), (0x11a33, 0x11a39),
    (0x11a3b, 0x11a47), (0x11a51, 0x11a5b), (0x11a8a, 0x11a99), (0x11c2f, 0x11c3f), (0x11c92, 0x11cb6),
    (0x11d31, 0x11d45), (0x11d47, 0x11d47), (0x11d8a, 0x11d97), (0x11ef3, 0x11f01), (0x11f03, 0x11f03),
    (0x11f34, 0x11f42), (0x13440, 0x13440), (0x13447, 0x13455), (0x16af0, 0x16af4), (0x16b30, 0x16b36),
    (0x16f4f, 0x16f4f), (0x16f51, 0x16f92), (0x16fe4, 0x16ff1), (0x1bc9d, 0x1d244), (0x1da00, 0x1daaf),
    (0x1e000, 0x1e02a), (0x1e08f, 0x1e08f), (0x1e130, 0x1e136), (0x1e2ae, 0x1e2ae), (0x1e2ec, 0x1e2ef),
    (0x1e4ec, 0x1e4ef), (0x1e8d0, 0x1e8d6), (0x1e944, 0x1e94a), (0x1f130, 0x1f189), (0xe0100, 0xe01ef),
];

/// 십진 숫자(Nd)의 0 들. 어느 문자 체계든 0..9 가 잇따라 있다.
#[rustfmt::skip]
const DIGIT_ZEROS: &[u32] = &[
    0x30, 0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6, 0xe50,
    0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90, 0x1b50, 0x1bb0, 0x1c40,
    0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10, 0x104a0, 0x10d30, 0x11066,
    0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650, 0x116c0, 0x11730, 0x118e0, 0x11950,
    0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60, 0x16ac0, 0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec,
    0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e950, 0x1fbf0,
];

fn is_word(c: char) -> bool {
    if c.is_ascii() {
        return c == '_' || c.is_ascii_alphanumeric();
    }
    c.is_alphanumeric() && {
        let n = c as u32;
        let i = NOT_WORD.partition_point(|r| r.1 < n);
        NOT_WORD.get(i).is_none_or(|r| n < r.0)
    }
}

fn is_digit(c: char) -> bool {
    let n = c as u32;
    let i = DIGIT_ZEROS.partition_point(|&z| z <= n);
    i.checked_sub(1).and_then(|i| DIGIT_ZEROS.get(i)).is_some_and(|z| n - z < 10)
}

fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

// ── 명령 ────────────────────────────────────────────────────────────────────

/// 글자 묶음의 한 조각. 참/거짓은 `\d` 와 `\D` 의 갈래다. 서로게이트도 적을 수 있어(`\ud800`) 수로 든다.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Item {
    Range(u32, u32),
    Digit(bool),
    Space(bool),
    Word(bool),
}

#[derive(Clone, PartialEq, Eq, Debug)]
struct Set {
    neg: bool,
    /// 아스키 글자의 답(뒤집기까지 끝난 것).
    ascii: u128,
    items: Vec<Item>,
}

impl Set {
    fn new(neg: bool, items: Vec<Item>) -> Set {
        let mut s = Set { neg, ascii: 0, items };
        s.ascii = (0u8..128).filter(|&b| s.slow(b as char)).fold(0, |m, b| m | 1 << b);
        s
    }

    fn slow(&self, c: char) -> bool {
        // 범위는 접은 글자로, 분류는 소문자로 묻는다 — 둘이 갈리는 글자가 있다(U+0345 는 ι 로 접히지만 글자가 아니다).
        let (f, c) = (fold(c) as u32, lower(c));
        let hit = self.items.iter().any(|i| match *i {
            Item::Range(a, b) => (a..=b).contains(&f),
            Item::Digit(yes) => is_digit(c) == yes,
            Item::Space(yes) => is_space(c) == yes,
            Item::Word(yes) => is_word(c) == yes,
        });
        hit != self.neg
    }

    fn has(&self, c: char) -> bool {
        if c.is_ascii() { self.ascii >> (c as u32) & 1 == 1 } else { self.slow(c) }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum At {
    /// `^` — 참이면 줄마다.
    Begin(bool),
    /// `$` — 참이면 줄마다. 거짓이면 글 끝과 끝의 개행 바로 앞.
    End(bool),
    /// `\Z`.
    TextEnd,
    /// `\b`(참) · `\B`(거짓).
    Boundary(bool),
}

impl At {
    fn holds(self, text: &[char], at: usize) -> bool {
        let here = text.get(at).copied();
        let before = at.checked_sub(1).and_then(|i| text.get(i)).copied();
        match self {
            At::Begin(multi) => at == 0 || (multi && before == Some('\n')),
            At::End(multi) => {
                here.is_none() || (here == Some('\n') && (multi || at + 1 == text.len()))
            }
            At::TextEnd => here.is_none(),
            At::Boundary(yes) => (before.is_some_and(is_word) != here.is_some_and(is_word)) == yes,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Inst {
    /// 묶음 번호 · 다음 명령.
    Char(usize, usize),
    At(At, usize),
    /// 앞의 것을 먼저 해 본다.
    Split(usize, usize),
    Jmp(usize),
    Match,
}

impl Inst {
    fn shifted(self, d: usize) -> Inst {
        match self {
            Inst::Char(s, to) => Inst::Char(s, to + d),
            Inst::At(a, to) => Inst::At(a, to + d),
            Inst::Split(a, b) => Inst::Split(a + d, b + d),
            Inst::Jmp(to) => Inst::Jmp(to + d),
            Inst::Match => Inst::Match,
        }
    }
}

enum Node {
    Set(usize),
    At(At),
    Group(Vec<Node>),
    Alt(Vec<Vec<Node>>),
    Rep { body: Vec<Node>, lo: u64, hi: Option<u64>, lazy: bool },
}

impl Node {
    /// 글자를 하나도 안 먹고 맞을 수 있나.
    fn nullable(&self) -> bool {
        match self {
            Node::Set(_) => false,
            Node::At(_) => true,
            Node::Group(seq) => nullable(seq),
            Node::Alt(arms) => arms.iter().any(|a| nullable(a)),
            Node::Rep { body, lo, .. } => *lo == 0 || nullable(body),
        }
    }
}

fn nullable(seq: &[Node]) -> bool {
    seq.iter().all(Node::nullable)
}

#[derive(Default)]
struct Emitter {
    prog: Vec<Inst>,
}

impl Emitter {
    fn push(&mut self, i: Inst) -> Result<usize, SearchError> {
        if self.prog.len() >= PROG_MAX {
            return Err(SearchError::TooComplex);
        }
        self.prog.push(i);
        Ok(self.prog.len() - 1)
    }

    fn seq(&mut self, nodes: &[Node]) -> Result<(), SearchError> {
        nodes.iter().try_for_each(|n| self.node(n))
    }

    fn node(&mut self, node: &Node) -> Result<(), SearchError> {
        let next = self.prog.len() + 1;
        match node {
            Node::Set(s) => {
                self.push(Inst::Char(*s, next))?;
            }
            Node::At(a) => {
                self.push(Inst::At(*a, next))?;
            }
            Node::Group(seq) => self.seq(seq)?,
            Node::Alt(arms) => {
                let mut exits = Vec::new();
                for (i, arm) in arms.iter().enumerate() {
                    if i + 1 == arms.len() {
                        self.seq(arm)?;
                        break;
                    }
                    let split = self.push(Inst::Match)?;
                    self.seq(arm)?;
                    exits.push(self.push(Inst::Match)?);
                    self.prog[split] = Inst::Split(split + 1, self.prog.len());
                }
                self.land(&exits);
            }
            Node::Rep { body, lo, hi, lazy } => self.rep(body, *lo, *hi, *lazy)?,
        }
        Ok(())
    }

    /// 자리만 잡아 둔 명령들을 «지금 끝으로 뛴다»로 채운다.
    fn land(&mut self, holes: &[usize]) {
        let end = self.prog.len();
        for &h in holes {
            self.prog[h] = Inst::Jmp(end);
        }
    }

    fn rep(&mut self, body: &[Node], lo: u64, hi: Option<u64>, lazy: bool) -> Result<(), SearchError> {
        for _ in 0..lo {
            let was = self.prog.len();
            self.seq(body)?;
            if self.prog.len() == was {
                break; // 낼 명령이 없는 몸통 — 몇 번이든 같다
            }
        }
        let empty = nullable(body);
        let (mut splits, mut exits) = (Vec::new(), Vec::new());
        for _ in lo..hi.unwrap_or(lo + 1) {
            splits.push(self.push(Inst::Match)?);
            self.once(body, empty, &mut exits)?;
        }
        if hi.is_none()
            && let Some(&split) = splits.first()
        {
            self.push(Inst::Jmp(split))?;
        }
        let end = self.prog.len();
        for s in splits {
            self.prog[s] = if lazy { Inst::Split(end, s + 1) } else { Inst::Split(s + 1, end) };
        }
        self.land(&exits);
        Ok(())
    }

    /// 되풀이의 한 바퀴. 파이썬은 빈 바퀴 뒤에 또 돌지 않고 곧장 되풀이를 나간다. «이 바퀴에서 글자를
    /// 먹었나»를 상태에 넣으려고 몸통을 두 벌 낸다: 앞 벌은 아직 안 먹은 것(끝나면 나간다), 뒤 벌은
    /// 먹은 것(끝나면 다음 바퀴).
    fn once(&mut self, body: &[Node], empty: bool, exits: &mut Vec<usize>) -> Result<(), SearchError> {
        let a = self.prog.len();
        self.seq(body)?;
        if !empty {
            return Ok(());
        }
        exits.push(self.push(Inst::Match)?);
        let b = self.prog.len();
        let d = b - a;
        if b + d > PROG_MAX {
            return Err(SearchError::TooComplex);
        }
        for i in a..b {
            let inst = self.prog[i];
            self.prog.push(inst.shifted(d));
            if let Inst::Char(..) = inst {
                self.prog[i] = inst.shifted(d);
            }
        }
        let last = self.prog.len() - 1;
        self.prog[last] = Inst::Jmp(last + 1);
        Ok(())
    }
}

// ── 해석 ────────────────────────────────────────────────────────────────────

/// 식의 토막 하나 — 글자, 또는 역사선과 그 뒤의 글자.
#[derive(Clone, Copy, PartialEq, Eq)]
struct Tok(char, Option<char>);

impl Tok {
    fn len(self) -> usize {
        1 + self.1.is_some() as usize
    }

    /// 역사선이 아닌 글자 하나면 그것.
    fn plain(self) -> Option<char> {
        self.1.is_none().then_some(self.0)
    }
}

impl std::fmt::Display for Tok {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}{}", self.0, self.1.map(String::from).unwrap_or_default())
    }
}

/// 파이썬 `repr(str)` — 묶음 이름의 오류 글에 쓴다.
fn repr(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::from(q);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == q => out.extend(['\\', c]),
            c if c.is_ascii_control() => out.push_str(&format!("\\x{:02x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push(q);
    out
}

fn is_octal(c: char) -> bool {
    c.is_digit(8)
}

fn is_flag(c: char) -> bool {
    "iLmsxatu".contains(c)
}

struct Parser {
    src: Vec<char>,
    index: usize,
    next: Option<Tok>,
    /// 묶음마다 «닫혔나»(0번은 식 전체).
    groups: Vec<bool>,
    names: HashMap<String, usize>,
    multiline: bool,
    dotall: bool,
    sets: Vec<Set>,
    /// (글자, 접은 글자) — 접으면 달라지는 것 전부. 아스키 밖 범위를 처음 만날 때 만든다.
    folds: Option<Vec<(u32, u32)>>,
}

type Parsed<T> = Result<T, SearchError>;

/// 묶음 안의 한 조각을 읽은 결과.
enum Code {
    Lit(u32),
    Class(Item),
}

impl Parser {
    fn new(pattern: &str) -> Parsed<Parser> {
        let mut p = Parser {
            src: pattern.chars().collect(),
            index: 0,
            next: None,
            groups: vec![false],
            names: HashMap::new(),
            multiline: false,
            dotall: false,
            sets: Vec::new(),
            folds: None,
        };
        p.advance()?;
        Ok(p)
    }

    fn advance(&mut self) -> Parsed<()> {
        self.next = None;
        let Some(&c) = self.src.get(self.index) else { return Ok(()) };
        let mut tok = Tok(c, None);
        if c == '\\' {
            let Some(&d) = self.src.get(self.index + 1) else {
                return Err(self.error_at("bad escape (end of pattern)", self.src.len() - 1));
            };
            tok.1 = Some(d);
        }
        self.index += tok.len();
        self.next = Some(tok);
        Ok(())
    }

    fn get(&mut self) -> Parsed<Option<Tok>> {
        let t = self.next;
        self.advance()?;
        Ok(t)
    }

    fn peek(&self) -> Option<char> {
        self.next.and_then(Tok::plain)
    }

    fn eat(&mut self, c: char) -> Parsed<bool> {
        let hit = self.peek() == Some(c);
        if hit {
            self.advance()?;
        }
        Ok(hit)
    }

    /// `ok` 인 아스키 글자를 `max` 개까지.
    fn get_while(&mut self, max: usize, ok: impl Fn(char) -> bool) -> Parsed<String> {
        let mut out = String::new();
        while out.len() < max
            && let Some(c) = self.peek().filter(|c| ok(*c))
        {
            out.push(c);
            self.advance()?;
        }
        Ok(out)
    }

    fn tell(&self) -> usize {
        self.index - self.next.map_or(0, Tok::len)
    }

    fn error_at(&self, msg: &str, pos: usize) -> SearchError {
        let mut out = format!("{msg} at position {pos}");
        if self.src.contains(&'\n') {
            let head = self.src.get(..pos).unwrap_or(&self.src);
            let line = head.iter().filter(|c| **c == '\n').count() + 1;
            let from = head.iter().rposition(|c| *c == '\n').map_or(0, |i| i + 1);
            out.push_str(&format!(" (line {line}, column {})", pos + 1 - from));
        }
        SearchError::BadPattern(out)
    }

    fn error(&self, msg: &str, back: usize) -> SearchError {
        self.error_at(msg, self.tell().saturating_sub(back))
    }

    fn name_until(&mut self, end: char) -> Parsed<String> {
        let mut out = String::new();
        loop {
            let Some(t) = self.get()? else {
                return Err(if out.is_empty() {
                    self.error("missing group name", 0)
                } else {
                    self.error(&format!("missing {end}, unterminated name"), out.chars().count())
                });
            };
            if t == Tok(end, None) {
                break;
            }
            out.push_str(&t.to_string());
        }
        if out.is_empty() {
            return Err(self.error("missing group name", 1));
        }
        let mut it = out.chars();
        let ident = it.next().is_some_and(|c| c == '_' || c.is_alphabetic())
            && it.all(|c| c == '_' || c.is_alphanumeric());
        if !ident {
            let msg = format!("bad character in group name {}", repr(&out));
            return Err(self.error(&msg, out.chars().count() + 1));
        }
        Ok(out)
    }

    fn set(&mut self, neg: bool, items: Vec<Item>) -> Node {
        self.sets.push(Set::new(neg, items));
        Node::Set(self.sets.len() - 1)
    }

    fn lit(&mut self, c: u32) -> Node {
        let mut items = Vec::new();
        self.range(c, c, &mut items);
        self.set(false, items)
    }

    /// 범위를 담는다. 대상 글자는 접어서 견주므로, 범위 안의 글자가 범위 밖으로 접히면 그 자리도 넣는다.
    fn range(&mut self, lo: u32, hi: u32, out: &mut Vec<Item>) {
        out.push(Item::Range(lo, hi));
        let mut extra: Vec<u32> = if hi < 128 {
            (lo..=hi).map(|c| (c as u8).to_ascii_lowercase() as u32).collect()
        } else if hi - lo < 256 {
            (lo..=hi).filter_map(char::from_u32).map(|c| fold(c) as u32).collect()
        } else {
            let folds = self.folds.get_or_insert_with(|| {
                // 대소문자가 있는 글자는 전부 이 아래에 있다.
                (0..0x20000)
                    .filter_map(char::from_u32)
                    .map(|c| (c as u32, fold(c) as u32))
                    .filter(|(c, f)| c != f)
                    .collect()
            });
            let from = folds.partition_point(|p| p.0 < lo);
            folds.iter().skip(from).take_while(|p| p.0 <= hi).map(|p| p.1).collect()
        };
        extra.retain(|c| !(lo..=hi).contains(c));
        extra.sort_unstable();
        extra.dedup();
        for run in extra.chunk_by(|a, b| a + 1 == *b) {
            if let (Some(&a), Some(&b)) = (run.first(), run.last()) {
                out.push(Item::Range(a, b));
            }
        }
    }

    fn alternatives(&mut self, top: bool) -> Parsed<Node> {
        let mut arms = vec![self.sequence(top)?];
        while self.eat('|')? {
            arms.push(self.sequence(false)?);
        }
        Ok(if arms.len() == 1 { Node::Group(arms.pop().unwrap_or_default()) } else { Node::Alt(arms) })
    }

    /// `first` 는 식의 맨 앞(전역 플래그가 올 수 있는 자리)인가.
    fn sequence(&mut self, first: bool) -> Parsed<Vec<Node>> {
        let mut out: Vec<Node> = Vec::new();
        while let Some(tok) = self.next {
            if matches!(tok, Tok('|' | ')', None)) {
                break;
            }
            self.advance()?;
            if let Some(c) = tok.1 {
                out.push(self.escape(c)?);
                continue;
            }
            match tok.0 {
                '[' => out.push(self.class()?),
                '*' | '+' | '?' | '{' => self.repeat(tok.0, &mut out)?,
                '.' => {
                    let but = if self.dotall { vec![] } else { vec![Item::Range(10, 10)] };
                    out.push(self.set(true, but));
                }
                '(' => {
                    if let Some(node) = self.group(first && out.is_empty())? {
                        out.push(node);
                    }
                }
                '^' => out.push(Node::At(At::Begin(self.multiline))),
                '$' => out.push(Node::At(At::End(self.multiline))),
                c => out.push(self.lit(c as u32)),
            }
        }
        Ok(out)
    }

    fn repeat(&mut self, op: char, out: &mut Vec<Node>) -> Parsed<()> {
        let here = self.tell();
        let (mut lo, mut hi) = (0, None);
        match op {
            '?' => hi = Some(1),
            '*' => {}
            '+' => lo = 1,
            _ => {
                if self.peek() == Some('}') {
                    out.push(self.lit('{' as u32));
                    return Ok(());
                }
                let digit = |c: char| c.is_ascii_digit();
                let a = self.get_while(usize::MAX, digit)?;
                let b = if self.eat(',')? { self.get_while(usize::MAX, digit)? } else { a.clone() };
                if !self.eat('}')? {
                    // 되풀이가 아니었다 — 글자 `{` 로 두고 그 뒤부터 다시 읽는다.
                    out.push(self.lit('{' as u32));
                    self.index = here;
                    return self.advance();
                }
                // 파이썬은 여기서 OverflowError 를 던진다(정본의 검색 명령이 못 잡는 예외다).
                let number = |s: &str| match s.parse::<u64>() {
                    Ok(n) if n < MAXREPEAT => Ok(n),
                    _ => Err(SearchError::TooComplex),
                };
                if !a.is_empty() {
                    lo = number(&a)?;
                }
                if !b.is_empty() {
                    let n = number(&b)?;
                    hi = Some(n);
                    if n < lo {
                        return Err(self.error("min repeat greater than max repeat", self.tell() - here));
                    }
                }
            }
        }
        let back = self.tell() - here + 1;
        match out.last() {
            None | Some(Node::At(_)) => return Err(self.error("nothing to repeat", back)),
            Some(Node::Rep { .. }) => return Err(self.error("multiple repeat", back)),
            _ => {}
        }
        let lazy = self.eat('?')?;
        if !lazy && self.peek() == Some('+') {
            return Err(SearchError::RegexUnsupported); // 소유 수량자
        }
        let body: Vec<Node> = out.pop().into_iter().collect();
        out.push(Node::Rep { body, lo, hi, lazy });
        Ok(())
    }

    /// `(` 뒤. 주석·전역 플래그면 `None`.
    fn group(&mut self, first: bool) -> Parsed<Option<Node>> {
        let start = self.tell() - 1;
        let (mut capture, mut name) = (true, None);
        if self.eat('?')? {
            let Some(t) = self.get()? else {
                return Err(self.error("unexpected end of pattern", 0));
            };
            match t.plain() {
                Some('P') => {
                    if self.eat('<')? {
                        name = Some(self.name_until('>')?);
                    } else if self.eat('=')? {
                        let n = self.name_until(')')?;
                        let back = n.chars().count() + 1;
                        let Some(&gid) = self.names.get(&n) else {
                            return Err(self.error(&format!("unknown group name {}", repr(&n)), back));
                        };
                        return Err(self.backreference(gid, back));
                    } else {
                        let Some(t) = self.get()? else {
                            return Err(self.error("unexpected end of pattern", 0));
                        };
                        return Err(self.error(&format!("unknown extension ?P{t}"), t.len() + 2));
                    }
                }
                Some(':') => capture = false,
                Some('#') => loop {
                    if self.next.is_none() {
                        return Err(self.error("missing ), unterminated comment", self.tell() - start));
                    }
                    if self.get()? == Some(Tok(')', None)) {
                        return Ok(None);
                    }
                },
                Some('<') => {
                    let Some(t) = self.get()? else {
                        return Err(self.error("unexpected end of pattern", 0));
                    };
                    return Err(if matches!(t, Tok('=' | '!', None)) {
                        SearchError::RegexUnsupported
                    } else {
                        self.error(&format!("unknown extension ?<{t}"), t.len() + 2)
                    });
                }
                Some('=' | '!' | '(' | '>' | '-') => return Err(SearchError::RegexUnsupported),
                Some(c) if is_flag(c) => {
                    self.flags(c, first, start)?;
                    return Ok(None);
                }
                _ => return Err(self.error(&format!("unknown extension ?{t}"), t.len() + 1)),
            }
        }
        let gid = self.groups.len();
        if capture {
            self.groups.push(false);
            if let Some(n) = name {
                if let Some(old) = self.names.get(&n) {
                    let msg = format!("redefinition of group name {} as group {gid}; was group {old}", repr(&n));
                    return Err(self.error(&msg, n.chars().count() + 1));
                }
                self.names.insert(n, gid);
            }
        }
        let body = self.alternatives(false)?;
        if !self.eat(')')? {
            return Err(self.error("missing ), unterminated subpattern", self.tell() - start));
        }
        if capture && let Some(g) = self.groups.get_mut(gid) {
            *g = true;
        }
        // 늘 한 겹 싼다 — 「되풀이의 되풀이」 검사가 묶음 안쪽을 보지 않게.
        Ok(Some(Node::Group(vec![body])))
    }

    fn backreference(&self, gid: usize, back: usize) -> SearchError {
        match self.groups.get(gid) {
            Some(true) => SearchError::RegexUnsupported,
            _ => self.error("cannot refer to an open group", back),
        }
    }

    /// `(?i)` 꼴의 전역 플래그. 묶음에만 거는 꼴(`(?i:…)`)과 `a`·`x`·`t` 는 없다.
    fn flags(&mut self, mut c: char, first: bool, start: usize) -> Parsed<()> {
        let mut seen = String::new();
        loop {
            if c == 'L' {
                return Err(self.error("bad inline flags: cannot use 'L' flag with a str pattern", 0));
            }
            seen.push(c);
            if matches!(c, 'a' | 'u') && seen.contains('a') && seen.contains('u') {
                return Err(self.error("bad inline flags: flags 'a', 'u' and 'L' are incompatible", 0));
            }
            let Some(t) = self.get()? else {
                return Err(self.error("missing -, : or )", 0));
            };
            match t.plain() {
                Some(')') => break,
                Some('-' | ':') => return Err(SearchError::RegexUnsupported),
                Some(n) if is_flag(n) => c = n,
                other => {
                    let alpha = other.is_some_and(char::is_alphabetic);
                    let msg = if alpha { "unknown flag" } else { "missing -, : or )" };
                    return Err(self.error(msg, t.len()));
                }
            }
        }
        if !first {
            let msg = "global flags not at the start of the expression";
            return Err(self.error(msg, self.tell() - start));
        }
        if seen.contains(['a', 'x', 't']) {
            return Err(SearchError::RegexUnsupported);
        }
        self.multiline |= seen.contains('m');
        self.dotall |= seen.contains('s');
        Ok(())
    }

    /// `\x` 다음의 16진 숫자를 정확히 `n` 개 읽는다.
    fn hex(&mut self, kind: char, n: usize) -> Parsed<u32> {
        let digits = self.get_while(n, |c| c.is_ascii_hexdigit())?;
        let back = digits.len() + 2;
        if digits.len() != n {
            return Err(self.error(&format!("incomplete escape \\{kind}{digits}"), back));
        }
        match u32::from_str_radix(&digits, 16) {
            Ok(v) if v <= 0x10ffff => Ok(v),
            _ => Err(self.error(&format!("bad escape \\{kind}{digits}"), back)),
        }
    }

    fn octal(&self, digits: &str) -> Parsed<u32> {
        match u32::from_str_radix(digits, 8) {
            Ok(v) if v <= 0o377 => Ok(v),
            _ => {
                let msg = format!("octal escape value \\{digits} outside of range 0-0o377");
                Err(self.error(&msg, digits.len() + 1))
            }
        }
    }

    /// 묶음 안팎에서 뜻이 같은 이스케이프. 모르는 글자·숫자면 `None`.
    fn common_escape(&mut self, c: char) -> Parsed<Option<Code>> {
        Ok(Some(match c {
            'd' | 'D' => Code::Class(Item::Digit(c == 'd')),
            's' | 'S' => Code::Class(Item::Space(c == 's')),
            'w' | 'W' => Code::Class(Item::Word(c == 'w')),
            'a' => Code::Lit(7),
            'f' => Code::Lit(12),
            'n' => Code::Lit(10),
            'r' => Code::Lit(13),
            't' => Code::Lit(9),
            'v' => Code::Lit(11),
            'x' => Code::Lit(self.hex(c, 2)?),
            'u' => Code::Lit(self.hex(c, 4)?),
            'U' => Code::Lit(self.hex(c, 8)?),
            'N' if self.peek() == Some('{') => return Err(SearchError::RegexUnsupported),
            'N' => return Err(self.error("missing {", 0)),
            c if c.is_ascii_alphanumeric() => return Ok(None),
            c => Code::Lit(c as u32),
        }))
    }

    fn escape(&mut self, c: char) -> Parsed<Node> {
        match c {
            'A' => return Ok(Node::At(At::Begin(false))),
            'Z' => return Ok(Node::At(At::TextEnd)),
            'b' | 'B' => return Ok(Node::At(At::Boundary(c == 'b'))),
            '0' => {
                let digits = format!("0{}", self.get_while(2, is_octal)?);
                let v = self.octal(&digits)?;
                return Ok(self.lit(v));
            }
            '1'..='9' => {
                let mut digits = String::from(c);
                if let Some(d) = self.peek().filter(char::is_ascii_digit) {
                    digits.push(d);
                    self.advance()?;
                    if digits.chars().all(is_octal)
                        && let Some(e) = self.peek().filter(|e| is_octal(*e))
                    {
                        digits.push(e);
                        self.advance()?;
                        let v = self.octal(&digits)?;
                        return Ok(self.lit(v));
                    }
                }
                let gid = digits.parse::<usize>().unwrap_or(usize::MAX);
                return Err(if gid < self.groups.len() {
                    self.backreference(gid, digits.len() + 1)
                } else {
                    self.error(&format!("invalid group reference {gid}"), digits.len())
                });
            }
            _ => {}
        }
        match self.common_escape(c)? {
            Some(Code::Lit(v)) => Ok(self.lit(v)),
            Some(Code::Class(i)) => Ok(self.set(false, vec![i])),
            None => Err(self.error(&format!("bad escape \\{c}"), 2)),
        }
    }

    /// `[` 뒤.
    fn class(&mut self) -> Parsed<Node> {
        let here = self.tell() - 1;
        let neg = self.eat('^')?;
        let mut items = Vec::new();
        loop {
            let Some(this) = self.get()? else {
                return Err(self.error("unterminated character set", self.tell() - here));
            };
            if this == Tok(']', None) && !items.is_empty() {
                break;
            }
            let code = self.class_code(this)?;
            if !self.eat('-')? {
                self.class_add(code, &mut items);
                continue;
            }
            let Some(that) = self.get()? else {
                return Err(self.error("unterminated character set", self.tell() - here));
            };
            if that == Tok(']', None) {
                self.class_add(code, &mut items);
                self.class_add(Code::Lit('-' as u32), &mut items);
                break;
            }
            match (code, self.class_code(that)?) {
                (Code::Lit(lo), Code::Lit(hi)) if lo <= hi => self.range(lo, hi, &mut items),
                _ => {
                    let msg = format!("bad character range {this}-{that}");
                    return Err(self.error(&msg, this.len() + 1 + that.len()));
                }
            }
        }
        Ok(self.set(neg, items))
    }

    fn class_code(&mut self, t: Tok) -> Parsed<Code> {
        let Some(c) = t.1 else { return Ok(Code::Lit(t.0 as u32)) };
        if c == 'b' {
            return Ok(Code::Lit(8));
        }
        if is_octal(c) {
            let digits = format!("{c}{}", self.get_while(2, is_octal)?);
            return Ok(Code::Lit(self.octal(&digits)?));
        }
        match self.common_escape(c)? {
            Some(code) => Ok(code),
            None => Err(self.error(&format!("bad escape \\{c}"), 2)),
        }
    }

    fn class_add(&mut self, code: Code, items: &mut Vec<Item>) {
        match code {
            Code::Lit(c) => self.range(c, c, items),
            Code::Class(i) => items.push(i),
        }
    }
}

// ── 실행 ────────────────────────────────────────────────────────────────────

/// 컴파일한 식.
#[derive(Clone, PartialEq, Eq, Debug)]
pub(super) struct Rx {
    prog: Vec<Inst>,
    sets: Vec<Set>,
}

/// 방문 표와 할 일. 줄 하나를 훑는 동안 다시 쓴다.
#[derive(Default)]
struct Scratch {
    seen: Vec<u64>,
    jobs: Vec<(usize, usize)>,
}

impl Rx {
    pub(super) fn new(pattern: &str) -> Result<Rx, SearchError> {
        let mut p = Parser::new(pattern)?;
        let node = p.alternatives(true)?;
        if p.next.is_some() {
            return Err(p.error("unbalanced parenthesis", 0));
        }
        let mut e = Emitter::default();
        e.node(&node)?;
        e.push(Inst::Match)?;
        Ok(Rx { prog: e.prog, sets: p.sets })
    }

    fn has(&self, set: usize, c: Option<&char>) -> bool {
        c.is_some_and(|c| self.sets.get(set).is_some_and(|s| s.has(*c)))
    }

    /// `from` 에서 시작하는 일치의 끝. `not_at` 자리에서 끝나는 것은 안 친다.
    fn run(&self, text: &[char], from: usize, not_at: Option<usize>, sc: &mut Scratch) -> Option<usize> {
        let width = text.len() + 1;
        sc.jobs.clear();
        sc.jobs.push((0, from));
        while let Some((mut pc, mut at)) = sc.jobs.pop() {
            loop {
                let bit = pc * width + at;
                let word = sc.seen.get_mut(bit / 64)?;
                if *word >> (bit % 64) & 1 == 1 {
                    break;
                }
                *word |= 1 << (bit % 64);
                match *self.prog.get(pc)? {
                    Inst::Match if not_at == Some(at) => break,
                    Inst::Match => return Some(at),
                    Inst::Jmp(to) => pc = to,
                    Inst::Split(a, b) => {
                        sc.jobs.push((b, at));
                        pc = a;
                    }
                    Inst::Char(set, to) if self.has(set, text.get(at)) => {
                        at += 1;
                        pc = to;
                    }
                    Inst::At(a, to) if a.holds(text, at) => pc = to,
                    Inst::Char(..) | Inst::At(..) => break,
                }
            }
        }
        None
    }

    /// `from` 부터 처음 맞는 곳(글자 자리). 앞 자리에서 진 상태는 뒤 자리에서도 지므로 방문 표를
    /// 시작 자리끼리 나눠 쓴다.
    fn find(&self, text: &[char], from: usize, advance: bool, sc: &mut Scratch) -> Option<(usize, usize)> {
        let first = match self.prog.first() {
            Some(Inst::Char(set, _)) => Some(*set),
            _ => None,
        };
        let mut fresh = false;
        (from..=text.len()).find_map(|start| {
            if first.is_some_and(|set| !self.has(set, text.get(start))) {
                return None;
            }
            if !fresh {
                sc.seen.clear();
                sc.seen.resize((self.prog.len() * (text.len() + 1)).div_ceil(64), 0);
                fresh = true;
            }
            self.run(text, start, advance.then_some(from), sc).map(|end| (start, end))
        })
    }

    /// 비지 않은 일치의 바이트 구간을 앞에서부터 `max` 개까지. 파이썬 `finditer` 와 같은 걸음이다: 빈
    /// 일치 뒤에는 같은 자리에서 «비지 않은 것»을 다시 찾는다.
    pub(super) fn spans(&self, text: &str, max: usize) -> Vec<(usize, usize)> {
        let mut out = Vec::new();
        if text.is_empty() {
            return out;
        }
        let (mut chars, mut bytes) = (Vec::with_capacity(text.len()), Vec::with_capacity(text.len() + 1));
        for (i, c) in text.char_indices() {
            chars.push(c);
            bytes.push(i);
        }
        bytes.push(text.len());
        let mut sc = Scratch::default();
        let (mut from, mut advance) = (0, false);
        while out.len() < max
            && let Some((a, b)) = self.find(&chars, from, advance, &mut sc)
        {
            if b > a && let (Some(&a), Some(&b)) = (bytes.get(a), bytes.get(b)) {
                out.push((a, b));
            }
            advance = a == b;
            from = b;
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use serde_json::Value;

    use super::*;

    type Runs = Vec<(u32, u32)>;

    /// 글자 분류와 접기를 정본의 표(`vt_search.json` 의 `tables`)와 글자마다 견준다. 파이썬 3.12 에
    /// 없던(미할당) 글자는 뺀다.
    #[test]
    fn character_tables_match_python() {
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/vt_search.json");
        let doc: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let table = |k: &str| -> Runs { serde_json::from_value(doc["tables"][k].clone()).unwrap() };
        let known = table("assigned");
        let chars: Vec<char> = known.iter().flat_map(|r| r.0..=r.1).filter_map(char::from_u32).collect();
        assert!(chars.len() > 100_000);
        let runs = |f: fn(char) -> bool| {
            let mut out: Runs = Vec::new();
            for n in chars.iter().filter(|c| f(**c)).map(|c| *c as u32) {
                match out.last_mut() {
                    Some(r) if r.1 + 1 == n => r.1 = n,
                    _ => out.push((n, n)),
                }
            }
            out
        };
        assert_eq!(runs(is_word), table("word"));
        assert_eq!(runs(is_digit), table("digit"));
        assert_eq!(runs(is_space), table("space"));

        let mut ours: BTreeMap<char, String> = BTreeMap::new();
        for &c in &chars {
            ours.entry(fold(c)).or_default().push(c);
        }
        let mut ours: Vec<String> = ours.into_values().filter(|g| g.chars().count() > 1).collect();
        ours.sort();
        let want: Vec<String> = serde_json::from_value(doc["tables"]["fold"].clone()).unwrap();
        assert_eq!(ours, want);
    }
}

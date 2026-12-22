//! 작은 정규식 엔진 — 정본의 화면 판독 정규식을 **그대로** 옮겨 쓰려고 둔다.
//!
//! 이 크레이트는 정규식 크레이트를 의존하지 않는다(새 의존을 더하지 않는 규칙). 손으로 푼 스캐너
//! 서른 개보다 엔진 하나가 정본과 대조하기 쉽다. 지원하는 문법은 정본이 쓰는 것뿐이다:
//! 글자 · `.` · 클래스 · `\s \S \w \d \b` · 묶음(이름 없는 캡처 · `(?:`) · 선택 · 탐욕/비탐욕
//! 수량자 · `^ $` · 한 글자짜리 `(?!x)` `(?<!x)`.
//!
//! 되짚기지만 (명령, 위치) 를 한 번씩만 밟는다(방문 표) — 적대적인 화면에서도 비용이
//! `명령 수 × 글자 수` 를 넘지 않는다(정본 §5.9 가 길이 상한으로 막던 그 부류).
//!
//! # 정본(파이썬 `re`)과의 차이
//! `\d` 는 ASCII 숫자만이다(파이썬은 유니코드 숫자 전부). `\w` 는 `char::is_alphanumeric` + `_` 다.

use super::pytext::is_space;

#[derive(Debug, Clone, PartialEq)]
enum Item {
    Ch(char),
    Range(char, char),
    Space(bool),
    Word,
    Digit,
}

#[derive(Debug, Clone, PartialEq)]
struct Set {
    neg: bool,
    items: Vec<Item>,
}

#[derive(Debug, Clone)]
enum Node {
    Set(Set),
    Any,
    Start,
    End,
    WordB,
    /// (뒤를 보나, 부정된 한 글자)
    NotLook(bool, Set),
    Group(Option<usize>, Box<Node>),
    Alt(Vec<Node>),
    Seq(Vec<Node>),
    Rep(Box<Node>, usize, Option<usize>, bool),
}

#[derive(Debug)]
enum Inst {
    Set(Set),
    Any,
    Start,
    End,
    WordB,
    NotLook(bool, Set),
    Save(usize),
    /// 앞의 것을 먼저 해 본다.
    Split(usize, usize),
    Jmp(usize),
    Match,
}

/// 맞은 자리. 글자(바이트가 아니다) 오프셋이다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Caps(Vec<Option<usize>>);

impl Caps {
    pub fn start(&self) -> usize {
        self.0[0].unwrap_or(0)
    }
    pub fn end(&self) -> usize {
        self.0[1].unwrap_or(0)
    }
    pub fn span(&self, group: usize) -> Option<(usize, usize)> {
        Some(((*self.0.get(group * 2)?)?, (*self.0.get(group * 2 + 1)?)?))
    }
    pub fn text(&self, group: usize, src: &[char]) -> Option<String> {
        let (a, b) = self.span(group)?;
        Some(src.get(a..b)?.iter().collect())
    }
}

/// 컴파일한 정규식.
#[derive(Debug)]
pub struct Rx {
    prog: Vec<Inst>,
    slots: usize,
    icase: bool,
    dotall: bool,
}

/// 대소문자를 접는다. `ſ`·`ı`·`İ` 는 파이썬 `re.I` 처럼 `s`·`i` 와 같다.
fn fold(c: char) -> char {
    match c {
        '\u{17f}' => 's',
        '\u{130}' | '\u{131}' => 'i',
        _ if c.is_ascii() => c.to_ascii_lowercase(),
        _ => {
            let mut it = c.to_lowercase();
            match (it.next(), it.next()) {
                (Some(l), None) => l,
                _ => c,
            }
        }
    }
}

pub fn is_word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

impl Set {
    fn one(item: Item) -> Set {
        Set { neg: false, items: vec![item] }
    }

    fn raw(&self, c: char) -> bool {
        self.items.iter().any(|i| match i {
            Item::Ch(x) => *x == c,
            Item::Range(a, b) => (*a..=*b).contains(&c),
            Item::Space(yes) => is_space(c) == *yes,
            Item::Word => is_word(c),
            Item::Digit => c.is_ascii_digit(),
        })
    }

    fn has(&self, c: char, icase: bool) -> bool {
        let hit = if icase {
            let l = fold(c);
            self.raw(c)
                || self.raw(l)
                || self.raw(l.to_ascii_uppercase())
                || self.items.iter().any(|i| matches!(i, Item::Ch(x) if fold(*x) == l))
        } else {
            self.raw(c)
        };
        hit != self.neg
    }
}

struct Parser {
    src: Vec<char>,
    at: usize,
    groups: usize,
}

type Parsed<T> = Result<T, String>;

impl Parser {
    fn peek(&self) -> Option<char> {
        self.src.get(self.at).copied()
    }

    fn eat(&mut self, s: &str) -> bool {
        let n = s.chars().count();
        let hit = self.src.get(self.at..self.at + n).is_some_and(|w| w.iter().copied().eq(s.chars()));
        if hit {
            self.at += n;
        }
        hit
    }

    fn next(&mut self) -> Parsed<char> {
        let c = self.peek().ok_or("패턴이 중간에 끝났다")?;
        self.at += 1;
        Ok(c)
    }

    fn alt(&mut self) -> Parsed<Node> {
        let mut arms = vec![self.seq()?];
        while self.eat("|") {
            arms.push(self.seq()?);
        }
        Ok(if arms.len() == 1 { arms.remove(0) } else { Node::Alt(arms) })
    }

    fn seq(&mut self) -> Parsed<Node> {
        let mut out = Vec::new();
        while let Some(c) = self.peek() {
            if c == '|' || c == ')' {
                break;
            }
            let atom = self.atom()?;
            out.push(self.quantified(atom)?);
        }
        Ok(Node::Seq(out))
    }

    fn number(&mut self) -> Option<usize> {
        let from = self.at;
        while self.peek().is_some_and(|c| c.is_ascii_digit()) {
            self.at += 1;
        }
        self.src[from..self.at].iter().collect::<String>().parse().ok()
    }

    fn quantified(&mut self, atom: Node) -> Parsed<Node> {
        let (lo, hi) = match self.peek() {
            Some('*') => (0, None),
            Some('+') => (1, None),
            Some('?') => (0, Some(1)),
            Some('{') => {
                self.at += 1;
                let lo = self.number().unwrap_or(0);
                let hi = if self.eat(",") { self.number() } else { Some(lo) };
                if self.peek() != Some('}') {
                    return Err("수량자가 안 닫혔다".into());
                }
                (lo, hi)
            }
            _ => return Ok(atom),
        };
        self.at += 1;
        let lazy = self.eat("?");
        Ok(Node::Rep(Box::new(atom), lo, hi, lazy))
    }

    fn escape(&mut self) -> Parsed<Item> {
        Ok(match self.next()? {
            's' => Item::Space(true),
            'S' => Item::Space(false),
            'w' => Item::Word,
            'd' => Item::Digit,
            'n' => Item::Ch('\n'),
            't' => Item::Ch('\t'),
            c if c.is_ascii_alphanumeric() => return Err(format!("모르는 이스케이프 \\{c}")),
            c => Item::Ch(c),
        })
    }

    fn set(&mut self) -> Parsed<Set> {
        let neg = self.eat("^");
        let mut items = Vec::new();
        loop {
            let c = self.next()?;
            if c == ']' && !items.is_empty() {
                return Ok(Set { neg, items });
            }
            let item = if c == '\\' { self.escape()? } else { Item::Ch(c) };
            let ranged = self.peek() == Some('-') && self.src.get(self.at + 1).is_some_and(|c| *c != ']');
            match item {
                Item::Ch(a) if ranged => {
                    self.at += 1;
                    let mut b = self.next()?;
                    if b == '\\' {
                        match self.escape()? {
                            Item::Ch(c) => b = c,
                            _ => return Err("범위 끝이 글자가 아니다".into()),
                        }
                    }
                    items.push(Item::Range(a, b));
                }
                other => items.push(other),
            }
        }
    }

    fn atom(&mut self) -> Parsed<Node> {
        Ok(match self.next()? {
            '.' => Node::Any,
            '^' => Node::Start,
            '$' => Node::End,
            '[' => Node::Set(self.set()?),
            '\\' if self.eat("b") => Node::WordB,
            '\\' => Node::Set(Set::one(self.escape()?)),
            '(' => {
                let behind = self.eat("?<!");
                if behind || self.eat("?!") {
                    let Node::Set(set) = self.atom()? else {
                        return Err("앞뒤 보기는 한 글자만 된다".into());
                    };
                    if !self.eat(")") {
                        return Err("앞뒤 보기는 한 글자만 된다".into());
                    }
                    return Ok(Node::NotLook(behind, set));
                }
                let index = if self.eat("?:") {
                    None
                } else {
                    self.groups += 1;
                    Some(self.groups)
                };
                let inner = self.alt()?;
                if !self.eat(")") {
                    return Err("묶음이 안 닫혔다".into());
                }
                Node::Group(index, Box::new(inner))
            }
            c => Node::Set(Set::one(Item::Ch(c))),
        })
    }
}

fn emit(node: &Node, out: &mut Vec<Inst>) {
    match node {
        Node::Set(s) => out.push(Inst::Set(s.clone())),
        Node::Any => out.push(Inst::Any),
        Node::Start => out.push(Inst::Start),
        Node::End => out.push(Inst::End),
        Node::WordB => out.push(Inst::WordB),
        Node::NotLook(b, s) => out.push(Inst::NotLook(*b, s.clone())),
        Node::Group(None, n) => emit(n, out),
        Node::Group(Some(g), n) => {
            out.push(Inst::Save(g * 2));
            emit(n, out);
            out.push(Inst::Save(g * 2 + 1));
        }
        Node::Seq(ns) => ns.iter().for_each(|n| emit(n, out)),
        Node::Alt(arms) => {
            let mut exits = Vec::new();
            for (i, arm) in arms.iter().enumerate() {
                if i + 1 == arms.len() {
                    emit(arm, out);
                    break;
                }
                let split = out.len();
                out.push(Inst::Match);
                emit(arm, out);
                exits.push(out.len());
                out.push(Inst::Match);
                out[split] = Inst::Split(split + 1, out.len());
            }
            let end = out.len();
            for e in exits {
                out[e] = Inst::Jmp(end);
            }
        }
        Node::Rep(n, lo, hi, lazy) => {
            let fork = |a, b| if *lazy { Inst::Split(b, a) } else { Inst::Split(a, b) };
            for _ in 0..*lo {
                emit(n, out);
            }
            match hi {
                None => {
                    let split = out.len();
                    out.push(Inst::Match);
                    emit(n, out);
                    out.push(Inst::Jmp(split));
                    out[split] = fork(split + 1, out.len());
                }
                Some(hi) => {
                    let mut splits = Vec::new();
                    for _ in *lo..*hi {
                        splits.push(out.len());
                        out.push(Inst::Match);
                        emit(n, out);
                    }
                    let end = out.len();
                    for s in splits {
                        out[s] = fork(s + 1, end);
                    }
                }
            }
        }
    }
}

enum Job {
    Go(usize, usize),
    Restore(usize, Option<usize>),
}

impl Rx {
    /// `flags` 는 `i`(대소문자 무시) · `s`(`.` 이 개행도)다.
    pub fn parse(pattern: &str, flags: &str) -> Result<Rx, String> {
        let mut p = Parser { src: pattern.chars().collect(), at: 0, groups: 0 };
        let node = p.alt()?;
        if p.at != p.src.len() {
            return Err("짝 없는 닫는 괄호".into());
        }
        let mut prog = vec![Inst::Save(0)];
        emit(&node, &mut prog);
        prog.push(Inst::Save(1));
        prog.push(Inst::Match);
        Ok(Rx {
            prog,
            slots: (p.groups + 1) * 2,
            icase: flags.contains('i'),
            dotall: flags.contains('s'),
        })
    }

    /// 소스에 적힌 패턴용. 틀린 패턴은 아무것도 안 맞는다(패닉하지 않는다) — 시험이 전수로 잡는다.
    pub fn fixed(pattern: &str, flags: &str) -> Rx {
        let parsed = Rx::parse(pattern, flags);
        debug_assert!(parsed.is_ok(), "{pattern}: {parsed:?}");
        parsed.unwrap_or(Rx {
            prog: vec![Inst::Set(Set { neg: false, items: vec![] })],
            slots: 2,
            icase: false,
            dotall: false,
        })
    }

    fn step(&self, text: &[char], at: usize, pc: usize) -> Option<usize> {
        let here = text.get(at).copied();
        let ok = |yes: bool, n: usize| yes.then_some(at + n);
        match self.prog.get(pc)? {
            Inst::Set(s) => ok(here.is_some_and(|c| s.has(c, self.icase)), 1),
            Inst::Any => ok(here.is_some_and(|c| self.dotall || c != '\n'), 1),
            Inst::Start => ok(at == 0, 0),
            Inst::End => ok(at == text.len() || (at + 1 == text.len() && here == Some('\n')), 0),
            Inst::WordB => {
                let before = at > 0 && is_word(text[at - 1]);
                ok(before != here.is_some_and(is_word), 0)
            }
            Inst::NotLook(behind, s) => {
                let c = if *behind { at.checked_sub(1).and_then(|i| text.get(i)).copied() } else { here };
                ok(!c.is_some_and(|c| s.has(c, self.icase)), 0)
            }
            _ => None,
        }
    }

    fn run(&self, text: &[char], from: usize, seen: &mut Vec<u64>) -> Option<Caps> {
        let width = text.len() + 1;
        if seen.is_empty() {
            seen.resize((self.prog.len() * width).div_ceil(64), 0);
        }
        let mut caps = vec![None; self.slots];
        let mut jobs = vec![Job::Go(0, from)];
        while let Some(job) = jobs.pop() {
            let (mut pc, mut at) = match job {
                Job::Go(pc, at) => (pc, at),
                Job::Restore(slot, old) => {
                    caps[slot] = old;
                    continue;
                }
            };
            loop {
                let bit = pc * width + at;
                if seen[bit / 64] >> (bit % 64) & 1 == 1 {
                    break;
                }
                seen[bit / 64] |= 1 << (bit % 64);
                match &self.prog[pc] {
                    Inst::Match => return Some(Caps(caps)),
                    Inst::Jmp(to) => pc = *to,
                    Inst::Split(a, b) => {
                        jobs.push(Job::Go(*b, at));
                        pc = *a;
                    }
                    Inst::Save(slot) => {
                        jobs.push(Job::Restore(*slot, caps[*slot]));
                        caps[*slot] = Some(at);
                        pc += 1;
                    }
                    _ => match self.step(text, at, pc) {
                        Some(to) => {
                            at = to;
                            pc += 1;
                        }
                        None => break,
                    },
                }
            }
        }
        None
    }

    /// 파이썬 `pattern.match(text, pos)` — 그 자리에서 시작하는 것만.
    pub fn match_at(&self, text: &[char], pos: usize) -> Option<Caps> {
        (pos <= text.len()).then(|| self.run(text, pos, &mut Vec::new())).flatten()
    }

    /// 파이썬 `pattern.search(text, pos)`.
    pub fn search_from(&self, text: &[char], pos: usize) -> Option<Caps> {
        let mut seen = Vec::new();
        (pos..=text.len()).find_map(|from| {
            // 첫 명령이 한 글자 클래스면 방문 표를 만들기 전에 거른다(대부분의 자리가 여기서 떨어진다).
            if let Some(Inst::Set(_)) = self.prog.get(1) {
                self.step(text, from, 1)?;
            }
            self.run(text, from, &mut seen)
        })
    }

    pub fn search(&self, text: &[char]) -> Option<Caps> {
        self.search_from(text, 0)
    }

    pub fn is_search(&self, text: &str) -> bool {
        self.search(&chars(text)).is_some()
    }

    pub fn is_match(&self, text: &str) -> bool {
        self.match_at(&chars(text), 0).is_some()
    }

    /// 파이썬 `finditer`. 정본이 쓰는 패턴은 빈 글에 안 맞는다(맞아도 한 칸 나아간다).
    pub fn find_all(&self, text: &[char]) -> Vec<Caps> {
        let mut out = Vec::new();
        let mut at = 0;
        while let Some(m) = self.search_from(text, at) {
            at = if m.end() > m.start() { m.end() } else { m.end() + 1 };
            out.push(m);
        }
        out
    }
}

pub fn chars(text: &str) -> Vec<char> {
    text.chars().collect()
}

/// 정규식 하나를 처음 쓸 때 한 번 컴파일하는 함수를 만든다.
macro_rules! rx {
    ($name:ident, $pattern:expr) => {
        rx!($name, $pattern, "");
    };
    ($name:ident, $pattern:expr, $flags:expr) => {
        fn $name() -> &'static $crate::features::claude::rx::Rx {
            static CELL: std::sync::OnceLock<$crate::features::claude::rx::Rx> = std::sync::OnceLock::new();
            CELL.get_or_init(|| $crate::features::claude::rx::Rx::fixed($pattern, $flags))
        }
    };
}
pub(crate) use rx;
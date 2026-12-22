//! 목록을 어떻게 늘어놓나 — 정렬·마스크·집계줄과 줄의 뜻. 정본 `mdir/{listing,rowtag}.py`.

use std::cmp::Ordering;
use std::collections::HashSet;

use serde_json::{Value, json};

use super::super::ncd::pypath::{HOST_NT, normcase};
use super::super::ncd::pytext::{is_space, thousands};

/// 압축으로 보고 안을 여는 확장자.
const ARCHIVE_EXTS: [&str; 14] = [
    "zip", "tar", "gz", "tgz", "bz2", "tbz2", "xz", "txz", "zst", "7z", "rar", "lzh", "arj", "jar",
];

/// 목록의 항목 하나.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Entry {
    pub name: String,
    pub dir: bool,
    /// 디렉터리는 0.
    pub size: i64,
    pub mtime: i64,
    pub hidden: bool,
    pub readonly: bool,
    pub exec: bool,
}

impl Entry {
    pub fn wire(&self) -> Value {
        json!({"n": self.name, "d": self.dir, "s": self.size, "m": self.mtime,
               "h": self.hidden, "ro": self.readonly, "x": self.exec})
    }
}

/// 소문자 확장자. 앞머리 점은 확장자가 아니다(`.bashrc`).
fn ext(name: &str) -> String {
    let mut rest = name.chars();
    rest.next();
    match rest.as_str().rsplit_once('.') {
        Some((_, e)) => e.to_lowercase(),
        None => String::new(),
    }
}

/// 이 이름이 압축 파일인가.
pub fn is_archive(name: &str) -> bool {
    ARCHIVE_EXTS.contains(&ext(name).as_str())
}

/// 항목 줄의 의미 이름 — 색은 클라가 이 이름으로 푼다. ⚠ **차례가 규칙이다**: 태그 · 디렉터리 ·
/// 숨김 · 확장자 · 실행 비트.
pub fn row_tag(entry: &Entry, tagged: bool) -> &'static str {
    if tagged {
        return "tagged";
    }
    if entry.dir {
        return "dir";
    }
    if entry.hidden {
        return "hidden";
    }
    match ext(&entry.name).as_str() {
        e if ARCHIVE_EXTS.contains(&e) => "archive",
        "exe" => "exe",
        "com" => "com",
        "bat" | "btm" | "cmd" | "sh" => "script",
        _ if entry.exec => "exec",
        _ => "text",
    }
}

/// 정렬 키를 눌렀을 때 — 같은 갈래면 내림차순을 뒤집고, 다른 갈래면 오름차순부터.
pub fn next_sort(cur: char, rev: bool, pressed: char) -> (char, bool) {
    match pressed {
        'n' | 'e' | 's' | 't' | 'o' if pressed == cur => (cur, !rev),
        'n' | 'e' | 's' | 't' | 'o' => (pressed, false),
        _ => (cur, rev),
    }
}

/// `(디렉터리, 파일)` — 마스크를 걸고 정렬한다. ⚠ 마스크는 파일에만 건다: 디렉터리까지 거르면
/// 그 화면에서 나갈 길이 사라진다. `'o'` 는 무정렬(파일시스템이 준 차례)이다.
pub fn arrange(entries: Vec<Entry>, sort: char, rev: bool, masks: &[String]) -> (Vec<Entry>, Vec<Entry>) {
    let (mut dirs, mut files): (Vec<_>, Vec<_>) = entries.into_iter().partition(|e| e.dir);
    if !masks.is_empty() {
        files.retain(|e| masks.iter().any(|m| fnmatch(&e.name, m, HOST_NT)));
    }
    if sort != 'o' {
        for list in [&mut dirs, &mut files] {
            order(list, sort, rev);
        }
    }
    (dirs, files)
}

/// 둘째 열쇠가 늘 이름이다 — 크기·시각이 같은 줄이 프레임마다 자리를 바꾸지 않게.
fn order(list: &mut Vec<Entry>, sort: char, rev: bool) {
    let key = |e: &Entry| {
        let (e1, n) = match sort {
            'e' => (ext(&e.name), 0),
            's' => (String::new(), e.size),
            't' => (String::new(), e.mtime),
            _ => (String::new(), 0),
        };
        (e1, n, e.name.to_lowercase())
    };
    let mut keyed: Vec<_> = list.drain(..).map(|e| (key(&e), e)).collect();
    // 뒤집어도 같은 것끼리의 차례는 그대로다(파이썬 `reverse=True`).
    keyed.sort_by(|(a, _), (b, _)| if rev { b.cmp(a) } else { a.cmp(b) });
    list.extend(keyed.into_iter().map(|(_, e)| e));
}

/// `*.txt *.md` 같은 한 줄을 마스크 목록으로. 빈 줄이면 거르지 않는다.
pub fn parse_masks(text: &str) -> Vec<String> {
    text.split(is_space).filter(|m| !m.is_empty()).map(str::to_owned).collect()
}

/// 집계줄의 재료.
#[derive(Clone, Copy, Debug, Default)]
pub struct Tally<'a> {
    pub dirs: usize,
    pub files: &'a [Entry],
    /// 태그 수는 디렉터리까지 세지만 바이트는 파일만이다.
    pub tagged: usize,
    pub tagged_bytes: i64,
    pub free: i64,
    pub total: i64,
    pub sort: char,
    pub rev: bool,
    pub hidden: bool,
}

/// 하단 집계줄. 글자(`File`·`Dir`·`Byte`·`free`)는 Mdir III 의 서식이라 번역하지 않는다.
pub fn counts(t: &Tally) -> String {
    let bytes = t.files.iter().fold(0i64, |n, e| n.saturating_add(e.size));
    // 파이썬 `round` 는 반을 짝수 쪽으로 보낸다.
    let pct = if t.total == 0 { 0.0 } else { (t.free as f64 * 100.0 / t.total as f64).round_ties_even() };
    let mut text = format!(
        "{} File  {} Dir  {} Byte  {}({pct:.0}%)byte free",
        t.files.len(), t.dirs, thousands(bytes), thousands(t.free),
    );
    if t.tagged > 0 {
        text += &format!("  Sel {} ({})", t.tagged, thousands(t.tagged_bytes));
    }
    text += &format!("  {}{}", t.sort.to_ascii_uppercase(), if t.rev { "↓" } else { "" });
    if t.hidden {
        text += " H";
    }
    text
}

/// 압축 안의 항목.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Packed {
    pub name: String,
    pub dir: bool,
    pub size: i64,
}

/// 압축 안의 접두 `prefix` 한 층 → `(디렉터리 이름, 파일)`. 디렉터리 항목이 없는 형식도 하위
/// 경로에서 디렉터리를 이끌어 낸다. 둘 다 이름순(대소문자 무시).
pub fn arc_level(entries: &[Packed], prefix: &str) -> (Vec<String>, Vec<Entry>) {
    let mut seen = HashSet::new();
    let mut dirs: Vec<String> = Vec::new();
    let mut files: Vec<Entry> = Vec::new();
    for e in entries {
        let name = e.name.replace('\\', "/");
        let Some(rest) = name.strip_prefix(prefix) else { continue };
        let rest = rest.trim_matches('/');
        let dir = match rest.split_once('/') {
            Some((head, _)) => head,
            None if rest.is_empty() => continue,
            None if e.dir => rest,
            None => {
                files.push(Entry { name: rest.to_owned(), size: e.size, ..Entry::default() });
                continue;
            }
        };
        if seen.insert(dir.to_owned()) {
            dirs.push(dir.to_owned());
        }
    }
    dirs.sort_by_cached_key(|d| d.to_lowercase());
    files.sort_by_cached_key(|f| f.name.to_lowercase());
    (dirs, files)
}

enum Glob {
    Star,
    Any,
    One(char),
    /// `[…]` — 구간 목록과 뒤집기.
    Set(Vec<(char, char)>, bool),
}

impl Glob {
    fn takes(&self, c: char) -> bool {
        match self {
            Self::Star | Self::Any => true,
            Self::One(o) => *o == c,
            Self::Set(ranges, not) => ranges.iter().any(|&(a, b)| a <= c && c <= b) != *not,
        }
    }
}

/// `fnmatch.fnmatch` — Windows 는 대소문자를 안 가린다.
pub fn fnmatch(name: &str, pattern: &str, nt: bool) -> bool {
    let name: Vec<char> = normcase(name, nt).chars().collect();
    let glob = parse_glob(&normcase(pattern, nt).chars().collect::<Vec<_>>());
    let (mut n, mut g) = (0, 0);
    // 마지막으로 지난 `*` 와 그때 먹은 자리 — 어긋나면 거기로 돌아가 한 글자 더 먹는다.
    let mut back: Option<(usize, usize)> = None;
    loop {
        match (glob.get(g), name.get(n)) {
            (Some(Glob::Star), _) => {
                g += 1;
                back = Some((g, n));
                continue;
            }
            (Some(p), Some(&c)) if p.takes(c) => {
                g += 1;
                n += 1;
                continue;
            }
            (None, None) => return true,
            _ => {}
        }
        match back {
            Some((at, eaten)) if eaten < name.len() => {
                (g, n) = (at, eaten + 1);
                back = Some((at, eaten + 1));
            }
            _ => return false,
        }
    }
}

fn parse_glob(pat: &[char]) -> Vec<Glob> {
    let mut out = Vec::new();
    let mut i = 0;
    while let Some(&c) = pat.get(i) {
        i += 1;
        out.push(match c {
            '*' => Glob::Star,
            '?' => Glob::Any,
            '[' => {
                // 첫 글자(또는 `!` 다음)의 `]` 는 닫는 것이 아니라 글자다.
                let mut j = i + usize::from(pat.get(i) == Some(&'!'));
                j += usize::from(pat.get(j) == Some(&']'));
                match pat[j.min(pat.len())..].iter().position(|&c| c == ']') {
                    None => Glob::One('['),
                    Some(k) => {
                        let body = &pat[i..j + k];
                        i = j + k + 1;
                        glob_set(body)
                    }
                }
            }
            c => Glob::One(c),
        });
    }
    out
}

/// `[…]` 의 안. 구간을 만드는 `-` 와 글자인 `-` 를 가르는 규칙이 정본(`fnmatch.translate`)의 것이다.
fn glob_set(body: &[char]) -> Glob {
    let mut chunks: Vec<Vec<char>> = Vec::new();
    let mut start = 0;
    let mut from = 1 + usize::from(body.first() == Some(&'!'));
    while let Some(k) = (from..body.len()).find(|&k| body[k] == '-') {
        chunks.push(body[start..k].to_vec());
        start = k + 1;
        from = k + 3;
    }
    match (body.get(start..).unwrap_or(&[]), chunks.last_mut()) {
        ([], Some(last)) => last.push('-'),
        (tail, _) => chunks.push(tail.to_vec()),
    }
    // 거꾸로 된 구간(`z-a`)은 비었으므로 걷는다.
    for k in (1..chunks.len()).rev() {
        let empty = matches!((chunks[k - 1].last(), chunks[k].first()),
                             (Some(a), Some(b)) if a.cmp(b) == Ordering::Greater);
        if empty {
            let tail = chunks.remove(k);
            chunks[k - 1].pop();
            chunks[k - 1].extend(tail.into_iter().skip(1));
        }
    }
    let not = chunks.first().is_some_and(|c| c.first() == Some(&'!'));
    if not {
        chunks[0].remove(0);
    }
    let mut ranges = Vec::new();
    for (k, chunk) in chunks.iter().enumerate() {
        ranges.extend(chunk.iter().map(|&c| (c, c)));
        if let (Some(&a), Some(&b)) = (chunk.last(), chunks.get(k + 1).and_then(|n| n.first())) {
            ranges.push((a, b));
        }
    }
    Glob::Set(ranges, not)
}

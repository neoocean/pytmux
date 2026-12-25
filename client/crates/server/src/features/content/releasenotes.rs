//! `release-note` 콘텐츠 탭의 서버 자료 — 정본 `pytmuxlib/releasenotes.py`(pytmux-843·844).
//!
//! 판(날짜 스냅샷)의 정본은 공개 변경 피드 `docs/landing/changes.html` 하나다 —
//! `<section class="cl-day" id="d-YYYY-MM-DD">` 한 덩이가 한 판이다. 정본의 `_FeedParser`
//! (파이썬 `html.parser.HTMLParser` 위)를 그대로 옮겼다: 같은 피드에서 같은 자료가 나와야 한다
//! (`tests/release_feed_parity.rs` 가 실제 피드로 정본과 맞댄다).
//!
//! 자료 모양·불신 상한·`md`(마크다운) 칸의 뜻은 정본 머리말이 정본이다.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use proto::compose::char_cells;
use proto::content::{autolink_ok, clean, escape, one_line};
use serde_json::{Value, json};

use super::{py_isspace, squash};

pub const KIND: &str = "release-note";
pub const SITE: &str = "https://pytmux.woojinkim.org/changes";
const SITE_ROOT: &str = "https://pytmux.woojinkim.org";

const MAX_FEED_BYTES: u64 = 8 << 20;
const MAX_VERSIONS: usize = 1000;
const MAX_ITEMS: usize = 500;
const MAX_DEPTH: usize = 3;
const MAX_LINKS: usize = 8;
const MAX_NOTES: usize = 20;
const MAX_TEXT: usize = 4000;
const MAX_MD: usize = 8000;
const MAX_LABEL: usize = 120;
const MAX_URL: usize = 500;
const FALLBACK_LINES: usize = 20;

pub fn feed_path(root: &Path) -> PathBuf {
    root.join("docs").join("landing").join("changes.html")
}

// ── 자료 ───────────────────────────────────────────────────────────────

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Item {
    pub text: String,
    pub md: String,
    pub depth: usize,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Version {
    pub date: String,
    pub label: String,
    pub links: Vec<(String, String)>,
    pub items: Vec<Item>,
    pub notes: Vec<String>,
    pub notes_md: Vec<String>,
}

impl Version {
    pub fn to_json(&self) -> Value {
        json!({
            "date": self.date, "label": self.label,
            "links": self.links.iter().map(|(t, u)| json!({"text": t, "url": u})).collect::<Vec<_>>(),
            "items": self.items.iter()
                .map(|i| json!({"text": i.text, "md": i.md, "depth": i.depth}))
                .collect::<Vec<_>>(),
            "notes": self.notes, "notes_md": self.notes_md,
        })
    }
}

type Key = (PathBuf, Option<std::time::SystemTime>, u64);
static CACHE: Mutex<Option<(Key, Vec<Version>)>> = Mutex::new(None);

/// 피드 파일을 읽어 판 목록. (경로·mtime·크기)가 같으면 캐시. 없거나 못 읽으면 빈 목록.
pub fn load_versions(root: Option<&Path>) -> Vec<Version> {
    let Some(path) = root.map(feed_path) else { return Vec::new() };
    let Ok(meta) = std::fs::metadata(&path) else { return Vec::new() };
    let key = (path.clone(), meta.modified().ok(), meta.len());
    let mut cache = CACHE.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    if let Some((k, vs)) = cache.as_ref()
        && *k == key
    {
        return vs.clone();
    }
    let vs = if meta.len() > MAX_FEED_BYTES {
        Vec::new()
    } else {
        std::fs::read(&path).ok().and_then(|b| String::from_utf8(b).ok()).map(|t| parse(&t)).unwrap_or_default()
    };
    *cache = Some((key, vs.clone()));
    vs
}

pub fn data(root: Option<&Path>) -> Value {
    let vs: Vec<Value> = load_versions(root).iter().map(Version::to_json).collect();
    json!({"versions": vs, "site": SITE})
}

/// 최신 판부터 판마다 한 줄(`날짜  이름표 · 첫 항목`), 맨 끝은 사이트 주소(정본 `fallback_lines`).
pub fn fallback_lines(root: Option<&Path>, cols: usize) -> Vec<String> {
    let vs = load_versions(root);
    let mut lines: Vec<String> = vs
        .iter()
        .take(FALLBACK_LINES - 1)
        .map(|v| {
            let head = format!("{}  {}", v.date, v.label);
            let head = head.trim_end_matches(py_isspace);
            match v.items.iter().find(|i| i.depth == 0).map(|i| i.text.as_str()) {
                Some(first) if !first.is_empty() => format!("{head} · {first}"),
                _ => head.to_owned(),
            }
        })
        .collect();
    lines.push(SITE.to_owned());
    if vs.is_empty() {
        lines.insert(0, KIND.to_owned());
    }
    lines.into_iter().map(|l| fit(&l, cols)).collect()
}

/// 셀 폭으로 자른다(정본 `_fit`).
fn fit(text: &str, cols: usize) -> String {
    if text.chars().map(char_cells).sum::<usize>() <= cols {
        return text.to_owned();
    }
    let (mut out, mut w) = (String::new(), 0);
    for ch in text.chars() {
        let cw = char_cells(ch);
        if w + cw > cols.saturating_sub(1) {
            break;
        }
        out.push(ch);
        w += cw;
    }
    out.push('…');
    out
}

// ── 피드 파서(정본 `_FeedParser`) ───────────────────────────────────────

/// 피드 안 링크 → 절대 주소. 못 옮기면 빈 글(정본 `_abs_url`).
fn abs_url(href: &str) -> String {
    let href = href.trim_matches(py_isspace);
    let url = if ["https://", "http://", "mailto:"].iter().any(|p| href.starts_with(p)) {
        href.to_owned()
    } else if href.starts_with('/') {
        format!("{SITE_ROOT}{href}")
    } else if href.starts_with('#') {
        format!("{SITE}{href}")
    } else {
        return String::new();
    };
    let url = clean(&url, MAX_URL);
    if autolink_ok(&url) { url } else { String::new() }
}

/// 글 조각 → 마크다운 글자 그대로(줄 안 표식만 막는다 · 정본 `_md_text`).
fn md_text(data: &str) -> String {
    let mut out = String::new();
    for ch in one_line(data).chars() {
        if "\\`*[]<>|".contains(ch) {
            out.push('\\');
        }
        out.push(ch);
    }
    out
}

#[derive(Default)]
struct Rich {
    plain: Vec<String>,
    md: Vec<String>,
    code: Option<Vec<String>>,
    link: Option<String>,
    strong: i32,
}

impl Rich {
    fn close_code(&mut self) {
        let Some(code) = self.code.take() else { return };
        let body = squash(&code.concat());
        if !body.is_empty() && !body.contains('`') {
            self.md.push(format!("`{body}`"));
        } else {
            self.md.push(escape(&body));
        }
    }

    /// 모은 글 → (평문, 마크다운). 열린 채 끝난 코드·링크·굵게는 닫는다.
    fn finish(mut self) -> (String, String) {
        if let Some(code) = self.code.take() {
            self.md.push(escape(&squash(&code.concat())));
        }
        if let Some(link) = self.link.take() {
            self.md.push(format!("]({link})"));
        }
        if self.strong > 0 && self.md.iter().filter(|m| *m == "**").count() % 2 == 1 {
            self.md.push("**".into());
        }
        (clean(&squash(&self.plain.concat()), MAX_TEXT), clean(&squash(&self.md.concat()), MAX_MD))
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Span {
    Pill,
    Code,
    Other,
}

#[derive(Clone, Copy)]
enum Sink {
    H2,
    Label,
    LinkText,
    Li,
    Note,
}

#[derive(Default)]
struct Feed {
    versions: Vec<Version>,
    cur: Option<Version>,
    sec_depth: i32,
    in_h2: bool,
    h2_text: Vec<String>,
    label: Vec<String>,
    spans: Vec<Span>,
    link: Option<(String, Vec<String>)>,
    li: Vec<(Option<usize>, Rich)>,
    note: Option<Rich>,
}

fn has_class(attrs: &[(String, Option<String>)], name: &str) -> bool {
    attr(attrs, "class").is_some_and(|c| c.split(py_isspace).any(|w| w == name))
}

/// 파이썬 `dict(attrs).get(name)` — 같은 이름이 둘이면 뒤엣것.
fn attr<'a>(attrs: &'a [(String, Option<String>)], name: &str) -> Option<&'a str> {
    attrs.iter().rev().find(|(k, _)| k == name).and_then(|(_, v)| v.as_deref())
}

fn id_date(id: &str) -> Option<String> {
    let d = id.strip_prefix("d-")?;
    is_date(d).then(|| d.to_owned())
}

fn is_date(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() == 10
        && b.iter().enumerate().all(|(i, c)| if i == 4 || i == 7 { *c == b'-' } else { c.is_ascii_digit() })
}

/// `\d{4}-\d{2}-\d{2}` 의 첫 자리(정본 `_HEAD_DATE_RE.search`). `\d` 는 파이썬에서 유니코드 숫자지만
/// 피드의 머리말은 ASCII 다.
fn search_date(s: &str) -> Option<String> {
    let b = s.as_bytes();
    (0..b.len().saturating_sub(9)).find_map(|i| {
        let w = s.get(i..i + 10)?;
        is_date(w).then(|| w.to_owned())
    })
}

impl Feed {
    fn sink(&self) -> Option<Sink> {
        self.cur.as_ref()?;
        if self.in_h2 {
            return Some(if self.link.is_some() {
                Sink::LinkText
            } else if self.spans.contains(&Span::Pill) {
                Sink::Label
            } else {
                Sink::H2
            });
        }
        if !self.li.is_empty() {
            return Some(Sink::Li);
        }
        self.note.as_ref().map(|_| Sink::Note)
    }

    fn rich(&mut self) -> Option<&mut Rich> {
        if self.cur.is_none() || self.in_h2 {
            return None;
        }
        if let Some((_, r)) = self.li.last_mut() {
            return Some(r);
        }
        self.note.as_mut()
    }

    fn put(&mut self, sink: Sink, plain: &str, md: &str) {
        let list = match sink {
            Sink::H2 => &mut self.h2_text,
            Sink::Label => &mut self.label,
            Sink::LinkText => match self.link.as_mut() {
                Some(l) => &mut l.1,
                None => return,
            },
            Sink::Li | Sink::Note => {
                let r = if matches!(sink, Sink::Li) { self.li.last_mut().map(|x| &mut x.1) } else { self.note.as_mut() };
                if let Some(r) = r {
                    r.plain.push(plain.into());
                    r.md.push(md.into());
                }
                return;
            }
        };
        list.push(plain.into());
    }

    fn start(&mut self, tag: &str, attrs: &[(String, Option<String>)]) {
        if tag == "section" {
            if self.cur.is_some() {
                self.sec_depth += 1;
                return;
            }
            if has_class(attrs, "cl-day") {
                let date = attr(attrs, "id").and_then(id_date).unwrap_or_default();
                self.cur = Some(Version { date, ..Version::default() });
                self.sec_depth = 1;
            }
            return;
        }
        if self.cur.is_none() {
            return;
        }
        match tag {
            "h2" => {
                self.in_h2 = true;
                self.h2_text.clear();
                self.label.clear();
            }
            "span" => {
                let mut kind = Span::Other;
                if has_class(attrs, "pill") {
                    kind = Span::Pill;
                    if !self.in_h2 && !self.li.is_empty() {
                        self.put(Sink::Li, "[", "**\\[");
                    }
                } else if has_class(attrs, "inline-code")
                    && let Some(r) = self.rich()
                    && r.code.is_none()
                    && r.link.is_none()
                {
                    r.code = Some(Vec::new());
                    kind = Span::Code;
                }
                self.spans.push(kind);
            }
            "a" if self.in_h2 => self.link = Some((attr(attrs, "href").unwrap_or_default().to_owned(), Vec::new())),
            "strong" | "b" if self.rich().is_some() => {
                let r = self.rich().expect("rich");
                if r.code.is_none() && r.link.is_none() {
                    r.md.push("**".into());
                }
                r.strong += 1;
            }
            "code" if self.rich().is_some() => {
                let r = self.rich().expect("rich");
                if r.code.is_none() && r.link.is_none() {
                    r.code = Some(Vec::new());
                }
            }
            "a" if self.rich().is_some() => {
                let url = abs_url(attr(attrs, "href").unwrap_or_default());
                let r = self.rich().expect("rich");
                if !url.is_empty() && r.link.is_none() && r.code.is_none() {
                    r.link = Some(url);
                    r.md.push("[".into());
                }
            }
            "li" => {
                let items = &mut self.cur.as_mut().expect("cur").items;
                let at = (items.len() < MAX_ITEMS).then(|| {
                    items.push(Item { depth: self.li.len().min(MAX_DEPTH), ..Item::default() });
                    items.len() - 1
                });
                self.li.push((at, Rich::default()));
            }
            "p" if self.li.is_empty() && !self.in_h2 => self.note = Some(Rich::default()),
            "br" => {
                if let Some(s) = self.sink() {
                    self.put(s, " ", " ");
                }
            }
            _ => {}
        }
    }

    fn end(&mut self, tag: &str) {
        if self.cur.is_none() {
            return;
        }
        if tag == "section" {
            self.sec_depth -= 1;
            if self.sec_depth <= 0 {
                self.close_version();
            }
            return;
        }
        match tag {
            "h2" if self.in_h2 => {
                self.in_h2 = false;
                self.link = None;
                self.spans.clear();
                let label = clean(&squash(&self.label.concat()), MAX_LABEL);
                let head = squash(&self.h2_text.concat());
                let cur = self.cur.as_mut().expect("cur");
                cur.label = label;
                if cur.date.is_empty() {
                    cur.date = search_date(&head).unwrap_or_default();
                }
            }
            "span" => {
                if let Some(kind) = self.spans.pop() {
                    if kind == Span::Pill && !self.in_h2 && !self.li.is_empty() {
                        self.put(Sink::Li, "] ", "\\]** ");
                    } else if kind == Span::Code
                        && let Some(r) = self.rich()
                    {
                        r.close_code();
                    }
                }
            }
            "a" if self.link.is_some() => {
                let (url, text) = self.link.take().expect("link");
                let text = clean(&squash(&text.concat()), MAX_LABEL);
                let url = clean(url.trim_matches(py_isspace), MAX_URL);
                let links = &mut self.cur.as_mut().expect("cur").links;
                if !url.is_empty() && links.len() < MAX_LINKS {
                    links.push((text, url));
                }
            }
            "strong" | "b" if self.rich().is_some() => {
                let r = self.rich().expect("rich");
                if r.strong > 0 {
                    r.strong -= 1;
                    if r.code.is_none() && r.link.is_none() {
                        r.md.push("**".into());
                    }
                }
            }
            "code" if self.rich().is_some() => self.rich().expect("rich").close_code(),
            "a" if self.rich().is_some() => {
                let r = self.rich().expect("rich");
                if let Some(link) = r.link.take() {
                    r.md.push(format!("]({link})"));
                }
            }
            "li" if !self.li.is_empty() => self.close_li(),
            "p" if self.note.is_some() => {
                let (text, md) = self.note.take().expect("note").finish();
                let cur = self.cur.as_mut().expect("cur");
                if !text.is_empty() && cur.notes.len() < MAX_NOTES {
                    cur.notes.push(text);
                    cur.notes_md.push(md);
                }
            }
            _ => {}
        }
    }

    fn data(&mut self, data: &str) {
        let Some(sink) = self.sink() else { return };
        if let Sink::Li | Sink::Note = sink {
            let r = self.rich().expect("rich");
            r.plain.push(data.into());
            match r.code.as_mut() {
                Some(code) => code.push(data.into()),
                None => r.md.push(md_text(data)),
            }
        } else {
            self.put(sink, data, "");
        }
    }

    fn close_li(&mut self) {
        let Some((at, sink)) = self.li.pop() else { return };
        let (text, md) = sink.finish();
        if let (Some(at), Some(cur)) = (at, self.cur.as_mut()) {
            cur.items[at].text = text;
            cur.items[at].md = md;
        }
    }

    fn close_version(&mut self) {
        while !self.li.is_empty() {
            self.close_li();
        }
        let v = self.cur.take().expect("cur");
        (self.sec_depth, self.in_h2, self.link, self.note) = (0, false, None, None);
        self.spans.clear();
        if is_date(&v.date) && self.versions.len() < MAX_VERSIONS {
            self.versions.push(v);
        }
    }
}

/// 피드 HTML → 판 목록(**날짜 내림차순**). 깨진 입력도 읽은 데까지.
pub fn parse(html: &str) -> Vec<Version> {
    let mut p = Feed::default();
    html::walk(html, &mut |ev| match ev {
        html::Event::Start(tag, attrs) => p.start(tag, attrs),
        html::Event::End(tag) => p.end(tag),
        html::Event::Data(d) => p.data(d),
    });
    if p.cur.is_some() {
        p.close_version();
    }
    let mut vs = p.versions;
    for v in &mut vs {
        v.items.retain(|i| !i.text.is_empty());
    }
    vs.sort_by(|a, b| b.date.cmp(&a.date));
    vs
}

/// 파이썬 `html.parser.HTMLParser(convert_charrefs=True)` 가 이 파서에 주는 사건만큼의 토크나이저.
mod html {
    pub enum Event<'a> {
        Start(&'a str, &'a [(String, Option<String>)]),
        End(&'a str),
        Data(&'a str),
    }

    fn starts_ci(s: &str, at: usize, pat: &str) -> bool {
        s.get(at..at + pat.len()).is_some_and(|w| w.eq_ignore_ascii_case(pat))
    }

    pub fn walk(s: &str, f: &mut dyn FnMut(Event)) {
        let b = s.as_bytes();
        let (mut i, mut text) = (0usize, String::new());
        let flush = |text: &mut String, f: &mut dyn FnMut(Event)| {
            if !text.is_empty() {
                let t = unescape(text);
                f(Event::Data(&t));
                text.clear();
            }
        };
        while i < b.len() {
            let Some(off) = s[i..].find('<') else {
                text.push_str(&s[i..]);
                break;
            };
            text.push_str(&s[i..i + off]);
            i += off;
            let next = b.get(i + 1).copied();
            if next.is_some_and(|c| c.is_ascii_alphabetic()) {
                flush(&mut text, f);
                let (tag, attrs, end) = start_tag(s, i);
                i = end;
                f(Event::Start(&tag, &attrs));
                if tag == "script" || tag == "style" {
                    let close = format!("</{tag}");
                    let mut j = i;
                    let stop = loop {
                        match s[j..].find("</") {
                            None => break s.len(),
                            Some(o) if starts_ci(s, j + o, &close) => break j + o,
                            Some(o) => j += o + 2,
                        }
                    };
                    if stop > i {
                        f(Event::Data(&s[i..stop]));
                    }
                    i = stop;
                }
            } else if next == Some(b'/') && b.get(i + 2).is_some_and(|c| c.is_ascii_alphabetic()) {
                flush(&mut text, f);
                let close = s[i..].find('>').map_or(s.len(), |o| i + o + 1);
                let name: String = s[i + 2..close]
                    .chars()
                    .take_while(|c| !c.is_whitespace() && *c != '>' && *c != '/')
                    .collect::<String>()
                    .to_ascii_lowercase();
                i = close;
                f(Event::End(&name));
            } else if s[i..].starts_with("<!--") {
                flush(&mut text, f);
                i = s[i + 4..].find("-->").map_or(s.len(), |o| i + 4 + o + 3);
            } else if next == Some(b'!') || next == Some(b'?') {
                flush(&mut text, f);
                i = s[i..].find('>').map_or(s.len(), |o| i + o + 1);
            } else {
                text.push('<');
                i += 1;
            }
        }
        flush(&mut text, f);
    }

    /// `<tag a="b" c=d e>` → (소문자 이름, 속성, 닫는 `>` 다음 자리). 따옴표 안의 `>` 는 건너뛴다.
    ///
    /// 글자를 문서 끝까지가 아니라 **창 안에서만** 모은다. 처음엔 256 바이트이고, 창 끝에 닿았으면
    /// 두 배로 늘려 다시 읽는다. 종전에는 시작 태그마다 문서 나머지를 통째로 `Vec` 에 모아, 322 KB
    /// 피드에서 2차 시간이 들었다. debug 서버가 release-note 탭을 여는 데 45~60 초 동안 루프 전체를
    /// 막았다(2026-12-25 실측 · `sample` 의 맨 위가 이 함수였다). 창 안에서 끝난 결과는 창 없이 읽은
    /// 결과와 같다. 창 끝에 닿은 갈래는 어느 것이든 `lim` 을 돌려주므로, 그때만 다시 읽으면 된다.
    pub(super) fn start_tag(s: &str, at: usize) -> (String, Vec<(String, Option<String>)>, usize) {
        let mut win = 256;
        loop {
            let mut lim = (at + win).min(s.len());
            while !s.is_char_boundary(lim) {
                lim += 1;
            }
            let r = start_tag_in(s, at, lim);
            if r.2 < lim || lim == s.len() {
                return r;
            }
            win *= 2;
        }
    }

    /// [`start_tag`] 를 `s[..lim]` 안에서만 읽는다(`lim` 에 닿으면 `lim` 을 끝으로 돌려준다).
    pub(super) fn start_tag_in(s: &str, at: usize, lim: usize) -> (String, Vec<(String, Option<String>)>, usize) {
        let c: Vec<(usize, char)> = s[at..lim].char_indices().map(|(o, ch)| (at + o, ch)).collect();
        let mut k = 1;
        let mut name = String::new();
        while k < c.len() && !c[k].1.is_whitespace() && c[k].1 != '>' && c[k].1 != '/' {
            name.push(c[k].1);
            k += 1;
        }
        let mut attrs = Vec::new();
        loop {
            while k < c.len() && (c[k].1.is_whitespace() || c[k].1 == '/') {
                if c[k].1 == '/' && c.get(k + 1).is_some_and(|x| x.1 == '>') {
                    break;
                }
                k += 1;
            }
            if k >= c.len() {
                return (name.to_ascii_lowercase(), attrs, lim);
            }
            if c[k].1 == '>' || c[k].1 == '/' {
                let end = c.iter().skip(k).find(|x| x.1 == '>').map_or(lim, |x| x.0 + 1);
                return (name.to_ascii_lowercase(), attrs, end);
            }
            let mut an = String::new();
            while k < c.len() && !c[k].1.is_whitespace() && !matches!(c[k].1, '=' | '>' | '/') {
                an.push(c[k].1);
                k += 1;
            }
            let mut j = k;
            while j < c.len() && c[j].1.is_whitespace() {
                j += 1;
            }
            let mut val = None;
            if j < c.len() && c[j].1 == '=' {
                j += 1;
                while j < c.len() && c[j].1.is_whitespace() {
                    j += 1;
                }
                let mut v = String::new();
                if j < c.len() && (c[j].1 == '"' || c[j].1 == '\'') {
                    let q = c[j].1;
                    j += 1;
                    while j < c.len() && c[j].1 != q {
                        v.push(c[j].1);
                        j += 1;
                    }
                    j += 1;
                } else {
                    while j < c.len() && !c[j].1.is_whitespace() && c[j].1 != '>' {
                        v.push(c[j].1);
                        j += 1;
                    }
                }
                val = Some(unescape(&v));
                k = j;
            }
            if an.is_empty() {
                k += 1;
                continue;
            }
            attrs.push((an.to_ascii_lowercase(), val));
        }
    }

    const NAMED: &[(&str, &str)] = &[
        ("amp", "&"), ("lt", "<"), ("gt", ">"), ("quot", "\""), ("apos", "'"), ("nbsp", "\u{a0}"),
        ("middot", "·"), ("mdash", "—"), ("ndash", "–"), ("hellip", "…"), ("rarr", "→"),
        ("larr", "←"), ("uarr", "↑"), ("darr", "↓"), ("harr", "↔"), ("copy", "©"), ("reg", "®"),
        ("trade", "™"), ("times", "×"), ("bull", "•"), ("laquo", "«"), ("raquo", "»"),
        ("lsquo", "‘"), ("rsquo", "’"), ("ldquo", "“"), ("rdquo", "”"), ("deg", "°"),
    ];

    /// 파이썬 `html.unescape` 의 흔한 몫(숫자 참조 · 위 이름들). 모르는 이름은 그대로 둔다.
    pub fn unescape(s: &str) -> String {
        if !s.contains('&') {
            return s.to_owned();
        }
        let mut out = String::with_capacity(s.len());
        let mut rest = s;
        while let Some(at) = rest.find('&') {
            out.push_str(&rest[..at]);
            rest = &rest[at..];
            if let Some((ch, used)) = reference(rest) {
                out.push_str(&ch);
                rest = &rest[used..];
            } else {
                out.push('&');
                rest = &rest[1..];
            }
        }
        out.push_str(rest);
        out
    }

    fn reference(s: &str) -> Option<(String, usize)> {
        let body = &s[1..];
        if let Some(num) = body.strip_prefix('#') {
            let (hex, digits) = match num.strip_prefix(['x', 'X']) {
                Some(h) => (true, h),
                None => (false, num),
            };
            let n = digits.chars().take_while(|c| if hex { c.is_ascii_hexdigit() } else { c.is_ascii_digit() }).count();
            if n == 0 {
                return None;
            }
            let code = u32::from_str_radix(&digits[..n], if hex { 16 } else { 10 }).unwrap_or(u32::MAX);
            let ch = match code {
                0 => '\u{fffd}',
                c => char::from_u32(c).unwrap_or('\u{fffd}'),
            };
            let used = 1 + 1 + usize::from(hex) + n + usize::from(digits[n..].starts_with(';'));
            return Some((ch.to_string(), used));
        }
        let n = body.chars().take_while(char::is_ascii_alphanumeric).count();
        let name = &body[..n];
        if !body[n..].starts_with(';') {
            return None;
        }
        NAMED.iter().find(|(k, _)| *k == name).map(|(_, v)| ((*v).to_owned(), 1 + n + 1))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FEED: &str = r#"<!doctype html><html><head><title>x</title>
<script>if (a < b) { "<section class='cl-day' id='d-2099-01-01'>" }</script></head><body>
<ul><li>머리말 상자 — 섹션 밖은 안 본다</li></ul>
<section class="cl-day" id="d-2026-12-01">
  <h2>2026-12-01 <span class="pill">월요일 · 첫 판</span> <a href="https://x/y">CL</a></h2>
  <p>덧말 <strong>굵게</strong></p>
  <ul>
    <li><span class="pill">GUI</span> 탭을 <strong>고쳤다</strong> &amp; <span class="inline-code">a*b</span>
      <a href="/guide">안내</a>
      <ul><li>하위 <code>x`y</code></li></ul>
    </li>
    <li></li>
  </ul>
</section>
<section class="cl-day" id="d-2026-12-03"><h2>둘째</h2><ul><li>새것<br>줄</li></ul></section>
<section class="cl-day" id="nope"><h2>날짜 없음</h2></section>
</body></html>"#;

    /// 창을 두고 읽어도 창 없이 읽은 것과 같다 — 창 끝을 넘는 속성 값 · 따옴표 안의 `>` · 창 경계에 걸린
    /// 여러 바이트 글자 · 닫히지 않은 태그.
    #[test]
    fn reading_a_start_tag_in_a_window_gives_the_same_tag() {
        let long = "가".repeat(300) + ">" + &"x".repeat(700);
        let cases = [
            "<a href=\"https://x/y\" class=c>rest".to_owned(),
            format!("<li data-x=\"{long}\" b='q>r' c>tail"),
            format!("<p {}>tail", "a ".repeat(400)),
            format!("<div title={}>", "나".repeat(200)),
            format!("<img src=\"{}\" />tail", "y".repeat(1000)),
            format!("<span x=\"{}", "z".repeat(900)),
            "<br/>".to_owned(),
        ];
        for s in &cases {
            assert_eq!(html::start_tag(s, 0), html::start_tag_in(s, 0, s.len()), "{s:.40}");
            let pre = format!("앞말 {s}");
            let at = pre.find('<').unwrap();
            assert_eq!(html::start_tag(&pre, at), html::start_tag_in(&pre, at, pre.len()), "{s:.40}");
        }
    }

    #[test]
    fn the_feed_parses_into_dated_versions_newest_first() {
        let vs = parse(FEED);
        assert_eq!(vs.iter().map(|v| v.date.as_str()).collect::<Vec<_>>(), ["2026-12-03", "2026-12-01"]);
        let v = &vs[1];
        assert_eq!(v.label, "월요일 · 첫 판");
        assert_eq!(v.links, [("CL".to_owned(), "https://x/y".to_owned())]);
        assert_eq!(v.notes, ["덧말 굵게"]);
        assert_eq!(v.notes_md, ["덧말 **굵게**"]);
        assert_eq!(v.items.len(), 2, "빈 li 는 빠진다: {:?}", v.items);
        assert_eq!(v.items[0].text, "[GUI] 탭을 고쳤다 & a*b 안내", "하위 li 의 글은 하위 항목으로만 간다");
        assert_eq!(
            v.items[0].md,
            "**\\[GUI\\]** 탭을 **고쳤다** & `a*b` [안내](https://pytmux.woojinkim.org/guide)"
        );
        assert_eq!((v.items[1].text.as_str(), v.items[1].md.as_str(), v.items[1].depth), ("하위 x`y", "하위 x\\`y", 1));
        assert_eq!(vs[0].items[0].text, "새것 줄");
    }

    #[test]
    fn the_fallback_is_one_line_per_version_then_the_site() {
        let tmp = std::env::temp_dir().join(format!("pytmux-rn-{}", std::process::id()));
        std::fs::create_dir_all(tmp.join("docs").join("landing")).unwrap();
        std::fs::write(feed_path(&tmp), FEED).unwrap();
        let lines = fallback_lines(Some(&tmp), 80);
        assert_eq!(lines, ["2026-12-03 · 새것 줄", "2026-12-01  월요일 · 첫 판 · [GUI] 탭을 고쳤다 & a*b 안내", SITE]);
        assert!(fallback_lines(Some(&tmp), 10).iter().all(|l| l.chars().map(char_cells).sum::<usize>() <= 10));
        assert_eq!(fallback_lines(None, 80), [KIND, SITE]);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn references_unescape_like_python() {
        assert_eq!(html::unescape("a &amp; b &#65;&#x42; &lt;x&gt; &nbsp;&zzz; &"), "a & b AB <x> \u{a0}&zzz; &");
    }
}

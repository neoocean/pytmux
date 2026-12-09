//! 콘텐츠 탭(셸 없는 탭)의 와이어 보조와 **문서 지음새** — `about`(pytmux-746) · `release-note`(pytmux-843).
//!
//! 설계 정본 = 트래커 문서 `pytmux/info-tab-scenario-2026-12-05` §3.4(와이어)·§3.5(문서 모형).
//! 문서 짓는 규칙의 권위는 정본 `pytmuxlib/about.py` 의 `doc()` 이고, 이 모듈은 **같은 블록 목록**을 짓는다.
//! `tests/about_conformance.rs` 가 정본 생성기(`client/scripts/gen_about.py`)의 픽스처와 맞댄다.
//! 릴리스 노트는 정본 `pytmuxlib/releasenotes.py` 의 `doc()` 이 권위이고 [`release_notes_doc`] 이 같은
//! 블록을 짓는다(`tests/release_notes_conformance.rs` ↔ `client/scripts/gen_about.py`).
//! 뷰는 kind 를 몰라도 되게 [`doc_for`] 한 자리로 고른다.
//!
//! # 뷰는 얇게
//!
//! 뷰(`gui`)는 여기서 받은 [`DocBlock`] 목록을 **그리기만** 한다. 서버 자료의 해독·거르기·절 차례가
//! 전부 여기 있다(계층 게이트 — 뷰가 문서 모양을 알면 두 클라가 갈린다).
//!
//! # 불신 입력
//!
//! `{"t":"content"}` 의 `data` 는 원격 상류가 보낸 것일 수 있다. [`sanitize_data`] 가 크기·깊이·제어문자를
//! 걸러 상태에 넣고, [`doc`] 은 그 위에서 칸마다 다시 거른다(정본 `about.clean` 과 같은 규칙).

use base::i18n::t;
use serde_json::{Value, json};

/// 서버 자료 한 통의 상한(직렬화 바이트). 넘으면 통째로 버린다(크기 폭탄 방어).
///
/// 2 MiB 인 까닭(pytmux-843): `release-note` 자료는 공개 변경 피드 전체라 날마다 자란다 — 2026-12-09
/// 실측 220 KB 로 종전 상한(256 KiB)에 붙어 있었다. 넘는 날 GUI 의 탭이 **통째로 빈다**. 정본
/// `tests/test_release_notes.py` 가 실제 피드 자료가 이 상한의 반 아래인지 잰다(여기서 이 줄을 읽는다).
pub const MAX_DATA_BYTES: usize = 2 * 1024 * 1024;
const MAX_DEPTH: usize = 8;
const MAX_ARRAY: usize = 1000;
const MAX_STR: usize = 20_000;

const MAX_FIELD: usize = 200;
const MAX_LICENSE_CHARS: usize = 20_000;
const MAX_LICENSE_LINE: usize = 200;
const MAX_DEPS: usize = 200;

/// 이진 옆의 서드파티 고지 파일(GUI «이 클라이언트» 절의 한 줄).
pub const NOTICES_FILE: &str = "THIRD-PARTY-NOTICES.md";

/// 문서 블록 — 정본 `about.doc` 의 `heading · kv · text · link · table · blank`.
#[derive(Debug, Clone, PartialEq)]
pub enum DocBlock {
    Heading(String),
    Kv { key: String, value: String },
    Text(String),
    Link { text: String, url: String },
    Table { cols: Vec<String>, rows: Vec<Vec<String>> },
    Blank,
}

impl DocBlock {
    /// 정본 블록 dict 와 같은 모양의 JSON(적합성 시험이 픽스처와 맞댄다).
    pub fn to_json(&self) -> Value {
        match self {
            DocBlock::Heading(s) => json!({"type": "heading", "text": s}),
            DocBlock::Kv { key, value } => json!({"type": "kv", "key": key, "value": value}),
            DocBlock::Text(s) => json!({"type": "text", "text": s}),
            DocBlock::Link { text, url } => json!({"type": "link", "text": text, "url": url}),
            DocBlock::Table { cols, rows } => json!({"type": "table", "cols": cols, "rows": rows}),
            DocBlock::Blank => json!({"type": "blank"}),
        }
    }
}

/// 「이 클라이언트」 의존성 표의 한 줄.
#[derive(Debug, Clone, PartialEq)]
pub struct DepRow {
    pub name: String,
    pub version: String,
    pub license: String,
}

/// 문서의 클라 절을 채우는 값(이 클라이언트가 안다 — 서버는 모른다).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ClientInfo {
    pub version: String,
    /// «버전/빌드» 줄. 비면 `version` 을 쓴다(정본과 같다).
    pub build: String,
    /// 업타임 초. `None` 이면 `-`.
    pub uptime: Option<f64>,
    /// 「이 클라이언트」 표. 비면 그 절을 안 짓는다(정본과 같다).
    pub deps: Vec<DepRow>,
    /// 그 표 밑에 한 줄 더(예: 전문은 이진 옆 파일). 비면 없다. **클라 고유**라 정본에 없다.
    pub deps_note: Option<String>,
}

impl ClientInfo {
    /// 이진에 박힌 크레이트 표([`crate::licenses::third_party`])로 «이 클라이언트» 절을 채운 값.
    pub fn with_embedded_crates(mut self) -> Self {
        self.deps = crate::licenses::third_party()
            .into_iter()
            .map(|c| DepRow {
                name: c.name.to_owned(),
                version: c.version.to_owned(),
                license: c.license.to_owned(),
            })
            .collect();
        self.deps_note = Some(base::i18n::tf(
            "전문은 이진 옆의 {file} 에 있습니다",
            &[("file", NOTICES_FILE)],
        ));
        self
    }
}

/// `request_content` 를 싣는 와이어 프레임(정본 `{"t":"cmd","action":"request_content","pane":N}`).
pub fn request_frame(pane: i64) -> Value {
    json!({"t": "cmd", "action": "request_content", "pane": pane})
}

/// `open_content` 프레임(`about` 을 여는 명령 표면은 ⑧ 이 단다 — 여기서는 프레임 모양만).
pub fn open_frame(kind: &str) -> Value {
    json!({"t": "cmd", "action": "open_content", "kind": kind, "args": {}})
}

fn is_ctrl(c: char) -> bool {
    matches!(c, '\u{0}'..='\u{8}' | '\u{b}'..='\u{1f}' | '\u{7f}'..='\u{9f}' | '\u{2028}' | '\u{2029}')
}

/// 불신 글자열을 거른다 — 정본 `about.clean` 과 같다(탭·줄바꿈은 공백 · 제어문자 제거 · 길이 자름).
pub fn clean(s: &str, limit: usize) -> String {
    let s: String = s
        .chars()
        .filter(|c| *c != '\r')
        .map(|c| if c == '\t' || c == '\n' { ' ' } else { c })
        .filter(|c| !is_ctrl(*c))
        .collect();
    if s.chars().count() <= limit {
        s
    } else {
        let mut cut: String = s.chars().take(limit).collect();
        cut.push('…');
        cut
    }
}

/// JSON 값을 정본 `clean(x)` 가 읽는 대로 글자로 — 비스칼라·null 은 빈 글.
fn scalar_text(v: Option<&Value>) -> String {
    match v {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => match n.as_i64() {
            Some(i) => i.to_string(),
            None => n.to_string(),
        },
        Some(Value::Bool(b)) => (if *b { "True" } else { "False" }).to_owned(),
        _ => String::new(),
    }
}

fn field(v: Option<&Value>, limit: usize) -> String {
    clean(&scalar_text(v), limit)
}

fn dict(v: Option<&Value>) -> Option<&serde_json::Map<String, Value>> {
    v.and_then(Value::as_object)
}

// ── release-note(pytmux-843) ──────────────────────────────────────────────────────

/// `about` 콘텐츠 탭의 kind.
pub const KIND_ABOUT: &str = "about";
/// 릴리스 노트 콘텐츠 탭의 kind(= 명령 이름 `release-note`).
pub const KIND_RELEASE_NOTE: &str = "release-note";
/// 자료에 사이트 주소가 없을 때 쓰는 값(정본 `releasenotes.SITE`).
pub const RELEASE_NOTES_SITE: &str = "https://pytmux.woojinkim.org/changes";

// 정본 `releasenotes._MAX_*` 와 같은 상한.
const RN_MAX_VERSIONS: usize = 1000;
const RN_MAX_ITEMS: usize = 500;
const RN_MAX_DEPTH: i64 = 3;
const RN_MAX_LINKS: usize = 8;
const RN_MAX_NOTES: usize = 20;
const RN_MAX_TEXT: usize = 4000;
const RN_MAX_LABEL: usize = 120;
const RN_MAX_URL: usize = 500;

fn list(v: Option<&Value>) -> &[Value] {
    v.and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

/// 항목 머리 — 맨 위는 `• `, 중첩은 두 칸씩 들여 `– `(정본 `releasenotes._bullet`).
fn bullet(depth: i64) -> String {
    format!("{}{}", "  ".repeat(depth as usize), if depth == 0 { "• " } else { "– " })
}

/// 불신 depth — 정수(불 제외)만, `0..=RN_MAX_DEPTH` 로 자른다. 그 밖은 0(정본 `releasenotes._depth`).
fn item_depth(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => match (n.as_i64(), n.as_u64()) {
            (Some(i), _) => i.clamp(0, RN_MAX_DEPTH),
            (None, Some(_)) => RN_MAX_DEPTH,
            _ => 0, // 실수 — 정본도 int 만 받는다
        },
        _ => 0,
    }
}

/// 릴리스 노트 문서의 블록 목록 — 판마다 `날짜  이름표` 제목 · 내려받기 링크 · 항목(•, 중첩 –) · 덧말,
/// 판 사이 빈 줄. 차례는 **자료 그대로**다(서버가 최신이 위로 정렬해 보낸다). 판이 없으면 안내 한 줄과
/// 사이트 링크. 정본 `pytmuxlib/releasenotes.py::doc` 과 같은 블록을 낸다.
pub fn release_notes_doc(data: &Value) -> Vec<DocBlock> {
    let mut b: Vec<DocBlock> = Vec::new();
    let versions = list(data.get("versions"));
    let site = match field(data.get("site"), RN_MAX_URL) {
        s if s.is_empty() => RELEASE_NOTES_SITE.to_owned(),
        s => s,
    };
    if versions.is_empty() {
        b.push(DocBlock::Text(clean(t("릴리스 노트를 찾지 못했습니다"), MAX_FIELD)));
        b.push(DocBlock::Link { text: clean(t("웹에서 보기"), MAX_FIELD), url: site });
        return b;
    }
    for (i, v) in versions.iter().take(RN_MAX_VERSIONS).enumerate() {
        let v = dict(Some(v));
        let get = |k: &str| v.and_then(|m| m.get(k));
        if i > 0 {
            b.push(DocBlock::Blank);
        }
        let date = field(get("date"), 20);
        let label = field(get("label"), RN_MAX_LABEL);
        b.push(DocBlock::Heading(if label.is_empty() { date } else { format!("{date}  {label}") }));
        for ln in list(get("links")).iter().take(RN_MAX_LINKS) {
            let ln = dict(Some(ln));
            b.push(DocBlock::Link {
                text: field(ln.and_then(|m| m.get("text")), RN_MAX_LABEL),
                url: field(ln.and_then(|m| m.get("url")), RN_MAX_URL),
            });
        }
        for it in list(get("items")).iter().take(RN_MAX_ITEMS) {
            let it = dict(Some(it));
            let depth = item_depth(it.and_then(|m| m.get("depth")));
            b.push(DocBlock::Text(format!(
                "{}{}",
                bullet(depth),
                field(it.and_then(|m| m.get("text")), RN_MAX_TEXT)
            )));
        }
        for n in list(get("notes")).iter().take(RN_MAX_NOTES) {
            b.push(DocBlock::Text(field(Some(n), RN_MAX_TEXT)));
        }
    }
    b
}

/// 서버 자료를 상태에 넣기 전에 거른다. 객체가 아니거나 상한을 넘으면 `None`.
///
/// 문자열은 제어문자(줄바꿈·탭 제외)를 떼고 길이를 자르며, 배열·객체는 [`MAX_ARRAY`] 개까지, 깊이는
/// [`MAX_DEPTH`] 까지다 — 줄바꿈은 남긴다(라이선스 전문은 줄이 필요하다. 문서를 지을 때 칸마다 다시 거른다).
pub fn sanitize_data(data: &Value) -> Option<Value> {
    if !data.is_object() {
        return None;
    }
    // 직렬화 길이로 먼저 자른다 — 큰 것은 거르는 비용도 들이지 않는다.
    if serde_json::to_string(data).map_or(true, |s| s.len() > MAX_DATA_BYTES) {
        return None;
    }
    Some(sanitize_value(data, 0))
}

fn sanitize_value(v: &Value, depth: usize) -> Value {
    match v {
        Value::String(s) => {
            let mut out: String = s
                .chars()
                .filter(|c| *c == '\n' || *c == '\t' || !is_ctrl(*c))
                .take(MAX_STR)
                .collect();
            if s.chars().count() > MAX_STR {
                out.push('…');
            }
            Value::String(out)
        }
        Value::Array(a) if depth < MAX_DEPTH => {
            Value::Array(a.iter().take(MAX_ARRAY).map(|x| sanitize_value(x, depth + 1)).collect())
        }
        Value::Object(m) if depth < MAX_DEPTH => Value::Object(
            m.iter()
                .take(MAX_ARRAY)
                .map(|(k, x)| (clean(k, 80), sanitize_value(x, depth + 1)))
                .collect(),
        ),
        Value::Array(_) | Value::Object(_) => Value::Null,
        other => other.clone(),
    }
}

fn dash(s: String) -> String {
    if s.is_empty() { "-".to_owned() } else { s }
}

fn dep_rows(list: Option<&Value>) -> Vec<Vec<String>> {
    let Some(arr) = list.and_then(Value::as_array) else {
        return Vec::new();
    };
    arr.iter()
        .take(MAX_DEPS)
        .filter_map(|x| {
            let x = dict(Some(x));
            let name = field(x.and_then(|m| m.get("name")), 80);
            if name.is_empty() {
                return None;
            }
            Some(vec![
                name,
                dash(field(x.and_then(|m| m.get("version")), 40)),
                dash(field(x.and_then(|m| m.get("license")), 80)),
            ])
        })
        .collect()
}

/// 파이썬 `str.splitlines()` 와 같은 줄 가름(끝의 빈 줄은 안 만든다).
fn splitlines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        if matches!(
            c,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        ) {
            out.push(&s[start..i]);
            let mut end = i + c.len_utf8();
            if c == '\r' && matches!(it.peek(), Some((_, '\n'))) {
                it.next();
                end += 1;
            }
            start = end;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

fn fmt_uptime(v: Option<f64>) -> String {
    match v {
        Some(s) if s.is_finite() => base::build::fmt_uptime(s),
        _ => "-".to_owned(),
    }
}

/// about 문서의 블록 목록. 절 차례(문서 §3.5): pytmux · 웹사이트 · 만든 사람 · 라이선스 · 의존성 라이선스.
///
/// `data` 는 `{"t":"content"}` 회신의 자료(`Null` 이면 서버 칸이 `-` 로 선다). 글은 **지금 로케일**로 짓는다.
pub fn doc(data: &Value, client: &ClientInfo) -> Vec<DocBlock> {
    let app = dict(data.get("app"));
    let srv = dict(data.get("server"));
    let app_f = |k: &str| field(app.and_then(|m| m.get(k)), MAX_FIELD);
    let srv_get = |k: &str| srv.and_then(|m| m.get(k));
    let mut b: Vec<DocBlock> = Vec::new();
    let head = |b: &mut Vec<DocBlock>, ko: &str| b.push(DocBlock::Heading(clean(t(ko), MAX_FIELD)));
    let kv = |b: &mut Vec<DocBlock>, ko: &str, val: String| {
        b.push(DocBlock::Kv { key: clean(t(ko), MAX_FIELD), value: dash(clean(&val, MAX_FIELD)) })
    };

    // 1. pytmux
    head(&mut b, "pytmux");
    let build = if client.build.is_empty() { &client.version } else { &client.build };
    kv(&mut b, "클라이언트", build.clone());
    kv(&mut b, "클라이언트 버전", client.version.clone());
    kv(&mut b, "클라이언트 업타임", fmt_uptime(client.uptime));
    kv(&mut b, "서버 버전", field(srv_get("version"), MAX_FIELD));
    kv(&mut b, "서버 업타임", fmt_uptime(srv_get("uptime").and_then(Value::as_f64)));
    kv(&mut b, "서버 pid", field(srv_get("pid"), MAX_FIELD));
    kv(&mut b, "서버 파이썬", field(srv_get("python"), MAX_FIELD));
    kv(&mut b, "서버 OS", field(srv_get("platform"), MAX_FIELD));
    b.push(DocBlock::Blank);
    // 2. 웹사이트
    head(&mut b, "웹사이트");
    b.push(DocBlock::Link { text: clean(t("웹사이트"), MAX_FIELD), url: app_f("website") });
    b.push(DocBlock::Link { text: clean(t("소스 저장소"), MAX_FIELD), url: app_f("source") });
    b.push(DocBlock::Blank);
    // 3. 만든 사람
    head(&mut b, "만든 사람");
    kv(&mut b, "이름", app_f("author"));
    let mail = app_f("email");
    b.push(DocBlock::Link {
        text: clean(t("이메일"), MAX_FIELD),
        url: if mail.is_empty() { String::new() } else { format!("mailto:{mail}") },
    });
    b.push(DocBlock::Blank);
    // 4. 라이선스
    head(&mut b, "라이선스");
    kv(&mut b, "라이선스", app_f("license"));
    kv(&mut b, "저작권", app_f("copyright"));
    b.push(DocBlock::Blank);
    let lt: String = match app.and_then(|m| m.get("license_text")).and_then(Value::as_str) {
        Some(s) => s.chars().take(MAX_LICENSE_CHARS).collect(),
        None => String::new(),
    };
    for ln in splitlines(&lt) {
        b.push(DocBlock::Text(clean(ln, MAX_LICENSE_LINE)));
    }
    b.push(DocBlock::Blank);
    // 5. 의존성 라이선스
    head(&mut b, "의존성 라이선스");
    let cols: Vec<String> = ["이름", "판", "라이선스"].iter().map(|k| clean(t(k), MAX_FIELD)).collect();
    b.push(DocBlock::Text(clean(t("서버(파이썬)"), MAX_FIELD)));
    b.push(DocBlock::Table { cols: cols.clone(), rows: dep_rows(data.get("deps")) });
    if !client.deps.is_empty() {
        b.push(DocBlock::Blank);
        b.push(DocBlock::Text(clean(t("이 클라이언트"), MAX_FIELD)));
        let rows = client
            .deps
            .iter()
            .map(|d| {
                vec![
                    dash(clean(&d.name, 80)),
                    dash(clean(&d.version, 40)),
                    dash(clean(&d.license, 80)),
                ]
            })
            .collect();
        b.push(DocBlock::Table { cols, rows });
        if let Some(note) = &client.deps_note {
            b.push(DocBlock::Text(clean(note, MAX_FIELD)));
        }
    }
    b
}

// ── 뷰가 쓰는 것: 키 표 · 스크롤 · 접기(pytmux-748) ───────────────────────────────────

/// 콘텐츠 패널 안의 키가 하는 일(정본 `clientcontent.CONTENT_KEYS` 의 동작 열).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ContentAction {
    /// ±줄.
    Line(i64),
    /// ±쪽(한 쪽 = 뷰포트 높이 - 1, 최소 1).
    Page(i64),
    Top,
    Bottom,
    /// 탭 닫기(`kill-window`).
    Close,
}

/// 마우스 휠 한 칸의 줄 수(정본 `WHEEL_LINES`).
pub const WHEEL_LINES: i64 = 3;
/// 탭 띠·스위처 표식 글자(정본 `CONTENT_GLYPH` — GUI 는 이것을 그림으로 그린다).
pub const CONTENT_GLYPH: &str = "i";

/// 키 표 — 정본 `CONTENT_KEYS` 와 같은 이름(Textual `event.key`/`character`)·같은 동작.
/// `tests/content_keys_conformance.rs` 가 정본 생성기(`client/scripts/gen_content_keys.py`)의
/// 픽스처와 전수로 맞댄다.
pub const CONTENT_KEYS: &[(&str, ContentAction)] = &[
    ("up", ContentAction::Line(-1)),
    ("k", ContentAction::Line(-1)),
    ("down", ContentAction::Line(1)),
    ("j", ContentAction::Line(1)),
    ("pageup", ContentAction::Page(-1)),
    ("b", ContentAction::Page(-1)),
    ("pagedown", ContentAction::Page(1)),
    ("space", ContentAction::Page(1)),
    ("home", ContentAction::Top),
    ("g", ContentAction::Top),
    ("end", ContentAction::Bottom),
    ("G", ContentAction::Bottom),
    ("q", ContentAction::Close),
];

/// 눌린 키의 정본식 이름. 수정키(ctrl·alt)가 실리면 `None`(정본도 `ctrl+k` 는 표에 없다).
pub fn key_name(key: base::Key, mods: base::Mods) -> Option<String> {
    use base::Key;
    if mods.ctrl || mods.alt {
        return None;
    }
    Some(match key {
        Key::Up => "up".to_owned(),
        Key::Down => "down".to_owned(),
        Key::PageUp => "pageup".to_owned(),
        Key::PageDown => "pagedown".to_owned(),
        Key::Home => "home".to_owned(),
        Key::End => "end".to_owned(),
        Key::Char(' ') => "space".to_owned(),
        Key::Char(c) => c.to_string(),
        _ => return None,
    })
}

/// 키 → 동작. **표에 없으면 `None`** — 호출부는 그 키를 **삼킨다**(서버로 안 보낸다).
pub fn key_action(key: base::Key, mods: base::Mods) -> Option<ContentAction> {
    let name = key_name(key, mods)?;
    CONTENT_KEYS.iter().find(|(n, _)| *n == name).map(|(_, a)| *a)
}

/// 이 클라가 그릴 줄 아는 kind 인가(모르면 폴백 셀을 보통 패널처럼 그린다).
pub fn known_kind(kind: &str) -> bool {
    kind == KIND_ABOUT || kind == KIND_RELEASE_NOTE
}

/// kind 에 맞는 문서 지음새를 고른다(정본 `clientcontent.DOC_BUILDERS`). 모르는 kind 는 빈 목록.
pub fn doc_for(kind: &str, data: &Value, client: &ClientInfo) -> Vec<DocBlock> {
    match kind {
        KIND_ABOUT => doc(data, client),
        KIND_RELEASE_NOTE => release_notes_doc(data),
        _ => Vec::new(),
    }
}

/// 스크롤 동작을 적용한 새 자리(정본 `ContentState.apply`). `rows` = 뷰포트 높이, `total` = 접은 줄 수.
/// `Close` 는 자리를 안 바꾼다(호출부가 탭을 닫는다).
pub fn apply_scroll(action: ContentAction, scroll: usize, rows: usize, total: usize) -> usize {
    let rows = rows.max(1);
    let max = total.saturating_sub(rows);
    let next: i64 = match action {
        ContentAction::Line(n) => scroll as i64 + n,
        ContentAction::Page(n) => scroll as i64 + n * (rows as i64 - 1).max(1),
        ContentAction::Top => 0,
        ContentAction::Bottom => max as i64,
        ContentAction::Close => scroll as i64,
    };
    next.clamp(0, max as i64) as usize
}

/// 접은 줄의 조각 역할.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    Heading,
    Key,
    Value,
    Text,
    Link,
    Th,
    Td,
    Dim,
}

/// 줄의 한 조각 — 글·역할·(링크면) 주소.
#[derive(Debug, Clone, PartialEq)]
pub struct Seg {
    pub text: String,
    pub role: Role,
    pub url: Option<String>,
}

/// 접은 줄 하나.
pub type DocLine = Vec<Seg>;

fn cells(s: &str) -> usize {
    s.chars().map(crate::compose::char_advance).sum()
}

fn seg(text: impl Into<String>, role: Role) -> Seg {
    Seg { text: text.into(), role, url: None }
}

fn pad(s: &str, width: usize) -> String {
    format!("{s}{}", " ".repeat(width.saturating_sub(cells(s))))
}

fn trunc(s: &str, width: usize) -> String {
    if cells(s) <= width {
        return s.to_owned();
    }
    let mut out = String::new();
    let mut w = 0;
    for ch in s.chars() {
        let cw = crate::compose::char_advance(ch);
        if w + cw > width.saturating_sub(1) {
            break;
        }
        out.push(ch);
        w += cw;
    }
    out.push('…');
    out
}

fn wrap(text: &str, width: usize) -> Vec<String> {
    let width = width.max(1);
    if cells(text) <= width {
        return vec![text.to_owned()];
    }
    let mut out: Vec<String> = Vec::new();
    let (mut cur, mut curw) = (String::new(), 0usize);
    // 공백 덩어리·낱말 덩어리로 쪼갠다.
    let mut toks: Vec<String> = Vec::new();
    let mut sp: Option<bool> = None;
    for ch in text.chars() {
        let s = ch == ' ';
        match (sp, toks.last_mut()) {
            (Some(prev), Some(last)) if prev == s => last.push(ch),
            _ => toks.push(ch.to_string()),
        }
        sp = Some(s);
    }
    for tok in toks {
        let mut tok = tok;
        let tw = cells(&tok);
        if curw + tw <= width {
            cur.push_str(&tok);
            curw += tw;
            continue;
        }
        if tok.trim().is_empty() {
            continue;
        }
        if !cur.trim().is_empty() {
            out.push(cur.trim_end().to_owned());
        }
        cur.clear();
        curw = 0;
        while cells(&tok) > width {
            let (mut piece, mut pw) = (String::new(), 0usize);
            let mut cut = tok.len();
            for (i, ch) in tok.char_indices() {
                let cw = crate::compose::char_advance(ch);
                if pw + cw > width {
                    cut = i;
                    break;
                }
                piece.push(ch);
                pw += cw;
            }
            if piece.is_empty() {
                break; // 한 글자가 폭보다 넓다 — 무한 루프 방지
            }
            out.push(piece);
            tok = tok[cut..].to_owned();
        }
        curw = cells(&tok);
        cur = tok;
    }
    if !cur.trim().is_empty() || out.is_empty() {
        out.push(cur.trim_end().to_owned());
    }
    out
}

/// 블록 목록 → 줄 목록(셀 폭 `width` 로 접는다). GUI 는 이 줄마다 한 줄 높이를 준다 —
/// 그래서 키의 «한 줄·한 쪽»이 정본과 같은 단위가 된다.
pub fn fold(blocks: &[DocBlock], width: usize) -> Vec<DocLine> {
    let width = width.max(8);
    let mut lines: Vec<DocLine> = Vec::new();
    let mut i = 0;
    while i < blocks.len() {
        let b = &blocks[i];
        i += 1;
        match b {
            DocBlock::Heading(t) => lines.push(vec![seg(format!("# {t}"), Role::Heading)]),
            DocBlock::Blank => lines.push(Vec::new()),
            DocBlock::Text(t) => {
                for ln in wrap(t, width) {
                    lines.push(vec![seg(ln, Role::Text)]);
                }
            }
            DocBlock::Kv { .. } => {
                let mut run: Vec<(&String, &String)> = Vec::new();
                if let DocBlock::Kv { key, value } = b {
                    run.push((key, value));
                }
                while let Some(DocBlock::Kv { key, value }) = blocks.get(i) {
                    run.push((key, value));
                    i += 1;
                }
                let kw = run.iter().map(|(k, _)| cells(k)).max().unwrap_or(0).min((width / 3).max(4));
                for (k, v) in run {
                    let key = trunc(k, kw);
                    for (j, val) in wrap(v, (width.saturating_sub(kw + 2)).max(4)).into_iter().enumerate() {
                        let head = format!("{}  ", pad(if j == 0 { &key } else { "" }, kw));
                        lines.push(vec![seg(head, Role::Key), seg(val, Role::Value)]);
                    }
                }
            }
            DocBlock::Link { text, url } => {
                let head = if text.is_empty() { String::new() } else { format!("{}  ", pad(text, 12)) };
                let shown = trunc(url, width.saturating_sub(cells(&head)).max(4));
                lines.push(vec![
                    seg(head, Role::Key),
                    Seg { text: shown, role: Role::Link, url: Some(url.clone()) },
                ]);
            }
            DocBlock::Table { cols, rows } => lines.extend(fold_table(cols, rows, width)),
        }
    }
    lines
}

fn fold_table(cols: &[String], rows: &[Vec<String>], width: usize) -> Vec<DocLine> {
    let k = rows.iter().map(Vec::len).chain(std::iter::once(cols.len())).max().unwrap_or(0);
    if k == 0 {
        return Vec::new();
    }
    let fit = |r: &[String]| -> Vec<String> {
        let mut v = r.to_vec();
        v.resize(k, String::new());
        v
    };
    let cols = fit(cols);
    let rows: Vec<Vec<String>> = rows.iter().map(|r| fit(r)).collect();
    let mut ws: Vec<usize> = (0..k)
        .map(|c| rows.iter().map(|r| cells(&r[c])).chain(std::iter::once(cells(&cols[c]))).max().unwrap_or(0))
        .collect();
    let gap = 2usize;
    let budget = width.saturating_sub(gap * (k - 1)).max(k);
    while ws.iter().sum::<usize>() > budget {
        let m = (0..k).max_by_key(|&c| (ws[c], std::cmp::Reverse(c))).unwrap_or(0);
        if ws[m] <= 3 {
            break;
        }
        ws[m] -= 1;
    }
    let line = |cells_: &[String], role: Role| -> DocLine {
        cells_
            .iter()
            .enumerate()
            .map(|(c, txt)| {
                seg(format!("{}{}", pad(&trunc(txt, ws[c]), ws[c]), if c < k - 1 { " ".repeat(gap) } else { String::new() }), role)
            })
            .collect()
    };
    let mut out = vec![line(&cols, Role::Th)];
    out.push(vec![seg("─".repeat(width.min(ws.iter().sum::<usize>() + gap * (k - 1))), Role::Dim)]);
    out.extend(rows.iter().map(|r| line(r, Role::Td)));
    out
}

#[cfg(test)]
#[path = "content_tests.rs"]
mod tests;

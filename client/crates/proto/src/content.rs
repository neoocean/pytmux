//! 콘텐츠 탭(셸 없는 탭)의 와이어 보조와 **문서 지음새** — `about`(pytmux-746) · `release-note`(pytmux-843).
//!
//! 설계 정본 = 트래커 문서 `pytmux/info-tab-scenario-2026-12-05` §3.4(와이어)·§3.5(문서 모형).
//! 두 문서는 **마크다운 텍스트**로 짓고(pytmux-844) 한정 마크다운 규칙([`fold_md`])으로 접는다.
//! 문서 짓는 규칙의 권위는 정본 `pytmuxlib/about.py` 의 `doc()` 이고 [`doc`] 이 **같은 글**을 짓는다.
//! `tests/about_conformance.rs` 가 정본 생성기(`client/scripts/gen_about.py`)의 픽스처와 맞댄다.
//! 릴리스 노트는 정본 `pytmuxlib/releasenotes.py` 의 `doc()` 이 권위이고 [`release_notes_doc`] 이 같은
//! 글을 짓는다(`tests/release_notes_conformance.rs`). 접기 규칙의 권위는 정본 `pytmuxlib/mdtext.py` 다
//! (`tests/markdown_conformance.rs`). 뷰는 kind 를 몰라도 되게 [`doc_for`] 한 자리로 고른다.
//!
//! # 뷰는 얇게
//!
//! 뷰(`gui`)는 여기서 받은 접은 줄([`DocLine`])을 **그리기만** 한다. 서버 자료의 해독·거르기·절 차례·
//! 마크다운 해석이 전부 여기 있다(계층 게이트 — 뷰가 문서 모양을 알면 두 클라가 갈린다).
//!
//! # 불신 입력
//!
//! `{"t":"content"}` 의 `data` 는 원격 상류가 보낸 것일 수 있다. [`sanitize_data`] 가 크기·깊이·제어문자를
//! 걸러 상태에 넣고, [`doc`] 은 그 위에서 칸마다 다시 거르고 escape 한다(정본 `about.clean` 과 같은 규칙).
//! 서버가 준 마크다운(릴리스 노트 `md`)은 한 줄로 접고 거른 뒤에만 싣는다 — HTML 은 해석하지 않고,
//! 링크는 보이기·누르기만 한다.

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
const RN_MAX_DEPTH: usize = 3;
const RN_MAX_LINKS: usize = 8;
const RN_MAX_NOTES: usize = 20;
const RN_MAX_TEXT: usize = 4000;
const RN_MAX_MD: usize = 8000;
const RN_MAX_LABEL: usize = 120;
const RN_MAX_URL: usize = 500;

fn list(v: Option<&Value>) -> &[Value] {
    v.and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

/// 불신 depth — 정수(불 제외)만, `0..=RN_MAX_DEPTH` 로 자른다. 그 밖은 0(정본 `releasenotes._depth`).
fn item_depth(v: Option<&Value>) -> usize {
    match v {
        Some(Value::Number(n)) => match (n.as_i64(), n.as_u64()) {
            (Some(i), _) => i.clamp(0, RN_MAX_DEPTH as i64) as usize,
            (None, Some(_)) => RN_MAX_DEPTH,
            _ => 0, // 실수 — 정본도 int 만 받는다
        },
        _ => 0,
    }
}

/// 주소 → 자동 링크(`<url>`), 링크가 못 되면 평문(정본 `releasenotes._link_md`).
fn link_md(url: &str) -> String {
    if autolink_ok(url) { format!("<{url}>") } else { escape(url) }
}

/// 서버가 준 마크다운(불신 — 한 줄로 · 제어문자 제거 · 상한) — 없으면 평문을 escape(정본 `_md_or_text`).
fn md_or_text(md: Option<&Value>, text: Option<&Value>, limit: usize) -> String {
    match md {
        Some(Value::String(s)) if !py_strip(s).is_empty() => clean(&one_line(s), RN_MAX_MD),
        _ => escape(&field(text, limit)),
    }
}

fn join_lines(md: &[String]) -> String {
    let mut s = md.join("\n");
    s.push('\n');
    s
}

/// 릴리스 노트 문서 — **마크다운 텍스트**(pytmux-844). 판마다 `# 날짜  이름표` 제목 · 내려받기 줄
/// (`이름 <주소>`) · 항목(`-`, 중첩은 두 칸씩) · 덧말, 판 사이 빈 줄. 차례는 **자료 그대로**다(서버가
/// 최신이 위로 정렬해 보낸다). 판이 없으면 안내 한 줄과 사이트 줄. 정본 `pytmuxlib/releasenotes.py::doc`
/// 과 같은 글을 낸다. 항목·덧말은 서버가 준 마크다운(`md` · `notes_md`)이 있으면 그것을, 없으면 평문을 쓴다.
pub fn release_notes_doc(data: &Value) -> String {
    let mut md: Vec<String> = Vec::new();
    let versions = list(data.get("versions"));
    let site = match field(data.get("site"), RN_MAX_URL) {
        s if s.is_empty() => RELEASE_NOTES_SITE.to_owned(),
        s => s,
    };
    if versions.is_empty() {
        md.push(escape(&clean(t("릴리스 노트를 찾지 못했습니다"), MAX_FIELD)));
        md.push(format!("{} {}", escape(&clean(t("웹에서 보기"), MAX_FIELD)), link_md(&site)));
        return join_lines(&md);
    }
    for (i, v) in versions.iter().take(RN_MAX_VERSIONS).enumerate() {
        let v = dict(Some(v));
        let get = |k: &str| v.and_then(|m| m.get(k));
        if i > 0 {
            md.push(String::new());
        }
        let date = field(get("date"), 20);
        let label = field(get("label"), RN_MAX_LABEL);
        md.push(format!("# {}", escape(&if label.is_empty() { date } else { format!("{date}  {label}") })));
        for ln in list(get("links")).iter().take(RN_MAX_LINKS) {
            let ln = dict(Some(ln));
            let text = field(ln.and_then(|m| m.get("text")), RN_MAX_LABEL);
            let url = field(ln.and_then(|m| m.get("url")), RN_MAX_URL);
            let head = if text.is_empty() { String::new() } else { format!("{} ", escape(&text)) };
            md.push(format!("{head}{}", link_md(&url)));
        }
        for it in list(get("items")).iter().take(RN_MAX_ITEMS) {
            let it = dict(Some(it));
            let get = |k: &str| it.and_then(|m| m.get(k));
            let body = md_or_text(get("md"), get("text"), RN_MAX_TEXT);
            md.push(format!("{}- {body}", "  ".repeat(item_depth(get("depth")))));
        }
        let notes_md = list(get("notes_md"));
        for (j, n) in list(get("notes")).iter().take(RN_MAX_NOTES).enumerate() {
            md.push(md_or_text(notes_md.get(j), Some(n), RN_MAX_TEXT));
        }
    }
    join_lines(&md)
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

/// 의존성 표의 줄 — 이름이 빈 줄은 버리고 빈 판·라이선스는 `-`(정본 `about._dep_rows`).
fn dep_rows<'a>(rows: impl Iterator<Item = [String; 3]> + 'a) -> impl Iterator<Item = [String; 3]> + 'a {
    rows.take(MAX_DEPS).filter_map(|[name, version, license]| {
        let name = clean(&name, 80);
        (!name.is_empty()).then(|| [name, dash(clean(&version, 40)), dash(clean(&license, 80))])
    })
}

fn json_deps(list: Option<&Value>) -> Vec<[String; 3]> {
    let Some(arr) = list.and_then(Value::as_array) else {
        return Vec::new();
    };
    let raw = arr.iter().map(|x| {
        let x = dict(Some(x));
        ["name", "version", "license"].map(|k| scalar_text(x.and_then(|m| m.get(k))))
    });
    dep_rows(raw).collect()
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

/// about 문서 — **마크다운 텍스트**(pytmux-844 · 그리기는 [`fold_md`]). 절 차례(문서 §3.5): pytmux ·
/// 웹사이트 · 만든 사람 · 라이선스 · 의존성 라이선스. 이름·값 줄은 머리 없는 표, 주소는 자동 링크,
/// 라이선스 본문은 코드 블록이다. 정본 `pytmuxlib/about.py::doc` 과 같은 글을 낸다.
///
/// `data` 는 `{"t":"content"}` 회신의 자료(`Null` 이면 서버 칸이 `-` 로 선다). 글은 **지음 로케일**로 짓는다.
/// «이 클라이언트» 표와 그 밑의 한 줄(`deps_note`)은 클라 고유라 정본에 없다 — 공통 절 **뒤에** 붙는다.
pub fn doc(data: &Value, client: &ClientInfo) -> String {
    let app = dict(data.get("app"));
    let srv = dict(data.get("server"));
    let app_get = |k: &str| scalar_text(app.and_then(|m| m.get(k)));
    let srv_get = |k: &str| srv.and_then(|m| m.get(k));
    let tc = |ko: &str| escape(&clean(t(ko), MAX_FIELD));
    let val = |x: &str| escape(&dash(clean(x, MAX_FIELD)));
    let link = |url: &str| {
        let url = clean(url, MAX_FIELD);
        if autolink_ok(&url) { format!("<{url}>") } else { escape(&dash(url)) }
    };
    let mut md: Vec<String> = Vec::new();
    let head = |md: &mut Vec<String>, ko: &str| md.push(format!("# {}", tc(ko)));
    let table = |md: &mut Vec<String>, rows: &[(&str, String)]| {
        md.push("| | |".to_owned());
        md.push("|---|---|".to_owned());
        for (k, v) in rows {
            md.push(format!("| {} | {v} |", tc(k)));
        }
    };

    // 1. pytmux
    head(&mut md, "pytmux");
    let build = if client.build.is_empty() { &client.version } else { &client.build };
    table(
        &mut md,
        &[
            ("클라이언트", val(build)),
            ("클라이언트 버전", val(&client.version)),
            ("클라이언트 업타임", val(&fmt_uptime(client.uptime))),
            ("서버 버전", val(&scalar_text(srv_get("version")))),
            ("서버 업타임", val(&fmt_uptime(srv_get("uptime").and_then(Value::as_f64)))),
            ("서버 pid", val(&scalar_text(srv_get("pid")))),
            ("서버 파이썬", val(&scalar_text(srv_get("python")))),
            ("서버 OS", val(&scalar_text(srv_get("platform")))),
        ],
    );
    md.push(String::new());
    // 2. 웹사이트
    head(&mut md, "웹사이트");
    table(&mut md, &[("웹사이트", link(&app_get("website"))), ("소스 저장소", link(&app_get("source")))]);
    md.push(String::new());
    // 3. 만든 사람
    head(&mut md, "만든 사람");
    let mail = clean(&app_get("email"), MAX_FIELD);
    let mail = if mail.is_empty() { mail } else { format!("mailto:{mail}") };
    table(&mut md, &[("이름", val(&app_get("author"))), ("이메일", link(&mail))]);
    md.push(String::new());
    // 4. 라이선스
    head(&mut md, "라이선스");
    table(&mut md, &[("라이선스", val(&app_get("license"))), ("저작권", val(&app_get("copyright")))]);
    md.push(String::new());
    let lt: String = match app.and_then(|m| m.get("license_text")).and_then(Value::as_str) {
        Some(s) => s.chars().take(MAX_LICENSE_CHARS).collect(),
        None => String::new(),
    };
    if !py_strip(&lt).is_empty() {
        md.push("```".to_owned());
        md.extend(splitlines(&lt).into_iter().map(|ln| code_line(&clean(ln, MAX_LICENSE_LINE))));
        md.push("```".to_owned());
        md.push(String::new());
    }
    // 5. 의존성 라이선스
    head(&mut md, "의존성 라이선스");
    let cols = ["이름", "판", "라이선스"].map(tc).join(" | ");
    let dep_table = |md: &mut Vec<String>, rows: Vec<[String; 3]>| {
        md.push(format!("| {cols} |"));
        md.push("|---|---|---|".to_owned());
        for r in rows {
            md.push(format!("| {} |", r.map(|x| escape(&x)).join(" | ")));
        }
    };
    md.push(tc("서버(파이썬)"));
    dep_table(&mut md, json_deps(data.get("deps")));
    if !client.deps.is_empty() {
        md.push(String::new());
        md.push(tc("이 클라이언트"));
        let rows = client.deps.iter().map(|d| [d.name.clone(), d.version.clone(), d.license.clone()]);
        dep_table(&mut md, dep_rows(rows).collect());
        if let Some(note) = &client.deps_note {
            md.push(escape(&clean(note, MAX_FIELD)));
        }
    }
    join_lines(&md)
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

/// kind 에 맞는 문서(마크다운)를 짓는다(정본 `clientcontent.DOC_BUILDERS`). 모르는 kind 는 빈 글.
pub fn doc_for(kind: &str, data: &Value, client: &ClientInfo) -> String {
    match kind {
        KIND_ABOUT => doc(data, client),
        KIND_RELEASE_NOTE => release_notes_doc(data),
        _ => String::new(),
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

/// 접은 줄의 조각 역할(정본 `mdtext.fold` 의 역할 이름 — [`Role::name`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    Heading,
    Text,
    /// `**굵게**`.
    Bold,
    /// 줄 안 `` `코드` ``.
    Code,
    /// 코드 블록(```` ``` ````) 안의 줄.
    Pre,
    Link,
    /// 머리 없는 표의 첫 칸(이름 칸).
    Key,
    /// 머리 없는 표의 나머지 칸.
    Value,
    Th,
    Td,
    Dim,
}

impl Role {
    /// 정본의 역할 이름(`"heading"` · `"bold"` …) — 적합성 시험이 픽스처와 맞댄다.
    pub fn name(self) -> &'static str {
        match self {
            Role::Heading => "heading",
            Role::Text => "text",
            Role::Bold => "bold",
            Role::Code => "code",
            Role::Pre => "pre",
            Role::Link => "link",
            Role::Key => "key",
            Role::Value => "value",
            Role::Th => "th",
            Role::Td => "td",
            Role::Dim => "dim",
        }
    }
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

// ── 한정 마크다운(pytmux-844) — 정본 `pytmuxlib/mdtext.py` 를 한 줄 한 줄 옮긴다 ──────────────
//
// 문법(정본 머리말과 같다): 줄 단위 블록 — `# 제목`(1~6) · 빈 줄 · `---`/`***`/`___` 구분선 ·
// `- 목록`(`*`·`+` · 앞 공백 두 칸이 한 단계 · 최대 3) · `|` 줄 묶음 + 둘째 줄 `|---|` 이면 표(머리 칸이
// 전부 비면 머리 없는 표) · 첫 칸의 ```` ``` ```` 로 여닫는 코드 블록 · 나머지는 문단.
// 줄 안 — `**굵게**` · `` `코드` `` · `[글](주소)` · `<https://…>`(`http:`·`mailto:` 도) · `\` escape.
//
// ⚠ 파이썬 글자열 색인은 **글자** 단위다 — 여기서도 `Vec<char>` 위에서 센다(바이트 오프셋 아님).
// 적합성 = `tests/markdown_conformance.rs` ↔ `client/scripts/gen_about.py` 의 `markdown.json`.

/// 소스 줄 상한(불신 입력 · 정본 `MAX_LINES`).
pub const MD_MAX_LINES: usize = 20_000;
/// 소스 글자 상한(정본 `MAX_CHARS`).
pub const MD_MAX_CHARS: usize = 4 << 20;
/// 목록 들여쓰기 단계 상한(정본 `MAX_DEPTH`).
const MD_MAX_DEPTH: usize = 3;
/// 표 칸 사이(정본 `_GAP`).
const GAP: usize = 2;
const ESCAPABLE: &str = "\\`*[]<>|#-+_";
const SCHEMES: [&str; 3] = ["https://", "http://", "mailto:"];

/// 필드 하나를 한 줄로 — 줄바꿈·탭이 블록 문법을 만들지 못하게 공백으로(정본 `one_line`).
pub fn one_line(s: &str) -> String {
    s.chars().map(|c| if matches!(c, '\r' | '\n' | '\t') { ' ' } else { c }).collect()
}

/// 평문 → 마크다운 글자 그대로(정본 `escape`). 줄 안 표식과, 줄머리에서 블록이 될 수 있는 글자를 막는다.
pub fn escape(s: &str) -> String {
    let mut r = String::new();
    for ch in one_line(s).chars() {
        if "\\`*[]<>|".contains(ch) {
            r.push('\\');
        }
        r.push(ch);
    }
    // 줄머리 = 앞 공백 뒤 첫 글자(`  - x` 도 목록, `  ---` 도 구분선이 된다 — 정본과 같다).
    let k = r.len() - r.trim_start_matches(' ').len();
    if r[k..].starts_with(['#', '-', '+', '_']) {
        r.insert(k, '\\');
    }
    r
}

/// `<url>` 로 써도 링크로 읽히나(정본 `autolink_ok`).
pub fn autolink_ok(url: &str) -> bool {
    SCHEMES.iter().any(|p| url.starts_with(p)) && url_ok(url)
}

/// 코드 블록 안에 넣을 줄 — 첫 칸의 ```` ``` ```` 가 블록을 닫지 못하게 한 칸 민다(정본 `code_line`).
pub fn code_line(s: &str) -> String {
    let s = one_line(s);
    if s.starts_with("```") { format!(" {s}") } else { s }
}

/// 파이썬 `str.isspace()` — 유니코드 White_Space 에 더해 `\x1c`~`\x1f` 도 공백이다.
fn py_isspace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// 파이썬 `str.strip()`(인자 없음).
fn py_strip(s: &str) -> &str {
    s.trim_matches(py_isspace)
}

fn url_ok(u: &str) -> bool {
    !u.is_empty() && !u.chars().any(|c| py_isspace(c) || "<>()".contains(c))
}

/// 파이썬 `s.find(pat, from)` — 글자 색인. 없으면 `None`.
fn find_at(s: &[char], pat: &[char], from: usize) -> Option<usize> {
    if s.len() < pat.len() {
        return None;
    }
    (from..=s.len() - pat.len()).find(|&i| s[i..].starts_with(pat))
}

fn collect(s: &[char]) -> String {
    s.iter().collect()
}

fn unescape(s: &[char]) -> String {
    let mut out = String::new();
    let mut i = 0;
    while i < s.len() {
        if s[i] == '\\' && i + 1 < s.len() && ESCAPABLE.contains(s[i + 1]) {
            out.push(s[i + 1]);
            i += 2;
            continue;
        }
        out.push(s[i]);
        i += 1;
    }
    out
}

fn seg(text: impl Into<String>, role: Role) -> Seg {
    Seg { text: text.into(), role, url: None }
}

fn link_seg(text: String, url: String) -> Seg {
    Seg { text, role: Role::Link, url: Some(url) }
}

fn flush(out: &mut Vec<Seg>, buf: &mut String, bold: bool, base: Role) {
    if !buf.is_empty() {
        let role = if bold && base != Role::Th { Role::Bold } else { base };
        out.push(seg(std::mem::take(buf), role));
    }
}

/// 한 줄 → 조각(정본 `inline`). 역할: `base` · bold · code · link.
pub fn inline(s: &str, base: Role) -> Vec<Seg> {
    let s: Vec<char> = s.chars().collect();
    let n = s.len();
    let (mut out, mut buf, mut bold, mut i) = (Vec::new(), String::new(), false, 0usize);
    while i < n {
        let c = s[i];
        if c == '\\' && i + 1 < n && ESCAPABLE.contains(s[i + 1]) {
            buf.push(s[i + 1]);
            i += 2;
            continue;
        }
        if c == '`'
            && let Some(j) = find_at(&s, &['`'], i + 1)
        {
            flush(&mut out, &mut buf, bold, base);
            if j > i + 1 {
                out.push(seg(collect(&s[i + 1..j]), Role::Code));
            }
            i = j + 1;
            continue;
        }
        if c == '*' && s[i..].starts_with(&['*', '*']) {
            if bold {
                flush(&mut out, &mut buf, bold, base);
                bold = false;
                i += 2;
                continue;
            }
            if find_at(&s, &['*', '*'], i + 2).is_some() {
                flush(&mut out, &mut buf, bold, base);
                bold = true;
                i += 2;
                continue;
            }
        }
        if c == '[' {
            let mut k = i + 1;
            while k < n && s[k] != ']' {
                k += if s[k] == '\\' && k + 1 < n { 2 } else { 1 };
            }
            if k + 1 < n
                && s[k] == ']'
                && s[k + 1] == '('
                && let Some(e) = find_at(&s, &[')'], k + 2)
            {
                let url = collect(&s[k + 2..e]);
                if url_ok(&url) {
                    flush(&mut out, &mut buf, bold, base);
                    let mut text = unescape(&s[i + 1..k]);
                    if text.is_empty() {
                        text = url.clone();
                    }
                    out.push(link_seg(text, url));
                    i = e + 1;
                    continue;
                }
            }
        }
        if c == '<'
            && let Some(e) = find_at(&s, &['>'], i + 1)
        {
            let url = collect(&s[i + 1..e]);
            if autolink_ok(&url) {
                flush(&mut out, &mut buf, bold, base);
                out.push(link_seg(url.clone(), url));
                i = e + 1;
                continue;
            }
        }
        buf.push(c);
        i += 1;
    }
    flush(&mut out, &mut buf, bold, base);
    out
}

/// 줄 안 표식을 걷어 낸 글(정본 `plain`).
pub fn plain(s: &str) -> String {
    inline(s, Role::Text).into_iter().map(|x| x.text).collect()
}

fn cells(s: &str) -> usize {
    s.chars().map(crate::compose::char_advance).sum()
}

fn spans_cells(spans: &[Seg]) -> usize {
    spans.iter().map(|x| cells(&x.text)).sum()
}

/// 이웃한 같은 (역할, 주소) 조각을 붙이고 빈 조각을 버린다(정본 `_merge`).
fn merge(line: Vec<Seg>) -> DocLine {
    let mut out: DocLine = Vec::new();
    for x in line {
        if x.text.is_empty() {
            continue;
        }
        match out.last_mut() {
            Some(last) if last.role == x.role && last.url == x.url => last.text.push_str(&x.text),
            _ => out.push(x),
        }
    }
    out
}

/// 조각 → 공백 덩어리·낱말 덩어리 토큰(정본 `_tokens`).
fn tokens(spans: &[Seg]) -> Vec<Seg> {
    let mut toks = Vec::new();
    for x in spans {
        let (mut cur, mut sp) = (String::new(), None::<bool>);
        for ch in x.text.chars() {
            let s = ch == ' ';
            if sp.is_some_and(|p| p != s) {
                toks.push(Seg { text: std::mem::take(&mut cur), role: x.role, url: x.url.clone() });
            }
            cur.push(ch);
            sp = Some(s);
        }
        if !cur.is_empty() {
            toks.push(Seg { text: cur, role: x.role, url: x.url.clone() });
        }
    }
    toks
}

fn blank(s: &str) -> bool {
    s.trim_matches(' ').is_empty()
}

/// 끝의 공백 조각을 떼고 마지막 조각의 꼬리 공백을 깎는다(정본 `_rstrip`).
fn rstrip(mut line: Vec<Seg>) -> Vec<Seg> {
    while let Some(last) = line.last_mut() {
        let s = last.text.trim_end_matches(' ');
        if !s.is_empty() {
            last.text = s.to_owned();
            break;
        }
        line.pop();
    }
    line
}

/// 앞에서 셀 폭 `avail` 만큼 — 한 글자도 안 들어가면 한 글자는 낸다(정본 `_cut`).
fn cut(text: &str, avail: usize) -> (String, String) {
    let mut w = 0;
    for (i, (b, ch)) in text.char_indices().enumerate() {
        let cw = crate::compose::char_advance(ch);
        if w + cw > avail {
            let at = if i > 0 { b } else { ch.len_utf8() };
            return (text[..at].to_owned(), text[at..].to_owned());
        }
        w += cw;
    }
    (text.to_owned(), String::new())
}

/// 조각 목록 → 접은 줄들(정본 `wrap`). 첫 줄 앞에 `prefix`(역할 text), 이어진 줄은 그 폭만큼 들여 쓴다.
fn wrap(spans: &[Seg], width: usize, prefix: &str) -> Vec<DocLine> {
    let lead = cells(prefix);
    let avail = width.saturating_sub(lead).max(1);
    let (mut rows, mut cur, mut curw): (Vec<Vec<Seg>>, Vec<Seg>, usize) = (Vec::new(), Vec::new(), 0);
    for tok in tokens(spans) {
        let mut tw = cells(&tok.text);
        if curw + tw <= avail {
            curw += tw;
            cur.push(tok);
            continue;
        }
        if blank(&tok.text) {
            continue;
        }
        if cur.iter().any(|x| !blank(&x.text)) {
            rows.push(std::mem::take(&mut cur));
        }
        cur.clear();
        curw = 0;
        let mut text = tok.text;
        while tw > avail {
            let (piece, rest) = cut(&text, avail);
            rows.push(vec![Seg { text: piece, role: tok.role, url: tok.url.clone() }]);
            text = rest;
            tw = cells(&text);
        }
        if !text.is_empty() {
            cur = vec![Seg { text, role: tok.role, url: tok.url }];
            curw = tw;
        }
    }
    if cur.iter().any(|x| !blank(&x.text)) || rows.is_empty() {
        rows.push(cur);
    }
    rows.into_iter()
        .enumerate()
        .map(|(j, row)| {
            let head = if j == 0 { prefix.to_owned() } else { " ".repeat(lead) };
            let mut line = if head.is_empty() { Vec::new() } else { vec![seg(head, Role::Text)] };
            line.extend(rstrip(row));
            merge(line)
        })
        .collect()
}

/// 조각을 셀 폭 `w` 로 — 넘치면 `w-1` 까지 담고 그 자리 역할로 «…»(정본 `_trunc_spans`).
fn trunc_spans(spans: &[Seg], w: usize) -> Vec<Seg> {
    if spans_cells(spans) <= w {
        return spans.to_vec();
    }
    let (mut out, mut used) = (Vec::new(), 0usize);
    for x in spans {
        let mut acc = String::new();
        for ch in x.text.chars() {
            let cw = crate::compose::char_advance(ch);
            if used + cw > w.saturating_sub(1) {
                acc.push('…');
                out.push(Seg { text: acc, role: x.role, url: x.url.clone() });
                return out;
            }
            acc.push(ch);
            used += cw;
        }
        out.push(Seg { text: acc, role: x.role, url: x.url.clone() });
    }
    out
}

/// 표 줄 → 칸들(정본 `_split_row`). `\|` 는 칸 안의 글자 `|`(코드 조각 안에서도 — GFM 과 같다).
fn split_row(line: &str) -> Vec<String> {
    let mut s: Vec<char> = py_strip(line).chars().collect();
    if s.first() == Some(&'|') {
        s.remove(0);
    }
    if s.ends_with(&['|']) && !s.ends_with(&['\\', '|']) {
        s.pop();
    }
    let (mut out, mut cur, mut i) = (Vec::new(), String::new(), 0usize);
    while i < s.len() {
        if s[i] == '\\' && i + 1 < s.len() {
            if s[i + 1] == '|' {
                cur.push('|');
            } else {
                cur.push(s[i]);
                cur.push(s[i + 1]);
            }
            i += 2;
            continue;
        }
        if s[i] == '|' {
            out.push(py_strip(&cur).to_owned());
            cur.clear();
        } else {
            cur.push(s[i]);
        }
        i += 1;
    }
    out.push(py_strip(&cur).to_owned());
    out
}

fn is_sep(line: &str) -> bool {
    split_row(line).iter().all(|c| {
        let c = c.trim_matches(':');
        !c.is_empty() && c.chars().all(|x| x == '-')
    })
}

fn fold_table(rows_src: &[&str], width: usize) -> Vec<DocLine> {
    let mut head = split_row(rows_src[0]);
    let mut body: Vec<Vec<String>> = rows_src[2..].iter().map(|r| split_row(r)).collect();
    let k = body.iter().map(Vec::len).chain([head.len()]).max().unwrap_or(1);
    head.resize(k, String::new());
    for r in &mut body {
        r.resize(k, String::new());
    }
    let headless = head.iter().all(String::is_empty);
    let base = |c: usize| match (headless, c) {
        (true, 0) => Role::Key,
        (true, _) => Role::Value,
        _ => Role::Td,
    };
    let hspans: Vec<Vec<Seg>> =
        head.iter().map(|h| if h.is_empty() { Vec::new() } else { vec![seg(plain(h), Role::Th)] }).collect();
    let bspans: Vec<Vec<Vec<Seg>>> =
        body.iter().map(|r| r.iter().enumerate().map(|(c, x)| inline(x, base(c))).collect()).collect();
    let mut ws: Vec<usize> = (0..k)
        .map(|c| {
            let h = if headless { 0 } else { cells(&plain(&head[c])) };
            bspans.iter().map(|r| spans_cells(&r[c])).chain([h]).max().unwrap_or(0)
        })
        .collect();
    let budget = (width as i64 - (GAP * (k - 1)) as i64).max(k as i64);
    while ws.iter().sum::<usize>() as i64 > budget {
        // 가장 넓은 칸 — 같으면 앞의 것(파이썬 `max` 와 같다).
        let m = (1..k).fold(0, |m, c| if ws[c] > ws[m] { c } else { m });
        if ws[m] <= 3 {
            break;
        }
        ws[m] -= 1;
    }
    let line = |row: &[Vec<Seg>], roles: &dyn Fn(usize) -> Role| -> DocLine {
        let mut segs = Vec::new();
        for (c, sp) in row.iter().enumerate() {
            let sp = trunc_spans(sp, ws[c]);
            let used = spans_cells(&sp);
            let pad = ws[c] as i64 - used as i64 + if c < k - 1 { GAP as i64 } else { 0 };
            segs.extend(sp);
            if pad > 0 {
                segs.push(seg(" ".repeat(pad as usize), roles(c)));
            }
        }
        merge(rstrip(segs))
    };
    let mut out = Vec::new();
    if !headless {
        out.push(line(&hspans, &|_| Role::Th));
        let rule = width.min(ws.iter().sum::<usize>() + GAP * (k - 1));
        out.push(vec![seg("─".repeat(rule), Role::Dim)]);
    }
    out.extend(bspans.iter().map(|r| line(r, &base)));
    out
}

/// `  - 글` → (단계, 글) — 목록이 아니면 `None`(정본 `_list_item`).
fn list_item(line: &str) -> Option<(usize, &str)> {
    let rest = line.trim_start_matches(' ');
    let depth = ((line.len() - rest.len()) / 2).min(MD_MAX_DEPTH);
    let mut cs = rest.chars();
    match (cs.next(), cs.next()) {
        (Some('-' | '*' | '+'), Some(' ')) => Some((depth, &rest[2..])),
        (Some('-' | '*' | '+'), None) => Some((depth, "")),
        _ => None,
    }
}

/// `# 글` → 글(정본 `_heading`). `#` 1~6 개 뒤에 공백이나 줄 끝이라야 한다.
fn heading(line: &str) -> Option<&str> {
    let rest = line.trim_start_matches('#');
    let n = line.len() - rest.len();
    ((1..=6).contains(&n) && (rest.is_empty() || rest.starts_with(' '))).then(|| rest.trim_matches(' '))
}

/// 목록 머리 — 맨 위는 `• `, 중첩은 두 칸씩 들여 `– `(정본 `bullet`).
fn bullet(depth: usize) -> String {
    format!("{}{}", "  ".repeat(depth), if depth == 0 { "• " } else { "– " })
}

/// 마크다운 → 줄 목록(셀 폭 `width` 로 접는다 · 정본 `mdtext.fold`). GUI 는 이 줄마다 한 줄 높이를 준다 —
/// 그래서 키의 «한 줄·한 쪽»이 정본과 같은 단위가 된다.
pub fn fold_md(md: &str, width: usize) -> Vec<DocLine> {
    let width = width.max(8);
    let md = match md.char_indices().nth(MD_MAX_CHARS) {
        Some((b, _)) => &md[..b],
        None => md,
    };
    let md = md.replace("\r\n", "\n");
    let mut src: Vec<&str> = md.split('\n').collect();
    if src.last() == Some(&"") {
        src.pop(); // 끝 줄바꿈은 빈 줄이 아니다
    }
    src.truncate(MD_MAX_LINES);
    let n = src.len();
    let mut lines: Vec<DocLine> = Vec::new();
    let mut i = 0;
    while i < n {
        let ln = src[i];
        i += 1;
        if ln.starts_with("```") {
            while i < n && !src[i].starts_with("```") {
                lines.extend(wrap(&[seg(src[i], Role::Pre)], width, ""));
                i += 1;
            }
            i += 1; // 닫는 줄(없으면 끝)
            continue;
        }
        let st = ln.trim_matches(' ');
        if st.is_empty() {
            lines.push(Vec::new());
            continue;
        }
        if let Some(h) = heading(ln) {
            lines.push(vec![seg(format!("# {}", plain(h)), Role::Heading)]);
            continue;
        }
        if matches!(st, "---" | "***" | "___") {
            lines.push(vec![seg("─".repeat(width), Role::Dim)]);
            continue;
        }
        if st.starts_with('|') {
            let mut j = i;
            while j < n && src[j].trim_matches(' ').starts_with('|') {
                j += 1;
            }
            if j > i && is_sep(src[i]) {
                let mut rows = vec![ln];
                rows.extend_from_slice(&src[i..j]);
                lines.extend(fold_table(&rows, width));
                i = j;
                continue;
            }
        }
        if let Some((depth, rest)) = list_item(ln) {
            lines.extend(wrap(&inline(rest, Role::Text), width, &bullet(depth)));
            continue;
        }
        lines.extend(wrap(&inline(ln, Role::Text), width, ""));
    }
    lines
}

#[cfg(test)]
#[path = "content_tests.rs"]
mod tests;

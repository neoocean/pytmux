//! 콘텐츠 탭(셸 없는 탭)의 와이어 보조와 **about 문서 지음새**(pytmux-746).
//!
//! 설계 정본 = 트래커 문서 `pytmux/info-tab-scenario-2026-12-05` §3.4(와이어)·§3.5(문서 모형).
//! 문서 짓는 규칙의 권위는 정본 `pytmuxlib/about.py` 의 `doc()` 이고, 이 모듈은 **같은 블록 목록**을 짓는다.
//! `tests/about_conformance.rs` 가 정본 생성기(`client/scripts/gen_about.py`)의 픽스처와 맞댄다.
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
pub const MAX_DATA_BYTES: usize = 256 * 1024;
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

#[cfg(test)]
#[path = "content_tests.rs"]
mod tests;

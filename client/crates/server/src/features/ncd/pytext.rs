//! 정본(파이썬)의 글자·값 규칙 가운데 Rust 표준과 다른 것들.
//!
//! 기능 다섯(blocks·overlays·ncd·p4changes·mdir)이 같이 쓴다. 정본의 답이 곧 와이어에 실리므로
//! `str.strip`·`int()`·`str.splitlines` 의 경계까지 같은 답을 낸다.

use chrono::{DateTime, Local, NaiveDateTime};
use serde_json::{Map, Value, json};

/// `str.isspace` 한 글자. Rust 의 `White_Space` 에 U+001C~U+001F 를 더한 것이다.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.strip()`.
pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// `str.rstrip()`.
pub fn rstrip(s: &str) -> &str {
    s.trim_end_matches(is_space)
}

/// `int(글)` — 앞뒤 공백·부호·자리 사이의 `_` 를 받는다. 넘치는 값은 끝값으로 눌러 담는다
/// (부르는 쪽이 전부 범위를 보므로 «아주 크다» 만 남으면 된다). ASCII 숫자만 본다.
pub fn int(s: &str) -> Option<i128> {
    let s = strip(s);
    let (neg, digits) = match s.as_bytes().first()? {
        b'-' => (true, &s[1..]),
        b'+' => (false, &s[1..]),
        _ => (false, s),
    };
    let mut n: i128 = 0;
    let mut prev_digit = false;
    for b in digits.bytes() {
        match b {
            b'0'..=b'9' => {
                n = n.saturating_mul(10).saturating_add(i128::from(b - b'0'));
                prev_digit = true;
            }
            b'_' if prev_digit => prev_digit = false,
            _ => return None,
        }
    }
    prev_digit.then_some(if neg { -n } else { n })
}

/// `str.splitlines()` — 줄끝을 떼고 나눈다. 끝의 줄바꿈은 빈 줄을 만들지 않는다.
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        let brk = matches!(
            c,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}'
                | '\u{2028}' | '\u{2029}'
        );
        if !brk {
            continue;
        }
        out.push(&s[start..i]);
        start = i + c.len_utf8();
        if c == '\r' && it.peek().is_some_and(|&(_, n)| n == '\n') {
            it.next();
            start += 1;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

/// `bytes.decode("utf-8", "ignore")`.
pub fn decode_ignore(b: &[u8]) -> String {
    b.utf8_chunks().map(|c| c.valid()).collect()
}

/// `bool(값)`.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `str(값)`. 목록·사전은 정본의 repr 이 아니라 JSON 이다(와이어로 올 이유가 없는 값이다).
pub fn str_of(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

/// `str(값 or "")`.
pub fn str_or_empty(v: Option<&Value>) -> String {
    match v {
        Some(v) if truthy(v) => str_of(v),
        _ => String::new(),
    }
}

/// `repr(글)` — 오류 글의 경로 자리에 쓴다.
pub fn repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || (0x7f..0xa0).contains(&(c as u32)) => {
                out.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// 에폭 초 → 이 상자의 벽시계 시각. 시험은 UTC 를 끼운다.
pub type LocalTime<'a> = &'a dyn Fn(i64) -> Option<NaiveDateTime>;

/// `time.localtime`.
pub fn local_time(epoch: i64) -> Option<NaiveDateTime> {
    Some(DateTime::from_timestamp(epoch, 0)?.with_timezone(&Local).naive_local())
}

/// `str(OSError)` — `[WinError 5] 액세스가 거부되었습니다: 'C:\\x'` · `[Errno 2] No such …: '/x'`.
pub fn os_error(e: &std::io::Error, path: Option<&str>) -> String {
    let Some(code) = e.raw_os_error() else { return e.to_string() };
    let text = e.to_string();
    let text = text.strip_suffix(&format!(" (os error {code})")).unwrap_or(&text);
    let kind = if cfg!(windows) { "WinError" } else { "Errno" };
    let text = text.trim_end_matches(|c: char| c <= ' ' || c == '.');
    let at = path.map(|p| format!(": {}", repr(p))).unwrap_or_default();
    format!("[{kind} {code}] {text}{at}")
}

/// `f"{n:,}"`.
pub fn thousands(n: i64) -> String {
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    if n < 0 {
        out.push('-');
    }
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

/// `i18n.phrase` — `(지은 글, 클라가 다시 지을 재료)`.
///
/// 서버 프로세스는 로케일을 바꾸지 않으므로(정본에서 `set_locale` 을 부르는 것은 클라뿐이다)
/// 서버가 지은 글은 언제나 한국어 원문이다. 그래서 카탈로그 대신 원문 포맷을 바로 받는다.
pub fn phrase(fmt: &str, args: &[(&str, String)]) -> (String, Value) {
    let mut text = String::new();
    let mut rest = fmt;
    while let Some(open) = rest.find('{') {
        let Some(close) = rest[open..].find('}').map(|i| i + open) else { break };
        text.push_str(&rest[..open]);
        let name = &rest[open + 1..close];
        match args.iter().find(|(k, _)| *k == name) {
            Some((_, v)) => text.push_str(v),
            None => text.push_str(&rest[open..=close]),
        }
        rest = &rest[close + 1..];
    }
    text.push_str(rest);
    let map: Map<String, Value> =
        args.iter().map(|(k, v)| ((*k).to_owned(), Value::String(v.clone()))).collect();
    (text, json!({"fmt": fmt, "args": map}))
}

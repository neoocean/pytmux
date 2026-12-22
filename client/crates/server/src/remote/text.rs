//! 상류가 준 값을 정본(파이썬)과 같은 규칙으로 읽는 작은 도구.

use serde_json::Value;

/// 파이썬 `str.isspace()`·`strip()` 이 보는 공백. Rust 는 U+001C–U+001F 를 공백으로 안 본다.
pub(super) fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub(super) fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// 앞 `n` 글자.
pub(super) fn head(s: &str, n: usize) -> &str {
    s.char_indices().nth(n).map_or(s, |(i, _)| &s[..i])
}

/// 파이썬 `str.splitlines()`. `\r\n` 은 한 번으로 치고, 끝의 줄바꿈은 빈 줄을 만들지 않는다.
pub(super) fn splitlines(s: &str) -> Vec<&str> {
    let is_break = |c: char| {
        matches!(
            c,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'
                ..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    };
    let mut out = Vec::new();
    let mut rest = s;
    while let Some(i) = rest.find(is_break) {
        out.push(&rest[..i]);
        let width = if rest[i..].starts_with("\r\n") {
            2
        } else {
            rest[i..].chars().next().map_or(1, char::len_utf8)
        };
        rest = &rest[i + width..];
    }
    if !rest.is_empty() {
        out.push(rest);
    }
    out
}

/// 제어 문자(C0·DEL·C1)를 공백으로 편다. 상류의 글은 클라가 그대로 그리므로, 남기면 화면을 움직이는
/// 시퀀스가 통과한다.
pub fn strip_ctrl(s: &str) -> String {
    s.chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect()
}

/// 정수만. bool·실수는 아니다.
pub(super) fn int(v: Option<&Value>) -> Option<i64> {
    v?.as_i64()
}

/// 정본의 `isinstance(v, int)` — bool 도 정수로 친다(`True` 는 1).
pub(super) fn int_or_bool(v: Option<&Value>) -> Option<i64> {
    match v? {
        Value::Bool(b) => Some(i64::from(*b)),
        other => other.as_i64(),
    }
}

/// 파이썬의 참거짓.
pub(super) fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// 비어 있지 않은 문자열.
pub(super) fn text<'a>(msg: &'a Value, key: &str) -> Option<&'a str> {
    msg.get(key)?.as_str().filter(|s| !s.is_empty())
}

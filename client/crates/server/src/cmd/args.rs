//! 와이어 값을 파이썬처럼 읽는다. 클라가 보낸 값은 형이 보장되지 않는다.

use serde_json::{Map, Value};

/// 파이썬의 참·거짓.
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

/// 파이썬 `str.isspace` 와 같은 공백. Rust 는 U+001C~U+001F 를 공백으로 안 친다.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// `str(v)`. 배열과 사전은 JSON 글로 적는다(의도한 차이 — 그 글을 쓰는 자리가 없다).
pub fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

/// `str(msg.get(key, ""))`.
pub fn text(msg: &Map<String, Value>, key: &str) -> String {
    msg.get(key).map_or_else(String::new, py_str)
}

/// `str(msg.get(key, "")).strip()`.
pub fn stripped(msg: &Map<String, Value>, key: &str) -> String {
    strip(&text(msg, key)).to_string()
}

/// `int(글)`. 범위를 넘으면 끝값으로 접는다.
pub fn int_text(s: &str) -> Option<i64> {
    let s = strip(s);
    let (neg, digits) = match s.as_bytes().first()? {
        b'-' => (true, &s[1..]),
        b'+' => (false, &s[1..]),
        _ => (false, s),
    };
    let ok = !digits.is_empty()
        && !digits.starts_with('_')
        && !digits.ends_with('_')
        && !digits.contains("__")
        && digits.bytes().all(|b| b.is_ascii_digit() || b == b'_');
    if !ok {
        return None;
    }
    let mut n: i64 = 0;
    for b in digits.bytes().filter(|b| *b != b'_') {
        let d = i64::from(b - b'0');
        n = n.saturating_mul(10);
        n = if neg { n.saturating_sub(d) } else { n.saturating_add(d) };
    }
    Some(n)
}

/// `int(v)`. 정본이 예외를 내는 값이면 None.
pub fn int(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(b) => Some(i64::from(*b)),
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Value::String(s) => int_text(s),
        _ => None,
    }
}

/// 정본 `servercmd._int` — 못 읽는 값과 불리언은 기본값이다.
pub fn int_or(v: Option<&Value>, default: i64) -> i64 {
    match v {
        None | Some(Value::Bool(_)) => default,
        Some(v) => int(v).unwrap_or(default),
    }
}

/// 비교에 쓰는 번호. 파이썬에서 `1.0 == 1` 이다.
pub fn id(v: Option<&Value>) -> Option<i64> {
    let n = v?.as_number()?;
    n.as_i64().or_else(|| n.as_f64().filter(|f| f.fract() == 0.0).map(|f| f as i64))
}

/// 셈에 쓰는 실수. 불리언도 수다.
pub fn num(v: &Value) -> Option<f64> {
    match v {
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        v => v.as_f64(),
    }
}

/// `value` 칸의 세 갈래: 없거나 null 이면 뒤집고, 있으면 참·거짓으로 읽는다.
pub fn tri(v: Option<&Value>) -> Option<bool> {
    v.filter(|v| !v.is_null()).map(truthy)
}

/// 명령줄 인자의 on/off. 둘 다 있으면 on, 둘 다 없으면 None(뒤집기).
pub fn onoff(args: &[String]) -> Option<bool> {
    let has = |w: &str| args.iter().any(|a| a == w);
    if has("on") {
        Some(true)
    } else if has("off") {
        Some(false)
    } else {
        None
    }
}

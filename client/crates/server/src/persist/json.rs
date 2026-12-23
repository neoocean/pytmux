//! 정본의 `json.dump` 와 같은 글자.
//!
//! 정본의 사전은 넣은 차례를 지키지만 여기의 사전은 이름순이다. 상태 파일에 나오는 모양은 정해져
//! 있으므로 모양마다 정본의 차례를 적어 두고 쓸 때 맞춘다. 모르는 칸은 뒤에 이름순으로 붙는다 —
//! 읽는 쪽은 차례를 안 본다.

use std::fmt::Write as _;

use serde_json::{Map, Value};

use crate::cmd::options::{MIGRATED_KEY, SPECS};

/// `<base>.resume.json` 의 패널 하나(정본 `Pane.export_state`).
const PANE: &[&str] = &[
    "child_pid", "master_fd", "host_pane_id", "cols", "rows", "mouse_modes", "mouse_sgr", "kbd_main",
    "kbd_alt", "mok", "mouse_owner_pgid", "prompt_clear_queue", "plugin_state", "history", "viewport",
    "cursor", "alt_active", "alt_viewport", "alt_cursor", "title", "_claude_account",
    "_claude_account_full", "_pending_rename", "bracketed", "pane_key", "gfx",
];

/// (이 칸이 있으면, 이 차례다). 위에서부터 처음 맞는 것을 쓴다.
const SHAPES: &[(&str, &[&str])] = &[
    ("viewport", PANE),
    ("sessions", &["version", "sessions", "remotes"]),
    ("tabs", &["name", "active_index", "last_index", "tabs"]),
    ("windows", &["name", "windows"]),
    ("window", &[
        "index", "name", "window", "monitor_activity", "monitor_bell", "monitor_claude", "pinned",
    ]),
    ("active_pid", &[
        "root", "active_pid", "zoomed", "border_status", "sync", "auto_rename", "layout_idx",
    ]),
    ("root", &["name", "root", "pinned"]),
    ("orient", &["type", "orient", "ratio", "a", "b"]),
    ("pane", &["type", "pane"]),
    // 재시작 파일의 콘텐츠 잎과 배치 파일의 잎은 차례가 다르다.
    ("cols", &["type", "content", "title", "cols", "rows"]),
    ("type", &["type", "title", "content"]),
    ("kind", &["kind", "args"]),
    ("_claude", &[
        "_claude", "_claude_usage", "last_prompt", "_claude_session_id", "prompt_clear_mode", "pending_prompts",
        "_ns_synced", "_ns_last_kw", "_ph_history", "_ph_ids", "_ph_next_id", "_ph_legacy_before",
    ]),
    ("hidden", &["x", "y", "hidden"]),
    ("keyword", &["host", "os", "path", "keyword"]),
];

pub fn dumps(v: &Value) -> String {
    let mut out = String::new();
    write(&mut out, v);
    out
}

fn write(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) if n.is_f64() => push_float(out, n.as_f64().unwrap_or(0.0)),
        Value::Number(n) => {
            let _ = write!(out, "{n}");
        }
        Value::String(s) => push_str(out, s),
        Value::Array(a) => {
            out.push('[');
            for (i, v) in a.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write(out, v);
            }
            out.push(']');
        }
        Value::Object(m) => {
            out.push('{');
            for (i, (k, v)) in ordered(m).into_iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                push_str(out, k);
                out.push_str(": ");
                write(out, v);
            }
            out.push('}');
        }
    }
}

fn ordered(m: &Map<String, Value>) -> Vec<(&String, &Value)> {
    let mut rows: Vec<_> = m.iter().collect();
    let options = |nested: bool| SPECS.iter().filter(move |s| s.nested == nested).map(|s| s.key);
    if m.contains_key("plugin_opts") {
        let known: Vec<&str> =
            std::iter::once(MIGRATED_KEY).chain(options(false)).chain(["plugin_opts"]).collect();
        sort(&mut rows, &known, known.len());
    } else if m.contains_key("shell_integration") {
        // 정본은 읽어 온 모르는 칸을 먼저 깔고 그 위에 제 값을 얹는다.
        let known: Vec<&str> = options(true).collect();
        rows.sort_by_key(|(k, _)| known.iter().position(|n| n == k).map_or(0, |i| i + 1));
    } else if let Some((_, known)) = SHAPES.iter().find(|(k, _)| m.contains_key(*k)) {
        sort(&mut rows, known, known.len());
    }
    rows
}

/// 안정 정렬이라 모르는 칸은 이름순으로 남는다.
fn sort(rows: &mut [(&String, &Value)], known: &[&str], unknown: usize) {
    rows.sort_by_key(|(k, _)| known.iter().position(|n| n == k).unwrap_or(unknown));
}

/// ASCII 밖은 전부 `\uXXXX` 로(정본의 기본값 `ensure_ascii`).
fn push_str(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(c),
            _ => {
                for u in c.encode_utf16(&mut [0; 2]) {
                    let _ = write!(out, "\\u{u:04x}");
                }
            }
        }
    }
    out.push('"');
}

/// 파이썬의 `repr(float)`: 가장 짧은 숫자들이고, 지수가 -4 보다 작거나 16 이상일 때만 지수로 쓴다.
fn push_float(out: &mut String, f: f64) {
    let sci = format!("{f:e}");
    let (digits, exp) = sci.split_once('e').unwrap_or((&sci, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if (-4..16).contains(&exp) {
        let _ = write!(out, "{f:?}");
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        let _ = write!(out, "{digits}e{sign}{:02}", exp.abs());
    }
}

/// 파이썬이 쓴 JSON 을 읽는다. 짝 없는 대리 문자(`\ud83d` 하나)는 파이썬에는 있고 여기에는 없는
/// 글자다 — 그것 하나 때문에 파일 전체를 버리지 않고 U+FFFD 로 바꾼다.
pub fn parse(raw: &[u8]) -> Option<Value> {
    serde_json::from_slice(raw).ok().or_else(|| serde_json::from_str(&without_surrogates(raw)?).ok())
}

fn without_surrogates(raw: &[u8]) -> Option<String> {
    let s = std::str::from_utf8(raw).ok()?;
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(at) = rest.find('\\') {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        let unit = |s: &str| -> Option<u32> {
            u32::from_str_radix(s.strip_prefix("\\u")?.get(..4)?, 16).ok()
        };
        let take = match unit(rest) {
            None => rest.char_indices().nth(2).map_or(rest.len(), |(i, _)| i),
            Some(0xd800..=0xdbff)
                if rest.get(6..).and_then(unit).is_some_and(|u| (0xdc00..=0xdfff).contains(&u)) =>
            {
                12
            }
            Some(0xd800..=0xdfff) => {
                out.push_str("\\ufffd");
                rest = &rest[6..];
                continue;
            }
            Some(_) => 6,
        };
        out.push_str(&rest[..take]);
        rest = &rest[take..];
    }
    out.push_str(rest);
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_lone_surrogate_does_not_cost_the_whole_file() {
        let raw = br#"{"a": "x\ud83dy", "b": "\ud83d\ude00", "c": "\\ud83d", "d": "\udc00\ud83d"}"#;
        let v = parse(raw).unwrap();
        assert_eq!(v, json!({"a": "x\u{fffd}y", "b": "😀", "c": "\\ud83d", "d": "\u{fffd}\u{fffd}"}));
        for junk in [&b"{"[..], b"\xff", b"\"\\", b"\"\\u", b"\"\\ud83", b"\"\\ud83d", b""] {
            assert_eq!(parse(junk), None);
        }
    }
}

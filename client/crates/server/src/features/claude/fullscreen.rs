//! Claude 가 제 fullscreen 을 스스로 껐는지(정본 `servermixin` 의 fullscreen 알림). 꺼지면 스크롤 바와
//! 점프가 안 뜨는데 화면만 봐서는 까닭을 알 수 없다.

use std::path::Path;

use base::i18n::t;
use chrono::{Local, TimeZone};
use serde_json::{Value, json};

use super::pytext::strip;

const TEXT: &str = "Claude fullscreen 이 꺼져 있습니다 — 스크롤 프롬프트 바와 «클릭해서 점프»가 안 뜹니다. claude 에서 /tui fullscreen 으로 되살리세요(claude {ver} · {when} · 스트라이크 {strikes})";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Off {
    version: String,
    /// 꺼진 시각(밀리초). 같은 일을 두 번 안 알린다.
    pub at: i64,
    strikes: i64,
}

/// `.claude.json` 의 기록.
fn parse(raw: &Value) -> Option<Off> {
    let v = &raw["fullscreenAutoDisabled"];
    let version = v["version"].as_str().filter(|s| !s.is_empty())?.to_owned();
    let int = |k: &str| v[k].as_i64().unwrap_or(0);
    Some(Off { version, at: int("at"), strikes: int("strikes") })
}

/// 설치된 판. 설치 방식에 따라 모를 수 있다.
fn installed() -> Option<String> {
    let name = if cfg!(windows) { "claude.exe" } else { "claude" };
    let path = std::env::var_os("PATH")?;
    let file = std::env::split_paths(&path).map(|d| d.join(name)).find(|p| p.is_file())?;
    let real = std::fs::canonicalize(file).ok()?;
    let base = real.file_name()?.to_str()?.to_owned();
    let parts: Vec<&str> = base.split('.').collect();
    let number = |p: &&str| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit());
    (parts.len() == 3 && parts.iter().all(number)).then_some(base)
}

/// 지금도 꺼져 있으면 그 기록. 판이 오르면 Claude 가 다시 켠다.
pub fn read(file: &Path) -> Option<Off> {
    let off = parse(&serde_json::from_slice(&std::fs::read(file).ok()?).ok()?)?;
    installed().is_none_or(|v| v == strip(&off.version)).then_some(off)
}

pub fn notice(off: &Off) -> Value {
    let when = Local.timestamp_millis_opt(off.at).single().filter(|_| off.at != 0);
    let when = when.map_or_else(|| "?".to_owned(), |d| d.format("%Y-%m-%d %H:%M").to_string());
    let strikes = off.strikes.to_string();
    let args = [("ver", off.version.as_str()), ("when", &when), ("strikes", &strikes)];
    let text = base::i18n::tf(TEXT, &args);
    json!({
        "t": "notice", "sev": "warn", "key": "ccmsg.fullscreen_off", "text": text,
        "kw": {"ver": off.version, "when": when, "strikes": off.strikes},
        "i18n": {"text": {"fmt": t(TEXT), "args": {"ver": off.version, "when": when, "strikes": strikes}}},
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_complete_record_counts() {
        assert_eq!(parse(&json!({"fullscreenAutoDisabled": {"version": ""}})), None);
        assert_eq!(parse(&json!({})), None);
        let off = parse(&json!({"fullscreenAutoDisabled": {"version": "2.1.0", "at": 5, "strikes": 3}})).unwrap();
        assert_eq!(off.at, 5);
        let n = notice(&off);
        assert!(n["text"].as_str().unwrap().contains("claude 2.1.0"), "{n}");
        assert_eq!(n["kw"]["strikes"], 3);
    }
}

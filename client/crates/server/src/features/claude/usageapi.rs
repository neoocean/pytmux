//! Claude 사용량 한도 API 의 요청 구성과 응답 해석(정본 `usageapi.py`). **부르지는 않는다.**
//!
//! 토큰은 읽기만 한다 — 갱신도 저장도 로그도 하지 않고, 발급자에게만 보낸다. 그래서 토큰을 든
//! 형은 `Debug` 가 값을 가린다.

use std::fmt;
use std::path::{Path, PathBuf};

use chrono::{DateTime, NaiveDate, NaiveDateTime};
use serde_json::{Value, json};

use super::pytext::strip;
use super::transcript::{expand_home, home_dir};
use super::usage::{Account, alias_email};

pub const URL: &str = "https://api.anthropic.com/api/oauth/usage";
const BETA: &str = "oauth-2025-04-20";
/// `0` 이면 끈다.
pub const ENV_DISABLE: &str = "PYTMUX_CLAUDE_USAGE_API";
/// macOS 키체인 항목 — `.credentials.json` 이 없을 때 본다.
pub const KEYCHAIN_SERVICE: &str = "Claude Code-credentials";
pub const TIMEOUT_SEC: f64 = 6.0;
/// 곧 만료될 토큰은 안 쓴다(요청 도중 401 이 된다).
const EXPIRY_SLACK_SEC: f64 = 30.0;
/// API 의 창 이름 → 서버가 쓰는 이름.
const WINDOWS: [(&str, &str); 3] =
    [("five_hour", "session"), ("seven_day", "week_all"), ("seven_day_sonnet", "week_sonnet")];

/// 부를 수 없었거나 못 읽었다. `kind` 는 `disabled` · `no_token` · `expired` · `auth` ·
/// `rate_limited` · `http` · `network` · `shape`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UsageError {
    pub kind: &'static str,
    pub detail: String,
}

impl UsageError {
    pub fn new(kind: &'static str, detail: impl Into<String>) -> UsageError {
        UsageError { kind, detail: detail.into() }
    }
}

impl fmt::Display for UsageError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.detail.is_empty() { f.write_str(self.kind) } else { write!(f, "{}: {}", self.kind, self.detail) }
    }
}

impl std::error::Error for UsageError {}

/// 환경변수 값이 끄라는 뜻인가.
pub fn is_off(value: Option<&str>) -> bool {
    value.is_some_and(|v| strip(v) == "0")
}

/// `PYTMUX_CLAUDE_USAGE_API=0` 인가. 참이면 요청을 만들지 않는다.
pub fn disabled() -> bool {
    is_off(std::env::var(ENV_DISABLE).ok().as_deref())
}

/// Claude 설정 폴더. `configured` 는 `CLAUDE_CONFIG_DIR` 의 값이다.
pub fn config_dir(configured: Option<&str>) -> Option<PathBuf> {
    match configured.map(strip).filter(|d| !d.is_empty()) {
        Some(d) => Some(expand_home(d)),
        None => Some(home_dir()?.join(".claude")),
    }
}

/// OAuth 자격 증명에서 쓰는 칸.
#[derive(Clone, PartialEq)]
pub struct Credentials {
    access_token: String,
    /// 만료 시각(epoch 밀리초).
    expires_at: Option<f64>,
}

impl fmt::Debug for Credentials {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Credentials").field("expires_at", &self.expires_at).finish_non_exhaustive()
    }
}

impl Credentials {
    /// `.credentials.json`(키체인 항목도 같은 모양)의 글.
    pub fn parse(raw: &str) -> Option<Credentials> {
        let obj: Value = serde_json::from_str(raw).ok()?;
        let oauth = obj.get("claudeAiOauth")?;
        let token = oauth.get("accessToken")?.as_str().filter(|t| !t.is_empty())?;
        Some(Credentials {
            access_token: token.to_owned(),
            expires_at: oauth.get("expiresAt").and_then(Value::as_f64).filter(|e| *e > 0.0),
        })
    }

    /// 파일을 먼저 읽고, 없거나 못 쓰면 `keychain` 이 준 글을 읽는다.
    pub fn read(config_dir: &Path, keychain: impl FnOnce() -> Option<String>) -> Option<Credentials> {
        std::fs::read_to_string(config_dir.join(".credentials.json"))
            .ok()
            .and_then(|raw| Credentials::parse(&raw))
            .or_else(|| Credentials::parse(strip(&keychain()?)))
    }

    fn usable_token(&self, now: f64) -> Result<&str, UsageError> {
        if self.expires_at.is_some_and(|e| e / 1000.0 <= now + EXPIRY_SLACK_SEC) {
            return Err(UsageError::new("expired", ""));
        }
        Ok(&self.access_token)
    }
}

/// 보낼 GET 요청.
#[derive(Clone, PartialEq)]
pub struct Request {
    pub url: &'static str,
    /// `Authorization` 에 토큰이 들어 있다 — 로그에 남기지 않는다.
    pub headers: [(&'static str, String); 4],
    pub timeout_sec: f64,
}

impl fmt::Debug for Request {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Request").field("url", &self.url).finish_non_exhaustive()
    }
}

/// 요청을 짓는다. 껐거나(`off`) 쓸 토큰이 없으면 까닭을 돌려준다. `now` 는 epoch 초다.
pub fn request(off: bool, credentials: Option<&Credentials>, now: f64) -> Result<Request, UsageError> {
    if off {
        return Err(UsageError::new("disabled", ""));
    }
    let token = credentials.ok_or_else(|| UsageError::new("no_token", ""))?.usable_token(now)?;
    Ok(Request {
        url: URL,
        headers: [
            ("Authorization", format!("Bearer {token}")),
            ("anthropic-beta", BETA.to_owned()),
            ("Accept", "application/json".to_owned()),
            ("User-Agent", "pytmux".to_owned()),
        ],
        timeout_sec: TIMEOUT_SEC,
    })
}

/// 응답(상태 코드와 본문)을 사용량으로. `account` 는 상태줄에 보일 계정 별칭이다.
pub fn response(status: u16, body: &[u8], account: Option<&str>, now: f64) -> Result<Value, UsageError> {
    if !(200..300).contains(&status) {
        let kind = match status {
            401 | 403 => "auth",
            429 => "rate_limited",
            _ => "http",
        };
        return Err(UsageError::new(kind, status.to_string()));
    }
    let raw: Value = serde_json::from_slice(body).map_err(|_| UsageError::new("shape", "not json"))?;
    if !raw.is_object() {
        return Err(UsageError::new("shape", "not an object"));
    }
    let mut out = to_usage(&raw, now).ok_or_else(|| UsageError::new("shape", "no known window"))?;
    if let Some(alias) = account.filter(|a| !a.is_empty()) {
        out["account"] = json!(alias);
    }
    Ok(out)
}

/// ISO-8601 → epoch 초. 시간대가 없으면 UTC 다.
fn epoch(iso: &str) -> Option<f64> {
    let s = strip(iso).replace('Z', "+00:00").replacen(' ', "T", 1);
    let seconds = |micros: i64| micros as f64 / 1e6;
    if let Ok(at) = DateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M:%S%.f%:z") {
        return Some(seconds(at.timestamp_micros()));
    }
    let naive = NaiveDateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M:%S%.f")
        .ok()
        .or_else(|| NaiveDate::parse_from_str(&s, "%Y-%m-%d").ok()?.and_hms_opt(0, 0, 0))?;
    Some(seconds(naive.and_utc().timestamp_micros()))
}

/// API 응답 → `{"session":{"pct":N}, "week_all":…, "week_sonnet":…, "source":"oauth"}`.
///
/// 리셋 시각이 지난 창은 0 이다. 5시간 창이 없으면 `session_none` 을 싣는다. 아는 창이 하나도
/// 없으면 응답 모양이 바뀐 것이라 `None` 이다.
pub fn to_usage(raw: &Value, now: f64) -> Option<Value> {
    let raw = raw.as_object()?;
    if !WINDOWS.iter().any(|(src, _)| raw.contains_key(*src)) {
        return None;
    }
    let mut out = json!({"source": "oauth"});
    for (src, dst) in WINDOWS {
        let Some(window) = raw.get(src) else { continue };
        let Some(used) = window.get("utilization").and_then(Value::as_f64) else { continue };
        let reset = window.get("resets_at").and_then(Value::as_str).and_then(epoch);
        let used = used.round_ties_even().clamp(0.0, 100.0) as i64;
        out[dst] = json!({"pct": if reset.is_some_and(|at| at <= now) { 0 } else { used }});
    }
    if out.get("session").is_none() {
        out["session_none"] = json!(true);
    }
    Some(out)
}

/// 로그인 계정이 적힌 파일들, 볼 차례대로. `configured` 는 [`config_dir`] 와 같다.
pub fn account_files(configured: Option<&str>) -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = config_dir(configured).map(|d| d.join(".claude.json")).into_iter().collect();
    if configured.is_none_or(str::is_empty) {
        out.extend(home_dir().map(|h| h.join(".claude.json")));
    }
    out
}

/// `.claude.json` 의 글에서 로그인 계정.
pub fn parse_account(raw: &str) -> Option<Account> {
    let obj: Value = serde_json::from_str(raw).ok()?;
    let email = strip(obj.get("oauthAccount")?.get("emailAddress")?.as_str()?);
    let (local, domain) = email.split_once('@')?;
    if local.is_empty() || domain.is_empty() {
        return None;
    }
    Some(Account { full: email.to_owned(), alias: alias_email(local, domain) })
}

/// 계정을 읽을 수 있는 첫 파일의 계정.
pub fn read_account(files: &[PathBuf]) -> Option<Account> {
    files.iter().find_map(|p| parse_account(&std::fs::read_to_string(p).ok()?))
}
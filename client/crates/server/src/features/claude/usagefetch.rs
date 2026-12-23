//! 사용량 API 를 부르는 일과 그 주기(정본 `servermixin.refresh_usage_api`·`usage_api_loop`).
//!
//! 보내는 일은 `features::curl` 이 한다.

#[cfg(target_os = "macos")]
use std::process::{Command, Stdio};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::Value;

use super::usageapi::{self, Credentials, Request, UsageError};
use crate::features::curl::{self, Call, Fail};

/// 때가 됐는지 보는 간격(초).
pub const TICK: f64 = 2.0;
const INTERVAL: f64 = 60.0;
/// 새 세션이 앞당길 수 있는 최소 간격(초).
const KICK: f64 = 10.0;
const HOLD_MAX: f64 = 1800.0;
/// Claude 패널이 없어도 이 시간(초) 안에 기록이 움직였으면 부른다.
pub const ACTIVITY: f64 = 600.0;

fn hold(kind: &str) -> f64 {
    match kind {
        "expired" => 30.0,
        "network" => 60.0,
        "http" => 120.0,
        "shape" => 1800.0,
        "disabled" => 3600.0,
        _ => 300.0,
    }
}

/// 부른 결과와 다음에 부를 때.
#[derive(Debug, Default)]
pub struct Usage {
    pub value: Option<Value>,
    /// 받은 시각(epoch 초).
    pub at: f64,
    busy: bool,
    last: Option<f64>,
    until: f64,
    fails: i32,
    kind: Option<&'static str>,
}

impl Usage {
    pub fn due(&self, now: f64) -> bool {
        !self.busy && now >= self.until && self.last.is_none_or(|l| now - l >= INTERVAL)
    }

    /// 새 Claude 세션이 떴다. 곧 부르게 한다.
    pub fn kick(&mut self, now: f64) {
        if self.last.is_none_or(|l| now - l >= KICK) {
            self.last = None;
        }
    }

    /// 부르기 시작한다. 이미 부르는 중이면 false.
    pub fn begin(&mut self, now: f64) -> bool {
        if self.busy {
            return false;
        }
        (self.busy, self.last) = (true, Some(now));
        true
    }

    /// 안 부르기로 했다. 다음 [`TICK`] 에 다시 본다.
    pub fn skip(&mut self) {
        (self.busy, self.last) = (false, None);
    }

    /// 값을 받았으면 `Ok(true)`. 실패의 종류가 새것이면 로그에 적을 말을 준다(토큰은 없다).
    pub fn finish(&mut self, got: Result<Value, UsageError>, now: f64, wall: f64) -> Result<bool, &'static str> {
        self.busy = false;
        let mut v = match got {
            Ok(v) => v,
            Err(e) => {
                self.fails += 1;
                let back = hold(e.kind) * 2f64.powi((self.fails - 1).min(5));
                self.until = now + back.min(HOLD_MAX);
                let new = self.kind.replace(e.kind) != Some(e.kind);
                let quiet = matches!(e.kind, "disabled" | "no_token");
                return if new && !quiet { Err(e.kind) } else { Ok(false) };
            }
        };
        (self.fails, self.until, self.kind) = (0, 0.0, None);
        for k in ["model", "account"] {
            let old = self.value.as_ref().map_or(Value::Null, |o| o[k].clone());
            if v.get(k).is_none() && old.as_str().is_some_and(|s| !s.is_empty()) {
                v[k] = old;
            }
        }
        (self.value, self.at) = (Some(v), wall);
        Ok(true)
    }
}

pub fn wall() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// 사용자의 자격 증명으로 한 번 부른다. 코어 밖에서 부른다.
pub fn query() -> Result<Value, UsageError> {
    let configured = std::env::var("CLAUDE_CONFIG_DIR").ok();
    let off = usageapi::disabled();
    let dir = usageapi::config_dir(configured.as_deref()).filter(|_| !off);
    let creds = dir.and_then(|d| Credentials::read(&d, keychain));
    let req = usageapi::request(off, creds.as_ref(), wall())?;
    let (status, body) = send(&req, req.url)?;
    let account = usageapi::read_account(&usageapi::account_files(configured.as_deref()));
    usageapi::response(status, &body, account.map(|a| a.alias).as_deref(), wall())
}

#[cfg(target_os = "macos")]
fn keychain() -> Option<String> {
    let out = Command::new("/usr/bin/security")
        .args(["find-generic-password", "-s", usageapi::KEYCHAIN_SERVICE, "-w"])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

#[cfg(not(target_os = "macos"))]
fn keychain() -> Option<String> {
    None
}

/// 요청을 보내고 `(상태 코드, 본문)` 을 받는다.
pub fn send(req: &Request, url: &str) -> Result<(u16, Vec<u8>), UsageError> {
    let call = Call { url, headers: &req.headers, body: None, timeout: req.timeout_sec };
    curl::send(&call).map_err(|f| match f {
        // curl 이 없는 상자에서는 조용히 «모름» 으로 둔다.
        Fail::Missing => UsageError::new("disabled", "no curl"),
        Fail::Value => UsageError::new("no_token", "bad token"),
        Fail::Network(why) => UsageError::new("network", why),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use crate::features::curl::tests::{reply, serve};

    fn request() -> Request {
        let creds = Credentials::parse(r#"{"claudeAiOauth":{"accessToken":"fake\"\\tok"}}"#).unwrap();
        usageapi::request(false, Some(&creds), 0.0).unwrap()
    }

    #[test]
    fn curl_sends_the_headers_and_brings_back_the_status_and_body() {
        if curl::program().is_none() {
            eprintln!("건너뜀: 이 상자에 curl 이 없다");
            return;
        }
        let said = "{\"five_hour\":\n{\"x\":\"a b\"}}\n";
        let (url, t) = serve(vec![reply("200 OK", said)]);
        assert_eq!(send(&request(), &url).unwrap(), (200, said.as_bytes().to_vec()));
        let sent = t.join().unwrap().remove(0);
        assert!(sent.contains("Authorization: Bearer fake\"\\tok\r\n"), "{sent}");
        assert!(sent.contains("anthropic-beta: ") && sent.contains("User-Agent: pytmux\r\n"), "{sent}");
        assert_eq!(send(&request(), "http://127.0.0.1:1/").unwrap_err().kind, "network");
    }

    #[test]
    fn a_token_with_a_line_break_is_not_sent() {
        let mut r = request();
        r.headers[0].1 = "Bearer x\noutput = \"evil\"".into();
        assert_eq!(send(&r, "http://127.0.0.1:1/").unwrap_err().kind, if curl::program().is_some() { "no_token" } else { "disabled" });
    }

    #[test]
    fn failures_back_off_and_are_logged_once() {
        let mut u = Usage::default();
        let err = |k| Err(UsageError::new(k, ""));
        assert!(u.due(0.0) && u.begin(0.0) && !u.begin(0.0));
        assert_eq!(u.finish(err("rate_limited"), 0.0, 0.0), Err("rate_limited"));
        assert!(!u.due(299.0) && u.due(300.0));
        assert!(u.begin(300.0));
        assert_eq!(u.finish(err("rate_limited"), 300.0, 0.0), Ok(false));
        assert!(!u.due(899.0) && u.due(900.0));
        assert!(u.begin(900.0));
        assert_eq!(u.finish(Ok(json!({"account": "a", "session": {"pct": 1}})), 900.0, 5.0), Ok(true));
        assert!(!u.due(959.0) && u.due(960.0));
        u.kick(905.0);
        assert!(!u.due(905.0));
        u.kick(910.0);
        assert!(u.due(910.0) && u.begin(910.0));
        u.finish(Ok(json!({"session": {"pct": 2}})), 910.0, 6.0).unwrap();
        assert_eq!(u.value.unwrap()["account"], "a");
    }
}

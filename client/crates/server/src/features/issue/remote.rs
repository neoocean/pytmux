//! 트래커가 원격에서 부른 「창으로 가기」를 받는다(정본 `issue_focus_remote`). Windows 만 돈다.
//!
//! 트래커의 주소와 기계의 자격은 `%LOCALAPPDATA%/pytmux/issue-focus.json` 에 있다. 파일이 없으면 아무
//! 데도 안 부른다. 답이 없는 긴 조회는 지시가 없었다는 뜻이다.

use std::path::Path;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::focus::Target;
use crate::features::curl::{self, Call};
use crate::ipc::endpoint::{EndpointKind, EndpointSpec};

const POLL: f64 = 25.0;
const TELL: f64 = 5.0;
/// 지시 하나가 창을 부를 수 있는 가장 긴 시간(ms).
const FOCUS_MAX: i64 = 9000;
const START_MAX: i64 = 4000;
const JSON_MAX: usize = 16_384;

pub struct Config {
    pub origin: String,
    pub credential: String,
    pub endpoint: String,
}

fn object(raw: &[u8]) -> Option<Value> {
    let ok = raw.len() <= JSON_MAX;
    ok.then(|| serde_json::from_slice(raw).ok())?.filter(Value::is_object)
}

/// `https://호스트[:포트][/]`. 끝의 `/` 는 뗀다.
fn origin(s: &str) -> Option<String> {
    let rest = s.strip_prefix("https://")?;
    let rest = rest.strip_suffix('/').unwrap_or(rest);
    let (host, port) = match rest.strip_prefix('[') {
        Some(r) => {
            let (v6, port) = r.split_once(']')?;
            let ok = !v6.is_empty() && v6.bytes().all(|b| b.is_ascii_hexdigit() || b == b':');
            (ok.then_some(v6)?, if port.is_empty() { None } else { Some(port.strip_prefix(':')?) })
        }
        None => rest.split_once(':').map_or((rest, None), |(h, p)| (h, Some(p))),
    };
    let plain = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-');
    let host_ok = !host.is_empty() && (rest.starts_with('[') || host.bytes().all(plain));
    let port_ok = port.is_none_or(|p| {
        p.bytes().all(|b| b.is_ascii_digit()) && p.parse::<u16>().is_ok_and(|p| p != 0)
    });
    (host_ok && port_ok).then(|| format!("https://{rest}"))
}

/// 같은 자리인가. 이름(`tcp:NAME@`)은 상태 파일의 것이라 안 본다.
fn address(spec: &EndpointSpec) -> Option<(&str, u16)> {
    match spec.kind() {
        EndpointKind::Tcp { host, port, .. } => Some((host, *port)),
        EndpointKind::Unix(_) => None,
    }
}

/// 설정 파일의 내용. 못 믿을 값이 하나라도 있으면 안 쓴다.
pub fn config(raw: &[u8], default_endpoint: &str) -> Option<Config> {
    let v = object(raw)?;
    let origin = origin(v["origin"].as_str()?)?;
    let credential = v["deviceCredential"].as_str()?;
    let secret = credential.strip_prefix("ifd_")?;
    let word = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-');
    if secret.len() != 43 || !secret.bytes().all(word) {
        return None;
    }
    let endpoint = v.get("endpoint").map_or(Some(default_endpoint), Value::as_str)?;
    let spec = EndpointSpec::parse(endpoint).ok()?;
    let (host, _) = address(&spec)?;
    let local = host.eq_ignore_ascii_case("localhost")
        || host.parse::<std::net::IpAddr>().is_ok_and(|ip| ip.is_loopback());
    local.then(|| Config { origin, credential: credential.into(), endpoint: endpoint.into() })
}

fn is_receipt(s: &str) -> bool {
    let parts: Vec<&str> = s.split('-').collect();
    parts.iter().map(|p| p.len()).eq([8, 4, 4, 4, 12])
        && parts.concat().bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// 지시 하나를 하고 결과를 짓는다. 내 것이 아니거나 못 믿을 것이면 답하지 않는다.
///
/// `focus` 는 준 시간 안에 창을 부르고 결과를 준다. 시간이 다 되면 `None` 이다.
pub fn apply(
    delivery: &Value,
    (device, boot): (&str, &str),
    now: i64,
    closing: bool,
    focus: impl FnOnce(Target, Duration) -> Option<String>,
) -> Option<Value> {
    let receipt = delivery["receipt"].as_str().filter(|r| is_receipt(r))?;
    let target = Target::parse(&delivery["target"]).filter(|t| t.device == device && t.boot == boot)?;
    let (start_by, expires) = (delivery["startBy"].as_i64()?, delivery["expiresAt"].as_i64()?);
    let say = |status: &str, ms: i64| {
        Some(json!({"op": "result", "receipt": receipt, "status": status, "focusMs": ms}))
    };
    if now >= start_by.min(expires) {
        return say("expired", 0);
    }
    let limit = expires.saturating_sub(now);
    if limit > FOCUS_MAX || start_by.saturating_sub(now) > START_MAX {
        return None;
    }
    if closing {
        return say("no_gui", 0);
    }
    let t0 = Instant::now();
    let status = focus(target, Duration::from_millis(limit.unsigned_abs()));
    let took = (t0.elapsed().as_secs_f64() * 1000.0).round() as i64;
    say(status.as_deref().unwrap_or("expired"), took.min(FOCUS_MAX))
}

/// 한 번 부른다. 200 이면 객체 본문이 있어야 한다.
pub fn post(origin: &str, credential: &str, body: &Value, timeout: f64) -> Option<(u16, Value)> {
    let url = format!("{origin}/issue-focus/consume");
    let headers = [
        ("Authorization", format!("Bearer {credential}")),
        ("Content-Type", "application/json".to_owned()),
    ];
    let body = body.to_string();
    let (status, raw) = curl::send(&Call { url: &url, headers: &headers, body: Some(&body), timeout }).ok()?;
    if status == 200 { Some((status, object(&raw)?)) } else { Some((status, Value::Null)) }
}

/// 한 바퀴: 묻고, 받았으면 하고, 결과를 알린다. 다음에 묻기까지 쉴 시간을 준다.
pub fn round(
    origin: &str,
    credential: &str,
    me: (&str, &str),
    closing: impl Fn() -> bool,
    focus: impl FnOnce(Target, Duration) -> Option<String>,
) -> Duration {
    let ask = json!({"op": "receive", "deviceId": me.0, "serverLifetimeId": me.1});
    match post(origin, credential, &ask, POLL) {
        Some((200, delivery)) => {
            let now = chrono::Utc::now().timestamp_millis();
            if let Some(told) = apply(&delivery, me, now, closing(), focus)
                && post(origin, credential, &told, TELL).is_none()
            {
                return Duration::from_secs(5);
            }
            Duration::ZERO
        }
        Some((204, _)) => Duration::from_millis(250),
        _ => Duration::from_secs(5),
    }
}

/// 서버가 사는 동안 돈다. `file` 은 매번 다시 읽는다 — 서버를 켠 채 등록할 수 있다.
pub fn run(
    file: &Path,
    default_endpoint: &str,
    mine: &EndpointSpec,
    me: (&str, &str),
    closing: impl Fn() -> bool,
    focus: impl Fn(Target, Duration) -> Option<String>,
) {
    while !closing() {
        let conf = std::fs::read(file).ok().and_then(|raw| config(&raw, default_endpoint));
        let conf = conf.filter(|c| {
            let theirs = EndpointSpec::parse(&c.endpoint).ok();
            theirs.as_ref().and_then(address).is_some_and(|a| Some(a) == address(mine))
        });
        let rest = conf.map_or(Duration::from_secs(5), |c| round(&c.origin, &c.credential, me, &closing, &focus));
        std::thread::sleep(rest);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::features::curl::tests::{reply, serve};

    const RECEIPT: &str = "00000000-0000-4000-8000-000000000001";

    fn delivery(now: i64) -> Value {
        json!({
            "receipt": RECEIPT, "startBy": now + 3000, "expiresAt": now + 8000,
            "target": {
                "deviceId": "B", "generation": "g", "issueGid": "p/p-1", "paneRef": "0123456789abcdef",
                "registrationId": "r", "serverLifetimeId": "server-B", "sessionRef": "s", "wid": 1,
                "gid": "p/p-1",
            },
        })
    }

    #[test]
    fn one_round_does_the_order_and_reports_it() {
        if curl::program().is_none() {
            eprintln!("건너뜀: 이 상자에 curl 이 없다");
            return;
        }
        let now = chrono::Utc::now().timestamp_millis();
        let d = delivery(now);
        assert!(Target::parse(&d["target"]).is_some(), "시험의 목표가 틀렸다");
        let (url, t) = serve(vec![reply("200 OK", &d.to_string()), reply("204 No Content", "")]);
        let rest = round(&url, "ifd_x", ("B", "server-B"), || false, |t, limit| {
            assert_eq!((t.wid, limit <= Duration::from_secs(8)), (1, true));
            Some("focused".into())
        });
        assert_eq!(rest, Duration::ZERO);
        let sent = t.join().unwrap();
        assert!(sent[0].starts_with("POST /issue-focus/consume ") && sent[0].contains("Authorization: Bearer ifd_x\r\n"));
        let body = |s: &str| serde_json::from_str::<Value>(s.split_once("\r\n\r\n").unwrap().1).unwrap();
        assert_eq!(body(&sent[0]), json!({"op": "receive", "deviceId": "B", "serverLifetimeId": "server-B"}));
        let told = body(&sent[1]);
        assert_eq!((&told["op"], &told["receipt"], &told["status"]), (&json!("result"), &json!(RECEIPT), &json!("focused")));

        let (url, t) = serve(vec![reply("204 No Content", "")]);
        assert_eq!(round(&url, "x", ("B", "b"), || false, |_, _| panic!("지시가 없다")), Duration::from_millis(250));
        t.join().unwrap();
        let (url, t) = serve(vec![reply("200 OK", "[1]")]);
        assert_eq!(round(&url, "x", ("B", "b"), || false, |_, _| panic!("지시가 아니다")), Duration::from_secs(5));
        t.join().unwrap();
    }
}
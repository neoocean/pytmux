//! 원격 알림과 실패 사유 — 정본 `serverremote._notice_msg`·`RemoteError` 와 그것을 부르는 자리의 문구.
//!
//! 서버는 로케일을 모른다. 키와 인자를 함께 실어 클라가 제 말로 짓게 하고, `text` 는 한국어 폴백이다.

use serde_json::{Map, Value, json};

/// 원격 attach 가 실패한 사유. `key` 가 없으면 OS 가 준 글 그대로다.
#[derive(Debug, Clone, PartialEq)]
pub struct RemoteError {
    key: Option<&'static str>,
    text: String,
    kw: Map<String, Value>,
}

impl RemoteError {
    /// 키가 없는 사유(OS·네트워크 오류, 잘못된 호스트).
    pub fn plain(text: impl Into<String>) -> Self {
        Self {
            key: None,
            text: text.into(),
            kw: Map::new(),
        }
    }

    pub(super) fn keyed(key: &'static str, fmt: &str, kw: &[(&str, &str)]) -> Self {
        let kw = args(kw);
        Self {
            key: Some(key),
            text: format_named(fmt, &kw),
            kw,
        }
    }

    pub fn self_attach() -> Self {
        Self::keyed(
            "rerr.self_attach",
            "자기 자신에는 attach 할 수 없습니다",
            &[],
        )
    }

    /// 전송은 열렸으나 hello 를 못 보냈다.
    pub fn hello_failed(e: &str) -> Self {
        Self::keyed("rerr.hello_fail", "hello 실패: {e}", &[("e", e)])
    }

    pub fn key(&self) -> Option<&'static str> {
        self.key
    }

    /// 알림의 `detail` 칸.
    pub fn to_value(&self) -> Value {
        json!({"key": self.key, "text": self.text, "kw": self.kw})
    }
}

impl std::fmt::Display for RemoteError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.text)
    }
}

impl std::error::Error for RemoteError {}

/// 알림의 무게. 클라가 색·기호·유지 시간을 정한다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Severity {
    Ok,
    Warn,
    Error,
}

fn args(kw: &[(&str, &str)]) -> Map<String, Value> {
    kw.iter()
        .map(|(k, v)| ((*k).to_owned(), json!(v)))
        .collect()
}

/// `{이름}` 자리를 채운다. 채운 글 안의 중괄호는 다시 읽지 않는다.
fn format_named(fmt: &str, kw: &Map<String, Value>) -> String {
    let mut out = String::new();
    let mut rest = fmt;
    while let Some(open) = rest.find('{') {
        out.push_str(&rest[..open]);
        rest = &rest[open + 1..];
        let (name, tail) = rest.split_once('}').unwrap_or((rest, ""));
        out.push_str(&plain(kw.get(name)));
        rest = tail;
    }
    out.push_str(rest);
    out
}

fn plain(v: Option<&Value>) -> String {
    match v {
        Some(Value::String(s)) => s.clone(),
        Some(v) => v.to_string(),
        None => String::new(),
    }
}

fn build(key: &str, fmt: &str, sev: Severity, kw: Map<String, Value>) -> Value {
    let mut msg = json!({
        "t": "notice",
        "text": format_named(fmt, &kw),
        "key": key,
        "kw": kw,
        "sev": match sev {
            Severity::Ok => "ok",
            Severity::Warn => "warn",
            Severity::Error => "error",
        },
    });
    if !kw.is_empty() {
        let args: Map<String, Value> = kw
            .iter()
            .map(|(k, v)| (k.clone(), plain(Some(v)).into()))
            .collect();
        msg["i18n"] = json!({"text": {"fmt": fmt, "args": args}});
    }
    msg
}

/// 사용자가 닫을 때까지 남는 알림으로 바꾼다.
fn sticky(mut msg: Value) -> Value {
    msg["secs"] = json!(3.0);
    msg["dismissable"] = json!(true);
    msg
}

/// 실패 사유를 단 알림. 사유의 글은 한국어 조각이라 `i18n` 칸에는 싣지 않는다. 실으면 다른 언어의 틀
/// 안에 한국어가 박힌다.
fn failure(key: &str, fmt: &str, mut kw: Map<String, Value>, why: &Value) -> Value {
    kw.insert("why".into(), why["text"].clone());
    let mut msg = build(key, fmt, Severity::Error, kw);
    if let Some(o) = msg.as_object_mut() {
        o.remove("i18n");
        o.insert("detail".into(), why.clone());
    }
    msg
}

/// 사유가 비었을 때 쓰는 `detail`.
fn why(err: Option<&RemoteError>, key: &str, text: &str) -> Value {
    match err {
        Some(e) if !e.text.is_empty() => e.to_value(),
        _ => json!({"key": key, "text": text, "kw": {}}),
    }
}

fn see_log(err: Option<&RemoteError>) -> Value {
    why(err, "rerr.see_log", "서버 error.log 참조")
}

pub fn attach_merged(target: &str) -> Value {
    build(
        "rnotice.attach_merged",
        "remote-attach {target}: 원격 탭 병합됨",
        Severity::Ok,
        args(&[("target", target)]),
    )
}

/// 「무응답」이라고 알린 뒤에 탭이 왔다.
pub fn attach_merged_late(target: &str) -> Value {
    build(
        "rnotice.attach_merged_late",
        "remote-attach {target}: 원격 탭 병합됨(늦게 도착)",
        Severity::Ok,
        args(&[("target", target)]),
    )
}

/// 연결은 됐는데 첫 status 가 안 온다. 보낸 뒤 [`super::Link::silent_notified`] 를 세운다.
pub fn attach_silent(target: &str) -> Value {
    sticky(build(
        "rnotice.attach_silent",
        "remote-attach {target}: 연결됐지만 원격이 응답 없음 — 원격 서버 점검",
        Severity::Warn,
        args(&[("target", target)]),
    ))
}

pub fn attach_failed(target: &str, err: Option<&RemoteError>) -> Value {
    sticky(failure(
        "rnotice.attach_fail",
        "remote-attach {target} 실패 — {why}",
        args(&[("target", target)]),
        &see_log(err),
    ))
}

pub fn new_tab_failed(target: &str, err: Option<&RemoteError>) -> Value {
    sticky(failure(
        "rnotice.newtab_fail",
        "remote-new-tab {target} 실패 — {why}",
        args(&[("target", target)]),
        &see_log(err),
    ))
}

pub fn reconnected(target: &str, attempt: usize) -> Value {
    let mut kw = args(&[("target", target)]);
    kw.insert("i".into(), json!(attempt));
    build(
        "rnotice.reconnected",
        "remote-attach {target}: 끊김 후 자동 재연결됨(시도 {i})",
        Severity::Ok,
        kw,
    )
}

pub fn reconnect_gave_up(target: &str, attempts: usize, err: Option<&RemoteError>) -> Value {
    let mut kw = args(&[("target", target)]);
    kw.insert("n".into(), json!(attempts));
    sticky(failure(
        "rnotice.reconnect_giveup",
        "remote-attach {target}: 자동 재연결 포기({n}회) — {why} · :remote-attach 로 수동 재시도",
        kw,
        &why(err, "rerr.unknown_log", "원인 미상(서버 error.log)"),
    ))
}

pub fn restore_failed(target: &str, err: Option<&RemoteError>) -> Value {
    sticky(failure(
        "rnotice.restore_fail",
        "remote-attach {target}: 재시작 후 복원 실패 — {why}",
        args(&[("target", target)]),
        &why(err, "rerr.unknown", "원인 미상"),
    ))
}

pub fn nest_blocked(target: &str) -> Value {
    build(
        "rnotice.attach_blocked_nest",
        "remote-attach {target} 거부(중첩 자동 승격) — 비로컬 endpoint 직결은 차단됩니다(보안)",
        Severity::Warn,
        args(&[("target", target)]),
    )
}

pub fn nest_failed(target: &str, err: Option<&RemoteError>) -> Value {
    failure(
        "rnotice.attach_fail_nest",
        "remote-attach {target} 실패(중첩 자동 승격) — {why}",
        args(&[("target", target)]),
        &see_log(err),
    )
}

pub fn nest_merged(target: &str) -> Value {
    build(
        "rnotice.attach_merged_nest",
        "remote-attach {target}: 원격 탭 병합됨(중첩 자동 승격)",
        Severity::Ok,
        args(&[("target", target)]),
    )
}

pub(super) fn search_goto_gone() -> Value {
    build(
        "rnotice.search_goto_gone",
        "그 원격 탭으로 갈 수 없습니다 — 링크가 끊겼거나 해제됐습니다",
        Severity::Warn,
        Map::new(),
    )
}

pub(super) fn relay_unknown(target: &str, action: &str) -> Value {
    build(
        "rnotice.relay_unknown",
        "원격 서버({target})가 이 명령({action})을 모릅니다 — 원격 서버를 업데이트하세요",
        Severity::Warn,
        args(&[("target", target), ("action", action)]),
    )
}

pub(super) fn mix_block_cmd() -> Value {
    build(
        "rnotice.mix_block_cmd",
        "원격 탭에서는 사용할 수 없는 명령입니다 — 원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)",
        Severity::Warn,
        Map::new(),
    )
}

pub(super) fn mix_block_move() -> Value {
    build(
        "rnotice.mix_block_move",
        "원격 탭으로/원격 탭을 이동할 수 없습니다 — 원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)",
        Severity::Warn,
        Map::new(),
    )
}

//! p4 변경 목록. 정본 `pytmuxlib/p4changes`.
//!
//! 화면 상태가 없다 — 목록도 상세도 인자에서 매번 생긴다. `p4` 를 돌리는 일은 [`p4`] 의
//! [`Runner`](p4::Runner) 로 받는다(진짜는 [`p4::Call::run`]).
//!
//! ⚠ 진짜 실행기는 최대 20초(목록은 8초 × 2) 막힌다 — 코어는 서버 루프 밖에서 부른다.

pub mod p4;

use serde_json::{Value, json};

use super::ncd::Outcome;
use super::ncd::pytext::{self, LocalTime, str_of};
use p4::{Call, Runner};

/// 여는 이름과 화면 id.
pub const NAMES: [&str; 3] = ["p4changes", "submitted", "p4-changes"];
pub const SCREEN_ID: &str = "p4changes";

const DEFAULT_COUNT: i64 = 50;
const MAX_COUNT: i64 = 500;

/// `p4 describe -s` 에서 파일 목록이 시작하는 줄(p4 가 적는 글이다).
const AFFECTED: &str = "Affected files ...";

fn clamp(count: i128) -> i64 {
    count.clamp(1, MAX_COUNT.into()) as i64
}

/// 요청의 `count`. 수로 안 읽히면 기본값이다.
fn count_of(v: Option<&Value>) -> i64 {
    let n = match v {
        Some(Value::Number(n)) => n.as_i64().map(i128::from).or(n.as_f64().map(|f| f as i128)),
        Some(Value::Bool(b)) => Some((*b).into()),
        Some(Value::String(s)) => pytext::int(s),
        _ => None,
    };
    n.map_or(DEFAULT_COUNT, clamp)
}

/// 정본 클라의 요청 둘(`request_p4_changes{count}` · `request_p4_describe{change}`).
pub fn request(action: &str, msg: &Value, run: Runner, time: LocalTime) -> Option<Value> {
    match action {
        "request_p4_changes" => Some(changes(count_of(msg.get("count")), run, time)),
        "request_p4_describe" => {
            Some(describe(&msg.get("change").map(str_of).unwrap_or_default(), run))
        }
        _ => None,
    }
}

/// `p4_changes` 회신.
pub fn changes(count: i64, run: Runner, time: LocalTime) -> Value {
    let info = run(&Call::info()).ok().and_then(|o| p4::records(&o.stdout).into_iter().next());
    let info = info.map_or_else(
        || json!({}),
        |r| {
            let get = |k: &str| r.get(k).cloned().unwrap_or_default();
            json!({"port": get("serverAddress"), "user": get("userName"), "client": get("clientName")})
        },
    );
    let out = match run(&Call::changes(count)) {
        Ok(out) => out,
        Err(e) => return json!({"t": "p4_changes", "rows": [], "err": e, "info": info}),
    };
    let (mut rows, mut err) = (Vec::new(), None);
    for r in p4::records(&out.stdout) {
        let get = |k: &str| r.get(k).map_or("", String::as_str);
        if get("code") == "error" {
            let text = if get("data").is_empty() { "p4 error" } else { get("data") };
            err = Some(pytext::strip(text).to_owned());
            continue;
        }
        rows.push(json!({
            "change": get("change"), "when": fmt_when(get("time"), time), "user": get("user"),
            "client": get("client"), "desc": pytext::strip(get("desc")),
        }));
    }
    json!({"t": "p4_changes", "rows": rows, "err": err, "info": info})
}

/// 에폭 초 → `YYYY/MM/DD HH:MM`. 못 읽으면 원문이다.
fn fmt_when(epoch: &str, time: LocalTime) -> String {
    pytext::int(epoch)
        .and_then(|n| time(n.try_into().ok()?))
        .map_or_else(|| epoch.to_owned(), |t| t.format("%Y/%m/%d %H:%M").to_string())
}

/// `p4_describe` 회신.
pub fn describe(change: &str, run: Runner) -> Value {
    let (text, err) = match run(&Call::describe(change)) {
        Err(e) => (String::new(), Some(e)),
        Ok(out) => {
            let err = (!out.ok).then(|| {
                let text = pytext::decode_ignore(&out.stderr);
                let text = pytext::strip(&text);
                if text.is_empty() { "p4 describe error" } else { text }.to_owned()
            });
            (pytext::decode_ignore(&out.stdout), err)
        }
    };
    json!({"t": "p4_describe", "change": change, "text": text, "err": err})
}

/// 상세를 설명과 파일 목록으로 가른다. 경계를 못 찾으면 한 구역이다.
fn sections(text: &str) -> Vec<String> {
    if text.is_empty() {
        return Vec::new();
    }
    let lines = pytext::splitlines(text);
    match lines.iter().position(|l| l.starts_with(AFFECTED)) {
        None => vec![lines.join("\n")],
        Some(at) => {
            let (head, tail) = lines.split_at(at);
            [head, tail].map(|l| pytext::rstrip(&l.join("\n")).to_owned()).into()
        }
    }
}

/// 네이티브 클라의 화면 요청. 내 것이 아니면 `None`.
pub fn screen(req: &Value, run: Runner, time: LocalTime) -> Option<Outcome> {
    let action = req["do"].as_str()?;
    if action == "open" {
        if !NAMES.contains(&req["name"].as_str()?) {
            return None;
        }
        let first = req["args"].get(0).map(str_of).unwrap_or_default();
        let digits = !first.is_empty() && first.bytes().all(|b| b.is_ascii_digit());
        let count = pytext::int(&first).filter(|_| digits).map_or(DEFAULT_COUNT, clamp);
        return Some(Outcome::reply(changes_spec(&changes(count, run, time))));
    }
    if req["id"] != SCREEN_ID {
        return None;
    }
    let change = pytext::str_or_empty(req.get("input"));
    match action {
        "describe" if !change.is_empty() => {
            Some(Outcome::reply(describe_spec(&change, &describe(&change, run))))
        }
        // 줄의 `key`(CL 번호)가 안 왔으면 풀 길이 없다.
        "describe" | "close" => {
            Some(Outcome::reply(json!({"t": "plugin_screen_close", "id": SCREEN_ID})))
        }
        _ => None,
    }
}

fn changes_spec(msg: &Value) -> Value {
    let rows: Vec<Value> = msg["rows"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|r| {
            let desc = pytext::splitlines(r["desc"].as_str().unwrap_or(""));
            let label = format!("@{}", r["change"].as_str().unwrap_or(""));
            json!({
                "key": r["change"], "label": pytext::strip(&label),
                "cols": [r["when"], r["user"], desc.first().unwrap_or(&"")],
            })
        })
        .collect();
    let mut carried = json!({});
    let mut title = "submitted changelists".to_owned();
    if let Some(port) = msg["info"]["port"].as_str().filter(|p| !p.is_empty()) {
        (title, carried["title"]) =
            pytext::phrase("submitted changelists — {port}", &[("port", port.to_owned())]);
    }
    let mut note = if rows.is_empty() { "(제출된 체인지리스트가 없습니다)" } else { "" }.to_owned();
    if let Some(err) = msg["err"].as_str().filter(|e| !e.is_empty()) {
        (note, carried["note"]) = pytext::phrase("오류: {err}", &[("err", err.to_owned())]);
    }
    json!({
        "t": "plugin_screen", "id": SCREEN_ID, "kind": "list",
        "title": title,
        "i18n": carried,
        "hint": "↑↓ 이동 · Enter 상세 · Esc 닫기",
        "rows": rows,
        "selected": 0,
        "keys": {"enter": "describe", "q": "close"},
        "note": note,
    })
}

fn describe_spec(change: &str, msg: &Value) -> Value {
    let text = msg["text"].as_str().unwrap_or("");
    json!({
        "t": "plugin_screen", "id": SCREEN_ID, "kind": "text",
        "title": format!("@{change}"),
        "hint": "Esc 목록으로",
        // 스크롤될 때만 붙는 토막.
        "scroll_hint": "↑↓ 스크롤",
        "text": text,
        "sections": sections(text),
        "note": msg["err"].as_str().unwrap_or(""),
        "keys": {},
    })
}

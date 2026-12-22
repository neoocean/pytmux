//! 상류가 보낸 값을 경계에서 거른다 — 정본 `serverremote.py` 의 `_relay_frame_ok`·`_sanitize_*`.
//!
//! 상류는 신뢰하지 않는다(침해됐을 수 있다). 하류 클라는 이 값을 그대로 그리거나 index 로 쓰므로,
//! 모양·길이·제어 문자를 여기서 잡는다.
//!
//! 정본과 갈리는 곳은 하나다. 항목 수를 자를 때 JSON 객체의 칸 차례가 정본은 온 차례, 여기는 이름
//! 차례다(`serde_json` 의 지도가 정렬돼 있다).

use serde_json::{Map, Value, json};

use super::text::{head, int, splitlines, strip_ctrl, truthy};

/// 중계하는 블록 목록의 상한.
pub const BLOCKS_MAX: usize = 500;
const BLOCK_TEXT_MAX: usize = 1024;
const BLOCK_STATES: [&str; 4] = ["prompt", "running", "done", "turn"];
const TURN_STATES: [&str; 3] = ["responding", "done", "interrupted"];

const CLAUDE_CHARS_MAX: usize = 256 * 1024;
const CLAUDE_LINES_MAX: usize = 400;

const IMG_HASH_MAX: usize = 64;
const IMG_SIDE_MAX: i64 = 4096;
const IMG_BYTES_MAX: i64 = 64 << 20;
const IMG_PLACEMENTS_MAX: usize = 1024;
const IMG_CHUNK_B64_MAX: usize = (64 * 1024_usize).div_ceil(3) * 4;

const CONTENT_STR_MAX: usize = 65536;
const CONTENT_ITEMS_MAX: usize = 2000;
const CONTENT_DEPTH_MAX: usize = 6;
const CONTENT_ARGS_MAX: usize = 4096;
const CONTENT_KEY_MAX: usize = 256;

/// 상류 탭·패널 이름의 표시 상한.
const NAME_MAX: usize = 256;
/// 탭 스위처용 패널 요약의 개수 상한.
const PANES_MAX: usize = 32;

/// 하류로 넘겨도 되는 모양인가. 클라가 확인 없이 읽는 칸만 본다. 모르는 종류는 통과한다.
pub fn relay_frame_ok(msg: &Value) -> bool {
    let has_pane = msg.get("pane").is_some();
    match msg.get("t").and_then(Value::as_str) {
        Some("screen" | "screen-delta") => has_pane && msg["rows"].is_array(),
        Some("blocks") => {
            has_pane
                && msg["blocks"]
                    .as_array()
                    .is_some_and(|b| b.len() <= BLOCKS_MAX)
        }
        Some("claude") => has_pane && msg["tail"].is_string(),
        Some("cwd") => has_pane && (msg["cwd"].is_null() || msg["cwd"].is_string()),
        Some("content") => int(msg.get("pane")).is_some(),
        Some("img-data") => {
            hash_ok(&msg["hash"])
                && int_in(&msg["total"], 0, IMG_BYTES_MAX)
                && int_in(&msg["off"], 0, IMG_BYTES_MAX)
                && msg["data"]
                    .as_str()
                    .is_some_and(|d| d.chars().count() <= IMG_CHUNK_B64_MAX)
        }
        Some("img-put") => {
            int_in(&msg["pane"], -(1 << 62), 1 << 62)
                && hash_ok(&msg["hash"])
                && int_in(&msg["w"], 1, IMG_SIDE_MAX)
                && int_in(&msg["h"], 1, IMG_SIDE_MAX)
                && int_in(&msg["size"], 0, IMG_BYTES_MAX)
                && (msg["fmt"].is_i64() || msg["fmt"].is_u64())
        }
        Some("img-place") => {
            int_in(&msg["pane"], -(1 << 62), 1 << 62)
                && msg["placements"].as_array().is_some_and(|ps| {
                    ps.len() <= IMG_PLACEMENTS_MAX && ps.iter().all(|p| hash_ok(&p["hash"]))
                })
        }
        Some("ime_fix") => {
            msg["ok"].is_boolean() && msg["why"].as_str().is_some_and(|w| w.chars().count() <= 32)
        }
        _ => true,
    }
}

fn int_in(v: &Value, lo: i64, hi: i64) -> bool {
    v.as_i64().is_some_and(|n| (lo..=hi).contains(&n))
}

/// 그림 해시의 꼴(ASCII 영숫자 1~64자).
pub(super) fn hash_ok(v: &Value) -> bool {
    v.as_str().is_some_and(|h| {
        (1..=IMG_HASH_MAX).contains(&h.len()) && h.bytes().all(|b| b.is_ascii_alphanumeric())
    })
}

/// 트랜스크립트 꼬리를 자른다. JSONL 이라 글은 손대지 않고, 잘린 첫 줄은 통째로 버린다.
pub fn sanitize_claude_tail(tail: &str) -> String {
    let mut text = tail;
    let chars = text.chars().count();
    if chars > CLAUDE_CHARS_MAX {
        let from = text
            .char_indices()
            .nth(chars - CLAUDE_CHARS_MAX)
            .map_or(0, |(i, _)| i);
        text = &text[from..];
        text = text.find('\n').map_or("", |cut| &text[cut + 1..]);
    }
    let lines = splitlines(text);
    lines[lines.len().saturating_sub(CLAUDE_LINES_MAX)..].join("\n")
}

/// Claude 턴의 선택 칸 중 와이어 규칙에 맞는 것만 `out` 에 넣는다.
fn turn_fields(block: &Value, out: &mut Map<String, Value>) {
    let start = out.get("start").and_then(Value::as_i64).unwrap_or(0);
    let end = out.get("end").and_then(Value::as_i64);
    if let Some(body) = block["body"].as_u64() {
        let after_start = start < 0 || start.unsigned_abs() < body;
        let before_end = end.is_none_or(|e| u64::try_from(e).is_ok_and(|e| body < e));
        if after_start && before_end {
            out.insert("body".into(), json!(body));
        }
    }
    if let Some(state) = block["turn_state"].as_str()
        && TURN_STATES.contains(&state)
    {
        out.insert("turn_state".into(), json!(state));
    }
    if block["clear_before"].is_boolean() {
        out.insert("clear_before".into(), block["clear_before"].clone());
    }
    if block["history_id"].is_u64() {
        out.insert("history_id".into(), block["history_id"].clone());
    }
}

/// 상류 블록 목록. 객체가 아닌 항목만 버리고 나머지는 칸마다 고친다.
pub fn sanitize_blocks(blocks: &[Value]) -> Vec<Value> {
    let clean = |b: &Value| {
        let mut nb = Map::new();
        nb.insert("cmd".into(), json!(""));
        nb.insert("start".into(), json!(0));
        for key in ["cmd", "cwd"] {
            if let Some(v) = super::text::text(b, key) {
                nb.insert(key.into(), json!(strip_ctrl(head(v, BLOCK_TEXT_MAX))));
            }
        }
        let state = b["state"].as_str().filter(|s| BLOCK_STATES.contains(s));
        nb.insert("state".into(), json!(state.unwrap_or("done")));
        for key in ["start", "end"] {
            if let Some(v) = int(b.get(key)) {
                nb.insert(key.into(), json!(v));
            }
        }
        // 범위 밖의 종료 코드는 클라의 프레임 해석을 통째로 실패시킨다. 「모른다」로 둔다.
        if int_in(&b["exit"], -(1 << 31), (1 << 32) - 1) {
            nb.insert("exit".into(), b["exit"].clone());
        }
        turn_fields(b, &mut nb);
        Value::Object(nb)
    };
    blocks
        .iter()
        .take(BLOCKS_MAX)
        .filter(|b| b.is_object())
        .map(clean)
        .collect()
}

/// cwd 프레임의 글. 빈 문자열은 `None` 이다.
pub(super) fn sanitize_cwd(cwd: Option<&str>) -> Option<String> {
    cwd.filter(|c| !c.is_empty())
        .map(|c| strip_ctrl(head(c, BLOCK_TEXT_MAX)))
}

/// 콘텐츠 종류의 꼴 — `^[a-z][a-z0-9_-]{0,31}$`(정본 `content.valid_kind`). 파이썬의 `$` 는 끝의 개행
/// 하나를 봐준다.
pub fn valid_kind(kind: &Value) -> bool {
    kind.as_str().is_some_and(|k| {
        let k = k.strip_suffix('\n').unwrap_or(k);
        let rest = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-';
        (1..=32).contains(&k.len()) && k.as_bytes()[0].is_ascii_lowercase() && k.bytes().all(rest)
    })
}

fn clean_content(v: &Value, depth: usize) -> Value {
    if depth > CONTENT_DEPTH_MAX {
        return Value::Null;
    }
    match v {
        Value::String(s) => head(s, CONTENT_STR_MAX)
            .chars()
            .filter(|c| matches!(c, '\n' | '\t') || !c.is_control())
            .collect::<String>()
            .into(),
        Value::Array(items) => items
            .iter()
            .take(CONTENT_ITEMS_MAX)
            .map(|x| clean_content(x, depth + 1))
            .collect(),
        Value::Object(items) => items
            .iter()
            .take(CONTENT_ITEMS_MAX)
            .map(|(k, x)| {
                (
                    strip_ctrl(head(k, CONTENT_KEY_MAX)),
                    clean_content(x, depth + 1),
                )
            })
            .collect::<Map<_, _>>()
            .into(),
        other => other.clone(),
    }
}

/// 파이썬 `len(json.dumps(v))` — 구분자 뒤 빈칸이 있고 ASCII 밖은 `\uXXXX` 로 센다.
fn dumps_len(v: &Value) -> usize {
    let text = |s: &str| -> usize {
        let one = |c: char| match c {
            '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
            ' '..='\u{7f}' => 1,
            c => 6 * c.len_utf16(),
        };
        2 + s.chars().map(one).sum::<usize>()
    };
    let gaps = |n: usize| 2 + 2 * n.saturating_sub(1);
    match v {
        Value::String(s) => text(s),
        Value::Array(a) => gaps(a.len()) + a.iter().map(dumps_len).sum::<usize>(),
        Value::Object(o) => {
            gaps(o.len())
                + o.iter()
                    .map(|(k, x)| text(k) + 2 + dumps_len(x))
                    .sum::<usize>()
        }
        other => other.to_string().len(),
    }
}

fn clean_content_spec(c: &Value) -> Option<Value> {
    if !valid_kind(&c["kind"]) {
        return None;
    }
    let args = clean_content(&c["args"], 0);
    let args = if args.is_object() && dumps_len(&args) <= CONTENT_ARGS_MAX {
        args
    } else {
        json!({})
    };
    Some(json!({"kind": c["kind"], "args": args}))
}

/// `layout.panes[].content`. 꼴이 어긋나면 칸을 걷어 셸 패널로 읽히게 한다.
pub fn sanitize_layout(mut msg: Value) -> Value {
    if let Some(panes) = msg.get_mut("panes").and_then(Value::as_array_mut) {
        for p in panes.iter_mut().filter_map(Value::as_object_mut) {
            if let Some(content) = p.remove("content")
                && let Some(clean) = clean_content_spec(&content)
            {
                p.insert("content".into(), clean);
            }
        }
    }
    msg
}

/// `content` 회신. 어긋난 칸은 `null` 이고, 클라는 그것을 「자료 없음」으로 읽는다.
pub fn sanitize_content_reply(mut msg: Value) -> Value {
    let Some(fields) = msg.as_object_mut() else {
        return msg;
    };
    let kind = fields.get("kind").filter(|k| valid_kind(k)).cloned();
    let data = fields.get("data").map(|d| clean_content(d, 0));
    fields.insert("kind".into(), kind.unwrap_or(Value::Null));
    let data = data.filter(Value::is_object);
    fields.insert("data".into(), data.unwrap_or(Value::Null));
    msg
}

fn sanitize_panes(panes: &Value) -> Vec<Value> {
    let name = |v: &Value| strip_ctrl(head(v.as_str().unwrap_or(""), NAME_MAX));
    let items = panes.as_array().map_or(&[][..], Vec::as_slice);
    items
        .iter()
        .take(PANES_MAX)
        // 정본의 `isinstance(id, int)` 는 bool 도 받는다.
        .filter(|p| p["id"].is_i64() || p["id"].is_u64() || p["id"].is_boolean())
        .map(|p| {
            json!({
                "id": p["id"],
                "cmd": name(&p["cmd"]),
                "title": name(&p["title"]),
                "remote": truthy(p.get("remote")),
            })
        })
        .collect()
}

/// 상류 status 의 `windows`. 목록이 아니면 빈 것이고, 객체가 아닌 항목만 버린다.
pub fn sanitize_windows(wins: Option<&Value>) -> Vec<Value> {
    let clean = |w: &Map<String, Value>| {
        let mut w = w.clone();
        match w.get("name") {
            Some(Value::String(n)) => {
                let n = strip_ctrl(head(n, NAME_MAX));
                w.insert("name".into(), n.into());
            }
            None | Some(Value::Null) => {}
            Some(_) => {
                w.insert("name".into(), "".into());
            }
        }
        if let Some(panes) = w.get("panes").filter(|p| !p.is_null()) {
            let panes = sanitize_panes(panes);
            w.insert("panes".into(), panes.into());
        }
        let content_tab = w.get("kind").is_some_and(|k| k == "content")
            && w.get("content").is_some_and(valid_kind);
        if !content_tab {
            w.remove("kind");
            w.remove("content");
        }
        Value::Object(w)
    };
    wins.and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .map(clean)
        .collect()
}

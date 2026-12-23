//! 검색·접기 명령의 인자. 하는 일은 `core::search` 에 있다.

use serde_json::{Map, Value, json};

use super::args::py_str;

type Msg = Map<String, Value>;

/// 틀린 정규식 알림. 네이티브 클라는 `i18n` 으로 제 언어의 글을 짓는다.
pub fn bad_regex(why: &str) -> Value {
    let why: String = why.chars().take(80).collect();
    notice("warn", "msg.search_bad_regex", "잘못된 정규식입니다: {err}", &[("err", why)])
}

/// 정본 `serverremote._notice_msg` 모양의 알림.
pub fn notice(sev: &str, key: &str, ko: &str, kw: &[(&str, String)]) -> Value {
    let mut text = ko.to_owned();
    for (k, v) in kw {
        text = text.replace(&format!("{{{k}}}"), v);
    }
    let args: Msg = kw.iter().map(|(k, v)| ((*k).into(), v.clone().into())).collect();
    let mut m = json!({"t": "notice", "text": text, "key": key, "kw": args, "sev": sev});
    if !kw.is_empty() {
        m["i18n"] = json!({"text": {"fmt": ko, "args": args}});
    }
    m
}

/// `str(msg.get("query", ""))`.
pub fn query_text(msg: &Msg) -> String {
    msg.get("query").map_or_else(String::new, py_str)
}

/// 고른 블록 안에서만 찾을 때의 절대 행 범위(양끝 포함).
pub fn rows(msg: &Msg) -> Option<(usize, usize)> {
    let (a, b) = (msg.get("y0")?.as_i64()?, msg.get("y1")?.as_i64()?);
    // 음수 끝은 빈 범위다. 음수 시작은 0 과 같다.
    let b = usize::try_from(b).ok().filter(|_| a <= b);
    match b {
        Some(b) => Some((usize::try_from(a).unwrap_or(0), b)),
        None if a <= msg.get("y1")?.as_i64()? => Some((usize::MAX, 0)),
        None => None,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fold {
    Clear,
    Set { start: usize, folded: bool },
}

pub fn fold_op(msg: &Msg) -> Option<Fold> {
    match msg.get("op")?.as_str()? {
        "clear" => Some(Fold::Clear),
        "set" => Some(Fold::Set {
            start: usize::try_from(msg.get("start")?.as_i64()?).ok()?,
            folded: msg.get("folded")?.as_bool()?,
        }),
        _ => None,
    }
}

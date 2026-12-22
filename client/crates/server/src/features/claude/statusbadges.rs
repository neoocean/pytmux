//! 상태줄의 Claude 배지(정본 `statusbadges.py`). 순서 · 색 이름 · 누르는 일이 규칙이다.

use base::i18n;
use serde_json::{Map, Value, json};

/// 사용량 배지를 누르면 도는 명령 — 사용량 API 를 지금 다시 부른다.
pub const REFRESH: &str = "claude-usage";
/// 한 클릭존 · 한 포커스 칸으로 묶이는 배지(컨텍스트 · 한도)의 이름.
pub const USAGE_ZONE: &str = "usage";

/// 서버가 지은 글과, 클라가 자기 언어로 다시 지을 재료(정본 `i18n.phrase`).
pub(super) fn phrase(ko: &str, args: &[(&str, &str)]) -> (String, Value) {
    let named: Map<String, Value> = args.iter().map(|(k, v)| ((*k).to_owned(), json!(v))).collect();
    (i18n::tf(ko, args), json!({"fmt": ko, "args": named}))
}

fn badge(kind: &str, text: &str, back: &str) -> Value {
    json!({"kind": kind, "text": text, "style": {"bo": 1, "f": "white"}, "theme": {"b": back}})
}

/// 0..=100 로 자른 정수 %(소수는 버린다). 수가 아니면 `None`.
fn pct(v: Option<&Value>) -> Option<String> {
    let n = v?.as_f64()?;
    Some((n.clamp(0.0, 100.0) as i64).to_string())
}

fn limit_badge(fields: &Value) -> (String, Option<Value>) {
    let week = pct(fields.get("tok7d_pct"));
    let say = |ko: &str, args: &[(&str, &str)]| {
        let (text, spec) = phrase(ko, args);
        (text, Some(spec))
    };
    match (pct(fields.get("tok5h_pct")), &week, pct(fields.get("week_sonnet_pct"))) {
        (Some(p), Some(w), _) => say("{pct}%/5h · {wk}%/주 사용", &[("pct", &p), ("wk", w)]),
        (Some(p), None, _) => say("{pct}%/5h 사용", &[("pct", &p)]),
        (None, _, Some(p)) => say("{pct}%/주(Sonnet)", &[("pct", &p)]),
        (None, Some(w), None) => say("{wk}%/주 사용", &[("wk", w)]),
        // 값을 몰라도 자리는 잡아 둔다.
        (None, None, None) => (i18n::t("?%/5h 사용").to_owned(), None),
    }
}

fn is_set(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null | Value::Bool(false)) => false,
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
        Some(Value::Bool(true)) => true,
    }
}

/// status 메시지에서 배지 목록을 짓는다: 모델 → 컨텍스트 → 사용량 → 경고.
pub fn badges(fields: &Value) -> Vec<Value> {
    let mut out = Vec::new();
    if is_set(fields.get("claude_active")) {
        if let Some(model) = fields.get("claude_model").and_then(Value::as_str).filter(|m| !m.is_empty()) {
            out.push(badge("model", model, "secondary"));
        }
        if let Some(cu) = fields.get("claude_usage").and_then(Value::as_str).filter(|u| u.starts_with("ctx")) {
            let mut b = badge("ctx", cu, "secondary");
            b["zone"] = json!(USAGE_ZONE);
            b["do"] = json!(REFRESH);
            out.push(b);
        }
        let (text, spec) = limit_badge(fields);
        let mut b = badge("usage", &text, "secondary");
        b["nav"] = json!(true);
        b["zone"] = json!(USAGE_ZONE);
        b["do"] = json!(REFRESH);
        if let Some(spec) = spec {
            b["i18n"] = json!({"text": spec});
        }
        out.push(b);
    }
    if is_set(fields.get("claude_warn")) {
        let known = fields.get("claude_warn_kind").and_then(Value::as_str) == Some("fmt_unknown");
        let text = if known {
            i18n::t("⚠ Claude 포맷 미인식 — 추적 중단(버전 업데이트?)")
        } else {
            fields.get("claude_warn").and_then(Value::as_str).unwrap_or_default()
        };
        // `⚠` 뒤 한 칸은 컬러 이모지의 둘째 칸에 먹힌다 — 표시용으로 하나 더 둔다.
        let text = match text.strip_prefix("⚠ ") {
            Some(rest) => format!(" ⚠  {rest} "),
            None => format!(" {text} "),
        };
        out.push(badge("warn", &text, "error"));
    }
    out
}
//! 배지의 자리와 런. 정본 `ime/cells.py` 와 `ime/__init__.py` 의 서버 쪽.
//!
//! 한/영은 클라만 안다 — `client_fact{name:"ime"}` 로 올려 준 글을 그대로 쓴다. 배지는 활성 패널의
//! 커서 줄 오른쪽 끝에 붙는다.

use std::collections::BTreeMap;

use serde_json::{Value, json};
use vt::width::char_cells;

use crate::features::overlays::PaneRect;

/// 배지 바탕의 의미 색 이름. 값은 클라가 제 테마에서 푼다.
pub fn theme(label: &str) -> &'static str {
    match label {
        "한" => "success",
        "EN→한" | "한→EN" | "↶" => "warning",
        "한?" | "EN?" => "accent",
        _ => "primary",
    }
}

/// 배지를 그릴 행. 커서가 보이면 그 행, 아니면 직전 커서 행, 그것도 모르면 패널의 마지막 행이다.
/// 올려 본 화면(`scroll`)에서 그 행이 패널 아래로 나가면 없다.
pub fn row(
    cursor: Option<i64>,
    last: Option<i64>,
    pane: Option<&PaneRect>,
    scroll: i64,
) -> Option<i64> {
    if cursor.is_some() {
        return cursor;
    }
    let bottom = pane.map(|p| p.y + p.h - 1);
    let Some(row) = last.or(bottom) else {
        return Some(0);
    };
    if scroll <= 0 {
        return Some(row);
    }
    Some(row + scroll).filter(|r| bottom.is_none_or(|b| *r <= b))
}

/// 배지 런. 폭이 모자라거나 글이 없으면 없다. `right` 는 활성 패널의 오른쪽 경계(그 칸은 뺀다),
/// `reserve` 는 비켜 줄 칸 수다.
pub fn badge(label: &str, row: i64, right: i64, reserve: i64) -> Option<Value> {
    if label.is_empty() || row < 0 {
        return None;
    }
    let text = format!("[{label}]");
    let width: usize = text.chars().map(|c| char_cells(c, false)).sum();
    let x = right - reserve - width as i64;
    (x >= 0).then(|| {
        json!({
            "x": x, "y": row, "text": text,
            "style": {"f": "black", "bo": 1}, "theme": {"b": theme(label)},
        })
    })
}

/// 서버가 그릴 배지의 글. 꺼졌거나, 안 올라왔거나, 클라가 스스로 그리면 없다.
pub fn label(show: bool, facts: &BTreeMap<String, String>) -> Option<&str> {
    let fact = |k: &str| facts.get(k).map_or("", |v| v.trim());
    let label = fact("ime");
    (show && !label.is_empty() && fact("ime_render") != "client").then_some(label)
}

/// 활성 패널의 커서 사정으로 런을 짓는다. `cursor_y` 는 본 화면의 커서 행이고 숨김이면 없다.
pub fn run(label: &str, pane: &PaneRect, cursor_y: Option<i64>, scroll: i64) -> Option<Value> {
    let live = cursor_y.map(|y| pane.y + y);
    let row = if scroll == 0 {
        row(live, None, Some(pane), 0)
    } else {
        row(None, live, Some(pane), scroll)
    };
    badge(label, row?, pane.x + pane.w, 0)
}

//! 접은 줄 답지(pytmux-844)를 맞대는 공용 도우미 — `about`·`release_notes`·`markdown` 세 적합성 시험이 쓴다.
//!
//! 답지의 줄 모양은 정본 `mdtext.fold` 그대로 `[[글, 역할, 주소|null], …]` 이고, 폭마다 `{"8": 줄들, …}` 로 선다.
#![allow(dead_code)] // 시험 이진마다 쓰는 도우미가 다르다

use std::collections::BTreeSet;

use proto::content::{DocLine, fold_md};
use serde_json::{Value, json};

/// 우리 접은 줄 → 답지와 같은 JSON 모양.
pub fn lines_json(lines: &[DocLine]) -> Value {
    Value::Array(
        lines
            .iter()
            .map(|l| Value::Array(l.iter().map(|s| json!([s.text, s.role.name(), s.url])).collect()))
            .collect(),
    )
}

/// `md` 를 답지의 폭마다 접어 맞댄다. 폭이 하나도 없으면 공허 통과라 떨어진다.
pub fn assert_folds(md: &str, folds: &Value, what: &str) {
    let folds = folds.as_object().unwrap_or_else(|| panic!("{what}: folds 가 없다"));
    assert!(folds.len() >= 5, "{what}: 폭이 모자란다");
    for (w, want) in folds {
        let width: usize = w.parse().expect("폭");
        let got = lines_json(&fold_md(md, width));
        if &got != want {
            let (g, e) = (got.as_array().unwrap(), want.as_array().unwrap());
            let at = g.iter().zip(e).position(|(a, b)| a != b).unwrap_or(g.len().min(e.len()));
            panic!(
                "{what} 폭 {width}: 정본 fold 와 다르다 — 줄 {at}\n  우리: {}\n  정본: {}\n  (줄 수 {} / {})",
                g.get(at).map_or("-".into(), Value::to_string),
                e.get(at).map_or("-".into(), Value::to_string),
                g.len(),
                e.len()
            );
        }
    }
}

/// 답지 줄들에 나오는 역할 이름 모음(공허 통과 방지용).
pub fn roles_in(lines: &Value) -> BTreeSet<String> {
    lines
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(|l| l.as_array().into_iter().flatten())
        .filter_map(|s| s[1].as_str().map(str::to_owned))
        .collect()
}

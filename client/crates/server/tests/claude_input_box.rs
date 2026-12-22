//! 입력칸 셀 지도 · 접힘 판정을 정본과 대조한다(`scripts/gen_srv_claude_fixture.py`).

use serde_json::{Value, json};
use server::features::claude::input_box::*;

fn fixture() -> Value {
    let path = format!("{}/tests/fixtures/claude/input_map.json", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(&path).expect(&path)).expect("json")
}

fn list<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v[key].as_array().map(Vec::as_slice).expect(key)
}

fn usizes(v: &Value) -> Vec<usize> {
    v.as_array().unwrap().iter().map(|n| n.as_u64().unwrap() as usize).collect()
}

fn lines(c: &Value) -> Vec<String> {
    list(c, "lines").iter().map(|s| s.as_str().unwrap().to_owned()).collect()
}

/// 줄을 격자 칸으로 — 폭 2 묶음 뒤에 빈 연속 칸을 둔다.
fn grid(line: &str) -> Vec<String> {
    use proto::compose::{attaches, cluster_cells};
    let mut out: Vec<String> = Vec::new();
    for ch in line.chars() {
        match out.iter_mut().rev().find(|d| !d.is_empty()) {
            Some(last) if attaches(last, ch) => {
                let was = cluster_cells(last);
                last.push(ch);
                if was == 1 && cluster_cells(last) == 2 {
                    out.push(String::new());
                }
            }
            _ => {
                out.push(ch.to_string());
                if cluster_cells(&ch.to_string()) == 2 {
                    out.push(String::new());
                }
            }
        }
    }
    out
}

fn run(c: &Value) -> InputMap {
    let lines = lines(c);
    let grids: Vec<Vec<String>> = lines.iter().map(|l| grid(l)).collect();
    let reverse = c["reverse"].as_array();
    let rows: Vec<InputRow> = if c["grid"] == true {
        let hit = |x: usize, y: usize| reverse.is_some_and(|r| r.contains(&json!([x, y])));
        grids
            .iter()
            .enumerate()
            .map(|(y, g)| {
                InputRow::Cells(
                    g.iter().enumerate().map(|(x, d)| InputCell { data: d, reverse: hit(x, y) }).collect(),
                )
            })
            .collect()
    } else {
        lines.iter().map(|l| InputRow::Text(l)).collect()
    };
    let cursor = c["cursor"].as_array().map(|p| (p[0].as_u64().map(|x| x as usize), p[1].as_u64().unwrap() as usize));
    input_map(&rows, &usizes(&c["wrap"]), cursor, reverse.is_some())
}

fn dump(m: &InputMap) -> Value {
    let sep = |s| if s == Sep::Space { " " } else { "" };
    let mut lossy: Vec<&str> = m.lossy.iter().map(|l| l.as_str()).collect();
    lossy.sort();
    json!({
        "text": m.text, "clusters": m.clusters, "cursor": m.cursor, "lossy": lossy, "ambig": m.ambig,
        "cells": m.cells.iter().map(|c| [c.row, c.col, c.width]).collect::<Vec<_>>(),
        "folds": m.folds.iter().map(|f| json!([f.index, sep(f.sep), f.row])).collect::<Vec<_>>(),
    })
}

#[test]
fn the_map_matches_the_canonical_reader() {
    let fx = fixture();
    let (mut folded, mut ambiguous) = (0, 0);
    for c in list(&fx, "cases") {
        let m = run(c);
        assert_eq!(dump(&m), c["want"], "{c}");
        folded += usize::from(!m.folds.is_empty());
        ambiguous += usize::from(!m.ambig.is_empty());
        let lines = lines(c);
        let cy = c["cursor"].as_array().map(|p| p[1].as_u64().unwrap() as usize);
        assert_eq!(json!(input_box(&lines, &usizes(&c["wrap"]), cy)), c["box"], "{c}");
        assert_eq!(json!(input_region(&lines, cy)), c["region"], "{c}");
        assert_eq!(json!(box_holds_cursor(&lines, cy)), c["holds"], "{c}");
        // GUI 가 쓰는 판독기와도 같은 자리를 봐야 한다.
        assert_eq!(input_region(&lines, cy), proto::prompt_box::input_region(&lines, cy), "{c}");
    }
    assert!(folded > 100 && ambiguous > 5, "접힘 표본이 모자란다: {folded} · {ambiguous}");
}

#[test]
fn fold_rules_match() {
    let fx = fixture();
    for j in list(&fx, "joins") {
        let v = usizes(j);
        let e = FoldEdge {
            upper: v[0],
            upper_last: v[1],
            upper_word: v[2],
            lower_word: v[3],
            lower_first: v[4],
            width: v[5],
        };
        let code = match fold_join(e) {
            None => 0,
            Some(Sep::Space) => 1,
            Some(Sep::Cut) => 2,
        };
        assert_eq!((code, usize::from(fold_ambiguous(e))), (v[6], v[7]), "{e:?}");
    }
    for w in list(&fx, "widths") {
        let v = usizes(w);
        assert_eq!(fold_width(v[0], v[1]), v[2], "{w}");
    }
}

#[test]
fn aligning_to_the_expected_text_matches() {
    let fx = fixture();
    let cases = list(&fx, "cases");
    for a in list(&fx, "aligns") {
        let m = run(&cases[a["case"].as_u64().unwrap() as usize]);
        let xf: Vec<(usize, ExpectedSep)> = list(a, "xfolds")
            .iter()
            .map(|x| {
                let sep = match x[1].as_str().unwrap() {
                    " " => ExpectedSep::Space,
                    "" => ExpectedSep::Cut,
                    _ => ExpectedSep::Unsure,
                };
                (x[0].as_u64().unwrap() as usize, sep)
            })
            .collect();
        let got = fold_align(&m, a["expected"].as_str().unwrap(), &xf);
        assert_eq!(json!(got.text), a["text"], "{a}");
        let n = m.text.as_deref().unwrap_or_default().chars().count();
        assert_eq!(json!((0..=n).map(|o| got.shift(o)).collect::<Vec<_>>()), a["shifts"], "{a}");
        let offsets: Vec<Value> =
            fold_offsets(&m).iter().map(|(o, s)| json!([o, if *s == Sep::Space { " " } else { "" }])).collect();
        assert_eq!(json!(offsets), a["offsets"]);
        assert_eq!(json!(fold_ambig_offsets(&m)), a["ambig"]);
        assert_eq!(json!(fold_rows_text(&m)), a["rows_text"]);
        let k = m.clusters.len();
        let spots: Vec<Value> = (0..=k)
            .flat_map(|c| (c.saturating_sub(2)..=c).map(move |w| (c, w)))
            .filter(|(c, w)| same_spot(&m, Some(*c), Some(*w)))
            .map(|(c, w)| json!([c, w]))
            .collect();
        assert_eq!(json!(spots), a["spots"], "{a}");
    }
}
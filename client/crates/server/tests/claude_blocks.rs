//! 턴 경계를 정본과 대조한다. 기대값은 `scripts/gen_srv_claude_fixture.py` 가 정본 화면으로 뽑은 것이다.

use std::collections::BTreeSet;

use serde_json::{Value, json};
use server::features::claude::promptblocks::{self, Candidate, Input, Row};
use server::features::claude::state::State;

fn fixture() -> Value {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/claude/blocks.json");
    serde_json::from_str(&std::fs::read_to_string(path).expect(path)).expect("json")
}

fn arr(v: &Value) -> &[Value] {
    v.as_array().expect("배열")
}

fn num(v: &Value) -> usize {
    v.as_u64().unwrap() as usize
}

fn strings(v: &Value) -> Vec<String> {
    arr(v).iter().map(|s| s.as_str().unwrap().to_owned()).collect()
}

#[test]
fn turns_on_the_wire_match_the_canonical_blocks() {
    let mut seen = [0usize; 7];
    for (n, c) in arr(&fixture()["cases"]).iter().enumerate() {
        let rows: Vec<Row> = arr(&c["rows"])
            .iter()
            .map(|r| Row {
                text: format!("{}{}", r[0].as_str().unwrap(), " ".repeat(num(&r[1]))),
                wrapped: r[2] == 1,
                ends_with_space: r[3] == 1,
            })
            .collect();
        let prompts = (!c["prompts"].is_null()).then(|| strings(&c["prompts"]));
        let history: Vec<(String, i64)> =
            arr(&c["history"]).iter().map(|h| (h[0].as_str().unwrap().to_owned(), h[1].as_i64().unwrap())).collect();
        let clear_rows: BTreeSet<usize> = arr(&c["clear"]).iter().map(num).collect();
        let input = Input {
            rows: &rows,
            base: num(&c["base"]),
            cursor_row: c["cursor"].as_u64().map(|y| y as usize),
            claude: c["claude"].as_str().and_then(State::parse),
            prompts: prompts.as_deref(),
            clear_rows: &clear_rows,
            history: &history,
        };
        let got = promptblocks::wire(&input);
        assert_eq!(json!(got), c["want"], "사례 {n}: {}", c["rows"]);
        for block in got.iter().flatten() {
            for (i, key) in ["end", "body", "turn_state", "clear_before", "history_id"].iter().enumerate() {
                seen[i] += usize::from(block.get(key).is_some());
            }
            seen[5] += usize::from(prompts.is_some());
            seen[6] += usize::from(block["turn_state"] == "interrupted");
        }
    }
    assert!(seen.iter().all(|n| *n > 5), "안 걸린 칸이 있다: {seen:?}");
}

#[test]
fn only_certain_matches_survive() {
    let mut some = 0;
    for c in arr(&fixture()["match"]) {
        let candidates: Vec<Candidate> = arr(&c[0])
            .iter()
            .map(|k| Candidate {
                text: k[0].as_str().unwrap().to_owned(),
                hard_ends: arr(&k[1]).iter().map(num).collect(),
                end: 0,
            })
            .collect();
        let got = promptblocks::unique_matches(&candidates, &strings(&c[1]));
        some += usize::from(!got.is_empty() && got.len() < candidates.len());
        assert_eq!(json!(got), c[2], "{c}");
    }
    assert!(some > 20, "{some}");
}

#[test]
fn clear_lands_on_the_first_turn_after_it() {
    assert_eq!(promptblocks::clear_target(&[1, 5, 9], Some(5)), Some(9));
    assert_eq!(promptblocks::clear_target(&[1, 5, 9], Some(9)), None);
    assert_eq!(promptblocks::clear_target(&[0, 5], None), Some(0));
}

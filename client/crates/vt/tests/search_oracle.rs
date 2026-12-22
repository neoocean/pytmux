//! 검색 대조 — `client/scripts/gen_vt_search_fixture.py` 가 정본에서 뜬 답과 견준다.
//!
//! 큰 무작위 대조: `gen_vt_search_fixture.py --fuzz 20000 --out <파일>` 뒤 `VT_SEARCH_FIXTURE=<파일>`.

use std::time::{Duration, Instant};

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD as B64;
use serde_json::{Value, json};
use vt::pane::{Pane, PaneOptions};
use vt::wire::{Matcher, SearchError};

fn doc() -> Value {
    let path = std::env::var("VT_SEARCH_FIXTURE").unwrap_or_else(|_| {
        concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/vt_search.json").into()
    });
    serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap()
}

/// 바이트 구간을 글자 구간으로.
fn char_spans(text: &str, spans: &[(usize, usize)]) -> Value {
    let at = |b: usize| text[..b].chars().count();
    spans.iter().map(|&(a, b)| json!([at(a), at(b)])).collect()
}

/// 우리가 거절하는 문법이 든 식인가(거절이 맞는지 따로 재는 자).
fn uses_unsupported(p: &str) -> bool {
    let has = |s: &str| p.contains(s);
    ["(?=", "(?!", "(?<", "(?>", "(?(", "(?-", "(?P=", "\\N", "*+", "++", "?+", "}+"].iter().any(|s| has(s))
        || (1..10).any(|d| has(&format!("\\{d}")))
        || p.match_indices("(?").any(|(i, _)| {
            let tail = &p[i + 2..];
            let flags: String = tail.chars().take_while(|c| c.is_ascii_alphabetic()).collect();
            let end = tail.chars().nth(flags.len());
            !flags.is_empty() && !flags.starts_with('P') && (matches!(end, Some(':' | '-')) || flags.contains(['a', 'x', 't']))
        })
}

#[test]
fn every_query_answers_like_python() {
    let doc = doc();
    let texts: Vec<&str> = doc["texts"].as_array().unwrap().iter().map(|t| t.as_str().unwrap()).collect();
    let small: Vec<usize> = serde_json::from_value(doc["small"].clone()).unwrap();
    let all: Vec<usize> = (0..texts.len()).collect();
    let queries = doc["queries"].as_array().unwrap();
    let (mut bad, mut refused, mut capped, mut pairs) = (Vec::new(), 0, 0, 0);
    for q in queries {
        let query = q[0].as_str().unwrap();
        let m = match Matcher::new(query) {
            Ok(m) => m,
            Err(SearchError::RegexUnsupported) => {
                refused += 1;
                if !uses_unsupported(query) {
                    bad.push(format!("{query:?}: 거절할 까닭이 없다"));
                }
                continue;
            }
            Err(SearchError::TooComplex) => {
                capped += 1;
                if q[1] != "overflow" && !query.contains("4294967294") {
                    bad.push(format!("{query:?}: 상한에 걸렸다"));
                }
                continue;
            }
            Err(e) => {
                if q[1] != json!(e.to_string()) {
                    bad.push(format!("{query:?}: 오류 {e:?} · 정본 {}", q[1]));
                }
                continue;
            }
        };
        if !q[1].is_null() {
            bad.push(format!("{query:?}: 받았다 · 정본 {}", q[1]));
            continue;
        }
        let which = if q[3].is_null() { &all } else { &small };
        let mut want = q[2].as_array().unwrap().iter().peekable();
        for &i in which {
            pairs += 1;
            let w = want.next_if(|w| w[0] == i).map_or(json!([]), |w| w[1].clone());
            let spans = m.spans(texts[i]);
            let got = char_spans(texts[i], &spans);
            if got != w || m.is_match(texts[i]) == spans.is_empty() {
                bad.push(format!("{query:?} × {:?}\n    얻음 {got}\n    정본 {w}", texts[i]));
            }
        }
    }
    println!("검색어 {} · 짝 {pairs} · 거절 {refused} · 상한 {capped} · 갈림 {}", queries.len(), bad.len());
    assert!(pairs > 20_000, "픽스처가 비었다");
    assert!(bad.is_empty(), "{} 갈림\n{}", bad.len(), bad.iter().take(25).cloned().collect::<Vec<_>>().join("\n"));
}

/// 스크롤백과 화면에 걸친 걸음 — 맞은 절대 행·뷰포트와, 마지막 자리의 강조까지 입힌 와이어 행.
#[test]
fn panes_walk_the_same_rows() {
    let doc = doc();
    let (mut hits, mut refused) = (0, 0);
    for case in doc["panes"].as_array().unwrap() {
        let size = |k: &str| case[k].as_u64().unwrap() as usize;
        let mut p = Pane::new(size("cols"), size("rows"), PaneOptions::default());
        p.feed(&B64.decode(case["data"].as_str().unwrap()).unwrap());
        for s in case["searches"].as_array().unwrap() {
            let (q, up) = (s[0].as_str().unwrap(), s[1] == "up");
            let fresh = Pane::new(1, 1, PaneOptions::default()).search(q, up, None);
            if fresh.is_err() {
                refused += 1;
                assert!(q == "re:(" || q == "re:(a)\\1", "{q}");
                // 틀린 식은 앞 검색을 건드리지 않는다.
                let was = (p.search_query().to_owned(), p.match_row(), p.scroll());
                assert!(p.search(q, up, None).is_err());
                assert_eq!(was, (p.search_query().to_owned(), p.match_row(), p.scroll()));
                continue;
            }
            p.clear_match();
            if up { p.scroll_to_live() } else { p.scroll_to_top() }
            for (k, want) in s[2].as_array().unwrap().iter().enumerate() {
                let found = p.search(if k == 0 { q } else { "" }, up, None).unwrap();
                hits += found as usize;
                assert_eq!(json!([p.match_row(), p.scroll()]), *want, "{q} {k}");
            }
            if let Some(want) = s[3].get(0) {
                let rows: Value =
                    p.render(true).rows.iter().map(|r| serde_json::from_str::<Value>(r.json()).unwrap()).collect();
                assert_eq!(rows, *want, "{q} 의 강조");
            }
        }
    }
    assert!(hits > 200 && refused == 12, "{hits} {refused}");
}

/// 되짚기가 폭발하는 식들. 파이썬이면 끝나지 않는다.
#[test]
fn catastrophic_patterns_finish_at_once() {
    let mut line = "a".repeat(40);
    line.push('b');
    let wide = "a".repeat(400);
    let t = Instant::now();
    for (pat, text, want) in [
        ("(a+)+$", &line, false),
        ("^(a+)+$", &line, false),
        ("(a|aa)+$", &line, false),
        ("(a|a)*c", &line, false),
        ("(a*)*c", &wide, false),
        ("((a*)*)*c", &wide, false),
        ("(.*)*(.*)*(.*)*x", &wide, false),
        ("(a?){40}a{40}", &wide, true),
        ("(\\w+\\s*)+:", &wide, false),
        ("(a{0,30}){0,30}c", &wide, false),
        ("(a+)+b", &line, true),
    ] {
        assert_eq!(Matcher::new(&format!("re:{pat}")).unwrap().is_match(text), want, "{pat}");
    }
    assert!(t.elapsed() < Duration::from_secs(5), "{:?}", t.elapsed());
}

/// 터무니없는 되풀이는 상한에서 멎는다.
#[test]
fn huge_repeats_are_refused_at_once() {
    let t = Instant::now();
    for pat in ["a{5000}", "(a{1000}){1000}", "((a{0,99}){0,99}){0,99}", "((((((((((((((a*)*)*)*)*)*)*)*)*)*)*)*)*)*)*",
                "(|a){4294967294}", "((){4294967294}){4294967294}b{5000}"] {
        assert_eq!(Matcher::new(&format!("re:{pat}")).err(), Some(SearchError::TooComplex), "{pat}");
    }
    assert!(Matcher::new("re:((){4294967294}){4294967294}").is_ok());
    assert!(t.elapsed() < Duration::from_secs(2), "{:?}", t.elapsed());
}

/// 아무 글이나 식으로 넣어도 패닉이 없고, 받은 식의 구간은 글자 경계에 서고 겹치지 않는다.
#[test]
fn random_patterns_never_panic() {
    const BITS: [&str; 44] = [
        "a", "B", "가", "é", "👍", "\u{301}", "\n", " ", "0", "9", ".", "*", "+", "?", "{", "}", ",", "1", "(", ")", "[", "]", "^",
        "$", "|", "\\", "-", "(?", ":", "P", "<", ">", "=", "!", "i", "x", "u", "U", "N", "d", "w", "b", "#", "_",
    ];
    let mut seed = 0x9e37_79b9_7f4a_7c15u64;
    let mut roll = move |n: usize| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % n as u64) as usize
    };
    let mut accepted = 0;
    for _ in 0..60_000 {
        let pat: String = (0..roll(14) + 1).map(|_| BITS[roll(BITS.len())]).collect();
        let text: String = (0..roll(20)).map(|_| BITS[roll(20)]).collect();
        let Ok(m) = Matcher::new(&format!("re:{pat}")) else { continue };
        accepted += 1;
        let mut last = 0;
        for (a, b) in m.spans(&text) {
            assert!(a >= last && b > a && text.get(a..b).is_some(), "{pat:?} × {text:?}");
            last = b;
        }
    }
    assert!(accepted > 5_000, "{accepted}");
}

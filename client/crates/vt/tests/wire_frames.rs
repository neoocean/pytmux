//! 와이어 행과 `screen`/`screen-delta` 결정.

use std::sync::Arc;

use serde_json::{Value, json};
use vt::pane::{Pane, PaneOptions};
use vt::screen::Screen;
use vt::wire::{FrameMeta, Matcher, SearchError, SentRows, WireRow, serialize_row};

fn row(build: impl FnOnce(&mut Screen)) -> WireRow {
    let mut s = Screen::new(12, 1);
    build(&mut s);
    serialize_row(s.row(0).unwrap(), 12, &[])
}

fn value(r: &WireRow) -> Value {
    serde_json::from_str(r.json()).unwrap()
}

#[test]
fn runs_split_on_style_and_escape_json() {
    let r = row(|s| {
        s.draw("a\"\\");
        s.select_graphic_rendition(&[1, 31]);
        s.draw("가");
    });
    let v = value(&r);
    assert_eq!(v[0][0], "a\"\\");
    assert_eq!(v[1], json!(["가", {"f": "red", "bo": 1}]));
    assert_eq!(r.runs().map(|(t, _)| t).collect::<String>(), r.text());
}

#[test]
fn search_marks_only_the_hits() {
    let m = Matcher::new("BC").unwrap();
    let v = value(&row(|s| s.draw("abcabc")).highlighted(&m));
    let marked: Vec<&str> = v.as_array().unwrap().iter()
        .filter(|r| r[1].get("b").is_some())
        .map(|r| r[0].as_str().unwrap())
        .collect();
    assert_eq!(marked, ["bc", "bc"]);
    assert_eq!(Matcher::new("re:(a)\\1").err(), Some(SearchError::RegexUnsupported));
    // 길이 상한은 정규식에만 있다.
    let long = "x".repeat(201);
    assert_eq!(Matcher::new(&format!("re:{long}")).err(), Some(SearchError::TooLong));
    assert!(Matcher::new(&long).is_ok());
}

/// 클라가 하듯 프레임을 붙여 화면을 되짓는다.
fn apply(view: &mut Vec<Value>, frame: &Value) {
    if frame["t"] == "screen" {
        *view = frame["rows"].as_array().unwrap().clone();
    } else {
        for r in frame["rows"].as_array().unwrap() {
            view[r[0].as_u64().unwrap() as usize] = r[1].clone();
        }
    }
}

#[test]
fn deltas_rebuild_the_same_screen() {
    let mut p = Pane::new(20, 10, PaneOptions::default());
    let (mut sent, mut view, mut kinds) = (SentRows::default(), Vec::new(), Vec::new());
    let steps: [&[u8]; 6] = [
        b"one\r\ntwo\r\nthree",
        b"\x1b[2;1HTWO",
        b"",
        b"\x1b[?1049halt",
        b"\x1b[2J\x1b[H1\r\n2\r\n3\r\n4\r\n5\r\n6\r\n7\r\n8",
        b"\x1b[?1049l",
    ];
    for data in steps {
        p.feed(data);
        let f = p.render(true);
        let meta = FrameMeta {
            pane: 7,
            cursor: f.cursor,
            wrap: &f.wrap,
            top: f.top,
            scroll: p.scroll(),
            alt: p.alt_active(),
            switch: None,
        };
        let v: Value = serde_json::from_str(&sent.next_frame(&f.rows, &meta)).unwrap();
        apply(&mut view, &v);
        assert_eq!(view, f.rows.iter().map(|r| value(r)).collect::<Vec<_>>());
        assert_eq!(v["pane"], 7);
        let n = v["rows"].as_array().unwrap().len();
        kinds.push((v["t"].as_str().unwrap().to_owned(), n, v.get("alt").cloned()));
    }
    let want = [
        ("screen", 10, Some(json!(false))),
        ("screen-delta", 1, None),
        ("screen-delta", 0, None),
        ("screen-delta", 3, Some(json!(true))),
        ("screen", 10, Some(json!(true))), // 여덟 행이 바뀌면 70% 를 넘는다
        ("screen", 10, Some(json!(false))),
    ];
    assert_eq!(kinds, want.map(|(k, n, a)| (k.to_owned(), n, a)));
}

#[test]
fn delta_ratio_boundary_and_size_change() {
    let mk = |tag: &str| Arc::new(row(|s| s.draw(tag)));
    let base: Vec<_> = (0..10).map(|_| mk("x")).collect();
    let meta = FrameMeta::default();
    for (changed, delta) in [(7, true), (8, false)] {
        let mut sent = SentRows::default();
        sent.set(&base, false);
        let next: Vec<_> = (0..10).map(|i| mk(if i < changed { "y" } else { "x" })).collect();
        assert_eq!(sent.next_frame(&next, &meta).contains("screen-delta"), delta, "{changed}");
        assert!(sent.next_frame(&next[..9], &meta).starts_with("{\"t\":\"screen\","));
        sent.forget();
        assert!(sent.next_frame(&next[..9], &meta).starts_with("{\"t\":\"screen\","));
    }
}

//! 콘텐츠 탭 키 표·스크롤 산수 적합성(pytmux-748) — 정본 `clientcontent.py` 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/content_keys.json`, 생성기 = `client/scripts/gen_content_keys.py`(정본을 직접 import).
//! 표는 **전수**로(양방향), 스크롤은 사례마다 정본이 낸 자리와 같아야 한다. 표 밖 글자 키는 `None`(= 삼킨다).

use base::{Key, Mods};
use proto::content::{
    CONTENT_GLYPH, CONTENT_KEYS, ContentAction, WHEEL_LINES, apply_scroll, key_action, key_name,
};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/content_keys.json")).expect("content_keys.json")
}

fn action_of(v: &Value) -> ContentAction {
    let name = v[0].as_str().unwrap();
    let arg = v[1].as_i64().unwrap();
    match name {
        "line" => ContentAction::Line(arg),
        "page" => ContentAction::Page(arg),
        "top" => ContentAction::Top,
        "bottom" => ContentAction::Bottom,
        "close" => ContentAction::Close,
        other => panic!("정본에 새 동작이 생겼다: {other}"),
    }
}

fn key_of(name: &str) -> Key {
    match name {
        "up" => Key::Up,
        "down" => Key::Down,
        "pageup" => Key::PageUp,
        "pagedown" => Key::PageDown,
        "home" => Key::Home,
        "end" => Key::End,
        "space" => Key::Char(' '),
        c => {
            let mut it = c.chars();
            let ch = it.next().unwrap();
            assert!(it.next().is_none(), "이름 {c} 를 모른다");
            Key::Char(ch)
        }
    }
}

#[test]
fn key_table_equals_canon_both_ways() {
    let f = fixture();
    let canon = f["keys"].as_object().unwrap();
    for (name, v) in canon {
        assert_eq!(
            key_action(key_of(name), Mods::NONE),
            Some(action_of(v)),
            "정본 키 {name} 를 Rust 가 다르게 읽는다"
        );
    }
    for (name, _) in CONTENT_KEYS {
        assert!(canon.contains_key(*name), "Rust 표에만 있는 키 {name}");
    }
    assert_eq!(CONTENT_KEYS.len(), canon.len());
    assert_eq!(WHEEL_LINES, f["wheel_lines"].as_i64().unwrap());
    assert_eq!(CONTENT_GLYPH, f["glyph"].as_str().unwrap());
}

#[test]
fn keys_outside_the_table_are_swallowed() {
    let f = fixture();
    let canon = f["keys"].as_object().unwrap();
    for c in (0x20u8..0x7f).map(char::from) {
        let name = key_name(Key::Char(c), Mods::NONE).unwrap();
        if canon.contains_key(&name) {
            continue;
        }
        assert_eq!(key_action(Key::Char(c), Mods::NONE), None, "표 밖 {c:?} 가 동작이 됐다");
    }
    assert_eq!(key_action(Key::Char('k'), Mods::CTRL), None);
    assert_eq!(key_action(Key::Up, Mods::CTRL), None);
    for k in [Key::Enter, Key::Tab, Key::Backspace, Key::Delete, Key::Left, Key::Right] {
        assert_eq!(key_action(k, Mods::NONE), None, "{k:?}");
    }
}

#[test]
fn scroll_arithmetic_matches_canon_cases() {
    let f = fixture();
    let cases = f["cases"].as_array().unwrap();
    assert!(cases.len() > 50, "사례가 너무 적다");
    for c in cases {
        let key = c["key"].as_str().unwrap();
        let (total, rows) = (c["total"].as_u64().unwrap() as usize, c["rows"].as_u64().unwrap() as usize);
        let (start, expect) = (c["start"].as_u64().unwrap() as usize, c["expect"].as_u64().unwrap() as usize);
        let act = key_action(key_of(key), Mods::NONE).unwrap();
        assert_eq!(apply_scroll(act, start, rows, total), expect, "{key}: total={total} rows={rows} start={start}");
    }
}

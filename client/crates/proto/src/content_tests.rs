//! 콘텐츠 패널 상태·불신 입력 오라클(pytmux-746).

use super::*;
use crate::message::ServerMessage;
use crate::session::SessionState;

fn layout(content_panes: &[i64], shell_panes: &[i64]) -> ServerMessage {
    let mut panes: Vec<Value> = Vec::new();
    for id in content_panes {
        panes.push(json!({"id": id, "x": 0, "y": 0, "w": 10, "h": 3, "content": {"kind": "about", "args": {}}}));
    }
    for id in shell_panes {
        panes.push(json!({"id": id, "x": 0, "y": 0, "w": 10, "h": 3}));
    }
    serde_json::from_value(json!({"t": "layout", "cols": 80, "rows": 24, "panes": panes,
        "active": content_panes.first().or(shell_panes.first()).copied().unwrap_or(0)}))
    .unwrap()
}

fn content_msg(pane: i64, data: Value) -> ServerMessage {
    serde_json::from_value(json!({"t": "content", "pane": pane, "kind": "about", "data": data})).unwrap()
}

#[test]
fn content_fields_decode_and_old_frames_are_unchanged() {
    let mut st = SessionState::new();
    st.apply(layout(&[5], &[6]));
    let lay = st.layout().unwrap();
    assert_eq!(lay.panes[0].content.as_ref().unwrap().kind, "about");
    assert!(lay.panes[1].content.is_none(), "칸 없는 패널은 셸 패널");
    assert!(st.content(5).is_some() && st.content(6).is_none());
    assert_eq!(st.active_content().map(|(id, _)| id), Some(5));
    let status: ServerMessage = serde_json::from_value(json!({"t": "status", "windows": [
        {"index": 0, "name": "sh", "active": false},
        {"index": 1, "name": "about", "active": true, "kind": "content", "content": "about"}]}))
    .unwrap();
    st.apply(status);
    assert_eq!(st.content_tab_kind(0), None);
    assert_eq!(st.content_tab_kind(1), Some("about"));
    assert_eq!(st.tabs().tabs.len(), 2, "탭 목록 해독은 종전과 같다");
}

#[test]
fn request_content_is_queued_exactly_once_when_first_seen() {
    let mut st = SessionState::new();
    st.apply(layout(&[5], &[6]));
    assert_eq!(st.take_content_requests(), vec![5], "처음 보일 때 정확히 하나(셸 패널은 없다)");
    assert!(st.take_content_requests().is_empty());
    st.apply(layout(&[5], &[6]));
    assert!(st.take_content_requests().is_empty(), "두 번째 layout 에는 0");
    // 사라졌다 다시 나타나면 새 패널이다.
    st.apply(layout(&[], &[6]));
    st.apply(layout(&[5], &[6]));
    assert_eq!(st.take_content_requests(), vec![5]);
    assert_eq!(request_frame(5)["action"], "request_content");
}

#[test]
fn content_reply_lands_on_the_pane_and_stray_ones_are_dropped() {
    let mut st = SessionState::new();
    st.apply(layout(&[5], &[]));
    assert!(st.apply(content_msg(5, json!({"app": {"name": "pytmux"}}))));
    let c = st.content(5).unwrap();
    assert_eq!(c.data.as_ref().unwrap()["app"]["name"], "pytmux");
    assert!(c.received.is_some());
    assert!(!st.apply(content_msg(99, json!({"a": 1}))), "모르는 패널의 회신은 버린다");
    assert!(st.apply(content_msg(5, Value::Null)));
    assert!(st.content(5).unwrap().data.is_none(), "null 회신 = 자료 없음");
    assert_eq!(st.scroll_content(5, 10, 4), Some(4));
    assert_eq!(st.scroll_content(5, -99, 4), Some(0));
}

#[test]
fn hostile_data_is_bounded_and_stripped() {
    let big = json!({"x": "a".repeat(MAX_DATA_BYTES + 1)});
    assert!(sanitize_data(&big).is_none(), "크기 폭탄");
    assert!(sanitize_data(&json!([1, 2])).is_none(), "객체가 아니다");
    let d = sanitize_data(&json!({"s": "a\u{1b}[31mb\u{7}\nc", "l": vec![0; 5000]})).unwrap();
    assert_eq!(d["s"], "a[31mb\nc", "제어문자는 떼고 줄바꿈은 남긴다");
    assert_eq!(d["l"].as_array().unwrap().len(), 1000);
    // 문서 칸은 줄바꿈도 공백으로 접고 길이를 자른다.
    let long = "z".repeat(500);
    let blocks = doc(&json!({"server": {"version": format!("v\u{1b}{long}")}}), &ClientInfo::default());
    let DocBlock::Kv { value, .. } = &blocks[4] else { panic!("{:?}", blocks[4]) };
    assert!(!value.contains('\u{1b}') && value.chars().count() <= MAX_FIELD + 1);
    // 깊이 폭탄
    let mut deep = json!(1);
    for _ in 0..50 {
        deep = json!({ "k": deep });
    }
    assert!(sanitize_data(&deep).is_some());
}

#[test]
fn missing_server_data_renders_dashes_not_a_crash() {
    let blocks = doc(&Value::Null, &ClientInfo::default());
    assert!(matches!(&blocks[0], DocBlock::Heading(_)));
    let DocBlock::Kv { value, .. } = &blocks[4] else { panic!() };
    assert_eq!(value, "-");
}

#[test]
fn release_note_items_survive_the_sanitizer_at_every_depth() {
    // pytmux-843: 항목을 트리가 아니라 평평한 목록 + depth 로 싣는 까닭 — `sanitize_data` 의 깊이 상한
    // (MAX_DEPTH)이 트리의 맨 아래 겹을 Null 로 바꿔 글이 사라진다. 평평하면 세 겹 다 산다.
    let data = json!({"versions": [{"date": "2026-10-02", "label": "금요일", "items": [
        {"text": "맨 위", "depth": 0}, {"text": "하위", "depth": 1}, {"text": "하위의 하위", "depth": 2}]}]});
    let clean = sanitize_data(&data).expect("sanitize");
    let texts: Vec<String> = release_notes_doc(&clean)
        .into_iter()
        .filter_map(|b| if let DocBlock::Text(t) = b { Some(t) } else { None })
        .collect();
    assert_eq!(texts, ["• 맨 위", "  – 하위", "    – 하위의 하위"]);
    // 같은 내용을 중첩 트리로 실으면 맨 아래 겹이 깎인다(위 설계의 대조군).
    let tree = json!({"versions": [{"items": [{"children": [{"children": [{"text": "x"}]}]}]}]});
    let t = sanitize_data(&tree).unwrap();
    assert!(t["versions"][0]["items"][0]["children"][0]["children"][0].is_null());
}

#[test]
fn the_cap_holds_a_release_note_feed_of_several_hundred_kilobytes() {
    // 실제 피드 자료가 2026-12-09 에 220 KB — 종전 상한(256 KiB)이었으면 곧 통째로 버려졌다.
    let item = json!({"text": "가".repeat(300), "depth": 0});
    let v = json!({"date": "2026-01-01", "items": vec![item; 100]});
    let data = json!({"versions": vec![v; 8]});
    assert!(serde_json::to_string(&data).unwrap().len() > 600 * 1024);
    assert!(sanitize_data(&data).is_some());
}

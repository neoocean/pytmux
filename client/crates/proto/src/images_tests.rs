use super::*;
use crate::message::ServerMessage;

fn meta(hash: &str, size: usize) -> ImageMeta {
    ImageMeta { hash: hash.into(), fmt: 100, w: 20, h: 40, size }
}

fn pl(hash: &str, row: i64) -> Placement {
    Placement { hash: hash.into(), row, col: 1, cols: 4, rows: 2, z: 0, x: 0, y: 0, src: [0; 4] }
}

fn b64(bytes: &[u8]) -> String {
    crate::command::b64_encode(bytes)
}

#[test]
fn put_then_place_requests_the_bytes_once() {
    let mut s = ImageStore::default();
    s.put(meta("h1", 6));
    assert!(s.take_requests().is_empty(), "배치 전에는 안 청한다");
    assert!(s.place(3, false, vec![pl("h1", 5)]));
    assert_eq!(s.take_requests(), vec!["h1".to_owned()]);
    assert!(!s.place(3, false, vec![pl("h1", 5)]), "같은 목록은 변화가 아니다");
    assert!(s.take_requests().is_empty(), "이미 청한 것을 또 청했다");
}

#[test]
fn chunks_assemble_in_order_and_complete_only_at_the_end() {
    let mut s = ImageStore::default();
    s.put(meta("h1", 6));
    s.place(3, false, vec![pl("h1", 5)]);
    s.take_requests();
    assert!(!s.data("h1", 0, 6, &b64(b"abc")));
    assert!(s.image("h1").is_none());
    assert!(s.data("h1", 3, 6, &b64(b"def")), "다 모였는데 그릴 수 있다고 안 했다");
    let (m, bytes) = s.image("h1").unwrap();
    assert_eq!((m.w, bytes.as_slice()), (20, &b"abcdef"[..]));
}

#[test]
fn out_of_order_or_wrong_total_drops_and_rerequests_on_next_place() {
    let mut s = ImageStore::default();
    s.put(meta("h1", 6));
    s.place(3, false, vec![pl("h1", 5)]);
    s.take_requests();
    assert!(!s.data("h1", 3, 6, &b64(b"def")), "차례가 어긋난 조각을 받았다");
    assert!(!s.data("h1", 0, 7, &b64(b"abcdefg")), "총량이 메타와 다른 조각을 받았다");
    s.place(3, false, vec![pl("h1", 6)]);
    assert_eq!(s.take_requests(), vec!["h1".to_owned()]);
}

#[test]
fn unrequested_data_is_ignored() {
    let mut s = ImageStore::default();
    s.put(meta("h1", 3));
    assert!(!s.data("h1", 0, 3, &b64(b"abc")));
    assert!(s.image("h1").is_none());
}

#[test]
fn insane_meta_is_dropped() {
    let mut s = ImageStore::default();
    s.put(ImageMeta { hash: "big".into(), fmt: 100, w: 5000, h: 10, size: 10 });
    s.put(ImageMeta { hash: "raw".into(), fmt: 32, w: 2, h: 2, size: 15 });
    s.put(ImageMeta { hash: "fmt".into(), fmt: 7, w: 2, h: 2, size: 4 });
    s.place(1, false, vec![pl("big", 0), pl("raw", 0), pl("fmt", 0)]);
    assert!(s.take_requests().is_empty(), "상한을 넘는 메타로 바이트를 청했다");
}

#[test]
fn empty_list_and_dead_panes_release_bytes() {
    let mut s = ImageStore::default();
    s.put(meta("h1", 3));
    s.place(3, false, vec![pl("h1", 5)]);
    s.take_requests();
    s.data("h1", 0, 3, &b64(b"abc"));
    assert!(s.image("h1").is_some());
    s.retain_panes(&[4]);
    assert!(s.placements(3).is_none() && s.image("h1").is_none(), "사라진 패널의 그림이 남았다");
    // 다시 보이면 다시 청한다(서버는 해시 캐시).
    s.place(4, false, vec![pl("h1", 0)]);
    assert_eq!(s.take_requests(), vec!["h1".to_owned()]);
    assert!(s.place(4, false, vec![]));
    assert!(s.placements(4).is_none());
}

#[test]
fn wire_shapes_parse_into_the_store() {
    let mut st = crate::session::SessionState::new();
    let msgs = [
        r#"{"t":"img-put","pane":3,"hash":"h1","fmt":100,"w":20,"h":40,"size":3}"#,
        r#"{"t":"img-place","pane":3,"alt":false,"placements":[
            {"hash":"h1","row":7,"col":1,"cols":4,"rows":2,"z":0,"x":0,"y":0,"src":[0,0,20,40]}]}"#,
    ];
    let mut changed = false;
    for raw in msgs {
        let msg: ServerMessage = serde_json::from_str(raw).unwrap();
        assert_ne!(msg.kind(), "unknown", "{raw}");
        changed |= st.apply(msg);
    }
    assert!(changed);
    assert_eq!(st.take_image_requests(), vec!["h1".to_owned()]);
    let data: ServerMessage = serde_json::from_str(&format!(
        r#"{{"t":"img-data","hash":"h1","off":0,"total":3,"data":"{}"}}"#,
        b64(b"abc")
    ))
    .unwrap();
    assert!(st.apply(data), "다 모인 그림이 다시 그리기를 안 불렀다");
    let place = st.images().placements(3).unwrap();
    assert_eq!((place.alt, place.list[0].row, place.list[0].src), (false, 7, [0, 0, 20, 40]));
    assert!(st.images().image("h1").is_some());
}

/// pytmux-892 — 서버가 플레이스홀더 줄 띠에 `box`(가상 배치 상자 + 띠 자리)를 더 싣는다. 정본 TUI 의 호스트
/// 통과용이라 GUI 는 모르는 칸으로 **무시한다**(serde 기본) — 띠는 지금처럼 `src` 로 그린다.
#[test]
fn placeholder_band_box_field_is_ignored() {
    let mut st = crate::session::SessionState::new();
    st.apply(serde_json::from_str(r#"{"t":"img-put","pane":3,"hash":"h1","fmt":100,"w":20,"h":40,"size":3}"#).unwrap());
    let msg: ServerMessage = serde_json::from_str(
        r#"{"t":"img-place","pane":3,"alt":false,"placements":[
            {"hash":"h1","row":2,"col":4,"cols":3,"rows":1,"z":0,"x":0,"y":0,"src":[0,0,20,13],"box":[7,3,0,2]}]}"#,
    )
    .unwrap();
    assert_ne!(msg.kind(), "unknown");
    assert!(st.apply(msg));
    let place = st.images().placements(3).unwrap();
    assert_eq!((place.list[0].col, place.list[0].cols, place.list[0].src), (4, 3, [0, 0, 20, 13]));
}

#[test]
fn img_get_frame_is_the_shape_serverio_reads() {
    // 정본 `serverio.handle_client` 의 `mt == "img-get"` 갈래가 `msg["hash"]` 를 읽는다.
    let frame = crate::command::Outgoing::ImgGet { hash: "h1".into() }.to_frame();
    assert_eq!(frame, serde_json::json!({"t": "img-get", "hash": "h1"}));
}

#[test]
fn caps_advertise_img() {
    assert!(crate::message::CAPS.contains(&"img"), "img 를 광고 안 하면 서버가 그림을 한 장도 안 보낸다");
}

#[test]
fn a_layout_without_the_pane_drops_its_placements() {
    let mut st = crate::session::SessionState::new();
    st.apply(serde_json::from_str(r#"{"t":"img-put","pane":3,"hash":"h1","fmt":100,"w":2,"h":2,"size":3}"#).unwrap());
    st.apply(serde_json::from_str(r#"{"t":"img-place","pane":3,"placements":[{"hash":"h1","row":0,"col":0,"cols":1,"rows":1}]}"#).unwrap());
    assert!(st.images().placements(3).is_some());
    st.apply(serde_json::from_str(r#"{"t":"layout","cols":80,"rows":24,"panes":[{"id":4,"x":0,"y":0,"w":80,"h":24}],"active":4}"#).unwrap());
    assert!(st.images().placements(3).is_none());
}

fn raw(hash: &str, w: u32, h: u32) -> ImageMeta {
    ImageMeta { hash: hash.into(), fmt: 32, w, h, size: w as usize * h as usize * 4 }
}

/// 받아 둔 바이트 — `put` → `place` → 청구 → `data` 까지. 돌려준 값 = 바이트 수.
fn load(s: &mut ImageStore, pane: i64, hash: &str, w: u32, h: u32) -> usize {
    let m = raw(hash, w, h);
    let size = m.size;
    s.put(m);
    s.place(pane, false, vec![pl(hash, 0)]);
    assert_eq!(s.take_requests(), vec![hash.to_owned()]);
    assert!(s.data(hash, 0, size, &b64(&vec![7u8; size])));
    size
}

#[test]
fn animation_frames_come_back_without_a_second_request() {
    // 서버 자동 재생(pytmux-793 후속 6회차): 지금 프레임이 바뀌면 배치의 hash 만 바뀐다. 한 바퀴
    // 돈 뒤 같은 프레임이 다시 오면 쥐고 있던 바이트로 곧바로 그린다 — 다시 청하지 않는다.
    let mut s = ImageStore::default();
    load(&mut s, 3, "f1", 2, 1);
    load(&mut s, 3, "f2", 2, 1);
    assert_eq!(s.unplaced_bytes(), 8, "배치를 잃은 f1 을 쥐지 않았다");
    assert!(s.place(3, false, vec![pl("f1", 0)]), "프레임이 바뀌었는데 변화가 아니라고 했다");
    assert!(s.take_requests().is_empty(), "반복 재생이 쥐고 있던 프레임을 다시 청했다");
    assert!(s.image("f1").is_some() && s.image("f2").is_some());
    assert_eq!(s.unplaced_bytes(), 8, "다시 가리킨 f1 이 LRU 에 남았거나 f2 를 안 쥐었다");
}

#[test]
fn unplaced_bytes_are_capped_oldest_first() {
    let mut s = ImageStore::default();
    // 한 장 = 상한의 절반 — 둘까지는 쥐고 셋째에서 가장 오래된 것을 놓는다.
    let (w, h) = (4096, (KEEP_UNPLACED_BYTES / 2 / 4 / 4096) as u32);
    load(&mut s, 3, "a", w, h);
    load(&mut s, 3, "b", w, h);
    load(&mut s, 3, "c", w, h);
    load(&mut s, 3, "d", 1, 1);
    assert!(s.image("a").is_none(), "상한을 넘었는데 가장 오래된 것을 안 놓았다");
    assert!(s.image("b").is_some() && s.image("c").is_some());
    assert!(s.unplaced_bytes() <= KEEP_UNPLACED_BYTES);
    // 다시 가리키면 LRU 의 끝으로 간다 — 다음에 놓일 차례가 뒤로 밀린다.
    s.place(3, false, vec![pl("b", 0)]);
    s.place(3, false, vec![pl("d", 0)]);
    load(&mut s, 3, "e", w, h);
    assert!(s.image("c").is_none() && s.image("b").is_some(), "최근에 쓴 것을 먼저 놓았다");
    // 상한보다 큰 한 장은 쥐지 않는다(종전처럼 다시 청한다).
    let mut t = ImageStore::default();
    let n = load(&mut t, 1, "huge", 4096, h * 2 + 1);
    assert!(n > KEEP_UNPLACED_BYTES);
    t.place(1, false, vec![]);
    assert!(t.image("huge").is_none() && t.unplaced_bytes() == 0);
}

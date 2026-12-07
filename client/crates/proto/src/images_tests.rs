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

//! 패널 전체의 성질 — 조각 경계 · 행 캐시 · 뷰포트 · 상태 넘기기.

use base64::Engine as _;
use serde_json::Value;
use vt::pane::{Pane, PaneEvent, PaneOptions};

fn pane(cols: usize, rows: usize) -> Pane {
    let opts = PaneOptions {
        prewrap_heuristic: false,
        reply_to_child: true,
        history_limit: Some(100),
        ..Default::default()
    };
    Pane::new(cols, rows, opts)
}

/// 픽스처의 말뭉치를 바이트 조각으로만 쓴다.
fn corpus() -> Vec<Vec<Vec<u8>>> {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/vt_screen.json");
    let doc: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    let decode = |s: &Value| {
        base64::engine::general_purpose::STANDARD.decode(s[1].as_str().unwrap()).unwrap()
    };
    doc["cases"].as_array().unwrap().iter()
        .map(|c| c["steps"].as_array().unwrap().iter().filter(|s| s[0] == "feed").map(decode).collect())
        .collect()
}

/// 눈에 보이는 것 전부 — 화면·커서·이어짐·스크롤백.
fn look(p: &mut Pane) -> (Vec<String>, String) {
    let f = p.render(true);
    let hist = (0..p.history_len())
        .map(|i| p.serialize_abs_row(i).unwrap().json().to_owned())
        .collect::<Vec<_>>();
    let rows = f.rows.iter().map(|r| r.json().to_owned()).chain(hist).collect();
    (rows, format!("{:?} {:?} {} {}", f.cursor, f.wrap, f.top, p.alt_active()))
}

#[test]
fn slicing_the_stream_changes_nothing() {
    for (i, chunks) in corpus().iter().enumerate() {
        let data = chunks.concat();
        let mut whole = pane(24, 8);
        whole.feed(&data);
        let want = (look(&mut whole), whole.take_replies());
        for size in [1, 5, 64] {
            let mut p = pane(24, 8);
            data.chunks(size).for_each(|c| p.feed(c));
            assert_eq!((look(&mut p), p.take_replies()), want, "표본 {i} · 조각 {size}");
        }
    }
}

#[test]
fn cached_rows_equal_a_fresh_render() {
    for (i, chunks) in corpus().iter().enumerate() {
        let data = chunks.concat();
        // 정본의 버릇을 그대로 옮긴 자리: 사설 표시 없는 `CSI 160` 은 DECSCNM 을 바꾸면서 행을
        // dirty 로 안 찍어, 캐시가 옛 행을 보인다.
        if data.windows(5).any(|w| w == b"\x1b[160") {
            continue;
        }
        let (mut cached, mut seen) = (pane(24, 8), Vec::new());
        for piece in data.chunks(23) {
            seen.push(piece.to_vec());
            cached.feed(piece);
            cached.render(true);
        }
        let mut fresh = pane(24, 8);
        seen.iter().for_each(|c| fresh.feed(c));
        assert_eq!(look(&mut cached), look(&mut fresh), "표본 {i}");
    }
}

#[test]
fn unchanged_rows_are_shared_not_rebuilt() {
    let mut p = pane(20, 5);
    p.feed(b"a\r\nb\r\nc\r\nd\r\ne");
    let a = p.render(true);
    p.feed(b"\r\nf"); // 한 줄 밀림
    let b = p.render(true);
    for y in 0..4 {
        assert!(std::sync::Arc::ptr_eq(&a.rows[y + 1], &b.rows[y]), "행 {y}");
    }
    assert_eq!(b.rows[4].text().trim_end(), "f");
}

#[test]
fn arbitrary_bytes_never_panic() {
    let mut x = 0x9e37_79b9_7f4a_7c15u64;
    let mut next = || {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        x
    };
    const BITS: [&[u8]; 14] = [
        b"\x1b[", b"\x1b]", b"\x1b", b";", b"9999", b"?", b"H", b"m", b"r", b"\x1b[?1049h", b"\x07",
        b"\xea\xb0\x80", b"\xf0\x9f\x91\x8d", b"\xef\xb8\x8f",
    ];
    for round in 0..400 {
        let mut p = pane(1 + (round % 9), 1 + (round % 5));
        for _ in 0..60 {
            let r = next();
            if r % 3 == 0 {
                p.feed(&r.to_le_bytes());
            } else {
                p.feed(BITS[(r >> 8) as usize % BITS.len()]);
            }
            match r >> 60 {
                0 => p.resize((r >> 16) as usize % 12, (r >> 24) as usize % 6),
                1 => p.scroll_by((r >> 16) as i8 as i64),
                2 => drop(p.render(true)),
                3 => drop(p.search("9", r & 1 == 0, None)),
                _ => {}
            }
        }
        look(&mut p);
        p.extract_range(i64::MIN, i64::MIN, i64::MAX, i64::MAX);
        let state = p.export_state();
        pane(3, 3).import_state(&state);
    }
}

#[test]
fn garbage_state_is_ignored() {
    for text in ["null", "[]", "{}", r#"{"history":3,"viewport":[1],"cursor":"x","kbd_main":{"a":1},"alt_active":true}"#,
                 r#"{"cursor":[-5,1e30],"mok":-1,"mouse_modes":[-1,"x",null],"history":"\u001b[99999999999H"}"#] {
        let mut p = pane(5, 3);
        p.import_state(&serde_json::from_str(text).unwrap());
        p.feed(b"ok");
        p.render(true);
    }
}

#[test]
fn scrolled_view_stays_on_its_line_until_the_alt_screen() {
    let mut p = pane(10, 3);
    for i in 0..20 {
        p.feed(format!("r{i}\r\n").as_bytes());
    }
    p.scroll_by(5);
    let before = p.render(true).rows[0].text().to_owned();
    p.feed(b"x\r\ny\r\n");
    assert_eq!(p.render(true).rows[0].text(), before);
    // 의도한 차이: 한 조각에 대체 화면을 다녀오면 라이브에 남는다(정본은 밀린 만큼 떠오른다).
    p.feed(b"\x1b[?1049h\x1b[?1049lz\r\nz\r\nz\r\n");
    assert_eq!(p.scroll(), 0);
}

#[test]
fn dropped_rows_move_the_match_and_are_announced() {
    let mut p = pane(10, 3);
    for i in 0..60 {
        p.feed(format!("r{i}\r\n").as_bytes());
    }
    assert!(p.search("r50", true, None).unwrap());
    let at = p.match_row().unwrap();
    p.take_events();
    for i in 60..130 {
        p.feed(format!("r{i}\r\n").as_bytes());
    }
    let dropped: usize = p.take_events().iter()
        .map(|e| if let PaneEvent::ScrollbackDropped { n } = e { *n } else { 0 })
        .sum();
    assert!(dropped > 0);
    assert_eq!(p.match_row(), Some(at - dropped));
    assert_eq!(p.row_text(at - dropped).unwrap(), "r50");
}

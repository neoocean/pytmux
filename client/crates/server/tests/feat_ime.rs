//! 한/영 기능을 정본의 답과 맞댄다(픽스처 = `scripts/gen_feat_ime_fixture.py`).

use std::collections::BTreeMap;

use serde_json::Value;
use server::features::ime::{cells, fix};
use server::features::overlays::PaneRect;
use vt::pane::{Pane, PaneOptions};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/ime.json")).unwrap()
}

fn why(r: Result<(), &'static str>) -> Value {
    r.err().map_or(Value::Null, Into::into)
}

#[test]
fn constants_match() {
    let c = &fixture()["const"];
    assert_eq!(c["wait_default"], fix::WAIT_DEFAULT_MS);
    assert_eq!(c["wait_max"], fix::WAIT_MAX_MS);
    assert_eq!(c["poll"], fix::POLL);
    assert_eq!(c["other_ms"].as_f64().unwrap(), fix::OTHER_CLIENT * 1000.0);
    assert_eq!(c["max_text"], fix::MAX_TEXT);
    assert_eq!(c["bs"], serde_json::json!([fix::BACKSPACE]));
    assert_eq!(c["caps"], serde_json::json!(fix::CAPS));
}

#[test]
fn requests_are_read_and_answered_the_same() {
    for case in fixture()["requests"].as_array().unwrap() {
        let msg = case["msg"].as_object().unwrap();
        let got = fix::Request::parse(msg).map(|r| {
            serde_json::json!({
                "pane": r.pane, "expect": r.expect, "replace": r.replace, "then": r.then, "wait_ms": r.wait_ms,
                "check_left": r.check_left, "check_prompt": r.check_prompt, "bytes": r.bytes(),
            })
        });
        assert_eq!(got.unwrap_or_default(), case["req"], "{msg:?}");
        assert_eq!(fix::fallback(msg), case["fallback"], "{msg:?}");
        assert_eq!(fix::reply(msg, Ok(())), case["ok"], "{msg:?}");
        assert_eq!(fix::reply(msg, Err("echo")), case["no"], "{msg:?}");
    }
}

#[test]
fn the_text_left_of_the_cursor_is_judged_the_same() {
    let doc = fixture();
    let rows = doc["screens"].as_array().unwrap();
    assert!(rows.len() > 300);
    for r in rows {
        let n = |i: usize| r[i].as_u64().unwrap() as usize;
        let on = |i: usize| r[i].as_bool().unwrap();
        let mut p = Pane::new(n(0), n(1), PaneOptions::default());
        p.feed(r[2].as_str().unwrap().as_bytes());
        let got = fix::check_screen(p.screen(), r[3].as_str().unwrap(), on(4), on(5), on(6));
        assert_eq!(why(got), r[7], "{r}");
    }
}

#[test]
fn the_line_discipline_gate_is_the_same() {
    for r in fixture()["tty"].as_array().unwrap() {
        let modes = fix::TtyModes {
            canon: r[0].as_bool().unwrap(),
            echo: r[1].as_bool().unwrap(),
            iutf8: r[2].as_bool(),
            erase: r[3].as_u64().map(|v| v as u8),
        };
        assert_eq!(
            why(fix::tty_gate(Some(modes), r[4].as_str().unwrap())),
            r[5],
            "{r}"
        );
    }
    assert_eq!(fix::tty_gate(None, "안녕"), Ok(()));
}

#[test]
fn facts_outside_the_screen_come_first() {
    let mut p = Pane::new(20, 3, PaneOptions::default());
    p.feed(b"$ dk");
    let msg = serde_json::json!({"pane": 1, "expect": "dk", "replace": "x", "then": " ", "fallback": "f"});
    let msg = msg.as_object().unwrap();
    let ask = |f: fix::Facts| fix::fix(msg, &f, p.screen());
    let fine = fix::Facts::default();
    assert_eq!(ask(fine), (Ok(()), b"\x7f\x7fx ".to_vec()));
    assert_eq!(
        ask(fix::Facts { alt: true, ..fine }),
        (Err("alt"), b"f".to_vec())
    );
    // Claude 의 전체화면은 줄 편집기라 통과한다.
    assert_eq!(
        ask(fix::Facts {
            alt: true,
            claude: true,
            ..fine
        })
        .0,
        Ok(())
    );
    assert_eq!(
        ask(fix::Facts {
            alt: true,
            other: true,
            ..fine
        })
        .0,
        Err("alt")
    );
    assert_eq!(
        ask(fix::Facts {
            other: true,
            ..fine
        })
        .0,
        Err("other")
    );
    let mut strict = msg.clone();
    strict.insert("check_prompt".into(), true.into());
    let claude = fix::Facts {
        claude: true,
        ..fine
    };
    assert_eq!(fix::fix(&strict, &claude, p.screen()).0, Err("prompt"));
    strict.insert("expect".into(), "".into());
    assert_eq!(
        fix::fix(&strict, &fine, p.screen()),
        (Err("bad"), b"f".to_vec())
    );
}

#[test]
fn the_badge_sits_where_the_original_puts_it() {
    let doc = fixture();
    let mut missing = 0;
    for r in doc["badges"].as_array().unwrap() {
        let b = |i: usize| r[3][i].as_i64().unwrap();
        let pane = PaneRect {
            id: 1,
            x: b(0),
            y: b(1),
            w: b(2),
            h: b(3),
        };
        let got = cells::run(
            r[0].as_str().unwrap(),
            &pane,
            r[1].as_i64(),
            r[2].as_i64().unwrap(),
        );
        missing += usize::from(got.is_none());
        assert_eq!(
            serde_json::json!(got.into_iter().collect::<Vec<_>>()),
            r[4],
            "{r}"
        );
    }
    assert!(missing > 0);
    for r in doc["shown"].as_array().unwrap() {
        let facts: BTreeMap<String, String> = serde_json::from_value(r[1].clone()).unwrap();
        let got = cells::label(r[0].as_bool().unwrap(), &facts).map(|l| format!("[{l}]"));
        assert_eq!(serde_json::json!(got), r[2], "{r}");
    }
}

/// 임의의 화면과 요청에서 패닉하지 않는다.
#[test]
fn odd_screens_do_not_panic() {
    let mut seed = 0x2545_f491_4f6c_dd1du64;
    let mut next = |n: u64| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed % n
    };
    let parts = [
        "a",
        "가",
        " ",
        "\r\n",
        "\u{301}",
        "\x1b[H",
        "\x1b[3G",
        "\x1b[2J",
        "\x1b[90m",
        "👨‍👩‍👧",
        "\x08",
        "│",
    ];
    for _ in 0..400 {
        let mut p = Pane::new(
            1 + next(9) as usize,
            1 + next(4) as usize,
            PaneOptions::default(),
        );
        for _ in 0..next(40) {
            p.feed(parts[next(parts.len() as u64) as usize].as_bytes());
        }
        for e in ["a", "가 ", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "👨‍👩‍👧"] {
            let _ = fix::check_screen(p.screen(), e, next(2) == 0, next(2) == 0, next(2) == 0);
        }
    }
}

//! 시계·달력 — 정본 `pytmuxlib/overlays` 의 답과 맞댄다(`gen_feat_overlays_fixture.py`).

use chrono::NaiveDateTime;
use serde_json::{Value, json};
use server::features::overlays::{CALENDAR, CLOCK, Overlays, PaneRect};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/overlays.json")).expect("픽스처")
}

fn list(v: &Value) -> &[Value] {
    v.as_array().expect("목록")
}

fn int(v: &Value) -> i64 {
    v.as_i64().expect("정수")
}

fn moment(doc: &Value, i: usize) -> NaiveDateTime {
    doc["nows"][i].as_str().unwrap().parse().expect("시각")
}

fn pack(runs: &[Value]) -> Value {
    runs.iter()
        .map(|r| {
            assert_eq!(r.as_object().unwrap().len(), 5, "{r}");
            json!([r["x"], r["y"], r["text"], r["style"], r["theme"]])
        })
        .collect()
}

fn on(name: &str, pane: i64, offset: i64) -> Overlays {
    let mut o = Overlays::default();
    turn(&mut o, name, pane, offset);
    o
}

/// 켜고, 클라처럼 동작 이름으로 달을 넘긴다.
fn turn(o: &mut Overlays, name: &str, pane: i64, offset: i64) {
    assert!(o.set(name, pane, true));
    for _ in 0..(offset / 12).abs() {
        o.action(name, pane, if offset < 0 { "prev-year" } else { "next-year" });
    }
    for _ in 0..(offset % 12).abs() {
        o.action(name, pane, if offset < 0 { "prev" } else { "next" });
    }
}

#[test]
fn every_size_draws_the_same_cells() {
    let doc = fixture();
    for case in list(&doc["one"]) {
        let pane = PaneRect { id: 1, x: 3, y: 2, w: int(&case["w"]), h: int(&case["h"]) };
        let o = on(case["name"].as_str().unwrap(), 1, 0);
        let place = format!("{} {}x{}", case["name"], pane.w, pane.h);
        assert_eq!(pack(&o.cells(&[pane], moment(&doc, 0))), case["runs"], "{place}");
        assert_eq!(json!(o.triggers(&[pane], moment(&doc, 0), false).0), case["zones"], "{place}");
    }
}

#[test]
fn every_month_is_the_same() {
    let doc = fixture();
    let pane = PaneRect { id: 1, x: 3, y: 2, w: 40, h: 14 };
    for case in list(&doc["months"]) {
        let now = moment(&doc, int(&case["now"]) as usize);
        let o = on(CALENDAR, 1, int(&case["offset"]));
        let place = format!("{now} {}", case["offset"]);
        assert_eq!(pack(&o.cells(&[pane], now)), case["runs"], "{place}");
        assert_eq!(json!(o.native(&[pane], now)), case["native"], "{place}");
    }
}

#[test]
fn clock_and_calendar_mix_in_order() {
    let doc = fixture();
    let panes: Vec<PaneRect> = list(&doc["panes"])
        .iter()
        .map(|p| PaneRect {
            id: int(&p["id"]),
            x: int(&p["x"]),
            y: int(&p["y"]),
            w: int(&p["w"]),
            h: int(&p["h"]),
        })
        .collect();
    let now = moment(&doc, 0);
    for case in list(&doc["mixed"]) {
        let mut o = Overlays::default();
        for (name, states) in case["on"].as_object().unwrap() {
            for (pane, offset) in states.as_object().unwrap() {
                turn(&mut o, name, pane.parse().unwrap(), int(offset));
            }
        }
        let native = case["native"].as_bool().unwrap();
        let want = &case["want"];
        let runs = if native { Vec::new() } else { o.cells(&panes, now) };
        let (zones, keys) = o.triggers(&panes, now, native);
        assert_eq!(pack(&runs), want["runs"], "{}", case["on"]);
        assert_eq!(json!(zones), want["zones"], "{}", case["on"]);
        assert_eq!(json!(keys), want["keys"], "{}", case["on"]);
        assert_eq!(json!(o.dim()), want["dim"], "{}", case["on"]);
        if native {
            assert_eq!(json!(o.native(&panes, now)), want["native"], "{}", case["on"]);
        }
    }
}

#[test]
fn actions_move_the_month() {
    let doc = fixture();
    let now = moment(&doc, 0);
    let pane = PaneRect { id: 1, x: 0, y: 0, w: 40, h: 14 };
    let mut o = on(CALENDAR, 1, 0);
    for act in list(&doc["acts"]) {
        assert_eq!(json!(o.action(CALENDAR, 1, act[0].as_str().unwrap())), act[1]);
        assert_eq!(o.native(&[pane], now)[CALENDAR]["1"]["offset"], act[2], "{act}");
    }
    assert!(!o.action(CALENDAR, 2, "prev"), "안 켜진 패널");
    assert!(!o.action(CLOCK, 1, "prev"), "시계에는 동작이 없다");
    // 껐다 켜면 이번 달부터다.
    o.action(CALENDAR, 1, "prev");
    o.set(CALENDAR, 1, false);
    assert!(o.is_empty());
    assert!(!o.set("모르는 것", 1, true));
    o.set(CALENDAR, 1, true);
    assert_eq!(o, on(CALENDAR, 1, 0));
}

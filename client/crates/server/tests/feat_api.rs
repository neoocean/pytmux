//! 기능 접점의 전수 대조. 픽스처는 정본의 AST 에서 뽑는다(`scripts/gen_feat_api_fixture.py`).

use std::path::Path;
use std::sync::Arc;

use serde_json::Value;
use server::core::img::fold_wire;
use server::features::api::{CONTACTS, Link, UPSTREAM_CAPS, surface};
use server::features::issue::focus::{Target, read};
use server::features::issue::key::Key;
use vt::gfx::{ByteBudget, MAX_TOTAL_BYTES};
use vt::pane::{Pane, PaneOptions};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/api.json")).unwrap()
}

#[test]
fn every_contact_of_the_original_has_a_row_and_nothing_else_does() {
    let fx = fixture();
    let want: Vec<(String, String, Vec<String>)> = fx["contacts"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| {
            let s = |k: &str| c[k].as_str().unwrap().to_owned();
            let f = c["features"].as_array().unwrap();
            (
                s("module"),
                s("hook"),
                f.iter().map(|x| x.as_str().unwrap().to_owned()).collect(),
            )
        })
        .collect();
    let have: Vec<_> = CONTACTS
        .iter()
        .map(|c| {
            let f = c.links.iter().map(|l| l.0.to_owned()).collect();
            (c.module.to_owned(), c.hook.to_owned(), f)
        })
        .collect();
    assert_eq!(have.len(), want.len());
    for w in &want {
        assert!(
            have.contains(w),
            "정본의 접점이 표에 없거나 기능이 다르다: {w:?}"
        );
    }
}

#[test]
fn a_wired_contact_names_a_function_that_exists() {
    let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut wired = 0;
    for (hook, link) in CONTACTS
        .iter()
        .flat_map(|c| c.links.iter().map(|l| (c.hook, l.1)))
    {
        match link {
            Link::Core(at) => {
                let (file, name) = at.split_once("::").unwrap();
                let text = std::fs::read_to_string(src.join(file)).unwrap();
                assert!(
                    text.contains(&format!("fn {name}(")),
                    "{hook}: {at} 가 없다"
                );
                wired += 1;
            }
        }
    }
    assert!(wired > 30, "{wired}");
}

#[test]
fn the_surface_and_upstream_caps_are_the_originals() {
    let fx = fixture();
    assert_eq!(*surface(), fx["surface"]);
    assert_eq!(serde_json::json!(UPSTREAM_CAPS), fx["upstream_caps"]);
}

#[test]
fn a_folded_pane_moves_its_pictures_like_the_original() {
    let fx = &fixture()["folds"];
    let n = |v: &Value| v.as_i64().unwrap();
    let ranges = |v: &Value| -> Vec<(i64, i64)> {
        v.as_array()
            .unwrap()
            .iter()
            .map(|r| (n(&r[0]), n(&r[1])))
            .collect()
    };
    let opts = PaneOptions {
        history_limit: Some(200),
        ..PaneOptions::default()
    };
    let budget = Arc::new(ByteBudget::new(MAX_TOTAL_BYTES));
    let mut p = Pane::with_graphics(
        n(&fx["cols"]) as usize,
        n(&fx["rows"]) as usize,
        opts,
        budget,
    );
    p.set_gfx_display_ok(true);
    p.feed(fx["text"].as_str().unwrap().as_bytes());
    for c in fx["cases"].as_array().unwrap() {
        let got = fold_wire(
            &p,
            &ranges(&c["folded"]),
            &ranges(&c["dmap"]),
            n(&c["first"]),
            &ranges(&c["shown"]),
        );
        let got: Vec<Value> = got.iter().map(|w| w.to_value()).collect();
        assert_eq!(
            Value::from(got),
            c["want"],
            "{} {}",
            c["folded"],
            c["first"]
        );
    }
}

#[test]
fn issue_proofs_and_target_checks_are_the_originals() {
    let fx = &fixture()["identity"];
    let key = Key::from_bytes(std::array::from_fn(|i| i as u8));
    let (token, target) = (fx["token"].as_str().unwrap(), &fx["target"]);
    assert_eq!(key.device_id(), fx["device_id"]);
    assert_eq!(
        key.local_proof(token, target["paneRef"].as_str().unwrap()),
        fx["local_proof"]
    );
    let t = Target::parse(target).unwrap();
    assert_eq!(t.proof(&key, token), fx["focus_proof"]);
    for b in fx["bad"].as_array().unwrap() {
        assert_eq!(Target::parse(b), None, "{b}");
    }
    let mut msg =
        serde_json::json!({"token": token, "target": target, "local_proof": fx["focus_proof"]});
    let ask = |m: &Value, local| read(&key, m.as_object().unwrap(), local);
    assert_eq!(ask(&msg, true), Ok(t));
    assert_eq!(ask(&msg, false), Err("forbidden"));
    msg["local_proof"] = fx["local_proof"].clone();
    assert_eq!(ask(&msg, true), Err("forbidden"));
    msg["target"] = fx["bad"][0].clone();
    assert_eq!(ask(&msg, true), Err("invalid"));
}

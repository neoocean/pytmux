//! p4 변경 목록 — 정본 `pytmuxlib/p4changes` 의 답과 맞댄다(`gen_feat_p4changes_fixture.py`).
//! `p4` 는 부르지 않는다 — 녹화한 바이트를 준다.

use std::cell::RefCell;
use std::process::Command;
use std::time::{Duration, Instant};

use base64::Engine;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Value, json};
use server::features::ncd::Outcome;
use server::features::p4changes::p4::{Call, Output, records, run_command};
use server::features::p4changes::{request, screen};

fn utc(epoch: i64) -> Option<chrono::NaiveDateTime> {
    Some(chrono::DateTime::from_timestamp(epoch, 0)?.naive_utc())
}

fn play(tape: &Value, call: &Call) -> Result<Output, String> {
    let kind = if call.args[0] == "describe" { "describe" } else { &call.args[1] };
    match &tape[kind] {
        Value::Null => Err(call.timeout_text()),
        Value::String(err) => Err(err.clone()),
        got => Ok(Output {
            stdout: STANDARD.decode(got["stdout"].as_str().unwrap()).unwrap(),
            stderr: STANDARD.decode(got["stderr"].as_str().unwrap()).unwrap(),
            ok: got["ok"].as_bool().unwrap(),
        }),
    }
}

#[test]
fn every_answer_is_the_same() {
    let doc: Value =
        serde_json::from_str(include_str!("fixtures/features/p4changes.json")).expect("픽스처");
    for case in doc.as_array().unwrap() {
        for ask in case["asks"].as_array().unwrap() {
            let calls = RefCell::new(Vec::new());
            let run = |call: &Call| {
                calls.borrow_mut().push(json!([call.args, call.timeout.as_secs_f64()]));
                play(&case["tape"], call)
            };
            let got = match ask["action"].as_str() {
                Some(action) => request(action, &ask["msg"], &run, &utc),
                None => screen(&ask["msg"], &run, &utc).map(|out| {
                    assert_eq!(Outcome::reply(out.replies[0].clone()), out);
                    out.replies[0].clone()
                }),
            };
            let place = format!("{} {} {}", case["name"], ask["action"], ask["msg"]);
            assert_eq!(json!(got), ask["want"], "{place}");
            assert_eq!(json!(calls.into_inner()), ask["calls"], "{place}");
        }
    }
}

#[test]
fn broken_streams_never_panic() {
    let whole = b"{s\x04\0\0\0codes\x04\0\0\0stats\x01\0\0\0ai\x07\0\0\x000";
    assert_eq!(records(whole)[0]["a"], "7");
    for n in 0..whole.len() {
        assert!(records(&whole[..n]).is_empty(), "{n}");
    }
    for i in 0..whole.len() {
        for b in [0, 0x30, 0x7f, 0xff] {
            let mut bent = whole.to_vec();
            bent[i] = b;
            records(&bent);
        }
    }
}

/// 시한 시험이 띄우는 자식. 이 시험 이진 자신이라 바깥 명령이 필요 없다.
#[test]
#[ignore = "아래 시험이 자식으로 띄운다"]
fn sleeper() {
    std::thread::sleep(Duration::from_secs(30));
}

#[test]
fn a_command_is_collected_or_cut_off() {
    let me = std::env::current_exe().unwrap();
    let mut list = Command::new(&me);
    list.args(["--list"]);
    let out = run_command(list, Duration::from_secs(60)).unwrap().expect("시한 안");
    assert!(out.ok);
    assert!(String::from_utf8_lossy(&out.stdout).contains("sleeper"));

    let mut slow = Command::new(&me);
    slow.args(["--ignored", "--exact", "sleeper"]);
    let start = Instant::now();
    assert_eq!(run_command(slow, Duration::from_millis(300)).unwrap(), None);
    assert!(start.elapsed() < Duration::from_secs(25), "자식을 안 죽였다");

    assert!(run_command(Command::new("pytmux-no-such-program"), Duration::from_secs(1)).is_err());
}

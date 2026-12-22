//! 진단 모듈을 정본에서 뽑은 픽스처와 대조한다.
//!
//! 픽스처: `python3 client/scripts/gen_srv_diag_fixture.py`

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};
use server::diag::errlog::{TRACEBACK_HEAD, Trace, format_block, format_signal};
use server::diag::restartdbg::{append_line, manifest_line};
use server::diag::{
    AlertQueue, AlertSource, AlertTab, ErrorLog, PaneSnapshot, Perf, Phase, RestorePhase,
    ServerView, alert, collect_alerts, collect_stats, debug_stats_msg, parse_osc_alert, perf,
    restartdbg,
};
use server::ipc::{EndpointPaths, EndpointSpec, StateEnv};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/diag/diag.json")).unwrap()
}

fn rows<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    let rows = v[key].as_array().unwrap();
    assert!(!rows.is_empty(), "{key} 가 비었다");
    rows
}

fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap()
}

/// 1 과 1.0 을 같게 본다.
fn same(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => x.as_f64() == y.as_f64(),
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y).all(|(p, q)| same(p, q))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len() && x.iter().all(|(k, p)| y.get(k).is_some_and(|q| same(p, q)))
        }
        _ => a == b,
    }
}

fn scratch(name: &str) -> PathBuf {
    let dir =
        Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("diag-{}-{name}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// 시험의 오류 판정(`tests/blackbox_cmd.py` 의 `error_blocks`)과 같은 규칙.
fn judged(log: &str, head: &str) -> Vec<String> {
    log.split("\n==== ")
        .filter(|chunk| chunk.contains(head))
        .map(|chunk| {
            let first = chunk.lines().next().unwrap_or("");
            let from = first.find('[').map_or(0, |i| i + 1);
            first[from..first.rfind(']').unwrap_or(from)].to_owned()
        })
        .collect()
}

#[test]
fn error_blocks_read_like_the_canon() {
    let f = fixture();
    let stamp = text(&f, "stamp");
    let head = text(&f, "judge_head");
    assert_eq!(TRACEBACK_HEAD, head);
    let mut seen = Vec::new();
    for case in rows(&f, "errlog") {
        let name = text(case, "name");
        seen.push(name.to_owned());
        let canon = text(case, "text");
        if name == "signal" {
            assert_eq!(format_signal(stamp, text(case, "signame")), canon);
            continue;
        }
        let (place, detail) = (text(case, "place"), text(case, "detail"));
        let block = |trace: &Trace| format_block(stamp, place, detail, trace);
        match name {
            "note" => assert_eq!(block(&Trace::Omit), canon),
            "diagnostic" => assert_eq!(block(&Trace::NoException), canon),
            "failure" => {
                let mine = block(&Trace::Raised {
                    file: "src/x.rs".into(),
                    line: 7,
                    frames: String::new(),
                    message: format!("Error: {}", text(case, "error")),
                });
                // 스택의 글은 언어마다 다르다. 머리줄까지는 글자가 같고, 마지막 줄에 사유가 있다.
                let upto = |s: &str| s[..s.find(head).unwrap() + head.len()].to_owned();
                assert_eq!(upto(&mine), upto(canon));
                assert!(
                    mine.trim_end().ends_with(": boom") && canon.trim_end().ends_with(": boom")
                );
                assert_eq!(judged(&mine, head), judged(canon, head));
            }
            other => panic!("모르는 경우 {other}"),
        }
    }
    for need in ["note", "diagnostic", "failure", "signal"] {
        assert!(seen.iter().any(|s| s == need), "{need} 를 안 쟀다");
    }
}

#[test]
fn only_failures_are_judged_as_errors() {
    let head = fixture()["judge_head"].as_str().unwrap().to_owned();
    let log = ErrorLog::new(scratch("errlog").join("a.error.log"));
    assert_eq!(log.bytes(), None);
    log.note("designed", "느린 클라를 떼었다");
    log.diagnostic("format", "모르는 화면");
    log.signal("SIGTERM");
    log.failure("remote_attach(h)", "", &"거절");
    let body = std::fs::read_to_string(log.path()).unwrap();
    assert_eq!(judged(&body, &head), ["remote_attach(h)"]);
    assert_eq!(body.matches("\n==== ").count(), 4);
    assert!(
        body.contains("diag_conformance.rs\", line "),
        "부른 자리가 없다: {body}"
    );
    assert_eq!(log.bytes(), Some(body.len() as u64));
}

#[test]
fn an_unwritable_log_is_silent() {
    let log = ErrorLog::new(scratch("none").join("missing").join("a.error.log"));
    log.failure("x", "", &"y");
    assert_eq!(log.bytes(), None);
}

#[test]
fn perf_snapshots_match() {
    let f = fixture();
    assert_eq!(f["recent"], perf::RECENT);
    for case in rows(&f, "perf") {
        let p = Perf::new();
        for op in case["ops"].as_array().unwrap() {
            let ns = op[1].as_i64().unwrap();
            let bytes = op[2].as_u64().unwrap();
            match op[0].as_str().unwrap() {
                "lag" => {
                    let tick = Duration::from_millis(33);
                    let waited = tick.as_nanos() as i64 + ns;
                    p.loop_woke(Duration::from_nanos(waited as u64), tick);
                }
                "read" => p.read(bytes),
                name => {
                    let phase = Phase::ALL.into_iter().find(|p| p.name() == name).unwrap();
                    p.add(phase, Duration::from_nanos(ns as u64), bytes);
                }
            }
        }
        let got = p.snapshot_at(
            Duration::from_nanos(case["wall_ns"].as_u64().unwrap()),
            Some(Duration::from_nanos(case["cpu_ns"].as_u64().unwrap())),
        );
        assert!(
            same(&got, &case["out"]),
            "{}: \n{got:#}\n{:#}",
            case["name"],
            case["out"]
        );
    }
}

#[test]
fn perf_counts_every_sample_from_many_threads() {
    let p = Perf::new();
    std::thread::scope(|s| {
        for _ in 0..4 {
            s.spawn(|| {
                for _ in 0..5000 {
                    p.add(Phase::Feed, Duration::from_nanos(10), 3);
                }
            });
        }
    });
    assert_eq!(p.total(Phase::Feed), Duration::from_nanos(200_000));
    let snap = p.snapshot();
    assert_eq!(snap["phases"]["feed"]["n"], 20_000);
    assert_eq!(snap["phases"]["feed"]["bytes"], 60_000);
    assert!(snap["cpu_s"].is_number(), "이 OS 의 CPU 시간을 못 쟀다");
}

#[test]
fn debug_stats_has_the_canon_shape_and_the_client_reads_it() {
    let f = &fixture()["stats"];
    let ns = |v: &Value| v.as_u64().map(Duration::from_nanos);
    let view = ServerView {
        uptime: ns(&f["uptime_ns"]),
        client_idle: rows(f, "idle_ns").iter().map(ns).collect(),
        sessions: 1,
        windows: 2,
        panes: 4,
        scrollback_rows: Some(6),
        remote_links: 1,
        remote_reconnecting: 0,
        threads: None,
    };
    let log = ErrorLog::new(scratch("stats").join("none.error.log"));
    let got = collect_stats(&view, &log, None);
    let keys: Vec<&String> = got.as_object().unwrap().keys().collect();
    assert_eq!(json!(keys), f["keys"]);
    for (k, want) in f["out"].as_object().unwrap() {
        assert!(same(&got[k], want), "{k}: {} != {want}", got[k]);
    }
    // 못 잰 것은 0 이 아니다.
    assert_eq!(
        (&got["tasks"], &got["objects"]),
        (&Value::Null, &Value::Null)
    );
    if cfg!(windows) {
        assert_eq!(got["fds"], Value::Null);
    }
    assert!(got["rss"].as_u64().unwrap() > 100_000, "{}", got["rss"]);

    let with_perf = debug_stats_msg(collect_stats(&view, &log, Some(&Perf::new())));
    assert_eq!(with_perf["t"], "debug_stats");
    let read: proto::diag::ServerStats =
        serde_json::from_value(with_perf["stats"].clone()).unwrap();
    assert_eq!(read.pid, std::process::id());
    assert_eq!(read.perf.as_ref().unwrap().phases.len(), Phase::ALL.len());
    assert!(!read.lines(None).is_empty());
}

fn queue(ops: &Value) -> AlertQueue {
    let mut q = AlertQueue::default();
    for op in ops.as_array().unwrap() {
        match op.as_str().unwrap() {
            "bell" => q.bell(),
            body => {
                q.osc("9", body);
            }
        }
    }
    q
}

#[test]
fn osc_alerts_parse_like_the_canon() {
    let f = &fixture()["alerts"];
    for case in rows(f, "parse") {
        let got = parse_osc_alert(text(case, "code"), text(case, "param"));
        let got = got.map_or(Value::Null, |(t, b)| json!([t, b]));
        assert_eq!(got, case["out"], "{case}");
    }
    let want = json!({"cap": alert::CAP, "title": alert::TITLE_MAX, "body": alert::BODY_MAX,
                      "pending": alert::MAX_PENDING});
    assert_eq!(f["limits"], want);
}

#[test]
fn alert_queues_and_frames_match() {
    let f = &fixture()["alerts"];
    for case in rows(f, "queues") {
        let mut q = queue(&case["ops"]);
        let got: Vec<Value> = q
            .take()
            .iter()
            .map(|a| json!([a.kind.as_str(), a.title, a.body]))
            .collect();
        assert_eq!(json!(got), case["out"], "{}", case["ops"]);
        assert!(q.take().is_empty(), "두 번 걷혔다");
    }
    for case in rows(f, "collects") {
        let sources = rows(case, "sources").iter().map(|s| AlertSource {
            pane: s["pane"].as_i64().unwrap(),
            tab: s["tab"].as_object().map(|t| AlertTab {
                wid: t["wid"].as_i64().unwrap(),
                name: t["name"].as_str().unwrap(),
                active: t["active"].as_bool().unwrap(),
                monitor_bell: t["monitor_bell"].as_bool().unwrap(),
            }),
            alerts: queue(&s["ops"]).take(),
        });
        assert_eq!(json!(collect_alerts(sources)), case["out"]);
    }
}

fn snapshots(f: &Value) -> Vec<PaneSnapshot> {
    let num = |v: &Value| u16::try_from(v.as_u64().unwrap()).unwrap();
    rows(f, "panes")
        .iter()
        .map(|p| PaneSnapshot {
            pane: p["pane"].as_i64().unwrap(),
            alt: p["alt"].as_bool().unwrap(),
            rows: num(&p["rows"]),
            cols: num(&p["cols"]),
            cursor: p["cursor"]
                .as_array()
                .map(|c| (num(&c[0]), num(&c[1]), c[2].as_bool().unwrap())),
            mouse: num(&p["mouse"]),
            mouse_sgr: p["mouse_sgr"].as_bool().unwrap(),
            display: serde_json::from_value(p["display"].clone()).unwrap(),
        })
        .collect()
}

#[test]
fn the_restore_manifest_matches_and_stays_short() {
    let f = &fixture()["manifest"];
    assert_eq!(f["kept_after_100"], restartdbg::KEEP);
    let panes = snapshots(f);
    let line = manifest_line(1.5, RestorePhase::Restored, &panes);
    assert_eq!(line, f["line"]);

    let dir = scratch("manifest");
    let env = StateEnv {
        pytmux_home: Some(dir.clone()),
        ..StateEnv::default()
    };
    let spec = EndpointSpec::parse("tcp:dbg@127.0.0.1:0").unwrap();
    let paths = EndpointPaths::new(spec, &env).unwrap();
    assert!(
        paths.base.starts_with(&dir),
        "격리 밖이다: {:?}",
        paths.base
    );
    std::fs::create_dir_all(paths.base.parent().unwrap()).unwrap();
    for _ in 0..3 {
        restartdbg::write_restore_manifest(&paths, RestorePhase::PostRepaint, &panes);
    }
    let body = std::fs::read_to_string(paths.with_suffix(".restartdbg.jsonl")).unwrap();
    assert_eq!(body.lines().count(), 3);
    let last: Value = serde_json::from_str(body.lines().last().unwrap()).unwrap();
    assert_eq!(
        (&last["phase"], &last["panes"]),
        (&json!("post_repaint"), &line["panes"])
    );

    let mut grown = String::new();
    for i in 0..100 {
        grown = append_line(&grown, &format!("{i}\u{2028}x"));
    }
    assert_eq!(grown.lines().count(), restartdbg::KEEP);
    assert!(grown.starts_with("20\u{2028}x\n") && grown.ends_with("99\u{2028}x\n"));
}

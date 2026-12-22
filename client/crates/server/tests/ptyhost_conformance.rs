//! pty-host 의 프레임·메시지·상수·재연결을 정본에서 뽑은 값과 맞춘다
//! (`client/scripts/gen_ptyhost_fixture.py`).

use std::path::Path;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use server::ptyhost::client::{
    RECONNECT_BASE, RECONNECT_CAP, RECONNECT_MAX_BURST, RECONNECT_STABLE, Reconnect,
};
use server::ptyhost::host::{MAX_PREAUTH, ORPHAN_GRACE, PENDING_MAX, orphan_grace};
use server::ptyhost::manager::{CONNECT_BUDGET, SPAWN_LOCK_TTL, connect_budget, host_enabled};
use server::ptyhost::proto::{
    Frame, How, MAX_FRAME, PROTO_VERSION, SpawnSpec, ToHost, ToServer, encode_data, read_frame,
};
use server::ptyhost::{HostPaths, ReconnectPolicy};

fn canon() -> Value {
    serde_json::from_str(include_str!("fixtures/ptyhost/ptyhost_canon.json")).unwrap()
}

fn unhex(s: &str) -> Vec<u8> {
    assert!(s.is_ascii() && s.len().is_multiple_of(2));
    (0..s.len() / 2)
        .map(|i| u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).unwrap())
        .collect()
}

fn read_all(raw: &[u8]) -> Vec<Frame> {
    let mut from = raw;
    std::iter::from_fn(|| read_frame(&mut from, MAX_FRAME)).collect()
}

/// 픽스처가 프레임을 적는 모양.
fn describe(f: &Frame) -> Value {
    match f {
        Frame::Json(m) => json!({"json": m}),
        Frame::Data { pane, data } => {
            let hex: String = data.iter().map(|b| format!("{b:02x}")).collect();
            json!({"pane": pane, "data": hex})
        }
    }
}

fn cases(root: &Value, key: &str) -> Vec<(String, Vec<Frame>)> {
    let list = root[key].as_array().unwrap();
    assert!(!list.is_empty());
    list.iter()
        .map(|c| {
            let frames = read_all(&unhex(c["hex"].as_str().unwrap()));
            let got: Vec<_> = frames.iter().map(describe).collect();
            let name = c["name"].as_str().unwrap().to_owned();
            assert_eq!(json!(got), c["frames"], "{key}/{name}");
            (name, frames)
        })
        .collect()
}

fn named<'a>(all: &'a [(String, Vec<Frame>)], name: &str) -> &'a Frame {
    &all.iter().find(|(n, _)| n == name).unwrap().1[0]
}

#[test]
fn frames_decode_like_the_original() {
    assert_eq!(cases(&canon(), "frames").len(), 13);
    // 파이썬 json 의 ASCII 이스케이프와 우리의 UTF-8 은 글자가 같다.
    let long = encode_data(1, &[7; 100]);
    assert!(read_frame(&mut long.as_slice(), 50).is_none(), "상한");
}

/// 우리가 짓는 프레임을 정본이 푼 것과 값으로 맞춘다.
#[test]
fn messages_to_the_host_match_the_original() {
    let root = canon();
    let all = cases(&root, "to_host");
    let spawn = |argv: &[&str], cwd: Option<&str>, env: Option<&[(&str, &str)]>| {
        Ok(SpawnSpec {
            argv: argv.iter().map(|s| s.to_string()).collect(),
            cwd: cwd.map(Into::into),
            env: env.map(|e| {
                e.iter()
                    .map(|(k, v)| (k.to_string(), v.to_string()))
                    .collect()
            }),
        })
    };
    let resize = |pixels, switch| ToHost::Resize {
        pane: 7,
        cols: 100,
        rows: 40,
        pixels,
        switch,
    };
    let signal = |how| ToHost::Signal { pane: 7, how };
    let ours = [
        (
            "spawn",
            ToHost::Spawn {
                pane: 7,
                cols: 80,
                rows: 24,
                spec: spawn(
                    &["bash", "-l", "한글 \"q\""],
                    Some("/tmp/한"),
                    Some(&[("A", "1"), ("ㄱ", "나")]),
                ),
            },
        ),
        (
            "spawn_bare",
            ToHost::Spawn {
                pane: 1,
                cols: 120,
                rows: 30,
                spec: spawn(&["cmd.exe"], None, None),
            },
        ),
        ("resize", resize(None, None)),
        ("resize_px", resize(Some((1000, 800)), None)),
        ("resize_switch", resize(None, Some(3))),
        ("pause", ToHost::Pause { pane: 7 }),
        ("resume", ToHost::Resume { pane: 7 }),
        ("terminate", signal(How::Terminate)),
        ("kill", signal(How::Kill)),
        ("tree", signal(How::Tree)),
        ("close", ToHost::Close { pane: 7 }),
        ("shutdown", ToHost::Shutdown),
        (
            "auth",
            ToHost::Auth {
                token: "ab".repeat(32),
            },
        ),
        ("owner", ToHost::Owner { pid: Some(4242) }),
        ("list", ToHost::List),
        ("ping", ToHost::Ping),
        ("probe", ToHost::Probe),
        (
            "shutdown-if-orphan",
            ToHost::ShutdownIfOrphan { owner: Some(4242) },
        ),
    ];
    for (name, op) in &ours {
        let theirs = named(&all, name);
        assert_eq!(&read_all(&op.encode())[0], theirs, "{name}: 짓기");
        let Frame::Json(m) = theirs else { panic!() };
        assert_eq!(ToHost::parse(m).as_ref(), Some(op), "{name}: 풀기");
    }
    for (name, pane, data) in [
        ("input", 7, &b"ls\r\x00\xff"[..]),
        ("input_top_id", u32::MAX, b""),
    ] {
        let hex = root["to_host"].as_array().unwrap();
        let hex = hex.iter().find(|c| c["name"] == name).unwrap()["hex"].as_str();
        assert_eq!(encode_data(pane, data), unhex(hex.unwrap()), "{name}");
    }
    // 이름이 하나라도 빠지면 여기서 샌다.
    assert_eq!(all.len(), ours.len() + 2 + 1, "안 잰 메시지가 있다");
}

/// 정본 호스트가 쓴 메시지를 풀었다 다시 지어도 뜻이 같다.
#[test]
fn messages_from_the_host_match_the_original() {
    let all = cases(&canon(), "to_server");
    let mut seen = 0;
    for (name, frames) in &all {
        for f in frames {
            let Frame::Json(m) = f else { continue };
            let msg = ToServer::parse(m).unwrap_or_else(|| panic!("{name}: 못 풀었다"));
            let mut want = Value::Object(m.clone());
            // 만드는 중인 패널에는 능력 칸이 없다. 없음 = 거짓이다.
            let panes = want.get_mut("panes").and_then(Value::as_array_mut);
            for p in panes.into_iter().flatten() {
                for k in ["tree", "fwdq"] {
                    if p[k].is_null() {
                        p[k] = json!(false);
                    }
                }
            }
            assert_eq!(msg.to_value(), want, "{name}");
            seen += 1;
        }
    }
    assert_eq!(seen, 17);
    let parse = |name| match named(&all, name) {
        Frame::Json(m) => ToServer::parse(m).unwrap(),
        Frame::Data { .. } => panic!(),
    };
    assert_eq!(
        parse("spawned_flags"),
        ToServer::Spawned {
            pane: 2,
            pid: Some(1001),
            tree: true,
            fwdq: true
        }
    );
    let ToServer::ListReply(l) = parse("list") else {
        panic!()
    };
    assert_eq!(
        (l.prev_owner_pid, l.prev_owner_alive),
        (Some(11), Some(false))
    );
    assert_eq!(
        (l.panes[2].pane, l.panes[2].pid, l.panes[2].alive),
        (9, None, true)
    );
    assert_eq!(
        parse("tree_after_exit"),
        ToServer::TreeClosed {
            pane: 1,
            ok: Some(false)
        }
    );
}

#[test]
fn constants_and_environment_match() {
    let root = canon();
    let c = &root["constants"];
    let secs = |k: &str| Duration::from_secs_f64(c[k].as_f64().unwrap());
    assert_eq!(c["version"], PROTO_VERSION);
    assert_eq!(c["max_frame"], MAX_FRAME);
    assert_eq!(c["pending_max"], PENDING_MAX);
    assert_eq!(c["max_preauth"], MAX_PREAUTH);
    assert_eq!(c["reconnect_max_burst"], RECONNECT_MAX_BURST);
    for (k, v) in [
        ("orphan_grace", ORPHAN_GRACE),
        ("connect_budget", CONNECT_BUDGET),
        ("spawn_lock_ttl", SPAWN_LOCK_TTL),
        ("reconnect_stable", RECONNECT_STABLE),
        ("reconnect_base", RECONNECT_BASE),
        ("reconnect_cap", RECONNECT_CAP),
    ] {
        assert_eq!(secs(k), v, "{k}");
    }
    for case in root["env"]["grace"].as_array().unwrap() {
        let out = case["out"].as_f64().unwrap();
        let want = (out > 0.0).then(|| Duration::from_secs_f64(out));
        assert_eq!(orphan_grace(case["raw"].as_str()), want, "{case}");
    }
    for case in root["env"]["budget"].as_array().unwrap() {
        let want = Duration::from_secs_f64(case["out"].as_f64().unwrap());
        assert_eq!(connect_budget(case["raw"].as_str()), want, "{case}");
    }
    for case in root["env"]["enabled"].as_array().unwrap() {
        let got = host_enabled(case["raw"].as_str(), case["windows"] == true);
        assert_eq!(json!(got), case["out"], "{case}");
    }
    let p = HostPaths::at(Path::new("BASE"));
    let ours = json!({
        "port": p.port(), "pid": p.pid(), "token": p.token(),
        "sock": p.sock(), "spawnlock": p.spawnlock(), "stderr": p.stderr(),
    });
    for (k, suffix) in root["files"].as_object().unwrap() {
        assert_eq!(ours[k], format!("BASE{}", suffix.as_str().unwrap()), "{k}");
    }
}

#[test]
fn reconnect_backs_off_like_the_original() {
    for run in canon()["reconnect"].as_array().unwrap() {
        let mut policy = ReconnectPolicy::default();
        let mut now = Instant::now();
        policy.connected(now);
        for (i, step) in run.as_array().unwrap().iter().enumerate() {
            now += Duration::from_secs_f64(step["up"].as_f64().unwrap());
            let got = policy.lost(now, step["clients"] == true);
            if step["step_down"] == true {
                assert_eq!(got, Reconnect::StepDown, "{i}: {step}");
                continue; // 정본도 이때는 새로 붙지 않는다
            }
            let delay = Duration::from_secs_f64(step["delay"].as_f64().unwrap());
            let storm = step["storm"] == true;
            assert_eq!(got, Reconnect::After { delay, storm }, "{i}: {step}");
            now += delay;
            policy.connected(now);
        }
    }
}

/// 깨진 요청은 띄우지 않고 까닭을 준다.
#[test]
fn corrupt_spawns_are_refused() {
    let parse = |v: Value| match ToHost::parse(v.as_object().unwrap()) {
        Some(ToHost::Spawn { spec, .. }) => spec,
        other => panic!("{other:?}"),
    };
    let spawn = |argv: Value| parse(json!({"op": "spawn", "pane": 1, "argv": argv}));
    for bad in [
        json!("cmd.exe"),
        json!(["c", "m", "d", ".", "e", "x", "e"]),
        json!([]),
        json!([""]),
        json!(["sh", 1]),
        json!(["sh", null]),
        json!({"0": "sh"}),
        Value::Null,
        json!(7),
    ] {
        assert!(spawn(bad.clone()).is_err(), "{bad}");
    }
    for good in [
        json!(["sh"]),
        json!(["w", "-h"]),
        json!(["a", "b", "c"]),
        json!(["x", "a", "b", "cd"]),
    ] {
        assert!(spawn(good.clone()).is_ok(), "{good}");
    }
    for (k, v) in [
        ("cwd", json!(1)),
        ("env", json!([])),
        ("env", json!({"A": 1})),
        ("cols", json!("wide")),
    ] {
        let mut m = json!({"op": "spawn", "pane": 1, "argv": ["sh"]});
        m[k] = v;
        assert!(parse(m.clone()).is_err(), "{m}");
    }
}

/// 아무 바이트나 와도 죽지 않는다.
#[test]
fn garbage_never_panics() {
    let mut seed = 0x1038_u64;
    let mut rnd = || {
        seed = seed
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        (seed >> 33) as u8
    };
    let good: Vec<_> = cases(&canon(), "to_host");
    let mut parsed = 0;
    for round in 0..4000 {
        let base = match &good[round % good.len()].1[0] {
            Frame::Json(m) => Value::Object(m.clone()).to_string().into_bytes(),
            Frame::Data { data, .. } => data.clone(),
        };
        let mut body = vec![if rnd() % 4 == 0 { rnd() } else { b'J' }];
        body.extend(base);
        for _ in 0..rnd() % 4 {
            let at = rnd() as usize % body.len();
            body[at] = rnd();
        }
        let mut raw = (body.len() as u32).to_be_bytes().to_vec();
        raw.extend(body);
        for f in read_all(&raw) {
            if let Frame::Json(m) = f {
                parsed += 1;
                let _ = (ToHost::parse(&m), ToServer::parse(&m));
            }
        }
    }
    assert!(parsed > 500, "{parsed}"); // 풀리는 것도 섞여 있어야 뜻이 있다
}

//! 엔드포인트 문법·상태 파일 자리·상한을 정본에서 뽑은 픽스처와 대조한다.
//!
//! 픽스처: `python3 client/scripts/gen_ipc_fixture.py`

use std::ffi::OsString;
use std::path::{Path, PathBuf};

use serde_json::Value;
use server::ipc::{EndpointKind, EndpointPaths, EndpointSpec, StateEnv, conn, evict, handshake};
use server::ipc::{Limits, keeper, startlock, wire};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/ipc/ipc.json")).unwrap()
}

fn rows<'a>(f: &'a Value, key: &str) -> &'a [Value] {
    let rows = f[key].as_array().unwrap();
    assert!(!rows.is_empty(), "{key} 가 비었다");
    rows
}

/// 드라이브를 뗀 구성요소들(픽스처와 같은 모양).
fn parts(path: &Path) -> Vec<String> {
    path.to_string_lossy()
        .replace('\\', "/")
        .split('/')
        .filter(|p| !p.is_empty() && !p.ends_with(':'))
        .map(str::to_owned)
        .collect()
}

fn want(v: &Value) -> Vec<String> {
    serde_json::from_value(v.clone()).unwrap()
}

#[test]
fn endpoint_strings_parse_like_the_canon() {
    let f = fixture();
    for case in rows(&f, "parse") {
        let spec = case["spec"].as_str().unwrap();
        let got = EndpointSpec::parse(spec);
        if case["error"] == true {
            assert!(got.is_err(), "{spec}: 정본은 거절한다 — {got:?}");
            continue;
        }
        let got = got.unwrap_or_else(|e| panic!("{spec}: {e}"));
        match got.kind() {
            EndpointKind::Unix(p) => {
                assert_eq!(p, &PathBuf::from(case["unix"].as_str().unwrap()), "{spec}");
            }
            EndpointKind::Tcp { name, host, port } => {
                let t = &case["tcp"];
                assert_eq!(
                    (t["name"].as_str(), t["host"].as_str(), t["port"].as_u64()),
                    (Some(&**name), Some(&**host), Some(u64::from(*port))),
                    "{spec}"
                );
                assert_eq!(t["resolved"], got.resolved(4242), "{spec}");
            }
        }
    }
}

#[test]
fn state_files_sit_where_the_canon_puts_them() {
    let f = fixture();
    let uid = f["uid"].as_u64().unwrap() as u32;
    for case in rows(&f, "places") {
        let name = &case["name"];
        let windows = case["windows"].as_bool().unwrap();
        let env = StateEnv::from_lookup(windows, uid, Some(Path::new("/cwd")), |n| {
            case["env"][n].as_str().map(OsString::from)
        });
        assert_eq!(parts(&env.state_dir().unwrap()), want(&case["state_dir"]), "{name}");
        let endpoint = if case["explicit"] == true {
            match case["endpoint"].as_str() {
                Some(s) => s.to_owned(),
                None => format!("/{}", want(&case["endpoint"]).join("/")),
            }
        } else {
            env.default_endpoint().unwrap()
        };
        match case["endpoint"].as_str() {
            Some(s) => assert_eq!(endpoint, s, "{name}"),
            None => assert_eq!(parts(Path::new(&endpoint)), want(&case["endpoint"]), "{name}"),
        }
        let paths = EndpointPaths::new(EndpointSpec::parse(&endpoint).unwrap(), &env).unwrap();
        for (got, key) in [
            (paths.portfile(), "portfile"),
            (paths.token(), "token"),
            (paths.server_pid(), "server_pid"),
            (paths.startlock(), "startlock"),
            (paths.cold_reservation(), "cold"),
            (
                paths.durable_base_path(&env).unwrap_or(paths.base.clone()),
                "durable",
            ),
        ] {
            assert_eq!(parts(&got), want(&case[key]), "{name} {key}");
        }
    }
}

#[test]
fn untrusted_numbers_are_clamped_like_the_canon() {
    let f = fixture();
    for case in rows(&f, "clamp_dim") {
        let raw = case["value"].as_str().unwrap();
        let value: Value = serde_json::from_str(raw).unwrap();
        let got = wire::clamp_dim(Some(&value), 3, 2000, 80);
        assert_eq!(case["out"], got, "{raw}");
    }
    assert_eq!(wire::clamp_dim(None, 3, 2000, 80), 80);
    for case in rows(&f, "cell_px") {
        let msg = serde_json::from_str(case["msg"].as_str().unwrap()).unwrap();
        let got = wire::cell_px(&msg);
        assert_eq!(case["out"], serde_json::to_value(got).unwrap(), "{}", case["msg"]);
    }
}

#[test]
fn limits_equal_the_canon() {
    let f = fixture();
    let l = &f["limits"];
    let ours = Limits::default();
    let secs = |d: std::time::Duration| Some(d.as_secs_f64());
    assert_eq!(l["proto_version"], proto::message::PROTO_VERSION);
    assert_eq!(l["handshake_max_frame"], proto::message::HANDSHAKE_MAX_FRAME);
    assert_eq!(l["max_preauth"], ours.max_preauth);
    assert_eq!(l["max_caps"], handshake::MAX_CAPS);
    assert_eq!(l["write_high_water"], conn::WRITE_HIGH_WATER);
    for (key, got) in [
        ("handshake_timeout", ours.handshake),
        ("resume_gate", ours.resume_gate),
        ("host_gate", ours.host_gate),
        ("write_timeout", conn::WRITE_TIMEOUT),
        ("evict_ask", evict::ASK_TIMEOUT),
        ("keep_interval", keeper::INTERVAL),
        ("heal_min_gap", keeper::HEAL_MIN_GAP),
        ("start_lock_wait", startlock::START_LOCK_WAIT),
    ] {
        assert_eq!(l[key].as_f64(), secs(got), "{key}");
    }
    assert_eq!(l["cold_reservation_wait"].as_f64(), Some(startlock::COLD_RESERVATION_WAIT));
}

/// `PYTMUX_HOME` 이 있으면 `LOCALAPPDATA` 를 **읽지도** 않는다(pytmux-508 — 라이브 서버를 퇴거시킨 사고).
#[test]
fn pytmux_home_wins_over_everything() {
    for windows in [true, false] {
        let env = |home: &'static str, cwd| {
            StateEnv::from_lookup(windows, 1, cwd, |n| match n {
                "PYTMUX_HOME" => Some(home.into()),
                _ => Some("/live".into()),
            })
        };
        let cwd = Some(Path::new("/cwd"));
        assert_eq!(parts(&env("/iso", cwd).state_dir().unwrap()), ["iso", "state"]);
        // 못 펴는 값이면 라이브 자리로 넘어가지 않고 멈춘다.
        assert!(env("rel", None).state_dir().is_err());
    }
}

/// 홈을 못 풀면 cwd 상대 경로로 떨어지지 않는다(pytmux-877).
#[test]
fn an_unresolvable_home_is_an_error() {
    let env = StateEnv::from_lookup(true, 1, None, |_| None);
    assert!(env.state_dir().is_err());
}

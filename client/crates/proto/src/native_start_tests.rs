//! `native_start` 의 계약 — 고르는 규칙은 순수 함수로, 시작·완전 재시작 의미는 **진짜 Rust 서버 이진**
//! 과 가짜 이진(스크립트)으로 잰다. 서버 이진은 `$PYTMUX_TEST_SERVER_BIN` 또는 `target/<프로필>/pytmux-server`
//! (`cargo build -p server`). 없으면 그 시험만 «건너뜀» 을 찍는다.

use super::*;

fn exe(p: &str) -> Option<PathBuf> {
    Some(PathBuf::from(p))
}

// ───── 고르기 (E2 D3) ─────

#[test]
fn explicit_server_bin_or_bin_env_keeps_the_launcher_path() {
    let base = ChoiceInputs { windows: true, ..Default::default() };
    let take = || exe("C:/rt/pytmux-server.exe");
    assert_eq!(choose(&ChoiceInputs { server_bin_env: Some("x"), ..base }, take), Choice::Launcher);
    assert_eq!(choose(&ChoiceInputs { bin_env: Some("y"), ..base }, take), Choice::Launcher);
    // 빈 값은 «안 세운 것» 이다.
    assert_eq!(
        choose(&ChoiceInputs { server_bin_env: Some(" "), bin_env: Some(""), ..base }, take),
        Choice::Embedded(PathBuf::from("C:/rt/pytmux-server.exe"))
    );
}

#[test]
fn config_server_impl_python_is_the_escape_hatch_and_rust_is_not() {
    let base = ChoiceInputs { windows: true, ..Default::default() };
    let take = || exe("S");
    assert_eq!(choose(&ChoiceInputs { config_impl: Some("python"), ..base }, take), Choice::Launcher);
    assert_eq!(choose(&ChoiceInputs { config_impl: Some(" Python "), ..base }, take), Choice::Launcher);
    assert_eq!(choose(&ChoiceInputs { config_impl: Some("rust"), ..base }, take), Choice::Embedded("S".into()));
    assert_eq!(choose(&base, take), Choice::Embedded("S".into()));
}

#[test]
fn non_windows_or_no_embedded_server_is_todays_path_and_never_unpacks() {
    let mac = ChoiceInputs { windows: false, ..Default::default() };
    let boom = || -> Option<PathBuf> { panic!("macOS 에서는 덩어리를 풀지 않는다") };
    assert_eq!(choose(&mac, boom), Choice::Launcher);
    let win = ChoiceInputs { windows: true, ..Default::default() };
    assert_eq!(choose(&win, || None), Choice::Launcher);
    // 환경변수·설정이 이미 막았으면 풀지 않는다.
    assert_eq!(choose(&ChoiceInputs { bin_env: Some("b"), ..win }, boom), Choice::Launcher);
    assert_eq!(choose(&ChoiceInputs { config_impl: Some("python"), ..win }, boom), Choice::Launcher);
}

#[test]
fn config_text_follows_the_python_reader() {
    assert_eq!(server_impl_in(""), None);
    assert_eq!(server_impl_in("set server-impl python\nset server-impl rust\n").as_deref(), Some("rust"));
    assert_eq!(server_impl_in("set server_impl python").as_deref(), Some("python"));
    assert_eq!(server_impl_in("\u{feff}# c\nset server-impl   python  \n").as_deref(), Some("python"));
    assert_eq!(server_impl_in("set server-impl\nset mouse on").as_deref(), None);
    assert_eq!(server_impl_in("bind server-impl python").as_deref(), None);
}

// ───── 기동 계획 (순수) ─────

#[test]
fn spawn_plan_normal_carries_generation_and_drops_only_the_dir_hint() {
    let p = spawn_plan(Path::new("/x/srv"), "/s/a.sock", false, 3);
    assert_eq!(p.argv, ["/x/srv", "--socket", "/s/a.sock", "server"]);
    assert_eq!(p.env_set, [("PYTMUX_START_GENERATION".to_owned(), "3".to_owned())]);
    assert_eq!(p.env_remove, ["PYTMUX_SERVER_DIR"]);
}

#[test]
fn spawn_plan_cold_strips_pane_identity_and_forbids_eviction() {
    let p = spawn_plan(Path::new("/x/srv"), "tcp:127.0.0.1:0", true, 0);
    assert_eq!(p.env_set, [("PYTMUX_COLD_START_NO_EVICT".to_owned(), "1".to_owned())]);
    for k in ["PYTMUX_SERVER_DIR", "PYTMUX", "PYTMUX_PANE_REF", "LC_PYTMUX", "PYTMUX_SSHWRAP_TOK", "PYTMUX_DEVICE_ID"] {
        assert!(p.env_remove.iter().any(|r| r == k), "{k}");
    }
}

#[test]
fn state_base_matches_the_endpoint_kinds() {
    let tcp = endpoint::Endpoint::Tcp {
        host: "127.0.0.1".into(),
        port: 0,
        portfile: "/h/state/default.port".into(),
        token: "/h/state/default.token".into(),
    };
    assert_eq!(state_base(&tcp), PathBuf::from("/h/state/default"));
    assert_eq!(spec_of(&tcp), "tcp:127.0.0.1:0");
    let unix = endpoint::parse("/tmp/q/a.sock");
    assert_eq!(state_base(&unix), PathBuf::from("/tmp/q/a.sock"));
}

// ───── 대기·예약 ─────

#[test]
fn the_polling_interval_stops_growing_however_long_the_wait_is() {
    let mut delay = POLL_INITIAL;
    for _ in 0..10_000 {
        delay = next_delay(delay);
        assert!(delay <= POLL_INTERVAL);
    }
    assert_eq!(delay, POLL_INTERVAL);
}

#[test]
fn poll_until_gives_up_at_the_budget_without_a_child_and_waits_for_a_live_child() {
    let t = Instant::now();
    assert!(!poll_until(|| false, 5, None, None));
    assert!(t.elapsed() < Duration::from_secs(2));
    // 살아 있는 자식이 있으면 예산(5×20ms) 뒤에도 alive_cap 까지 기다린다.
    let mut child = Command::new(if cfg!(windows) { "ping" } else { "sleep" })
        .args(if cfg!(windows) { vec!["-n", "5", "127.0.0.1"] } else { vec!["5"] })
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    let mut n = 0;
    assert!(poll_until(
        || {
            n += 1;
            start.elapsed() > Duration::from_millis(400)
        },
        5,
        Some(&mut child),
        Some(Duration::from_secs(3)),
    ));
    // 죽은 자식이면 예산이 남았어도 곧 끝낸다.
    let _ = child.kill();
    let _ = child.wait();
    let t = Instant::now();
    assert!(!poll_until(|| false, 500, Some(&mut child), Some(Duration::from_secs(30))));
    assert!(t.elapsed() < Duration::from_secs(2));
}

fn scratch(tag: &str) -> PathBuf {
    // AF_UNIX 경로 상한(104) 때문에 짧게.
    let dir = PathBuf::from(if cfg!(windows) { std::env::temp_dir() } else { PathBuf::from("/tmp") })
        .join(format!("pt-{tag}-{}", std::process::id() % 100000));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn now() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64()
}

#[test]
fn cold_reservation_is_fresh_only_while_young_and_owned_by_a_live_pid() {
    let dir = scratch("res");
    let base = dir.join("a.sock");
    assert!(!cold_reserved(&base));
    let me = std::process::id();
    std::fs::write(cold_marker(&base), format!("{me} {}", now())).unwrap();
    assert!(cold_reserved(&base));
    std::fs::write(cold_marker(&base), format!("{me} {}", now() - 71.0)).unwrap();
    assert!(!cold_reserved(&base), "70초가 지난 예약은 낡았다");
    std::fs::write(cold_marker(&base), format!("{me} {}", now() + 30.0)).unwrap();
    assert!(!cold_reserved(&base), "미래 시각은 믿지 않는다");
    std::fs::write(cold_marker(&base), format!("4000000 {}", now())).unwrap();
    assert!(!cold_reserved(&base), "예약한 pid 가 죽었다");
    std::fs::write(cold_marker(&base), "garbage").unwrap();
    assert!(!cold_reserved(&base));
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn reserving_grows_the_generation_blocks_a_second_owner_and_clears_its_mark_on_drop() {
    let dir = scratch("gen");
    let base = dir.join("a.sock");
    assert_eq!(cold_generation(&base), 0);
    let first = ColdReservation::reserve(&base).unwrap().expect("reserved");
    assert_eq!(cold_generation(&base), 1);
    assert!(cold_reserved(&base));
    assert!(ColdReservation::reserve(&base).unwrap().is_none(), "새 예약이 있으면 못 잡는다");
    assert_eq!(cold_generation(&base), 1, "거절된 예약은 세대를 안 올린다");
    drop(first);
    assert!(!cold_marker(&base).exists());
    assert_eq!(cold_generation(&base), 1, "세대는 줄지 않는다");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn drop_does_not_remove_a_marker_that_someone_else_wrote() {
    let dir = scratch("own");
    let base = dir.join("a.sock");
    let mine = ColdReservation::reserve(&base).unwrap().unwrap();
    std::fs::write(cold_marker(&base), format!("{} {}", std::process::id(), now() + 0.5)).unwrap();
    drop(mine);
    assert!(cold_marker(&base).exists());
    let _ = std::fs::remove_dir_all(&dir);
}

// ───── 가짜 이진으로 재는 시작 의미 (Unix 스크립트) ─────

#[cfg(unix)]
fn fake_exe(dir: &Path, body: &str) -> PathBuf {
    use std::os::unix::fs::PermissionsExt;
    let p = dir.join("fake-server");
    std::fs::write(&p, format!("#!/bin/sh\n{body}\n")).unwrap();
    std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o755)).unwrap();
    p
}

#[cfg(unix)]
#[test]
fn a_server_that_dies_fast_fails_at_once_with_the_last_boot_log_line() {
    let dir = scratch("die");
    let sock = dir.join("a.sock");
    let fake = fake_exe(&dir, "echo first >&2; echo 'ModuleNotFoundError: boom' >&2; exit 3");
    let t = Instant::now();
    let err = start_server(&fake, Some(sock.to_str().unwrap())).unwrap_err();
    assert!(t.elapsed() < Duration::from_secs(10), "죽었는데 30초를 기다렸다: {:?}", t.elapsed());
    match err {
        BootError::StartFailed { detail } => assert_eq!(detail, "ModuleNotFoundError: boom"),
        other => panic!("{other:?}"),
    }
    let _ = std::fs::remove_dir_all(&dir);
}

#[cfg(unix)]
#[test]
fn boot_log_is_truncated_on_every_start_and_the_socket_dir_is_made_private() {
    let dir = scratch("log");
    let sub = dir.join("fresh");
    let sock = sub.join("a.sock");
    // 디렉터리가 없어도 만들어 준다(0700).
    let fake = fake_exe(&dir, "echo now >&2; exit 1");
    let _ = start_server(&fake, Some(sock.to_str().unwrap()));
    use std::os::unix::fs::PermissionsExt;
    assert_eq!(std::fs::metadata(&sub).unwrap().permissions().mode() & 0o777, 0o700);
    std::fs::write(with_suffix(&sock, ".boot.log"), "OLD OLD OLD\n").unwrap();
    let _ = start_server(&fake, Some(sock.to_str().unwrap()));
    let log = std::fs::read_to_string(with_suffix(&sock, ".boot.log")).unwrap();
    assert_eq!(log, "now\n");
    let _ = std::fs::remove_dir_all(&dir);
}

#[cfg(unix)]
#[test]
fn a_fresh_cold_reservation_is_waited_out_and_its_generation_is_passed_to_the_server() {
    let dir = scratch("wait");
    let sock = dir.join("a.sock");
    let seen = dir.join("seen");
    let fake = fake_exe(&dir, &format!("echo \"gen=$PYTMUX_START_GENERATION\" > {}; exit 1", seen.display()));
    // 69.4초 묵은 예약 — 약 0.6초 뒤 풀린다. 락 파일은 세대 2.
    std::fs::write(start_lock(&sock), b"11").unwrap();
    std::fs::write(cold_marker(&sock), format!("{} {}", std::process::id(), now() - 69.4)).unwrap();
    let t = Instant::now();
    let _ = start_server(&fake, Some(sock.to_str().unwrap()));
    assert!(t.elapsed() >= Duration::from_millis(400), "예약을 안 기다렸다: {:?}", t.elapsed());
    assert_eq!(std::fs::read_to_string(&seen).unwrap().trim(), "gen=2");
    let _ = std::fs::remove_dir_all(&dir);
}

// ───── 진짜 Rust 서버로 재는 것 ─────

fn real_server() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("PYTMUX_TEST_SERVER_BIN").map(PathBuf::from).filter(|p| p.is_file()) {
        return Some(p);
    }
    let me = std::env::current_exe().ok()?;
    let name = if cfg!(windows) { "pytmux-server.exe" } else { "pytmux-server" };
    let p = me.parent()?.parent()?.join(name);
    p.is_file().then_some(p)
}

fn pid_file(sock: &Path) -> Option<u32> {
    read_pid(&with_suffix(sock, ".server.pid"))
}

fn down(ep: &Endpoint, sock: &Path) {
    let _ = crate::client::control_request(ep, serde_json::json!({"t": "kill-server"}));
    let pid = pid_file(sock);
    for _ in 0..100 {
        if pid.is_none_or(|p| pid_alive(p) == Some(false)) {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn the_real_server_starts_is_idempotent_and_survives_cold_restart() {
    let Some(bin) = real_server() else {
        eprintln!("건너뜀: pytmux-server 이진이 없다(cargo build -p server 또는 PYTMUX_TEST_SERVER_BIN)");
        return;
    };
    // Windows 에는 유닉스 소켓이 없다. TCP 의 상태 파일 자리는 환경이 정하므로, 격리한 홈을 준 자식에서
    // 같은 시험을 돌린다(이 프로세스의 환경은 안 바꾼다 — 형제 시험과 경합한다).
    const CHILD: &str = "PYTMUX_TEST_REAL_CHILD";
    if cfg!(windows) && std::env::var_os(CHILD).is_none() {
        let home = scratch("real");
        std::fs::write(home.join("config"), "").unwrap();
        let out = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "--nocapture"])
            .arg("native_start::tests::the_real_server_starts_is_idempotent_and_survives_cold_restart")
            .env(CHILD, "1")
            .env("PYTMUX_HOME", &home)
            .env("PYTMUX_CONFIG", home.join("config"))
            .env("LOCALAPPDATA", home.join("local"))
            .env("PYTMUX_CLAUDE_USAGE_API", "0")
            .output()
            .unwrap();
        let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
        assert!(out.status.success() && text.contains("1 passed"), "{text}");
        let _ = std::fs::remove_dir_all(&home);
        return;
    }
    let (dir, sock, spec) = if cfg!(windows) {
        let home = PathBuf::from(std::env::var_os("PYTMUX_HOME").unwrap());
        let spec = "tcp:127.0.0.1:0".to_owned();
        let base = state_base(&endpoint::parse(&spec));
        assert!(base.starts_with(&home), "격리한 홈 밖이다: {}", base.display());
        (None, base, spec)
    } else {
        let dir = scratch("real");
        let sock = dir.join("a.sock");
        let spec = sock.to_str().unwrap().to_owned();
        (Some(dir), sock, spec)
    };
    let spec = spec.as_str();
    let ep = endpoint::parse(spec);

    // 1. 시작 — 돌아오면 인증까지 된다.
    start_server(&bin, Some(spec)).expect("start");
    assert!(auth_ok(&ep));
    let pid1 = pid_file(&sock).expect("pid file");
    assert_eq!(pid_alive(pid1), Some(true));

    // 2. 멱등 — 같은 서버.
    start_server(&bin, Some(spec)).expect("second start");
    assert_eq!(pid_file(&sock), Some(pid1));

    // 3. 완전 재시작 — 토큰이 어긋나면 아무것도 안 건드린다.
    let token = endpoint::read_token(&ep).expect("token");
    let err = restart_cold(&bin, spec, "not-the-token", Duration::from_secs(10)).unwrap_err();
    assert!(err.contains("멈추지 못했습니다"), "{err}");
    assert_eq!(pid_file(&sock), Some(pid1));
    assert_eq!(pid_alive(pid1), Some(true));

    // 4. 맞는 토큰이면 새 서버로 바뀐다 — 옛 서버는 pid 로 내려갔다.
    restart_cold(&bin, spec, &token, Duration::from_secs(30)).expect("cold restart");
    let pid2 = pid_file(&sock).expect("new pid");
    assert_ne!(pid1, pid2);
    assert_eq!(pid_alive(pid1), Some(false));
    assert_eq!(pid_alive(pid2), Some(true));
    assert!(auth_ok(&ep));
    assert!(!cold_marker(&sock).exists(), "예약 표식이 남았다");
    assert_eq!(cold_generation(&sock), 1);
    assert_ne!(endpoint::read_token(&ep), Some(token), "새 서버는 새 토큰이다");

    down(&ep, &sock);
    if let Some(dir) = dir {
        let _ = std::fs::remove_dir_all(dir);
    }
}

#[cfg(unix)]
#[test]
fn a_listener_that_refuses_auth_is_healed_or_replaced_never_left() {
    let Some(bin) = real_server() else {
        eprintln!("건너뜀: pytmux-server 이진이 없다");
        return;
    };
    let dir = scratch("zomb");
    let sock = dir.join("a.sock");
    let spec = sock.to_str().unwrap().to_owned();
    // 듣기만 하고 인증 줄에 아무 답도 안 하는 좀비.
    let listener = std::os::unix::net::UnixListener::bind(&sock).unwrap();
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&sock, std::fs::Permissions::from_mode(0o600)).unwrap();
    }
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let flag = stop.clone();
    listener.set_nonblocking(true).unwrap();
    let handle = std::thread::spawn(move || {
        let mut held = Vec::new();
        while !flag.load(std::sync::atomic::Ordering::Relaxed) {
            if let Ok((s, _)) = listener.accept() {
                held.push(s);
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    });
    let ep = endpoint::parse(&spec);
    assert!(ep.probe() && !auth_ok(&ep), "좀비 전제");
    let t = Instant::now();
    let result = start_server(&bin, Some(&spec));
    let took = t.elapsed();
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    handle.join().unwrap();
    result.expect("replace the zombie");
    assert!(took >= Duration::from_millis(1800), "자가 복구를 2초 기다리지 않았다: {took:?}");
    assert!(auth_ok(&ep));
    down(&ep, &sock);
    let _ = std::fs::remove_dir_all(&dir);
}

/// 정본 `_HEAL_WAIT_POLLS`(100 × 20ms)·`_BOOT_ALIVE_CAP`(30초)·예약 70초 — 숫자가 정본과 갈리면 «토큰만 지워진
/// 살아 있는 서버» 를 너무 일찍 좀비로 갈아치우거나(탭이 고아가 된다) 부하 속 부팅을 일찍 실패로 보고한다.
#[test]
fn the_waiting_budgets_equal_the_canonical_launcher() {
    assert_eq!(POLL_INTERVAL * HEAL_POLLS, Duration::from_secs(2));
    assert_eq!(POLL_INTERVAL * AUTH_POLLS, Duration::from_secs(4));
    assert_eq!(BOOT_ALIVE_CAP, Duration::from_secs(30));
    assert_eq!(COLD_RESERVATION_WAIT, Duration::from_secs(70));
}

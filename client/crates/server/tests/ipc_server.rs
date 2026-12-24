//! 격리 홈에 실제로 띄워 소켓으로 잰다 — 핸드셰이크·게이트·퇴거·지킴이·쓰기.
//!
//! 프로세스 조회는 전부 가짜다. 이 시험은 어떤 프로세스도 끝내지 않는다.

use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use server::ipc::evict::{self, ProcIdentity, ProcInspect};
use server::ipc::{
    BootConfig, BootError, Booted, ClientReader, ClientWriter, EndpointPaths, EndpointSpec,
    FirstFrame, HelloInfo, Incoming, Kept, Published, SendError, Server, ServerCore, StateEnv,
    boot,
};

const ENDPOINT: &str = "tcp:127.0.0.1:0";
const SOON: Duration = Duration::from_secs(10);

// ---- 받침 ------------------------------------------------------------------

/// 격리 홈. `target/tmp` 아래에 만들고 끝나면 지운다.
struct Home(PathBuf);

impl Home {
    fn new() -> Self {
        static N: AtomicUsize = AtomicUsize::new(0);
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!(
            "ipc-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::SeqCst)
        ));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("config"), "").unwrap();
        Self(dir)
    }

    fn env(&self) -> StateEnv {
        let env = StateEnv::from_lookup(cfg!(windows), server::ipc::env::current_uid(), None, |n| {
            (n == "PYTMUX_HOME").then(|| self.0.clone().into_os_string())
        });
        // ⛔ 띄우기 전에 «어디에 쓸 것인가» 를 묻는다.
        assert!(
            env.state_dir().unwrap().starts_with(&self.0),
            "상태 디렉터리가 격리 홈 밖이다"
        );
        env
    }

    fn config(&self) -> BootConfig {
        BootConfig::new(self.env(), ENDPOINT)
    }

    fn paths(&self) -> EndpointPaths {
        EndpointPaths::new(EndpointSpec::parse(ENDPOINT).unwrap(), &self.env()).unwrap()
    }

    fn state_files(&self) -> Vec<String> {
        let mut v: Vec<String> = std::fs::read_dir(self.0.join("state"))
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        v.sort();
        v
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

type Hook = Box<dyn Fn(&Published) + Send + Sync>;

#[derive(Default)]
struct Core {
    firsts: Mutex<Vec<FirstFrame>>,
    clients: Mutex<Vec<(ClientWriter, ClientReader)>>,
    logs: Mutex<Vec<(String, String)>>,
    on_host: Option<Hook>,
    on_restore: Option<Hook>,
}

impl ServerCore for Core {
    fn connect_host(&self, p: &Published) {
        if let Some(f) = &self.on_host {
            f(p);
        }
    }
    fn restore(&self, p: &Published) {
        if let Some(f) = &self.on_restore {
            f(p);
        }
    }
    fn handle(&self, Incoming { first, conn }: Incoming) {
        self.firsts.lock().unwrap().push(first.clone());
        match first {
            FirstFrame::Hello(_) => {
                let (w, r) = conn
                    .admit(&json!({"t": "server_caps", "actions": ["split"], "caps": []}))
                    .unwrap();
                w.send(&json!({"t": "layout", "n": 1})).unwrap();
                self.clients.lock().unwrap().push((w, r));
            }
            FirstFrame::List => {
                conn.reply_and_close(&json!({"t": "list", "sessions": []}));
            }
            FirstFrame::Other { .. } => {}
            _ => {
                conn.reply_and_close(&json!({"t": "ok"}));
            }
        }
    }
    fn log(&self, place: &str, detail: &str) {
        self.logs
            .lock()
            .unwrap()
            .push((place.to_owned(), detail.to_owned()));
    }
}

impl Core {
    fn client(&self) -> (ClientWriter, ClientReader) {
        wait_for(|| self.clients.lock().unwrap().pop())
    }
    fn logged(&self, place: &str) -> bool {
        self.logs.lock().unwrap().iter().any(|(p, _)| p == place)
    }
}

/// 가짜 프로세스 하나. 끝낸 기록만 남긴다.
#[derive(Default)]
struct Procs {
    pid: u32,
    dead: Mutex<bool>,
    cmdline: Option<String>,
    identity: Option<ProcIdentity>,
    /// 끝내라고 해도 안 끝낸다.
    refuse: bool,
    killed: Mutex<Vec<(u32, Option<ProcIdentity>)>>,
}

impl ProcInspect for Procs {
    fn alive(&self, pid: u32) -> Option<bool> {
        Some(pid == self.pid && !*self.dead.lock().unwrap())
    }
    fn command_line(&self, pid: u32) -> Option<String> {
        (pid == self.pid).then(|| self.cmdline.clone()).flatten()
    }
    fn identity(&self, pid: u32) -> Option<ProcIdentity> {
        (pid == self.pid).then(|| self.identity.clone()).flatten()
    }
    fn terminate(&self, pid: u32, expected: Option<&ProcIdentity>) -> bool {
        self.killed.lock().unwrap().push((pid, expected.cloned()));
        if !self.refuse {
            *self.dead.lock().unwrap() = true;
        }
        !self.refuse
    }
}

fn wait_for<T>(mut f: impl FnMut() -> Option<T>) -> T {
    let deadline = Instant::now() + SOON;
    loop {
        if let Some(v) = f() {
            return v;
        }
        assert!(Instant::now() < deadline, "기다린 일이 안 일어났다");
        std::thread::sleep(Duration::from_millis(10));
    }
}

fn start(cfg: BootConfig, core: &Arc<Core>) -> Server {
    start_with(cfg, core, Procs::default())
}

fn start_with(cfg: BootConfig, core: &Arc<Core>, procs: Procs) -> Server {
    match boot(cfg, core.clone(), Arc::new(procs)).unwrap() {
        Booted::Running(s) => *s,
        Booted::SteppedAside => panic!("물러났다"),
    }
}

/// 날소켓 클라.
struct Raw(TcpStream);

impl Raw {
    fn dial(resolved: &str) -> Self {
        let s = TcpStream::connect(resolved.strip_prefix("tcp:").unwrap()).unwrap();
        s.set_read_timeout(Some(SOON)).unwrap();
        Self(s)
    }
    fn send(&mut self, v: &Value) {
        let body = serde_json::to_vec(v).unwrap();
        self.0.write_all(&(body.len() as u32).to_be_bytes()).unwrap();
        self.0.write_all(&body).unwrap();
    }
    /// 끊겼으면 `None`. 시한이 지나면 실패다(끊김과 섞지 않는다).
    fn recv(&mut self) -> Option<Value> {
        let mut head = [0u8; 4];
        if let Err(e) = self.0.read_exact(&mut head) {
            assert!(!proto::framing::is_timeout(&e), "답도 끊김도 없다");
            return None;
        }
        let mut body = vec![0u8; u32::from_be_bytes(head) as usize];
        self.0.read_exact(&mut body).ok()?;
        Some(serde_json::from_slice(&body).unwrap())
    }
}

fn ask(p: &Published, extra: Value) -> Option<Value> {
    let mut msg = json!({"proto": 1, "token": p.token});
    for (k, v) in extra.as_object().unwrap() {
        msg[k] = v.clone();
    }
    let mut c = Raw::dial(&p.resolved);
    c.send(&msg);
    c.recv()
}

// ---- 핸드셰이크 -------------------------------------------------------------

/// 정본 파이썬의 `ipc`·`protocol` 로 붙는다(파이썬이 없으면 못 잰다고 말하고 넘어간다).
#[test]
fn the_canonical_python_client_attaches() {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ipc/canon_client.py");
    let python = std::env::var_os("PYTHON").unwrap_or_else(|| "python".into());
    let probe = std::process::Command::new(&python)
        .args(["-c", "import sys; sys.exit(sys.version_info < (3, 9))"])
        .output();
    if !probe.is_ok_and(|o| o.status.success()) {
        eprintln!("SKIP: 파이썬이 없다({}) — PYTHON 으로 준다", python.display());
        return;
    }
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let out = std::process::Command::new(&python)
        .arg(&script)
        .arg(&repo)
        .arg(&home.0)
        .arg(ENDPOINT)
        .env("PYTMUX_HOME", &home.0)
        .env("PYTMUX_CONFIG", home.0.join("config"))
        .env("PYTMUX_CLAUDE_USAGE_API", "0")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let got: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(got["private"], json!([true, ""]));
    assert_eq!(got["token_len"], 64);
    assert_eq!(got["pid"], std::process::id());
    assert_eq!(
        server.published().resolved,
        format!("tcp:127.0.0.1:{}", got["port"])
    );
    assert_eq!(got["hello"][0]["t"], "server_caps");
    assert_eq!(got["hello"][1], json!({"t": "layout", "n": 1}));
    let auth_failed = json!([{"t": "error", "error": "auth_failed"}]);
    assert_eq!(got["wrong_token"], auth_failed);
    assert_eq!(got["no_token"], auth_failed);
    assert_eq!(
        got["wrong_proto"],
        json!([{"t": "error", "error": "proto_mismatch", "server_proto": 1}])
    );
    assert_eq!(got["too_big"], json!([null]));
    assert_eq!(got["not_dict"], json!([null]));
    assert_eq!(got["list"], json!([{"t": "list", "sessions": []}]));
    let hellos = core
        .firsts
        .lock()
        .unwrap()
        .iter()
        .filter(|f| matches!(f, FirstFrame::Hello(_)))
        .count();
    assert_eq!(hellos, 1, "거절한 hello 가 코어에 닿았다");
}

/// Rust 클라(`proto`)도 같은 게시 파일로 붙고, 첫 프레임이 능력 광고다.
#[test]
fn the_rust_client_attaches_and_sees_caps_first() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let _server = start(home.config(), &core);
    let mut conn =
        proto::client::Connection::attach_to_endpoint(&home.paths().connect_target(), 120, 40)
            .unwrap();
    let first = wait_for(|| conn.next_message().unwrap());
    assert!(
        matches!(first, proto::message::ServerMessage::ServerCaps(_)),
        "{first:?}"
    );
    let hello = match core.firsts.lock().unwrap()[0].clone() {
        FirstFrame::Hello(h) => h,
        other => panic!("{other:?}"),
    };
    assert_eq!((hello.cols, hello.rows), (120, 40));
    assert!(!hello.caps.is_empty());
}

#[test]
fn hello_fields_are_read_like_the_canon() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let caps: Vec<Value> = (0..70).map(|i| json!(format!("c{i}"))).chain([json!(1)]).collect();
    ask(
        server.published(),
        json!({"t": "hello", "cols": 1, "rows": 9999, "session": "일", "ambig": "wide",
               "caps": caps, "cw": 9, "ch": 18}),
    );
    ask(server.published(), json!({"t": "hello", "session": 3, "ambig": "narrow", "cw": 9}));
    let got: Vec<HelloInfo> = core
        .firsts
        .lock()
        .unwrap()
        .iter()
        .map(|f| match f {
            FirstFrame::Hello(h) => (**h).clone(),
            other => panic!("{other:?}"),
        })
        .collect();
    assert_eq!((got[0].cols, got[0].rows), (3, 2000));
    assert_eq!(got[0].session.as_deref(), Some("일"));
    assert!(got[0].ambig_wide);
    assert_eq!(got[0].caps.len(), 64);
    assert_eq!(got[0].cell_px, Some((9, 18)));
    assert_eq!((got[1].cols, got[1].rows), (80, 24));
    assert_eq!((got[1].session.as_deref(), got[1].cell_px), (None, None));
    assert!(!got[1].ambig_wide);
}

#[test]
fn proto_is_checked_before_the_token_and_may_be_absent() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let p = server.published();
    let got = ask(p, json!({"t": "list", "proto": 2, "token": "bad"})).unwrap();
    assert_eq!(got["error"], "proto_mismatch");
    assert_eq!(ask(p, json!({"t": "list", "proto": null})).unwrap()["t"], "list");
    assert_eq!(ask(p, json!({"t": "list", "token": 5})).unwrap()["error"], "auth_failed");
    assert_eq!(ask(p, json!({"t": "nonsense"})), None);
    let wrong = ask(p, json!({"t": "cold-restart-stop", "pid": 1})).unwrap();
    assert_eq!(wrong["error"], "cold_restart_owner_changed");
    let mine = json!({"t": "cold-restart-stop", "pid": std::process::id()});
    assert_eq!(ask(p, mine).unwrap()["t"], "ok");
}

/// 조금씩 흘려도 **전체** 시한에 끊기고, 인증 전 자리는 상한까지만 준다.
#[test]
fn slow_and_excess_connections_are_dropped_before_auth() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let mut cfg = home.config();
    cfg.limits.handshake = Duration::from_millis(1500);
    cfg.limits.max_preauth = 2;
    let server = start(cfg, &core);
    let p = server.published();
    let began = Instant::now();
    let mut slow = Raw::dial(&p.resolved);
    let mut quiet = Raw::dial(&p.resolved);
    std::thread::sleep(Duration::from_millis(300));
    let mut third = Raw::dial(&p.resolved);
    assert_eq!(third.recv(), None);
    assert!(began.elapsed() < Duration::from_millis(1400), "자리가 없는데 기다리게 했다");
    // 0.3초마다 한 바이트 — 멈춤 시한이라면 끝없이 산다.
    let writer = slow.0.try_clone().unwrap();
    let drip = std::thread::spawn(move || {
        let mut w = writer;
        while w.write_all(&[0]).is_ok() && began.elapsed() < SOON {
            std::thread::sleep(Duration::from_millis(300));
        }
    });
    assert_eq!(slow.recv(), None);
    assert_eq!(quiet.recv(), None);
    assert!(began.elapsed() < Duration::from_secs(5), "{:?}", began.elapsed());
    drop(slow);
    drip.join().unwrap();
    // 자리가 다시 났다.
    assert_eq!(ask(p, json!({"t": "list"})).unwrap()["t"], "list");
}

// ---- 게시 파일 ---------------------------------------------------------------

#[test]
fn published_files_have_the_canonical_format_and_leave_nothing_behind() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let paths = home.paths();
    let read = |p: PathBuf| std::fs::read_to_string(p).unwrap();
    let port = read(paths.portfile());
    assert_eq!(server.published().resolved, format!("tcp:127.0.0.1:{port}"));
    let token = read(paths.token());
    assert_eq!(token, server.published().token);
    assert!(token.len() == 64 && token.bytes().all(|b| b"0123456789abcdef".contains(&b)));
    let nl = if cfg!(windows) { "\r\n" } else { "\n" };
    assert_eq!(read(paths.server_pid()), format!("{}{nl}", std::process::id()));
    server.shutdown();
    assert_eq!(home.state_files(), ["default.server.startlock"]);
    assert!(TcpStream::connect(format!("127.0.0.1:{port}")).is_err(), "아직 듣는다");
}

/// 늦게 내려가는 앞 서버가 새 주인의 파일을 지우지 않는다.
#[test]
fn shutdown_keeps_files_that_are_not_mine() {
    let home = Home::new();
    let server = start(home.config(), &Arc::new(Core::default()));
    let paths = home.paths();
    std::fs::write(paths.portfile(), "1").unwrap();
    std::fs::write(paths.token(), "someone-else").unwrap();
    std::fs::write(paths.server_pid(), "4242\n").unwrap();
    assert_eq!(server.keep_endpoint_files("test"), Kept::NotMine);
    server.shutdown();
    assert_eq!(std::fs::read_to_string(paths.token()).unwrap(), "someone-else");
    assert!(paths.portfile().exists() && paths.server_pid().exists());
}

#[test]
fn a_successor_keeps_the_published_files() {
    let home = Home::new();
    let server = start(home.config(), &Arc::new(Core::default()));
    server.release_to_successor();
    assert!(home.paths().token().exists() && home.paths().portfile().exists());
}

#[test]
fn an_auth_failure_republishes_a_lost_token() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let paths = home.paths();
    assert_eq!(server.keep_endpoint_files("test"), Kept::Kept);
    std::fs::remove_file(paths.token()).unwrap();
    std::fs::remove_file(paths.server_pid()).unwrap();
    let got = ask(server.published(), json!({"t": "list", "token": null})).unwrap();
    assert_eq!(got["error"], "auth_failed");
    let token = wait_for(|| std::fs::read_to_string(paths.token()).ok());
    assert_eq!(token, server.published().token);
    wait_for(|| paths.server_pid().exists().then_some(()));
    wait_for(|| core.logged("endpoint_keeper").then_some(()));
}

#[cfg(windows)]
#[test]
fn a_loose_state_directory_is_hardened_and_verified() {
    use server::ipc::acl;
    let home = Home::new();
    let dir = home.0.join("loose");
    std::fs::create_dir_all(&dir).unwrap();
    assert!(acl::verify_private_dir(&dir).is_err(), "상속한 DACL 이 전용으로 읽혔다");
    acl::ensure_private_dir(&dir).unwrap();
    acl::verify_private_dir(&dir).unwrap();
    // 조인 뒤에도 나는 쓸 수 있다.
    std::fs::write(dir.join("x"), "1").unwrap();
    assert!(acl::ensure_private_dir(&home.0.join("absent")).is_err());
}

// ---- 게이트와 시작 락 ---------------------------------------------------------

/// 복원 중의 hello 는 복원이 끝난 뒤에 닿고, 종료 요청은 바로 지나간다.
#[test]
fn the_resume_gate_holds_attaches_but_not_kill_server() {
    let home = Home::new();
    let held: Arc<Mutex<Option<Raw>>> = Arc::default();
    let slot = held.clone();
    let core = Arc::new(Core {
        on_restore: Some(Box::new(move |p| {
            let mut c = Raw::dial(&p.resolved);
            c.send(&json!({"t": "hello", "proto": 1, "token": p.token}));
            assert_eq!(ask(p, json!({"t": "kill-server"})).unwrap()["t"], "ok");
            c.0.set_read_timeout(Some(Duration::from_millis(300))).unwrap();
            let early = c.0.peek(&mut [0u8; 1]);
            assert!(early.is_err(), "복원 전에 답했다");
            c.0.set_read_timeout(Some(SOON)).unwrap();
            *slot.lock().unwrap() = Some(c);
        })),
        ..Default::default()
    });
    let mut cfg = home.config();
    cfg.hold_for_resume = true;
    let _server = start(cfg, &core);
    let mut c = held.lock().unwrap().take().unwrap();
    assert_eq!(c.recv().unwrap()["t"], "server_caps");
    let firsts = core.firsts.lock().unwrap();
    assert!(matches!(firsts[0], FirstFrame::KillServer { evicting: false }));
    assert!(matches!(firsts[1], FirstFrame::Hello(_)));
}

/// host 연결이 늦으면 시한 뒤에 그냥 간다(목록 조회는 처음부터 안 기다린다).
#[test]
fn the_host_gate_gives_up_after_its_timeout() {
    const GATE: Duration = Duration::from_millis(500);
    let home = Home::new();
    // 콜백이 도는 동안 게이트는 닫혀 있다. 그 안에서 `core` 의 기록을 본다.
    let seen: Arc<Mutex<Option<Arc<Core>>>> = Arc::default();
    let slot = seen.clone();
    let core = Arc::new(Core {
        on_host: Some(Box::new(move |p| {
            let core = slot.lock().unwrap().clone().unwrap();
            // 목록 조회가 게이트에 섰다면 답하기 전에 시한을 넘겨 그 기록을 남긴다. 걸린 시간으로 재지
            // 않는다 — 부하가 높으면 접속 한 번이 시한보다 길다.
            assert_eq!(ask(p, json!({"t": "list"})).unwrap()["t"], "list");
            assert!(!core.logged("host_gate_timeout"), "목록 조회가 게이트를 기다렸다");
            let began = Instant::now();
            let got = ask(p, json!({"t": "control", "line": "ls"})).unwrap();
            assert_eq!(got["t"], "ok");
            // 하한은 부하에 흔들리지 않는다: 서버는 이 요청을 받은 뒤부터 시한만큼 기다린다.
            assert!(began.elapsed() >= GATE, "시한 전에 지나갔다: {:?}", began.elapsed());
            assert!(core.logged("host_gate_timeout"), "포기한 기록이 없다");
        })),
        ..Default::default()
    });
    *seen.lock().unwrap() = Some(core.clone());
    let mut cfg = home.config();
    cfg.hold_for_host = true;
    cfg.limits.host_gate = GATE;
    let _server = start(cfg, &core);
    seen.lock().unwrap().take();
    assert!(core.logged("host_gate_timeout"));
}

#[test]
fn a_cold_reservation_makes_an_ordinary_start_step_aside() {
    let home = Home::new();
    home.env().prepare_state_dir().unwrap();
    let paths = home.paths();
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs_f64();
    let core = Arc::new(Core::default());
    let run = |cfg: BootConfig| {
        let procs = Procs {
            pid: 4242,
            ..Default::default()
        };
        boot(cfg, core.clone(), Arc::new(procs))
    };
    std::fs::write(paths.cold_reservation(), format!("4242 {now}")).unwrap();
    assert!(matches!(run(home.config()), Ok(Booted::SteppedAside)));
    assert!(!paths.token().exists() && !paths.portfile().exists());
    // 낡았거나 주인이 죽은 예약은 막지 않는다.
    for stale in [format!("4242 {}", now - 71.0), format!("77 {now}"), "x".into()] {
        std::fs::write(paths.cold_reservation(), stale).unwrap();
        assert!(matches!(run(home.config()), Ok(Booted::Running(_))));
    }
    // 띄운 쪽이 본 세대가 지났으면 물러난다.
    std::fs::write(paths.startlock(), "\0").unwrap();
    let mut cfg = home.config();
    cfg.start_generation = Some("0".into());
    assert!(matches!(run(cfg.clone()), Ok(Booted::SteppedAside)));
    cfg.start_generation = Some("1".into());
    assert!(matches!(run(cfg), Ok(Booted::Running(_))));
}

#[test]
fn a_cold_start_refuses_an_endpoint_with_leftovers() {
    let home = Home::new();
    home.env().prepare_state_dir().unwrap();
    let mut cfg = home.config();
    cfg.cold_start = true;
    let core = Arc::new(Core::default());
    let leftover = home.paths().with_suffix(".ptyhost.pid");
    std::fs::write(&leftover, "4242").unwrap();
    let got = boot(cfg.clone(), core.clone(), Arc::new(Procs::default()));
    assert!(matches!(got, Err(BootError::ColdStartTaken)));
    std::fs::remove_file(leftover).unwrap();
    drop(start(cfg, &core));
}

// ---- 퇴거 --------------------------------------------------------------------

/// 앞 서버(같은 프로세스의 다른 인스턴스)를 띄우고 pid 파일만 가짜 번호로 바꾼다.
fn previous(home: &Home) -> (Arc<Core>, Server) {
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    std::fs::write(home.paths().server_pid(), "4242\n").unwrap();
    (core, server)
}

fn identity(created: u64) -> Option<ProcIdentity> {
    Some(ProcIdentity {
        image: "python.exe".into(),
        created,
    })
}

fn finish(home: &Home, procs: &Procs) -> evict::Outcome {
    match evict::ask(&home.paths(), procs, &|_| {}) {
        evict::Asked::Pending(p) => p.finish(procs, Duration::from_millis(300), &|_| {}),
        other => panic!("{other:?}"),
    }
}

/// 새 서버는 bind 앞에서 앞 서버에게 부탁하고, 안 물러나면 그 pid 하나만 신원과 함께 끝낸다.
#[test]
fn a_new_server_asks_then_terminates_only_that_pid() {
    let home = Home::new();
    let (old_core, old) = previous(&home);
    let procs = Arc::new(Procs {
        pid: 4242,
        identity: identity(7),
        ..Default::default()
    });
    let mut cfg = home.config();
    cfg.evict_grace = Duration::from_millis(300);
    let core = Arc::new(Core::default());
    let new = match boot(cfg, core.clone(), procs.clone()).unwrap() {
        Booted::Running(s) => s,
        Booted::SteppedAside => panic!(),
    };
    assert_eq!(
        *old_core.firsts.lock().unwrap(),
        [FirstFrame::KillServer { evicting: true }]
    );
    let killed = wait_for(|| {
        let k = procs.killed.lock().unwrap();
        (!k.is_empty()).then(|| k.clone())
    });
    assert_eq!(killed, [(4242, identity(7))]);
    // 자리는 새 서버의 것이고, 앞 서버가 내려가도 그대로다.
    assert!(new.still_owner() && !old.still_owner());
    old.shutdown();
    assert_eq!(ask(new.published(), json!({"t": "list"})).unwrap()["t"], "list");
    assert_eq!(std::fs::read_to_string(home.paths().token()).unwrap(), new.published().token);
}

#[test]
fn an_unverified_process_is_left_alone() {
    let home = Home::new();
    home.env().prepare_state_dir().unwrap();
    // 아무도 답하지 않는 자리에 낡은 pid 파일 — 그 번호는 남의 프로세스가 쓴다.
    std::fs::write(home.paths().server_pid(), "4242\n").unwrap();
    let procs = Procs {
        pid: 4242,
        cmdline: Some("notepad.exe".into()),
        identity: identity(1),
        ..Default::default()
    };
    assert_eq!(finish(&home, &procs), evict::Outcome::Unverified);
    assert!(procs.killed.lock().unwrap().is_empty());
    let procs = Procs {
        pid: 4242,
        cmdline: Some(r"pythonw C:\x\PyTmux.py server".into()),
        identity: identity(1),
        ..Default::default()
    };
    assert_eq!(finish(&home, &procs), evict::Outcome::Killed);
}

#[test]
fn eviction_outcomes_tell_what_happened() {
    let home = Home::new();
    let (_core, _old) = previous(&home);
    let refusing = Procs {
        pid: 4242,
        refuse: true,
        ..Default::default()
    };
    assert_eq!(finish(&home, &refusing), evict::Outcome::Alive);
    let ask = |procs: &Procs| evict::ask(&home.paths(), procs, &|_| {});
    assert!(matches!(ask(&Procs::default()), evict::Asked::Stale));
    let procs = Procs {
        pid: 4242,
        ..Default::default()
    };
    let evict::Asked::Pending(p) = ask(&procs) else {
        panic!()
    };
    assert!(p.answered);
    *procs.dead.lock().unwrap() = true;
    assert_eq!(p.finish(&procs, SOON, &|_| {}), evict::Outcome::Gone);
    assert!(procs.killed.lock().unwrap().is_empty());
    std::fs::write(home.paths().server_pid(), std::process::id().to_string()).unwrap();
    assert!(matches!(ask(&procs), evict::Asked::Myself));
    std::fs::write(home.paths().server_pid(), "0").unwrap();
    assert!(matches!(ask(&procs), evict::Asked::Nobody));
}

/// accept 만 하고 답을 안 하는 앞 서버 때문에 기동이 멎지 않는다.
#[test]
fn a_mute_previous_server_cannot_block_the_boot() {
    let home = Home::new();
    home.env().prepare_state_dir().unwrap();
    let mute = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = mute.local_addr().unwrap().port();
    std::fs::write(home.paths().portfile(), port.to_string()).unwrap();
    std::fs::write(home.paths().server_pid(), "4242\n").unwrap();
    let procs = Procs {
        pid: 4242,
        ..Default::default()
    };
    let began = Instant::now();
    let _server = start_with(home.config(), &Arc::new(Core::default()), procs);
    let took = began.elapsed();
    assert!(
        (Duration::from_millis(1900)..Duration::from_secs(4)).contains(&took),
        "{took:?}"
    );
}

// ---- 붙은 뒤 ------------------------------------------------------------------

fn attached(server: &Server, core: &Core) -> (Raw, ClientWriter, ClientReader) {
    let p = server.published();
    let mut c = Raw::dial(&p.resolved);
    c.send(&json!({"t": "hello", "proto": 1, "token": p.token}));
    assert_eq!(c.recv().unwrap()["t"], "server_caps");
    assert_eq!(c.recv().unwrap()["t"], "layout");
    let (w, r) = core.client();
    (c, w, r)
}

#[test]
fn frames_flow_both_ways_and_bye_arrives_before_the_close() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let (mut c, w, mut r) = attached(&server, &core);
    c.send(&json!([1])); // 객체가 아닌 프레임은 건너뛴다
    c.send(&json!({"t": "input", "data": "가"}));
    assert_eq!(r.next().unwrap()["data"], "가");
    // 인증 뒤에는 64KiB 를 넘어도 된다.
    c.send(&json!({"t": "input", "data": "x".repeat(200_000)}));
    assert_eq!(r.next().unwrap()["data"].as_str().unwrap().len(), 200_000);
    for i in 0..500 {
        w.send(&json!({"i": i, "pad": "y".repeat(i)})).unwrap();
    }
    w.send(&json!({"t": "bye"})).unwrap();
    w.close_after_flush();
    assert_eq!(w.send(&json!({})), Err(SendError::Closed));
    for i in 0..500 {
        assert_eq!(c.recv().unwrap()["i"], i);
    }
    assert_eq!(c.recv().unwrap()["t"], "bye");
    assert_eq!(c.recv(), None);
    drop(c);
    assert_eq!(r.next(), None);
}

/// 읽지 않는 클라는 상한을 넘는 순간 떨어지고, 보내는 쪽은 그동안 기다리지 않는다.
#[test]
fn a_client_that_does_not_read_is_dropped_at_the_high_water_mark() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let (_c, w, mut r) = attached(&server, &core);
    let frame: Arc<[u8]> = vec![0u8; 1024 * 1024].into();
    let began = Instant::now();
    let err = (0..64)
        .find_map(|_| w.send_frame(frame.clone()).err())
        .expect("상한이 없다");
    assert!(matches!(err, SendError::Overflow { buffered } if buffered > 8 * 1024 * 1024));
    assert!(began.elapsed() < Duration::from_secs(2));
    assert!(!w.is_open() && w.close_reason().is_some());
    assert_eq!(r.next(), None, "읽기 스레드가 안 깨어난다");
}

#[test]
fn a_large_transfer_can_wait_for_the_client() {
    let home = Home::new();
    let core = Arc::new(Core::default());
    let server = start(home.config(), &core);
    let (mut c, w, _r) = attached(&server, &core);
    let sender = std::thread::spawn(move || {
        let body = json!({"pad": "z".repeat(1024 * 1024)});
        for _ in 0..24 {
            assert!(w.wait_below(4 * 1024 * 1024, SOON));
            w.send(&body).unwrap();
        }
    });
    for _ in 0..24 {
        assert_eq!(c.recv().unwrap()["pad"].as_str().unwrap().len(), 1024 * 1024);
    }
    sender.join().unwrap();
}

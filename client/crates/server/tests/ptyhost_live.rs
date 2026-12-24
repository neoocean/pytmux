//! 실제 셸과 실제 소켓으로 pty-host 를 잰다. 정본 파이썬 호스트·클라와도 섞어 돌린다.
//!
//! 격리: 상태 파일은 전부 `target/tmp` 아래 홈 하나에 놓이고 시험마다 엔드포인트 이름이 다르다. 끝났는지는
//! **내가 띄운 pid** 와 **내 홈의 파일**로만 본다. 프로세스를 이름으로 찾거나 죽이지 않는다.

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant};

use proto::transport::Stream;
use pty::proc::{ExitWatch, is_alive};
use serde_json::{Value, json};
use server::ipc::{EndpointPaths, EndpointSpec, StateEnv};
use server::ptyhost::client::next_pane_id;
use server::ptyhost::manager::{self, read_host_pid};
use server::ptyhost::proto::{
    Frame, Listing, MAX_FRAME, PaneId, SpawnSpec, ToHost, ToServer, encode_data, encode_json,
    read_frame,
};
use server::ptyhost::{Host, HostConfig, HostEvents, HostLink, HostPane, HostPaths, PaneIo};

/// 이 상자는 프로세스 하나를 띄우는 데 몇 초가 걸리기도 한다.
const SOON: Duration = Duration::from_secs(60);

// ---- 받침 ------------------------------------------------------------------

/// 이 시험 프로세스의 격리 홈. 자식 호스트도 물려받게 환경에 세운다.
fn home() -> &'static Path {
    static HOME: OnceLock<PathBuf> = OnceLock::new();
    HOME.get_or_init(|| {
        // Unix 소켓 경로는 SUN_LEN(맥 104바이트)보다 짧아야 한다 — 빌드 디렉터리 아래는 넘는다.
        let root_buf = if cfg!(unix) {
            PathBuf::from("/tmp/pytmux-rs-ph")
        } else {
            PathBuf::from(env!("CARGO_TARGET_TMPDIR"))
        };
        std::fs::create_dir_all(&root_buf).unwrap();
        let root = root_buf.as_path();
        // 앞 실행이 남긴 홈(호스트의 stderr 기록)을 치운다.
        for old in std::fs::read_dir(root).unwrap().flatten() {
            let pid = old
                .file_name()
                .to_str()
                .and_then(|n| n.strip_prefix("ph-")?.parse().ok());
            if pid.is_some_and(|p| !is_alive(p)) {
                let _ = std::fs::remove_dir_all(old.path());
            }
        }
        let dir = root.join(format!("ph-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("config"), "").unwrap();
        // SAFETY: 모든 시험이 맨 먼저 여기를 지나고(OnceLock), 그 전에 환경을 읽는 스레드가 없다.
        unsafe {
            std::env::set_var("PYTMUX_HOME", &dir);
            std::env::set_var("PYTMUX_CONFIG", dir.join("config"));
            std::env::set_var("PYTMUX_CLAUDE_USAGE_API", "0");
            std::env::remove_var("PYTMUX");
        }
        dir
    })
}

/// 시험 하나의 엔드포인트. 끝날 때 상태 파일이 남았는지 본다.
struct Spot {
    socket: String,
    paths: HostPaths,
}

impl Spot {
    fn new() -> Self {
        static N: AtomicUsize = AtomicUsize::new(0);
        let home = home();
        let env = StateEnv::from_process_env();
        // ⛔ 띄우기 전에 «어디에 쓸 것인가» 를 묻는다.
        let state = env.state_dir().unwrap();
        assert!(state.starts_with(home), "상태 디렉터리가 격리 홈 밖이다");
        env.prepare_state_dir().unwrap();
        let n = N.fetch_add(1, Ordering::SeqCst);
        let socket = if cfg!(windows) {
            format!("tcp:t{n}@127.0.0.1:0")
        } else {
            state.join(format!("t{n}.sock")).to_str().unwrap().into()
        };
        let endpoint = EndpointPaths::new(EndpointSpec::parse(&socket).unwrap(), &env).unwrap();
        let paths = HostPaths::new(&endpoint);
        assert!(paths.token().starts_with(home));
        Self { socket, paths }
    }

    fn config(&self) -> HostConfig {
        HostConfig {
            grace: None,
            warm_pool: false,
            ..HostConfig::new(&self.paths)
        }
    }

    /// 이 프로세스 안에서 도는 호스트.
    fn host(&self) -> Local {
        self.host_with(self.config())
    }

    fn host_with(&self, cfg: HostConfig) -> Local {
        self.keep(Host::start(cfg).unwrap())
    }

    /// 이미 뜬 호스트의 살림(고아 워치독)을 돌린다. 뜨는 것과 나눠 둔 까닭은
    /// [`an_orphaned_host_stops_itself`] 에 있다.
    fn keep(&self, host: Host) -> Local {
        let done = Flag::default();
        let set = done.clone();
        std::thread::spawn(move || {
            host.wait();
            set.set();
        });
        Local {
            paths: self.paths.clone(),
            done,
        }
    }

    /// 따로 띄우는 호스트 — 이 시험 이진의 [`host_process`] 를 부른다.
    fn launch(&self) -> Vec<String> {
        let exe = std::env::current_exe().unwrap();
        let mut argv = vec![exe.to_str().unwrap().to_owned()];
        argv.extend(["host_process", "--exact", "--ignored", "--nocapture"].map(String::from));
        argv.push(format!("socket={}", self.socket));
        argv
    }

    /// 정본 `ptyhostmgr.host_argv` 와 같은 명령줄.
    fn launch_python(&self) -> Vec<String> {
        let listen = if cfg!(windows) {
            "tcp:127.0.0.1:0".into()
        } else {
            self.paths.sock().to_str().unwrap().to_owned()
        };
        let boot = "import sys; sys.path.insert(0, sys.argv.pop(1)); import runpy; \
                    runpy.run_module('pytmuxlib.ptyhost', run_name='__main__', alter_sys=True)";
        let file = |p: PathBuf| p.to_str().unwrap().to_owned();
        vec![
            python(),
            "-c".into(),
            boot.into(),
            repo(),
            "--endpoint".into(),
            listen,
            "--portfile".into(),
            file(self.paths.port()),
            "--tokenfile".into(),
            file(self.paths.token()),
            "--pidfile".into(),
            file(self.paths.pid()),
        ]
    }

    fn open(&self, launch: Vec<String>, events: &Arc<Events>) -> (HostLink, Listing) {
        HostLink::open(self.paths.clone(), launch, SOON, events.clone()).unwrap()
    }

    /// 이미 도는 호스트에만 붙는다.
    fn attach(&self, events: &Arc<Events>) -> (HostLink, Listing) {
        self.open(vec!["(띄우면 안 된다)".into()], events)
    }

    #[track_caller]
    fn assert_clean(&self) {
        let p = &self.paths;
        for f in [p.port(), p.pid(), p.token(), p.sock(), p.spawnlock()] {
            wait("상태 파일이 사라지기", || !f.exists());
        }
    }
}

/// 시험이 도중에 실패하면 따로 띄운 호스트가 남는다 — 내 홈의 것만 내린다.
impl Drop for Spot {
    fn drop(&mut self) {
        if std::thread::panicking() && read_host_pid(&self.paths).is_some() {
            manager::shutdown_host_sync(&self.paths, false);
        }
    }
}

/// 이 프로세스 안의 호스트. 시험이 실패해도 셸을 남기지 않는다.
struct Local {
    paths: HostPaths,
    done: Flag,
}

impl Drop for Local {
    fn drop(&mut self) {
        if !self.done.is_set() {
            manager::shutdown_host_sync(&self.paths, false);
            self.done.wait(Duration::from_secs(20));
        }
    }
}

#[derive(Clone, Default)]
struct Flag(Arc<(Mutex<bool>, Condvar)>);

impl Flag {
    fn set(&self) {
        *self.0.0.lock().unwrap() = true;
        self.0.1.notify_all();
    }
    fn is_set(&self) -> bool {
        *self.0.0.lock().unwrap()
    }
    fn wait(&self, timeout: Duration) -> bool {
        let g = self.0.0.lock().unwrap();
        *self.0.1.wait_timeout_while(g, timeout, |s| !*s).unwrap().0
    }
}

#[derive(Default)]
struct Events(Mutex<Vec<String>>);

impl Events {
    fn note(&self, s: String) {
        self.0.lock().unwrap().push(s);
    }
    #[track_caller]
    fn expect(&self, what: &str) {
        wait(what, || self.0.lock().unwrap().iter().any(|e| e == what));
    }
}

impl HostEvents for Events {
    fn lost(&self) {
        self.note("lost".into());
    }
    fn reconnected(&self, dead: &[PaneId]) {
        self.note(format!("reconnected {dead:?}"));
    }
    fn gave_up(&self, why: &str) {
        self.note(format!("gave_up {why}"));
    }
    fn tree_closed(&self, pane: PaneId, ok: Option<bool>) {
        self.note(format!("tree_closed {pane} {ok:?}"));
    }
    fn resize_ack(&self, pane: PaneId, switch: i64, at: u64) {
        assert!(at > 0);
        self.note(format!("resize_ack {pane} {switch}"));
    }
}

#[track_caller]
fn wait(what: &str, mut cond: impl FnMut() -> bool) {
    let deadline = Instant::now() + SOON;
    while !cond() {
        assert!(Instant::now() < deadline, "시한 초과: {what}");
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// 패널의 출력을 스레드에서 모은다.
#[derive(Clone)]
struct Screen {
    text: Arc<Mutex<Vec<u8>>>,
    end: Arc<Mutex<Option<Result<(), std::io::ErrorKind>>>>,
}

impl Screen {
    fn of(pane: &dyn PaneIo) -> Self {
        let mut reader = pane.take_reader().unwrap();
        assert!(pane.take_reader().is_none(), "읽기 반쪽이 둘이다");
        let me = Self {
            text: Arc::default(),
            end: Arc::default(),
        };
        let out = me.clone();
        std::thread::spawn(move || {
            let mut buf = [0u8; 4096];
            let end = loop {
                match reader.read(&mut buf) {
                    Ok(0) => break Ok(()),
                    Ok(n) => out.text.lock().unwrap().extend(&buf[..n]),
                    Err(e) => break Err(e.kind()),
                }
            };
            *out.end.lock().unwrap() = Some(end);
        });
        me
    }
    fn has(&self, mark: &str) -> bool {
        contains(&self.text.lock().unwrap(), mark)
    }
    #[track_caller]
    fn expect(&self, mark: &str) {
        wait(mark, || self.has(mark));
    }
    #[track_caller]
    fn expect_end(&self) -> Result<(), std::io::ErrorKind> {
        wait("읽기의 끝", || self.end.lock().unwrap().is_some());
        self.end.lock().unwrap().unwrap()
    }
}

fn contains(hay: &[u8], needle: &str) -> bool {
    hay.windows(needle.len()).any(|w| w == needle.as_bytes())
}

fn shell() -> Vec<String> {
    let argv: &[&str] = if cfg!(windows) {
        &["cmd.exe", "/d"]
    } else {
        &["/bin/sh"]
    };
    argv.iter().map(|s| s.to_string()).collect()
}

fn spec(argv: Vec<String>) -> SpawnSpec {
    SpawnSpec {
        argv,
        cwd: None,
        env: None,
    }
}

/// `<tag>-OK` 를 찍는 줄. 되비친 입력에는 그 글자가 안 나온다 — 출력만 센다.
fn say(tag: &str) -> String {
    if cfg!(windows) {
        format!("echo {tag}-^O^K\r")
    } else {
        format!("echo {tag}-\"O\"K\n")
    }
}

fn say_later(tag: &str) -> String {
    let wait = if cfg!(windows) {
        "ping -n 4 127.0.0.1 >nul & "
    } else {
        "sleep 3; "
    };
    format!("{wait}{}", say(tag))
}

fn python() -> String {
    let default = if cfg!(windows) { "python" } else { "python3" };
    std::env::var("PYTHON").unwrap_or_else(|_| default.into())
}

/// 정본(`pytmuxlib`)이 있는 저장소 뿌리.
fn repo() -> String {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    assert!(
        dir.join("pytmuxlib/ptyhost.py").exists(),
        "정본이 없다: {dir:?}"
    );
    dir.canonicalize()
        .unwrap()
        .to_str()
        .unwrap()
        .trim_start_matches(r"\\?\")
        .to_owned()
}

/// 정해진 것 없이 프레임만 주고받는 상대.
struct Raw {
    stream: Stream,
    /// 제어 메시지를 기다리는 동안 지나간 출력.
    passed: Vec<u8>,
}

impl Raw {
    fn connect(paths: &HostPaths) -> Self {
        let stream = if cfg!(windows) {
            let port = proto::endpoint::read_port(&paths.port()).unwrap();
            Stream::connect_tcp("127.0.0.1", port).unwrap()
        } else {
            Stream::connect_unix(&paths.sock()).unwrap()
        };
        stream.set_read_timeout(Some(SOON)).unwrap();
        let mut me = Self {
            stream,
            passed: Vec::new(),
        };
        assert_eq!(me.next(), Some(ToServer::Hello));
        me
    }
    fn login(paths: &HostPaths, owner: Option<u32>) -> Self {
        let mut me = Self::connect(paths);
        let token = proto::endpoint::read_token_at(&paths.token()).unwrap();
        me.send(&ToHost::Auth { token });
        me.send(&ToHost::Owner { pid: owner });
        assert_eq!(me.next(), Some(ToServer::Caps(vec!["tree".into()])));
        me
    }
    fn send(&mut self, op: &ToHost) {
        self.stream.write_all(&op.encode()).unwrap();
    }
    fn frame(&mut self) -> Option<Frame> {
        read_frame(&mut self.stream, MAX_FRAME)
    }
    /// 다음 제어 메시지.
    fn next(&mut self) -> Option<ToServer> {
        loop {
            match self.frame()? {
                Frame::Json(m) => return ToServer::parse(&m),
                Frame::Data { data, .. } => self.passed.extend(data),
            }
        }
    }
    fn output_until(&mut self, mark: &str) {
        let mut got = std::mem::take(&mut self.passed);
        while !contains(&got, mark) {
            match self.frame().expect("끊겼다") {
                Frame::Data { data, .. } => got.extend(data),
                Frame::Json(_) => {}
            }
        }
    }
}

fn dead_pid() -> u32 {
    let mut child = Command::new(if cfg!(windows) { "whoami" } else { "true" })
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    child.wait().unwrap();
    let pid = child.id();
    drop(child);
    wait("내 자식이 끝나기", || !is_alive(pid));
    pid
}

// ---- 시험 ------------------------------------------------------------------

/// 자식 호스트의 본체. 혼자 돌리면 아무것도 안 한다.
#[test]
#[ignore = "다른 시험이 자식 프로세스로 부른다"]
fn host_process() {
    if let Some(socket) = std::env::args().find_map(|a| Some(a.strip_prefix("socket=")?.to_owned()))
    {
        server::ptyhost::run(Some(&socket));
    }
}

/// 호스트를 따로 띄우고 → 셸 → 끊고 → 다시 붙어 → 끊긴 사이의 출력 → 내리기.
fn survives_a_server_restart(spot: &Spot, launch: Vec<String>) {
    let events = Arc::new(Events::default());
    let (link, listing) = spot.open(launch, &events);
    assert_eq!(listing.panes, []);
    let host = read_host_pid(&spot.paths).unwrap();
    assert_ne!(host, std::process::id(), "호스트가 따로 떠야 한다");
    let host_exit = ExitWatch::open(host).unwrap();

    let id = next_pane_id(&listing);
    let pane = link.spawn(id, spec(shell()), 100, 30).unwrap();
    let shell_pid = pane.wait_spawned(SOON).unwrap();
    let shell_exit = ExitWatch::open(shell_pid).unwrap();
    assert!(!shell_exit.exited() && !host_exit.exited());
    let screen = Screen::of(&pane);
    pane.write(say("ONE").as_bytes()).unwrap();
    screen.expect("ONE-OK");
    pane.write(say_later("GAP").as_bytes()).unwrap();
    std::thread::sleep(Duration::from_millis(500));
    link.detach();
    assert!(
        !screen.has("GAP-OK"),
        "끊기 전에 나왔다 — 이 시험이 아무것도 못 잰다"
    );
    assert_eq!(
        screen.expect_end(),
        Err(std::io::ErrorKind::ConnectionReset)
    );
    // 끊은 연결로는 그 뒤의 출력이 오지 않는다. 호스트가 끊긴 것을 못 보면 틈의 출력이 모이지 않고
    // 이리로 새서, 다시 붙은 쪽에는 영영 안 온다(pytmux-1058 — 복제한 소켓의 `shutdown` 이 조용히
    // 실패했고 이 줄까지 30초가 걸렸다).
    assert!(
        !screen.has("GAP-OK"),
        "끊은 연결로 그 뒤의 출력이 왔다 — 호스트가 끊긴 것을 못 봤다"
    );
    drop((pane, link));

    std::thread::sleep(Duration::from_secs(5));
    assert!(manager::host_running(&spot.paths));
    let (link, listing) = spot.attach(&events);
    let info = &listing.panes[..];
    assert_eq!(info.len(), 1, "{listing:?}");
    assert_eq!(
        (info[0].pane, info[0].pid, info[0].alive),
        (id, Some(shell_pid), true)
    );
    assert_eq!((info[0].cols, info[0].rows), (100, 30));
    let pane = link.adopt(id).unwrap();
    assert_eq!(pane.pid(), Some(shell_pid));
    let screen = Screen::of(&pane);
    screen.expect("GAP-OK");
    assert_eq!(link.finish_adoption(), Vec::<PaneId>::new());
    pane.write(say("TWO").as_bytes()).unwrap();
    screen.expect("TWO-OK");
    assert!(pane.resize_for_switch(31, 101, None, 77));
    events.expect(&format!("resize_ack {id} 77"));

    assert!(!shell_exit.exited(), "내리기 전에 이미 죽어 있었다");
    assert!(link.shutdown_host(SOON));
    assert!(shell_exit.wait(SOON), "셸이 남았다");
    assert!(host_exit.wait(SOON), "호스트가 남았다");
    spot.assert_clean();
}

#[test]
fn shells_survive_a_server_restart() {
    let spot = Spot::new();
    survives_a_server_restart(&spot, spot.launch());
}

/// Rust 서버 ↔ 정본 파이썬 호스트.
#[test]
fn the_python_host_works_with_our_client() {
    let spot = Spot::new();
    survives_a_server_restart(&spot, spot.launch_python());
}

/// 정본 파이썬 서버 쪽 ↔ Rust 호스트.
#[test]
fn our_host_works_with_the_python_client() {
    let spot = Spot::new();
    let host = spot.host();
    let script =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ptyhost/canon_client.py");
    let place = if cfg!(windows) {
        spot.paths.port()
    } else {
        spot.paths.sock()
    };
    let out = Command::new(python())
        .arg(script)
        .arg(repo())
        .arg(place)
        .arg(spot.paths.token())
        .env("PYTHONIOENCODING", "utf-8")
        .output()
        .unwrap();
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(out.status.success(), "{err}");
    let got: Value = serde_json::from_slice(&out.stdout).unwrap();
    let pid = got["pid"].as_u64().unwrap() as u32;
    assert_eq!(got["tree"], true);
    assert_eq!(got["panes"][0]["pid"], pid);
    assert_eq!(got["panes"][0]["pane"], 5);
    assert_eq!(
        (&got["panes"][0]["cols"], &got["panes"][0]["rows"]),
        (&json!(101), &json!(31))
    );
    // 정본은 종료값을 OS 가 준 그대로 싣는다.
    assert_eq!(got["status"], if cfg!(windows) { 3 } else { 3 << 8 });
    assert_eq!(got["shutdown"], true, "호스트가 먼저 끊어야 한다");
    assert!(host.done.wait(SOON));
    assert!(!is_alive(pid));
    spot.assert_clean();
}

/// 손상된 argv 는 띄우지 않고 오류로 답한다. 그 뒤로도 호스트는 멀쩡하다.
#[test]
fn a_corrupt_argv_is_refused_and_the_host_keeps_working() {
    let spot = Spot::new();
    let _host = spot.host();
    let mut raw = Raw::login(&spot.paths, None);
    let exploded: Vec<String> = "cmd.exe".chars().map(String::from).collect();
    for (pane, argv) in [
        (1, json!("cmd.exe")),
        (2, json!(exploded)),
        (3, json!(["sh", 1])),
    ] {
        let msg = json!({"op": "spawn", "pane": pane, "argv": argv, "cols": 80, "rows": 24});
        raw.stream.write_all(&encode_json(&msg)).unwrap();
        match raw.next() {
            Some(ToServer::Exit {
                pane: p,
                status: None,
                error: Some(why),
            }) => assert!(p == pane && why.contains("argv"), "{why}"),
            other => panic!("{other:?}"),
        }
    }
    raw.stream
        .write_all(&encode_json(&json!({"op": "resize", "pane": "x"})))
        .unwrap();
    raw.send(&ToHost::Ping);
    assert_eq!(raw.next(), Some(ToServer::Pong));
    raw.send(&ToHost::List);
    let Some(ToServer::ListReply(l)) = raw.next() else {
        panic!()
    };
    assert_eq!(l.panes, []);
    // 대조군: 같은 연결에서 멀쩡한 요청은 된다.
    raw.send(&ToHost::Spawn {
        pane: 4,
        cols: 80,
        rows: 24,
        spec: Ok(spec(shell())),
    });
    assert!(matches!(
        raw.next(),
        Some(ToServer::Spawned {
            pane: 4,
            pid: Some(_),
            ..
        })
    ));
    raw.stream
        .write_all(&encode_data(4, say("FINE").as_bytes()))
        .unwrap();
    raw.output_until("FINE-OK");
}

#[test]
fn a_missing_program_is_reported() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link
        .spawn(1, spec(vec!["no-such-program-1038".into()]), 80, 24)
        .unwrap();
    let screen = Screen::of(&pane);
    assert_eq!(screen.expect_end(), Ok(()));
    if cfg!(windows) {
        assert!(pane.wait_spawned(SOON).is_err());
        assert!(pane.spawn_error().is_some());
    } else {
        // POSIX 는 fork 뒤에 안다.
        wait("종료값", || {
            pane.exit_status().is_some_and(|s| s.code == 127)
        });
    }
    assert!(link.connected());
    link.detach();
}

/// 다른 연결이 밀어냈다 떠나면 스스로 다시 붙고, 셸과 그 사이의 출력이 이어진다.
#[test]
fn a_displaced_link_reconnects_and_keeps_its_panes() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link.spawn(1, spec(shell()), 100, 30).unwrap();
    pane.wait_spawned(SOON).unwrap();
    let screen = Screen::of(&pane);
    pane.write(say("ONE").as_bytes()).unwrap();
    screen.expect("ONE-OK");

    let rival = Raw::login(&spot.paths, Some(std::process::id()));
    events.expect("lost");
    drop(rival);
    events.expect("reconnected []");
    pane.write(say("TWO").as_bytes()).unwrap();
    screen.expect("TWO-OK");
    assert!(
        screen.end.lock().unwrap().is_none(),
        "읽기 반쪽이 이어져야 한다"
    );
    assert!(link.shutdown_host(SOON));
    spot.assert_clean();
}

/// 멈추면 출력이 안 오고, 풀면 그동안의 것이 온다. 새 서버가 붙으면 저절로 풀린다.
#[test]
fn pause_holds_output_until_resume_or_a_new_server() {
    let spot = Spot::new();
    let _host = spot.host();
    let mut raw = Raw::login(&spot.paths, None);
    raw.send(&ToHost::Spawn {
        pane: 1,
        cols: 100,
        rows: 30,
        spec: Ok(spec(shell())),
    });
    raw.stream
        .write_all(&encode_data(1, say("ONE").as_bytes()))
        .unwrap();
    raw.output_until("ONE-OK");

    let quiet = |raw: &mut Raw, tag: &str| {
        raw.send(&ToHost::Pause { pane: 1 });
        // 이미 읽던 한 번은 나온다 — 그것을 흘려보낸 뒤의 것이 막혀야 한다.
        raw.stream.write_all(&encode_data(1, b" ")).unwrap();
        std::thread::sleep(Duration::from_millis(500));
        raw.stream
            .write_all(&encode_data(1, say(tag).as_bytes()))
            .unwrap();
        std::thread::sleep(Duration::from_secs(1));
        raw.send(&ToHost::Ping);
        let mut early = Vec::new();
        while let Frame::Data { data, .. } = raw.frame().unwrap() {
            early.extend(data);
        }
        assert!(!contains(&early, &format!("{tag}-OK")), "멈췄는데 나왔다");
    };
    quiet(&mut raw, "HELD");
    raw.send(&ToHost::Resume { pane: 1 });
    raw.output_until("HELD-OK");

    quiet(&mut raw, "LEFT");
    drop(raw);
    let mut next = Raw::login(&spot.paths, None);
    next.output_until("LEFT-OK");
}

/// 읽는 쪽이 밀려도 하나도 안 잃는다(양이 수신함 상한을 넘는다).
#[test]
fn a_slow_reader_loses_nothing() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link.spawn(1, spec(shell()), 200, 50).unwrap();
    pane.wait_spawned(SOON).unwrap();
    let mut reader = pane.take_reader().unwrap();
    let flood = if cfg!(windows) {
        "for /L %i in (1,1,20000) do @echo line-%i-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\r"
    } else {
        "i=0; while [ $i -lt 20000 ]; do i=$((i+1)); echo line-$i-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; done\n"
    };
    pane.write(flood.as_bytes()).unwrap();
    std::thread::sleep(Duration::from_secs(4)); // 안 읽는다
    let mut got = Vec::new();
    let mut buf = [0u8; 65536];
    while !contains(&got[got.len().saturating_sub(200_000)..], "line-20000-x") {
        let n = reader.read(&mut buf).unwrap();
        assert!(n > 0);
        got.extend(&buf[..n]);
    }
    assert!(
        got.len() > 1024 * 1024,
        "{} 바이트 — 상한을 못 건드렸다",
        got.len()
    );
    if !cfg!(windows) {
        // ConPTY 는 화면을 다시 그려 보내 줄을 건너뛸 수 있다. 그 밖에서는 전부 있어야 한다.
        for i in (1..=20000).step_by(997) {
            assert!(contains(&got, &format!("line-{i}-x")), "{i}");
        }
    }
    assert!(link.shutdown_host(SOON));
}

/// close-tab 은 손자까지 끝내고 결과를 알린다.
#[test]
fn a_tree_close_ends_the_grandchildren() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link.spawn(3, spec(shell()), 100, 30).unwrap();
    let pid = pane.wait_spawned(SOON).unwrap();
    let screen = Screen::of(&pane);
    let child = if cfg!(windows) {
        "ping -n 300 127.0.0.1\r"
    } else {
        "sleep 300\n"
    };
    pane.write(child.as_bytes()).unwrap();
    let name = if cfg!(windows) { "ping" } else { "sleep" };
    wait("손자가 뜨기", || {
        pane.foreground_command()
            .is_some_and(|c| c.to_lowercase().starts_with(name))
    });
    let shell_exit = ExitWatch::open(pid).unwrap();
    assert!(!shell_exit.exited());
    assert!(pane.tree_capable());
    pane.kill_tree();
    let ok = if cfg!(windows) { Some(true) } else { None };
    events.expect(&format!("tree_closed 3 {ok:?}"));
    assert_eq!(screen.expect_end(), Ok(()));
    assert!(shell_exit.wait(SOON));
    assert_eq!(link.list().unwrap().panes, []);
    // 이미 없는 패널의 부탁에는 «모른다» 가 온다.
    pane.kill_tree();
    let mut raw = Raw::login(&spot.paths, None);
    raw.send(&ToHost::Signal {
        pane: 99,
        how: server::ptyhost::proto::How::Tree,
    });
    assert_eq!(
        raw.next(),
        Some(ToServer::TreeClosed { pane: 99, ok: None })
    );
    link.detach();
}

#[test]
fn an_exiting_shell_reports_its_status() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link.spawn(1, spec(shell()), 80, 24).unwrap();
    let screen = Screen::of(&pane);
    let line = if cfg!(windows) {
        "exit 7\r"
    } else {
        "exit 7\n"
    };
    pane.write(line.as_bytes()).unwrap(); // 만드는 중에 보내도 순서대로 간다
    assert_eq!(screen.expect_end(), Ok(()));
    assert_eq!(pane.exit_status().unwrap().code, 7);
    assert!(pane.write(b"x").is_err());
    pane.close();
    assert_eq!(link.list().unwrap().panes, []);
    link.detach();
}

/// 토큰이 틀리면 주인을 못 밀어낸다. 조회와 `idle_only` 도 마찬가지다.
#[test]
fn strangers_and_probes_do_not_displace_the_server() {
    let spot = Spot::new();
    let _host = spot.host();
    let events = Arc::new(Events::default());
    let (link, _) = spot.attach(&events);
    let pane = link.spawn(1, spec(shell()), 80, 24).unwrap();
    pane.wait_spawned(SOON).unwrap();
    let screen = Screen::of(&pane);

    for first in [
        ToHost::Auth {
            token: "0".repeat(64),
        },
        ToHost::Shutdown,
        ToHost::Owner { pid: Some(1) },
    ] {
        let mut raw = Raw::connect(&spot.paths);
        raw.send(&first);
        assert_eq!(raw.frame(), None, "{first:?}");
    }
    assert_eq!(manager::peek_listing(&spot.paths).unwrap().panes.len(), 1);
    assert!(
        !manager::shutdown_host_sync(&spot.paths, true),
        "패널이 있다"
    );
    let token = proto::endpoint::read_token_at(&spot.paths.token()).unwrap();
    let ask = |token: &str, query| manager::shutdown_orphan_sync(&spot.paths, token, None, query);
    assert!(ask(&token, true));
    assert!(!ask("bad", true));
    assert!(!ask(&token, false), "주인이 붙어 있다");

    pane.write(say("STILL").as_bytes()).unwrap();
    screen.expect("STILL-OK");
    assert_eq!(*events.0.lock().unwrap(), Vec::<String>::new());
    assert!(manager::shutdown_host_sync(&spot.paths, false));
    link.detach();
    spot.assert_clean();
}

/// 정본의 `shutdown_host_sync` 처럼 부탁을 보내고 바로 끊어도 내려간다(맥은 끊긴 소켓에 시한을 못 건다).
#[test]
fn a_shutdown_request_survives_an_early_hangup() {
    for i in 0..20 {
        let spot = Spot::new();
        let host = spot.host();
        let token = proto::endpoint::read_token_at(&spot.paths.token()).unwrap();
        let mut out = ToHost::Auth { token }.encode();
        out.extend(ToHost::Probe.encode());
        out.extend(ToHost::Shutdown.encode());
        if cfg!(unix) && i % 2 == 0 {
            // 인사도 안 읽고 끊는다. TCP 에서는 RST 가 되어 부탁이 사라질 수 있다.
            let mut s = Stream::connect_unix(&spot.paths.sock()).unwrap();
            s.write_all(&out).unwrap();
        } else {
            Raw::connect(&spot.paths).stream.write_all(&out).unwrap();
        }
        assert!(host.done.wait(Duration::from_secs(20)), "{i}번째 부탁이 버려졌다");
        spot.assert_clean();
    }
}

/// 주인이 죽고 아무도 안 붙으면 셸을 닫고 내려간다. 주인이 살아 있으면 안 내려간다.
#[test]
fn an_orphaned_host_stops_itself() {
    let grace = Some(Duration::from_millis(400));
    let run = |owner: u32| {
        let spot = Spot::new();
        let cfg = HostConfig {
            grace,
            ..spot.config()
        };
        // 워치독은 호스트가 **뜬 때부터** 유예를 센다 — 그 안에 아무도 안 붙으면 주인 없는 호스트는
        // (맞게) 내려간다. 붙는 데 0.4초가 넘게 걸리는 상자에서는 이 시험이 그 경주에 져 60초 뒤에
        // 떨어졌다(pytmux-1058 · 예순 번쯤에 한 번). 재려는 것은 «붙은 뒤» 이므로 붙고 나서 살림을 돌린다.
        let host = Host::start(cfg).unwrap();
        let mut raw = Raw::login(&spot.paths, Some(owner));
        let host = spot.keep(host);
        raw.send(&ToHost::Spawn {
            pane: 1,
            cols: 80,
            rows: 24,
            spec: Ok(spec(shell())),
        });
        let Some(ToServer::Spawned { pid: Some(pid), .. }) = raw.next() else {
            panic!()
        };
        std::thread::sleep(Duration::from_secs(1));
        assert!(!host.done.is_set(), "붙어 있는데 내려갔다");
        drop(raw);
        (spot, host, ExitWatch::open(pid).unwrap())
    };
    let (_spot, host, shell_exit) = run(std::process::id());
    assert!(!host.done.wait(Duration::from_secs(3)), "주인이 살아 있다");
    assert!(!shell_exit.exited());
    drop(host);
    assert!(shell_exit.wait(SOON));

    let (spot, host, shell_exit) = run(dead_pid());
    assert!(host.done.wait(SOON), "고아인데 안 내려갔다");
    assert!(shell_exit.wait(SOON));
    spot.assert_clean();
}

/// 완전 재시작의 회수: 주인이 죽은 것이 확인될 때만 내려간다.
#[test]
fn an_orphan_is_reaped_on_request_only_when_its_owner_is_dead() {
    for (owner, expected) in [(std::process::id(), false), (dead_pid(), true)] {
        let spot = Spot::new();
        let host = spot.host();
        drop(Raw::login(&spot.paths, Some(owner)));
        let token = proto::endpoint::read_token_at(&spot.paths.token()).unwrap();
        let ask = |who| manager::shutdown_orphan_sync(&spot.paths, &token, who, false);
        std::thread::sleep(Duration::from_millis(500)); // 앞 연결이 끊긴 것을 알 틈
        assert!(!ask(Some(1)), "다른 주인을 물었다");
        assert_eq!(ask(Some(owner)), expected);
        assert_eq!(host.done.wait(Duration::from_secs(5)), expected);
    }
}

/// 앞 서버가 죽은 것이 확인될 때만 모르는 패널을 닫는다.
#[test]
fn unknown_panes_are_pruned_only_after_their_server_died() {
    for (owner, pruned) in [(std::process::id(), false), (dead_pid(), true)] {
        let spot = Spot::new();
        let _host = spot.host();
        let mut raw = Raw::login(&spot.paths, Some(owner));
        raw.send(&ToHost::Spawn {
            pane: 8,
            cols: 80,
            rows: 24,
            spec: Ok(spec(shell())),
        });
        assert!(matches!(raw.next(), Some(ToServer::Spawned { .. })));
        drop(raw);
        let events = Arc::new(Events::default());
        let (link, listing) = spot.attach(&events);
        assert_eq!(next_pane_id(&listing), 9);
        // 주인이 그대로면(같은 pid) 앞 주인은 «모른다» 다.
        assert_eq!(listing.prev_owner_alive, pruned.then_some(false));
        let want = if pruned { vec![8] } else { vec![] };
        assert_eq!(link.finish_adoption(), want);
        assert_eq!(link.list().unwrap().panes.len(), usize::from(!pruned));
        link.detach();
    }
}

/// 새 패널을 만드는 동안에도 다른 패널과 연결은 돈다.
#[test]
fn spawning_does_not_hold_up_the_connection() {
    let spot = Spot::new();
    let _host = spot.host();
    let mut raw = Raw::login(&spot.paths, None);
    for pane in 1..=3 {
        raw.send(&ToHost::Spawn {
            pane,
            cols: 80,
            rows: 24,
            spec: Ok(spec(shell())),
        });
    }
    raw.send(&ToHost::List);
    raw.send(&ToHost::Close { pane: 3 }); // 만드는 중에 온 닫기도 듣는다
    let mut spawned = 0;
    let listing = loop {
        match raw.next().unwrap() {
            ToServer::Spawned { .. } => spawned += 1,
            ToServer::ListReply(l) => break l,
            other => panic!("{other:?}"),
        }
    };
    assert_eq!(listing.panes.len(), 3, "만드는 중인 패널도 목록에 있다");
    assert!(spawned < 3, "목록이 셋을 다 만들 때까지 기다렸다");
    while spawned < 3 {
        if let ToServer::Spawned { .. } = raw.next().unwrap() {
            spawned += 1;
        }
    }
    wait("닫힌 패널이 빠지기", || {
        raw.send(&ToHost::List);
        matches!(raw.next(), Some(ToServer::ListReply(l)) if l.panes.len() == 2)
    });
}

/// 바로 죽는 호스트를 예산이 다할 때까지 기다리지 않고, 까닭을 싣는다.
#[test]
fn a_host_that_dies_at_startup_is_reported_at_once() {
    let spot = Spot::new();
    let events = Arc::new(Events::default());
    let mut launch = spot.launch();
    launch
        .last_mut()
        .unwrap()
        .replace_range(.., "socket=tcp:../bad@x:0");
    let began = Instant::now();
    let budget = Duration::from_secs(300);
    let Err(why) = HostLink::open(spot.paths.clone(), launch, budget, events) else {
        panic!("붙었다")
    };
    assert!(began.elapsed() < Duration::from_secs(60), "{why}");
    assert!(
        why.contains("exited during startup") && why.contains("../bad"),
        "{why}"
    );
    spot.assert_clean();
}

/// 제 프로세스의 PTY 도 같은 트레이트로 쓴다.
#[test]
fn a_local_pty_is_the_same_kind_of_pane() {
    home();
    let pty = pty::spawn(&shell(), 80, 24, None, None).unwrap();
    let pane: Box<dyn PaneIo> = Box::new(pty);
    let screen = Screen::of(&*pane);
    pane.write(say("LOCAL").as_bytes()).unwrap();
    screen.expect("LOCAL-OK");
    assert!(pane.set_winsize(25, 81, None));
    assert_eq!(pane.host_pane(), None);
    pane.retire(Duration::from_secs(2));
    assert_eq!(screen.expect_end(), Ok(()));
    wait("종료값", || pane.exit_status().is_some());
}

#[test]
fn pane_handles_are_shareable() {
    fn check<T: Send + Sync + Clone>() {}
    check::<HostPane>();
    check::<HostLink>();
}

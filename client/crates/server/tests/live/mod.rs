//! 진짜 이진을 격리된 홈에서 띄우고 소켓으로 말한다.
#![allow(dead_code)] // 시험 이진마다 쓰는 것이 다르다

use std::ffi::OsString;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{Value, json};
use server::features::issue::key::Key;
use server::ipc::StateEnv;

pub const LIMIT: Duration = Duration::from_secs(60);

pub trait Wire: Read + Write + Send {}
impl<T: Read + Write + Send> Wire for T {}

/// 상태 파일들의 앞부분. Unix 는 소켓 경로 자체가 그것이다.
const BASE: &str = if cfg!(windows) { "default" } else { "default.sock" };

pub struct Server {
    /// 처음 띄운 프로세스. 재시작하면 끝나고 다음 서버는 `.server.pid` 로만 안다.
    child: Child,
    home: PathBuf,
    host: bool,
    env: Vec<(&'static str, OsString)>,
}

impl Server {
    pub fn start(name: &str) -> Self {
        Self::start_with(name, false)
    }

    /// `host` 면 셸을 pty-host 에 띄운다.
    pub fn start_with(name: &str, host: bool) -> Self {
        let s = Self::launch(name, host, None, |_| Vec::new());
        if host {
            assert!(s.published(".ptyhost.pid").exists(), "호스트가 안 떴다: {}", s.log());
        }
        s
    }

    /// 재시작 파일의 내용을 주고 띄운다.
    pub fn resumed(name: &str, text: &str) -> Self {
        Self::launch(name, false, Some(text), |_| Vec::new())
    }

    /// 홈을 꾸민 뒤 띄운다. `setup` 은 더 줄 환경을 준다.
    pub fn prepared(name: &str, host: bool, setup: impl FnOnce(&Path) -> Vec<(&'static str, OsString)>) -> Self {
        Self::launch(name, host, None, setup)
    }

    /// 갑자기 죽이고(재부팅) 같은 홈에서 다시 띄운다.
    pub fn crash_and_start(&mut self) {
        self.child.kill().unwrap();
        self.child.wait().unwrap();
        self.child = Self::spawn(&self.home, self.host, None, &self.env);
        self.ready();
    }

    fn launch(
        name: &str,
        host: bool,
        resume: Option<&str>,
        setup: impl FnOnce(&Path) -> Vec<(&'static str, OsString)>,
    ) -> Self {
        // Unix 소켓 경로는 104바이트까지라 짧게 짓는다. macOS 의 임시 디렉터리는 길다.
        let root = if cfg!(unix) { "/tmp".into() } else { std::env::temp_dir() };
        let home = root.join(format!("pcore-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        std::fs::create_dir_all(home.join("state")).unwrap();
        std::fs::write(home.join("config"), "").unwrap();
        let env = setup(&home);
        let child = Self::spawn(&home, host, resume, &env);
        let s = Self { child, home, host, env };
        s.ready();
        s
    }

    fn spawn(home: &Path, host: bool, resume: Option<&str>, env: &[(&'static str, OsString)]) -> Child {
        let mut c = Command::new(env!("CARGO_BIN_EXE_pytmux-server"));
        c.arg("server");
        if let Some(text) = resume {
            let file = home.join("state").join(format!("{BASE}.resume.json"));
            std::fs::write(&file, text).unwrap();
            c.arg("--resume").arg(&file);
        }
        c.env("PYTMUX_HOME", home)
            .env("PYTMUX_CONFIG", home.join("config"))
            // 사용자의 Claude 기록과 이슈 자격을 안 읽는다.
            .env("CLAUDE_CONFIG_DIR", home.join("claude"))
            .env("LOCALAPPDATA", home.join("local"))
            .env("PYTMUX_CLAUDE_USAGE_API", "0")
            .env("PYTMUX_PTY_HOST", if host { "1" } else { "0" })
            // 시험이 죽어도 호스트가 오래 남지 않는다.
            .env("PYTMUX_PTYHOST_GRACE", "20")
            .env_remove("PYTMUX")
            .env_remove("PYTMUX_SERVER_BIN")
            // 사용자의 셸 설정이 PATH 를 바꾸면 시험이 꾸민 `claude` 대신 진짜가 뜬다.
            .env("SHELL", "/bin/sh")
            .env_remove("ENV")
            .envs(env.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap()
    }

    fn ready(&self) {
        // 죽은 서버가 남긴 파일일 수 있어 답까지 본다.
        let answers = || {
            let Ok(token) = std::fs::read_to_string(self.published(".token")) else { return false };
            let Some(io) = self.dial() else { return false };
            let mut c = Client { io, seen: Vec::new() };
            c.send(&json!({"t": "list", "token": token.trim()}));
            c.try_recv().is_some_and(|m| m["t"] == "list")
        };
        self.wait("서버가 안 떴다", answers);
    }

    fn wait(&self, what: &str, done: impl Fn() -> bool) {
        let end = Instant::now() + LIMIT;
        while !done() {
            assert!(Instant::now() < end, "{what}: {}", self.log());
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// 이 서버의 이슈 신원으로 그 패널이 누구인지 묻는다. 모르는 키면 `Null`.
    pub fn who_is(&self, pane_ref: &str) -> Value {
        let env = StateEnv { windows: cfg!(windows), pytmux_home: Some(self.home.clone()), ..Default::default() };
        let token = std::fs::read_to_string(self.published(".token")).unwrap();
        let proof = Key::load(&env).unwrap().local_proof(token.trim(), pane_ref);
        let ask = json!({"t": "issue-pane-context", "pane_ref": pane_ref, "local_proof": proof});
        self.open(ask).until(|m| m["t"] == "issue-pane-context")["context"].clone()
    }

    /// 지금 서버의 pid.
    pub fn pid(&self) -> u32 {
        let text = std::fs::read_to_string(self.published(".server.pid")).unwrap();
        text.trim().parse().unwrap()
    }

    pub fn control(&self, line: &str) -> String {
        let mut c = self.open(json!({"t": "control", "line": line}));
        c.until(|m| m["t"] == "ok")["result"].as_str().unwrap().to_owned()
    }

    /// 재시작을 시키고 다음 서버가 답할 때까지 기다린다.
    pub fn restart(&mut self, c: &mut Client) {
        assert_eq!(self.control("restart-server"), "restarting", "{}", self.log());
        c.until(|m| m["t"] == "restarting");
        c.wait_eof();
        let ready = || {
            let Ok(token) = std::fs::read_to_string(self.published(".token")) else { return false };
            let Some(io) = self.dial() else { return false };
            let mut c = Client { io, seen: Vec::new() };
            c.send(&json!({"t": "list", "token": token.trim()}));
            c.try_recv().is_some_and(|m| m["t"] == "list" && m["sessions"][0].is_object())
        };
        self.wait("다음 서버가 안 뜬다", ready);
    }

    pub fn state(&self, name: &str) -> PathBuf {
        self.home.join("state").join(name)
    }

    pub fn published(&self, suffix: &str) -> PathBuf {
        self.state(&format!("{BASE}{suffix}"))
    }

    #[cfg(windows)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let text = std::fs::read_to_string(self.state("default.port")).ok()?;
        let port: u16 = text.trim().rsplit(|c: char| !c.is_ascii_digit()).next()?.parse().ok()?;
        let s = std::net::TcpStream::connect(("127.0.0.1", port)).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        s.set_nodelay(true).ok()?;
        Some(Box::new(s))
    }

    #[cfg(unix)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let s = std::os::unix::net::UnixStream::connect(self.state("default.sock")).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        Some(Box::new(s))
    }

    pub fn open(&self, mut first: Value) -> Client {
        let token = std::fs::read_to_string(self.published(".token")).unwrap();
        first["token"] = token.trim().into();
        let mut c = Client { io: self.dial().unwrap(), seen: Vec::new() };
        c.send(&first);
        c
    }

    pub fn attach(&self) -> Client {
        let mut c = self.open(json!({"t": "hello", "proto": 1, "cols": 80, "rows": 24}));
        c.until(|m| m["t"] == "status");
        c
    }

    pub fn log(&self) -> String {
        std::fs::read_to_string(self.published(".error.log")).unwrap_or_default()
    }

    /// 서버를 내리고 끝날 때까지 기다린다.
    pub fn stop(self) {
        self.stop_and(|| ());
    }

    /// 내려간 뒤 홈을 지우기 전에 `check` 를 부른다.
    pub fn stop_and(mut self, check: impl FnOnce()) {
        let pid = self.pid();
        assert_eq!(self.control("kill-server"), "ok");
        if pid == self.child.id() {
            let end = Instant::now() + LIMIT;
            let code = loop {
                if let Some(s) = self.child.try_wait().unwrap() {
                    break s;
                }
                assert!(Instant::now() < end, "서버가 안 내려간다");
                std::thread::sleep(Duration::from_millis(20));
            };
            assert!(code.success(), "{code}: {}", self.log());
        }
        let left = || -> Vec<String> {
            let names = ["default.port".into(), "default.sock".into()].into_iter();
            let more = [".token", ".server.pid", ".ptyhost.pid", ".ptyhost.token", ".ptyhost.port"];
            names
                .chain(more.map(|s| format!("{BASE}{s}")))
                .filter(|n: &String| self.state(n).exists())
                .collect()
        };
        self.wait("서버가 남긴 파일이 있다", || left().is_empty());
        check();
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        // 시험이 넘어져도 남기지 않는다. 다음 서버는 이 홈의 소켓으로, 처음 것은 핸들로 끝낸다 — 번호가
        // 재사용된 남의 것을 안 건드린다.
        if let (Some(io), Ok(token)) = (self.dial(), std::fs::read_to_string(self.published(".token"))) {
            let mut c = Client { io, seen: Vec::new() };
            c.send(&json!({"t": "kill-server", "token": token.trim()}));
            c.try_recv();
            std::thread::sleep(Duration::from_secs(1));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        remove(&self.home);
    }
}

fn remove(dir: &Path) {
    for _ in 0..50 {
        if std::fs::remove_dir_all(dir).is_ok() || !dir.exists() {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

pub struct Client {
    pub io: Box<dyn Wire>,
    pub seen: Vec<Value>,
}

impl Client {
    pub fn send(&mut self, v: &Value) {
        let body = serde_json::to_vec(v).unwrap();
        // 끊긴 연결이면 읽는 쪽이 안다.
        let _ = self.io.write_all(&(body.len() as u32).to_be_bytes());
        let _ = self.io.write_all(&body);
    }

    pub fn cmd(&mut self, action: &str, mut args: Value) {
        args["t"] = "cmd".into();
        args["action"] = action.into();
        self.send(&args);
    }

    pub fn type_line(&mut self, text: &str) {
        let data = base64::engine::general_purpose::STANDARD.encode(format!("{text}\r"));
        self.send(&json!({"t": "input", "data": data}));
    }

    #[track_caller]
    fn recv(&mut self) -> Value {
        self.try_recv().expect("프레임을 기다리다 끊겼다")
    }

    /// 끊겼으면 `None`.
    pub fn try_recv(&mut self) -> Option<Value> {
        let mut head = [0; 4];
        self.io.read_exact(&mut head).ok()?;
        let mut body = vec![0; u32::from_be_bytes(head) as usize];
        self.io.read_exact(&mut body).ok()?;
        let v: Value = serde_json::from_slice(&body).unwrap();
        self.seen.push(v.clone());
        Some(v)
    }

    pub fn wait_eof(&mut self) {
        let end = Instant::now() + LIMIT;
        while self.try_recv().is_some() {
            assert!(Instant::now() < end, "서버가 연결을 안 닫는다");
        }
    }

    /// 조건에 맞는 프레임이 올 때까지 읽는다.
    #[track_caller]
    pub fn until(&mut self, hit: impl Fn(&Value) -> bool) -> Value {
        let end = Instant::now() + LIMIT;
        loop {
            let v = self.recv();
            if hit(&v) {
                return v;
            }
            assert!(Instant::now() < end, "기다린 프레임이 안 왔다");
        }
    }

    /// 화면 어디든(`pane` 의) 그 글이 보일 때까지.
    #[track_caller]
    pub fn until_text(&mut self, pane: i64, want: &str) {
        self.until(|m| {
            let screen = m["t"] == "screen" || m["t"] == "screen-delta";
            screen && m["pane"] == pane && m["rows"].to_string().contains(want)
        });
    }
}

//! 원격 페더레이션을 진짜 이진 둘로 돌린다. 둘 다 격리된 홈에 뜨고, `ssh` 는 `PATH` 앞에 둔 가짜다
//! (`common/fake_ssh.rs`). 같은 머신 직결의 붙기·재연결은 `tests/test_blackbox_federation.py` 가 정본과
//! 같은 단언으로 잰다.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{Value, json};

const LIMIT: Duration = Duration::from_secs(60);

trait Wire: Read + Write + Send {}
impl<T: Read + Write + Send> Wire for T {}

/// 가짜 `ssh` 를 한 번만 짓는다.
fn fake_ssh() -> &'static Path {
    static EXE: OnceLock<PathBuf> = OnceLock::new();
    EXE.get_or_init(|| {
        let dir = std::env::temp_dir().join(format!("pfssh-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let exe = dir.join(if cfg!(windows) { "ssh.exe" } else { "ssh" });
        let src = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/common/fake_ssh.rs");
        let rustc = std::env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
        let made = Command::new(rustc).args(["--edition", "2021", "-o"]).arg(&exe).arg(src).status();
        assert!(made.unwrap().success());
        exe
    })
}

/// 번들 OpenConsole 의 폴더. `pty` 크레이트의 시험과 같은 이름이다.
fn conpty_dir() -> Option<std::ffi::OsString> {
    std::env::var_os("PYTMUX_TEST_CONPTY_DIR").filter(|d| !d.is_empty())
}

struct Server {
    child: Child,
    home: PathBuf,
    ssh: PathBuf,
}

impl Server {
    fn start(name: &str) -> Self {
        // Unix 소켓 경로는 104바이트까지라 짧게 짓는다.
        let home = std::env::temp_dir().join(format!("pfed-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        let ssh = home.join("ssh");
        std::fs::create_dir_all(&ssh).unwrap();
        std::fs::copy(fake_ssh(), ssh.join(fake_ssh().file_name().unwrap())).unwrap();
        let config = home.join("config");
        std::fs::write(&config, "").unwrap();
        let old = std::env::var_os("PATH").unwrap_or_default();
        let path = std::env::join_paths(std::iter::once(ssh.clone()).chain(std::env::split_paths(&old)));
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_pytmux-server"));
        if let Some(dir) = conpty_dir() {
            cmd.env("PYTMUX_CONPTY_DIR", dir);
        }
        let child = cmd
            .arg("server")
            .env("PYTMUX_HOME", &home)
            .env("PYTMUX_CONFIG", &config)
            .env("PYTMUX_CLAUDE_USAGE_API", "0")
            .env("PYTMUX_PTY_HOST", "0")
            .env("PATH", path.unwrap())
            .env_remove("PYTMUX")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let s = Self { child, home, ssh };
        let end = Instant::now() + LIMIT;
        while s.dial().is_none() || !s.state(".token").exists() {
            assert!(Instant::now() < end, "서버가 안 떴다: {}", s.log());
            std::thread::sleep(Duration::from_millis(20));
        }
        s
    }

    /// 상태 파일. Unix 에서는 이름이 소켓 경로에 붙는다(`default.sock.token`).
    fn state(&self, suffix: &str) -> PathBuf {
        let base = if cfg!(windows) { "default" } else { "default.sock" };
        self.home.join("state").join(format!("{base}{suffix}"))
    }

    #[cfg(windows)]
    fn port(&self) -> Option<u16> {
        let text = std::fs::read_to_string(self.state(".port")).ok()?;
        text.trim().rsplit(|c: char| !c.is_ascii_digit()).next()?.parse().ok()
    }

    #[cfg(windows)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let s = TcpStream::connect(("127.0.0.1", self.port()?)).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        s.set_nodelay(true).ok()?;
        Some(Box::new(s))
    }

    #[cfg(unix)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let s = std::os::unix::net::UnixStream::connect(self.state("")).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        Some(Box::new(s))
    }

    fn token(&self) -> String {
        std::fs::read_to_string(self.state(".token")).unwrap().trim().to_owned()
    }

    /// `host` 로 가는 가짜 ssh 의 할 일.
    fn host(&self, host: &str, plan: &str) {
        std::fs::write(self.ssh.join(format!("{host}.peer")), plan).unwrap();
    }

    /// `host` 라는 이름으로 `peer` 에 닿게 한다.
    fn route(&self, host: &str, peer: &Server) {
        #[cfg(windows)]
        let at = format!("tcp 127.0.0.1:{}", peer.port().unwrap());
        #[cfg(unix)]
        let at = format!("unix {}", peer.state("").display());
        self.host(host, &format!("{at} {}", peer.token()));
    }

    fn open(&self, mut first: Value) -> Client {
        first["token"] = self.token().into();
        let mut c = Client { io: self.dial().unwrap(), seen: Vec::new() };
        c.send(&first);
        c
    }

    fn attach(&self) -> Client {
        let mut c = self.open(json!({"t": "hello", "proto": 1, "cols": 80, "rows": 24}));
        c.until(|m| m["t"] == "status");
        c
    }

    fn log(&self) -> String {
        std::fs::read_to_string(self.state(".error.log")).unwrap_or_default()
    }

    /// 서버를 내리고 끝날 때까지 기다린다.
    fn stop(mut self) {
        assert!(!self.log().contains("Panic:"), "{}", self.log());
        let mut c = self.open(json!({"t": "control", "line": "kill-server"}));
        assert_eq!(c.until(|m| m["t"] == "ok")["result"], "ok");
        let end = Instant::now() + LIMIT;
        while self.child.try_wait().unwrap().is_none() {
            assert!(Instant::now() < end, "서버가 안 내려간다");
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        // 시험이 넘어져도 남기지 않는다. 핸들로 끝내므로 번호가 재사용된 남의 것을 안 건드린다.
        let _ = self.child.kill();
        let _ = self.child.wait();
        for _ in 0..50 {
            if std::fs::remove_dir_all(&self.home).is_ok() || !self.home.exists() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

struct Client {
    io: Box<dyn Wire>,
    seen: Vec<Value>,
}

impl Client {
    fn send(&mut self, v: &Value) {
        self.io.write_all(&frame(v)).unwrap();
    }

    fn cmd(&mut self, action: &str, mut args: Value) {
        args["t"] = "cmd".into();
        args["action"] = action.into();
        self.send(&args);
    }

    fn type_line(&mut self, text: &str) {
        let data = base64::engine::general_purpose::STANDARD.encode(format!("{text}\r"));
        self.send(&json!({"t": "input", "data": data}));
    }

    fn recv(&mut self) -> Value {
        let v = read(&mut self.io)
            .unwrap_or_else(|e| panic!("프레임을 기다리다 끊겼다: {e} {:#?}", self.kinds()));
        self.seen.push(v.clone());
        v
    }

    fn until(&mut self, hit: impl Fn(&Value) -> bool) -> Value {
        let end = Instant::now() + LIMIT;
        loop {
            let v = self.recv();
            if hit(&v) {
                return v;
            }
            assert!(Instant::now() < end, "기다린 프레임이 안 왔다: {:?}", self.kinds());
        }
    }

    fn kinds(&self) -> Vec<String> {
        let tail = &self.seen[self.seen.len().saturating_sub(12)..];
        tail.iter().map(|m| m.to_string().chars().take(160).collect()).collect()
    }

    fn until_text(&mut self, want: &str) -> Value {
        self.until(|m| screen(m) && m["rows"].to_string().contains(want))
    }

    fn notice(&mut self, key: &str) -> Value {
        self.until(|m| m["t"] == "notice" && m["key"] == key)
    }

    /// 병합 탭바에 원격 탭이 `n` 개가 될 때까지.
    fn until_remote_tabs(&mut self, n: usize) -> Value {
        self.until(|m| m["t"] == "status" && m["windows"].is_array() && remote_tabs(m).len() == n)
    }

    /// 원격 탭으로 들어가 그 배치를 받는다.
    fn enter(&mut self, index: i64) -> Value {
        self.cmd("select_window", json!({"index": index}));
        self.until(|m| m["t"] == "layout")
    }
}

fn screen(m: &Value) -> bool {
    m["t"] == "screen" || m["t"] == "screen-delta"
}

fn remote_tabs(status: &Value) -> Vec<&Value> {
    status["windows"].as_array().unwrap().iter().filter(|w| w["remote"] == true).collect()
}

fn frame(v: &Value) -> Vec<u8> {
    let body = serde_json::to_vec(v).unwrap();
    [&(body.len() as u32).to_be_bytes()[..], &body].concat()
}

fn read(io: &mut impl Read) -> std::io::Result<Value> {
    let mut head = [0; 4];
    io.read_exact(&mut head)?;
    let mut body = vec![0; u32::from_be_bytes(head) as usize];
    io.read_exact(&mut body)?;
    Ok(serde_json::from_slice(&body).unwrap())
}

/// 셸이 셈해야 나오는 글: (칠 줄, 나올 글).
fn sum(a: u32) -> (String, String) {
    let line = if cfg!(windows) { format!("set /a {a}+34") } else { format!("echo $(({a}+34))") };
    (line, (a + 34).to_string())
}

#[test]
fn a_remote_tab_is_viewed_typed_into_and_left_over_ssh() {
    let (near, far) = (Server::start("near"), Server::start("far"));
    near.route("box", &far);
    let mut c = near.attach();
    let mut other = near.attach();
    c.cmd("remote_attach", json!({"host": "box"}));
    let n = c.notice("rnotice.attach_merged");
    assert!(n["text"].as_str().unwrap().contains("box"), "{n}");
    let argv = std::fs::read_to_string(near.ssh.join("box.argv")).unwrap();
    assert!(argv.starts_with("-T\n-o\nBatchMode=yes\n"), "{argv}");
    assert!(argv.ends_with("--\nbox\npytmux\nstdio-proxy"), "{argv}");
    let tabs = other.until_remote_tabs(1);
    assert!(remote_tabs(&tabs)[0]["name"].as_str().unwrap().starts_with("⇄box:"), "{tabs}");

    // 들어가면 상류의 화면을 받고 키도 상류로 간다.
    c.enter(1);
    let st = c.until(|m| m["t"] == "status" && remote_tabs(m).iter().any(|w| w["active"] == true));
    assert_eq!(st["windows"][0]["active"], false, "{st}");
    let (line, want) = sum(7100);
    c.type_line(&line);
    c.until_text(&want);
    // 상류에 직접 붙은 클라가 같은 것을 본다. 이 서버의 셸에는 아무것도 안 갔다.
    let mut up = far.attach();
    if !up.seen.iter().any(|m| screen(m) && m["rows"].to_string().contains(&want)) {
        up.until_text(&want);
    }
    let (line, here) = sum(8200);
    other.type_line(&line);
    other.until_text(&here);
    assert!(!other.seen.iter().any(|m| screen(m) && m["rows"].to_string().contains(&want)));

    // 크기도 상류로 간다.
    c.send(&json!({"t": "resize", "cols": 101, "rows": 31}));
    c.until(|m| m["t"] == "layout" && m["cols"] == 101);
    // 로컬 탭으로 나오면 로컬 화면이다.
    c.cmd("select_window", json!({"index": 0}));
    c.until_text(&here);
    let (line, back) = sum(9300);
    c.type_line(&line);
    c.until_text(&back);

    // 떼면 모두의 탭바에서 빠진다.
    c.cmd("remote_detach", json!({"host": "box"}));
    c.until_remote_tabs(0);
    other.until_remote_tabs(0);
    near.stop();
    far.stop();
}

#[test]
fn a_new_remote_tab_attaches_first_and_shows_it() {
    let (near, far) = (Server::start("nnear"), Server::start("nfar"));
    near.route("box", &far);
    let mut c = near.attach();
    c.cmd("remote_new_window", json!({"host": "box"}));
    c.until_remote_tabs(2);
    let (line, want) = sum(4400);
    c.type_line(&line);
    c.until_text(&want);
    // 명령도 상류의 것이다.
    c.cmd("split", json!({"orient": "lr"}));
    c.until(|m| m["t"] == "layout" && m["panes"].as_array().is_some_and(|p| p.len() == 2));
    // 고정은 이 서버만의 취향이라 상류가 모른다.
    c.cmd("set_pinned", json!({"index": 1, "value": true}));
    c.until(|m| m["t"] == "status" && remote_tabs(m).first().is_some_and(|w| w["pinned"] == true));
    // 숨긴 탭은 다시 안 보이고, 마지막 탭을 숨기면 링크가 끊긴다.
    c.cmd("remote_detach", json!({"index": 2}));
    c.until_remote_tabs(1);
    c.cmd("remote_detach", json!({"index": 1}));
    c.until_remote_tabs(0);
    near.stop();
    far.stop();
}

#[test]
fn failures_say_why_and_a_silent_ssh_is_killed_on_detach() {
    let near = Server::start("fail");
    near.host("shut", "fail me@shut: Permission denied (publickey).");
    let mut c = near.attach();
    c.cmd("remote_attach", json!({"host": "shut"}));
    let n = c.notice("rnotice.attach_fail");
    assert!(n.to_string().contains("shut"), "{n}");
    c.cmd("remote_attach", json!({"host": "-oProxyCommand=calc"}));
    c.notice("rnotice.attach_fail");
    c.cmd("remote_new_window", json!({"host": "shut"}));
    c.notice("rnotice.newtab_fail");
    c.cmd("remote_attach", json!({}));
    c.notice("rnotice.attach_fail");

    let door = TcpListener::bind("127.0.0.1:0").unwrap();
    near.host("mute", &format!("mute {}", door.local_addr().unwrap()));
    let mut hold = || {
        c.cmd("remote_attach", json!({"host": "mute"}));
        let mut s = knock(&door, &near);
        s.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
        s.read_exact(&mut [0; 4]).unwrap();
        // 붙는 동안에도 이 클라의 다른 일이 막히지 않는다.
        c.send(&json!({"t": "ping", "ts": 5}));
        c.until(|m| m["t"] == "pong" && m["ts"] == 5);
        s
    };
    let mut s = hold();
    let mut t = hold();
    // 상대가 죽어야 끝난다. 시한이 지나면 오류의 종류가 다르다.
    let gone = |s: &mut TcpStream| match s.read(&mut [0; 1]) {
        Ok(0) => true,
        Err(e) => e.kind() == std::io::ErrorKind::ConnectionReset,
        Ok(_) => false,
    };
    let mut d = near.attach();
    d.cmd("remote_detach", json!({}));
    assert!(gone(&mut s) && gone(&mut t), "떼었는데 ssh 가 살아 있다");
    let mut last = hold();
    near.stop();
    assert!(gone(&mut last), "서버가 내려갔는데 ssh 가 살아 있다");
}

/// 가짜 ssh 의 연결을 받는다. 바쁜 상자에서 ssh 가 안 떠도 시험이 매달리지 않게 시한을 둔다. ssh 를
/// 못 띄웠거나 ssh 가 붙기 전에 죽었으면 `near` 의 기록에 그 까닭이 있다.
fn knock(door: &TcpListener, near: &Server) -> TcpStream {
    door.set_nonblocking(true).unwrap();
    let end = Instant::now() + LIMIT;
    let s = loop {
        match door.accept() {
            Ok((s, _)) => break s,
            Err(_) => assert!(Instant::now() < end, "가짜 ssh 가 안 붙었다: {}", near.log()),
        }
        std::thread::sleep(Duration::from_millis(5));
    };
    door.set_nonblocking(false).unwrap();
    s.set_nonblocking(false).unwrap();
    s
}

/// 시험이 곧 상류다. 가짜 ssh 를 지나 붙은 연결을 돌려준다. hello 는 읽어 버린다.
fn accept(door: &TcpListener, near: &Server) -> TcpStream {
    let mut s = knock(door, near);
    s.set_read_timeout(Some(LIMIT)).unwrap();
    let hello = read(&mut s).unwrap();
    assert_eq!((&hello["t"], &hello["token"]), (&json!("hello"), &json!("tok")));
    s
}

fn merged(windows: usize) -> Value {
    let w = |i| json!({"index": i, "name": format!("w{i}"), "wid": i, "active": i == 0, "panes": [1]});
    let w: Vec<Value> = (0..windows).map(w).collect();
    json!({"t": "status", "session": "far", "boot_id": "b", "windows": w, "active_pane": 1})
}

#[test]
fn the_viewer_comes_home_when_the_upstream_breaks_and_it_reconnects() {
    let near = Server::start("broke");
    let door = TcpListener::bind("127.0.0.1:0").unwrap();
    near.host("evil", &format!("tcp {} tok", door.local_addr().unwrap()));
    let mut c = near.attach();
    c.cmd("remote_attach", json!({"host": "evil"}));
    let mut up = accept(&door, &near);
    up.write_all(&frame(&merged(2))).unwrap();
    c.notice("rnotice.attach_merged");
    c.cmd("select_window", json!({"index": 2}));
    let got = loop {
        let m = read(&mut up).unwrap();
        if m["t"] == "cmd" {
            break m;
        }
    };
    assert_eq!(got, json!({"t": "cmd", "action": "select_window", "index": 1}));
    // 복사 회신은 청한 클라에게만 간다. 그 뒤에 한 복사가 이미 나갔으면 글을 비워 온다.
    let mut other = near.attach();
    other.cmd("select_window", json!({"index": 1}));
    let mut copied = |c: &mut Client, back: &dyn Fn(&mut Client)| {
        c.cmd("copy_range", json!({"pane": 1, "x1": 0, "y1": 0, "x2": 3, "y2": 0}));
        let asked = loop {
            let m = read(&mut up).unwrap();
            if m["action"] == "copy_range" {
                break m["_req_token"].clone();
            }
        };
        back(c);
        let reply = json!({"t": "selection", "text": "far text", "_req_token": asked});
        up.write_all(&frame(&reply)).unwrap();
        up.write_all(&frame(&json!({"t": "clipboard", "pane": 1, "data": "end"}))).unwrap();
        c.until(|m| m["t"] == "selection")["text"].clone()
    };
    assert_eq!(copied(&mut c, &|_| {}), "far text");
    let late = copied(&mut c, &|c| {
        c.cmd("select_window", json!({"index": 0}));
        c.cmd("copy_range", json!({"pane": 1, "x1": 0, "y1": 0, "x2": 3, "y2": 0}));
        c.until(|m| m["t"] == "selection");
        c.cmd("select_window", json!({"index": 1}));
        // 상류가 시험이라 들어가도 오는 것이 없다. 서버가 처리했는지만 확인한다.
        c.send(&json!({"t": "ping", "ts": 9}));
        c.until(|m| m["t"] == "pong" && m["ts"] == 9);
    });
    assert_eq!(late, "");
    other.until(|m| m["t"] == "clipboard");
    other.until(|m| m["t"] == "clipboard");
    assert!(!other.seen.iter().any(|m| m["t"] == "selection"));
    // 길이 자리에 글자가 왔다. 스트림을 믿을 수 없으니 끊고 다시 붙는다.
    up.write_all(b"motd: hello\r\n").unwrap();
    c.until(|m| m["t"] == "layout");
    c.until_remote_tabs(0);
    let mut up = accept(&door, &near);
    up.write_all(&frame(&merged(1))).unwrap();
    let n = c.notice("rnotice.reconnected");
    assert!(n["text"].as_str().unwrap().contains("evil"), "{n}");
    // 고의로 끊었으면 다시 안 붙는다.
    up.write_all(&frame(&json!({"t": "bye"}))).unwrap();
    c.until_remote_tabs(0);
    door.set_nonblocking(true).unwrap();
    std::thread::sleep(Duration::from_millis(2500));
    assert!(door.accept().is_err(), "bye 뒤에 다시 붙었다");
    near.stop();
}

/// 화면은 코어를 거치지 않고 가고 상태줄과 로컬 배치는 코어가 보낸다. 두 길을 합쳐도 온 차례다.
#[test]
fn relayed_frames_keep_their_place_among_the_servers_own() {
    let near = Server::start("order");
    let door = TcpListener::bind("127.0.0.1:0").unwrap();
    near.host("evil", &format!("tcp {} tok", door.local_addr().unwrap()));
    let mut c = near.attach();
    c.cmd("remote_attach", json!({"host": "evil"}));
    let mut up = accept(&door, &near);
    up.write_all(&frame(&merged(1))).unwrap();
    c.notice("rnotice.attach_merged");
    c.cmd("select_window", json!({"index": 1}));
    // 상류가 시험이라 들어가도 오는 것이 없다. 서버가 처리했는지만 확인한다.
    c.send(&json!({"t": "ping", "ts": -1}));
    c.until(|m| m["t"] == "pong" && m["ts"] == -1);

    // 탭 목록이 바뀌었다는 상태줄이 그 뒤에 온 화면보다 먼저 닿는다.
    for i in 0..20usize {
        // 상태줄은 50ms 안에 거듭 오면 늦춰 보낸다.
        std::thread::sleep(Duration::from_millis(80));
        let tabs = 2 + i % 2;
        let far = json!({"t": "screen", "pane": 1, "rows": [], "n": i});
        up.write_all(&[frame(&merged(tabs)), frame(&far)].concat()).unwrap();
        let from = c.seen.len();
        c.until(|m| m["n"] == i);
        let told = |m: &Value| m["t"] == "status" && remote_tabs(m).len() == tabs;
        assert!(c.seen[from..].iter().any(told), "{i}: 화면이 상태줄을 앞질렀다");
    }

    // 쏟아지는 중에 로컬 탭으로 나오면, 로컬 배치 뒤에는 원격 화면이 한 장도 없다.
    let stop = Arc::<AtomicBool>::default();
    let f = stop.clone();
    let flood = std::thread::spawn(move || {
        let one = frame(&json!({"t": "screen", "pane": 1, "rows": [[["FAR", {}]]]}));
        while !f.load(Relaxed) && up.write_all(&one).is_ok() {}
    });
    let far = |m: &Value| screen(m) && m["rows"].to_string().contains("FAR");
    for i in 0..30 {
        c.until(far);
        c.cmd("select_window", json!({"index": 0}));
        c.until(|m| m["t"] == "layout");
        let from = c.seen.len();
        std::thread::sleep(Duration::from_millis(5));
        c.send(&json!({"t": "ping", "ts": i}));
        c.until(|m| m["t"] == "pong" && m["ts"] == i);
        assert!(!c.seen[from..].iter().any(far), "{i}: 나온 뒤에 원격 화면이 왔다");
        c.cmd("select_window", json!({"index": 1}));
    }
    stop.store(true, Relaxed);
    near.stop();
    let _ = flood.join();
}

/// 되풀이할 수 있는 난수(xorshift).
struct Rng(u64);

impl Rng {
    fn next(&mut self, n: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % n as u64) as usize
    }

    fn value(&mut self, depth: usize) -> Value {
        match self.next(if depth == 0 { 8 } else { 10 }) {
            0 => json!(null),
            1 => json!(self.next(2) == 0),
            2 => json!(-1),
            3 => json!(u64::MAX),
            4 => json!(i64::MIN),
            5 => json!(1e308),
            6 => json!("\u{1b}]0;x\u{7}한글".repeat(self.next(40))),
            7 => json!(self.next(5)),
            8 => (0..self.next(6)).map(|_| self.value(depth - 1)).collect(),
            _ => {
                let mut m = json!({});
                for _ in 0..self.next(8) {
                    m[KEYS[self.next(KEYS.len())]] = self.value(depth - 1);
                }
                m
            }
        }
    }
}

const TYPES: &[&str] = &[
    "status", "layout", "screen", "screen-delta", "blocks", "claude", "cwd", "content", "img-put",
    "img-place", "img-data", "selection", "clipboard", "alert", "notice", "server_caps", "pong",
    "search_results", "plugin_cells", "plugin_screen", "tab_preview", "ime_fix", "nope", "",
];
const KEYS: &[&str] = &[
    "windows", "panes", "index", "wid", "name", "active", "remote", "pinned", "kind", "content", "rows",
    "pane", "id", "x", "y", "w", "h", "blocks", "tail", "cwd", "hash", "placements", "text", "data",
    "_req_token", "boot_id", "actions", "caps", "active_pane", "cols", "session", "start", "end",
    "__pytmux_view_lacks", "plugin_badges", "key", "items", "zones", "runs", "title",
];

#[test]
fn a_hostile_upstream_cannot_hurt_the_local_server() {
    let near = Server::start("fuzz");
    let door = TcpListener::bind("127.0.0.1:0").unwrap();
    near.host("evil", &format!("tcp {} tok", door.local_addr().unwrap()));
    let mut local = near.attach();
    let mut c = near.open(json!({"t": "hello", "proto": 1, "cols": 80, "rows": 24,
        "caps": ["blocks", "claude", "cwd", "img", "native_overlay"]}));
    c.cmd("remote_attach", json!({"host": "evil"}));
    let mut rng = Rng(0x9E37_79B9_7F4A_7C15);
    // 보는 클라가 무엇을 받는지는 안 본다. 안 읽으면 느린 클라로 끊긴다.
    std::thread::spawn(move || while read(&mut c.io).is_ok() {});
    for round in 0..3 {
        let mut up = accept(&door, &near);
        up.write_all(&frame(&merged(3))).unwrap();
        if round == 0 {
            local.until_remote_tabs(3);
        }
        for i in 0..4000 {
            let mut m = json!({"t": TYPES[rng.next(TYPES.len())]});
            for _ in 0..rng.next(9) {
                m[KEYS[rng.next(KEYS.len())]] = rng.value(3);
            }
            if i % 50 == 0 {
                m = merged(rng.next(4));
            }
            if up.write_all(&frame(&m)).is_err() {
                panic!("온전한 프레임인데 끊겼다: {}", near.log());
            }
            // 쏟아지는 동안에도 이 서버는 답한다. 탭이 바뀔 때마다 오는 상태를 여기서 받아 두지 않으면
            // 바쁜 상자에서는 쏟는 데 5초가 넘어 `local` 이 느린 클라로 끊긴다.
            if i % 50 == 0 {
                local.send(&json!({"t": "ping", "ts": i}));
                local.until(|m| m["t"] == "pong" && m["ts"] == i);
            }
        }
        // 마지막은 저마다 다르게 망가뜨린다.
        let end: &[u8] = [&b"\xff\xff\xff\xff"[..], b"\0\0\0\x03{]}", b"\0\0\x10\0half"][round];
        up.write_all(end).unwrap();
        drop(up);
    }
    let (line, want) = sum(5500);
    local.type_line(&line);
    local.until_text(&want);
    local.cmd("remote_detach", json!({}));
    near.stop();
}

/// 글자 하나를 치고 화면에 나올 때까지(ms). 작은 것부터.
fn echoes(c: &mut Client, n: usize) -> Vec<f64> {
    let mut out: Vec<f64> = (0..n)
        .map(|i| {
            let ch = char::from(b'a' + (i % 26) as u8);
            let data = base64::engine::general_purpose::STANDARD.encode(ch.to_string());
            let at = Instant::now();
            c.send(&json!({"t": "input", "data": data}));
            c.until(screen);
            let ms = at.elapsed().as_secs_f64() * 1000.0;
            // 뒤늦은 프레임을 다음 글자의 답으로 세지 않게 비운다.
            std::thread::sleep(Duration::from_millis(40));
            c.send(&json!({"t": "ping", "ts": i}));
            c.until(|m| m["t"] == "pong" && m["ts"] == i);
            // pong 은 코어가 막 한가해진 때에 온다. 곧바로 치면 묶인 코어도 한가한 틈에만 재게 된다.
            std::thread::sleep(Duration::from_millis(1 + i as u64 % 7));
            ms
        })
        .collect();
    out.sort_by(f64::total_cmp);
    out
}

/// 코어 스레드가 답하기까지(ms). 콘솔을 거치지 않으므로 코어가 바쁜 만큼만 는다.
fn pongs(c: &mut Client, n: usize) -> Vec<f64> {
    let mut out: Vec<f64> = (0..n)
        .map(|i| {
            let at = Instant::now();
            c.send(&json!({"t": "ping", "ts": i}));
            c.until(|m| m["t"] == "pong" && m["ts"] == i);
            let ms = at.elapsed().as_secs_f64() * 1000.0;
            std::thread::sleep(Duration::from_millis(2));
            ms
        })
        .collect();
    out.sort_by(f64::total_cmp);
    out
}

/// 폭주가 이 서버로 올 때의 가장 빠른 라운드가 딴 서버로 갈 때의 가장 느린 라운드의 [`FLOOD_TIMES`] 배
/// 보다도 이만큼 넘게 늦으면 이 서버가 원격 프레임에 묶인 것이다(ms).
const FLOOD_SLACK: f64 = 1.0;

/// 바쁜 상자는 폭주를 받는 프로세스의 스레드를 통째로 뒤로 미룬다. 묶이지 않은 서버도 그만큼은 늦고,
/// 그 폭은 상자가 바쁜 만큼 커지므로 몇 ms 가 아니라 몇 배로 잰다. 부하가 12~130 인 상자에서 묶이지
/// 않은 서버는 이 문턱의 0.6 배를 안 넘었고 묶인 서버는 1.4 배를 넘었다.
const FLOOD_TIMES: f64 = 2.0;

/// 원격 탭을 보는 클라가 하나 붙은 서버. 그 상류는 시험이다.
struct Watched {
    server: Server,
    /// 보는 클라가 받은 프레임 수.
    frames: Arc<AtomicUsize>,
}

impl Watched {
    /// 서버와, 시험이 쥔 그 상류.
    fn start(name: &str) -> (Self, TcpStream) {
        let server = Server::start(name);
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        server.host("evil", &format!("tcp {} tok", door.local_addr().unwrap()));
        let mut c = server.attach();
        c.cmd("remote_attach", json!({"host": "evil"}));
        let mut up = accept(&door, &server);
        up.write_all(&frame(&merged(1))).unwrap();
        c.notice("rnotice.attach_merged");
        c.cmd("select_window", json!({"index": 1}));
        let frames = Arc::<AtomicUsize>::default();
        let n = frames.clone();
        std::thread::spawn(move || {
            let mut head = [0; 4];
            let mut body = Vec::new();
            while c.io.read_exact(&mut head).is_ok() {
                body.resize(u32::from_be_bytes(head) as usize, 0);
                if c.io.read_exact(&mut body).is_err() {
                    return;
                }
                n.fetch_add(1, Relaxed);
            }
        });
        (Self { server, frames }, up)
    }

    fn seen(&self) -> usize {
        self.frames.load(Relaxed)
    }
}

/// 폭주가 쉰다 · 끝났다. 그 밖의 값은 쏟을 상류의 번호다.
const REST: usize = 2;
const END: usize = 3;

/// 폭주를 `to` 로 돌린다. 앞서 받던 쪽이 밀린 것을 다 받고 새 쪽이 받기 시작한 뒤에 돌아온다 — 통로에
/// 남은 프레임이 다음 측정에 섞이지 않는다.
fn turn(aim: &AtomicUsize, to: usize, sides: &[Watched; 2]) {
    aim.store(to, Relaxed);
    let (from, end) = (sides[to].seen(), Instant::now() + LIMIT);
    let (mut other, mut still) = (sides[1 - to].seen(), 0);
    while still < 2 || sides[to].seen() < from + 3 {
        assert!(Instant::now() < end, "폭주가 안 돌아선다");
        std::thread::sleep(Duration::from_millis(100));
        let now = sides[1 - to].seen();
        still = if now == other { still + 1 } else { 0 };
        other = now;
    }
}

/// 원격 화면이 쏟아져도 로컬 타이핑이 늦어지지 않는다 — 원격 프레임이 코어의 줄에 서지 않는다.
///
/// 폭주는 어디로 가든 CPU 를 쓴다. 바쁜 상자에서는 그것만으로 로컬 화면이 몇 ms 늦어, «폭주가 없을 때»
/// 와 견주면 묶이지 않은 서버도 떨어진다. 그래서 같은 폭주가 딴 서버로 갈 때와 견주고, 그 라운드들이
/// 흩어진 폭을 상자의 요동으로 친다 — 이 서버로 올 때의 가장 빠른 라운드조차 딴 서버로 갈 때의 가장
/// 느린 라운드보다 훨씬 늦어야 묶인 것이다.
///
/// 묶인 코어는 프레임을 넘기는 동안에만 늦다. 그 동안이 전체의 절반을 넘으면(릴리스) p50 이 가장
/// 또렷하고, 1/4 까지 줄어들면(디버그 — 읽는 스레드가 다음 프레임을 푸는 동안 코어는 논다) p90 에만
/// 보인다. 둘을 다 보고 하나라도 갈리면 묶인 것이다.
#[test]
fn a_flood_from_upstream_does_not_slow_local_typing() {
    // 재는 서버와 대조군. 둘 다 원격을 보는 클라가 있고, 폭주는 한 번에 한쪽으로만 간다.
    let (near, up) = Watched::start("flood");
    let (decoy, far) = Watched::start("decoy");
    let mut local = near.server.attach();
    let (line, want) = sum(100);
    local.type_line(&line);
    local.until_text(&want);

    // 묶인 코어는 프레임 하나를 넘기는 동안만 늦는다. 릴리스 서버는 50×200 화면을 1 ms 남짓에 넘겨
    // 그 차이가 요동에 묻히므로 프레임을 키운다.
    let row: Vec<Value> = (0..300).map(|i| json!(["x", {"fg": i}])).collect();
    let rows: Vec<Value> = (0..100).map(|_| json!(row)).collect();
    let big = frame(&json!({"t": "screen", "pane": 1, "rows": rows}));
    let aim = Arc::new(AtomicUsize::new(REST));
    let (a, mut ups) = (aim.clone(), [up, far]);
    let flood = std::thread::spawn(move || {
        loop {
            match a.load(Relaxed) {
                REST => std::thread::sleep(Duration::from_millis(5)),
                END => return,
                to => {
                    if ups[to].write_all(&big).is_err() {
                        return;
                    }
                }
            }
        }
    });

    let sides = [near, decoy];
    let p = |v: &[f64], q: f64| v[((v.len() - 1) as f64 * q) as usize];
    // [폭주가 간 곳][에코 · 코어][p50 · p90] 의 라운드별 값.
    let mut seen: [[[Vec<f64>; 2]; 2]; 2] = Default::default();
    for round in 0..5 {
        // 차례가 한쪽에 유리하지 않게 번갈아 먼저 잰다.
        for to in [round % 2, 1 - round % 2] {
            turn(&aim, to, &sides);
            let (at, before) = (Instant::now(), sides[to].seen());
            let got = [echoes(&mut local, 40), pongs(&mut local, 200)];
            let rate = (sides[to].seen() - before) as f64 / at.elapsed().as_secs_f64();
            let [echo, pong] = &got;
            println!(
                "폭주 → {}: 에코 p50/p90 {:.2}/{:.2} ms · 코어 {:.2}/{:.2} ms · 보는 클라 {rate:.0} 프레임/초",
                ["이 서버", "딴 서버"][to],
                p(echo, 0.5),
                p(echo, 0.9),
                p(pong, 0.5),
                p(pong, 0.9)
            );
            // 재는 동안 폭주가 흐르고 있었어야 잰 것이다. 얼마나 빠른지는 상자가 정한다.
            assert!(sides[to].seen() >= before + 3, "보는 클라가 굶었다: 초당 {rate:.1} 프레임");
            for (i, v) in got.iter().enumerate() {
                for (j, q) in [0.5, 0.9].into_iter().enumerate() {
                    seen[to][i][j].push(p(v, q));
                }
            }
        }
    }
    aim.store(END, Relaxed);
    // 분위마다 (이 서버로 올 때의 가장 빠른 라운드, 딴 서버로 갈 때의 가장 느린 라운드).
    let edges = |i: usize| {
        [0, 1].map(|j| {
            let here = seen[0][i][j].iter().copied().fold(f64::INFINITY, f64::min);
            let there = seen[1][i][j].iter().copied().fold(0.0, f64::max);
            (here, there)
        })
    };
    let tied = |i| edges(i).iter().any(|(here, there)| *here > there * FLOOD_TIMES + FLOOD_SLACK);
    let say = |i| {
        let [(a, b), (c, d)] = edges(i);
        format!("p50 {a:.2} / {b:.2} · p90 {c:.2} / {d:.2} ms")
    };
    println!("가장 빠른 이 서버 라운드 / 가장 느린 딴 서버 라운드: 에코 {} · 코어 {}", say(0), say(1));
    assert!(!tied(1), "코어가 원격 프레임에 묶인다: {}", say(1));
    // 시스템 conhost 의 에코는 그 자체가 15ms 단위로 흔들려 잴 것이 못 된다.
    if cfg!(windows) && conpty_dir().is_none() {
        println!("SKIP 에코는 PYTMUX_TEST_CONPTY_DIR 로 번들 폴더를 줄 때만 본다");
    } else {
        assert!(!tied(0), "로컬 에코가 늦어진다: {}", say(0));
    }
    let [near, decoy] = sides;
    near.server.stop();
    decoy.server.stop();
    let _ = flood.join();
}

#[test]
fn ssh_inside_a_pane_is_promoted_to_a_remote_tab_once() {
    if cfg!(windows) && conpty_dir().is_none() {
        println!("SKIP 시스템 conhost 는 승격 신호(DCS)를 삼킨다 — PYTMUX_TEST_CONPTY_DIR 로 번들 폴더를 준다");
        return;
    }
    let (near, far) = (Server::start("pnear"), Server::start("pfar"));
    near.route("box", &far);
    let mut c = near.attach();
    // 가짜 ssh 가 원격 pytmux 처럼 승격을 청한다. Windows 는 자식 ssh 의 명령줄에서, 나머지는 래퍼의
    // 기록에서 목적지를 얻는다. 옵션 없이 친다 — 래퍼가 프로그램 이름을 안 실으면 목적지가 프로그램
    // 이름으로 읽혀 사라지고 승격이 안 된다(pytmux-1045).
    c.type_line("ssh box");
    let n = c.notice("rnotice.attach_merged_nest");
    assert!(n["text"].as_str().unwrap().contains("box"), "{n}");
    c.until(|m| m["t"] == "status" && remote_tabs(m).iter().any(|w| w["active"] == true));
    let (line, want) = sum(6600);
    c.type_line(&line);
    c.until_text(&want);
    let mut up = far.attach();
    if !up.seen.iter().any(|m| screen(m) && m["rows"].to_string().contains(&want)) {
        up.until_text(&want);
    }
    // 꺼 두면 청해도 붙지 않는다.
    c.cmd("remote_detach", json!({}));
    c.until_remote_tabs(0);
    c.cmd("set_nest_auto_attach", json!({"value": false}));
    std::thread::sleep(Duration::from_secs(9));
    c.type_line("ssh box");
    c.until_text("asked");
    std::thread::sleep(Duration::from_secs(3));
    let from = c.seen.len();
    c.send(&json!({"t": "ping", "ts": 1}));
    c.until(|m| m["t"] == "pong");
    let status = c.seen[from..].iter().filter(|m| m["t"] == "status" && m["windows"].is_array());
    assert!(status.clone().all(|m| remote_tabs(m).is_empty()));
    assert!(!c.seen[from..].iter().any(|m| m["t"] == "notice"));
    near.stop();
    far.stop();
}

//! 기능과 코어의 이음새: 오버레이·입력기 배지·교정·그림·첫 프레임. 진짜 이진을 격리된 홈에서 띄운다.
//!
//! 정본 서버와 같은 조작을 나란히 놓은 대조는 사람이 돌리는 스크립트로 했고, 여기는 그때 확인한 값을 못박는다.

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{Value, json};
use server::features::issue::focus::ACTION;
#[cfg(windows)]
use server::features::issue::focus::{FIELD, Target};
use server::features::issue::key::Key;
use server::ipc::StateEnv;

const LIMIT: Duration = Duration::from_secs(60);

trait Wire: Read + Write + Send {}
impl<T: Read + Write + Send> Wire for T {}

struct Server {
    child: Child,
    home: PathBuf,
}

impl Server {
    fn start(name: &str) -> Self {
        Self::start_with(name, |_| Vec::new())
    }

    /// `env` 은 홈을 받아 더 세울 환경을 준다.
    fn start_with(name: &str, env: impl FnOnce(&Path) -> Vec<(&'static str, PathBuf)>) -> Self {
        // Unix 소켓 경로는 104바이트까지라 짧게 짓는다.
        let home = std::env::temp_dir().join(format!("pfeat-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        std::fs::create_dir_all(&home).unwrap();
        let config = home.join("config");
        std::fs::write(&config, "").unwrap();
        let extra = env(&home);
        let child = Command::new(env!("CARGO_BIN_EXE_pytmux-server"))
            .arg("server")
            .env("PYTMUX_HOME", &home)
            .env("PYTMUX_CONFIG", &config)
            .env("PYTMUX_CLAUDE_USAGE_API", "0")
            .env("PYTMUX_PTY_HOST", "0")
            .env("CLAUDE_CONFIG_DIR", home.join("claude"))
            .env("LOCALAPPDATA", home.join("local"))
            .env_remove("PYTMUX")
            .envs(extra)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let s = Self { child, home };
        let end = Instant::now() + LIMIT;
        while s.dial().is_none() || !s.state("default.token").exists() {
            assert!(Instant::now() < end, "서버가 안 떴다: {}", s.log());
            std::thread::sleep(Duration::from_millis(20));
        }
        s
    }

    fn state(&self, name: &str) -> PathBuf {
        // Unix 는 소켓 경로 자체가 상태 파일들의 앞부분이다(`default.sock.token`).
        let unix = cfg!(unix) && name != "default.sock";
        let name = if unix { name.replacen("default", "default.sock", 1) } else { name.into() };
        self.home.join("state").join(name)
    }

    #[cfg(windows)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let text = std::fs::read_to_string(self.state("default.port")).ok()?;
        let port: u16 = text
            .trim()
            .rsplit(|c: char| !c.is_ascii_digit())
            .next()?
            .parse()
            .ok()?;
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

    fn open(&self, mut first: Value) -> Client {
        let token = std::fs::read_to_string(self.state("default.token")).unwrap();
        first["token"] = token.trim().into();
        let mut c = Client {
            io: self.dial().unwrap(),
            seen: Vec::new(),
        };
        c.send(&first);
        c
    }

    fn attach(&self, caps: &[&str]) -> (Client, i64) {
        let mut c =
            self.open(json!({"t": "hello", "proto": 1, "cols": 80, "rows": 24, "caps": caps}));
        c.until(|m| m["t"] == "status");
        let pane = c.seen.iter().find(|m| m["t"] == "layout").unwrap()["panes"][0]["id"]
            .as_i64()
            .unwrap();
        (c, pane)
    }

    /// 한 번 묻고 한 번 답받는 연결.
    fn once(&self, first: Value) -> Value {
        self.open(first).recv()
    }

    fn token(&self) -> String {
        std::fs::read_to_string(self.state("default.token"))
            .unwrap()
            .trim()
            .into()
    }

    fn log(&self) -> String {
        std::fs::read_to_string(self.state("default.error.log")).unwrap_or_default()
    }

    /// 서버를 내리고 끝날 때까지 기다린다.
    fn stop(mut self) {
        let mut c = self.open(json!({"t": "control", "line": "kill-server"}));
        assert_eq!(c.until(|m| m["t"] == "ok")["result"], "ok");
        let end = Instant::now() + LIMIT;
        let code = loop {
            if let Some(s) = self.child.try_wait().unwrap() {
                break s;
            }
            assert!(Instant::now() < end, "서버가 안 내려간다");
            std::thread::sleep(Duration::from_millis(20));
        };
        assert!(code.success(), "{code}: {}", self.log());
        let left = |n: &str| self.state(n).exists();
        assert!(!left("default.port") && !left("default.sock") && !left("default.token"));
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        // 시험이 넘어져도 남기지 않는다. 핸들로 끝내므로 번호가 재사용된 남의 것을 안 건드린다.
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

struct Client {
    io: Box<dyn Wire>,
    seen: Vec<Value>,
}

impl Client {
    fn send(&mut self, v: &Value) {
        let body = serde_json::to_vec(v).unwrap();
        self.io
            .write_all(&(body.len() as u32).to_be_bytes())
            .unwrap();
        self.io.write_all(&body).unwrap();
    }

    fn cmd(&mut self, action: &str, mut args: Value) {
        args["t"] = "cmd".into();
        args["action"] = action.into();
        self.send(&args);
    }

    fn type_text(&mut self, text: &str) {
        let data = base64::engine::general_purpose::STANDARD.encode(text);
        self.send(&json!({"t": "input", "data": data}));
    }

    fn type_line(&mut self, text: &str) {
        self.type_text(&format!("{text}\r"));
    }

    fn recv(&mut self) -> Value {
        let mut head = [0; 4];
        self.io
            .read_exact(&mut head)
            .expect("프레임을 기다리다 끊겼다");
        let mut body = vec![0; u32::from_be_bytes(head) as usize];
        self.io.read_exact(&mut body).unwrap();
        let v: Value = serde_json::from_slice(&body).unwrap();
        self.seen.push(v.clone());
        v
    }

    /// 조건에 맞는 프레임이 올 때까지 읽는다.
    fn until(&mut self, hit: impl Fn(&Value) -> bool) -> Value {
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
    fn until_text(&mut self, pane: i64, want: &str) {
        self.until(|m| {
            let screen = m["t"] == "screen" || m["t"] == "screen-delta";
            screen && m["pane"] == pane && m["rows"].to_string().contains(want)
        });
    }
}

fn cells(m: &Value) -> bool {
    m["t"] == "plugin_cells"
}

#[test]
fn overlays_and_the_input_badge_share_one_frame() {
    let s = Server::start("cells");
    let (mut c, pane) = s.attach(&["plugin_surface"]);
    let status = c.seen.iter().find(|m| m["t"] == "status").unwrap();
    assert!(
        status["plugin_surface"]["commands"]
            .as_array()
            .is_some_and(|a| a.len() > 10)
    );
    assert!(status.get("plugin_badges").is_none());
    // 광고하지 않은 클라는 표면을 안 받는다.
    let (d, _) = s.attach(&[]);
    assert!(d.seen.iter().all(|m| m.get("plugin_surface").is_none()));

    c.cmd("client_fact", json!({"name": "ime", "value": "한"}));
    let badge = c.until(cells);
    assert_eq!(badge["runs"].as_array().unwrap().len(), 1);
    assert_eq!(
        (&badge["runs"][0]["text"], &badge["runs"][0]["theme"]["b"]),
        (&json!("[한]"), &json!("success"))
    );
    assert_eq!(badge["runs"][0]["x"], 75);

    c.cmd(
        "plugin_overlay",
        json!({"name": "clock", "pane": pane, "on": true}),
    );
    let both = c.until(|m| cells(m) && m["dim"] == json!([pane]));
    let runs = both["runs"].as_array().unwrap();
    assert!(runs.len() > 10 && runs.last().unwrap()["text"] == "[한]");
    c.cmd(
        "plugin_overlay",
        json!({"name": "clock", "pane": pane, "on": false}),
    );
    c.until(|m| cells(m) && m["runs"].as_array().is_some_and(|r| r.len() == 1));
    c.cmd("client_fact", json!({"name": "ime", "value": ""}));
    c.until(|m| cells(m) && m["runs"] == json!([]));
    s.stop();
}

#[test]
fn a_correction_goes_out_once_and_later_keys_wait_behind_it() {
    let s = Server::start_with("fix", |_| {
        let sh = [("SHELL", "/bin/sh".into()), ("PS1", "ready$ ".into())];
        if cfg!(unix) { sh.into() } else { Vec::new() }
    });
    let (mut c, pane) = s.attach(&[]);
    let ready = |m: &Value| m["rows"].to_string().contains("ready$");
    if cfg!(unix) && !c.seen.iter().any(ready) {
        // 셸이 뜨기 전에 친 글은 커널이 에코하고, 셸이 뜨며 화면을 다시 그린다. 첫 화면에 이미
        // 있었으면 다시 오지 않는다.
        c.until_text(pane, "ready$");
    }
    c.type_text("echo abc");
    c.until_text(pane, "echo abc");
    c.cmd(
        "ime-fix",
        json!({"pane": pane, "expect": "abc", "replace": "xyz", "then": "1"}),
    );
    assert_eq!(
        c.until(|m| m["t"] == "ime_fix"),
        json!({"t": "ime_fix", "ok": true, "why": "ok", "pane": pane})
    );
    // 끝내 안 나타날 글을 기다리는 동안 친 키는 `fallback` 뒤에 선다.
    c.cmd(
        "ime-fix",
        json!({"pane": pane, "expect": "none", "fallback": "2", "wait_ms": 400}),
    );
    c.type_text("3");
    assert_eq!(c.until(|m| m["t"] == "ime_fix")["why"], "echo");
    c.until_text(pane, "echo xyz123");
    s.stop();
}

/// 가로 2, 세로 1 점인 kitty 그림.
const PICTURE: &str = "\x1b_Ga=T,i=5,f=24,s=2,v=1,c=4,r=2;AQIDBAUG\x1b\\";

#[test]
fn a_picture_is_placed_and_its_bytes_come_on_request() {
    if cfg!(windows) && std::env::var_os("PYTMUX_CONPTY_DIR").is_none() {
        // 시스템 conhost 는 APC 를 삼킨다. OpenConsole 의 자리를 주면 잰다.
        return eprintln!("건너뜀: PYTMUX_CONPTY_DIR 이 없다");
    }
    let s = Server::start("img");
    let file = s.home.join("picture");
    std::fs::write(&file, PICTURE).unwrap();
    let (mut c, pane) = s.attach(&["img"]);
    let (mut plain, _) = s.attach(&[]);
    let show = if cfg!(windows) { "type" } else { "cat" };
    c.type_line(&format!("{show} \"{}\"", file.display()));
    let put = c.until(|m| m["t"] == "img-put");
    assert_eq!(
        (&put["pane"], &put["w"], &put["h"], &put["size"]),
        (&json!(pane), &json!(2), &json!(1), &json!(6))
    );
    let place = c.until(|m| m["t"] == "img-place");
    assert_eq!(place["placements"][0]["hash"], put["hash"]);
    c.send(&json!({"t": "img-get", "hash": put["hash"], "_req_token": 9}));
    let data = c.until(|m| m["t"] == "img-data");
    assert_eq!(
        (&data["data"], &data["total"], &data["_req_token"]),
        (&json!("AQIDBAUG"), &json!(6), &json!(9))
    );
    // 새 배치를 받으면 자리를 다시 받지만 바이트 예고는 한 번뿐이다.
    c.cmd("split", json!({"orient": "lr"}));
    c.until(|m| m["t"] == "img-place" && m["pane"] == pane);
    assert_eq!(c.seen.iter().filter(|m| m["t"] == "img-put").count(), 1);
    plain.send(&json!({"t": "img-get", "hash": put["hash"]}));
    plain.send(&json!({"t": "ping", "ts": 1}));
    plain.until(|m| m["t"] == "pong");
    assert!(
        plain
            .seen
            .iter()
            .all(|m| !m["t"].as_str().unwrap().starts_with("img"))
    );
    s.stop();
}

#[test]
fn stats_carry_measured_phases() {
    let s = Server::start("perf");
    let (mut c, pane) = s.attach(&[]);
    c.type_text("abc");
    c.until_text(pane, "abc");
    c.cmd("debug_stats", json!({}));
    let perf = c.until(|m| m["t"] == "debug_stats")["stats"]["perf"].clone();
    for p in ["feed", "render", "serialize", "write"] {
        assert!(perf["phases"][p]["n"].as_u64().unwrap() > 0, "{p}: {perf}");
    }
    assert!(perf["read_bytes"].as_u64().unwrap() > 0);
    s.stop();
}

/// 패널 셸이 물려받은 이슈 신원.
fn pane_ref(c: &mut Client, pane: i64) -> String {
    let (line, open) = if cfg!(windows) {
        ("echo ref=%PYTMUX_PANE_REF%=", "ref=")
    } else {
        ("echo ref=$PYTMUX_PANE_REF=", "ref=")
    };
    c.type_line(line);
    let hex = |s: &str| s.len() == 16 && s.bytes().all(|b| b.is_ascii_hexdigit());
    let find = |m: &Value| {
        let text = m["rows"].to_string();
        let found = text
            .split(open)
            .filter_map(|t| t.split_once('='))
            .find(|t| hex(t.0));
        found.map(|t| t.0.to_owned())
    };
    let m = c.until(|m| m["pane"] == pane && find(m).is_some());
    find(&m).unwrap()
}

fn key_of(s: &Server) -> Key {
    let env = StateEnv {
        windows: cfg!(windows),
        pytmux_home: Some(s.home.clone()),
        ..StateEnv::default()
    };
    Key::load(&env).unwrap()
}

#[test]
fn a_pane_proves_who_it_is_with_the_install_key() {
    let s = Server::start("who");
    let (mut c, pane) = s.attach(&["native_overlay"]);
    assert!(
        c.seen
            .iter()
            .any(|m| m["t"] == "status" && m[ACTION] == true)
    );
    let key = key_of(&s);
    let ask = |t: &str, r: &str, extra: Value| {
        let mut m = json!({"t": t, "pane_ref": r, "local_proof": key.local_proof(&s.token(), r)});
        m.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        s.once(m)
    };
    let first = pane_ref(&mut c, pane);
    let context = ask("issue-pane-context", &first, json!({}))["context"].clone();
    assert_eq!(
        (&context["device_id"], &context["pane_ref"]),
        (&json!(key.device_id()), &json!(first))
    );
    assert!(
        context["wid"].is_i64()
            && context["session_ref"].is_string()
            && context["tab_name"].is_string()
    );
    let forged = json!({"t": "issue-pane-context", "pane_ref": first, "local_proof": "0"});
    assert_eq!(
        s.once(forged),
        json!({"t": "issue-pane-context", "context": null})
    );
    let out = ask(
        "issue-tab-lifecycle",
        &first,
        json!({"operation": "claim", "caller_pid": std::process::id()}),
    );
    assert_eq!(
        out["result"],
        json!({"act": "skipped", "code": "no_generation"})
    );
    assert_eq!(
        ask("claude-exact-edit", &first, json!({"op": "claim"})),
        json!({"t": "claude-exact-edit", "job": null})
    );

    // 새 셸은 새 키를 받고 옛 키는 아무도 아니다.
    c.cmd("respawn_pane", json!({}));
    let second = pane_ref(&mut c, pane);
    assert_ne!(first, second);
    assert_eq!(
        ask("issue-pane-context", &first, json!({}))["context"],
        Value::Null
    );
    assert_eq!(
        ask("issue-pane-context", &second, json!({}))["context"]["pane_ref"],
        second
    );
    s.stop();
}

/// 등록부터 「창으로 가기」까지. 트래커 도우미는 늘 등록해 주는 흉내로 바꾼다 — 바깥에 안 나간다.
#[cfg(windows)]
#[test]
fn a_registered_run_brings_its_tab_forward() {
    const HELPER: &str = r#"let s = "";
process.stdin.on("data", d => s += d).on("end", () => {
  const q = JSON.parse(s);
  const at = new Date(Date.now() + 90000).toISOString();
  const registration = { registrationId: "r1", gid: q.args.gid, expiresAt: at };
  console.log(JSON.stringify(q.operation === "register" ? { act: "registered", registration } : { act: "released" }));
});
"#;
    if Command::new("node")
        .arg("--version")
        .stdout(Stdio::null())
        .status()
        .is_err()
    {
        return eprintln!("건너뜀: node 가 없다");
    }
    let s = Server::start_with("focus", |home| {
        let lib = home.join("tree/pytmux/pytmuxlib");
        let helper = home.join("tree/issue/src");
        std::fs::create_dir_all(&lib).unwrap();
        std::fs::create_dir_all(&helper).unwrap();
        std::fs::write(helper.join("issuebadgeclaim.mjs"), HELPER).unwrap();
        vec![(server::features::blocks::launch::ENV_LIB_DIR, lib)]
    });
    let fake = s.home.join("claude.exe");
    std::fs::copy(std::env::var("ComSpec").unwrap(), &fake).unwrap();
    let (mut c, pane) = s.attach(&["native_overlay"]);
    let key = key_of(&s);
    let me = pane_ref(&mut c, pane);
    c.type_line(&format!("\"{}\"", fake.display()));
    let before = Instant::now();
    let pid = loop {
        let t = pty::proc::ProcessTable::snapshot().unwrap();
        let server = |mut p: u32| {
            (0..8).any(|_| {
                p = t.parent(p).unwrap_or(0);
                p == s.child.id()
            })
        };
        let is = |p: &u32| t.name(*p) == Some("claude.exe") && server(*p);
        if let Some(p) = (0..400_000).step_by(4).find(is) {
            break p;
        }
        assert!(before.elapsed() < LIMIT, "가짜 claude 가 안 떴다");
        std::thread::sleep(Duration::from_millis(50));
    };
    let life = |op: &str| {
        s.once(json!({
            "t": "issue-tab-lifecycle", "pane_ref": me, "local_proof": key.local_proof(&s.token(), &me),
            "operation": op, "caller_pid": pid, "gid": "p/p-1", "deviceAlias": "d", "mcpToken": "t",
        }))["result"].clone()
    };
    // 바쁜 상자에서는 node 하나 뜨는 데 몇 초가 걸려 첫 답이 «아직» 일 수 있다.
    let settle = |op: &str, want: &str| loop {
        let got = life(op);
        if got["act"] == want {
            break got;
        }
        assert!(
            got["act"] == "pending" && before.elapsed() < LIMIT,
            "{op}: {got} {}",
            s.log()
        );
        std::thread::sleep(Duration::from_millis(100));
    };
    assert_eq!(
        settle("claim", "registered")["registration"]["registrationId"],
        "r1"
    );

    let context = s.once(json!({
        "t": "issue-pane-context", "pane_ref": me, "local_proof": key.local_proof(&s.token(), &me),
    }))["context"]
        .clone();
    let target = json!({
        "gid": "p/p-1", "registrationId": "r1", "deviceId": key.device_id(),
        "serverLifetimeId": context["server_lifetime_id"], "sessionRef": context["session_ref"],
        "generation": server::features::issue::who::generation(pid), "paneRef": me, "wid": context["wid"],
    });
    let proof = Target::parse(&target).unwrap().proof(&key, &s.token());
    let request = json!({"t": "issue-focus", "target": target, "local_proof": proof});
    assert_eq!(s.once(request.clone())["result"], "no_gui");

    let answer =
        |c: &mut Client, args: Value| c.cmd("plugin_cmd", json!({"name": ACTION, "args": args}));
    answer(&mut c, json!(["register"]));
    c.cmd("new_window", json!({}));
    c.until(|m| m["t"] == "layout" && m["panes"][0]["id"] != pane);
    let mut asking = s.open(request.clone());
    let offer = c.until(|m| m[FIELD]["phase"] == "offer")[FIELD].clone();
    assert_eq!(s.once(request.clone())["result"], "busy");
    answer(&mut c, json!([offer["id"], "ready"]));
    let shown = c.until(|m| m["t"] == "layout");
    assert_eq!(shown["panes"][0]["id"], pane);
    let go = c.until(|m| m[FIELD]["phase"] == "activate")[FIELD].clone();
    assert_eq!(
        (&go["id"], &go["pane"], &go["wid"]),
        (&offer["id"], &json!(pane), &context["wid"])
    );
    answer(&mut c, json!([offer["id"], "focused"]));
    assert_eq!(
        asking.recv(),
        json!({"t": "issue-focus", "result": "focused"})
    );

    // 창이 답 없이 끊기면 그 사실을 말한다.
    let mut asking = s.open(request.clone());
    c.until(|m| m[FIELD]["phase"] == "offer");
    drop(c);
    assert_eq!(asking.recv()["result"], "no_gui");
    // 놓는 부름도 node 를 띄운다. 답이 늦어도 등록은 이미 없다.
    assert!(matches!(
        life("release")["act"].as_str(),
        Some("released" | "pending")
    ));
    assert_eq!(s.once(request)["result"], "ended");
    assert!(!s.log().contains("mcpToken"));
    s.stop();
}

// ── 기능 화면을 여는 프레임과 그 안에서 누른 것 ──────────────────────────
//
// 정본 서버에 같은 프레임을 보내 받은 답과 같은지 본 값이다(상태가 있는 것은 클라가 사실 하나를 알린 뒤에).

const SCREEN_CAPS: [&str; 4] = ["plugin_surface", "plugin_screen", "plugin_badges", "plugin_action"];

fn no_screen(name: &str) -> Value {
    json!({
        "t": "notice", "sev": "warn", "key": "msg.plugin_screen_missing", "kw": {"name": name},
        "text": format!("{name}: 이 기능은 화면 스펙을 제공하지 않습니다"),
    })
}

/// 기능 화면에 대한 답(알림 · 화면 · 닫기).
fn answered(m: &Value) -> bool {
    matches!(m["t"].as_str(), Some("notice" | "plugin_screen" | "plugin_screen_close"))
}

#[test]
fn a_plugin_open_frame_runs_a_command_or_opens_a_screen_or_says_no() {
    let s = Server::start("popen");
    let (mut c, pane) = s.attach(&SCREEN_CAPS);
    // 셸이 뜨며 바뀌는 것들이 지나간 뒤에 센다.
    c.type_line("echo zq-up");
    c.until_text(pane, "zq-up");
    // 그 값은 전체를 보낼 때의 상태줄에만 실린다.
    let whole = |m: &&Value| m["t"] == "status" && !m["ime_show"].is_null();
    assert_eq!(c.seen.iter().rev().find(whole).unwrap()["ime_show"], true);
    let open = |c: &mut Client, name: &str, args: Value| c.cmd("plugin_open", json!({"name": name, "args": args}));

    // 받는 기능이 없는 이름과 은퇴한 이름은 그 클라에 말해 준다.
    open(&mut c, "no-such-screen", json!(["a", "", "b"]));
    assert_eq!(c.until(answered), no_screen("no-such-screen"));
    c.cmd("plugin_open", json!({}));
    assert_eq!(c.until(answered), no_screen(""));
    open(&mut c, "capture-output", json!([]));
    assert_eq!(c.until(answered), json!({
        "t": "notice", "sev": "info", "key": "ccmsg.retired_rec", "kw": {},
        "text": "출력 캡처(REC)와 replay 는 은퇴했습니다. 패널 출력을 파일로 기록하지 않습니다.",
    }));
    // 은퇴한 파일 관리자(pytmux-1057)도 화면을 찾지 않고 안내로 답한다 — 별칭 `m` 도 같다.
    for name in ["mdir", "m"] {
        open(&mut c, name, json!([]));
        assert_eq!(c.until(answered), json!({
            "t": "notice", "sev": "info", "key": "ccmsg.retired_mdir", "kw": {},
            "text": "파일 관리자(mdir)는 은퇴했습니다. 디렉터리 트리는 ncd 로 엽니다.",
        }));
    }

    // 상태를 바꾸는 명령의 이름이면 화면을 찾지 않고 그 명령을 한다. 바뀐 것을 모두에게 알리고, 보낸
    // 클라에는 전체를 한 번 더 보낸다.
    for (word, want) in [("off", false), ("on", true)] {
        let mark = c.seen.len();
        open(&mut c, "ime-indicator", json!(["", word]));
        for _ in 0..2 {
            c.until(|m| m["t"] == "status" && m["ime_show"] == want);
        }
        let got: Vec<&str> = c.seen[mark..].iter().filter_map(|m| m["t"].as_str()).collect();
        let layouts = got.iter().filter(|t| **t == "layout").count();
        assert!(layouts >= 2 && !got.contains(&"notice"), "{got:?}");
    }

    // 화면의 이름이면 그 화면을 준다.
    open(&mut c, "ncd", json!([]));
    let tree = c.until(answered);
    assert_eq!((&tree["t"], &tree["id"], &tree["kind"]), (&json!("plugin_screen"), &json!("ncd"), &json!("list")));
    let keys = json!({"enter": "into", "right": "expand", "left": "collapse", "shift-enter": "newpane", "ctrl-o": "newpane"});
    assert_eq!(tree["keys"], keys);
    let here = &tree["rows"][tree["selected"].as_u64().unwrap() as usize];
    assert_eq!((&here["tag"], &here["key"]), (&json!("cwd"), &tree["i18n"]["title"]["args"]["path"]), "{here}");
    assert!(!s.log().contains("Traceback"), "{}", s.log());
    s.stop();
}

#[test]
fn a_plugin_action_frame_reaches_the_screen_it_names() {
    let s = Server::start("pact");
    let (mut c, pane) = s.attach(&SCREEN_CAPS);
    let into = s.home.join("into");
    std::fs::create_dir(&into).unwrap();
    std::fs::write(into.join("zq-here.txt"), "").unwrap();
    let act = |c: &mut Client, id: &str, action: &str, row: usize, input: &Value| {
        c.cmd("plugin_action", json!({"id": id, "do": action, "row": row, "input": input}));
    };
    // 셸이 떠야 그 자리를 안다. 그 전에는 뿌리를 보인다.
    c.type_line("echo zq-up");
    c.until_text(pane, "zq-up");
    c.cmd("client_fact", json!({"name": "ime", "value": "ko"}));
    c.cmd("plugin_open", json!({"name": "ncd", "args": []}));
    let tree = c.until(answered);
    let at = tree["selected"].as_u64().unwrap() as usize;
    let row = |spec: &Value, i: usize| spec["rows"][i].clone();
    let (here, depth) = (row(&tree, at)["key"].clone(), row(&tree, at)["depth"].as_u64().unwrap());
    assert_eq!((&tree["id"], &row(&tree, at)["expand"]), (&json!("ncd"), &json!("open")), "{}", row(&tree, at));
    assert!(depth > 0, "시험이 뿌리에서 돈다: {here}");

    // 편 줄을 접으면 그 아래가 사라지고 커서는 그 줄에 남는다. 접힌 줄에서 또 접으면 부모로 올라간다.
    act(&mut c, "ncd", "collapse", at, &here);
    let shut = c.until(answered);
    let under = tree["rows"].as_array().unwrap()[at + 1..].iter().take_while(|r| r["depth"].as_u64() > Some(depth)).count();
    assert_eq!((&shut["selected"], &row(&shut, at)["expand"]), (&json!(at), &json!("shut")));
    assert_eq!(shut["rows"].as_array().unwrap().len() + under, tree["rows"].as_array().unwrap().len());
    assert!(under > 0, "시험이 접을 것이 없다");
    act(&mut c, "ncd", "collapse", at, &here);
    let up = c.until(answered);
    let parent = up["selected"].as_u64().unwrap() as usize;
    assert_eq!((&up["rows"], row(&up, parent)["depth"].as_u64()), (&shut["rows"], Some(depth - 1)));
    assert!(parent < at && row(&up, parent)["expand"] == "open", "{}", row(&up, parent));
    act(&mut c, "ncd", "expand", at, &here);
    let again = c.until(answered);
    assert_eq!((&again["rows"], &again["selected"]), (&tree["rows"], &json!(at)));

    // 그 화면이 모르는 동작과 없는 화면은 말해 준다. 닫기 확인 판의 답은 물은 적이 없으면 아무 일도 없다.
    act(&mut c, "ncd", "nope", 0, &here);
    assert_eq!(c.until(answered), no_screen("ncd"));
    c.cmd("plugin_action", json!({"id": "close-busy", "do": "apply"}));
    act(&mut c, "no-such", "x", 1, &json!("k"));
    assert_eq!(c.until(answered), no_screen("no-such"));
    c.cmd("plugin_action", json!({}));
    assert_eq!(c.until(answered), no_screen(""));

    // 고른 자리로 그 패널의 셸이 옮겨 가고 화면이 닫힌다.
    let target = json!(into.to_str().unwrap());
    act(&mut c, "ncd", "into", 0, &target);
    assert_eq!(c.until(answered), json!({"t": "plugin_screen_close", "id": "ncd"}));
    c.type_line(if cfg!(windows) { "dir /b" } else { "ls" });
    c.until_text(pane, "zq-here.txt");
    act(&mut c, "ncd", "close", 0, &Value::Null);
    assert_eq!(c.until(answered), json!({"t": "plugin_screen_close", "id": "ncd"}));
    assert!(!s.log().contains("Traceback"), "{}", s.log());
    s.stop();
}

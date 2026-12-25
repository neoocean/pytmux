//! 실 ConPTY 통합 시험. 뜬 프로세스는 전부 **pid 로만** 확인하고 끝낸다(이름으로 찾지 않는다).
#![cfg(windows)]

use pty::proc::{self, ExitWatch};
use pty::{CloseKind, ConptyHost, Env, PseudoConsole, Pty, WarmPool};
use std::io::Read;
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, RecvTimeoutError, channel};
use std::time::{Duration, Instant};

/// 이 상자는 프로세스 하나에 수 초가 걸릴 때가 있다.
const LONG: Duration = Duration::from_secs(60);

fn args(argv: &[&str]) -> Vec<String> {
    argv.iter().map(|s| s.to_string()).collect()
}

fn cmd() -> String {
    std::env::var("COMSPEC").unwrap_or_else(|_| "cmd.exe".into())
}

/// 패널의 출력을 다른 스레드에서 모은다. 채널이 끊기면 EOF 다.
struct Screen {
    rx: Receiver<Vec<u8>>,
    seen: Vec<u8>,
    eof: bool,
}

impl Screen {
    fn attach(pty: &Pty) -> Screen {
        let mut reader = pty.take_reader().expect("읽기 반쪽은 하나 있어야 한다");
        let (tx, rx) = channel();
        std::thread::spawn(move || {
            let mut buf = [0u8; 8192];
            while let Ok(n) = reader.read(&mut buf) {
                if n == 0 || tx.send(buf[..n].to_vec()).is_err() {
                    break;
                }
            }
        });
        Screen {
            rx,
            seen: vec![],
            eof: false,
        }
    }

    fn text(&self) -> String {
        String::from_utf8_lossy(&self.seen).into_owned()
    }

    fn pump(&mut self, until: Instant, done: impl Fn(&str) -> bool) -> bool {
        loop {
            if done(&self.text()) {
                return true;
            }
            let left = until.saturating_duration_since(Instant::now());
            match self.rx.recv_timeout(left) {
                Ok(chunk) => self.seen.extend(chunk),
                Err(RecvTimeoutError::Timeout) => return false,
                Err(RecvTimeoutError::Disconnected) => {
                    self.eof = true;
                    return done(&self.text());
                }
            }
        }
    }

    fn expect(&mut self, needle: &str) {
        let ok = self.pump(Instant::now() + LONG, |t| t.contains(needle));
        assert!(ok, "{needle:?} 이 안 왔다: {:?}", self.text());
    }

    fn expect_eof(&mut self) {
        self.pump(Instant::now() + LONG, |_| false);
        assert!(self.eof, "EOF 가 안 왔다: {:?}", self.text());
    }
}

fn wait_dead(watch: &ExitWatch, what: &str) {
    assert!(watch.wait(LONG), "{what} 가 안 끝났다");
}

/// 코드페이지가 65001 인 셸. 바쁜 상자에서는 도우미가 제품의 시한을 넘겨 949 로 뜰 수 있다 — 그때는 다시
/// 띄워 묻는다. 도우미가 아예 안 들으면 시한까지 949 라서 떨어진다.
fn utf8_shell(spawn: impl Fn() -> Pty) -> (Pty, Screen) {
    let until = Instant::now() + LONG;
    loop {
        let pty = spawn();
        let mut screen = Screen::attach(&pty);
        pty.write(b"chcp\r").unwrap();
        let answer = |t: &str| {
            // 마지막 «: » 가 답이 아닐 수 있다 — 답 뒤에 다시 그린 창 제목(`OSC 0;Administrator: C:\…`)이
            // 온다(pytmux-1079). «: 숫자» 꼴로 끝난 가장 뒤의 것을 답으로 친다.
            t.match_indices(": ")
                .filter_map(|(i, sep)| {
                    let tail = &t[i + sep.len()..];
                    let digits = tail.chars().take_while(char::is_ascii_digit).count();
                    (digits > 0 && tail.len() > digits).then(|| tail[..digits].to_owned())
                })
                .last()
        };
        let ok = screen.pump(Instant::now() + LONG, |t| answer(t).is_some());
        assert!(ok, "chcp 가 답하지 않았다: {:?}", screen.text());
        if answer(&screen.text()).as_deref() == Some("65001") {
            return (pty, screen);
        }
        assert!(Instant::now() < until, "코드페이지가 안 바뀐다: {:?}", screen.text());
    }
}

/// 자손까지 끝낸다. 한 번의 확인 시한(2초)은 바쁜 상자에서 모자랄 수 있어 될 때까지 묻는다.
fn kill_whole_tree(pty: &Pty) {
    let until = Instant::now() + LONG;
    while pty.kill_tree() != Some(true) {
        assert!(Instant::now() < until, "Job 이 안 빈다");
    }
}

/// 파일에 적힌 pid 를 기다려 읽는다.
fn read_pid(path: &PathBuf) -> u32 {
    let until = Instant::now() + LONG;
    while Instant::now() < until {
        if let Some(pid) = std::fs::read_to_string(path)
            .ok()
            .filter(|t| t.ends_with('\n'))
            .and_then(|t| t.trim().parse().ok())
        {
            return pid;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("자식이 pid 를 안 적었다: {path:?}");
}

fn scratch(name: &str) -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let path = dir.join(format!("{name}-{}", std::process::id()));
    let _ = std::fs::remove_file(&path);
    path
}

/// 손자 노릇 — 제 pid 를 적고 오래 잔다. 환경 변수가 없으면 아무것도 안 한다.
#[test]
fn helper_sleeper() {
    if let Some(path) = std::env::var_os("PTY_TEST_SLEEPER") {
        // 콘솔에서 떨어진 증손자 — 콘솔이 닫혀도 안 죽으니 Job 만이 끝낼 수 있다.
        if let Some(nested) = std::env::var_os("PTY_TEST_NESTED") {
            let mut env = Env::current();
            env.set("PTY_TEST_SLEEPER", nested);
            env.remove("PTY_TEST_NESTED");
            let exe = std::env::current_exe().unwrap().display().to_string();
            let argv = args(&[&exe, "helper_sleeper", "--exact"]);
            proc::spawn_detached(&argv, None, Some(&env), None).unwrap();
        }
        std::fs::write(path, format!("{}\n", std::process::id())).unwrap();
        std::thread::sleep(Duration::from_secs(120));
    }
}

/// 이 시험 이진을 `helper_*` 로 다시 띄우는 명령줄.
fn helper_line(name: &str) -> String {
    let exe = std::env::current_exe().unwrap();
    format!("\"{}\" {name} --exact --nocapture", exe.display())
}

#[test]
fn echo_resize_grandchild_and_tree_kill() {
    let pid_file = scratch("sleeper");
    let mut env = Env::current();
    env.set("PTY_TEST_SLEEPER", &pid_file);
    let nested_file = scratch("nested");
    env.set("PTY_TEST_NESTED", &nested_file);
    let (pty, mut screen) = utf8_shell(|| {
        pty::spawn(&args(&[&cmd(), "/d", "/q"]), 80, 24, None, Some(&env)).unwrap()
    });
    let shell = ExitWatch::open(pty.pid()).unwrap();
    assert!(pty.take_reader().is_none(), "읽는 이는 하나다");
    assert!(pty.tree_capable());

    // 입력한 글자의 에코와 구분되게 셸이 계산한 값으로 본다.
    pty.write(b"set /a 1234*5678\r").unwrap();
    screen.expect("7006652");

    // 크기 — 콘솔에 직접 묻는다.
    assert!(pty.set_winsize(41, 133, None));
    pty.write(b"mode con\r").unwrap();
    screen.expect("133");
    screen.expect("41");

    // 한글이 깨지지 않고 왕복한다(코드페이지 65001).
    pty.write("echo 가나%OS:~0,0%다라\r".as_bytes()).unwrap();
    screen.expect("가나다라");

    assert_eq!(pty.reap(), None);
    assert!(proc::is_alive(pty.pid()));

    // 셸이 손자를 띄운다. `start /b` 라 셸은 안 기다린다.
    let line = format!("start \"\" /b {}\r", helper_line("helper_sleeper"));
    pty.write(line.as_bytes()).unwrap();
    let grandchild_pid = read_pid(&pid_file);
    let grandchild = ExitWatch::open(grandchild_pid).unwrap();
    let detached = ExitWatch::open(read_pid(&nested_file)).unwrap();
    assert!(!grandchild.exited() && !detached.exited() && !shell.exited());
    let names = proc::tree_command_names(pty.pid()).unwrap();
    assert!(!names.is_empty(), "자손 표에 손자가 있어야 한다");
    let front = pty.foreground_command().unwrap();
    assert!(front.starts_with("conpty_live"), "{front}");

    kill_whole_tree(&pty);
    wait_dead(&shell, "셸");
    wait_dead(&grandchild, "손자");
    wait_dead(&detached, "콘솔에서 떨어진 증손자");
    assert!(!proc::is_alive(pty.pid()));
    assert_eq!(pty.reap().unwrap().code, 1);
    screen.expect_eof();
    let _ = (
        std::fs::remove_file(pid_file),
        std::fs::remove_file(nested_file),
    );
}

/// 자식이 스스로 끝나면 마지막 출력이 다 오고 나서 EOF 가 온다. EOF 는 conhost 가 주지 않는다.
#[test]
fn natural_exit_delivers_last_output_then_eof() {
    let argv = args(&[&cmd(), "/d", "/c", "echo last-words& exit 7"]);
    let pty = pty::spawn(&argv, 80, 24, None, None).unwrap();
    // 먼저 죽게 둔다 — 읽는 이가 없는 동안 출력을 버리면 안 된다.
    assert_eq!(pty.wait(LONG).unwrap().code, 7);
    let mut screen = Screen::attach(&pty);
    screen.expect("last-words");
    screen.expect_eof();
    assert!(pty.write(b"x").is_err());
    assert!(!pty.set_winsize(30, 90, None));
    // 자연 종료 뒤 늦게 온 close-tab 도 Job 으로 답한다.
    let ticket = pty.begin_close(CloseKind::Tree);
    assert!(ticket.wait(Some(LONG)));
    assert_eq!(ticket.tree_result(), Some(true));
}

/// 읽는 스레드가 `read` 에 막혀 있는 동안 다른 스레드의 쓰기·크기 바꾸기가 곧바로 끝난다.
#[test]
fn write_is_not_blocked_by_a_pending_read() {
    // `pause` 는 키를 기다린다: 출력이 없으니 읽기는 막혀 있다.
    let argv = args(&[&cmd(), "/d", "/c", "echo ready& pause >nul& echo got-key"]);
    let pty = pty::spawn(&argv, 80, 24, None, None).unwrap();
    let mut screen = Screen::attach(&pty);
    screen.expect("ready");
    // 남은 초기 출력이 가라앉아 읽기가 막힌 상태가 되게 한다.
    screen.pump(Instant::now() + Duration::from_millis(700), |_| false);
    let writer = pty.clone();
    let (tx, rx) = channel();
    std::thread::spawn(move || {
        let ok = writer.set_winsize(25, 81, None) && writer.write(b"k").is_ok();
        tx.send(ok).unwrap();
    });
    // 막혔으면 키가 안 가서 읽기도 영영 안 풀린다 — 시한이 길어도 가려낸다.
    assert_eq!(rx.recv_timeout(LONG), Ok(true));
    screen.expect("got-key");
    screen.expect_eof();
}

/// 출력을 쏟는 패널의 읽는 이가 멈춰 있어도 명시적 닫기는 끝난다.
#[test]
fn close_finishes_while_the_reader_is_paused() {
    let argv = args(&[
        &cmd(),
        "/d",
        "/q",
        "/c",
        "for /l %i in (1,1,1000000) do echo %i",
    ]);
    let pty = pty::spawn(&argv, 80, 24, None, None).unwrap();
    let shell = ExitWatch::open(pty.pid()).unwrap();
    let mut reader = pty.take_reader().unwrap();
    assert!(reader.read(&mut [0u8; 64]).unwrap() > 0);
    std::thread::sleep(Duration::from_millis(500)); // 파이프가 찬다
    let ticket = pty.begin_close(CloseKind::Terminate);
    assert!(ticket.wait(Some(LONG)), "닫기가 멎었다");
    assert_eq!(reader.read(&mut [0u8; 64]).unwrap(), 0, "닫은 뒤에는 EOF");
    wait_dead(&shell, "셸");
}

/// 손잡이를 다 놓으면 닫힌다 — 셸이 고아로 남지 않는다.
#[test]
fn dropping_every_handle_hangs_up() {
    let pty = pty::spawn(&args(&[&cmd(), "/d"]), 80, 24, None, None).unwrap();
    let shell = ExitWatch::open(pty.pid()).unwrap();
    let mut screen = Screen::attach(&pty);
    screen.expect(">");
    assert!(!shell.exited());
    drop(pty);
    screen.expect_eof();
    wait_dead(&shell, "셸");
}

#[test]
fn spawn_failure_is_an_error() {
    let missing = args(&["no-such-program-pytmux.exe"]);
    assert!(pty::spawn(&missing, 80, 24, None, None).is_err());
    assert!(pty::spawn(&[], 80, 24, None, None).is_err());
}

/// 띄울 때 준 cwd·환경이 가고, 그것을 되묻는 조회가 맞는다.
#[test]
fn cwd_env_argv_and_identity_queries() {
    let dir = std::env::temp_dir();
    let mut env = Env::current();
    env.set("PTY_TEST_VALUE", "값 하나");
    let argv = args(&[&cmd(), "/d", "/k", "echo [%PTY_TEST_VALUE%]"]);
    let pty = pty::spawn(&argv, 80, 24, Some(&dir), Some(&env)).unwrap();
    let mut screen = Screen::attach(&pty);
    screen.expect("[값 하나]");
    screen.expect(">");

    let cwd = proc::process_cwd(pty.pid()).unwrap();
    assert_eq!(
        std::fs::canonicalize(&cwd).unwrap(),
        std::fs::canonicalize(&dir).unwrap()
    );
    assert!(
        !cwd.to_string_lossy().contains('~'),
        "단축 표기는 편다: {cwd:?}"
    );
    assert_eq!(proc::process_argv(pty.pid()).unwrap()[1..], argv[1..]);
    let front = pty.foreground_command().unwrap();
    assert!(
        pty::shell::is_shell_name(&front),
        "놀고 있으면 셸이다: {front}"
    );
    assert_eq!(proc::ssh_argvs_in_tree(pty.pid()), Some(vec![]));

    let id = proc::process_identity(pty.pid()).unwrap();
    assert!(id.image.to_lowercase().ends_with("cmd.exe"));
    let mut other = id.clone();
    other.started += 1;
    assert!(
        !proc::terminate_matching(pty.pid(), &other),
        "신원이 다르면 안 죽인다"
    );
    assert!(proc::is_alive(pty.pid()));
    assert!(proc::terminate_matching(pty.pid(), &id));
    screen.expect_eof();
    assert_eq!(proc::spawned_alive(pty.pid()), Some(false));
}

#[test]
fn warm_pool_consoles_take_the_requested_size() {
    let pool = WarmPool::new(ConptyHost::system());
    for (cols, sum) in [(90u16, "8100"), (97, "9409")] {
        std::thread::sleep(Duration::from_millis(1500)); // 채울 틈
        let argv = args(&[&cmd(), "/d", "/q"]);
        let pty = pool.spawn(&argv, cols, 20, None, None).unwrap();
        let mut screen = Screen::attach(&pty);
        pty.write(format!("set /a {cols}*{cols}\rmode con\r").as_bytes())
            .unwrap();
        screen.expect(sum);
        let shown = cols.to_string();
        let tail = |t: &str| t.rsplit(sum).next().unwrap_or("").to_string();
        let ok = screen.pump(Instant::now() + LONG, |t| tail(t).contains(&shown));
        assert!(ok, "{:?}", screen.text());
        pty.begin_close(CloseKind::Tree);
        screen.expect_eof();
    }
}

fn bundled() -> Option<ConptyHost> {
    let dir = std::env::var_os("PYTMUX_TEST_CONPTY_DIR")?;
    Some(ConptyHost::bundled(&PathBuf::from(dir)).expect("번들을 못 읽었다"))
}

/// 번들 OpenConsole — 시작 DA1 에 답해 3초를 안 기다리고, 그 질의를 위로 안 올린다.
/// `PYTMUX_TEST_CONPTY_DIR` 가 없으면 못 잰다.
#[test]
fn bundled_host_handshake_is_answered_once() {
    let Some(host) = bundled() else {
        eprintln!("SKIP: PYTMUX_TEST_CONPTY_DIR 가 없다");
        return;
    };
    let (pty, mut screen) = utf8_shell(|| {
        let console = PseudoConsole::new(host, 80, 24).unwrap();
        let shell = args(&[&cmd(), "/d", "/q"]);
        console.spawn(&shell, None, None).unwrap()
    });
    assert!(pty.forwards_queries());
    // 답이 두 번 가거나 늦게 가면 셸의 입력줄에 `[?6c` 로 찍힌다.
    pty.write(b"set /a 1234*5678\r").unwrap();
    screen.expect("7006652");
    assert!(!screen.text().contains("?6c"), "{:?}", screen.text());
    assert!(
        !screen.seen.windows(3).any(|w| w == b"\x1b[c"),
        "질의가 샜다"
    );
    kill_whole_tree(&pty);
    screen.expect_eof();
}

/// 콘솔 없는 데몬 노릇 — 제품이 도는 조건이다. 결과를 파일에 적는다.
#[test]
fn helper_daemon() {
    let Some(path) = std::env::var_os("PTY_TEST_DAEMON") else {
        return;
    };
    let hosts = [Some(ConptyHost::system()), bundled()];
    let mut report = String::new();
    for host in hosts.into_iter().flatten() {
        let run = || -> std::io::Result<String> {
            let console = PseudoConsole::new(host, 80, 24)?;
            let pty = console.spawn(&args(&[&cmd(), "/d", "/q"]), None, None)?;
            let mut screen = Screen::attach(&pty);
            pty.write(b"set /a 1234*5678\r")?;
            let first = screen.pump(Instant::now() + LONG, |t| t.contains("7006652"));
            // 첫 화면 뒤에도 계속 흐르나(정본이 겪은 «초기 페인트 뒤 멎음»).
            pty.write(b"for /l %i in (1,1,200) do @echo line-%i\r")?;
            let flow = screen.pump(Instant::now() + LONG, |t| t.contains("line-200"));
            pty.write(b"exit 5\r")?;
            screen.pump(Instant::now() + LONG, |_| false);
            let code = pty.wait(LONG).map(|s| s.code);
            Ok(format!("{first} {flow} {} {code:?}", screen.eof))
        };
        report += &format!("{}: {:?}\n", host.is_bundled(), run());
    }
    std::fs::write(path, report + "END\n").unwrap();
}

/// 분리 기동한 프로세스(표준 핸들 NUL · 콘솔 없음)에서도 패널이 흐른다.
#[test]
fn works_inside_a_detached_daemon() {
    let out = scratch("daemon");
    let err = scratch("daemon-stderr");
    let mut env = Env::current();
    env.set("PTY_TEST_DAEMON", &out);
    let exe = std::env::current_exe().unwrap().display().to_string();
    let argv = args(&[&exe, "helper_daemon", "--exact", "--nocapture"]);
    let pid = proc::spawn_detached(&argv, None, Some(&env), Some(&err)).unwrap();
    let watch = ExitWatch::open(pid).unwrap();
    assert!(watch.wait(Duration::from_secs(300)), "데몬이 안 끝났다");
    let report = std::fs::read_to_string(&out).unwrap_or_default();
    let stderr = std::fs::read_to_string(&err).unwrap_or_default();
    let want = 1 + usize::from(bundled().is_some());
    let good = report.matches(r#"Ok("true true true Some(5)")"#).count();
    assert!(
        good == want && report.ends_with("END\n"),
        "{report}\n{stderr}"
    );
    let _ = (std::fs::remove_file(out), std::fs::remove_file(err));
}

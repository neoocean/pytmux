//! 시험용 가짜 `ssh`. `tests/core_remote.rs` 가 `rustc` 로 지어 `PATH` 앞에 둔다. 밖으로는 나가지 않는다.
//!
//! 자기 옆의 `<호스트>.peer` 한 줄이 할 일을 정한다.
//!
//! - `tcp <주소> <토큰>` · `unix <경로> <토큰>`: 토큰 줄을 찍고 그 소켓과 표준 입출력을 잇는다
//! - `mute <주소>`: 거기 붙은 채 아무 말도 안 한다(살아 있는지를 상대가 안다)
//! - `fail <글>`: 그 글을 stderr 에 쓰고 255 로 끝난다
//!
//! 원격 명령 없이 부르면 원격 pytmux 의 승격 요청을 화면에 찍고, 회신을 받으면 그렇다고 적는다.
//! 받은 인자는 `<호스트>.argv` 에 남긴다.

use std::io::{Read, Write};
use std::net::TcpStream;

fn main() {
    let exe = std::env::current_exe().unwrap();
    let dir = exe.parent().unwrap();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let piped = args.iter().any(|a| a == "stdio-proxy" || a == "relay-proxy");
    let host = match args.iter().position(|a| a == "--") {
        Some(i) => args[i + 1].clone(),
        None => args.last().cloned().unwrap_or_default(),
    };
    if !piped {
        return ask(&host);
    }
    std::fs::write(dir.join(format!("{host}.argv")), args.join("\n")).unwrap();
    let plan = std::fs::read_to_string(dir.join(format!("{host}.peer"))).unwrap_or_default();
    let (what, rest) = plan.trim().split_once(' ').unwrap_or(("fail", "no such host"));
    let (addr, token) = rest.split_once(' ').unwrap_or((rest, ""));
    match what {
        "tcp" => {
            let s = TcpStream::connect(addr).unwrap();
            let _ = s.set_nodelay(true);
            println!("TOKEN {token}");
            bridge(s.try_clone().unwrap(), s);
        }
        #[cfg(unix)]
        "unix" => {
            let s = std::os::unix::net::UnixStream::connect(addr).unwrap();
            println!("TOKEN {token}");
            bridge(s.try_clone().unwrap(), s);
        }
        "mute" => {
            let mut s = TcpStream::connect(addr).unwrap();
            let _ = s.write_all(b"here");
            std::thread::sleep(std::time::Duration::from_secs(120));
        }
        _ => {
            eprintln!("** banner **\n{rest}");
            std::process::exit(255);
        }
    }
}

/// 어느 쪽이든 끝나면 끝난다.
fn bridge(from: impl Read + Send + 'static, to: impl Write + Send + 'static) {
    std::thread::spawn(move || {
        pump(std::io::stdin(), to);
        std::process::exit(0);
    });
    pump(from, std::io::stdout());
    std::process::exit(0);
}

fn pump(mut from: impl Read, mut to: impl Write) {
    let mut buf = vec![0; 64 * 1024];
    while let Ok(n) = from.read(&mut buf) {
        if n == 0 || to.write_all(&buf[..n]).and_then(|()| to.flush()).is_err() {
            return;
        }
    }
}

fn ask(host: &str) {
    const B64: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut b64 = String::new();
    for c in format!("me@{host}").as_bytes().chunks(3) {
        let n = c.iter().fold(0u32, |n, b| n << 8 | u32::from(*b)) << (8 * (3 - c.len()));
        for i in 0..4 {
            let six = B64[(n >> (18 - 6 * i) & 63) as usize];
            b64.push(if i <= c.len() { six as char } else { '=' });
        }
    }
    print!("\x1bP>|pytmux-nest;{b64}\x1b\\asked\r\n");
    let _ = std::io::stdout().flush();
    // 회신을 읽을 때까지 자식으로 남아 있는다 — 서버가 이 명령줄을 본다.
    std::thread::sleep(std::time::Duration::from_secs(8));
}

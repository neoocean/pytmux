//! `pytmux-server` — Rust 서버의 진입점.

use std::process::ExitCode;

fn main() -> ExitCode {
    if let Some(code) = server::panehelper::run(std::env::args_os().skip(1)) {
        return code;
    }
    let args = match server::args::parse(std::env::args().skip(1)) {
        Ok(a) => a,
        Err(e) => {
            // 런처는 boot.log 의 마지막 줄을 사용자에게 보여 준다 — 사유를 마지막 줄에 둔다.
            eprintln!("pytmux-server: {e}");
            return ExitCode::from(2);
        }
    };
    match args.sub {
        server::args::Sub::PtyHost => server::ptyhost::run(args.socket.as_deref()),
        server::args::Sub::Server { .. } => ExitCode::from(server::core::run(args) as u8),
    }
}

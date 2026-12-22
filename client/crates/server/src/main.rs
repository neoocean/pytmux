//! `pytmux-server` — Rust 서버의 진입점.

use std::process::ExitCode;

fn main() -> ExitCode {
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
        server::args::Sub::Server { .. } => {
            eprintln!("pytmux-server: 아직 구현되지 않았다");
            ExitCode::from(3)
        }
    }
}

//! 서버의 중심: 상태를 가진 스레드 하나와 그 둘레.
//!
//! | 스레드 | 하는 일 |
//! |---|---|
//! | 코어(하나) | 트리·클라 표·옵션을 갖고 메시지·타이머·flush 를 처리한다([`state`]) |
//! | 패널(패널마다) | PTY 를 읽어 파서에 먹인다(`pipeline::pane`) |
//! | 연결(클라마다) | 프레임을 읽는다. 키는 활성 패널에 바로 쓰고 나머지는 코어로 보낸다([`door`]) |
//! | 송신(클라마다) | `ipc::conn` 이 갖는다 |
//! | `claude-scan`·`claude-io` | Claude 화면을 읽고 기록 파일을 본다([`claude_work`]) |
//!
//! 상태를 나눠 갖지 않으므로 코어 안에는 잠금이 없다. 밖에서 기다리는 것은 패널의 화면 잠금뿐이다.

pub mod claude;
pub mod claude_ask;
pub mod claude_edit;
pub mod claude_exact;
pub mod claude_restore;
pub mod claude_work;
pub mod door;
pub mod feat;
pub mod fold;
pub mod hostmode;
pub mod featwire;
pub mod hub;
pub mod img;
pub mod procs;
pub mod restart;
pub mod remote;
pub mod search;
pub mod special;
pub mod state;
pub mod view;

use std::sync::Arc;
use std::time::Duration;

use crate::args::{Args, Sub};
use crate::diag::{ErrorLog, install_panic_hook};
use crate::ipc::{self, BootConfig, Booted, EndpointPaths, EndpointSpec};

/// 서버로 돈다. 종료 코드를 돌려준다. 실패 사유는 stderr 의 **마지막 줄**에 쓴다(런처가 그 줄을
/// 사용자에게 보여 준다).
pub fn run(args: Args) -> i32 {
    match serve(args) {
        Ok(()) => 0,
        Err((code, why)) => {
            eprintln!("pytmux-server: {why}");
            code
        }
    }
}

fn serve(args: Args) -> Result<(), (i32, String)> {
    let Sub::Server { resume } = args.sub else {
        return Err((3, "ptyhost 는 ptyhost::run 이 돈다".into()));
    };
    let boom = |e: String| (1, e);
    let mut cfg = BootConfig::from_process_env(args.socket.as_deref()).map_err(|e| boom(e.to_string()))?;
    let spec = EndpointSpec::parse(&cfg.endpoint).map_err(boom)?;
    let paths = EndpointPaths::new(spec, &cfg.env).map_err(boom)?;
    let log = ErrorLog::at(&paths);
    install_panic_hook(log.clone());
    crate::features::curl::report_to(log.clone());
    // 저장된 배치를 되살리기 전에 붙은 클라가 빈 세션을 만들지 않게 기다리게 한다.
    cfg.hold_for_resume = true;
    cfg.hold_for_host = hostmode::enabled();

    let (core, thread) = state::start(paths, log, resume.map(Into::into)).map_err(|e| boom(format!("core: {e}")))?;
    let door = Arc::new(door::Door::new(core));
    let booted = ipc::boot(cfg, door.clone(), Arc::new(procs::Procs));
    let server = match booted {
        Ok(Booted::Running(s)) => s,
        Ok(Booted::SteppedAside) => return Ok(()),
        Err(e) => return Err(boom(e.to_string())),
    };
    let ended = thread.join();
    // 코어가 `bye` 를 다 보내고 셸을 끝낸 뒤다.
    match ended {
        Ok(restart::After::Successor) => server.release_to_successor(),
        _ => server.shutdown(),
    }
    std::thread::sleep(Duration::from_millis(50)); // 연결 스레드의 마지막 답이 나갈 틈
    ended.map(|_| ()).map_err(|_| (101, "core thread panicked".into()))
}
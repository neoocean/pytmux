//! 앞 주인을 거둘 때 쓰는 프로세스 조회. `pty::proc` 를 `ipc` 의 접점에 잇는다.

use pty::proc::{self, ProcessIdentity};

use crate::ipc::{ProcIdentity, ProcInspect};

pub struct Procs;

impl ProcInspect for Procs {
    fn alive(&self, pid: u32) -> Option<bool> {
        Some(proc::is_alive(pid))
    }

    fn command_line(&self, pid: u32) -> Option<String> {
        proc::command_line(pid)
    }

    fn identity(&self, pid: u32) -> Option<ProcIdentity> {
        proc::process_identity(pid).map(|i| ProcIdentity { image: i.image, created: i.started })
    }

    fn terminate(&self, pid: u32, expected: Option<&ProcIdentity>) -> bool {
        // 신원을 모르면 끝내지 않는다. Unix 도 같다(의도한 차이 — 정본은 거기서 신원을 안 본다).
        let known = match expected {
            Some(e) => Some(ProcessIdentity { image: e.image.clone(), started: e.created }),
            None if cfg!(unix) => proc::process_identity(pid),
            None => None,
        };
        known.is_some_and(|k| proc::terminate_matching(pid, &k))
    }
}
//! 시그널 대상을 고르는 자리와 **실제로 쏘는 유일한 자리**.
//!
//! 정본 `pty_backend._UnixPty._signal_group` 의 사고(2026-07-26): fork 직후 자식이 아직
//! `setsid` 를 안 끝낸 창에서 `getpgid(자식)` 은 **내 그룹**이고, 그대로 `killpg` 하면 서버와
//! 그 부모 셸까지 죽는다. POSIX 에서 0 은 «호출자의 그룹», -1 은 «보낼 수 있는 모두» 라
//! pgid 1 을 `kill(-1)` 로 보내는 것도 같은 사고다.
//!
//! [`Target`] 은 이 모듈만 만들 수 있고 `send` 는 `Target` 만 받는다. 이 크레이트에서
//! `libc::kill` 을 부르는 자리는 이 파일뿐이다. 고르는 함수는 순수해서 Windows 에서도 잰다.

/// 쏘아도 되는 대상. 값은 이 모듈 밖에서 만들 수 없다.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Target(Kind);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Kind {
    Process(i32),
    Group(i32),
}

impl Target {
    /// `kill(2)` 의 첫 인자 — 그룹이면 음수.
    pub fn kill_arg(self) -> i32 {
        match self.0 {
            Kind::Process(pid) => pid,
            Kind::Group(pgid) => -pgid,
        }
    }

    pub fn is_group(self) -> bool {
        matches!(self.0, Kind::Group(_))
    }
}

/// 자식 `pid` 와 그 그룹 `pgid` 에서 쏠 대상을 고른다.
///
/// - pid 가 1 이하이거나 나 자신이면 대상이 없다.
/// - 그룹이 1 이하이거나 **내 그룹**이면(또는 내 그룹을 모르면) 그 pid 하나만 겨눈다.
pub fn pick_target(pid: i32, pgid: i32, own_pid: i32, own_pgid: i32) -> Option<Target> {
    let process = pick_process(pid, own_pid)?;
    Some(pick_group(pgid, own_pgid).unwrap_or(process))
}

/// 프로세스 하나.
pub fn pick_process(pid: i32, own_pid: i32) -> Option<Target> {
    (pid > 1 && pid != own_pid).then_some(Target(Kind::Process(pid)))
}

/// 그룹 하나(전경 작업 그룹). 내 그룹이거나 내 그룹을 모르면 거절한다.
pub fn pick_group(pgid: i32, own_pgid: i32) -> Option<Target> {
    (pgid > 1 && own_pgid > 0 && pgid != own_pgid).then_some(Target(Kind::Group(pgid)))
}

#[cfg(unix)]
mod os {
    use super::*;
    use std::io;

    fn own() -> (i32, i32) {
        // SAFETY: 인자도 실패도 없는 조회다.
        unsafe { (libc::getpid(), libc::getpgrp()) }
    }

    /// 이 크레이트가 시그널을 보내는 유일한 자리.
    fn send(target: Target, sig: i32) -> io::Result<()> {
        // SAFETY: 메모리를 건드리지 않는다. 대상은 위 고르기 함수를 지난 것뿐이다.
        if unsafe { libc::kill(target.kill_arg(), sig) } == 0 {
            Ok(())
        } else {
            Err(io::Error::last_os_error())
        }
    }

    /// 자식의 그룹(내 그룹이면 자식 하나)에 보낸다. 보낼 곳이 없으면 `false`.
    pub fn signal_child_group(pid: i32, sig: i32) -> bool {
        if pid <= 1 {
            return false; // getpgid(0) 은 내 그룹이다 — 묻지도 않는다
        }
        // SAFETY: 조회다. 이미 거둔 pid 면 -1 이 온다.
        let pgid = unsafe { libc::getpgid(pid) };
        if pgid < 0 {
            return false;
        }
        let (me, group) = own();
        pick_target(pid, pgid, me, group).is_some_and(|t| send(t, sig).is_ok())
    }

    /// 전경 작업 그룹에 보낸다.
    pub fn signal_group(pgid: i32, sig: i32) -> bool {
        pick_group(pgid, own().1).is_some_and(|t| send(t, sig).is_ok())
    }

    /// 프로세스 하나에 보낸다.
    pub fn signal_process(pid: i32, sig: i32) -> bool {
        pick_process(pid, own().0).is_some_and(|t| send(t, sig).is_ok())
    }

    /// `kill(pid, 0)` — 있나. 권한이 없다는 답도 «있다» 다(정본 `proc.is_alive`).
    pub fn exists(pid: i32) -> bool {
        if pid <= 0 {
            return false;
        }
        // 시그널 0 은 아무것도 안 보내므로 나 자신과 init 도 물을 수 있다.
        match send(Target(Kind::Process(pid)), 0) {
            Ok(()) => true,
            Err(e) => e.raw_os_error() == Some(libc::EPERM),
        }
    }

    /// `kill(-pgid, 0)` 이 ESRCH — 그 그룹에 프로세스가 하나도 없나(정본 `os.killpg(owner, 0)`).
    ///
    /// 모르면 거짓이다(1 이하의 번호 · 권한 없음): 부르는 쪽은 «켠 앱이 사라졌나» 를 묻고, 틀릴 때는
    /// 살아 있는 앱의 모드를 빼앗지 않는 쪽으로 틀려야 한다. 좀비만 남은 그룹은 아직 «있다» 다.
    pub fn group_gone(pgid: i32) -> bool {
        if pgid <= 1 {
            return false; // 0 은 내 그룹, 1 은 `kill(-1)` = 모두다 — 묻지도 않는다
        }
        // 시그널 0 은 아무것도 안 보낸다. 그래서 내 그룹이어도 물을 수 있다.
        matches!(send(Target(Kind::Group(pgid)), 0), Err(e) if e.raw_os_error() == Some(libc::ESRCH))
    }
}

#[cfg(unix)]
pub use os::{exists, group_gone, signal_child_group, signal_group, signal_process};

#[cfg(test)]
mod tests {
    use super::*;

    const ME: i32 = 500;
    const MY_GROUP: i32 = 400;

    fn arg(pid: i32, pgid: i32) -> Option<i32> {
        pick_target(pid, pgid, ME, MY_GROUP).map(Target::kill_arg)
    }

    #[test]
    fn normal_child_is_hit_by_group() {
        assert_eq!(arg(900, 900), Some(-900));
        assert!(pick_target(900, 900, ME, MY_GROUP).unwrap().is_group());
    }

    #[test]
    fn child_still_in_my_group_is_hit_alone() {
        assert_eq!(arg(900, MY_GROUP), Some(900));
    }

    #[test]
    fn zero_negative_init_and_self_are_never_targets() {
        for pid in [0, -1, -900, 1, ME, i32::MIN] {
            assert_eq!(arg(pid, 900), None, "pid {pid}");
        }
        // 이상한 그룹은 그룹으로 안 쏜다 — kill(-1) 은 «모두» 다.
        for pgid in [0, 1, -1, -900, i32::MIN] {
            assert_eq!(arg(900, pgid), Some(900), "pgid {pgid}");
            assert_eq!(pick_group(pgid, MY_GROUP), None, "pgid {pgid}");
        }
    }

    #[test]
    fn unknown_own_group_disables_group_signals() {
        for own in [0, -1] {
            assert_eq!(pick_group(900, own), None);
            assert_eq!(
                pick_target(900, 900, ME, own).map(Target::kill_arg),
                Some(900)
            );
        }
    }

    /// 거둔 자식의 그룹은 «사라졌다» 이고, 살아 있는 그룹과 물으면 안 되는 번호는 아니다.
    #[cfg(unix)]
    #[test]
    fn a_reaped_group_is_gone_and_a_live_or_unaskable_one_is_not() {
        use std::os::unix::process::CommandExt;
        // SAFETY: 인자 없는 조회다.
        let mine = unsafe { libc::getpgrp() };
        assert!(!group_gone(mine), "내 그룹은 살아 있다");
        for odd in [0, 1, -1, i32::MIN] {
            assert!(!group_gone(odd), "pgid {odd}");
        }
        // 제 그룹의 우두머리로 띄운 자식 — 그룹 번호가 곧 그 pid 다.
        let mut child = std::process::Command::new("sleep").arg("30").process_group(0).spawn().unwrap();
        let group = child.id() as i32;
        assert!(!group_gone(group), "살아 있는 자식의 그룹");
        child.kill().unwrap();
        // 거두기 전(좀비)의 답은 OS 마다 다르다 — 재지 않는다. 부르는 쪽은 그래서 «셸이 전경으로
        // 돌아왔나» 를 따로 본다.
        child.wait().unwrap();
        assert!(group_gone(group), "거둔 자식의 그룹");
    }

    /// 어떤 조합에서도 0·-1·내 그룹·내 pid 로는 못 쏜다.
    #[test]
    fn exhaustive_small_domain_never_yields_a_suicidal_argument() {
        for pid in -3..12 {
            for pgid in -3..12 {
                for own_pid in 2..8 {
                    for own_pgid in -1..8 {
                        if let Some(t) = pick_target(pid, pgid, own_pid, own_pgid) {
                            let a = t.kill_arg();
                            assert!(a != 0 && a != -1 && a != 1);
                            assert_ne!(a, own_pid);
                            assert_ne!(a, -own_pgid);
                        }
                    }
                }
            }
        }
    }
}

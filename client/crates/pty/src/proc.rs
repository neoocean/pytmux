//! 프로세스 조회와 분리 기동(정본 `pytmuxlib/proc.py`).
//!
//! 규율: pid 파일만 믿고 죽이지 않는다. 죽이는 길은 [`terminate_matching`] 하나이고 **기동 때 본
//! 신원**(이미지 경로 + 시작 시각)이 그대로일 때만 쏜다. 의도한 차이로 정본의 `proc.terminate`
//! (`taskkill /T` · ppid 트리)는 옮기지 않았다 — PID 재사용으로 남의 프로세스를 죽인 사고가 있다.
//! 패널의 자손은 [`crate::Pty::kill_tree`] 가 Job 과 프로세스 그룹으로 끝낸다.

use crate::env::Env;
use crate::shell::base_name;
use std::collections::{HashMap, HashSet};
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

#[cfg(unix)]
use crate::unix as os;
#[cfg(windows)]
use crate::win as os;

/// 어느 프로세스인지 — pid 가 재사용돼도 구분된다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ProcessIdentity {
    pub image: String,
    /// OS 가 준 시작 시각. 단위는 OS 마다 다르고 같은 상자 안의 비교에만 쓴다.
    pub started: u64,
}

/// pid 가 살아 있나. 권한이 없어 못 물으면 프로세스 표로 본다. **좀비는 죽은 것이다**(pytmux-1093) —
/// `kill(pid, 0)` 은 좀비에도 성공해서, 남의 자식인 옛 서버를 pty-host 가 영영 «산다» 로 봤다.
pub fn is_alive(pid: u32) -> bool {
    #[cfg(windows)]
    {
        os::query_alive(pid).unwrap_or_else(|| os::process_table().is_some_and(|t| t.contains(pid)))
    }
    #[cfg(unix)]
    {
        os::pid_arg(pid).is_some_and(crate::signal::exists) && !os::is_zombie(pid)
    }
}

/// **내가 방금 띄운** 자식이 아직 사나. 모르면 `None`.
///
/// POSIX 에서 죽은 자식은 거두기 전까지 좀비로 남는다. 여기서 거둔다.
pub fn spawned_alive(pid: u32) -> Option<bool> {
    os::spawned_alive(pid)
}

/// 셸의 현재 작업 디렉터리. Windows 는 PEB, macOS 는 libproc, Linux 는 `/proc`.
pub fn process_cwd(pid: u32) -> Option<PathBuf> {
    os::process_cwd(pid)
}

/// 명령줄 전체. 모르면 `None` — 부르는 쪽은 «확인 못 했다 = 안 죽인다» 로 받는다.
pub fn command_line(pid: u32) -> Option<String> {
    os::process_command_line(pid)
}

/// `ps` 가 보여 주는 명령줄 한 줄(POSIX). 인자의 경계가 없다 — [`process_argv`] 를 못 읽을 때만 쓴다.
/// Windows 에서는 늘 `None` 이다([`process_argv`] 가 같은 줄에서 나온다).
pub fn shown_command_line(pid: u32) -> Option<String> {
    #[cfg(unix)]
    {
        os::shown_command_line(pid)
    }
    #[cfg(windows)]
    {
        let _ = pid;
        None
    }
}

/// 명령줄을 인자로 쪼갠 것.
pub fn process_argv(pid: u32) -> Option<Vec<String>> {
    #[cfg(windows)]
    {
        Some(crate::cmdline::split(&command_line(pid)?)).filter(|a| !a.is_empty())
    }
    #[cfg(unix)]
    {
        os::process_argv(pid)
    }
}

pub fn process_identity(pid: u32) -> Option<ProcessIdentity> {
    os::identity(pid)
}

/// 신원이 `expected` 그대로일 때만 그 프로세스 **하나**를 강제로 끝낸다.
pub fn terminate_matching(pid: u32, expected: &ProcessIdentity) -> bool {
    os::terminate_matching(pid, expected)
}

/// Windows 의 8.3 단축 표기를 편다. 다른 OS 와 실패에서는 받은 그대로다.
pub fn long_path(path: &str) -> String {
    #[cfg(windows)]
    {
        os::long_path(path)
    }
    #[cfg(not(windows))]
    {
        path.into()
    }
}

/// 띄운 쪽의 생애와 무관하게 사는 프로세스를 띄우고 pid 를 준다.
///
/// 표준 입출력은 버린다. `stderr` 를 주면 그 파일을 새로 써서 데몬이 제 로그를 열기 전에 죽은
/// 까닭을 남긴다. 못 열면 조용히 버린다.
pub fn spawn_detached(
    argv: &[String],
    cwd: Option<&Path>,
    env: Option<&Env>,
    stderr: Option<&Path>,
) -> io::Result<u32> {
    os::spawn_detached(argv, cwd, env, stderr)
}

/// 프로세스 종료를 막지 않고 묻는 손잡이. 가능하면 **그 프로세스**(핸들·pidfd)에 묶여 pid 재사용에
/// 안 속는다.
pub struct ExitWatch {
    #[cfg(windows)]
    handle: Option<std::os::windows::io::OwnedHandle>,
    #[cfg(unix)]
    watch: crate::unix::PidWatch,
}

impl ExitWatch {
    pub fn open(pid: u32) -> io::Result<Self> {
        #[cfg(windows)]
        {
            Ok(ExitWatch {
                handle: os::open_exit_handle(pid)?,
            })
        }
        #[cfg(unix)]
        {
            Ok(ExitWatch {
                watch: crate::unix::PidWatch::open(pid),
            })
        }
    }

    pub fn exited(&self) -> bool {
        self.wait(Duration::ZERO)
    }

    /// `timeout` 안에 끝났으면 `true`.
    pub fn wait(&self, timeout: Duration) -> bool {
        #[cfg(windows)]
        {
            self.handle
                .as_ref()
                .is_none_or(|h| os::handle_exited(h, timeout))
        }
        #[cfg(unix)]
        {
            self.watch.wait(timeout)
        }
    }
}

/// 프로세스 표 한 장.
#[derive(Clone, Debug, Default)]
pub struct ProcessTable {
    name_of: HashMap<u32, String>,
    children: HashMap<u32, Vec<u32>>,
}

impl ProcessTable {
    pub fn insert(&mut self, pid: u32, parent: u32, name: String) {
        self.name_of.insert(pid, name);
        self.children.entry(parent).or_default().push(pid);
    }

    /// 지금의 표. Windows 는 exe 이름, POSIX 는 명령행 전체가 들어 있다.
    pub fn snapshot() -> Option<Self> {
        os::process_table()
    }

    pub fn contains(&self, pid: u32) -> bool {
        self.name_of.contains_key(&pid)
    }

    pub fn name(&self, pid: u32) -> Option<&str> {
        self.name_of.get(&pid).map(String::as_str)
    }

    /// 모든 프로세스의 (pid, 부모, 이름).
    pub fn rows(&self) -> impl Iterator<Item = (u32, u32, &str)> {
        let kids = self.children.iter().flat_map(|(p, c)| c.iter().map(|c| (*c, *p)));
        kids.map(|(pid, parent)| (pid, parent, self.name(pid).unwrap_or_default()))
    }

    pub fn parent(&self, pid: u32) -> Option<u32> {
        self.children.iter().find(|(_, c)| c.contains(&pid)).map(|(p, _)| *p)
    }

    fn walk(&self, root: u32) -> Vec<(u32, usize)> {
        // ppid 는 재사용되므로 본 것은 다시 안 간다.
        let (mut out, mut seen, mut stack) = (vec![], HashSet::from([root]), vec![(root, 0)]);
        while let Some((pid, depth)) = stack.pop() {
            out.push((pid, depth));
            for &child in self.children.get(&pid).into_iter().flatten() {
                if seen.insert(child) {
                    stack.push((child, depth + 1));
                }
            }
        }
        out
    }

    /// 가장 깊은 자손의 이름(`.exe` 를 뗀다). 자손이 없으면 자기 이름.
    pub fn deepest_name(&self, root: u32) -> Option<String> {
        if !self.contains(root) {
            return None;
        }
        let mut best = (root, 0);
        for (pid, depth) in self.walk(root) {
            if depth > best.1 {
                best = (pid, depth);
            }
        }
        let base = base_name(self.name_of.get(&best.0)?);
        let cut = base.len().saturating_sub(4);
        let base = match base.get(cut..) {
            Some(ext) if ext.eq_ignore_ascii_case(".exe") => &base[..cut],
            _ => base,
        };
        (!base.is_empty()).then(|| base.into())
    }

    /// 자손의 이름(소문자). `root` 를 모르면 `None` = 판단 불가, 빈 목록 = 확실히 없음.
    pub fn descendant_names(&self, root: u32) -> Option<Vec<String>> {
        self.contains(root).then(|| {
            self.descendants(root)
                .map(|p| {
                    self.name_of
                        .get(&p)
                        .map(|n| n.to_lowercase())
                        .unwrap_or_default()
                })
                .collect()
        })
    }

    fn descendants(&self, root: u32) -> impl Iterator<Item = u32> {
        self.walk(root).into_iter().skip(1).map(|(p, _)| p)
    }
}

/// 셸 pid 만으로 아는 전경 명령 이름. PTY 가 다른 프로세스(pty-host)에 있을 때 쓴다.
///
/// Windows 는 추정이다(최심 자손의 exe 이름, 놀고 있으면 셸 이름). POSIX 는 셸의 제어 단말의 전경
/// 그룹을 커널에 물어 [`crate::Pty::foreground_command`] 와 같은 답을 낸다. 의도한 차이: 정본은
/// POSIX 호스트 패널에서 fd 가 없어 늘 `None` 이다.
pub fn foreground_command(pid: u32) -> Option<String> {
    #[cfg(windows)]
    {
        ProcessTable::snapshot()?.deepest_name(pid)
    }
    #[cfg(unix)]
    {
        os::group_command(os::terminal_group(pid)?)
    }
}

/// 전경 명령의 명령줄 전체. npm 으로 깐 Claude 는 이름이 `node` 라 이것을 봐야 안다. Windows 에는
/// 전경 그룹이 없어 늘 `None` 이다.
pub fn foreground_line(pid: u32) -> Option<String> {
    #[cfg(windows)]
    {
        let _ = pid;
        None
    }
    #[cfg(unix)]
    {
        command_line(os::terminal_group(pid)?)
    }
}

/// `pid` 가 연 파일들. Windows 는 남의 핸들을 못 보므로 빈 목록이다.
pub fn open_files(pid: u32) -> Vec<PathBuf> {
    #[cfg(windows)]
    {
        let _ = pid;
        Vec::new()
    }
    #[cfg(unix)]
    {
        os::open_files(pid)
    }
}

/// 자손들의 명령 이름(소문자). 정본 `tree_command_names`.
pub fn tree_command_names(pid: u32) -> Option<Vec<String>> {
    ProcessTable::snapshot()?.descendant_names(pid)
}

/// Windows: 자손 가운데 ssh·autossh 의 argv 들. 명령줄은 OS 가 준 것이라 패널 출력으로 위조할 수
/// 없다. POSIX 는 ssh 래퍼가 그 몫을 하므로 `None`.
pub fn ssh_argvs_in_tree(pid: u32) -> Option<Vec<Vec<String>>> {
    if !cfg!(windows) {
        return None;
    }
    let table = ProcessTable::snapshot()?;
    if !table.contains(pid) {
        return None;
    }
    let is_ssh = |p: &u32| {
        let name = table.name_of.get(p).map(|n| base_name(n).to_lowercase());
        matches!(name.as_deref(), Some("ssh.exe" | "autossh.exe"))
    };
    Some(
        table
            .descendants(pid)
            .filter(is_ssh)
            .filter_map(process_argv)
            .collect(),
    )
}

//! 어느 Claude 실행인가. 정본 `claude/issue_lifecycle.py`.
//!
//! 세대(generation)는 pid 와 시작 시각의 지문이다. 이 서버만 짓고 견준다. 의도한 차이: POSIX 의 시작
//! 시각을 `ps` 글이 아니라 `pty::proc` 에서 얻어 정본과 지문 값이 다르다.

use std::collections::HashSet;

use pty::proc::{self, ProcessTable};
use sha2::{Digest, Sha256};

/// 실행 하나.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Who {
    pub pid: u32,
    pub generation: String,
}

/// 지금 살아 있는 그 pid 의 세대. 죽었으면 없다.
pub fn generation(pid: u32) -> Option<String> {
    let started = proc::process_identity(pid)?.started;
    if !proc::is_alive(pid) {
        return None;
    }
    let sum = Sha256::digest(format!("{pid}:{started}"));
    Some(sum.iter().map(|b| format!("{b:02x}")).collect())
}

fn is_version(s: &str) -> bool {
    let mut parts = s.split('.');
    let ok =
        |p: Option<&str>| p.is_some_and(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()));
    ok(parts.next()) && ok(parts.next()) && ok(parts.next()) && parts.next().is_none()
}

/// 실행 파일 이름과 명령줄로 가른다. Claude 는 제 이름, `node …/cli.js`, 판 번호 이름 중 하나로 돈다.
pub fn is_claude(executable: &str, command: impl FnOnce() -> Option<String>) -> bool {
    let name = executable
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or_default()
        .to_lowercase();
    if matches!(name.as_str(), "claude" | "claude.exe") {
        return true;
    }
    if !matches!(name.as_str(), "node" | "node.exe") && !is_version(&name) {
        return false;
    }
    let line = command().unwrap_or_default().replace('\\', "/");
    let ends = |rest: &str| {
        rest.chars()
            .next()
            .is_none_or(|c| c.is_whitespace() || c == '"')
    };
    let script = line
        .match_indices("/@anthropic-ai/claude-code/cli.js")
        .any(|(i, m)| ends(&line[i + m.len()..]));
    script
        || line.match_indices("/claude/versions/").any(|(i, m)| {
            let rest = &line[i + m.len()..];
            let end = rest
                .find(|c: char| !c.is_ascii_digit() && c != '.')
                .unwrap_or(rest.len());
            is_version(&rest[..end]) && ends(&rest[end..])
        })
}

fn claude_pid(table: &ProcessTable, pid: u32) -> bool {
    // Windows 의 표에는 exe 이름이, POSIX 의 표에는 명령줄이 들어 있다.
    let exe = if cfg!(windows) {
        table.name(pid).map(str::to_owned)
    } else {
        proc::process_argv(pid).and_then(|a| a.into_iter().next())
    };
    exe.is_some_and(|e| is_claude(&e, || proc::command_line(pid)))
}

/// 물은 프로세스에서 이 패널의 셸까지 거슬러 올라가며 가장 가까운 Claude 를 찾는다. 셸에 닿지 못하면
/// 남의 패널이다.
pub fn find_run(caller: u32, shell: u32) -> Option<Who> {
    let table = ProcessTable::snapshot()?;
    let mut seen = HashSet::new();
    let mut run = None;
    let mut pid = caller;
    while table.contains(pid) && seen.insert(pid) {
        if pid == shell {
            return run;
        }
        if run.is_none() && claude_pid(&table, pid) {
            run = generation(pid).map(|generation| Who { pid, generation });
        }
        pid = table.parent(pid)?;
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn claude_is_told_from_its_name_or_command_line() {
        let is = |exe: &str, line: &str| is_claude(exe, || Some(line.into()));
        assert!(is("claude.exe", "") && is("/usr/bin/claude", "") && is("CLAUDE.EXE", ""));
        assert!(is(
            "node",
            "node /x/@anthropic-ai/claude-code/cli.js --resume"
        ));
        assert!(is(
            "node.exe",
            r#""C:\n\node.exe" "C:\x\@anthropic-ai\claude-code\cli.js""#
        ));
        assert!(is("2.1.175", "/h/.local/share/claude/versions/2.1.175"));
        assert!(!is("2.1.175", "/h/claude/versions/2.1.175x"));
        assert!(
            !is("node", "node /x/claude-code/cli.js") && !is("python", "claude") && !is("2.1", "")
        );
    }

    #[test]
    fn a_generation_is_stable_while_the_process_lives() {
        let me = std::process::id();
        assert_eq!(generation(me).unwrap().len(), 64);
        assert_eq!(generation(me), generation(me));
        // 이 시험의 조상에는 우리가 부른 셸이 없다.
        assert_eq!(find_run(me, u32::MAX), None);
    }
}

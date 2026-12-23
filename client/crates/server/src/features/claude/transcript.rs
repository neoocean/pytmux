//! 패널의 작업 폴더 → Claude 세션 기록 파일(정본 `transcript.py`).
//!
//! 폴더 이름 인코딩과 루트는 GUI 와 같은 `claude::discover` 한 벌을 쓴다. 정본의 토큰 합계
//! (`parse_line` · `sum_records`)는 부르는 곳이 없어 옮기지 않았다.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Component, Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub use claude::discover::{encode_project_dir as encode_project_name, home_dir, projects_dir};

/// 글자만으로 `.`·`..` 를 접는다(파이썬 `os.path.normpath`). 파일을 안 본다.
fn normalize(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => match out.components().next_back() {
                Some(Component::Normal(_)) => {
                    out.pop();
                }
                Some(Component::RootDir) => {}
                _ => out.push(".."),
            },
            other => out.push(other),
        }
    }
    if out.as_os_str().is_empty() { PathBuf::from(".") } else { out }
}

/// 앞의 `~` 를 홈으로 푼다.
pub(super) fn expand_home(path: &str) -> PathBuf {
    let rest = path.strip_prefix('~').filter(|r| r.is_empty() || r.starts_with(['/', '\\']));
    match (rest, home_dir()) {
        (Some(rest), Some(home)) => home.join(rest.trim_start_matches(['/', '\\'])),
        _ => PathBuf::from(path),
    }
}

fn absolute(path: &str) -> PathBuf {
    let full = expand_home(path);
    normalize(&std::path::absolute(&full).unwrap_or(full))
}

/// 이 작업 폴더의 기록 폴더.
pub fn project_dir_for(cwd: &str, root: &Path) -> PathBuf {
    root.join(encode_project_name(&absolute(cwd).to_string_lossy()))
}

#[cfg(windows)]
fn other_forms(path: &str) -> Vec<String> {
    use windows_sys::Win32::Storage::FileSystem::{GetLongPathNameW, GetShortPathNameW};
    let wide: Vec<u16> = path.encode_utf16().chain([0]).collect();
    let mut long = [0u16; 1024];
    let mut short = [0u16; 1024];
    // SAFETY: `wide` 는 NUL 로 끝나고, 두 버퍼의 길이를 그대로 넘긴다.
    let (n, m) = unsafe {
        (
            GetLongPathNameW(wide.as_ptr(), long.as_mut_ptr(), long.len() as u32),
            GetShortPathNameW(wide.as_ptr(), short.as_mut_ptr(), short.len() as u32),
        )
    };
    [(n, long), (m, short)]
        .iter()
        .filter(|(n, _)| (1..1024).contains(n))
        .map(|(n, buf)| String::from_utf16_lossy(&buf[..*n as usize]))
        .collect()
}

#[cfg(not(windows))]
fn other_forms(_path: &str) -> Vec<String> {
    Vec::new()
}

/// 공백 없는 같은 경로. 못 만들면 `None`.
pub fn without_space(path: &str) -> Option<String> {
    let bad = |p: &str| p.contains(char::is_whitespace);
    if bad(path) { other_forms(path).pop().filter(|p| !bad(p)) } else { Some(path.to_owned()) }
}

fn real_path(path: &str) -> Option<String> {
    let real = fs::canonicalize(path).ok()?.to_string_lossy().into_owned();
    Some(match real.strip_prefix(r"\\?\UNC\") {
        Some(rest) => format!(r"\\{rest}"),
        None => real.strip_prefix(r"\\?\").unwrap_or(&real).to_owned(),
    })
}

/// 같은 폴더의 다른 이름들(첫째가 원래 값): 심링크를 푼 것 · Windows 의 긴/짧은 8.3 경로.
///
/// Claude 는 자기 프로세스가 본 표기 그대로 기록 폴더를 만든다 — 하나만 찾으면 빈손이 된다.
pub fn cwd_variants(cwd: &str) -> Vec<String> {
    let mut out = vec![cwd.to_owned()];
    if !cwd.is_empty() && Path::new(cwd).exists() {
        for v in real_path(cwd).into_iter().chain(other_forms(cwd)) {
            if !v.is_empty() && !out.contains(&v) {
                out.push(v);
            }
        }
    }
    out
}

/// `path` 가 기록 루트 밑인가. 루트를 품기만 한 경로는 아니다.
pub fn under_projects_root(path: &Path, root: &Path) -> bool {
    let (p, root) = (normalize(path), normalize(root));
    p != root && p.starts_with(&root)
}

fn mtime(path: &Path) -> Option<SystemTime> {
    fs::metadata(path).and_then(|m| m.modified()).ok()
}

/// 수정 시각이 가장 늦은 것. 못 읽은 파일은 맨 뒤이고, 같으면 먼저 온 것이다.
fn newest(paths: impl IntoIterator<Item = PathBuf>) -> Option<PathBuf> {
    let mut best: Option<(Option<SystemTime>, PathBuf)> = None;
    for p in paths {
        let t = mtime(&p);
        if best.as_ref().is_none_or(|(b, _)| t > *b) {
            best = Some((t, p));
        }
    }
    best.map(|(_, p)| p)
}

fn records_in(dir: &Path) -> Vec<PathBuf> {
    let is_record = |name: &str| {
        let tail = name.len().checked_sub(6).and_then(|i| name.get(i..));
        let hit = tail.is_some_and(|t| if cfg!(windows) { t.eq_ignore_ascii_case(".jsonl") } else { t == ".jsonl" });
        hit && !name.starts_with('.')
    };
    let Ok(entries) = fs::read_dir(dir) else {
        return Vec::new();
    };
    entries.flatten().filter(|e| is_record(&e.file_name().to_string_lossy())).map(|e| e.path()).collect()
}

/// 폴더 안에서 가장 최근 기록.
pub fn newest_in_dir(dir: &Path) -> Option<PathBuf> {
    newest(records_in(dir))
}

/// 루트 전체에서 가장 최근 기록.
pub fn newest_transcript(root: &Path) -> Option<PathBuf> {
    let dirs = fs::read_dir(root).ok()?.flatten();
    newest(
        dirs.filter(|e| !e.file_name().to_string_lossy().starts_with('.'))
            .flat_map(|e| records_in(&e.path())),
    )
}

/// 패널의 기록 파일. `opened` 는 그 패널의 Claude 프로세스가 연 기록이다(모르면 빈 목록) —
/// 있으면 그것이 이기고, 없으면 작업 폴더의 여러 이름에서 가장 최근 것을 고른다.
pub fn find_transcript(opened: &[PathBuf], cwd: &str, root: &Path) -> Option<PathBuf> {
    if !opened.is_empty() {
        return newest(opened.iter().cloned());
    }
    if cwd.is_empty() {
        return None;
    }
    let dirs: Vec<PathBuf> = cwd_variants(cwd).iter().map(|c| project_dir_for(c, root)).collect();
    let mut seen = BTreeSet::new();
    newest(dirs.iter().filter(|d| seen.insert(d.as_path())).filter_map(|d| newest_in_dir(d)))
}

/// 그 셸의 Claude 가 지금 연 기록들. Windows 는 남의 핸들을 못 봐서 비어 있다.
///
/// 의도한 차이: 정본은 실행 파일 이름만 봐서 npm 으로 깐 Claude(`node …/claude/cli.js`)를 못 찾는다.
/// 여기는 명령줄 전체를 본다.
pub fn opened_by_claude(shell: u32, root: &Path) -> Vec<PathBuf> {
    if cfg!(windows) {
        return Vec::new();
    }
    let table = pty::proc::ProcessTable::snapshot().unwrap_or_default();
    let rows: Vec<_> = table.rows().map(|(pid, parent, name)| (pid, parent, name.to_owned())).collect();
    let mut files = claude_descendant(shell, &rows).map(pty::proc::open_files).unwrap_or_default();
    files.retain(|p| p.extension().is_some_and(|e| e == "jsonl") && under_projects_root(p, root));
    files
}

/// `shell` 의 자손 중 이름에 `claude` 가 든 가장 얕은 프로세스. 목록은 `(pid, 부모, 이름)` 이다.
pub fn claude_descendant(shell: u32, processes: &[(u32, u32, String)]) -> Option<u32> {
    let mut children: BTreeMap<u32, Vec<u32>> = BTreeMap::new();
    let mut names: BTreeMap<u32, &str> = BTreeMap::new();
    for (pid, parent, name) in processes {
        children.entry(*parent).or_default().push(*pid);
        names.insert(*pid, name);
    }
    let mut seen = BTreeSet::new();
    let mut frontier = vec![shell];
    while !frontier.is_empty() {
        let mut next = Vec::new();
        for ch in frontier.iter().filter_map(|p| children.get(p)).flatten() {
            if !seen.insert(*ch) {
                continue;
            }
            if names.get(ch).is_some_and(|n| n.to_lowercase().contains("claude")) {
                return Some(*ch);
            }
            next.push(*ch);
        }
        frontier = next;
    }
    None
}

/// 기록에 적힌 첫 작업 폴더.
pub fn read_cwd(path: &Path) -> Option<String> {
    let mut reader = BufReader::new(File::open(path).ok()?);
    let mut line = Vec::new();
    loop {
        line.clear();
        if reader.read_until(b'\n', &mut line).ok()? == 0 {
            return None;
        }
        let text = String::from_utf8_lossy(&line);
        if !text.contains("\"cwd\"") {
            continue;
        }
        let Ok(obj) = serde_json::from_str::<serde_json::Value>(&text) else { continue };
        if let Some(cwd) = obj.get("cwd").and_then(|c| c.as_str()).filter(|c| !c.is_empty()) {
            return Some(cwd.to_owned());
        }
    }
}

/// 최근 `window` 초 안에 갱신된 기록이 있으면 그 작업 폴더. `now` 는 epoch 초다.
pub fn recent_activity_cwd(window: f64, now: f64, root: &Path) -> Option<String> {
    let path = newest_transcript(root)?;
    let at = mtime(&path)?.duration_since(UNIX_EPOCH).ok()?.as_secs_f64();
    if now - at > window { None } else { read_cwd(&path) }
}

/// `offset` 뒤에 **완성된** 줄만 읽어 `(글, 새 offset)` 을 준다.
///
/// 쓰는 중인 마지막 줄은 남겨 두고, 파일이 줄었으면 처음부터 읽는다.
pub fn read_new_lines(path: &Path, offset: u64) -> std::io::Result<(String, u64)> {
    let mut file = File::open(path)?;
    let from = if file.metadata()?.len() < offset { 0 } else { offset };
    file.seek(SeekFrom::Start(from))?;
    let mut data = Vec::new();
    file.read_to_end(&mut data)?;
    data.truncate(data.iter().rposition(|b| *b == b'\n').map_or(0, |i| i + 1));
    Ok((String::from_utf8_lossy(&data).into_owned(), from + data.len() as u64))
}
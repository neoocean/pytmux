//! 디렉터리 나열·조상 사슬·재귀 찾기와 정본 클라용 회신(`nc_list`·`nc_found`).
//! 정본 `pytmuxlib/ncd/server.py`.

use std::collections::VecDeque;

use serde_json::{Value, json};

use super::fs::Fs;
use super::pypath::{self, rstrip_seps};
use super::pytext;

/// 찾기 한 번에 훑을 디렉터리 수.
const FIND_LIMIT: usize = 20_000;
/// 찾기의 깊이 상한.
const FIND_DEPTH: usize = 12;
/// 사슬의 깊이 상한.
const CHAIN_DEPTH: usize = 64;

fn sort_by_name(dirs: &mut [String], nt: bool) {
    dirs.sort_by_cached_key(|d| pypath::basename(rstrip_seps(d), nt).to_lowercase());
}

/// 직계 하위 **디렉터리**의 전체 경로(이름순 · 숨김 제외). 못 읽으면 빈 목록이다.
pub fn list_dirs(fs: &dyn Fs, path: &str) -> Vec<String> {
    let mut out: Vec<String> = fs
        .scan(path)
        .unwrap_or_default()
        .into_iter()
        .filter(|e| e.dir_followed && !e.name.starts_with('.'))
        .map(|e| e.path)
        .collect();
    sort_by_name(&mut out, fs.nt());
    out
}

/// 뿌리부터 `cwd` 까지(둘 다 포함).
fn ancestor_chain(fs: &dyn Fs, cwd: &str) -> Vec<String> {
    let mut out = vec![fs.abspath(cwd)];
    while let Some(last) = out.last() {
        let parent = pypath::dirname(last, fs.nt());
        if parent == *last {
            break;
        }
        out.push(parent);
    }
    out.reverse();
    out
}

/// 사슬을 `[경로, [직계 하위]]` 목록으로. 드라이브가 있으면 맨 앞에 합성 최상위(`""`)를 둔다.
///
/// 표기 차이(대소문자·구분자)는 같은 자리로 본다 — 셸이 준 cwd 와 디스크의 이름이 어긋나면
/// 같은 디렉터리가 두 줄로 나온다.
fn build_chain(fs: &dyn Fs, mut paths: Vec<String>, drives: Vec<String>) -> Vec<Value> {
    let nt = fs.nt();
    let same = |a: &str, b: &str| pypath::canon(a, nt) == pypath::canon(b, nt);
    let mut chain = Vec::new();
    if !drives.is_empty()
        && let Some(head) = paths.first_mut()
    {
        let mut tops = drives;
        match tops.iter().find(|d| same(d, head)) {
            Some(canon) => *head = canon.clone(),
            None => tops.push(head.clone()),
        }
        tops.sort();
        chain.push(json!(["", tops]));
    }
    for (i, path) in paths.iter().enumerate() {
        let mut dirs = list_dirs(fs, path);
        if let Some(next) = paths.get(i + 1)
            && !dirs.iter().any(|d| same(d, next))
        {
            dirs.push(next.clone()); // 숨김이라 빠진 길도 끊기지 않게
            sort_by_name(&mut dirs, nt);
        }
        chain.push(json!([path, dirs]));
    }
    chain
}

/// 찾은 자리의 조상들(`root` 부터 `target` 의 부모까지).
fn find_chain(nt: bool, root: &str, target: &str) -> Vec<String> {
    let root = pypath::normpath(root, nt);
    let mut parts = Vec::new();
    let mut p = target.to_owned();
    for _ in 0..CHAIN_DEPTH {
        parts.push(p.clone());
        if pypath::normpath(&p, nt) == root {
            break;
        }
        let parent = pypath::dirname(rstrip_seps(&p), nt);
        if parent.is_empty() || parent == p {
            break;
        }
        p = parent;
    }
    parts.reverse();
    parts.pop();
    parts
}

/// 이름에 `query` 가 든 디렉터리를 너비 우선으로 찾는다 → `(찾은 경로, 그 조상들)`.
///
/// 접두 일치 > 부분 일치, 같으면 얕고 짧은 경로. 링크는 안 따라간다.
pub fn find(fs: &dyn Fs, query: &str, root: Option<&str>) -> Option<(String, Vec<String>)> {
    let q = pytext::strip(query).to_lowercase();
    if q.is_empty() {
        return None;
    }
    let base = root
        .filter(|r| !r.is_empty())
        .map(|r| fs.abspath(&fs.expanduser(r)))
        .filter(|b| fs.is_dir(b))
        .unwrap_or_else(|| fs.top());
    let mut best: Option<((bool, usize, usize), String)> = None;
    let mut scanned = 0;
    let mut queue = VecDeque::from([(base.clone(), 0)]);
    while let Some((dir, depth)) = queue.pop_front().filter(|_| scanned < FIND_LIMIT) {
        for e in fs.scan(&dir).unwrap_or_default() {
            if !e.dir || e.name.starts_with('.') {
                continue;
            }
            scanned += 1;
            let name = e.name.to_lowercase();
            if name.contains(&q) {
                let score = (!name.starts_with(&q), depth, e.path.chars().count());
                if best.as_ref().is_none_or(|(b, _)| score < *b) {
                    best = Some((score, e.path.clone()));
                }
            }
            if depth < FIND_DEPTH {
                queue.push_back((e.path, depth + 1));
            }
            if scanned >= FIND_LIMIT {
                break;
            }
        }
    }
    let target = best?.1;
    let chain = find_chain(fs.nt(), &base, &target);
    Some((target, chain))
}

/// `request_nc_find{query, root}` 의 회신.
pub fn nc_found(fs: &dyn Fs, msg: &Value) -> Value {
    let query = msg.get("query").cloned().unwrap_or_else(|| "".into());
    let root = pytext::str_or_empty(msg.get("root"));
    let text = pytext::str_or_empty(Some(&query));
    let (target, chain) = match find(fs, &text, Some(&root)) {
        Some((target, dirs)) => {
            let chain = dirs.iter().map(|d| json!([d, list_dirs(fs, d)])).collect();
            (Value::String(target), chain)
        }
        None => (Value::Null, Vec::new()),
    };
    json!({"t": "nc_found", "query": query, "target": target, "chain": chain})
}

/// `request_nc_list{path}` 의 회신. `path` 가 있으면 그 자리의 직계 하위, 없으면 뿌리→`cwd` 사슬.
///
/// `cwd` = 활성 패널의 작업 디렉터리. 세션을 읽는 일이라 부른 쪽이 먼저 구해 온다.
pub fn nc_list(fs: &dyn Fs, cwd: Option<&str>, msg: &Value) -> Value {
    let path = pytext::str_or_empty(msg.get("path"));
    if !path.is_empty() {
        let root = fs.abspath(&fs.expanduser(&path));
        return json!({"t": "nc_list", "root": root, "path": root, "dirs": list_dirs(fs, &root)});
    }
    let cwd = cwd.filter(|c| !c.is_empty()).map(|c| fs.abspath(c));
    let paths = cwd.as_ref().map_or_else(|| vec![fs.top()], |c| ancestor_chain(fs, c));
    let drives = fs.drives();
    let root = if drives.is_empty() { paths.first().cloned().unwrap_or_default() } else { "".into() };
    // `nt` = `cd` 의 방언. 명령을 실행할 셸을 가진 것은 클라가 아니라 이 서버다.
    json!({"t": "nc_list", "root": root, "path": null, "cwd": cwd, "nt": fs.nt(),
           "chain": build_chain(fs, paths, drives)})
}

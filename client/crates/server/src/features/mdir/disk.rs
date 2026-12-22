//! 파일시스템 — 목록·보기·압축 목록·조작. 정본 `mdir/server.py`(+ 파이썬 `shutil`).
//!
//! ⚠ 전부 디스크를 만진다(큰 트리의 복사·삭제까지) — 코어는 서버 루프 밖에서 부른다.
//!
//! ⛔ 목적지의 심볼릭 링크는 **절대 따라가지 않는다**. 따라가면 남이 심은 `notes.txt → ~/.ssh/…` 하나로
//! 대상 디렉터리 밖에 쓰게 된다. 링크를 지우고 그 자리에 쓴다.

use std::fmt;
use std::fs::{self, File};
use std::io::{self, ErrorKind, Read};
use std::path::Path;

use serde_json::{Value, json};

use super::super::ncd::fs::is_symlink;
use super::super::ncd::pypath::{self, HOST_NT, join};
use super::super::ncd::pytext;
use super::archive::{self, Format};
use super::listing::{Entry, Packed};

/// 한 디렉터리의 표시 상한. 넘는 것은 자르고 `over` 로 알린다.
pub const MAX_ENTRIES: usize = 4000;
/// 뷰어가 한 번에 싣는 바이트.
const VIEW_LIMIT: u64 = 256 * 1024;

/// 정본의 예외 하나 — 와이어에는 `클래스: 글` 로 나간다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Fail {
    pub class: &'static str,
    pub text: String,
    /// `shutil.Error` 가 모은 `(원본, 대상, 까닭)`.
    parts: Vec<[String; 3]>,
}

impl fmt::Display for Fail {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "{}: {}", self.class, self.text)
    }
}

type Done<T = ()> = Result<T, Fail>;

impl Fail {
    pub fn new(class: &'static str, text: impl Into<String>) -> Self {
        Self { class, text: text.into(), parts: Vec::new() }
    }

    pub fn os(e: &io::Error, path: Option<&str>) -> Self {
        Self::new(class_of(e), pytext::os_error(e, path))
    }

    /// 두 경로를 다룬 조작(`rename`)의 오류.
    fn pair(e: &io::Error, from: &str, to: &str) -> Self {
        let text = format!("{}: {} -> {}", pytext::os_error(e, None), pytext::repr(from), pytext::repr(to));
        Self::new(class_of(e), text)
    }

    /// 파이썬 `open()` 의 오류 — Windows 에서도 C 런타임의 `Errno` 로 말한다.
    pub fn open(e: &io::Error, path: &str) -> Self {
        let class = class_of(e);
        let text = match class {
            "FileNotFoundError" => "[Errno 2] No such file or directory",
            "PermissionError" => "[Errno 13] Permission denied",
            _ => return Self::os(e, Some(path)),
        };
        Self::new(class, format!("{text}: {}", pytext::repr(path)))
    }

    /// 모은 실패들. 하나도 없으면 성공이다.
    fn gather(parts: Vec<[String; 3]>) -> Done {
        if parts.is_empty() {
            return Ok(());
        }
        let row = |p: &[String; 3]| {
            format!("({}, {}, {})", pytext::repr(&p[0]), pytext::repr(&p[1]), pytext::repr(&p[2]))
        };
        let text = format!("[{}]", parts.iter().map(row).collect::<Vec<_>>().join(", "));
        Err(Self { class: "Error", text, parts })
    }
}

/// `OSError` 의 어느 하위 클래스인가.
fn class_of(e: &io::Error) -> &'static str {
    // 파이썬은 WinError 를 C 런타임의 errno 로 바꾼 뒤 고른다 — 공유 위반·잠김도 «권한» 이다.
    let denied = HOST_NT && matches!(e.raw_os_error(), Some(5 | 16 | 19..=36 | 65 | 82 | 83 | 108 | 132 | 158 | 167));
    match e.kind() {
        _ if denied => "PermissionError",
        ErrorKind::PermissionDenied => "PermissionError",
        ErrorKind::NotFound => "FileNotFoundError",
        ErrorKind::AlreadyExists => "FileExistsError",
        ErrorKind::NotADirectory => "NotADirectoryError",
        ErrorKind::IsADirectory => "IsADirectoryError",
        ErrorKind::Interrupted => "InterruptedError",
        ErrorKind::TimedOut => "TimeoutError",
        _ => "OSError",
    }
}

fn is_dir(path: &str) -> bool {
    Path::new(path).is_dir()
}

fn is_link(path: &str) -> bool {
    is_symlink(Path::new(path))
}

/// 링크를 따라가지 않는 «있는가»(끊어진 링크도 있는 것이다).
fn lexists(path: &str) -> bool {
    fs::symlink_metadata(path).is_ok()
}

/// 사용자가 적은 경로를 절대 경로로.
pub fn resolve(path: &str) -> String {
    pypath::abspath(&pypath::expanduser(path))
}

/// 볼륨의 `(남은, 전체)` 바이트. 못 재면 `(0, 0)` — 전체가 0 이면 «모른다» 다.
pub fn disk_usage(path: &str) -> (i64, i64) {
    usage(path).unwrap_or((0, 0))
}

#[cfg(windows)]
fn usage(path: &str) -> Option<(i64, i64)> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    let wide: Vec<u16> = Path::new(path).as_os_str().encode_wide().chain([0]).collect();
    let (mut total, mut free) = (0u64, 0u64);
    // SAFETY: `wide` 는 NUL 로 끝나고, 두 출력은 호출 동안 살아 있는 u64 다(첫 출력은 안 받는다).
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), std::ptr::null_mut(), &mut total, &mut free) };
    (ok != 0).then_some((i64::try_from(free).ok()?, i64::try_from(total).ok()?))
}

#[cfg(unix)]
fn usage(path: &str) -> Option<(i64, i64)> {
    let c = std::ffi::CString::new(path).ok()?;
    // SAFETY: `c` 는 NUL 로 끝나고 `st` 는 0 이 유효한 평범한 구조체다.
    let st = unsafe {
        let mut st: libc::statvfs = std::mem::zeroed();
        if libc::statvfs(c.as_ptr(), &mut st) != 0 {
            return None;
        }
        st
    };
    let size = st.f_frsize as i64;
    Some((size.checked_mul(st.f_bavail as i64)?, size.checked_mul(st.f_blocks as i64)?))
}

/// 디렉터리 하나를 읽은 것. 디렉터리째 못 읽으면 `err` 만 찬다.
#[derive(Clone, Debug, Default)]
pub struct Listing {
    pub entries: Vec<Entry>,
    pub err: Option<String>,
    pub over: bool,
}

/// `path` 의 직계 항목(OS 가 준 차례). 속성을 못 읽은 항목은 건너뛴다.
pub fn list_entries(path: &str, limit: usize) -> Listing {
    let fail = |e: io::Error| Listing { err: Some(Fail::os(&e, Some(path)).to_string()), ..Listing::default() };
    let mut out = Listing::default();
    let read = match fs::read_dir(path) {
        Ok(read) => read,
        Err(e) => return fail(e),
    };
    for entry in read {
        let entry = match entry {
            Ok(entry) => entry,
            Err(e) => return fail(e),
        };
        let Ok(meta) = entry.metadata() else { continue };
        let name = entry.file_name().to_string_lossy().into_owned();
        let dir = if meta.file_type().is_symlink() { entry.path().is_dir() } else { meta.is_dir() };
        let flags = flags(&meta);
        out.entries.push(Entry {
            hidden: name.starts_with('.') || flags.hidden,
            name,
            dir,
            size: if dir { 0 } else { i64::try_from(meta.len()).unwrap_or(i64::MAX) },
            mtime: mtime(&meta),
            readonly: flags.readonly,
            exec: flags.exec && !dir,
        });
        if out.entries.len() >= limit {
            out.over = true;
            break;
        }
    }
    out
}

struct Flags {
    hidden: bool,
    readonly: bool,
    exec: bool,
}

#[cfg(windows)]
fn flags(meta: &fs::Metadata) -> Flags {
    use std::os::windows::fs::MetadataExt;
    let attrs = meta.file_attributes();
    // Windows 에는 실행 비트가 없다 — 정본도 목록에서는 늘 거짓이다(색은 확장자가 정한다).
    Flags { hidden: attrs & 2 != 0, readonly: attrs & 1 != 0, exec: false }
}

#[cfg(unix)]
fn flags(meta: &fs::Metadata) -> Flags {
    use std::os::unix::fs::PermissionsExt;
    let mode = meta.permissions().mode();
    Flags { hidden: false, readonly: mode & 0o200 == 0, exec: mode & 0o100 != 0 && meta.is_file() }
}

/// 고친 시각(에폭 초 · 0 쪽으로 자른다).
fn mtime(meta: &fs::Metadata) -> i64 {
    let Ok(at) = meta.modified() else { return 0 };
    match at.duration_since(std::time::UNIX_EPOCH) {
        Ok(d) => d.as_secs() as i64,
        Err(e) => -(e.duration().as_secs() as i64),
    }
}

/// `t: mdir_list`. `disk`·`drives` 는 [`super::Host`] 가 준다.
pub fn list_msg(base: &str, host: &super::Host) -> Value {
    if !is_dir(base) {
        return json!({"t": "mdir_list", "path": base, "entries": [], "drives": [], "free": 0,
                      "total": 0, "nt": HOST_NT, "over": false, "err": "not a directory"});
    }
    let got = list_entries(base, MAX_ENTRIES);
    let (free, total) = (host.disk)(base);
    json!({
        "t": "mdir_list", "path": base,
        "entries": got.entries.iter().map(Entry::wire).collect::<Vec<_>>(),
        "drives": (host.drives)(), "free": free, "total": total, "nt": HOST_NT,
        "over": got.over, "err": got.err,
    })
}

/// 보통 파일인가 — FIFO·장치를 열면 그 스레드가 영영 안 돌아온다.
fn regular(path: &str) -> Done<Option<u64>> {
    let meta = fs::metadata(path).map_err(|e| Fail::os(&e, Some(path)))?;
    Ok(meta.is_file().then(|| meta.len()))
}

/// 뷰어가 읽은 것.
#[derive(Clone, Debug, Default)]
pub struct View {
    path: String,
    size: u64,
    pub truncated: bool,
    pub binary: bool,
    pub text: String,
    pub err: Option<String>,
}

impl View {
    pub fn wire(&self) -> Value {
        json!({"t": "mdir_view", "path": self.path, "size": self.size, "truncated": self.truncated,
               "binary": self.binary, "text": self.text, "err": self.err})
    }
}

/// 파일의 앞부분. 첫 8KB 에 NUL 이 있으면 이진 파일로 보고 본문을 안 싣는다.
pub fn view(path: &str) -> View {
    let path = resolve(path);
    let read = || -> Done<Option<(u64, Vec<u8>)>> {
        let Some(size) = regular(&path)? else { return Ok(None) };
        let mut head = Vec::new();
        let file = File::open(&path).map_err(|e| Fail::open(&e, &path))?;
        file.take(VIEW_LIMIT).read_to_end(&mut head).map_err(|e| Fail::os(&e, None))?;
        Ok(Some((size, head)))
    };
    match read() {
        Err(e) => View { err: Some(e.to_string()), path, ..View::default() },
        Ok(None) => View { binary: true, err: Some("not_regular_file".into()), path, ..View::default() },
        Ok(Some((size, head))) if head.iter().take(8192).any(|&b| b == 0) => {
            View { size, binary: true, path, ..View::default() }
        }
        Ok(Some((size, head))) => View {
            size,
            truncated: size > head.len() as u64,
            text: String::from_utf8_lossy(&head).into_owned(),
            path,
            ..View::default()
        },
    }
}

/// 압축 안의 목록 — `(절대 경로, 목록)`. 오류는 글 그대로다(`arc_unsupported` 만 클라가 번역한다).
pub fn archive(path: &str) -> (String, Result<Vec<Packed>, String>) {
    let path = resolve(path);
    let read = || {
        // 형식을 먼저 본다 — 못 여는 확장자는 파일이 없어도 같은 답이다.
        let format = Format::of(&path).ok_or("arc_unsupported")?;
        regular(&path).map_err(|e| e.to_string())?.ok_or("not_regular_file")?;
        archive::list(&path, format).map_err(|e| e.to_string())?.ok_or_else(|| "arc_unsupported".to_owned())
    };
    let got = read();
    (path, got)
}

/// `t: mdir_arc`.
pub fn archive_msg(path: &str) -> Value {
    let (path, got) = archive(path);
    let (entries, err) = match got {
        Ok(list) => (list, None),
        Err(e) => (Vec::new(), Some(e)),
    };
    let rows: Vec<Value> = entries.iter().map(|e| json!({"n": e.name, "d": e.dir, "s": e.size})).collect();
    json!({"t": "mdir_arc", "path": path, "entries": rows, "err": err})
}

// ---- 조작 ----

/// 조작 하나의 결과. `conflicts` 가 차 있으면 **아무것도 하지 않았다**.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Report {
    pub op: String,
    pub done: i64,
    /// `(이름, 까닭)` — 까닭은 코드(`same`·`exists`…)이거나 `클래스: 글` 이다.
    pub failed: Vec<(String, String)>,
    pub conflicts: Vec<String>,
}

impl Report {
    pub fn wire(&self) -> Value {
        json!({"t": "mdir_result", "op": self.op, "done": self.done, "failed": self.failed,
               "conflicts": self.conflicts})
    }

    fn refuse(mut self, name: &str, why: &str) -> Self {
        self.failed = vec![(name.to_owned(), why.to_owned())];
        self
    }
}

/// 조작 하나의 주문.
#[derive(Clone, Debug, Default)]
pub struct Order {
    pub op: String,
    pub src: Vec<String>,
    /// 복사·이동 = 디렉터리, 개명·생성 = 새 이름.
    pub dst: String,
    /// 생성이 기댈 디렉터리.
    pub base: String,
    /// `ask`(기본) · `all` · `skip`.
    pub overwrite: String,
}

impl Order {
    pub fn from_wire(msg: &Value) -> Self {
        let text = |k: &str| pytext::str_or_empty(msg.get(k));
        let src = msg["src"].as_array().map(|a| a.iter().map(pytext::str_of).collect());
        Self {
            op: text("op"),
            src: src.unwrap_or_default(),
            dst: text("dst"),
            base: text("base"),
            overwrite: text("overwrite"),
        }
    }
}

/// 마지막 이름. 뿌리면 경로 그대로다.
pub fn leaf(path: &str) -> &str {
    let name = pypath::basename(pypath::rstrip_seps(path), HOST_NT);
    if name.is_empty() { path } else { name }
}

/// `/` 나 드라이브 뿌리인가 — 지우거나 옮기지 않는다.
pub fn is_root(path: &str) -> bool {
    let q = pypath::rstrip_seps(path);
    q.is_empty() || (q.chars().count() == 2 && q.ends_with(':'))
}

/// `child` 가 `parent` 자신이거나 그 아래인가.
fn inside(child: &str, parent: &str) -> bool {
    let (c, p) = (pypath::canon(child, HOST_NT), pypath::canon(parent, HOST_NT));
    c == p || c.strip_prefix(&p).is_some_and(|rest| rest.starts_with(pypath::sep(HOST_NT)))
}

/// 조작을 한다. 항목 하나가 실패해도 나머지는 계속한다.
pub fn run(order: &Order) -> Report {
    let out = Report { op: order.op.clone(), ..Report::default() };
    match order.op.as_str() {
        "copy" | "move" => transfer(order, out),
        "delete" => delete(order, out),
        "rename" | "mkdir" => name_one(order, out),
        op => Report { op: if op.is_empty() { "?".into() } else { op.to_owned() }, ..out }.refuse("", "bad_op"),
    }
}

/// 복사·이동. 겹치는 이름이 하나라도 있는데 어떻게 할지 안 정했으면 하지 않고 되묻는다 — 절반만
/// 하고 물으면 다시 부를 때 이미 옮긴 것이 «원본 없음» 이 된다.
fn transfer(order: &Order, mut out: Report) -> Report {
    if order.dst.is_empty() {
        return out.refuse("", "no_dst");
    }
    let moving = order.op == "move";
    let dir = resolve(&order.dst);
    if !is_dir(&dir) {
        return out.refuse(&dir, "dst_not_dir");
    }
    let mut pairs = Vec::new();
    let mut conflicts = Vec::new();
    for s in &order.src {
        let name = leaf(s).to_owned();
        let target = join(&dir, &name, HOST_NT);
        let why = if !Path::new(s).exists() && !is_link(s) {
            "no_src"
        } else if moving && is_root(s) {
            "root"
        } else if is_dir(s) && inside(&dir, s) {
            "into_self"
        } else if pypath::canon(&target, HOST_NT) == pypath::canon(s, HOST_NT) {
            "same"
        } else {
            if lexists(&target) {
                conflicts.push(name);
            }
            pairs.push((s.as_str(), target));
            continue;
        };
        out.failed.push((name, why.into()));
    }
    if !conflicts.is_empty() && matches!(order.overwrite.as_str(), "" | "ask") {
        out.conflicts = conflicts;
        return out;
    }
    for (s, target) in pairs {
        if order.overwrite == "skip" && lexists(&target) {
            continue;
        }
        match put(s, &target, moving) {
            Ok(true) => out.done += 1,
            Ok(false) => out.failed.push((leaf(s).to_owned(), "dir_overwrite".into())),
            Err(e) => out.failed.push((leaf(s).to_owned(), e.to_string())),
        }
    }
    out
}

/// 하나를 옮긴다. `Ok(false)` = 디렉터리가 끼어 덮어쓰지 않았다.
fn put(s: &str, target: &str, moving: bool) -> Done<bool> {
    if is_link(target) {
        unlink(target)?;
    }
    let exists = lexists(target);
    if moving {
        if !exists {
            return relocate(s, target).map(|()| true);
        }
        if is_dir(s) || is_dir(target) {
            return Ok(false);
        }
        return fs::rename(s, target).map(|()| true).map_err(|e| Fail::pair(&e, s, target));
    }
    if is_dir(s) && !is_link(s) {
        if exists { merge(s, target)? } else { copy_tree(s, target)? }
    } else if exists && is_dir(target) {
        // 그대로 복사하면 그 **안에** 들어가 버린다 — 고른 것은 «대체» 다.
        return Ok(false);
    } else {
        copy_file(s, target)?;
    }
    Ok(true)
}

fn delete(order: &Order, mut out: Report) -> Report {
    for s in &order.src {
        let name = leaf(s).to_owned();
        if is_root(s) {
            out.failed.push((name, "root".into()));
            continue;
        }
        match if is_dir(s) && !is_link(s) { remove_tree(s) } else { unlink(s) } {
            Ok(()) => out.done += 1,
            Err(e) => out.failed.push((name, e.to_string())),
        }
    }
    out
}

/// 개명·생성.
fn name_one(order: &Order, mut out: Report) -> Report {
    let name = pytext::strip(&order.dst);
    if matches!(name, "" | "." | "..") || name.contains(['/', '\\', '\0']) {
        return out.refuse(name, "bad_name");
    }
    let got = if order.op == "mkdir" {
        let root = resolve(&order.base);
        if !is_dir(&root) {
            return out.refuse(name, "dst_not_dir");
        }
        let path = join(&root, name, HOST_NT);
        fs::create_dir(&path).map_err(|e| Fail::os(&e, Some(&path)))
    } else {
        let src = order.src.first().map_or("", String::as_str);
        let dir = pypath::dirname(pypath::rstrip_seps(src), HOST_NT);
        let target = join(&dir, name, HOST_NT);
        // 링크 자체를 본다 — 끊어진 링크를 «없음» 으로 보면 말없이 대체한다.
        if lexists(&target) {
            return out.refuse(name, "exists");
        }
        fs::rename(src, &target).map_err(|e| Fail::pair(&e, src, &target))
    };
    match got {
        Ok(()) => out.done = 1,
        Err(e) if e.class == "FileExistsError" => out.failed.push((name.to_owned(), "exists".into())),
        Err(e) => out.failed.push((name.to_owned(), e.to_string())),
    }
    out
}

/// 파일이나 링크 하나를 지운다(가리킨 곳은 그대로다). 디렉터리는 못 지운다.
fn unlink(path: &str) -> Done {
    let fail = |e: io::Error| Fail::os(&e, Some(path));
    #[cfg(windows)]
    {
        use std::os::windows::fs::FileTypeExt;
        let meta = fs::symlink_metadata(path).map_err(fail)?;
        if meta.file_type().is_symlink_dir() {
            return fs::remove_dir(path).map_err(fail);
        }
        // Rust 의 지우기는 읽기 전용도 지울 수 있다. 정본은 거절한다.
        if meta.permissions().readonly() {
            return Err(fail(io::Error::from_raw_os_error(5)));
        }
    }
    fs::remove_file(path).map_err(fail)
}

/// 디렉터리째 지운다. 링크·정션은 들어가지 않고 그것만 걷는다. 첫 실패에서 멈춘다.
fn remove_tree(path: &str) -> Done {
    // Rust 의 `is_symlink` 는 정션에도 참이다 — 여기서는 그것이 맞다(정본도 둘 다 거절한다).
    if fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_symlink()) {
        return Err(Fail::new("OSError", "Cannot call rmtree on a symbolic link"));
    }
    remove_inside(path)
}

// 유닉스의 표준 라이브러리는 fd 를 쥐고 내려가 도중에 링크로 바꿔치기해도 안 따라간다(정본과 같다).
#[cfg(unix)]
fn remove_inside(path: &str) -> Done {
    fs::remove_dir_all(path).map_err(|e| Fail::os(&e, Some(path)))
}

// Windows 의 `remove_dir_all` 은 읽기 전용까지 지운다 — 정본은 거기서 멈춘다.
#[cfg(windows)]
fn remove_inside(path: &str) -> Done {
    let fail = |e: io::Error| Fail::os(&e, Some(path));
    for entry in fs::read_dir(path).map_err(fail)? {
        let entry = entry.map_err(fail)?;
        let child = join(path, &entry.file_name().to_string_lossy(), HOST_NT);
        let kind = entry.file_type().map_err(fail)?;
        if kind.is_dir() { remove_inside(&child)? } else { unlink(&child)? }
    }
    fs::remove_dir(path).map_err(fail)
}

/// 링크를 링크로 옮겨 적는다.
fn copy_link(s: &str, target: &str) -> Done {
    let to = fs::read_link(s).map_err(|e| Fail::os(&e, Some(s)))?;
    #[cfg(windows)]
    let made = if is_dir(s) {
        std::os::windows::fs::symlink_dir(&to, target)
    } else {
        std::os::windows::fs::symlink_file(&to, target)
    };
    #[cfg(unix)]
    let made = std::os::unix::fs::symlink(&to, target);
    made.map_err(|e| Fail::pair(&e, &to.to_string_lossy(), target))
}

/// 파일 하나를 시각·속성까지 복사한다(`shutil.copy2` · 링크는 링크로).
fn copy_file(s: &str, target: &str) -> Done {
    if is_link(s) {
        return copy_link(s, target);
    }
    #[cfg(windows)]
    {
        // 시각까지 옮기는 `CopyFileEx` 그것이다. 거절당하면 정본은 손으로 다시 열어 본다 — 그 글로 말한다.
        fs::copy(s, target).map(drop).map_err(|e| match e.raw_os_error() {
            Some(5) => Fail::open(&e, if File::open(s).is_ok() { target } else { s }),
            _ => Fail::os(&e, None),
        })
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let from = fs::metadata(s).map_err(|e| Fail::open(&e, s))?;
        // 자기 자신에 쓰면 내용이 사라지고, FIFO·장치는 읽기가 안 끝난다.
        if fs::metadata(target).is_ok_and(|to| (to.dev(), to.ino()) == (from.dev(), from.ino())) {
            let text = format!("{} and {} are the same file", pytext::repr(s), pytext::repr(target));
            return Err(Fail::new("SameFileError", text));
        }
        if !from.is_file() {
            return Err(Fail::new("SpecialFileError", format!("`{s}` is a named pipe")));
        }
        fs::copy(s, target).map_err(|e| Fail::open(&e, target))?;
        copy_stat(s, target).map_err(|e| Fail::os(&e, Some(target)))
    }
}

/// 시각과 권한.
#[cfg(unix)]
fn copy_stat(s: &str, target: &str) -> io::Result<()> {
    use std::os::unix::fs::MetadataExt;
    let from = fs::metadata(s)?;
    let c = std::ffi::CString::new(target)?;
    let at = |sec: i64, nsec: i64| libc::timespec { tv_sec: sec as _, tv_nsec: nsec as _ };
    let times = [at(from.atime(), from.atime_nsec()), at(from.mtime(), from.mtime_nsec())];
    // SAFETY: 경로는 NUL 로 끝나고 `times` 는 이 호출이 읽는 두 칸이다.
    if unsafe { libc::utimensat(libc::AT_FDCWD, c.as_ptr(), times.as_ptr(), 0) } != 0 {
        return Err(io::Error::last_os_error());
    }
    fs::set_permissions(target, from.permissions())
}

#[cfg(windows)]
fn copy_stat(s: &str, target: &str) -> io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_BACKUP_SEMANTICS, FILE_WRITE_ATTRIBUTES};
    let from = fs::metadata(s)?;
    let times = fs::FileTimes::new().set_accessed(from.accessed()?).set_modified(from.modified()?);
    // 디렉터리는 이 플래그가 있어야 열린다.
    fs::OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS)
        .open(target)?
        .set_times(times)?;
    fs::set_permissions(target, from.permissions())
}

/// 새 자리에 디렉터리째 복사한다. 항목 하나가 실패해도 끝까지 가고, 실패를 모아 돌려준다.
fn copy_tree(s: &str, target: &str) -> Done {
    let fail = |e: io::Error| Fail::os(&e, Some(s));
    let names: Vec<_> = fs::read_dir(s).and_then(Iterator::collect).map_err(fail)?;
    fs::create_dir(target).map_err(|e| Fail::os(&e, Some(target)))?;
    let mut parts = Vec::new();
    for entry in names {
        let name = entry.file_name().to_string_lossy().into_owned();
        let (from, to) = (join(s, &name, HOST_NT), join(target, &name, HOST_NT));
        let got = if !is_link(&from) && is_dir(&from) { copy_tree(&from, &to) } else { copy_file(&from, &to) };
        match got {
            Ok(()) => {}
            Err(e) if !e.parts.is_empty() => parts.extend(e.parts),
            Err(e) => parts.push([from, to, e.text]),
        }
    }
    if let Err(e) = copy_stat(s, target)
        && !HOST_NT
    {
        parts.push([s.to_owned(), target.to_owned(), pytext::os_error(&e, Some(target))]);
    }
    Fail::gather(parts)
}

/// 이미 있는 디렉터리 위로 겹쳐 복사한다. 매 단계에서 대상 쪽 링크를 걷고 쓰며, 파일과 디렉터리가
/// 부딪치면 조용히 겹치지 않고 실패한다.
fn merge(s: &str, target: &str) -> Done {
    if is_link(target) {
        unlink(target)?;
    }
    if !lexists(target) {
        fs::create_dir(target).map_err(|e| Fail::os(&e, Some(target)))?;
    } else if !is_dir(target) {
        let text = format!("[Errno 20] 대상이 디렉터리가 아님: {}", pytext::repr(target));
        return Err(Fail::new("NotADirectoryError", text));
    }
    let names: Vec<_> =
        fs::read_dir(s).and_then(Iterator::collect).map_err(|e| Fail::os(&e, Some(s)))?;
    for entry in names {
        let name = entry.file_name().to_string_lossy().into_owned();
        let (from, to) = (join(s, &name, HOST_NT), join(target, &name, HOST_NT));
        let link = is_link(&from);
        if !link && is_dir(&from) {
            merge(&from, &to)?;
            continue;
        }
        if is_dir(&to) && !is_link(&to) {
            let why = if link { "디렉터리를 링크로 대체 불가" } else { "파일을 디렉터리 위로 덮어쓸 수 없음" };
            return Err(Fail::new("IsADirectoryError", format!("[Errno 21] {why}: {}", pytext::repr(&to))));
        }
        // 링크를 놓을 자리는 비우고, 파일을 놓을 자리는 링크만 걷는다(파일은 덮어쓴다).
        if lexists(&to) && (link || is_link(&to)) {
            unlink(&to)?;
        }
        copy_file(&from, &to)?;
    }
    let _ = copy_stat(s, target);
    Ok(())
}

/// 빈 자리로 옮긴다. 다른 볼륨이면 복사하고 지운다.
fn relocate(s: &str, target: &str) -> Done {
    if fs::rename(s, target).is_ok() {
        return Ok(());
    }
    if is_dir(s) && !is_link(s) {
        copy_tree(s, target)?;
        return remove_tree(s);
    }
    copy_file(s, target)?;
    unlink(s)
}

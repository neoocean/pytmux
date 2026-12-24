//! 정본의 `os.path`(= `ntpath`·`posixpath`) 가운데 기능이 쓰는 것.
//!
//! 경로는 글자다: 정본은 경로를 문자열로 다루고 그 문자열이 그대로 와이어에 실린다. `std::path`
//! 는 정규화 규칙이 달라(`a//b`, `..`, 드라이브만 있는 경로) 같은 글자가 안 나온다.
//! 함수마다 `nt` 를 받는다 — Windows 판정을 다른 OS 에서도 재려는 것이다(정본의 `_pathmod` 와 같은 까닭).

/// 이 서버가 도는 OS 의 갈래.
pub const HOST_NT: bool = cfg!(windows);

/// 이 갈래의 구분자(`os.sep`).
pub fn sep(nt: bool) -> char {
    if nt { '\\' } else { '/' }
}

fn is_sep(c: char, nt: bool) -> bool {
    c == '/' || (nt && c == '\\')
}

/// `ntpath.splitroot` / `posixpath.splitroot` — `(드라이브, 뿌리, 나머지)`.
pub fn splitroot(p: &str, nt: bool) -> (&str, &str, &str) {
    if !nt {
        let slashes = p.len() - p.trim_start_matches('/').len();
        let root = if slashes == 2 { 2 } else { slashes.min(1) };
        return ("", &p[..root], &p[root..]);
    }
    let norm = p.replace('/', "\\");
    if norm.starts_with("\\\\") {
        // UNC(`\\서버\공유`)와 장치(`\\?\…`) 드라이브.
        let unc = norm.get(..8).is_some_and(|h| h.eq_ignore_ascii_case("\\\\?\\UNC\\"));
        let start = if unc { 8 } else { 2 };
        let Some(i) = norm[start..].find('\\').map(|i| i + start) else { return (p, "", "") };
        let Some(j) = norm[i + 1..].find('\\').map(|j| j + i + 1) else { return (p, "", "") };
        return (&p[..j], &p[j..j + 1], &p[j + 1..]);
    }
    if norm.starts_with('\\') {
        return ("", &p[..1], &p[1..]);
    }
    let Some(first) = norm.chars().next() else { return ("", "", p) };
    let colon = first.len_utf8();
    if !norm[colon..].starts_with(':') {
        return ("", "", p);
    }
    let drive = colon + 1;
    if norm[drive..].starts_with('\\') {
        (&p[..drive], &p[drive..drive + 1], &p[drive + 1..])
    } else {
        (&p[..drive], "", &p[drive..])
    }
}

/// `os.path.splitdrive(p)[0]`.
pub fn drive(p: &str, nt: bool) -> &str {
    if nt { splitroot(p, true).0 } else { "" }
}

/// `os.path.isabs`(3.12) — 드라이브 없는 `\a` 도 절대로 친다.
fn isabs(p: &str, nt: bool) -> bool {
    if !nt {
        return p.starts_with('/');
    }
    let (d, r, _) = splitroot(p, true);
    !r.is_empty() || d.starts_with("\\\\") || d.starts_with("//")
}

/// `os.path.normpath`.
pub fn normpath(p: &str, nt: bool) -> String {
    if p.is_empty() {
        return ".".into();
    }
    let owned;
    let p = if nt {
        owned = p.replace('/', "\\");
        &owned[..]
    } else {
        p
    };
    let (drive, root, rest) = splitroot(p, nt);
    let mut comps: Vec<&str> = Vec::new();
    for c in rest.split(sep(nt)) {
        match c {
            "" | "." => {}
            ".." => match comps.last() {
                Some(&last) if last != ".." => {
                    comps.pop();
                }
                None if !root.is_empty() => {}
                _ => comps.push(".."),
            },
            c => comps.push(c),
        }
    }
    let mut out = format!("{drive}{root}{}", comps.join(&sep(nt).to_string()));
    if out.is_empty() {
        out.push('.');
    }
    out
}

/// `os.path.normcase` — Windows 는 소문자 + `/`→`\`, 그 밖은 그대로.
///
/// 정본은 `LCMapStringEx` 라 글자 하나가 하나로 간다. 둘로 늘어나는 글자(`İ`)는 그대로 둔다.
///
/// `nt` 의 답은 어느 OS 에서 물어도 **Windows 서버의 답**이다. CPython 의 `ntpath.normcase` 는
/// Windows 밖에서 `str.lower()` 로 흉내를 내는데(`İ` → `i̇` · 낱말 끝의 `Σ` → `ς`), 그것은 어느
/// 서버도 내지 않는 값이라 따르지 않는다 — POSIX 서버의 정본은 `posixpath` 라 위의 «그대로» 다.
pub fn normcase(p: &str, nt: bool) -> String {
    if !nt {
        return p.to_owned();
    }
    p.chars()
        .map(|c| {
            if c == '/' {
                return '\\';
            }
            let mut low = c.to_lowercase();
            match (low.next(), low.next()) {
                (Some(l), None) => l,
                _ => c,
            }
        })
        .collect()
}

/// `normcase(normpath(p))` — 같은 자리를 가리키는 두 표기를 한 글자로 만든다.
pub fn canon(p: &str, nt: bool) -> String {
    normcase(&normpath(p, nt), nt)
}

fn split(p: &str, nt: bool) -> (String, &str) {
    if !nt {
        let i = p.rfind('/').map_or(0, |i| i + 1);
        let head = &p[..i];
        let trimmed = head.trim_end_matches('/');
        let head = if trimmed.is_empty() { head } else { trimmed };
        return (head.to_owned(), &p[i..]);
    }
    let (d, r, rest) = splitroot(p, true);
    let i = rest.rfind(['/', '\\']).map_or(0, |i| i + 1);
    let head = rest[..i].trim_end_matches(['/', '\\']);
    (format!("{d}{r}{head}"), &rest[i..])
}

/// `os.path.basename`.
pub fn basename(p: &str, nt: bool) -> &str {
    split(p, nt).1
}

/// `os.path.dirname`.
pub fn dirname(p: &str, nt: bool) -> String {
    split(p, nt).0
}

/// `os.path.join(a, b)`.
pub fn join(a: &str, b: &str, nt: bool) -> String {
    if !nt {
        if b.starts_with('/') {
            return b.to_owned();
        }
        let gap = if a.is_empty() || a.ends_with('/') { "" } else { "/" };
        return format!("{a}{gap}{b}");
    }
    let (ad, ar, ap) = splitroot(a, true);
    let (bd, br, bp) = splitroot(b, true);
    if !br.is_empty() {
        let d = if !bd.is_empty() || ad.is_empty() { bd } else { ad };
        return finish_join(d, br, bp.to_owned());
    }
    let mut d = ad;
    if !bd.is_empty() && bd != ad {
        if bd.to_lowercase() != ad.to_lowercase() {
            return finish_join(bd, br, bp.to_owned());
        }
        d = bd;
    }
    let gap = if ap.is_empty() || ap.ends_with(['/', '\\']) { "" } else { "\\" };
    finish_join(d, ar, format!("{ap}{gap}{bp}"))
}

fn finish_join(drive: &str, root: &str, path: String) -> String {
    let gap = if !path.is_empty()
        && root.is_empty()
        && !drive.is_empty()
        && !drive.ends_with([':', '/', '\\'])
    {
        "\\"
    } else {
        ""
    };
    format!("{drive}{root}{gap}{path}")
}

/// `os.path.abspath` — `cwd` 는 상대 경로가 기댈 자리다(글자만 본다).
pub fn abspath_from(p: &str, cwd: &str, nt: bool) -> String {
    if isabs(p, nt) && (!nt || !drive(p, true).is_empty()) {
        normpath(p, nt)
    } else {
        normpath(&join(cwd, p, nt), nt)
    }
}

/// 이 상자에서의 `os.path.abspath`.
pub fn abspath(p: &str) -> String {
    let norm = normpath(p, HOST_NT);
    // Windows 의 `std::path::absolute` 는 정본이 부르는 `GetFullPathNameW` 그것이다.
    #[cfg(windows)]
    if let Ok(full) = std::path::absolute(&norm) {
        return full.to_string_lossy().into_owned();
    }
    let cwd = std::env::current_dir().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
    abspath_from(&norm, &cwd, HOST_NT)
}

/// `os.path.expanduser` — `env` 는 환경 변수를 읽는 함수다.
///
/// 의도한 차이: POSIX 의 `~남의이름` 은 암호 파일을 안 보고 그대로 둔다.
pub fn expanduser_with(p: &str, env: &dyn Fn(&str) -> Option<String>, nt: bool) -> String {
    let Some(rest) = p.strip_prefix('~') else { return p.to_owned() };
    let end = rest.find(|c| is_sep(c, nt)).unwrap_or(rest.len());
    let (user, tail) = rest.split_at(end);
    let home = if nt {
        env("USERPROFILE").or_else(|| {
            let path = env("HOMEPATH")?;
            Some(join(&env("HOMEDRIVE").unwrap_or_default(), &path, true))
        })
    } else {
        env("HOME")
    };
    let Some(mut home) = home else { return p.to_owned() };
    if !nt {
        if !user.is_empty() {
            return p.to_owned();
        }
        let joined = format!("{}{tail}", home.trim_end_matches('/'));
        return if joined.is_empty() { "/".into() } else { joined };
    }
    if !user.is_empty() && env("USERNAME").as_deref() != Some(user) {
        if env("USERNAME").as_deref() != Some(basename(&home, true)) {
            return p.to_owned();
        }
        home = join(&dirname(&home, true), user, true);
    }
    home + tail
}

/// 이 상자에서의 `os.path.expanduser`.
pub fn expanduser(p: &str) -> String {
    expanduser_with(p, &|k| std::env::var(k).ok(), HOST_NT)
}

/// 끝의 구분자를 둘 다 걷는다(`p.rstrip("/\\")` — 정본은 OS 를 안 가린다).
pub fn rstrip_seps(p: &str) -> &str {
    p.trim_end_matches(['/', '\\'])
}

/// `os.scandir` 가 주는 `entry.path`.
pub fn scan_join(dir: &str, name: &str, nt: bool) -> String {
    let bare = dir.is_empty() || dir.ends_with('/') || (nt && dir.ends_with(['\\', ':']));
    if bare { format!("{dir}{name}") } else { format!("{dir}{}{name}", sep(nt)) }
}

//! `bundle` 의 계약 — 덩어리를 바르게 풀고, 다시 안 풀고, 바깥으로 못 나간다(pytmux-739).

use std::io::Write;
use std::path::PathBuf;

use super::*;

enum Item<'a> {
    File(&'a str, u32, &'a [u8]),
    Dir(&'a str),
    Link(&'a str, &'a str),
}

/// `client/scripts/build_runtime.py` 가 굽는 것과 같은 모양을 시험 안에서 굽는다.
fn pack(id: &str, python: &str, script: &str, items: &[Item]) -> Vec<u8> {
    let mut raw = Vec::new();
    for item in items {
        let (kind, mode, path, data): (u8, u32, &str, &[u8]) = match item {
            Item::File(p, m, d) => (KIND_FILE, *m, p, d),
            Item::Dir(p) => (KIND_DIR, 0o755, p, b""),
            Item::Link(p, t) => (KIND_SYMLINK, 0o777, p, t.as_bytes()),
        };
        raw.push(kind);
        raw.extend_from_slice(&mode.to_le_bytes());
        raw.extend_from_slice(&(path.len() as u16).to_le_bytes());
        raw.extend_from_slice(path.as_bytes());
        raw.extend_from_slice(&(data.len() as u64).to_le_bytes());
        raw.extend_from_slice(data);
    }
    let mut enc = flate2::write::DeflateEncoder::new(Vec::new(), flate2::Compression::default());
    enc.write_all(&raw).unwrap();
    let body = enc.finish().unwrap();
    let mut out = MAGIC.to_vec();
    out.extend_from_slice(format!("{id}\n{python}\n{script}\n").as_bytes());
    out.extend_from_slice(&body);
    out
}

fn scratch(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "pytmux-bundle-{tag}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn a_payload_unpacks_once_and_names_its_interpreter_and_entry() {
    let payload = pack(
        "abc123",
        "python/bin/python3",
        "pytmux/pytmux.py",
        &[
            Item::Dir("python/bin"),
            Item::File("python/bin/python3", 0o755, b"#!fake"),
            Item::File("pytmux/pytmux.py", 0o644, b"print('hi')\n"),
            Item::File("pytmux/pytmuxlib/__init__.py", 0o644, b""),
        ],
    );
    let root = scratch("once");
    let got = ensure(&payload, &root).unwrap();
    assert_eq!(got.python, root.join("abc123/python/bin/python3"));
    assert_eq!(got.script, root.join("abc123/pytmux/pytmux.py"));
    assert_eq!(std::fs::read(&got.script).unwrap(), b"print('hi')\n");
    assert!(root.join("abc123/pytmux/pytmuxlib/__init__.py").is_file());
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&got.python).unwrap().permissions().mode();
        assert_eq!(mode & 0o111, 0o111, "인터프리터가 실행 권한을 잃었다");
    }
    // ★ 두 번째는 **다시 풀지 않는다** — 떠 있는 서버가 쥔 파일을 덮지 않는다.
    std::fs::write(&got.script, b"touched").unwrap();
    let again = ensure(&payload, &root).unwrap();
    assert_eq!(again, got);
    assert_eq!(std::fs::read(&got.script).unwrap(), b"touched");
    // 임시 자리가 남지 않는다.
    let leftovers: Vec<_> = std::fs::read_dir(&root)
        .unwrap()
        .filter_map(|e| e.ok())
        .filter(|e| e.file_name().to_string_lossy().contains(".tmp-"))
        .collect();
    assert!(leftovers.is_empty(), "임시 자리가 남았다: {leftovers:?}");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn a_half_unpacked_final_dir_without_the_marker_is_replaced() {
    // 표식 없는 최종 자리(손으로 지우다 만 것) — 그 위에 덮지 않고 새로 놓는다.
    let payload = pack("id1", "p/py", "s/x.py", &[Item::File("p/py", 0o755, b"py"), Item::File("s/x.py", 0o644, b"x")]);
    let root = scratch("half");
    std::fs::create_dir_all(root.join("id1/stale")).unwrap();
    let got = ensure(&payload, &root).unwrap();
    assert!(got.script.is_file());
    assert!(!root.join("id1/stale").exists(), "반쯤 남은 자리를 그대로 썼다");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn paths_and_links_cannot_escape_the_unpack_root() {
    let root = scratch("escape");
    for items in [
        vec![Item::File("../evil", 0o644, b"x")],
        vec![Item::File("/abs/evil", 0o644, b"x")],
        vec![Item::File("a\\..\\evil", 0o644, b"x")],
        vec![Item::Link("a/link", "../../outside")],
        vec![Item::Link("a/link", "/etc/passwd")],
    ] {
        let payload = pack("bad", "p", "s", &items);
        assert!(ensure(&payload, &root).is_err(), "바깥으로 나가는 항목을 받았다");
    }
    assert!(!root.join("bad").exists());
    let _ = std::fs::remove_dir_all(&root);
}

#[cfg(unix)]
#[test]
fn relative_links_inside_the_root_are_kept() {
    // python-build-standalone 은 `bin/python3 -> python3.12` 꼴 링크를 싣는다.
    let payload = pack(
        "lnk",
        "python/bin/python3",
        "s.py",
        &[
            Item::File("python/bin/python3.12", 0o755, b"real"),
            Item::Link("python/bin/python3", "python3.12"),
            Item::File("s.py", 0o644, b""),
        ],
    );
    let root = scratch("link");
    let got = ensure(&payload, &root).unwrap();
    assert_eq!(std::fs::read(&got.python).unwrap(), b"real");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn a_bad_header_is_refused_with_a_reason() {
    assert!(parse_header(b"nope").is_err());
    assert!(parse_header(b"PYTMUXRT1\nid\npy\n").is_err(), "잘린 머리");
    assert!(parse_header(b"PYTMUXRT1\n../x\npy\ns\n").is_err(), "id 가 경로를 만든다");
    assert!(parse_header(b"PYTMUXRT1\nid\n../py\ns\n").is_err(), "인터프리터가 바깥");
    let ok = parse_header(b"PYTMUXRT1\nid-1\npython/python.exe\npytmux/pytmux.py\nBODY").unwrap();
    assert_eq!((ok.id, ok.python, ok.script, ok.body), ("id-1", "python/python.exe", "pytmux/pytmux.py", &b"BODY"[..]));
}

#[test]
fn the_unpack_root_follows_isolation_first_and_never_tmp() {
    let env = |pairs: &'static [(&'static str, &'static str)]| {
        move |name: &str| {
            pairs
                .iter()
                .find(|(k, _)| *k == name)
                .map(|(_, v)| std::ffi::OsString::from(v))
        }
    };
    // 격리 시험(PYTMUX_HOME)은 라이브 자리를 안 건드린다.
    assert_eq!(
        root_dir_in(false, true, env(&[("PYTMUX_HOME", "/scratch/h"), ("HOME", "/Users/u")])),
        Some(PathBuf::from("/scratch/h/runtime"))
    );
    assert_eq!(
        root_dir_in(false, true, env(&[("PYTMUX_RUNTIME_DIR", "/r"), ("PYTMUX_HOME", "/h")])),
        Some(PathBuf::from("/r"))
    );
    assert_eq!(
        root_dir_in(true, false, env(&[("LOCALAPPDATA", "C:/L"), ("USERPROFILE", "C:/U")])),
        Some(PathBuf::from("C:/L").join("pytmux").join("runtime"))
    );
    assert_eq!(
        root_dir_in(false, true, env(&[("HOME", "/Users/u")])),
        Some(PathBuf::from("/Users/u/Library/Application Support/pytmux/runtime"))
    );
    assert_eq!(
        root_dir_in(false, false, env(&[("HOME", "/home/u")])),
        Some(PathBuf::from("/home/u/.local/share/pytmux/runtime"))
    );
    for windows in [false, true] {
        for macos in [false, true] {
            let got = root_dir_in(windows, macos, env(&[("HOME", "/home/u"), ("LOCALAPPDATA", "/L")]));
            assert!(!got.unwrap().starts_with("/tmp"), "tmp_cleaner 가 지우는 자리다(pytmux-543)");
        }
    }
}

/// E1 (pytmux-1080): 서버가 실린 덩어리는 `pytmux/server/` 에 이진을 풀고, 그 자리의 **조상**에
/// `pytmuxlib/` 와 `docs/landing/changes.html` 이 있다 — 서버의 자산 탐색(`content::project_dir`
/// · `blocks::Assets::locate` 는 «이진의 조상 중 `pytmuxlib/` 를 가진 첫 자리»)이 환경 변수 없이 닿는다.
#[test]
fn the_embedded_server_unpacks_under_pytmux_and_finds_the_assets_by_ancestry() {
    let payload = pack(
        "srv1",
        "python/python.exe",
        "pytmux/pytmux.py",
        &[
            Item::File("python/python.exe", 0o755, b"py"),
            Item::File("pytmux/pytmux.py", 0o644, b"#"),
            Item::File("pytmux/pytmuxlib/blocks/shell-integration.sh", 0o644, b"sh"),
            Item::File("pytmux/docs/landing/changes.html", 0o644, b"<html>"),
            Item::File("pytmux/server/pytmux-server.exe", 0o755, b"MZ"),
            Item::File("pytmux/server/conpty/conpty.dll", 0o644, b"dll"),
            Item::File("pytmux/server/conpty/OpenConsole.exe", 0o644, b"oc"),
        ],
    );
    let root = scratch("srv");
    let got = ensure(&payload, &root).unwrap();
    let exe = server_in(&got.dir, true).expect("server exe unpacked");
    assert_eq!(std::fs::read(&exe).unwrap(), b"MZ");
    assert!(exe.parent().unwrap().join("conpty").join("conpty.dll").is_file());
    assert!(exe.parent().unwrap().join("conpty").join("OpenConsole.exe").is_file());
    // 조상 탐색 — 서버가 쓰는 규칙 그대로(이진의 조상 중 pytmuxlib/ 를 가진 첫 자리).
    let home = exe
        .ancestors()
        .skip(1)
        .find(|a| a.join("pytmuxlib").is_dir())
        .expect("an ancestor holds pytmuxlib/");
    assert!(home.join("pytmuxlib/blocks/shell-integration.sh").is_file());
    assert!(home.join("docs/landing/changes.html").is_file());
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn a_payload_without_a_server_has_no_embedded_server() {
    let payload = pack(
        "nosrv",
        "python/python.exe",
        "pytmux/pytmux.py",
        &[Item::File("python/python.exe", 0o755, b"py"), Item::File("pytmux/pytmux.py", 0o644, b"#")],
    );
    let root = scratch("nosrv");
    let got = ensure(&payload, &root).unwrap();
    assert_eq!(server_in(&got.dir, true), None);
    assert_eq!(server_in(&got.dir, false), None);
    let _ = std::fs::remove_dir_all(&root);
}

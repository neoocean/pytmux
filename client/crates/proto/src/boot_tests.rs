//! `boot` 의 계약 — 무엇을 부르나 · 언제 띄우나 · 실패 사유가 살아남나.

use std::path::PathBuf;

use super::*;

fn search(bin: Option<&str>, on_path: Option<&str>, script: Option<&str>, python: Option<&str>) -> Search {
    Search {
        bin: bin.map(str::to_owned),
        on_path: on_path.map(PathBuf::from),
        script: script.map(PathBuf::from),
        python: python.map(str::to_owned),
        bundled: None,
        embedded_server: None,
    }
}

#[test]
fn an_explicit_binary_wins_over_the_installed_one_and_the_tree() {
    // 순서가 뒤집히면 **설치본을 쓰는 사용자가 옆 트리의 낡은 정본으로** 서버를 띄운다.
    let all = search(Some("/opt/pytmux"), Some("/usr/bin/pytmux"), Some("/src/pytmux.py"), Some("python3"));
    assert_eq!(all.launcher(), Ok(Launcher(vec!["/opt/pytmux".to_owned()])));

    let installed = search(None, Some("/usr/bin/pytmux"), Some("/src/pytmux.py"), Some("python3"));
    assert_eq!(installed.launcher(), Ok(Launcher(vec!["/usr/bin/pytmux".to_owned()])));

    let tree = search(None, None, Some("/src/pytmux.py"), Some("python3"));
    assert_eq!(
        tree.launcher(),
        Ok(Launcher(vec!["python3".to_owned(), "/src/pytmux.py".to_owned()]))
    );
}

#[test]
fn a_box_without_python_is_told_that_and_not_that_pytmux_is_missing() {
    // ★ 서버는 파이썬이다. 이 클라는 네이티브 이진이라 파이썬 없는 상자에도 설치되고,
    //   **그 상자에서는 서버를 띄울 수 없다**. 두 갈래를 한 문장으로 뭉치면 사용자가
    //   할 일이 뒤바뀐다("pytmux 를 설치" ≠ "파이썬을 설치").
    let no_python = search(None, None, Some("/src/pytmux.py"), None);
    assert_eq!(
        no_python.launcher(),
        Err(Missing::Python {
            script: PathBuf::from("/src/pytmux.py")
        })
    );
    assert!(matches!(
        search(None, None, None, Some("python3")).launcher(),
        Err(Missing::Nothing { .. })
    ));
    assert!(matches!(
        Search::default().launcher(),
        Err(Missing::Nothing { .. })
    ));
}

#[test]
fn a_dead_end_message_always_offers_what_is_still_possible() {
    // 파이썬이 없어도 이 클라는 **이미 떠 있는 서버**에 붙을 수 있다. 그 길을 안
    // 적으면 사용자가 보는 것은 막다른 길이다.
    for missing in [
        Missing::Python {
            script: PathBuf::from("/src/pytmux.py"),
        },
        Missing::Nothing {
            tried: "…".to_owned(),
        },
    ] {
        let text = BootError::NoLauncher(missing).to_string();
        assert!(text.contains("--socket"), "남은 길이 없다: {text}");
        assert!(text.contains("demo"), "남은 길이 없다: {text}");
    }
    // 파이썬 갈래는 **파이썬**을 말해야 한다.
    let text = BootError::NoLauncher(Missing::Python {
        script: PathBuf::from("/src/pytmux.py"),
    })
    .to_string();
    assert!(text.contains("파이썬"), "무엇이 없는지 안 말한다: {text}");
    assert!(text.contains("/src/pytmux.py"), "어느 정본인지 안 말한다: {text}");
}

#[test]
fn an_empty_env_override_is_not_a_launcher() {
    // `PYTMUX_BIN=` 로 비워 둔 것은 지정이 아니다 — 그대로 쓰면 빈 argv 로 spawn 한다.
    let s = search(Some(""), Some("/usr/bin/pytmux"), None, None);
    assert_eq!(s.launcher(), Ok(Launcher(vec!["/usr/bin/pytmux".to_owned()])));
}

#[test]
fn we_call_the_canonical_subcommand() {
    // 정본의 `start-server` 는 **멱등**이고 인증까지 기다린다. 다른 이름을 부르면
    // (예: `server`) 전경 데몬이 떠서 GUI 가 그 자리에 매달린다.
    let launcher = Launcher(vec!["pytmux".to_owned()]);
    assert_eq!(
        launcher.start_server_argv(),
        vec!["pytmux".to_owned(), "start-server".to_owned()]
    );
}

#[test]
fn only_a_missing_server_makes_us_start_one() {
    // 핸드셰이크 실패는 **서버가 대답했다**는 뜻이다. 거기에 한 벌을 더 띄우면
    // 사용자는 자기 탭이 사라진 화면을 본다.
    let io = || std::io::Error::other("boom");
    assert!(means_no_server(&AttachError::NoServer("후보들".into())));
    assert!(means_no_server(&AttachError::Connect {
        endpoint: "tcp:127.0.0.1:1".into(),
        source: io(),
    }));
    assert!(means_no_server(&AttachError::NoPort("default.port".into())));
    assert!(means_no_server(&AttachError::NoToken("default.token".into())));
    assert!(
        !means_no_server(&AttachError::Handshake(crate::framing::FrameError::Closed)),
        "대답한 서버 옆에 새 서버를 띄우면 안 된다"
    );
    // 원격 호스트를 지목했다가 토큰 때문에 거절된 것(검수 pytmux-34 #7)은 «없다» 가 아니다 —
    // 로컬 서버를 띄우면 사용자가 지목하지 않은 곳에 붙는다.
    assert!(
        !means_no_server(&AttachError::NonLoopback("10.0.0.5".into())),
        "원격을 지목한 사람에게 로컬 서버를 띄워 붙였다"
    );
}

// --- 실제로 부른다 ---------------------------------------------------------
//
// 위 넷은 **무엇을 부를지**만 잰다. 부르는 코드(파이프·플래그·종료코드·사유 회수)는
// 한 번도 안 지나간다 — 이 저장소가 같은 자리에서 두 번 물린 모양이다(2026-08-02j:
// "손으로 만든 req 로만 재면 서버 배선은 안 재진다"). 그래서 가짜 런처를 실제로 띄운다.

/// 종료코드와 stderr 를 지정한 가짜 런처를 만들어 그 경로를 돌려준다.
fn fake_launcher(tag: &str, message: &str, code: i32) -> (PathBuf, PathBuf) {
    let dir = std::env::temp_dir().join(format!("pytmux-boot-{}-{}", std::process::id(), tag));
    std::fs::create_dir_all(&dir).expect("임시 디렉터리");
    let (name, body) = if cfg!(windows) {
        (
            "fake.cmd",
            // 그 자리에서 코드페이지를 UTF-8 로 세운다. 없으면 이 시험은 **한국어
            // Windows 에서 늘 떨어진다**(실측 2026-08-24): 이 파일은 UTF-8 로 쓰이는데
            // `cmd.exe` 는 콘솔 코드페이지(CP949)로 읽어 `echo` 가 깨진 바이트를 내고,
            // 단언은 "사유가 사라졌다"로 운다. 제품이 아니라 **하네스**의 결함인데
            // Windows 게이트에 상시 빨간 줄을 남기고 있었다 — 늘 붉은 줄 하나는 다음
            // 세션이 스위트 전체를 "원래 그런 것"으로 읽게 만든다.
            format!("@echo off\r\n@chcp 65001 >nul\r\necho {message} 1>&2\r\nexit /b {code}\r\n"),
        )
    } else {
        (
            "fake.sh",
            format!("#!/bin/sh\necho '{message}' >&2\nexit {code}\n"),
        )
    };
    let path = dir.join(name);
    std::fs::write(&path, body).expect("가짜 런처 쓰기");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).expect("실행 권한");
    }
    (dir, path)
}

/// 방금 쓴 가짜 런처를 띄운다 — 리눅스의 `ETXTBSY` 만 몇 번 다시 친다(pytmux-773).
///
/// 시험은 스레드 여럿에서 돈다. 다른 시험이 `fork` 한 순간 이 스크립트의 쓰기 fd 가 그 자식에게
/// 복제돼 있으면(`exec` 전까지) 이쪽 `exec` 은 «Text file busy»(errno 26)로 진다 — 2026-12-05 CI
/// ubuntu 에서 「성공을 실패로 읽었다」로 그렇게 떨어졌다. 하네스의 경합이지 제품 결함이 아니다.
fn start_fake(search: &Search) -> Result<(), BootError> {
    let mut last = start_server_with(search);
    for _ in 0..20 {
        match &last {
            Err(e) if format!("{e:?} {e}").contains("os error 26")
                || format!("{e:?} {e}").contains("Text file busy") =>
            {
                std::thread::sleep(std::time::Duration::from_millis(50));
                last = start_server_with(search);
            }
            _ => break,
        }
    }
    last.map(|_| ())
}

#[test]
fn the_reason_the_canonical_launcher_printed_reaches_the_user() {
    // 정본은 실패 사유를 stderr 마지막 줄로 낸다(boot.log 에서 뽑은 것). 그 줄을
    // 흘리면 사용자에게 남는 것은 "안 뜬다" 뿐이다.
    let (dir, path) = fake_launcher("fail", "의존성이 없습니다", 1);
    let search = Search {
        bin: Some(path.display().to_string()),
        ..Default::default()
    };
    let err = start_fake(&search).expect_err("실패해야 한다");
    match err {
        BootError::StartFailed { detail } => {
            assert!(detail.contains("의존성이 없습니다"), "사유가 사라졌다: {detail}");
        }
        other => panic!("실패 사유를 다른 것으로 읽었다: {other:?}"),
    }
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn a_launcher_that_succeeds_is_reported_as_success() {
    let (dir, path) = fake_launcher("ok", "서버 기동됨", 0);
    let search = Search {
        bin: Some(path.display().to_string()),
        ..Default::default()
    };
    let got = start_fake(&search);
    assert!(got.is_ok(), "성공을 실패로 읽었다: {got:?}");
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn without_a_launcher_we_say_what_we_looked_for() {
    // 못 찾은 것은 사용자가 고칠 수 있는 상태다(설치하거나 `$PYTMUX_BIN`). 그러려면
    // 무엇을 봤는지가 메시지에 있어야 한다.
    let err = start_server_with(&Search::default()).expect_err("런처가 없다");
    let text = err.to_string();
    assert!(matches!(err, BootError::NoLauncher(Missing::Nothing { .. })));
    assert!(text.contains("PYTMUX_BIN"), "찾아본 곳이 없다: {text}");
}

#[test]
fn the_last_nonempty_line_is_the_reason() {
    // 파이썬 쪽이 여러 줄을 낼 수 있다(경고 + 사유). 사유는 마지막 줄이다.
    assert_eq!(last_line(b"\n first \n\n  last  \n\n"), Some("last".to_owned()));
    assert_eq!(last_line(b"   \n\n"), None);
    assert_eq!(last_line(b""), None);
}

#[test]
fn windows_prefers_pathext_over_an_extensionless_shim() {
    // install.sh 가 만든 `pytmux`(#!/bin/sh) 와 `pytmux.cmd` 가 같은 디렉터리에 있을 때
    // Windows 는 .cmd 를 집어야 한다 — 확장자 없는 파일을 집으면 서버 자동 기동이
    // `os error 193` 으로 죽었다(2026-10-16 실측).
    let dir = std::env::temp_dir().join(format!("pytmux-which-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("pytmux"), b"#!/bin/sh\n").unwrap();
    std::fs::write(dir.join("pytmux.cmd"), b"@echo off\r\n").unwrap();
    let path = std::env::join_paths([dir.clone()]).unwrap();
    let ext = std::ffi::OsString::from(".COM;.EXE;.BAT;.CMD");

    let win = which_in("pytmux", &path, Some(&ext), true).expect("찾아야 한다");
    // PATHEXT 철자(`.CMD`)로 붙여 찾으므로 대소문자는 가리지 않고 본다.
    assert!(win.file_name().unwrap().to_string_lossy().eq_ignore_ascii_case("pytmux.cmd"),
            "{win:?}");
    // 이름에 확장자가 붙어 오면 그대로 본다.
    let exact = which_in("pytmux.cmd", &path, Some(&ext), true).expect("찾아야 한다");
    assert_eq!(exact.file_name().unwrap(), "pytmux.cmd");
    // POSIX 는 종전대로 이름 그대로.
    let posix = which_in("pytmux", &path, None, false).expect("찾아야 한다");
    assert_eq!(posix.file_name().unwrap(), "pytmux");
    let _ = std::fs::remove_dir_all(&dir);
}
// ── pytmux-586 G2 · G4 ──────────────────────────────────────────────────────────────

#[test]
fn a_named_endpoint_is_passed_before_the_subcommand() {
    // 정본 argparse 는 `--socket` 을 최상위 옵션으로만 받는다 — 서브커맨드 뒤에 두면 거절한다.
    let launcher = Launcher(vec!["python3".to_owned(), "pytmux.py".to_owned()]);
    assert_eq!(
        launcher.start_server_argv_at(Some("tcp:a@127.0.0.1:0")),
        ["python3", "pytmux.py", "--socket", "tcp:a@127.0.0.1:0", "start-server"]
    );
    assert_eq!(launcher.start_server_argv_at(None), launcher.start_server_argv());
}

#[cfg(unix)]
#[test]
fn the_named_endpoint_actually_reaches_the_canonical_launcher() {
    // argv 를 짓는 함수만 재면 그것을 **부르는 자리**가 빠져도 통과한다 — 가짜 런처가 실제로
    // 받은 인자를 파일에 적게 해 끝까지 본다.
    use std::os::unix::fs::PermissionsExt;
    let dir = std::env::temp_dir().join(format!("pytmux-boot-at-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let got = dir.join("argv");
    let script = dir.join("fake.sh");
    std::fs::write(&script, format!("#!/bin/sh\necho \"$@\" > '{}'\nexit 0\n", got.display()))
        .unwrap();
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o755)).unwrap();
    let search = Search { bin: Some(script.display().to_string()), ..Search::default() };
    start_server_with_at(&search, Some("/tmp/x.sock")).expect("가짜 런처는 성공한다");
    assert_eq!(std::fs::read_to_string(&got).unwrap().trim(), "--socket /tmp/x.sock start-server");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn a_zombie_that_refuses_our_token_is_noticed_before_attaching() {
    // 정본 `existing_server_usable` 의 물음 — `list` 에 `auth_failed` 로 답하는 서버.
    use std::io::{BufReader, BufWriter};
    let dir = std::env::temp_dir().join(format!("pytmux-boot-zombie-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    for (reply, want) in [
        (serde_json::json!({"t": "error", "error": "auth_failed"}), true),
        (serde_json::json!({"t": "list", "sessions": []}), false),
    ] {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::fs::write(dir.join("default.port"), format!("{port}\n")).unwrap();
        std::fs::write(dir.join("default.token"), "tok\n").unwrap();
        let server = std::thread::spawn(move || {
            let (sock, _) = listener.accept().unwrap();
            let asked = crate::framing::read_frame(
                &mut BufReader::new(sock.try_clone().unwrap()),
                crate::message::HANDSHAKE_MAX_FRAME,
            )
            .unwrap();
            crate::framing::write_frame(&mut BufWriter::new(sock), &reply).unwrap();
            asked
        });
        let endpoint = crate::endpoint::Endpoint::Tcp {
            host: "127.0.0.1".into(),
            port: 0,
            portfile: dir.join("default.port"),
            token: dir.join("default.token"),
        };
        assert_eq!(refuses_auth(&endpoint), want);
        let asked = server.join().unwrap();
        // 정본 `control_request` 와 같은 꼴 — proto·token 을 실은 `list`.
        assert_eq!(asked["t"], "list");
        assert_eq!(asked["token"], "tok");
        assert_eq!(asked["proto"], crate::message::PROTO_VERSION);
    }
    // 이 상자 밖 서버에는 묻지 않는다(토큰을 싣는 물음이다).
    let remote = crate::endpoint::parse("tcp:10.0.0.5:5000");
    assert!(!refuses_auth(&remote));
    let _ = std::fs::remove_dir_all(&dir);
}


// ── pytmux-739: 낡은 래퍼 · 내장 런타임 ─────────────────────────────────────

fn fake_bundle() -> Result<Launcher, String> {
    Ok(Launcher(vec!["/rt/python".to_owned(), "/rt/pytmux.py".to_owned()]))
}

fn broken_bundle() -> Result<Launcher, String> {
    Err("디스크가 가득 찼다".to_owned())
}

#[test]
fn the_bundled_runtime_is_the_last_candidate_not_the_first() {
    // 설치본·트리가 있으면 그쪽이 이긴다 — 사용자가 고른 판을 이진이 가로채지 않는다.
    let mut installed = search(None, Some("/usr/bin/pytmux"), None, None);
    installed.bundled = Some(fake_bundle);
    assert_eq!(installed.launcher(), Ok(Launcher(vec!["/usr/bin/pytmux".to_owned()])));
    let mut tree = search(None, None, Some("/src/pytmux.py"), Some("python3"));
    tree.bundled = Some(fake_bundle);
    assert_eq!(tree.launcher().unwrap().0[0], "python3");
    // ★ 아무것도 없는 상자(제보의 요구) — 막다른 길이 아니라 내장 런타임이다.
    let mut nothing = Search::default();
    nothing.bundled = Some(fake_bundle);
    assert_eq!(nothing.launcher(), Ok(fake_bundle().unwrap()));
    // 트리는 있는데 파이썬이 없는 상자도 같다.
    let mut no_python = search(None, None, Some("/src/pytmux.py"), None);
    no_python.bundled = Some(fake_bundle);
    assert_eq!(no_python.launcher(), Ok(fake_bundle().unwrap()));
}

#[test]
fn a_bundle_that_cannot_unpack_says_why() {
    let mut s = Search::default();
    s.bundled = Some(broken_bundle);
    let err = s.launcher().unwrap_err();
    assert_eq!(err, Missing::Bundle { reason: "디스크가 가득 찼다".to_owned() });
    let text = BootError::NoLauncher(err).to_string();
    assert!(text.contains("디스크가 가득 찼다"), "{text}");
    assert!(text.contains("--socket"), "남은 길이 없다: {text}");
}

#[test]
fn install_wrappers_name_their_entry_and_only_ours_are_judged() {
    // install.ps1 이 쓰는 꼴 그대로(제보 상자와 같은 꼴 — 실제 경로는 미러 게이트가 막으니 중립 이름으로).
    let cmd = "@echo off\r\nrem Generated by pytmux install.ps1 - launcher. entry: D:\\old-checkout\\pytmux.py\r\npython \"D:\\old-checkout\\pytmux.py\" %*\r\n";
    assert_eq!(
        wrapper_entry(cmd).as_deref(),
        Some("D:\\old-checkout\\pytmux.py")
    );
    let sh = "#!/bin/sh\n# pytmux 런처 — install.sh 가 생성. 진입점: /home/u/src/pytmux/pytmux.py\nexec \"/usr/bin/python3\" \"/home/u/src/pytmux/pytmux.py\" \"$@\"\n";
    assert_eq!(wrapper_entry(sh).as_deref(), Some("/home/u/src/pytmux/pytmux.py"));
    // 우리 표식이 없는 래퍼는 판단하지 않는다(모르는 것은 믿는다).
    assert_eq!(wrapper_entry("#!/bin/sh\nexec /opt/x/pytmux \"$@\"\n"), None);
}

#[test]
fn a_wrapper_whose_entry_is_gone_is_stale_and_one_whose_entry_exists_is_not() {
    let dir = std::env::temp_dir().join(format!("pytmux-wrap-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let entry = dir.join("pytmux.py");
    std::fs::write(&entry, "").unwrap();
    let live = dir.join("live.cmd");
    std::fs::write(&live, format!("@echo off\nrem Generated by pytmux install.ps1 - launcher. entry: {}\n", entry.display())).unwrap();
    let dead = dir.join("dead.cmd");
    std::fs::write(&dead, format!("@echo off\nrem Generated by pytmux install.ps1 - launcher. entry: {}\n", dir.join("gone/pytmux.py").display())).unwrap();
    let foreign = dir.join("foreign");
    std::fs::write(&foreign, "#!/bin/sh\nexec /nowhere/pytmux\n").unwrap();
    assert!(!is_stale_wrapper(&live));
    assert!(is_stale_wrapper(&dead), "사라진 진입점을 가리키는 래퍼를 설치본으로 믿었다");
    assert!(!is_stale_wrapper(&foreign));
    assert!(!is_stale_wrapper(&dir.join("missing")));
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn a_launcher_that_fails_to_start_is_rescued_by_the_bundled_runtime() {
    // 표식 없는 낡은 래퍼(또는 지워진 파이썬을 가리키는 래퍼)는 고르기 단계에서 못 거른다 —
    // 부르면 실패한다. 그때 이진이 싣고 온 런타임으로 한 번 더 띄운다.
    // 여기서는 «실패하는 런처» 로 없는 실행 파일을, «내장 런타임» 으로 성공하는 셸을 쓴다.
    fn ok_runtime() -> Result<Launcher, String> {
        if cfg!(windows) {
            Ok(Launcher(vec!["cmd".to_owned(), "/c".to_owned(), "exit 0".to_owned(), "rem".to_owned()]))
        } else {
            Ok(Launcher(vec!["/bin/sh".to_owned(), "-c".to_owned(), "exit 0".to_owned()]))
        }
    }
    let mut s = Search {
        bin: Some("/definitely/not/here/pytmux".to_owned()),
        ..Search::default()
    };
    assert!(matches!(start_server_with(&s), Err(BootError::Spawn { .. })));
    s.bundled = Some(ok_runtime);
    start_server_with(&s).expect("내장 런타임으로 살아나지 못했다");
}


#[test]
fn cold_pending_expires_even_if_the_worker_never_replies() {
    let (_send, result) = std::sync::mpsc::channel();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
    let mut pending = Some((result, deadline));
    assert!(take_cold_result(&mut pending, deadline - std::time::Duration::from_millis(1)).is_none());
    assert!(take_cold_result(&mut pending, deadline).unwrap().is_err());
    assert!(pending.is_none());
}

#[test]
fn cold_ready_child_fixture() {
    if let Some(mode) = std::env::var_os("PYTMUX_TEST_COLD_CHILD") {
        if mode == "exit" {
            return;
        }
        if mode == "ready" {
            std::fs::File::create(std::env::var_os(COLD_READY_ENV).unwrap()).unwrap();
        }
        std::thread::sleep(std::time::Duration::from_secs(15));
    }
}

#[test]
fn cold_helper_requires_readiness_and_detects_early_exit_and_timeout() {
    let deadline = || std::time::Instant::now() + std::time::Duration::from_secs(8);
    let ready = std::env::temp_dir().join(format!("pytmux-cold-ready-test-{}", std::process::id()));
    let _ = std::fs::remove_file(&ready);
    let start = |mode| {
        let (_, module) = module_path!().split_once("::").unwrap();
        let fixture = format!("{module}::cold_ready_child_fixture");
        std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", fixture.as_str()])
            .env("PYTMUX_TEST_COLD_CHILD", mode)
            .env(COLD_READY_ENV, &ready)
            .stdout(std::process::Stdio::null())
            .spawn().unwrap()
    };

    let mut child = start("exit");
    assert!(wait_for_cold_child(&mut child, deadline(), Some(&ready)).is_err());
    let mut child = start("timeout");
    let timeout = wait_for_cold_child(&mut child, std::time::Instant::now(), Some(&ready));
    assert_eq!(timeout.unwrap_err().kind(), std::io::ErrorKind::TimedOut);
    assert!(child.try_wait().unwrap().is_some());
    let mut child = start("ready");
    let result = wait_for_cold_child(&mut child, deadline(), Some(&ready));
    let _ = child.kill();
    let _ = child.wait();
    let _ = std::fs::remove_file(&ready);
    assert!(result.unwrap().is_none());
}

// ── pytmux-1044: 런처에 «서버 이진이 있을 만한 폴더» 를 알려 준다 ─────────────────────────

#[test]
fn the_launcher_is_told_where_this_binary_lives() {
    // 값을 만드는 함수만 재면 그 값을 붙이는 호출을 지워도 통과한다 — 가짜 런처가 **실제로 받은**
    // 환경 변수를 사유 줄로 되돌려 받는다. 배포 이진의 런처는 내장 런타임이라 제 «옆» 이 캐시
    // 폴더다. 이 값이 없으면 `set server-impl rust` 가 GUI 옆에 놓인 `pytmux-server` 를 못 찾는다.
    if std::env::var_os(SERVER_DIR_ENV).is_some_and(|v| !v.is_empty()) {
        return eprintln!("건너뜀: 이 상자에 {SERVER_DIR_ENV} 가 서 있다(그 값은 그대로 둔다)");
    }
    let dir = std::env::temp_dir().join(format!("pytmux-boot-{}-serverdir", std::process::id()));
    std::fs::create_dir_all(&dir).expect("임시 디렉터리");
    let (name, body) = if cfg!(windows) {
        ("fake.cmd", "@echo off\r\n@chcp 65001 >nul\r\necho dir=[%PYTMUX_SERVER_DIR%] 1>&2\r\nexit /b 1\r\n")
    } else {
        ("fake.sh", "#!/bin/sh\necho \"dir=[$PYTMUX_SERVER_DIR]\" >&2\nexit 1\n")
    };
    let path = dir.join(name);
    std::fs::write(&path, body).expect("가짜 런처 쓰기");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).expect("실행 권한");
    }
    let search = Search {
        bin: Some(path.display().to_string()),
        ..Default::default()
    };
    let here = std::env::current_exe().expect("시험 이진의 경로");
    let want = format!("dir=[{}]", here.parent().expect("시험 이진의 폴더").display());
    match start_fake(&search).expect_err("가짜 런처는 실패한다") {
        BootError::StartFailed { detail } => {
            assert!(detail.contains(&want), "런처가 폴더를 못 받았다: {detail} (기대 {want})");
        }
        other => panic!("다른 실패로 읽었다: {other:?}"),
    }
    let _ = std::fs::remove_dir_all(dir);
}

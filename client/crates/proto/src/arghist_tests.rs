use super::*;

#[test]
fn record_keeps_mru_order_and_the_python_file_shape() {
    let dir = std::env::temp_dir().join(format!("pytmux-arghist-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("default.sock.arghist.json");
    let mut hist = ArgHist::load(path.clone());
    hist.record("remote-host", "box1");
    hist.record("remote-host", "box2");
    hist.record("remote-host", "box1"); // 같은 값은 맨 앞으로
    hist.record("layout-name", "dev");
    assert_eq!(hist.recent("remote-host"), vec!["box1", "box2"]);
    // 파일 모양이 파이썬과 같다 — {버킷: [최근이 앞]}. 다르면 두 클라가 서로의
    // 이력을 못 읽는다(.lang 과 같은 계약).
    let raw: std::collections::HashMap<String, Vec<String>> =
        serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    assert_eq!(raw["remote-host"], vec!["box1", "box2"]);
    // 다시 읽어도 같다(왕복).
    let again = ArgHist::load(path.clone());
    assert_eq!(again.recent("layout-name"), vec!["dev"]);
    // 빈 값·공백은 기록하지 않는다.
    let mut hist = again;
    hist.record("remote-host", "   ");
    assert_eq!(hist.recent("remote-host").len(), 2);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn the_bucket_table_matches_the_python_command_arghist() {
    use base::screens::Prompt;
    // 파이썬 COMMAND_ARGHIST 의 네 버킷이 우리 물음에 그대로 옮겨져 있다.
    assert_eq!(bucket(Prompt::RemoteAttach), Some("remote-host"));
    assert_eq!(bucket(Prompt::RemoteDetach), Some("remote-host"));
    assert_eq!(bucket(Prompt::SaveTabLayout), Some("layout-name"));
    assert_eq!(bucket(Prompt::LoadTabLayoutNew), Some("layout-name"));
    assert_eq!(bucket(Prompt::RunShell), Some("run-shell"));
    assert_eq!(bucket(Prompt::SendKeys), Some("send-keys"));
    // 이력이 뜻 없는 물음(예: 탭 이름 바꾸기 — 현재 이름이 seed 다)은 버킷이 없다.
    assert_eq!(bucket(Prompt::RenameTab), None);
}

/// pytmux-1004 — 붙기에 실패한 **새** 호스트(오타 `pla`)는 이력에서 빠진다. 안 빠지면
/// 맨 위 후보로 서서 다음 `remote-attach ⏎` 가 같은 오타로 또 실패한다.
#[test]
fn a_failed_new_attach_host_is_dropped_but_a_known_one_stays() {
    let mut hist = ArgHist::default();
    hist.record(REMOTE_HOST, "playground-host");
    // 새 호스트 · 두 입구(팔레트 줄 + 물음 대답)를 다 지나도 보류가 안 풀린다.
    hist.record_attach("pla");
    hist.record_attach("pla");
    assert_eq!(hist.recent(REMOTE_HOST), vec!["pla", "playground-host"]);
    // 다른 대상의 실패는 건드리지 않는다.
    assert!(!hist.attach_failed("alienware"));
    assert!(hist.attach_failed("pla"));
    assert_eq!(hist.recent(REMOTE_HOST), vec!["playground-host"]);
    // 한때 붙었던(이미 이력에 있던) 호스트는 실패해도 남는다.
    hist.record_attach("playground-host");
    assert!(!hist.attach_failed("playground-host"));
    assert_eq!(hist.recent(REMOTE_HOST), vec!["playground-host"]);
    // 다중홉은 서버의 링크 이름(`B>C`)으로 온다.
    hist.record_attach("boxC via boxB");
    assert!(!hist.attach_failed("boxC"));
    assert!(hist.attach_failed("boxB>boxC"));
    assert_eq!(hist.recent(REMOTE_HOST), vec!["playground-host"]);
}

#[test]
fn the_attach_fail_notice_reaches_the_view_with_its_target() {
    let mut s = crate::session::SessionState::default();
    let msg: crate::message::ServerMessage = serde_json::from_str(
        r#"{"t":"notice","text":"remote-attach pla 실패 — x","sev":"error",
            "key":"rnotice.attach_fail","kw":{"target":"pla","why":"x"}}"#,
    )
    .unwrap();
    s.apply(msg);
    assert_eq!(s.take_attach_failures(), vec!["pla".to_owned()]);
    assert!(s.take_attach_failures().is_empty());
    // 다른 알림은 실패로 안 센다.
    let ok: crate::message::ServerMessage = serde_json::from_str(
        r#"{"t":"notice","text":"m","key":"rnotice.attach_merged","kw":{"target":"pla"}}"#,
    )
    .unwrap();
    s.apply(ok);
    assert!(s.take_attach_failures().is_empty());
}

#[test]
fn a_broken_file_starts_empty_instead_of_failing() {
    let dir = std::env::temp_dir().join(format!("pytmux-arghist-bad-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("default.sock.arghist.json");
    std::fs::write(&path, "{깨진 json").unwrap();
    let hist = ArgHist::load(path);
    assert!(hist.recent("remote-host").is_empty());
    let _ = std::fs::remove_dir_all(&dir);
}

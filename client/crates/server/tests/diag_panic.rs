//! 패닉이 `<base>.error.log` 에 **시험의 오류 판정이 세는 꼴로** 남는가.
//!
//! 패닉 훅은 프로세스에 하나라 시험 이진을 따로 둔다. 이 파일에는 시험을 하나만 둔다.

use std::path::Path;

use serde_json::Value;
use server::diag::{ErrorLog, install_panic_hook};

#[test]
fn a_panic_on_any_thread_is_judged_as_an_error() {
    let fixture: Value = serde_json::from_str(include_str!("fixtures/diag/diag.json")).unwrap();
    let head = fixture["judge_head"].as_str().unwrap();

    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("panic-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("default.error.log");
    install_panic_hook(ErrorLog::new(path.clone()));

    // 글에 블록 구분자가 들어 있어도 그 블록은 세어져야 한다.
    let named = std::thread::Builder::new()
        .name("pane-7-parser".into())
        .spawn(|| panic!("범위 밖 {}\n==== 가짜 [x] ====", 42))
        .unwrap();
    assert!(named.join().is_err());
    let index = std::hint::black_box(9);
    let caught = std::panic::catch_unwind(|| std::hint::black_box([1, 2, 3])[index]);
    assert!(caught.is_err(), "잡은 패닉도 남아야 한다");

    let body = std::fs::read_to_string(&path).unwrap();
    // `blackbox_cmd.error_blocks`: "\n==== " 로 자르고 머리줄이 든 조각만 센다.
    let blocks: Vec<&str> = body.split("\n==== ").filter(|c| c.contains(head)).collect();
    assert_eq!(blocks.len(), 2, "{body}");
    assert!(
        blocks[0]
            .lines()
            .next()
            .unwrap()
            .ends_with("[panic(pane-7-parser)] ====")
    );
    assert!(
        blocks[0].contains("diag_panic.rs\", line ") && blocks[0].contains("Panic: 범위 밖 42")
    );
    assert!(blocks[1].contains("index out of bounds"), "{}", blocks[1]);
}

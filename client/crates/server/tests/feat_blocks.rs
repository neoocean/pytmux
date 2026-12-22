//! 명령 블록 — 정본 `pytmuxlib/blocks` 의 답과 맞댄다(`gen_feat_blocks_fixture.py`).

use std::collections::BTreeMap;

use serde_json::{Value, json};
use server::features::blocks::launch::{Assets, env_disables, shell_launch};
use server::features::blocks::segment::Segmenter;
use server::features::blocks::{Options, PaneBlocks, Rows, UPSTREAM_CAPS};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/blocks.json")).expect("픽스처")
}

fn list(v: &Value) -> &[Value] {
    v.as_array().expect("목록")
}

fn strings(v: &Value) -> Vec<String> {
    list(v).iter().map(|s| s.as_str().expect("글").to_owned()).collect()
}

struct At(i64, i64);

impl Rows for At {
    fn history_len(&self) -> i64 {
        self.0
    }
    fn cursor_y(&self) -> i64 {
        self.1
    }
    fn main_history_len(&self) -> i64 {
        self.0
    }
}

#[test]
fn every_step_gives_the_same_blocks() {
    let doc = fixture();
    for seq in list(&doc["seqs"]) {
        let mut pane = PaneBlocks::default();
        let mut at = At(0, 0);
        for (i, row) in list(&seq["steps"]).iter().enumerate() {
            let step = &row["step"];
            match step[0].as_str().unwrap() {
                "at" => at = At(step[1].as_i64().unwrap(), step[2].as_i64().unwrap()),
                "erase" => pane.erased(&at, step[1].as_bool().unwrap()),
                "drop" => pane.scrollback_dropped(step[1].as_i64().unwrap()),
                code => pane.osc(code, step[1].as_str().unwrap(), &at),
            }
            let place = format!("{} · 걸음 {i} {step}", seq["name"]);
            assert_eq!(json!(pane.cwd()), row["cwd"], "cwd: {place}");
            assert_eq!(json!(pane.take_dirty()), row["dirty"], "표식: {place}");
            assert!(!pane.dirty());
            if let Some(wire) = row.get("wire") {
                assert_eq!(&json!(pane.wire()), wire, "와이어: {place}");
            }
        }
    }
}

#[test]
fn old_blocks_fall_off() {
    let doc = fixture();
    let trim = list(&doc["trim"]);
    let mut seg = Segmenter::with_max(3);
    for (row, want) in trim[..trim.len() - 1].iter().enumerate() {
        seg.on_osc("133", "A", row as i64);
        seg.on_osc("133", "C", row as i64);
        assert_eq!(&seg.to_wire(), want);
    }
    assert!(seg.drop_before(5));
    assert_eq!(&seg.to_wire(), trim.last().unwrap());
}

#[test]
fn shells_start_the_same_way() {
    let doc = fixture();
    for case in list(&doc["launch"]) {
        let nt = case["nt"].as_bool().unwrap();
        let assets = Assets::in_dir(case["dir"].as_str().unwrap(), nt);
        let gone = strings(&case["gone"]);
        let got = shell_launch(
            &strings(&case["argv"]),
            case["zdotdir"].as_str(),
            case["on"].as_bool().unwrap(),
            &assets,
            nt,
            &|p| !gone.iter().any(|g| g == p),
        );
        assert_eq!(json!(got.argv), case["want"], "{case}");
        let set: BTreeMap<_, _> = got.set_env.into_iter().collect();
        assert_eq!(json!(set), case["set"], "{case}");
        // 없는 변수를 지우라는 것은 해가 없다 — 정본이 지운 것은 다 지워야 한다.
        assert!(strings(&case["unset"]).iter().all(|k| got.unset_env.contains(k)), "{case}");
    }
    for case in list(&doc["env_off"]) {
        assert_eq!(json!(env_disables(case[0].as_str())), case[1], "{case}");
    }
}

#[test]
fn scripts_are_found_in_the_original_place() {
    let root = concat!(env!("CARGO_MANIFEST_DIR"), "/../../..");
    let lib = format!("{root}/pytmuxlib");
    let nowhere = std::path::Path::new("/nowhere/bin/x");
    let found = Assets::locate(Some(&lib), nowhere).expect("정본 자리");
    for path in [&found.script, &found.ps1, &found.bash_rcfile, &found.fish] {
        assert!(std::path::Path::new(path).is_file(), "{path}");
    }
    assert!(std::path::Path::new(&found.zsh_dir).join(".zshenv").is_file());
    // 실행 파일이 저장소 안(`client/target/debug/`)에 있으면 환경 변수 없이도 찾는다.
    let exe = std::path::PathBuf::from(format!("{root}/client/target/debug/pytmux-server"));
    assert!(Assets::locate(None, &exe).is_some());
    assert_eq!(Assets::locate(None, nowhere), None);
}

#[test]
fn the_option_follows_the_original() {
    let doc = fixture();
    for case in list(&doc["opts"]["init"]) {
        let opts = Options::from_opts(&case["opts"]);
        assert_eq!(opts.serialize(), case["save"], "{case}");
        let full: BTreeMap<_, _> = opts.status(true).into_iter().collect();
        assert_eq!(json!(full), case["full"], "{case}");
        assert_eq!(opts.status(false), None);
        assert_eq!(case["part"], json!({}));
    }
    for case in list(&doc["opts"]["acts"]) {
        let mut opts = Options { shell_integration: case["start"].as_bool().unwrap() };
        if case.get("args").is_some() {
            let say = opts.control("shell-integration", &strings(&case["args"]));
            assert_eq!(json!(say), case["say"], "{case}");
        } else {
            assert!(opts.command("set_shell_integration", &case["msg"]), "{case}");
        }
        assert_eq!(json!(opts.shell_integration), case["now"], "{case}");
    }
    let mut opts = Options { shell_integration: true };
    assert_eq!(opts.control("ls", &[]), None);
    assert!(!opts.command("ls", &json!({})));
    assert_eq!(json!(UPSTREAM_CAPS), doc["caps"]);
}

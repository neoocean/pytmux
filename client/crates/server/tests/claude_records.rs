//! 세션 기록 · 경로 · 사용량 API 해석을 정본과 대조한다. 기대값은 `scripts/gen_srv_claude_fixture.py` 가 쓴다.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use server::features::claude::turns::{Turn, TurnFile, TurnParser};
use server::features::claude::{transcript, usageapi};

fn fixture() -> Value {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/claude/records.json");
    serde_json::from_str(&fs::read_to_string(path).expect(path)).expect("json")
}

fn arr(v: &Value) -> &[Value] {
    v.as_array().expect("배열")
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap()
}

/// 시험이 끝나면 지워지는 폴더.
struct Dir(PathBuf);

impl Dir {
    fn new(name: &str) -> Dir {
        let dir = std::env::temp_dir().join(format!("pytmux-claude-{}-{name}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        Dir(dir)
    }

    fn file(&self, name: impl AsRef<Path>, body: &str, age: u64) -> PathBuf {
        let path = self.0.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, body).unwrap();
        let file = fs::File::options().write(true).open(&path).unwrap();
        file.set_modified(SystemTime::now() - Duration::from_secs(age)).unwrap();
        path
    }
}

impl Drop for Dir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn turns_group_the_same_way_however_the_file_grows() {
    let dir = Dir::new("turns");
    let as_json = |turns: &[Turn]| json!(turns.iter().map(Turn::to_json).collect::<Vec<_>>());
    for (n, c) in arr(&fixture()["turns"]).iter().enumerate() {
        let whole: String = arr(&c["lines"]).iter().map(|ln| format!("{}\n", text(ln))).collect();
        let mut once = TurnParser::default();
        once.feed(&whole);
        assert_eq!(as_json(once.turns()), c["turns"], "기록 {n}");

        // 쓰는 중인 파일: 글자 한가운데서도 끊긴다.
        let path = dir.0.join(format!("{n}.jsonl"));
        let mut out = fs::File::create(&path).unwrap();
        let mut file = TurnFile::new(&path);
        let mut prompts = None;
        for part in whole.as_bytes().chunks(whole.len() / 23 + 1) {
            out.write_all(part).unwrap();
            prompts = file.refresh_prompts(prompts);
        }
        assert_eq!(as_json(file.turns()), c["turns"], "이어 읽기 {n}");
        assert_eq!(json!(prompts), c["prompts"], "프롬프트 {n}");
        assert!(!file.refresh());
    }
}

/// 화면이 말하지 않을 때 상태줄이 쓰는 값: 기록의 마지막 응답이 말한 모델·컨텍스트(pytmux-1107).
#[test]
fn the_last_answer_names_the_model_and_the_context() {
    use server::features::claude::usage::{ctx_tokens_text, model_from_id};
    let fx = &fixture()["meta"];
    assert!(arr(&fx["logs"]).iter().any(|c| !c["meta"].is_null()), "픽스처가 비었다");
    for (n, c) in arr(&fx["logs"]).iter().enumerate() {
        let whole: String = arr(&c["lines"]).iter().map(|ln| format!("{}\n", text(ln))).collect();
        let mut p = TurnParser::default();
        p.feed(&whole);
        assert_eq!(json!(p.meta()), c["meta"], "기록 {n}");
        assert_eq!(json!(p.meta().and_then(|m| model_from_id(&m.0))), c["model"], "모델 {n}");
        assert_eq!(json!(p.meta().and_then(|m| ctx_tokens_text(m.1))), c["ctx"], "컨텍스트 {n}");
    }
    for c in arr(&fx["ids"]) {
        assert_eq!(json!(model_from_id(text(&c[0]))), c[1], "{}", c[0]);
    }
    for c in arr(&fx["counts"]) {
        assert_eq!(json!(ctx_tokens_text(c[0].as_u64().unwrap())), c[1], "{}", c[0]);
    }
}

#[test]
fn a_shrunk_file_is_read_again_and_a_missing_one_keeps_the_last_answer() {
    let dir = Dir::new("shrink");
    let line = |t: &str| format!("{}\n", json!({"type": "user", "message": {"content": t}}));
    let path = dir.file("s.jsonl", &(line("첫 글") + &line("둘째 글")), 0);
    let mut file = TurnFile::new(&path);
    assert_eq!(file.refresh_prompts(None), Some(vec!["첫 글".to_owned(), "둘째 글".to_owned()]));
    fs::write(&path, line("새 글")).unwrap();
    let now = file.refresh_prompts(None);
    assert_eq!(now, Some(vec!["새 글".to_owned()]));
    fs::remove_file(&path).unwrap();
    assert_eq!(file.refresh_prompts(now.clone()), now);
    assert_eq!(TurnFile::new(&path).refresh_prompts(None), None);
}

#[test]
fn folder_names_and_process_trees_match() {
    let fx = &fixture()["paths"];
    for c in arr(&fx["names"]) {
        assert_eq!(transcript::encode_project_name(text(&c[0])), text(&c[1]));
    }
    for c in arr(&fx["trees"]) {
        let list: Vec<(u32, u32, String)> = arr(&c[0])
            .iter()
            .map(|p| (p[0].as_u64().unwrap() as u32, p[1].as_u64().unwrap() as u32, text(&p[2]).to_owned()))
            .collect();
        assert_eq!(json!(transcript::claude_descendant(1, &list)), c[2]);
    }
}

#[test]
fn records_are_found_under_any_name_of_the_folder() {
    let dir = Dir::new("a rather long folder name");
    let root = dir.0.join("projects");
    let work = dir.0.join("작업 폴더 with a long name");
    fs::create_dir_all(&work).unwrap();
    let cwd = work.to_string_lossy().into_owned();
    assert_eq!(transcript::find_transcript(&[], &cwd, &root), None);
    let names = transcript::cwd_variants(&cwd);
    assert_eq!(names[0], cwd);
    // 이름마다 기록을 하나씩, 뒤로 갈수록 새것으로 — 언제나 가장 새것이 나와야 한다.
    for (i, name) in names.iter().enumerate() {
        assert_eq!(fs::canonicalize(name).unwrap(), fs::canonicalize(&work).unwrap());
        let folder = transcript::project_dir_for(name, &root);
        let record = dir.file(folder.join(format!("{i}.jsonl")), "{}\n", 1000 - i as u64);
        assert_eq!(transcript::find_transcript(&[], &cwd, &root), Some(record));
    }
    let folder = transcript::project_dir_for(&cwd, &root);
    let old = folder.join("0.jsonl");
    dir.file(folder.join(".hidden.jsonl"), "", 0);
    dir.file(folder.join("note.txt"), "", 0);
    let newest = transcript::newest_transcript(&root).unwrap();
    assert!(newest.extension().is_some_and(|e| e == "jsonl") && !newest.ends_with(".hidden.jsonl"));
    assert_eq!(transcript::find_transcript(std::slice::from_ref(&old), &cwd, &root), Some(old));
    assert_eq!(transcript::cwd_variants("없는 폴더"), ["없는 폴더"]);
}

#[test]
fn only_paths_below_the_root_are_records() {
    let root = Path::new("/home/me/.claude/projects");
    for (path, want) in [
        ("/home/me/.claude/projects/a/b.jsonl", true),
        ("/home/me/.claude/projects", false),
        ("/tmp/x/home/me/.claude/projects/a.jsonl", false),
        ("/home/me/.claude/projects-2/a.jsonl", false),
        ("/home/me/.claude/projects/../secret.jsonl", false),
        ("", false),
    ] {
        assert_eq!(transcript::under_projects_root(Path::new(path), root), want, "{path}");
    }
}

#[test]
fn recent_activity_names_its_folder() {
    let dir = Dir::new("recent");
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64();
    assert_eq!(transcript::recent_activity_cwd(60.0, now, &dir.0), None);
    dir.file("p/old.jsonl", "{\"cwd\":\"/old\"}\n", 5000);
    let body = "{\"type\":\"x\"}\n{\"cwd\": broken\n{\"cwd\":\"\"}\n{\"cwd\":\"/작업\"}\n{\"cwd\":\"/뒤\"}";
    dir.file("p/new.jsonl", body, 100);
    assert_eq!(transcript::recent_activity_cwd(60.0, now, &dir.0), None);
    assert_eq!(transcript::recent_activity_cwd(600.0, now, &dir.0).as_deref(), Some("/작업"));
}

#[test]
fn usage_answers_read_the_same() {
    let fx = &fixture()["api"];
    let now = fx["now"].as_f64().unwrap();
    for c in arr(&fx["usage"]) {
        assert_eq!(json!(usageapi::to_usage(&c[0], now)), c[1], "{}", c[0]);
    }
    for c in arr(&fx["replies"]) {
        let got = match usageapi::response(c[0].as_u64().unwrap() as u16, text(&c[1]).as_bytes(), None, now) {
            Ok(u) => json!(["ok", u]),
            Err(e) => json!([e.kind, e.to_string()]),
        };
        assert_eq!(got, c[2], "{} {}", c[0], c[1]);
    }
    for c in arr(&fx["accounts"]) {
        let got = usageapi::parse_account(text(&c[0])).map(|a| json!([a.full, a.alias]));
        assert_eq!(json!(got), c[1], "{}", c[0]);
    }
    let named = usageapi::response(200, b"{\"five_hour\":{\"utilization\":1}}", Some("ab.."), now).unwrap();
    assert_eq!(named["account"], "ab..");
}

#[test]
fn requests_are_built_only_when_allowed_and_never_print_the_token() {
    let fx = &fixture()["api"];
    let now = fx["now"].as_f64().unwrap();
    let dir = Dir::new("creds");
    for c in arr(&fx["creds"]) {
        dir.file(".credentials.json", text(&c[0]), 0);
        let creds = usageapi::Credentials::read(&dir.0, || None);
        let got = match usageapi::request(false, creds.as_ref(), now) {
            Ok(r) => json!(["ok", r.headers[0].1.strip_prefix("Bearer ")]),
            Err(e) => json!([e.kind, e.to_string()]),
        };
        assert_eq!(got, c[1], "{}", c[0]);
    }
    let raw = "{\"claudeAiOauth\":{\"accessToken\":\"fake\"}}";
    let creds = usageapi::Credentials::read(&dir.0.join("없음"), || Some(format!(" {raw}\n"))).unwrap();
    let req = usageapi::request(false, Some(&creds), now).unwrap();
    let headers: serde_json::Map<String, Value> =
        req.headers.iter().map(|(k, v)| (k.to_lowercase(), json!(v))).collect();
    assert_eq!(json!({"url": req.url, "timeout": req.timeout_sec, "headers": headers}), fx["request"]);
    assert!(!format!("{req:?}{creds:?}").contains("fake"));
    assert_eq!(usageapi::request(true, Some(&creds), now).unwrap_err().kind, "disabled");
    for (value, off) in [(None, false), (Some(""), false), (Some("1"), false), (Some(" 0 "), true), (Some("00"), false)] {
        assert_eq!(usageapi::is_off(value), off, "{value:?}");
    }
}

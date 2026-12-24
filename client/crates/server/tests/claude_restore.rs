//! 되살리기 · 편집기 통로 · 제목 표지 · 원격 이슈 지시를 정본이 낸 답과 맞댄다.
//! 픽스처는 `client/scripts/gen_srv_claude_restore_fixture.py` 가 만든다.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::AtomicBool;

use serde_json::{Value, json};
use server::features::claude::exactedit::{self, Answer, At, Exact};
use server::features::claude::sessionrestore::{
    self as restore, Book, Claude, Leaf, Ledger, Node, SavedTab, Scanner, Seen, World,
};
use server::features::claude::{issuehook, resume};
use server::features::issue::remote;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/claude/restore.json")).unwrap()
}

fn arr(v: &Value) -> &[Value] {
    v.as_array().unwrap()
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap()
}

fn strings(v: &Value) -> Vec<String> {
    arr(v).iter().map(|s| text(s).to_owned()).collect()
}

struct Dir(PathBuf);

impl Dir {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("pytmux-restore-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }

    fn put(&self, name: &str, body: &str) {
        let path = self.0.join(name);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, body).unwrap();
    }

    fn root(&self) -> String {
        self.0.to_str().unwrap().replace('\\', "/")
    }
}

impl Drop for Dir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn the_editor_words_are_the_originals() {
    let fx = &fixture()["words"];
    for c in arr(&fx["reads"]) {
        assert_eq!(exactedit::claude_reads(text(&c[0])), text(&c[1]), "{c}");
    }
    for c in arr(&fx["names"]) {
        assert_eq!(exactedit::is_prompt_file(text(&c[0])), c[1], "{c}");
    }
    for c in arr(&fx["split"]) {
        assert_eq!(json!(exactedit::split_command(text(&c[0]), c[1] == true)), c[2], "{c}");
    }
    for c in arr(&fx["editor"]) {
        assert_eq!(json!(exactedit::real_editor(c[0].as_str(), c[1].as_str(), cfg!(windows))), c[2], "{c}");
    }
}

/// 답의 토큰은 매번 다르다. 받은 것을 적어 두고 이름으로 바꾼다.
fn hide(mut v: Value, token: &mut String) -> Value {
    if let Some(t) = v["job"]["job_token"].as_str() {
        *token = t.to_owned();
        v["job"]["job_token"] = "TOKEN".into();
    }
    v
}

/// 장면들을 정본이 한 차례대로 돌린다. (끝난 일, 늦은 도우미, 못 쓴 키)의 수를 준다.
fn play(dir: &Dir, scenes: &[Value]) -> (usize, usize, usize) {
    let (mut won, mut late, mut unwritten) = (0, 0, 0);
    for (n, scene) in scenes.iter().enumerate() {
        dir.put("claude-prompt-1.md", text(&scene["file"]));
        // 이 패널들의 셸에는 `Ctrl+G` 가 안 써진다.
        let dead = scene["dead"].as_array().cloned().unwrap_or_default();
        let mut x = Exact::default();
        x.on = true;
        x.arm("k1");
        x.arm("k2");
        let (mut now, mut token) = (0.0, HashMap::<i64, String>::new());
        for (i, s) in arr(&scene["steps"]).iter().enumerate() {
            let (step, want) = (&s[0], &s[1]);
            let mut said = Vec::new();
            match text(&step[0]) {
                "start" => {
                    let who = step[1].as_u64().unwrap();
                    let msg = step[2].as_object().unwrap();
                    let key = msg["pane"].as_i64().filter(|p| (1..=3).contains(p)).map(|p| format!("k{p}"));
                    let at = match &key {
                        _ if who == 3 => At::Remote,
                        Some(k) => At::Pane(k),
                        None => At::Missing,
                    };
                    said.push(match (x.start(who, msg, at, now), &key) {
                        (Ok(()), Some(k)) if dead.contains(&msg["pane"]) => {
                            unwritten += 1;
                            let (to, no) = x.unwritten(k).unwrap();
                            json!([to, no])
                        }
                        (Ok(()), _) => json!(["key", "\u{7}"]),
                        (Err(no), _) => json!([who, no]),
                    });
                }
                "ask" => {
                    let pane = step[1].as_i64().unwrap();
                    let mut msg = step[2].clone();
                    if msg["job_token"] == "TOKEN" {
                        msg["job_token"] = token.get(&pane).map_or("none", String::as_str).into();
                    }
                    if let Some(p) = msg["path"].as_str() {
                        msg["path"] = p.replace("{ROOT}", &dir.root()).into();
                    }
                    match x.request(&format!("k{pane}"), msg.as_object().unwrap(), now) {
                        Answer::Say(v) => {
                            late += usize::from(v["job"]["op"] == "abort");
                            said.push(hide(v, token.entry(pane).or_default()));
                        }
                        Answer::Finish(f) => {
                            let (to, v) = f.told();
                            won += usize::from(v["ok"] == true);
                            said.extend([json!([to, v]), json!({"ok": true})]);
                        }
                    }
                }
                "tick" => {
                    now = step[1].as_f64().unwrap();
                    said.extend(x.expire(now).into_iter().map(|(to, v)| json!([to, v])));
                    said.sort_by_key(|v| (v[0].as_u64(), v[1]["op"].to_string(), v[1]["pane"].as_i64()));
                }
                "gone" => x.forget_client(1, now),
                "key" => x.user_input(&format!("k{}", step[1]), text(&step[2]).as_bytes()),
                other => panic!("{other}"),
            }
            assert_eq!(json!(said), *want, "장면 {n} 걸음 {i}: {step}");
        }
    }
    (won, late, unwritten)
}

#[test]
fn an_exact_edit_goes_the_same_way_step_by_step() {
    let (won, late, _) = play(&Dir::new("exact"), arr(&fixture()["exact"]));
    assert!(won > 5 && late > 3, "{won} {late}");
}

/// `Ctrl+G` 를 못 쓴 일은 그 자리에서 `no_pane` 으로 거절되고, 기한에도 늦은 도우미에도 안 걸린다.
#[test]
fn a_key_that_was_not_written_ends_the_job_like_the_original() {
    let scene = fixture()["unwritten"].clone();
    let refused = scene["steps"].to_string().matches("no_pane").count();
    let (_, late, unwritten) = play(&Dir::new("unwritten"), &[scene]);
    assert_eq!((unwritten, late), (refused, 0));
    assert!(refused > 3, "{refused}");
}

#[test]
fn the_retired_bridge_leaves_only_what_is_not_ours() {
    for (n, c) in arr(&fixture()["retire"]).iter().enumerate() {
        let dir = Dir::new(&format!("cc{n}"));
        for (name, body) in c[0].as_object().unwrap() {
            dir.put(name, text(body));
        }
        assert_eq!(json!(issuehook::retire_statusline_bridge(&dir.0)), c[1], "{c}");
        for name in c[0].as_object().unwrap().keys() {
            assert_eq!(dir.0.join(name).exists(), arr(&c[2]).contains(&name.as_str().into()), "{name}");
        }
        assert!(issuehook::retire_statusline_bridge(&dir.0).is_empty(), "두 번째는 할 일이 없다");
    }
}

#[test]
fn resume_commands_and_claude_command_lines_match() {
    let fx = fixture();
    for c in arr(&fx["resume"]["ids"]) {
        assert_eq!(json!(resume::session_id(&c[0])), c[1], "{c}");
    }
    for c in arr(&fx["resume"]["args"]) {
        assert_eq!(json!(resume::keep_args(&c[0])), c[1], "{c}");
    }
    for c in arr(&fx["resume"]["commands"]) {
        let args = resume::keep_args(&c[1]);
        assert_eq!(json!(resume::command_with(text(&c[0]), &args)), c[2], "{c}");
    }
    for c in arr(&fx["argv"]) {
        assert_eq!(restore::is_claude(&strings(&c[0])), c[1], "{c}");
    }
    // 인자를 못 읽은 프로세스만 `ps` 의 한 줄로 가린다.
    let mut by_line = 0;
    for c in arr(&fx["lines"]["judge"]) {
        let argv = strings(&c[0]);
        let got = restore::command_is_claude(&argv, || c[1].as_str().map(str::to_owned));
        assert_eq!(got, c[2], "{c}");
        by_line += usize::from(got && !restore::is_claude(&argv));
    }
    assert!(by_line > 5, "{by_line}");
}

#[test]
fn a_damaged_ledger_keeps_only_what_can_be_trusted() {
    for (n, c) in arr(&fixture()["records"]).iter().enumerate() {
        let got = restore::parse(&c[0]).map(|r| restore::to_json(&r));
        assert_eq!(got.unwrap_or_default(), c[1], "{n}");
    }
    let nested = |depth: usize| {
        let leaf = json!({"type": "pane", "claude": {"id": "s"}});
        let root = (0..depth).fold(leaf.clone(), |a, _| {
            json!({"type": "split", "orient": "lr", "ratio": 0.5, "a": a, "b": leaf})
        });
        let tab = json!({"name": "n", "root": root});
        restore::parse(&json!({"version": 1, "sessions": [{"name": "s", "tabs": [tab]}]})).unwrap().len()
    };
    assert_eq!((nested(127), nested(128)), (1, 0), "끝없이 깊은 나무는 버린다");
}

#[test]
fn the_ledger_never_brings_back_what_was_forgotten() {
    let dir = Dir::new("ledger");
    let path = dir.0.join("x.json");
    let (l, go) = (Ledger::new(path.clone()), AtomicBool::new(false));
    let one = |id: &str| {
        restore::parse(&json!({"version": 1, "sessions": [{"name": "s", "active_index": 0, "tabs": [{
            "name": "n", "auto_rename": false, "pinned": false,
            "root": {"type": "pane", "title": "t", "cwd": null, "key": "k", "claude": {"id": id, "cwd": null, "args": []}},
        }]}]}))
        .unwrap()
    };
    assert!(l.write(&[], false, &go).unwrap() && !path.exists(), "적을 것이 없으면 파일도 없다");
    for id in ["a", "b"] {
        assert!(l.write(&one(id), false, &go).unwrap());
    }
    std::fs::write(&path, "깨졌다").unwrap();
    assert_eq!(l.read(), Some(one("a")), "본 파일이 깨지면 백업을 읽는다");
    l.write(&one("b"), true, &go).unwrap();
    std::fs::write(&path, "깨졌다").unwrap();
    assert_eq!(l.read(), Some(one("b")), "잊을 때는 백업도 바꾼다");
    assert!(!l.write(&one("c"), false, &AtomicBool::new(true)).unwrap(), "멈췄으면 안 쓴다");
    assert_eq!(l.read(), Some(one("b")));
    l.clear().unwrap();
    assert_eq!(l.read(), None);
}

struct Fake {
    parents: HashMap<u32, u32>,
    births: HashMap<u32, Option<String>>,
    argv: HashMap<u32, Vec<String>>,
    /// `ps` 가 보여 주는 한 줄.
    lines: HashMap<u32, String>,
}

impl World for Fake {
    fn parents(&self) -> Option<HashMap<u32, u32>> {
        Some(self.parents.clone())
    }
    fn alive(&self, pid: u32) -> bool {
        self.births.contains_key(&pid)
    }
    fn birth(&self, pid: u32) -> Option<String> {
        self.births[&pid].clone()
    }
    fn argv(&self, pid: u32) -> Vec<String> {
        self.argv[&pid].clone()
    }
    fn command_line(&self, pid: u32) -> Option<String> {
        assert!(self.argv[&pid].is_empty(), "인자를 읽은 프로세스에는 안 묻는다");
        self.lines.get(&pid).cloned()
    }
    fn cwd(&self, pid: u32) -> Option<String> {
        (pid % 2 == 1).then(|| format!("/cwd/{pid}"))
    }
}

fn pairs<T>(v: &Value, f: impl Fn(&Value) -> T) -> HashMap<u32, T> {
    arr(v).iter().map(|p| (p[0].as_u64().unwrap() as u32, f(&p[1]))).collect()
}

#[test]
fn every_shell_finds_its_nearest_claude() {
    let (fx, mut found, mut by_line) = (fixture(), 0, 0);
    // 뒤의 것들은 인자를 못 읽어 `ps` 의 한 줄로 가린 프로세스가 섞인 장면이다.
    for (n, c) in arr(&fx["scan"]).iter().chain(arr(&fx["lines"]["scan"])).enumerate() {
        let dir = Dir::new(&format!("scan{n}"));
        dir.put("sessions/.keep", "");
        for (name, body) in c["files"].as_object().unwrap() {
            dir.put(&format!("sessions/{name}"), text(body));
        }
        let w = Fake {
            parents: pairs(&c["parents"], |v| v.as_u64().unwrap() as u32),
            births: pairs(&c["births"], |v| v.as_str().map(str::to_owned)),
            argv: pairs(&c["argv"], strings),
            lines: c.get("lines").map(|l| pairs(l, |v| text(v).to_owned())).unwrap_or_default(),
        };
        let shown = |c: &Claude| w.argv[&c.id[1..].parse().unwrap()].is_empty();
        let shells = c["shells"].as_object().unwrap();
        let shells = shells.iter().map(|(k, p)| (k.clone(), p.as_u64().unwrap() as u32)).collect();
        let mut s = Scanner::default();
        // 두 번째는 기억해 둔 것으로 답한다.
        for _ in 0..2 {
            let seen = s.scan(&w, &dir.0, &shells, c["retained"] == true).unwrap();
            let claude: HashMap<_, _> = seen
                .claude
                .iter()
                .map(|(k, c)| (k, json!({"id": c.id, "cwd": c.cwd, "args": c.args})))
                .collect();
            assert_eq!(json!(claude), c["claude"], "{n}: {c}");
            assert_eq!(json!(seen.cwd), c["cwd"], "{n}: {c}");
            found += claude.len();
            by_line += seen.claude.values().filter(|c| c.id != "exec" && shown(c)).count();
        }
    }
    assert!(found > 40 && by_line > 4, "{found} {by_line}");
}

#[test]
fn only_sessions_that_can_go_on_are_prepared() {
    let fx = &fixture()["prepare"];
    let dir = Dir::new("prepare");
    let fill = |s: &str| s.replace("{ROOT}", &dir.root());
    for d in ["work", "other"] {
        std::fs::create_dir(dir.0.join(d)).unwrap();
    }
    for (name, body) in fx["files"].as_object().unwrap() {
        dir.put(&format!("config/projects/any/{name}"), &fill(text(body)));
    }
    let data: Value = serde_json::from_str(&fill(&fx["data"].to_string())).unwrap();
    let (got, skipped) = restore::prepare(restore::parse(&data).unwrap(), &dir.0.join("config"));
    let mut json = restore::to_json(&got)["sessions"].clone();
    // 시작할 자리는 파일에 안 적는 칸이라 따로 붙인다.
    for (s, v) in got.iter().zip(json.as_array_mut().unwrap()) {
        for (t, v) in s.tabs.iter().zip(v["tabs"].as_array_mut().unwrap()) {
            start(&t.root, &mut v["root"]);
        }
    }
    let want: Value = serde_json::from_str(&fill(&fx["want"].to_string())).unwrap();
    assert_eq!(json, want);
    assert_eq!(json!(skipped), fx["skipped"]);
}

fn start(n: &Node, v: &mut Value) {
    match n {
        Node::Split { a, b, .. } => {
            start(a, &mut v["a"]);
            start(b, &mut v["b"]);
        }
        Node::Pane(l) => {
            if let Some(s) = &l.start {
                v["start_cwd"] = s.as_str().into();
            }
        }
    }
}

fn shot(v: &Value) -> Vec<SavedTab> {
    let tab = |t: &Value| {
        let wid = t[0].as_i64().unwrap();
        let hosted = t[2].to_string();
        let root = Node::live(&t[2], &mut |key| Leaf {
            key: Some(key.into()),
            title: key.into(),
            pid: Some(1),
            hosted: hosted.contains(&format!("\"title\":\"{key}\",\"hosted\":true"))
                || hosted.contains(&format!("\"hosted\":true,\"title\":\"{key}\"")),
            ..Leaf::default()
        });
        SavedTab {
            wid,
            session: text(&t[1]).into(),
            index: wid as usize,
            active: wid == 2,
            name: format!("tab{wid}"),
            auto_rename: wid == 1,
            pinned: wid == 3,
            root,
        }
    };
    arr(v).iter().map(tab).collect()
}

#[test]
fn the_book_records_the_same_layouts_through_closes_and_moves() {
    let mut kept = 0;
    for (n, steps) in arr(&fixture()["books"]).iter().enumerate() {
        let (mut b, mut now) = (Book::default(), 0.0);
        for (i, s) in arr(steps).iter().enumerate() {
            let step = &s[0];
            match text(&step[0]) {
                "adopt" => {
                    let pane = |k: &Value| {
                        json!({"name": "x", "auto_rename": false, "pinned": false, "root": {
                            "type": "pane", "title": "x", "cwd": null, "key": k,
                            "claude": {"id": format!("old-{}", text(k)), "cwd": null, "args": []}}})
                    };
                    let tabs: Vec<Value> = arr(&step[1]).iter().map(pane).collect();
                    let data = json!({"version": 1, "sessions": [{"name": "s", "active_index": 0, "tabs": tabs}]});
                    b.adopt(&restore::parse(&data).unwrap(), shot(&step[2]));
                }
                "scan" => {
                    now = step[1].as_f64().unwrap();
                    let claude = |(k, id): (&String, &Value)| {
                        (k.clone(), Claude { id: text(id).into(), cwd: Some("/w".into()), args: vec![] })
                    };
                    let cwd = step[4].as_object().unwrap().iter();
                    let seen = Seen {
                        claude: step[3].as_object().unwrap().iter().map(claude).collect(),
                        cwd: cwd.map(|(k, c)| (k.clone(), c.as_str().map(str::to_owned))).collect(),
                    };
                    b.reconcile(shot(&step[2]), &seen, now);
                }
                "forget" => {
                    let keys: HashSet<String> = strings(&step[1]).into_iter().collect();
                    let all = strings(&step[4]).into_iter().collect();
                    b.forget(keys, step[2].as_i64(), step[3].as_str(), &all);
                }
                "lost" => b.host_lost(strings(&step[1])),
                "emptied" => assert_eq!(b.emptied(now), step[1], "{n}.{i}"),
                other => panic!("{other}"),
            }
            let got = restore::to_json(&b.record());
            assert_eq!(got, s[1], "{n}.{i}: {step}");
            assert_eq!(b.forgets, s[2].as_u64().unwrap(), "{n}.{i}: {step}");
            kept += arr(&got["sessions"]).len();
        }
    }
    assert!(kept > 200, "{kept}");
}

#[test]
fn restored_shells_wait_longer_and_fail_only_once() {
    let claude = |id: &str| Claude { id: id.into(), cwd: None, args: vec![] };
    let tabs = || shot(&json!([[1, "s", {"type": "pane", "title": "p1", "hosted": false}]]));
    let mut b = Book::default();
    let cwds = HashMap::from([("p1".to_owned(), Some("/old".to_owned()))]);
    b.restored(tabs(), vec![("p1".into(), claude("a"))], &cwds, 0.0);
    let id = |b: &Book| restore::to_json(&b.record())["sessions"][0]["tabs"][0]["root"]["claude"]["id"].clone();
    // 되살리는 중에 뜬 다른 세션이 기록을 밀어내지 않는다.
    let other = Seen { claude: HashMap::from([("p1".to_owned(), claude("b"))]), ..Seen::default() };
    b.reconcile(tabs(), &other, 100.0);
    assert_eq!(id(&b), "a");
    assert_eq!(b.record()[0].tabs[0].root.leaves()[0].cwd.as_deref(), Some("/old"));
    assert!(b.emptied(599.0) && !b.emptied(599.0));
    b.give_up("p1");
    b.reconcile(tabs(), &other, 101.0);
    assert_eq!(id(&b), "b", "사용자가 쓰기 시작한 셸은 지금 도는 것을 적는다");
}

#[test]
fn a_remote_focus_order_is_judged_like_the_original() {
    let fx = &fixture()["remote"];
    let now = fx["now"].as_i64().unwrap();
    for c in arr(&fx["apply"]) {
        let mut got = remote::apply(&c[0], ("B", "boot"), now, c[1] == true, |_, _| Some("focused".into()));
        if let Some(v) = &mut got {
            assert!(v["focusMs"].as_i64().unwrap() < 1000);
            v["focusMs"] = 0.into();
        }
        assert_eq!(got.unwrap_or_default(), c[2], "{c}");
    }
    let good = &fx["apply"][0][0];
    let late = remote::apply(good, ("B", "boot"), now, false, |_, limit| {
        assert_eq!(limit.as_millis(), 8000);
        None
    });
    assert_eq!(late.unwrap()["status"], "expired");
    for c in arr(&fx["config"]) {
        let got = remote::config(text(&c[0]).as_bytes(), "tcp:127.0.0.1:0");
        assert_eq!(got.map_or(Value::Null, |c| json!([c.origin, c.credential, c.endpoint])), c[1], "{c}");
    }
}

#[test]
fn paths_with_spaces_do_not_break_the_hook_command() {
    let dir = Dir::new("hook cmd");
    dir.put("bin/claude.exe", "");
    let mut env = pty::Env::new();
    env.set("PATH", dir.0.join("bin"));
    let exe = Path::new("C:/a b/pytmux-server.exe");
    let made = issuehook::windows_command(&dir.0.join("cc"), exe, &mut env);
    assert_eq!(made.as_deref(), Some("claude.exe --settings %PYTMUX_CC_ISSUE_SETTINGS%"));
    let named = env.get_str("PYTMUX_CC_ISSUE_SETTINGS").unwrap().to_owned();
    let file = named.strip_prefix('"').and_then(|s| s.strip_suffix('"')).unwrap();
    let v: Value = serde_json::from_slice(&std::fs::read(file).unwrap()).unwrap();
    let hook = &v["hooks"]["SessionEnd"][0]["hooks"][0];
    assert_eq!(hook["command"], "C:/a b/pytmux-server.exe");
    assert_eq!((&hook["args"], &hook["timeout"]), (&json!(["issue-hook", "session-end"]), &json!(5)));
    assert_eq!(issuehook::windows_command(&dir.0.join("a%b"), exe, &mut env), None);
}
//! 디렉터리 이동 판 — 정본 `pytmuxlib/ncd` 의 답과 맞댄다(`gen_feat_ncd_fixture.py`).

use std::collections::HashMap;

use serde_json::{Value, json};
use server::features::ncd::fs::{Fs, Item, RealFs};
use server::features::ncd::{Effect, Tree, list, pypath, visible};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/ncd.json")).expect("픽스처")
}

fn items(v: &Value) -> &[Value] {
    v.as_array().expect("목록")
}

fn text(v: &Value) -> &str {
    v.as_str().expect("글")
}

/// 생성기의 `Fake` 와 같은 가짜 나무.
struct Fake {
    nt: bool,
    cwd: String,
    drives: Vec<String>,
    dirs: HashMap<String, Vec<String>>,
}

impl Fake {
    fn new(world: &Value) -> Self {
        let nt = world["nt"].as_bool().unwrap();
        let mut dirs: HashMap<String, Vec<String>> = HashMap::new();
        for (dir, names) in world["tree"].as_object().unwrap() {
            let names: Vec<String> = items(names).iter().map(|n| text(n).to_owned()).collect();
            for bare in names.iter().filter_map(|n| n.strip_suffix(['/', '@'])) {
                dirs.entry(pypath::canon(&pypath::join(dir, bare, nt), nt)).or_default();
            }
            dirs.insert(pypath::canon(dir, nt), names);
        }
        let drives = items(&world["drives"]).iter().map(|d| text(d).to_owned()).collect();
        Self { nt, cwd: text(&world["cwd"]).to_owned(), drives, dirs }
    }

    fn at(&self, path: &str) -> Option<&Vec<String>> {
        self.dirs.get(&pypath::canon(&self.abspath(path), self.nt))
    }
}

fn home(key: &str) -> Option<String> {
    let v = match key {
        "HOME" => "/home/kim/",
        "USERPROFILE" => "C:\\Users\\kim",
        "USERNAME" => "kim",
        _ => return None,
    };
    Some(v.to_owned())
}

impl Fs for Fake {
    fn nt(&self) -> bool {
        self.nt
    }
    fn abspath(&self, path: &str) -> String {
        pypath::abspath_from(path, &self.cwd, self.nt)
    }
    fn expanduser(&self, path: &str) -> String {
        pypath::expanduser_with(path, &home, self.nt)
    }
    fn is_dir(&self, path: &str) -> bool {
        self.at(path).is_some()
    }
    fn scan(&self, path: &str) -> Option<Vec<Item>> {
        let item = |n: &String| {
            let name = n.trim_end_matches(['/', '@']).to_owned();
            let dir = n.ends_with('/');
            Item {
                path: pypath::scan_join(path, &name, self.nt),
                name,
                dir,
                dir_followed: dir || n.ends_with('@'),
            }
        };
        Some(self.at(path)?.iter().map(item).collect())
    }
    fn drives(&self) -> Vec<String> {
        self.drives.clone()
    }
}

fn worlds(doc: &Value) -> HashMap<String, Fake> {
    let all = doc["worlds"].as_object().unwrap();
    all.iter().map(|(k, w)| (k.clone(), Fake::new(w))).collect()
}

#[test]
fn paths_are_the_same_letters() {
    let doc = fixture();
    for case in items(&doc["paths"]) {
        let (p, nt) = (text(&case["p"]), case["nt"].as_bool().unwrap());
        let (d, r, t) = pypath::splitroot(p, nt);
        assert_eq!(json!([d, r, t]), case["split"], "splitroot {p:?} nt={nt}");
        assert_eq!(json!(pypath::normpath(p, nt)), case["norm"], "normpath {p:?} nt={nt}");
        assert_eq!(json!(pypath::normcase(p, nt)), case["case"], "normcase {p:?} nt={nt}");
        assert_eq!(json!(pypath::basename(p, nt)), case["base"], "basename {p:?} nt={nt}");
        assert_eq!(json!(pypath::dirname(p, nt)), case["dir"], "dirname {p:?} nt={nt}");
        for (q, want) in ["x", "", "/r", "C:y", "c:\\z", "D:w"].iter().zip(items(&case["join"])) {
            assert_eq!(&json!(pypath::join(p, q, nt)), want, "join {p:?} {q:?} nt={nt}");
        }
    }
    for case in items(&doc["users"]) {
        let (p, nt) = (text(&case["p"]), case["nt"].as_bool().unwrap());
        assert_eq!(json!(pypath::expanduser_with(p, &home, nt)), case["want"], "{case}");
    }
}

#[test]
fn listings_and_searches_are_the_same() {
    let doc = fixture();
    let worlds = worlds(&doc);
    for case in items(&doc["lists"]) {
        let fs = &worlds[text(&case["world"])];
        let got = if case.get("find").is_some() {
            list::nc_found(fs, &case["req"])
        } else {
            list::nc_list(fs, case["cwd"].as_str(), &case["req"])
        };
        assert_eq!(got, case["want"], "{} {} {}", case["world"], case["cwd"], case["req"]);
    }
}

/// 생성기의 `pack` 과 같은 모양으로 접는다.
fn pack(mut reply: Value) -> Value {
    let Some(rows) = reply.get("rows").and_then(Value::as_array).cloned() else { return reply };
    let mut at = Vec::new();
    for (i, r) in rows.iter().enumerate() {
        assert_eq!((&r["find"], &r["cols"], r.as_object().unwrap().len()), (&r["label"], &json!([]), 7));
        if rows.len() <= 60 || i % 97 == 0 || i + 3 > rows.len() {
            at.push(json!([i, r["key"], r["label"], r["depth"], r["expand"], r["tag"]]));
        }
    }
    reply["rows"] = json!({"n": rows.len(), "at": at});
    reply
}

#[test]
fn every_screen_step_is_the_same() {
    let doc = fixture();
    let worlds = worlds(&doc);
    for seq in items(&doc["screens"]) {
        let fs = &worlds[text(&seq["world"])];
        let mut tree = Tree::default();
        for step in items(&seq["steps"]) {
            let place = format!("{} · {} · {}", seq["world"], seq["name"], step["req"]);
            let got = tree.screen(fs, seq["cwd"].as_str(), &step["req"]);
            let mut effects = Vec::new();
            let want = &step["want"];
            match got {
                None => assert!(want.is_null(), "{place}"),
                Some(out) => {
                    for e in &out.effects {
                        match e {
                            Effect::Type(t) => effects.push(json!(["type", t])),
                            Effect::SplitAt(p) => {
                                effects.push(json!(["split-lr", p]));
                                effects.push(json!(["broadcast"]));
                            }
                        }
                    }
                    let mut replies = out.replies.into_iter();
                    let first = replies.next().map_or_else(|| json!([]), pack);
                    assert_eq!(&first, want, "{place}");
                    assert_eq!(replies.next(), None, "{place}");
                }
            }
            assert_eq!(json!(effects), step["effects"], "{place}");
        }
    }
}

#[test]
fn enter_always_types_cd_and_closes_without_the_picked_place() {
    let doc = fixture();
    let fs = &worlds(&doc)["posix"];
    let mut tree = Tree::default();
    tree.open_at(fs, Some("/home/kim"));
    let into = json!({"id": "ncd", "do": "into", "input": "/usr"});
    let close = json!({"t": "plugin_screen_close", "id": "ncd"});
    // 자리만 고르는 트리(파일 관리자의 F10)는 걷혔다(pytmux-1057) — Enter 는 언제나 cd 를 치고,
    // 닫힘 답은 고른 자리를 싣지 않는다. 몇 번을 눌러도 같다.
    for _ in 0..2 {
        let out = tree.screen(fs, None, &into).unwrap();
        assert_eq!(out.replies, [close.clone()]);
        assert_eq!(out.effects, [Effect::Type("cd /usr\r".into())]);
    }
    // 남의 화면은 안 집는다.
    assert_eq!(tree.screen(fs, None, &json!({"do": "open", "name": "p4changes"})), None);
    assert_eq!(tree.screen(fs, None, &json!({"id": "p4changes", "do": "close"})), None);
    assert_eq!(tree.screen(fs, None, &json!({"do": 3})), None);
    assert_eq!(visible("cd C:\\a\r\n\t"), "'cd C:\\a\\r\\n\\t'");
}

#[test]
fn the_real_disk_is_read_the_same_way() {
    let root = std::path::Path::new(env!("CARGO_TARGET_TMPDIR")).join("feat_ncd");
    for d in ["b/in", "A", ".hid", "c"] {
        std::fs::create_dir_all(root.join(d)).unwrap();
    }
    std::fs::write(root.join("file"), "x").unwrap();
    let root = pypath::abspath(&root.to_string_lossy());
    let kid = |n: &str| pypath::join(&root, n, pypath::HOST_NT);
    assert_eq!(list::list_dirs(&RealFs, &root), ["A", "b", "c"].map(kid));
    assert_eq!(list::list_dirs(&RealFs, &kid("file")), [""; 0]);
    let found = list::find(&RealFs, "in", Some(&root)).unwrap();
    assert_eq!(found, (kid("b/in").replace('/', &pypath::sep(cfg!(windows)).to_string()),
                       vec![root.clone(), kid("b")]));
    let drives = RealFs.drives();
    assert_eq!(drives.is_empty(), !cfg!(windows));
    assert!(drives.iter().all(|d| d.len() == 3 && d.ends_with(":\\")), "{drives:?}");
    // 정션은 링크가 아니라 디렉터리다(정본 `DirEntry` 와 같다). 만들 권한이 없으면 그 줄만 건너뛴다.
    #[cfg(windows)]
    {
        let link = kid("junction");
        let made = std::path::Path::new(&link).exists()
            || std::process::Command::new("cmd")
                .args(["/c", "mklink", "/J", &link, &kid("b")])
                .output()
                .is_ok_and(|o| o.status.success());
        assert!(made, "정션을 못 만들었다");
        let item = RealFs.scan(&root).unwrap().into_iter().find(|i| i.name == "junction").unwrap();
        assert!(item.dir && item.dir_followed);
        std::fs::remove_dir(&link).unwrap(); // 정션만 걷는다(가리킨 곳은 그대로다)
        assert!(std::path::Path::new(&kid("b/in")).is_dir());
    }
}

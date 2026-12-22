//! 파일 관리자 — 정본 `pytmuxlib/mdir` 의 답과 맞댄다(`gen_feat_mdir_fixture.py`).
//!
//! ⛔ 복사·이동·삭제를 실제로 한다. 나무는 언제나 `CARGO_TARGET_TMPDIR` 아래에 새로 세운다.

use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, UNIX_EPOCH};

use base64::Engine;
use serde_json::{Value, json};
use server::features::mdir::listing::{self, Entry, Packed, Tally};
use server::features::mdir::{self, Host, Panel, disk};
use server::features::ncd::{Effect, Outcome, Tree, pypath};

const NT: bool = cfg!(windows);

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/features/mdir.json")).expect("픽스처")
}

fn items(v: &Value) -> &[Value] {
    v.as_array().expect("목록")
}

fn text(v: &Value) -> &str {
    v.as_str().expect("글")
}

fn b64(v: &Value) -> Vec<u8> {
    base64::engine::general_purpose::STANDARD.decode(text(v)).expect("base64")
}

/// 생성기가 끼운 것과 같은 고정값. 시각은 UTC 다.
fn host() -> Host<'static> {
    Host {
        time: &|t| Some(chrono::DateTime::from_timestamp(t, 0)?.naive_utc()),
        drives: || vec!["C:\\".into(), "D:\\".into()],
        disk: |_| (123_456_789_012, 500_000_000_000),
    }
}

/// 시험 하나의 나무.
struct Place {
    root: String,
}

impl Place {
    fn new(name: &str, tree: &Value) -> Self {
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("feat_mdir").join(name);
        wipe(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        for t in items(tree) {
            let name = text(&t["p"]);
            let path = name.split('/').filter(|p| !p.is_empty()).fold(dir.clone(), |d, p| d.join(p));
            if name.ends_with('/') {
                std::fs::create_dir_all(&path).unwrap();
                continue;
            }
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            let mut data = match t["fill"].as_u64() {
                Some(n) => vec![b'x'; n as usize],
                None => b64(&t["b"]),
            };
            if let Some(at) = t["nul"].as_u64() {
                data[at as usize] = 0;
            }
            std::fs::write(&path, data).unwrap();
            let at = UNIX_EPOCH + Duration::from_secs(t["m"].as_u64().unwrap());
            std::fs::File::options().write(true).open(&path).unwrap().set_modified(at).unwrap();
            if t["ro"] == true {
                read_only(&path, true);
            }
        }
        Self { root: pypath::abspath(&dir.to_string_lossy()) }
    }

    /// `{R}/a/b` → 이 상자의 경로.
    fn real(&self, v: &Value) -> Value {
        match v {
            Value::String(s) => match s.strip_prefix("{R}") {
                Some(rest) => (self.root.clone() + &rest.replace('/', std::path::MAIN_SEPARATOR_STR)).into(),
                None => v.clone(),
            },
            Value::Array(a) => a.iter().map(|x| self.real(x)).collect(),
            Value::Object(o) => o.iter().map(|(k, x)| (k.clone(), self.real(x))).collect(),
            _ => v.clone(),
        }
    }

    /// ⛔ 조작이 이 나무 밖을 가리키면 하기 전에 멈춘다.
    fn guard(&self, msg: &Value) {
        let root = pypath::canon(&self.root, NT);
        for src in msg["src"].as_array().into_iter().flatten() {
            let full = pypath::canon(&pypath::abspath(text(src)), NT);
            assert!(full.starts_with(&root), "임시 나무 밖의 조작: {msg}");
        }
    }

    /// 생성기의 `norm` 과 같다 — 경로는 `{R}/…`, OS 가 지은 오류 글은 클래스까지.
    fn norm(&self, v: &Value) -> Value {
        match v {
            Value::String(s) => {
                let cut = ["[WinError ", "[Errno "].iter().filter_map(|k| s.find(k)).min();
                let s = cut.map_or_else(|| s.clone(), |i| format!("{}[…]", &s[..i]));
                let s = s.replace(&self.root.replace('\\', "\\\\"), "{R}").replace(&self.root, "{R}");
                if s == pypath::dirname(&self.root, NT) {
                    return "{P}".into();
                }
                if s.contains("{R}") { s.replace("\\\\", "/").replace('\\', "/").into() } else { s.into() }
            }
            Value::Array(a) => a.iter().map(|x| self.norm(x)).collect(),
            Value::Object(o) => {
                let mut out: Value = o.iter().map(|(k, x)| (k.clone(), self.norm(x))).collect();
                if out["cols"].as_array().is_some_and(|c| c.len() > 1 && c[0] == "<DIR>") {
                    out["cols"][1] = "".into();
                }
                if out.get("d") == Some(&Value::Bool(true)) && out.get("m").is_some() {
                    out["m"] = 0.into();
                }
                out
            }
            _ => v.clone(),
        }
    }

    fn snapshot(&self) -> Value {
        let mut out = Vec::new();
        walk(Path::new(&self.root), "", &mut out);
        out.sort();
        json!(out)
    }
}

fn walk(dir: &Path, rel: &str, out: &mut Vec<(String, String)>) {
    for entry in std::fs::read_dir(dir).unwrap() {
        let entry = entry.unwrap();
        let name = format!("{rel}{}", entry.file_name().to_string_lossy());
        if entry.path().is_dir() {
            walk(&entry.path(), &format!("{name}/"), out);
            out.push((name + "/", String::new()));
            continue;
        }
        let data = std::fs::read(entry.path()).unwrap();
        let mut crc = flate2::Crc::new();
        crc.update(&data);
        let at = entry.metadata().unwrap().modified().unwrap().duration_since(UNIX_EPOCH).unwrap().as_secs();
        out.push((name, format!("{} {:08x} {at}", data.len(), crc.sum())));
    }
}

fn read_only(path: &Path, on: bool) {
    let mut p = std::fs::metadata(path).unwrap().permissions();
    #[allow(clippy::permissions_set_readonly_false)]
    p.set_readonly(on);
    std::fs::set_permissions(path, p).unwrap();
}

/// 앞선 시험이 남긴 나무를 걷는다(읽기 전용까지).
fn wipe(dir: &Path) {
    let Ok(entries) = std::fs::read_dir(dir) else { return };
    for entry in entries {
        let entry = entry.unwrap();
        let (path, kind) = (entry.path(), entry.file_type().unwrap());
        if kind.is_dir() {
            wipe(&path);
        } else if kind.is_symlink() {
            let _ = std::fs::remove_dir(&path).or_else(|_| std::fs::remove_file(&path));
        } else {
            read_only(&path, false);
            std::fs::remove_file(&path).unwrap();
        }
    }
    read_only(dir, false);
    std::fs::remove_dir(dir).unwrap();
}

#[test]
#[cfg_attr(not(windows), ignore = "mdir fixture is generated on Windows only")]
fn every_screen_step_is_the_same() {
    let doc = fixture();
    for (i, seq) in items(&doc["screens"]).iter().enumerate() {
        let place = Place::new(&format!("s{i}"), &doc["trees"][text(&seq["tree"])]);
        let cwd = place.real(&seq["cwd"]);
        let (mut panel, mut tree) = (Panel::default(), Tree::default());
        let mut before = place.snapshot();
        for (n, step) in items(&seq["steps"]).iter().enumerate() {
            let at = format!("{} #{n} {}", seq["name"], step["req"]);
            let req = place.real(&step["req"]);
            let got = match req.get("closed") {
                Some(closed) => panel.closed(&host(), closed).map(Outcome::reply),
                None => panel.screen(&host(), &mut tree, cwd.as_str(), &req),
            };
            let effects: Vec<Value> = got.iter().flat_map(|o| &o.effects).map(|e| match e {
                Effect::Type(t) => json!(["type", t]),
                Effect::SplitAt(p) => json!(["split-lr", p]),
            }).collect();
            let replies = got.map(|o| Value::Array(o.replies));
            assert_eq!(place.norm(&json!(replies)), step["want"], "{at}");
            // cd 의 방언은 OS 의 것이다(다른 쪽은 아래 `cd` 규칙이 잰다).
            if NT || step["effects"][0][0] != "type" {
                assert_eq!(place.norm(&json!(effects)), step["effects"], "{at}");
            }
            let after = place.snapshot();
            assert_eq!(&after, step.get("left").unwrap_or(&before), "{at} — 남은 나무");
            before = after;
        }
    }
}

#[test]
#[cfg_attr(not(windows), ignore = "mdir fixture is generated on Windows only")]
fn every_request_is_the_same() {
    let doc = fixture();
    for (i, seq) in items(&doc["requests"]).iter().enumerate() {
        let place = Place::new(&format!("r{i}"), &doc["trees"][text(&seq["tree"])]);
        for step in items(&seq["steps"]) {
            let action = text(&step["action"]);
            let msg = place.real(&step["msg"]);
            place.guard(&msg);
            let got = mdir::request(&host(), action, Some(&place.root), &msg);
            let mut got = place.norm(&json!(got));
            if let Some(n) = step["want"]["text"]["len"].as_u64() {
                assert_eq!(text(&got["text"]).len() as u64, n);
                got["text"] = json!({"len": n});
            }
            if !NT && got.get("nt").is_some() {
                got["nt"] = true.into();
            }
            assert_eq!(got, step["want"], "{action} {}", step["msg"]);
            if let Some(left) = step.get("left") {
                assert_eq!(&place.snapshot(), left, "{action} {} — 남은 나무", step["msg"]);
            }
        }
    }
}

/// xz 를 «왜 못 열었나» 는 liblzma 가 앞머리를 짐작한 결과라 안 잰다.
fn no_xz(err: &Value) -> Vec<&str> {
    err.as_str().unwrap_or("").lines().filter(|l| !l.starts_with("- method xz")).collect()
}

#[test]
#[cfg_attr(not(windows), ignore = "mdir fixture is generated on Windows only")]
fn archives_list_the_same_names() {
    let doc = fixture();
    let place = Place::new("arc", &json!([]));
    for case in items(&doc["archives"]) {
        let name = text(&case["name"]);
        let mut data = Vec::new();
        flate2::read::ZlibDecoder::new(&b64(&case["z"])[..]).read_to_end(&mut data).unwrap();
        let path = Path::new(&place.root).join(name);
        std::fs::write(&path, data).unwrap();
        let got = disk::archive_msg(&path.to_string_lossy());
        // 의도한 차이: bz2·xz 는 못 푼다.
        if name.ends_with(".bz2") || name.ends_with(".txz") {
            assert_eq!((&got["err"], &got["entries"]), (&json!("arc_unsupported"), &json!([])), "{name}");
            assert!(case["err"].is_null());
            continue;
        }
        let rows: Vec<Value> = items(&got["entries"]).iter().map(|e| json!([e["n"], e["d"], e["s"]])).collect();
        let rows = if rows.len() > 100 { json!({"n": rows.len(), "last": rows.last()}) } else { json!(rows) };
        let err = place.norm(&got["err"]);
        match (err.as_str(), case["err"].as_str()) {
            (Some(e), Some(want)) if e.starts_with("UnicodeDecodeError") => assert!(want.starts_with(e), "{want}"),
            _ => assert_eq!(no_xz(&err), no_xz(&case["err"]), "{name}"),
        }
        assert_eq!(rows, case["rows"], "{name}");
    }
}

/// 어디서 잘리든·어느 바이트가 깨지든 패닉 없이 답한다.
#[test]
fn broken_archives_never_panic() {
    let doc = fixture();
    let place = Place::new("fuzz", &json!([]));
    for case in items(&doc["archives"]) {
        let name = text(&case["name"]);
        if name.starts_with("many") {
            continue;
        }
        let mut data = Vec::new();
        flate2::read::ZlibDecoder::new(&b64(&case["z"])[..]).read_to_end(&mut data).unwrap();
        let path: PathBuf = Path::new(&place.root).join(name);
        for k in 0..12usize {
            let mut bent = data.clone();
            let n = bent.len().max(1);
            if k < 4 {
                bent.truncate(n * k / 4);
            } else if let Some(b) = bent.get_mut((k * 7919) % n) {
                *b = b.wrapping_add(0x7f + k as u8);
            }
            std::fs::write(&path, bent).unwrap();
            assert_eq!(disk::archive_msg(&path.to_string_lossy())["t"], "mdir_arc");
        }
    }
}

fn entry(v: &Value) -> Entry {
    Entry {
        name: text(&v["n"]).into(),
        dir: v["d"] == true,
        size: v["s"].as_i64().unwrap(),
        mtime: v["m"].as_i64().unwrap(),
        hidden: v["h"] == true,
        readonly: false,
        exec: v["x"] == true,
    }
}

#[test]
fn listing_rules_are_the_same() {
    let doc = fixture();
    let r = &doc["rules"];
    let names: Vec<&str> = items(&r["names"]).iter().map(text).collect();
    for case in items(&r["globs"]) {
        let pattern = text(&case[0]);
        let got: String = names.iter().map(|n| if listing::fnmatch(n, pattern, true) { '1' } else { '0' }).collect();
        assert_eq!(got, case[1], "{pattern:?}");
    }
    assert!(!listing::fnmatch("A.txt", "a*", false));
    let archive: Vec<bool> = names.iter().map(|n| listing::is_archive(n)).collect();
    assert_eq!(json!(archive), r["archive"]);

    let rows: Vec<Entry> = items(&r["rows"]).iter().map(entry).collect();
    let tags: Vec<Value> =
        rows.iter().map(|e| json!([listing::row_tag(e, false), listing::row_tag(e, true)])).collect();
    assert_eq!(json!(tags), r["tags"]);
    for case in items(&r["arranged"]) {
        let masks: Vec<String> = items(&case["mask"]).iter().map(|m| text(m).into()).collect();
        let sort = text(&case["sort"]).chars().next().unwrap();
        let (dirs, files) = listing::arrange(rows.clone(), sort, case["rev"] == true, &masks);
        let names = |l: &[Entry]| l.iter().map(|e| e.name.clone()).collect::<Vec<_>>();
        assert_eq!(json!([names(&dirs), names(&files)]), case["want"], "{case}");
    }
    let arc: Vec<Packed> = items(&r["arc"]).iter().map(|e| Packed {
        name: text(&e["n"]).into(), dir: e["d"] == true, size: e["s"].as_i64().unwrap(),
    }).collect();
    for case in items(&r["levels"]) {
        let (dirs, files) = listing::arc_level(&arc, text(&case[0]));
        let files: Vec<Value> =
            files.iter().map(|f| json!({"n": f.name, "d": false, "s": f.size, "m": 0, "h": false})).collect();
        assert_eq!((json!(dirs), json!(files)), (case[1].clone(), case[2].clone()), "{case}");
    }
    let one = |v: &Value| text(v).chars().next().unwrap();
    for c in items(&r["next"]) {
        let (sort, rev) = listing::next_sort(one(&c[0]), c[1] == true, one(&c[2]));
        assert_eq!((sort, json!(rev)), (one(&c[3]), c[4].clone()), "{c}");
    }
    for c in items(&r["counts"]) {
        let files: Vec<Entry> = items(&c["files"])
            .iter()
            .map(|s| Entry { size: s.as_i64().unwrap(), ..Entry::default() })
            .collect();
        let n = |k: &str| c[k].as_i64().unwrap();
        let got = listing::counts(&Tally {
            dirs: n("dirs") as usize, files: &files, tagged: n("tagged") as usize, tagged_bytes: n("bytes"),
            free: n("free"), total: n("total"), sort: one(&c["sort"]), rev: c["rev"] == true,
            hidden: c["hidden"] == true,
        });
        assert_eq!(got, c["want"]);
    }
    for c in items(&r["human"]) {
        assert_eq!(mdir::human(c[0].as_i64().unwrap()), c[1], "{c}");
    }
    for c in items(&r["cd"]) {
        assert_eq!(mdir::cd_line(text(&c[0]), c[1] == true), c[2], "{c}");
    }
}

/// ⛔ 진짜 뿌리는 조작에 넘기지 않는다 — 판정만 따로 재고, 이음새는 **없는** 드라이브로 잰다.
#[test]
fn roots_are_refused() {
    for case in items(&fixture()["rules"]["roots"]) {
        assert_eq!(json!(disk::is_root(text(&case[0]))), case[1], "{case}");
    }
    if !NT {
        return;
    }
    let used = (Host::real().drives)();
    let free = ('E'..='Z').map(|c| format!("{c}:\\")).find(|d| !used.contains(d)).expect("빈 드라이브 글자");
    let msg = json!({"op": "delete", "src": [free]});
    let res = mdir::request(&host(), "request_mdir_op", None, &msg).unwrap();
    assert_eq!((&res["done"], &res["failed"][0][1]), (&json!(0), &json!("root")));
}

#[test]
fn a_listing_stops_at_its_limit() {
    let place = Place::new("limit", &fixture()["trees"]["seven"]);
    let got = disk::list_entries(&place.root, 3);
    assert_eq!((got.entries.len(), got.over, got.err), (3, true, None));
    assert!(!disk::list_entries(&place.root, 100).over);
}

#[test]
fn the_tree_picks_a_place_without_touching_the_shell() {
    let place = Place::new("tree", &fixture()["trees"]["two"]);
    let (mut panel, mut tree) = (Panel::default(), Tree::default());
    let mut go = |tree: &mut Tree, req: Value| panel.screen(&host(), tree, Some(&place.root), &req).unwrap();
    go(&mut tree, json!({"do": "open", "name": "mdir"}));
    let spec = go(&mut tree, json!({"id": "mdir", "do": "tree"})).replies.remove(0);
    let at = spec["selected"].as_u64().unwrap() as usize;
    assert_eq!((&spec["id"], &spec["rows"][at]["key"]), (&json!("ncd"), &json!(place.root)));
    let pick = pypath::join(&place.root, "src", NT);
    let out = tree.screen(&server::features::ncd::fs::RealFs, None,
                          &json!({"id": "ncd", "do": "into", "input": pick})).unwrap();
    assert!(out.effects.is_empty(), "고르기만 하는 트리가 셸에 쳤다");
    let spec = panel.closed(&host(), &out.replies[0]).unwrap();
    assert_eq!(spec["i18n"]["title"]["args"]["path"], json!(pick));
}

#[test]
fn the_root_key_goes_to_the_top_of_the_drive() {
    let place = Place::new("root", &json!([]));
    let (mut panel, mut tree) = (Panel::default(), Tree::default());
    panel.screen(&host(), &mut tree, Some(&place.root), &json!({"do": "open", "name": "m"}));
    let spec = panel.screen(&host(), &mut tree, None, &json!({"id": "mdir", "do": "root"})).unwrap().replies.remove(0);
    let top = format!("{}{}", pypath::drive(&place.root, NT), pypath::sep(NT));
    assert_eq!(spec["i18n"]["title"]["args"]["path"], json!(top));
}

/// 이 상자의 진짜 값 — 시험이 끼우지 않는 자리도 도는가.
#[test]
fn the_real_host_answers() {
    let place = Place::new("host", &json!([]));
    let real = Host::real();
    let (free, total) = (real.disk)(&place.root);
    assert!(0 < free && free <= total, "{free}/{total}");
    assert_eq!((real.disk)(&pypath::join(&place.root, "none", NT)), (0, 0));
    assert_eq!((real.drives)().is_empty(), !NT);
    assert!((real.time)(1_700_000_000).is_some());
}

/// 대상 쪽의 정션·링크를 따라가지 않는다 — 따라가면 대상 디렉터리 **밖**에 쓴다.
#[cfg(windows)]
#[test]
fn a_junction_is_never_walked_through_when_deleting() {
    let tree = json!([{"p": "out/keep", "b": "eA==", "m": 1_700_000_000}, {"p": "in/dir/f", "b": "eA==", "m": 1_700_000_000}]);
    let place = Place::new("junction", &tree);
    let at = |p: &str| pypath::join(&place.root, p, true);
    let link = at("in\\dir\\j");
    let made = std::process::Command::new("cmd").args(["/c", "mklink", "/J", &link, &at("out")]).output().unwrap();
    assert!(made.status.success(), "정션을 못 만들었다");
    let order = |op: &str, src: String, dst: &str| json!({"op": op, "src": [src], "dst": dst});
    // 정션 자체는 지우기를 거절한다(정본 `rmtree` 와 같다).
    let res = mdir::request(&host(), "request_mdir_op", None, &order("delete", link.clone(), "")).unwrap();
    assert_eq!(res["failed"][0][1], "OSError: Cannot call rmtree on a symbolic link");
    // 품은 디렉터리를 지우면 정션만 걷히고 가리킨 곳은 그대로다.
    let res = mdir::request(&host(), "request_mdir_op", None, &order("delete", at("in"), "")).unwrap();
    assert_eq!((&res["done"], &res["failed"]), (&json!(1), &json!([])));
    assert_eq!(place.snapshot()[0][0], "out/");
    assert_eq!(place.snapshot()[1][0], "out/keep");
}

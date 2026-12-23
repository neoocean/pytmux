//! 정본이 쓴 상태 파일을 읽어 다시 쓰면 같은 글자가 나온다.
//!
//! 픽스처: `python3 client/scripts/gen_srv_persist_fixture.py`

use std::cell::RefCell;
use std::collections::HashMap;

use serde_json::{Map, Value, json};
use server::cmd::Options;
use server::persist::json::{dumps, parse};
use server::persist::resume::{self, Identity, VERSION};
use server::tree::{Leaf, PaneId, ResumeSource, Tree};
use vt::pane::{Pane, PaneOptions};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/persist/persist.json")).unwrap()
}

fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap()
}

#[test]
fn numbers_and_strings_are_spelled_like_python() {
    let f = fixture();
    let floats = f["json"]["floats"].as_array().unwrap();
    assert!(floats.len() > 300);
    for row in floats {
        let v = f64::from_bits(u64::from_str_radix(row[0].as_str().unwrap(), 16).unwrap());
        assert_eq!(dumps(&json!(v)), row[1], "{v:e}");
    }
    for row in f["json"]["values"].as_array().unwrap() {
        let raw = row.as_str().unwrap();
        assert_eq!(dumps(&parse(raw.as_bytes()).unwrap()), raw);
    }
}

/// 잎마다 번호를 매기고 제목을 적어 둔다.
fn plain_leaf(titles: &RefCell<HashMap<PaneId, String>>, m: &Map<String, Value>) -> Leaf {
    let id = titles.borrow().len() as PaneId + 1;
    titles.borrow_mut().insert(id, m["title"].as_str().unwrap().into());
    Leaf::shell(id, 80, 24)
}

#[test]
fn a_layout_file_survives_a_round_trip_through_the_tree() {
    let f = fixture();
    let titles = RefCell::default();
    let mut tree = Tree::new();
    let r = tree.restore_layout(&parse(text(&f, "layout").as_bytes()).unwrap(), &mut |m| {
        Ok(Some(plain_leaf(&titles, m)))
    });
    assert!(r.discarded.is_empty());
    let out = tree.export_layout(&mut |p| titles.borrow()[&p].clone());
    assert_eq!(dumps(&out), text(&f, "layout"));
    assert_eq!(dumps(&parse(text(&f, "slots").as_bytes()).unwrap()), text(&f, "slots"));
}

#[test]
fn an_options_file_survives_a_round_trip() {
    let f = fixture();
    let files = f["opts"].as_array().unwrap();
    assert_eq!(files.len(), 2);
    for raw in files.iter().filter_map(Value::as_str) {
        let loaded = Options::load(&parse(raw.as_bytes()).unwrap());
        assert_eq!(dumps(&loaded.options.to_json()), raw);
    }
}

struct Panes {
    list: HashMap<PaneId, (Pane, Identity, String, Map<String, Value>)>,
    images: usize,
}

impl ResumeSource for Panes {
    fn title(&self, pane: PaneId) -> String {
        self.list[&pane].2.clone()
    }
    fn size(&self, _pane: PaneId) -> (i32, i32) {
        (80, 24)
    }
    fn resume_key(&self, pane: PaneId) -> i64 {
        self.list[&pane].1.key()
    }
    fn export(&mut self, pane: PaneId) -> Value {
        let (p, id, title, carry) = &self.list[&pane];
        resume::pane_state(p.export_state_with(&mut self.images), *id, title, carry)
    }
}

/// 화면까지 되살렸다가 다시 적는다. 셸을 찾는 번호, 뜻을 모르는 칸, 활성 패널도 그대로여야 한다.
#[test]
fn a_resume_file_survives_a_round_trip_through_live_panes() {
    let f = fixture();
    let raw = text(&f, "resume");
    let data = parse(raw.as_bytes()).unwrap();
    let panes = RefCell::new(HashMap::new());
    let mut tree = Tree::new();
    let r = tree.restore_resume(
        &data,
        &mut |m| {
            let state = &m["pane"];
            let ps = state.as_object().unwrap();
            let (cols, rows) = (ps["cols"].as_u64().unwrap(), ps["rows"].as_u64().unwrap());
            let mut p = Pane::new(cols as usize, rows as usize, PaneOptions::default());
            p.import_state(state);
            let id = panes.borrow().len() as PaneId + 1;
            let title = ps["title"].as_str().unwrap().to_owned();
            panes.borrow_mut().insert(id, (p, resume::identity(ps), title, resume::carried(ps)));
            Ok(Some(Leaf::shell(id, cols as i32, rows as i32)))
        },
        &|p| panes.borrow()[&p].1.key(),
    );
    assert!(r.discarded.is_empty());
    let list = panes.into_inner();
    let ids: Vec<_> = (1..=4).map(|i| list[&i].1).collect();
    let inherited = Identity::Inherited { fd: 14, pid: 4004 };
    assert_eq!(ids, [Identity::Host(7), Identity::Host(8), Identity::Host(9), inherited]);
    let mut src = Panes { list, images: 1 << 20 };
    let out = json!({
        "version": VERSION, "sessions": tree.export_resume_sessions(&mut src), "remotes": data["remotes"],
    });
    let got = dumps(&out);
    if got != raw {
        let at = got.bytes().zip(raw.bytes()).take_while(|(a, b)| a == b).count();
        let near = |s: &str| String::from_utf8_lossy(&s.as_bytes()[at.saturating_sub(80)..(at + 80).min(s.len())]).into_owned();
        panic!("{at}번째 글자부터 다르다\n정본 {}\n우리 {}", near(raw), near(&got));
    }
}

/// 재시작 파일은 신뢰 경계다.
#[test]
fn an_unusable_shell_identity_is_refused() {
    let id = |v: Value| resume::identity(v.as_object().unwrap());
    for v in [
        json!({}),
        json!({"host_pane_id": "7"}),
        json!({"host_pane_id": true, "master_fd": 5, "child_pid": 9}),
        json!({"master_fd": -1, "child_pid": 9}),
        json!({"master_fd": 5, "child_pid": 0}),
        json!({"master_fd": true, "child_pid": 9}),
        json!({"master_fd": 5.0, "child_pid": 9}),
    ] {
        assert_eq!(id(v.clone()), Identity::None, "{v}");
    }
}

//! 세션 트리와 레이아웃을 정본의 답과 맞댄다.
//!
//! 픽스처는 `client/scripts/gen_layout_fixture.py` 가 정본(`pytmuxlib`)을 직접 돌려 뽑는다.
//! 같은 조작 열을 [`Tree`] 에 먹이고 **단계마다** 모든 세션의 트리와 `layout` 메시지의 기하 칸,
//! PTY 에 적용할 크기를 비교한다.

use std::cell::RefCell;

use serde_json::{Map, Value, json};
use server::tree::*;

fn fixture() -> Value {
    let text = include_str!("fixtures/tree/layout.json");
    serde_json::from_str(text).expect("픽스처를 못 읽는다")
}

fn arr<'a>(v: &'a Value, key: &str) -> &'a Vec<Value> {
    v[key].as_array().unwrap_or_else(|| panic!("{key} 가 배열이 아니다"))
}

fn int(v: &Value) -> i64 {
    v.as_i64().unwrap_or_else(|| panic!("정수가 아니다: {v}"))
}

fn i32_of(v: &Value) -> i32 {
    int(v) as i32
}

fn rect(v: &Value) -> Rect {
    Rect::new(i32_of(&v[0]), i32_of(&v[1]), i32_of(&v[2]), i32_of(&v[3]))
}

/// 값 비교. 실수는 읽을 때 마지막 자리가 흔들릴 수 있어 아주 작은 차이를 봐준다.
fn same(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => match (x.as_i64(), y.as_i64()) {
            (Some(x), Some(y)) => x == y,
            _ => (x.as_f64().unwrap() - y.as_f64().unwrap()).abs() < 1e-12,
        },
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y).all(|(p, q)| same(p, q))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len() && x.iter().all(|(k, p)| y.get(k).is_some_and(|q| same(p, q)))
        }
        _ => a == b,
    }
}

#[track_caller]
fn check(what: &str, got: &Value, want: &Value) {
    assert!(same(got, want), "{what}\n  우리: {got}\n  정본: {want}");
}

// ── 상태 없는 표 ────────────────────────────────────────────────────────

#[test]
fn rect_tables_match() {
    let f = fixture();
    for row in arr(&f, "rects") {
        let orient = Orient::from_wire(row[0].as_str().unwrap());
        let (a, b, d) = child_rects(orient, row[1].as_f64().unwrap(), rect(&row[2]));
        check(&row.to_string(), &json!([a.to_json(), b.to_json(), d.to_json()]), &row[3]);
    }
    for row in arr(&f, "content_rects") {
        let c = content_rect(rect(&row[0]), row[1] == true, row[2] == true);
        let got = json!([c.rect.x, c.rect.y, c.rect.w, c.rect.h, c.boxed.map(Rect::to_json), c.titled]);
        check(&row.to_string(), &got, &row[3]);
    }
    for row in arr(&f, "popups") {
        let want = |v: &Value| v.as_i64().map(|n| n as i32);
        let r = popup_rect(i32_of(&row[0]), i32_of(&row[1]), want(&row[2]), want(&row[3]));
        check(&row.to_string(), &r.to_json(), &row[4]);
    }
}

#[test]
fn shared_grid_size_matches() {
    let f = fixture();
    for row in arr(&f, "sizes") {
        let mode = WindowSize::parse(row[0].as_str().unwrap()).unwrap();
        let views: Vec<ClientView> = row[1].as_array().unwrap()
            .iter()
            .map(|v| ClientView {
                cols: i32_of(&v[0]),
                rows: i32_of(&v[1]),
                last_active: v[2].as_f64().unwrap(),
                focus_at: v[3].as_f64().unwrap(),
            })
            .collect();
        let (c, r) = session_size(&views, mode);
        check(&row.to_string(), &json!([c, r]), &row[2]);
    }
    assert_eq!(WindowSize::default(), WindowSize::Focused);
}

// ── 조작 열 ─────────────────────────────────────────────────────────────

struct Sim {
    tree: Tree,
    cur: Option<SessionId>,
    cols: i32,
    rows: i32,
    single_border: bool,
}

impl Sim {
    fn new(cols: i32, rows: i32) -> Self {
        Self { tree: Tree::new(), cur: None, cols, rows, single_border: true }
    }

    fn s(&mut self) -> &mut Session {
        self.tree.session_mut(self.cur.expect("세션이 없다")).expect("세션이 없다")
    }

    fn w(&mut self) -> &mut Window {
        self.s().active_window_mut().expect("창이 없다")
    }

    fn gone(&mut self, r: Option<Removed>) {
        if let Some(d) = r.and_then(|r| r.dropped)
            && self.cur == Some(d.session)
        {
            self.cur = d.fallback;
        }
    }

    /// 정본의 돌려주는 값과 견줄 것. 안 견주는 조작은 Null.
    fn apply(&mut self, op: &Value) -> Value {
        let text = |k: &str| op[k].as_str().unwrap_or_default();
        let num = |k: &str| int(&op[k]);
        let tri = |k: &str| op[k].as_bool();
        let on = |k: &str| op[k] == true;
        let orient = Orient::from_wire(text("orient"));
        let (cols, rows) = (self.cols, self.rows);
        let shell = |c: i32, r: i32| Leaf::shell(int(&op["new"]), c, r);
        let id = self.cur;
        let sid = || id.expect("세션이 없다");
        match text("do") {
            "view" => (self.cols, self.rows) = (num("cols") as i32, num("rows") as i32),
            "single_border" => self.single_border = on("on"),
            "new_session" => {
                self.cur = Some(self.tree.new_session(op["name"].as_str(), shell(cols, rows)));
            }
            "switch_session" => {
                let hit = self.tree.by_name(text("name"));
                self.cur = hit.or(self.cur);
                return hit.is_some().into();
            }
            "rename_session" => {
                self.tree.rename_session(sid(), text("name"));
            }
            "kill_session" => {
                let hit = self.tree.by_name(text("name"));
                let r = hit.and_then(|h| self.tree.kill_session(h));
                self.gone(r);
            }
            "split" => {
                let size = self.tree.split_spawn_size(sid(), orient, (cols, rows));
                let Some((c, r)) = size else {
                    assert!(op.get("new").is_none(), "정본은 나눴다");
                    return Value::Null;
                };
                assert!(self.tree.split(sid(), orient, shell(c, r)));
                return json!([c, r]);
            }
            "remove_pane" => {
                let r = self.tree.remove_pane(num("pane"));
                assert!(r.as_ref().is_some_and(|r| r.panes.contains(&num("pane"))));
                self.gone(r);
            }
            "resize" => self.w().resize_split(num("split"), op["ratio"].as_f64().unwrap()),
            "resize_dir" => self.w().resize_dir(text("dir"), op["cells"].as_f64().unwrap()),
            "rotate" => self.w().rotate(on("fwd")),
            "swap_pane" => self.w().swap_active(on("fwd")),
            "swap_ids" => return self.w().swap_ids(num("a"), num("b")).into(),
            "break" => {
                self.tree.break_pane(sid());
            }
            "join" => {
                self.tree.join_pane(sid(), op["src"].as_i64(), orient);
            }
            "move_to_tab" => {
                return self.tree.move_pane_to_tab(sid(), num("pane"), num("to")).into();
            }
            "zoom" => self.w().toggle_zoom(),
            "select_layout" => self.tree.select_layout(sid(), text("preset")),
            "cycle_layout" => self.tree.cycle_layout(sid()),
            "select_dir" => self.w().select_dir(text("dir")),
            "select_id" => {
                self.w().set_active(num("pane"));
            }
            "cycle_pane" => self.w().cycle(),
            "last_pane" => self.w().toggle_last(),
            "new_tab" => {
                self.tree.new_tab(sid(), shell(cols, rows));
            }
            "content_tab" => match (self.s().content_tab(text("kind")), op["new"].as_i64()) {
                (Some(i), None) => self.s().select(i as i64),
                (None, Some(pane)) => {
                    let c = Content { kind: text("kind").into(), args: Map::new() };
                    let leaf = Leaf::content(pane, cols, rows, c);
                    self.tree.new_content_tab(sid(), &format!("{} 탭", text("kind")), leaf);
                }
                (None, None) => assert_eq!(text("kind"), "gone"),
                (Some(_), Some(_)) => panic!("정본은 새로 열었다"),
            },
            "kill_tab" => {
                let r = self.tree.kill_active_tab(sid());
                self.gone(r);
            }
            "select_tab" => self.s().select(num("index")),
            "next_tab" => self.s().select_next(),
            "prev_tab" => self.s().select_prev(),
            "last_tab" => self.s().select_last(),
            "move_tab_active" => self.s().move_active(num("to")),
            "swap_tab" => self.s().swap_active(num("to")),
            "move_tab" => self.s().move_tab(num("index"), num("to")),
            "move_current" => self.s().move_current(text("where")),
            "set_pinned" => self.s().set_pinned(num("index"), on("on")),
            "toggle_pin" => self.s().toggle_pin(op["index"].as_i64()),
            "sync" => self.w().sync = tri("value").unwrap_or(!self.w().sync),
            "border_status" => {
                self.w().border_status = tri("value").unwrap_or(!self.w().border_status);
            }
            "auto_rename" => self.w().auto_rename = tri("value").unwrap_or(!self.w().auto_rename),
            "monitor" => self.s().set_monitor(text("which"), tri("value")),
            "rename_tab" => {
                self.s().rename_active(text("name"));
            }
            "popup" => {
                self.s().popup = Some(Popup {
                    pane: num("new"),
                    title: "팝업".into(),
                    cmd: "x".into(),
                    want_w: op["w"].as_i64().map(|n| n as i32),
                    want_h: op["h"].as_i64().map(|n| n as i32),
                });
            }
            "popup_close" => self.s().popup = None,
            "save_restore" => {
                let saved = self.tree.export_layout(&mut |_| "shell".into());
                check("layout.json", &strip_titles(&saved), &strip_titles(&op["saved"]));
                // 정본은 같은 서버에서 세션 목록만 비웠다 — 번호표는 이어진다.
                for id in self.tree.sessions().iter().map(Session::id).collect::<Vec<_>>() {
                    self.tree.kill_session(id);
                }
                let mut news = arr(op, "news").iter().map(int);
                let r = self.tree.restore_layout(&op["saved"], &mut |m| {
                    Ok(revive(m, &mut news, 80, 24))
                });
                assert!(r.discarded.is_empty());
                self.cur = self.tree.first();
            }
            "load_node" => {
                let mine = export_layout_node(self.w(), &mut |_| "shell".into());
                check("slots.json", &strip_titles(&mine), &strip_titles(&op["spec"]));
                let mut news = arr(op, "news").iter().map(int);
                let make = &mut |m: &Map<String, Value>| Ok(revive(m, &mut news, cols, rows));
                let built = self.tree.build_window(&op["spec"], make).unwrap();
                match built {
                    None => {}
                    Some(w) if op["new_tab"] == true => {
                        self.tree.append_window(sid(), "n", w);
                    }
                    Some(w) => {
                        let had = self.w().panes();
                        assert_eq!(self.tree.replace_window(sid(), w), Some(had));
                    }
                }
            }
            "export" => {
                let tabs = self.tree.sessions().iter().flat_map(|s| s.tabs());
                let contents = tabs
                    .filter(|t| t.window.content_kind().is_some())
                    .flat_map(|t| t.window.panes())
                    .collect();
                return strip_sizes(&self.tree.export_resume_sessions(&mut Src { contents }));
            }
            other => panic!("모르는 조작 {other}"),
        }
        Value::Null
    }

    fn state(&self) -> Value {
        for t in self.tree.sessions().iter().flat_map(|s| s.tabs()) {
            t.window.check().unwrap();
        }
        state(&self.tree)
    }

    fn layout(&mut self) -> Value {
        let (cols, rows) = session_size(
            &[ClientView { cols: self.cols, rows: self.rows, last_active: 0.0, focus_at: 0.0 }],
            WindowSize::Smallest,
        );
        let Some(id) = self.cur else { return Value::Null };
        let g = self.tree.layout(id, cols, rows, self.single_border).expect("창이 없다");
        let mut msg = g.to_msg(&mut |_, m| {
            m.remove("title");
        });
        for t in msg["titlebars"].as_array_mut().unwrap() {
            t.as_object_mut().unwrap().remove("title");
        }
        msg["resizes"] = g.resizes().map(|(p, c, r)| json!([p, c, r])).collect();
        msg
    }
}

/// 저장된 잎을 되살린다: 콘텐츠면 아는 종류만, 아니면 새 셸.
fn revive(
    m: &Map<String, Value>,
    news: &mut dyn Iterator<Item = i64>,
    cols: i32,
    rows: i32,
) -> Option<Leaf> {
    match m.get("content") {
        Some(c) => {
            let c = content_from_spec(c).filter(|c| c.kind != "gone")?;
            Some(Leaf::content(news.next().expect("정본은 패널을 덜 만들었다"), cols, rows, c))
        }
        None => Some(Leaf::shell(news.next().expect("정본은 셸을 덜 띄웠다"), cols, rows)),
    }
}

fn strip_titles(v: &Value) -> Value {
    match v {
        Value::Object(m) => m
            .iter()
            .filter(|(k, _)| *k != "title")
            .map(|(k, v)| (k.clone(), strip_titles(v)))
            .collect(),
        Value::Array(a) => a.iter().map(strip_titles).collect(),
        _ => v.clone(),
    }
}

/// 저장 형식에서 다시 읽은 트리를 픽스처 모양(`[id, orient, ratio, a, b]` · 잎은 번호)으로.
/// 분할 번호는 저장 형식에 없어 배치에서 얻는다.
fn node_json(w: &Window) -> Value {
    fn walk(v: &Value, splits: &mut dyn Iterator<Item = i64>) -> Value {
        if v["type"] == "split" {
            let id = splits.next().unwrap();
            let a = walk(&v["a"], splits);
            let b = walk(&v["b"], splits);
            json!([id, v["orient"], v["ratio"], a, b])
        } else {
            v["title"].as_str().unwrap().parse::<i64>().unwrap().into()
        }
    }
    let mut full = w.clone();
    full.zoomed = false;
    let ids: Vec<i64> =
        full.compute_layout(Rect::new(0, 0, 80, 24)).1.iter().map(|d| d.split_id).collect();
    let spec = export_layout_node(w, &mut |p| p.to_string());
    walk(&spec, &mut ids.into_iter())
}

fn state(tree: &Tree) -> Value {
    tree.sessions()
        .iter()
        .map(|s| {
            let tabs: Vec<Value> = s
                .tabs()
                .iter()
                .map(|t| {
                    let w = &t.window;
                    let bits: String = [
                        w.zoomed,
                        w.sync,
                        w.border_status,
                        w.auto_rename,
                        t.pinned(),
                        t.monitor_activity,
                        t.monitor_bell,
                    ]
                    .iter()
                    .map(|b| if *b { '1' } else { '0' })
                    .collect();
                    json!([t.wid(), t.name, bits, w.layout_idx, w.active_pane(), w.panes(),
                           node_json(w)])
                })
                .collect();
            json!([s.name(), s.active_index(), s.last_index(), tabs])
        })
        .collect()
}

#[test]
fn scripted_and_random_operations_match() {
    let f = fixture();
    let (mut steps, mut layouts) = (0, 0);
    for case in arr(&f, "cases") {
        let name = case["name"].as_str().unwrap();
        let mut sim = Sim::new(i32_of(&case["cols"]), i32_of(&case["rows"]));
        for (i, step) in arr(case, "steps").iter().enumerate() {
            let what = format!("{name} #{i} {}", step["op"]);
            let ret = sim.apply(&step["op"]);
            if let Some(want) = step.get("ret") {
                // 콘텐츠 패널의 크기는 정본에서 화면을 따르고 여기 원천은 고정값이라 안 견준다.
                check(&format!("{what} — 답"), &ret, &strip_sizes(want));
            }
            check(&format!("{what} — 트리"), &sim.state(), &step["state"]);
            steps += 1;
            if let Some(want) = step.get("layout") {
                check(&format!("{what} — 배치"), &sim.layout(), want);
                layouts += 1;
            }
        }
        let tree = sim.tree.tree_msg(&mut |p| json!({ "id": p }));
        check(&format!("{name} — tree"), &tree, &case["tree_msg"]);
    }
    assert!(steps >= 1000 && layouts >= 800, "덜 쟀다: 단계 {steps} · 배치 {layouts}");
}

// ── 되살리기 ────────────────────────────────────────────────────────────

struct Src {
    contents: Vec<PaneId>,
}

impl ResumeSource for Src {
    fn title(&self, _: PaneId) -> String {
        String::new()
    }
    fn size(&self, _: PaneId) -> (i32, i32) {
        (80, 24)
    }
    fn resume_key(&self, pane: PaneId) -> i64 {
        if self.contents.contains(&pane) { -1 } else { pane + 1000 }
    }
    fn export(&mut self, pane: PaneId) -> Value {
        json!({"host_pane_id": pane + 1000, "cols": 80, "rows": 24})
    }
}

#[test]
fn resume_state_round_trips_like_the_original() {
    let f = fixture();
    let mut discarded = 0;
    for (n, case) in arr(&f, "resume").iter().enumerate() {
        let alive: Vec<i64> = arr(case, "alive").iter().map(int).collect();
        // 정본이 되살린 패널의 번호는 만든 순서다(죽은 패널은 번호를 안 쓴다).
        let keys: RefCell<Vec<i64>> = RefCell::default();
        let mut tree = Tree::new();
        let report = tree.restore_resume(
            &json!({"sessions": case["data"]}),
            &mut |m| {
                let mut keys = keys.borrow_mut();
                let next = keys.len() as i64 + 1;
                if let Some(c) = m.get("content") {
                    let known = content_from_spec(c).filter(|c| c.kind != "gone");
                    return Ok(known.map(|c| {
                        keys.push(-1);
                        Leaf::content(next, 80, 24, c)
                    }));
                }
                let key = m.get("pane").ok_or(())?["host_pane_id"].as_i64().ok_or(())?;
                Ok(alive.contains(&key).then(|| {
                    keys.push(key);
                    Leaf::shell(next, 80, 24)
                }))
            },
            &|p| keys.borrow()[p as usize - 1],
        );
        check(&format!("되살리기 {n}"), &state(&tree), &case["state"]);
        // 만든 패널은 전부 트리에 있거나 버렸다고 말한다.
        let mut all = tree.all_panes();
        all.extend(&report.discarded);
        all.sort_unstable();
        let made: Vec<i64> = (1..=keys.borrow().len() as i64).collect();
        assert_eq!(all, made, "되살리기 {n}: 샌 패널");
        discarded += report.discarded.len();
        for t in tree.sessions().iter().flat_map(|s| s.tabs()) {
            t.window.check().unwrap();
        }
    }
    assert!(discarded > 0, "망가진 탭을 한 번도 안 버렸다");
}

fn strip_sizes(v: &Value) -> Value {
    match v {
        Value::Object(m) => m
            .iter()
            .filter(|(k, _)| !matches!(k.as_str(), "title" | "cols" | "rows"))
            .map(|(k, v)| (k.clone(), strip_sizes(v)))
            .collect(),
        Value::Array(a) => a.iter().map(strip_sizes).collect(),
        _ => v.clone(),
    }
}

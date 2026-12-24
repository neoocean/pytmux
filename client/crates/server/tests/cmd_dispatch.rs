//! 명령 열을 돌려 **바깥일·트리·클라 상태·저장한 파일**을 단계마다 정본과 견준다.
//!
//! 픽스처는 `client/scripts/gen_srv_cmd_fixture.py` 가 정본의 `_handle_cmd`·`handle_control` 을
//! 직접 돌려 뽑는다.

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};
use server::cmd::dispatch::REMOTE_FIRST;
use server::cmd::*;
use server::tree::*;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/cmd/cmd.json")).expect("픽스처를 못 읽는다")
}

fn arr<'a>(v: &'a Value, key: &str) -> &'a Vec<Value> {
    v[key].as_array().unwrap_or_else(|| panic!("{key} 가 배열이 아니다"))
}

/// 값 비교. 실수는 셈의 마지막 자리가 흔들릴 수 있어 아주 작은 차이를 접는다.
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

/// 시키는 일을 적기만 하는 바깥.
#[derive(Default)]
struct Fake {
    next: PaneId,
    events: Vec<Value>,
    casts: Vec<(usize, SessionId)>,
    closed: Vec<PaneId>,
    whole: bool,
    contents: Vec<PaneId>,
    titles: BTreeMap<PaneId, String>,
    renamed: Vec<(PaneId, String)>,
    fg: BTreeMap<PaneId, String>,
    shell_only: bool,
    hold: bool,
    no_restart: bool,
    no_spawn: bool,
    revive: bool,
    opts: Option<Value>,
    slots: Option<Value>,
    layout: Option<Value>,
    body: Option<String>,
}

impl Fake {
    fn note(&mut self, v: Value) {
        self.events.push(v);
    }
    fn take(&mut self) -> PaneId {
        self.next += 1;
        self.next
    }
}

impl Host for Fake {
    fn send(&mut self, client: ClientId, msg: Value) {
        self.note(json!(["send", client.0, msg]));
    }
    fn send_full(&mut self, client: ClientId) {
        self.note(json!(["full", client.0, false]));
    }
    fn broadcast(&mut self, session: SessionId) {
        self.casts.push((self.events.len(), session));
        self.note(Value::Null);
    }
    fn send_tab_preview(&mut self, client: ClientId, wid: i64) {
        self.note(json!(["send", client.0, {"t": "preview", "wid": wid}]));
    }
    fn spawn_pane(&mut self, r: SpawnReq) -> Result<PaneId, String> {
        if self.no_spawn {
            return Err("셸이 없다".into());
        }
        let id = self.take();
        self.note(json!(["spawn", id, r.cols, r.rows, r.cwd, r.cmd, r.keep_shell]));
        Ok(id)
    }
    fn content_pane(&mut self, c: i32, r: i32, kind: &str, args: &Map<String, Value>) -> PaneId {
        let id = self.take();
        self.contents.push(id);
        self.note(json!(["content", id, c, r, kind, args]));
        id
    }
    fn close_panes(&mut self, panes: &[PaneId], scope: CloseScope) -> usize {
        let shells: Vec<PaneId> =
            panes.iter().copied().filter(|p| !self.contents.contains(p)).collect();
        for p in &shells {
            assert!(!self.closed.contains(p), "두 번 닫았다 {p}");
        }
        self.closed.extend(&shells);
        self.whole |= matches!(scope, CloseScope::TabTree(_));
        if self.shell_only { shells.len() } else { 0 }
    }
    fn respawn_pane(&mut self, pane: PaneId) {
        self.note(json!(["respawn", pane]));
    }
    fn pane_cwd(&mut self, pane: PaneId) -> Option<String> {
        Some(format!("/cwd/{pane}"))
    }
    fn foreground(&mut self, pane: PaneId) -> Option<String> {
        self.fg.get(&pane).cloned()
    }
    fn pane_title(&self, pane: PaneId) -> String {
        self.titles.get(&pane).cloned().unwrap_or_else(|| "shell".into())
    }
    fn set_pane_title(&mut self, pane: PaneId, title: &str) {
        self.titles.insert(pane, title.into());
    }
    fn pane_overview(&self, pane: PaneId) -> Value {
        json!({ "id": pane })
    }
    fn pane_lines(&self, pane: PaneId, history: bool) -> Vec<String> {
        if history {
            return vec![format!("옛 {pane}"), String::new(), String::new()];
        }
        vec!["화면".into(), "글".into(), String::new()]
    }
    fn extract_range(&self, p: PaneId, a: (i64, i64), b: (i64, i64)) -> String {
        let at = || format!("{p}:({}, {}, {}, {})", a.0, a.1, b.0, b.1);
        self.body.clone().unwrap_or_else(at)
    }
    fn clear_history(&mut self, pane: PaneId) {
        self.note(json!(["clear", pane]));
    }
    fn reset_view(&mut self, pane: PaneId) {
        self.note(json!(["reset", pane]));
    }
    fn paste(&mut self, pane: PaneId, text: &str) {
        self.note(json!(["paste", pane, text]));
    }
    fn hold_paste(&mut self, _: ClientId, _: Option<PaneId>, _: &str) -> bool {
        self.hold
    }
    fn write_pane(&mut self, pane: PaneId, bytes: &[u8]) {
        let latin: String = bytes.iter().map(|b| *b as char).collect();
        self.note(json!(["write", pane, latin]));
    }
    fn pipe_pane(&mut self, pane: PaneId, cmd: &str) {
        self.note(json!(["pipe", pane, cmd]));
    }
    fn redraw(&mut self, panes: Option<&[PaneId]>) {
        self.note(json!(["redraw", panes]));
    }
    fn content_title(&self, kind: &str) -> Option<String> {
        ["info", "stats"].contains(&kind).then(|| format!("{kind} 탭"))
    }
    fn content_data(&mut self, kind: &str) -> Option<Map<String, Value>> {
        (kind == "info").then(|| Map::from_iter([("k".to_string(), Value::from(kind))]))
    }
    fn plugin_screen(&mut self, client: ClientId, _: SessionId, req: Value) -> bool {
        let known = req["name"] == "ncd" || req["id"] == "ncd";
        self.note(json!(["screen", client.0, req]));
        known
    }
    fn overlay_action(&mut self, _: SessionId, name: &str, p: PaneId, act: &Value, st: &mut Value) {
        st["n"] = json!(st["n"].as_i64().unwrap_or(0) + 1);
        self.note(json!(["overlay", name, p, act]));
    }
    fn set_prompt_clear(&mut self, pane: PaneId, value: Option<bool>) -> bool {
        self.note(json!(["prompt_clear", pane, value]));
        value.unwrap_or(true)
    }
    fn tab_renamed(&mut self, pane: PaneId, name: &str) {
        self.renamed.push((pane, name.into()));
    }
    fn set_remote_pinned(&mut self, _: SessionId, index: i64, value: Option<bool>) {
        self.note(json!(["remote_pin", index, value]));
    }
    fn save_options(&mut self, opts: &Value) {
        self.opts = Some(opts.clone());
        self.note(json!(["save"]));
    }
    fn claude_restore_changed(&mut self, on: bool) {
        self.note(json!(["restore_changed", on]));
    }
    fn save_layout(&mut self, data: &Value) -> bool {
        self.layout = Some(data.clone());
        true
    }
    fn load_layout(&mut self) -> Option<Value> {
        self.layout.clone()
    }
    fn load_slots(&mut self) -> Map<String, Value> {
        self.slots.as_ref().and_then(Value::as_object).cloned().unwrap_or_default()
    }
    fn save_slots(&mut self, slots: &Map<String, Value>) {
        self.slots = Some(Value::Object(slots.clone()));
    }
    fn home_dir(&self) -> Option<String> {
        Some("/home".into())
    }
    fn report(&mut self, what: Report) -> Map<String, Value> {
        let v = match what {
            Report::Version => json!({"version": "v", "uptime": 0, "pid": 0}),
            Report::RestartCheck => json!({"ok": true}),
            Report::DebugStats => json!({"stats": {"n": 1}}),
        };
        v.as_object().cloned().unwrap()
    }
    fn stop(&mut self, why: Stop) {
        self.note(json!(["stop", if why == Stop::Kill { "kill" } else { "empty" }]));
    }
    fn restart(&mut self, relaunch: bool) -> bool {
        self.note(json!(["restart", relaunch]));
        !self.no_restart
    }
    fn restore_emptied(&mut self) -> bool {
        self.revive
    }
}

struct Sim {
    tree: Tree,
    options: Options,
    buffers: Vec<String>,
    clients: Vec<ClientState>,
    host: Fake,
}

impl Sim {
    fn new(sizes: &[(i32, i32)]) -> Self {
        let mut tree = Tree::new();
        let s = tree.new_session(None, Leaf::shell(1, sizes[0].0, sizes[0].1));
        let view = |(cols, rows)| ClientView { cols, rows, last_active: 0.0, focus_at: 0.0 };
        let clients = (0..).zip(sizes);
        Self {
            tree,
            options: Options::default(),
            buffers: Vec::new(),
            clients: clients.map(|(i, z)| ClientState::new(ClientId(i), Some(s), view(*z))).collect(),
            host: Fake { next: 1, ..Fake::default() },
        }
    }

    fn ctx(&mut self) -> Ctx<'_> {
        Ctx {
            tree: &mut self.tree,
            options: &mut self.options,
            buffers: &mut self.buffers,
            clients: &mut self.clients,
            host: &mut self.host,
            locale: Locale::Ko,
        }
    }

    fn send(&mut self, client: u64, msg: Value) -> Outcome {
        self.host.events.clear();
        self.host.casts.clear();
        self.host.closed.clear();
        self.host.whole = false;
        // 이동과 크기 조정이 자리를 본다. 정본 쪽도 같은 셈을 먼저 한다.
        let ids: Vec<SessionId> = self.tree.sessions().iter().map(Session::id).collect();
        for id in ids {
            if let Some(w) = self.tree.session_mut(id).and_then(Session::active_window_mut) {
                w.compute_layout(Rect::new(0, 0, 80, 24));
            }
        }
        if msg.is_object() {
            return dispatch(&mut self.ctx(), ClientId(client), msg.as_object().unwrap());
        }
        Outcome::Handled
    }

    /// 재동기까지 적은 바깥일 목록.
    fn events(&mut self, client: u64, done: &Outcome) -> Value {
        for (at, s) in std::mem::take(&mut self.host.casts) {
            let name = self.tree.session(s).expect("사라진 세션에 방송했다").name();
            self.host.events[at] = json!(["broadcast", name]);
        }
        if let Outcome::Full { switched } = done {
            self.host.note(json!(["full", client, switched]));
        }
        json!(self.host.events)
    }

    fn env(&mut self, env: &Value) {
        for (k, v) in env.as_object().unwrap() {
            match k.as_str() {
                "fg" => {
                    let m = v.as_object().unwrap().iter();
                    self.host.fg = m
                        .map(|(p, n)| (p.parse().unwrap(), n.as_str().unwrap().to_string()))
                        .collect();
                }
                "buffers" => self.buffers = serde_json::from_value(v.clone()).unwrap(),
                "hold" => self.host.hold = v == true,
                "tree_capable" => self.host.shell_only = v == false,
                "restart_ok" => self.host.no_restart = v == false,
                "layout_file" => self.host.layout = Some(v.clone()),
                "slots_file" => self.host.slots = Some(v.clone()),
                "size" => {
                    let c = &mut self.clients[v[0].as_u64().unwrap() as usize];
                    c.view.cols = v[1].as_i64().unwrap() as i32;
                    c.view.rows = v[2].as_i64().unwrap() as i32;
                    c.view.last_active = v[3].as_f64().unwrap();
                }
                other => panic!("모르는 환경 {other}"),
            }
        }
    }

    fn view(&self) -> Value {
        self.clients
            .iter()
            .map(|c| {
                let name = c.session.map(|s| self.tree.session(s).expect("죽은 세션").name());
                json!({
                    "session": name, "preview": c.preview_wid, "overlays": c.overlays,
                    "facts": c.facts,
                    "ask": c.close_ask.as_ref().map(|a| json!([a.action, a.wid, a.pane])),
                })
            })
            .collect()
    }
}

/// 트리를 픽스처 모양(`[id, orient, ratio, a, b]` · 잎은 번호)으로. 분할 번호는 배치에서 얻는다.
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
    let session = |s: &Session| {
        let tabs: Vec<Value> = s
            .tabs()
            .iter()
            .map(|t| {
                let w = &t.window;
                w.check().unwrap();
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
                json!([t.wid(), t.name, bits, w.layout_idx, w.active_pane(), w.panes(), node_json(w)])
            })
            .collect();
        let pop = s.popup.as_ref().map(|p| json!([p.pane, p.title, p.cmd, p.want_w, p.want_h]));
        json!([s.name(), s.active_index(), s.last_index(), tabs, pop])
    };
    tree.sessions().iter().map(session).collect()
}

#[test]
fn command_sequences_do_what_the_original_does() {
    let f = fixture();
    // 한 번에 어긋난 사례를 전부 본다.
    let runs: Vec<_> =
        arr(&f, "cases").iter().map(|c| std::panic::catch_unwind(|| run_case(c))).collect();
    let failed = runs.iter().filter(|r| r.is_err()).count();
    assert_eq!(failed, 0, "어긋난 사례 수");
    let steps: usize = runs.iter().flatten().map(|r| r.0).sum();
    let errors: usize = runs.iter().flatten().map(|r| r.1).sum();
    assert!(steps > 1800 && errors > 8, "덜 쟀다: 단계 {steps} · 예외 {errors}");
}

/// 잰 단계 수와 예외로 끝난 단계 수.
fn run_case(case: &Value) -> (usize, usize) {
    let (mut steps, mut errors) = (0, 0);
    {
        let name = case["name"].as_str().unwrap();
        let sizes: Vec<(i32, i32)> = serde_json::from_value(case["sizes"].clone()).unwrap();
        let mut sim = Sim::new(&sizes);
        let mut last = Map::new();
        for (i, step) in arr(case, "steps").iter().enumerate() {
            let op = &step["op"];
            let what = format!("{name} #{i} {op}");
            if let Some(env) = op.get("env") {
                sim.env(env);
                continue;
            }
            let before = (sim.host.opts.clone(), sim.host.slots.clone(), sim.host.layout.clone());
            let client = op["c"].as_u64().unwrap_or(0);
            let done = if let Some(line) = op.get("line") {
                sim.send(0, Value::Null);
                let reply = handle_control(&mut sim.ctx(), line).unwrap();
                check(&format!("{what} — 회신"), &json!(reply), &step["reply"]);
                Outcome::Handled
            } else {
                sim.send(client, op["msg"].clone())
            };
            assert!(!matches!(done, Outcome::Unimplemented(_)), "{what}: {done:?}");
            let failed = matches!(done, Outcome::Failed(_));
            assert_eq!(failed, step["error"] == true, "{what}: {done:?}");
            errors += usize::from(failed);
            check(&format!("{what} — 바깥일"), &sim.events(client, &done), &step["events"]);
            let mut closed = sim.host.closed.clone();
            closed.sort_unstable();
            let closed = if closed.is_empty() { Value::Null } else { json!([closed, sim.host.whole]) };
            check(&format!("{what} — 닫은 패널"), &closed, &step["closed"]);
            for k in ["state", "view"] {
                if let Some(v) = step.get(k) {
                    last.insert(k.into(), v.clone());
                }
            }
            check(&format!("{what} — 트리"), &state(&sim.tree), &last["state"]);
            check(&format!("{what} — 클라"), &sim.view(), &last["view"]);
            // 바뀐 파일만 적혀 있다.
            let after = [
                ("opts", &before.0, &sim.host.opts),
                ("slots", &before.1, &sim.host.slots),
                ("layout", &before.2, &sim.host.layout),
            ];
            for (k, old, now) in after {
                match step.get(k) {
                    Some(want) => check(&format!("{what} — {k}"), &json!(now), want),
                    None => assert!(old == now || old.is_none(), "{what}: {k} 를 고쳤다"),
                }
            }
            steps += 1;
        }
    }
    (steps, errors)
}

/// 정본 `handle_control` 이 아는 이름은 하나도 `unknown` 이 아니다.
#[test]
fn every_control_name_is_known() {
    let f = fixture();
    let names = arr(&f, "controls");
    assert!(names.len() > 60, "{}", names.len());
    for name in names {
        let mut sim = Sim::new(&[(80, 24)]);
        let reply = handle_control(&mut sim.ctx(), name).unwrap();
        assert!(!reply.starts_with("unknown"), "{name}: {reply}");
    }
}

#[test]
fn close_question_matches_in_both_languages() {
    let f = fixture();
    for row in arr(&f, "close_ask") {
        let mut sim = Sim::new(&[(80, 24)]);
        let en = row[0] == "en";
        let procs: Vec<String> = serde_json::from_value(row[2].clone()).unwrap();
        let sid = sim.tree.first().unwrap();
        for i in 1..procs.len() as i64 {
            sim.tree.split(sid, Orient::Lr, Leaf::shell(i + 1, 80, 24));
        }
        let panes = sim.tree.session(sid).unwrap().active_window().unwrap().panes();
        sim.host.fg = panes.into_iter().zip(procs.iter().cloned()).collect();
        let action = row[1].as_str().unwrap();
        let mut ctx = sim.ctx();
        ctx.locale = if en { Locale::En } else { Locale::Ko };
        // 은퇴한 이름은 로케일에 맞는 안내로 답한다 — 기능마다 제 글이다(REC · 파일 관리자 · 이름 동기화).
        let retired = [
            ("retired", "replay"),
            ("retired-mdir", "mdir"),
            ("retired-namesync", "namesync"),
            ("retired-namesync", " NSync x"),
        ];
        if retired.iter().any(|(tag, _)| *tag == action) {
            for (_, line) in retired.iter().filter(|(tag, _)| *tag == action) {
                let reply = handle_control(&mut ctx, &json!(line)).unwrap();
                assert_eq!(json!(reply), row[3], "{line}");
            }
            continue;
        }
        if action == "kill_pane" && procs.len() > 1 {
            continue; // 패널 하나에는 전경이 하나다.
        }
        let msg = json!({"action": action, "ask": true});
        assert_eq!(dispatch(&mut ctx, ClientId(0), msg.as_object().unwrap()), Outcome::Handled);
        check(&row.to_string(), &sim.host.events[0], &json!(["send", 0, row[3]]));
    }
}

/// 표의 모든 줄은 정한 방식으로 끝난다. 모르는 이름만 조용하다.
#[test]
fn every_action_lands_somewhere() {
    use server::cmd::table::{Disposition, TABLE};
    for row in TABLE {
        let mut sim = Sim::new(&[(80, 24)]);
        let done = sim.send(0, json!({"action": row.action}));
        if UNIMPLEMENTED.contains(&row.action) {
            assert_eq!(done, Outcome::Unimplemented(row.action));
            assert!(sim.host.events.is_empty());
            continue;
        }
        let ok = match row.disposition {
            // 검색은 딴 스레드에서 끝나고 코어가 그때 재동기한다.
            Disposition::Full if row.action == "search" => done == Outcome::Handled,
            Disposition::Full => done == Outcome::Full { switched: false },
            Disposition::Handled => done == Outcome::Handled,
            Disposition::Dynamic => matches!(done, Outcome::Full { .. } | Outcome::Handled),
        };
        assert!(ok, "{}: {done:?}", row.action);
    }
    let mut sim = Sim::new(&[(80, 24)]);
    for name in REMOTE_FIRST {
        assert_eq!(sim.send(0, json!({"action": name})), Outcome::Unimplemented(name));
    }
    for msg in [json!({}), json!({"action": 5}), json!({"action": "없음"})] {
        assert_eq!(sim.send(0, msg), Outcome::Ignored);
    }
    assert_eq!(sim.send(99, json!({"action": "zoom"})), Outcome::Ignored);
}

/// 어떤 칸에 어떤 값이 와도 죽지 않고 트리가 성하다.
#[test]
fn odd_values_never_panic() {
    let odd = [
        json!(null), json!(true), json!(-1), json!(0), json!(i64::MAX), json!(i64::MIN),
        json!(u64::MAX), json!(1e300), json!(-0.5), json!(""), json!("\u{0}한글"), json!("99999999999999999999"),
        json!([]), json!([1, null]), json!({}), json!({"a": {"b": 1}}),
    ];
    for row in server::cmd::table::TABLE {
        for key in row.keys {
            for v in &odd {
                let mut sim = Sim::new(&[(80, 24), (i32::MAX, i32::MIN)]);
                sim.send(0, json!({"action": "split"}));
                sim.send(0, json!({"action": "new_window"}));
                let mut msg = json!({"action": row.action, "cmd": "x", "name": "x"});
                msg[*key] = v.clone();
                sim.send(1, msg.clone());
                sim.send(0, msg);
                state(&sim.tree);
                sim.view();
            }
        }
    }
}

#[test]
fn a_failed_spawn_leaves_the_tree_alone() {
    let mut sim = Sim::new(&[(80, 24)]);
    let before = state(&sim.tree);
    sim.host.no_spawn = true;
    for action in ["split", "new_window", "new_session", "popup_open"] {
        let done = sim.send(0, json!({"action": action, "cmd": "x"}));
        assert!(matches!(done, Outcome::Failed(_)), "{action}: {done:?}");
        assert_eq!(state(&sim.tree), before, "{action}");
    }
    assert!(handle_control(&mut sim.ctx(), &json!("neww")).is_err());
}

#[test]
fn a_restored_session_keeps_the_server_up() {
    let mut sim = Sim::new(&[(80, 24)]);
    sim.host.revive = true;
    sim.send(0, json!({"action": "kill_pane"}));
    assert!(!sim.host.events.iter().any(|e| e[0] == "stop"));
}

#[test]
fn renaming_a_single_pane_tab_tells_the_pane() {
    let mut sim = Sim::new(&[(80, 24)]);
    sim.send(0, json!({"action": "rename_window", "name": " 이름 "}));
    sim.send(0, json!({"action": "rename_window", "name": ""}));
    sim.send(0, json!({"action": "split"}));
    sim.send(0, json!({"action": "rename_window", "name": "둘"}));
    assert_eq!(sim.host.renamed, [(1, "이름".to_string())]);
}

#[test]
fn a_huge_selection_is_cut() {
    // 정본 `_COPY_RANGE_MAX` 와 같은 상한. 글자 수로 자른다.
    const MAX: usize = 4_000_000;
    let mut sim = Sim::new(&[(80, 24)]);
    for (len, want) in [(MAX, MAX), (MAX + 5, MAX)] {
        sim.host.body = Some("가".repeat(len));
        assert_eq!(sim.send(0, json!({"action": "copy_range", "pane": 1})), Outcome::Handled);
        let msg = &sim.host.events[0][2];
        assert_eq!(msg["t"], "selection");
        assert_eq!(msg["text"].as_str().unwrap().chars().count(), want);
    }
}

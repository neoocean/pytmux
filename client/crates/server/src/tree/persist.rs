//! 트리의 저장 형식. 정본 `serverpersist.py` 의 `save_layout`·`restore_layout`(`layout.json`)과
//! `_resume_payload`·`restore_resume_state`(`resume.json`)의 **트리 부분**이다.
//!
//! 파일을 읽고 쓰는 것, `version`·`remotes` 칸, 패널의 화면 상태는 여기서 모른다. 잎은
//! 부르는 쪽 함수가 만든다.

use serde_json::{Map, Value, json};

use super::Tree;
use super::session::{Session, SessionId, Tab};
use super::window::{Content, Kind, Leaf, PaneId, Window};

/// 콘텐츠 인자의 JSON 길이 상한. 파일도 와이어도 신뢰 경계다.
pub const CONTENT_ARGS_MAX: usize = 4096;

/// 저장된 잎 하나를 진짜 패널로 만드는 함수.
/// - `Ok(Some(leaf))` — 살렸다.
/// - `Ok(None)` — 이 잎만 접는다(죽은 host 패널 · 모르는 콘텐츠 종류).
/// - `Err(())` — 이 탭 전체를 버린다. 그때까지 만든 패널은 `discarded` 로 돌아간다.
pub type MakeLeaf<'a> = dyn FnMut(&Map<String, Value>) -> Result<Option<Leaf>, ()> + 'a;

/// `resume.json` 에 드는 패널 쪽 값.
pub trait ResumeSource {
    fn title(&self, pane: PaneId) -> String;
    fn size(&self, pane: PaneId) -> (i32, i32);
    /// 활성 패널을 다시 찾는 열쇠: host 패널 번호, 없으면 자식 pid(그것도 없으면 -1).
    fn resume_key(&self, pane: PaneId) -> i64;
    /// 패널 상태(정본 `Pane.export_state`). **a 먼저 순서로** 불린다 — 그림 예산이 그 순서로 든다.
    fn export(&mut self, pane: PaneId) -> Value;
}

#[derive(Debug, Default, PartialEq, Eq)]
pub struct RestoreReport {
    pub sessions: Vec<SessionId>,
    /// 만들었지만 트리에 못 들어간 패널. 부르는 쪽이 PTY 를 닫고 버린다.
    pub discarded: Vec<PaneId>,
}

/// 저장된 `content` 칸(`{kind, args}`)을 읽는다. 종류를 아는지는 부르는 쪽이 본다.
pub fn content_from_spec(content: &Value) -> Option<Content> {
    let m = content.as_object()?;
    let kind = m.get("kind")?.as_str()?.to_string();
    let args = m.get("args").and_then(Value::as_object).cloned().unwrap_or_default();
    Some(Content { kind, args: bounded_args(args) })
}

/// 상한을 넘는 인자는 통째로 비운다.
pub fn bounded_args(args: Map<String, Value>) -> Map<String, Value> {
    match serde_json::to_string(&args) {
        Ok(s) if s.len() <= CONTENT_ARGS_MAX => args,
        _ => Map::new(),
    }
}

/// 파이썬의 참·거짓. 옛 파일이나 손댄 파일의 값을 정본처럼 읽는다.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn flag(v: &Value, key: &str, default: bool) -> bool {
    v.get(key).map_or(default, truthy)
}

fn text(v: &Value, key: &str, default: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or(default).to_string()
}

fn list<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v.get(key).and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

/// 트리를 JSON 으로. 잎은 a 먼저 순서로 만든다.
fn export_nodes(win: &Window, leaf: &mut dyn FnMut(&Leaf) -> Value) -> Value {
    enum Step {
        Visit(usize),
        Join(&'static str, f64),
    }
    let mut todo = vec![Step::Visit(win.root)];
    let mut done: Vec<Value> = Vec::new();
    while let Some(step) = todo.pop() {
        match step {
            Step::Visit(i) => match &win.nodes[i].kind {
                Kind::Leaf(l) => done.push(leaf(l)),
                Kind::Split { orient, ratio, a, b, .. } => {
                    todo.push(Step::Join(orient.as_str(), *ratio));
                    todo.push(Step::Visit(*b));
                    todo.push(Step::Visit(*a));
                }
            },
            Step::Join(orient, ratio) => {
                let b = done.pop().unwrap_or_default();
                let a = done.pop().unwrap_or_default();
                done.push(json!({"type": "split", "orient": orient, "ratio": ratio, "a": a, "b": b}));
            }
        }
    }
    done.pop().unwrap_or_default()
}

fn content_json(c: &Content) -> Value {
    json!({"kind": c.kind, "args": c.args})
}

/// 창 하나의 구조만(이름 붙인 탭 레이아웃 `slots.json` 도 이 모양이다).
pub fn export_layout_node(win: &Window, title: &mut dyn FnMut(PaneId) -> String) -> Value {
    export_nodes(win, &mut |l| {
        let mut m = Map::new();
        m.insert("type".into(), "pane".into());
        m.insert("title".into(), title(l.pane).into());
        if let Some(c) = &l.content {
            m.insert("content".into(), content_json(c));
        }
        Value::Object(m)
    })
}

fn export_resume_window(win: &Window, src: &mut dyn ResumeSource) -> Value {
    let root = export_nodes(win, &mut |l| match &l.content {
        Some(c) => {
            let (cols, rows) = src.size(l.pane);
            json!({"type": "pane", "content": content_json(c), "title": src.title(l.pane),
                   "cols": cols, "rows": rows})
        }
        None => json!({"type": "pane", "pane": src.export(l.pane)}),
    });
    json!({
        "root": root,
        "active_pid": src.resume_key(win.active_pane()),
        "zoomed": win.zoomed, "border_status": win.border_status,
        "sync": win.sync, "auto_rename": win.auto_rename,
        "layout_idx": win.layout_idx,
    })
}

impl Tree {
    /// `layout.json` 전체.
    pub fn export_layout(&self, title: &mut dyn FnMut(PaneId) -> String) -> Value {
        let sessions: Vec<Value> = self
            .sessions
            .iter()
            .map(|s| {
                let windows: Vec<Value> = s
                    .tabs
                    .iter()
                    .map(|t| {
                        json!({"name": t.name, "root": export_layout_node(&t.window, title),
                               "pinned": t.pinned})
                    })
                    .collect();
                json!({"name": s.name, "windows": windows})
            })
            .collect();
        json!({"sessions": sessions})
    }

    /// `resume.json` 의 `sessions` 칸.
    pub fn export_resume_sessions(&self, src: &mut dyn ResumeSource) -> Value {
        let sessions: Vec<Value> = self
            .sessions
            .iter()
            .map(|s| {
                let tabs: Vec<Value> = s
                    .tabs
                    .iter()
                    .enumerate()
                    .map(|(i, t)| {
                        json!({
                            "index": i, "name": t.name,
                            "window": export_resume_window(&t.window, src),
                            "monitor_activity": t.monitor_activity,
                            "monitor_bell": t.monitor_bell,
                            "monitor_claude": t.monitor_claude,
                            "pinned": t.pinned,
                        })
                    })
                    .collect();
                json!({"name": s.name, "active_index": s.active_index,
                       "last_index": s.last_index, "tabs": tabs})
            })
            .collect();
        Value::Array(sessions)
    }

    /// 저장된 창 하나를 짓는다(`load_tab_layout` 이 `append_window`·`replace_window` 에 넘긴다).
    /// 전부 접히면 `Ok(None)`, 못 지으면 그때까지 만든 패널.
    pub fn build_window(
        &mut self,
        spec: &Value,
        make: &mut MakeLeaf<'_>,
    ) -> Result<Option<Window>, Vec<PaneId>> {
        Window::build(&mut self.ids, spec, make)
    }

    /// `layout.json` 을 읽어 세션을 **더한다**. 모양이 틀린 탭은 그 탭만 버린다.
    pub fn restore_layout(&mut self, data: &Value, make: &mut MakeLeaf<'_>) -> RestoreReport {
        let mut report = RestoreReport::default();
        for ss in list(data, "sessions") {
            let mut tabs = Vec::new();
            for spec in list(ss, "windows") {
                let Some(mut w) = self.restore_window(spec.get("root"), make, &mut report) else {
                    continue;
                };
                if w.has_content() {
                    w.auto_rename = false;
                }
                let mut tab = Tab::new(self.ids.win(), text(spec, "name", "win"), w);
                tab.pinned = flag(spec, "pinned", false);
                tabs.push(tab);
            }
            self.adopt(ss, tabs, (0, 0), &mut report);
        }
        report
    }

    /// `resume.json` 의 세션들을 되살린다. `key` 는 만든 패널의 열쇠([`ResumeSource::resume_key`]
    /// 와 같은 값) — 저장된 활성 패널을 찾는 데 쓴다.
    pub fn restore_resume(
        &mut self,
        data: &Value,
        make: &mut MakeLeaf<'_>,
        key: &dyn Fn(PaneId) -> i64,
    ) -> RestoreReport {
        let mut report = RestoreReport::default();
        for ss in list(data, "sessions") {
            let mut tabs: Vec<Tab> = Vec::new();
            // 저장 때의 탭 위치 → 되살린 위치. 버린 탭만큼 밀린다.
            let mut kept: Vec<Option<usize>> = Vec::new();
            for wt in list(ss, "tabs") {
                kept.push(None);
                let null = Value::Null;
                let spec = wt.get("window").unwrap_or(&null);
                let Some(mut w) = self.restore_window(spec.get("root"), make, &mut report) else {
                    continue;
                };
                let want = spec.get("active_pid").and_then(Value::as_i64);
                if let Some(p) = w.panes().into_iter().find(|p| want == Some(key(*p))) {
                    w.restore_active(p);
                }
                w.zoomed = flag(spec, "zoomed", false);
                w.border_status = flag(spec, "border_status", false);
                w.sync = flag(spec, "sync", false);
                w.auto_rename = flag(spec, "auto_rename", true);
                w.layout_idx = spec.get("layout_idx").and_then(Value::as_i64).unwrap_or(0);
                let mut tab = Tab::new(self.ids.win(), text(wt, "name", "win"), w);
                tab.monitor_activity = flag(wt, "monitor_activity", false);
                tab.monitor_bell = flag(wt, "monitor_bell", true);
                tab.monitor_claude = flag(wt, "monitor_claude", true);
                tab.pinned = flag(wt, "pinned", false);
                if let Some(k) = kept.last_mut() {
                    *k = Some(tabs.len());
                }
                tabs.push(tab);
            }
            let end = tabs.len().saturating_sub(1);
            let remap = |field: &str| {
                let v = ss.get(field).and_then(Value::as_i64).unwrap_or(0);
                let at = usize::try_from(v).ok().and_then(|i| kept.get(i).copied().flatten());
                at.unwrap_or_else(|| v.clamp(0, end as i64) as usize)
            };
            let marks = (remap("active_index"), remap("last_index"));
            self.adopt(ss, tabs, marks, &mut report);
        }
        report
    }

    fn restore_window(
        &mut self,
        root: Option<&Value>,
        make: &mut MakeLeaf<'_>,
        report: &mut RestoreReport,
    ) -> Option<Window> {
        match Window::build(&mut self.ids, root?, make) {
            Ok(w) => w,
            Err(built) => {
                report.discarded.extend(built);
                None
            }
        }
    }

    /// 되살린 탭들로 세션을 세운다. 셸 탭이 하나도 없으면 세우지 않는다.
    fn adopt(
        &mut self,
        spec: &Value,
        tabs: Vec<Tab>,
        (active, last): (usize, usize),
        report: &mut RestoreReport,
    ) {
        if tabs.iter().all(|t| t.window.content_kind().is_some()) {
            report.discarded.extend(tabs.iter().flat_map(|t| t.window.panes()));
            return;
        }
        let name = self.unique_name(spec.get("name").and_then(Value::as_str));
        let mut s = Session::new(self.next_session_id(), name, tabs);
        s.active_index = active;
        s.last_index = last;
        s.normalize_pins();
        report.sessions.push(s.id);
        self.sessions.push(s);
    }
}

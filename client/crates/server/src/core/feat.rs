//! 기능 화면과 요청(`ncd`·`mdir`·`p4changes`). 디스크와 프로세스를 쓰므로 클라마다 제 스레드가
//! 돌고, 결과는 [`Event::Feature`] 로 코어에 돌아온다. 정본 `servercmd._plugin_screen_reply`.

use std::sync::mpsc::{Receiver, Sender, channel};

use serde_json::{Map, Value, json};

use super::state::{CoreHandle, Event};
use crate::cmd::ClientId;
use crate::features::ncd::fs::RealFs;
use crate::features::ncd::pytext::local_time;
use crate::features::ncd::{self, Effect, Tree};
use crate::features::overlays::Overlays;
use crate::features::{mdir, p4changes};
use crate::tree::PaneId;

/// 여기서 답하는 요청.
pub const REQUESTS: [&str; 8] = [
    "request_mdir_list",
    "request_mdir_op",
    "request_mdir_view",
    "request_mdir_arc",
    "request_nc_list",
    "request_nc_find",
    "request_p4_changes",
    "request_p4_describe",
];

pub enum Job {
    Request(String),
    Screen,
}

/// 일 하나. `cwd` 는 활성 패널의 셸이 선 자리다.
pub struct Work {
    pub job: Job,
    pub msg: Value,
    pub cwd: Option<String>,
}

#[derive(Clone, Copy)]
enum Owner {
    Ncd,
    Mdir,
    P4,
}

/// 이 화면 요청을 맡을 기능.
fn owner(req: &Value) -> Option<Owner> {
    let open = req["do"] == "open";
    let key = req[if open { "name" } else { "id" }].as_str()?;
    let has = |names: &[&str], ids: &[&str]| if open { names.contains(&key) } else { ids.contains(&key) };
    if has(&ncd::NAMES, &[ncd::SCREEN_ID]) {
        Some(Owner::Ncd)
    } else if has(&mdir::NAMES, &[mdir::SCREEN_ID, mdir::ARC_ID, mdir::OW_ID]) {
        Some(Owner::Mdir)
    } else if has(&p4changes::NAMES, &[p4changes::SCREEN_ID]) {
        Some(Owner::P4)
    } else {
        None
    }
}

pub fn owns(req: &Value) -> bool {
    owner(req).is_some()
}

/// 그 클라의 화면 상태를 가진 스레드를 띄운다. 보내는 쪽이 사라지면 끝난다.
pub fn worker(client: ClientId, core: CoreHandle) -> std::io::Result<Sender<Work>> {
    let (tx, rx) = channel();
    let name = format!("feature-{}", client.0);
    std::thread::Builder::new().name(name).spawn(move || serve(client, &core, &rx))?;
    Ok(tx)
}

fn serve(client: ClientId, core: &CoreHandle, rx: &Receiver<Work>) {
    let mut tree = Tree::default();
    let mut panel = mdir::Panel::default();
    for w in rx {
        let (effects, replies) = match &w.job {
            Job::Request(action) => (Vec::new(), request(action, &w)),
            Job::Screen => screen(&mut tree, &mut panel, &w),
        };
        core.send(Event::Feature { client, effects, replies });
    }
}

fn request(action: &str, w: &Work) -> Vec<Value> {
    let cwd = w.cwd.as_deref();
    let reply = match action {
        "request_nc_list" => Some(ncd::list::nc_list(&RealFs, cwd, &w.msg)),
        "request_nc_find" => Some(ncd::list::nc_found(&RealFs, &w.msg)),
        a if a.starts_with("request_p4_") => {
            p4changes::request(a, &w.msg, &|c| c.run(cwd), &local_time)
        }
        a => mdir::request(&mdir::Host::real(), a, cwd, &w.msg),
    };
    let Some(mut r) = reply else { return Vec::new() };
    if let Some(token) = w.msg.get("_req_token").filter(|t| !t.is_null()) {
        r["_req_token"] = token.clone();
    }
    vec![r]
}

fn screen(tree: &mut Tree, panel: &mut mdir::Panel, w: &Work) -> (Vec<Effect>, Vec<Value>) {
    let (cwd, req) = (w.cwd.as_deref(), &w.msg);
    let host = mdir::Host::real();
    let got = match owner(req) {
        Some(Owner::Ncd) => tree.screen(&RealFs, cwd, req),
        Some(Owner::Mdir) => panel.screen(&host, tree, cwd, req),
        Some(Owner::P4) => p4changes::screen(req, &|c| c.run(cwd), &local_time),
        None => None,
    };
    let Some(got) = got else {
        let name = ["name", "id"].iter().find_map(|k| req[*k].as_str()).unwrap_or_default();
        let text = format!("{name}: 이 기능은 화면 스펙을 제공하지 않습니다");
        return (Vec::new(), vec![json!({
            "t": "notice", "sev": "warn", "key": "msg.plugin_screen_missing",
            "kw": {"name": name}, "text": text,
        })]);
    };
    let mut replies = got.replies;
    // 트리에서 고른 자리로 파일 관리자가 옮겨 간다.
    let closed = |r: &&Value| r["t"] == "plugin_screen_close" && !r["input"].is_null();
    let next: Vec<Value> =
        replies.iter().filter(closed).filter_map(|r| panel.closed(&host, r)).collect();
    replies.extend(next);
    (got.effects, replies)
}

// ── 오버레이 ─────────────────────────────────────────────────────────────

/// 되짚을 동작의 상한. 넘으면 앞엣것부터 잊는다.
const STEPS_MAX: usize = 4096;

/// 명령이 가진 상태(`이름 → 패널 → 값`)로 [`Overlays`] 를 짓는다. 달력의 자리는 그동안 누른
/// 동작의 목록으로 갖는다 — 동작의 뜻은 달력만 안다.
pub fn overlays(
    state: &std::collections::BTreeMap<String, std::collections::BTreeMap<PaneId, Value>>,
) -> Overlays {
    let mut o = Overlays::default();
    for (name, panes) in state {
        for (pane, s) in panes {
            o.set(name, *pane, true);
            for step in s["steps"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                o.action(name, *pane, step);
            }
        }
    }
    o
}

pub fn overlay_step(state: &mut Value, action: &Value) {
    let Some(step) = action.as_str() else { return };
    if step == "today" {
        *state = json!({});
        return;
    }
    if !state.is_object() {
        *state = Value::Object(Map::new());
    }
    if !state["steps"].is_array() {
        state["steps"] = json!([]);
    }
    if let Some(steps) = state["steps"].as_array_mut() {
        if steps.len() >= STEPS_MAX {
            steps.remove(0);
        }
        // 뜻 있는 이름은 짧다. 아무 글이나 쌓아 두지 않는다.
        if step.len() <= 16 {
            steps.push(step.into());
        }
    }
}
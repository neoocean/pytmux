//! Claude 기능을 코어에 잇는 자리: 언제 화면을 읽고, 읽은 것으로 무엇을 하나. 정본 `servermixin` 의
//! 스캔 박자와 `claude.server_status`.
//!
//! 화면 읽기와 블록 짓기는 [`claude_work`](super::claude_work) 의 스레드가 하고 여기서는 시각만
//! 정한다. 출력도 예약도 없으면 깨어나지 않는다. 판과 명령은 `claude_ask`, 프롬프트 직접 편집과 입력
//! 갈래는 `claude_edit` 에 있다.

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use serde_json::{Map, Value, json};

use super::claude_ask::Screens;
use super::claude_work::{
    self as work, Anchor, BlockJob, Blocks, Clear, IoJob, Key, Live, Report, ScanJob, Sign,
};
use super::hub::{Hub, PaneSlot, Timer};
use super::state::{Core, CoreHandle};
use crate::cmd::ClientId;
use crate::features::claude::exitbang::ExitBang;
use crate::features::claude::footerzones::{self, ZoneEffect, ZoneKind};
use crate::features::claude::fullscreen;
use crate::features::claude::namesync::{self, NameState};
use crate::features::claude::promptedit::PromptPane;
use crate::features::claude::prompthistory::History;
use crate::features::claude::scan::{Due, Env, Facts, Track};
use crate::features::claude::state::State;
use crate::features::claude::turnspanel::Files;
use crate::features::claude::usagefetch::{self, ACTIVITY, TICK, Usage};
use crate::features::claude::{transcript, usageapi};
use crate::features::overlays::PaneRect;
use crate::tree::{PaneId, SessionId, Tab};

/// 화면을 읽는 박자(초). 정본의 flush 와 같다.
const FRAME: f64 = 1.0 / 30.0;
/// 기록 파일을 보는 간격(초).
const FILES: f64 = 0.5;
/// 블록은 짓는 데 든 시간의 이만큼을 쉬고 다시 짓는다.
const BLOCK_REST: f64 = 10.0;
/// 답이 없는 파일 일을 잊고 다시 묻기까지(초).
const LOST: f64 = 30.0;

/// 패널 하나의 Claude.
#[derive(Default)]
pub struct PaneClaude {
    pub t: Track,
    pub bang: ExitBang,
    pub name: NameState,
    pub hist: History,
    pub edit: PromptPane,
    /// 직접 편집이 거절하면 대신 보낼 `input`.
    pub fallback: Option<(ClientId, Map<String, Value>)>,
    /// 기록 파일을 찾는 세대. `/clear` 나 종료로 오른다.
    pub generation: u64,
    pub path: Option<PathBuf>,
    pub prompts: Option<Arc<Vec<String>>>,
    anchors: u64,
    asked: Option<f64>,
    pub tail: Option<String>,
    pub blocks: Option<Vec<Value>>,
    sign: Option<Sign>,
    rest: f64,
    clear: Clear,
}

/// 클라에 보낸 프롬프트 기록. 안 바뀌면 다시 안 싣는다.
type Told = HashMap<ClientId, HashMap<PaneId, (Vec<String>, Vec<i64>)>>;

pub struct Claude {
    pub panes: HashMap<PaneId, PaneClaude>,
    pub clients: HashMap<ClientId, Screens>,
    pub usage: Usage,
    pub files: Arc<Mutex<Files>>,
    /// 원래 키를 되돌려 보내는 중이다. 직접 편집에는 다시 알리지 않는다.
    pub passing: bool,
    /// 요청마다 하나씩 오른다.
    pub ticket: u64,
    told: RefCell<Told>,
    session_seq: i64,
    fullscreen_said: Option<i64>,
    usage_off: bool,
    usage_at: f64,
    files_at: f64,
    scan: Option<Sender<ScanJob>>,
    io: Option<Sender<IoJob>>,
    scan_busy: bool,
    block_busy: bool,
    scan_at: Option<f64>,
    last_scan: f64,
    auto_yes: bool,
}

impl Claude {
    pub fn new() -> Self {
        Claude {
            panes: HashMap::new(),
            clients: HashMap::new(),
            usage: Usage::default(),
            files: Arc::default(),
            passing: false,
            ticket: 0,
            told: RefCell::default(),
            session_seq: 0,
            fullscreen_said: None,
            usage_off: usageapi::disabled(),
            usage_at: 0.0,
            files_at: 0.0,
            scan: None,
            io: None,
            scan_busy: false,
            block_busy: false,
            scan_at: None,
            last_scan: 0.0,
            auto_yes: false,
        }
    }

    /// 그 패널에 새 출력이 왔다.
    pub fn fed(&mut self, pane: PaneId, now: f64) {
        self.panes.entry(pane).or_default().t.feed_seq += 1;
        self.poke(now);
    }

    /// 다음 박자에 살핀다.
    pub fn poke(&mut self, now: f64) {
        self.arm(now.max(self.last_scan + FRAME));
    }

    fn arm(&mut self, at: f64) {
        self.scan_at = Some(self.scan_at.map_or(at, |t| t.min(at)));
    }

    pub fn deadline(&self) -> Option<f64> {
        let files = self.any().then_some(self.files_at);
        let usage = (!self.usage_off).then_some(self.usage_at);
        [self.scan_at, files, usage].into_iter().flatten().reduce(f64::min)
    }

    pub fn state(&self, pane: PaneId) -> Option<State> {
        self.panes.get(&pane)?.t.s.claude
    }

    /// 키가 코어를 지나야 하는 패널인가.
    pub fn owns_keys(&self, pane: PaneId) -> bool {
        self.panes.get(&pane).is_some_and(|p| {
            p.t.s.claude.is_some() || p.t.s.hdr_claude || p.bang.armed() || p.edit.needs_tick(p.t.feed_seq)
        })
    }

    fn any(&self) -> bool {
        self.panes.values().any(|p| p.t.s.claude.is_some() || p.t.s.hdr_claude)
    }

    /// 패널이 사라졌다.
    pub fn forget_pane(&mut self, pane: PaneId) {
        self.panes.remove(&pane);
        if let Some(tx) = &self.scan {
            let _ = tx.send(ScanJob::Forget(pane));
        }
        if let Some(tx) = &self.io {
            let _ = tx.send(IoJob::Forget(pane));
        }
        for told in self.told.get_mut().values_mut() {
            told.remove(&pane);
        }
    }

    pub fn forget_client(&mut self, id: ClientId) {
        self.clients.remove(&id);
        self.told.get_mut().remove(&id);
    }

    /// 같은 자리에 새 셸이 떴다. 프롬프트 기록은 남긴다.
    pub fn respawned(&mut self, pane: PaneId, now: f64) {
        let Some(p) = self.panes.get_mut(&pane) else { return };
        p.t.reset();
        p.bang.reset();
        p.name.reset();
        p.hist.input(b"\x03", now);
        (p.edit, p.fallback) = (PromptPane::default(), None);
        p.forget_file();
        (p.blocks, p.sign, p.clear, p.tail) = (None, None, Clear::default(), None);
        self.poke(now);
    }

    /// 재시작 상태에 이 패널의 Claude 를 적는다. 모르는 칸은 그대로 둔다.
    pub fn save_into(&self, pane: PaneId, carry: &mut Map<String, Value>) {
        let Some(p) = self.panes.get(&pane) else { return };
        carry.insert("prompt_clear_queue".into(), json!(p.t.clear_queue));
        let state = carry.entry("plugin_state").or_insert_with(|| json!({}));
        if !state.is_object() {
            *state = json!({});
        }
        let Value::Object(state) = state else { return };
        for part in [p.t.s.to_saved(), p.name.to_saved(), p.hist.to_saved()] {
            if let Value::Object(part) = part {
                state.extend(part);
            }
        }
    }

    /// 재시작 전의 Claude 를 되살린다.
    pub fn restored(&mut self, pane: PaneId, carry: &Map<String, Value>, now: f64) {
        let p = self.panes.entry(pane).or_default();
        let queue = carry.get("prompt_clear_queue").and_then(Value::as_array).into_iter().flatten();
        p.t.clear_queue = queue.filter_map(|v| Some(v.as_str()?.to_owned())).collect();
        if let Some(state) = carry.get("plugin_state") {
            p.t.s.restore(state);
            p.name.restore(state);
            p.hist.restore(state);
        }
        // 새로 뜨는 세션이 되살린 번호를 다시 쓰지 않게 한다.
        self.session_seq = self.session_seq.max(p.t.s.session_id);
        self.poke(now);
    }

    /// 자동 «예» 옵션이 바뀌었으면 패널마다 무장하거나 푼다.
    pub fn set_auto_yes(&mut self, on: bool, now: f64) {
        if std::mem::replace(&mut self.auto_yes, on) != on {
            self.panes.values_mut().for_each(|p| p.t.arm_auto_yes(on));
            self.poke(now);
        }
    }

    fn scan_job(&mut self, core: &CoreHandle, job: ScanJob) -> bool {
        if self.scan.is_none() {
            self.scan = work::scanner(core.clone()).map_err(|e| core.log("claude-scan", &e.to_string())).ok();
        }
        self.scan.as_ref().is_some_and(|tx| tx.send(job).is_ok())
    }

    pub fn io_job(&mut self, core: &CoreHandle, job: IoJob) -> bool {
        if self.io.is_none() {
            self.io = work::filer(core.clone()).map_err(|e| core.log("claude-io", &e.to_string())).ok();
        }
        self.io.as_ref().is_some_and(|tx| tx.send(job).is_ok())
    }
}

impl PaneClaude {
    fn forget_file(&mut self) {
        self.generation += 1;
        (self.path, self.prompts, self.asked) = (None, None, None);
        self.anchors += 1;
    }

    fn sign(&self, slot: &PaneSlot) -> Sign {
        let s = slot.io.screen();
        Sign {
            seq: self.t.feed_seq,
            claude: self.t.s.claude,
            anchors: self.anchors,
            history: self.hist.recent().1.last().copied(),
            size: (s.pane.cols(), s.pane.rows()),
            latch: self.clear.latch,
        }
    }

    /// 시간이 지나면 할 일이 남았다.
    fn waiting(&self) -> bool {
        self.t.s.scan_seq != Some(self.t.feed_seq)
            || self.t.pending()
            || self.bang.armed()
            || self.edit.needs_tick(self.t.feed_seq)
    }
}

/// 살필 패널 하나의 자리.
struct Place {
    pane: PaneId,
    /// 활성 탭이다.
    front: bool,
    /// 누가 본다.
    visible: bool,
}

fn percent(usage: Option<&Value>, key: &str) -> Option<i64> {
    let v = &usage?[key]["pct"];
    v.as_i64().or_else(|| v.as_f64().map(|f| f as i64))
}

impl Hub {
    pub(super) fn claude_key(&self, pane: PaneId) -> Option<Key> {
        Some((pane, self.panes.get(&pane)?.io.epoch))
    }

    /// 그 세대의 Claude 상태. 새 셸로 바뀌었거나 닫혔으면 없다.
    fn claude_at(&mut self, key: Key) -> Option<&mut PaneClaude> {
        if self.claude_key(key.0) != Some(key) {
            return None;
        }
        self.claude.panes.get_mut(&key.0)
    }
}

impl Core {
    // ── 박자 ─────────────────────────────────────────────────────────────

    pub(super) fn claude_timers(&mut self, now: f64) {
        if self.hub.claude.scan_at.is_some_and(|t| t <= now) {
            self.claude_pass(now);
        }
        if self.hub.claude.files_at <= now && self.hub.claude.any() {
            self.hub.claude.files_at = now + FILES;
            self.claude_files(now);
        }
        if !self.hub.claude.usage_off && self.hub.claude.usage_at <= now {
            self.hub.claude.usage_at = now + TICK;
            if self.hub.claude.usage.due(now) {
                self.ask_usage(now, false);
            }
        }
    }

    fn places(&self) -> Vec<Place> {
        let previews: Vec<i64> = self.clients.iter().filter_map(|c| c.preview_wid).collect();
        let mut out = Vec::new();
        for s in self.tree.sessions() {
            for (i, t) in s.tabs().iter().enumerate() {
                let front = i == s.active_index();
                let visible = front || previews.contains(&t.wid());
                let panes = t.window.panes().into_iter();
                let real = panes.filter(|p| self.hub.panes.get(p).is_some_and(|p| !p.content));
                out.extend(real.map(|pane| Place { pane, front, visible }));
            }
        }
        out
    }

    /// 한 박자: 읽을 화면을 스레드에 맡기고, 시간이 된 예약을 한다.
    fn claude_pass(&mut self, now: f64) {
        let c = &mut self.hub.claude;
        (c.last_scan, c.scan_at) = (now, None);
        let places = self.places();
        let core = self.hub.core.clone();
        let auto_yes = self.options.claude_auto_yes;
        if !self.hub.claude.scan_busy {
            let mut live = Vec::new();
            for p in &places {
                let Some(slot) = self.hub.panes.get(&p.pane) else { continue };
                let t = &self.hub.claude.panes.entry(p.pane).or_default().t;
                let peek = match t.due(now, p.visible, auto_yes) {
                    Due::No => continue,
                    Due::Peek(busy) => Some(busy),
                    Due::Scan => None,
                };
                live.push(Live { key: (p.pane, slot.io.epoch), io: slot.io.clone(), seq: t.feed_seq, peek });
            }
            if !live.is_empty() {
                self.hub.claude.scan_busy = self.hub.claude.scan_job(&core, ScanJob::Screens(live));
            }
        }
        for p in &places {
            self.edit_tick(p.pane, now);
            let Some(slot) = self.hub.panes.get(&p.pane) else { continue };
            let key = (p.pane, slot.io.epoch);
            let c = self.hub.claude.panes.entry(p.pane).or_default();
            if c.bang.armed() && c.bang.due(c.t.s.hdr_claude, now) {
                let io = slot.io.clone();
                self.hub.claude.io_job(&core, IoJob::Exited { key, io });
            }
            if p.front {
                self.sync_name(key, &core);
            }
        }
        let next = self.build_blocks(&places, now, &core);
        let c = &mut self.hub.claude;
        let more = places.iter().any(|p| c.panes.get(&p.pane).is_some_and(PaneClaude::waiting));
        if let Some(at) = [more.then_some(now + FRAME), next].into_iter().flatten().reduce(f64::min) {
            c.arm(at);
        }
    }

    /// 재료가 바뀐 패널 하나의 블록을 맡긴다. 아직 쉬는 것이 있으면 그 시각을 준다.
    fn build_blocks(&mut self, places: &[Place], now: f64, core: &CoreHandle) -> Option<f64> {
        if self.hub.claude.block_busy {
            return None;
        }
        let mut next: Option<f64> = None;
        for p in places.iter().filter(|p| p.front) {
            let (Some(slot), Some(c)) =
                (self.hub.panes.get(&p.pane), self.hub.claude.panes.get_mut(&p.pane))
            else {
                continue;
            };
            if c.t.s.claude.is_none() {
                continue;
            }
            let sign = c.sign(slot);
            if c.sign.as_ref() == Some(&sign) {
                continue;
            }
            if c.rest > now {
                next = Some(next.map_or(c.rest, |n| n.min(c.rest)));
                continue;
            }
            let clear = c.clear.clone();
            c.clear.latch = false;
            let job = BlockJob {
                key: (p.pane, slot.io.epoch),
                io: slot.io.clone(),
                sign,
                prompts: c.prompts.clone(),
                history: c.hist.pairs(),
                clear,
            };
            self.hub.claude.block_busy = self.hub.claude.scan_job(core, ScanJob::Blocks(Box::new(job)));
            return None;
        }
        next
    }

    // ── 스레드의 결과 ────────────────────────────────────────────────────

    pub(super) fn on_claude(&mut self, r: Report) {
        let now = self.hub.core.now();
        match r {
            Report::Screens(rows) => {
                self.hub.claude.scan_busy = false;
                self.on_screens(rows, now);
                self.hub.claude.poke_if_waiting();
            }
            Report::Blocks(b) => {
                self.hub.claude.block_busy = false;
                self.on_blocks(*b, now);
                self.hub.claude.poke(now);
            }
            Report::Lost { blocks } => {
                let c = &mut self.hub.claude;
                *(if blocks { &mut c.block_busy } else { &mut c.scan_busy }) = false;
                // 같은 화면을 곧장 다시 읽으면 또 죽는다. 다음 출력을 기다린다.
                c.last_scan = now;
            }
            Report::Anchor(a) => self.on_anchor(a),
            Report::Name { key, cwd, keyword, named } => self.on_name(key, cwd, keyword, named),
            Report::Exited { key, gone } => {
                let send = self.hub.claude_at(key).filter(|_| gone).and_then(|p| p.bang.exited());
                if send.is_some() {
                    self.hub.restore_forget(&[key.0], None, None);
                }
                if let (Some(b), Some(p)) = (send, self.hub.panes.get(&key.0)) {
                    p.io.write(b);
                }
            }
            Report::Usage(got) => self.on_usage(got, now),
            Report::Fullscreen(off) => {
                if self.hub.claude.fullscreen_said.replace(off.at) != Some(off.at) {
                    let msg = fullscreen::notice(&off);
                    for id in self.clients.iter().map(|c| c.id).collect::<Vec<_>>() {
                        self.hub.send_now(id, &msg);
                    }
                }
            }
            Report::Sessions { client, found, token } => self.on_sessions(client, found, token),
            Report::Turns(t) => self.on_turns(t),
            Report::Reply(client, v) => self.hub.send_now(client, &v),
        }
    }

    fn on_screens(&mut self, rows: Vec<(Key, u64, Option<Box<Facts>>)>, now: f64) {
        let mut told: Vec<SessionId> = Vec::new();
        for (key, seq, facts) in rows {
            let pane = key.0;
            if self.hub.claude_key(pane) != Some(key) {
                continue;
            }
            let Some(facts) = facts else {
                if let Some(c) = self.hub.claude.panes.get_mut(&pane) {
                    c.t.defer(seq);
                }
                continue;
            };
            let Some((s, Some(wid))) = self.tree.locate(pane) else { continue };
            if self.scanned(s, wid, pane, seq, &facts, now) && !told.contains(&s) {
                told.push(s);
            }
        }
        for s in told {
            self.status_all(s, false);
        }
    }

    /// 읽은 화면 한 장을 상태 기계에 먹이고 그 답을 한다. 상태줄을 다시 보내야 하면 true.
    fn scanned(&mut self, s: SessionId, wid: i64, pane: PaneId, seq: u64, f: &Facts, now: f64) -> bool {
        let previewed = self.clients.iter().any(|c| c.preview_wid == Some(wid));
        let Some(sess) = self.tree.session_mut(s) else { return false };
        let front = sess.active_tab().is_some_and(|t| t.wid() == wid);
        let Some(tab) = sess.tabs_mut().iter_mut().find(|t| t.wid() == wid) else { return false };
        let hub = &mut self.hub;
        let (Some(slot), Some(c)) = (hub.panes.get(&pane), hub.claude.panes.get_mut(&pane)) else {
            return false;
        };
        let env = Env {
            now,
            visible: front || previewed,
            announce: !front && tab.monitor_claude && !tab.has_claude_done,
            auto_yes: self.options.claude_auto_yes,
            auto_redraw: self.options.claude_auto_redraw,
            clear_message: &self.options.prompt_clear_message,
            usage_account: hub.claude.usage.value.as_ref().and_then(|u| u["account"].as_str()),
            fg_claude: slot.fg_claude,
        };
        let out = c.t.step(seq, f, &env, &mut hub.claude.session_seq);
        for w in &out.writes {
            slot.io.write(w);
        }
        tab.has_claude_done |= out.done;
        if out.cleared {
            c.clear.latch = true;
        }
        if out.cleared || out.gone {
            c.forget_file();
        }
        let gone = c.t.s.claude.is_none() && c.blocks.is_some();
        if gone {
            (c.blocks, c.sign) = (None, None);
        }
        if out.dirty {
            slot.io.screen().pane.set_dirty(true);
        }
        if let Some(l) = &out.log {
            hub.core.log("claude_format_unrecognized", l);
        }
        if out.started {
            hub.claude.usage.kick(now);
            hub.claude.files_at = now;
            work::once(&hub.core, "claude-fullscreen", || {
                let configured = std::env::var("CLAUDE_CONFIG_DIR").ok();
                let files = usageapi::account_files(configured.as_deref());
                files.iter().find_map(|f| fullscreen::read(f)).map(Report::Fullscreen)
            });
        }
        if out.redraw {
            crate::cmd::Host::redraw(hub, Some(&[pane]));
        }
        if out.dirty {
            self.cadence.poke(now);
        }
        if gone {
            self.send_blocks(pane);
        }
        out.changed
    }

    fn on_blocks(&mut self, b: Blocks, now: f64) {
        let Some(c) = self.hub.claude_at(b.key) else { return };
        c.rest = now + (b.cost * BLOCK_REST).max(FRAME);
        c.clear = Clear { latch: c.clear.latch, ..b.clear };
        c.sign = Some(Sign { latch: false, ..b.sign });
        // 짓는 동안 Claude 가 끝났다.
        if c.t.s.claude.is_none() || c.blocks == b.wire {
            return;
        }
        c.blocks = b.wire;
        self.send_blocks(b.key.0);
        if let Some(p) = self.hub.panes.get(&b.key.0) {
            // 접어 둔 클라는 블록이 바뀌면 화면도 바뀐다.
            p.io.screen().pane.set_dirty(true);
        }
        self.cadence.poke(now);
    }

    /// 지금 블록. Claude 의 턴이 있으면 그것, 없으면 셸 통합의 것이다.
    pub(super) fn pane_blocks(&self, pane: PaneId) -> Option<Vec<Value>> {
        let turns = self.hub.claude.panes.get(&pane).and_then(|c| c.blocks.clone());
        turns.or_else(|| match self.hub.panes.get(&pane)?.io.screen().blocks.wire()? {
            Value::Array(v) => Some(v),
            _ => None,
        })
    }

    fn send_blocks(&mut self, pane: PaneId) {
        let msg = json!({"t": "blocks", "pane": pane, "blocks": self.pane_blocks(pane).unwrap_or_default()});
        self.to_watchers(pane, "blocks", &msg);
    }

    /// 그 패널을 보고 있고 `cap` 을 아는 클라에게.
    fn to_watchers(&mut self, pane: PaneId, cap: &str, msg: &Value) {
        let Some((s, _)) = self.tree.locate(pane) else { return };
        if self.tree.session(s).and_then(|x| x.active_window()).is_none_or(|w| !w.contains(pane)) {
            return;
        }
        for id in self.watchers(s) {
            if self.hub.conns.iter().any(|c| c.id == id && c.has(cap)) {
                self.hub.send_now(id, msg);
            }
        }
    }

    // ── 기록 파일과 이름 ─────────────────────────────────────────────────

    fn claude_files(&mut self, now: f64) {
        let core = self.hub.core.clone();
        let tail = self.hub.conns.iter().any(|c| c.has("claude"));
        for (id, slot) in &self.hub.panes {
            let Some(c) = self.hub.claude.panes.get_mut(id) else { continue };
            let s = &c.t.s;
            let ours = s.claude.is_some() || s.hdr_claude || s.fmt_unknown;
            if !ours || c.asked.is_some_and(|t| now - t < LOST) {
                continue;
            }
            c.asked = Some(now);
            let (key, generation) = ((*id, slot.io.epoch), c.generation);
            let job = IoJob::Anchor { key, pid: slot.io.pid(), generation, tail };
            if self.hub.claude.io.is_none() {
                self.hub.claude.io = work::filer(core.clone()).ok();
            }
            if let Some(tx) = &self.hub.claude.io {
                let _ = tx.send(job);
            }
        }
    }

    fn on_anchor(&mut self, a: Anchor) {
        let Some(c) = self.hub.claude_at(a.key).filter(|c| c.generation == a.generation) else { return };
        c.asked = None;
        let same = match (&c.prompts, &a.prompts) {
            (Some(x), Some(y)) => Arc::ptr_eq(x, y),
            (x, y) => x.is_none() && y.is_none(),
        };
        if !same {
            c.anchors += 1;
        }
        let name = a.path.as_ref().and_then(|p| p.file_name());
        c.t.transcript = name.map(|n| n.to_string_lossy().into_owned());
        (c.path, c.prompts) = (a.path, a.prompts);
        if let Some(tail) = a.tail {
            c.tail = Some(tail.clone());
            self.to_watchers(a.key.0, "claude", &json!({"t": "claude", "pane": a.key.0, "tail": tail}));
        }
        if !same {
            self.hub.claude.poke(self.hub.core.now());
        }
    }

    /// 규칙에 걸린 폴더에서 Claude 가 처음 뜨면 이름을 맞춘다. 패널마다 한 번뿐이다.
    fn sync_name(&mut self, key: Key, core: &CoreHandle) {
        let rules = &self.options.namesync_rules;
        if !self.options.namesync_auto || rules.is_empty() {
            return;
        }
        let Some(c) = self.hub.claude.panes.get_mut(&key.0) else { return };
        if c.t.s.claude.is_none() || std::mem::replace(&mut c.name.synced, true) {
            return;
        }
        let pid = self.hub.panes.get(&key.0).and_then(|p| p.io.pid());
        self.hub.claude.io_job(core, IoJob::Name { key, pid, rules: rules.clone() });
    }

    fn on_name(&mut self, key: Key, cwd: Option<String>, keyword: Option<String>, named: bool) {
        let mark = self.hub.panes.get(&key.0).and_then(|p| p.io.screen().cc_title.clone());
        let titled = mark.zip(self.hub.keys.get(&key.0)).and_then(|(m, k)| namesync::titled(&m, k));
        let Some(c) = self.hub.claude_at(key) else { return };
        if cwd.is_some() {
            c.name.cwd = cwd;
        }
        let Some(kw) = keyword else { return };
        let repeat = c.name.last.replace(kw.clone()).as_ref() == Some(&kw);
        if let Some(t) = titled {
            c.t.s.cc_titled = Some(t);
        }
        // 셸이 이미 제목을 붙여 띄운 Claude 다. 또 치면 사용자의 입력에 섞인다.
        if !repeat && !named && c.t.s.cc_titled.is_none() {
            c.t.pending_rename = Some(kw.clone());
            c.t.force();
        }
        let Some((s, Some(wid))) = self.tree.locate(key.0) else { return };
        let mut changed = false;
        if let Some(t) = self.tree.session_mut(s).and_then(|x| x.tabs_mut().iter_mut().find(|t| t.wid() == wid))
            && t.name != kw
        {
            t.name.clone_from(&kw);
            t.window.auto_rename = false;
            changed = true;
        }
        if let Some(p) = self.hub.panes.get_mut(&key.0).filter(|p| p.title != kw) {
            p.title = kw;
            changed = true;
        }
        self.hub.claude.poke(self.hub.core.now());
        if changed {
            self.status_all(s, false);
        }
    }

    // ── 사용량 ───────────────────────────────────────────────────────────

    /// 사용량 API 를 부른다. `force` 가 아니면 Claude 를 쓰고 있을 때만 부른다.
    pub(super) fn ask_usage(&mut self, now: f64, force: bool) {
        let c = &mut self.hub.claude;
        if c.usage_off || !c.usage.begin(now) {
            return;
        }
        let sure = force || c.panes.values().any(|p| p.t.s.claude.is_some());
        work::once(&self.hub.core, "claude-usage", move || {
            let active = || {
                let root = work::projects()?;
                transcript::recent_activity_cwd(ACTIVITY, usagefetch::wall(), &root)
            };
            Some(Report::Usage((sure || active().is_some()).then(usagefetch::query)))
        });
    }

    fn on_usage(&mut self, got: Option<Result<Value, usageapi::UsageError>>, now: f64) {
        let Some(got) = got else { return self.hub.claude.usage.skip() };
        match self.hub.claude.usage.finish(got, now, usagefetch::wall()) {
            Ok(true) => {
                for s in self.session_ids() {
                    self.status_all(s, false);
                }
            }
            Ok(false) => {}
            Err(kind) => self.hub.core.log("usage_api", kind),
        }
    }

    // ── 상태줄 ───────────────────────────────────────────────────────────

    /// 탭의 대표 상태.
    pub(super) fn tab_claude(&self, tab: &Tab) -> Option<&'static str> {
        let one = |p: PaneId| {
            let s = &self.hub.claude.panes.get(&p)?.t.s;
            Some(match s.claude? {
                State::Limit => (4, "limit"),
                State::Busy => (3, "busy"),
                State::Idle if s.interrupted => (2, "interrupted"),
                State::Idle => (1, "idle"),
            })
        };
        tab.window.panes().into_iter().filter_map(one).max().map(|s| s.1)
    }

    /// `status` 의 Claude 칸과 프롬프트 기록.
    pub(super) fn claude_status(&self, s: SessionId, full: bool, client: ClientId) -> Value {
        let c = &self.hub.claude;
        let win = self.tree.session(s).and_then(|x| x.active_window());
        let blank = PaneClaude::default();
        let shown: Vec<(PaneId, &PaneClaude)> = win
            .map(|w| w.panes())
            .unwrap_or_default()
            .into_iter()
            .map(|p| (p, c.panes.get(&p).unwrap_or(&blank)))
            .collect();
        let rows: Vec<Value> = shown
            .iter()
            .map(|(id, p)| {
                let s = &p.t.s;
                json!({
                    "id": id, "claude": s.claude.map(State::as_str), "prompt": s.last_prompt,
                    "perm_mode": s.perm_mode, "bypass_ok": s.bypass_seen,
                })
            })
            .collect();
        let active = win.and_then(|w| c.panes.get(&w.active_pane())).unwrap_or(&blank);
        let a = &active.t.s;
        let on = a.claude.is_some();
        let model = a.model.as_ref().filter(|_| on);
        let sonnet = model.is_some_and(|m| m.starts_with("sonnet"));
        let used = c.usage.value.as_ref();
        let pct = |key: &str, when: bool| percent(used, key).filter(|_| on && when);
        let age = used.map(|_| (usagefetch::wall() - c.usage.at).max(0.0) as i64);
        let mut m = json!({
            "panes_claude": rows, "claude_active": on,
            "claude_usage": a.usage.as_ref().filter(|u| on && !u.is_empty()),
            "tok5h_pct": pct("session", !sonnet), "week_sonnet_pct": pct("week_sonnet", sonnet),
            "tok7d_pct": pct("week_all", !sonnet).map(|p| p.clamp(0, 100)),
            "claude_warn": a.warn, "claude_warn_kind": a.warn_kind, "claude_warn_n": a.warn_n,
            "usage_limits": used, "usage_age_sec": age, "claude_model": model,
            "claude_account": active.t.account, "claude_account_full": active.t.account_full,
            "prompt_clear": a.prompt_clear_mode, "prompt_clear_queue": active.t.clear_queue,
            "claude_auto_redraw": self.options.claude_auto_redraw,
            "claude_auto_yes": self.options.claude_auto_yes,
            "ph_max_lines": self.options.ph_max_lines,
        });
        let claude = shown.iter().filter(|(_, p)| p.t.s.claude.is_some());
        m["ph_panes"] = self.prompts_for(client, claude, full).into();
        m
    }

    /// 프롬프트 기록은 바뀐 것만 싣는다. 목록에서 빠진 패널은 클라가 버리므로 보낸 적도 잊는다.
    fn prompts_for<'a>(
        &self,
        client: ClientId,
        panes: impl Iterator<Item = &'a (PaneId, &'a PaneClaude)>,
        full: bool,
    ) -> Vec<Value> {
        let mut told = self.hub.claude.told.borrow_mut();
        let told = told.entry(client).or_default();
        let mut old = std::mem::take(told);
        let mut out = Vec::new();
        for (id, p) in panes {
            let (texts, ids) = p.hist.recent();
            let mut row = json!({"id": id});
            let known = old.remove(id).filter(|(t, i)| t == texts && i == ids);
            if full || known.is_none() {
                (row["h"], row["ids"]) = (json!(texts), json!(ids));
            }
            told.insert(*id, known.unwrap_or_else(|| (texts.to_vec(), ids.to_vec())));
            out.push(row);
        }
        out
    }

    /// Claude 패널 안의 누르는 자리.
    pub(super) fn claude_zones(&self, rects: &[PaneRect]) -> Vec<Value> {
        let mut out = Vec::new();
        for r in rects.iter().filter(|r| self.hub.claude.state(r.id).is_some()) {
            let Some(slot) = self.hub.panes.get(&r.id) else { continue };
            let lines: Vec<String> = {
                let s = slot.io.screen();
                let top = if s.pane.alt_active() { 0 } else { s.pane.history_len() - s.pane.scroll().min(s.pane.history_len()) };
                (top..top + s.pane.rows()).map(|y| s.pane.row_text(y).unwrap_or_default()).collect()
            };
            for z in footerzones::scan_pane(&lines, (r.x, r.y, r.w, r.h)) {
                let (opens, send) = match z.kind.effect() {
                    ZoneEffect::Open(name) => (name, ""),
                    ZoneEffect::Send(keys) => ("", keys),
                };
                if z.x1 <= z.x0 {
                    continue;
                }
                let mut v = json!({
                    "x": z.x0, "y": z.y, "w": z.x1 - z.x0, "h": 1, "pane": r.id,
                    "do": z.kind.as_str(), "opens": opens, "send": send, "name": "claude-code",
                });
                if z.kind == ZoneKind::Perm {
                    v["nav"] = true.into();
                }
                out.push(v);
            }
        }
        out
    }

    /// 누르는 자리를 다시 볼 까닭이 있는지 가르는 표지.
    pub(super) fn zones_sign(&self, rects: &[PaneRect]) -> Vec<(PaneId, u64, usize)> {
        let on = rects.iter().filter(|r| self.hub.claude.state(r.id).is_some());
        on.filter_map(|r| {
            let s = self.hub.panes.get(&r.id)?.io.screen();
            Some((r.id, s.pane.feed_seq(), s.pane.scroll()))
        })
        .collect()
    }
}

impl Claude {
    fn poke_if_waiting(&mut self) {
        if self.panes.values().any(PaneClaude::waiting) || self.any() {
            self.arm(self.last_scan + FRAME);
        }
    }

    /// `/exit` 예약을 건다.
    pub fn bang_timer(pane: PaneId, epoch: u64, now: f64) -> (f64, Timer) {
        (now + crate::features::claude::exitbang::STEP, Timer::Bang { pane, epoch })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_restart_keeps_what_the_panel_knew_and_what_it_did_not() {
        let mut old = Claude::new();
        let p = old.panes.entry(3).or_default();
        (p.t.s.claude, p.t.s.session_id) = (Some(State::Idle), 41);
        p.t.s.last_prompt = "fix it".into();
        p.t.clear_queue = vec!["next".into()];
        (p.name.synced, p.name.last) = (true, Some("app".into()));
        p.hist.input(b"one\rtwo\r", 1.0);
        let mut carry = Map::new();
        carry.insert("plugin_state".into(), json!({"other": 1}));
        old.save_into(3, &mut carry);
        assert_eq!(carry["plugin_state"]["other"], 1);

        let mut new = Claude::new();
        new.restored(9, &carry, 0.0);
        let q = &new.panes[&9];
        assert_eq!((q.t.s.claude, q.t.s.last_prompt.as_str()), (Some(State::Idle), "fix it"));
        assert_eq!((&q.t.clear_queue, q.name.synced, q.name.last.as_deref()), (&vec!["next".to_owned()], true, Some("app")));
        assert_eq!(q.hist.pairs(), old.panes[&3].hist.pairs());
        assert_eq!(new.session_seq, 41);
        // 깨진 저장은 기본값으로 간다.
        let bad = json!({"plugin_state": {"_ph_history": ["a"], "_ph_ids": [-5]}, "prompt_clear_queue": 3});
        new.restored(5, bad.as_object().unwrap(), 0.0);
        assert_eq!(new.panes[&5].hist.pairs(), [("a".to_owned(), 0)]);
    }
}

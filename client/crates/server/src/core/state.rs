//! 코어 스레드: 사건을 받아 상태를 바꾸고, 바뀐 것을 보낸다. 정본 `serverio.handle_client` 의
//! 메시지 갈래와 `serverpty` 의 패널 끝 처리.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, OnceLock};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, SyncSender, channel};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};

use super::claude_restore;
use super::claude_work;
use super::feat::{self, Job, Work};
use super::featwire;
use super::hostmode::HostEvent;
use super::hub::{Conn, Effect, Hub, SWITCH_NUDGE_GAP, Switch};
use super::search;
use super::restart::After;
use super::special;
use super::remote::Remotes;
use crate::cmd::args::{int, truthy};
use crate::cmd::dispatch::REMOTE_FIRST;
use crate::cmd::table::TABLE;
use crate::cmd::{
    ClientId, ClientState, CloseScope, Ctx, Host, Locale, Options, Outcome, SpawnReq, Stop,
    UNIMPLEMENTED, dispatch, handle_control,
};
use crate::diag::perf::Phase;
use crate::diag::{ErrorLog, Perf};
use crate::features::{ime, issue::Issue, ncd};
use crate::features::overlays::PaneRect;
use crate::ipc::{ClientWriter, EndpointPaths, HelloInfo, Published, wire};
use crate::persist;
use crate::pipeline::cadence::{Due, ECHO_WINDOW};
use crate::pipeline::{Cadence, Lane, PaneSink, Typed, lane};
use crate::remote::NestEvent;
use crate::remote::session::LinkEvent;
use crate::tree::{ClientView, Leaf, Orient, PaneId, SessionId, Tree, session_size};

/// 전경 명령을 다시 재는 주기(초).
const FG_PERIOD: f64 = 2.0;
/// 죽은 앱이 남긴 마우스 추적·키보드 프로토콜을 살피는 주기(초 · 정본 `_autorename_loop`).
const STALE_PERIOD: f64 = 2.0;
/// 조용한 클라를 살피는 주기와, 끊는 침묵(초).
const SWEEP_PERIOD: f64 = 5.0;
const IDLE_LIMIT: f64 = 30.0;
/// 마지막으로 보낸 뒤 OS 타이머를 촘촘히 두는 시간(초).
const HIRES_HOLD: f64 = 1.0;
/// 셸을 끝내며 기다리는 상한.
pub(super) const CLOSE_LIMIT: Duration = Duration::from_secs(2);
/// 처음 세션의 크기. 붙는 클라가 제 크기로 고친다.
const FIRST_GRID: (i32, i32) = (80, 24);

pub enum Event {
    /// 듣기 시작했다. 저장된 배치를 되살리고 기본 세션을 띄운다.
    Start { published: Box<Published>, done: SyncSender<()> },
    Hello { id: ClientId, info: Box<HelloInfo>, writer: ClientWriter, lane: Arc<Lane> },
    Msg(ClientId, Map<String, Value>),
    Typed(ClientId, Typed),
    Gone(ClientId),
    List(SyncSender<Value>),
    Control { line: String, reply: SyncSender<Value> },
    Stop(Stop),
    /// 어느 패널에 볼 것이 생겼다.
    Wake,
    PaneEnded { pane: PaneId, epoch: u64, error: Option<String> },
    /// 전경 명령을 쟀다: (패널, 세대, 이름, Claude 인가).
    Foreground(Vec<(PaneId, u64, Option<String>, bool)>),
    /// 기능 스레드가 일을 마쳤다. `effects` 를 먼저 하고 `replies` 를 보낸다.
    Feature { client: ClientId, effects: Vec<ncd::Effect>, replies: Vec<Value> },
    Search(search::Done),
    Claude(claude_work::Report),
    Restore(claude_restore::Report),
    /// pty-host 연결의 소식.
    Host(HostEvent),
    /// `hello` 가 아닌 첫 프레임이 묻는 것.
    Special(special::Ask),
    /// 상류 연결의 스레드가 하는 말. 번호는 그 연결의 것이다.
    Remote(u64, LinkEvent),
    /// 패널 출력에 원격 pytmux 의 승격 신호가 있다.
    Nest { pane: PaneId, epoch: u64, events: Vec<NestEvent> },
    /// 승격을 청한 패널의 자식 ssh 명령줄을 찾았다.
    NestAsked { pane: PaneId, epoch: u64, who: String, argvs: Vec<Vec<String>> },
}

struct Shared {
    zero: Instant,
    /// `Wake` 가 이미 줄에 있다.
    woken: AtomicBool,
    log: ErrorLog,
    perf: Perf,
    issue: OnceLock<Issue>,
}

/// 다른 스레드가 코어에 말하는 손잡이.
#[derive(Clone)]
pub struct CoreHandle {
    tx: Sender<Event>,
    shared: Arc<Shared>,
}

impl CoreHandle {
    pub fn send(&self, e: Event) {
        // 코어가 내려간 뒤면 받을 이가 없다. 보내는 쪽도 곧 끝난다.
        let _ = self.tx.send(e);
    }

    /// 서버 시계(초). 0 보다 크다 — 조작 시각 0 은 «조작한 적 없음» 이다.
    pub fn now(&self) -> f64 {
        self.shared.zero.elapsed().as_secs_f64() + 1.0
    }

    /// 설계된 경로의 진단. 결함이면 [`Self::error_log`] 의 `failure` 로 적는다.
    pub fn log(&self, place: &str, detail: &str) {
        self.shared.log.note(place, detail);
    }

    pub fn error_log(&self) -> &ErrorLog {
        &self.shared.log
    }

    pub fn perf(&self) -> &Perf {
        &self.shared.perf
    }

    /// 이슈 연동의 신원. 설치 키가 없으면 없다.
    pub fn issue(&self) -> Option<&Issue> {
        self.shared.issue.get()
    }

    /// 상태 디렉터리가 전용임이 확인된 뒤, 셸을 띄우기 전에 부른다.
    pub fn load_issue(&self) {
        if let Some(i) = special::load(self, self.tx.clone()) {
            let _ = self.shared.issue.set(i);
        }
    }
}

impl PaneSink for CoreHandle {
    fn wake(&self) {
        if !self.shared.woken.swap(true, Ordering::AcqRel) {
            self.send(Event::Wake);
        }
    }

    fn ended(&self, pane: i64, epoch: u64, error: Option<String>) {
        self.send(Event::PaneEnded { pane, epoch, error });
    }

    fn now(&self) -> f64 {
        CoreHandle::now(self)
    }

    fn log(&self, place: &str, detail: &str) {
        CoreHandle::log(self, place, detail);
    }

    fn perf(&self) -> Option<&Perf> {
        Some(&self.shared.perf)
    }

    fn nest(&self, pane: i64, epoch: u64, events: Vec<NestEvent>) {
        self.send(Event::Nest { pane, epoch, events });
    }
}

/// 이 서버의 판. 정본은 p4 번호를 묻지만 이진은 지은 판이 박혀 있다.
pub fn version() -> String {
    let env = std::env::var("PYTMUX_CODE_VERSION").ok().filter(|v| !v.is_empty());
    env.unwrap_or_else(|| concat!("rust:", env!("CARGO_PKG_VERSION")).into())
}

/// 붙은 클라에 첫 프레임으로 보내는 능력 광고.
///
/// 아직 안 옮긴 action 과 능력은 빼고 광고한다(의도한 차이) — 클라가 «이 서버는 모른다» 로 다룬다.
pub fn server_caps() -> Value {
    let done = |a: &&str| {
        let ours = feat::REQUESTS.contains(a) || featwire::REQUESTS.contains(a);
        ours || (!UNIMPLEMENTED.contains(a) && !REMOTE_FIRST.contains(a))
    };
    let mut actions: Vec<&str> = TABLE.iter().map(|r| r.action).filter(done).collect();
    actions.extend(REMOTE_FIRST);
    actions.sort_unstable();
    json!({"t": "server_caps", "actions": actions, "caps": [ime::fix::CAPS[0], ime::fix::CAPS[1], "prompt_edit"]})
}

pub struct Core {
    pub(super) tree: Tree,
    pub(super) options: Options,
    buffers: Vec<String>,
    /// 붙은 차례대로. `hub.conns` 와 같은 클라들이다.
    pub(super) clients: Vec<ClientState>,
    pub(super) hub: Hub,
    pub(super) remotes: Remotes,
    pub(super) cadence: Cadence,
    /// 세션마다 지금 보이는 패널의 내용 영역. 배치를 셈할 때 고친다.
    pub(super) rects: std::collections::HashMap<SessionId, Vec<PaneRect>>,
    rx: Receiver<Event>,
    handle: CoreHandle,
    fg_at: f64,
    fg_busy: bool,
    stale_at: f64,
    sweep_at: f64,
    switch_seq: u64,
    hires: HiRes,
    /// 타이머를 도로 내릴 시각.
    hires_until: f64,
}

/// 코어 스레드를 띄운다. 옵션은 여기서 읽는다 — 듣기 전에 온 요청이 기본값을 보지 않게.
///
/// `resume` 은 앞 서버가 남긴 재시작 파일이다.
pub fn start(
    paths: EndpointPaths,
    log: ErrorLog,
    resume: Option<std::path::PathBuf>,
) -> std::io::Result<(CoreHandle, JoinHandle<After>)> {
    let (tx, rx) = channel();
    let shared = Shared { zero: Instant::now(), woken: AtomicBool::new(false), log, perf: Perf::new(), issue: OnceLock::new() };
    let handle = CoreHandle { tx, shared: Arc::new(shared) };
    let h = handle.clone();
    let thread = std::thread::Builder::new().name("core".into()).spawn(move || {
        let mut core = Core::new(paths, h, rx);
        core.hub.resume = resume;
        core.run()
    })?;
    Ok((handle, thread))
}

impl Core {
    fn new(paths: EndpointPaths, handle: CoreHandle, rx: Receiver<Event>) -> Self {
        let saved = persist::load(&paths.with_suffix(".opts.json")).unwrap_or_default();
        let loaded = Options::load(&saved);
        let mut hub = Hub::new(handle.clone(), paths);
        if let Some(text) = &loaded.retired_rules {
            hub.write_text(".claude-rules.retired.txt", &format!("{text}\n"));
        }
        hub.history_limit = loaded.options.history_limit;
        hub.shell_integration = loaded.options.shell_integration;
        hub.claude.set_auto_yes(loaded.options.claude_auto_yes, handle.now());
        hub.exact.on = loaded.options.claude_edit_exact;
        hub.restore.on = loaded.options.claude_restore;
        if loaded.save {
            hub.save_options(&loaded.options.to_json());
        }
        Self {
            tree: Tree::new(),
            options: loaded.options,
            buffers: Vec::new(),
            clients: Vec::new(),
            hub,
            remotes: Remotes::default(),
            cadence: Cadence::default(),
            rects: Default::default(),
            rx,
            handle,
            fg_at: 0.0,
            fg_busy: false,
            stale_at: 0.0,
            sweep_at: 0.0,
            switch_seq: 0,
            hires: HiRes::default(),
            hires_until: 0.0,
        }
    }

    fn run(mut self) -> After {
        loop {
            let now = self.handle.now();
            if self.hub.stop_at.is_some_and(|t| t <= now) {
                break;
            }
            let wait = Duration::from_secs_f64((self.next_deadline(now) - now).clamp(0.0, 60.0));
            match self.rx.recv_timeout(wait) {
                Ok(e) => self.guard(|c| c.on_event(e)),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => break,
            }
            // 밀린 것을 조금 더 처리하고 한 번에 그린다. 끝없이 와도 flush 를 굶기지 않는다.
            for _ in 0..64 {
                let Ok(e) = self.rx.try_recv() else { break };
                self.guard(|c| c.on_event(e));
            }
            self.guard(Self::on_timers);
            let now = self.handle.now();
            if let Some(due) = self.cadence.due(now) {
                let late = now - self.cadence.deadline().unwrap_or(now);
                self.timed_flush(due, now, late);
                // 그리다 패닉했으면 박자가 안 넘어가 헛돈다.
                if self.cadence.due(now).is_some() {
                    self.cadence.flushed(now, false, true);
                }
            }
        }
        self.hires.set(false);
        self.remotes.shutdown();
        if let Some(i) = self.handle.issue() {
            i.runs.close();
        }
        self.hub.restore_finish();
        self.leave()
    }

    /// 사건 하나의 사고가 서버를 못 내린다(정본의 메시지별 예외 가드). 까닭은 패닉 훅이 적었다.
    pub(super) fn guard(&mut self, f: impl FnOnce(&mut Self)) {
        let _ = catch_unwind(AssertUnwindSafe(|| f(self)));
    }

    /// flush 한 번을 재며 돈다. 송신 시간은 뺀다.
    fn timed_flush(&mut self, due: Due, now: f64, late: f64) {
        let core = self.handle.clone();
        let (perf, t0) = (core.perf(), Instant::now());
        let wrote = perf.total(Phase::Write);
        self.guard(|c| c.flush(now));
        let took = t0.elapsed().saturating_sub(perf.total(Phase::Write).saturating_sub(wrote));
        match due {
            Due::Tick => {
                perf.loop_woke(Duration::from_secs_f64(late.max(0.0)), Duration::ZERO);
                perf.add(Phase::FlushTick, took, 0);
            }
            Due::Kick => perf.add(Phase::FlushKick, took, 0),
        }
    }

    fn next_deadline(&self, now: f64) -> f64 {
        let mut at = now + 60.0;
        if self.hub.conns.iter().any(|c| c.fix.is_some()) {
            at = now + ime::fix::POLL;
        }
        let timers = self.hub.timers.iter().map(|t| t.0);
        let timers = timers.chain(self.hub.anim.due()).chain(self.focus_due()).chain(self.hub.exact.due());
        let timers = timers.chain(self.hub.restore.due());
        let timers = timers.chain(self.hub.claude.deadline()).chain(self.hub.search.deadline());
        for t in timers.chain(self.cadence.deadline()).chain(self.hub.stop_at).chain(self.remotes.deadline()) {
            at = at.min(t);
        }
        if self.hires.0 {
            at = at.min(self.hires_until);
        }
        // 회수할 모드가 켜진 패널이 있을 때만 깬다 — 한가한 서버는 그대로 잔다.
        if self.hub.panes.values().any(|p| p.io.modes_on()) {
            at = at.min(self.stale_at);
        }
        if !self.clients.is_empty() {
            at = at.min(self.sweep_at).min(self.fg_at);
        }
        at
    }

    fn on_timers(&mut self) {
        let now = self.handle.now();
        let (due, later): (Vec<_>, Vec<_>) =
            std::mem::take(&mut self.hub.timers).into_iter().partition(|t| t.0 <= now);
        self.hub.timers = later;
        for (_, t) in due {
            self.hub.fire(t);
        }
        // 보는 클라가 없어도 큐와 예약은 돈다.
        self.claude_timers(now);
        self.search_timers(now);
        self.remote_timers(now);
        if self.hires_until <= now {
            self.hires.set(false);
        }
        self.anim_tick(now);
        self.poll_fixes();
        self.expire_focuses(now);
        self.expire_exact(now);
        self.restore_timers(now);
        // 보는 클라가 없어도 돈다 — 다음에 붙는 클라가 죽은 앱의 모드를 받지 않게(정본도 늘 돈다).
        if self.stale_at <= now {
            self.stale_at = now + STALE_PERIOD;
            self.sweep_stale_modes();
        }
        if self.clients.is_empty() {
            return;
        }
        if self.sweep_at <= now {
            self.sweep_at = now + SWEEP_PERIOD;
            self.sweep(now);
        }
        if self.fg_at <= now {
            self.fg_at = now + FG_PERIOD;
            self.measure_foreground();
        }
    }

    /// 한동안 타이머를 촘촘히 둔다.
    pub(super) fn wake_clock(&mut self, now: f64) {
        self.hires_until = now + HIRES_HOLD;
        self.hires.set(true);
    }

    // ── 사건 ─────────────────────────────────────────────────────────────

    fn on_event(&mut self, e: Event) {
        if self.hub.stop_at.is_some() {
            return self.on_event_stopping(e);
        }
        match e {
            Event::Start { published, done } => {
                self.hub.endpoint = published.resolved;
                self.restore();
                let _ = done.try_send(());
            }
            Event::Hello { id, info, writer, lane } => {
                self.guard(|c| c.on_hello(id, *info, writer, lane.clone()));
                self.relane();
                lane.done();
            }
            Event::Msg(id, msg) => {
                // 교정이 에코를 기다리는 동안은 줄만 선다.
                if let Some(w) = self.hub.conn(id).and_then(|c| c.fix.as_mut()) {
                    return w.queue.push_back(Some(msg));
                }
                self.guard(|c| c.on_msg(id, msg));
                self.settle_msg(id);
            }
            Event::Typed(id, t) => self.on_typed(id, t),
            Event::Gone(id) => {
                if let Some(w) = self.hub.conn(id).and_then(|c| c.fix.as_mut()) {
                    return w.queue.push_back(None);
                }
                self.on_gone(id);
                self.relane();
            }
            Event::List(reply) => {
                let rows: Vec<Value> = self
                    .tree
                    .sessions()
                    .iter()
                    .map(|s| {
                        let n: usize = s.tabs().iter().map(|t| t.window.pane_count()).sum();
                        json!({"name": s.name(), "windows": s.tabs().len(), "panes": n})
                    })
                    .collect();
                let _ = reply.try_send(json!({"t": "list", "sessions": rows}));
            }
            Event::Control { line, reply } => {
                self.on_control(line, &reply);
                self.relane();
            }
            Event::Stop(why) => {
                self.hub.stop(why);
                self.say_bye();
            }
            Event::Wake => self.on_wake(),
            Event::PaneEnded { pane, epoch, error } => {
                self.on_pane_ended(pane, epoch, error);
                self.relane();
            }
            Event::Foreground(rows) => self.on_foreground(rows),
            Event::Special(ask) => {
                self.on_special(ask);
                self.relane();
            }
            Event::Feature { client, effects, replies } => {
                self.on_feature(client, effects, replies);
                self.relane();
            }
            Event::Search(done) => self.on_search(done),
            Event::Claude(r) => {
                self.guard(|c| c.on_claude(r));
                self.relane();
            }
            Event::Restore(r) => self.guard(|c| c.on_restore(r)),
            Event::Host(e) => self.on_host(e),
            Event::Remote(id, e) => {
                self.on_remote(id, e);
                self.relane();
            }
            Event::Nest { pane, epoch, events } => self.on_nest(pane, epoch, events),
            Event::NestAsked { pane, epoch, who, argvs } => {
                self.on_nest_asked(pane, epoch, &who, argvs);
            }
        }
    }

    /// 메시지 하나를 다 처리했다. 에코를 기다리면 아직 아니다 — 그 클라의 키가 앞질러 가지 않게.
    pub(super) fn settle_msg(&mut self, id: ClientId) {
        self.relane();
        if let Some(c) = self.hub.conn(id).filter(|c| c.fix.is_none()) {
            c.lane.done();
        }
    }

    /// 내려가는 중이다. 묻는 쪽에는 답하고 상태는 더 안 바꾼다.
    fn on_event_stopping(&mut self, e: Event) {
        match e {
            Event::List(r) => {
                let _ = r.try_send(json!({"t": "list", "sessions": []}));
            }
            Event::Control { reply, .. } => {
                let _ = reply.try_send(json!({"t": "ok", "result": "stopping"}));
            }
            Event::Start { done, .. } => {
                let _ = done.try_send(());
            }
            Event::Hello { writer, .. } => {
                // 재시작이면 `bye` 를 안 보낸다 — 클라가 곧 다음 서버에 다시 붙는다.
                if !self.hub.leaving.started() {
                    let _ = writer.send(&json!({"t": "bye"}));
                }
                writer.close_after_flush();
            }
            Event::Stop(why) => self.hub.restore.halt(why),
            // 뒤늦게 붙은 호스트도 알아야 함께 내린다.
            Event::Host(e) => self.on_host(e),
            _ => {}
        }
    }

    fn on_control(&mut self, line: String, reply: &SyncSender<Value>) {
        let line = Value::String(line);
        let r = self.with_ctx(|ctx| handle_control(ctx, &line));
        let text = r.unwrap_or_else(|e| {
            self.handle.error_log().failure("control", "", &e);
            format!("error: {e}")
        });
        let _ = reply.try_send(json!({"t": "ok", "result": text}));
        self.after_command();
        for s in self.session_ids() {
            self.broadcast(s);
        }
    }

    /// 저장된 배치가 있으면 되살리고, 없으면 셸 하나를 미리 띄운다.
    fn restore(&mut self) {
        self.hub.retire_bridge();
        self.resume();
        let resumed = !self.tree.is_empty();
        if !resumed
            && let Some(data) = self.hub.load_layout()
        {
            let hub = &mut self.hub;
            let (cols, rows) = FIRST_GRID;
            let r = self.tree.restore_layout(&data, &mut |m| {
                // 콘텐츠 종류를 아는 기능이 아직 없다 — 그 잎만 접는다.
                if m.contains_key("content") {
                    return Ok(None);
                }
                let req = SpawnReq { cols, rows, cwd: None, cmd: None, keep_shell: false };
                let pane = hub.spawn_pane(req).map_err(|_| ())?;
                let title = m.get("title").and_then(Value::as_str).unwrap_or("shell");
                hub.set_pane_title(pane, title);
                Ok(Some(Leaf::shell(pane, cols, rows)))
            });
            self.hub.close_panes(&r.discarded, CloseScope::Discarded);
        }
        self.restore_start(resumed);
        self.hub.listen_focus();
        self.default_session(FIRST_GRID);
        self.count();
        let pruned = self.hub.host.live().map(|l| l.finish_adoption()).unwrap_or_default();
        if !pruned.is_empty() {
            self.handle.log("ptyhost", &format!("주인 없는 호스트 패널을 닫았다: {pruned:?}"));
        }
    }

    /// 정본처럼 세션 이름을 묻지 않는다. 있으면 첫 세션, 없으면 만든다.
    fn default_session(&mut self, (cols, rows): (i32, i32)) -> Option<SessionId> {
        if let Some(s) = self.tree.first() {
            return Some(s);
        }
        let req = SpawnReq { cols, rows, cwd: None, cmd: None, keep_shell: false };
        match self.hub.spawn_pane(req) {
            Ok(p) => Some(self.tree.new_session(None, Leaf::shell(p, cols, rows))),
            Err(e) => {
                self.handle.error_log().failure("new_session", "", &e);
                None
            }
        }
    }

    fn on_hello(&mut self, id: ClientId, info: HelloInfo, writer: ClientWriter, lane: Arc<Lane>) {
        let now = self.handle.now();
        self.set_ambig(info.ambig_wide);
        let view = ClientView {
            cols: info.cols.into(),
            rows: info.rows.into(),
            last_active: 0.0,
            focus_at: 0.0,
        };
        let session = self.default_session((view.cols, view.rows));
        self.clients.push(ClientState::new(id, session, view));
        self.hub.conns.push(Conn::new(id, writer, lane, info.caps, info.cell_px, now));
        self.count_img_clients();
        self.count();
        self.cadence.poke(now);
        if let Some(s) = session {
            self.full_all(s);
        }
        self.sync_focus();
        // 이어 붙은 화면이 앱이 그린 것과 어긋나 있을 수 있다.
        self.hub.nudge_all();
    }

    pub(super) fn on_gone(&mut self, id: ClientId) {
        let session = self.session_of(id);
        self.clients.retain(|c| c.id != id);
        self.hub.conns.retain(|c| c.id != id);
        self.hub.search.forget_client(id);
        self.hub.claude.forget_client(id);
        self.hub.exact.forget_client(id.0, self.handle.now());
        self.focus_gone(id);
        self.count_img_clients();
        self.remotes.forget(id);
        if let Some(s) = session {
            self.full_all(s);
            self.sync_focus();
        }
    }

    pub(super) fn on_msg(&mut self, id: ClientId, msg: Map<String, Value>) {
        let now = self.handle.now();
        let t = msg.get("t").and_then(Value::as_str).unwrap_or_default();
        let Some(c) = self.hub.conn(id) else { return };
        c.last_seen = now;
        if t == "ping" {
            c.ever_pinged = true;
            let ts = msg.get("ts").cloned().unwrap_or_default();
            return self.hub.send_now(id, &json!({"t": "pong", "ts": ts}));
        }
        self.cadence.poke(now);
        if self.remote_msg(id, t, &msg) {
            return;
        }
        match t {
            "input" => self.input(id, &msg, now),
            "resize" => {
                self.touch(id, now);
                self.on_resize(id, &msg);
            }
            "focus" => {
                let on = msg.get("on").is_some_and(truthy);
                let changed = self.hub.conn(id).is_some_and(|c| std::mem::replace(&mut c.has_focus, on) != on);
                if changed {
                    self.sync_focus();
                }
                if on {
                    if let Some(c) = self.client(id) {
                        c.view.focus_at = now;
                    }
                    self.remirror(id);
                }
            }
            "scroll" => {
                self.touch(id, now);
                self.on_scroll(id, &msg);
                self.cadence.kick(now);
                self.remirror(id);
            }
            "set_ambig" => {
                self.set_ambig(msg.get("wide").is_some_and(truthy));
                self.hub.nudge_all();
                if let Some(s) = self.session_of(id) {
                    self.full_all(s);
                }
            }
            "cmd" => self.on_cmd(id, &msg),
            "img-get" => self.img_get(id, &msg),
            // 모르는 메시지는 정본도 조용히 넘긴다.
            _ => {}
        }
    }

    fn on_resize(&mut self, id: ClientId, msg: &Map<String, Value>) {
        use proto::message::{MAX_H, MAX_W, MIN_H, MIN_W};
        let cols = wire::clamp_dim(msg.get("cols"), MIN_W, MAX_W, 80);
        let rows = wire::clamp_dim(msg.get("rows"), MIN_H, MAX_H, 24);
        if let Some(c) = self.client(id) {
            (c.view.cols, c.view.rows) = (cols.into(), rows.into());
        }
        if let Some(px) = wire::cell_px(msg) {
            if let Some(c) = self.hub.conn(id) {
                c.cell_px = Some(px);
            }
        }
        if let Some(s) = self.session_of(id) {
            self.full_all(s);
        }
    }

    fn on_cmd(&mut self, id: ClientId, msg: &Map<String, Value>) {
        if special::is_gui_command(msg) {
            return self.gui_command(id, msg.get("args"));
        }
        let Some(msg) = &self.remote_cmd(id, msg) else { return };
        let action = msg.get("action").and_then(Value::as_str).unwrap_or_default();
        if feat::REQUESTS.contains(&action) {
            let job = Job::Request(action.into());
            return self.feature(id, job, Value::Object(msg.clone()));
        }
        if action == ime::fix::ACTION {
            return self.ime_fix(id, msg);
        }
        let out = self.with_ctx(|ctx| dispatch(ctx, id, msg));
        // 회신·방송이 먼저고 요청 클라의 재동기가 마지막이다.
        self.drain_effects();
        match out {
            Outcome::Full { switched: true } => self.full_switched(id),
            Outcome::Full { switched: false } => self.full(id, None),
            Outcome::Handled | Outcome::Ignored => {}
            Outcome::Failed(e) => self.handle.error_log().failure("dispatch(cmd)", action, &e),
            Outcome::Unimplemented(action) => {
                let text = format!("{action}: 이 서버(Rust)에는 아직 없는 기능입니다");
                self.hub.send_now(id, &json!({"t": "notice", "sev": "warn", "text": text}));
            }
        }
        self.after_command();
    }

    /// 명령을 돌린다. 트리·옵션·클라 표와 바깥일(`hub`)을 함께 빌려준다.
    fn with_ctx<R>(&mut self, f: impl FnOnce(&mut Ctx) -> R) -> R {
        f(&mut Ctx {
            tree: &mut self.tree,
            options: &mut self.options,
            buffers: &mut self.buffers,
            clients: &mut self.clients,
            host: &mut self.hub,
            locale: Locale::default(),
        })
    }

    pub(super) fn after_command(&mut self) {
        self.drain_effects();
        self.count();
        self.sync_focus();
        self.begin_restart();
        if self.hub.stop_at.is_some() && !self.hub.leaving.started() {
            self.say_bye();
        }
        self.cadence.poke(self.handle.now());
    }

    fn drain_effects(&mut self) {
        while let Some(e) = self.hub.effects.pop_front() {
            match e {
                Effect::Send(c, v) if v["t"] == "selection" => self.send_copy(c, v, None),
                Effect::Send(c, v) => self.hub.send_now(c, &v),
                Effect::Full(c) => self.full(c, None),
                Effect::Broadcast(s) => self.broadcast(s),
                Effect::Preview(c, wid) => self.preview(c, Some(wid)),
                Effect::Screen(c, req) => self.feature(c, Job::Screen, req),
                Effect::Claude(c, req) => self.claude_screen(c, &req),
                Effect::Cmd(c, action, msg) => self.core_cmd(c, action, &msg),
                Effect::Acts(pane, acts) => self.do_acts(pane, acts, None),
                Effect::RemotePin(s, i, v) => self.remote_pin(s, i, v),
            }
        }
    }

    pub(super) fn say_bye(&mut self) {
        for id in self.hub.conns.iter().map(|c| c.id).collect::<Vec<_>>() {
            self.hub.send_now(id, &json!({"t": "bye"}));
        }
    }

    // ── 기능 ─────────────────────────────────────────────────────────────

    /// 그 클라의 기능 스레드에 일을 맡긴다.
    fn feature(&mut self, id: ClientId, job: Job, msg: Value) {
        let pane = self.active_of(id);
        let cwd = pane.and_then(|p| self.hub.pane_cwd(p));
        let core = self.handle.clone();
        let Some(c) = self.hub.conn(id) else { return };
        let mut work = Work { job, msg, cwd };
        if let Some(tx) = &c.features {
            // 그 스레드가 사고로 죽었으면 새로 띄운다.
            match tx.send(work) {
                Ok(()) => return,
                Err(e) => work = e.0,
            }
        }
        match feat::worker(id, core.clone()) {
            Ok(tx) => {
                let _ = tx.send(work);
                c.features = Some(tx);
            }
            Err(e) => core.error_log().failure("feature", "", &e),
        }
    }

    fn on_feature(&mut self, id: ClientId, effects: Vec<ncd::Effect>, replies: Vec<Value>) {
        for e in effects {
            match e {
                ncd::Effect::Type(text) => match self.active_of(id) {
                    Some(p) => self.hub.write_pane(p, text.as_bytes()),
                    None => self.handle.log("feature", &format!("넣지 못한 글: {}", ncd::visible(&text))),
                },
                ncd::Effect::SplitAt(path) => {
                    let Some(s) = self.session_of(id) else { continue };
                    let size = self.size_of(s);
                    let Some((cols, rows)) = self.tree.split_spawn_size(s, Orient::Lr, size) else {
                        continue;
                    };
                    let req = SpawnReq { cols, rows, cwd: Some(path), cmd: None, keep_shell: false };
                    match self.hub.spawn_pane(req) {
                        Ok(p) => {
                            self.tree.split(s, Orient::Lr, Leaf::shell(p, cols, rows));
                        }
                        Err(e) => self.handle.error_log().failure("feature", "split", &e),
                    }
                    self.broadcast(s);
                }
            }
        }
        for r in replies {
            self.hub.send_now(id, &r);
        }
    }

    pub(super) fn active_of(&self, id: ClientId) -> Option<PaneId> {
        Some(self.tree.session(self.session_of(id)?)?.active_window()?.active_pane())
    }

    // ── 입력 ─────────────────────────────────────────────────────────────

    fn on_typed(&mut self, id: ClientId, t: Typed) {
        let now = self.handle.now();
        self.touch(id, now);
        if let Some(c) = self.hub.conn(id) {
            c.last_seen = now;
        }
        if !t.mouse {
            self.typed_by(t.pane, id);
            self.reset_view(t.pane, now);
            self.note_fast_keys(t.pane, &t.keys);
        }
        if t.reaped {
            self.modes_changed(&[t.pane]);
        }
        self.remirror(id);
        self.cell_px_of(id);
    }

    /// 빠른 길로 이미 쓴 키를 느린 길(`type_in`)과 같이 적는다(pytmux-1066). 정본은 모든 패널의
    /// 입력에서 프롬프트를 모은다(`server_input` → `_track_prompt`) — 종전엔 빠른 길로 간 키
    /// (= Claude 가 아닌 패널의 키 거의 전부)를 코어가 못 봐서 `panes_claude[].prompt` 가 비었다.
    /// 그 패널은 Claude 가 키를 쥐지 않은 패널이라 직접 편집·프롬프트 기록(`hist`)은 할 일이 없다.
    fn note_fast_keys(&mut self, pane: PaneId, keys: &[u8]) {
        if keys.is_empty() || !self.hub.panes.contains_key(&pane) {
            return;
        }
        let c = self.hub.claude.panes.entry(pane).or_default();
        let was = c.t.s.last_prompt.clone();
        c.t.typed(keys);
        c.bang.input(keys);
        let changed = c.t.s.last_prompt != was;
        if let Some(k) = self.hub.keys.get(&pane) {
            self.hub.exact.user_input(k, keys);
        }
        // Enter 로 확정된 줄은 status 로 알린다 — 정본은 그 Enter 뒤의 전경 · 이름 변화가 status 를
        // 실어 보냈지만, 빠른 길에는 그 계기가 없다(바뀐 Enter 에만 · 부분 status).
        if changed && let Some((s, _)) = self.tree.locate(pane) {
            self.status_all(s, false);
        }
    }

    /// 그 클라가 보낸 `input` 한 건.
    pub(super) fn input(&mut self, id: ClientId, msg: &Map<String, Value>, now: f64) {
        self.touch(id, now);
        self.on_input(id, msg, now);
        self.remirror(id);
        self.cell_px_of(id);
    }

    /// 조작한 클라가 바뀌면 셀 크기의 기준도 바뀐다.
    fn cell_px_of(&mut self, id: ClientId) {
        let told = self.hub.conn(id).is_some_and(|c| c.cell_px.is_some());
        if let Some(s) = self.session_of(id).filter(|_| told) {
            self.apply_cell_px(s);
        }
    }

    /// 그 패널에 마지막으로 키를 친 클라.
    pub(super) fn typed_by(&mut self, pane: PaneId, id: ClientId) {
        if let Some(p) = self.hub.panes.get_mut(&pane) {
            p.input_by = Some(id);
        }
    }

    /// 키를 친 패널은 바닥을 본다.
    pub(super) fn reset_view(&mut self, pane: PaneId, now: f64) {
        self.hub.reset_view(pane);
        self.cadence.poke(now);
    }

    pub(super) fn on_input(&mut self, id: ClientId, msg: &Map<String, Value>, now: f64) {
        let Some(s) = self.session_of(id).and_then(|s| self.tree.session(s)) else { return };
        let Some(win) = s.active_window() else { return };
        let Some(data) = lane::decode(msg.get("data")) else { return };
        let pid = msg.get("pane").and_then(Value::as_i64);
        if let Some(flags) = msg.get("kbd_release") {
            let flags = flags.as_i64().filter(|f| f & KBD_EVENT_TYPES != 0);
            if let (Some(pid), Some(flags)) = (pid, flags) {
                let popup = s.popup.as_ref().map(|p| p.pane);
                let tab = s.tabs().iter().find(|t| t.window.contains(pid));
                let targets = match tab {
                    _ if popup == Some(pid) => vec![pid],
                    Some(t) if t.window.sync => t.window.panes(),
                    Some(_) => vec![pid],
                    None => return,
                };
                self.key_release(pid, &targets, flags, &data);
            }
            return;
        }
        let mouse = msg.get("mouse").is_some_and(truthy);
        if let Some(popup) = s.popup.as_ref().map(|p| p.pane).filter(|p| pid == Some(*p)) {
            let Some(p) = self.hub.panes.get(&popup) else { return };
            if !mouse {
                p.io.type_keys(&data, now);
            } else if p.io.pass_mouse(&data) {
                self.modes_changed(&[popup]);
            }
            return;
        }
        let target = pid.filter(|p| win.contains(*p)).unwrap_or_else(|| win.active_pane());
        let targets = if win.sync && !mouse { win.panes() } else { vec![target] };
        if self.hub.panes.get(&target).is_none_or(|p| p.content) {
            return;
        }
        if !mouse {
            return self.type_in(id, msg, target, &targets, data, now);
        }
        if self.hub.panes.get(&target).is_some_and(|p| p.io.pass_mouse(&data)) {
            self.modes_changed(&[target]);
        }
    }

    /// 키를 뗐다는 신호는 그 앱이 같은 방식을 켜 둔 동안만 전한다.
    fn key_release(&self, pid: PaneId, targets: &[PaneId], flags: i64, data: &[u8]) {
        let mask = KBD_EVENT_TYPES | KBD_ALL_KEYS;
        let on = |p: PaneId| {
            let p = self.hub.panes.get(&p)?;
            let now = i64::from(p.io.screen().pane.kbd_flags());
            (now & mask == flags & mask).then_some(p)
        };
        if on(pid).is_some() {
            targets.iter().filter_map(|t| on(*t)).for_each(|p| p.io.write(data));
        }
    }

    fn on_scroll(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let Some(win) = self.session_of(id).and_then(|s| self.tree.session(s)?.active_window()) else {
            return;
        };
        let pid = msg.get("pane").and_then(Value::as_i64).filter(|p| win.contains(*p));
        let pane = pid.unwrap_or_else(|| win.active_pane());
        if self.fold_scroll(id, pane, msg) {
            return;
        }
        let Some(p) = self.hub.panes.get(&pane) else { return };
        let on = |k: &str| msg.get(k).is_some_and(truthy);
        let mut s = p.io.screen();
        if on("bottom") {
            s.pane.scroll_to_live();
        } else if on("top") {
            s.pane.scroll_to_top();
        } else if let Some(d) = msg.get("delta").map_or(Some(0), int) {
            s.pane.scroll_by(d);
        }
    }

    /// 그 클라의 «마지막 조작» 을 지금으로.
    fn touch(&mut self, id: ClientId, now: f64) {
        if let Some(c) = self.client(id) {
            c.view.last_active = now;
        }
    }

    /// 공유 격자의 주인이 바뀌었으면 그 세션 전부에 새 크기로 다시 보낸다.
    pub(super) fn remirror(&mut self, id: ClientId) {
        let Some(s) = self.session_of(id) else { return };
        let size = self.size_of(s);
        if self.tree.session(s).is_some_and(|x| x.applied_size != Some(size)) {
            self.full_all(s);
        }
    }

    // ── 패널 ─────────────────────────────────────────────────────────────

    fn on_wake(&mut self) {
        self.handle.shared.woken.store(false, Ordering::Release);
        let now = self.handle.now();
        let mut modes = Vec::new();
        let (mut fresh, mut echo, mut armed) = (false, false, false);
        for (id, p) in &mut self.hub.panes {
            if p.io.take_fresh() {
                fresh = true;
                p.activity = true;
                self.hub.claude.fed(*id, now);
                echo |= now - p.io.input_at() <= ECHO_WINDOW;
            }
            if p.io.take_modes_changed() {
                modes.push(*id);
            }
            if p.io.take_focus_armed() {
                // 방금 켠 앱은 지금 상태를 모른다. 값이 그대로여도 한 번 알린다.
                p.focus_sent = None;
                armed = true;
            }
        }
        if self.clients.is_empty() {
            return;
        }
        if echo {
            self.cadence.kick(now);
        } else if fresh {
            self.cadence.poke(now);
        }
        self.modes_changed(&modes);
        if armed {
            self.sync_focus();
        }
    }

    /// 그 패널들의 모드(마우스 · 키보드)가 바뀌었다. 보는 클라에 배치를 다시 보낸다 — 세션마다 한 번.
    fn modes_changed(&mut self, panes: &[PaneId]) {
        let mut told: Vec<SessionId> = Vec::new();
        for p in panes {
            if let Some((s, _)) = self.tree.locate(*p)
                && !told.contains(&s)
            {
                told.push(s);
                self.broadcast(s);
            }
        }
    }

    /// 죽은 앱이 남긴 마우스 추적과 키보드 프로토콜을 걷는다(정본 `_sweep_stale_mouse`·
    /// `_sweep_stale_kbd`). 마우스 보고를 기다리지 않고 걷어야 그 패널의 휠 스크롤백이 곧 돌아오고,
    /// 셸 프롬프트의 Ctrl+C 가 `CSI 99;5 u` 로 가지 않는다. 팝업의 패널도 본다.
    fn sweep_stale_modes(&mut self) {
        let live = self.hub.panes.iter().filter(|(_, p)| !p.content && p.io.modes_on());
        // 둘 다 본다(`|`) — 하나를 걷었다고 다른 하나를 다음 주기로 미루지 않는다.
        let reaped: Vec<PaneId> = live
            .filter(|(_, p)| p.io.reap_stale_mouse() | p.io.reap_stale_kbd())
            .map(|(id, _)| *id)
            .collect();
        self.modes_changed(&reaped);
    }

    fn on_pane_ended(&mut self, pane: PaneId, epoch: u64, error: Option<String>) {
        // 이미 닫았거나 새 셸로 바뀐 패널의 늦은 소식이다.
        if self.hub.panes.get(&pane).is_none_or(|p| p.io.epoch != epoch) {
            return;
        }
        if let Some(e) = error {
            self.handle.error_log().failure("spawn_pane", &format!("pane {pane}"), &e);
        }
        self.hub.restore_eof(pane);
        self.hub.forget(pane);
        let popup = self.session_ids().into_iter().find(|s| {
            let s = self.tree.session(*s);
            s.is_some_and(|s| s.popup.as_ref().is_some_and(|p| p.pane == pane))
        });
        if let Some(s) = popup {
            if let Some(x) = self.tree.session_mut(s) {
                x.popup = None;
            }
            return self.broadcast(s);
        }
        let Some(r) = self.tree.remove_pane(pane) else { return };
        for p in r.panes {
            self.hub.forget(p);
        }
        let mut show = Some(r.session);
        if let Some(d) = r.dropped {
            for c in self.clients.iter_mut().filter(|c| c.session == Some(d.session)) {
                c.session = d.fallback;
            }
            self.rects.remove(&d.session);
            show = d.fallback;
        }
        self.count();
        if self.tree.is_empty() && self.options.exit_empty && !self.hub.restore_shells_failed() {
            self.hub.stop(Stop::Empty);
            self.say_bye();
        } else if let Some(s) = show {
            self.broadcast(s);
        }
    }

    /// 전경 명령은 프로세스 표를 훑어야 알아서 딴 스레드가 잰다.
    fn measure_foreground(&mut self) {
        if self.fg_busy {
            return;
        }
        let live = self.hub.panes.iter().filter(|(_, p)| !p.content);
        let ios: Vec<_> = live.map(|(id, p)| (*id, p.io.clone())).collect();
        let core = self.handle.clone();
        let run = move || {
            #[cfg(windows)]
            let table = pty::proc::ProcessTable::snapshot();
            let rows = ios.into_iter().map(|(id, io)| {
                #[cfg(windows)]
                let name = io.pid().and_then(|p| table.as_ref()?.deepest_name(p));
                #[cfg(not(windows))]
                let name = io.foreground();
                let line = io.pid().and_then(pty::proc::foreground_line);
                let claude = [&name, &line].into_iter().flatten().any(|s| s.to_lowercase().contains("claude"));
                (id, io.epoch, name, claude)
            });
            core.send(Event::Foreground(rows.collect()));
        };
        self.fg_busy = std::thread::Builder::new().name("foreground".into()).spawn(run).is_ok();
    }

    fn on_foreground(&mut self, rows: Vec<(PaneId, u64, Option<String>, bool)>) {
        self.fg_busy = false;
        let mut changed: Vec<SessionId> = Vec::new();
        for (pane, epoch, name, claude) in rows {
            let Some(p) = self.hub.panes.get_mut(&pane).filter(|p| p.io.epoch == epoch) else { continue };
            let new = p.fg != name || !p.fg_known;
            (p.fg, p.fg_known, p.fg_claude) = (name.clone(), true, claude);
            let Some((s, Some(wid))) = self.tree.locate(pane) else { continue };
            let Some(sess) = self.tree.session_mut(s) else { continue };
            // 패널이 여럿인 탭은 하위 목록에 명령 이름을 싣는다.
            let listed = sess.tab_by_wid(wid).is_some_and(|t| t.window.pane_count() > 1);
            let renamed = name.is_some_and(|n| sess.apply_auto_name(wid, pane, &n));
            if (renamed || (new && listed)) && !changed.contains(&s) {
                changed.push(s);
            }
        }
        for s in changed {
            self.status_all(s, false);
        }
    }

    // ── 살피기 ───────────────────────────────────────────────────────────

    /// ping 을 보내던 클라가 조용해졌으면 끊는다. ping 을 안 보내는 클라는 안 건드린다.
    fn sweep(&mut self, now: f64) {
        for c in &self.hub.conns {
            let quiet = now - c.last_seen;
            if c.ever_pinged && quiet > IDLE_LIMIT && c.writer.is_open() {
                self.handle.log("idle client", &format!("idle client evicted (no msg in {quiet:.0}s)"));
                c.writer.close();
            }
        }
    }

    fn set_ambig(&mut self, wide: bool) {
        if std::mem::replace(&mut self.hub.ambig_wide, wide) != wide {
            for p in self.hub.panes.values() {
                p.io.screen().pane.set_ambiguous_wide(wide);
            }
        }
    }

    /// 포커스를 묻는 앱에 `ESC[I`/`ESC[O` 를 쓴다. 바뀔 때만 쓰고, 안 켠 앱에는 안 쓴다 —
    /// 그 바이트가 화면에 글자로 박힌다. 포커스 = 포커스를 가진 클라가 그 패널을 활성으로 본다.
    pub(super) fn sync_focus(&mut self) {
        let focused: Vec<PaneId> = self
            .clients
            .iter()
            .filter(|c| self.hub.conns.iter().any(|x| x.id == c.id && x.has_focus))
            .filter(|c| !self.remotes.viewing(c.id))
            .filter_map(|c| Some(self.tree.session(c.session?)?.active_window()?.active_pane()))
            .collect();
        for (id, p) in &mut self.hub.panes {
            if p.content {
                continue;
            }
            if !p.io.screen().pane.focus_track() {
                p.focus_sent = None;
                continue;
            }
            let want = focused.contains(id);
            if p.focus_sent.replace(want) != Some(want) {
                p.io.write(if want { b"\x1b[I" } else { b"\x1b[O" });
            }
        }
    }

    // ── 찾기 ─────────────────────────────────────────────────────────────

    fn client(&mut self, id: ClientId) -> Option<&mut ClientState> {
        self.clients.iter_mut().find(|c| c.id == id)
    }

    /// 그 클라가 보는 세션. 이미 사라진 세션이면 없다.
    pub(super) fn session_of(&self, id: ClientId) -> Option<SessionId> {
        let s = self.clients.iter().find(|c| c.id == id)?.session?;
        self.tree.session(s).map(|_| s)
    }

    pub(super) fn session_ids(&self) -> Vec<SessionId> {
        self.tree.sessions().iter().map(|s| s.id()).collect()
    }

    pub(super) fn watchers(&self, s: SessionId) -> Vec<ClientId> {
        self.clients.iter().filter(|c| c.session == Some(s)).map(|c| c.id).collect()
    }

    pub(super) fn size_of(&self, s: SessionId) -> (i32, i32) {
        let views: Vec<ClientView> =
            self.clients.iter().filter(|c| c.session == Some(s)).map(|c| c.view).collect();
        session_size(&views, self.options.window_size)
    }

    fn count(&mut self) {
        let tabs = self.tree.sessions().iter().map(|s| s.tabs().len()).sum();
        self.hub.grid = (self.tree.sessions().len(), tabs);
    }

    /// 클라마다 키를 바로 받을 패널을 다시 정한다.
    pub(super) fn relane(&mut self) {
        self.hub.host.note_clients(self.clients.len());
        for c in &self.clients {
            let win = c.session.and_then(|s| self.tree.session(s)?.active_window());
            let win = win.filter(|_| !self.remotes.viewing(c.id));
            let pane = win.filter(|w| !w.sync).and_then(|w| self.hub.panes.get(&w.active_pane()));
            // Claude 로 가는 키는 코어가 세어야 한다(프롬프트 기록 · `exit!` · 직접 편집).
            let io = pane.filter(|p| !p.content && !self.hub.claude.owns_keys(p.io.id)).map(|p| &p.io);
            if let Some(x) = self.hub.conns.iter().find(|x| x.id == c.id) {
                x.lane.set_target(io);
            }
        }
    }

    /// 탭을 바꾼 클라에게: 새로 보이는 패널을 흔들고 전체를 보낸다.
    fn full_switched(&mut self, id: ClientId) {
        let Some((wid, panes)) = self
            .session_of(id)
            .and_then(|s| self.tree.session(s)?.active_tab())
            .map(|t| (t.wid(), t.window.panes()))
        else {
            return;
        };
        self.switch_seq += 1;
        let seq = self.switch_seq;
        let (mut nudged, mut idle) = (Vec::new(), Vec::new());
        for p in panes {
            let Some(slot) = self.hub.panes.get_mut(&p) else { continue };
            // 셸 프롬프트는 흔들어도 그릴 것이 없어 증거가 영영 안 온다.
            let shell = slot.fg_known && slot.fg.as_deref().is_some_and(pty::shell::is_shell_name);
            if slot.content || (shell && !slot.io.screen().pane.alt_active()) {
                idle.push(p);
                continue;
            }
            slot.switch = Some(Switch { id: seq, client: id, armed: None });
            nudged.push(p);
            self.hub.nudge(p, SWITCH_NUDGE_GAP, Some(seq));
        }
        let note = json!({"id": seq, "wid": wid, "nudged": nudged, "idle": idle});
        self.full(id, Some(note));
    }
}

/// kitty 키보드 플래그: 누름·반복·뗌을 가른다 / 모든 키를 escape 로 보낸다.
const KBD_EVENT_TYPES: i64 = 0b10;
const KBD_ALL_KEYS: i64 = 0b1000;

/// 화면을 보내는 동안 OS 타이머를 1ms 로 올린다. 기본(15.6ms)이면 30Hz 틱이 20Hz 대로 떨어진다.
#[derive(Default)]
pub struct HiRes(bool);

impl HiRes {
    pub fn set(&mut self, on: bool) {
        if std::mem::replace(&mut self.0, on) == on {
            return;
        }
        #[cfg(windows)]
        {
            #[link(name = "winmm")]
            unsafe extern "system" {
                fn timeBeginPeriod(ms: u32) -> u32;
                fn timeEndPeriod(ms: u32) -> u32;
            }
            // SAFETY: 인자는 값 하나뿐이고, 올린 만큼만 내린다(위의 대입이 짝을 지킨다).
            unsafe {
                if on { timeBeginPeriod(1) } else { timeEndPeriod(1) };
            }
        }
    }
}
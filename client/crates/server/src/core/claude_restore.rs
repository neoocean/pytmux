//! 재부팅 뒤 Claude 세션 되살리기의 배선(정본 `sessionrestore.SessionRestore`). 규칙은
//! `features::claude::sessionrestore` 다.
//!
//! 프로세스와 파일을 보는 일은 `claude-restore` 스레드 하나가 차례대로 한다. 그래서 쓰기와 지우기의
//! 차례가 곧 코어가 청한 차례다. 되살린 셸에 명령을 치는 일은 오래 기다리므로 제 스레드가 한다.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, SyncSender, channel, sync_channel};
use std::time::{Duration, Instant};

use super::claude_work::projects;
use super::hub::Hub;
use super::state::{Core, CoreHandle, Event};
use crate::cmd::{CloseScope, Host, SpawnReq, Stop};
use crate::features::claude::resume;
use crate::features::claude::sessionrestore::{
    self as rules, Book, Claude, EXIT_INPUT_WINDOW, INTERVAL, Ledger, Node, Os, PREPARE_LIMIT, SavedTab,
    Scanner, Seen, SessionRec, system_ending,
};
use crate::ipc::StateEnv;
use crate::pipeline::PaneIo;
use crate::pipeline::pane::Shell;
use crate::tree::{Leaf, PaneId, SessionId, Window, export_layout_node};

/// 새 셸이 뜨기를 · 앞 프로세스가 끝나기를 · 새 Claude 가 뜨기를 기다리는 상한.
const SHELL_WAIT: Duration = Duration::from_secs(60);
const OLD_WAIT: Duration = Duration::from_secs(20);
const LAUNCH_WAIT: Duration = Duration::from_secs(8);
/// 내려갈 때 하던 쓰기를 기다리는 상한.
const FLUSH_WAIT: Duration = Duration::from_secs(3);
const SIZE: (i32, i32) = (80, 24);

type Flag = Arc<AtomicBool>;

enum Job {
    Scan { pids: HashMap<String, u32>, retained: bool, stop: Flag },
    Write { data: Vec<SessionRec>, forget: bool, forgets: u64, stop: Flag },
    Clear,
    /// 앞의 일이 다 끝났으면 답한다.
    Flush(SyncSender<()>),
}

/// 스레드가 돌려주는 것. `stop` 이 지금 것과 다르면 그 사이 설정이 꺼졌다 켜진 것이다.
pub enum Report {
    Seen { pids: HashMap<String, u32>, seen: Seen, stop: Flag },
    /// 조회가 실패했다. 다음 때에 다시 한다.
    Missed,
    Wrote { data: Vec<SessionRec>, forgets: u64, ok: bool, stop: Flag },
    /// 되살린 셸에 사용자가 먼저 쳤다.
    Typed(String),
}

#[derive(Default)]
pub struct Restore {
    pub on: bool,
    book: Book,
    /// 서면 더 안 적는다.
    stop: Flag,
    why: Option<Stop>,
    worker: Option<Sender<Job>>,
    /// 되살리는 중인 패널. 그 패널을 잊으면 세운다.
    waits: HashMap<String, Flag>,
    next: Option<f64>,
    writing: bool,
}

impl Restore {
    fn enabled(&self) -> bool {
        self.on && self.worker.is_some() && !self.stop.load(Ordering::Acquire)
    }

    pub fn due(&self) -> Option<f64> {
        self.next.filter(|_| self.enabled())
    }

    fn send(&self, job: Job) -> bool {
        self.worker.as_ref().is_some_and(|w| w.send(job).is_ok())
    }

    /// 내려간다. 셸이 다 끝나 내려가던 중에 온 «남겨 두고 꺼져라» 는 앞의 판정을 뒤집는다. 사람이
    /// 끄라고 한 것은 안 뒤집힌다.
    pub fn halt(&mut self, why: Stop) {
        if matches!(self.why, None | Some(Stop::Empty)) {
            self.why = Some(why);
        }
        self.stop.store(true, Ordering::Release);
    }

    /// 잊은 패널에는 명령을 안 친다.
    fn drop_waits(&mut self) {
        let book = &self.book;
        self.waits.retain(|k, gone| {
            let keep = book.is_tracked(k) && !book.is_lost(k);
            gone.store(!keep, Ordering::Release);
            keep
        });
    }

    fn publish(&mut self) {
        // 쓰는 중이면 끝났을 때 다시 부른다.
        if !self.enabled() || self.writing || system_ending() {
            return;
        }
        let data = self.book.record();
        if self.book.failed && data.is_empty() {
            return;
        }
        let forgets = self.book.forgets;
        let forget = forgets != self.book.forgets_saved;
        if forget || self.book.saved.as_ref() != Some(&data) {
            self.writing = self.send(Job::Write { data, forget, forgets, stop: self.stop.clone() });
        }
    }
}

fn worker(core: CoreHandle, ledger: Ledger, rx: &Receiver<Job>) {
    let mut scanner = Scanner::default();
    let failed = |what: &str, e: &dyn std::fmt::Display| core.log(what, &e.to_string());
    for job in rx {
        let said = match job {
            Job::Scan { pids, retained, stop } => {
                let dir = config();
                let seen = dir.ok_or("설정 폴더를 모른다").and_then(|d| scanner.scan(&Os, &d, &pids, retained));
                match seen {
                    Ok(seen) => Report::Seen { pids, seen, stop },
                    Err(e) => {
                        failed("claude_restore_record", &e);
                        Report::Missed
                    }
                }
            }
            Job::Write { data, forget, forgets, stop } => {
                let ok = ledger.write(&data, forget, &stop).unwrap_or_else(|e| {
                    failed("claude_restore_record", &e);
                    false
                });
                Report::Wrote { data, forgets, ok, stop }
            }
            Job::Clear => {
                if let Err(e) = ledger.clear() {
                    failed("claude_restore_clear", &e);
                }
                continue;
            }
            Job::Flush(done) => {
                let _ = done.try_send(());
                continue;
            }
        };
        core.send(Event::Restore(said));
    }
}

/// Claude 의 설정 폴더(`sessions/`·`projects/` 가 그 아래다).
fn config() -> Option<PathBuf> {
    Some(projects()?.parent()?.to_owned())
}

/// 되살린 셸 하나.
struct Wake {
    io: Arc<PaneIo>,
    key: String,
    claude: Claude,
    gone: Flag,
}

/// 셸이 준비되면 리줌 명령을 친다. 보이는 탭부터 하나씩 한다.
fn inject(core: &CoreHandle, list: Vec<Wake>, stop: &Flag) {
    let Some(dir) = config() else { return };
    for w in list {
        let sid = &w.claude.id;
        let pending = || {
            !stop.load(Ordering::Acquire) && !w.gone.load(Ordering::Acquire) && w.io.alive()
        };
        let untouched = || pending() && w.io.input_at() < 0.0;
        // 그 세션이 도는지가 `want` 가 될 때까지.
        let until = |want: bool, limit: Duration, going: &dyn Fn() -> bool| {
            let end = Instant::now() + limit;
            while going() && Instant::now() < end {
                if rules::live(&Os, &dir, Some(sid), None).0.is_empty() != want {
                    return true;
                }
                std::thread::sleep(Duration::from_millis(250).min(end.saturating_duration_since(Instant::now())));
            }
            false
        };
        let end = Instant::now() + SHELL_WAIT;
        while untouched() && w.io.pid().is_none() && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(100));
        }
        if let Some(cmd) = resume::command_with(sid, &w.claude.args).filter(|_| untouched() && w.io.pid().is_some()) {
            // 셸을 기다리는 사이 같은 세션이 다시 열렸을 수 있다. 둘이 한 기록에 쓰면 안 된다.
            let free = until(false, OLD_WAIT, &untouched);
            if untouched() && free {
                w.io.write(cmd.as_bytes());
                until(true, LAUNCH_WAIT, &pending);
                continue;
            }
            if untouched() {
                core.log("claude_restore_busy", sid);
            }
        }
        if pending() && w.io.input_at() >= 0.0 {
            core.log("claude_restore_user_input", sid);
            core.send(Event::Restore(Report::Typed(w.key)));
        }
    }
}

impl Hub {
    /// 사용자가 닫는다. 키를 지우기 전에 부른다.
    pub(super) fn restore_forget(&mut self, panes: &[PaneId], tab: Option<i64>, session: Option<&str>) {
        if !self.restore.enabled() {
            return;
        }
        let keys = panes.iter().filter_map(|p| self.keys.get(p).cloned()).collect();
        let all = self.keys.values().cloned().collect();
        if self.restore.book.forget(keys, tab, session, &all) {
            self.restore.drop_waits();
            self.restore.publish();
        }
    }

    /// 셸이 끝났다. 방금 친 입력으로 끝났으면 사용자가 닫은 것이고, 아니면 유예에 맡긴다.
    pub(super) fn restore_eof(&mut self, pane: PaneId) {
        let (Some(key), Some(p)) = (self.keys.get(&pane), self.panes.get(&pane)) else { return };
        let (book, typed) = (&self.restore.book, p.io.input_at());
        let ours = book.is_tracked(key) && !book.is_lost(key);
        if ours && typed >= 0.0 && self.core.now() - typed <= EXIT_INPUT_WINDOW && !system_ending() {
            self.restore_forget(&[pane], None, None);
        }
    }

    pub(super) fn restore_host_lost(&mut self) {
        let hosted = self.panes.iter().filter(|(_, p)| matches!(p.io.shell(), Some(Shell::Host(_))));
        let keys = hosted.filter_map(|(id, _)| self.keys.get(id).cloned()).collect();
        self.restore.book.host_lost(keys);
        self.restore.drop_waits();
    }

    /// 되살린 셸이 하나도 못 떴으면 내려가지 않는다. 다음에 붙는 클라가 새 세션을 연다.
    pub(super) fn restore_shells_failed(&mut self) -> bool {
        let now = self.core.now();
        let failed = self.restore.enabled() && self.restore.book.emptied(now);
        if failed {
            self.core.log("claude_restore_shells_failed", "되살린 셸이 하나도 못 떴다");
        }
        failed
    }

    pub(super) fn restore_switched(&mut self, on: bool) {
        let r = &mut self.restore;
        let was = std::mem::replace(&mut r.on, on);
        if on {
            let stopped = r.stop.load(Ordering::Acquire);
            // 꺼진 채 뜬 서버는 멈춘 적도 때를 잡은 적도 없다. 그때도 켜면 적기 시작한다(정본은 적는
            // 루프가 늘 돌고 설정만 본다).
            if r.why.is_none() && (stopped || !was) {
                if stopped {
                    (r.stop, r.book.failed) = (Flag::default(), false);
                }
                r.next = Some(self.core.now());
            }
            return;
        }
        r.stop.store(true, Ordering::Release);
        r.book.reset();
        r.drop_waits();
        r.send(Job::Clear);
    }

    fn ledger(&self) -> Ledger {
        let mut base = self.paths.durable_base(&StateEnv::from_process_env()).into_os_string();
        base.push(".claude-sessions.json");
        Ledger::new(base.into())
    }

    /// 코어가 끝난다. 사용자가 끈 서버의 세션은 다음에 안 되살린다.
    pub(super) fn restore_finish(&mut self) {
        let keep = self.leaving.started() || system_ending();
        let r = &mut self.restore;
        // 닫은 패널은 이미 잊었다. 남아 있으면 까닭 모를 끝(재부팅)이라 지킨다.
        let clear = !keep
            && match r.why {
                Some(Stop::Kill) => true,
                Some(Stop::Empty) => !r.book.has_tracked(),
                _ => false,
            };
        r.halt(Stop::Preserve);
        if !clear {
            return;
        }
        let (done, rx) = sync_channel(1);
        if r.send(Job::Flush(done)) {
            let _ = rx.recv_timeout(FLUSH_WAIT);
        }
        if let Err(e) = self.ledger().clear() {
            self.core.log("claude_restore_clear", &e.to_string());
        }
    }
}

/// 새 탭 하나: 이름과 창과 표시.
struct Staged {
    name: String,
    auto_rename: bool,
    pinned: bool,
    window: Window,
}

impl Core {
    /// 세션을 되살리고 장부를 적기 시작한다. `resumed` 는 셸을 살린 재시작이다.
    pub(super) fn restore_start(&mut self, resumed: bool) {
        let ledger = self.hub.ledger();
        let (tx, rx) = channel();
        let core = self.hub.core.clone();
        let made = std::thread::Builder::new()
            .name("claude-restore".into())
            .spawn(move || worker(core, ledger, &rx));
        if let Err(e) = made {
            return self.hub.core.log("claude_restore", &e.to_string());
        }
        self.hub.restore.worker = Some(tx);
        if !self.hub.restore.on {
            self.hub.restore.send(Job::Clear);
            return;
        }
        self.hub.restore.next = Some(self.hub.core.now());
        let ledger = self.hub.ledger();
        let (tx, rx) = sync_channel(1);
        let read = move || {
            let data = ledger.read().unwrap_or_default();
            let dir = config().filter(|_| !resumed && !data.is_empty());
            let _ = tx.try_send(match dir {
                Some(d) => rules::prepare(data, &d),
                None => (data, Vec::new()),
            });
        };
        let got = std::thread::Builder::new().name("claude-restore-read".into()).spawn(read);
        let got = got.map_err(|e| e.to_string());
        let got = got.and_then(|_| rx.recv_timeout(PREPARE_LIMIT).map_err(|e| e.to_string()));
        let r = got.and_then(|(data, skipped)| {
            for sid in skipped {
                self.hub.core.log("claude_restore_skipped", &sid);
            }
            if resumed {
                let tabs = self.restore_capture();
                self.hub.restore.book.adopt(&data, tabs);
                return Ok(());
            }
            self.restore_tabs(data)
        });
        if let Err(e) = r {
            self.hub.restore.book.failed = true;
            self.hub.core.log("claude_restore", &e);
        }
    }

    fn restore_capture(&self) -> Vec<SavedTab> {
        let mut out = Vec::new();
        for s in self.tree.sessions() {
            for (index, t) in s.tabs().iter().enumerate() {
                let shape = export_layout_node(&t.window, &mut |p| p.to_string());
                let root = Node::live(&shape, &mut |id| {
                    let id: PaneId = id.parse().unwrap_or(0);
                    let p = self.hub.panes.get(&id);
                    rules::Leaf {
                        key: self.hub.keys.get(&id).cloned(),
                        title: p.map_or_else(String::new, |p| p.title.clone()),
                        pid: p.and_then(|p| p.io.pid()),
                        hosted: p.is_some_and(|p| matches!(p.io.shell(), Some(Shell::Host(_)))),
                        ..rules::Leaf::default()
                    }
                });
                if root.is_some() {
                    out.push(SavedTab {
                        wid: t.wid(),
                        session: s.name().into(),
                        index,
                        active: index == s.active_index(),
                        name: t.name.clone(),
                        auto_rename: t.window.auto_rename,
                        pinned: t.pinned(),
                        root,
                    });
                }
            }
        }
        out
    }

    /// 장부의 탭들을 새 셸로 세운다. 하나라도 못 세우면 전부 거둔다.
    fn restore_tabs(&mut self, data: Vec<SessionRec>) -> Result<(), String> {
        let mut panes: Vec<(PaneId, rules::Leaf, bool)> = Vec::new();
        let mut staged: Vec<(String, usize, Vec<Staged>)> = Vec::new();
        let mut failed = false;
        for s in &data {
            let mut tabs = Vec::new();
            for (i, t) in s.tabs.iter().enumerate() {
                let hub = &mut self.hub;
                let mut leaves = t.root.leaves().into_iter();
                let built = self.tree.build_window(&t.root.to_json(), &mut |_| {
                    let l = leaves.next().ok_or(())?;
                    let cwd = l.start.clone().or_else(|| l.cwd.clone());
                    let req = SpawnReq { cols: SIZE.0, rows: SIZE.1, cwd, cmd: None, keep_shell: false };
                    let pane = hub.spawn_pane(req).map_err(|_| ())?;
                    hub.set_pane_title(pane, &l.title);
                    panes.push((pane, l.clone(), i == s.active));
                    Ok(Some(Leaf::shell(pane, SIZE.0, SIZE.1)))
                });
                let Ok(Some(window)) = built else {
                    failed = true;
                    break;
                };
                tabs.push(Staged { name: t.name.clone(), auto_rename: t.auto_rename, pinned: t.pinned, window });
            }
            staged.push((s.name.clone(), s.active, tabs));
        }
        if failed {
            let all: Vec<PaneId> = panes.iter().map(|p| p.0).collect();
            self.hub.close_panes(&all, CloseScope::Discarded);
            return Err("셸을 못 띄웠다".into());
        }
        for (name, active, tabs) in staged {
            self.restore_session(&name, active, tabs);
        }
        self.restore_wake(panes);
        Ok(())
    }

    /// 같은 이름의 세션이 있으면(저장된 배치) 그 뒤에 붙인다.
    fn restore_session(&mut self, name: &str, active: usize, tabs: Vec<Staged>) {
        let mut session: Option<SessionId> = self.tree.by_name(name);
        let mut wids = Vec::new();
        for t in tabs {
            let wid = match session {
                Some(s) => self.tree.append_window(s, &t.name, t.window),
                None => {
                    // 첫 창의 셸로 세션을 세우고 그 자리를 창으로 바꾼다.
                    let first = Leaf::shell(t.window.active_pane(), SIZE.0, SIZE.1);
                    let s = self.tree.new_session(Some(name), first);
                    session = Some(s);
                    self.tree.replace_window(s, t.window);
                    self.tree.session(s).and_then(|s| Some(s.active_tab()?.wid()))
                }
            };
            let sess = session.and_then(|s| self.tree.session_mut(s));
            let at = sess.as_ref().and_then(|s| s.index_of_wid(wid?));
            if let (Some(sess), Some(i)) = (sess, at) {
                let tab = &mut sess.tabs_mut()[i];
                tab.name = t.name;
                tab.window.auto_rename = t.auto_rename;
                sess.set_pinned(i as i64, t.pinned);
            }
            wids.push(wid);
        }
        let sess = session.and_then(|s| self.tree.session_mut(s));
        if let (Some(sess), Some(Some(wid))) = (sess, wids.get(active)) {
            sess.select_wid_or(Some(*wid), 0);
        }
    }

    fn restore_wake(&mut self, panes: Vec<(PaneId, rules::Leaf, bool)>) {
        let (mut wakes, mut cwds) = (Vec::new(), HashMap::new());
        let hub = &mut self.hub;
        for (pane, l, active) in panes {
            let (Some(key), Some(p)) = (hub.keys.get(&pane), hub.panes.get(&pane)) else { continue };
            cwds.insert(key.clone(), l.cwd);
            if let Some(claude) = l.claude {
                let gone = Flag::default();
                hub.restore.waits.insert(key.clone(), gone.clone());
                wakes.push((!active, Wake { io: p.io.clone(), key: key.clone(), claude, gone }));
            }
        }
        if wakes.is_empty() {
            return;
        }
        wakes.sort_by_key(|w| w.0);
        let wakes: Vec<Wake> = wakes.into_iter().map(|w| w.1).collect();
        let claude = wakes.iter().map(|w| (w.key.clone(), w.claude.clone())).collect();
        let tabs = self.restore_capture();
        let hub = &mut self.hub;
        hub.restore.book.restored(tabs, claude, &cwds, hub.core.now());
        let (core, stop) = (hub.core.clone(), hub.restore.stop.clone());
        let run = move || inject(&core, wakes, &stop);
        if let Err(e) = std::thread::Builder::new().name("claude-restore-inject".into()).spawn(run) {
            hub.core.log("claude_restore_inject", &e.to_string());
        }
    }

    fn restore_pids(tabs: &[SavedTab]) -> HashMap<String, u32> {
        let leaves = tabs.iter().filter_map(|t| t.root.as_ref()).flat_map(Node::leaves);
        leaves.filter_map(|l| Some((l.key.clone()?, l.pid?))).collect()
    }

    pub(super) fn restore_timers(&mut self, now: f64) {
        if self.hub.restore.due().is_none_or(|t| t > now) {
            return;
        }
        // 다음 때는 답이 왔을 때 정한다.
        self.hub.restore.next = None;
        if system_ending() {
            self.hub.restore.next = Some(now + INTERVAL);
            return;
        }
        let pids = Self::restore_pids(&self.restore_capture());
        let r = &self.hub.restore;
        r.send(Job::Scan { pids, retained: r.book.has_tracked(), stop: r.stop.clone() });
    }

    pub(super) fn on_restore(&mut self, said: Report) {
        let now = self.hub.core.now();
        match said {
            Report::Missed => self.hub.restore.next = Some(now + INTERVAL),
            Report::Seen { pids, mut seen, stop } => {
                self.hub.restore.next = Some(now + INTERVAL);
                if !self.hub.restore.enabled() || !Arc::ptr_eq(&stop, &self.hub.restore.stop) {
                    return;
                }
                // 묻는 사이 닫히거나 새 셸로 바뀐 패널의 답은 버린다.
                let tabs = self.restore_capture();
                let live = Self::restore_pids(&tabs);
                let same = |k: &String| live.get(k).is_some_and(|p| pids.get(k) == Some(p));
                seen.claude.retain(|k, _| same(k));
                seen.cwd.retain(|k, _| same(k));
                let r = &mut self.hub.restore;
                r.book.reconcile(tabs, &seen, now);
                r.drop_waits();
                r.publish();
            }
            Report::Wrote { data, forgets, ok, stop } => {
                let r = &mut self.hub.restore;
                r.writing = false;
                if ok && r.enabled() && Arc::ptr_eq(&stop, &r.stop) {
                    (r.book.saved, r.book.forgets_saved, r.book.failed) = (Some(data), forgets, false);
                    r.publish();
                }
            }
            Report::Typed(key) => self.hub.restore.book.give_up(&key),
        }
    }
}
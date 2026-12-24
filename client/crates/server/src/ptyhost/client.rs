//! 서버 쪽 손잡이 — 정본 `ptyhostclient.py` 와 `serverio._reconnect_host`.
//!
//! [`HostLink`] 하나가 호스트 하나와의 연결을 맡고, 끊기면 스스로 다시 붙는다. [`HostPane`] 은
//! `pty::Pty` 와 같은 모양의 패널이다([`PaneIo`]).
//!
//! # 재시작 뒤 이어받기
//!
//! 1. [`HostLink::open`] 이 살아 있는 패널 목록을 준다.
//! 2. 아는 번호마다 [`HostLink::adopt`]. 서버가 없던 동안의 출력이 그 읽기 반쪽으로 먼저 나온다.
//! 3. [`HostLink::finish_adoption`] 이 안 데려간 것을 정리한다.
//!
//! # 의도한 차이
//!
//! - 데려가기 **전에** 도착한 출력과 종료를 모아 둔다. 정본은 콜백이 걸리기 전의 출력을 버려, 호스트가
//!   모아 준 것을 잃는다.
//! - 다시 붙었는데 **같은 호스트**면 살아 있는 패널을 그대로 잇는다. 정본은 이 경우 패널이 끊긴 채
//!   남는다.
//! - 읽는 쪽이 밀리면 이 모듈이 `pause`/`resume` 을 보낸다. 정본은 서버의 출력 루프가 한다.
//!
//! 잠금 차례는 늘 패널 → 연결이다.

use std::collections::{HashMap, HashSet, VecDeque};
use std::io::{self, Read};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant};

use pty::{ExitStatus, Nudge, Pixels};

use super::host::PENDING_MAX;
use super::link::Link;
use super::manager::{self, Connection};
use super::pane::PaneIo;
use super::paths::HostPaths;
use super::proto::{
    DATA_CHUNK, Frame, How, Listing, MAX_FRAME, PaneId, PaneInfo, SpawnSpec, ToHost, ToServer,
    broken, encode_data, exit_from_wire,
};
use crate::ipc::lock;

/// 이만큼 붙어 있었으면 안정적이었다.
pub const RECONNECT_STABLE: Duration = Duration::from_secs(5);
pub const RECONNECT_BASE: Duration = Duration::from_millis(250);
pub const RECONNECT_CAP: Duration = Duration::from_secs(4);
/// 연속으로 금방 끊긴 횟수가 이를 넘으면 두 서버가 한 호스트를 다투는 것이다.
pub const RECONNECT_MAX_BURST: u32 = 6;
const PING_INTERVAL: Duration = Duration::from_secs(10);
const IDLE_TIMEOUT: Duration = Duration::from_secs(30);
/// 답을 못 받은 tree 요청을 다시 보내는 동안. 더 오래되면 번호가 재사용됐을 수 있다.
const TREE_RESEND_TTL: Duration = Duration::from_secs(300);
const LIST_TIMEOUT: Duration = Duration::from_secs(3);
/// 안 읽은 출력이 위를 넘으면 호스트의 읽기를 멈추고, 아래로 내려오면 푼다.
const INBOX_HIGH: usize = 1024 * 1024;
const INBOX_LOW: usize = 256 * 1024;

/// 다음에 할 일.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reconnect {
    /// 이만큼 쉬고 붙는다. `storm` 이면 경쟁 중이라고 로그에 남긴다.
    After { delay: Duration, storm: bool },
    /// 클라 없는 중복 서버다. 내려가서 경쟁을 끝낸다. 호스트는 건드리지 않는다.
    StepDown,
}

/// 재연결 폭주 가드. 새 연결이 앞 연결을 밀어내므로, 두 서버가 쉬지 않고 다시 붙으면 아무도 출력을 못
/// 받는다.
#[derive(Debug, Default)]
pub struct ReconnectPolicy {
    burst: u32,
    last_connect: Option<Instant>,
}

impl ReconnectPolicy {
    pub fn connected(&mut self, now: Instant) {
        self.last_connect = Some(now);
    }

    /// 연결이 `now` 에 끊겼다.
    pub fn lost(&mut self, now: Instant, has_clients: bool) -> Reconnect {
        let stable = self
            .last_connect
            .is_none_or(|at| now.saturating_duration_since(at) >= RECONNECT_STABLE);
        self.burst = if stable { 0 } else { self.burst + 1 };
        let storm = self.burst > RECONNECT_MAX_BURST;
        if storm {
            if !has_clients {
                return Reconnect::StepDown;
            }
            self.burst = RECONNECT_MAX_BURST;
        }
        let delay = match self.burst {
            0 => Duration::ZERO,
            n => (RECONNECT_BASE * (1 << (n - 1))).min(RECONNECT_CAP),
        };
        Reconnect::After { delay, storm }
    }
}

/// 연결이 코어에 알리는 것. 전부 연결 스레드에서 부른다 — 오래 막지 않고, 여기서
/// [`HostLink::shutdown_host`]·[`HostLink::detach`]·[`HostLink::list`] 를 부르지 않는다.
pub trait HostEvents: Send + Sync {
    /// 붙어 있는 클라가 있나(폭주할 때 물러설지).
    fn has_clients(&self) -> bool {
        true
    }
    /// 끊겼다. 곧 다시 붙어 본다.
    fn lost(&self) {}
    /// 다시 붙었다. `dead` 는 그 사이 사라진 패널이다 — 그 읽기 반쪽은 이미 끝났다.
    fn reconnected(&self, _dead: &[PaneId]) {}
    /// 못 붙었다. 더 시도하지 않는다. 새 패널은 제 프로세스에 만든다.
    fn gave_up(&self, _why: &str) {}
    /// 다른 서버가 이 호스트를 쓴다. 클라가 없으니 이 서버가 내려갈 차례다.
    fn step_down(&self) {}
    /// [`PaneIo::kill_tree`] 의 결과. `None` = 이미 없었거나 확인할 수 없다.
    fn tree_closed(&self, _pane: PaneId, _ok: Option<bool>) {}
    /// [`PaneIo::resize_for_switch`] 가 적용됐다. `at` = 그 앞까지 이 패널이 받은 출력의 총 바이트 —
    /// 읽은 양이 여기 닿은 뒤의 출력이 새 크기로 그린 것이다.
    fn resize_ack(&self, _pane: PaneId, _switch: i64, _at: u64) {}
    fn log(&self, _tag: &str, _detail: &str) {}
}

#[derive(Default)]
struct PaneState {
    pid: Option<u32>,
    tree: bool,
    fwdq: bool,
    cols: u16,
    rows: u16,
    inbox: VecDeque<u8>,
    received: u64,
    /// 호스트에 멈추라고 했나.
    paused: bool,
    /// 더 올 출력이 없다.
    ended: bool,
    /// 호스트가 사라졌다.
    lost: bool,
    status: Option<ExitStatus>,
    error: Option<String>,
    reading: bool,
}

impl PaneState {
    fn of(info: &PaneInfo) -> Self {
        Self {
            pid: info.pid,
            tree: info.tree,
            fwdq: info.fwdq,
            cols: info.cols,
            rows: info.rows,
            ended: !info.alive,
            ..Self::default()
        }
    }

    fn describe(&mut self, info: &PaneInfo) {
        (self.pid, self.tree, self.fwdq) = (info.pid, info.tree, info.fwdq);
    }
}

struct Pane {
    id: PaneId,
    st: Mutex<PaneState>,
    changed: Condvar,
}

impl Pane {
    fn new(id: PaneId, st: PaneState) -> Arc<Self> {
        Arc::new(Self {
            id,
            st: Mutex::new(st),
            changed: Condvar::new(),
        })
    }

    fn update<T>(&self, f: impl FnOnce(&mut PaneState) -> T) -> T {
        let out = f(&mut lock(&self.st));
        self.changed.notify_all();
        out
    }
}

struct TreeAsk {
    since: Instant,
    /// tree 를 부탁했는데 `exit` 가 먼저 왔다. 셸은 스스로 끝났고 손자는 확인 못 했다.
    exited_first: bool,
}

#[derive(Default)]
struct LinkState {
    link: Option<Arc<Link>>,
    host_pid: Option<u32>,
    caps_tree: bool,
    panes: HashMap<PaneId, Arc<Pane>>,
    /// 아직 안 데려간 패널. 이어받기가 끝나면 `None`.
    strays: Option<HashMap<PaneId, Arc<Pane>>>,
    /// 끊긴 동안 닫은 패널. 다시 붙으면 닫아 달라고 한다.
    closed_offline: HashSet<PaneId>,
    tree_asks: HashMap<PaneId, TreeAsk>,
    listing: Option<Listing>,
    listings: u64,
    /// 다시 붙은 뒤 첫 목록에서 패널을 맞춰 본다(값 = 앞 호스트와 같은 것인가).
    reconcile: Option<bool>,
    /// 부러 끊었다. 다시 붙지 않는다.
    leaving: bool,
    /// 연결 스레드가 끝났다.
    done: bool,
}

struct Inner {
    paths: HostPaths,
    launch: Vec<String>,
    budget: Duration,
    events: Arc<dyn HostEvents>,
    st: Mutex<LinkState>,
    changed: Condvar,
}

/// 호스트 연결. 복제는 싸고 같은 연결을 가리킨다.
///
/// 놓는다고 끊기지 않는다 — 서버를 끝낼 때 [`Self::shutdown_host`](셸까지) 나
/// [`Self::detach`](재시작 — 셸은 남긴다) 가운데 하나를 부른다.
#[derive(Clone)]
pub struct HostLink {
    inner: Arc<Inner>,
}

impl HostLink {
    /// 호스트에 붙거나, 없으면 `launch`([`manager::launch_argv`])로 띄워 붙는다. 오류는 사유다.
    ///
    /// 목록의 `prev_owner_alive` 가 `Some(true)` 면 앞 서버가 아직 산다.
    pub fn open(
        paths: HostPaths,
        launch: Vec<String>,
        budget: Duration,
        events: Arc<dyn HostEvents>,
    ) -> Result<(Self, Listing), String> {
        let conn = manager::ensure_connected(&paths, &launch, budget)?;
        let me = Self {
            inner: Arc::new(Inner {
                paths,
                launch,
                budget,
                events,
                st: Mutex::new(LinkState {
                    strays: Some(HashMap::new()),
                    ..LinkState::default()
                }),
                changed: Condvar::new(),
            }),
        };
        let mut policy = ReconnectPolicy::default();
        let conn = me.inner.attach(conn, &mut policy)?;
        let inner = me.inner.clone();
        std::thread::Builder::new()
            .name("ptyhost-client".into())
            .spawn(move || inner.run(conn, policy))
            .map_err(|e| e.to_string())?;
        match me.list() {
            Ok(listing) => Ok((me, listing)),
            Err(e) => {
                me.detach();
                Err(format!("pty-host did not answer the pane list: {e}"))
            }
        }
    }

    pub fn connected(&self) -> bool {
        self.inner.st().link.is_some()
    }

    pub fn host_pid(&self) -> Option<u32> {
        self.inner.st().host_pid
    }

    /// 새 패널. 번호는 서버가 매기고, 목록에 있던 어느 번호보다도 커야 한다([`next_pane_id`]).
    ///
    /// 연결이 없으면 오류다 — 서버는 제 프로세스에 만든다. 못 띄운 것은 읽기 반쪽의 끝과
    /// [`HostPane::spawn_error`] 로 알려 온다.
    pub fn spawn(
        &self,
        pane: PaneId,
        spec: SpawnSpec,
        cols: u16,
        rows: u16,
    ) -> io::Result<HostPane> {
        let mut st = self.inner.st();
        let Some(link) = st.link.clone() else {
            return Err(io::ErrorKind::NotConnected.into());
        };
        if st.panes.contains_key(&pane) {
            return Err(io::ErrorKind::AlreadyExists.into());
        }
        let shared = Pane::new(
            pane,
            PaneState {
                cols,
                rows,
                ..PaneState::default()
            },
        );
        st.tree_asks.remove(&pane);
        st.panes.insert(pane, shared.clone());
        let ask = ToHost::Spawn {
            pane,
            cols,
            rows,
            spec: Ok(spec),
        };
        if !link.send(ask.encode()) {
            st.panes.remove(&pane);
            return Err(io::ErrorKind::NotConnected.into());
        }
        Ok(self.pane(shared))
    }

    /// 목록에 있던 패널을 데려온다. 없으면 `None`.
    pub fn adopt(&self, pane: PaneId) -> Option<HostPane> {
        let mut st = self.inner.st();
        if st.panes.contains_key(&pane) {
            return None;
        }
        let info = st
            .listing
            .as_ref()
            .and_then(|l| l.panes.iter().find(|p| p.pane == pane).cloned());
        let early = st.strays.as_mut().and_then(|s| s.remove(&pane));
        let shared = match (early, &info) {
            (Some(p), _) => p,
            (None, Some(info)) => Pane::new(pane, PaneState::of(info)),
            (None, None) => return None,
        };
        st.panes.insert(pane, shared.clone());
        // 앞 서버가 멈춰 둔 채 내려갔을 수 있다. 파이썬 호스트는 스스로 안 푼다.
        st.send(&ToHost::Resume { pane });
        drop(st);
        // 호스트가 모아 둔 출력은 목록보다 먼저 온다. 그 출력으로 생긴 패널은 아무것도 모르는 채이고, 읽기
        // 스레드는 목록을 내놓은 **뒤에** 그것을 채운다([`Inner::listed`]). 목록을 받자마자 데려가면 그
        // 사이에 걸려 pid 가 비어 있었다(pytmux-1058) — 여기서도 채운다. 패널 잠금은 연결 잠금을 놓고 쥔다.
        if let Some(info) = &info {
            shared.update(|s| {
                if s.pid.is_none() {
                    s.describe(info);
                }
            });
        }
        Some(self.pane(shared))
    }

    /// 이어받기를 끝낸다. 안 데려간 패널은 앞 서버가 죽은 것이 **확인될 때만** 닫고, 그 번호를 돌려준다.
    /// 아니면 살아 있는 다른 서버의 셸일 수 있다.
    pub fn finish_adoption(&self) -> Vec<PaneId> {
        let mut st = self.inner.st();
        st.strays = None;
        let Some(l) = &st.listing else {
            return Vec::new();
        };
        if l.prev_owner_alive != Some(false) {
            return Vec::new();
        }
        let gone: Vec<_> = l
            .panes
            .iter()
            .map(|p| p.pane)
            .filter(|id| !st.panes.contains_key(id))
            .collect();
        for &pane in &gone {
            st.send(&ToHost::Close { pane });
        }
        gone
    }

    /// 호스트에 지금 목록을 묻는다(3초까지 막힌다).
    pub fn list(&self) -> io::Result<Listing> {
        let mut st = self.inner.st();
        let before = st.listings;
        if !st.send(&ToHost::List) {
            return Err(io::ErrorKind::NotConnected.into());
        }
        st = self
            .inner
            .changed
            .wait_timeout_while(st, LIST_TIMEOUT, |s| {
                s.listings == before && s.link.is_some()
            })
            .unwrap_or_else(PoisonError::into_inner)
            .0;
        if st.listings == before {
            let down = st.link.is_none();
            return Err(if down {
                broken()
            } else {
                io::ErrorKind::TimedOut.into()
            });
        }
        Ok(st.listing.clone().unwrap_or_default())
    }

    /// 셸까지 다 끝내고 호스트를 내린다. 호스트가 실제로 끊을 때까지 기다린다 — 곧바로 닫으면 그
    /// 부탁이 RST 에 지워질 수 있다(pytmux-134). 시한 안에 내려갔으면 `true`.
    pub fn shutdown_host(&self, timeout: Duration) -> bool {
        self.leave(Some(&ToHost::Shutdown), timeout)
    }

    /// 연결만 끊는다. 셸은 호스트에 남아 다음 서버를 기다린다(재시작).
    pub fn detach(&self) {
        self.leave(None, Duration::from_secs(1));
    }

    fn leave(&self, last: Option<&ToHost>, timeout: Duration) -> bool {
        let mut st = self.inner.st();
        st.leaving = true;
        self.inner.changed.notify_all(); // 백오프로 자는 중이면 깨운다
        let link = st.link.clone();
        if let Some(link) = &link {
            if let Some(op) = last {
                link.send(op.encode());
            }
            link.finish();
        }
        let ended = self
            .inner
            .changed
            .wait_timeout_while(st, timeout, |s| !s.done)
            .unwrap_or_else(PoisonError::into_inner)
            .0
            .done;
        match link {
            Some(link) => {
                link.kill();
                ended
            }
            None => false,
        }
    }

    fn pane(&self, shared: Arc<Pane>) -> HostPane {
        HostPane {
            pane: shared,
            host: self.inner.clone(),
        }
    }
}

/// 이 목록과 부딪히지 않는 첫 번호.
pub fn next_pane_id(listing: &Listing) -> PaneId {
    let max = listing.panes.iter().map(|p| p.pane).max();
    max.map_or(1, |m| m.saturating_add(1))
}

impl LinkState {
    fn send(&self, op: &ToHost) -> bool {
        self.link.as_ref().is_some_and(|l| l.send(op.encode()))
    }

    fn stray(&mut self, pane: PaneId) -> Option<Arc<Pane>> {
        let info = self
            .listing
            .as_ref()
            .and_then(|l| l.panes.iter().find(|p| p.pane == pane));
        let state = info.map(PaneState::of).unwrap_or_default();
        let strays = self.strays.as_mut()?;
        Some(
            strays
                .entry(pane)
                .or_insert_with(|| Pane::new(pane, state))
                .clone(),
        )
    }
}

impl Inner {
    fn st(&self) -> MutexGuard<'_, LinkState> {
        lock(&self.st)
    }

    /// 새 연결을 쓴다. 답을 못 받은 tree 부탁을 다시 보낸다.
    fn attach(
        &self,
        conn: Connection,
        policy: &mut ReconnectPolicy,
    ) -> Result<(Connection, Arc<Link>), String> {
        let half = conn.stream.try_clone().map_err(|e| e.to_string())?;
        let link = Link::start(half).map_err(|e| e.to_string())?;
        policy.connected(Instant::now());
        let host_pid = manager::read_host_pid(&self.paths);
        let mut st = self.st();
        st.link = Some(link.clone());
        st.host_pid = host_pid;
        st.caps_tree = false;
        st.tree_asks
            .retain(|_, ask| ask.since.elapsed() <= TREE_RESEND_TTL);
        for &pane in st.tree_asks.keys() {
            let how = How::Tree;
            st.send(&ToHost::Signal { pane, how });
        }
        Ok((conn, link))
    }

    /// 연결 스레드: 읽다가, 끊기면 다시 붙는다.
    fn run(&self, first: (Connection, Arc<Link>), mut policy: ReconnectPolicy) {
        let mut current = Some(first);
        let mut why = None;
        while let Some((mut conn, link)) = current.take() {
            self.read(&mut conn, &link);
            link.kill();
            let host = {
                let mut st = self.st();
                st.link = None;
                self.changed.notify_all();
                if st.leaving {
                    break;
                }
                st.host_pid
            };
            self.events.lost();
            match self.reconnect(&mut policy, host) {
                Ok(next) => current = next,
                Err(e) => why = Some(e),
            }
        }
        let panes: Vec<_> = {
            let mut st = self.st();
            st.done = true;
            st.strays = None;
            self.changed.notify_all();
            st.panes.values().cloned().collect()
        };
        for p in panes {
            p.update(|s| s.lost = true);
        }
        if let Some(why) = why {
            self.events.log("ptyhost_connect", &why);
            self.events.gave_up(&why);
        }
    }

    fn reconnect(
        &self,
        policy: &mut ReconnectPolicy,
        old_host: Option<u32>,
    ) -> Result<Option<(Connection, Arc<Link>)>, String> {
        let delay = match policy.lost(Instant::now(), self.events.has_clients()) {
            Reconnect::StepDown => {
                self.events.log("ptyhost_reconnect_storm_stepdown", "");
                self.events.step_down();
                return Ok(None);
            }
            Reconnect::After { delay, storm } => {
                if storm {
                    self.events.log("ptyhost_reconnect_storm", "");
                }
                delay
            }
        };
        let st = self
            .changed
            .wait_timeout_while(self.st(), delay, |s| !s.leaving)
            .unwrap_or_else(PoisonError::into_inner)
            .0;
        let leaving = st.leaving;
        drop(st);
        if leaving {
            return Ok(None);
        }
        let conn = manager::ensure_connected(&self.paths, &self.launch, self.budget)?;
        let next = self.attach(conn, policy)?;
        let mut st = self.st();
        st.reconcile = Some(old_host.is_some() && st.host_pid == old_host);
        st.send(&ToHost::List);
        if st.leaving {
            next.1.finish(); // 붙는 사이 떠나기로 했다
        }
        Ok(Some(next))
    }

    /// 연결이 끝날 때까지 읽는다. 조용하면 ping 을 보내고, 그래도 조용하면 죽은 것으로 본다(M2).
    fn read(&self, conn: &mut Connection, link: &Arc<Link>) {
        let mut heard = Instant::now();
        loop {
            let reader = &mut conn.reader;
            if reader
                .set_deadline(Some(Instant::now() + PING_INTERVAL))
                .is_err()
            {
                return;
            }
            match reader.ready() {
                Ok(true) => {}
                Ok(false) if heard.elapsed() < IDLE_TIMEOUT => {
                    link.send(ToHost::Ping.encode());
                    continue;
                }
                _ => return,
            }
            // 한 프레임이 오다 마는 상대도 끊는다.
            if reader
                .set_deadline(Some(Instant::now() + IDLE_TIMEOUT))
                .is_err()
            {
                return;
            }
            let Some(frame) = reader.next(MAX_FRAME) else {
                return;
            };
            heard = Instant::now();
            match frame {
                Frame::Data { pane, data } => self.data(pane, &data),
                Frame::Json(m) => {
                    if let Some(msg) = ToServer::parse(&m) {
                        self.message(msg);
                    }
                }
            }
        }
    }

    fn find(&self, pane: PaneId) -> Option<Arc<Pane>> {
        let mut st = self.st();
        match st.panes.get(&pane) {
            Some(p) => Some(p.clone()),
            None => st.stray(pane),
        }
    }

    fn data(&self, pane: PaneId, data: &[u8]) {
        let owned = {
            let st = self.st();
            st.panes.contains_key(&pane)
        };
        let Some(p) = self.find(pane) else {
            return; // 닫은 패널의 마지막 출력
        };
        p.update(|s| {
            if s.ended {
                return;
            }
            s.inbox.extend(data);
            s.received += data.len() as u64;
            if !owned {
                let over = s.inbox.len().saturating_sub(PENDING_MAX);
                s.inbox.drain(..over);
            } else if s.inbox.len() > INBOX_HIGH && !s.paused {
                s.paused = self.st().send(&ToHost::Pause { pane });
            }
        });
    }

    fn message(&self, msg: ToServer) {
        match msg {
            ToServer::Caps(caps) => self.st().caps_tree = caps.iter().any(|c| c == "tree"),
            ToServer::Spawned {
                pane,
                pid,
                tree,
                fwdq,
            } => {
                if let Some(p) = self.find(pane) {
                    p.update(|s| (s.pid, s.tree, s.fwdq) = (pid, tree, fwdq));
                }
            }
            ToServer::Exit {
                pane,
                status,
                error,
            } => {
                if let Some(ask) = self.st().tree_asks.get_mut(&pane) {
                    ask.exited_first = true;
                }
                if let Some(p) = self.find(pane) {
                    p.update(|s| {
                        s.status = status.map(|raw| exit_from_wire(raw, cfg!(windows)));
                        s.error = error;
                        s.ended = true;
                    });
                }
            }
            ToServer::TreeClosed { pane, ok } => {
                let p = self.find(pane);
                let ask = {
                    let mut st = self.st();
                    st.panes.remove(&pane); // 호스트에는 이미 없다
                    st.tree_asks.remove(&pane)
                };
                if let Some(p) = p {
                    p.update(|s| s.ended = true);
                }
                let first = ask.is_some_and(|a| a.exited_first);
                self.events.tree_closed(pane, ok.or(first.then_some(false)));
            }
            ToServer::ResizeAck { pane, switch } => {
                if let Some(p) = self.find(pane) {
                    let at = lock(&p.st).received;
                    self.events.resize_ack(pane, switch, at);
                }
            }
            ToServer::ListReply(listing) => self.listed(listing),
            ToServer::Hello
            | ToServer::Pong
            | ToServer::ShutdownReply { .. }
            | ToServer::ShutdownSupported => {}
        }
    }

    fn listed(&self, listing: Listing) {
        let (panes, strays, same_host) = {
            let mut st = self.st();
            st.listing = Some(listing.clone());
            st.listings += 1;
            self.changed.notify_all();
            let same = st.reconcile.take();
            if same.is_some() {
                for pane in std::mem::take(&mut st.closed_offline) {
                    if same == Some(true) {
                        st.send(&ToHost::Close { pane });
                    }
                }
            }
            let strays: Vec<_> = st.strays.iter().flat_map(|s| s.values().cloned()).collect();
            let panes: Vec<_> = st.panes.values().cloned().collect();
            (panes, strays, same)
        };
        let info = |id| listing.panes.iter().find(|i| i.pane == id);
        // 재시작 뒤에는 `spawned` 가 다시 안 온다 — pid 와 능력을 목록에서 채운다.
        for p in panes.iter().chain(&strays) {
            if let Some(i) = info(p.id) {
                p.update(|s| s.describe(i));
            }
        }
        let Some(same_host) = same_host else {
            return;
        };
        let mut dead = Vec::new();
        for p in &panes {
            let alive = same_host && info(p.id).is_some();
            let died = p.update(|s| {
                if s.ended {
                    return false;
                }
                if alive {
                    // 새 연결의 호스트는 멈춤을 잊었거나(Rust) 기억한다(파이썬). 어느 쪽이든 맞춘다.
                    let pane = p.id;
                    self.st().send(&if s.paused {
                        ToHost::Pause { pane }
                    } else {
                        ToHost::Resume { pane }
                    });
                } else if same_host {
                    s.ended = true; // 끊긴 사이 끝났다. 종료값은 모른다.
                } else {
                    s.lost = true;
                }
                !alive
            });
            if died {
                dead.push(p.id);
            }
        }
        self.events.reconnected(&dead);
    }

    /// 패널을 표에서 빼고 호스트에 닫아 달라고 한다.
    fn close(&self, p: &Arc<Pane>) {
        p.update(|s| {
            s.ended = true;
            s.inbox.clear();
        });
        let mut st = self.st();
        let mine = st.panes.get(&p.id).is_some_and(|q| Arc::ptr_eq(p, q));
        if !mine {
            return;
        }
        st.panes.remove(&p.id);
        if !st.send(&ToHost::Close { pane: p.id }) && !st.done {
            st.closed_offline.insert(p.id);
        }
    }
}

/// 호스트가 쥔 패널. 복제는 싸고 같은 패널을 가리킨다.
///
/// `pty::Pty` 와 달리 놓아도 셸이 산다 — 끝내려면 [`PaneIo::close`] 를 부른다.
#[derive(Clone)]
pub struct HostPane {
    pane: Arc<Pane>,
    host: Arc<Inner>,
}

impl HostPane {
    /// 호스트가 띄웠다고 할 때까지 기다려 pid 를 준다.
    pub fn wait_spawned(&self, timeout: Duration) -> Result<u32, String> {
        let st = self
            .pane
            .changed
            .wait_timeout_while(lock(&self.pane.st), timeout, |s| {
                s.pid.is_none() && !s.ended && !s.lost
            })
            .unwrap_or_else(PoisonError::into_inner)
            .0;
        match (st.pid, &st.error) {
            (Some(pid), _) => Ok(pid),
            (None, Some(e)) => Err(e.clone()),
            (None, None) if st.lost => Err("호스트가 사라졌다".into()),
            (None, None) => Err("호스트가 아직 답하지 않았다".into()),
        }
    }

    /// 못 띄운 까닭. 파이썬 호스트는 안 알려 준다.
    pub fn spawn_error(&self) -> Option<String> {
        lock(&self.pane.st).error.clone()
    }

    /// 마지막으로 정한 크기(열, 행).
    pub fn size(&self) -> (u16, u16) {
        let st = lock(&self.pane.st);
        (st.cols, st.rows)
    }

    fn send(&self, op: &ToHost) -> bool {
        self.host.st().send(op)
    }

    fn resize(&self, rows: u16, cols: u16, pixels: Option<Pixels>, switch: Option<i64>) -> bool {
        // 패널 잠금 안에서 보낸다 — 두 스레드가 바꿔도 기억한 크기와 보낸 차례가 같다.
        self.pane.update(|s| {
            (s.cols, s.rows) = (cols, rows);
            !s.ended
                && self.send(&ToHost::Resize {
                    pane: self.pane.id,
                    cols,
                    rows,
                    pixels,
                    switch,
                })
        })
    }

    fn signal(&self, how: How) {
        let pane = self.pane.id;
        self.send(&ToHost::Signal { pane, how });
    }
}

impl PaneIo for HostPane {
    fn pid(&self) -> Option<u32> {
        lock(&self.pane.st).pid
    }

    fn take_reader(&self) -> Option<Box<dyn Read + Send>> {
        let mut st = lock(&self.pane.st);
        if std::mem::replace(&mut st.reading, true) {
            return None;
        }
        Some(Box::new(HostPaneReader {
            pane: self.pane.clone(),
            host: Arc::downgrade(&self.host),
        }))
    }

    /// 줄에 세우고 돌아온다. 호스트가 끊긴 동안의 입력은 오류다(정본은 조용히 버린다).
    fn write(&self, data: &[u8]) -> io::Result<()> {
        if lock(&self.pane.st).ended {
            return Err(broken());
        }
        let link = self.host.st().link.clone();
        let link = link.ok_or(io::ErrorKind::NotConnected)?;
        for part in data.chunks(DATA_CHUNK) {
            if !link.send(encode_data(self.pane.id, part)) {
                return Err(broken());
            }
        }
        Ok(())
    }

    fn set_winsize(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> bool {
        self.resize(rows, cols, pixels, None)
    }

    fn resize_for_switch(&self, rows: u16, cols: u16, pixels: Option<Pixels>, switch: i64) -> bool {
        self.resize(rows, cols, pixels, Some(switch))
    }

    fn nudge(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> Nudge {
        // 호스트는 같은 상자에 있다. 규칙도 `pty::Pty::nudge` 와 같다.
        let windows = cfg!(windows);
        if !self.set_winsize(pty::nudge_rows(rows, windows), cols, pixels) {
            Nudge::Failed
        } else if windows {
            Nudge::RestoreLater
        } else if self.set_winsize(rows, cols, pixels) {
            Nudge::Done
        } else {
            Nudge::Failed
        }
    }

    fn terminate(&self) {
        self.signal(How::Terminate);
    }

    fn kill(&self) {
        self.signal(How::Kill);
    }

    fn kill_tree(&self) -> Option<bool> {
        let exited_first = lock(&self.pane.st).ended;
        let mut st = self.host.st();
        let ask = TreeAsk {
            since: Instant::now(),
            exited_first,
        };
        st.tree_asks.insert(self.pane.id, ask);
        st.send(&ToHost::Signal {
            pane: self.pane.id,
            how: How::Tree,
        });
        None
    }

    fn tree_capable(&self) -> bool {
        let tree = lock(&self.pane.st).tree;
        tree && self.host.st().caps_tree
    }

    fn forwards_queries(&self) -> bool {
        lock(&self.pane.st).fwdq
    }

    fn exit_status(&self) -> Option<ExitStatus> {
        lock(&self.pane.st).status
    }

    fn close(&self) {
        self.host.close(&self.pane);
    }

    /// 거두기와 유예는 호스트가 한다.
    fn retire(&self, _grace: Duration) {
        self.close();
    }

    fn foreground_command(&self) -> Option<String> {
        pty::proc::foreground_command(self.pid()?)
    }

    fn host_pane(&self) -> Option<PaneId> {
        Some(self.pane.id)
    }
}

struct HostPaneReader {
    pane: Arc<Pane>,
    host: Weak<Inner>,
}

impl Read for HostPaneReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        let mut st = self
            .pane
            .changed
            .wait_while(lock(&self.pane.st), |s| {
                s.inbox.is_empty() && !s.ended && !s.lost
            })
            .unwrap_or_else(PoisonError::into_inner);
        if st.inbox.is_empty() {
            return if st.ended {
                Ok(0)
            } else {
                Err(io::ErrorKind::ConnectionReset.into())
            };
        }
        let n = st.inbox.read(buf)?;
        if st.paused && st.inbox.len() < INBOX_LOW {
            st.paused = false;
            if let Some(host) = self.host.upgrade() {
                host.st().send(&ToHost::Resume { pane: self.pane.id });
            }
        }
        Ok(n)
    }
}

impl Drop for HostPaneReader {
    fn drop(&mut self) {
        lock(&self.pane.st).reading = false;
    }
}

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::*;

    struct Quiet;
    impl HostEvents for Quiet {}

    /// 연결 없는 손잡이. 읽기 스레드가 하는 일을 손으로 불러 그 차례를 정한다.
    fn offline() -> HostLink {
        HostLink {
            inner: Arc::new(Inner {
                paths: HostPaths::at(Path::new("unused")),
                launch: Vec::new(),
                budget: Duration::ZERO,
                events: Arc::new(Quiet),
                st: Mutex::new(LinkState {
                    strays: Some(HashMap::new()),
                    ..LinkState::default()
                }),
                changed: Condvar::new(),
            }),
        }
    }

    /// 다시 붙으면 호스트가 모아 둔 출력이 목록보다 먼저 온다. 목록을 받자마자 그 패널을 데려가도
    /// pid 와 능력을 안다 — 읽기 스레드가 목록을 내놓고 패널을 채우기 **전**이어도(pytmux-1058).
    #[test]
    fn a_pane_adopted_right_after_the_listing_knows_its_pid() {
        let link = offline();
        link.inner.data(7, b"gap"); // 목록 전 — 아무것도 모르는 채 생긴다
        let info = PaneInfo {
            pane: 7,
            pid: Some(4242),
            cols: 100,
            rows: 30,
            alive: true,
            tree: true,
            fwdq: true,
        };
        // 읽기 스레드가 목록을 내놓은 순간([`Inner::listed`] 의 첫 잠금 구간). 패널은 아직 안 채웠다.
        link.inner.st().listing = Some(Listing {
            panes: vec![info],
            ..Listing::default()
        });
        let pane = link.adopt(7).unwrap();
        assert_eq!(pane.pid(), Some(4242));
        assert!(pane.forwards_queries());
        // 모아 둔 출력은 그대로 그 읽기 반쪽으로 나온다.
        let mut got = [0u8; 8];
        let n = pane.take_reader().unwrap().read(&mut got).unwrap();
        assert_eq!(&got[..n], b"gap");
    }
}

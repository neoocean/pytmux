//! 코어가 바깥에 하는 일: 패널 띄우기와 닫기, 클라에 보내기, 상태 파일. `cmd::Host` 의 구현이다.
//!
//! 트리는 여기 없다. 트리가 있어야 짓는 송신(전체 재동기·방송)은 [`Effect`] 로 줄 세우고 명령이
//! 끝난 뒤 코어가 차례대로 한다 — 회신과 재동기의 순서가 정본과 같게.

use std::collections::{BTreeSet, HashMap, VecDeque};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Sender, sync_channel};
use std::sync::{Arc, Mutex, TryLockError};
use std::time::{Duration, Instant};

use pty::{CloseKind, Env};
use serde_json::{Map, Value, json};
use vt::gfx::{AnimTimer, ByteBudget, MAX_TOTAL_BYTES};
use vt::pane::{Pane, PaneOptions};

use super::claude::Claude;
use super::claude_ask;
use super::claude_restore::Restore;
use super::feat::{self, Work};
use super::hostmode::HostSide;
use super::search::Search;
use super::restart::Leaving;
use super::featwire::FixWait;
use super::img;
use super::special::Focus;
use super::state::CoreHandle;
use crate::cmd::args::truthy;
use crate::cmd::{ClientId, CloseScope, Host, Report, SpawnReq, Stop};
use crate::diag::perf::Phase;
use crate::diag::{RestorePhase, ServerView, collect_stats};
use crate::features::blocks::launch::{self, Assets};
use crate::features::content;
use crate::features::claude::exactedit::Exact;
use crate::features::claude::promptedit::Act;
use crate::features::claude::state::State;
use crate::features::overlays::PaneRect;
use crate::ipc::boot::CONSUMED_ENV;
use crate::ipc::publish::write_private_atomic;
use crate::ipc::{ClientWriter, EndpointPaths, SendError};
use crate::persist;
use crate::pipeline::pane::{Shell, Spawner};
use crate::pipeline::{Baseline, Lane, PaneIo, PaneSink, SpawnSpec};
use crate::tree::{MIN_H, MIN_W, PaneId, SessionId};

/// 크기를 흔든 뒤 되돌리기까지(초). 즉시 되돌리면 Windows 의 앱은 바뀐 줄 모른다.
const NUDGE_GAP: f64 = 0.15;
/// 탭 전환 때의 간격(초).
pub const SWITCH_NUDGE_GAP: f64 = 0.05;
/// `bye` 를 보내고 내려가기까지(초).
const STOP_DELAY: f64 = 0.2;
/// 내려갈 때 띄우던 셸을 기다리는 상한. 바쁜 상자에서는 프로세스 하나에 몇 초가 걸린다.
pub(super) const SPAWN_LIMIT: Duration = Duration::from_secs(10);
/// 패널 한 변의 상한. 클라가 준 크기는 `ipc` 가 이미 이 안으로 접는다.
const MAX_SIDE: i32 = 10_000;
/// pipe-pane 대상이 밀려도 되는 조각 수(조각은 8KiB 이하 · 정본 1MiB).
const PIPE_BACKLOG: usize = 128;

/// 탭 전환 증거: 이 패널이 흔들린 뒤 처음 보낸 화면에 `switch` 를 싣는다.
#[derive(Clone, Copy, Debug)]
pub struct Switch {
    pub id: u64,
    pub client: ClientId,
    /// 크기를 되돌린 순간의 받은 바이트. 그 뒤에 온 출력이 증거다.
    pub armed: Option<u64>,
}

/// 코어가 패널마다 갖는 것.
pub struct PaneSlot {
    pub io: Arc<PaneIo>,
    pub title: String,
    /// 마지막으로 잰 전경 명령.
    pub fg: Option<String>,
    pub fg_known: bool,
    /// 전경 명령의 명령줄에 `claude` 가 있다.
    pub fg_claude: bool,
    pub content: bool,
    pub cwd_sent: Option<String>,
    /// 앱에 마지막으로 알린 포커스. 추적을 끄면 잊는다.
    pub focus_sent: Option<bool>,
    pub switch: Option<Switch>,
    pub activity: bool,
    /// 마지막으로 키를 친 클라.
    pub input_by: Option<ClientId>,
    /// 재시작 파일에서 읽었지만 뜻을 모르는 칸. 다음 재시작 때 돌려준다.
    pub carry: Map<String, Value>,
    /// 화면에 알린 셀 픽셀 크기.
    pub cell_px: Option<(u16, u16)>,
    /// 콘텐츠 패널의 kind 와, 폴백 글을 마지막으로 부은 폭(정본 `_content_fb_size`).
    pub kind: Option<(String, u16)>,
}

/// 코어가 클라마다 갖는 것(명령이 보는 쪽은 `cmd::ClientState`).
pub struct Conn {
    pub id: ClientId,
    pub writer: ClientWriter,
    pub lane: Arc<Lane>,
    pub caps: BTreeSet<String>,
    pub cell_px: Option<(u16, u16)>,
    pub has_focus: bool,
    pub last_seen: f64,
    pub ever_pinged: bool,
    pub base: HashMap<PaneId, Baseline>,
    pub preview_at: f64,
    pub preview_sig: Vec<(PaneId, [i32; 4], u64)>,
    pub dropped: bool,
    /// 기능 화면의 스레드. 처음 쓸 때 뜬다.
    pub features: Option<Sender<Work>>,
    pub cells_at: f64,
    pub cells_rects: Vec<PaneRect>,
    /// 마지막에 본 Claude 누르는 자리의 표지(패널, 판, 스크롤).
    pub cells_zones: Vec<(PaneId, u64, usize)>,
    /// 마지막에 보낸 오버레이 프레임. 지운 뒤면 없다.
    pub cells_last: Option<Value>,
    /// 그 프레임을 지을 때의 활성 패널과 입력기 배지.
    pub cells_active: Option<PaneId>,
    pub cells_ime: Option<Value>,
    /// 에코를 기다리는 `ime-fix`.
    pub fix: Option<Box<FixWait>>,
    pub img: img::Sent,
    /// 「창으로 가기」를 받을 수 있는 창이라고 알렸다.
    pub issue_gui: bool,
}

impl Conn {
    pub fn new(
        id: ClientId,
        writer: ClientWriter,
        lane: Arc<Lane>,
        caps: BTreeSet<String>,
        cell_px: Option<(u16, u16)>,
        now: f64,
    ) -> Self {
        Self {
            id,
            writer,
            lane,
            caps,
            cell_px,
            has_focus: true,
            last_seen: now,
            ever_pinged: false,
            base: HashMap::new(),
            preview_at: 0.0,
            preview_sig: Vec::new(),
            dropped: false,
            features: None,
            cells_at: 0.0,
            cells_rects: Vec::new(),
            cells_zones: Vec::new(),
            cells_last: None,
            cells_active: None,
            cells_ime: None,
            fix: None,
            img: img::Sent::default(),
            issue_gui: false,
        }
    }

    pub fn has(&self, cap: &str) -> bool {
        self.caps.contains(cap)
    }
}

/// 명령이 끝난 뒤 차례대로 할 일.
#[derive(Debug)]
pub enum Effect {
    Send(ClientId, Value),
    Full(ClientId),
    Broadcast(SessionId),
    Preview(ClientId, i64),
    /// 기능 화면 요청.
    Screen(ClientId, Value),
    /// Claude 화면 요청.
    Claude(ClientId, Value),
    /// 코어가 직접 하는 명령.
    Cmd(ClientId, &'static str, Map<String, Value>),
    /// 직접 편집 엔진이 시킨 일.
    Acts(PaneId, Vec<Act>),
    /// 원격 탭(병합 번호)의 고정.
    RemotePin(SessionId, i64, Option<bool>),
}

#[derive(Debug)]
pub enum Timer {
    /// 흔든 크기를 되돌린다.
    Restore { pane: PaneId, epoch: u64, switch: Option<u64> },
    /// `exit!` 가 입력칸을 비운 뒤 `/exit` 를 친다.
    Bang { pane: PaneId, epoch: u64 },
    /// Claude 턴 판이 아직 안 읽혔다.
    Turns { client: ClientId, ticket: u64 },
    /// 되살린 앱이 다시 그린 화면을 진단에 적는다.
    Manifest,
}

pub struct Hub {
    pub core: CoreHandle,
    pub paths: EndpointPaths,
    /// 패널 환경 `PYTMUX` 에 심는 엔드포인트.
    pub endpoint: String,
    pub panes: HashMap<PaneId, PaneSlot>,
    pub conns: Vec<Conn>,
    pub effects: VecDeque<Effect>,
    pub timers: Vec<(f64, Timer)>,
    /// 내려갈 시각.
    pub stop_at: Option<f64>,
    pub ambig_wide: bool,
    pub cell_px: Option<(u16, u16)>,
    /// 모든 패널이 나눠 쓰는 그림 바이트.
    gfx: Arc<ByteBudget>,
    /// 그림을 그릴 클라가 있다.
    pub gfx_ok: bool,
    pub anim: AnimTimer<PaneId>,
    /// 셸마다 다른 무작위 키. 패널 환경 `PYTMUX_PANE_REF` 에 심는다.
    pub keys: HashMap<PaneId, String>,
    pub focuses: Vec<Focus>,
    /// 새 패널이 쓸 스크롤백 상한. 명령이 옵션을 고치므로 부르기 전에 맞춘다.
    pub history_limit: i64,
    pub shell_integration: bool,
    pub boot_id: String,
    pub started: f64,
    pub grid: (usize, usize),
    /// (붙은 상류, 재연결 중인 상류).
    pub remotes: (usize, usize),
    /// 지금까지 보낸 프레임 묶음의 수.
    pub sent: u64,
    pub search: Search,
    pub claude: Claude,
    pub exact: Exact,
    pub restore: Restore,
    pub host: HostSide,
    pub leaving: Leaving,
    /// `--resume` 이 준 파일. 한 번 읽는다.
    pub resume: Option<PathBuf>,
    /// 재시작 파일의 원격 연결 목록. 아직 붙이지 않고 다음 재시작에 넘긴다.
    pub resume_remotes: Value,
    spawner: Arc<Spawner>,
    turn: Arc<Turn>,
    assets: Option<Assets>,
    pane_seq: PaneId,
    epoch: u64,
}

impl Hub {
    pub fn new(core: CoreHandle, paths: EndpointPaths) -> Self {
        let lib = std::env::var(launch::ENV_LIB_DIR).ok();
        let assets =
            std::env::current_exe().ok().and_then(|exe| Assets::locate(lib.as_deref(), &exe));
        let mut id = [0u8; 16];
        // 무작위를 못 얻으면 시각과 pid 로 짓는다 — 이 값은 «서버가 바뀌었나» 를 가를 뿐이다.
        if getrandom::getrandom(&mut id).is_err() {
            let t = chrono::Utc::now().timestamp_nanos_opt().unwrap_or(0) as u128;
            id = (t ^ (u128::from(std::process::id()) << 96)).to_be_bytes();
        }
        let turn = Arc::<Turn>::default();
        Self {
            started: core.now(),
            core,
            endpoint: paths.spec.as_str().to_owned(),
            paths,
            panes: HashMap::new(),
            conns: Vec::new(),
            effects: VecDeque::new(),
            timers: Vec::new(),
            stop_at: None,
            ambig_wide: false,
            cell_px: None,
            gfx: Arc::new(ByteBudget::new(MAX_TOTAL_BYTES)),
            gfx_ok: false,
            anim: AnimTimer::new(),
            keys: HashMap::new(),
            focuses: Vec::new(),
            history_limit: crate::cmd::options::HISTORY,
            shell_integration: true,
            boot_id: id.iter().map(|b| format!("{b:02x}")).collect(),
            grid: (0, 0),
            remotes: (0, 0),
            sent: 0,
            search: Search::default(),
            claude: Claude::new(),
            exact: Exact::default(),
            restore: Restore::default(),
            host: HostSide::default(),
            leaving: Leaving::No,
            resume: None,
            resume_remotes: json!([]),
            spawner: spawner(turn.clone()),
            turn,
            assets,
            pane_seq: 0,
            epoch: 0,
        }
    }

    pub fn conn(&mut self, id: ClientId) -> Option<&mut Conn> {
        self.conns.iter_mut().find(|c| c.id == id)
    }

    /// 메시지 하나를 곧바로 보낸다.
    pub fn send_now(&mut self, id: ClientId, msg: &Value) {
        let Some(c) = self.conns.iter_mut().find(|c| c.id == id) else { return };
        let sent = c.writer.send(msg);
        if msg["t"] == "bye" {
            c.writer.close_after_flush();
        }
        self.settle_send(id, sent);
    }

    /// 이미 길이를 붙인 프레임들을 한 번에 보낸다.
    pub fn send_bytes(&mut self, id: ClientId, bytes: Arc<[u8]>) {
        let Some(c) = self.conns.iter().find(|c| c.id == id) else { return };
        self.sent += 1;
        let (t0, n) = (Instant::now(), bytes.len() as u64);
        let sent = c.writer.send_frame(bytes);
        self.core.perf().add(Phase::Write, t0.elapsed(), n);
        self.settle_send(id, sent);
    }

    /// 밀린 클라는 `ipc` 가 이미 끊었다. 까닭만 한 번 적는다 — 표에서는 연결이 닫힐 때 빠진다.
    pub(super) fn settle_send(&mut self, id: ClientId, sent: Result<(), SendError>) {
        let Err(e) = sent else { return };
        let Some(c) = self.conn(id) else { return };
        if !std::mem::replace(&mut c.dropped, true)
            && let SendError::Overflow { buffered } = e
        {
            let cid = id.0;
            self.core.log(
                "slow client",
                &format!("slow client dropped (write backpressure): client {cid}, {buffered} bytes queued"),
            );
        }
    }

    fn options(&self) -> PaneOptions {
        PaneOptions {
            history_limit: Some(self.history_limit),
            ambiguous_wide: self.ambig_wide,
            ..PaneOptions::default()
        }
    }

    /// 셸 하나의 argv 와 환경(정본 `_shell_argv_env`·`_panel_env`).
    fn spec(&self, key: &str, cwd: Option<String>, cmd: Option<&str>, keep_shell: bool) -> SpawnSpec {
        let mut base = Env::current();
        for k in CONSUMED_ENV {
            base.remove(k);
        }
        let shell = pty::shell::default_shell(&base, cfg!(windows));
        let mut argv = pty::shell::pane_argv(&shell, cmd, keep_shell, cfg!(windows));
        let mut extra: Vec<(String, String)> = Vec::new();
        let mut unset: Vec<String> = Vec::new();
        if let (None, Some(assets)) = (cmd, &self.assets) {
            let off = launch::env_disables(base.get_str(launch::ENV_OFF).as_deref());
            let l = launch::shell_launch(
                &argv,
                base.get_str("ZDOTDIR").as_deref(),
                self.shell_integration && !off,
                assets,
                cfg!(windows),
                &|p| std::path::Path::new(p).is_file(),
            );
            (argv, extra, unset) = (l.argv, l.set_env, l.unset_env);
        }
        let issue = self.core.issue().filter(|_| !key.is_empty());
        let mut env = pty::panel_env(
            base,
            &self.endpoint,
            &pty::env::registry_path(),
            |e| {
                for k in &unset {
                    e.remove(k);
                }
                for (k, v) in extra {
                    e.set(k, v);
                }
                if let Some(dir) = self.paths.base.parent() {
                    let path = e.get("PATH").map(ToOwned::to_owned);
                    for (k, v) in crate::remote::sshwrap::panel_env(dir, path.as_deref()) {
                        e.set(k, v);
                    }
                }
            },
            issue.map(|i| pty::PaneIdentity {
                device_id: &i.device_id,
                pane_ref: key,
                home: i.home.as_deref(),
            }),
        );
        if let Some(c) = cmd.and_then(|c| self.issue_command(&shell, c, &mut env)) {
            argv = pty::shell::pane_argv(&shell, Some(&c), keep_shell, cfg!(windows));
        }
        SpawnSpec { argv, cwd: cwd.map(PathBuf::from), env }
    }

    fn launch(
        &mut self,
        id: PaneId,
        host_id: PaneId,
        size: (u16, u16),
        cwd: Option<String>,
        cmd: Option<&str>,
        keep_shell: bool,
    ) -> Result<Arc<PaneIo>, String> {
        self.epoch += 1;
        let key = self.new_key(id);
        let mut spec = self.spec(&key, cwd, cmd, keep_shell);
        self.plant_exact(&key, &mut spec.env);
        let sink: Arc<dyn PaneSink> = Arc::new(self.core.clone());
        let spawner = self.host.spawner(host_id, &self.spawner);
        let io = PaneIo::start(id, self.epoch, size, self.options(), spec, spawner, sink)
            .map_err(|e| format!("패널 스레드를 못 띄웠다: {e}"))?;
        {
            let mut s = io.screen();
            s.pane.enable_graphics(self.gfx.clone());
            s.pane.set_gfx_display_ok(self.gfx_ok);
            if let Some((w, h)) = self.cell_px {
                s.pane.set_cell_px(Some((w.into(), h.into())));
            }
        }
        Ok(io)
    }

    fn insert(&mut self, id: PaneId, io: Arc<PaneIo>, title: &str, content: bool) {
        self.panes.insert(id, PaneSlot {
            io,
            title: title.into(),
            fg: None,
            fg_known: false,
            fg_claude: false,
            content,
            cwd_sent: None,
            focus_sent: None,
            switch: None,
            activity: false,
            input_by: None,
            carry: Map::new(),
            cell_px: if content { None } else { self.cell_px },
            kind: None,
        });
    }

    /// 콘텐츠 패널에 폴백 글을 붓는다 — 콘텐츠 탭을 모르는 옛 클라·`capture-pane` 이 읽는다
    /// (정본 `_content_feed_fallback` · pytmux-1065). 폭이 바뀌면 다시 붓는다.
    fn feed_fallback(&mut self, pane: PaneId, kind: &str) {
        let info = self.server_info();
        let Some(p) = self.panes.get_mut(&pane) else { return };
        let cols = p.io.screen().pane.cols() as u16;
        if p.kind.as_ref().is_some_and(|(k, c)| k == kind && *c == cols) {
            return;
        }
        let lines = content::fallback_lines(kind, &info, cols);
        p.io.screen().pane.feed(&content::fallback_bytes(&lines));
        p.kind = Some((kind.to_owned(), cols));
    }

    fn server_info(&self) -> content::ServerInfo {
        content::ServerInfo { version: super::state::version(), uptime: self.core.now() - self.started }
    }


    /// 살아 있는 셸을 저장된 화면(`state`)과 함께 이어받는다.
    pub(super) fn adopt(
        &mut self,
        id: PaneId,
        size: (u16, u16),
        shell: Shell,
        state: &Value,
        carry: Map<String, Value>,
    ) -> Result<(), String> {
        self.epoch += 1;
        let sink: Arc<dyn PaneSink> = Arc::new(self.core.clone());
        let fill = |p: &mut Pane| {
            // 그림을 되살리려면 엔진이 먼저 있어야 한다.
            p.enable_graphics(self.gfx.clone());
            p.set_gfx_display_ok(self.gfx_ok);
            p.set_cell_px(self.cell_px.map(|(w, h)| (w.into(), h.into())));
            p.import_state(state);
        };
        let io = PaneIo::adopt(id, self.epoch, size, self.options(), shell, fill, sink)
            .map_err(|e| format!("패널 스레드를 못 띄웠다: {e}"))?;
        // 마우스 추적을 켠 앱의 그룹. 안 넘겨받으면 되살린 추적이 죽은 앱의 것인지 영영 못 가린다.
        let owner = state["mouse_owner_pgid"].as_i64().and_then(|g| i32::try_from(g).ok());
        io.set_mouse_owner(owner.unwrap_or(0));
        self.insert(id, io, state["title"].as_str().unwrap_or("shell"), false);
        self.claude.restored(id, &carry, self.core.now());
        if let Some(p) = self.panes.get_mut(&id) {
            p.carry = carry;
        }
        // 셸의 환경에 이미 심겨 있는 키다.
        match state["pane_key"].as_str().filter(|k| !k.is_empty()) {
            Some(k) => {
                self.keys.insert(id, k.to_owned());
            }
            None => {
                self.new_key(id);
            }
        }
        Ok(())
    }

    /// `last` 까지의 번호를 안 쓴다 — 호스트에 이미 있다.
    pub(super) fn reserve_ids(&mut self, last: PaneId) {
        self.pane_seq = self.pane_seq.max(last);
    }

    pub(super) fn next_id(&mut self) -> PaneId {
        self.pane_seq += 1;
        self.pane_seq
    }

    /// 끝난 셸의 자리를 치운다.
    pub fn forget(&mut self, pane: PaneId) {
        self.drop_key(pane);
        if let Some(p) = self.panes.remove(&pane) {
            p.io.retire();
        }
        for c in &mut self.conns {
            c.base.remove(&pane);
            c.img.place.remove(&pane);
        }
        self.search.forget_pane(pane);
        self.claude.forget_pane(pane);
    }

    pub fn resize(&mut self, pane: PaneId, cols: i32, rows: i32) {
        let Some(p) = self.panes.get(&pane) else { return };
        let (c, r) = clamp(cols, rows);
        p.io.resize(c, r);
        if let Some((kind, _)) = p.kind.clone() {
            self.feed_fallback(pane, &kind);
        }
    }

    /// 앱이 다시 그리게 흔든다.
    pub fn nudge(&mut self, pane: PaneId, gap: f64, switch: Option<u64>) {
        let Some(p) = self.panes.get(&pane) else { return };
        if p.io.nudge(gap) {
            let t = Timer::Restore { pane, epoch: p.io.epoch, switch };
            self.timers.push((self.core.now() + gap, t));
        } else if switch.is_some() {
            self.arm_switch(pane, switch);
        }
    }

    pub fn nudge_all(&mut self) {
        for p in self.panes.keys().copied().collect::<Vec<_>>() {
            self.nudge(p, NUDGE_GAP, None);
        }
    }

    fn arm_switch(&mut self, pane: PaneId, switch: Option<u64>) {
        if let Some(p) = self.panes.get_mut(&pane)
            && let Some(s) = &mut p.switch
            && Some(s.id) == switch
        {
            s.armed = Some(p.io.rx_bytes());
        }
    }

    pub fn fire(&mut self, t: Timer) {
        match t {
            Timer::Restore { pane, epoch, switch } => {
                let Some(p) = self.panes.get(&pane).filter(|p| p.io.epoch == epoch) else { return };
                // 그 사이 다른 전환이 이 패널을 다시 흔들었으면 그쪽 타이머가 되돌린다.
                if switch.is_some() && p.switch.map(|s| s.id) != switch {
                    return;
                }
                match switch {
                    // 호스트가 되돌린 자리를 알려 준다(`hostmode`).
                    Some(s) if p.io.restore_size_for_switch(s) => return,
                    Some(_) => {}
                    None => p.io.restore_size(),
                }
                self.arm_switch(pane, switch);
            }
            Timer::Bang { pane, epoch } => self.fire_bang(pane, epoch),
            Timer::Turns { client, ticket } => self.fire_turns(client, ticket),
            Timer::Manifest => self.manifest(RestorePhase::PostRepaint),
        }
    }

    /// 전부 끝낸다. 다 끝나거나 `limit` 이 지날 때까지 기다린다.
    pub fn close_all(&mut self, limit: Duration) {
        // 띄우는 중에 프로세스가 끝나면 반쯤 붙은 셸이 남는다.
        if !self.turn.close(Instant::now() + SPAWN_LIMIT) {
            self.core.log("shutdown", "띄우던 셸이 끝나지 않아 기다리지 않고 내려간다");
        }
        let end = Instant::now() + limit;
        let tickets: Vec<_> = self
            .panes
            .drain()
            .filter_map(|(_, p)| p.io.begin_close(CloseKind::Terminate))
            .collect();
        for t in tickets {
            t.wait(Some(end.saturating_duration_since(Instant::now())));
        }
        self.host.shut_down(&self.core, &self.paths);
    }

    fn state_file(&self, suffix: &str) -> PathBuf {
        self.paths.with_suffix(suffix)
    }

    fn layout_file(&self) -> PathBuf {
        self.paths.base.parent().map_or_else(|| "layout.json".into(), |d| d.join("layout.json"))
    }

    fn write_json(&self, path: PathBuf, v: &Value) -> bool {
        match persist::save(&path, v) {
            Ok(()) => true,
            Err(e) => {
                self.core.log("state file", &format!("{}: {e}", path.display()));
                false
            }
        }
    }

    pub fn write_text(&self, suffix: &str, text: &str) {
        let path = self.state_file(suffix);
        if !path.exists() {
            let _ = write_private_atomic(&path, text.as_bytes());
        }
    }

    pub fn overview(&self, pane: PaneId) -> Value {
        let p = self.panes.get(&pane);
        let cmd = p.and_then(|p| p.fg.clone()).unwrap_or_default();
        let base = cmd.rsplit(['/', '\\']).next().unwrap_or_default();
        let base = base.strip_suffix(".exe").unwrap_or(base);
        let c = self.claude.panes.get(&pane).map(|c| &c.t.s);
        json!({
            "id": pane, "title": p.map_or("", |p| &p.title),
            "cmd": p.and_then(|p| p.fg.clone()), "remote": REMOTE_COMMANDS.contains(&base),
            "claude": c.and_then(|c| c.claude).map(State::as_str),
            "usage": c.and_then(|c| c.usage.as_deref()),
        })
    }
}

/// 원격으로 보는 전경 명령(정본 `REMOTE_CMDS`).
const REMOTE_COMMANDS: [&str; 9] =
    ["ssh", "mosh", "mosh-client", "autossh", "sshpass", "telnet", "et", "eternal-terminal", "kitten"];

pub(super) fn clamp(cols: i32, rows: i32) -> (u16, u16) {
    (cols.clamp(MIN_W, MAX_SIDE) as u16, rows.clamp(MIN_H, MAX_SIDE) as u16)
}

/// `PYTMUX_CONPTY_DIR` 이 없으면 이진 옆(또는 그 `conpty` 폴더)의 OpenConsole 을 쓴다. 시스템
/// conhost 는 출력을 15ms 단위로 내보내서 에코와 처리량이 함께 나빠진다.
#[cfg(windows)]
fn conpty_host() -> pty::ConptyHost {
    let given = |k| std::env::var_os(k).is_some_and(|v| !v.is_empty());
    if given("PYTMUX_CONPTY_DIR") || given("PYTMUX_CONPTY_DLL") {
        return pty::ConptyHost::from_env();
    }
    let exe = std::env::current_exe().ok();
    let dir = exe.as_deref().and_then(std::path::Path::parent);
    dir.and_then(|d| {
        pty::ConptyHost::bundled(d).or_else(|| pty::ConptyHost::bundled(&d.join("conpty")))
    })
    .unwrap_or_else(pty::ConptyHost::from_env)
}

/// 미리 만들어 둔 콘솔. Windows 만 쓴다.
#[cfg(windows)]
type Spare = Option<((u16, u16), pty::PseudoConsole)>;
#[cfg(not(windows))]
type Spare = ();

/// 셸을 띄우는 차례. 한 번에 하나씩 띄운다 — 겹쳐 띄우면 서로 느려진다(정본 `_local_spawn_lock`).
///
/// 다음 콘솔을 미리 만드는 일도 같은 잠금 안에서 한다. 그래서 내려갈 때 이 잠금 하나만 기다리면
/// 반쯤 붙은 셸도 코드페이지 도우미도 남지 않는다(`pty::WarmPool` 은 채우는 중인지 물을 길이 없다).
#[derive(Default)]
struct Turn {
    spare: Mutex<Spare>,
    closed: AtomicBool,
}

impl Turn {
    /// 더 띄우지 않게 하고, 띄우던 것이 있으면 끝나기를 `end` 까지 기다린다. 끝났으면 참.
    fn close(&self, end: Instant) -> bool {
        self.closed.store(true, Ordering::SeqCst);
        while matches!(self.spare.try_lock(), Err(TryLockError::WouldBlock)) {
            if Instant::now() >= end {
                return false;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        true
    }

    fn check(&self) -> std::io::Result<()> {
        match self.closed.load(Ordering::SeqCst) {
            true => Err(std::io::Error::other("서버가 내려가는 중이다")),
            false => Ok(()),
        }
    }

    /// 다음 콘솔을 뒤에서 만든다. 크기가 다른 것이 있으면 갈아 끼운다. 못 만들면 그때 새로 만들므로 실패는 버린다.
    #[cfg(windows)]
    fn refill(self: Arc<Self>, host: pty::ConptyHost, size: (u16, u16)) {
        let work = move || {
            let mut spare = crate::pipeline::lock(&self.spare);
            if spare.as_ref().is_none_or(|(s, _)| *s != size) && self.check().is_ok() {
                *spare = pty::PseudoConsole::new(host, size.0, size.1).ok().map(|c| (size, c));
                if let Some((_, c)) = &*spare {
                    c.prepare_codepage();
                }
            }
        };
        let _ = std::thread::Builder::new().name("conpty-spare".into()).spawn(work);
    }
}

fn spawner(turn: Arc<Turn>) -> Arc<Spawner> {
    #[cfg(windows)]
    let host = conpty_host();
    #[cfg(windows)]
    if !super::hostmode::enabled() {
        turn.clone().refill(host, (80, 24));
    }
    Arc::new(move |s: &SpawnSpec, cols, rows, hand| {
        #[cfg_attr(not(windows), allow(unused_mut, unused_variables))]
        let mut spare = crate::pipeline::lock(&turn.spare);
        turn.check()?;
        // 사라진 디렉터리에서 시작하라고 해도 셸은 떠야 한다.
        let cwd = s.cwd.as_deref().filter(|d| d.is_dir());
        #[cfg(windows)]
        let made = {
            let console = match spare.take_if(|(s, _)| *s == (cols, rows)) {
                Some((_, c)) => c,
                None => pty::PseudoConsole::new(host, cols, rows)?,
            };
            let made = console.spawn(&s.argv, cwd, Some(&s.env))?;
            turn.clone().refill(host, (cols, rows));
            made
        };
        #[cfg(not(windows))]
        let made = pty::spawn(&s.argv, cols, rows, cwd, Some(&s.env))?;
        // 잠금 안에서 넘긴다 — 띄운 셸을 아무도 안 쥔 틈에 내려가지 않는다.
        hand(Shell::Local(made));
        Ok(())
    })
}

impl Host for Hub {
    fn send(&mut self, client: ClientId, msg: Value) {
        self.effects.push_back(Effect::Send(client, msg));
    }

    fn send_full(&mut self, client: ClientId) {
        self.effects.push_back(Effect::Full(client));
    }

    fn broadcast(&mut self, session: SessionId) {
        self.effects.push_back(Effect::Broadcast(session));
    }

    fn send_tab_preview(&mut self, client: ClientId, wid: i64) {
        self.effects.push_back(Effect::Preview(client, wid));
    }

    fn spawn_pane(&mut self, req: SpawnReq) -> Result<PaneId, String> {
        let id = self.next_id();
        let size = clamp(req.cols, req.rows);
        let io = self.launch(id, id, size, req.cwd, req.cmd.as_deref(), req.keep_shell)?;
        self.insert(id, io, "shell", false);
        Ok(id)
    }

    fn content_pane(
        &mut self,
        cols: i32,
        rows: i32,
        kind: &str,
        _args: &Map<String, Value>,
    ) -> PaneId {
        let id = self.next_id();
        let (c, r) = clamp(cols, rows);
        self.insert(id, PaneIo::inert(id, c, r, self.options()), kind, true);
        self.feed_fallback(id, kind);
        id
    }

    fn close_panes(&mut self, panes: &[PaneId], scope: CloseScope) -> usize {
        match &scope {
            CloseScope::Pane => self.restore_forget(panes, None, None),
            CloseScope::Tab(w) | CloseScope::TabTree(w) => self.restore_forget(panes, Some(*w), None),
            CloseScope::Session(name) => self.restore_forget(panes, None, Some(name)),
            CloseScope::Popup | CloseScope::Discarded => {}
        }
        let tree = matches!(scope, CloseScope::TabTree(_));
        let mut shell_only = 0;
        for &id in panes {
            let Some(p) = self.panes.get(&id) else { continue };
            if tree && !p.content && p.io.alive() {
                // 결과를 기다리지 않는다(의도한 차이 — 정본은 최대 2초 기다려 센다). 손자까지
                // 끝낼 길이 있는지만 본다.
                shell_only += usize::from(p.io.pid().is_some() && !p.io.tree_capable());
                p.io.begin_close(CloseKind::Tree);
            }
            self.forget(id);
        }
        shell_only
    }

    fn respawn_pane(&mut self, pane: PaneId) {
        let Some(p) = self.panes.get(&pane).filter(|p| !p.content) else { return };
        let old = p.io.clone();
        self.restore_forget(&[pane], None, None);
        let cwd = self.pane_cwd(pane);
        old.retire();
        let size = {
            let s = old.screen();
            clamp(s.pane.cols() as i32, s.pane.rows() as i32)
        };
        let host_id = self.next_id();
        match self.launch(pane, host_id, size, cwd, None, false) {
            Ok(io) => {
                if let Some(p) = self.panes.get_mut(&pane) {
                    p.io = io;
                    (p.fg, p.fg_known, p.focus_sent, p.switch) = (None, false, None, None);
                    p.carry.clear();
                    (p.input_by, p.cell_px) = (None, self.cell_px);
                }
                self.claude.respawned(pane, self.core.now());
            }
            Err(e) => self.core.log("respawn_pane", &e),
        }
    }

    fn pane_cwd(&mut self, pane: PaneId) -> Option<String> {
        let pid = self.panes.get(&pane)?.io.pid()?;
        Some(pty::proc::process_cwd(pid)?.to_string_lossy().into_owned())
    }

    fn foreground(&mut self, pane: PaneId) -> Option<String> {
        self.panes.get(&pane)?.io.foreground()
    }

    fn pane_title(&self, pane: PaneId) -> String {
        self.panes.get(&pane).map_or_else(String::new, |p| p.title.clone())
    }

    fn set_pane_title(&mut self, pane: PaneId, title: &str) {
        if let Some(p) = self.panes.get_mut(&pane) {
            p.title = title.into();
        }
    }

    fn pane_overview(&self, pane: PaneId) -> Value {
        self.overview(pane)
    }

    fn pane_lines(&self, pane: PaneId, history: bool) -> Vec<String> {
        let Some(p) = self.panes.get(&pane) else { return Vec::new() };
        let s = p.io.screen();
        // 대체 화면은 스크롤백이 없다 — 첫 행의 절대 번호가 곧 스크롤백 길이다.
        let top = if s.pane.alt_active() { 0 } else { s.pane.history_len() };
        let from = if history { 0 } else { top };
        (from..top + s.pane.rows()).map(|y| s.pane.row_text(y).unwrap_or_default()).collect()
    }

    fn extract_range(&self, pane: PaneId, from: (i64, i64), to: (i64, i64)) -> String {
        let p = self.panes.get(&pane);
        p.map_or_else(String::new, |p| p.io.screen().pane.extract_range(from.0, from.1, to.0, to.1))
    }

    fn clear_history(&mut self, pane: PaneId) {
        if let Some(p) = self.panes.get(&pane) {
            let mut s = p.io.screen();
            s.pane.clear_history();
            s.pane.set_dirty(true);
            s.settle();
        }
    }

    fn reset_view(&mut self, pane: PaneId) {
        if let Some(p) = self.panes.get(&pane) {
            let mut s = p.io.screen();
            if s.pane.scroll() != 0 {
                s.pane.scroll_to_live();
            }
            if s.pane.match_row().is_some() {
                s.pane.clear_match();
            }
        }
        self.reset_fold_view(pane);
    }

    fn paste(&mut self, pane: PaneId, text: &str) {
        self.user_paste(pane, text);
    }

    fn hold_paste(&mut self, client: ClientId, pane: Option<PaneId>, text: &str) -> bool {
        pane.is_some_and(|p| self.paste_held(client, p, text))
    }

    fn feature_cmd(&mut self, client: ClientId, action: &'static str, msg: &Map<String, Value>) {
        self.effects.push_back(Effect::Cmd(client, action, msg.clone()));
    }

    fn write_pane(&mut self, pane: PaneId, bytes: &[u8]) {
        if let Some(p) = self.panes.get(&pane) {
            p.io.write_large(bytes);
        }
    }

    fn pipe_pane(&mut self, pane: PaneId, cmd: &str) {
        let Some(p) = self.panes.get(&pane) else { return };
        p.io.set_pipe(None);
        if cmd.trim().is_empty() {
            return;
        }
        let (tx, rx) = sync_channel::<Vec<u8>>(PIPE_BACKLOG);
        let argv = pty::shell::command_argv(cmd);
        let core = self.core.clone();
        // 띄우기가 느리므로 그 일도 스레드가 한다. 그동안의 출력은 줄에 선다.
        let run = move || {
            let mut c = Command::new(&argv[0]);
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                const CREATE_NO_WINDOW: u32 = 0x0800_0000;
                c.creation_flags(CREATE_NO_WINDOW);
                // cmd.exe 는 C 런타임의 따옴표 규약을 모른다 — 명령 줄을 받은 그대로 넘긴다.
                for a in &argv[1..] {
                    c.raw_arg(a);
                }
            }
            #[cfg(not(windows))]
            c.args(&argv[1..]);
            let made = c.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
            let mut child = match made {
                Ok(c) => c,
                Err(e) => return core.log("pipe_pane", &format!("{}: {e}", argv[0])),
            };
            if let Some(mut to) = child.stdin.take() {
                for b in rx {
                    if std::io::Write::write_all(&mut to, &b).is_err() {
                        break;
                    }
                }
            }
            let _ = child.wait();
        };
        if std::thread::Builder::new().name(format!("pipe-{pane}")).spawn(run).is_ok() {
            p.io.set_pipe(Some(tx));
        }
    }

    fn redraw(&mut self, panes: Option<&[PaneId]>) {
        match panes {
            None => self.nudge_all(),
            Some(ps) => ps.iter().for_each(|p| self.nudge(*p, NUDGE_GAP, None)),
        }
    }

    fn content_title(&self, kind: &str) -> Option<String> {
        content::title(kind).map(str::to_owned)
    }

    fn content_data(&mut self, kind: &str) -> Option<Map<String, Value>> {
        content::data(kind, &self.server_info())
    }

    fn plugin_screen(&mut self, client: ClientId, _session: SessionId, req: Value) -> bool {
        if claude_ask::owns(&req) {
            self.effects.push_back(Effect::Claude(client, req));
            return true;
        }
        let ours = feat::owns(&req);
        if ours {
            self.effects.push_back(Effect::Screen(client, req));
        }
        ours
    }

    fn overlay_action(
        &mut self,
        _session: SessionId,
        _name: &str,
        _pane: PaneId,
        action: &Value,
        state: &mut Value,
    ) {
        feat::overlay_step(state, action);
    }

    fn set_prompt_clear(&mut self, pane: PaneId, value: Option<bool>) -> bool {
        self.claude.panes.entry(pane).or_default().t.set_prompt_clear(value)
    }

    fn tab_renamed(&mut self, pane: PaneId, name: &str) {
        let Some(p) = self.panes.get(&pane) else { return };
        let Some(c) = self.claude.panes.get_mut(&pane) else { return };
        match c.t.s.claude {
            Some(State::Idle) => p.io.write(format!("/rename {name}\r").as_bytes()),
            Some(_) => c.t.pending_rename = Some(name.into()),
            None => {}
        }
    }

    fn set_remote_pinned(&mut self, session: SessionId, index: i64, value: Option<bool>) {
        self.effects.push_back(Effect::RemotePin(session, index, value));
    }

    fn save_options(&mut self, opts: &Value) {
        if let Some(n) = opts["history_limit"].as_i64() {
            self.history_limit = n;
        }
        self.shell_integration =
            opts["plugin_opts"].get("shell_integration").is_none_or(truthy);
        let yes = opts["plugin_opts"].get("claude_auto_yes").is_some_and(truthy);
        self.claude.set_auto_yes(yes, self.core.now());
        self.exact.on = opts["plugin_opts"].get("claude_edit_exact").is_some_and(truthy);
        self.write_json(self.state_file(".opts.json"), opts);
    }

    fn claude_restore_changed(&mut self, on: bool) {
        self.restore_switched(on);
    }

    fn save_layout(&mut self, data: &Value) -> bool {
        self.write_json(self.layout_file(), data)
    }

    fn load_layout(&mut self) -> Option<Value> {
        persist::load(&self.layout_file())
    }

    fn load_slots(&mut self) -> Map<String, Value> {
        match persist::load(&self.state_file(".slots.json")) {
            Some(Value::Object(m)) => m,
            _ => Map::new(),
        }
    }

    fn save_slots(&mut self, slots: &Map<String, Value>) {
        self.write_json(self.state_file(".slots.json"), &Value::Object(slots.clone()));
    }

    fn home_dir(&self) -> Option<String> {
        let names: &[&str] = if cfg!(windows) { &["USERPROFILE", "HOME"] } else { &["HOME"] };
        names.iter().find_map(|n| std::env::var(n).ok()).filter(|h| !h.is_empty())
    }

    fn report(&mut self, what: Report) -> Map<String, Value> {
        let uptime = self.core.now() - self.started;
        let (sessions, windows) = self.grid;
        let v = match what {
            Report::Version => json!({
                "version": super::state::version(), "uptime": uptime, "pid": std::process::id(),
            }),
            Report::RestartCheck => {
                let n = self.panes.values().filter(|p| !p.content).count();
                let host = self.host.live().is_some();
                json!({
                    "reexec_supported": host || cfg!(unix),
                    "server_os": if cfg!(windows) { "windows" } else { "posix" },
                    "host_mode": host,
                    "host_fail": if cfg!(windows) && !host { &self.host.fail } else { "" },
                    "has_sessions": sessions > 0,
                    "panes": n, "panes_with_fd": self.restorable(),
                    "content_panes": self.panes.len() - n,
                    "serialize_ok": true,
                    "serialize_err": "",
                    "running_version": super::state::version(),
                    "disk_version": super::state::version(),
                })
            }
            Report::DebugStats => {
                let rows: usize = self.panes.values().map(|p| p.io.screen().pane.history_len()).sum();
                let now = self.core.now();
                let secs = |t: f64| Duration::from_secs_f64(t.max(0.0));
                let view = ServerView {
                    uptime: Some(secs(uptime)),
                    client_idle: self.conns.iter().map(|c| Some(secs(now - c.last_seen))).collect(),
                    sessions,
                    windows,
                    panes: self.panes.len(),
                    scrollback_rows: Some(rows as u64),
                    remote_links: self.remotes.0,
                    remote_reconnecting: self.remotes.1,
                    ..ServerView::default()
                };
                json!({"stats": collect_stats(&view, self.core.error_log(), Some(self.core.perf()))})
            }
        };
        match v {
            Value::Object(m) => m,
            _ => Map::new(),
        }
    }

    fn stop(&mut self, why: Stop) {
        self.restore.halt(why);
        if self.stop_at.is_none() {
            self.stop_at = Some(self.core.now() + STOP_DELAY);
        }
    }

    fn restart(&mut self, relaunch_clients: bool) -> bool {
        self.ask_restart(relaunch_clients)
    }

    fn restore_emptied(&mut self) -> bool {
        self.restore_shells_failed()
    }
}

/// 붙여넣는 글 속의 괄호 붙여넣기 표식을 지운다 — 남으면 글이 괄호를 빠져나와 실행된다.
/// 지운 자리에서 표식이 새로 이어지면 그것도 지운다(정본은 한 번만 훑는다 · 의도한 차이).
pub(super) fn strip_paste_markers(data: &[u8]) -> Vec<u8> {
    let mut out: Vec<u8> = Vec::with_capacity(data.len());
    for &b in data {
        out.push(b);
        if out.ends_with(b"\x1b[200~") || out.ends_with(b"\x1b[201~") {
            out.truncate(out.len() - 6);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paste_markers_cannot_survive_even_when_nested() {
        assert_eq!(strip_paste_markers(b"a\x1b[201~b"), b"ab");
        assert_eq!(strip_paste_markers(b"a\x1b[20\x1b[201~1~b"), b"ab");
        assert_eq!(strip_paste_markers("한글\n".as_bytes()), "한글\n".as_bytes());
    }
}
//! 패널 하나의 입출력: 화면 상태, PTY, 그리고 그 둘을 잇는 읽기 스레드.
//!
//! 셸을 띄우는 일은 수 초가 걸릴 수 있어 읽기 스레드가 한다. 그동안 온 키는 줄을 서고 크기는
//! 뜬 뒤에 맞춘다(정본 `PendingPty`).

use std::collections::VecDeque;
use std::io::Read;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU8, AtomicU32, AtomicU64, Ordering};
use std::sync::mpsc::SyncSender;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use pty::{CloseKind, CloseTicket, Env, Nudge, Pixels, Pty};
use vt::pane::{Pane, PaneEvent, PaneOptions};

use super::flood::FloodMeter;
use super::lock;
use crate::diag::Perf;
use crate::diag::perf::Phase;
use crate::features::blocks::{PaneBlocks, Rows};
use crate::ptyhost::{HostPane, PaneIo as Shellish};
use crate::remote::{NestEvent, NestScanner};

/// 패널에서 떼어 낸 셸의 유예(정본 `_RETIRE_GRACE`).
const RETIRE_GRACE: Duration = Duration::from_secs(2);
/// 잠금 하나를 쥐고 먹이는 바이트. 코어의 render 가 이만큼보다 오래 안 기다린다.
const SLICE: usize = 8192;
/// PTY 가 안 읽는 동안 쌓아 둘 입력의 상한.
const WRITE_QUEUE_MAX: usize = 8 * 1024 * 1024;
/// 이보다 큰 입력은 딴 스레드가 쓴다 — 자식이 안 읽어도 코어가 안 막힌다.
const INLINE_WRITE: usize = 4096;
/// 호스트가 셸을 띄웠다고 할 때까지. 바쁜 상자에서는 프로세스 하나에 수십 초가 걸린다.
const HOST_SPAWN_LIMIT: Duration = Duration::from_secs(60);

/// 셸이 사는 곳. 하는 일은 [`crate::ptyhost::PaneIo`] 하나로 같고, 닫기와 재시작만 가른다.
#[derive(Clone)]
pub enum Shell {
    Local(Pty),
    Host(HostPane),
}

impl std::ops::Deref for Shell {
    type Target = dyn Shellish;
    fn deref(&self) -> &Self::Target {
        match self {
            Self::Local(p) => p,
            Self::Host(p) => p,
        }
    }
}

impl Shell {
    /// 닫기 시작한다. 호스트의 셸은 호스트가 거두므로 기다릴 표가 없다.
    fn begin_close(&self, kind: CloseKind) -> Option<CloseTicket> {
        match self {
            Self::Local(p) => return Some(p.begin_close(kind)),
            Self::Host(p) if kind == CloseKind::Tree && p.tree_capable() => {
                p.kill_tree();
            }
            Self::Host(p) => p.close(),
        }
        None
    }
}

/// 패널 스레드가 코어에 알리는 것.
pub trait PaneSink: Send + Sync + 'static {
    /// 볼 것이 생겼다(출력·모드 변화). 여러 번이 하나로 합쳐질 수 있다.
    fn wake(&self);
    /// 셸이 끝났다. `error` 는 띄우지 못한 까닭이다.
    fn ended(&self, pane: i64, epoch: u64, error: Option<String>);
    fn now(&self) -> f64;
    fn log(&self, place: &str, detail: &str);
    /// 계측판. 갱신은 원자 덧셈뿐이다.
    fn perf(&self) -> Option<&Perf> {
        None
    }
    /// 출력에 원격 pytmux 의 승격 신호가 있다.
    fn nest(&self, _pane: i64, _epoch: u64, _events: Vec<NestEvent>) {}
}

/// 잠금 하나로 지키는 화면 쪽 상태.
pub struct Screen {
    pub pane: Pane,
    pub blocks: PaneBlocks,
    pub flood: FloodMeter,
}

struct At {
    history: usize,
    cursor_y: usize,
    main: usize,
}

impl Rows for At {
    fn history_len(&self) -> i64 {
        self.history as i64
    }
    fn cursor_y(&self) -> i64 {
        self.cursor_y as i64
    }
    fn main_history_len(&self) -> i64 {
        self.main as i64
    }
}

impl Screen {
    /// 화면이 쌓아 둔 일을 셸 블록에 흘린다. 화면을 바꾼 뒤에 부른다.
    pub fn settle(&mut self) {
        for ev in self.pane.take_events() {
            let main = self.pane.history_len();
            match ev {
                PaneEvent::Erased { history } => {
                    self.blocks.erased(&At { history: main, cursor_y: 0, main }, history);
                }
                PaneEvent::ScrollbackDropped { n } => self.blocks.scrollback_dropped(n as i64),
                PaneEvent::Osc { code, param, history_len, cursor_y, .. } => {
                    self.blocks.osc(&code, &param, &At { history: history_len, cursor_y, main });
                }
            }
        }
    }
}

enum Slot {
    /// 띄우는 중. 띄운 크기(열, 행).
    Pending(u16, u16),
    Live(Shell),
    Closed,
}

#[derive(Default)]
struct WriteQueue {
    chunks: VecDeque<Vec<u8>>,
    bytes: usize,
    /// 누가 쓰고 있거나 PTY 가 아직 없다.
    busy: bool,
}

/// 쓸 것을 줄에 넣은 결과.
#[derive(PartialEq, Eq)]
enum Pushed {
    /// 안 넣었다: 빈 글이거나 셸이 없거나 줄이 찼다.
    Dropped,
    /// 줄만 섰다. 쓰는 이가 따로 있거나 셸이 아직 안 떴다.
    Queued,
    /// 아무도 안 쓰고 있다. 넣은 쪽이 줄을 비운다.
    Mine,
}

/// 띄울 셸.
pub struct SpawnSpec {
    pub argv: Vec<String>,
    pub cwd: Option<PathBuf>,
    pub env: Env,
}

/// 셸을 띄워 `hand` 에 넘기는 함수. 넘기기가 끝날 때까지 «띄우는 중» 이다.
pub type Spawner =
    dyn Fn(&SpawnSpec, u16, u16, &mut dyn FnMut(Shell)) -> std::io::Result<()> + Send + Sync;

/// 패널 하나. 코어·읽기 스레드·연결 스레드가 함께 쥔다.
pub struct PaneIo {
    pub id: i64,
    /// 같은 번호로 셸을 다시 띄우면 오른다 — 앞 셸의 늦은 끝을 가른다.
    pub epoch: u64,
    screen: Mutex<Screen>,
    /// 코어가 화면 잠금을 기다린다. 읽기 스레드가 비켜 준다.
    waiting: AtomicU32,
    slot: Mutex<Slot>,
    writes: Mutex<WriteQueue>,
    pipe: Mutex<Option<SyncSender<Vec<u8>>>>,
    /// 마지막 입력 시각(f64 비트).
    input_at: AtomicU64,
    /// 받은 바이트 누계.
    rx: AtomicU64,
    mouse: AtomicU8,
    /// 키보드 프로토콜(kitty 플래그 · modifyOtherKeys)이 켜져 있다. 화면 잠금 없이 묻는 값이다.
    kbd: AtomicBool,
    /// 마우스 추적·키보드 프로토콜을 켠 앱의 전경 프로세스 그룹(0 = 모름). 그 앱이 끄지 않고
    /// 죽으면 모드가 켜진 채 남는다 — 이 번호로 «사라졌나» 를 묻는다(정본 `_mouse_owner_pgid`·
    /// `_kbd_owner_pgid`).
    mouse_owner: AtomicI32,
    kbd_owner: AtomicI32,
    fresh: AtomicBool,
    modes_changed: AtomicBool,
    focus_armed: AtomicBool,
    nest: Mutex<NestScanner>,
    /// 읽기 스레드가 읽은 것을 다 넣고 끝났다.
    drained: AtomicBool,
}

impl PaneIo {
    fn build(id: i64, epoch: u64, cols: u16, rows: u16, opts: PaneOptions, slot: Slot) -> Self {
        let busy = matches!(slot, Slot::Pending(..));
        Self {
            id,
            epoch,
            screen: Mutex::new(Screen {
                pane: Pane::new(cols.into(), rows.into(), opts),
                blocks: PaneBlocks::default(),
                flood: FloodMeter::default(),
            }),
            waiting: AtomicU32::new(0),
            slot: Mutex::new(slot),
            writes: Mutex::new(WriteQueue { busy, ..WriteQueue::default() }),
            pipe: Mutex::new(None),
            input_at: AtomicU64::new((-1.0f64).to_bits()),
            rx: AtomicU64::new(0),
            mouse: AtomicU8::new(0),
            kbd: AtomicBool::new(false),
            mouse_owner: AtomicI32::new(0),
            kbd_owner: AtomicI32::new(0),
            fresh: AtomicBool::new(false),
            modes_changed: AtomicBool::new(false),
            focus_armed: AtomicBool::new(false),
            drained: AtomicBool::new(false),
            nest: Mutex::default(),
        }
    }

    /// PTY 없는 패널(콘텐츠).
    pub fn inert(id: i64, cols: u16, rows: u16, opts: PaneOptions) -> Arc<Self> {
        Arc::new(Self::build(id, 0, cols, rows, opts, Slot::Closed))
    }

    /// 셸이 끝내 안 뜨는 패널. 쓴 것은 줄만 선다.
    #[cfg(test)]
    pub fn spawning(id: i64, cols: u16, rows: u16, opts: PaneOptions) -> Arc<Self> {
        Arc::new(Self::build(id, 0, cols, rows, opts, Slot::Pending(cols, rows)))
    }

    /// 셸을 띄우고 읽기 시작한다. 곧바로 돌아온다 — 띄우기는 패널 스레드에서 일어난다.
    #[allow(clippy::too_many_arguments)]
    pub fn start(
        id: i64,
        epoch: u64,
        (cols, rows): (u16, u16),
        opts: PaneOptions,
        spec: SpawnSpec,
        spawner: Arc<Spawner>,
        sink: Arc<dyn PaneSink>,
    ) -> std::io::Result<Arc<Self>> {
        let io = Arc::new(Self::build(id, epoch, cols, rows, opts, Slot::Pending(cols, rows)));
        let me = io.clone();
        std::thread::Builder::new()
            .name(format!("pane-{id}"))
            .spawn(move || me.live(&spec, (cols, rows), &*spawner, &*sink))?;
        Ok(io)
    }

    /// 살아 있는 셸을 이어받아, `fill` 이 채운 화면 위에서 읽기 시작한다(재시작).
    #[allow(clippy::too_many_arguments)]
    pub fn adopt(
        id: i64,
        epoch: u64,
        (cols, rows): (u16, u16),
        opts: PaneOptions,
        shell: Shell,
        fill: impl FnOnce(&mut Pane),
        sink: Arc<dyn PaneSink>,
    ) -> std::io::Result<Arc<Self>> {
        let reader = shell.take_reader();
        let io = Self::build(id, epoch, cols, rows, opts, Slot::Live(shell.clone()));
        {
            let mut s = lock(&io.screen);
            fill(&mut s.pane);
            s.pane.set_host_forwards_queries(shell.forwards_queries());
            s.pane.set_host_reflows(cfg!(windows)); // ConPTY 는 제 버퍼를 다시 접는다(pytmux-1075)
            if shell.forwards_queries() {
                // 적어 둔 그림의 줄 자리가 호스트의 것과 같다는 보장이 없다(앞 서버가 크기를 바꾼 뒤
                // 셸이 아무것도 안 썼을 수 있다).
                s.pane.expect_host_cursor();
            }
            io.mouse.store(s.pane.mouse_track(), Ordering::Relaxed);
            io.kbd.store(kbd_on(&s.pane), Ordering::Relaxed);
        }
        let io = Arc::new(io);
        let me = io.clone();
        std::thread::Builder::new().name(format!("pane-{id}")).spawn(move || {
            if let Some(r) = reader {
                me.read_loop(r, &*sink);
            }
            me.finish(None, &*sink);
        })?;
        Ok(io)
    }

    fn finish(&self, error: Option<String>, sink: &dyn PaneSink) {
        self.drained.store(true, Ordering::Release);
        sink.ended(self.id, self.epoch, error);
    }

    fn live(&self, spec: &SpawnSpec, (cols, rows): (u16, u16), spawner: &Spawner, sink: &dyn PaneSink) {
        let mut reader = None;
        let mut host = None;
        let made = spawner(spec, cols, rows, &mut |pty| {
            reader = pty.take_reader();
            if let Shell::Host(p) = &pty {
                host = Some(p.clone());
            }
            {
                let mut r = self.lock_reader();
                r.pane.set_host_forwards_queries(pty.forwards_queries());
                r.pane.set_host_reflows(cfg!(windows)); // ConPTY(pytmux-1075)
            }
            let mut slot = lock(&self.slot);
            match *slot {
                Slot::Pending(c, r) => {
                    if (c, r) != (cols, rows) {
                        pty.set_winsize(r, c, None);
                    }
                    *slot = Slot::Live(pty);
                }
                // 뜨는 사이 닫혔다.
                _ => {
                    reader = None;
                    if let Some(t) = pty.begin_close(CloseKind::Terminate) {
                        t.wait(Some(Duration::from_secs(1)));
                    }
                }
            }
        });
        // 환경에는 토큰이 들 수 있어 오류 글에 넣지 않는다.
        let what = spec.argv.first().map_or("", String::as_str);
        if let Err(e) = made {
            *lock(&self.slot) = Slot::Closed;
            return self.finish(Some(format!("{what}: {e}")), sink);
        }
        self.drain_writes();
        if let Some(h) = &host {
            // 누가 질의에 답할지는 띄운 뒤에야 안다. 출력은 그동안 연결이 모아 둔다.
            let _ = h.wait_spawned(HOST_SPAWN_LIMIT);
            self.lock_reader().pane.set_host_forwards_queries(h.forwards_queries());
        }
        if let Some(r) = reader {
            self.read_loop(r, sink);
        }
        let failed = host.and_then(|h| h.spawn_error()).map(|e| format!("{what}: {e}"));
        self.finish(failed, sink);
    }

    fn read_loop(&self, mut reader: impl Read, sink: &dyn PaneSink) {
        let mut buf = vec![0u8; 64 * 1024];
        loop {
            let n = match reader.read(&mut buf) {
                Ok(0) => return,
                Ok(n) => n,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => return,
            };
            if let Some(p) = sink.perf() {
                p.read(n as u64);
            }
            for chunk in buf[..n].chunks(SLICE) {
                self.ingest(chunk, sink);
            }
        }
    }

    /// PTY 에서 온 한 조각.
    pub fn ingest(&self, chunk: &[u8], sink: &dyn PaneSink) {
        let (changes, replies, kbd_raised) = {
            let mut s = self.lock_reader();
            let had = kbd_on(&s.pane);
            let t0 = Instant::now();
            let changes = s.pane.ingest(chunk);
            if let Some(p) = sink.perf() {
                p.add(Phase::Feed, t0.elapsed(), chunk.len() as u64);
            }
            s.flood.note(chunk.len(), sink.now());
            s.settle();
            self.mouse.store(s.pane.mouse_track(), Ordering::Relaxed);
            let has = kbd_on(&s.pane);
            self.kbd.store(has, Ordering::Relaxed);
            (changes, s.pane.take_replies(), has && !had)
        };
        // 모드를 «켠» 조각에서만 그때의 전경 그룹을 주인으로 적는다(정본 `_note_mouse_owner`·
        // `_kbd_changed`). 키보드는 둘 다 꺼져 있다가 하나가 켜지는 조각이다.
        if changes.mouse_enabled {
            self.note_owner(&self.mouse_owner);
        }
        if kbd_raised {
            self.note_owner(&self.kbd_owner);
        }
        if !replies.is_empty() {
            self.write(&replies);
        }
        let nest = lock(&self.nest).feed(chunk);
        if !nest.is_empty() {
            sink.nest(self.id, self.epoch, nest);
        }
        let full = lock(&self.pipe).as_ref().is_some_and(|p| p.try_send(chunk.to_vec()).is_err());
        if full {
            *lock(&self.pipe) = None;
            sink.log("pipe_pane", "대상 명령이 출력을 안 읽거나 끝나서 pipe-pane 을 끊었다");
        }
        self.rx.fetch_add(chunk.len() as u64, Ordering::Release);
        if changes.mouse || changes.keyboard {
            self.modes_changed.store(true, Ordering::Release);
        }
        if changes.focus_armed {
            self.focus_armed.store(true, Ordering::Release);
        }
        self.fresh.store(true, Ordering::Release);
        sink.wake();
    }

    /// 읽기 스레드의 잠금. 코어가 기다리면 먼저 보낸다(표준 뮤텍스는 줄을 안 세운다).
    fn lock_reader(&self) -> MutexGuard<'_, Screen> {
        for _ in 0..200 {
            if self.waiting.load(Ordering::Acquire) == 0 {
                break;
            }
            std::thread::yield_now();
        }
        lock(&self.screen)
    }

    /// 코어의 잠금.
    pub fn screen(&self) -> MutexGuard<'_, Screen> {
        self.waiting.fetch_add(1, Ordering::AcqRel);
        let g = lock(&self.screen);
        self.waiting.fetch_sub(1, Ordering::AcqRel);
        g
    }

    // ── 쓰기 ─────────────────────────────────────────────────────────────

    /// 차례를 지켜 PTY 에 쓴다. 셸이 뜨는 중이면 줄만 선다.
    pub fn write(&self, data: &[u8]) {
        self.write_checked(data);
    }

    /// [`write`](Self::write) 와 같되 못 쓴 것을 안다. 셸이 없거나 줄이 찼거나 PTY 가 거절했으면 `false`.
    ///
    /// 셸이 뜨는 중이거나 딴 스레드가 쓰는 중이면 줄만 서고 `true` 다 — 그 끝은 여기서 알 수 없다.
    pub fn write_checked(&self, data: &[u8]) -> bool {
        match self.push_write(data) {
            Pushed::Dropped => false,
            Pushed::Queued => true,
            Pushed::Mine => self.drain_writes(),
        }
    }

    /// 큰 글은 딴 스레드가 쓴다. 차례는 [`write`](Self::write) 와 함께 지킨다.
    pub fn write_large(self: &Arc<Self>, data: &[u8]) {
        if data.len() <= INLINE_WRITE {
            return self.write(data);
        }
        if self.push_write(data) == Pushed::Mine {
            let me = self.clone();
            let thread = std::thread::Builder::new().name(format!("pane-{}-write", self.id));
            if thread.spawn(move || me.drain_writes()).is_err() {
                self.drain_writes();
            }
        }
    }

    /// 사람이 친 키. 그 뒤의 출력을 에코로 보고 flush 를 당긴다.
    pub fn type_keys(&self, data: &[u8], now: f64) {
        self.input_at.store(now.to_bits(), Ordering::Release);
        self.write(data);
    }

    /// 줄에 넣는다.
    fn push_write(&self, data: &[u8]) -> Pushed {
        if data.is_empty() || matches!(*lock(&self.slot), Slot::Closed) {
            return Pushed::Dropped;
        }
        let mut q = lock(&self.writes);
        if q.bytes + data.len() > WRITE_QUEUE_MAX {
            return Pushed::Dropped;
        }
        q.bytes += data.len();
        q.chunks.push_back(data.to_vec());
        if std::mem::replace(&mut q.busy, true) { Pushed::Queued } else { Pushed::Mine }
    }

    /// 줄을 비운다. 첫 조각을 PTY 가 받았으면 `true` — 줄이 비어 있을 때 넣은 쪽에게는 제 조각이다.
    fn drain_writes(&self) -> bool {
        let mut first = None;
        loop {
            let chunk = {
                let mut q = lock(&self.writes);
                let Some(c) = q.chunks.pop_front() else {
                    q.busy = false;
                    return first.unwrap_or(false);
                };
                q.bytes -= c.len();
                c
            };
            // 쓰는 동안 자리 잠금을 안 쥔다 — 자식이 안 읽어도 크기 바꾸기와 닫기가 된다.
            let wrote = self.shell().is_some_and(|p| p.write(&chunk).is_ok());
            first.get_or_insert(wrote);
        }
    }

    /// 떠 있는 셸.
    pub fn shell(&self) -> Option<Shell> {
        match &*lock(&self.slot) {
            Slot::Live(p) => Some(p.clone()),
            _ => None,
        }
    }

    // ── 크기 ─────────────────────────────────────────────────────────────

    /// 화면과 PTY 를 같은 크기로. 그대로면 아무것도 안 한다.
    pub fn resize(&self, cols: u16, rows: u16) {
        let mut s = self.screen();
        if (s.pane.cols(), s.pane.rows()) == (cols.into(), rows.into()) {
            return;
        }
        let px = pixels(&s.pane);
        s.pane.resize_notify(cols.into(), rows.into(), |_, _| self.set_winsize(cols, rows, px));
        s.settle();
    }

    fn set_winsize(&self, cols: u16, rows: u16, px: Option<Pixels>) {
        match &mut *lock(&self.slot) {
            Slot::Pending(c, r) => (*c, *r) = (cols, rows),
            Slot::Live(p) => {
                p.set_winsize(rows, cols, px);
            }
            Slot::Closed => {}
        }
    }

    /// 앱이 다시 그리게 크기를 흔든다. `true` 면 `gap` 초 뒤에 [`restore_size`](Self::restore_size)
    /// 를 불러야 한다.
    pub fn nudge(&self, gap: f64) -> bool {
        let Some(p) = self.shell() else { return false };
        let mut s = self.screen();
        let (c, r, px) = (s.pane.cols() as u16, s.pane.rows() as u16, pixels(&s.pane));
        if cfg!(windows) {
            s.pane.watch_repaint(gap + 1.0);
        }
        drop(s);
        p.nudge(r, c, px) == Nudge::RestoreLater
    }

    /// 지금 화면 크기로 되돌린다.
    pub fn restore_size(&self) {
        let s = self.screen();
        let (c, r, px) = (s.pane.cols() as u16, s.pane.rows() as u16, pixels(&s.pane));
        self.set_winsize(c, r, px);
    }

    /// [`restore_size`](Self::restore_size) 와 같되, 바꾼 자리를 출력 흐름에서 짚어 달라고 한다.
    /// `true` 면 그 답이 `HostEvents::resize_ack` 로 온다.
    pub fn restore_size_for_switch(&self, switch: u64) -> bool {
        let Some(p) = self.shell() else { return false };
        let s = self.screen();
        let (c, r, px) = (s.pane.cols() as u16, s.pane.rows() as u16, pixels(&s.pane));
        p.resize_for_switch(r, c, px, i64::try_from(switch).unwrap_or(-1))
    }

    // ── 죽은 앱이 남긴 모드 ───────────────────────────────────────────────
    //
    // 마우스 추적과 키보드 프로토콜은 앱이 켜고 앱이 끈다. 앱이 끄지 못하고 죽으면(SIGKILL · ssh
    // 끊김) 모드가 켜진 채 남아, 셸 프롬프트에서 마우스 보고가 글자로 박히고 Ctrl+C 가
    // `CSI 99;5 u` 로 간다. 그래서 켠 앱의 프로세스 그룹을 적어 두고 그 앱이 더는 터미널을 안
    // 읽으면 모드를 회수한다(정본 `serverio._mouse_tracking_stale`·`serverpty._kbd_stale`).
    // Windows 와 호스트의 셸은 전경 그룹을 물을 길이 없어 주인을 못 적는다 — 회수도 없다(정본과 같다).

    /// 이 패널 PTY 의 전경 프로세스 그룹. 모르면 없다.
    fn fg_group(&self) -> Option<i32> {
        #[cfg(unix)]
        if let Some(Shell::Local(p)) = self.shell() {
            return p.foreground_group();
        }
        None
    }

    fn shell_pid(&self) -> Option<i32> {
        self.pid().and_then(|p| i32::try_from(p).ok()).filter(|p| *p > 1)
    }

    /// 지금의 전경 그룹을 주인으로 적는다.
    fn note_owner(&self, owner: &AtomicI32) {
        let Some(fg) = self.fg_group() else { return };
        // 셸이 전경일 때 온 «켜기» 는 죽은 앱의 늦은 출력이기 쉽다(셸은 이 모드를 안 켠다). 그것으로
        // 이미 적은 주인을 덮으면 회수 판정이 통째로 꺼진다. 셸 없이 앱이 바로 도는 패널은 아직
        // 주인이 없어 첫 기록은 지나간다.
        if Some(fg) == self.shell_pid() && owner.load(Ordering::Relaxed) > 1 {
            return;
        }
        owner.store(fg, Ordering::Relaxed);
    }

    /// 모드를 켠 앱이 더는 터미널을 안 읽나. 모르면 거짓 — 살아 있는 앱의 모드를 빼앗지 않는다.
    fn owner_gone(&self, owner: i32) -> bool {
        if owner <= 1 {
            return false;
        }
        let fg = self.fg_group();
        if fg == Some(owner) {
            return false;
        }
        // 셸이 전경으로 돌아왔다. 죽은 앱은 셸이 거두기 전까지 좀비로 남아 그룹이 아직 «있다» —
        // 아래 물음만으로는 그 사이가 빈다. 주인이 셸 자신이면(셸 없이 도는 앱) 여기 안 걸린다.
        if fg.is_some() && fg == self.shell_pid() {
            return true;
        }
        group_gone(owner)
    }

    /// 켠 앱이 사라졌으면 마우스·포커스 추적을 끈다. 껐으면 참 — 부른 쪽이 배치를 다시 보낸다.
    pub fn reap_stale_mouse(&self) -> bool {
        if !self.mouse_on() || !self.owner_gone(self.mouse_owner.load(Ordering::Relaxed)) {
            return false;
        }
        self.screen().pane.reset_mouse_modes();
        self.mouse.store(0, Ordering::Relaxed);
        self.mouse_owner.store(0, Ordering::Relaxed);
        true
    }

    /// 켠 앱이 사라졌으면 키보드 프로토콜을 끈다(다음 키부터 레거시). 껐으면 참.
    pub fn reap_stale_kbd(&self) -> bool {
        if !self.kbd.load(Ordering::Relaxed) || !self.owner_gone(self.kbd_owner.load(Ordering::Relaxed)) {
            return false;
        }
        self.screen().pane.reset_keyboard();
        self.kbd.store(false, Ordering::Relaxed);
        self.kbd_owner.store(0, Ordering::Relaxed);
        true
    }

    /// 회수할지 살필 모드가 켜져 있나 — 켠 앱을 아는 것만이다. 주인을 모르면(Windows · pty-host · 원격)
    /// 영영 못 걷으니 그것 때문에 한가한 서버를 깨우지 않는다.
    pub fn modes_on(&self) -> bool {
        let known = |owner: &AtomicI32| owner.load(Ordering::Relaxed) > 1;
        (self.mouse_on() && known(&self.mouse_owner)) || (self.kbd.load(Ordering::Relaxed) && known(&self.kbd_owner))
    }

    /// 마우스 보고를 앱에 넘긴다. 추적을 안 켰으면 버리고, 켠 앱이 사라졌으면 버리고 회수한다 —
    /// 안 그러면 셸이 보고를 글자로 받는다(정본 `_drop_mouse_passthrough`). 회수했으면 참.
    pub fn pass_mouse(&self, data: &[u8]) -> bool {
        if !self.mouse_on() {
            return false;
        }
        if self.reap_stale_mouse() {
            return true;
        }
        self.write(data);
        false
    }

    /// 재시작 파일에 싣는 마우스 추적의 주인. 셸은 재시작을 넘어 살므로 번호도 그대로 쓴다.
    pub fn mouse_owner(&self) -> i32 {
        self.mouse_owner.load(Ordering::Relaxed)
    }

    pub fn set_mouse_owner(&self, group: i32) {
        self.mouse_owner.store(group.max(0), Ordering::Relaxed);
    }

    // ── 끝내기 ───────────────────────────────────────────────────────────

    /// 셸을 뒤에서 끝낸다. 읽기 스레드는 스스로 끝난다.
    pub fn retire(&self) {
        *lock(&self.pipe) = None;
        if let Slot::Live(p) = std::mem::replace(&mut *lock(&self.slot), Slot::Closed) {
            p.retire(RETIRE_GRACE);
        }
    }

    /// 닫기 시작하고 기다릴 표를 준다. `kind` 가 `Tree` 면 손자까지 끝낸다.
    pub fn begin_close(&self, kind: CloseKind) -> Option<CloseTicket> {
        *lock(&self.pipe) = None;
        match std::mem::replace(&mut *lock(&self.slot), Slot::Closed) {
            Slot::Live(p) => p.begin_close(kind),
            _ => None,
        }
    }

    /// 손자까지 끝낼 수 있나.
    pub fn tree_capable(&self) -> bool {
        self.shell().is_some_and(|p| p.tree_capable())
    }

    pub fn alive(&self) -> bool {
        !matches!(*lock(&self.slot), Slot::Closed)
    }

    /// 뜨는 중이면 다 뜰 때까지(`end` 까지만) 기다린다.
    pub fn wait_spawned(&self, end: Instant) {
        while matches!(*lock(&self.slot), Slot::Pending(..)) && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(5));
        }
        if let Some(Shell::Host(p)) = self.shell() {
            let _ = p.wait_spawned(end.saturating_duration_since(Instant::now()));
        }
    }

    /// 읽기가 끝나고 읽은 것이 다 화면에 들어갔나. `end` 까지 기다린다.
    pub fn wait_drained(&self, end: Instant) -> bool {
        while !self.drained.load(Ordering::Acquire) {
            if Instant::now() >= end {
                return false;
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        true
    }

    // ── 값 ───────────────────────────────────────────────────────────────

    /// 셸의 pid. 뜨는 중이거나 끝났으면 없다.
    pub fn pid(&self) -> Option<u32> {
        self.shell()?.pid()
    }

    /// master fd 로 줄 규율을 묻는다. 묻는 동안 PTY 는 안 닫힌다.
    #[cfg(unix)]
    pub fn with_master<R>(&self, f: impl FnOnce(i32) -> R) -> Option<R> {
        // 호스트의 셸은 fd 가 이쪽에 없다.
        let Shell::Local(p) = self.shell()? else { return None };
        p.inherit_master(false).ok().map(f)
    }

    pub fn foreground(&self) -> Option<String> {
        self.shell()?.foreground_command()
    }

    pub fn input_at(&self) -> f64 {
        f64::from_bits(self.input_at.load(Ordering::Acquire))
    }

    pub fn rx_bytes(&self) -> u64 {
        self.rx.load(Ordering::Acquire)
    }

    pub fn mouse_on(&self) -> bool {
        self.mouse.load(Ordering::Relaxed) > 0
    }

    /// 지난번에 물은 뒤 출력이 왔나.
    pub fn take_fresh(&self) -> bool {
        self.fresh.swap(false, Ordering::AcqRel)
    }

    pub fn take_modes_changed(&self) -> bool {
        self.modes_changed.swap(false, Ordering::AcqRel)
    }

    pub fn take_focus_armed(&self) -> bool {
        self.focus_armed.swap(false, Ordering::AcqRel)
    }

    /// 출력을 베껴 보낼 곳. `None` 이면 끊는다.
    pub fn set_pipe(&self, to: Option<SyncSender<Vec<u8>>>) {
        *lock(&self.pipe) = to;
    }
}

/// 그 프로세스 그룹이 통째로 사라졌나. 물을 길이 없으면 거짓이다.
#[cfg(unix)]
fn group_gone(group: i32) -> bool {
    pty::signal::group_gone(group)
}

#[cfg(not(unix))]
fn group_gone(_group: i32) -> bool {
    false
}

/// 키보드 프로토콜이 켜져 있나: kitty 플래그나 modifyOtherKeys.
fn kbd_on(p: &Pane) -> bool {
    p.kbd_flags() != 0 || p.mod_other_keys() != 0
}

fn pixels(p: &Pane) -> Option<Pixels> {
    p.winsize_pixels().map(|(w, h)| (w.min(0xffff) as u16, h.min(0xffff) as u16))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Quiet;

    impl PaneSink for Quiet {
        fn wake(&self) {}
        fn ended(&self, _: i64, _: u64, _: Option<String>) {}
        fn now(&self) -> f64 {
            0.0
        }
        fn log(&self, _: &str, _: &str) {}
    }

    /// PTY 에 닿지 못한 쓰기는 `false` 다: 셸 없는 패널, 그리고 산 줄 알았는데 PTY 가 닫힌 패널.
    #[test]
    fn a_write_that_did_not_reach_the_pty_says_so() {
        let opts = PaneOptions::default;
        assert!(!PaneIo::inert(1, 20, 5, opts()).write_checked(b"\x07"), "셸 없는 패널");
        assert!(PaneIo::spawning(2, 20, 5, opts()).write_checked(b"\x07"), "뜨는 중이면 줄을 선다");

        let argv: &[&str] = if cfg!(windows) { &["cmd.exe", "/d"] } else { &["/bin/sh"] };
        let argv: Vec<String> = argv.iter().map(|s| (*s).to_owned()).collect();
        let pty = pty::spawn(&argv, 20, 5, None, None).unwrap();
        let shell = Shell::Local(pty.clone());
        let io = PaneIo::adopt(3, 0, (20, 5), opts(), shell, |_| {}, Arc::new(Quiet)).unwrap();
        assert!(io.write_checked(b"\r"), "산 셸");
        // 읽기 스레드가 끝을 알리기 전의 틈: 패널은 아직 셸이 있다고 안다.
        let _closing = pty.begin_close(CloseKind::Terminate);
        assert!(io.alive(), "패널이 먼저 알았으면 재는 것이 다르다");
        assert!(!io.write_checked(b"\x07"), "닫힌 PTY");
        io.retire();
    }
}
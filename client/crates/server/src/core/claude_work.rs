//! Claude 기능의 느린 일. 코어 스레드는 결과만 [`Report`] 로 받는다.
//!
//! - `claude-scan` — 화면을 짧게 잠가 베낀 뒤 규칙을 돌린다(상태 판독 · 턴 블록)
//! - `claude-io` — 파일과 프로세스를 본다(세션 기록 · 폴더 · 셸로 돌아왔나)
//! - 오래 걸리는 한 번짜리(세션 목록 · 턴 판 · 사용량 API)는 [`once`] 가 제 스레드에서 한다

use std::collections::{BTreeSet, HashMap};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Instant, SystemTime};

use serde_json::Value;
use vt::pane::Pane;

use super::state::{CoreHandle, Event};
use crate::cmd::ClientId;
use crate::cmd::options::NameRule;
use crate::features::claude::fullscreen::Off;
use crate::features::claude::promptblocks::{self, Input, Row};
use crate::features::claude::scan::{Facts, Snap};
use crate::features::claude::state::{State, busy_signal};
use crate::features::claude::turns::TurnFile;
use crate::features::claude::turnspanel::{Found, read_tail, signature};
use crate::features::claude::usageapi::UsageError;
use crate::features::claude::{namesync, transcript};
use crate::diag::perf::Phase;
use crate::pipeline::PaneIo;
use crate::tree::PaneId;

/// 잠금 하나를 쥐고 베끼는 스크롤백 줄 수.
const CHUNK: usize = 512;
/// 출력이 계속 밀려들면 이만큼 따라간 뒤 한 번에 읽는다.
const CHASE: usize = 1024;
/// 기록 파일을 다시 찾기까지의 조회 수(찾았을 때 · 못 찾았을 때).
const LOOKUPS: (u32, u32) = (60, 4);

/// 패널의 한 세대. 결과가 늦게 와도 새 셸에 붙지 않게 가른다.
pub type Key = (PaneId, u64);

pub struct Live {
    pub key: Key,
    pub io: Arc<PaneIo>,
    pub seq: u64,
    /// 작업 신호가 이 값이면 다 읽지 않는다.
    pub peek: Option<bool>,
}

/// 블록이 달라질 수 있는 재료의 표지. 같으면 다시 안 짓는다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sign {
    pub seq: u64,
    pub claude: Option<State>,
    pub anchors: u64,
    pub history: Option<i64>,
    pub size: (usize, usize),
    pub latch: bool,
}

/// `/clear` 자리. 행은 «밀려난 행까지 센» 번호라 스크롤백이 흘러도 그대로다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Clear {
    pub rows: BTreeSet<i64>,
    pub after: Option<i64>,
    /// 지금 화면의 마지막 턴을 새 자리로 삼는다.
    pub latch: bool,
}

pub struct BlockJob {
    pub key: Key,
    pub io: Arc<PaneIo>,
    pub sign: Sign,
    pub prompts: Option<Arc<Vec<String>>>,
    pub history: Vec<(String, i64)>,
    pub clear: Clear,
}

pub struct Blocks {
    pub key: Key,
    pub sign: Sign,
    pub wire: Option<Vec<Value>>,
    pub clear: Clear,
    /// 짓는 데 든 시간(초).
    pub cost: f64,
}

pub enum ScanJob {
    Screens(Vec<Live>),
    Blocks(Box<BlockJob>),
    Forget(PaneId),
}

pub enum IoJob {
    /// 기록 파일을 찾고 이어 읽는다. `generation` 이 바뀌면 처음부터 찾는다.
    Anchor { key: Key, pid: Option<u32>, generation: u64, tail: bool },
    Name { key: Key, pid: Option<u32>, rules: Vec<NameRule> },
    Exited { key: Key, io: Arc<PaneIo> },
    Forget(PaneId),
}

pub struct Anchor {
    pub key: Key,
    pub generation: u64,
    pub path: Option<PathBuf>,
    pub prompts: Option<Arc<Vec<String>>>,
    /// 꼬리가 바뀌었을 때만 있다.
    pub tail: Option<String>,
}

pub struct TurnsDone {
    pub client: ClientId,
    pub ticket: u64,
    pub found: Found,
}

pub enum Report {
    /// `(패널, 판, 읽은 것)`. 미리 보기에서 신호가 그대로였으면 `None` 이다.
    Screens(Vec<(Key, u64, Option<Box<Facts>>)>),
    Blocks(Box<Blocks>),
    /// 스캔 스레드가 한 일을 잃었다(패닉). 까닭은 패닉 훅이 적었다.
    Lost { blocks: bool },
    Anchor(Anchor),
    Name { key: Key, cwd: Option<String>, keyword: Option<String>, named: bool },
    Exited { key: Key, gone: bool },
    /// 부르지 않기로 했으면 `None`.
    Usage(Option<Result<Value, UsageError>>),
    Fullscreen(Off),
    Sessions { client: ClientId, found: Vec<Value>, token: Option<Option<Value>> },
    Turns(TurnsDone),
    /// 다 지은 회신.
    Reply(ClientId, Value),
}

// ── 화면 베끼기 ──────────────────────────────────────────────────────────

/// 라이브 화면. 스크롤한 자리와 상관없다.
pub fn snap(p: &Pane) -> Snap {
    let s = p.screen();
    let last = s.columns().saturating_sub(1);
    let mut out = Snap { cursor_y: s.cursor().y, ..Snap::default() };
    for y in 0..s.lines() {
        let Some(r) = s.row(y) else { break };
        out.lines.push(r.text(0, last));
        if y + 1 < s.lines() && r.wrapped() && !r.cell(last).0.is_blank() {
            out.wrap.push(y);
        }
    }
    out
}

fn row(p: &Pane, i: usize) -> Row {
    let last = p.cols().saturating_sub(1);
    p.screen().abs_row(i).map_or_else(Row::default, |r| Row {
        text: r.text(0, last),
        wrapped: r.wrapped(),
        ends_with_space: r.is_written(last) && r.cell(last).0.is_blank(),
    })
}

/// 스크롤백의 사본. 새로 밀려 올라온 줄만 보탠다.
#[derive(Default)]
struct Rows {
    epoch: u64,
    cols: usize,
    dropped: u64,
    rows: Vec<Row>,
}

struct Shot {
    base: usize,
    cursor: Option<usize>,
    /// 줄 번호를 이어 갈 수 없게 됐다(폭이 바뀌었거나 스크롤백을 비웠다).
    moved: bool,
}

impl Rows {
    /// 스크롤백과 화면을 `self.rows` 에 맞춘다. 부른 뒤 [`Self::trim`] 으로 화면을 도로 뗀다.
    fn sync(&mut self, epoch: u64, io: &PaneIo) -> Shot {
        let mut moved = false;
        for round in 0.. {
            let s = io.screen();
            let p = &s.pane;
            let (len, dropped) = p.screen().history().map_or((0, 0), |h| (h.len(), h.dropped()));
            if p.alt_active() {
                // 대체 화면에는 스크롤백이 없다. 사본은 돌아올 때 다시 짓는다.
                self.rows.clear();
                (self.dropped, self.cols) = (0, 0);
            } else if self.epoch != epoch || self.cols != p.cols() || dropped < self.dropped {
                moved |= self.cols != 0;
                self.rows.clear();
                (self.epoch, self.cols, self.dropped) = (epoch, p.cols(), dropped);
            }
            let gone = usize::try_from(dropped - self.dropped).unwrap_or(usize::MAX);
            self.rows.drain(..gone.min(self.rows.len()));
            self.dropped = dropped;
            let n = self.rows.len();
            if n > len || (n > 0 && self.rows[n - 1] != row(p, n - 1)) {
                self.rows.clear();
                moved = true;
            }
            let from = self.rows.len();
            let to = if round < CHASE { len.min(from + CHUNK) } else { len };
            self.rows.extend((from..to).map(|i| row(p, i)));
            if to < len {
                drop(s);
                std::thread::yield_now();
                continue;
            }
            self.rows.extend((len..len + p.rows()).map(|i| row(p, i)));
            let c = p.screen().cursor();
            return Shot { base: len, cursor: (!c.hidden).then_some(len + c.y), moved };
        }
        unreachable!("반복은 끝까지 읽어야 끝난다")
    }

    fn trim(&mut self, base: usize) {
        self.rows.truncate(base);
    }
}

fn blocks(j: BlockJob, cache: &mut HashMap<PaneId, Rows>) -> Blocks {
    let t = Instant::now();
    let rows = cache.entry(j.key.0).or_default();
    let shot = rows.sync(j.key.1, &j.io);
    let origin = i64::try_from(rows.dropped).unwrap_or(i64::MAX);
    let mut clear = j.clear;
    if shot.moved {
        clear = Clear { latch: clear.latch, ..Clear::default() };
    }
    let none = BTreeSet::new();
    let mut input = Input {
        rows: &rows.rows,
        base: shot.base,
        cursor_row: shot.cursor,
        claude: j.sign.claude,
        prompts: None,
        clear_rows: &none,
        history: &j.history,
    };
    if std::mem::take(&mut clear.latch) {
        // 기록이 늦더라도 이미 그려진 행은 기준 앞에 둔다.
        let last = promptblocks::starts(&input).last().copied();
        clear.after = Some(last.map_or(origin - 1, |r| origin + r as i64));
    }
    input.prompts = j.prompts.as_deref().map(Vec::as_slice);
    let mut marked = BTreeSet::new();
    if clear.after.is_some() || !clear.rows.is_empty() {
        let starts = promptblocks::starts(&input);
        if let Some(after) = clear.after {
            let after = usize::try_from(after - origin).ok();
            if let Some(row) = promptblocks::clear_target(&starts, after) {
                clear.rows.insert(origin + row as i64);
                clear.after = None;
            }
        }
        marked = starts.into_iter().filter(|r| clear.rows.contains(&(origin + *r as i64))).collect();
        clear.rows = marked.iter().map(|r| origin + *r as i64).collect();
    }
    input.clear_rows = &marked;
    let wire = promptblocks::wire(&input);
    rows.trim(shot.base);
    Blocks { key: j.key, sign: j.sign, wire, clear, cost: t.elapsed().as_secs_f64() }
}

fn screens(items: Vec<Live>) -> Report {
    let read = |l: Live| {
        let snap = snap(&l.io.screen().pane);
        let same = l.peek.is_some_and(|b| busy_signal(&snap.lines.join("\n")) == b);
        (l.key, l.seq, (!same).then(|| Box::new(Facts::read(&snap))))
    };
    Report::Screens(items.into_iter().map(read).collect())
}

pub fn scanner(core: CoreHandle) -> std::io::Result<Sender<ScanJob>> {
    let (tx, rx) = channel();
    std::thread::Builder::new().name("claude-scan".into()).spawn(move || {
        let mut cache = HashMap::new();
        for job in rx {
            let is_blocks = matches!(job, ScanJob::Blocks(_));
            let made = catch_unwind(AssertUnwindSafe(|| match job {
                ScanJob::Screens(items) => Some(core.perf().time(Phase::Scan, || screens(items))),
                ScanJob::Blocks(j) => Some(Report::Blocks(Box::new(blocks(*j, &mut cache)))),
                ScanJob::Forget(p) => {
                    cache.remove(&p);
                    None
                }
            }));
            if let Some(r) = made.unwrap_or(Some(Report::Lost { blocks: is_blocks })) {
                core.send(Event::Claude(r));
            }
        }
    })?;
    Ok(tx)
}

// ── 파일과 프로세스 ──────────────────────────────────────────────────────

pub fn cwd_of(pid: Option<u32>) -> Option<String> {
    Some(pty::proc::process_cwd(pid?)?.to_string_lossy().into_owned())
}

pub fn projects() -> Option<PathBuf> {
    transcript::projects_dir()
}

/// 패널 하나의 기록 파일.
#[derive(Default)]
struct Watched {
    epoch: u64,
    generation: u64,
    left: u32,
    file: Option<TurnFile>,
    prompts: Option<Vec<String>>,
    sent: Option<Arc<Vec<String>>>,
    tail: Option<(u64, SystemTime)>,
}

impl Watched {
    fn look(&mut self, key: Key, pid: Option<u32>, generation: u64, tail: bool) -> Anchor {
        if (self.epoch, self.generation) != (key.1, generation) {
            *self = Watched { epoch: key.1, generation, ..Watched::default() };
        }
        if self.left == 0 {
            let root = projects();
            let found = root.and_then(|r| {
                let opened = pid.map(|p| transcript::opened_by_claude(p, &r)).unwrap_or_default();
                transcript::find_transcript(&opened, &cwd_of(pid).unwrap_or_default(), &r)
            });
            self.left = if found.is_some() { LOOKUPS.0 } else { LOOKUPS.1 };
            if found.as_deref() != self.file.as_ref().map(TurnFile::path) {
                (self.file, self.prompts, self.tail) = (found.map(TurnFile::new), None, None);
            }
        } else {
            self.left -= 1;
        }
        let mut text = None;
        if let Some(f) = &mut self.file {
            self.prompts = f.refresh_prompts(self.prompts.take());
            let now = signature(f.path()).filter(|_| tail);
            if now.is_some() && now != self.tail {
                text = read_tail(f.path());
                self.tail = now;
            }
        }
        if self.sent.as_deref() != self.prompts.as_ref() {
            self.sent = self.prompts.clone().map(Arc::new);
        }
        Anchor {
            key,
            generation,
            path: self.file.as_ref().map(|f| f.path().to_owned()),
            prompts: self.sent.clone(),
            tail: text,
        }
    }
}

fn name(key: Key, pid: Option<u32>, rules: &[NameRule]) -> Report {
    let cwd = cwd_of(pid);
    let here = cwd.as_deref().unwrap_or_default();
    let keyword = namesync::keyword(rules, here, &namesync::host(), namesync::os());
    let named = keyword.is_some() && {
        let root = projects();
        let dir = root.as_deref().and_then(std::path::Path::parent).map(|d| d.join("sessions"));
        dir.is_some_and(|d| namesync::named(here, &d, pty::proc::is_alive))
    };
    Report::Name { key, cwd, keyword, named }
}

/// 셸 이름만 남았나. 전경 이름이 아직 옛것일 수 있어 자식도 함께 본다.
fn returned(io: &PaneIo) -> bool {
    let shell = io.foreground().is_some_and(|f| pty::shell::is_shell_name(&f));
    let names = io.pid().and_then(pty::proc::tree_command_names);
    shell && names.is_some_and(|n| !n.iter().any(|c| c.to_lowercase().contains("claude")))
}

fn files(core: &CoreHandle, rx: &Receiver<IoJob>) {
    let mut watched: HashMap<PaneId, Watched> = HashMap::new();
    for job in rx {
        let made = catch_unwind(AssertUnwindSafe(|| match job {
            IoJob::Anchor { key, pid, generation, tail } => {
                let w = watched.entry(key.0).or_default();
                Some(Report::Anchor(w.look(key, pid, generation, tail)))
            }
            IoJob::Name { key, pid, rules } => Some(name(key, pid, &rules)),
            IoJob::Exited { key, io } => Some(Report::Exited { key, gone: returned(&io) }),
            IoJob::Forget(p) => {
                watched.remove(&p);
                None
            }
        }));
        if let Ok(Some(r)) = made {
            core.send(Event::Claude(r));
        }
    }
}

pub fn filer(core: CoreHandle) -> std::io::Result<Sender<IoJob>> {
    let (tx, rx) = channel();
    std::thread::Builder::new().name("claude-io".into()).spawn(move || files(&core, &rx))?;
    Ok(tx)
}

/// 한 번짜리 일. 스레드를 못 띄우면 조용히 안 한다 — 다음 요청이 다시 부른다.
pub fn once(core: &CoreHandle, name: &str, work: impl FnOnce() -> Option<Report> + Send + 'static) {
    let to = core.clone();
    let run = move || {
        if let Some(r) = work() {
            to.send(Event::Claude(r));
        }
    };
    if let Err(e) = std::thread::Builder::new().name(name.into()).spawn(run) {
        core.log(name, &e.to_string());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use vt::pane::PaneOptions;

    fn feed(io: &PaneIo, text: &str) {
        io.screen().pane.feed(text.as_bytes());
    }

    fn job(io: &Arc<PaneIo>, clear: Clear) -> BlockJob {
        let sign = Sign {
            seq: 0,
            claude: Some(State::Idle),
            anchors: 0,
            history: None,
            size: (30, 6),
            latch: clear.latch,
        };
        BlockJob { key: (1, 1), io: io.clone(), sign, prompts: None, history: Vec::new(), clear }
    }

    fn starts(b: &Blocks) -> Vec<(u64, bool)> {
        let rows = b.wire.as_deref().unwrap_or_default().iter();
        rows.map(|v| (v["start"].as_u64().unwrap(), v["clear_before"] == true)).collect()
    }

    /// 이어 붙인 사본으로 지은 블록이 처음부터 다시 베낀 것과 같다 — 스크롤백이 넘쳐 흘러도.
    #[test]
    fn the_growing_copy_matches_a_fresh_one() {
        let opts = PaneOptions { history_limit: Some(100), ..PaneOptions::default() };
        let io = PaneIo::inert(1, 30, 6, opts);
        let mut cache = HashMap::new();
        for i in 0..40 {
            feed(&io, &format!("> ask {i}\r\n\r\n⏺ answer {i}\r\n\r\n"));
            let kept = blocks(job(&io, Clear::default()), &mut cache);
            let fresh = blocks(job(&io, Clear::default()), &mut HashMap::new());
            assert_eq!(kept.wire, fresh.wire, "{i}");
            assert!(kept.wire.is_some());
        }
        assert!(cache[&1].dropped > 0 && cache[&1].rows.len() == 100);
        io.screen().pane.clear_history();
        feed(&io, "> again\r\n");
        let b = blocks(job(&io, Clear::default()), &mut cache);
        assert_eq!(b.wire, blocks(job(&io, Clear::default()), &mut HashMap::new()).wire);
    }

    #[test]
    fn the_turn_after_a_clear_stays_marked_while_lines_scroll_away() {
        let opts = PaneOptions { history_limit: Some(100), ..PaneOptions::default() };
        let io = PaneIo::inert(1, 30, 6, opts);
        let mut cache = HashMap::new();
        feed(&io, "> old\r\n\r\n⏺ a\r\n\r\n");
        let b = blocks(job(&io, Clear { latch: true, ..Clear::default() }), &mut cache);
        assert_eq!((starts(&b), b.clear.after), (vec![(0, false)], Some(0)));
        feed(&io, "> new\r\n\r\n⏺ b\r\n\r\n> later\r\n\r\n");
        let b = blocks(job(&io, b.clear), &mut cache);
        assert_eq!(starts(&b), [(0, false), (4, true), (8, false)]);
        feed(&io, &"x\r\n".repeat(96));
        let b = blocks(job(&io, b.clear), &mut cache);
        assert_eq!(starts(&b), [(3, true), (7, false)], "{:?}", cache[&1].dropped);
    }
}

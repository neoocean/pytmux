//! 재부팅 뒤 Claude 세션과 그 탭 배치를 되살리는 장부(정본 `claude/sessionrestore` · pytmux-974).
//!
//! 어느 패널에서 어느 세션이 도는지를 적어 두었다가, 셸까지 사라진 채 새로 뜬 서버가 그 탭들을 세우고
//! `claude --resume` 를 친다. 여기는 판단과 파일이고 배선은 `core::claude_restore` 다.

use std::cell::OnceCell;
use std::collections::{HashMap, HashSet};
use std::ffi::OsString;
use std::io::{self, BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime};

use serde_json::{Map, Value, json};

use super::{resume, transcript};
use crate::cmd::control::shlex_split;
use crate::persist;

/// 장부를 고치는 간격(초).
pub const INTERVAL: f64 = 5.0;
/// 안 보이는 Claude 를 잊기까지(초).
const MISSING_GRACE: f64 = 90.0;
/// 되살린 세션이 뜨기를 기다리는 시간(초).
const CONFIRM_GRACE: f64 = 600.0;
/// 되살릴 것을 읽는 시한. 접속 게이트보다 짧아야 한다.
pub const PREPARE_LIMIT: Duration = Duration::from_secs(15);
/// 마지막 입력이 이 안(초)이면 사용자가 끝낸 셸이다.
pub const EXIT_INPUT_WINDOW: f64 = 3.0;
const RECORD_CACHE: usize = 256;
const CWD_HEAD: usize = 256 * 1024;
const DEPTH: usize = 128;

// ── 장부의 모양 ──────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Claude {
    pub id: String,
    pub cwd: Option<String>,
    /// 다시 물려줄 옵션.
    pub args: Vec<String>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Leaf {
    pub key: Option<String>,
    pub title: String,
    pub cwd: Option<String>,
    pub claude: Option<Claude>,
    /// 살아 있는 패널의 셸. 파일에는 안 적는다.
    pub pid: Option<u32>,
    /// pty-host 의 셸이다. 파일에는 안 적는다.
    pub hosted: bool,
    /// 되살릴 때 셸이 시작할 자리. 파일에는 안 적는다.
    pub start: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Node {
    Split { orient: String, ratio: f64, a: Box<Node>, b: Box<Node> },
    Pane(Leaf),
}

#[derive(Debug, Clone, PartialEq)]
pub struct TabRec {
    pub name: String,
    pub auto_rename: bool,
    pub pinned: bool,
    pub root: Node,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SessionRec {
    pub name: String,
    pub active: usize,
    pub tabs: Vec<TabRec>,
}

fn path(v: &Value) -> Option<String> {
    v.as_str().filter(|s| !s.is_empty() && !s.contains('\0')).map(str::to_owned)
}

impl Node {
    fn split(orient: &str, ratio: f64, a: Option<Node>, b: Option<Node>) -> Option<Node> {
        match (a, b) {
            (Some(a), Some(b)) => Some(Node::Split { orient: orient.into(), ratio, a: a.into(), b: b.into() }),
            (one, None) | (None, one) => one,
        }
    }

    pub fn leaves(&self) -> Vec<&Leaf> {
        match self {
            Node::Pane(l) => vec![l],
            Node::Split { a, b, .. } => [a.leaves(), b.leaves()].concat(),
        }
    }

    /// 잎을 바꾸거나 뺀다. 한쪽이 비면 접는다.
    fn map(&self, f: &mut dyn FnMut(&Leaf) -> Option<Leaf>) -> Option<Node> {
        match self {
            Node::Pane(l) => f(l).map(Node::Pane),
            Node::Split { orient, ratio, a, b } => {
                let a = a.map(f);
                Node::split(orient, *ratio, a, b.map(f))
            }
        }
    }

    fn keep(&self, want: &dyn Fn(&str) -> bool) -> Option<Node> {
        self.map(&mut |l| want(l.id()).then(|| l.clone()))
    }

    fn has(&self, want: &dyn Fn(&str) -> bool) -> bool {
        self.leaves().iter().any(|l| want(l.id()))
    }

    pub fn has_claude(&self) -> bool {
        self.leaves().iter().any(|l| l.claude.is_some())
    }

    /// 살아 있는 창에서. `v` 는 `tree::export_layout_node` 의 값이고 제목 자리에 패널 번호가 있다.
    pub fn live(v: &Value, leaf: &mut dyn FnMut(&str) -> Leaf) -> Option<Node> {
        if v["type"] == "split" {
            let a = Self::live(&v["a"], leaf);
            let ratio = v["ratio"].as_f64().unwrap_or(0.5);
            return Self::split(v["orient"].as_str()?, ratio, a, Self::live(&v["b"], leaf));
        }
        v.get("content").is_none().then(|| Node::Pane(leaf(v["title"].as_str().unwrap_or_default())))
    }

    /// 파일에서. 모양이 틀리면 그 탭을 버린다.
    fn parse(v: &Value, depth: usize) -> Option<Node> {
        if depth >= DEPTH {
            return None;
        }
        if v["type"] == "split" {
            let orient = v["orient"].as_str().filter(|o| matches!(*o, "lr" | "tb"))?;
            let ratio = v["ratio"].as_f64().filter(|r| *r > 0.0 && *r < 1.0)?;
            let (a, b) = (Self::parse(&v["a"], depth + 1)?, Self::parse(&v["b"], depth + 1)?);
            return Some(Node::Split { orient: orient.into(), ratio, a: a.into(), b: b.into() });
        }
        if v["type"] != "pane" || v.get("content").is_some() {
            return None;
        }
        let claude = v["claude"].as_object().and_then(|c| {
            Some(Claude {
                id: resume::session_id(c.get("id")?)?,
                cwd: c.get("cwd").and_then(path),
                args: resume::keep_args(c.get("args").unwrap_or(&Value::Null)),
            })
        });
        Some(Node::Pane(Leaf {
            key: resume::session_id(&v["key"]),
            title: v["title"].as_str().unwrap_or("shell").into(),
            cwd: path(&v["cwd"]),
            claude,
            ..Leaf::default()
        }))
    }

    pub fn to_json(&self) -> Value {
        match self {
            Node::Split { orient, ratio, a, b } => {
                json!({"type": "split", "orient": orient, "ratio": ratio, "a": a.to_json(), "b": b.to_json()})
            }
            Node::Pane(l) => {
                let mut m = Map::new();
                m.insert("type".into(), "pane".into());
                m.insert("title".into(), l.title.as_str().into());
                m.insert("cwd".into(), json!(l.cwd));
                m.insert("key".into(), json!(l.key));
                if let Some(c) = &l.claude {
                    m.insert("claude".into(), json!({"id": c.id, "cwd": c.cwd, "args": c.args}));
                }
                Value::Object(m)
            }
        }
    }
}

impl Leaf {
    fn id(&self) -> &str {
        self.key.as_deref().unwrap_or_default()
    }
}

/// 장부 파일의 내용. 못 믿을 칸은 버리고 Claude 가 든 탭만 남긴다.
pub fn parse(v: &Value) -> Option<Vec<SessionRec>> {
    if v["version"].as_i64() != Some(1) {
        return None;
    }
    let mut out = Vec::new();
    for s in v["sessions"].as_array()? {
        let Some(name) = s["name"].as_str().filter(|n| !n.is_empty()) else { continue };
        let Some(tabs) = s["tabs"].as_array() else { continue };
        let (mut kept, mut active) = (Vec::new(), 0);
        for (i, t) in tabs.iter().enumerate() {
            let Some(tab) = t["name"].as_str() else { continue };
            let Some(root) = Node::parse(&t["root"], 0).filter(Node::has_claude) else { continue };
            if s["active_index"].as_u64() == Some(i as u64) {
                active = kept.len();
            }
            kept.push(TabRec {
                name: tab.into(),
                auto_rename: t["auto_rename"] == true,
                pinned: t["pinned"] == true,
                root,
            });
        }
        if !kept.is_empty() {
            out.push(SessionRec { name: name.into(), active, tabs: kept });
        }
    }
    Some(out)
}

pub fn to_json(sessions: &[SessionRec]) -> Value {
    let tab = |t: &TabRec| {
        json!({"name": t.name, "auto_rename": t.auto_rename, "pinned": t.pinned, "root": t.root.to_json()})
    };
    let rows: Vec<Value> = sessions
        .iter()
        .map(|s| json!({"name": s.name, "active_index": s.active, "tabs": s.tabs.iter().map(tab).collect::<Vec<_>>()}))
        .collect();
    json!({"version": 1, "sessions": rows})
}

/// 장부 파일과 그 백업. 쓰는 스레드 하나만 갖는다.
pub struct Ledger {
    path: PathBuf,
    backup: PathBuf,
}

impl Ledger {
    pub fn new(path: PathBuf) -> Self {
        let mut backup: OsString = path.clone().into();
        backup.push(".bak");
        Self { path, backup: backup.into() }
    }

    fn read_at(path: &Path) -> Option<(Vec<SessionRec>, Vec<u8>)> {
        let raw = std::fs::read(path).ok()?;
        Some((parse(&persist::json::parse(&raw)?)?, raw))
    }

    pub fn read(&self) -> Option<Vec<SessionRec>> {
        Self::read_at(&self.path).or_else(|| Self::read_at(&self.backup)).map(|r| r.0)
    }

    /// `stop` 이 서면 그만두고 false. `forget` 이면 백업도 새 내용으로 덮는다 — 사용자가 닫은 패널이
    /// 본 파일이 깨졌을 때 되살아나지 않게.
    pub fn write(&self, data: &[SessionRec], forget: bool, stop: &AtomicBool) -> io::Result<bool> {
        let stopped = || stop.load(Ordering::Acquire);
        if stopped() {
            return Ok(false);
        }
        let old = Self::read_at(&self.path);
        let same = old.as_ref().is_some_and(|o| o.0 == data);
        if (same && !forget) || (old.is_none() && data.is_empty() && self.read().is_none()) {
            return Ok(true);
        }
        let new = persist::json::dumps(&to_json(data)).into_bytes();
        let save = |to: &Path, bytes: &[u8]| {
            if stopped() {
                return Ok(false);
            }
            crate::ipc::publish::write_private_durable(to, bytes).map(|()| true)
        };
        let backup = if forget { Some(&new) } else { old.as_ref().map(|o| &o.1) };
        if let Some(b) = backup
            && !save(&self.backup, b)?
        {
            return Ok(false);
        }
        if same { Ok(true) } else { save(&self.path, &new) }
    }

    /// 백업을 먼저 지운다. 거꾸로 하면 중간에 끝났을 때 닫은 세션이 백업에서 살아난다.
    pub fn clear(&self) -> io::Result<()> {
        for p in [&self.backup, &self.path] {
            match std::fs::remove_file(p) {
                Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
                _ => {}
            }
        }
        Ok(())
    }
}

// ── 도는 세션 찾기 ───────────────────────────────────────────────────────

/// 프로세스에 묻는 것. 시험은 가짜를 준다.
pub trait World {
    /// 자식 → 부모.
    fn parents(&self) -> Option<HashMap<u32, u32>>;
    fn alive(&self, pid: u32) -> bool;
    /// 세션 파일의 `procStart` 와 견줄 시작 시각.
    fn birth(&self, pid: u32) -> Option<String>;
    fn argv(&self, pid: u32) -> Vec<String>;
    /// `ps` 가 보여 주는 명령줄 한 줄. `argv` 를 못 읽은 프로세스에만 묻는다.
    fn command_line(&self, pid: u32) -> Option<String>;
    fn cwd(&self, pid: u32) -> Option<String>;
}

pub struct Os;

impl World for Os {
    fn parents(&self) -> Option<HashMap<u32, u32>> {
        Some(pty::proc::ProcessTable::snapshot()?.rows().map(|(pid, parent, _)| (pid, parent)).collect())
    }

    fn alive(&self, pid: u32) -> bool {
        pty::proc::is_alive(pid)
    }

    fn birth(&self, pid: u32) -> Option<String> {
        // Claude 가 적는 값과 같은 단위인 것은 Windows 뿐이다.
        let found = if cfg!(windows) { pty::proc::process_identity(pid) } else { None };
        found.map(|i| i.started.to_string())
    }

    fn argv(&self, pid: u32) -> Vec<String> {
        pty::proc::process_argv(pid).unwrap_or_default()
    }

    fn command_line(&self, pid: u32) -> Option<String> {
        pty::proc::shown_command_line(pid)
    }

    fn cwd(&self, pid: u32) -> Option<String> {
        Some(pty::proc::process_cwd(pid)?.to_string_lossy().into_owned())
    }
}

/// 이 명령줄이 Claude 인가.
pub fn is_claude(argv: &[String]) -> bool {
    let Some(exe) = argv.first().map(|a| a.replace('\\', "/").to_lowercase()) else { return false };
    let name = exe.rsplit('/').next().unwrap_or_default();
    if matches!(name, "claude" | "claude.exe") {
        return true;
    }
    let parts: Vec<&str> = name.split('.').collect();
    let version = parts.len() == 3
        && parts.iter().all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
        && exe.strip_suffix(name).is_some_and(|d| d.ends_with("/claude/versions/"));
    let script = || argv.get(1).is_some_and(|a| a.replace('\\', "/").to_lowercase().contains("/claude-code/"));
    version || (matches!(name, "node" | "node.exe" | "bun" | "bun.exe") && script())
}

/// 이 프로세스가 Claude 인가(정본 `_command_is_claude`). 인자를 못 읽었으면 `line` 이 주는 한 줄을
/// 셸처럼 낱말로 갈라 본다 — 따옴표가 틀린 줄은 Claude 가 아니다.
pub fn command_is_claude(argv: &[String], line: impl FnOnce() -> Option<String>) -> bool {
    is_claude(argv) || (argv.is_empty() && line().and_then(|l| shlex_split(&l)).is_some_and(|a| is_claude(&a)))
}

/// (pid, 시작 시각의 글 둘). 같은 pid 를 다른 프로세스가 다시 써도 갈린다.
type Identity = (u32, String, String);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Live {
    who: Identity,
    pub id: String,
    pub cwd: Option<String>,
}

type Records = HashMap<(PathBuf, SystemTime, u64), Value>;

fn text(v: &Value) -> String {
    match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        v => v.to_string(),
    }
}

/// `<config>/sessions/<pid>.json` 이 말하는 살아 있는 세션들과, 읽어 둔 명령줄.
///
/// `cache` 는 주기 조회만 준다. 되살린 세션을 확인하는 쪽은 늘 파일을 읽는다.
pub fn live(
    w: &dyn World,
    config: &Path,
    only: Option<&str>,
    mut cache: Option<&mut Records>,
) -> (Vec<Live>, HashMap<u32, Vec<String>>) {
    let (mut found, mut argvs) = (Vec::new(), HashMap::new());
    let old = cache.as_deref_mut().map(std::mem::take).unwrap_or_default();
    let stable = SystemTime::now() - Duration::from_secs(2);
    for e in std::fs::read_dir(config.join("sessions")).into_iter().flatten().flatten() {
        let file = e.path();
        let stem = file.file_stem().and_then(|s| s.to_str()).unwrap_or_default();
        let Some(pid) = stem.parse::<u32>().ok().filter(|p| *p > 0 && p.to_string() == stem) else { continue };
        if file.extension().is_none_or(|x| x != "json") {
            continue;
        }
        let meta = if cache.is_some() { std::fs::metadata(&file).ok() } else { None };
        // 방금 쓴 파일은 같은 시각에 또 바뀔 수 있고, 큰 것은 오래 쥐지 않는다.
        let key = meta.and_then(|m| Some((file.clone(), m.modified().ok()?, m.len())));
        let key = key.filter(|k| k.1 < stable && k.2 <= 64 * 1024);
        let known = key.as_ref().and_then(|k| old.get(k).cloned());
        let read = || persist::json::parse(&std::fs::read(&file).ok()?);
        let Some(rec) = known.or_else(read) else { continue };
        if let (Some(c), Some(k)) = (cache.as_deref_mut(), key)
            && c.len() < RECORD_CACHE
        {
            c.insert(k, rec.clone());
        }
        if rec.get("kind").is_some_and(|k| k != "interactive") || rec["pid"].as_u64() != Some(pid.into()) {
            continue;
        }
        let Some(id) = resume::session_id(&rec["sessionId"]) else { continue };
        if only.is_some_and(|o| o != id) || !w.alive(pid) {
            continue;
        }
        let started = text(&rec["procStart"]);
        let digits = !started.is_empty() && started.bytes().all(|b| b.is_ascii_digit());
        match w.birth(pid).filter(|_| digits) {
            Some(b) if b != started => continue,
            Some(_) => {}
            None => {
                let argv = w.argv(pid);
                let ours = command_is_claude(&argv, || w.command_line(pid));
                argvs.insert(pid, argv);
                if !ours {
                    continue;
                }
            }
        }
        found.push(Live { who: (pid, text(&rec["startedAt"]), started), id, cwd: path(&rec["cwd"]) });
    }
    (found, argvs)
}

/// 주기 조회. 프로세스 표와 명령줄은 도는 세션이 바뀔 때만 읽는다.
#[derive(Default)]
pub struct Scanner {
    identities: HashSet<Identity>,
    ancestors: HashMap<u32, Vec<u32>>,
    args: HashMap<Identity, Vec<String>>,
    records: Records,
}

/// 패널의 키마다 본 것.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Seen {
    pub claude: HashMap<String, Claude>,
    pub cwd: HashMap<String, Option<String>>,
}

impl Scanner {
    /// `pids` 는 패널 키 → 셸. `retained` 면 도는 것이 없어도 폴더를 읽는다.
    pub fn scan(
        &mut self,
        w: &dyn World,
        config: &Path,
        pids: &HashMap<String, u32>,
        retained: bool,
    ) -> Result<Seen, &'static str> {
        if pids.is_empty() {
            *self = Self::default();
            return Ok(Seen::default());
        }
        let (mut live, argvs) = live(w, config, None, Some(&mut self.records));
        let now: HashSet<Identity> = live.iter().map(|l| l.who.clone()).collect();
        let mut seen = Seen::default();
        if now.is_empty() {
            *self = Self { records: std::mem::take(&mut self.records), ..Self::default() };
        } else {
            if now != self.identities {
                let parents = w.parents().ok_or("프로세스 표를 읽을 수 없다")?;
                self.ancestors.clear();
                for l in &live {
                    // `exec claude` 는 셸의 pid 를 그대로 물려받으므로 자신부터 센다.
                    let mut chain = vec![l.who.0];
                    while let Some(p) = parents.get(chain.last().unwrap_or(&0)).filter(|p| **p != 0)
                        && !chain.contains(p)
                    {
                        chain.push(*p);
                    }
                    self.ancestors.insert(l.who.0, chain);
                }
                self.args.retain(|k, _| now.contains(k));
                self.identities = now;
            }
            let key_of: HashMap<u32, &String> = pids.iter().map(|(k, p)| (*p, k)).collect();
            // 셸마다 가장 가까운 Claude 하나. Claude 안의 셸에서 또 띄운 것은 바깥 것이 이긴다.
            let mut closest: HashMap<&String, (usize, &Live)> = HashMap::new();
            live.sort_by_key(|l| l.who.0);
            for l in &live {
                let chain = self.ancestors.get(&l.who.0).map(Vec::as_slice).unwrap_or_default();
                let hit = chain.iter().enumerate().find_map(|(d, p)| Some((d, *key_of.get(p)?)));
                if let Some((d, k)) = hit
                    && closest.get(k).is_none_or(|c| d < c.0)
                {
                    closest.insert(k, (d, l));
                }
            }
            for (key, (_, l)) in closest {
                let args = self.args.entry(l.who.clone()).or_insert_with(|| {
                    let argv = argvs.get(&l.who.0).cloned().unwrap_or_else(|| w.argv(l.who.0));
                    resume::keep_args(&json!(argv.get(1..).unwrap_or_default()))
                });
                seen.claude.insert(key.clone(), Claude { id: l.id.clone(), cwd: l.cwd.clone(), args: args.clone() });
            }
        }
        if retained || !seen.claude.is_empty() {
            seen.cwd = pids.iter().map(|(k, p)| (k.clone(), w.cwd(*p))).collect();
        }
        Ok(seen)
    }
}

// ── 되살릴 것 고르기 ─────────────────────────────────────────────────────

/// 기록에 적힌 작업 폴더. 사람이 친 것이 없거나 폴더가 사라졌으면 이을 수 없다.
fn transcript_cwd(path: &Path, fallback: Option<&str>) -> Option<String> {
    let mut reader = BufReader::new(std::fs::File::open(path).ok()?);
    let (mut cwd, mut user, mut offset) = (None, false, 0);
    let mut line = Vec::new();
    while reader.read_until(b'\n', &mut line).ok()? > 0 {
        let head = offset < CWD_HEAD;
        offset += line.len();
        if (!user || (cwd.is_none() && head))
            && let Some(ev) = persist::json::parse(&line)
        {
            if cwd.is_none() && head {
                cwd = self::path(&ev["cwd"]);
            }
            let said = &ev["message"]["content"];
            user |= ev["type"] == "user" && crate::cmd::args::truthy(said);
        }
        if user && (cwd.is_some() || offset >= CWD_HEAD) {
            break;
        }
        line.clear();
    }
    cwd.or_else(|| fallback.map(str::to_owned)).filter(|c| user && Path::new(c).is_dir())
}

/// 지금 이을 수 있는 것만 남긴 장부와, 건너뛴 세션 id 들.
pub fn prepare(data: Vec<SessionRec>, config: &Path) -> (Vec<SessionRec>, Vec<String>) {
    let projects = config.join("projects");
    let slugs = OnceCell::new();
    let mut skipped = Vec::new();
    let mut pane = |l: &Leaf| {
        let mut l = l.clone();
        if let Some(c) = l.claude.take() {
            let file = format!("{}.jsonl", c.id);
            let fallback = c.cwd.as_deref().or(l.cwd.as_deref());
            let near = fallback.map(transcript::cwd_variants).unwrap_or_default();
            let near = near.iter().map(|d| transcript::project_dir_for(d, &projects).join(&file));
            let found = near.into_iter().find(|p| p.is_file()).or_else(|| {
                let all: &Vec<PathBuf> = slugs.get_or_init(|| {
                    std::fs::read_dir(&projects).into_iter().flatten().flatten().map(|e| e.path()).collect()
                });
                all.iter().map(|d| d.join(&file)).find(|p| p.is_file())
            });
            l.start = found.and_then(|p| transcript_cwd(&p, fallback));
            match l.start {
                Some(_) => l.claude = Some(c),
                None => skipped.push(c.id),
            }
        }
        l.cwd = l.cwd.filter(|c| Path::new(c).is_dir());
        Some(l)
    };
    let mut out = Vec::new();
    for s in data {
        let (mut tabs, mut active) = (Vec::new(), 0);
        for (i, t) in s.tabs.iter().enumerate() {
            let Some(root) = t.root.map(&mut pane).filter(Node::has_claude) else { continue };
            if i == s.active {
                active = tabs.len();
            }
            tabs.push(TabRec { root, ..t.clone() });
        }
        if !tabs.is_empty() {
            out.push(SessionRec { name: s.name, active, tabs });
        }
    }
    (out, skipped)
}

// ── 지금의 장부 ──────────────────────────────────────────────────────────

/// 탭 하나. 닫힌 셸의 자리를 유예 동안 품고 있을 수 있다.
#[derive(Debug, Clone, PartialEq)]
pub struct SavedTab {
    pub wid: i64,
    pub session: String,
    pub index: usize,
    pub active: bool,
    pub name: String,
    pub auto_rename: bool,
    pub pinned: bool,
    pub root: Option<Node>,
}

impl SavedTab {
    fn leaves(&self) -> Vec<&Leaf> {
        self.root.as_ref().map(Node::leaves).unwrap_or_default()
    }
}

#[derive(Debug, Clone, PartialEq)]
struct Watch {
    claude: Claude,
    missing_since: Option<f64>,
    pending_until: f64,
}

/// 접힌 가지를 살아 있는 형제 쪽 자리에 다시 붙인다. `anchors` 가 다 든 가장 작은 가지에 붙는다.
fn graft(root: Node, anchors: &HashSet<String>, attach: &dyn Fn(Node) -> Option<Node>) -> Option<Node> {
    if let Node::Split { orient, ratio, a, b } = &root
        && !anchors.is_empty()
    {
        for (side, first) in [(a, true), (b, false)] {
            let inside: HashSet<&str> = side.leaves().iter().map(|l| l.id()).collect();
            if anchors.iter().all(|k| inside.contains(k.as_str())) {
                let new = graft((**side).clone(), anchors, attach);
                let (a, b) = if first { (new, Some((**b).clone())) } else { (Some((**a).clone()), new) };
                return Node::split(orient, *ratio, a, b);
            }
        }
    }
    attach(root)
}

/// 셸이 차례로 끝나 접힌 `missing` 을 옛 배치의 자리에 둔 채 돌려준다.
fn retain_missing(old: &Node, now: Node, missing: &HashSet<String>) -> Node {
    let present: HashSet<String> = now.leaves().iter().map(|l| l.id().to_owned()).collect();
    merge(old, now, &present, missing)
}

fn merge(old: &Node, mut root: Node, present: &HashSet<String>, missing: &HashSet<String>) -> Node {
    let Node::Split { orient, ratio, a, b } = old else { return root };
    let here = |n: &Node| -> HashSet<String> {
        n.leaves().iter().map(|l| l.id().to_owned()).filter(|k| present.contains(k)).collect()
    };
    let gone = |n: &Node| n.keep(&|k| missing.contains(k));
    let anchors = [here(a), here(b)];
    if anchors.iter().all(HashSet::is_empty) {
        return match gone(old) {
            Some(g) => Node::Split { orient: orient.clone(), ratio: *ratio, a: root.into(), b: g.into() },
            None => root,
        };
    }
    for (i, side) in [a, b].into_iter().enumerate() {
        if !anchors[i].is_empty() {
            root = merge(side, root, present, missing);
        } else if let Some(g) = gone(side) {
            let attach = |branch: Node| {
                let (a, b) = if i == 0 { (g.clone(), branch) } else { (branch, g.clone()) };
                Node::split(orient, *ratio, Some(a), Some(b))
            };
            root = graft(root.clone(), &anchors[1 - i], &attach).unwrap_or(root);
        }
    }
    root
}

/// 지금까지 본 배치와 세션. 코어가 갖는다.
#[derive(Default)]
pub struct Book {
    tabs: Vec<SavedTab>,
    tracked: HashMap<String, Watch>,
    /// 연결이 끊긴 호스트의 패널. 사용자가 끝낸 것이 아니라 유예가 지나도 안 잊는다.
    lost: HashSet<String>,
    missing_shells: HashMap<String, f64>,
    /// 사용자가 닫아서 잊은 횟수와, 그중 파일에 적힌 것.
    pub forgets: u64,
    pub forgets_saved: u64,
    pub saved: Option<Vec<SessionRec>>,
    /// 되살리지 못했다. 빈 장부로 덮으면 기록을 잃는다.
    pub failed: bool,
    emptied: bool,
}

impl Book {
    pub fn is_tracked(&self, key: &str) -> bool {
        self.tracked.contains_key(key)
    }

    pub fn has_tracked(&self) -> bool {
        !self.tracked.is_empty()
    }

    pub fn is_lost(&self, key: &str) -> bool {
        self.lost.contains(key)
    }

    /// 꺼졌다. 실패 표시는 남긴다.
    pub fn reset(&mut self) {
        let (n, failed, emptied) = (self.forgets, self.failed, self.emptied);
        *self = Self { forgets: n, forgets_saved: n, failed, emptied, ..Self::default() };
    }

    /// 호스트가 사라졌다. `now` 는 지금 그 호스트의 패널들.
    pub fn host_lost(&mut self, now: Vec<String>) {
        // 연결이 끊기기 직전에 끝난 셸도 그 호스트의 것이다.
        let old = self.tabs.iter().flat_map(SavedTab::leaves).filter(|l| l.hosted);
        self.lost.extend(old.map(|l| l.id().to_owned()).chain(now));
    }

    /// 셸을 살린 재시작이다. 셸 pid 를 다시 알 때까지 빈 장부로 덮지 않게 앞 장부를 이어받는다.
    pub fn adopt(&mut self, data: &[SessionRec], tabs: Vec<SavedTab>) {
        let living: HashSet<&str> = tabs.iter().flat_map(SavedTab::leaves).map(Leaf::id).collect();
        for l in data.iter().flat_map(|s| &s.tabs).flat_map(|t| t.root.leaves()) {
            if let Some(c) = l.claude.clone().filter(|_| living.contains(l.id())) {
                self.tracked.insert(l.id().into(), Watch { claude: c, missing_since: None, pending_until: 0.0 });
            }
        }
        self.tabs = tabs;
    }

    /// 방금 되살린 탭들. `cwds` 는 장부에 적혀 있던 폴더다.
    pub fn restored(
        &mut self,
        tabs: Vec<SavedTab>,
        claude: Vec<(String, Claude)>,
        cwds: &HashMap<String, Option<String>>,
        now: f64,
    ) {
        let watch = |c| Watch { claude: c, missing_since: None, pending_until: now + CONFIRM_GRACE };
        self.tracked.extend(claude.into_iter().map(|(k, c)| (k, watch(c))));
        self.tabs = tabs;
        for l in self.tabs.iter_mut().filter_map(|t| t.root.as_mut()).flat_map(leaves_mut) {
            l.cwd = cwds.get(l.id()).cloned().flatten();
        }
    }

    /// 사용자가 먼저 쓰기 시작한 셸이다. 되살리기를 더 기다리지 않는다.
    pub fn give_up(&mut self, key: &str) {
        if let Some(w) = self.tracked.get_mut(key) {
            w.pending_until = 0.0;
        }
    }

    /// 되살린 셸이 하나도 못 떴나. 참은 한 번만 준다.
    pub fn emptied(&mut self, now: f64) -> bool {
        let yes = !self.emptied && self.tracked.values().any(|w| now < w.pending_until);
        self.emptied |= yes;
        yes
    }

    /// 사용자가 닫았다. 적힌 세션이 빠졌으면 참. `moved` 는 아직 살아 있는 다른 패널들 — 마지막으로
    /// 본 뒤 다른 탭으로 옮긴 패널을 옛 탭과 함께 잊지 않는다.
    pub fn forget(
        &mut self,
        mut keys: HashSet<String>,
        tab: Option<i64>,
        session: Option<&str>,
        moved: &HashSet<String>,
    ) -> bool {
        for t in &self.tabs {
            if tab == Some(t.wid) || session == Some(&t.session) {
                let more = t.leaves().into_iter().map(Leaf::id).filter(|k| keys.contains(*k) || !moved.contains(*k));
                keys.extend(more.map(str::to_owned).collect::<Vec<_>>());
            }
        }
        self.lost.retain(|k| !keys.contains(k));
        let mut hit = false;
        for t in &mut self.tabs {
            if t.leaves().iter().any(|l| keys.contains(l.id())) {
                hit |= t.leaves().iter().any(|l| self.tracked.contains_key(l.id()));
                t.root = t.root.as_ref().and_then(|r| r.keep(&|k| !keys.contains(k)));
            }
        }
        for k in &keys {
            self.tracked.remove(k);
            self.missing_shells.remove(k);
        }
        self.forgets += u64::from(hit);
        hit
    }

    /// 지금 배치와 본 것으로 장부를 고친다.
    pub fn reconcile(&mut self, mut current: Vec<SavedTab>, seen: &Seen, now: f64) {
        for (key, found) in &seen.claude {
            let old = self.tracked.get(key);
            if old.is_none_or(|o| now >= o.pending_until || o.claude.id == found.id) {
                let w = Watch { claude: found.clone(), missing_since: None, pending_until: 0.0 };
                self.tracked.insert(key.clone(), w);
                self.lost.remove(key);
            }
        }
        let observed: HashSet<String> = self.tracked.keys().cloned().collect();
        let lost = &self.lost;
        self.tracked.retain(|key, w| {
            if seen.claude.get(key).is_some_and(|c| c.id == w.claude.id) {
                return true;
            }
            let since = *w.missing_since.get_or_insert(now);
            lost.contains(key) || now < w.pending_until.max(since + MISSING_GRACE)
        });

        let here: HashSet<String> =
            current.iter().flat_map(SavedTab::leaves).map(|l| l.id().to_owned()).collect();
        // 셸들이 차례로 끝나도 직전의 분할과 보통 셸의 폴더를 함께 남긴다.
        for t in &self.tabs {
            let keys = t.leaves();
            if keys.iter().any(|l| self.tracked.contains_key(l.id())) {
                for k in keys.iter().map(|l| l.id()).filter(|k| !here.contains(*k) && !observed.contains(*k)) {
                    self.missing_shells.entry(k.into()).or_insert(now);
                }
            }
        }
        self.missing_shells.retain(|k, since| !here.contains(k) && now < *since + MISSING_GRACE);
        let gone = self.tracked.keys().filter(|k| !here.contains(*k)).chain(self.missing_shells.keys());
        let missing: HashSet<String> = gone.cloned().collect();
        let old_cwd: HashMap<&str, &Option<String>> =
            self.tabs.iter().flat_map(SavedTab::leaves).map(|l| (l.id(), &l.cwd)).collect();
        for t in &mut current {
            let old = self.tabs.iter().find(|o| o.wid == t.wid).and_then(|o| o.root.as_ref());
            if let Some(old) = old.filter(|o| o.has(&|k| missing.contains(k))) {
                t.root = t.root.take().map(|r| retain_missing(old, r, &missing));
            }
            for l in t.root.iter_mut().flat_map(leaves_mut) {
                let read = seen.cwd.get(l.id()).cloned().flatten().filter(|c| !c.is_empty());
                l.cwd = read.or_else(|| old_cwd.get(l.id()).and_then(|c| (*c).clone()));
            }
        }
        for t in &self.tabs {
            if current.iter().any(|c| c.wid == t.wid) {
                continue;
            }
            // 다른 탭으로 옮긴 패널은 그 자리에만 한 번 적는다.
            let root = t.root.as_ref().and_then(|r| r.keep(&|k| missing.contains(k)));
            if root.as_ref().is_some_and(|r| r.has(&|k| self.tracked.contains_key(k))) {
                current.push(SavedTab { root, ..t.clone() });
            }
        }
        self.tabs = current;
    }

    /// 파일에 적을 내용.
    pub fn record(&self) -> Vec<SessionRec> {
        let mut sessions: Vec<(&str, Vec<(&SavedTab, Node)>)> = Vec::new();
        for t in &self.tabs {
            let clean = |l: &Leaf| {
                Some(Leaf {
                    key: l.key.clone(),
                    title: l.title.clone(),
                    cwd: l.cwd.clone(),
                    claude: self.tracked.get(l.id()).map(|w| w.claude.clone()),
                    ..Leaf::default()
                })
            };
            let root = t.root.as_ref().and_then(|r| r.map(&mut { clean }));
            let Some(root) = root.filter(Node::has_claude) else { continue };
            match sessions.iter_mut().find(|s| s.0 == t.session) {
                Some(s) => s.1.push((t, root)),
                None => sessions.push((&t.session, vec![(t, root)])),
            }
        }
        let made = sessions.into_iter().map(|(name, mut tabs)| {
            tabs.sort_by_key(|t| t.0.index);
            let active = tabs.iter().position(|t| t.0.active).unwrap_or(0);
            let tab = |(t, root): (&SavedTab, Node)| TabRec {
                name: t.name.clone(),
                auto_rename: t.auto_rename,
                pinned: t.pinned,
                root,
            };
            SessionRec { name: name.into(), active, tabs: tabs.into_iter().map(tab).collect() }
        });
        made.collect()
    }
}

fn leaves_mut(n: &mut Node) -> Vec<&mut Leaf> {
    match n {
        Node::Pane(l) => vec![l],
        Node::Split { a, b, .. } => {
            let mut out = leaves_mut(a);
            out.extend(leaves_mut(b));
            out
        }
    }
}

/// Windows 가 내려가는 중이다. 지금 죽는 셸은 사용자가 닫은 것이 아니다.
pub fn system_ending() -> bool {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_SHUTTINGDOWN};
        // SAFETY: 값 하나를 묻는다. 창도 메모리도 안 건드린다.
        unsafe { GetSystemMetrics(SM_SHUTTINGDOWN) != 0 }
    }
    #[cfg(not(windows))]
    false
}
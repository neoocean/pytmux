//! 파일 관리자(Mdir III 재현). 정본 `pytmuxlib/mdir`.
//!
//! 정본 클라의 요청(`request_mdir_*`)은 [`request`] 가, 네이티브 클라의 화면 셋(판·압축 보기·덮어쓰기
//! 물음)은 [`Panel`] 이 답한다. 자리·태그·정렬은 **연결의 상태**다 — 두 사람이 같은 디렉터리를 열어도
//! 서로의 태그를 옮기지 않는다.
//!
//! ⚠ 전부 디스크를 만진다(큰 트리의 복사까지) — 코어는 서버 루프 밖에서 부른다. 활성 패널의 cwd 는
//! 세션의 일이라 먼저 구해 인자로 준다.
//!
//! 되돌릴 수 없는 것은 묻고([`Panel::begin`]) 답이 온 뒤에 한다([`Panel::apply`]). 조작 대상은 마지막에
//! 보낸 목록 안의 것뿐이다 — 클라가 옛 목록의 줄을 되돌려줘도 엉뚱한 것을 안 지운다.

pub mod archive;
pub mod disk;
pub mod listing;

use std::collections::{HashMap, HashSet};
use std::path::Path;

use serde_json::{Map, Value, json};

use super::ncd::fs::{Fs, RealFs};
use super::ncd::pypath::{self, HOST_NT, join};
use super::ncd::pytext::{self, LocalTime, phrase, str_or_empty};
use super::ncd::{Effect, Outcome, Tree};
use disk::{Order, Report};
use listing::{Entry, Packed, Tally, fnmatch};

/// 여는 이름과 화면 id. 압축 보기와 덮어쓰기 물음은 id 가 따로다 — 닫으면 밑의 판이 그대로 드러난다.
pub const NAMES: [&str; 2] = ["mdir", "m"];
pub const SCREEN_ID: &str = "mdir";
pub const ARC_ID: &str = "mdir-arc";
pub const OW_ID: &str = "mdir-ow";

/// 판의 키. ⛔ 글자 별칭을 두지 않는다 — 글자는 빨리찾기의 것이다.
const KEYS: &[(&str, &str)] = &[
    ("enter", "into"), ("space", "tag"), ("alt-u", "tagall"), ("+", "tagmask"), ("-", "untagmask"),
    ("*", "invert"), ("alt-c", "copy"), ("f5", "copy"), ("insert", "copy"), ("alt-m", "move"),
    ("f6", "move"), ("alt-d", "delete"), ("delete", "delete"), ("f8", "delete"), ("alt-r", "rename"),
    ("f2", "rename"), ("alt-k", "mkdir"), ("f7", "mkdir"), ("alt-v", "view"), ("f3", "view"),
    ("alt-n", "sort-n"), ("alt-e", "sort-e"), ("alt-s", "sort-s"), ("alt-t", "sort-t"),
    ("alt-o", "sort-o"), ("alt-z", "hidden"), ("alt-f", "mask"), ("alt-0", "cols-0"),
    ("alt-1", "cols-1"), ("alt-2", "cols-2"), ("alt-3", "cols-3"), ("alt-4", "cols-4"),
    ("alt-5", "cols-5"), ("alt-6", "cols-6"), ("f10", "tree"), ("f4", "cd"), ("ctrl-enter", "cd"),
    ("shift-enter", "newpane"), ("ctrl-o", "newpane"), ("backspace", "up"), (".", "up"), ("\\", "root"),
];

/// 압축 보기의 키. 조작 키는 전부 «읽기전용» 이라고 답한다.
const ARC_KEYS: [(&str, &str); 6] = [
    ("enter", "arc-into"), ("backspace", "arc-up"), (".", "arc-up"), ("\\", "arc-root"),
    ("f4", "cd"), ("ctrl-enter", "cd"),
];
const ARC_READONLY: [&str; 21] = [
    "space", "alt-u", "+", "-", "*", "alt-c", "f5", "insert", "alt-m", "f6", "alt-d", "delete", "f8",
    "alt-r", "f2", "alt-k", "f7", "alt-v", "f3", "alt-f", "f10",
];

/// 화면이 이 상자에서 읽는 것 가운데 상자마다 답이 다른 셋. 시험은 고정된 값을 끼운다.
#[derive(Clone, Copy)]
pub struct Host<'a> {
    pub time: LocalTime<'a>,
    /// Windows 의 드라이브 뿌리들.
    pub drives: fn() -> Vec<String>,
    /// 볼륨의 `(남은, 전체)` 바이트.
    pub disk: fn(&str) -> (i64, i64),
}

impl Host<'static> {
    pub fn real() -> Self {
        Self { time: &pytext::local_time, drives: || RealFs.drives(), disk: disk::disk_usage }
    }
}

/// 정본 클라의 요청 넷. `cwd` 는 목록 요청에 경로가 없을 때만 본다. 내 요청이 아니면 `None`.
pub fn request(host: &Host, action: &str, cwd: Option<&str>, msg: &Value) -> Option<Value> {
    let path = || msg.get("path").map_or_else(|| "None".to_owned(), pytext::str_of);
    Some(match action {
        "request_mdir_list" => {
            let path = str_or_empty(msg.get("path"));
            disk::list_msg(&if path.is_empty() { start(cwd) } else { disk::resolve(&path) }, host)
        }
        "request_mdir_op" => {
            let mut res = disk::run(&Order::from_wire(msg)).wire();
            // 모르는 조작은 온 값 그대로 돌려준다(글자가 아니어도).
            if let Some(op) = msg.get("op").filter(|op| pytext::truthy(op)) {
                res["op"] = op.clone();
            }
            res
        }
        "request_mdir_view" => disk::view(&path()).wire(),
        "request_mdir_arc" => disk::archive_msg(&path()),
        _ => return None,
    })
}

/// 처음 열 자리 — 활성 패널의 cwd, 모르면 홈.
fn start(cwd: Option<&str>) -> String {
    match cwd.filter(|c| !c.is_empty()) {
        Some(cwd) => pypath::abspath(cwd),
        None => pypath::expanduser("~"),
    }
}

/// 답을 기다리는 물음.
#[derive(Clone, Debug, Default)]
struct Ask {
    op: String,
    src: Vec<String>,
    /// 덮어쓰기를 되물을 때 이미 받은 대상.
    dst: String,
}

/// 열어 둔 압축.
#[derive(Clone, Debug, Default)]
struct Archive {
    path: String,
    entries: Vec<Packed>,
    /// 지금 층의 접두(`a/b/`). 최상위는 빈 글이다.
    dir: String,
}

/// 글 하나와, 클라가 자기 로케일로 다시 지을 재료.
#[derive(Clone, Debug, Default)]
struct Note(String, Option<Value>);

impl From<&str> for Note {
    fn from(text: &str) -> Self {
        Self(text.to_owned(), None)
    }
}

impl From<(String, Value)> for Note {
    fn from((text, spec): (String, Value)) -> Self {
        Self(text, Some(spec))
    }
}

/// 연결 하나의 파일 관리자.
#[derive(Clone, Debug, Default)]
pub struct Panel {
    path: String,
    /// 고른 것과, 마지막에 보낸 목록(둘 다 절대 경로).
    tags: Vec<String>,
    items: Vec<String>,
    sort: Option<char>,
    rev: bool,
    mask: Vec<String>,
    /// 0 = 클라가 폭을 보고 정한다.
    cols: i64,
    hidden: bool,
    ask: Option<Ask>,
    /// 직전 조작에서 안 된 것 — 이름 → 까닭. 한 번만 보인다.
    fails: HashMap<String, String>,
    arc: Option<Archive>,
}

fn close(id: &str) -> Value {
    json!({"t": "plugin_screen_close", "id": id})
}

/// 요청의 `row`.
fn row_of(req: &Value) -> i64 {
    match &req["row"] {
        Value::Number(n) => n.as_i64().unwrap_or_else(|| n.as_f64().unwrap_or(0.0) as i64),
        Value::String(s) => pytext::int(s).map_or(0, |n| n.clamp(0, i128::from(i64::MAX)) as i64),
        _ => 0,
    }
}

impl Panel {
    /// 화면 요청 하나. `cwd` 는 `do == "open"` 일 때만 본다. `tree` 는 같은 연결의 ncd 다(`F10`).
    /// 내 요청이 아니면 `None`.
    pub fn screen(&mut self, host: &Host, tree: &mut Tree, cwd: Option<&str>, req: &Value) -> Option<Outcome> {
        let action = req["do"].as_str()?;
        if action == "open" {
            if !NAMES.contains(&req["name"].as_str()?) {
                return None;
            }
            *self = Self { path: start(cwd), ..Self::default() };
            return Some(Outcome::reply(self.spec(host, 0, Note::default())));
        }
        let row = row_of(req);
        let input = str_or_empty(req.get("input"));
        match req["id"].as_str()? {
            SCREEN_ID => self.act(host, tree, action, input, row),
            ARC_ID => self.arc_act(host, action, &input, row),
            OW_ID if action == "ow" => Some(self.overwrite(host, &input, row)),
            _ => None,
        }
    }

    /// 어떤 화면이 값을 남기고 닫혔다 — ncd 트리가 자리를 골라 주면 그리로 옮긴다. 내 판이 안
    /// 열려 있으면 `None`.
    pub fn closed(&mut self, host: &Host, closed: &Value) -> Option<Value> {
        let input = str_or_empty(closed.get("input"));
        if closed["id"] != super::ncd::SCREEN_ID || input.is_empty() || self.path.is_empty() {
            return None;
        }
        self.path = input;
        Some(self.spec(host, 0, Note::default()))
    }

    fn act(&mut self, host: &Host, tree: &mut Tree, action: &str, input: String, row: i64) -> Option<Outcome> {
        let none = Note::default;
        Some(Outcome::reply(match action {
            "up" => {
                let up = pypath::dirname(pypath::rstrip_seps(&self.path), HOST_NT);
                if !up.is_empty() {
                    self.path = up;
                }
                self.spec(host, 0, none())
            }
            // Windows 면 지금 드라이브의 뿌리다.
            "root" => {
                let drive = pypath::drive(&self.path, HOST_NT);
                self.path = if drive.is_empty() {
                    RealFs.top()
                } else {
                    format!("{drive}{}", pypath::sep(HOST_NT))
                };
                self.spec(host, 0, none())
            }
            "invert" => {
                let tags: HashSet<&String> = self.tags.iter().collect();
                self.tags = self.items.iter().filter(|p| !tags.contains(p)).cloned().collect();
                self.spec(host, row, none())
            }
            "tagmask" | "untagmask" => {
                self.ask = Some(Ask { op: action.to_owned(), ..Ask::default() });
                let title = if action == "tagmask" { "선택 마스크 (예: *.txt)" } else { "해제 마스크" };
                ask("prompt", title, none())
            }
            // 디렉터리 줄이면 그 자리, 아니면 지금 디렉터리에서 새 패널.
            "newpane" => {
                let at = if !input.is_empty() && Path::new(&input).is_dir() { input } else { self.path.clone() };
                let effects = if at.is_empty() { Vec::new() } else { vec![Effect::SplitAt(at)] };
                return Some(Outcome { replies: vec![close(SCREEN_ID)], effects });
            }
            "into" => self.into_row(host, &input, row),
            "tag" => {
                if self.items.contains(&input) {
                    match self.tags.iter().position(|t| *t == input) {
                        Some(i) => drop(self.tags.remove(i)),
                        None => self.tags.push(input),
                    }
                }
                // 커서가 한 줄 내려간다 — 연달아 찍는 키다.
                self.spec(host, row.saturating_add(1), none())
            }
            "tagall" => {
                self.tags = if self.tags.is_empty() { self.items.clone() } else { Vec::new() };
                self.spec(host, row, none())
            }
            // 빈 대답은 끄기다 — 거는 것과 푸는 것이 한 키다.
            "mask" => json!({
                "t": "plugin_screen", "id": SCREEN_ID, "kind": "prompt",
                "title": "파일 마스크 (예: *.txt *.md · 빈 값이면 해제)", "note": "", "rows": [],
                "text": "", "keys": {"enter": "mask-apply"}, "selected": row,
            }),
            "mask-apply" => {
                self.mask = listing::parse_masks(&input);
                self.spec(host, 0, none())
            }
            "hidden" => {
                self.hidden = !self.hidden;
                self.spec(host, row, none())
            }
            "view" => self.view(host, &input, row),
            "cd" => {
                let effects = self.cd_effect();
                return Some(Outcome { replies: vec![close(SCREEN_ID)], effects });
            }
            // 트리에서 고른 자리는 이 판만 옮긴다 — 셸은 그대로다([`Panel::closed`]).
            "tree" => tree.open_at(&RealFs, Some(&self.path), true),
            "copy" | "move" | "delete" | "rename" | "mkdir" => self.begin(host, action, &input, row),
            "apply" => self.apply(host, &input, row),
            "close" => close(SCREEN_ID),
            other => {
                if let Some(key) = other.strip_prefix("sort-") {
                    let key = key.chars().next_back().unwrap_or('-');
                    let (sort, rev) = listing::next_sort(self.sort.unwrap_or('n'), self.rev, key);
                    (self.sort, self.rev) = (Some(sort), rev);
                } else {
                    let cols = pytext::int(other.strip_prefix("cols-")?)?;
                    self.cols = i64::try_from(cols).ok()?;
                }
                self.spec(host, row, none())
            }
        }))
    }

    fn cd_effect(&self) -> Vec<Effect> {
        if self.path.is_empty() { Vec::new() } else { vec![Effect::Type(cd_line(&self.path, HOST_NT))] }
    }

    /// 지금 디렉터리의 판. 제목 = 어디인가 · `head` = 볼륨 · `foot` = 집계 · `note` = 실패했거나 빈 것.
    fn spec(&mut self, host: &Host, selected: i64, note: Note) -> Value {
        let path = if self.path.is_empty() { RealFs.top() } else { self.path.clone() };
        let listing = disk::list_entries(&path, disk::MAX_ENTRIES);
        let shown = listing.entries.into_iter().filter(|e| self.hidden || !e.hidden).collect();
        let sort = self.sort.unwrap_or('n');
        let (dirs, files) = listing::arrange(shown, sort, self.rev, &self.mask);
        let fails = std::mem::take(&mut self.fails);
        let tags: HashSet<String> = self.tags.iter().cloned().collect();

        let mut rows = Vec::new();
        let up = pypath::dirname(pypath::rstrip_seps(&path), HOST_NT);
        if !up.is_empty() && up != path {
            rows.push(parent_row(&up));
        }
        let mut items = Vec::with_capacity(dirs.len() + files.len());
        let mut tagged_bytes = 0i64;
        for e in dirs.iter().chain(&files) {
            let full = join(&path, &e.name, HOST_NT);
            let tagged = tags.contains(&full);
            if tagged {
                tagged_bytes = tagged_bytes.saturating_add(e.size);
            }
            rows.push(entry_row(host, &full, e, tagged, fails.get(&e.name)));
            items.push(full);
        }
        for d in (host.drives)() {
            rows.push(json!({
                "key": d, "label": format!("  [-{}-]", d.chars().next().unwrap_or(' ')),
                "cols": ["<드라이브>"], "find": "", "tag": "drive",
            }));
        }
        // 안 보이는 것이 지워지지 않게 태그도 이 목록 안의 것만 남긴다.
        let here: HashSet<&String> = items.iter().collect();
        self.tags.retain(|t| here.contains(t));

        let note = match (note.0.is_empty(), listing.err) {
            (false, _) => note,
            (true, Some(err)) => phrase("읽기 실패: {err}", &[("err", err)]).into(),
            (true, None) if listing.over => "항목이 너무 많아 일부만 보입니다".into(),
            (true, None) if items.is_empty() => "빈 디렉터리입니다".into(),
            _ => note,
        };
        self.items = items;

        let (free, total) = (host.disk)(&path);
        let title = if self.mask.is_empty() {
            phrase("파일 관리자 — {path}", &[("path", path)])
        } else {
            phrase("파일 관리자 — {path}  [{mask}]", &[("path", path), ("mask", self.mask.join(" "))])
        };
        let foot = listing::counts(&Tally {
            dirs: dirs.len(), files: &files, tagged: self.tags.len(), tagged_bytes, free, total, sort,
            rev: self.rev, hidden: self.hidden,
        });
        let last = rows.len().saturating_sub(1) as i64;
        json!({
            "t": "plugin_screen", "id": SCREEN_ID, "kind": "panel",
            "title": title.0, "hint": "F10=트리│F4=cd│⇧↵=분할│Esc",
            "rows": rows, "text": "", "columns": self.cols,
            // 못 잰 볼륨은 0 이 아니라 빈 줄이다.
            "head": if total == 0 { String::new() } else { format!("Free {}/{}", human(free), human(total)) },
            "foot": foot,
            "selected": selected.clamp(0, last),
            "keys": key_map(KEYS),
            "typeahead": typeahead(),
            "note": note.0,
            "i18n": carried(Some(title.1), note.1),
        })
    }

    /// `Enter` — 디렉터리면 들어가고, 압축이면 안을, 파일이면 내용을 본다.
    fn into_row(&mut self, host: &Host, input: &str, row: i64) -> Value {
        if input.is_empty() {
            return self.spec(host, row, Note::default());
        }
        if Path::new(input).is_dir() {
            self.path = pypath::abspath(input);
            return self.spec(host, 0, Note::default());
        }
        if !listing::is_archive(pypath::basename(input, HOST_NT)) {
            return self.view(host, input, row);
        }
        match disk::archive(input) {
            (path, Ok(entries)) => {
                let arc = self.arc.insert(Archive { path, entries, dir: String::new() });
                arc_spec(arc, self.cols, 0, "")
            }
            (_, Err(e)) if e == "arc_unsupported" => self.spec(host, row, "지원하지 않는 압축 형식".into()),
            (_, Err(e)) => self.spec(host, row, e.as_str().into()),
        }
    }

    fn view(&mut self, host: &Host, input: &str, row: i64) -> Value {
        let got = disk::view(input);
        if let Some(err) = got.err {
            return self.spec(host, row, phrase("못 읽습니다: {err}", &[("err", err)]).into());
        }
        if got.binary {
            return self.spec(host, row, "이진 파일이라 안 보입니다".into());
        }
        let name = pypath::basename(input, HOST_NT);
        json!({
            "t": "plugin_screen", "id": SCREEN_ID, "kind": "text",
            "title": if name.is_empty() { input } else { name },
            "hint": "Esc 닫기", "scroll_hint": "↑↓ 스크롤", "rows": [], "text": got.text,
            "selected": 0, "keys": {},
            "note": if got.truncated { "앞부분만 보입니다(뒤는 잘렸습니다)" } else { "" },
        })
    }

    // ---- 압축 보기 ----

    fn arc_act(&mut self, host: &Host, action: &str, input: &str, row: i64) -> Option<Outcome> {
        const READONLY: &str = "압축 보기: 읽기전용";
        let cols = self.cols;
        let Some(arc) = &mut self.arc else { return Some(Outcome::reply(close(ARC_ID))) };
        let spec = match (action, input) {
            // 압축 안이라도 셸은 **실제** 디렉터리로 간다.
            ("cd", _) => {
                self.arc = None;
                let replies = vec![close(ARC_ID), close(SCREEN_ID)];
                return Some(Outcome { replies, effects: self.cd_effect() });
            }
            ("ro", _) => arc_spec(arc, cols, row, READONLY),
            ("arc-root", _) => {
                arc.dir.clear();
                arc_spec(arc, cols, 0, "")
            }
            ("arc-up", _) | ("arc-into", "..") => {
                let here = arc.dir.trim_end_matches('/').to_owned();
                if here.is_empty() {
                    return Some(self.arc_exit(host));
                }
                let (up, child) = here.split_at(here.rfind('/').map_or(0, |i| i + 1));
                arc.dir = up.to_owned();
                let mut spec = arc_spec(arc, cols, 0, "");
                put_cursor(&mut spec, &format!("d:{child}"));
                spec
            }
            ("arc-into", _) => match input.strip_prefix("d:") {
                Some(dir) => {
                    arc.dir += &format!("{dir}/");
                    arc_spec(arc, cols, 0, "")
                }
                None => arc_spec(arc, cols, row, READONLY),
            },
            _ => return None,
        };
        Some(Outcome::reply(spec))
    }

    /// 압축에서 나온다 — 커서는 그 압축 파일의 줄이다.
    fn arc_exit(&mut self, host: &Host) -> Outcome {
        let keep = self.arc.take().unwrap_or_default().path;
        let mut spec = self.spec(host, 0, Note::default());
        put_cursor(&mut spec, &keep);
        Outcome { replies: vec![close(ARC_ID), spec], effects: Vec::new() }
    }

    // ---- 묻고 하는 것 ----

    /// 조작 대상 — 태그가 있으면 전부, 없으면 커서의 항목. `..`·드라이브는 목록에 없으니 걸러진다.
    fn targets(&self, input: &str) -> Vec<String> {
        let items: HashSet<&str> = self.items.iter().map(String::as_str).collect();
        let tags: Vec<String> = self.tags.iter().filter(|t| items.contains(t.as_str())).cloned().collect();
        if tags.is_empty() && items.contains(input) { vec![input.to_owned()] } else { tags }
    }

    /// 물음을 세운다. 여기서는 **아무것도 안 한다**.
    fn begin(&mut self, host: &Host, op: &str, input: &str, row: i64) -> Value {
        let mut wait = Ask { op: op.to_owned(), ..Ask::default() };
        if op == "mkdir" {
            self.ask = Some(wait);
            return ask("prompt", "새 디렉터리 이름", Note::default());
        }
        let targets = self.targets(input);
        let Some(first) = targets.first() else {
            return self.spec(host, row, "대상이 없습니다".into());
        };
        let n = ("n", targets.len().to_string());
        let (kind, title, note): (_, Note, Note) = match op {
            "rename" if targets.len() != 1 => return self.spec(host, row, "이름 변경은 하나씩만 됩니다".into()),
            "rename" => {
                let name = disk::leaf(first).to_owned();
                ("prompt", phrase("새 이름 — {name}", &[("name", name)]).into(), Note::default())
            }
            "copy" | "move" => {
                let fmt = if op == "copy" {
                    "복사 — 대상 디렉터리 ({n}개)"
                } else {
                    "이동 — 대상 디렉터리 ({n}개)"
                };
                let here = phrase("지금 자리: {path}", &[("path", self.path.clone())]);
                ("prompt", phrase(fmt, &[n]).into(), here.into())
            }
            // 삭제 — 무엇이 사라지는지를 물음에 함께 싣고, 트리를 지우는 것이면 그렇다고 말한다.
            _ => {
                let names: Vec<&str> = targets.iter().map(|t| disk::leaf(t)).collect();
                let dirs = targets.iter().filter(|t| Path::new(t).is_dir()).count();
                let title = if dirs > 0 {
                    let fmt = "{n}개를 지웁니다 — 되돌릴 수 없습니다\n\
                               디렉토리 {d}개 포함 — 하위까지 영구 삭제됩니다";
                    phrase(fmt, &[n, ("d", dirs.to_string())])
                } else {
                    phrase("{n}개를 지웁니다 — 되돌릴 수 없습니다", &[n])
                };
                ("confirm", title.into(), name_list(&names))
            }
        };
        wait.src = targets;
        self.ask = Some(wait);
        ask(kind, title, note)
    }

    /// 물음의 답이 왔다(취소는 안 온다).
    fn apply(&mut self, host: &Host, answer: &str, row: i64) -> Value {
        let none = Note::default();
        let Some(ask) = self.ask.take() else { return self.spec(host, row, none) };
        let answer = pytext::strip(answer);
        let mut order = Order { op: ask.op.clone(), src: ask.src.clone(), ..Order::default() };
        match ask.op.as_str() {
            "delete" => {}
            "copy" | "move" => {
                order.dst = if ask.dst.is_empty() { answer.to_owned() } else { ask.dst.clone() };
                if order.dst.is_empty() {
                    return self.spec(host, row, "대상을 안 적었습니다".into());
                }
            }
            _ if answer.is_empty() => return self.spec(host, row, none),
            "rename" | "mkdir" => {
                order.dst = answer.to_owned();
                order.base.clone_from(&self.path);
            }
            _ => {
                self.tag_mask(answer, ask.op == "tagmask");
                return self.spec(host, row, none);
            }
        }
        let res = disk::run(&order);
        if !res.conflicts.is_empty() {
            // 아직 아무것도 안 했다 — 겹치는 것을 어떻게 할지 되묻는다.
            self.ask = Some(Ask { dst: order.dst, ..ask });
            return ow_spec(&res.conflicts);
        }
        self.report(host, res, row)
    }

    /// 마스크에 맞는 이름을 태그에 더하거나 뺀다.
    fn tag_mask(&mut self, mask: &str, on: bool) {
        let hits: HashSet<&String> = self
            .items
            .iter()
            .filter(|p| fnmatch(pypath::basename(p, HOST_NT), mask, HOST_NT))
            .collect();
        if on {
            let had: HashSet<String> = self.tags.iter().cloned().collect();
            let more = self.items.iter().filter(|p| hits.contains(p) && !had.contains(*p));
            self.tags.extend(more.cloned());
        } else {
            self.tags.retain(|t| !hits.contains(t));
        }
    }

    /// 덮어쓰기 물음의 답 — `all` · `skip` · 그 밖은 취소.
    fn overwrite(&mut self, host: &Host, choice: &str, row: i64) -> Outcome {
        let spec = match self.ask.take() {
            Some(ask) if matches!(choice, "all" | "skip") => {
                let res = disk::run(&Order {
                    op: ask.op, src: ask.src, dst: ask.dst, base: String::new(), overwrite: choice.to_owned(),
                });
                self.report(host, res, row)
            }
            _ => self.spec(host, row, Note::default()),
        };
        Outcome { replies: vec![close(OW_ID), spec], effects: Vec::new() }
    }

    /// 조작을 마친 판 — 수는 알림 줄에, 까닭은 그 항목의 칸에 싣는다.
    fn report(&mut self, host: &Host, res: Report, row: i64) -> Value {
        let note = result_note(&res);
        self.tags.clear();
        self.fails = res.failed.into_iter().collect();
        self.spec(host, row, note)
    }
}

fn parent_row(key: &str) -> Value {
    json!({"key": key, "label": "   ..", "cols": ["<상위>"], "find": "", "tag": "updir"})
}

fn entry_row(host: &Host, full: &str, e: &Entry, tagged: bool, fail: Option<&String>) -> Value {
    let attr = format!("{}{}", if e.readonly { 'r' } else { '-' }, if e.hidden { 'h' } else { '-' });
    let when = (host.time)(e.mtime).map_or_else(String::new, |t| t.format("%Y/%m/%d %H:%M").to_string());
    let mut cols = vec![if e.dir { "<DIR>".to_owned() } else { human(e.size) }, when, attr];
    if let Some(why) = fail {
        // 표식과 까닭은 다른 칸이다 — 이어 붙이면 클라가 번역을 못 찾는다.
        cols.extend(["✗".to_owned(), reason(why)]);
    }
    json!({
        "key": full,
        "label": format!("{}{}{}", if tagged { "✓ " } else { "  " }, e.name, if e.dir { "/" } else { "" }),
        "cols": cols, "find": e.name, "tag": listing::row_tag(e, tagged),
    })
}

/// 압축 안 한 층의 판.
fn arc_spec(arc: &Archive, cols: i64, selected: i64, note: &str) -> Value {
    let (dirs, files) = listing::arc_level(&arc.entries, &arc.dir);
    let mut rows = vec![parent_row("..")];
    rows.extend(dirs.iter().map(|d| {
        json!({"key": format!("d:{d}"), "label": format!("  {d}/"), "cols": ["<DIR>"], "find": d, "tag": "dir"})
    }));
    rows.extend(files.iter().map(|f| {
        json!({"key": format!("f:{}", f.name), "label": format!("  {}", f.name), "cols": [human(f.size)],
               "find": f.name, "tag": listing::row_tag(f, false)})
    }));
    let mut at = pypath::basename(&arc.path, HOST_NT).to_owned();
    if !arc.dir.is_empty() {
        at += &format!("/{}", arc.dir);
    }
    let title = phrase("압축 보기 — {path}", &[("path", at)]);
    let keys = ARC_KEYS.into_iter().chain(ARC_READONLY.map(|k| (k, "ro"))).collect::<Vec<_>>();
    let last = rows.len() as i64 - 1;
    json!({
        "t": "plugin_screen", "id": ARC_ID, "kind": "panel",
        "title": title.0, "hint": "Enter 들어가기 · Backspace/. 상위 · \\ 최상위 · Esc 나가기",
        "rows": rows, "text": "", "columns": cols, "head": "", "foot": "",
        "selected": selected.clamp(0, last),
        "keys": key_map(&keys),
        "typeahead": typeahead(),
        "note": note, "i18n": carried(Some(title.1), None),
    })
}

/// 덮어쓰기 물음. 기본은 취소다 — `Enter` 연타로 덮어써지지 않게.
fn ow_spec(conflicts: &[String]) -> Value {
    let names: Vec<&str> = conflicts.iter().map(String::as_str).collect();
    json!({
        "t": "plugin_screen", "id": OW_ID, "kind": "list",
        "title": "대상에 같은 이름이 있습니다", "hint": "↑↓ 고르기 · Enter 확정 · Esc 취소",
        "rows": [{"key": "all", "label": "모두 덮어쓰기", "cols": []},
                 {"key": "skip", "label": "건너뛰기", "cols": []},
                 {"key": "cancel", "label": "취소", "cols": []}],
        "text": "", "selected": 2, "keys": {"enter": "ow"}, "note": name_list(&names).0,
    })
}

/// 물음 화면.
fn ask(kind: &str, title: impl Into<Note>, note: Note) -> Value {
    let title = title.into();
    json!({
        "t": "plugin_screen", "id": SCREEN_ID, "kind": kind, "title": title.0, "hint": "", "rows": [],
        "text": "", "note": note.0, "selected": 0, "keys": {"enter": "apply"},
        "i18n": carried(title.1, note.1),
    })
}

/// 이름 여섯 개까지, 나머지는 수로.
fn name_list(names: &[&str]) -> Note {
    let shown = names[..names.len().min(6)].join(", ");
    if names.len() > 6 {
        phrase("{names} 외 {n}개", &[("names", shown), ("n", (names.len() - 6).to_string())]).into()
    } else {
        shown.as_str().into()
    }
}

/// 조작 결과 한 줄. 하나도 못 했고 까닭이 하나뿐이면 그 까닭이 곧 결과다.
fn result_note(res: &Report) -> Note {
    if let Some((_, why)) = res.failed.first()
        && res.done == 0
        && res.failed.iter().all(|(_, w)| w == why)
    {
        return reason(why).as_str().into();
    }
    let failed = !res.failed.is_empty();
    // 갈래마다 포맷을 통째로 적는다 — 조각을 이어 붙이면 클라의 번역표가 못 찾는다.
    let fmt = match (res.op.as_str(), failed) {
        ("copy", false) => "복사 {n}건",
        ("copy", true) => "복사 {n}건 · 실패 {f}건",
        ("move", false) => "이동 {n}건",
        ("move", true) => "이동 {n}건 · 실패 {f}건",
        ("delete", false) => "삭제 {n}건",
        ("delete", true) => "삭제 {n}건 · 실패 {f}건",
        ("rename", false) => "이름 변경 {n}건",
        ("rename", true) => "이름 변경 {n}건 · 실패 {f}건",
        ("mkdir", false) => "새 디렉터리 {n}건",
        ("mkdir", true) => "새 디렉터리 {n}건 · 실패 {f}건",
        _ => return "모르는 조작입니다".into(),
    };
    let mut args = vec![("n", res.done.to_string())];
    if failed {
        args.push(("f", res.failed.len().to_string()));
    }
    phrase(fmt, &args).into()
}

/// 실패 코드를 사람 말로. 모르는 것은 그대로 보인다.
fn reason(code: &str) -> String {
    match code {
        "no_src" => "원본이 없습니다",
        "root" => "루트는 대상이 아닙니다",
        "into_self" => "자기 안으로는 못 옮깁니다",
        "same" => "같은 자리입니다",
        "dst_not_dir" => "대상이 디렉터리가 아닙니다",
        "no_dst" => "대상이 비었습니다",
        "dir_overwrite" => "디렉터리는 덮어쓰지 않습니다",
        "exists" => "이미 있습니다",
        "bad_name" => "이름에 쓸 수 없는 글자가 있습니다",
        "bad_op" => "모르는 조작입니다",
        other => other,
    }
    .to_owned()
}

fn carried(title: Option<Value>, note: Option<Value>) -> Value {
    let pair = [("title", title), ("note", note)];
    Value::Object(pair.into_iter().filter_map(|(k, v)| Some((k.to_owned(), v?))).collect::<Map<_, _>>())
}

fn key_map(keys: &[(&str, &str)]) -> Value {
    Value::Object(keys.iter().map(|&(k, v)| (k.to_owned(), v.into())).collect())
}

/// 빨리찾기 — 클라가 제 줄에서 찾고 서버에는 안 묻는다. `/` 는 찾기로 안 먹고 삼킨다.
fn typeahead() -> Value {
    json!({"label": "찾기", "reserved": "/", "server": "", "min": 0, "esc_clears": true})
}

/// 커서를 그 키의 줄에 둔다(없으면 그대로).
fn put_cursor(spec: &mut Value, key: &str) {
    let at = spec["rows"].as_array().and_then(|rows| rows.iter().position(|r| r["key"] == key));
    if let Some(i) = at {
        spec["selected"] = i.into();
    }
}

/// 크기 칸(`812B` · `1.2K`).
pub fn human(n: i64) -> String {
    if n < 1024 {
        return format!("{n}B");
    }
    let mut n = n as f64;
    for unit in ["K", "M"] {
        n /= 1024.0;
        if n < 1024.0 {
            return format!("{n:.1}{unit}");
        }
    }
    format!("{:.1}G", n / 1024.0)
}

/// 셸에 칠 `cd` 한 줄. ncd 의 것과 다르다 — Windows 에서는 어느 셸에서든 뜻을 갖는 글자를 걷고,
/// 그 밖에서는 `shlex.quote` 로 싼다.
pub fn cd_line(path: &str, nt: bool) -> String {
    if nt {
        let safe: String = path.chars().filter(|c| !"\"$`%!&|<>^()\r\n".contains(*c)).collect();
        return format!("cd /d \"{safe}\"\n");
    }
    let plain = |c: char| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c);
    if !path.is_empty() && path.chars().all(plain) {
        format!("cd {path}\n")
    } else {
        format!("cd '{}'\n", path.replace('\'', "'\"'\"'"))
    }
}

//! 디렉터리 이동 판. 정본 `pytmuxlib/ncd`.
//!
//! 정본 클라의 요청(`request_nc_list`·`request_nc_find`)은 [`list`] 가, 네이티브 클라의 트리
//! 화면은 [`Tree`] 가 답한다. 무엇이 펼쳐져 있나는 **연결의 상태**다.
//!
//! ⚠ 전부 파일시스템을 읽는다(찾기는 디렉터리 2만 개까지) — 코어는 서버 루프 밖에서 부른다.
//! 활성 패널의 cwd 는 세션의 일이라 먼저 구해 인자로 준다.

pub mod fs;
pub mod list;
pub mod pypath;
pub mod pytext;

use std::collections::{BTreeSet, HashMap};

use serde_json::{Value, json};

use fs::Fs;
use pypath::{canon, rstrip_seps};

/// 여는 이름과 화면 id.
pub const NAMES: [&str; 2] = ["ncd", "nc"];
pub const SCREEN_ID: &str = "ncd";

/// 한 프레임에 실을 줄 상한.
const MAX_ROWS: usize = 4000;
/// 한 디렉터리에서 보일 하위 수 상한. 전체 줄 수로만 자르면 앞쪽 형제가 상한을 다 먹어 정작 내가
/// 서 있는 자리가 잘린다.
const MAX_KIDS: usize = 500;

const HINT: &str = "↑↓·PgUp/PgDn·Home/End 이동 · →펼치기 ←접기 · 타이핑 찾기 · \
                    Enter cd · ⇧Enter/^O 새 패널 · Esc";

/// 화면 요청의 답. 화면 셋(ncd·p4changes·mdir)이 같이 쓴다.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Outcome {
    /// 그 클라에 차례로 보낼 메시지. **비었으면 조용히 끝난다**(담당이 없을 때의 «화면 스펙 없음»
    /// 알림과 다르다 — 그때는 `Outcome` 자체가 없다).
    pub replies: Vec<Value>,
    /// 답보다 **먼저** 할 일.
    pub effects: Vec<Effect>,
}

/// 화면이 코어에 시키는 일.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Effect {
    /// 활성 패널의 셸에 친다. 못 넣었으면 진단 로그 한 줄([`visible`])을 남기고 답은 그대로 보낸다.
    Type(String),
    /// 활성 패널을 좌우로 나눠 그 디렉터리에서 새 셸을 띄우고 세션에 방송한다.
    SplitAt(String),
}

impl Outcome {
    pub fn reply(value: Value) -> Self {
        Self { replies: vec![value], effects: Vec::new() }
    }

    fn close(effects: Vec<Effect>) -> Self {
        Self { replies: vec![json!({"t": "plugin_screen_close", "id": SCREEN_ID})], effects }
    }
}

/// 진단 로그에 실을 글자 — 제어문자만 펴고 경로의 백슬래시는 그대로 둔다.
pub fn visible(text: &str) -> String {
    format!("'{}'", text.replace('\r', "\\r").replace('\n', "\\n").replace('\t', "\\t"))
}

/// 연결 하나의 트리 화면.
#[derive(Clone, Debug, Default)]
pub struct Tree {
    path: Option<String>,
    /// 셸이 서 있는 자리 — 강조할 줄이다.
    cwd: Option<String>,
    /// 드라이브가 있으면 빈 글(합성 최상위)이다.
    root: Option<String>,
    drives: BTreeSet<String>,
    /// 한 번 읽은 하위 목록. 다시 열어도 남는다(정본과 같다).
    kids: HashMap<String, Vec<String>>,
    open: BTreeSet<String>,
    cut: bool,
    /// mdir 이 자리를 고르려고 연 트리 — `Enter` 가 패널에 `cd` 하지 않는다.
    pick_only: bool,
}

impl Tree {
    /// 화면 요청 하나. `cwd` 는 `do == "open"` 일 때만 본다. 내 요청이 아니면 `None`.
    pub fn screen(&mut self, fs: &dyn Fs, cwd: Option<&str>, req: &Value) -> Option<Outcome> {
        let action = req["do"].as_str()?;
        if action == "open" {
            if !NAMES.contains(&req["name"].as_str()?) {
                return None;
            }
            return Some(Outcome::reply(self.open_at(fs, cwd, false)));
        }
        if req["id"] != SCREEN_ID {
            return None;
        }
        let input = pytext::str_or_empty(req.get("input"));
        Some(match action {
            // `Enter` = 그 자리로 cd. 고른 자리를 답에 실어 mdir 이 따라오게 한다.
            "into" => {
                let mut effects = Vec::new();
                if !input.is_empty() && !std::mem::take(&mut self.pick_only) {
                    self.cwd = Some(input.clone());
                    effects.push(Effect::Type(cd_line(&input, fs.nt())));
                }
                let close = json!({"t": "plugin_screen_close", "id": SCREEN_ID, "input": input});
                Outcome { replies: vec![close], effects }
            }
            "newpane" => {
                self.pick_only = false;
                let split = Some(input).filter(|p| !p.is_empty()).map(Effect::SplitAt);
                Outcome::close(split.into_iter().collect())
            }
            "find" => Outcome {
                replies: self.found(fs, &input).into_iter().collect(),
                effects: Vec::new(),
            },
            "expand" => Outcome::reply(self.expand(fs, &input)),
            "collapse" => Outcome::reply(self.collapse(fs, &input)),
            "cd" => {
                let path = Some(input).filter(|p| !p.is_empty()).or_else(|| self.path.clone());
                let cd = path.filter(|p| !p.is_empty()).map(|p| Effect::Type(cd_line(&p, fs.nt())));
                Outcome::close(cd.into_iter().collect())
            }
            "close" => Outcome::close(Vec::new()),
            _ => return None,
        })
    }

    /// 뿌리부터 `cwd` 까지 펼친 트리를 연다. 자리를 모르면 뿌리다.
    pub fn open_at(&mut self, fs: &dyn Fs, cwd: Option<&str>, pick_only: bool) -> Value {
        let nt = fs.nt();
        let cwd = cwd.filter(|c| !c.is_empty()).map_or_else(|| fs.top(), |c| fs.abspath(c));
        self.path = Some(cwd.clone());
        self.cwd = Some(cwd.clone());
        self.pick_only = pick_only;

        let mut chain = vec![cwd];
        while let Some(last) = chain.last() {
            let parent = parent(last, nt);
            if canon(&parent, nt) == canon(last, nt) {
                break;
            }
            chain.push(parent);
        }
        chain.reverse();

        let mut tops = fs.drives();
        self.drives.clear();
        if let Some(head) = chain.first_mut() {
            if tops.is_empty() {
                self.root = Some(head.clone());
            } else {
                // 지금 드라이브가 목록에 없으면 보태고, 있으면 그 표기를 쓴다.
                match tops.iter().find(|d| canon(d, nt) == canon(head, nt)) {
                    Some(drive) => *head = drive.clone(),
                    None => tops.push(head.clone()),
                }
                self.root = Some(String::new());
                self.drives = tops.iter().map(|d| norm(d, nt)).collect();
                tops.sort_by_cached_key(|d| norm(d, nt));
                self.kids.insert(String::new(), tops);
            }
        }
        self.open = chain.iter().map(|p| norm(p, nt)).collect();
        for p in &chain {
            self.kids(fs, p);
        }
        self.spec(fs)
    }

    /// `path` 의 하위 디렉터리(지연 읽기). 상한에 잘려도 펼쳐 둔 길 위의 줄은 남긴다.
    fn kids(&mut self, fs: &dyn Fs, path: &str) -> &[String] {
        let key = norm(path, fs.nt());
        if !self.kids.contains_key(&key) {
            let mut kids = list::list_dirs(fs, path);
            if kids.len() > MAX_KIDS {
                let tail = kids.split_off(MAX_KIDS);
                kids.extend(tail.into_iter().filter(|k| self.open.contains(&norm(k, fs.nt()))));
                self.cut = true;
            }
            self.kids.insert(key.clone(), kids);
        }
        self.kids.get(&key).map_or(&[], Vec::as_slice)
    }

    fn rows(&mut self, fs: &dyn Fs, root: &str) -> Vec<Value> {
        let nt = fs.nt();
        let cwd = norm(self.cwd.as_deref().unwrap_or(""), nt);
        // 합성 최상위는 줄로 안 뜬다 — 드라이브들이 곧바로 깊이 0 의 형제다.
        let mut stack: Vec<(String, usize)> = if self.drives.is_empty() {
            vec![(root.to_owned(), 0)]
        } else {
            self.kids(fs, root).iter().rev().map(|k| (k.clone(), 0)).collect()
        };
        let mut out = Vec::new();
        while let Some((path, depth)) = stack.pop().filter(|_| out.len() < MAX_ROWS) {
            let me = norm(&path, nt);
            let opened = self.open.contains(&me);
            // ⛔ 드라이브는 펼치기 전엔 안 읽는다 — 끊긴 네트워크 드라이브 하나에 화면이 멎는다.
            let unread = self.drives.contains(&me) && !self.kids.contains_key(&me);
            let expandable = unread || !self.kids(fs, &path).is_empty();
            let expand = match (expandable, opened) {
                (false, _) => "",
                (true, true) => "open",
                (true, false) => "shut",
            };
            let base = pypath::basename(rstrip_seps(&path), nt);
            let label = if base.is_empty() { &path } else { base };
            out.push(json!({
                "key": path, "label": label, "find": label, "cols": [], "depth": depth,
                "expand": expand, "tag": if me == cwd { "cwd" } else { "" },
            }));
            if opened {
                stack.extend(self.kids(fs, &path).iter().rev().map(|k| (k.clone(), depth + 1)));
            }
        }
        out
    }

    /// 지금 트리의 스펙. 커서는 셸이 서 있는 줄이다 — 옮기는 동작은 [`select`] 로 덮는다.
    fn spec(&mut self, fs: &dyn Fs) -> Value {
        let root = self.root.clone().unwrap_or_else(|| fs.top());
        let rows = self.rows(fs, &root);
        let note = if rows.len() >= MAX_ROWS || self.cut {
            "줄이 너무 많아 일부만 보입니다 — 접으면 줄어듭니다"
        } else if rows.is_empty() {
            "하위 디렉터리가 없습니다"
        } else {
            ""
        };
        let at = self.cwd.clone().filter(|c| !c.is_empty()).unwrap_or(root);
        let (title, title_spec) = pytext::phrase("디렉터리 — {path}", &[("path", at)]);
        let mut spec = json!({
            "t": "plugin_screen", "id": SCREEN_ID, "kind": "list",
            "title": title,
            "hint": HINT,
            "rows": rows,
            "selected": 0,
            // 글자는 타이핑 찾기의 것이라 글자 키를 액션에 쓰지 않는다.
            "keys": {"enter": "into", "right": "expand", "left": "collapse",
                     "shift-enter": "newpane", "ctrl-o": "newpane"},
            "typeahead": {"label": "찾기", "reserved": "", "server": "find", "min": 2,
                          "esc_clears": false},
            "note": note,
            "i18n": {"title": title_spec},
        });
        select(&mut spec, self.cwd.as_deref().unwrap_or(""), fs.nt());
        spec
    }

    fn expand(&mut self, fs: &dyn Fs, path: &str) -> Value {
        if !path.is_empty() && !self.kids(fs, path).is_empty() {
            self.open.insert(norm(path, fs.nt()));
        }
        let mut spec = self.spec(fs);
        if !path.is_empty() {
            select(&mut spec, path, fs.nt());
        }
        spec
    }

    /// 접는다. 이미 접혀 있으면 커서가 부모로 올라간다.
    fn collapse(&mut self, fs: &dyn Fs, path: &str) -> Value {
        let nt = fs.nt();
        let closed = !path.is_empty() && self.open.remove(&norm(path, nt));
        let mut spec = self.spec(fs);
        if closed {
            select(&mut spec, path, nt);
        } else if !path.is_empty() {
            select(&mut spec, &parent(path, nt), nt);
        }
        spec
    }

    /// 안 열린 디렉터리까지 찾아 그 자리까지 편 트리. 못 찾으면 아무것도 안 보낸다.
    fn found(&mut self, fs: &dyn Fs, query: &str) -> Option<Value> {
        let (target, chain) = list::find(fs, query, self.root.as_deref())?;
        for p in &chain {
            self.open.insert(norm(p, fs.nt()));
            self.kids(fs, p);
        }
        let mut spec = self.spec(fs);
        select(&mut spec, &target, fs.nt());
        // 클라가 그새 더 쳤으면 이 답으로 커서를 안 옮긴다.
        spec["typeahead"]["query"] = query.into();
        Some(spec)
    }
}

fn norm(path: &str, nt: bool) -> String {
    if path.is_empty() { String::new() } else { canon(path, nt) }
}

/// 부모(뿌리면 자기 자신). ⚠ 구분자를 깎고 부르지 않는다 — `C:` 는 `C:\` 와 다른 자리다.
fn parent(path: &str, nt: bool) -> String {
    let up = pypath::dirname(path, nt);
    if up.is_empty() { path.to_owned() } else { up }
}

/// 커서를 `path` 줄에 둔다(없으면 그대로).
fn select(spec: &mut Value, path: &str, nt: bool) {
    let key = norm(path, nt);
    let at = spec["rows"]
        .as_array()
        .and_then(|rows| rows.iter().position(|r| norm(r["key"].as_str().unwrap_or(""), nt) == key));
    if let Some(i) = at {
        spec["selected"] = i.into();
    }
}

/// 셸에 칠 `cd` 한 줄. 방언은 이 서버의 OS 가 정한다.
pub fn cd_line(path: &str, nt: bool) -> String {
    let quoted = if path.contains([' ', '"', '\'', '$', '`']) {
        format!("\"{}\"", path.replace('"', "\\\""))
    } else {
        path.to_owned()
    };
    format!("{}{quoted}\r", if nt { "cd /d " } else { "cd " })
}

//! 선택 양끝을 화면으로 검증하고, 실패하면 복원하거나 초안으로 남긴다.
use super::{
    edit_keys,
    input_box::*,
    promptsel::{self as ps, Cells, Point, Sel, View},
    promptvim as vim, pytext,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use proto::prompt_replace as pr;
use serde_json::{Value, json};
use std::collections::{BTreeSet, VecDeque};

pub const OPS: [&str; 4] = ["delete", "cut", "replace", "undo"];
pub const REPLY: &str = "prompt_edit";
pub const ACTION: &str = "prompt_edit_op";
pub const UNDO_FIELD: &str = "pundo";
pub const KEY_OPS: [(&str, &str); 3] = [
    ("backspace", "delete"),
    ("delete", "delete"),
    ("ctrl+x", "cut"),
];
pub const UNDO_KEY: &str = "ctrl+z";
pub const TYPING: &str = "replace";
#[derive(Debug, PartialEq)]
pub enum Action {
    Pass,
    Notice(&'static str),
    Send(Vec<u8>),
    Psel,
    Copy(String),
    Paste(String),
    Release,
    Drop,
    Draft(String, usize, String),
    Done(Vec<&'static str>, bool, bool),
}
pub enum Event<'a> {
    Start {
        op: &'a str,
        sel: Option<&'a Sel>,
        view: View<'a>,
        now: f64,
        text: &'a str,
        undo: Option<&'a str>,
    },
    Screen(View<'a>, f64),
    Hold(f64),
}
type Obs = (Option<usize>, Option<String>);
#[derive(Default, Debug)]
pub struct Ed {
    pub op: String,
    pub phase: &'static str,
    pub before: String,
    pub expected: String,
    pub lo: usize,
    pub hi: usize,
    pub sent: usize,
    pub branch: Vec<&'static str>,
    pub failed: bool,
    pub held_since: Option<f64>,
    pub ambig: bool,
    lo_off: usize,
    lcell: Option<Point>,
    rcell: Option<Point>,
    row0: Option<usize>,
    rounds: u8,
    t0: f64,
    wait: Option<(f64, Obs)>,
    seen: Option<(f64, Obs)>,
    lost: Option<f64>,
    text: String,
    stages: VecDeque<Vec<u8>>,
    pasted: bool,
    xfolds: Vec<(usize, ExpectedSep)>,
}
pub fn same_text(a: &str, b: &str) -> bool {
    ps::normalized_text(a).trim_end_matches('\n') == ps::normalized_text(b).trim_end_matches('\n')
}
fn offset(im: &InputMap, i: usize) -> usize {
    im.clusters.iter().take(i).map(|s| s.chars().count()).sum()
}
fn content(im: &InputMap) -> &str {
    im.text.as_deref().unwrap_or_default()
}
pub fn matches(im: &InputMap, expected: &str, folds: &[(usize, ExpectedSep)]) -> bool {
    if content(im) == expected {
        return true;
    }
    let off = offset(im, im.cursor.unwrap_or(0));
    let aligned = fold_align(im, expected, folds);
    let row = pytext::head(content(im), off).matches('\n').count() as i64 + aligned.shift(off);
    let mut lines = expected.split('\n');
    for (i, x) in aligned.text.split('\n').enumerate() {
        let Some(y) = lines.next() else { return false };
        if x != y && (i as i64 == row || x.trim_end_matches(' ') != y.trim_end_matches(' ')) {
            return false;
        }
    }
    lines.next().is_none()
}
pub fn missing_chunk(im: &InputMap, expected: &str) -> Option<String> {
    let got = content(im);
    let head = pytext::head(got, offset(im, im.cursor?));
    let tail = got.get(head.len()..)?;
    let s = expected.strip_prefix(head)?.strip_suffix(tail)?;
    (!s.is_empty()).then(|| s.into())
}
fn cleared(im: &InputMap) -> bool {
    content(im).is_empty() || im.cursor == Some(0) && pr::is_empty_box(im.text.as_deref())
}
fn splice(s: &str, at: usize, remove: usize, insert: &str) -> String {
    let mut out = pytext::head(s, at).to_owned();
    out.push_str(insert);
    out.extend(s.chars().skip(at.saturating_add(remove)));
    out
}
fn obs(im: &InputMap) -> Obs {
    (im.cursor, im.text.clone())
}
fn spot(im: &InputMap, i: usize) -> bool {
    i != usize::MAX && same_spot(im, im.cursor, Some(i))
}
fn stages(im: &InputMap) -> VecDeque<Vec<u8>> {
    pr::clear_stages(&fold_rows_text(im)).into()
}
impl Ed {
    pub fn busy(&self) -> bool {
        !self.phase.is_empty()
    }
    fn start(
        op: &str,
        sel: Option<&Sel>,
        v: View,
        now: f64,
        text: &str,
        undo: Option<&str>,
    ) -> (Self, Vec<Action>) {
        let pass = || (Self::default(), vec![Action::Pass]);
        if !OPS.contains(&op) {
            return (Self::default(), vec![]);
        }
        let mut e = Self {
            op: op.into(),
            t0: now,
            ..Default::default()
        };
        if op == "undo" {
            let (Some(im), Some(undo)) = (v.imap.filter(|_| v.readable()), undo) else {
                return pass();
            };
            e.before = content(im).into();
            e.expected = undo.into();
            e.phase = "whole";
            e.branch.push("undo");
            e.stages = stages(im);
            return e.whole_next(im, now);
        }
        if let Some(why) = v.refusal() {
            return (Self::default(), vec![Action::Pass, Action::Notice(why)]);
        }
        let (Some(mut s), Some(im)) = (sel.cloned(), v.imap) else {
            return pass();
        };
        let n = s.sync(im);
        let (Some(a), Some(_), Some(cur)) = (s.anchor, s.head, im.cursor) else {
            return pass();
        };
        if s.text.as_ref() != Some(&n.text) {
            return pass();
        }
        let h = n.reread(cur, s.head);
        let (l, r) = (a.min(h), a.max(h));
        let (lo, hi) = (n.raw(l), n.raw(r));
        if lo >= hi || hi > im.clusters.len() {
            return pass();
        }
        e.lo = lo;
        e.hi = hi;
        e.before = im.clusters.concat();
        e.expected = im.clusters[..lo].concat() + &im.clusters[hi..].concat();
        e.lo_off = offset(im, lo);
        let end = offset(im, hi);
        let amb = fold_ambig_offsets(im);
        e.ambig = !amb.is_empty();
        for (o, sep) in fold_offsets(im) {
            if o < e.lo_off || o >= end {
                let kind = if amb.contains(&o) {
                    ExpectedSep::Unsure
                } else if sep == Sep::Space {
                    ExpectedSep::Space
                } else {
                    ExpectedSep::Cut
                };
                e.xfolds.push((
                    if o < e.lo_off {
                        o
                    } else {
                        o - (end - e.lo_off)
                    },
                    kind,
                ))
            }
        }
        let raw = ps::Norm::new(im, &[]);
        e.lcell = raw.pos(lo);
        e.rcell = raw.pos(hi);
        e.row0 = im.cells.first().map(|c| c.row);
        e.text = text.into();
        e.branch.push("bulk");
        let mut out = vec![Action::Psel];
        if op == "cut" {
            out.push(Action::Copy(s.fold_text(im, &n, l, r)))
        }
        let cur = n.raw(h);
        if cur != hi {
            e.phase = "to_r";
            e.wait = Some((now, obs(im)));
            out.push(Action::Send(b"\x1b[C".repeat(hi - cur)))
        } else {
            out.push(e.backspace(im, now, hi - lo, true))
        }
        (e, out)
    }
    fn backspace(&mut self, im: &InputMap, now: f64, rem: usize, bulk: bool) -> Action {
        let n = self.hi.saturating_sub(self.lo);
        let k = if bulk && n > 2 { n - 2 } else { rem.min(4) }.max(1);
        self.phase = "bs";
        self.sent = self.sent.saturating_add(k);
        if self.sent > n && !self.branch.contains(&"extra") {
            self.branch.push("extra")
        }
        self.wait = Some((now, obs(im)));
        self.seen = None;
        Action::Send(vec![127; k])
    }
    fn settled(&mut self, im: &InputMap, now: f64) -> bool {
        let cur = obs(im);
        let at = match &self.seen {
            Some((at, o)) if o == &cur => *at,
            _ => {
                self.seen = Some((now, cur.clone()));
                now
            }
        };
        match &self.wait {
            Some((t, o)) if o == &cur => now - t >= 0.5,
            _ => now - at >= 0.05,
        }
    }
    fn finish(self) -> (Self, Vec<Action>) {
        (
            Self::default(),
            vec![
                Action::Release,
                Action::Done(self.branch, self.failed, false),
            ],
        )
    }
    fn abort(mut self) -> (Self, Vec<Action>) {
        self.failed = true;
        self.branch.push("abort");
        self.finish()
    }
    fn draft(mut self) -> (Self, Vec<Action>) {
        self.branch.push("draft");
        let mut out = if self.op == "undo" {
            vec![Action::Release]
        } else {
            vec![
                Action::Drop,
                Action::Draft(
                    splice(&self.expected, self.lo_off, 0, &self.text),
                    self.lo_off,
                    self.text,
                ),
            ]
        };
        out.extend([
            Action::Notice("drift"),
            Action::Done(self.branch, true, false),
        ]);
        (Self::default(), out)
    }
    fn timeout(self) -> (Self, Vec<Action>) {
        if self.phase == "to_r" && self.sent == 0 {
            self.abort()
        } else {
            self.draft()
        }
    }
    fn send(mut self, im: &InputMap, now: f64, a: Action) -> (Self, Vec<Action>) {
        self.wait = Some((now, obs(im)));
        self.seen = None;
        (self, vec![a])
    }
    fn recover(mut self, im: &InputMap, now: f64) -> (Self, Vec<Action>) {
        self.failed = true;
        if let Some(chunk) =
            missing_chunk(im, &self.expected).filter(|_| !self.branch.contains(&"chunk"))
        {
            self.phase = "chunk";
            self.branch.push("chunk");
            self.rounds = 0;
            return self.send(im, now, Action::Paste(chunk));
        }
        self.whole(im, now)
    }
    fn whole(mut self, im: &InputMap, now: f64) -> (Self, Vec<Action>) {
        if self.ambig || self.branch.contains(&"whole") {
            return self.draft();
        }
        self.phase = "whole";
        self.branch.push("whole");
        self.rounds = 0;
        self.pasted = false;
        self.stages = stages(im);
        self.whole_next(im, now)
    }
    fn whole_next(mut self, im: &InputMap, now: f64) -> (Self, Vec<Action>) {
        if cleared(im) {
            self.stages.clear()
        }
        while let Some(data) = self.stages.pop_front() {
            if pr::is_end_stage(&data) && im.cursor.is_some_and(|i| i >= im.clusters.len()) {
                continue;
            }
            return self.send(im, now, Action::Send(data));
        }
        self.pasted = true;
        self.wait = Some((now, obs(im)));
        self.seen = None;
        if !self.expected.is_empty() {
            let data = self.expected.clone();
            return (self, vec![Action::Paste(data)]);
        }
        if cleared(im) {
            return self.whole_done(im, now);
        }
        (self, vec![])
    }
    fn whole_done(mut self, im: &InputMap, now: f64) -> (Self, Vec<Action>) {
        if self.op == "undo" {
            self.failed = false;
            return self.finish();
        }
        self.phase = "to_l";
        self.rounds = 0;
        self.to_left(im, now)
    }
    fn to_left(self, im: &InputMap, now: f64) -> (Self, Vec<Action>) {
        if spot(im, self.lo) {
            return self.finish();
        }
        let Some(cur) = im.cursor else {
            return self.draft();
        };
        let data = ps::arrows(cur, self.lo);
        self.send(im, now, Action::Send(data))
    }
    fn screen(mut self, v: View, now: f64) -> (Self, Vec<Action>) {
        if !self.busy() {
            return (self, vec![]);
        }
        // 외부에서 바꾼 범위로 무제한 키를 만들지 않는다.
        if self.phase == "to_r" && (self.hi > self.before.len() || self.lo > self.hi) {
            return self.abort();
        }
        if now - self.t0 > 3.0 {
            return self.timeout();
        }
        if self.phase == "to_r" && self.held_since.is_some_and(|t| now - t > 0.4) {
            self.branch.push("unverified");
            return (
                Self::default(),
                vec![
                    Action::Release,
                    Action::Notice("unverified"),
                    Action::Done(self.branch, false, true),
                ],
            );
        }
        let Some(im) = v.imap.filter(|_| v.readable()) else {
            if now - *self.lost.get_or_insert(now) > 1.0 {
                return self.timeout();
            }
            return (self, vec![]);
        };
        self.lost = None;
        if !self.settled(im, now) {
            return (self, vec![]);
        }
        let cur = im.cursor.unwrap_or_default();
        let cell = v.xy.and_then(|(x, y)| x.map(|x| (y, x)));
        let valid = || matches(im, &self.expected, &self.xfolds);
        match self.phase {
            "to_r" => {
                let same = same_text(content(im), &self.before);
                if spot(im, self.hi) && cell.zip(self.rcell).is_none_or(|(a, b)| a == b) && same {
                    self.rounds = 0;
                    let a = self.backspace(im, now, self.hi.saturating_sub(self.lo), true);
                    return (self, vec![a]);
                }
                if !same || self.rounds >= 8 || cur > self.hi {
                    return self.abort();
                }
                self.rounds += 1;
                let data = b"\x1b[C".repeat(self.hi - cur);
                self.send(im, now, Action::Send(data))
            }
            "bs" => {
                // 입력 줄 수가 바뀌면 박스의 첫 행도 움직인다.
                let left = self.lcell.and_then(|(r, c)| {
                    Some((
                        r.saturating_sub(self.row0?)
                            .saturating_add(im.cells.first()?.row),
                        c,
                    ))
                });
                let prefix = im
                    .clusters
                    .iter()
                    .take(self.lo)
                    .map(String::as_str)
                    .collect::<String>();
                let same = same_text(&prefix, pytext::head(&self.before, self.lo_off));
                let at = spot(im, self.lo) && cell.zip(left).is_none_or(|(a, b)| a == b) && same;
                let past = cell.zip(left).is_some_and(|(a, b)| a < b)
                    || cur < self.lo
                    || !same && im.clusters.len() >= self.lo;
                if at || past {
                    if (valid() || self.expected.is_empty() && cleared(im)) && spot(im, self.lo) {
                        return self.finish();
                    }
                    return self.recover(im, now);
                }
                if cur > self.hi && !spot(im, self.hi) {
                    return self.draft();
                }
                if cur <= self.lo
                    || self.sent
                        >= self
                            .hi
                            .saturating_sub(self.lo)
                            .saturating_mul(2)
                            .saturating_add(4)
                {
                    return self.recover(im, now);
                }
                let a = self.backspace(im, now, cur - self.lo, false);
                (self, vec![a])
            }
            "chunk" => {
                if valid() && spot(im, self.lo) {
                    self.finish()
                } else {
                    self.whole(im, now)
                }
            }
            "whole" => {
                if !self.pasted {
                    if self.stages.is_empty() && !cleared(im) {
                        if self.rounds >= 1 {
                            return self.draft();
                        }
                        self.rounds += 1;
                        self.stages = stages(im)
                    }
                    return self.whole_next(im, now);
                }
                if valid() || self.expected.is_empty() && (cleared(im) || cur == 0) {
                    return self.whole_done(im, now);
                }
                if self.wait.as_ref().is_some_and(|w| now - w.0 < 1.0) {
                    (self, vec![])
                } else {
                    self.draft()
                }
            }
            "to_l" => {
                if self.rounds >= 8 && !spot(im, self.lo) {
                    return self.draft();
                }
                self.rounds += 1;
                self.to_left(im, now)
            }
            _ => (self, vec![]),
        }
    }
}
pub fn step(mut state: Ed, event: Event) -> (Ed, Vec<Action>) {
    match event {
        Event::Start {
            op,
            sel,
            view,
            now,
            text,
            undo,
        } => Ed::start(op, sel, view, now, text, undo),
        Event::Screen(v, t) => state.screen(v, t),
        Event::Hold(t) => {
            if state.busy() {
                state.held_since.get_or_insert(t);
            }
            (state, vec![])
        }
    }
}

pub struct ViewIn<'a> {
    pub lines: &'a [String],
    pub cursor: (usize, usize),
    pub cursor_hidden: bool,
    pub claude: bool,
    pub sync: bool,
    pub mouse: (u8, bool),
    pub session_id: Option<&'a str>,
    /// 서버 격자의 셀과 실제 줄바꿈 표지로 만든 지도. 판독 실패는 None이다.
    pub imap: Option<InputMap>,
}
#[derive(Debug, PartialEq)]
pub enum Act {
    Write(Vec<u8>),
    Paste(String),
    /// 원래 입력을 통과시킨다. 이 걸음의 새 상태에는 user_input을 다시 적용하지 않는다.
    Pass,
    Cells,
    Copy {
        client: u64,
        token: Option<Value>,
        text: String,
    },
    Reply {
        client: u64,
        msg: Value,
    },
    Notice {
        client: u64,
        key: String,
        ko: String,
        sev: &'static str,
    },
    ReplayInput {
        client: u64,
        msg: Value,
    },
    ReplayPaste {
        client: u64,
        text: String,
    },
}
#[derive(Default)]
pub struct PromptPane {
    sel: Sel,
    cells: Cells,
    known_vim: bool,
    native: Option<vim::Selection>,
    raw_pending: bool,
    task: Option<vim::Task>,
    off: Option<(Option<String>, f64)>,
    fails: usize,
    noticed: BTreeSet<&'static str>,
    copy_to: Option<(u64, Option<Value>)>,
    seq: Option<u64>,
    ed: Ed,
    gate: Option<Vec<Act>>,
    pending: Option<f64>,
    held: Option<f64>,
    client: u64,
    token: Option<Value>,
    op: String,
    text: String,
    before: Option<String>,
    undo: Option<(String, String)>,
    undo_pending: Option<(String, f64)>,
    undo_seq: Option<u64>,
}
fn cell_value(v: &Value) -> Option<Point> {
    let [a, b] = v.as_array()?.as_slice() else {
        return None;
    };
    let (r, x) = (a.as_u64()?, b.as_u64()?);
    (r < 10000 && x < 10000).then_some((r as usize, x as usize))
}
fn notice(client: u64, key: &str, edit: bool) -> Act {
    let ko = match (edit, key) {
        (true, "drift") => "직접 편집이 어긋났습니다 — esc Ins 로 이어서 고치세요",
        (true, "unverified") => {
            "직접 편집을 검증하지 못했습니다(화면이 늦게 따라옴) — 프롬프트를 확인하세요"
        }
        (true, _) => {
            "이 패널에서 직접 편집이 연달아 어긋나 직접 선택을 껐습니다(키 번역은 그대로) — esc Ins 작성창을 쓰세요"
        }
        (_, "empty") => "프롬프트가 비어 있어 고를 글이 없습니다",
        (_, "vim") => "vim 모드에서는 직접 선택을 쓰지 않습니다 — Claude 의 v 선택을 쓰세요",
        (_, "not_prompt") => {
            "Claude 가 프롬프트 입력 상태가 아니라(대화상자·메뉴) 직접 선택을 쓸 수 없습니다"
        }
        (_, "sync") => "입력 동기화 중에는 직접 선택을 쓸 수 없습니다",
        (_, "popup") => "자동완성 목록(/ 명령 · @ 파일)이 떠 있어 직접 선택을 쓰지 않습니다",
        (_, "off") => {
            "이 패널은 직접 편집이 연달아 어긋나 직접 선택을 껐습니다 — esc Ins 작성창을 쓰세요"
        }
        _ => {
            "입력박스를 정확히 읽을 수 없어(붙여넣기 자리표시자·넘친 입력·커서 밖 등) 직접 선택을 쓸 수 없습니다 — esc Ins 작성창에서 고치세요"
        }
    };
    Act::Notice {
        client,
        key: format!("ccmsg.{}_{key}", if edit { "pedit" } else { "psel" }),
        ko: ko.into(),
        sev: if edit { "warn" } else { "info" },
    }
}
fn printable(c: char) -> bool {
    if c.is_ascii() {
        return !c.is_ascii_control();
    }
    // Rust의 유니코드 표를 쓴다. 앞에 글자를 두어 결합 부호도 그대로 읽는다.
    let mut buf = [b'x'; 5];
    let len = c.encode_utf8(&mut buf[1..]).len();
    std::str::from_utf8(&buf[..=len]).is_ok_and(|s| s.escape_debug().nth(1) == Some(c))
}
fn held_text(items: &[Act]) -> String {
    let mut out = String::new();
    for item in items {
        match item {
            Act::ReplayPaste { text, .. } => {
                out.push_str(&text.replace("\r\n", "\n").replace('\r', "\n"))
            }
            Act::ReplayInput { msg, .. } if msg["mouse"] != true => {
                let Some(data) = msg["data"].as_str().and_then(|s| STANDARD.decode(s).ok()) else {
                    continue;
                };
                let s = data
                    .utf8_chunks()
                    .map(|part| part.valid())
                    .collect::<String>()
                    .replace("\x1b[200~", "")
                    .replace("\x1b[201~", "");
                let mut chars = s.chars().peekable();
                while let Some(c) = chars.next() {
                    match c {
                        '\x1b' => match chars.next() {
                            Some('[') => {
                                // 미완성 CSI는 ESC와 '['만 뺀다.
                                let mut tail = chars.clone();
                                while tail
                                    .next_if(|c| c.is_ascii_digit() || ";?<=>".contains(*c))
                                    .is_some()
                                {}
                                while tail.next_if(|c| (' '..='/').contains(c)).is_some() {}
                                if tail.next_if(|c| ('@'..='~').contains(c)).is_some() {
                                    chars = tail
                                }
                            }
                            Some('O') => {
                                chars.next();
                            }
                            _ => {}
                        },
                        '\x7f' | '\x08' => {
                            out.pop();
                        }
                        '\n' => out.push(c),
                        _ if printable(c) => out.push(c),
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }
    out
}
impl PromptPane {
    pub fn cells(&self) -> &[(usize, usize, usize)] {
        &self.cells
    }
    pub fn undo_ready(&self) -> bool {
        self.undo.is_some()
    }
    fn view<'a>(&mut self, v: &'a ViewIn, now: f64) -> View<'a> {
        let (x, y) = v.cursor;
        let region = input_region(v.lines, Some(y)).unwrap_or((0, 0));
        let mut blocked = if v.sync {
            Some("sync")
        } else if !v.claude || edit_keys::menu_near_box(v.lines, region) {
            Some("not_prompt")
        } else {
            None
        };
        let mode = vim::screen_mode(v.lines, y, self.known_vim);
        if blocked.is_none() && mode != "unknown" {
            self.known_vim = true
        }
        if let Some((sid, t)) = &self.off {
            let changed = sid.as_deref() != v.session_id;
            if changed || now - t >= 300.0 {
                self.fails = usize::from(!changed);
                self.off = None;
                self.noticed.remove("off");
            }
        }
        if blocked.is_none() {
            if self.off.is_some() {
                blocked = Some("off")
            } else if self.known_vim
                || v.lines.iter().any(|s| s.contains("-- ")) && vim::uncertain_footer(v.lines, y)
            {
                blocked = Some("vim")
            }
        }
        // 숨은 커서의 열을 가진 오래된 지도로 편집하지 않는다.
        if blocked.is_none()
            && v.cursor_hidden
            && v.imap
                .as_ref()
                .is_some_and(|im| im.cursor.is_some() && im.lossy.is_empty())
        {
            blocked = Some("cursor_off");
        }
        View {
            imap: v.imap.as_ref(),
            blocked,
            xy: Some(((!v.cursor_hidden).then_some(x), y)),
            mouse: v.mouse,
            vim_mode: mode,
        }
    }
    fn once(&mut self, client: u64, why: &'static str, out: &mut Vec<Act>) {
        let key = match why {
            "empty" | "vim" | "sync" | "popup" | "off" | "not_prompt" => why,
            _ => "lossy",
        };
        if self.noticed.insert(key) {
            out.push(notice(client, key, false))
        }
    }
    fn publish(&mut self, c: Cells, out: &mut Vec<Act>) {
        if c != self.cells {
            self.cells = c;
            out.push(Act::Cells)
        }
    }
    fn selection(
        &mut self,
        event: ps::Event,
        to: Option<(u64, Option<Value>)>,
        out: &mut Vec<Act>,
    ) {
        let (s, actions) = ps::step(std::mem::take(&mut self.sel), event);
        self.sel = s;
        let mut changed = false;
        for a in actions {
            match a {
                ps::Action::Send(b) => out.push(Act::Write(b)),
                ps::Action::Pass => out.push(Act::Pass),
                ps::Action::Psel(c) => {
                    if self.cells != c {
                        self.cells = c;
                        changed = true
                    }
                }
                ps::Action::Notice(why) => {
                    if let Some((client, _)) = to {
                        self.once(client, why, out)
                    }
                }
                ps::Action::Copy(text) => {
                    if let Some((client, token)) = to.clone().or_else(|| self.copy_to.take()) {
                        out.push(Act::Copy {
                            client,
                            token,
                            text,
                        })
                    }
                }
            }
        }
        if to.is_some() && self.sel.anchor.is_some() {
            self.noticed.clear()
        }
        if changed {
            out.push(Act::Cells)
        }
    }
    pub fn motion(
        &mut self,
        client: u64,
        token: Option<Value>,
        motion: &str,
        cell: Option<&Value>,
        from: Option<&Value>,
        v: &ViewIn,
        now: f64,
    ) -> Vec<Act> {
        let mut out = vec![];
        if ps::GESTURES.contains(&motion) {
            let Some(c) = cell.and_then(cell_value) else {
                return out;
            };
            let f = from.and_then(cell_value);
            if from.is_some() && f.is_none() {
                return out;
            }
            let view = self.view(v, now);
            self.selection(
                ps::Event::Mouse(motion, c, f, view, now),
                Some((client, token)),
                &mut out,
            );
            return out;
        }
        if !ps::valid(motion) {
            return out;
        }
        let view = if motion == "clear" && self.native.is_none() {
            View::default()
        } else {
            self.view(v, now)
        };
        if view.blocked == Some("vim") || self.native.is_some() {
            if !vim::ready(view, self.native.as_ref()) {
                if self.task.is_none() && self.native.take().is_some() {
                    self.publish(vec![], &mut out)
                }
            } else if let Some(im) = view.imap.filter(|_| self.gate.is_none()) {
                if let Some(s) = self.native.as_ref().filter(|_| motion == "copy") {
                    return vec![Act::Copy {
                        client,
                        token,
                        text: s.copy(),
                    }];
                }
                match vim::Task::select(im, self.native.as_ref(), motion) {
                    vim::Start::Run(task) => return self.begin_vim(task, view, now),
                    vim::Start::Skip => return out,
                    vim::Start::Pass => {}
                }
            }
            if !matches!(motion, "clear" | "copy") {
                out.push(Act::Pass)
            }
            return out;
        }
        self.selection(
            ps::Event::Motion(motion, view, now),
            Some((client, token.clone())),
            &mut out,
        );
        if motion == "copy"
            && self.sel.copying()
            && !out.iter().any(|a| matches!(a, Act::Copy { .. }))
        {
            self.copy_to = Some((client, token))
        }
        out
    }
    fn begin_vim(&mut self, task: vim::Task, v: View, now: f64) -> Vec<Act> {
        self.task = Some(task);
        self.gate = Some(vec![]);
        let mut out = vec![];
        self.advance_vim(v, now, &mut out);
        out
    }
    fn advance_vim(&mut self, v: View, now: f64, out: &mut Vec<Act>) {
        let Some(t) = &mut self.task else { return };
        match t.advance(v, now) {
            vim::Progress::Wait => {}
            vim::Progress::Write(b) => out.push(Act::Write(b)),
            vim::Progress::Done(s, c, data) => {
                let pass = t.pass;
                self.task = None;
                if let Some(b) = data {
                    out.push(Act::Write(b))
                }
                self.native = s;
                self.publish(c, out);
                self.release(out);
                if pass {
                    out.push(Act::Pass)
                }
            }
        }
    }
    pub fn user_input(&mut self) -> Vec<Act> {
        let mut out = vec![];
        if self.sel.active() {
            self.selection(ps::Event::Input, None, &mut out);
            self.copy_to = None;
            self.publish(vec![], &mut out)
        }
        out
    }
    fn hold(&mut self, a: Act, now: f64) -> bool {
        let Some(g) = &mut self.gate else {
            return false;
        };
        g.push(a);
        if self.ed.busy() {
            self.ed.held_since.get_or_insert(now);
        } else if self.pending.is_some() {
            self.held.get_or_insert(now);
        }
        true
    }
    pub fn hold_input(&mut self, client: u64, msg: &Value, now: f64) -> bool {
        // 이 호출에는 화면이 없으므로 다음 tick에서 VISUAL을 다시 확인한다.
        if self.native.is_some() && self.gate.is_none() {
            self.raw_pending = true;
            self.gate = Some(vec![]);
        }
        self.hold(
            Act::ReplayInput {
                client,
                msg: msg.clone(),
            },
            now,
        )
    }
    pub fn hold_paste(&mut self, client: u64, text: &str, now: f64) -> bool {
        !text.is_empty()
            && self.hold(
                Act::ReplayPaste {
                    client,
                    text: text.into(),
                },
                now,
            )
    }
    fn release(&mut self, out: &mut Vec<Act>) {
        self.held = None;
        out.extend(self.gate.take().unwrap_or_default())
    }
    fn raw_tick(&mut self, view: View, out: &mut Vec<Act>) {
        self.raw_pending = false;
        if !vim::ready(view, self.native.as_ref()) || self.native.is_none() {
            self.native = None;
            self.publish(vec![], out);
            self.release(out);
            return;
        }
        let (Some(s), Some(im)) = (self.native.as_ref(), view.imap) else {
            self.release(out);
            return;
        };
        let mut held = self.gate.take().unwrap_or_default().into_iter().peekable();
        while let Some(Act::ReplayInput { client, msg }) = held.peek() {
            let ctrl_c = [b"\x03".as_slice(), b"\x1b[99;5u", b"\x1b[99;5:1u"];
            if !ctrl_c.iter().any(|b| msg["data"] == STANDARD.encode(b)) {
                break;
            }
            out.push(Act::Reply {
                client: *client,
                msg: json!({"t":"clipboard","src":"user","data":STANDARD.encode(s.copy())}),
            });
            held.next();
        }
        if held.peek().is_some() {
            self.gate = Some(held.collect());
            if let vim::Start::Run(task) = vim::Task::select(im, Some(s), "clear") {
                self.task = Some(task);
            } else {
                self.release(out);
            }
        }
    }
    // 원래 바이트가 없는 호출에서는 대체 글자의 UTF-8을 첫 입력으로 보관한다.
    pub fn edit(
        &mut self,
        client: u64,
        token: Option<Value>,
        op: &str,
        text: Option<&Value>,
        v: &ViewIn,
        now: f64,
    ) -> Vec<Act> {
        let mut out = vec![];
        if !OPS.contains(&op) {
            return out;
        }
        let typed = text.and_then(Value::as_str).unwrap_or_default();
        if self.ed.busy() || self.pending.is_some() {
            if op != "cut" {
                if op == "replace" && !typed.is_empty() {
                    self.hold_input(
                        client,
                        &json!({"t":"input","data":STANDARD.encode(typed)}),
                        now,
                    );
                } else {
                    out.push(Act::Pass)
                }
            }
            return out;
        }
        if self.native.is_some() {
            let view = self.view(v, now);
            if let (Some(im), Some(s)) = (view.imap, self.native.as_ref()) {
                if vim::ready(view, Some(s)) && self.gate.is_none() {
                    if op == "delete"
                        || op == "replace"
                            && text.is_some_and(Value::is_string)
                            && typed.chars().all(printable)
                    {
                        return self.begin_vim(
                            vim::Task::edit(im, s, (op == "replace").then_some(typed)),
                            view,
                            now,
                        );
                    }
                    if let vim::Start::Run(mut task) = vim::Task::select(im, Some(s), "clear") {
                        task.pass = op != "cut";
                        return self.begin_vim(task, view, now);
                    }
                }
            }
            if self.task.is_none() {
                self.native = None;
                self.publish(vec![], &mut out)
            }
            if op != "cut" {
                out.push(Act::Pass)
            }
            return out;
        }
        if self.task.is_some() {
            if op != "cut" {
                out.push(Act::Pass)
            }
            return out;
        }
        self.client = client;
        self.op = op.into();
        self.token = token;
        self.text = typed.into();
        self.pending = Some(now);
        self.gate = Some(vec![]);
        if op == "replace" && !typed.is_empty() {
            self.hold_input(
                client,
                &json!({"t":"input","data":STANDARD.encode(typed)}),
                now,
            );
        }
        self.try_start(v, now, &mut out);
        out
    }
    fn try_start(&mut self, v: &ViewIn, now: f64, out: &mut Vec<Act>) {
        let Some(at) = self.pending else { return };
        if (self.sel.waiting() || self.sel.queued() > 0) && now - at <= 1.0 {
            return;
        }
        self.pending = None;
        let view = self.view(v, now);
        let undo = self
            .undo
            .as_ref()
            .filter(|(_, after)| view.imap.is_some_and(|m| same_text(content(m), after)))
            .map(|x| x.0.as_str());
        let (mut ed, actions) = Ed::start(&self.op, Some(&self.sel), view, now, &self.text, undo);
        if actions.contains(&Action::Pass) {
            if self.op != "cut" {
                out.push(Act::Pass)
            }
            if self.op == "replace" && !self.text.is_empty() {
                if let Some(g) = self.gate.as_mut().filter(|g| !g.is_empty()) {
                    g.remove(0);
                }
            }
            self.release(out);
            for a in actions {
                if let Action::Notice(why) = a {
                    self.once(self.client, why, out)
                }
            }
            return;
        }
        self.before = if ed.ambig {
            None
        } else {
            view.imap.and_then(|im| im.text.clone())
        };
        ed.held_since = self.held;
        self.ed = ed;
        self.apply(actions, v, now, out)
    }
    fn reply(&self, result: &str, branch: &[&str], text: Option<String>) -> Act {
        // 패널 ID는 호출자가 회신을 보낼 때 채운다.
        let mut msg = json!({"t":REPLY,"op":self.op,"result":result,"branch":branch});
        if let Some(s) = text {
            msg["text"] = Value::String(s)
        }
        Act::Reply {
            client: self.client,
            msg,
        }
    }
    fn clear_undo(&mut self, out: &mut Vec<Act>) {
        self.undo_pending = None;
        if self.undo.take().is_some() {
            out.push(Act::Cells)
        }
    }
    fn apply(&mut self, actions: Vec<Action>, v: &ViewIn, now: f64, out: &mut Vec<Act>) {
        let client = self.client;
        let mut dropped = vec![];
        let branch = actions
            .iter()
            .find_map(|a| {
                if let Action::Done(b, ..) = a {
                    Some(b.clone())
                } else {
                    None
                }
            })
            .unwrap_or_default();
        for a in actions {
            match a {
                Action::Send(b) => out.push(Act::Write(b)),
                Action::Paste(s) => out.push(Act::Paste(s)),
                Action::Psel => {
                    self.sel = Sel::default();
                    self.publish(vec![], out)
                }
                Action::Copy(text) => out.push(Act::Copy {
                    client,
                    token: self.token.clone(),
                    text,
                }),
                Action::Release => self.release(out),
                Action::Drop => {
                    dropped = self.gate.take().unwrap_or_default();
                    self.held = None
                }
                Action::Draft(mut text, at, opener) => {
                    let held = held_text(&dropped);
                    if !held.is_empty() {
                        text = splice(&text, at, opener.chars().count(), &held)
                    }
                    out.push(self.reply("draft", &branch, Some(text)))
                }
                Action::Notice(key) => out.push(notice(client, key, true)),
                Action::Done(b, failed, unverified) => {
                    if !b.contains(&"draft") {
                        out.push(self.reply(
                            if b.contains(&"abort") {
                                "abort"
                            } else if unverified {
                                "unverified"
                            } else if failed {
                                "recovered"
                            } else {
                                "ok"
                            },
                            &b,
                            None,
                        ))
                    }
                    if !unverified {
                        self.fails = if failed {
                            self.fails.saturating_add(1)
                        } else {
                            0
                        };
                        if self.fails >= 2 && self.off.is_none() {
                            self.off = Some((v.session_id.map(str::to_owned), now));
                            self.noticed.insert("off");
                            out.push(notice(client, "off", true))
                        }
                    }
                    if let Some(before) = self
                        .before
                        .take()
                        .filter(|_| self.op != "undo" && !failed && !unverified)
                    {
                        self.undo_pending = Some((before, now))
                    } else {
                        self.clear_undo(out)
                    }
                }
                Action::Pass => out.push(Act::Pass),
            }
        }
    }
    fn sel_tick(&self, seq: u64) -> bool {
        self.sel.waiting()
            || self.sel.queued() > 0
            || self.sel.anchor.is_some() && (self.sel.lost.is_some() || self.seq != Some(seq))
    }
    pub fn needs_tick(&self, feed_seq: u64) -> bool {
        self.sel_tick(feed_seq)
            || self.raw_pending
            || self.task.is_some()
            || self.pending.is_some()
            || self.ed.busy()
            || self.undo_pending.is_some()
            || self.undo.is_some() && self.undo_seq != Some(feed_seq)
    }
    pub fn tick(&mut self, v: &ViewIn, feed_seq: u64, now: f64) -> Vec<Act> {
        let mut out = vec![];
        if self.raw_pending {
            let view = self.view(v, now);
            self.raw_tick(view, &mut out);
        }
        if self.sel_tick(feed_seq) {
            self.seq = Some(feed_seq);
            let view = self.view(v, now);
            self.selection(ps::Event::Screen(view, now), None, &mut out)
        }
        if self.task.is_some() {
            let view = self.view(v, now);
            self.advance_vim(view, now, &mut out)
        }
        self.try_start(v, now, &mut out);
        if self.ed.busy() {
            let view = self.view(v, now);
            let (ed, a) = step(std::mem::take(&mut self.ed), Event::Screen(view, now));
            self.ed = ed;
            self.apply(a, v, now, &mut out);
        } else if let Some((_, t)) = &self.undo_pending {
            if now - t >= 0.3 {
                let view = self.view(v, now);
                if view.readable() {
                    if let (Some((before, _)), Some(im)) = (self.undo_pending.take(), view.imap) {
                        if self.undo.replace((before, content(im).into())).is_none() {
                            out.push(Act::Cells)
                        }
                    }
                }
            }
        } else if self.undo.is_some() && self.undo_seq != Some(feed_seq) {
            self.undo_seq = Some(feed_seq);
            let view = self.view(v, now);
            if !view.readable()
                || self
                    .undo
                    .as_ref()
                    .zip(view.imap)
                    .is_none_or(|((_, after), im)| !same_text(content(im), after))
            {
                self.clear_undo(&mut out)
            }
        }
        out
    }
}

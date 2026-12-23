//! 커서가 실제로 이동한 뒤에만 선택을 갱신한다.
use super::input_box::{CellPos, InputMap, Sep};
use super::pytext::is_space;
use std::collections::{BTreeSet, VecDeque};

pub type Point = (usize, usize);
pub type Cells = Vec<(usize, usize, usize)>;
pub const KEYS: [(&str, &str); 10] = [
    ("shift+left", "left"),
    ("shift+right", "right"),
    ("ctrl+shift+left", "word_left"),
    ("ctrl+shift+right", "word_right"),
    ("shift+home", "line_start"),
    ("shift+end", "line_end"),
    ("shift+up", "up"),
    ("shift+down", "down"),
    ("ctrl+shift+home", "start"),
    ("ctrl+shift+end", "end"),
];
pub const GESTURES: [&str; 3] = ["point", "drag", "word"];
pub const CAP: &str = "prompt_edit";
pub const SELECT_SETTING: &str = "claude-edit-select";
pub const SELECT_VALUES: [&str; 3] = ["off", "copy", "on"];
pub const SELECT_DEFAULT: &str = "on";
pub const CTRL_A_SETTING: &str = "claude-edit-ctrl-a";
pub const CTRL_A_VALUES: [&str; 3] = ["line", "smart", "select-all"];
pub const CTRL_A_DEFAULT: &str = "select-all";
pub const CTRL_A_KEY: &str = "ctrl+a";
pub const COPY_KEY: &str = "ctrl+c";
pub const CLICK: &str = "point";
pub const DOUBLE_CLICK_S: f64 = 0.4;
pub const MOTION_BYTES: [(&str, &[u8]); 6] = [
    ("left", b"\x1b[D"),
    ("right", b"\x1b[C"),
    ("word_left", b"\x1bb"),
    ("word_right", b"\x1bf"),
    ("line_start", b"\x01"),
    ("line_end", b"\x05"),
];
pub fn valid(m: &str) -> bool {
    KEYS.iter().any(|k| k.1 == m) || matches!(m, "ctrl_a" | "select_all" | "clear" | "copy")
}
fn bytes(m: &str) -> Vec<u8> {
    MOTION_BYTES
        .iter()
        .find(|k| k.0 == m)
        .map_or_else(Vec::new, |k| k.1.to_vec())
}
pub(super) fn arrows(a: usize, b: usize) -> Vec<u8> {
    bytes(if a > b { "left" } else { "right" }).repeat(a.abs_diff(b).min(400))
}
#[derive(Clone, Copy, Default)]
pub struct View<'a> {
    pub imap: Option<&'a InputMap>,
    pub blocked: Option<&'static str>,
    pub xy: Option<(Option<usize>, usize)>,
    pub mouse: (u8, bool),
    pub vim_mode: &'static str,
}
pub fn normalized_text(s: &str) -> String {
    s.split('\n')
        .map(|s| s.trim_end_matches(' '))
        .collect::<Vec<_>>()
        .join("\n")
}
pub fn autocomplete_open(im: &InputMap) -> bool {
    if im.text.as_deref().unwrap_or_default().starts_with('/') {
        return true;
    }
    let head: String = im
        .clusters
        .iter()
        .take(im.cursor.unwrap_or(0))
        .map(String::as_str)
        .collect();
    head.rsplit(is_space)
        .next()
        .is_some_and(|w| w.starts_with('@'))
}
impl View<'_> {
    pub fn readable(self) -> bool {
        self.blocked.is_none()
            && self
                .imap
                .is_some_and(|m| m.text.is_some() && m.lossy.is_empty() && m.cursor.is_some())
    }
    pub fn refusal(self) -> Option<&'static str> {
        if self.blocked.is_some() {
            return self.blocked;
        }
        let Some(m) = self.imap.filter(|m| m.text.is_some()) else {
            return Some("no_box");
        };
        m.lossy.iter().map(|l| l.as_str()).min().or_else(|| {
            if m.text.as_deref() == Some("") {
                Some("empty")
            } else if m.cursor.is_none() {
                Some("cursor_off")
            } else {
                autocomplete_open(m).then_some("popup")
            }
        })
    }
}
#[derive(Debug, PartialEq)]
pub enum Action {
    Send(Vec<u8>),
    Psel(Cells),
    Copy(String),
    Notice(&'static str),
    Pass,
}
pub enum Event<'a> {
    Motion(&'a str, View<'a>, f64),
    Screen(View<'a>, f64),
    Mouse(&'a str, Point, Option<Point>, View<'a>, f64),
    Input,
}
#[derive(Clone, Debug)]
enum Job {
    Key(String),
    Mouse(String, Point, Option<Point>, bool),
    Bare,
    Eol,
    Probe(usize),
    Fold(usize),
    FoldEnd(usize, usize),
    Save,
    Back,
}
#[derive(Clone, Debug)]
struct Wait {
    deadline: f64,
    before: usize,
    expect: Option<usize>,
    target: Option<usize>,
    rounds: u8,
    eol: bool,
    fold: Option<Point>,
}
#[derive(Clone, Debug, Default)]
pub struct Sel {
    pub anchor: Option<usize>,
    pub head: Option<usize>,
    pub text: Option<String>,
    pub psel: Cells,
    pub armed: bool,
    pub lost: Option<f64>,
    pub probe: Option<usize>,
    pub exact: BTreeSet<usize>,
    pub fhard: BTreeSet<usize>,
    pub fok: BTreeSet<usize>,
    pads: Vec<usize>,
    wait: Option<Wait>,
    queue: VecDeque<Job>,
}
// 화면에서 사라진 줄 끝 공백을 복원하고 두 인덱스 사이를 변환한다.
#[derive(Default)]
pub(super) struct Norm {
    pub cl: Vec<String>,
    cells: Vec<CellPos>,
    raws: Vec<usize>,
    expanded: Vec<usize>,
    starts: Vec<usize>,
    pads: Vec<usize>,
    pub text: String,
}
impl Norm {
    pub fn new(im: &InputMap, pads: &[usize]) -> Self {
        let mut n = Self::default();
        let mut a = 0;
        for line in im.clusters.split(|c| c == "\n") {
            let b = a + line.len();
            let vis = line.iter().rev().take_while(|s| *s == " ").count();
            let pad = vis.max(pads.get(n.starts.len()).copied().unwrap_or(0));
            n.starts.push(n.cl.len());
            n.pads.push(pad);
            for (i, c) in line.iter().enumerate() {
                n.expanded.push(n.cl.len());
                n.raws.push(a + i);
                n.cl.push(c.clone());
                n.cells
                    .push(im.cells.get(a + i).copied().unwrap_or(CellPos {
                        row: 0,
                        col: 0,
                        width: 0,
                    }));
            }
            n.expanded.push(n.cl.len());
            let extra = pad - vis;
            let (row, col) = if a == b && b < im.clusters.len() {
                im.cells.get(b).map(|c| (c.row, c.col)).unwrap_or_default()
            } else {
                n.pos(n.cl.len()).unwrap_or_default()
            };
            for j in 0..extra {
                n.raws.push(b);
                n.cl.push(" ".into());
                n.cells.push(CellPos {
                    row,
                    col: col.saturating_add(j),
                    width: 1,
                })
            }
            if b < im.clusters.len() {
                let mut cell = im
                    .cells
                    .get(b)
                    .copied()
                    .unwrap_or(CellPos { row, col, width: 0 });
                cell.col = cell.col.saturating_add(extra);
                n.cells.push(cell);
                n.raws.push(b);
                n.cl.push("\n".into());
            }
            a = b + 1;
        }
        n.text = normalized_text(&im.clusters.concat());
        n
    }
    pub fn raw(&self, i: usize) -> usize {
        self.raws
            .get(i)
            .copied()
            .unwrap_or(self.expanded.len().saturating_sub(1))
    }
    fn norm(&self, i: usize) -> usize {
        self.expanded
            .get(i)
            .or(self.expanded.last())
            .copied()
            .unwrap_or(0)
    }
    fn hidden(&self, i: usize) -> bool {
        super::input_box::hidden_space(&self.cl, &self.cells, i)
    }
    pub fn reread(&self, cur: usize, known: Option<usize>) -> usize {
        let h = self.norm(cur);
        known
            .filter(|&k| k.checked_add(1) == Some(h) && self.hidden(k))
            .unwrap_or(h)
    }
    fn line(&self, i: usize) -> usize {
        self.starts.partition_point(|&p| p <= i).saturating_sub(1)
    }
    fn end(&self, l: usize) -> usize {
        self.starts
            .get(l.saturating_add(1))
            .map_or(self.cl.len(), |s| s - 1)
    }
    pub fn pos(&self, p: usize) -> Option<Point> {
        if let Some(c) = self.cells.get(p) {
            return Some((c.row, c.col));
        }
        let c = self.cells.last()?;
        Some(if self.cl.last()?.as_str() == "\n" {
            (c.row.saturating_add(1), self.cells.first()?.col)
        } else {
            (c.row, c.col.saturating_add(c.width))
        })
    }
    pub fn spans(&self, a: usize, b: usize) -> Cells {
        let mut out: Cells = vec![];
        for c in self
            .cells
            .iter()
            .take(a.max(b))
            .skip(a.min(b))
            .filter(|c| c.width > 0)
        {
            let end = c.col.saturating_add(c.width);
            if let Some(last) = out.last_mut().filter(|x| x.0 == c.row && x.2 == c.col) {
                last.2 = end
            } else {
                out.push((c.row, c.col, end))
            }
        }
        out
    }
    fn spots(&self) -> impl Iterator<Item = (usize, usize, usize)> + '_ {
        (0..=self.cl.len()).filter_map(|p| self.pos(p).map(|(r, c)| (r, c, p)))
    }
    fn hit(&self, (row, col): Point) -> (usize, bool) {
        let mut spots = self.spots().filter(|s| s.0 == row).collect::<Vec<_>>();
        spots.sort_unstable();
        let Some(&(_, _, p)) = spots.iter().rev().find(|x| x.1 <= col).or(spots.first()) else {
            return (
                if self.spots().all(|x| x.0 < row) {
                    self.cl.len()
                } else {
                    self.spots()
                        .filter(|x| x.0 < row)
                        .max_by_key(|x| (x.0, x.2))
                        .map_or(0, |x| x.2)
                },
                false,
            );
        };
        (
            p,
            self.cells
                .get(p)
                .is_some_and(|c| c.col <= col && col - c.col < c.width),
        )
    }
    pub fn target(&self, m: &str, h: usize, xy: Option<(Option<usize>, usize)>) -> usize {
        match m {
            "left" => h.saturating_sub(1),
            "right" => h.saturating_add(1).min(self.cl.len()),
            "start" => 0,
            "line_start" => self.starts.get(self.line(h)).copied().unwrap_or(0),
            "line_end" => self.end(self.line(h)),
            "up" | "down" => {
                let Some((r, c)) = self.pos(h) else { return h };
                let c = xy.filter(|x| x.1 == r).and_then(|x| x.0).unwrap_or(c);
                let rows = self.spots().map(|x| x.0);
                if m == "up" {
                    rows.filter(|&x| x < r)
                        .max()
                        .map_or(0, |x| self.hit((x, c)).0)
                } else {
                    rows.filter(|&x| x > r)
                        .min()
                        .map_or(self.cl.len(), |x| self.hit((x, c)).0)
                }
            }
            _ => self.cl.len(),
        }
    }
    fn click(&self, t: usize, mouse: (u8, bool)) -> Option<Vec<u8>> {
        if mouse.0 == 0 {
            return None;
        }
        let (r, c) = self.pos(t)?;
        let (r, c) = (r.checked_add(1)?, c.checked_add(1)?);
        if mouse.1 {
            return Some(format!("\x1b[<0;{c};{r}M\x1b[<0;{c};{r}m").into_bytes());
        }
        if r > 223 || c > 223 {
            return None;
        }
        Some(
            [32, 35]
                .into_iter()
                .flat_map(|b| [27, 91, 77, b, 32 + c as u8, 32 + r as u8])
                .collect(),
        )
    }
}
impl Sel {
    pub fn waiting(&self) -> bool {
        self.wait.is_some()
    }
    pub fn queued(&self) -> usize {
        self.queue.len()
    }
    pub fn copying(&self) -> bool {
        self.queue
            .iter()
            .any(|j| matches!(j,Job::Key(m) if m=="copy"))
    }
    pub fn active(&self) -> bool {
        self.anchor.is_some()
            || self.waiting()
            || !self.queue.is_empty()
            || self.armed
            || !self.psel.is_empty()
    }
    pub(super) fn sync(&mut self, im: &InputMap) -> Norm {
        let same =
            self.text.as_ref() == Some(&normalized_text(im.text.as_deref().unwrap_or_default()));
        let n = Norm::new(im, if same { &self.pads } else { &[] });
        if same && self.pads != n.pads {
            let mv = |idx: Option<usize>| {
                idx.map(|p| {
                    let mut start = 0;
                    for (l, &s) in n.starts.iter().enumerate() {
                        let len = n.end(l) - s - n.pads[l] + self.pads.get(l).copied().unwrap_or(0);
                        if p <= start + len || l + 1 == n.starts.len() {
                            return (s + p.saturating_sub(start).min(n.end(l) - s)).min(n.cl.len());
                        }
                        start += len + 1;
                    }
                    p
                })
            };
            self.anchor = mv(self.anchor);
            self.head = mv(self.head);
            self.probe = mv(self.probe);
            if let Some(w) = &mut self.wait {
                w.expect = mv(w.expect);
                w.target = mv(w.target)
            }
            self.pads = n.pads.clone();
        }
        n
    }
    pub(super) fn fold_text(&self, im: &InputMap, n: &Norm, lo: usize, hi: usize) -> String {
        let mut cl = n.cl.get(lo..hi).unwrap_or_default().to_vec();
        let mut folds = im.folds.clone();
        folds.sort_by_key(|f| f.index);
        for f in folds.iter().rev().filter(|f| self.fhard.contains(&f.index)) {
            if let Some(k) = n.norm(f.index).checked_sub(lo).filter(|&k| k < cl.len()) {
                match f.sep {
                    Sep::Space if cl[k] == " " => cl[k] = "\n".into(),
                    Sep::Cut if k > 0 => cl.insert(k, "\n".into()),
                    _ => {}
                }
            }
        }
        cl.concat()
    }
    fn clear(&mut self, out: &mut Vec<Action>) {
        if !self.psel.is_empty() {
            out.push(Action::Psel(vec![]))
        }
        *self = Self::default()
    }
    fn paint(&mut self, n: &Norm, h: usize, out: &mut Vec<Action>) {
        let cells = self.anchor.map_or_else(Vec::new, |a| n.spans(a, h));
        if self.psel != cells {
            self.psel = cells.clone();
            out.push(Action::Psel(cells))
        }
    }
    fn reset(&mut self, n: &Norm, h: Option<usize>, a: Option<usize>) {
        let keep = self.text.as_ref() == Some(&n.text);
        let mut next = Sel {
            text: Some(n.text.clone()),
            head: h,
            anchor: a,
            pads: n.pads.clone(),
            psel: std::mem::take(&mut self.psel),
            ..Default::default()
        };
        if keep {
            next.exact = std::mem::take(&mut self.exact);
            next.fhard = std::mem::take(&mut self.fhard);
            next.fok = std::mem::take(&mut self.fok)
        }
        *self = next
    }
    fn go(&mut self, w: Wait, h: usize, t: usize, click: Option<Vec<u8>>, out: &mut Vec<Action>) {
        if h == t {
            return;
        }
        let expect = if click.is_some() {
            t
        } else if h < t {
            h + 400.min(t - h)
        } else {
            h - 400.min(h - t)
        };
        self.wait = Some(Wait {
            expect: Some(expect),
            target: Some(t),
            ..w
        });
        out.push(Action::Send(click.unwrap_or_else(|| arrows(h, t))))
    }

    fn run(&mut self, mut job: Job, v: View, now: f64, out: &mut Vec<Action>) {
        use Job::*;
        if let Key(m) = &mut job {
            if m == "clear" {
                return self.clear(out);
            }
            if m == "ctrl_a" {
                if self.anchor.is_none() && !self.armed {
                    *self = Sel {
                        armed: v.refusal().is_none(),
                        ..Default::default()
                    };
                    out.push(Action::Pass);
                    return;
                }
                *m = "select_all".into()
            }
            if m == "copy" {
                if self.anchor.is_none() || self.head.is_none() {
                    return;
                }
                let probed = self.probe.is_some();
                if probed {
                    self.head = self.probe.take();
                    if !v.readable() {
                        return;
                    }
                }
                let Some(im) = v.imap.filter(|im| im.text.is_some()) else {
                    return;
                };
                let n = self.sync(im);
                if self.text.as_ref() != Some(&n.text) {
                    return;
                }
                let (Some(a), Some(h)) = (self.anchor, self.head) else {
                    return;
                };
                let (lo, hi) = (a.min(h), a.max(h));
                if !probed && v.readable() {
                    let mut jobs: VecDeque<_> = (n.line(lo)..n.line(hi))
                        .filter(|l| !self.exact.contains(l))
                        .map(Probe)
                        .collect();
                    for f in &im.folds {
                        let i = f.index;
                        let k = n.norm(i);
                        if !self.fhard.contains(&i)
                            && !self.fok.contains(&i)
                            && k < hi
                            && (lo < k || lo == k && f.sep == Sep::Space)
                        {
                            jobs.push_back(Fold(i))
                        }
                    }
                    if !jobs.is_empty() {
                        jobs.extend([Back, Key("copy".into())]);
                        if self.waiting() {
                            self.queue.push_back(Save);
                            self.queue.append(&mut jobs)
                        } else {
                            self.probe = self.head;
                            jobs.append(&mut self.queue);
                            self.queue = jobs
                        }
                        return;
                    }
                }
                out.push(Action::Copy(self.fold_text(im, &n, lo, hi)));
                return;
            }
            if self.waiting() || self.probe.is_some() || self.anchor.is_some() && !v.readable() {
                if self.queue.len() < 64 {
                    self.queue.push_back(job)
                }
                return;
            }
        }
        if matches!(job, Mouse(..)) && self.waiting() {
            self.queue = VecDeque::from([job]);
            self.probe = None;
            return;
        }
        if matches!(job, Save) {
            self.probe = self.head;
            return;
        }
        if matches!(job, Key(_) | Mouse(..)) {
            if let Some(why) = v.refusal() {
                let pass = matches!(job, Key(_)) && self.anchor.is_none();
                self.clear(out);
                if pass {
                    out.push(Action::Pass)
                }
                out.push(Action::Notice(why));
                return;
            }
        } else if !v.readable() {
            return self.clear(out);
        }
        let Some(im) = v.imap else { return };
        let cur = im.cursor.unwrap_or(0);
        let n = self.sync(im);
        let same = self.text.as_ref() == Some(&n.text);
        if !same && !matches!(job, Key(_) | Mouse(..)) {
            return self.clear(out);
        }
        let h = n.reread(cur, if same { self.head } else { None });
        let mut w = Wait {
            before: cur,
            deadline: now + 0.25,
            expect: None,
            target: None,
            rounds: 0,
            eol: false,
            fold: None,
        };
        match job {
            Key(m) => {
                if !same || self.anchor.is_none() {
                    self.reset(&n, Some(h), Some(h))
                }
                if m == "select_all" {
                    self.anchor = Some(0)
                }
                self.armed = false;
                self.head = Some(h);
                let l = n.line(h);
                let unknown = !self.exact.contains(&l);
                let send = match m.as_str() {
                    "left" | "right" => {
                        let t = n.target(&m, h, None);
                        let right = m == "right";
                        if t != h
                            && !(right && h >= n.end(l) && unknown
                                || !right
                                    && l > 0
                                    && h == n.starts[l]
                                    && !self.exact.contains(&(l - 1)))
                        {
                            w.expect = Some(t)
                        }
                        t != h || right && unknown
                    }
                    "word_left" | "line_start" => cur > 0,
                    "word_right" | "line_end" => {
                        w.eol = m == "line_end";
                        h < n.cl.len() || w.eol && unknown
                    }
                    _ => {
                        if matches!(m.as_str(), "end" | "select_all")
                            && !self.exact.contains(&n.pads.len().saturating_sub(1))
                        {
                            self.queue.push_front(Eol)
                        }
                        self.go(w.clone(), h, n.target(&m, h, v.xy), None, out);
                        false
                    }
                };
                if send {
                    self.wait = Some(w);
                    out.push(Action::Send(bytes(&m)))
                }
                self.paint(&n, h, out)
            }
            Mouse(m, cell, from, probed) => {
                if !probed && m != "word" {
                    let mut lines = BTreeSet::new();
                    let start = from.filter(|_| m == "drag");
                    let fwd = start.is_some_and(|a| cell >= a);
                    for (c, inc) in std::iter::once((cell, fwd)).chain(start.map(|a| (a, !fwd))) {
                        let p = n.hit(c).0;
                        let l = n.line(p);
                        if p == n.end(l)
                            && !self.exact.contains(&l)
                            && n.pos(p)
                                .is_some_and(|(r, x)| r == c.0 && c.1 + usize::from(inc) > x)
                        {
                            lines.insert(l);
                        }
                    }
                    if let Some(l) = lines.pop_first() {
                        if !self.psel.is_empty() {
                            out.push(Action::Psel(vec![]))
                        }
                        self.reset(&n, None, None);
                        self.psel.clear();
                        self.queue.extend(lines.into_iter().map(Probe));
                        self.queue.push_back(Mouse(m, cell, from, true));
                        return self.run(Probe(l), v, now, out);
                    }
                }
                let (mut p, on) = n.hit(cell);
                let mut anchor = None;
                if let Some(a) = from.filter(|_| m == "drag") {
                    let (mut a, hit) = n.hit(a);
                    if p >= a {
                        p += usize::from(on)
                    } else {
                        a += usize::from(hit)
                    }
                    anchor = (a != p).then_some(a)
                }
                self.reset(&n, Some(h), anchor);
                if m == "word" {
                    p += usize::from(on);
                    self.queue.extend([Bare, Key("word_right".into())])
                }
                self.go(w, h, p, n.click(p, v.mouse), out);
                self.paint(&n, h, out)
            }
            Bare => {
                self.head = Some(h);
                self.text = Some(n.text);
                if cur > 0 {
                    self.wait = Some(w);
                    out.push(Action::Send(bytes("word_left")))
                }
            }
            Eol | FoldEnd(..) => {
                if let FoldEnd(i, r) = job {
                    w.fold = Some((i, r))
                } else {
                    w.eol = true;
                    if self.probe.is_none() {
                        self.head = Some(h)
                    }
                }
                self.wait = Some(w);
                out.push(Action::Send(bytes("line_end")))
            }
            Probe(l) => {
                if l < n.pads.len() && !self.exact.contains(&l) {
                    self.queue.push_front(Eol);
                    self.go(w, n.norm(cur), n.end(l), None, out)
                }
            }
            Fold(i) => {
                if let Some(f) = im
                    .folds
                    .iter()
                    .find(|f| f.index == i && !self.fhard.contains(&i) && !self.fok.contains(&i))
                {
                    self.queue.push_front(FoldEnd(i, f.row));
                    let t = if f.sep == Sep::Space && !n.hidden(n.norm(i)) {
                        i
                    } else {
                        i.saturating_sub(1)
                    };
                    self.go(w, n.norm(cur), n.norm(t), None, out)
                }
            }
            Back => {
                if let Some(t) = self.probe {
                    self.go(w, n.norm(cur), t, None, out)
                } else {
                    self.clear(out)
                }
            }
            Save => {}
        }
    }
    fn screen(&mut self, v: View, now: f64, out: &mut Vec<Action>) {
        if self.anchor.is_none() && !self.waiting() && self.queue.is_empty() {
            return;
        }
        if !v.readable() {
            if now - *self.lost.get_or_insert(now) > 1.0 {
                self.clear(out)
            }
            return;
        }
        self.lost = None;
        let Some(im) = v.imap else { return };
        let n = self.sync(im);
        if self.text.as_ref().is_some_and(|s| s != &n.text) {
            return self.clear(out);
        }
        let cur = im.cursor.unwrap_or(0);
        let h = n.reread(cur, self.wait.as_ref().and_then(|w| w.expect).or(self.head));
        if let Some(mut w) = self.wait.take() {
            if !w.expect.map_or(cur != w.before, |e| e == h) && now < w.deadline {
                self.wait = Some(w);
                return;
            }
            if let Some((i, r)) = w.fold {
                if let Some((_, y)) = v.xy {
                    if y <= r {
                        self.fhard.insert(i);
                    } else {
                        self.fok.extend(
                            im.folds
                                .iter()
                                .filter(|f| r <= f.row && f.row < y)
                                .map(|f| f.index),
                        )
                    }
                }
            } else if w.eol {
                self.exact.insert(n.line(h));
            }
            if let Some(t) = w.target.filter(|_| w.rounds < 8) {
                w.rounds += 1;
                w.deadline = now + 0.25;
                w.before = cur;
                self.go(w, h, t, None, out)
            }
        }
        if self.probe.is_none() {
            self.head = Some(h);
            if self.anchor.is_some() {
                self.paint(&n, h, out)
            }
        }
        if !self.waiting() {
            if let Some(j) = self.queue.pop_front() {
                let mut rest = std::mem::take(&mut self.queue);
                self.run(j, v, now, out);
                self.queue.append(&mut rest)
            }
        }
    }
}
pub fn step(mut state: Sel, event: Event) -> (Sel, Vec<Action>) {
    let mut out = vec![];
    match event {
        Event::Motion(m, v, t) if valid(m) => state.run(Job::Key(m.into()), v, t, &mut out),
        Event::Screen(v, t) => state.screen(v, t, &mut out),
        Event::Mouse(m, c, f, v, t)
            if GESTURES.contains(&m)
                && std::iter::once(c)
                    .chain(f)
                    .all(|(r, x)| r < 10000 && x < 10000) =>
        {
            state.run(Job::Mouse(m.into(), c, f, false), v, t, &mut out)
        }
        Event::Input if state.active() => state.clear(&mut out),
        _ => {}
    }
    (state, out)
}

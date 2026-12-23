//! Vim의 바이트 전송과 화면 관측을 tick 단위로 나눈다.
use super::{
    input_box::{InputMap, box_holds_cursor, input_region},
    promptsel::{Cells, Norm, View, autocomplete_open},
    pytext::strip,
};
use proto::prompt_replace::{STAGE_SETTLE, VERIFY_DEADLINE, is_empty_box};
use std::collections::VecDeque;
const MARKERS: [(&str, &str); 4] = [
    ("INSERT", "insert"),
    ("NORMAL", "normal"),
    ("VISUAL LINE", "visual_line"),
    ("VISUAL", "visual"),
];
fn footer(lines: &[String], y: usize) -> Vec<&str> {
    if !box_holds_cursor(lines, Some(y)) {
        return vec![];
    }
    let Some((_, b)) = input_region(lines, Some(y)) else {
        return vec![];
    };
    lines
        .iter()
        .skip(b.saturating_add(1))
        .take(2)
        .map(|s| strip(s))
        .collect()
}
pub fn uncertain_footer(lines: &[String], y: usize) -> bool {
    footer(lines, y).iter().any(|s| {
        s.starts_with("-- ")
            && MARKERS.iter().any(|(m, _)| {
                format!("-- {m} --").starts_with(s) || s.starts_with(&format!("-- {m}"))
            })
    })
}
pub fn screen_mode(lines: &[String], y: usize, known: bool) -> &'static str {
    if !known && !lines.iter().any(|s| s.contains("-- ")) {
        return "unknown";
    }
    let f = footer(lines, y);
    let mut lines = f.iter().copied().filter(|s| !s.is_empty());
    let Some(first) = lines.next() else {
        return if known && !f.is_empty() {
            "normal"
        } else {
            "unknown"
        };
    };
    if !lines.any(|s| s.starts_with("-- ")) {
        for (name, mode) in MARKERS {
            if let Some(rest) = first.strip_prefix(&format!("-- {name} --")) {
                if rest.is_empty() || ["  ", " ⏵", " ▶", " ?"].iter().any(|s| rest.starts_with(s))
                {
                    return mode;
                }
            }
        }
    }
    if known
        && ["⏵", "▶", "? for shortcuts"]
            .iter()
            .any(|s| first.starts_with(s))
    {
        "normal"
    } else {
        "unknown"
    }
}
#[derive(Clone)]
pub(super) struct Selection {
    anchor: usize,
    head: usize,
    cl: Vec<String>,
}
impl Selection {
    fn native(&self) -> (usize, usize) {
        if self.anchor < self.head {
            (self.anchor, self.head - 1)
        } else {
            (self.anchor.saturating_sub(1), self.head)
        }
    }
    fn matches(&self, im: &InputMap) -> bool {
        im.clusters == self.cl && im.cursor == Some(self.native().1)
    }
    pub fn copy(&self) -> String {
        self.cl
            .get(self.anchor.min(self.head)..self.anchor.max(self.head))
            .unwrap_or_default()
            .concat()
    }
}
pub fn move_bytes(cur: usize, t: usize) -> Vec<u8> {
    let d = cur.abs_diff(t);
    if d == 0 {
        return vec![];
    }
    let mut out = if d > 1 {
        d.to_string().into_bytes()
    } else {
        vec![]
    };
    out.push(if t > cur { b'l' } else { b'h' });
    out
}
pub(super) fn usable(v: View<'_>) -> Option<&InputMap> {
    v.imap.filter(|im| {
        v.blocked == Some("vim")
            && !matches!(v.xy, Some((None, _)))
            && im.text.is_some()
            && im.cursor.is_some()
            && im.lossy.is_empty()
            && !autocomplete_open(im)
    })
}
pub(super) fn ready(v: View, old: Option<&Selection>) -> bool {
    usable(v).is_some_and(|im| match old {
        Some(s) => v.vim_mode == "visual" && s.matches(im),
        None => v.vim_mode == "insert",
    })
}
#[derive(Clone, Copy)]
enum Stage {
    Escape,
    Anchor,
    Visual,
    Extend,
    Return,
    Position(usize),
    Insert,
    Delete,
    Change,
}
pub(super) struct Task {
    stage: Stage,
    keys: VecDeque<u8>,
    due: f64,
    deadline: Option<f64>,
    new: Option<Selection>,
    at: usize,
    text: String,
    replacement: String,
    pub pass: bool,
}
pub(super) enum Progress {
    Write(Vec<u8>),
    Wait,
    Done(Option<Selection>, Cells, Option<Vec<u8>>),
}
pub(super) enum Start {
    Run(Task),
    Skip,
    Pass,
}
impl Task {
    fn new(im: &InputMap, at: usize) -> Self {
        Self {
            stage: Stage::Escape,
            keys: VecDeque::new(),
            due: f64::NEG_INFINITY,
            deadline: None,
            new: None,
            at,
            text: im.text.clone().unwrap_or_default(),
            replacement: String::new(),
            pass: false,
        }
    }
    fn set(&mut self, stage: Stage, data: Vec<u8>) {
        self.stage = stage;
        self.keys = data.into();
        self.deadline = None;
        self.due = f64::NEG_INFINITY
    }
    pub fn select(im: &InputMap, old: Option<&Selection>, m: &str) -> Start {
        let h = old.map_or(im.cursor.unwrap_or(0), |s| s.head);
        let a = old.map_or(h, |s| s.anchor);
        let mut task = Self::new(im, h);
        if m == "clear" && old.is_some() {
            task.set(Stage::Return, vec![27]);
            return Start::Run(task);
        }
        if !matches!(
            m,
            "left" | "right" | "up" | "down" | "line_start" | "line_end"
        ) {
            return Start::Pass;
        }
        let n = Norm::new(im, &[]);
        let t = n.target(m, h, None);
        if h == t {
            return Start::Skip;
        }
        if t == a {
            task.at = a;
            task.set(Stage::Return, vec![27]);
            return Start::Run(task);
        }
        if im
            .folds
            .iter()
            .any(|f| (a.min(h).min(t)..=a.max(h).max(t)).contains(&f.index))
            || n.spans(a, t).is_empty()
        {
            return Start::Pass;
        }
        let new = Selection {
            anchor: a,
            head: t,
            cl: im.clusters.clone(),
        };
        let (anchor, target) = new.native();
        if old.is_some_and(|s| s.native().0 == anchor) {
            task.set(Stage::Extend, move_bytes(im.cursor.unwrap_or(0), target))
        } else {
            task.set(Stage::Escape, vec![27])
        }
        task.new = Some(new);
        Start::Run(task)
    }
    pub fn edit(im: &InputMap, s: &Selection, replacement: Option<&str>) -> Self {
        let (lo, hi) = (s.anchor.min(s.head), s.anchor.max(s.head));
        let mut task = Self::new(im, lo);
        task.text = s.cl.get(..lo).unwrap_or_default().concat()
            + &s.cl.get(hi..).unwrap_or_default().concat();
        if let Some(r) = replacement {
            task.replacement = r.into();
            task.set(Stage::Change, vec![b'c'])
        } else {
            task.set(Stage::Delete, vec![b'd'])
        }
        task
    }
    fn insert(&mut self, cur: usize) -> bool {
        let k = if cur == self.at {
            b'i'
        } else if cur.checked_add(1) == Some(self.at) {
            b'a'
        } else {
            return false;
        };
        self.set(Stage::Insert, vec![k]);
        true
    }
    fn position(&mut self, im: &InputMap) {
        let cur = im.cursor.unwrap_or(0);
        if self.insert(cur) {
            return;
        }
        let target = self.at.min(im.clusters.len().saturating_sub(1));
        self.set(Stage::Position(target), move_bytes(cur, target));
    }
    pub fn advance(&mut self, v: View, now: f64) -> Progress {
        use Stage::*;
        let done = || Progress::Done(None, vec![], None);
        loop {
            if now < self.due {
                return Progress::Wait;
            }
            if let Some(byte) = self.keys.pop_front() {
                if byte == 27 || !self.keys.is_empty() {
                    self.due = now + STAGE_SETTLE.as_secs_f64()
                } else {
                    self.deadline = Some(now + VERIFY_DEADLINE.as_secs_f64())
                }
                return Progress::Write(vec![byte]);
            }
            let deadline = *self
                .deadline
                .get_or_insert(now + VERIFY_DEADLINE.as_secs_f64());
            let mode = match self.stage {
                Visual | Extend => "visual",
                Change | Insert => "insert",
                _ => "normal",
            };
            let (a, t) = self.new.as_ref().map_or((0, 0), Selection::native);
            let im = usable(v);
            let hit = im.filter(|im| {
                let same = self.new.as_ref().is_some_and(|s| s.cl == im.clusters);
                let text = im.text.as_ref() == Some(&self.text);
                v.vim_mode == mode
                    && match self.stage {
                        Escape => same,
                        Anchor | Visual => same && im.cursor == Some(a),
                        Extend => same && im.cursor == Some(t),
                        Return => text,
                        Position(p) => text && im.cursor == Some(p),
                        Insert => im.cursor == Some(self.at),
                        Change | Delete => {
                            (text || self.text.is_empty() && is_empty_box(im.text.as_deref()))
                                && (matches!(self.stage, Delete) || im.cursor == Some(self.at))
                        }
                    }
            });
            let Some(m) = hit else {
                if now < deadline {
                    self.due = now + 0.1;
                    return Progress::Wait;
                }
                if self.new.take().is_some() {
                    if let Some(im) = im.filter(|im| im.text.as_ref() == Some(&self.text)) {
                        match v.vim_mode {
                            "visual" => self.set(Return, vec![27]),
                            "normal" => {
                                self.position(im);
                            }
                            _ => return done(),
                        }
                        continue;
                    }
                }
                return done();
            };
            let cur = m.cursor.unwrap_or(0);
            match self.stage {
                Escape if cur != a => self.set(Anchor, move_bytes(cur, a)),
                Escape | Anchor => self.set(Visual, vec![b'v']),
                Visual => self.set(Extend, move_bytes(a, t)),
                Extend => {
                    let cells = self
                        .new
                        .as_ref()
                        .map(|s| Norm::new(m, &[]).spans(s.anchor, s.head))
                        .unwrap_or_default();
                    return Progress::Done(self.new.take(), cells, None);
                }
                Return => {
                    self.position(m);
                }
                Position(_) | Delete => {
                    if !self.insert(cur) {
                        return done();
                    }
                }
                Insert => return done(),
                Change => {
                    return Progress::Done(
                        None,
                        vec![],
                        Some(self.replacement.as_bytes().to_vec()),
                    );
                }
            }
        }
    }
}

//! 창 하나 = 패널의 이진 분할 트리. 정본 `model.Split`·`model.Window`.
//!
//! 노드는 벡터 한 벌에 두고 번호로 잇는다. 번호는 이 파일 밖으로 나가지 않는다. 순회는 전부
//! 스택으로 한다 — 분할은 깊이 제한이 없어 재귀로 쓰면 서버가 통째로 죽을 수 있다.

use serde_json::{Map, Value};

use super::geom::{Orient, Rect, child_rects, clamp_ratio, content_rect};

/// 패널 번호. 와이어의 `id` 그대로다(부르는 쪽이 매긴다).
pub type PaneId = i64;

/// 단조 증가 번호표. 정본의 모듈 전역 `_split_seq`·`_win_seq` 를 트리가 쥔다.
#[derive(Debug, Default)]
pub(super) struct Ids {
    split: i64,
    win: i64,
}

impl Ids {
    fn split(&mut self) -> i64 {
        self.split += 1;
        self.split
    }

    pub(super) fn win(&mut self) -> i64 {
        self.win += 1;
        self.win
    }
}

/// 콘텐츠 패널(셸 없이 pytmux 가 내용을 그린다)의 종류와 인자.
#[derive(Clone, Debug, PartialEq)]
pub struct Content {
    pub kind: String,
    pub args: Map<String, Value>,
}

/// 트리에 넣고 빼는 잎.
#[derive(Clone, Debug, PartialEq)]
pub struct Leaf {
    pub pane: PaneId,
    pub content: Option<Content>,
    /// 마지막으로 배치된 자리. 탭을 옮겨도 패널을 따라간다(다음 배치 전까지 옛 값).
    pub rect: Rect,
}

impl Leaf {
    /// 셸 패널. `cols`·`rows` 는 띄운 크기 — 첫 배치 전의 자리로 쓴다.
    pub fn shell(pane: PaneId, cols: i32, rows: i32) -> Self {
        Self { pane, content: None, rect: Rect::new(0, 0, cols, rows) }
    }

    pub fn content(pane: PaneId, cols: i32, rows: i32, content: Content) -> Self {
        Self { pane, content: Some(content), rect: Rect::new(0, 0, cols, rows) }
    }
}

#[derive(Clone, Debug)]
pub(super) enum Kind {
    Leaf(Leaf),
    Split { id: i64, orient: Orient, ratio: f64, a: usize, b: usize, rect: Rect },
}

#[derive(Clone, Debug)]
pub(super) struct Node {
    pub(super) parent: Option<usize>,
    pub(super) kind: Kind,
}

/// 분할선 하나(`layout` 메시지의 `dividers`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Divider {
    pub split_id: i64,
    pub orient: Orient,
    /// 경계 셀 줄.
    pub line: Rect,
    /// 나뉜 박스 전체 — 클라가 끌기 비율을 여기서 셈한다.
    pub rect: Rect,
}

/// 프리셋 다섯. 차례가 `cycle_layout` 의 순환 차례다.
pub const LAYOUTS: [&str; 5] =
    ["even-horizontal", "even-vertical", "main-horizontal", "main-vertical", "tiled"];

/// 창 하나. 패널이 늘 하나 이상 있고 활성 패널은 늘 그 안에 있다.
#[derive(Clone, Debug)]
pub struct Window {
    pub(super) nodes: Vec<Node>,
    pub(super) free: Vec<usize>,
    pub(super) root: usize,
    active: PaneId,
    /// 직전 활성 패널. 이미 떠난 패널일 수 있어 쓸 때 확인한다.
    last: Option<PaneId>,
    pub zoomed: bool,
    pub layout_idx: i64,
    pub sync: bool,
    pub border_status: bool,
    pub auto_rename: bool,
}

impl Window {
    pub fn new(leaf: Leaf) -> Self {
        let active = leaf.pane;
        Self::from_nodes(vec![Node { parent: None, kind: Kind::Leaf(leaf) }], 0, active)
    }

    fn from_nodes(nodes: Vec<Node>, root: usize, active: PaneId) -> Self {
        Self {
            nodes,
            free: Vec::new(),
            root,
            active,
            last: None,
            zoomed: false,
            layout_idx: 0,
            sync: false,
            border_status: false,
            auto_rename: true,
        }
    }

    // ── 읽기 ────────────────────────────────────────────────────────────

    pub fn active_pane(&self) -> PaneId {
        self.active
    }

    /// 잎 목록. 스택 DFS 라 **b 쪽이 a 보다 먼저** 나온다 — swap·cycle·회전·프리셋이 이
    /// 차례에 기댄다.
    pub fn panes(&self) -> Vec<PaneId> {
        self.leaves().map(|(_, l)| l.pane).collect()
    }

    pub fn pane_count(&self) -> usize {
        self.leaves().count()
    }

    pub fn contains(&self, pane: PaneId) -> bool {
        self.leaf_index(pane).is_some()
    }

    pub fn leaf(&self, pane: PaneId) -> Option<&Leaf> {
        self.leaves().find(|(_, l)| l.pane == pane).map(|(_, l)| l)
    }

    /// 콘텐츠 패널이 하나라도 있나.
    pub fn has_content(&self) -> bool {
        self.leaves().any(|(_, l)| l.content.is_some())
    }

    /// 콘텐츠 탭이면 그 종류. 뿌리 패널로 판정한다(콘텐츠 탭은 분할하지 않는다).
    pub fn content_kind(&self) -> Option<&str> {
        match &self.nodes[self.root].kind {
            Kind::Leaf(l) => l.content.as_ref().map(|c| c.kind.as_str()),
            Kind::Split { .. } => None,
        }
    }

    /// 분할의 지금 비율.
    pub fn split_ratio(&self, split_id: i64) -> Option<f64> {
        self.walk().find_map(|i| match &self.nodes[i].kind {
            Kind::Split { id, ratio, .. } if *id == split_id => Some(*ratio),
            _ => None,
        })
    }

    /// 노드 번호를 b 먼저 순서로 훑는다.
    fn walk(&self) -> impl Iterator<Item = usize> + '_ {
        let mut stack = vec![self.root];
        std::iter::from_fn(move || {
            let i = stack.pop()?;
            if let Kind::Split { a, b, .. } = &self.nodes[i].kind {
                stack.push(*a);
                stack.push(*b);
            }
            Some(i)
        })
    }

    fn leaves(&self) -> impl Iterator<Item = (usize, &Leaf)> + '_ {
        self.walk().filter_map(|i| match &self.nodes[i].kind {
            Kind::Leaf(l) => Some((i, l)),
            Kind::Split { .. } => None,
        })
    }

    fn leaf_index(&self, pane: PaneId) -> Option<usize> {
        self.leaves().find(|(_, l)| l.pane == pane).map(|(i, _)| i)
    }

    /// 그 가지의 맨 왼쪽(위) 패널.
    fn first_pane(&self, mut i: usize) -> PaneId {
        loop {
            match &self.nodes[i].kind {
                Kind::Leaf(l) => return l.pane,
                Kind::Split { a, .. } => i = *a,
            }
        }
    }

    // ── 활성 패널 ───────────────────────────────────────────────────────

    /// 활성 패널을 바꾼다. 이 창에 없는 패널이면 아무 일도 없다.
    pub fn set_active(&mut self, pane: PaneId) -> bool {
        if !self.contains(pane) {
            return false;
        }
        self.point_active(pane);
        true
    }

    fn point_active(&mut self, pane: PaneId) {
        if pane != self.active {
            self.last = Some(self.active);
        }
        self.active = pane;
    }

    /// 직전 활성 패널로(prefix ;).
    pub fn toggle_last(&mut self) {
        if let Some(last) = self.last {
            self.set_active(last);
        }
    }

    pub fn cycle(&mut self) {
        let ps = self.panes();
        if let Some(i) = ps.iter().position(|p| *p == self.active) {
            self.point_active(ps[(i + 1) % ps.len()]);
        }
    }

    /// 방향으로 가장 가까운 패널. 거리는 중심점 사이 가로+세로이고 같으면 잎 차례가 이긴다.
    /// 모르는 방향이면 방향을 안 거른다(정본과 같다).
    pub fn select_dir(&mut self, direction: &str) {
        let Some(cur) = self.leaf(self.active) else { return };
        let (cx, cy) = cur.rect.center();
        let mut best: Option<(PaneId, f64)> = None;
        for (_, l) in self.leaves() {
            let (px, py) = l.rect.center();
            let behind = match direction {
                "left" => px >= cx,
                "right" => px <= cx,
                "up" => py >= cy,
                "down" => py <= cy,
                _ => false,
            };
            if l.pane == self.active || behind {
                continue;
            }
            let d = (px - cx).abs() + (py - cy).abs();
            if best.is_none_or(|(_, bd)| d < bd) {
                best = Some((l.pane, d));
            }
        }
        if let Some((p, _)) = best {
            self.point_active(p);
        }
    }

    // ── 배치 ────────────────────────────────────────────────────────────

    /// 줌과 무관하게 전체 트리를 배치하고 각 노드에 자리를 적는다. 패널은 a 먼저 순서다.
    pub(super) fn layout_full(&mut self, area: Rect) -> (Vec<(PaneId, Rect)>, Vec<Divider>) {
        let (mut panes, mut divs) = (Vec::new(), Vec::new());
        let mut stack = vec![(self.root, area)];
        while let Some((i, r)) = stack.pop() {
            match &mut self.nodes[i].kind {
                Kind::Leaf(l) => {
                    l.rect = r;
                    panes.push((l.pane, r));
                }
                Kind::Split { id, orient, ratio, a, b, rect } => {
                    *rect = r;
                    let (ra, rb, line) = child_rects(*orient, *ratio, r);
                    divs.push(Divider { split_id: *id, orient: *orient, line, rect: r });
                    stack.push((*b, rb));
                    stack.push((*a, ra));
                }
            }
        }
        (panes, divs)
    }

    pub(super) fn set_leaf_rect(&mut self, pane: PaneId, rect: Rect) {
        if let Some(i) = self.leaf_index(pane)
            && let Kind::Leaf(l) = &mut self.nodes[i].kind
        {
            l.rect = rect;
        }
    }

    /// 보이는 패널과 분할선. 줌이면 활성 패널만 전체를 차지하고 분할선은 없다.
    pub fn compute_layout(&mut self, area: Rect) -> (Vec<(PaneId, Rect)>, Vec<Divider>) {
        if self.zoomed {
            self.set_leaf_rect(self.active, area);
            return (vec![(self.active, area)], Vec::new());
        }
        self.layout_full(area)
    }

    /// 자리를 적지 않고 셈만 한다(탭 미리보기). 내용 영역을 돌려준다.
    pub fn preview_rects(&self, cols: i32, rows: i32, single_border: bool) -> Vec<(PaneId, Rect)> {
        let area = Rect::new(0, 0, cols, rows);
        let mut boxes = Vec::new();
        if self.zoomed {
            boxes.push((self.active, area));
        } else {
            let mut stack = vec![(self.root, area)];
            while let Some((i, r)) = stack.pop() {
                match &self.nodes[i].kind {
                    Kind::Leaf(l) => boxes.push((l.pane, r)),
                    Kind::Split { orient, ratio, a, b, .. } => {
                        let (ra, rb, _) = child_rects(*orient, *ratio, r);
                        stack.push((*b, rb));
                        stack.push((*a, ra));
                    }
                }
            }
        }
        let bordered = boxes.len() >= 2 || single_border;
        boxes
            .into_iter()
            .map(|(p, r)| (p, content_rect(r, bordered, self.border_status).rect))
            .collect()
    }

    // ── 트리 수술 ───────────────────────────────────────────────────────

    fn alloc(&mut self, node: Node) -> usize {
        match self.free.pop() {
            Some(i) => {
                self.nodes[i] = node;
                i
            }
            None => {
                self.nodes.push(node);
                self.nodes.len() - 1
            }
        }
    }

    /// `old` 가 달려 있던 자리에 `new` 를 단다.
    fn relink(&mut self, parent: Option<usize>, old: usize, new: usize) {
        self.nodes[new].parent = parent;
        match parent {
            None => self.root = new,
            Some(p) => {
                if let Kind::Split { a, b, .. } = &mut self.nodes[p].kind {
                    if *a == old {
                        *a = new;
                    } else {
                        *b = new;
                    }
                }
            }
        }
    }

    /// 활성 패널을 반으로 나눠 b 쪽에 `leaf` 를 넣고 활성으로 만든다. 줌은 풀린다.
    pub(super) fn split_active(&mut self, ids: &mut Ids, orient: Orient, leaf: Leaf) {
        let Some(target) = self.leaf_index(self.active) else { return };
        self.zoomed = false;
        let pane = leaf.pane;
        let parent = self.nodes[target].parent;
        let new = self.alloc(Node { parent: None, kind: Kind::Leaf(leaf) });
        let split = self.alloc(Node {
            parent,
            kind: Kind::Split {
                id: ids.split(),
                orient,
                ratio: 0.5,
                a: target,
                b: new,
                rect: Rect::default(),
            },
        });
        self.relink(parent, target, split);
        self.nodes[target].parent = Some(split);
        self.nodes[new].parent = Some(split);
        self.point_active(pane);
    }

    /// 패널을 떼어 내고 형제를 그 자리로 올린다. 활성 패널이었으면 형제 가지의 첫 패널이
    /// 활성이 된다. 창의 하나뿐인 패널이면 떼지 못한다(None).
    pub(super) fn detach(&mut self, pane: PaneId) -> Option<Leaf> {
        let i = self.leaf_index(pane)?;
        let parent = self.nodes[i].parent?;
        let Kind::Split { a, b, .. } = self.nodes[parent].kind else { return None };
        let sibling = if a == i { b } else { a };
        let Kind::Leaf(leaf) = self.nodes[i].kind.clone() else { return None };
        let gp = self.nodes[parent].parent;
        self.relink(gp, parent, sibling);
        self.free.push(i);
        self.free.push(parent);
        if self.active == pane {
            self.point_active(self.first_pane(sibling));
        }
        Some(leaf)
    }

    /// 창에 패널이 하나뿐이면 그 잎을 꺼낸다(탭째 옮길 때).
    pub(super) fn only_leaf(&self) -> Option<&Leaf> {
        match &self.nodes[self.root].kind {
            Kind::Leaf(l) => Some(l),
            Kind::Split { .. } => None,
        }
    }

    /// 두 잎의 자리를 맞바꾼다. 활성 패널은 제 셸을 따라간다.
    fn exchange(&mut self, i: usize, j: usize) {
        if i == j {
            return;
        }
        let ki = self.nodes[i].kind.clone();
        let kj = std::mem::replace(&mut self.nodes[j].kind, ki);
        self.nodes[i].kind = kj;
    }

    /// 활성 패널을 잎 차례의 이웃과 맞바꾼다. 콘텐츠 패널이 끼면 거절한다(줌은 풀린다).
    pub fn swap_active(&mut self, forward: bool) {
        self.zoomed = false;
        let ls: Vec<(usize, PaneId, bool)> =
            self.leaves().map(|(i, l)| (i, l.pane, l.content.is_some())).collect();
        let n = ls.len();
        if n < 2 {
            return;
        }
        let Some(i) = ls.iter().position(|(_, p, _)| *p == self.active) else { return };
        let j = if forward { (i + 1) % n } else { (i + n - 1) % n };
        if ls[i].2 || ls[j].2 {
            return;
        }
        self.exchange(ls[i].0, ls[j].0);
    }

    /// 지정한 두 패널을 맞바꾼다(드래그). 바꿨으면 true.
    pub fn swap_ids(&mut self, id_a: PaneId, id_b: PaneId) -> bool {
        if id_a == id_b {
            return false;
        }
        let (Some(i), Some(j)) = (self.leaf_index(id_a), self.leaf_index(id_b)) else {
            return false;
        };
        let content = |k: usize| matches!(&self.nodes[k].kind, Kind::Leaf(l) if l.content.is_some());
        if content(i) || content(j) {
            return false;
        }
        self.zoomed = false;
        self.exchange(i, j);
        true
    }

    /// 모든 패널을 한 자리씩 돌린다.
    pub fn rotate(&mut self, forward: bool) {
        self.zoomed = false;
        let ls: Vec<(usize, Leaf)> = self.leaves().map(|(i, l)| (i, l.clone())).collect();
        let n = ls.len();
        if n < 2 {
            return;
        }
        let shift = if forward { 1 } else { n - 1 };
        for (k, (slot, _)) in ls.iter().enumerate() {
            self.nodes[*slot].kind = Kind::Leaf(ls[(k + shift) % n].1.clone());
        }
    }

    /// 패널이 하나뿐이면 줌은 늘 꺼진다.
    pub fn toggle_zoom(&mut self) {
        self.zoomed = self.pane_count() > 1 && !self.zoomed;
    }

    // ── 크기 ────────────────────────────────────────────────────────────

    /// 경계 끌기.
    pub fn resize_split(&mut self, split_id: i64, new_ratio: f64) {
        if let Some(i) = self.split_index(split_id)
            && let Kind::Split { ratio, .. } = &mut self.nodes[i].kind
        {
            *ratio = clamp_ratio(new_ratio);
        }
    }

    /// 그 번호의 분할이 있다. 정본은 이것을 찾은 뒤에야 새 비율을 쓴다.
    pub fn has_split(&self, split_id: i64) -> bool {
        self.split_index(split_id).is_some()
    }

    fn split_index(&self, split_id: i64) -> Option<usize> {
        self.walk().find(|i| matches!(&self.nodes[*i].kind, Kind::Split { id, .. } if *id == split_id))
    }

    /// 활성 패널에서 위로 올라가며 만나는 **첫 같은 방향 분할**의 경계를 `cells` 칸 민다.
    /// 칸 수는 마지막 배치의 폭·높이로 비율이 된다.
    pub fn resize_dir(&mut self, direction: &str, cells: f64) {
        let Some((i, avail)) = self.dir_split(direction) else { return };
        if let Kind::Split { ratio, .. } = &mut self.nodes[i].kind {
            let d = cells / f64::from(avail);
            let back = matches!(direction, "left" | "up");
            *ratio = clamp_ratio(if back { *ratio - d } else { *ratio + d });
        }
    }

    /// `resize_dir` 가 칸 수를 쓴다(옮길 경계가 있다). 정본은 그때에야 `cells` 로 셈한다.
    pub fn resize_dir_moves(&self, direction: &str) -> bool {
        self.dir_split(direction).is_some()
    }

    /// 옮길 분할과 그 분할에서 쓸 수 있는 칸 수. 칸이 없으면 None.
    fn dir_split(&self, direction: &str) -> Option<(usize, i32)> {
        let want = if matches!(direction, "left" | "right") { Orient::Lr } else { Orient::Tb };
        let mut at = self.leaf_index(self.active).and_then(|i| self.nodes[i].parent);
        while let Some(i) = at {
            let node = &self.nodes[i];
            if let Kind::Split { orient, rect, .. } = &node.kind
                && *orient == want
            {
                let len = if want == Orient::Lr { rect.w } else { rect.h };
                let avail = len.saturating_sub(1);
                return (avail > 0).then_some((i, avail));
            }
            at = node.parent;
        }
        None
    }

    // ── 프리셋 ──────────────────────────────────────────────────────────

    /// 노드들을 같은 크기로 나누는 분할 사슬. 비율은 1/남은 수.
    fn chain(&mut self, ids: &mut Ids, items: &[usize], orient: Orient) -> Option<usize> {
        let (last, rest) = items.split_last()?;
        let mut node = *last;
        for (k, item) in rest.iter().enumerate().rev() {
            let ratio = 1.0 / (items.len() - k) as f64;
            node = self.join(ids, orient, *item, node, ratio);
        }
        Some(node)
    }

    fn join(&mut self, ids: &mut Ids, orient: Orient, a: usize, b: usize, ratio: f64) -> usize {
        let id = ids.split();
        self.nodes.push(Node {
            parent: None,
            kind: Kind::Split { id, orient, ratio, a, b, rect: Rect::default() },
        });
        let s = self.nodes.len() - 1;
        self.nodes[a].parent = Some(s);
        self.nodes[b].parent = Some(s);
        s
    }

    /// 프리셋으로 트리를 다시 짠다. 잎 차례(b 먼저)로 채운다. 모르는 이름이면 줌만 풀린다.
    pub(super) fn apply_preset(&mut self, ids: &mut Ids, preset: &str) {
        self.zoomed = false;
        let known = LAYOUTS.contains(&preset) || matches!(preset, "even-h" | "even-v");
        if !known {
            return;
        }
        let leaves: Vec<Node> = self
            .leaves()
            .map(|(_, l)| Node { parent: None, kind: Kind::Leaf(l.clone()) })
            .collect();
        let n = leaves.len();
        self.nodes = leaves;
        self.free.clear();
        let all: Vec<usize> = (0..n).collect();
        let main = |w: &mut Self, ids: &mut Ids, outer: Orient, inner: Orient| {
            match w.chain(ids, &all[1..], inner) {
                Some(rest) => w.join(ids, outer, 0, rest, 0.5),
                None => 0,
            }
        };
        self.root = match preset {
            "even-horizontal" | "even-h" => self.chain(ids, &all, Orient::Lr).unwrap_or(0),
            "even-vertical" | "even-v" => self.chain(ids, &all, Orient::Tb).unwrap_or(0),
            "main-vertical" => main(self, ids, Orient::Lr, Orient::Tb),
            "main-horizontal" => main(self, ids, Orient::Tb, Orient::Lr),
            _ => {
                let mut cols = 1;
                while cols * cols < n {
                    cols += 1;
                }
                let rows: Vec<usize> =
                    all.chunks(cols).filter_map(|r| self.chain(ids, r, Orient::Lr)).collect();
                self.chain(ids, &rows, Orient::Tb).unwrap_or(0)
            }
        };
    }

    pub(super) fn cycle_layout(&mut self, ids: &mut Ids) {
        let n = LAYOUTS.len() as i64;
        self.layout_idx = self.layout_idx.wrapping_add(1).rem_euclid(n);
        self.apply_preset(ids, LAYOUTS[self.layout_idx as usize]);
    }

    // ── 저장된 트리에서 짓기 ────────────────────────────────────────────

    /// 저장된 노드에서 창을 짓는다. 잎은 `make` 가 a 먼저 순서로 만든다 — `Ok(None)` 이면 그
    /// 잎을 접고 형제를 올린다. 전부 접히면 `Ok(None)`.
    /// 모양이 틀렸거나 `make` 가 실패하면 그때까지 만든 패널을 `Err` 로 돌려준다(부르는
    /// 쪽이 PTY 를 닫는다).
    pub(super) fn build(
        ids: &mut Ids,
        spec: &Value,
        make: &mut dyn FnMut(&Map<String, Value>) -> Result<Option<Leaf>, ()>,
    ) -> Result<Option<Window>, Vec<PaneId>> {
        static NULL: Value = Value::Null;
        enum Step<'a> {
            Visit(&'a Value),
            Join(Orient, f64),
        }
        let mut w = Self::from_nodes(Vec::new(), 0, 0);
        let mut built = Vec::new();
        let mut done: Vec<Option<usize>> = Vec::new();
        let mut todo = vec![Step::Visit(spec)];
        while let Some(step) = todo.pop() {
            match step {
                Step::Visit(v) => {
                    let Some(m) = v.as_object() else { return Err(built) };
                    if m.get("type").and_then(Value::as_str) == Some("split") {
                        let Some(a) = m.get("a") else { return Err(built) };
                        // b 가 없어도 a 는 먼저 짓는다 — 살아 있는 PTY 를 건네받아야 닫을 수 있다.
                        let b = m.get("b").unwrap_or(&NULL);
                        let orient = m.get("orient").map_or(Orient::Lr, |o| {
                            Orient::from_wire(o.as_str().unwrap_or_default())
                        });
                        let ratio = m.get("ratio").and_then(Value::as_f64).unwrap_or(0.5);
                        todo.push(Step::Join(orient, ratio));
                        todo.push(Step::Visit(b));
                        todo.push(Step::Visit(a));
                    } else {
                        let Ok(leaf) = make(m) else { return Err(built) };
                        done.push(leaf.map(|l| {
                            built.push(l.pane);
                            w.nodes.push(Node { parent: None, kind: Kind::Leaf(l) });
                            w.nodes.len() - 1
                        }));
                    }
                }
                Step::Join(orient, ratio) => {
                    let b = done.pop().flatten();
                    let a = done.pop().flatten();
                    done.push(match (a, b) {
                        (Some(a), Some(b)) => Some(w.join(ids, orient, a, b, ratio)),
                        (one, None) | (None, one) => one,
                    });
                }
            }
        }
        let Some(root) = done.pop().flatten() else { return Ok(None) };
        w.root = root;
        w.active = w.first_pane(root);
        Ok(Some(w))
    }

    /// 복원 직후의 활성 패널. `last` 를 남기지 않는다.
    pub(super) fn restore_active(&mut self, pane: PaneId) {
        if self.contains(pane) {
            self.active = pane;
        }
    }

    /// 안쪽 약속이 지켜지나(시험용): 부모·자식이 서로를 가리키고, 활성 패널이 안에 있고,
    /// 패널이 겹치지 않는다.
    pub fn check(&self) -> Result<(), String> {
        if self.nodes[self.root].parent.is_some() {
            return Err("뿌리에 부모가 있다".into());
        }
        let mut seen = 0;
        for i in self.walk() {
            seen += 1;
            if seen > self.nodes.len() {
                return Err("트리가 돈다".into());
            }
            if let Kind::Split { a, b, .. } = &self.nodes[i].kind
                && (self.nodes[*a].parent != Some(i) || self.nodes[*b].parent != Some(i))
            {
                return Err(format!("자식 {a}·{b} 가 부모 {i} 를 안 가리킨다"));
            }
        }
        if seen + self.free.len() != self.nodes.len() {
            return Err(format!("노드가 샌다: 산 것 {seen} 빈 것 {}", self.free.len()));
        }
        let mut ps = self.panes();
        if !ps.contains(&self.active) {
            return Err(format!("활성 패널 {} 이 창에 없다", self.active));
        }
        let n = ps.len();
        ps.sort_unstable();
        ps.dedup();
        if ps.len() != n {
            return Err("패널이 두 번 달렸다".into());
        }
        Ok(())
    }
}

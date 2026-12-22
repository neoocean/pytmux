//! 탭과 세션. 정본 `model.Tab`·`model.Session` 과 `servertree.py` 의 탭 조작.
//!
//! `Session::tabs` 는 늘 「비고정 먼저, 고정 나중」을 지향한다. 다만 break_pane 과 레이아웃
//! 불러오기는 정본에서도 맨 뒤에 붙인다 — 다음 고정 조작이 그때 정리한다.

use super::window::{PaneId, Window};

/// 세션을 가리키는 안정 번호. 이름은 바뀔 수 있어 클라 상태는 이것으로 묶는다(와이어에는
/// 안 나간다).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SessionId(pub(super) u64);

/// 탭 하나 = 창 하나.
#[derive(Clone, Debug)]
pub struct Tab {
    /// 프로세스 수명 동안 안 바뀌는 번호. 위치(`index`)는 옮기거나 닫을 때마다 다시 매긴다.
    wid: i64,
    pub name: String,
    pub window: Window,
    pub has_activity: bool,
    pub has_bell: bool,
    pub has_claude_done: bool,
    pub monitor_activity: bool,
    pub monitor_bell: bool,
    pub monitor_claude: bool,
    pub(super) pinned: bool,
}

impl Tab {
    pub(super) fn new(wid: i64, name: String, window: Window) -> Self {
        Self {
            wid,
            name,
            window,
            has_activity: false,
            has_bell: false,
            has_claude_done: false,
            monitor_activity: false,
            monitor_bell: true,
            monitor_claude: true,
            pinned: false,
        }
    }

    pub fn wid(&self) -> i64 {
        self.wid
    }

    pub fn pinned(&self) -> bool {
        self.pinned
    }
}

/// 트리 밖에 떠 있는 PTY 하나(display-popup).
#[derive(Clone, Debug, PartialEq)]
pub struct Popup {
    pub pane: PaneId,
    pub title: String,
    pub cmd: String,
    pub want_w: Option<i32>,
    pub want_h: Option<i32>,
}

/// 탭 순서를 옮기는 자리 이름(`move_current_tab` 의 `where`).
fn where_to(name: &str, i: i64, n: i64) -> Option<i64> {
    match name {
        "left" => Some(i - 1),
        "right" => Some(i + 1),
        "first" => Some(0),
        "last" => Some(n - 1),
        _ => None,
    }
}

#[derive(Clone, Debug)]
pub struct Session {
    pub(super) id: SessionId,
    pub(super) name: String,
    pub(super) tabs: Vec<Tab>,
    pub(super) active_index: usize,
    /// 직전 활성 탭의 위치. 탭이 닫혀도 정본은 고치지 않는다 — 쓸 때 범위를 본다.
    pub(super) last_index: usize,
    pub popup: Option<Popup>,
    /// 마지막으로 실제 적용한 격자 크기. 다시 미러링할지 판정할 때 쓴다.
    pub applied_size: Option<(i32, i32)>,
}

impl Session {
    pub(super) fn new(id: SessionId, name: String, tabs: Vec<Tab>) -> Self {
        Self { id, name, tabs, active_index: 0, last_index: 0, popup: None, applied_size: None }
    }

    pub fn id(&self) -> SessionId {
        self.id
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn tabs(&self) -> &[Tab] {
        &self.tabs
    }

    /// 탭의 표시와 창 옵션을 고칠 때 쓴다. 탭을 넣고 빼는 것은 `Tree` 를 지난다.
    pub fn tabs_mut(&mut self) -> &mut [Tab] {
        &mut self.tabs
    }

    pub fn active_index(&self) -> usize {
        self.active_index
    }

    pub fn last_index(&self) -> usize {
        self.last_index
    }

    pub fn active_tab(&self) -> Option<&Tab> {
        self.tabs.get(self.active_index)
    }

    pub fn active_tab_mut(&mut self) -> Option<&mut Tab> {
        self.tabs.get_mut(self.active_index)
    }

    pub fn active_window(&self) -> Option<&Window> {
        self.active_tab().map(|t| &t.window)
    }

    pub fn active_window_mut(&mut self) -> Option<&mut Window> {
        self.active_tab_mut().map(|t| &mut t.window)
    }

    pub fn tab_by_wid(&self, wid: i64) -> Option<&Tab> {
        self.tabs.iter().find(|t| t.wid == wid)
    }

    pub fn index_of_wid(&self, wid: i64) -> Option<usize> {
        self.tabs.iter().position(|t| t.wid == wid)
    }

    /// 와이어에서 온 위치를 범위 안의 값으로만 바꾼다.
    fn at(&self, index: i64) -> Option<usize> {
        usize::try_from(index).ok().filter(|i| *i < self.tabs.len())
    }

    /// 같은 종류의 콘텐츠 탭이 있는 자리.
    pub fn content_tab(&self, kind: &str) -> Option<usize> {
        self.tabs.iter().position(|t| t.window.content_kind() == Some(kind))
    }

    /// 분할·합치기·스왑·다시 띄우기를 콘텐츠 탭이라 거절해야 하나. 활성 탭과 `others` 를 본다.
    /// true 면 부르는 쪽이 `msg.content_tab_refused` 알림을 보내고 그만둔다.
    pub fn content_refused(&self, others: &[i64]) -> bool {
        let others = others.iter().filter_map(|i| self.at(*i));
        std::iter::once(self.active_index)
            .chain(others)
            .filter_map(|i| self.tabs.get(i))
            .any(|t| t.window.has_content())
    }

    // ── 고르기 ──────────────────────────────────────────────────────────

    pub fn select(&mut self, index: i64) {
        let Some(i) = self.at(index) else { return };
        if i != self.active_index {
            self.last_index = self.active_index;
        }
        self.active_index = i;
        let t = &mut self.tabs[i];
        t.has_activity = false;
        t.has_bell = false;
        t.has_claude_done = false;
    }

    /// `select_window`: wid 가 있으면 그 탭의 **지금** 위치로 간다. 없어졌으면 보낸 위치로.
    pub fn select_wid_or(&mut self, wid: Option<i64>, index: i64) {
        let at = wid.and_then(|w| self.index_of_wid(w)).map_or(index, |i| i as i64);
        self.select(at);
    }

    pub fn select_next(&mut self) {
        self.step(1);
    }

    pub fn select_prev(&mut self) {
        self.step(-1);
    }

    fn step(&mut self, by: i64) {
        let n = self.tabs.len() as i64;
        if n > 0 {
            self.select((self.active_index as i64 + by).rem_euclid(n));
        }
    }

    pub fn select_last(&mut self) {
        self.select(self.last_index as i64);
    }

    /// 그 탭에 그 패널이 있으면 탭과 패널을 함께 고른다.
    pub fn select_tab_pane(&mut self, wid: i64, pane: PaneId) -> bool {
        let Some(i) = self.index_of_wid(wid) else { return false };
        if !self.tabs[i].window.contains(pane) {
            return false;
        }
        self.select(i as i64);
        self.tabs[i].window.set_active(pane)
    }

    // ── 옮기기와 고정 ───────────────────────────────────────────────────

    /// 첫 고정 탭의 자리 = 비고정 구역의 끝.
    pub(super) fn first_pinned(&self) -> usize {
        self.tabs.iter().position(|t| t.pinned).unwrap_or(self.tabs.len())
    }

    /// 그 탭이 속한 구역의 양 끝(포함). 이동은 이 안에서만 한다.
    fn zone(&self, index: usize) -> (usize, usize) {
        let fp = self.first_pinned();
        if index < fp { (0, fp - 1) } else { (fp, self.tabs.len().saturating_sub(1)) }
    }

    fn clamp_to_zone(&self, index: usize, to: i64) -> usize {
        let (lo, hi) = self.zone(index);
        to.min(hi as i64).max(lo as i64) as usize
    }

    fn shift(&mut self, from: usize, to: usize) {
        let tab = self.tabs.remove(from);
        self.tabs.insert(to.min(self.tabs.len()), tab);
    }

    /// 활성 탭을 그 자리로(구역 안으로 자른다).
    pub fn move_active(&mut self, new_index: i64) {
        if self.tabs.len() < 2 {
            return;
        }
        let to = self.clamp_to_zone(self.active_index, new_index);
        self.shift(self.active_index, to);
        self.active_index = to;
    }

    /// 활성 탭과 그 자리의 탭을 맞바꾼다. 구역이 다르면 안 한다.
    pub fn swap_active(&mut self, target: i64) {
        let Some(t) = self.at(target) else { return };
        let (lo, hi) = self.zone(self.active_index);
        if t == self.active_index || t < lo || t > hi {
            return;
        }
        self.tabs.swap(self.active_index, t);
        self.active_index = t;
    }

    /// 탭 하나를 옮긴다. 활성 탭은 계속 같은 탭이다.
    pub fn move_tab(&mut self, index: i64, to: i64) {
        let Some(from) = self.at(index) else { return };
        if self.tabs.len() < 2 {
            return;
        }
        let to = self.clamp_to_zone(from, to);
        if to == from {
            return;
        }
        let active = self.active_tab().map(Tab::wid);
        self.shift(from, to);
        if let Some(i) = active.and_then(|w| self.index_of_wid(w)) {
            self.active_index = i;
        }
    }

    pub fn move_current(&mut self, place: &str) {
        let i = self.active_index as i64;
        if let Some(to) = where_to(place, i, self.tabs.len() as i64) {
            self.move_tab(i, to);
        }
    }

    /// 비고정을 앞으로, 고정을 뒤로 모은다(안에서의 순서는 그대로). 활성·직전 탭은 같은
    /// 탭을 계속 가리킨다.
    pub(super) fn normalize_pins(&mut self) {
        let active = self.active_tab().map(Tab::wid);
        let last = self.tabs.get(self.last_index).map(Tab::wid);
        self.tabs.sort_by_key(|t| t.pinned);
        if let Some(i) = active.and_then(|w| self.index_of_wid(w)) {
            self.active_index = i;
        }
        if let Some(i) = last.and_then(|w| self.index_of_wid(w)) {
            self.last_index = i;
        }
    }

    pub fn set_pinned(&mut self, index: i64, value: bool) {
        let Some(i) = self.at(index) else { return };
        self.tabs[i].pinned = value;
        self.normalize_pins();
    }

    /// `index` 가 없으면 활성 탭.
    pub fn toggle_pin(&mut self, index: Option<i64>) {
        let i = index.unwrap_or(self.active_index as i64);
        if let Some(at) = self.at(i) {
            self.set_pinned(i, !self.tabs[at].pinned);
        }
    }

    // ── 이름과 표시 ─────────────────────────────────────────────────────

    /// 활성 탭의 이름을 사람이 정한다. 자동 이름은 꺼진다. 적용한 이름을 돌려준다 — 패널
    /// 하나짜리 Claude 탭이면 부르는 쪽이 세션 이름도 맞춘다.
    pub fn rename_active(&mut self, name: &str) -> Option<String> {
        let name = sanitize_tab_name(name);
        if name.is_empty() {
            return None;
        }
        let t = self.active_tab_mut()?;
        t.name.clone_from(&name);
        t.window.auto_rename = false;
        Some(name)
    }

    /// 포그라운드 명령 이름을 탭 이름으로. 재는 사이 탭이 닫혔거나 활성 패널이 바뀌었거나
    /// 사람이 이름을 정했으면 안 쓴다. 바꿨으면 true.
    pub fn apply_auto_name(&mut self, wid: i64, pane: PaneId, cmd: &str) -> bool {
        let name = sanitize_tab_name(cmd);
        let Some(t) = self.tabs.iter_mut().find(|t| t.wid == wid) else { return false };
        if name.is_empty()
            || name == t.name
            || !t.window.auto_rename
            || t.window.active_pane() != pane
        {
            return false;
        }
        t.name = name;
        true
    }

    /// 활성 탭의 활동·벨 감시. `which` 가 `activity` 가 아니면 전부 벨이다.
    pub fn set_monitor(&mut self, which: &str, value: Option<bool>) {
        let Some(t) = self.active_tab_mut() else { return };
        let flag =
            if which == "activity" { &mut t.monitor_activity } else { &mut t.monitor_bell };
        *flag = value.unwrap_or(!*flag);
    }

    /// 탭을 넣고 뺀 뒤 활성 위치를 범위 안으로.
    pub(super) fn clamp_active(&mut self) {
        self.active_index = self.active_index.min(self.tabs.len().saturating_sub(1));
    }
}

/// 탭 이름의 글자 수 상한.
pub const TAB_NAME_MAX: usize = 128;

/// 제어문자(C0·DEL·C1)를 걷고 길이를 자른다. 탭바에 그대로 그려지고 매 프레임 방송된다.
pub fn sanitize_tab_name(name: &str) -> String {
    name.chars().filter(|c| !c.is_control()).take(TAB_NAME_MAX).collect()
}

//! 세션 트리와 레이아웃. 정본 `model.py` 의 Session·Tab·Window·Split 과 `servertree.py`.
//!
//! PTY·화면·소켓을 모른다. 패널은 번호([`PaneId`])로만 다루고, 제목·마우스 같은 값은 메시지를
//! 만들 때 부르는 쪽이 채운다. 잠금도 없다 — 스레드 하나가 [`Tree`] 를 소유한다.
//!
//! - `geom` — 사각형·격자 크기 셈
//! - `window` — 창 하나의 분할 트리
//! - `session` — 탭과 세션
//! - `wire` — `layout`·`tree` 메시지
//! - `persist` — `layout.json`·`resume.json` 의 트리 부분
//!
//! 탭 하나 안에서 끝나는 조작은 [`Window`]·[`Session`] 의 메서드이고, 번호를 새로 매기거나 탭·
//! 세션이 생기고 사라지는 조작은 [`Tree`] 의 메서드다. 패널이 빠지는 조작은 PTY 를 닫을 패널을
//! [`Removed`] 로 돌려준다.

mod geom;
mod persist;
mod session;
mod window;
mod wire;

pub use geom::{
    ClientView, ContentRect, MIN_H, MIN_W, Orient, Rect, WindowSize, child_rects, clamp_ratio,
    content_rect, popup_content_size, popup_rect, session_size,
};
pub use persist::{
    CONTENT_ARGS_MAX, MakeLeaf, RestoreReport, ResumeSource, bounded_args, content_from_spec,
    export_layout_node,
};
pub use session::{Popup, Session, SessionId, TAB_NAME_MAX, Tab, sanitize_tab_name};
pub use window::{Content, Divider, LAYOUTS, Leaf, PaneId, Window};
pub use wire::{LayoutGeom, PaneGeom, PopupGeom, TitlebarGeom};

use serde_json::Value;
use window::Ids;

/// 세션이 사라졌다. 부르는 쪽은 **같은 걸음에** 그 세션을 보던 클라를 전부 `fallback` 으로
/// 옮긴다(None 이면 세션이 하나도 없다 — `exit_empty` 판정). 안 옮기면 그 클라는 프레임도
/// `bye` 도 못 받고 멎는다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Dropped {
    pub session: SessionId,
    pub name: String,
    pub fallback: Option<SessionId>,
}

/// 트리에서 빠진 것들.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Removed {
    pub session: SessionId,
    /// 닫힌 탭들의 wid.
    pub tabs: Vec<i64>,
    /// 트리에서 빠진 패널들(함께 닫힌 콘텐츠 패널과 팝업 포함).
    pub panes: Vec<PaneId>,
    pub dropped: Option<Dropped>,
}

/// 서버의 모든 세션.
#[derive(Debug, Default)]
pub struct Tree {
    /// 만든 순서. 이름을 바꾸면 맨 뒤로 간다(정본의 dict 와 같다).
    sessions: Vec<Session>,
    ids: Ids,
    /// 이름 없는 세션에 붙일 다음 번호.
    name_seq: u64,
    session_seq: u64,
}

impl Tree {
    pub fn new() -> Self {
        Self::default()
    }

    // ── 찾기 ────────────────────────────────────────────────────────────

    pub fn sessions(&self) -> &[Session] {
        &self.sessions
    }

    pub fn is_empty(&self) -> bool {
        self.sessions.is_empty()
    }

    pub fn first(&self) -> Option<SessionId> {
        self.sessions.first().map(Session::id)
    }

    pub fn session(&self, id: SessionId) -> Option<&Session> {
        self.sessions.iter().find(|s| s.id == id)
    }

    pub fn session_mut(&mut self, id: SessionId) -> Option<&mut Session> {
        self.sessions.iter_mut().find(|s| s.id == id)
    }

    pub fn by_name(&self, name: &str) -> Option<SessionId> {
        self.sessions.iter().find(|s| s.name == name).map(Session::id)
    }

    /// 패널이 든 세션과 탭의 wid. 팝업이면 wid 가 없다.
    pub fn locate(&self, pane: PaneId) -> Option<(SessionId, Option<i64>)> {
        self.sessions.iter().find_map(|s| {
            let tab = s.tabs.iter().find(|t| t.window.contains(pane)).map(Tab::wid);
            let popup = s.popup.as_ref().is_some_and(|p| p.pane == pane);
            (tab.is_some() || popup).then_some((s.id, tab))
        })
    }

    /// 트리의 모든 패널(팝업 제외). 세션·탭 차례이고 탭 안은 잎 차례다.
    pub fn all_panes(&self) -> Vec<PaneId> {
        self.sessions.iter().flat_map(|s| &s.tabs).flat_map(|t| t.window.panes()).collect()
    }

    fn active_parts(&mut self, id: SessionId) -> Option<(&mut Session, &mut Ids)> {
        let s = self.sessions.iter_mut().find(|s| s.id == id)?;
        Some((s, &mut self.ids))
    }

    // ── 세션 ────────────────────────────────────────────────────────────

    fn next_session_id(&mut self) -> SessionId {
        self.session_seq += 1;
        SessionId(self.session_seq)
    }

    /// 겹치지 않는 이름. 비었으면 번호, 겹치면 `-1`·`-2`…
    fn unique_name(&mut self, name: Option<&str>) -> String {
        match name.filter(|n| !n.is_empty()) {
            None => loop {
                let n = self.name_seq.to_string();
                self.name_seq += 1;
                if self.by_name(&n).is_none() {
                    return n;
                }
            },
            Some(n) if self.by_name(n).is_none() => n.to_string(),
            Some(n) => {
                let mut i = 1u64;
                loop {
                    let cand = format!("{n}-{i}");
                    if self.by_name(&cand).is_none() {
                        return cand;
                    }
                    i += 1;
                }
            }
        }
    }

    pub fn new_session(&mut self, name: Option<&str>, leaf: Leaf) -> SessionId {
        let name = self.unique_name(name);
        let id = self.next_session_id();
        let tab = Tab::new(self.ids.win(), "win".into(), Window::new(leaf));
        self.sessions.push(Session::new(id, name, vec![tab]));
        id
    }

    /// 이름을 바꾼다. 비었거나 이미 있는 이름이면 안 바꾼다.
    pub fn rename_session(&mut self, id: SessionId, name: &str) -> bool {
        if name.is_empty() || self.by_name(name).is_some() {
            return false;
        }
        let Some(i) = self.sessions.iter().position(|s| s.id == id) else { return false };
        let mut s = self.sessions.remove(i);
        s.name = name.to_string();
        self.sessions.push(s);
        true
    }

    /// 세션을 통째로 닫는다.
    pub fn kill_session(&mut self, id: SessionId) -> Option<Removed> {
        let s = self.session(id)?;
        let tabs = s.tabs.iter().map(Tab::wid).collect();
        let panes = s.tabs.iter().flat_map(|t| t.window.panes()).collect();
        Some(self.finish(id, tabs, panes, true))
    }

    /// 탭·패널이 빠진 뒤의 정리: 콘텐츠 탭만 남았으면 그것도 닫고, 탭이 없으면 세션을 지운다.
    fn finish(
        &mut self,
        id: SessionId,
        mut tabs: Vec<i64>,
        mut panes: Vec<PaneId>,
        whole: bool,
    ) -> Removed {
        let mut dropped = None;
        if let Some(i) = self.sessions.iter().position(|s| s.id == id) {
            let s = &mut self.sessions[i];
            if !whole && s.tabs.iter().all(|t| t.window.content_kind().is_some()) {
                tabs.extend(s.tabs.iter().map(Tab::wid));
                panes.extend(s.tabs.iter().flat_map(|t| t.window.panes()));
                s.tabs.clear();
            }
            s.clamp_active();
            if whole || s.tabs.is_empty() {
                let s = self.sessions.remove(i);
                panes.extend(s.popup.map(|p| p.pane));
                dropped = Some(Dropped { session: id, name: s.name, fallback: self.first() });
            }
        }
        Removed { session: id, tabs, panes, dropped }
    }

    // ── 탭 ──────────────────────────────────────────────────────────────

    /// 새 탭을 비고정 구역의 끝에 넣고 활성으로 만든다. wid 를 돌려준다.
    pub fn new_tab(&mut self, id: SessionId, leaf: Leaf) -> Option<i64> {
        self.insert_tab(id, "win".into(), Window::new(leaf))
    }

    /// 콘텐츠 탭을 연다. 같은 종류가 이미 있는지는 [`Session::content_tab`] 으로 먼저 본다.
    /// 이름은 종류가 정하므로 자동 이름을 끈다.
    pub fn new_content_tab(&mut self, id: SessionId, title: &str, leaf: Leaf) -> Option<i64> {
        let mut name = sanitize_tab_name(title);
        if name.is_empty() {
            name = leaf.content.as_ref().map(|c| c.kind.clone()).unwrap_or_default();
        }
        let mut w = Window::new(leaf);
        w.auto_rename = false;
        self.insert_tab(id, name, w)
    }

    fn insert_tab(&mut self, id: SessionId, name: String, window: Window) -> Option<i64> {
        let (s, ids) = self.active_parts(id)?;
        let wid = ids.win();
        let prev = s.active_tab().map(Tab::wid);
        let pos = s.first_pinned();
        s.tabs.insert(pos, Tab::new(wid, name, window));
        s.last_index = prev.and_then(|w| s.index_of_wid(w)).unwrap_or(pos);
        s.active_index = pos;
        Some(wid)
    }

    /// 저장해 둔 레이아웃을 새 탭으로 연다. 정본대로 **맨 뒤**에 붙는다(고정 탭 뒤일 수 있다).
    pub fn append_window(&mut self, id: SessionId, name: &str, window: Window) -> Option<i64> {
        let (s, ids) = self.active_parts(id)?;
        let wid = ids.win();
        s.tabs.push(Tab::new(wid, name.to_string(), window));
        s.last_index = s.active_index;
        s.active_index = s.tabs.len() - 1;
        Some(wid)
    }

    /// 활성 탭의 창을 갈아 끼운다. 밀려난 패널들을 돌려준다.
    pub fn replace_window(&mut self, id: SessionId, window: Window) -> Option<Vec<PaneId>> {
        let old = self.session_mut(id)?.active_window_mut()?;
        Some(std::mem::replace(old, window).panes())
    }

    /// 활성 탭을 닫는다.
    pub fn kill_active_tab(&mut self, id: SessionId) -> Option<Removed> {
        let s = self.session_mut(id)?;
        if s.active_index >= s.tabs.len() {
            return None;
        }
        let tab = s.tabs.remove(s.active_index);
        Some(self.finish(id, vec![tab.wid()], tab.window.panes(), false))
    }

    // ── 패널 ────────────────────────────────────────────────────────────

    /// 활성 패널을 나누면 새 패널이 가질 내용 크기. 셸은 이 크기로 띄운다 — 작게 띄웠다가
    /// 키우면 첫 출력이 접힌다. 줌은 여기서 풀린다. 콘텐츠 패널이면 None(나누지 않는다).
    pub fn split_spawn_size(
        &mut self,
        id: SessionId,
        orient: Orient,
        (cols, rows): (i32, i32),
    ) -> Option<(i32, i32)> {
        let w = self.session_mut(id)?.active_window_mut()?;
        if w.leaf(w.active_pane())?.content.is_some() {
            return None;
        }
        w.zoomed = false;
        w.layout_full(Rect::new(0, 0, cols, rows));
        let target = w.leaf(w.active_pane())?.rect;
        let (_, b, _) = child_rects(orient, 0.5, target);
        let c = content_rect(b, true, w.border_status).rect;
        Some((c.w.max(MIN_W), c.h.max(MIN_H)))
    }

    /// 활성 패널을 나눠 새 패널을 b 쪽(오른쪽·아래)에 넣고 활성으로 만든다. 크기는 먼저
    /// [`Tree::split_spawn_size`] 로 묻는다. 콘텐츠 탭이면 false.
    pub fn split(&mut self, id: SessionId, orient: Orient, leaf: Leaf) -> bool {
        let Some((s, ids)) = self.active_parts(id) else { return false };
        let Some(w) = s.active_window_mut() else { return false };
        if w.leaf(w.active_pane()).is_none_or(|l| l.content.is_some()) {
            return false;
        }
        w.split_active(ids, orient, leaf);
        true
    }

    /// 패널 하나를 뺀다(셸이 끝났거나 닫았을 때). 창의 마지막 패널이면 탭이, 마지막 탭이면
    /// 세션이 사라진다. 팝업은 여기서 안 찾는다 — [`Session::popup`] 을 비우면 된다.
    ///
    /// 앞쪽 뒷탭이 닫혀도 활성 위치를 당기지 않는다(정본과 같다 — 활성 탭이 하나 뒤로 넘어간다).
    pub fn remove_pane(&mut self, pane: PaneId) -> Option<Removed> {
        let (id, wid) = self.locate(pane)?;
        let s = self.session_mut(id)?;
        let i = s.index_of_wid(wid?)?;
        if s.tabs[i].window.detach(pane).is_some() {
            return Some(Removed { session: id, tabs: vec![], panes: vec![pane], dropped: None });
        }
        let tab = s.tabs.remove(i);
        Some(self.finish(id, vec![tab.wid()], vec![pane], false))
    }

    /// 활성 패널을 새 탭으로 떼어 낸다. 정본대로 맨 뒤에 붙고 직전 탭은 안 고친다.
    pub fn break_pane(&mut self, id: SessionId) -> bool {
        let Some((s, ids)) = self.active_parts(id) else { return false };
        let Some(w) = s.active_window_mut() else { return false };
        let pane = w.active_pane();
        if w.leaf(pane).is_none_or(|l| l.content.is_some()) {
            return false;
        }
        let Some(leaf) = w.detach(pane) else { return false };
        w.zoomed = false;
        s.tabs.push(Tab::new(ids.win(), "win".into(), Window::new(leaf)));
        s.active_index = s.tabs.len() - 1;
        true
    }

    /// 다른 탭의 활성 패널을 지금 활성 패널 옆으로 가져온다. `src` 가 없으면 왼쪽 탭.
    pub fn join_pane(&mut self, id: SessionId, src: Option<i64>, orient: Orient) -> bool {
        let Some(s) = self.session(id) else { return false };
        let (n, active) = (s.tabs.len(), s.active_index);
        if n < 2 {
            return false;
        }
        let src = match src {
            None => (active + n - 1) % n,
            Some(i) => match usize::try_from(i) {
                Ok(i) if i < n => i,
                _ => return false,
            },
        };
        let pane = s.tabs[src].window.active_pane();
        self.transfer(id, src, pane, active, orient)
    }

    /// 활성 탭의 패널을 다른 탭의 활성 패널 아래로 옮긴다. 그 탭이 활성이 된다.
    pub fn move_pane_to_tab(&mut self, id: SessionId, pane: PaneId, target: i64) -> bool {
        let Some(s) = self.session(id) else { return false };
        match usize::try_from(target) {
            Ok(t) if t < s.tabs.len() => self.transfer(id, s.active_index, pane, t, Orient::Tb),
            _ => false,
        }
    }

    /// `from` 탭의 패널을 `to` 탭의 활성 패널과 나눠 넣고 `to` 를 활성으로. `from` 이 비면 닫힌다.
    fn transfer(
        &mut self,
        id: SessionId,
        from: usize,
        pane: PaneId,
        to: usize,
        orient: Orient,
    ) -> bool {
        let Some((s, ids)) = self.active_parts(id) else { return false };
        if from == to || from >= s.tabs.len() || to >= s.tabs.len() {
            return false;
        }
        let dst = s.tabs[to].wid();
        let Some(found) = s.tabs[from].window.leaf(pane) else { return false };
        if found.content.is_some() || s.tabs[to].window.has_content() {
            return false;
        }
        let single = s.tabs[from].window.only_leaf().cloned();
        let emptied = single.is_some();
        let Some(leaf) = single.or_else(|| s.tabs[from].window.detach(pane)) else { return false };
        s.tabs[to].window.split_active(ids, orient, leaf);
        if emptied {
            s.tabs.remove(from);
        }
        if let Some(i) = s.index_of_wid(dst) {
            s.active_index = i;
        }
        true
    }

    // ── 프리셋 ──────────────────────────────────────────────────────────

    pub fn select_layout(&mut self, id: SessionId, preset: &str) {
        if let Some((s, ids)) = self.active_parts(id)
            && let Some(w) = s.active_window_mut()
        {
            w.apply_preset(ids, preset);
        }
    }

    pub fn cycle_layout(&mut self, id: SessionId) {
        if let Some((s, ids)) = self.active_parts(id)
            && let Some(w) = s.active_window_mut()
        {
            w.cycle_layout(ids);
        }
    }

    // ── 메시지 ──────────────────────────────────────────────────────────

    /// 활성 창의 배치. 부르는 쪽은 [`LayoutGeom::resizes`] 를 PTY 에 적용한 뒤
    /// [`LayoutGeom::to_msg`] 를 보낸다. 크기는 [`session_size`] 로 정하고, 그 값을 썼으면
    /// [`Session::applied_size`] 에 적는다.
    pub fn layout(
        &mut self,
        id: SessionId,
        cols: i32,
        rows: i32,
        single_border: bool,
    ) -> Option<LayoutGeom> {
        let s = self.session_mut(id)?;
        let popup = s.popup.as_ref().map(|p| PopupGeom::of(p, cols, rows));
        let mut g = wire::window_geom(s.active_window_mut()?, cols, rows, single_border);
        g.popup = popup;
        Some(g)
    }

    /// `tree` 메시지. `overview` 가 패널 한 건을 만든다.
    pub fn tree_msg(&self, overview: &mut dyn FnMut(PaneId) -> Value) -> Value {
        wire::tree_msg(&self.sessions, overview)
    }
}

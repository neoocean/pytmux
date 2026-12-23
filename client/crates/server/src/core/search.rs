//! 스크롤백 검색과 블록 접기. 정본 `server._pane_search_steps`·`search_all_panes`·`search_goto` 와
//! `servercmd._cmd_fold`·`serverio._screen_payload` 의 접힌 갈래.
//!
//! 훑는 일은 딴 스레드가 조각내 한다 — 조각마다 화면 잠금을 놓아 파서와 코어가 끼어든다. 찾은 줄을
//! 화면 가운데로 옮기는 일과 회신은 코어가 [`Done`] 을 받아 한다.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};
use vt::gfx::WirePlacement;
use vt::pane::{Pane, PaneCore};
use vt::wire::Matcher;

use super::fold::{self, Span};
use super::hub::Hub;
use super::img::fold_wire;
use super::state::{Core, Event};
use crate::cmd::args::{int, int_or, strip, truthy};
use crate::cmd::search as ask;
use crate::cmd::ClientId;
use crate::pipeline::PaneIo;
use crate::pipeline::frames::framed;
use crate::remote::search::{Answer, TIMEOUT, Waiters, merge, plan};
use crate::tree::{PaneId, SessionId};

/// 전역 검색: 전체 상한 · 패널 상한 · 한 줄의 글자.
pub const ALL_MAX: usize = 200;
pub const PER_PANE: usize = 20;
const PREVIEW: usize = 200;
/// 잠금 하나를 쥐고 훑는 줄 수와 시간.
const CHUNK: usize = 256;
const SLICE: Duration = Duration::from_millis(3);
/// 이만큼까지는 스레드를 안 띄운다.
const INLINE: usize = 1024;
/// 출력이 흘러 처음부터 다시 훑는 횟수. 넘으면 잠금 하나로 끝까지 읽는다.
const RETRIES: usize = 2;

type Rows = Option<(usize, usize)>;

/// 검색과 접힘의 상태. 화면(`vt::Pane`)이 갖지 않는 것만 여기 있다.
#[derive(Default)]
pub struct Search {
    /// 패널의 검색이 뒤지는 절대 행 범위. `n`/`N` 이 이어 쓴다.
    rows: HashMap<PaneId, Rows>,
    /// 패널마다 마지막 요청. 앞 요청의 늦은 결과는 버린다.
    latest: HashMap<PaneId, u64>,
    seq: u64,
    /// 클라마다 돌고 있는 전역 검색의 중단 표식.
    all: HashMap<ClientId, Arc<AtomicBool>>,
    folds: HashMap<(ClientId, PaneId), Fold>,
    waiters: Waiters,
    /// 상류의 회신을 기다리는 전역 검색.
    asked: Vec<Asked>,
}

/// 상류들에 물어 둔 전역 검색 하나.
struct Asked {
    client: ClientId,
    session: SessionId,
    out: Map<String, Value>,
    reply: Reply,
    /// 상류마다 (이름, 기다리는 토큰, 답).
    hosts: Vec<(String, Option<String>, Answer)>,
    until: f64,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct Fold {
    ranges: Vec<Span>,
    /// 라이브에서 위로 올라간 표시 행 수.
    scroll: usize,
}

impl Search {
    pub fn forget_pane(&mut self, pane: PaneId) {
        self.rows.remove(&pane);
        self.latest.remove(&pane);
        self.folds.retain(|(_, p), _| *p != pane);
    }

    pub fn forget_client(&mut self, id: ClientId) {
        self.folds.retain(|(c, _), _| *c != id);
        self.cancel(id);
    }

    fn cancel(&mut self, id: ClientId) {
        if let Some(stop) = self.all.remove(&id) {
            stop.store(true, Ordering::Release);
        }
    }

    /// 상류를 기다리는 때.
    pub fn deadline(&self) -> Option<f64> {
        self.asked.iter().map(|a| a.until).reduce(f64::min)
    }

    /// 접은 클라에 보낼 그림 배치. 접힌 것이 없거나 대체 화면이면 `None`.
    pub fn fold_img(&self, id: ClientId, pane: PaneId, p: &PaneCore) -> Option<Vec<WirePlacement>> {
        let f = self.folds.get(&(id, pane)).filter(|_| !p.alt_active())?;
        let map = fold::fold_map(p.history_len() + p.screen().lines(), &f.ranges);
        let (first, shown) = fold::viewport(&map, p.screen().lines(), f.scroll);
        let wide = |v: &[Span]| -> Vec<(i64, i64)> { v.iter().map(|r| (r.0 as i64, r.1 as i64)).collect() };
        Some(fold_wire(p, &wide(&f.ranges), &wide(&map), first as i64, &wide(shown)))
    }

    /// 키를 치거나 붙여넣은 패널은 접힌 채로도 바닥을 본다. 옮겼으면 true.
    pub fn reset_scroll(&mut self, pane: PaneId) -> bool {
        let mut moved = false;
        for (_, f) in self.folds.iter_mut().filter(|((_, p), _)| *p == pane) {
            moved |= std::mem::take(&mut f.scroll) != 0;
        }
        moved
    }
}

/// 검색 스레드의 결과.
pub enum Done {
    Pane { client: ClientId, session: SessionId, pane: PaneId, ticket: u64, want: Want, found: Option<usize> },
    All { client: ClientId, session: SessionId, found: Vec<(PaneId, Hits)>, reply: Reply },
}

/// 패널 안 검색 하나.
#[derive(Clone)]
pub struct Want {
    query: String,
    up: bool,
    rows: Rows,
    /// 새 검색어다. 앞 위치를 잊고 지금 보이는 곳부터 찾는다.
    fresh: bool,
}

#[derive(Debug, Default)]
pub struct Hits {
    rows: Vec<(usize, String)>,
    capped: bool,
}

/// 전역 검색의 회신에 돌려줄 것.
pub struct Reply {
    query: String,
    limit: usize,
    hops: Option<Value>,
    token: Option<Value>,
    stop: Arc<AtomicBool>,
}

struct Text {
    seq: u64,
    cols: usize,
    history: usize,
}

fn text_of(p: &Pane) -> Text {
    let history = if p.alt_active() { 0 } else { p.history_len() };
    Text { seq: p.feed_seq(), cols: p.cols(), history }
}

impl Text {
    fn same(&self, p: &Pane) -> bool {
        let now = text_of(p);
        (self.seq, self.cols, self.history) == (now.seq, now.cols, now.history)
    }
}

/// 찾을 차례의 행들 `(첫 행, 끝 행)`. 위로 찾으면 큰 쪽이 먼저다.
fn order(p: &Pane, w: &Want) -> Option<(usize, usize)> {
    let total = (text_of(p).history + p.rows()) as i64;
    let (mut lo, mut hi) = (0, total - 1);
    if let Some((a, b)) = w.rows {
        lo = lo.max(i64::try_from(a).unwrap_or(i64::MAX));
        hi = hi.min(i64::try_from(b).unwrap_or(i64::MAX));
    }
    let cur = match (p.match_row().filter(|_| !w.fresh), w.rows) {
        (Some(m), _) => m as i64,
        (None, Some(_)) => if w.up { hi + 1 } else { lo - 1 },
        (None, None) => total - p.scroll() as i64 - 1,
    };
    if w.up {
        hi = hi.min(cur - 1);
    } else {
        lo = lo.max(cur + 1);
    }
    (lo <= hi).then_some((lo as usize, hi as usize))
}

/// 조각내 훑어 처음 맞는 행을 찾는다. 도중에 글이 바뀌면 새 좌표에서 다시 찾는다.
fn find(io: &PaneIo, m: &Matcher, w: &Want) -> Option<usize> {
    for round in 0..=RETRIES {
        let whole = round == RETRIES;
        let (text, (lo, hi)) = {
            let s = io.screen();
            (text_of(&s.pane), order(&s.pane, w)?)
        };
        let n = hi - lo + 1;
        let at = |i: usize| if w.up { hi - i } else { lo + i };
        let mut i = 0;
        'pass: loop {
            let s = io.screen();
            if !text.same(&s.pane) && !whole {
                break 'pass;
            }
            let end = Instant::now() + SLICE;
            let mut k = 0;
            while i < n && (whole || (k < CHUNK && Instant::now() < end)) {
                if s.pane.row_text(at(i)).is_some_and(|t| m.is_match(&t)) {
                    return Some(at(i));
                }
                (i, k) = (i + 1, k + 1);
            }
            if i >= n {
                return None;
            }
            drop(s);
            std::thread::yield_now();
        }
    }
    None
}

/// 한 패널에서 맞은 줄들. `room` 은 전체 상한의 남은 몫이다.
fn collect(io: &PaneIo, m: &Matcher, room: usize, stop: &AtomicBool) -> Option<Hits> {
    for round in 0..=RETRIES {
        let whole = round == RETRIES;
        let text = text_of(&io.screen().pane);
        let mut out = Hits::default();
        let mut i = 0;
        loop {
            if stop.load(Ordering::Acquire) {
                return None;
            }
            let s = io.screen();
            if !text.same(&s.pane) && !whole {
                break;
            }
            let total = text_of(&s.pane).history + s.pane.rows();
            let end = Instant::now() + SLICE;
            let mut k = 0;
            while i < total && (whole || (k < CHUNK && Instant::now() < end)) {
                let line = s.pane.row_text(i).unwrap_or_default();
                if m.is_match(&line) {
                    if out.rows.len() >= PER_PANE {
                        out.capped = true;
                        return Some(out);
                    }
                    out.rows.push((i, strip(&line).chars().take(PREVIEW).collect()));
                    if out.rows.len() >= room {
                        return Some(out);
                    }
                }
                (i, k) = (i + 1, k + 1);
            }
            if i >= total {
                return Some(out);
            }
            drop(s);
            std::thread::yield_now();
        }
    }
    None
}

/// 찾은 행을 맞은 자리로 세우고 가운데로 옮긴다.
///
/// 화면의 검색(`Pane::search`)이 그 행을 **첫 걸음에** 다시 찾게 출발점을 옆에 놓는다 — 훑기는 이미
/// 끝났으므로 여기서 다시 훑지 않는다.
fn place(p: &mut Pane, w: &Want, found: usize) {
    let total = text_of(p).history + p.rows();
    let rows = match w.rows {
        Some((a, _)) if w.up => Some((a, found)),
        Some((_, b)) => Some((found, b)),
        None => {
            let below = total.saturating_sub(found);
            p.set_scroll(if w.up { below.saturating_sub(2) } else { below });
            None
        }
    };
    let _ = p.search(&w.query, w.up, rows);
    p.set_dirty(true);
}

fn center(p: &mut Pane, found: usize) {
    let (history, half) = (text_of(p).history, p.rows() / 2);
    p.set_scroll(history.saturating_sub(found.saturating_sub(half)));
}

impl Core {
    // ── 패널 안 검색 ─────────────────────────────────────────────────────

    /// `search`. 끝나면(못 찾아도) 요청 클라에 전체를 보낸다.
    pub(super) fn search(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let query = msg.get("query").and_then(Value::as_str).unwrap_or_default();
        if !query.is_empty()
            && let Err(e) = Matcher::new(query)
        {
            self.hub.send_now(id, &ask::bad_regex(&e.to_string()));
            return self.full(id, None);
        }
        let Some((session, pane)) = self.session_of(id).zip(self.active_of(id)) else { return };
        let Some(io) = self.hub.panes.get(&pane).map(|p| p.io.clone()) else {
            return self.full(id, None);
        };
        let st = &mut self.hub.search;
        if !query.is_empty() {
            st.rows.insert(pane, ask::rows(msg));
        }
        let rows = st.rows.get(&pane).copied().flatten();
        st.seq += 1;
        let ticket = st.seq;
        st.latest.insert(pane, ticket);
        let up = msg.get("direction").is_none_or(|d| d == "up");
        let (want, n) = {
            let mut s = io.screen();
            let fresh = !query.is_empty();
            let query = if fresh { query } else { s.pane.search_query() }.to_owned();
            let want = Want { query, up, rows, fresh };
            if fresh {
                // 못 찾아도 검색어는 남아야 n/N 이 잇는다. 빈 범위라 훑지는 않는다.
                let scroll = s.pane.scroll();
                let _ = s.pane.search(&want.query, up, Some((usize::MAX, usize::MAX)));
                s.pane.set_scroll(scroll);
            }
            let n = order(&s.pane, &want).map_or(0, |(lo, hi)| hi - lo + 1);
            (want, n)
        };
        let Ok(m) = Matcher::new(&want.query) else { return self.full(id, None) };
        if want.query.is_empty() || n == 0 {
            return self.full(id, None);
        }
        let core = self.hub.core.clone();
        let run = move || {
            let found = find(&io, &m, &want);
            Done::Pane { client: id, session, pane, ticket, want, found }
        };
        if n <= INLINE {
            return self.on_search(run());
        }
        let made = std::thread::Builder::new()
            .name("search".into())
            .spawn(move || core.send(Event::Search(run())));
        if made.is_err() {
            self.full(id, None);
        }
    }

    pub(super) fn on_search(&mut self, done: Done) {
        match done {
            Done::Pane { client, session, pane, ticket, want, found } => {
                let current = self.hub.search.latest.get(&pane) == Some(&ticket)
                    && self.session_of(client) == Some(session)
                    && self.active_of(client) == Some(pane);
                if let Some(found) = found.filter(|_| current)
                    && let Some(p) = self.hub.panes.get(&pane)
                {
                    place(&mut p.io.screen().pane, &want, found);
                    self.fold_hit(client, pane, found);
                }
                self.full(client, None);
            }
            Done::All { client, session, found, reply } => {
                self.all_done(client, session, &found, reply);
            }
        }
    }

    // ── 전역 검색 ────────────────────────────────────────────────────────

    /// `search_all`. 로컬 탭 전부를 뒤져 목록을 요청 클라에게만 보낸다(팝업은 뺀다).
    pub(super) fn search_all(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let Some(session) = self.session_of(id) else { return };
        let token = msg.get("_req_token").filter(|t| !t.is_null()).cloned();
        if token.is_none() {
            self.hub.search.cancel(id);
        }
        let query = ask::query_text(msg);
        let bare = strip(&query).to_owned();
        let made = Matcher::new(&bare);
        if let Err(e) = &made
            && !bare.is_empty()
            && token.is_none()
        {
            return self.hub.send_now(id, &ask::bad_regex(&e.to_string()));
        }
        let limit = match int_or(msg.get("limit"), 0) {
            n if n > 0 => usize::try_from(n).unwrap_or(ALL_MAX).min(ALL_MAX),
            _ => ALL_MAX,
        };
        let stop = Arc::new(AtomicBool::new(false));
        let hops = msg.get("hops").cloned();
        let reply = Reply { query, limit, hops, token, stop: stop.clone() };
        let m = match made {
            Ok(m) if !bare.is_empty() => m,
            _ => return self.all_done(id, session, &[], reply),
        };
        let Some(sess) = self.tree.session(session) else { return };
        let ios: Vec<(PaneId, Arc<PaneIo>)> = sess
            .tabs()
            .iter()
            .flat_map(|t| t.window.panes())
            .filter_map(|p| Some((p, self.hub.panes.get(&p)?.io.clone())))
            .collect();
        if reply.token.is_none() {
            self.hub.search.all.insert(id, stop.clone());
        }
        let core = self.hub.core.clone();
        let run = move || {
            let mut found = Vec::new();
            let mut room = reply.limit;
            for (pane, io) in ios {
                let Some(hits) = collect(&io, &m, room, &stop) else { break };
                room = room.saturating_sub(hits.rows.len());
                found.push((pane, hits));
                if room == 0 {
                    break;
                }
            }
            if !stop.load(Ordering::Acquire) {
                core.send(Event::Search(Done::All { client: id, session, found, reply }));
            }
        };
        if std::thread::Builder::new().name("search-all".into()).spawn(run).is_err() {
            self.hub.core.log("search_all", "검색 스레드를 못 띄웠다");
        }
    }

    /// 지금 탭 배치로 합쳐 보낸다. 그 사이 닫힌 패널은 빠진다.
    fn all_done(&mut self, id: ClientId, session: SessionId, found: &[(PaneId, Hits)], r: Reply) {
        if r.stop.load(Ordering::Acquire) || self.session_of(id) != Some(session) {
            return;
        }
        let Some(sess) = self.tree.session(session) else { return };
        let mut items: Vec<Value> = Vec::new();
        let (mut panes, mut capped, mut truncated) = (0, 0, false);
        'tabs: for (win, tab) in sess.tabs().iter().enumerate() {
            for pane in tab.window.panes() {
                let Some((_, hits)) = found.iter().find(|(p, _)| *p == pane) else { continue };
                let room = r.limit - items.len();
                panes += 1;
                let title = self.hub.panes.get(&pane).map_or("", |p| &p.title);
                items.extend(hits.rows.iter().take(room).map(|(line, text)| {
                    json!({
                        "win": win, "wid": tab.wid(), "tab": tab.name, "pane": pane,
                        "title": title, "line": line, "text": text,
                    })
                }));
                if hits.rows.len() >= room {
                    truncated = true;
                    break 'tabs;
                }
                capped += usize::from(hits.capped);
            }
        }
        let out = json!({
            "items": items, "panes": panes, "truncated": truncated, "capped_panes": capped,
            "cap": r.limit, "per_pane": PER_PANE,
        });
        let Value::Object(mut out) = out else { return };
        let Some(ask) = plan(&self.remotes.fed, &mut out, r.hops.as_ref()) else {
            return self.all_send(id, out, r);
        };
        let links: Vec<(String, u64)> =
            self.remotes.fed.links().iter().map(|l| (l.host.clone(), l.serial)).collect();
        let mut hosts = Vec::new();
        for (host, serial) in links {
            let (token, msg) = self.hub.search.waiters.ask(serial, &r.query, ask);
            let sent = self.remotes.send_up(&host, &msg);
            if !sent {
                self.hub.search.waiters.cancel(&token);
            }
            hosts.push(if sent {
                (host, Some(token), Answer::TimedOut)
            } else {
                (host, None, Answer::Down)
            });
        }
        let until = self.hub.core.now() + TIMEOUT.as_secs_f64();
        self.hub.search.asked.push(Asked { client: id, session, out, reply: r, hosts, until });
        self.search_timers(until - TIMEOUT.as_secs_f64());
    }

    /// 상류의 회신. 물은 연결에서 온 것만 받는다.
    pub(super) fn on_search_reply(&mut self, serial: u64, v: Value) {
        let st = &mut self.hub.search;
        let Some(token) = st.waiters.accept(serial, &v) else { return };
        let mut rows = st.asked.iter_mut().flat_map(|a| &mut a.hosts);
        if let Some(h) = rows.find(|h| h.1.as_ref() == Some(&token)) {
            (h.1, h.2) = (None, Answer::Got(v));
        }
        self.search_timers(self.hub.core.now());
    }

    /// 상류의 답이 다 왔거나 시한이 지난 전역 검색을 합쳐 보낸다.
    pub(super) fn search_timers(&mut self, now: f64) {
        let done = |a: &Asked| {
            a.until <= now || a.reply.stop.load(Ordering::Acquire) || a.hosts.iter().all(|h| h.1.is_none())
        };
        let (ready, rest): (Vec<_>, Vec<_>) =
            std::mem::take(&mut self.hub.search.asked).into_iter().partition(done);
        self.hub.search.asked = rest;
        for mut a in ready {
            a.hosts.iter().filter_map(|h| h.1.as_ref()).for_each(|t| self.hub.search.waiters.cancel(t));
            if a.reply.stop.load(Ordering::Acquire) || self.session_of(a.client) != Some(a.session) {
                continue;
            }
            let answers: Vec<(String, Answer)> = a.hosts.into_iter().map(|h| (h.0, h.2)).collect();
            let tabs = self.local_tabs(a.session);
            merge(&self.remotes.fed, tabs, &mut a.out, &answers);
            self.all_send(a.client, a.out, a.reply);
        }
    }

    fn all_send(&mut self, id: ClientId, mut out: Map<String, Value>, r: Reply) {
        if r.token.is_none() {
            self.hub.search.all.remove(&id);
        }
        out.insert("t".into(), "search_results".into());
        out.insert("query".into(), r.query.into());
        if let Some(t) = r.token {
            out.insert("_req_token".into(), t);
        }
        self.hub.send_now(id, &Value::Object(out));
    }

    /// `search_goto` — 결과 한 줄이 가리키는 탭·패널·행으로 간다.
    pub(super) fn search_goto(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let Some(s) = self.session_of(id) else { return };
        let Some(sess) = self.tree.session_mut(s) else { return };
        let by_wid = msg.get("wid").and_then(Value::as_i64).and_then(|w| sess.index_of_wid(w));
        let win = usize::try_from(int_or(msg.get("win"), -1)).ok().filter(|w| *w < sess.tabs().len());
        let Some(at) = by_wid.or(win) else { return };
        let pane = int_or(msg.get("pane"), -1);
        if !sess.tabs()[at].window.contains(pane) {
            return;
        }
        sess.select(at as i64);
        if let Some(w) = sess.active_window_mut() {
            w.set_active(pane);
        }
        let query = ask::query_text(msg);
        let line = int_or(msg.get("line"), 0);
        self.hub.search.rows.insert(pane, None);
        self.hub.search.latest.remove(&pane);
        let Some(p) = self.hub.panes.get(&pane) else { return };
        let found = {
            let mut s = p.io.screen();
            let p = &mut s.pane;
            let total = (text_of(p).history + p.rows()) as i64;
            let hit = Matcher::new(&query).ok().filter(|_| !query.is_empty()).and_then(|m| {
                nearest(line, total, |y| p.row_text(y).is_some_and(|t| m.is_match(&t)))
            });
            match hit {
                Some(f) => {
                    place(p, &Want { query, up: true, rows: None, fresh: true }, f);
                    f
                }
                // 그 줄이 밀려 나갔다. 안 뛰는 것보다 그 근처가 낫다. 의도한 차이: 정본은 그 줄을
                // 맞은 줄처럼 뒤집어 그린다.
                None => {
                    let f = line.clamp(0, total - 1) as usize;
                    p.clear_match();
                    center(p, f);
                    f
                }
            }
        };
        self.fold_hit(id, pane, found);
    }

    // ── 접기 ─────────────────────────────────────────────────────────────

    pub(super) fn fold(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let Some(pane) = msg.get("pane").and_then(Value::as_i64) else { return };
        let Some(sess) = self.session_of(id).and_then(|s| self.tree.session(s)) else { return };
        let ours = sess.tabs().iter().any(|t| t.window.contains(pane))
            || sess.popup.as_ref().is_some_and(|p| p.pane == pane);
        let Some(slot) = self.hub.panes.get(&pane).filter(|_| ours) else { return };
        let (total, height, scroll) = {
            let s = slot.io.screen();
            (s.pane.history_len() + s.pane.rows(), s.pane.rows(), s.pane.scroll())
        };
        let old = self.hub.search.folds.get(&(id, pane)).cloned().unwrap_or_default();
        let ranges = match ask::fold_op(msg) {
            Some(ask::Fold::Clear) => Vec::new(),
            Some(ask::Fold::Set { start, folded }) => {
                let blocks = self.pane_blocks(pane).unwrap_or_default();
                let now = fold::block_ranges(&blocks, total);
                let Some(&block) = now.iter().find(|r| r.0 == start) else { return };
                let mut r: Vec<Span> = old.ranges.iter().filter(|r| r.0 != start).copied().collect();
                r.extend(folded.then_some(block));
                r
            }
            None => return,
        };
        if ranges.is_empty() {
            self.hub.search.folds.remove(&(id, pane));
        } else {
            let was = if old.ranges.is_empty() { scroll } else { old.scroll };
            let maps = (fold::fold_map(total, &old.ranges), fold::fold_map(total, &ranges));
            let scroll = fold::anchor_scroll(&maps.0, &maps.1, height, was);
            self.hub.search.folds.insert((id, pane), Fold { ranges, scroll });
        }
        self.full(id, None);
    }

    /// 접힌 패널의 스크롤은 그 클라의 표시 행만 옮긴다. 접힌 패널이었으면 true.
    pub(super) fn fold_scroll(&mut self, id: ClientId, pane: PaneId, msg: &Map<String, Value>) -> bool {
        let Some((ranges, total, height, alt)) = self.live_folds(id, pane) else { return false };
        if alt {
            return true;
        }
        if ranges.is_empty() {
            return false;
        }
        let Some(f) = self.hub.search.folds.get_mut(&(id, pane)) else { return false };
        let most = fold::fold_map(total, &ranges).len().saturating_sub(height) as i64;
        let on = |k: &str| msg.get(k).is_some_and(truthy);
        let to = if on("bottom") {
            0
        } else if on("top") {
            most
        } else {
            let Some(d) = msg.get("delta").map_or(Some(0), int) else { return true };
            (f.scroll as i64).min(most).saturating_add(d)
        };
        f.scroll = to.clamp(0, most) as usize;
        if let Some(p) = self.hub.panes.get(&pane) {
            p.io.screen().pane.set_dirty(true);
        }
        true
    }

    /// 지금 블록과 맞는 접힘만 남기고 `(접힘, 전체 행, 높이, 대체 화면)` 을 준다. 접힌 적이 없으면
    /// `None`. 대체 화면에서는 접힘을 그대로 둔다.
    fn live_folds(&mut self, id: ClientId, pane: PaneId) -> Option<(Vec<Span>, usize, usize, bool)> {
        let old = self.hub.search.folds.get(&(id, pane))?.ranges.clone();
        let (total, height, alt) = {
            let s = self.hub.panes.get(&pane)?.io.screen();
            (s.pane.history_len() + s.pane.rows(), s.pane.rows(), s.pane.alt_active())
        };
        if alt {
            return Some((old, total, height, true));
        }
        let blocks = self.pane_blocks(pane).unwrap_or_default();
        let ranges = fold::invalidate(&old, &blocks, total);
        if ranges.is_empty() {
            self.hub.search.folds.remove(&(id, pane));
        } else if let Some(f) = self.hub.search.folds.get_mut(&(id, pane)) {
            f.ranges.clone_from(&ranges);
        }
        Some((ranges, total, height, false))
    }

    /// 맞은 줄이 접혀 있으면 펴고, 남은 접힘 안에서 가운데에 놓는다.
    fn fold_hit(&mut self, id: ClientId, pane: PaneId, found: usize) {
        let Some((total, height, alt)) = self.hub.panes.get(&pane).map(|p| {
            let s = p.io.screen();
            (s.pane.history_len() + s.pane.rows(), s.pane.rows(), s.pane.alt_active())
        }) else {
            return;
        };
        let Some(f) = self.hub.search.folds.get_mut(&(id, pane)).filter(|_| !alt) else { return };
        f.ranges.retain(|(start, last)| !(*start..=*last).contains(&found));
        if f.ranges.is_empty() {
            self.hub.search.folds.remove(&(id, pane));
            return;
        }
        let map = fold::fold_map(total, &f.ranges);
        if let Some(i) = fold::display_index(&map, found) {
            f.scroll = map.len().saturating_sub(height).saturating_sub(i.saturating_sub(height / 2));
        }
    }

    /// 접은 클라에 보낼 화면(길이 머리 포함). 접힌 것이 없으면 `None` — 평소 프레임을 보낸다.
    pub(super) fn folded_frame(
        &mut self,
        id: ClientId,
        pane: PaneId,
        with_cursor: bool,
        switch: Option<&str>,
    ) -> Option<Arc<[u8]>> {
        let (ranges, total, height, alt) = self.live_folds(id, pane)?;
        if alt || ranges.is_empty() {
            return None;
        }
        let blocks = self.pane_blocks(pane).unwrap_or_default();
        let map = fold::fold_map(total, &ranges);
        let f = self.hub.search.folds.get_mut(&(id, pane))?;
        let (first, view) = fold::viewport(&map, height, f.scroll);
        f.scroll = map.len().saturating_sub(height) - first;
        let scroll = f.scroll;
        let starts: Vec<usize> = ranges.iter().map(|r| r.0).collect();
        let s = self.hub.panes.get(&pane)?.io.screen();
        let p = &s.pane;
        let mut out = format!("{{\"t\":\"screen\",\"pane\":{pane},\"rows\":[");
        let mut wrap = Vec::new();
        for (y, &(row, last)) in view.iter().enumerate() {
            if y > 0 {
                out.push(',');
            }
            if starts.contains(&row) {
                let cmd = blocks
                    .iter()
                    .rev()
                    .find(|b| b["start"].as_u64() == Some(row as u64))
                    .and_then(|b| b["cmd"].as_str())
                    .unwrap_or_default();
                let text = fold::summary_text(cmd, last - row, p.cols());
                let _ = write!(out, "{}", json!([[text, {"f": "#808080"}]]));
                continue;
            }
            match p.serialize_abs_row(row) {
                Some(r) => out.push_str(r.json()),
                None => out.push_str("[]"),
            }
            if p.row_wrapped(row)
                && view.get(y + 1) == Some(&(row + 1, row + 1))
                && !starts.contains(&(row + 1))
            {
                wrap.push(y);
            }
        }
        let cur = p.screen().cursor();
        let cursor = (with_cursor && !cur.hidden && scroll == 0)
            .then(|| p.history_len() + cur.y)
            .filter(|_| view.last().is_some_and(|l| l.0 + 1 == total) && !starts.contains(&(total - 1)))
            .and_then(|raw| Some((raw, fold::display_index(view, raw)?)))
            .filter(|(raw, y)| view[*y] == (*raw, *raw) && !starts.contains(raw))
            .map(|(_, y)| [cur.x, y]);
        let mut sorted = starts.clone();
        sorted.sort_unstable();
        let _ = write!(
            out,
            "],\"cursor\":{},\"wrap\":{},\"top\":{},\"alt\":false,\"view\":{}",
            json!(cursor), json!(wrap), view.first().map_or(0, |r| r.0),
            json!({"map": view, "folded": sorted}),
        );
        if scroll != 0 {
            let _ = write!(out, ",\"scr\":{scroll}");
        }
        if let Some(sw) = switch {
            let _ = write!(out, ",\"switch\":{sw}");
        }
        out.push('}');
        Some(framed(&out))
    }
}

/// `line` 에 가장 가까운 맞는 행. 거리가 같으면 위쪽이다.
fn nearest(line: i64, total: i64, hit: impl Fn(usize) -> bool) -> Option<usize> {
    let line = line.clamp(-1, total);
    let on = |y: i64| (0..total).contains(&y) && hit(y as usize);
    // 밖을 가리키면 가까운 끝에서 시작한다.
    let skip = if line < 0 { line.saturating_neg() } else { line.saturating_sub(total - 1).max(0) };
    let mut d = skip;
    while line.saturating_sub(d) >= 0 || line.saturating_add(d) < total {
        for y in [line.saturating_sub(d), line.saturating_add(d)] {
            if on(y) {
                return Some(y as usize);
            }
        }
        d += 1;
    }
    None
}

impl Hub {
    /// 바닥을 보일 때 접힌 보기도 함께 내린다.
    pub(super) fn reset_fold_view(&mut self, pane: PaneId) {
        if self.search.reset_scroll(pane)
            && let Some(p) = self.panes.get(&pane)
        {
            p.io.screen().pane.set_dirty(true);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use vt::pane::PaneOptions;

    fn pane(lines: usize) -> Arc<PaneIo> {
        let io = PaneIo::inert(1, 20, 5, PaneOptions::default());
        {
            let mut s = io.screen();
            for i in 0..lines {
                s.pane.feed(format!("row{i} {}\r\n", if i % 100 == 7 { "HIT" } else { "." }).as_bytes());
            }
        }
        io
    }

    fn want(q: &str, up: bool, rows: Rows, fresh: bool) -> Want {
        Want { query: q.into(), up, rows, fresh }
    }

    /// 조각내 찾고 세운 결과가 화면의 검색을 통째로 돌린 것과 같다 — 위·아래, 새 검색·잇기, 범위.
    #[test]
    fn a_sliced_search_lands_where_the_whole_search_does() {
        for rows in [None, Some((150, 420))] {
            for up in [true, false] {
                let (a, b) = (pane(900), pane(900));
                if !up {
                    a.screen().pane.scroll_to_top();
                    b.screen().pane.scroll_to_top();
                }
                let m = Matcher::new("hit").unwrap();
                for step in 0..4 {
                    let fresh = step == 0;
                    let w = want("hit", up, rows, fresh);
                    let found = find(&a, &m, &w);
                    if let Some(f) = found {
                        place(&mut a.screen().pane, &w, f);
                    }
                    let q = if fresh { "hit" } else { "" };
                    let hit = b.screen().pane.search(q, up, rows).unwrap();
                    let (x, y) = (a.screen(), b.screen());
                    assert_eq!(found.is_some(), hit, "{rows:?} up={up} {step}");
                    assert_eq!(
                        (x.pane.match_row(), x.pane.scroll()),
                        (y.pane.match_row(), y.pane.scroll()),
                        "{rows:?} up={up} {step}"
                    );
                }
            }
        }
    }

    #[test]
    fn collecting_stops_at_the_pane_cap_and_at_the_room_left() {
        let io = pane(3000);
        let (m, go) = (Matcher::new("re:row\\d+").unwrap(), AtomicBool::new(false));
        let h = collect(&io, &m, ALL_MAX, &go).unwrap();
        assert_eq!((h.rows.len(), h.capped), (PER_PANE, true));
        assert_eq!(h.rows[3], (3, "row3 .".into()));
        let h = collect(&io, &m, 5, &go).unwrap();
        assert_eq!((h.rows.len(), h.capped), (5, false));
        go.store(true, Ordering::Release);
        assert!(collect(&io, &m, 5, &go).is_none());
    }

    #[test]
    fn a_moved_result_line_goes_to_the_nearest_match() {
        let hit = |y: usize| y == 4 || y == 8;
        assert_eq!(nearest(4, 10, hit), Some(4));
        assert_eq!(nearest(6, 10, hit), Some(4), "거리가 같으면 위쪽");
        assert_eq!(nearest(500, 10, hit), Some(8));
        assert_eq!(nearest(-5, 10, hit), Some(4));
        assert_eq!(nearest(i64::MAX, 10, |_| false), None);
        assert_eq!(nearest(i64::MIN, 10, |_| false), None);
    }
}

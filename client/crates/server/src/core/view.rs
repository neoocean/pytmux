//! 화면을 보내는 일: 전체 재동기, 상태줄, flush 한 번. 정본 `_send_full_inner`·`_layout_msg`·
//! `_status_msg`·`_flush_ticks`.

use serde_json::{Map, Value, json};
use vt::pane::Alert;

use super::feat;
use super::state::Core;
use crate::cmd::ClientId;
use crate::diag::perf::Phase;
use crate::features::overlays::PaneRect;
use crate::ipc::wire::encode_frame;
use crate::pipeline::frames::{Shared, Shot, framed};
use crate::tree::{PaneId, SessionId};

/// 탭 미리보기의 최소 간격(초).
const PREVIEW_PERIOD: f64 = 0.25;
/// 오버레이를 다시 그리는 주기(초). 시계가 초를 보인다.
const CELLS_PERIOD: f64 = 1.0;
/// Claude 안의 누르는 자리를 다시 찾는 최소 간격(초).
const ZONES_PERIOD: f64 = 0.1;
/// `kbd` 칸에 싣는 kitty 플래그. 나머지는 `kbd_ext` 로 간다(옛 클라가 모르는 비트).
const KBD_LEGACY: u32 = 0b00101;

pub(super) fn push(out: &mut Vec<u8>, msg: &Value) {
    if let Ok(f) = encode_frame(msg) {
        out.extend_from_slice(&f);
    }
}

impl Core {
    // ── 전체 재동기 ──────────────────────────────────────────────────────

    pub(super) fn broadcast(&mut self, s: SessionId) {
        self.full_all(s);
        self.sync_focus();
    }

    pub(super) fn full_all(&mut self, s: SessionId) {
        for c in self.watchers(s) {
            self.full(c, None);
        }
    }

    /// 배치를 셈해 PTY 크기를 맞추고 `layout` 메시지를 짓는다.
    fn layout(&mut self, s: SessionId) -> Option<Value> {
        let size = self.size_of(s);
        let g = self.tree.layout(s, size.0, size.1, self.options.single_border)?;
        if let Some(x) = self.tree.session_mut(s) {
            x.applied_size = Some(size);
        }
        for (pane, w, h) in g.resizes() {
            self.hub.resize(pane, w, h);
        }
        let rects = g.panes.iter().map(|p| PaneRect {
            id: p.pane,
            x: p.rect.x.into(),
            y: p.rect.y.into(),
            w: p.rect.w.into(),
            h: p.rect.h.into(),
        });
        self.rects.insert(s, rects.collect());
        self.apply_cell_px(s);
        let popup = g.popup.as_ref().map(|p| p.pane);
        let cap = cfg!(windows) && !self.options.win_mouse_motion;
        Some(g.to_msg(&mut |pane, m| {
            let Some(p) = self.hub.panes.get(&pane) else { return };
            if popup != Some(pane) {
                m.insert("title".into(), p.title.clone().into());
            }
            let s = p.io.screen();
            // ConPTY 는 주입한 움직임 보고를 프롬프트에 글자로 흘린다 — 드래그까지만 광고한다.
            let mouse = if cap { s.pane.mouse_track().min(2) } else { s.pane.mouse_track() };
            m.insert("mouse".into(), mouse.into());
            m.insert("mouse_sgr".into(), s.pane.mouse_sgr().into());
            let kbd = s.pane.kbd_flags();
            let parts = [
                ("kbd", kbd & KBD_LEGACY),
                ("kbd_ext", kbd & !KBD_LEGACY),
                ("mok", s.pane.mod_other_keys()),
            ];
            for (k, v) in parts {
                if v != 0 {
                    m.insert(k.into(), v.into());
                }
            }
            if self.hub.keys.get(&pane).is_some_and(|k| self.hub.exact.armed(k)) {
                m.insert("exact".into(), true.into());
            }
            let Some(edit) = self.hub.claude.panes.get(&pane).map(|c| &c.edit) else { return };
            if !edit.cells().is_empty() {
                m.insert("psel".into(), json!(edit.cells()));
            }
            if edit.undo_ready() {
                m.insert("pundo".into(), true.into());
            }
        }))
    }

    /// 그 클라에 처음부터 다시 보낸다. `switch` 는 탭 전환 때 상태줄에 싣는 `switch_redraw` 다.
    pub(super) fn full(&mut self, id: ClientId, switch: Option<Value>) {
        let Some(s) = self.session_of(id) else { return };
        if self.remotes.viewing(id) {
            // 화면은 상류가 보낸다.
            let msg = self.status(s, true, id);
            return self.hub.send_now(id, &msg);
        }
        let Some(lay) = self.layout(s) else { return };
        let Some(sess) = self.tree.session(s) else { return };
        let Some(win) = sess.active_window() else { return };
        let active = win.active_pane();
        let mut panes = win.panes();
        panes.sort_by_key(|p| *p != active);
        let popup = sess.popup.as_ref().map(|p| p.pane);
        let mut out = Vec::new();
        push(&mut out, &lay);
        let Some(at) = self.hub.conns.iter().position(|c| c.id == id) else { return };
        self.hub.conns[at].base.clear();
        // 새 배치를 받은 클라는 그림 자리를 잊는다. 다음 flush 가 다시 보낸다.
        self.hub.conns[at].img.place.clear();
        for &p in panes.iter().chain(&popup) {
            if let Some(f) = self.folded_frame(id, p, p == active || popup == Some(p), None) {
                out.extend_from_slice(&f);
                continue;
            }
            let Some(slot) = self.hub.panes.get(&p) else { continue };
            // 볼 것이 있다는 표식은 두고 간다. 다음 flush 가 다른 클라에 보내고, 이 클라에는
            // 바뀐 것이 없으면 아무것도 안 나간다.
            let shot = {
                let mut s = slot.io.screen();
                let f = s.pane.render(p == active || popup == Some(p));
                Shot::new(p, f, s.pane.scroll(), s.pane.alt_active())
            };
            out.extend_from_slice(&shot.full());
            self.hub.conns[at].base.entry(p).or_default().set(&shot);
        }
        let mut status = self.status(s, true, id);
        if let Some(note) = switch {
            status["switch_redraw"] = note;
        }
        push(&mut out, &status);
        let (blocks, cwd) = (self.hub.conns[at].has("blocks"), self.hub.conns[at].has("cwd"));
        let tails = self.hub.conns[at].has("claude");
        // 꼬리는 정본(`_send_full_inner`)처럼 **종류마다** 묶는다: blocks 전 패널 → cwd → claude.
        // 패널마다 엮으면 패널이 둘 이상일 때 클라가 받는 프레임 순서가 정본과 갈린다.
        for &p in panes.iter().filter(|_| blocks) {
            if let Some(b) = self.pane_blocks(p) {
                push(&mut out, &json!({"t": "blocks", "pane": p, "blocks": b}));
            }
        }
        for &p in panes.iter().filter(|_| cwd) {
            let Some(slot) = self.hub.panes.get_mut(&p) else { continue };
            let d = slot.io.screen().blocks.cwd().map(str::to_owned);
            if let Some(d) = d {
                push(&mut out, &json!({"t": "cwd", "pane": p, "cwd": d}));
                slot.cwd_sent = Some(d);
            }
        }
        for &p in panes.iter().filter(|_| tails) {
            let tail = self.hub.claude.panes.get(&p).and_then(|c| c.tail.as_ref());
            if let Some(tail) = tail {
                push(&mut out, &json!({"t": "claude", "pane": p, "tail": tail}));
            }
        }
        self.hub.send_bytes(id, out.into());
        let now = self.hub.core.now();
        self.cadence.poke(now);
        // 새로 보이는 패널은 블록이 아직 없을 수 있다.
        self.hub.claude.poke(now);
    }

    // ── 상태줄 ───────────────────────────────────────────────────────────

    pub(super) fn status_all(&mut self, s: SessionId, full: bool) {
        for c in self.watchers(s) {
            let msg = self.status(s, full, c);
            self.hub.send_now(c, &msg);
        }
    }

    /// 로컬 탭만의 `status`. `full` 이면 잘 안 바뀌는 칸까지 싣는다. 보낼 때는 원격을 잇는
    /// `Core::status`(`remote.rs`)를 부른다.
    ///
    /// Claude 칸은 [`Self::claude_status`], 기능 칸은 [`Self::feature_status`] 가 보탠다.
    pub(super) fn local_status(&self, s: SessionId, full: bool, client: ClientId) -> Value {
        let Some(sess) = self.tree.session(s) else { return json!({"t": "status"}) };
        let o = &self.options;
        let tab = sess.active_tab();
        let win = tab.map(|t| &t.window);
        let windows: Vec<Value> = sess
            .tabs()
            .iter()
            .enumerate()
            .map(|(i, t)| {
                let mut w = json!({
                    "index": i, "name": t.name, "wid": t.wid(), "active": i == sess.active_index(),
                    "bell": t.has_bell, "activity": t.has_activity, "claude_done": t.has_claude_done,
                    "pinned": t.pinned(), "claude": self.tab_claude(t),
                });
                if let Some(kind) = t.window.content_kind() {
                    w["kind"] = "content".into();
                    w["content"] = kind.into();
                }
                if t.window.pane_count() > 1 {
                    let rows: Vec<Value> =
                        t.window.panes().into_iter().map(|p| self.hub.overview(p)).collect();
                    w["panes"] = rows.into();
                }
                w
            })
            .collect();
        let active = win.map(|w| w.active_pane());
        let title = active.and_then(|p| self.hub.panes.get(&p)).map_or("", |p| &p.title);
        let mut m = json!({
            "t": "status", "session": sess.name(), "boot_id": self.hub.boot_id,
            "windows": windows, "active_pane": active,
            "zoomed": win.is_some_and(|w| w.zoomed), "sync": win.is_some_and(|w| w.sync),
            "pane_title": title,
            "single_border": o.single_border, "win_mouse_motion": o.win_mouse_motion,
            "coalesce_repaints": o.coalesce_repaints, "nest_auto_attach": o.nest_auto_attach,
            "vt_parser": o.vt_parser, "window_size": o.window_size.as_str(),
            "exit_empty": o.exit_empty, "exit_bang": o.exit_bang,
            "prompt_history_bar": o.prompt_history_bar,
            "claude_restore": o.claude_restore, "history_limit": o.history_limit,
            "auto_rename": win.is_none_or(|w| w.auto_rename),
            "border_status": win.is_some_and(|w| w.border_status),
            "monitor_activity": tab.is_some_and(|t| t.monitor_activity),
            "monitor_bell": tab.is_none_or(|t| t.monitor_bell),
            "disabled_plugins": [],
        });
        merge(&mut m, self.claude_status(s, full, client));
        if full {
            merge(&mut m, json!({
                "plugins": [], "shell_integration": o.shell_integration, "ime_show": o.ime_show,
                "ime_autoswitch": o.ime_autoswitch, "ime_autoswitch_mode": o.ime_autoswitch_mode,
            }));
        }
        self.feature_status(&mut m, full, client);
        m
    }

    // ── flush ────────────────────────────────────────────────────────────

    /// 볼 것이 생긴 패널을 그려 보낸다.
    pub(super) fn flush(&mut self, now: f64) {
        let before = self.hub.sent;
        let mut busy = false;
        for s in self.session_ids() {
            let clients = self.watchers(s);
            if !clients.is_empty() {
                busy |= self.flush_session(s, &clients, now);
            }
        }
        for c in self.clients.iter().map(|c| c.id).collect::<Vec<_>>() {
            busy |= self.cells(c, now);
            if self.clients.iter().any(|x| x.id == c && x.preview_wid.is_some()) {
                busy = true;
                self.preview(c, None);
            }
        }
        let sent = self.hub.sent != before;
        self.cadence.flushed(now, sent, busy);
        if sent || busy {
            self.wake_clock(now);
        }
    }

    /// 한 세션. 미룬 패널이 있으면 true.
    fn flush_session(&mut self, s: SessionId, clients: &[ClientId], now: f64) -> bool {
        let Some(sess) = self.tree.session(s) else { return false };
        let Some(win) = sess.active_window() else { return false };
        let active = win.active_pane();
        let shown = win.panes();
        let popup = sess.popup.as_ref().map(|p| p.pane);
        // 클립보드와 알림은 어느 탭에서 나왔든 걷는다.
        let all: Vec<(Option<usize>, PaneId)> = sess
            .tabs()
            .iter()
            .enumerate()
            .flat_map(|(i, t)| t.window.panes().into_iter().map(move |p| (Some(i), p)))
            .chain(popup.map(|p| (None, p)))
            .collect();
        let mut out: Vec<(ClientId, Vec<u8>)> = clients.iter().map(|c| (*c, Vec::new())).collect();
        // 원격을 보는 클라에는 로컬 화면을 안 보낸다. 뒤로 몰고 앞쪽만 넘긴다.
        out.sort_by_key(|(c, _)| self.remotes.viewing(*c));
        let here = out.partition_point(|(c, _)| !self.remotes.viewing(*c));
        let mut busy = false;
        for &p in shown.iter().chain(&popup) {
            let floating = popup == Some(p);
            busy |= self.flush_pane(p, p == active || floating, !floating, &mut out[..here], now);
        }
        // 그림은 글이 안 바뀌어도 움직인다. 같은 묶음의 화면 프레임 뒤에 싣는다.
        self.img_frames(&shown.iter().chain(&popup).copied().collect::<Vec<_>>(), &mut out[..here]);
        let mut rung: Vec<usize> = Vec::new();
        let mut stirred: Vec<usize> = Vec::new();
        for (tab, p) in all {
            let Some(slot) = self.hub.panes.get_mut(&p) else { continue };
            // 출력이 없었으면 걷을 것도 없다.
            if !std::mem::take(&mut slot.activity) {
                continue;
            }
            let (clip, alerts, bell, anim) = {
                let mut s = slot.io.screen();
                let anim = s.pane.take_gfx_anim_wake();
                (s.pane.take_clipboard(), s.pane.take_alerts(), s.pane.take_bell(), anim)
            };
            if anim {
                self.hub.anim.wake(p, now);
            }
            if let Some(i) = tab {
                stirred.push(i);
                if bell {
                    rung.push(i);
                }
            }
            if let Some(data) = clip {
                let msg = json!({"t": "clipboard", "pane": p, "data": data});
                out.iter_mut().for_each(|(_, b)| push(b, &msg));
            }
            for a in alerts {
                self.alert(s, tab, p, a, &mut out);
            }
        }
        if self.mark_tabs(s, &stirred, &rung) {
            for (c, b) in &mut out {
                push(b, &self.status(s, false, *c));
            }
        }
        for (c, b) in out {
            if !b.is_empty() {
                self.hub.send_bytes(c, b.into());
            }
        }
        busy
    }

    /// 패널 하나를 그려 클라마다 프레임을 붙인다. 미뤘으면 true.
    fn flush_pane(
        &mut self,
        id: PaneId,
        cursor: bool,
        in_tab: bool,
        out: &mut [(ClientId, Vec<u8>)],
        now: f64,
    ) -> bool {
        let Some(slot) = self.hub.panes.get_mut(&id) else { return false };
        let input_at = slot.io.input_at();
        let (shot, blocks, cwd) = {
            let mut s = slot.io.screen();
            if !s.pane.is_dirty() {
                return false;
            }
            // 프레임 도중(DEC 2026)이거나 쏟아지는 중이면 다음 틱에 다시 본다.
            if s.pane.sync_holding(s.pane.now()) || s.flood.defer(now, input_at) {
                return true;
            }
            s.flood.framed(now);
            let f = self.hub.core.perf().time(Phase::Render, || s.pane.render(cursor));
            s.pane.set_dirty(false);
            let shot = Shot::new(id, f, s.pane.scroll(), s.pane.alt_active());
            let blocks = if s.blocks.take_dirty() { s.blocks.wire() } else { None };
            (shot, blocks, s.blocks.cwd().map(str::to_owned))
        };
        let proof = slot.switch.filter(|w| w.armed.is_some_and(|at| slot.io.rx_bytes() > at));
        if proof.is_some() {
            slot.switch = None;
        }
        let cwd = (in_tab && cwd != slot.cwd_sent).then(|| {
            slot.cwd_sent = cwd.clone();
            json!({"t": "cwd", "pane": id, "cwd": cwd})
        });
        // Claude 의 턴이 있으면 그쪽이 바뀔 때 따로 보낸다.
        let turns = self.hub.claude.panes.get(&id).is_some_and(|c| c.blocks.is_some());
        let blocks = blocks.filter(|_| in_tab && !turns).map(|b| json!({"t": "blocks", "pane": id, "blocks": b}));
        let mut shared = Shared::default();
        for (c, buf) in out {
            let tag = proof.filter(|w| w.client == *c).map(|w| w.id.to_string());
            let folded = self.folded_frame(*c, id, cursor, tag.as_deref());
            let Some(conn) = self.hub.conns.iter_mut().find(|x| x.id == *c) else { continue };
            if let Some(f) = folded {
                buf.extend_from_slice(&f);
                // 펴면 처음부터 다시 보낸다.
                conn.base.remove(&id);
            } else {
                let base = conn.base.entry(id).or_default();
                let next = || base.next(&shot, tag.as_deref(), &mut shared);
                if let Some(f) = self.hub.core.perf().time(Phase::Serialize, next) {
                    buf.extend_from_slice(&f);
                }
            }
            if let Some(b) = blocks.as_ref().filter(|_| conn.has("blocks")) {
                push(buf, b);
            }
            if let Some(m) = cwd.as_ref().filter(|_| conn.has("cwd")) {
                push(buf, m);
            }
        }
        false
    }

    /// 알림 하나를 `alert` 를 광고한 클라에 싣는다.
    fn alert(
        &self,
        s: SessionId,
        tab: Option<usize>,
        pane: PaneId,
        a: Alert,
        out: &mut [(ClientId, Vec<u8>)],
    ) {
        let Some(sess) = self.tree.session(s) else { return };
        let t = tab.and_then(|i| sess.tabs().get(i));
        let (kind, title, body) = match a {
            // 뒷탭의 벨은 상태줄의 표식이 나른다.
            Alert::Bell => {
                if t.is_some_and(|t| tab != Some(sess.active_index()) || !t.monitor_bell) {
                    return;
                }
                ("bell", String::new(), String::new())
            }
            Alert::Osc { title, body } => ("osc", title, body),
        };
        let msg = json!({
            "t": "alert", "pane": pane, "kind": kind, "wid": t.map(|t| t.wid()),
            "tab": t.map_or("", |t| &t.name), "title": title, "body": body,
        });
        for (c, b) in out {
            if self.hub.conns.iter().any(|x| x.id == *c && x.has(crate::diag::alert::CAP)) {
                push(b, &msg);
            }
        }
    }

    /// 뒷탭의 활동과 벨 표식을 켠다. 바뀌었으면 true.
    fn mark_tabs(&mut self, s: SessionId, stirred: &[usize], rung: &[usize]) -> bool {
        let Some(sess) = self.tree.session_mut(s) else { return false };
        let active = sess.active_index();
        let mut changed = false;
        for (i, t) in sess.tabs_mut().iter_mut().enumerate().filter(|(i, _)| *i != active) {
            if rung.contains(&i) && t.monitor_bell && !t.has_bell {
                (t.has_bell, changed) = (true, true);
            }
            if stirred.contains(&i) && t.monitor_activity && !t.has_activity {
                (t.has_activity, changed) = (true, true);
            }
        }
        changed
    }

    // ── 오버레이 ─────────────────────────────────────────────────────────

    /// 시계·달력·입력기 배지와 Claude 안의 누르는 자리(`plugin_cells`). 다시 볼 것이 남았으면 true.
    fn cells(&mut self, id: ClientId, now: f64) -> bool {
        let Some(s) = self.session_of(id) else { return false };
        let Some(at) = self.clients.iter().position(|c| c.id == id) else { return false };
        let forced = std::mem::take(&mut self.clients[at].cells_dirty);
        let c = &self.clients[at];
        let (none, no_facts) = Default::default();
        let (shown, facts) =
            if self.remotes.viewing(id) { (&none, &no_facts) } else { (&c.overlays, &c.facts) };
        let on = !shown.is_empty();
        let live = on || !facts.is_empty();
        let ime = self.ime_run(s, facts);
        let active = self.active_of(id);
        let rects = self.rects.get(&s).cloned().unwrap_or_default();
        let sign = if self.remotes.viewing(id) { Vec::new() } else { self.zones_sign(&rects) };
        let Some(conn) = self.hub.conns.iter_mut().find(|x| x.id == id) else { return false };
        // 껐을 때도 빈 프레임이 한 번 나가야 클라가 지운다.
        if !live && conn.cells_last.is_none() && sign.is_empty() && conn.cells_zones.is_empty() {
            return false;
        }
        let same = conn.cells_rects == rects && conn.cells_active == active;
        let same = same && (conn.cells_last.is_some() || !live);
        let moved = conn.cells_zones != sign;
        let wait = if moved { ZONES_PERIOD } else { CELLS_PERIOD };
        if !forced && now - conn.cells_at < wait && same {
            // 시계는 초마다 바뀌고, 배지는 커서를 따라 주기에 맞춰 옮긴다.
            return on || moved || ime != conn.cells_ime;
        }
        conn.cells_at = now;
        conn.cells_zones = sign;
        let o = feat::overlays(shown);
        let time = chrono::Local::now().naive_local();
        let native = conn.has("native_overlay");
        let (mut zones, keys) = o.triggers(&rects, time, native);
        let mut runs = if native { Vec::new() } else { o.cells(&rects, time) };
        runs.extend(ime.clone());
        (conn.cells_active, conn.cells_ime) = (active, ime);
        if !self.remotes.viewing(id) {
            zones.extend(self.claude_zones(&rects));
        }
        let any = live || !zones.is_empty();
        let mut msg = json!({
            "t": "plugin_cells", "layer": "overlay", "dim": o.dim(), "runs": runs,
            "zones": zones, "keys": keys,
        });
        let state = if native { o.native(&rects, time) } else { Map::new() };
        if !state.is_empty() {
            msg["native"] = state.into();
        }
        let Some(conn) = self.hub.conn(id) else { return on };
        conn.cells_rects = rects;
        let blank = !any && conn.cells_last.is_none();
        if !blank && conn.cells_last.as_ref() != Some(&msg) {
            conn.cells_last = any.then(|| msg.clone());
            self.hub.send_now(id, &msg);
        }
        on
    }

    // ── 탭 미리보기 ──────────────────────────────────────────────────────

    /// 미리보기 한 장. `wid` 가 없으면 구독 중인 탭을 0.25초마다, 바뀌었을 때만 보낸다.
    pub(super) fn preview(&mut self, id: ClientId, wid: Option<i64>) {
        let now = self.hub.core.now();
        let force = wid.is_some();
        let session = self.session_of(id);
        let Some(c) = self.clients.iter_mut().find(|c| c.id == id) else { return };
        let Some(wid) = wid.or(c.preview_wid) else { return };
        let sess = session.and_then(|s| self.tree.session(s));
        let front = sess.and_then(|s| s.active_tab()).map(|t| t.wid());
        let tab = sess.and_then(|s| s.tab_by_wid(wid)).filter(|_| front != Some(wid));
        let (Some(s), Some(tab)) = (session, tab) else {
            c.preview_wid = None;
            return;
        };
        let (cols, rows) = self.size_of(s);
        let rects = tab.window.preview_rects(cols, rows, self.options.single_border);
        let Some(conn) = self.hub.conns.iter().find(|c| c.id == id) else { return };
        if !force && now - conn.preview_at < PREVIEW_PERIOD {
            return;
        }
        let sig: Vec<_> = rects
            .iter()
            .filter_map(|(p, r)| {
                let seq = self.hub.panes.get(p)?.io.screen().pane.feed_seq();
                Some((*p, [r.x, r.y, r.w, r.h], seq))
            })
            .collect();
        if !force && sig == conn.preview_sig {
            return;
        }
        // 행은 이미 만든 JSON 이라 글로 잇는다.
        let panes: Vec<String> = sig
            .iter()
            .filter_map(|(p, [x, y, w, h], _)| {
                let s = self.hub.panes.get(p)?.io.screen();
                let size = |n: i32| usize::try_from(n).unwrap_or(0);
                let rows = s.pane.preview_rows(size(*w), size(*h));
                let rows: Vec<&str> = rows.iter().map(|r| r.json()).collect();
                Some(format!(
                    "{{\"id\":{p},\"x\":{x},\"y\":{y},\"w\":{w},\"h\":{h},\"rows\":[{}]}}",
                    rows.join(",")
                ))
            })
            .collect();
        let body = format!(
            "{{\"t\":\"tab_preview\",\"wid\":{wid},\"cols\":{cols},\"rows\":{rows},\"panes\":[{}]}}",
            panes.join(",")
        );
        if let Some(c) = self.hub.conn(id) {
            (c.preview_at, c.preview_sig) = (now, sig);
        }
        self.hub.send_bytes(id, framed(&body));
    }
}

fn merge(into: &mut Value, from: Value) {
    if let (Value::Object(a), Value::Object(b)) = (into, from) {
        a.extend(b);
    }
}

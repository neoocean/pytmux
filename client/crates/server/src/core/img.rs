//! 패널 그림을 클라에 싣는 일. 정본 `serverio` 의 `_append_img_frames`·`_handle_img_get`·
//! `_apply_cell_px`·`_gfx_anim_scope`.
//!
//! `img` 를 광고한 클라가 없으면 화면 잠금도 안 잡는다.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::sync::mpsc::{SyncSender, sync_channel};

use serde_json::{Map, Value};
use vt::gfx::{
    ANIM_IDLE_POLL, Bitmap, WirePlacement, img_data_msg, img_data_offsets, img_place_msg,
    img_put_msg,
};
use vt::pane::PaneCore;

use super::state::Core;
use super::view::push;
use crate::cmd::ClientId;
use crate::ipc::ClientWriter;
use crate::ipc::conn::WRITE_TIMEOUT;
use crate::tree::{PaneId, SessionId};

pub const CAP: &str = "img";
/// 그림 조각을 더 넣기 전에 비워질 송신 대기량.
const SEND_LOW: usize = 1024 * 1024;
/// 답을 기다리는 그림 요청 수. 넘친 요청은 버린다 — 클라는 다음 배치에서 다시 청한다.
const JOBS_MAX: usize = 1024;

type Job = (Arc<Bitmap>, Option<i64>);

/// 클라 하나가 그림에 대해 아는 것.
#[derive(Default)]
pub struct Sent {
    /// 패널마다 마지막에 보낸 배치 목록.
    pub place: HashMap<PaneId, Vec<WirePlacement>>,
    /// `img-put` 을 보낸 해시.
    known: HashSet<Arc<str>>,
    /// 바이트를 보내는 스레드. 처음 청할 때 뜬다.
    jobs: Option<SyncSender<Job>>,
}

/// 그림 바이트를 조각내어 보내는 스레드. 큰 그림이 화면 프레임을 막지 않게 밀린 것이 빠진 뒤 넣는다.
fn sender(writer: ClientWriter) -> std::io::Result<SyncSender<Job>> {
    let (tx, rx) = sync_channel::<Job>(JOBS_MAX);
    std::thread::Builder::new()
        .name("client-img".into())
        .spawn(move || {
            for (img, token) in rx {
                for off in img_data_offsets(&img) {
                    let ready = writer.wait_below(SEND_LOW, WRITE_TIMEOUT);
                    if !ready || writer.send(&img_data_msg(&img, off, token)).is_err() {
                        return;
                    }
                }
            }
        })?;
    Ok(tx)
}

impl Core {
    /// 그림을 그릴 클라가 있는지 다시 세어 바뀌었으면 모든 패널에 알린다. 원격을 보는 클라는 뺀다.
    pub(super) fn count_img_clients(&mut self) {
        let on = self
            .hub
            .conns
            .iter()
            .any(|c| c.has(CAP) && !self.remotes.viewing(c.id));
        if std::mem::replace(&mut self.hub.gfx_ok, on) != on {
            for p in self.hub.panes.values() {
                p.io.screen().pane.set_gfx_display_ok(on);
            }
        }
    }

    /// 그 패널들의 배치가 클라마다 마지막에 보낸 것과 다르면 싣는다. 화면 프레임 뒤에 부른다.
    pub(super) fn img_frames(&mut self, panes: &[PaneId], out: &mut [(ClientId, Vec<u8>)]) {
        self.count_img_clients();
        if !self.hub.gfx_ok {
            return;
        }
        for &p in panes {
            let Some(slot) = self.hub.panes.get(&p).filter(|s| !s.content) else {
                continue;
            };
            let s = slot.io.screen();
            let plain = s.pane.gfx_wire();
            for (c, buf) in out.iter_mut() {
                let Some(conn) = self.hub.conns.iter_mut().find(|x| x.id == *c && x.has(CAP))
                else {
                    continue;
                };
                let cur = self.hub.search.fold_img(*c, p, &s.pane).unwrap_or_else(|| plain.clone());
                let sent = &mut conn.img;
                if sent.place.get(&p).map_or(cur.is_empty(), |x| *x == cur) {
                    continue;
                }
                for pl in cur
                    .iter()
                    .filter(|pl| !sent.known.contains(&pl.hash))
                    .collect::<Vec<_>>()
                {
                    if let Some(img) = s.pane.gfx_image(&pl.hash)
                        && sent.known.insert(pl.hash.clone())
                    {
                        push(buf, &img_put_msg(p, &img));
                    }
                }
                push(buf, &img_place_msg(p, s.pane.alt_active(), &cur));
                sent.place.insert(p, cur.clone());
            }
        }
    }

    /// `img-get`: 그 클라의 세션 패널에서만 찾는다. 모르는 해시는 조용히 넘긴다 — 그 사이 지워졌을
    /// 수 있다.
    pub(super) fn img_get(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let Some(hash) = msg.get("hash").and_then(Value::as_str) else {
            return;
        };
        let Some(s) = self.session_of(id) else { return };
        let panes = self.session_panes(s);
        if !self.hub.conns.iter().any(|c| c.id == id && c.has(CAP)) {
            return;
        }
        let find = |p: &PaneId| self.hub.panes.get(p)?.io.screen().pane.gfx_image(hash);
        let Some(img) = panes.iter().find_map(find) else {
            return;
        };
        let token = msg.get("_req_token").and_then(Value::as_i64);
        let Some(c) = self.hub.conn(id) else { return };
        let mut job = (img, token);
        if let Some(tx) = &c.img.jobs {
            use std::sync::mpsc::TrySendError;
            match tx.try_send(job) {
                Err(TrySendError::Disconnected(j)) => job = j,
                Ok(()) | Err(TrySendError::Full(_)) => return,
            }
        }
        match sender(c.writer.clone()) {
            Ok(tx) => {
                let _ = tx.try_send(job);
                c.img.jobs = Some(tx);
            }
            Err(e) => self.hub.core.error_log().failure("img-get", "", &e),
        }
    }

    /// 세션의 모든 패널(뒷탭과 팝업까지).
    pub(super) fn session_panes(&self, s: SessionId) -> Vec<PaneId> {
        let Some(x) = self.tree.session(s) else {
            return Vec::new();
        };
        let tabs = x.tabs().iter().flat_map(|t| t.window.panes());
        tabs.chain(x.popup.as_ref().map(|p| p.pane)).collect()
    }

    /// 세션의 셀 픽셀 크기 = 그 값을 알린 클라 중 가장 최근에 조작한 것. 바뀐 패널에만 손댄다.
    pub(super) fn apply_cell_px(&mut self, s: SessionId) {
        let mut best: Option<(f64, (u16, u16))> = None;
        for c in self
            .clients
            .iter()
            .filter(|c| c.session == Some(s) && !self.remotes.viewing(c.id))
        {
            let px = self
                .hub
                .conns
                .iter()
                .find(|x| x.id == c.id)
                .and_then(|x| x.cell_px);
            if let Some(px) = px
                && best.is_none_or(|(at, _)| c.view.last_active > at)
            {
                best = Some((c.view.last_active, px));
            }
        }
        let px = best.map(|b| b.1);
        // 새로 뜨는 셸은 처음부터 이 값을 갖는다.
        self.hub.cell_px = px;
        for p in self.session_panes(s) {
            let Some(slot) = self.hub.panes.get_mut(&p) else {
                continue;
            };
            if std::mem::replace(&mut slot.cell_px, px) == px {
                continue;
            }
            let changed = slot
                .io
                .screen()
                .pane
                .set_cell_px(px.map(|(w, h)| (w.into(), h.into())));
            // ConPTY 의 크기에는 픽셀 칸이 없다.
            if changed && !cfg!(windows) {
                slot.io.restore_size();
            }
        }
    }

    // ── 자동 재생 ────────────────────────────────────────────────────────

    /// 애니메이션을 한 걸음 옮긴다. 바뀐 그림은 다음 flush 가 싣는다.
    pub(super) fn anim_tick(&mut self, now: f64) {
        if self.hub.anim.due().is_none_or(|t| t > now) {
            return;
        }
        let mut seen: HashSet<PaneId> = HashSet::new();
        for s in self.session_ids() {
            let watched = self
                .watchers(s)
                .iter()
                .filter(|c| !self.remotes.viewing(**c))
                .any(|c| self.hub.conns.iter().any(|x| x.id == *c && x.has(CAP)));
            let Some(x) = self.tree.session(s).filter(|_| watched) else {
                continue;
            };
            seen.extend(x.active_window().map(|w| w.panes()).unwrap_or_default());
            seen.extend(x.popup.as_ref().map(|p| p.pane));
        }
        let mut moved = false;
        let panes = &self.hub.panes;
        self.hub.anim.fire(now, |p, budget| {
            let mut s = panes.get(p)?.io.screen();
            if !seen.contains(p) {
                return s.pane.gfx_anim_live().then_some(ANIM_IDLE_POLL);
            }
            let (changed, next) = s.pane.gfx_anim_step(budget);
            moved |= changed;
            next
        });
        if moved {
            self.cadence.poke(now);
        }
    }
}

/// 접힌 패널의 배치 목록을 그 클라의 표시 행으로 옮긴다(정본 `_fold_img_wire`).
///
/// `dmap` 은 원본 행 전체의 표시 행(각각 원본의 포함 범위), `first`·`shown` 은 뷰포트의 첫 표시 행과
/// 보이는 표시 행이다. 접힌 구간에 걸친 배치는 숨긴다 — 그 줄들은 요약 한 줄로 바뀌었다.
///
/// [`Core::img_frames`] 가 대체 화면이 아니고 그 클라가 그 패널을 접었을 때 `gfx_wire` 대신 부른다.
pub fn fold_wire(
    pane: &PaneCore,
    folded: &[(i64, i64)],
    dmap: &[(i64, i64)],
    first: i64,
    shown: &[(i64, i64)],
) -> Vec<WirePlacement> {
    let (Some(head), Some(tail)) = (shown.first(), shown.last()) else {
        return Vec::new();
    };
    let lines = pane.screen().lines() as i64;
    let total = pane.history_len() as i64 + lines;
    let hidden: Vec<(i64, i64)> = dmap
        .iter()
        .filter(|r| folded.iter().any(|f| f.0 == r.0))
        .copied()
        .collect();
    let (lo, hi) = (first - lines, first + 2 * lines);
    let mut all = pane.gfx_placements(0, total);
    all.extend(pane.gfx_placeholders(head.0 - lines, tail.1 + 1 + lines));
    all.into_iter()
        .filter_map(|mut pl| {
            let end = pl.row + pl.rows - 1;
            let i = hidden.partition_point(|r| r.1 < pl.row);
            if hidden.get(i).is_some_and(|r| r.0 <= end) {
                return None;
            }
            let base = pl.row.max(0);
            if base >= total {
                return None;
            }
            let at = dmap.partition_point(|r| r.1 < base);
            dmap.get(at).filter(|r| r.0 <= base)?;
            // 위로 잘려 나간 줄만큼 되돌린다.
            let idx = at as i64 - (base - pl.row);
            if idx + pl.rows <= lo || idx >= hi {
                return None;
            }
            pl.row = head.0 + idx - first;
            Some(pl)
        })
        .collect()
}

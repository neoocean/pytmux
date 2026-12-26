//! 기능이 프레임에 보태는 것(`plugin_surface`·`plugin_badges`·입력기 배지)과 `ime-fix`.
//! 정본 `serverio._plugin_surface`·`_plugin_cells_frame`, `ime.fix.serve`.

use std::collections::{BTreeMap, VecDeque};

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Map, Value, json};

use super::state::Core;
use crate::cmd::ClientId;
use crate::features::claude::statusbadges;
use crate::features::ime::fix::{Facts, Request};
use crate::features::ime::{cells, fix};
use crate::features::{api, issue};
use crate::pipeline::PaneIo;
use crate::tree::{PaneId, SessionId};

/// 명령 표보다 먼저 코어가 받는 action. 에코를 기다리는 동안 그 클라의 뒤 메시지를 세워야 해서
/// `cmd::dispatch` 로는 못 한다.
pub const REQUESTS: [&str; 1] = [fix::ACTION];

/// 에코를 기다리는 교정 하나. 그동안 그 클라가 보낸 것은 `queue` 에 선다(`None` = 끊겼다).
pub struct FixWait {
    req: Request,
    msg: Map<String, Value>,
    deadline: f64,
    pub queue: VecDeque<Option<Map<String, Value>>>,
}

/// 패널의 줄 규율.
#[cfg(unix)]
fn tty_modes(io: &PaneIo) -> Option<fix::TtyModes> {
    io.with_master(|fd| {
        // SAFETY: termios 는 정수뿐이라 0 이 올바른 값이고, fd 는 이 부름 동안 살아 있다.
        let mut t: libc::termios = unsafe { std::mem::zeroed() };
        // SAFETY: 위와 같다. 출력 포인터는 지역 변수다.
        if unsafe { libc::tcgetattr(fd, &mut t) } != 0 {
            return None;
        }
        Some(fix::TtyModes {
            canon: t.c_lflag & libc::ICANON != 0,
            echo: t.c_lflag & libc::ECHO != 0,
            #[cfg(any(target_vendor = "apple", target_os = "linux", target_os = "android"))]
            iutf8: Some(t.c_iflag & libc::IUTF8 != 0),
            #[cfg(not(any(target_vendor = "apple", target_os = "linux", target_os = "android")))]
            iutf8: None,
            erase: Some(t.c_cc[libc::VERASE]),
        })
    })?
}

/// Windows 의 콘솔에는 물을 것이 없다.
#[cfg(not(unix))]
fn tty_modes(_: &PaneIo) -> Option<fix::TtyModes> {
    None
}

impl Core {
    // ── 상태줄 ───────────────────────────────────────────────────────────

    /// `status` 에 기능 칸을 보탠다. 표면은 광고한 클라의 온 상태줄에만 싣는다.
    pub(super) fn feature_status(&self, m: &mut Value, full: bool, client: ClientId) {
        let conn = self.hub.conns.iter().find(|c| c.id == client);
        if let Some(c) = conn.filter(|_| full) {
            // `native_overlay` 는 이 이름이 따로 없던 때의 GUI 다.
            if c.has("issue_focus") || c.has("native_overlay") {
                m[issue::focus::ACTION] = true.into();
            }
            if c.has("plugin_surface") {
                m["plugin_surface"] = api::surface().clone();
            }
        }
        // 배지는 Claude 만 단다. 없으면 칸도 없다.
        let mut badges: Vec<Value> = statusbadges::badges(m);
        badges.iter_mut().for_each(|b| b["name"] = "claude-code".into());
        if !badges.is_empty() {
            m["plugin_badges"] = badges.into();
        }
    }

    // ── 입력기 배지 ──────────────────────────────────────────────────────

    /// 활성 패널에 붙일 배지. 사실이 안 올라온 클라에는 잠금도 안 잡는다.
    pub(super) fn ime_run(&self, s: SessionId, facts: &BTreeMap<String, String>) -> Option<Value> {
        let label = cells::label(self.options.ime_show, facts)?;
        let active = self.tree.session(s)?.active_window()?.active_pane();
        let rect = self.rects.get(&s)?.iter().find(|r| r.id == active)?;
        let p = self.hub.panes.get(&active)?.io.screen();
        let cursor = p.pane.main_screen().cursor();
        let y = (!cursor.hidden).then_some(cursor.y as i64);
        cells::run(label, rect, y, p.pane.scroll() as i64)
    }

    // ── ime-fix ──────────────────────────────────────────────────────────

    /// 이 패널이 Claude 인가.
    fn is_claude(&self, pane: PaneId) -> bool {
        self.hub.claude.state(pane).is_some()
    }

    fn fix_verdict(&self, id: ClientId, req: &Request, now: f64) -> Result<(), &'static str> {
        let sess = self
            .session_of(id)
            .and_then(|s| self.tree.session(s))
            .ok_or("pane")?;
        if sess.popup.as_ref().is_some_and(|p| p.pane == req.pane) {
            return Err("popup");
        }
        let win = sess
            .active_window()
            .filter(|w| w.contains(req.pane))
            .ok_or("pane")?;
        let slot = self.hub.panes.get(&req.pane).ok_or("dead")?;
        if slot.content {
            return Err("content");
        }
        if !slot.io.alive() {
            return Err("dead");
        }
        if win.sync {
            return Err("sync");
        }
        let recent = now - slot.io.input_at() <= fix::OTHER_CLIENT;
        let tty = tty_modes(&slot.io);
        let s = slot.io.screen();
        let facts = Facts {
            claude: self.is_claude(req.pane),
            alt: s.pane.alt_active(),
            other: recent && slot.input_by.is_some_and(|by| by != id),
            tty,
        };
        fix::judge(req, &facts, s.pane.screen())
    }

    /// 교정 한 건. 에코가 아직이면 기다리게 두고 돌아온다 — 끝은 [`Self::poll_fixes`] 가 낸다.
    pub(super) fn ime_fix(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let now = self.hub.core.now();
        let Some(req) = Request::parse(msg) else {
            return self.fix_done(id, msg, None, Err("bad"));
        };
        let verdict = self.fix_verdict(id, &req, now);
        if verdict == Err("echo")
            && req.wait_ms > 0
            && let Some(c) = self.hub.conn(id)
        {
            let deadline = now + req.wait_ms as f64 / 1000.0;
            c.fix = Some(Box::new(FixWait {
                req,
                msg: msg.clone(),
                deadline,
                queue: VecDeque::new(),
            }));
            return;
        }
        self.fix_done(id, msg, Some(&req), verdict);
    }

    /// 한 번 쓰고 한 번 답한다. 쓰는 길은 그 클라가 보낸 `input` 과 같다.
    fn fix_done(
        &mut self,
        id: ClientId,
        msg: &Map<String, Value>,
        req: Option<&Request>,
        verdict: Result<(), &str>,
    ) {
        let data = match req {
            Some(r) if verdict.is_ok() => r.bytes(),
            _ => fix::fallback(msg).as_bytes().to_vec(),
        };
        if !data.is_empty() {
            let pane = req.map_or_else(
                || msg.get("pane").cloned().unwrap_or_default(),
                |r| r.pane.into(),
            );
            let input = json!({"t": "input", "pane": pane, "data": STANDARD.encode(data)});
            if let Value::Object(m) = &input {
                self.input(id, m, self.hub.core.now());
            }
        }
        self.hub.send_now(id, &fix::reply(msg, verdict));
    }

    /// 기다리는 교정을 다시 본다. 끝난 것은 답하고, 그동안 선 메시지를 차례대로 처리한다.
    pub(super) fn poll_fixes(&mut self) {
        let waiting: Vec<ClientId> = self
            .hub
            .conns
            .iter()
            .filter(|c| c.fix.is_some())
            .map(|c| c.id)
            .collect();
        for id in waiting {
            let now = self.hub.core.now();
            let Some(w) = self.hub.conn(id).and_then(|c| c.fix.take()) else {
                continue;
            };
            let verdict = self.fix_verdict(id, &w.req, now);
            if verdict == Err("echo") && now < w.deadline {
                if let Some(c) = self.hub.conn(id) {
                    c.fix = Some(w);
                }
                continue;
            }
            self.fix_done(id, &w.msg, Some(&w.req), verdict);
            self.settle_msg(id);
            let mut queue = w.queue;
            while let Some(next) = queue.pop_front() {
                let Some(m) = next else {
                    self.on_gone(id);
                    self.relane();
                    break;
                };
                self.guard(|c| c.on_msg(id, m));
                if let Some(again) = self.hub.conn(id).and_then(|c| c.fix.as_mut()) {
                    again.queue = queue;
                    break;
                }
                self.settle_msg(id);
            }
        }
    }
}

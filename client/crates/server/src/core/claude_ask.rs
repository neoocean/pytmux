//! Claude 의 명령과 화면(`plugin_screen`). 정본 `servermixin` 의 명령들과 기능마다의 `plugin_screen`.

use std::sync::Arc;

use serde_json::{Map, Value, json};

use super::claude_work::{self as work, Key, Report, TurnsDone};
use super::hub::Timer;
use super::state::Core;
use crate::cmd::args::{int_or, py_str, text};
use crate::cmd::claude::echo;
use crate::cmd::search::notice;
use crate::cmd::{ClientId, Host, SpawnReq};
use crate::features::claude::prompthistory as ph;
use crate::features::claude::screenspec::{self as spec, Action, Panel};
use crate::features::claude::turnspanel::{self as turns, Found, read_tail};
use crate::features::claude::{marks, namesync, resume};
use crate::tree::{Leaf, PaneId, SessionId};

type Msg = Map<String, Value>;

const PERM_TARGETS: [&str; 5] = ["auto", "accept", "plan", "default", "bypass"];
/// 블록에서 복사하는 글자의 상한.
const COPY_MAX: usize = turns::CLIP_MAX;

/// 클라 하나가 연 판들의 상태.
#[derive(Default)]
pub struct Screens {
    /// 판을 열 때 받은 패널(`claude_perm_pane` · `claude_rc_pane` · `claude_turns_pane`).
    state: Msg,
    editor: namesync::Editor,
    /// 세션 목록에서 id → (폴더, 제목).
    sessions: Vec<Value>,
    turns: Option<TurnsAsk>,
    /// 글을 기다리는 턴 복사. 판을 닫거나 다시 열어도 누른 복사는 나간다.
    copies: Vec<TurnsAsk>,
}

/// 턴 판이 기다리는 읽기 하나.
struct TurnsAsk {
    ticket: u64,
    session: SessionId,
    key: Key,
    generation: u64,
    want: Want,
    order: u64,
    /// «읽는 중» 을 이미 보였다.
    loading: bool,
}

enum Want {
    List { selected: Option<usize> },
    Detail(usize),
    Copy(usize, String),
}

/// 이 화면 요청은 Claude 기능의 것인가.
pub fn owns(req: &Value) -> bool {
    if req["do"] == "open" {
        let Some(name) = req["name"].as_str() else { return false };
        let lists: [&[&str]; 4] = [&turns::NAMES, &ph::NAMES, &namesync::NAMES, &resume::NAMES];
        return Panel::by_name(name).is_some() || lists.iter().any(|l| l.contains(&name));
    }
    let Some(id) = req["id"].as_str() else { return false };
    [turns::LIST, turns::DETAIL, ph::SCREEN, namesync::SCREEN, namesync::FORM, resume::SCREEN].contains(&id)
        || Panel::by_name(id).is_some_and(|p| p.id() == id)
}

fn close(id: &str) -> Value {
    json!({"t": "plugin_screen_close", "id": id})
}

impl super::hub::Hub {
    /// 턴 판이 늦으면 «읽는 중» 을 먼저 보인다.
    pub(super) fn fire_turns(&mut self, client: ClientId, ticket: u64) {
        let s = self.claude.clients.get_mut(&client);
        let Some(a) = s.and_then(|s| s.turns.as_mut()).filter(|a| a.ticket == ticket) else { return };
        a.loading = true;
        let pane = a.key.0;
        self.send_now(client, &turns::loading(Some(pane)));
    }
}

impl Core {
    /// 코어가 직접 하는 명령(`cmd::claude::CORE_ACTIONS`).
    pub(super) fn core_cmd(&mut self, id: ClientId, action: &str, msg: &Msg) {
        let now = self.hub.core.now();
        let Some(s) = self.session_of(id) else { return };
        match action {
            "search" => self.search(id, msg),
            "search_all" => self.search_all(id, msg),
            "search_goto" => self.search_goto(id, msg),
            "fold" => self.fold(id, msg),
            "claude_exact" => self.claude_exact(id, msg),
            "prompt_sel" => self.prompt_sel(id, msg, now),
            "prompt_edit_op" => self.prompt_edit(id, msg, now),
            "set_claude_perm_mode" => {
                self.aim_perm(s, spec::pane_id(msg.get("id")), &text(msg, "target"), now);
            }
            "refresh_usage" => self.ask_usage(now, true),
            "jump_prompt" => {
                self.jump_prompt(s, msg.get("direction").is_none_or(|d| d == "up"));
            }
            "pc_queue_add" => self.queue_add(s, &text(msg, "cmd"), now),
            "pc_queue_clear" => self.queue_clear(s),
            "ph_scroll_to" => {
                let pane = self.pane_in(s, spec::pane_id(msg.get("pane")));
                let done = pane.is_some_and(|p| self.scroll_to_prompt(p, int_or(msg.get("index"), -1)));
                if done {
                    self.broadcast(s);
                } else {
                    let m = self.jump_failed(pane);
                    self.hub.send_now(id, &m);
                }
            }
            "namesync_get" => {
                let r = self.name_config(s);
                self.hub.send_now(id, &echo(msg, r));
            }
            "claude_list_sessions" => self.list_sessions(id, Some(msg.get("_req_token").cloned())),
            "claude_resume_session" => {
                let cwd = msg.get("cwd").and_then(Value::as_str).map(str::to_owned);
                self.resume_session(s, msg.get("session_id").unwrap_or(&Value::Null), cwd);
            }
            _ => {}
        }
    }

    /// `pane` 이 활성 탭에 있으면 그것, 아니면 활성 패널.
    fn pane_in(&self, s: SessionId, pane: Option<PaneId>) -> Option<PaneId> {
        let w = self.tree.session(s)?.active_window()?;
        Some(pane.filter(|p| w.contains(*p)).unwrap_or_else(|| w.active_pane()))
    }

    // ── 명령 ─────────────────────────────────────────────────────────────

    fn aim_perm(&mut self, s: SessionId, pane: Option<PaneId>, target: &str, now: f64) {
        if !PERM_TARGETS.contains(&target) {
            return;
        }
        let Some(p) = self.pane_in(s, pane) else { return };
        self.hub.claude.panes.entry(p).or_default().t.aim_perm_mode(target);
        self.hub.claude.poke(now);
    }

    fn queue_add(&mut self, s: SessionId, cmd: &str, now: f64) {
        let Some(p) = self.pane_in(s, None) else { return };
        let keys = self.hub.claude.panes.entry(p).or_default().t.queue_add(cmd);
        if let (Some(b), Some(slot)) = (keys, self.hub.panes.get(&p)) {
            slot.io.write(&b);
        }
        self.hub.claude.poke(now);
    }

    fn queue_clear(&mut self, s: SessionId) {
        if let Some(c) = self.pane_in(s, None).and_then(|p| self.hub.claude.panes.get_mut(&p)) {
            c.t.clear_queue.clear();
        }
    }

    /// 활성 Claude 패널을 앞·뒤 프롬프트로 옮긴다. 프롬프트가 화면 맨 위에 온다.
    fn jump_prompt(&mut self, s: SessionId, up: bool) {
        let Some(id) = self.pane_in(s, None) else { return };
        let Some(c) = self.hub.claude.panes.get(&id).filter(|c| c.t.s.claude.is_some()) else { return };
        let known = c.prompts.is_some().then(|| {
            let rows = c.blocks.iter().flatten();
            rows.filter_map(|b| b["start"].as_u64()).map(|r| r as usize).collect::<Vec<_>>()
        });
        let Some(slot) = self.hub.panes.get(&id) else { return };
        let mut g = slot.io.screen();
        let hist = if g.pane.alt_active() { 0 } else { g.pane.history_len() };
        let bottom = hist + g.pane.rows();
        let rows = known.unwrap_or_else(|| {
            let texts: Vec<String> = (0..bottom).map(|y| g.pane.row_text(y).unwrap_or_default()).collect();
            marks::prompt_marks(&texts)
        });
        let top = hist.saturating_sub(g.pane.scroll());
        let to = |row: usize| hist.saturating_sub(row);
        let moves = |row: &&usize| to(**row) != g.pane.scroll();
        let found = if up {
            let anchor = if rows.contains(&top) { top } else { bottom };
            rows.iter().rev().filter(|r| **r < anchor).find(moves)
        } else {
            rows.iter().filter(|r| **r > top).find(moves)
        };
        if let Some(scroll) = found.map(|r| to(*r)) {
            g.pane.set_scroll(scroll);
            g.pane.set_dirty(true);
        }
    }

    /// 목록의 `index` 번째 프롬프트가 적힌 줄로 간다. 화면에서 가장 아래 것을 고른다.
    fn scroll_to_prompt(&mut self, pane: PaneId, index: i64) -> bool {
        let Some(c) = self.hub.claude.panes.get(&pane) else { return false };
        let Some(needle) = usize::try_from(index).ok().and_then(|i| c.hist.needle(i)) else { return false };
        let Some(slot) = self.hub.panes.get(&pane) else { return false };
        let mut g = slot.io.screen();
        let hist = if g.pane.alt_active() { 0 } else { g.pane.history_len() };
        let hit = |y: &usize| g.pane.row_text(*y).is_some_and(|t| t.trim_end().contains(needle));
        let Some(row) = (0..hist + g.pane.rows()).rev().find(hit) else { return false };
        g.pane.set_scroll(hist.saturating_sub(row));
        g.pane.set_dirty(true);
        true
    }

    fn jump_failed(&self, pane: Option<PaneId>) -> Value {
        let slot = pane.and_then(|p| self.hub.panes.get(&p));
        let (key, ko) = ph::jump_failure(slot.is_some_and(|p| p.io.screen().pane.alt_active()));
        notice("warn", key, base::i18n::t(ko), &[])
    }

    fn name_config(&self, s: SessionId) -> Value {
        let cwd = self.pane_in(s, None).and_then(|p| self.hub.claude.panes.get(&p)?.name.cwd.clone());
        json!({
            "t": "namesync_config", "rules": self.options.get("namesync_rules"),
            "host": namesync::host(), "os": namesync::os(), "cwd": cwd.unwrap_or_default(),
        })
    }

    /// `token` 이 있으면 `claude_sessions` 로, 없으면 판으로 답한다.
    fn list_sessions(&mut self, client: ClientId, token: Option<Option<Value>>) {
        work::once(&self.hub.core, "claude-sessions", move || {
            let found = work::projects().map(|r| resume::list(&r)).unwrap_or_default();
            Some(Report::Sessions { client, found, token })
        });
    }

    pub(super) fn on_sessions(&mut self, id: ClientId, found: Vec<Value>, token: Option<Option<Value>>) {
        if let Some(token) = token {
            let mut m = json!({"t": "claude_sessions", "sessions": found});
            if let Some(t) = token.filter(|t| !t.is_null()) {
                m["_req_token"] = t;
            }
            return self.hub.send_now(id, &m);
        }
        let screen = resume::screen(&found);
        if self.hub.conn(id).is_some() {
            self.hub.claude.clients.entry(id).or_default().sessions = found;
            self.hub.send_now(id, &screen);
        }
    }

    /// 그 세션이 돌던 폴더에서 새 탭을 열고 이어받는 명령을 친다.
    fn resume_session(&mut self, s: SessionId, session: &Value, cwd: Option<String>) {
        let Some(cmd) = resume::command(session) else { return };
        let (cols, rows) = self.size_of(s);
        let cwd = cwd.filter(|c| !c.is_empty());
        match self.hub.spawn_pane(SpawnReq { cols, rows, cwd, cmd: None, keep_shell: false }) {
            Ok(p) => {
                self.tree.new_tab(s, Leaf::shell(p, cols, rows));
                self.hub.write_pane(p, cmd.as_bytes());
            }
            Err(e) => self.hub.core.error_log().failure("claude_resume_session", "", &e),
        }
        self.broadcast(s);
    }

    // ── 화면 ─────────────────────────────────────────────────────────────

    pub(super) fn claude_screen(&mut self, id: ClientId, req: &Value) {
        let Some(s) = self.session_of(id) else { return };
        if self.hub.conn(id).is_none() {
            return;
        }
        let order = self.copy_order(id);
        let open = req["do"] == "open";
        let key = req[if open { "name" } else { "id" }].as_str().unwrap_or_default().to_owned();
        let has = |names: &[&str], ids: &[&str]| if open { names.contains(&key.as_str()) } else { ids.contains(&key.as_str()) };
        let out = if has(&turns::NAMES, &[turns::LIST, turns::DETAIL]) {
            self.turns_screen(id, s, req, order)
        } else if has(&ph::NAMES, &[ph::SCREEN]) {
            self.history_screen(id, s, req)
        } else if has(&namesync::NAMES, &[namesync::SCREEN, namesync::FORM]) {
            self.names_screen(id, s, req)
        } else if has(&resume::NAMES, &[resume::SCREEN]) {
            self.resume_screen(id, s, req)
        } else {
            self.panel_screen(id, s, req, open)
        };
        match out {
            Some(frames) => frames.into_iter().for_each(|m| self.send_reply(id, m, order)),
            None => {
                let ko = "{name}: 이 기능은 화면 스펙을 제공하지 않습니다";
                self.hub.send_now(id, &notice("warn", "msg.plugin_screen_missing", ko, &[("name", key)]));
            }
        }
    }

    /// 클리어 큐 · 플랜과 거부 · 권한 모드 · 원격 제어.
    fn panel_screen(&mut self, id: ClientId, s: SessionId, req: &Value, open: bool) -> Option<Vec<Value>> {
        if !open {
            return self.panel_action(id, s, req);
        }
        let arg = spec::pane_id(req["args"].get(0));
        let st = &mut self.hub.claude.clients.entry(id).or_default().state;
        let panel = Panel::by_name(req["name"].as_str()?)?;
        match panel {
            Panel::PermMode => st.insert("claude_perm_pane".into(), json!(arg)),
            Panel::RemoteControl => st.insert("claude_rc_pane".into(), json!(arg)),
            _ => None,
        };
        Some(match panel {
            Panel::ClearQueue => vec![self.queue_spec(s, 0)],
            Panel::Detail => {
                let path = self.pane_in(s, None).and_then(|p| self.hub.claude.panes.get(&p)?.path.clone());
                work::once(&self.hub.core, "claude-detail", move || {
                    let text = path.as_deref().and_then(read_tail).unwrap_or_default();
                    Some(Report::Reply(id, spec::detail(&text)))
                });
                Vec::new()
            }
            Panel::PermMode => {
                let c = self.pane_in(s, arg).and_then(|p| self.hub.claude.panes.get(&p));
                let mode = c.and_then(|c| c.t.s.perm_mode.as_deref());
                vec![spec::perm_mode(mode, c.is_some_and(|c| c.t.s.bypass_seen))]
            }
            Panel::RemoteControl => vec![spec::remote_control()],
        })
    }

    fn queue_spec(&self, s: SessionId, row: usize) -> Value {
        let c = self.pane_in(s, None).and_then(|p| self.hub.claude.panes.get(&p));
        spec::clear_queue(c.map_or(&[][..], |c| &c.t.clear_queue), row)
    }

    fn panel_action(&mut self, id: ClientId, s: SessionId, req: &Value) -> Option<Vec<Value>> {
        let now = self.hub.core.now();
        let empty = Msg::new();
        let state = self.hub.claude.clients.get(&id).map_or(&empty, |c| &c.state);
        Some(match spec::action(req, state)? {
            Action::Close(p) => vec![spec::close(p)],
            Action::ClearQueue { row } => {
                self.queue_clear(s);
                self.status_all(s, false);
                vec![self.queue_spec(s, row)]
            }
            Action::SetPermMode { pane, target } => {
                if let Some(t) = target {
                    self.aim_perm(s, pane, &t, now);
                }
                vec![spec::close(Panel::PermMode)]
            }
            Action::ToggleRemote { pane } => {
                if let Some(p) = self.pane_in(s, pane).and_then(|p| self.hub.panes.get(&p)) {
                    p.io.write(b"/rc\r");
                }
                vec![spec::close(Panel::RemoteControl)]
            }
        })
    }

    fn resume_screen(&mut self, id: ClientId, s: SessionId, req: &Value) -> Option<Vec<Value>> {
        match req["do"].as_str()? {
            "open" => {
                self.list_sessions(id, None);
                Some(Vec::new())
            }
            "close" => Some(vec![close(resume::SCREEN)]),
            "resume" => {
                let input = py_str(&req["input"]);
                let known = self.hub.claude.clients.get(&id);
                let row = known.and_then(|c| c.sessions.iter().find(|r| r["id"] == input.as_str()));
                let get = |k: &str| row.and_then(|r| r[k].as_str()).map(str::to_owned);
                let (cwd, title) = (get("cwd"), get("title").unwrap_or_default());
                self.resume_session(s, &input.into(), cwd);
                let ko = base::i18n::t("새 탭에서 세션 리줌: {title}");
                Some(vec![close(resume::SCREEN), notice("info", "cresume.opening", ko, &[("title", title)])])
            }
            _ => None,
        }
    }

    fn names_screen(&mut self, id: ClientId, s: SessionId, req: &Value) -> Option<Vec<Value>> {
        let cwd = self.pane_in(s, None).and_then(|p| self.hub.claude.panes.get(&p)?.name.cwd.clone());
        let editor = &mut self.hub.claude.clients.entry(id).or_default().editor;
        let rules = &self.options.namesync_rules;
        if req["do"] == "open" {
            return Some(vec![editor.open(rules)]);
        }
        let done = editor.action(req, rules, &cwd.unwrap_or_default())?;
        let mut out = done.replies;
        if let Some(rules) = done.save {
            self.options.namesync_rules = rules;
            self.hub.save_options(&self.options.to_json());
            out.extend(namesync::saved(self.options.namesync_rules.len()));
        }
        Some(out)
    }

    // ── 프롬프트 기록 ────────────────────────────────────────────────────

    fn history_list(&self, s: SessionId, pane: Option<PaneId>, selected: Option<usize>) -> Option<Value> {
        let pane = self.pane_in(s, pane)?;
        let blocks = self.pane_blocks(pane).unwrap_or_default();
        let shown: Vec<i64> = blocks.iter().filter_map(|b| b["history_id"].as_i64()).collect();
        let blank = ph::History::default();
        let hist = self.hub.claude.panes.get(&pane).map_or(&blank, |c| &c.hist);
        Some(ph::screen(pane, hist, &shown, self.options.ph_max_lines, selected))
    }

    fn history_screen(&mut self, id: ClientId, s: SessionId, req: &Value) -> Option<Vec<Value>> {
        let doing = req["do"].as_str()?;
        let pick = req["input"].as_str().and_then(ph::pick);
        let list = |c: &Self, pane, row| c.history_list(s, pane, row).into_iter().collect::<Vec<_>>();
        match doing {
            "open" => Some(list(self, turns::pane_arg(&req["args"]), None)),
            "close" => Some(vec![close(ph::SCREEN)]),
            "lines+" | "lines-" => {
                let old = self.options.ph_max_lines.clamp(1, 3);
                let new = (old + if doing == "lines+" { 1 } else { -1 }).clamp(1, 3);
                if new != old {
                    self.options.set_ph_lines(&new.into());
                    self.hub.save_options(&self.options.to_json());
                    self.broadcast(s);
                }
                let row = usize::try_from(int_or(req.get("row"), 0)).unwrap_or(0);
                Some(list(self, pick.map(|p| p.pane), Some(row)))
            }
            "jump" | "copy" | "select_block" => Some(self.history_act(id, s, doing, pick)),
            _ => None,
        }
    }

    fn history_act(&mut self, _id: ClientId, s: SessionId, doing: &str, pick: Option<ph::Pick>) -> Vec<Value> {
        let jump = doing == "jump";
        let want = pick.as_ref().map(|p| p.pane);
        let pane = self.pane_in(s, want).filter(|p| want.is_none_or(|w| w == *p));
        let number = pick.as_ref().and_then(|p| p.id);
        if number.is_none() && jump {
            let at = pick.map_or(-1, |p| p.index);
            if pane.is_some_and(|p| self.scroll_to_prompt(p, at)) {
                self.broadcast(s);
                return vec![close(ph::SCREEN)];
            }
            return vec![close(ph::SCREEN), self.jump_failed(pane)];
        }
        if let (Some(p), Some(n)) = (pane, number)
            && let Some(out) = self.block_act(s, p, n, doing)
        {
            return out;
        }
        let ko = base::i18n::t("그 프롬프트 블록이 현재 화면에 없습니다");
        let gone = notice("warn", "ph.block_missing", ko, &[]);
        if jump { vec![close(ph::SCREEN), gone] } else { vec![gone] }
    }

    /// 제출 번호가 `number` 인 블록에 하는 일. 그 블록이 없으면 `None`.
    fn block_act(&mut self, s: SessionId, pane: PaneId, number: i64, doing: &str) -> Option<Vec<Value>> {
        let legacy = self.hub.claude.panes.get(&pane).map_or(0, |c| c.hist.legacy_before);
        if doing == "select_block" && number < legacy {
            return None;
        }
        let blocks = self.pane_blocks(pane)?;
        let at = blocks.iter().position(|b| b["history_id"] == number)?;
        let start = blocks[at]["start"].as_i64()?;
        match doing {
            "copy" => {
                let g = self.hub.panes.get(&pane)?.io.screen();
                let next = blocks[at]["end"].as_i64().or_else(|| blocks.get(at + 1)?["start"].as_i64());
                let end = next.unwrap_or((g.pane.history_len() + g.pane.rows()) as i64);
                let text = g.pane.extract_range(start, 0, start.max(end - 1), g.pane.cols() as i64 - 1);
                let text: String = text.chars().take(COPY_MAX).collect();
                Some(vec![turns::clipboard(pane, &text)])
            }
            "select_block" => Some(vec![
                json!({"t": "enter_block_mode", "pane": pane, "start": start, "history_id": number}),
                close(ph::SCREEN),
            ]),
            _ => {
                if let Some(p) = self.hub.panes.get(&pane) {
                    let mut g = p.io.screen();
                    let hist = g.pane.history_len();
                    g.pane.set_scroll(hist.saturating_sub(start as usize));
                    g.pane.set_dirty(true);
                }
                self.broadcast(s);
                Some(vec![close(ph::SCREEN)])
            }
        }
    }

    // ── 턴 목록 ──────────────────────────────────────────────────────────

    fn turns_screen(&mut self, id: ClientId, s: SessionId, req: &Value, order: u64) -> Option<Vec<Value>> {
        let (doing, sid) = (req["do"].as_str()?, req["id"].as_str().unwrap_or_default());
        let open = doing == "open";
        if sid == turns::LIST && doing == "close" {
            // 닫은 뒤에 온 읽기는 판을 다시 열면 안 된다.
            if let Some(c) = self.hub.claude.clients.get_mut(&id) {
                c.turns = None;
            }
            return Some(vec![close(turns::LIST)]);
        }
        let key = req["input"].as_str().and_then(turns::split_key);
        let st = &mut self.hub.claude.clients.entry(id).or_default().state;
        let asked = if open {
            turns::pane_arg(&req["args"])
        } else {
            key.map(|k| k.0).or_else(|| st.get("claude_turns_pane").and_then(Value::as_i64))
        };
        let back = sid == turns::DETAIL && doing == "close";
        let selected = st.get("claude_turns_sel").and_then(Value::as_u64).map(|n| n as usize).filter(|_| back);
        let want = match (key, doing) {
            _ if open || back => Want::List { selected },
            (Some((_, i)), "detail") if sid == turns::LIST => {
                st.insert("claude_turns_sel".into(), i.into());
                Want::Detail(i)
            }
            (Some((_, i)), what) if sid == turns::LIST && what.starts_with("copy") => Want::Copy(i, what.into()),
            _ => return None,
        };
        let pane = self.pane_in(s, asked).filter(|p| asked.is_none_or(|a| a == *p));
        if let (Want::List { .. }, Some(p)) = (&want, pane) {
            let st = &mut self.hub.claude.clients.entry(id).or_default().state;
            st.insert("claude_turns_pane".into(), p.into());
        }
        let live = pane.and_then(|p| {
            let c = self.hub.claude.panes.get(&p).filter(|c| c.t.s.claude.is_some())?;
            let typed = c.hist.last().unwrap_or(&c.t.s.last_prompt).to_owned();
            Some((self.hub.claude_key(p)?, c.generation, c.path.clone(), typed))
        });
        let Some((key, generation, path, typed)) = live else {
            return Some(turns_reply(pane.or(asked), &want, &Found::nothing(turns::NO_PANE)));
        };
        self.hub.claude.ticket += 1;
        let ticket = self.hub.claude.ticket;
        let ask = TurnsAsk { ticket, session: s, key, generation, want, order, loading: false };
        let st = self.hub.claude.clients.entry(id).or_default();
        if matches!(ask.want, Want::Copy(..)) {
            st.copies.push(ask);
        } else {
            st.turns = Some(ask);
        }
        if open {
            let at = self.hub.core.now() + turns::LOADING;
            self.hub.timers.push((at, Timer::Turns { client: id, ticket }));
        }
        let files = Arc::clone(&self.hub.claude.files);
        let pid = self.hub.panes.get(&key.0).and_then(|p| p.io.pid());
        work::once(&self.hub.core, "claude-turns", move || {
            let cwd = work::cwd_of(pid).unwrap_or_default();
            let found = match work::projects() {
                Some(root) => turns::resolve(&mut crate::pipeline::lock(&files), path, &cwd, &typed, &root),
                None => Found::nothing(turns::NO_FILE),
            };
            Some(Report::Turns(TurnsDone { client: id, ticket, found }))
        });
        Some(Vec::new())
    }

    /// 화면 요청의 답 한 장. 복사면 요청받은 순번으로 보낸다.
    fn send_reply(&mut self, id: ClientId, msg: Value, order: u64) {
        if msg["t"] == "clipboard" {
            self.send_copy(id, msg, Some(order));
        } else {
            self.hub.send_now(id, &msg);
        }
    }

    pub(super) fn on_turns(&mut self, t: TurnsDone) {
        let Some(st) = self.hub.claude.clients.get_mut(&t.client) else { return };
        let copy = st.copies.iter().position(|a| a.ticket == t.ticket).map(|i| st.copies.remove(i));
        let Some(a) = copy.or_else(|| st.turns.take_if(|a| a.ticket == t.ticket)) else { return };
        let pane = a.key.0;
        let shown = self.session_of(t.client) == Some(a.session)
            && self.tree.session(a.session).and_then(|s| s.active_window()).is_some_and(|w| w.contains(pane));
        let c = self.hub.claude.panes.get(&pane);
        let same = c.is_some_and(|c| c.t.s.claude.is_some() && c.generation == a.generation);
        if shown && same && self.hub.claude_key(pane) == Some(a.key) {
            for m in turns_reply(Some(pane), &a.want, &t.found) {
                self.send_reply(t.client, m, a.order);
            }
        } else if a.loading {
            self.hub.send_now(t.client, &close(turns::LIST));
        }
    }
}

fn turns_reply(pane: Option<PaneId>, want: &Want, found: &Found) -> Vec<Value> {
    match want {
        Want::List { selected } => vec![turns::list(pane, found, *selected)],
        Want::Detail(i) => vec![turns::detail(found, *i)],
        Want::Copy(i, what) => turns::copy(found, pane.unwrap_or(0), *i, what).into_iter().collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn claude_screens_are_told_apart_from_the_others() {
        for n in ["claude-turns", "ph", "nsync", "cr", "pc-queue"] {
            assert!(owns(&json!({"do": "open", "name": n})), "{n}");
        }
        assert!(owns(&json!({"do": "close", "id": "namesync-form"})));
        assert!(!owns(&json!({"do": "open", "name": "ncd"})));
        assert!(!owns(&json!({"do": "close", "id": "close-busy"})));
    }
}

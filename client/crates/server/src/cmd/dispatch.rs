//! action 하나를 실행한다. 정본 `servercmd.ServerCmdMixin` 의 핸들러와 `serverio._handle_cmd` 의
//! 로컬 갈래.
//!
//! 여기 없는 것: 원격 보기(`remote_*` · 상류 중계 · 원격 탭 번호로 온 `select_window`)와
//! `plugin_cmd` 로 오는 이슈 포커스 명령. 코어가 [`dispatch`] 를 부르기 **전에** 가른다.

use serde_json::{Map, Value, json};

use super::args::{self, id, int_or, stripped, text, tri, truthy};
use super::host::{
    ClientId, ClientState, CloseAsk, CloseScope, Host, Outcome, Report, SpawnReq, Stop,
};
use super::options::Options;
use super::table::Disposition;
use super::{names, table};
use crate::tree::{
    ClientView, Leaf, MIN_H, MIN_W, Orient, PaneId, Popup, Removed, Session, SessionId, Tree,
    Window, bounded_args, content_from_spec, export_layout_node, popup_content_size, popup_rect,
    sanitize_tab_name, session_size,
};

/// 여기서 실행하지 않는 action. 기능 스레드(`core::feat`)가 먼저 받는다.
pub const UNIMPLEMENTED: &[&str] = &[
    "request_nc_list",
    "request_nc_find",
    "request_p4_changes",
    "request_p4_describe",
];

/// 표에는 없고 정본이 표보다 먼저 가르는 action.
pub const REMOTE_FIRST: &[&str] = &["remote_attach", "remote_detach", "remote_new_window"];

/// 붙여넣기 버퍼의 최대 개수.
pub const BUFFERS_MAX: usize = 50;
/// 드래그 선택 회신의 글자 상한.
const COPY_MAX: usize = 4_000_000;
/// 닫기 확인 판의 이름. `plugin_action` 의 `id` 로 돌아온다.
pub const CLOSE_ASK_ID: &str = "close-busy";
/// 확인 판에 이름을 적는 프로그램 수.
const CLOSE_ASK_SHOWN: usize = 4;

/// 서버가 글을 짓는 언어. 클라는 `i18n`·`key` 로 제 언어의 글을 다시 짓는다.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Locale {
    #[default]
    Ko,
    En,
}

/// 명령이 읽고 쓰는 것 전부.
pub struct Ctx<'a> {
    pub tree: &'a mut Tree,
    pub options: &'a mut Options,
    /// 붙여넣기 버퍼. 최신이 앞이다.
    pub buffers: &'a mut Vec<String>,
    /// 붙은 차례대로.
    pub clients: &'a mut Vec<ClientState>,
    pub host: &'a mut dyn Host,
    pub locale: Locale,
}

type Msg = Map<String, Value>;
/// `Err` 는 정본이 예외를 내는 자리다.
type Res = Result<Outcome, String>;

const FULL: Outcome = Outcome::Full { switched: false };

/// 클라가 보낸 `cmd` 메시지 하나를 실행한다.
pub fn dispatch(ctx: &mut Ctx, client: ClientId, msg: &Msg) -> Outcome {
    let action = msg.get("action").and_then(Value::as_str).unwrap_or_default();
    ctx.enter(client, action, msg).unwrap_or_else(|e| Outcome::Failed(format!("{action}: {e}")))
}

fn bad(key: &str) -> String {
    format!("`{key}` 를 읽을 수 없다")
}

/// `int(msg.get(key, default))`.
fn int(msg: &Msg, key: &str, default: i64) -> Result<i64, String> {
    msg.get(key).map_or(Some(default), args::int).ok_or_else(|| bad(key))
}

fn orient(msg: &Msg, default: Orient) -> Orient {
    msg.get("orient").map_or(default, |v| Orient::from_wire(v.as_str().unwrap_or_default()))
}

/// 없거나 null 이면 None, 글이 아니면 예외.
fn opt_text<'m>(msg: &'m Msg, key: &str) -> Result<Option<&'m str>, String> {
    match msg.get(key) {
        Some(v) if truthy(v) => v.as_str().map(Some).ok_or_else(|| bad(key)),
        _ => Ok(None),
    }
}

/// 요청에 실린 표식을 회신에 되돌린다 — 하류 서버가 물어본 클라에게만 전한다.
fn echo(msg: &Msg, mut reply: Value) -> Value {
    if let Some(token) = msg.get("_req_token").filter(|t| !t.is_null()) {
        reply["_req_token"] = token.clone();
    }
    reply
}

fn warn(key: &str, kw: Value, text: String) -> Value {
    json!({"t": "notice", "sev": "warn", "key": key, "kw": kw, "text": text})
}

/// 정본 `content.get` 이 보는 이름 모양: `[a-z][a-z0-9_-]{0,31}`.
fn is_kind(s: &str) -> bool {
    let ok = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-';
    s.len() <= 32 && s.starts_with(|c: char| c.is_ascii_lowercase()) && s.bytes().all(ok)
}

fn head(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// 파이썬 `splitlines` 의 첫 줄.
fn first_line(s: &str) -> &str {
    let brk = |c: char| {
        matches!(c, '\n'..='\r' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
    };
    s.split(brk).next().unwrap_or_default()
}

fn make_leaf(host: &mut dyn Host, m: &Msg, cols: i32, rows: i32) -> Result<Option<Leaf>, ()> {
    let saved = m.get("title").and_then(Value::as_str);
    if let Some(spec) = m.get("content") {
        let Some(c) = content_from_spec(spec).filter(|c| is_kind(&c.kind)) else { return Ok(None) };
        let Some(title) = host.content_title(&c.kind) else { return Ok(None) };
        let (cols, rows) = (cols.max(MIN_W), rows.max(MIN_H));
        let pane = host.content_pane(cols, rows, &c.kind, &c.args);
        host.set_pane_title(pane, saved.unwrap_or(&title));
        return Ok(Some(Leaf::content(pane, cols, rows, c)));
    }
    let req = SpawnReq { cols, rows, cwd: None, cmd: None, keep_shell: false };
    let pane = host.spawn_pane(req).map_err(|_| ())?;
    host.set_pane_title(pane, saved.unwrap_or("shell"));
    Ok(Some(Leaf::shell(pane, cols, rows)))
}

/// 닫기 확인 판(정본 `closeask.spec`).
fn close_ask_msg(locale: Locale, action: &str, procs: &[String]) -> Value {
    let (ko, en) = match action {
        "kill_pane" => (
            "이 패널에서 {procs} 이(가) 실행 중입니다. 정말 닫을까요?",
            "{procs} is running in this pane. Close it anyway?",
        ),
        "close_window" => (
            "이 탭에서 {procs} 이(가) 실행 중입니다. 정말 닫을까요? 탭 안의 앱·셸까지 모두 끝납니다.",
            "{procs} is running in this tab. Close it anyway? Apps and shells in the tab will all end.",
        ),
        _ => (
            "이 탭에서 {procs} 이(가) 실행 중입니다. 정말 닫을까요? 탭의 셸이 종료됩니다.",
            "{procs} is running in this tab. Close it anyway? The tab's shells will end.",
        ),
    };
    let mut shown = procs[..procs.len().min(CLOSE_ASK_SHOWN)].join(", ");
    if procs.len() > CLOSE_ASK_SHOWN {
        shown.push_str(" …");
    }
    let own = if locale == Locale::En { en } else { ko };
    json!({
        "t": "plugin_screen", "id": CLOSE_ASK_ID, "kind": "confirm",
        "title": own.replace("{procs}", &shown), "hint": "", "rows": [], "text": "", "note": "",
        "selected": 0, "keys": {"enter": "apply"},
        "i18n": {"title": {"fmt": ko, "args": {"procs": shown}}},
    })
}

impl Ctx<'_> {
    // ── 찾기 ─────────────────────────────────────────────────────────────

    fn client(&mut self, id: ClientId) -> Option<&mut ClientState> {
        self.clients.iter_mut().find(|c| c.id == id)
    }

    fn view(&self, id: ClientId) -> (i32, i32) {
        let c = self.clients.iter().find(|c| c.id == id);
        c.map_or((80, 24), |c| (c.view.cols, c.view.rows))
    }

    /// 그 세션을 보는 첫 클라의 크기. 새 탭은 공유 격자가 아니라 이 크기로 띄운다.
    fn first_size(&self, s: SessionId) -> (i32, i32) {
        let c = self.clients.iter().find(|c| c.session == Some(s));
        c.map_or((80, 24), |c| (c.view.cols, c.view.rows))
    }

    /// 세션의 공유 격자 크기.
    fn shared_size(&self, s: SessionId) -> (i32, i32) {
        let views: Vec<ClientView> =
            self.clients.iter().filter(|c| c.session == Some(s)).map(|c| c.view).collect();
        session_size(&views, self.options.window_size)
    }

    fn watchers(&self, s: SessionId) -> Vec<ClientId> {
        self.clients.iter().filter(|c| c.session == Some(s)).map(|c| c.id).collect()
    }

    fn window(&self, s: SessionId) -> Option<&Window> {
        self.tree.session(s)?.active_window()
    }

    fn active_pane(&self, s: SessionId) -> Option<PaneId> {
        self.window(s).map(Window::active_pane)
    }

    fn active_wid(&self, s: SessionId) -> Option<i64> {
        Some(self.tree.session(s)?.active_tab()?.wid())
    }

    /// 요청이 지금 뜬 팝업의 패널을 가리키는가.
    fn popup_pane(&self, s: SessionId, pane: Option<PaneId>) -> Option<PaneId> {
        let p = self.tree.session(s)?.popup.as_ref()?.pane;
        (Some(p) == pane).then_some(p)
    }

    // ── 함께 쓰는 동작 ───────────────────────────────────────────────────

    /// 세션이 있을 때만 고친다.
    fn with(&mut self, s: SessionId, f: impl FnOnce(&mut Session)) -> Outcome {
        if let Some(sess) = self.tree.session_mut(s) {
            f(sess);
        }
        FULL
    }

    fn with_window(&mut self, s: SessionId, f: impl FnOnce(&mut Window)) -> Outcome {
        if let Some(w) = self.tree.session_mut(s).and_then(Session::active_window_mut) {
            f(w);
        }
        FULL
    }

    fn save_options(&mut self) {
        self.host.save_options(&self.options.to_json());
    }

    /// 참·거짓 옵션을 고치고 저장한다. 새 값을 돌려준다.
    pub(super) fn flag(&mut self, key: &str, value: Option<bool>) -> bool {
        let now = self.options.set_flag(key, value).unwrap_or_default();
        self.save_options();
        if key == "claude_restore" {
            self.host.claude_restore_changed(now);
        }
        now
    }

    pub(super) fn set_vt_parser(&mut self, v: &Value) {
        if self.options.set_vt_parser(v) {
            self.save_options();
        }
    }

    pub(super) fn set_history_limit(&mut self, v: &Value) {
        if self.options.set_history_limit(v) {
            self.save_options();
        }
    }

    pub(super) fn set_window_size(&mut self, v: &Value) {
        self.options.set_window_size(v);
        self.save_options();
    }

    pub(super) fn set_auto_redraw(&mut self, v: &Value) {
        self.options.set_auto_redraw(v);
        self.save_options();
    }

    /// 새 셸의 시작 디렉터리(정본 `_resolve_start_cwd`).
    fn start_cwd(&mut self, s: SessionId, path: Option<&str>) -> Option<String> {
        let path = args::strip(path.unwrap_or("current"));
        match path.to_lowercase().as_str() {
            "" | "current" | "pane_current_path" => {
                let pane = self.active_pane(s)?;
                self.host.pane_cwd(pane)
            }
            "home" => self.host.home_dir().or_else(|| Some("~".into())),
            _ => Some(self.expand_user(path)),
        }
    }

    /// `~` 와 `~/…` 만 푼다(의도한 차이 — 정본은 `~남의이름` 도 푼다).
    fn expand_user(&self, path: &str) -> String {
        let rest = path.strip_prefix('~');
        let own = |r: &&str| r.is_empty() || r.starts_with('/') || (cfg!(windows) && r.starts_with('\\'));
        match (rest.filter(own), self.host.home_dir()) {
            (Some(rest), Some(home)) => home + rest,
            _ => path.into(),
        }
    }

    pub(super) fn split(&mut self, s: SessionId, o: Orient, path: Option<&str>) -> Result<(), String> {
        let grid = self.shared_size(s);
        let Some((cols, rows)) = self.tree.split_spawn_size(s, o, grid) else { return Ok(()) };
        let cwd = self.start_cwd(s, path);
        let pane =
            self.host.spawn_pane(SpawnReq { cols, rows, cwd, cmd: None, keep_shell: false })?;
        self.tree.split(s, o, Leaf::shell(pane, cols, rows));
        Ok(())
    }

    pub(super) fn new_window(
        &mut self,
        s: SessionId,
        path: Option<&str>,
        cmd: Option<&str>,
    ) -> Result<(), String> {
        let (cols, rows) = self.first_size(s);
        let cwd = self.start_cwd(s, path);
        let cmd = cmd.map(args::strip).filter(|c| !c.is_empty()).map(str::to_string);
        let keep_shell = cmd.is_some();
        let pane = self.host.spawn_pane(SpawnReq { cols, rows, cwd, cmd, keep_shell })?;
        self.tree.new_tab(s, Leaf::shell(pane, cols, rows));
        Ok(())
    }

    pub(super) fn new_session(
        &mut self,
        (cols, rows): (i32, i32),
        name: Option<&str>,
    ) -> Result<SessionId, String> {
        let rows = rows.max(MIN_H);
        let req = SpawnReq { cols, rows, cwd: None, cmd: None, keep_shell: false };
        let pane = self.host.spawn_pane(req)?;
        Ok(self.tree.new_session(name, Leaf::shell(pane, cols, rows)))
    }

    /// 트리에서 빠진 것을 마저 닫고, 사라진 세션의 클라를 옮긴다. 세션이 사라졌으면 true.
    fn settle(&mut self, removed: Option<Removed>, closed: &[PaneId]) -> bool {
        let Some(r) = removed else { return false };
        let rest: Vec<PaneId> = r.panes.into_iter().filter(|p| !closed.contains(p)).collect();
        if let Some(d) = r.dropped {
            for c in self.clients.iter_mut().filter(|c| c.session == Some(d.session)) {
                c.session = d.fallback;
            }
            if !rest.is_empty() {
                self.host.close_panes(&rest, CloseScope::Session(d.name));
            }
            return true;
        }
        if !rest.is_empty() {
            self.host.close_panes(&rest, CloseScope::Pane);
        }
        false
    }

    /// 패널 하나를 닫는다. 재동기는 세션 전체 방송이 한다.
    fn kill_pane(&mut self, s: SessionId, pane: PaneId) {
        self.host.close_panes(&[pane], CloseScope::Pane);
        let removed = self.tree.remove_pane(pane);
        if !self.settle(removed, &[pane]) {
            self.host.broadcast(s);
        }
        if self.tree.is_empty() && self.options.exit_empty && !self.host.restore_emptied() {
            self.host.stop(Stop::Empty);
        }
    }

    /// 활성 탭을 닫고 셸만 끝낸 패널 수를 돌려준다. `whole` 이면 앱과 손자까지 끝낸다.
    pub(super) fn kill_window(&mut self, s: SessionId, whole: bool) -> usize {
        let (Some(wid), Some(panes)) = (self.active_wid(s), self.window(s).map(Window::panes))
        else {
            return 0;
        };
        let scope = if whole { CloseScope::TabTree(wid) } else { CloseScope::Tab(wid) };
        let shell_only = self.host.close_panes(&panes, scope);
        let removed = self.tree.kill_active_tab(s);
        self.settle(removed, &panes);
        if whole { shell_only } else { 0 }
    }

    /// 탭을 닫은 뒤의 재동기(정본 `_after_window_closed`).
    fn after_window_closed(&mut self, client: ClientId, s: SessionId) {
        if self.tree.session(s).is_some() {
            self.host.send_full(client);
        } else if let Some(first) = self.tree.first() {
            if let Some(c) = self.client(client) {
                c.session = Some(first);
            }
            self.host.send_full(client);
        } else if self.options.exit_empty {
            self.host.stop(Stop::Empty);
        }
    }

    fn close_window_now(&mut self, client: ClientId, s: SessionId) {
        let n = self.kill_window(s, true);
        self.after_window_closed(client, s);
        if n > 0 {
            self.host.send(client, warn("msg.close_tab_shell_only", json!({"n": n}), format!(
                "탭을 닫았지만 패널 {n}개는 셸만 끝냈습니다 — \
                 그 안의 앱·자식 프로세스가 남았을 수 있습니다"
            )));
        }
    }

    pub(super) fn kill_session(&mut self, name: &str) {
        let Some(s) = self.tree.by_name(name) else { return };
        let tabs = self.tree.session(s).map_or(&[][..], Session::tabs);
        let panes: Vec<PaneId> = tabs.iter().flat_map(|t| t.window.panes()).collect();
        self.host.close_panes(&panes, CloseScope::Session(name.into()));
        let removed = self.tree.kill_session(s);
        self.settle(removed, &panes);
    }

    /// 셸이 아닌 전경 명령의 이름(정본 `closeask.busy_names`).
    fn busy(&mut self, s: SessionId, panes: &[PaneId]) -> Vec<String> {
        let shells: Vec<PaneId> = panes
            .iter()
            .copied()
            .filter(|p| self.window(s).and_then(|w| w.leaf(*p)).is_some_and(|l| l.content.is_none()))
            .collect();
        let mut out: Vec<String> = Vec::new();
        for p in shells {
            let Some(cmd) = self.host.foreground(p).filter(|c| !c.is_empty()) else { continue };
            if pty::shell::is_shell_name(&cmd) {
                continue;
            }
            let sep = |c: char| c == '/' || (cfg!(windows) && c == '\\');
            let name = cmd.rsplit(sep).next().unwrap_or(&cmd).to_string();
            if !out.contains(&name) {
                out.push(name);
            }
        }
        out
    }

    /// 앱이 도는 것이 있으면 그 클라에게만 확인 판을 보내고 true.
    fn ask_close(
        &mut self,
        client: ClientId,
        s: SessionId,
        msg: &Msg,
        action: &'static str,
        pane: Option<PaneId>,
    ) -> bool {
        let Some(wid) = self.active_wid(s).filter(|_| msg.get("ask") == Some(&Value::Bool(true)))
        else {
            return false;
        };
        let panes = match pane {
            Some(p) => vec![p],
            None => self.window(s).map(Window::panes).unwrap_or_default(),
        };
        let procs = self.busy(s, &panes);
        if procs.is_empty() {
            return false;
        }
        if let Some(c) = self.client(client) {
            c.close_ask = Some(CloseAsk { action, wid, pane });
        }
        self.host.send(client, echo(msg, close_ask_msg(self.locale, action, &procs)));
        true
    }

    fn close_ask_answered(&mut self, client: ClientId, s: SessionId, answer: &str) {
        let Some(ask) = self.client(client).and_then(|c| c.close_ask.take()) else { return };
        if answer != "apply" {
            return;
        }
        let at = self.tree.session(s).and_then(|x| x.index_of_wid(ask.wid));
        if ask.action == "kill_pane" {
            let tab = self.tree.session(s).and_then(|x| x.tab_by_wid(ask.wid));
            match ask.pane.filter(|p| tab.is_some_and(|t| t.window.contains(*p))) {
                Some(p) => self.kill_pane(s, p),
                None => self.host.send_full(client),
            }
            return;
        }
        let Some(at) = at else { return self.host.send_full(client) };
        self.with(s, |x| x.select(at as i64));
        if ask.action == "close_window" {
            self.close_window_now(client, s);
        } else {
            self.kill_window(s, false);
            self.after_window_closed(client, s);
        }
    }

    /// 활성 탭이나 `others` 자리의 탭이 콘텐츠면 알림으로 거절하고 true.
    fn refuse(&mut self, client: ClientId, s: SessionId, others: &[i64]) -> bool {
        let hit = self.tree.session(s).is_some_and(|x| x.content_refused(others));
        if hit {
            let text = "콘텐츠 탭에서는 이 조작을 할 수 없습니다";
            self.host.send(client, warn("msg.content_tab_refused", json!({}), text.into()));
        }
        hit
    }

    fn popup_close(&mut self, s: SessionId) {
        let Some(p) = self.tree.session_mut(s).and_then(|x| x.popup.take()) else { return };
        self.host.close_panes(&[p.pane], CloseScope::Popup);
        self.host.broadcast(s);
    }

    pub fn set_buffer(&mut self, text: String) {
        if !text.is_empty() {
            self.buffers.insert(0, text);
            self.buffers.truncate(BUFFERS_MAX);
        }
    }

    pub(super) fn save_tab_layout(&mut self, s: SessionId, name: &str) -> bool {
        let Some(w) = self.tree.session(s).and_then(Session::active_window) else { return false };
        if name.is_empty() {
            return false;
        }
        let host = &*self.host;
        let node = export_layout_node(w, &mut |p| host.pane_title(p));
        let mut slots = self.host.load_slots();
        slots.insert(name.into(), node);
        self.host.save_slots(&slots);
        true
    }

    pub(super) fn load_tab_layout(&mut self, s: SessionId, name: &str, new_tab: bool) -> bool {
        let slots = self.host.load_slots();
        let Some(spec) = slots.get(name).filter(|v| truthy(v)) else { return false };
        let (cols, rows) = self.first_size(s);
        let host = &mut *self.host;
        let window = match self.tree.build_window(spec, &mut |m| make_leaf(host, m, cols, rows)) {
            Ok(Some(w)) => w,
            Ok(None) => return false,
            Err(built) => {
                self.host.close_panes(&built, CloseScope::Discarded);
                return false;
            }
        };
        if new_tab {
            return self.tree.append_window(s, name, window).is_some();
        }
        let wid = self.active_wid(s);
        match (wid, self.tree.replace_window(s, window)) {
            (Some(wid), Some(old)) => {
                self.host.close_panes(&old, CloseScope::Tab(wid));
                true
            }
            _ => false,
        }
    }

    pub(super) fn rename_window(&mut self, s: SessionId, name: &str) {
        let Some(name) = self.tree.session_mut(s).and_then(|x| x.rename_active(name)) else {
            return;
        };
        if let Some([only]) = self.window(s).map(Window::panes).as_deref() {
            self.host.tab_renamed(*only, &name);
        }
    }

    pub(super) fn stop_server(&mut self) {
        self.host.stop(Stop::Kill);
    }

    pub(super) fn retired_text(&self, notice: &names::Retired) -> &'static str {
        match self.locale {
            Locale::Ko => notice.ko,
            Locale::En => notice.en,
        }
    }

    fn send_retired(&mut self, client: ClientId, notice: &names::Retired) {
        let text = self.retired_text(notice);
        self.host.send(client, json!({
            "t": "notice", "sev": "info", "key": notice.key, "kw": {}, "text": text,
        }));
    }

    fn report(&mut self, what: Report, t: &str) -> Value {
        let mut r = self.host.report(what);
        r.insert("t".into(), t.into());
        Value::Object(r)
    }

    /// 화면 요청을 기능에 넘긴다. 받는 기능이 없으면 말해 준다.
    fn plugin_screen(&mut self, client: ClientId, s: SessionId, req: Value) {
        let name = ["name", "id"].iter().find_map(|k| req[*k].as_str().filter(|n| !n.is_empty()));
        let name = name.unwrap_or_default().to_string();
        if !self.host.plugin_screen(client, s, req) {
            let text = format!("{name}: 이 기능은 화면 스펙을 제공하지 않습니다");
            self.host.send(client, warn("msg.plugin_screen_missing", json!({"name": name}), text));
        }
    }

    /// 이름이 은퇴했으면 안내하고, 상태를 바꾸는 명령이면 그 action 을 실행한다. 둘 다 아니면 None.
    fn name_as_command(
        &mut self,
        client: ClientId,
        s: SessionId,
        name: &str,
        args: &[Value],
    ) -> Option<Res> {
        if let Some(notice) = names::retired(name) {
            self.send_retired(client, notice);
            return Some(Ok(Outcome::Handled));
        }
        let args: Vec<String> = args.iter().map(args::py_str).collect();
        let (action, kw) = names::to_action(name, &args)?;
        Some(self.run(client, s, action, &kw))
    }

    // ── 실행 ─────────────────────────────────────────────────────────────

    /// 표를 보기 전의 갈래(정본 `_handle_cmd` 의 머리).
    fn enter(&mut self, client: ClientId, action: &str, msg: &Msg) -> Res {
        if let Some(name) = REMOTE_FIRST.iter().find(|a| **a == action) {
            return Ok(Outcome::Unimplemented(name));
        }
        let held = self.client(client).and_then(|c| c.session);
        let s = match held.filter(|s| self.tree.session(*s).is_some()) {
            Some(s) => s,
            // `exit_empty` 가 꺼진 서버는 세션 없이도 산다. 새 탭만 세션을 만들어 이어 준다.
            None if action == "new_window" => {
                let s = match self.tree.first() {
                    Some(s) => s,
                    None => self.new_session(self.view(client), None)?,
                };
                if let Some(c) = self.client(client) {
                    c.session = Some(s);
                }
                s
            }
            None => return Ok(Outcome::Ignored),
        };
        let blocks = ["join_pane", "move_pane_to_tab", "move_tab", "move_window", "swap_window"];
        if blocks.contains(&action) {
            // 탭 수를 넘는 번호는 병합된 원격 탭이다.
            let n = self.tree.session(s).map_or(0, |x| x.tabs().len()) as i64;
            let remote = |k: &&str| match msg.get(*k) {
                Some(Value::Bool(b)) => i64::from(*b) >= n,
                Some(Value::Number(v)) if !v.is_f64() => v.as_i64().is_none_or(|v| v >= n),
                _ => false,
            };
            if ["src", "to", "index"].iter().any(remote) {
                let text = "원격 탭으로/원격 탭을 이동할 수 없습니다 — \
                            원격↔로컬 패널/탭은 섞을 수 없습니다(§1.7)";
                self.host.send(client, warn("rnotice.mix_block_move", json!({}), text.into()));
                return Ok(Outcome::Handled);
            }
        }
        self.run(client, s, action, msg)
    }

    /// 표의 핸들러 하나.
    fn run(&mut self, client: ClientId, s: SessionId, action: &str, msg: &Msg) -> Res {
        let Some(row) = table::find(action) else { return Ok(Outcome::Ignored) };
        if UNIMPLEMENTED.contains(&action) {
            return Ok(Outcome::Unimplemented(row.action));
        }
        let value = msg.get("value").unwrap_or(&Value::Null);
        Ok(match action {
            // ── 패널 ──
            "split" => {
                if !self.refuse(client, s, &[]) {
                    self.split(s, orient(msg, Orient::Lr), opt_text(msg, "path")?)?;
                }
                FULL
            }
            "kill_pane" => {
                let Some(pane) = self.active_pane(s) else { return Ok(FULL) };
                if !self.ask_close(client, s, msg, "kill_pane", Some(pane)) {
                    self.kill_pane(s, pane);
                }
                Outcome::Handled
            }
            "select_pane" => {
                let dir = msg.get("dir").and_then(Value::as_str).unwrap_or_default();
                self.with_window(s, |w| w.select_dir(dir))
            }
            "select_pane_id" => {
                let pane = id(msg.get("id"));
                self.with_window(s, |w| {
                    pane.map(|p| w.set_active(p));
                })
            }
            "cycle_pane" => self.with_window(s, Window::cycle),
            "last_pane" => self.with_window(s, Window::toggle_last),
            "set_sync" => self.with_window(s, |w| w.sync = tri(Some(value)).unwrap_or(!w.sync)),
            "set_border_status" => self.with_window(s, |w| {
                w.border_status = tri(Some(value)).unwrap_or(!w.border_status);
            }),
            "set_pane_title" => {
                if let Some(p) = self.active_pane(s) {
                    self.host.set_pane_title(p, &text(msg, "title"));
                }
                FULL
            }
            "respawn_pane" => {
                if !self.refuse(client, s, &[])
                    && let Some(p) = self.active_pane(s)
                {
                    self.host.respawn_pane(p);
                }
                FULL
            }
            // 정본은 틀린 `ratio`·`cells` 를 **쓸 때** 예외를 낸다. 맞는 분할이 없으면 조용히 지나간다.
            "resize" => {
                let ratio = msg.get("ratio").map_or(Some(0.5), args::num);
                let split = id(msg.get("split_id"));
                let Some(w) = self.tree.session_mut(s).and_then(Session::active_window_mut) else {
                    return Ok(FULL);
                };
                if let Some(i) = split.filter(|i| w.has_split(*i)) {
                    w.resize_split(i, ratio.ok_or_else(|| bad("ratio"))?);
                }
                FULL
            }
            "resize_dir" => {
                let cells = msg.get("cells").map_or(Some(3.0), args::num);
                let dir = msg.get("dir").and_then(Value::as_str).unwrap_or_default();
                let Some(w) = self.tree.session_mut(s).and_then(Session::active_window_mut) else {
                    return Ok(FULL);
                };
                if w.resize_dir_moves(dir) {
                    w.resize_dir(dir, cells.ok_or_else(|| bad("cells"))?);
                }
                FULL
            }
            "zoom" => self.with_window(s, Window::toggle_zoom),
            "rotate" => {
                let fwd = msg.get("forward").is_none_or(truthy);
                self.with_window(s, |w| w.rotate(fwd))
            }
            "swap_pane" => {
                if self.refuse(client, s, &[]) {
                    return Ok(FULL);
                }
                let fwd = msg.get("forward").is_none_or(truthy);
                self.with_window(s, |w| w.swap_active(fwd))
            }
            "swap_pane_to" => {
                if self.refuse(client, s, &[]) {
                    return Ok(FULL);
                }
                let (a, b) = (int(msg, "id", -1)?, int(msg, "to_id", -1)?);
                self.with_window(s, |w| {
                    w.swap_ids(a, b);
                })
            }
            "break_pane" => {
                if !self.refuse(client, s, &[]) {
                    self.tree.break_pane(s);
                }
                FULL
            }
            "join_pane" => {
                let src = msg.get("src").filter(|v| !v.is_null());
                let at = match src {
                    Some(v) => int_or(Some(v), -1),
                    None => self.tree.session(s).map_or(-1, |x| {
                        let n = x.tabs().len().max(1) as i64;
                        (x.active_index() as i64 - 1).rem_euclid(n)
                    }),
                };
                if self.refuse(client, s, &[at]) {
                    return Ok(FULL);
                }
                // 정본은 탭이 하나면 `src` 를 읽기 전에 돌아가고, 불리언은 0·1 로 센다.
                let alone = self.tree.session(s).is_none_or(|x| x.tabs().len() < 2);
                let src = match src {
                    Some(_) if alone => return Ok(FULL),
                    Some(Value::Bool(b)) => Some(i64::from(*b)),
                    Some(v) => Some(id(Some(v)).ok_or_else(|| bad("src"))?),
                    None => None,
                };
                self.tree.join_pane(s, src, orient(msg, Orient::Tb));
                FULL
            }
            "move_pane_to_tab" => {
                if self.refuse(client, s, &[int_or(msg.get("to"), -1)]) {
                    return Ok(FULL);
                }
                let (pane, to) = (int(msg, "id", -1)?, int(msg, "to", -1)?);
                self.tree.move_pane_to_tab(s, pane, to);
                FULL
            }
            "select_layout" => {
                let preset = msg.get("preset").map_or(Some("tiled"), Value::as_str);
                self.tree.select_layout(s, preset.unwrap_or_default());
                FULL
            }
            "cycle_layout" => {
                self.tree.cycle_layout(s);
                FULL
            }

            // ── 탭 ──
            "new_window" => {
                self.new_window(s, opt_text(msg, "path")?, opt_text(msg, "cmd")?)?;
                FULL
            }
            "next_window" => self.switch(s, msg, Session::select_next),
            "prev_window" => self.switch(s, msg, Session::select_prev),
            "last_window" => self.switch(s, msg, Session::select_last),
            "select_window" => {
                let at = int(msg, "index", 0)?;
                // 번호를 고르는 사이 탭이 움직였을 수 있어 wid 가 있으면 그것을 믿는다.
                let wid = msg.get("wid").and_then(|w| id(Some(w))).filter(|w| *w != 0);
                let found = wid.is_some_and(|w| {
                    self.tree.session(s).is_some_and(|x| x.index_of_wid(w).is_some())
                });
                if !found && msg.get("index").is_some_and(Value::is_string) {
                    return Err(bad("index"));
                }
                self.switch(s, msg, |x| x.select_wid_or(wid, at))
            }
            "move_window" => {
                let to = int(msg, "index", 0)?;
                self.with(s, |x| x.move_active(to))
            }
            "swap_window" => {
                let to = int(msg, "index", 0)?;
                self.with(s, |x| x.swap_active(to))
            }
            "move_tab" => {
                let (from, to) = (int(msg, "index", 0)?, int(msg, "to", 0)?);
                self.with(s, |x| x.move_tab(from, to))
            }
            "move_current_tab" => {
                let place = text(msg, "where");
                self.with(s, |x| x.move_current(&place))
            }
            "set_pinned" => {
                let (n, active) = self
                    .tree
                    .session(s)
                    .map_or((0, 0), |x| (x.tabs().len() as i64, x.active_index() as i64));
                let at = match msg.get("index") {
                    None | Some(Value::Null) => active,
                    Some(_) => int(msg, "index", 0)?,
                };
                if at >= n {
                    self.host.set_remote_pinned(s, at, tri(msg.get("value")));
                    return Ok(FULL);
                }
                match msg.get("value") {
                    Some(v) => self.with(s, |x| x.set_pinned(at, truthy(v))),
                    None => self.with(s, |x| x.toggle_pin(Some(at))),
                }
            }
            "rename_window" => {
                self.rename_window(s, &stripped(msg, "name"));
                FULL
            }
            "set_auto_rename" => {
                self.with_window(s, |w| w.auto_rename = tri(Some(value)).unwrap_or(!w.auto_rename))
            }
            "set_monitor" => {
                let which = msg.get("which").map_or(Some("activity"), Value::as_str);
                self.with(s, |x| x.set_monitor(which.unwrap_or_default(), tri(Some(value))))
            }
            "kill_window" => {
                if !self.ask_close(client, s, msg, "kill_window", None) {
                    self.kill_window(s, false);
                    self.after_window_closed(client, s);
                }
                Outcome::Handled
            }
            "close_window" => {
                if !self.ask_close(client, s, msg, "close_window", None) {
                    self.close_window_now(client, s);
                }
                Outcome::Handled
            }
            "tab_preview" => {
                self.tab_preview(client, s, msg);
                Outcome::Handled
            }

            // ── 콘텐츠 탭 ──
            "open_content" => {
                self.open_content(client, s, msg);
                FULL
            }
            "request_content" => {
                let pane = int_or(msg.get("pane"), -1);
                let tabs = self.tree.session(s).map_or(&[][..], Session::tabs);
                let leaf = tabs.iter().find_map(|t| t.window.leaf(pane));
                let kind = leaf.and_then(|l| l.content.as_ref()).map(|c| c.kind.clone());
                let data = kind.as_deref().and_then(|k| self.host.content_data(k));
                let reply = json!({"t": "content", "pane": pane, "kind": kind, "data": data});
                self.host.send(client, echo(msg, reply));
                Outcome::Handled
            }

            // ── 세션 ──
            "rename_session" => {
                self.tree.rename_session(s, &stripped(msg, "name"));
                FULL
            }
            "new_session" => {
                let name = stripped(msg, "name");
                let name = Some(name.as_str()).filter(|n| !n.is_empty());
                let new = self.new_session(self.view(client), name)?;
                if let Some(c) = self.client(client) {
                    c.session = Some(new);
                }
                self.host.send_full(client);
                Outcome::Handled
            }
            "switch_session" => {
                let to = self.tree.by_name(&stripped(msg, "name"));
                if let (Some(c), Some(_)) = (self.client(client), to) {
                    c.session = to;
                }
                self.host.send_full(client);
                Outcome::Handled
            }
            "detach_others" => {
                for c in self.watchers(s).into_iter().filter(|c| *c != client) {
                    self.host.send(c, json!({"t": "bye"}));
                }
                Outcome::Handled
            }
            "kill_session" => {
                let name = match msg.get("name").filter(|v| truthy(v)) {
                    Some(v) => args::py_str(v),
                    None => self.tree.session(s).map_or_else(String::new, |x| x.name().into()),
                };
                self.kill_session(&name);
                if !self.tree.is_empty() {
                    self.send_full_all();
                } else if self.options.exit_empty {
                    self.host.stop(Stop::Empty);
                }
                Outcome::Handled
            }
            "kill_server" => {
                self.stop_server();
                Outcome::Handled
            }
            "restart_server" => {
                self.host.restart(false);
                Outcome::Handled
            }

            // ── 버퍼와 글 ──
            "set_buffer" => {
                self.set_buffer(text(msg, "text"));
                Outcome::Handled
            }
            "paste_buffer" => {
                let at = int(msg, "index", 0)?;
                let at = usize::try_from(at).ok().filter(|i| *i < self.buffers.len()).unwrap_or(0);
                if let (Some(p), Some(t)) = (self.active_pane(s), self.buffers.get(at)) {
                    self.host.reset_view(p);
                    self.host.paste(p, t);
                }
                Outcome::Handled
            }
            "paste" => {
                let (body, pane) = (text(msg, "text"), id(msg.get("pane")));
                let to = pane.filter(|_| self.popup_pane(s, pane).is_some()).or(self.active_pane(s));
                if self.host.hold_paste(client, to, &body) || body.is_empty() {
                    return Ok(Outcome::Handled);
                }
                if let Some(p) = self.popup_pane(s, pane) {
                    self.host.paste(p, &body);
                } else if let Some(p) = self.active_pane(s) {
                    self.host.reset_view(p);
                    self.host.paste(p, &body);
                }
                Outcome::Handled
            }
            "request_buffers" => {
                let items: Vec<Value> = self
                    .buffers
                    .iter()
                    .enumerate()
                    .map(|(i, b)| json!({"i": i, "preview": head(first_line(b), 50)}))
                    .collect();
                self.host.send(client, echo(msg, json!({"t": "buffers", "items": items})));
                Outcome::Handled
            }
            "capture_pane" => {
                let history = msg.get("full").is_some_and(truthy);
                let lines =
                    self.active_pane(s).map(|p| self.host.pane_lines(p, history).join("\n"));
                let body = lines.unwrap_or_default().trim_end_matches('\n').to_string();
                let n = body.chars().count();
                self.set_buffer(body);
                self.host.send(client, json!({"t": "captured", "chars": n}));
                Outcome::Handled
            }
            "copy_range" => {
                let at = |k: &str| int_or(msg.get(k), 0);
                let want = id(msg.get("pane"));
                let pane = self.popup_pane(s, want).or_else(|| {
                    let w = self.window(s)?;
                    Some(want.filter(|p| w.contains(*p)).unwrap_or(w.active_pane()))
                });
                let body = pane.map_or_else(String::new, |p| {
                    self.host.extract_range(p, (at("y0"), at("x0")), (at("y1"), at("x1")))
                });
                let body = if body.len() > COPY_MAX { head(&body, COPY_MAX) } else { body };
                self.host.send(client, echo(msg, json!({"t": "selection", "text": body})));
                Outcome::Handled
            }
            "clear_history" => {
                if let Some(p) = self.active_pane(s) {
                    self.host.clear_history(p);
                }
                self.host.send_full(client);
                Outcome::Handled
            }
            "pipe_pane" => {
                if let Some(p) = self.active_pane(s) {
                    self.host.pipe_pane(p, &text(msg, "cmd"));
                }
                Outcome::Handled
            }

            // ── 팝업과 레이아웃 파일 ──
            "popup_open" => {
                self.popup_open(s, msg)?;
                Outcome::Handled
            }
            "popup_close" => {
                self.popup_close(s);
                Outcome::Handled
            }
            "save_layout" => {
                let host = &*self.host;
                let data = self.tree.export_layout(&mut |p| host.pane_title(p));
                let ok = self.host.save_layout(&data);
                self.host.send(client, json!({"t": "captured", "chars": i32::from(ok)}));
                Outcome::Handled
            }
            "restore_layout" => {
                if let Some(data) = self.host.load_layout() {
                    let host = &mut *self.host;
                    let r = self.tree.restore_layout(&data, &mut |m| make_leaf(host, m, 80, 24));
                    if !r.discarded.is_empty() {
                        self.host.close_panes(&r.discarded, CloseScope::Discarded);
                    }
                }
                self.host.send_full(client);
                Outcome::Handled
            }
            "list_layouts" => {
                let mut names: Vec<String> = self.host.load_slots().keys().cloned().collect();
                names.sort();
                self.host.send(client, json!({"t": "layouts", "names": names}));
                Outcome::Handled
            }
            "save_tab_layout" => {
                let ok = self.save_tab_layout(s, &stripped(msg, "name"));
                self.host.send(client, json!({"t": "captured", "chars": i32::from(ok)}));
                Outcome::Handled
            }
            "load_tab_layout" => {
                let new_tab = msg.get("new").is_some_and(truthy);
                if self.load_tab_layout(s, &stripped(msg, "name"), new_tab) {
                    for c in self.watchers(s) {
                        self.host.send_full(c);
                    }
                }
                Outcome::Handled
            }

            // ── 조회 ──
            "request_tree" => {
                let host = &*self.host;
                let reply = self.tree.tree_msg(&mut |p| host.pane_overview(p));
                self.host.send(client, reply);
                Outcome::Handled
            }
            "request_redraw" => {
                let scoped = msg.get("scope").and_then(Value::as_str) == Some("window");
                let panes = self.window(s).filter(|_| scoped).map(Window::panes);
                self.host.redraw(panes.as_deref());
                self.host.send_full(client);
                Outcome::Handled
            }
            "request_version" => {
                let reply = self.report(Report::Version, "version");
                self.host.send(client, reply);
                Outcome::Handled
            }
            "request_restart_check" => {
                let reply = self.report(Report::RestartCheck, "restart_check");
                self.host.send(client, reply);
                Outcome::Handled
            }
            "debug_stats" => {
                let reply = self.report(Report::DebugStats, "debug_stats");
                self.host.send(client, reply);
                Outcome::Handled
            }

            // ── 옵션 ──
            "set_single_border" => self.option("single_border", value),
            "set_coalesce" => self.option("coalesce_repaints", value),
            "set_nest_auto_attach" => self.option("nest_auto_attach", value),
            "set_exit_empty" => self.option("exit_empty", value),
            "set_exit_bang" => self.option("exit_bang", value),
            "set_prompt_history_bar" => self.option("prompt_history_bar", value),
            // 이름 동기화는 은퇴했다(pytmux-1056). 옛 클라의 설정 줄은 안내로 답하고 아무것도 안 바꾼다.
            // 은퇴 요청 표(`names::retired_request`)에도 있지만 응답 방식이 종전 그대로 `FULL` 이라
            // (정본 `servercmd._cmd_set_namesync_auto`) 아래 `HANDLED` 갈래보다 먼저 받는다.
            "set_namesync_auto" => {
                self.send_retired(client, &names::RETIRED_NAMESYNC);
                FULL
            }
            "set_claude_restore" => self.option("claude_restore", value),
            "set_claude_auto_yes" => self.option("claude_auto_yes", value),
            "set_win_mouse_motion" => self.shared_option(s, "win_mouse_motion", value),
            "set_ime_indicator" => self.shared_option(s, "ime_show", value),
            "set_shell_integration" => self.shared_option(s, "shell_integration", value),
            "set_window_size" => {
                self.set_window_size(value);
                for c in self.watchers(s) {
                    self.host.send_full(c);
                }
                FULL
            }
            "set_history_limit" => {
                self.set_history_limit(value);
                FULL
            }
            "set_vt_parser" => {
                self.set_vt_parser(value);
                FULL
            }
            "set_claude_auto_redraw" => {
                self.set_auto_redraw(value);
                FULL
            }
            "set_prompt_clear_message" => {
                if self.options.set_prompt_clear_message(&text(msg, "msg")) {
                    self.save_options();
                }
                Outcome::Handled
            }
            "set_ph_max_lines" => {
                self.options.set_ph_lines(msg.get("n").unwrap_or(&Value::Null));
                self.save_and_broadcast(s)
            }
            "set_ime_autoswitch" => {
                self.options.set_autoswitch(value);
                self.save_and_broadcast(s)
            }
            "set_ime_autoswitch_mode" => {
                self.options.ime_autoswitch_mode = if *value == true { "on" } else { "off" };
                self.save_and_broadcast(s)
            }

            // ── 기능 ──
            "set_prompt_clear" => {
                if let Some(p) = self.active_pane(s) {
                    self.host.set_prompt_clear(p, tri(Some(value)));
                }
                FULL
            }
            "plugin_overlay" => {
                self.plugin_overlay(client, msg);
                Outcome::Handled
            }
            "client_fact" => {
                self.client_fact(client, msg);
                Outcome::Handled
            }
            "plugin_overlay_action" => {
                self.plugin_overlay_action(client, s, msg);
                Outcome::Handled
            }
            "set_capture" => {
                self.send_retired(client, &names::RETIRED_REC);
                FULL
            }
            // 은퇴한 파일 관리자의 옛 요청(pytmux-1057). 안내만 한다 — 실린 경로는 읽지 않고 디스크도
            // 건드리지 않는다. 옛 `mdir_*` 꼴로 답하지 않는다(정본 `servercmd._retired_request`).
            // 은퇴한 이름 동기화의 규칙 편집기(`namesync_get`·`namesync_set` · pytmux-1056)도 이 길이다 —
            // 규칙을 읽어 주지도 저장하지도 않는다(저장해 둔 규칙은 `opts.json` 에 그대로 있다).
            a if names::retired_request(a).is_some() => {
                if let Some(notice) = names::retired_request(a) {
                    self.send_retired(client, notice);
                }
                Outcome::Handled
            }
            "plugin_cmd" | "plugin_open" => {
                let open = action == "plugin_open";
                let name = text(msg, "name");
                let all = msg.get("args").and_then(Value::as_array).cloned().unwrap_or_default();
                let args: Vec<Value> = all.iter().filter(|a| **a != "").cloned().collect();
                match self.name_as_command(client, s, &name, &args) {
                    Some(done) => match done? {
                        Outcome::Full { .. } if open => self.host.send_full(client),
                        done => return Ok(done),
                    },
                    None => {
                        let args = if open { all } else { args };
                        let req = json!({"do": "open", "name": name, "args": args});
                        self.plugin_screen(client, s, req);
                    }
                }
                Outcome::Handled
            }
            "plugin_action" => {
                let answer = text(msg, "do");
                let id = msg.get("id").and_then(Value::as_str);
                if id == Some(CLOSE_ASK_ID) {
                    self.close_ask_answered(client, s, &answer);
                } else if let Some(notice) = id.and_then(names::retired_screen) {
                    // 은퇴한 기능의 판에서 온 키(pytmux-1057 · 1056) — 은퇴 전 판 클라가 그 판을 띄운 채 붙었다.
                    // 안내로 답하고 그 판을 걷는다. 실린 `do`·`input` 은 읽지 않는다.
                    self.send_retired(client, notice);
                    self.host.send(client, json!({"t": "plugin_screen_close", "id": id}));
                } else {
                    self.plugin_screen(client, s, json!({
                        "id": text(msg, "id"), "do": answer,
                        "row": msg.get("row"), "input": msg.get("input"),
                    }));
                }
                Outcome::Handled
            }
            // 코어가 이 표보다 먼저 받는다(`core::featwire`). 여기 오면 할 일이 없다.
            "ime-fix" => Outcome::Handled,
            a if super::CORE_ACTIONS.contains(&a) => {
                self.host.feature_cmd(client, row.action, msg);
                match row.disposition {
                    // 검색은 딴 스레드에서 끝나므로 재동기도 코어가 그때 한다.
                    Disposition::Full if a != "search" => FULL,
                    _ => Outcome::Handled,
                }
            }
            // 표에 줄이 있는데 여기도 `UNIMPLEMENTED` 에도 없다. 시험이 막는다.
            _ => Outcome::Unimplemented(row.action),
        })
    }

    pub(super) fn send_full_all(&mut self) {
        for c in self.clients.iter() {
            self.host.send_full(c.id);
        }
    }

    fn option(&mut self, key: &str, value: &Value) -> Outcome {
        self.flag(key, tri(Some(value)));
        FULL
    }

    /// 같은 세션의 다른 클라도 새 값을 봐야 하는 옵션.
    fn shared_option(&mut self, s: SessionId, key: &str, value: &Value) -> Outcome {
        self.flag(key, tri(Some(value)));
        self.host.broadcast(s);
        FULL
    }

    fn save_and_broadcast(&mut self, s: SessionId) -> Outcome {
        self.save_options();
        self.host.broadcast(s);
        FULL
    }

    /// 탭을 바꾼다. `redraw: true` 로 물었고 정말 바뀌었으면 `switched`.
    fn switch(&mut self, s: SessionId, msg: &Msg, f: impl FnOnce(&mut Session)) -> Outcome {
        let before = self.active_wid(s);
        self.with(s, f);
        let asked = msg.get("redraw") == Some(&Value::Bool(true));
        Outcome::Full { switched: asked && self.active_wid(s) != before }
    }

    fn tab_preview(&mut self, client: ClientId, s: SessionId, msg: &Msg) {
        let (Some(wid), Some(on)) = (
            msg.get("wid").and_then(Value::as_i64),
            msg.get("on").and_then(Value::as_bool),
        ) else {
            return;
        };
        let hidden = self.active_wid(s) != Some(wid)
            && self.tree.session(s).is_some_and(|x| x.index_of_wid(wid).is_some());
        let Some(c) = self.client(client) else { return };
        if !on {
            if c.preview_wid == Some(wid) {
                c.preview_wid = None;
            }
        } else if hidden {
            c.preview_wid = Some(wid);
            self.host.send_tab_preview(client, wid);
        }
    }

    fn open_content(&mut self, client: ClientId, s: SessionId, msg: &Msg) {
        let kind = msg.get("kind").and_then(Value::as_str).unwrap_or_default();
        let known = Some(kind).filter(|k| is_kind(k)).and_then(|k| self.host.content_title(k));
        let Some(title) = known else {
            let kind = head(kind, 32);
            let text = format!("알 수 없는 콘텐츠 종류입니다: {kind}");
            self.host.send(client, warn("msg.content_kind_unknown", json!({"kind": kind}), text));
            return;
        };
        if let Some(at) = self.tree.session(s).and_then(|x| x.content_tab(kind)) {
            self.with(s, |x| x.select(at as i64));
            return;
        }
        let args = msg.get("args").and_then(Value::as_object).cloned().unwrap_or_default();
        let args = bounded_args(args);
        let (cols, rows) = self.first_size(s);
        let (cols, rows) = (cols.max(MIN_W), rows.max(MIN_H));
        let pane = self.host.content_pane(cols, rows, kind, &args);
        let title = Some(sanitize_tab_name(&title)).filter(|t| !t.is_empty());
        let title = title.unwrap_or_else(|| kind.into());
        self.host.set_pane_title(pane, &title);
        let content = crate::tree::Content { kind: kind.into(), args };
        self.tree.new_content_tab(s, &title, Leaf::content(pane, cols, rows, content));
    }

    fn popup_open(&mut self, s: SessionId, msg: &Msg) -> Result<(), String> {
        let cmd = stripped(msg, "cmd");
        if cmd.is_empty() {
            return Ok(());
        }
        // 0 과 null 은 «정하지 않음» 이다(0 은 적힌 대로 남고 크기 셈이 접는다).
        let want = |k: &str| match msg.get(k) {
            Some(v) if truthy(v) => match args::num(v) {
                Some(n) => Ok(Some(n as i32)),
                None => Err(bad(k)),
            },
            v => Ok(v.and_then(args::num).map(|n| n as i32)),
        };
        let (want_w, want_h) = (want("w")?, want("h")?);
        let title = head(opt_text(msg, "title")?.unwrap_or(&cmd), 40);
        self.popup_close(s);
        let (cols, rows) = self.shared_size(s);
        let (cols, rows) = popup_content_size(popup_rect(cols, rows, want_w, want_h));
        let cwd = self.active_pane(s).and_then(|p| self.host.pane_cwd(p));
        let req = SpawnReq { cols, rows, cwd, cmd: Some(cmd.clone()), keep_shell: false };
        let pane = self.host.spawn_pane(req)?;
        self.host.set_pane_title(pane, &title);
        self.with(s, |x| x.popup = Some(Popup { pane, title, cmd, want_w, want_h }));
        self.host.broadcast(s);
        Ok(())
    }

    /// 의도한 차이: 정본은 번호가 아닌 `pane` 도 적어 두지만 그런 패널은 없으므로 버린다.
    fn plugin_overlay(&mut self, client: ClientId, msg: &Msg) {
        let name = msg.get("name").filter(|v| truthy(v)).map_or_else(String::new, args::py_str);
        let on = msg.get("on").is_some_and(truthy);
        let (Some(pane), Some(c)) = (id(msg.get("pane")), self.client(client)) else { return };
        if name.is_empty() {
            return;
        }
        let panes = c.overlays.entry(name.clone()).or_default();
        if on {
            // 켤 때마다 빈 상태로 시작한다(달력이면 이번 달).
            panes.insert(pane, json!({}));
        } else {
            panes.remove(&pane);
        }
        if panes.is_empty() {
            c.overlays.remove(&name);
        }
        c.cells_dirty = true;
    }

    fn client_fact(&mut self, client: ClientId, msg: &Msg) {
        let name = msg.get("name").filter(|v| truthy(v)).map_or_else(String::new, args::py_str);
        let Some(c) = self.client(client).filter(|_| !name.is_empty()) else { return };
        match msg.get("value") {
            None | Some(Value::Null) => c.facts.remove(&name),
            Some(v) if v == "" => c.facts.remove(&name),
            Some(v) => c.facts.insert(name, head(&args::py_str(v), 32)),
        };
        c.cells_dirty = true;
    }

    fn plugin_overlay_action(&mut self, client: ClientId, s: SessionId, msg: &Msg) {
        let name = msg.get("name").filter(|v| truthy(v)).map_or_else(String::new, args::py_str);
        let Some(pane) = id(msg.get("pane")) else { return };
        let action = msg.get("do").unwrap_or(&Value::Null);
        let Some(c) = self.clients.iter_mut().find(|c| c.id == client) else { return };
        // 꺼진 오버레이에 늦게 온 클릭은 버린다.
        let Some(state) = c.overlays.get_mut(&name).and_then(|p| p.get_mut(&pane)) else { return };
        self.host.overlay_action(s, &name, pane, action, state);
        c.cells_dirty = true;
    }
}

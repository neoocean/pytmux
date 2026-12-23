//! 원격 페더레이션을 코어에 잇는다: 링크의 사건, 클라의 원격 보기, 재연결과 승격의 때.
//!
//! 규칙은 `crate::remote` 에 있고, 바깥(ssh·소켓)은 `crate::remote::session` 의 스레드가 만진다. 원격
//! 화면은 여기를 지나지 않는다. 누가 보는지를 `crate::remote::relay` 에 적어 두면 링크의 스레드가 바로
//! 보낸다. 여기는 기다리지 않는다. 정본의 `remote_attach` 는 붙을 때까지 그 클라의 다음 메시지를 안 읽지만 이 서버는
//! 읽는다(의도한 차이).

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{Map, Value, json};

use super::state::{Core, Event};
use crate::cmd::ClientId;
use crate::pipeline::lock;
use crate::remote::child::Dial;
use crate::remote::notice;
use crate::remote::relay::{Memo, Relay, Seat};
use crate::remote::session::{self, Greeting, LinkEvent, Ticket, Uplink};
use crate::remote::transport::FIRST_STATUS_TIMEOUT;
use crate::remote::{
    Backoff, Federation, LinkEnd, LinkSpec, NestEvent, NestPane, NestTarget, PushScope,
    PushStep, RemoteError, Route, TabDetach, Upstream, nest, nest_target, route, route_command, sshwrap,
};
use crate::tree::{PaneId, SessionId};

/// 네이티브 이슈 폼의 표식. 이 서버와 그 클라 사이의 것이라 상류의 값을 넘기지 않는다.
const ISSUE_FOCUS: [&str; 2] = ["_issue_focus_v1", "__pytmux_issue_focus_v1"];

/// 왜 붙나. 결과를 누구에게 어떻게 알리는지가 갈린다.
#[derive(Debug, Clone)]
enum Why {
    Attach { client: ClientId, target: String },
    NewWindow { client: ClientId, target: String },
    Reconnect,
    Nest { target: String },
    /// 재시작 앞의 링크를 되살린다. 값은 저장본 한 줄이다.
    Restore(Value),
}

/// 연결 하나. 열리는 중이면 `serial` 이 없다.
struct Line {
    id: u64,
    up: Arc<Uplink>,
    relay: Arc<Relay>,
    spec: LinkSpec,
    host: String,
    session: SessionId,
    serial: Option<u64>,
    why: Why,
}

/// 첫 status 를 기다리는 일.
struct Wait {
    host: String,
    until: f64,
    session: SessionId,
    why: Why,
}

/// 끊긴 링크의 재연결.
struct Retry {
    spec: LinkSpec,
    session: SessionId,
    backoff: Backoff,
    /// 다음 시도의 때. 시도하는 중이면 없다.
    at: Option<f64>,
    err: Option<RemoteError>,
}

/// 클라의 복사 순번. 글이 늦게 나온 복사가 그 뒤에 요청한 복사를 덮지 않게 한다. 상류의 회신은
/// [`Memo`] 가 따로 거른다.
#[derive(Default)]
struct Copies {
    asked: u64,
    sent: u64,
}

impl Copies {
    fn ask(&mut self) -> u64 {
        self.asked += 1;
        self.asked
    }

    /// 상류에 요청했다. 회신은 링크의 스레드가 바로 보내 언제 나갔는지 여기서 모른다. 그래서 정본과
    /// 달리 요청할 때 나간 것으로 친다. 회신이 비어 와도 앞서 요청한 복사는 안 나간다.
    fn ask_upstream(&mut self) {
        self.sent = self.ask();
    }

    /// 보낼 것. 더 나중에 요청한 복사가 이미 나갔으면 글을 비우거나 안 보낸다.
    fn admit(&mut self, mut msg: Value, order: Option<u64>) -> Option<Value> {
        let full = |k: &str| msg[k].as_str().is_some_and(|s| !s.is_empty());
        if !full("text") && !full("data") {
            return Some(msg);
        }
        let order = order.unwrap_or_else(|| self.ask());
        if order >= self.sent {
            self.sent = order;
            return Some(msg);
        }
        // 클라는 물은 만큼 선택 회신을 기다린다. 글만 비운다.
        (msg["t"] == "selection").then(|| {
            msg["text"] = "".into();
            msg
        })
    }
}

/// 클라 하나의 원격 쪽 상태.
#[derive(Default)]
struct Viewer {
    /// 보고 있는 상류의 이름.
    host: Option<String>,
    /// 그 상류의 화면을 받는 자리.
    relay: Option<Arc<Relay>>,
    memo: Arc<Mutex<Memo>>,
    copies: Copies,
}

#[derive(Default)]
pub struct Remotes {
    pub(super) fed: Federation,
    lines: Vec<Line>,
    next_line: u64,
    waits: Vec<Wait>,
    retries: HashMap<String, Retry>,
    /// 미뤄 둔 status 방송: (때, 상류, 연결 번호).
    pushes: Vec<(f64, String, u64)>,
    viewers: HashMap<ClientId, Viewer>,
    nests: HashMap<PaneId, NestPane>,
    /// 자식 ssh 를 찾는 중인 패널.
    probing: HashSet<PaneId>,
    /// ssh 래퍼의 토큰. 처음 쓸 때 읽는다.
    wrap_token: Option<String>,
    /// 다 쓴 표. 이번 바퀴가 끝나면 돌려준다 — 상류가 쏟아부어도 한 바퀴에 하나만 처리한다.
    spent: Vec<Ticket>,
}

impl Remotes {
    /// 그 클라가 원격 탭을 보고 있다.
    pub fn viewing(&self, id: ClientId) -> bool {
        self.view(id).is_some()
    }

    fn view(&self, id: ClientId) -> Option<&str> {
        self.viewers.get(&id)?.host.as_deref()
    }

    fn viewer(&mut self, id: ClientId) -> &mut Viewer {
        self.viewers.entry(id).or_default()
    }

    pub fn forget(&mut self, id: ClientId) {
        if let Some(r) = self.viewers.remove(&id).and_then(|v| v.relay) {
            r.leave(id.0);
        }
    }

    /// 모두의 원격 화면을 멈춘다. 서버를 바꾸기 직전에 부른다.
    pub fn hush(&self) {
        self.lines.iter().for_each(|l| l.relay.close());
    }

    /// (붙은 링크, 재연결 중인 호스트).
    pub fn counts(&self) -> (usize, usize) {
        (self.fed.links().len(), self.retries.len())
    }

    /// 재시작 파일의 `remotes`.
    pub fn to_saved(&self) -> Vec<Value> {
        self.fed.to_saved()
    }

    pub fn deadline(&self) -> Option<f64> {
        let waits = self.waits.iter().map(|w| w.until);
        let retries = self.retries.values().filter_map(|r| r.at);
        waits.chain(retries).chain(self.pushes.iter().map(|p| p.0)).reduce(f64::min)
    }

    /// 서버가 내려간다. ssh 가 남지 않게 끊는다.
    pub fn shutdown(&mut self) {
        self.cut(|_| true);
        *self = Self::default();
    }

    /// 지금 붙어 있는 그 상류의 중계.
    fn relay_of(&self, host: &str) -> Option<Arc<Relay>> {
        let serial = self.fed.link(host)?.serial;
        self.lines.iter().find(|l| l.serial == Some(serial)).map(|l| l.relay.clone())
    }

    /// 상류로 보낸다. 링크가 없으면 거짓이다.
    pub(super) fn send_up(&self, host: &str, msg: &Value) -> bool {
        let Some(serial) = self.fed.link(host).map(|l| l.serial) else { return false };
        self.lines.iter().find(|l| l.serial == Some(serial)).map(|l| l.up.send(msg)).is_some()
    }

    /// 조건에 맞는 연결을 끊고 잊는다. 뒤에 오는 그 연결의 사건은 버려진다.
    fn cut(&mut self, which: impl Fn(&Line) -> bool) {
        self.lines.retain(|l| {
            let cut = which(l);
            if cut {
                l.up.close();
                l.relay.close();
            }
            !cut
        });
    }

    fn cancel_retry(&mut self, host: &str) {
        self.retries.remove(host);
        self.waits.retain(|w| !(w.host == host && matches!(w.why, Why::Reconnect)));
        self.cut(|l| l.host == host && l.serial.is_none() && matches!(l.why, Why::Reconnect));
    }
}

impl Core {
    // ── 클라에서 온 것 ───────────────────────────────────────────────────

    /// 원격을 보는 클라의 메시지를 상류로 넘긴다. 참이면 로컬에서 할 일이 없다.
    pub(super) fn remote_msg(&mut self, id: ClientId, t: &str, msg: &Map<String, Value>) -> bool {
        let Some(host) = self.remotes.view(id).map(str::to_owned) else { return false };
        // 크기와 포커스는 로컬 세션의 것이기도 하다.
        let done = match t {
            "input" | "scroll" | "img-get" => true,
            "resize" | "focus" => false,
            _ => return false,
        };
        let msg = Value::Object(msg.clone());
        if t == "img-get" {
            let can = self.hub.conn(id).is_some_and(|c| c.has("img"));
            if let Some(m) = Federation::image_request(&msg, id.0).filter(|_| can) {
                self.remotes.send_up(&host, &m);
            }
            return true;
        }
        if self.remotes.send_up(&host, &msg) {
            return done;
        }
        self.set_view(id, None);
        false
    }

    /// 명령의 갈 곳을 정한다. 로컬 명령표로 갈 것만 돌려준다.
    pub(super) fn remote_cmd(
        &mut self,
        id: ClientId,
        msg: &Map<String, Value>,
    ) -> Option<Map<String, Value>> {
        let Some(s) = self.session_of(id) else { return Some(msg.clone()) };
        let tabs = self.local_tabs(s);
        let view = self.remotes.view(id).map(str::to_owned);
        let msg = Value::Object(msg.clone());
        let copy = msg["action"] == "copy_range";
        let routed = route_command(&self.remotes.fed, view.as_deref(), id.0, tabs, msg);
        if routed.leave_view {
            self.set_view(id, None);
        }
        match routed.route {
            Route::Local { msg, .. } => {
                if copy {
                    // 로컬 복사는 이 자리에서 답이 나간다.
                    lock(&self.remotes.viewer(id).memo).copied_here();
                }
                let Value::Object(m) = msg else { return None };
                return Some(m);
            }
            Route::Upstream(msg) => {
                if copy {
                    let v = self.remotes.viewer(id);
                    lock(&v.memo).asked_upstream();
                    v.copies.ask_upstream();
                }
                if let Some(host) = &view {
                    self.remotes.send_up(host, &msg);
                }
            }
            Route::View { host, msg } => {
                self.set_view(id, Some(host.clone()));
                self.remotes.send_up(&host, &msg);
            }
            Route::Notice(n) => self.hub.send_now(id, &n),
            Route::RefuseImeFix(msg) => self.refuse_ime_fix(id, &msg),
            Route::Drop => {
                if routed.leave_view {
                    self.full(id, None);
                }
            }
            Route::Attach(spec) => {
                let target = spec.name().unwrap_or_else(|| "?".into());
                self.remote_open(s, spec, Why::Attach { client: id, target });
            }
            Route::NewWindow(spec) => match spec.name() {
                Some(host) if self.remotes.fed.link(&host).is_some() => self.remote_new_tab(id, &host),
                name => {
                    let target = name.unwrap_or_else(|| "?".into());
                    self.remote_open(s, spec, Why::NewWindow { client: id, target });
                }
            },
            Route::Detach(host) => self.remote_detach(host.as_deref()),
            Route::DetachTab(i) => match self.remotes.fed.detach_tab(tabs, i) {
                TabDetach::NotRemote => {}
                TabDetach::LastTab { host } => self.remote_detach(Some(&host)),
                TabDetach::Hidden { host } => self.leave_host(&host),
            },
        }
        self.after_command();
        self.hub.remotes = self.remotes.counts();
        None
    }

    /// 상류가 한/영 교정을 못 한다. 실려 온 글만 평소 입력으로 넣고 그렇다고 답한다.
    fn refuse_ime_fix(&mut self, id: ClientId, msg: &Value) {
        use base64::Engine as _;
        let text = msg["fallback"].as_str().or(msg["then"].as_str()).unwrap_or_default();
        if !text.is_empty() {
            let data = base64::engine::general_purpose::STANDARD.encode(text);
            if let Value::Object(input) = json!({"t": "input", "pane": msg["pane"], "data": data}) {
                self.on_msg(id, input);
            }
        }
        let mut reply = json!({"t": "ime_fix", "ok": false, "why": "remote", "pane": msg["pane"]});
        for k in ["id", "_req_token"] {
            if let Some(v) = msg.get(k).filter(|v| !v.is_null()) {
                reply[k] = v.clone();
            }
        }
        self.hub.send_now(id, &reply);
    }

    /// 원격 탭의 고정(명령 `pin_tab` 의 원격 쪽).
    pub(super) fn remote_pin(&mut self, s: SessionId, index: i64, value: Option<bool>) {
        let tabs = self.local_tabs(s);
        if self.remotes.fed.set_pinned(tabs, index, value) {
            self.status_everyone();
        }
    }

    /// 복사를 **요청받은** 순번. 글이 늦게 나오는 복사(턴 원문·프롬프트 탐침)가 그 뒤에 요청한
    /// 복사를 덮지 않게, 보낼 때가 아니라 요청받을 때 매긴다.
    pub(super) fn copy_order(&mut self, id: ClientId) -> u64 {
        self.remotes.viewer(id).copies.ask()
    }

    /// 사용자가 시킨 복사 하나를 보낸다. `order` 가 없으면 지금 받은 요청이다.
    pub(super) fn send_copy(&mut self, id: ClientId, msg: Value, order: Option<u64>) {
        let v = self.remotes.viewer(id);
        let before = v.copies.sent;
        let Some(msg) = v.copies.admit(msg, order) else { return };
        if v.copies.sent > before {
            // 이보다 먼저 청한 상류의 회신이 뒤늦게 와도 이것을 덮지 않는다.
            lock(&v.memo).copied_here();
        }
        self.hub.send_now(id, &msg);
    }

    fn set_view(&mut self, id: ClientId, host: Option<String>) {
        // 같은 상류의 다른 탭으로 갈 때는 자리를 그대로 둔다. 비웠다 다시 앉으면 그 틈의 프레임을 잃는다.
        if self.remotes.view(id) != host.as_deref() {
            let relay = host.as_deref().and_then(|h| self.remotes.relay_of(h));
            let v = self.remotes.viewer(id);
            let memo = v.memo.clone();
            if let Some(old) = std::mem::replace(&mut v.relay, relay.clone()) {
                old.leave(id.0);
            }
            if let (Some(r), Some(c)) = (relay, self.hub.conn(id)) {
                r.join(Seat { client: id.0, writer: c.writer.clone(), caps: c.caps.clone(), memo });
            }
        }
        self.remotes.viewer(id).host = host;
        // 시계와 달력은 로컬 화면의 것이다. 들어갈 때 지우고 나올 때 다시 그린다.
        if let Some(c) = self.clients.iter_mut().find(|c| c.id == id) {
            c.cells_dirty = true;
        }
        self.cadence.poke(self.hub.core.now());
    }

    fn remote_new_tab(&mut self, id: ClientId, host: &str) {
        self.set_view(id, Some(host.to_owned()));
        self.remotes.send_up(host, &route::new_window_msg());
    }

    // ── 붙이고 떼기 ──────────────────────────────────────────────────────

    fn remote_open(&mut self, s: SessionId, spec: LinkSpec, why: Why) {
        let own = [self.hub.endpoint.as_str(), self.hub.paths.spec.as_str()];
        let host = spec.name().unwrap_or_default();
        if spec.is_self(&own) {
            return self.remote_failed(s, &host, why, RemoteError::self_attach());
        }
        // 같은 이름의 옛 링크는 새것이 붙기 전에 내린다.
        self.remote_drop(&host, false);
        if !matches!(why, Why::Reconnect) {
            self.remotes.cancel_retry(&host);
        }
        let (cols, rows) = self.size_of(s);
        let side = |n: i32| u16::try_from(n).unwrap_or(u16::MAX);
        let hello = Greeting {
            cols: side(cols),
            rows: side(rows),
            ambiguous_wide: self.hub.ambig_wide,
            cell_px: self.hub.cell_px,
        };
        let dial = Dial {
            spec: spec.clone(),
            allow: self.options.remote_allowed_hosts.clone(),
            own_token: self.hub.paths.token(),
        };
        self.remotes.next_line += 1;
        let id = self.remotes.next_line;
        let (up, relay) = (Arc::<Uplink>::default(), Arc::<Relay>::default());
        let core = self.hub.core.clone();
        let tell = move |e| core.send(Event::Remote(id, e));
        match session::start(&id.to_string(), dial, hello, up.clone(), relay.clone(), tell) {
            Ok(()) => {
                self.remotes.lines.push(Line { id, up, relay, spec, host, session: s, serial: None, why });
            }
            Err(e) => self.remote_failed(s, &host, why, RemoteError::plain(e.to_string())),
        }
    }

    /// 재시작 파일의 링크에 다시 붙는다. ssh 는 재시작을 견디지 못해 늘 새로 연다.
    pub(super) fn remote_restore(&mut self, saved: &Value) {
        let Some(s) = self.session_ids().first().copied() else { return };
        for v in saved.as_array().into_iter().flatten().filter(|v| v.is_object()) {
            self.remote_open(s, LinkSpec::from_value(v), Why::Restore(v.clone()));
        }
    }

    fn remote_failed(&mut self, s: SessionId, host: &str, why: Why, err: RemoteError) {
        self.hub.core.log(&format!("remote_attach({host})"), &err.to_string());
        match why {
            Why::Attach { client, target } => {
                self.hub.send_now(client, &notice::attach_failed(&target, Some(&err)));
            }
            Why::NewWindow { client, target } => {
                self.hub.send_now(client, &notice::new_tab_failed(&target, Some(&err)));
            }
            Why::Nest { target } => self.tell_session(s, &notice::nest_failed(&target, Some(&err))),
            Why::Reconnect => self.retry_later(host, Some(err)),
            Why::Restore(_) => self.tell_session(s, &notice::restore_failed(host, Some(&err))),
        }
    }

    /// 링크를 내린다. 보던 클라는 로컬 화면으로 돌아온다.
    fn remote_drop(&mut self, host: &str, reconnect: bool) {
        let Some(link) = self.remotes.fed.drop_link(host) else { return };
        let ours = |l: &Line| l.serial == Some(link.serial);
        let session = self.remotes.lines.iter().find(|l| ours(l)).map(|l| l.session);
        self.remotes.cut(ours);
        self.leave_host(host);
        let again = reconnect && !self.remotes.retries.contains_key(host);
        if let Some(session) = session.filter(|_| again) {
            let r = Retry { spec: link.spec, session, backoff: Backoff::default(), at: None, err: None };
            self.remotes.retries.insert(host.to_owned(), r);
            self.retry_later(host, None);
        }
    }

    /// 사용자가 끊었다. 붙는 중이던 것과 재연결도 그만둔다.
    fn remote_detach(&mut self, host: Option<&str>) {
        let ours = |h: &str| host.is_none_or(|x| x == h);
        self.remotes.cut(|l| ours(&l.host) && l.serial.is_none());
        self.remotes.waits.retain(|w| !ours(&w.host));
        self.remotes.retries.retain(|h, _| !ours(h));
        for link in self.remotes.fed.detach(host) {
            self.remotes.cut(|l| l.serial == Some(link.serial));
            self.leave_host(&link.host);
        }
    }

    /// 그 상류를 보던 클라를 로컬로 돌리고 모두의 탭바를 고친다.
    fn leave_host(&mut self, host: &str) {
        for id in self.viewers_of(host) {
            self.set_view(id, None);
            self.full(id, None);
        }
        self.status_everyone();
    }

    /// 다음 시도를 잡는다. 다 써 버렸으면 포기했다고 알린다.
    fn retry_later(&mut self, host: &str, err: Option<RemoteError>) {
        let now = self.hub.core.now();
        let Some(r) = self.remotes.retries.get_mut(host) else { return };
        r.err = err.or(r.err.take());
        if let Some(d) = r.backoff.next_delay() {
            r.at = Some(now + d.as_secs_f64());
        } else if let Some(r) = self.remotes.retries.remove(host) {
            let n = notice::reconnect_gave_up(host, Backoff::DELAYS.len(), r.err.as_ref());
            self.tell_session(r.session, &n);
        }
    }

    // ── 링크에서 온 것 ───────────────────────────────────────────────────

    pub(super) fn on_remote(&mut self, id: u64, e: LinkEvent) {
        if let LinkEvent::Unsent(client, e) = e {
            return self.hub.settle_send(ClientId(client), Err(e));
        }
        let Some(at) = self.remotes.lines.iter().position(|l| l.id == id) else { return };
        match e {
            LinkEvent::Unsent(..) => {}
            LinkEvent::Opened(ticket) => {
                self.remote_opened(id);
                self.remotes.spent.push(ticket);
            }
            LinkEvent::Failed(err) => {
                let l = self.remotes.lines.remove(at);
                self.remote_failed(l.session, &l.host, l.why, err);
            }
            LinkEvent::Frame(msg, ticket) => {
                self.remote_frame(at, msg);
                self.remotes.spent.push(ticket);
                return;
            }
            LinkEvent::Ended => {
                let host = self.remotes.lines[at].host.clone();
                self.remote_ended(&host, LinkEnd::Lost);
            }
        }
        self.sync_focus();
        self.hub.remotes = self.remotes.counts();
    }

    fn remote_opened(&mut self, id: u64) {
        let Some(line) = self.remotes.lines.iter().find(|l| l.id == id) else { return };
        let (host, spec, session, why) =
            (line.host.clone(), line.spec.clone(), line.session, line.why.clone());
        // 그 사이 같은 이름으로 먼저 붙은 것이 있으면 내린다.
        self.remote_drop(&host, false);
        let Some(serial) = self.remotes.fed.attach(spec).map(|l| l.serial) else { return };
        if let Some(l) = self.remotes.lines.iter_mut().find(|l| l.id == id) {
            l.serial = Some(serial);
        }
        if let Why::Restore(saved) = &why {
            self.remotes.fed.restore_sticky(saved);
            return self.status_everyone();
        }
        if let Why::NewWindow { client, .. } = why {
            if self.session_of(client).is_some() {
                self.remote_new_tab(client, &host);
            }
            return;
        }
        let until = self.hub.core.now() + FIRST_STATUS_TIMEOUT.as_secs_f64();
        self.remotes.waits.push(Wait { host, until, session, why });
    }

    fn remote_ended(&mut self, host: &str, end: LinkEnd) {
        self.remote_drop(host, end.reconnects());
        self.settle_waits(|w| w.host == host, false);
        self.sync_focus();
        self.hub.remotes = self.remotes.counts();
    }

    fn remote_frame(&mut self, at: usize, msg: Value) {
        let l = &self.remotes.lines[at];
        let (host, session) = (l.host.clone(), l.session);
        let Some(serial) = l.serial else { return };
        match self.remotes.fed.on_frame(&host, serial, msg) {
            Upstream::Ignore => {}
            Upstream::SearchReply(v) => self.on_search_reply(serial, v),
            Upstream::End(end) => self.remote_ended(&host, end),
            Upstream::Status(change) => {
                let now = self.hub.core.now();
                let Some(link) = self.remotes.fed.link_mut(&host) else { return };
                let merged = link.is_merged();
                match link.push.request(Duration::from_secs_f64(now), change.tabs_changed) {
                    PushStep::Now(scope) => self.push_status(&host, scope),
                    PushStep::After(d) => {
                        self.remotes.pushes.push((now + d.as_secs_f64(), host.clone(), serial));
                    }
                    PushStep::Queued => {}
                }
                if change.merged_late {
                    self.tell_session(session, &notice::attach_merged_late(&host));
                }
                if merged {
                    self.settle_waits(|w| w.host == host, true);
                }
            }
        }
    }

    // ── 때 ───────────────────────────────────────────────────────────────

    pub(super) fn remote_timers(&mut self, now: f64) {
        self.remotes.spent.clear();
        if self.remotes.deadline().is_none_or(|t| t > now) {
            return;
        }
        let pushes = std::mem::take(&mut self.remotes.pushes);
        let (due, later): (Vec<_>, Vec<_>) = pushes.into_iter().partition(|p| p.0 <= now);
        self.remotes.pushes = later;
        for (_, host, serial) in due {
            let link = self.remotes.fed.link_mut(&host).filter(|l| l.serial == serial);
            if let Some(scope) = link.and_then(|l| l.push.fire(Duration::from_secs_f64(now))) {
                self.push_status(&host, scope);
            }
        }
        self.settle_waits(|w| w.until <= now, false);
        let mut due = Vec::new();
        for (host, r) in &mut self.remotes.retries {
            if r.at.is_some_and(|t| t <= now) {
                r.at = None;
                due.push((host.clone(), r.session, r.spec.clone()));
            }
        }
        for (host, session, spec) in due {
            if self.tree.session(session).is_some() {
                self.remote_open(session, spec, Why::Reconnect);
            } else {
                self.remotes.retries.remove(&host);
            }
        }
        self.hub.remotes = self.remotes.counts();
    }

    /// 첫 status 를 기다리던 일을 매듭짓는다. `ok` 는 탭이 왔다는 뜻이다.
    fn settle_waits(&mut self, which: impl Fn(&Wait) -> bool, ok: bool) {
        let waits = std::mem::take(&mut self.remotes.waits);
        let (done, rest): (Vec<_>, Vec<_>) = waits.into_iter().partition(which);
        self.remotes.waits = rest;
        for w in done {
            match w.why {
                Why::Attach { client, target } if ok => {
                    self.status_everyone();
                    self.hub.send_now(client, &notice::attach_merged(&target));
                }
                Why::Attach { client, target } => {
                    if let Some(l) = self.remotes.fed.link_mut(&w.host) {
                        l.silent_notified = true;
                    }
                    self.hub.send_now(client, &notice::attach_silent(&target));
                }
                Why::Reconnect if ok => {
                    if let Some(r) = self.remotes.retries.remove(&w.host) {
                        self.status_everyone();
                        let n = notice::reconnected(&w.host, r.backoff.attempt());
                        self.tell_session(w.session, &n);
                    }
                }
                Why::Reconnect => self.retry_later(&w.host, None),
                Why::Nest { target } => self.nest_merged(w.session, &target),
                Why::NewWindow { .. } | Why::Restore(_) => {}
            }
        }
    }

    // ── 보내기 ───────────────────────────────────────────────────────────

    /// 그 클라의 `status`. 원격을 보면 상류가 준 것을 바탕으로 짓고, 어느 쪽이든 원격 탭을 잇는다.
    pub(super) fn status(&mut self, s: SessionId, full: bool, client: ClientId) -> Value {
        let view = self.remotes.view(client).map(str::to_owned);
        let mut local = self.local_status(s, full || view.is_some(), client);
        let Some(tabs) = local["windows"].as_array().map(Vec::as_slice) else { return local };
        if let Some(host) = &view {
            let slim = |t: &Value| -> Value {
                let keep = ["index", "name", "pinned", "bell", "activity", "claude_done"];
                keep.iter().map(|k| ((*k).to_owned(), t[*k].clone())).collect()
            };
            let slim: Vec<Value> = tabs.iter().map(slim).collect();
            if let Some(mut m) = self.remotes.fed.status_for_viewer(host, &local, &slim) {
                if let Some(m) = m.as_object_mut() {
                    m.retain(|k, _| !ISSUE_FOCUS.contains(&k.as_str()));
                    if let Some(v) = local.get(ISSUE_FOCUS[1]).filter(|_| full) {
                        m.insert(ISSUE_FOCUS[1].into(), v.clone());
                    }
                }
                return m;
            }
        }
        let far = self.remotes.fed.tabs(tabs.len(), view.as_deref());
        if let Some(w) = local["windows"].as_array_mut() {
            w.extend(far);
        }
        local
    }

    fn status_everyone(&mut self) {
        for s in self.session_ids() {
            self.status_all(s, false);
        }
    }

    fn push_status(&mut self, host: &str, scope: PushScope) {
        if scope == PushScope::Everyone {
            return self.status_everyone();
        }
        for id in self.viewers_of(host) {
            let Some(s) = self.session_of(id) else { continue };
            let m = self.status(s, false, id);
            self.hub.send_now(id, &m);
        }
    }

    fn tell_session(&mut self, s: SessionId, msg: &Value) {
        for id in self.watchers(s) {
            self.hub.send_now(id, msg);
        }
    }

    /// 붙은 차례대로.
    fn viewers_of(&self, host: &str) -> Vec<ClientId> {
        self.clients.iter().map(|c| c.id).filter(|id| self.remotes.view(*id) == Some(host)).collect()
    }

    pub(super) fn local_tabs(&self, s: SessionId) -> usize {
        self.tree.session(s).map_or(0, |s| s.tabs().len())
    }

    // ── 중첩 승격 ────────────────────────────────────────────────────────

    /// 패널 출력에서 찾은 승격 신호.
    pub(super) fn on_nest(&mut self, pane: PaneId, epoch: u64, events: Vec<NestEvent>) {
        if self.hub.panes.get(&pane).is_none_or(|p| p.io.epoch != epoch) {
            return;
        }
        let panes = &self.hub.panes;
        self.remotes.nests.retain(|p, _| panes.contains_key(p));
        for e in events {
            match e {
                NestEvent::Dest(report) => {
                    let dir = self.hub.paths.base.parent();
                    let r = &mut self.remotes;
                    let token = r
                        .wrap_token
                        .get_or_insert_with(|| dir.map(sshwrap::load_or_create_token).unwrap_or_default());
                    r.nests.entry(pane).or_default().record(&report, token);
                }
                NestEvent::Request(who) => {
                    if !self.options.nest_auto_attach {
                        continue;
                    }
                    if self.remotes.nests.get(&pane).is_some_and(NestPane::has_dest) {
                        self.on_nest_asked(pane, epoch, &who, Vec::new());
                    } else {
                        self.probe_ssh(pane, epoch, who);
                    }
                }
            }
        }
    }

    /// 래퍼의 기록이 없으면 그 셸의 자식 ssh 를 본다. 프로세스 표를 훑는 일이라 딴 스레드가 한다.
    fn probe_ssh(&mut self, pane: PaneId, epoch: u64, who: String) {
        let Some(pid) = self.hub.panes.get(&pane).and_then(|p| p.io.pid()) else { return };
        if !self.remotes.probing.insert(pane) {
            return;
        }
        let core = self.hub.core.clone();
        let run = move || {
            let argvs = pty::proc::ssh_argvs_in_tree(pid).unwrap_or_default();
            core.send(Event::NestAsked { pane, epoch, who, argvs });
        };
        if std::thread::Builder::new().name("nest-probe".into()).spawn(run).is_err() {
            self.remotes.probing.remove(&pane);
        }
    }

    /// 승격 요청을 받아들일지 정하고 붙는다.
    pub(super) fn on_nest_asked(
        &mut self,
        pane: PaneId,
        epoch: u64,
        who: &str,
        argvs: Vec<Vec<String>>,
    ) {
        self.remotes.probing.remove(&pane);
        let Some(io) = self.hub.panes.get(&pane).map(|p| p.io.clone()).filter(|io| io.epoch == epoch) else {
            return;
        };
        let now = Duration::from_secs_f64(self.hub.core.now());
        let Some(ssh) = self.remotes.nests.entry(pane).or_default().request(now, who, || argvs) else {
            return;
        };
        // 팝업은 탭이 없어 승격할 자리도 없다.
        let Some((s, Some(_))) = self.tree.locate(pane) else { return };
        io.write(nest::ACK);
        let target = ssh.dest.clone();
        match nest_target(&self.remotes.fed, ssh) {
            NestTarget::Merged => {}
            NestTarget::Blocked => self.tell_session(s, &notice::nest_blocked(&target)),
            NestTarget::Attach(spec) => self.remote_open(s, spec, Why::Nest { target }),
        }
    }

    /// 승격이 끝났다. 그 세션의 클라들을 원격의 활성 탭으로 **한 번** 데려간다.
    fn nest_merged(&mut self, s: SessionId, target: &str) {
        self.tell_session(s, &notice::nest_merged(target));
        let tabs = self.local_tabs(s);
        let Some(i) = self.remotes.fed.active_tab_index(tabs, target) else { return };
        let Some((link, ri)) = self.remotes.fed.tab_at(tabs, i as i64) else { return };
        let host = link.host.clone();
        for id in self.watchers(s) {
            self.set_view(id, Some(host.clone()));
            self.remotes.send_up(&host, &json!({"t": "cmd", "action": "select_window", "index": ri}));
        }
        self.sync_focus();
        self.status_everyone();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 정본 `test_claude_turns_panel` 의 복사 순번 장면.
    #[test]
    fn a_late_copy_never_replaces_a_newer_one() {
        let turn = json!({"t": "clipboard", "data": "new"});
        let old = json!({"t": "selection", "text": "old"});
        let empty = json!({"t": "selection", "text": ""});
        let mut c = Copies::default();
        let (prompt, order) = (c.ask(), c.ask());
        assert_eq!(c.admit(old.clone(), Some(prompt)), Some(old.clone()));
        assert_eq!(c.admit(turn.clone(), Some(order)), Some(turn.clone()));
        let (prompt, order) = (c.ask(), c.ask());
        assert_eq!(c.admit(turn.clone(), Some(order)), Some(turn.clone()));
        assert_eq!(c.admit(old.clone(), Some(prompt)), Some(empty.clone()));
        // 빈 회신은 순번을 안 쓴다.
        let order = c.ask();
        assert_eq!(c.admit(empty.clone(), None), Some(empty));
        assert_eq!(c.admit(turn.clone(), Some(order)), Some(turn.clone()));
        let late = c.ask();
        assert_eq!(c.admit(old.clone(), None), Some(old), "지금 받은 요청이 가장 나중이다");
        assert_eq!(c.admit(turn, Some(late)), None);
        // 상류에 나중에 청했으면 앞서 요청한 것은 안 나간다.
        let early = c.ask();
        c.ask_upstream();
        assert_eq!(c.admit(json!({"t": "clipboard", "data": "x"}), Some(early)), None);
    }
}

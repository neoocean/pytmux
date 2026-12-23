//! `hello` 가 아닌 첫 프레임: 패널이 누구인지 묻기, 이슈를 맡은 실행의 등록, 「창으로 가기」.
//! 정본 `serverio.handle_client` 의 `pane_lookup` 갈래와 `issue_focus.focus_verified_target`.
//!
//! 등록은 연결 스레드가 [`Issue`] 에서 끝낸다. 코어는 «그 패널이 지금 어디 있나» 만 답한다.

use std::path::PathBuf;
use std::sync::mpsc::{Sender, SyncSender, sync_channel};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value, json};

use super::claude_exact::helper_answer;
use super::hub::Hub;
use super::state::{Core, CoreHandle, Event};
use crate::cmd::ClientId;
use crate::features::claude::exactedit::{Answer, REQUEST as EXACT};
use crate::features::issue::focus::{self, Target};
use crate::features::issue::key::Key;
use crate::features::issue::runs::{Creds, PaneInfo, Runs, World, call_helper, result};
use crate::features::issue::who::{self, Who};
use crate::features::issue::{CONTEXT, Issue, LIFECYCLE, remote};
use crate::ipc::{PeerInfo, StateEnv};
use crate::tree::{PaneId, SessionId};

/// 코어의 답을 기다리는 상한.
pub(super) const CORE_WAIT: Duration = Duration::from_secs(20);

pub enum Ask {
    /// 그 키의 패널이 지금 어디 있나.
    Pane {
        pane_ref: String,
        reply: SyncSender<Option<PaneInfo>>,
    },
    /// 증명을 지난 「창으로 가기」.
    Focus {
        target: Box<Target>,
        reply: SyncSender<Value>,
    },
    /// 실행이 아직 사는지 쟀다.
    Alive {
        id: String,
        generation: Option<String>,
    },
    /// Claude 의 Ctrl+G 도우미가 묻는다.
    Exact {
        key: String,
        msg: Map<String, Value>,
        reply: SyncSender<Answer>,
    },
    /// 연결 스레드가 지은 회신을 그 클라에 보낸다.
    Tell(ClientId, Value),
}

/// 창의 답을 기다리는 「창으로 가기」 하나.
pub struct Focus {
    id: String,
    session: SessionId,
    client: ClientId,
    target: Target,
    pane: PaneId,
    wid: i64,
    who: Who,
    /// 제안할 때 고른 탭과 패널. 그 사이 사용자가 옮겼으면 그만둔다.
    selection: Option<(i64, PaneId)>,
    /// 제안할 때 원격 탭을 보고 있었나.
    remote: bool,
    phase: Phase,
    /// 서버 시계의 시한과, 창에 알린 유닉스 시한(ms).
    until: f64,
    deadline: i64,
    reply: SyncSender<Value>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Offered,
    Checking,
    Activated,
}

fn random_hex<const N: usize>() -> Option<String> {
    let mut b = [0u8; N];
    getrandom::getrandom(&mut b).ok()?;
    Some(b.iter().map(|x| format!("{x:02x}")).collect())
}

fn unix_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as i64)
}

/// 등록이 코어와 OS 에 묻는 길.
struct Desk {
    core: Sender<Event>,
    script: Option<PathBuf>,
}

impl World for Desk {
    fn call(&self, operation: &str, args: &Value, creds: &Creds) -> Value {
        call_helper(self.script.as_ref(), operation, args, creds)
    }

    fn pane(&self, pane_ref: &str) -> Option<PaneInfo> {
        let (reply, rx) = sync_channel(1);
        self.core
            .send(Event::Special(Ask::Pane {
                pane_ref: pane_ref.into(),
                reply,
            }))
            .ok()?;
        rx.recv_timeout(CORE_WAIT).ok()?
    }

    fn find_run(&self, caller: u32, shell: u32) -> Option<Who> {
        who::find_run(caller, shell)
    }

    fn generation(&self, pid: u32) -> Option<String> {
        who::generation(pid)
    }
}

/// 트래커 도우미. 정본처럼 pytmux 저장소 옆의 `issue/src` 에 있다. 이진은 저장소 안 어디서나 뜬다.
fn helper_script() -> Option<PathBuf> {
    let lib =
        std::env::var_os(crate::features::blocks::launch::ENV_LIB_DIR).filter(|d| !d.is_empty());
    let given = lib.map(PathBuf::from);
    let exe = std::env::current_exe().ok();
    let near = exe
        .iter()
        .flat_map(|e| e.ancestors().skip(1))
        .map(|a| a.join("pytmuxlib"));
    let lib = given.into_iter().chain(near).find(|d| d.is_dir())?;
    let script = lib
        .parent()?
        .parent()?
        .join("issue/src/issuebadgeclaim.mjs");
    script.is_file().then_some(script)
}

/// 설치 키를 읽어 이 서버의 신원을 세운다. 못 읽으면 신원 없이 산다.
pub fn load(core: &CoreHandle, tx: Sender<Event>) -> Option<Issue> {
    let env = StateEnv::from_process_env();
    let key = Key::load(&env)
        .map_err(|e| core.log("issue_pane_context", &e.to_string()))
        .ok()?;
    let device_id = key.device_id();
    let runs = Runs::new(
        &device_id,
        Desk {
            core: tx,
            script: helper_script(),
        },
    );
    Some(Issue {
        key,
        device_id,
        home: env.pytmux_home.map(Into::into),
        runs,
    })
}

// ── 연결 쪽 ──────────────────────────────────────────────────────────────

fn refusal(t: &str) -> Option<Value> {
    Some(match t {
        CONTEXT => json!({"t": t, "context": null}),
        LIFECYCLE => json!({"t": t, "result": result("skipped", "context_unavailable")}),
        EXACT => json!({"t": t, "job": null, "ok": false}),
        _ => return None,
    })
}

/// 설치 키를 증명하지 못한 패널 요청이면 그 답.
pub fn reject(
    core: &CoreHandle,
    t: &str,
    msg: &Map<String, Value>,
    peer: PeerInfo,
) -> Option<Value> {
    let no = refusal(t)?;
    let ok = core.issue().is_some_and(|i| i.authorized(msg, peer.local));
    (!ok).then_some(no)
}

/// 첫 프레임 하나에 답한다. 모르는 것이면 `None` — 답 없이 닫는다.
pub fn answer(
    core: &CoreHandle,
    t: &str,
    msg: &Map<String, Value>,
    peer: PeerInfo,
) -> Option<Value> {
    if t == focus::REQUEST {
        let say = |s: &str| Some(json!({"t": t, "result": s}));
        let Some(issue) = core.issue() else {
            return say("forbidden");
        };
        let target = match focus::read(&issue.key, msg, peer.local) {
            Ok(target) => Box::new(target),
            Err(why) => return say(why),
        };
        let (reply, rx) = sync_channel(1);
        core.send(Event::Special(Ask::Focus { target, reply }));
        return rx
            .recv_timeout(CORE_WAIT)
            .ok()
            .or_else(|| say("unavailable"));
    }
    let no = refusal(t)?;
    let Some((issue, pane)) = core
        .issue()
        .zip(msg.get("pane_ref").and_then(Value::as_str))
    else {
        return Some(no);
    };
    Some(match t {
        CONTEXT => {
            let (reply, rx) = sync_channel(1);
            core.send(Event::Special(Ask::Pane {
                pane_ref: pane.into(),
                reply,
            }));
            let info = rx.recv_timeout(CORE_WAIT).ok().flatten();
            json!({"t": t, "context": info.map(|i| i.context)})
        }
        LIFECYCLE => json!({"t": t, "result": issue.runs.request(pane, msg)}),
        _ => helper_answer(core, pane, msg).unwrap_or(no),
    })
}

/// 창이 보내는 등록·답인가. 다른 상자에서 온 것은 버린다.
pub fn is_gui_command(msg: &Map<String, Value>) -> bool {
    let is = |k: &str, v: &str| msg.get(k).and_then(Value::as_str) == Some(v);
    is("action", "plugin_cmd") && is("name", focus::ACTION)
}

// ── 코어 쪽 ──────────────────────────────────────────────────────────────

impl Hub {
    /// 트래커의 원격 지시를 받는 스레드를 띄운다.
    pub(super) fn listen_focus(&self) {
        let file = std::env::var_os("LOCALAPPDATA").filter(|v| cfg!(windows) && !v.is_empty());
        let Some(file) = file.map(|d| PathBuf::from(d).join("pytmux").join("issue-focus.json")) else { return };
        let (core, boot, mine) = (self.core.clone(), self.boot_id.clone(), self.paths.spec.clone());
        let run = move || {
            let (Some(issue), Ok(base)) = (core.issue(), StateEnv::from_process_env().default_endpoint()) else {
                return;
            };
            let focus = |target: Target, limit| {
                let (reply, rx) = sync_channel(1);
                core.send(Event::Special(Ask::Focus { target: Box::new(target), reply }));
                Some(rx.recv_timeout(limit).ok()?["result"].as_str()?.to_owned())
            };
            remote::run(&file, &base, &mine, (&issue.device_id, &boot), || issue.runs.closing(), focus);
        };
        if let Err(e) = std::thread::Builder::new().name("issue-remote".into()).spawn(run) {
            self.core.log("issue_focus_remote", &e.to_string());
        }
    }

    /// 새 셸의 키를 짓는다. 같은 자리의 앞 셸이 맡은 이슈는 놓는다.
    pub(super) fn new_key(&mut self, pane: PaneId) -> String {
        self.drop_key(pane);
        let key = random_hex::<8>().unwrap_or_default();
        self.keys.insert(pane, key.clone());
        key
    }

    pub(super) fn drop_key(&mut self, pane: PaneId) {
        let Some(k) = self.keys.remove(&pane) else { return };
        self.exact.forget(&k);
        if let Some(i) = self.core.issue() {
            i.runs.pane_closed(&k);
        }
    }
}

impl Core {
    pub(super) fn on_special(&mut self, ask: Ask) {
        match ask {
            Ask::Pane { pane_ref, reply } => {
                let _ = reply.try_send(self.pane_info(&pane_ref));
            }
            Ask::Focus { target, reply } => {
                if let Err(why) = self.offer(*target, &reply) {
                    say(&reply, why);
                }
            }
            Ask::Alive { id, generation } => self.activate(&id, generation),
            Ask::Exact { key, msg, reply } => self.exact_request(&key, &msg, &reply),
            Ask::Tell(id, said) => self.hub.send_now(id, &said),
        }
    }

    /// 탭 안의 패널만 답한다. 팝업에는 자리가 없다.
    fn place(&self, pane_ref: &str) -> Option<(SessionId, i64, PaneId)> {
        let pane = *self.hub.keys.iter().find(|(_, k)| *k == pane_ref)?.0;
        let (s, wid) = self.tree.locate(pane)?;
        Some((s, wid?, pane))
    }

    fn pane_info(&self, pane_ref: &str) -> Option<PaneInfo> {
        let (s, wid, pane) = self.place(pane_ref)?;
        let sess = self.tree.session(s)?;
        let context = json!({
            "device_id": self.hub.core.issue()?.device_id, "server_lifetime_id": self.hub.boot_id,
            "session_ref": sess.name(), "wid": wid, "tab_name": sess.tab_by_wid(wid)?.name,
            "pane_ref": pane_ref,
        });
        Some(PaneInfo {
            context,
            shell: self.hub.panes.get(&pane)?.io.pid(),
        })
    }

    // ── 창으로 가기 ──────────────────────────────────────────────────────

    /// 목표가 아직 그 자리에 있나. 탭 번호는 옮겨졌을 수 있어 패널 키로 찾는다.
    fn resolve(&self, t: &Target) -> Option<(SessionId, i64, PaneId, Who)> {
        let issue = self.hub.core.issue()?;
        if issue.device_id != t.device || self.hub.boot_id != t.boot {
            return None;
        }
        let (r, who) = issue.runs.active(&t.pane_ref)?;
        if r["registrationId"] != t.registration
            || r["gid"] != t.gid
            || who.generation != t.generation
        {
            return None;
        }
        let (s, wid, pane) = self.place(&t.pane_ref)?;
        (self.tree.session(s)?.name() == t.session).then_some((s, wid, pane, who))
    }

    fn selection(&self, s: SessionId) -> Option<(i64, PaneId)> {
        let tab = self.tree.session(s)?.active_tab()?;
        Some((tab.wid(), tab.window.active_pane()))
    }

    fn popup_up(&self, s: SessionId) -> bool {
        self.tree.session(s).is_none_or(|x| x.popup.is_some())
    }

    /// 그 세션을 보는 창 하나에 «받을 수 있나» 를 묻는다.
    fn offer(&mut self, target: Target, reply: &SyncSender<Value>) -> Result<(), &'static str> {
        let (session, wid, pane, who) = self.resolve(&target).ok_or("ended")?;
        if self.popup_up(session) || self.hub.focuses.iter().any(|f| f.session == session) {
            return Err("busy");
        }
        let window = |id: ClientId| {
            self.hub
                .conns
                .iter()
                .any(|x| x.id == id && x.issue_gui && x.writer.is_open())
        };
        let seen = |c: &&crate::cmd::ClientState| c.view.focus_at.max(c.view.last_active);
        let mut best: Option<&crate::cmd::ClientState> = None;
        for c in self
            .clients
            .iter()
            .filter(|c| c.session == Some(session) && window(c.id))
        {
            if best.is_none_or(|b| seen(&c) > seen(&b)) {
                best = Some(c);
            }
        }
        let client = best.ok_or("no_gui")?.id;
        if self.hub.focuses.iter().any(|f| f.client == client) {
            return Err("busy");
        }
        let id = random_hex::<16>().ok_or("unavailable")?;
        let f = Focus {
            id,
            session,
            client,
            target,
            pane,
            wid,
            who,
            selection: self.selection(session),
            remote: self.remotes.viewing(client),
            phase: Phase::Offered,
            until: self.hub.core.now() + focus::TIMEOUT,
            deadline: unix_ms() + (focus::TIMEOUT * 1000.0) as i64,
            reply: reply.clone(),
        };
        let offer = json!({"id": f.id, "phase": "offer", "deadline": f.deadline});
        self.hub.focuses.push(f);
        self.hub
            .send_now(client, &json!({"t": "status", focus::FIELD: offer}));
        Ok(())
    }

    /// 창이 등록했거나 답했다.
    pub(super) fn gui_command(&mut self, id: ClientId, args: Option<&Value>) {
        if self.hub.core.issue().is_none() {
            return;
        }
        let words: Vec<&str> = args
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect();
        match words[..] {
            ["register"] => {
                if let Some(c) = self.hub.conn(id) {
                    c.issue_gui = true;
                }
            }
            [which, word] => {
                let mine = |f: &Focus| f.client == id && f.id == which;
                let Some(at) = self.hub.focuses.iter().position(mine) else {
                    return;
                };
                let f = &mut self.hub.focuses[at];
                match (f.phase, word) {
                    (Phase::Offered, "ready") => {
                        f.phase = Phase::Checking;
                        let (core, id, pid) = (self.hub.core.clone(), f.id.clone(), f.who.pid);
                        let run = move || {
                            let generation = who::generation(pid);
                            core.send(Event::Special(Ask::Alive { id, generation }));
                        };
                        let made = std::thread::Builder::new()
                            .name("issue-alive".into())
                            .spawn(run);
                        if made.is_err() {
                            self.end_focus(at, "ended");
                        }
                    }
                    (Phase::Offered, "busy") => self.end_focus(at, "busy"),
                    (Phase::Activated, "focused" | "foreground_denied") => {
                        let said = if word == "focused" {
                            "focused"
                        } else {
                            "foreground_denied"
                        };
                        let f = &self.hub.focuses[at];
                        let there = self.selection(f.session) == Some((f.wid, f.pane));
                        let ok = there
                            && self.still(f)
                            && !self.remotes.viewing(id)
                            && !self.popup_up(f.session);
                        self.end_focus(at, if ok { said } else { "ended" });
                    }
                    (Phase::Activated, "ended") => self.end_focus(at, "ended"),
                    _ => {}
                }
            }
            _ => {}
        }
    }

    /// 목표도 창도 물을 때 그대로인가.
    fn still(&self, f: &Focus) -> bool {
        let now = self.resolve(&f.target);
        now.is_some_and(|(s, wid, pane, who)| {
            (s, wid, pane) == (f.session, f.wid, f.pane) && who == f.who
        }) && self.session_of(f.client) == Some(f.session)
    }

    /// 창이 받겠다고 했고 실행도 확인했다. 탭과 패널을 고르고 창을 앞으로 부른다.
    fn activate(&mut self, id: &str, generation: Option<String>) {
        let ours = |f: &Focus| f.id == id && f.phase == Phase::Checking;
        let Some(at) = self.hub.focuses.iter().position(ours) else {
            return;
        };
        let f = &self.hub.focuses[at];
        let (s, client, wid, pane) = (f.session, f.client, f.wid, f.pane);
        if self.session_of(client) != Some(s) {
            return self.end_focus(at, "no_gui");
        }
        let fresh = generation.as_ref() == Some(&f.target.generation) && unix_ms() < f.deadline;
        let same = self.selection(s) == f.selection && self.remotes.viewing(client) == f.remote;
        let ok = fresh && self.still(f) && same && !self.popup_up(s);
        if !ok
            || !self
                .tree
                .session_mut(s)
                .is_some_and(|x| x.select_tab_pane(wid, pane))
        {
            return self.end_focus(at, "ended");
        }
        if self.remotes.viewing(client) {
            // 로컬 탭을 고르는 명령의 길 안내를 빌려 원격 보기만 푼다. 탭은 위에서 골랐다.
            let back = json!({"action": "select_window", "index": 0});
            let _ = back.as_object().and_then(|m| self.remote_cmd(client, m));
        }
        self.full_all(s);
        self.sync_focus();
        let name = self.tree.session(s).map(|x| x.name().to_owned());
        let f = &mut self.hub.focuses[at];
        f.phase = Phase::Activated;
        let frame = json!({
            "id": f.id, "phase": "activate", "deadline": f.deadline, "boot": self.hub.boot_id,
            "session": name, "wid": wid, "pane": pane,
        });
        self.hub
            .send_now(client, &json!({"t": "status", focus::FIELD: frame}));
    }

    fn end_focus(&mut self, at: usize, word: &str) {
        say(&self.hub.focuses.remove(at).reply, word);
    }

    pub(super) fn focus_gone(&mut self, client: ClientId) {
        while let Some(at) = self.hub.focuses.iter().position(|f| f.client == client) {
            let activated = self.hub.focuses[at].phase == Phase::Activated;
            self.end_focus(at, if activated { "unavailable" } else { "no_gui" });
        }
    }

    pub(super) fn focus_due(&self) -> Option<f64> {
        self.hub
            .focuses
            .iter()
            .map(|f| f.until)
            .min_by(f64::total_cmp)
    }

    pub(super) fn expire_focuses(&mut self, now: f64) {
        while let Some(at) = self.hub.focuses.iter().position(|f| f.until <= now) {
            self.end_focus(at, "unavailable");
        }
    }
}

fn say(reply: &SyncSender<Value>, word: &str) {
    let _ = reply.try_send(json!({"t": focus::REQUEST, "result": word}));
}

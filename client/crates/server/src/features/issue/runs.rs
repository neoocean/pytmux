//! 이슈를 맡은 실행의 등록과 갱신. 정본 `issue_registration.py`.
//!
//! 트래커와의 통신은 `node` 도우미가 한다. 토큰은 그 표준 입력으로만 가고 로그·인자·오류 글에 안 싣는다.
//! 부르는 일은 늘 딴 스레드에서 하고, 잠금은 표를 고치는 동안만 쥔다.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value, json};

use super::who::Who;
use crate::pipeline::lock;

const RENEW: f64 = 30.0;
const RETRY: f64 = 5.0;
const LEASE: f64 = 120.0;
/// 도우미 한 번의 상한, 요청이 결과를 기다리는 상한, 내려갈 때 기다리는 상한.
const CALL_LIMIT: Duration = Duration::from_secs(9);
const REPLY_LIMIT: Duration = Duration::from_secs(3);
const CLOSE_LIMIT: Duration = Duration::from_secs(3);

/// 코어가 아는 패널 한 칸.
#[derive(Clone, Debug)]
pub struct PaneInfo {
    /// `{device_id, server_lifetime_id, session_ref, wid, tab_name, pane_ref}`
    pub context: Value,
    /// 셸의 pid. 뜨는 중이면 없다.
    pub shell: Option<u32>,
}

/// 등록이 바깥에 묻는 것.
pub trait World: Send + Sync + 'static {
    /// 트래커 도우미를 부른다.
    fn call(&self, operation: &str, args: &Value, creds: &Creds) -> Value;
    fn pane(&self, pane_ref: &str) -> Option<PaneInfo>;
    fn find_run(&self, caller: u32, shell: u32) -> Option<Who>;
    fn generation(&self, pid: u32) -> Option<String>;
    /// 유닉스 시각(초).
    fn now(&self) -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0.0, |d| d.as_secs_f64())
    }
}

#[derive(Clone, PartialEq, Eq)]
pub struct Creds {
    pub token: String,
    pub base: Option<String>,
}

pub fn result(act: &str, code: &str) -> Value {
    json!({"act": act, "code": code})
}

struct Lease {
    id: u64,
    registration: Value,
    creds: Creds,
    expires: f64,
    next: f64,
}

struct Pending {
    id: u64,
    args: Value,
    creds: Creds,
    deadline: f64,
    next: f64,
    task: Arc<Task>,
    /// 답이 오면 곧바로 놓는다(맡은 실행이 그 사이 끝났다).
    release: bool,
}

struct Run {
    id: u64,
    who: Who,
    lease: Option<Lease>,
    pending: Option<Pending>,
}

/// 도는 부름 하나. 끝나면 값이 선다.
#[derive(Default)]
struct Task {
    done: Mutex<Option<Value>>,
    changed: Condvar,
}

impl Task {
    fn running(&self) -> bool {
        lock(&self.done).is_none()
    }

    fn reply(&self) -> Value {
        let wait = self
            .changed
            .wait_timeout_while(lock(&self.done), REPLY_LIMIT, |d| d.is_none());
        let (done, _) = wait.unwrap_or_else(std::sync::PoisonError::into_inner);
        done.clone()
            .unwrap_or_else(|| result("pending", "request_pending"))
    }
}

#[derive(Default)]
struct State {
    runs: HashMap<String, Run>,
    seq: u64,
    tasks: usize,
    closing: bool,
    /// 갱신 스레드가 돈다. 맡은 것이 없으면 그 스레드도 없다.
    sweeping: bool,
}

struct Inner {
    device: String,
    world: Box<dyn World>,
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Clone)]
pub struct Runs(Arc<Inner>);

/// 놓을 때 부를 것.
struct Release {
    args: Value,
    creds: Creds,
}

impl State {
    fn next(&mut self) -> u64 {
        self.seq += 1;
        self.seq
    }

    fn run(&mut self, pane: &str, id: u64) -> Option<&mut Run> {
        self.runs.get_mut(pane).filter(|r| r.id == id)
    }
}

impl Inner {
    fn target(&self, generation: &str, l: &Lease) -> Value {
        json!({
            "gid": l.registration["gid"], "registrationId": l.registration["registrationId"],
            "deviceId": self.device, "generation": generation,
        })
    }

    fn release_of(&self, generation: &str, l: &Lease) -> Release {
        Release {
            args: self.target(generation, l),
            creds: l.creds.clone(),
        }
    }

    fn release(&self, r: &Release) -> Value {
        self.world.call("release", &r.args, &r.creds)
    }

    /// 답에서 임대를 읽는다. 늦은 답과 시계 차이는 수명을 줄이기만 한다.
    fn lease(
        &self,
        id: u64,
        reply: &Value,
        creds: &Creds,
        sent: f64,
        gid: &Value,
        known: Option<&Value>,
    ) -> Option<Lease> {
        let r = reply.get("registration")?;
        let ended = r.get("endedAt").is_some_and(crate::cmd::args::truthy);
        let rid = r.get("registrationId").filter(|v| v.is_string())?;
        if r.get("gid") != Some(gid) || ended || known.is_some_and(|k| k != rid) {
            return None;
        }
        let at = chrono::DateTime::parse_from_rfc3339(r.get("expiresAt")?.as_str()?).ok()?;
        let expires = (at.timestamp_millis() as f64 / 1000.0).min(sent + LEASE);
        (expires > self.world.now()).then(|| Lease {
            id,
            registration: r.clone(),
            creds: creds.clone(),
            expires,
            next: sent + RENEW,
        })
    }

    fn active<'a>(&self, run: &'a Run) -> Option<&'a Lease> {
        let l = run.lease.as_ref().filter(|_| run.pending.is_none())?;
        (l.expires > self.world.now()).then_some(l)
    }

    fn register(&self, pane: &str, run_id: u64, pending_id: u64) -> Value {
        let (args, creds, generation, lease_id) = {
            let mut s = lock(&self.state);
            let id = s.next();
            let Some(r) = s.run(pane, run_id) else {
                return result("skipped", "inactive");
            };
            let Some(p) = r.pending.as_ref().filter(|p| p.id == pending_id) else {
                return result("skipped", "inactive");
            };
            (
                p.args.clone(),
                p.creds.clone(),
                r.who.generation.clone(),
                id,
            )
        };
        let sent = self.world.now();
        let reply = self.world.call("register", &args, &creds);
        let lease = self.lease(lease_id, &reply, &creds, sent, &args["gid"], None);
        let act = reply["act"].as_str().unwrap_or_default();

        let mut s = lock(&self.state);
        let mine = |r: &&mut Run| r.pending.as_ref().is_some_and(|p| p.id == pending_id);
        let Some(run) = s.run(pane, run_id).filter(mine) else {
            drop(s);
            // 기다리는 사이 패널이 닫혔다. 뒤늦게 선 등록을 남기지 않는다.
            if let Some(l) = lease {
                self.release(&self.release_of(&generation, &l));
            }
            return result("skipped", "inactive");
        };
        let registered = act == "registered";
        if let Some(l) = lease.filter(|_| registered) {
            if run.pending.as_ref().is_some_and(|p| p.release) {
                let r = self.release_of(&generation, &l);
                drop(s);
                let said = self.release(&r);
                if let Some(run) = lock(&self.state).run(pane, run_id).filter(mine) {
                    run.pending = None;
                }
                return said;
            }
            let rid = l.registration["registrationId"].clone();
            let previous = run.lease.replace(l);
            run.pending = None;
            // 맡은 이나 주소가 바뀌었으면 앞 임대는 따로 산다.
            if let Some(p) = previous.filter(|p| p.registration["registrationId"] != rid) {
                let r = self.release_of(&generation, &p);
                drop(s);
                self.release(&r);
                let still = lock(&self.state)
                    .run(pane, run_id)
                    .is_some_and(|r| r.lease.as_ref().is_some_and(|l| l.id == lease_id));
                if !still {
                    return result("skipped", "inactive");
                }
            }
            return reply;
        }
        if matches!(act, "failed" | "skipped" | "ended") {
            run.pending = None;
            if act == "ended" {
                run.lease = None;
            }
            return reply;
        }
        if let Some(p) = &mut run.pending {
            p.next = self.world.now() + RETRY;
        }
        result("pending", "request_failed")
    }

    fn renew(&self, pane: &str, run_id: u64, info: &PaneInfo) {
        let sent = self.world.now();
        let (lease_id, target, creds) = {
            let mut s = lock(&self.state);
            let Some(run) = s.run(pane, run_id) else {
                return;
            };
            let generation = run.who.generation.clone();
            let Some(l) = &mut run.lease else { return };
            l.next = sent + RENEW;
            (l.id, self.target(&generation, l), l.creds.clone())
        };
        let mut args = target.clone();
        args["wid"] = info.context["wid"].clone();
        args["tabName"] = info.context["tab_name"].clone();
        let reply = self.world.call("renew", &args, &creds);
        let next = self.lease(
            lease_id,
            &reply,
            &creds,
            sent,
            &target["gid"],
            Some(&target["registrationId"]),
        );
        let mut s = lock(&self.state);
        let Some(run) = s.run(pane, run_id) else {
            return;
        };
        let Some(l) = run.lease.as_mut().filter(|l| l.id == lease_id) else {
            return;
        };
        if reply["act"] == "renewed" {
            run.lease = next;
        } else if matches!(
            reply["code"].as_str(),
            Some("inactive" | "disabled" | "forbidden" | "state")
        ) {
            run.lease = None;
        } else {
            l.next = self.world.now() + RETRY;
        }
    }
}

impl Runs {
    pub fn new(device: &str, world: impl World) -> Self {
        Self(Arc::new(Inner {
            device: device.into(),
            world: Box::new(world),
            state: Mutex::default(),
            changed: Condvar::new(),
        }))
    }

    /// 딴 스레드에서 부른다. 부르는 쪽이 `State::tasks` 를 이미 올렸다.
    fn start(&self, task: Arc<Task>, f: impl FnOnce(&Inner) -> Value + Send + 'static) {
        let me = self.0.clone();
        let t = task.clone();
        let run = move || {
            let v = f(&me);
            *lock(&t.done) = Some(v);
            t.changed.notify_all();
            lock(&me.state).tasks -= 1;
            me.changed.notify_all();
        };
        if std::thread::Builder::new()
            .name("issue-call".into())
            .spawn(run)
            .is_err()
        {
            *lock(&task.done) = Some(result("unknown", "request_failed"));
            lock(&self.0.state).tasks -= 1;
        }
    }

    fn start_release(&self, r: Release) -> Arc<Task> {
        let task = Arc::<Task>::default();
        lock(&self.0.state).tasks += 1;
        self.start(task.clone(), move |i| i.release(&r));
        task
    }

    fn start_register(&self, pane: &str, run_id: u64, pending_id: u64, task: Arc<Task>) {
        let pane = pane.to_owned();
        self.start(task, move |i| i.register(&pane, run_id, pending_id));
    }

    fn close_pane(&self, pane: &str, release: bool) -> Option<Arc<Task>> {
        let r = {
            let mut s = lock(&self.0.state);
            let run = s.runs.remove(pane)?;
            run.lease
                .as_ref()
                .filter(|_| release)
                .map(|l| self.0.release_of(&run.who.generation, l))
        };
        Some(self.start_release(r?))
    }

    /// 패널이 닫혔다. 기다리지 않는다 — 코어가 부른다.
    pub fn pane_closed(&self, pane: &str) {
        self.close_pane(pane, true);
    }

    /// 서버가 내려가는 중이다.
    pub fn closing(&self) -> bool {
        lock(&self.0.state).closing
    }

    /// 지금 유효한 등록과 그 실행.
    pub fn active(&self, pane: &str) -> Option<(Value, Who)> {
        let s = lock(&self.0.state);
        let run = s.runs.get(pane).filter(|_| !s.closing)?;
        Some((self.0.active(run)?.registration.clone(), run.who.clone()))
    }

    /// `issue-tab-lifecycle` 한 건. 결과를 3초까지 기다린다.
    pub fn request(&self, pane: &str, msg: &Map<String, Value>) -> Value {
        let i = &*self.0;
        let operation = msg
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or_default();
        if lock(&i.state).closing {
            return result("skipped", "inactive");
        }
        let caller = msg
            .get("caller_pid")
            .and_then(Value::as_u64)
            .and_then(|p| u32::try_from(p).ok());
        let info = i.world.pane(pane);
        let (Some(info), Some(caller)) = (info, caller.filter(|p| *p > 0)) else {
            return result("skipped", "context_unavailable");
        };
        let who = info.shell.and_then(|s| i.world.find_run(caller, s));
        // 표를 훑는 사이 패널이 닫혔을 수 있다.
        let (Some(who), Some(info)) = (who, i.world.pane(pane)) else {
            return result("skipped", "no_generation");
        };
        match operation {
            "release" | "session-end" | "status" => self.leave(pane, &who, operation == "status"),
            // 다른 실행의 늦은 훅이 지금 등록을 밀어내지 못한다.
            "session-start" => result("ok", "session_started"),
            "claim" => self.claim(pane, who, &info, msg),
            _ => result("failed", "invalid_operation"),
        }
    }

    fn leave(&self, pane: &str, who: &Who, status: bool) -> Value {
        let i = &*self.0;
        let mut s = lock(&i.state);
        let Some(run) = s
            .runs
            .get_mut(pane)
            .filter(|r| r.who.generation == who.generation)
        else {
            return result("skipped", "inactive");
        };
        if status {
            return match i.active(run) {
                Some(l) => json!({"act": "registered", "registration": l.registration}),
                None => result(
                    if run.pending.is_some() {
                        "pending"
                    } else {
                        "skipped"
                    },
                    "inactive",
                ),
            };
        }
        let Some(p) = &mut run.pending else {
            drop(s);
            let task = self.close_pane(pane, true);
            return task.map_or_else(|| result("skipped", "inactive"), |t| t.reply());
        };
        p.release = true;
        let task = p.task.clone();
        let previous = run
            .lease
            .take()
            .map(|l| i.release_of(&run.who.generation, &l));
        drop(s);
        if let Some(r) = previous {
            self.start_release(r);
        }
        if task.running() {
            task.reply()
        } else {
            result("pending", "request_pending")
        }
    }

    fn claim(&self, pane: &str, who: Who, info: &PaneInfo, msg: &Map<String, Value>) -> Value {
        let i = &*self.0;
        let text = |k: &str| msg.get(k).and_then(Value::as_str).filter(|s| !s.is_empty());
        let base = match msg.get("base") {
            None | Some(Value::Null) => None,
            Some(Value::String(b)) => Some(b.clone()),
            Some(_) => return result("failed", "invalid_context"),
        };
        let (Some(gid), Some(alias), Some(token)) =
            (text("gid"), text("deviceAlias"), text("mcpToken"))
        else {
            return result("failed", "invalid_context");
        };
        let creds = Creds {
            token: token.into(),
            base,
        };
        let mut b = [0u8; 24];
        if getrandom::getrandom(&mut b).is_err() {
            return result("failed", "invalid_context");
        }
        let once: String = b.iter().map(|x| format!("{x:02x}")).collect();

        let mut s = lock(&i.state);
        let other = s
            .runs
            .get(pane)
            .is_some_and(|r| r.who.generation != who.generation);
        let stale = if other { s.runs.remove(pane) } else { None };
        let stale =
            stale.and_then(|r| r.lease.as_ref().map(|l| i.release_of(&r.who.generation, l)));
        let id = s.next();
        let pending_id = s.next();
        let run = s.runs.entry(pane.to_owned()).or_insert_with(|| Run {
            id,
            who,
            lease: None,
            pending: None,
        });
        let run_id = run.id;
        if let Some(p) = &mut run.pending {
            if p.release || p.args["gid"] != gid || p.creds != creds {
                return result("pending", "transition_pending");
            }
            if p.task.running() {
                let task = p.task.clone();
                drop(s);
                return task.reply();
            }
            if p.next > i.world.now() {
                return result("pending", "transition_pending");
            }
            let (task, pending_id) = (Arc::<Task>::default(), p.id);
            p.task = task.clone();
            s.tasks += 1;
            drop(s);
            self.start_register(pane, run_id, pending_id, task.clone());
            return task.reply();
        }
        if let Some(l) = i
            .active(run)
            .filter(|l| l.registration["gid"] == gid && l.creds == creds)
        {
            return json!({"act": "registered", "registration": l.registration});
        }
        let c = &info.context;
        let args = json!({"gid": gid, "idempotencyKey": once, "context": {
            "deviceId": c["device_id"], "paneRef": pane, "serverLifetimeId": c["server_lifetime_id"],
            "sessionRef": c["session_ref"], "wid": c["wid"], "tabName": c["tab_name"],
            "deviceAlias": alias, "generation": run.who.generation,
        }});
        let now = i.world.now();
        let task = Arc::<Task>::default();
        run.pending = Some(Pending {
            id: pending_id,
            args,
            creds,
            deadline: now + LEASE,
            next: now,
            task: task.clone(),
            release: false,
        });
        s.tasks += 1;
        let sweep = !std::mem::replace(&mut s.sweeping, true);
        drop(s);
        if let Some(r) = stale {
            self.start_release(r);
        }
        self.start_register(pane, run_id, pending_id, task.clone());
        if sweep {
            self.start_sweeper();
        }
        task.reply()
    }

    fn start_sweeper(&self) {
        let me = self.clone();
        let run = move || {
            loop {
                let s = lock(&me.0.state);
                let limit = Duration::from_secs_f64(RETRY);
                let wait = me.0.changed.wait_timeout_while(s, limit, |s| !s.closing);
                let mut s = wait.unwrap_or_else(std::sync::PoisonError::into_inner).0;
                if s.closing || s.runs.is_empty() {
                    s.sweeping = false;
                    return;
                }
                drop(s);
                me.sweep();
            }
        };
        if std::thread::Builder::new()
            .name("issue-sweep".into())
            .spawn(run)
            .is_err()
        {
            lock(&self.0.state).sweeping = false;
        }
    }

    /// 한 바퀴: 끝난 실행을 치우고, 못 닿은 등록을 다시 하고, 때가 된 임대를 갱신한다.
    #[doc(hidden)]
    pub fn sweep(&self) {
        let i = &*self.0;
        let runs: Vec<(String, u64, Who, bool)> = lock(&i.state)
            .runs
            .iter()
            .map(|(k, r)| {
                (
                    k.clone(),
                    r.id,
                    r.who.clone(),
                    r.pending.as_ref().is_some_and(|p| p.release),
                )
            })
            .collect();
        let mut renewals = Vec::new();
        for (pane, id, who, releasing) in runs {
            let info = i.world.pane(&pane);
            let alive = i.world.generation(who.pid).as_ref() == Some(&who.generation);
            let now = i.world.now();
            let mut s = lock(&i.state);
            let Some(run) = s.run(&pane, id) else {
                continue;
            };
            if !releasing && (info.is_none() || !alive) {
                drop(s);
                // 실행이 스스로 끝났으면 트래커가 임대 만료로 안다. 패널이 사라졌을 때만 놓는다.
                self.close_pane(&pane, info.is_none());
                continue;
            }
            if run.lease.as_ref().is_some_and(|l| l.expires <= now) {
                run.lease = None;
            }
            if let Some(p) = &mut run.pending {
                if p.task.running() {
                    continue;
                }
                if p.deadline <= now {
                    (run.pending, run.lease) = (None, None);
                } else if p.next <= now {
                    let (task, pending_id) = (Arc::<Task>::default(), p.id);
                    p.task = task.clone();
                    s.tasks += 1;
                    drop(s);
                    self.start_register(&pane, id, pending_id, task);
                }
            } else if let Some(l) = &run.lease {
                if let Some(info) = info.filter(|_| l.next <= now) {
                    renewals.push((pane, id, info));
                }
            } else {
                s.runs.remove(&pane);
            }
        }
        std::thread::scope(|t| {
            for (pane, id, info) in &renewals {
                t.spawn(move || i.renew(pane, *id, info));
            }
        });
    }

    /// 내려간다. 맡은 것을 놓고 3초까지 기다린다.
    pub fn close(&self) {
        let panes: Vec<String> = {
            let mut s = lock(&self.0.state);
            s.closing = true;
            s.runs.keys().cloned().collect()
        };
        self.0.changed.notify_all();
        for p in panes {
            self.close_pane(&p, true);
        }
        let s = lock(&self.0.state);
        drop(
            self.0
                .changed
                .wait_timeout_while(s, CLOSE_LIMIT, |s| s.tasks > 0),
        );
    }
}

/// 트래커 도우미 한 번. 스크립트를 못 찾거나 실패하면 까닭 없이 `request_failed` 다.
pub fn call_helper(
    script: Option<&PathBuf>,
    operation: &str,
    args: &Value,
    creds: &Creds,
) -> Value {
    let said = script.and_then(|s| {
        let input =
            json!({"operation": operation, "args": args, "token": creds.token, "base": creds.base});
        run_helper(s, &input)
    });
    said.filter(Value::is_object)
        .unwrap_or_else(|| result("unknown", "request_failed"))
}

fn run_helper(script: &PathBuf, input: &Value) -> Option<Value> {
    let mut c = Command::new("node");
    c.arg(script)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        c.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = c.spawn().ok()?;
    let (stdin, stdout) = (child.stdin.take(), child.stdout.take());
    let body = input.to_string();
    // 읽고 쓰는 일이 막혀도 시한에 자식을 끝내면 함께 풀린다.
    let io = std::thread::spawn(move || {
        stdin?.write_all(body.as_bytes()).ok()?;
        let mut out = Vec::new();
        stdout?.take(1 << 20).read_to_end(&mut out).ok()?;
        Some(out)
    });
    let end = Instant::now() + CALL_LIMIT;
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) if Instant::now() < end => std::thread::sleep(Duration::from_millis(20)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
        }
    };
    let status = status?;
    let out = io.join().ok()??;
    serde_json::from_slice(&out)
        .ok()
        .filter(|_| status.success())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 시계와 답을 손으로 주는 바깥.
    #[derive(Default)]
    struct Fake {
        now: f64,
        calls: Vec<(String, Value)>,
        /// 앞에서부터 하나씩 답한다. 비면 연락이 안 된다.
        replies: Vec<Value>,
        panes: HashMap<String, i64>,
        generation: String,
    }

    #[derive(Clone)]
    struct Outside(Arc<Mutex<Fake>>);

    impl World for Outside {
        fn call(&self, operation: &str, args: &Value, _: &Creds) -> Value {
            let mut f = lock(&self.0);
            f.calls.push((operation.into(), args.clone()));
            let r = if f.replies.is_empty() {
                result("unknown", "request_failed")
            } else {
                f.replies.remove(0)
            };
            drop(f);
            if r["slow"] == true {
                std::thread::sleep(Duration::from_millis(300));
            }
            r
        }

        fn pane(&self, k: &str) -> Option<PaneInfo> {
            let wid = *lock(&self.0).panes.get(k)?;
            Some(PaneInfo {
                context: json!({"wid": wid, "tab_name": "탭"}),
                shell: Some(1),
            })
        }

        fn find_run(&self, pid: u32, _: u32) -> Option<Who> {
            Some(Who {
                pid,
                generation: self.generation(pid)?,
            })
        }

        fn generation(&self, pid: u32) -> Option<String> {
            let g = lock(&self.0).generation.clone();
            (!g.is_empty()).then(|| format!("{g}{pid}"))
        }

        fn now(&self) -> f64 {
            lock(&self.0).now
        }
    }

    const PANE: &str = "0123456789abcdef";

    fn at(secs: i64) -> String {
        chrono::DateTime::from_timestamp(secs, 0)
            .unwrap()
            .to_rfc3339()
    }

    fn yes(act: &str, id: &str, until: i64) -> Value {
        json!({"act": act, "registration": {"registrationId": id, "gid": "g", "expiresAt": at(until)}})
    }

    fn world(replies: Vec<Value>) -> (Runs, Outside) {
        let panes = HashMap::from([(PANE.to_owned(), 3)]);
        let f = Fake {
            now: 1000.0,
            replies,
            panes,
            generation: "a".into(),
            ..Fake::default()
        };
        let o = Outside(Arc::new(Mutex::new(f)));
        (Runs::new("dev", o.clone()), o)
    }

    fn ask(r: &Runs, op: &str, caller: u64) -> Value {
        let m = json!({"operation": op, "caller_pid": caller, "gid": "g", "deviceAlias": "d", "mcpToken": "t"});
        r.request(PANE, m.as_object().unwrap())
    }

    impl Outside {
        fn ops(&self) -> Vec<String> {
            lock(&self.0).calls.iter().map(|c| c.0.clone()).collect()
        }

        /// 딴 스레드의 부름까지 기다린다.
        fn wait_ops(&self, want: &[&str]) {
            let end = Instant::now() + Duration::from_secs(10);
            while self.ops() != want {
                assert!(Instant::now() < end, "{:?} != {want:?}", self.ops());
                std::thread::sleep(Duration::from_millis(5));
            }
        }

        fn advance(&self, secs: f64) {
            lock(&self.0).now += secs;
        }
    }

    #[test]
    fn a_claim_registers_once_renews_and_releases() {
        let ok = json!({"act": "released"});
        let (r, o) = world(vec![
            yes("registered", "r1", 1100),
            yes("renewed", "r1", 1140),
            ok,
        ]);
        assert_eq!(ask(&r, "claim", 7)["act"], "registered");
        assert_eq!(ask(&r, "claim", 7)["registration"]["registrationId"], "r1");
        assert_eq!(ask(&r, "status", 7)["act"], "registered");
        // 다른 실행의 물음은 지금 등록을 못 본다.
        assert_eq!(ask(&r, "status", 8)["code"], "inactive");
        r.sweep();
        assert_eq!(o.ops(), ["register"], "아직 갱신할 때가 아니다");
        o.advance(31.0);
        lock(&o.0).panes.insert(PANE.into(), 9);
        r.sweep();
        assert_eq!(o.ops(), ["register", "renew"]);
        assert_eq!(lock(&o.0).calls[1].1["wid"], 9, "옮긴 탭을 알린다");
        // 답의 만료가 늦어도 보낸 때부터 120초를 안 넘긴다.
        o.advance(108.0);
        assert!(r.active(PANE).is_some());
        o.advance(2.0);
        assert!(r.active(PANE).is_none());
        o.advance(-2.0);
        assert_eq!(ask(&r, "release", 7)["act"], "released");
        assert_eq!(ask(&r, "status", 7)["code"], "inactive");
    }

    #[test]
    fn an_unanswered_claim_retries_with_the_same_key() {
        let (r, o) = world(vec![]);
        assert_eq!(ask(&r, "claim", 7), result("pending", "request_failed"));
        assert_eq!(ask(&r, "claim", 7), result("pending", "transition_pending"));
        assert_eq!(ask(&r, "status", 7), result("pending", "inactive"));
        lock(&o.0).replies.push(yes("registered", "r1", 1100));
        r.sweep();
        assert_eq!(o.ops().len(), 1, "5초는 쉰다");
        o.advance(6.0);
        r.sweep();
        o.wait_ops(&["register", "register"]);
        let f = lock(&o.0);
        assert_eq!(
            f.calls[0].1["idempotencyKey"],
            f.calls[1].1["idempotencyKey"]
        );
    }

    #[test]
    fn a_pane_that_closes_during_the_call_leaves_no_registration() {
        let mut slow = yes("registered", "r1", 1100);
        slow["slow"] = true.into();
        let (r, o) = world(vec![slow]);
        let asking = {
            let r = r.clone();
            std::thread::spawn(move || ask(&r, "claim", 7))
        };
        o.wait_ops(&["register"]);
        r.pane_closed(PANE);
        assert_eq!(asking.join().unwrap(), result("skipped", "inactive"));
        o.wait_ops(&["register", "release"]);
        assert_eq!(lock(&o.0).calls[1].1["registrationId"], "r1");
    }

    #[test]
    fn a_dead_run_is_dropped_and_a_gone_pane_is_released() {
        let (r, o) = world(vec![yes("registered", "r1", 1100)]);
        ask(&r, "claim", 7);
        lock(&o.0).generation = "b".into();
        r.sweep();
        assert!(r.active(PANE).is_none());
        assert_eq!(o.ops(), ["register"], "끝난 실행은 임대 만료에 맡긴다");

        let (r, o) = world(vec![yes("registered", "r1", 1100)]);
        ask(&r, "claim", 7);
        lock(&o.0).panes.clear();
        r.sweep();
        o.wait_ops(&["register", "release"]);

        // 새 실행이 맡으면 앞 실행의 등록을 놓는다.
        let (r, o) = world(vec![yes("registered", "r1", 1100)]);
        ask(&r, "claim", 7);
        ask(&r, "claim", 8);
        r.close();
        let mut ops = o.ops();
        ops.sort();
        assert_eq!(ops, ["register", "register", "release"]);
        assert_eq!(ask(&r, "claim", 8), result("skipped", "inactive"));
    }

    #[test]
    fn a_malformed_or_foreign_request_is_refused() {
        let (r, _) = world(vec![]);
        let ask = |v: Value| r.request(PANE, v.as_object().unwrap());
        assert_eq!(
            ask(json!({"operation": "claim"}))["code"],
            "context_unavailable"
        );
        assert_eq!(
            ask(json!({"operation": "claim", "caller_pid": 0}))["code"],
            "context_unavailable"
        );
        assert_eq!(
            ask(json!({"operation": "x", "caller_pid": 7}))["code"],
            "invalid_operation"
        );
        assert_eq!(
            ask(json!({"operation": "claim", "caller_pid": 7}))["code"],
            "invalid_context"
        );
        let base = json!({"operation": "claim", "caller_pid": 7, "gid": "g", "deviceAlias": "d", "mcpToken": "t", "base": 3});
        assert_eq!(ask(base)["code"], "invalid_context");
        let gone = json!({"operation": "claim", "caller_pid": 7});
        assert_eq!(
            r.request("x", gone.as_object().unwrap())["code"],
            "context_unavailable"
        );
    }
}

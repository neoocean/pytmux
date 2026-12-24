//! Claude 의 `Ctrl+G` 외부 편집기 자리로 프롬프트를 정확히 읽고 바꾸는 통로(정본 `exactedit`·`exact_helper`).
//!
//! 클라가 일을 맡기면 서버는 패널에 `Ctrl+G` 를 쓴다. Claude 가 `VISUAL` 로 띄운 도우미
//! (`pytmux-server exact-edit` · `panehelper`)가 «맡긴 일» 을 물어 가서 파일을 두거나 덮고, 끝나기 전에
//! 알린다. 그때 서버가 그 파일을 읽어 클라에 답한다. 프롬프트가 첫 프레임의 상한보다 클 수 있어 도우미는
//! 경로만 보낸다.
//!
//! 의도한 차이: 정본의 도우미는 파이썬 스크립트이고 여기서는 이 이진의 하위명령이다.

use std::collections::{HashMap, HashSet};
use std::io::Read;
use std::path::{Path, PathBuf};

use pty::Env;
use serde_json::{Map, Value, json};

use crate::cmd::control::shlex_split;
use crate::ipc::publish::random_hex;

/// 도우미의 첫 프레임과 그 회신의 `t`.
pub const REQUEST: &str = "claude-exact-edit";
/// 도우미 하위명령의 이름.
pub const HELPER: &str = "exact-edit";
pub const CTRL_G: &[u8] = b"\x07";

const ENV_VISUAL: &str = "VISUAL";
pub const ENV_REAL: &str = "PYTMUX_REAL_VISUAL";
/// 심었다는 표식. 중첩 서버가 바깥 도우미를 «원래 편집기» 로 삼지 않게 한다.
const ENV_HELPER: &str = "PYTMUX_EXACT_HELPER";

/// 도우미가 뜨기를 기다리는 시간과, 뜬 뒤 끝나기를 기다리는 시간(초).
const CLAIM_LIMIT: f64 = 2.0;
const DONE_LIMIT: f64 = 5.0;
/// 거둔 일의 흔적을 두는 시간(초). 그 사이 늦게 뜬 도우미는 아무것도 안 하고 끝난다.
const STALE_KEEP: f64 = 30.0;
const MAX_FILE: u64 = 4 << 20;
/// 쓰기 글의 상한(글자).
const MAX_TEXT: usize = 1 << 20;

/// Claude 의 `Ctrl+G` 임시 파일인가. 같은 `VISUAL` 을 부르는 `git commit` 등은 일을 가져가지 않는다.
pub fn is_prompt_file(path: &str) -> bool {
    let name = path.rsplit(|c| c == '/' || (cfg!(windows) && c == '\\')).next().unwrap_or_default();
    let id = name.strip_prefix("claude-prompt-").and_then(|n| n.strip_suffix(".md"));
    id.is_some_and(|id| {
        (1..=64).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
    })
}

/// 편집기가 끝난 뒤 Claude 가 그 파일에서 읽는 버퍼. 줄바꿈 «정확히 하나» 로 끝날 때만 그것을 뗀다.
pub fn claude_reads(text: &str) -> &str {
    let body = text.strip_suffix("\r\n").or_else(|| text.strip_suffix('\n'));
    body.filter(|b| !b.ends_with('\n')).unwrap_or(text)
}

/// `VISUAL`·`EDITOR` 값을 argv 로. Claude 처럼 따옴표를 존중한다.
pub fn split_command(s: &str, windows: bool) -> Vec<String> {
    if windows {
        // `cmdline::split` 은 첫 낱말에서 역슬래시 규칙을 안 쓴다. 앞에 하나를 세워 비킨다.
        return pty::cmdline::split(&format!("x {s}")).split_off(1);
    }
    shlex_split(s).unwrap_or_else(|| s.split_whitespace().map(str::to_owned).collect())
}

/// 원래 편집기의 명령. 파일 인자는 부르는 쪽이 붙인다.
pub fn real_editor(real: Option<&str>, editor: Option<&str>, windows: bool) -> Vec<String> {
    let given = [real, editor].into_iter().flatten().map(str::trim).find(|s| !s.is_empty());
    let s = given.unwrap_or(if windows { "notepad" } else { "vi" });
    let argv = split_command(s, windows);
    if argv.is_empty() { vec![s.to_owned()] } else { argv }
}

/// 패널 환경에 도우미를 심는다.
pub fn plant(env: &mut Env, command: &str) {
    let held = env.get_str(ENV_HELPER).is_some();
    let real = env.get(if held { ENV_REAL } else { ENV_VISUAL }).map(ToOwned::to_owned);
    env.set(ENV_REAL, real.unwrap_or_default());
    env.set(ENV_VISUAL, command);
    env.set(ENV_HELPER, "1");
}

/// 도우미가 알린 파일의 글. 이름과 종류와 크기를 먼저 본다.
fn read_prompt(path: &Path) -> Result<String, &'static str> {
    if !path.to_str().is_some_and(is_prompt_file) {
        return Err("failed");
    }
    let m = std::fs::metadata(path).map_err(|_| "failed")?;
    if !m.is_file() {
        return Err("failed");
    }
    if m.len() > MAX_FILE {
        return Err("too_large");
    }
    let mut raw = Vec::new();
    let f = std::fs::File::open(path).map_err(|_| "failed")?;
    f.take(MAX_FILE + 1).read_to_end(&mut raw).map_err(|_| "failed")?;
    if raw.len() as u64 > MAX_FILE {
        return Err("too_large");
    }
    let raw = raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&raw);
    Ok(String::from_utf8_lossy(raw).into_owned())
}

/// 일을 맡길 패널. 원격 탭을 보는 클라의 번호는 이 서버의 패널이 아니다.
pub enum At<'a> {
    Remote,
    Missing,
    /// 그 패널의 키.
    Pane(&'a str),
}

struct Job {
    token: String,
    client: u64,
    /// 회신의 틀. `ok`·`reason`·`text` 만 바뀐다.
    reply: Value,
    /// 쓸 글과 덮기 전에 있어야 할 글. 없으면 읽기다.
    write: Option<(String, Option<String>)>,
    /// 도우미가 가져가며 알린 파일.
    path: Option<PathBuf>,
    until: f64,
}

impl Job {
    fn said(mut self, reason: &str, text: Value) -> (u64, Value) {
        self.reply["ok"] = (reason == "ok").into();
        self.reply["reason"] = reason.into();
        self.reply["text"] = text;
        (self.client, self.reply)
    }
}

/// 도우미에게 줄 답.
pub enum Answer {
    Say(Value),
    /// 파일을 읽어 클라에 알린 뒤 답한다. 도우미가 끝나면 Claude 가 그 파일을 지운다.
    Finish(Box<Finish>),
}

/// 도우미가 끝났다고 알린 일.
pub struct Finish {
    job: Job,
    result: String,
}

impl Finish {
    /// 클라와 그에게 보낼 회신. 파일을 읽으므로 코어 밖에서 부른다.
    pub fn told(self) -> (u64, Value) {
        let Finish { job, result } = self;
        let read = || job.path.as_deref().map_or(Err("failed"), read_prompt);
        match (result.as_str(), &job.write) {
            ("ok", None) => match read() {
                Ok(t) => job.said("ok", t.into()),
                Err(why) => job.said(why, Value::Null),
            },
            ("ok", Some((text, _))) => {
                let made = claude_reads(text).into();
                job.said("ok", made)
            }
            ("changed", Some(_)) => {
                let now = read().map_or(Value::Null, Value::from);
                job.said("changed", now)
            }
            _ => job.said("failed", Value::Null),
        }
    }
}

/// 이 서버가 심은 도우미와 맡긴 일. 열쇠는 패널의 키다.
#[derive(Default)]
pub struct Exact {
    pub on: bool,
    armed: HashSet<String>,
    jobs: HashMap<String, Job>,
    stale: HashMap<String, f64>,
    /// 공백 든 경로라 못 심는다고 이미 적었다.
    pub space_said: bool,
}

impl Exact {
    pub fn arm(&mut self, key: &str) {
        self.armed.insert(key.to_owned());
    }

    pub fn armed(&self, key: &str) -> bool {
        self.on && self.armed.contains(key)
    }

    /// 그 셸이 사라졌다. 맡긴 일은 기한이 거둔다.
    pub fn forget(&mut self, key: &str) {
        self.armed.remove(key);
        self.stale.remove(key);
    }

    /// 클라가 일을 맡긴다. 맡았으면 `Ok` 이고 부른 쪽이 [`CTRL_G`] 를 쓴다(못 쓰면
    /// [`unwritten`](Self::unwritten)). 아니면 거절 회신이다.
    pub fn start(&mut self, client: u64, msg: &Map<String, Value>, at: At, now: f64) -> Result<(), Value> {
        let op = msg.get("op").and_then(Value::as_str).filter(|o| ["read", "write"].contains(o));
        let int = |k: &str| msg.get(k).filter(|v| v.is_i64() || v.is_u64());
        let reply = json!({
            "t": "claude_exact", "req": int("req"), "op": op, "pane": int("pane"), "ok": false,
            "reason": null, "text": null,
        });
        let no = |why: &str| {
            let mut r = reply.clone();
            r["reason"] = why.into();
            Err(r)
        };
        if op.is_none() || int("pane").is_none() {
            return no("bad");
        }
        let write = if op == Some("write") {
            let expect = msg.get("expect").filter(|v| !v.is_null());
            let text = msg.get("text").and_then(Value::as_str);
            let Some(text) = text.filter(|_| expect.is_none_or(Value::is_string)) else {
                return no("bad");
            };
            if text.chars().count() > MAX_TEXT {
                return no("too_large");
            }
            Some((text.to_owned(), expect.and_then(Value::as_str).map(str::to_owned)))
        } else {
            None
        };
        let key = match at {
            At::Remote => return no("remote"),
            At::Missing => return no("no_pane"),
            At::Pane(key) => key,
        };
        if !self.armed(key) {
            return no("not_armed");
        }
        if self.jobs.contains_key(key) {
            return no("busy");
        }
        let Ok(token) = random_hex(16) else { return no("failed") };
        self.stale.remove(key);
        let job = Job { token, client, reply, write, path: None, until: now + CLAIM_LIMIT };
        self.jobs.insert(key.to_owned(), job);
        Ok(())
    }

    /// 맡긴 일의 [`CTRL_G`] 를 그 셸에 못 썼다. 일을 거두고 그 클라에 보낼 거절을 준다.
    ///
    /// 기한을 기다리지 않는다. 흔적도 안 남긴다 — 키가 안 갔으니 늦게 뜰 도우미가 없다.
    pub fn unwritten(&mut self, key: &str) -> Option<(u64, Value)> {
        Some(self.jobs.remove(key)?.said("no_pane", Value::Null))
    }

    /// 도우미의 물음에 답한다.
    pub fn request(&mut self, key: &str, msg: &Map<String, Value>, now: f64) -> Answer {
        let text = |k: &str| msg.get(k).and_then(Value::as_str);
        match text("op") {
            Some("claim") => {
                let Some(path) = text("path").filter(|p| is_prompt_file(p)) else {
                    return Answer::Say(json!({"job": null}));
                };
                if let Some(job) = self.jobs.get_mut(key).filter(|j| j.path.is_none()) {
                    (job.path, job.until) = (Some(path.into()), now + DONE_LIMIT);
                    let mut out = json!({"op": "read", "job_token": job.token});
                    if let Some((text, expect)) = &job.write {
                        out["op"] = "write".into();
                        out["text"] = text.as_str().into();
                        out["expect"] = json!(expect);
                    }
                    return Answer::Say(json!({"job": out}));
                }
                let late = self.stale.remove(key).is_some_and(|until| until > now);
                Answer::Say(json!({"job": late.then(|| json!({"op": "abort"}))}))
            }
            Some("done") => {
                let ours = |j: &Job| j.path.is_some() && text("job_token") == Some(j.token.as_str());
                if self.jobs.get(key).is_some_and(ours)
                    && let Some(job) = self.jobs.remove(key)
                {
                    let result = text("result").unwrap_or_default().to_owned();
                    return Answer::Finish(Box::new(Finish { job, result }));
                }
                Answer::Say(json!({"ok": false}))
            }
            _ => Answer::Say(json!({"ok": false})),
        }
    }

    pub fn due(&self) -> Option<f64> {
        self.jobs.values().map(|j| j.until).min_by(f64::total_cmp)
    }

    /// 기한이 지난 일의 회신들.
    pub fn expire(&mut self, now: f64) -> Vec<(u64, Value)> {
        let late = self.take(now, |j| j.until <= now);
        late.into_iter().map(|j| j.said("timeout", Value::Null)).collect()
    }

    pub fn forget_client(&mut self, client: u64, now: f64) {
        self.take(now, |j| j.client == client);
    }

    /// 일을 거두고 흔적을 남긴다.
    fn take(&mut self, now: f64, which: impl Fn(&Job) -> bool) -> Vec<Job> {
        let keys: Vec<String> = self.jobs.iter().filter(|(_, j)| which(j)).map(|(k, _)| k.clone()).collect();
        let mut out = Vec::new();
        for k in keys {
            out.extend(self.jobs.remove(&k));
            self.stale.insert(k, now + STALE_KEEP);
        }
        out
    }

    /// 사용자가 직접 `Ctrl+G` 를 쳤다. 그 뒤에 뜨는 도우미는 사용자의 것이라 원래 편집기를 연다.
    /// OSC 응답의 끝 BEL 은 키가 아니다.
    pub fn user_input(&mut self, key: &str, data: &[u8]) {
        if data.contains(&CTRL_G[0]) && !data.windows(2).any(|w| w == b"\x1b]") {
            self.stale.remove(key);
        }
    }
}

//! 프롬프트를 정확히 읽고 바꾸는 통로의 배선과, 패널 환경에 심는 Claude 도우미들.
//! 엔진은 `features::claude::exactedit` 이고 도우미는 `panehelper` 다.

use std::sync::mpsc::{SyncSender, sync_channel};

use pty::Env;
use serde_json::{Map, Value, json};

use super::hub::Hub;
use super::special::{Ask, CORE_WAIT};
use super::state::{Core, CoreHandle, Event};
use crate::cmd::ClientId;
use crate::features::claude::exactedit::{self, Answer, At, CTRL_G, Exact};
use crate::features::claude::{issuehook, transcript};
use crate::pipeline::PaneIo;
use crate::tree::PaneId;

impl Hub {
    /// 그 셸의 `VISUAL` 에 도우미를 심는다. 키가 없으면 도우미가 자기를 증명할 수 없다.
    pub(super) fn plant_exact(&mut self, key: &str, env: &mut Env) {
        if !self.exact.on || key.is_empty() || self.core.issue().is_none() {
            return;
        }
        let exe = std::env::current_exe().ok().and_then(|p| transcript::without_space(p.to_str()?));
        let Some(exe) = exe else {
            if !std::mem::replace(&mut self.exact.space_said, true) {
                self.core.log("claude_exact", "VISUAL 도우미 경로에 공백이 있어 심지 않았다");
            }
            return;
        };
        exactedit::plant(env, &format!("{exe} {}", exactedit::HELPER));
        self.exact.arm(key);
    }

    /// `claude` 를 바로 띄우는 Windows 패널이면, 끝날 때 이슈를 놓는 훅을 얹은 명령.
    pub(super) fn issue_command(&self, shell: &str, cmd: &str, env: &mut Env) -> Option<String> {
        let base = shell.rsplit(['/', '\\']).next().unwrap_or_default();
        let ours = cfg!(windows) && cmd == "claude" && base.eq_ignore_ascii_case("cmd.exe");
        if !ours || env.get_str("PYTMUX_PANE_REF").is_none() {
            return None;
        }
        let exe = std::env::current_exe().ok()?;
        issuehook::windows_command(&self.paths.state_dir.as_ref()?.join("cc"), &exe, env)
    }

    /// 은퇴한 상태줄 다리가 상태 디렉터리에 남긴 것을 치운다. 남은 심이 `claude` 를 가로챈다.
    pub(super) fn retire_bridge(&self) {
        let Some(dir) = &self.paths.state_dir else { return };
        let gone = issuehook::retire_statusline_bridge(&dir.join("cc"));
        if !gone.is_empty() {
            self.core.log("claude_bridge", &format!("은퇴한 상태줄 다리를 치웠다: {}", gone.join(", ")));
        }
    }
}

impl Core {
    pub(super) fn claude_exact(&mut self, id: ClientId, msg: &Map<String, Value>) {
        let now = self.hub.core.now();
        let pane = msg.get("pane").and_then(Value::as_i64).filter(|p| self.exact_pane(id, *p));
        let hub = &mut self.hub;
        let at = match pane.and_then(|p| hub.keys.get(&p)) {
            _ if self.remotes.viewing(id) => At::Remote,
            Some(k) => At::Pane(k),
            None => At::Missing,
        };
        let io = pane.and_then(|p| hub.panes.get(&p)).map(|p| &*p.io);
        if let Some(no) = entrust(&mut hub.exact, io, id.0, msg, at, now) {
            hub.send_now(id, &no);
        }
    }

    /// 그 클라의 세션 어느 탭에든 있는 셸인가.
    fn exact_pane(&self, id: ClientId, pane: PaneId) -> bool {
        let session = self.session_of(id).and_then(|s| self.tree.session(s));
        session.is_some_and(|s| s.tabs().iter().any(|t| t.window.contains(pane)))
            && self.hub.panes.get(&pane).is_some_and(|p| !p.content)
    }

    pub(super) fn exact_request(&mut self, key: &str, msg: &Map<String, Value>, reply: &SyncSender<Answer>) {
        let now = self.hub.core.now();
        let _ = reply.try_send(self.hub.exact.request(key, msg, now));
    }

    pub(super) fn expire_exact(&mut self, now: f64) {
        for (id, said) in self.hub.exact.expire(now) {
            self.hub.send_now(ClientId(id), &said);
        }
    }
}

/// 일을 맡기고 그 셸에 `Ctrl+G` 를 쓴다. 거절할 것이 있으면 그 회신이다.
///
/// 키를 못 썼으면 도우미가 뜰 수 없다. 기한(2초)을 기다리지 않고 곧바로 `no_pane` 으로 거절한다
/// (정본 `exactedit.start` 의 `OSError` 갈래).
fn entrust(
    exact: &mut Exact,
    io: Option<&PaneIo>,
    client: u64,
    msg: &Map<String, Value>,
    at: At,
    now: f64,
) -> Option<Value> {
    let key = match at {
        At::Pane(key) => Some(key),
        _ => None,
    };
    if let Err(no) = exact.start(client, msg, at, now) {
        return Some(no);
    }
    if io.is_some_and(|io| io.write_checked(CTRL_G)) {
        return None;
    }
    Some(exact.unwritten(key?)?.1)
}

/// 도우미의 첫 프레임에 답한다. 연결 스레드가 부른다 — 파일을 읽는 일이 코어를 안 막는다.
pub(super) fn helper_answer(core: &CoreHandle, key: &str, msg: &Map<String, Value>) -> Option<Value> {
    let (reply, rx) = sync_channel(1);
    core.send(Event::Special(Ask::Exact { key: key.into(), msg: msg.clone(), reply }));
    let mut said = match rx.recv_timeout(CORE_WAIT).ok()? {
        Answer::Say(v) => v,
        Answer::Finish(f) => {
            let (client, told) = f.told();
            core.send(Event::Special(Ask::Tell(ClientId(client), told)));
            json!({"ok": true})
        }
    };
    said["t"] = exactedit::REQUEST.into();
    Some(said)
}

#[cfg(test)]
mod tests {
    use vt::pane::PaneOptions;

    use super::*;

    fn armed() -> Exact {
        let mut x = Exact::default();
        x.on = true;
        x.arm("k1");
        x
    }

    fn read(req: i64) -> Map<String, Value> {
        json!({"op": "read", "pane": 1, "req": req}).as_object().unwrap().clone()
    }

    /// `Ctrl+G` 를 그 셸에 못 썼으면 2초의 기한을 안 기다리고 그 자리에서 `no_pane` 이다.
    #[test]
    fn a_key_that_cannot_be_written_is_refused_at_once() {
        let mut x = armed();
        let dead = PaneIo::inert(1, 20, 5, PaneOptions::default());
        let no = entrust(&mut x, Some(&dead), 7, &read(3), At::Pane("k1"), 10.0);
        let want = json!({"t": "claude_exact", "req": 3, "op": "read", "pane": 1, "ok": false, "reason": "no_pane", "text": null});
        assert_eq!(no, Some(want));
        // 일도 흔적도 안 남는다: 기한에 걸릴 것이 없고, 뒤에 뜬 도우미는 사용자의 것이다.
        assert_eq!((x.due(), x.expire(100.0).len()), (None, 0));
        let claim = json!({"op": "claim", "path": "/t/claude-prompt-1.md"});
        let Answer::Say(said) = x.request("k1", claim.as_object().unwrap(), 10.5) else { panic!("끝난 일이 없다") };
        assert_eq!(said, json!({"job": null}));

        // 대조군: 쓴 것이 줄에 섰으면 맡은 채로 도우미를 기다린다.
        let live = PaneIo::spawning(1, 20, 5, PaneOptions::default());
        assert_eq!(entrust(&mut x, Some(&live), 7, &read(4), At::Pane("k1"), 11.0), None);
        assert_eq!(x.due(), Some(13.0));
        let busy = entrust(&mut x, Some(&live), 7, &read(5), At::Pane("k1"), 11.5).unwrap();
        assert_eq!(busy["reason"], "busy", "앞 일은 그대로다");
        assert_eq!(x.expire(13.0)[0].1["reason"], "timeout");
    }
}
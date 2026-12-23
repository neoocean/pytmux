//! 프롬프트를 정확히 읽고 바꾸는 통로의 배선과, 패널 환경에 심는 Claude 도우미들.
//! 엔진은 `features::claude::exactedit` 이고 도우미는 `panehelper` 다.

use std::sync::mpsc::{SyncSender, sync_channel};

use pty::Env;
use serde_json::{Map, Value, json};

use super::hub::Hub;
use super::special::{Ask, CORE_WAIT};
use super::state::{Core, CoreHandle, Event};
use crate::cmd::ClientId;
use crate::features::claude::exactedit::{self, Answer, At, CTRL_G};
use crate::features::claude::{issuehook, transcript};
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
        if let Err(no) = hub.exact.start(id.0, msg, at, now) {
            return hub.send_now(id, &no);
        }
        if let Some(p) = pane.and_then(|p| hub.panes.get(&p)) {
            p.io.write(CTRL_G);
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
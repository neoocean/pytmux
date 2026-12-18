//! 명령 인자 이력(파이썬 `clientcmd._load_arghist`/`_save_arghist` 동형).
//!
//! `remote-attach` 의 호스트, `layout-save` 의 이름처럼 **다시 칠 일이 많은 인자**를
//! 버킷별 최근-우선 목록으로 영속한다. 파일은 파이썬 클라와 **같은 자리·같은 모양**
//! (`state_base + ".arghist.json"` · `{버킷: [최근이 앞]}`)이라 두 클라가 이력을
//! 공유한다 — `.lang`(i18n)과 같은 상호 호환 결정이다.
//!
//! 저장 실패는 삼킨다(파이썬과 같은 정책 — 추천이 안 될 뿐 명령 실행을 막지 않는다).

use std::collections::HashMap;
use std::path::PathBuf;

/// 버킷당 보관할 최근 인자 수(파이썬 `_ARGHIST_MAX` 와 같다).
const MAX: usize = 30;

/// 버킷 → 최근-우선 인자 목록.
#[derive(Debug, Default)]
pub struct ArgHist {
    map: HashMap<String, Vec<String>>,
    path: Option<PathBuf>,
    /// 결과를 아직 모르는 **새** `remote-attach` 호스트 — `(친 그대로, 링크 이름)`.
    /// 실패 알림이 그 링크 이름으로 오면 이력에서 되무른다(pytmux-1004).
    attach_probation: Option<(String, String)>,
}

/// `remote-attach` 의 호스트 이력 버킷.
pub const REMOTE_HOST: &str = "remote-host";

/// `remote-attach` 인자(`C via B` 포함) → 서버가 알림에 싣는 링크 이름(`B>C`).
/// 정본 서버 `serverremote._link_name` 과 같은 규칙이다 — 파싱은 [`crate::command::Command::remote_attach`] 한 벌.
pub fn attach_link_name(arg: &str) -> Option<String> {
    match crate::command::Command::remote_attach(arg)? {
        crate::command::Command::RemoteAttach { host, via: Some(via) } => {
            Some(format!("{via}>{host}"))
        }
        crate::command::Command::RemoteAttach { host, via: None } => Some(host),
        _ => None,
    }
}

impl ArgHist {
    /// 영속 파일에서 복원한다(best-effort — 없거나 깨졌으면 빈 이력).
    pub fn load(path: PathBuf) -> Self {
        let map = std::fs::read_to_string(&path)
            .ok()
            .and_then(|text| serde_json::from_str::<HashMap<String, Vec<String>>>(&text).ok())
            .unwrap_or_default();
        Self { map, path: Some(path), attach_probation: None }
    }

    /// 소켓 경로에서 파이썬과 같은 자리를 계산해 복원한다.
    ///
    /// `.lang` 과 같은 규칙이다(`endpoint::lang_file` 문서): unix 는 소켓 경로 +
    /// `.arghist.json`, tcp 는 상태 디렉터리의 `default.arghist.json`.
    pub fn for_socket(socket: &str) -> Self {
        Self::load(arghist_file(socket))
    }

    /// 이 버킷의 최근-우선 전체 목록(뷰가 물음에 넣는다 — 좁히기는 core 가 한다).
    pub fn recent(&self, bucket: &str) -> Vec<String> {
        self.map.get(bucket).cloned().unwrap_or_default()
    }

    /// 인자 하나를 기록하고 영속한다 — 같은 값은 맨 앞으로 올라온다(MRU).
    /// 버킷 전부(팔레트 인자 자리 후보가 본다 · pytmux-621). 차례는 버킷 이름순.
    pub fn all(&self) -> Vec<(String, Vec<String>)> {
        let mut out: Vec<(String, Vec<String>)> =
            self.map.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
        out.sort();
        out
    }

    pub fn record(&mut self, bucket: &str, value: &str) {
        let value = value.trim();
        if value.is_empty() {
            return;
        }
        let list = self.map.entry(bucket.to_owned()).or_default();
        list.retain(|v| v != value);
        list.insert(0, value.to_owned());
        list.truncate(MAX);
        self.save();
    }

    /// `remote-attach <arg>` 를 보낼 때 부른다 — 이력에 남기되, **처음 보는** 호스트면
    /// 결과가 날 때까지 보류로 둔다(pytmux-1004). 이미 이력에 있던 호스트는 보류하지 않는다:
    /// 한때 붙었던 상자가 네트워크가 잠깐 끊겨 실패했다고 이력에서 사라지면 안 된다.
    pub fn record_attach(&mut self, arg: &str) {
        let arg = arg.trim();
        if arg.is_empty() {
            return;
        }
        // 같은 제출이 두 입구(팔레트 줄 · 물음 대답)를 다 지날 수 있다 — 이미 보류 중인
        // 그 값이면 그대로 둔다(두 번째 기록이 «이미 이력에 있다»로 보류를 풀면 안 된다).
        if self.attach_probation.as_ref().is_some_and(|(a, _)| a == arg) {
            self.record(REMOTE_HOST, arg);
            return;
        }
        let known = self.map.get(REMOTE_HOST).is_some_and(|l| l.iter().any(|v| v == arg));
        self.attach_probation = if known {
            None
        } else {
            attach_link_name(arg).map(|link| (arg.to_owned(), link))
        };
        self.record(REMOTE_HOST, arg);
    }

    /// 서버가 `remote-attach <target>` 실패를 알렸다 — 보류 중인 새 호스트가 그 대상이면
    /// 이력에서 뺀다. 그래야 오타(`pla`)가 맨 위 후보로 남아 다음 `remote-attach ⏎` 가
    /// 같은 오타로 또 실패하지 않는다. 뺐으면 `true`.
    pub fn attach_failed(&mut self, target: &str) -> bool {
        let Some((arg, link)) = self.attach_probation.take() else { return false };
        if link != target {
            self.attach_probation = Some((arg, link));
            return false;
        }
        if let Some(list) = self.map.get_mut(REMOTE_HOST) {
            list.retain(|v| v != &arg);
        }
        self.save();
        true
    }

    /// 원자적 기록(파이썬 `os.replace` 와 같은 모양). 임시 이름은 **프로세스마다
    /// 다르다** — 세 클라가 같은 이력 파일에 쓰므로, 이름을 나눠 쓰면 서로의 절반을
    /// rename 할 수 있다(`base::atomicfile` 모듈 문서).
    fn save(&self) {
        let Some(path) = &self.path else { return };
        let Ok(text) = serde_json::to_string(&self.map) else { return };
        let _ = base::atomicfile::write(path, &text);
    }
}

/// 파이썬 `ipc.state_base(sock) + ".arghist.json"` 과 같은 자리.
pub fn arghist_file(socket: &str) -> PathBuf {
    match crate::endpoint::parse(socket) {
        crate::endpoint::Endpoint::Unix { path, .. } => {
            let mut file = path.into_os_string();
            file.push(".arghist.json");
            PathBuf::from(file)
        }
        crate::endpoint::Endpoint::Tcp { portfile, .. } => {
            portfile.with_extension("arghist.json")
        }
    }
}

/// 이 물음이 어느 버킷의 이력을 쓰나(파이썬 `COMMAND_ARGHIST` 를 우리 물음에 옮긴 것).
///
/// 없는 물음은 `None` — 평소처럼 이력 없이 묻는다. 표가 core 가 아니라 여기 있는
/// 이유: 버킷 이름은 **영속 파일의 어휘**라 파일 규칙과 같은 크레이트가 갖는 편이
/// 어긋날 수 없다.
pub fn bucket(prompt: base::screens::Prompt) -> Option<&'static str> {
    use base::screens::Prompt;
    Some(match prompt {
        Prompt::RemoteAttach | Prompt::RemoteNewTab | Prompt::RemoteDetach => "remote-host",
        Prompt::SaveTabLayout | Prompt::LoadTabLayout | Prompt::LoadTabLayoutNew => "layout-name",
        Prompt::RunShell => "run-shell",
        Prompt::SendKeys => "send-keys",
        _ => return None,
    })
}

#[cfg(test)]
#[path = "arghist_tests.rs"]
mod tests;

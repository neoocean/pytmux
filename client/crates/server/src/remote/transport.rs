//! 상류로 가는 길을 여는 규칙 — ssh 명령줄·핸드셰이크 첫 줄·hello·재연결 간격.
//! 정본 `serverremote._remote_transport`·`remote_attach`·`_remote_reconnect_loop`.
//!
//! 여기서는 아무 프로세스도 띄우지 않는다.

use std::time::Duration;

use proto::message::PROTO_VERSION;
use serde_json::{Value, json};

use super::notice::RemoteError;
use super::text::{is_space, splitlines, strip, strip_ctrl, text};
use crate::ipc::wire::constant_time_eq;

/// `TOKEN` 줄을 기다리는 시한.
pub const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(15);
/// 핸드셰이크가 실패한 뒤 stderr 를 읽는 시한과 바이트 수.
pub const STDERR_TIMEOUT: Duration = Duration::from_secs(2);
pub const STDERR_READ: usize = 2048;
/// hello 뒤 첫 status(탭 병합)를 기다리는 시한. 넘으면 「연결됐지만 응답 없음」이다.
pub const FIRST_STATUS_TIMEOUT: Duration = Duration::from_secs(3);
/// 상류가 죽은 클라를 회수할 수 있게 이 간격으로 `ping` 을 보낸다.
pub const PING_INTERVAL: Duration = Duration::from_secs(5);

/// 중계 상자의 `relay-proxy` 가 제 오류 줄에 붙이는 접두. 안쪽 홉과 바깥 홉을 가르는 유일한 신호다.
const RELAY_TAG: &str = "relay-proxy(";

/// 링크 하나를 다시 열 재료. 재시작 복원과 자동 재연결이 이것만 보고 붙는다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct LinkSpec {
    pub host: Option<String>,
    /// 같은 머신 직결. 있으면 ssh 를 안 쓴다.
    pub endpoint: Option<String>,
    /// 이 상자의 pytmux 가 `host` 로 다시 접속한다(그 상자의 자격증명).
    pub via: Option<String>,
    /// ssh `-J`. TCP 만 거치고 인증은 끝에서 끝까지다(우리 자격증명).
    pub jump: Option<String>,
}

impl LinkSpec {
    /// 명령이나 저장본에서 읽는다. 문자열이 아니거나 빈 칸은 없는 것이다.
    pub fn from_value(v: &Value) -> Self {
        let get = |k: &str| text(v, k).map(str::to_owned);
        Self {
            host: get("host"),
            endpoint: get("endpoint"),
            via: get("via"),
            jump: get("jump"),
        }
    }

    /// 저장 꼴. `via`·`jump` 는 있을 때만 싣는다.
    pub fn to_value(&self) -> Value {
        let mut v = json!({"host": self.host, "endpoint": self.endpoint});
        for (key, val) in [("via", &self.via), ("jump", &self.jump)] {
            if let Some(val) = val {
                v[key] = json!(val);
            }
        }
        v
    }

    /// 링크의 이름. 표시·저장·탭 이름·`remote-detach` 인자가 전부 이 문자열이다. 중계면 `B>C`.
    pub fn name(&self) -> Option<String> {
        let target = self.host.as_ref().or(self.endpoint.as_ref())?;
        Some(match &self.via {
            Some(via) => format!("{via}>{target}"),
            None => target.clone(),
        })
    }

    /// 자기 자신으로의 직결인가. 자기 탭을 다시 흡수하면 탭 목록이 끝없이 늘어난다.
    pub fn is_self(&self, own_endpoints: &[&str]) -> bool {
        self.endpoint
            .as_deref()
            .is_some_and(|e| own_endpoints.contains(&e))
    }

    /// ssh 명령줄. `allow` 가 비어 있지 않으면 우리가 연결을 여는 모든 상자가 거기 있어야 한다.
    ///
    /// 세 이름은 클라가 준 글이다. 선행 `-` 는 ssh 옵션으로 읽혀(`-oProxyCommand=…`) 임의 명령이
    /// 되므로 거절하고, `--` 로 옵션 해석도 끊는다.
    pub fn ssh_argv(&self, allow: &[String]) -> Result<Vec<String>, RemoteError> {
        let bad = |s: &str| s.is_empty() || s.starts_with('-') || s.contains(is_space);
        let refuse = |what: &str, s: &str| {
            Err(RemoteError::plain(format!(
                "잘못된 {what} 호스트: {}",
                repr(s)
            )))
        };
        let host = match self.host.as_deref() {
            None => return Err(RemoteError::plain("잘못된 원격 호스트: None")),
            Some(h) if bad(h) => return refuse("원격", h),
            Some(h) => h,
        };
        if let Some(via) = self.via.as_deref().filter(|v| bad(v)) {
            return refuse("중계", via);
        }
        if let Some(jump) = self.jump.as_deref().filter(|j| bad(j)) {
            return refuse("ProxyJump", jump);
        }
        if self.via.is_some() && self.jump.is_some() {
            return Err(RemoteError::plain(
                "via 와 ProxyJump 는 함께 쓸 수 없습니다",
            ));
        }
        if !allow.is_empty() {
            let hops = self.jump.iter().flat_map(|j| j.split(',')).map(strip);
            let targets = [("원격", host)]
                .into_iter()
                .chain(self.via.as_deref().map(|v| ("중계", v)))
                .chain(hops.filter(|h| !h.is_empty()).map(|h| ("ProxyJump", h)));
            for (what, name) in targets {
                if !allow.iter().any(|a| a == name) {
                    return Err(RemoteError::plain(format!(
                        "허용되지 않은 {what} 호스트: {} (opts.json remote_allowed_hosts 에 없음)",
                        repr(name)
                    )));
                }
            }
        }
        // BatchMode: 터미널이 없어 비밀번호를 못 묻는다. ServerAlive: 반쯤 끊긴 연결을 45초 안에 끊는다.
        let mut argv = vec![
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
        ];
        if let Some(jump) = &self.jump {
            argv.extend(["-J", jump]);
        }
        match &self.via {
            Some(via) => argv.extend(["--", via, "pytmux", "relay-proxy", host]),
            None => argv.extend(["--", host, "pytmux", "stdio-proxy"]),
        }
        Ok(argv.into_iter().map(str::to_owned).collect())
    }

    /// 핸드셰이크 실패의 사유. `output` 은 stderr 이고, 비었으면 첫 줄이다.
    ///
    /// 정본은 UTF-8 이 아니면 cp949 로 읽는다. 여기는 대체 글자로 읽는다(cp949 표가 없다 · 의도한 차이).
    pub fn handshake_error(&self, output: &[u8]) -> RemoteError {
        let detail = pick_detail_line(&strip_ctrl(&String::from_utf8_lossy(output)));
        let host = self.host.as_deref().unwrap_or("");
        if detail.is_empty() {
            return RemoteError::keyed(
                "rerr.handshake_noresp",
                "stdio-proxy 핸드셰이크 실패: 응답 없음",
                &[],
            );
        }
        if let Some(via) = &self.via {
            if detail.contains(RELAY_TAG) {
                if detail.contains("remote_allowed_hosts") {
                    return RemoteError::keyed(
                        "rerr.relay_hop_denied",
                        "중계 상자 {via} 가 {host} 로의 중계를 거부했습니다 (그 상자의 remote_allowed_hosts)",
                        &[("via", via), ("host", host)],
                    );
                }
                return RemoteError::keyed(
                    "rerr.relay_inner_fail",
                    "{via}→{host} 홉 실패: {detail}",
                    &[("via", via), ("host", host), ("detail", &detail)],
                );
            }
            if detail.contains("not found") || detail.contains("인식할 수") {
                return RemoteError::keyed(
                    "rerr.relay_no_pytmux",
                    "중계 상자 {via} 에서 pytmux 를 찾지 못했습니다: {detail}",
                    &[("via", via), ("detail", &detail)],
                );
            }
        } else if !host.contains('@')
            && let Some(user) = denied_user(&detail)
        {
            // 목적지에 사용자가 없으면 ssh 는 로컬 로그인 이름으로 붙는다. 키가 아니라 사용자가 틀렸다.
            return RemoteError::keyed(
                "rerr.handshake_perm_user",
                "stdio-proxy 핸드셰이크 실패: ssh 가 사용자 {user} 로 {host} 에 붙었다가 거부됐습니다 — \
                 `사용자@{host}` 로 지정하거나 ssh config 에 `Host {host}` 와 `User` 를 두세요",
                &[("user", user), ("host", host)],
            );
        }
        if detail.contains("Permission denied") {
            return RemoteError::keyed(
                "rerr.handshake_perm",
                "stdio-proxy 핸드셰이크 실패: {detail} — 키 미설정. 패스워드 호스트는 ssh config 에 \
                 ControlMaster 설정 후 패널에서 한 번 로그인(REMOTE_ATTACH_SCENARIO §5)",
                &[("detail", &detail)],
            );
        }
        RemoteError::keyed(
            "rerr.handshake_fail",
            "stdio-proxy 핸드셰이크 실패: {detail}",
            &[("detail", &detail)],
        )
    }
}

/// 상대가 뱉은 첫 줄에서 토큰을 읽는다. `TOKEN ` 줄이 아니면 `None` 이고, 그때는 stderr 를 읽어
/// [`LinkSpec::handshake_error`] 로 사유를 짓는다.
///
/// 토큰이 우리 것과 같으면 ssh 로 자기 자신에 되붙은 것이다.
pub fn read_token(line: &[u8], own_token: &str) -> Option<Result<String, RemoteError>> {
    let raw = line.strip_prefix(b"TOKEN ")?;
    let Ok(tok) = std::str::from_utf8(raw.trim_ascii()) else {
        return Some(Err(RemoteError::plain("TOKEN 줄이 UTF-8 이 아닙니다")));
    };
    if !own_token.is_empty() && constant_time_eq(tok, own_token) {
        return Some(Err(RemoteError::self_attach()));
    }
    Some(Ok(tok.to_owned()))
}

/// 파이썬 `repr(str)`.
fn repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\\' => out.push_str("\\\\"),
            c if c == quote => out.extend(['\\', c]),
            c if c != ' ' && (c.is_control() || c.is_whitespace()) => {
                let n = u32::from(c);
                out.push_str(&if n < 0x100 {
                    format!("\\x{n:02x}")
                } else {
                    format!("\\u{n:04x}")
                });
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// 보일 한 줄. 중계 접두가 붙은 줄이 있으면 그중 마지막, 없으면 마지막 줄이다.
fn pick_detail_line(out: &str) -> String {
    let lines = || {
        splitlines(strip(out))
            .into_iter()
            .filter(|l| !strip(l).is_empty())
    };
    let tagged = lines().rfind(|l| l.contains(RELAY_TAG));
    strip(tagged.or_else(|| lines().next_back()).unwrap_or("")).to_owned()
}

/// `<user>@<host>: Permission denied …` 에서 ssh 가 시도한 사용자.
fn denied_user(detail: &str) -> Option<&str> {
    let (user, rest) = strip(detail).split_once('@')?;
    let gap = rest.find(is_space)?;
    let host = rest[..gap].strip_suffix(':')?;
    let after = rest[gap..].strip_prefix(" Permission denied")?;
    let word = |c: char| c.is_alphanumeric() || c == '_';
    let ok = !user.is_empty()
        && !user.contains(is_space)
        && !host.is_empty()
        && !after.starts_with(word);
    ok.then_some(user)
}

/// 상류에 보낼 hello 의 재료.
#[derive(Debug, Clone, Default)]
pub struct Hello<'a> {
    pub cols: u16,
    pub rows: u16,
    /// 이 서버가 모호폭 글자를 두 칸으로 센다. 상류의 격자도 같아야 한다.
    pub ambiguous_wide: bool,
    /// 기능들이 상류에 광고할 능력(`blocks` 등). `img` 는 늘 더한다.
    pub caps: &'a [&'a str],
    pub cell_px: Option<(u16, u16)>,
    pub token: &'a str,
}

impl Hello<'_> {
    pub fn to_value(&self) -> Value {
        let mut caps: Vec<&str> = self.caps.iter().copied().chain(["img"]).collect();
        caps.sort_unstable();
        caps.dedup();
        let mut msg = json!({
            "t": "hello",
            "proto": PROTO_VERSION,
            "cols": self.cols,
            "rows": self.rows,
            "caps": caps,
        });
        if self.ambiguous_wide {
            msg["ambig"] = json!("wide");
        }
        if let Some((cw, ch)) = self.cell_px {
            msg["cw"] = json!(cw);
            msg["ch"] = json!(ch);
        }
        if !self.token.is_empty() {
            msg["token"] = json!(self.token);
        }
        msg
    }
}

/// 링크가 끝난 까닭.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinkEnd {
    /// EOF 나 오류.
    Lost,
    /// 상류가 다시 뜬다.
    Restarting,
    /// 상류가 일부러 내보냈다. 다시 붙으면 내보낸 뜻이 없어진다.
    Bye,
}

impl LinkEnd {
    pub fn reconnects(self) -> bool {
        self != LinkEnd::Bye
    }
}

/// 끊긴 뒤의 재시도 간격. 끝없이 돌지 않고 여덟 번 뒤에 포기한다.
///
/// 한 시도의 성공은 hello 가 아니라 **첫 status 도착**이다([`FIRST_STATUS_TIMEOUT`]).
#[derive(Debug, Clone, Default)]
pub struct Backoff {
    tried: usize,
}

impl Backoff {
    pub const DELAYS: [u64; 8] = [1, 2, 4, 8, 16, 30, 30, 30];

    /// 다음 시도까지 기다릴 시간. `None` 이면 포기한다.
    pub fn next_delay(&mut self) -> Option<Duration> {
        let secs = Self::DELAYS.get(self.tried)?;
        self.tried += 1;
        Some(Duration::from_secs(*secs))
    }

    /// 지금까지 시작한 시도 수(1부터).
    pub fn attempt(&self) -> usize {
        self.tried
    }
}

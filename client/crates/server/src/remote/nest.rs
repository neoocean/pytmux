//! 패널 속 ssh 를 원격 탭으로 자동 승격한다 — 정본 `serverpty._nest_dcs_scan`,
//! `serverremote._nest_*`.
//!
//! 패널 출력은 아무나 지어낼 수 있다. 그래서 붙을 곳은 상대가 말한 이름이 아니라 **ssh 래퍼의 기록**
//! (토큰으로 확인)이나 **패널 셸의 자식 ssh 명령줄**(OS 가 준 값)에서만 온다.

use std::time::Duration;

use super::federation::Federation;
use super::sshwrap::{parse_dest_jump, report_argv};
use super::text::strip;
use crate::ipc::wire::constant_time_eq;

const PRE: &[u8] = b"\x1bP>|pytmux-";
const ST: &[u8] = b"\x1b\\";
/// 승격 요청을 받았다는 회신. 패널에 써 넣는다.
pub const ACK: &[u8] = b"\x1bP>|pytmux-nest-ack\x1b\\";
const PAYLOAD_MAX: usize = 8192;
const CARRY_MAX: usize = 8 * 1024;
/// 한 패널의 요청을 처리하는 최소 간격.
const DEBOUNCE: Duration = Duration::from_secs(5);

/// 패널 출력에서 찾은 것.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NestEvent {
    /// ssh 래퍼가 적은 목적지. [`NestPane::record`] 로 넘긴다.
    Dest(String),
    /// 원격 pytmux 의 승격 요청(`user@host`). [`NestPane::request`] 로 넘긴다.
    Request(String),
}

/// 패널 하나의 출력을 훑는다. 읽기 경계에서 잘린 것은 다음 조각과 잇는다.
#[derive(Debug, Clone, Default)]
pub struct NestScanner {
    carry: Vec<u8>,
}

impl NestScanner {
    pub fn feed(&mut self, data: &[u8]) -> Vec<NestEvent> {
        // 패널의 모든 출력이 지나는 길이다.
        if self.carry.is_empty() && !data.contains(&0x1b) {
            return Vec::new();
        }
        let joined;
        let buf = if self.carry.is_empty() {
            data
        } else {
            self.carry.extend_from_slice(data);
            joined = std::mem::take(&mut self.carry);
            joined.as_slice()
        };
        let mut events = Vec::new();
        let (mut at, mut done) = (0, 0);
        while let Some(i) = find(&buf[at..], PRE).map(|i| at + i) {
            match complete(&buf[i..]) {
                Some((event, len)) => {
                    events.extend(event);
                    at = i + len;
                    done = at;
                }
                None => at = i + 1,
            }
        }
        let rest = &buf[done..];
        let open = rfind(rest, PRE)
            .map(|i| &rest[i..])
            .filter(|t| t.len() <= CARRY_MAX && find(t, ST).is_none());
        self.carry = open.unwrap_or_else(|| partial_head(rest)).to_vec();
        events
    }
}

/// `buf` 의 머리가 온전한 NEST DCS 면 그 뜻과 길이. 본문을 못 읽으면 뜻이 없다.
fn complete(buf: &[u8]) -> Option<(Option<NestEvent>, usize)> {
    let body = &buf[PRE.len()..];
    let (make, body): (fn(String) -> NestEvent, _) = if let Some(b) = body.strip_prefix(b"ssh;") {
        (NestEvent::Dest, b)
    } else {
        (NestEvent::Request, body.strip_prefix(b"nest;")?)
    };
    let len = body
        .iter()
        .take_while(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/' | b'='))
        .count();
    if len > PAYLOAD_MAX || !body[len..].starts_with(ST) {
        return None;
    }
    let event = b64(&body[..len]).map(|raw| make(String::from_utf8_lossy(&raw).into_owned()));
    Some((event, buf.len() - body.len() + len + ST.len()))
}

/// 파이썬 `base64.b64decode`(느슨한 쪽). 채움이 다 차면 뒤를 읽지 않고, 모자라면 실패다.
fn b64(data: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(data.len() / 4 * 3);
    let (mut acc, mut have, mut pads) = (0u32, 0, 0);
    for b in data {
        let six = match b {
            b'A'..=b'Z' => b - b'A',
            b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => {
                if have >= 2 {
                    pads += 1;
                    if have + pads >= 4 {
                        return Some(out);
                    }
                }
                continue;
            }
        };
        pads = 0;
        acc = acc << 6 | u32::from(six);
        have = (have + 1) % 4;
        if have != 1 {
            out.push((acc >> [0, 0, 4, 2][have]) as u8);
        }
    }
    (have == 0).then_some(out)
}

/// 끝이 머리의 앞부분으로 끝나면 그만큼.
fn partial_head(rest: &[u8]) -> &[u8] {
    let tail = &rest[rest.len().saturating_sub(PRE.len() - 1)..];
    tail.iter()
        .rposition(|b| *b == 0x1b)
        .map(|i| &tail[i..])
        .filter(|t| PRE.starts_with(t))
        .unwrap_or(&[])
}

/// 첫 바이트로 먼저 거른다. 찾는 것은 모두 ESC 로 시작한다.
fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    let mut at = 0;
    loop {
        at += hay[at..].iter().position(|b| *b == needle[0])?;
        if hay[at..].starts_with(needle) {
            return Some(at);
        }
        at += 1;
    }
}

fn rfind(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).rposition(|w| w == needle)
}

/// ssh 목적지와 `-J` 값.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SshDest {
    pub dest: String,
    pub jump: Option<String>,
}

/// 패널 하나의 승격 상태.
#[derive(Debug, Clone, Default)]
pub struct NestPane {
    dest: Option<SshDest>,
    last_request: Option<Duration>,
}

impl NestPane {
    /// 래퍼가 적은 목적지. 첫 줄이 우리 토큰일 때만 받는다. 토큰이 없는 것은 `cat` 이나 원격 출력이
    /// 지어낸 것이다.
    ///
    /// 토큰 뒤의 줄들이 argv 다. 첫 줄은 래퍼가 실은 프로그램 이름이고, 옛 래퍼는 그것을 안 실었다
    /// ([`report_argv`] 가 가른다).
    pub fn record(&mut self, report: &str, own_token: &str) {
        let mut lines = report.split('\n');
        let token = lines.next().unwrap_or("");
        if own_token.is_empty() || !constant_time_eq(token, own_token) {
            return;
        }
        let found = parse_dest_jump(&report_argv(lines));
        if !found.dest.is_empty() {
            self.dest = Some(found);
        }
    }

    /// 래퍼의 기록이 있다. 없으면 [`request`](Self::request) 가 `child_ssh` 를 부른다.
    pub fn has_dest(&self) -> bool {
        self.dest.is_some()
    }

    /// 승격 요청. 받아들이면 붙을 곳을 돌려준다. 그때 패널에 [`ACK`] 를 쓴다. 안 받으면 원격은 시한 뒤
    /// 스스로 중첩을 거부한다.
    ///
    /// `child_ssh` 는 패널 셸 자손 ssh 들의 명령줄이고, 래퍼의 기록이 없을 때만 부른다(Windows 에는
    /// 래퍼가 없다).
    pub fn request(
        &mut self,
        now: Duration,
        reported: &str,
        child_ssh: impl FnOnce() -> Vec<Vec<String>>,
    ) -> Option<SshDest> {
        let recent = |last: Duration| now.saturating_sub(last) < DEBOUNCE;
        if self.last_request.is_some_and(recent) {
            return None;
        }
        let dest = self.dest.clone().or_else(|| tree_dest(&child_ssh()))?;
        if !host_match(&dest.dest, strip(reported)) {
            return None;
        }
        self.last_request = Some(now);
        Some(dest)
    }
}

/// 자식 ssh 들의 목적지가 **하나로 모일 때만** 그것. `-W` 가 붙은 것은 `ssh -J` 가 스스로 띄우는 중계
/// 도우미라 뺀다.
pub fn tree_dest(argvs: &[Vec<String>]) -> Option<SshDest> {
    let mut picks = argvs
        .iter()
        .filter(|a| !a.iter().skip(1).any(|x| x.starts_with("-W")))
        .map(|a| parse_dest_jump(a))
        .filter(|d| !d.dest.is_empty());
    let first = picks.next()?;
    picks.all(|d| d == first).then_some(first)
}

/// ssh 목적지와 원격이 말한 이름이 같은 기계로 보이는가. 다르면 ssh 를 두 번 거친 것일 수 있다.
///
/// 한쪽이 다른 쪽의 앞부분이거나, 첫 마디가 같거나, `playground` 와 `playground-host` 처럼 이어진
/// 꼴이면 같다고 본다. 숫자 마디(IP)는 앞부분 규칙만 쓴다.
pub fn host_match(dest: &str, reported: &str) -> bool {
    let host = |s: &str| {
        let part = s.rsplit_once('@').map_or(s, |(_, h)| h);
        strip(part).to_lowercase()
    };
    let (a, b) = (host(dest), host(reported));
    if a.is_empty() || b.is_empty() {
        return false;
    }
    if a.starts_with(&b) || b.starts_with(&a) {
        return true;
    }
    let first = |s: &str| s.split('.').next().unwrap_or("").to_owned();
    let (x, y) = (first(&a), first(&b));
    let digits = |s: &str| s.chars().all(char::is_numeric);
    if x.is_empty()
        || y.is_empty()
        || digits(&x)
        || digits(&y)
        || a.contains(':')
        || b.contains(':')
    {
        return false;
    }
    let (short, long) = if x.len() <= y.len() {
        (&x, &y)
    } else {
        (&y, &x)
    };
    long.strip_prefix(short.as_str())
        .is_some_and(|rest| rest.is_empty() || rest.starts_with(['-', '_']))
}

/// 승격할 곳의 종류.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NestTarget {
    /// 이미 병합돼 있다. 아무 일도 하지 않는다. 출력이 다시 재생돼 온 요청이 사용자의 화면을 끌고
    /// 가지 않게.
    Merged,
    /// 다른 기계로의 직결. 거부하고 알린다.
    Blocked,
    Attach(super::LinkSpec),
}

pub fn nest_target(fed: &Federation, ssh: SshDest) -> NestTarget {
    if fed.link(&ssh.dest).is_some() {
        return NestTarget::Merged;
    }
    let endpoint = ssh.dest.starts_with('/') || ssh.dest.starts_with("tcp:");
    if endpoint && !is_local_endpoint(&ssh.dest) {
        return NestTarget::Blocked;
    }
    NestTarget::Attach(if endpoint {
        super::LinkSpec {
            endpoint: Some(ssh.dest),
            ..Default::default()
        }
    } else {
        super::LinkSpec {
            host: Some(ssh.dest),
            jump: ssh.jump,
            ..Default::default()
        }
    })
}

/// 같은 기계의 엔드포인트인가(소켓 경로나 루프백 tcp). 이름 있는 루프백(`tcp:A@127.0.0.1:…`)은
/// 정본처럼 아니라고 본다.
fn is_local_endpoint(dest: &str) -> bool {
    if dest.starts_with('/') {
        return true;
    }
    let Some(addr) = dest.strip_prefix("tcp:") else {
        return false;
    };
    let host = addr.rsplit_once(':').map_or(addr, |(h, _)| h);
    let host = strip(host).to_lowercase();
    ["127.0.0.1", "::1", "[::1]", "localhost"].contains(&host.as_str())
}

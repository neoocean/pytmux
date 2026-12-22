//! pty-host 와 서버 사이의 프레임과 메시지 — 정본 `ptyhostproto.py`.
//!
//! 프레임은 `[u32 BE 길이][타입 1바이트][본문]` 이고 길이는 타입 바이트를 포함한다. `J` 는 JSON 객체,
//! `D` 는 `[u32 BE 패널][날 바이트]` 다. 파이썬 호스트와 Rust 서버(또는 반대)가 섞여 돌 수 있으므로
//! 칸 이름과 빠진 칸의 뜻을 정본과 같게 둔다.

use std::io::{self, Read};
use std::path::PathBuf;

use pty::{ExitStatus, Pixels};
use serde_json::{Map, Value, json};

/// 정본 `PROTO_VERSION`. 지금은 어느 쪽도 싣지 않는다(인증 전 hello 에서 지문을 뺐다).
pub const PROTO_VERSION: u32 = 1;
/// 한 프레임의 상한. 넘는 길이를 말하는 상대는 끊는다.
pub const MAX_FRAME: usize = 16 * 1024 * 1024;
/// 본문이 큰 입력을 나누는 크기.
pub const DATA_CHUNK: usize = 1024 * 1024;

const TYPE_JSON: u8 = b'J';
const TYPE_DATA: u8 = b'D';

/// 서버가 매기는 패널 번호(OS pid 가 아니다).
pub type PaneId = u32;

#[derive(Debug, Clone, PartialEq)]
pub enum Frame {
    Json(Map<String, Value>),
    Data { pane: PaneId, data: Vec<u8> },
}

fn frame(kind: u8, parts: [&[u8]; 2]) -> Vec<u8> {
    let len = 1 + parts[0].len() + parts[1].len();
    let mut out = Vec::with_capacity(4 + len);
    out.extend_from_slice(&u32::try_from(len).unwrap_or(u32::MAX).to_be_bytes());
    out.push(kind);
    out.extend_from_slice(parts[0]);
    out.extend_from_slice(parts[1]);
    out
}

pub fn encode_json(value: &Value) -> Vec<u8> {
    frame(TYPE_JSON, [value.to_string().as_bytes(), &[]])
}

pub fn encode_data(pane: PaneId, data: &[u8]) -> Vec<u8> {
    frame(TYPE_DATA, [&pane.to_be_bytes(), data])
}

/// 다음 프레임. 끊김과 깨진 프레임(0 길이·상한 초과·모르는 타입·객체 아닌 JSON)은 `None` 이다 —
/// 부르는 쪽은 둘 다 「연결이 끝났다」로 본다.
pub fn read_frame(from: &mut impl Read, limit: usize) -> Option<Frame> {
    let mut header = [0u8; 4];
    from.read_exact(&mut header).ok()?;
    let len = u32::from_be_bytes(header) as usize;
    if len < 1 || len > limit {
        return None;
    }
    // 광고한 길이를 미리 잡지 않는다 — 실제로 온 만큼만 는다.
    let mut body = Vec::new();
    from.take(len as u64).read_to_end(&mut body).ok()?;
    if body.len() != len {
        return None;
    }
    match body[0] {
        TYPE_JSON => parse_object(&body[1..]).map(Frame::Json),
        TYPE_DATA => {
            let pane = PaneId::from_be_bytes(*body.get(1..)?.first_chunk::<4>()?);
            body.drain(..5);
            Some(Frame::Data { pane, data: body })
        }
        _ => None,
    }
}

fn parse_object(payload: &[u8]) -> Option<Map<String, Value>> {
    let value = serde_json::from_slice(payload).ok().or_else(|| {
        // 파이썬은 환경 변수의 못 읽는 바이트를 짝 없는 서로게이트(`\udc80`)로 싣는다. serde_json 은
        // 그것을 거절하는데, 여기서 연결을 끊으면 그 패널 하나 때문에 모든 패널이 끊긴다.
        serde_json::from_str(&replace_lone_surrogates(
            std::str::from_utf8(payload).ok()?,
        )?)
        .ok()
    })?;
    match value {
        Value::Object(map) => Some(map),
        _ => None,
    }
}

/// 짝 없는 `\udXXX` 이스케이프를 `\ufffd` 로 바꾼다. 바꿀 것이 없으면 `None`.
fn replace_lone_surrogates(text: &str) -> Option<String> {
    let unit = |at: usize| -> Option<u32> {
        let esc = text.get(at..at + 6)?;
        u32::from_str_radix(esc.strip_prefix("\\u")?, 16).ok()
    };
    let bytes = text.as_bytes();
    let (mut out, mut at, mut copied, mut changed) = (String::new(), 0, 0, false);
    while at < bytes.len() {
        if bytes[at] != b'\\' {
            at += 1;
            continue;
        }
        match unit(at) {
            Some(0xD800..=0xDBFF) if matches!(unit(at + 6), Some(0xDC00..=0xDFFF)) => at += 12,
            Some(0xD800..=0xDFFF) => {
                out.push_str(&text[copied..at]);
                out.push_str("\\ufffd");
                at += 6;
                copied = at;
                changed = true;
            }
            // `\\` 의 둘째 글자가 다음 이스케이프의 첫 글자로 읽히지 않게 둘을 함께 넘는다.
            _ => at += 2,
        }
    }
    out.push_str(text.get(copied..)?);
    changed.then_some(out)
}

/// 파이썬 `int(x)`. 정수로 못 읽으면 `None`.
fn int(value: Option<&Value>) -> Option<i64> {
    match value? {
        Value::Bool(b) => Some((*b).into()),
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

fn pane_of(msg: &Map<String, Value>) -> Option<PaneId> {
    PaneId::try_from(int(msg.get("pane"))?).ok()
}

/// 양의 pid. 정본은 「모른다」를 -1 로 싣는다.
fn pid_of(value: Option<&Value>) -> Option<u32> {
    u32::try_from(int(value)?).ok().filter(|&p| p > 0)
}

fn pid_value(pid: Option<u32>) -> Value {
    pid.map_or(json!(-1), |p| json!(p))
}

fn side(value: i64) -> u16 {
    value.clamp(1, u16::MAX.into()) as u16
}

/// 무엇을 띄울지. 검사를 지난 값만 있다.
#[derive(Debug, Clone, PartialEq)]
pub struct SpawnSpec {
    pub argv: Vec<String>,
    pub cwd: Option<PathBuf>,
    /// 없으면 호스트의 환경을 물려준다.
    pub env: Option<Vec<(String, String)>>,
}

impl SpawnSpec {
    /// 손상된 값은 사유와 함께 거절한다.
    ///
    /// 정본 사고(`ptyhost-wedge`): argv 자리에 문자열이 오면 `list(str)` 이 글자별로 펼쳐져 그대로
    /// 실행됐고 호스트가 멎었다. 목록이 아닌 것뿐 아니라 **이미 글자별로 펼쳐져 온 목록**도 거절한다.
    fn from_msg(msg: &Map<String, Value>) -> Result<Self, String> {
        let raw = msg.get("argv").and_then(Value::as_array);
        let argv: Vec<String> = raw
            .ok_or("argv 가 목록이 아니다")?
            .iter()
            .map(|a| a.as_str().map(str::to_owned))
            .collect::<Option<_>>()
            .ok_or("argv 에 문자열이 아닌 것이 있다")?;
        match argv.first() {
            None => return Err("argv 가 비었다".into()),
            Some(program) if program.is_empty() => return Err("argv[0] 이 비었다".into()),
            Some(_) => {}
        }
        if argv.len() >= 4 && argv.iter().all(|a| a.chars().nth(1).is_none()) {
            return Err("argv 가 글자별로 펼쳐져 있다".into());
        }
        let cwd = match msg.get("cwd") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => (!s.is_empty()).then(|| s.into()),
            Some(_) => return Err("cwd 가 문자열이 아니다".into()),
        };
        let env = match msg.get("env") {
            None | Some(Value::Null) => None,
            Some(Value::Object(map)) => Some(
                map.iter()
                    .map(|(k, v)| v.as_str().map(|v| (k.clone(), v.to_owned())))
                    .collect::<Option<Vec<_>>>()
                    .ok_or("env 에 문자열이 아닌 값이 있다")?,
            ),
            Some(_) => return Err("env 가 객체가 아니다".into()),
        };
        Ok(Self { argv, cwd, env })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum How {
    Terminate,
    Kill,
    /// 셸과 자손까지 끝내고 패널을 닫는다. 답은 `tree_closed`.
    Tree,
}

/// 서버 → 호스트.
#[derive(Debug, Clone, PartialEq)]
pub enum ToHost {
    Auth {
        token: String,
    },
    /// 연결의 주인 서버. 워치독이 이 pid 로 「주인이 죽었나」를 본다.
    Owner {
        pid: Option<u32>,
    },
    Spawn {
        pane: PaneId,
        cols: u16,
        rows: u16,
        /// 손상된 요청도 패널 번호는 있으니 오류로 답할 수 있다.
        spec: Result<SpawnSpec, String>,
    },
    Resize {
        pane: PaneId,
        cols: u16,
        rows: u16,
        pixels: Option<Pixels>,
        /// 있으면 적용한 뒤 `resize_ack` 로 되돌려 준다.
        switch: Option<i64>,
    },
    Pause {
        pane: PaneId,
    },
    Resume {
        pane: PaneId,
    },
    Signal {
        pane: PaneId,
        how: How,
    },
    Close {
        pane: PaneId,
    },
    List,
    Ping,
    Shutdown,
    /// 첫 프레임으로 오면 이 연결은 주인이 되지 않는다.
    Probe,
    ShutdownIfOrphan {
        owner: Option<u32>,
    },
    ShutdownIfOrphanSupported,
}

impl ToHost {
    /// 모르는 `op` 와 칸이 깨진 메시지는 `None` — 그 메시지만 버린다.
    pub fn parse(msg: &Map<String, Value>) -> Option<Self> {
        let pane = || pane_of(msg);
        Some(match msg.get("op")?.as_str()? {
            "auth" => Self::Auth {
                token: msg.get("token")?.as_str()?.to_owned(),
            },
            "owner" => Self::Owner {
                pid: msg
                    .get("pid")
                    .filter(|v| v.is_i64())
                    .and_then(|v| pid_of(Some(v))),
            },
            "spawn" => {
                let dim = |k: &str, default| match msg.get(k) {
                    None => Some(default),
                    v => int(v).map(side),
                };
                let (cols, rows) = (dim("cols", 80), dim("rows", 24));
                Self::Spawn {
                    pane: pane()?,
                    cols: cols.unwrap_or(80),
                    rows: rows.unwrap_or(24),
                    spec: if cols.is_some() && rows.is_some() {
                        SpawnSpec::from_msg(msg)
                    } else {
                        Err("크기가 수가 아니다".into())
                    },
                }
            }
            "resize" => Self::Resize {
                pane: pane()?,
                cols: side(int(msg.get("cols"))?),
                rows: side(int(msg.get("rows"))?),
                pixels: msg.get("px").and_then(pixels),
                switch: msg.get("switch").and_then(Value::as_i64),
            },
            "pause" => Self::Pause { pane: pane()? },
            "resume" => Self::Resume { pane: pane()? },
            "signal" => Self::Signal {
                pane: pane()?,
                how: match msg.get("how").and_then(Value::as_str) {
                    Some("kill") => How::Kill,
                    Some("tree") => How::Tree,
                    _ => How::Terminate,
                },
            },
            "close" => Self::Close { pane: pane()? },
            "list" => Self::List,
            "ping" => Self::Ping,
            "shutdown" => Self::Shutdown,
            "probe" => Self::Probe,
            "shutdown-if-orphan" => Self::ShutdownIfOrphan {
                owner: pid_of(msg.get("owner")),
            },
            "shutdown-if-orphan-supported" => Self::ShutdownIfOrphanSupported,
            _ => return None,
        })
    }

    pub fn to_value(&self) -> Value {
        match self {
            Self::Auth { token } => json!({"op": "auth", "token": token}),
            Self::Owner { pid } => json!({"op": "owner", "pid": pid_value(*pid)}),
            Self::Spawn {
                pane,
                cols,
                rows,
                spec,
            } => {
                let spec = spec.as_ref().ok();
                let env = spec.and_then(|s| s.env.as_ref()).map(|vars| {
                    vars.iter()
                        .map(|(k, v)| (k.clone(), json!(v)))
                        .collect::<Map<_, _>>()
                });
                json!({
                    "op": "spawn", "pane": pane, "cols": cols, "rows": rows,
                    "argv": spec.map(|s| &s.argv),
                    "cwd": spec.and_then(|s| s.cwd.as_ref()).map(|c| c.to_string_lossy()),
                    "env": env,
                })
            }
            Self::Resize {
                pane,
                cols,
                rows,
                pixels,
                switch,
            } => {
                let mut v = json!({"op": "resize", "pane": pane, "cols": cols, "rows": rows});
                if let Some((x, y)) = pixels {
                    v["px"] = json!([x, y]);
                }
                if let Some(n) = switch {
                    v["switch"] = json!(n);
                }
                v
            }
            Self::Pause { pane } => json!({"op": "pause", "pane": pane}),
            Self::Resume { pane } => json!({"op": "resume", "pane": pane}),
            Self::Signal { pane, how } => json!({
                "op": "signal", "pane": pane,
                "how": match how {
                    How::Terminate => "terminate",
                    How::Kill => "kill",
                    How::Tree => "tree",
                },
            }),
            Self::Close { pane } => json!({"op": "close", "pane": pane}),
            Self::List => json!({"op": "list"}),
            Self::Ping => json!({"op": "ping"}),
            Self::Shutdown => json!({"op": "shutdown"}),
            Self::Probe => json!({"op": "probe"}),
            Self::ShutdownIfOrphan { owner } => json!({"op": "shutdown-if-orphan", "owner": owner}),
            Self::ShutdownIfOrphanSupported => json!({"op": "shutdown-if-orphan-supported"}),
        }
    }

    pub fn encode(&self) -> Vec<u8> {
        encode_json(&self.to_value())
    }
}

/// 두 칸이 모두 0..=65535 의 정수일 때만. 모양이 틀리면 없는 것으로 본다.
fn pixels(value: &Value) -> Option<Pixels> {
    let [x, y] = value.as_array()?.as_slice() else {
        return None;
    };
    let one = |v: &Value| v.as_u64().and_then(|n| u16::try_from(n).ok());
    Some((one(x)?, one(y)?))
}

/// 호스트가 쥔 패널 하나.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PaneInfo {
    pub pane: PaneId,
    /// 만드는 중이면 `None`.
    pub pid: Option<u32>,
    pub cols: u16,
    pub rows: u16,
    pub alive: bool,
    /// 자손까지 끝낼 수 있나.
    pub tree: bool,
    /// ConPTY 호스트가 자식의 단말 질의를 넘기나(`pty::Pty::forwards_queries`).
    pub fwdq: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Listing {
    pub prev_owner_pid: Option<u32>,
    /// 직전 주인 서버가 살아 있나. `Some(false)` 일 때만 모르는 패널을 회수해도 된다.
    pub prev_owner_alive: Option<bool>,
    pub panes: Vec<PaneInfo>,
}

/// 호스트 → 서버.
#[derive(Debug, Clone, PartialEq)]
pub enum ToServer {
    Hello,
    Caps(Vec<String>),
    Spawned {
        pane: PaneId,
        pid: Option<u32>,
        tree: bool,
        fwdq: bool,
    },
    ResizeAck {
        pane: PaneId,
        switch: i64,
    },
    /// 자식이 끝났거나 못 띄웠다.
    Exit {
        pane: PaneId,
        /// OS 의 종료값([`exit_to_wire`]).
        status: Option<i64>,
        /// 못 띄운 까닭. Rust 호스트만 싣고, 파이썬 서버는 모르는 칸이라 버린다.
        error: Option<String>,
    },
    /// `None` = 확인 못 했거나 이미 없는 패널.
    TreeClosed {
        pane: PaneId,
        ok: Option<bool>,
    },
    ListReply(Listing),
    Pong,
    ShutdownReply {
        ok: bool,
    },
    ShutdownSupported,
}

impl ToServer {
    pub fn parse(msg: &Map<String, Value>) -> Option<Self> {
        let pane = || pane_of(msg);
        let flag = |m: &Map<String, Value>, k: &str| m.get(k) == Some(&Value::Bool(true));
        Some(match msg.get("op")?.as_str()? {
            "hello" => Self::Hello,
            "caps" => Self::Caps(
                msg.get("caps")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .filter_map(|c| c.as_str().map(str::to_owned))
                    .collect(),
            ),
            "spawned" => Self::Spawned {
                pane: pane()?,
                pid: pid_of(msg.get("pid")),
                tree: flag(msg, "tree"),
                fwdq: flag(msg, "fwdq"),
            },
            "resize_ack" => Self::ResizeAck {
                pane: pane()?,
                switch: msg.get("switch")?.as_i64()?,
            },
            "exit" => Self::Exit {
                pane: pane()?,
                status: msg.get("status").and_then(Value::as_i64),
                error: msg.get("error").and_then(Value::as_str).map(str::to_owned),
            },
            "tree_closed" => Self::TreeClosed {
                pane: pane()?,
                ok: msg.get("ok").and_then(Value::as_bool),
            },
            "list_reply" => Self::ListReply(Listing {
                prev_owner_pid: pid_of(msg.get("prev_owner_pid")),
                prev_owner_alive: msg.get("prev_owner_alive").and_then(Value::as_bool),
                panes: msg
                    .get("panes")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_object)
                    .filter_map(|p| {
                        Some(PaneInfo {
                            pane: pane_of(p)?,
                            pid: pid_of(p.get("pid")),
                            cols: side(int(p.get("cols")).unwrap_or(80)),
                            rows: side(int(p.get("rows")).unwrap_or(24)),
                            alive: flag(p, "alive"),
                            tree: flag(p, "tree"),
                            fwdq: flag(p, "fwdq"),
                        })
                    })
                    .collect(),
            }),
            "pong" => Self::Pong,
            "shutdown_reply" => Self::ShutdownReply {
                ok: flag(msg, "ok"),
            },
            "shutdown_supported" => Self::ShutdownSupported,
            _ => return None,
        })
    }

    pub fn to_value(&self) -> Value {
        match self {
            Self::Hello => json!({"op": "hello"}),
            Self::Caps(caps) => json!({"op": "caps", "caps": caps}),
            Self::Spawned {
                pane,
                pid,
                tree,
                fwdq,
            } => {
                let mut v = json!({"op": "spawned", "pane": pane, "pid": pid_value(*pid)});
                // 설 때만 싣는다 — 빠진 칸은 거짓이다(옛 모양과 같다).
                for (k, on) in [("tree", *tree), ("fwdq", *fwdq)] {
                    if on {
                        v[k] = json!(true);
                    }
                }
                v
            }
            Self::ResizeAck { pane, switch } => {
                json!({"op": "resize_ack", "pane": pane, "switch": switch})
            }
            Self::Exit {
                pane,
                status,
                error,
            } => {
                let mut v = json!({"op": "exit", "pane": pane, "status": status});
                if let Some(e) = error {
                    v["error"] = json!(e);
                }
                v
            }
            Self::TreeClosed { pane, ok } => json!({"op": "tree_closed", "pane": pane, "ok": ok}),
            Self::ListReply(l) => json!({
                "op": "list_reply",
                "prev_owner_pid": l.prev_owner_pid,
                "prev_owner_alive": l.prev_owner_alive,
                "panes": l.panes.iter().map(|p| json!({
                    "pane": p.pane, "pid": pid_value(p.pid), "cols": p.cols, "rows": p.rows,
                    "alive": p.alive, "tree": p.tree, "fwdq": p.fwdq,
                })).collect::<Vec<_>>(),
            }),
            Self::Pong => json!({"op": "pong"}),
            Self::ShutdownReply { ok } => json!({"op": "shutdown_reply", "ok": ok}),
            Self::ShutdownSupported => json!({"op": "shutdown_supported"}),
        }
    }

    pub fn encode(&self) -> Vec<u8> {
        encode_json(&self.to_value())
    }
}

/// 정본이 싣는 종료값: Windows 는 부호 없는 종료 코드, POSIX 는 `waitpid` 의 날 상태값.
pub fn exit_to_wire(status: ExitStatus, windows: bool) -> i64 {
    match status.signal {
        _ if windows => (status.code as u32).into(),
        Some(sig) => sig.into(),
        None => i64::from(status.code & 0xff) << 8,
    }
}

pub fn exit_from_wire(raw: i64, windows: bool) -> ExitStatus {
    if windows {
        return ExitStatus {
            code: raw as u32 as i32,
            signal: None,
        };
    }
    let sig = (raw & 0x7f) as i32;
    if sig == 0 {
        ExitStatus {
            code: ((raw >> 8) & 0xff) as i32,
            signal: None,
        }
    } else {
        ExitStatus {
            code: 128 + sig,
            signal: Some(sig),
        }
    }
}

/// 시한 안에 못 읽은 것과 끊긴 것을 가르지 않는 자리에서 쓰는 오류.
pub(crate) fn broken() -> io::Error {
    io::ErrorKind::BrokenPipe.into()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exit_values_survive_the_wire() {
        for (code, signal) in [(0, None), (7, None), (255, None), (137, Some(9))] {
            let s = ExitStatus { code, signal };
            assert_eq!(exit_from_wire(exit_to_wire(s, false), false), s);
        }
        let ctrl_c = ExitStatus {
            code: 0xC000_013A_u32 as i32,
            signal: None,
        };
        assert_eq!(exit_to_wire(ctrl_c, true), 0xC000_013A);
        assert_eq!(exit_from_wire(0xC000_013A, true), ctrl_c);
    }

    #[test]
    fn lone_surrogates_do_not_break_the_frame() {
        let raw = br#"{"a":"x\udc80y","b":"\ud83d\ude00","c":"\\udc80"}"#;
        let got = parse_object(raw).unwrap();
        assert_eq!(got["a"], "x\u{fffd}y");
        assert_eq!(got["b"], "\u{1F600}");
        assert_eq!(got["c"], "\\udc80");
    }
}

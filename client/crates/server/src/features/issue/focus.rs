//! 「창으로 가기」의 목표와 증명. 정본 `issue_focus`. 창을 고르고 옮기는 일은 `core::special` 이 한다.

use serde_json::{Map, Value};

use super::is_pane_ref;
use super::key::{self, Key};

pub const REQUEST: &str = "issue-focus";
/// GUI 가 `plugin_cmd` 로 부르는 이름이자, 이 서버가 그것을 안다는 `status` 의 칸.
pub const ACTION: &str = "__pytmux_issue_focus_v1";
/// GUI 에 보내는 제안을 싣는 `status` 의 칸.
pub const FIELD: &str = "_issue_focus_v1";
/// 창이 답할 때까지 기다리는 상한(초).
pub const TIMEOUT: f64 = 8.0;

/// 글 칸과 글자 수 상한. 증명의 JSON 이 이 차례(이름순)다. 끝에 `wid` 가 온다.
const FIELDS: [(&str, usize); 7] = [
    ("deviceId", 160),
    ("generation", 160),
    ("gid", 512),
    ("paneRef", 16),
    ("registrationId", 160),
    ("serverLifetimeId", 160),
    ("sessionRef", 512),
];

/// 검사를 지난 목표.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    pub device: String,
    pub generation: String,
    pub gid: String,
    pub pane_ref: String,
    pub registration: String,
    pub boot: String,
    pub session: String,
    pub wid: i64,
}

impl Target {
    pub fn parse(v: &Value) -> Option<Self> {
        let mut got = FIELDS.iter().map(|(name, limit)| {
            let s = v.get(*name)?.as_str()?;
            (!s.is_empty() && s.chars().count() <= *limit).then(|| s.to_owned())
        });
        let mut next = || got.next().flatten();
        let t = Self {
            device: next()?,
            generation: next()?,
            gid: next()?,
            pane_ref: next()?,
            registration: next()?,
            boot: next()?,
            session: next()?,
            wid: v
                .get("wid")?
                .as_i64()
                .filter(|w| (0..1 << 53).contains(w))?,
        };
        is_pane_ref(&t.pane_ref).then_some(t)
    }

    /// 파이썬 `json.dumps(sort_keys, separators)` 와 같은 글. 비 ASCII 는 `\u` 로 적는다.
    fn body(&self) -> String {
        let values = [
            &self.device,
            &self.generation,
            &self.gid,
            &self.pane_ref,
            &self.registration,
            &self.boot,
            &self.session,
        ];
        let mut out = String::from("{");
        for ((name, _), v) in FIELDS.iter().zip(values) {
            out.push_str(&format!("\"{name}\":"));
            for c in Value::from(v.as_str()).to_string().chars() {
                if c <= '~' {
                    out.push(c);
                } else {
                    let mut two = [0; 2];
                    c.encode_utf16(&mut two)
                        .iter()
                        .for_each(|u| out.push_str(&format!("\\u{u:04x}")));
                }
            }
            out.push(',');
        }
        out.push_str(&format!("\"wid\":{}}}", self.wid));
        out
    }

    pub fn proof(&self, key: &Key, token: &str) -> String {
        key.focus_proof(token, &self.body())
    }
}

/// 요청을 읽는다. 못 받을 것이면 그 까닭의 낱말을 준다.
pub fn read(key: &Key, msg: &Map<String, Value>, local: bool) -> Result<Target, &'static str> {
    let text = |k: &str| msg.get(k).and_then(Value::as_str);
    let Some(token) = text("token").filter(|_| local) else {
        return Err("forbidden");
    };
    let target = msg.get("target").and_then(Target::parse).ok_or("invalid")?;
    match text("local_proof") {
        Some(p) if key::same(p, &target.proof(key, token)) => Ok(target),
        _ => Err("forbidden"),
    }
}

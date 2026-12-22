//! 알릴 일을 클라에게 넘긴다 — 정본 `serveralert.py` 와 그 재료를 모으는 `model.py` 의 알림 자리.
//!
//! 서버는 문구도 억제 시간도 갖지 않는다. 프레임에는 패널 앱이 보낸 글이 그대로 실리고, 띄울지는
//! 클라가 정한다. 쏟아지는 것을 막는 것은 시간이 아니라 패널당 대기 건수([`MAX_PENDING`])다.

use serde_json::{Value, json};

/// 클라가 hello 에 광고해야 받는 능력.
pub const CAP: &str = "alert";

pub const TITLE_MAX: usize = 128;
pub const BODY_MAX: usize = 512;
/// 걷기 전에 한 패널에 쌓이는 상한. 넘으면 오래된 것부터 버린다.
pub const MAX_PENDING: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AlertKind {
    /// 파서가 실행한 BEL.
    Bell,
    /// OSC 9·OSC 777 알림.
    Osc,
}

impl AlertKind {
    pub fn as_str(self) -> &'static str {
        match self {
            AlertKind::Bell => "bell",
            AlertKind::Osc => "osc",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Alert {
    pub kind: AlertKind,
    pub title: String,
    pub body: String,
}

/// 패널 하나의 대기 알림.
#[derive(Debug, Clone, Default)]
pub struct AlertQueue {
    pending: Vec<Alert>,
}

impl AlertQueue {
    /// BEL. 걷기 전에 또 울리면 하나로 친다.
    pub fn bell(&mut self) {
        if !self.pending.iter().any(|a| a.kind == AlertKind::Bell) {
            self.push(AlertKind::Bell, String::new(), String::new());
        }
    }

    /// OSC 9·777 본문. 알림이 아니면 `false` 이고 아무것도 안 쌓는다.
    pub fn osc(&mut self, code: &str, param: &str) -> bool {
        match parse_osc_alert(code, param) {
            Some((title, body)) => {
                self.push(AlertKind::Osc, title, body);
                true
            }
            None => false,
        }
    }

    fn push(&mut self, kind: AlertKind, title: String, body: String) {
        self.pending.push(Alert { kind, title, body });
        if self.pending.len() > MAX_PENDING {
            self.pending.remove(0);
        }
    }

    /// 걷는다. 두 번째는 비어 있다.
    pub fn take(&mut self) -> Vec<Alert> {
        std::mem::take(&mut self.pending)
    }
}

/// OSC 9 / OSC 777 본문 → `(제목, 본문)`. 알림이 아니면 `None`.
///
/// 정본은 유니코드 숫자(`٣` 등)도 ConEmu 하위 명령 번호로 보지만 여기는 ASCII 만 본다(의도한 차이).
pub fn parse_osc_alert(code: &str, param: &str) -> Option<(String, String)> {
    match code {
        "9" => {
            if is_conemu_subcommand(param) {
                return None;
            }
            let body = clean(param, BODY_MAX);
            (!body.is_empty()).then(|| (String::new(), body))
        }
        "777" => {
            let (head, rest) = param.split_once(';').unwrap_or((param, ""));
            if head != "notify" {
                return None;
            }
            let (title, body) = rest.split_once(';').unwrap_or((rest, ""));
            let (title, body) = (clean(title, TITLE_MAX), clean(body, BODY_MAX));
            (!title.is_empty() || !body.is_empty()).then_some((title, body))
        }
        _ => None,
    }
}

/// ConEmu 는 OSC 9 를 `9;4;…`(진행 표시) 같은 하위 명령으로도 쓴다. 숫자 뒤에 `;` 나 끝이 오는 꼴이다.
fn is_conemu_subcommand(param: &str) -> bool {
    let rest = param.trim_start_matches(|c: char| c.is_ascii_digit());
    rest.len() < param.len() && (rest.is_empty() || rest == "\n" || rest.starts_with(';'))
}

/// 제어 문자(ESC·BEL·C1)를 공백으로 펴고 앞뒤를 깎아 자른다. 클라가 이 글을 바깥 단말에 OSC 로 다시
/// 쓸 수 있어서, 남기면 패널 앱이 바깥 단말에 시퀀스를 밀어 넣는 길이 된다.
fn clean(s: &str, limit: usize) -> String {
    let flat: String = s
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    flat.trim().chars().take(limit).collect()
}

/// 알림이 난 탭.
#[derive(Debug, Clone, Copy)]
pub struct AlertTab<'a> {
    pub wid: i64,
    pub name: &'a str,
    /// 세션의 활성 탭인가.
    pub active: bool,
    pub monitor_bell: bool,
}

/// 걷은 알림과 난 자리. 팝업 패널이면 `tab` 이 `None` 이다.
#[derive(Debug, Clone)]
pub struct AlertSource<'a> {
    pub pane: i64,
    pub tab: Option<AlertTab<'a>>,
    pub alerts: Vec<Alert>,
}

/// 세션에서 걷은 것 → `alert` 메시지들. 패널 차례와 온 차례를 지킨다.
///
/// 벨은 **보고 있는 탭**의 것만 싣는다. 뒷탭의 벨은 status 의 `bell` 칸이 이미 나른다. 받을 클라가
/// 없어도 걷는 일([`AlertQueue::take`])은 해야 한다. 쌓아 두면 탭을 바꾸는 순간 옛 알림이 쏟아진다.
/// 원격 탭을 보는 클라도 받는다. 알림은 그 사람의 기계에 뜨는 것이 맞다.
pub fn collect_alerts<'a>(sources: impl IntoIterator<Item = AlertSource<'a>>) -> Vec<Value> {
    let mut out = Vec::new();
    for src in sources {
        let muted = src.tab.is_some_and(|t| !t.active || !t.monitor_bell);
        for a in src.alerts {
            if a.kind == AlertKind::Bell && muted {
                continue;
            }
            out.push(json!({
                "t": "alert",
                "pane": src.pane,
                "kind": a.kind.as_str(),
                "wid": src.tab.map(|t| t.wid),
                "tab": src.tab.map_or("", |t| t.name),
                "title": a.title,
                "body": a.body,
            }));
        }
    }
    out
}

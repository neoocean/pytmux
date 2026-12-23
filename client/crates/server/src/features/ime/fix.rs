//! 한/영 교정 `ime-fix` 의 판정과 바이트. 정본 `ime/fix.py`.
//!
//! 사용자가 누른 키는 어느 갈래에서든 정확히 한 번 간다: 통과면 `지우기×글자수 + replace + then`,
//! 거절이면 `fallback`(없으면 `then`)만. 요청이 엉망이어도 그것은 간다.

use serde_json::{Map, Value, json};
use vt::screen::attrs::{Color, DIM, Style};
use vt::screen::{CellText, RowRef, Screen};
use vt::width::attaches_to_previous;

pub const ACTION: &str = "ime-fix";
pub const REPLY: &str = "ime_fix";
/// 이 서버가 광고하는 능력(정본 `spec/server_caps.json` 의 `ime-fix-*`).
pub const CAPS: [&str; 2] = ["ime-fix-check-left", "ime-fix-check-prompt"];
/// 에코를 기다리는 기본값과 상한(ms). 기다리는 동안 그 클라의 입력 전체가 멈춘다.
pub const WAIT_DEFAULT_MS: i64 = 150;
pub const WAIT_MAX_MS: i64 = 500;
/// 에코를 다시 보는 간격(초).
pub const POLL: f64 = 0.01;
/// 다른 클라의 키가 이 시간(초) 안에 그 패널에 갔으면 안 고친다.
pub const OTHER_CLIENT: f64 = 2.0;
/// `expect`·`replace` 의 글자 수 상한.
pub const MAX_TEXT: usize = 128;
/// 백스페이스 키의 바이트(정본 `spec/key_bytes.json`).
pub const BACKSPACE: u8 = 0x7f;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Request {
    pub pane: i64,
    pub expect: String,
    pub replace: String,
    pub then: String,
    pub wait_ms: i64,
    pub check_left: bool,
    pub check_prompt: bool,
}

/// 제어·결합 문자가 없고 길이가 상한 안인 글.
///
/// 의도한 차이: 정본은 결합 클래스가 0 이 아닌 글자만 거절한다. 여기서는 앞 글자에 얹히는 글자
/// (Mn·Me·Cf · 첫가끝 중성/종성)를 모두 거절한다 — 칸 수와 글자 수가 어긋나는 것은 같다.
fn clean(v: &Value) -> Option<String> {
    let s = v.as_str()?;
    let bad = |c: char| c < ' ' || ('\u{7f}'..'\u{a0}').contains(&c) || attaches_to_previous(c);
    (s.chars().count() <= MAX_TEXT && !s.chars().any(bad)).then(|| s.to_owned())
}

fn text<'a>(msg: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    msg.get(key).and_then(Value::as_str)
}

/// 거절 갈래에서 패널에 보낼 글.
pub fn fallback(msg: &Map<String, Value>) -> &str {
    text(msg, "fallback")
        .or_else(|| text(msg, "then"))
        .unwrap_or_default()
}

impl Request {
    pub fn parse(msg: &Map<String, Value>) -> Option<Self> {
        let flag = |k: &str| msg.get(k).map_or(Some(false), Value::as_bool);
        let expect = clean(msg.get("expect")?)?;
        if expect.trim().is_empty() {
            return None;
        }
        let replace = match msg.get("replace") {
            None | Some(Value::Null) => String::new(),
            Some(v) => clean(v)?,
        };
        let wait = msg.get("wait_ms").filter(|v| v.is_number());
        let wait = wait.map_or(WAIT_DEFAULT_MS, |v| {
            // 큰 정수도 실수로 읽어 접는다. 변환은 끝값에서 멈춘다.
            v.as_f64().map_or(WAIT_DEFAULT_MS, |f| f as i64)
        });
        Some(Self {
            pane: msg.get("pane")?.as_i64()?,
            expect,
            replace,
            then: text(msg, "then").unwrap_or_default().into(),
            wait_ms: wait.clamp(0, WAIT_MAX_MS),
            check_left: flag("check_left")?,
            check_prompt: flag("check_prompt")?,
        })
    }

    /// 통과 갈래의 한 번의 쓰기.
    pub fn bytes(&self) -> Vec<u8> {
        let mut out = vec![BACKSPACE; self.expect.chars().count()];
        out.extend_from_slice(self.replace.as_bytes());
        out.extend_from_slice(self.then.as_bytes());
        out
    }
}

/// 패널 PTY 의 줄 규율(POSIX). 모르는 값은 `None`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TtyModes {
    /// 커널이 줄을 편집한다.
    pub canon: bool,
    pub echo: bool,
    pub iutf8: Option<bool>,
    pub erase: Option<u8>,
}

/// 원시 모드의 줄편집기는 제 손으로 에코하므로 여기서 안 막는다. 비밀번호 프롬프트는 정규 모드에서
/// 에코만 끈다.
pub fn tty_gate(modes: Option<TtyModes>, expect: &str) -> Result<(), &'static str> {
    let Some(m) = modes.filter(|m| m.canon) else {
        return Ok(());
    };
    if !m.echo {
        Err("noecho")
    } else if m.erase.is_some_and(|b| b != BACKSPACE) {
        Err("erase")
    } else if m.iutf8 != Some(true) && !expect.is_ascii() {
        // 커널이 지우기 하나에 한 바이트만 지워 글자가 깨진다.
        Err("iutf8")
    } else {
        Ok(())
    }
}

/// 화면 밖의 사정.
#[derive(Clone, Copy, Debug, Default)]
pub struct Facts {
    /// Claude 패널이다. 대체 화면이어도 통과한다(그 프롬프트는 줄 편집기다).
    pub claude: bool,
    pub alt: bool,
    /// 방금 다른 클라가 이 패널에 키를 쳤다.
    pub other: bool,
    pub tty: Option<TtyModes>,
}

/// 한 번의 판정. 화면은 지금 보이는 쪽(대체 화면이면 그쪽)이다.
pub fn judge(req: &Request, f: &Facts, screen: &Screen) -> Result<(), &'static str> {
    if req.check_prompt && f.claude {
        return Err("prompt");
    }
    if f.alt && !f.claude {
        return Err("alt");
    }
    if f.other {
        return Err("other");
    }
    tty_gate(f.tty, &req.expect)?;
    check_screen(
        screen,
        &req.expect,
        req.check_left,
        req.check_prompt,
        cfg!(windows),
    )
}

/// 상자 그림·블록 글자 — 입력 상자의 테두리다.
fn is_frame(c: CellText) -> bool {
    matches!(c, CellText::Char('\u{2500}'..='\u{259f}'))
}

/// 흐린 글자(dim · 회색) — 셸의 자동 제안이다. 편집하는 글이 아니다.
fn is_faint(s: &Style) -> bool {
    if s.has(DIM) || s.fg == Color::BLACK {
        return true;
    }
    let name = s.fg.canon();
    if name == "brightblack" {
        return true;
    }
    let rgb = |i: usize| {
        let part = name
            .get(i..i + 2)
            .filter(|p| p.bytes().all(|b| b.is_ascii_hexdigit()))?;
        u32::from_str_radix(part, 16).ok()
    };
    if name.len() != 6 {
        return false;
    }
    let (Some(r), Some(g), Some(b)) = (rgb(0), rgb(2), rgb(4)) else {
        return false;
    };
    r.max(g).max(b) - r.min(g).min(b) <= 0x18 && (0x30..=0xb8).contains(&((r + g + b) / 3))
}

/// 커서 왼쪽의 글이 `expect` 인가, 줄 중간을 고치는 중은 아닌가.
///
/// `prewrap` 은 단말이 줄을 이미 접어 보낼 수 있는 상자(Windows)다 — 꽉 찬 앞줄은 이어진 줄로 본다.
pub fn check_screen(
    screen: &Screen,
    expect: &str,
    check_left: bool,
    check_prompt: bool,
    prewrap: bool,
) -> Result<(), &'static str> {
    let cols = screen.columns();
    let at = screen.cursor();
    let cx = at.x.min(cols);
    let blank = CellText::Char(' ');
    let line = screen.row(at.y);
    let cell = |x: usize| line.as_ref().map_or(blank, |l| l.cell(x).0);
    let above = || at.y.checked_sub(1).and_then(|y| screen.row(y));
    let need = expect.chars().count();
    // `left` = 아직 안 읽은 칸 수. 커서 바로 왼쪽부터 거꾸로 읽는다.
    let (mut left, mut n) = (cx, 0);
    let mut got: Vec<String> = Vec::new();
    while n < need {
        let Some(x) = left.checked_sub(1) else {
            return Err(if above().is_some_and(|r| r.wrapped()) {
                "wrap"
            } else {
                "echo"
            });
        };
        left = x;
        let s = cell(x).to_text();
        // 빈 글은 넓은 글자의 뒤칸이다.
        if !s.is_empty() {
            n += s.chars().count();
            got.push(s);
        }
    }
    got.reverse();
    if got.concat() != expect {
        return Err("echo");
    }
    if let Some(l) = &line {
        for x in cx..cols {
            let (c, style) = l.cell(x);
            if c != CellText::Stub && c != blank && !is_frame(c) && !is_faint(&style) {
                return Err("tail");
            }
        }
    }
    if check_prompt {
        while left > 0 && (cell(left - 1) == blank || cell(left - 1) == CellText::Stub) {
            left -= 1;
        }
        let end = left.checked_sub(1).map(&cell);
        if !matches!(end, Some(CellText::Char('>' | '$' | '#' | '%'))) {
            return Err("prompt");
        }
    }
    if check_left {
        while left > 0 && cell(left - 1) == CellText::Stub {
            left -= 1;
        }
        if let Some(x) = left.checked_sub(1) {
            let word = |c: char| c.is_alphanumeric() || c == '_' || attaches_to_previous(c);
            if cell(x).to_text().chars().any(word) {
                return Err("left");
            }
        } else {
            // 첫 줄이면 스크롤백의 마지막 줄이 앞줄이다.
            let prev = if at.y > 0 {
                above()
            } else {
                screen
                    .history_len()
                    .checked_sub(1)
                    .and_then(|i| screen.abs_row(i))
            };
            let full = |r: &RowRef| cols > 0 && r.cell(cols - 1).0 != blank;
            if prev.is_some_and(|r| r.wrapped() || (prewrap && full(&r))) {
                return Err("wrap");
            }
        }
    }
    Ok(())
}

/// 회신 한 프레임. `_req_token` 은 하류 서버가 중계한 요청의 표식이다(정수만 되돌린다).
pub fn reply(msg: &Map<String, Value>, verdict: Result<(), &str>) -> Value {
    let mut out = json!({
        "t": REPLY, "ok": verdict.is_ok(), "why": verdict.err().unwrap_or("ok"),
        "pane": msg.get("pane").cloned().unwrap_or_default(),
    });
    let short = |v: &&Value| match v {
        Value::String(s) => s.chars().count() <= 64,
        Value::Number(n) => !n.is_f64(),
        _ => false,
    };
    if let Some(id) = msg.get("id").filter(short) {
        out["id"] = id.clone();
    }
    if let Some(t) = msg
        .get("_req_token")
        .filter(|t| t.is_number() && !t.is_f64())
    {
        out["_req_token"] = t.clone();
    }
    out
}

/// 기다리지 않고 판정해 (판정, 패널에 쓸 바이트)를 준다. 못 읽을 요청은 `"bad"` 다.
pub fn fix(
    msg: &Map<String, Value>,
    f: &Facts,
    screen: &Screen,
) -> (Result<(), &'static str>, Vec<u8>) {
    let req = Request::parse(msg);
    let verdict = req.as_ref().ok_or("bad").and_then(|r| judge(r, f, screen));
    let bytes = match &req {
        Some(r) if verdict.is_ok() => r.bytes(),
        _ => fallback(msg).as_bytes().to_vec(),
    };
    (verdict, bytes)
}

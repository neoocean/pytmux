//! 블록 경계 판정 — 셸이 보내는 OSC 133·633;E·7 을 블록 목록으로 바꾸는 상태 기계.
//!
//! 정본 `pytmuxlib/blocks/segment.py`. 화면도 서버도 모른다: 받는 것은 OSC 글자와 커서의
//! **절대** 스크롤백 행뿐이다.

use serde_json::{Map, Value};

use crate::features::ncd::pytext;

/// 패널당 블록 수 상한.
pub const MAX_BLOCKS: usize = 500;
/// 명령 글 상한(글자). OSC 는 패널 안의 아무 프로그램이나 보낸다.
pub const MAX_CMD_LEN: usize = 1024;
/// cwd 상한(글자). 명령 글과 같은 신뢰 등급이다.
pub const MAX_CWD_LEN: usize = 1024;

/// 종료코드 허용 범위(POSIX 와 Windows 32비트). 밖이면 «모른다».
const EXIT_RANGE: std::ops::RangeInclusive<i128> = -(1 << 31)..=(1 << 32) - 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    /// 입력 대기.
    Prompt,
    /// 실행 중.
    Running,
    /// 끝.
    Done,
}

impl State {
    fn wire(self) -> &'static str {
        match self {
            State::Prompt => "prompt",
            State::Running => "running",
            State::Done => "done",
        }
    }
}

/// 명령 한 번의 실행.
#[derive(Clone, Debug)]
pub struct Block {
    pub cmd: String,
    pub state: State,
    pub exit: Option<i64>,
    pub cwd: Option<String>,
    /// 스크롤백 절대 행.
    pub start_row: i64,
    pub end_row: Option<i64>,
    /// 목록 안에서 이 블록을 가리키는 번호(정본의 객체 동일성 비교 자리).
    id: u64,
}

impl Block {
    /// 와이어 모양. 값이 없는 칸은 뺀다.
    pub fn to_wire(&self) -> Value {
        let mut out = Map::new();
        out.insert("cmd".into(), self.cmd.clone().into());
        out.insert("state".into(), self.state.wire().into());
        out.insert("start".into(), self.start_row.into());
        if let Some(exit) = self.exit {
            out.insert("exit".into(), exit.into());
        }
        if let Some(cwd) = self.cwd.as_ref().filter(|c| !c.is_empty()) {
            out.insert("cwd".into(), cwd.clone().into());
        }
        if let Some(end) = self.end_row {
            out.insert("end".into(), end.into());
        }
        Value::Object(out)
    }
}

/// OSC 열 → 블록 목록. 셸 통합이 없으면 블록이 하나도 안 생긴다(정상 동작이다).
#[derive(Clone, Debug)]
pub struct Segmenter {
    pub blocks: Vec<Block>,
    pub cwd: Option<String>,
    max: usize,
    next_id: u64,
    /// 화면 지움 때 화면 첫 줄로 옮긴 «안 끝난» 블록. 다음 프롬프트가 본다.
    erased: Option<u64>,
}

impl Default for Segmenter {
    fn default() -> Self {
        Self::with_max(MAX_BLOCKS)
    }
}

impl Segmenter {
    pub fn with_max(max: usize) -> Self {
        Self { blocks: Vec::new(), cwd: None, max, next_id: 0, erased: None }
    }

    /// OSC 하나를 반영한다. 목록(또는 cwd)이 바뀌었으면 참. `row` = 커서의 절대 행.
    pub fn on_osc(&mut self, code: &str, param: &str, row: i64) -> bool {
        let (kind, rest) = param.split_once(';').unwrap_or((param, ""));
        match (code, kind) {
            ("7", _) => self.on_cwd(param),
            // 633 은 명령 글(E)만 본다 — A~D 까지 보면 133 과 겹쳐 블록이 두 번 생긴다.
            ("633", "E") => {
                let raw = rest.split(';').next().unwrap_or("");
                self.set_command(&unescape(raw))
            }
            ("133", "A") => self.on_prompt_start(row),
            ("133", "C") => {
                if self.blocks.is_empty() {
                    self.push(row); // A 없이 C 만 오는 셸
                }
                if let Some(b) = self.blocks.last_mut() {
                    b.state = State::Running;
                }
                true
            }
            ("133", "D") => {
                let Some(b) = self.blocks.last_mut() else { return false };
                b.state = State::Done;
                b.exit = parse_exit(rest);
                true
            }
            _ => false, // B 와 모르는 하위 종류
        }
    }

    fn on_cwd(&mut self, param: &str) -> bool {
        let Some(path) = parse_file_url(param).map(|p| sanitize(&p, MAX_CWD_LEN)) else {
            return false;
        };
        if path.is_empty() || self.cwd.as_ref() == Some(&path) {
            return false;
        }
        // 아직 명령이 안 시작된 블록이면 소급 반영한다(셸은 프롬프트 직전에 cwd 를 보낸다).
        if let Some(b) = self.blocks.last_mut().filter(|b| b.state == State::Prompt) {
            b.cwd = Some(path.clone());
        }
        self.cwd = Some(path);
        true
    }

    /// 화면이 지워졌다(ED 2/3 · RIS). `top` = 화면 첫 줄의 절대 행, `history` = 스크롤백까지.
    ///
    /// 지워진 자리에서 시작한 블록은 버리고, 안 끝난 마지막 블록은 **화면 첫 줄**로 옮긴다
    /// (커서 행이 아니다 — 지운 뒤에 홈으로 가는 앱은 그 순간의 커서가 옛 자리다).
    pub fn on_erase(&mut self, top: i64, history: bool) -> bool {
        let floor = if history { 0 } else { top };
        let open = self.open_id();
        let before = self.blocks.len();
        self.blocks.retain(|b| Some(b.id) == open || b.start_row < floor);
        let mut changed = self.blocks.len() != before;
        if open.is_some()
            && let Some(b) = self.blocks.last_mut().filter(|b| b.start_row >= floor)
        {
            if b.start_row != top {
                b.start_row = top;
                changed = true;
            }
            self.erased = open;
        }
        changed
    }

    /// 스크롤백 맨 위 `rows` 줄이 사라졌다(화면은 그대로). 남은 블록의 행을 그만큼 당긴다.
    pub fn on_scrollback_dropped(&mut self, rows: i64) -> bool {
        if rows <= 0 || self.blocks.is_empty() {
            return false;
        }
        let open = self.open_id();
        // 쏟아지는 명령 하나만 맨 위에 남았으면 바뀔 것이 없다.
        if let ([only], Some(_)) = (self.blocks.as_slice(), open)
            && only.start_row == 0
        {
            return false;
        }
        self.blocks.retain(|b| b.start_row >= rows || Some(b.id) == open);
        for b in &mut self.blocks {
            b.start_row = (b.start_row - rows).max(0);
            b.end_row = b.end_row.map(|e| (e - rows).max(0));
        }
        true
    }

    fn open_id(&self) -> Option<u64> {
        self.blocks.last().filter(|b| b.state != State::Done).map(|b| b.id)
    }

    fn on_prompt_start(&mut self, row: i64) -> bool {
        // 제 화면을 지우고 끝난 블록(`clear`)은 높이 0 으로 남는다 — 가리킬 글이 없으니 버린다.
        if let Some(erased) = self.erased.take()
            && let Some(b) = self.blocks.last()
            && b.id == erased
            && b.start_row >= row
            && (b.state != State::Prompt || !b.cmd.is_empty())
        {
            self.blocks.pop();
        }
        if let Some(b) = self.blocks.last_mut() {
            // 명령이 시작되지 않은 프롬프트에 A 가 또 오면 그 자리를 다시 쓴다(빈 Enter · Ctrl-C).
            if b.state == State::Prompt && b.cmd.is_empty() {
                b.start_row = row;
                b.cwd = self.cwd.clone();
                return true;
            }
            // D 를 못 보내고 죽은 셸 — 여기서 끝난 것으로 본다.
            if b.state != State::Done {
                b.state = State::Done;
                b.end_row = Some(row);
            }
        }
        self.push(row);
        true
    }

    fn push(&mut self, row: i64) {
        self.next_id += 1;
        self.blocks.push(Block {
            cmd: String::new(),
            state: State::Prompt,
            exit: None,
            cwd: self.cwd.clone(),
            start_row: row,
            end_row: None,
            id: self.next_id,
        });
        let over = self.blocks.len().saturating_sub(self.max);
        self.blocks.drain(..over);
    }

    /// 지금 블록의 명령 글. 끝난 블록에는 안 쓴다.
    pub fn set_command(&mut self, text: &str) -> bool {
        let Some(b) = self.blocks.last_mut().filter(|b| b.state != State::Done) else {
            return false;
        };
        let text = sanitize(text, MAX_CMD_LEN);
        if b.cmd == text {
            return false;
        }
        b.cmd = text;
        true
    }

    /// 절대 행 `row` 앞에서 끝난 블록을 버린다.
    pub fn drop_before(&mut self, row: i64) -> bool {
        let before = self.blocks.len();
        self.blocks.retain(|b| b.end_row.is_none_or(|e| e >= row));
        self.blocks.len() != before
    }

    pub fn to_wire(&self) -> Value {
        self.blocks.iter().map(Block::to_wire).collect()
    }
}

/// `file://host/path` 에서 경로만. 정본의 `urlparse` + `unquote` 와 같은 답을 낸다.
///
/// 의도한 차이: 비 ASCII 호스트의 NFKC 검사는 하지 않는다(호스트는 버리는 값이다).
fn parse_file_url(param: &str) -> Option<String> {
    let url: String = param
        .trim_start_matches(|c: char| c <= ' ')
        .chars()
        .filter(|c| !matches!(c, '\t' | '\r' | '\n'))
        .collect();
    let (scheme, rest) = url.split_once(':')?;
    if !scheme.eq_ignore_ascii_case("file") {
        return None;
    }
    let mut path = rest;
    if let Some(after) = rest.strip_prefix("//") {
        let end = after.find(['/', '?', '#']).unwrap_or(after.len());
        let host = &after[..end];
        path = &after[end..];
        match (host.split_once('['), host.contains(']')) {
            (None, false) => {}
            (Some((_, tail)), true) => {
                if !bracket_host_ok(tail.split(']').next().unwrap_or("")) {
                    return None;
                }
            }
            _ => return None,
        }
    }
    path = path.split('#').next().unwrap_or("");
    path = path.split('?').next().unwrap_or("");
    if path.is_empty() {
        return None;
    }
    let mut path = unquote(path);
    // `/D:/a` 의 앞 슬래시를 뗀다 — 남으면 클라가 폴더 이름을 한 글자 다르게 만든다.
    if let [b'/', d, b':', b'/' | b'\\', ..] = path.as_bytes()
        && d.is_ascii_alphabetic()
    {
        path.remove(0);
    }
    Some(path)
}

/// 대괄호 안의 호스트: IPv6 이거나 `v<16진>.<글자>` 꼴이어야 한다.
fn bracket_host_ok(host: &str) -> bool {
    if let Some(rest) = host.strip_prefix('v') {
        return rest.split_once('.').is_some_and(|(hex, tail)| {
            !hex.is_empty() && !tail.is_empty() && hex.bytes().all(|b| b.is_ascii_hexdigit())
        });
    }
    let (ip, scope) = host.split_once('%').map_or((host, None), |(a, b)| (a, Some(b)));
    scope.is_none_or(|s| !s.is_empty() && !s.contains('%'))
        && ip.parse::<std::net::Ipv6Addr>().is_ok()
}

/// `urllib.parse.unquote` — ASCII 토막마다 따로 UTF-8 로 푼다.
fn unquote(s: &str) -> String {
    let mut out = String::new();
    let mut run: Vec<u8> = Vec::new();
    let mut i = 0;
    while let Some(c) = s[i..].chars().next() {
        if !c.is_ascii() {
            out.push_str(&String::from_utf8_lossy(&run));
            run.clear();
            out.push(c);
            i += c.len_utf8();
            continue;
        }
        let hex = s.as_bytes().get(i + 1..i + 3).filter(|h| h.iter().all(u8::is_ascii_hexdigit));
        match hex.and_then(|h| std::str::from_utf8(h).ok()).filter(|_| c == '%') {
            Some(h) => {
                run.push(u8::from_str_radix(h, 16).unwrap_or(b'?'));
                i += 3;
            }
            None => {
                run.push(c as u8);
                i += 1;
            }
        }
    }
    out.push_str(&String::from_utf8_lossy(&run));
    out
}

/// 셸이 `\xHH`·`\\` 로 escape 한 명령줄을 되돌린다. escape 가 아닌 백슬래시는 그대로 둔다.
fn unescape(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut i = 0;
    while let Some(&ch) = chars.get(i) {
        if ch == '\\' {
            match chars.get(i + 1) {
                Some('\\') => {
                    out.push('\\');
                    i += 2;
                    continue;
                }
                Some('x' | 'X') => {
                    if let Some(c) = chars.get(i + 2..i + 4).and_then(hex_char) {
                        out.push(c);
                        i += 4;
                        continue;
                    }
                }
                _ => {}
            }
        }
        out.push(ch);
        i += 1;
    }
    out
}

/// 두 글자를 정본의 `chr(int(글, 16))` 로 읽는다 — `int` 라 공백과 부호도 받는다.
fn hex_char(two: &[char]) -> Option<char> {
    let s: String = two.iter().collect();
    let s = pytext::strip(&s);
    let (neg, digits) = match s.strip_prefix('-') {
        Some(d) => (true, d),
        None => (false, s.strip_prefix('+').unwrap_or(s)),
    };
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let n = u8::from_str_radix(digits, 16).ok()?;
    (!neg || n == 0).then_some(char::from(n))
}

/// 제어문자(C0·DEL·C1)를 공백으로 접고 길이를 자른다. 이 글은 클라가 화면에 그대로 그린다.
fn sanitize(text: &str, max: usize) -> String {
    text.chars().take(max).map(|c| if c.is_control() { ' ' } else { c }).collect()
}

/// `D` 뒤의 종료코드. 없거나 숫자가 아니거나 범위 밖이면 «모른다».
fn parse_exit(rest: &str) -> Option<i64> {
    let code = pytext::int(rest.split(';').next()?)?;
    if EXIT_RANGE.contains(&code) { i64::try_from(code).ok() } else { None }
}

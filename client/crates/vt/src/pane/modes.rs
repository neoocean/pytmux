//! 앱이 켠 모드의 추적: 마우스 · 포커스 · 괄호 붙여넣기 · 동기화 출력 · 키보드 프로토콜. 정본
//! `Pane.update_mouse_modes`·`update_sync_output`·`_on_kbd` 와 `serverpty._on_pane_data` 의 질의 답.
//!
//! 키보드만 파서를 지나고 나머지는 **원시 바이트**에서 읽는다(정본 그대로). 조각 경계에 걸린
//! 시퀀스는 직전 꼬리를 이어 본다.

use super::{Pane, PaneCore};
use crate::parser::KbdOp;

/// 동기화 프레임 도중 침묵이 이만큼 길면 더 안 미룬다(초).
pub const SYNC_MAX_DEFER: f64 = 1.0;
/// 한 프레임을 통틀어 미루는 상한(초).
pub const SYNC_MAX_HOLD: f64 = 3.0;

/// 앱에 «지원한다»고 답하는 키보드 플래그. 키 떼기 보고(2)는 여럿이 나눠 보는 패널에서 약속할 수
/// 없어 뺀다.
pub const KBD_SUPPORTED: u32 = 0b11101;
const KBD_EVENT_TYPES: u32 = 2;
const KBD_ALL: u32 = 0b11111;
const KBD_STACK_MAX: usize = 100;

const MOUSE_CARRY: usize = 64;
const SYNC_ON: &[u8] = b"\x1b[?2026h";
const SYNC_OFF: &[u8] = b"\x1b[?2026l";
const XTVERSION: &[u8] = b"\x1b[>0q";
const XTVERSION_REPLY: &[u8] = b"\x1bP>|pytmux\x1b\\";
const SYNC_QUERY: &[u8] = b"\x1b[?2026$p";
const SYNC_REPLY: &[u8] = b"\x1b[?2026;2$y";

#[derive(Default)]
pub(super) struct Modes {
    /// 1000 · 1002 · 1003.
    pub(super) mouse: [bool; 3],
    pub(super) mouse_sgr: bool,
    mouse_carry: Vec<u8>,
    mouse_on_seen: bool,
    focus: bool,
    focus_armed: bool,
    pub(super) bracketed: bool,
    sync: bool,
    sync_since: f64,
    sync_begin: f64,
    sync_tail: Vec<u8>,
    xtversion_carry: Vec<u8>,
    sync_query_carry: Vec<u8>,
}

/// 앞에서부터 찾은 자리.
fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    let mut from = 0;
    while let Some(i) = hay.get(from..)?.iter().position(|&b| b == 0x1b) {
        let at = from + i;
        if hay[at..].starts_with(needle) {
            return Some(at);
        }
        from = at + 1;
    }
    None
}

fn rfind(hay: &[u8], needle: &[u8]) -> Option<usize> {
    let mut to = hay.len();
    while let Some(at) = hay[..to].iter().rposition(|&b| b == 0x1b) {
        if hay[at..].starts_with(needle) {
            return Some(at);
        }
        to = at;
    }
    None
}

/// `carry + data` 의 마지막 `n` 바이트를 `carry` 에 남긴다.
fn keep_tail(carry: &mut Vec<u8>, data: &[u8], n: usize) {
    if data.len() >= n {
        carry.clear();
        carry.extend_from_slice(&data[data.len() - n..]);
    } else {
        carry.extend_from_slice(data);
        let over = carry.len().saturating_sub(n);
        carry.drain(..over);
    }
}

/// `data` 안이나 직전 꼬리와 걸친 자리에 질의가 있나. 꼬리를 갱신한다.
fn saw_query(carry: &mut Vec<u8>, data: &[u8], query: &[u8]) -> bool {
    let n = query.len() - 1;
    let mut joint = carry.clone();
    joint.extend_from_slice(&data[..data.len().min(n)]);
    let hit = find(data, query).is_some() || find(&joint, query).is_some();
    keep_tail(carry, data, n);
    hit
}

/// [`Pane::ingest`] 가 알리는, 클라에 다시 알려야 할 변화.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct ModeChanges {
    pub mouse: bool,
    pub keyboard: bool,
    /// 앱이 방금 포커스 보고를 켰다 — 지금 상태를 한 번 알려 줘야 한다.
    pub focus_armed: bool,
    /// 이 조각에서 마우스 추적을 켰다 — 켠 프로세스를 기록할 때다.
    pub mouse_enabled: bool,
}

impl Pane {
    /// 서버가 PTY 조각 하나를 넣는 길: 질의 답 → [`feed`](Self::feed) → 모드 추적.
    pub fn ingest(&mut self, data: &[u8]) -> ModeChanges {
        self.answer_queries(data);
        let kbd = (self.kbd_flags(), self.mod_other_keys());
        self.feed(data);
        let mouse = self.track_modes(data);
        ModeChanges {
            mouse,
            keyboard: kbd != (self.kbd_flags(), self.mod_other_keys()),
            focus_armed: std::mem::take(&mut self.modes.focus_armed),
            mouse_enabled: self.modes.mouse_on_seen && self.mouse_track() > 0,
        }
    }
}

impl PaneCore {
    /// XTVERSION 과 DEC 2026 지원 질의에 답한다. 이 둘은 Windows 에서도 답한다.
    pub fn answer_queries(&mut self, data: &[u8]) {
        if saw_query(&mut self.modes.xtversion_carry, data, XTVERSION) {
            self.replies.extend_from_slice(XTVERSION_REPLY);
        }
        if saw_query(&mut self.modes.sync_query_carry, data, SYNC_QUERY) {
            self.replies.extend_from_slice(SYNC_REPLY);
        }
    }

    /// 조각에서 2004·2026·마우스·포커스 모드를 읽는다. 마우스 상태가 바뀌었으면 참.
    pub fn track_modes(&mut self, data: &[u8]) -> bool {
        if data.contains(&0x1b) {
            // 한 조각에 둘 다 오면 끄기가 이긴다(정본 그대로).
            if find(data, b"\x1b[?2004h").is_some() {
                self.modes.bracketed = true;
            }
            if find(data, b"\x1b[?2004l").is_some() {
                self.modes.bracketed = false;
            }
        }
        self.update_sync_output(data);
        self.update_mouse_modes(data)
    }

    pub fn update_mouse_modes(&mut self, data: &[u8]) -> bool {
        let m = &mut self.modes;
        m.mouse_on_seen = false;
        let quiet = find(data, b"\x1b[?").is_none() && !m.mouse_carry.contains(&0x1b);
        let carried = m.mouse_carry.len();
        let mut buf = Vec::new();
        if !quiet {
            buf.reserve(carried + data.len());
            buf.extend_from_slice(&m.mouse_carry);
            buf.extend_from_slice(data);
        }
        keep_tail(&mut m.mouse_carry, data, MOUSE_CARRY);
        if quiet {
            return false;
        }
        let before = (self.mouse_track(), self.modes.mouse_sgr);
        let mut from = 0;
        while let Some(at) = find(&buf[from..], b"\x1b[?") {
            let start = from + at + 3;
            let n = buf[start..].iter().take_while(|b| b.is_ascii_digit() || **b == b';').count();
            let end = start + n;
            from = start;
            let on = match buf.get(end) {
                Some(b'h') if n > 0 => true,
                Some(b'l') if n > 0 => false,
                _ => continue,
            };
            self.apply_private_modes(&buf[start..end], on, end + 1 > carried);
            from = end + 1;
        }
        (self.mouse_track(), self.modes.mouse_sgr) != before
    }

    fn apply_private_modes(&mut self, params: &[u8], on: bool, fresh: bool) {
        let m = &mut self.modes;
        for tok in params.split(|&b| b == b';') {
            let mode = tok.iter().fold(0u32, |n, b| {
                n.saturating_mul(10).saturating_add((b - b'0') as u32)
            });
            match mode {
                1006 => m.mouse_sgr = on,
                1004 => {
                    m.focus_armed |= on && !m.focus;
                    m.focus = on;
                }
                1000 | 1002 | 1003 => {
                    let i = if mode == 1000 { 0 } else { mode as usize - 1001 };
                    m.mouse[i] = on;
                    // 꼬리 안에서 끝난 것은 앞 조각에서 이미 봤다 — «지금 켰다»로 안 센다.
                    m.mouse_on_seen |= on && fresh;
                }
                _ => {}
            }
        }
    }

    /// 마우스 추적: 0 = 끔 · 1 = 누름/뗌 · 2 = 끌기까지 · 3 = 모든 움직임.
    pub fn mouse_track(&self) -> u8 {
        let m = &self.modes.mouse;
        if m[2] { 3 } else if m[1] { 2 } else { m[0] as u8 }
    }

    /// SGR(1006) 좌표를 쓰나.
    pub fn mouse_sgr(&self) -> bool {
        self.modes.mouse_sgr
    }

    pub fn focus_track(&self) -> bool {
        self.modes.focus
    }

    pub fn bracketed_paste(&self) -> bool {
        self.modes.bracketed
    }

    /// 마우스·포커스 추적을 끈다(앱이 끄지 않고 죽었을 때).
    pub fn reset_mouse_modes(&mut self) {
        let m = &mut self.modes;
        m.mouse = [false; 3];
        m.mouse_sgr = false;
        m.mouse_carry.clear();
        m.mouse_on_seen = false;
        m.focus = false;
        m.focus_armed = false;
    }

    // ── 동기화 출력(DEC 2026) ───────────────────────────────────────────────

    /// 상태가 바뀌었으면 참.
    pub fn update_sync_output(&mut self, data: &[u8]) -> bool {
        let now = self.now();
        let m = &mut self.modes;
        let joined;
        let data = if m.sync_tail.is_empty() {
            data
        } else {
            joined = [&m.sync_tail[..], data].concat();
            &joined[..]
        };
        let tail = &data[data.len().saturating_sub(SYNC_ON.len() - 1)..];
        let esc = tail.iter().rposition(|&b| b == 0x1b);
        m.sync_tail = esc.map_or_else(Vec::new, |i| tail[i..].to_vec());
        let (i_on, i_off) = if data.contains(&0x1b) {
            (rfind(data, SYNC_ON), rfind(data, SYNC_OFF))
        } else {
            (None, None)
        };
        let on = if i_on.is_none() && i_off.is_none() { m.sync } else { i_on > i_off };
        if on {
            // 프레임 도중의 바이트도 시각을 민다 — 시한은 «마지막 바이트 뒤의 침묵»을 잰다.
            m.sync_since = now;
            if !m.sync || (i_on.is_some() && i_off.is_some()) {
                m.sync_begin = now;
            }
        }
        std::mem::replace(&mut m.sync, on) != on
    }

    pub fn sync_output(&self) -> bool {
        self.modes.sync
    }

    /// 동기화 프레임 도중이라 화면을 아직 보내면 안 되나. `now` 는 [`now`](Self::now) 의 자다.
    pub fn sync_holding(&self, now: f64) -> bool {
        let m = &self.modes;
        m.sync && now - m.sync_since < SYNC_MAX_DEFER && now - m.sync_begin < SYNC_MAX_HOLD
    }

    // ── 키보드 프로토콜 ─────────────────────────────────────────────────────

    fn kbd_stack(&mut self) -> &mut Vec<u32> {
        if self.alt.is_some() { &mut self.kbd_alt } else { &mut self.kbd_main }
    }

    /// 지금 화면의 kitty 키보드 플래그.
    pub fn kbd_flags(&self) -> u32 {
        let st = if self.alt.is_some() { &self.kbd_alt } else { &self.kbd_main };
        st.last().map_or(0, |f| f & (KBD_SUPPORTED | KBD_EVENT_TYPES))
    }

    /// xterm modifyOtherKeys 레벨(0·1·2).
    pub fn mod_other_keys(&self) -> u32 {
        self.mok
    }

    /// 두 스택과 modifyOtherKeys 를 비운다(앱이 끄지 않고 죽었을 때 · RIS).
    pub fn reset_keyboard(&mut self) {
        self.kbd_main.clear();
        self.kbd_alt.clear();
        self.mok = 0;
    }

    pub(super) fn on_kbd(&mut self, op: KbdOp, args: &[u32]) {
        let first = args.first().copied().unwrap_or(0);
        let second = args.get(1).copied();
        match op {
            KbdOp::ModKeys => {
                if first == 4 {
                    self.mok = second.filter(|v| (1..=2).contains(v)).unwrap_or(0);
                }
            }
            // 키보드 질의 둘은 Windows 에서도 답한다 — 두 호스트 다 스스로 답하지 않고 넘긴다.
            KbdOp::ModKeysQuery => {
                if first == 4 {
                    let r = format!("\x1b[>4;{}m", self.mok);
                    self.replies.extend_from_slice(r.as_bytes());
                }
            }
            KbdOp::Query => {
                let r = format!("\x1b[?{}u", self.kbd_flags() & KBD_SUPPORTED);
                self.replies.extend_from_slice(r.as_bytes());
            }
            KbdOp::Ris => {
                self.reset_keyboard();
                if let Some(g) = &mut self.gfx {
                    g.reset();
                }
            }
            KbdOp::Push => {
                let st = self.kbd_stack();
                st.push(first & KBD_ALL);
                if st.len() > KBD_STACK_MAX {
                    st.remove(0);
                }
            }
            KbdOp::Pop => {
                let st = self.kbd_stack();
                st.truncate(st.len().saturating_sub(first.max(1) as usize));
            }
            KbdOp::Set => {
                let f = first & KBD_ALL;
                let mode = second.unwrap_or(1).max(1);
                if mode > 3 {
                    return;
                }
                let st = self.kbd_stack();
                let cur = st.pop().unwrap_or(0);
                st.push(match mode {
                    1 => f,
                    2 => cur | f,
                    _ => cur & !f,
                });
            }
        }
    }

    /// 넘겨받은 스택 값을 다듬는다.
    pub(super) fn clean_kbd_stack(v: &serde_json::Value) -> Vec<u32> {
        let all: Vec<u32> = v
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|x| x.as_i64())
            .map(|x| x as u32 & KBD_ALL)
            .collect();
        all[all.len().saturating_sub(KBD_STACK_MAX)..].to_vec()
    }
}

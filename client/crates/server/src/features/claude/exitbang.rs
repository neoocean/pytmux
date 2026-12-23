//! `exit!` + Enter 한 번으로 Claude 와 셸을 함께 닫는다(정본 `exitbang`).
//!
//! 입력칸에 이미 `exit!` 가 있으므로 그 Enter 를 백스페이스로 바꿔 지우고, 잠깐 뒤 `/exit` 를 치고,
//! Claude 가 정말 끝나 셸로 돌아오면 `exit` 를 한 번 친다. 사용자가 그새 손을 대면 예약을 거둔다.

use super::keys::{Key, keys};
use super::pytext::strip;

const BANG: &str = "exit!";
/// Claude 가 안 끝나면 포기하는 시간(초).
const ARMED: f64 = 60.0;
/// 입력칸을 비운 뒤 `/exit` 를 치기까지(초).
pub const STEP: f64 = 0.15;
/// 셸로 돌아왔는지 다시 묻는 간격(초).
const CHECK: f64 = 0.25;

#[derive(Debug, Clone, Default)]
pub struct ExitBang {
    /// 이때까지 셸로 돌아오기를 기다린다. 0 이면 예약이 없다.
    until: f64,
    next_check: f64,
    /// 다음 [`Self::input`] 은 우리가 바꾼 프레임이다.
    own: bool,
    /// 이 줄에 버퍼가 못 따라간 편집이 있었다.
    dirty: bool,
}

/// 화살표·Ctrl 글쇠처럼 친 글만으로는 입력칸을 알 수 없게 하는 것이 섞였나.
fn ambiguous(data: &[u8]) -> bool {
    data.iter().any(|b| *b < 0x20 && *b != 0x08 && *b != 0x0d)
}

/// `inbuf` 에 `pre` 를 이어 친 줄.
fn line_after(inbuf: &str, pre: &[u8]) -> String {
    let mut buf = inbuf.to_owned();
    for k in keys(pre) {
        match k {
            Key::Back => drop(buf.pop()),
            Key::Char(c) => buf.push(c),
            _ => {}
        }
    }
    buf
}

impl ExitBang {
    pub fn armed(&self) -> bool {
        self.until > 0.0
    }

    /// 새 셸이 떴다.
    pub fn reset(&mut self) {
        *self = Self::default();
    }

    /// `exit!`+Enter 면 대신 쓸 바이트를 준다. 아니면 `None`(친 대로 보낸다).
    ///
    /// `composer` 는 화면의 입력칸 글이다. 못 읽으면 `None` 이고, 그때는 친 글만 믿는다.
    pub fn filter(
        &mut self,
        data: &[u8],
        inbuf: &str,
        composer: impl FnOnce() -> Option<String>,
        now: f64,
    ) -> Option<Vec<u8>> {
        let pre = data.strip_suffix(b"\r")?;
        if pre.contains(&b'\r') || self.dirty || ambiguous(pre) {
            return None;
        }
        let buf = line_after(inbuf, pre);
        if strip(&buf) != BANG {
            return None;
        }
        // 화면은 키보다 늦다. 치는 중인 앞부분이면 괜찮고, 다른 글이면 우리가 모르는 줄이다.
        let shown = composer().unwrap_or_default();
        if !BANG.starts_with(strip(&shown)) {
            return None;
        }
        (self.until, self.next_check, self.own) = (now + ARMED, 0.0, true);
        Some([pre, &vec![0x7f; buf.chars().count()]].concat())
    }

    /// 패널에 쓴 사용자 입력. 예약을 거둔다.
    pub fn input(&mut self, data: &[u8]) {
        if std::mem::take(&mut self.own) {
            return;
        }
        self.until = 0.0;
        if let Some(at) = data.iter().rposition(|b| *b == b'\r') {
            self.dirty = ambiguous(&data[at + 1..]);
        } else if ambiguous(data) {
            self.dirty = true;
        }
    }

    pub fn paste(&mut self) {
        self.until = 0.0;
        self.dirty = true;
    }

    /// `/exit` 를 칠 때가 됐다. 그새 거뒀거나 Claude 가 아니면 안 친다.
    pub fn send(&mut self, claude: bool) -> Option<&'static [u8]> {
        if !self.armed() || !claude {
            self.until = 0.0;
            return None;
        }
        Some(b"/exit\r")
    }

    /// 셸로 돌아왔는지 지금 물어야 하나. `hdr` 은 Claude 가 아직 있어 보이는가다.
    pub fn due(&mut self, hdr: bool, now: f64) -> bool {
        if now > self.until {
            self.until = 0.0;
        }
        if !self.armed() || hdr || now < self.next_check {
            return false;
        }
        self.next_check = now + CHECK;
        true
    }

    /// 물은 답이 «끝났다» 였다.
    pub fn exited(&mut self) -> Option<&'static [u8]> {
        if !self.armed() {
            return None;
        }
        self.until = 0.0;
        Some(b"exit\r")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ask(x: &mut ExitBang, data: &[u8], inbuf: &str, shown: Option<&str>) -> Option<Vec<u8>> {
        x.filter(data, inbuf, || shown.map(str::to_owned), 10.0)
    }

    #[test]
    fn the_enter_becomes_backspaces_and_the_shell_is_closed_once() {
        let mut x = ExitBang::default();
        assert_eq!(ask(&mut x, b"\r", "exit!", Some("exit")).unwrap(), b"\x7f\x7f\x7f\x7f\x7f");
        x.input(b"\x7f\x7f\x7f\x7f\x7f"); // 우리 프레임은 예약을 안 거둔다
        assert_eq!(x.send(true), Some(&b"/exit\r"[..]));
        assert!(!x.due(true, 11.0));
        assert!(x.due(false, 11.0));
        assert!(!x.due(false, 11.1));
        assert_eq!(x.exited(), Some(&b"exit\r"[..]));
        assert_eq!(x.exited(), None);
    }

    #[test]
    fn anything_unclear_is_left_as_typed() {
        for (data, inbuf, shown) in [
            (&b"\r"[..], "exit", None),
            (b"\r\r", "exit!", None),
            (b"\n\r", "exit!", None),
            (b"\x1b[D\r", "exit!", None),
            (b"\r", "exit!", Some("다른 글")),
        ] {
            assert_eq!(ask(&mut ExitBang::default(), data, inbuf, shown), None, "{data:?}");
        }
        let mut x = ExitBang::default();
        x.input(b"\x15"); // Ctrl+U 뒤의 줄은 모른다
        assert_eq!(ask(&mut x, b"\r", "exit!", None), None);
        x.input(b"\r");
        assert!(ask(&mut x, b"!\r", "exit", None).is_some());
        x.input(b"");
        x.input(b"a");
        assert!(!x.armed());
        assert!(ask(&mut x, b"\r", "exit!", None).is_some());
        x.paste();
        assert_eq!(x.send(true), None);
    }

    #[test]
    fn it_gives_up_after_a_minute() {
        let mut x = ExitBang::default();
        ask(&mut x, b"\r", "exit!", None).unwrap();
        assert!(!x.due(false, 71.0));
        assert!(!x.armed());
    }
}

//! 프롬프트 «통째 대체» — 자식(Claude Code) 입력칸의 글 전체를 새 글로 바꾸는 한 벌(pytmux-854).
//!
//! 정본은 `pytmuxlib/promptreplace.py` 이고 이 모듈은 그 규칙을 옮긴 것이다. 두 클라가
//! **같은 바이트**를 보낸다(pytmux-185 — 같은 기능은 같게 군다). 상수와 골든 사례의 원천은
//! 언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` 이고, `tests/prompt_replace_conformance.rs`
//! 가 그것을 옮긴 픽스처(`scripts/gen_prompt_replace_fixture.py`)로 이 모듈을 잰다.
//!
//! # 차례
//!
//! 1. `Ctrl+E` — 커서를 (그 논리 줄의) 끝으로.
//! 2. `Ctrl+U` × N — 커서 앞을 줄 단위로 지운다. 줄 처음에서 한 번 더 누르면 **앞 줄바꿈**을
//!    지우므로 한 줄에 최대 두 번 → N = 2·줄 수 + 1(상한 [`MAX_KILLS`]).
//! 3. `DEL` × **글자 수**(바이트가 아니다) — 백스톱. `Ctrl+U` 가 어디서 멈춰도 커서 앞은 다 지워진다.
//! 4. `paste` — 새 글(빈 글이면 생략 · pytmux-712).
//! 5. 재긁기로 확인 — [`verdict`]. 기한([`VERIFY_DEADLINE`])이 지나도 다르면 **한 번 알린다**.
//!
//! 종전에는 3 뿐이라 **커서가 끝이 아니면** 커서 뒤 글이 새 글 앞에 남았다.
//!
//! ⚠ 커서가 여러 줄 입력의 **앞 줄**에 있으면 1 은 그 줄 끝까지만 간다 — 아래 줄은 남고,
//! 5 가 그것을 잡아 알린다(`↓` 는 마지막 줄에서 히스토리로 새므로 쓰지 않는다).

use std::time::Duration;

/// `Ctrl+E` — 줄 끝으로.
pub const CTRL_E: u8 = 0x05;
/// `Ctrl+U` — 줄 처음까지 지움.
pub const CTRL_U: u8 = 0x15;
/// 백스페이스.
pub const DEL: u8 = 0x7f;

/// 줄마다 드는 `Ctrl+U` 수(정본 `KILLS_PER_LINE`) — 줄 처음에서 한 번 더 = 앞 줄바꿈.
pub const KILLS_PER_LINE: usize = 2;
/// 덧붙이는 `Ctrl+U` 여유(정본 `KILLS_EXTRA`).
pub const KILLS_EXTRA: usize = 1;
/// `Ctrl+U` 반복의 상한(정본 `MAX_KILLS`).
pub const MAX_KILLS: usize = 512;

/// 확인 기한(정본 `VERIFY_DEADLINE`).
pub const VERIFY_DEADLINE: Duration = Duration::from_millis(2000);

/// Claude Code 가 긴 붙여넣기를 접어 보이는 자리표시자 — 보이면 화면 글로는 못 잰다.
pub const PASTE_PLACEHOLDER: &str = "[Pasted text #";

/// 줄 끝 비교에서 무시하는 공백(정본 `_WS` — `char::is_whitespace` 와 파이썬 `isspace` 가
/// 갈리는 자리를 피하려고 집합을 못박는다).
pub const WS: [char; 3] = [' ', '\t', '\u{a0}'];

/// 재긁기 한 번의 판정.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// 화면 글 == 기대 글.
    Ok,
    /// 아직 다르다(화면이 덜 따라왔거나 잔여가 있다).
    Pending,
    /// 화면으로는 잴 수 없다(긁기 불가 · 자리표시자).
    Unknown,
}

impl Verdict {
    /// 정본의 이름(`ok`·`pending`·`unknown`) — 픽스처 대조용.
    pub fn name(self) -> &'static str {
        match self {
            Verdict::Ok => "ok",
            Verdict::Pending => "pending",
            Verdict::Unknown => "unknown",
        }
    }
}

/// `Ctrl+U` 를 몇 번 보낼까 — 2·줄 수 + 1, 상한 [`MAX_KILLS`].
pub fn kill_count(old: &str) -> usize {
    let lines = old.matches('\n').count() + 1;
    (KILLS_PER_LINE * lines + KILLS_EXTRA).min(MAX_KILLS)
}

/// 입력칸에 `old` 가 들어 있을 때 그것을 통째로 비우는 바이트. 빈 글이면 빈 벡터.
pub fn clear_bytes(old: &str) -> Vec<u8> {
    if old.is_empty() {
        return Vec::new();
    }
    let kills = kill_count(old);
    let chars = old.chars().count();
    let mut out = Vec::with_capacity(1 + kills + chars);
    out.push(CTRL_E);
    out.extend(std::iter::repeat_n(CTRL_U, kills));
    out.extend(std::iter::repeat_n(DEL, chars));
    out
}

/// 비교용 — 줄 끝 공백과 앞뒤 빈 줄을 지운다(정본 `normalize`).
pub fn normalize(text: &str) -> String {
    let text = text.replace("\r\n", "\n");
    let joined = text
        .split('\n')
        .map(|line| line.trim_end_matches(WS))
        .collect::<Vec<_>>()
        .join("\n");
    joined
        .trim_matches(|c: char| c == '\n' || WS.contains(&c))
        .to_owned()
}

/// 재긁기 한 번의 판정(정본 `verdict`). `scraped` 가 `None` 이면 잴 수 없다.
pub fn verdict(expected: &str, scraped: Option<&str>) -> Verdict {
    let Some(scraped) = scraped else {
        return Verdict::Unknown;
    };
    if scraped.contains(PASTE_PLACEHOLDER) && !expected.contains(PASTE_PLACEHOLDER) {
        return Verdict::Unknown;
    }
    if normalize(scraped) == normalize(expected) {
        Verdict::Ok
    } else {
        Verdict::Pending
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Claude Code 입력칸의 줄 편집 규칙을 흉내 낸 가짜(정본 시험 `_FakeClaudeInput` 과 같은 규칙).
    struct FakeInput {
        text: Vec<char>,
        cur: usize,
    }

    impl FakeInput {
        fn new(text: &str, cur: usize) -> Self {
            Self { text: text.chars().collect(), cur }
        }

        fn feed(mut self, bytes: &[u8]) -> Self {
            for ch in String::from_utf8_lossy(bytes).chars() {
                let c = self.cur;
                match ch {
                    '\u{5}' => {
                        self.cur = (c..self.text.len())
                            .find(|&i| self.text[i] == '\n')
                            .unwrap_or(self.text.len());
                    }
                    '\u{15}' => {
                        if c > 0 && self.text[c - 1] == '\n' {
                            self.text.remove(c - 1);
                            self.cur = c - 1;
                        } else {
                            let start = (0..c).rev().find(|&i| self.text[i] == '\n').map_or(0, |i| i + 1);
                            self.text.drain(start..c);
                            self.cur = start;
                        }
                    }
                    '\u{7f}' => {
                        if c > 0 {
                            self.text.remove(c - 1);
                            self.cur = c - 1;
                        }
                    }
                    other => {
                        self.text.insert(c, other);
                        self.cur = c + 1;
                    }
                }
            }
            self
        }

        fn text(&self) -> String {
            self.text.iter().collect()
        }
    }

    #[test]
    fn the_bytes_are_ctrl_e_then_ctrl_u_then_backspaces_by_characters() {
        assert!(clear_bytes("").is_empty());
        assert_eq!(clear_bytes("한글"), [&[CTRL_E][..], &[CTRL_U; 3], &[DEL; 2]].concat());
        assert_eq!(kill_count(&"\n".repeat(10_000)), MAX_KILLS);
    }

    #[test]
    fn a_mid_line_cursor_leaves_no_residue() {
        let old = "hello world";
        // 종전 방식(대조군) — 커서 뒤 글이 남는다.
        let legacy = FakeInput::new(old, 5).feed(&vec![DEL; old.chars().count()]).feed(b"new");
        assert_eq!(legacy.text(), "new world");
        for cur in 0..=old.chars().count() {
            let f = FakeInput::new(old, cur).feed(&clear_bytes(old));
            assert_eq!(f.text(), "", "커서 {cur}");
        }
        let multi = "첫 줄\n\n셋째 줄 끝";
        let cur = multi.chars().count() - 3;
        assert_eq!(FakeInput::new(multi, cur).feed(&clear_bytes(multi)).text(), "");
    }

    #[test]
    fn an_upper_line_cursor_leaves_lines_below_and_the_verdict_sees_it() {
        let f = FakeInput::new("a\nb\nc", 0).feed(&clear_bytes("a\nb\nc")).feed(b"X");
        assert_ne!(f.text(), "X");
        assert_eq!(verdict("X", Some(&f.text())), Verdict::Pending);
    }
}

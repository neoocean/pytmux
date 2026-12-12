//! 프롬프트 «통째 대체» — 자식(Claude Code) 입력칸의 글 전체를 새 글로 바꾸는 한 벌(pytmux-854).
//!
//! 정본은 `pytmuxlib/promptreplace.py` 이고 이 모듈은 그 규칙을 옮긴 것이다. 두 클라가
//! **같은 바이트**를 보낸다(pytmux-185 — 같은 기능은 같게 군다). 상수와 골든 사례의 원천은
//! 언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` 이고, `tests/prompt_replace_conformance.rs`
//! 가 그것을 옮긴 픽스처(`scripts/gen_prompt_replace_fixture.py`)로 이 모듈을 잰다.
//!
//! # 차례
//!
//! 1. `End` × M — 커서를 **버퍼 끝**으로. 실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09`
//!    §2 · Claude Code v2.1.337)으로 Claude 의 `End` 는 「줄 끝 — 이미 줄 끝이면 **아랫줄 끝**」이고
//!    버퍼 끝에서는 무동작이다 → 어디서 시작해도 줄 수 번이면 끝. M = 줄 수 + [`ENDS_EXTRA`]
//!    (상한 [`MAX_ENDS`]).
//! 2. `Ctrl+U` × N — 버퍼 끝에서 거꾸로. 실측으로 한 번에 **반 줄씩**(줄 내용 → 앞 줄바꿈 → …)
//!    이라 N 줄에 2N−1 번 → 여유 2 를 얹어 N = 2·줄 수 + 1(상한 [`MAX_KILLS`]).
//! 3. `DEL` × **글자 수**(바이트가 아니다) — 백스톱. 커서가 끝이면 이것만으로도 다 지워진다.
//! 4. `paste` — 새 글(빈 글이면 생략 · pytmux-712).
//!
//! ★ 1~3 을 **한 번에 쓰지 않는다**(pytmux-861 결함 A) — [`clear_stages`] 가 단계로 자르고 보내는 쪽이
//! 단계마다 화면 정착을 기다린다. 실측(Claude Code v2.1.337 · Windows ConPTY): 비우기 + 붙여넣기를 한
//! 쓰기로 보내면 62 바이트까지는 맞고 66 바이트부터 **앞 3글자가 남았다** · 144자 글은 비우기만 한 쓰기로
//! 보내도 `Lor` 가 남았다 · 같은 바이트를 End → 정착 → Ctrl+U → 정착 → DEL 로 나누면 깨끗이 빈다. 상자가
//! 비면([`is_empty_box`] — 안내 글자 `Try "…"` 포함) 남은 단계를 건너뛰고 붙인다.
//! 5. 재긁기로 확인 — [`verdict`]. 기한([`VERIFY_DEADLINE`])이 지나도 다르면 **한 번 알린다**.
//!
//! 종전(p4 88769)의 1 은 `Ctrl+E` 한 번이었다 — 실측으로 그것은 **현재 줄 끝**뿐이라 커서가
//! 여러 줄 입력의 위쪽 줄에 있으면 아래 줄이 남았다. `→`/`↓` 반복은 fullscreen Claude 가 방향키
//! 묶음을 마우스 휠로 의심해서(실측 §4) 쓰지 않는다. `Ctrl+End` 는 무반응이다.
//!
//! ⚠ 못 잰 것: 소프트랩 줄에서 `End` 가 논리 줄 단위인지 화면 행 단위인지 — 화면 행이면 M 이
//! 모자랄 수 있고, 그 자리는 5 가 잡아 알린다.

use std::time::Duration;

/// `End` 키(`CSI F`) — 줄 끝, 이미 줄 끝이면 아랫줄 끝으로(실측).
pub const END: &[u8] = b"\x1b[F";
/// 줄 수에 덧붙이는 `End` 여유(정본 `ENDS_EXTRA`).
pub const ENDS_EXTRA: usize = 2;
/// `End` 반복의 상한(정본 `MAX_ENDS`).
pub const MAX_ENDS: usize = 512;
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

/// 단계 비우기 — 한 쓰기의 상한(정본 `STAGE_MAX_BYTES` · pytmux-861 결함 A).
pub const STAGE_MAX_BYTES: usize = 32;
/// 단계를 보낸 뒤 이만큼 아무 반응이 없으면 다음 단계로(정본 `STAGE_SETTLE`).
pub const STAGE_SETTLE: Duration = Duration::from_millis(300);

/// 빈 입력칸의 안내 글자(정본 `HINT_PREFIX`·`HINT_SUFFIX` · pytmux-861 결함 B) — `Try "…"`.
pub const HINT_PREFIX: &str = "Try \"";
pub const HINT_SUFFIX: &str = "\"";

/// Claude Code 가 긴 붙여넣기를 접어 보이는 자리표시자 — 보이면 화면 글로는 못 잰다.
pub const PASTE_PLACEHOLDER: &str = "[Pasted text #";

/// 줄 끝 비교에서 무시하는 공백(정본 `_WS` — `char::is_whitespace` 와 파이썬 `isspace` 가
/// 갈리는 자리를 피하려고 집합을 못박는다).
pub const WS: [char; 3] = [' ', '\t', '\u{a0}'];

// ── 정확 채널(pytmux-857) ─────────────────────────────────────────────────
// 작성창 인계·적용이 Claude 의 Ctrl+G 외부 편집기에 심은 pytmux 도우미로 **정확한 버퍼**를
// 읽고 통째로 바꾼다(서버 `pytmuxlib/claude/exactedit.py`). 값의 원천은 스펙의 `exact` 칸.

/// 클라 → 서버 action(정본 `EXACT_ACTION`).
pub const EXACT_ACTION: &str = "claude_exact";
/// 서버 → 클라 회신의 `t`(정본 `EXACT_MSG`).
pub const EXACT_MSG: &str = "claude_exact";
/// 읽기 · 쓰기(정본 `EXACT_OPS`).
pub const EXACT_READ: &str = "read";
pub const EXACT_WRITE: &str = "write";
/// 성공 사유(정본 `EXACT_OK`).
pub const EXACT_OK: &str = "ok";
/// 쓰기 직전 버퍼가 기대와 달라 안 덮었다 → 적용을 멈추고 알린다(정본 `EXACT_CHANGED`).
pub const EXACT_CHANGED: &str = "changed";
/// 서버가 낼 수 있는 사유 전부(정본 `EXACT_REASONS` — 적합성 대조용).
pub const EXACT_REASONS: [&str; 10] = [
    "ok", "not_armed", "remote", "no_pane", "busy", "bad", "timeout", "changed", "failed",
    "too_large",
];
/// 서버 회신이 끝내 안 올 때 스스로 종전 경로로 떨어지는 기한(정본 `EXACT_GUARD`).
pub const EXACT_GUARD: Duration = Duration::from_millis(8000);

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

/// 논리 줄 수 — 줄바꿈 수 + 1.
pub fn line_count(old: &str) -> usize {
    old.matches('\n').count() + 1
}

/// `End` 를 몇 번 보낼까 — 줄 수 + [`ENDS_EXTRA`], 상한 [`MAX_ENDS`]. 버퍼 끝의 남는 `End` 는
/// 무동작이다(실측).
pub fn end_count(old: &str) -> usize {
    (line_count(old) + ENDS_EXTRA).min(MAX_ENDS)
}

/// `Ctrl+U` 를 몇 번 보낼까 — 2·줄 수 + 1(실측 필요량 2N−1 + 여유 2), 상한 [`MAX_KILLS`].
pub fn kill_count(old: &str) -> usize {
    (KILLS_PER_LINE * line_count(old) + KILLS_EXTRA).min(MAX_KILLS)
}

/// 입력칸에 `old` 가 들어 있을 때 그것을 통째로 비우는 바이트. 빈 글이면 빈 벡터.
pub fn clear_bytes(old: &str) -> Vec<u8> {
    if old.is_empty() {
        return Vec::new();
    }
    let ends = end_count(old);
    let kills = kill_count(old);
    let chars = old.chars().count();
    let mut out = Vec::with_capacity(ends * END.len() + kills + chars);
    for _ in 0..ends {
        out.extend_from_slice(END);
    }
    out.extend(std::iter::repeat_n(CTRL_U, kills));
    out.extend(std::iter::repeat_n(DEL, chars));
    out
}

fn chunks(key: &[u8], mut n: usize, out: &mut Vec<Vec<u8>>) {
    let per = (STAGE_MAX_BYTES / key.len()).max(1);
    while n > 0 {
        let k = per.min(n);
        out.push(key.repeat(k));
        n -= k;
    }
}

/// [`clear_bytes`] 를 **단계로** 자른 것(정본 `clear_stages` · pytmux-861 결함 A) — 이어 붙이면
/// `clear_bytes(old)` 다. 단계 하나 = 같은 키 하나의 되풀이이고 [`STAGE_MAX_BYTES`] 이하다.
pub fn clear_stages(old: &str) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    if old.is_empty() {
        return out;
    }
    chunks(END, end_count(old), &mut out);
    chunks(&[CTRL_U], kill_count(old), &mut out);
    chunks(&[DEL], old.chars().count(), &mut out);
    out
}

/// 이 단계가 `End` 묶음인가(정본 `is_end_stage`) — 커서가 이미 버퍼 끝이면 보내는 쪽이 건너뛴다.
pub fn is_end_stage(stage: &[u8]) -> bool {
    stage.starts_with(END)
}

/// 긁은 글이 **빈 입력칸** 인가(정본 `is_empty_box` · pytmux-861 결함 B) — 빈 글 또는 안내 글자
/// `Try "…"`. ⚠ 기대 글이 빈 판정에서만 쓴다.
pub fn is_empty_box(text: Option<&str>) -> bool {
    let Some(text) = text else {
        return false;
    };
    let t = normalize(text);
    if t.is_empty() {
        return true;
    }
    if t.len() < HINT_PREFIX.len() + HINT_SUFFIX.len()
        || !t.starts_with(HINT_PREFIX)
        || !t.ends_with(HINT_SUFFIX)
    {
        return false;
    }
    let inner = &t[HINT_PREFIX.len()..t.len() - HINT_SUFFIX.len()];
    !inner.contains('"') && !inner.contains('\n')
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
    } else if normalize(expected).is_empty() && is_empty_box(Some(scraped)) {
        Verdict::Ok // 비운 칸에 Claude 가 안내 글자를 그렸다(pytmux-861 결함 B)
    } else {
        Verdict::Pending
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Claude Code 입력칸의 줄 편집 규칙을 흉내 낸 가짜(정본 시험 `_FakeClaudeInput` 과 같은 규칙 ·
    /// 실측 `pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §2):
    /// `Ctrl+E` = **현재 줄** 끝(반복해도 그 줄) · `End` = 줄 끝, 이미 줄 끝이면 아랫줄 끝 ·
    /// `Ctrl+U` = 줄 처음까지, 줄 처음이면 앞 줄바꿈 하나 · `DEL` = 앞 글자 하나.
    struct FakeInput {
        text: Vec<char>,
        cur: usize,
    }

    impl FakeInput {
        fn new(text: &str, cur: usize) -> Self {
            Self { text: text.chars().collect(), cur }
        }

        fn line_end(&self, from: usize) -> usize {
            (from..self.text.len()).find(|&i| self.text[i] == '\n').unwrap_or(self.text.len())
        }

        fn feed(mut self, bytes: &[u8]) -> Self {
            let chars: Vec<char> = String::from_utf8_lossy(bytes).chars().collect();
            let mut i = 0;
            while i < chars.len() {
                let c = self.cur;
                match chars[i] {
                    '\u{1b}' if chars.get(i + 1) == Some(&'[') && chars.get(i + 2) == Some(&'F') => {
                        i += 2;
                        let le = self.line_end(c);
                        self.cur = if le > c {
                            le
                        } else if c < self.text.len() {
                            self.line_end(c + 1)
                        } else {
                            c
                        };
                    }
                    '\u{5}' => self.cur = self.line_end(c),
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
                i += 1;
            }
            self
        }

        fn text(&self) -> String {
            self.text.iter().collect()
        }
    }

    #[test]
    fn the_bytes_are_ends_then_ctrl_u_then_backspaces_by_characters() {
        assert!(clear_bytes("").is_empty());
        let mut want = END.repeat(3);
        want.extend([CTRL_U; 3]);
        want.extend([DEL; 2]);
        assert_eq!(clear_bytes("한글"), want);
        assert_eq!(end_count("a\nb\nc"), 5);
        assert_eq!(kill_count(&"\n".repeat(10_000)), MAX_KILLS);
        assert_eq!(end_count(&"\n".repeat(10_000)), MAX_ENDS);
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
    }

    /// ★ 실측이 뒤집은 자리 — 커서가 여러 줄 입력의 **어느 줄 어느 칸**에 있어도 통째로 빈다.
    /// `Ctrl+E` 한 번(종전 차례)이면 위쪽 줄에서 아래 줄이 남는다(대조군).
    #[test]
    fn any_cursor_in_a_multiline_prompt_is_fully_cleared() {
        for old in ["first line one\nsecond line two\nthird line three", "첫 줄\n\n셋째 줄 끝", "a\nb\nc\n"] {
            let n = old.chars().count();
            for cur in 0..=n {
                let f = FakeInput::new(old, cur).feed(&clear_bytes(old)).feed("X".as_bytes());
                assert_eq!(f.text(), "X", "{old:?} 커서 {cur}");
            }
        }
        // 대조군 — 종전 `Ctrl+E` 한 번 차례로는 첫 줄 커서에서 아래 줄이 남는다.
        let old = "a\nb\nc";
        let mut legacy = vec![0x05];
        legacy.extend(std::iter::repeat_n(CTRL_U, kill_count(old)));
        legacy.extend(std::iter::repeat_n(DEL, old.chars().count()));
        let f = FakeInput::new(old, 0).feed(&legacy).feed(b"X");
        assert_ne!(f.text(), "X");
        assert_eq!(verdict("X", Some(&f.text())), Verdict::Pending);
    }
}

//! 패널에 친 바이트를 글쇠로 가른다. 프롬프트 추적·`exit!`·프롬프트 기록이 같은 규칙을 쓴다.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Key {
    /// 제어 시퀀스 하나. `bare` 면 ESC 뒤에 아무것도 없거나 또 ESC 다 — 사람이 누른 Esc 일 수 있다.
    Escape { bare: bool },
    /// LF. 제출하지 않는 줄바꿈이다.
    Newline,
    Enter,
    Back,
    Ctrl(char),
    Char(char),
}

/// 깨진 UTF-8 은 버린다.
pub fn decode(data: &[u8]) -> String {
    data.utf8_chunks().map(|c| c.valid()).collect()
}

pub fn keys(data: &[u8]) -> Vec<Key> {
    let text = decode(data);
    let mut out = Vec::new();
    let mut it = text.chars().peekable();
    while let Some(c) = it.next() {
        out.push(match c {
            '\u{1b}' => {
                let next = it.next();
                if next == Some('[') {
                    // CSI 의 끝 글자까지.
                    let _ = it.by_ref().find(|c| ('\u{40}'..='\u{7e}').contains(c));
                }
                Key::Escape { bare: matches!(next, None | Some('\u{1b}')) }
            }
            '\n' => Key::Newline,
            '\r' => Key::Enter,
            '\u{8}' | '\u{7f}' => Key::Back,
            c if c < ' ' => Key::Ctrl(c),
            c => Key::Char(c),
        });
    }
    out
}

/// 마지막 `n` 글자만 남긴다.
pub fn keep_last(s: &mut String, n: usize) {
    let drop = s.chars().count().saturating_sub(n);
    if let Some((at, _)) = s.char_indices().nth(drop)
        && drop > 0
    {
        s.drain(..at);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn control_sequences_are_one_key_and_broken_bytes_are_dropped() {
        assert_eq!(
            keys(b"a\x1b[1;5Ab\x1bOc\x1b"),
            [
                Key::Char('a'),
                Key::Escape { bare: false },
                Key::Char('b'),
                Key::Escape { bare: false },
                Key::Char('c'),
                Key::Escape { bare: true },
            ]
        );
        assert_eq!(keys(b"\xff\x7f\x03\r\n"), [Key::Back, Key::Ctrl('\u{3}'), Key::Enter, Key::Newline]);
        assert_eq!(keys(b"\x1b[12"), [Key::Escape { bare: false }]);
    }

    #[test]
    fn keeping_the_tail_cuts_on_characters() {
        let mut s = "가나다라".to_owned();
        keep_last(&mut s, 2);
        assert_eq!(s, "다라");
        keep_last(&mut s, 5);
        assert_eq!(s, "다라");
    }
}

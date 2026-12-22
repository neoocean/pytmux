//! G0/G1 문자셋 치환. 정본 `vtconst.LAT1_MAP`·`VT100_MAP`.
//!
//! UTF-8 모드에서는 파서가 SI/SO 와 `ESC (` 를 무시하므로 여기 닿는 길은 `ESC % @` 로 UTF-8 을
//! 끈 뒤의 SO 하나뿐이다(G1 의 처음 값이 VT100 이다).

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Charset {
    Latin1,
    Vt100,
}

impl Charset {
    pub(crate) fn map(self, c: char) -> char {
        if self == Charset::Latin1 {
            return c;
        }
        match c {
            '+' => '→',
            ',' => '←',
            '-' => '↑',
            '.' => '↓',
            '0' => '█',
            '_' => '\u{a0}',
            '`'..='~' => {
                const LINES: [char; 31] = [
                    '◆', '▒', '␉', '␌', '␍', '␊', '°', '±', '░', '␋', '┘', '┐', '┌', '└', '┼',
                    '⎺', '⎻', '─', '⎼', '⎽', '├', '┤', '┴', '┬', '│', '≤', '≥', 'π', '≠', '£',
                    '·',
                ];
                LINES.get(c as usize - 0x60).copied().unwrap_or(c)
            }
            _ => c,
        }
    }
}

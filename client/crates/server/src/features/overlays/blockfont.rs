//! 블록 폰트 자산과 고르기 규칙. 정본 `pytmuxlib/blockfont.py`.

/// 글자 한 벌: 숫자 열 개 + 콜론.
#[derive(Debug, PartialEq, Eq)]
pub struct Font {
    pub rows: usize,
    pub cols: usize,
    glyphs: [&'static [&'static str]; 11],
}

/// 반칸 글자(3행 · 3칸).
pub static SMALL: Font = Font {
    rows: 3,
    cols: 3,
    glyphs: [
        &["█▀█", "█ █", "▀▀▀"],
        &["  █", "  █", "  ▀"],
        &["▀▀█", "█▀▀", "▀▀▀"],
        &["▀▀█", "▀▀█", "▀▀▀"],
        &["█ █", "▀▀█", "  ▀"],
        &["█▀▀", "▀▀█", "▀▀▀"],
        &["█▀▀", "█▀█", "▀▀▀"],
        &["▀▀█", "  █", "  ▀"],
        &["█▀█", "█▀█", "▀▀▀"],
        &["█▀█", "▀▀█", "▀▀▀"],
        &[" ▄ ", " ▄ ", "   "],
    ],
};

/// 한 칸 = 한 픽셀(5행 · 6칸). 셀이 세로로 길어 픽셀 하나가 가로 두 칸이다.
pub static BIG: Font = Font {
    rows: 5,
    cols: 6,
    glyphs: [
        &["██████", "██  ██", "██  ██", "██  ██", "██████"],
        &["    ██", "    ██", "    ██", "    ██", "    ██"],
        &["██████", "    ██", "██████", "██    ", "██████"],
        &["██████", "    ██", "██████", "    ██", "██████"],
        &["██  ██", "██  ██", "██████", "    ██", "    ██"],
        &["██████", "██    ", "██████", "    ██", "██████"],
        &["██████", "██    ", "██████", "██  ██", "██████"],
        &["██████", "    ██", "    ██", "    ██", "    ██"],
        &["██████", "██  ██", "██████", "██  ██", "██████"],
        &["██████", "██  ██", "██████", "    ██", "██████"],
        &["      ", "  ██  ", "      ", "  ██  ", "      "],
    ],
};

impl Font {
    /// `text` 를 한 칸 간격으로 늘어놓은 `row` 번째 줄. 모르는 글자는 빈칸이다.
    pub fn line(&self, text: &str, row: usize) -> String {
        let glyph = |c: char| {
            let i = if c == ':' { 10 } else { c.to_digit(10)? as usize };
            self.glyphs.get(i)?.get(row).map(|s| (*s).to_owned())
        };
        text.chars()
            .map(|c| glyph(c).unwrap_or_else(|| " ".repeat(self.cols)))
            .collect::<Vec<_>>()
            .join(" ")
    }

    /// 글자 `n` 개를 한 칸 간격으로 늘어놓은 폭.
    pub fn width(&self, n: usize) -> i64 {
        (n * self.cols + n.saturating_sub(1)) as i64
    }
}

/// 이어진 **비공백** 덩어리와 그 x 자리. 글리프의 공백은 «쓰지 않는다» 는 뜻이라 뒤가 비친다.
pub fn segments(line: &str) -> Vec<(i64, String)> {
    let mut out: Vec<(i64, String)> = Vec::new();
    let mut open = false;
    for (x, c) in line.chars().enumerate() {
        if c == ' ' {
            open = false;
            continue;
        }
        match out.last_mut().filter(|_| open) {
            Some((_, seg)) => seg.push(c),
            None => out.push((x as i64, c.to_string())),
        }
        open = true;
    }
    out
}

/// 자리에 맞는 폰트. 큰 것이 안 들어가면 작은 것이다(그마저 안 들어가는지는 부른 쪽이 본다).
pub fn font_for(w: i64, h: i64, chars: usize) -> &'static Font {
    if w >= BIG.width(chars) && h >= BIG.rows as i64 { &BIG } else { &SMALL }
}

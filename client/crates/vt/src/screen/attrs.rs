//! 색·스타일과 그 인터닝 표. 정본 `nativescreen.Char` 의 글자 뺀 필드 열둘과
//! `vtconst.py` 의 색 표, `protocol.conv_color`.
//!
//! 셀은 스타일을 4바이트 번호로만 든다. 번호는 화면 하나 안에서만 뜻이 있고, 표가 커지면
//! 화면이 쓰이는 것만 남기고 다시 매긴다(`Screen::maybe_gc`).

use std::borrow::Cow;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::Arc;

/// 색 하나. 정본은 문자열("default"·이름·6자리 hex)로 든다 — 여기서는 정수로 압축하고 글은
/// 나갈 때만 짓는다. 맨 위 바이트가 갈래: 0 = 기본, 1 = 이름, 2 = RGB(성분마다 14비트 —
/// 파서가 9999 까지 넘기고 정본은 그것을 `{:02x}` 로 그대로 적는다).
#[derive(Clone, Copy, PartialEq, Eq, Hash, Default, Debug)]
pub struct Color(u64);

/// 이름 색의 정본 철자. 0..8 = 보통, 8..16 = 밝은 색, 16 = pyte 가 물려준 오타(배경 105).
const NAMES: [&str; 17] = [
    "black", "red", "green", "brown", "blue", "magenta", "cyan", "white",
    "brightblack", "brightred", "brightgreen", "brightbrown",
    "brightblue", "brightmagenta", "brightcyan", "brightwhite",
    "bfightmagenta",
];

/// 와이어로 나가는 철자(`conv_color`). 오타는 정본도 그대로 내보낸다.
const WIRE_NAMES: [&str; 17] = [
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
    "bright_black", "bright_red", "bright_green", "bright_brown",
    "bright_blue", "bright_magenta", "bright_cyan", "bright_white",
    "bfightmagenta",
];

impl Color {
    pub const DEFAULT: Color = Color(0);
    pub const BLACK: Color = Color::named(0);
    /// 이름은 `brown` 이고 와이어에서는 `yellow` 다.
    pub const BROWN: Color = Color::named(3);
    /// `CSI 105 m` — 정본의 오타 이름.
    pub const TYPO_MAGENTA: Color = Color::named(16);

    pub const fn named(n: u8) -> Color {
        Color((1 << 56) | n as u64)
    }

    pub const fn rgb(r: u32, g: u32, b: u32) -> Color {
        Color((2 << 56) | ((r as u64 & 0x3fff) << 28) | ((g as u64 & 0x3fff) << 14) | (b as u64 & 0x3fff))
    }

    pub const fn hex(v: u32) -> Color {
        Color::rgb((v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff)
    }

    /// 256색 표(`vtpalette.py`). 표 밖이면 `None` — 정본은 `IndexError` 를 삼키고 색을 안 바꾼다.
    pub fn indexed(n: u32) -> Option<Color> {
        const BASE: [u32; 16] = [
            0x000000, 0xcd0000, 0x00cd00, 0xcdcd00, 0x0000ee, 0xcd00cd, 0x00cdcd, 0xe5e5e5,
            0x7f7f7f, 0xff0000, 0x00ff00, 0xffff00, 0x5c5cff, 0xff00ff, 0x00ffff, 0xffffff,
        ];
        const CUBE: [u32; 6] = [0x00, 0x5f, 0x87, 0xaf, 0xd7, 0xff];
        match n {
            0..=15 => Some(Color::hex(BASE[n as usize])),
            16..=231 => {
                let i = n - 16;
                Some(Color::rgb(
                    CUBE[(i / 36 % 6) as usize],
                    CUBE[(i / 6 % 6) as usize],
                    CUBE[(i % 6) as usize],
                ))
            }
            232..=255 => {
                let v = 8 + (n - 232) * 10;
                Some(Color::rgb(v, v, v))
            }
            _ => None,
        }
    }

    pub fn is_default(self) -> bool {
        self.0 == 0
    }

    fn name_index(self) -> Option<usize> {
        (self.0 >> 56 == 1).then_some((self.0 & 0xff) as usize)
    }

    /// RGB 성분. 이름 색·기본색이면 `None`.
    pub fn components(self) -> Option<(u32, u32, u32)> {
        (self.0 >> 56 == 2).then(|| {
            let v = self.0;
            ((v >> 28 & 0x3fff) as u32, (v >> 14 & 0x3fff) as u32, (v & 0x3fff) as u32)
        })
    }

    /// 정본 셀이 드는 문자열 그대로.
    pub fn canon(self) -> Cow<'static, str> {
        if let Some(i) = self.name_index() {
            return Cow::Borrowed(NAMES.get(i).copied().unwrap_or("default"));
        }
        match self.components() {
            Some((r, g, b)) => Cow::Owned(format!("{r:02x}{g:02x}{b:02x}")),
            None => Cow::Borrowed("default"),
        }
    }

    /// 와이어 철자(`conv_color`). 기본색이면 `None`.
    pub fn wire(self) -> Option<Cow<'static, str>> {
        if let Some(i) = self.name_index() {
            return WIRE_NAMES.get(i).map(|s| Cow::Borrowed(*s));
        }
        self.components().map(|(r, g, b)| {
            if r < 256 && g < 256 && b < 256 {
                Cow::Owned(format!("#{r:02x}{g:02x}{b:02x}"))
            } else {
                // 성분이 255 를 넘으면 여섯 자리가 아니라서 정본이 `#` 을 안 붙인다.
                Cow::Owned(format!("{r:02x}{g:02x}{b:02x}"))
            }
        })
    }

    /// SGR 코드로 되돌린다(`model._sgr_color`). 되돌릴 수 없는 색은 비운다.
    pub fn sgr_codes(self, background: bool) -> Vec<u32> {
        let off = if background { 10 } else { 0 };
        if let Some(i) = self.name_index() {
            let i = if i == 16 { 13 } else { i as u32 }; // 오타 이름은 밝은 자홍으로 읽는다
            return vec![if i < 8 { 30 + off + i } else { 90 + off + (i - 8) }];
        }
        match self.components() {
            Some((r, g, b)) if r < 256 && g < 256 && b < 256 => vec![38 + off, 2, r, g, b],
            _ => Vec::new(),
        }
    }

    pub(crate) fn encode(self, out: &mut Vec<u8>) {
        if let Some(i) = self.name_index() {
            out.push(i as u8);
        } else if let Some((r, g, b)) = self.components() {
            if r < 256 && g < 256 && b < 256 {
                out.extend_from_slice(&[0x80, r as u8, g as u8, b as u8]);
            } else {
                out.push(0x81);
                for v in [r, g, b] {
                    out.extend_from_slice(&(v as u16).to_le_bytes());
                }
            }
        } else {
            out.push(0x82);
        }
    }

    pub(crate) fn decode(buf: &[u8], pos: &mut usize) -> Color {
        let mut take = || {
            let b = buf.get(*pos).copied().unwrap_or(0);
            *pos += 1;
            b as u32
        };
        match take() {
            0x80 => {
                let (r, g, b) = (take(), take(), take());
                Color::rgb(r, g, b)
            }
            0x81 => {
                let mut v = [0u32; 3];
                for slot in &mut v {
                    *slot = take() | take() << 8;
                }
                Color::rgb(v[0], v[1], v[2])
            }
            n if n < 17 => Color::named(n as u8),
            _ => Color::DEFAULT,
        }
    }
}

pub const BOLD: u8 = 1;
pub const ITALIC: u8 = 2;
pub const UNDER: u8 = 4;
pub const STRIKE: u8 = 8;
pub const REVERSE: u8 = 16;
pub const BLINK: u8 = 32;
pub const DIM: u8 = 64;

/// 셀의 스타일 필드 전부(글자만 뺀 `Char`). `link` 는 링크 표의 «번호 + 1»(0 = 없음)이라
/// 그 표를 가진 쪽(화면·스크롤백 행)과 함께여야 주소가 된다.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Style {
    pub fg: Color,
    pub bg: Color,
    pub ul_color: Color,
    pub link: u32,
    pub flags: u8,
    /// 0 = 단일 · 2 = 이중 · 3 = 물결 · 4 = 점선 · 5 = 파선.
    pub ul_kind: u8,
}

impl std::hash::Hash for Style {
    fn hash<H: Hasher>(&self, h: &mut H) {
        h.write_u64(self.fg.0);
        h.write_u64(self.bg.0);
        h.write_u64(self.ul_color.0);
        h.write_u64((self.link as u64) << 16 | (self.flags as u64) << 8 | self.ul_kind as u64);
    }
}

impl Style {
    pub fn has(&self, flag: u8) -> bool {
        self.flags & flag != 0
    }

    pub fn set(&mut self, flag: u8, on: bool) {
        if on {
            self.flags |= flag;
        } else {
            self.flags &= !flag;
        }
    }

    /// 지운 칸의 스타일(`_erase_char`) — 바탕·전경·반전만 남긴다. 링크도 안 물려받는다.
    pub fn erased(&self) -> Style {
        Style { fg: self.fg, bg: self.bg, flags: self.flags & REVERSE, ..Style::default() }
    }

    /// 셀 스타일 → SGR 문자열(`model._cell_sgr`). 기본이면 빈 문자열.
    pub fn sgr(&self) -> String {
        let mut codes: Vec<String> = Vec::new();
        for (flag, code) in [(BOLD, "1"), (DIM, "2"), (ITALIC, "3")] {
            if self.has(flag) {
                codes.push(code.into());
            }
        }
        if self.has(UNDER) {
            codes.push(format!("4:{}", if self.ul_kind == 0 { 1 } else { self.ul_kind }));
        }
        for (flag, code) in [(REVERSE, "7"), (STRIKE, "9")] {
            if self.has(flag) {
                codes.push(code.into());
            }
        }
        let ul = self.ul_color.sgr_codes(false);
        if !ul.is_empty() {
            codes.push("58".into());
            codes.extend(ul[1..].iter().map(u32::to_string));
        }
        codes.extend(self.fg.sgr_codes(false).iter().map(u32::to_string));
        codes.extend(self.bg.sgr_codes(true).iter().map(u32::to_string));
        if codes.is_empty() {
            return String::new();
        }
        format!("\x1b[0;{}m", codes.join(";"))
    }
}

/// 짧은 고정 크기 열쇠용 해셔(곱하고 접는다). 표 크기가 상한에 묶여 있어 충돌을 일부러 만들어도
/// 비용이 그 상한을 못 넘는다.
#[derive(Default)]
pub struct FastHasher(u64);

impl Hasher for FastHasher {
    fn write(&mut self, bytes: &[u8]) {
        for chunk in bytes.chunks(8) {
            let mut b = [0u8; 8];
            b[..chunk.len()].copy_from_slice(chunk);
            self.write_u64(u64::from_le_bytes(b) ^ (chunk.len() as u64) << 60);
        }
    }

    fn write_u64(&mut self, v: u64) {
        let m = ((self.0 ^ v) as u128).wrapping_mul(0x9e37_79b9_7f4a_7c15_f39c_c060_5ced_c835);
        self.0 = (m as u64) ^ ((m >> 64) as u64);
    }

    fn write_u8(&mut self, v: u8) {
        self.write_u64(v as u64);
    }

    fn write_u32(&mut self, v: u32) {
        self.write_u64(v as u64);
    }

    fn finish(&self) -> u64 {
        self.0
    }
}

pub type FastMap<K, V> = HashMap<K, V, BuildHasherDefault<FastHasher>>;

/// 스타일 번호표. 0 번은 언제나 기본 스타일이다.
pub(crate) struct StyleTable {
    pub(crate) styles: Vec<Style>,
    map: FastMap<Style, u32>,
    pub(crate) links: Vec<Arc<str>>,
    link_map: HashMap<Arc<str>, u32>,
}

impl StyleTable {
    pub(crate) fn new() -> StyleTable {
        let mut t = StyleTable {
            styles: Vec::new(),
            map: FastMap::default(),
            links: Vec::new(),
            link_map: HashMap::new(),
        };
        t.intern(Style::default());
        t
    }

    pub(crate) fn intern(&mut self, s: Style) -> u32 {
        if let Some(&id) = self.map.get(&s) {
            return id;
        }
        let id = self.styles.len() as u32;
        self.styles.push(s);
        self.map.insert(s, id);
        id
    }

    #[inline]
    pub(crate) fn get(&self, id: u32) -> Style {
        self.styles.get(id as usize).copied().unwrap_or_default()
    }

    pub(crate) fn intern_link(&mut self, url: &str) -> u32 {
        if let Some(&id) = self.link_map.get(url) {
            return id;
        }
        let arc: Arc<str> = Arc::from(url);
        self.links.push(arc.clone());
        let id = self.links.len() as u32;
        self.link_map.insert(arc, id);
        id
    }

    /// 쓰이는 번호(`live`)만 남긴 새 표와 옛 번호 → 새 번호 표. `pens` 는 번호 없이 값으로 든
    /// 스타일(펜·저장된 커서)이라 링크 번호만 고친다.
    pub(crate) fn compact(&mut self, live: &[bool], pens: &mut [&mut Style]) -> Vec<u32> {
        let old = std::mem::replace(self, StyleTable::new());
        let relink = |t: &mut StyleTable, s: &mut Style| {
            if s.link != 0 {
                s.link = match old.links.get(s.link as usize - 1) {
                    Some(url) => t.intern_link(url),
                    None => 0,
                };
            }
        };
        for pen in pens.iter_mut() {
            relink(self, pen);
        }
        old.styles
            .iter()
            .enumerate()
            .map(|(i, s)| {
                if !live.get(i).copied().unwrap_or(false) {
                    return 0;
                }
                let mut s = *s;
                relink(self, &mut s);
                self.intern(s)
            })
            .collect()
    }
}

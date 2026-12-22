//! 256색 표(정본 `vtpalette.py` 의 `FG_BG_256`)와 색인 포맷(`f=8/16`)의 고정 팔레트.

/// 0..15 — 정본 `_FG_BG_256` 첫머리.
const BASE16: [u32; 16] = [
    0x000000, 0xcd0000, 0x00cd00, 0xcdcd00, 0x0000ee, 0xcd00cd, 0x00cdcd, 0xe5e5e5, 0x7f7f7f,
    0xff0000, 0x00ff00, 0xffff00, 0x5c5cff, 0xff00ff, 0x00ffff, 0xffffff,
];
const CUBE: [u32; 6] = [0x00, 0x5f, 0x87, 0xaf, 0xd7, 0xff];

const fn build() -> [u32; 256] {
    let mut out = [0u32; 256];
    let mut i = 0;
    while i < 256 {
        out[i] = if i < 16 {
            BASE16[i]
        } else if i < 232 {
            let k = i - 16;
            CUBE[k / 36] << 16 | CUBE[(k / 6) % 6] << 8 | CUBE[k % 6]
        } else {
            let v = 8 + (i as u32 - 232) * 10;
            v << 16 | v << 8 | v
        };
        i += 1;
    }
    out
}

/// `38;5;n` 의 RGB(`0xRRGGBB`).
pub(crate) const FG_BG_256: [u32; 256] = build();

/// 색인 포맷에서 248..255 가 뜻하는 kitty 기본 특수색.
const SPECIAL: [u32; 8] = [
    0x000000, 0xdddddd, 0xfffacd, 0x000000, 0xcccccc, 0x111111, 0x0087bd, 0xdddddd,
];

/// 색인 바이트 하나의 RGB.
pub(crate) fn indexed_rgb(i: u8) -> [u8; 3] {
    let v = if i < 248 { FG_BG_256[i as usize] } else { SPECIAL[i as usize - 248] };
    [(v >> 16) as u8, (v >> 8) as u8, v as u8]
}

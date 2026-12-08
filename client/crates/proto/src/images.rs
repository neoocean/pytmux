//! kitty 그래픽 배치(pytmux-793 S2) — 서버의 `img-put`·`img-place`·`img-data` 를 접는 상태.
//!
//! 와이어의 정본은 `pytmuxlib/serverio.py` 의 `_append_img_frames`·`_handle_img_get` 머리말이다
//! (설계 SSOT = 트래커 pytmux-793 댓글 §3-3). 서버는 `caps` 에 `img` 를 광고한 클라에만 보낸다.
//!
//! - `img-put` — 그림 **메타**(해시·포맷·크기). 바이트는 안 온다.
//! - `img-place` — 그 패널의 배치 목록 **전체**(델타 아님). 빈 목록 = 다 지워졌다.
//! - `img-data` — 우리가 `img-get` 으로 청한 바이트의 64KiB 조각(base64).
//!
//! 이 모듈은 **순수 상태**다: 디코드(PNG → RGBA)는 그림을 그리는 뷰가 한다(`gui::images`).
//! 여기서는 무엇이 어디 놓였나 · 어떤 바이트가 모였나 · 무엇을 청해야 하나만 안다.
//!
//! 배치를 잃은 바이트는 곧바로 버리지 않고 [`KEEP_UNPLACED_BYTES`] 안에서 LRU 로 쥔다(pytmux-793
//! 후속 6회차): 서버는 애니메이션의 «지금 프레임» 을 보통 그림처럼 싣고 프레임이 바뀌면 배치의
//! `hash` 만 바꾼다(정본 `kittygfx` ★ 자동 재생) — 바로 버리면 반복마다 같은 프레임 바이트를 다시
//! 청한다. 사라진 패널의 그림은 종전대로 곧바로 놓는다(다시 올 일이 없다).
//!
//! ⛔ 서버가 준 값을 그대로 믿지 않는다(검수 2026-09-05 G-1 과 같은 경계): 크기·바이트 수에
//! 서버와 같은 상한을 걸고, 넘는 메타는 버린다 — 그 해시를 가리키는 배치는 안 그려질 뿐이다.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Arc;

use serde::Deserialize;

/// 그림 한 변 픽셀 상한 — 서버 `kittygfx.MAX_SIDE` 와 같다.
pub const MAX_SIDE: u32 = 4096;
/// 그림 한 장 바이트 상한 — 서버 `kittygfx.MAX_IMAGE_BYTES` 와 같다.
pub const MAX_IMAGE_BYTES: usize = 64 << 20;
/// 기억하는 메타 수 상한(메타는 작다 — 넘치면 통째로 비우고 다시 받는다).
pub const MAX_METAS: usize = 4096;
/// 패널 하나의 배치 수 상한 — 서버 `kittygfx.MAX_PLACEMENTS` 와 같다.
pub const MAX_PLACEMENTS: usize = 1024;
/// 배치를 잃은(살아 있는 패널의 배치가 바뀌어 안 가리키게 된) 바이트를 쥐는 총량 — 넘치면 가장
/// 오래 전에 놓인 것부터 버린다. 애니메이션 프레임을 반복마다 다시 청하지 않게 하는 몫이다
/// (300×300 RGBA 프레임 ≈ 0.35MiB → 아흔 장쯤). 이보다 큰 한 장은 쥐지 않는다(종전처럼 다시 청한다).
pub const KEEP_UNPLACED_BYTES: usize = 32 << 20;

/// `img-put` — 그림 하나의 메타.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct ImageMeta {
    pub hash: String,
    /// 24(RGB) · 32(RGBA) · 100(PNG).
    pub fmt: u32,
    pub w: u32,
    pub h: u32,
    /// 바이트 수(PNG 면 파일 크기 · 원시 픽셀이면 w·h·bpp).
    #[serde(default)]
    pub size: usize,
}

impl ImageMeta {
    /// 서버와 같은 상한을 지키는 메타인가.
    pub fn sane(&self) -> bool {
        let bpp = match self.fmt {
            24 => Some(3),
            32 => Some(4),
            100 => None,
            _ => return false,
        };
        if self.hash.is_empty() || self.hash.len() > 128 {
            return false;
        }
        if !(1..=MAX_SIDE).contains(&self.w) || !(1..=MAX_SIDE).contains(&self.h) {
            return false;
        }
        if self.size == 0 || self.size > MAX_IMAGE_BYTES {
            return false;
        }
        match bpp {
            Some(b) => self.size == self.w as usize * self.h as usize * b,
            None => true,
        }
    }
}

/// `img-place.placements[i]` — 배치 하나. 자리는 **셀** 단위다.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Placement {
    pub hash: String,
    /// «스크롤백+화면» 절대 행 — `screen.top` 과 같은 좌표계라 화면 줄은 `row - top` 이다.
    pub row: i64,
    pub col: u16,
    pub cols: u16,
    pub rows: u16,
    /// kitty `z` — 음수면 글자(와 칸 바탕) **아래**, 0 이상이면 위. 같은 쪽 안에서는 큰 것이 위다.
    #[serde(default)]
    pub z: i64,
    /// 셀 안 픽셀 오프셋(`X`·`Y`).
    #[serde(default)]
    pub x: u32,
    #[serde(default)]
    pub y: u32,
    /// 원본에서 잘라 쓸 사각형 `[x, y, w, h]`(0 = 끝까지).
    #[serde(default)]
    pub src: [u32; 4],
}

/// 한 패널의 배치 목록 — 서버가 어느 화면(main/alt)의 것인지도 알려 준다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PanePlacements {
    pub alt: bool,
    pub list: Vec<Placement>,
}

#[derive(Debug, Clone)]
struct Partial {
    total: usize,
    buf: Vec<u8>,
}

/// 모든 패널의 그림 상태.
#[derive(Debug, Default, Clone)]
pub struct ImageStore {
    metas: HashMap<String, ImageMeta>,
    bytes: HashMap<String, Arc<Vec<u8>>>,
    partial: HashMap<String, Partial>,
    /// 청했고 아직 다 안 받은 해시(중복 청구 방지).
    requested: HashSet<String>,
    /// 뷰가 아직 안 가져간 청구.
    requests: Vec<String>,
    panes: HashMap<i64, PanePlacements>,
    /// 배치를 잃었지만 아직 쥔 바이트의 해시 — 앞이 가장 오래 전에 놓인 것(LRU · `gc`).
    unplaced: VecDeque<String>,
}

impl ImageStore {
    /// `img-put`. 상한을 넘는 메타는 버린다 → 화면이 달라질 일은 없다(바이트가 와야 그린다).
    pub fn put(&mut self, meta: ImageMeta) -> bool {
        if !meta.sane() {
            return false;
        }
        if self.metas.len() >= MAX_METAS && !self.metas.contains_key(&meta.hash) {
            self.metas.retain(|h, _| self.bytes.contains_key(h));
        }
        let hash = meta.hash.clone();
        self.metas.insert(hash.clone(), meta);
        // 배치가 먼저 왔으면(순서는 서버가 지키지만 시험·재생은 모른다) 지금 청한다.
        if self.referenced(&hash) {
            self.want(&hash);
        }
        false
    }

    /// `img-place` — 그 패널의 목록을 **통째로** 갈아 끼운다. 화면이 달라졌나를 돌려준다.
    pub fn place(&mut self, pane: i64, alt: bool, mut list: Vec<Placement>) -> bool {
        list.truncate(MAX_PLACEMENTS);
        let next = PanePlacements { alt, list };
        let changed = self.panes.get(&pane) != Some(&next);
        let hashes: Vec<String> = next.list.iter().map(|p| p.hash.clone()).collect();
        if next.list.is_empty() {
            self.panes.remove(&pane);
        } else {
            self.panes.insert(pane, next);
        }
        for h in hashes {
            self.want(&h);
        }
        self.gc();
        changed
    }

    /// `img-data` 조각. 그림이 **다 모인 순간** `true`(이제 그릴 수 있다).
    ///
    /// 조각은 차례대로 온다(서버가 한 연결로 순서대로 쓴다). 차례가 어긋나거나(`off` ≠ 모은 양)
    /// 총량이 메타와 다르면 모은 것을 버리고 청구 표식도 내린다 — 다음 `img-place` 가 다시 청한다.
    pub fn data(&mut self, hash: &str, off: usize, total: usize, b64: &str) -> bool {
        if !self.requested.contains(hash) {
            return false; // 청하지 않은 것(늦게 온 것·남의 것)은 안 모은다
        }
        let expect = self.metas.get(hash).map(|m| m.size);
        let bad = |s: &mut Self| {
            s.partial.remove(hash);
            s.requested.remove(hash);
            false
        };
        if expect != Some(total) || total > MAX_IMAGE_BYTES {
            return bad(self);
        }
        let Some(chunk) = crate::command::b64_decode(b64) else {
            return bad(self);
        };
        let part = self
            .partial
            .entry(hash.to_owned())
            .or_insert_with(|| Partial { total, buf: Vec::new() });
        if part.total != total || part.buf.len() != off || part.buf.len() + chunk.len() > total {
            return bad(self);
        }
        part.buf.extend_from_slice(&chunk);
        if part.buf.len() < total {
            return false;
        }
        let done = self.partial.remove(hash).expect("방금 넣었다");
        self.requested.remove(hash);
        self.bytes.insert(hash.to_owned(), Arc::new(done.buf));
        self.referenced(hash)
    }

    /// 새 배치에 없는 패널을 버린다(`layout` 이 올 때). 그 패널만 가리키던 바이트는 LRU 에
    /// 두지 않고 곧바로 놓는다 — 패널이 사라졌으니 그 프레임이 다시 올 일이 없다.
    pub fn retain_panes(&mut self, alive: &[i64]) {
        let gone: Vec<String> = self
            .panes
            .iter()
            .filter(|(id, _)| !alive.contains(id))
            .flat_map(|(_, p)| p.list.iter().map(|pl| pl.hash.clone()))
            .collect();
        self.panes.retain(|id, _| alive.contains(id));
        let live = self.live();
        for h in gone {
            if !live.contains(&h) {
                self.bytes.remove(&h);
            }
        }
        self.gc();
    }

    /// 뷰가 서버로 보낼 `img-get` 해시들(한 번씩).
    pub fn take_requests(&mut self) -> Vec<String> {
        std::mem::take(&mut self.requests)
    }

    pub fn placements(&self, pane: i64) -> Option<&PanePlacements> {
        self.panes.get(&pane)
    }

    /// 그릴 재료 — 메타와 **다 모인** 바이트. 아직이면 `None`.
    pub fn image(&self, hash: &str) -> Option<(&ImageMeta, Arc<Vec<u8>>)> {
        Some((self.metas.get(hash)?, self.bytes.get(hash)?.clone()))
    }

    fn referenced(&self, hash: &str) -> bool {
        self.panes.values().any(|p| p.list.iter().any(|pl| pl.hash == hash))
    }

    fn want(&mut self, hash: &str) {
        if self.metas.contains_key(hash)
            && !self.bytes.contains_key(hash)
            && self.requested.insert(hash.to_owned())
        {
            self.requests.push(hash.to_owned());
        }
    }

    fn live(&self) -> HashSet<String> {
        self.panes.values().flat_map(|p| p.list.iter().map(|pl| pl.hash.clone())).collect()
    }

    /// 어느 배치도 안 가리키는 바이트는 [`KEEP_UNPLACED_BYTES`] 안에서만 쥐고(LRU — 다시 가리키면
    /// 청하지 않고 곧바로 그린다) 넘치는 것은 놓는다 — 다시 보이면 다시 청한다(서버는 해시 캐시다).
    /// 모으던 조각·청구는 종전대로 곧바로 놓는다.
    fn gc(&mut self) {
        let live = self.live();
        self.partial.retain(|h, _| live.contains(h));
        self.requested.retain(|h| live.contains(h));
        self.requests.retain(|h| live.contains(h));
        // 다시 가리키게 된 것은 LRU 에서 빼고, 새로 배치를 잃은 것은 끝(가장 최근)에 붙인다.
        let bytes = &self.bytes;
        self.unplaced.retain(|h| !live.contains(h) && bytes.contains_key(h));
        let queued: HashSet<&String> = self.unplaced.iter().collect();
        let mut fresh: Vec<String> = bytes
            .keys()
            .filter(|h| !live.contains(*h) && !queued.contains(h))
            .cloned()
            .collect();
        fresh.sort(); // 한 번에 놓인 것끼리의 차례는 정해 둔다(HashMap 차례는 매번 다르다)
        self.unplaced.extend(fresh);
        let mut kept: usize = self.unplaced.iter().map(|h| self.bytes[h].len()).sum();
        while kept > KEEP_UNPLACED_BYTES {
            let Some(h) = self.unplaced.pop_front() else { break };
            kept -= self.bytes.remove(&h).map_or(0, |b| b.len());
        }
    }

    /// 배치 없이 쥐고 있는 바이트 총량(시험·진단).
    pub fn unplaced_bytes(&self) -> usize {
        self.unplaced.iter().filter_map(|h| self.bytes.get(h)).map(|b| b.len()).sum()
    }
}

#[cfg(test)]
#[path = "images_tests.rs"]
mod tests;

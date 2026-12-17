//! kitty 그래픽 그리기(pytmux-793 S2) — `proto::images` 의 바이트를 픽셀로 풀고, 화면에 걸친
//! 배치를 캔버스 셀 사각형으로 옮긴다.
//!
//! 정본 Textual 클라는 이것을 **못 그린다** — 허용 갈림 ⓑ(픽셀 그림 · pytmux-185). 그래서 그
//! 클라는 `img` 를 광고하지 않고, 서버는 그 클라에 그림 프레임을 한 바이트도 안 보낸다.
//!
//! ⛔ 디코드는 서버를 믿지 않는다: 서버가 PNG 를 IHDR 로만 검증하고 픽셀은 안 풀기 때문에
//! (설계 §7) 실제 픽셀을 푸는 첫 자리가 여기다. 디코더에 크기 한도(`MAX_SIDE`)와 메모리 한도를
//! 걸고, 메타와 실제 크기가 다르면 버린다.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Arc;

use proto::images::{ImageMeta, MAX_SIDE};
use warpui_core::image_cache::StaticImage;

/// 셀 픽셀 크기를 알린 클라가 없을 때 서버가 kitty 배치를 셈하는 칸(정본 `kittygfx.DEFAULT_CELL_PX`).
pub const SERVER_DEFAULT_CELL_PX: (f32, f32) = (10., 20.);

/// 픽셀로 푼다. 못 풀면 `None`(그 배치는 안 그려질 뿐이다).
pub fn decode(meta: &ImageMeta, bytes: &[u8]) -> Option<image::RgbaImage> {
    let img = match meta.fmt {
        100 => {
            let mut reader = image::ImageReader::with_format(
                std::io::Cursor::new(bytes),
                image::ImageFormat::Png,
            );
            let mut limits = image::Limits::default();
            limits.max_image_width = Some(MAX_SIDE);
            limits.max_image_height = Some(MAX_SIDE);
            limits.max_alloc = Some(MAX_SIDE as u64 * MAX_SIDE as u64 * 8);
            reader.limits(limits);
            reader.decode().ok()?.into_rgba8()
        }
        32 => image::RgbaImage::from_raw(meta.w, meta.h, bytes.to_vec())?,
        24 => {
            let px = meta.w as usize * meta.h as usize;
            if bytes.len() != px * 3 {
                return None;
            }
            let mut out = Vec::with_capacity(px * 4);
            for rgb in bytes.chunks_exact(3) {
                out.extend_from_slice(rgb);
                out.push(0xff);
            }
            image::RgbaImage::from_raw(meta.w, meta.h, out)?
        }
        _ => return None,
    };
    (img.width() == meta.w && img.height() == meta.h).then_some(img)
}

/// 원본에서 `src`(`[x, y, w, h]` · 0 = 끝까지) 만큼 잘라 낸다. 범위 밖이면 `None`.
pub fn crop(img: &image::RgbaImage, src: [u32; 4]) -> Option<image::RgbaImage> {
    let [x, y, w, h] = src;
    if x >= img.width() || y >= img.height() {
        return None;
    }
    let w = if w == 0 { img.width() - x } else { w.min(img.width() - x) };
    let h = if h == 0 { img.height() - y } else { h.min(img.height() - y) };
    if (x, y, w, h) == (0, 0, img.width(), img.height()) {
        return Some(img.clone());
    }
    Some(image::imageops::crop_imm(img, x, y, w, h).to_image())
}

/// 배치를 잃은 **푼 그림**(RGBA)을 쥐는 총량 — 넘치면 가장 오래 전에 놓인 것부터 버린다
/// (pytmux-793 후속 · 바이트 쪽 [`proto::images::KEEP_UNPLACED_BYTES`] 의 짝).
///
/// 서버는 애니메이션의 «지금 프레임» 을 보통 그림처럼 싣고 프레임이 바뀌면 배치의 `hash` 만
/// 바꾼다 — 화면에서 사라진 해시의 RGBA 를 곧바로 버리면 반복마다 같은 프레임을 다시 푼다(PNG 면
/// 프레임마다 수 ms · 새 `Arc` 라 GPU 텍스처도 다시 올린다). 몫을 바이트 LRU 와 **같은 32MiB** 로
/// 둔 까닭: 자동 재생 프레임은 RGBA(fmt 32) 완성본이라 푼 크기 = 바이트 크기이고, 이 캐시는
/// 바이트가 남은 해시만 쥔다(아래 «바이트보다 오래 살지 않는다») — 더 크면 바이트가 이미 떠난
/// 프레임 몫이라 쓸모가 없고, 더 작으면 바이트는 쥐었는데 다시 푸는 프레임이 생긴다.
/// 300×300 프레임 ≈ 0.35MiB → 아흔 장쯤. 이보다 큰 한 장은 **가장 최근 것 하나만** 몫과 따로 쥔다 —
/// 안 쥐면 큰 그림을 스크롤로 가렸다 보일 때마다 수십 ms 씩 다시 푼다(pytmux-990).
pub const KEEP_UNPLACED_DECODED: usize = proto::images::KEEP_UNPLACED_BYTES;

/// 실패 표식은 0바이트로 세므로 안 보이는 항목 수에도 상한을 둔다.
const MAX_UNPLACED_DECODED_ENTRIES: usize = 4096;

type DecodedKey = (String, [u32; 4]);

#[derive(Default)]
struct DecodedInner {
    map: HashMap<DecodedKey, Option<Arc<StaticImage>>>,
    /// 배치를 잃었지만 아직 쥔 키 — 앞이 가장 오래 전에 놓인 것(LRU · [`DecodedCache::retain`]).
    unplaced: VecDeque<DecodedKey>,
    /// 실제로 푼 횟수(시험·진단 — 반복 재생이 다시 푸는지 잰다).
    decodes: usize,
}

/// 푼 그림의 캐시 — (해시, 자르기)마다 한 장. 그릴 때마다 PNG 를 다시 풀면 프레임마다 수 ms 다.
///
/// 해시는 **내용 해시**라 같은 키의 픽셀은 늘 같다. 그래도 이 캐시는 ⛔ **바이트보다 오래 살지
/// 않는다**: 저장소(`ImageStore`)가 그 해시의 바이트를 놓았으면(사라진 패널 · 바이트 LRU 넘침 ·
/// 재접속) 여기 쥔 픽셀도 내주지 않고 버린다 — 저장소가 모르는 해시로 옛 그림이 그려지는 길을
/// 막고, 메모리 상한이 바이트 쪽 정책을 그대로 따르게 한다.
pub struct DecodedCache {
    inner: RefCell<DecodedInner>,
    /// 배치 없이 쥐는 푼 그림 총량(바이트) — 기본 [`KEEP_UNPLACED_DECODED`]. 시험은 작게 준다.
    budget: usize,
}

impl Default for DecodedCache {
    fn default() -> Self {
        Self::with_budget(KEEP_UNPLACED_DECODED)
    }
}

/// 한 항목이 쥔 RGBA 바이트(못 푼 표식은 0).
fn asset_bytes(a: &Option<Arc<StaticImage>>) -> usize {
    a.as_ref().map_or(0, |a| a.rgba_bytes().len())
}

impl DecodedCache {
    pub fn with_budget(budget: usize) -> Self {
        Self { inner: RefCell::default(), budget }
    }

    /// 그 배치에 쓸 그림. 바이트가 아직 없거나 못 풀면 `None`.
    pub fn get(
        &self,
        store: &proto::images::ImageStore,
        hash: &str,
        src: [u32; 4],
    ) -> Option<Arc<StaticImage>> {
        let key = (hash.to_owned(), src);
        // ⛔ 저장소가 바이트를 놓은 해시는 쥔 픽셀이 있어도 안 내준다(위 «바이트보다 오래 살지 않는다»).
        let Some((meta, bytes)) = store.image(hash) else {
            self.inner.borrow_mut().map.remove(&key); // LRU 줄은 다음 `retain` 이 걷는다
            return None;
        };
        if let Some(hit) = self.inner.borrow().map.get(&key) {
            return hit.clone();
        }
        let asset = decode(meta, &bytes)
            .and_then(|img| crop(&img, src))
            .map(|img| Arc::new(StaticImage::from_rgba(img)));
        let mut inner = self.inner.borrow_mut();
        inner.decodes += 1;
        inner.map.insert(key, asset.clone());
        asset
    }

    /// 화면이 지금 쓰는 (해시, 자르기)는 쥐고, 안 보이는 것은 바이트·항목 상한 안에서만
    /// LRU 로 쥔다(몫보다 큰 가장 최근 한 장은 따로) — 다시 가리키면(애니메이션 반복) 다시 풀지
    /// 않고 같은 `Arc` 를 내준다. 저장소가
    /// 바이트를 놓은 해시는 곧바로 버린다(사라진 패널의 그림은 그렇게 바로 놓인다).
    pub fn retain(&self, store: &proto::images::ImageStore, live: &HashSet<(&str, [u32; 4])>) {
        let is_live = |k: &DecodedKey| live.contains(&(k.0.as_str(), k.1));
        let mut guard = self.inner.borrow_mut();
        let inner = &mut *guard;
        inner.map.retain(|(h, _), _| store.image(h).is_some());
        // 다시 가리키게 된 것은 LRU 에서 빼고, 새로 배치를 잃은 것은 끝(가장 최근)에 붙인다.
        let map = &inner.map;
        inner.unplaced.retain(|k| !is_live(k) && map.contains_key(k));
        let queued: HashSet<&DecodedKey> = inner.unplaced.iter().collect();
        let mut fresh: Vec<DecodedKey> = map
            .keys()
            .filter(|k| !is_live(k) && !queued.contains(k))
            .cloned()
            .collect();
        fresh.sort(); // 한 번에 놓인 것끼리의 차례는 정해 둔다(HashMap 차례는 매번 다르다)
        inner.unplaced.extend(fresh);
        // 최근 것부터 센다. 혼자 몫을 넘는 그림은 가장 최근 한 장만 몫과 따로 쥔다 — 몫에 넣어 세면
        // 큰 그림 둘이 번갈아 가려질 때 작은 것들이 다 밀려난다.
        let (mut kept, mut entries, mut oversized) = (0, 0, false);
        for _ in 0..inner.unplaced.len() {
            let Some(k) = inner.unplaced.pop_back() else { break };
            let bytes = asset_bytes(&inner.map[&k]);
            let fits = if bytes > self.budget {
                !std::mem::replace(&mut oversized, true)
            } else {
                kept += bytes;
                kept <= self.budget
            };
            if fits && entries < MAX_UNPLACED_DECODED_ENTRIES {
                entries += 1;
                inner.unplaced.push_front(k);
            } else {
                inner.map.remove(&k);
            }
        }
    }

    /// 지금까지 실제로 푼 횟수(시험·진단).
    #[cfg_attr(not(test), allow(dead_code))] // 제품 경로는 안 읽는다 — 시험이 재는 자
    pub fn decodes(&self) -> usize {
        self.inner.borrow().decodes
    }

    /// 배치 없이 쥐고 있는 푼 그림 총량(시험·진단).
    #[cfg_attr(not(test), allow(dead_code))] // 제품 경로는 안 읽는다 — 시험이 재는 자
    pub fn unplaced_bytes(&self) -> usize {
        let inner = self.inner.borrow();
        inner.unplaced.iter().filter_map(|k| inner.map.get(k)).map(asset_bytes).sum()
    }
}

/// 캔버스 위에 그릴 그림 한 장 — 셀 좌표(`y` 는 화면 위로 나갈 수 있어 부호가 있다).
#[derive(Clone)]
pub struct ImageDraw {
    pub x: i32,
    pub y: i32,
    pub cols: u16,
    pub rows: u16,
    /// 셀 안 픽셀 오프셋(kitty `X`·`Y`) — 서버가 셈한 셀 크기([`server_cell`](Self::server_cell)) 기준.
    pub off: (u32, u32),
    /// 서버가 배치를 셈한 셀 픽셀 크기 — 우리가 알린 값(없으면 서버 기본 10×20 · pytmux-793 S2).
    /// 오프셋을 우리 칸으로 옮기는 비율이다.
    pub server_cell: (f32, f32),
    /// kitty `z` — 음수면 캔버스 글자·칸 바탕 **아래**에 깐다(`SplitterOverlay::paint`).
    pub z: i64,
    /// 잘라 낼 패널 내용 사각형(셀) `[x, y, w, h]` — 그 밖으로는 안 나간다.
    pub clip: [u16; 4],
    pub asset: Arc<StaticImage>,
}

#[cfg(test)]
#[path = "images_tests.rs"]
mod tests;

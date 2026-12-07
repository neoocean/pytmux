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
use std::collections::HashMap;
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

/// 푼 그림의 캐시 — (해시, 자르기)마다 한 장. 그릴 때마다 PNG 를 다시 풀면 프레임마다 수 ms 다.
#[derive(Default)]
pub struct DecodedCache {
    map: RefCell<HashMap<(String, [u32; 4]), Option<Arc<StaticImage>>>>,
}

impl DecodedCache {
    /// 그 배치에 쓸 그림. 바이트가 아직 없거나 못 풀면 `None`.
    pub fn get(
        &self,
        store: &proto::images::ImageStore,
        hash: &str,
        src: [u32; 4],
    ) -> Option<Arc<StaticImage>> {
        let key = (hash.to_owned(), src);
        if let Some(hit) = self.map.borrow().get(&key) {
            return hit.clone();
        }
        let (meta, bytes) = store.image(hash)?;
        let asset = decode(meta, &bytes)
            .and_then(|img| crop(&img, src))
            .map(|img| Arc::new(StaticImage::from_rgba(img)));
        self.map.borrow_mut().insert(key, asset.clone());
        asset
    }

    /// 지금 쓰는 해시만 남긴다(메모리 — 그림이 화면에서 사라지면 놓는다).
    pub fn retain(&self, live: &std::collections::HashSet<String>) {
        self.map.borrow_mut().retain(|(h, _), _| live.contains(h));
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

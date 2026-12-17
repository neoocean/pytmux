use super::*;

fn png(w: u32, h: u32) -> Vec<u8> {
    let img = image::RgbaImage::from_pixel(w, h, image::Rgba([1, 2, 3, 255]));
    let mut out = Vec::new();
    image::DynamicImage::ImageRgba8(img)
        .write_to(&mut std::io::Cursor::new(&mut out), image::ImageFormat::Png)
        .unwrap();
    out
}

fn meta(fmt: u32, w: u32, h: u32, size: usize) -> ImageMeta {
    ImageMeta { hash: "h".into(), fmt, w, h, size }
}

#[test]
fn png_rgb_and_rgba_decode_to_rgba() {
    let p = png(3, 2);
    let img = decode(&meta(100, 3, 2, p.len()), &p).unwrap();
    assert_eq!((img.width(), img.height(), img.get_pixel(2, 1).0), (3, 2, [1, 2, 3, 255]));
    let rgb = decode(&meta(24, 1, 1, 3), &[9, 8, 7]).unwrap();
    assert_eq!(rgb.get_pixel(0, 0).0, [9, 8, 7, 255]);
    let rgba = decode(&meta(32, 1, 1, 4), &[9, 8, 7, 6]).unwrap();
    assert_eq!(rgba.get_pixel(0, 0).0, [9, 8, 7, 6]);
}

#[test]
fn a_png_that_disagrees_with_its_meta_or_is_garbage_is_dropped() {
    let p = png(3, 2);
    assert!(decode(&meta(100, 4, 2, p.len()), &p).is_none(), "메타와 다른 크기를 믿었다");
    assert!(decode(&meta(100, 3, 2, 5), b"\x89PNGjunk").is_none());
    assert!(decode(&meta(24, 2, 1, 6), &[0; 5]).is_none());
}

#[test]
fn crop_takes_the_src_rect_and_zero_means_to_the_end() {
    let img = image::RgbaImage::from_fn(4, 3, |x, y| image::Rgba([x as u8, y as u8, 0, 255]));
    let c = crop(&img, [1, 1, 0, 0]).unwrap();
    assert_eq!((c.width(), c.height(), c.get_pixel(0, 0).0[..2].to_vec()), (3, 2, vec![1, 1]));
    assert_eq!(crop(&img, [0, 0, 2, 9]).unwrap().dimensions(), (2, 3));
    assert!(crop(&img, [4, 0, 0, 0]).is_none());
}

// ── 푼 그림 캐시 — 애니메이션 반복 재생(pytmux-793 후속) ──────────────────────────────────────
//
// 실제 `ImageStore` 를 서버 와이어 차례(`img-put` → `img-place` → `img-data`)로 몰고, 뷰가 하듯
// 그릴 때마다 `get` → 프레임 끝에 `retain` 을 부른다(`session_view::image_draws`).

use proto::images::{ImageStore, Placement};

fn b64(raw: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for c in raw.chunks(3) {
        let n = (u32::from(c[0]) << 16)
            | (u32::from(*c.get(1).unwrap_or(&0)) << 8)
            | u32::from(*c.get(2).unwrap_or(&0));
        for i in 0..4 {
            if i <= c.len() {
                out.push(T[(n >> (18 - 6 * i) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// 한 색으로 칠한 `side`×`side` RGBA(fmt 32) 프레임 — 해시는 이름.
fn frame(store: &mut ImageStore, hash: &str, side: u32, px: u8) {
    let raw = vec![px; (side * side * 4) as usize];
    store.put(ImageMeta { hash: hash.into(), fmt: 32, w: side, h: side, size: raw.len() });
    show(store, hash);
    store.take_requests();
    assert!(store.data(hash, 0, raw.len(), &b64(&raw)), "프레임 {hash} 바이트가 안 모였다");
}

/// 패널 1 의 배치를 그 해시 하나로 갈아 끼운다(서버의 프레임 전환 = `hash` 만 바뀐 `img-place`).
fn show(store: &mut ImageStore, hash: &str) {
    show_crop(store, hash, [0; 4]);
}

fn show_crop(store: &mut ImageStore, hash: &str, src: [u32; 4]) {
    let p = Placement { hash: hash.into(), row: 0, col: 0, cols: 2, rows: 1, z: 0, x: 0, y: 0, src };
    store.place(1, false, vec![p]);
}

/// 뷰의 한 프레임: 화면의 조각을 그리고 끝에 `retain`.
fn paint(cache: &DecodedCache, store: &ImageStore, hash: &str) -> Option<Arc<StaticImage>> {
    paint_crop(cache, store, hash, [0; 4])
}

fn paint_crop(cache: &DecodedCache, store: &ImageStore, hash: &str, src: [u32; 4]) -> Option<Arc<StaticImage>> {
    let got = cache.get(store, hash, src);
    cache.retain(store, &HashSet::from([(hash, src)]));
    got
}

#[test]
fn a_looping_animation_does_not_redecode_frames_it_already_showed() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::default());
    frame(&mut store, "A", 4, 10);
    let a1 = paint(&cache, &store, "A").expect("A 를 못 그렸다");
    frame(&mut store, "B", 4, 20);
    let b1 = paint(&cache, &store, "B").expect("B 를 못 그렸다");
    assert_eq!(cache.decodes(), 2, "첫 바퀴는 프레임마다 한 번 푼다");
    for _ in 0..3 {
        show(&mut store, "A");
        assert!(store.take_requests().is_empty(), "바이트 LRU 가 A 를 다시 청했다");
        let a = paint(&cache, &store, "A").expect("돌아온 A 를 못 그렸다");
        assert!(Arc::ptr_eq(&a, &a1), "A 가 새 그림이 됐다(텍스처도 다시 올린다)");
        assert_eq!(a.rgba_bytes()[0], 10);
        show(&mut store, "B");
        let b = paint(&cache, &store, "B").expect("돌아온 B 를 못 그렸다");
        assert!(Arc::ptr_eq(&b, &b1));
        assert_eq!(b.rgba_bytes()[0], 20);
    }
    assert_eq!(cache.decodes(), 2, "반복 재생이 프레임을 다시 풀었다");
    assert_eq!(cache.unplaced_bytes(), 4 * 4 * 4, "배치 잃은 A 하나만 쥐어야 한다");
}

#[test]
fn unplaced_decoded_frames_stay_within_the_budget_oldest_first() {
    let frame_bytes = 4 * 4 * 4;
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(2 * frame_bytes));
    for (i, h) in ["A", "B", "C", "D"].iter().enumerate() {
        frame(&mut store, h, 4, i as u8);
        paint(&cache, &store, h).unwrap();
        assert!(cache.unplaced_bytes() <= 2 * frame_bytes, "몫을 넘겨 쥐었다");
    }
    assert_eq!(cache.decodes(), 4);
    // 지금 D 가 화면 · B·C 가 몫 안 · A 는 가장 오래돼 밀려났다.
    assert_eq!(cache.unplaced_bytes(), 2 * frame_bytes);
    for h in ["C", "B"] {
        show(&mut store, h);
        paint(&cache, &store, h).unwrap();
    }
    assert_eq!(cache.decodes(), 4, "몫 안의 프레임을 다시 풀었다");
    show(&mut store, "A");
    let a = paint(&cache, &store, "A").unwrap();
    assert_eq!(cache.decodes(), 5, "밀려난 A 를 다시 풀지 않았다 — 몫이 안 걸렸다");
    assert_eq!(a.rgba_bytes()[0], 0);
    // 몫보다 큰 한 장은 가장 최근 것 하나만 몫과 따로 쥔다 — 작은 프레임을 밀어내지 않는다.
    frame(&mut store, "BIG", 8, 9);
    paint(&cache, &store, "BIG").unwrap();
    show(&mut store, "A");
    paint(&cache, &store, "A").unwrap();
    assert_eq!(cache.decodes(), 6, "화면에 남은 A 를 다시 풀었다");
    let big = 8 * 8 * 4;
    assert_eq!(cache.unplaced_bytes(), frame_bytes + big, "최근의 B 와 BIG 을 쥐어야 한다");
    show(&mut store, "BIG");
    assert!(store.take_requests().is_empty(), "바이트는 바이트 LRU 가 쥐고 있어야 한다");
    paint(&cache, &store, "BIG").unwrap();
    assert_eq!(cache.decodes(), 6, "방금 가려진 BIG 을 다시 풀었다");
    // 큰 것이 둘이면 나중 것만 남는다.
    frame(&mut store, "BIG2", 8, 8);
    paint(&cache, &store, "BIG2").unwrap();
    show(&mut store, "A");
    paint(&cache, &store, "A").unwrap();
    assert_eq!(cache.unplaced_bytes(), frame_bytes + big, "작은 B 와 나중에 가려진 BIG2 만 쥐어야 한다");
    show(&mut store, "BIG");
    paint(&cache, &store, "BIG").unwrap();
    assert_eq!(cache.decodes(), 8, "먼저 가려진 BIG 을 계속 쥐고 있었다");
}

#[test]
fn a_still_larger_than_the_budget_is_decoded_once_across_scrolls() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(16));
    frame(&mut store, "BIG", 8, 9);
    for _ in 0..4 {
        paint(&cache, &store, "BIG").unwrap();
        cache.retain(&store, &HashSet::new()); // 스크롤로 화면 밖
        assert_eq!(cache.unplaced_bytes(), 8 * 8 * 4);
    }
    assert_eq!(cache.decodes(), 1, "가렸다 보일 때마다 다시 풀었다");
}

#[test]
fn the_cache_never_serves_pixels_for_a_hash_the_store_does_not_hold() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::default());
    assert!(cache.get(&store, "nope", [0; 4]).is_none(), "본 적 없는 해시에 그림을 냈다");
    frame(&mut store, "A", 4, 10);
    assert!(cache.get(&store, "A", [0; 4]).is_some());
    assert!(cache.get(&store, "Z", [0; 4]).is_none(), "다른 해시에 A 의 픽셀을 냈다");
    // 패널이 사라지면 저장소는 그 바이트를 곧바로 놓는다 — 쥔 RGBA 도 내주지 않는다(retain 전이라도).
    store.retain_panes(&[]);
    assert!(store.image("A").is_none());
    assert!(cache.get(&store, "A", [0; 4]).is_none(), "저장소가 놓은 해시의 옛 픽셀을 냈다");
    // 다시 오면 새로 받은 바이트로 새로 푼다.
    frame(&mut store, "A", 4, 10);
    assert!(cache.get(&store, "A", [0; 4]).is_some());
    assert_eq!(cache.decodes(), 2);
}

#[test]
fn frames_of_a_vanished_pane_are_released_not_kept_in_the_lru() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::default());
    frame(&mut store, "A", 4, 10);
    paint(&cache, &store, "A").unwrap();
    frame(&mut store, "B", 4, 20);
    paint(&cache, &store, "B").unwrap();
    assert_eq!(cache.unplaced_bytes(), 4 * 4 * 4, "배치 잃은 A 를 쥐고 있어야 한다");
    // 패널이 사라지면 저장소는 그 패널이 가리키던 B 의 바이트를 곧바로 놓는다(A 는 바이트 LRU 에 남는다).
    store.retain_panes(&[]);
    cache.retain(&store, &HashSet::new());
    assert!(store.image("B").is_none() && store.image("A").is_some());
    assert_eq!(cache.unplaced_bytes(), store.unplaced_bytes(), "푼 그림이 바이트보다 오래 산다");
    assert_eq!(cache.unplaced_bytes(), 4 * 4 * 4, "사라진 패널의 B 를 LRU 에 쥐었다");
}

#[test]
fn only_one_visible_crop_leaves_other_crops_within_the_byte_budget() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(4));
    frame(&mut store, "A", 4, 10);
    let crops: Vec<_> = (0..3).map(|x| {
        let src = [x, 0, 1, 1];
        show_crop(&mut store, "A", src);
        Arc::downgrade(&paint_crop(&cache, &store, "A", src).unwrap())
    }).collect();

    let bytes: usize = crops.iter().filter_map(|crop| crop.upgrade()).map(|a| a.rgba_bytes().len()).sum();
    assert_eq!(bytes, 8, "화면에 있는 조각과 최근 조각 하나만 쥐어야 한다");
    assert_eq!(cache.unplaced_bytes(), 4);
    assert!(crops[0].upgrade().is_none(), "가장 오래 안 보인 조각이 남았다");
}

#[test]
fn visible_crops_survive_even_with_no_unplaced_budget() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(0));
    frame(&mut store, "A", 4, 10);
    let left = [0, 0, 1, 1];
    let right = [1, 0, 1, 1];
    let a = Arc::downgrade(&cache.get(&store, "A", left).unwrap());
    let b = Arc::downgrade(&cache.get(&store, "A", right).unwrap());

    cache.retain(&store, &HashSet::from([("A", left), ("A", right)]));
    assert_eq!(a.upgrade().unwrap().rgba_bytes().len(), 4);
    assert_eq!(b.upgrade().unwrap().rgba_bytes().len(), 4);
    assert_eq!(cache.unplaced_bytes(), 0);
}

#[test]
fn an_evicted_crop_is_decoded_when_it_returns() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(0));
    frame(&mut store, "A", 4, 10);
    let src = [1, 0, 1, 1];
    show_crop(&mut store, "A", src);
    paint_crop(&cache, &store, "A", src).unwrap();
    for other in [[0, 0, 1, 1], [2, 0, 1, 1]] {
        show_crop(&mut store, "A", other);
        paint_crop(&cache, &store, "A", other).unwrap();
    }

    show_crop(&mut store, "A", src);
    assert_eq!(paint_crop(&cache, &store, "A", src).unwrap().rgba_bytes(), [10; 4]);
    assert_eq!(cache.decodes(), 4, "내려간 조각만 돌아올 때 다시 푼다");
}

#[test]
fn repeating_frames_with_different_hashes_and_crops_reuse_decodes() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::with_budget(8));
    frame(&mut store, "A", 4, 10);
    frame(&mut store, "B", 4, 20);
    let frames = [("A", [0, 0, 1, 1], 10), ("B", [1, 0, 1, 1], 20), ("A", [2, 0, 1, 1], 10)];

    for _ in 0..4 {
        for (hash, src, pixel) in frames {
            show_crop(&mut store, hash, src);
            assert_eq!(paint_crop(&cache, &store, hash, src).unwrap().rgba_bytes(), [pixel; 4]);
        }
    }
    assert_eq!(cache.decodes(), 3);
    assert_eq!(cache.unplaced_bytes(), 8);
}

#[test]
fn unplaced_failed_crops_are_bounded_even_at_zero_pixel_bytes() {
    let (mut store, cache) = (ImageStore::default(), DecodedCache::default());
    frame(&mut store, "A", 4, 10);
    for x in 4..(5 + MAX_UNPLACED_DECODED_ENTRIES as u32) {
        assert!(cache.get(&store, "A", [x, 0, 1, 1]).is_none());
    }

    cache.retain(&store, &HashSet::new());
    assert_eq!(cache.unplaced_bytes(), 0);
    assert_eq!(cache.inner.borrow().map.len(), MAX_UNPLACED_DECODED_ENTRIES);
}

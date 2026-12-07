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

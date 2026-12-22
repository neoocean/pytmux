//! 깨진 입력에서 패닉이 없고 상한을 넘는 할당이 없는지 잰다. 할당은 이 시험 이진만의 할당기가 센다.

use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::sync::Arc;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Value, json};
use vt::gfx::placeholder::{DIACRITICS, PLACEHOLDER, PhCell, PhColor};
use vt::gfx::sixel::SixelDecoder;
use vt::gfx::{self, ByteBudget, Ctx, ImageEngine, png};

thread_local! {
    static LIVE: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
}

struct Counting;

fn count(delta: isize) {
    // 스레드가 끝나는 중이면 세지 않는다.
    let _ = LIVE.try_with(|l| {
        l.set(l.get() + delta);
        let _ = PEAK.try_with(|p| p.set(p.get().max(l.get())));
    });
}

// SAFETY: 모든 할당을 그대로 `System` 에 넘기고 크기만 센다.
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        count(l.size() as isize);
        // SAFETY: 부르는 쪽의 계약을 그대로 넘긴다.
        unsafe { System.alloc(l) }
    }

    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        count(-(l.size() as isize));
        // SAFETY: 위와 같다 — `alloc` 이 `System` 에서 받은 것이다.
        unsafe { System.dealloc(p, l) }
    }
}

#[global_allocator]
static ALLOC: Counting = Counting;

/// `f` 가 도는 동안 이 스레드가 더 쥔 바이트의 꼭대기.
fn peak<T>(f: impl FnOnce() -> T) -> (T, usize) {
    let base = LIVE.with(Cell::get);
    PEAK.with(|p| p.set(base));
    let r = f();
    (r, (PEAK.with(Cell::get) - base) as usize)
}

const KB: usize = 1024;
const MB: usize = 1024 * KB;

/// xorshift64* — 씨앗이 고정이라 실패가 되풀이된다.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D) >> 16
    }

    fn below(&mut self, n: usize) -> usize {
        self.next() as usize % n.max(1)
    }

    fn pick<T: Copy>(&mut self, xs: &[T]) -> T {
        xs[self.below(xs.len())]
    }
}

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/vt_gfx.json")).expect("픽스처")
}

fn pngs() -> Vec<Vec<u8>> {
    let fx = fixture();
    let list = fx["png"].as_array().expect("png");
    list.iter().map(|c| STANDARD.decode(c[0].as_str().unwrap_or("")).expect("b64")).collect()
}

/// 청크 CRC 를 다시 세운다 — 깨뜨린 값이 CRC 검사를 지나 안쪽까지 들어가게.
fn refix(b: &mut [u8]) {
    let mut pos = 8;
    while pos + 12 <= b.len() {
        let len = u32::from_be_bytes([b[pos], b[pos + 1], b[pos + 2], b[pos + 3]]) as usize;
        let Some(end) = (pos + 8).checked_add(len).filter(|e| e + 4 <= b.len()) else { return };
        let mut crc = flate2::Crc::new();
        crc.update(&b[pos + 4..end]);
        b[end..end + 4].copy_from_slice(&crc.sum().to_be_bytes());
        pos = end + 4;
    }
}

fn mutate(rng: &mut Rng, b: &mut Vec<u8>) {
    for _ in 0..=rng.below(3) {
        if b.is_empty() {
            return;
        }
        let at = rng.below(b.len());
        match rng.below(5) {
            0 => b.truncate(at),
            1 => b.insert(at, rng.next() as u8),
            2 => {
                b.remove(at);
            }
            3 => b[at] = rng.pick(&[0, 1, 0x7F, 0x80, 0xFF]),
            _ => b[at] ^= 1 << rng.below(8),
        }
    }
}

/// 압축을 풀어 픽셀 줄(필터 바이트 포함)과 IHDR 을 고치고 다시 싼다 — zlib 검사합을 지나 픽셀
/// 해독까지 들어가는 깨진 입력.
fn mutate_pixels(rng: &mut Rng, b: &[u8]) -> Vec<u8> {
    use std::io::Read as _;
    let (mut head, mut idat, mut pos) = (b[..8].to_vec(), Vec::new(), 8);
    while pos + 12 <= b.len() {
        let len = u32::from_be_bytes([b[pos], b[pos + 1], b[pos + 2], b[pos + 3]]) as usize;
        let end = pos + 12 + len;
        match &b[pos + 4..pos + 8] {
            b"IDAT" => idat.extend_from_slice(&b[pos + 8..end - 4]),
            b"IEND" => {}
            _ => head.extend_from_slice(&b[pos..end]),
        }
        pos = end;
    }
    let mut raw = Vec::new();
    flate2::read::ZlibDecoder::new(&idat[..]).read_to_end(&mut raw).expect("좋은 씨앗");
    for _ in 0..=rng.below(4) {
        let at = rng.below(raw.len());
        raw[at] = rng.pick(&[0, 1, 2, 3, 4, 4, 5, 0xFF]);
    }
    match rng.below(6) {
        0 => head[16 + rng.below(8)] ^= rng.below(4) as u8, // 폭·높이
        1 => head[24] = rng.pick(&[1, 2, 4, 8, 16]),
        2 => head[25] = rng.pick(&[0, 2, 3, 4, 6]),
        3 => head[28] ^= 1,
        _ => {}
    }
    for (kind, data) in [(b"IDAT", deflate(&raw)), (b"IEND", Vec::new())] {
        head.extend_from_slice(&(data.len() as u32).to_be_bytes());
        head.extend_from_slice(kind);
        head.extend(data);
        head.extend_from_slice(&[0; 4]);
    }
    refix(&mut head);
    head
}

#[test]
fn broken_pngs_neither_panic_nor_balloon() {
    let seeds: Vec<_> = pngs().into_iter().filter(|b| png::decode_rgba(b).is_ok()).collect();
    let mut rng = Rng(1031);
    let mut ok = 0;
    for i in 0..30_000 {
        let mut b = seeds[rng.below(seeds.len())].clone();
        if i % 2 == 0 {
            b = mutate_pixels(&mut rng, &b);
        } else {
            mutate(&mut rng, &mut b);
            if i % 3 != 0 {
                refix(&mut b);
            }
        }
        let _ = png::size(&b, false);
        let (r, used) = peak(|| png::decode_rgba(&b));
        // 풀린 줄 + RGBA + 여유. 픽셀 상한이 1Mi 라 RGBA 가 4MiB, 16 비트 RGBA 원본이 8MiB 다.
        assert!(used < 32 * MB, "PNG #{i} 가 {used} 바이트를 잡았다");
        if let Ok(px) = r {
            let (w, h) = png::size(&b, true).expect("풀렸으면 크기도 있다");
            assert_eq!(px.len(), w as usize * h as usize * 4);
            ok += 1;
        }
    }
    assert!(ok > 1000, "거의 다 앞문에서 떨어졌다 — 안쪽을 안 쟀다: {ok}");
}

/// 큰 크기를 적고 자료는 조금만 준 입력은 **적힌 크기만큼 잡지 않는다**.
#[test]
fn lying_sizes_do_not_allocate_what_they_claim() {
    let mut e = ImageEngine::new(Arc::new(ByteBudget::default()));
    let tiny = STANDARD.encode(deflate(&[0; 64]));
    let ctx = Ctx::default();
    for body in [
        format!("i=1,s=4096,v=4096,o=z;{tiny}"),
        "i=1,s=4096,v=4096;AAAA".to_owned(),
        format!("i=1,f=8,s=4096,v=4096,o=z;{tiny}"),
        "i=1,s=4294967295,v=4294967295;AAAA".to_owned(),
        "i=1,f=24,s=4294967295,v=1;AAAA".to_owned(),
    ] {
        let (o, used) = peak(|| e.handle(&body, &ctx, false));
        let reply = o.reply.expect("i 가 있으면 답한다");
        assert!(!reply.contains("OK"), "{body} → {reply}");
        assert!(used < MB, "{body} 가 {used} 바이트를 잡았다");
    }
    // 압축 폭탄: 64MiB 의 0 이 64KiB 로 온다. 기대 크기(4 바이트)에서 멈춰야 한다.
    let bomb = STANDARD.encode(deflate(&vec![0; 64 * MB]));
    let (o, used) = peak(|| e.handle(&format!("i=1,s=1,v=1,o=z;{bomb}"), &ctx, false));
    assert_eq!(o.reply.as_deref(), Some("\x1b_Gi=1;EFBIG:image too large\x1b\\"));
    assert!(used < MB, "압축 폭탄이 {used} 바이트를 잡았다");
    assert_eq!(e.used(), 0);

    // PNG: 1024×1024 를 적고 자료는 아홉 바이트.
    let mut lie = pngs().into_iter().find(|b| png::size(b, true) == Ok((1024, 1024))).expect("씨앗");
    refix(&mut lie);
    let (r, used) = peak(|| png::decode_rgba(&lie));
    assert!(r.is_err() && used < MB, "거짓 크기 PNG 가 {used} 바이트를 잡았다");
}

fn deflate(raw: &[u8]) -> Vec<u8> {
    use std::io::Write as _;
    let mut z = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::best());
    z.write_all(raw).expect("메모리 쓰기");
    z.finish().expect("메모리 쓰기")
}

#[test]
fn too_many_png_chunks_are_refused() {
    let mut b = pngs().into_iter().find(|b| png::decode_rgba(b).is_ok()).expect("씨앗");
    let tail = b.split_off(8 + 25); // 시그니처 + IHDR 뒤에 빈 tEXt 를 끼운다
    for _ in 0..4100 {
        b.extend_from_slice(b"\0\0\0\0tEXt\0\0\0\0");
    }
    b.extend(tail);
    refix(&mut b);
    assert_eq!(png::decode_rgba(&b).map_err(|e| e.to_string()), Err("EFBIG:too many PNG chunks".into()));
}

#[test]
fn random_sixel_neither_panics_nor_depends_on_chunking() {
    let mut rng = Rng(793);
    let alphabet = b"??~~@N#!!\"$-;;0123456789\n\x07\x80\xff";
    let mut painted = 0;
    for i in 0..4_000 {
        let body: Vec<u8> = (0..rng.below(300)).map(|_| rng.pick(alphabet)).collect();
        let params = [rng.below(11) as i64, rng.below(3) as i64];
        let mut whole = SixelDecoder::new(&params);
        whole.feed(&body);
        let (whole, used) = peak(|| whole.finish());
        assert!(used <= gfx::MAX_IMAGE_BYTES + MB, "sixel #{i} 가 {used} 바이트를 잡았다");
        let mut parts = SixelDecoder::new(&params);
        let mut rest = &body[..];
        while !rest.is_empty() {
            let (a, b) = rest.split_at(rng.below(9).clamp(1, rest.len()));
            parts.feed(a);
            rest = b;
        }
        let parts = parts.finish();
        assert_eq!(whole.is_ok(), parts.is_ok(), "조각내기가 판정을 바꿨다: {body:?}");
        if let (Ok(a), Ok(b)) = (whole, parts) {
            assert_eq!(a, b, "조각내기가 그림을 바꿨다: {body:?}");
            painted += usize::from(a.is_some());
        }
    }
    assert!(painted > 500, "거의 안 칠했다: {painted}");
}

/// 거의 말이 되는 명령과 완전한 쓰레기를 섞어 먹이고, 단계마다 회계가 맞는지 본다.
#[test]
fn random_commands_keep_the_books_straight() {
    let png64: Vec<String> = pngs().iter().filter(|b| b.len() < 500).map(|b| STANDARD.encode(b)).collect();
    let small = STANDARD.encode(deflate(&[7; 6 * 5 * 4]));
    let nums = ["0", "1", "2", "3", "5", "9", "40", "1000", "4096", "4294967295", "-1", "-2147483648", "2147483647", "x", ""];
    let mut rng = Rng(42);
    let mut stored = 0;
    for round in 0..12 {
        let total = rng.pick(&[2_000, 50_000, 256 * MB]);
        let budget = Arc::new(ByteBudget::new(total));
        let limit = rng.pick(&[1_000, 9_000, 64 * MB]);
        let mut e = ImageEngine::with_pane_limit(budget.clone(), limit);
        let mut other = ImageEngine::new(budget.clone());
        for step in 0..1_500 {
            let alt = rng.below(8) == 0;
            let ctx = Ctx {
                alt,
                x: rng.below(80) as i64,
                y: rng.below(24) as i64,
                scrolled: step,
                display_ok: rng.below(5) != 0,
                cell_px: rng.pick(&[(10, 20), (1, 1), (0, 0), (-5, 1 << 40)]),
                now: step as f64 / 50.0,
                ..Ctx::default()
            };
            let mut body = format!("a={}", rng.pick(&["t", "T", "T", "p", "p", "f", "f", "a", "c", "d", "q", "?"]));
            for _ in 0..rng.below(7) {
                let k = rng.pick(b"iIpPQHVxywhXYcrzCUmqsvdefSO") as char;
                let v = match k {
                    'd' => rng.pick(&["a", "A", "i", "I", "n", "N", "f", "F", "r", "R", "p", "z", "c", "?"]),
                    'e' => rng.pick(&["t", "T", "p", "f", "zz"]),
                    'i' | 'P' => rng.pick(&["1", "2", "3"]),
                    _ => rng.pick(&nums),
                };
                body += &format!(",{k}={v}");
            }
            body += &match rng.below(4) {
                0 => format!(",f=100;{}", rng.pick(&png64.iter().map(String::as_str).collect::<Vec<_>>())),
                1 => format!(",s=6,v=5,f=32,o=z;{small}"),
                2 => format!(",i=1,s=6,v=5,f=32,o=z;{small}"),
                _ => String::new(),
            };
            if rng.below(12) == 0 {
                let mut raw = body.into_bytes();
                mutate(&mut rng, &mut raw);
                body = String::from_utf8_lossy(&raw).into_owned();
            }
            let engine = if rng.below(6) == 0 { &mut other } else { &mut e };
            let o = engine.handle(&body, &ctx, rng.below(40) == 0);
            if let Some(r) = o.reply {
                assert!(r.starts_with("\x1b_G") && r.ends_with("\x1b\\") && !r.contains('\n'), "{r:?}");
            }
            let (top, m) = (rng.below(20) as i64, rng.below(5) as i64);
            match rng.below(12) {
                0 => drop(e.region_scroll_up(alt, step, top, top + 4, m)),
                1 => drop(e.scroll_down(alt, step, top, top + 9, m)),
                2 => drop(e.scroll_up_region(alt, step, top, 23, m)),
                3 => drop(e.prune(alt, step, 50)),
                4 => drop(e.anim_step(alt, ctx.now, &mut 2)),
                5 => drop(e.clear_sixel_area(alt, step, step + 3, 0, top)),
                6 => drop(e.put_sixel(12, 9, vec![1; 12 * 9 * 4], &ctx, m)),
                7 if step % 40 == 0 => e.drop_alt(),
                8 if step % 40 == 0 => e.clear_display(alt, step, 24, m == 1),
                9 => {
                    let ch = |i: usize| char::from_u32(DIACRITICS[i % 297]).unwrap_or(' ');
                    let data = format!("{PLACEHOLDER}{}{}", ch(rng.below(300)), ch(rng.below(300)));
                    let cell = |x| PhCell::parse(x, &data, PhColor::Rgb(1 + x as u32 % 3), PhColor::Default);
                    let row: Vec<_> = (0..9).filter_map(cell).collect();
                    let _ = e.placeholder_blanks(alt, &row, 80);
                    let _ = e.wire_placeholders(alt, [(0, row)], 80, ctx.cell_px);
                }
                _ => {}
            }
            for w in e.wire_placements(alt, step, 10, 10, 24) {
                assert!((0..=0xFFFF).contains(&w.col) && w.cols > 0, "{w:?}");
            }
            for engine in [&e, &other] {
                let held: usize =
                    [false, true].iter().flat_map(|a| &engine.layer(*a).images).map(|i| i.held()).sum();
                assert_eq!(engine.used(), held, "{round}/{step}: 회계가 어긋났다 · {body}");
            }
            assert!(e.used() <= limit, "{round}/{step}: 패널 상한을 넘었다");
            assert_eq!(budget.used(), e.used() + other.used());
            assert!(budget.used() <= total, "{round}/{step}: 전체 상한을 넘었다");
            stored += usize::from(e.used() > 0);
        }
        // 되살린 것을 내보내 다시 되살리면 그대로다(첫 왕복은 두 층에 겹친 id 를 정본처럼 하나만 남긴다).
        let budget2 = Arc::new(ByteBudget::default());
        let again = |d: &Value| {
            let mut back = ImageEngine::new(budget2.clone());
            back.restore_state(d, 0, Some(0), 0.0);
            back.export_state(0, Some(0), &mut usize::MAX.clone())
        };
        if let Some(once) = e.export_state(1500, Some(1500), &mut usize::MAX.clone()).as_ref().and_then(again) {
            assert!(again(&once).as_ref() == Some(&once), "{round}: 두 번째 왕복이 달라졌다");
        }
        assert_eq!(budget2.used(), 0, "사라진 엔진이 예산을 쥐고 있다");
        drop((e, other));
        assert_eq!(budget.used(), 0);
    }
    assert!(stored > 5_000, "거의 저장하지 않았다: {stored}");
}

#[test]
fn hostile_restart_values_are_skipped() {
    let base = json!({"main": {
        "images": [{"id": 5, "number": 0, "fmt": 32, "w": 1, "h": 1, "data": "AAAAAA==",
            "anim": {"frames": ["AAAAAA=="], "gaps": [0, 4], "current": 1, "state": 3, "max_loops": 0, "loop": 0}}],
        "placements": [{"image_id": 5, "pid": 0, "srow": 1, "col": 2, "cols": 3, "rows": 4, "z": 0,
            "x": 0, "y": 0, "src": [0, 0, 1, 1], "uid": 3, "parent": 0, "h": 0, "v": 0}],
        "virtual": [{"image_id": 5, "pid": 1, "cols": 3, "rows": 4, "z": 0, "src": [0, 0, 1, 1], "uid": 4}]}});
    let evil = [
        json!(null), json!(-1), json!(0), json!(1.5), json!(true), json!("x"), json!([]), json!({}),
        json!(i64::MAX), json!(u64::MAX), json!(i64::MIN), json!((1_i64 << 62) - 1), json!([1, 2, 3, "4"]),
    ];
    // 모든 칸을 하나씩 나쁜 값으로 바꾼다.
    let mut paths = Vec::new();
    walk(&base, String::new(), &mut paths);
    assert!(paths.len() > 30);
    for p in &paths {
        for v in &evil {
            let mut d = base.clone();
            *d.pointer_mut(p).expect("방금 걸은 길") = v.clone();
            let mut e = ImageEngine::new(Arc::new(ByteBudget::default()));
            e.restore_state(&d, 0, None, 0.0);
            e.wire_placements(false, 0, 0, 0, 24);
            e.anim_step(false, 9.0, &mut 9);
            e.handle("a=T,i=9,s=1,v=1;AAAAAA==", &Ctx::default(), false);
            assert!(e.used() <= 12);
        }
    }
}

fn walk(v: &Value, at: String, out: &mut Vec<String>) {
    match v {
        Value::Object(m) => m.iter().for_each(|(k, v)| walk(v, format!("{at}/{k}"), out)),
        Value::Array(a) => a.iter().enumerate().for_each(|(i, v)| walk(v, format!("{at}/{i}"), out)),
        _ => {}
    }
    out.push(at);
}

//! 그래픽 저장소·해독기를 정본의 답과 대조한다. 픽스처는 `client/scripts/gen_vt_gfx_fixture.py` 가
//! 정본(`kittygfx`·`sixelgfx`·`pngdecode`·`kittyplaceholder`)을 돌려 뽑는다.

use std::sync::Arc;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use vt::gfx::placeholder::{DIACRITICS, PhCell, PhColor, tile};
use vt::gfx::sixel::SixelDecoder;
use vt::gfx::{self, AnimTimer, ByteBudget, Ctx, GfxError, Image, ImageEngine, png};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/vt_gfx.json")).expect("픽스처")
}

fn sha16(b: &[u8]) -> String {
    Sha256::digest(b).iter().take(8).map(|b| format!("{b:02x}")).collect()
}

fn n(v: &Value) -> i64 {
    v.as_i64().unwrap_or_else(|| panic!("정수가 아니다: {v}"))
}

fn arr(v: &Value) -> &[Value] {
    v.as_array().unwrap_or_else(|| panic!("목록이 아니다: {v}"))
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or_else(|| panic!("글이 아니다: {v}"))
}

fn ints<const N: usize>(v: &Value) -> [i64; N] {
    arr(v).iter().map(n).collect::<Vec<_>>().try_into().expect("길이")
}

fn or_err<T>(r: Result<T, GfxError>, f: impl FnOnce(T) -> Value) -> Value {
    r.map_or_else(|e| json!(e.to_string()), f)
}

#[test]
fn limits_match_the_canon() {
    let fx = fixture();
    let ours = json!({
        "MAX_APC_BODY": gfx::MAX_APC_BODY, "MAX_SIDE": gfx::MAX_SIDE,
        "MAX_IMAGE_BYTES": gfx::MAX_IMAGE_BYTES, "MAX_PANE_BYTES": gfx::MAX_PANE_BYTES,
        "MAX_TOTAL_BYTES": gfx::MAX_TOTAL_BYTES, "MAX_IMAGES": gfx::MAX_IMAGES,
        "MAX_PLACEMENTS": gfx::MAX_PLACEMENTS, "MAX_CELLS": gfx::MAX_CELLS,
        "MAX_ENCODED": gfx::MAX_ENCODED, "PERSIST_MAX_BYTES": gfx::PERSIST_MAX_BYTES,
        "MAX_REL_DEPTH": gfx::MAX_REL_DEPTH, "MAX_FRAMES": gfx::MAX_FRAMES,
        "DEFAULT_GAP": gfx::DEFAULT_GAP, "MAX_BLEND_PIXELS": gfx::MAX_BLEND_PIXELS,
        "MIN_ANIM_GAP": gfx::MIN_ANIM_GAP, "MAX_LIVE_ANIMS": gfx::MAX_LIVE_ANIMS,
    });
    assert_eq!(ours, fx["limits"]);
    assert_eq!(json!(DIACRITICS.to_vec()), fx["diacritics"]);
}

#[test]
fn indexed_images_use_the_canon_palette() {
    // 색인 0..=247 은 256 색 표 그대로다(248.. 는 kitty 특수색 — 줄거리가 잰다).
    let fx = fixture();
    let body: Vec<u8> = (0..248).map(|i| i as u8).collect();
    let mut e = ImageEngine::new(Arc::new(ByteBudget::default()));
    e.handle(&format!("i=1,f=8,s=248,v=1;{}", STANDARD.encode(body)), &Ctx::default(), false);
    let rgb = &e.layer(false).image(1).expect("그림").root.data;
    let ours: Vec<String> =
        rgb.chunks(3).map(|p| format!("{:02x}{:02x}{:02x}", p[0], p[1], p[2])).collect();
    assert_eq!(json!(ours), json!(arr(&fx["palette"])[..248]));
}

#[test]
fn png_decoding_matches() {
    let fx = fixture();
    let cases = arr(&fx["png"]);
    let (mut decoded, mut edge) = (0, 0);
    for (i, c) in cases.iter().enumerate() {
        let data = STANDARD.decode(text(&c[0])).expect("base64");
        let size = |anim| or_err(png::size(&data, anim), |(w, h)| json!([w, h]));
        assert_eq!(size(false), c[1], "size #{i} {}", c[0]);
        assert_eq!(size(true), c[2], "size(animation) #{i} {}", c[0]);
        let px = or_err(png::decode_rgba(&data), |p| json!([sha16(&p), p.len()]));
        // 깨진 zlib 스트림을 어느 비트에서 알아채나는 zlib 과 miniz 가 다르다: 정본이 «깨졌다» 인 것을
        // 우리는 «넘친다»·«모자란다» 로 볼 수 있다. 셋 다 EINVAL 이라 그림은 똑같이 거절된다(의도한
        // 차이). 그 짝만 눈감고 몇 건인지 센다.
        let ours_late = px == "EINVAL:excess PNG pixel data" || px == "EINVAL:truncated PNG pixel data";
        if ours_late && c[3] == "EINVAL:bad PNG zlib data" {
            edge += 1;
            continue;
        }
        assert_eq!(px, c[3], "decode #{i} {}", c[0]);
        decoded += usize::from(px.is_array());
    }
    println!("zlib 오류 문구가 갈린 표본: {edge}");
    assert!(edge <= 3, "zlib 오류 자리가 자주 갈린다: {edge}");
    assert!(decoded > 80 && cases.len() - decoded > 100, "표본이 한쪽으로 쏠렸다: {decoded}");
}

#[test]
fn sixel_decoding_matches() {
    for (i, c) in arr(&fixture()["sixel"]).iter().enumerate() {
        let params: Vec<i64> = arr(&c[0]).iter().map(n).collect();
        let body: String =
            arr(&c[1]).iter().map(|p| text(&p[0]).repeat(n(&p[1]) as usize)).collect();
        let step = n(&c[2]) as usize;
        let mut d = SixelDecoder::new(&params);
        for part in body.as_bytes().chunks(if step == 0 { body.len().max(1) } else { step }) {
            d.feed(part);
        }
        let ours = or_err(d.finish(), |r| {
            r.map_or(Value::Null, |r| json!([r.width, r.height, sha16(&r.rgba)]))
        });
        assert_eq!(ours, c[3], "sixel #{i} {}", &c.to_string()[..c.to_string().len().min(300)]);
    }
}

#[test]
fn placeholder_tiles_match() {
    for c in arr(&fixture()["tile"]) {
        let ([bw, bh], [cw, ch]) = (ints(&c[1]), ints(&c[2]));
        let ours = tile(ints(&c[0]), (bw, bh), (cw, ch), n(&c[3]), n(&c[4]), n(&c[5]));
        assert_eq!(ours.map_or(Value::Null, |(a, b, s)| json!([a, b, s])), c[6], "{c}");
    }
}

#[test]
fn animation_clock_matches() {
    for (s, steps) in arr(&fixture()["timer"]).iter().enumerate() {
        let mut t = AnimTimer::new();
        for (i, st) in arr(steps).iter().enumerate() {
            let now = n(&st[0][1]) as f64 / 1000.0;
            if st[0][0] == "wake" {
                t.wake(n(&st[0][2]), now);
            } else {
                t.fire(now, |k, _| st[0][2][*k as usize].as_i64().map(|w| w as f64 / 1000.0));
            }
            let same = match (t.due(), st[1].as_f64()) {
                (Some(a), Some(b)) => (a * 1000.0 - b).abs() < 1e-6,
                (a, b) => a.is_none() && b.is_none(),
            };
            assert!(same && t.len() as i64 == n(&st[2]), "시계 {s}/{i}: {:?} ≠ {st}", t.due());
        }
    }
}

// ── 줄거리 ──────────────────────────────────────────────────────────────────

struct Rig {
    pane_limit: usize,
    total: usize,
    ctx: Ctx,
    eng: ImageEngine,
}

fn ms(t: f64) -> i64 {
    (t * 1000.0).round() as i64
}

impl Rig {
    fn new(s: &Value) -> Self {
        let get = |k: &str, d: usize| s.get(k).map_or(d, |v| n(v) as usize);
        let (pane_limit, total) =
            (get("pane_limit", gfx::MAX_PANE_BYTES), get("total", gfx::MAX_TOTAL_BYTES));
        let ctx = Ctx { display_ok: true, ..Ctx::default() };
        Self { pane_limit, total, ctx, eng: Self::engine(pane_limit, total) }
    }

    fn engine(pane_limit: usize, total: usize) -> ImageEngine {
        ImageEngine::with_pane_limit(Arc::new(ByteBudget::new(total)), pane_limit)
    }

    fn cells(v: &Value) -> Vec<PhCell> {
        arr(v)
            .iter()
            .filter_map(|c| {
                let color = |v| PhColor::from_name(text(v));
                PhCell::parse(n(&c[0]), text(&c[1]), color(&c[2]), color(&c[3]))
            })
            .collect()
    }

    fn run(&mut self, op: &Value) -> Value {
        let a = &arr(op)[1..];
        let alt = a.first().and_then(Value::as_i64) == Some(1);
        let i = |k: usize| n(&a[k]);
        let e = &mut self.eng;
        match text(&op[0]) {
            "ctx" => {
                let [alt, x, y, scrolled, lines, columns, ok, cw, ch, now] = ints(&a[0]);
                self.ctx = Ctx {
                    alt: alt == 1,
                    x,
                    y,
                    scrolled,
                    lines,
                    columns,
                    display_ok: ok == 1,
                    cell_px: (cw, ch),
                    now: now as f64 / 1000.0,
                };
                Value::Null
            }
            "apc" => {
                let o = e.handle(text(&a[0]), &self.ctx, i(1) == 1);
                json!([o.reply, o.cursor.map(|m| [m.cols, m.rows])])
            }
            "repeat" => {
                let (mut count, mut last) = (0, None);
                for k in 1..=i(1) {
                    let body = text(&a[0]).replace("{n}", &k.to_string());
                    if let Some(r) = e.handle(&body, &self.ctx, false).reply {
                        count += 1;
                        last = Some(r);
                    }
                }
                json!([count, last])
            }
            "sixel" => {
                let params: Vec<i64> = arr(&a[0]).iter().map(n).collect();
                let mut d = SixelDecoder::new(&params);
                d.feed(text(&a[1]).as_bytes());
                let r = d.finish().and_then(|r| {
                    r.map(|r| e.put_sixel(r.width, r.height, r.rgba, &self.ctx, i(2))).transpose()
                });
                or_err(r, |r| json!(r))
            }
            "scroll_down" => json!(e.scroll_down(alt, i(1), i(2), i(3), i(4))),
            "scroll_up_region" => json!(e.scroll_up_region(alt, i(1), i(2), i(3), i(4))),
            "region_scroll_up" => json!(e.region_scroll_up(alt, i(1), i(2), i(3), i(4))),
            "prune" => json!(e.prune(alt, i(1), i(2))),
            "clear_sixel_area" => json!(e.clear_sixel_area(alt, i(1), i(2), i(3), i(4))),
            "clear_display" => {
                e.clear_display(alt, i(1), i(2), i(3) == 1);
                Value::Null
            }
            "drop_alt" => {
                e.drop_alt();
                Value::Null
            }
            "reset" => {
                e.reset();
                Value::Null
            }
            "anim_step" => {
                let mut budget = i(2) as usize;
                let (changed, wait) = e.anim_step(alt, i(1) as f64 / 1000.0, &mut budget);
                json!([changed, wait.map(ms), budget, e.anim_live(alt)])
            }
            "wire" => {
                let w = e.wire_placements(alt, i(1), i(2), i(3), i(4));
                gfx::img_place_msg(1, alt, &w)["placements"].clone()
            }
            "cells" => {
                let rows: Vec<_> =
                    arr(&a[2]).iter().map(|r| (n(&r[0]), Self::cells(&r[1]))).collect();
                let blanks: Vec<_> =
                    rows.iter().map(|(_, c)| e.placeholder_blanks(alt, c, i(1))).collect();
                let w = e.wire_placeholders(alt, rows, i(1), self.ctx.cell_px);
                let w: Vec<_> = w.iter().map(gfx::WirePlacement::to_value).collect();
                json!([w, blanks, e.placeholder_sig(alt)])
            }
            "find" => {
                let mut out = Vec::new();
                for img in [false, true].iter().flat_map(|a| &e.layer(*a).images) {
                    let frames = img.anim.iter().flat_map(|a| &a.frames);
                    for b in std::iter::once(&img.root).chain(frames) {
                        let got = e.image_by_hash(b.hash()).expect("해시로 못 찾았다");
                        out.push(json!([&**b.hash(), got.nbytes()]));
                    }
                }
                out.push(json!(e.image_by_hash(&"0".repeat(32)).map(|b| b.nbytes())));
                json!(out)
            }
            "roundtrip" => {
                let mut left = i(2) as usize;
                let d = e.export_state(i(0), a[1].as_i64(), &mut left);
                self.eng = Self::engine(self.pane_limit, self.total);
                let restored = d.as_ref().map_or(0, |d| {
                    self.eng.restore_state(d, i(3), a[4].as_i64(), self.ctx.now)
                });
                json!([d, left, restored])
            }
            "restore" => json!(e.restore_state(&a[0], i(1), Some(i(2)), self.ctx.now)),
            other => panic!("모르는 연산 {other}"),
        }
    }

    fn state(&self) -> Value {
        let e = &self.eng;
        let image = |i: &Image| {
            let anim = i.anim.as_ref().map(|a| {
                let frames: Vec<&str> = a.frames.iter().map(|f| &**f.hash()).collect();
                let loops = (a.current, a.state, a.max_loops, a.loops);
                json!([frames, a.gaps, loops.0, loops.1, loops.2, loops.3, ms(a.shown_at)])
            });
            let r = &i.root;
            json!([
                i.id, i.number, r.fmt, r.width, r.height, &**r.hash(), r.nbytes(),
                i.sixel as u8, i.indexed as u8, anim
            ])
        };
        let layer = |alt| {
            let y = e.layer(alt);
            let places = y.placements.iter().map(|p| {
                json!([
                    p.image_id, p.pid, p.abs_row, p.col, p.cols, p.rows, p.z, p.x_off, p.y_off,
                    p.src, p.uid, p.parent, p.rel.0, p.rel.1
                ])
            });
            let virt = y
                .virtuals
                .iter()
                .map(|v| json!([v.image_id, v.pid, v.cols, v.rows, v.z, v.src, v.uid]));
            json!([
                y.images.iter().map(image).collect::<Vec<_>>(),
                places.collect::<Vec<_>>(),
                virt.collect::<Vec<_>>()
            ])
        };
        json!([
            layer(false), layer(true), e.used(), e.has_pending() as u8, e.has_anim() as u8,
            e.has_sixel(false) as u8, e.has_sixel(true) as u8, e.is_empty() as u8
        ])
    }
}

#[test]
fn engine_scenarios_match_step_by_step() {
    let fx = fixture();
    let mut steps = 0;
    for s in arr(&fx["scenarios"]) {
        let mut rig = Rig::new(s);
        for (i, st) in arr(&s["steps"]).iter().enumerate() {
            let (op, want) = (&st[0], &st[2]);
            let ret = rig.run(op);
            let at = || format!("{} · 단계 {i} · {op}", s["name"]);
            assert_eq!(ret, st[1], "답이 다르다: {}", at());
            let state = rig.state();
            if want.is_string() {
                let got = sha16(state.to_string().as_bytes());
                assert_eq!(json!(got), *want, "상태가 다르다: {}\n{state}", at());
            } else {
                assert_eq!(state, *want, "상태가 다르다: {}", at());
            }
            steps += 1;
        }
    }
    assert!(steps > 5000, "줄거리가 줄었다: {steps}");
}

#[test]
fn image_messages_have_the_wire_shape() {
    let mut e = ImageEngine::new(Arc::new(ByteBudget::default()));
    let px: Vec<u8> = (0..300 * 100 * 3).map(|i| (i % 251) as u8).collect();
    e.handle(&format!("i=1,f=24,s=300,v=100;{}", STANDARD.encode(&px)), &Ctx::default(), false);
    let img = e.layer(false).image(1).expect("그림").shown().clone();
    let hash = &**img.hash();
    assert_eq!(
        gfx::img_put_msg(7, &img),
        json!({"t": "img-put", "pane": 7, "hash": hash, "fmt": 24, "w": 300, "h": 100, "size": 90000})
    );
    let mut back = Vec::new();
    for off in gfx::img_data_offsets(&img) {
        let m = gfx::img_data_msg(&img, off, Some(5));
        assert_eq!((n(&m["off"]) as usize, n(&m["total"])), (back.len(), 90000));
        assert_eq!((&m["t"], &m["hash"], &m["_req_token"]), (&json!("img-data"), &json!(hash), &json!(5)));
        back.extend(STANDARD.decode(text(&m["data"])).expect("base64"));
    }
    assert_eq!(back, px);
    assert_eq!(gfx::img_data_offsets(&img).count(), 2);
    assert!(gfx::img_data_msg(&img, 0, None).get("_req_token").is_none());
    assert_eq!(
        gfx::img_place_msg(7, true, &[]),
        json!({"t": "img-place", "pane": 7, "alt": true, "placements": []})
    );
}

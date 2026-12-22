//! 세션유지 재시작 — 그림 상태를 상태 파일 값(JSON)으로 싣고 되살린다. 모양은 정본과 같다(파이썬
//! 서버가 쓴 값을 Rust 서버가 읽고 그 반대도 된다).
//!
//! 되살릴 때는 **바깥에서 온 값처럼** 검증한다: 평소 저장 경로와 같은 상한을 다시 재고, 틀린 항목은
//! 그 항목만 건너뛴다.

use std::collections::HashSet;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Map, Value, json};

use super::command::{MAX_U32, b64, bpp};
use super::engine::FIRST_AUTO_ID;
use super::{
    Anim, Bitmap, Image, ImageEngine, MAX_CELLS, MAX_ENCODED, MAX_FRAMES, MAX_IMAGE_BYTES,
    MAX_IMAGES, MAX_PLACEMENTS, MAX_SIDE, Placement, Virtual, png,
};

const MAX_UID: i64 = (1 << 62) - 1;
const I32: std::ops::RangeInclusive<i64> = i32::MIN as i64..=i32::MAX as i64;

/// 범위 안의 **정수** 칸(불리언·실수·없음은 `None`).
fn int(d: &Value, k: &str, range: std::ops::RangeInclusive<i64>) -> Option<i64> {
    d.get(k)?.as_i64().filter(|v| range.contains(v))
}

/// 없으면 0 인 칸.
fn int_or_0(d: &Value, k: &str, range: std::ops::RangeInclusive<i64>) -> Option<i64> {
    if d.get(k).is_none() { Some(0) } else { int(d, k, range) }
}

/// 정본의 `it.get(k) == 1`(파이썬은 `True == 1` 도 참이다).
fn flag(d: &Value, k: &str) -> bool {
    d.get(k).is_some_and(|v| v.as_f64() == Some(1.0) || v == &Value::Bool(true))
}

fn src(d: &Value, max: i64) -> Option<[i64; 4]> {
    let a = d.get("src")?.as_array()?;
    let v: Vec<i64> =
        a.iter().map(|v| v.as_i64().filter(|v| (0..=max).contains(v))).collect::<Option<_>>()?;
    v.try_into().ok()
}

fn list<'a>(d: &'a Value, k: &str) -> &'a [Value] {
    d.get(k).and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

fn restored_image(d: &Value) -> Option<Image> {
    let id = int(d, "id", 1..=MAX_U32)? as u32;
    let number = int(d, "number", 0..=MAX_U32)? as u32;
    let fmt = int(d, "fmt", 24..=100).filter(|f| matches!(f, 24 | 32 | 100))?;
    let (w, h) = (int(d, "w", 1..=MAX_SIDE)? as u32, int(d, "h", 1..=MAX_SIDE)? as u32);
    let text = d.get("data")?.as_str().filter(|s| s.len() <= MAX_ENCODED)?;
    let raw = b64(text).ok()?;
    let ok = match bpp(fmt) {
        None => png::size(&raw, false) == Ok((w, h)),
        Some(px) => raw.len() == w as usize * h as usize * px,
    };
    if !ok || raw.len() > MAX_IMAGE_BYTES {
        return None;
    }
    let sixel = flag(d, "sixel") && fmt == 32;
    let indexed = flag(d, "indexed") && fmt != 100 && !sixel;
    let root = Bitmap::new(fmt as u8, w, h, raw);
    Some(Image { id, number, root, sixel, indexed, anim: None })
}

/// 프레임 바이트 합이 `room` 을 넘으면 디코드하기 전에 거절한다.
fn restored_anim(d: &Value, img: &Image, room: i64, now: f64) -> Option<Anim> {
    let frames = d.get("frames")?.as_array()?;
    let gaps = d.get("gaps")?.as_array()?;
    if frames.is_empty() || frames.len() + 1 > MAX_FRAMES || gaps.len() != frames.len() + 1 {
        return None;
    }
    let gaps: Vec<i64> = gaps
        .iter()
        .map(|g| g.as_i64().filter(|g| (0..=MAX_U32).contains(g)))
        .collect::<Option<_>>()?;
    let current = int(d, "current", 1..=gaps.len() as i64)? as usize;
    let state = int(d, "state", 0..=3)? as u8;
    let max_loops = int(d, "max_loops", 0..=MAX_U32)?;
    let loops = int(d, "loop", 0..=MAX_U32)?;
    let (w, h) = (img.root.width, img.root.height);
    let size = w as usize * h as usize * 4;
    if (size * frames.len()) as i64 > room {
        return None;
    }
    let frames = frames
        .iter()
        .map(|f| {
            let raw = b64(f.as_str().filter(|s| s.len() <= MAX_ENCODED)?).ok()?;
            (raw.len() == size).then(|| Bitmap::new(32, w, h, raw))
        })
        .collect::<Option<_>>()?;
    Some(Anim { frames, gaps, current, state, max_loops, loops, shown_at: now })
}

fn restored_placement(d: &Value, base: i64) -> Option<Placement> {
    let cells = 1..=MAX_CELLS;
    let uid = int_or_0(d, "uid", 0..=MAX_UID)? as u64;
    let parent = int_or_0(d, "parent", 0..=MAX_UID)? as u64;
    if parent != 0 && parent == uid {
        return None;
    }
    Some(Placement {
        image_id: int(d, "image_id", 0..=MAX_U32)? as u32,
        pid: int(d, "pid", 0..=MAX_U32)? as u32,
        abs_row: base + int(d, "srow", -(1 << 31)..=1 << 16)?,
        col: int(d, "col", 0..=1 << 16)?,
        cols: int(d, "cols", cells.clone())?,
        rows: int(d, "rows", cells)?,
        z: int(d, "z", I32)?,
        x_off: int(d, "x", 0..=MAX_U32)?,
        y_off: int(d, "y", 0..=MAX_U32)?,
        src: src(d, MAX_U32)?,
        uid,
        parent,
        rel: (int_or_0(d, "h", I32)?, int_or_0(d, "v", I32)?),
    })
}

fn restored_virtual(d: &Value) -> Option<Virtual> {
    let cells = 1..=MAX_CELLS;
    Some(Virtual {
        image_id: int(d, "image_id", 1..=MAX_U32)? as u32,
        pid: int(d, "pid", 0..=MAX_U32)? as u32,
        cols: int(d, "cols", cells.clone())?,
        rows: int(d, "rows", cells)?,
        z: int(d, "z", I32)?,
        src: src(d, MAX_SIDE).filter(|s| s[2] >= 1 && s[3] >= 1)?,
        uid: int_or_0(d, "uid", 0..=MAX_UID)? as u64,
    })
}

fn export_image(img: &Image, full: bool) -> Value {
    let b = &img.root;
    let mut v = json!({
        "id": img.id, "number": img.number, "fmt": b.fmt, "w": b.width, "h": b.height,
        "data": STANDARD.encode(&b.data),
    });
    if img.sixel {
        v["sixel"] = json!(1);
    }
    if img.indexed {
        v["indexed"] = json!(1);
    }
    if let Some(a) = img.anim.as_ref().filter(|_| full) {
        let frames: Vec<String> = a.frames.iter().map(|f| STANDARD.encode(&f.data)).collect();
        v["anim"] = json!({
            "frames": frames, "gaps": a.gaps, "current": a.current, "state": a.state,
            "max_loops": a.max_loops, "loop": a.loops,
        });
    }
    v
}

fn export_placement(p: &Placement, base: i64) -> Value {
    let mut v = json!({
        "image_id": p.image_id, "pid": p.pid, "srow": p.abs_row - base, "col": p.col,
        "cols": p.cols, "rows": p.rows, "z": p.z, "x": p.x_off, "y": p.y_off, "src": p.src,
        "uid": p.uid,
    });
    if p.parent != 0 {
        v["parent"] = json!(p.parent);
        v["h"] = json!(p.rel.0);
        v["v"] = json!(p.rel.1);
    }
    v
}

impl ImageEngine {
    /// 재시작 상태에 실을 값(실을 것이 없으면 `None`). `scrolled` = 화면별 지금 스크롤 카운터(alt 를
    /// 떠나 있으면 `None`). `budget` = 서버 전체가 나눠 쓰는 남은 바이트
    /// ([`super::PERSIST_MAX_BYTES`] 에서 시작) — 최근에 쓴 그림부터 담고, 안 드는 그림은 버린다.
    pub fn export_state(
        &self,
        scrolled_main: i64,
        scrolled_alt: Option<i64>,
        budget: &mut usize,
    ) -> Option<Value> {
        let mut out = Map::new();
        for (name, base) in [("main", Some(scrolled_main)), ("alt", scrolled_alt)] {
            let Some(base) = base else { continue };
            let layer = self.layer(name == "alt");
            let mut kept = HashSet::new();
            let mut imgs = Vec::new();
            for img in layer.images.iter().rev() {
                // 애니메이션은 프레임까지 예산에 들면 통째로, 아니면 뿌리 프레임만 싣는다.
                let full = img.anim.as_ref().is_some_and(|a| !a.frames.is_empty())
                    && img.held() <= *budget;
                let cost = if full { img.held() } else { img.root.nbytes() };
                if cost > *budget {
                    continue;
                }
                *budget -= cost;
                kept.insert(img.id);
                imgs.push(export_image(img, full));
            }
            if imgs.is_empty() {
                continue;
            }
            imgs.reverse(); // LRU 차례(뒤 = 최근)를 되살린다
            let places: Vec<Value> = layer
                .placements
                .iter()
                .filter(|p| kept.contains(&p.image_id))
                .map(|p| export_placement(p, base))
                .collect();
            let virt: Vec<Value> = layer
                .virtuals
                .iter()
                .filter(|v| kept.contains(&v.image_id))
                .map(|v| {
                    json!({
                        "image_id": v.image_id, "pid": v.pid, "cols": v.cols, "rows": v.rows,
                        "z": v.z, "src": v.src, "uid": v.uid,
                    })
                })
                .collect();
            let mut sub = json!({"images": imgs, "placements": places});
            if !virt.is_empty() {
                sub["virtual"] = json!(virt);
            }
            out.insert(name.to_owned(), sub);
        }
        (!out.is_empty()).then_some(Value::Object(out))
    }

    /// [`Self::export_state`] 값을 되살린다 → 되살린 그림 수. 글(스크롤백·화면·alt)을 다 피드한 **뒤**에
    /// 부르고, 이어서 [`Self::prune`] 과 `on_overwrite` 훅([`Self::has_sixel`])을 다시 잡는다.
    pub fn restore_state(
        &mut self,
        d: &Value,
        scrolled_main: i64,
        scrolled_alt: Option<i64>,
        now: f64,
    ) -> usize {
        let mut n = 0;
        let mut seen: HashSet<u64> = self
            .layers
            .iter()
            .flat_map(|l| {
                l.placements.iter().map(|p| p.uid).chain(l.virtuals.iter().map(|v| v.uid))
            })
            .collect();
        for (l, name, base) in [(0, "main", Some(scrolled_main)), (1, "alt", scrolled_alt)] {
            let (Some(base), Some(sub)) = (base, d.get(name).filter(|s| s.is_object())) else {
                continue;
            };
            for it in list(sub, "images") {
                n += usize::from(self.restore_image(l, it, now));
            }
            for it in list(sub, "placements") {
                if let Some(mut p) = restored_placement(it, base)
                    && self.layers[l].image(p.image_id).is_some()
                    && self.take_uid(&mut p.uid, &mut seen)
                {
                    self.layers[l].placements.push(p);
                }
            }
            let over = self.layers[l].placements.len().saturating_sub(MAX_PLACEMENTS);
            self.layers[l].placements.drain(..over);
            for it in list(sub, "virtual") {
                let Some(mut v) = restored_virtual(it) else { continue };
                let fits = self.layers[l].image(v.image_id).is_some_and(|i| {
                    v.src[0] + v.src[2] <= i64::from(i.root.width)
                        && v.src[1] + v.src[3] <= i64::from(i.root.height)
                });
                if !fits || !self.take_uid(&mut v.uid, &mut seen) {
                    continue;
                }
                let vs = &mut self.layers[l].virtuals;
                match vs.iter_mut().find(|o| o.image_id == v.image_id && o.pid == v.pid) {
                    Some(o) => *o = v,
                    None => vs.push(v),
                }
            }
            let over = self.layers[l].virtuals.len().saturating_sub(MAX_PLACEMENTS);
            self.layers[l].virtuals.drain(..over);
            self.sweep(l); // 고리가 끊긴 상대 배치를 버린다
        }
        n
    }

    fn restore_image(&mut self, l: usize, d: &Value, now: f64) -> bool {
        let Some(mut img) = restored_image(d) else { return false };
        let size = img.root.nbytes();
        if self.layers.iter().any(|y| y.image(img.id).is_some())
            || self.used() + size > self.pane_limit
            || self.image_count() >= MAX_IMAGES
            || !self.budget.allows(size)
        {
            return false;
        }
        if let Some(a) = d.get("anim").filter(|_| !img.indexed) {
            // 틀리거나 예산에 안 들면 뿌리만 산다.
            let pane = self.pane_limit - self.used();
            let total = self.budget.limit().saturating_sub(self.budget.used());
            img.anim = restored_anim(a, &img, pane.min(total) as i64 - size as i64, now);
            self.has_anim |= img.anim.is_some();
        }
        if !self.take(img.held()) {
            return false;
        }
        if img.id >= FIRST_AUTO_ID {
            self.next_auto = self.next_auto.max(img.id.saturating_add(1));
        }
        self.layers[l].images.push(img);
        true
    }

    /// 되살린 배치의 uid — 파일의 값을 그대로 쓴다. 없으면(0) 새로 붙이고, 겹치면 거짓.
    fn take_uid(&mut self, uid: &mut u64, seen: &mut HashSet<u64>) -> bool {
        if *uid == 0 {
            *uid = self.next_uid;
        } else if seen.contains(uid) {
            return false;
        }
        seen.insert(*uid);
        self.next_uid = self.next_uid.max(*uid + 1);
        true
    }
}

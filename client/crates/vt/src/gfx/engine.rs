//! 패널 하나의 그림 저장소 — main/alt 두 층과 청크 조립 중인 전송 하나. 정본 `kittygfx.ImageEngine`.
//!
//! 그림의 LRU 차례는 `Vec` 의 순서다(뒤 = 최근). 그림은 패널당 [`MAX_IMAGES`] 장이라 앞에서부터
//! 찾아도 싸고, 정본의 `OrderedDict` 와 같은 순서 규칙을 눈으로 견줄 수 있다.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use super::anim::{Src, blit, rgb_to_rgba};
use super::command::{
    DELETE_MODES, MAX_U32, bpp, char_len, encoded_limit, expand_indexed, raw_fmt,
};
use super::placeholder::{PhCell, PhColor, box_size, scan_line, tile};
use super::{
    ANIM_IDLE_POLL, Anim, Bitmap, ByteBudget, Ctx, DEFAULT_GAP, GfxError, Image, Keys, MAX_CELLS,
    MAX_FRAMES, MAX_IMAGES, MAX_PANE_BYTES, MAX_PLACEMENTS, MAX_REL_DEPTH, Move, Outcome, Result,
    WirePlacement, clamp_cell, decode_image, feature_keys, parse_command, png,
};

/// 우리가 붙이는 그림 id 의 시작.
pub(crate) const FIRST_AUTO_ID: u32 = 1 << 24;

const IMAGE_TOO_LARGE: GfxError = GfxError::new("EFBIG", "image too large");
const NO_MEMORY: GfxError = GfxError::new("ENOSPC", "graphics memory exhausted");
const CODE_TOO_LONG: GfxError = GfxError::new("EFBIG", "escape code too long");
const NO_CLIENT: GfxError = GfxError::new("ENOTSUP", "no graphics capable client");
const NO_PARENT_PLACEMENT: GfxError = GfxError::new("ENOPARENT", "parent placement not found");
const PLACEMENT_TOO_LARGE: GfxError = GfxError::new("EINVAL", "placement too large");
const NO_ANIM_IMAGE: GfxError =
    GfxError::new("ENOENT", "animation command refers to non-existent image");

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Placement {
    pub image_id: u32,
    /// `p=`(0 = 이름 없는 배치 — 누적된다).
    pub pid: u32,
    /// 스크롤 카운터 기준 절대 줄(⛔ 화면 줄이 아니다).
    pub abs_row: i64,
    pub col: i64,
    pub cols: i64,
    pub rows: i64,
    pub z: i64,
    pub x_off: i64,
    pub y_off: i64,
    pub src: [i64; 4],
    /// 엔진 안에서 유일한 배치 번호.
    pub uid: u64,
    /// 상대 배치면 부모의 uid(0 = 보통 배치 — `abs_row`/`col` 이 진짜 자리).
    pub parent: u64,
    /// 상대 배치의 (H, V) 칸 오프셋.
    pub rel: (i64, i64),
}

/// 유니코드 플레이스홀더용 가상 배치(`U=1`) — 화면 자리가 없다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Virtual {
    pub image_id: u32,
    pub pid: u32,
    pub cols: i64,
    pub rows: i64,
    pub z: i64,
    pub src: [i64; 4],
    pub uid: u64,
}

/// 화면(main/alt) 하나의 그림과 배치.
#[derive(Debug, Default)]
pub struct Layer {
    /// LRU 순서(뒤 = 최근).
    pub images: Vec<Image>,
    pub placements: Vec<Placement>,
    /// 만든 차례(뒤 = 최근). (그림 id, 배치 id)가 유일하다.
    pub virtuals: Vec<Virtual>,
}

/// 부모 고리를 풀 때 보는 배치의 요점.
#[derive(Clone, Copy)]
enum Node {
    Placed { abs_row: i64, col: i64, parent: u64, rel: (i64, i64) },
    Virtual { uid: u64 },
}

type Index = HashMap<u64, Node>;

impl From<&Placement> for Node {
    fn from(p: &Placement) -> Self {
        Self::Placed { abs_row: p.abs_row, col: p.col, parent: p.parent, rel: p.rel }
    }
}

/// 상대 배치의 사슬을 뿌리까지 푼다 → (뿌리, 줄 오프셋 합, 열 오프셋 합). 고리가 끊겼거나 단 수
/// 상한을 넘으면 `None`.
fn chain(idx: &Index, p: &Placement) -> Option<(Node, i64, i64)> {
    let (mut dv, mut dh) = (0, 0);
    let mut node = Node::from(p);
    for _ in 0..=MAX_REL_DEPTH {
        match node {
            Node::Placed { parent, rel, .. } if parent != 0 => {
                dh += rel.0;
                dv += rel.1;
                node = *idx.get(&parent)?;
            }
            root => return Some((root, dv, dh)),
        }
    }
    None
}

/// 배치의 지금 자리 → (abs_row, col). 뿌리가 가상 배치거나 사슬이 끊겼으면 화면 자리가 없다.
fn anchor(idx: &Index, p: &Placement) -> Option<(i64, i64)> {
    if p.parent == 0 {
        return Some((p.abs_row, p.col));
    }
    match chain(idx, p)? {
        (Node::Placed { abs_row, col, .. }, dv, dh) => Some((abs_row + dv, col + dh)),
        _ => None,
    }
}

impl Layer {
    pub fn image(&self, id: u32) -> Option<&Image> {
        self.images.iter().find(|i| i.id == id)
    }

    fn image_mut(&mut self, id: u32) -> Option<&mut Image> {
        self.images.iter_mut().find(|i| i.id == id)
    }

    fn is_sixel(&self, id: u32) -> bool {
        self.image(id).is_some_and(|i| i.sixel)
    }

    /// LRU — 가장 최근에 쓴 것으로.
    fn touch(&mut self, id: u32) {
        if let Some(at) = self.images.iter().position(|i| i.id == id) {
            let img = self.images.remove(at);
            self.images.push(img);
        }
    }

    fn has_relative(&self) -> bool {
        self.placements.iter().any(|p| p.parent != 0)
    }

    /// uid → 배치. 상대 배치가 없으면 볼 일이 없어 빈 표를 준다.
    fn index(&self) -> Index {
        if self.has_relative() { self.full_index() } else { Index::new() }
    }

    fn full_index(&self) -> Index {
        let placed = self.placements.iter().map(|p| (p.uid, Node::from(p)));
        let virt = self.virtuals.iter().map(|v| (v.uid, Node::Virtual { uid: v.uid }));
        placed.chain(virt).collect()
    }

    /// `i`/`I` 가 가리키는 그림. 같은 번호가 여럿이면 가장 최근 것.
    fn find(&self, keys: &Keys) -> Option<&Image> {
        match keys.int('i') {
            0 => self.find_number(keys.int('I')),
            id => self.images.iter().find(|i| i64::from(i.id) == id),
        }
    }

    fn find_number(&self, number: i64) -> Option<&Image> {
        if number == 0 {
            return None;
        }
        self.images.iter().rev().find(|i| i64::from(i.number) == number)
    }

    /// 애니메이션 명령이 가리키는 그림. sixel 은 앱이 부를 id 가 없으므로 없는 것으로 본다.
    fn anim_target(&self, keys: &Keys) -> Result<&Image> {
        self.find(keys).filter(|i| !i.sixel).ok_or(NO_ANIM_IMAGE)
    }

    /// 그림 `iid` 의 가상 배치 — 배치 id 후보 중 있는 것, 0 이면 가장 최근 것.
    fn virtual_for(&self, iid: u32, pids: &[u32]) -> Option<&Virtual> {
        pids.iter().find_map(|pid| {
            self.virtuals.iter().rev().find(|v| v.image_id == iid && (*pid == 0 || v.pid == *pid))
        })
    }

    /// 플레이스홀더 칸의 색과 최상위 바이트가 가리키는 살아 있는 가상 배치.
    fn resolve(&self, fg: PhColor, ul: PhColor, msb: u32) -> Option<&Virtual> {
        let mut pids = ul.ids();
        if pids.is_empty() {
            pids.push(0);
        }
        fg.ids().into_iter().find_map(|low| {
            // 번호 표는 297 자라 최상위 «바이트» 가 255 를 넘을 수 있다 — 그런 id 는 없다.
            let iid = u32::try_from(u64::from(msb) << 24 | u64::from(low)).ok()?;
            if iid == 0 || self.image(iid).is_none() {
                return None;
            }
            self.virtual_for(iid, &pids)
        })
    }
}

#[derive(Debug)]
struct Pending {
    keys: Keys,
    text: String,
    size: usize,
    error: Option<GfxError>,
    alt: bool,
}

impl Pending {
    fn fail(&mut self, e: GfxError) {
        self.error = Some(e);
        self.text = String::new(); // 이미 모은 것도 즉시 놓는다
    }

    fn append(&mut self, part: &str) {
        if self.error.is_some() {
            return;
        }
        self.size += char_len(part);
        if self.size > encoded_limit(&self.keys) {
            self.fail(IMAGE_TOO_LARGE);
            return;
        }
        self.text.push_str(part);
    }
}

/// 패널 하나의 그래픽 상태.
#[derive(Debug)]
pub struct ImageEngine {
    /// [main, alt].
    pub(crate) layers: [Layer; 2],
    pending: Option<Pending>,
    pub(crate) budget: Arc<ByteBudget>,
    pub(crate) pane_limit: usize,
    used: usize,
    pub(crate) next_auto: u32,
    pub(crate) next_uid: u64,
    pub(crate) has_anim: bool,
}

impl Drop for ImageEngine {
    fn drop(&mut self) {
        self.budget.give_back(self.used);
    }
}

/// `drop_alt` 등이 층 하나를 통째로 비울 때 쓰는 층 번호.
const MAIN: usize = 0;
const ALT: usize = 1;

fn ceil_div(a: i64, b: i64) -> i64 {
    (a + b - 1) / b
}

impl ImageEngine {
    pub fn new(budget: Arc<ByteBudget>) -> Self {
        Self::with_pane_limit(budget, MAX_PANE_BYTES)
    }

    pub fn with_pane_limit(budget: Arc<ByteBudget>, pane_limit: usize) -> Self {
        Self {
            layers: Default::default(),
            pending: None,
            budget,
            pane_limit,
            used: 0,
            next_auto: FIRST_AUTO_ID,
            next_uid: 1,
            has_anim: false,
        }
    }

    // ── 상태 보기 ──
    pub fn layer(&self, alt: bool) -> &Layer {
        &self.layers[usize::from(alt)]
    }

    /// 이 패널이 쥔 바이트.
    pub fn used(&self) -> usize {
        self.used
    }

    /// 애니메이션을 한 번이라도 받았나 — 참이면 APC 마다 서버 시계를 깨운다([`super::AnimTimer::wake`]).
    pub fn has_anim(&self) -> bool {
        self.has_anim
    }

    /// 청크 조립 중인 전송이 있나.
    pub fn has_pending(&self) -> bool {
        self.pending.is_some()
    }

    pub fn is_empty(&self) -> bool {
        self.used == 0
            && self.pending.is_none()
            && self.layers.iter().all(|l| l.placements.is_empty() && l.virtuals.is_empty())
    }

    // ── 바이트 회계 ──
    /// 전체 예산에서 `n` 바이트를 잡아 이 패널 몫으로 적는다. 모자라면 거짓.
    pub(crate) fn take(&mut self, n: usize) -> bool {
        let ok = self.budget.try_take(n);
        if ok {
            self.used += n;
        }
        ok
    }

    fn release(&mut self, n: usize) {
        self.used -= n;
        self.budget.give_back(n);
    }

    fn new_uid(&mut self) -> u64 {
        let uid = self.next_uid;
        self.next_uid += 1;
        uid
    }

    /// 그림 하나를 배치·가상 배치와 함께 놓는다.
    fn free(&mut self, l: usize, id: u32) {
        let layer = &mut self.layers[l];
        let held = layer.images.iter().position(|i| i.id == id).map(|at| {
            layer.images.remove(at).held()
        });
        layer.placements.retain(|p| p.image_id != id);
        layer.virtuals.retain(|v| v.image_id != id);
        if let Some(n) = held {
            self.release(n);
        }
    }

    fn clear_layer(&mut self, l: usize) {
        let held = self.layers[l].images.iter().map(Image::held).sum();
        self.layers[l] = Layer::default();
        self.release(held);
    }

    /// 부모가 사라진(또는 사슬이 너무 긴) 상대 배치를 지우고, 그래서 배치가 하나도 안 남은 그 그림도
    /// 놓는다.
    pub(crate) fn sweep(&mut self, l: usize) {
        let layer = &mut self.layers[l];
        if !layer.has_relative() {
            return;
        }
        let idx = layer.full_index();
        let mut orphans = HashSet::new();
        layer.placements.retain(|p| {
            let dead = p.parent != 0 && chain(&idx, p).is_none();
            if dead {
                orphans.insert(p.image_id);
            }
            !dead
        });
        for p in &layer.placements {
            orphans.remove(&p.image_id);
        }
        for v in &layer.virtuals {
            orphans.remove(&v.image_id);
        }
        for id in orphans {
            self.free(l, id);
        }
    }

    /// 배치를 버린 뒤 — 고아가 된 상대 배치와 배치 없는 sixel 그림을 치운다.
    fn after_drop(&mut self, l: usize) {
        self.sweep(l);
        self.gc_sixel(l);
    }

    fn gc_sixel(&mut self, l: usize) {
        let layer = &self.layers[l];
        if !layer.images.iter().any(|i| i.sixel) {
            return;
        }
        let live: HashSet<u32> = layer.placements.iter().map(|p| p.image_id).collect();
        let dead: Vec<u32> =
            layer.images.iter().filter(|i| i.sixel && !live.contains(&i.id)).map(|i| i.id).collect();
        for id in dead {
            self.free(l, id);
        }
    }

    pub(crate) fn image_count(&self) -> usize {
        self.layers.iter().map(|l| l.images.len()).sum()
    }

    /// 가장 오래 안 쓴 그림 하나를 버린다. alt 쪽(곧 버려질 층)부터.
    fn evict_one(&mut self) -> bool {
        for l in [ALT, MAIN] {
            if let Some(id) = self.layers[l].images.first().map(|i| i.id) {
                self.free(l, id);
                return true;
            }
        }
        false
    }

    // ── APC ──
    /// APC `G` 본문 하나(`G` 다음부터 ST 앞까지)를 처리한다. `cut` = 토크나이저가 본문을
    /// [`super::MAX_APC_BODY`] 에서 잘랐다 — 반쪽 base64 는 쓰레기이므로 그 전송을 실패로 접는다.
    pub fn handle(&mut self, body: &str, ctx: &Ctx, cut: bool) -> Outcome {
        let mut out = Outcome::default();
        let (keys, payload) = match parse_command(body) {
            Ok(v) => v,
            Err(e) => {
                // 청크 조립 중 깨진 조각 → 전송 전체 실패.
                if let Some(p) = self.pending.take() {
                    out.reply = respond(&p.keys, Some(e), None, "");
                }
                return out;
            }
        };
        if keys.ch('a') == Some('q') && keys.has('e') {
            // 기능 질의 — 본문도 진행 중인 청크 조립도 안 건드린다.
            if keys.int('i') != 0 {
                out.reply = if ctx.display_ok {
                    respond(&keys, None, None, &feature_keys(&keys))
                } else {
                    respond(&keys, Some(NO_CLIENT), None, "")
                };
            }
            return out;
        }
        let r = if self.pending.is_some() {
            self.continue_chunk(&keys, payload, ctx, cut, &mut out)
        } else if cut {
            out.reply = respond(&keys, Some(CODE_TOO_LONG), None, "");
            return out;
        } else {
            self.dispatch(&keys, payload, ctx, &mut out).map_err(|e| (e, None))
        };
        if let Err((e, first)) = r {
            out.reply = respond(first.as_ref().unwrap_or(&keys), Some(e), None, "");
        }
        out
    }

    fn dispatch(&mut self, keys: &Keys, payload: &str, ctx: &Ctx, out: &mut Outcome) -> Result<()> {
        match keys.ch('a').unwrap_or('t') {
            action @ ('t' | 'T' | 'q' | 'f') => self.transmit(keys, payload, ctx, action, out),
            'p' => {
                let id = self.layer(ctx.alt).find(keys).map(|i| i.id);
                self.place(id.ok_or(GfxError::new("ENOENT", "image not found"))?, keys, ctx, out)
            }
            'd' => self.delete(keys, ctx),
            'a' => self.control(keys, ctx),
            'c' => self.compose(keys, ctx, out),
            _ => Err(GfxError::new("EINVAL", "unsupported action")),
        }
    }

    fn transmit(
        &mut self,
        keys: &Keys,
        payload: &str,
        ctx: &Ctx,
        action: char,
        out: &mut Outcome,
    ) -> Result<()> {
        // ⛔ 매체 가드 — 본문이 서버 쪽 경로인 매체는 열지 않는다.
        if keys.ch('t').unwrap_or('d') != 'd' {
            return Err(GfxError::new("EPERM", "transmission medium not allowed"));
        }
        if keys.int('i') != 0 && keys.int('I') != 0 {
            return Err(GfxError::new("EINVAL", "both i and I given"));
        }
        if keys.int('m') == 1 {
            let mut p =
                Pending { keys: keys.clone(), text: String::new(), size: 0, error: None, alt: ctx.alt };
            p.append(payload);
            self.pending = Some(p);
            return Ok(());
        }
        self.finish(keys, payload, ctx, action, out)
    }

    /// 청크 이어받기 — 뒤 청크의 키는 `m`(과 `q`)만 본다. 배치는 마지막 조각이 도착한 순간의 커서에
    /// 놓인다. 실패하면 첫 조각의 키로 답해야 하므로 그것을 함께 돌려준다.
    fn continue_chunk(
        &mut self,
        keys: &Keys,
        payload: &str,
        ctx: &Ctx,
        cut: bool,
        out: &mut Outcome,
    ) -> std::result::Result<(), (GfxError, Option<Keys>)> {
        let Some(mut p) = self.pending.take() else { return Ok(()) };
        if cut && p.error.is_none() {
            p.fail(CODE_TOO_LONG);
        }
        p.append(payload);
        if keys.has('q') {
            p.keys.set_int('q', keys.int('q'));
        }
        if keys.int('m') == 1 {
            self.pending = Some(p);
            return Ok(());
        }
        let action = p.keys.ch('a').unwrap_or('t');
        let r = match p.error {
            Some(e) => Err(e),
            None => self.finish(&p.keys, &p.text, ctx, action, out),
        };
        r.map_err(|e| (e, Some(p.keys)))
    }

    fn finish(
        &mut self,
        keys: &Keys,
        payload: &str,
        ctx: &Ctx,
        action: char,
        out: &mut Outcome,
    ) -> Result<()> {
        let (fmt, w, h, data) = decode_image(keys, payload, action == 'f')?;
        match action {
            'q' => {
                // 검증만 하고 저장하지 않는다. 그릴 클라가 없으면 정직하게 «미지원».
                if !ctx.display_ok {
                    return Err(NO_CLIENT);
                }
                out.reply = respond(keys, None, None, "");
            }
            'f' => self.frame(keys, fmt, (w, h), data, ctx, out)?,
            _ => {
                let id = self.store(keys, fmt, w, h, data, ctx.alt)?;
                if action == 'T' {
                    self.place(id, keys, ctx, out)?;
                } else {
                    out.reply = respond(keys, None, Some(id), "");
                }
            }
        }
        Ok(())
    }

    fn store(
        &mut self,
        keys: &Keys,
        fmt: i64,
        w: u32,
        h: u32,
        data: Vec<u8>,
        alt: bool,
    ) -> Result<u32> {
        let raw = raw_fmt(fmt);
        let indexed = raw != fmt;
        let n = if indexed {
            w as usize * h as usize * bpp(raw).unwrap_or(4)
        } else {
            data.len()
        };
        if n > self.pane_limit {
            return Err(IMAGE_TOO_LARGE);
        }
        let l = usize::from(alt);
        let id = match keys.int('i') as u32 {
            0 => self.alloc_id(),
            id => {
                self.free(l, id); // 같은 id 재전송 = 옛 그림·배치를 갈아 끼운다
                id
            }
        };
        while self.used + n > self.pane_limit || self.image_count() >= MAX_IMAGES {
            if !self.evict_one() {
                return Err(IMAGE_TOO_LARGE);
            }
        }
        // 갈아 끼우기·축출이 부모를 지웠으면 자식도.
        self.sweep(MAIN);
        self.sweep(ALT);
        if !self.take(n) {
            return Err(NO_MEMORY);
        }
        let data = if indexed { expand_indexed(&data, fmt) } else { data };
        self.layers[l].images.push(Image {
            id,
            number: keys.int('I') as u32,
            root: Bitmap::new(raw as u8, w, h, data),
            sixel: false,
            indexed,
            anim: None,
        });
        Ok(id)
    }

    fn alloc_id(&mut self) -> u32 {
        loop {
            let id = self.next_auto;
            self.next_auto = id.checked_add(1).unwrap_or(FIRST_AUTO_ID);
            if self.layers.iter().all(|l| l.image(id).is_none()) {
                return id;
            }
        }
    }

    // ── 배치 ──
    /// `P`/`Q` → 부모 배치의 uid. `uid` = 다시 놓기라 이어받을 번호(새 배치면 0) — 고리 검사에 쓴다.
    fn parent_uid(&self, l: usize, keys: &Keys, uid: u64) -> Result<u64> {
        let layer = &self.layers[l];
        let pimg = layer
            .image(keys.int('P') as u32)
            .filter(|i| !i.sixel)
            .ok_or(GfxError::new("ENOPARENT", "parent image not found"))?
            .id;
        let q = keys.int('Q') as u32;
        let hit = |iid: u32, pid: u32| iid == pimg && (q == 0 || pid == q);
        let placed = layer.placements.iter().filter(|p| hit(p.image_id, p.pid)).map(|p| p.uid);
        let virt = layer.virtuals.iter().filter(|v| hit(v.image_id, v.pid)).map(|v| v.uid);
        let parent = placed.chain(virt).min().ok_or(NO_PARENT_PLACEMENT)?; // 가장 오래된 배치
        if parent == uid {
            return Err(GfxError::new("EINVAL", "placement refers to itself as its own parent"));
        }
        let idx = layer.full_index();
        let (mut at, mut depth) = (parent, 0);
        loop {
            if uid != 0 && at == uid {
                return Err(GfxError::new("ECYCLE", "parent reference creates a cycle"));
            }
            depth += 1;
            if depth > MAX_REL_DEPTH {
                return Err(GfxError::new("ETOODEEP", "too many levels of parent references"));
            }
            match idx.get(&at) {
                None => return Err(NO_PARENT_PLACEMENT),
                Some(Node::Placed { parent: up, .. }) if *up != 0 => at = *up,
                Some(_) => return Ok(parent),
            }
        }
    }

    /// 배치 뒤의 답 — 그릴 클라가 없으면 저장은 됐어도 `ENOTSUP`(유령 그림을 막는다).
    fn placed_reply(keys: &Keys, ctx: &Ctx, id: u32) -> Option<String> {
        respond(keys, (!ctx.display_ok).then_some(NO_CLIENT), Some(id), "")
    }

    fn place(&mut self, id: u32, keys: &Keys, ctx: &Ctx, out: &mut Outcome) -> Result<()> {
        let relative = keys.int('P') != 0;
        if keys.int('U') != 0 {
            if relative {
                return Err(GfxError::new("EINVAL", "virtual placement cannot be relative"));
            }
            return self.place_virtual(id, keys, ctx, out);
        }
        let l = usize::from(ctx.alt);
        self.layers[l].touch(id); // 놓인 그림은 최근에 쓴 것
        let src = self.source_rect(l, id, keys);
        let (cw, ch) = clamp_cell(ctx.cell_px);
        let auto = |key: char, len: i64, off: char, cell: i64| match keys.int(key) {
            0 => ceil_div(len + keys.int(off), cell).max(1),
            v => v,
        };
        let cols = auto('c', src[2], 'X', cw);
        let rows = auto('r', src[3], 'Y', ch);
        if cols > MAX_CELLS || rows > MAX_CELLS {
            return Err(PLACEMENT_TOO_LARGE);
        }
        let pid = keys.int('p') as u32;
        // 다시 놓기(같은 i·p)는 같은 배치다 — uid 를 이어받아 자식(상대 배치)이 따라온다.
        let same = |p: &Placement| pid != 0 && p.image_id == id && p.pid == pid;
        let old = self.layers[l].placements.iter().find(|p| same(p)).map_or(0, |p| p.uid);
        let parent = if relative { self.parent_uid(l, keys, old)? } else { 0 };
        self.layers[l].placements.retain(|p| !same(p));
        let uid = if old != 0 { old } else { self.new_uid() };
        self.layers[l].placements.push(Placement {
            image_id: id,
            pid,
            abs_row: ctx.scrolled + ctx.y,
            col: ctx.x,
            cols,
            rows,
            z: keys.int('z'),
            x_off: keys.int('X'),
            y_off: keys.int('Y'),
            src,
            uid,
            parent,
            rel: if relative { (keys.int('H'), keys.int('V')) } else { (0, 0) },
        });
        self.cap_placements(l);
        self.sweep(l); // 축출·다시 놓기로 끊기거나 깊어진 사슬
        out.reply = Self::placed_reply(keys, ctx, id);
        if !relative && keys.int('C') != 1 {
            out.cursor = Some(Move { cols, rows });
        }
        Ok(())
    }

    /// `x,y,w,h` 키 → 쓸 그림 사각형(0 을 «끝까지» 로 풀어 둔다).
    fn source_rect(&self, l: usize, id: u32, keys: &Keys) -> [i64; 4] {
        let dim = self.layers[l].image(id).map_or((0, 0), |i| (i.root.width, i.root.height));
        let (sx, sy) = (keys.int('x'), keys.int('y'));
        let len = |k: char, full: u32, at: i64| match keys.int(k) {
            0 => (i64::from(full) - at).max(0),
            v => v,
        };
        [sx, sy, len('w', dim.0, sx), len('h', dim.1, sy)]
    }

    fn cap_placements(&mut self, l: usize) {
        if self.layers[l].placements.len() > MAX_PLACEMENTS {
            self.layers[l].placements.remove(0);
        }
    }

    /// `U=1` — 가상 배치만 만든다(화면 자리 없음 · 커서 안 옮김).
    fn place_virtual(&mut self, id: u32, keys: &Keys, ctx: &Ctx, out: &mut Outcome) -> Result<()> {
        let l = usize::from(ctx.alt);
        self.layers[l].touch(id);
        let src @ [sx, sy, sw, sh] = self.source_rect(l, id, keys);
        let dim = self.layers[l].image(id).map_or((0, 0), |i| (i.root.width, i.root.height));
        if sw <= 0 || sh <= 0 || sx + sw > i64::from(dim.0) || sy + sh > i64::from(dim.1) {
            return Err(GfxError::new("EINVAL", "bad source rectangle"));
        }
        let (cols, rows) =
            box_size(keys.int('c'), keys.int('r'), sw, sh, clamp_cell(ctx.cell_px));
        if cols > MAX_CELLS || rows > MAX_CELLS {
            return Err(PLACEMENT_TOO_LARGE);
        }
        let pid = keys.int('p') as u32;
        let vs = &mut self.layers[l].virtuals;
        let old = vs.iter().position(|v| v.image_id == id && v.pid == pid).map(|at| vs.remove(at).uid);
        let uid = old.unwrap_or_else(|| self.new_uid());
        let vs = &mut self.layers[l].virtuals;
        vs.push(Virtual { image_id: id, pid, cols, rows, z: keys.int('z'), src, uid });
        if vs.len() > MAX_PLACEMENTS {
            vs.remove(0);
        }
        self.sweep(l);
        out.reply = Self::placed_reply(keys, ctx, id);
        Ok(())
    }

    // ── 애니메이션(a=f / a=a / a=c) ──
    fn anim_mut(&mut self, l: usize, id: u32) -> Result<&mut Anim> {
        let img = self.layers[l].image_mut(id).ok_or(NO_ANIM_IMAGE)?;
        self.has_anim = true;
        Ok(img.anim.get_or_insert_default())
    }

    /// `n` 바이트를 더 잡는다 — 패널 예산은 **다른** 그림을 LRU 로 비워 만들고, 그래도 안 되거나 서버
    /// 전체 예산이 모자라면 `ENOSPC`.
    fn make_room(&mut self, n: usize, l: usize, keep: u32) -> Result<()> {
        while self.used + n > self.pane_limit {
            let victim = [ALT, MAIN].into_iter().find_map(|v| {
                let img = self.layers[v].images.iter().find(|i| !(v == l && i.id == keep))?;
                Some((v, img.id))
            });
            let (v, id) = victim.ok_or(NO_MEMORY)?;
            self.free(v, id);
            self.sweep(MAIN);
            self.sweep(ALT);
        }
        // 의도한 차이: 축출한 부모를 따라 대상 그림까지 놓였으면 여기서 멈춘다(정본은 KeyError).
        if self.layers[l].image(keep).is_none() {
            return Err(NO_ANIM_IMAGE);
        }
        if self.take(n) { Ok(()) } else { Err(NO_MEMORY) }
    }

    /// `k` 번 프레임을 `rgba` 로 갈아 끼운다. 뿌리를 고치면 뿌리가 RGBA 가 된다.
    fn set_frame(&mut self, l: usize, id: u32, k: usize, rgba: Vec<u8>) -> Result<()> {
        let img = self.layers[l].image(id).ok_or(NO_ANIM_IMAGE)?;
        let (w, h, old) = (img.root.width, img.root.height, img.root.nbytes());
        let new = Bitmap::new(32, w, h, rgba);
        if k <= 1 {
            match new.nbytes().checked_sub(old) {
                Some(0) => {}
                Some(more) => self.make_room(more, l, id)?,
                None => self.release(old - new.nbytes()),
            }
        }
        let img = self.layers[l].image_mut(id).ok_or(NO_ANIM_IMAGE)?;
        if k <= 1 {
            img.root = new;
        } else if let Some(f) = img.anim.as_mut().and_then(|a| a.frames.get_mut(k - 2)) {
            *f = new; // 프레임은 크기가 늘 같다 — 회계가 안 변한다
        }
        Ok(())
    }

    /// `a=f` — 프레임 하나를 만들거나(`r` 없음) 고친다(`r` = 있는 프레임).
    fn frame(
        &mut self,
        keys: &Keys,
        fmt: i64,
        (w, h): (u32, u32),
        data: Vec<u8>,
        ctx: &Ctx,
        out: &mut Outcome,
    ) -> Result<()> {
        let l = usize::from(ctx.alt);
        let img = self.layers[l].anim_target(keys)?;
        if img.indexed || raw_fmt(fmt) != fmt {
            let msg = "animation is not supported for indexed color images";
            return Err(GfxError::new("EINVAL", msg));
        }
        let (fw, fh) = (img.root.width, img.root.height);
        if w > fw || h > fh {
            return Err(GfxError::new("EINVAL", "frame data larger than image"));
        }
        let (data, bpp) = match fmt {
            100 => (png::decode_rgba(&data)?, 4),
            24 => (data, 3),
            _ => (data, 4),
        };
        let id = img.id;
        let count = img.frame_count();
        let r = keys.int('r') as usize;
        let edit = (1..=count).contains(&r); // 없는 번호는 새 프레임이다
        let mut canvas = if edit {
            pixels(img, r)?.into_owned()
        } else {
            if count >= MAX_FRAMES {
                return Err(GfxError::new("ENOSPC", "too many animation frames"));
            }
            match keys.int('c') as usize {
                0 => {
                    let px = (keys.int('Y') as u32).to_be_bytes();
                    px.repeat(fw as usize * fh as usize)
                }
                c if c > count => return Err(GfxError::new("EINVAL", "no such base frame")),
                c => pixels(img, c)?.into_owned(),
            }
        };
        let size = (i64::from(w), i64::from(h));
        blit(
            &mut canvas,
            (i64::from(fw), i64::from(fh)),
            &Src { data: &data, w: size.0, bpp },
            (0, 0),
            (keys.int('x'), keys.int('y')),
            size,
            keys.int('X') != 1,
        )?;
        let z = keys.int('z');
        self.anim_mut(l, id)?;
        if edit {
            self.set_frame(l, id, r, canvas)?;
            if z != 0 {
                self.anim_mut(l, id)?.gaps[r - 1] = z.max(0);
            }
        } else {
            self.make_room(canvas.len(), l, id)?;
            let anim = self.anim_mut(l, id)?;
            anim.frames.push(Bitmap::new(32, fw, fh, canvas));
            anim.gaps.push(if z != 0 { z.max(0) } else { DEFAULT_GAP });
        }
        self.layers[l].touch(id);
        out.reply = respond(keys, None, Some(id), "");
        Ok(())
    }

    /// `a=a` — 상태·반복·간격·지금 프레임. 성공엔 답하지 않고, 없는 프레임 번호는 조용히 무시한다.
    fn control(&mut self, keys: &Keys, ctx: &Ctx) -> Result<()> {
        let l = usize::from(ctx.alt);
        let img = self.layers[l].anim_target(keys)?;
        if img.indexed {
            return Ok(());
        }
        let id = img.id;
        let anim = self.anim_mut(l, id)?;
        let s = keys.int('s');
        if (1..=3).contains(&s) {
            if s != 1 && anim.state <= 1 {
                anim.shown_at = ctx.now; // 멈춤 → 재생·로딩: 지금 프레임은 지금부터 보인다
            }
            anim.state = s as u8;
            anim.loops = 0;
        }
        let count = anim.count();
        let frame_no = |k: char| Some(keys.int(k) as usize).filter(|n| (1..=count).contains(n));
        let z = keys.int('z');
        if let Some(r) = frame_no('r').filter(|_| z != 0) {
            anim.gaps[r - 1] = z.max(0);
        }
        let v = keys.int('v');
        if v != 0 {
            anim.max_loops = v - 1;
        }
        if let Some(c) = frame_no('c') {
            anim.current = c;
            anim.shown_at = ctx.now;
        }
        Ok(())
    }

    /// `a=c` — `r` 프레임의 사각형을 `c` 프레임에 섞는다.
    fn compose(&mut self, keys: &Keys, ctx: &Ctx, out: &mut Outcome) -> Result<()> {
        let l = usize::from(ctx.alt);
        let img = self.layers[l].anim_target(keys)?;
        if img.indexed {
            let msg = "composition is not supported for indexed color images";
            return Err(GfxError::new("EINVAL", msg));
        }
        let id = img.id;
        let frames = 1..=img.frame_count();
        let (r, c) = (keys.int('r') as usize, keys.int('c') as usize);
        if !frames.contains(&r) {
            return Err(GfxError::new("ENOENT", "no such source frame"));
        }
        if !frames.contains(&c) {
            return Err(GfxError::new("ENOENT", "no such destination frame"));
        }
        let (fw, fh) = (i64::from(img.root.width), i64::from(img.root.height));
        let or = |k: char, full: i64| if keys.int(k) != 0 { keys.int(k) } else { full };
        let (w, h) = (or('w', fw), or('h', fh));
        let (dx, dy, sx, sy) = (keys.int('x'), keys.int('y'), keys.int('X'), keys.int('Y'));
        if dx + w > fw || dy + h > fh {
            let msg = "the destination rectangle is out of bounds";
            return Err(GfxError::new("EINVAL", msg));
        }
        if sx + w > fw || sy + h > fh {
            return Err(GfxError::new("EINVAL", "the source rectangle is out of bounds"));
        }
        if r == c && dx < sx + w && sx < dx + w && dy < sy + h && sy < dy + h {
            let msg = "source and destination rectangles overlap in one frame";
            return Err(GfxError::new("EINVAL", msg));
        }
        let src = pixels(img, r)?;
        let mut dst = if r == c { src.to_vec() } else { pixels(img, c)?.into_owned() };
        let from = Src { data: &src, w: fw, bpp: 4 };
        blit(&mut dst, (fw, fh), &from, (sx, sy), (dx, dy), (w, h), keys.int('C') != 1)?;
        self.set_frame(l, id, c, dst)?;
        self.layers[l].touch(id);
        out.reply = respond(keys, None, Some(id), "");
        Ok(())
    }

    // ── 자동 재생 ──
    /// 그 층에서 자동 재생할 그림들의 자리 — 최근에 쓴 것부터. 배치가 없는 그림은 안 그려지므로 빠진다.
    fn playing(&self, alt: bool) -> Vec<usize> {
        if !self.has_anim {
            return Vec::new();
        }
        let layer = self.layer(alt);
        let drawn = |id: u32| {
            layer.placements.iter().any(|p| p.image_id == id)
                || layer.virtuals.iter().any(|v| v.image_id == id)
        };
        (0..layer.images.len())
            .rev()
            .filter(|&i| {
                let img = &layer.images[i];
                img.anim.as_ref().is_some_and(Anim::running) && drawn(img.id)
            })
            .collect()
    }

    /// 그 층에 자동 재생할 그림이 있나(시간은 안 본다).
    pub fn anim_live(&self, alt: bool) -> bool {
        !self.playing(alt).is_empty()
    }

    /// 자동 재생 한 걸음 → (바뀌었나, 다음 차례까지 초). `None` = 더 돌릴 것이 없다. 차례가 온 그림은
    /// 한 프레임만 넘긴다. `budget` = 서버 전체가 나눠 쓰는 남은 그림 수.
    pub fn anim_step(&mut self, alt: bool, now: f64, budget: &mut usize) -> (bool, Option<f64>) {
        let (mut changed, mut next) = (false, None::<f64>);
        let mut sooner = |w: f64| next = Some(next.map_or(w, |n| n.min(w)));
        for i in self.playing(alt) {
            if *budget == 0 {
                sooner(ANIM_IDLE_POLL);
                break;
            }
            *budget -= 1;
            let Some(a) = self.layers[usize::from(alt)].images[i].anim.as_mut() else { continue };
            if now >= a.due() {
                let Some(k) = a.advance() else { continue }; // 로딩 끝·반복 다함
                changed |= k != a.current;
                a.current = k;
                a.shown_at = now;
            }
            sooner((a.due() - now).max(0.0));
        }
        (changed, next)
    }

    // ── sixel ──
    /// 다 푼 sixel 그림(RGBA) 한 장을 저장하고 `ctx` 의 커서 자리에 놓는다 → (cols, rows). 응답은 없다.
    ///
    /// 새 배치가 완전히 덮는 옛 sixel 배치는 지운다. `clip_rows > 0`(DECSDM — 스크롤 없는 모드)이면
    /// 그 줄 수에서 자른다. 커서는 부르는 쪽이 옮긴다: 스크롤 모드면 `index` 를 `rows` 번 하고 0 열로.
    pub fn put_sixel(
        &mut self,
        w: u32,
        h: u32,
        rgba: Vec<u8>,
        ctx: &Ctx,
        clip_rows: i64,
    ) -> Result<(i64, i64)> {
        let l = usize::from(ctx.alt);
        self.gc_sixel(l); // 쓰레기를 먼저 놓아야 예산이 새 그림을 받는다
        let id = self.store(&Keys::default(), 32, w, h, rgba, ctx.alt)?;
        if let Some(img) = self.layers[l].image_mut(id) {
            img.sixel = true;
        }
        let (cw, ch) = clamp_cell(ctx.cell_px);
        let (w, h) = (i64::from(w), i64::from(h));
        let cols = ceil_div(w, cw).max(1);
        let mut rows = ceil_div(h, ch).max(1);
        let mut sh = h;
        if clip_rows > 0 && rows > clip_rows {
            rows = clip_rows;
            sh = h.min(clip_rows * ch);
        }
        if cols > MAX_CELLS || rows > MAX_CELLS {
            self.free(l, id);
            return Err(PLACEMENT_TOO_LARGE);
        }
        let (top, left) = (ctx.scrolled + ctx.y, ctx.x);
        let layer = &mut self.layers[l];
        let sixels: HashSet<u32> = layer.images.iter().filter(|i| i.sixel).map(|i| i.id).collect();
        layer.placements.retain(|p| {
            !(p.parent == 0
                && sixels.contains(&p.image_id)
                && left <= p.col
                && p.col + p.cols <= left + cols
                && top <= p.abs_row
                && p.abs_row + p.rows <= top + rows)
        });
        let uid = self.new_uid();
        self.layers[l].placements.push(Placement {
            image_id: id,
            pid: 0,
            abs_row: top,
            col: left,
            cols,
            rows,
            z: 0,
            x_off: 0,
            y_off: 0,
            src: [0, 0, w, sh],
            uid,
            parent: 0,
            rel: (0, 0),
        });
        self.cap_placements(l);
        self.after_drop(l);
        Ok((cols, rows))
    }

    // ── 삭제 ──
    fn delete(&mut self, keys: &Keys, ctx: &Ctx) -> Result<()> {
        let what = keys.ch('d').unwrap_or('a');
        let mode = what.to_ascii_lowercase();
        let free_data = what.is_ascii_uppercase();
        if !DELETE_MODES.contains(mode) {
            return Err(GfxError::new("EINVAL", "unsupported delete"));
        }
        let l = usize::from(ctx.alt);
        if mode == 'f' {
            self.delete_frame(l, keys, free_data, ctx.now);
            return Ok(());
        }
        let layer = &mut self.layers[l];
        let idx = layer.index();
        // id 로 고르는 삭제가 가리키는 그림(0 = 없음).
        let want = match mode {
            'i' => keys.int('i'),
            'n' => layer.find_number(keys.int('I')).map_or(0, |i| i64::from(i.id)),
            _ => 0,
        };
        let by_id = |iid: u32, pid: u32| {
            let (iid, pid, p) = (i64::from(iid), i64::from(pid), keys.int('p'));
            match mode {
                'r' => (keys.int('x')..=keys.int('y')).contains(&iid),
                _ => iid == want && (p == 0 || pid == p),
            }
        };
        let (kx, ky) = (keys.int_or('x', 1) - 1, keys.int_or('y', 1) - 1);
        let hits = |p: &Placement| {
            if mode == 'z' {
                return p.z == keys.int('z');
            }
            if matches!(mode, 'i' | 'n' | 'r') {
                return by_id(p.image_id, p.pid);
            }
            // 자리로 고르는 삭제 — 상대 배치는 부모 자리 + 오프셋에서 잰다.
            let Some((abs, col)) = anchor(&idx, p) else { return false };
            let row = abs - ctx.scrolled;
            let in_cols = |x: i64| col <= x && x < col + p.cols;
            let in_rows = |y: i64| row <= y && y < row + p.rows;
            match mode {
                'c' => in_cols(ctx.x) && in_rows(ctx.y),
                'p' => {
                    in_cols(kx) && in_rows(ky) && (!keys.has('z') || p.z == keys.int('z'))
                }
                'x' => in_cols(kx),
                'y' => in_rows(ky),
                _ => row + p.rows > 0 && row < ctx.lines, // a = 화면에 보이는 것
            }
        };
        let mut gone = HashSet::new();
        layer.placements.retain(|p| {
            let hit = hits(p);
            if hit {
                gone.insert(p.image_id);
            }
            !hit
        });
        if matches!(mode, 'i' | 'n' | 'r') {
            // 가상 배치는 화면 자리가 없어 id 로 고르는 삭제만 닿는다.
            layer.virtuals.retain(|v| {
                let hit = by_id(v.image_id, v.pid);
                if hit {
                    gone.insert(v.image_id);
                }
                !hit
            });
        }
        if free_data {
            // 대문자 = 배치가 하나도 안 남은 그림의 데이터까지. d=I/N 은 배치가 없어도 놓는다.
            if want != 0 {
                gone.insert(want as u32);
            }
            for p in &layer.placements {
                gone.remove(&p.image_id);
            }
            for v in &layer.virtuals {
                gone.remove(&v.image_id);
            }
            for id in gone {
                self.free(l, id);
            }
        }
        self.after_drop(l);
        Ok(())
    }

    /// `d=f`/`d=F` — `r` 번 프레임을 지운다. 답하지 않는다. `whole` = `F` — 뿌리뿐이면 그림을 지운다.
    fn delete_frame(&mut self, l: usize, keys: &Keys, whole: bool, now: f64) {
        let Ok(id) = self.layers[l].anim_target(keys).map(|i| i.id) else { return };
        let Some(img) = self.layers[l].image_mut(id) else { return };
        let Some(a) = img.anim.as_mut().filter(|a| !a.frames.is_empty()) else {
            if whole {
                self.free(l, id);
                self.after_drop(l);
            }
            return;
        };
        let k = a.count().min(keys.int('r') as usize).max(1);
        let removed = if k == 1 {
            std::mem::replace(&mut img.root, a.frames.remove(0)) // 2 번이 새 뿌리
        } else {
            a.frames.remove(k - 2)
        };
        a.gaps.remove(k - 1);
        if a.current > a.count() {
            a.current = a.count();
            a.shown_at = now;
        } else if a.current > k {
            a.current -= 1; // 같은 그림이 한 칸 당겨졌다 — 보이는 그림은 그대로
        } else if a.current == k {
            a.shown_at = now; // 그 자리에 다음 프레임이 왔다
        }
        self.release(removed.nbytes());
    }

    // ── 화면 사건(패널이 부른다) ──
    /// 배치 목록을 걸러 낸 뒤 뒤처리를 하고 버린 수를 돌려준다.
    fn retain_placements(&mut self, l: usize, keep: impl FnMut(&mut Placement) -> bool) -> usize {
        let ps = &mut self.layers[l].placements;
        let before = ps.len();
        ps.retain_mut(keep);
        let dropped = before - ps.len();
        if dropped != 0 {
            self.after_drop(l);
        }
        dropped
    }

    /// sixel 그림들의 id(배치를 고치는 동안 층을 다시 빌리지 않으려고 먼저 뽑는다).
    fn sixel_ids(&self, l: usize) -> Vec<u32> {
        self.layers[l].images.iter().filter(|i| i.sixel).map(|i| i.id).collect()
    }

    /// 스크롤백 보관 한도 밖으로 완전히 밀려난 배치를 해제한다 → 버린 수. alt 는 `history_len = 0`.
    pub fn prune(&mut self, alt: bool, scrolled: i64, history_len: i64) -> usize {
        let floor = scrolled - history_len;
        self.retain_placements(usize::from(alt), |p| p.parent != 0 || p.abs_row + p.rows > floor)
    }

    /// 역스크롤(RI·SD·IL) — 화면 줄 `[top, bottom]` 이 `n` 줄 내려간다 → 버린 수.
    pub fn scroll_down(&mut self, alt: bool, scrolled: i64, top: i64, bottom: i64, n: i64) -> usize {
        if n <= 0 { 0 } else { self.shift_region(alt, scrolled, top, bottom, n) }
    }

    /// 카운터가 안 느는 위로 밀기(DL) — `[top, bottom]` 이 `n` 줄 올라간다 → 버린 수.
    pub fn scroll_up_region(
        &mut self,
        alt: bool,
        scrolled: i64,
        top: i64,
        bottom: i64,
        n: i64,
    ) -> usize {
        if n <= 0 { 0 } else { self.shift_region(alt, scrolled, top, bottom, -n) }
    }

    fn shift_region(&mut self, alt: bool, scrolled: i64, top: i64, bottom: i64, d: i64) -> usize {
        let l = usize::from(alt);
        let sixels = self.sixel_ids(l);
        self.retain_placements(l, |p| {
            let row = p.abs_row - scrolled;
            let last = row + p.rows - 1;
            if p.parent != 0 || last < top || row > bottom {
                return true; // 범위에 안 걸친다 · 상대 배치는 부모를 따른다
            }
            let inside = top <= row;
            if inside && !(top..=bottom).contains(&(row + d)) {
                return false; // 앵커가 범위를 떠났다
            }
            if sixels.contains(&p.image_id) && !(inside && last + d.max(0) <= bottom) {
                return false; // sixel 아래 글이 갈라진다
            }
            if inside {
                p.abs_row += d;
            }
            true
        })
    }

    /// 화면 전체가 아닌 영역 `[top, bottom]` 이 위로 `n` 줄 스크롤했다(LF·SU — 카운터는 이미 `n` 늘어
    /// `scrolled` 다). 영역 밖 앵커를 되돌려 세우고, 영역 위로 나간 배치는 버린다 → 버린 수.
    pub fn region_scroll_up(
        &mut self,
        alt: bool,
        scrolled: i64,
        top: i64,
        bottom: i64,
        n: i64,
    ) -> usize {
        if n <= 0 {
            return 0;
        }
        let l = usize::from(alt);
        let before = scrolled - n;
        let sixels = self.sixel_ids(l);
        self.retain_placements(l, |p| {
            if p.parent != 0 {
                return true;
            }
            let row = p.abs_row - before;
            let last = row + p.rows - 1;
            if sixels.contains(&p.image_id) {
                let fixed = (0 <= row && last < top) || row > bottom;
                let moving = if top == 0 {
                    last <= bottom
                } else {
                    last < 0 || (top <= row - n && last <= bottom)
                };
                if fixed {
                    p.abs_row += n;
                }
                return fixed || moving; // 아니면 sixel 아래 글이 갈라진다
            }
            if (0..top).contains(&row) || row > bottom {
                p.abs_row += n; // 영역 밖 — 제자리
            } else if top > 0 && (top..top + n).contains(&row) {
                return false; // 영역 위로 나갔다
            }
            true
        })
    }

    /// 이 층에 sixel 배치가 있나 — 참인 동안만 화면의 `on_overwrite` 훅을 꽂는다.
    pub fn has_sixel(&self, alt: bool) -> bool {
        let layer = self.layer(alt);
        layer.placements.iter().any(|p| layer.is_sixel(p.image_id))
    }

    /// 글·지우기가 덮은 사각형(절대 줄 `[r0, r1)` × 열 `[c0, c1)`)에 걸친 sixel 배치를 통째로 버린다
    /// (kitty 배치는 그대로). 돌려준 값 = 이 층에 sixel 배치가 아직 남았나.
    pub fn clear_sixel_area(&mut self, alt: bool, r0: i64, r1: i64, c0: i64, c1: i64) -> bool {
        if r1 <= r0 || c1 <= c0 {
            return self.has_sixel(alt);
        }
        let l = usize::from(alt);
        let sixels = self.sixel_ids(l);
        let mut left = false;
        self.retain_placements(l, |p| {
            if p.parent == 0 && sixels.contains(&p.image_id) {
                if p.abs_row < r1 && r0 < p.abs_row + p.rows && p.col < c1 && c0 < p.col + p.cols {
                    return false;
                }
                left = true;
            }
            true
        });
        left
    }

    /// ED 2(보이는 배치를 지운다) · `history` 면 ED 3(스크롤백 위까지). 그림 데이터는 남는다.
    pub fn clear_display(&mut self, alt: bool, scrolled: i64, lines: i64, history: bool) {
        let l = usize::from(alt);
        let idx = self.layers[l].index();
        self.retain_placements(l, |p| {
            let Some((abs, _)) = anchor(&idx, p) else { return true };
            let row = abs - scrolled;
            !(row < lines && (history || row + p.rows > 0))
        });
    }

    /// alt 화면에 들어가거나 떠날 때 — alt 층 전체를 버린다.
    pub fn drop_alt(&mut self) {
        self.clear_layer(ALT);
        if self.pending.as_ref().is_some_and(|p| p.alt) {
            self.pending = None;
        }
    }

    /// RIS · 패널 닫기 — 전부 버린다.
    pub fn reset(&mut self) {
        self.clear_layer(MAIN);
        self.clear_layer(ALT);
        self.pending = None;
        self.has_anim = false;
    }

    // ── 와이어 ──
    /// 보이는 창과 위아래 한 화면 여유에 걸치는 배치. `top` = 화면 메시지의 `top`(스크롤백+화면 절대
    /// 인덱스), `history_len` = 지금 스크롤백 길이.
    pub fn wire_placements(
        &self,
        alt: bool,
        scrolled: i64,
        history_len: i64,
        top: i64,
        lines: i64,
    ) -> Vec<WirePlacement> {
        let layer = self.layer(alt);
        let base = history_len - scrolled;
        let (lo, hi) = (top - lines, top + 2 * lines);
        let idx = layer.index();
        layer
            .placements
            .iter()
            .filter_map(|p| {
                let (abs, col) = anchor(&idx, p)?;
                let row = abs + base;
                if row + p.rows <= lo || row >= hi {
                    return None;
                }
                wire_item(layer, p, row, col)
            })
            .collect()
    }

    /// `img-get` 이 찾는 그림(두 층 모두 · 애니메이션 프레임 포함).
    pub fn image_by_hash(&self, hash: &str) -> Option<Arc<Bitmap>> {
        self.layers
            .iter()
            .flat_map(|l| &l.images)
            .flat_map(|i| {
                std::iter::once(&i.root).chain(i.anim.iter().flat_map(|a| a.frames.iter()))
            })
            .find(|b| &**b.hash() == hash)
            .cloned()
    }

    pub fn has_virtual(&self, alt: bool) -> bool {
        !self.layer(alt).virtuals.is_empty()
    }

    /// 플레이스홀더 칸 → 배치 항목(한 줄짜리 띠)과, 뿌리가 가상 배치인 상대 배치. `rows` 의 절대 행은
    /// [`Self::wire_placements`] 의 `row` 와 같은 좌표계다. 가상 배치가 없으면 행을 읽지도 않는다.
    pub fn wire_placeholders(
        &self,
        alt: bool,
        rows: impl IntoIterator<Item = (i64, Vec<PhCell>)>,
        columns: i64,
        cell_px: (i64, i64),
    ) -> Vec<WirePlacement> {
        let layer = self.layer(alt);
        let mut out = Vec::new();
        if layer.virtuals.is_empty() {
            return out;
        }
        let cell = clamp_cell(cell_px);
        // 가상 배치 uid → (최소 행, 최소 열) — 상대 배치의 부모 자리.
        let mut corner: HashMap<u64, (i64, i64)> = HashMap::new();
        for (absrow, cells) in rows {
            for run in runs(layer, &scan_line(&cells, columns)) {
                let v = run.v;
                let at = tile(v.src, (v.cols, v.rows), cell, run.row, run.col, run.n);
                let (Some((skip, n, src)), Some(img)) = (at, layer.image(v.image_id)) else {
                    continue;
                };
                let x = run.x + skip;
                out.push(WirePlacement {
                    hash: img.shown().hash().clone(),
                    row: absrow,
                    col: x,
                    cols: n,
                    rows: 1,
                    z: v.z,
                    x: 0,
                    y: 0,
                    src,
                    ph_box: Some([v.cols, v.rows, run.row, run.col + skip]),
                });
                let c = corner.entry(v.uid).or_insert((absrow, x));
                *c = (c.0.min(absrow), c.1.min(x));
            }
        }
        if !corner.is_empty() && layer.has_relative() {
            let idx = layer.full_index();
            out.extend(layer.placements.iter().filter(|p| p.parent != 0).filter_map(|p| {
                let (Node::Virtual { uid }, dv, dh) = chain(&idx, p)? else { return None };
                let (row, col) = corner.get(&uid)?;
                wire_item(layer, p, row + dv, col + dh)
            }));
        }
        out
    }

    /// 글리프 숨김 판정이 기대는 상태의 지문 — 바뀌면 행 캐시를 버린다.
    pub fn placeholder_sig(&self, alt: bool) -> Vec<(u32, u32)> {
        let layer = self.layer(alt);
        let live = |v: &&Virtual| layer.image(v.image_id).is_some();
        layer.virtuals.iter().filter(live).map(|v| (v.image_id, v.pid)).collect()
    }

    /// 한 행에서 살아 있는 가상 배치로 풀리는 칸의 열(오름차순) — 화면은 그 칸을 빈칸으로 보낸다.
    pub fn placeholder_blanks(&self, alt: bool, cells: &[PhCell], columns: i64) -> Vec<i64> {
        let layer = self.layer(alt);
        if layer.virtuals.is_empty() {
            return Vec::new();
        }
        let mut cache = ResolveCache::default();
        scan_line(cells, columns)
            .iter()
            .filter(|c| cache.get(layer, c.fg, c.ul, c.msb).is_some())
            .map(|c| c.x)
            .collect()
    }
}

/// 같은 색의 칸이 줄줄이 이어지므로 해석을 기억한다.
#[derive(Default)]
struct ResolveCache<'a>(HashMap<(PhColor, PhColor, u32), Option<&'a Virtual>>);

impl<'a> ResolveCache<'a> {
    fn get(&mut self, layer: &'a Layer, fg: PhColor, ul: PhColor, msb: u32) -> Option<&'a Virtual> {
        *self.0.entry((fg, ul, msb)).or_insert_with(|| layer.resolve(fg, ul, msb))
    }
}

/// 같은 가상 배치 · 같은 줄 · 열이 1 씩 느는 이웃 칸들.
struct Run<'a> {
    v: &'a Virtual,
    x: i64,
    n: i64,
    row: i64,
    col: i64,
}

fn runs<'a>(layer: &'a Layer, cells: &[super::placeholder::Scanned]) -> Vec<Run<'a>> {
    let mut cache = ResolveCache::default();
    let mut out: Vec<Run> = Vec::new();
    for c in cells {
        let Some(v) = cache.get(layer, c.fg, c.ul, c.msb) else { continue };
        if let Some(r) = out.last_mut()
            && r.v.uid == v.uid
            && r.row == c.row
            && r.x + r.n == c.x
            && r.col + r.n == c.col
        {
            r.n += 1;
            continue;
        }
        out.push(Run { v, x: c.x, n: 1, row: c.row, col: c.col });
    }
    out
}

fn wire_item(layer: &Layer, p: &Placement, row: i64, col: i64) -> Option<WirePlacement> {
    let img = layer.image(p.image_id)?;
    WirePlacement {
        hash: img.shown().hash().clone(),
        row,
        col,
        cols: p.cols,
        rows: p.rows,
        z: p.z,
        x: p.x_off,
        y: p.y_off,
        src: p.src,
        ph_box: None,
    }
    .clip_left()
}

/// `k` 번 프레임의 RGBA. PNG 뿌리의 픽셀은 여기서 푼다.
fn pixels(img: &Image, k: usize) -> Result<Cow<'_, [u8]>> {
    let b = img.frame(k).ok_or(NO_ANIM_IMAGE)?;
    match b.fmt {
        100 => png::decode_rgba(&b.data).map(Cow::Owned),
        24 => Ok(Cow::Owned(rgb_to_rgba(&b.data))),
        _ => Ok(Cow::Borrowed(&b.data)),
    }
}

/// `i`/`I` 가 있을 때만 답한다. `q=1` 은 OK 를, `q=2` 는 전부 끈다. `id` = 우리가 붙인 id(`I=` 전송이면
/// 알려 준다), `extra` = 머리 뒤에 붙일 키(기능 질의).
fn respond(keys: &Keys, err: Option<GfxError>, id: Option<u32>, extra: &str) -> Option<String> {
    let (iid, number, q) = (keys.int('i'), keys.int('I'), keys.int('q'));
    if (iid == 0 && number == 0) || q >= 2 || (err.is_none() && q == 1) {
        return None;
    }
    let iid = if iid == 0 { i64::from(id.unwrap_or(0)) } else { iid };
    debug_assert!(iid <= MAX_U32);
    let head: Vec<String> = [("i", iid), ("I", number), ("p", keys.int('p'))]
        .iter()
        .filter(|(_, v)| *v != 0)
        .map(|(k, v)| format!("{k}={v}"))
        .collect();
    let msg = err.map_or_else(|| "OK".to_owned(), |e| e.to_string());
    Some(format!("\x1b_G{}{extra};{msg}\x1b\\", head.join(",")))
}

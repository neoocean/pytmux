//! 클라로 가는 그래픽 메시지. 정본 `serverio.py` 의 `img-*` 절.
//!
//! - `img-put  {pane, hash, fmt, w, h, size}` — 그 클라에 처음 보이는 그림의 메타만
//! - `img-place {pane, alt, placements}` — 그 패널의 배치 목록 전체(바뀐 때만 · 빈 목록 = 다 지워졌다)
//! - `img-data {hash, off, total, data}` — 클라가 `img-get` 으로 청한 바이트(64KiB 조각 · base64)
//!
//! `img` 를 광고한 클라에게만 보낸다.

use std::sync::Arc;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Value, json};

use super::Bitmap;

/// `img-data` 조각 하나의 바이트.
pub const IMG_CHUNK: usize = 64 * 1024;
/// GUI 의 `Placement.col` 은 u16 이다(넘는 자리는 안 싣는다).
const MAX_WIRE_COL: i64 = 0xFFFF;

/// `img-place` 의 항목 하나. `row` 는 «스크롤백+화면» 절대 인덱스(= 화면 메시지의 `top` 과 같은 계열).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WirePlacement {
    pub hash: Arc<str>,
    pub row: i64,
    pub col: i64,
    pub cols: i64,
    pub rows: i64,
    pub z: i64,
    pub x: i64,
    pub y: i64,
    pub src: [i64; 4],
    /// 플레이스홀더 줄 띠만: [상자 열 수, 상자 줄 수, 상자 안 줄, 상자 안 첫 열].
    pub ph_box: Option<[i64; 4]>,
}

impl WirePlacement {
    pub fn to_value(&self) -> Value {
        let mut v = json!({
            "hash": &*self.hash, "row": self.row, "col": self.col, "cols": self.cols,
            "rows": self.rows, "z": self.z, "x": self.x, "y": self.y, "src": self.src,
        });
        if let Some(b) = self.ph_box {
            v["box"] = json!(b);
        }
        v
    }

    /// 열이 GUI 가 받는 범위 밖이면 고친다 — 왼쪽 밖으로 나간 칸만큼 원본을 잘라 0 열에 세우고, 다
    /// 나갔거나 오른쪽으로 너무 멀면 `None`(안 싣는다).
    pub(crate) fn clip_left(mut self) -> Option<Self> {
        if self.col > MAX_WIRE_COL {
            return None;
        }
        if self.col >= 0 {
            return Some(self);
        }
        let k = -self.col;
        if k >= self.cols {
            return None;
        }
        let dx = self.src[2] * k / self.cols;
        self.src[0] += dx;
        self.src[2] -= dx;
        self.col = 0;
        self.cols -= k;
        self.x = 0;
        Some(self)
    }
}

pub fn img_put_msg(pane: i64, img: &Bitmap) -> Value {
    json!({
        "t": "img-put", "pane": pane, "hash": &**img.hash(), "fmt": img.fmt,
        "w": img.width, "h": img.height, "size": img.nbytes(),
    })
}

pub fn img_place_msg(pane: i64, alt: bool, placements: &[WirePlacement]) -> Value {
    let list: Vec<Value> = placements.iter().map(WirePlacement::to_value).collect();
    json!({"t": "img-place", "pane": pane, "alt": alt, "placements": list})
}

/// `img-data` 조각들의 시작 자리(빈 그림도 한 조각은 낸다).
pub fn img_data_offsets(img: &Bitmap) -> impl Iterator<Item = usize> + use<> {
    (0..img.nbytes().max(1)).step_by(IMG_CHUNK)
}

/// `off` 에서 시작하는 조각. `req_token` 은 하류 서버가 원격 보기 클라 대신 청했을 때 되돌려 준다.
pub fn img_data_msg(img: &Bitmap, off: usize, req_token: Option<i64>) -> Value {
    let end = off.saturating_add(IMG_CHUNK).min(img.nbytes());
    let part = img.data.get(off..end).unwrap_or(&[]);
    let mut v = json!({
        "t": "img-data", "hash": &**img.hash(), "off": off, "total": img.nbytes(),
        "data": STANDARD.encode(part),
    });
    if let Some(t) = req_token {
        v["_req_token"] = json!(t);
    }
    v
}

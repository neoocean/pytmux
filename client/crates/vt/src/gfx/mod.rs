//! 그래픽(kitty·sixel·플레이스홀더·PNG). 정본 `kittygfx.py`·`sixelgfx.py`·`pngdecode.py`·
//! `kittyplaceholder.py`.
//!
//! 이 모듈은 화면도 토크나이저도 모르는 **순수 저장소·해독기**다. 부르는 쪽(패널)이 커서·셀 크기·
//! 스크롤 카운터를 [`Ctx`] 로 주고, 돌려받은 응답 글과 커서 이동을 스스로 적용한다. 정본의 콜백
//! (`reply`·`display_ok`·`cell_px`·`clock`)은 전부 값으로 바꿨다: 앞의 하나는 [`Outcome::reply`],
//! 나머지 셋은 [`Ctx`] 의 칸이다.
//!
//! ⛔ 파일 시스템을 만지지 않는다. `t=f`·`t=t`·`t=s` 는 본문이 **서버 쪽 경로**라 `EPERM` 으로 거절한다.
//! ⛔ 모든 해독은 상한 안에서만 한다(아래 상수 — 값은 정본 그대로).
//!
//! 규칙의 까닭(앵커 = 스크롤 카운터 · 상대 배치 · 애니메이션 · 영속)은 정본 `kittygfx.py` 의 모듈
//! docstring 이 길게 적고 있다. 여기서는 되풀이하지 않는다.
//!
//! 정본과 일부러 다르게 한 것:
//! - 숫자 글은 ASCII 숫자만 받는다(정본의 `int()`·`\d` 는 유니코드 숫자도 받는다).
//! - 셀 픽셀 크기는 `1..=65535` 로 자른다(정본은 0 이면 0 나누기 예외).
//! - 프레임 자리를 만드느라 **대상 그림 자신이** 놓이면(부모가 축출된 상대 배치뿐이던 그림)
//!   `ENOENT` 로 답한다. 정본은 그때 예외(`KeyError`)를 내고 바이트 회계가 어긋난다.
//! - 전체 예산은 약한 참조의 합이 아니라 원자 카운터다([`ByteBudget`] — 패널마다 스레드가 다르다).

mod anim;
mod command;
mod engine;
mod image;
mod palette;
mod persist;
pub mod placeholder;
pub mod png;
pub mod sixel;
mod wire;

pub use anim::{Anim, AnimTimer};
pub use command::{Keys, Val, decode_image, feature_keys, parse_command};
pub use engine::{ImageEngine, Layer, Placement, Virtual};
pub use image::{Bitmap, ByteBudget, Image};
pub use wire::{IMG_CHUNK, WirePlacement, img_data_msg, img_data_offsets, img_place_msg, img_put_msg};

// ── 상한(정본 kittygfx.py:213-233) ──────────────────────────────────────────
/// 토크나이저가 APC 한 개 본문을 모으는 상한(넘으면 `cut`).
pub const MAX_APC_BODY: usize = 1 << 20;
/// 그림 한 변 픽셀.
pub const MAX_SIDE: i64 = 4096;
/// 그림 한 장(푼 뒤 저장 바이트 — PNG 면 PNG 바이트).
pub const MAX_IMAGE_BYTES: usize = 64 << 20;
/// 패널 하나(main+alt) — 넘치면 LRU 로 축출.
pub const MAX_PANE_BYTES: usize = 64 << 20;
/// 서버 전체(공유 예산) — 넘치면 거절.
pub const MAX_TOTAL_BYTES: usize = 256 << 20;
/// 패널당 그림 수(화면 합).
pub const MAX_IMAGES: usize = 256;
/// 화면당 배치 수 — 넘치면 가장 오래된 배치부터 버린다.
pub const MAX_PLACEMENTS: usize = 1024;
/// 배치 한 개의 c/r 상한.
pub const MAX_CELLS: i64 = 1000;
/// 청크 조립 중 모으는 base64 글의 상한 — 압축 안 한 최대 그림의 base64 길이.
pub const MAX_ENCODED: usize = MAX_IMAGE_BYTES.div_ceil(3) * 4;
/// 셀 픽셀 크기를 알린 클라가 없을 때.
pub const DEFAULT_CELL_PX: (i64, i64) = (10, 20);
/// 세션유지 재시작이 상태 파일에 싣는 그림 바이트(서버 전체).
pub const PERSIST_MAX_BYTES: usize = 16 << 20;
/// 상대 배치 사슬의 단 수.
pub const MAX_REL_DEPTH: usize = 8;
/// 그림 한 장의 애니메이션 프레임 수(뿌리 포함).
pub const MAX_FRAMES: usize = 512;
/// 새 프레임의 간격(ms).
pub const DEFAULT_GAP: i64 = 40;
/// 명령 하나가 하나씩 섞는 반투명 픽셀 수.
pub const MAX_BLEND_PIXELS: usize = 1 << 20;
/// 프레임 간격 하한(ms).
pub const MIN_ANIM_GAP: i64 = 20;
/// 시계 한 번이 넘기는 그림 수(서버 전체).
pub const MAX_LIVE_ANIMS: usize = 32;
/// 안 보이는 패널·차례를 못 받은 그림을 다시 보는 간격(초).
pub const ANIM_IDLE_POLL: f64 = 0.5;

/// 프로토콜 오류 — `code` 는 kitty 식 errno 이름, `msg` 는 **우리가 고정한** 문구다(앱이 보낸 글을
/// 되돌려 보내지 않으려고 `&'static str` 로 묶었다).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GfxError {
    pub code: &'static str,
    pub msg: &'static str,
}

impl GfxError {
    pub(crate) const fn new(code: &'static str, msg: &'static str) -> Self {
        Self { code, msg }
    }
}

impl std::fmt::Display for GfxError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}:{}", self.code, self.msg)
    }
}

impl std::error::Error for GfxError {}

pub(crate) type Result<T> = std::result::Result<T, GfxError>;

/// 명령이 도착한 순간의 화면 사정 — 패널이 채워 넘긴다.
#[derive(Clone, Copy, Debug)]
pub struct Ctx {
    pub alt: bool,
    /// 커서 열(0 기준).
    pub x: i64,
    /// 커서 화면 줄(0 기준).
    pub y: i64,
    /// 그 화면의 스크롤 카운터(단조 증가).
    pub scrolled: i64,
    pub lines: i64,
    pub columns: i64,
    /// 지금 그림을 그릴 클라(`img` 광고)가 붙어 있나 — 없으면 질의와 배치에 `ENOTSUP`.
    pub display_ok: bool,
    /// 셀 하나의 (폭, 높이) 장치 픽셀. 아무도 안 알렸으면 [`DEFAULT_CELL_PX`].
    pub cell_px: (i64, i64),
    /// 단조 시계(초) — [`AnimTimer`] 와 같은 자여야 한다.
    pub now: f64,
}

impl Default for Ctx {
    fn default() -> Self {
        Self {
            alt: false,
            x: 0,
            y: 0,
            scrolled: 0,
            lines: 24,
            columns: 80,
            display_ok: false,
            cell_px: DEFAULT_CELL_PX,
            now: 0.0,
        }
    }
}

pub(crate) fn clamp_cell(px: (i64, i64)) -> (i64, i64) {
    (px.0.clamp(1, 65535), px.1.clamp(1, 65535))
}

/// 배치 뒤 커서를 옮길 양 — 패널이 적용한다: 아래로 `rows - 1` 번 `index`, 그다음
/// `x = min(x + cols, columns - 1)`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Move {
    pub cols: i64,
    pub rows: i64,
}

/// APC 한 개를 처리한 결과.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Outcome {
    /// 앱에게 돌려줄 응답 글(`ESC _ G … ESC \`). 숫자와 고정 문구뿐이다.
    pub reply: Option<String>,
    pub cursor: Option<Move>,
}

//! 그림 저장 단위 — 픽셀 한 장([`Bitmap`]), 그림([`Image`]), 서버 전체 바이트 예산([`ByteBudget`]).

use std::fmt::Write as _;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, OnceLock};

use sha2::{Digest, Sha256};

use super::{Anim, MAX_TOTAL_BYTES};

/// 바뀌지 않는 픽셀 한 장. `Arc` 로 나눠 쥐므로 서버 스레드가 조각을 보내는 동안 패널이 그림을
/// 놓아도 안전하다.
#[derive(Debug)]
pub struct Bitmap {
    /// 24(RGB) / 32(RGBA) / 100(PNG 파일 바이트 그대로).
    pub fmt: u8,
    pub width: u32,
    pub height: u32,
    pub data: Vec<u8>,
    hash: OnceLock<Arc<str>>,
}

impl Bitmap {
    pub(crate) fn new(fmt: u8, width: u32, height: u32, data: Vec<u8>) -> Arc<Self> {
        Arc::new(Self { fmt, width, height, data, hash: OnceLock::new() })
    }

    /// 와이어 키 — sha256(`"fmt:w:h:"` + 바이트) 앞 32 hex. 처음 물을 때 한 번만 센다.
    pub fn hash(&self) -> &Arc<str> {
        self.hash.get_or_init(|| {
            let mut d = Sha256::new();
            d.update(format!("{}:{}:{}:", self.fmt, self.width, self.height).as_bytes());
            d.update(&self.data);
            let mut s = String::with_capacity(32);
            for b in d.finalize().iter().take(16) {
                let _ = write!(s, "{b:02x}");
            }
            s.into()
        })
    }

    pub fn nbytes(&self) -> usize {
        self.data.len()
    }
}

#[derive(Debug)]
pub struct Image {
    pub id: u32,
    /// `I=`(0 = 없음).
    pub number: u32,
    /// 뿌리 프레임.
    pub root: Arc<Bitmap>,
    /// sixel 로 온 그림 — 앱이 부를 id 가 없어 배치가 다 사라지면 쓰레기다.
    pub sixel: bool,
    /// RGB/RGBA 로 푼 색인 그림(`f=8/16`)은 프레임을 받지 않는다.
    pub indexed: bool,
    pub anim: Option<Anim>,
}

impl Image {
    /// 예산이 세는 바이트 — 뿌리 + 2 번째부터의 프레임.
    pub fn held(&self) -> usize {
        self.root.nbytes()
            + self.anim.as_ref().map_or(0, |a| a.frames.iter().map(|f| f.nbytes()).sum())
    }

    /// 지금 보이는 프레임(와이어가 싣는 그림).
    pub fn shown(&self) -> &Arc<Bitmap> {
        self.anim.as_ref().map_or(&self.root, |a| self.frame(a.current).unwrap_or(&self.root))
    }

    /// `k` 번 프레임(1 = 뿌리).
    pub(crate) fn frame(&self, k: usize) -> Option<&Arc<Bitmap>> {
        match k {
            0 => None,
            1 => Some(&self.root),
            _ => self.anim.as_ref()?.frames.get(k - 2),
        }
    }

    /// 프레임 수(뿌리 포함).
    pub(crate) fn frame_count(&self) -> usize {
        self.anim.as_ref().map_or(1, Anim::count)
    }
}

/// 서버 전체가 나눠 쓰는 바이트 예산. 패널마다 파서 스레드가 달라 «재고 나서 더하기» 를 원자
/// 연산 하나로 한다. 엔진이 사라지면 `Drop` 이 자기 몫을 돌려준다(정본의 약한 참조 합과 같은 결과).
#[derive(Debug)]
pub struct ByteBudget {
    limit: usize,
    used: AtomicUsize,
}

impl Default for ByteBudget {
    fn default() -> Self {
        Self::new(MAX_TOTAL_BYTES)
    }
}

impl ByteBudget {
    pub fn new(limit: usize) -> Self {
        Self { limit, used: AtomicUsize::new(0) }
    }

    pub fn limit(&self) -> usize {
        self.limit
    }

    pub fn used(&self) -> usize {
        self.used.load(Ordering::Relaxed)
    }

    pub fn allows(&self, n: usize) -> bool {
        self.used().checked_add(n).is_some_and(|v| v <= self.limit)
    }

    /// 자리가 있으면 잡고 참.
    pub(crate) fn try_take(&self, n: usize) -> bool {
        self.used
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |u| {
                u.checked_add(n).filter(|v| *v <= self.limit)
            })
            .is_ok()
    }

    pub(crate) fn give_back(&self, n: usize) {
        self.used.fetch_sub(n, Ordering::Relaxed);
    }
}

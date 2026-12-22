//! 사각형 셈. 상태가 없는 함수만 둔다.
//!
//! 정본: `model.Split.child_rects` · `serverio._content_rect` · `servertree._popup_rect` ·
//! `server._session_size`. 자식 둘은 경계 셀 한 줄을 **공유**한다(겹친다).

use serde_json::{Value, json};

/// 패널 최소 폭(칸) — 테두리 좌우 + 내용 1칸 (`protocol.MIN_W`).
pub const MIN_W: i32 = 3;
/// 패널 최소 높이(줄) (`protocol.MIN_H`).
pub const MIN_H: i32 = 3;
/// 분할 비율의 아래·위 끝(경계 끌기·방향 크기 조정).
pub const RATIO_MIN: f64 = 0.05;
pub const RATIO_MAX: f64 = 0.95;

/// 칸 단위 사각형. 아주 작은 화면에서는 폭·높이가 0 이하일 수 있다(정본과 같다) —
/// 내용 크기를 PTY 에 줄 때는 받는 쪽이 최소값으로 자른다.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Rect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

impl Rect {
    pub const fn new(x: i32, y: i32, w: i32, h: i32) -> Self {
        Self { x, y, w, h }
    }

    pub fn to_json(self) -> Value {
        json!([self.x, self.y, self.w, self.h])
    }

    /// 중심점(반 칸 단위) — 방향 이동이 쓴다.
    pub(super) fn center(self) -> (f64, f64) {
        (
            f64::from(self.x) + f64::from(self.w) / 2.0,
            f64::from(self.y) + f64::from(self.h) / 2.0,
        )
    }
}

/// 분할 방향. 와이어 이름은 `lr`(좌우)·`tb`(상하).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Orient {
    Lr,
    Tb,
}

impl Orient {
    /// 정본은 `"lr"` 이 아닌 것을 전부 상하로 나눈다.
    pub fn from_wire(s: &str) -> Self {
        if s == "lr" { Orient::Lr } else { Orient::Tb }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Orient::Lr => "lr",
            Orient::Tb => "tb",
        }
    }
}

/// 비율을 [0.05, 0.95] 로 자른다. 파이썬 `max(0.05, min(0.95, r))` 과 같은 비교 차례라
/// NaN 은 0.95 가 된다.
pub fn clamp_ratio(r: f64) -> f64 {
    let v = if r < RATIO_MAX { r } else { RATIO_MAX };
    if v > RATIO_MIN { v } else { RATIO_MIN }
}

/// 길이 `len` 을 나누는 경계 셀의 자리.
fn cut(len: i32, min: i32, ratio: f64) -> i32 {
    if len >= min * 2 {
        // 파이썬 round = 짝수 반올림. `as` 는 범위를 넘으면 끝값으로, NaN 은 0 으로 간다.
        let at = (f64::from(len - 1) * ratio).round_ties_even() as i32;
        at.min(len - min).max(min)
    } else {
        let half = len.saturating_sub(1).div_euclid(2);
        half.min(len.saturating_sub(1)).max(1)
    }
}

/// 박스를 나눈 `(a, b, 경계)`.
pub fn child_rects(orient: Orient, ratio: f64, r: Rect) -> (Rect, Rect, Rect) {
    let Rect { x, y, w, h } = r;
    match orient {
        Orient::Lr => {
            let bx = cut(w, MIN_W, ratio);
            (
                Rect::new(x, y, bx + 1, h),
                Rect::new(x + bx, y, w - bx, h),
                Rect::new(x + bx, y, 1, h),
            )
        }
        Orient::Tb => {
            let by = cut(h, MIN_H, ratio);
            (
                Rect::new(x, y, w, by + 1),
                Rect::new(x, y + by, w, h - by),
                Rect::new(x, y + by, w, 1),
            )
        }
    }
}

/// 패널 박스에서 테두리·제목줄을 뺀 내용 영역.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ContentRect {
    pub rect: Rect,
    /// 테두리 박스. 테두리를 안 그리면 None.
    pub boxed: Option<Rect>,
    /// 맨 윗줄을 제목줄로 쓰나.
    pub titled: bool,
}

pub fn content_rect(r: Rect, bordered: bool, border_status: bool) -> ContentRect {
    let Rect { x, y, w, h } = r;
    if bordered && w >= 3 && h >= 3 {
        ContentRect {
            rect: Rect::new(x + 1, y + 1, w - 2, h - 2),
            boxed: Some(r),
            titled: false,
        }
    } else if border_status && h > 1 {
        ContentRect { rect: Rect::new(x, y + 1, w, h - 1), boxed: None, titled: true }
    } else {
        ContentRect { rect: r, boxed: None, titled: false }
    }
}

/// 팝업 박스(테두리 포함) — 화면 한가운데. 크기를 안 주면(또는 0) 화면의 80%.
pub fn popup_rect(cols: i32, rows: i32, want_w: Option<i32>, want_h: Option<i32>) -> Rect {
    fn side(len: i32, min: i32, want: Option<i32>) -> i32 {
        let eighty = (i64::from(len) * 8).div_euclid(10) as i32;
        let want = want.filter(|v| *v != 0).unwrap_or(eighty.max(min));
        want.min(len).max(min)
    }
    let w = side(cols, 12, want_w);
    let h = side(rows, 5, want_h);
    let mid = |len: i32, side: i32| len.saturating_sub(side).div_euclid(2).max(0);
    Rect::new(mid(cols, w), mid(rows, h), w, h)
}

/// 팝업 PTY 의 내용 크기.
pub fn popup_content_size(r: Rect) -> (i32, i32) {
    ((r.w - 2).max(MIN_W), (r.h - 2).max(MIN_H))
}

/// 공유 격자 크기 규칙(`window_size` 옵션). 기본은 `focused`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum WindowSize {
    Smallest,
    Latest,
    Largest,
    #[default]
    Focused,
}

impl WindowSize {
    /// 순환 차례(정본 `_WINDOW_SIZE_MODES`).
    pub const MODES: [WindowSize; 4] =
        [WindowSize::Smallest, WindowSize::Latest, WindowSize::Largest, WindowSize::Focused];

    pub fn as_str(self) -> &'static str {
        match self {
            WindowSize::Smallest => "smallest",
            WindowSize::Latest => "latest",
            WindowSize::Largest => "largest",
            WindowSize::Focused => "focused",
        }
    }

    /// 옵션 파일의 값처럼 정확히 같은 글자만 받는다. 명령 인자는 부르는 쪽이 공백을 걷고
    /// 소문자로 바꿔서 준다.
    pub fn parse(s: &str) -> Option<Self> {
        Self::MODES.into_iter().find(|m| m.as_str() == s)
    }

    pub fn next(self) -> Self {
        match self {
            WindowSize::Smallest => WindowSize::Latest,
            WindowSize::Latest => WindowSize::Largest,
            WindowSize::Largest => WindowSize::Focused,
            WindowSize::Focused => WindowSize::Smallest,
        }
    }
}

/// 격자 크기를 정하는 데 드는 클라 하나의 값. 시각은 같은 단조 시계의 초이고 0 은 「아직 없음」.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ClientView {
    pub cols: i32,
    pub rows: i32,
    pub last_active: f64,
    pub focus_at: f64,
}

/// 세션 공유 격자 크기. `clients` 는 **그 세션을 보는** 클라만, 접속 순서대로 준다
/// (시각이 같으면 앞엣것이 이긴다). 없으면 80x24.
pub fn session_size(clients: &[ClientView], mode: WindowSize) -> (i32, i32) {
    let Some(first) = clients.first() else {
        return (80, 24);
    };
    let fold = |pick: fn(i32, i32) -> i32| {
        clients.iter().fold((first.cols, first.rows), |(c, r), v| (pick(c, v.cols), pick(r, v.rows)))
    };
    let (cols, rows) = match mode {
        WindowSize::Largest => fold(i32::max),
        WindowSize::Smallest => fold(i32::min),
        WindowSize::Latest | WindowSize::Focused => {
            let claim = |c: &ClientView| {
                if mode == WindowSize::Focused && c.focus_at > c.last_active {
                    c.focus_at
                } else {
                    c.last_active
                }
            };
            let mut act = first;
            for c in clients {
                if claim(c) > claim(act) {
                    act = c;
                }
            }
            // 아무도 조작하기 전이면 가장 작은 화면에 맞춘다 — 접속은 조작이 아니다.
            if claim(act) <= 0.0 { fold(i32::min) } else { (act.cols, act.rows) }
        }
    };
    (cols.max(MIN_W), rows.max(MIN_H))
}

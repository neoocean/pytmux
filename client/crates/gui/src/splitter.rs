//! 크롬 오버레이 — 서버가 **문자**(`│`·`─`·`┌`…)로 그린 경계 칸을 GUI 에서는 **실제
//! 선**으로 옮겨 그린다. 잡을 수 있는 분할 경계에는 그 위에 네이티브 스플리터 바를 얹는다.
//!
//! # 왜 선문자를 그대로 안 쓰나 (2026-07-31 사용자 지시)
//!
//! 정본은 TUI 앱이라 테두리를 선문자로 그릴 수밖에 없다. 우리 GUI 는 네이티브 앱이라
//! 그럴 이유가 없다 — 선문자는 글꼴마다 굵기·이음새가 달라 칸 사이에 틈이 보이고,
//! 폭이 애매한 글자(East Asian Ambiguous)라 폰트 폴백에 따라 자리가 흔들린다.
//! **서버와의 호환은 그대로다**: 캔버스도 좌표도 마우스 판정도 안 건드리고, 그 칸을
//! 글자로 그리지 않고 선으로 그릴 뿐이다(TUI 는 종전대로 문자다).
//!
//! # 왜 오버레이인가
//!
//! 경계는 서버가 캔버스에 합성해 보낸다(클라 위젯이 아니다). 서버를 바꾸지 않고
//! GUI 만 네이티브로 만들려면, 경계 **칸**을 바탕색으로 덮고 그 가운데에 얇은 바를
//! 그리는 것이 캔버스 렌더를 그대로 두는 가장 작은 길이다. 어느 칸이 경계인가는
//! proto 가 안다(`SessionState::dividers`) — 여기는 픽셀로 옮겨 그릴 뿐이다.
//!
//! # 셀 기하는 자리표에서 읽는다
//!
//! 칸 폭·높이는 글꼴이 정하므로 **잰 값**을 쓴다 — 마우스 셀 산수와 같은 원천
//! (`CELL_PROBE` 자리표, `PositionCache`)이다. 캔버스 그리기(자식 `paint`)가 자리표를
//! 남긴 **뒤에** 읽으므로 항상 이번 프레임의 값이다. 자리표가 없으면(첫 프레임 등)
//! 바를 안 그린다 — 마우스가 못 푸는 프레임에는 바도 없는 것이 맞다.

use warpui::color::ColorU;
use warpui::elements::{CornerRadius, Fill, Radius};
use warpui::geometry::rect::RectF;
use warpui::geometry::vector::{Vector2F, vec2f};
use warpui::{
    AfterLayoutContext, AppContext, Element, EventContext, LayoutContext, PaintContext,
    SizeConstraint,
};
use warpui_core::elements::Point;
use warpui_core::event::DispatchedEvent;

use crate::theme;

/// 경계 하나 — 캔버스 **셀** 좌표의 사각형과 상태.
pub struct Bar {
    /// 세로 바인가(`orient == "lr"` — 좌우 분할의 경계는 세로선이다).
    pub vertical: bool,
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    /// 잡고 있거나(드래그) 마우스가 올라와 있나 — FOCUS 색으로 강조.
    pub active: bool,
    /// 이 바가 **건너뛰는** 칸들 — 테두리 이음새(`┬`·`┴`·`├`·`┤`·`┼`)다(§10-21ⓟ).
    ///
    /// 서버가 주는 경계 사각형은 노드 rect **전체 높이**(좌우 분할이면 위·아래 테두리
    /// 줄까지)를 덮는다. 그 끝 칸은 이음새라 가로 테두리도 지나가는데, 바가 그 칸을
    /// 바탕색으로 덮고 세로선만 그리면 **가로 테두리가 거기서 끊기고 세로선만 남아**
    /// T 자로 튀어나온 것처럼 보인다. 제보의 스크린샷이 정확히 그 그림이었다.
    ///
    /// 그래서 이음새 칸의 주인은 **테두리**다([`Seg`]) — 바는 그 사이만 그린다.
    pub skip: std::collections::BTreeSet<(u16, u16)>,
    /// 평상시 선 색을 덮어쓰는 값 — 원격(분홍)·degraded(빨강)일 때만 있다(§10-21ⓩ).
    ///
    /// 경계도 테두리의 일부라, 테두리만 분홍인데 경계가 파랗게 남으면 그 자리가 도리어
    /// 눈에 띈다. `None` 이면 종전대로 [`theme::BORDER`] 다.
    pub tint: Option<ColorU>,
}

impl Bar {
    /// 이 바가 실제로 칠하는 **연속 구간들** — 이음새에서 끊긴다.
    ///
    /// 세로 바면 `(시작 y, 칸 수)`, 가로 바면 `(시작 x, 칸 수)`. 구간으로 자르는 이유:
    /// 칸마다 따로 칠하면 굵은 알약의 둥근 끝이 칸마다 생겨 점선처럼 보인다.
    pub fn runs(&self) -> Vec<(u16, u16)> {
        let (start, len) = if self.vertical { (self.y, self.h) } else { (self.x, self.w) };
        let mut out: Vec<(u16, u16)> = Vec::new();
        for step in 0..len {
            let pos = start + step;
            let cell = if self.vertical { (self.x, pos) } else { (pos, self.y) };
            if self.skip.contains(&cell) {
                continue;
            }
            match out.last_mut() {
                // 바로 앞 칸에서 이어지면 같은 구간이다.
                Some(run) if run.0 + run.1 == pos => run.1 += 1,
                _ => out.push((pos, 1)),
            }
        }
        out
    }
}

/// 경계 문자 칸 하나를 **실제 선**으로 옮긴 것.
///
/// # 왜 칸 단위인가
///
/// 패널 하나를 통째로 둥근 사각형 테두리로 그리면 두 가지를 잃는다: ⑴ 위 변 가운데의
/// **제목 자리**(정본은 그 칸에 글자를 넣어 선을 끊는다) ⑵ 이웃 패널과 **맞닿은 변**
/// (`├`·`┬`·`┼` 로 합쳐지는 자리 — 통짜 사각형 둘은 그 자리에 선을 두 번 그린다).
///
/// 칸 단위로 옮기면 둘 다 공짜다: 제목 글자가 든 칸은 애초에 경계 문자가 아니라 선이 안
/// 그려지고, 합쳐진 칸은 비트 그대로 세 갈래·네 갈래가 나온다.
pub struct Seg {
    pub x: u16,
    pub y: u16,
    /// 칸 **가운데에서** 뻗는 방향(위·아래·왼·오른). `canvas::box_bits` 의 비트다.
    pub bits: u8,
    /// 그 칸의 글자색 — 활성/비활성 테두리 색이 여기 실려 온다(캔버스가 이미 정한 값이라
    /// 뷰가 다시 판정하지 않는다).
    pub color: ColorU,
}

impl Seg {
    const UP: u8 = 0b1000;
    const DOWN: u8 = 0b0100;
    const LEFT: u8 = 0b0010;
    const RIGHT: u8 = 0b0001;
}

/// 블록 문자 칸 하나 — 칸의 일부를 채운 **사각형**으로 옮긴 것(§10-21ⓘ).
///
/// # 왜 글자로 안 그리나
///
/// 테두리와 **같은 이유**다: 블록 문자는 우리가 고른 고정폭 글꼴에 거의 없어 폴백으로
/// 가고, 폴백의 진폭이 칸너비의 정수배가 아니면 그림이 행마다 밀린다. 마스코트가
/// 정확히 그 증상이었다(제보 §10-21ⓘ).
///
/// 다른 점 하나: 테두리는 **크롬 칸만** 옮기는데(패널 안 `htop` 의 선까지 고쳐 그리면
/// 남의 화면을 바꾸는 것이다) 블록은 **패널 안도 옮긴다**. 블록은 선문자와 달리
/// "이 칸의 이만큼이 이 색"이라는 뜻이 전부라, 사각형으로 그린 것이 글리프보다
/// **더 정확한 그림**이다(덜 정확한 것이 아니다).
pub struct Block {
    pub x: u16,
    pub y: u16,
    pub fill: proto::canvas::BlockFill,
    /// 그 칸의 글자색 — 배경은 캔버스가 이미 칠했다.
    pub color: ColorU,
}

/// 레터박스 — **내 창이 공유 격자보다 클 때** 남는 L자 띠(pytmux-381).
///
/// # 왜 필요한가
///
/// 판 하나 = pty 하나 = 격자 하나다. 여러 클라가 같은 탭을 볼 때 격자는 정책
/// (`window-size`)이 정한 **한 크기**이고, 그보다 큰 창에는 오른쪽·아래에 남는 자리가 생긴다.
/// 정본 TUI 는 그 자리를 **무광(matte)** 으로 칠해 「의도된 여백」으로 만든다
/// (`clientio.py::_composite` 의 `lb_w`/`lb_h` — 안 칠하던 동안 「공간이 생겨 안 사라진다」는
/// 보고가 났고 그 처방이 이것이다). GUI 에는 그 개념이 아예 없어 **창 바탕이 그대로**
/// 드러났다(제보 2026-08-24 · 사용자가 고른 갈래 ⓕ = 「GUI 를 TUI 와 같게」).
///
/// ⛔ 「각자 자기 화면 크기로 그린다」는 이것으로 **안 채워진다** — 그건 판마다 pty 가
/// 따로여야 하는 일이고 이 제품(미러링)의 뜻과 다르다(그 판단은 pytmux-381 본문).
/// 여기서 없애는 것은 **어색함**이다: 남는 자리가 「깨진 그림」이 아니라 여백으로 읽힌다.
pub struct Matte {
    /// 라이브 영역의 오른쪽 경계(칸) — 이 값 이상이 띠다.
    pub live_cols: u16,
    /// 라이브 영역의 아래 경계(칸).
    pub live_rows: u16,
    /// 내 창이 담는 칸 수.
    pub cols: u16,
    pub rows: u16,
    pub color: ColorU,
}

/// 한/영 배지 — GUI 는 이것을 **글자가 아니라 그림**으로 그린다(pytmux-392)./// 한/영 배지 — GUI 는 이것을 **글자가 아니라 그림**으로 그린다(pytmux-392).
///
/// # 왜 그림인가
///
/// 정본은 격자 안에 살아서 배지를 `[한]`·`[EN]` 네 칸의 **글자**로 찍는다 — 그러면 그
/// 칸의 터미널 글자가 사라진다(격자에 쓰는 것 말고 다른 길이 없다). GUI 는 캔버스 위에
/// 떠서 그릴 수 있으니 같은 뜻을 **글자를 지우지 않고** 말할 수 있다(pytmux-185 가 허용하는
/// 갈림 ⓑ 픽셀 그림). 그리고 어느 칸에 앉을지는 «비어 있나»를 보고 고른다
/// ([`base::ime_badge::badge_spot`]) — 그 판정은 UI 를 모르는 자리에 있다.
///
/// 모양은 이 앱에 이미 있는 **토글 알약**의 어휘다: 손잡이가 **왼쪽이면 한글**,
/// **오른쪽이면 영문**. 글자를 하나도 안 쓰므로 「텍스트로 표시하지 말라」는 요청을 지키고,
/// 색은 정본이 정한 의미 이름을 그대로 쓴다(한=success · EN=primary — `cells.py::_THEME`).
pub struct ImeBadge {
    /// 왼쪽 끝 칸(캔버스 좌표).
    pub x: u16,
    pub y: u16,
    /// 차지하는 칸 수.
    pub cells: u16,
    /// 손잡이가 왼쪽인가(= 한글 모드).
    pub left: bool,
    /// 알약 바탕.
    pub track: ColorU,
    /// 손잡이.
    pub knob: ColorU,
    /// 한/영 자동 전환 피드백 낱말(`EN→한` · `한?` · `↶` … · pytmux-869) — 그림은 색과 손잡이 쪽으로만
    /// 말하고(글자를 안 쓴다), 이 칸은 시험이 «무엇을 알렸나» 를 재는 자리다.
    #[cfg_attr(not(test), allow(dead_code))]
    pub feedback: Option<&'static str>,
}

/// **네이티브 시계 한 판**(pytmux-459) — 캔버스 셀 좌표의 패널 사각형과 보일 글자.
///
/// # 왜 글자가 아니라 그림인가
///
/// 정본은 격자 안에 살아 「큰 시계」를 **블록 글자**로밖에 못 만든다(70×12 큰 폰트 ·
/// 40×6 반칸 · 14×3 폴백 — `pytmuxlib/overlays/clock/cells.py`). GUI 는 캔버스 위에 그릴 수 있고,
/// 그것이 [[pytmux-185]] 의 허용 갈림 ⓑ(픽셀 단위 그림)다.
///
/// ⛔ **뜻·상태·입구는 서버 것 그대로다.** 시각을 정하는 것은 서버이고(`clock_time` 이
/// 격자 런과 **같은 함수**다) 켜고 끄는 것도, 뒤를 흐리게 하는 것(`dim`)도 서버다 —
/// 여기가 아는 것은 「이 사각형 안에 이 글자를 크게」뿐이다. 클라가 제 시계를 읽으면
/// 원격 세션에서 두 시각이 갈리고, 그때 어느 쪽이 맞는지 알 길이 없다.
pub struct ClockFace {
    /// 시계가 덮는 **내용 영역**(테두리 안) — 캔버스 셀 좌표.
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    /// 서버가 정한 글자(`HH:MM:SS`).
    pub text: String,
    /// 획 색 — 의미 이름(`success`)을 뷰가 테마에서 푼 값이다.
    pub color: ColorU,
}

/// 일곱 획 — `a` 부터 `g` 까지(위·오른위·오른아래·아래·왼아래·왼위·가운데).
///
/// 숫자마다 어느 획이 켜지나. 표로 두는 이유는 이것이 **자료**라서다 — 글리프를 그리는
/// 코드에 `if d == 0` 를 열 번 적으면 한 숫자만 틀려도 눈으로 찾아야 한다.
const SEVEN_SEG: [[bool; 7]; 10] = [
    [true, true, true, true, true, true, false],     // 0
    [false, true, true, false, false, false, false], // 1
    [true, true, false, true, true, false, true],    // 2
    [true, true, true, true, false, false, true],    // 3
    [false, true, true, false, false, true, true],   // 4
    [true, false, true, true, false, true, true],    // 5
    [true, false, true, true, true, true, true],     // 6
    [true, true, true, false, false, false, false],  // 7
    [true, true, true, true, true, true, true],      // 8
    [true, true, true, true, false, true, true],     // 9
];

/// **패널 번호 배지 하나**(`display-panes`/`prefix q` · pytmux-461) — 캔버스 셀 좌표.
///
/// 정본은 격자 안에 살아 번호를 **한 칸 글자**로 찍는다. GUI 는 캔버스 위에 그릴 수
/// 있으니 시계와 **같은 벡터 숫자**로 크게 그린다 — 허용 갈림 ⓑ 다. 뜻(무엇을 누르면
/// 어디로 가나)과 켜고 끄기는 그대로다.
pub struct PaneNumber {
    /// 그 패널의 내용 영역(캔버스 셀 좌표).
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
    /// 몇 번인가.
    pub n: u32,
    /// 배지 바탕(활성/비활성이 갈린다 — 정본의 초록/노랑과 같은 뜻).
    pub bg: ColorU,
    /// 숫자 색.
    pub fg: ColorU,
}

/// 블록 선택 모드에서 **고른 블록**의 칸 범위(pytmux-18) — 캔버스 셀 좌표.
///
/// 뷰가 이미 뷰포트에 맞춰 잘라서 준다([`SessionView::block_mark`](crate::session_view)) —
/// 여기서 자르면 자르는 규칙이 두 벌이 된다.
pub struct BlockPick {
    pub x: u16,
    pub y: u16,
    pub w: u16,
    pub h: u16,
}

/// 블록이 시작하는 행의 패널 내용 폭.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BlockBand {
    pub x: u16,
    pub y: u16,
    pub w: u16,
}

/// 활성 패널의 **커서 칸**(§10-21ⓒ) — 캔버스 셀 좌표.
///
/// 서버는 `screen` 프레임마다 커서 위치를 통째로 준다(`SessionState::pane_cursor`).
/// 그런데 **뷰가 그것을 한 번도 안 읽고 있었다** — 전 저장소에서 그 값을 읽는 곳이
/// 정의와 proto 자기 테스트뿐이었다(GUI 0건). 그래서 "터미널에 커서가 안 보인다"가 됐다.
pub struct Cursor {
    pub x: u16,
    pub y: u16,
    /// 무엇으로 그릴까(설정 `cursor-style`). 기본은 종전 그대로 외곽선 네모다.
    ///
    /// ⛔ [`CursorStyle::Block`] 은 **여기서 안 그린다** — 그 모양은 칸을 반전하는
    /// 것이라 오버레이가 아니라 캔버스 런이 낸다(`SessionView::render_row`). 여기까지
    /// 오면 그릴 것이 없으므로 `paint_cursor` 가 조용히 돌아간다.
    pub style: CursorStyle,
    /// 무슨 색으로(설정 `cursor-color`). `None` 이면 테마의 포커스색이다.
    pub color: Option<ColorU>,
    /// 선의 **두께**(픽셀 · 설정 `cursor-thickness` · `pytmux/pytmux-375` ⓑ).
    ///
    /// ⛔ 여기에 기본값을 적지 마라 — 정본은 [`base::config::Config::cursor_thickness`]
    /// 한 곳이고, 이 구조체는 그 값을 **나르기만** 한다. 두 곳에 적으면 설정을 안 만진
    /// 사람의 화면과 만진 사람의 화면이 다른 규칙으로 그려진다.
    pub thickness: f32,
}

/// 커서 모양(설정 `cursor-style` — `base::config::CURSOR_STYLES` 와 같은 어휘).
///
/// # 왜 뷰가 문자열을 안 넘기나
///
/// 설정 파일의 낱말은 **사용자가 치는 것**이고 그리는 규칙은 우리 것이다. 문자열을
/// 여기까지 들고 오면 오타 하나가 "아무것도 안 그림"이 되고, 그 실패는 조용하다.
/// 뷰에서 한 번 갈라 놓으면 모르는 값은 그 자리에서 기본값으로 접힌다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum CursorStyle {
    /// 외곽선 네모(종전 동작 · 기본값). 글자를 하나도 안 가린다.
    #[default]
    Hollow,
    /// 채운 네모 — **캔버스가 그 칸을 반전해 그린다**(여기서는 안 그린다).
    Block,
    /// 칸 아래 밑줄.
    Underline,
    /// 칸 왼쪽 세로선.
    Bar,
}

/// 커서 한 칸을 **무엇으로** 칠하나 — 모양 하나가 뜻하는 그림.
///
/// # 왜 갈라 뒀나 (`pytmux/pytmux-375` ⓐ)
///
/// 커서를 그리는 자리가 둘이 됐다: 캔버스 위의 진짜 커서([`SplitterOverlay::paint_cursor`])
/// 와 커서 판의 **견본 한 칸**(`gui::session_view::render_cursor`). 「어느 변을 긋나」를
/// 두 곳에 적으면 판이 보여 주는 그림과 실제 커서가 갈리고, 그 판의 존재 이유가
/// 「바꾸는 즉시 **맞게** 보이는 것」이라 그 갈라짐은 이 기능을 통째로 무의미하게 만든다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CursorInk {
    /// 참인 변만 두께만큼 긋는다.
    Edges {
        top: bool,
        left: bool,
        bottom: bool,
        right: bool,
    },
    /// 칸을 통째로 채운다 — 캔버스에서는 그 칸을 **반전**하는 것으로 난다
    /// (그래서 오버레이는 이 갈래에서 아무것도 안 그린다).
    Fill,
}

/// 모양 → 잉크. **여기가 그 표의 유일한 자리다.**
#[must_use]
pub const fn cursor_ink(style: CursorStyle) -> CursorInk {
    match style {
        CursorStyle::Hollow => CursorInk::Edges {
            top: true,
            left: true,
            bottom: true,
            right: true,
        },
        CursorStyle::Underline => CursorInk::Edges {
            top: false,
            left: false,
            bottom: true,
            right: false,
        },
        CursorStyle::Bar => CursorInk::Edges {
            top: false,
            left: true,
            bottom: false,
            right: false,
        },
        CursorStyle::Block => CursorInk::Fill,
    }
}

/// 패널 오른쪽 **외곽선 위**에 얹는 표시용 스크롤바(§10-21ⓨ2).
///
/// 칸을 안 먹는다 — 테두리를 실제 선으로 그리는 덕에 그 선 위에 겹쳐 그릴 수 있고,
/// 캔버스 격자를 안 건드리니 서버에 보고하는 행·열도 안 바뀐다.
///
/// ⛔ 종전에 있던 **조작용** 터치 스크롤바(한 열을 먹고 탭을 받던 것)와 **다른 물건**
/// 이었고, 그쪽만 걷었다(pytmux-377). 이것은 남는다 — 제보가 요청한 것은 표시다.
pub struct ScrollHint {
    /// 패널 **테두리**의 오른쪽 열과 안쪽 위/아래(셀 좌표).
    pub x: u16,
    pub y: u16,
    pub h: u16,
    /// 트랙을 1.0 으로 본 (썸 시작, 썸 길이) — 값은 core 가 정한다.
    pub start: f64,
    pub len: f64,
}

/// 마우스가 올라온 **범위**의 밑줄(§10-21ⓥ2·ⓧ2) — 캔버스 셀 좌표 `[x0, x1)`.
///
/// 왜 밑줄인가: 배경을 칠하면 그 자리의 글자가 선택(드래그 복사)처럼 보이고, 색을 바꾸면
/// 그 앱이 칠한 색을 우리가 덮는다. 밑줄은 **글자를 안 건드리고** 링크 관습과도 맞는다.
pub struct SpanMark {
    pub y: u16,
    pub x0: u16,
    pub x1: u16,
}

/// **그 앱이 그은** 선(SGR 4 밑줄 · SGR 9 취소선) — 캔버스 셀 좌표 `[x0, x1)` 와 그
/// 글자의 색(pytmux-123 · pytmux-133).
///
/// [`SpanMark`] 와 자리는 같지만 뜻이 다르다. 저건 *"여기는 누를 수 있다"* 는 **우리**
/// 표시라 FOCUS 색이고, 이건 패널 안 프로그램이 칠한 **글자의 속성**이라 그 글자와 같은
/// 색이라야 한다 — 우리 색으로 그으면 `man`·`git diff` 가 밑줄로 하던 말이 다른 말이 된다.
///
/// # 왜 글리프가 아니라 오버레이인가
///
/// 밑줄도 취소선도 글자 모양이 아니라 **칸을 가로지르는 선**이다. 캔버스는 조각(run)마다
/// `Text` 를 얹는데 거기엔 그 속성이 없고, 넣더라도 조각 경계에서 선이 끊긴다(고정폭
/// 산수와 글꼴 자연폭이 한 톨씩 다르다). 오버레이는 이미 셀 격자를 알고 있어
/// (`CELL_PROBE`) 칸 단위로 이어 그릴 수 있다 — 스크롤바·커서·범위 밑줄이 같은 이유로
/// 여기 있다.
///
/// # 굵게·기울임이 여기 없는 이유
///
/// 그 둘은 선이 아니라 **글꼴 변형**이라 자리가 다르다 — `render_row` 가 `Text` 에
/// `Properties` 로 넘긴다([`SessionView::font_properties`](crate::session_view)).
#[derive(Debug)]
pub struct TextRule {
    pub y: u16,
    pub x0: u16,
    pub x1: u16,
    pub color: ColorU,
    /// 밑줄 모양(SGR 4:N · pytmux-784). 취소선은 늘 단일.
    pub kind: proto::style::UnderlineKind,
    /// 칸 아래냐 칸 가운데냐 — 그리는 산수는 하나고 높이만 갈린다.
    pub at: RuleAt,
}

/// 글자에 긋는 선의 **자리**.
///
/// 값이 둘뿐이라 `bool` 로도 되지만, 호출부에서 `true` 가 어느 쪽인지 읽히지 않는다 —
/// 실제로 이 자리는 그리기 산수가 한 함수에 모여 있어 인자 하나가 뜻을 다 진다.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum RuleAt {
    /// 밑줄(SGR 4) — 글자 바닥 바로 아래.
    Under,
    /// 취소선(SGR 9) — 글자를 가로지른다.
    Through,
}

/// 밑줄 두께.
const MARK_PX: f32 = 1.5;

/// 취소선이 칸의 위에서 몇 할 지점을 지나는가.
///
/// **칸의 가운데(0.5)가 아니다.** 칸의 세로는 오름(ascent)이 내림(descent)보다 훨씬
/// 넓어서(대략 8:2) 기준선이 0.8 쯤에 오고, 소문자 몸통은 그 위 x-높이만큼 — 즉 대략
/// 0.37~0.8 구간에 있다. 그 한가운데가 여기다. 0.5 로 그으면 소문자 **위쪽**을 스쳐
/// 지나가 취소선이 아니라 윗줄처럼 보인다.
const STRIKE_AT: f32 = 0.58;

/// 표시용 스크롤바의 두께. 테두리(1.5px)보다 굵어야 **선 위에 얹힌 것**으로 읽힌다.
const HINT_PX: f32 = 3.;

/// 고른 블록 테두리의 두께(pytmux-18). 커서(기본 2px)보다 얇다 — 커서는 **한 칸**이라
/// 굵어야 보이고, 이건 여러 줄짜리 상자라 같은 굵기면 화면을 지배한다.
///
/// ⚠ 커서 쪽은 이제 상수가 아니라 설정이다(`cursor-thickness` · `pytmux/pytmux-375`) —
/// 이 값과의 대소는 **기본값에 대해서만** 참이고, 굵게 준 커서는 이것보다 굵다.
const PICK_PX: f32 = 1.;

/// 고른 블록의 **왼쪽 띠** 두께. 테두리보다 굵어야 "여기서부터 여기까지가 한 덩어리"로
/// 읽힌다(warp 의 블록 강조도 왼쪽 띠가 주다).
const PICK_BAR_PX: f32 = 3.;

/// 얇은 바의 픽셀 두께. 칸 폭보다 얇아야 "선"으로 읽힌다.
const BAR_PX: f32 = 4.;

/// 패널 테두리 선의 두께. 스플리터 바보다 얇다 — 저건 **잡는 것**이고 이건 **경계**라,
/// 같은 굵기면 어느 것이 잡히는지 손이 헷갈린다.
const FRAME_PX: f32 = 1.5;

/// 경계 칸 하나가 그리는 선분들 — **순수 산수**라 시험이 직접 부른다.
///
/// `drop` 은 이 칸의 선을 아래로 미는 픽셀이다(0 이면 종전 그대로). 아랫변에만 걸리며,
/// 그 값이 왜 필요한지는 [`SplitterOverlay::slack`] 이 쥔다(`pytmux-162`).
///
/// ⛔ **세로 성분의 길이가 `drop` 을 함께 타야 한다.** 가로선만 내리면 아랫변이 옆
/// 세로변에서 떨어져 **테두리가 끊긴 상자**가 된다 — 고치려던 것보다 나쁜 그림이다.
fn seg_rects(bits: u8, x0: f32, y0: f32, cw: f32, ch: f32, drop: f32) -> Vec<RectF> {
    let half = FRAME_PX / 2.;
    // 가로선의 자리 = 이 칸의 세로 가운데 + 내린 만큼.
    let (cx, cy) = (x0 + cw / 2., y0 + ch / 2. + drop);
    let mut out = Vec::new();
    if bits & Seg::LEFT != 0 {
        out.push(RectF::new(vec2f(x0, cy - half), vec2f(cx - x0 + half, FRAME_PX)));
    }
    if bits & Seg::RIGHT != 0 {
        out.push(RectF::new(
            vec2f(cx - half, cy - half),
            vec2f(x0 + cw - cx + half, FRAME_PX),
        ));
    }
    // 위로 뻗는 성분은 **칸 꼭대기에서** 가로선까지다 — 가로선이 내려간 만큼 길어진다.
    if bits & Seg::UP != 0 {
        out.push(RectF::new(vec2f(cx - half, y0), vec2f(FRAME_PX, cy - y0 + half)));
    }
    // 아래로 뻗는 성분은 가로선에서 **칸 바닥 + 내린 만큼**까지다.
    if bits & Seg::DOWN != 0 {
        out.push(RectF::new(
            vec2f(cx - half, cy - half),
            vec2f(FRAME_PX, y0 + ch + drop - cy + half),
        ));
    }
    out
}

pub struct SplitterOverlay {
    child: Box<dyn Element>,
    bars: Vec<Bar>,
    /// 패널 테두리(경계 문자 칸)를 옮긴 선분들. 비어 있으면 아무것도 안 그린다.
    segs: Vec<Seg>,
    /// 블록 문자 칸들을 옮긴 사각형들(§10-21ⓘ).
    blocks: Vec<Block>,
    /// 활성 패널의 커서 칸(없으면 안 그린다 — 커서를 감춘 패널·화면이 뜬 동안).
    cursor: Option<Cursor>,
    /// 블록 선택 모드에서 고른 블록(없으면 안 그린다 — 모드 밖이거나 화면 밖이다).
    pick: Option<BlockPick>,
    /// 화면에 보이는 블록 시작 행의 띠.
    block_bands: Vec<BlockBand>,
    /// 스크롤한 패널의 표시용 막대(없으면 안 그린다).
    hints: Vec<ScrollHint>,
    /// 마우스가 올라온 범위의 밑줄(없으면 안 그린다).
    marks: Vec<SpanMark>,
    /// 그 앱이 그은 선(SGR 4 밑줄·SGR 9 취소선). 셸 출력에 없으면 비어 있다.
    rules: Vec<TextRule>,
    /// 셀 자리표 id(`SessionView::CELL_PROBE`) — 셀 기하의 원천.
    probe_id: &'static str,
    /// 캔버스 격자의 행 수. **아랫변이 어느 줄인가**를 아는 데만 쓴다(0 이면 안 내린다).
    rows: u16,
    /// 이 프레임에서 격자가 **못 채운 아래 빈 높이**(px) — `layout` 이 잰다.
    ///
    /// # 왜 생기나 (`pytmux-162`)
    ///
    /// 격자는 정수 행만 그리는데(`grid_for` 는 **모자라게** 잡는다) 아래 구역은 예산을
    /// **고정**으로 받는다(`footer_lines` — 안 그러면 알림 한 줄이 뜰 때마다 캔버스가
    /// 한 줄씩 줄었다 늘었다 한다). 그래서 ⑴ 절사 나머지(< 한 칸)와 ⑵ 예산은 잡았지만
    /// 이 프레임에 안 그린 줄(대개 알림 한 줄)이 캔버스 **밑에** 남는다.
    ///
    /// 종전에는 그 자리를 빈 위젯이 먹었고(상태줄이 창 바닥에 붙는 것은 그때도 옳았다),
    /// 그 결과 **테두리 상자만 그 위에서 끝나** 아랫변과 상태줄 사이가 벌어져 보였다.
    /// 지금은 이 값을 캔버스가 받아 **아랫변을 여기까지 내려 긋는다** — 상자가 남는
    /// 자리를 채우고, 위아래 여백이 다시 반 칸씩으로 같아진다.
    slack: f32,
    /// 잰 `slack` 을 **밖에 알리는** 자리(pytmux-774) — 패널을 채우는 달력이 바닥 테두리까지
    /// 내려가려면 이 값이 필요하다(그 선은 `slack` 만큼 끌어내려 그려진다).
    slack_out: Option<std::rc::Rc<std::cell::Cell<f32>>>,
    /// 한/영 배지(없으면 안 그린다 — 상태 미상·비 Windows).
    ime: Option<ImeBadge>,
    /// 네이티브로 그리는 시계들(pytmux-459). 비면 아무것도 안 그린다.
    clocks: Vec<ClockFace>,
    /// 패널 번호 배지들(pytmux-461). 비면 아무것도 안 그린다.
    numbers: Vec<PaneNumber>,
    /// 레터박스 띠(없으면 안 그린다 — 내 창이 공유 격자와 같거나 작다).
    matte: Option<Matte>,
    /// 패널 안 앱이 kitty 그래픽으로 놓은 그림들(pytmux-793 S2). 비면 아무것도 안 그린다.
    images: Vec<crate::images::ImageDraw>,
    /// 이번 레이아웃에서 **받은** 크기. ⛔ 자식 것을 그대로 돌려주면 안 된다 — 부모
    /// `Flex` 는 이 값으로 다음 형제의 자리를 잡아, 빈 높이만큼 상태줄이 겹쳐 앉는다.
    size: Option<Vector2F>,
    origin: Option<Point>,
}

impl SplitterOverlay {
    pub fn new(
        child: Box<dyn Element>,
        bars: Vec<Bar>,
        segs: Vec<Seg>,
        blocks: Vec<Block>,
        cursor: Option<Cursor>,
        pick: Option<BlockPick>,
        hints: Vec<ScrollHint>,
        marks: Vec<SpanMark>,
        rules: Vec<TextRule>,
        probe_id: &'static str,
        rows: u16,
    ) -> Self {
        Self {
            child,
            bars,
            segs,
            blocks,
            cursor,
            pick,
            block_bands: Vec::new(),
            hints,
            marks,
            rules,
            probe_id,
            rows,
            ime: None,
            clocks: Vec::new(),
            numbers: Vec::new(),
            matte: None,
            images: Vec::new(),
            slack: 0.,
            slack_out: None,
            size: None,
            origin: None,
        }
    }

    /// 이 칸의 선을 아래로 미는 픽셀. **맨 아랫줄에만** 걸린다.
    ///
    /// ⛔ 「가장 아래에 있는 선분」으로 고르지 않는다 — 마지막 행이 테두리가 아닌 프레임
    /// (배치를 아직 못 받았거나 패널이 바닥까지 안 닿는 프레임)에서 **패널 안의 선**을
    /// 끌어내리게 된다. 기준은 격자의 행 수 하나다.
    fn seg_drop(&self, y: u16) -> f32 {
        if self.rows > 0 && y + 1 == self.rows {
            self.slack
        } else {
            0.
        }
    }

    /// 레이아웃 때 잰 `slack` 을 이 칸에 적는다(pytmux-774).
    pub fn with_slack_out(mut self, out: std::rc::Rc<std::cell::Cell<f32>>) -> Self {
        self.slack_out = Some(out);
        self
    }

    pub fn with_block_bands(mut self, block_bands: Vec<BlockBand>) -> Self {
        self.block_bands = block_bands;
        self
    }

    /// 레터박스 띠를 얹는다(pytmux-381). 없으면 종전 그대로 아무것도 안 그린다.
    pub fn with_matte(mut self, matte: Option<Matte>) -> Self {
        self.matte = matte;
        self
    }

    /// 남는 L자를 무광으로 칠한다 — **하단 띠는 전폭, 그 위는 우측 띠만**.
    ///
    /// 모양의 근거는 정본 한 줄이다: `x_from = 0 if yy >= lb_h else lb_w`
    /// (`clientio.py::_composite`). 두 사각형으로 그리는 것은 같은 뜻이고, 칸마다 칠하는
    /// 대신 면 둘이면 되기 때문이다(격자 위 그림이 아니라 픽셀 위 그림이라 가능하다).
    ///
    /// ⛔ **라이브 영역은 안 건드린다.** 그 안의 패널·테두리·글자는 그대로 두고 밖만 칠한다 —
    /// 정본이 같은 자리에서 그렇게 한다(안 그러면 이 띠가 화면을 먹는다).
    fn paint_matte(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        let Some(m) = self.matte.as_ref() else { return };
        let live_w = m.live_cols as f32 * cw;
        let live_h = m.live_rows as f32 * ch;
        // ⛔ **칸 수로만 셈하면 바닥에 조각이 남는다**(pytmux-381 · 실측 9px). 알린 칸 수는
        //    정수라 `rows * ch` 가 캔버스의 실제 높이보다 조금 짧다 — 그 틈으로 아래쪽
        //    테두리 한 조각이 살아남았다(실측: 무광이 y754 에서 끝나는데 선이 756~764).
        //    그래서 **내가 실제로 받은 크기**가 있으면 그것까지 덮는다(칸 수는 하한).
        let (box_w, box_h) = self
            .size
            .map_or((0., 0.), |s| (s.x(), s.y()));
        let full_w = (m.cols as f32 * cw).max(box_w);
        let full_h = (m.rows as f32 * ch).max(box_h);
        let mut band = |x0: f32, y0: f32, w: f32, h: f32| {
            if w <= 0.5 || h <= 0.5 {
                return;
            }
            ctx.scene
                .draw_rect_without_hit_recording(RectF::new(
                    vec2f(origin.x() + x0, origin.y() + y0),
                    vec2f(w, h),
                ))
                .with_background(Fill::Solid(m.color));
        };
        // 우측 띠 — 라이브 영역의 오른쪽, **라이브 높이까지만**.
        band(live_w, 0., full_w - live_w, live_h);
        // 하단 띠 — 라이브 영역 아래, **전폭**.
        band(0., live_h, full_w, full_h - live_h);
    }

    /// 한/영 배지를 얹는다(pytmux-392). 없으면 종전 그대로 아무것도 안 그린다.
    ///
    /// 생성자 인자를 늘리지 않고 빌더로 두는 이유: 이 오버레이의 인자는 이미 열하나이고,
    /// 그 목록에 열두째를 더하면 **부르는 자리마다 위치를 세어야** 한다.
    pub fn with_ime(mut self, ime: Option<ImeBadge>) -> Self {
        self.ime = ime;
        self
    }

    /// 네이티브 시계를 얹는다(pytmux-459). 없으면 아무것도 안 그린다 — 그때 화면에
    /// 뜨는 것은 서버가 준 격자 글자 시계이고, 그것이 정본의 그림이다.
    pub fn with_clocks(mut self, clocks: Vec<ClockFace>) -> Self {
        self.clocks = clocks;
        self
    }

    /// 시계 한 판 — 일곱 획 숫자와 두 점.
    ///
    /// # 자리 셈
    ///
    /// 글자 크기는 **패널에 비례한다**(정본이 세 단으로 갈라 고르는 것과 같은 뜻이되,
    /// 여기서는 칸이 아니라 픽셀이라 단이 없다). 폭·높이 둘 다에서 들어가는 크기를
    /// 고르고 가운데 정렬한다 — 한쪽만 보면 좁고 높은 패널에서 옆으로 삐져나온다.
    fn paint_clock(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for (rect, color, radius) in self.clock_rects(origin, cw, ch) {
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(color))
                .with_corner_radius(CornerRadius::with_all(Radius::Pixels(radius)));
        }
    }

    /// kitty 그림을 얹는다(pytmux-793 S2). 비면 종전 그대로다.
    pub fn with_images(mut self, images: Vec<crate::images::ImageDraw>) -> Self {
        self.images = images;
        self
    }

    /// `z < 0` 그림을 캔버스 **아래**에 깔고, 캔버스가 그 위에 앉을 새 층을 세운다. 세웠으면
    /// `true` — 부르는 쪽(`paint`)이 끝에 그 층을 닫는다.
    ///
    /// 칸 크기는 **지난 프레임의 자리표**다 — 이번 자리표는 캔버스가 그려져야 생기는데, 그 전에
    /// 깔아야 하므로. 첫 프레임(자리표 없음)은 깔지 않는다(다음 프레임에 깔린다).
    pub(crate) fn paint_underlay(&self, origin: Vector2F, ctx: &mut PaintContext) -> bool {
        if !self.images.iter().any(|i| i.z < 0) {
            return false;
        }
        let Some(cell) = ctx.position_cache.get_position(self.probe_id) else {
            return false;
        };
        self.paint_underlay_with(ctx.scene, origin, cell.width(), cell.height())
    }

    /// [`paint_underlay`](Self::paint_underlay) 의 칸 크기를 받은 절반(오라클이 창 없이 부른다).
    pub(crate) fn paint_underlay_with(
        &self,
        scene: &mut warpui_core::Scene,
        origin: Vector2F,
        cw: f32,
        ch: f32,
    ) -> bool {
        if !(cw.is_finite() && ch.is_finite()) || cw <= 0.5 || ch <= 0.5 {
            return false;
        }
        if !self.images.iter().any(|i| i.z < 0) {
            return false;
        }
        self.paint_images(scene, origin, cw, ch, true);
        scene.start_layer(warpui_core::ClipBounds::ActiveLayer);
        true
    }

    /// 그림마다 **제 층**을 세워 그린다 — `below` 면 kitty `z < 0`(글자 아래) 것만, 아니면
    /// `z >= 0`(글자 위) 것만. 같은 쪽 안에서는 `z` 가 작은 것부터(큰 것이 위 — kitty).
    ///
    /// - 층의 잘림 = 그 패널의 내용 사각형 — 그림이 패널 밖(이웃 패널·테두리)으로 안 나간다.
    /// - ⛔ 층을 **클릭 통과**로 둔다. `draw_image` 는 그 자리를 히트 사각형으로 남기는데,
    ///   통과가 아니면 `Scene::is_covered` 가 그 아래 캔버스를 «덮였다» 고 보아 그 패널의
    ///   클릭·드래그·휠이 전부 죽는다(그림은 보기만 하는 것이다).
    /// - 층은 나중에 선 것이 위다 — 판(모달)은 뒤 형제라 이 그림 **위**에 앉는다. `below` 쪽은
    ///   [`paint`](Element::paint) 가 캔버스를 그리기 **전에** 불러 캔버스 층보다 앞에 선다.
    /// - 셀 안 픽셀 오프셋(`X`·`Y`)은 서버가 셈한 칸 크기(`server_cell`) 기준이라 그 비로 우리
    ///   칸에 옮긴다.
    pub(crate) fn paint_images(
        &self,
        scene: &mut warpui_core::Scene,
        origin: Vector2F,
        cw: f32,
        ch: f32,
        below: bool,
    ) {
        let mut order: Vec<&crate::images::ImageDraw> =
            self.images.iter().filter(|i| (i.z < 0) == below).collect();
        order.sort_by_key(|i| i.z); // 안정 정렬 — 같은 z 는 서버가 준 차례(나중 것이 위)
        for img in order {
            if img.cols == 0 || img.rows == 0 {
                continue;
            }
            let (sw, sh) = img.server_cell;
            let (sw, sh) = if sw > 0.5 && sh > 0.5 {
                (sw, sh)
            } else {
                crate::images::SERVER_DEFAULT_CELL_PX
            };
            let [cx, cy, cwid, chei] = img.clip;
            let clip = RectF::new(
                vec2f(origin.x() + cx as f32 * cw, origin.y() + cy as f32 * ch),
                vec2f(cwid as f32 * cw, chei as f32 * ch),
            );
            let rect = RectF::new(
                vec2f(
                    origin.x() + img.x as f32 * cw + img.off.0 as f32 * cw / sw,
                    origin.y() + img.y as f32 * ch + img.off.1 as f32 * ch / sh,
                ),
                vec2f(img.cols as f32 * cw, img.rows as f32 * ch),
            );
            scene.start_layer(warpui_core::ClipBounds::BoundedByActiveLayerAnd(clip));
            scene.set_active_layer_click_through();
            scene.draw_image(rect, img.asset.clone(), 1., CornerRadius::default());
            scene.stop_layer();
        }
    }

    /// 패널 번호 배지를 얹는다(pytmux-461).
    pub fn with_numbers(mut self, numbers: Vec<PaneNumber>) -> Self {
        self.numbers = numbers;
        self
    }

    /// 시계만 든 오버레이 — **오라클 전용**(그리기 함수를 창 없이 부르는 자리).
    ///
    /// 종전 생성자는 인자가 열하나라 시험이 그것을 다 채우면 재려는 것(시계)보다
    /// 채우는 코드가 길어지고, 그 인자들은 이 그림과 아무 상관이 없다.
    #[cfg(test)]
    pub fn for_clock_test(clocks: Vec<ClockFace>) -> Self {
        Self::new(
            warpui::elements::Empty::new().finish(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            None,
            None,
            Vec::new(),
            Vec::new(),
            Vec::new(),
            "clock-oracle",
            0,
        )
        .with_clocks(clocks)
    }

    /// 시계가 그릴 **막대들** — `(사각형, 색, 모서리 반지름)`.
    ///
    /// # 왜 그리기와 갈랐나
    ///
    /// 헤드리스 시험의 글꼴은 **빈 줄**을 돌려줘 칸 폭이 0 이고, 그러면
    /// [`SplitterOverlay::paint`] 가 칸 크기를 못 얻어 오버레이를 **통째로 건너뛴다**
    /// (`cw <= 0.5` 가드). 즉 씬에서 재는 오라클로는 이 그림을 영영 못 본다.
    /// 그래서 자리 셈을 **순수 함수**로 떼어, 시험이 진짜 칸 크기를 주고 같은 코드를
    /// 부른다 — 「그림이 실제로 서나」를 창 없이 재는 자리가 이것이다.
    pub fn clock_rects(
        &self,
        origin: Vector2F,
        cw: f32,
        ch: f32,
    ) -> Vec<(RectF, ColorU, f32)> {
        let mut out = Vec::new();
        for face in &self.clocks {
            let px = origin.x() + face.x as f32 * cw;
            let py = origin.y() + face.y as f32 * ch;
            let pw = face.w as f32 * cw;
            let ph = face.h as f32 * ch;
            let digits = face.text.chars().filter(char::is_ascii_digit).count();
            let colons = face.text.chars().filter(|c| *c == ':').count();
            if digits == 0 || pw <= 0. || ph <= 0. {
                continue;
            }
            // 한 숫자의 폭:높이 = 1:2 · 숫자 사이 여백은 숫자 폭의 0.35 · 점 칸은 0.5.
            const ASPECT: f32 = 0.5;
            const GAP: f32 = 0.35;
            const COLON: f32 = 0.5;
            let units = digits as f32 * (1.0 + GAP) + colons as f32 * (COLON + GAP);
            // 폭에서 오는 한계와 높이에서 오는 한계 중 **작은 쪽**을 쓴다.
            let by_w = (pw * 0.86) / units;
            let by_h = (ph * 0.62) * ASPECT;
            let dw = by_w.min(by_h);
            if dw < 3. {
                continue; // 이만큼도 안 되면 안 그린다 — 뭉갠 그림은 없는 것만 못하다
            }
            let dh = dw / ASPECT;
            let total = units * dw;
            let mut x = px + (pw - total) / 2.;
            let y = py + (ph - dh) / 2.;
            let thick = (dh * 0.13).max(1.);
            for ch_ in face.text.chars() {
                if let Some(d) = ch_.to_digit(10) {
                    Self::digit_rects(
                        d as usize,
                        x,
                        y,
                        dw,
                        dh,
                        thick,
                        face.color,
                        &mut out,
                    );
                    x += dw * (1.0 + GAP);
                } else if ch_ == ':' {
                    let r = thick * 0.75;
                    for cy in [y + dh * 0.32, y + dh * 0.68] {
                        out.push((
                            RectF::new(
                                vec2f(x + (dw * COLON - r * 2.) / 2., cy - r),
                                vec2f(r * 2., r * 2.),
                            ),
                            face.color,
                            r,
                        ));
                    }
                    x += dw * (COLON + GAP);
                }
            }
        }
        out
    }

    /// 패널 번호 배지들 — 알약 하나와 그 안의 벡터 숫자.
    fn paint_numbers(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for (rect, color, radius) in self.number_rects(origin, cw, ch) {
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(color))
                .with_corner_radius(CornerRadius::with_all(Radius::Pixels(radius)));
        }
    }

    /// 그 배지들이 그릴 **막대들** — 시계와 같은 이유로 그리기와 갈라 뒀다
    /// (헤드리스에서는 칸 크기를 못 얻어 그리기 자체가 건너뛰어진다).
    pub fn number_rects(
        &self,
        origin: Vector2F,
        cw: f32,
        ch: f32,
    ) -> Vec<(RectF, ColorU, f32)> {
        let mut out = Vec::new();
        for badge in &self.numbers {
            let px = origin.x() + badge.x as f32 * cw;
            let py = origin.y() + badge.y as f32 * ch;
            let (pw, ph) = (badge.w as f32 * cw, badge.h as f32 * ch);
            let text = badge.n.to_string();
            let digits = text.chars().count() as f32;
            if pw <= 0. || ph <= 0. {
                continue;
            }
            // 숫자 크기 — **칸 세 줄 높이**가 기준이다(정본의 한 칸보다 또렷하되
            // 패널을 덮지 않는다). ⛔ 「패널 높이의 몇 분의 몇」으로 재면 큰 패널에서
            // 배지가 화면 절반을 먹는다(실기 컷 2026-09-03 에서 실제로 그랬다) —
            // 이 표식은 **어느 패널인가**를 말할 뿐이고 그 이상 자랄 이유가 없다.
            const ASPECT: f32 = 0.5;
            const GAP: f32 = 0.35;
            const ROWS: f32 = 3.0;
            // 그래도 작은 패널에서는 삐져나오면 안 되니 패널 안에도 든다.
            let by_pane_h = ph * 0.5;
            let by_pane_w = (pw * 0.6) / (digits * (1.0 + GAP)) / ASPECT;
            let dh = (ch * ROWS).min(by_pane_h).min(by_pane_w);
            if dh < 8. {
                continue; // 이만큼도 안 되면 안 그린다 — 뭉갠 숫자는 없는 것만 못하다
            }
            let dw = dh * ASPECT;
            let inner = digits * dw * (1.0 + GAP) - dw * GAP;
            let pad = dh * 0.35;
            let bw = inner + pad * 2.;
            let bh = dh + pad * 2.;
            let bx = px + (pw - bw) / 2.;
            let by = py + (ph - bh) / 2.;
            out.push((
                RectF::new(vec2f(bx, by), vec2f(bw, bh)),
                badge.bg,
                bh / 4.,
            ));
            let thick = (dh * 0.13).max(1.);
            let mut x = bx + pad;
            for c in text.chars() {
                if let Some(d) = c.to_digit(10) {
                    Self::digit_rects(d as usize, x, by + pad, dw, dh, thick, badge.fg, &mut out);
                }
                x += dw * (1.0 + GAP);
            }
        }
        out
    }

    /// 숫자 하나 — 일곱 획 중 켜진 것만 둥근 막대로.
    #[allow(clippy::too_many_arguments)]
    fn digit_rects(
        digit: usize,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
        t: f32,
        color: ColorU,
        out: &mut Vec<(RectF, ColorU, f32)>,
    ) {
        let Some(on) = SEVEN_SEG.get(digit) else { return };
        // (x, y, w, h) — 가로 획 셋과 세로 획 넷.
        let mid = y + (h - t) / 2.;
        let segs = [
            (x, y, w, t),                // a 위
            (x + w - t, y, t, h / 2.),   // b 오른위
            (x + w - t, mid, t, h / 2.), // c 오른아래
            (x, y + h - t, w, t),        // d 아래
            (x, mid, t, h / 2.),         // e 왼아래
            (x, y, t, h / 2.),           // f 왼위
            (x, mid, w, t),              // g 가운데
        ];
        for (i, lit) in on.iter().enumerate() {
            if !lit {
                continue;
            }
            let (sx, sy, sw, sh) = segs[i];
            out.push((
                RectF::new(vec2f(sx, sy), vec2f(sw, sh)),
                color,
                t / 2.,
            ));
        }
    }

    /// 한/영 배지 — 알약 하나와 손잡이 하나. **글자는 없다**(pytmux-392).
    ///
    /// 세로로는 칸 높이의 가운데 70% 를 쓴다: 칸을 꽉 채우면 위아래 글자 줄에 붙어
    /// 「글자를 안 가린다」는 이 배지의 뜻이 흐려진다.
    fn paint_ime(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        let Some(b) = self.ime.as_ref() else { return };
        let w = b.cells as f32 * cw;
        let h = (ch * 0.7).max(6.);
        let x0 = origin.x() + b.x as f32 * cw;
        let y0 = origin.y() + b.y as f32 * ch + (ch - h) / 2.;
        let radius = CornerRadius::with_all(Radius::Pixels(h / 2.));
        ctx.scene
            .draw_rect_without_hit_recording(RectF::new(vec2f(x0, y0), vec2f(w, h)))
            .with_background(Fill::Solid(b.track))
            .with_corner_radius(radius);
        // 손잡이는 알약 안쪽에 여백(높이의 1/6)을 두고 앉는다 — 붙이면 알약 테두리와
        // 손잡이가 한 덩어리로 보여 «어느 쪽인가»가 안 읽힌다.
        let pad = h / 6.;
        let d = h - pad * 2.;
        let kx = if b.left { x0 + pad } else { x0 + w - pad - d };
        ctx.scene
            .draw_rect_without_hit_recording(RectF::new(vec2f(kx, y0 + pad), vec2f(d, d)))
            .with_background(Fill::Solid(b.knob))
            .with_corner_radius(CornerRadius::with_all(Radius::Pixels(d / 2.)));
    }

    /// 블록이 시작하는 행의 윗변에 얇은 띠를 그린다.
    fn paint_block_bands(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        let height = (ch * 0.15).min(3.);
        for band in &self.block_bands {
            let rect = RectF::new(
                origin + vec2f(f32::from(band.x) * cw, f32::from(band.y) * ch),
                vec2f(f32::from(band.w) * cw, height),
            );
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(theme::ACTIVE));
        }
    }

    /// 블록 문자 칸들을 사각형으로. 비율(`BlockFill`)을 칸 크기에 곱할 뿐이다 —
    /// 무엇을 채우나는 proto 가 정하고 여기는 몇 픽셀인가만 안다.
    fn paint_blocks(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for blk in &self.blocks {
            let x0 = origin.x() + blk.x as f32 * cw;
            let y0 = origin.y() + blk.y as f32 * ch;
            let f = blk.fill;
            let rect = RectF::new(
                vec2f(x0 + f.x0 * cw, y0 + f.y0 * ch),
                vec2f((f.x1 - f.x0) * cw, (f.y1 - f.y0) * ch),
            );
            // 음영(`░`)은 같은 사각형을 흐리게 — 색을 섞지 않고 알파만 낮춘다.
            // 배경 위에 얹히므로 결과는 글꼴이 그리던 점묘와 같은 밝기다.
            let mut color = blk.color;
            if f.alpha < 1. {
                color.a = (color.a as f32 * f.alpha).round().clamp(0., 255.) as u8;
            }
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(color));
        }
    }

    /// 표시용 스크롤바를 패널 오른쪽 **테두리 선 위**에 얹는다(§10-21ⓨ2).
    ///
    /// 트랙은 테두리 세로줄의 안쪽 구간이고, 그 위에 FOCUS 색 막대를 그린다 — 테두리와
    /// 같은 색이면 "선이 좀 굵어졌다"로만 보여 아무 말도 안 한다.
    fn paint_hints(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for hint in &self.hints {
            let track_y = origin.y() + hint.y as f32 * ch;
            let track_h = hint.h as f32 * ch;
            let y0 = track_y + track_h * hint.start as f32;
            let h = (track_h * hint.len as f32).max(HINT_PX);
            // 테두리 선의 **가운데**에 얹는다(선과 같은 축이라야 얹힌 것으로 읽힌다).
            let cx = origin.x() + (hint.x as f32 + 0.5) * cw;
            let rect = RectF::new(vec2f(cx - HINT_PX / 2., y0), vec2f(HINT_PX, h));
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(theme::FOCUS))
                .with_corner_radius(CornerRadius::with_all(Radius::Percentage(50.)));
        }
    }

    /// 마우스가 올라온 범위에 밑줄을 긋는다(§10-21ⓥ2·ⓧ2).
    fn paint_marks(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for mark in &self.marks {
            Self::rule_rect(
                origin, cw, ch, mark.y, mark.x0, mark.x1, theme::FOCUS, RuleAt::Under,
                proto::style::UnderlineKind::Single, ctx,
            );
        }
    }

    /// 그 앱이 그은 선(SGR 4·9 · pytmux-123·133). 색은 **그 글자의 것**이다.
    fn paint_rules(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for line in &self.rules {
            Self::rule_rect(
                origin, cw, ch, line.y, line.x0, line.x1, line.color, line.at, line.kind, ctx,
            );
        }
    }

    /// 칸 구간 `[x0, x1)` 에 선 하나. **자리 산수는 여기 한 곳**이다 — 범위 밑줄과
    /// 글자 밑줄이 각자 자리를 재면 같은 줄에서 두 선이 어긋나 그어진다. 취소선도
    /// 여기로 들어온다: 다른 것은 높이 한 줄뿐인데 따로 두면 그 한 줄이 곧 갈림이 된다.
    #[allow(clippy::too_many_arguments)]
    fn rule_rect(
        origin: Vector2F,
        cw: f32,
        ch: f32,
        y: u16,
        x0: u16,
        x1: u16,
        color: ColorU,
        at: RuleAt,
        kind: proto::style::UnderlineKind,
        ctx: &mut PaintContext,
    ) {
        for rect in Self::rule_geometry(origin, cw, ch, y, x0, x1, at, kind) {
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(color));
        }
    }

    /// [`Self::rule_rect`] 이 칠할 사각형들 — 그리기와 갈라 둔 **순수 산수**다(pytmux-784).
    /// 밑줄 종류가 «구분돼 그려지는가» 를 이 상자에서(`--frame-dump` 가 안 되는 Windows 에서도)
    /// 재려면 칠하기 직전의 모양을 손에 쥐어야 한다.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn rule_geometry(
        origin: Vector2F,
        cw: f32,
        ch: f32,
        y: u16,
        x0: u16,
        x1: u16,
        at: RuleAt,
        kind: proto::style::UnderlineKind,
    ) -> Vec<RectF> {
        use proto::style::UnderlineKind as K;
        let mut out = Vec::new();
        let left = origin.x() + x0 as f32 * cw;
        let w = (x1.saturating_sub(x0)) as f32 * cw;
        let top = match at {
            // 글자 바닥에서 살짝 띄운다 — 붙이면 받침이 있는 글자(한글)와 겹친다.
            RuleAt::Under => origin.y() + (y + 1) as f32 * ch - MARK_PX - 1.,
            // 글자를 가로지른다. 선의 **가운데**가 그 지점에 오게 두께의 절반을 뺀다.
            RuleAt::Through => origin.y() + (y as f32 + STRIKE_AT) * ch - MARK_PX / 2.,
        };
        let mut put = |x: f32, y: f32, w: f32, h: f32| {
            out.push(RectF::new(vec2f(x, y), vec2f(w, h)));
        };
        let kind = if at == RuleAt::Under { kind } else { K::Single };
        match kind {
            K::Single => put(left, top, w, MARK_PX),
            K::Double => {
                put(left, top, w, 1.0);
                put(left, top - 2.5, w, 1.0);
            }
            K::Dotted => {
                let step = MARK_PX * 2.;
                let mut x = 0.;
                while x < w {
                    put(left + x, top, MARK_PX.min(w - x), MARK_PX);
                    x += step;
                }
            }
            K::Dashed => {
                let (step, len) = (cw * 0.5, cw * 0.35);
                let mut x = 0.;
                while x < w {
                    put(left + x, top, len.min(w - x), MARK_PX);
                    x += step;
                }
            }
            K::Curly => {
                // 칸마다 네 토막의 물결 — 위상은 칸 번호에 묶여 구간 경계에서 이어진다.
                let q = cw / 4.;
                let offs = [1.5_f32, 0., -1.5, 0.];
                let total = (x1.saturating_sub(x0)) as usize * 4;
                for i in 0..total {
                    put(left + i as f32 * q, top + offs[i % 4], q, 1.2);
                }
            }
        }
        out
    }

    /// 커서 칸을 설정된 모양으로 그린다(`cursor-style`·`cursor-color`).
    ///
    /// # 왜 채운 네모가 여기 없나 (`pytmux/pytmux-161`)
    ///
    /// 터미널의 채운 커서는 그 아래 글자를 **반전**해 보인다. 이 오버레이는 캔버스를
    /// **다 그린 뒤에** 얹히므로 여기서 칠하면 그 칸의 글자가 그대로 덮인다 — 커서가
    /// 놓인 글자를 못 읽게 만드는 것은 "커서가 보여야 한다"의 답이 될 수 없다.
    /// 그래서 그 모양만 캔버스 런이 낸다(`SessionView::render_row` — 그 칸을 런에서
    /// 갈라 배경색으로 칠한다. §10-21ⓙ 셀 격자 슬라이스가 이미 여는 자리다).
    /// 여기 [`CursorStyle::Block`] 이 오면 **그릴 것이 없다**.
    ///
    /// # 굵기를 모양마다 안 나누는 이유
    ///
    /// 셋 다 [`Cursor::thickness`] 한 값이다(설정 `cursor-thickness`). 밑줄만 굵게·
    /// 세로선만 얇게 같은 손을 대면 「커서」가 모양마다 다른 무게로 보여, 모양을 바꾼
    /// 것이 아니라 **다른 것**으로 바뀐 것처럼 읽힌다.
    ///
    /// ⚠ 2026-08-24(`pytmux/pytmux-375`)에 그 값이 상수에서 설정으로 옮겨 갔을 뿐,
    /// **한 값**이라는 규칙은 그대로다 — 옮긴 것이지 뒤집은 것이 아니다.
    fn paint_cursor(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        let Some(cur) = &self.cursor else { return };
        // 캔버스가 이미 그 칸을 반전해 그렸다 — 여기서 또 칠하면 그 글자를 덮는다.
        let CursorInk::Edges { top, left, bottom, right } = cursor_ink(cur.style) else {
            return;
        };
        let color = cur.color.unwrap_or(theme::FOCUS);
        let x0 = origin.x() + cur.x as f32 * cw;
        let y0 = origin.y() + cur.y as f32 * ch;
        // ⚠ 칸보다 굵은 선은 **칸 밖으로 새어** 옆 글자를 덮는다. 설정의 위 끝(6px)이
        //   보통 칸(≈9×20px)보다 작아 평소엔 안 걸리지만, 글자 배율을 크게 줄이면
        //   칸이 그 아래로 내려간다 — 그때 자르는 자리가 여기다.
        let t = cur.thickness.clamp(1., cw.min(ch));
        let mut line = |rect: RectF| {
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(color));
        };
        if top {
            line(RectF::new(vec2f(x0, y0), vec2f(cw, t)));
        }
        if bottom {
            line(RectF::new(vec2f(x0, y0 + ch - t), vec2f(cw, t)));
        }
        if left {
            line(RectF::new(vec2f(x0, y0), vec2f(t, ch)));
        }
        if right {
            line(RectF::new(vec2f(x0 + cw - t, y0), vec2f(t, ch)));
        }
    }

    /// 고른 블록을 **왼쪽 띠 + 얇은 테두리**로 감싼다(pytmux-18).
    ///
    /// # 왜 꽉 채우지 않나
    ///
    /// [`paint_cursor`](Self::paint_cursor) 가 적어 둔 것과 같은 사정이다 — 이 오버레이는
    /// 캔버스를 **다 그린 뒤에** 얹히므로 칠하면 그 아래 글자가 덮인다. 커서는 한 칸이라
    /// 그래도 아쉬운 정도지만, 블록은 수십 줄일 수 있어 **고른 순간 그 글이 통째로 안
    /// 보이게 된다** — 복사하려고 고른 글이 사라지는 셈이다.
    ///
    /// 반투명으로 덮는 길도 있는데 안 골랐다: 알파는 그 아래 색과 섞여, 밝은 배경을 칠한
    /// 출력(`ls` 의 색·`git diff`)에서 결과 색을 예측할 수 없다. 테두리는 **어디까지가 한
    /// 블록인가**를 그 자체로 말하고 글자를 하나도 안 건드린다.
    fn paint_pick(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        let Some(pick) = &self.pick else { return };
        let x0 = origin.x() + pick.x as f32 * cw;
        let y0 = origin.y() + pick.y as f32 * ch;
        let (w, h) = (pick.w as f32 * cw, pick.h as f32 * ch);
        let mut fill = |rect: RectF| {
            ctx.scene
                .draw_rect_without_hit_recording(rect)
                .with_background(Fill::Solid(theme::FOCUS));
        };
        // 왼쪽 띠가 주다 — 위아래 테두리가 화면 밖으로 잘려도(긴 블록) 이것은 남는다.
        fill(RectF::new(vec2f(x0, y0), vec2f(PICK_BAR_PX, h)));
        fill(RectF::new(vec2f(x0, y0), vec2f(w, PICK_PX)));
        fill(RectF::new(vec2f(x0, y0 + h - PICK_PX), vec2f(w, PICK_PX)));
        fill(RectF::new(vec2f(x0 + w - PICK_PX, y0), vec2f(PICK_PX, h)));
    }

    pub fn finish(self) -> Box<dyn Element> {
        Box::new(self)
    }

    /// 경계 문자 칸들을 실제 선으로. 칸 **가운데**를 지나게 그려서 이웃 칸의 선과
    /// 이어진다(끝을 칸 경계까지 늘리는 이유 — 반 칸만 그리면 칸마다 틈이 생긴다).
    fn paint_frames(&self, origin: Vector2F, cw: f32, ch: f32, ctx: &mut PaintContext) {
        for seg in &self.segs {
            let x0 = origin.x() + seg.x as f32 * cw;
            let y0 = origin.y() + seg.y as f32 * ch;
            for rect in seg_rects(seg.bits, x0, y0, cw, ch, self.seg_drop(seg.y)) {
                ctx.scene
                    .draw_rect_without_hit_recording(rect)
                    .with_background(Fill::Solid(seg.color));
            }
        }
    }
}

impl Element for SplitterOverlay {
    fn layout(
        &mut self,
        constraint: SizeConstraint,
        ctx: &mut LayoutContext,
        app: &AppContext,
    ) -> Vector2F {
        // ★ 자식은 **자기 키대로** 잰다(`pytmux-162`). 부모가 준 tight 를 그대로 내리면
        //   줄들의 `Flex` 가 `min` 까지 자라 자기 크기라고 답하고, 그러면 남는 높이가
        //   0 으로 보여 아랫변을 어디까지 내려야 하는지 알 길이 없어진다.
        let loose = SizeConstraint::new(vec2f(constraint.min.x(), 0.), constraint.max);
        let child = self.child.layout(loose, ctx, app);
        // 받은 자리를 **다 쓴다**. 무한 제약(= 유연한 자식이 아닐 때)이면 종전 그대로다.
        let height = if constraint.max.y().is_finite() {
            constraint.max.y().max(child.y())
        } else {
            child.y()
        };
        self.slack = (height - child.y()).max(0.);
        if let Some(out) = &self.slack_out {
            out.set(self.slack);
        }
        let size = vec2f(child.x(), height);
        self.size = Some(size);
        size
    }

    fn after_layout(&mut self, ctx: &mut AfterLayoutContext, app: &AppContext) {
        self.child.after_layout(ctx, app);
    }

    fn paint(&mut self, origin: Vector2F, ctx: &mut PaintContext, app: &AppContext) {
        // kitty `z < 0` 그림(pytmux-793 S2)은 캔버스 **아래**다. 캔버스를 그리기 **전에** 제 층들로
        // 깔고, 캔버스와 이 오버레이의 나머지는 그 위에 새로 세운 층에 그린다(층은 나중 것이
        // 위다 — 한 층 안에서는 사각형→그림→글자 차례라, 같은 층에 넣으면 칸 바탕·커서 사각형이
        // 그림 **밑**으로 가 커서가 가린다). 그런 그림이 없는 프레임은 종전과 층 구조가 같다.
        let lifted = self.paint_underlay(origin, ctx);
        'paint: {
            self.origin = Some(Point::from_vec2f(origin, ctx.scene.z_index()));
            // 자식(캔버스 줄들)이 먼저 — 자리표도 이때 남는다.
            self.child.paint(origin, ctx, app);
            if self.bars.is_empty()
                && self.segs.is_empty()
                && self.blocks.is_empty()
                && self.cursor.is_none()
                && self.pick.is_none()
                && self.ime.is_none()
                && self.clocks.is_empty()
                && self.numbers.is_empty()
                && self.matte.is_none()
                && self.images.is_empty()
            {
                break 'paint;
            }
            let Some(cell) = ctx.position_cache.get_position(self.probe_id) else {
                break 'paint;
            };
            let (cw, ch) = (cell.width(), cell.height());
            if !(cw.is_finite() && ch.is_finite()) || cw <= 0.5 || ch <= 0.5 {
                break 'paint;
            }
            // (레터박스는 **맨 끝**이다 — 아래 `paint_matte` 주석 참조.)
            // 블록이 맨 먼저 — 패널 **안**의 그림이라 크롬(테두리·바)이 그 위를 덮는 것이 맞다.
            self.paint_blocks(origin, cw, ch, ctx);
            // kitty 그림(pytmux-793 S2)은 패널 **안**의 그림이다. 그림마다 제 층이라(잘림·클릭
            // 통과) 이 차례 뒤에 부모 층에 긋는 것보다 위에 앉는다 — 잘림이 내용 사각형이라
            // 테두리·바는 안 덮는다. `z >= 0` 만 여기다(글자 위 — kitty 처럼 그 칸의 커서도 가린다).
            self.paint_images(ctx.scene, origin, cw, ch, false);
            // ★ 패널 번호는 **가장 위**다(합성기에서 그랬던 자리 그대로) — 시계·달력 위에서도
            //   번호가 보여야 그 패널로 갈 수 있다. 그래서 이 호출은 아래 시계보다 **뒤**에
            //   있어야 하는데, 그리기 차례가 곧 층이라 여기 두면 안 된다 — 맨 끝으로 간다.
            // 시계는 **패널을 덮는** 그림이라 배지·테두리보다 **먼저** 간다 — 딤 위에
            // 얹히고, 그 위를 크롬이 덮는다(격자 글자 시계가 서던 자리와 같은 층이다).
            self.paint_clock(origin, cw, ch, ctx);
            // 한/영 배지는 **글자 위에** 뜬다 — 그것이 이 배지가 글자를 안 지우는 방법이다.
            self.paint_ime(origin, cw, ch, ctx);
            // 테두리를 **먼저** — 스플리터 바는 그 위에 얹혀야 잡는 자리가 또렷하다.
            self.paint_frames(origin, cw, ch, ctx);
            for bar in &self.bars {
                // ★ 이음새 칸에서 끊어 그린다(§10-21ⓟ) — 그 칸은 테두리가 주인이다.
                //   통짜로 덮으면 가로 테두리가 거기서 끊기고 세로선만 남아 **T 자로
                //   튀어나온 것**처럼 보인다(제보의 스크린샷).
                for (pos, span) in bar.runs() {
                    let cover = if bar.vertical {
                        RectF::new(
                            vec2f(origin.x() + bar.x as f32 * cw, origin.y() + pos as f32 * ch),
                            vec2f(bar.w as f32 * cw, span as f32 * ch),
                        )
                    } else {
                        RectF::new(
                            vec2f(origin.x() + pos as f32 * cw, origin.y() + bar.y as f32 * ch),
                            vec2f(span as f32 * cw, bar.h as f32 * ch),
                        )
                    };
                    // 경계 문자 칸을 바탕색으로 덮는다 — 문자와 바가 겹쳐 보이면 둘 다
                    // 지저분하다.
                    ctx.scene
                        .draw_rect_without_hit_recording(cover)
                        .with_background(Fill::Solid(crate::session_view::canvas_bg()));
                    // ★ 평소에는 **테두리와 같은 굵기의 선**이다(2026-08-01 사용자 지시).
                    //
                    // 종전에는 늘 `BAR_PX`(4px) 알약이라, 패널 테두리(1.5px)와 나란히 놓이면
                    // 경계만 유독 굵어 "선문자가 남은 것"처럼 보였다 — 정본은 이 자리도 한 겹
                    // 선이다. **잡을 수 있다는 신호는 잡으려 할 때 나오면 된다**: 마우스를
                    // 올리거나 끌고 있을 때만 굵은 알약으로 자란다(그때는 손가락이 목표를
                    // 찾는 중이라 굵은 편이 낫다).
                    let px = if bar.active { BAR_PX } else { FRAME_PX };
                    let thin = if bar.vertical {
                        RectF::new(
                            vec2f(cover.center().x() - px / 2., cover.origin_y()),
                            vec2f(px, cover.height()),
                        )
                    } else {
                        RectF::new(
                            vec2f(cover.origin_x(), cover.center().y() - px / 2.),
                            vec2f(cover.width(), px),
                        )
                    };
                    // 잡는 중이면 FOCUS — 그건 **조작의 신호**라 상태색(tint)을 안 탄다.
                    let color = if bar.active {
                        theme::FOCUS
                    } else {
                        bar.tint.unwrap_or(theme::BORDER)
                    };
                    let painted = ctx
                        .scene
                        .draw_rect_without_hit_recording(thin)
                        .with_background(Fill::Solid(color));
                    // 둥근 끝은 **굵을 때만** 뜻이 있다 — 1.5px 선에 50% 반경을 주면 끝이
                    // 뭉개져 이웃 테두리와 이음새가 어긋나 보인다.
                    if bar.active {
                        painted.with_corner_radius(CornerRadius::with_all(Radius::Percentage(50.)));
                    }
                }
            }
            // 스크롤 힌트는 테두리 **위**에 얹는다(§10-21ⓨ2) — 그 선을 덮는 것이 뜻이다.
            self.paint_hints(origin, cw, ch, ctx);
            // 글자 선(SGR 4 밑줄·SGR 9 취소선 · pytmux-123·133)이 먼저 — 범위 밑줄(우리
            // 표시)이 그 위에 얹혀야 hover 중에 "누를 수 있다"가 글자 속성보다 또렷하다.
            self.paint_rules(origin, cw, ch, ctx);
            // 범위 밑줄(§10-21ⓥ2·ⓧ2) — 글자 **아래**에 긋는다(글자를 안 건드린다).
            self.paint_marks(origin, cw, ch, ctx);
            // 고른 블록의 상자(pytmux-18)는 커서 **바로 아래**다 — 커서와 겹치는 칸이
            // 있어도(고른 블록 안에 커서가 있는 흔한 경우) 커서가 이긴다.
            self.paint_block_bands(origin, cw, ch, ctx);
            self.paint_pick(origin, cw, ch, ctx);
            // 커서는 **맨 위**다 — 경계·바에 가리면 그 칸에 커서가 있는지 알 수 없다.
            self.paint_cursor(origin, cw, ch, ctx);
            // ★ 패널 번호는 **그 커서보다도 위**다(합성기에서 그랬던 자리 그대로 · pytmux-461):
            //   시계·달력 위에서도 번호가 보여야 그 패널로 갈 수 있다.
            self.paint_numbers(origin, cw, ch, ctx);
            // ☠ **레터박스는 «바탕»이 아니라 «맨 위»다**(pytmux-381 · 라이브 실측 2026-09-04).
            //
            //   종전 주석은 *"남는 자리의 **바탕**이라 그 위에 무엇이든 얹힌다"* 였다. 그
            //   「무엇이든」이 문제였다 — 그 자리는 **살아 있지 않은 영역**이고, 거기 얹히는
            //   것은 전부 거짓말이다. 실측(작은 코-뷰어 40×12 + 실 GUI 창 `--frame-dump`):
            //
            //       라이브 격자는 x ≤ 320 · y < 226 인데
            //       두 패널 사이 스플리터 선이 **y 77 → 764**(창 바닥)로 한 줄기였다.
            //
            //   즉 테두리·스플리터가 무광 위를 뚫고 지나가, 화면이 「이 패널은 여기까지다」라고
            //   말하는데 그 안의 대부분이 죽은 영역인 **큰 빈 상자**로 보였다.
            //
            //   ⇒ 맨 끝으로 옮긴다. 무광은 그 영역을 **덮는 것**이 일이다. 커서·패널 번호도
            //   덮이는데 그것이 맞다 — 죽은 영역에는 커서도 번호도 있을 수 없다.
            self.paint_matte(origin, cw, ch, ctx);
        }
        if lifted {
            ctx.scene.stop_layer();
        }
    }

    fn dispatch_event(
        &mut self,
        event: &DispatchedEvent,
        ctx: &mut EventContext,
        app: &AppContext,
    ) -> bool {
        self.child.origin().is_some() && self.child.dispatch_event(event, ctx, app)
    }

    fn size(&self) -> Option<Vector2F> {
        // ⛔ 자식 것이 아니라 **받은 것**이다 — 부모 `Flex` 가 이 값으로 다음 형제를
        //   앉히므로, 자식 것을 주면 상태줄이 빈 높이만큼 위로 올라와 겹친다.
        self.size.or_else(|| self.child.size())
    }

    fn origin(&self) -> Option<Point> {
        self.origin
    }

    fn parent_data(&self) -> Option<&dyn std::any::Any> {
        self.child.parent_data()
    }
}

#[cfg(test)]
#[path = "splitter_tests.rs"]
mod tests;

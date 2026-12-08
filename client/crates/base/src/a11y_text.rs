//! 화면 낭독기용 **텍스트 영역 모형**(pytmux-795 S3) — 활성 패널의 보이는 행을
//! NSAccessibility 텍스트 영역 프로토콜이 묻는 모양(글자 수 · 줄 ↔ 위치 · 범위의 글 ·
//! 삽입점)으로 바꾼다.
//!
//! [`crate::announce`](S1)·[`crate::announce_text`](S2)가 «무엇이 바뀌었나»를 **방송**한다면,
//! 이쪽은 낭독기가 **스스로 훑어 읽을** 본문이다(VoiceOver 의 줄 단위 이동 · 글자 수 · 커서
//! 줄). macOS 호스트 뷰(`warpui` 의 `host_view.m` — 상류 한 곳 수정, `PROVENANCE.md` §1)가
//! 이 모형에 위임하고, 이어 주는 배선은 `gui::a11y_text_area` 다.
//!
//! # 좌표는 UTF-16 이다
//!
//! `NSString`·`NSRange` 의 단위는 **UTF-16 코드 유닛**이다 — 글자(스칼라)도 바이트도 아니다.
//! 그래서 이 모형은 처음부터 UTF-16 으로 쥐고, 위치·범위·줄 시작을 전부 그 단위로 답한다.
//! BMP 밖 글자(이모지 등)는 두 유닛이다 — 스칼라로 세면 그 뒤의 위치가 전부 밀린다.
//!
//! # 행 → 줄 규칙
//!
//! - 화면 한 행 = 줄 하나(Terminal.app 과 같은 «보이는 줄» 단위). 줄 사이는 `\n` 하나이고,
//!   [`range_for_line`](TextArea::range_for_line) 은 그 줄을 끝내는 `\n` 까지 담는다(AppKit
//!   텍스트 뷰의 관례 — 마지막 줄만 `\n` 이 없다).
//! - 행 끝 공백은 지운다 — 패널 폭을 채우는 칠이지 글이 아니다(S2 `normalize` 와 같은 판정).
//! - 끝의 빈 행은 지운다. 단 **커서가 놓인 행까지는** 남긴다 — 빈 프롬프트 줄에 선 커서의
//!   줄 번호가 사라지면 «지금 몇째 줄인가»가 거짓이 된다.
//! - 빈 화면도 줄 **하나**(빈 줄)다 — 줄 0 은 늘 있다.
//!
//! # 커서 → 삽입점
//!
//! 서버가 주는 커서는 **칸**(열) 좌표이고, 행 글에서 와이드 글자는 한 글자가 두 칸이다
//! (서버가 이미 접어 보낸다 — `proto::session::pane_lines`). 그래서 칸 → 글자 위치 변환에
//! 글자 폭 함수를 인자로 받는다(이 크레이트는 의존이 없다 — 계층 게이트). 와이드 글자의
//! 오른쪽 반 칸을 가리키면 그 글자 **앞**에 선다. 행 끝 너머(지운 공백 자리)면 행 끝으로
//! 당긴다. 커서가 없거나 화면 밖이면 삽입점은 글 끝이다.
//!
//! # 범위 → 칸 사각형 (S4)
//!
//! VoiceOver 의 커서 테두리는 `accessibilityFrameForRange:` 로 «그 범위가 화면 어디인가»를
//! 묻는다. 모형은 줄(= 화면 행)과 칸(열)을 알고, 뷰는 칸 크기와 패널 첫 칸의 자리를 안다 —
//! 그래서 둘로 나눴다: [`TextArea::cell_rect_for_range`] 가 범위를 **칸 단위 사각형**(줄마다
//! 덮는 칸들의 합집합)으로, [`CellGeometry::frame`] 이 그것을 **뷰 좌표**(왼쪽 위 원점 · 아래로
//! 자라는 y · 논리 점)로 바꾼다. 화면 좌표로 옮기는 것은 호스트 뷰(ObjC)의 몫이다.
//!
//! # 언제 알리나 (S4)
//!
//! 낭독기는 값이 바뀐 것을 스스로 모른다 — `NSAccessibilityValueChangedNotification`(글)과
//! `…SelectedTextChangedNotification`(삽입점)을 받아야 다시 읽는다. [`Change::between`] 이
//! 앞뒤 모형을 견줘 무엇이 바뀌었나를 내고, [`NotifyThrottle`] 이 그것을 **바뀐 때만 · 박자에
//! 한 번** 으로 거른다(터미널은 초당 수십 번 바뀐다 — S2 와 같은 폭주 위험).
//!
//! 순수하다 — UI 의존 없음(계층 게이트). OS 에 잇는 일은 뷰의 몫이다.
//!
//! ⚠ 정본(파이썬 Textual 클라)에는 대응이 없다 — TUI 의 낭독은 그 밑의 터미널 에뮬레이터가
//! 책임진다(설계 §3, 갈림 ⓒ OS 창 통합). 이 모듈은 표면을 더하지 않는다.

/// 텍스트 영역 하나 — 위치·길이는 전부 UTF-16 코드 유닛.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TextArea {
    utf16: Vec<u16>,
    /// 줄마다 시작 위치. 늘 하나 이상이고 첫 값은 0.
    line_starts: Vec<usize>,
    insertion: usize,
    /// 유닛마다 그 글자가 시작하는 칸(열). 줄을 끝내는 `\n` 은 그 줄의 폭이다.
    /// BMP 밖 글자의 두 유닛은 같은 칸이다.
    cols: Vec<usize>,
    /// 줄마다 폭(칸). `line_starts` 와 길이가 같다.
    widths: Vec<usize>,
}

impl Default for TextArea {
    fn default() -> Self {
        TextArea {
            utf16: Vec::new(),
            line_starts: vec![0],
            insertion: 0,
            cols: Vec::new(),
            widths: vec![0],
        }
    }
}

/// 칸 단위 사각형 — 줄(= 화면 행) `row` 부터 `height` 줄, 열 `col` 부터 `width` 칸.
/// 행·열은 **패널 안** 좌표다(첫 칸 = (0, 0)).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CellRect {
    pub col: usize,
    pub row: usize,
    pub width: usize,
    pub height: usize,
}

/// 패널 첫 칸의 뷰 안 자리와 칸 크기 — 뷰 좌표(왼쪽 위 원점 · y 는 아래로 · 논리 점).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CellGeometry {
    pub left: f64,
    pub top: f64,
    pub cell_w: f64,
    pub cell_h: f64,
}

/// 뷰 좌표 사각형(왼쪽 위 원점 · y 는 아래로 · 논리 점).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Frame {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

impl CellGeometry {
    /// 칸 사각형 → 뷰 좌표 사각형.
    pub fn frame(&self, r: CellRect) -> Frame {
        Frame {
            x: self.left + r.col as f64 * self.cell_w,
            y: self.top + r.row as f64 * self.cell_h,
            width: r.width as f64 * self.cell_w,
            height: r.height as f64 * self.cell_h,
        }
    }
}

/// 앞뒤 모형 사이에 무엇이 바뀌었나 — 낭독기에 보낼 통지 둘.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Change {
    /// 글이 바뀌었다 → `NSAccessibilityValueChangedNotification`.
    pub value: bool,
    /// 삽입점이 움직였다 → `NSAccessibilitySelectedTextChangedNotification`.
    pub selection: bool,
}

impl Change {
    /// 앞(`old`)과 뒤(`new`) 모형을 견준다. 모형이 생기거나 사라지면 둘 다다(호스트 뷰가
    /// 상류 동작과 우리 모형 사이를 오갔다).
    pub fn between(old: Option<&TextArea>, new: Option<&TextArea>) -> Change {
        match (old, new) {
            (None, None) => Change::default(),
            (Some(a), Some(b)) => Change {
                value: a.utf16 != b.utf16,
                selection: a.insertion != b.insertion,
            },
            _ => Change {
                value: true,
                selection: true,
            },
        }
    }

    pub fn is_empty(self) -> bool {
        !self.value && !self.selection
    }

    pub fn union(self, other: Change) -> Change {
        Change {
            value: self.value || other.value,
            selection: self.selection || other.selection,
        }
    }

    /// C 로 넘기는 비트 — 1 = 값 · 2 = 삽입점(`host_view.m` 의 `pytmux_a11y_text_area_changed`).
    pub fn bits(self) -> usize {
        usize::from(self.value) | (usize::from(self.selection) << 1)
    }
}

/// 통지 박자 — 바뀐 것이 있을 때만, 그리고 [`interval_ms`](Self::new) 에 한 번만 내보낸다.
///
/// 앞끝 박자다: 조용하던 뒤의 첫 변화는 **바로** 나가고(타자 메아리가 늦지 않게), 그 뒤
/// 박자 안의 변화는 모아 두었다가 박자가 지난 첫 [`offer`](Self::offer) 에서 한 번에 나간다
/// (뷰는 pump 마다 — 바뀐 것이 없어도 — 부르므로 모아 둔 것이 묻히지 않는다).
/// 시각은 인자(단조 밀리초)라 시험이 결정적이다.
#[derive(Debug, Clone, Default)]
pub struct NotifyThrottle {
    interval_ms: u64,
    last_sent: Option<u64>,
    pending: Change,
}

impl NotifyThrottle {
    /// 기본 박자 — S2 의 디바운스(`announce_text::TextLimits::debounce_ms`)와 같은 250ms.
    pub const DEFAULT_INTERVAL_MS: u64 = 250;

    pub fn new(interval_ms: u64) -> Self {
        NotifyThrottle {
            interval_ms,
            last_sent: None,
            pending: Change::default(),
        }
    }

    /// 이번 변화를 받고, 지금 보낼 것을 돌려준다(없으면 빈 [`Change`]).
    pub fn offer(&mut self, change: Change, now_ms: u64) -> Change {
        self.pending = self.pending.union(change);
        if self.pending.is_empty() {
            return Change::default();
        }
        if let Some(sent) = self.last_sent {
            if now_ms.saturating_sub(sent) < self.interval_ms {
                return Change::default();
            }
        }
        self.last_sent = Some(now_ms);
        std::mem::take(&mut self.pending)
    }
}

impl TextArea {
    /// 화면 행(위→아래, 줄마다 글자만)과 커서 `(열 칸, 행)` 에서 모형을 짓는다.
    /// `cells` 는 글자 하나가 차지하는 칸 수(GUI 는 `proto::compose::char_cells`).
    pub fn from_rows(
        rows: &[String],
        cursor: Option<(usize, usize)>,
        cells: impl Fn(char) -> usize,
    ) -> TextArea {
        let trimmed: Vec<&str> = rows.iter().map(|r| r.trim_end()).collect();
        // 커서가 화면 안이면 그 행까지는 남긴다.
        let cursor = cursor.filter(|&(_, row)| row < trimmed.len());
        let last_text = trimmed.iter().rposition(|r| !r.is_empty());
        let keep = match (last_text, cursor) {
            (Some(t), Some((_, c))) => t.max(c) + 1,
            (Some(t), None) => t + 1,
            (None, Some((_, c))) => c + 1,
            (None, None) => 0,
        };
        let mut utf16 = Vec::new();
        let mut line_starts = vec![0];
        let mut insertion = None;
        let mut cols = Vec::new();
        let mut widths = Vec::new();
        for (i, row) in trimmed.iter().take(keep).enumerate() {
            if i > 0 {
                utf16.push(u16::from(b'\n'));
                cols.push(widths.last().copied().unwrap_or(0)); // `\n` = 앞 줄의 폭
                line_starts.push(utf16.len());
            }
            let mut col = 0usize;
            let want = cursor.filter(|&(_, r)| r == i).map(|(c, _)| c);
            for ch in row.chars() {
                let w = cells(ch);
                // 이 글자가 커서 칸을 덮으면(와이드의 오른쪽 반 포함) 그 글자 앞이 삽입점이다.
                if insertion.is_none() && want.is_some_and(|c| col + w > c) {
                    insertion = Some(utf16.len());
                }
                let mut buf = [0u16; 2];
                let units = ch.encode_utf16(&mut buf);
                cols.extend(std::iter::repeat_n(col, units.len()));
                utf16.extend_from_slice(units);
                col += w;
            }
            widths.push(col);
            if insertion.is_none() && want.is_some() {
                insertion = Some(utf16.len()); // 행 끝 너머 → 행 끝
            }
        }
        if widths.is_empty() {
            widths.push(0); // 빈 글도 줄 하나
        }
        let insertion = insertion.unwrap_or(utf16.len());
        TextArea {
            utf16,
            line_starts,
            insertion,
            cols,
            widths,
        }
    }

    /// 글 전체(UTF-16). 낭독기에 넘기는 원본이다.
    pub fn utf16(&self) -> &[u16] {
        &self.utf16
    }

    /// 글 전체를 문자열로(시험·진단용).
    pub fn text(&self) -> String {
        String::from_utf16_lossy(&self.utf16)
    }

    /// `accessibilityNumberOfCharacters` — UTF-16 길이.
    pub fn len(&self) -> usize {
        self.utf16.len()
    }

    pub fn is_empty(&self) -> bool {
        self.utf16.is_empty()
    }

    /// 줄 수(빈 글도 1).
    pub fn line_count(&self) -> usize {
        self.line_starts.len()
    }

    /// 삽입점(커서) 위치 — `accessibilitySelectedTextRange` 의 시작.
    pub fn insertion(&self) -> usize {
        self.insertion
    }

    /// `accessibilityInsertionPointLineNumber`.
    pub fn insertion_line(&self) -> usize {
        self.line_for_index(self.insertion)
    }

    /// `accessibilityLineForIndex:` — `index` 가 든 줄. 줄을 끝내는 `\n` 은 그 줄의 것이다.
    /// 글 끝(`len`) 과 그 너머는 마지막 줄이다(AppKit 은 끝 위치의 줄을 묻는다).
    pub fn line_for_index(&self, index: usize) -> usize {
        // line_starts 는 오름차순이고 첫 값이 0 이라 `partition_point` 가 1 이상이다.
        self.line_starts.partition_point(|&s| s <= index) - 1
    }

    /// `accessibilityRangeForLine:` — `(시작, 길이)`. 줄을 끝내는 `\n` 을 담는다.
    /// 없는 줄이면 `None`.
    pub fn range_for_line(&self, line: usize) -> Option<(usize, usize)> {
        let start = *self.line_starts.get(line)?;
        let end = self
            .line_starts
            .get(line + 1)
            .copied()
            .unwrap_or(self.utf16.len());
        Some((start, end - start))
    }

    /// `accessibilityStringForRange:` 가 쓸 범위 검사 — 글 안이면 그 조각(UTF-16).
    /// 넘치면(넘침 산술 포함) `None` — AppKit 의 `substringWithRange:` 는 그때 예외를 낸다.
    pub fn slice(&self, location: usize, length: usize) -> Option<&[u16]> {
        let end = location.checked_add(length)?;
        self.utf16.get(location..end)
    }

    /// [`slice`](Self::slice) 를 문자열로(시험·진단용).
    pub fn string_for_range(&self, location: usize, length: usize) -> Option<String> {
        self.slice(location, length).map(String::from_utf16_lossy)
    }

    /// 줄 `line` 의 글이 끝나는 위치(그 줄을 끝내는 `\n` 의 자리 · 마지막 줄은 글 끝).
    fn text_end(&self, line: usize) -> usize {
        self.line_starts
            .get(line + 1)
            .map_or(self.utf16.len(), |next| next - 1)
    }

    /// 줄 `line` 안 위치 `index` 의 칸 — 글 끝 너머(`\n` 자리 · 그 뒤)는 그 줄의 폭.
    fn col_in_line(&self, line: usize, index: usize) -> usize {
        if index < self.text_end(line) {
            self.cols[index]
        } else {
            self.widths[line]
        }
    }

    /// `accessibilityFrameForRange:` 의 칸 절반 — 범위가 덮는 칸들의 **합집합 사각형**.
    ///
    /// 줄마다 덮는 칸(첫 줄은 범위 시작 칸부터, 마지막 줄은 범위 끝 칸까지, 사이 줄은 줄
    /// 전체)을 모아 그 외접 사각형을 낸다. 빈 범위(삽입점)는 그 자리 **한 칸**이다 —
    /// 터미널 커서와 같은 모양이고, 폭 0 사각형은 낭독기가 그리지 않는다. 범위가 줄을 끝내는
    /// `\n` 을 덮으면 그 줄은 줄 폭까지다. 범위가 글 밖이면(넘침 산술 포함) `None`.
    pub fn cell_rect_for_range(&self, location: usize, length: usize) -> Option<CellRect> {
        let end = location.checked_add(length)?;
        if end > self.utf16.len() {
            return None;
        }
        let first = self.line_for_index(location);
        if length == 0 {
            return Some(CellRect {
                col: self.col_in_line(first, location),
                row: first,
                width: 1,
                height: 1,
            });
        }
        let last = self.line_for_index(end - 1);
        let (mut left, mut right) = (usize::MAX, 0usize);
        for line in first..=last {
            let start = if line == first {
                self.col_in_line(line, location)
            } else {
                0
            };
            let stop = if line == last {
                self.col_in_line(line, end)
            } else {
                self.widths[line]
            };
            left = left.min(start);
            right = right.max(stop);
        }
        Some(CellRect {
            col: left,
            row: first,
            width: right.saturating_sub(left).max(1),
            height: last - first + 1,
        })
    }

    /// 범위 → 뷰 좌표 사각형([`cell_rect_for_range`](Self::cell_rect_for_range) + [`CellGeometry::frame`]).
    pub fn frame_for_range(
        &self,
        location: usize,
        length: usize,
        geometry: &CellGeometry,
    ) -> Option<Frame> {
        self.cell_rect_for_range(location, length).map(|r| geometry.frame(r))
    }
}

#[cfg(test)]
#[path = "a11y_text_tests.rs"]
mod tests;

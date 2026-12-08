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
}

impl Default for TextArea {
    fn default() -> Self {
        TextArea {
            utf16: Vec::new(),
            line_starts: vec![0],
            insertion: 0,
        }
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
        for (i, row) in trimmed.iter().take(keep).enumerate() {
            if i > 0 {
                utf16.push(u16::from(b'\n'));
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
                col += w;
                let mut buf = [0u16; 2];
                utf16.extend_from_slice(ch.encode_utf16(&mut buf));
            }
            if insertion.is_none() && want.is_some() {
                insertion = Some(utf16.len()); // 행 끝 너머 → 행 끝
            }
        }
        let insertion = insertion.unwrap_or(utf16.len());
        TextArea {
            utf16,
            line_starts,
            insertion,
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
}

#[cfg(test)]
#[path = "a11y_text_tests.rs"]
mod tests;

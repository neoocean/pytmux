//! 화면 낭독기용 방송 문장(pytmux-795 S1) — 「UI 상태가 이렇게 바뀌었다」를 짧은 문장으로.
//!
//! 순수 함수다(UI 의존 없음 · 계층 게이트). 어디서 부르고 어떻게 OS 에 넘기는가는 뷰의
//! 몫이다: GUI 가 매 pump 마다 [`UiSnapshot`] 을 떠서 앞 것과 [`announcements`] 로 견주고,
//! 나온 문장을 상류 warpui 의 접근성 방송(`emit_a11y_content`)에 넘긴다.
//!
//! 문구는 한국어 원문이 키다(`i18n::tf`) — 영어 짝은 `i18n/en_core.rs`.

use crate::i18n::tf;

/// 낭독에 필요한 만큼만 뜬 UI 상태 한 장.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct UiSnapshot {
    /// 탭 수.
    pub tab_count: usize,
    /// 활성 탭의 전역 index(없으면 `None`).
    pub tab_index: Option<usize>,
    /// 활성 탭 이름.
    pub tab_name: String,
    /// 활성 패널 id.
    pub pane: Option<i64>,
    /// 열린 화면(모드)의 제목 — 없으면 일반 모드.
    pub mode: Option<String>,
    /// 가장 새 알림 `(시각, 글, 오류인가)`. 시각+글이 같으면 같은 알림으로 본다.
    pub notice: Option<(String, String, bool)>,
}

/// `prev` → `now` 에서 읽어 줄 문장들. `prev` 가 `None`(첫 스냅샷·재접속 직후의 전체
/// 재동기)이면 아무것도 안 읽는다 — 이미 있던 것을 새 일처럼 읽으면 소음이다.
pub fn announcements(prev: Option<&UiSnapshot>, now: &UiSnapshot) -> Vec<String> {
    let mut out = Vec::new();
    let Some(prev) = prev else { return out };

    let tab_changed = prev.tab_index != now.tab_index || prev.tab_count != now.tab_count;
    if now.tab_count > prev.tab_count {
        out.push(tf("새 탭: {name}", &[("name", &now.tab_name)]));
    } else if now.tab_count < prev.tab_count {
        out.push(tf("탭을 닫았습니다. 지금 탭: {name}", &[("name", &now.tab_name)]));
    } else if prev.tab_index != now.tab_index {
        let pos = now.tab_index.map(|i| i + 1).unwrap_or(0).to_string();
        let total = now.tab_count.to_string();
        out.push(tf(
            "탭 {pos}/{total}: {name}",
            &[("pos", &pos), ("total", &total), ("name", &now.tab_name)],
        ));
    }

    // 탭이 바뀌면 패널도 따라 바뀐다 — 그건 위 문장이 이미 말했다.
    if !tab_changed && prev.pane != now.pane {
        if let Some(p) = now.pane {
            out.push(tf("패널 {id}", &[("id", &p.to_string())]));
        }
    }

    if prev.mode != now.mode {
        match &now.mode {
            Some(title) => out.push(tf("{mode} 열림", &[("mode", title)])),
            None => out.push(tf("일반 모드", &[])),
        }
    }

    if prev.notice != now.notice {
        if let Some((_, text, is_error)) = &now.notice {
            out.push(if *is_error {
                tf("오류: {text}", &[("text", text)])
            } else {
                text.clone()
            });
        }
    }
    out
}

#[cfg(test)]
#[path = "announce_tests.rs"]
mod tests;

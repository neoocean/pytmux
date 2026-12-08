//! 다중 창(`pytmux/pytmux-794` S2)의 **순수 층** — 닫기 판정 표와 창 순번.
//!
//! OS 를 부르는 쪽은 `gui/src/multi_window.rs` 한 곳이고(창 열기·닫기·접속), 여기는 그쪽이
//! 묻는 것에 값으로만 답한다(계층 규칙 — `base` 에는 UI 의존이 없다).
//!
//! # GUI 만의 것이다 (갈림 ⓒ OS 창 통합 · 사용자 결정 2026-12-08)
//!
//! 정본 Textual 클라는 남의 단말 창 하나 안에서 돈다 — 창을 여럿 여는 것은 그 단말의 몫이고
//! 정본에는 대응물이 없다. 창 하나 = 서버 접속 하나(`Link`)라 서버에서 보면 **클라가 하나 더
//! 붙은 것**과 같다(서버 변경 없음). 새 창은 **같은 세션의 새 탭**으로 연다(사용자 결정).
//!
//! # 닫기 판정 ([`close_action`])
//!
//! ⛔ 이 표가 틀리면 둘 중 하나가 된다 — 둘 다 이 저장소가 실제로 밟은 사고다:
//!
//! - 마지막 창인데 «창만 닫기» → 창은 사라졌는데 **프로세스가 남는다**(`pytmux/pytmux-163`
//!   의 재발 — 유령 프로세스).
//! - 다른 창이 남았는데 «앱 끝내기» → 사용자의 **다른 창까지** 말없이 사라진다.
//!
//! 그래서 판정은 「이 창 말고 **지금 살아 있는** 창이 몇인가」 하나만 본다. 남은 창 수를
//! 등록부만 믿고 세면 놓친 닫힘 하나가 유령을 만든다 — gui 쪽은 등록부를 상류의 살아 있는 창
//! 목록과 **교차**해 센다([`others_alive`]).
//!
//! # 창 순번 ([`Slots`] · [`place_file`])
//!
//! 창 자리 기억(pytmux-690)은 창마다 따로 적는다. 열쇠는 창 순번이다 — 지금 열린 창 중 가장
//! 작은 빈 번호를 받고(0 이 첫 창), 닫으면 돌려준다. 순번 0 의 파일 이름은 **종전 그대로**
//! (`gui-window.json`)라 창 하나만 쓰던 사용자의 기억이 그대로 이어진다.

/// 닫기 요청 하나에 대한 답.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CloseAction {
    /// 앱을 끝낸다(`quit_now` — 창 자리 저장 · 보안 입력 해제 · `process::exit`). 마지막 창.
    QuitApp,
    /// **이 창과 그 접속만** 닫는다. 다른 창이 남아 있다.
    CloseWindow,
}

/// 닫기 판정 표 — `others_alive` 는 닫히는 창 **말고** 지금 살아 있는 우리 창의 수.
///
/// | 남은 창 | 답 |
/// |---|---|
/// | 0 | [`CloseAction::QuitApp`] (창 하나일 때의 종전 거동 그대로 — 대조군) |
/// | 1 이상 | [`CloseAction::CloseWindow`] |
pub fn close_action(others_alive: usize) -> CloseAction {
    if others_alive == 0 {
        CloseAction::QuitApp
    } else {
        CloseAction::CloseWindow
    }
}

/// 등록부의 창들 중 `closing` 이 아니고 `alive` 에 있는 것의 수.
///
/// `alive` 는 상류가 아는 지금 살아 있는 창 목록이다. 등록부에만 있고 `alive` 에 없는 창은
/// 이미 닫혔는데 그 소식을 놓친 것이라 **세지 않는다** — 그것을 세면 마지막 창을 «창만 닫기»
/// 로 접어 유령 프로세스가 된다.
pub fn others_alive<W: PartialEq + Copy>(registered: &[W], closing: W, alive: &[W]) -> usize {
    registered
        .iter()
        .filter(|w| **w != closing && alive.contains(w))
        .count()
}

/// 열린 창들의 순번 — 가장 작은 빈 번호를 내주고, 닫히면 돌려받는다.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Slots {
    taken: Vec<u32>,
}

impl Slots {
    pub fn new() -> Self {
        Self::default()
    }

    /// 가장 작은 빈 순번을 잡는다.
    pub fn claim(&mut self) -> u32 {
        let mut n = 0;
        while self.taken.contains(&n) {
            n += 1;
        }
        self.taken.push(n);
        n
    }

    /// 순번을 돌려준다. 없던 번호면 아무 일 없다.
    pub fn release(&mut self, ordinal: u32) {
        self.taken.retain(|&n| n != ordinal);
    }

    /// 지금 잡힌 순번 수.
    pub fn len(&self) -> usize {
        self.taken.len()
    }

    pub fn is_empty(&self) -> bool {
        self.taken.is_empty()
    }
}

/// 창 자리 기억 파일 이름(상태 디렉터리 안) — 순번 0 은 종전 이름 그대로다.
pub fn place_file(ordinal: u32) -> String {
    if ordinal == 0 {
        "gui-window.json".to_owned()
    } else {
        format!("gui-window-{ordinal}.json")
    }
}

/// [`place_file`] 의 거꾸로 — 우리 이름이 아니면 `None`.
///
/// `gui-window-0.json` 은 **받지 않는다**: 0 의 이름은 `gui-window.json` 하나라야 왕복이
/// 한 갈래다(두 이름이 같은 순번이면 어느 쪽이 이기는지가 쓴 차례에 달린다).
pub fn place_ordinal(name: &str) -> Option<u32> {
    if name == "gui-window.json" {
        return Some(0);
    }
    let digits = name.strip_prefix("gui-window-")?.strip_suffix(".json")?;
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) || digits.starts_with('0') {
        return None;
    }
    digits.parse().ok()
}

#[cfg(test)]
#[path = "multi_window_tests.rs"]
mod tests;

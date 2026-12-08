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
//! # 새 창의 접속 ([`on_arrival`] · S5)
//!
//! 새 창의 접속은 UI 스레드 밖에서 돌고, 창은 접속이 끝난 뒤에 선다. 끝났을 때 무엇을 할지는
//! [`on_arrival`] 의 표 하나다 — 실패 글은 첫 창과 같은 [`attach_failed`] 다.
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

/// 새 창의 접속이 끝났을 때 무엇을 하나 (pytmux-794 S5).
///
/// 새 창의 접속(`proto::boot::connect_or_start_at` — 서버가 없으면 띄우기까지 한다)은 **UI 스레드
/// 밖에서** 돈다. 종전에는 그 자리에서 동기로 붙어, 서버가 느리거나 대답이 없으면 새 창을 여는
/// 동안 **모든 창**의 이벤트 루프가 멎었다(좀비 판정 `list` 왕복 · 서버 기동 대기 최대 30초).
/// 창은 접속이 끝난 **뒤에** 선다 — «접속 중» 인 창을 따로 두지 않으므로 새 화면 상태도 없다
/// (상호작용 계약 표 `interaction.rs` 에 실을 줄이 생기지 않는다).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Arrival {
    /// 붙었다 — 창을 세운다(같은 세션의 새 탭).
    OpenWindow,
    /// 못 붙었다 — 창은 안 세우고, 새 창을 청한 창의 바닥 줄에 [`attach_failed`] 를 띄운다.
    /// 첫 창이 못 붙으면 창 없이 그 글을 보이고 끝나는 것(`main` 의 `Plan::AttachTo`)과 같은
    /// 규칙이다 — 빈 창·데모 창을 띄우면 «붙었다» 로 읽힌다. 앱은 안 끝낸다(다른 창이 살아 있다).
    TellRequester,
    /// 못 붙었는데 청한 창이 없다(맥 Dock «새 윈도우» · 그 사이 닫혔다) — 콘솔·로그로만 남긴다.
    TellConsole,
}

/// [`Arrival`] 판정 표 — `connected` 는 접속 성공, `requester_alive` 는 새 창을 청한 우리 창이
/// 아직 살아 있나.
///
/// | 접속 | 청한 창 | 답 |
/// |---|---|---|
/// | 성공 | (무관) | [`Arrival::OpenWindow`] — 청한 창이 그 사이 닫혔어도 사용자가 청한 창이다 |
/// | 실패 | 있음 | [`Arrival::TellRequester`] |
/// | 실패 | 없음 | [`Arrival::TellConsole`] |
pub fn on_arrival(connected: bool, requester_alive: bool) -> Arrival {
    match (connected, requester_alive) {
        (true, _) => Arrival::OpenWindow,
        (false, true) => Arrival::TellRequester,
        (false, false) => Arrival::TellConsole,
    }
}

/// 지목한 곳에 못 붙었을 때의 글 — 첫 창(`main` 의 `Plan::AttachTo`)과 새 창이 **같은 글**을 쓴다.
pub fn attach_failed(spec: &str, why: &str) -> String {
    format!("pytmux-gui: {spec} 에 붙지 못했습니다: {why}")
}

/// 새 창 조합키인가(pytmux-794 S4) — **맥 `Cmd+N`** · **모든 OS `Ctrl+Shift+N`**.
///
/// 판정은 이 한 곳이고, 창 이벤트를 받는 쪽(`gui` 의 `SessionView::keydown_action`)은 상류 키의
/// 칸을 옮겨 담아 묻기만 한다(계층 규칙 — 키 판정이 뷰에 흩어지면 갈라진다). `cmd` 는 맥의
/// `Cmd` 와 다른 OS 의 `Super` 를 함께 뜻한다(붙여넣기 `is_paste_chord` 와 같은 접기).
///
/// # 왜 `Ctrl+Shift+N` 이 맥에서도인가
///
/// 창 조합키 자(`session_view_key_grid_tests.rs`)는 격자 칸을 **모든 OS 에서 같게** 누른다 —
/// OS 마다 가로채는 칸이 다르면 갈림 대장의 한 줄이 한 OS 에서는 «더는 안 가로채진다» 로 운다.
/// 붙여넣기 별칭 `Ctrl+Shift+V` 가 맥에서도 붙여넣기인 것과 같은 판단이다. 맥의 주 입구는
/// `Cmd+N`(OS 관례 · Terminal.app·iTerm2 와 같다)이다.
///
/// # 고른 키가 비어 있었나 (2026-12-08 실측)
///
/// 정본 클라는 평소 모드에 `ctrl+shift+n` 도 `super+n` 도 안 건다(`clientio.py` 의 `ctrl+n` 은
/// emacs 스크롤 모드의 «아래로» 하나다). `base` 의 키 표(`BINDINGS`·`PREFIX_BINDINGS`)에도
/// 없다. 맥 `Cmd` 는 패널에 `Alt` 로 갔으므로(`cmd-as-alt`) `Cmd+N` 은 종전에 `ESC n` 이었다.
// DIVERGE(ctrl+shift+n): ⓒ OS 창 통합 — 정본은 단말이 준 `Ctrl+Shift+N` 을 패널에 `^N` 으로 보낸다
//   (레거시 단말). GUI 는 새 창으로 가로챈다 — 패널의 `^N` 은 `Ctrl+N` 으로 그대로 간다.
pub fn is_new_window_chord(key: &str, ctrl: bool, shift: bool, alt: bool, cmd: bool, mac: bool) -> bool {
    if !key.eq_ignore_ascii_case("n") || alt {
        return false;
    }
    (ctrl && shift && !cmd) || (mac && cmd && !ctrl && !shift)
}

#[cfg(test)]
#[path = "multi_window_tests.rs"]
mod tests;

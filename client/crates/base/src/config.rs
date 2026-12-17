//! 사용자 설정 — **파이썬 클라와 같은 파일을 읽는다**(패리티 G5, 사용자 결정 2026-07-28).
//!
//! # 왜 같은 파일인가
//!
//! 두 클라를 오가는 사람이 설정을 두 번 적지 않게 하려는 것이다. 값: **파일 형식이 파이썬
//! 클라의 사정에 묶인다** — 형식이 바뀌면 여기도 같이 고쳐야 한다. 그래서 형식을 넓게 읽지
//! 않고 **아는 것만** 읽는다(모르는 줄은 조용히 넘긴다 — 파이썬 클라가 쓰는 지시어를
//! 우리가 모른다고 그 파일을 못 읽는 것이 되면 안 된다).
//!
//! # 탐색 순서 (파이썬 `keymap.load_config` 와 같다)
//!
//! `$PYTMUX_CONFIG` → `$PYTMUX_HOME/config` → (`$XDG_CONFIG_HOME` **또는** `~/.config`)`/pytmux/config`
//! → `~/.pytmux.conf`. XDG 자리는 둘 중 **하나**다(정본 `xdg = … or ~/.config`). `$PYTMUX_HOME`
//! 이 서 있고 `<home>/config` 가 없으면 옛 첫 파일을 그 자리로 한 번 복사한다(정본
//! `_migrate_config_to_home` · [`ConfigEnv::migrate_to_home`]).
//!
//! 순서가 같아야 하는 이유: 다르면 **같은 상자에서 두 클라가 다른 설정으로 돈다**. 그건
//! "설정을 공유한다"는 결정의 목적을 정확히 뒤집는다.
//!
//! # 지금 읽는 것
//!
//! `set prefix <키>` 하나다. 나머지 지시어는 아직 이 클라가 할 수 있는 일이 아니라서
//! 안 읽는다 — 읽어 놓고 안 쓰면 "설정했는데 안 먹는다"가 된다(패리티 표가 그 목록을
//! 센다). 늘어나는 것은 G5 의 다음 조각이다.

use std::path::PathBuf;

use crate::keymap::{Action, EnumOpt, ServerOpt};
use crate::keys::{Key, Mods};
use crate::screens::Prompt;

/// `mouse-drag-copy` 의 값 셋(정본 `keymap.drag_copy_policy`).
///
/// 2026-08-31 에 on/off 둘에서 셋이 됐다(pytmux-422 · 사람의 결정 — 「설정으로 —
/// mouse-drag-copy 에 세 번째 값을 준다」). 왜 셋이 필요했나: 평드래그를 pytmux 가
/// 가져가는 규칙은 **claude 에 선택 기능이 없던 때**(2026-07-11) 세운 것인데, 지금
/// fullscreen claude 는 제 선택과 auto-copy 를 갖는다 — 그대로 두면 그 선택에 닿을
/// 길이 없고, 뒤집으면 「긁어 복사」라는 손버릇이 사라진다. 그래서 사람이 고른다.
///
/// | 값 | 평드래그 | Shift+드래그 |
/// | --- | --- | --- |
/// | `On`(기본) | pytmux 선택 → 클립보드 | 앱에 넘김 |
/// | `Off` | 앱에 넘김 | 앱에 넘김 |
/// | `Shift` | 앱에 넘김(마우스 앱일 때 · 아니면 선택) | pytmux 선택 → 클립보드 |
///
/// ⛔ **`bool` 로 되돌리지 마라** — 그러면 「앱에 넘기나」와 「뗄 때 복사하나」가 한 칸에
/// 얹혀 `Shift` 가 표현되지 않는다(그 둘은 `Shift` 에서 **서로 다른 답**이다).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DragCopy {
    /// 평드래그가 복사(정본 기본값).
    On,
    /// 복사 안 함 — 드래그는 늘 앱에게.
    Off,
    /// 평드래그는 앱에게, 복사는 Shift 로.
    Shift,
}

/// 설정 화면·자동완성이 내미는 값 낱말(정본 `keymap.DRAG_COPY_VALUES` 와 같은 순서).
pub const DRAG_COPY_VALUES: &[&str] = &["on", "off", "shift"];

/// `claude-edit-undo-key` 의 값 셋(정본 `keymap.CLAUDE_EDIT_UNDO_VALUES` 와 같은 순서 · pytmux-851).
/// `off` 말고는 Claude 프롬프트에서 실행 취소(`Ctrl+_`)로 번역할 키 이름이다.
pub const CLAUDE_EDIT_UNDO_VALUES: &[&str] = &["off", "ctrl+z"];

/// `claude-edit-undo-key` 정규화(정본 `keymap.claude_edit_undo_value`). ⚠ 모르는 값은 `off` —
/// 오타 하나로 Ctrl+Z 의 뜻이 바뀌면 안 된다.
pub fn claude_edit_undo_value(value: &str) -> String {
    let v = value.trim().to_ascii_lowercase().replace('-', "+");
    if CLAUDE_EDIT_UNDO_VALUES.contains(&v.as_str()) { v } else { "off".to_owned() }
}

/// `claude-edit-select` 의 값 셋(정본 `keymap.CLAUDE_EDIT_SELECT_VALUES` 와 같은 순서 · pytmux-853).
pub const CLAUDE_EDIT_SELECT_VALUES: &[&str] = &["off", "copy", "on"];

/// `claude-edit-ctrl-a` 의 값 셋(정본 `keymap.CLAUDE_EDIT_CTRL_A_VALUES` 와 같은 순서 · pytmux-853).
pub const CLAUDE_EDIT_CTRL_A_VALUES: &[&str] = &["line", "smart", "select-all"];

/// `claude-edit-select` 정규화(정본 `keymap.claude_edit_select_value`). ⚠ 모르는 값은 `off`.
pub fn claude_edit_select_value(value: &str) -> String {
    let v = value.trim().to_ascii_lowercase();
    if CLAUDE_EDIT_SELECT_VALUES.contains(&v.as_str()) { v } else { "off".to_owned() }
}

/// `claude-edit-ctrl-a` 정규화(정본 `keymap.claude_edit_ctrl_a_value`). ⚠ 모르는 값은 `line`
/// (= Ctrl+A 의 종전 뜻).
pub fn claude_edit_ctrl_a_value(value: &str) -> String {
    let v = value.trim().to_ascii_lowercase();
    if CLAUDE_EDIT_CTRL_A_VALUES.contains(&v.as_str()) { v } else { "line".to_owned() }
}

impl DragCopy {
    /// 설정 파일의 낱말 하나를 값으로. **모르는 값은 `Off`** — 정본이 `on|true|1|yes`
    /// 아닌 것을 전부 꺼짐으로 읽으므로 그 판정을 그대로 잇는다.
    pub fn parse(value: &str) -> Self {
        match value.trim().to_ascii_lowercase().as_str() {
            "shift" => Self::Shift,
            v if on_off(v) => Self::On,
            _ => Self::Off,
        }
    }

    /// 설정 파일에 적을 낱말(정본과 같은 철자).
    pub fn as_str(self) -> &'static str {
        match self {
            Self::On => "on",
            Self::Off => "off",
            Self::Shift => "shift",
        }
    }

    /// 뗄 때 **복사할까**. `Shift` 도 복사한다 — 바뀐 것은 «어느 드래그가» 선택이 되나다.
    pub fn copies(self) -> bool {
        self != Self::Off
    }

    /// 이 누름을 **앱에게 넘길까**(그 자리에 마우스를 켠 앱이 있다는 전제).
    pub fn press_to_app(self, shift: bool) -> bool {
        match self {
            Self::On => shift,
            Self::Off => true,
            Self::Shift => !shift,
        }
    }
}

/// 사용자 설정.
#[derive(Debug, Clone, PartialEq)]
pub struct Config {
    /// prefix 키(기본 `Ctrl+B` — tmux·파이썬 클라와 같다).
    pub prefix: (Key, Mods),
    /// 비활성 패널을 한 톤 옅게 그릴까(기본 켜짐 — 파이썬과 같다).
    ///
    /// 외곽선 없이도 **어느 패널이 내 키를 받는지** 알게 하는 값이다. 꺼 두면 테두리
    /// 색만으로 구분해야 하는데, 그건 테마에 따라 거의 안 보일 수 있다.
    pub inactive_dim: bool,
    /// 흐리게 하는 세기(0.0~0.8). 파이썬 기본값 0.18 과 같다.
    pub inactive_dim_ratio: f32,
    /// 마우스를 쓸까(기본 켜짐). 끄면 클릭·드래그·휠이 **패널로 그대로** 간다.
    pub mouse: bool,
    /// 평드래그를 놓으면 복사할까(기본 켜짐 · 값 셋은 [`DragCopy`]).
    pub mouse_drag_copy: DragCopy,
    /// 탭바를 **항상** 보일까(`always`), 탭이 둘 이상일 때만 보일까(`auto`).
    pub tab_bar_always: bool,
    /// 새 탭·분할이 시작할 자리(`current`/`home`/절대경로). 서버가 해석한다.
    pub default_path: String,
    /// `esc c` 가 새 탭에서 실행할 명령(파이썬 `claude-command`, 기본 `claude`).
    ///
    /// 실행 파일 이름을 코드에 박지 않는 이유: 경로·플래그가 사람마다 다르다. 비우면
    /// 그냥 셸 탭이 열린다 — 그 탭은 **언제나** 지금 패널의 디렉토리에서 뜬다
    /// (`default_path` 를 안 따른다 · pytmux-137).
    pub claude_command: String,
    /// 선택이 시작되기까지 움직여야 하는 칸 수(1~20, 파이썬 기본값 **3** —
    /// `pytmuxlib/client.py` · pytmux-577). 누른 자리에서의 거리는 정본처럼 **체비셰프**
    /// (`max(|dx|, |dy|)`)로 잰다(`SessionView::handle_mouse_drag`).
    ///
    /// 손이 떨려 한 칸 밀린 클릭이 선택으로 읽히는 것을 막는 값이다.
    pub mouse_drag_threshold: u16,
    /// 모호폭(East Asian Width = `A`) 글자를 두 칸으로 볼까(`auto`/`narrow`/`wide`).
    ///
    /// 파이썬 기본값은 `auto` — 우리는 `auto` 를 `narrow` 로 본다(그쪽도 환경 판정이
    /// 실패하면 narrow 다).
    pub ambiguous_width: String,
    /// 스크롤 모드의 손버릇(`vi`/`emacs`). 파이썬 기본값은 `vi` 다.
    pub mode_keys: String,
    /// 사용자가 `bind` 로 건 키들(패리티 G8j). **같은 표·같은 키는 한 줄**이다 — 뒤 줄이
    /// 앞 줄을 갈아 끼운다(정본 `keymap.load_config` 가 dict 에 담는 것과 같다 · pytmux-607).
    pub binds: Vec<Bind>,
    /// 설정 파일의 `bind` 줄이 낸 경고(정본 `cfg["warnings"]` · 같은 문구). 뷰가 기동 직후
    /// 한 번 띄운다 — 오타 키가 조용히 안 걸리는 바인딩으로 묻히지 않게(pytmux-607 ⑧).
    pub bind_warnings: Vec<String>,
    /// 붙여넣을 때 패널 테두리(박스드로잉) 글자를 뺄까(기본 켜짐).
    ///
    /// OS 네이티브 선택으로 긁으면 테두리 세로줄(`│`)이 같이 딸려 온다 — 그대로 붙이면
    /// 명령줄이 망가진다.
    pub strip_box_drawing: bool,
    /// 복사할 때 **앱이 접은 줄바꿈**을 되돌릴까(기본 켜짐 — 정본과 같다).
    ///
    /// 패널 안 프로그램은 자기 폭에 맞춰 문단을 접는다. 그 화면을 긁으면 접힌 자리마다
    /// 줄바꿈이 딸려 오는데, 붙여넣는 곳의 폭은 다르므로 그 줄바꿈은 뜻이 없다 —
    /// 오히려 문단을 조각낸다. 규칙은 `proto::unwrap`(정본 추출).
    pub copy_unwrap: bool,
    /// 패널 안 앱이 `OSC 52` 로 「이 글을 클립보드에 넣어라」 한 것을 이 클라의 OS
    /// 클립보드에 반영할까(tmux 의 `set-clipboard` 자리 · 기본 켜짐).
    ///
    /// 끄면 ssh 너머에서 도는 앱의 복사가 조용히 안 먹는다 — claude 의 fullscreen
    /// 렌더러가 광고하는 «auto-copy on select» 가 그 길 하나로만 나간다(pytmux-420 ①).
    /// 한 세션에 여럿이 붙어 있을 때 남의 복사가 내 클립보드를 덮는 것을 각자 끌 수
    /// 있어야 해서 **클라마다** 정한다.
    pub set_clipboard: bool,
    /// Claude 프롬프트 편집 키 번역(`claude-edit-keys` · 기본 켜짐 · pytmux-851).
    /// Claude 패널이 프롬프트 입력 상태일 때 Ctrl+←/→·Home/End·Ctrl+Backspace/Delete 를 Claude 가
    /// 문서로 약속한 키로 바꿔 보낸다(표 = `proto::claude_edit`).
    pub claude_edit_keys: bool,
    /// Claude 프롬프트의 실행 취소 키(`claude-edit-undo-key` · `off`|`ctrl+z` · 기본 `off`).
    /// [`CLAUDE_EDIT_UNDO_VALUES`] 의 낱말 그대로 든다.
    pub claude_edit_undo_key: String,
    /// Claude 프롬프트 직접 선택(`claude-edit-select` · `off`|`copy`|`on` · 기본 `on` · pytmux-853 · 861).
    /// Shift+이동키를 서버 엔진의 선택 걸음으로 보낸다(`proto::prompt_sel`). `copy` 는 고르고 복사만,
    /// `on` 은 지우기·바꾸기 합성(pytmux-855)까지 켠다.
    pub claude_edit_select: String,
    /// Claude 프롬프트의 Ctrl+A(`claude-edit-ctrl-a` · `line`|`smart`|`select-all` · 기본 `select-all` =
    /// 한 번에 프롬프트 전체 선택, 줄 처음은 Home).
    pub claude_edit_ctrl_a: String,
    /// 단말의 **대체 스크롤 모드**(DECSET 1007)를 끌까(기본 켜짐 = 끈다).
    ///
    /// # 왜 이 설정이 있나
    ///
    /// 일부 단말(iTerm2 · 일부 SSH 클라)은 대체 화면에서 **휠을 ↑/↓ 화살표로 바꿔**
    /// 보낸다. 그러면 우리는 진짜 휠 이벤트를 못 받고 화살표만 활성 패널로 새어,
    /// 증상은 "휠을 굴려도 스크롤백이 안 열린다"다. `ESC[?1007l` 로 그 모드를 끄면
    /// 단말이 SGR(1006) 휠 이벤트를 그대로 넘긴다.
    ///
    // DIVERGE(alt-scroll): 정본(TUI)만의 설정이다 — GUI 는 호스트 단말이 없고 winit 에서
    // 진짜 휠을 받는다. 그래도 설정 파일은 두 클라가 공유하므로(G5 결정 3) 값은 양쪽 다
    // 읽고 보이며, 설정 판은 그 줄에 「이 앱에서는 효과 없음」을 단다(`SETTING_NOTES` ·
    // pytmux-598·625 · 사람 결정 2026-11-12).
    pub alt_scroll: bool,
    /// 응답성 저하(빨간 외곽선) 판정 임계, 초(파이썬 `net_rtt_threshold`, 기본 0.4).
    ///
    /// 느린 원격 링크에서 늘 빨갛다면 올린다. 두 클라가 같은 설정 파일 줄
    /// `set net-rtt-threshold <초>` 를 읽는다(pytmux-535 — 종전에는 정본도 이 값을
    /// 아무 데서도 못 바꿨다). 0.05~10 으로 묶는다.
    pub net_rtt_threshold: f64,
    /// 창(또는 단말) 제목을 세션 상태로 갱신할까(파이썬 `set-titles`, 기본 꺼짐).
    ///
    /// 왜 기본이 꺼짐인가: 제목은 **바깥 것**이다. 탭 이름을 쓰는 단말 사용자에게 우리가
    /// 그 자리를 덮어쓰는 것은 놀라운 일이라, 파이썬도 옵트인으로 둔다.
    pub set_titles: bool,
    /// 창이 뒤에 있을 때 벨·Claude 턴 끝을 OS 알림으로 보낼까(pytmux-788, 기본 꺼짐 —
    /// 처음 쓰는 순간 OS 가 권한을 묻는 바깥 효과라 옵트인이다).
    pub desktop_notify: bool,
    /// 그 제목의 **형식 문자열**(파이썬 `set-titles-string`, 기본 `#S:#I:#W`).
    ///
    /// 토큰은 상태줄과 같은 것을 쓴다(`proto::status`) — 두 자리가 다른 문법을 쓰면
    /// 사용자가 한쪽에서 배운 것을 다른 쪽에서 못 쓴다.
    pub set_titles_string: String,
    /// 상태줄 왼쪽에 그릴 **형식 문자열**(`#S`·`%H:%M` 같은 토큰 — `proto::status`).
    ///
    /// 파이썬 기본값과 같다(`" "` — 왼쪽은 비워 두고 오른쪽에 몰아 적는다).
    pub status_left: String,
    /// 상태줄 오른쪽. 파이썬 기본값과 같다.
    pub status_right: String,
    /// 상태줄 배경색 이름. 빈 값이면 **테마 그대로**(파이썬의 `None`).
    pub status_bg: String,
    /// 상태줄 글자색 이름. 빈 값이면 테마 그대로.
    pub status_fg: String,
    /// 상태줄을 어디에 붙일까 — `bottom`(기본) · `top`.
    ///
    /// 파이썬과 같은 기본값이다. 우리 탭바는 **늘 위**라 `top` 은 탭바 **위**를 뜻한다.
    pub status_position: String,
    /// 원격 탭 제목을 **그릴 때** 얼마나 접을까 — `full`(기본) · `host` · `name`.
    ///
    /// ⚠ **이름 자체는 안 바꾼다**(§10-21ⓓ2). 그 문자열은 서버가 짓고
    /// (`serverremote.py`) `remote-detach` 의 인자이자 "`⇄` 와 첫 `:` 사이가 호스트"라는
    /// 계약이라, 값으로 쓰는 자리는 원래 이름 그대로다. 접는 것은 그리는 순간뿐이다.
    pub remote_title: String,
    /// 상태줄을 몇 초마다 다시 그릴까(1~60, 파이썬 기본값 15).
    ///
    /// 서버 메시지가 없어도 `%H:%M` 이 흘러야 하므로 이 주기가 필요하다.
    pub status_interval: u16,
    /// 사건이 생기면 자동으로 돌릴 명령들(`set-hook` · 패리티 G8u).
    ///
    /// 설정 파일의 `hook`/`set-hook` 줄을 그대로 담는다 — **모르는 이벤트 이름도**
    /// 버리지 않는다(기능이 자기 사건을 쓴다. `hooks` 모듈 문서 참조).
    pub hooks: crate::hooks::Hooks,
    /// 사용자 명령 별칭 — 설정 파일의 `alias <이름> <명령…>`(pytmux-573 · 정본 `cfg["aliases"]`).
    ///
    /// 푸는 자리는 명령 줄 실행기 한 곳이다([`crate::cmdline::run_line`] — 이름 해석 **앞**).
    pub aliases: crate::cmdline::Aliases,
    /// UI 언어(`lang ko|en` · 별칭 `language`). 빈 값이면 "안 정했다" — 시동이
    /// 환경 변수로 넘어간다([`crate::i18n::resolve`]). 파이썬과 **같은 파일·같은
    /// 키**라 두 클라가 설정을 공유한다(G5 결정).
    pub lang: String,
    /// 앱 **전체** 글자 크기 배율([`FONT_SCALE_LO`]~[`FONT_SCALE_HI`], 기본 1.0).
    ///
    /// # 왜 캔버스만이 아닌가 (제보 2026-08-02 §10-21ⓐ)
    ///
    /// 제보가 "패널 캔버스만이 아니라 **앱 전체**(탭바·상태줄·오버레이 포함)"라고
    /// 못박았다. 그래서 뷰는 이 값을 **글자를 만드는 두 자리**(`text`·`ui_text`)에
    /// 곱하고, 캔버스 줄도 같은 배율을 탄다.
    ///
    /// # GUI 만의 설정이다
    ///
    /// 정본(TUI)의 글자 크기는 **호스트 단말**이 정한다 — 우리가 건드릴 자리가 없다.
    /// 그래도 설정 파일은 두 클라가 공유하므로(G5 결정 3) 파이썬 쪽 파서가 모르는
    /// 줄로 조용히 넘긴다(`keymap.load_config` 의 if/elif 는 모르는 옵션을 버린다 —
    /// 확인함). 이 갈림은 `proto/tests/common/divergence.rs` 대장의 설정 축에 선언한다
    /// (`iv` 는 없는 장치다 · pytmux-626).
    pub font_scale: f32,
    /// 고정폭 글꼴 이름(빈 값 = 자동 — `mono_font::CANDIDATES` 의 첫 성공).
    ///
    /// # 왜 설정이 필요했나 (제보 2026-08-26 · `pytmux/pytmux-408`)
    ///
    /// 종전에는 코드에 박힌 후보 목록의 첫 성공을 **말없이** 썼다. 그래서 Windows 에서는
    /// 언제나 `Consolas` 였는데, 이 상자의 Windows Terminal 은 `fontFace` 를 안 적어
    /// 기본값 `Cascadia Mono` 로 돈다 — 같은 사람이 정본(TUI)과 GUI 에서 **다른 글자
    /// 모양**을 봤다. 후보 순서도 함께 고쳤지만(그쪽이 뿌리다) 상자마다 깔린 글꼴이
    /// 달라 목록만으로는 못 맞춘다.
    ///
    /// ★ 값의 어휘가 **상자마다 다르므로** 열거가 아니라 자유 입력이다(`cursor-color` 와
    /// 같은 자리). 적었는데 그 글꼴이 없으면 후보로 떨어지되 **조용히 넘어가지 않는다**
    /// (`mono_font::pick_preferred` 의 셋째 값).
    ///
    /// `font-scale` 과 같은 **GUI 전용 키**다 — 파이썬 파서가 모르는 줄로 넘긴다.
    /// 갈림은 `proto/tests/common/divergence.rs` 대장의 설정 축에 선언한다(pytmux-626).
    pub font_family: String,
    /// 한글·CJK 글자만 그리는 글꼴 이름(빈 값 = 자동 — 고정폭에 없으면 보조 글꼴 표).
    ///
    /// 「한글과 영문에 각기 다른 폰트를 설정할 수 있어야 한다」(2026-11-30 요청). 라틴은
    /// `font-family`(예: Cascadia Mono), 한글은 이것(예: D2Coding)이다. **칸 크기는 언제나
    /// 라틴 고정폭으로 잰다** — 이 글꼴의 글자는 그 격자의 두 칸에 못박혀 그려진다.
    /// `font-family` 와 같은 GUI 전용 · 자유 입력 키다(파이썬 파서가 모르는 줄로 넘긴다).
    pub font_family_cjk: String,
    /// 주 고정폭 글꼴의 OpenType feature 목록(설정 `font-features` · pytmux-792) — 원문.
    ///
    /// 해석은 [`crate::font_features::parse`] 한 곳이다(Ghostty/CSS 호환 구문 · 잘못된
    /// 항목은 버리되 말한다). **빈 값 = 셰이퍼 기본 = 지금 동작**(회귀 0). 여러 줄로 적으면
    /// 이어 붙인다(Ghostty 의 반복 키와 같은 뜻 — 뒤 항목이 이긴다).
    ///
    /// `font-family` 와 같은 GUI 전용 · 자유 입력 키다(파이썬 파서가 모르는 줄로 넘긴다).
    /// ⚠ S1 에서는 **설정 판에 안 싣는다** — 셰이퍼에 싣는 자리(cosmic-text 포크 패치)가
    /// 아직 없어서, 판에 올리면 «바꿔도 안 듣는» 줄이 된다. 그 패치와 함께 설정 표·라벨·
    /// 갈림 대장(ⓑ)에 오른다(pytmux-792 S2).
    pub font_features: String,
    /// 커서 아래 리가처 정책([`crate::font_features::DISABLE_LIGATURES`] 중 하나 · 기본 `cursor` ·
    /// pytmux-792 S3). 뜻과 기본값의 근거는 그 상수와 [`crate::font_features::run_shaping`] 표가 쥔다.
    /// `font-family` 와 같은 GUI 전용 줄이다(파이썬 파서가 모르는 줄로 넘긴다 · 갈림 ⓑ).
    pub disable_ligatures: String,
    /// 커서의 **모양**([`CURSOR_STYLES`] 중 하나 · 기본 `hollow`).
    ///
    /// # 왜 설정이 필요했나 (제보 2026-08-08 · `pytmux/pytmux-161`)
    ///
    /// 종전에는 외곽선 네모 하나로 **박혀** 있었다 — 모양도 색도 깜빡임도 고를 수
    /// 없었다. 정본 터미널 다수가 주는 선택지라 없으면 기능 격차다.
    ///
    /// # 왜 기본이 `block` 이 아닌가
    ///
    /// 다른 터미널의 기본은 채운 네모지만, **여기서 기본을 바꾸면 지금 쓰는 사람의
    /// 화면이 말없이 달라진다.** 이 이슈가 부탁한 것은 「고를 수 있게」이지 「기본을
    /// 바꿔라」가 아니므로 종전 모양을 기본으로 남기고 나머지를 옵트인으로 둔다.
    pub cursor_style: String,
    /// 캔버스 색 테마(기본 `default`). 내장 이름([`crate::color_theme::COLOR_THEMES`] · `auto`), Ghostty
    /// 테마 파일의 경로·이름, `light:X,dark:Y` 짝을 받는다(pytmux-889 · 풀이는
    /// [`crate::color_theme::ghostty::resolve`] 한 곳). 여기는 **적힌 그대로** 둔다.
    ///
    /// GUI 전용 줄이다(정본의 팔레트는 호스트 단말이 쥔다 — pytmux-786).
    pub theme: String,
    /// 16색 칸 덮어쓰기(`N=#rrggbb …` · 빈 값 = 테마 그대로 · pytmux-786 3조각).
    ///
    /// 문법·풀이는 [`crate::color_theme::parse_palette`] 한 곳이다. 여기는 **적힌 그대로** 둔다 —
    /// 설정 판이 사용자가 적은 글을 다시 보여야 하고, 못 읽은 조각은 거는 쪽이 알린다.
    pub palette: String,
    /// 캔버스 기본 전경·배경과 선택 배경(빈 값 = 테마 · 선택은 반전). 표기는 `cursor-color` 와
    /// 같다(`blue` · `brightblack` · `#rrggbb` — `proto::status::color`). 셋 다 GUI 만의 줄이다
    /// (정본의 팔레트는 호스트 단말이 쥔다 — `theme` 과 같은 근거).
    pub foreground_color: String,
    pub background_color: String,
    pub selection_color: String,
    /// 커서 **색**. 빈 값이면 테마(포커스색)다.
    ///
    /// 표기는 상태줄 색(`status-bg`·`status-fg`)과 **같은 것**을 쓴다(`blue` ·
    /// `brightblack` · `#rrggbb` — `proto::status::color`). 자리마다 다른 표기를 받으면
    /// 사용자가 한쪽에서 배운 것을 다른 쪽에서 못 쓴다.
    pub cursor_color: String,
    /// 커서가 **깜빡이나**(기본 꺼짐 — 종전 동작).
    pub cursor_blink: bool,
    /// macOS 보안 키보드 입력(`EnableSecureEventInput`) — 기본 꺼짐(pytmux-794).
    /// GUI 만의 줄이다(정본은 호스트 단말이 처리). 파이썬 파서는 모르는 줄로 넘긴다.
    pub secure_keyboard_entry: bool,
    /// 퀵 터미널 줄 넷(`quick-terminal-hotkey`·`-position`·`-size`·`-autohide` · pytmux-790).
    /// GUI 만의 줄이다 — 정본은 남의 단말 창 안의 앱이라 전역 핫키도 OS 창도 쥐지 않는다.
    /// 한 줄 풀이는 [`crate::quick_terminal::QuickSettings::apply`] 한 곳(퀵 프로세스의 기동
    /// 읽기와 같은 함수)이다.
    pub quick: crate::quick_terminal::QuickSettings,
    /// 깜빡임 반주기(밀리초 · [`CURSOR_BLINK_LO`]~[`CURSOR_BLINK_HI`], 기본 500).
    ///
    /// ⚠ **반주기다** — 이 시간마다 보임/안 보임이 뒤집힌다(한 바퀴는 그 두 배).
    /// 단말 관례(`cursor blink rate`)가 그쪽이고, 「500ms 커서」라고 하면 보통 초당
    /// 한 번 깜빡이는 것을 뜻한다.
    pub cursor_blink_ms: u16,
    /// 커서 선의 **두께**(픽셀 · [`CURSOR_THICKNESS_LO`]~[`CURSOR_THICKNESS_HI`], 기본 2).
    ///
    /// # 왜 「높이」가 아니라 「두께」인가 (`pytmux/pytmux-375` ⓑ)
    ///
    /// 제보의 낱말은 「높이」였다. 그런데 그 말이 가리키는 픽셀은 **모양마다 다른 변**이다 —
    /// `underline` 은 밑줄의 세로 두께, `bar` 는 세로선의 **가로** 두께, `hollow` 는 외곽선
    /// 굵기다. 「높이」로 이름 지으면 넷 중 하나(`bar`)에서 이름과 실제가 어긋난다.
    /// 셋을 한 낱말로 옳게 덮는 것은 **두께**뿐이라 그 이름으로 둔다.
    ///
    /// # 왜 모양마다 안 나누나
    ///
    /// [`crate::keymap`] 밖의 이야기지만 그 판단은 이미 GUI 안에 적혀 있었다 —
    /// `gui/src/splitter.rs::paint_cursor` 의 「굵기를 모양마다 안 나누는 이유」가
    /// 그것이다: *밑줄만 굵게·세로선만 얇게* 같은 손을 대면 「커서」가 모양마다 다른
    /// 무게로 보여, 모양을 바꾼 것이 아니라 **다른 것**으로 바뀐 것처럼 읽힌다.
    /// 그 규칙을 값으로 옮기는 것이지 뒤집는 것이 아니므로 **한 값 하나**다.
    ///
    /// ⚠ `block` 에는 **적용할 자리가 없다** — 채운 네모는 오버레이가 아니라 캔버스가
    /// 그 칸을 **반전**해 그리는 것이라(같은 자리의 주석) 반전에 두께를 줄 수 없다.
    /// 커서 판은 그 줄을 흐리게 두고 왜 그런지 적는다(`gui` 의 `render_cursor`).
    pub cursor_thickness: f32,
}

/// 커서 모양의 어휘. **첫 값이 기본**이다(종전 동작 = 외곽선 네모).
///
/// - `hollow` — 외곽선 네모. 글자를 하나도 안 가린다.
/// - `block` — 채운 네모. 그 칸을 **반전**해 그린다(글자는 배경색으로 남는다) —
///   덮어 칠하면 커서가 놓인 글자를 못 읽는데, 그건 "커서가 보여야 한다"의 답이 아니다.
/// - `underline` — 칸 아래 밑줄.
/// - `bar` — 칸 왼쪽 세로선.
///
/// 표를 한 곳에 두는 이유는 [`REMOTE_TITLES`] 와 같다 — 파싱하는 자리와 설정 화면이
/// 각자 어휘를 적으면 화면에 없는 값을 파일로는 넣을 수 있게 된다.
pub static CURSOR_STYLES: &[&str] = &["hollow", "block", "underline", "bar"];

/// 커서 판(`Screen::Cursor` · `pytmux/pytmux-375` ⓐ)이 **모으는 줄**과 그 차례.
///
/// # 왜 판이 따로 있나
///
/// 이 다섯에 닿는 길이 설정 화면의 「표시」 분류를 찾아 내려가는 것뿐이었다. 커서만
/// 만지려는 사람에게 먼 길이고, 무엇보다 **바꾸면서 결과를 못 본다** — 커서는 캔버스에
/// 있는데 설정 판이 그 위를 덮는다(제보 2026-08-23).
///
/// # 왜 키 이름이지 색인이 아닌가
///
/// [`SETTINGS`] 안의 자리는 그 표를 고칠 때마다 움직인다. 색인을 박아 두면 그 표에 줄
/// 하나를 끼우는 것만으로 이 판이 **말없이 다른 설정을 보이게** 된다. 이름으로 들면
/// 그때 나는 것은 잘못된 화면이 아니라 [`cursor_setting_row`] 의 `None` 이고, 그것은
/// 오라클이 잡는다(`the_cursor_panel_rows_all_exist`).
///
/// 차례는 **사람이 만지는 차례**다 — 모양을 고르고, 그 모양의 두께를 정하고, 색을 주고,
/// 깜빡임을 켠 다음에야 주기가 뜻을 갖는다.
pub static CURSOR_SETTINGS: &[&str] = &[
    "cursor-style",
    "cursor-thickness",
    "cursor-color",
    "cursor-blink",
    "cursor-blink-interval",
];

/// 커서 판의 `row` 번째 줄이 [`SETTINGS`] 의 몇 번째 줄인가.
///
/// 이 한 겹이 있어야 커서 판이 설정 화면과 **같은 집행 경로**(`setting_pick_dir` →
/// `SettingPick`)를 탄다. 판마다 값 고르는 코드를 새로 적으면 그 둘은 반드시 다르게
/// 낡는다 — 이 저장소가 이미 두 번 만든 갈라짐이다(`apply_setting_pick` 머리말).
#[must_use]
pub fn cursor_setting_row(row: usize) -> Option<usize> {
    let key = CURSOR_SETTINGS.get(row)?;
    SETTINGS.iter().position(|s| s.key == *key)
}

/// 커서 판의 `row` 번째 줄이 **지금 뜻이 있나**.
///
/// `block` 은 채운 네모라 캔버스가 그 칸을 **반전**해 그린다 — 반전에는 두께를 줄 자리가
/// 없다. 그 줄을 지우면 모양을 바꿀 때마다 판의 줄 수가 달라지고(그것이 pytmux-373 이
/// 신고한 바로 그 흔들림이다), 값을 몰래 죽이면 사용자는 **안 먹는 줄을 계속 누른다.**
/// 그래서 줄은 그대로 두고 **흐리게** 두며 왜 그런지 판이 말한다.
#[must_use]
pub fn cursor_row_applies(row: usize, style: &str) -> bool {
    CURSOR_SETTINGS.get(row) != Some(&"cursor-thickness") || style != "block"
}

/// 깜빡임 반주기의 아래·위 끝과 한 걸음(밀리초).
///
/// 아래를 100ms 로 막는 이유: 그보다 빠르면 깜빡임이 아니라 **떨림**이고, 광과민성이
/// 있는 사람에게 위험한 대역(3~55Hz)으로 들어간다. 위를 2초로 막는 이유는 반대다 —
/// 그보다 느리면 "깜빡이는 중"인지 "멈춘 것"인지 사람이 못 가른다.
pub const CURSOR_BLINK_LO: f32 = 100.;
pub const CURSOR_BLINK_HI: f32 = 2000.;
pub const CURSOR_BLINK_STEP: f32 = 100.;

/// 커서 선 두께의 아래·위 끝과 한 걸음(픽셀 · `pytmux/pytmux-375` ⓑ).
///
/// 아래를 1px 로 막는 이유: 0 은 「얇다」가 아니라 **안 보인다**이고, 그러면 커서를
/// 되돌릴 입구까지 화면에서 사라진다(`font-scale` 의 아래 끝과 같은 사정이다).
/// 위를 6px 로 막는 이유: 그보다 굵으면 `hollow` 의 네 변이 서로 만나 칸이 통째로
/// 칠해져 **그 칸의 글자를 못 읽는다** — 그건 `block` 이 반전으로 푸는 문제라
/// 여기서 흉내 내면 같은 그림을 두 길로 만드는 셈이다.
/// 걸음이 0.5 인 것은 이 값이 픽셀이라 한 걸음이 눈에 보여야 하고, 레티나에서
/// 반 픽셀이 실제로 갈리기 때문이다.
pub const CURSOR_THICKNESS_LO: f32 = 1.;
pub const CURSOR_THICKNESS_HI: f32 = 6.;
pub const CURSOR_THICKNESS_STEP: f32 = 0.5;

/// 글자 배율의 아래·위 끝과 한 걸음.
///
/// 끝을 두는 이유: 0 이하면 글자가 사라지고(창을 못 되돌린다), 너무 크면 격자가
/// 1×1 이 되어 서버에 그 크기를 보고한다 — 둘 다 **되돌릴 입구까지 같이 사라지는**
/// 자리다. 걸음이 0.1 인 것은 한 번 눌러 눈에 보이되 두세 번에 과하지 않은 폭이다.
pub const FONT_SCALE_LO: f32 = 0.5;
pub const FONT_SCALE_HI: f32 = 3.0;
pub const FONT_SCALE_STEP: f32 = 0.1;

/// 배율 한 걸음. **규칙의 주인은 core 다** — 뷰가 각자 더하면 두 자리에서 다르게
/// 잘리고(끝값·반올림), 그 어긋남은 설정 파일에 그대로 굳는다.
///
/// 끝에서는 **돌지 않고 멈춘다**. `Number` 설정 줄은 한 바퀴 도는데(키 하나로 조작하니까)
/// 이쪽은 키가 둘이라 돌 필요가 없고, 돌면 "한 번 더 키웠는데 갑자기 작아진다"가 된다.
#[must_use]
pub fn font_scale_step(now: f32, up: bool) -> f32 {
    let next = if up { now + FONT_SCALE_STEP } else { now - FONT_SCALE_STEP };
    // ★ 한 자리에서 접는다 — 값을 **격자 위에** 앉힌다.
    //
    // ⚠ 처음에는 "안 접으면 `1.0000001` 이 설정 파일에 적힌다"고 적었는데 **틀렸다**:
    //   파일은 `number_text` 가 `{:.2}` 로, 화면은 `{:.1}×` 로 적어서 둘 다 드리프트를
    //   가려 준다(실측: 열 걸음 뒤 `2.0000002`, 적히는 글자는 양쪽 다 `2.00`).
    //   접는 진짜 이유는 **가려 주는 것과 같은 값인 것은 다르다**는 것이다 — 배율은
    //   `==` 로 견주는 자리가 있고(끝에 닿았나 = 뷰가 "더 못 키운다"를 가르는 판정),
    //   격자를 벗어난 값은 그 판정을 조용히 흔든다. 오라클도 **정확 비교**로 잰다.
    let next = (next * 10.).round() / 10.;
    next.clamp(FONT_SCALE_LO, FONT_SCALE_HI)
}

impl Default for Config {
    fn default() -> Self {
        Self {
            prefix: (Key::Char('b'), Mods::CTRL),
            inactive_dim: true,
            inactive_dim_ratio: 0.18,
            mouse: true,
            mouse_drag_copy: DragCopy::On,
            tab_bar_always: true,
            default_path: "current".to_owned(),
            claude_command: "claude".to_owned(),
            strip_box_drawing: true,
            copy_unwrap: true,
            set_clipboard: true,
            claude_edit_keys: true,
            claude_edit_undo_key: "off".to_owned(),
            // 사용자 결정 2026-12-13(pytmux-861 — 12-12 에 copy 로 내렸다가 결함 942~950 수정·재측정 뒤 on 으로 다시 올렸다) —
            // 정본 스펙 `claude_prompt_sel.json` 의 기본과 같다(시험이 대조한다).
            claude_edit_select: "on".to_owned(),
            claude_edit_ctrl_a: "select-all".to_owned(),
            alt_scroll: true,
            net_rtt_threshold: 0.4,
            set_titles: false,
            desktop_notify: false,
            set_titles_string: "#S:#I:#W".to_owned(),
            binds: Vec::new(),
            bind_warnings: Vec::new(),
            mode_keys: "vi".to_owned(),
            status_left: " ".to_owned(),
            status_right: " #{pane_title}#h %H:%M %Y-%m-%d ".to_owned(),
            status_bg: String::new(),
            status_fg: String::new(),
            status_position: "bottom".to_owned(),
            remote_title: REMOTE_TITLES[0].to_owned(),
            status_interval: 15,
            mouse_drag_threshold: 3,
            ambiguous_width: "auto".to_owned(),
            hooks: crate::hooks::Hooks::default(),
            aliases: crate::cmdline::Aliases::default(),
            lang: String::new(),
            font_scale: 1.0,
            font_family: String::new(),
            font_family_cjk: String::new(),
            font_features: String::new(),
            disable_ligatures: crate::font_features::DISABLE_LIGATURES[0].to_owned(),
            cursor_style: CURSOR_STYLES[0].to_owned(),
            theme: crate::color_theme::COLOR_THEME_NAMES[0].to_owned(),
            palette: String::new(),
            foreground_color: String::new(),
            background_color: String::new(),
            selection_color: String::new(),
            cursor_color: String::new(),
            cursor_blink: false,
            secure_keyboard_entry: false,
            cursor_blink_ms: 500,
            cursor_thickness: 2.,
            quick: crate::quick_terminal::QuickSettings::default(),
        }
    }
}

/// 설정 **쓰기**를 다른 파일로 돌려놓는 자리(테스트 전용).
static WRITE_SINK: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();

/// 이 프로세스의 설정 쓰기를 `path` 로 돌린다. **테스트 전용**이고, 처음 한 번만 먹는다.
///
/// # 왜 필요했나 (2026-08-02 실측)
///
/// 액션 축 오라클(`gui` 의 `every_action_does_something_in_this_view`)은 **액션 전수**를
/// 뷰에 먹인다. 그 안에는 설정 파일을 고치는 것들이 섞여 있어(`ToggleInactiveDim` ·
/// `SetLang` · 새로 든 `FontScale`) `cargo test` 한 번이 **돌린 사람의 진짜 config 를
/// 고쳤다**. 토글은 티가 안 나지만 글자 배율은 다음 기동에 눈에 보인다.
///
/// # 왜 환경변수가 아닌가
///
/// `PYTMUX_CONFIG` 를 `set_var` 로 세우는 길은 이 저장소가 **금지**한 것이다 — 프로세스
/// 전역이라 형제 테스트와 경합한다(`config_tests.rs` 의 설정 축 측정이 그래서 파일을
/// 안 건드린다). `OnceLock` 은 먼저 부른 쪽이 이기고 그 뒤로 안 바뀌므로 경합이 없다.
///
/// 제품 경로에서는 아무도 안 부른다 → `get()` 이 늘 `None` 이라 동작이 종전과 같다.
pub fn redirect_writes(path: PathBuf) {
    let _ = WRITE_SINK.set(path);
}

impl Config {
    /// 설정 파일을 찾아 읽는다. 없으면 기본값이다(오류가 아니다).
    pub fn load() -> Self {
        Self::load_from(None)
    }

    /// `source-file <경로>` 의 읽기(pytmux-574) — 정본 `load_config(path)` 와 같은 규칙이다:
    /// 준 경로는 탐색 차례의 **맨 앞 후보**일 뿐이라, 그 파일이 없으면 **기본 탐색으로
    /// 떨어진다**(정본은 그때 아무 말도 안 한다). `~`·환경변수는 펴지 않는다 — 정본도
    /// `os.path.isfile(path)` 를 그대로 묻는다.
    pub fn load_from(explicit: Option<&str>) -> Self {
        match Self::path_from(explicit) {
            Some(path) => std::fs::read_to_string(path)
                .map(|text| Self::parse(&text))
                .unwrap_or_default(),
            None => Self::default(),
        }
    }

    /// 읽을 파일. 탐색 순서는 파이썬 클라와 같다.
    pub fn path() -> Option<PathBuf> {
        Self::path_from(None)
    }

    /// [`Config::path`] 앞에 **명시 경로** 하나를 세운 탐색(정본 `load_config(path)` 의 `candidates`).
    pub fn path_from(explicit: Option<&str>) -> Option<PathBuf> {
        ConfigEnv::from_env().find(explicit)
    }

    /// **쓸** 파일. 명시 경로가 없을 때 파이썬 `config_path_for_write` 와 같은 순서다.
    ///
    /// 읽기(`path`)와 다른 점: 하나도 없으면 `None` 이 아니라 **만들 자리**를 돌려준다
    /// (`$PYTMUX_HOME/config`, 없으면 XDG). 설정 화면에서 처음 값을 바꾸는 사람은
    /// 파일이 아직 없다 — 거기서 "파일이 없다"로 실패하면 설정을 영영 못 남긴다.
    pub fn path_for_write() -> PathBuf {
        // ★ 테스트가 세운 사물함이 **가장 먼저**다 — 아래를 보라(`redirect_writes`).
        if let Some(sink) = WRITE_SINK.get() {
            return sink.clone();
        }
        // ★ 정본 `config_path_for_write` 와 같다(pytmux-643 · 사람 결정 2026-11-13: 정본에 맞춘다) —
        //   `$PYTMUX_CONFIG` 도 **파일이 있을 때만** 후보다(읽기 후보와 같은 차례에서 첫 실재 파일).
        //   ⚠ 그래서 격리할 때는 `$PYTMUX_CONFIG` 가 가리키는 **파일을 먼저 만들어 둔다** — 없는 파일을
        //   가리키면 정본처럼 홈 설정(`$PYTMUX_HOME/config` → XDG)으로 간다(client/CLAUDE.md 의 레시피는
        //   빈 파일을 만든다). 종전 GUI 는 서 있으면 무조건 그 자리에 새 파일을 만들었다.
        ConfigEnv::from_env().write_path()
    }

    /// 설정 한 줄을 파일에 남긴다. 쓴 경로를 돌려준다.
    ///
    /// 임시 파일에 쓰고 옮긴다 — 도중에 죽어도 **반쯤 쓰인 config** 가 남지 않는다
    /// (반쯤 쓰인 파일은 다음 기동에 설정이 통째로 날아간 것처럼 보인다).
    pub fn write_option(key: &str, value: &str) -> std::io::Result<PathBuf> {
        let target = Self::path_for_write();
        let before = std::fs::read_to_string(&target).unwrap_or_default();
        let after = edit_option(&before, key, value);
        if let Some(parent) = target.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        // 원자 교체 — 임시 이름은 **프로세스마다 다르다**(L3: 세 클라가 같은 파일에
        // 쓴다. 같은 임시 이름을 나눠 쓰면 서로의 절반을 rename 할 수 있다).
        crate::atomicfile::write(&target, &after)?;
        Ok(target)
    }

    /// 파일 내용을 읽는다. **모르는 줄은 조용히 넘긴다.**
    pub fn parse(text: &str) -> Self {
        let mut config = Self::default();
        config.apply_text(text);
        config
    }

    /// 설정 줄들을 **이 값 위에** 먹인다 — 파일 읽기([`Config::parse`])와 런타임 `set` 한 줄
    /// (정본 `apply_option` · pytmux-649)이 같은 문법 한 벌을 지난다. 파일은 안 건드린다.
    pub fn apply_text(&mut self, text: &str) {
        let config = self;
        // ★ BOM 을 떼고 읽는다. 안 떼면 **첫 줄만** 조용히 사라진다 — `\u{feff}set` 은
        // `set` 이 아니라서 그 줄이 통째로 무시되고, 나머지 줄은 멀쩡히 먹으므로
        // 증상이 "이 설정 하나만 안 먹는다"가 된다.
        //
        // 가짜 위험이 아니다: Windows PowerShell 5.1 의 `Set-Content -Encoding utf8`·
        // `Out-File` 이 **기본으로 BOM 을 붙인다**. 2026-07-30 라이브에서 실제로 밟았다
        // (설정 파일을 그 명령으로 써 두고 "왜 안 먹지"를 한참 봤다). 이 저장소는 같은
        // 함정을 `.ps1` 쪽에서 이미 한 번 겪었다(docs/reports/README.md).
        let text = text.strip_prefix('\u{feff}').unwrap_or(text);
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let mut parts = line.split_whitespace();
            let Some(word) = parts.next() else { continue };
            // `bind <키> <명령>` · `bind -n <키> <명령>`(prefix 없이 바로).
            if word == "bind" {
                if let Some(bind) = Bind::parse(line) {
                    // 정본 경고와 같은 문구(`config bind: …` · `config bind -n: …`).
                    let mut words = line.split_whitespace().skip(1);
                    let first = words.next().unwrap_or_default();
                    let raw = if first == "-n" { words.next().unwrap_or_default() } else { first };
                    if let Some(warn) = bind_key_warning(raw) {
                        let table = if bind.after_prefix { "config bind" } else { "config bind -n" };
                        config.bind_warnings.push(format!("{table}: {warn}"));
                    }
                    put_bind(&mut config.binds, bind);
                }
                continue;
            }
            // `hook <이벤트> <명령>` · `set-hook <이벤트> <명령>` — 파이썬 `keymap.py`
            // 가 받는 두 철자 그대로다. 값에 공백이 드므로 위 `set` 과 같은 규칙으로
            // **줄의 나머지 전부**를 명령으로 삼는다.
            // `alias <이름> <명령…>` — 정본 `keymap.load_config` 와 같은 규칙(낱말이 셋 이상일
            // 때만 · 명령은 나머지 낱말을 공백 하나로 이은 것).
            if word == "alias" {
                let rest: Vec<&str> = parts.collect();
                if rest.len() >= 2 {
                    config.aliases.set(rest[0], &rest[1..].join(" "));
                }
                continue;
            }
            if word == "hook" || word == "set-hook" {
                if let Some(rest) = line.split_once(char::is_whitespace).map(|(_, r)| r)
                    && let Some(crate::hooks::SetHook::Set { event, command }) =
                        crate::hooks::parse_set_hook(rest)
                {
                    config.hooks.set(&event, &command);
                }
                continue;
            }
            if word != "set" {
                continue;
            }
            let Some(option) = parts.next() else { continue };
            // ★ 값은 **줄의 나머지 전부**다(파이썬 `" ".join(parts[2:])` 와 같다).
            //
            // 첫 낱말만 받으면 공백이 든 값이 잘린다 — `status-right` 의 기본 형식
            // (`#{pane_title}#h %H:%M %Y-%m-%d`)이 `#{pane_title}#h` 로 잘려 시각이
            // 통째로 사라진다. 이 결함은 상태줄이 생기기 전까지 드러나지 않았다
            // (그전 옵션은 전부 한 낱말짜리였다).
            let value: String = parts.collect::<Vec<_>>().join(" ");
            if value.is_empty() {
                continue;
            }
            let value = value.as_str();
            // `bind` 는 `set` 이 아니다 — 위에서 걸러졌으므로 여기서 다시 본다.
            // ★ 옵션 별칭(`tabbar` → `tab-bar`)을 **쓰기와 같은 표**로 접은 뒤 가른다(pytmux-600).
            //   종전에는 [`OPT_ALIASES`] 를 쓰기(`edit_option`)만 봐서 `set tabbar auto` 가
            //   읽기에서 조용히 무시됐다 — 정본 `keymap.load_config` 는 둘 다 받는다.
            match canonical_opt(option).as_str() {
                "prefix" => {
                    if let Some(prefix) = parse_key(value) {
                        config.prefix = prefix;
                    }
                }
                "inactive-dim" => config.inactive_dim = on_off(value),
                "mouse" => config.mouse = on_off(value),
                "mouse-drag-copy" => config.mouse_drag_copy = DragCopy::parse(value),
                // 파이썬은 `always`/`auto` 두 값이다. 모르는 값이면 기본값 그대로 —
                // 오타 하나 때문에 탭바가 사라지면 무엇이 잘못됐는지 알 수 없다.
                "tab-bar" => match value {
                    "always" => config.tab_bar_always = true,
                    "auto" => config.tab_bar_always = false,
                    _ => {}
                },
                "default-path" => config.default_path = value.to_owned(),
                "claude-command" => config.claude_command = value.to_owned(),
                // 형식 문자열은 **그대로 받는다** — 무엇이 유효한 토큰인지는 펼치는
                // 쪽(`proto::status`)이 알고, 모르는 `#x` 는 글자 그대로 남는다.
                "status-left" => config.status_left = value.to_owned(),
                "status-right" => config.status_right = value.to_owned(),
                "status-bg" => config.status_bg = value.to_owned(),
                "status-fg" => config.status_fg = value.to_owned(),
                "status-position" => {
                    if value == "top" || value == "bottom" {
                        config.status_position = value.to_owned();
                    }
                }
                // 모르는 값은 **버린다**(기본 `full` 로 남는다) — 이름을 잘못 접느니
                // 다 보이는 편이 낫다. 파이썬 `keymap._apply_set` 과 같은 판정이다.
                "remote-title" => {
                    if REMOTE_TITLES.contains(&value) {
                        config.remote_title = value.to_owned();
                    }
                }
                "status-interval" => {
                    if let Ok(n) = value.parse::<u16>() {
                        config.status_interval = n.clamp(1, 60);
                    }
                }
                "strip-box-drawing" => config.strip_box_drawing = on_off(value),
                "copy-unwrap" => config.copy_unwrap = on_off(value),
                "set-clipboard" => config.set_clipboard = on_off(value),
                "claude-edit-keys" => config.claude_edit_keys = on_off(value),
                "claude-edit-undo-key" => config.claude_edit_undo_key = claude_edit_undo_value(value),
                "claude-edit-select" => config.claude_edit_select = claude_edit_select_value(value),
                "claude-edit-ctrl-a" => config.claude_edit_ctrl_a = claude_edit_ctrl_a_value(value),
                "alt-scroll" => config.alt_scroll = on_off(value),
                // 못 읽는 값이면 기본 그대로(정본 `keymap.load_config` 와 같은 규칙).
                "net-rtt-threshold" => {
                    if let Ok(secs) = value.trim().parse::<f64>()
                        && secs.is_finite()
                    {
                        config.net_rtt_threshold = secs.clamp(0.05, 10.0);
                    }
                }
                "set-titles" => config.set_titles = on_off(value),
                "desktop-notify" => config.desktop_notify = on_off(value),
                // 빈 값도 뜻이 있다("제목을 비운다") — 되돌리기로 바꾸지 않는다.
                "set-titles-string" => config.set_titles_string = value.to_owned(),
                // 모르는 값이면 기본값 그대로 — 오타 하나로 스크롤 키가 사라지면
                // 무엇이 잘못됐는지 알 수 없다.
                "mouse-drag-threshold" => {
                    if let Ok(n) = value.parse::<u16>() {
                        config.mouse_drag_threshold = n.clamp(1, 20);
                    }
                }
                "ambiguous-width" => {
                    if matches!(value, "auto" | "narrow" | "wide") {
                        config.ambiguous_width = value.to_owned();
                    }
                }
                "mode-keys" => {
                    if value == "vi" || value == "emacs" {
                        config.mode_keys = value.to_owned();
                    }
                }
                // 두 철자를 받는 것은 `OPT_ALIASES` 와 같은 이유다 — 파이썬 클라가
                // 쓴 파일에 어느 쪽이 적혀 있을지 모른다. 모르는 값은 기본(빈 값 =
                // 환경 따라가기) 그대로 — 오타로 UI 언어가 굳으면 원인을 못 찾는다.
                "lang" | "language" => {
                    let lower = value.to_ascii_lowercase();
                    if crate::i18n::LOCALES.contains(&lower.as_str()) {
                        config.lang = lower;
                    }
                }
                // 범위를 벗어난 값은 **자른다**(파이썬과 같다) — 0.9 를 적었다고 설정
                // 파일을 통째로 못 읽는 것이 되면 안 된다.
                "inactive-dim-ratio" => {
                    if let Ok(ratio) = value.parse::<f32>() {
                        config.inactive_dim_ratio = ratio.clamp(0.0, 0.8);
                    }
                }
                "font-scale" => {
                    if let Ok(scale) = value.parse::<f32>() {
                        config.font_scale = scale.clamp(FONT_SCALE_LO, FONT_SCALE_HI);
                    }
                }
                // 글꼴 이름은 **그대로 받는다** — 무엇이 이 상자에 있는지는 글꼴 캐시가
                // 알고, 없는 이름이면 후보로 떨어지며 그 사실을 말한다(`cursor-color` 와
                // 같은 규칙: 유효성은 푸는 쪽이 안다).
                "font-family" => config.font_family = value.trim().to_owned(),
                "font-family-cjk" => config.font_family_cjk = value.trim().to_owned(),
                // feature 목록은 **원문 그대로 이어 붙인다**(pytmux-792) — 해석과 «버린 항목
                // 알림» 은 거는 쪽(`font_features::parse`)이 한다. 반복 줄은 Ghostty 처럼 쌓인다.
                "font-features" => {
                    let value = value.trim();
                    if !value.is_empty() {
                        if !config.font_features.is_empty() {
                            config.font_features.push_str(", ");
                        }
                        config.font_features.push_str(value);
                    }
                }
                // 모르는 값은 버린다(기본 `cursor` 로 남는다 — `cursor-style` 과 같은 판정).
                "disable-ligatures" => {
                    if crate::font_features::DISABLE_LIGATURES.contains(&value.trim()) {
                        config.disable_ligatures = value.trim().to_owned();
                    }
                }
                // 모르는 모양은 **버린다**(기본 `hollow` 로 남는다) — 오타 하나로
                // 커서가 사라지면 무엇이 잘못됐는지 알 수 없다(`remote-title` 과 같은
                // 판정이다).
                // 테마는 **그대로 받는다**(pytmux-889) — 내장 이름이 아니면 Ghostty 테마 파일의 경로나
                // 이름이고, 그 파일이 있는지·읽히는지는 **거는 쪽**(`color_theme::ghostty::resolve`)이
                // 안다. 종전에는 모르는 이름을 여기서 조용히 버렸다 — 이제는 거는 때 못 찾으면 기본
                // 테마로 떨어지며 **알린다**(조용한 실패 없음).
                "theme" => config.theme = value.trim().to_owned(),
                "cursor-style" => {
                    if CURSOR_STYLES.contains(&value) {
                        config.cursor_style = value.to_owned();
                    }
                }
                // 색 이름은 **그대로 받는다** — 무엇이 유효한 이름인지는 푸는 쪽
                // (`proto::status::color`)이 알고, 모르는 이름이면 테마 그대로다
                // (`status-bg` 와 같은 규칙).
                "cursor-color" => config.cursor_color = value.to_owned(),
                // 캔버스 팔레트 넷(pytmux-786)도 **그대로 받는다** — 무엇이 유효한지는 거는 쪽
                // (`color_theme::parse_palette` · `proto::status::color`)이 알고, 못 읽은 것은
                // 테마 그대로 남는다(`cursor-color` 와 같은 규칙).
                "palette" => config.palette = value.trim().to_owned(),
                "foreground-color" => config.foreground_color = value.trim().to_owned(),
                "background-color" => config.background_color = value.trim().to_owned(),
                "selection-color" => config.selection_color = value.trim().to_owned(),
                "cursor-blink" => config.cursor_blink = on_off(value),
                "secure-keyboard-entry" => config.secure_keyboard_entry = on_off(value),
                // ⚠ `u16` 이 아니라 `u32` 로 읽고 **자른다**. `u16` 으로 읽으면
                //   `99999` 같은 값이 파싱에서 죽어 그 줄이 통째로 무시되는데, 그건
                //   "너무 큰 값"이 아니라 "안 적은 것"과 같은 결과라 사용자가 무엇이
                //   잘못됐는지 알 수 없다(범위 밖은 자른다 — 이 파일의 규칙).
                "cursor-blink-interval" => {
                    if let Ok(n) = value.parse::<u32>() {
                        config.cursor_blink_ms =
                            n.clamp(CURSOR_BLINK_LO as u32, CURSOR_BLINK_HI as u32) as u16;
                    }
                }
                // 범위 밖은 **자른다**(버리지 않는다) — `inactive-dim-ratio` 와 같은
                // 규칙이다. 못 읽는 글자면 그 줄만 무시하고 기본값이 남는다.
                "cursor-thickness" => {
                    if let Ok(px) = value.parse::<f32>() {
                        config.cursor_thickness =
                            px.clamp(CURSOR_THICKNESS_LO, CURSOR_THICKNESS_HI);
                    }
                }
                // 퀵 터미널 줄(pytmux-790) — 풀이는 `QuickSettings::apply` 한 곳이다(퀵 프로세스의
                // 기동 읽기와 같은 함수). 퀵 줄이 아니면 무동작 — 모르는 줄은 조용히 넘긴다.
                other => {
                    config.quick.apply(other, value);
                }
            }
        }
    }
}

/// 원격 탭 제목을 그릴 때 접는 정도 — 정본 `clientutil::REMOTE_TITLE_CHOICES` 와 같다.
///
/// 첫 값이 기본이다(`full` — 종전 그대로 다 보인다). 어휘가 갈리면 같은 설정 파일을
/// 두 클라가 다르게 읽으므로, 표를 한 곳에 두고 파싱·설정 표가 그것을 참조한다.
pub static REMOTE_TITLES: &[&str] = &["full", "host", "name"];

/// 설정 화면의 한 줄.
///
/// 파이썬 `clientutil.SETTINGS` 와 같은 모양(키·카테고리·적용 방법)이지만 **줄 수가 다르다**
/// — 저쪽은 34줄이고 여기는 지금 5줄이다. 못 바꾸는 것을 줄로 실으면 골랐을 때 아무 일도
/// 안 일어나고, 그건 "설정이 있는데 안 먹는다"로 읽힌다. 못 하는 것의 목록은 화면이 아니라
/// **패리티 표**가 센다(팔레트에서 이미 내린 같은 결정).
#[derive(Debug, Clone, Copy)]
pub struct Setting {
    /// 정규(하이픈) 옵션명 — 화면에 적히는 이름이자 설정 파일에 쓰는 키다.
    pub key: &'static str,
    /// 화면 묶음. 파이썬의 `SETTINGS_CATS` 와 같은 이름을 쓴다.
    pub cat: &'static str,
    pub kind: SettingKind,
}

/// 그 줄을 어떻게 바꾸나.
#[derive(Debug, Clone, Copy)]
pub enum SettingKind {
    /// 서버가 쥔 켜기/끄기 — 액션 하나로 뒤집는다. **영속은 서버가 한다**(opts.json).
    Toggle(Action),
    /// 한 줄 입력으로 받는 값. 받은 값은 **우리가 설정 파일에 쓴다**.
    Text(Prompt),
    /// **설정 파일**이 쥔, 값이 정해진 옵션 — `Enter` 가 다음 값으로 넘긴다.
    ConfigEnum(&'static [&'static str]),
    /// 설정 파일이 쥔 숫자 — `Enter`/`→` 가 `step` 만큼 올리고 `←` 가 내린다.
    /// **양끝에서 멈춘다**(정본 `_cycle` 과 같다 · pytmux-622 · [`number_step`]).
    Number { lo: f32, hi: f32, step: f32 },
    /// 값이 없고 **다른 화면을 여는** 줄(파이썬의 `link` 타입).
    Link(Action),
    /// 값이 셋 중 하나인 서버 옵션 — `Enter` 가 **다음 값으로** 넘긴다.
    ///
    /// 목록을 따로 안 띄우는 이유: 값이 둘·셋뿐이라 화면을 하나 더 세우는 것보다
    /// 그 자리에서 넘기는 편이 손이 덜 간다(파이썬 설정 화면도 `◀ ▶` 로 넘긴다).
    Enum(EnumOpt),
    /// **설정 파일**이 쥔 켜기/끄기. 우리가 뒤집고, 쓰고, 이번 판에 바로 적용한다.
    ///
    /// [`SettingKind::Toggle`] 과 갈리는 점: 저쪽은 서버가 값의 주인이라 명령만 보내고
    /// 화면은 서버 회신이 확정한다. 이쪽은 **우리가 주인**이다.
    ConfigToggle,
    /// UI 언어 줄. 값의 주인이 [`crate::i18n`](런타임 로케일 + `.lang` 영속)이라
    /// 다른 어느 kind 와도 다르다 — `Enter` 가 다음 로케일로 넘긴다(둘뿐이라 토글).
    Lang,
}

/// 화면에 지금 값을 적으려면 필요한 것들. 값의 출처가 둘(서버 상태·설정)이라 모아 받는다.
///
/// 서버 플래그를 `bool` 로 받는 이유: 그 타입(`StatusFlags`)은 proto 에 있고 이 크레이트는
/// proto 를 모른다(의존 0개 계약). 뷰가 풀어서 넘긴다.
/// `Default` 를 두는 이유: 설정 줄이 늘 때마다 **테스트의 리터럴 여섯 곳**이 같이 깨지는
/// 것을 막는다. 값이 뜻을 갖는 자리는 테스트가 그 필드만 적는다(`..Default::default()`).
#[derive(Debug, Clone)]
pub struct SettingValues {
    /// 비활성 패널 딤(설정 파일).
    pub inactive_dim: bool,
    /// 패널 테두리에 제목을 항상 보일까(서버 옵션).
    pub border_status: bool,
    pub single_border: bool,
    pub coalesce_repaints: bool,
    pub nest_auto_attach: bool,
    pub win_mouse_motion: bool,
    /// exit-empty 현재값(서버 옵션). 구버전 서버는 안 보낸다 — `None` 이면 `?` 다.
    pub exit_empty: Option<bool>,
    /// exit-bang 현재값(서버 옵션 · pytmux-801). 구버전 서버는 안 보낸다 — `None` 이면 `?` 다.
    pub exit_bang: Option<bool>,
    /// shell-integration 현재값(서버 옵션 · pytmux-791). 구버전 서버는 안 보낸다 — `None` 이면 `?` 다.
    pub shell_integration: Option<bool>,
    /// prompt-history-bar 현재값(서버 옵션 · pytmux-801). `None` 이면 `?` 다.
    pub prompt_history_bar: Option<bool>,
    /// namesync-auto 현재값(서버 옵션 · pytmux-801). `None` 이면 `?` 다.
    pub namesync_auto: Option<bool>,
    /// claude-restore 현재값(서버 옵션 · pytmux-974). `None` 이면 `?` 다.
    pub claude_restore: Option<bool>,
    /// VT 파서 백엔드(서버 옵션). 서버가 `status` 로 알려 준다.
    pub vt_parser: String,
    /// 공유 크기 규칙(서버 옵션).
    pub window_size: String,
    /// 스크롤백 행 수(서버 옵션 — 새 패널부터). 서버가 안 보내면 빈 문자열이다.
    pub history_limit: String,
    pub mouse: bool,
    pub mouse_drag_copy: DragCopy,
    pub tab_bar_always: bool,
    pub default_path: String,
    pub claude_command: String,
    pub strip_box_drawing: bool,
    /// 복사할 때 접힌 줄을 펼까(설정 파일).
    pub copy_unwrap: bool,
    /// 패널 앱의 OSC 52 를 OS 클립보드에 반영할까(설정 파일).
    pub set_clipboard: bool,
    /// Claude 프롬프트 편집 키 번역(설정 파일 · pytmux-851).
    pub claude_edit_keys: bool,
    /// Claude 프롬프트 실행 취소 키(설정 파일 · pytmux-851).
    pub claude_edit_undo_key: String,
    /// Claude 프롬프트 직접 선택(설정 파일 · pytmux-853).
    pub claude_edit_select: String,
    /// Claude 프롬프트의 Ctrl+A(설정 파일 · pytmux-853).
    pub claude_edit_ctrl_a: String,
    pub alt_scroll: bool,
    /// 창(또는 단말) 제목을 세션 상태로 갱신할까(파이썬 `set-titles`, 기본 꺼짐).
    ///
    /// 왜 기본이 꺼짐인가: 제목은 **바깥 것**이다. 탭 이름을 쓰는 단말 사용자에게 우리가
    /// 그 자리를 덮어쓰는 것은 놀라운 일이라, 파이썬도 옵트인으로 둔다.
    pub set_titles: bool,
    /// 창이 뒤에 있을 때 벨·Claude 턴 끝을 OS 알림으로 보낼까(pytmux-788, 기본 꺼짐 —
    /// 처음 쓰는 순간 OS 가 권한을 묻는 바깥 효과라 옵트인이다).
    pub desktop_notify: bool,
    /// 그 제목의 **형식 문자열**(파이썬 `set-titles-string`, 기본 `#S:#I:#W`).
    ///
    /// 토큰은 상태줄과 같은 것을 쓴다(`proto::status`) — 두 자리가 다른 문법을 쓰면
    /// 사용자가 한쪽에서 배운 것을 다른 쪽에서 못 쓴다.
    pub set_titles_string: String,
    pub inactive_dim_ratio: f32,
    /// 앱 전체 글자 배율(설정 파일 — GUI 만의 줄, §10-21ⓐ).
    pub font_scale: f32,
    /// 고정폭 글꼴 이름(설정 파일 — GUI 만의 줄, pytmux-408). 빈 값 = 자동.
    pub font_family: String,
    /// 한글·CJK 글꼴 이름(설정 파일 — GUI 만의 줄). 빈 값 = 자동.
    pub font_family_cjk: String,
    /// 커서 아래 리가처 정책(설정 파일 — GUI 만의 줄 · pytmux-792 S3).
    pub disable_ligatures: String,
    /// 커서 모양·두께·색·깜빡임(설정 파일 — GUI 만의 다섯,
    /// `pytmux/pytmux-161` + 두께는 `pytmux/pytmux-375`).
    pub cursor_style: String,
    /// 캔버스 색 테마(GUI 만의 줄 — pytmux-786).
    pub theme: String,
    /// 캔버스 팔레트 색별 덮어쓰기 넷(GUI 만의 줄 — pytmux-786 3조각).
    pub palette: String,
    pub foreground_color: String,
    pub background_color: String,
    pub selection_color: String,
    pub cursor_color: String,
    pub cursor_blink: bool,
    pub secure_keyboard_entry: bool,
    pub cursor_blink_ms: u16,
    pub cursor_thickness: f32,
    /// 퀵 터미널 줄(설정 파일 — GUI 만의 줄 · pytmux-790 S3). 판에 서는 것은 가장자리·크기·
    /// 자동 숨김 셋이고 핫키는 파일에만 적는다.
    pub quick: crate::quick_terminal::QuickSettings,
    pub mode_keys: String,
    pub mouse_drag_threshold: u16,
    pub ambiguous_width: String,
    pub status_left: String,
    pub status_right: String,
    pub status_bg: String,
    pub status_fg: String,
    pub status_position: String,
    /// 원격 탭 제목 표시 형식(§10-21ⓓ2) — 설정 파일이 쥔다.
    pub remote_title: String,
    pub status_interval: u16,
    pub sync: bool,
    pub monitor_activity: bool,
    pub monitor_bell: bool,
    pub auto_rename: bool,
    pub prefix: (Key, Mods),
}

impl Default for SettingValues {
    fn default() -> Self {
        Self {
            inactive_dim: false,
            border_status: false,
            single_border: false,
            coalesce_repaints: false,
            nest_auto_attach: false,
            win_mouse_motion: false,
            exit_empty: None,
            exit_bang: None,
            shell_integration: None,
            prompt_history_bar: None,
            namesync_auto: None,
            claude_restore: None,
            vt_parser: String::new(),
            window_size: String::new(),
            history_limit: String::new(),
            mouse: false,
            mouse_drag_copy: DragCopy::Off,
            tab_bar_always: false,
            default_path: String::new(),
            claude_command: String::new(),
            strip_box_drawing: false,
            copy_unwrap: false,
            set_clipboard: false,
            claude_edit_keys: false,
            claude_edit_undo_key: String::new(),
            claude_edit_select: String::new(),
            claude_edit_ctrl_a: String::new(),
            alt_scroll: false,
            set_titles: false,
            desktop_notify: false,
            set_titles_string: String::new(),
            inactive_dim_ratio: 0.0,
            font_scale: 1.0,
            font_family: String::new(),
            font_family_cjk: String::new(),
            disable_ligatures: crate::font_features::DISABLE_LIGATURES[0].to_owned(),
            // 모양은 **빈 값으로 두지 않는다** — 설정 화면의 값 칸이 비면 `?` 로 보이고,
            // 그건 "모르는 값"과 구분되지 않는다(`Config::default` 와 같은 기본값).
            cursor_style: CURSOR_STYLES[0].to_owned(),
            theme: crate::color_theme::COLOR_THEME_NAMES[0].to_owned(),
            palette: String::new(),
            foreground_color: String::new(),
            background_color: String::new(),
            selection_color: String::new(),
            cursor_color: String::new(),
            cursor_blink: false,
            secure_keyboard_entry: false,
            cursor_blink_ms: 500,
            cursor_thickness: 2.,
            quick: crate::quick_terminal::QuickSettings::default(),
            mode_keys: String::new(),
            mouse_drag_threshold: 3,
            ambiguous_width: String::new(),
            status_left: String::new(),
            status_right: String::new(),
            status_bg: String::new(),
            status_fg: String::new(),
            status_position: String::new(),
            remote_title: String::new(),
            status_interval: 15,
            sync: false,
            monitor_activity: false,
            monitor_bell: false,
            auto_rename: false,
            // `Key` 에는 `Default` 가 없다(어느 글자가 기본인지는 키 표가 정할 일이
            // 아니다). 여기서는 이 클라의 기본 prefix 를 못박는다.
            prefix: (Key::Char('b'), Mods::CTRL),
        }
    }
}

/// 설정 화면이 순회하는 목록. **설정 추가 = 여기 한 줄**(파이썬과 같은 구조).
///
/// **카테고리 순서로 늘어놓는다**(표시 → 입력 → 동작 → 상태줄 → 고급 → 키, 파이썬
/// `SETTINGS_CATS` 와 같다). 화면은 `cat` 이 바뀔 때 머리줄을 찍으므로, 섞여 있으면
/// 같은 카테고리 머리줄이 여러 번 나온다(2026-07-29 라이브 스크린샷이 그렇게 잡혔다).
pub const SETTINGS: &[Setting] = &[
    Setting {
        key: "inactive-dim",
        cat: "표시",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "inactive-dim-ratio",
        cat: "표시",
        kind: SettingKind::Number { lo: 0.0, hi: 0.8, step: 0.02 },
    },
    // ★ **GUI 만의 줄이다**(§10-21ⓐ) — 정본의 글자 크기는 호스트 단말이 정한다.
    //   설정 파일은 공유하지만 파이썬 파서가 모르는 옵션을 조용히 넘기므로 안전하다.
    Setting {
        key: "font-scale",
        cat: "표시",
        kind: SettingKind::Number {
            lo: FONT_SCALE_LO,
            hi: FONT_SCALE_HI,
            step: FONT_SCALE_STEP,
        },
    },
    // ★ 같은 부류의 GUI 전용 줄(pytmux-408). 값이 상자마다 다른 이름이라 **자유 입력**이다.
    Setting {
        key: "font-family",
        cat: "표시",
        kind: SettingKind::Text(Prompt::FontFamily),
    },
    // ★ 한글·CJK 만의 글꼴(2026-11-30 요청) — `font-family` 와 같은 부류 · 같은 자유 입력.
    Setting {
        key: "font-family-cjk",
        cat: "표시",
        kind: SettingKind::Text(Prompt::FontFamilyCjk),
    },
    // ★ GUI 만의 줄(pytmux-792 S3) — 커서 아래 리가처. 셰이핑은 호스트 단말의 몫이라 정본에
    //   짝이 없다(갈림 ⓑ — `proto/tests/common/divergence.rs`).
    Setting {
        key: "disable-ligatures",
        cat: "표시",
        kind: SettingKind::ConfigEnum(crate::font_features::DISABLE_LIGATURES),
    },
    // ★ **GUI 만의 넷이다**(`pytmux/pytmux-161`) — 정본의 커서는 **호스트 단말의
    //   하드웨어 커서**라 모양·색·깜빡임을 그 단말이 정한다(파이썬 클라는 자리만
    //   `app.cursor_position` 으로 옮긴다). `font-scale` 과 같은 부류라, 갈림은
    //   `proto/tests/common/divergence.rs` 대장의 설정 축에 사유와 함께 선언한다(pytmux-626).
    // ★ **GUI 만의 줄**(pytmux-786) — 캔버스 16색·기본 전경/배경의 내장 테마. 정본의 팔레트는
    //   호스트 단말이 쥔다. 갈림은 divergence.rs 설정 축(ⓑ).
    Setting {
        key: "theme",
        cat: "표시",
        kind: SettingKind::ConfigEnum(crate::color_theme::COLOR_THEME_NAMES),
    },
    // ★ 테마 위에 한 칸씩 얹는 넷(pytmux-786 3조각) — 같은 GUI 전용 부류 · 자유 입력.
    Setting {
        key: "palette",
        cat: "표시",
        kind: SettingKind::Text(Prompt::Palette),
    },
    Setting {
        key: "foreground-color",
        cat: "표시",
        kind: SettingKind::Text(Prompt::ForegroundColor),
    },
    Setting {
        key: "background-color",
        cat: "표시",
        kind: SettingKind::Text(Prompt::BackgroundColor),
    },
    Setting {
        key: "selection-color",
        cat: "표시",
        kind: SettingKind::Text(Prompt::SelectionColor),
    },
    Setting {
        key: "cursor-style",
        cat: "표시",
        kind: SettingKind::ConfigEnum(CURSOR_STYLES),
    },
    // ★ **다섯째**(`pytmux/pytmux-375` ⓑ) — 제보의 「높이」다. 이름을 「두께」로 둔
    //   이유와 `block` 에 자리가 없는 사정은 [`Config::cursor_thickness`] 가 쥔다.
    Setting {
        key: "cursor-thickness",
        cat: "표시",
        kind: SettingKind::Number {
            lo: CURSOR_THICKNESS_LO,
            hi: CURSOR_THICKNESS_HI,
            step: CURSOR_THICKNESS_STEP,
        },
    },
    Setting {
        key: "cursor-color",
        cat: "표시",
        kind: SettingKind::Text(Prompt::CursorColor),
    },
    Setting {
        key: "cursor-blink",
        cat: "표시",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "cursor-blink-interval",
        cat: "표시",
        kind: SettingKind::Number {
            lo: CURSOR_BLINK_LO,
            hi: CURSOR_BLINK_HI,
            step: CURSOR_BLINK_STEP,
        },
    },
    Setting {
        key: "tab-bar",
        cat: "표시",
        kind: SettingKind::ConfigEnum(&["always", "auto"]),
    },
    Setting {
        key: "status-position",
        cat: "표시",
        kind: SettingKind::ConfigEnum(&["bottom", "top"]),
    },
    Setting {
        key: "single-border",
        cat: "표시",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::SingleBorder)),
    },
    Setting {
        key: "pane-border-status",
        cat: "표시",
        kind: SettingKind::Toggle(Action::ToggleBorderStatus),
    },
    // 파이썬 `SETTINGS` 의 `{"key": "language", "cat": "표시", "backend": "lang"}` 과
    // 같은 자리다. `ConfigEnum` 이 아닌 이유: 값의 주인이 설정 파일이 아니라
    // **런타임 로케일 + `.lang` 영속**이다(`i18n` 모듈 문서 — 영속이 설정 파일을 이긴다).
    // §10-21ⓓ2 — 원격은 이미 **색으로** 구분되므로 아이콘·호스트를 접을 수 있어야 한다.
    Setting {
        key: "remote-title",
        cat: "표시",
        kind: SettingKind::ConfigEnum(REMOTE_TITLES),
    },
    Setting {
        key: "language",
        cat: "표시",
        kind: SettingKind::Lang,
    },
    Setting {
        key: "mouse",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        // 값이 셋이라 토글이 아니다([`DragCopy`] · pytmux-422).
        key: "mouse-drag-copy",
        cat: "입력",
        kind: SettingKind::ConfigEnum(DRAG_COPY_VALUES),
    },
    Setting {
        key: "mouse-drag-threshold",
        cat: "입력",
        kind: SettingKind::Number { lo: 1.0, hi: 20.0, step: 1.0 },
    },
    Setting {
        key: "copy-unwrap",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "set-clipboard",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "mode-keys",
        cat: "입력",
        kind: SettingKind::ConfigEnum(&["vi", "emacs"]),
    },
    // 파이썬 `SETTINGS` 와 같은 범주·같은 이름이다(`{"key": "alt-scroll", "cat": "입력"}`).
    Setting {
        key: "alt-scroll",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "ambiguous-width",
        cat: "입력",
        kind: SettingKind::ConfigEnum(&["auto", "narrow", "wide"]),
    },
    Setting {
        key: "prefix",
        cat: "입력",
        kind: SettingKind::Text(Prompt::SetPrefix),
    },
    Setting {
        key: "strip-box-drawing",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    // Claude 프롬프트 편집 키 번역(pytmux-851 · 정본 SETTINGS 와 같은 자리·같은 차례).
    Setting {
        key: "claude-edit-keys",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "claude-edit-undo-key",
        cat: "입력",
        kind: SettingKind::ConfigEnum(CLAUDE_EDIT_UNDO_VALUES),
    },
    // Claude 프롬프트 직접 선택(pytmux-853 · 정본 SETTINGS 와 같은 자리·같은 차례).
    Setting {
        key: "claude-edit-select",
        cat: "입력",
        kind: SettingKind::ConfigEnum(CLAUDE_EDIT_SELECT_VALUES),
    },
    Setting {
        key: "claude-edit-ctrl-a",
        cat: "입력",
        kind: SettingKind::ConfigEnum(CLAUDE_EDIT_CTRL_A_VALUES),
    },
    // ★ GUI 만의 줄(pytmux-794) — macOS 보안 키보드 입력. 다른 OS 에서는 값만 남고 효과 없음.
    Setting {
        key: "secure-keyboard-entry",
        cat: "입력",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "default-path",
        cat: "동작",
        kind: SettingKind::Text(Prompt::DefaultPath),
    },
    // 파이썬 `SETTINGS` 에서도 `default-path` 바로 다음이다 — 둘 다 「새 탭이 어디서
    // 무엇으로 뜨나」라 같은 자리에 있어야 눈이 함께 찾는다.
    Setting {
        key: "claude-command",
        cat: "동작",
        kind: SettingKind::Text(Prompt::ClaudeCommand),
    },
    // 파이썬 `SETTINGS` 의 `{"key": "set-titles", "cat": "동작"}` 과 같은 자리다.
    Setting {
        key: "set-titles",
        cat: "동작",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "desktop-notify",
        cat: "동작",
        kind: SettingKind::ConfigToggle,
    },
    Setting {
        key: "status-interval",
        cat: "동작",
        kind: SettingKind::Number { lo: 1.0, hi: 60.0, step: 1.0 },
    },
    Setting {
        key: "automatic-rename",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleAutoRename),
    },
    Setting {
        key: "monitor-activity",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleMonitorActivity),
    },
    // 정본 차례 그대로 `monitor-activity` 뒤 — §10-21ⓜ 의 예전 결정으로 감췄다가 사람 결정(2026-11-13 ·
    // pytmux-642)으로 다시 보인다.
    Setting {
        key: "monitor-bell",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleMonitorBell),
    },
    Setting {
        key: "synchronize-panes",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleSync),
    },
    Setting {
        key: "coalesce-repaints",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::CoalesceRepaints)),
    },
    Setting {
        key: "nest-auto-attach",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::NestAutoAttach)),
    },
    Setting {
        key: "exit-empty",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::ExitEmpty)),
    },
    Setting {
        key: "exit-bang",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::ExitBang)),
    },
    Setting {
        key: "shell-integration",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::ShellIntegration)),
    },
    Setting {
        key: "prompt-history-bar",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::PromptHistoryBar)),
    },
    Setting {
        key: "namesync-auto",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::NamesyncAuto)),
    },
    Setting {
        key: "claude-restore",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::ClaudeRestore)),
    },
    Setting {
        key: "win-mouse-motion",
        cat: "동작",
        kind: SettingKind::Toggle(Action::ToggleServerOption(ServerOpt::WinMouseMotion)),
    },
    Setting {
        key: "vt-parser",
        cat: "동작",
        kind: SettingKind::Enum(EnumOpt::VtParser),
    },
    Setting {
        key: "window-size",
        cat: "동작",
        kind: SettingKind::Enum(EnumOpt::WindowSize),
    },
    Setting {
        key: "history-limit",
        cat: "동작",
        kind: SettingKind::Enum(EnumOpt::HistoryLimit),
    },
    // ★ GUI 만의 줄 셋(pytmux-790 S3) — 퀵 터미널(`pytmux-gui --quick`)의 가장자리·크기·자동 숨김.
    // 퀵 창은 보일 때마다 파일을 다시 읽으므로 여기서 바꾼 값이 다음 핫키부터 먹는다.
    // 핫키(`quick-terminal-hotkey`)는 줄로 안 세운다 — 기동 때 한 번 OS 에 등록하는 값이다.
    Setting {
        key: crate::quick_terminal::KEY_POSITION,
        cat: "동작",
        kind: SettingKind::ConfigEnum(crate::quick_terminal::POSITIONS),
    },
    Setting {
        key: crate::quick_terminal::KEY_SIZE,
        cat: "동작",
        kind: SettingKind::Number {
            lo: crate::quick_terminal::SIZE_LO as f32,
            hi: crate::quick_terminal::SIZE_HI as f32,
            step: crate::quick_terminal::SIZE_STEP as f32,
        },
    },
    Setting {
        key: crate::quick_terminal::KEY_AUTOHIDE,
        cat: "동작",
        kind: SettingKind::ConfigToggle,
    },
    // 상태줄 — 파이썬 `SETTINGS` 의 「상태줄」 묶음과 같은 넷이다.
    Setting {
        key: "status-left",
        cat: "상태줄",
        kind: SettingKind::Text(Prompt::StatusLeft),
    },
    Setting {
        key: "status-right",
        cat: "상태줄",
        kind: SettingKind::Text(Prompt::StatusRight),
    },
    Setting {
        key: "status-bg",
        cat: "상태줄",
        kind: SettingKind::Text(Prompt::StatusBg),
    },
    Setting {
        key: "status-fg",
        cat: "상태줄",
        kind: SettingKind::Text(Prompt::StatusFg),
    },
    Setting {
        key: "list-keys",
        cat: "고급",
        kind: SettingKind::Link(Action::ShowKeys),
    },
];

/// 설정 화면 **왼쪽 세로 탭**의 순서 — 파이썬 `clientutil.SETTINGS_CATS` 에서 우리가
/// 실제로 가진 카테고리만 남긴 것이다(차례는 저쪽 그대로).
///
/// 왜 `SETTINGS` 를 훑어 만들지 않나: 그러면 표의 줄 차례가 곧 탭 차례가 되어, 설정 한 줄을
/// 옮기는 것만으로 **탭이 재배열된다**. 정본에서 탭 순서는 표와 따로 선언된 것이라 여기서도
/// 따로 못박는다(`category_conformance.rs` 가 정본 순서의 부분수열임을 강제).
///
/// 이 표는 **코어 설정 표의 분류**뿐이다. 판의 사이드바는 그 뒤에 서버 표면 분류(`Claude`)와
/// 맨 끝 [`KEYS_CAT`] 을 잇는다 — 정본 `cat_order` 와 같은 차례(`Screens::settings_cats` ·
/// `category_conformance` 가 정본과 **같음**을 잰다 · pytmux-592).
pub static SETTINGS_CATS: &[&str] = &["표시", "입력", "동작", "상태줄", "고급"];

/// 설정 판 맨 끝의 «키» 탭(정본 `SettingsScreen._build_keys_category` — 읽기 전용 키
/// 레퍼런스). 줄은 `keymap::key_help_lines` 한 벌이다(`Screen::Keys` 와 같은 모델).
pub const KEYS_CAT: &str = "키";

/// 그 카테고리에 속한 설정들의 **표 안 자리**(`SETTINGS` 의 번호).
///
/// 번호를 돌려주는 이유는 팔레트 필터와 같다 — 화면은 묶어서 그리지만 고른 것을 실행하려면
/// 원래 표의 자리가 필요하다. 걸러진 목록을 따로 들고 다니면 그 둘이 어긋난다.
pub fn settings_in_cat(cat: &str) -> Vec<usize> {
    SETTINGS
        .iter()
        .enumerate()
        .filter(|(_, s)| s.cat == cat)
        .map(|(i, _)| i)
        .collect()
}

/// `row` 번째 설정이 속한 카테고리의 [`SETTINGS_CATS`] 안 번호(↑↓ 로 줄을 옮길 때 왼쪽
/// 탭이 따라오게 하는 값). 모르는 카테고리면 `None`.
pub fn settings_cat_of(row: usize) -> Option<usize> {
    let cat = SETTINGS.get(row)?.cat;
    SETTINGS_CATS.iter().position(|c| *c == cat)
}

/// 그 카테고리의 **첫 줄** 자리 — 왼쪽 탭을 클릭했을 때 뛸 곳(정본 `_cat_first`).
pub fn settings_cat_first(cat: &str) -> Option<usize> {
    SETTINGS.iter().position(|s| s.cat == cat)
}

/// `Tab`/`Shift+Tab` 으로 카테고리를 넘길 때 갈 줄(정본 설정 화면의 `Tab` 동선).
///
/// 끝에서 처음으로 **돈다** — 탭이 다섯뿐이라 막다른 끝을 두면 "Tab 이 안 먹는다"로
/// 읽힌다(탭 순환은 파이썬도 같다).
pub fn settings_cat_step(row: usize, forward: bool) -> usize {
    if SETTINGS_CATS.is_empty() {
        return row;
    }
    let now = settings_cat_of(row).unwrap_or(0);
    let len = SETTINGS_CATS.len();
    let next = if forward { (now + 1) % len } else { (now + len - 1) % len };
    settings_cat_first(SETTINGS_CATS[next]).unwrap_or(row)
}

/// 사이드바 탭의 **화면 이름**(정본 `setcat.<cat>` 의 ko 값).
///
/// ★ 분류 이름과 화면 이름이 **다른 자리가 있다**: 정본은 `입력` 탭을 `입력/키` 로,
/// `고급` 탭을 `고급/기능` 으로 적는다(그 탭에 무엇이 들었는지를 이름이 말한다).
/// 종전 우리는 분류 이름을 그대로 적었고, `t()` 가 ko 에서 항등이라 **한국어에서만**
/// 틀렸다 — en 은 `en_core.rs` 에 `Input/Keys`·`Advanced/Features` 가 있어 맞았다.
/// 게이트가 en 만 재서 셋을 다 통과했다(3차 대조 2026-08-01 에서 눈으로 걸렸다).
pub static SETTINGS_CAT_LABELS: &[(&str, &str)] = &[
    ("표시", "표시"),
    ("입력", "입력/키"),
    ("동작", "동작"),
    ("상태줄", "상태줄"),
    ("고급", "고급/기능"),
];

/// 왼쪽 탭에 적을 이름(로케일 적용). 파이썬 `setcat.<cat>` 과 같은 문맥 키를 쓴다 —
/// "동작"·"입력"은 다른 자리에서도 쓰이는 낱말이라 평문 키로 두면 남의 번역과 부딪힌다.
/// 서버가 낸 분류(`Claude`)도 여기로 온다 — 그래서 `&'static` 이 아니라 **빌린**
/// 이름을 돌려준다(런타임 값이라 정적 표에 없다).
pub fn settings_cat_label<'a>(cat: &'a str) -> &'a str {
    match SETTINGS_CAT_LABELS.iter().find(|(c, _)| *c == cat) {
        Some((_, ko)) => crate::i18n::tc("setcat", ko),
        // 표에 없는 분류는 이름 그대로다(정본 `t(..., default=cat)` 와 같은 degrade).
        None => crate::i18n::tc("setcat", cat),
    }
}

/// 설정 줄의 **사람 말 이름**(정본 `setting.<key>` 카탈로그와 같은 낱말).
///
/// 왜 옵션 키를 그대로 안 쓰나: 설정은 **이름을 모르는 사람**이 여는 화면이다.
/// `inactive-dim` 을 읽고 무엇인지 아는 사람은 이미 `set-option` 을 칠 줄 안다.
///
/// 표는 `scripts/gen_setting_labels.py` 가 정본에서 뜬 것과 **글자까지 같다**
/// (`setting_label_conformance.rs` 가 그것을 잰다). 셋만 우리가 지었다 —
/// `ambiguous-width`·`win-mouse-motion`·`window-size` 는 정본에 그 줄이 없다.
pub static SETTING_LABELS: &[(&str, &str)] = &[
    ("inactive-dim", "비활성 패널 흐리게"),
    ("pane-border-status", "패널 헤더 표시"),
    ("single-border", "단일 패널 테두리"),
    ("tab-bar", "탭 바 표시"),
    ("inactive-dim-ratio", "흐리게 세기"),
    // 정본에 이 줄이 없다(GUI 만의 설정) → `NO_CANON_LABEL` 에 사유와 함께 적어 뒀다.
    ("font-scale", "글자 크기 배율"),
    // 정본에 이 줄도 없다(GUI 만의 설정 · pytmux-408) → `NO_CANON_LABEL`.
    ("font-family", "고정폭 글꼴"),
    // 이것도 정본에 없다(GUI 만의 설정 — 한글·CJK 글꼴) → `NO_CANON_LABEL`.
    ("font-family-cjk", "한글·CJK 글꼴"),
    // 이것도 정본에 없다(GUI 만의 설정 · pytmux-792 S3) → `NO_CANON_LABEL`.
    ("disable-ligatures", "리가처 끄기"),
    // 정본에 짝이 있을 수 없는 넷(호스트 단말이 커서를 그린다) → `NO_CANON_LABEL`.
    // 정본에 짝이 없다(GUI 만의 설정 · pytmux-786) → `NO_CANON_LABEL`.
    ("theme", "색 테마"),
    // 같은 부류(pytmux-786 3조각) → `NO_CANON_LABEL`.
    ("palette", "16색 덮어쓰기"),
    ("foreground-color", "기본 글자색"),
    ("background-color", "기본 배경색"),
    ("selection-color", "선택 배경색"),
    ("cursor-style", "커서 모양"),
    ("cursor-thickness", "커서 두께(px)"),
    ("cursor-color", "커서 색"),
    ("cursor-blink", "커서 깜빡임"),
    ("secure-keyboard-entry", "보안 키보드 입력(macOS)"),
    ("cursor-blink-interval", "커서 깜빡임 주기(ms)"),
    ("status-position", "상태줄 위치"),
    ("remote-title", "원격 탭 제목"),
    ("language", "언어"),
    ("prefix", "prefix 키"),
    ("mouse", "마우스"),
    ("mouse-drag-copy", "드래그 복사(외곽선 없이)"),
    ("mouse-drag-threshold", "드래그 인정 최소 이동(칸)"),
    ("ambiguous-width", "모호폭 문자 처리"),
    ("copy-unwrap", "복사 시 접힌 줄 펴기"),
    ("set-clipboard", "앱의 복사를 클립보드에(OSC 52)"),
    ("mode-keys", "복사 모드 키"),
    ("strip-box-drawing", "붙여넣기 테두리 제거"),
    ("claude-edit-keys", "Claude 프롬프트 편집 키 번역"),
    ("claude-edit-undo-key", "Claude 프롬프트 실행 취소 키"),
    ("claude-edit-select", "Claude 프롬프트 Shift 선택"),
    ("claude-edit-ctrl-a", "Claude 프롬프트 Ctrl+A"),
    ("alt-scroll", "휠 스크롤백(1007)"),
    ("set-titles", "터미널 제목 설정"),
    ("desktop-notify", "OS 알림(벨·Claude 턴 끝)"),
    ("coalesce-repaints", "리페인트 합치기"),
    ("nest-auto-attach", "중첩 자동 승격"),
    ("win-mouse-motion", "Windows 마우스 이동 추적"),
    ("exit-empty", "세션 0개 시 종료"),
    ("exit-bang", "Claude exit! 로 탭 닫기"),
    ("shell-integration", "셸 통합 자동 주입"),
    ("prompt-history-bar", "Claude 최근 프롬프트 고정 바"),
    ("namesync-auto", "Claude 이름 자동 통일(namesync)"),
    ("claude-restore", "재시작 뒤 Claude 세션 자동 리줌"),
    ("default-path", "새 패널 시작 경로"),
    ("claude-command", "Claude 탭 실행 명령(esc c)"),
    ("status-interval", "상태줄 갱신 주기(초)"),
    ("vt-parser", "VT 파서 백엔드"),
    ("window-size", "창 크기 규칙"),
    ("history-limit", "스크롤백 행 수(새 패널부터)"),
    // 정본에 줄 자체가 없다(GUI 만의 퀵 터미널 · pytmux-790) → `NO_CANON_LABEL`.
    ("quick-terminal-position", "퀵 터미널 위치"),
    ("quick-terminal-size", "퀵 터미널 크기(%)"),
    ("quick-terminal-autohide", "퀵 터미널 자동 숨김"),
    ("synchronize-panes", "입력 동기화"),
    ("monitor-activity", "활동 모니터"),
    ("monitor-bell", "벨 모니터"),
    ("automatic-rename", "탭 자동 이름"),
    ("status-left", "상태줄 왼쪽 포맷"),
    ("status-right", "상태줄 오른쪽 포맷"),
    ("status-bg", "상태줄 배경색"),
    ("status-fg", "상태줄 글자색"),
    ("list-keys", "키 바인딩 목록…"),
    // ── 서버가 낸 설정 줄의 이름(설계 Tier A · P2) ──────────────────────
    // 이 줄들은 코어 `i18n.py` 가 아니라 claude-code 기능이 `i18n.register` 로 넣는다
    // (생성기가 그래서 `plugins.load()` 를 부른다 — `gen_setting_labels.py` 머리말).
    // 줄 자체는 서버가 런타임에 부는 것이고(`plugin_surface.settings`), 여기 있는 것은
    // **그 줄의 사람 말**뿐이다. 표에 없는 키는 키 그대로 보인다(`setting_label`).
    // pytmux-882: 옛 «Claude 설정…»(`claude-settings` 팝업) 대신 그 팝업에서 남은 셋.
    ("claude-auto-yes", "auto 모드에서 yes/no 자동 «예»"),
    ("claude-auto-redraw", "Claude 화면 깨짐 자동 완화"),
    ("prompt-clear", "프롬프트 단위 클리어(활성 패널)"),
    // (링크 줄 `model`·`claude-token-log` 는 pytmux-884 에서 그 화면과 함께 걷었다.)
];

/// 설정 **값**의 사람 말(정본 `setval.<값>`). 표에 없는 값은 원값 그대로 보인다 —
/// `vi`·`pyte`·`native` 처럼 기술적인 값은 정본도 안 옮긴다(옮기면 오히려 못 찾는다).
pub static SETTING_VALUE_LABELS: &[(&str, &str)] = &[
    ("always", "항상"),
    ("auto", "자동"),
    ("bottom", "아래"),
    ("en", "English"),
    ("ko", "한국어"),
    // `quick-terminal-position` 의 옆 가장자리 둘(pytmux-790 S4) — 위·아래만 옮기고 좌우를
    // 원값으로 두면 한 줄 안에서 `위 · 아래 · left · right` 로 낱말이 섞였다.
    ("left", "왼쪽"),
    ("off", "꺼짐"),
    ("on", "켜짐"),
    ("right", "오른쪽"),
    // `mouse-drag-copy shift` — 평드래그는 앱에, 복사는 Shift 로(pytmux-422).
    ("shift", "Shift 로"),
    ("top", "위"),
];

/// `key` 줄의 화면 이름. 표에 없으면 키 그대로(정본 `t(..., default=key)` 와 같다).
///
/// 문맥 키(`tc`)를 쓰는 이유: `언어`·`마우스` 같은 짧은 낱말은 다른 화면에도 있어
/// 평문 키로 두면 남의 번역과 부딪힌다(정본이 `setting.` 네임스페이스를 쓰는 이유).
pub fn setting_label<'a>(key: &'a str) -> &'a str {
    match SETTING_LABELS.iter().find(|(k, _)| *k == key) {
        Some((_, ko)) => crate::i18n::tc("setting", ko),
        // 표에 없는 키는 **키 그대로** 보인다. 종전에는 `?` 로 떨어질 수 있었는데, 그건
        // 아무것도 안 알려 주면서 화면만 망가뜨린다 — 서버가 낸 새 설정이 그 자리다
        // (이름을 모르는 것은 낱말 표가 낡은 것이지 그 줄이 없는 것이 아니다).
        None => key,
    }
}

/// 값 하나의 화면 낱말(정본 `_vlabel`).
pub fn setting_value_label(value: &str) -> String {
    match SETTING_VALUE_LABELS.iter().find(|(v, _)| *v == value) {
        Some((_, ko)) => crate::i18n::tc("setval", ko).to_string(),
        None => value.to_string(),
    }
}

/// 한 설정 줄의 값을 **화면에 어떻게 펼칠까**(정본 `_val_display`).
///
/// 왜 문자열 하나로 안 두나: 종전 우리 화면은 지금 값만 적었다(`off`). 그러면 그 줄이
/// **무엇을 받는지**는 눌러 봐야 안다 — `tab-bar` 가 on/off 인지 always/auto 인지,
/// `window-size` 에 무엇이 있는지 화면 어디에도 없었다. 정본은 고를 수 있는 것을 전부
/// 늘어놓고 지금 값만 강조한다.
///
/// 뷰가 문자열을 받는 대신 이 형을 받는 이유는 늘 같다 — **강조는 색과 반전**이라
/// 글자에 안 담긴다. 담아서 넘기면 두 뷰가 각자 파싱하게 된다.
#[derive(Debug, Clone, PartialEq)]
pub enum ValueDisplay {
    /// 고를 수 있는 것 전부. `cur` 는 지금 값의 자리 — **모르면 `None`**(서버가 아직
    /// 안 알려 준 토글). 모르는 것을 아는 척하면 사용자가 그 값을 믿고 판단한다.
    Choices { labels: Vec<String>, cur: Option<usize> },
    /// 숫자 — 정본은 `‹ 0.20 ›` 처럼 양쪽 화살괄호로 "좌우로 바뀐다"를 알린다.
    Stepper(String),
    /// 자유 입력. `unset` 이면 아직 안 정한 것이라 화면에서 흐리게 적는다.
    Text { shown: String, unset: bool },
    /// 값이 없고 다른 화면을 여는 줄.
    Link(&'static str),
}

/// 설정 줄 끝에 붙는 **흐린 꼬리말** — 정본 `SettingsScreen._row_text` 의
/// `(재시작 시 발효)` 와 같은 자리(pytmux-625).
///
/// `Setting` 에 칸을 더하지 않고 옆 표([`SETTING_NOTES`])로 두는 이유: 표가 40여 줄이라
/// 칸을 더하면 줄마다 손이 가고, 꼬리말이 붙는 줄은 둘뿐이다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SettingNote {
    /// 정본과 같다 — 서버를 다시 띄워야 먹는다(정본 `"restart": True`).
    Restart,
    /// 이 앱에서는 효과가 없다 — 값은 읽고 쓰지만(설정 파일을 정본과 공유한다) 이 클라에
    /// 소비처가 없다. 줄을 막지 않는다: 막으면 GUI 에서 정본의 값을 못 고친다.
    NoEffectHere,
}

/// 꼬리말이 붙는 줄. ⛔ `Restart` 집합은 정본 `restart: True` 키 집합과 같아야 한다 —
/// `setting_label_conformance::restart_notes_match_canon` 이 맞댄다.
pub static SETTING_NOTES: &[(&str, SettingNote)] = &[
    ("alt-scroll", SettingNote::NoEffectHere),
    ("vt-parser", SettingNote::Restart),
];

impl SettingNote {
    /// 화면 글(로케일 적용). 정본 `setting.restart` 와 같은 낱말이다.
    pub fn label(self) -> &'static str {
        crate::i18n::tc(
            "setting",
            match self {
                SettingNote::Restart => "재시작 시 발효",
                SettingNote::NoEffectHere => "이 앱에서는 효과 없음",
            },
        )
    }
}

/// 그 키의 꼬리말(없으면 `None`). 서버 표면 줄도 키로 물을 수 있다 — 표에 없으면 `None`.
pub fn setting_note(key: &str) -> Option<SettingNote> {
    SETTING_NOTES.iter().find(|(k, _)| *k == key).map(|(_, n)| *n)
}

impl Setting {
    /// 이 줄의 꼬리말([`SETTING_NOTES`]).
    pub fn note(&self) -> Option<SettingNote> {
        setting_note(self.key)
    }

    /// 화면에 적을 지금 값(파이썬 `setting_current` 와 같은 정규형 — `on`/`off`·`C-a`).
    pub fn value(&self, values: &SettingValues) -> String {
        // 서버가 아직 안 알려 준 값은 `?` — '모르는 것을 안다고 하면' 사용자가 그 값을
        // 믿고 판단한다.
        let text = self.value_inner(values);
        if text.is_empty() { "?".to_string() } else { text }
    }

    /// 고를 수 있는 값들(정규 철자). 고르는 줄이 아니면 `None`.
    ///
    /// `Toggle`/`ConfigToggle` 이 `on`/`off` 인 것은 정본 `_val_display` 의
    /// `["on", "off"] if t == "bool"` 과 같은 자리다.
    pub fn choices(&self) -> Option<&'static [&'static str]> {
        match self.kind {
            SettingKind::Toggle(_) | SettingKind::ConfigToggle => Some(&["on", "off"]),
            SettingKind::ConfigEnum(values) => Some(values),
            SettingKind::Enum(opt) => Some(opt.choices()),
            // 값의 주인은 런타임 로케일이지만, 고르는 줄이라는 점은 같다.
            SettingKind::Lang => Some(&["ko", "en"]),
            SettingKind::Number { .. } | SettingKind::Text(_) | SettingKind::Link(_) => None,
        }
    }

    /// 이 줄을 화면에 어떻게 펼칠까(정본 `_val_display`).
    pub fn display(&self, values: &SettingValues) -> ValueDisplay {
        let now = self.value_inner(values);
        if let Some(choices) = self.choices() {
            return ValueDisplay::Choices {
                labels: choices.iter().map(|c| setting_value_label(c)).collect(),
                cur: choices.iter().position(|c| *c == now),
            };
        }
        match self.kind {
            SettingKind::Link(_) => ValueDisplay::Link(crate::i18n::tc("setting", "열기")),
            SettingKind::Number { .. } => ValueDisplay::Stepper(if now.is_empty() {
                crate::i18n::tc("setting", "미상(서버)").to_string()
            } else {
                now
            }),
            _ => ValueDisplay::Text {
                unset: now.trim().is_empty(),
                shown: if now.trim().is_empty() {
                    format!("({})", crate::i18n::tc("setting", "미설정"))
                } else {
                    now
                },
            },
        }
    }

    fn value_inner(&self, values: &SettingValues) -> String {
        let on = |b: bool| if b { "on" } else { "off" }.to_string();
        match self.key {
            "prefix" => key_to_tmux(values.prefix),
            "inactive-dim" => on(values.inactive_dim),
            "pane-border-status" => on(values.border_status),
            "single-border" => on(values.single_border),
            "coalesce-repaints" => on(values.coalesce_repaints),
            "nest-auto-attach" => on(values.nest_auto_attach),
            "win-mouse-motion" => on(values.win_mouse_motion),
            // 서버가 status 에 싣는다(2026-07-30 서버 CL — 그 전 서버는 안 보내니
            // `None` → `?`. 파이썬 클라도 같은 날 같은 칸을 읽기 시작했다).
            "exit-empty" => match values.exit_empty {
                Some(b) => on(b),
                None => String::new(),
            },
            "exit-bang" => match values.exit_bang {
                Some(b) => on(b),
                None => String::new(),
            },
            "shell-integration" => match values.shell_integration {
                Some(b) => on(b),
                None => String::new(),
            },
            "prompt-history-bar" => match values.prompt_history_bar {
                Some(b) => on(b),
                None => String::new(),
            },
            "namesync-auto" => match values.namesync_auto {
                Some(b) => on(b),
                None => String::new(),
            },
            "claude-restore" => match values.claude_restore {
                Some(b) => on(b),
                None => String::new(),
            },
            // 서버가 `status` 로 알려 주는 값 그대로. 아직 못 받았으면 빈 문자열이라
            // 아래에서 `?` 가 된다.
            "mouse" => on(values.mouse),
            "mouse-drag-copy" => values.mouse_drag_copy.as_str().to_owned(),
            "tab-bar" => if values.tab_bar_always { "always" } else { "auto" }.to_string(),
            "default-path" => values.default_path.clone(),
            "claude-command" => values.claude_command.clone(),
            "strip-box-drawing" => on(values.strip_box_drawing),
            "copy-unwrap" => on(values.copy_unwrap),
            // ⚠ 이 줄이 없어 설정 판이 `?` 를 보였다(정본 = on) — pytmux-568 의 기본값 자가 잡았다.
            "set-clipboard" => on(values.set_clipboard),
            "claude-edit-keys" => on(values.claude_edit_keys),
            "claude-edit-undo-key" => values.claude_edit_undo_key.clone(),
            "claude-edit-select" => values.claude_edit_select.clone(),
            "claude-edit-ctrl-a" => values.claude_edit_ctrl_a.clone(),
            "alt-scroll" => on(values.alt_scroll),
            "set-titles" => on(values.set_titles),
            "desktop-notify" => on(values.desktop_notify),
            "mode-keys" => values.mode_keys.clone(),
            "status-left" => values.status_left.clone(),
            "status-right" => values.status_right.clone(),
            // 빈 값은 "안 정했다" = 테마 그대로다. `?` 로 두면 모르는 값처럼 보인다.
            "status-bg" => theme_or(&values.status_bg),
            "status-fg" => theme_or(&values.status_fg),
            "status-position" => values.status_position.clone(),
            "remote-title" => values.remote_title.clone(),
            "status-interval" => values.status_interval.to_string(),
            "ambiguous-width" => values.ambiguous_width.clone(),
            "mouse-drag-threshold" => values.mouse_drag_threshold.to_string(),
            "inactive-dim-ratio" => format!("{:.2}", values.inactive_dim_ratio),
            // 배율은 한 자리면 충분하다(걸음이 0.1) — `1.00` 은 자릿수만 늘어 읽기 나쁘다.
            "font-scale" => format!("{:.1}×", values.font_scale),
            // 빈 값은 "안 정했다" = 후보에서 자동으로 고른다(`cursor-color` 와 같은 결).
            "font-family" => auto_or(&values.font_family),
            "font-family-cjk" => auto_or(&values.font_family_cjk),
            "disable-ligatures" => values.disable_ligatures.clone(),
            "theme" => values.theme.clone(),
            "palette" => theme_or(&values.palette),
            "foreground-color" => theme_or(&values.foreground_color),
            "background-color" => theme_or(&values.background_color),
            // 선택의 빈 값은 「테마」가 아니라 **반전**이다 — 그 말을 그대로 보인다.
            "selection-color" => {
                if values.selection_color.trim().is_empty() {
                    crate::i18n::t("(반전)").to_owned()
                } else {
                    values.selection_color.clone()
                }
            }
            "cursor-style" => values.cursor_style.clone(),
            // 빈 값은 "안 정했다" = 테마 그대로다(`status-bg` 와 같은 자리).
            "cursor-color" => theme_or(&values.cursor_color),
            "cursor-blink" => on(values.cursor_blink),
            "secure-keyboard-entry" => on(values.secure_keyboard_entry),
            "cursor-blink-interval" => values.cursor_blink_ms.to_string(),
            // 단위를 붙여도 된다 — 걸음은 `number_value` 가 날 값에서 뗀다(pytmux-393).
            // 여기 값이 화면 글자와 같은 형식이어야 할 이유는 이제 없다.
            "cursor-thickness" => format!("{:.1}", values.cursor_thickness),
            // 링크 줄은 값이 없다 — `…` 로 "여기서 다른 화면이 열린다"를 알린다.
            "list-keys" => "…".to_string(),
            // 값의 주인은 런타임 로케일이다 — 서버도 `SettingValues` 도 모른다.
            "language" => crate::i18n::locale().to_string(),
            "vt-parser" => values.vt_parser.clone(),
            "window-size" => values.window_size.clone(),
            "history-limit" => values.history_limit.clone(),
            crate::quick_terminal::KEY_POSITION => values.quick.position.as_str().to_owned(),
            // 단위를 붙여도 된다 — 걸음은 `number_value` 가 날 값에서 뗀다(pytmux-393).
            crate::quick_terminal::KEY_SIZE => format!("{}%", values.quick.size_pct),
            crate::quick_terminal::KEY_AUTOHIDE => on(values.quick.autohide),
            "synchronize-panes" => on(values.sync),
            "monitor-activity" => on(values.monitor_activity),
            "monitor-bell" => on(values.monitor_bell),
            "automatic-rename" => on(values.auto_rename),
            _ => String::new(),
        }
    }
}

/// 설정 화면에서 한 줄을 골랐을 때 뷰가 할 일.
///
/// 뷰가 `SETTINGS` 를 뒤져 직접 갈라도 되지만, 그러면 GUI 와 TUI 가 각자 갈라 **한쪽에서만
/// 안 먹는 설정**이 생긴다(이 저장소가 계층 게이트를 두는 이유와 같다).
#[derive(Debug, Clone)]
pub enum SettingPick {
    /// 이 액션을 평소 경로로 태운다(서버 토글).
    Act(Action),
    /// **설정 파일**의 이 옵션을 뒤집는다(뷰가 `flip_config` 를 부른다).
    Flip(&'static str),
    /// 설정 파일의 이 옵션을 **이 값으로** 놓는다.
    Set(&'static str, &'static str),
    /// 설정 파일의 이 숫자 옵션을 이 값으로 놓는다.
    SetNumber(&'static str, f32),
    /// 이 물음을 띄운다. 문자열은 **미리 채울 지금 값**이다.
    Ask(Prompt, String),
}

/// 서버 토글 줄을 **값을 단 액션**으로 — 정본 설정 판은 `_cycle` 이 다음 값을 골라
/// `apply_setting(desc, "on"|"off")` 로 **명시해** 보낸다. 종전 GUI 는 값 없는 토글(서버가 뒤집기)을
/// 보내, 둘이 붙어 있거나 status 가 늦으면 «끄려던 것이 켜졌다»(pytmux-568 이 잰 갈림).
///
/// 지금 값을 모르면(`?` — 구버전 서버의 exit-empty) 정본 `_cycle` 처럼 앞으로는 `on`, 뒤로는 `off` 다.
fn toggle_with_value(action: Action, current: &str, forward: bool) -> Action {
    let on = match current {
        "on" => false,
        "off" => true,
        _ => forward,
    };
    toggle_to(action, on)
}

/// 토글 액션 → 같은 옵션을 `on` 으로 정하는 액션. 값을 실을 짝이 없는 액션은 그대로 둔다.
fn toggle_to(action: Action, on: bool) -> Action {
    match action {
        Action::ToggleServerOption(opt) => Action::SetServerOption(opt, on),
        Action::ToggleAutoRename => Action::SetAutoRename(on),
        Action::ToggleMonitorActivity => Action::SetMonitor { bell: false, on },
        Action::ToggleMonitorBell => Action::SetMonitor { bell: true, on },
        Action::ToggleSync => Action::SetSync(on),
        Action::ToggleBorderStatus => Action::SetBorderStatus(on),
        other => other,
    }
}

/// 설정 화면의 `row` 번째 줄을 골랐다(`Enter` — 앞으로 돈다).
pub fn setting_pick(row: usize, values: &SettingValues) -> Option<SettingPick> {
    setting_pick_dir(row, values, true)
}

/// 같은 것을 **방향과 함께**(정본의 `←→ 값 변경`).
///
/// `forward = false` 가 필요한 자리는 선택지가 셋 이상인 줄이다 — 하나 지나쳤을 때
/// 앞으로 한 바퀴 더 도는 수밖에 없으면 그건 "값을 고른다"가 아니라 "값을 감는다"다.
/// 값이 하나뿐인 줄(토글·물음·링크)에서는 방향이 뜻이 없어 앞뒤가 같다.
pub fn setting_pick_dir(
    row: usize,
    values: &SettingValues,
    forward: bool,
) -> Option<SettingPick> {
    let setting = SETTINGS.get(row)?;
    Some(match setting.kind {
        SettingKind::Toggle(action) => {
            SettingPick::Act(toggle_with_value(action, &setting.value(values), forward))
        }
        SettingKind::Text(prompt) => SettingPick::Ask(prompt, setting.value(values)),
        SettingKind::ConfigToggle => SettingPick::Flip(setting.key),
        // 다음 값을 **여기서** 골라 뷰에 넘긴다 — 뷰가 목록을 순회하면 두 뷰가 갈린다.
        SettingKind::Link(action) => SettingPick::Act(action),
        SettingKind::Number { lo, hi, step } => {
            // ⛔ 화면 글자를 되읽지 않는다 — 단위가 붙으면 파싱이 죽고 값이 말없이
            //    아래 끝으로 떨어진다(`number_value` 머리말 · pytmux-393).
            let now = number_value(setting.key, values).unwrap_or(lo);
            SettingPick::SetNumber(setting.key, number_step(now, lo, hi, step, forward))
        }
        SettingKind::ConfigEnum(choices) => {
            let now = setting.value(values);
            let at = choices.iter().position(|c| *c == now).unwrap_or(usize::MAX);
            let len = choices.len();
            let to = if forward { at.wrapping_add(1) % len } else { at.wrapping_add(len - 1) % len };
            SettingPick::Set(setting.key, choices[to])
        }
        // 지금 값의 **다음**(또는 이전)으로 넘긴다.
        SettingKind::Enum(opt) => {
            SettingPick::Act(Action::SetEnum(opt, opt.step(&setting.value(values), forward)))
        }
        // 로케일은 둘뿐이라 "다음" = 반대쪽이다. 평소 경로(액션)를 태워야 팔레트의
        // `lang` 과 설정 화면이 같은 길로 끝난다.
        SettingKind::Lang => SettingPick::Act(Action::SetLang(
            if crate::i18n::locale() == "ko" { "en" } else { "ko" },
        )),
    })
}

/// 값 목록에서 **그 낱말을 직접 찍었다**(§10-21ⓣ — 설정 판 마우스).
///
/// # 왜 방향판(`setting_pick_dir`)으로 안 되나
///
/// 화살표는 한 칸씩 돈다 — 선택지가 넷이면 세 번째를 고르려고 두 번 눌러야 하고, 그건
/// 마우스가 할 수 있는 일(목표를 바로 가리키기)을 버리는 것이다. 그래서 자리를 받는 길을
/// 따로 둔다.
///
/// # 그래도 값을 정하는 것은 여기다
///
/// 뷰는 "몇 번째 낱말을 눌렀나"만 넘긴다. 뷰가 값을 직접 계산하면 키 경로와 마우스
/// 경로가 갈리고, 갈린 두 경로는 반드시 다르게 낡는다(제보의 ⚠ 그대로다).
///
/// 지금 값을 다시 찍으면 `None` 이다 — 서버 토글은 **뒤집기**라, 이미 그 값인데 부르면
/// 반대로 간다(화면에 켜진 것을 눌렀는데 꺼지는 그림이다).
pub fn setting_pick_at(row: usize, values: &SettingValues, index: usize) -> Option<SettingPick> {
    let setting = SETTINGS.get(row)?;
    let choices = setting.choices()?;
    let want = *choices.get(index)?;
    if setting.value(values) == want {
        return None;
    }
    Some(match setting.kind {
        // 서버 토글은 **찍은 값을 명시**해 보낸다(정본 `apply_setting(desc, val)` 와 같다 · pytmux-568) ·
        // 설정 토글은 뒤집기다 — 지금과 다른 값을 찍었으니 뒤집으면 된다.
        SettingKind::Toggle(action) => SettingPick::Act(toggle_to(action, want == "on")),
        SettingKind::ConfigToggle => SettingPick::Flip(setting.key),
        SettingKind::ConfigEnum(_) => SettingPick::Set(setting.key, want),
        SettingKind::Enum(opt) => SettingPick::Act(Action::SetEnum(opt, want)),
        SettingKind::Lang => SettingPick::Act(Action::SetLang(want)),
        // `choices()` 가 `None` 인 갈래라 위에서 이미 돌아갔다.
        SettingKind::Number { .. } | SettingKind::Text(_) | SettingKind::Link(_) => return None,
    })
}

/// prefix 를 바꾼다 — **설정 파일에 남기고** 새 값을 돌려준다.
///
/// 못 읽는 표기면 `None` 이고 **파일은 손대지 않는다**. 못 읽는 값을 그대로 적으면 다음
/// 기동에 로더가 그 줄을 버려 기본값으로 돌아가는데, 파일에는 사용자가 적은 줄이 남아 있어
/// "설정했는데 안 먹는다"의 가장 나쁜 형태가 된다.
///
/// 쓰기가 실패해도(권한·읽기 전용 파일) **이번 판에는 적용한다** — 지금 눌러 바꾼 것이
/// 즉시 안 먹는 쪽이 더 놀랍다. 실패는 호출부가 알려 준다.
pub fn set_prefix(answer: &str) -> Option<((Key, Mods), std::io::Result<PathBuf>)> {
    let parsed = parse_key(answer.trim())?;
    let written = Config::write_option("prefix", &key_to_tmux(parsed));
    Some((parsed, written))
}

/// 설정 파일의 on/off 옵션 하나를 뒤집는다 — 새 설정과 쓰기 결과를 함께 돌려준다.
///
/// `set_prefix` 와 같은 규칙이다: 쓰기가 실패해도 **이번 판에는 적용한다**(방금 바꾼 것이
/// 즉시 안 먹는 쪽이 더 놀랍다). 실패는 호출부가 알린다.
pub fn flip_config(key: &str, now: &Config) -> Option<(Config, std::io::Result<PathBuf>)> {
    let mut next = now.clone();
    let value = match key {
        "inactive-dim" => {
            next.inactive_dim = !now.inactive_dim;
            next.inactive_dim
        }
        "mouse" => {
            next.mouse = !now.mouse;
            next.mouse
        }
        "strip-box-drawing" => {
            next.strip_box_drawing = !now.strip_box_drawing;
            next.strip_box_drawing
        }
        "copy-unwrap" => {
            next.copy_unwrap = !now.copy_unwrap;
            next.copy_unwrap
        }
        "claude-edit-keys" => {
            next.claude_edit_keys = !now.claude_edit_keys;
            next.claude_edit_keys
        }
        "alt-scroll" => {
            next.alt_scroll = !now.alt_scroll;
            next.alt_scroll
        }
        "set-titles" => {
            next.set_titles = !now.set_titles;
            next.set_titles
        }
        "desktop-notify" => {
            next.desktop_notify = !now.desktop_notify;
            next.desktop_notify
        }
        "cursor-blink" => {
            next.cursor_blink = !now.cursor_blink;
            next.cursor_blink
        }
        "secure-keyboard-entry" => {
            next.secure_keyboard_entry = !now.secure_keyboard_entry;
            next.secure_keyboard_entry
        }
        crate::quick_terminal::KEY_AUTOHIDE => {
            next.quick.autohide = !now.quick.autohide;
            next.quick.autohide
        }
        _ => return None,
    };
    let written = Config::write_option(key, if value { "on" } else { "off" });
    Some((next, written))
}

/// 숫자 옵션을 **설정 파일에 적을 글**로.
///
/// 정수 옵션은 정수로 적는다 — `3.00` 은 파서가 `u16` 으로 못 읽어 **그 줄이 조용히
/// 무시된다**(파이썬 정본도 같다). 증상은 "설정 화면에서 올렸는데 다음 기동에 되돌아
/// 있다"라, 쓰는 자리와 읽는 자리가 어긋나도 아무도 안 운다.
///
/// 함수로 뺀 이유가 그것이다: 이 규칙을 [`set_number`] 안에 두면 **테스트가 같은 규칙을
/// 한 벌 더 적어야** 하고, 두 벌이 되는 순간 이 게이트는 자기 사본을 재게 된다
/// (`every_setting_row_reaches_something_that_reads_it` 이 실제로 그 자리에 섰다).
pub fn number_text(key: &str, value: f32) -> String {
    if matches!(
        key,
        "mouse-drag-threshold"
            | "status-interval"
            | "cursor-blink-interval"
            | crate::quick_terminal::KEY_SIZE
    ) {
        format!("{}", value as i64)
    } else {
        format!("{value:.2}")
    }
}

/// 설정 파일의 숫자 옵션 하나를 **날 값으로** 읽는다. 모르는 키면 `None`.
///
/// # 왜 있나 (pytmux-393)
///
/// 종전에는 `setting_pick_dir` 의 `Number` 팔이 지금 값을 **화면 글자에서** 되읽었다
/// (`setting.value(values).parse::<f32>().unwrap_or(lo)`). 화면 글자는 사람이 읽는
/// 것이라 단위가 붙는데(`font-scale` 은 `"1.0×"`), 그러면 파싱이 죽고 `unwrap_or(lo)`
/// 가 **아래 끝**을 넣는다 — `→` 한 번이 언제나 `lo + step` 이 되어 배율이 바닥으로
/// 떨어졌다. 오류는 안 뜬다(실측 2026-08-24).
///
/// 그 함정은 `cursor-thickness` 에 `px` 를 못 붙이게 막는 ⛔ 주석까지 낳았다 — 즉
/// **표시가 값의 형식에 인질로 잡혀 있었다.** 여기서 값을 따로 읽으면 그 사슬이
/// 끊어지고, 표시는 표시대로 자유로워진다.
///
/// ⛔ [`set_number`] 와 **같은 표를 든다**(놓는 키 == 읽는 키). 한쪽에만 줄을 더하면
/// 그 설정은 `←→` 가 아래 끝으로 떨어지므로, `every_number_row_steps_from_its_own_value`
/// 가 [`SETTINGS`] 의 `Number` 전수에 대해 둘이 맞는지 잰다.
/// 숫자 줄의 한 걸음(`←`/`→`/`Enter`) — 정본 `SettingsScreen._cycle` 의 `ratio`/`int` 팔.
///
/// **끝에서 멈춘다**(`max(lo, min(hi, cur + step*dir))` · pytmux-622). 종전에는 반대쪽 끝으로
/// 감았는데(「0.0 에서 왼쪽이 막히면 안 먹는다로 읽힌다」) 그것은 허용 갈림 ⓐⓑⓒ 어디에도
/// 안 드는 UX 판단이었다 — 다르게 하려면 정본에 먼저 들어가야 한다.
///
/// 값은 **걸음의 자릿수로 반올림**한다 — 정본은 `ratio` 를 소수 둘째 자리로(`round(v, 2)`),
/// `int` 를 정수로 접는다. 걸음이 `0.02` 면 둘째 자리, `1` 이면 정수라 같은 규칙이고, 우리에게만
/// 있는 숫자(`font-scale` 0.1 걸음 등)도 같은 규칙을 탄다. 안 접으면 `0.78 + 0.02` 가
/// `0.8000001` 이 되어 끝에서 한 번 더 눌러야 멈춘 것으로 보인다.
///
/// 이미 끝이면 **같은 값**을 돌려준다 — 정본도 그때 `apply_setting` 을 그대로 부른다.
pub fn number_step(now: f32, lo: f32, hi: f32, step: f32, forward: bool) -> f32 {
    let next = if forward { now + step } else { now - step };
    let next = next.clamp(lo, hi);
    let mut digits = 0;
    let mut s = step;
    while digits < 6 && (s - s.round()).abs() > 1e-4 {
        s *= 10.0;
        digits += 1;
    }
    let scale = 10f32.powi(digits);
    ((next * scale).round() / scale).clamp(lo, hi)
}

pub fn number_value(key: &str, values: &SettingValues) -> Option<f32> {
    Some(match key {
        "inactive-dim-ratio" => values.inactive_dim_ratio,
        "font-scale" => values.font_scale,
        "mouse-drag-threshold" => f32::from(values.mouse_drag_threshold),
        "status-interval" => f32::from(values.status_interval),
        "cursor-blink-interval" => f32::from(values.cursor_blink_ms),
        "cursor-thickness" => values.cursor_thickness,
        crate::quick_terminal::KEY_SIZE => f32::from(values.quick.size_pct),
        _ => return None,
    })
}

/// 설정 파일의 숫자 옵션 하나를 놓는다.
pub fn set_number(
    key: &str,
    value: f32,
    now: &Config,
) -> Option<(Config, std::io::Result<PathBuf>)> {
    let mut next = now.clone();
    match key {
        "inactive-dim-ratio" => next.inactive_dim_ratio = value.clamp(0.0, 0.8),
        "font-scale" => next.font_scale = value.clamp(FONT_SCALE_LO, FONT_SCALE_HI),
        "mouse-drag-threshold" => next.mouse_drag_threshold = value.clamp(1.0, 20.0) as u16,
        "status-interval" => next.status_interval = value.clamp(1.0, 60.0) as u16,
        "cursor-blink-interval" => {
            next.cursor_blink_ms = value.clamp(CURSOR_BLINK_LO, CURSOR_BLINK_HI) as u16
        }
        "cursor-thickness" => {
            next.cursor_thickness = value.clamp(CURSOR_THICKNESS_LO, CURSOR_THICKNESS_HI)
        }
        crate::quick_terminal::KEY_SIZE => {
            next.quick.size_pct = value.round().clamp(
                f32::from(crate::quick_terminal::SIZE_LO),
                f32::from(crate::quick_terminal::SIZE_HI),
            ) as u8
        }
        _ => return None,
    }
    Some((next, Config::write_option(key, &number_text(key, value))))
}

/// 이 물음의 대답이 **설정 파일의 어느 키**로 가는가. 물음이 설정용이 아니면 `None`.
///
/// # 왜 core 에 있나
///
/// 이 표가 뷰에 있으면 **두 뷰가 각자 적는다** — 한쪽에만 줄을 더하면 그 설정은 그 클라
/// 에서만 안 먹고, 증상은 "설정 화면에서 고쳐도 안 바뀐다"다. 여기 한 곳에 두면
/// [`SETTINGS`] 와 왕복이 맞는지 기계가 볼 수 있다(`every_text_setting_round_trips`).
pub fn prompt_key(prompt: Prompt) -> Option<&'static str> {
    // ⚠ **특별 취급이 필요한 둘은 일부러 뺀다.** 여기서 키를 돌려주면 호출부가 그
    // 처리를 건너뛴다 — 실제로 이 함수를 만들자마자 그 자리에 섰다:
    //
    // - `default-path`: 빈 대답이 **되돌리기**다(서버 기본 `current` 로).
    // - `prefix`: 대답이 값이 아니라 **키 표기**라 파싱해야 한다(`C-a`).
    //
    // 뺀 자리는 아래 왕복 오라클이 이름으로 들고 있다 — 조용히 늘어나지 않는다.
    if matches!(prompt, Prompt::DefaultPath | Prompt::SetPrefix) {
        return None;
    }
    SETTINGS
        .iter()
        .find(|s| matches!(s.kind, SettingKind::Text(p) if p == prompt))
        .map(|s| s.key)
}

/// 빈 값이면 「(자동)」 — [`theme_or`] 의 「(테마)」와 **가른다**(pytmux-408).
///
/// 둘을 한 낱말로 뭉치면 거짓말이 된다: 색의 빈 값은 *테마가 정한다*이고, 글꼴의 빈 값은
/// *후보 목록에서 이 상자에 있는 것을 고른다*다. 화면에서 「(테마)」를 본 사람은 테마를
/// 찾으러 간다.
fn auto_or(name: &str) -> String {
    if name.is_empty() {
        crate::i18n::t("(자동)").to_owned()
    } else {
        name.to_owned()
    }
}

/// 빈 색 이름은 "안 정했다" = 테마 그대로다. `?` 로 적으면 **모르는 값**처럼 보인다.
fn theme_or(name: &str) -> String {
    if name.is_empty() {
        crate::i18n::t("(테마)").to_owned()
    } else {
        name.to_owned()
    }
}

/// **런타임 `set` 만 받는 옵션**(pytmux-575) — 정본 `apply_option` 은 받고 설정 파일 파서
/// (`load_config`)는 안 받는 셋: `status` · `status-format` · `mouse-debug`(별칭 `mouse-log`).
///
/// 그래서 설정 파일에 **안 쓰고**(정본도 안 남긴다) [`Config`] 밖에 둔다 — `source-file` 이나
/// 다른 `set` 이 설정을 다시 읽어도 지워지지 않는다(정본 `reload_config` 도 안 건드린다).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RuntimeOpts {
    pub status: crate::chrome::StatusLines,
    /// 받은 마우스 이벤트(와 내비게이션 키)를 `<상태 자리>.mouse.log` 에 남기나.
    pub mouse_debug: bool,
}

/// [`runtime_set`] 이 바꾼 것 — 뷰가 할 일(알림 · 격자 다시 재기)을 고른다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuntimeSet {
    /// 상태줄 줄 수가 바뀌었다(패널 격자 높이가 바뀐다 → 서버에 크기 보고).
    StatusLines,
    /// 보조 줄 포맷이 바뀌었거나, 줄 수가 그대로인 `set status`.
    StatusQuiet,
    /// `mouse-debug` 를 그 값으로 놓았다.
    MouseDebug(bool),
}

/// 런타임 전용 옵션이면 그 값을 놓고 무엇이 바뀌었나를 돌려준다. 이 셋이 아니면 `None` —
/// 뷰는 종전대로 설정 파일에 쓴다.
pub fn runtime_set(opts: &mut RuntimeOpts, option: &str, value: &str) -> Option<RuntimeSet> {
    match option {
        "status" => Some(if opts.status.set_status(value) {
            RuntimeSet::StatusLines
        } else {
            RuntimeSet::StatusQuiet
        }),
        "status-format" => {
            opts.status.set_format(value);
            Some(RuntimeSet::StatusQuiet)
        }
        // 정본 `val.lower() in ("on", "true", "1", "yes")` — 그 밖은 전부 끄기다.
        "mouse-debug" | "mouse-log" => {
            let on = matches!(value.trim().to_lowercase().as_str(), "on" | "true" | "1" | "yes");
            opts.mouse_debug = on;
            Some(RuntimeSet::MouseDebug(on))
        }
        _ => None,
    }
}

/// 마우스 진단 로그의 종류 낱말 — 정본 `_log_mouse(kind, …)` 의 첫 인자 그대로(뷰는 이 이름을
/// 직접 적지 않는다 — `down` 같은 낱말이 키 이름으로 읽혀 계층 게이트가 막는다).
pub mod mouse_log {
    pub const DOWN: &str = "down";
    pub const SCROLL_UP: &str = "scroll_up";
    pub const SCROLL_DOWN: &str = "scroll_down";
    pub const PASS: &str = "pass";
    /// 끌기 가장자리 자동 스크롤의 델타가 **바뀐** 순간(pytmux-630 · 정본 `_autoscroll_set`).
    pub const AUTOSCROLL: &str = "autoscroll";
    /// 정본 `_log_key` 가 남기는 **내비게이션 키** 전수(`clientutil._KEY_DIAG`) — 글자·단축키는
    /// 안 남긴다(패널 입력 유출 방지). 수정키가 붙은 것도 정본 이름(`shift+up`)이 표 밖이다.
    pub const KEY_DIAG: &[&str] = &["up", "down", "left", "right", "pageup", "pagedown", "home", "end"];

    /// 그 키의 진단 이름 — [`KEY_DIAG`] 밖이면 `None`(기록하지 않는다).
    pub fn key_diag_name(key: crate::Key, mods: crate::Mods) -> Option<&'static str> {
        use crate::Key;
        if mods != crate::Mods::NONE {
            return None;
        }
        Some(match key {
            Key::Up => "up",
            Key::Down => "down",
            Key::Left => "left",
            Key::Right => "right",
            Key::PageUp => "pageup",
            Key::PageDown => "pagedown",
            Key::Home => "home",
            Key::End => "end",
            _ => return None,
        })
    }

    /// 키 진단 한 줄 — 정본 `_log_key` 와 같은 모양(`HH:MM:SS key <이름> mode=<모드>`).
    pub fn key_log_line(clock: &str, name: &str, mode: &str) -> String {
        format!("{clock} key {name} mode={mode}\n")
    }
}

/// 마우스 진단 로그 한 줄 — 정본 `_log_mouse` 와 같은 모양
/// (`HH:MM:SS <종류> x=<x> y=<y> b=<버튼> mode=<모드> <메모>`). 시각은 부르는 쪽이 준다.
pub fn mouse_log_line(clock: &str, kind: &str, x: i64, y: i64, button: u8, mode: &str, note: &str) -> String {
    format!("{clock} {kind} x={x} y={y} b={button} mode={mode} {note}\n")
}

/// 파이썬 `repr(bytes)` 꼴(`b'\x1b[<0;1;1M'`) — 정본 `pass` 줄의 `bytes={data!r}` 와 같은 표기.
pub fn py_bytes_repr(data: &[u8]) -> String {
    let mut out = String::from("b'");
    for &b in data {
        match b {
            b'\\' => out.push_str("\\\\"),
            b'\'' => out.push_str("\\'"),
            b'\t' => out.push_str("\\t"),
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            0x20..=0x7e => out.push(b as char),
            _ => out.push_str(&format!("\\x{b:02x}")),
        }
    }
    out.push('\'');
    out
}

/// 설정 파일의 옵션 하나를 **주어진 값으로** 놓는다(`flip_config` 의 값 버전).
pub fn set_config(
    key: &str,
    value: &str,
    now: &Config,
) -> Option<(Config, std::io::Result<PathBuf>)> {
    let mut next = now.clone();
    match key {
        "tab-bar" => next.tab_bar_always = value == "always",
        // 값이 셋이라 `flip_config` 가 아니라 여기다(pytmux-422).
        "mouse-drag-copy" => next.mouse_drag_copy = DragCopy::parse(value),
        "claude-edit-undo-key" => next.claude_edit_undo_key = claude_edit_undo_value(value),
        "claude-edit-select" => next.claude_edit_select = claude_edit_select_value(value),
        "claude-edit-ctrl-a" => next.claude_edit_ctrl_a = claude_edit_ctrl_a_value(value),
        "mode-keys" => next.mode_keys = value.to_owned(),
        "ambiguous-width" => next.ambiguous_width = value.to_owned(),
        "status-position" => next.status_position = value.to_owned(),
        "remote-title" => next.remote_title = value.to_owned(),
        "default-path" => next.default_path = value.to_owned(),
        "claude-command" => next.claude_command = value.to_owned(),
        "status-left" => next.status_left = value.to_owned(),
        "status-right" => next.status_right = value.to_owned(),
        "status-bg" => next.status_bg = value.to_owned(),
        "status-fg" => next.status_fg = value.to_owned(),
        "theme" => next.theme = value.to_owned(),
        "palette" => next.palette = value.trim().to_owned(),
        "foreground-color" => next.foreground_color = value.trim().to_owned(),
        "background-color" => next.background_color = value.trim().to_owned(),
        "selection-color" => next.selection_color = value.trim().to_owned(),
        "cursor-style" => next.cursor_style = value.to_owned(),
        "cursor-color" => next.cursor_color = value.to_owned(),
        "font-family" => next.font_family = value.trim().to_owned(),
        "font-family-cjk" => next.font_family_cjk = value.trim().to_owned(),
        // 모르는 가장자리는 **안 쓴다** — 파일에 남으면 로더가 버려 «설정했는데 안 먹는다» 가 된다.
        crate::quick_terminal::KEY_POSITION => match crate::quick_terminal::Edge::parse(value) {
            Some(edge) => next.quick.position = edge,
            None => return None,
        },
        "disable-ligatures" => next.disable_ligatures = value.trim().to_owned(),
        _ => return None,
    }
    Some((next, Config::write_option(key, value)))
}

/// 중립 키를 tmux 표기로(`C-a`·`M-x`). `parse_key` 의 역방향이다.
///
/// 화면에 적을 때와 **설정 파일에 쓸 때** 둘 다 쓴다 — 표기가 갈리면 우리가 쓴 줄을
/// 파이썬 클라가 못 읽는다.
pub fn key_to_tmux((key, mods): (Key, Mods)) -> String {
    let mut out = String::new();
    if mods.ctrl {
        out.push_str("C-");
    }
    if mods.alt {
        out.push_str("M-");
    }
    match key {
        Key::Char(c) => out.push(c),
        _ => out.push('?'),
    }
    out
}

/// 같은 설정을 가리키는 다른 철자(파이썬 `_OPT_ALIASES`).
///
/// 이게 없으면 `set tabbar always` 가 적힌 파일에 `set tab-bar auto` 를 **덧붙인다** —
/// 같은 옵션이 두 줄이 되고, 로더는 나중 것을 쓰므로 사용자가 원래 적어 둔 줄이 조용히
/// 죽는다. `_`↔`-` 는 아래 정규화가 흡수하므로 실제로 남는 짝은 둘이다.
const OPT_ALIASES: &[(&str, &[&str])] = &[
    ("tab-bar", &["tabbar"]),
    ("default-path", &["default_path"]),
    ("claude-command", &["claude_command"]),
    ("inactive-dim", &["inactive_dim"]),
    ("inactive-dim-ratio", &["inactive_dim_ratio"]),
    ("mouse-drag-copy", &["mouse_drag_copy"]),
    ("mouse-drag-threshold", &["mouse_drag_threshold"]),
    ("strip-box-drawing", &["strip_box_drawing"]),
    ("lang", &["language"]),
    // pytmux-790 S3 — S1 의 «높이» 가 가장자리 넷의 «크기» 가 됐다(`quick_terminal::KEY_SIZE_OLD`).
    ("quick-terminal-size", &["quick-terminal-height"]),
];

/// 옵션 이름 비교용 정규형(`_`→`-`, 소문자).
fn normalize_opt(name: &str) -> String {
    name.replace('_', "-").to_ascii_lowercase()
}

/// 옵션 이름을 [`OPT_ALIASES`] 의 **정규 이름**으로 접는다(`tabbar` → `tab-bar`). 읽기
/// (`Config::parse`)와 쓰기(`edit_option`)가 같은 표를 보게 하는 자리다(pytmux-600).
fn canonical_opt(name: &str) -> String {
    let key = normalize_opt(name);
    OPT_ALIASES
        .iter()
        .find(|(canon, aliases)| {
            normalize_opt(canon) == key || aliases.iter().any(|a| normalize_opt(a) == key)
        })
        .map_or(key, |(canon, _)| normalize_opt(canon))
}

/// `key` 와 같은 설정을 뜻하는 모든 철자(정규형).
fn alias_set(key: &str) -> Vec<String> {
    let key = normalize_opt(key);
    let mut names = vec![key.clone()];
    for (canon, aliases) in OPT_ALIASES {
        let group: Vec<String> = std::iter::once(normalize_opt(canon))
            .chain(aliases.iter().map(|a| normalize_opt(a)))
            .collect();
        if group.contains(&key) {
            names.extend(group);
        }
    }
    names.sort();
    names.dedup();
    names
}

/// `set <key> <value>` 를 반영한 새 파일 내용.
///
/// 정본은 파이썬 `keymap.py::set_config_option` 이고, 규칙은 픽스처
/// (`tests/fixtures/config_write.json`)가 잡아 둔다:
///
/// - 첫 비주석 `set <같은 옵션>` 줄을 **선행 공백을 지키며** 통째로 갈아 끼운다.
/// - 없으면 끝에 붙인다(끝 개행이 없으면 넣고).
/// - 주석·`bind`·`hook`·빈 줄은 손대지 않는다.
///
/// **파이썬과 갈리는 자리 하나** — 줄바꿈. 파이썬은 텍스트 모드로 쓰기 때문에 Windows 에서
/// 파일 전체가 CRLF 로 번역된다. 여기서는 **원본 줄의 터미네이터를 그대로 둔다**. 안 그러면
/// 값 하나를 바꿨는데 diff 가 파일 전체로 번지고, 그 파일이 버전 관리 아래 있으면 사용자는
/// 자기가 뭘 바꿨는지 못 본다. 두 클라 모두 읽을 때 `\r` 을 떼므로 뜻은 갈리지 않는다.
pub fn edit_option(text: &str, key: &str, value: &str) -> String {
    let names = alias_set(key);
    let newline = if text.contains("\r\n") { "\r\n" } else { "\n" };
    // 터미네이터를 붙인 채로 자른다 — 보존하려면 원본 바이트가 필요하다.
    let mut lines: Vec<String> = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        match rest.find('\n') {
            Some(i) => {
                lines.push(rest[..=i].to_string());
                rest = &rest[i + 1..];
            }
            None => {
                lines.push(rest.to_string());
                rest = "";
            }
        }
    }

    for line in lines.iter_mut() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let mut tokens = trimmed.split_whitespace();
        if tokens.next() != Some("set") {
            continue;
        }
        let Some(option) = tokens.next() else { continue };
        if !names.contains(&normalize_opt(option)) {
            continue;
        }
        let indent: String = line.chars().take_while(|c| *c == ' ' || *c == '\t').collect();
        let terminator = if line.ends_with("\r\n") {
            "\r\n"
        } else if line.ends_with('\n') {
            "\n"
        } else {
            newline
        };
        *line = format!("{indent}set {key} {value}{terminator}");
        return lines.concat();
    }

    // 못 찾았다 — 끝에 붙인다. 마지막 줄에 개행이 없으면 먼저 넣는다(안 그러면 두 설정이
    // 한 줄로 붙어 **둘 다 죽는다**).
    if let Some(last) = lines.last_mut()
        && !last.ends_with('\n')
    {
        last.push_str(newline);
    }
    lines.push(format!("set {key} {value}{newline}"));
    lines.concat()
}

/// 사용자가 건 키 하나(`bind` 줄).
///
/// # 왜 명령을 **이름으로** 들고 있나
///
/// 명령 팔레트가 이미 파이썬 이름 → 액션 표를 갖고 있다([`PALETTE`](crate::PALETTE)).
/// 여기서 액션으로 미리 풀어 두면 그 표가 둘이 되고, 팔레트에 명령이 늘어도 `bind` 는
/// 모르는 채로 남는다. 누를 때 찾는 편이 표 하나로 끝난다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Bind {
    /// prefix 뒤에 눌러야 하나(`false` = `bind -n`, prefix 없이 바로).
    pub after_prefix: bool,
    /// 키 이름 — [`binding_name`](crate::keys::binding_name) 과 같은 표기(`shift-G`).
    pub key: String,
    /// 팔레트에 있는 명령 이름(`split-window -h` 등).
    pub command: String,
}

impl Bind {
    /// `bind <키> <명령>` 또는 `bind -n <키> <명령>` 한 줄. 모양이 아니면 `None`.
    pub fn parse(line: &str) -> Option<Self> {
        let mut parts = line.split_whitespace();
        if parts.next()? != "bind" {
            return None;
        }
        let first = parts.next()?;
        let (after_prefix, key) = if first == "-n" {
            (false, parts.next()?)
        } else {
            (true, first)
        };
        let command: Vec<&str> = parts.collect();
        if command.is_empty() {
            return None;
        }
        Some(Self {
            after_prefix,
            // tmux 표기(`C-x`)도 받아 우리 표기로 맞춘다 — raw 로 두면 절대 안 먹는다
            // (파이썬도 같은 이유로 `normalize_binding_key` 를 거친다).
            key: normalize_bind_key(key),
            command: command.join(" "),
        })
    }

    /// 이 바인딩이 걸린 명령 줄이 뜻하는 일 — 정본 `_run_command` 와 같은 실행기를 지난다
    /// (pytmux-572). 종전에는 줄 전체를 팔레트 이름으로만 찾아 `bind x send-keys C-c` 같은
    /// **인자 있는 명령이 읽히되 눌러도 아무 일도 안 했다.**
    pub fn run(&self, aliases: &crate::cmdline::Aliases) -> Option<crate::cmdline::Run> {
        crate::cmdline::run_line(&self.command, aliases)
    }

    /// 이 바인딩이 **액션 하나**로 끝나면 그 액션(별칭 없이 푼 결과). 인자를 물음의 대답으로
    /// 넘기는 줄(`send-keys C-c`)은 `None` — 그런 줄까지 보려면 [`Bind::run`].
    pub fn action(&self) -> Option<Action> {
        match self.run(&crate::cmdline::Aliases::default())? {
            crate::cmdline::Run::Act(action) => Some(action),
            _ => None,
        }
    }
}

// ⛔ 종전 `write_bind`·`erase_bind`·`rewrite_binds`(설정 파일의 `bind` 줄을 고쳐 쓰던 셋)는
//    CL 84394(pytmux-607 — 런타임 bind 는 세션만)부터 아무도 안 불러 지웠다(pytmux-626).
//    런타임 바인딩은 [`bind_in_session`]·[`unbind_in_session`] 이고, 영속은 사용자가 설정
//    파일에 `bind` 줄을 적는 길 하나다(정본과 같다).

/// 정본 `keymap._MOD_PREFIXES` 와 같은 수정키 접두(소문자). 값은 우리 이름 표기의 수정키다.
const MOD_PREFIXES: &[(&str, &str)] = &[
    ("c-", "ctrl"),
    ("ctrl-", "ctrl"),
    ("m-", "alt"),
    ("meta-", "alt"),
    ("a-", "alt"),
    ("alt-", "alt"),
    ("s-", "shift"),
    ("shift-", "shift"),
];

/// 정본 `keymap._NAMED_KEYS` 와 같은 이름 키 표(소문자 tmux/일반 이름 → 우리 이름).
///
/// 우리 이름([`crate::keys::binding_name_with`])이 정본의 Textual 이름과 같은 글자라 값도
/// 같다. 손으로 옮긴 표이므로 `proto/tests/config_grammar_conformance.rs` 가 정본 픽스처의
/// 이름 키 전수로 「그 키를 누르면 걸리나」를 잰다(pytmux-600).
const NAMED_KEYS: &[(&str, &str)] = &[
    ("up", "up"),
    ("down", "down"),
    ("left", "left"),
    ("right", "right"),
    ("home", "home"),
    ("end", "end"),
    ("pageup", "pageup"),
    ("ppage", "pageup"),
    ("pgup", "pageup"),
    ("pagedown", "pagedown"),
    ("npage", "pagedown"),
    ("pgdn", "pagedown"),
    ("tab", "tab"),
    ("space", "space"),
    ("enter", "enter"),
    ("return", "enter"),
    ("escape", "escape"),
    ("esc", "escape"),
    ("bspace", "backspace"),
    ("backspace", "backspace"),
    ("bs", "backspace"),
    ("delete", "delete"),
    ("dc", "delete"),
    ("del", "delete"),
    ("insert", "insert"),
    ("ic", "insert"),
];

/// 수정키를 뗀 기본 키 이름 — 정본 `_normalize_base` 와 같다(F-키 → `f5`, 이름 키 → 표,
/// 글자 하나 → 소문자). 모르는 여러 글자면 `None`.
fn normalize_base_key(base: &str) -> Option<String> {
    let low = base.to_ascii_lowercase();
    if low.len() >= 2
        && let Some(digits) = low.strip_prefix('f')
        && digits.bytes().all(|b| b.is_ascii_digit())
        && let Ok(n) = digits.parse::<u32>()
    {
        return Some(format!("f{n}"));
    }
    if let Some((_, name)) = NAMED_KEYS.iter().find(|(k, _)| *k == low) {
        return Some((*name).to_owned());
    }
    (base.chars().count() == 1).then(|| base.to_lowercase())
}

/// `bind` 의 키 표기를 [`binding_name_with`](crate::keys::binding_name_with) 표기로 — 정본
/// `keymap._tmux_key_to_textual` 과 같은 규칙이다(pytmux-600).
///
/// - 수정키(`C-`·`M-`·`S-` · 풀네임 포함)는 임의 순서로 쌓인다. 우리 표기는 `ctrl-alt-…` 차례이고
///   `shift` 는 기본 키에 붙는다(`ctrl-shift-tab`).
/// - 수정키가 없으면 **F-키·이름 키만** 접는다(`F5` → `f5` · `PageUp`·`PPage` → `pageup` ·
///   `Enter` → `enter`). 종전에는 소문자화가 수정키가 있을 때만이라 `bind -n F5 …` 가 `F5` 로
///   저장되고, 누를 때 찾는 이름은 `f5` 라 **읽히되 눌러도 안 걸렸다.**
/// - 수정키 없는 대문자 하나는 `shift-X` 다(우리 이름 표기 — 정본은 글자로 맞춘다).
/// - 모르는 표기는 원문 그대로 둔다(정본과 같다 — 오타는 걸리지 않는 바인딩으로 남는다).
pub fn normalize_bind_key(key: &str) -> String {
    let raw = key.trim();
    if raw.is_empty() {
        return key.to_owned();
    }
    let (mut ctrl, mut alt, mut shift) = (false, false, false);
    let mut rest = raw;
    'strip: loop {
        let low = rest.to_ascii_lowercase();
        for (pre, which) in MOD_PREFIXES {
            if low.starts_with(pre) && rest.len() > pre.len() {
                match *which {
                    "ctrl" => ctrl = true,
                    "alt" => alt = true,
                    _ => shift = true,
                }
                rest = &rest[pre.len()..];
                continue 'strip;
            }
        }
        break;
    }
    if !(ctrl || alt || shift) {
        let mut chars = raw.chars();
        if let (Some(c), None) = (chars.next(), chars.next()) {
            return if c.is_ascii_uppercase() { format!("shift-{c}") } else { raw.to_owned() };
        }
        let low = raw.to_ascii_lowercase();
        let is_fkey = low.len() >= 2
            && low.strip_prefix('f').is_some_and(|d| d.bytes().all(|b| b.is_ascii_digit()));
        if is_fkey || NAMED_KEYS.iter().any(|(k, _)| *k == low) {
            return normalize_base_key(raw).unwrap_or_else(|| raw.to_owned());
        }
        return raw.to_owned();
    }
    let Some(base) = normalize_base_key(rest) else {
        return raw.to_owned();
    };
    let mut out = String::new();
    if ctrl {
        out.push_str("ctrl-");
    }
    if alt {
        out.push_str("alt-");
    }
    if shift {
        out.push_str("shift-");
    }
    out.push_str(&base);
    out
}

/// 사용자가 건 키를 찾는다 — 이 키에 걸린 액션이 있으면 그것.
///
/// `after_prefix` 는 지금 모드다(prefix 를 누른 뒤인가). **모드가 다르면 안 찾는다** —
/// `bind -n q` 를 걸어 둔 사람이 prefix 뒤에 `q` 를 눌렀을 때 그게 발동하면 안 된다.
///
/// 걸린 명령 줄은 명령 줄 실행기를 지난다([`Bind::run`] — 사용자 별칭까지 푼다 · pytmux-572).
pub fn user_action(
    binds: &[Bind],
    aliases: &crate::cmdline::Aliases,
    after_prefix: bool,
    key: Key,
    mods: Mods,
) -> Option<crate::cmdline::Run> {
    let name = crate::keys::binding_name_with(key, mods)?;
    // 뒤 줄이 이긴다(정본은 dict — 같은 키를 다시 적으면 덮어쓴다 · pytmux-607 ⑤). 읽을 때
    // [`put_bind`] 가 이미 한 줄로 접지만, 손으로 쌓은 목록도 같은 답을 내게 뒤에서 찾는다.
    binds
        .iter()
        .rev()
        .filter(|b| b.after_prefix == after_prefix && b.key == name)
        .find_map(|b| b.run(aliases))
}

/// 바인딩 하나를 표에 넣는다 — 같은 표·같은 키가 있으면 **갈아 끼운다**(정본 dict 대입).
pub fn put_bind(binds: &mut Vec<Bind>, bind: Bind) {
    binds.retain(|b| !(b.after_prefix == bind.after_prefix && b.key == bind.key));
    binds.push(bind);
}

/// `bind` 키 표기의 경고 — 정본 `keymap.normalize_binding_key` 의 두 번째 값과 **같은 문구**
/// (pytmux-607 ⑧). 정상이면 `None`.
///
/// 정본은 모르는 여러 글자 표기(오타 `Ennter` · `bind -r` 의 `-r`)를 **그대로 바인딩하되**
/// 이 경고를 낸다. 두 클라 다 `-r`(반복) 플래그가 없어 그것을 키로 읽는다 — 같은 일을 하고,
/// 정본은 그 사실을 말하는데 GUI 는 조용했다.
pub fn bind_key_warning(raw: &str) -> Option<String> {
    let raw = raw.trim();
    if raw.is_empty() {
        return Some("빈 키 — 바인딩할 키가 없음".to_owned());
    }
    if raw.chars().count() <= 1 || raw.contains('+') {
        return None;
    }
    // 수정키 접두를 걷어 낸 나머지가 아는 키면 정상이다(`C-x` · `M-1` · `S-Tab`).
    let mut rest = raw;
    let mut had_mod = false;
    'strip: loop {
        let low = rest.to_ascii_lowercase();
        for (pre, _) in MOD_PREFIXES {
            if low.starts_with(pre) && rest.len() > pre.len() {
                rest = &rest[pre.len()..];
                had_mod = true;
                continue 'strip;
            }
        }
        break;
    }
    let known = if had_mod {
        normalize_base_key(rest).is_some()
    } else {
        let low = raw.to_ascii_lowercase();
        NAMED_KEYS.iter().any(|(k, _)| *k == low)
            || (low.len() >= 2
                && low.strip_prefix('f').is_some_and(|d| d.bytes().all(|b| b.is_ascii_digit())))
    };
    (!known).then(|| format!("알 수 없는 키 표기 '{raw}' (오타 확인 — 그대로 바인딩)"))
}

/// 런타임 `bind-key [-n] <키> <명령…>` — **세션 안 표만** 바꾼다(정본 `clientcmd` 와 같다 ·
/// pytmux-607 ④ 결정 2026-11-13: 정본을 따른다). 돌려주는 것은 상태줄에 띄울 한 줄(정본과
/// 같은 문구)이고, 인자가 모자라면 정본처럼 아무 일도 안 하고 `None`.
///
/// ⛔ 종전 GUI 는 이 줄을 **사용자 설정 파일에 써 넣었다**(`write_bind`) — 정본은 파일을
/// 안 건드리므로, 한 번 실험 삼아 건 키가 다음 기동에도 살아 있는 것은 GUI 만의 일이었다.
pub fn bind_in_session(binds: &mut Vec<Bind>, spec: &str) -> Option<String> {
    let words: Vec<&str> = spec.split_whitespace().collect();
    let root = words.first() == Some(&"-n");
    let rest = if root { &words[1..] } else { &words[..] };
    if rest.len() < 2 {
        return None;
    }
    let key = normalize_bind_key(rest[0]);
    let warn = bind_key_warning(rest[0]);
    let message = warn.unwrap_or_else(|| {
        if root { format!("bound (root) {key}") } else { format!("bound {key}") }
    });
    put_bind(binds, Bind { after_prefix: !root, key, command: rest[1..].join(" ") });
    Some(message)
}

/// 런타임 `unbind-key <키> | -n <키> | -a` — 정본 `clientcmd` 와 같은 규칙·문구(pytmux-607 ⑥).
///
/// `-a` 는 **두 표를 다** 비운다. 종전 GUI 는 `-a` 를 키 이름으로 찾아 아무 일도 안 했다.
pub fn unbind_in_session(binds: &mut Vec<Bind>, spec: &str) -> Option<String> {
    let words: Vec<&str> = spec.split_whitespace().collect();
    if words.contains(&"-a") {
        let n = binds.len();
        binds.clear();
        return Some(format!("unbound all ({n})"));
    }
    let root = words.first() == Some(&"-n");
    let key = normalize_bind_key(words.iter().find(|w| !w.starts_with('-'))?);
    let before = binds.len();
    binds.retain(|b| !(b.after_prefix == !root && b.key == key));
    Some(if binds.len() < before { format!("unbound {key}") } else { format!("no binding: {key}") })
}

/// `on`/`true`/`1`/`yes` 를 참으로(파이썬 `load_config` 와 같은 목록).
fn on_off(value: &str) -> bool {
    matches!(value.to_ascii_lowercase().as_str(), "on" | "true" | "1" | "yes")
}

/// 홈 디렉토리. `dirs` 같은 크레이트를 들이지 않는 이유는 이 크레이트의 **의존이 0개**라는
/// 계약 때문이다(PROVENANCE §2-a).
/// 설정 탐색이 읽는 환경 — **한 번 읽어** 순수 규칙에 넘긴다(시험은 이 값을 직접 짓는다 ·
/// ⛔ 시험에서 `set_var` 금지 규율과 같은 이유).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ConfigEnv {
    pub pytmux_config: Option<PathBuf>,
    /// 이미 펼친 값([`normalize_home`]).
    pub pytmux_home: Option<PathBuf>,
    pub xdg_config_home: Option<PathBuf>,
    pub home: Option<PathBuf>,
}

impl ConfigEnv {
    pub fn from_env() -> Self {
        Self::from_env_with_home(home_dir())
    }

    pub(crate) fn for_ime_keep() -> Self {
        #[cfg(windows)]
        {
            // Match Python's Windows expanduser for the dictionary only.
            let home = std::env::var_os("USERPROFILE").or_else(|| {
                let mut home = std::env::var_os("HOMEDRIVE").unwrap_or_default();
                home.push(std::env::var_os("HOMEPATH")?);
                Some(home)
            });
            let home = home.map(PathBuf::from).unwrap_or_else(|| PathBuf::from("~"));
            Self::from_env_with_home(Some(home))
        }
        #[cfg(not(windows))]
        Self::from_env()
    }

    fn from_env_with_home(home: Option<PathBuf>) -> Self {
        let var = |name: &str| std::env::var_os(name).filter(|v| !v.is_empty()).map(PathBuf::from);
        Self {
            pytmux_config: var("PYTMUX_CONFIG"),
            pytmux_home: normalize_home(var("PYTMUX_HOME"), home.as_deref()),
            xdg_config_home: var("XDG_CONFIG_HOME"),
            home,
        }
    }

    /// `$PYTMUX_HOME/config` — 서 있을 때만.
    pub fn home_config(&self) -> Option<PathBuf> {
        self.pytmux_home.as_ref().map(|h| h.join("config"))
    }

    /// XDG 자리 **하나** — 정본 `xdg = $XDG_CONFIG_HOME or ~/.config`(pytmux-586 G8a). 종전에는
    /// 둘 다 후보였는데, 그러면 XDG 를 세우고 그 자리가 비어 있을 때 정본이 안 읽는
    /// `~/.config` 파일을 우리만 읽었다.
    pub fn xdg_config(&self) -> Option<PathBuf> {
        self.xdg_config_home
            .clone()
            .or_else(|| self.home.as_ref().map(|h| h.join(".config")))
            .map(|x| x.join("pytmux").join("config"))
    }

    /// Ghostty 테마 파일을 **이름**으로 찾을 디렉터리 차례(pytmux-889 결정 D1):
    /// `$PYTMUX_HOME/themes` → `<XDG 또는 ~/.config>/pytmux/themes` → `<같은 자리>/ghostty/themes`
    /// (Ghostty 사용자 테마를 그대로) → macOS 는 설치된 Ghostty 의 동봉 테마 자리(읽기만 한다 —
    /// 우리가 묶어 배포하지 않는다). 이 차례의 파일이 같은 이름의 **내장 테마를 이긴다** — 어디에도 없을
    /// 때만 내장으로 떨어진다(D2 · 2026-12-10 사용자 결정 · Ghostty 와 같다 · `ghostty::resolve`).
    #[must_use]
    pub fn theme_dirs(&self) -> Vec<PathBuf> {
        let mut out: Vec<PathBuf> = Vec::new();
        out.extend(self.pytmux_home.as_ref().map(|h| h.join("themes")));
        let xdg_root =
            self.xdg_config_home.clone().or_else(|| self.home.as_ref().map(|h| h.join(".config")));
        if let Some(root) = xdg_root {
            out.push(root.join("pytmux").join("themes"));
            out.push(root.join("ghostty").join("themes"));
        }
        if cfg!(target_os = "macos") {
            out.push(PathBuf::from("/Applications/Ghostty.app/Contents/Resources/ghostty/themes"));
        }
        out
    }

    fn dot_conf(&self) -> Option<PathBuf> {
        self.home.as_ref().map(|h| h.join(".pytmux.conf"))
    }

    /// 읽기 후보(우선순위 순) — 정본 `load_config(path)` 의 `candidates`.
    pub fn candidates(&self, explicit: Option<&str>) -> Vec<PathBuf> {
        let mut out: Vec<PathBuf> = Vec::new();
        if let Some(given) = explicit.filter(|p| !p.is_empty()) {
            out.push(PathBuf::from(given));
        }
        out.extend(self.pytmux_config.clone());
        out.extend(self.home_config());
        out.extend(self.xdg_config());
        out.extend(self.dot_conf());
        out
    }

    /// 옮겨 올 옛 설정 후보 — 정본 `_legacy_config_candidates`.
    pub fn legacy_candidates(&self) -> Vec<PathBuf> {
        let mut out: Vec<PathBuf> = Vec::new();
        out.extend(self.pytmux_config.clone());
        out.extend(self.xdg_config());
        out.extend(self.dot_conf());
        out
    }

    /// `$PYTMUX_HOME` 이 서 있고 `<home>/config` 가 아직 없으면 옛 설정의 첫 파일을 그 자리로
    /// **복사**한다(원본은 둔다 · 멱등) — 정본 `_migrate_config_to_home`(pytmux-586 G8b).
    ///
    /// 덤으로 막는 사고: 스크래치 홈에서 GUI 를 띄우고 설정 판을 누르면 사용자의 진짜
    /// `~/.config/pytmux/config` 에 써졌다(2026-08-04 · client/CLAUDE.md). 이제 쓰기는 복사본으로
    /// 간다 — 정본과 같다. 실패는 조용하다(정본도 `OSError` 를 삼킨다).
    pub fn migrate_to_home(&self) -> Option<PathBuf> {
        let target = self.home_config()?;
        if target.is_file() {
            return Some(target);
        }
        if let Some(src) = self.legacy_candidates().into_iter().find(|c| c.is_file()) {
            if let Some(dir) = target.parent() {
                let _ = std::fs::create_dir_all(dir);
            }
            let _ = std::fs::copy(&src, &target);
        }
        Some(target)
    }

    /// 읽을 파일 — 정본 `load_config` 처럼 후보를 짓기 **전에** 옮기고(`_migrate_config_to_home`)
    /// 첫 실재 파일을 고른다. [`Config::path_from`] 이 이것을 부른다.
    pub fn find(&self, explicit: Option<&str>) -> Option<PathBuf> {
        self.migrate_to_home();
        self.candidates(explicit).into_iter().find(|p| p.is_file())
    }

    /// **쓸** 파일 — 정본 `config_path_for_write(None)`: 읽기 후보 차례에서 첫 실재 파일, 없으면
    /// [`Self::default_write_path`]. `$PYTMUX_CONFIG` 도 파일이 있을 때만 이긴다(pytmux-643).
    pub fn write_path(&self) -> PathBuf {
        self.find(None).unwrap_or_else(|| self.default_write_path())
    }

    /// 아무 파일도 없을 때 만들 자리 — `<home>/config`, 없으면 XDG(정본 `default_path`).
    pub fn default_write_path(&self) -> PathBuf {
        self.home_config()
            .or_else(|| self.xdg_config())
            .unwrap_or_else(|| PathBuf::from(".").join("pytmux").join("config"))
    }
}

/// `PYTMUX_HOME` 을 정본처럼 편다 — `os.path.abspath(os.path.expanduser(h))`(pytmux-586 G9).
/// 앞머리 `~` 를 홈으로, `~user` 를 그 사용자의 홈으로(정본 `expanduser` 와 같다 · pytmux-643),
/// 상대경로는 지금 디렉터리 기준 절대경로로, `.`·`..` 는 글자로 접는다.
pub fn normalize_home(raw: Option<PathBuf>, home: Option<&std::path::Path>) -> Option<PathBuf> {
    let cwd = std::env::current_dir().ok();
    normalize_home_in(raw?, home, cwd.as_deref())
}

/// [`normalize_home`] 의 순수한 절반(시험이 부른다) — `~user` 는 이 상자의 사용자 표로 푼다.
pub fn normalize_home_in(
    raw: PathBuf,
    home: Option<&std::path::Path>,
    cwd: Option<&std::path::Path>,
) -> Option<PathBuf> {
    normalize_home_with(raw, home, cwd, &|name| user_home_dir(name, home))
}

/// [`normalize_home_in`] 에 **사용자 홈 찾기**를 밖에서 주는 판(시험이 가짜 사용자 표를 준다).
///
/// 정본 `os.path.expanduser` 의 `~user` 갈래: 첫 구분자까지가 이름이고, 그 사용자가 없으면 **펴지
/// 않는다**(그 글자 그대로 — 뒤의 `abspath` 가 지금 디렉터리에 잇는다).
pub fn normalize_home_with(
    raw: PathBuf,
    home: Option<&std::path::Path>,
    cwd: Option<&std::path::Path>,
    user_home: &dyn Fn(&str) -> Option<PathBuf>,
) -> Option<PathBuf> {
    use std::path::Component;
    let text = raw.to_string_lossy().into_owned();
    let is_sep = |c: char| c == '/' || (cfg!(windows) && c == '\\');
    let expanded = match (text.as_str(), home) {
        ("~", Some(h)) => h.to_path_buf(),
        (t, Some(h)) if t.starts_with("~/") || (cfg!(windows) && t.starts_with("~\\")) => {
            h.join(&t[2..])
        }
        (t, _) if t.starts_with('~') && t.len() > 1 => {
            let end = t[1..].find(is_sep).map_or(t.len(), |i| i + 1);
            match user_home(&t[1..end]) {
                Some(dir) => {
                    let rest = t[end..].trim_start_matches(is_sep);
                    if rest.is_empty() { dir } else { dir.join(rest) }
                }
                None => raw,
            }
        }
        _ => raw,
    };
    let absolute = if expanded.is_absolute() {
        expanded
    } else {
        cwd?.join(expanded)
    };
    let mut out = PathBuf::new();
    for part in absolute.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    Some(out)
}

/// `~name` 의 홈 — 정본 `os.path.expanduser` 와 같은 자리에서 찾는다(pytmux-643).
///
/// - POSIX: `pwd.getpwnam(name).pw_dir`(libc `getpwnam` — 이 크레이트는 외부 의존 0개라 선언만
///   직접 한다. 구조체는 OS 마다 `pw_dir` 앞의 칸이 달라 두 갈래다). 없으면 `None`.
/// - Windows: 정본(파이썬 3.8+)은 사용자 표를 안 묻고 **지금 홈의 부모 + 이름**으로 짓는다
///   (이름이 지금 사용자면 지금 홈).
fn user_home_dir(name: &str, home: Option<&std::path::Path>) -> Option<PathBuf> {
    if name.is_empty() {
        return None;
    }
    #[cfg(windows)]
    {
        let home = home?;
        if home.file_name().is_some_and(|n| n.to_string_lossy() == name) {
            return Some(home.to_path_buf());
        }
        return Some(home.parent()?.join(name));
    }
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        let _ = home;
        posix_user_home(name)
    }
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    {
        let _ = home;
        None
    }
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn posix_user_home(name: &str) -> Option<PathBuf> {
    use std::ffi::{CStr, CString};
    use std::os::raw::c_char;
    // `struct passwd` 의 앞머리(우리가 읽는 `pw_dir` 까지) — 나머지 칸은 안 읽는다.
    #[cfg(target_os = "macos")]
    #[repr(C)]
    #[allow(dead_code)]
    struct Passwd {
        pw_name: *mut c_char,
        pw_passwd: *mut c_char,
        pw_uid: u32,
        pw_gid: u32,
        pw_change: i64,
        pw_class: *mut c_char,
        pw_gecos: *mut c_char,
        pw_dir: *mut c_char,
    }
    #[cfg(target_os = "linux")]
    #[repr(C)]
    #[allow(dead_code)]
    struct Passwd {
        pw_name: *mut c_char,
        pw_passwd: *mut c_char,
        pw_uid: u32,
        pw_gid: u32,
        pw_gecos: *mut c_char,
        pw_dir: *mut c_char,
    }
    unsafe extern "C" {
        fn getpwnam(name: *const c_char) -> *mut Passwd;
    }
    let cname = CString::new(name).ok()?;
    // SAFETY: `getpwnam` 은 정적 버퍼를 돌려준다 — 곧바로 `pw_dir` 을 복사하고 포인터를 버린다
    // (이 함수는 기동 때 한 번 불리는 경로라 재진입 경합이 없다).
    unsafe {
        let entry = getpwnam(cname.as_ptr());
        if entry.is_null() || (*entry).pw_dir.is_null() {
            return None;
        }
        let dir = CStr::from_ptr((*entry).pw_dir).to_string_lossy().into_owned();
        Some(PathBuf::from(dir))
    }
}

fn home_dir() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
}

/// tmux 표기의 키 하나(`C-a`·`ctrl+b`·`M-x`)를 중립 키로.
///
/// 파이썬 클라의 `_tmux_key_to_textual` 이 받는 표기 중 **prefix 로 쓸 수 있는 것만**
/// 읽는다 — prefix 는 글자 하나 + 수정키다(특수키를 prefix 로 두는 사람은 없고, 받아 두면
/// 그 조합을 패널에 못 보내는 길이 생긴다).
pub fn parse_key(token: &str) -> Option<(Key, Mods)> {
    let mut rest = token.trim();
    let mut ctrl = false;
    let mut alt = false;
    loop {
        let lower = rest.to_ascii_lowercase();
        let stripped = if let Some(r) = lower.strip_prefix("c-").or(lower.strip_prefix("ctrl-")) {
            ctrl = true;
            r.len()
        } else if let Some(r) = lower.strip_prefix("ctrl+") {
            ctrl = true;
            r.len()
        } else if let Some(r) = lower
            .strip_prefix("m-")
            .or(lower.strip_prefix("alt-"))
            .or(lower.strip_prefix("alt+"))
        {
            alt = true;
            r.len()
        } else {
            break;
        };
        rest = &rest[rest.len() - stripped..];
    }
    let mut chars = rest.chars();
    let c = chars.next()?;
    if chars.next().is_some() {
        return None; // 글자 하나가 아니다(특수키 이름 등)
    }
    // 수정키가 하나도 없으면 prefix 로 쓸 수 없다 — 그 글자를 영영 못 치게 된다.
    if !ctrl && !alt {
        return None;
    }
    Some((
        Key::Char(c.to_ascii_lowercase()),
        Mods {
            ctrl,
            alt,
        },
    ))
}

#[cfg(test)]
#[path = "config_tests.rs"]
mod tests;

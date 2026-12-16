//! 서버가 부는 **기능 표면**(팔레트·메뉴·설정에 서는 줄 — 설계 Tier A)의 화면쪽 그림자.
//!
//! 설계 = 트래커 `pytmux/plugin_compat_textual_gui_2026-08-01` §4.1 · §8(옛 이름 — 그때는
//! 이 줄들을 «플러그인이 기여한 것» 이라 불렀다. 플러그인 개념은 2026-12 에 걷혔다 ·
//! `pytmux/plugin_removal_scenario_2026-12-06` · S15a pytmux-814).
//!
//! ⚠ 와이어 칸 이름은 그대로 `status.plugin_surface` 다 — 역사적 이름이고 혼합 판 호환
//! 때문에 안 바꾼다(D1 · pytmux-818 · `proto::message` 머리말). 이 모듈의 Rust 이름만
//! 개념을 따라 `Feature*` 로 옮겼다.
//!
//! # 왜 `proto` 가 받는 표면과 같은 모양이 여기 한 벌 더 있나
//!
//! 계층 때문이다. `proto` 가 `base` 를 의존하므로(액션→명령 표) 반대 방향은 순환이다.
//! 그래서 **뷰가 옮겨 담는다** — `TabFacts`·`MenuToggles` 와 같은 갈래이고, 옮겨 담는
//! 코드는 `proto` 쪽 `From` 한 곳뿐이다. 화면 로직(무엇이 목록에 서고, 어느 탭에 걸리고,
//! 어느 줄이 이미 우리 것인가)은 전부 이 타입 위에 선다.
//!
//! # 이 모듈이 지키는 것 — "같은 목록을 보는가"
//!
//! 정본 클라는 같은 자료를 정적 표(`tooltable`)에서 바로 읽어 팔레트·메뉴·설정에 **끼운다**.
//! 우리는 그 자료를 소켓으로 받아 같은 자리에 끼워야 하는데, 두 경로가 생기는 순간
//! 갈라질 수 있다. 갈라지는 모양은 셋이고 전부 실제로 났다:
//!
//! 1. **두 번 선다** — `clock-mode`·`calendar-mode`·`prompt-clear` 셋은 우리가 이미
//!    네이티브로 든 이름인데(`PALETTE`) 서버 목록에도 있어 팔레트에 두 줄이 됐다(그 넷째
//!    `auto-resume` 은 pytmux-526 에서 걷혔다). [`FeatureSurface::palette_rows`] 가 `PALETTE` 에
//!    든 이름을 걸러 낸다 — 그런 이름의 전수(지금 열넷)는 `category_conformance` 의
//!    `NATIVE_PLUGIN_COMMANDS` 가 정확히 잰다. 서버 표면은 여전히 GUI 의 정본이다
//!    (pytmux-807 S08 — 정본 클라는 같은 자료를 정적 표 `tooltable` 로 읽는다).
//! 2. **탭이 없어 안 보인다** — 기능이 낸 분류(`탐색`·`Perforce`)는 정적 탭 표에 없어
//!    그 명령들이 `전체` 탭에서만 보였다. [`FeatureSurface::palette_cats`] 가 이어 붙인다.
//! 3. **없는데 남는다** — 메뉴의 그 줄들이 정적 표였을 때는 서버가 그 기능을 안 실어도
//!    화면에 남았다. 이제 줄의 출처가 서버다.

use crate::config::{SETTINGS, SETTINGS_CATS, Setting};
use crate::keymap::{Action, PALETTE, PALETTE_CATS};

/// 서버 표면의 팔레트 한 줄.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FeatureCommand {
    pub name: String,
    pub desc: String,
    pub cat: String,
}

impl FeatureCommand {
    /// 현재 로케일의 설명. 이름으로 찾고, 번역이 없으면 서버에서 받은 원문을 쓴다(pytmux-971).
    pub fn display_desc(&self) -> &str {
        crate::i18n::tool_desc(&self.name, &self.desc)
    }
}

/// 서버 표면의 메뉴 한 줄. `key` 는 **그 기능의 명령 이름**이다(정본 계약).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FeatureMenuItem {
    pub key: String,
    pub label: String,
}

/// 서버 표면의 설정 한 줄 — 코어 설정과 **같은 화면에 같은 모양**으로 선다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FeatureSetting {
    pub key: String,
    pub cat: String,
    /// `bool`·`enum`·`link` 등(정본 `clientutil.SETTINGS` 의 `type`).
    pub kind: String,
    /// `enum` 이면 고를 값들.
    pub values: Vec<String>,
}

/// 서버가 부는 기능 표면 한 벌.
///
/// 비어 있는 것과 **안 온 것**은 다르다 — 델타 프레임에는 이 자료가 없고, 그때 목록을
/// 지우면 그 줄들이 매 틱 깜빡인다. 그 판단은 `proto` 쪽(상태 병합)이 한다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FeatureSurface {
    pub commands: Vec<FeatureCommand>,
    /// 인자를 안 받는 명령 이름들.
    pub noarg: Vec<String>,
    pub menu_items: Vec<FeatureMenuItem>,
    pub settings: Vec<FeatureSetting>,
    /// 코어에 없던 설정 분류(좌측 세로탭에 이어 붙일 것). 순서가 뜻이라 리스트다.
    pub setting_cats: Vec<String>,
    /// 선택지 인자 명령(서버 표면 몫 · pytmux-634 · 서버 `plugin_surface.command_options`).
    pub command_options: Vec<FeatureCommandOption>,
}

/// 서버 표면의 선택지 명령 하나 — 정본 `command_options[name][0]` 의 선택지를 `(보임, 값)` 으로.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FeatureCommandOption {
    pub name: String,
    pub choices: Vec<(String, String)>,
    /// 지금 값이 실리는 status 칸 이름(정본 `command_option_current` 가 읽는 속성). 비면 미상.
    pub state: String,
}

/// 설정 화면의 한 줄이 어디서 왔나. 자리(index)는 **코어 뒤에 서버 표면**이 이어지는
/// 한 줄기라, 화면·키·사이드바가 같은 번호를 쓴다(정본 `settings_order` 와 같은 차례).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SettingsRow {
    Core(usize),
    Feature(usize),
}

/// 설정 한 줄의 실체(그리는 쪽이 값을 읽을 수 있게).
#[derive(Debug, Clone, Copy)]
pub enum SettingRef<'a> {
    Core(&'a Setting),
    Feature(&'a FeatureSetting),
}

impl FeatureSetting {
    /// 화면에 적을 값칸 — 지금 값을 모를 때(코어 [`Setting::display`] 와 **같은 어휘**를 쓴다).
    pub fn display(&self) -> crate::config::ValueDisplay {
        self.display_with(None)
    }

    /// 화면에 적을 값칸 — `cur` 는 지금 값(`on`·`off`·`idle` …).
    ///
    /// 값은 표면(줄의 모양)이 아니라 **status 칸**이 나른다 — 그 칸 이름이 선택지 명령의
    /// `state` 다(pytmux-634 · 정본 `setting_current` 가 같은 칸을 읽는다 · pytmux-926).
    /// 모르면(`None` · 그 칸이 아직 안 왔다) 모르는 것을 아는 척하지 않고 `?`(미상)로 둔다.
    pub fn display_with(&self, cur: Option<&str>) -> crate::config::ValueDisplay {
        use crate::config::ValueDisplay;
        match self.choices() {
            Some(choices) => ValueDisplay::Choices {
                labels: choices.iter().map(|v| crate::config::setting_value_label(v)).collect(),
                cur: cur.and_then(|c| choices.iter().position(|v| *v == c)),
            },
            None if self.kind == "link" => ValueDisplay::Link(crate::i18n::tc("setting", "열기")),
            None => ValueDisplay::Text {
                shown: format!("({})", crate::i18n::tc("setting", "미상(서버)")),
                unset: true,
            },
        }
    }

    /// 고를 수 있는 값들 — 정본 `_val_display`·`_cycle` 과 같은 차례(`bool` 은 `on`·`off`).
    /// 값이 없는 줄(링크·글)은 `None`.
    pub fn choices(&self) -> Option<Vec<&str>> {
        match self.kind.as_str() {
            "bool" => Some(vec!["on", "off"]),
            "enum" if !self.values.is_empty() => {
                Some(self.values.iter().map(String::as_str).collect())
            }
            _ => None,
        }
    }

    /// 지금 값(status 칸의 글자)을 이 줄의 값 하나로 — 선택지 밖이면 `None`(미상).
    ///
    /// `bool` 줄은 칸이 참/거짓이라 `on`/`off` 로 온다. `enum` 줄은 칸이 글자 그대로다
    /// (`claude_auto_redraw` = `off`·`idle`·`corruption` — 정본 `norm_redraw_mode` 가 그 셋 밖을
    /// `off` 로 접는데, 우리는 셋 밖을 «모른다» 로 둔다: 서버가 이미 접어 보낸다).
    pub fn current<'a>(&self, raw: Option<&'a str>) -> Option<&'a str> {
        let raw = raw?;
        self.choices()?.contains(&raw).then_some(raw)
    }

    /// `Enter`/`←→` — 정본 `SettingsScreen._cycle` 과 같은 규칙으로 **다음 값**을 고른다.
    ///
    /// 지금 값을 모르면 정본처럼 앞으로는 첫 값, 뒤로는 끝 값이다(`i = -1 if step > 0 else 0`).
    /// 값이 없는 줄은 `None` — 정본 `_cycle` 도 그 줄에 아무 일도 안 한다.
    pub fn pick_dir(&self, cur: Option<&str>, forward: bool) -> Option<String> {
        let choices = self.choices()?;
        let len = choices.len();
        let to = match cur.and_then(|c| choices.iter().position(|v| *v == c)) {
            Some(i) if forward => (i + 1) % len,
            Some(i) => (i + len - 1) % len,
            None if forward => 0,
            None => len - 1,
        };
        Some(choices[to].to_owned())
    }

    /// 값 낱말을 **직접 찍었다**(마우스) — 지금 값을 다시 찍으면 `None`(코어 `setting_pick_at` 과
    /// 같은 규칙: 이미 그 값인데 보내면 화면에 켜진 것을 눌렀는데 무언가 나간다).
    pub fn pick_at(&self, cur: Option<&str>, index: usize) -> Option<String> {
        let want = *self.choices()?.get(index)?;
        (cur != Some(want)).then(|| want.to_owned())
    }
}

/// 기능 설정 줄을 바꿀 때 서버로 나갈 것 — 정본 `apply_setting(desc, v)` 가 `send_cmd` 하는 그 액션.
///
/// # 왜 이름을 여기 적나 (pytmux-926)
///
/// 정본은 줄의 `cmd`(`claude-auto-yes on`)를 명령 줄로 돌리고, 그 줄을 액션으로 옮기는 규칙은
/// `pytmuxlib/claude/cmdmap.py` 한 벌이다. 우리가 같은 명령 줄을 `plugin_cmd` 로 보내도 서버의
/// 효과는 같지만 **원격 보기에서 갈린다** — `set_prompt_clear` 는 원격 탭을 보는 동안 상류로
/// 중계되는 액션인데 `plugin_cmd` 는 아니라, 보이지도 않는 로컬 패널이 조용히 바뀐다(§1.7-c 꼴).
/// 그래서 정본이 내는 **프레임 그대로**를 낸다. 이름이 cmdmap 과 갈리면 GUI 설정 효과 시험
/// (`session_view_feature_settings_tests` — 정본 `apply_setting` 이 낸 프레임 픽스처와 JSON 으로
/// 맞댄다)이 운다. 표에 없는 줄은 뷰가 명령 줄 그대로(`plugin_cmd`) 보낸다 — 서버의 cmdmap 이 푼다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FeatureSet {
    /// `{"action": action, "value": on}`.
    Toggle { action: &'static str, on: bool },
    /// `{"action": action, "value": value}`.
    Enum { action: &'static str, value: &'static str },
}

/// (줄 키, 서버 액션, `enum` 이면 값들). `bool` 줄은 값 칸이 비었다.
pub static FEATURE_SETTING_ACTIONS: &[(&str, &str, &[&str])] = &[
    ("claude-auto-yes", "set_claude_auto_yes", &[]),
    ("claude-auto-redraw", "set_claude_auto_redraw", &["off", "idle", "corruption"]),
    ("prompt-clear", "set_prompt_clear", &[]),
];

/// `key` 줄을 `value` 로 놓는 프레임. 표에 없는 줄·값이면 `None`(뷰가 명령 줄로 보낸다).
pub fn feature_set(key: &str, value: &str) -> Option<FeatureSet> {
    let (_, action, values) = FEATURE_SETTING_ACTIONS.iter().find(|(k, _, _)| *k == key)?;
    if values.is_empty() {
        return match value {
            "on" => Some(FeatureSet::Toggle { action, on: true }),
            "off" => Some(FeatureSet::Toggle { action, on: false }),
            _ => None,
        };
    }
    let value = values.iter().find(|v| **v == value)?;
    Some(FeatureSet::Enum { action, value })
}

impl SettingRef<'_> {
    /// 설정 파일·서버가 쓰는 정규 키(화면 이름은 `config::setting_label`).
    pub fn key(&self) -> &str {
        match self {
            SettingRef::Core(s) => s.key,
            SettingRef::Feature(s) => &s.key,
        }
    }

    pub fn cat(&self) -> &str {
        match self {
            SettingRef::Core(s) => s.cat,
            SettingRef::Feature(s) => &s.cat,
        }
    }
}

/// 이름이 우리 **코어 표에 이미 있나**(= 네이티브로 든 것).
///
/// 팔레트 이름이 `split-window -h` 처럼 플래그를 품기도 해 기본형으로 견준다
/// (적합성 테스트가 설명을 찾는 방식과 같아야 둘이 갈라지지 않는다).
pub fn native_action(name: &str) -> Option<Action> {
    PALETTE
        .iter()
        .find(|e| e.name.split(' ').next().unwrap_or(e.name) == name)
        .map(|e| e.action)
}

impl FeatureSurface {
    /// 팔레트에 **새로** 실을 줄들의 자리(걸러진 차례대로).
    ///
    /// 규칙 둘:
    /// - 코어 표에 이미 있는 이름은 뺀다 — 그 줄은 우리가 네이티브로 실행하고, 두 번
    ///   그리면 같은 이름 두 줄 중 하나만 동작하는 화면이 된다.
    /// - 거르는 규칙은 코어와 **같은 것**을 쓴다([`crate::keymap::palette_matches_surface`]).
    ///   두 목록이 다른 규칙으로 걸리면 같은 글자에 한쪽만 걸린다.
    pub fn palette_rows(&self, cat: Option<&str>, filter: &str) -> Vec<usize> {
        let rows = self
            .commands
            .iter()
            .map(|c| (c.name.as_str(), c.display_desc(), c.cat.as_str()));
        crate::keymap::palette_matches_surface(cat, filter, rows)
            .into_iter()
            .filter(|i| {
                self.commands.get(*i).is_some_and(|c| native_action(&c.name).is_none())
            })
            .collect()
    }

    /// 그 탭(분류)에 걸리는 줄 수 — 코어와 합쳐 탭줄에 적는 숫자다.
    pub fn palette_count(&self, cat: Option<&str>, filter: &str) -> usize {
        self.palette_rows(cat, filter).len()
    }

    /// 팔레트 **탭 차례** — 코어 탭 뒤에 서버 표면이 낸 분류를 등장 순서로 잇는다.
    ///
    /// 정본의 탭 차례가 `COMMANDS` + 서버 표면 명령의 카테고리 등장 순서라 같은 결과가
    /// 된다. 이 자리가 없으면 `탐색`(mdir·ncd)·`Perforce` 의 명령이 `전체` 탭에만 보인다.
    pub fn palette_cats(&self) -> Vec<&str> {
        let mut out: Vec<&str> = PALETTE_CATS.to_vec();
        for c in &self.commands {
            // 네이티브로 이미 든 줄은 분류를 새로 만들지 않는다(그 줄은 코어 탭에 있다).
            if native_action(&c.name).is_some() {
                continue;
            }
            if !out.iter().any(|have| *have == c.cat) {
                out.push(c.cat.as_str());
            }
        }
        out
    }

    /// 탭줄에 적을 개수 — `전체` 를 맨 앞에 둔 [`Self::palette_cats`] 차례다.
    ///
    /// 코어 개수만 세면 탭줄이 거짓말을 한다: `탐색` 탭에 mdir·ncd 두 줄이 보이는데
    /// 숫자는 `(0)` 이 된다. 코어 설명(`desc`)은 뷰가 준다(그 자료의 주인이 proto 다).
    pub fn palette_tab_counts<'d>(
        &self,
        filter: &str,
        desc: impl Fn(&'d str) -> Option<&'d str> + Copy,
    ) -> Vec<usize> {
        let all = crate::keymap::palette_matches_with(None, filter, desc).len()
            + self.palette_count(None, filter);
        std::iter::once(all)
            .chain(self.palette_cats().into_iter().map(|c| {
                crate::keymap::palette_matches_with(Some(c), filter, desc).len()
                    + self.palette_count(Some(c), filter)
            }))
            .collect()
    }

    /// 지금 탭에 걸린 것이 없으면 **결과가 있는 첫 탭**(0=`전체`) — 정본 `_rebuild` 와 같다.
    pub fn palette_tab_with_results<'d>(
        &self,
        now: usize,
        filter: &str,
        desc: impl Fn(&'d str) -> Option<&'d str> + Copy,
    ) -> usize {
        if filter.trim().is_empty() {
            return now;
        }
        let counts = self.palette_tab_counts(filter, desc);
        if counts.get(now).copied().unwrap_or(0) > 0 {
            return now;
        }
        counts.iter().position(|n| *n > 0).unwrap_or(now)
    }

    /// 설정 화면에 그릴 줄들 — **코어 뒤에 서버 표면**(정본 `settings_order` 와 같은 차례).
    pub fn settings_rows(&self) -> Vec<SettingsRow> {
        (0..SETTINGS.len())
            .map(SettingsRow::Core)
            .chain((0..self.settings.len()).map(SettingsRow::Feature))
            .collect()
    }

    /// 설정 줄 수(코어 + 서버 표면).
    pub fn settings_len(&self) -> usize {
        SETTINGS.len() + self.settings.len()
    }

    /// `row` 번째 설정 줄.
    pub fn setting_at(&self, row: usize) -> Option<SettingRef<'_>> {
        match SETTINGS.get(row) {
            Some(s) => Some(SettingRef::Core(s)),
            None => self.settings.get(row - SETTINGS.len()).map(SettingRef::Feature),
        }
    }

    /// 설정 **사이드바 차례** — 코어 분류 뒤에 서버 표면이 낸 분류(정본 `Claude`).
    pub fn setting_cats(&self) -> Vec<&str> {
        let mut out: Vec<&str> = SETTINGS_CATS.to_vec();
        for cat in &self.setting_cats {
            if !out.iter().any(|have| *have == cat) {
                out.push(cat.as_str());
            }
        }
        // 표면이 분류를 안 알려 줬는데 줄의 분류가 새 것일 수도 있다 — 줄이 어느 탭에도
        // 안 잡히면 화면에서 영영 안 보이므로 여기서 메운다.
        for s in &self.settings {
            if !out.iter().any(|have| *have == s.cat) {
                out.push(s.cat.as_str());
            }
        }
        out
    }

    /// `row` 번째 설정이 속한 분류의 사이드바 번호.
    pub fn setting_cat_of(&self, row: usize) -> Option<usize> {
        let cat = self.setting_at(row)?.cat().to_owned();
        self.setting_cats().iter().position(|c| *c == cat)
    }

    /// 그 분류의 **첫 줄** 자리(사이드바를 클릭했을 때 뛸 곳 — 정본 `_cat_first`).
    pub fn setting_cat_first(&self, cat: &str) -> Option<usize> {
        (0..self.settings_len()).find(|row| {
            self.setting_at(*row).is_some_and(|s| s.cat() == cat)
        })
    }

    /// `Tab`/`Shift+Tab` 으로 분류를 넘길 때 갈 줄. 끝에서 **돈다**(막다른 끝은
    /// "Tab 이 안 먹는다"로 읽힌다).
    pub fn setting_cat_step(&self, row: usize, forward: bool) -> usize {
        let cats = self.setting_cats();
        if cats.is_empty() {
            return row;
        }
        let now = self.setting_cat_of(row).unwrap_or(0);
        let len = cats.len();
        let next = if forward { (now + 1) % len } else { (now + len - 1) % len };
        self.setting_cat_first(cats[next]).unwrap_or(row)
    }
}

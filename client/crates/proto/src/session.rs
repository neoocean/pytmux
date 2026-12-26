//! 서버가 말해 준 것의 현재 상태.
//!
//! 서버는 메시지를 **점진적으로** 보낸다 — `layout` 이 배치를 바꾸고, 패널마다 `screen`
//! 이 오고, `status` 가 탭바를 갱신한다. 그래서 클라는 "지금 화면이 어떻게 생겼나"를
//! 스스로 누적해 들고 있어야 한다.
//!
//! # 서버가 권위다
//!
//! 명령을 보낸 뒤 로컬 상태를 낙관적으로 고치지 않는다. 서버 명령 테이블 대부분이
//! `FULL` 이라 **전체 재동기**가 뒤따라오므로, 기다리면 정확한 상태가 온다. 낙관적
//! 갱신은 두 상태가 어긋날 여지만 만든다.
//!
//! # UI 를 모른다
//!
//! 이 타입은 무엇을 그릴지 알지만 **어떻게 그릴지는 모른다**. GUI·TUI 가 같은 상태를
//! 각자의 엘리먼트로 그린다.

use std::collections::HashMap;

use base::i18n::{t, tf};

use crate::blocks::Block;
use crate::canvas::Canvas;
use crate::compose::compose_rows;
use crate::message::{
    BufferItem, Layout, PaneLayout, Screen, ServerMessage, TabPreview, TitleBar, Tree,
};
use crate::style::{CellStyle, Color, NamedColor};
use crate::tabs::TabBar;

/// 이력에 남기는 알림 개수. 넘으면 오래된 것부터 버린다.
pub const NOTICE_LIMIT: usize = 200;

/// 알림 등급 — 색과 기호를 정한다(파이썬 §10-8 과 같은 네 단계).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Severity {
    Ok,
    Info,
    Warn,
    Error,
}

impl Severity {
    /// 와이어의 `sev`. **모르는 값은 `Info`** 다 — 서버가 등급을 늘려도 클라가 안 깨진다.
    pub fn parse(value: Option<&str>) -> Self {
        match value {
            Some("ok") => Severity::Ok,
            Some("warn") => Severity::Warn,
            Some("error") => Severity::Error,
            _ => Severity::Info,
        }
    }

    /// 목록에 붙는 기호. 색은 뷰가 정하지만 기호는 여기서 — 두 뷰가 각자 고르면 같은
    /// 알림이 화면마다 달라 보인다.
    pub fn mark(self) -> &'static str {
        match self {
            Severity::Ok => "✓",
            Severity::Info => "·",
            Severity::Warn => "!",
            Severity::Error => "✕",
        }
    }

    /// 정본 `clientnotices._SPEC` 의 등급 이름(`ok`·`info`·`warn`·`error`) — 픽스처 대조용.
    pub fn canon_name(self) -> &'static str {
        match self {
            Severity::Ok => "ok",
            Severity::Info => "info",
            Severity::Warn => "warn",
            Severity::Error => "error",
        }
    }

    /// 하단 한 줄에 머무는 시간(밀리초) — 정본 `_SPEC[sev]["secs"]`(pytmux-641 ②). 답지
    /// `notice_levels.json` 과 `tests/notice_levels_conformance.rs` 가 맞댄다.
    pub fn auto_close_ms(self) -> u64 {
        match self {
            Severity::Ok | Severity::Info => 2_000,
            Severity::Warn => 3_000,
            Severity::Error => 5_000,
        }
    }

    /// 손으로 닫는 등급인가 — 정본 `_SPEC[sev]["dismissable"]`(`error` 만). 그 메시지가 떠
    /// 있으면 esc 하단 동선이 `msg` 로 준다(pytmux-638 ②).
    pub fn dismissable(self) -> bool {
        matches!(self, Severity::Error)
    }

    /// 정본 테마 색 이름(`_SPEC[sev]["theme"]`) — 뷰가 이 뜻을 자기 색으로 칠한다.
    pub fn theme_name(self) -> &'static str {
        match self {
            Severity::Ok => "success",
            Severity::Info => "primary",
            Severity::Warn => "warning",
            Severity::Error => "error",
        }
    }

    /// 정본 등급 넷(차례 = `clientnotices.SEVERITIES`).
    pub const ALL: [Severity; 4] = [Severity::Ok, Severity::Info, Severity::Warn, Severity::Error];
}

/// 알림 한 줄.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Notice {
    pub severity: Severity,
    pub text: String,
    /// 이 알림이 생긴 시각(`HH:MM:SS`). 이력의 값어치는 **언제**에 있다.
    pub at: String,
    /// 누가 낸 알림인가.
    pub source: Source,
}

/// 알림을 낸 쪽 — 정본 알림 이력의 출처 열과 같은 갈래다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Source {
    /// 이 클라가 낸 것(설정 다시 읽음·복사됨·끊김 …).
    Local,
    /// 서버가 보낸 것(`notice`·`error` 메시지).
    Server,
}

impl Source {
    /// 목록에 적을 낱말. 정본과 같은 소문자 영문이다 — 이 열은 **눈으로 훑는 표식**이라
    /// 번역하면 폭이 흔들리고 정렬이 깨진다.
    pub fn label(self) -> &'static str {
        match self {
            Source::Local => "local",
            Source::Server => "server",
        }
    }
}

impl Notice {
    /// 지금 시각을 찍어 만든다(`Local` 출처).
    pub fn new(severity: Severity, text: String) -> Self {
        Self::from(severity, text, Source::Local)
    }

    pub fn from(severity: Severity, text: String, source: Source) -> Self {
        Self { severity, text, at: crate::clock::now_text(), source }
    }

    /// 목록에 적을 한 줄 — `{기호} {시각} {출처} {글}`.
    ///
    /// 정본 알림 이력과 같은 열 구성이다(대조 문서 §8). 기호만 있고 시각·출처가 없으면
    /// "언제 무엇이 있었나"를 이력에서 못 읽는다 — 이력의 존재 이유가 그것이다.
    /// 출처는 `server` 가 가장 길어 6칸으로 맞춘다(열이 흔들리면 훑기가 안 된다).
    pub fn line(&self) -> String {
        format!("{} {} {:<6} {}", self.severity.mark(), self.at, self.source.label(), self.text)
    }
}

/// 기능이 기여한 **데이터 표면** — 서버가 실어 주는 명령·메뉴·설정
/// (설계 `docs/internal/PLUGIN_COMPAT_TEXTUAL_GUI_2026-08-01.md` Tier A).
///
/// # 왜 서버가 주나
///
/// 이 자료는 기능의 파이썬 훅이 돌려주는 것이고, 정본 클라는 자기 프로세스에서 바로
/// 부른다. 우리는 파이썬을 못 읽는다 — 그래서 **기능이 기여한 명령·메뉴 줄·설정이
/// 통째로 안 보였다**(mdir·ncd 같은 기능은 입구조차 없었다). 서버는 어차피 기능을
/// 로드하고 있으니 그 자료를 그대로 준다.
///
/// 비어 있는 것과 **안 온 것**은 다르다: 델타 프레임에는 이 키가 없고, 그때 목록을 지우면
/// 기능 기여가 매 틱 깜빡인다(`plugins` 개요와 같은 규칙).
///
/// # 왜 타입이 `base` 것인가 (2026-08-01, P2)
///
/// 화면 로직(무엇이 목록에 서고, 어느 탭에 걸리고, 어느 줄이 이미 우리 네이티브인가)이
/// `base::feature_surface` 에 있다. 여기 같은 모양을 한 벌 더 두면 **옮겨 담는 코드**가 생기고,
/// 옮겨 담는 코드는 필드가 늘 때 한쪽만 늘어난다. 파싱은 여기, 뜻은 저기.
pub use base::feature_surface::{FeatureCommand, FeatureMenuItem, FeatureSetting, FeatureSurface};

/// 격자 한 변의 상한(칸). 실제 창은 수백 칸이다 — 이 위는 서버 결함이지 화면이 아니다(G-1).
pub const MAX_GRID: u16 = 1024;
/// 쌓이는 스펙 판의 상한(G-4).
pub const MAX_PLUGIN_SCREENS: usize = 16;

/// 서버가 준 **화면 한 판**(설계 Tier C · P4).
///
/// ⚠ 이름의 `Plugin` 은 와이어 메시지 `plugin_screen` 을 옮긴 **역사적 이름**이다(S19 ·
/// pytmux-818 · D1 · [`crate::message`] 머리말). `PluginCells`·`PluginBadge`·`PluginRow` 등
/// 이 모듈의 `Plugin*` 와이어 타입과 `plugin_*` 접근자도 같은 까닭으로 남는다.
///
/// # 왜 스펙인가
///
/// `mdir`·`ncd`·`p4changes` 의 화면은 정본에서 Textual 위젯이다 — 우리는 그것을 띄울 수
/// 없다. 대신 기능이 **무엇을 그릴지**를 자료로 주고 우리는 두 모양(목록·글)만 그린다.
/// 그래서 기능은 파이썬 한 벌로 남고, 화면 흐름이 바뀌어도 우리를 안 고친다.
///
/// 모르는 `kind` 는 **조용히 버리지 않는다** — 그리는 쪽이 "이 클라는 이 화면을 아직 못
/// 그린다"를 사람에게 보인다(설계 §8-5).
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginScreen {
    #[serde(default)]
    pub id: String,
    /// 화면 모양. ⛔ **목록을 여기 적지 않는다** — 정본이 내는 것을 전수로 세는 자는
    /// `client/scripts/gen_screens.py` 이고, 그 픽스처를 읽는 적합성 테스트가
    /// "우리가 아는 것"과 대조한다(`tests/spec_screen_conformance.rs`).
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub hint: String,
    /// 꼬리줄 중 **스크롤될 때만** 붙는 토막(`↑↓ 스크롤` — pytmux-478 ⑵).
    ///
    /// # 왜 서버가 이걸 못 정하나
    ///
    /// 스크롤이 필요한지는 **뷰포트**가 정하고, 뷰포트를 아는 것은 각 클라뿐이다 —
    /// 서버는 이 판이 누구 화면에서 몇 줄로 그려지는지 모른다. 그래서 다 들어가는
    /// 판에서도 「↑↓ 스크롤」이 떴다: **할 수 없는 조작을 광고**하는 꼴이다.
    /// 서버는 두 토막을 따로 싣기만 하고, 붙일지는 우리가 정한다
    /// (`settle_spec_scroll` 이 이미 세운 「자리는 뷰가 잰다」와 같은 규약).
    ///
    /// ⚠ 붙일 자리는 **끝**이다. 그래야 토막이 나타나고 사라져도 꼬리줄의 나머지가
    /// 자리를 안 옮긴다.
    ///
    /// 비어 있으면 종전대로 [`hint`](Self::hint) 만 늘 붙는다(점진 채택).
    #[serde(default)]
    pub scroll_hint: String,
    // (정본 토큰 팝업의 탭 띠 `tabs` 와 그것을 그리고 돌리던 `visible_rows`·`tab_row`·
    //  `tab_neighbor`·`cyclable_tabs` 는 pytmux-885 · 토큰 은퇴 B6 에서 걷었다. 정본은 그 칸을
    //  더 싣지 않고, 옛 서버가 실어 와도 serde 가 모르는 칸으로 버린다.)
    #[serde(default)]
    pub rows: Vec<PluginRow>,
    #[serde(default)]
    pub text: String,
    /// 글 판의 **구역들**(§10-21ⓛ2) — 사이에 선을 긋는다.
    ///
    /// 경계를 아는 쪽은 기능이다(`p4 describe` 의 `Affected files ...` 는 p4 가 적은
    /// 글이지 우리 서식이 아니다). 그래서 나누는 것은 저쪽이 하고, 뷰는 **사이에 무엇을
    /// 그릴지**만 정한다 — GUI 는 실제 선, 정본은 선문자(테두리와 같은 갈림).
    ///
    /// 비어 있으면 종전대로 [`text`](Self::text) 한 덩이다(구버전 서버 호환).
    #[serde(default)]
    pub sections: Vec<String>,
    /// 실패했거나 비었을 때 화면에 적을 한 줄. **빈 목록과 실패는 다르다.**
    #[serde(default)]
    pub note: String,
    // (다열 판 `panel` 과 그 판만 싣던 칸 둘 — 열 수 `columns` · 판 아래 한 줄 `foot` — 은
    //  pytmux-1057 에서 걷었다. 그 모양을 내던 화면이 은퇴한 파일 관리자 `mdir` 하나였다. 옛
    //  서버가 실어 와도 serde 가 모르는 칸으로 버린다.)
    /// 판 **위** 한 줄 — Claude 판들의 공유 머리줄이 그 자리다. 비면 안 그린다.
    ///
    /// ⛔ [`note`](Self::note) 와 다른 것이다. 저것은 **실패·빈 목록**이라 평상시엔 비고,
    /// 이것은 평상시에 늘 있는 **자료**다.
    #[serde(default)]
    pub head: String,
    #[serde(default)]
    pub selected: usize,
    /// 키 → 기능 액션 이름. 이 표에 있는 키만 되돌려준다.
    #[serde(default)]
    pub keys: std::collections::BTreeMap<String, String>,
    /// 타이핑 찾기(pytmux-611·612). 없으면 표 밖 글자는 종전대로 삼킨다.
    #[serde(default)]
    pub typeahead: Option<PluginTypeahead>,
    /// 사람이 이 판을 **`Esc` 로 걷을 때** 서버에 보낼 액션(비면 안 보낸다 · pytmux-615).
    ///
    /// 정본 namesync 편집기는 `Esc` 에서 규칙을 **한꺼번에 저장**한다. 판을 걷는 것은 이
    /// 클라 혼자 하는 일이라(서버에 안 묻는다) 그 순간을 서버가 알 길이 이 칸뿐이다.
    #[serde(default)]
    pub on_close: String,
    /// `title`·`hint`·`note` 를 우리 로케일로 다시 지을 재료(있는 것만 온다).
    #[serde(default)]
    pub i18n: I18nMap,
}

impl PluginScreen {
    /// 제목 — **이 클라의 로케일로**.
    pub fn say_title(&self) -> String {
        i18n_say(&self.i18n, "title", &self.title)
    }

    /// 안내줄 — 이 클라의 로케일로.
    pub fn say_hint(&self) -> String {
        i18n_say(&self.i18n, "hint", &self.hint)
    }

    /// 스크롤될 때만 붙는 토막 — 이 클라의 로케일로.
    pub fn say_scroll_hint(&self) -> String {
        i18n_say(&self.i18n, "scroll_hint", &self.scroll_hint)
    }

    /// 이 판의 꼬리줄 — `scrolls` 면 스크롤 토막까지 붙인 것.
    ///
    /// ⛔ **붙이는 규칙이 한 자리라야 한다.** 그리는 쪽에서 각자 이으면 두 판이 다른
    /// 구분자를 쓰거나 한쪽만 토막을 빠뜨린다 — 정본도 같은 규칙(`· ` 로 끝에)이다.
    pub fn hint_line(&self, scrolls: bool) -> String {
        let hint = self.say_hint();
        let tail = self.say_scroll_hint();
        match (scrolls && !tail.is_empty(), hint.is_empty()) {
            (false, _) => hint,
            (true, true) => tail,
            (true, false) => format!("{hint} · {tail}"),
        }
    }

    /// 빈/실패 한 줄 — 이 클라의 로케일로.
    pub fn say_note(&self) -> String {
        i18n_say(&self.i18n, "note", &self.note)
    }

    /// 판 위 머리줄 — 이 클라의 로케일로.
    pub fn say_head(&self) -> String {
        i18n_say(&self.i18n, "head", &self.head)
    }

    /// **글 판(`text`)의 본문** — 이 클라의 로케일로.
    ///
    /// # 왜 `text` 만 오래 번역이 안 됐나
    ///
    /// 제목·안내·한 줄은 처음부터 `say_*` 를 탔는데 본문은 아니었다. 그때 이 칸에
    /// 오던 것이 한도 막대(옛 `usage-panel` · pytmux-884 에서 걷었다)처럼 **자료**뿐이라 번역할 것이 없었기
    /// 때문이다. 산문이 오는 첫 판(원격 제어 · pytmux-2 잔여)에서 그 전제가 깨졌다.
    ///
    /// ⚠ **`prompt` 판의 `text` 는 여기로 오면 안 된다.** 그 칸은 입력의 **초기값**
    /// (지금 규칙·지금 경로)이라 사람이 친 자료다 — 번역하면 사람이 저장한 글이
    /// 저장할 때마다 달라진다. 그래서 이 함수는 글 판 렌더 한 자리에서만 부른다.
    ///
    /// 자료가 와도 안전하다: 카탈로그에 없는 글은 `t()` 가 그대로 돌려준다.
    ///
    /// # 줄마다의 재료 `line<줄 번호>` (pytmux-1046)
    ///
    /// 본문이 거의 다 **자료**이고 그 사이 몇 줄만 **말**인 판이 있다 — 턴 상세 판의 구분줄
    /// (`──── 도구 3 ────`)이 그렇다. 그런 본문은 통째로는 원문 키가 못 되고(자료가 매번
    /// 다르다), 통째의 재료(`i18n["text"]`)로도 못 싣는다: 답 전문까지 인자가 돼 글이 두 번
    /// 실리고 [`base::i18n::tf`] 의 순차 치환이 자료 안의 `{…}` 를 건드린다.
    ///
    /// 그래서 서버는 **말인 줄만** 줄 번호(0 부터 · `\n` 으로 센다)로 재료를 싣는다 — 줄의 칸을
    /// `col<차례>` 로 싣는 것([`PluginRow::say_cols`])과 같은 모양이다. 재료가 없는 줄은
    /// 자료라 **손대지 않는다**(`t()` 도 안 건다 — 프롬프트 한 줄이 우연히 카탈로그의 글과
    /// 같다고 번역되면 안 된다). 통째의 재료가 함께 오면 그것이 이긴다(종전 그대로).
    pub fn say_text(&self) -> String {
        let whole = self.i18n.get("text").is_some_and(|p| !p.fmt.is_empty());
        if whole || !self.i18n.keys().any(|k| k.starts_with("line")) {
            return i18n_say(&self.i18n, "text", &self.text);
        }
        let said: Vec<String> = self
            .text
            .split('\n')
            .enumerate()
            .map(|(i, line)| {
                let field = format!("line{i}");
                match self.i18n.get(&field) {
                    Some(p) if !p.fmt.is_empty() => i18n_say(&self.i18n, &field, line),
                    _ => line.to_owned(),
                }
            })
            .collect();
        said.join("\n")
    }

    /// 글 판의 구역들 — **이 클라의 로케일로**(§10-21ⓛ2).
    ///
    /// 구역이 없으면 본문 한 덩이를 그대로 한 구역으로 준다. 그래서 뷰는 갈래를 하나만
    /// 알면 된다(있으면 사이에 선, 없으면 통짜 — 두 길을 뷰가 다시 가르지 않는다).
    pub fn say_sections(&self) -> Vec<String> {
        if self.sections.is_empty() {
            let body = self.say_text();
            return if body.is_empty() { Vec::new() } else { vec![body] };
        }
        // 구역 본문은 **자료**(p4 출력)라 번역 대상이 아니다 — `text` 와 달리 카탈로그를
        // 안 지난다. 그 판정은 이 칸을 채우는 기능이 한다.
        self.sections.clone()
    }

    /// `Enter` 에 걸린 기능 액션 이름(없으면 이 화면의 Enter 는 뜻이 없다).
    ///
    /// # 왜 뷰가 `keys["enter"]` 를 직접 안 읽나
    ///
    /// 계층 게이트(`scripts/check_layering.sh`)가 뷰 코드의 **키 이름 문자열**을 막는다.
    /// 그 규칙의 뜻은 "키 목록을 뷰가 따로 적기 시작하면 두 클라가 갈린다"이고, 여기
    /// `"enter"` 는 서버 스펙의 어휘이지 우리 키맵이 아니지만 — 그 구분을 사람 눈에
    /// 맡기면 규칙이 흐려진다. **어휘를 아는 곳을 하나로** 둔다.
    pub fn enter_action(&self) -> Option<&str> {
        self.keys.get("enter").map(String::as_str)
    }

    /// 그 **글자 키**에 걸린 액션(설계 P5). 스펙이 자기 키를 정하므로 기능마다
    /// 다른 손이 생긴다 — `ncd` 의 `c`(여기로 cd)가 그 첫 자리다.
    ///
    /// 화면 밖 키(닫기 등)와 겹칠 걱정은 없다: 이 표에 있는 글자만 우리가 먹는다.
    pub fn char_action(&self, c: char) -> Option<&str> {
        self.keys.get(&c.to_string()).map(String::as_str)
    }

    /// 그 **키**에 걸린 액션 — 글자와 **이름 있는 키**를 한 자리에서 본다(pytmux-11 B).
    ///
    /// # 왜 글자만으로는 부족했나
    ///
    /// 스펙의 키 표는 오래 글자뿐이었다(`ncd` 의 `c`). 그런데 트리는 `←→` 로 접고 펴는
    /// 것이 손버릇이고, 그 둘은 글자가 아니다 — 이름을 못 실으면 화면이 트리가 될 수
    /// 없다. 그래서 어휘를 **몇 개의 이름**까지 넓혔다.
    ///
    /// ⚠ 넓힌 것은 **여기까지**다. `↑↓`·`Enter`·`Esc` 는 목록 화면의 뜻이 이미 정해져
    /// 있어(고르기·확정·닫기) 스펙이 뺏으면 판마다 손이 달라진다.
    pub fn key_action(&self, key: base::Key, mods: base::Mods) -> Option<&str> {
        // `Alt+글자` — 정본 mdir 의 정렬(`Alt+N/E/S/T/O`)·마스크(`Alt+F`)가 그 손이다.
        // 글자 키로 옮기면 손버릇이 갈리고, 이미 `t`(태그)가 정렬의 `t`(시각)와 부딪힌다.
        // 글자는 **글자 그대로** 찾는다(`ncd` 의 `c`·mdir 의 `+`·`\` — 종전 어휘 그대로).
        // 공백은 아래 이름(`space`)으로 간다 — 정본 Textual 의 이름이 그것이다.
        if mods == base::Mods::NONE
            && let base::Key::Char(c) = key
            && c != ' '
        {
            return self.char_action(c);
        }
        // ⛔ **목록 판의 뜻이 이미 정해진 키**는 스펙이 못 가져간다 — ↑↓·Tab·Home/End·
        //   PgUp/PgDn·Esc·(수정자 없는) Enter. 판마다 그 손이 달라지면 고르기·닫기가
        //   판마다 갈린다. `Enter` 는 [`enter_action`](Self::enter_action) 길로 간다.
        if mods == base::Mods::NONE
            && matches!(
                key,
                base::Key::Up
                    | base::Key::Down
                    | base::Key::Tab
                    | base::Key::BackTab
                    | base::Key::Home
                    | base::Key::End
                    | base::Key::PageUp
                    | base::Key::PageDown
                    | base::Key::Escape
                    | base::Key::Enter
            )
        {
            return None;
        }
        // ★ 나머지는 **core 의 이름 표가 짓는다**(`binding_name_with`) — `space`·`insert`·
        //   `delete`·`backspace`·`shift-enter`·`ctrl-o`·`ctrl-enter`·`alt-c`·`f10`(pytmux-611).
        //   종전에는 이 함수가 글자·←→·F-키·`alt-글자` 만 이름으로 알아서, 정본 mdir 의
        //   Space(태그)·Insert(복사)·Delete(삭제)·Shift+Enter/Ctrl+O(새 패널)가 **스펙에
        //   실을 수조차 없었다**(공통 뿌리). 여기서 이름을 다시 적으면 어휘가 두 벌이 되고,
        //   갈리는 순간 그 키만 조용히 안 먹는다.
        let name = base::keys::binding_name_with(key, mods)?;
        self.keys.get(&name).map(String::as_str)
    }

    /// `@` 로 시작하는 액션 = **이 클라의 손**(pytmux-615 — 정본 namesync 의 `j`/`k`).
    ///
    /// 서버에 보낼 뜻이 없으니 core 의 그 키로 바꿔 누른다. `Some(None)` 은 «`@` 이름인데
    /// 모르는 것»(보내지 않고 버린다), `None` 은 «서버로 보낼 보통 액션»이다.
    /// 어휘는 여기 한 자리다 — 계층 게이트가 뷰에 키 이름 글자를 못 적게 막는다.
    pub fn local_key(act: &str) -> Option<Option<base::Key>> {
        let local = act.strip_prefix('@')?;
        Some(match local {
            "down" => Some(base::Key::Down),
            "up" => Some(base::Key::Up),
            _ => None,
        })
    }

    /// 물음·확인 화면에 적을 글 — **첫 줄이 물음이고 나머지가 상세**다.
    ///
    /// # 왜 여기 있나
    ///
    /// 종전에는 `confirm`·`prompt` 를 열 때 스펙의 `title`·`note` 를 **아무도 안 읽어서**,
    /// 사람에게는 "서버가 물었다:" 한 줄과 예/아니오 버튼만 보였다. 무엇을 지우는지
    /// 모른 채 누르는 화면이 되돌릴 수 없는 것 앞에 서 있던 셈이다(`Prompt::question` 의
    /// SpecAsk 주석은 이미 "문구의 주인은 기능"이라고 적고 있었는데 배선이 없었다).
    ///
    /// 어휘를 아는 곳을 하나로 둔다 — 뷰가 `title`/`note` 를 따로 이어 붙이기 시작하면
    /// 같은 물음이 화면마다 달라 보인다(`enter_action` 과 같은 규율).
    pub fn ask_text(&self) -> String {
        let mut out = self.title.clone();
        if !self.note.is_empty() {
            if !out.is_empty() {
                out.push('\n');
            }
            out.push_str(&self.note);
        }
        out
    }

    /// 이 화면이 **고르는 화면**인가(목록·다열). 아니면 읽거나 답하는 화면이다.
    /// (표 `table`·폼 `form` 은 pytmux-1056 에서 걷었다 — 정본이 그 모양을 더는 안 낸다.)
    ///
    /// core 는 스펙을 안 들으므로 뷰가 이 값을 넘겨 준다(`open_spec_view`).
    pub fn is_selectable(&self) -> bool {
        matches!(self.kind.as_str(), "list")
    }
}

/// 기능이 화면에 얹는 글자들(설계 Tier B · P3).
///
/// # 왜 `dim` 이 따로 있나
///
/// 시계는 패널을 **덮되 뒤가 비쳐 보인다**. 그 흐리게 하기는 새 글자를 얹는 것이 아니라
/// **이미 있는 셀을 바꾸는** 일이라 런으로 못 나른다 — 화면을 들고 있는 쪽만 할 수 있다.
/// 서버는 "어느 패널이 덮였나"만 말하고 계산은 각 클라가 자기 방식으로 한다.
#[derive(Debug, Clone, Default, PartialEq, serde::Deserialize)]
pub struct PluginCells {
    /// `content`(내용 장식) | `overlay`(패널 덮기) — 정본의 그리기 순서 그대로다.
    #[serde(default)]
    pub layer: String,
    /// 뒤를 흐리게 할 패널 id 들.
    #[serde(default)]
    pub dim: Vec<u64>,
    #[serde(default)]
    pub runs: Vec<PluginRun>,
    /// 누를 수 있는 자리들(달력의 `‹`/`›`). **뜻은 안 온다** — 우리는 `do` 를 그대로
    /// 되돌려 보낼 뿐이고 그것이 무슨 일인지는 기능이 정한다(설계 §4.4).
    #[serde(default)]
    pub zones: Vec<PluginZone>,
    /// 그 오버레이가 가져가는 키들. 오버레이가 **활성 패널**에 떠 있을 때만 가로챈다 —
    /// 패널이 이미 덮여 있으니 셸 입력을 가리지 않는다(정본도 같은 규칙이다).
    #[serde(default)]
    pub keys: Vec<PluginKey>,
}

/// 누를 수 있는 자리 하나. 좌표는 런과 같은 **창 절대 좌표**다.
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginZone {
    #[serde(default)]
    pub x: i64,
    #[serde(default)]
    pub y: i64,
    #[serde(default)]
    pub w: i64,
    #[serde(default)]
    pub h: i64,
    #[serde(default)]
    pub pane: i64,
    /// 어느 오버레이의 자리인가(서버가 찍어 준다). 되돌려 보낼 때 그대로 싣는다.
    #[serde(default)]
    pub name: String,
    /// 서버에 되돌려 줄 이름. 우리는 뜻을 모른다.
    #[serde(default, rename = "do")]
    pub act: String,
    /// 누르면 열 **스펙 화면 이름**(비었으면 이 자리는 화면을 여는 자리가 아니다).
    ///
    /// 자리가 셋으로 갈리는 이유는 되돌려 보내는 길이 다르기 때문이다: 달력 화살표는
    /// 그 오버레이의 **상태**를 바꾸니 `plugin_overlay_action` 으로 가고, Claude 의
    /// 권한모드·토큰 자리는 **화면**을 여니 `plugin_open` 으로 간다(pytmux-2 · 23).
    /// 배지의 [`PluginBadge::open`] 과 같은 규약이고, 서버는 마찬가지로 **그 화면이
    /// 실제로 있을 때만** 싣는다.
    #[serde(default)]
    pub opens: String,
    /// 누르면 **그 패널에 칠 글자**(비었으면 이 자리는 치는 자리가 아니다).
    ///
    /// 세 번째 갈래다(pytmux-2 잔여). 어떤 자리는 화면도 오버레이 상태도 아니고
    /// *"그 패널에 이것을 친다"* 가 전부다 — Claude busy footer 의 `esc to interrupt`
    /// 가 그렇고, 정본도 그 자리를 `send_input_pane(pid, ESC)` 한 줄로 처리한다.
    ///
    /// **뜻은 여전히 우리 것이 아니다.** `\x1b` 가 무슨 뜻인지는 패널 안 프로그램이
    /// 정하고, 우리는 서버가 정한 바이트를 그 패널로 넘긴다 — 사람이 그 자리에서
    /// ESC 를 친 것과 **같은 경로**다(`Outgoing::InputToPane`). 그래서 이 갈래에는
    /// 되돌려 보낼 이름도 회신도 없다: 다음 프레임의 패널 화면이 답이다.
    #[serde(default)]
    pub send: String,
    /// 정본 esc 하단 동선에 드는 자리인가(pytmux-604 — 활성 패널의 권한모드 footer `perm`).
    #[serde(default)]
    pub nav: bool,
}

/// 오버레이가 가져가는 키 하나. 이름은 이 클라의 표기다([`base::keys`] 의 `binding_name`).
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginKey {
    #[serde(default)]
    pub key: String,
    #[serde(default)]
    pub pane: i64,
    #[serde(default)]
    pub name: String,
    #[serde(default, rename = "do")]
    pub act: String,
}

/// 서버가 지은 글 한 조각을 **이 클라의 로케일로 다시 지을 재료**(로케일 ⓑ).
///
/// # 왜 글이 아니라 재료인가
///
/// 서버가 이미 지은 글(`text`)은 **서버 프로세스의 로케일**이다. 서버가 ko 면 영어
/// 사용자도 한국어를 본다. 고정 리터럴은 우리가 한국어 원문을 키로 번역해 이미 풀렸지만
/// (로케일 ⓐ), `{pct}%/5h 사용` 처럼 **자리가 있는 글**은 값이 매번 달라 원문이 키가
/// 못 된다. 그래서 원문 포맷과 값을 따로 받아 [`crate::i18n_say`] 가 `tf` 로 짓는다.
///
/// 파이썬 쪽 짝은 `pytmuxlib.i18n.phrase()` 다.
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct Phrase {
    /// 한국어 **원문 포맷**(`"{pct}%/5h 사용"`). 우리 카탈로그의 키이기도 하다 —
    /// 못 찾으면 이 원문이 그대로 보인다(우아한 degrade).
    #[serde(default)]
    pub fmt: String,
    /// 자리 값. 서버가 이미 문자열로 만들어 보낸다(수·시각의 표기 규칙은 서버 몫이다).
    #[serde(default)]
    pub args: std::collections::BTreeMap<String, String>,
}

/// 한 메시지 안의 **필드 이름 → 재료**. 필드마다 칸을 늘리는 대신 하나로 묶는다
/// (화면 스펙은 `title`·`hint`·`note` 셋이 있어 칸을 늘리면 여섯이 된다).
pub type I18nMap = std::collections::BTreeMap<String, Phrase>;

/// 필드 하나를 이 클라의 로케일로 읽는다. 재료가 없으면 **서버가 지은 글 그대로**다
/// (구버전 서버·번역 대상이 아닌 글 — 그래도 고정 리터럴은 `t()` 가 잡는다).
pub fn i18n_say(map: &I18nMap, field: &str, fallback: &str) -> String {
    match map.get(field) {
        Some(p) if !p.fmt.is_empty() => {
            let args: Vec<(&str, &str)> =
                p.args.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
            base::i18n::tf(&p.fmt, &args)
        }
        _ => base::i18n::t(fallback).to_owned(),
    }
}

/// 얹을 글자 한 덩어리. 자리는 **창 절대 좌표**다(서버가 패널 내용 영역으로 이미 옮겼다).
#[derive(Debug, Clone, Default, PartialEq, serde::Deserialize)]
pub struct PluginRun {
    #[serde(default)]
    pub x: i64,
    #[serde(default)]
    pub y: i64,
    #[serde(default)]
    pub text: String,
    /// `{"text": {"fmt": …, "args": …}}` — 이 런의 글을 우리 로케일로 다시 지을 재료.
    #[serde(default)]
    pub i18n: I18nMap,
    /// 서버가 화면 런에 쓰는 것과 **같은 축약 스타일**(`crate::style`). 새 표기가 아니다.
    #[serde(default)]
    pub style: crate::message::Style,
    /// 의미 색 이름(`{"f": "success"}`). 있으면 **이 클라의 테마**에서 풀어 그 자리를
    /// 덮는다 — 서버가 hex 를 실으면 서버가 UI 를 알게 된다(설계 §10 위험표).
    #[serde(default)]
    pub theme: ThemeRef,
}

/// 오버레이를 하나 켜거나 껐다 — 서버에 올려 보낼 사실.
///
/// `closed` 는 **같은 패널에서 밀려난 오버레이**다(한 패널엔 하나). 이것까지 올려야
/// 서버가 두 그림을 겹쳐 보내지 않는다 — 안 올리면 시계 위에 달력이 얹힌다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OverlayToggle {
    pub pane: i64,
    pub on: bool,
    pub closed: Option<String>,
}

/// 런이 싣는 **의미 색** — 전경/배경 각각의 이름(`success`·`foreground`).
///
/// 왜 이름인가: 색을 정하는 것은 **이 클라의 테마**다. 달력의 '오늘'은 강조색을
/// **배경**에 깔므로 전경만으로는 못 나른다 — 그래서 자리마다 이름을 따로 싣는다.
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct ThemeRef {
    #[serde(default)]
    pub f: Option<String>,
    #[serde(default)]
    pub b: Option<String>,
}

/// 상태줄에 붙는 **표식 한 칸**(설계 §1.2 의 ③ · P6).
///
/// 종전에는 이 자리가 통째로 비어 있었다 — `Badge` 열거형에 우리가 아는 다섯이
/// 박혀 있고, 정본의 `rec`·`model`·`usage`·`perm` 은 «기능이 채우는 칸이라 GUI 가
/// 못 그린다»는 말과 함께 빠져 있었다. 이제 **서버가 자료로 준다**: 우리는 글자와 의미
/// 색만 받아 칩으로 그린다. 기능을 지우면 배지도 함께 사라진다.
///
/// **누르는 자리는 `do` 가 정한다**([`open`](Self::open)). 종전에 여기 적혀 있던
/// «REC 의 캡처 정보 판을 GUI 가 못 열어 서버가 `do` 를 안 싣는다»는 사실이 아니었다 — 그 판은
/// 이미 있었고 배선만 빠져 있었다(pytmux-589). 그 REC 배지와 캡처 탭은 pytmux-930 에서 출력
/// 캡처와 함께 은퇴했다 — 옛 서버가 `rec` 배지를 실어 보내도 받지 않는다([`RETIRED_BADGES`]).
/// 은퇴한 기능의 상태줄 배지 — 기능 이름 또는 갈래(`kind`). 옛 서버가 실어 보내도 받지 않는다.
/// pytmux-930: 출력 캡처 `rec`(«REC» 칩 · 누르면 캡처 탭). 정본 다운스트림도 같은 이름을 버린다
/// (`serverremote._RETIRED_BADGE_KINDS`).
pub const RETIRED_BADGES: &[&str] = &["rec"];

#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginBadge {
    /// 이 배지를 낸 기능 이름(레지스트리가 찍는다).
    #[serde(default)]
    pub name: String,
    /// 보일 글자. 정본과 같은 문자열이라 좌우 여백까지 그대로 온다.
    ///
    /// ⚠ **직접 읽지 말고 [`PluginBadge::say`] 를 쓴다** — 이 값은 서버 로케일이다.
    #[serde(default)]
    pub text: String,
    /// 이 배지의 글을 우리 로케일로 다시 지을 재료(`{"text": …}`).
    #[serde(default)]
    pub i18n: I18nMap,
    /// 서버가 화면 런에 쓰는 것과 **같은 축약 스타일**. 새 표기가 아니다.
    #[serde(default)]
    pub style: crate::message::Style,
    /// 의미 색 이름 — 런과 같은 규약이다(hex 는 안 온다).
    #[serde(default)]
    pub theme: ThemeRef,
    /// 이 표식의 **갈래**(`model`·`usage`·`pending`·`warn`). 정본이 클릭존을 붙이는 데
    /// 쓰는 이름이고, 서버는 처음부터 실어 보내고 있었다.
    ///
    /// 우리는 이 값으로 **판단하지 않는다** — 무엇이 열리는지는 [`open`](Self::open) 이
    /// 말한다. 갈래를 보고 클라가 화면을 고르면 그 표가 서버와 갈리기 시작한다.
    #[serde(default)]
    pub kind: String,
    /// 누르면 돌 **명령 이름**(없으면 이 표식은 안 눌린다).
    ///
    /// 이름은 `:` 줄에 치는 것과 같은 어휘다. 뷰는 그것을 `:` 줄과 **같은 해석기**
    /// (`base::hooks::resolve`)에 먼저 넣어 이 클라의 명령이면 여기서 돌리고(종전 REC 의
    /// `status` = 정보 팝업 · pytmux-589 — pytmux-930 에서 은퇴), 아니면 뜻은 모른 채 그대로 `plugin_open` 으로
    /// 되돌려 보낸다(오버레이의 `do` 와 같은
    /// 규약 · 설계 §4.4: 행동은 서버가 정한다). 서버는 **그 이름을 받는 자리가 실제로
    /// 있을 때만** 싣는다: 안 그러면 눌리는 것처럼 보이고 아무 일도 안 나는 칸이 생긴다
    /// (`tests/test_screen_do_wiring.py` 가 잰다).
    #[serde(default, rename = "do")]
    pub open: String,
    /// 정본 esc 모드 **하단 동선**(`client._status_buttons`)에 드는 배지인가(pytmux-604) —
    /// 서버가 선언한다(usage — model 은 pytmux-884, rec 은 pytmux-930 에서 빠졌다). 우리는 [`kind`](Self::kind) 로 판단하지 않는다.
    #[serde(default)]
    pub nav: bool,
    /// 정본에서 **한 클릭존 · 한 esc 포커스 칸**으로 묶이는 배지들의 이름(pytmux-928) — 서버가
    /// 선언한다(ctx · 한도 = `usage`). 정본은 ctx 글과 한도 글을 한 세그먼트로 그려 «사용량»
    /// 포커스가 둘을 함께 칠한다. 동선의 칸은 여전히 `nav` 배지 하나이고, 강조만
    /// [`SessionState::nav_focus_group`] 이 이 이름으로 넓힌다. 빈 값 = 혼자다(옛 서버도 그렇다).
    #[serde(default)]
    pub zone: String,
}

impl PluginBadge {
    /// 보일 글자 — **이 클라의 로케일로**. `text` 를 직접 읽으면 서버 로케일이 샌다.
    pub fn say(&self) -> String {
        i18n_say(&self.i18n, "text", &self.text)
    }

    /// 누르면 열 서버 표면 명령(없으면 `None` — 그리기만 하는 표식이다).
    pub fn opens(&self) -> Option<&str> {
        (!self.open.is_empty()).then_some(self.open.as_str())
    }
}

impl PluginRun {
    /// 이 런의 글 — **이 클라의 로케일로**.
    ///
    /// ⚠ 로케일이 바뀌면 **폭도 바뀐다**(`세션 5h` ↔ `Session 5h`). 런은 좌표를 갖고
    /// 오므로 서버가 잰 폭과 어긋날 수 있다 — 그래서 지금은 **줄 하나가 통째로 한 런**인
    /// 자리에만 재료를 싣는다(그 줄은 옆에 붙는 것이 없어 밀 것도 없다).
    pub fn say(&self) -> String {
        i18n_say(&self.i18n, "text", &self.text)
    }
}

/// 목록 한 줄. `key` 는 **그 줄의 뜻**(CL 번호·파일 이름)이고 액션에 그대로 실어 보낸다 —
/// 자리(번호)로 가리키면 목록이 바뀔 때 엉뚱한 줄이 열린다.
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginRow {
    #[serde(default)]
    pub key: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub cols: Vec<String>,
    // (칸마다의 뜻 `coltags` 와 그것을 풀던 `col_level`·`proto::celltag`, 줄의 비율 막대 `bar`,
    //  고르개 힌트 `w`(`is_chooser`)는 pytmux-885 · 토큰 은퇴 B6 에서 걷었다 — 셋 다 정본 토큰
    //  팝업만 싣던 칸이다. 옛 서버가 실어 와도 serde 가 모르는 칸으로 버린다.)
    /// 이 줄이 **무엇인가** — 색을 정하는 의미 이름(`dir`·`hidden`·`tagged` …).
    ///
    /// # 왜 스타일이 아니라 이름인가 (pytmux-11·12 A)
    ///
    /// 제보: *"컬러 스킴 일치가 특히 중요하다."* 정본은 줄마다 색을 달리 칠하는데 그
    /// 판정이 Textual 화면 안에 있어 서버가 못 불렀고, 이 구조체에는 실을 칸도 없었다 —
    /// 그래서 네이티브 클라의 mdir 은 줄이 **전부 같은 색**이었다.
    ///
    /// 이제 서버가 **이름만** 싣는다. hex 를 실으면 서버가 UI 를 알게 된다(설계 §10). 값으로
    /// 바꾸는 것은 [`crate::rowtag`] 다. (그 파일 관리자는 pytmux-1057 에서 은퇴했고, 지금 이
    /// 칸을 채우는 것은 ncd 의 `cwd` 다.)
    ///
    /// 빈 문자열이면 특별한 뜻이 없다 — 그 줄은 기본색으로 뜬다.
    #[serde(default)]
    pub tag: String,
    /// 트리에서 이 줄의 **깊이**(0 = 뿌리). 목록형 화면은 0 이다.
    ///
    /// 들여쓰기를 **글자로 미리 넣지 않는** 이유(pytmux-11 B): 그러면 이름에 공백이
    /// 섞여 `label` 이 더는 자료가 아니게 되고, 타이핑 찾기·복사가 그 공백을 물고 간다.
    #[serde(default)]
    pub depth: u16,
    // (리셋 시각 `until` 과 그것을 굴리던 `countdown()` 은 pytmux-881 · 토큰 은퇴 B2 에서
    //  걷었다. 정본은 그 칸을 더 싣지 않고, 옛 서버가 실어 와도 serde 가 모르는 칸으로 버린다.)
    /// 펼침 상태 — `open`(펼침) · `shut`(접힘) · `""`(펼 것이 없다).
    ///
    /// 세 갈래인 이유: 접힘과 **잎**은 다르다. 둘을 하나로 묶으면 빈 디렉터리에도
    /// `▸` 가 붙어 눌러도 아무 일이 없는 화살표가 생긴다(정본이 그래서 셋을 가른다).
    #[serde(default)]
    pub expand: String,
    /// 이 줄의 **글**을 우리 로케일로 다시 지을 재료(`{"label": …}`).
    ///
    /// # 왜 칸(`cols`)처럼 그냥 번역하지 않나
    ///
    /// [`say_cols`](Self::say_cols) 가 적어 둔 갈림 그대로다: `label` 은 보통 **자료**라
    /// (파일 이름·CL 번호) 번역하면 `복사` 라는 이름의 파일이 `Copy` 로 보인다. 그런데
    /// 화면에 따라서는 그 자리가 **말**이다 — 권한모드 선택의 `auto — 모든 동작 자동
    /// 수락…`(pytmux-2)이 첫 사례다.
    ///
    /// 그래서 판정을 우리가 하지 않고 **기능이 실어 보낸다**: 재료가 오면 말이고,
    /// 안 오면 자료다. 오늘 이 칸을 채우는 화면은 권한모드 하나이고 mdir·ncd 의 이름은
    /// 종전 그대로 손대지 않는다.
    #[serde(default)]
    pub i18n: I18nMap,
    /// **타이핑 찾기**가 견줄 이 줄의 이름(pytmux-611·612). 비면 찾기가 이 줄을 건너뛴다.
    ///
    /// `label` 을 그대로 못 쓰는 이유: mdir 의 label 에는 태그 표식(`✓ `)과 `/` 가 붙고
    /// `..`·드라이브 줄은 정본 찾기가 **아예 안 본다**(`_MdirView._jump`). 무엇을 견줄지는
    /// 줄을 짓는 기능이 안다.
    #[serde(default)]
    pub find: String,
    /// 이 줄의 **이어지는 표시줄**들(pytmux-616) — 고르는 단위는 줄 하나 그대로이고
    /// 그림만 여러 줄이다(정본 `_HistView` 가 프롬프트 하나를 최대 N 줄로 펼친다).
    #[serde(default)]
    pub more: Vec<String>,
}

/// 판의 **타이핑 찾기** 선언(pytmux-611·612) — 없으면 그 판은 글자를 찾기로 안 쓴다.
///
/// 상태(친 글자)와 뛰기는 클라가 쥔다(`base::Screens`) — 한 글자마다 서버를 다녀오면
/// 정본의 「치는 대로 커서가 따라온다」가 지연만큼 갈린다. 서버는 **무엇을 찾나**(줄의
/// [`PluginRow::find`])와 **못 찾으면 누구에게 묻나**([`server`](Self::server))만 정한다.
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Deserialize)]
pub struct PluginTypeahead {
    /// 친 글자 앞에 붙일 말(정본 `찾기` — 서버가 로케일로 지어 보낸다).
    #[serde(default)]
    pub label: String,
    /// 찾기로 **안 먹는** 글자 — 정본 mdir `_RESERVED_CHARS` 중 키 표에 없는 것.
    #[serde(default)]
    pub reserved: String,
    /// 로컬에 없을 때 물을 액션(정본 ncd `request_nc_find`). 비면 안 묻는다.
    #[serde(default)]
    pub server: String,
    /// 서버에 물을 최소 글자 수(정본 ncd = 2).
    #[serde(default)]
    pub min: usize,
    /// `Esc` 가 찾기를 **먼저 지우나**(정본 mdir) — 아니면 늘 닫는다(정본 ncd).
    #[serde(default)]
    pub esc_clears: bool,
    /// 이 스펙이 **어느 질의의 답**인가(서버 찾기 회신의 메아리). 지금 친 글자와 다르면
    /// 커서를 안 옮긴다 — 정본 `apply_found` 의 「그새 더 쳤으면 무시」.
    #[serde(default)]
    pub query: String,
}

impl PluginRow {
    /// 줄의 글 — **말이면** 이 클라의 로케일로, 자료면 그대로.
    pub fn say_label(&self) -> String {
        match self.i18n.get("label") {
            Some(p) if !p.fmt.is_empty() => i18n_say(&self.i18n, "label", &self.label),
            // ⚠ `i18n_say` 의 폴백은 `t(fallback)` 이라 **번역한다** — 이름을 그리로
            // 흘리면 위 문단의 `복사` 문제가 그대로 돌아온다. 그래서 여기서 끊는다.
            _ => self.label.clone(),
        }
    }

    /// 부가 칸을 **이 클라의 로케일로**.
    ///
    /// # 왜 칸만인가 (2026-08-02p)
    ///
    /// `label` 은 **자료**다 — 파일 이름·디렉터리 이름·CL 번호. 거기에 `t()` 를 걸면
    /// `복사` 라는 이름의 파일이 `Copy` 로 보인다. 반대로 `cols` 는 기능이 **적은
    /// 말**이다(`<상위>`·`<드라이브>`·실패 사유). 그래서 번역은 칸에만 건다.
    ///
    /// 이 갈림이 없던 동안 `mdir` 의 `<상위>`·`<드라이브>` 는 영어 사용자에게 한국어로
    /// 떴다 — 카탈로그로 옮겨도 **서버 로케일**로 지어지므로 여기서 다시 짓지 않으면
    /// 그대로다(`title`·`hint`·`note` 만 [`i18n_say`] 를 거치고 있었다).
    pub fn say_cols(&self) -> Vec<String> {
        // ★ **자리가 있는 칸**은 재료(`i18n["col<i>"]`)로 다시 짓는다(pytmux-618) — `600초 이상`
        //   처럼 수가 붙은 글은 원문이 키가 못 돼 `t()` 로는 영어가 안 된다(설정 판의 cycle 값 ·
        //   경고 이력의 배지).
        self.cols
            .iter()
            .enumerate()
            .map(|(i, c)| match self.i18n.get(&format!("col{i}")) {
                Some(p) if !p.fmt.is_empty() => i18n_say(&self.i18n, &format!("col{i}"), c),
                _ => base::i18n::t(c).to_owned(),
            })
            .collect()
    }
}

/// `status` 가 실어 오는 **세션 전역 상태**(패리티 G6).
///
/// # 왜 따로 두나
///
/// 탭바는 탭마다의 것이고 이건 **지금 보고 있는 창 전체**의 것이다(줌·동기화·감시).
/// 파이썬 클라는 이걸 상태줄에 낱말로 붙인다 — 안 보이면 사용자는 자기가 줌 안에 있다는
/// 것도, 입력이 모든 패널로 복제되고 있다는 것도 모른다. **후자는 특히 위험하다.**
#[derive(Debug, Clone, Default, PartialEq)]
pub struct StatusFlags {
    /// 활성 패널이 창 전체로 확대돼 있는가.
    pub zoomed: bool,
    /// 입력이 창 안 모든 패널로 복제되는가(`synchronize-panes`).
    pub sync: bool,
    /// 활성 패널의 제목(서버가 OSC 로 받은 것).
    pub pane_title: String,
    /// 탭 이름을 서버가 자동으로 바꾸는가.
    pub auto_rename: bool,
    /// 패널 테두리에 제목을 항상 보이는가(서버 옵션 `pane-border-status`).
    pub border_status: bool,
    pub monitor_activity: bool,
    pub monitor_bell: bool,
    /// 패널 하나일 때도 테두리를 그리는가.
    pub single_border: bool,
    pub coalesce_repaints: bool,
    pub nest_auto_attach: bool,
    pub win_mouse_motion: bool,
    /// exit-empty 현재값(서버 전역 옵션 — 세션 0개면 서버 종료).
    ///
    /// `Option` 인 이유: 이 칸은 2026-07-30 에야 서버 status 에 실렸다(그 전엔
    /// 파이썬 클라도 '미상'). 구버전 서버는 안 보내는데, 기본 `false` 로 받으면
    /// 서버 기본(on)과 반대인 **거짓말**이 된다 — 모르면 모른다(`None` → `?`)고 둔다.
    pub exit_empty: Option<bool>,
    /// exit-bang 현재값(서버 전역 옵션 · pytmux-801). 모르면 `None`(구버전 서버).
    pub exit_bang: Option<bool>,
    /// shell-integration 현재값(서버 blocks 기능 옵션 · pytmux-791). 모르면 `None`(구버전 서버).
    pub shell_integration: Option<bool>,
    /// prompt-history-bar 현재값(pytmux-801) — 고정 프롬프트 바를 그릴지. 모르면 `None`
    /// (구버전 서버 — 그때는 종전대로 그린다).
    pub prompt_history_bar: Option<bool>,
    /// claude-restore 현재값(pytmux-974). 모르면 `None`.
    pub claude_restore: Option<bool>,
    /// VT 파서 백엔드 이름(서버 옵션). 서버가 안 보내면 빈 문자열이다.
    pub vt_parser: String,
    /// 공유 크기 규칙 이름(서버 옵션).
    pub window_size: String,
    /// 스크롤백 행 수(서버 옵션 — 새 패널부터). 서버가 안 보내면 빈 문자열이다.
    pub history_limit: String,
    /// 프롬프트 단위 클리어가 켜져 있나(claude-code 기능 — 완료마다 문서화+`/clear`).
    ///
    /// (토큰리밋 자동재개 `autoresume` 칸은 pytmux-526 에서 걷었다 — 옛 서버가 실어 보내도
    /// 읽지 않는다.) 서버가 활성 패널 기준으로 `status` 에 싣고, 기능이
    /// 없으면 칸이 안 와 `false` 다.
    pub prompt_clear: bool,
    // (출력 캡처(REC)의 `capture`·`capture_path`·`capture_size` 는 pytmux-930 에서 걷었다 — 옛
    //  서버가 실어 보내도 읽지 않는다.)
}

impl StatusFlags {
    /// `status` 메시지에서 뽑는다. 없는 필드는 기본값이다(구버전 서버 대비).
    pub fn from_status(status: &crate::message::Status) -> Self {
        let flag = |key: &str| {
            status
                .fields
                .get(key)
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false)
        };
        let text = |key: &str| {
            status
                .fields
                .get(key)
                .and_then(serde_json::Value::as_str)
                .unwrap_or_default()
                .to_owned()
        };
        Self {
            zoomed: flag("zoomed"),
            sync: flag("sync"),
            pane_title: status
                .fields
                .get("pane_title")
                .and_then(serde_json::Value::as_str)
                .unwrap_or_default()
                .to_owned(),
            auto_rename: flag("auto_rename"),
            border_status: flag("border_status"),
            single_border: flag("single_border"),
            coalesce_repaints: flag("coalesce_repaints"),
            nest_auto_attach: flag("nest_auto_attach"),
            win_mouse_motion: flag("win_mouse_motion"),
            exit_empty: status
                .fields
                .get("exit_empty")
                .and_then(serde_json::Value::as_bool),
            exit_bang: status
                .fields
                .get("exit_bang")
                .and_then(serde_json::Value::as_bool),
            shell_integration: status
                .fields
                .get("shell_integration")
                .and_then(serde_json::Value::as_bool),
            prompt_history_bar: status
                .fields
                .get("prompt_history_bar")
                .and_then(serde_json::Value::as_bool),
            claude_restore: status
                .fields
                .get("claude_restore")
                .and_then(serde_json::Value::as_bool),
            vt_parser: text("vt_parser"),
            window_size: text("window_size"),
            history_limit: status
                .fields
                .get("history_limit")
                .and_then(serde_json::Value::as_u64)
                .map(|n| n.to_string())
                .unwrap_or_default(),
            monitor_activity: flag("monitor_activity"),
            monitor_bell: flag("monitor_bell"),
            prompt_clear: flag("prompt_clear"),
        }
    }

    /// 상태줄에 붙일 낱말들. **켜진 것만** 나온다 — 꺼진 것까지 적으면 줄이 길어져
    /// 정작 켜진 것이 눈에 안 띈다.
    ///
    /// 두 뷰가 같은 낱말을 쓰도록 여기서 만든다(색은 뷰가 정한다).
    /// [`tab_badges`](Self::tab_badges) + [`monitor_badges`](Self::monitor_badges)
    /// 순서 그대로다 — 자리를 안 가르는 뷰(TUI)는 이걸 그대로 쓴다.
    pub fn badges(&self) -> Vec<&'static str> {
        let mut out: Vec<&'static str> =
            self.tab_badges().into_iter().map(|b| b.label()).collect();
        out.extend(self.monitor_badges());
        out
    }

    /// **시스템 표식** — 모르고 두면 입력·동작이 달라지는 상태들(줌·동기화·
    /// 프롬프트클리어 · 자동재개는 pytmux-526 에서 걷었다).
    ///
    /// ★ **이름이 「탭」인 것은 옛 자리 때문이다**(pytmux-183). 종전에는 탭바 앞에
    /// 붙었고 근거는 *"눈앞(위쪽)에 있어야 하는 부류"* 였다. 목표는 지금도 옳지만
    /// **정본은 그 목표를 좌하단에서 이룬다** — 그래서 자리를 정본에 맞췄다. 이름은
    /// 호출부가 여럿이라 그대로 두되, 뜻은 「시스템 표식」이다.
    ///
    /// 낱말이 아니라 **뜻**을 돌려준다([`SysBadge`]) — 뷰가 칩 하나에만 클릭을 붙여야
    /// 할 때(당시 자동재개) 그 판정을 번역된 글자로 하면 로케일이 바뀌는 순간 조용히 틀린다.
    pub fn tab_badges(&self) -> Vec<base::chrome::SysBadge> {
        use base::chrome::SysBadge;
        let mut out = Vec::new();
        if self.zoomed {
            out.push(SysBadge::Zoom);
        }
        // ★ 동기화는 **입력이 복제되는 상태**다. 모르고 치면 모든 패널에서 같은 명령이
        // 돈다 — 표식 중 가장 위험한 것이라 항상 보인다.
        if self.sync {
            out.push(SysBadge::Sync);
        }
        // 켜 두면 완료마다 패널이 문서화+`/clear` 를 돌린다 — 모르고 켜 둔 채 자리를
        // 비우면 의도 없이 진행되는 셈이라 동기화와 같은 부류다.
        if self.prompt_clear {
            out.push(SysBadge::PromptClear);
        }
        out
    }

    /// 감시류 표식 — 입력을 바꾸지 않는 **상시 상태**라, 파이썬 정본이 시스템 배지를 두는
    /// 하단 상태줄 곁이 자리다(사용자 요청 2026-07-30 — GUI 가 이걸 하단에 그린다).
    ///
    /// ★ **벨 감시는 표식이 없다**(pytmux-709 · 사용자 요청 2026-12-01). 벨 감시는 늘 켜
    /// 두는 값이라(기본 켜짐) «켜져 있다»는 칩은 정보가 아니다 — pytmux-642 가 다시 보이게
    /// 한 것을 이 요청이 되돌렸다. 기능(보지 않는 탭의 `!`)과 `:monitor-bell` 은 그대로다.
    /// 활동 감시는 기본 꺼짐이라 켜졌을 때의 표식이 정보다 — 그대로 둔다.
    pub fn monitor_badges(&self) -> Vec<&'static str> {
        let mut out = Vec::new();
        if self.monitor_activity {
            out.push(t("[활동감시]"));
        }
        out
    }
}

/// 트리 목록의 한 줄. 화면은 이걸 그리고, 고른 줄의 `window`/`pane` 으로 명령을 만든다.
#[derive(Debug, Clone, PartialEq)]
pub struct TreeRow {
    /// 들여쓰기 깊이(0 = 세션 · 1 = 탭 · 2 = 패널). 그리는 쪽이 공백으로 옮긴다.
    pub depth: usize,
    pub label: String,
    /// 이 줄이 가리키는 탭 index. 세션 줄이면 `None`(고를 수 없다).
    pub window: Option<usize>,
    /// 이 줄이 가리키는 패널 id. 탭 줄이면 `None`.
    pub pane: Option<i64>,
    /// 지금 활성 탭인가(표식용).
    pub active: bool,
}

/// 패널 하위행의 글 — 정본 `ChooseTreeScreen.compose`·`TabSwitcherScreen.add_panes` 와 같다.
///
/// `└ {[ssh]|[local]} {앱}{ · 제목}`. 앱은 `cmd` 이고 비면 `shell`(종전 `?`). 제목은 비었거나
/// `shell` 이면 뺀다. 스위처(`dedupe_app`)는 **제목이 앱 이름과 같아도** 뺀다(`vim · vim` 중복 —
/// 트리는 정본도 안 뺀다). 들여쓰기는 그리는 쪽이 `depth` 로 준다.
pub fn pane_row_label(pane: &crate::message::TreePane, dedupe_app: bool) -> String {
    let app = if pane.cmd.is_empty() { "shell" } else { pane.cmd.as_str() };
    let badge = if pane.remote { "[ssh]" } else { "[local]" };
    let title = pane.title.trim();
    let drop = title.is_empty() || title == "shell" || (dedupe_app && title == app);
    let tail = if drop { String::new() } else { format!(" · {title}") };
    format!("└ {badge} {app}{tail}")
}

/// 마우스 패스스루의 대상 — [`SessionState::mouse_pane_at`] 의 답.
///
/// 참조가 아니라 값인 이유: 대상이 일반 패널(`PaneLayout`)일 수도 팝업
/// (`PopupLayout`)일 수도 있어, 뷰가 쓰는 세 가지(어디로 · 어떤 사각형 기준으로 ·
/// 어떤 인코딩으로)만 추려 한 모양으로 돌려준다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MouseTarget {
    /// 리포트를 받을 패널 id (`Outgoing::Mouse` 의 pane).
    pub id: i64,
    /// 내용 사각형 `(x, y, w, h)` — [`crate::mouse::encode`] 의 rect 인자.
    pub rect: (u16, u16, u16, u16),
    /// 추적 수준·인코딩(SGR 여부).
    pub mode: crate::mouse::MouseMode,
}

/// 의미 색 이름 → 이 클라의 색. **기능 이름이 안 나오는 표**다.
///
/// # 왜 이름만 받나
///
/// 종전에는 여기 `clock_digit()`·`calendar()` 처럼 **기능마다 한 자리씩** 있었다.
/// 그건 INV5 가 빚이라고 부르는 것이다 — 기능을 지워도 그 이름이 Rust 에 남고,
/// 새 오버레이가 생기면 여기도 같이 고쳐야 한다(그리고 잊는다).
///
/// 이제 서버가 런에 **의미 이름**을 실어 준다(`{"f": "success"}`). 우리가 아는 것은
/// "이 이름은 이 색"뿐이고, 어느 자리에 어떤 이름을 쓸지는 기능 한 벌이 정한다.
/// 정본은 같은 이름을 `theme_color(app, name)` 으로 자기 테마에서 푼다 — 값이 아니라
/// **이름이 옮겨 다니는** 것이 이 설계의 요점이다(설계 §10 위험표).
/// ⛔ **어휘가 갈리면 화면이 조용히 빈다**(pytmux-16, 2026-08-03 실측). 모르는 이름은
/// 색을 안 칠하는데, 런에 실린 리터럴이 어두운 글자면 그 자리는 **아무것도 안 보인다** —
/// 예외도 로그도 없다. ime-indicator 가 정확히 그 함정을 밟았다:
///
/// ```text
/// _THEME = {"한": "success", "EN": "primary"}       # 정본 기능
/// run = {"style": {"f": "black", "bo": 1}, "theme": {"b": _THEME[label]}}
/// ```
///
/// `success` 는 알아서 `[한]` 이 밝은 초록 바탕에 떴는데 **`primary` 가 표에 없어**
/// `[EN]` 은 검은 글자만 남았다. 캡처의 화소로 확인했다 — 한글 컷에는 배지 바탕색이
/// 640화소, 영문 컷에는 **0화소**. 제보에는 "영문 모드에서는 배지가 사라진다"로 적혔다.
///
/// 그래서 어휘를 **정본에서 뽑아 고정**한다(`scripts/gen_theme_names.py` →
/// `tests/fixtures/theme_names.json`). 정본의 어휘는 `clientutil._THEME_FALLBACK` 의
/// 키 전부이고, 그 하나하나를 여기서 **명시로** 처리해야 한다. "몰라서 None"과
/// "알지만 기본색"을 구분하려고 [`resolve`] 가 [`Resolution`] 을 돌려주고,
/// `the_theme_vocabulary_is_fully_known` 이 픽스처로 전수를 잰다.
pub mod theme {
    use crate::style::{Color, NamedColor};

    /// 이름을 어떻게 처리했나. `color()` 만으로는 **모르는 이름**과 **일부러 기본색**이
    /// 둘 다 `None` 이라 갈리지 않는다 — 게이트가 재는 것이 바로 그 구분이다.
    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    pub enum Resolution {
        /// 이 색으로 칠한다.
        Color(Color),
        /// 뜻은 알지만 **칠하지 않는다**(= 기본색이 정답).
        Default,
        /// 모르는 이름. 새 이름이 생겼다는 뜻이니 표에 한 줄을 더한다.
        Unknown,
    }

    /// 이름 하나의 처리. 표의 정본은 여기 하나다.
    pub fn resolve(name: &str) -> Resolution {
        use Resolution::{Color as C, Default as D, Unknown as U};
        match name {
            // 정본 `success`(강조 초록). 시계 숫자·달력 제목·오늘 바탕이 이 이름을 쓴다.
            "success" => C(Color::Named(NamedColor::BrightGreen)),
            // ime 영문 배지·정본의 주 강조. **없어서 [EN] 이 안 보였다**(pytmux-16).
            "primary" => C(Color::Named(NamedColor::BrightBlue)),
            // claude 상태 표식의 바탕. primary 보다 가라앉은 파랑이라야 표식이 글자를
            // 안 잡아먹는다(정본도 `secondary` 가 `primary` 보다 어둡다).
            "secondary" => C(Color::Named(NamedColor::Blue)),
            "accent" => C(Color::Named(NamedColor::BrightYellow)),
            "warning" => C(Color::Named(NamedColor::Yellow)),
            "error" => C(Color::Named(NamedColor::BrightRed)),
            // ── 아래는 "칠하지 않는 것이 정답"인 이름들 ──
            // "특별한 색이 아니다"가 곧 기본값이다.
            "foreground" => D,
            // 바탕 계열: 우리 바탕은 **우리 테마**가 정한다(`gui::theme`). 서버가 준
            // 이름으로 캔버스 바닥을 덮으면 크롬과 캔버스 배색이 갈린다.
            "background" | "surface" | "panel" => D,
            // 정본 Textual 테마의 파생 변수(진한 파랑 두 단계). 우리 팔레트에는 대응이
            // 없고, 지금 이 이름을 런에 싣는 기능도 없다 — 생기면 색을 준다.
            "primary-darken-2" | "primary-darken-3" => D,
            _ => U,
        }
    }

    /// 모르는 이름이면 `None` — 그 자리는 런에 실린 리터럴이나 기본색이 지킨다.
    /// (이름을 모른다고 글자를 안 그리지는 않는다.)
    pub fn color(name: &str) -> Option<Color> {
        match resolve(name) {
            Resolution::Color(c) => Some(c),
            Resolution::Default | Resolution::Unknown => None,
        }
    }
}

/// `request_version` 회신의 **날 값** + 그것을 받은 시각.
///
/// 시각까지 드는 이유: 서버 업타임은 회신 순간의 값이라 판이 떠 있는 동안 멈춘다.
/// 정본은 그 값을 매 초 외삽해 늘려 그린다(`_show_version_popup` 의 `tick_cb`) —
/// 같은 판을 나란히 놓았을 때 한쪽만 멎어 있으면 그것이 곧 갈림이다.
#[derive(Debug, Clone)]
pub struct VersionReply {
    /// 서버 코드 버전. `p4:70135` 처럼 접두가 붙어 온다.
    pub version: String,
    /// 회신 **시점**의 서버 업타임(초).
    pub uptime: f64,
    pub pid: i64,
    /// 회신을 받은 시각 — 지금 업타임 = `uptime + received.elapsed()`.
    pub received: std::time::Instant,
}

/// 패널 글에서 찾은 **뜻이 있는 범위** 한 자리(§10-21ⓥ2·ⓧ2).
///
/// 칸 범위는 캔버스 좌표 `[x0, x1)` 이고 같은 행(`y`)이다 — 줄을 넘는 범위는 안 만든다
/// (터미널의 줄바꿈은 접힘일 수도 자른 것일 수도 있어, 이어 붙이면 없던 주소가 생긴다).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SpanHit {
    pub pane: i64,
    pub kind: base::spans::SpanKind,
    pub text: String,
    pub y: u16,
    pub x0: u16,
    pub x1: u16,
    /// 첫 줄 다음으로 덮는 `(y, x0, x1)` 들 — 접힌 명령([`base::spans::SpanKind::Command`])만 있다.
    pub more: Vec<(u16, u16, u16)>,
}

/// 전역 검색(`search_all`) 히트 한 줄(pytmux-27). 정본 `_search_scan_pane` /
/// `remote_search_merge` 가 만드는 항목과 같은 모양이다.
#[derive(Debug, Clone, Default, PartialEq, serde::Deserialize)]
pub struct SearchHit {
    /// 전역(=병합) 탭 index. **점프에 쓰지 않는다** — 표시 번호일 뿐이다(원격이면
    /// 서버의 병합 순서라 로컬 `win` 과 다를 수 있다).
    #[serde(default)]
    pub win: usize,
    /// 그 탭의 안정 id. 로컬 히트에만 실린다.
    #[serde(default)]
    pub wid: Option<i64>,
    pub tab: String,
    /// 그 패널 id. 로컬 히트에만 실린다(원격은 `route` 끝에서 상류가 안다).
    #[serde(default)]
    pub pane: i64,
    #[serde(default)]
    pub title: String,
    /// 찾은 절대 행(검색 당시 스냅샷 — 서버가 점프할 때 다시 맞춘다). 서버가 안 실었으면 `-1`
    /// (정본 `_line_of` 처럼 빈 칸으로 보인다 — 0 으로 꾸미지 않는다 · pytmux-647 의 판 내용 자가 잡았다).
    #[serde(default = "no_line")]
    pub line: i64,
    pub text: String,
    /// 원격 히트인가(표시색이 갈린다 — `REMOTE_PINK`).
    #[serde(default)]
    pub remote: bool,
    /// **우리 병합 탭바**의 탭 index(원격 히트에만 실린다). 사람이 보는 번호는 이것이다 — `win` 은 그
    /// 상류의 로컬 번호(점프 좌표)다(정본 `_tab_of` 의 `gwin` 우선 · pytmux-647).
    #[serde(default)]
    pub gwin: Option<usize>,
    /// 점프에 실어 그대로 돌려줄 홉 경로. 로컬 히트는 비어 있다 — 이 클라는 안을
    /// 안 풀고 왕복만 시킨다(좌표계를 아는 건 서버 하나).
    #[serde(default)]
    pub route: Vec<String>,
}

fn no_line() -> i64 {
    -1
}

/// 탭 전환을 가르는 열쇠(pytmux-674) — 안정 id 가 있으면 그것, 없으면(구버전 상류) index.
/// 원격 탭의 wid 는 서버가 따로 짓는 값이라 로컬 wid 와 겹칠 수 있어 `remote` 로 가른다.
fn tab_switch_key(tab: Option<&crate::tabs::Tab>) -> Option<(bool, i64)> {
    tab.map(|t| (t.remote, t.wid.unwrap_or(t.index as i64)))
}

/// 파이썬 `str.splitlines()` 와 같은 줄 나누기 — `\n` 만이 아니라 `\r` 홀로·`\r\n`·`\v`·`\f`·`\x1c~\x1e`·
/// `\x85`·`U+2028/2029` 에서도 끊는다. 정본 `run-shell` 판이 `text.splitlines()[:40]` 이라 Rust `lines()` 로는
/// 진행 표시(`\r`)가 섞인 출력이 한 줄로 뭉쳤다(pytmux-647 의 판 내용 자가 잡았다).
fn py_splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        let breaks = matches!(
            c,
            '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        );
        if !breaks {
            continue;
        }
        out.push(&text[start..i]);
        let mut end = i + c.len_utf8();
        if c == '\r' && chars.peek().map(|(_, n)| *n) == Some('\n') {
            chars.next();
            end += 1;
        }
        start = end;
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

impl SearchHit {
    /// 결과판 한 줄의 네 칸 — `탭번호:탭이름` · 패널 제목 · 줄 번호 · 미리보기(정본 `_row_text` 의 칸 ·
    /// `_tab_of`/`_line_of`). 칸의 **그림**(폭·색·잘림)은 뷰의 것이고 글은 여기 한 곳이다.
    pub fn cells(&self) -> [String; 4] {
        [
            format!("{}:{}", self.gwin.unwrap_or(self.win) + 1, self.tab),
            self.title.clone(),
            if self.line >= 0 { self.line.to_string() } else { String::new() },
            self.text.clone(),
        ]
    }
}

/// 원격 중계가 응답한(또는 못한) 상류 하나(`remote_search_merge` 의 `hosts`).
#[derive(Debug, Clone, Default, PartialEq, serde::Deserialize)]
pub struct SearchHost {
    pub host: String,
    /// `ok`/`timeout`/`down`/`skipped`/`hops`.
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub n: u32,
    /// 이 상류에서 **숨긴 탭**에 맞은 수(pytmux-404).
    ///
    /// remote-detach 로 단일 탭만 보고 있는 자리는 탭바에 없어 목록에 실을 수 없다 — 그러니
    /// 「없다」가 아니라 **「못 실었다」**다. 그 둘을 구별하지 못하면 사용자는 검색이 전수였다고
    /// 믿는다(이 저장소가 못박은 규율: *"조용한 누락은 상습 결함"*).
    #[serde(default)]
    pub hidden: u32,
    /// 전체 상한이 먼저 차서 **못 실은** 수. 위와 같은 이유로 센다.
    #[serde(default)]
    pub dropped: u32,
}

/// `search_all` 전체 회신(pytmux-27). 상한·누락 상류는 **본문에** 적는다(테두리
/// 제목은 넘치면 조용히 잘려 no-silent-caps 를 어긴다 — 정본 `notes_text()` 와 같은 자리).
#[derive(Debug, Clone, Default, PartialEq, serde::Deserialize)]
pub struct SearchResults {
    #[serde(default)]
    pub items: Vec<SearchHit>,
    #[serde(default)]
    pub query: String,
    #[serde(default)]
    pub truncated: bool,
    #[serde(default)]
    pub capped_panes: u32,
    #[serde(default)]
    pub panes: u32,
    #[serde(default)]
    pub cap: u32,
    #[serde(default)]
    pub per_pane: u32,
    #[serde(default)]
    pub hosts: Vec<SearchHost>,
}

impl SearchResults {
    /// 머리말 — 무엇을 몇 개 훑어 몇 건을 찾았나(정본 `headline_text()`와 같은 문구).
    /// **짧다 — 잘려도 안전한 자리에만 쓴다.** 상한·무응답 상류 같은 「잘리면
    /// 거짓말이 되는」 사실은 [`Self::notes`] 쪽이다(테두리 제목처럼 폭이 좁으면
    /// 조용히 잘리는 자리에 그 사실을 쓰면 no-silent-caps 를 어긴다).
    pub fn headline(&self) -> String {
        base::i18n::tf(
            "전역 검색 «{q}» — {n}건 · 패널 {panes}개",
            &[
                ("q", self.query.as_str()),
                ("n", &self.items.len().to_string()),
                ("panes", &self.panes.to_string()),
            ],
        )
    }

    /// 잘렸나·빠졌나 — 상한·무응답 상류(정본 `notes_text()`). 할 말이 없으면 빈 문자열.
    pub fn notes(&self) -> String {
        let mut parts: Vec<String> = Vec::new();
        if self.truncated {
            parts.push(base::i18n::tf(
                "상한 {cap}건에서 잘렸다(검색어를 좁힐 것)",
                &[("cap", &self.cap.to_string())],
            ));
        }
        if self.capped_panes > 0 {
            parts.push(base::i18n::tf(
                "패널 {n}개는 {per}건까지만 실었다",
                &[("n", &self.capped_panes.to_string()), ("per", &self.per_pane.to_string())],
            ));
        }
        let hosts = self.hosts_summary();
        if !hosts.is_empty() {
            parts.push(hosts);
        }
        parts.join(" · ")
    }

    /// 원격 팬아웃 요약(pytmux-27 ②) — 몇 곳이 답했나, 빠진 곳은 무슨 사유인가.
    /// 원격이 하나도 없으면 빈 문자열이다(로컬만 쓰는 사람의 안내를 안 늘린다).
    fn hosts_summary(&self) -> String {
        if self.hosts.is_empty() {
            return String::new();
        }
        let ok = self.hosts.iter().filter(|h| h.state == "ok").count();
        let mut out = base::i18n::tf(
            "원격 {ok}/{total}곳",
            &[("ok", &ok.to_string()), ("total", &self.hosts.len().to_string())],
        );
        // ★ **답한 곳도 일부를 못 실을 수 있다**(pytmux-404). 종전에는 `state != "ok"` 만
        //   훑어서 「숨긴 탭 N건」·「상한에 걸려 N건 못 실었다」가 통째로 사라졌다 — 그건
        //   문구가 아니라 **판정**이다: 「없다」와 「안 봤다」를 가르는 정보이고, 그걸 안 적으면
        //   사용자는 검색이 전수였다고 믿는다. 정본은 사유를 한 곳에 모아 적는다
        //   (`SearchResultsScreen.hosts_text` — 한 상류에 사유가 둘 이상일 수 있다).
        let miss: Vec<String> = self
            .hosts
            .iter()
            .filter_map(|h| {
                let mut why: Vec<String> = Vec::new();
                if h.state != "ok" {
                    why.push(
                        match h.state.as_str() {
                            "timeout" => "무응답",
                            "down" => "끊김",
                            "skipped" => "건너뜀",
                            "hops" => "홉 상한",
                            other => other,
                        }
                        .to_owned(),
                    );
                }
                if h.hidden > 0 {
                    why.push(base::i18n::tf(
                        "숨긴 탭 {n}건",
                        &[("n", &h.hidden.to_string())],
                    ));
                }
                if h.dropped > 0 {
                    why.push(base::i18n::tf(
                        "상한에 걸려 {n}건 못 실었다",
                        &[("n", &h.dropped.to_string())],
                    ));
                }
                (!why.is_empty()).then(|| format!("{}({})", h.host, why.join(", ")))
            })
            .collect();
        if !miss.is_empty() {
            out.push_str(" · ");
            out.push_str(&base::i18n::tf("빠진 곳 — {names}", &[("names", &miss.join(", "))]));
        }
        out
    }
}

/// 붙잡은 탭 전환의 넛지 결과를 기다리는 패널들.
#[derive(Debug, Clone, serde::Deserialize)]
struct SwitchRedraw {
    id: u64,
    wid: i64,
    #[serde(rename = "nudged")]
    pending: std::collections::HashSet<i64>,
    /// 서버가 다시 그릴 것이 없다고 보고 **안 흔든** 패널(pytmux-939). 칸 자체가 신호다 —
    /// `Some` 이면 이 서버는 건너뛴 것을 밝히므로 `nudged` 가 비어도 «기다릴 것 없음» 이다.
    /// 칸이 없는 옛 서버의 `nudged: []` 는 무엇을 뜻하는지 모르니 종전대로 폴백을 기다린다.
    #[serde(default)]
    idle: Option<Vec<i64>>,
    /// 받은 **그때** 넛지가 0 개였고 서버가 `idle` 로 그것을 밝혔나. `pending` 은 증거가 올
    /// 때마다 줄어드니 거기서 다시 셈하면 «증거를 다 받은 전환» 과 섞인다 — 받을 때 한 번 정한다.
    #[serde(skip)]
    nothing_nudged: bool,
}

impl SwitchRedraw {
    /// 넛지한 패널이 하나도 없다고 서버가 **밝힌** 전환인가 — 기다릴 다시 그리기가 없다.
    fn nothing_to_wait_for(&self) -> bool {
        self.nothing_nudged
    }
}

/// 서버 세션의 현재 모습.
#[derive(Debug, Default, Clone)]
pub struct SessionState {
    layout: Option<Layout>,
    /// 패널 id → 마지막으로 받은 화면.
    screens: HashMap<i64, Screen>,
    /// 탭 wid → 마지막으로 받은 미리보기.
    tab_previews: HashMap<i64, TabPreview>,
    /// 마지막 드라이런 회신의 **원본 칸들**(판정용). 회신 전에는 비어 있다.
    restart_check_fields: serde_json::Map<String, serde_json::Value>,
    /// 어느 패널이 **Claude 패널**인가(서버 `status` 의 `panes_claude`).
    ///
    /// 이 게이트가 없으면 셸 프롬프트(`~/dir ❯ `)를 입력 텍스트로 오긁는다 — 파이썬
    /// `client_prompt_text` 도 같은 이유로 `pane_claude` 로 먼저 거른다. **활성 윈도우의
    /// 패널만** 실려 오므로, 탭을 바꾸면 이 표도 그 탭의 것으로 갈린다.
    claude_panes: std::collections::HashSet<i64>,
    /// 패널별 **제출한 프롬프트 이력**(tail · 서버 `status` 의 `ph_panes` · pytmux-587).
    /// 흡수 규칙은 정본 `claude-prompt-history:client_status` 그대로다 — 키가 없으면 지키고,
    /// 항목에 `h` 가 없으면(디바운스) 같은 id 의 직전 이력을 물린다.
    prompt_history: std::collections::HashMap<i64, Vec<String>>,
    /// `:` 미리보기 최대 줄 수(서버 `ph_max_lines` · 1~3 · 기본 3). 고정 바와는 무관하다.
    ph_max_lines: Option<usize>,
    /// 입력기 배지를 **끈** 상태인가(서버 status 의 `ime_show = false` · ime-indicator 기능 · pytmux-646).
    /// 기본은 보인다(정본 `attach_client` 의 `app.ime_show = True`). 키가 안 온 status 는 직전 값을 지킨다.
    ime_hidden: bool,
    /// 직전 status 가 원격 탭 보기였나 — 바뀌면 프롬프트 이력 표를 버린다(pytmux-587 ②).
    ph_remote_view: bool,
    /// 기능의 패널 대상 명령(서버 `plugin_surface.pane_scoped`). 안 왔으면 지킨다.
    plugin_pane_scoped: Vec<String>,
    /// 서버 표면 선택지 명령 → 지금 값(`on`/`off` · pytmux-634). 정본 `command_option_current` 처럼
    /// 그 명령의 status 칸을 참거짓으로 읽는다. 아직 못 받았으면 없다(= 첫 선택지에서 시작).
    plugin_option_values: std::collections::BTreeMap<String, String>,
    /// 같은 칸의 **글자 그대로**(pytmux-926) — `claude_auto_redraw` 처럼 셋 중 하나인 칸은 위
    /// 참거짓 접기(`idle` → `on`)로는 설정 판의 값을 못 고른다. 참거짓 칸은 `on`/`off` 다.
    plugin_option_texts: std::collections::BTreeMap<String, String>,
    /// 서버가 낸 상태줄 표식들(Tier B ③ · 서버 `status` 의 `plugin_badges`).
    ///
    /// **매 status 마다 통째로 갈아 끼운다** — 안 오면 없는 것이다(위 파싱부 주석).
    /// Claude 모델·한도 칩도 여기서 온다 — 날 필드(`claude_model`·`tok5h_pct`)를 따로 들고
    /// 있지 않는다(pytmux-910: 그 «안 왔으면 지킨다» 사본은 아무도 안 읽으면서 탭을 옮겨도
    /// 옛 모델을 쥐고 있었다. 모델 칩은 서버가 탭마다 활성 패널 값으로 다시 짓는다).
    plugin_badges: Vec<PluginBadge>,
    /// 패널 id → 서버가 판정한 블록 목록(§10-13).
    ///
    /// 셸 통합을 안 깐 사용자에게는 영원히 비어 있다 — 그게 정상이다.
    blocks: HashMap<i64, Vec<Block>>,
    /// 패널 id → 그 패널 셸의 작업 디렉터리(서버 `cwd` 프레임).
    ///
    /// 패널 글 안의 **상대경로를 푸는 기준**이다(§10-21ⓧ2 / pytmux-24). 셸 통합이
    /// 없으면 비어 있고, 그때는 절대경로만 눌린다 — 못 풀면 존을 안 만든다.
    ///
    /// ⚠ [`Self::active_cwd`] 와 **다른 값이다**. 저건 활성 패널 하나를 가리키고
    /// 원격 탭에서 `None` 을 내는데(Claude 폴더 오판 방지), 이건 패널별이고 원격을
    /// 막지 않는다 — 자세한 이유는 [`Self::pane_cwd`].
    cwds: HashMap<i64, String>,
    /// 패널 안 앱이 `OSC 52` 로 넣어 달라 한 **푼 글**. 뷰가 매 프레임 걷어
    /// ([`Self::take_clipboard`]) OS 클립보드에 넣고 비운다.
    ///
    /// ⛔ 여기서 OS 클립보드를 **직접 건드리지 않는다.** `apply` 는 순수한 상태 접기라
    /// 시험·재생이 같은 프레임을 여러 번 먹인다 — 그 안에서 밖으로 나가면 시험이 도는
    /// 상자의 클립보드가 조용히 덮인다.
    pending_clipboard: Option<String>,
    /// 사용자가 직접 누른 복사(서버 `clipboard` · `src: "user"` · pytmux-706). 앱의 OSC 52
    /// 와 따로 담는 이유: 이쪽은 알림을 띄우고 페이스트 버퍼도 채우며 `set-clipboard` 에
    /// 안 막힌다.
    pending_user_clipboard: Option<String>,
    pending_enter_block_mode: Option<(i64, usize, u64)>,
    /// `remote-attach` 실패 알림의 대상 링크 이름들(pytmux-1004 · 뷰가 걷는다).
    pending_attach_failures: Vec<String>,
    tabs: TabBar,
    /// 서버가 연결을 닫았는가.
    closed: bool,
    /// RTT 표본과 응답성(G9u) — pong 이 올 때마다 뷰가 채운다.
    rtt: crate::rtt::RttHist,
    /// 마지막으로 받은 오류 메시지.
    last_error: Option<String>,
    /// `request_version` 회신을 사람이 읽을 한 줄로. 묻기 전에는 `None`.
    version: Option<String>,
    /// 같은 회신의 **날 값**. 한 줄만 들면 버전 판이 그 줄밖에 못 그린다 —
    /// 서버 줄과 클라 줄을 나눠 적으려면 조각이 필요하다(§10-21ⓐ3).
    version_reply: Option<VersionReply>,
    /// `request_restart_check` 회신을 사람이 읽을 줄들로. 묻기 전에는 비어 있다.
    restart_check: Vec<String>,
    /// `run-shell` 이 마지막으로 낸 출력(줄 단위). 상한은 파이썬과 같은 40줄이다.
    shell_output: Vec<String>,
    /// 지나간 알림들(패리티 G6c). **새것이 앞**이다 — 화면이 그대로 위에서부터 그린다.
    ///
    /// 길이를 묶어 두는 이유: 오래 붙어 있는 클라에서 이 목록만 끝없이 자란다. 파이썬도
    /// 이력 화면에 상한이 있다.
    notices: std::collections::VecDeque<Notice>,
    /// 기준(직전 full `screen`) 없이 델타만 온 패널.
    ///
    /// 그 패널은 바뀐 행을 얹을 바탕이 없어 **영원히 빈 채로 남는다**(원격 attach 에서
    /// 상류의 첫 full 이 '보는 클라 없음'으로 드롭될 때 실제로 생긴다). 그래서 다시
    /// 그려 달라고 한 번 청한다 — 여기 담긴 것은 그 **중복 요청을 막는 표식**이고,
    /// full 을 받으면 지운다. 파이썬 클라의 `_delta_no_base` 와 같은 자리다.
    delta_no_base: std::collections::HashSet<i64>,
    /// 기능이 기여한 데이터 표면(Tier A). 서버가 full status 에 실어 준다.
    /// (옛 관리 화면의 개요 `plugins`·`disabled_plugins` 칸은 pytmux-802 에서 안 읽는다.)
    plugin_surface: FeatureSurface,
    /// 지금 떠 있는 스펙 화면들(설계 Tier C · P4).
    ///
    /// **스택인 이유**: 목록에서 상세로 들어갔다가 `Esc` 로 **목록으로 돌아와야** 한다.
    /// 서버에 다시 물으면 p4 를 또 부르고(느리다) 그 사이 목록이 달라질 수도 있다 —
    /// 방금 보던 판을 그대로 되살리는 편이 정본의 손과도 같다.
    plugin_screens: Vec<PluginScreen>,
    /// 서버가 준 셀 기여(설계 Tier B · P3). 시계가 여기로 온다 — **우리가 그리지
    /// 않는다.** 로직(어느 폰트·어디에 중앙 정렬)이 기능 한 벌로 남는다.
    plugin_cells: PluginCells,
    /// 마지막 전역 검색(`search_all`) 회신(pytmux-27). **새 회신이 오면 통째로
    /// 갈아 끼운다** — 스펙 화면처럼 스택으로 쌓지 않는다(전역 검색은 상세로
    /// 들어가는 화면이 없어 되짚을 이전 판이 없다).
    search_results: Option<SearchResults>,
    /// 한/영 교정 회신 `(id, ok)` 의 줄(pytmux-869) — 뷰가 [`SessionState::take_ime_fix_replies`] 로 비운다.
    ime_fix_replies: Vec<(Option<u64>, bool)>,
    /// 서버 옵션 `ime-autoswitch`(pytmux-868 · 기본 off) — status 의 `ime_autoswitch` 를 흡수한다.
    ime_autoswitch: base::ime_autoswitch::Mode,
    ime_autoswitch_mode: bool,
    /// 서버가 알려 준 세션 이름(`status.session`). 상태줄 `#S` 가 쓴다.
    session: String,
    /// **켠 사실**만 우리 것이다 — `{오버레이 이름: 켠 패널 집합}`.
    ///
    /// 그림도, 그 오버레이가 넘겨 본 달 같은 상태도 서버가 든다(설계 Tier B · P3).
    /// 여기 남는 이유는 토글이 "지금 켜져 있나"를 물어야 하기 때문이고, 그래서 이름이
    /// 열쇠다 — 오버레이가 하나 늘어도 이 자료형은 안 바뀐다(INV5).
    overlays: std::collections::HashMap<String, std::collections::HashSet<i64>>,
    /// 비활성 패널을 흐리게 하는 세기. `None` 이면 끔(설정 `inactive-dim`).
    ///
    /// **왜 상태에 두나**: 합성이 이 값을 쓰는데 합성은 proto 에 있고 설정은 core 에
    /// 있다(그리고 proto 는 core 의 `Config` 를 안 읽는다 — 뷰가 넣어 준다).
    inactive_dim: Option<f32>,
    /// 입력기 배지(`[한]`/`[EN]`). **뷰가 넣는다** — 입력기 상태는 OS 것이고 proto 는
    /// 그것을 모른다(`inactive_dim` 과 같은 갈래).
    ///
    /// 왜 상태줄이 아니라 여기인가: 이 배지는 **다음 글자가 무엇이 될지**를 말한다.
    /// 그때 눈은 커서에 있지 상태줄에 있지 않다 — 정본도 그래서 2026-06-16 에 이
    /// 배지를 화면 끝에서 **활성 패널 우상단**으로 옮겼다.
    /// 패널 번호를 띄우고 있나(`prefix q` — tmux `display-panes`).
    ///
    /// **다음 키 하나로 사라진다**(파이썬도 모드라 그렇다) — 그 판정은 뷰가 한다.
    pane_numbers: bool,
    /// 패널 번호를 **뷰가 직접** 그리나(pytmux-461).
    ///
    /// 켜면 합성기는 번호 칸을 안 찍는다 — 그 자리에 뷰가 벡터 숫자 배지를 얹기
    /// 때문이고, 둘 다 그리면 같은 번호가 두 벌 뜬다. ⛔ 기본이 `false` 인 것이 계약이다:
    /// 이 값은 **뷰가 자기 능력을 알린 것**이지 상태의 성질이 아니다.
    native_pane_numbers: bool,
    /// 상태줄에 걸리는 세션 전역 표식들(패리티 G6). 서버가 `status` 에 매번 실어 준다 —
    /// 종전에는 **탭 목록만 꺼내 쓰고 나머지를 버리고 있었다**.
    flags: StatusFlags,
    /// `request_tree` 회신(패리티 G3b). **요청해야 오는 것**이라 없을 수 있다.
    tree: Option<Tree>,
    /// `request_buffers` 회신 — 페이스트 버퍼 목록.
    buffers: Vec<BufferItem>,
    /// 위 요청을 아직 안 보냈다는 표식. 뷰가 [`take_redraw_request`](Self::take_redraw_request)
    /// 로 가져간다 — 상태 누적기는 서버로 무엇을 보낼 수 없다.
    want_redraw: bool,
    /// 위 요청이 **탭 전환만으로** 섰나(pytmux-710) — 그러면 새 탭의 패널만 흔들어 달라고
    /// 청한다([`Command::RequestRedrawWindow`](crate::command::Command::RequestRedrawWindow)).
    /// 기준 없는 델타가 같은 요청을 세우면 내린다 — 그쪽은 전체가 필요하다.
    redraw_window_only: bool,
    /// 「다른 패널 묶음으로 넘어갈 때는 다 그린 뒤에 한 번에 보인다」를 켰나(탭 전환 깜빡임 ·
    /// [`hold_switches`](Self::hold_switches)). 뷰가 자기 능력을 알린 것이다.
    hold_switches: bool,
    /// 붙잡아 둔 화면 메시지들(`Layout`·`Screen`·`ScreenDelta` — **온 차례 그대로**).
    /// `Some` 이면 지금 붙잡는 중이다. 놓으면([`release_hold`](Self::release_hold)) 한꺼번에 먹인다.
    held: Option<Vec<ServerMessage>>,
    switch_redraw: Option<SwitchRedraw>,
    /// 패널 id → 콘텐츠 패널 상태(pytmux-746). 셸 PTY 가 없는 패널만 든다.
    contents: HashMap<i64, ContentPane>,
    /// 아직 안 가져간 `request_content` 대상 패널(처음 보일 때 하나씩).
    content_requests: Vec<i64>,
    /// `status.windows[i]` 의 콘텐츠 종류(`kind=="content"` 일 때 `content` 칸) — 탭 index 순.
    content_tabs: Vec<Option<String>>,
    /// kitty 그림 배치·바이트(pytmux-793 S2). `img` 를 광고했을 때만 찬다.
    images: crate::images::ImageStore,
    /// 서버가 아는 action·능력(pytmux-865 · [`crate::server_caps`]). `None` = 이 연결에서 광고를
    /// 못 들었다 = 옛 서버 — [`server_knows`](Self::server_knows) 가 전부 `false` 다.
    server_caps: Option<crate::server_caps::ServerCaps>,
    /// 이 연결의 첫 프레임을 이미 봤나 — 광고는 첫 프레임일 때만 믿는다. 기본값(`false`)이
    /// «아직 못 봤다» 라 새 상태는 그대로 첫 연결을 맞는다. 재접속은
    /// [`forget_server_caps`](Self::forget_server_caps) 가 되돌린다.
    caps_window_closed: bool,
    /// 지금 보기(원격 탭)에서 서버가 중계하지 않을 action(pytmux-875 · status `view_lacks`).
    /// 탭 목록이 실린 status 마다 통째로 갈아 끼운다 — [`server_knows`](Self::server_knows) 가 뺀다.
    view_lacks: std::collections::BTreeSet<String>,
}

/// 콘텐츠 패널 하나의 클라 쪽 상태.
#[derive(Debug, Clone, Default)]
pub struct ContentPane {
    pub kind: String,
    pub args: serde_json::Value,
    /// 거른 서버 자료. 회신 전·`null` 회신이면 `None`.
    pub data: Option<serde_json::Value>,
    /// 자료를 받은 시각.
    pub received: Option<std::time::Instant>,
    /// 스크롤 자리(줄). 클라마다 따로다.
    pub scroll: usize,
    requested: bool,
}

impl SessionState {
    /// 새 상태 — 전부 `Default` 그대로다(모르는 것은 끈다).
    pub fn new() -> Self {
        Self::default()
    }

    /// 메시지 하나를 반영한다. **화면이 달라졌으면** `true`.
    ///
    /// 반환값으로 다시 그릴지 정한다 — 서버는 조용할 때도 `pong` 같은 것을 보내므로
    /// 모든 메시지에 repaint 를 걸면 낭비다.
    pub fn apply(&mut self, msg: ServerMessage) -> bool {
        // 서버 능력 광고(pytmux-865)는 화면이 아니다 — 첫 프레임 판정만 하고 끝낸다. 다른 메시지도
        // 이 문을 지나며 «첫 프레임» 창을 닫는다(뷰가 apply 앞에서 가로채는 메시지는 뷰가 먼저
        // [`observe_frame`](Self::observe_frame) 을 부른다 — 두 번 불러도 같다).
        self.observe_frame(&msg);
        if matches!(msg, ServerMessage::ServerCaps(_)) {
            return false;
        }
        // ★ 탭 전환 붙잡기 — 다른 패널 묶음의 `layout` 이 오면 그 뒤의 화면 메시지를 바로
        //   먹이지 않고 모은다. 화면에는 **옛 탭이 그대로** 남고, 뷰가 새 탭의 다시 그리기가
        //   잦아들었다고 볼 때 한꺼번에 먹여 한 프레임으로 바꾼다(`release_hold`).
        if self.hold_switches {
            // 큐에 들어가는 화면도 수신 시점에 증거로 센다.
            if let Some(redraw) = &mut self.switch_redraw {
                let evidence = match &msg {
                    ServerMessage::Screen(screen) => screen.switch.map(|id| (id, screen.pane)),
                    ServerMessage::ScreenDelta(delta) => delta.switch.map(|id| (id, delta.pane)),
                    _ => None,
                };
                if let Some((id, pane)) = evidence
                    && id == redraw.id
                {
                    redraw.pending.remove(&pane);
                }
            }
            let screenish = matches!(
                msg,
                ServerMessage::Layout(_) | ServerMessage::Screen(_) | ServerMessage::ScreenDelta(_)
            );
            if self.held.is_some() && screenish {
                // pytmux-939: 붙잡는 동안 **또 다른** 전환의 배치가 오면 앞 전환의 표식은 더는
                // 뒤따르는 화면을 말하지 못한다 — 지운다(그 전환의 status 가 새로 세운다). 안
                // 지우면 앞 표식이 «기다릴 것 없음» 이었을 때 새 탭의 배치만 든 채로 놓는다.
                if let ServerMessage::Layout(next) = &msg
                    && self.is_switch_from_held(next)
                {
                    self.switch_redraw = None;
                }
                if let Some(held) = self.held.as_mut() {
                    held.push(msg);
                }
                return false;
            }
            if self.held.is_none()
                && let ServerMessage::Layout(layout) = &msg
                && self.is_switch(layout)
            {
                self.held = Some(vec![msg]);
                return false;
            }
        }
        self.apply_now(msg)
    }

    /// 「다른 패널 묶음으로 넘어간다」인가 — 지금 배치가 있고, 새 배치에 **지금 없는 패널**이
    /// 있다. 같은 패널들의 크기만 바뀐 것(창 크기)·패널이 줄어든 것(닫기)은 전환이 아니다 —
    /// 그것을 붙잡으면 창을 끌 때 화면이 굳는다.
    fn is_switch(&self, next: &Layout) -> bool {
        let Some(now) = self.layout.as_ref() else {
            return false;
        };
        next.panes.iter().any(|p| !now.panes.iter().any(|q| q.id == p.id))
    }

    /// 붙잡는 중에 온 배치가 **붙잡은 마지막 배치**(없으면 지금 배치)에 없는 패널을 갖나.
    fn is_switch_from_held(&self, next: &Layout) -> bool {
        let last = self
            .held
            .iter()
            .flatten()
            .rev()
            .find_map(|m| match m {
                ServerMessage::Layout(layout) => Some(layout),
                _ => None,
            })
            .or(self.layout.as_ref());
        let Some(now) = last else {
            return false;
        };
        next.panes.iter().any(|p| !now.panes.iter().any(|q| q.id == p.id))
    }

    /// 탭 전환 붙잡기를 켠다(창이 있는 뷰가 부른다). 시험 뷰는 안 켠다 — 그쪽 오라클은
    /// 메시지 하나가 곧 화면 한 판이라는 전제로 서 있다.
    pub fn hold_switches(&mut self) {
        self.hold_switches = true;
    }

    /// 붙잡아 둔 메시지 수(`None` = 안 붙잡는 중). 뷰는 이 수가 **멎었는지**로 새 탭의
    /// 다시 그리기가 끝났는지 본다(상태 누적기에는 시계가 없다).
    pub fn held_count(&self) -> Option<usize> {
        self.held.as_ref().map(Vec::len)
    }

    /// 현재 전환에서 넛지한 모든 패널의 화면 증거를 받았나.
    pub fn switch_redraw_settled(&self) -> bool {
        self.switch_redraw.as_ref().is_some_and(|redraw| redraw.pending.is_empty())
    }

    /// 현재 전환은 서버가 **아무 패널도 안 흔들었다**고 밝혔나(pytmux-939) — 셸 프롬프트만 든
    /// 탭. 표식은 전환 full 의 끝(모든 `screen` 뒤)에 오므로 이것이 참이면 새 탭은 이미 다
    /// 왔고, 뷰는 정숙을 기다리지 않고 바로 놓아도 된다.
    pub fn switch_redraw_idle(&self) -> bool {
        self.switch_redraw.as_ref().is_some_and(SwitchRedraw::nothing_to_wait_for)
    }

    /// 붙잡은 것을 **차례 그대로** 한꺼번에 먹인다 → 화면이 달라졌나.
    pub fn release_hold(&mut self) -> bool {
        let Some(held) = self.held.take() else {
            return false;
        };
        self.switch_redraw = None;
        let mut changed = false;
        for msg in held {
            changed |= self.apply_now(msg);
        }
        changed
    }

    fn apply_now(&mut self, msg: ServerMessage) -> bool {
        match msg {
            ServerMessage::Layout(layout) => {
                // 새 배치에 없는 패널의 화면은 버린다 — 안 그러면 죽은 패널의 스냅샷이
                // 영원히 남아 메모리와 혼란을 함께 키운다.
                // ⛔ 서버 값을 그대로 격자 크기로 쓰지 않는다(검수 2026-09-05 G-1). u16 두
                //    값이 65535 면 `Canvas::new` 가 수백 GB 를 잡으려다 프레임 펌프에서
                //    죽는다 — 서버 버그 한 통이 그대로 클라 사망이 되는 경계다.
                let mut layout = layout;
                layout.cols = layout.cols.min(MAX_GRID);
                layout.rows = layout.rows.min(MAX_GRID);
                let alive: Vec<i64> = layout.panes.iter().map(|p| p.id).collect();
                self.screens.retain(|id, _| alive.contains(id));
                self.blocks.retain(|id, _| alive.contains(id));
                self.cwds.retain(|id, _| alive.contains(id));
                // 사라진 패널의 그림도 놓는다 — 다시 보이면 서버가 목록을 다시 준다
                // (`_send_full` 이 그 연결의 배치 기억을 비운다).
                // 라이브 팝업 패널(트리 밖)의 그림은 남긴다(pytmux-793 S2) — 그 패널은 `panes` 에
                // 없지만 화면에 있다. 지우면 서버가 목록을 다시 안 보내는 한 팝업 그림이 사라진다.
                let mut keep = alive.clone();
                keep.extend(layout.popup.as_ref().map(|p| p.id));
                self.images.retain_panes(&keep);
                // 콘텐츠 패널(pytmux-746): 사라진 것은 버리고, 처음 보이는 것에 `request_content` 를 한 번 세운다.
                self.contents.retain(|id, _| alive.contains(id));
                for p in &layout.panes {
                    let Some(spec) = &p.content else { continue };
                    let entry = self.contents.entry(p.id).or_default();
                    if entry.kind != spec.kind {
                        // 같은 id 에 다른 종류가 오면 새 패널로 본다.
                        *entry = ContentPane::default();
                        entry.kind = spec.kind.clone();
                    }
                    entry.args = spec.args.clone();
                    if !entry.requested {
                        entry.requested = true;
                        self.content_requests.push(p.id);
                    }
                }
                self.layout = Some(layout);
                true
            }
            ServerMessage::Screen(screen) => {
                // full 이 왔다 = 기준이 생겼다. 다음 델타부터는 얹을 바탕이 있다.
                self.delta_no_base.remove(&screen.pane);
                self.screens.insert(screen.pane, screen);
                true
            }
            ServerMessage::ScreenDelta(delta) => self.apply_delta(delta),
            ServerMessage::TabPreview(preview) => {
                if !(1..=MAX_GRID).contains(&preview.cols)
                    || !(1..=MAX_GRID).contains(&preview.rows)
                {
                    return false;
                }
                self.tab_previews.insert(preview.wid, preview);
                true
            }
            // 요청해서 받은 목록들(G3b). 화면이 열려 있으면 그 화면이 이걸 그린다.
            ServerMessage::Tree(tree) => {
                self.tree = Some(tree);
                true
            }
            ServerMessage::Buffers { items } => {
                self.buffers = items;
                true
            }
            ServerMessage::PluginScreen(screen) => {
                // 같은 화면의 **갱신**이면 덮고, 새 화면이면 쌓는다(목록 → 상세).
                match self.plugin_screens.last_mut() {
                    Some(top) if top.id == screen.id && top.kind == screen.kind => {
                        *top = screen;
                    }
                    // (탭 띠를 든 판끼리 갈아끼우던 갈래 — pytmux-638 ③ — 는 그 띠와 함께
                    //  pytmux-885 · 토큰 은퇴 B6 에서 걷었다. 다른 판은 전부 쌓인다.)
                    _ => {
                        // 상한(검수 2026-09-05 G-4) — 닫기 없이 id 를 바꿔 미는 기능이
                        // 세션 수명 동안 쌓지 못하게. 가장 오래된 것을 버린다.
                        if self.plugin_screens.len() >= MAX_PLUGIN_SCREENS {
                            self.plugin_screens.remove(0);
                        }
                        self.plugin_screens.push(screen)
                    }
                }
                true
            }
            ServerMessage::PluginCells(cells) => {
                let changed = cells != self.plugin_cells;
                self.plugin_cells = cells;
                changed
            }
            // ★ 화면을 여는 판단은 **여기서 안 한다** — 뒤늦거나 남의 요청의 회신을
            // 걸러야 하고(정본 `_want_search_all`), 그 게이트는 서버로 무엇을 보냈는지
            // 아는 뷰의 몫이다(스펙 화면과 갈리는 자리 — 저건 서버가 흐름을 정한다).
            ServerMessage::SearchResults(sr) => {
                self.search_results = Some(sr);
                true
            }
            // 한/영 교정 회신(pytmux-869) — 피드백·되돌리기 창은 상태 기계를 쥔 뷰의 몫이다.
            ServerMessage::ImeFix { ok, id, .. } => {
                self.ime_fix_replies.push((id, ok));
                false
            }
            ServerMessage::PluginScreenClose { id } => {
                let before = self.plugin_screens.len();
                self.plugin_screens.retain(|s| s.id != id);
                before != self.plugin_screens.len()
            }
            ServerMessage::Status(status) => {
                // 세션 이름은 full status 에만 실릴 수 있다 — 안 왔으면 들고 있던 것을
                // 지킨다(델타마다 비우면 `#S` 가 깜빡인다).
                if let Some(name) = status.fields.get("session").and_then(|v| v.as_str())
                    && !name.is_empty()
                {
                    self.session = name.to_owned();
                }
                // 원격 보기의 실효 능력(pytmux-875) — 탭 목록이 실린(온전한) status 만 판정한다.
                // 칸이 없으면 비운다(로컬 탭 · 옛 서버). 조각 status(GUI 포커스 등)는 안 건드린다.
                if status.fields.contains_key("windows") {
                    self.view_lacks = crate::server_caps::parse_view_lacks(&status.fields);
                }
                let mut content_tabs_changed = false;
                if let Some(ws) = status.fields.get("windows").and_then(|v| v.as_array()) {
                    let content_tabs: Vec<_> = ws
                        .iter()
                        .map(|w| {
                            (w.get("kind").and_then(|k| k.as_str()) == Some("content")).then(|| {
                                w.get("content").and_then(|c| c.as_str()).unwrap_or_default().to_owned()
                            })
                        })
                        .collect();
                    // GUI 는 콘텐츠 표식이 붙는 탭 위치를 본다.
                    let [before, after] = [&self.content_tabs, &content_tabs].map(|tabs| {
                        tabs.iter().enumerate().filter_map(|(i, kind)| kind.as_ref().map(|_| i))
                    });
                    content_tabs_changed = before.ne(after);
                    self.content_tabs = content_tabs;
                }
                let tabs = TabBar::from_status(&status);
                let flags = StatusFlags::from_status(&status);
                // 패널별 Claude 여부. **안 왔으면 들고 있던 것을 지킨다** — 델타마다
                // 비우면 작성창 인계가 status 사이에서 깜빡인다(기능 개요와 같은 규칙).
                if let Some(panes) = status.fields.get("panes_claude").and_then(|v| v.as_array())
                {
                    // ★ `claude` 칸은 **문자열 상태**다(`"idle"`·`"busy"`·`"limit"` · 아니면
                    //   null — 서버 `_pane_claude_entry` 가 `p._claude` 를 그대로 싣는다).
                    //   종전에는 bool `true` 만 셌고 시험도 가짜 `true` 를 주입해 공허 통과했다 —
                    //   실서버에서는 이 집합이 늘 비어 있었다(pytmux-588). 정본처럼 참값이면 Claude.
                    self.claude_panes = panes
                        .iter()
                        .filter(|entry| claude_state_on(entry.get("claude")))
                        .filter_map(|entry| entry.get("id").and_then(serde_json::Value::as_i64))
                        .collect();
                }
                let ph_changed = self.absorb_prompt_history(&status)
                    | self.absorb_ime_show(&status)
                    | self.absorb_ime_autoswitch(&status)
                    | self.absorb_ime_autoswitch_mode(&status);
                // 상태줄 표식(Tier B ③) — ★ **안 오면 「없음」이다.** 위 이웃들과
                // 반대 규칙이라 적어 둔다: 저것들은 델타에 안 실릴 수 있어 "안 왔으면
                // 지킨다"가 맞지만, 배지는 서버가 **매 status 마다 다시 만들고 비면
                // 키를 뺀다**. 여기서 지키면 끈 기능의 배지가 영영 남는다.
                let mut plugin_badges = status
                    .fields
                    .get("plugin_badges")
                    .and_then(|v| serde_json::from_value::<Vec<PluginBadge>>(v.clone()).ok())
                    .unwrap_or_default();
                // 은퇴한 기능의 배지는 옛 서버가 실어 보내도 받지 않는다(pytmux-930 — REC).
                plugin_badges.retain(|b| {
                    !RETIRED_BADGES.contains(&b.name.as_str())
                        && !RETIRED_BADGES.contains(&b.kind.as_str())
                });
                let badges_changed = plugin_badges != self.plugin_badges;
                self.plugin_badges = plugin_badges;
                // 표면은 **full 에만** 온다(목록은 서버가 도는 동안 안 변한다).
                //
                // 바뀐 것만 대입한다(통째로 갈아 끼우고 `true` 를 돌려주면 status 가 올
                // 때마다 화면을 다시 그린다 — 이 반환값의 존재 이유가 그걸 막는 것이다).
                let mut plugins_changed = false;
                if let Some(surface) = plugin_surface_from_status(&status)
                    && surface != self.plugin_surface
                {
                    self.plugin_surface = surface;
                    plugins_changed = true;
                }
                // 서버 표면 선택지 명령의 지금 값(pytmux-634) — 그 칸이 온 프레임에만 고친다.
                for opt in &self.plugin_surface.command_options {
                    if opt.state.is_empty() {
                        continue;
                    }
                    if let Some(v) = status.fields.get(&opt.state) {
                        let value = option_value_text(v);
                        self.plugin_option_values.insert(opt.name.clone(), value.to_owned());
                        let text = v.as_str().unwrap_or(value);
                        if self.plugin_option_text(&opt.name) != Some(text) {
                            self.plugin_option_texts.insert(opt.name.clone(), text.to_owned());
                            plugins_changed = true;
                        }
                    }
                }
                let previews_before = self.tab_previews.len();
                // 탭 목록을 실은 status 에서 사라진 탭의 미리보기를 버린다.
                if status.fields.get("windows").is_some_and(serde_json::Value::is_array) {
                    self.tab_previews
                        .retain(|&wid, _| tabs.tabs.iter().any(|tab| tab.wid == Some(wid)));
                }
                let changed = tabs != self.tabs
                    || flags != self.flags
                    || plugins_changed
                    || badges_changed
                    || content_tabs_changed
                    || ph_changed
                    || self.tab_previews.len() != previews_before;
                // pytmux-674: 활성 탭이 **바뀌면** 다시 그리기를 청한다 — 사람이 `redraw` 를
                // 친 것과 같다(정본 `client._on_active_tab_switched` 와 같은 규칙). 첫 status
                // (앞 탭이 없음)는 전환이 아니다 · 같은 탭의 status 는 안 센다(루프 방지).
                let active_tab = tabs.active();
                let switch_redraw = status.fields.get("switch_redraw");
                if self.held.is_some() {
                    if let Some(mut redraw) = switch_redraw
                        .and_then(|marker| <SwitchRedraw as serde::Deserialize>::deserialize(marker).ok())
                    {
                        redraw.nothing_nudged = redraw.idle.is_some() && redraw.pending.is_empty();
                        if self.switch_redraw.as_ref().is_none_or(|current| current.id != redraw.id) {
                            // 넛지가 비어도 서버가 `idle` 로 밝혔으면 붙든다(pytmux-939).
                            let keep = !redraw.pending.is_empty() || redraw.idle.is_some();
                            self.switch_redraw = keep.then_some(redraw);
                        }
                    } else if let (Some(tab), Some(current)) = (active_tab, &self.switch_redraw)
                        && (tab.remote || tab.wid != Some(current.wid))
                    {
                        self.switch_redraw = None;
                    }
                }
                let switch_redraw_wid = switch_redraw.and_then(|marker| marker.get("wid"))
                    .and_then(serde_json::Value::as_i64);
                let server_redrew = switch_redraw_wid.is_some()
                    && active_tab.is_some_and(|tab| !tab.remote && tab.wid == switch_redraw_wid);
                if let (Some(before), Some(after)) =
                    (tab_switch_key(self.tabs.active()), tab_switch_key(active_tab))
                    && before != after
                    && !server_redrew
                {
                    // pytmux-710: 전환만이 세운 요청은 새 탭만 흔든다(먼저 선 전체 요청은 안 좁힌다).
                    if !self.want_redraw {
                        self.redraw_window_only = true;
                    }
                    self.want_redraw = true;
                }
                self.tabs = tabs;
                self.flags = flags;
                changed
            }
            ServerMessage::Blocks { pane, blocks } => {
                let changed = self.blocks.get(&pane) != Some(&blocks);
                self.blocks.insert(pane, blocks);
                changed
            }
            ServerMessage::Cwd { pane, cwd } => {
                // `null`·빈 문자열은 **모르게 됐다**는 뜻이라 지운다 — 옛 기준을 들고
                // 있으면 조용히 틀린 경로를 푼다(밑줄은 멀쩡하고 복사한 값만 다르다).
                match cwd.filter(|s| !s.is_empty()) {
                    Some(path) => self.cwds.insert(pane, path.clone()) != Some(path),
                    None => self.cwds.remove(&pane).is_some(),
                }
            }
            // kitty 그림(pytmux-793 S2). 메타만으로는 화면이 안 바뀐다 — 바이트가 다 모여야 그린다.
            ServerMessage::ImgPut(meta) => self.images.put(meta),
            ServerMessage::ImgPlace { pane, alt, placements } => {
                self.images.place(pane, alt, placements)
            }
            ServerMessage::ImgData { hash, off, total, data } => {
                self.images.data(&hash, off, total, &data)
            }
            ServerMessage::EnterBlockMode { pane, start, history_id } => {
                self.pending_enter_block_mode = Some((pane, start, history_id));
                false
            }
            ServerMessage::Clipboard { pane: _, data, src } => {
                // 서버는 base64 를 안 푼다(OS 클립보드가 없다). 못 푸는 값은 **버린다** —
                // 잘린 base64 는 반쪽 글이 아니라 쓰레기이고, 억지로 풀면 «다른 글»이
                // 사용자의 클립보드에 앉는다. 화면은 안 바뀌므로 `false` 다.
                if let Some(bytes) = crate::command::b64_decode(&data) {
                    if let Ok(text) = String::from_utf8(bytes) {
                        if !text.is_empty() {
                            // 사용자가 누른 복사(pytmux-706)는 따로 담는다 — 앱의 OSC 52 와
                            // 다르게 다뤄야 한다(알림 · 페이스트 버퍼 · set-clipboard 무관).
                            if src.as_deref() == Some("user") {
                                self.pending_user_clipboard = Some(text);
                            } else {
                                self.pending_clipboard = Some(text);
                            }
                        }
                    }
                }
                false
            }
            ServerMessage::Bye => {
                self.closed = true;
                true
            }
            // 핸드셰이크 거절(`error` 낱말)은 뷰가 `proto::supervise` 로 먼저 가로챈다(pytmux-586 G5).
            ServerMessage::Error { msg, .. } => {
                self.push_notice(Notice::from(Severity::Error, msg.clone(), Source::Server));
                self.last_error = Some(msg);
                true
            }
            ServerMessage::RestartCheck { fields } => {
                // 사람이 읽을 줄로 푼다. **이름순**이라 서버가 필드를 늘려도 자리가
                // 흔들리지 않는다(`serde_json::Map` 은 넣은 순서를 지킬 수도, 아닐 수도
                // 있다 — 여기서 정렬해 못박는다).
                let mut rows: Vec<String> = fields
                    .iter()
                    .map(|(k, v)| format!("{k}: {v}"))
                    .collect();
                rows.sort();
                self.restart_check = rows;
                // ★ 원본 칸도 들고 있는다. 줄만 남기면 **판정에 쓸 값이 없다** —
                // 드라이런 게이트(`base::restart::evaluate`)가 이 칸들을 본다.
                self.restart_check_fields = fields;
                true
            }
            ServerMessage::Content { pane, kind, data } => {
                // 콘텐츠 패널이 아닌 id 의 회신(뒤늦음·남의 것)은 버린다.
                let Some(c) = self.contents.get_mut(&pane) else { return false };
                if !kind.is_empty() && kind != c.kind {
                    return false;
                }
                c.data = data.as_ref().and_then(crate::content::sanitize_data);
                c.received = Some(std::time::Instant::now());
                true
            }
            ServerMessage::Version { version, uptime, pid } => {
                // ★ 값 중 서버가 준 문자열(version)을 **마지막에** 끼운다 — 값 안의
                // `{...}` 가 재치환되지 않게(`i18n::tf` 는 순차 치환이다).
                self.version = Some(tf(
                    "서버 {version} · 가동 {min}분 · pid {pid}",
                    &[
                        ("min", ((uptime / 60.0) as i64).to_string().as_str()),
                        ("pid", pid.to_string().as_str()),
                        ("version", version.as_str()),
                    ],
                ));
                self.version_reply = Some(VersionReply {
                    version,
                    uptime,
                    pid,
                    received: std::time::Instant::now(),
                });
                true
            }
            ServerMessage::Notice { text, sev, i18n, key, kw } => {
                // 붙기 실패(pytmux-1004) — 뷰가 갓 넣은 인자 이력을 되무르게 대상을 남긴다.
                if key.as_deref() == Some("rnotice.attach_fail") {
                    if let Some(target) = kw.get("target").and_then(|v| v.as_str()) {
                        self.pending_attach_failures.push(target.to_owned());
                    }
                }
                let severity = Severity::parse(sev.as_deref());
                // 재료가 왔으면 **우리 로케일로** 다시 짓는다(로케일 ⓑ). 안 왔으면
                // 서버가 지은 글을 원문 키로 번역해 본다 — 자리가 없는 알림은 그것만으로
                // 영어가 된다(로케일 ⓐ).
                let text = i18n_say(&i18n, "text", &text);
                // 오류 등급만 상태줄 한 줄에도 건다 — 나머지는 이력에만 쌓는다(모든
                // 알림이 상태줄을 차지하면 정작 오류가 묻힌다).
                if severity == Severity::Error {
                    self.last_error = Some(text.clone());
                }
                self.push_notice(Notice::from(severity, text, Source::Server));
                true
            }
            // 선택 회신은 **화면이 아니라 클립보드로** 간다. 프로세스를 띄우는 일이라
            // 상태 누적기가 할 수 없고, 이벤트 루프가 `apply` 앞에서 가로챈다. 여기까지
            // 왔다면 그 가로채기가 빠진 것이다 — 조용히 사라지지 않게 팔을 적어 둔다.
            ServerMessage::Selection { .. } => false,
            // 트랜스크립트 꼬리도 화면 상태가 아니다 — 파싱해서 Claude 항목으로
            // 만드는 것은 이벤트 루프의 일이고(뷰는 그리기만 한다) 여기까지 오면
            // 그 가로채기가 빠진 것이다.
            ServerMessage::Claude { .. } => false,
            // tree/ok/pong/unknown 은 화면을 바꾸지 않는다.
            _ => false,
        }
    }

    /// 바뀐 행만 온 갱신을 캐시에 얹는다. 화면이 달라졌으면 `true`.
    ///
    /// # 기준이 없으면 얹지 않고 **다시 그려 달라고 청한다**
    ///
    /// 바탕이 없는 채로 바뀐 행만 들고 있으면 나머지 행을 영영 모른다 — 화면 절반이
    /// 빈 채로 굳는 것이 조용히 아무것도 안 하는 것보다 나쁘다. 파이썬 클라와 같은
    /// 처방이고(`_delta_no_base`), 요청은 패널마다 한 번으로 눌러 둔다.
    fn apply_delta(&mut self, delta: crate::message::ScreenDelta) -> bool {
        let Some(screen) = self.screens.get_mut(&delta.pane) else {
            if self.delta_no_base.insert(delta.pane) {
                self.want_redraw = true;
                self.redraw_window_only = false;
            }
            return false;
        };
        for (y, row) in delta.rows {
            if y < screen.rows.len() {
                screen.rows[y] = row;
            } else if y == screen.rows.len() {
                // 서버가 행 수를 늘린 그 한 줄. 그 너머는 **버린다** — 사이가 빈 채로
                // 늘리면 없는 줄이 빈 줄로 그려져 화면이 조용히 어긋난다.
                screen.rows.push(row);
            }
        }
        // 델타가 아니라 매번 전체가 오는 것들(파이썬 클라와 같다).
        screen.cursor = delta.cursor;
        screen.wrap = delta.wrap;
        screen.top = delta.top;
        screen.scroll = delta.scroll;
        // 접힌 화면은 항상 full 로 온다.
        screen.view = None;
        if delta.alt.is_some() {
            screen.alt = delta.alt;
        }
        true
    }

    /// 상태줄 표식(줌·동기화·감시·자동 이름 …).
    pub fn flags(&self) -> &StatusFlags {
        &self.flags
    }

    /// 기능이 기여한 명령·메뉴·설정([`FeatureSurface`]).
    pub fn plugin_surface(&self) -> &FeatureSurface {
        &self.plugin_surface
    }

    /// 지금 그릴 스펙 화면(없으면 `None`).
    pub fn plugin_screen(&self) -> Option<&PluginScreen> {
        self.plugin_screens.last()
    }

    /// 마지막 전역 검색 회신(없으면 아직 안 물은 것).
    pub fn search_results(&self) -> Option<&SearchResults> {
        self.search_results.as_ref()
    }

    /// 맨 위 판의 **지금 커서**를 그 판에 적어 둔다(pytmux-638 ③) — 위에 다른 판이 쌓였다가
    /// 걷히면 그 자리로 돌아온다(정본은 아래 화면 인스턴스가 제 커서를 그대로 든다).
    pub fn hold_plugin_selection(&mut self, row: usize) {
        if let Some(top) = self.plugin_screens.last_mut() {
            top.selected = row;
        }
    }

    /// 한 판 물러난다 — 상세에서 `Esc` 를 누르면 **방금 보던 목록**으로 돌아간다.
    /// 돌려주는 값은 "아직 화면이 남았나"다(false 면 화면을 통째로 닫는다).
    pub fn pop_plugin_screen(&mut self) -> bool {
        self.plugin_screens.pop();
        !self.plugin_screens.is_empty()
    }

    /// 화면을 통째로 접는다(다른 화면으로 갈아탈 때).
    pub fn clear_plugin_screens(&mut self) {
        self.plugin_screens.clear();
    }

    /// 활성 패널의 오버레이를 켜고 끈다(패리티 G7b/G7c · `prefix t` · 달력).
    ///
    /// 패널이 없으면 `None` — 붙기 전에 눌린 키다. 한 패널엔 **오버레이 하나**라
    /// (정본 규칙) 켜면 그 패널의 다른 것을 닫고 그 사실을 `closed` 로 돌려준다 —
    /// 서버에도 그 끔을 알려야 두 그림이 겹쳐 그려지지 않는다.
    pub fn toggle_overlay(&mut self, name: &str) -> Option<OverlayToggle> {
        let active = self.layout.as_ref()?.active;
        let on_now = self.overlays.get(name).is_some_and(|on| on.contains(&active));
        self.set_overlay(name, !on_now)
    }

    /// 오버레이를 **명시적으로** 켜거나 끈다(`open-clock`·`close-calendar` 등).
    ///
    /// # 왜 토글과 따로 있나 (§10-21ⓡ)
    ///
    /// 제보: `close-clock`·`close-calendar` 가 안 먹는다. 뿌리는 우리에게 **토글밖에
    /// 없어서** 그 이름들이 팔레트에서 서버로 넘어가(`plugin_open`) "화면 스펙이 없다"로
    /// 거절당한 것이다 — 화면을 여는 명령이 아니라 **상태를 바꾸는 명령**이라 그 경로가
    /// 통째로 틀렸다.
    ///
    /// 정본의 계약 셋을 그대로 가져온다(`pytmuxlib/overlays/calendar/__init__.py` · 회귀
    /// `tests/test_client.py`): **켜기는 멱등** · 끄기는 끔 · 대상은 **활성 패널** ·
    /// 시계와 달력은 **상호 배타**(하나를 켜면 다른 하나는 닫힌다).
    ///
    /// 돌려주는 `closed` 는 "이 켜기 때문에 닫힌 다른 오버레이"다 — 뷰가 서버에도 그
    /// 사실을 알려야 서버가 그리던 셀을 지운다.
    pub fn set_overlay(&mut self, name: &str, on: bool) -> Option<OverlayToggle> {
        let active = self.layout.as_ref()?.active;
        if !on {
            // 멱등: 안 켜져 있어도 "껐다"로 답한다. 여기서 `None` 을 돌려주면 서버에
            // 알림이 안 가고, 서버가 그리던 셀이 남을 수 있다(끄기는 반복해도 안전하다).
            if let Some(set) = self.overlays.get_mut(name) {
                set.remove(&active);
            }
            return Some(OverlayToggle { pane: active, on: false, closed: None });
        }
        let closed: Vec<String> = self
            .overlays
            .iter_mut()
            .filter(|(other, on)| other.as_str() != name && on.contains(&active))
            .map(|(other, on)| {
                on.remove(&active);
                other.clone()
            })
            .collect();
        self.overlays.entry(name.to_owned()).or_default().insert(active);
        Some(OverlayToggle { pane: active, on: true, closed: closed.into_iter().next() })
    }

    /// **그 패널**에 떠 있는 오버레이 이름(없으면 `None`).
    ///
    /// 한 패널엔 오버레이 하나라([`set_overlay`](Self::set_overlay) 가 켜면서 나머지를
    /// 닫는다) 답은 많아야 하나다.
    pub fn overlay_on_pane(&self, pane: i64) -> Option<&str> {
        self.overlays
            .iter()
            .find(|(_, on)| on.contains(&pane))
            .map(|(name, _)| name.as_str())
    }

    /// **그 패널**의 오버레이를 끈다 — 껐으면 `(이름, 서버에 올릴 끔)`.
    ///
    /// # 왜 `set_overlay` 로 안 되나
    ///
    /// 저것은 **활성 패널** 전용이다(정본의 `prefix t`·팔레트가 그렇다). 여기서 필요한
    /// 것은 *누른 패널*을 지목해 끄는 길이다 — 비활성 패널에 뜬 시계를 눌러 닫는 것이
    /// 정본의 동작이고(`clientwidgets.py:544` 는 `_pane_at` 이 준 id 로 닫는다), 활성
    /// 패널로 넘겨 끄면 **엉뚱한 패널의 오버레이가 사라진다.**
    ///
    /// 안 켜져 있으면 `None` 이다 — 여기서 끄기의 멱등([`set_overlay`](Self::set_overlay))
    /// 을 흉내 내면 오버레이가 없는 패널을 누른 것까지 "닫았다"가 되어, 부르는 쪽이
    /// 그 클릭을 삼켜 버린다(선택·포커스가 통째로 죽는다).
    pub fn close_overlay_on_pane(&mut self, pane: i64) -> Option<(String, OverlayToggle)> {
        let name = self.overlay_on_pane(pane)?.to_owned();
        if let Some(on) = self.overlays.get_mut(&name) {
            on.remove(&pane);
        }
        Some((name, OverlayToggle { pane, on: false, closed: None }))
    }

    /// 입력기 배지 글(뷰가 넣는다). 상태를 모르는 판에서는 `None` — 모르는 것을
    /// "영문"이라고 단정하지 않는다.

    /// 비활성 패널 딤을 켜고 끈다(설정에서 읽은 값을 뷰가 넣는다).
    pub fn set_inactive_dim(&mut self, on: bool, ratio: f32) {
        self.inactive_dim = on.then_some(ratio.clamp(0.0, 0.8));
    }

    /// 패널 번호를 띄우거나 지운다(`prefix q`). 켜졌으면 `true`.
    pub fn toggle_pane_numbers(&mut self) -> bool {
        self.pane_numbers = !self.pane_numbers;
        self.pane_numbers
    }

    /// 지금 번호가 떠 있나.
    pub fn pane_numbers(&self) -> bool {
        self.pane_numbers
    }

    /// 「번호는 내가 그린다」 — 합성기가 그 칸을 안 찍게 한다(pytmux-461).
    pub fn draw_pane_numbers_natively(&mut self) {
        self.native_pane_numbers = true;
    }

    /// 번호를 지운다. 지웠으면 `true` — 뷰가 "이 키로 사라졌다"를 알 수 있다.
    pub fn clear_pane_numbers(&mut self) -> bool {
        let was = self.pane_numbers;
        self.pane_numbers = false;
        was
    }

    /// 번호 `n` 번 패널의 id. 번호는 레이아웃 순서(파이썬과 같은 0부터)다.
    pub fn pane_by_number(&self, n: usize) -> Option<i64> {
        self.layout.as_ref()?.panes.get(n).map(|p| p.id)
    }

    /// 화면 좌표 클릭이 오버레이의 **누를 수 있는 자리**에 맞았나 —
    /// 맞았으면 `(오버레이 이름, 패널, 되돌려 줄 이름)`.
    ///
    /// 이름의 뜻은 **모른다**. 달력의 `‹` 가 지난달인지 지난해인지는 기능이 정하고
    /// (설계 §4.4) 우리는 그 자리를 눌렀다는 사실만 올린다 — 그래서 새 오버레이가
    /// 생겨도 여기는 안 바뀐다.
    /// 화면 좌표 클릭이 **화면을 여는 자리**에 맞았나 — 맞았으면 `(화면 이름, 패널)`.
    ///
    /// [`overlay_zone_at`](Self::overlay_zone_at) 과 같은 자리 목록을 보되 `opens` 가
    /// 실린 것만 고른다. 같은 자리를 `plugin_overlay_action` 으로 보내면 서버가 그
    /// 이름을 아무도 안 집어 조용히 사라지는데(눌렀는데 아무 일도 안 나는, 이 저장소의
    /// 상습 결함), **그것을 막는 것은 부르는 차례가 아니라 저쪽의 가드다** — `opens`
    /// 나 `send` 가 실린 자리면 `overlay_zone_at` 이 스스로 `None` 을 준다. 그래서 셋은
    /// 서로 배타적이고, 뷰는 정본과 같은 차례(화살표 → 판 클릭으로 닫기 → 화면·치기)로
    /// 물어도 된다(pytmux-156).
    pub fn open_zone_at(&self, x: u16, y: u16) -> Option<(String, i64)> {
        let z = self.zone_at(x, y)?;
        (!z.opens.is_empty()).then(|| (z.opens.clone(), z.pane))
    }

    /// 화면 좌표 클릭이 **그 패널에 치는 자리**에 맞았나 — 맞았으면 `(패널, 칠 바이트)`.
    ///
    /// 세 번째 갈래다([`PluginZone::send`]). Claude busy footer 의 `esc to interrupt`
    /// 가 이 길로 오고, 우리는 그 바이트를 그 패널에 넣는다 — **활성 패널을 안 바꾼다**
    /// (비활성 Claude 패널의 footer 를 눌러 놓고 지금 보는 패널을 멈추면 안 된다.
    /// 정본이 `send_input_pane` 을 쓰는 이유가 그것이다).
    pub fn send_zone_at(&self, x: u16, y: u16) -> Option<(i64, Vec<u8>)> {
        let z = self.zone_at(x, y)?;
        (!z.send.is_empty()).then(|| (z.pane, z.send.clone().into_bytes()))
    }

    /// `(x,y)` 를 덮는 자리 하나 — 팝업 뒤는 안 본다.
    fn zone_at(&self, x: u16, y: u16) -> Option<&PluginZone> {
        // 팝업이 떠 있으면 뒤에 가려진 화살표는 클릭 대상이 아니다(68295 빚 —
        // `pane_at` 의 팝업 우선 규칙과 같은 이유).
        if self.popup().is_some() {
            return None;
        }
        let (x, y) = (x as i64, y as i64);
        self.plugin_cells
            .zones
            .iter()
            .find(|z| x >= z.x && x < z.x + z.w.max(1) && y >= z.y && y < z.y + z.h.max(1))
    }

    pub fn overlay_zone_at(&self, x: u16, y: u16) -> Option<(String, i64, String)> {
        let zone = self.zone_at(x, y)?;
        // 화면을 여는 자리도, 패널에 치는 자리도 이 길이 아니다 — `plugin_overlay_action`
        // 으로 보내면 서버가 **그 오버레이를 켠 적이 있나**를 먼저 보고(`servercmd` 의
        // `state is None → return`), Claude footer 처럼 오버레이가 아닌 자리는 그 상태가
        // 영영 없어 **조용히 사라진다**(눌렀는데 아무 일도 안 나는, 이 저장소의 상습
        // 결함). 그런 자리는 `open_zone_at`·`send_zone_at` 이 가져간다.
        if !zone.opens.is_empty() || !zone.send.is_empty() {
            return None;
        }
        Some((zone.name.clone(), zone.pane, zone.act.clone()))
    }

    /// 활성 패널의 오버레이가 이 키를 가져가나 — 가져가면
    /// `(오버레이 이름, 패널, 되돌려 줄 이름)`.
    ///
    /// **활성 패널에 떠 있을 때만** 가로챈다: 그 패널은 이미 오버레이에 덮여 있으니
    /// 셸 입력을 가리지 않는다(정본 `client_overlay_key` 와 같은 규칙).
    pub fn overlay_key(&self, name: &str) -> Option<(String, i64, String)> {
        let active = self.layout.as_ref()?.active;
        let key = self
            .plugin_cells
            .keys
            .iter()
            .find(|k| k.pane == active && k.key == name)?;
        Some((key.name.clone(), active, key.act.clone()))
    }

    /// 마지막으로 받은 트리(`request_tree` 회신). 요청 전이면 `None`.
    pub fn tree(&self) -> Option<&Tree> {
        self.tree.as_ref()
    }

    /// 마지막으로 받은 페이스트 버퍼 목록.
    pub fn buffers(&self) -> &[BufferItem] {
        &self.buffers
    }

    /// 트리를 **한 줄짜리 목록**으로 편다(패리티 G3b).
    ///
    /// # 왜 proto 인가
    ///
    /// 두 뷰가 각자 펴면 같은 트리가 화면마다 다르게 보인다(들여쓰기·라벨·순서). 그리고
    /// 목록 화면은 **줄 번호로 고르므로**, 펴는 순서가 갈리면 GUI 에서 고른 것과 TUI 에서
    /// 고른 것이 달라진다 — 조용한 어긋남이다.
    ///
    /// # 정본과 같은 줄 (pytmux-593 · `ChooseTreeScreen.compose`)
    ///
    /// - **세션 머리줄이 없다** — 정본은 모든 세션의 창을 평평하게 잇는다(사람 결정
    ///   2026-11-13: 정본에 맞춘다).
    /// - 창 줄 = `{* }{index}:{name}  ({N} panes)` — 번호는 **원래 index** 다(정본 그대로).
    ///   활성 표식(정본 `▾`/`▸`)은 글이 아니라 `active` 칸이고 그리는 쪽이 칠한다(ⓑ).
    /// - 패널 줄은 **패널이 하나여도** 싣는다 — 종전엔 둘 이상일 때만이라 패널별 명령과
    ///   로컬/원격을 볼 수 없었다. 글은 [`pane_row_label`].
    /// 대조 = `proto/tests/tree_row_conformance.rs`(정본 `compose` 를 직접 돌린 픽스처).
    pub fn tree_rows(&self) -> Vec<TreeRow> {
        let Some(tree) = &self.tree else {
            return Vec::new();
        };
        let mut rows = Vec::new();
        for session in &tree.sessions {
            for window in &session.windows {
                let pin = if window.pinned { "* " } else { "" };
                rows.push(TreeRow {
                    depth: 0,
                    label: format!(
                        "{pin}{}:{}  ({} panes)",
                        window.index,
                        window.name,
                        window.panes.len()
                    ),
                    window: Some(window.index),
                    pane: None,
                    active: window.active,
                });
                for pane in &window.panes {
                    rows.push(TreeRow {
                        depth: 1,
                        label: pane_row_label(pane, false),
                        window: Some(window.index),
                        pane: Some(pane.id),
                        active: false,
                    });
                }
            }
        }
        rows
    }

    /// 탭 스위처의 줄들 — 탭바의 **시각 순서** 그대로 + 로컬 탭의 패널 하위행.
    ///
    /// 파이썬 `open_tab_switcher`(07-16 확장)와 같은 규칙: 팝업은 즉시 열리고(탭
    /// 목록은 `status` 로 이미 안다), 패널 하위행은 서버 `tree` 회신이 오면 **뒤늦게**
    /// 끼어든다 — **패널 2개 이상인 로컬 탭** 밑에만(하나뿐이면 탭 줄과 같은 말이고,
    /// 원격 탭의 패널 구성은 업스트림 소유라 여기서 안 편다). 패널 줄에서 고르면
    /// 그 탭 + 그 패널로 간다(뷰의 `picked` 가 트리와 같은 팔로 푼다).
    ///
    /// # 정본과 같은 넷 (pytmux-620 · `open_tab_switcher`·`_fill_tab_switcher_panes`·`add_panes`)
    ///
    /// 1. **줄 차례 = 시각 순서**(비고정 → 고정 · `_visual_tab_order`) — 번호만 시각 번호로
    ///    붙이고 줄은 `tabs()` 차례로 돌던 것을 고쳤다(원격이 섞이면 번호와 줄이 어긋났다).
    /// 2. **내 세션만** — tree 회신은 서버의 전 세션을 담는다. 다른 세션의 같은 index 창
    ///    패널이 내 탭 밑에 붙지 않게 `status.session` 의 창만 본다(세션 이름을 모르면
    ///    거르지 않는다 — 정본 `if mine and …`).
    /// 3. **원격 탭 패널** — 로컬 tree 에 없으므로 status 가 실어 준 `Tab::panes` 로 채운다.
    /// 4. 글 — 탭 줄 `{* }{번호}:{이름}`(벨·활동·완료 표식은 글에 안 넣는다 — 정본 글과 같게 ·
    ///    사람 결정 2026-11-13), 패널 줄 [`pane_row_label`](제목이 앱 이름과 같으면 뺀다).
    ///    활성 표식(정본 `▸`·굵게)은 `active` 칸으로 그리는 쪽이 칠한다(ⓑ).
    /// 대조 = `proto/tests/tab_switcher_conformance.rs`(정본 세 함수를 직접 돌린 픽스처).
    pub fn switcher_rows(&self) -> Vec<TreeRow> {
        let mut rows = Vec::new();
        let tabs = &self.tabs().tabs;
        let mine = self.session.as_str();
        // 번호는 탭바 라벨과 같은 수 — 고정 구역은 1 부터 다시 센다(pytmux-678).
        let nums = self.tabs().visual_numbers();
        for i in self.tabs().visual_order() {
            let tab = &tabs[i];
            let pin = if tab.pinned { "* " } else { "" };
            rows.push(TreeRow {
                depth: 0,
                label: format!("{pin}{}:{}", nums[i], tab.name),
                window: Some(tab.index),
                pane: None,
                active: tab.active,
            });
            // 로컬 = 내 세션의 tree · 원격 = status 의 요약(정본 `panes_by_index` 의 두 채널).
            let local = self.tree.as_ref().and_then(|tree| {
                tree.sessions
                    .iter()
                    .filter(|s| mine.is_empty() || s.name == mine)
                    .flat_map(|s| s.windows.iter())
                    .find(|w| w.index == tab.index)
                    .map(|w| &w.panes)
            });
            let panes = match (tab.remote, local) {
                (false, Some(panes)) => Some(panes),
                _ if tab.remote => tab.panes.as_ref(),
                _ => None,
            };
            let Some(panes) = panes else { continue };
            if panes.len() < 2 {
                continue;
            }
            for pane in panes {
                rows.push(TreeRow {
                    depth: 1,
                    label: pane_row_label(pane, true),
                    window: Some(tab.index),
                    pane: Some(pane.id),
                    active: false,
                });
            }
        }
        rows
    }

    /// 서버로 보낼 `request_content` 대상 패널들(가져가면 비운다 · pytmux-746).
    /// 프레임 모양은 [`crate::content::request_frame`]. 콘텐츠 패널이 **처음 보일 때만** 하나씩 선다.
    pub fn take_content_requests(&mut self) -> Vec<i64> {
        std::mem::take(&mut self.content_requests)
    }

    /// kitty 그림 상태(pytmux-793 S2) — 배치·메타·다 모인 바이트.
    pub fn images(&self) -> &crate::images::ImageStore {
        &self.images
    }

    /// 서버로 보낼 `img-get` 해시들(가져가면 비운다). 배치가 가리키는데 바이트가 없는 것만
    /// 한 번씩 선다 — 프레임은 [`crate::command::Outgoing::ImgGet`].
    pub fn take_image_requests(&mut self) -> Vec<String> {
        self.images.take_requests()
    }

    /// 이 패널의 콘텐츠 상태(셸 패널이면 `None`).
    pub fn content(&self, pane: i64) -> Option<&ContentPane> {
        self.contents.get(&pane)
    }

    /// 활성 패널이 콘텐츠 패널인가 — 그렇다면 그 상태. 입력 라우팅(글자 키는 서버로 안 보낸다)이 묻는다.
    pub fn active_content(&self) -> Option<(i64, &ContentPane)> {
        let id = self.layout.as_ref()?.active;
        self.contents.get(&id).map(|c| (id, c))
    }

    /// 탭 `index` 가 콘텐츠 탭이면 그 종류(`status.windows[i].content`).
    pub fn content_tab_kind(&self, index: usize) -> Option<&str> {
        self.content_tabs.get(index)?.as_deref()
    }

    /// 콘텐츠 패널의 스크롤 자리를 `delta` 줄 옮긴다(0..=`max` 로 접는다). 새 자리를 돌려준다.
    pub fn scroll_content(&mut self, pane: i64, delta: i64, max: usize) -> Option<usize> {
        let c = self.contents.get_mut(&pane)?;
        let next = (c.scroll as i64 + delta).clamp(0, max as i64) as usize;
        c.scroll = next;
        Some(next)
    }

    /// "다시 그려 달라"를 보내야 하는가(가져가면 표식을 내린다).
    ///
    /// 뷰가 이 값을 보고 [`Command::RequestRedraw`](crate::command::Command::RequestRedraw)
    /// 를 보낸다 — 상태 누적기는 소켓을 모른다.
    pub fn take_redraw_request(&mut self) -> bool {
        self.take_redraw_command().is_some()
    }

    /// 보낼 「다시 그려 달라」 명령(가져가면 표식을 내린다) — 탭 전환만이 세운 요청이면
    /// 새 탭만 흔드는 [`Command::RequestRedrawWindow`](crate::command::Command::RequestRedrawWindow)
    /// (pytmux-710), 아니면 전체 [`Command::RequestRedraw`](crate::command::Command::RequestRedraw).
    pub fn take_redraw_command(&mut self) -> Option<crate::command::Command> {
        let window_only = std::mem::take(&mut self.redraw_window_only);
        if !std::mem::take(&mut self.want_redraw) {
            return None;
        }
        Some(if window_only {
            crate::command::Command::RequestRedrawWindow
        } else {
            crate::command::Command::RequestRedraw
        })
    }

    /// 기능이 얹은 셀 기여(Tier B) — **네이티브 상태**(Tier D)를 읽는 자리이기도 하다.
    ///
    /// 합성기는 이 값을 안에서 쓰지만 **네이티브로 그리는 오버레이는 캔버스가 아니라
    /// 뷰가 그린다**(pytmux-458·459) — 그래서 뷰가 읽을 길이 있어야 한다.
    pub fn plugin_cells(&self) -> &PluginCells {
        &self.plugin_cells
    }

    pub fn layout(&self) -> Option<&Layout> {
        self.layout.as_ref()
    }

    /// 이 탭에 마지막으로 도착한 미리보기.
    pub fn tab_preview(&self, wid: i64) -> Option<&TabPreview> {
        self.tab_previews.get(&wid)
    }

    /// 이 탭의 미리보기를 비운다.
    pub fn clear_tab_preview(&mut self, wid: i64) {
        self.tab_previews.remove(&wid);
    }

    /// 미리보기의 패널들을 탭 격자에 합성한다.
    pub fn tab_preview_canvas(&self, wid: i64) -> Option<Canvas> {
        let preview = self.tab_preview(wid)?;
        let mut canvas = Canvas::new(usize::from(preview.cols), usize::from(preview.rows));
        for pane in &preview.panes {
            canvas.blit_pane(
                &pane.rows,
                usize::from(pane.x),
                usize::from(pane.y),
                usize::from(pane.w),
                usize::from(pane.h),
            );
        }
        Some(canvas)
    }

    pub fn tabs(&self) -> &TabBar {
        &self.tabs
    }

    pub fn is_closed(&self) -> bool {
        self.closed
    }

    pub fn last_error(&self) -> Option<&str> {
        self.last_error.as_deref()
    }

    /// 상태줄 한 줄에서 **표시만** 걷어낸다(§10-21ⓦ).
    ///
    /// # 이력은 남는다
    ///
    /// 지나간 오류는 알림 화면이 갖는다(`note_error_history`). 여기서 지우는 것은 "지금
    /// 보이는 한 줄"뿐이다 — 닫기가 이력까지 지우면 그 줄을 눌러 이력으로 가는 동선
    /// (ⓦ⑶)이 무의미해진다.
    pub fn clear_error(&mut self) {
        self.last_error = None;
    }

    /// 끌어온 탭을 지금 보는 탭에 합칠 수 있나(정본 `_drag_merge_ok`).
    /// 로컬은 로컬 화면에만, 원격은 같은 호스트에만 붙인다. 자기 탭은 서버도 거절한다.
    pub fn tab_merge_ok(&self, src_index: usize) -> bool {
        let Some(src) = self.tabs.by_index(src_index) else {
            return false;
        };
        let active = self.tabs.active();
        if active.is_some_and(|tab| tab.index == src_index) {
            return false;
        }
        if !src.remote {
            return !active.is_some_and(|tab| tab.remote);
        }
        active
            .and_then(crate::tabs::Tab::remote_host)
            .is_some_and(|host| src.remote_host() == Some(host))
    }

    /// 지금 보는 탭이 원격이면 그 **호스트**. 아니면 `None`.
    ///
    /// 판정 기준은 파이썬 `_active_remote_host` 와 같다 — 병합 탭바의 이름
    /// (`⇄host:name`)에서 호스트를 읽는다.
    pub fn active_remote_host(&self) -> Option<&str> {
        self.tabs
            .tabs
            .iter()
            .find(|t| t.active && t.remote)
            .and_then(|t| t.display().host)
    }

    /// `merge-remote-tab` 후보 — **같은 호스트의, 지금 탭이 아닌 원격 탭**들.
    ///
    /// 서버에 따로 물을 것이 없다: 페더레이션의 요점이 원격 탭을 **이 탭바에** 끼워
    /// 넣는 것이라, 목록은 이미 우리 손에 있다.
    ///
    /// 돌려주는 것은 `(전역 index, 화면에 적을 줄)`. index 는 서버 `join_pane` 이
    /// 원격 로컬 index 로 바꿔 업스트림에 릴레이하는 값이다(파이썬과 같다).
    pub fn merge_candidates(&self) -> Vec<(usize, String)> {
        let Some(host) = self.active_remote_host() else {
            return Vec::new();
        };
        self.tabs
            .tabs
            .iter()
            .filter(|t| t.remote && !t.active && t.display().host == Some(host))
            .map(|t| (t.index, format!("{}: {}", t.index + 1, t.name)))
            .collect()
    }

    /// `run-shell` 의 마지막 출력.
    pub fn shell_output(&self) -> &[String] {
        &self.shell_output
    }

    /// 셸 출력을 담는다. 40줄까지만(파이썬 `_run_shell` 과 같은 상한).
    pub fn set_shell_output(&mut self, text: &str) {
        self.shell_output = py_splitlines(text).into_iter().take(40).map(str::to_owned).collect();
    }

    /// 재시작 점검 결과 줄들(`restart-check` 회신). 묻기 전에는 비어 있다.
    pub fn restart_check(&self) -> &[String] {
        &self.restart_check
    }

    /// 떠 있는 팝업(`display-popup`). 없으면 `None`.
    ///
    /// 입력을 여기 `id` 로 보내야 그 PTY 에 닿는다 — 팝업은 트리 밖이라 **활성 패널이
    /// 될 수 없다**(서버가 활성 패널로 흘리는 평소 경로로는 영영 안 간다).
    pub fn popup(&self) -> Option<&crate::message::PopupLayout> {
        self.layout.as_ref()?.popup.as_ref()
    }

    /// 활성 패널 **위쪽**(같은 열 범위)에 다른 패널이 있나.
    ///
    /// 크롬 포커스(`e_up`)가 이걸 본다 — 위에 패널이 더 있으면 `↑` 는 여전히 패널 이동이고,
    /// 없을 때만 포커스가 탭바로 나간다. 파이썬 `_pane_above` 와 같은 판정이다.
    pub fn pane_above(&self) -> bool {
        self.pane_beyond(true)
    }

    /// 아래쪽에 다른 패널이 있나(`e_down` 이 본다).
    pub fn pane_below(&self) -> bool {
        self.pane_beyond(false)
    }

    /// `↑`/`↓` 방향에 **가로로 겹치는** 다른 패널이 있는지.
    ///
    /// 겹침을 따지는 이유: 왼쪽 아래에 패널이 있어도 그건 `↓` 로 갈 수 있는 패널이 아니다.
    /// 겹침을 안 보면 옆 열의 패널 때문에 가장자리 판정이 틀린다.
    fn pane_beyond(&self, above: bool) -> bool {
        let Some(layout) = self.layout.as_ref() else {
            return false;
        };
        let Some(active) = layout.panes.iter().find(|p| p.active) else {
            return false;
        };
        layout.panes.iter().any(|p| {
            if p.id == active.id {
                return false;
            }
            let beyond = if above {
                p.y + p.h <= active.y
            } else {
                p.y >= active.y + active.h
            };
            let overlaps =
                !(p.x + p.w <= active.x || p.x >= active.x + active.w);
            beyond && overlaps
        })
    }

    /// 상태줄 형식 문자열이 쓸 값들([`crate::status::expand`]).
    ///
    /// **두 뷰가 각자 모으면 갈린다** — 한쪽에서만 `#I` 가 하나 어긋나는 식으로. 그래서
    /// 여기 한 곳이 만든다.
    pub fn status_ctx(&self) -> crate::status::StatusCtx {
        let active = self.tabs.tabs.iter().position(|t| t.active);
        crate::status::StatusCtx {
            session: self.session.clone(),
            // ★ **보이는 번호**(1부터)다. 내부 자리를 적으면 탭바의 번호와 하나씩
            // 어긋나고, 그건 눈으로 잡기 가장 어려운 부류다.
            tab_number: active.map(|i| i + 1),
            tab_name: active
                .and_then(|i| self.tabs.tabs.get(i))
                .map(|t| t.name.clone())
                .unwrap_or_default(),
            pane_title: self.flags.pane_title.clone(),
        }
    }

    /// 지금 하단에 떠 있는 배지들 — 크롬 포커스(`e_down`)가 순환하는 목록.
    ///
    /// **두 뷰가 각자 세면 갈린다**(한쪽에만 `원격` 이 뜨는 식으로). 그래서 목록은 여기
    /// 한 곳이 만든다. 있을 때만 싣는 `알림` 은 파이썬 `_status_buttons` 가 존재하는
    /// zone 만 세는 것과 같은 규칙이다.
    pub fn badges(&self) -> Vec<crate::Badge> {
        use crate::Badge;
        let mut out = Vec::new();
        // ★ **`서버`·`시계`·`달력` 은 여기 없다**(제보 §10-21ⓑ, 2026-08-02).
        //
        // 제보: *"왼쪽 하단의 `Server` `Clock` `Calendar` 표시가 없어야 한다 — 오른쪽
        // 하단의 `ALIENWARE 20:09 2026-08-02` 와 **완전히 같은 역할**이라 중복이다."*
        //
        // 그때 열려 있던 물음은 "지우면 그 마우스 동선이 사라지는데 어디에 두나"였고,
        // **ⓑ2 가 그 답이었다**: 오른쪽 글자가 이미 그 동작을 갖고 있다 — `#h` 구간은
        // `Badge::Host`, `%H:%M` 은 `Badge::Clock`, `%Y-%m-%d` 는 `Badge::Calendar` 로
        // 이어진다(`crate::status::run_badge`). 2026-08-02 라이브에서 셋 다 실제로
        // 동작하는 것을 확인하고 지웠다 — **먼저 재고 나서 지운 것**이지 옮길 곳을
        // 믿고 지운 것이 아니다.
        //
        // ⚠ `status_right` 에서 그 토큰들을 지운 사람에게는 **마우스 입구가 사라진다**.
        // 키·팔레트는 남는다(`prefix t` · `clock-mode` · `calendar-mode` · `status`) —
        // 정본도 상태줄 형식을 비우면 그 버튼들이 같이 사라지므로 결이 같다.
        // ★ **알림이 마지막이다**(pytmux-367). 이 목록의 차례는 크롬 포커스(`e_down`)가
        //   도는 차례이고, 그것은 **눈에 보이는 왼→오** 여야 한다. 알림 배지는 정본과
        //   같이 **우측 무리의 머리**(host·시각·날짜 앞)에 그려지므로 마지막이다.
        //   종전에는 이 줄이 맨 앞이었고 그래서 GUI 는 알림을 왼쪽 무리에 그렸다 —
        //   제보가 지목한 그 갈림이다.
        //
        // ⚠ 자리를 옮기는 것은 뷰지만 **차례를 정하는 것은 여기**다: 뷰가 그리는 무리와
        //   포커스가 도는 차례가 갈리면 탭 순서가 화면과 어긋난다.
        if self.notices.len() > 0 {
            out.push(Badge::Notices);
        }
        out
    }

    /// 정본 esc 모드 **하단 동선**의 목록 — 정본 `client._status_buttons` 의 차례 그대로다
    /// (pytmux-604): 서버가 `nav` 로 선언한 표식(usage·rec — 서버 차례) → 알림 →
    /// 우측 구간의 서버·시계·달력(`right` — **그려진 구간 차례** · 같은 것은 한 번) → 활성
    /// 패널의 권한모드 footer(`zones` 의 `nav` 가 그 패널에 있을 때).
    ///
    /// [`badges`](Self::badges) 와 따로 두는 이유: 저것은 **그릴 칩**의 목록이고(알림 하나),
    /// 이것은 **키가 도는 자리**의 목록이다 — 종전에는 둘이 같아서 서버·시계·달력·Claude
    /// 배지·권한모드 footer 에 키보드로 닿을 길이 없었다.
    pub fn nav_badges(&self, right: &[crate::Badge]) -> Vec<crate::Badge> {
        self.nav_badges_with(right, false)
    }

    /// [`nav_badges`](Self::nav_badges) + **수동 닫기 메시지**(pytmux-638 ②). 그 메시지가 떠
    /// 있으면(`message_dismissable`) 정본 `_status_buttons` 는 줄 전체를 덮은 메시지를 닫는
    /// `msg` 만 두고, 알림 배지가 그려져 있으면 `notices` 를 함께 준다(이력으로는 가야 한다).
    /// 메시지는 뷰가 든다(이 클라의 한 줄) — 그래서 그 사실만 받는다.
    pub fn nav_badges_with(
        &self,
        right: &[crate::Badge],
        message_dismissable: bool,
    ) -> Vec<crate::Badge> {
        use crate::Badge;
        if message_dismissable {
            let mut out = vec![Badge::Message];
            if self.notices.len() > 0 {
                out.push(Badge::Notices);
            }
            return out;
        }
        let mut out: Vec<Badge> = self
            .plugin_badges
            .iter()
            .enumerate()
            .filter(|(_, b)| b.nav)
            .filter_map(|(i, _)| u8::try_from(i).ok().map(Badge::ServerMark))
            .collect();
        if self.notices.len() > 0 {
            out.push(Badge::Notices);
        }
        for b in right {
            if matches!(b, Badge::Host | Badge::Clock | Badge::Calendar) && !out.contains(b) {
                out.push(*b);
            }
        }
        if self.perm_nav_zone().is_some() {
            out.push(Badge::Perm);
        }
        out
    }

    /// 동선이 서버 표식 `picked` 번째에 와 있을 때 **함께 강조할 표식 번호들**(pytmux-928).
    ///
    /// 정본은 ctx 글과 한도 글을 한 세그먼트(`render_segs` 의 `rest`)로 그려 «사용량» 포커스가
    /// 둘을 함께 칠한다. 우리는 칩 여럿으로 그리므로 서버가 선언한 [`PluginBadge::zone`] 이 같은
    /// 표식을 묶는다 — 갈래(`kind`)로 짐작하지 않는다. 존이 없으면(옛 서버) 자기 하나다.
    /// 번호는 [`plugin_badges`](Self::plugin_badges) 의 자리이고 오름차순이다.
    pub fn nav_focus_group(&self, picked: usize) -> Vec<usize> {
        let Some(me) = self.plugin_badges.get(picked) else {
            return Vec::new();
        };
        if me.zone.is_empty() {
            return vec![picked];
        }
        self.plugin_badges
            .iter()
            .enumerate()
            .filter(|(_, b)| b.zone == me.zone)
            .map(|(i, _)| i)
            .collect()
    }

    /// 활성 패널의 권한모드 footer 자리(`nav` 인 자리) — 하단 동선의 `perm` 이 여는 곳.
    /// 팝업이 떠 있으면 없다(뒤에 가려진 자리는 누를 대상이 아니다 — `zone_at` 과 같다).
    pub fn perm_nav_zone(&self) -> Option<&PluginZone> {
        if self.popup().is_some() {
            return None;
        }
        let active = self.active_pane()?;
        self.plugin_cells
            .zones
            .iter()
            .find(|z| z.nav && z.pane == active && !z.opens.is_empty())
    }

    /// 창(또는 단말) 제목 — 설정 `set-titles-string` 을 지금 상태로 펼친 것.
    ///
    /// 토큰은 상태줄과 **같은 것**을 쓴다(`status::expand`) — 두 자리가 다른 문법을 쓰면
    /// 사용자가 한쪽에서 배운 것을 다른 쪽에서 못 쓴다. 그래서 여기서 만들고 뷰는
    /// 흘리기만 한다(TUI 는 OSC 2, GUI 는 창 제목).
    pub fn window_title(&self, fmt: &str) -> String {
        crate::status::expand(fmt, &self.status_ctx())
    }

    /// 마지막 드라이런 회신을 **판정에 쓰는 값들**로 옮긴다(`base::restart::Probe`).
    ///
    /// 와이어 칸 이름을 아는 것은 여기다 — `core` 는 서버를 모른다. 회신이 아직 없으면
    /// 전부 기본값(`false`/`0`)이라 판정이 **막힌다**(그게 안전한 쪽이다).
    pub fn restart_probe(&self) -> base::restart::Probe {
        let f = &self.restart_check_fields;
        let flag = |key: &str| {
            f.get(key)
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false)
        };
        let count = |key: &str| f.get(key).and_then(serde_json::Value::as_i64).unwrap_or(0);
        base::restart::Probe {
            reexec: flag("reexec_supported"),
            sessions: flag("has_sessions"),
            serialize: flag("serialize_ok"),
            panes: count("panes"),
            panes_with_fd: count("panes_with_fd"),
            // 없으면 `None` — 옛 서버다. 여기서 우리 OS 로 채우면 **원격 서버의
            // 조건을 클라 OS 로 적게 된다**(§10-21ⓔ3).
            server_os: f
                .get("server_os")
                .and_then(serde_json::Value::as_str)
                .and_then(base::restart::Os::parse),
        }
    }

    /// 드라이런 회신이 이미 왔나(게이트가 회신을 기다릴지 정한다).
    pub fn has_restart_check(&self) -> bool {
        !self.restart_check_fields.is_empty()
    }

    /// 드라이런 회신의 칸 하나 — 판정에 안 쓰는 곁들이(버전·오류 글)를 판이 읽는 길.
    ///
    /// [`restart_probe`](Self::restart_probe) 와 갈라 두는 이유: 저쪽은 **판정에 드는
    /// 값**만 옮긴다. 판에 적을 글까지 그 구조체에 넣으면 core 가 화면 문구를 알게 된다.
    pub fn restart_check_field(&self, key: &str) -> Option<&serde_json::Value> {
        self.restart_check_fields.get(key)
    }

    /// 다음 드라이런을 위해 지난 회신을 버린다.
    ///
    /// 안 버리면 **지난 회신으로 판정한다** — 그 사이 패널이 닫혔으면 그 값은 거짓이고,
    /// 되돌릴 수 없는 동작을 그 거짓으로 통과시키게 된다.
    pub fn clear_restart_check(&mut self) {
        self.restart_check_fields.clear();
        self.restart_check.clear();
    }

    /// 이 패널이 Claude 패널인가(서버 `status` 의 `panes_claude`).
    pub fn is_claude_pane(&self, pane: i64) -> bool {
        self.claude_panes.contains(&pane)
    }

    /// 그 패널의 프롬프트 이력(오래된 것이 앞 · pytmux-587). 없으면 빈 조각.
    pub fn prompt_history(&self, pane: i64) -> &[String] {
        self.prompt_history.get(&pane).map(Vec::as_slice).unwrap_or(&[])
    }

    /// `:` 미리보기 최대 줄 수(서버 `ph_max_lines` · 아직 못 받았으면 정본 기본 3).
    pub fn ph_max_lines(&self) -> usize {
        self.ph_max_lines.unwrap_or(3)
    }

    /// 서버가 낸 패널 대상 명령 이름들(`plugin_surface.pane_scoped`).
    pub fn plugin_pane_scoped(&self) -> &[String] {
        &self.plugin_pane_scoped
    }

    /// 서버 표면 선택지 명령의 지금 값(pytmux-634). 모르면 `None`.
    pub fn plugin_option_value(&self, name: &str) -> Option<&str> {
        self.plugin_option_values.get(name).map(String::as_str)
    }

    /// 같은 명령의 지금 값 — status 칸의 **글자 그대로**(참거짓 칸은 `on`/`off` · pytmux-926).
    /// 설정 판의 기능 줄(`claude-auto-redraw` 셋 중 하나)이 읽는다. 모르면 `None`.
    pub fn plugin_option_text(&self, name: &str) -> Option<&str> {
        self.plugin_option_texts.get(name).map(String::as_str)
    }

    /// 설정 판에서 값을 골랐다 — 서버 회신 전에 **그 자리에서** 보이게 둔다(정본 `_cycle` 이
    /// `self._vals[key] = val` 로 줄을 바로 고치는 것과 같다 · pytmux-926). 다음 status 의 그 칸이
    /// 서버의 값으로 덮는다(서버는 명령을 차례대로 처리하므로 그 status 는 이 변경 뒤의 값이다).
    pub fn set_plugin_option_text(&mut self, name: &str, text: &str) {
        let folded = match text {
            "" | "off" => "off",
            _ => "on",
        };
        self.plugin_option_values.insert(name.to_owned(), folded.to_owned());
        self.plugin_option_texts.insert(name.to_owned(), text.to_owned());
    }

    /// 판 안 입력기 배지를 보일까 — 정본 `ime-indicator:client_input_badge` 의 `if not app.ime_show: return None`.
    pub fn ime_badge_shown(&self) -> bool {
        !self.ime_hidden
    }

    /// status 의 `ime_show` 를 흡수한다 — 정본 `ime-indicator:client_status` 와 같은 규칙(키가 없으면 지킨다).
    fn absorb_ime_show(&mut self, status: &crate::message::Status) -> bool {
        let Some(show) = status.fields.get("ime_show").and_then(serde_json::Value::as_bool) else {
            return false;
        };
        let changed = self.ime_hidden == show;
        self.ime_hidden = !show;
        changed
    }

    /// 한/영 자동 전환 값(pytmux-868 · 서버 옵션 `ime-autoswitch` · 기본 off).
    pub fn ime_autoswitch_mode(&self) -> bool {
        self.ime_autoswitch_mode
    }

    fn absorb_ime_autoswitch_mode(&mut self, status: &crate::message::Status) -> bool {
        let Some(value) = status.fields.get("ime_autoswitch_mode") else {
            return false;
        };
        let on = value.as_str() == Some("on");
        let changed = self.ime_autoswitch_mode != on;
        self.ime_autoswitch_mode = on;
        changed
    }

    pub fn ime_autoswitch(&self) -> base::ime_autoswitch::Mode {
        self.ime_autoswitch
    }

    /// status 의 `ime_autoswitch` 를 흡수한다 — 정본 `ime.client_status` 와 같은 규칙(키가 없으면 지킨다 ·
    /// 모르는 낱말은 off).
    fn absorb_ime_autoswitch(&mut self, status: &crate::message::Status) -> bool {
        let Some(mode) = status.fields.get("ime_autoswitch").and_then(serde_json::Value::as_str) else {
            return false;
        };
        let mode = base::ime_autoswitch::Mode::parse(mode);
        let changed = self.ime_autoswitch != mode;
        self.ime_autoswitch = mode;
        changed
    }

    /// 들어온 한/영 교정 회신 `(id, ok)` 를 비워 돌려준다(pytmux-869 — 뷰가 상태 기계에 먹인다).
    pub fn take_ime_fix_replies(&mut self) -> Vec<(Option<u64>, bool)> {
        std::mem::take(&mut self.ime_fix_replies)
    }

    /// status 의 `ph_panes`·`ph_max_lines`·`plugin_surface.pane_scoped` 를 흡수한다(pytmux-587).
    /// 바뀌었으면 `true`. 규칙은 정본 `claude-prompt-history:client_status` 와 같다.
    fn absorb_prompt_history(&mut self, status: &crate::message::Status) -> bool {
        let mut changed = false;
        if let Some(n) = status.fields.get("ph_max_lines").and_then(serde_json::Value::as_i64) {
            let n = Some(n.clamp(1, 3) as usize);
            changed |= n != self.ph_max_lines;
            self.ph_max_lines = n;
        }
        if let Some(scoped) = status
            .fields
            .get("plugin_surface")
            .and_then(|s| s.get("pane_scoped"))
            .and_then(serde_json::Value::as_array)
        {
            // 옛 서버가 싣는 폐기 명령 이름은 버린다(`drop_retired`).
            self.plugin_pane_scoped = scoped
                .iter()
                .filter_map(|v| v.as_str().map(str::to_owned))
                .filter(|n| !is_retired_feature_name(n))
                .collect();
        }
        // ★ 로컬 ↔ 원격 보기 전이면 표를 버린다(②) — 두 서버의 패널 id 가 겹친다. 판정은 이
        //   메시지의 `windows`(활성 탭이 remote 인가) · 없으면 직전 판정을 지킨다.
        if let Some(wins) = status.fields.get("windows").and_then(serde_json::Value::as_array) {
            let remote = wins.iter().any(|t| {
                t.get("active").and_then(serde_json::Value::as_bool) == Some(true)
                    && t.get("remote").and_then(serde_json::Value::as_bool) == Some(true)
            });
            if remote != self.ph_remote_view {
                self.ph_remote_view = remote;
                changed |= !self.prompt_history.is_empty();
                self.prompt_history.clear();
            }
        }
        let Some(entries) = status.fields.get("ph_panes").and_then(serde_json::Value::as_array)
        else {
            return changed; // 안 왔으면 지킨다
        };
        let mut next = std::collections::HashMap::new();
        for e in entries {
            let Some(id) = e.get("id").and_then(serde_json::Value::as_i64) else {
                continue;
            };
            match e.get("h").and_then(serde_json::Value::as_array) {
                Some(h) => {
                    let h: Vec<String> =
                        h.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect();
                    next.insert(id, h);
                }
                // 디바운스로 빠진 항목은 직전 것을 물린다.
                None => {
                    if let Some(prev) = self.prompt_history.get(&id) {
                        next.insert(id, prev.clone());
                    }
                }
            }
        }
        changed |= next != self.prompt_history;
        self.prompt_history = next;
        changed
    }

    /// 서버가 낸 상태줄 표식들 — 뷰가 순서대로 칩으로 그린다(Tier B ③ · P6).
    ///
    /// 자리는 우리가 정한다. 정본과 우리의 배지 줄 생김새가 서로 다르니 서버가 자리를
    /// 정하면 한쪽이 망가진다 — 서버가 주는 것은 **무엇을 어떤 뜻의 색으로**까지다.
    ///
    /// ⚠ **`claude_badge()` 는 지웠다(M4 P6 후반).** 상태줄의 Claude 표식은 이제
    /// 기능이 자료로 준다(`plugin_badges` → [`Self::plugin_badges`]) — 우리가 날
    /// 필드로 문자열을 조립하면 정본과 **두 벌**이 되고, 실제로 갈려 있었다(정본은
    /// 카운트다운·경고까지 그렸다). 규칙은 `pytmuxlib/claude/statusbadges.py` 한 벌이다.
    pub fn plugin_badges(&self) -> &[PluginBadge] {
        &self.plugin_badges
    }


    /// 이 패널의 **라이브 입력칸에 지금 들어 있는 글**(패리티 G9c).
    ///
    /// 작성창(`esc Insert`)이 이 값으로 시작하고, 투입할 때 **그 길이만큼 백스페이스로
    /// 비운 뒤** 새 글을 넣는다. 시드와 비우기가 같은 값을 써야 중복도 잔여도 없다.
    ///
    /// 세 가지 반환값의 뜻이 다르다(`prompt_box` 모듈 문서): `None` = 긁을 수 없다(호출부는
    /// 초안으로) · `Some("")` = 입력칸이 실제로 빔 · `Some(글)`.
    ///
    /// **Claude 패널일 때만 긁는다.** 셸 패널에서 긁으면 프롬프트(`~/dir ❯ `)가 입력
    /// 텍스트로 잡힌다 — 그러면 작성창이 그 글로 시작하고, 투입할 때 그 길이만큼
    /// 백스페이스가 셸로 간다.
    pub fn prompt_text(&self, pane: i64) -> Option<String> {
        if !self.is_claude_pane(pane) {
            return None;
        }
        let screen = self.screens.get(&pane)?;
        // 런 텍스트를 그대로 이어 붙인다 — 파이썬 `client_prompt_text` 와 같다(폭에 맞춰
        // 채우지 않는다. 채우면 줄 끝 공백이 생겨 `rstrip` 뒤 결과는 같지만, 정본과 다른
        // 경로를 타는 것이라 픽스처 대조의 뜻이 옅어진다).
        let lines: Vec<String> = screen
            .rows
            .iter()
            .map(|row| row.iter().map(|run| run.text.as_str()).collect())
            .collect();
        crate::prompt_box::input_text(&lines, &screen.wrap, screen.cursor.map(|(_, y)| y as usize))
    }

    /// [`prompt_text`](Self::prompt_text) 와 같은 긁기인데 Claude 가 접은 행마다 줄을 나눈 글 — 통째 대체의
    /// 횟수 셈(정본 `client_prompt_text(rows=True)` · pytmux-942).
    pub fn prompt_rows_text(&self, pane: i64) -> Option<String> {
        if !self.is_claude_pane(pane) {
            return None;
        }
        let screen = self.screens.get(&pane)?;
        let lines: Vec<String> = screen
            .rows
            .iter()
            .map(|row| row.iter().map(|run| run.text.as_str()).collect())
            .collect();
        crate::prompt_box::input_rows_text(&lines, &screen.wrap, screen.cursor.map(|(_, y)| y as usize))
    }

    /// 이 패널이 **Claude 프롬프트 입력 상태**인가 — 편집 키 번역(pytmux-851)의 게이트.
    ///
    /// 판정은 [`crate::claude_edit::prompt_ready`] 한 곳이다(정본 `editkeys.pane_prompt_ready` 와 같은
    /// 세 조건). 행은 [`prompt_text`](Self::prompt_text) 와 같은 길로 짓는다 — 작성창 인계와 같은 파서를
    /// 같은 재료로 돌려야 «박스를 찾았다» 의 뜻이 두 자리에서 같다.
    pub fn claude_edit_ready(&self, pane: i64) -> bool {
        let Some(screen) = self.screens.get(&pane) else {
            return false;
        };
        let lines: Vec<String> = screen
            .rows
            .iter()
            .map(|row| row.iter().map(|run| run.text.as_str()).collect())
            .collect();
        crate::claude_edit::prompt_ready(
            self.is_claude_pane(pane),
            &lines,
            &screen.wrap,
            screen.cursor.map(|(_, y)| y as usize),
        )
    }

    /// 그 패널의 Claude **입력 구획 행** `(위, 아래)`(양끝 포함 · pytmux-859) — 프롬프트 입력 상태
    /// ([`claude_edit_ready`](Self::claude_edit_ready))가 아니면 `None`. 정본 `promptsel.prompt_box_rows`
    /// 와 같은 판정·같은 파서다(입력박스 안 마우스가 잡을 누름을 가른다).
    pub fn claude_prompt_region(&self, pane: i64) -> Option<(usize, usize)> {
        if !self.claude_edit_ready(pane) {
            return None;
        }
        let screen = self.screens.get(&pane)?;
        let lines: Vec<String> = screen
            .rows
            .iter()
            .map(|row| row.iter().map(|run| run.text.as_str()).collect())
            .collect();
        crate::prompt_box::input_region(&lines, screen.cursor.map(|(_, y)| y as usize))
    }

    /// 패널 `pane` 의 **보이는 행**을 글자만으로(위→아래) — 화면 낭독기가 읽는 본문
    /// (pytmux-795). 런 텍스트를 이어 붙이는 것은 [`prompt_text`](Self::prompt_text) 와 같은
    /// 길이다(정본 `client_prompt_text` — 와이드 글자는 서버가 이미 접어 보낸다). 받은
    /// 화면이 없으면 `None`.
    pub fn pane_lines(&self, pane: i64) -> Option<Vec<String>> {
        let screen = self.screens.get(&pane)?;
        Some(
            screen
                .rows
                .iter()
                .map(|row| row.iter().map(|run| run.text.as_str()).collect())
                .collect(),
        )
    }

    /// 서버가 알려 준 버전 한 줄(`version` 명령의 회신). 묻기 전에는 `None`.
    /// RTT 이력(읽기) — 정보 팝업 서버 탭이 그래프를 그린다.
    pub fn rtt(&self) -> &crate::rtt::RttHist {
        &self.rtt
    }

    /// RTT 이력(쓰기) — pong 이 올 때 뷰가 표본을 넣는다.
    pub fn rtt_mut(&mut self) -> &mut crate::rtt::RttHist {
        &mut self.rtt
    }

    pub fn version(&self) -> Option<&str> {
        self.version.as_deref()
    }

    /// 같은 회신의 날 값 — 버전 판이 서버 줄과 클라 줄을 나눠 적을 때 쓴다.
    /// 지금 붙은 서버가 `name`(action 이름 또는 능력 낱말)을 아는가(pytmux-865).
    ///
    /// 서버가 광고를 안 했으면(옛 서버) 무엇이든 `false` 다 — 새 action 을 보내는 조작은 이것으로
    /// 먼저 묻고 `false` 면 **종전 거동**으로 떨어진다. 정본 = `clientconn.server_knows`.
    ///
    /// 원격 탭을 보는 중이면 그 보기의 실효 능력으로 답한다(pytmux-875) — 서버가 status 의
    /// `view_lacks` 로 알려 준 이름(상류가 몰라 중계하지 않을 action)은 `false` 다.
    pub fn server_knows(&self, name: &str) -> bool {
        self.server_caps.as_ref().is_some_and(|caps| caps.knows(name))
            && !self.view_lacks.contains(name)
    }

    /// 지금 보기에서 서버가 중계하지 않을 action(진단·시험 · pytmux-875).
    pub fn view_lacks(&self) -> &std::collections::BTreeSet<String> {
        &self.view_lacks
    }

    /// 들은 서버 광고(진단·시험). `None` = 못 들음.
    pub fn server_caps(&self) -> Option<&crate::server_caps::ServerCaps> {
        self.server_caps.as_ref()
    }

    /// 서버 프레임 하나를 «첫 프레임» 판정에 먹인다 — 연결의 첫 프레임이 `server_caps` 면 담는다.
    /// 그 뒤로 오는 `server_caps`(옛 중간 서버가 흘린 상류의 것일 수 있다)는 버린다.
    /// 담았으면 `true`. [`apply`](Self::apply) 가 스스로 부르므로 apply 를 지나는 메시지는 따로
    /// 부를 필요가 없다 — apply 앞에서 가로채는 뷰만 부른다(두 번 불러도 결과가 같다).
    pub fn observe_frame(&mut self, msg: &ServerMessage) -> bool {
        if std::mem::replace(&mut self.caps_window_closed, true) {
            return false;
        }
        match msg {
            ServerMessage::ServerCaps(caps) => {
                self.server_caps = Some(caps.clone());
                true
            }
            _ => false,
        }
    }

    /// 새 연결 — 들은 서버 광고를 버리고 다음 첫 프레임을 다시 기다린다(재시작한 서버는 다른
    /// 판일 수 있다). 정본은 hello 를 지을 때 같은 일을 한다(`clientconn._hello_msg`).
    pub fn forget_server_caps(&mut self) {
        self.server_caps = None;
        self.caps_window_closed = false;
        self.view_lacks.clear();
    }

    pub fn version_reply(&self) -> Option<&VersionReply> {
        self.version_reply.as_ref()
    }

    /// 지나간 알림들. **새것이 앞**이다.
    pub fn notices(&self) -> impl ExactSizeIterator<Item = &Notice> {
        self.notices.iter()
    }

    fn push_notice(&mut self, notice: Notice) {
        self.notices.push_front(notice);
        self.notices.truncate(NOTICE_LIMIT);
    }

    /// **클라 쪽**에서 난 오류를 서버 오류와 같은 자리에 건다(설정 저장 실패 등).
    ///
    /// 자리를 나누지 않는 이유: 사용자에게는 "방금 한 것이 안 됐다" 한 가지이고, 자리가
    /// 둘이면 한쪽은 아무도 안 본다. 파이썬 클라도 `display_message(severity=error)` 로
    /// 같은 줄에 건다.
    /// **클라 쪽**에서 알리는 보통 소식(설정 다시 읽음·`display-message`).
    ///
    /// 오류와 나눠 두는 이유: 오류는 상태줄 한 줄을 차지하고 이건 이력에만 쌓인다
    /// (모든 알림이 상태줄을 차지하면 정작 오류가 묻힌다 — G6c 의 규칙).
    pub fn note_notice(&mut self, msg: impl Into<String>) {
        self.push_notice(Notice::new(Severity::Info, msg.into()));
    }

    pub fn note_error(&mut self, msg: impl Into<String>) {
        let msg = msg.into();
        self.push_notice(Notice::new(Severity::Error, msg.clone()));
        self.last_error = Some(msg);
    }

    /// 오류 등급으로 **이력에만** 남긴다 — 상태줄 한 줄(`last_error`)은 차지하지 않는다.
    ///
    /// 끊김이 그 경우다: 사유는 뷰가 이미 맨 아래 한 줄로 보이고 있으므로 같은 말을 두
    /// 번 걸 필요가 없고, `last_error` 까지 세우면 **다시 붙은 뒤에도** 그 줄이 "서버
    /// 오류"로 남는다(끊김 표시는 지워지지만 오류는 안 지워진다).
    ///
    /// 이력에는 남겨야 한다 — 그 한 줄은 다음 메시지가 오면 사라지고, 사용자가 그 줄을
    /// 눌러서 여는 곳이 바로 이력이다(`status::message_line` 문서).
    pub fn note_error_history(&mut self, msg: impl Into<String>) {
        self.push_notice(Notice::new(Severity::Error, msg.into()));
    }

    /// 배치에 있는 패널들. 서버가 준 순서 그대로다.
    pub fn panes(&self) -> &[PaneLayout] {
        self.layout.as_ref().map_or(&[], |l| &l.panes)
    }

    /// 분할 경계들(마우스 손잡이). 분할이 없으면 비어 있다.
    pub fn dividers(&self) -> &[crate::message::Divider] {
        self.layout.as_ref().map_or(&[], |l| &l.dividers)
    }

    /// 패널 글의 그 자리에 **뜻이 있는 범위**가 있나(§10-21ⓥ2·ⓧ2).
    ///
    /// # 왜 proto 인가
    ///
    /// 범위를 찾는 규칙은 core 가 안다([`base::spans`]) — 두 클라가 같은 자리를 짚어야
    /// 해서다. 여기서 하는 일은 그 규칙에 **줄을 떠먹이고 자리를 셀로 되돌리는 것**이다:
    /// 어느 패널의 몇 번째 줄인지, 한 글자가 몇 칸인지는 캔버스를 아는 이 층만 안다.
    ///
    /// ⚠ **그 패널의 줄만** 본다. 캔버스 한 행에는 옆 패널의 글도 있어, 행 전체를 넘기면
    /// 두 패널의 글자가 이어 붙어 없던 경로가 생긴다.
    ///
    /// 돌려주는 칸 범위는 `[x0, x1)` 로 **캔버스 좌표**다(강조를 그리는 자리).
    pub fn span_at(&self, x: u16, y: u16) -> Option<SpanHit> {
        let pane = self.pane_at(x, y)?;
        let (px, py, w, h) = self.pane_rect(pane)?;
        // 테두리는 글이 아니다 — 내용 사각형 밖이면 범위도 없다.
        if x < px || x >= px + w || y < py || y >= py + h {
            return None;
        }
        let canvas = self.composite()?;
        // 명령 줄이 맨 먼저다(pytmux-1114) — 그 안의 경로·주소는 명령의 일부다.
        if self.is_claude_pane(pane)
            && let Some(hit) = self.command_span(pane, (px, py, w, h), (x, y))
        {
            return Some(hit);
        }
        // ★ OSC 8 링크가 먼저다(pytmux-783) — 앱이 「여기는 이 주소」라고 **선언한** 것이
        //   글에서 추측한 것보다 낫다. 범위는 같은 주소가 이어진 칸들이다(그 패널 안 · 그 행).
        //   ⛔ 허용 목록 밖이면 **존을 안 만들고 글 추측으로도 안 내려간다** — 보이는 글이
        //   `https://…` 인데 링크가 `file:` 인 칸에서 보이는 글을 열면, 앱이 선언한 것과
        //   다른 것을 여는 셈이다. 그 칸은 그냥 글이다.
        if let Some(link) = canvas.cell(x as usize, y as usize).and_then(|c| c.link.clone()) {
            if !base::spans::is_openable(&link) {
                return None;
            }
            let same = |cx: u16| {
                canvas.cell(cx as usize, y as usize).and_then(|c| c.link.as_ref()) == Some(&link)
            };
            let mut x0 = x;
            while x0 > px && same(x0 - 1) {
                x0 -= 1;
            }
            let mut x1 = x + 1;
            while x1 < px + w && same(x1) {
                x1 += 1;
            }
            return Some(SpanHit { pane, kind: base::spans::SpanKind::Url, text: link.to_string(), y, x0, x1, more: Vec::new() });
        }
        // 칸 → 글자. 넓은 글자의 뒤 칸(`continuation`)은 앞 글자에 붙는다.
        let mut text = String::new();
        let mut cell_of_char: Vec<u16> = Vec::new();
        let mut hit_index: Option<usize> = None;
        for cx in px..px + w {
            let Some(cell) = canvas.cell(cx as usize, y as usize) else { continue };
            if cell.continuation {
                // 이 칸을 짚었어도 앞 글자가 답이다(한 글자가 두 칸이다).
                if cx == x && hit_index.is_none() {
                    hit_index = cell_of_char.len().checked_sub(1);
                }
                continue;
            }
            if cx == x {
                hit_index = Some(cell_of_char.len());
            }
            cell_of_char.push(cx);
            text.push(cell.ch);
        }
        let span = base::spans::at(&text, hit_index?)?;
        let x0 = *cell_of_char.get(span.start)?;
        // 끝 칸은 **다음 글자의 칸**이다(마지막 글자면 패널 오른쪽 끝).
        let x1 = cell_of_char.get(span.end).copied().unwrap_or(px + w);
        Some(SpanHit { pane, kind: span.kind, text: span.text, y, x0, x1, more: Vec::new() })
    }

    /// Claude 패널의 `! 명령` 위면 그 범위(pytmux-1114 · 정본 `_command_span`).
    ///
    /// ⛔ 합성된 캔버스가 아니라 **서버가 준 줄**을 읽는다 — 한/영 배지처럼 그 위에 얹은 셀
    /// (`plugin_cells`)의 글자가 복사한 명령에 섞여 들어간다.
    fn command_span(
        &self,
        pane: i64,
        (px, py, w, h): (u16, u16, u16, u16),
        (x, y): (u16, u16),
    ) -> Option<SpanHit> {
        let mut canvas = Canvas::new(w as usize, h as usize);
        canvas.blit_pane(&self.screens.get(&pane)?.rows, 0, 0, w as usize, h as usize);
        // 줄마다 (글자, 그 글자의 칸). 넓은 글자의 뒤 칸은 앞 글자에 붙는다.
        let grid: Vec<Vec<(u16, char)>> = (0..h)
            .map(|cy| {
                (0..w)
                    .filter_map(|cx| canvas.cell(cx as usize, cy as usize).map(|c| (px + cx, c)))
                    .filter(|(_, c)| !c.continuation)
                    .map(|(cx, c)| (cx, c.ch))
                    .collect()
            })
            .collect();
        let rows: Vec<String> = grid.iter().map(|r| r.iter().map(|(_, c)| c).collect()).collect();
        let found = crate::unwrap::shell_command_at(&rows, (y - py) as usize, w as usize)?;
        let mut marks = Vec::new();
        for r in found.top..=found.last {
            let row = &grid[r];
            let first = if r == found.top { found.at } else { row.iter().position(|(_, c)| !c.is_whitespace())? };
            let end = row.iter().rposition(|(_, c)| !c.is_whitespace())? + 1;
            let x1 = row.get(end).map_or(px + w, |(cx, _)| *cx);
            marks.push((py + r as u16, row.get(first)?.0, x1));
        }
        if !marks.iter().any(|&(my, x0, x1)| my == y && (x0..x1).contains(&x)) {
            return None;
        }
        let (y, x0, x1) = marks.remove(0);
        Some(SpanHit { pane, kind: base::spans::SpanKind::Command, text: found.text, y, x0, x1, more: marks })
    }

    /// 캔버스 좌표 (x, y) 에 있는 패널의 id.
    ///
    /// 테두리(`boxrect`)까지 그 패널로 친다 — 파이썬 클라의 `_pane_at` 과 같은 판정이다.
    /// 경계선은 두 패널이 한 셀을 나눠 쓰므로, 호출부가 **경계선을 먼저** 걸러야 한다
    /// (안 그러면 경계를 잡으려던 클릭이 이웃 패널 포커스로 샌다).
    ///
    /// **팝업이 떠 있으면 팝업이 먼저다**(68295 빚): 내용 안이면 팝업 패널, 밖이면
    /// `None` — 가려진 패널을 클릭이 조작하면 안 보이는 곳에서 상태가 바뀐다. 파이썬
    /// 클라는 아직 팝업 마우스가 없지만(같은 `_pane_at`), 그건 버그 동형의 비목표다
    /// (키보드는 저쪽도 팝업으로 라우팅한다 — 마우스만 새는 것이 이상한 쪽이다).
    pub fn pane_at(&self, x: u16, y: u16) -> Option<i64> {
        if let Some(popup) = self.popup() {
            let inside = x >= popup.cx
                && x < popup.cx + popup.cw
                && y >= popup.cy
                && y < popup.cy + popup.ch;
            return inside.then_some(popup.id);
        }
        self.panes()
            .iter()
            .find(|p| {
                let [bx, by, bw, bh] = p.boxrect.unwrap_or([p.x, p.y, p.w, p.h]);
                x >= bx && x < bx + bw && y >= by && y < by + bh
            })
            .map(|p| p.id)
    }

    /// 탭 드래그를 캔버스에 놓은 자리(파이썬 `_tabdrop_at` 동형 — G9v).
    ///
    /// 커서 아래 패널과, 그 패널의 어느 쪽인가(가운데 기준 가로 치우침 ≥ 세로면
    /// 좌우 분할). 팝업이 떠 있거나 1칸짜리 패널이면 `None` — 합칠 자리가 아니다.
    pub fn tab_drop_at(&self, x: u16, y: u16) -> Option<(i64, bool)> {
        if self.popup().is_some() {
            return None;
        }
        self.panes().iter().find_map(|p| {
            let [bx, by, bw, bh] = p.boxrect.unwrap_or([p.x, p.y, p.w, p.h]);
            let inside = x >= bx && x < bx + bw && y >= by && y < by + bh;
            if !inside || bw <= 1 || bh <= 1 {
                return None;
            }
            let dx = (f64::from(x - bx) / f64::from(bw) - 0.5).abs();
            let dy = (f64::from(y - by) / f64::from(bh) - 0.5).abs();
            Some((p.id, dx >= dy))
        })
    }

    /// 탭을 놓은 콘텐츠 좌표의 패널 id 와 분할 방향(정본 `_tabdrop_at`).
    /// 가운데에서 좌우로 더 치우쳤거나 양쪽이 같으면 `lr`, 위아래로 더 치우쳤으면 `tb`.
    pub fn tab_drop_target(&self, cx: u16, cy: u16) -> Option<(i64, &'static str)> {
        self.panes().iter().find_map(|pane| {
            let x = cx.checked_sub(pane.x)?;
            let y = cy.checked_sub(pane.y)?;
            if pane.w <= 1 || pane.h <= 1 || x >= pane.w || y >= pane.h {
                return None;
            }
            let dx = (f64::from(x) / f64::from(pane.w) - 0.5).abs();
            let dy = (f64::from(y) / f64::from(pane.h) - 0.5).abs();
            Some((pane.id, if dx >= dy { "lr" } else { "tb" }))
        })
    }

    /// 휠이 굴릴 패널 — **팝업이 먼저다**(모달: 팝업이 떠 있으면 커서가 어디 있든
    /// 팝업을 굴린다. 뒤 패널이 굴러가면 사용자는 그것을 볼 수도 없다).
    /// 팝업이 없으면 커서 아래 패널, 그것도 없으면 `None`(뷰가 활성 패널로 접는다).
    pub fn wheel_pane(&self, at: Option<(u16, u16)>) -> Option<i64> {
        if let Some(popup) = self.popup() {
            return Some(popup.id);
        }
        at.and_then(|(x, y)| self.pane_at(x, y))
    }

    /// 캔버스 좌표 (x, y) 를 잡은 분할 경계.
    ///
    /// 팝업이 떠 있으면 늘 `None` — 가려진 경계를 끌면 안 보이는 배치가 바뀐다.
    pub fn divider_at(&self, x: u16, y: u16) -> Option<&crate::message::Divider> {
        if self.popup().is_some() {
            return None;
        }
        self.dividers().iter().find(|d| d.contains(x, y))
    }

    /// 이 좌표의 마우스를 **받고 싶어 하는** 대상(안에서 도는 앱이 추적을 켰다).
    ///
    /// [`pane_at`](Self::pane_at) 과 두 가지가 다르다:
    ///
    /// - **테두리·제목줄은 안 친다.** 그 칸은 pytmux 의 것이다(경계선 드래그·패널 헤더).
    ///   앱에 넘기면 분할 조절을 못 하게 된다 — tmux 도 같은 경계다.
    /// - 추적을 안 켠 패널이면 `None` 이다. 안 켠 앱에 리포트를 보내면 그 바이트가
    ///   **프롬프트에 글자로 찍힌다**.
    ///
    /// 모드 판정(평소 모드에서만 넘긴다)은 여기서 안 한다 — 그건 뷰의 상태다.
    ///
    /// 팝업이 떠 있으면 **팝업이 먼저다**(다른 마우스 판정들과 같은 모달 규칙):
    /// 팝업 안 앱이 추적을 켰고 좌표가 내용 사각형 안이면 팝업으로 넘기고, 그 외에는
    /// `None` — 가려진 앱에 패스스루가 새면 안 된다. 팝업의 테두리·제목줄도 안 친다
    /// (내용 사각형 `cx..cw`/`cy..ch` 만 — 일반 패널의 경계와 같은 이유).
    pub fn mouse_pane_at(&self, x: u16, y: u16) -> Option<MouseTarget> {
        if let Some(popup) = self.popup() {
            let inside = x >= popup.cx
                && x < popup.cx + popup.cw
                && y >= popup.cy
                && y < popup.cy + popup.ch;
            return (inside && popup.mouse_mode().wants_mouse()).then(|| MouseTarget {
                id: popup.id,
                rect: (popup.cx, popup.cy, popup.cw, popup.ch),
                mode: popup.mouse_mode(),
            });
        }
        self.panes()
            .iter()
            .find(|p| {
                p.mouse_mode().wants_mouse()
                    && x >= p.x
                    && y >= p.y
                    && x < p.x + p.w
                    && y < p.y + p.h
            })
            .map(|p| MouseTarget {
                id: p.id,
                rect: (p.x, p.y, p.w, p.h),
                mode: p.mouse_mode(),
            })
    }

    /// 아직 화면을 못 받은 패널이 있는가. 첫 프레임이 다 왔는지 판단할 때 쓴다.
    pub fn is_complete(&self) -> bool {
        !self.panes().is_empty() && self.panes().iter().all(|p| self.screens.contains_key(&p.id))
    }

    /// 패널 하나를 합성한 텍스트 줄들. 폭은 배치가 알려 준 값을 쓴다.
    ///
    /// 화면이 아직 안 왔거나 배치에 없는 패널이면 `None`.
    pub fn compose_pane(&self, pane_id: i64) -> Option<Vec<String>> {
        let screen = self.screens.get(&pane_id)?;
        let pane = self.panes().iter().find(|p| p.id == pane_id)?;
        Some(compose_rows(&screen.rows, pane.w as usize))
    }

    /// 창 전체를 하나의 셀 격자로 합성한다.
    ///
    /// 패널을 각자의 좌표에 옮겨 놓으므로 **분할 배치가 그대로 나온다**. 배치를 아직
    /// 못 받았으면 `None`.
    pub fn composite(&self) -> Option<Canvas> {
        let layout = self.layout.as_ref()?;
        let mut canvas = Canvas::new(layout.cols as usize, layout.rows as usize);
        for pane in &layout.panes {
            if let Some(screen) = self.screens.get(&pane.id) {
                canvas.blit_pane(
                    &screen.rows,
                    pane.x as usize,
                    pane.y as usize,
                    pane.w as usize,
                    pane.h as usize,
                );
            }
        }
        // 비활성 패널을 한 톤 옅게 — **테두리를 그리기 전**이다(테두리는 활성/비활성이
        // 이미 색으로 갈려 있고, 딤까지 먹으면 두 번 어두워진다).
        if let Some(ratio) = self.inactive_dim {
            for pane in layout.panes.iter().filter(|p| p.id != layout.active) {
                for y in pane.y as usize..(pane.y + pane.h) as usize {
                    for x in pane.x as usize..(pane.x + pane.w) as usize {
                        if let Some(cell) = canvas.cell_mut(x, y) {
                            cell.style = crate::style::darken(&cell.style, ratio);
                        }
                    }
                }
            }
        }
        draw_frames(&mut canvas, layout);
        // ★ 입력기 배지는 **여기서 안 그린다**(2026-08-02i · P7). 손으로 옮긴 판이
        // 활성 패널 **첫 행**에 고정이라 정본(커서가 있는 줄)과 갈려 있었다 — 그 자리
        // 주석은 "정본과 같은 자리"라고 적고 있었지만 커서가 첫 줄일 때만 같았다.
        // 이제 그림은 기능이 `plugin_cells` 로 준다(우리는 한/영이라는 **사실**만
        // `client_fact` 로 올린다). 셀 런은 위 plugin_cells 경로가 얹는다.
        // ★ 기능 셀 기여(설계 Tier B · P3) — **테두리를 그린 뒤** 덮는다(먼저
        //   그리면 프레임이 글자 위에 얹힌다). 시계가 이 길로 온다: 우리는 어느 폰트를
        //   고르고 어디에 중앙 정렬하는지 **모른다**. 그건 기능 한 벌의 일이고
        //   우리가 아는 것은 "여기 이 글자를 이 스타일로"뿐이다.
        if !self.plugin_cells.dim.is_empty() || !self.plugin_cells.runs.is_empty() {
            // 딤이 먼저다 — 뒤를 흐리게 한 **다음** 글자를 얹어야 글자가 안 흐려진다.
            for pane in &layout.panes {
                if !self.plugin_cells.dim.contains(&(pane.id as u64)) {
                    continue;
                }
                let (cols, rows) = canvas.size();
                for y in (pane.y as usize)..((pane.y + pane.h) as usize).min(rows) {
                    for x in (pane.x as usize)..((pane.x + pane.w) as usize).min(cols) {
                        if let Some(cell) = canvas.cell_mut(x, y) {
                            cell.style = crate::clock::darken(&cell.style);
                        }
                    }
                }
            }
            for run in &self.plugin_cells.runs {
                let mut style = crate::style::CellStyle::from_map(&run.style);
                // 색의 권위는 **이 클라의 테마**다(설계 §10 위험표) — 서버가 hex 를
                // 실으면 서버가 UI 를 알게 된다. 런은 이름만 싣고 여기서 푼다.
                if let Some(name) = run.theme.f.as_deref() {
                    style.fg = theme::color(name);
                }
                if let Some(name) = run.theme.b.as_deref() {
                    style.bg = theme::color(name);
                }
                // ★ **와이드 문자는 두 칸이다.** 글자마다 한 칸씩 밀면 한글이 든 런
                //   (`[한]` 입력기 배지)에서 자리가 어긋난다 — `put` 이 뒷칸을 자리표로
                //   채우므로 우리가 그 폭만큼 건너뛰어야 겹치지 않는다. 정본도 같은
                //   자리에서 같은 실수를 하고 있었다(2026-08-02i 실측).
                //
                //   ⚠ **그 주석이 오래 거짓이었다**(pytmux-17): `put` 은 뒷칸을 안 채웠고,
                //   우리가 건너뛴 그 칸은 **배지 스타일이 아닌 채로** 남아 `row_runs` 가
                //   별도 런으로 뱉었다 → 화면에는 `[한 ]` 로 갈려 보였다. 이제 `put` 이
                //   `put_text` 와 같은 규칙으로 연속 셀을 채운다.
                let mut x = run.x as usize;
                // 서버가 지은 글이 아니라 **우리 로케일로 지은 글**을 찍는다(로케일 ⓑ).
                // 재료가 안 오면 `say()` 가 서버 글 그대로 돌려준다.
                let text = run.say();
                for ch in text.chars() {
                    // ★ **폭 0 글자는 칸을 안 먹는다**(pytmux-389). 변이 선택자
                    //   (`U+FE0E`·`U+FE0F`)·ZWJ·결합 표시는 앞 글자에 얹히는 것이라
                    //   자기 칸이 없다 — 한 칸을 주면 그 글자가 든 **줄 전체가 한 칸씩
                    //   오른쪽으로 밀리고**(실측: `|⚠ |` 의 `|` 가 4번째 칸), 게다가
                    //   `put` 이 다음 칸을 그 선택자로 덮어써 뒤 글자가 사라진다.
                    //
                    //   ⚠ **여기서 버린다**(칸이 없으니 놓을 자리도 없다). 그 대가로
                    //   `⚠`+`U+FE0F` 는 셰이퍼에 홀로 들어가 **흑백**으로 그려진다 —
                    //   색까지 살리려면 `Cell` 이 글자 하나가 아니라 **문자소 군집**을
                    //   들어야 하고, 그것은 canvas·render·마우스 산수를 함께 옮기는
                    //   별건이다(pytmux-389 의 «색이 아닌» 나머지 절반).
                    if crate::compose::char_advance(ch) == 0 {
                        continue;
                    }
                    canvas.put(x, run.y as usize, ch, style.clone());
                    x += crate::compose::display_width(&ch.to_string()).max(1);
                }
            }
        }
        // 팝업은 **모든 패널 위**다(트리 밖이라 blit 루프에 안 들어온다). 상자를 그리고
        // 그 안에 팝업 패널의 화면을 얹는다 — 뒤 화면은 **안 지운다**(테두리가 경계를
        // 알려 주고, 지우면 팝업이 화면 전체를 먹은 것처럼 보인다).
        if let Some(popup) = layout.popup.as_ref() {
            let style = crate::style::CellStyle {
                fg: Some(crate::style::Color::Named(crate::style::NamedColor::BrightCyan)),
                bold: true,
                ..Default::default()
            };
            // ★ **덮어 그린다**(pytmux-664) — 합성하면 뒤 분할선과 만나는 칸이 `┼` 가 된다.
            canvas.draw_box_over(
                popup.x as usize,
                popup.y as usize,
                popup.w as usize,
                popup.h as usize,
                style,
            );
            // 제목은 상단 테두리 **가운데**다(pytmux-938) — 정본 `clientio._composite` ③ 의 산수
            // 그대로: 제목을 `strip` · 폭 4 이상 · `" 제목 "` 을 `pw-2` 글자로 자르고 ·
            // `start = px + max(1, (pw - len) // 2)` · 모서리 사이(`px < gx < x2`)에만 쓴다.
            // 종전에는 `x+1` 부터 왼쪽 정렬이었다(맥 실측 · 664 코멘트 251169).
            let title = popup.title.trim();
            if !title.is_empty() && popup.w >= 4 {
                let (px, pw) = (popup.x as isize, popup.w as isize);
                let x2 = px + pw - 1;
                let label: Vec<char> =
                    format!(" {title} ").chars().take(popup.w as usize - 2).collect();
                let start = px + ((pw - label.len() as isize) / 2).max(1);
                for (i, ch) in label.into_iter().enumerate() {
                    let gx = start + i as isize;
                    if px < gx && gx < x2 {
                        canvas.put_cell(gx, popup.y as isize, ch, style);
                    }
                }
            }
            if let Some(screen) = self.screens.get(&popup.id) {
                canvas.blit_pane(
                    &screen.rows,
                    popup.cx as usize,
                    popup.cy as usize,
                    popup.cw as usize,
                    popup.ch as usize,
                );
            }
        }
        // 패널 번호(`prefix q`)는 **가장 위**다 — 시계·달력 위에서도 번호가 보여야
        // 그 패널로 갈 수 있다.
        // ⛔ 뷰가 직접 그린다고 알렸으면 여기서는 **안 찍는다** — 둘 다 그리면 같은
        //    번호가 두 벌 뜬다(위 `native_pane_numbers` 머리말).
        if self.pane_numbers && !self.native_pane_numbers {
            for (n, pane) in layout.panes.iter().enumerate() {
                let text = n.to_string();
                // 활성은 초록, 나머지는 노랑 바탕에 검은 글자(파이썬과 같다).
                let style = crate::style::CellStyle {
                    fg: Some(crate::style::Color::Named(crate::style::NamedColor::Black)),
                    bg: Some(crate::style::Color::Named(if pane.id == layout.active {
                        crate::style::NamedColor::Green
                    } else {
                        crate::style::NamedColor::Yellow
                    })),
                    bold: true,
                    ..Default::default()
                };
                let x0 = pane.x as isize
                    + (pane.w as isize - text.chars().count() as isize).max(0) / 2;
                let y0 = pane.y as isize + (pane.h / 2) as isize;
                for (i, c) in text.chars().enumerate() {
                    canvas.put_cell(x0 + i as isize, y0, c, style);
                }
            }
        }
        Some(canvas)
    }

    /// 패널의 블록 목록. 셸 통합이 없으면 빈 슬라이스다.
    pub fn blocks(&self, pane_id: i64) -> &[Block] {
        self.blocks.get(&pane_id).map_or(&[], Vec::as_slice)
    }

    /// 활성 패널의 블록. 화면에 붙일 목록으로 이걸 쓴다.
    pub fn active_blocks(&self) -> &[Block] {
        match self.layout.as_ref().map(|l| l.active) {
            Some(id) => self.blocks(id),
            None => &[],
        }
    }

    /// 블록을 하나라도 받았는가(= 셸 통합이 켜져 있는가).
    pub fn has_blocks(&self) -> bool {
        self.blocks.values().any(|v| !v.is_empty())
    }

    /// 지금 보고 있는 탭이 원격인가.
    pub fn active_tab_is_remote(&self) -> bool {
        self.tabs().active().is_some_and(|t| t.remote)
    }

    /// 지금 보고 있는 패널의 id. 배치를 아직 못 받았으면 `None`.
    ///
    /// 상류가 보내 준 트랜스크립트를 패널별로 들고 있다가 이 값으로 고른다 — 한 세션에
    /// Claude 패널이 여럿이면 아무거나 골라선 안 된다.
    pub fn active_pane(&self) -> Option<i64> {
        self.layout.as_ref().map(|l| l.active)
    }

    /// 지금 보고 있는 패널의 작업 디렉터리. 서버가 블록으로 알려 준 cwd 가 유일한
    /// 출처이므로 **셸 통합이 없으면 모른다**(그때 Claude 뷰도 안 뜬다).
    ///
    /// # 원격 탭에서는 알려 주지 않는다
    ///
    /// 원격 패널의 블록도 cwd 를 싣고 내려온다(상류가 relay 한다 — `serverremote.py`).
    /// 하지만 그 경로는 **상류 머신의 경로**이고, 이 클라가 그걸로 여는 트랜스크립트
    /// 폴더는 **이 머신의** `~/.claude/projects` 아래다. 두 머신의 디렉터리 구조가 닮아
    /// 있으면(같은 사람의 작업 트리라면 대개 그렇다) 폴더가 **실제로 존재하고**, 그러면
    /// 원격 패널 자리에 **로컬 세션의 대화가 뜬다** — 비어 보이는 것보다 나쁘다. 조용히
    /// 틀린 화면이라 사용자는 그게 남의 세션인 줄 모른다(2026-07-27g 실측 결함).
    ///
    /// 그래서 모르면 모른다고 한다. 원격 패널의 진짜 대화는 상류가 원문 꼬리를 실어
    /// 보내는 경로로 온다([`ServerMessage::Claude`](crate::ServerMessage) — 설계문서
    /// §7 P5 ⓑ'). 이 함수는 그 경로와 무관하게 "이 머신에서 직접 읽어도 되는가"만 답한다.
    ///
    /// **두 뷰가 각자 답하면 안 된다.** 한쪽만 원격 판정을 빠뜨리면 그 클라에서만 남의
    /// 대화가 뜨는데, 그건 그럴듯해서 아무도 의심하지 않는다.
    /// **그 패널의** 작업 디렉터리 — 패널 글 안의 상대경로를 푸는 기준.
    ///
    /// # [`Self::active_cwd`] 와 왜 다른 함수인가
    ///
    /// 둘은 묻는 것이 다르다. `active_cwd` 는 *"이 머신에서 그 폴더를 열어도 되는가"* 를
    /// 답하고, 그래서 원격 탭에서 `None` 을 낸다 — 상류 경로로 이 머신의
    /// `~/.claude/projects` 를 뒤지면 **남의 세션 대화가 그럴듯하게 뜬다**(2026-07-27g
    /// 실측). 이 함수는 *"화면에 보이는 이 상대경로의 전체 경로가 무엇인가"* 를 답한다.
    /// 원격 패널의 답은 **상류 머신의 경로**이고 그게 맞다 — 사용자가 그 값을 붙여 넣을
    /// 곳은 그 셸이다.
    ///
    /// ⛔ **둘을 한 함수로 합치지 말 것.** 합치는 순간 위 실측 결함이 되살아나거나
    /// (원격 가드를 잃는 쪽) 원격 패널에서 경로가 안 풀린다(가드를 물려받는 쪽).
    ///
    /// ⚠ 그리고 **활성 패널로 대신하지 말 것**. 옆 패널 글을 활성 패널의 cwd 로 풀면
    /// 밑줄은 멀쩡히 그어지고 복사한 값만 틀린다 — 조용한 오답이다.
    pub fn pane_cwd(&self, pane_id: i64) -> Option<&str> {
        self.cwds.get(&pane_id).map(String::as_str)
    }

    /// 패널 앱이 `OSC 52` 로 넣어 달라 한 글을 **걷는다**(없으면 `None`).
    ///
    /// 뷰가 프레임마다 부르고, 값이 나오면 그때 OS 클립보드에 넣는다. 걷어 가므로 같은
    /// 복사가 두 번 나가지 않는다 — 같은 글을 두 번 복사하는 것은 정상이지만, 한 번
    /// 복사한 것이 프레임마다 다시 나가면 그것은 무한 복사다(pytmux-420 ①).
    pub fn take_clipboard(&mut self) -> Option<String> {
        self.pending_clipboard.take()
    }

    /// 사용자가 직접 누른 복사의 글(pytmux-706) — 걷어 간다(한 번만 나간다).
    pub fn take_user_clipboard(&mut self) -> Option<String> {
        self.pending_user_clipboard.take()
    }

    pub fn take_enter_block_mode(&mut self) -> Option<(i64, usize, u64)> {
        self.pending_enter_block_mode.take()
    }

    /// 받은 `remote-attach` 실패 알림의 대상(링크 이름 · 다중홉은 `B>C`)을 걷는다.
    pub fn take_attach_failures(&mut self) -> Vec<String> {
        std::mem::take(&mut self.pending_attach_failures)
    }

    pub fn active_cwd(&self) -> Option<&str> {
        if self.active_tab_is_remote() {
            return None;
        }
        self.active_blocks()
            .iter()
            .rev()
            .find_map(|b| b.cwd.as_deref())
    }

    /// 패널 안에서의 커서 위치(열, 행). 커서를 그리지 않는 패널이면 `None`.
    pub fn pane_cursor(&self, pane_id: i64) -> Option<(u16, u16)> {
        self.screens.get(&pane_id)?.cursor
    }

    /// 패널이 대체 화면인가. 화면을 아직 못 받았거나 서버가 안 알려 주면 `None`.
    pub fn pane_alt(&self, pane: i64) -> Option<bool> {
        self.screens.get(&pane)?.alt
    }

    /// 이 패널 뷰포트 **첫 줄의 절대 행 번호**. 화면을 아직 못 받았으면 `None`.
    ///
    /// 서버가 `screen` 마다 실어 보내는 값이고, 서버의 스크롤백 추출
    /// (`model.Pane.extract_range`)이 쓰는 좌표계의 원점이다.
    pub fn pane_top(&self, pane_id: i64) -> Option<usize> {
        Some(self.screens.get(&pane_id)?.top)
    }

    /// 이 패널의 접힌 화면과 접힌 블록의 시작 행.
    pub fn pane_fold_view(&self, pane: i64) -> Option<&crate::message::FoldView> {
        self.screens.get(&pane)?.view.as_ref()
    }

    /// 패널 안의 표시 행이 맡는 원본 절대 행 범위(양끝 포함).
    pub fn raw_rows_at(&self, pane: i64, y: usize) -> Option<(usize, usize)> {
        let screen = self.screens.get(&pane)?;
        let (_, _, _, h) = self.pane_rect(pane)?;
        if y >= usize::from(h) {
            return None;
        }
        if let Some(view) = &screen.view {
            return view.map.get(y).copied();
        }
        let raw = screen.top.checked_add(y)?;
        Some((raw, raw))
    }

    /// 원본 절대 행을 패널 안의 표시 행으로 옮긴다. 화면 밖이면 `None`.
    pub fn display_row(&self, pane: i64, raw: usize) -> Option<usize> {
        let screen = self.screens.get(&pane)?;
        let (_, _, _, h) = self.pane_rect(pane)?;
        let y = if let Some(view) = &screen.view {
            let y = view.map.partition_point(|&(_, last)| last < raw);
            let &(first, _) = view.map.get(y)?;
            if raw < first {
                return None;
            }
            y
        } else {
            raw.checked_sub(screen.top)?
        };
        (y < usize::from(h)).then_some(y)
    }

    /// 이 패널이 라이브에서 **위로 올라간 행수**. 화면을 아직 못 받았으면 `None`.
    ///
    /// 서버는 0 이 아닐 때만 `scr` 로 싣는다 — 라이브면 필드가 없고 우리는 0 으로 읽는다.
    pub fn pane_scroll(&self, pane_id: i64) -> Option<usize> {
        Some(self.screens.get(&pane_id)?.scroll)
    }

    /// 이 패널에서 **지금 살아 있는 마지막 줄**의 절대 행. 화면을 아직 못 받았으면 `None`.
    ///
    /// 뷰포트 첫 줄(`top`)은 스크롤한 만큼 위로 가 있으므로, 라이브 하단은
    /// `top + scroll + h - 1` 이다. 접힌 라이브 화면은 마지막 표시 줄의 원본 끝을 쓴다.
    ///
    /// 쓰는 곳: 아직 안 끝난 블록의 **끝 행**([`crate::blocks::row_span`]). 그 블록은
    /// 지금도 자라는 중이라 서버가 끝을 안 알려 준다 — 물어볼 수 있는 것은 "지금까지
    /// 어디까지 찼나"뿐이다.
    pub fn pane_live_bottom(&self, pane_id: i64) -> Option<usize> {
        let screen = self.screens.get(&pane_id)?;
        let (_, _, _, h) = self.pane_rect(pane_id)?;
        if let Some(view) = &screen.view {
            return view.map.last().map(|&(_, last)| last);
        }
        Some(screen.top + screen.scroll + usize::from(h).saturating_sub(1))
    }

    /// **커서가 설 패널**과 그 내용 사각형 — 키가 가는 곳 한 자리(pytmux-602).
    ///
    /// `display-popup` 이 떠 있으면 **팝업**이다(정본 `clientio._composite` ⑤ 「팝업은 항상
    /// 포커스」 — 커서 반전과 IME 하드웨어 커서를 그리로 옮긴다). 없으면 활성 패널.
    /// 커서·조합 글자·커서 기준 판 배치가 전부 이 한 자리를 읽는다 — 각자 `active_pane` 을
    /// 보면 팝업 안에서 친 한글이 뒤 패널 자리에 뜬다.
    pub fn cursor_focus(&self) -> Option<(i64, (u16, u16, u16, u16))> {
        if let Some(p) = self.popup() {
            return Some((p.id, (p.cx, p.cy, p.cw, p.ch)));
        }
        let pane = self.active_pane()?;
        Some((pane, self.pane_rect(pane)?))
    }

    /// 패널의 **내용** 사각형 `(x, y, w, h)`. 테두리는 뺀 안쪽이다.
    ///
    /// 선택은 테두리를 포함하지 않는다 — 테두리는 서버가 그린 글자가 아니라 클라가
    /// 얹은 크롬이고, 스크롤백에는 존재하지 않는다.
    pub fn pane_rect(&self, pane_id: i64) -> Option<(u16, u16, u16, u16)> {
        self.panes()
            .iter()
            .find(|p| p.id == pane_id)
            .map(|p| (p.x, p.y, p.w, p.h))
    }

    /// 캔버스 좌표를 그 패널의 내용 사각형 **안으로 접는다**.
    ///
    /// 드래그가 패널 밖으로 나가도 선택은 시작한 패널 안에 머물러야 한다 — 화면에서는
    /// 나란히 보여도 옆 패널의 줄은 남의 스크롤백이라 이어 붙일 수 없다. 파이썬 클라의
    /// `_clamp_sel` 과 같은 처리다.
    pub fn clamp_to_pane(&self, pane_id: i64, x: u16, y: u16) -> Option<(u16, u16)> {
        let (px, py, w, h) = self.pane_rect(pane_id)?;
        // 폭·높이가 0 인 패널은 접을 안쪽이 없다(창이 줄어드는 순간의 레이스).
        let (last_x, last_y) = (px + w.checked_sub(1)?, py + h.checked_sub(1)?);
        Some((x.clamp(px, last_x), y.clamp(py, last_y)))
    }

    /// 캔버스 좌표 → 그 패널 기준 **절대 좌표**. 패널 내용 밖이거나 화면을 아직 못
    /// 받았으면 `None`.
    ///
    /// 강조를 그릴 때 셀마다 부른다 — 밖이면 `None` 이므로 호출부가 사각형 검사를 따로
    /// 하지 않아도 된다.
    pub fn pane_abs(&self, pane_id: i64, x: u16, y: u16) -> Option<crate::selection::Point> {
        let (px, py, w, h) = self.pane_rect(pane_id)?;
        if x < px || y < py || x >= px + w || y >= py + h {
            return None;
        }
        let (first, _) = self.raw_rows_at(pane_id, usize::from(y - py))?;
        Some(crate::selection::Point::new(first, x - px))
    }
}

/// 패널 경계선·제목을 격자 위에 그린다.
///
/// # 왜 내용을 다 앉힌 **뒤** 인가
///
/// 테두리는 내용 바깥 한 칸을 쓰지만, 화면이 아직 안 온 패널이 있으면 그 자리는 공백이다.
/// 내용을 먼저 깔고 그 위에 그려야 순서에 상관없이 같은 그림이 나온다.
///
/// # 그리는 순서가 곧 우선순위다
///
/// 비활성 → 활성 → 제목 순으로 그린다. 맞닿은 변은 **나중에 그린 쪽 색**이 남으므로,
/// 활성 패널의 테두리가 이웃 위로 온다(파이썬 클라와 같은 순서 = 같은 그림).

/// 입력기 배지를 **활성 패널의 첫 행 오른쪽 끝**에 그린다(정본과 같은 자리).
///
/// 정본 주석이 이 자리를 고른 이유를 적고 있다 — 닫기 `[x]` 는 테두리 행으로 한 칸
/// 올려 "콘텐츠를 안 가리고 IME 배지(첫 행 우상단)와도 안 겹치게" 한다. 즉 배지의
/// 자리가 먼저이고 나머지가 그것을 피한다.
///
/// 패널이 좁으면(배지가 절반을 넘으면) **안 그린다** — 화면을 덮어 가며 알릴 만한
/// 것은 아니다.
fn draw_frames(canvas: &mut Canvas, layout: &Layout) {
    let mut draw = |pane: &PaneLayout| {
        let Some([x, y, w, h]) = pane.boxrect else {
            return;                 // 테두리를 안 그리는 배치(패널 하나 + single-border off)
        };
        let style = if pane.id == layout.active {
            border_style(true)
        } else {
            border_style(false)
        };
        canvas.draw_box(x as usize, y as usize, w as usize, h as usize, style);
    };
    for pane in layout.panes.iter().filter(|p| p.id != layout.active) {
        draw(pane);
    }
    for pane in layout.panes.iter().filter(|p| p.id == layout.active) {
        draw(pane);
    }
    // 제목은 테두리를 **전부** 그린 뒤 별도 패스로 — 이웃 패널의 변이 이름을 덮어쓰지
    // 않게 한다(파이썬 클라 `_draw_title` 의 같은 이유).
    for pane in layout
        .panes
        .iter()
        .filter(|p| p.id != layout.active)
        .chain(layout.panes.iter().filter(|p| p.id == layout.active))
    {
        draw_title(canvas, pane, layout);
    }
    for bar in &layout.titlebars {
        draw_titlebar(canvas, bar);
    }
}

/// 이름을 위쪽 테두리 가운데에.
///
/// 서버는 모든 패널의 `title` 을 보내지만 **항상 보이지는 않는다** — 기본 이름(`shell`)은
/// 잡음이라 사용자가 이름을 바꿨거나 pane-border-status 가 켜졌을 때만 보인다. 파이썬
/// 클라와 같은 판정이라야 두 클라가 같은 화면을 그린다.
fn draw_title(canvas: &mut Canvas, pane: &PaneLayout, layout: &Layout) {
    let Some([x, y, w, _]) = pane.boxrect else {
        return;
    };
    let title = pane.title.trim();
    let renamed = !title.is_empty() && title != "shell";
    if title.is_empty() || w < 4 || !(layout.border_status || renamed) {
        return;
    }
    let label: String = format!(" {title} ")
        .chars()
        .take(w as usize - 2)
        .collect();
    let width = label.chars().count();
    // 가운데 정렬. 모서리는 침범하지 않는다.
    let start = x as usize + std::cmp::max(1, (w as usize).saturating_sub(width) / 2);
    let limit = x as usize + w as usize - 1;
    let style = border_style(pane.id == layout.active);
    let mut cx = start;
    for ch in label.chars() {
        if cx >= limit {
            break;
        }
        cx += canvas.put_text(cx, y as usize, &ch.to_string(), style);
    }
}

/// pane-border-status 제목줄: 라벨 뒤는 `─` 로 채운다.
fn draw_titlebar(canvas: &mut Canvas, bar: &TitleBar) {
    let label = format!(" {} ", bar.title);
    let style = if bar.active {
        titlebar_style(true)
    } else {
        titlebar_style(false)
    };
    let fill = CellStyle {
        fg: Some(Color::Named(NamedColor::BrightBlack)),
        ..CellStyle::default()
    };
    let mut cx = bar.x as usize;
    let end = bar.x as usize + bar.w as usize;
    for ch in label.chars() {
        if cx >= end {
            break;
        }
        cx += canvas.put_text(cx, bar.y as usize, &ch.to_string(), style);
    }
    while cx < end {
        canvas.put_text(cx, bar.y as usize, "─", fill);
        cx += 1;
    }
}

/// 테두리 색. 활성은 파랑+굵게, 비활성은 흐린 회색 — 파이썬 클라의 관습과 같다
/// (`primary`+bold / `grey42`). 팔레트 이름으로 두어 사용자 터미널 테마를 따른다.
fn border_style(active: bool) -> CellStyle {
    if active {
        CellStyle {
            fg: Some(Color::Named(NamedColor::Blue)),
            bold: true,
            ..CellStyle::default()
        }
    } else {
        CellStyle {
            fg: Some(Color::Named(NamedColor::BrightBlack)),
            ..CellStyle::default()
        }
    }
}

/// 제목줄 색(파이썬 `_TB_ACTIVE_STYLE`/`_TB_INACTIVE_STYLE`): 검은 글자 + 배경 반전.
fn titlebar_style(active: bool) -> CellStyle {
    CellStyle {
        fg: Some(Color::Named(NamedColor::Black)),
        bg: Some(Color::Named(if active {
            NamedColor::Cyan
        } else {
            NamedColor::White
        })),
        ..CellStyle::default()
    }
}

#[cfg(test)]
#[path = "session_tests.rs"]
mod tests;


/// full `status` 의 **기능 표면**(Tier A). 이 프레임에 없으면 `None` —
/// 델타라는 뜻이지 "기여가 없다"가 아니다(개요와 같은 규칙).
/// `panes_claude[].claude` 가 「Claude 패널이다」인가 — 파이썬 참값과 같은 뜻(빈 문자열·
/// null·false 는 아님). 서버는 문자열 상태를 싣는다(옛 판·시험의 bool 도 받는다).
fn claude_state_on(v: Option<&serde_json::Value>) -> bool {
    match v {
        Some(serde_json::Value::String(s)) => !s.is_empty(),
        Some(serde_json::Value::Bool(b)) => *b,
        _ => false,
    }
}

/// `claude-limit` 훅의 재료(pytmux-588 · 정본 `claude.py:saver_hook_events`) —
/// **이 메시지 하나만** 본다: `(활성 패널의 claude 상태, claude_account)`.
///
/// 들고 있던 값을 쓰지 않는 이유: 정본이 `msg.get(...)` 만 읽는다. 키가 빠진 메시지에서는
/// 상태가 「없음」이 되고(에지 리셋), 계정은 빈 문자열이 된다 — 같은 답을 내려면 같은 재료를 봐야 한다.
pub fn claude_limit_facts(status: &crate::message::Status) -> (Option<String>, String) {
    let account = status
        .fields
        .get("claude_account")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_owned();
    let active = status.fields.get("active_pane").and_then(|v| v.as_i64());
    let state = status
        .fields
        .get("panes_claude")
        .and_then(|v| v.as_array())
        .and_then(|panes| {
            panes.iter().find(|e| {
                active.is_some() && e.get("id").and_then(serde_json::Value::as_i64) == active
            })
        })
        .and_then(|e| e.get("claude"))
        .and_then(|v| v.as_str())
        .map(str::to_owned);
    (state, account)
}

/// 정본 `command_option_current` 의 `"on" if val else "off"` — 파이썬 참거짓 그대로다
/// (빈 글자·0·`false`·`null` 이 거짓).
fn option_value_text(v: &serde_json::Value) -> &'static str {
    let truthy = match v {
        serde_json::Value::Null => false,
        serde_json::Value::Bool(b) => *b,
        serde_json::Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        serde_json::Value::String(s) => !s.is_empty(),
        serde_json::Value::Array(a) => !a.is_empty(),
        serde_json::Value::Object(o) => !o.is_empty(),
    };
    if truthy { "on" } else { "off" }
}

// 혼합 버전 호환: 옛 서버의 기능 표가 폐기한 명령을 GUI에서 되살리지 않게 한다.
fn is_retired_feature_name(line: &str) -> bool {
    let name = line.split_whitespace().next().unwrap_or("").to_ascii_lowercase();
    matches!(
        name.as_str(),
        "auto-retry"
            | "auto-token"
            | "auto-token-on-exit"
            | "claude-model"
            | "claude-settings"
            | "claude-statusline-bridge"
            | "claude-token-account"
            | "claude-token-debug"
            | "claude-token-log"
            | "claude-token-machines"
            | "claude-token-period"
            | "claude-token-sessions"
            | "claude-token-sync"
            | "claude-tokens-sync"
            | "claude-usage-panel"
            | "claude-warn-history"
            | "claude-warns"
            | "limits"
            | "model"
            | "model-config"
            | "retry"
            | "token-account"
            | "token-debug"
            | "token-machines"
            | "token-on-exit"
            | "token-period"
            | "token-saver"
            | "token-sessions"
            | "token-usage"
            | "token-viewer"
            | "usage-clock"
            | "usage-limits"
            | "usage-panel"
            | "usage-view"
            | "warn-history"
    ) || base::cmdline::is_retired(&name)
}

/// 옛 서버가 광고하는 폐기 명령을 명령 목록과 설정에서 거른다.
fn drop_retired(mut surface: FeatureSurface) -> FeatureSurface {
    surface.commands.retain(|c| !is_retired_feature_name(&c.name));
    surface.noarg.retain(|n| !is_retired_feature_name(n));
    surface.command_options.retain(|o| !is_retired_feature_name(&o.name));
    surface.menu_items.retain(|m| !is_retired_feature_name(&m.key));
    let cats_before: std::collections::BTreeSet<String> =
        surface.settings.iter().map(|r| r.cat.clone()).collect();
    surface.settings.retain(|r| !is_retired_feature_name(&r.key));
    let cats_after: std::collections::BTreeSet<String> =
        surface.settings.iter().map(|r| r.cat.clone()).collect();
    surface
        .setting_cats
        .retain(|c| !cats_before.contains(c) || cats_after.contains(c));
    surface
}

fn plugin_surface_from_status(status: &crate::message::Status) -> Option<FeatureSurface> {
    plugin_surface_raw(status).map(drop_retired)
}

fn plugin_surface_raw(status: &crate::message::Status) -> Option<FeatureSurface> {
    let obj = status.fields.get("plugin_surface")?.as_object()?;
    let text = |v: Option<&serde_json::Value>| {
        v.and_then(serde_json::Value::as_str).unwrap_or_default().to_owned()
    };
    let strings = |key: &str| -> Vec<String> {
        obj.get(key)
            .and_then(serde_json::Value::as_array)
            .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect())
            .unwrap_or_default()
    };
    let rows = |key: &str| -> Vec<serde_json::Map<String, serde_json::Value>> {
        obj.get(key)
            .and_then(serde_json::Value::as_array)
            .map(|a| a.iter().filter_map(|v| v.as_object().cloned()).collect())
            .unwrap_or_default()
    };
    Some(FeatureSurface {
        // 이름 없는 줄은 실어도 부를 수가 없다 — 누르면 아무 일도 안 나는 줄이 된다.
        commands: rows("commands")
            .into_iter()
            .filter_map(|r| {
                let name = text(r.get("name"));
                (!name.is_empty()).then(|| FeatureCommand {
                    name,
                    desc: text(r.get("desc")),
                    cat: text(r.get("cat")),
                })
            })
            .collect(),
        noarg: strings("noarg"),
        menu_items: rows("menu_items")
            .into_iter()
            .filter_map(|r| {
                let key = text(r.get("key"));
                (!key.is_empty()).then(|| FeatureMenuItem { key, label: text(r.get("label")) })
            })
            .collect(),
        settings: rows("settings")
            .into_iter()
            .filter_map(|r| {
                let key = text(r.get("key"));
                (!key.is_empty()).then(|| FeatureSetting {
                    key,
                    cat: text(r.get("cat")),
                    kind: text(r.get("type")),
                    // 정본 스키마의 칸 이름은 `choices` 다(`clientutil.SETTINGS` — 서버는 그 dict 를
                    // 그대로 싣는다). 옛 기여 줄이 쓰던 `values` 를 먼저 본다(pytmux-882).
                    values: r
                        .get("values")
                        .or_else(|| r.get("choices"))
                        .and_then(serde_json::Value::as_array)
                        .map(|a| {
                            a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect()
                        })
                        .unwrap_or_default(),
                })
            })
            .collect(),
        setting_cats: strings("setting_cats"),
        // 선택지 명령(pytmux-634) — 선택지 없는 줄은 고를 것이 없어 버린다.
        command_options: rows("command_options")
            .into_iter()
            .filter_map(|r| {
                let name = text(r.get("name"));
                let choices: Vec<(String, String)> = r
                    .get("choices")
                    .and_then(serde_json::Value::as_array)
                    .map(|a| {
                        a.iter()
                            .filter_map(|c| {
                                let pair = c.as_array()?;
                                Some((
                                    pair.first()?.as_str()?.to_owned(),
                                    pair.get(1)?.as_str()?.to_owned(),
                                ))
                            })
                            .collect()
                    })
                    .unwrap_or_default();
                (!name.is_empty() && !choices.is_empty()).then(|| base::feature_surface::FeatureCommandOption {
                    name,
                    choices,
                    state: text(r.get("state")),
                })
            })
            .collect(),
    })
}

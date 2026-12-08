//! **글꼴 feature 목록** — 설정 `font-features` 의 구문과 해석(pytmux-792 S1).
//!
//! # 무엇인가
//!
//! OpenType feature(`calt`·`liga`·`ss01`·`zero`·`cv05` …)를 켜고 끄는 목록이다. 프로그래밍
//! 글꼴의 리가처(`->`·`!=`·`===`)를 끄거나 스타일 세트를 고르는 데 쓴다. 정본(파이썬 TUI)에는
//! 짝이 없다 — 글꼴과 셰이핑의 주인이 **호스트 단말**이라 저쪽에 이 줄이 있으면 «설정해도
//! 단말이 안 듣는» 거짓말이 된다(`font-family` 와 같은 GUI 전용 부류 · 허용 갈림 ⓑ 픽셀 그림).
//!
//! # 구문 — Ghostty `font-feature` / CSS `font-feature-settings` 호환
//!
//! | 적은 것 | 뜻 |
//! |---|---|
//! | `calt` · `+calt` · `calt=1` · `calt on` · `"calt" 1` | 켬(값 1) |
//! | `-calt` · `calt=0` · `calt off` · `'calt' 0` | 끔(값 0) |
//! | `cv05=2` · `"cv05" 2` | 값 지정 |
//!
//! 항목은 **쉼표**로 가른다. 쉼표 없이 공백으로 늘어놓아도(`-calt -liga ss01`) 낱낱의 항목으로
//! 읽는다 — 단 CSS 꼴 `태그 값`(`liga 0` · `liga on`)은 한 항목이다. 같은 태그가 여러 번 오면
//! **뒤가 이긴다**(HarfBuzz 의 «나중 feature 가 앞을 덮는다» 와 같은 뜻 · 목록에는 한 번만 남긴다).
//!
//! # 잘못된 항목은 버리되 **말한다**
//!
//! 태그가 네 글자가 아니거나 · 인쇄 가능한 ASCII 가 아니거나 · 값이 음수·숫자가 아니면 그 항목만
//! 버리고 [`Parsed::rejected`] 에 원문 그대로 남긴다. Ghostty 는 조용히 무시하지만 이 저장소는
//! `font-family` 와 같은 규약(«없는 이름이면 떨어지고 그 사실을 말한다»)을 따른다 — 조용한
//! 무시는 「적었는데 왜 안 먹지」를 남긴다.
//!
//! # 기본값 = 지금 동작
//!
//! 빈 값은 빈 목록이고, 빈 목록은 셰이퍼의 기본 feature(HarfBuzz 기본 = `calt`·`liga`·`clig`·
//! `kern` 켜짐) 그대로다. 그래서 이 설정을 안 적은 사람의 화면은 한 픽셀도 안 바뀐다(회귀 0).
//!
//! 이 모듈은 **해석만** 한다(UI 무의존 — 계층 게이트). 셰이퍼에 싣는 일은 GUI 가 ASCII 조각의
//! `Text::with_font_features` 로 하고, winit 글꼴 경로가 그것을 트리 안 cosmic-text 사본
//! (`client/crates/cosmic-text` · 패치 목록은 `client/PROVENANCE.md` §1)의 shape plan 에 싣는다
//! (pytmux-792 S2). macOS(CoreText)는 같은 묶음을 글꼴 서술자의 `kCTFontFeatureSettingsAttribute`
//! (OpenType 태그·값 사전)로 싣는다(pytmux-792 S3 · `warpui/src/platform/mac/text_layout.rs`).
//!
//! # 커서 아래 리가처 — 설정 `disable-ligatures` (S3)
//!
//! [`LigaturePolicy`] 와 [`run_shaping`] 이 «이 스타일 런을 리가처 없이 셰이핑하나 · 커서 칸을
//! 어떻게 칠하나» 를 정하는 **한 표**다. GUI 의 `render_row` 는 그 답을 옮기기만 한다.

/// OpenType feature 하나 — 4바이트 태그와 값.
///
/// 모양이 `rustybuzz::Feature`(전역 범위)와 같다 — 셰이퍼 쪽 변환은 필드를 옮기기만 한다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Feature {
    pub tag: [u8; 4],
    pub value: u32,
}

impl Feature {
    /// 태그를 글자로(언제나 인쇄 가능한 ASCII 넷 — 해석이 그것만 받는다).
    pub fn tag_str(&self) -> &str {
        std::str::from_utf8(&self.tag).unwrap_or("????")
    }

    /// 표준 꼴 한 항목(`calt=0`). 로그·캐시 키·되쓰기에 쓴다.
    pub fn canonical(&self) -> String {
        format!("{}={}", self.tag_str(), self.value)
    }
}

/// 해석 결과 — 받은 것과 버린 것.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Parsed {
    /// 받은 feature(태그당 하나 · 마지막에 적은 값 · 마지막으로 적힌 자리 차례).
    pub features: Vec<Feature>,
    /// 버린 항목의 **원문**(앞뒤 공백만 걷어 낸 것). 비어 있지 않으면 알려야 한다.
    pub rejected: Vec<String>,
}

impl Parsed {
    /// 받은 목록의 표준 꼴(`calt=0,ss01=1`). 빈 목록이면 빈 문자열.
    pub fn canonical(&self) -> String {
        self.features.iter().map(Feature::canonical).collect::<Vec<_>>().join(",")
    }
}

/// 설정값 한 줄을 해석한다. 실패하지 않는다 — 못 읽은 항목은 [`Parsed::rejected`] 로 간다.
pub fn parse(spec: &str) -> Parsed {
    let mut out = Parsed::default();
    // 설정 파일의 `set` 은 줄의 나머지를 **따옴표째** 넘긴다(`config.rs` — 정본과 같은 규칙).
    // 값 전체를 감싼 따옴표 한 쌍은 벗긴다(`set font-features "-calt, -liga"`).
    let spec = spec.trim();
    let spec = ['"', '\'']
        .into_iter()
        .find_map(|q| {
            spec.strip_prefix(q)
                .and_then(|s| s.strip_suffix(q))
                .filter(|inner| !inner.contains(q))
        })
        .unwrap_or(spec);
    for chunk in spec.split(',') {
        let mut words = chunk.split_whitespace().peekable();
        while let Some(word) = words.next() {
            // CSS 꼴 `태그 값` — 맨 태그(부호·`=` 없음) 바로 뒤가 값 낱말이면 한 항목이다.
            let bare = !word.contains('=') && !word.starts_with(['+', '-']);
            if bare && let Some(value) = words.next_if(|next| value_word(next).is_some()) {
                push(&mut out, &format!("{word} {value}"), item_tag_value(word, value));
            } else {
                push(&mut out, word, item(word));
            }
        }
    }
    out
}

/// 받은 것은 목록에(같은 태그는 앞의 것을 지우고 뒤에), 못 읽은 것은 원문으로.
fn push(out: &mut Parsed, raw: &str, parsed: Option<Feature>) {
    match parsed {
        Some(feature) => {
            out.features.retain(|f| f.tag != feature.tag);
            out.features.push(feature);
        }
        None => out.rejected.push(raw.trim().to_owned()),
    }
}

/// 공백 없는 한 항목: `feat` · `+feat` · `-feat` · `feat=N`.
fn item(word: &str) -> Option<Feature> {
    if let Some((tag, value)) = word.split_once('=') {
        // `+feat=1`·`-feat=0` 처럼 부호와 값을 둘 다 적은 것은 뜻이 겹친다 — 버린다.
        return Feature::new(tag, value_word(value)?);
    }
    match word.as_bytes().first() {
        Some(b'+') => Feature::new(&word[1..], 1),
        Some(b'-') => Feature::new(&word[1..], 0),
        _ => Feature::new(word, 1),
    }
}

/// CSS 꼴 `태그 값`(값은 이미 값 낱말로 확인됐다).
fn item_tag_value(tag: &str, value: &str) -> Option<Feature> {
    Feature::new(tag, value_word(value)?)
}

/// 값 낱말: `on`·`off`·음 아닌 정수.
fn value_word(word: &str) -> Option<u32> {
    match word {
        "on" => Some(1),
        "off" => Some(0),
        _ if !word.is_empty() && word.bytes().all(|b| b.is_ascii_digit()) => word.parse().ok(),
        _ => None,
    }
}

impl Feature {
    /// 따옴표(`"`·`'`)를 벗기고 태그를 확인한다 — 정확히 네 글자 · 인쇄 가능한 ASCII.
    fn new(tag: &str, value: u32) -> Option<Self> {
        let tag = unquote(tag);
        let bytes = tag.as_bytes();
        if bytes.len() != 4 || !bytes.iter().all(|b| (0x20..=0x7e).contains(b)) || tag.contains(' ') {
            return None;
        }
        // 부호가 태그 안에 남아 있으면(`+-calt`·`--liga`) 오타다.
        if bytes[0] == b'+' || bytes[0] == b'-' {
            return None;
        }
        Some(Self { tag: [bytes[0], bytes[1], bytes[2], bytes[3]], value })
    }
}

/// 리가처를 만드는 feature 넷 — 끄면 «한 글자 = 한 글리프» 로 돌아온다(pytmux-792 S2).
///
/// `calt`(문맥 대체 · 프로그래밍 글꼴의 `->`·`!=`) · `liga`(표준 리가처 · `fi`) · `clig`(문맥
/// 리가처) · `dlig`(재량 리가처). WezTerm 문서의 «리가처 끄기» 관용구(`calt=0,clig=0,liga=0`)에
/// `dlig` 를 더한 것이다 — `dlig` 는 HarfBuzz 기본이 꺼짐이지만 사용자가 켰을 수 있다.
pub const LIGATURE_TAGS: [[u8; 4]; 4] = [*b"calt", *b"liga", *b"clig", *b"dlig"];

/// `features` 에 [`LIGATURE_TAGS`] 넷을 0 으로 **덧붙인** 목록 — 뒤가 이기므로 사용자가 무엇을
/// 켰든 리가처는 꺼지고, 나머지(`ss01`·`zero`·`cv05`…)는 그대로 남는다.
///
/// 쓰는 자리: GUI 의 폭 안전판(`GridRun`)이 «자연폭 ≠ 칸수 × 칸너비» 인 ASCII 조각을 이 목록으로
/// **다시 셰이핑**한다. 병합 리가처가 원인이면 그것으로 격자에 돌아오고, 글자 모양(스타일
/// 세트)은 사용자가 고른 대로 남는다.
pub fn ligatures_off(features: &[Feature]) -> Vec<Feature> {
    let mut out: Vec<Feature> = features
        .iter()
        .filter(|f| !LIGATURE_TAGS.contains(&f.tag))
        .copied()
        .collect();
    out.extend(LIGATURE_TAGS.iter().map(|&tag| Feature { tag, value: 0 }));
    out
}

/// 설정 `disable-ligatures` 의 어휘(kitty `disable_ligatures` 와 같은 셋). **첫 값이 기본**이다.
///
/// # 왜 기본이 `cursor` 인가
///
/// 오늘의 실제 동작이 그것이다 — 채운 네모 커서는 반전을 칠하려고 그 칸을 제 조각으로 떼어
/// 내고(`isolate_cell` · pytmux-161), 그 부수 효과로 커서가 선 리가처가 풀린다. 기본을 `never`
/// 로 두면 이름(«커서 아래에서도 리가처 유지»)과 그 동작이 어긋난다. 그래서 오늘 동작에 이름을
/// 붙여 기본으로 굳히고, `never` 는 그 이름대로 새로 만든다([`CursorCut::InPlace`]).
pub static DISABLE_LIGATURES: &[&str] = &["cursor", "never", "always"];

/// 리가처를 언제 끄나(설정 `disable-ligatures` · pytmux-792 S3).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LigaturePolicy {
    /// 커서 아래에서도 리가처를 그린다 — 채운 네모 커서는 리가처를 풀지 않고 **그 칸 몫만** 반전한다.
    Never,
    /// 커서가 놓인 스타일 런만 리가처 없이 셰이핑한다(모양과 무관 · 기본).
    Cursor,
    /// 어디서나 리가처를 끈다([`ligatures_off`] 묶음).
    Always,
}

impl LigaturePolicy {
    /// 설정값 → 정책. 모르는 값은 **기본**(`cursor`)이다 — 파서가 이미 거르지만 `set` 한 줄·
    /// 설정 판 등 입구가 여럿이라 여기서 한 번 더 접는다(`cursor-style` 과 같은 규율).
    pub fn parse(name: &str) -> Self {
        match name.trim() {
            "never" => Self::Never,
            "always" => Self::Always,
            _ => Self::Cursor,
        }
    }

    /// 설정 파일·설정 판에 적는 이름([`DISABLE_LIGATURES`] 의 한 값).
    pub fn name(self) -> &'static str {
        match self {
            Self::Never => "never",
            Self::Cursor => "cursor",
            Self::Always => "always",
        }
    }
}

/// 채운 네모 커서 칸을 어떻게 칠하나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CursorCut {
    /// 이 런에 칠할 커서 칸이 없다.
    None,
    /// 그 칸을 **제 조각으로 떼어** 반전해 칠한다(종전 동작 · 그 칸에서 리가처가 끊긴다).
    Split,
    /// 떼지 않고 런을 그대로 셰이핑한 뒤 **그 칸의 사각형 안만** 반전 판을 덧칠한다 — 리가처
    /// 글리프가 유지되고 그 칸에 걸친 몫만 뒤집힌다(Ghostty·WezTerm 의 그림과 같은 모양).
    InPlace,
}

/// 한 스타일 런을 어떻게 셰이핑하고 칠하나 — [`run_shaping`] 의 답.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RunShaping {
    /// ASCII 조각을 리가처 넷을 끈 묶음([`ligatures_off`])으로 셰이핑하나.
    pub flat: bool,
    /// 채운 네모 커서 칸의 처리.
    pub cursor: CursorCut,
}

/// **정책 표**: 정책 × «커서가 이 런에 있나» × «그 커서가 반전으로 칠할 채운 네모인가».
///
/// - `cursor_in_run` — 커서 자리가 이 런의 칸 범위 안인가. **깜빡임과 무관**하게 준다: 깜빡임의
///   «안 보임» 반주기마다 리가처가 풀렸다 묶였다 하면 글자 모양이 깜빡인다.
/// - `block_in_run` — 이 프레임에 반전으로 칠할 채운 네모 커서가 이 런에 있나(깜빡임·포커스를 탄
///   값). 막대·밑줄·속 빈 네모는 오버레이가 칸 위에 그리므로 글리프를 쪼갤 일이 없다.
///
/// | 정책 | 커서가 런에 | 채운 네모 | `flat` | `cursor` |
/// |---|---|---|---|---|
/// | `always` | – | 아니오 | 예 | `None` |
/// | `always` | 예 | 예 | 예 | `Split` |
/// | `cursor` | 아니오 | – | 아니오 | `None` |
/// | `cursor` | 예 | 아니오 | **예** | `None` |
/// | `cursor` | 예 | 예 | 예 | `Split` |
/// | `never` | – | 아니오 | 아니오 | `None` |
/// | `never` | 예 | 예 | 아니오 | **`InPlace`** |
///
/// `always`·`cursor` 의 채운 네모가 `Split` 인 이유: 그 런은 이미 리가처가 없어(한 글자 = 한
/// 글리프) 떼어도 모양이 안 바뀌고, 떼는 길이 종전에 검증된 그림이다.
pub fn run_shaping(policy: LigaturePolicy, cursor_in_run: bool, block_in_run: bool) -> RunShaping {
    let block = block_in_run && cursor_in_run;
    match policy {
        LigaturePolicy::Always => RunShaping {
            flat: true,
            cursor: if block { CursorCut::Split } else { CursorCut::None },
        },
        LigaturePolicy::Cursor => RunShaping {
            flat: cursor_in_run,
            cursor: if block { CursorCut::Split } else { CursorCut::None },
        },
        LigaturePolicy::Never => RunShaping {
            flat: false,
            cursor: if block { CursorCut::InPlace } else { CursorCut::None },
        },
    }
}

/// 버린 항목을 사용자에게 알리는 한 줄(없으면 `None`). 문장은 이 한 곳이다 — 기동과 설정
/// 변경(`:set`·`source-file`)이 같은 말을 한다.
pub fn rejected_notice(parsed: &Parsed) -> Option<String> {
    if parsed.rejected.is_empty() {
        return None;
    }
    let items = parsed.rejected.iter().map(|r| format!("«{r}»")).collect::<Vec<_>>().join(", ");
    Some(crate::i18n::tf(
        "font-features: 읽지 못한 항목을 버렸습니다 — {items}",
        &[("items", &items)],
    ))
}

fn unquote(tag: &str) -> &str {
    for q in ['"', '\''] {
        if let Some(inner) = tag.strip_prefix(q).and_then(|t| t.strip_suffix(q)) {
            return inner;
        }
    }
    tag
}

#[cfg(test)]
mod tests {
    use super::*;

    fn f(tag: &str, value: u32) -> Feature {
        let b = tag.as_bytes();
        Feature { tag: [b[0], b[1], b[2], b[3]], value }
    }

    // ── G5: Ghostty 문서의 예 + CSS 꼴 — 전부 같은 뜻으로 읽힌다 ────────────────

    #[test]
    fn every_spelling_of_on_reads_as_one() {
        for spec in ["calt", "+calt", "calt=1", "calt on", "\"calt\" 1", "'calt' on", "\"calt\""] {
            assert_eq!(parse(spec), Parsed { features: vec![f("calt", 1)], rejected: vec![] }, "{spec}");
        }
    }

    #[test]
    fn every_spelling_of_off_reads_as_zero() {
        for spec in ["-calt", "calt=0", "calt off", "\"calt\" 0", "'calt' off"] {
            assert_eq!(parse(spec), Parsed { features: vec![f("calt", 0)], rejected: vec![] }, "{spec}");
        }
    }

    #[test]
    fn a_value_other_than_one_is_kept() {
        assert_eq!(parse("cv05=2").features, vec![f("cv05", 2)]);
        assert_eq!(parse("\"cv05\" 3").features, vec![f("cv05", 3)]);
    }

    #[test]
    fn commas_and_spaces_both_separate_items() {
        let want = vec![f("calt", 0), f("liga", 0), f("ss01", 1)];
        assert_eq!(parse("-calt,-liga,ss01").features, want);
        assert_eq!(parse("-calt, -liga , ss01").features, want);
        assert_eq!(parse("-calt -liga ss01").features, want);
        assert_eq!(parse("calt=0 liga off, ss01").features, vec![f("calt", 0), f("liga", 0), f("ss01", 1)]);
    }

    #[test]
    fn quotes_around_the_whole_value_are_peeled() {
        // `set font-features "-calt, -liga"` — 설정 파일은 따옴표째 넘긴다.
        let want = vec![f("calt", 0), f("liga", 0)];
        assert_eq!(parse("\"-calt, -liga\"").features, want);
        assert_eq!(parse("'-calt -liga'").features, want);
        // 항목마다 감싼 따옴표(CSS 꼴)는 벗기는 대상이 아니다 — 그대로 항목 규칙이 읽는다.
        assert_eq!(parse("\"calt\" 0, \"liga\" 0").features, want);
    }

    #[test]
    fn the_later_item_for_a_tag_wins_and_appears_once() {
        assert_eq!(parse("calt, ss01, -calt").features, vec![f("ss01", 1), f("calt", 0)]);
    }

    #[test]
    fn the_empty_value_is_the_empty_list() {
        // ★ 회귀 0 — 안 적은 사람(빈 값)은 셰이퍼 기본 그대로다.
        for spec in ["", "   ", ",", " , ,"] {
            assert_eq!(parse(spec), Parsed::default(), "{spec:?}");
        }
    }

    // ── G5: 잘못된 입력은 버리되 **원문으로 남는다**(양성 단언) ─────────────────

    #[test]
    fn bad_items_are_dropped_and_reported_verbatim() {
        let got = parse("-calt, ligat, cal, +-liga, zero=-1, ss01=x, 리가처, +, -, =1, liga=, ss02");
        assert_eq!(got.features, vec![f("calt", 0), f("ss02", 1)]);
        assert_eq!(
            got.rejected,
            vec!["ligat", "cal", "+-liga", "zero=-1", "ss01=x", "리가처", "+", "-", "=1", "liga="],
            "버린 항목이 원문 그대로 남아야 알림이 무엇을 버렸는지 말할 수 있다"
        );
    }

    #[test]
    fn a_sign_and_a_value_together_are_rejected() {
        assert_eq!(parse("+calt=1").rejected, vec!["+calt=1"]);
        assert_eq!(parse("-liga=0").rejected, vec!["-liga=0"]);
    }

    #[test]
    fn a_word_after_a_tag_that_is_not_a_value_is_its_own_item() {
        // `liga ss01` 은 CSS 꼴 `태그 값` 이 아니다(둘째가 값이 아니다) — 두 항목.
        assert_eq!(parse("liga ss01").features, vec![f("liga", 1), f("ss01", 1)]);
        // `liga maybe` — 둘째가 값도 태그도 아니다. 앞은 받고 뒤는 버린다.
        let got = parse("liga maybe");
        assert_eq!(got.features, vec![f("liga", 1)]);
        assert_eq!(got.rejected, vec!["maybe"]);
    }

    // ── 설정 파일에서 이 해석까지 ─────────────────────────────────────────────────

    #[test]
    fn the_config_file_line_reaches_the_parser_and_repeats_accumulate() {
        let config = crate::Config::parse("set font-features -calt, -liga\nset font-features \"ss01\" on\n");
        assert_eq!(config.font_features, "-calt, -liga, \"ss01\" on");
        assert_eq!(parse(&config.font_features).features, vec![f("calt", 0), f("liga", 0), f("ss01", 1)]);
        // 안 적으면 빈 값 = 셰이퍼 기본(회귀 0).
        assert_eq!(crate::Config::parse("set font-family Consolas\n").font_features, "");
        assert_eq!(crate::Config::default().font_features, "");
    }

    #[test]
    fn ligatures_off_forces_the_four_ligature_tags_off_and_keeps_the_rest() {
        let got = ligatures_off(&parse("calt, ss01, liga=1, cv05=2").features);
        assert_eq!(
            got,
            vec![f("ss01", 1), f("cv05", 2), f("calt", 0), f("liga", 0), f("clig", 0), f("dlig", 0)]
        );
        // 빈 목록(기본)이어도 넷은 실린다 — 안전판은 기본 셰이핑의 병합도 풀어야 한다.
        assert_eq!(ligatures_off(&[]).len(), 4);
    }

    #[test]
    fn rejected_items_become_one_notice_line() {
        assert_eq!(rejected_notice(&parse("-calt, ss01")), None);
        let line = rejected_notice(&parse("-calt, toolong, x")).expect("버린 항목이 있으면 알린다");
        assert!(line.contains("«toolong»") && line.contains("«x»"), "{line}");
        assert!(!line.contains("calt"), "받은 항목까지 버렸다고 말한다: {line}");
    }

    // ── S3: 커서 정책 표(`disable-ligatures`) ─────────────────────────────────────

    #[test]
    fn the_policy_table_row_by_row() {
        use CursorCut::{InPlace, None as NoCut, Split};
        use LigaturePolicy::{Always, Cursor, Never};
        let rs = |flat, cursor| RunShaping { flat, cursor };
        // (정책, 커서가 런에, 채운 네모가 런에) → 답. 표의 줄 전부 + 커서 없는 런.
        let table = [
            ((Always, false, false), rs(true, NoCut)),
            ((Always, true, false), rs(true, NoCut)),
            ((Always, true, true), rs(true, Split)),
            ((Cursor, false, false), rs(false, NoCut)),
            ((Cursor, true, false), rs(true, NoCut)),
            ((Cursor, true, true), rs(true, Split)),
            ((Never, false, false), rs(false, NoCut)),
            ((Never, true, false), rs(false, NoCut)),
            ((Never, true, true), rs(false, InPlace)),
        ];
        for ((policy, cursor_in_run, block_in_run), want) in table {
            assert_eq!(
                run_shaping(policy, cursor_in_run, block_in_run),
                want,
                "{policy:?} · 커서 {cursor_in_run} · 채운 네모 {block_in_run}"
            );
        }
        // 채운 네모가 «다른 런» 에 있다는 모순된 입력(커서가 이 런에 없는데 네모만 있다)은
        // 칠할 칸이 없는 것으로 읽는다 — 남의 런의 칸을 떼지 않는다.
        assert_eq!(run_shaping(Never, false, true), rs(false, NoCut));
        assert_eq!(run_shaping(Cursor, false, true), rs(false, NoCut));
    }

    #[test]
    fn only_cursor_and_always_differ_on_a_run_without_the_cursor() {
        // `cursor` 와 `always` 를 가르는 칸은 «커서가 없는 런» 하나다 — 이 칸이 같으면 두 정책이
        // 뒤바뀌어도 아무 시험도 안 운다(뮤테이션 «cursor/always 맞바꿈» 의 표적).
        assert!(!run_shaping(LigaturePolicy::Cursor, false, false).flat);
        assert!(run_shaping(LigaturePolicy::Always, false, false).flat);
        // `never` 와 `cursor` 를 가르는 칸은 «커서가 선 런» 이다.
        assert!(run_shaping(LigaturePolicy::Cursor, true, false).flat);
        assert!(!run_shaping(LigaturePolicy::Never, true, false).flat);
    }

    #[test]
    fn the_vocabulary_parses_and_unknown_falls_back_to_the_default() {
        assert_eq!(DISABLE_LIGATURES[0], "cursor", "기본은 오늘 동작(`cursor`)이다");
        for name in DISABLE_LIGATURES {
            assert_eq!(LigaturePolicy::parse(name).name(), *name);
        }
        assert_eq!(LigaturePolicy::parse(" always "), LigaturePolicy::Always);
        for bad in ["", "nevr", "on", "off", "true"] {
            assert_eq!(LigaturePolicy::parse(bad), LigaturePolicy::Cursor, "{bad:?}");
        }
    }

    #[test]
    fn the_config_file_line_reaches_the_policy() {
        for name in DISABLE_LIGATURES {
            let config = crate::Config::parse(&format!("set disable-ligatures {name}\n"));
            assert_eq!(config.disable_ligatures, *name);
        }
        // 안 적으면 기본 · 모르는 값은 버린다(기본으로 남는다 — `cursor-style` 과 같은 판정).
        assert_eq!(crate::Config::default().disable_ligatures, DISABLE_LIGATURES[0]);
        assert_eq!(crate::Config::parse("set disable-ligatures nevr\n").disable_ligatures, "cursor");
    }

    #[test]
    fn canonical_form_round_trips() {
        let got = parse("-calt, \"ss01\" on, cv05=2");
        assert_eq!(got.canonical(), "calt=0,ss01=1,cv05=2");
        assert_eq!(parse(&got.canonical()), Parsed { features: got.features.clone(), rejected: vec![] });
    }
}

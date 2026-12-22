//! GUI 세션 뷰에서 **판정이 있는 부분**만 시험한다.
//!
//! 이 크레이트에는 TUI 의 `TestScreen` 에 해당하는 것이 없다 — `Scene` 이 들고 있는
//! 것은 `glyph_key`(폰트별 id)라 글자로 되돌릴 수 없고, 테스트 델리게이트에서는 그마저
//! 가짜다. 그래서 "화면에 무엇이 보이나"는 사람이 본다(설계문서 §7 GUI 따라붙이기).
//!
//! 대신 **색 판정은 순수 함수로 빼 두었으므로** 여기서 전부 잡는다(사용자 결정
//! 2026-07-28: "로직은 밀고 뷰는 얇게"). 이 자리들은 눈으로 보기 가장 어려운 종류다 —
//! 팔레트 한 줄이 복붙으로 어긋나면 그 색만 조용히 틀리고, 반전이 안 풀리면 커서가
//! 사라진다.

use super::*;

fn style(fg: Option<CellColor>, bg: Option<CellColor>, reverse: bool) -> CellStyle {
    CellStyle {
        fg,
        bg,
        reverse,
        ..CellStyle::default()
    }
}

#[test]
fn reverse_swaps_foreground_and_background() {
    // 터미널에서 반전은 장식이 아니라 **신호**다(커서·선택). 안 풀면 그 신호가 사라진다.
    let red = CellColor::Named(NamedColor::Red);
    let blue = CellColor::Named(NamedColor::Blue);
    let (fg, bg) = colors(&style(Some(red), Some(blue), true));
    assert_eq!(fg, named(NamedColor::Blue));
    assert_eq!(bg, Some(named(NamedColor::Red)));
}

#[test]
fn reverse_without_a_background_still_paints_something() {
    // 배경이 없는 셀을 반전하면 전경이 배경이 되는데, 새 전경이 없으면 **글자가
    // 배경색으로 배경 위에** 그려져 사라진다. 캔버스 배경을 전경으로 쓴다.
    let (fg, bg) = colors(&style(Some(CellColor::Named(NamedColor::Green)), None, true));
    assert_eq!(fg, palette::BG, "반전한 글자가 안 보인다");
    assert_eq!(bg, Some(named(NamedColor::Green)));
}

#[test]
fn a_plain_cell_keeps_its_colors() {
    let (fg, bg) = colors(&style(Some(CellColor::Named(NamedColor::Cyan)), None, false));
    assert_eq!(fg, named(NamedColor::Cyan));
    assert_eq!(bg, None);
}

#[test]
fn a_cell_without_a_foreground_uses_the_default_not_black() {
    // 서버는 기본 전경을 안 싣는다(`fg: None`). 0 으로 떨어뜨리면 배경 위에 검은 글자가
    // 되어 화면 절반이 안 보인다.
    let (fg, _) = colors(&style(None, None, false));
    assert_eq!(fg, palette::FG);
}

#[test]
fn rgb_from_the_server_passes_through_untouched() {
    // 24비트 색을 팔레트로 접으면 사용자가 고른 색이 사라진다.
    let (fg, _) = colors(&style(
        Some(CellColor::Rgb {
            r: 1,
            g: 2,
            b: 3,
        }),
        None,
        false,
    ));
    assert_eq!(fg, ColorU { r: 1, g: 2, b: 3, a: 0xff });
}

#[test]
fn every_palette_entry_is_opaque() {
    // 알파가 0 이면 그 색만 **투명하게** 그려진다 — 화면에서는 "그 글자만 안 보인다"로
    // 나타나고, 색이 틀린 것보다 찾기 어렵다.
    for color in ALL_NAMED {
        assert_eq!(named(color).a, 0xff, "{color:?} 가 투명하다");
    }
}

/// ☠ **열여섯 이름은 열여섯 색이라야 한다** — 이 팔레트가 지켜야 하는 하드 계약.
///
/// # 왜 짝 목록을 없앴나 (pytmux-187)
///
/// 종전 이름은 `bright_variants_differ_from_their_base` 였고, 재는 짝을 **손으로 적은
/// 목록**으로 돌았다. 그 목록에 마젠타 한 줄이 **빠져 있었고**, 하필 `MAGENTA` 와
/// `BR_MAGENTA` 가 같은 값이었다 — 즉 오라클은 계속 초록이었는데 그 색만 안 재고
/// 있었다. 목록이 스스로 "일곱 짝만 잰다"고 말해 주지 않는 것이 이 부류의 전부다
/// (테스트 주석은 "16줄짜리 복붙 표라 한 줄이 어긋나기 쉽다"고 적어 놓고, 정작 그
/// 테스트가 같은 방식으로 한 줄을 흘렸다).
///
/// 그래서 짝짓기를 **없앴다**: 손으로 적을 목록이 없으면 거기서 한 줄이 샐 수 없다.
/// 전수(`ALL_NAMED`)를 훑어 값이 겹치는지만 물으면 짝이 같은 경우를 포함해 **더 많이**
/// 잡는다(예: `RED` 를 `BLUE` 자리에 복붙한 것도 여기서 운다). `ALL_NAMED` 자체가 한
/// 줄을 두 번 적어도 여기서 걸린다 — 같은 색이 두 번 나오기 때문이다.
///
/// # 여기서 재는 것은 "겹치면 안 된다" 하나다
///
/// 「밝은 쪽이 더 밝은가」는 옆의 `the_bright_half_of_every_pair_is_actually_brighter`
/// 가 따로 잰다 — 겹침과 뒤집힘은 **부류가 다른 결함**이고(하나는 두 SGR 이 한 색이 되는
/// 것, 하나는 강조가 뜻과 반대로 그려지는 것), 한 오라클에 얹으면 실패 메시지가 어느
/// 쪽인지 안 말한다.
///
/// ⚠ 이 문단에는 종전에 *"「밝은 쪽이 더 밝은가」는 배색 취향이라 안 잰다 · 지금
/// 팔레트도 `BR_CYAN`(#0db9d7)이 `CYAN`(#7dcfff)보다 어둡다"* 가 적혀 있었다. **둘 다
/// 지금은 거짓이다**: 그 유보는 2026-08-23 에 뒤집혔고(어느 표를 고르든 지켜져야 하는
/// 성질이다) 그 값들도 남아 있지 않다 — 팔레트는 xterm 표준으로 갈렸다(pytmux-187 ·
/// 사람의 결정 2026-08-24).
#[test]
fn the_sixteen_palette_names_are_sixteen_colors() {
    let mut seen: std::collections::BTreeMap<(u8, u8, u8, u8), NamedColor> =
        std::collections::BTreeMap::new();
    for color in ALL_NAMED {
        let c = named(color);
        if let Some(prev) = seen.insert((c.r, c.g, c.b, c.a), color) {
            panic!(
                "{prev:?} 와 {color:?} 가 같은 값(#{:02x}{:02x}{:02x})이다 — \
                 그 두 SGR 이 화면에서 한 색이 된다",
                c.r, c.g, c.b
            );
        }
    }
    assert_eq!(seen.len(), ALL_NAMED.len(), "전수를 다 훑지 않았다");
}

/// ☠ **이 열여섯은 xterm 표준 표다** — 배색 취향이 아니라 **사람이 고른 결정**이다
/// (pytmux-187 · 갈림길은 pytmux-391 · 2026-08-24).
///
/// # 왜 값을 못박나
///
/// 이 표를 고른 근거는 「xterm 의 기본 표와 **같다**」 한 줄뿐이다. 한 칸이라도 눈대중으로
/// 옮기면 그 근거가 통째로 사라지는데, 화면에서는 *"색이 좀 안 맞나?"* 정도로만 보여서
/// 아무 오라클도 안 운다 — 이 이슈가 정확히 그 부류로 넉 달을 갔다. 그래서 값 자체를
/// 여기 한 번 더 적어 **밖의 표와 대조 가능한 자리**를 만든다.
///
/// ⛔ **여기가 붉다고 이 목록을 「지금 코드에 맞춰」 고치지 마라.** 답은 둘 중 하나다:
/// ⑴ 팔레트가 표류했다 → **팔레트를 되돌린다** ⑵ 표를 바꾸기로 **사람이 다시 정했다**
/// → 그때는 이 목록과 `palette` 모듈 문서를 **같은 CL 에서** 옮긴다.
///
/// 밖의 근거: xterm 기본 리소스(`XTerm-col.ad` / `charproc.c`)와 X11 `rgb.txt` 의 색이름.
#[test]
fn the_sixteen_colors_are_the_xterm_standard_table() {
    // (SGR, 이름, xterm 리소스 = X11 색이름, 값)
    let table: [(u16, NamedColor, &str, (u8, u8, u8)); 16] = [
        (30, NamedColor::Black, "color0 = black", (0x00, 0x00, 0x00)),
        // ⚠ SGR 34 한 칸만 **어두운 바탕 보정을 거친 값**이다(pytmux-412 ⓐ3). 원본과
        //    규칙은 `the_dark_background_correction_is_the_rule_not_a_taste` 가 잰다.
        (31, NamedColor::Red, "color1 = red3", (0xcd, 0x00, 0x00)),
        (32, NamedColor::Green, "color2 = green3", (0x00, 0xcd, 0x00)),
        (33, NamedColor::Yellow, "color3 = yellow3", (0xcd, 0xcd, 0x00)),
        (34, NamedColor::Blue, "color4 = blue2 + 보정", (0x52, 0x52, 0xf3)),
        (35, NamedColor::Magenta, "color5 = magenta3", (0xcd, 0x00, 0xcd)),
        (36, NamedColor::Cyan, "color6 = cyan3", (0x00, 0xcd, 0xcd)),
        (37, NamedColor::White, "color7 = gray90", (0xe5, 0xe5, 0xe5)),
        (90, NamedColor::BrightBlack, "color8 = gray50", (0x7f, 0x7f, 0x7f)),
        (91, NamedColor::BrightRed, "color9 = red", (0xff, 0x00, 0x00)),
        (92, NamedColor::BrightGreen, "color10 = green", (0x00, 0xff, 0x00)),
        (93, NamedColor::BrightYellow, "color11 = yellow", (0xff, 0xff, 0x00)),
        (94, NamedColor::BrightBlue, "color12 = rgb:5c/5c/ff", (0x5c, 0x5c, 0xff)),
        (95, NamedColor::BrightMagenta, "color13 = magenta", (0xff, 0x00, 0xff)),
        (96, NamedColor::BrightCyan, "color14 = cyan", (0x00, 0xff, 0xff)),
        (97, NamedColor::BrightWhite, "color15 = white", (0xff, 0xff, 0xff)),
    ];
    for (sgr, color, xterm, (r, g, b)) in table {
        let got = named(color);
        assert_eq!(
            (got.r, got.g, got.b),
            (r, g, b),
            "SGR {sgr}({color:?})가 xterm `{xterm}`(#{r:02x}{g:02x}{b:02x}) 이 아니라 \
             #{:02x}{:02x}{:02x} 이다 — 표가 표류했으면 팔레트를 되돌리고, \
             사람이 표를 다시 정한 것이면 이 목록과 `palette` 문서를 같은 CL 에서 옮긴다",
            got.r,
            got.g,
            got.b
        );
    }
    // ⛔ 목록이 전수인가 — 한 줄을 지우면 위 루프는 조용히 통과한다.
    assert_eq!(table.len(), ALL_NAMED.len(), "표가 열여섯 칸을 다 안 적었다");
}

/// ⓐ3 의 **규칙**을 그대로 다시 계산해 팔레트와 맞춰 본다 (pytmux-412 · 사람의 결정
/// 2026-08-31).
///
/// ⛔ **값을 베껴 적는 시험이 아니다.** 위 표는 「지금 값이 이것이다」를 못박고, 이쪽은
/// 「그 값이 **규칙에서 나온다**」를 못박는다 — 둘 다 없으면 다음 사람은 두 칸이 왜
/// xterm 과 다른지 알 길이 없고, 「표류했나 정한 건가」를 못 가린다.
///
/// 규칙(모듈 문서 §어두운 바탕 보정과 **같은 것**):
///   ⑴ `BG` 대비가 3:1 미만인 칸만 손댄다
///   ⑵ **3.1:1**(= 기준선 3.0 + 여유 0.1)을 넘기는 가장 작은 `t`(0.01 단위)로 흰색 쪽에
///      섞는다 — `c' = c + (255-c)·t`. 여유를 두는 이유는 모듈 문서에 있다(3.0 에 딱
///      맞추면 부동소수 한 톨로 값이 갈린다 — 실측으로 파이썬과 러스트가 갈렸다).
///   ⑶ 밝은 짝이 **1.05배 이상 밝아야** 한다. ⛔ 그 휘도는
///      [`the_bright_half_of_every_pair_is_actually_brighter`] 가 쓰는 것과 **같은 식**
///      (감마 인코딩 값 그대로)이라야 한다 — 한 물음을 두 술어로 물으면 이 규칙이
///      통과시킨 값을 저쪽 오라클이 떨어뜨린다(실제로 그렇게 한 번 붉었다).
///   ⑷ ⑵·⑶ 을 함께 못 지키는 칸은 **xterm 값 그대로** 둔다 — 못 고치는 것도 결과다.
#[test]
fn the_dark_background_correction_is_the_rule_not_a_taste() {
    fn channel(v: u8) -> f64 {
        let c = v as f64 / 255.0;
        if c <= 0.03928 { c / 12.92 } else { ((c + 0.055) / 1.055).powf(2.4) }
    }
    /// 대비를 재는 휘도(WCAG — 선형화한다).
    fn wcag(c: ColorU) -> f64 {
        0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b)
    }
    fn contrast(a: ColorU, b: ColorU) -> f64 {
        let (x, y) = (wcag(a), wcag(b));
        let (hi, lo) = if x > y { (x, y) } else { (y, x) };
        (hi + 0.05) / (lo + 0.05)
    }
    fn lighten(c: ColorU, t: f64) -> ColorU {
        let f = |v: u8| (v as f64 + (255.0 - v as f64) * t).round().min(255.0) as u8;
        ColorU { r: f(c.r), g: f(c.g), b: f(c.b), a: 0xff }
    }
    fn rgb(r: u8, g: u8, b: u8) -> ColorU {
        ColorU { r, g, b, a: 0xff }
    }

    // xterm 원본(밝은 바탕용) — 어두운 절반의 유채색 여섯.
    let source: [(&str, NamedColor, ColorU, ColorU); 6] = [
        ("31/91", NamedColor::Red, rgb(0xcd, 0x00, 0x00), named(NamedColor::BrightRed)),
        ("32/92", NamedColor::Green, rgb(0x00, 0xcd, 0x00), named(NamedColor::BrightGreen)),
        ("33/93", NamedColor::Yellow, rgb(0xcd, 0xcd, 0x00), named(NamedColor::BrightYellow)),
        ("34/94", NamedColor::Blue, rgb(0x00, 0x00, 0xee), named(NamedColor::BrightBlue)),
        ("35/95", NamedColor::Magenta, rgb(0xcd, 0x00, 0xcd), named(NamedColor::BrightMagenta)),
        ("36/96", NamedColor::Cyan, rgb(0x00, 0xcd, 0xcd), named(NamedColor::BrightCyan)),
    ];
    let bg = crate::theme::BG;
    let mut touched = 0usize;
    for (pair, name, xterm, bright) in source {
        let want = if contrast(xterm, bg) >= 3.0 {
            xterm // ⑴ 이미 읽힌다 — 한 톨도 안 옮긴다
        } else {
            // ⑶ 의 휘도는 **짝 오라클과 같은 식**이다 — `luminance` 는 이 파일의 그것을
            //    그대로 쓴다(감마 인코딩 값 · 선형화하지 않는다).
            match (0..=100)
                .map(|i| lighten(xterm, i as f64 / 100.0))
                .find(|&c| {
                    contrast(c, bg) >= 3.1
                        && luminance(bright) as f64 >= luminance(c) as f64 * 1.05
                }) {
                Some(c) => {
                    touched += 1;
                    c
                }
                // ⑷ 못 고치는 칸 — xterm 값 그대로. SGR 31 이 그것이다(짝이 순수
                //    `#ff0000` 이라 조금만 밝혀도 31 이 91 을 앞지른다).
                None => xterm,
            }
        };
        let got = named(name);
        assert_eq!(
            (got.r, got.g, got.b),
            (want.r, want.g, want.b),
            "SGR {pair} 의 어두운 칸이 규칙의 값이 아니다 — 규칙이 내는 값은 \
             #{:02x}{:02x}{:02x}({:.2}:1)인데 팔레트는 #{:02x}{:02x}{:02x}({:.2}:1)이다",
            want.r, want.g, want.b, contrast(want, bg),
            got.r, got.g, got.b, contrast(got, bg),
        );
    }
    // ⛔ **규칙이 아무것도 안 하게 되면 이 시험은 장식이다** — 임계값이나 바탕이 움직여
    //    손댈 칸이 없어졌으면 그것은 조용한 통과가 아니라 **말해야 할 사건**이다.
    assert_eq!(touched, 1, "보정이 닿는 칸 수가 하나가 아니다 — 바탕이나 임계가 움직였다");
}

// ── 블록 구역(P4) ────────────────────────────────────────────────────────────

/// 부류 전수. `block_color` 의 match 가 컴파일로 누락을 막지만, 아래 테스트가 실제로
/// 전부를 훑으려면 목록이 필요하다.
const ALL_TONES: [Tone; 6] = [
    Tone::Ok,
    Tone::Failed,
    Tone::Unknown,
    Tone::Running,
    Tone::Idle,
    Tone::Turn,
];

#[test]
fn a_claude_turn_is_not_painted_like_a_verdict() {
    // 턴은 성패 축 밖이다(pytmux-21). 성공·실패·"코드 모름" 중 어느 것과도 같은 색이면
    // 요약 판에서 대화가 판정처럼 읽힌다 — 특히 노랑(`??`)과 겹치면 "뭔가 잘못됐다"다.
    let turn = SessionView::block_color(Tone::Turn);
    for verdict in [Tone::Ok, Tone::Failed, Tone::Unknown] {
        assert_ne!(turn, SessionView::block_color(verdict), "{verdict:?} 와 같은 색이다");
    }
}

#[test]
fn an_unknown_exit_code_is_not_painted_like_success() {
    // ★ 이 뷰에서 가장 비싼 오해다. 서버가 종료코드를 못 받은 블록을 초록으로 칠하면
    // 사용자는 "끝났고 잘됐다"로 읽는다. 실패로 칠하는 것도 같은 종류의 거짓말이라
    // **둘 다와 달라야** 한다.
    let unknown = SessionView::block_color(Tone::Unknown);
    assert_ne!(unknown, SessionView::block_color(Tone::Ok));
    assert_ne!(unknown, SessionView::block_color(Tone::Failed));
}

#[test]
fn success_and_failure_never_share_a_color() {
    assert_ne!(
        SessionView::block_color(Tone::Ok),
        SessionView::block_color(Tone::Failed),
        "성공과 실패가 같은 색이면 블록 구역이 아무 말도 안 하는 것과 같다"
    );
}

#[test]
fn a_running_block_looks_different_from_a_finished_one() {
    // 진행 중을 끝난 것과 같이 칠하면 "왜 안 끝나지"를 화면에서 알 수 없다.
    for done in [Tone::Ok, Tone::Failed, Tone::Unknown] {
        assert_ne!(
            SessionView::block_color(Tone::Running),
            SessionView::block_color(done),
            "{done:?} 와 진행 중이 같은 색이다"
        );
    }
}

fn block(command: &str, cwd: Option<&str>) -> Block {
    Block {
        command: command.to_owned(),
        state: proto::blocks::BlockState::Done,
        exit: Some(0),
        cwd: cwd.map(str::to_owned),
        start_row: 0,
        end_row: None,
        turn: Default::default(),
    }
}

#[test]
fn a_block_line_stays_inside_the_width_budget() {
    // ★ 실측 결함(2026-07-28): GUI 의 Text 는 TUI 와 달리 안 잘려서, 긴 명령 줄이
    // **창 밖으로 흘러나갔다**. 표식(4칸) + 명령 + 공백 + cwd 가 예산 안이라야 한다.
    let long = "x".repeat(300);
    let b = block(&long, Some(&"/very/long/path".repeat(20)));
    let (cmd, cwd) = SessionView::block_parts(&b, 80);
    let used = 4 + footer::width(&cmd) + cwd.as_deref().map_or(0, |c| 1 + footer::width(c));
    assert!(used <= 80, "{used} 칸을 썼다(예산 80)");
}

#[test]
fn a_cramped_line_drops_the_cwd_instead_of_halving_both() {
    // 둘을 똑같이 잘라 반쪽씩 남기면 어느 쪽도 못 읽는 줄이 된다. 명령이 주인공이다.
    let b = block("cargo build --release --workspace", Some("/home/u/proj"));
    let (cmd, cwd) = SessionView::block_parts(&b, 30);
    assert!(cwd.is_none(), "자리가 없으면 cwd 를 뺀다: {cwd:?}");
    assert!(!cmd.is_empty(), "명령까지 사라지면 그 줄은 아무 말도 안 한다");
}

#[test]
fn a_roomy_line_keeps_both() {
    let b = block("ls", Some("/tmp"));
    let (cmd, cwd) = SessionView::block_parts(&b, 80);
    assert_eq!(cmd, "ls");
    assert_eq!(cwd.as_deref(), Some("/tmp"), "자리가 넉넉하면 안 자른다");
}

#[test]
fn an_empty_command_still_says_something() {
    // 빈 문자열을 그리면 그 줄은 표식만 남아 자리만 차지한다.
    let (cmd, _) = SessionView::block_parts(&block("", None), 80);
    assert_eq!(cmd, "(명령 미상)");
}

// ── 입력(P7) ─────────────────────────────────────────────────────────────────
//
// 뷰를 통째로 만들 수는 없다(창·글꼴이 필요하다). 그래서 **판정이 있는 부분**만 순수
// 함수로 빼 두고 여기서 잡는다 — 키 이름 해석이 그것이다. 나머지(모드 전이·바이트
// 인코딩)는 core 의 오라클이 이미 덮고, GUI 는 그 core 를 부르기만 한다.

fn ks(key: &str, ctrl: bool, alt: bool, shift: bool) -> warpui::keymap::Keystroke {
    warpui::keymap::Keystroke {
        ctrl,
        alt,
        shift,
        cmd: false,
        meta: false,
        key: key.to_owned(),
    }
}

/// 맥의 `Cmd`(또는 윈도·리눅스의 `Super`)를 쥔 조합. 정본의 `super+v` 짝이다.
///
/// `ks` 에 인자를 둘 더 붙이지 않는 이유: 그 함수를 부르는 자리가 이미 여럿이고, 거기
/// 전부에 `false, false` 를 더하면 **읽는 사람이 무엇이 참인지 못 본다.**
fn ks_cmd(key: &str, cmd: bool, meta: bool, shift: bool) -> warpui::keymap::Keystroke {
    warpui::keymap::Keystroke {
        ctrl: false,
        alt: false,
        shift,
        cmd,
        meta,
        key: key.to_owned(),
    }
}

#[test]
fn the_gui_reads_key_names_with_the_same_table_as_the_tui() {
    // ★ 이름 표가 갈리면 **한쪽 클라에서만 안 먹는 키**가 생기고, 그 증상은 조용하다
    // (누르면 아무 일도 안 난다). 이름은 core 가 정하고 GUI 는 부르기만 한다.
    use base::keys::Key;
    let cases = [
        ("enter", Key::Enter),
        ("escape", Key::Escape),
        ("pageup", Key::PageUp),
        ("f5", Key::Function(5)),
        ("a", Key::Char('a')),
    ];
    for (name, want) in cases {
        let got = SessionView::key_from_keystroke(&ks(name, false, false, false));
        assert_eq!(got.map(|(k, _)| k), Some(want), "이름 '{name}'");
    }
}

#[test]
fn a_bare_tab_and_a_shifted_tab_are_different_keys() {
    // 둘이 같으면 역방향 탭 이동이 통째로 사라진다.
    use base::keys::Key;
    let plain = SessionView::key_from_keystroke(&ks("tab", false, false, false));
    let shifted = SessionView::key_from_keystroke(&ks("tab", false, false, true));
    assert_eq!(plain.map(|(k, _)| k), Some(Key::Tab));
    assert_eq!(shifted.map(|(k, _)| k), Some(Key::BackTab));
}

#[test]
fn meta_and_cmd_are_treated_as_alt() {
    // 단말은 이 셋을 구분해 주지 않는다 — 셋 다 ESC 접두로 나간다(TUI 와 같은 규칙).
    for (ctrl, alt, want_alt) in [(false, true, true), (false, false, false)] {
        let mods = SessionView::key_from_keystroke(&ks("a", ctrl, alt, false)).unwrap().1;
        assert_eq!(mods.alt, want_alt);
    }
    let mut k = ks("a", false, false, false);
    k.cmd = true;
    assert!(SessionView::key_from_keystroke(&k).unwrap().1.alt, "cmd 가 alt 로 안 갔다");
    let mut k = ks("a", false, false, false);
    k.meta = true;
    assert!(SessionView::key_from_keystroke(&k).unwrap().1.alt, "meta 가 alt 로 안 갔다");
}

#[test]
fn ctrl_survives_the_conversion() {
    // Ctrl 이 떨어지면 Ctrl+C 가 그냥 `c` 가 되어 **인터럽트가 안 간다**.
    let mods = SessionView::key_from_keystroke(&ks("c", true, false, false)).unwrap().1;
    assert!(mods.ctrl);
}

// ── 창에 맞춘 격자(슬라이스 12) ──────────────────────────────────────────────
//
// ★ 종전 GUI 는 붙을 때 80×24 를 알리고 그걸로 끝이었다 — 창을 키워도 캔버스가 안 자라고
// (나머지는 빈 배경), 줄이면 화면이 창 밖으로 넘쳤다. 아래가 그 자리를 지킨다.

#[test]
fn the_grid_fills_the_window_minus_the_chrome() {
    // 자리표: 원점 (16, 48) · 칸 8×16. 창 816×848 · 아래 구역 없음.
    // 가로 = (816 - 16 - 8)/8 = 99 · 세로 = (848 - 48 - 8)/16 = 49.5 → 49
    let got = SessionView::grid_for(probe_at(16., 48., 8., 16.), 816., 848., 0.);
    assert_eq!(got, Some((99, 49)));
}

#[test]
fn the_summary_area_takes_its_rows_out_of_the_canvas() {
    // ★ 재는 것은 **아래 구역의 높이**이지 창 바닥까지의 거리가 아니다. 후자로 재면 그
    // 아래 빈 자리까지 크롬으로 세어 캔버스가 프레임마다 줄어든다(실측: 10줄 → 3줄).
    // 세로 = (848 - 48 - 248 - 8)/16 = 34
    let got = SessionView::grid_for(probe_at(16., 48., 8., 16.), 816., 848., 248.);
    assert_eq!(got, Some((99, 34)));
}

#[test]
fn a_window_too_small_for_one_cell_is_not_reported() {
    // 알리면 서버가 최소 크기로 클램프해 되돌려 주고, 그 프레임이 매번 다시 온다.
    assert_eq!(SessionView::grid_for(probe_at(16., 48., 8., 16.), 20., 848., 0.), None);
    assert_eq!(SessionView::grid_for(probe_at(16., 48., 8., 16.), 816., 50., 0.), None);
}

#[test]
fn a_degenerate_probe_reports_nothing_instead_of_dividing_by_zero() {
    assert_eq!(SessionView::grid_for(probe_at(0., 0., 0., 16.), 800., 800., 0.), None);
    assert_eq!(SessionView::grid_for(probe_at(0., 0., 8., f32::NAN), 800., 800., 0.), None);
}

#[test]
fn the_grid_never_rounds_up() {
    // ★ 한 줄 남는 것은 빈 줄 하나지만, 한 줄 넘치면 아래 구역이 창 밖으로 밀려
    // **블록·복사 알림이 통째로 안 보인다**. 0.9칸이 남아도 안 올린다.
    let got = SessionView::grid_for(probe_at(0., 0., 10., 10.), 108., 108., 0.);
    assert_eq!(got, Some((10, 10)), "{got:?} — 남는 자리를 한 칸으로 올렸다");
}

fn probe_at(x: f32, y: f32, w: f32, h: f32) -> RectF {
    RectF::new(vec2f(x, y), vec2f(w, h))
}

// ── 입력기(IME) 확정 글자 — 슬라이스 11 ──────────────────────────────────────

#[test]
fn a_committed_string_reaches_the_pane() {
    // 한글은 자판 한 번이 글자 하나가 아니다. 조합 결과는 키가 아니라 문자열로 온다.
    assert_eq!(SessionView::typed_target(InputMode::Normal, false, false, "한글"), TypedTo::Pane);
}

#[test]
fn nothing_is_typed_while_the_user_is_talking_to_pytmux() {
    // 명령 모드에서 확정된 글자는 명령이 아니다. 패널로 흘리면 사용자가 pytmux 에게
    // 말하는 중에 셸에 글자가 찍힌다. **판이 없을 때** 이야기다(아래 ⓜ2 참조).
    for mode in [InputMode::Command, InputMode::Scroll] {
        assert_eq!(SessionView::typed_target(mode, false, false, "한글"), TypedTo::Drop, "{mode:?}");
    }
}

#[test]
fn an_empty_commit_sends_nothing() {
    // 입력기는 조합을 취소할 때 빈 확정을 보낸다. 그걸 그대로 보내면 빈 입력 프레임이
    // 매번 서버로 나간다.
    assert_eq!(SessionView::typed_target(InputMode::Normal, false, false, ""), TypedTo::Drop);
    assert_eq!(SessionView::typed_target(InputMode::Command, true, false, ""), TypedTo::Drop);
}

#[test]
fn a_committed_string_reaches_the_open_panel() {
    // ★ **제보 그대로**(§10-21ⓜ2): `esc` `:` 에서 한글을 못 쳤다. 판이 열려 있으면
    //   확정된 글자는 **그 판의 것**이다 — 종전에는 모드만 보고 버렸다.
    assert_eq!(SessionView::typed_target(InputMode::Command, true, false, "한글"), TypedTo::Screen);
    // 평소 모드에서 판이 열려 있는 경우(작성창 등)도 판이 먼저다.
    assert_eq!(SessionView::typed_target(InputMode::Normal, true, false, "한글"), TypedTo::Screen);
}

#[test]
fn korean_typed_into_the_palette_lands_in_the_filter_as_qwerty() {
    // 순수 판정만 재면 배선이 빠져도 통과한다 — **실제로 필터에 쌓이는지**를 본다.
    //
    // ⚠ 종전엔 확정 글자가 배선은 타되 **변환 없이 그대로** 쌓였다(`typed() == "한글"`) —
    // IME 를 켠 채 영문 명령을 치면 자모가 그대로 필터에 들어가 검색이 안 됐다
    // (pytmux-176). 이제 `press_palette` 가 정본 `hangul_to_qwerty` 와 동치인 변환을
    // 거친다 — "한글" 은 두벌식으로 h-a-n-g-e-u-l 자리라 "gksrmf" 가 된다.
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Char(':'), Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Commands), "팔레트가 안 열렸다");
    assert!(view.handle_typed("한글"), "확정 글자를 아무도 안 받았다");
    assert_eq!(view.screens.typed(), "gksrmf", "한글 자모가 QWERTY 로 안 돌아왔다");
}

#[test]
fn korean_typed_in_command_mode_without_a_panel_still_goes_nowhere() {
    // 반대쪽도 지킨다 — 판이 없으면 종전 그대로다(셸에 글자가 찍히면 안 된다).
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.screens.top(), None, "판이 없어야 한다");
    assert!(!view.handle_typed("한글"), "esc 모드에서 글자가 새 나갔다");
}

// ── 마우스 패스스루(슬라이스 10) ─────────────────────────────────────────────
//
// Shift+드래그만 앱에게 넘어간다. 이 판정이 **넓으면** 사용자의 복사 드래그가 앱으로 새고,
// **좁으면** 마우스 1급 앱(p4v-tui 의 스플리터 등) 안에서 드래그를 아예 못 한다.

/// 왼쪽 패널만 마우스 추적을 켠 상태. 오른쪽은 안 켰다.
fn tracking_state() -> SessionState {
    let mut state = SessionState::new();
    let msg = serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "active": true, "mouse": 1},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 24},
        ]
    });
    state.apply(serde_json::from_value(msg).unwrap());
    state
}

#[test]
fn shift_drag_over_a_mouse_app_goes_to_the_app() {
    let state = tracking_state();
    assert!(SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), true, base::config::DragCopy::On));
}

#[test]
fn a_plain_drag_is_a_selection_even_over_a_mouse_app() {
    // ★ 평드래그를 앱에게 넘기면 **화면의 글자를 꺼낼 방법이 사라진다** — 이 클라에는
    // 마우스 캡처를 대신 풀어 줄 바깥 터미널이 없다.
    let state = tracking_state();
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), false, base::config::DragCopy::On));
}

#[test]
fn a_plain_click_reaches_the_app_even_though_a_plain_drag_does_not() {
    // ★ pytmux-19. 클릭은 드래그가 아니다 — 복사와 다투지 않으므로 Shift 를 요구할
    //   이유가 없다. 이 자리를 비워 뒀더니 패널 안 앱의 **버튼·링크가 통째로 죽었다**
    //   (제보는 Claude 프롬프트 바였지만 구멍은 그보다 넓었다).
    let state = tracking_state();
    assert!(SessionView::click_goes_to_app(&state, InputMode::Normal, (10, 5)));
    // 드래그 쪽 판정은 안 넓어졌다 — 평드래그는 여전히 복사다.
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), false, base::config::DragCopy::On));
}

#[test]
fn a_click_where_no_app_wants_the_mouse_stays_ours() {
    // 안 켠 앱에 리포트를 보내면 그 바이트가 프롬프트에 **글자로 찍힌다**.
    let state = tracking_state();
    assert!(!SessionView::click_goes_to_app(&state, InputMode::Normal, (60, 5)));
    for mode in [InputMode::Command, InputMode::Scroll] {
        assert!(
            !SessionView::click_goes_to_app(&state, mode, (10, 5)),
            "{mode:?} 에서 넘어갔다 — 사용자가 pytmux 에게 말하는 중이다"
        );
    }
}

#[test]
fn turning_off_drag_copy_hands_the_plain_press_to_the_app() {
    // `mouse-drag-copy off` 는 "복사를 포기하고 앱에게 다 준다"는 뜻이다(정본과 같다).
    let state = tracking_state();
    assert!(SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), false, base::config::DragCopy::Off));
}

#[test]
fn drag_copy_shift_swaps_the_plain_drag_and_the_shift_drag() {
    // `mouse-drag-copy shift`(pytmux-422 · 사람의 결정 2026-08-31) — 평드래그를 pytmux 가
    // 가져가는 규칙은 **claude 에 선택 기능이 없던 때** 세운 것이라, 제 선택과 auto-copy 를
    // 가진 fullscreen 앱을 쓰려면 평드래그가 그 앱에 닿아야 한다. 그 대신 복사는 Shift 다.
    use base::config::DragCopy;
    let state = tracking_state();
    assert!(
        SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), false, DragCopy::Shift),
        "평드래그가 마우스 앱에게 안 갔다"
    );
    assert!(
        !SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), true, DragCopy::Shift),
        "Shift 는 pytmux 선택이어야 한다"
    );
    // ★ **마우스를 안 켠 패널에서는 평드래그가 여전히 우리 것**이다(조건 2가 잡는다) —
    // 넘길 앱이 없는데 드래그를 버리면 그 패널에서 복사할 길이 사라진다.
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (60, 5), false, DragCopy::Shift));
    // 그리고 `shift` 는 **복사를 끄지 않는다** — 그 값이 바꾼 것은 어느 드래그가
    // 선택이 되나이지 복사 여부가 아니다(`handle_mouse_up` 의 관문).
    assert!(DragCopy::Shift.copies() && DragCopy::On.copies() && !DragCopy::Off.copies());
}

#[test]
fn nothing_is_forwarded_while_the_user_is_talking_to_pytmux() {
    // 명령·스크롤 모드에서 마우스만 앱으로 새면 모드가 반쪽이 된다.
    let state = tracking_state();
    for mode in [InputMode::Command, InputMode::Scroll] {
        assert!(
            !SessionView::press_goes_to_app(&state, mode, (10, 5), true, base::config::DragCopy::On),
            "{mode:?} 에서 넘어갔다"
        );
    }
}

#[test]
fn an_app_that_never_asked_for_the_mouse_gets_nothing() {
    // 안 켠 앱에 리포트를 보내면 그 바이트가 프롬프트에 **글자로 찍힌다**.
    let state = tracking_state();
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (60, 5), true, base::config::DragCopy::On));
    // 캔버스 밖도 마찬가지다.
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 99), true, base::config::DragCopy::On));
}

/// 뒤 패널이 추적을 켠 채, 추적을 켠 앱이 든 팝업이 떠 있는 판(popup.mouse).
fn popup_tracking_state() -> SessionState {
    let mut state = SessionState::new();
    let msg = serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "active": true,
                   "mouse": 1, "mouse_sgr": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8,
                  "mouse": 2, "mouse_sgr": true}
    });
    state.apply(serde_json::from_value(msg).unwrap());
    state
}

#[test]
fn a_shift_press_inside_the_popup_goes_to_the_popup_app() {
    // 서버가 popup.mouse 를 광고하면 GUI 판정도 팝업 안 앱을 대상으로 잡는다.
    let state = popup_tracking_state();
    assert!(SessionView::press_goes_to_app(&state, InputMode::Normal, (12, 7), true, base::config::DragCopy::On));
    // 테두리와 팝업 밖(뒤 패널이 추적 중이어도)은 아니다 — 모달 규칙.
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (10, 5), true, base::config::DragCopy::On));
    assert!(!SessionView::press_goes_to_app(&state, InputMode::Normal, (60, 20), true, base::config::DragCopy::On));
}

// ── 붙여넣기 조합(슬라이스 9 · pytmux-364) ──────────────────────────────────
//
// 이 판정이 틀리면 **아무 소리 없이** 어긋난다: 좁으면 붙여넣기가 안 되고, 넓으면 패널
// 안 프로그램의 키가 사라진다.
//
// ★ **2026-08-23 에 넓혔다.** 종전 오라클은 「`Ctrl+V` 는 붙여넣기가 **아니다**」를 단언해
//   두었고(`plain_ctrl_v_belongs_to_the_program_in_the_pane`), 그래서 이 갈림은 **기계로는
//   절대 안 잡히는** 상태였다 — 게이트가 결함을 「맞다」고 고정하고 있었다. 뒤집는 이유는
//   그 관찰(0x16 은 패널의 바이트다)이 틀려서가 아니라, **정본이 이미 그 값을 치르기로**
//   정해 두었기 때문이다(`clientio.py` 가 `ctrl+v`/`super+v` 를 크롬 키로 잡는다).

#[test]
fn plain_ctrl_v_asks_for_a_paste_just_like_the_canon() {
    // 제보(pytmux-364)가 짚은 그 손버릇이다 — 정본에서는 이것이 붙는다.
    assert!(SessionView::is_paste_chord(&ks("v", true, false, false)));
    assert!(SessionView::is_paste_chord(&ks("V", true, false, false)), "대문자로 와도 같은 키다");
}

#[test]
fn ctrl_shift_v_still_asks_for_a_paste() {
    // 터미널 에뮬레이터 관례 — 이미 손에 익은 사람이 있어 별칭으로 남긴다.
    assert!(SessionView::is_paste_chord(&ks("v", true, false, true)));
    assert!(SessionView::is_paste_chord(&ks("V", true, false, true)), "대문자로 와도 같은 키다");
}

#[test]
fn cmd_v_asks_for_a_paste_so_the_mac_has_an_entrance_at_all() {
    // ⛔ 맥에서는 `Ctrl+Shift+V` 가 관례가 아니다 — 이것이 없으면 그 상자에는 입구가
    //    **하나도 없다**(정본은 `super+v` 로 받는다).
    assert!(SessionView::is_paste_chord(&ks_cmd("v", true, false, false)));
    // 이 백엔드는 맥의 `Cmd` 와 윈도·리눅스의 `Super` 를 갈라 준다. 정본은 둘을 한
    // 이름(`super+v`)으로 부르므로 여기서도 둘 다 같은 입구다.
    assert!(SessionView::is_paste_chord(&ks_cmd("v", false, true, false)));
    assert!(SessionView::is_paste_chord(&ks_cmd("V", true, false, true)), "Cmd+Shift+V 도 같다");
}

#[test]
fn a_paste_is_one_family_or_the_other_and_never_another_key() {
    assert!(!SessionView::is_paste_chord(&ks("v", false, false, true)), "Shift+V 는 대문자 V 다");
    assert!(!SessionView::is_paste_chord(&ks("c", true, false, true)), "Ctrl+Shift+C 는 다른 키다");
    assert!(!SessionView::is_paste_chord(&ks("v", false, false, false)), "맨 V 는 글자다");
    // Alt 가 섞이면 다른 조합이다 — 넓게 잡으면 그 조합이 통째로 사라진다.
    assert!(!SessionView::is_paste_chord(&ks("v", true, true, true)));
    // `Ctrl` 과 `Cmd` 를 함께 쥔 것은 어느 계열도 아닌 제3의 조합이다.
    let mut both = ks("v", true, false, false);
    both.cmd = true;
    assert!(!SessionView::is_paste_chord(&both));
}

// ── 클립보드 붙여넣기 — 글자와 **그림**(pytmux-159·363) ─────────────────────────
//
// ⛔ **여기 오라클이 없어서 기능이 한 revision 만에 조용히 사라졌다.** CL 71659 가 그림
//    분기를 넣어 pytmux-159 를 닫았는데, 바로 다음 revision(CL 71667 — 설명은 테두리
//    얘기뿐이다)에 그 코드가 통째로 없다. 낡은 트리로 덮어쓴 사고이고, **아무도 몰랐다**
//    (그 CL 은 `cargo check` 로만 확인했다). 패리티 래칫은 그동안 계속 `Done` 이라고
//    말하고 있었다.

/// 클립보드 한 장을 짓는다. 창 계층이 주는 모양 그대로다(`ClipboardContent`).
fn clipboard(text: &str, images: Vec<(&[u8], &str)>) -> warpui_core::clipboard::ClipboardContent {
    warpui_core::clipboard::ClipboardContent {
        plain_text: text.to_owned(),
        images: (!images.is_empty()).then(|| {
            images
                .into_iter()
                .map(|(data, mime)| warpui_core::clipboard::ImageData {
                    data: data.to_vec(),
                    mime_type: mime.to_owned(),
                    filename: None,
                })
                .collect()
        }),
        ..Default::default()
    }
}

/// 붙여넣기 한 장을 먹이고 **서버로 나간 것**과 **화면에 남은 말**을 돌려준다.
fn paste_outcome(content: warpui_core::clipboard::ClipboardContent) -> (Vec<Outgoing>, Vec<String>) {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.paste_clipboard_for_test(content);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let said = view
        .state_for_test()
        .notices()
        .map(|n| n.text.clone())
        .collect();
    (out, said)
}

#[test]
fn clipboard_text_goes_to_the_pane_as_a_paste() {
    let (out, _) = paste_outcome(clipboard("hello", vec![]));
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { text }) if text == "hello")),
        "글자가 `paste` 로 안 나갔다: {out:?}"
    );
}

#[test]
fn a_clipboard_image_is_pasted_as_the_path_of_a_temp_file() {
    // ★ pytmux-159 의 본체. 정본이 정한 계약이다 — PTY 너머로 비트맵이 못 가서 파일로
    //   떨구고 **경로**를 붙인다(Claude Code CLI 등이 그 경로를 첨부 이미지로 읽는다).
    let (out, said) = paste_outcome(clipboard("", vec![(b"fake-png-bytes", "image/png")]));
    let pasted = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::Paste { text }) => Some(text.clone()),
        _ => None,
    });
    let Some(path) = pasted else {
        panic!("그림이 `paste` 로 안 나갔다: {out:?}");
    };
    assert!(path.ends_with(".png"), "붙여넣은 것이 그림 경로가 아니다: {path}");
    // ⛔ **파일이 실제로 있어야 한다.** 경로만 그럴듯하고 파일이 없으면 앱이 빈손을 쥐고,
    //    증상은 "붙여넣기가 안 된다"가 아니라 "그림이 안 열린다"로 어긋난다.
    assert_eq!(
        std::fs::read(&path).expect("붙여넣은 경로에 파일이 없다"),
        b"fake-png-bytes"
    );
    let _ = std::fs::remove_file(&path);
    // 무슨 일이 났는지 **말한다** — 경로 하나가 프롬프트에 튀어나오는 것은 설명이 없으면
    // 사용자에게 결함으로 읽힌다.
    assert!(said.iter().any(|m| m.contains("이미지")), "그림을 붙였다고 말하지 않았다: {said:?}");
}

#[test]
fn text_wins_over_an_image_when_the_clipboard_carries_both() {
    // HTML 을 복사하면 창 계층이 글자와 그림을 **둘 다** 싣는다. 그때 기대되는 것은
    // 글자이고, 정본도 글자를 먼저 본다.
    let (out, _) = paste_outcome(clipboard("hello", vec![(b"fake-png-bytes", "image/png")]));
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { text }) if text == "hello")),
        "글자가 있는데 그림을 붙였다: {out:?}"
    );
}

#[test]
fn an_image_we_cannot_save_falls_back_to_alt_v_like_the_canon() {
    // 모르는 형식은 파일로 못 떨군다(`clip::save_image`). 그때 정본은 **안쪽 앱이 공유
    // 클립보드를 스스로 읽게** `Alt+V`(= ESC v)를 보낸다 — 여기도 같아야 한다.
    let (out, said) = paste_outcome(clipboard("", vec![(b"fake-bmp-bytes", "image/bmp")]));
    assert!(
        out.contains(&Outgoing::Input(vec![0x1b, b'v'])),
        "폴백 Alt+V 가 안 나갔다: {out:?}"
    );
    assert!(!said.is_empty(), "폴백을 말없이 했다");
}

#[test]
fn an_empty_clipboard_says_so_instead_of_doing_nothing() {
    // ⛔ 제보(pytmux-364)의 핵심이 **무동작**이었다 — 클립보드가 빈 건지 클라가 못 받은
    //    건지 서버가 안 넣은 건지 사용자가 가를 수 없었다. 말없이 끝나는 팔은 없다.
    let (out, said) = paste_outcome(clipboard("", vec![]));
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { .. }))),
        "빈 클립보드로 무언가를 붙였다: {out:?}"
    );
    assert!(
        said.iter().any(|m| m.contains("클립보드")),
        "빈 클립보드인데 아무 말도 안 했다: {said:?}"
    );
}

#[test]
fn an_image_on_a_remote_tab_never_pastes_a_local_path_straight_away() {
    // ★ 파일은 **이 상자**에 생긴다. 원격 셸에 그 경로는 없다 — 그대로 붙이면 저쪽 앱이
    //   "그런 파일 없음"이라 말하고, 증상은 "붙여넣기가 깨졌다"로 어긋난다. 정본은 `scp`
    //   로 먼저 옮긴다(`_do_paste_clipboard`).
    //
    // 여기서 재는 것은 **즉시 붙이지 않는다**는 것이다: `scp` 는 상한이 30초라 스레드로
    // 나가고, 붙이는 것은 그 결과가 온 뒤다. 진짜 `scp` 를 부르는 자리는 이 오라클 밖이고
    // (`clip::scp_to_remote` 가 호스트 검증을 따로 잰다), 없는 호스트라 실패로 끝난다.
    let (mut view, tx, sent) = harness();
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "⇄box:원격", "remote": true, "active": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(status))).unwrap();
    view.pump_headless();
    assert_eq!(
        view.state_for_test().active_remote_host(),
        Some("box"),
        "하네스가 원격 탭을 안 세웠다 — 아래 단언이 공허하게 통과한다"
    );

    view.paste_clipboard_for_test(clipboard("", vec![(b"fake-png-bytes", "image/png")]));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { .. }))),
        "원격 탭인데 옮기기도 전에 경로를 붙였다: {out:?}"
    );
    // 말없이 몇 초를 끌지 않는다 — 그 침묵이 곧 「아무 일도 안 난다」로 읽힌다.
    assert!(
        view.state_for_test().notices().count() > 0,
        "원격 전송을 말없이 시작했다"
    );
}

#[test]
fn an_overlay_we_cannot_open_yet_says_why_instead_of_nothing() {
    // ⛔ pytmux-366 — 시각 클릭·`prefix t`·`:clock-mode` 세 입구가 모두 여기로 모이는데,
    //    레이아웃을 아직 못 받았으면 `toggle_overlay` 가 조용히 `None` 이었다. 그러면
    //    누른 사람에게도 로그에도 「아무 일도 안 일어남」만 남아, 제보가 가른 후보 넷 중
    //    무엇인지 **가릴 수가 없다**. 침묵 자체가 고쳐야 할 것이었다.
    //
    // 레이아웃을 안 먹인 하네스가 곧 그 상태다.
    let (mut view, _tx, sent) = harness();
    view.pump_headless();
    assert!(view.apply_action_for_test(base::Action::ToggleClock));
    view.pump_headless();
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::PluginOverlay { .. })
        )),
        "대상 패널을 모르는데 오버레이를 켰다"
    );
    assert!(
        view.state_for_test().notices().count() > 0,
        "못 켠 이유를 아무 데도 안 남겼다 — 제보가 가른 그 침묵이다"
    );
}

#[test]
fn a_chrome_click_leaves_a_trace_before_any_gate_can_swallow_it() {
    // ★ pytmux-366 — 시각을 눌러도 시계가 안 뜬다는 제보에서, 두 회차가 **판정 없이**
    //   끝났다. 남은 물음은 하나다: 「클릭이 앱까지 왔나」. 그것을 재려면 종전에는
    //   상류의 `dispatching typed action` 을 `RUST_LOG=debug` 로 켜야 했고, 실제로
    //   2026-08-30 회차가 그것을 못 켜서 아무것도 못 갈랐다.
    //
    //   ⛔ 그리고 `set mouse off` 갈래는 **말없이** 돌아갔다 — 같은 증상의 옛 제보
    //      (2026-08-02)의 뿌리가 바로 그것이었는데도.
    //
    // ⚠ 로그는 이 하네스가 못 읽는다(창도 없고 수집기도 없다). 그래서 재는 것은
    //   **원문**이다 — 이 파일의 다른 원문 가드와 같은 사정이다.
    let body = source_after("pub fn chrome_click(&mut self, target:", 1600);
    let logged = body.find("log::info!").expect(&format!("크롬 클릭이 자취를 안 남긴다: {body}"));
    let gate = body.find("if !self.config.mouse").expect("마우스 관문이 사라졌다");
    assert!(
        logged < gate,
        "관문 **뒤에** 적는다 — 그러면 `set mouse off` 인 클릭은 여전히 자취가 없다: {body}"
    );
    // 관문이 삼킬 때도 왜인지 말한다 — 「닿았다」와 「닿았는데 껐다」는 다른 판정이다.
    let swallowed = &body[gate..];
    assert!(
        swallowed.contains("log::info!"),
        "마우스가 꺼져 있을 때 조용히 돌아간다 — 그 침묵이 옛 제보를 못 가르게 했다: {swallowed}"
    );
    // ⛔ 알림(`note_notice`)은 **안 띄운다** — 크롬 클릭은 잦고, 정본 TUI 는 마우스가
    //    꺼졌을 때 아무 말도 안 한다(단말이 이벤트를 아예 안 보낸다).
    //
    // ⚠ 자르는 자리를 **글자 경계로 물린다**. 종전에는 바이트 인덱스를 그대로 썼는데,
    //   이 원문은 한국어라 그 자리가 글자 가운데에 떨어지는 순간 시험이 **패닉으로**
    //   죽는다 — 실측(2026-09-02 · Windows): `byte index 1389 is not a char boundary;
    //   it is inside '데'`. 재려던 것(«말풍선을 띄우나»)과 무관한 죽음이고, 원문이
    //   한 글자만 길어져도 되살아난다.
    let mut cut = (gate + 200.min(swallowed.len())).min(body.len());
    while cut > 0 && !body.is_char_boundary(cut) {
        cut -= 1;
    }
    assert!(
        !body[..cut].contains("note_notice"),
        "마우스가 꺼졌다고 말풍선을 띄운다 — 정본에 없는 갈림이다: {body}"
    );
}

#[test]
fn the_palette_entry_and_the_key_meet_at_the_same_action() {
    // 입구가 둘이어도 경로는 하나다 — 팔레트의 `paste-clipboard` 도 키와 **같은 칸**에
    // 실려 창을 쥔 자리로 간다.
    let entry = base::PALETTE
        .iter()
        .find(|e| e.name == "paste-clipboard")
        .expect("팔레트에 paste-clipboard 가 없다");
    assert_eq!(entry.action, base::Action::PasteClipboard);
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(view.apply_action_for_test(entry.action));
    assert!(
        view.paste_requested_for_test(),
        "팔레트로 부른 붙여넣기가 창을 쥔 자리로 안 실렸다"
    );
}

#[test]
fn typing_paste_in_the_palette_offers_the_clipboard_first_like_the_canon() {
    // ★ pytmux-363 ⑵. 둘 다 `paste` 전체 접두 일치라 **선언 순서가 곧 기본 선택**이고,
    //   정본은 2026-06-16 요청으로 클립보드를 앞에 뒀다(`clientutil.py:1032` ·
    //   정본 오라클 `tests/test_client.py:7697`). 자리가 바뀌면 같은 타이핑이 정반대
    //   후보를 고른다.
    let first = base::PALETTE
        .iter()
        .find(|e| e.name.starts_with("paste"))
        .expect("`paste` 로 시작하는 항목이 없다");
    assert_eq!(
        first.name, "paste-clipboard",
        "`paste` 의 첫 후보가 정본과 다르다"
    );
}

// ── 하단 한 줄(§10-21ⓝ·ⓦ·ⓗ2) ────────────────────────────────────────────────
//
// 제보 셋이 **같은 줄**을 두고 있다: 복사 결과를 그 자리로 모으고(ⓝ) 닫을 수 있게 하고
// 시한을 주며(ⓦ) 그래서 비워진 머리줄을 가운데로 옮긴다(ⓗ2).

#[test]
fn the_copy_note_lands_on_the_bottom_line_not_the_head() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.note_flash_for_test("· 20 chars copied".into(), proto::session::Severity::Ok);
    let painted = painted_after_setup(vec![layout_one_pane()], &[], |v| {
        v.note_flash_for_test("· 20 chars copied".into(), proto::session::Severity::Ok)
    });
    assert!(
        painted_contains(&painted, "20 chars copied"),
        "복사 결과가 프레임에 없다: {painted:?}"
    );
    // 머리줄에는 **안 붙는다** — 그 줄에는 이제 이름과 주소만 남는다(ⓗ2 의 전제).
    assert!(
        painted
            .iter()
            .any(|t| t.starts_with("pytmux-gui · ") && !t.contains("copied")),
        "머리줄에 복사 결과가 아직 붙어 있다: {painted:?}"
    );
}

#[test]
fn the_line_is_not_always_red() {
    // ★ 이 줄은 빨강 고정이었다. 복사 결과까지 여기 오면서 **성공이 오류로 읽히던**
    //   자리다 — 색은 심각도가 정하고, 표는 알림 이력과 같은 것을 쓴다.
    use proto::session::Severity;
    // ⚠ 표는 **크롬의 의미색**이다 — SGR 팔레트가 아니다(pytmux-412 ⓑ1). 그 둘이 다시
    //    같아지면 `theme` 의 `the_meaning_colors_are_not_the_sgr_table_any_more` 가 운다.
    assert_eq!(SessionView::severity_color(Severity::Ok), theme::OK);
    assert_eq!(SessionView::severity_color(Severity::Error), theme::ERROR);
    assert_eq!(SessionView::severity_color(Severity::Warn), theme::WARN);
    assert_ne!(
        SessionView::severity_color(Severity::Ok),
        SessionView::severity_color(Severity::Error),
        "성공과 오류가 같은 색이면 이 줄은 종전과 같다"
    );
}

#[test]
fn the_bottom_line_can_be_closed_but_the_history_stays() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.state.note_error("서버가 성났다");
    view.pump_headless();
    assert!(view.live_flash_for_test().is_some(), "오류가 하단 줄로 안 왔다");
    let before = view.state.notices().len();
    assert!(view.chrome_click(base::chrome::ClickTarget::DismissMessage));
    assert!(view.live_flash_for_test().is_none(), "닫아도 줄이 남는다");
    // ⚠ 이력은 남아야 한다 — 지우면 그 줄을 눌러 이력으로 가는 동선이 무의미해진다.
    assert_eq!(view.state.notices().len(), before, "닫기가 이력까지 지웠다");
}

#[test]
fn a_disconnect_line_does_not_expire() {
    // 끊김은 지나가는 사건이 아니라 **지금 상태**다 — 사라지면 화면은 멀쩡해 보이는데
    // 아무것도 안 오는 창이 된다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.ended = Some("서버가 닫았다".into());
    let flash = view.live_flash_for_test().expect("끊김 줄이 없다");
    assert!(flash.has_no_deadline(), "끊김에 시한이 붙었다");
}

// ── 판 공통 기하(§10-21 ⓗ·ⓢ·ⓥ·ⓐ2·ⓚ2) ───────────────────────────────────────
//
// 제보 다섯의 뿌리가 하나다: **판의 기하를 내용이 정한다**. 여기서 재는 것은 그 반대다 —
// 내용이 달라져도 판이 같은가.

/// 판 하나를 열고 **그려진 줄 수**를 센다.
fn panel_line_count(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> usize {
    painted_after(messages, keys).len()
}

#[test]
fn the_palette_keeps_its_height_when_the_filter_narrows() {
    // ⓗ⑵ — 후보 수가 달라져도 높이는 그대로다. 종전에는 목록이 짧아지면 판이 줄었다.
    //
    // ⚠ **필터는 후보가 "적지만 0 은 아닌" 자리라야 한다**(처음에 여기서 틀렸다):
    //   0 개면 "맞는 명령이 없다" 갈래로 빠져 다른 코드가 채우고, 예산을 넘게 많으면
    //   양쪽 다 예산만큼 그려 차이가 안 난다 — 둘 다 변이가 살아남는다.
    let open = |keys: &[(Key, Mods)]| {
        let mut all = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
        all.extend_from_slice(keys);
        painted_after(three_tabs(), &all)
    };
    let wide = open(&[]);
    assert!(
        wide.iter().any(|t| t.starts_with("> ")),
        "팔레트 입력줄이 없다 — 판이 안 열렸다: {wide:?}"
    );
    // `notice-history` 하나만 남는 필터.
    let typed: Vec<(Key, Mods)> =
        "notice".chars().map(|c| (Key::Char(c), Mods::NONE)).collect();
    let narrow = open(&typed);
    let hits = narrow.iter().filter(|t| t.contains("notice-history")).count();
    assert_eq!(hits, 1, "필터가 한 줄만 남기지 않았다 — 단언이 뜻을 잃는다: {narrow:?}");
    // ⚠ **조각 수가 아니라 줄 수를 센다**(§10-21ⓞ 이후). 한 줄이 세 칸으로 갈리면서
    //   "그려진 글 조각의 수"는 더 이상 높이의 대리값이 아니다 — 그 CL 에서 이 단언이
    //   먼저 울었고, 그것이 옳았다(대리값이 뜻을 잃었다는 신호다).
    let rows = |keys: &[(Key, Mods)]| -> usize {
        let mut all = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
        all.extend_from_slice(keys);
        let boxes = painted_boxes(three_tabs(), &all);
        let mut ys: Vec<i64> = boxes.iter().map(|(_, y)| y.round() as i64).collect();
        ys.sort_unstable();
        ys.dedup();
        ys.len()
    };
    assert_eq!(
        rows(&[]),
        rows(&typed),
        "필터로 좁혔더니 판 높이가 달라졌다(ⓗ)
넓을 때: {wide:?}
좁을 때: {narrow:?}"
    );
}

#[test]
fn the_palette_is_half_and_the_others_are_two_thirds() {
    // 비율의 주인은 core 다 — 제보가 팔레트만 "절반"이라고 못박았다.
    use base::screens::Screen;
    assert_eq!(Screen::Commands.height_ratio(), (1, 2));
    assert_eq!(Screen::Settings.height_ratio(), (2, 3));
    assert_eq!(Screen::Notices.height_ratio(), (2, 3));
}

#[test]
fn a_short_list_still_fills_the_panel() {
    // ⓥ — 굴려 끝에 가까워져도, 목록이 짧아도 판은 그대로다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let budget = view.panel_budget_for_test();
    assert!(budget >= 5, "예산이 너무 작아 단언이 뜻을 잃는다: {budget}");
    // 빈 목록도 예산만큼 자리를 차지한다(빈 줄로 채운다).
    let padded = view.pad_rows_count_for_test(0, budget);
    assert_eq!(padded, budget, "모자란 줄을 안 채운다");
}

// ── 폭 2 글자를 두 번 그리지 않는다(pytmux-208) ────────────────────────────────
//
// ⛔ **이 자리가 그 이슈의 마지막 빈칸이었다.** 정본 쪽 오라클
//    (`tests/test_wide_char_no_duplication.py`)이 서버 격자·직렬화·파이썬 클라 합성까지
//    재면서 머리말에 이렇게 적어 두었다: *"Rust GUI 는 여전히 안 잰다 — 같은 연속칸
//    규약을 쓰는 **별개 구현**이라 `client/` 쪽 오라클이 따로 져야 한다."*
//
// 제보 모양(`조직` → `조조직직`)의 뿌리 가설은 「폭 2 글자를 **칸마다 한 번씩** 그린다」다.
// 서버는 연속칸(`data == ""`)을 아예 안 보내므로, 이쪽에서 겹치려면 **우리가** 한 글자를
// 두 조각으로 쪼개거나 두 번 실어야 한다 — 그것을 잰다. GPU 는 필요 없다.

#[test]
fn a_wide_char_is_one_piece_that_owns_two_cells() {
    // 한 글자 = 한 조각 · 두 칸. 조각이 둘이 되면 그것이 곧 화면의 `조조` 다.
    let segs = SessionView::grid_segments("조직");
    assert_eq!(
        segs,
        vec![("조".to_owned(), 2), ("직".to_owned(), 2)],
        "폭 2 글자가 한 조각·두 칸이 아니다"
    );
}

#[test]
fn a_variation_selector_rides_along_instead_of_taking_a_cell() {
    // 제보(pytmux-389): 변이 선택자(U+FE0F)가 **자기 칸**을 차지해 그 줄이 한 칸씩
    // 밀렸고, 덤으로 `⚠`+U+FE0F 가 셰이퍼에 **따로** 들어가 색 이모지가 아니라 흑백
    // 글자로 그려졌다. 둘은 같은 뿌리다 — 칸을 나눌 때 **폭**을 물었기 때문이다.
    //
    // 재는 것 둘: ⑴ 칸의 합이 안 늘어난다 ⑵ 선택자가 **앞 조각에 붙어** 한 조각으로
    // 셰이퍼에 간다(갈라 놓으면 색이 죽는다).
    //
    // ★ pytmux-556 뒤로 `⚠`+VS16 은 **2칸**이다(VS16 이 폭 1 그림 글자를 넓힌다 — 캔버스가
    //   뒤 칸을 연속 칸으로 둔다). 그래서 ⑴ 은 «선택자 하나만큼» 이 아니라 **정확히 한 칸**
    //   느는지로 재고, 선택자 자체가 칸을 먹는지는 그림 글자가 아닌 `A`+VS16 으로 잰다.
    let sum = |t: &str| SessionView::grid_segments(t).iter().map(|(_, c)| c).sum::<usize>();
    let segs = SessionView::grid_segments("|\u{26a0}\u{fe0f}|");
    assert_eq!(
        sum("|\u{26a0}\u{fe0f}|"),
        sum("|\u{26a0}|") + 1,
        "VS16 이 ⚠ 를 2칸으로 넓히지 않았다(캔버스와 갈린다): {segs:?}"
    );
    assert_eq!(sum("|A\u{fe0f}|"), sum("|A|"), "선택자가 칸을 먹어 줄이 밀렸다");
    assert!(
        segs.iter().any(|(piece, _)| piece.chars().count() == 2
            && piece.starts_with('\u{26a0}')
            && piece.ends_with('\u{fe0f}')),
        "선택자가 앞 글자와 갈라졌다 — 색 이모지가 흑백으로 그려진다: {segs:?}"
    );
}

#[test]
fn a_cursor_on_the_back_half_of_a_vs16_widened_glyph_isolates_that_glyph() {
    // pytmux-556 — `⚠`+VS16 은 2칸이다. 커서가 그 **뒤 칸**(연속 칸)에 서면 떼어 낼 것은
    // 그 군집 하나여야 한다. 글자마다 칸을 세면 뒤 칸이 「다음 글자」로 읽혀 `x` 를 떼어
    // 가고, 그러면 커서가 엉뚱한 글자 위에 그려진다.
    let segs = vec![("a\u{26a0}\u{fe0f}xy".to_owned(), 5)];
    let out = SessionView::isolate_cell(segs, 0, 2);
    assert_eq!(
        out,
        vec![
            ("a".to_owned(), 1),
            ("\u{26a0}\u{fe0f}".to_owned(), 2),
            ("xy".to_owned(), 2),
        ],
        "넓어진 군집의 뒤 칸에서 다른 글자를 뗐다"
    );
    // 대조군 — 그 다음 칸(3)은 `x` 다.
    let out = SessionView::isolate_cell(vec![("a\u{26a0}\u{fe0f}xy".to_owned(), 5)], 0, 3);
    assert_eq!(
        out,
        vec![
            ("a\u{26a0}\u{fe0f}".to_owned(), 3),
            ("x".to_owned(), 1),
            ("y".to_owned(), 1),
        ],
        "넓어진 군집 다음 칸에서 `x` 를 못 뗐다"
    );
}

#[test]
fn a_grapheme_cluster_is_one_segment_so_the_shaper_draws_one_glyph() {
    // ★ pytmux-407 ⓐ — 사람이 고른 규약은 **군집의 폭 = 밑글자의 폭**이다(tmux 3.4 와
    //   같다). 서버 격자가 그렇게 셀을 짓고(`nativescreen`), 여기서도 그렇게 조각을
    //   나눠야 셰이퍼가 **한 글리프**를 그린다. 갈라 넘기면 `👨‍👩‍👧` 가 이모지 셋으로
    //   그려진다 — 맥에서 화소로 확인된 그 증상이다(2026-08-31 코멘트).
    //
    // 재는 것 둘: ⑴ 한 조각인가 ⑵ 그 조각이 **밑글자만큼만** 칸을 쓰나.
    let family = "\u{1f468}\u{200d}\u{1f469}\u{200d}\u{1f467}";
    let segs = SessionView::grid_segments(&format!("|{family}|"));
    assert!(
        segs.iter().any(|(piece, cells)| piece == family && *cells == 2),
        "가족 이모지가 한 조각(폭 2)이 아니다 — 낱개로 그려진다: {segs:?}"
    );
    assert_eq!(
        segs.iter().map(|(_, c)| c).sum::<usize>(),
        4,
        "군집이 밑글자보다 많은 칸을 먹었다 — 그 줄이 밀린다: {segs:?}"
    );
    // 깃발(지역 지시자 둘)과 피부톤 수정자도 같은 규칙이다.
    let flag = "\u{1f1f0}\u{1f1f7}";
    assert!(
        SessionView::grid_segments(flag).iter().any(|(p, c)| p == flag && *c == 2),
        "국기가 두 조각으로 갈렸다: {:?}",
        SessionView::grid_segments(flag)
    );
    let thumb = "\u{1f44d}\u{1f3ff}";
    assert!(
        SessionView::grid_segments(thumb).iter().any(|(p, c)| p == thumb && *c == 2),
        "피부톤 수정자가 제 칸을 차지했다: {:?}",
        SessionView::grid_segments(thumb)
    );
}

#[test]
fn two_unrelated_emoji_are_not_folded_into_one_cluster() {
    // ⛔ 대조군 — 「이모지끼리는 붙인다」는 판이면 위 시험은 통과하고 **글자가 사라진다**
    //    (한 칸에 둘을 넣으면 뒤엣것이 안 그려진다). 옆의 `쓸쓸` 오라클과 같은 이유로
    //    둔다: 표시 결함을 고치다 **자료 결함**을 만드는 것이 이 부류의 유혹적인 오답이다.
    let segs = SessionView::grid_segments("\u{1f44d}\u{1f44e}");
    assert_eq!(
        segs.len(),
        2,
        "이어질 이유가 없는 이모지 둘을 한 조각으로 접었다: {segs:?}"
    );
    assert_eq!(segs.iter().map(|(_, c)| c).sum::<usize>(), 4, "{segs:?}");
    // 완성된 깃발 **뒤**에서는 새 깃발이 시작한다(홀짝을 안 세면 넷이 한 덩어리가 된다).
    let two_flags = SessionView::grid_segments("\u{1f1f0}\u{1f1f7}\u{1f1ef}\u{1f1f5}");
    assert_eq!(two_flags.len(), 2, "깃발 둘을 하나로 접었다: {two_flags:?}");
}

#[test]
fn a_zero_width_char_at_the_head_of_a_line_is_dropped_not_given_a_cell() {
    // 얹힐 앞 글자가 없으면 놓을 칸도 없다. **버리되 칸은 안 준다** — 칸을 주면
    // 그 줄 전체가 밀리고, 그건 이 결함의 증상 그대로다.
    let segs = SessionView::grid_segments("\u{fe0f}ab");
    assert_eq!(
        segs.iter().map(|(_, c)| c).sum::<usize>(),
        2,
        "줄 앞머리의 폭 0 글자가 칸을 먹었다: {segs:?}"
    );
}

#[test]
fn legitimately_repeated_wide_chars_are_not_folded_away() {
    // ⛔ 이 결함의 **유혹적인 오답**이 「연속 중복 접기」다(정본 오라클 머리말 ②).
    //    넣는 순간 표시 결함이 **데이터 결함**으로 바뀐다 — `쓸쓸` 에서 글자가 조용히
    //    사라진다. 그래서 ①(안 늘린다)과 ②(안 줄인다)를 같은 파일에 둔다.
    let segs = SessionView::grid_segments("쓸쓸");
    assert_eq!(segs, vec![("쓸".to_owned(), 2), ("쓸".to_owned(), 2)]);
}

#[test]
fn a_hangul_line_from_the_server_is_painted_once() {
    // 서버가 보낸 그대로(연속칸 없음)를 프레임까지 태워 본다 — 조각 단위가 아니라
    // **그려진 줄**에서 제보 모양이 안 나오는지 본다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["이 Claude는 조직 보안 정책에", {}]]],
        "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen], &[]);
    // ⚠ 폭 2 글자는 **조각마다 따로** 그려지므로(`grid_segments`) 한 줄이 여러 조각으로
    //   온다 — 그래서 이어 붙여서 본다. 이어 붙이면 제보 사진과 같은 글이 된다.
    let line: String = painted.concat();
    assert!(line.contains("Claude"), "그 줄이 프레임에 없다: {painted:?}");
    for ch in ['조', '직', '보', '안'] {
        let n = line.matches(ch).count();
        assert_eq!(
            n, 1,
            "`{ch}` 가 {n}번 그려졌다 — 제보의 `조조직직` 이 바로 이 모양이다: {line:?}"
        );
    }
}

// ── 칸을 넘는 글리프를 자르지 않는다(pytmux-270) ──────────────────────────────

#[test]
fn a_wide_glyph_is_pinned_to_its_cells_without_being_clipped() {
    // ⛔ 종전에는 비 ASCII 조각을 `ConstrainedBox` 로 `칸수 × 칸너비` 에 묶었다. 그
    //    상자는 아이의 `constraint.max` 를 좁히고, `Text` 는 그 값을 그대로
    //    `layout_line(.., max_width, clip_config)` 에 넘긴다 — 그리고
    //    `ClipConfig::default()` 는 `{direction: End, style: Fade}` 다.
    //    ⇒ 넘치는 만큼이 **오른쪽에서 지워졌다**(제보의 `★`·`❋` 가 오른쪽이 잘리고
    //    `⚠️` 가 왼쪽 반쪽만 남은 그 그림).
    //
    // 창 없이 화소는 못 재므로(이 파일 머리말 — `Scene` 은 glyph_key 만 준다) 재는 것은
    // **한도를 내려보내지 않는다**는 성질이다. 그것이 자르기의 유일한 원인이기 때문이다.
    for (what, body) in [
        ("캔버스 줄", source_after("let mut cell = cell.finish();", 500)),
        ("격자 한 줄", source_after("fn mono_row(", 900)),
    ] {
        assert!(
            body.contains("CellBox::new("),
            "{what}: 칸 상자가 `CellBox` 가 아니다 — 다시 글리프가 잘린다: {body}"
        );
        assert!(
            !body.contains("ConstrainedBox::new(cell)"),
            "{what}: 아직 한도를 내려보내는 상자를 쓴다: {body}"
        );
    }
    // 그리고 그 상자가 **실제로 한도를 안 내려보내는지** — 이름만 바꾸면 위는 통과한다.
    let boxed = source_after("impl Element for CellBox {", 900);
    assert!(
        boxed.contains("f32::INFINITY"),
        "`CellBox` 가 가로 한도를 내려보낸다 — 그러면 종전과 같다: {boxed}"
    );
    // 격자는 여전히 우리가 정한 값이라야 한다(안 그러면 이번엔 줄이 밀린다).
    assert!(
        boxed.contains("vec2f(self.width, child.y())"),
        "`CellBox` 가 잰 값을 돌려준다 — 칸이 밀린다: {boxed}"
    );
}

// ── 캔버스 팔레트 — 「밝은 쪽이 더 밝다」(pytmux-187) ─────────────────────────
//
// ⛔ 이 축에는 **팔레트 취향이 안 섞인다.** 어느 표를 고르든(tokyonight·Campbell·
//    사용자 것) 밝은 변형은 제 기준색보다 밝아야 한다 — 안 그러면 `SGR 93`·`96`
//    (밝게 강조)이 `33`·`36` 보다 어둡게 그려져 **강조가 뜻과 반대로** 나온다.
//    그래서 「어느 팔레트인가」를 기다리지 않고 쟀다. ★ 그 물음은 그 뒤 **xterm 표준**
//    으로 답해졌지만(pytmux-187 · 사람의 결정 2026-08-24) 이 오라클은 그대로 산다 —
//    표가 아니라 표가 지켜야 할 성질을 재기 때문이다. 지금 표에서도 여덟 짝 전부 참이다.
//
// 실측(2026-08-23)으로 여덟 짝 중 **둘이 뒤집혀 있었다**(노랑·청록). 밝은 마젠타는
// 같은 부류가 먼저 잡혀 고쳐진 자리다 — 그때는 「값이 겹친다」로 읽혔고, 이번에
// 재 보니 겹침이 아니라 **뒤집힘**이 본체였다.

/// 사람 눈이 느끼는 밝기(Rec. 709). 채도·색상을 안 보는 이유: 밝은 변형이 **다른 색상**
/// 인 것은 팔레트의 자유이고(밝은 노랑이 주황 쪽으로 도는 표가 흔하다), 여기서 재는
/// 것은 그 자유 밖의 성질 하나다.
fn luminance(c: warpui::color::ColorU) -> f32 {
    0.2126 * c.r as f32 + 0.7152 * c.g as f32 + 0.0722 * c.b as f32
}

#[test]
fn the_bright_half_of_every_pair_is_actually_brighter() {
    let pairs: [(&str, proto::style::NamedColor, proto::style::NamedColor); 8] = [
        ("검정", proto::style::NamedColor::Black, proto::style::NamedColor::BrightBlack),
        ("빨강", proto::style::NamedColor::Red, proto::style::NamedColor::BrightRed),
        ("초록", proto::style::NamedColor::Green, proto::style::NamedColor::BrightGreen),
        ("노랑", proto::style::NamedColor::Yellow, proto::style::NamedColor::BrightYellow),
        ("파랑", proto::style::NamedColor::Blue, proto::style::NamedColor::BrightBlue),
        ("마젠타", proto::style::NamedColor::Magenta, proto::style::NamedColor::BrightMagenta),
        ("청록", proto::style::NamedColor::Cyan, proto::style::NamedColor::BrightCyan),
        ("흰색", proto::style::NamedColor::White, proto::style::NamedColor::BrightWhite),
    ];
    for (name, base_c, bright_c) in pairs {
        let b = SessionView::named_for_test(base_c);
        let br = SessionView::named_for_test(bright_c);
        assert_ne!(
            (b.r, b.g, b.b),
            (br.r, br.g, br.b),
            "{name}: 밝은 쪽이 기준색과 **같은 값**이다 — SGR 3x 와 9x 가 한 색으로 붙는다"
        );
        assert!(
            luminance(br) > luminance(b),
            "{name}: 밝은 쪽이 더 어둡다(기준 {:.1} · 밝은 {:.1}) — 강조가 뜻과 반대로 그려진다",
            luminance(b),
            luminance(br)
        );
    }
}

/// 두 패널짜리 판 — 활성 패널이 **창 왼쪽 끝이 아니다**(자리 산수를 재려면 필요하다).
fn layout_two_panes_active_right() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 2,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "title": "sh", "active": false},
            {"id": 2, "x": 41, "y": 0, "w": 39, "h": 24, "title": "sh", "active": true}
        ]
    }))
    .unwrap()
}

/// 어느 패널의 화면 한 장 — 커서를 그 패널 안 `(cx, cy)` 에 둔다.
///
/// 옆의 [`screen_with_cursor`] 는 패널 1 에 못박혀 있어 **활성 패널이 다른** 판을 못
/// 만든다(자리 산수를 재려면 그 판이 필요하다).
fn pane_screen_with_cursor(pane: i64, cx: u16, cy: u16) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": pane,
        "rows": [[["HELLO", {}]]], "cursor": [cx, cy], "wrap": [], "top": 0
    }))
    .unwrap()
}

#[test]
fn the_compose_panel_stands_on_the_pane_cursor_line_not_at_the_window_bottom() {
    // 제보(pytmux-370 · 첨부 5장): *"cli 쪽 의도는 현재 커서가 있는 줄에 팝업이 정확히
    // 나타나는 것입니다. 그런데 gui는 완전히 별도 위치에 팝업이 나타난다"*.
    //
    // 정본 `ComposePromptScreen.on_mount` 의 산수를 그대로 옮겼는지 잰다:
    //  · 가로 — 활성 패널 **안쪽 x** 에 맞추고 폭도 그 패널 폭이다(창 전폭이 아니다).
    //  · 세로 — 입력 줄이 커서 줄 **한 칸 아래**에 오게 바닥에서 띄운다.
    //
    // ⚠ 헤드리스에는 자리표가 없어 칸 크기를 못 잰다 — 그 값을 시험이 대신 넣는다
    //   (`note_*_for_test`). 재는 것은 «자리표를 어떻게 쓰나»이지 «자리표를 잘 재나»가
    //   아니다(뒤엣것은 `report_size` 의 몫이다).
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_two_panes_active_right()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(pane_screen_with_cursor(2, 3, 5)))).unwrap();
    view.pump_headless();
    view.note_cell_size(10., 20.);
    view.note_canvas_box_for_test(5., 7., 800., 600.);

    let (left, bottom, width) =
        view.pane_cursor_box_for_test().expect("자리를 못 쟀다 — 값을 다 넣었는데도");
    // 왼쪽 = 캔버스 여백 + 패널 안쪽 x(41칸).
    assert_eq!(left, 5. + 41. * 10., "판이 활성 패널의 왼쪽에 안 붙는다");
    // 폭 = 그 패널의 폭(39칸). ⛔ 창 전폭(800)이면 종전 그림 그대로다.
    assert_eq!(width, 39. * 10., "판이 아직 창 전폭이다");
    // 아래 여백 = 창 높이 - (캔버스 위 여백 + (패널 y + 커서 행 + 2) * 칸높이).
    // ⚠ **캔버스 위 여백(7)을 빠뜨리면 안 된다** — 캔버스는 창 꼭대기에서 시작하지 않는다
    //   (탭바가 위에 있다). 그것을 빼먹으면 판이 그만큼 아래로 내려간다.
    assert_eq!(bottom, 600. - (7. + (0. + 5. + 2.) * 20.), "입력 줄이 커서 줄에 안 선다");
    assert!(bottom > 0., "바닥에 붙어 버렸다 — 커서 줄을 안 본다");
}

#[test]
fn the_compose_panel_falls_back_instead_of_guessing_a_place() {
    // ⛔ 대조군이자 규율: **못 재면 짐작하지 않는다**(`Anchor::AtPaneCursor` 머리말).
    //    자리표가 없는 첫 프레임에 자리를 지어내면 그 그림이 새 거짓말이 된다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_two_panes_active_right()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(pane_screen_with_cursor(2, 3, 5)))).unwrap();
    view.pump_headless();
    assert!(
        view.pane_cursor_box_for_test().is_none(),
        "칸 크기를 아직 못 쟀는데 자리를 지어냈다"
    );
    // 커서가 패널 **밖**인 프레임도 같다 — 밀린 자리에 상자를 그리지 않는다.
    view.note_cell_size(10., 20.);
    view.note_canvas_box_for_test(5., 7., 800., 600.);
    tx.send(LinkEvent::Message(Box::new(pane_screen_with_cursor(2, 3, 99)))).unwrap();
    view.pump_headless();
    assert!(
        view.pane_cursor_box_for_test().is_none(),
        "커서가 패널 밖인데 그 자리에 판을 세운다"
    );
}

#[test]
fn the_view_actually_routes_the_compose_panel_through_that_math() {
    // ★ 위 둘은 **산수**만 잰다. 그리는 자리가 그 함수를 안 부르면 화면은 종전 그대로인데
    //   시험은 전부 통과한다(이 파일이 여러 번 물린 「호출 제거」 뮤테이션).
    let body = source_after("fn render_screen_panel(", 14000);
    assert!(
        body.contains("place_at_pane_cursor"),
        "판을 그리는 자리가 커서 줄 배치를 안 부른다: {body}"
    );
    // 그리고 **전폭 `Expanded`** 는 사라졌어야 한다 — 커서 줄에 서면 폭은 패널 폭이다.
    assert!(
        !body.contains("Expanded::new(1., panel)"),
        "작성창이 아직 창 전폭으로 늘어난다"
    );
}

#[test]
fn the_compose_panel_does_not_dim_what_you_are_writing_about() {
    // 제보(pytmux-370 · 첨부 5장): GUI 는 작성창 뒤를 딤으로 덮어 스크롤백이 안 읽힌다.
    // 정본은 아무것도 어둡게 하지 않는다 — 작성창은 **위에 보이는 것을 보면서 쓰는
    // 자리**라, 뒤가 안 보이면 그 화면의 값이 절반 사라진다.
    //
    // 판정의 주인은 core 다(자리표와 같은 결) — 뷰가 각자 정하면 클라마다 달라진다.
    assert!(
        !base::screens::Screen::Compose.dims_behind(),
        "작성창이 아직 뒤를 가라앉힌다"
    );
    // ⚠ 나머지는 종전대로다 — 제보는 작성창 하나를 말했다.
    for screen in [
        base::screens::Screen::Commands,
        base::screens::Screen::Confirm,
        base::screens::Screen::Notices,
    ] {
        assert!(screen.dims_behind(), "{screen:?} 의 딤이 사라졌다(범위 밖 변경)");
    }
    // 그리고 뷰가 그 자료를 **실제로 본다** — 안 보면 위 단언은 공허하다.
    // 층이 늘면 그 사이가 길어진다(pytmux-587 이 프롬프트 바 층을 더했다) — 넉넉히 뜬다.
    let body = source_after("let mut body = Stack::new()", 2400);
    assert!(
        body.contains("screen.dims_behind()"),
        "뷰가 화면별 딤 판정을 안 본다 — 다시 전부 덮는다: {body}"
    );
}

#[test]
fn a_filler_row_is_exactly_as_tall_as_a_real_one() {
    // ⛔ **줄 수만 재던 오라클이 이 결함을 통과시켰다**(pytmux-369). `pad_rows` 는 줄
    //    수를 늘 예산만큼 채웠지만, 채움 줄은 맨 글자이고 항목 줄은 1px 사방 패딩
    //    컨테이너라 **한 줄이 2px 낮았다** — 목록이 짧을수록(채움이 많을수록) 판이
    //    그만큼 짧아져, 분류 탭을 옮길 때마다 판이 들썩였다.
    //
    //    루트 CLAUDE.md 가 경고하는 *"값을 만드는 헬퍼만 테스트하면 공허 통과"* 의 실례라,
    //    여기서는 **한 줄을 짓는 자리가 하나**라는 것을 소스로 못박는다(뮤테이션 '호출
    //    제거'에도 걸리게).
    let pad = source_after("fn pad_rows(", 700);
    assert!(
        pad.contains("self.panel_row_box("),
        "채움 줄이 판의 줄 상자를 안 쓴다 — 다시 2px 씩 어긋난다: {pad}"
    );
    let item = source_after("fn palette_item(", 3000);
    assert!(
        item.contains("self.panel_row_box(line)"),
        "항목 줄이 판의 줄 상자를 안 쓴다: {item}"
    );
    // 그리고 그 상자가 **실제로 감싸는지** — 빈 함수로 만들면 위 둘은 통과한다.
    let helper = source_after("fn panel_row_box(", 400);
    assert!(
        helper.contains("with_uniform_padding"),
        "줄 상자가 아무것도 안 한다: {helper}"
    );
    // ★ **`pad_rows` 를 쓰는 판은 전부** 그 상자를 지나야 한다(pytmux-373 ⑴). 팔레트
    //   하나만 고쳤던 동안 나머지 셋은 채움 줄보다 2px 낮은 내용 줄을 그렸고, 그것이
    //   "탭을 바꾸면 판이 들썩인다"였다. Status 판은 아래 픽셀 오라클이 따로 잰다 —
    //   여기서는 픽셀 오라클이 없는 나머지 둘까지 **한 줄로** 못박는다.
    for (head, what) in [
        ("fn render_info_tabs(", "Status 판"),
        ("fn render_notices(", "알림 판"),
    ] {
        let body = source_after(head, 7000);
        assert!(
            body.contains("self.panel_row_box("),
            "{what} 의 내용 줄이 판의 줄 상자를 안 쓴다 — 채움 줄과 2px 씩 어긋난다: {body}"
        );
    }
    // 플러그인 글 판은 함수가 길어 `pad_rows` 앞 구간만 본다(목록 갈래는 제 상자가 있다).
    let plugin = source_after("let max_scroll = body.lines().count()", 2200);
    assert!(
        plugin.contains("self.panel_row_box("),
        "플러그인 글 판의 내용 줄이 판의 줄 상자를 안 쓴다: {plugin}"
    );
}

#[test]
fn the_palette_panel_is_the_same_height_whatever_the_list_length() {
    // 제보(pytmux-369 · 첨부 2장): 분류 탭만 바꿨는데 판 위 모서리가 약 18px 내려왔다.
    // 바닥은 붙박이라 **위 모서리만** 움직인다 — 곧 판이 짧아진 것이다.
    //
    // 재는 것은 그림이 아니라 **줄 수 × 한 줄 높이**의 불변식이다: 채움이 몇이든 판이
    // 쓰는 줄 수는 예산으로 같고(pytmux-58), 한 줄 높이도 이제 한 곳이 정한다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let budget = view.panel_budget_for_test();
    assert!(budget >= 5, "예산이 너무 작아 단언이 뜻을 잃는다: {budget}");
    // 목록이 하나든 예산만큼이든 **채움 뒤 총 줄 수는 같다**.
    for drawn in [0usize, 1, budget / 2, budget] {
        // ⚠ 이 헬퍼는 **총 줄 수**를 준다(채움 수가 아니다 — 이름이 그렇게 읽힌다).
        assert_eq!(
            view.pad_rows_count_for_test(drawn, budget),
            budget,
            "목록 길이 {drawn} 에서 판이 쓰는 줄 수가 달라졌다"
        );
    }
}

#[test]
fn a_long_line_is_cut_so_it_cannot_push_the_panel_out() {
    // ⓚ2 — `p4changes` 의 CL 설명 한 줄이 그 부류다. 폭을 못박아도 줄이 안 잘리면
    // 상한을 넘겨 밀고 나간다.
    let long = "x".repeat(400);
    let cut = proto::footer::elide(&long, 110);
    assert!(cut.chars().count() <= 110, "안 잘렸다: {}", cut.chars().count());
    assert!(cut.ends_with('…'), "잘렸으면 그 사실이 보여야 한다: {cut}");
    // 짧은 줄은 안 건드린다(자르는 것이 목적이 아니다).
    assert_eq!(proto::footer::elide("짧다", 110), "짧다");
}

// ── 모드 표식·켜짐 표시(§10-21ⓖ·ⓧ) ─────────────────────────────────────────
//
// 두 제보가 **같은 그림**을 요구한다: 배경을 채운 반전 칩. ⓖ 는 `esc` 모드를 눈에 띄게,
// ⓧ 는 토글이 켜졌다는 것을 배지가 말하게.

#[test]
fn the_mode_badge_sits_in_the_bottom_status_bar_not_the_tab_bar() {
    // 프레임은 위에서 아래로 그려진다 — 탭바에 남아 있으면 캔버스보다 **먼저**,
    // 상태줄로 갔으면 **나중에** 그려진다(감시류 배지와 같은 방법으로 잰다).
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen], &[(Key::Escape, Mods::NONE)]);
    // 표식 문구는 `InputMode::badge()` 가 쥔다(pytmux-380 에서 `[esc]` → 정본 문구로
    // 바뀌었다) — 리터럴을 박아 두면 그 자리를 옮길 때마다 이 오라클이 낡는다.
    let badge = InputMode::Command.badge().expect("표식이 없다");
    let mode_at = painted.iter().position(|t| t == badge);
    let canvas_at = piece_position(&painted, "HELLO-ORACLE");
    assert!(mode_at.is_some(), "esc 모드 표식이 프레임에 없다: {painted:?}");
    assert!(canvas_at.is_some(), "캔버스가 없다 — 단언이 공허해진다: {painted:?}");
    assert!(
        mode_at > canvas_at,
        "모드 표식이 캔버스보다 먼저 그려졌다(=탭바 자리 그대로다): {painted:?}"
    );
}

// ── 표에 없는 키로 모드가 풀리면 배지도 그 자리에서 진다 (pytmux-940) ───────────────
//
// 맥 실기(pytmux-907): esc·prefix 모드에서 표에 없는 키(`i` · `Ctrl+U`)를 누르면 모드는
// 정본처럼 풀리는데 **다시 그리기 요청이 안 나가** 배지가 유휴 셸에서 12초 넘게 남았다.
// 원인은 `route_key` 끝 갈래 `KeyOutcome::Ignored => false` — 상태기계(`press_in`)가 모드를
// 풀었는데 뷰는 «처리 안 함» 을 돌려줬다. 정본 `clientio._exit_esc` 는 그 자리에서
// `status.refresh()` 한다.

/// 모드에 들어가는 키 · 그 모드의 배지 모드 · 그 모드에서 표에 없는 키들.
fn stray_keys_by_mode() -> Vec<((Key, Mods), InputMode, Vec<(Key, Mods)>)> {
    vec![
        (
            (Key::Escape, Mods::NONE),
            InputMode::Command,
            vec![(Key::Char('i'), Mods::NONE), (Key::Char('u'), Mods::CTRL)],
        ),
        (
            (Key::Char('b'), Mods::CTRL),
            InputMode::Prefix,
            vec![(Key::Char('i'), Mods::NONE), (Key::Char('u'), Mods::CTRL)],
        ),
    ]
}

#[test]
fn an_unbound_key_that_leaves_esc_or_prefix_mode_asks_for_a_redraw() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let _ = pane_bytes(&sent);
    for (enter, mode, strays) in stray_keys_by_mode() {
        for stray in strays {
            assert!(view.handle_key(enter.0, enter.1), "{mode:?} 진입이 다시 그리기를 안 청했다");
            assert_eq!(view.mode.mode(), mode, "{enter:?} 로 {mode:?} 에 안 들어갔다 — 전제가 깨졌다");
            assert!(mode.badge().is_some(), "{mode:?} 에 배지가 없다 — 단언이 공허해진다");
            let redraw = view.handle_key(stray.0, stray.1);
            assert_eq!(view.mode.mode(), InputMode::Normal, "{mode:?} 에서 {stray:?} 가 모드를 안 풀었다");
            // ★ 이 값이 `handle_action` 의 `ctx.notify()` 다 — `false` 면 다음 그리기까지 배지가 남는다.
            assert!(redraw, "{mode:?} 에서 {stray:?} 로 모드가 풀렸는데 다시 그리기를 안 청했다(배지가 남는다)");
        }
    }
    view.pump_headless();
    // 표에 없는 키는 패널로 안 간다(정본 · `mode_transition_conformance` 와 같은 규칙).
    assert!(pane_bytes(&sent).is_empty(), "모르는 키가 패널로 샜다: {:?}", pane_bytes(&sent));
}

#[test]
fn the_view_asks_for_a_redraw_and_the_badge_is_gone_after_an_unbound_key_without_another_event() {
    // 위 시험이 재는 반환값이 **실제 창의 무효화**로 이어지는지 — 그리고 그 다음 프레임에 배지가
    // 없는지를 진짜 `handle_action` 길로 잰다. 다른 이벤트(서버 출력·시계)는 하나도 안 먹인다.
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    for (enter, mode, strays) in stray_keys_by_mode() {
        for stray in strays {
            let badge = mode.badge().expect("배지가 없다");
            let (invalidated, painted) = warpui::App::test((), move |mut app| async move {
                let (mut view, tx, _sent) = harness();
                tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
                view.pump_headless();
                view.handle_key(enter.0, enter.1);
                assert_eq!(view.mode.mode(), mode, "전제가 깨졌다");
                let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
                let mut presenter = Presenter::new(window_id);
                let mut updated = EntityIdSet::default();
                updated.insert(app.root_view_id(window_id).unwrap());
                let invalidation = WindowInvalidation { updated, ..Default::default() };
                app.update(move |ctx| {
                    presenter.invalidate(invalidation.clone(), ctx);
                    let before = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
                    assert!(
                        before.painted_texts().any(|t| t.text == badge),
                        "{mode:?} 배지가 처음부터 안 그려졌다 — 단언이 공허해진다"
                    );
                    // ⚠ 창 무효화(`has_window_invalidations`)로는 못 잰다 — 창을 띄우는 순간 이미 걸려
                    //   있고 헤드리스에는 비우는 공개 길이 없다(그래서 늘 참 = 공허). `notify` 를 부른
                    //   자리의 계수로 잰다.
                    let invalidated = handle.update(ctx, |v, vc| {
                        let before = v.notified_for_test;
                        v.handle_action(&ViewAction::RawKey(stray.0, stray.1), vc);
                        v.notified_for_test > before
                    });
                    presenter.invalidate(invalidation, ctx);
                    let after = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
                    let painted: Vec<String> = after.painted_texts().map(|t| t.text.clone()).collect();
                    (invalidated, painted)
                })
            });
            assert!(
                invalidated,
                "{mode:?} 에서 {stray:?} 로 모드가 풀렸는데 뷰가 다시 그리기를 안 청했다 — 배지가 다음 이벤트까지 남는다"
            );
            assert!(
                !painted.iter().any(|t| t == badge),
                "{mode:?} 에서 {stray:?} 뒤 프레임에 배지가 남았다: {painted:?}"
            );
        }
    }
}

/// ⛔ **지금 배지 넷은 전부 «버튼»이다 — 토글이 하나도 없다**(pytmux-377).
///
/// 종전에는 `⇕`(터치 스크롤)가 유일한 토글이었고, 그 옆에 *"켜졌으면 배지가 그렇게
/// 말한다"*(§10-21ⓧ)를 재는 짝 오라클이 있었다. 그 배지를 걷었으므로 여기 남는 것은
/// **반쪽뿐**이다 — 누르면 화면이 열리는 버튼은 켜짐을 말할 것이 없다.
///
/// ⚠ 토글 배지를 새로 들이면 `badge_is_on` 이 **그것만은 `true`** 로 답해야 하고, 그때
/// 이 시험은 그 배지를 목록에서 빼고 짝 오라클을 되살리는 자리다(색 규약은 바로 아래
/// `on_and_picked_are_different_pictures` 가 그대로 지키고 있다).
#[test]
fn a_button_badge_is_never_on() {
    let (view, _tx, _sent) = harness();
    for badge in [base::Badge::Notices, base::Badge::Host, base::Badge::Clock, base::Badge::Calendar] {
        assert!(!view.badge_is_on_for_test(badge), "{badge:?} 가 켜짐으로 나온다");
    }
}

#[test]
fn on_and_picked_are_different_pictures() {
    // ⚠ FOCUS 는 "키보드가 이것을 고르고 있다"이고 반전은 "켜져 있다"다. 색이 같으면
    //   그 둘이 한 그림이 되어 어느 쪽인지 알 수 없다.
    assert_ne!(theme::INVERT_BG, theme::FOCUS);
    // 반전 칩은 배경 위에 글자를 빼낸다 — 둘이 같으면 글자가 안 보인다.
    assert_ne!(theme::INVERT_BG, theme::INVERT_FG);
}

// ── Alt+Tab 동선(§10-21ⓕ·ⓔ2·ⓕ2) ────────────────────────────────────────────
//
// 셋이 한 이야기다: 스위처를 열면 커서가 **다음 탭**에 있고(ⓔ2), `Ctrl` 을 쥔 채 `Tab`
// 으로 돌며(ⓕ2), 짧게 눌렀다 떼면 그것이 곧 "다음 탭으로"다(ⓕ).

#[test]
fn the_switcher_opens_on_the_next_tab_not_the_first() {
    // 정본이 일부러 그렇게 한다 — `esc Tab Enter` 가 곧 "다음 탭으로 전환"이어야 한다.
    let (mut view, tx, _sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::ShowTabs);
    assert_eq!(view.screens.top(), Some(base::screens::Screen::Tabs));
    assert_eq!(view.screens.selected(), 1, "첫 선택이 '다음 탭'이 아니다");
}

#[test]
fn a_single_tab_does_not_open_the_switcher() {
    // 고를 것이 없는 목록을 띄우는 것은 "아무 일도 안 일어난다"와 같다(정본과 같은 규칙).
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "하나", "active": true},
        ]}))
        .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    view.apply_action_for_test(base::Action::ShowTabs);
    assert_eq!(view.screens.top(), None, "탭이 하나뿐인데 스위처가 열렸다");
}

#[test]
fn ctrl_tab_is_the_switcher_chord() {
    assert_eq!(SessionView::tab_switch_chord(&ks("tab", true, false, false)), Some(true));
    assert_eq!(
        SessionView::tab_switch_chord(&ks("tab", true, false, true)),
        Some(false),
        "Shift 가 섞이면 뒤로다"
    );
    // 평범한 Tab 은 **패널의 것**이다(셸 자동완성) — 가로채면 조용히 사라진다.
    assert_eq!(SessionView::tab_switch_chord(&ks("tab", false, false, false)), None);
    assert_eq!(SessionView::tab_switch_chord(&ks("tab", true, true, false)), None);
    assert_eq!(SessionView::tab_switch_chord(&ks("a", true, false, false)), None);
}

#[test]
fn holding_ctrl_walks_the_list_and_releasing_confirms() {
    // ★ 이것이 ⓕ2 의 전부다: 쥔 채 돌고, 떼면 확정.
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.alt_tab_step_for_test(true); // Ctrl+Tab — 열리고 커서는 '다음 탭'
    assert_eq!(view.screens.top(), Some(base::screens::Screen::Tabs));
    assert_eq!(view.screens.selected(), 1);
    view.alt_tab_step_for_test(true); // 쥔 채 한 번 더 — 한 줄 아래
    assert_eq!(view.screens.selected(), 2, "쥔 채 누른 Tab 이 목록을 안 움직였다");
    view.release_ctrl(); // 뗌 = 확정
    view.pump_headless();
    assert_eq!(view.screens.top(), None, "떼도 판이 안 닫혔다");
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { .. }))),
        "확정했는데 탭 전환이 안 나갔다: {out:?}"
    );
}

#[test]
fn a_quick_ctrl_tab_is_just_next_tab() {
    // ⓕ 의 동작은 ⓕ2 에서 **저절로** 나온다 — 열자마자 커서가 다음 탭이므로.
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.alt_tab_step_for_test(true);
    view.release_ctrl();
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let picked = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::SelectWindow { index, .. }) => Some(*index),
        _ => None,
    });
    assert_eq!(picked, Some(1), "짧게 눌렀다 뗀 것이 '다음 탭'이 아니다: {out:?}");
}

#[test]
fn releasing_ctrl_without_holding_does_nothing() {
    // 평소에 Ctrl 을 떼는 일은 흔하다 — 그때마다 무언가 일어나면 안 된다.
    let (mut view, tx, _sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(!view.release_ctrl());
    assert_eq!(view.screens.top(), None);
}

// ── 패널 커서(§10-21ⓒ) ───────────────────────────────────────────────────────
//
// 배선이 **통째로 없던** 자리다: 서버는 `screen` 마다 커서를 통째로 주는데 뷰가 그 값을
// 한 번도 안 읽었다. 그래서 여기서 재는 것은 "그 값이 화면 칸으로 옮겨지나"다.
//
// ⚠ **그림 자체는 이 하네스가 못 잰다.** 시험 글꼴은 칸 폭이 0이라 오버레이의 paint 가
// `cw <= 0.5` 가드에서 돌아간다(스플리터·테두리도 같은 이유로 여기서 안 그려진다) —
// 그 층은 `client/CLAUDE.md` 가 적은 대로 **라이브 스크린샷이** 잡는다. 여기서는 그
// 앞 단계(어느 칸인가)를 못 박는다.

fn screen_with_cursor(col: u16, row: u16) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO", {}]]], "cursor": [col, row], "wrap": [], "top": 0
    }))
    .unwrap()
}

#[test]
fn the_cursor_lands_on_the_cell_the_server_named() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let cur = view.cursor_cell().expect("커서를 안 그린다 — 서버가 준 값을 아무도 안 읽는다");
    // 이 패널은 (0,0) 에서 시작하므로 패널 안 좌표가 곧 캔버스 좌표다.
    assert_eq!((cur.x, cur.y), (3, 2));
}

#[test]
fn the_cursor_follows_the_pane_offset() {
    // 패널이 캔버스 안쪽에 있으면 그만큼 밀려야 한다 — 안 밀면 분할했을 때 커서가
    // 왼쪽 패널에 나타난다(그 증상이 곧 ⓨ 의 모양이라 여기서 못 박는다).
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 1,
        "panes": [{"id": 1, "x": 10, "y": 4, "w": 20, "h": 5, "title": "sh", "active": true}]
    }))
    .unwrap();
    let (mut view, tx, _sent) = harness();
    for msg in [layout, screen_with_cursor(2, 1)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let cur = view.cursor_cell().unwrap();
    assert_eq!((cur.x, cur.y), (12, 5));
}

#[test]
fn no_cursor_while_a_panel_is_open() {
    // 판이 떠 있는 동안 키는 그 판의 것이다 — 그때 패널 커서를 그리면 "여기 치면
    // 들어간다"는 거짓말이 된다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(1, 1)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.cursor_cell().is_some(), "먼저 그려지고 있어야 뜻이 있는 단언이다");
    view.screens.open(base::screens::Screen::Keys);
    assert!(view.cursor_cell().is_none());
}

#[test]
fn a_cursor_outside_the_pane_is_not_drawn() {
    // 밀린 자리에 상자를 그리면 그것이 새 거짓말이 된다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(200, 0)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.cursor_cell().is_none());
}

// ── 커서 모양·색·깜빡임(`pytmux/pytmux-161`) ─────────────────────────────────
//
// 제보는 "외곽선 네모 한 가지로 **고정**"이었다. 그래서 재는 것 셋이다:
// ⑴ 설정한 모양·색이 그리는 쪽까지 **실제로 간다** ⑵ 채운 네모는 오버레이가 아니라
// **캔버스가 반전으로** 낸다(덮어 칠하면 그 글자를 못 읽는다) ⑶ 깜빡임이 반주기마다
// 뒤집히고 **껐을 때 켜진 채로 남는다**.
//
// ⛔ ⑵ 를 부정 단언("오버레이가 안 그린다")으로만 두면 아무 데서도 안 그려도 통과한다.
//    `cursor_block_cell` 이 **어느 칸을 반전할지**를 직접 본다.

#[test]
fn the_configured_shape_and_color_reach_the_thing_that_draws_them() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 기본은 종전 그대로 — 외곽선 네모 · 테마색(`None`).
    let cur = view.cursor_cell().expect("기본에서도 커서는 그려진다");
    assert_eq!(cur.style, crate::splitter::CursorStyle::Hollow);
    assert_eq!(cur.color, None, "빈 색 이름은 테마 그대로다");

    view.config.cursor_style = "bar".into();
    view.config.cursor_color = "#ff8800".into();
    let cur = view.cursor_cell().expect("모양을 바꿨다고 커서가 사라지면 안 된다");
    assert_eq!(cur.style, crate::splitter::CursorStyle::Bar);
    assert!(cur.color.is_some(), "설정한 색이 그리는 쪽까지 안 간다");
}

#[test]
fn the_font_command_asks_with_the_current_family_as_the_ghost() {
    // pytmux-678 — `font` 는 설정 화면의 글꼴 줄과 같은 물음을 띄운다(지금 값이 흐린 제안).
    let (mut view, _tx, _sent) = harness();
    view.config.font_family = "D2Coding".into();
    assert!(view.run_command_line("font"));
    assert_eq!(view.screens.top(), Some(Screen::Prompt), "물음이 안 떴다");
    assert_eq!(view.screens.asking(), Some(base::Prompt::FontFamily));
}

#[test]
fn typing_in_the_font_prompt_completes_from_installed_families() {
    // 「폰트를 타이핑할 때 자동완성 되어야 합니다」(2026-11-30) — 글꼴 물음은 이력 대신 이 상자의
    // 글꼴 이름을 후보로 받는다. `Cons` + Tab → `Consolas`. 상자마다 깔린 것이 달라 목록은 심는다.
    let (mut view, _tx, _sent) = harness();
    view.font_names = Some(vec!["Cascadia Mono".into(), "Consolas".into(), "D2Coding".into()]);
    assert!(view.run_command_line("font"));
    for c in "Cons".chars() {
        view.handle_key(Key::Char(c), Mods::NONE);
    }
    assert_eq!(view.screens.prompt_matches(), vec!["Consolas"], "글꼴 이름이 후보로 안 섰다");
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "Consolas");
}

#[test]
fn the_cjk_font_setting_is_a_text_row_with_its_own_completing_prompt() {
    // 한글·CJK 글꼴은 설정 화면의 자유 입력 줄이고, 그 물음도 같은 자동완성을 탄다.
    let row = base::config::SETTINGS
        .iter()
        .find(|s| s.key == "font-family-cjk")
        .expect("한글·CJK 글꼴 줄이 없다");
    assert!(matches!(row.kind, base::config::SettingKind::Text(base::Prompt::FontFamilyCjk)));
    let (mut view, _tx, _sent) = harness();
    view.font_names = Some(vec!["D2Coding".into(), "Malgun Gothic".into()]);
    view.screens.ask_with_ghost(base::Prompt::FontFamilyCjk, "");
    view.handle_key(Key::Char('d'), Mods::NONE);
    assert_eq!(view.screens.prompt_matches(), vec!["D2Coding"]);
}

fn switch_hold_layout(panes: &[i64]) -> ServerMessage {
    let panes: Vec<_> = panes
        .iter()
        .enumerate()
        .map(|(index, id)| serde_json::json!({"id": id, "x": index * 10, "y": 0, "w": 10, "h": 2}))
        .collect();
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": panes.len() * 10, "rows": 2,
        "active": panes[0]["id"], "panes": panes
    }))
    .unwrap()
}

fn switch_hold_screen(pane: i64, text: &str, switch: Option<u64>) -> ServerMessage {
    let mut msg = serde_json::json!({"t": "screen", "pane": pane, "rows": [[[text, {}]]]});
    if let Some(id) = switch {
        msg["switch"] = id.into();
    }
    serde_json::from_value(msg).unwrap()
}

fn switch_hold_status(wid: i64, id: u64, nudged: &[i64]) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "wid": wid, "name": "tab", "active": true}],
        "switch_redraw": {"id": id, "wid": wid, "nudged": nudged}
    }))
    .unwrap()
}

fn held_tab_switch(panes: &[i64]) -> SessionView {
    let (mut view, _tx, _sent) = harness();
    view.state.hold_switches();
    view.state.apply(switch_hold_layout(&[1]));
    view.state.apply(switch_hold_screen(1, "old", None));
    assert!(!view.state.apply(switch_hold_layout(panes)));
    for &pane in panes {
        assert!(!view.state.apply(switch_hold_screen(pane, "stale", None)));
    }
    view
}

#[test]
fn switch_hold_waits_for_both_panes_and_forty_ms_of_quiet() {
    let mut view = held_tab_switch(&[7, 8]);
    view.state.apply(switch_hold_status(2, 11, &[7, 8]));
    assert_eq!(view.state.held_count(), Some(3), "status가 화면 큐에 들어갔다");
    assert_eq!(view.state.tabs().active().and_then(|tab| tab.wid), Some(2));
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)));

    assert!(!view.state.apply(switch_hold_screen(7, "first", Some(11))));
    assert!(!view.tick_switch_hold(at(10)));
    assert!(!view.tick_switch_hold(at(50)), "한 패널만 왔는데 놓았다");

    assert!(!view.state.apply(serde_json::from_value(serde_json::json!({
        "t": "screen-delta", "pane": 8, "switch": 11, "rows": [[0, [["last", {}]]]]
    })).unwrap()));
    assert!(!view.tick_switch_hold(at(65)), "마지막 증거가 오자마자 놓았다");
    assert!(!view.tick_switch_hold(at(104)));
    assert_eq!(view.state.compose_pane(1).as_ref().map(|rows| rows[0].trim()), Some("old"));
    assert!(view.state.compose_pane(7).is_none());
    assert!(view.tick_switch_hold(at(105)));
    assert_eq!(view.state.compose_pane(7).as_ref().map(|rows| rows[0].trim()), Some("first"));
    assert_eq!(view.state.compose_pane(8).as_ref().map(|rows| rows[0].trim()), Some("last"));
    assert!(view.state.compose_pane(1).is_none());
    assert!(!view.tick_switch_hold(at(106)), "최종 화면을 두 번 표시했다");
}

#[test]
fn switch_hold_without_evidence_releases_at_120_ms_of_quiet() {
    for nudged in [None, Some(&[][..]), Some(&[7][..])] {
        let mut view = held_tab_switch(&[7]);
        if let Some(nudged) = nudged {
            view.state.apply(switch_hold_status(2, 11, nudged));
        }
        let start = Instant::now();
        let at = |ms| start + std::time::Duration::from_millis(ms);
        assert!(!view.tick_switch_hold(at(0)));
        assert!(!view.state.apply(switch_hold_screen(7, "new", None)));
        assert!(!view.tick_switch_hold(at(5)));
        assert!(!view.tick_switch_hold(at(124)));
        assert!(view.tick_switch_hold(at(125)));
    }
}

fn switch_hold_status_idle(wid: i64, id: u64, nudged: &[i64], idle: &[i64]) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "wid": wid, "name": "tab", "active": true}],
        "switch_redraw": {"id": id, "wid": wid, "nudged": nudged, "idle": idle}
    }))
    .unwrap()
}

/// pytmux-939: 셸 프롬프트만 든 탭 — 서버가 아무 패널도 안 흔들었다고 `idle` 로 밝히면
/// 전환 full + status 가 온 그 펌프에서 바로 보인다(종전: 넛지 뒤 출력이 없어 120ms 폴백).
#[test]
fn switch_hold_releases_at_once_when_the_server_nudged_nothing() {
    let mut view = held_tab_switch(&[7, 8]);
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)), "표식이 오기 전에 놓았다");
    view.state.apply(switch_hold_status_idle(2, 11, &[], &[7, 8]));
    assert!(view.tick_switch_hold(at(1)), "기다릴 다시 그리기가 없는데 붙잡았다");
    assert_eq!(view.state.compose_pane(7).as_ref().map(|rows| rows[0].trim()), Some("stale"));
    assert!(view.state.compose_pane(1).is_none(), "옛 탭이 남았다");
    assert!(!view.tick_switch_hold(at(2)), "새 탭을 두 번 표시했다");
}

/// 대조군(pytmux-939) — 셸 패널이 섞인 탭은 흔든 앱 패널의 증거 + 40ms 를 그대로 기다리고,
/// `idle` 칸이 없는 옛 서버의 `nudged: []` 는 120ms 폴백 그대로다.
#[test]
fn switch_hold_with_an_idle_pane_still_waits_for_the_nudged_one() {
    let mut view = held_tab_switch(&[7, 8]);
    view.state.apply(switch_hold_status_idle(2, 11, &[7], &[8]));
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)));
    assert!(!view.tick_switch_hold(at(110)), "앱 패널의 증거 없이 놓았다");
    assert!(!view.state.apply(switch_hold_screen(7, "redrawn", Some(11))));
    assert!(!view.tick_switch_hold(at(115)), "증거가 오자마자 놓았다(40ms 정숙)");
    assert!(!view.tick_switch_hold(at(154)));
    assert!(view.tick_switch_hold(at(155)));
    assert_eq!(view.state.compose_pane(7).as_ref().map(|rows| rows[0].trim()), Some("redrawn"));
}

/// pytmux-939: 앞 전환의 «기다릴 것 없음» 이 남은 채 다음 탭의 배치가 같은 펌프에 오면, 그
/// 배치만 든 채로 놓지 않는다 — 다음 탭의 표식(또는 폴백)을 기다린다.
#[test]
fn switch_hold_does_not_release_a_later_switch_on_an_earlier_idle_marker() {
    let mut view = held_tab_switch(&[7]);
    view.state.apply(switch_hold_status_idle(2, 11, &[], &[7]));
    assert!(!view.state.apply(switch_hold_layout(&[9])));
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)), "다음 탭의 배치만 든 채로 놓았다");
    assert!(!view.state.apply(switch_hold_screen(9, "nine", None)));
    assert!(!view.tick_switch_hold(at(5)));
    view.state.apply(switch_hold_status_idle(3, 12, &[], &[9]));
    assert!(view.tick_switch_hold(at(6)));
    assert_eq!(view.state.compose_pane(9).as_ref().map(|rows| rows[0].trim()), Some("nine"));
}

#[test]
fn switch_hold_releases_at_600_ms_during_continuous_output() {
    let mut view = held_tab_switch(&[7]);
    view.state.apply(switch_hold_status(2, 11, &[7]));
    assert!(!view.state.apply(switch_hold_screen(7, "new", Some(11))));
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)));
    for ms in (30..600).step_by(30).chain([599]) {
        assert!(!view.state.apply(switch_hold_screen(7, "running", None)));
        assert!(!view.tick_switch_hold(at(ms)), "{ms}ms에 일찍 놓았다");
    }
    assert!(view.tick_switch_hold(at(600)), "계속 출력하는 패널을 600ms에 놓지 않았다");
}

#[test]
fn switch_hold_ignores_late_evidence_when_switching_back() {
    let mut view = held_tab_switch(&[7]);
    view.state.apply(switch_hold_status(2, 11, &[7]));
    assert!(!view.state.apply(switch_hold_screen(7, "B", Some(11))));
    let start = Instant::now();
    let at = |ms| start + std::time::Duration::from_millis(ms);
    assert!(!view.tick_switch_hold(at(0)));

    assert!(!view.state.apply(switch_hold_layout(&[1])));
    assert!(!view.state.apply(switch_hold_screen(1, "stale A", None)));
    view.state.apply(switch_hold_status(1, 12, &[1]));
    assert!(!view.state.apply(switch_hold_screen(1, "late A", Some(10))));
    assert!(!view.tick_switch_hold(at(10)));
    assert!(!view.tick_switch_hold(at(50)), "앞서 A로 전환할 때의 id를 셌다");

    assert!(!view.state.apply(switch_hold_screen(1, "new A", Some(12))));
    assert!(!view.tick_switch_hold(at(60)));
    assert!(view.tick_switch_hold(at(100)));
    assert_eq!(view.state.compose_pane(1).as_ref().map(|rows| rows[0].trim()), Some("new A"));
}

#[test]
fn a_tab_switch_is_shown_once_after_the_new_tab_settles() {
    // 탭 전환 깜빡임 — 붙잡은 메시지 수가 SWITCH_QUIET 동안 멎어야 놓고(한 번에 보인다),
    // 앱이 쉬지 않고 그려도 SWITCH_MAX 에서는 놓는다.
    use super::{SWITCH_MAX, SWITCH_QUIET};
    let (mut view, _tx, _sent) = harness();
    view.state.hold_switches();
    let layout = |id: i64| {
        serde_json::from_value::<ServerMessage>(serde_json::json!({
            "t": "layout", "cols": 10, "rows": 2, "active": id,
            "panes": [{"id": id, "x": 0, "y": 0, "w": 10, "h": 2}]
        }))
        .unwrap()
    };
    let screen = |id: i64, text: &str| {
        serde_json::from_value::<ServerMessage>(serde_json::json!({
            "t": "screen", "pane": id, "rows": [[[text, {}]]], "cursor": [0, 0]
        }))
        .unwrap()
    };
    view.state.apply(layout(1));
    view.state.apply(screen(1, "old"));
    let t0 = Instant::now();
    assert!(!view.state.apply(layout(2)), "전환 배치가 곧바로 먹었다");
    view.state.apply(screen(2, "redrawing"));
    assert!(!view.tick_switch_hold(t0), "막 붙잡았는데 놓았다");
    // 앱이 다시 그리는 중 — 조각이 계속 오면 안 놓는다.
    view.state.apply(screen(2, "new"));
    assert!(!view.tick_switch_hold(t0 + SWITCH_QUIET / 2));
    assert_eq!(view.state.compose_pane(1).map(|r| r[0].trim().to_owned()), Some("old".into()));
    // 조각이 멎었다 → 한 번에 새 탭.
    assert!(view.tick_switch_hold(t0 + SWITCH_QUIET / 2 + SWITCH_QUIET), "멎었는데 안 놓았다");
    assert_eq!(view.state.compose_pane(2).map(|r| r[0].trim().to_owned()), Some("new".into()));

    // 상한 — 쉬지 않고 그려도 SWITCH_MAX 에서는 보인다.
    let t1 = Instant::now();
    view.state.apply(layout(3));
    let mut t = t1;
    let mut released = false;
    for i in 0..100 {
        view.state.apply(screen(3, &format!("{i}")));
        t += SWITCH_QUIET / 4;
        if view.tick_switch_hold(t) {
            released = true;
            break;
        }
    }
    assert!(released, "계속 그리는 탭이 영영 안 보였다");
    assert!(t - t1 <= SWITCH_MAX + SWITCH_QUIET, "상한을 넘겨 붙잡았다");
}

#[test]
fn the_cursor_is_filled_when_the_window_has_focus_and_hollow_when_not() {
    // pytmux-677: 포커스가 있으면 꽉 찬 네모(캔버스가 반전으로 낸다), 없으면 속 빈 네모.
    // 밑줄·막대를 고른 사람은 포커스가 있을 때 그 모양 그대로다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    use crate::splitter::CursorStyle;
    view.window_focus = Some(true);
    assert_eq!(view.cursor_cell().map(|c| c.style), Some(CursorStyle::Block));
    assert_eq!(view.cursor_block_cell(), Some((3, 2)), "채운 커서를 캔버스가 반전하지 않는다");
    view.window_focus = Some(false);
    assert_eq!(view.cursor_cell().map(|c| c.style), Some(CursorStyle::Hollow));
    assert_eq!(view.cursor_block_cell(), None, "포커스 없는데 칸을 채웠다");
    // 채운 네모를 고른 사람도 포커스가 없으면 속 빈 네모다(«여기 치면 안 들어간다»).
    view.config.cursor_style = "block".into();
    assert_eq!(view.cursor_cell().map(|c| c.style), Some(CursorStyle::Hollow));
    // 막대는 포커스가 있을 때 막대 그대로다.
    view.config.cursor_style = "bar".into();
    view.window_focus = Some(true);
    assert_eq!(view.cursor_cell().map(|c| c.style), Some(CursorStyle::Bar));
}

#[test]
fn an_unknown_shape_still_draws_something() {
    // 파서가 이미 어휘를 거르지만 설정 파일만이 이 값의 입구가 아니다(`set` 한 줄·
    // 설정 화면). 어느 길로 들어와도 커서가 사라지는 일은 없어야 한다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(1, 1)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.cursor_style = "blcok".into();
    let cur = view.cursor_cell().expect("모르는 낱말이 커서를 지웠다");
    assert_eq!(cur.style, crate::splitter::CursorStyle::Hollow);
}

#[test]
fn the_block_shape_is_drawn_by_the_canvas_not_by_the_overlay() {
    // ★ 오버레이는 캔버스를 **다 그린 뒤에** 얹힌다 — 거기서 칠하면 커서가 놓인 글자를
    //   못 읽는다. 그래서 채운 네모만 줄이 반전으로 낸다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert_eq!(view.cursor_block_cell(), None, "외곽선은 줄이 반전할 일이 없다");

    view.config.cursor_style = "block".into();
    assert_eq!(view.cursor_block_cell(), Some((3, 2)), "반전할 칸을 줄에 안 알린다");
    // 그리고 오버레이 쪽은 그 칸을 **안 칠한다**(모양으로 그 사실이 말해진다).
    assert_eq!(
        view.cursor_cell().map(|c| c.style),
        Some(crate::splitter::CursorStyle::Block)
    );
}

#[test]
fn the_cursor_blinks_only_when_asked_and_comes_back_when_it_is_turned_off() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(1, 1)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 꺼져 있으면 아무리 재촉해도 안 뒤집힌다(종전 동작).
    assert!(!view.tick_cursor_blink_for_test(true));
    assert!(view.cursor_cell().is_some());

    view.config.cursor_blink = true;
    // 반주기가 아직 안 지났으면 그림이 안 바뀐다 — 30Hz 루프가 매 프레임 다시 그리면
    // 커서 하나 때문에 화면 전체를 초당 서른 번 그린다.
    assert!(!view.tick_cursor_blink_for_test(false), "주기 전에 뒤집혔다");
    assert!(view.tick_cursor_blink_for_test(true), "반주기가 지났는데 안 뒤집힌다");
    assert!(view.cursor_cell().is_none(), "「안 보임」 반주기인데 그린다");
    assert!(view.tick_cursor_blink_for_test(true));
    assert!(view.cursor_cell().is_some(), "다시 보이는 반주기로 안 돌아온다");

    // ⛔ 「안 보임」에서 껐는데 그대로 굳으면 커서가 **영영** 사라진다 — 되돌릴 입구는
    //    있어도, 커서 없는 화면에서 원인이 「깜빡임을 껐다」임을 알 길이 없다.
    assert!(view.tick_cursor_blink_for_test(true));
    assert!(view.cursor_cell().is_none(), "먼저 안 보이는 상태를 만들어야 뜻이 있다");
    view.config.cursor_blink = false;
    assert!(view.tick_cursor_blink_for_test(false), "껐는데 되살리지 않았다");
    assert!(view.cursor_cell().is_some(), "깜빡임을 껐는데 커서가 안 돌아온다");
}

// ── 커서 판(`cursor` · pytmux-375) ───────────────────────────────────────────
//
// 이 판이 새로 만든 것은 **화면이지 값이 아니다**(다섯은 이미 설정 화면에 있었다).
// 그래서 여기서 재는 것도 화면의 성질 넷이다: 입구가 실제로 여나 · 판이 고른 줄이 그
// 설정으로 옮겨지나 · 안 먹는 줄이 **정말로 안 먹나** · 제 것 아닌 키가 판을 안 닫나.

/// 커서 판이 떠 있는 뷰. `harness` 를 지나는 이유는 **설정 쓰기를 사물함으로 돌리려고**
/// 다(이 판의 키가 실제로 설정 파일을 고친다 — 안 돌리면 돌린 사람의 진짜 config 가 바뀐다).
fn cursor_panel() -> SessionView {
    let (mut view, _tx, _sent) = harness();
    view.pump_headless();
    // ★ **팔레트를 지난다** — 이 판에는 키가 없어서 팔레트가 유일한 입구다. 여기서
    //   `screens.open` 을 직접 부르면 「입구가 있나」는 한 번도 안 재진다.
    let entry = base::PALETTE
        .iter()
        .find(|e| e.name == "cursor")
        .expect("팔레트에 `cursor` 가 없다 — 이 판에 들어갈 길이 없다");
    assert!(view.apply_action(entry.action), "팔레트 줄이 아무 일도 안 했다");
    assert_eq!(view.screens.top(), Some(Screen::Cursor), "그 줄이 다른 판을 열었다");
    view
}

/// 커서 판에서 그 설정 줄이 몇 번째인가.
fn cursor_row_of(key: &str) -> usize {
    base::config::CURSOR_SETTINGS
        .iter()
        .position(|k| *k == key)
        .unwrap_or_else(|| panic!("커서 판에 {key} 줄이 없다"))
}

// ── N13 정보의 그림(pytmux-462) — 값은 서버 것, 표현만 ──────────────────────

/// RTT 표본을 몇 개 심고 상태 판을 연 뷰.
fn info_with_rtt(samples: &[f64]) -> SessionView {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let now = view.pinger.now();
    for (i, ms) in samples.iter().enumerate() {
        view.state.rtt_mut().sample(now - (samples.len() - i) as f64, ms / 1000.);
    }
    view
}

#[test]
fn the_rtt_graph_rows_are_found_by_asking_the_graph_not_by_reading_the_text() {
    // ⛔ 글자를 보고 「이건 그래프 같다」로 고르지 않는다 — 같은 그래프를 낸 함수의
    //    출력과 그대로 견준다. 표본이 없으면 그래프도 없고, 그때는 한 줄도 안 고른다.
    let view = info_with_rtt(&[]);
    let lines = proto::info::tabs(&view.state, "/tmp/x.sock", view.pinger.now());
    let server = lines.iter().find(|(name, _)| name.contains("서버")).expect("서버 탭이 없다");
    let (rows, _) = view.rtt_graph_rows(&server.1);
    assert!(rows.is_empty(), "표본이 없는데 그래프 줄을 골랐다");

    let view = info_with_rtt(&[12., 40., 8., 90., 30.]);
    let lines = proto::info::tabs(&view.state, "/tmp/x.sock", view.pinger.now());
    let server = lines.iter().find(|(name, _)| name.contains("서버")).expect("서버 탭이 없다");
    let (rows, first) = view.rtt_graph_rows(&server.1);
    assert_eq!(
        rows.len(),
        proto::rtt::GRAPH_H,
        "그래프 줄 수가 {} 가 아니다",
        proto::rtt::GRAPH_H
    );
    assert!(rows.contains(&first), "첫 줄이 목록에 없다");
    // 고른 줄이 실제로 **막대 글자**를 든 줄이라야 한다(자리를 한 칸 밀면 여기서 죽는다).
    let picked = &server.1[first];
    assert!(
        picked.chars().any(|c| "▁▂▃▄▅▆▇█┄".contains(c)),
        "고른 줄이 그래프 줄이 아니다: {picked:?}"
    );
}

#[test]
fn one_rule_makes_both_the_bars_and_the_block_characters() {
    // ⛔ 채우는 규칙이 두 벌이면 GUI 의 막대와 정본의 글자가 **다른 높이**를 말한다.
    //    글자 그래프는 이제 `graph_cells` 를 접어 쓰므로 그럴 길이 없다 — 그 사실을
    //    같은 자료로 두 번 물어 잰다.
    let view = info_with_rtt(&[12., 40., 8., 90., 30.]);
    let now = view.pinger.now();
    let data = view
        .state
        .rtt()
        .graph_data(now, proto::rtt::GRAPH_W, proto::rtt::GRAPH_H)
        .expect("표본을 넣었는데 그래프가 없다");
    let grid = proto::rtt::graph_cells(&data, proto::rtt::GRAPH_W, proto::rtt::GRAPH_H);
    let text = view
        .state
        .rtt()
        .graph_lines(now, proto::rtt::GRAPH_W, proto::rtt::GRAPH_H)
        .expect("글자 그래프가 없다");
    const BLOCKS: [char; 9] = [' ', '▁', '▂', '▃', '▄', '▅', '▆', '▇', '█'];
    for (r, row) in grid.iter().enumerate() {
        // 글자 줄은 축 여섯 칸을 앞에 둔다(제목 한 줄 뒤가 첫 막대 줄이다).
        let cells: Vec<char> = text[r + 1].chars().skip(6).collect();
        for (c, cell) in row.iter().enumerate() {
            if cell.gap || cell.on_threshold {
                continue; // 그 자리는 글자 쪽이 축·빈칸 표기를 따로 쓴다
            }
            assert_eq!(
                cells[c],
                BLOCKS[cell.eighths as usize],
                "줄 {r} 칸 {c}: 막대와 글자가 다른 높이를 말한다"
            );
        }
    }
}

#[test]
fn the_graph_row_draws_bars_and_keeps_its_axis_number() {
    // 양성 오라클 — 막대가 실제로 늘고, 축의 **숫자는 남는다**(값을 그림으로 바꾸면
    // 정확한 값을 잃는다 · 사용량 막대와 같은 판단).
    let view = info_with_rtt(&[12., 40., 8., 90., 30.]);
    let lines = proto::info::tabs(&view.state, "/tmp/x.sock", view.pinger.now());
    let server = lines.iter().find(|(name, _)| name.contains("서버")).unwrap();
    let (rows, first) = view.rtt_graph_rows(&server.1);
    assert!(!rows.is_empty(), "그래프가 없다 — 이 오라클이 잴 것이 없다");
    let axis: String = server.1[first].chars().take(6).collect();
    assert!(
        axis.chars().any(|c| c.is_ascii_digit()),
        "축에 숫자가 없다: {axis:?}"
    );
}

#[test]
fn the_graph_rows_are_actually_swapped_for_bars() {
    // ⛔ **「호출 제거」 뮤테이션**(시계·달력의 짝). 위 오라클들은 줄을 **고르는** 함수와
    //    막대를 **만드는** 함수를 각각 재는데, 본문 루프에서 그 둘을 잇는 갈래를 지우면
    //    화면은 종전 글자 그래프로 조용히 되돌아가고 전부 초록이다.
    const VIEW: &str = include_str!("session_view.rs");
    assert!(
        VIEW.contains("None if spark.contains(&(row - actions.len())) =>"),
        "본문 루프가 그래프 줄을 막대로 안 바꾼다 — 만드는 함수가 멀쩡해도 화면은 글자다"
    );
    assert!(
        VIEW.contains("self.rtt_spark_row("),
        "막대를 그리는 함수를 아무도 안 부른다"
    );
}

#[test]
fn the_prompt_history_candidates_are_already_native_rows() {
    // pytmux-462 의 「프롬프트 이력 바 — 표현 확인 필요」에 대한 답이다.
    // 우리 후보 목록은 **글자 바가 아니라 줄 위젯**이다(고른 줄이 배경으로 말한다) —
    // 그 사실을 재서, 다음 사람이 「아직 글자 바다」로 다시 열지 않게 한다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.screens.ask(base::screens::Prompt::RenameTab, "");
    view.screens
        .set_prompt_history(vec!["build".into(), "buildall".into()]);
    view.handle_key(Key::Char('b'), Mods::NONE);
    let matches = view.screens.prompt_matches();
    assert!(!matches.is_empty(), "후보가 안 좁혀졌다 — 이 오라클이 잴 것이 없다");
    // 후보 하나하나가 **제 줄**로 그려진다(한 덩어리 글자 바가 아니다).
    let painted = painted_after_setup(vec![layout_one_pane()], &[], |v| {
        v.screens.ask(base::screens::Prompt::RenameTab, "");
        v.screens
            .set_prompt_history(vec!["build".into(), "buildall".into()]);
        v.handle_key(Key::Char('b'), Mods::NONE);
    });
    for cand in ["build", "buildall"] {
        assert!(
            painted.iter().any(|t| t.contains(cand)),
            "후보 {cand:?} 가 제 줄로 안 떴다: {painted:?}"
        );
    }
}

// ── N12 크롬 마감(pytmux-461) — 글자로 말하던 것을 그림으로 ─────────────────
//
// ⛔ 재는 것은 **그림이 실제로 늘었나**다. 색만 재면 「색은 맞는데 아무것도 안 그렸다」를
//    못 잡는다(이 절 머리말의 그 함정).

/// 탭 하나짜리 status — `claude` 집계를 실어 보낸다.
fn tabs_with_claude(state: Option<&str>, done: bool) -> ServerMessage {
    let mut tab = serde_json::json!({
        "index": 0, "name": "sh", "active": false, "claude_done": done
    });
    if let Some(s) = state {
        tab["claude"] = serde_json::json!(s);
    }
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [tab, {"index": 1, "name": "other", "active": true}],
    }))
    .unwrap()
}

/// 이 프레임에 그려진 **면**의 수(획·점·알약).
fn shape_count(messages: Vec<ServerMessage>) -> usize {
    painted_scene(messages, &[], |scene| {
        scene.layers().flat_map(|l| l.rects.iter()).count()
    })
}

#[test]
fn the_claude_state_becomes_an_icon_not_a_glyph() {
    // 정본은 `○`·`◐`·`⊘` 를 **글자**로 찍는다. 우리는 같은 뜻을 그림으로 그린다 —
    // 그래서 상태가 오면 면이 늘고, 셋이 **서로 다른 그림**이라야 한다.
    let none = shape_count(vec![layout_one_pane(), tabs_with_claude(None, false)]);
    let idle = shape_count(vec![layout_one_pane(), tabs_with_claude(Some("idle"), false)]);
    let limit = shape_count(vec![layout_one_pane(), tabs_with_claude(Some("limit"), false)]);
    assert!(idle > none, "상태가 왔는데 아이콘이 안 늘었다({none} → {idle})");
    assert!(
        limit > idle,
        "`limit` 이 `idle` 과 같은 그림이다({idle} vs {limit}) — 「막혔다」의 막대가 없다"
    );
    // ⛔ 글리프를 **글자로** 찍지 않는다(정본의 글자를 흉내내면 그것은 TUI 재현이다).
    let painted = painted_after(
        vec![layout_one_pane(), tabs_with_claude(Some("busy"), false)],
        &[],
    );
    for glyph in ["○", "◐", "⊘"] {
        assert!(
            !painted.iter().any(|t| t.contains(glyph)),
            "정본 글리프를 글자로 찍고 있다: {glyph}"
        );
    }
}

/// pytmux-714: esc 로 끊긴 채인 탭(`interrupted`)은 idle 고리와 **다른 그림**(세로 막대 둘)이고,
/// 정본 글리프 `⏸` 를 글자로 찍지 않는다.
#[test]
fn an_interrupted_tab_draws_a_pause_icon_not_the_idle_ring() {
    let none = shape_count(vec![layout_one_pane(), tabs_with_claude(None, false)]);
    let idle = shape_count(vec![layout_one_pane(), tabs_with_claude(Some("idle"), false)]);
    let paused =
        shape_count(vec![layout_one_pane(), tabs_with_claude(Some("interrupted"), false)]);
    assert!(paused > none, "중단 상태가 왔는데 아이콘이 없다({none} → {paused})");
    assert_ne!(paused, idle, "중단이 idle 고리와 같은 그림이다");
    let painted = painted_after(
        vec![layout_one_pane(), tabs_with_claude(Some("interrupted"), false)],
        &[],
    );
    assert!(!painted.iter().any(|t| t.contains('⏸')), "정본 글리프를 글자로 찍고 있다");
}

#[test]
fn an_unknown_claude_state_draws_nothing_instead_of_guessing() {
    // 서버가 모르는 값을 보내면 **지어내지 않는다**.
    let none = shape_count(vec![layout_one_pane(), tabs_with_claude(None, false)]);
    let junk = shape_count(vec![layout_one_pane(), tabs_with_claude(Some("???"), false)]);
    assert_eq!(none, junk, "모르는 상태에 그림을 지어냈다");
}

#[test]
fn a_finished_tab_gets_a_dot_not_only_a_colour() {
    // ⛔ 색만으로 말하는 자리는 색각이 다른 사람에게 아무 말도 안 한다 —
    //    모양이 하나 더 있어야 한다(pytmux-461).
    let plain = shape_count(vec![layout_one_pane(), tabs_with_claude(None, false)]);
    let done = shape_count(vec![layout_one_pane(), tabs_with_claude(None, true)]);
    assert!(done > plain, "작업이 끝났는데 점이 안 붙었다({plain} → {done})");
}

#[test]
fn a_percentage_badge_grows_a_bar_and_keeps_its_number() {
    // 「얼마나 찼나」는 눈이 **길이**로 먼저 읽는다. 그래도 글자는 남긴다 —
    // 막대만 두면 정확한 값을 잃고 정본과 문구가 갈린다.
    let badge = |text: &str| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "plugin_badges": [{"name": "claude-code", "text": text, "style": {}, "theme": {}}],
        }))
        .unwrap()
    };
    let flat = shape_count(vec![layout_one_pane(), badge(" sonnet ")]);
    let meter = shape_count(vec![layout_one_pane(), badge(" 40% ")]);
    assert!(meter > flat, "퍼센트인데 막대가 안 생겼다({flat} → {meter})");
    let painted = painted_after(vec![layout_one_pane(), badge(" 40% ")], &[]);
    assert!(
        painted.iter().any(|t| t == "40%"),
        "막대를 넣으면서 숫자를 잃었다: {painted:?}"
    );
}

#[test]
fn a_number_that_is_not_a_percentage_gets_no_bar() {
    // ⛔ 「숫자가 있으면 퍼센트」로 접지 않는다 — 모델 이름·카운트다운도 숫자를 든다.
    assert_eq!(SessionView::percent_in("40%"), Some(0.4));
    assert_eq!(SessionView::percent_in("ctx 7%"), Some(0.07));
    assert_eq!(SessionView::percent_in("100%"), Some(1.0));
    assert_eq!(SessionView::percent_in("sonnet-4"), None);
    assert_eq!(SessionView::percent_in("3분"), None);
    assert_eq!(SessionView::percent_in("%"), None);
    // 상한을 넘겨 와도 막대가 칩 밖으로 안 자란다.
    assert_eq!(SessionView::percent_in("140%"), Some(1.0));
}

#[test]
fn the_pane_numbers_are_drawn_by_us_not_by_the_compositor() {
    // ⛔ 둘 다 그리면 같은 번호가 **두 벌** 뜬다. 뷰가 그린다고 알렸으므로 합성기는
    //    그 칸을 안 찍어야 하고, 대신 우리 배지가 막대를 낸다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(view.pane_number_badges().is_empty(), "안 켰는데 번호가 있다");
    assert!(view.state.toggle_pane_numbers(), "토글이 안 켰다");
    let badges = view.pane_number_badges();
    assert_eq!(badges.len(), 1, "패널 하나에 배지 하나가 아니다");
    // 합성기는 그 칸을 **안 찍는다**(캔버스에 번호 글자가 없다).
    let canvas = view.state.composite().expect("캔버스가 없다");
    let text: String = (0..canvas.size().1)
        .map(|y| {
            canvas
                .row_runs(y)
                .into_iter()
                .map(|(text, _)| text)
                .collect::<String>()
        })
        .collect();
    assert!(
        !text.contains('0'),
        "합성기가 번호를 아직 칸으로 찍는다 — 같은 번호가 두 벌 뜬다"
    );
    // 그리고 우리 배지가 실제로 막대를 낸다.
    let drawn = crate::splitter::SplitterOverlay::for_clock_test(Vec::new())
        .with_numbers(badges)
        .number_rects(vec2f(0., 0.), 9., 18.)
        .len();
    assert!(drawn > 1, "배지가 알약도 숫자도 안 그린다({drawn})");
}

#[test]
fn pane_numbers_close_after_the_canon_delay_and_swallow_a_non_digit() {
    // pytmux-610 관문 ①② — 정본 `_enter_display`(1.5초 타이머) · `_handle_display_key`(삼킴).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let t0 = std::time::Instant::now();
    view.set_key_clock_for_test(Some(t0));
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.handle_key(Key::Char('q'), Mods::NONE);
    assert!(view.state.pane_numbers(), "prefix q 가 번호를 안 띄웠다");
    view.set_key_clock_for_test(Some(t0 + std::time::Duration::from_millis(1400)));
    assert!(!view.tick_pane_numbers_for_test(), "1.5초 전에 닫혔다");
    view.set_key_clock_for_test(Some(t0 + std::time::Duration::from_millis(1500)));
    assert!(view.tick_pane_numbers_for_test(), "1.5초가 지났는데 안 닫혔다");
    assert!(!view.state.pane_numbers());
    // 다시 띄우고 글자 키 → 닫히고 **패널로 0 바이트**.
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.handle_key(Key::Char('q'), Mods::NONE);
    sent.lock().unwrap().clear();
    assert!(view.handle_key(Key::Char('x'), Mods::NONE));
    view.pump_headless();
    assert!(!view.state.pane_numbers(), "아무 키가 번호를 안 닫았다");
    assert!(pane_bytes(&sent).is_empty(), "번호가 뜬 동안의 글자가 패널로 샜다");
    // prefix 키도 「아무 키」다 — 닫고 삼킨다(prefix 모드로 안 간다).
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.handle_key(Key::Char('q'), Mods::NONE);
    view.handle_key(Key::Char('b'), Mods::CTRL);
    assert_eq!(view.mode.mode(), InputMode::Normal, "번호 위 prefix 가 prefix 모드를 열었다");
}

#[test]
fn held_escape_repeats_inside_the_debounce_window_are_dropped() {
    // pytmux-610 관문 ③(뷰 배선) — 60ms 안의 ESC 는 버리고, 그 밖의 더블탭은 산다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let t0 = std::time::Instant::now();
    let mut flips = 0;
    for i in 0..10u64 {
        view.set_key_clock_for_test(Some(t0 + std::time::Duration::from_millis(33 * i)));
        let before = view.mode.mode();
        view.handle_key(Key::Escape, Mods::NONE);
        flips += usize::from(view.mode.mode() != before);
    }
    assert_eq!(flips, 1, "쥔 ESC 가 모드를 {flips} 번 뒤집었다");
    view.set_key_clock_for_test(Some(t0 + std::time::Duration::from_secs(2)));
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Normal, "의도한 둘째 ESC 가 버려졌다");
    view.pump_headless();
    assert!(pane_bytes(&sent).is_empty());
}

// ── 네이티브 시계(pytmux-458 장치 · 459 그림) ────────────────────────────────
//
// ⛔ 여기서 재는 것은 **그림이 실제로 서나**다. 「상태를 받았다」로 초록을 만들면 그리기
// 배선이 통째로 빠져도 통과한다 — 이 저장소가 두 번 밟은 그 자리(§슬라이스 규칙 ①).

/// 서버가 네이티브 시계 상태를 실어 보내는 프레임.
fn native_clock_frame(time: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay",
        "dim": [1], "runs": [], "zones": [], "keys": [],
        "native": {"clock": {"1": {"time": time}}}
    }))
    .unwrap()
}

/// 종전(격자 글자) 시계 프레임 — 네이티브를 안 광고한 클라가 받는 그것.
fn run_clock_frame() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [1],
        "runs": [{"x": 2, "y": 1, "text": "12:34:56", "style": {}}],
        "zones": [], "keys": []
    }))
    .unwrap()
}

/// 그 시각의 시계가 **실제로 그리는 막대 수**.
///
/// ⚠ 씬에서 못 잰다 — 헤드리스 글꼴은 칸 폭이 0 이라 오버레이 그리기가 통째로
/// 건너뛰어진다(`SplitterOverlay::clock_rects` 머리말이 그 사정을 적는다). 그래서 뷰가
/// 만든 판을 **그리는 함수**에 진짜 칸 크기와 함께 넣어 같은 코드를 부른다.
fn clock_strokes(time: &str) -> usize {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(native_clock_frame(time)))).unwrap();
    view.pump_headless();
    crate::splitter::SplitterOverlay::for_clock_test(view.clock_faces())
        .clock_rects(vec2f(0., 0.), 9., 18.)
        .len()
}

#[test]
fn the_native_clock_actually_draws_something() {
    // 양성 오라클 — 「시계를 안 켜면 없다」만 재면 배선이 빠져도 통과한다.
    let none = {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        crate::splitter::SplitterOverlay::for_clock_test(view.clock_faces())
            .clock_rects(vec2f(0., 0.), 9., 18.)
            .len()
    };
    assert_eq!(none, 0, "시계를 안 켰는데 무언가 그려졌다");
    let some = clock_strokes("01:23:45");
    // 숫자 여섯 + 점 넷은 최소 이만큼을 낸다(`1` 이 획 둘로 가장 적다).
    assert!(
        some >= 6 * 2 + 4,
        "그려진 막대가 {some}뿐이다 — 숫자를 다 안 그렸다"
    );
}

#[test]
fn a_different_time_draws_a_different_number_of_strokes() {
    // ⛔ 「무언가 그렸다」로 접지 않는다 — **받은 글자를** 그렸나를 잰다.
    //    `11:11:11`(획 2×6) 과 `88:88:88`(획 7×6) 는 획 수가 정확히 갈린다.
    let few = clock_strokes("11:11:11");
    let many = clock_strokes("88:88:88");
    assert_eq!(
        many - few,
        6 * (7 - 2),
        "일곱 획 표대로 안 그렸다(1 은 획 둘 · 8 은 일곱): {few} vs {many}"
    );
}

#[test]
fn the_run_shaped_clock_still_paints_for_a_client_without_the_cap() {
    // 대조군 — 네이티브를 안 받는 프레임(종전 런)은 종전대로 **글자**로 뜬다.
    // 그래야 이 장치가 정본의 그림을 안 건드렸다고 말할 수 있다.
    let painted = painted_after(vec![layout_one_pane(), run_clock_frame()], &[]);
    assert!(
        painted.iter().any(|t| t.contains("12:34:56")),
        "격자 글자 시계가 안 떴다 — 네이티브 전환이 종전 경로를 깨뜨렸다: {painted:?}"
    );
}

#[test]
fn a_screen_on_top_hides_the_native_clock() {
    // 판이 캔버스를 덮는 자리라, 시계가 그 위로 뚫고 나오면 안 된다(한/영 배지와 같은 판단).
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(native_clock_frame("88:88:88")))).unwrap();
    view.pump_headless();
    assert!(!view.clock_faces().is_empty(), "판이 없을 때도 시계가 없다");
    view.screens.open(Screen::Keys);
    assert!(
        view.clock_faces().is_empty(),
        "판이 떠 있는데 시계가 그 위로 뚫고 나온다"
    );
}

#[test]
fn the_clock_faces_are_actually_handed_to_the_overlay() {
    // ⛔ **「호출 제거」 뮤테이션을 잡는 자리다.** 위 오라클들은 값을 만드는 함수
    //    (`clock_faces`)와 그리는 함수(`clock_rects`)를 각각 재는데, 그 둘을 **잇는 한
    //    줄**을 지우면 화면에서 시계가 사라진 채로 전부 초록이다 — 이 저장소가 두 번
    //    밟은 공허 통과가 정확히 그 모양이다.
    //
    //    ⚠ 씬에서 못 잰다: 헤드리스 글꼴은 칸 폭이 0 이라 `SplitterOverlay::paint` 가
    //    오버레이를 통째로 건너뛴다(그 함수의 `cw <= 0.5` 가드). 그래서 남는 오라클은
    //    **소스가 그 줄을 들고 있나**뿐이고, 그것을 이렇게 적어 둔다.
    const VIEW: &str = include_str!("session_view.rs");
    assert!(
        VIEW.contains(".with_clocks(self.clock_faces())"),
        "렌더가 시계 판을 오버레이에 안 넘긴다 — 그리는 함수가 멀쩡해도 화면에는 안 뜬다"
    );
    const OVERLAY: &str = include_str!("splitter.rs");
    assert!(
        OVERLAY.contains("self.paint_clock(origin, cw, ch, ctx);"),
        "오버레이가 시계를 그리는 함수를 안 부른다"
    );
    assert!(
        OVERLAY.contains("&& self.clocks.is_empty()"),
        "그릴 것이 시계뿐일 때 오버레이가 일찍 빠져나간다 — 그러면 시계만 안 뜬다"
    );
}

#[test]
fn the_clock_reads_the_time_from_the_server_not_from_this_box() {
    // ⛔ 클라가 제 시계를 읽으면 원격 세션에서 두 시각이 갈린다 — 그때 어느 쪽이
    //    맞는지 알 길이 없다. 서버가 보낸 글자가 **그대로** 판에 실려야 한다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(native_clock_frame("03:04:05")))).unwrap();
    view.pump_headless();
    let faces = view.clock_faces();
    assert_eq!(faces.len(), 1, "패널 하나에 시계 하나가 아니다");
    assert_eq!(faces[0].text, "03:04:05", "서버가 준 시각을 안 쓴다");
}

// ── 네이티브 달력(pytmux-460) ────────────────────────────────────────────────
//
// 시계와 갈리는 것 하나 — **per-client 상태가 왕복한다**. 그래서 재는 것도 하나 더 있다:
// 단추를 누르면 **서버로 나가나**(큐 오라클)와, 되받은 `offset` 을 **그대로 그리나**.

/// 달력이 실제로 그려지려면 **픽셀 자리**가 필요하다(패널 위에 얹는 위젯이라서).
/// 제품에서는 자리표가 그 값을 주지만 헤드리스에는 창이 없어 자리표가 없다 — 그래서
/// 오라클이 손으로 세운다. ⛔ 이 값을 안 세우면 위젯이 **정당하게** 안 그려지고,
/// 그때 붉는 것은 제품이 아니라 오라클이다.
fn measured(view: &mut SessionView) {
    view.note_cell_size(9., 18.);
    view.note_canvas_for_test(0., 40., 800., 600.);
}

/// 서버가 달력 상태를 실어 보내는 프레임.
fn native_calendar_frame(offset: i64, title: &str, today: i64) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay",
        "dim": [1], "runs": [], "zones": [], "keys": [],
        "native": {"calendar": {"1": {
            "offset": offset,
            "title": title,
            "heads": ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"],
            "weeks": [[0, 0, 1, 2, 3, 4, 5], [6, 7, 8, 9, 10, 11, 12]],
            "today": today,
        }}}
    }))
    .unwrap()
}

#[test]
fn the_native_calendar_paints_the_month_the_server_sent() {
    // 양성 오라클 — 「없으면 안 뜬다」만 재면 배선이 통째로 빠져도 통과한다.
    let plain = painted_after_setup(vec![layout_one_pane()], &[], measured);
    assert!(
        !plain.iter().any(|t| t == "2026-07"),
        "달력을 안 켰는데 달 제목이 떴다"
    );
    let painted = painted_after_setup(
        vec![layout_one_pane(), native_calendar_frame(-2, "2026-07", 0)],
        &[],
        measured,
    );
    assert!(
        painted.iter().any(|t| t == "2026-07"),
        "서버가 준 달이 안 떴다: {painted:?}"
    );
    for needle in ["Su", "Sa", "‹", "›"] {
        assert!(
            painted.iter().any(|t| t == needle),
            "{needle:?} 가 안 떴다 — 요일 머리와 화살표는 이 위젯의 알맹이다"
        );
    }
    // 이 달이 아닌 칸은 **빈 자리**다(정본과 같은 정보량 · 계획 §7 ②).
    assert!(
        painted.iter().any(|t| t == "12"),
        "달 격자의 날짜가 안 떴다: {painted:?}"
    );
}

#[test]
fn a_different_offset_paints_a_different_month() {
    // ⛔ 「무언가 그렸다」로 접지 않는다 — **받은 상태를** 그렸나를 잰다.
    let july = painted_after_setup(
        vec![layout_one_pane(), native_calendar_frame(-2, "2026-07", 0)],
        &[],
        measured,
    );
    let sept = painted_after_setup(
        vec![layout_one_pane(), native_calendar_frame(0, "2026-09", 3)],
        &[],
        measured,
    );
    assert!(july.iter().any(|t| t == "2026-07"), "{july:?}");
    assert!(sept.iter().any(|t| t == "2026-09"), "{sept:?}");
    assert!(
        !sept.iter().any(|t| t == "2026-07"),
        "달을 바꿨는데 옛 제목이 남았다 — 상태를 안 읽고 그리고 있다"
    );
}

#[test]
fn a_screen_on_top_hides_the_native_calendar() {
    let painted = painted_after_setup(
        vec![layout_one_pane(), native_calendar_frame(0, "2026-09", 3)],
        &[],
        |view| {
            measured(view);
            view.screens.open(Screen::Keys);
        },
    );
    assert!(
        !painted.iter().any(|t| t == "2026-09"),
        "판이 떠 있는데 달력이 그 위로 뚫고 나온다"
    );
}

#[test]
fn the_arrow_sends_the_name_the_server_gave_and_never_counts_months_itself() {
    // ⛔ **이 이슈의 관문이다.** 단추는 「이전/다음」이라는 이름만 올리고, 몇 달인지는
    //    서버가 정한다. 클라가 세면 상태가 두 벌이 되고 원격 보기·재접속에서 한쪽만
    //    되돌아간다(플러그인 설계 §4.2).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(native_calendar_frame(0, "2026-09", 3))))
        .unwrap();
    view.pump_headless();
    for _ in 0..2 {
        view.handle_action_for_test(ViewAction::OverlayAction {
            name: "calendar",
            pane: 1,
            act: "prev",
        });
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let asks: Vec<&Outgoing> = out
        .iter()
        .filter(|o| {
            matches!(
                o,
                Outgoing::Command(Command::PluginOverlayAction { name, act, .. })
                    if name == "calendar" && act == "prev"
            )
        })
        .collect();
    assert_eq!(asks.len(), 2, "`‹` 를 두 번 눌렀는데 나간 것이 {}: {out:?}", asks.len());
    // ⛔ **클라가 스스로 그린 달이 없다** — 되받기 전에는 서버가 준 그대로다.
    let painted = {
        let faces = view.calendar_month_for_test(1);
        faces.unwrap_or_default()
    };
    assert_eq!(
        painted, "2026-09",
        "단추를 눌렀다고 클라가 달을 혼자 넘겼다 — offset 은 서버 것이다"
    );

    // 서버가 되돌려준 상태로 그린다.
    tx.send(LinkEvent::Message(Box::new(native_calendar_frame(-2, "2026-07", 0))))
        .unwrap();
    view.pump_headless();
    assert_eq!(
        view.calendar_month_for_test(1).unwrap_or_default(),
        "2026-07",
        "되받은 상태를 안 그린다"
    );
}

#[test]
fn the_calendar_widgets_are_actually_handed_to_the_frame() {
    // ⛔ **「호출 제거」 뮤테이션을 잡는 자리다**(시계의 짝). 위 오라클들은 픽셀 자리를
    //    손으로 세우고 재므로, 그 자리를 못 재는 프레임에서 위젯이 정당하게 빠지는 것과
    //    **렌더가 아예 안 부르는 것**을 못 가른다.
    const VIEW: &str = include_str!("session_view.rs");
    assert!(
        VIEW.contains("for overlay in self.calendar_overlays()"),
        "렌더가 달력 위젯을 프레임에 안 넣는다 — 만드는 함수가 멀쩡해도 화면에는 안 뜬다"
    );
}

// ── `debug-stats` — GUI 가 **제 런타임**을 재는 판(pytmux-457) ─────────────────
//
// ⛔ 「판이 뜬다」로 초록을 만들지 않는다. 이 이슈의 관문은 *"판의 값이 실제로 움직인다는
// 오라클 — 값 없는 판을 초록으로 접지 않는다"* 다. 줄의 **모양**은 `base::diag` 의 시험이
// 재고, 여기서 재는 것은 ⑴ 팔레트가 그 판을 열고 ⑵ 그린 값이 **판에 실제로 뜨고**
// ⑶ 프레임을 더 그리면 **그 수가 는다** 셋이다.

/// `debug-stats` 판을 팔레트로 연 뷰.
fn debug_stats_panel() -> SessionView {
    let (mut view, _tx, _sent) = harness();
    view.pump_headless();
    let entry = base::PALETTE
        .iter()
        .find(|e| e.name == "debug-stats")
        .expect("팔레트에 `debug-stats` 가 없다 — 이 판에 들어갈 길이 없다");
    assert!(view.apply_action(entry.action), "팔레트 줄이 아무 일도 안 했다");
    assert_eq!(
        view.screens.top(),
        Some(Screen::DebugStats),
        "그 줄이 다른 판을 열었다"
    );
    view
}

#[test]
fn the_palette_is_the_way_into_the_debug_stats_panel() {
    let mut view = debug_stats_panel();
    // 같은 이름을 다시 부르면 닫힌다(판 토글 — 다른 판과 같은 손이다).
    let entry = base::PALETTE.iter().find(|e| e.name == "debug-stats").unwrap();
    view.apply_action(entry.action);
    assert_eq!(view.screens.top(), None, "같은 입구를 다시 눌렀는데 안 닫힌다");
}

#[test]
fn the_debug_stats_panel_paints_numbers_it_actually_measured() {
    // ⛔ 이 판이 **빈 껍데기가 아니다**를 재는 자리다.
    let painted = painted_after_setup(vec![layout_one_pane()], &[], |view| {
        let entry = base::PALETTE
            .iter()
            .find(|e| e.name == "debug-stats")
            .expect("팔레트에 `debug-stats` 가 없다");
        view.apply_action(entry.action);
    });
    let all = painted.join("\n");
    assert!(
        all.contains(&format!("pid {}", std::process::id())),
        "판에 이 프로세스의 pid 가 없다:\n{all}"
    );
    // 격자는 위 `layout_one_pane()` 이 정한 80×4 다 — 지어낸 값이 아니라 **받은 값**이다.
    assert!(all.contains("80×4"), "판이 지금 격자를 안 보인다:\n{all}");
    for needle in ["그린 프레임", "보낼 큐 깊이", "링크 RTT", "그린 칸"] {
        assert!(all.contains(needle), "{needle:?} 줄이 판에 없다:\n{all}");
    }
}

/// 프레임을 **두 번** 그리고 그때마다 판에 뜬 「그린 프레임」 줄을 돌려준다.
///
/// 위 `painted_scene_setup` 은 한 프레임만 세운다 — 이 이슈의 관문(*"프레임을 두 번
/// 돌리면 프레임 수가 는다"*)은 두 번이 필요해서 여기만 따로 짓는다.
fn frames_line_after_two_paints() -> (String, String) {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        let entry = base::PALETTE
            .iter()
            .find(|e| e.name == "debug-stats")
            .expect("팔레트에 `debug-stats` 가 없다");
        view.apply_action(entry.action);
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let root = app.root_view_id(window_id).unwrap();
        app.update(move |ctx| {
            let mut grab = || {
                let mut updated = EntityIdSet::default();
                updated.insert(root);
                presenter.invalidate(
                    WindowInvalidation { updated, ..Default::default() },
                    ctx,
                );
                let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
                scene
                    .painted_texts()
                    .map(|t| t.text.clone())
                    .find(|t| t.starts_with("  ") && t.contains("그린 프레임"))
                    .unwrap_or_default()
            };
            let first = grab();
            let second = grab();
            (first, second)
        })
    })
}

#[test]
fn drawing_one_more_frame_shows_up_in_the_panel() {
    // 이 이슈가 못박은 관문 그 줄 — *"프레임을 두 번 돌리면 프레임 수가 는다"*.
    // ⛔ 값 없는 판을 초록으로 접지 않는다: 두 줄이 **다르다**를 재고, 첫 줄이 비어
    //    있으면(= 판이 그 줄을 아예 안 그렸으면) 그것도 실패다.
    let (first, second) = frames_line_after_two_paints();
    assert!(!first.is_empty(), "판에 「그린 프레임」 줄이 아예 없다");
    assert_ne!(
        first, second,
        "프레임을 한 번 더 그렸는데 판이 세는 수가 그대로다: {first:?}"
    );
    assert!(first.contains('1'), "첫 프레임의 수가 1 이 아니다: {first:?}");
    assert!(second.contains('2'), "둘째 프레임의 수가 2 가 아니다: {second:?}");
}

#[test]
fn what_the_upstream_will_not_tell_us_is_named_not_zeroed() {
    // 글리프 캐시·씬 원소는 상류 스냅샷의 사유 필드라 크기를 못 얻는다. 그 사실을
    // **0 으로 적으면** 다음 사람이 「캐시가 비었다」로 읽는다 — 우리가 모르는 사실이다.
    let view = debug_stats_panel();
    let stats = view.runtime_stats();
    assert_eq!(stats.glyph_cache, None, "못 얻는 값을 얻은 척한다");
    assert_eq!(stats.scene_nodes, None, "못 얻는 값을 얻은 척한다");
    // 대신 우리가 아는 그리기 일의 크기는 **잰다**.
    assert!(stats.painted_cells.is_some(), "그린 칸도 못 잰다면 판이 비었다");
}

#[test]
fn the_palette_is_the_way_into_the_cursor_panel() {
    let mut view = cursor_panel();
    // 같은 이름을 다시 부르면 닫힌다(판 토글 — 다른 판과 같은 손이다).
    let entry = base::PALETTE.iter().find(|e| e.name == "cursor").unwrap();
    view.apply_action(entry.action);
    assert_eq!(view.screens.top(), None, "같은 입구를 다시 눌렀는데 안 닫힌다");
}

#[test]
fn the_configured_thickness_reaches_the_thing_that_draws_it() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 기본은 종전 상수(`splitter.rs` 의 옛 `CURSOR_PX`)와 같은 2px 다.
    assert_eq!(view.cursor_cell().expect("커서가 없다").thickness, 2.);
    view.config.cursor_thickness = 4.5;
    assert_eq!(
        view.cursor_cell().expect("두께를 바꿨다고 커서가 사라지면 안 된다").thickness,
        4.5,
        "설정한 두께가 그리는 쪽까지 안 간다"
    );
}

#[test]
fn the_cursor_panel_moves_the_setting_its_row_points_at() {
    let mut view = cursor_panel();
    // ⚠ 판 안 줄 번호는 0~4 이고 값 표(`SETTINGS`)의 색인은 그것과 **다르다**. 옮기는
    //   자리가 어긋나면 커서 두께를 누르는데 엉뚱한 설정이 바뀐다 — 그 자리를 잰다.
    let before = view.config.cursor_thickness;
    view.screens.select_row(cursor_row_of("cursor-thickness"));
    view.handle_key(Key::Right, Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Cursor), "값을 바꿨는데 판이 닫혔다");
    assert_eq!(
        view.config.cursor_thickness,
        before + base::config::CURSOR_THICKNESS_STEP,
        "→ 가 두께를 한 걸음 안 옮겼다"
    );
    // 그리고 **그 줄만** 움직인다 — 옆 줄이 함께 바뀌면 옮기는 자리가 밀린 것이다.
    let fresh = base::config::Config::default();
    assert_eq!(view.config.cursor_style, fresh.cursor_style);
    assert_eq!(view.config.cursor_blink_ms, fresh.cursor_blink_ms);

    // 모양 줄도 같은 길로 움직인다(어휘의 주인은 core 다).
    view.screens.select_row(cursor_row_of("cursor-style"));
    view.handle_key(Key::Right, Mods::NONE);
    assert_eq!(view.config.cursor_style, base::config::CURSOR_STYLES[1]);
}

#[test]
fn on_block_the_thickness_row_changes_nothing() {
    // ☠ 판은 그 줄을 **흐리게** 그린다(지우지 않는다 — 줄 수가 흔들리면 판 높이가
    //    흔들린다). 그런데 흐리게 그려 놓고 값은 바뀌면 그것이 가장 나쁜 조합이다:
    //    화면은 아무 반응이 없는데 설정 파일만 조용히 움직인다.
    let mut view = cursor_panel();
    view.config.cursor_style = "block".into();
    let before = view.config.cursor_thickness;
    view.screens.select_row(cursor_row_of("cursor-thickness"));
    for key in [Key::Right, Key::Left, Key::Enter] {
        view.handle_key(key, Mods::NONE);
        assert_eq!(view.config.cursor_thickness, before, "{key:?} 가 안 먹는 줄을 움직였다");
        assert_eq!(view.screens.top(), Some(Screen::Cursor), "{key:?} 가 판을 닫았다");
    }
    // ⚠ 「안 먹는다」가 「이 판이 멈춘다」는 아니다 — 다른 줄은 그대로 산다.
    view.screens.select_row(cursor_row_of("cursor-blink"));
    view.handle_key(Key::Enter, Mods::NONE);
    assert!(view.config.cursor_blink, "옆 줄까지 함께 죽었다");
}

#[test]
fn a_stray_key_leaves_the_cursor_panel_open() {
    // ⛔ pytmux-374·273 이 걸린 그 함정 — **모르는 키가 판을 닫으면 안 된다**. core 쪽은
    //    `proto/tests/interaction.rs` 가 재고, 여기서는 **뷰 배선까지 포함한** 키 경로를 잰다.
    let mut view = cursor_panel();
    for key in [Key::Function(5), Key::Insert, Key::Tab, Key::BackTab] {
        view.handle_key(key, Mods::NONE);
        assert_eq!(view.screens.top(), Some(Screen::Cursor), "{key:?} 가 판을 닫았다");
    }
    // `Tab` 은 이 판에 분류가 없어 **삼킨다** — 설정 화면처럼 선택이 튀면 안 된다.
    assert_eq!(view.screens.selected(), 0, "Tab 이 선택을 옮겼다");
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.screens.top(), None, "Esc 가 안 닫았다");
}

#[test]
fn the_cursor_panel_cursor_stays_inside_its_five_rows() {
    // `End` 는 core 가 `usize::MAX` 를 두고 가고 접는 것은 뷰다(`settle_settings_cursor`).
    // 안 접으면 아래에서 넘긴 만큼 `↑` 가 헛돈다(그림은 그대로인데 키가 안 먹는 것으로 보인다).
    let mut view = cursor_panel();
    let last = base::config::CURSOR_SETTINGS.len() - 1;
    view.handle_key(Key::End, Mods::NONE);
    assert_eq!(view.screens.selected(), last, "End 가 끝으로 안 갔다");
    view.handle_key(Key::PageDown, Mods::NONE);
    assert_eq!(view.screens.selected(), last, "끝에서 더 내려갔다");
    view.handle_key(Key::Up, Mods::NONE);
    assert_eq!(view.screens.selected(), last - 1, "끝에서 ↑ 한 번이 안 먹었다");
}

// ── 반전할 칸 떼어 내기(`isolate_cell`) ──────────────────────────────────────
//
// 순수 함수라 글꼴 없이 잰다. 여기가 틀리면 증상이 둘로 갈리는데 둘 다 조용하다 —
// 런 전체가 뒤집히거나(커서가 줄 하나를 먹는다), 한글이 반으로 쪼개져 안 그려진다.

#[test]
fn the_cursor_cell_becomes_its_own_piece() {
    let segs = SessionView::grid_segments("HELLO");
    assert_eq!(segs, vec![("HELLO".to_string(), 5)]);
    assert_eq!(
        SessionView::isolate_cell(segs, 0, 2),
        vec![("HE".to_string(), 2), ("L".to_string(), 1), ("LO".to_string(), 2)]
    );
}

#[test]
fn a_cell_at_either_end_does_not_make_an_empty_piece() {
    // 빈 조각은 그릴 것이 없는 엘리먼트라 자리만 먹는다(그리고 자리표 셈을 흔든다).
    let segs = SessionView::grid_segments("HELLO");
    assert_eq!(
        SessionView::isolate_cell(segs.clone(), 0, 0),
        vec![("H".to_string(), 1), ("ELLO".to_string(), 4)]
    );
    assert_eq!(
        SessionView::isolate_cell(segs, 0, 4),
        vec![("HELL".to_string(), 4), ("O".to_string(), 1)]
    );
}

#[test]
fn a_two_cell_letter_is_never_cut_in_half() {
    // ★ 한글은 두 칸을 먹는다. 칸 단위로 자르면 반쪽 글자가 나오는데 그건 그릴 수가
    //   없다. 커서는 **글자**에 놓인다 — 두 번째 칸을 가리켜도 그 글자 하나가 뜯긴다.
    //   (`grid_segments` 가 이미 글자마다 쪼개므로 여기서는 그대로 지나야 한다.)
    let segs = SessionView::grid_segments("가나");
    assert_eq!(segs, vec![("가".to_string(), 2), ("나".to_string(), 2)]);
    for at in [2, 3] {
        assert_eq!(SessionView::isolate_cell(segs.clone(), 0, at), segs);
    }
}

#[test]
fn a_run_without_the_cursor_is_left_alone() {
    // 부르는 쪽이 "이 런에 커서가 있나"를 다시 세지 않게 하려는 계약이다.
    let segs = SessionView::grid_segments("HELLO");
    assert_eq!(SessionView::isolate_cell(segs.clone(), 10, 3), segs);
    assert_eq!(SessionView::isolate_cell(segs.clone(), 0, 99), segs);
}

#[test]
fn only_the_first_matching_cell_is_isolated() {
    // 커서는 하나다 — 두 번 뜯으면 그 줄의 조각 수가 늘어 자리표 셈이 흔들린다.
    let segs = vec![("AB".to_string(), 2), ("CD".to_string(), 2)];
    assert_eq!(
        SessionView::isolate_cell(segs, 0, 1),
        vec![("A".to_string(), 1), ("B".to_string(), 1), ("CD".to_string(), 2)]
    );
}

// ── 리가처와 격자(pytmux-792 S1) ─────────────────────────────────────────────
//
// 셰이퍼(HarfBuzz)는 지금도 기본 feature(`calt`·`liga`·`clig`)로 리가처를 만든다. 셰이핑
// 단위는 `render_row` 의 조각 하나(= `Text` 하나)라서, **조각을 어떻게 가르냐가 곧 리가처가
// 어디서 끊기냐**다. 아래는 지금 동작을 명세로 굳힌다(종전엔 부수 효과일 뿐 아무 시험도 «리가처가
// 풀린다/유지된다» 를 단언하지 않았다). 글꼴 없이 재는 순수 함수 층이다.

#[test]
fn g4_a_block_cursor_inside_a_ligature_splits_it_into_before_cell_after() {
    // `a->b` 의 `>` 에 채운 네모 커서 — `->` 가 [`-`][`>`] 로 갈려 리가처가 풀린다(kitty 의
    // `disable_ligatures cursor` 와 같은 모양). 반전을 칠하려면 그 칸이 제 조각이어야 한다.
    assert_eq!(
        SessionView::row_pieces("a->b", 0, Some(2), true),
        vec![("a-".to_string(), 2), (">".to_string(), 1), ("b".to_string(), 1)]
    );
}

#[test]
fn g4_a_cursor_outside_the_ligature_leaves_it_in_one_piece() {
    // 커서가 다른 칸이면 `->`·`!=` 는 한 조각 안에 남는다 = 셰이퍼가 리가처를 만들 문맥이 있다.
    let pieces = SessionView::row_pieces("x -> != y", 0, Some(0), true);
    assert_eq!(pieces, vec![("x".to_string(), 1), (" -> != y".to_string(), 8)]);
    // 커서가 아예 다른 런이면 그대로다.
    assert_eq!(
        SessionView::row_pieces("-> !=", 10, Some(3), true),
        vec![("-> !=".to_string(), 5)]
    );
}

#[test]
fn g4_a_selection_edge_is_a_run_edge() {
    // 선택은 칸 스타일을 바꾼다(`overlay_selection` — 반전 또는 `selection-color` 배경). 스타일이
    // 바뀌는 칸에서 런이 갈리고(`row_runs`), 런마다 따로 `Text` 다 ⇒ 선택 가장자리에서 리가처가
    // 끊긴다 — 리가처 글리프가 반쯤 칠해지는 일은 없다. 색·굵기 경계도 같은 규칙이다.
    let mut canvas = proto::canvas::Canvas::new(4, 1);
    canvas.put_text(0, 0, "a->b", CellStyle::default());
    canvas.cell_mut(2, 0).unwrap().style.reverse = true;
    let runs: Vec<String> = canvas.row_runs(0).into_iter().map(|(t, _)| t).collect();
    assert_eq!(runs, vec!["a-", ">", "b"]);
}

#[test]
fn the_cell_probe_letter_gets_a_piece_of_its_own() {
    // ★ 자리표(칸너비의 원천)는 `width_for_index` 로 «다음 글리프 x − 이 글리프 x» 를 잰다.
    //   그 글자가 리가처에 먹히면 `None`(칸 크기를 못 잼) 또는 **두 칸 폭**(격자가 반으로
    //   접힌다)이 된다. 한 글자짜리 조각 안에는 리가처가 생길 문맥이 없다.
    assert_eq!(
        SessionView::row_pieces("->x", 0, None, false),
        vec![("-".to_string(), 1), (">x".to_string(), 2)]
    );
    // 이미 이 프레임에 남겼으면 손대지 않는다(조각이 공연히 늘지 않게).
    assert_eq!(SessionView::row_pieces("->x", 0, None, true), vec![("->x".to_string(), 3)]);
    // 자리표는 **첫 인쇄 가능 ASCII** 에 앉는다 — 앞의 넓은 글자를 건너뛴 그 칸이다.
    assert_eq!(
        SessionView::row_pieces("가fi", 4, None, false),
        vec![("가".to_string(), 2), ("f".to_string(), 1), ("i".to_string(), 1)]
    );
    // ASCII 가 없는 런은 그대로(자리표를 남길 글자가 없다).
    assert_eq!(SessionView::row_pieces("가나", 0, None, false), SessionView::grid_segments("가나"));
}

#[test]
fn the_cell_probe_letter_reaches_the_frame_as_its_own_piece() {
    // 위 순수 함수가 **그려진 프레임까지** 닿나(양성) — 첫 ASCII 글자 `H` 가 제 조각이다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen], &[]);
    let at = painted.iter().position(|t| t == "H").unwrap_or_else(|| panic!("자리표 글자가 제 조각이 아니다: {painted:?}"));
    assert!(painted[at + 1].starts_with("ELLO-ORACLE"), "자리표 뒤 조각이 그 줄의 나머지가 아니다: {painted:?}");
}

#[test]
fn the_probe_column_is_the_letter_render_row_marks() {
    // `render_row` 의 `mark`(조각 안 첫 인쇄 가능 ASCII)와 같은 글자를 가리켜야 한다 — 갈리면
    // 뗀 조각과 자리표를 붙인 글자가 다르다.
    let segs = SessionView::grid_segments("가나ab");
    assert_eq!(SessionView::probe_col(&segs, 3), Some(7));
    assert_eq!(SessionView::probe_col(&SessionView::grid_segments("가나"), 0), None);
}

#[test]
fn the_cursor_and_the_probe_can_both_be_cut_from_one_run() {
    // 둘 다 같은 런이면 둘 다 뗀다 — 순서는 커서가 먼저(반전 칸) · 자리표가 다음.
    assert_eq!(
        SessionView::row_pieces("abcd", 0, Some(2), false),
        vec![("a".to_string(), 1), ("b".to_string(), 1), ("c".to_string(), 1), ("d".to_string(), 1)]
    );
}

#[test]
fn g3_an_ascii_piece_whose_width_matches_the_grid_is_left_alone() {
    // ★ 회귀 0: 고정폭 글꼴의 정상 상태(자연폭 = 칸수 × 칸너비, 반올림 한 톨)는 그대로 둔다.
    assert_eq!(grid_pin(80.0, 10, 8.0), None);
    assert_eq!(grid_pin(80.3, 10, 8.0), None);
    assert_eq!(grid_pin(79.6, 10, 8.0), None);
}

#[test]
fn g3_a_merged_ligature_pins_the_piece_back_onto_the_grid() {
    // `fi`→`ﬁ` 같은 병합은 글리프 하나 폭만큼 줄인다 — 그 조각만 `칸수 × 칸너비` 로.
    assert_eq!(grid_pin(72.0, 10, 8.0), Some(80.0));
    // 비고정폭 글꼴(넓게 흐른 경우)도 같다 — 줄 뒤쪽이 밀리지 않는다.
    assert_eq!(grid_pin(91.5, 10, 8.0), Some(80.0));
    // 잴 수 없으면(칸너비 모름 · NaN) 못박지 않는다 — 모르는 값으로 격자를 짓지 않는다.
    assert_eq!(grid_pin(72.0, 10, 0.0), None);
    assert_eq!(grid_pin(f32::NAN, 10, 8.0), None);
}

#[test]
fn render_row_cuts_pieces_with_row_pieces_and_guards_ascii_with_grid_run() {
    // 위 순수 함수들이 **호출부에서** 쓰이는지 — 헬퍼만 재면 호출을 지워도 통과한다.
    let body = source_after("fn render_row(", 12000);
    // 떼는 칸은 정책이 정한다(`never` 의 제자리 반전이면 안 뗀다 — pytmux-792 S3 · `cut_at`).
    assert!(
        body.contains("Self::row_pieces(&text2, run_x0, cut_at, *probed)"),
        "render_row 가 조각을 row_pieces 로 안 가른다 — 커서/자리표 떼기가 빠진다"
    );
    assert!(
        body.contains("let cut_at = if in_place { None } else { cursor_x };"),
        "커서 칸을 떼는 판정이 정책(제자리 반전)을 안 본다"
    );
    assert!(
        body.contains("GridRun::new(cell, cells, w)"),
        "render_row 가 ASCII 조각을 GridRun 으로 안 감싼다 — 리가처 병합이 줄을 민다"
    );
    let guard = source_after("impl Element for GridRun {", 900);
    assert!(
        guard.contains("self.child.layout(constraint, ctx, app)"),
        "GridRun 이 받은 한도를 그대로 안 내려보낸다 — 맞는 경우에도 레이아웃이 달라진다: {guard}"
    );
    assert!(
        guard.contains("grid_pin(child.x(), self.cells, self.cell_w)"),
        "GridRun 이 자연폭을 격자와 안 견준다: {guard}"
    );
}

// ── pytmux-792 S2: font-features 가 셰이퍼까지 · 폭 안전판의 다시 셰이핑 ──────────────────
//
// 셰이퍼 쪽(묶음이 plan 에 실리는가 · 번갈아도 따라가는가)은 `warpui` 의 winit
// `text_layout_tests.rs` 가 실제 글꼴로 잰다. 여기서 재는 것은 GUI 의 몫 — 설정이 묶음으로
// 바뀌는가, 버린 항목을 말하는가, 그리고 **호출부**가 그 묶음을 ASCII 조각에 싣는가.

#[test]
fn font_features_setting_becomes_the_shaping_sets_and_bad_items_are_told() {
    let (link, _tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    // 기본(빈 값) = 셰이퍼 기본 — 회귀 0. 안전판의 판은 그래도 리가처 넷을 끈다.
    assert!(!view.reconcile_font_features(), "빈 설정인데 다시 읽었다");
    assert_eq!(view.font_features, FeatureSetId::NONE);
    assert_eq!(view.font_features_flat, intern_features(&base::font_features::ligatures_off(&[])));

    view.config.font_features = "-liga, ss01, toolong".to_owned();
    assert!(view.reconcile_font_features(), "설정이 바뀌었는데 다시 안 읽었다");
    let parsed = base::font_features::parse("-liga, ss01");
    assert_eq!(view.font_features, intern_features(&parsed.features));
    assert_eq!(
        view.font_features_flat,
        intern_features(&base::font_features::ligatures_off(&parsed.features))
    );
    assert_ne!(view.font_features, view.font_features_flat);
    let said: Vec<String> = view.state.notices().map(|n| n.text.clone()).collect();
    assert!(said.iter().any(|t| t.contains("«toolong»")), "버린 항목을 말하지 않았다: {said:?}");
    // 같은 값이면 다시 안 읽는다(매 프레임 부른다).
    assert!(!view.reconcile_font_features());
}

#[test]
fn render_row_puts_font_features_on_ascii_pieces_and_grid_run_reshapes_flat() {
    // 호출부 가드 — 묶음을 만드는 쪽만 재면 싣는 호출을 지워도 통과한다.
    let body = source_after("fn render_row(", 12000);
    // 싣는 묶음은 S3 부터 정책 표가 고른다(`features` — 아래 «커서 정책» 절이 그 고르기를 잰다).
    assert!(
        body.contains("cell = cell.with_font_features(features);"),
        "render_row 가 ASCII 조각에 font-features 를 안 싣는다"
    );
    assert!(body.contains(".with_font_features(flat)"), "다시 셰이핑 판이 리가처 끈 묶음이 아니다");
    assert!(
        body.contains("GridRun::new(cell, cells, w).with_reshape(reshape)"),
        "안전판에 다시 셰이핑 판을 안 넘긴다"
    );
    let guard = source_after("impl Element for GridRun {", 1400);
    assert!(guard.contains("self.reshape.take()"), "GridRun 이 어긋날 때 다시 셰이핑하지 않는다: {guard}");
    // 프레임 진입의 화해 자리가 feature 도 맞춘다(설정 판·`:set` 이 먹는 길).
    let reconcile = source_after("fn reconcile_font(&mut self", 400);
    assert!(reconcile.contains("self.reconcile_font_features()"), "{reconcile}");
}

#[test]
fn the_mac_core_text_path_puts_font_features_on_the_run_font() {
    // ★ macOS(CoreText) 배관(pytmux-792 S3)은 이 상자(Windows)에서 컴파일되지 않는다 — 맥 파일은
    //   `cfg(target_os = "macos")` 안이다. 그래서 **어느 OS 에서나** 원문으로 배선을 잰다: 묶음이
    //   글꼴 서술자의 `kCTFontFeatureSettingsAttribute`(OpenType 태그·값 사전)로 가고, 그 글꼴이
    //   런의 글꼴 자리(`kCTFontAttributeName`)에 앉는가. 실제 셰이핑은 맥 CI 의
    //   `font_features_go_on_a_copy_of_the_run_font_and_keep_its_size` 가 잰다.
    const MAC: &str = include_str!("../../warpui/src/platform/mac/text_layout.rs");
    let at = MAC.find("fn with_font_features(").expect("맥 경로에 with_font_features 가 없다");
    let body: String = MAC[at..].chars().take(2600).collect();
    for want in [
        "font_features_of(features)",
        "kCTFontOpenTypeFeatureTag",
        "kCTFontOpenTypeFeatureValue",
        "kCTFontFeatureSettingsAttribute",
        "core_text::font_descriptor::new_from_attributes(&attributes)",
        "CTFontCreateCopyWithAttributes(",
    ] {
        assert!(body.contains(want), "맥 with_font_features 에 «{want}» 가 없다");
    }
    // 호출부 — 런 글꼴을 고른 바로 그 자리에서 묶음을 싣고, 그 글꼴을 속성으로 단다.
    let at = MAC.find("fn create_attributed_string(").expect("create_attributed_string 이 없다");
    let call: String = MAC[at..].chars().take(4000).collect();
    let wired = "let native_font = with_font_features(native_font, style_and_font.font_features);";
    assert!(call.contains(wired), "맥 create_attributed_string 이 런의 font-features 를 안 싣는다");
    let set = call.find(wired).unwrap();
    let attach = call.find("set_attribute(cf_range, kCTFontAttributeName, &native_font)").expect("글꼴 속성");
    assert!(set < attach, "묶음을 실은 글꼴이 아니라 실기 전 글꼴을 런에 단다");
}

// ── pytmux-792 S3: 커서 아래 리가처(`disable-ligatures never|cursor|always`) ──────────────
//
// 정책 표 자체는 base(`font_features::run_shaping`)가 잰다. 여기서 재는 것은 GUI 의 몫 셋 —
// ⑴ 런의 칸 범위로 «커서가 이 런에 있나» 를 옳게 가르나(`run_plan`) ⑵ **호출부**가 그 답으로
// 묶음을 고르고 떼기를 정하나(원문) ⑶ 그린 프레임에서 `cursor` 는 커서 칸을 떼고 `never` 는
// 안 떼고 제자리 반전 판을 한 벌 더 칠하나(양성 — 그림의 조각).

#[test]
fn the_cursor_run_is_the_one_shaped_flat_under_cursor() {
    use base::font_features::{CursorCut, LigaturePolicy};
    // 한 줄에 런 셋: [0,4) · [4,9) · [9,12). 커서(깜빡임 무관 자리)는 6 — 가운데 런.
    let runs = [(0, 4), (4, 9), (9, 12)];
    let plan = |policy, lig: Option<u16>, block: Option<u16>| -> Vec<(bool, CursorCut)> {
        runs.iter()
            .map(|&(a, b)| {
                let s = SessionView::run_plan(policy, a, b, lig, block);
                (s.flat, s.cursor)
            })
            .collect()
    };
    // `cursor`: 커서가 선 런**만** 리가처 없이 — 모양이 막대·밑줄이어도(채운 네모가 아니어도).
    assert_eq!(
        plan(LigaturePolicy::Cursor, Some(6), None),
        vec![(false, CursorCut::None), (true, CursorCut::None), (false, CursorCut::None)]
    );
    // 채운 네모면 그 런의 칸을 뗀다(종전 반전 그림).
    assert_eq!(plan(LigaturePolicy::Cursor, Some(6), Some(6))[1], (true, CursorCut::Split));
    // 런 경계: 끝 칸은 **다음** 런의 것이다(4 는 둘째 런 · 9 는 셋째 런).
    assert_eq!(plan(LigaturePolicy::Cursor, Some(4), None)[0].0, false);
    assert_eq!(plan(LigaturePolicy::Cursor, Some(4), None)[1].0, true);
    assert_eq!(plan(LigaturePolicy::Cursor, Some(9), None)[2].0, true);
    // 깜빡임의 «안 보임» 반주기(채운 네모 칸이 없다)에도 그 런은 여전히 리가처 없이 — 모양이 안 깜빡인다.
    assert_eq!(plan(LigaturePolicy::Cursor, Some(6), None)[1].0, true);
    // `always`: 모든 런. `never`: 아무 런도 아니고, 채운 네모는 제자리 반전.
    assert!(plan(LigaturePolicy::Always, None, None).iter().all(|(flat, _)| *flat));
    assert!(plan(LigaturePolicy::Never, Some(6), Some(6)).iter().all(|(flat, _)| !*flat));
    assert_eq!(plan(LigaturePolicy::Never, Some(6), Some(6))[1].1, CursorCut::InPlace);
    // 커서가 이 줄에 없으면 `cursor` 는 아무것도 안 끈다(회귀 0 — 커서 없는 줄은 종전 그대로).
    assert!(plan(LigaturePolicy::Cursor, None, None).iter().all(|(flat, cut)| !*flat && *cut == CursorCut::None));
}

#[test]
fn render_row_takes_the_feature_set_and_the_cut_from_the_policy_table() {
    // 호출부 가드 — 표·`run_plan` 만 재면 그 답을 버리는 호출부가 초록으로 지나간다.
    let body = source_after("fn render_row(", 12000);
    for want in [
        "base::font_features::LigaturePolicy::parse(&self.config.disable_ligatures)",
        "Self::run_plan(policy, run_x0, cx, lig_cursor_x, cursor_x)",
        "let features = if shaping.flat { self.font_features_flat } else { self.font_features };",
        "cell = cell.with_font_features(features);",
        "shaping.cursor == base::font_features::CursorCut::InPlace",
        "CursorInPlace::new(cell, inverted, x, w, cursor_color)",
    ] {
        assert!(body.contains(want), "render_row 에 «{want}» 가 없다");
    }
    // 정책이 보는 커서 자리는 **깜빡임 무관**(`cursor_place`)이고 줄마다 그 줄의 칸만 넘긴다.
    let call = source_after("let lig_cursor = ", 700);
    assert!(call.contains("self.cursor_place()"), "{call}");
    assert!(call.contains("lig_cursor.filter(|(_, cy)| *cy as usize == y)"), "{call}");
    let blink = source_after("fn cursor_cell(&self)", 300);
    assert!(blink.contains("self.cursor_place()"), "깜빡임 판정이 자리 판정과 갈라졌다: {blink}");
    // 제자리 반전 판은 커서 칸 사각형으로 잘린 층에 칠한다.
    let paint = source_after("impl Element for CursorInPlace {", 2400);
    assert!(paint.contains("ClipBounds::BoundedBy(bounds)"), "{paint}");
    assert!(paint.contains("self.inverted.paint(origin, ctx, app)"), "{paint}");
}

/// `a->b` 한 줄 + 채운 네모 커서를 `>` 칸에 두고 그린 조각(글자, 색).
fn painted_ligature_row(policy: &'static str) -> Vec<(String, ColorU)> {
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["x a->b", {}]]], "cursor": [4, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    painted_scene_setup(
        vec![layout_one_pane(), screen],
        &[],
        move |view| {
            view.config.cursor_style = "block".into();
            view.config.disable_ligatures = policy.into();
            // 칸너비를 잰 뒤의 프레임(제자리 반전은 잰 칸너비로 칸 사각형을 짓는다).
            view.cell_px.set(Some((8.0, 16.0)));
        },
        |scene| scene.painted_texts().map(|t| (t.text.clone(), t.color)).collect(),
    )
}

#[test]
fn cursor_policy_cuts_the_cursor_cell_and_never_paints_it_in_place() {
    // `cursor`(기본)·`always`: 커서 칸 `>` 가 제 조각 — 그 칸에서 리가처가 끊긴다(종전 그림).
    for policy in ["cursor", "always"] {
        let painted = painted_ligature_row(policy);
        assert!(
            painted.iter().any(|(t, _)| t == ">"),
            "{policy}: 커서 칸이 제 조각이 아니다: {:?}",
            painted.iter().map(|(t, _)| t).collect::<Vec<_>>()
        );
    }
    // `never`: 안 뗀다 — `->` 가 한 조각에 남고(리가처 문맥 유지), **같은 조각이 두 번** 칠해진다
    // (평소 색 + 커서 칸으로 잘린 반전 판). 반전 판의 글자색은 바탕색이다(SGR 반전과 같은 규칙).
    let painted = painted_ligature_row("never");
    let texts: Vec<&String> = painted.iter().map(|(t, _)| t).collect();
    assert!(!painted.iter().any(|(t, _)| t == ">"), "never 인데 커서 칸을 뗐다: {texts:?}");
    let whole: Vec<&(String, ColorU)> = painted.iter().filter(|(t, _)| t.contains("a->b")).collect();
    assert_eq!(whole.len(), 2, "never 의 제자리 반전 판이 한 벌 더 안 칠해졌다: {texts:?}");
    assert_ne!(whole[0].1, whole[1].1, "두 벌이 같은 색이다 — 반전 판이 아니다");
    assert_eq!(whole[1].1, canvas_bg(), "반전 판의 글자색이 바탕색이 아니다");
}

// ── 글자 크기 배율(§10-21ⓐ) ──────────────────────────────────────────────────
//
// 제보가 "패널 캔버스만이 아니라 **앱 전체**"라고 못박았다. 그래서 재는 것 둘이다:
// ⑴ 그 조합이 실제로 잡히는가(넓지도 좁지도 않게) ⑵ **글자 크기가 실제로 바뀌는가**.
//
// ⑵ 를 부정 단언으로 두면(예: "패널로 안 샌다") 배율을 아무 데도 안 곱해도 통과한다 —
// `client/CLAUDE.md` 가 두 번 밟았다고 적은 그 자리다. 그래서 `scaled()` 가 만드는
// **값**을 직접 본다.

#[test]
fn ctrl_plus_and_minus_change_the_text_size() {
    assert_eq!(
        SessionView::font_scale_chord(&ks("=", true, false, false), false),
        Some(Action::FontScale { up: true })
    );
    // Shift 를 눌러 `+` 가 오는 사람도 같은 뜻이다 — 하나만 받으면 절반에게 안 먹는다.
    assert_eq!(
        SessionView::font_scale_chord(&ks("+", true, false, true), false),
        Some(Action::FontScale { up: true })
    );
    assert_eq!(
        SessionView::font_scale_chord(&ks("-", true, false, false), false),
        Some(Action::FontScale { up: false })
    );
    assert_eq!(
        SessionView::font_scale_chord(&ks("0", true, false, false), false),
        Some(Action::FontScaleReset)
    );
}

#[test]
fn plain_minus_belongs_to_the_program_in_the_pane() {
    // ★ 넓게 잡으면 패널에서 `-` 를 못 친다. 좁게 잡으면 확대가 안 된다 — 둘 다 조용하다.
    assert_eq!(SessionView::font_scale_chord(&ks("-", false, false, false), false), None);
    assert_eq!(SessionView::font_scale_chord(&ks("=", false, false, false), false), None);
    // Alt 가 섞이면 다른 조합이다.
    assert_eq!(SessionView::font_scale_chord(&ks("-", true, true, false), false), None);
    // 글자 키는 배율과 상관없다(`Ctrl+a` 를 삼키면 셸의 줄 처음 가기가 사라진다).
    assert_eq!(SessionView::font_scale_chord(&ks("a", true, false, false), false), None);
}

/// ★ 맥은 `Cmd+=`/`Cmd+−`/`Cmd+0` 도 글자 크기다(pytmux-913 · 맥 실기 pytmux-907 에서 그 조합이
/// Alt 로 셸에 가 크기가 안 바뀌었다). 맥 밖의 `Super` 판은 종전대로 패널 몫이다.
#[test]
fn mac_cmd_plus_minus_zero_change_the_text_size_but_super_elsewhere_does_not() {
    let up = Some(Action::FontScale { up: true });
    let down = Some(Action::FontScale { up: false });
    let reset = Some(Action::FontScaleReset);
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("=", true, false, false), true), up, "맥 Cmd+=");
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("+", true, false, true), true), up, "맥 Cmd+Shift+=");
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("-", true, false, false), true), down, "맥 Cmd+−");
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("0", true, false, false), true), reset, "맥 Cmd+0");
    // 맥에서도 Ctrl 판은 그대로다.
    assert_eq!(SessionView::font_scale_chord(&ks("=", true, false, false), true), up, "맥 Ctrl+=");
    // 맥 밖에서 Cmd(=Super)는 안 받는다 — 창 관리자·패널 몫.
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("=", true, false, false), false), None, "비맥 Super+=");
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("=", false, true, false), true), None, "meta 는 다른 수정키");
    // Cmd+Ctrl 은 다른 조합이고, Cmd+글자는 여전히 Alt+글자다.
    let mut both = ks("=", true, false, false);
    both.cmd = true;
    assert_eq!(SessionView::font_scale_chord(&both, true), None, "Cmd+Ctrl+=");
    assert_eq!(SessionView::font_scale_chord(&ks_cmd("a", true, false, false), true), None, "Cmd+a");
}

// ── 맥 Cmd+C · Cmd+H(pytmux-918) — «Cmd = Alt» 의 예외 둘 ─────────────────────────
//
// 사용자 결정 2026-12-10: `Cmd+C` 는 GUI 가 쥔 선택이 있으면 복사(없으면 종전대로 Alt+C 로 패널),
// `Cmd+H` 는 앱 가리기(패널로 안 간다). 맥 밖의 `Super` 는 종전대로 Alt 다.

/// `Cmd+C` 를 창 이벤트부터 태운다 — `handle_action` 의 `CmdCopy` 팔이 부르는 함수 그대로.
fn press_mac_cmd_c(view: &mut SessionView) {
    match SessionView::keydown_action_on(&ks_cmd("c", true, false, false), "c", true) {
        Some(ViewAction::CmdCopy(key, mods)) => {
            view.cmd_copy(key, mods);
        }
        other => panic!("맥 Cmd+C 가 복사 갈래로 안 갔다: {other:?}"),
    }
    view.pump_headless();
}

fn copy_ranges(out: &[Outgoing]) -> usize {
    out.iter().filter(|o| matches!(o, Outgoing::Command(Command::CopyRange { .. }))).count()
}

fn pane_inputs(out: &[Outgoing]) -> Vec<Vec<u8>> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b.clone()),
            _ => None,
        })
        .collect()
}

/// 키 갈래 — 맥에서만 `Cmd+C`→복사 갈래 · `Cmd+H`→가리기, 이웃 조합과 맥 밖은 종전대로 Alt.
/// 뮤테이션: `keydown_action_on` 의 `mac_cmd_chord` 갈래를 지우면 첫 두 단언이 떨어진다.
#[test]
fn mac_cmd_c_and_cmd_h_leave_cmd_as_alt_only_on_the_mac() {
    let on = |k: warpui::keymap::Keystroke, mac| SessionView::keydown_action_on(&k, "", mac);
    let alt = |c| Some(ViewAction::RawKey(Key::Char(c), Mods::ALT));
    assert_eq!(on(ks_cmd("c", true, false, false), true), Some(ViewAction::CmdCopy(Key::Char('c'), Mods::ALT)));
    assert_eq!(on(ks_cmd("h", true, false, false), true), Some(ViewAction::HideApp), "맥 Cmd+H 가 가리기가 아니다");
    // 맥 밖의 Super+C · Super+H 는 종전대로 Alt 로 패널에.
    assert_eq!(on(ks_cmd("c", true, false, false), false), alt('c'), "비맥 Super+C");
    assert_eq!(on(ks_cmd("h", true, false, false), false), alt('h'), "비맥 Super+H");
    // 이웃 조합은 예외가 아니다 — Cmd+X 는 Alt+X, meta+C 는 다른 수정키, Shift·Ctrl 이 섞이면 다른 조합.
    assert_eq!(on(ks_cmd("x", true, false, false), true), alt('x'), "맥 Cmd+X");
    assert!(!matches!(on(ks_cmd("c", false, true, false), true), Some(ViewAction::CmdCopy(..))), "meta+C");
    assert!(!matches!(on(ks_cmd("C", true, false, true), true), Some(ViewAction::CmdCopy(..))), "Cmd+Shift+C");
    assert!(!matches!(on(ks_cmd("H", true, false, true), true), Some(ViewAction::HideApp)), "Cmd+Shift+H");
    let mut ctrl_c = ks_cmd("c", true, false, false);
    ctrl_c.ctrl = true;
    assert!(!matches!(on(ctrl_c, true), Some(ViewAction::CmdCopy(..))), "Cmd+Ctrl+C");
}

/// 선택이 없으면 `Cmd+C` 는 종전 그대로 Alt+C(`ESC c`)가 패널로 간다 — 복사 요청은 안 나간다.
#[test]
fn mac_cmd_c_without_a_selection_still_sends_alt_c_to_the_pane() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    press_mac_cmd_c(&mut view);
    let out = sent.lock().unwrap().clone();
    assert_eq!(pane_inputs(&out), vec![b"\x1bc".to_vec()], "선택이 없는데 Alt+C 가 안 갔다: {out:?}");
    assert_eq!(copy_ranges(&out), 0, "선택이 없는데 복사를 청했다");
    assert!(view.copied_for_test.is_none());
}

/// ★ 끄는 중인 마우스 선택 — 놓을 때 복사하는 그 범위를 지금 청하고, 패널로는 아무것도 안 간다.
/// 뮤테이션: `cmd_copy` 를 늘 종전 키로 보내게 하면(예외 제거) 떨어진다.
#[test]
fn mac_cmd_c_copies_a_mouse_selection_instead_of_sending_alt_c() {
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 3), false);
    view.handle_mouse_drag(Some((10, 3)));
    assert!(view.selection.is_some(), "선택이 안 섰다 — 이 시험의 전제");
    view.pump_headless();
    sent.lock().unwrap().clear();
    press_mac_cmd_c(&mut view);
    let out = sent.lock().unwrap().clone();
    assert_eq!(copy_ranges(&out), 1, "선택이 있는데 복사를 안 청했다: {out:?}");
    assert!(pane_inputs(&out).is_empty(), "복사했는데 Alt+C 도 패널로 샜다: {out:?}");
    assert!(view.selection.is_some(), "Cmd+C 가 끄는 중인 선택을 지웠다");
}

/// 블록 모드에서 고른 블록 — 그 자리의 `Ctrl+C` 와 같은 범위(전체)를 청한다.
#[test]
fn mac_cmd_c_copies_the_picked_block_like_ctrl_c() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2)), (2, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    view.handle_key(Key::Up, Mods::NONE);
    view.pump_headless();
    sent.lock().unwrap().clear();
    press_mac_cmd_c(&mut view);
    let out = sent.lock().unwrap().clone();
    let copy = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::CopyRange { pane, y0, x0, y1, x1 }) => Some((*pane, *y0, *x0, *y1, *x1)),
        _ => None,
    });
    assert_eq!(copy, Some((1, 0, 0, 1, 79)), "고른 블록을 Ctrl+C 와 같게 복사하지 않았다: {out:?}");
    assert_eq!(view.mode.mode(), InputMode::Block, "복사가 블록 모드를 풀었다(Ctrl+C 는 안 푼다)");
}

/// 작성창의 선택 — `Ctrl+C` 와 같이 고른 글을 복사하고 작성창은 그대로다. 선택이 없으면 작성창의
/// 종전 키(Alt+C)다 — 아무것도 복사하지 않는다.
#[test]
fn mac_cmd_c_copies_the_compose_selection() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.screens.open_compose("hello world");
    press_mac_cmd_c(&mut view);
    assert!(view.copied_for_test.is_none(), "선택이 없는데 복사했다");
    for _ in 0..5 {
        view.handle_key(Key::ShiftLeft, Mods::NONE);
    }
    press_mac_cmd_c(&mut view);
    assert_eq!(view.copied_for_test.as_deref(), Some("world"), "Cmd+C 가 고른 글을 안 복사했다");
    assert_eq!(view.screens.top(), Some(Screen::Compose), "복사가 작성창을 닫았다");
}

/// 배율을 **쓰기 경로를 안 타고** 옮긴다.
///
/// ⚠ `apply_action(FontScale)` 은 `set_number` 를 거쳐 **진짜 설정 파일**에 쓴다
/// (`Config::path_for_write` — 이 상자에서 돌리는 사람의 파일이다). 이 저장소는
/// 테스트에서 `PYTMUX_CONFIG` 를 세우는 것을 금한다(프로세스 전역이라 형제 테스트와
/// 경합한다 — `config_tests.rs:865` 의 그 자리). 그래서 여기서는 **값만** 옮기고,
/// "그 값이 설정 파일 형식으로 오간다"는 `base` 의 파일 왕복 오라클이 잰다.
/// 액션이 실제로 이 자리에 닿는지는 `every_action_does_something_in_this_view` 가 센다.
fn step_scale(view: &mut SessionView, up: bool) {
    view.config.font_scale = base::config::font_scale_step(view.config.font_scale, up);
}

#[test]
fn the_whole_app_grows_not_just_the_canvas() {
    let (mut view, _tx, _sent) = harness();
    let before = view.scaled(13.);
    step_scale(&mut view, true);
    let after = view.scaled(13.);
    assert!(
        after > before,
        "글자가 안 커졌다 — 배율이 어디에도 안 곱해진 것이다: {before} → {after}"
    );
    // 크롬 글자도 **같은 배율**을 탄다(제보의 "앱 전체"가 그 뜻이다). 두 자리가 서로
    // 다른 배율을 타면 탭바만 그대로 남는다.
    assert!((view.scaled(11.) / 11. - view.scaled(13.) / 13.).abs() < 1e-6);
}

#[test]
fn the_size_comes_back_to_one() {
    let (mut view, _tx, _sent) = harness();
    let base = view.scaled(13.);
    for _ in 0..3 {
        step_scale(&mut view, true);
    }
    assert!(view.scaled(13.) > base);
    view.config.font_scale = 1.0;
    assert!(
        (view.scaled(13.) - base).abs() < 1e-6,
        "되돌리기가 기본으로 안 온다 — 작게 줄여 놓으면 설정 화면조차 못 읽는다"
    );
}

// ── Claude 구역(P5) ──────────────────────────────────────────────────────────

fn tool(state: ToolState) -> ClaudeItem {
    ClaudeItem {
        kind: claude::ItemKind::Tool { name: "Bash".into(), state },
        title: "ls -la".into(),
        detail: None,
    }
}

fn said(kind: claude::ItemKind) -> ClaudeItem {
    ClaudeItem { kind, title: "안녕".into(), detail: None }
}

#[test]
fn a_denied_tool_is_not_painted_like_a_failed_one() {
    // ★ 사용자가 할 일이 **정반대**다: 막힌 것은 허용하거나 그대로 두고, 깨진 것은
    // 고친다. 빨강으로 뭉치면 "고쳐야 할 것"과 "안 시킨 것"이 한 덩어리가 된다.
    assert_ne!(
        SessionView::claude_color(&tool(ToolState::Denied)),
        SessionView::claude_color(&tool(ToolState::Failed))
    );
}

#[test]
fn a_running_tool_is_not_painted_like_a_finished_one() {
    // 결과가 안 온 툴 호출은 진행 중이지 성공이 아니다(블록의 `??` 와 같은 규칙).
    let running = SessionView::claude_color(&tool(ToolState::Running));
    assert_ne!(running, SessionView::claude_color(&tool(ToolState::Ok)));
    assert_ne!(running, SessionView::claude_color(&tool(ToolState::Failed)));
}

#[test]
fn what_the_user_typed_reads_differently_from_what_claude_said() {
    // 둘이 같은 색이면 목록에서 대화의 방향이 사라진다.
    assert_ne!(
        SessionView::claude_color(&said(claude::ItemKind::Prompt)),
        SessionView::claude_color(&said(claude::ItemKind::Answer))
    );
}

#[test]
fn every_claude_color_is_opaque() {
    // 알파 0 이면 그 부류의 줄만 통째로 안 보인다 — "대화가 안 온다"와 구분되지 않는다.
    for state in [ToolState::Ok, ToolState::Failed, ToolState::Running, ToolState::Denied] {
        assert_eq!(SessionView::claude_color(&tool(state)).a, 0xff, "{state:?}");
    }
    for kind in [
        claude::ItemKind::Prompt,
        claude::ItemKind::Answer,
    ] {
        assert_eq!(SessionView::claude_color(&said(kind)).a, 0xff);
    }
}

#[test]
fn a_plan_is_labelled_in_a_word_the_user_knows() {
    // `ExitPlanMode` 는 내부 이름이다. 정본이 정하지만 GUI 가 그걸 실제로 쓰는지도
    // 물어 둔다 — 뷰가 kind 를 다시 match 하기 시작하면 그때부터 갈린다.
    let plan = ClaudeItem {
        kind: claude::ItemKind::Plan { state: ToolState::Running },
        title: "3단계".into(),
        detail: None,
    };
    assert_eq!(plan.name(), Some("플랜"));
    assert_eq!(plan.badge(), ToolState::Running.badge());
}

#[test]
fn every_tone_is_opaque() {
    // 알파 0 이면 그 부류의 줄만 통째로 안 보인다 — "블록이 안 온다"와 구분되지 않는다.
    for tone in ALL_TONES {
        assert_eq!(SessionView::block_color(tone).a, 0xff, "{tone:?} 가 투명하다");
    }
}

/// 팔레트 전수. 와일드카드 없는 `named` 의 match 가 **컴파일로** 누락을 막지만, 위
/// 테스트들이 실제로 전부를 훑으려면 목록이 필요하다.
const ALL_NAMED: [NamedColor; 16] = [
    NamedColor::Black,
    NamedColor::Red,
    NamedColor::Green,
    NamedColor::Yellow,
    NamedColor::Blue,
    NamedColor::Magenta,
    NamedColor::Cyan,
    NamedColor::White,
    NamedColor::BrightBlack,
    NamedColor::BrightRed,
    NamedColor::BrightGreen,
    NamedColor::BrightYellow,
    NamedColor::BrightBlue,
    NamedColor::BrightMagenta,
    NamedColor::BrightCyan,
    NamedColor::BrightWhite,
];

// ── 좌표 보정(P7 마우스 · §4.2 스플리터) ─────────────────────────────────────
//
// 이 자리가 **GUI 에만 있는 문제**다: TUI 는 터미널 이벤트가 이미 셀 좌표지만 GUI 는
// 픽셀이다. 그리고 보정을 계산하면 렌더와 어긋나므로, 렌더가 남긴 사각형 하나로 푼다.
// 여기서 잡는 것은 그 산수다 — 창 없이 물을 수 있는 유일한 부분이다.

use warpui::geometry::rect::RectF;
use warpui::geometry::vector::vec2f;

/// 원점 (100, 50) · 칸 8×16 인 자리표.
fn probe() -> RectF {
    RectF::new(vec2f(100., 50.), vec2f(8., 16.))
}

#[test]
fn the_probe_origin_is_cell_zero_zero() {
    assert_eq!(SessionView::cell_at(probe(), 100., 50.), Some((0, 0)));
    // 그 칸 안 아무 데나 눌러도 같은 칸이다 — 경계에서만 넘어간다.
    assert_eq!(SessionView::cell_at(probe(), 107.9, 65.9), Some((0, 0)));
}

#[test]
fn one_cell_right_and_down_lands_on_one_one() {
    assert_eq!(SessionView::cell_at(probe(), 108., 66.), Some((1, 1)));
    assert_eq!(SessionView::cell_at(probe(), 100. + 8. * 40., 50. + 16. * 7.), Some((40, 7)));
}

#[test]
fn a_click_above_or_left_of_the_canvas_is_not_a_cell() {
    // ★ 캔버스 위는 탭바다. 음수를 u16 으로 접으면 **엉뚱한 칸**(65535 근처)이 되고,
    // 그러면 탭바를 누를 때마다 화면 끝 패널이 반응한다.
    assert_eq!(SessionView::cell_at(probe(), 99., 60.), None);
    assert_eq!(SessionView::cell_at(probe(), 110., 49.), None);
}

// ── 휠(슬라이스 8) ───────────────────────────────────────────────────────────
//
// 좌표 보정이 생기기 전까지 GUI 의 휠은 대상을 **서버 판단**(활성 패널)에 맡기고
// 있었다. 아래가 그 자리를 지킨다 — 커서 아래 패널이 활성 패널과 **다를 때** 갈린다.

/// 좌우로 나뉜 두 패널(각 40칸)을 가진 상태. `active` 는 왼쪽(1)이다.
fn split_state() -> SessionState {
    let mut state = SessionState::new();
    let msg = serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "active": true},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 24},
        ]
    });
    state.apply(serde_json::from_value(msg).unwrap());
    state
}

#[test]
fn the_wheel_rolls_the_pane_under_the_cursor_not_the_active_one() {
    // ★ 이 테스트가 지키는 것. 활성 패널만 굴리면, 옆 패널을 보며 휠을 돌리는 사람은
    // **자기 눈앞이 아닌 곳**이 흘러가는 것을 본다. 라이브로도 이 장면을 찍었다
    // (리포트 슬라이스 8: 활성은 왼쪽인데 오른쪽에서 굴려 오른쪽만 움직였다).
    let state = split_state();
    assert_eq!(state.active_pane(), Some(1), "전제가 깨졌다");
    assert_eq!(SessionView::wheel_scroll(&state, true, Some((60, 5))).pane, Some(2));
    assert_eq!(SessionView::wheel_scroll(&state, true, Some((10, 5))).pane, Some(1));
}

#[test]
fn the_wheel_moves_the_same_three_lines_as_the_other_clients() {
    // 세 클라의 감각이 갈리면 같은 손짓이 화면마다 다르게 움직인다. 부호도 함께 본다 —
    // 뒤집히면 휠이 **반대로** 굴러간다(과거 방향이 +).
    let state = split_state();
    assert_eq!(SessionView::wheel_scroll(&state, true, None).delta, Some(3));
    assert_eq!(SessionView::wheel_scroll(&state, false, None).delta, Some(-3));
}

#[test]
fn a_wheel_outside_the_canvas_lets_the_server_decide() {
    // 탭바·아래 요약 구역에서 굴린 휠이다. 여기서 억지로 패널을 고르면 화면 끝 패널이
    // 반응한다 — 모르면 모른다고 하고 서버 판단(활성 패널)에 맡긴다.
    let state = split_state();
    assert_eq!(SessionView::wheel_scroll(&state, true, None).pane, None);
    assert_eq!(SessionView::wheel_scroll(&state, true, Some((10, 99))).pane, None);
    assert_eq!(SessionView::wheel_scroll(&state, true, Some((999, 5))).pane, None);
}

#[test]
fn a_wheel_before_the_first_frame_is_not_aimed_at_a_pane() {
    // 배치가 아직 없으면 좌표가 어디를 가리키는지 알 수 없다.
    let empty = SessionState::new();
    assert_eq!(SessionView::wheel_scroll(&empty, true, Some((10, 5))).pane, None);
}

#[test]
fn a_degenerate_probe_is_refused_instead_of_dividing_by_zero() {
    // 첫 프레임이나 글꼴 사고로 사각형이 0 이면, 짐작해서 처리하는 것보다 아무 일도
    // 안 하는 편이 낫다 — 엉뚱한 패널로 포커스가 가면 사용자는 왜 그런지 모른다.
    assert_eq!(SessionView::cell_at(RectF::new(vec2f(0., 0.), vec2f(0., 16.)), 5., 5.), None);
    assert_eq!(SessionView::cell_at(RectF::new(vec2f(0., 0.), vec2f(8., 0.)), 5., 5.), None);
    let nan = RectF::new(vec2f(0., 0.), vec2f(f32::NAN, 16.));
    assert_eq!(SessionView::cell_at(nan, 5., 5.), None);
}

// ── 큐 오라클 하네스 — **뷰를 통째로 세워 키를 먹인다** ────────────────────────
//
// # 왜 이제야 있나
//
// `SessionView::new` 가 `ViewContext` 를 요구하는 바람에 테스트가 이 뷰를 만들 수 없었다.
// 그래서 GUI 에는 TUI 의 `outgoing_after_*` 에 해당하는 것이 없었고, **G8p 에서 `pump()`
// 배선이 통째로 빠진 것을 워크스페이스 1287개 테스트 중 어느 것도 못 잡았다** — 잡은 것은
// 라이브 스크린샷이었다. 이 절이 그 구멍을 막는다.
//
// # 무엇을 안 지나나 (정직하게)
//
// 창이 진짜로 필요한 둘만 뺀다 — **클립보드 쓰기**와 **창 크기 보고**(`report_size`).
// 나머지(키 해석 · 모드 · 화면 스택 · 크롬 · 액션 → 명령 · 퍼올리기 · 큐 비우기)는 실제와
// **같은 순서로** 지난다. 링크도 흉내가 아니라 진짜다(`ServerLink::detached`).

use proto::link::{LinkEvent, Sent};
use proto::message::ServerMessage;

/// 소켓 없는 뷰 · 받을 것을 밀어 넣는 쪽 · 보낸 것이 쌓이는 자리.
fn harness() -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    // ★ 설정 쓰기를 **사물함으로 돌린다**(맨 처음 한 번만 먹는다). 액션 축 오라클이
    //   액션 전수를 먹이는데 그중 몇은 설정 파일을 고친다 — 안 돌리면 `cargo test` 가
    //   돌린 사람의 진짜 config 를 고친다(글자 배율은 다음 기동에 눈에 보인다).
    // ⛔ **이 자리도 런마다 제 몫이어야 한다**(pytmux-424) — 이름이 고정이면 같은
    //    기계에서 도는 두 `cargo test` 가 **같은 설정 파일 한 장**에 함께 쓴다.
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, tx, sent) = ServerLink::detached_authenticated("/tmp/test.sock", "test-token");
    // ★ 송신기 한 벌을 **살려 둔다**(pytmux-798): 호출자가 `tx` 를 버리면 채널이 닫혀 링크가 EOF 를
    //   읽고, 감독자의 재접속이 실패하면 뷰가 `ended` 가 된다 — «연결 안 됨» 판이 키를 먹으므로
    //   그때부터 키 오라클이 시간에 따라 갈린다(`keys_typed_while_renaming…` 가 그렇게 흔들렸다).
    //   EOF 를 보려는 시험은 `LinkEvent::Ended` 를 **명시해서** 보낸다.
    std::mem::forget(tx.clone());
    // 글꼴은 값 하나다 — 그리지 않는 테스트에서는 어느 id 든 상관없다.
    (
        SessionView::with_font(link, warpui::fonts::FamilyId(0)),
        tx,
        sent,
    )
}

/// 서버 메시지를 먹인 뒤 키를 먹이고, **서버로 실제 나간 것**을 돌려준다.
///
/// 키마다 `pump_headless` 를 한 번씩 돌리는 이유: 실제 GUI 도 프레임마다 한 번 돌고,
/// 스레드에서 오는 것(셸 결과)은 그 회전이 있어야 줍힌다.
fn sent_after(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<Outgoing> {
    let (mut view, tx, sent) = harness();
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for (key, mods) in keys {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    let out = sent.lock().unwrap().clone();
    out
}

/// 입력기 사실(`ime_render` · `ime`)만 골라낸다 — 주기 틱이 내는 것이 그 둘이다.
fn ime_facts(sent: &Sent) -> Vec<String> {
    sent.lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::ClientFact { name, .. }) if name.starts_with("ime") => {
                Some(name.clone())
            }
            _ => None,
        })
        .collect()
}

#[test]
fn wall_time_passing_inside_a_comparison_window_adds_no_ime_fact() {
    // pytmux-879 — 시험이 «이 조작이 내보낸 것»을 통째로 대조하는 동안 벽시계가 `IME_PERIOD`
    // 를 넘겨도 주기 틱의 `ime_render` 가 끼지 않는다. 종전에는 느린 상자에서 마우스 적합성
    // 시험이 `우리 wire=[{client_fact ime_render}]` 로 떨어졌다(CI macOS · 시간 의존).
    // ★ 시간을 **실제로** 흘린다 — 이 시험은 고친 방식을 모른다(하니스 조치를 빼면 운다).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    std::thread::sleep(IME_PERIOD * 3);
    view.pump_headless();
    assert_eq!(ime_facts(&sent), Vec::<String>::new(), "대조 창 안에 주기 틱의 입력기 사실이 끼었다");
}

#[test]
fn ime_render_is_told_once_per_connection_when_the_ime_clock_turns() {
    // pytmux-879 관문 ③ — 시계를 세웠다고 `ime_render` 알림(pytmux-392)이 죽으면 안 된다.
    // 시험이 시계를 밀면 주기 틱이 돌고, 연결마다 한 번 · 재접속 뒤 다시 한 번 알린다.
    let (mut view, _tx, sent) = harness();
    let told = |sent: &Sent| ime_facts(sent).iter().filter(|n| *n == "ime_render").count();
    view.pump_headless();
    assert_eq!(told(&sent), 0, "시계를 안 밀었는데 주기 틱이 돌았다");
    view.advance_ime_clock_for_test(IME_PERIOD);
    view.pump_headless();
    assert_eq!(told(&sent), 1, "주기가 찼는데 ime_render 를 안 알렸다");
    view.advance_ime_clock_for_test(IME_PERIOD);
    view.pump_headless();
    assert_eq!(told(&sent), 1, "같은 연결에서 ime_render 를 또 알렸다");
    view.apply_lifecycle(Happening::Reconnected);
    view.advance_ime_clock_for_test(IME_PERIOD);
    view.pump_headless();
    assert_eq!(told(&sent), 2, "재접속 뒤 ime_render 를 다시 안 알렸다");
}

fn layout_one_pane() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap()
}

fn three_tabs() -> Vec<ServerMessage> {
    vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "하나", "active": true},
            {"index": 1, "name": "둘"},
            {"index": 2, "name": "셋"},
        ]}))
        .unwrap(),
    ]
}

fn tab_preview_tabs() -> Vec<ServerMessage> {
    vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "하나", "wid": 10, "active": true},
            {"index": 1, "name": "둘", "wid": 20},
            {"index": 2, "name": "셋", "wid": 30},
            {"index": 3, "name": "원격", "wid": 40, "remote": true},
            {"index": 4, "name": "옛 서버"},
        ]}))
        .unwrap(),
    ]
}

#[test]
fn tab_preview_subscribes_once_after_dwell_and_closes_on_leave_or_press() {
    let (mut view, tx, sent) = harness();
    view.config.mouse = true;
    for msg in tab_preview_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let commands = || {
        sent.lock().unwrap().iter().filter_map(|item| match item {
            Outgoing::Command(Command::TabPreview { wid, on }) => Some((*wid, *on)),
            _ => None,
        }).collect::<Vec<_>>()
    };

    let now = Instant::now();
    let ms = |n| std::time::Duration::from_millis(n);
    for i in [0, 3, 4] {
        view.preview_hovered_tab_for_test = Some(i);
        view.tick_tab_preview(now);
        view.tick_tab_preview(now + ms(400));
        view.pump_headless();
        assert!(commands().is_empty());
    }

    view.preview_hovered_tab_for_test = Some(1);
    view.tick_tab_preview(now);
    view.tick_tab_preview(now + ms(399));
    view.pump_headless();
    assert!(commands().is_empty());

    view.tick_tab_preview(now + ms(400));
    view.tick_tab_preview(now + ms(401));
    view.pump_headless();
    assert_eq!(commands(), [(20, true)]);

    view.preview_hovered_tab_for_test = Some(2);
    view.tick_tab_preview(now + ms(500));
    view.tick_tab_preview(now + ms(899));
    view.pump_headless();
    assert_eq!(commands(), [(20, true), (20, false)]);
    view.tick_tab_preview(now + ms(900));
    view.pump_headless();
    assert_eq!(commands(), [(20, true), (20, false), (30, true)]);

    view.preview_hovered_tab_for_test = None;
    view.pump_headless();
    view.pump_headless();
    assert_eq!(commands(), [(20, true), (20, false), (30, true), (30, false)]);

    view.preview_hovered_tab_for_test = Some(1);
    view.tick_tab_preview(now + ms(1000));
    view.tick_tab_preview(now + ms(1400));
    view.pump_headless();
    assert!(view.begin_tab_press(1));
    view.tick_tab_preview(now + ms(2000));
    view.pump_headless();
    assert_eq!(
        commands(),
        [(20, true), (20, false), (30, true), (30, false), (20, true), (20, false)],
    );
}

#[test]
fn tab_preview_closes_and_unsubscribes_when_cursor_leaves_window() {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::Event;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, sent) = harness();
        view.config.mouse = true;
        for msg in tab_preview_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();

        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        app.update(move |ctx| {
            presenter.invalidate(WindowInvalidation { updated, ..Default::default() }, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let tab = scene.painted_texts().find(|t| t.text.contains("둘")).unwrap();
            let position = vec2f(
                tab.bounds.origin().x() + 1.,
                tab.bounds.origin().y() + tab.bounds.height() / 2.,
            );
            let mouse_move = |position| Event::MouseMoved {
                position,
                cmd: false,
                shift: false,
                is_synthetic: false,
            };
            let commands = || {
                sent.lock().unwrap().iter().filter_map(|item| match item {
                    Outgoing::Command(Command::TabPreview { wid, on }) => Some((*wid, *on)),
                    _ => None,
                }).collect::<Vec<_>>()
            };

            presenter.dispatch_event(mouse_move(position), ctx);
            handle.update(ctx, |view, _| {
                let now = Instant::now();
                assert_eq!(view.hovered_tab(), Some(1));
                view.tick_tab_preview(now);
                view.tick_tab_preview(now + TAB_PREVIEW_DELAY);
                view.pump_headless();
                assert_eq!(commands(), [(20, true)]);

                let frame = serde_json::from_value(serde_json::json!({
                    "t": "tab_preview", "wid": 20, "cols": 12, "rows": 4,
                    "panes": [{"id": 1, "x": 0, "y": 0, "w": 12, "h": 4,
                               "rows": [[["preview", {}]]]}],
                })).unwrap();
                tx.send(LinkEvent::Message(Box::new(frame))).unwrap();
                view.pump_headless();
                assert!(view.render_tab_preview().is_some());
            });

            // winit CursorLeft is delivered to the element tree as this outside move.
            presenter.dispatch_event(mouse_move(vec2f(-1., -1.)), ctx);
            handle.update(ctx, |view, _| {
                view.pump_headless();
                assert!(view.render_tab_preview().is_none(), "preview stayed open after leave");
                assert_eq!(commands(), [(20, true), (20, false)]);
                assert_eq!(view.hovered_tab(), None);
                assert!(view.preview_hover.is_none());
                assert!(view.state.tab_preview(20).is_none());
            });
        });
    });
}

#[test]
fn tab_preview_paints_live_frames_only_for_the_subscribed_tab() {
    let paint = |wid, text: &'static str, leave| {
        painted_scene_with_link(
            tab_preview_tabs(),
            &[],
            move |view, tx| {
                view.config.mouse = true;
                view.preview_hovered_tab_for_test = Some(1);
                let now = Instant::now();
                view.tick_tab_preview(now);
                view.tick_tab_preview(now + TAB_PREVIEW_DELAY);
                view.pump_headless();
                let send_frame = |wid, text| {
                    let frame = serde_json::from_value(serde_json::json!({
                        "t": "tab_preview", "wid": wid, "cols": 12, "rows": 4,
                        "panes": [{"id": 1, "x": 0, "y": 0, "w": 12, "h": 4,
                                   "rows": [[[text, {}]]]}],
                    })).unwrap();
                    tx.send(LinkEvent::Message(Box::new(frame))).unwrap();
                };
                send_frame(20, "");
                view.pump_headless();
                if leave {
                    view.preview_hovered_tab_for_test = None;
                    view.pump_headless();
                }
                send_frame(wid, text);
                view.pump_headless();
                if wid != 20 || leave {
                    assert!(view.state.tab_preview(wid).is_none());
                }
            },
            |scene| scene.layers().flat_map(|l| l.rects.iter()).count(),
        )
    };

    let none = shape_count(tab_preview_tabs());
    let blank = paint(20, "", false);
    assert!(blank > none);
    assert_eq!(paint(20, "ABC", false), blank + 3);
    assert_eq!(paint(30, "ABC", false), blank);
    assert_eq!(paint(20, "ABC", true), none);
}

#[test]
fn the_harness_itself_carries_a_key_to_the_server() {
    // ★ 이 오라클이 먼저다. 하네스가 아무것도 안 나르면 **아래 전부가 공허하게 통과한다** —
    // 이 저장소가 정확히 그 방식으로 두 번 속았다.
    let out = sent_after(vec![layout_one_pane()], &[(Key::Char('a'), Mods::NONE)]);
    assert_eq!(
        out,
        vec![Outgoing::Input(b"a".to_vec())],
        "하네스가 키를 서버까지 안 날랐다"
    );
}

#[test]
fn the_prefix_table_reaches_the_server_from_this_view() {
    // prefix c → 새 탭. 표는 core 가 갖지만 **부르는 배선은 뷰마다** 있다.
    let out = sent_after(
        vec![layout_one_pane()],
        &[(Key::Char('b'), Mods::CTRL), (Key::Char('c'), Mods::NONE)],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NewWindow { .. }))),
        "{out:?}"
    );
}

#[test]
fn esc_c_opens_a_tab_that_runs_claude_here() {
    // pytmux-137 — `esc c` 는 **지금 디렉토리에서 Claude Code 가 도는 새 탭**이다.
    // 재는 것 셋: ⑴ 명령이 실제로 나간다 ⑵ 자리가 `current` 다 ⑶ 실행할 것이 실린다.
    let out = sent_after(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char('c'), Mods::NONE)],
    );
    let sent = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::NewWindow { path, cmd }) => Some((path.clone(), cmd.clone())),
        _ => None,
    });
    assert_eq!(
        sent,
        Some(("current".to_owned(), Some("claude".to_owned()))),
        "{out:?}"
    );
}

#[test]
fn esc_n_still_opens_a_plain_shell_tab() {
    // ⛔ 옆자리를 안 건드렸는지 같이 잰다 — `esc n` 은 명령 없이 그대로다(pytmux-137).
    let out = sent_after(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char('n'), Mods::NONE)],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NewWindow { cmd: None, .. }))),
        "{out:?}"
    );
}

#[test]
fn a_destructive_key_asks_before_it_sends() {
    // prefix x 는 **확인 화면**을 세운다. 바로 나가면 파이썬보다 위험하다.
    let out = sent_after(
        vec![layout_one_pane()],
        &[(Key::Char('b'), Mods::CTRL), (Key::Char('x'), Mods::NONE)],
    );
    assert!(out.is_empty(), "묻지 않고 보냈다: {out:?}");
}

// ── 크롬 포커스(G8r) — TUI 와 **같은 것**을 GUI 에서도 본다 ────────────────────

#[test]
fn the_top_edge_takes_the_focus_to_the_tab_bar_and_enter_switches_tab() {
    let out = sent_after(
        three_tabs(),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Up, Mods::NONE),
            (Key::Right, Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { index: 1, .. }))),
        "{out:?}"
    );
}

#[test]
fn shift_arrows_on_the_tab_bar_move_the_selected_tab() {
    // 활성은 0번인데 **1번을 골라** 옮긴다 — 활성 탭을 옮기는 명령을 쓰면 여기서 죽는다.
    let out = sent_after(
        three_tabs(),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Up, Mods::NONE),
            (Key::Right, Mods::NONE),
            (Key::ShiftRight, Mods::NONE),
        ],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::MoveTab { index: 1, to: 2 }))),
        "{out:?}"
    );
}

#[test]
fn a_key_that_leaves_esc_mode_also_lets_go_of_the_chrome_focus() {
    let out = sent_after(
        three_tabs(),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Up, Mods::NONE),
            (Key::Char('2'), Mods::NONE),
            (Key::Escape, Mods::NONE),
            (Key::Right, Mods::NONE),
        ],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::SelectPaneDir { .. }))),
        "포커스가 탭바에 남아 방향키를 먹었다: {out:?}"
    );
}

#[test]
fn the_bottom_edge_takes_the_focus_to_the_badges_and_enter_runs_one() {
    // ⚠ 종전 이 테스트는 첫 배지가 `서버` 라는 것에 기대어 `RequestVersion` 을 봤다.
    //   §10-21ⓑ 로 `서버`·`시계`·`달력` 이 목록에서 빠지면서 그 전제가 사라졌다 —
    //   재는 것("아래로 내려가면 배지에 포커스가 가고 Enter 가 그것을 실행한다")은
    //   그대로 두고 **남아 있는 배지**로 재도록 고친다. 알림은 있을 때만 실리므로
    //   하나 만들어 두고 본다.
    //
    // ★ **2026-08-23 에 차례가 바뀌었다**(pytmux-367): 알림 배지가 정본과 같이 **우측
    //   무리의 머리**로 옮겨 가면서 `badges()` 의 차례도 눈에 보이는 왼→오를 따르게 됐다
    //   — 이제 `⇕`(왼쪽)가 먼저이고 알림이 그 다음이다. 그래서 여기서도 한 칸 옮겨
    //   누른다. 재는 것은 그대로다(아래로 내려가면 배지에 포커스가 가고 Enter 가 그것을
    //   실행한다) — 바뀐 것은 **어느 배지가 첫 칸인가**뿐이다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.state.note_notice(String::from("무언가 알림"));
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    // ★ 2026-11-13(pytmux-604): 하단 동선이 정본 `_status_buttons` 차례가 됐다 — Claude
    //   배지가 없으면 **알림이 첫 칸**이고 그 뒤가 우측 구간의 서버·시계·달력이다.
    view.handle_key(Key::Enter, Mods::NONE);
    assert_eq!(
        view.screens.top(),
        Some(base::screens::Screen::Notices),
        "아래 모서리에서 배지 포커스를 돌려 Enter 를 눌렀는데 알림이 안 열렸다"
    );
}

// ── 시스템 표식 자리(pytmux-183) ───────────────────────────────────────────────

fn prompt_clear_on() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "prompt_clear": true
    }))
    .unwrap()
}

#[test]
fn system_badges_sit_in_the_bottom_status_bar_not_the_tab_bar() {
    // 사용자 요청(pytmux-183): 시스템 표식 자리를 정본에 맞춘다 — 정본은 **좌하단**
    // 클러스터이고 GUI 는 좌상단(탭바 앞)이었다. (그때 잰 표식은 `[자동재개]` 였고 그
    // 기능은 pytmux-526 에서 걷었다 — 같은 클러스터의 `[프롬프트클리어]` 로 잰다.)
    //
    // ⚠ 감시류가 2026-07-30 에 **같은 이유로 먼저** 내려간 선례가 있다
    // (`monitor_badges_sit_in_the_bottom_status_bar_not_the_tab_bar`) — 재는 방법도 같다:
    // 프레임은 위에서 아래로 그려지므로, 탭바에 남아 있으면 캔버스보다 먼저 그려진다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen, prompt_clear_on()], &[]);
    let badge_at = painted.iter().position(|t| t.contains("[프롬프트클리어]"));
    let canvas_at = piece_position(&painted, "HELLO-ORACLE");
    let badge_at =
        badge_at.unwrap_or_else(|| panic!("[프롬프트클리어] 표식이 프레임에 없다: {painted:?}"));
    let canvas_at = canvas_at.unwrap_or_else(|| panic!("캔버스가 없다: {painted:?}"));
    assert!(
        badge_at > canvas_at,
        "[프롬프트클리어] 가 아직 캔버스보다 먼저 그려진다(= 탭바에 남았다): {painted:?}"
    );
}

#[test]
fn an_old_server_saying_autoresume_draws_no_badge() {
    // pytmux-526: 토큰리밋 자동재개를 걷었다(Claude Code CLI 가 한도 리셋 뒤 스스로 이어
    // 간다). 걷기 전 서버가 `autoresume: true` 를 실어 보내도 표식이 다시 서면 안 된다 —
    // 누를 판도, 뒤집을 명령도 이제 없다.
    let old: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "autoresume": true
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), old], &[]);
    assert!(
        !painted.iter().any(|t| t.contains("[자동재개]") || t.contains("Auto-resume")),
        "걷은 자동재개 표식이 그려졌다: {painted:?}"
    );
}

#[test]
fn the_notices_badge_sits_at_the_head_of_the_right_hand_group_like_the_canon() {
    // 제보(첨부 4장): 같은 서버·같은 순간에 두 클라를 나란히 놓으면 알림 배지가 정본은
    // **오른쪽 아래**(`≡2` 가 `alienware 18:26 …` 바로 앞), GUI 는 **왼쪽 아래**였다.
    // 사용자 요청은 *"tui를 기준으로 맞춰야 합니다"* 였다.
    //
    // ⛔ 「오른쪽 **끝**」이 아니라 「오른쪽 **무리의 머리**」다 — host·시각·날짜가 그
    //    뒤로 온다(정본 `_render_main` §10-8 주석).
    let painted = painted_after_setup(vec![layout_one_pane()], &[], |v| {
        v.state.note_notice(String::from("무언가 알림"));
    });
    let line = painted
        .iter()
        .find(|l| l.contains("알림"))
        .unwrap_or_else(|| panic!("알림 배지가 어느 줄에도 없다: {painted:?}"));
    let notices_at = line.find("알림").expect("방금 찾은 글자가 사라졌다");
    // `⇕`(터치 스크롤)는 정본에서도 **왼쪽**이라 그대로다 — 알림만 오른쪽으로 갔다.
    if let Some(touch_at) = line.find('⇕') {
        assert!(
            touch_at < notices_at,
            "알림이 아직 `⇕` 보다 왼쪽에 있다(= 왼쪽 무리에 남았다): {line:?}"
        );
    }
}

#[test]
fn the_focus_ring_walks_the_badges_in_the_order_they_are_drawn() {
    // ⚠ 제보의 「고칠 때 같이 봐야 할 것」: 크롬 포커스 순환이 `badges()` 차례를 쓴다 —
    //    눈에 보이는 자리와 탭 순서가 어긋나면 사용자는 화살표가 어디로 갈지 못 읽는다.
    //    그래서 그 목록의 차례가 곧 **왼→오**여야 한다.
    let mut state = proto::SessionState::default();
    state.apply(serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap());
    state.note_notice(String::from("무언가"));
    let badges = state.badges();
    assert!(
        badges.contains(&base::Badge::Notices),
        "알림이 목록에 없다 — 단언이 공허해진다: {badges:?}"
    );
    // ⚠ **알림은 언제나 마지막이다.** 종전에는 그 앞에 `⇕`(터치 스크롤)가 있어서 둘의
    //   자리를 견줬는데, 그 배지를 걷어(pytmux-377) 지금 이 목록에 설 수 있는 것은
    //   알림 하나뿐이다. 그래도 재는 뜻은 그대로다 — 배지를 새로 들이면서 **뒤에**
    //   붙이면 그 순간 포커스 차례가 화면 차례(왼→오)와 어긋나고, 여기가 운다.
    assert_eq!(
        badges.last(),
        Some(&base::Badge::Notices),
        "알림이 마지막이 아니다(새 배지는 그 **앞**에 선다): {badges:?}"
    );
}

// ── 퍼올리기 자체 — G8p 가 통째로 빠졌던 자리 ────────────────────────────────

#[test]
fn a_selection_reply_reaches_the_server_buffer() {
    // 이 길은 **오라클이 하나도 없었다** — 클립보드 쓰기가 창을 요구해서 통째로 테스트
    // 밖에 있었다. 서버 버퍼로 가는 절반은 창과 무관하다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(serde_json::json!({"t": "selection", "text": "복사한 것"}))
            .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::SetBuffer { .. }))),
        "{out:?}"
    );
}

#[test]
fn a_delta_without_a_baseline_asks_for_a_full_frame() {
    // 서버가 기준 없는 델타를 보내면 화면이 조용히 멎는다 — 그때 다시 그려 달라고 청하는
    // 것이 뷰의 일이다(상태 누적기는 소켓을 모른다).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(
            serde_json::json!({"t": "screen-delta", "pane": 1, "rows": [], "seq": 2}),
        )
        .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::RequestRedraw))),
        "{out:?}"
    );
}

/// 감독자가 시도를 끝낼 때까지(또는 조건이 설 때까지) 퍼올린다 — 상한 10초.
fn pump_until(view: &mut SessionView, mut done: impl FnMut(&SessionView) -> bool) {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
    while !done(view) {
        assert!(std::time::Instant::now() < deadline, "시한 안에 안 섰다");
        view.pump_headless();
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// **진짜 셸**을 띄우는 시험이 그 결과를 기다리는 한 자리(pytmux-975).
///
/// 조건이 서면 바로 돌아오므로 상한은 통과 시간을 안 늘린다. 상한이 넉넉한 까닭: 이
/// 상자는 프로세스 기동이 겹치면 10초를 넘기기도 하고(합본 게이트 안에서 종전 5초
/// 상한 — `25ms × 200` — 이 두 시험을 떨어뜨렸다), 셸이 뜨는 시간은 이 시험이 재는
/// 것이 아니다. 단언은 부르는 쪽이 제 문구로 한다 — 그래서 bool 을 돌려준다.
fn pump_until_shell(view: &mut SessionView, mut done: impl FnMut(&SessionView) -> bool) -> bool {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(30);
    loop {
        view.pump_headless();
        if done(view) {
            return true;
        }
        if std::time::Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(std::time::Duration::from_millis(25));
    }
}

#[test]
fn the_link_ending_is_noticed() {
    // pytmux-585: 예고 없는 끝은 **곧장 끝이 아니다** — 정본처럼 드롭 예산(25회)만큼 다시
    // 붙어 보고, 못 붙으면 정본과 같은 `msg.server_lost` 글로 끝난다(기록판 링크는 갈 곳이 없다).
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Ended("서버가 닫았다".into())).unwrap();
    view.pump_headless();
    assert!(!view.is_ended(), "첫 EOF 에서 끝났다 — 다시 붙어 보지 않았다");
    assert!(view.supervisor.attempting());
    pump_until(&mut view, |v| v.is_ended());
    // 바닥 줄은 `연결 종료: <정본 글>` 꼴이다(`status::message_line` — 끊김 줄의 GUI 머리말).
    let flash = view.live_flash_for_test().expect("끝난 문구가 바닥 줄에 없다");
    assert!(flash.text.ends_with(&base::lifecycle::Ending::Lost.message()), "{}", flash.text);
}

/// 부를 때마다 새 기록판 링크를 돌려주는 접속자 — 그 링크에 밀어 넣을 쪽을 남긴다.
fn reattaching_connector() -> (
    proto::supervise::Connector,
    std::sync::Arc<std::sync::Mutex<Vec<std::sync::mpsc::Sender<LinkEvent>>>>,
) {
    let pushers: std::sync::Arc<std::sync::Mutex<Vec<std::sync::mpsc::Sender<LinkEvent>>>> =
        Default::default();
    let keep = pushers.clone();
    let connect: proto::supervise::Connector = std::sync::Arc::new(move |spec, _, _| {
        let (link, tx, _sent) = ServerLink::detached(spec);
        keep.lock().unwrap().push(tx);
        Ok(link)
    });
    (connect, pushers)
}

#[test]
fn a_dropped_link_is_replaced_and_the_new_one_is_pumped() {
    // ★ 양성 오라클: 다시 붙은 **새 링크의 메시지가 실제로 화면 상태에 닿는다**. 종전에는
    //   끊기면 펌프 루프가 멈췄다(main.rs) — 링크를 바꿔도 아무것도 안 읽혔다.
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    tx.send(LinkEvent::Ended("드롭".into())).unwrap();
    pump_until(&mut view, |_| !pushers.lock().unwrap().is_empty());
    pump_until(&mut view, |v| !v.supervisor.attempting());
    assert!(!view.is_ended());
    let fresh = pushers.lock().unwrap()[0].clone();
    fresh
        .send(LinkEvent::Message(Box::new(layout_one_pane())))
        .unwrap();
    view.pump_headless();
    assert_eq!(view.state.active_pane(), Some(1), "새 링크의 layout 이 안 먹었다");
    let notices: Vec<String> = view.state.notices().map(|n| n.line()).collect();
    assert!(
        notices.iter().any(|n| n.contains(base::lifecycle::reconnected_resync())),
        "{notices:?}"
    );
}

#[test]
fn bye_says_the_canonical_terminated_line_and_does_not_reconnect() {
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Bye))).unwrap();
    tx.send(LinkEvent::Ended("닫힘".into())).unwrap();
    view.pump_headless();
    assert!(view.is_ended());
    let text = view.live_flash_for_test().map(|f| f.text).unwrap_or_default();
    assert!(text.ends_with(&base::lifecycle::Ending::Terminated.message()), "{text}");
    assert!(!view.supervisor.attempting());
    assert!(pushers.lock().unwrap().is_empty());
}

/// pong 을 `rtt` 초 왕복으로 `n` 번 먹인다.
fn feed_pongs(view: &mut SessionView, tx: &std::sync::mpsc::Sender<LinkEvent>, n: usize, rtt: f64) {
    for _ in 0..n {
        let ts = view.pinger.now() - rtt;
        tx.send(LinkEvent::Message(Box::new(ServerMessage::Pong { ts: Some(ts) }))).unwrap();
        view.pump_headless();
    }
}

#[test]
fn a_remote_link_reconnects_after_twenty_bad_pongs() {
    // pytmux-639 · 정본 `_net_sample`: 원격에서 임계 초과가 `net_recover_n`(20) 번 이어지면
    // 강제 재접속(`reconnect_now("auto")`). 상태기계와 감독자는 있었고 **부르는 자리**가 없었다.
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(false, connect);
    feed_pongs(&mut view, &tx, 19, 0.9);
    assert!(!view.supervisor.attempting() && pushers.lock().unwrap().is_empty(), "19 번에 걸었다");
    assert!(view.state.rtt().degraded, "원격인데 외곽선이 안 빨개졌다");
    feed_pongs(&mut view, &tx, 1, 0.9);
    pump_until(&mut view, |_| !pushers.lock().unwrap().is_empty());
    let notices: Vec<String> = view.state.notices().map(|n| n.line()).collect();
    assert!(!notices.is_empty(), "재접속 알림이 없다");
}

#[test]
fn a_local_link_never_reconnects_on_bad_pongs_nor_turns_red() {
    // 정본 `_net_local` — 로컬 RTT 스파이크는 이벤트 루프 지터다(§10-F).
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    feed_pongs(&mut view, &tx, 45, 0.9);
    view.pump_headless();
    assert!(pushers.lock().unwrap().is_empty() && !view.supervisor.attempting(), "로컬인데 다시 붙었다");
    assert!(!view.state.rtt().degraded, "로컬인데 외곽선이 빨개졌다");
}

#[test]
fn restarting_then_eof_reconnects_and_says_restart_done() {
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Restarting { relaunch: false })))
        .unwrap();
    tx.send(LinkEvent::Ended("execv".into())).unwrap();
    pump_until(&mut view, |v| !v.supervisor.attempting() && !pushers.lock().unwrap().is_empty());
    let notices: Vec<String> = view.state.notices().map(|n| n.line()).collect();
    assert!(notices.iter().any(|n| n.contains(base::lifecycle::server_restarting())), "{notices:?}");
    assert!(notices.iter().any(|n| n.contains(base::lifecycle::restart_done())), "{notices:?}");
    assert!(!view.is_ended());
}

#[test]
fn a_handshake_refusal_ends_with_the_reason_not_an_empty_line() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Error {
        msg: String::new(),
        error: Some("auth_failed".into()),
        server_proto: None,
    })))
    .unwrap();
    view.pump_headless();
    assert!(view.is_ended());
    let text = view.live_flash_for_test().map(|f| f.text).unwrap_or_default();
    let want = base::lifecycle::Ending::Refused(base::lifecycle::Refusal::AuthFailed).message();
    assert!(text.ends_with(&want), "{text}");
}

#[test]
fn manual_reconnect_revives_an_ended_window() {
    let (mut view, tx, _sent) = harness();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Bye))).unwrap();
    view.pump_headless();
    assert!(view.is_ended());
    view.apply_action_for_test(base::keymap::Action::Reconnect);
    pump_until(&mut view, |v| !v.supervisor.attempting());
    assert!(!view.is_ended(), "수동 reconnect 가 끝난 창을 못 살렸다");
    assert_eq!(pushers.lock().unwrap().len(), 1);
}

#[test]
fn a_shell_result_reaches_the_screen_through_pump() {
    // ★ **G8p 에서 통째로 빠졌던 바로 그 배선**이다. 셸은 스레드에서 돌고 결과는
    // 퍼올리기가 줍는다 — 그 한 줄이 없으면 결과 화면이 영원히 빈다. 당시 이 크레이트에는
    // 뷰를 세울 방법이 없어 라이브 스크린샷만이 그것을 잡았다.
    let (mut view, _tx, _sent) = harness();
    view.state.apply(layout_one_pane());
    // 팔레트 → run-shell → 명령. 액션을 직접 부르지 않는 이유는 늘 같다 —
    // **그 키가 실제로 걸려 있는지**까지 봐야 한다.
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("run-shell".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend("echo pytmuxhello".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    // 스레드 결과를 기다린다. **안 기다리면 아무 일도 안 일어난 채로 통과한다**(G8p §4.1).
    pump_until_shell(&mut view, |v| !v.state.shell_output().is_empty());
    let out = view.state.shell_output().join("\n");
    assert!(out.contains("pytmuxhello"), "셸 결과가 화면에 안 담겼다: {out:?}");
}

// ── lang(i18n) — GUI 에서도 같은 배선이 돈다 ──────────────────────────────────

#[test]
fn picking_a_language_runs_the_whole_wiring_in_the_gui_too() {
    // TUI 의 같은 이름 오라클과 한 쌍이다 — 클라 안에서 끝나는 액션(SetLang)은
    // `action_to_command` 가 None 이라 **뷰마다 손 배선**이 있고, 그 배선은 한쪽만
    // 빠질 수 있다(G8p 의 pump 처럼). 전역 로케일을 안 바꾸는 설계(지금 로케일과
    // 같은 ko 를 고른다)와 그 이유는 TUI 쪽 주석 참조.
    let dir = std::env::temp_dir().join(format!("pytmux-gui-lang-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let lang_file = dir.join("default.sock.lang");
    base::i18n::set_persist_path(lang_file.clone());
    let (mut view, _tx, sent) = harness();
    view.state.apply(layout_one_pane());
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("lang".chars().map(|c| (Key::Char(c), Mods::NONE)));
    // 이름만 친 선택지 명령 = 선택지 모드(pytmux-634 · 정본 `_run_choice`) — 첫 강조가 한국어(ko)라
    // `Enter` 한 번이 곧 고르기다(종전에는 폼이 떴고 `Enter` 를 한 번 더 쳤다).
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    assert!(
        view.state.notices().any(|n| n.text.contains("언어: 한국어")),
        "언어 전환 피드백 알림이 없다"
    );
    assert_eq!(
        std::fs::read_to_string(&lang_file).ok().as_deref(),
        Some("ko"),
        "선택이 .lang 에 영속되지 않았다"
    );
    // 서버로는 아무것도 안 나간다 — 로케일은 per-user 다.
    assert!(
        sent.lock().unwrap().is_empty(),
        "클라 안에서 끝나야 하는데 서버로 나갔다"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

// ── 마우스 크롬(68332 빚) — 탭·`[+]`·`[x]`·배지 클릭이 Enter 와 같은 길로 간다 ──
//
// Hoverable(레이아웃 히트테스트) → `ViewAction::ChromeClick` → `chrome_click` 중
// 앞 구간은 창 없이 못 세운다(엘리먼트 이벤트 디스패치가 레이아웃을 요구한다) —
// 그 구간은 라이브(frame-dump 로 그림 · Windows 하네스로 클릭)가 잡고, 여기서는
// **판정·배선 구간**(core `chrome::click` → `apply_action` → 큐)을 잰다.

#[test]
fn the_summary_area_no_longer_takes_a_row_from_the_canvas() {
    // ★ 종전 이 자리의 오라클은 "머리줄을 누르면 크롬 높이가 바뀐다"였다(접기 계약).
    //   §10-21ⓓ 로 그 구역이 **화면에서 빠지면서** 접기 자체가 사라졌다 — 이제 재는
    //   것은 그 반대다: 블록이 생겨도 크롬 높이가 **안 늘어난다**(그만큼 캔버스가 늘
    //   넓다). 그것이 이 제보가 하려던 일 전체다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let empty = view.footer_lines();
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(serde_json::json!({
            "t": "blocks", "pane": 1,
            "blocks": [{"command": "ls", "state": "done", "exit": 0, "start_row": 0}]
        }))
        .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    assert!(!view.state.active_blocks().is_empty(), "블록이 안 들어왔다 — 단언이 공허해진다");
    assert_eq!(
        view.footer_lines(),
        empty,
        "블록이 생겼다고 크롬이 한 줄 더 먹는다 — 요약 구역이 아직 화면에 있다(ⓓ)"
    );
}

#[test]
fn the_summary_is_reachable_as_a_panel() {
    // 화면에서 뺐으면 **여는 길**이 있어야 한다(제보: "별도 명령어나 메뉴로").
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(view.apply_action_for_test(base::Action::ShowSummary));
    assert_eq!(view.screens.top(), Some(base::screens::Screen::Summary));
}

#[test]
fn a_chrome_click_travels_the_same_road_as_enter() {
    use base::chrome::ClickTarget;
    use base::TabSpot;
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 둘째 탭 클릭 → 전환이 나간다.
    view.chrome_click(ClickTarget::Spot(TabSpot::Tab(1)));
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::SelectWindow { index: 1, .. })
        )),
        "탭 클릭이 전환으로 안 나갔다: {:?}",
        sent.lock().unwrap()
    );
    // `[+]` 클릭 → 새 탭이 나간다.
    view.chrome_click(ClickTarget::Spot(TabSpot::New));
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::NewWindow { .. })
        )),
        "[+] 클릭이 새 탭으로 안 나갔다"
    );
    // `[x]` 클릭 → **확인 없이는 안 나간다**(Enter 와 같은 확인 화면 길).
    view.chrome_click(ClickTarget::Spot(TabSpot::Close));
    view.pump_headless();
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::KillWindow))),
        "확인 없이 탭 닫기가 나갔다"
    );
    // 서버 배지 클릭 → 정보 팝업이 버전을 청한다.
    view.handle_key(Key::Escape, Mods::NONE); // 확인 화면을 닫고
    view.pump_headless();
    view.chrome_click(ClickTarget::Badge(base::Badge::Host));
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::RequestVersion)
        )),
        "서버 배지 클릭이 정보 요청으로 안 나갔다"
    );
}

// ── 팝업 완성(68295 빚) — w/h 와이어 · 마우스는 팝업이 먼저(GUI 도 같은 한 벌) ──

#[test]
fn the_popup_wants_and_the_modal_wheel_work_in_the_gui_too() {
    let popup_layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "sh"}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8, "title": "top"}
    }))
    .unwrap();
    // ① 물음 대답의 `-w/-h` 가 와이어에 실린다(판정은 proto 한 벌 — TUI 와 같은 문법).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    // 명령은 팔레트 줄에서 바로 받는다(pytmux-7) — 인자 없이 치면 묻지 않고 사용법이다(pytmux-664).
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("display-popup -w 40 -h 10 top".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    let frame = sent
        .lock()
        .unwrap()
        .iter()
        // 첫 명령이 아니라 **팝업 명령**을 찾는다 — macOS 에서는 그보다 먼저 `client_fact`
        // (IME·글꼴 같은 클라 사실)가 나가 첫 명령으로 잡혔다(pytmux-773 · CI macos).
        .filter_map(|o| match o {
            Outgoing::Command(cmd) => Some(cmd.to_frame()),
            _ => None,
        })
        .find(|f| f["action"] == "popup_open")
        .expect("팝업 명령이 안 나갔다");
    assert_eq!(frame["w"], 40);
    assert_eq!(frame["h"], 10);
    // ② 팝업이 떠 있으면 휠은 팝업 것이다(모달) — 팝업 앱이 추적 안 하면 **삼킨다**(pytmux-633 ·
    //   정본 `_popup_wheel`). 종전에는 팝업 id 로 스크롤을 보냈는데 서버 `_handle_scroll` 은
    //   팝업을 모르고 활성 트리 패널을 굴렸다(안 보이는 뒤 패널이 흘렀다).
    tx.send(LinkEvent::Message(Box::new(popup_layout))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    assert!(view.handle_wheel(true, Some((75, 20))), "팝업 위 휠을 안 먹었다");
    view.pump_headless();
    let leaked: Vec<_> = sent
        .lock()
        .unwrap()
        .iter()
        .filter(|o| matches!(o, Outgoing::Scroll(_) | Outgoing::Mouse { .. }))
        .cloned()
        .collect();
    assert!(leaked.is_empty(), "추적 안 하는 팝업 위 휠이 무언가를 굴렸다: {leaked:?}");
}

#[test]
fn the_wheel_reaches_the_popup_app_in_the_gui_too() {
    // popup.mouse 광고가 서면 GUI 도 팝업 안 앱에 휠 리포트를 넘긴다(TUI 와 한 벌).
    let popup_layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "sh"}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8, "title": "top",
                  "mouse": 2, "mouse_sgr": true}
    }))
    .unwrap();
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(popup_layout))).unwrap();
    view.pump_headless();
    view.handle_wheel(true, Some((15, 8)));
    view.pump_headless();
    let sent = sent.lock().unwrap();
    let reports: Vec<_> = sent
        .iter()
        .filter_map(|o| match o {
            Outgoing::Mouse { pane, data } => {
                Some((*pane, String::from_utf8_lossy(data).into_owned()))
            }
            _ => None,
        })
        .collect();
    // 팝업 내용은 (11,6) 시작 → 1-based 로 열 5, 행 3. 64 = WheelUp.
    assert_eq!(reports, vec![(99, "\u{1b}[<64;5;3M".to_owned())], "휠 리포트가 안 갔다");
    assert!(
        !sent.iter().any(|o| matches!(o, Outgoing::Scroll(_))),
        "뷰 스크롤로도 샜다"
    );
}

#[test]
fn mouse_off_kills_the_wheel_on_the_canvas_too() {
    // ★ pytmux-582 — 정본 휠 핸들러의 첫 줄이 `if not self.app.mouse_enabled: return` 이다.
    //   두 갈래(앱 전달 · 우리 스크롤백)를 **둘 다** 잰다: 왼쪽은 마우스 앱(휠 리포트가
    //   나갈 자리), 오른쪽은 셸(스크롤 프레임이 나갈 자리).
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "active": true,
             "mouse": 1, "mouse_sgr": true},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 24},
        ]
    }))
    .unwrap();
    let wheel = |mouse: bool| {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout.clone()))).unwrap();
        view.pump_headless();
        view.config.mouse = mouse;
        view.handle_wheel(true, Some((10, 5)));
        view.handle_wheel(false, Some((60, 5)));
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        let reports = out.iter().filter(|o| matches!(o, Outgoing::Mouse { .. })).count();
        let scrolls = out.iter().filter(|o| matches!(o, Outgoing::Scroll(_))).count();
        (reports, scrolls)
    };
    // 양성 먼저 — 켜져 있으면 둘 다 나간다(아니면 아래 부정 단언은 «늘 0» 으로도 통과한다).
    assert_eq!(wheel(true), (1, 1), "마우스가 켜져 있는데 휠이 안 나갔다");
    assert_eq!(wheel(false), (0, 0), "`set mouse off` 인데 휠이 나갔다");
}

#[test]
fn a_click_on_a_mouse_app_sends_press_and_release_from_where_it_was_pressed() {
    // ★ pytmux-19 의 **호출부** 오라클. 위 순수 판정만 재면 "판정은 맞는데 아무 데서도
    //   안 부른다"가 통과한다 — 그게 정확히 종전 상태였다(뗄 때 포커스만 옮겼다).
    let (mut view, tx, sent) = harness();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "claude",
                   "active": true, "mouse": 1, "mouse_sgr": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    view.pump_headless();
    // 누르고 — 안 끌고 — 뗀다. 뗀 자리는 한 칸 옆이다(손이 흔들린 클릭).
    view.handle_mouse_down((7, 3), false);
    view.handle_mouse_up(Some((8, 3)));
    view.pump_headless();
    let sent = sent.lock().unwrap();
    let reports: Vec<String> = sent
        .iter()
        .filter_map(|o| match o {
            Outgoing::Mouse { data, .. } => Some(String::from_utf8_lossy(data).into_owned()),
            _ => None,
        })
        .collect();
    // SGR 1-based · 패널 원점 (0,0) → 열 8 행 4. 0=버튼1 누름, m=뗌.
    assert_eq!(
        reports,
        vec!["\u{1b}[<0;8;4M".to_owned(), "\u{1b}[<0;8;4m".to_owned()],
        "클릭이 앱에 안 갔거나 좌표가 **뗀 자리**로 갔다"
    );
}

#[test]
fn a_click_where_no_app_listens_sends_nothing_to_the_pane() {
    // 마우스를 안 켠 앱에 리포트를 보내면 그 바이트가 프롬프트에 **글자로 찍힌다**.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.handle_mouse_down((7, 3), false);
    view.handle_mouse_up(Some((7, 3)));
    view.pump_headless();
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Mouse { .. })),
        "안 켠 앱에 마우스 리포트를 보냈다"
    );
}

// ── 끌기 임계 `mouse-drag-threshold` · pytmux-577 ─────────────────────────────
//
// 정본은 누른 자리에서 **임계(기본 3칸) 이상** 움직여야 끌기로 확정하고, 미만이면 클릭이다
// (`clientwidgets.py` `on_mouse_move` 의 `_sel_pending`). 종전 GUI 는 «좌표가 같은가»만 봐서
// 한 칸 밀린 클릭이 선택 → 자동 복사가 되어 클립보드를 덮었다.

/// 마우스를 켠 앱(SGR)이 도는 패널 하나 + 그 화면. 클릭이면 앱에 리포트가, 끌기면
/// `CopyRange` 가 나가므로 **두 길이 서로 다른 프레임**으로 갈린다 — 큐 하나로 갈래를 잰다.
fn mouse_app_view(threshold: u16) -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "claude",
                   "active": true, "mouse": 1, "mouse_sgr": true}]
    }))
    .unwrap();
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["0123456789abcdef", {}]], [["0123456789abcdef", {}]],
                 [["0123456789abcdef", {}]], [["0123456789abcdef", {}]]],
        "cursor": null, "wrap": [], "top": 0
    }))
    .unwrap();
    for msg in [layout, screen] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 이 상자의 설정 파일과 무관하게 — 재는 값은 손으로 세운다.
    view.config.mouse = true;
    view.config.mouse_drag_copy = base::config::DragCopy::On;
    view.config.mouse_drag_threshold = threshold;
    (view, sent)
}

/// 누르고(`from`) → `to` 로 끌고 → 거기서 뗀다. 끌기 도중 선택이 섰는지와 **나간 것**을 준다.
fn press_drag_release(
    view: &mut SessionView,
    sent: &Sent,
    from: (u16, u16),
    to: (u16, u16),
) -> (bool, Vec<Outgoing>) {
    view.handle_mouse_down(from, false);
    view.handle_mouse_drag(Some(to));
    let selecting = view.selection.is_some();
    view.handle_mouse_up(Some(to));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    (selecting, out)
}

fn mouse_reports(out: &[Outgoing]) -> Vec<String> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Mouse { data, .. } => Some(String::from_utf8_lossy(data).into_owned()),
            _ => None,
        })
        .collect()
}

fn copied(out: &[Outgoing]) -> bool {
    out.iter().any(|o| matches!(o, Outgoing::Command(Command::CopyRange { .. })))
}

#[test]
fn the_drag_threshold_measures_cells_like_the_canon() {
    // 정본 식: `max(abs(dx), abs(dy)) >= max(1, thr)` — 칸 단위 체비셰프.
    let at = |p, q, t| SessionView::drag_passes_threshold(p, q, t);
    assert!(!at((7, 3), (9, 3), 3), "가로 2칸은 3 미만이다");
    assert!(at((7, 3), (10, 3), 3), "가로 3칸이면 끌기다");
    assert!(at((7, 3), (7, 0), 3), "세로도 같은 자다");
    assert!(!at((7, 3), (9, 5), 3), "대각선 2칸은 2칸이다(맨해튼 4 가 아니다)");
    assert!(at((10, 3), (7, 3), 3), "거꾸로 끌어도 같다");
    assert!(at((7, 3), (8, 3), 1), "임계 1 = 종전처럼 한 칸");
    assert!(at((7, 3), (8, 3), 0), "임계 0 은 1 로 본다(정본 `max(1, …)`)");
    assert!(!at((7, 3), (7, 3), 0), "안 움직였으면 어떤 임계에서도 끌기가 아니다");
}

#[test]
fn a_two_cell_wobble_under_the_default_threshold_is_still_a_click() {
    // ★ 호출부 오라클(관문 ①) — 판정 함수만이 아니라 **끌기 핸들러가 그 판정을 보나**.
    //   기본값으로 잰다: 그 값이 1 로 되돌아가도 이 시험이 운다.
    let default = base::Config::default().mouse_drag_threshold;
    assert_eq!(default, 3, "GUI 기본 임계가 정본(3)과 다르다");
    let (mut view, sent) = mouse_app_view(default);
    let (selecting, out) = press_drag_release(&mut view, &sent, (7, 3), (9, 3));
    assert!(!selecting, "2칸 흔들렸는데 선택이 섰다 — 클립보드를 덮는 그 결함이다");
    assert!(!copied(&out), "임계 미만인데 복사 요청이 나갔다: {out:?}");
    // 클릭으로 갔다 — 누른 자리에서 누름+뗌(정본 `_sel_pending` 의 up 갈래).
    assert_eq!(
        mouse_reports(&out),
        vec!["\u{1b}[<0;8;4M".to_owned(), "\u{1b}[<0;8;4m".to_owned()],
        "임계 미만에서 뗐는데 클릭이 앱에 안 갔다"
    );
}

#[test]
fn three_cells_start_a_selection_and_copy_it() {
    let (mut view, sent) = mouse_app_view(3);
    let (selecting, out) = press_drag_release(&mut view, &sent, (7, 3), (10, 3));
    assert!(selecting, "3칸 끌었는데 선택이 안 섰다");
    assert!(copied(&out), "끌고 뗐는데 복사 요청이 안 나갔다: {out:?}");
    assert!(mouse_reports(&out).is_empty(), "끌기가 클릭으로도 샜다: {out:?}");
}

// ── 선택 하이라이트(pytmux-687) ─────────────────────────────────────────────

fn selection_highlight_view(reversed_cell: bool) -> SessionView {
    let (mut view, tx, _sent) = harness();
    let screen = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [
            [["0123456789", {}]],
            [["ab", {}], ["c", {"rv": reversed_cell}], ["defghij", {}]],
            [["klmnopqrst", {}]],
            [["uvwxyz", {}]]
        ],
        "cursor": null, "wrap": [], "top": 0
    }))
    .unwrap();
    for msg in [layout_one_pane(), screen] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    view.config.mouse_drag_copy = base::config::DragCopy::On;
    view.config.mouse_drag_threshold = 3;
    view
}

fn assert_selection_highlight(view: &SessionView, reversed: [std::ops::Range<usize>; 4]) {
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(canvas.size(), (80, 4));
    for (y, range) in reversed.into_iter().enumerate() {
        for x in 0..80 {
            assert_eq!(canvas.cell(x, y).unwrap().style.reverse, range.contains(&x), "칸 ({x}, {y})의 반전");
        }
    }
}

#[test]
fn selection_highlight_reverses_only_the_dragged_cells_on_one_row() {
    // 버튼을 누른 채 합성하면 시작과 끝을 포함한 네 글자에만 표시가 보인다.
    let mut view = selection_highlight_view(false);
    view.handle_mouse_down((2, 1), false);
    view.handle_mouse_drag(Some((5, 1)));
    assert!(view.selection.is_some(), "끌었는데 선택이 안 섰다");
    assert_selection_highlight(&view, [0..0, 2..6, 0..0, 0..0]);
}

#[test]
fn selection_highlight_follows_text_across_rows() {
    // 첫 줄은 시작 열부터, 가운데 줄은 전부, 마지막 줄은 끝 열까지 칠한다.
    let mut view = selection_highlight_view(false);
    view.handle_mouse_down((5, 1), false);
    view.handle_mouse_drag(Some((1, 3)));
    assert!(view.selection.is_some(), "끌었는데 선택이 안 섰다");
    assert_selection_highlight(&view, [0..0, 5..80, 0..80, 0..2]);
}

#[test]
fn selection_highlight_skips_a_press_and_a_collapsed_selection() {
    // 누르기만 했을 때와 끌다가 시작 칸으로 돌아왔을 때는 어느 칸도 칠하지 않는다.
    let mut view = selection_highlight_view(false);
    view.handle_mouse_down((2, 1), false);
    assert!(matches!(view.press, Some(CanvasPress { pane: 1, at: (2, 1), fold_band: None })),
        "누름이 기록되지 않았다");
    assert_selection_highlight(&view, [0..0, 0..0, 0..0, 0..0]);

    view.handle_mouse_drag(Some((5, 1)));
    view.handle_mouse_drag(Some((2, 1)));
    assert!(view.selection.as_ref().is_some_and(|sel| sel.is_collapsed()));
    assert_selection_highlight(&view, [0..0, 0..0, 0..0, 0..0]);
}

#[test]
fn selection_highlight_turns_off_an_already_reversed_cell() {
    // 서버가 이미 반전한 칸은 선택되면 반전이 풀리고, 이웃 글자들은 반전된다.
    let mut view = selection_highlight_view(true);
    assert_selection_highlight(&view, [0..0, 2..3, 0..0, 0..0]);
    view.handle_mouse_down((2, 1), false);
    view.handle_mouse_drag(Some((5, 1)));
    assert_selection_highlight(&view, [0..0, 3..6, 0..0, 0..0]);
}

// ── 선택 끌기 가장자리 자동 스크롤(pytmux-579 · 정본 `_edge_scroll_delta`·`_autoscroll_*`) ──

fn scrolls(out: &[Outgoing]) -> Vec<(Option<i64>, Option<i32>)> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Scroll(s) => Some((s.pane, s.delta)),
            _ => None,
        })
        .collect()
}

/// `k` 박자 뒤의 시각 — 타이머를 손으로 돌린다(실시간을 기다리지 않는다).
fn beat(k: u32) -> Instant {
    Instant::now() + base::edge_scroll::TICK * k
}

#[test]
fn holding_a_selection_drag_at_the_bottom_edge_keeps_scrolling_until_release() {
    // ★ 호출부 오라클(관문 ①②) — 가장자리에 **머무르면** (이동 이벤트가 더 안 와도)
    //   `scroll{delta}` 가 반복해 나가고, 떼면 멈춘다.
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(Some((7, 23))); // 패널(h=24)의 끝 행 = 경계 포함
    assert!(view.selection.is_some(), "끌었는데 선택이 안 섰다 — 단언이 공허해진다");
    view.pump_headless();
    assert!(scrolls(&sent.lock().unwrap()).is_empty(), "한 간격도 안 지났는데 굴렀다");
    for k in 1..=3 {
        assert!(view.tick_autoscroll(beat(k)), "{k}번째 박자에 안 굴렀다");
        view.pump_headless();
    }
    assert_eq!(
        scrolls(&sent.lock().unwrap()),
        vec![(Some(1), Some(-1)); 3],
        "끝 행에 머무는 동안 한 박자에 한 줄씩 아래로 굴러야 한다"
    );
    // 더 멀리 나가면 빨라진다(정본: 최대 3행/박자).
    view.handle_mouse_drag(Some((7, 40)));
    assert!(view.tick_autoscroll(beat(5)));
    view.pump_headless();
    assert_eq!(scrolls(&sent.lock().unwrap()).last(), Some(&(Some(1), Some(-3))));
    // 떼면 멈춘다 — 그 뒤 몇 박자가 지나도 안 나간다.
    view.handle_mouse_up(Some((7, 40)));
    // 뗌이 타이머를 직접 끈다(정본 `on_mouse_up` 첫 줄). 박자의 자가 정지(선택 없음)는
    // 그 뒤의 이중 안전이라 아래 큐 단언만으로는 이 줄이 빠져도 모른다.
    assert!(view.autoscroll.is_none(), "뗐는데 자동 스크롤 타이머가 남았다");
    let before = scrolls(&sent.lock().unwrap()).len();
    for k in 6..=8 {
        assert!(!view.tick_autoscroll(beat(k)), "뗐는데 굴렀다");
        view.pump_headless();
    }
    assert_eq!(scrolls(&sent.lock().unwrap()).len(), before, "뗀 뒤에도 scroll 이 나갔다");
}

#[test]
fn the_pump_itself_drives_the_autoscroll_timer() {
    // 배선 오라클 — 박자를 손으로 돌리는 위 시험들은 `pump` 가 타이머를 안 불러도 통과한다.
    // 실제 창에서 구르는 것은 33ms 펌프뿐이니 그 자리를 따로 잰다.
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(Some((7, 23)));
    view.autoscroll.as_mut().expect("가장자리인데 자동 스크롤이 안 섰다").next =
        Instant::now() - base::edge_scroll::TICK;
    view.pump_headless();
    assert_eq!(scrolls(&sent.lock().unwrap()), vec![(Some(1), Some(-1))], "펌프가 타이머를 안 돌렸다");
}

#[test]
fn coming_back_inside_the_pane_stops_the_autoscroll() {
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(Some((7, 0))); // 위 경계 행
    assert!(view.tick_autoscroll(beat(1)));
    view.pump_headless();
    assert_eq!(scrolls(&sent.lock().unwrap()), vec![(Some(1), Some(1))], "위 경계에서 위로 안 굴렀다");
    view.handle_mouse_drag(Some((7, 10))); // 안으로 돌아왔다
    for k in 2..=4 {
        assert!(!view.tick_autoscroll(beat(k)), "안으로 돌아왔는데 굴렀다");
    }
    view.pump_headless();
    assert_eq!(scrolls(&sent.lock().unwrap()).len(), 1);
    assert!(view.selection.is_some(), "멈춘 것은 스크롤이지 선택이 아니다");
}

#[test]
fn dragging_above_the_canvas_keeps_scrolling_up() {
    // 캔버스 위(탭바 쪽)는 자리표가 `None` 으로 준다 — 정본의 음수 y 와 같게 위로 구른다.
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(Some((7, 5)));
    assert!(view.selection.is_some());
    view.handle_mouse_drag(None);
    assert!(view.tick_autoscroll(beat(1)));
    view.pump_headless();
    assert_eq!(scrolls(&sent.lock().unwrap()), vec![(Some(1), Some(1))]);
    // 클릭(선택 없음)의 `None` 끌기는 아무것도 안 굴린다(대조군).
    let (mut view, sent) = mouse_app_view(3);
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(None);
    assert!(!view.tick_autoscroll(beat(1)));
    view.pump_headless();
    assert!(scrolls(&sent.lock().unwrap()).is_empty());
}

#[test]
fn the_selection_end_follows_the_rows_that_scroll_in() {
    // 관문 ③ — 구른 만큼 선택이 넓어진다. 서버가 새 `top` 을 보내면 같은 포인터 자리가
    // 더 과거의 절대 행이 된다(정본 `sync_selection`).
    let (mut view, tx, _sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "sh", "active": true}]
    }))
    .unwrap();
    let screen = |top: usize| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["0123456789abcdef", {}]]],
            "cursor": null, "wrap": [], "top": top
        }))
        .unwrap()
    };
    for msg in [layout, screen(100)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    view.config.mouse_drag_copy = base::config::DragCopy::On;
    view.config.mouse_drag_threshold = 3;
    view.handle_mouse_down((7, 10), false);
    view.handle_mouse_drag(Some((7, 0)));
    let row = |v: &SessionView| v.selection.as_ref().map(|s| s.focus.at.line);
    assert_eq!(row(&view), Some(100), "끝점이 위 경계 행이 아니다");
    // 서버가 한 줄 굴린 화면을 보냈다 → 다음 박자에 끝점이 그 행으로 따라간다.
    tx.send(LinkEvent::Message(Box::new(screen(99)))).unwrap();
    view.pump_headless();
    view.tick_autoscroll(beat(1));
    assert_eq!(row(&view), Some(99), "굴렀는데 선택 끝점이 안 따라왔다");
}

#[test]
fn threshold_one_starts_on_the_first_cell_as_before() {
    // `set mouse-drag-threshold 1` — 종전 손맛을 원하는 사람의 길(관문 ③).
    let (mut view, sent) = mouse_app_view(1);
    let (selecting, out) = press_drag_release(&mut view, &sent, (7, 3), (8, 3));
    assert!(selecting, "임계 1 인데 한 칸 끌기가 선택이 아니다");
    assert!(copied(&out));
}

// ── run-shell 버퍼 · if-shell else (파이썬 `_run_shell`/`_if_shell` 동형) ───────

#[test]
fn shell_output_reaches_the_server_buffer_and_else_runs_in_the_gui_too() {
    // GUI 는 이 표를 **자기 사본**으로 갖는다("두 뷰가 같은 표") — 한쪽만 고치는
    // 실수를 이 오라클이 잡는다.
    let (mut view, _tx, sent) = harness();
    view.state.apply(layout_one_pane());
    // ① run-shell 출력 → set_buffer 가 큐로.
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("run-shell".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend("echo pytmuxbuf".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    // 셸 결과(화면)와 서버 버퍼행(set_buffer) 둘 다를 기다린다 — 종전에는 앞의 것만
    // 기다리고 뒤의 것을 바로 단언했다.
    let buffered = |sent: &std::sync::Mutex<Vec<Outgoing>>| {
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::SetBuffer { text }) if text.contains("pytmuxbuf")
        ))
    };
    pump_until_shell(&mut view, |v| !v.state.shell_output().is_empty() && buffered(&sent));
    view.pump_headless();
    assert!(buffered(&sent), "출력이 서버 버퍼로 안 갔다");
    // ② if-shell 실패 갈래 — `exit 1 | clear-history | redraw` 는 redraw 를 돌린다.
    view.handle_key(Key::Escape, Mods::NONE); // 셸 결과 화면 닫기
    view.pump_headless();
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("if-shell".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend("exit 1 | clear-history | redraw".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    let redrew = pump_until_shell(&mut view, |_| {
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::RequestRedraw)
        ))
    });
    assert!(redrew, "실패 갈래의 redraw 가 안 나갔다");
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::ClearHistory))),
        "성공 갈래가 잘못 돌았다"
    );
}

// ── 이벤트 훅(G8u) — 사건이 나면 명령이 서버까지 간다 ─────────────────────────

/// 팔레트에서 `set-hook` 을 골라 한 줄을 걸고, 그 뒤 서버 메시지를 먹인다.
///
/// 액션을 직접 부르지 않는 이유는 늘 같다 — **그 이름이 팔레트에 실제로 걸려 있고,
/// 물음이 실제로 뜨고, 대답이 실제로 훅 표에 닿는지**까지 한 줄로 봐야 한다.
fn sent_after_hook(hook_line: &str, messages: Vec<ServerMessage>) -> Vec<Outgoing> {
    let (mut view, tx, sent) = harness();
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("set-hook".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend(hook_line.chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    out
}

fn status_with(count: usize, bell: bool) -> ServerMessage {
    let windows: Vec<serde_json::Value> = (0..count)
        .map(|i| {
            serde_json::json!({
                "index": i, "name": format!("탭{i}"), "active": i == 0, "bell": bell && i == 0
            })
        })
        .collect();
    serde_json::from_value(serde_json::json!({"t": "status", "windows": windows})).unwrap()
}

#[test]
fn a_new_tab_fires_the_hook_and_the_command_reaches_the_server() {
    // ★ 양성 오라클. "안 나갔다"만 재는 시험은 배선이 통째로 빠져도 통과한다(G8p).
    let out = sent_after_hook(
        "after-new-window next-tab",
        vec![layout_one_pane(), status_with(1, false), status_with(2, false)],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "탭이 늘었는데 훅이 안 돌았다: {out:?}"
    );
}

#[test]
fn the_first_tab_list_does_not_fire_the_hook() {
    // 붙자마자 탭 셋이 보이는 것은 "셋 생긴" 것이 아니다 — 여기서 발화하면 붙을 때마다
    // 훅이 돈다.
    let out = sent_after_hook(
        "after-new-window next-tab",
        vec![layout_one_pane(), status_with(3, false)],
    );
    assert!(
        !out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "첫 목록에서 발화했다: {out:?}"
    );
}

#[test]
fn a_hook_argument_skips_the_question_and_goes_straight_out() {
    // 훅이 도는 자리에는 물음에 답할 사람이 없다 — 인자가 있으면 그 대답이 이미 나온
    // 것처럼 처리한다.
    let out = sent_after_hook(
        "after-new-window rename-tab 빌드",
        vec![layout_one_pane(), status_with(1, false), status_with(2, false)],
    );
    assert!(
        out.iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::RenameWindow { name }) if name == "빌드"
        )),
        "인자 있는 훅이 안 돌았다: {out:?}"
    );
}

// ── 명령 줄 실행기를 지나는 세 입구(pytmux-572 · 573 · 574) — 큐 오라클 ─────────────────

#[test]
fn a_hook_with_send_keys_sends_the_keys_to_the_pane() {
    // 정본 `_fire_hook` → `_run_command("send-keys C-c")` → 패널에 0x03.
    let out = sent_after_hook(
        "after-new-window send-keys C-c",
        vec![layout_one_pane(), status_with(1, false), status_with(2, false)],
    );
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Input(b) if b == &vec![3u8])),
        "훅의 send-keys 가 패널에 안 갔다: {out:?}"
    );
}

#[test]
fn a_bound_key_with_arguments_runs_the_whole_command_line() {
    // pytmux-572 관문 ① — 종전에는 `Bind::action` 이 팔레트 이름만 찾아 **읽히되 무동작**이었다.
    let (mut view, _tx, sent) = harness();
    view.state.apply(layout_one_pane());
    view.config = base::Config::parse("alias cc send-keys C-c\nbind -n F9 send-keys C-c\nbind -n F8 cc");
    for key in [Key::Function(9), Key::Function(8)] {
        sent.lock().unwrap().clear();
        assert!(view.handle_key(key, Mods::NONE), "{key:?} 를 아무도 안 받았다");
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        assert!(
            out.iter().any(|o| matches!(o, Outgoing::Input(b) if b == &vec![3u8])),
            "{key:?} 에 건 명령 줄이 안 돌았다(별칭 포함): {out:?}"
        );
    }
}

/// 이 뷰가 지금까지 패널로 보낸 바이트(키 입력 길 — `Outgoing::Input`).
fn pane_bytes(sent: &Sent) -> Vec<u8> {
    sent.lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b.clone()),
            _ => None,
        })
        .flatten()
        .collect()
}

fn two_tabs_status() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "a", "active": true},
                    {"index": 1, "name": "b", "active": false}],
        "active_pane": 1,
    }))
    .unwrap()
}

#[test]
fn normal_mode_chrome_keys_open_their_surface_and_send_nothing_to_the_pane() {
    // pytmux-606 관문 ② — 다섯 키 각각 「패널 바이트 0 + 해당 액션·모드」(뷰 배선까지).
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), two_tabs_status()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    // 백틱 → esc 모드.
    view.handle_key(Key::Char('`'), Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Command, "백틱이 esc 모드를 안 열었다");
    view.mode.reset();
    // F10 → 메뉴, 다시 F10 → 닫힘(정본 메뉴바 토글).
    view.handle_key(Key::Function(10), Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Menu), "F10 이 메뉴를 안 열었다");
    assert!(!view.screens.menu_list_open());
    view.handle_key(Key::Function(10), Mods::NONE);
    assert_eq!(view.screens.top(), None, "메뉴 위 F10 이 안 닫았다");
    // F12 → 명령 줄(팔레트).
    view.handle_key(Key::Function(12), Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Commands), "F12 가 명령 줄을 안 열었다");
    view.handle_key(Key::Escape, Mods::NONE);
    // Alt+2 → 그 번호 탭.
    view.handle_key(Key::Char('2'), Mods::ALT);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { index: 1, .. }))),
        "Alt+2 가 둘째 탭으로 안 갔다: {out:?}"
    );
    assert!(pane_bytes(&sent).is_empty(), "크롬 키가 패널로 샜다: {:?}", pane_bytes(&sent));
}

#[test]
fn prefix_f12_turns_the_outer_prefix_off_and_says_so() {
    // pytmux-606 관문 ③ — 모드만이 아니라 액션(토글·알림)까지.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.handle_key(Key::Function(12), Mods::NONE);
    assert!(!view.mode.prefix_on(), "prefix F12 가 바깥 prefix 를 안 껐다");
    let said: Vec<String> = view.state_for_test().notices().map(|n| n.text.clone()).collect();
    assert!(said.iter().any(|s| s == "outer prefix OFF (중첩)"), "알림이 없다: {said:?}");
    sent.lock().unwrap().clear();
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.pump_headless();
    assert_eq!(pane_bytes(&sent), vec![0x02], "끈 뒤의 prefix 키가 안쪽으로 안 갔다");
    assert_eq!(view.mode.mode(), InputMode::Normal);
}

#[test]
fn escape_closes_an_overlay_first_instead_of_entering_esc_mode() {
    // pytmux-606 ④ — 정본 `on_key` 의 `_close_active_overlay()`.
    for key in [Key::Escape, Key::Char('`'), Key::ShiftEscape] {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.state.set_overlay("clock", true).expect("오버레이를 못 켰다");
        sent.lock().unwrap().clear();
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
        assert_eq!(view.mode.mode(), InputMode::Normal, "{key:?}: 닫는 대신 모드에 들어갔다");
        assert!(view.state.overlay_on_pane(1).is_none(), "{key:?}: 오버레이가 안 닫혔다");
        let out = sent.lock().unwrap().clone();
        assert!(
            out.iter().any(|o| matches!(o, Outgoing::Command(Command::PluginOverlay { on: false, .. }))),
            "{key:?}: 서버에 끔을 안 올렸다: {out:?}"
        );
        assert!(pane_bytes(&sent).is_empty(), "{key:?}: 패널로 ESC 가 샜다");
    }
}

#[test]
fn a_root_binding_does_not_fire_over_a_board_or_inside_esc_mode() {
    // pytmux-607 관문 ① — 판이 떠 있으면 판의 것, esc 모드면 그 모드의 것.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.config = base::Config::parse("bind -n q send-keys BOUND\nbind -n Escape send-keys BOUND\n");
    // 팔레트 위의 `q` 는 필터로 간다.
    view.handle_key(Key::Function(12), Mods::NONE);
    view.handle_key(Key::Char('q'), Mods::NONE);
    assert_eq!(view.screens.typed_filter(), "q", "판 위에서 바인딩이 글자를 가져갔다");
    view.handle_key(Key::Escape, Mods::NONE);
    // `bind -n Escape` 는 내장(esc 진입)을 못 덮는다.
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Command, "bind -n Escape 가 내장을 덮었다");
    // esc 모드 안의 `q` 는 그 모드의 것(모르는 키 = 모드 해제)이다.
    view.handle_key(Key::Char('q'), Mods::NONE);
    view.pump_headless();
    assert!(
        !pane_bytes(&sent).windows(5).any(|w| w == b"BOUND"),
        "판·esc 안에서 바인딩이 발화했다"
    );
    // 평소 모드의 `q` 는 바인딩이 가져간다(그것이 `bind -n` 의 자리다).
    assert_eq!(view.mode.mode(), InputMode::Normal);
    view.handle_key(Key::Char('q'), Mods::NONE);
    view.pump_headless();
    assert!(pane_bytes(&sent).windows(5).any(|w| w == b"BOUND"), "평소 모드에서 안 걸렸다");
}

#[test]
fn a_runtime_bind_lives_in_the_session_not_in_the_config_file() {
    // pytmux-607 ④ 결정(정본을 따른다) — 런타임 `bind-key` 는 세션 표만, 파일은 그대로.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let before = base::Config::path().and_then(|p| std::fs::read_to_string(p).ok());
    assert!(view.run_command_line("bind-key -n F7 send-keys HIT"));
    assert_eq!(
        base::Config::path().and_then(|p| std::fs::read_to_string(p).ok()),
        before,
        "런타임 bind 가 설정 파일을 고쳤다"
    );
    view.handle_key(Key::Function(7), Mods::NONE);
    view.pump_headless();
    assert_eq!(pane_bytes(&sent), b"HIT".to_vec(), "건 키가 이번 세션에 안 먹는다");
    assert!(view.run_command_line("unbind-key -a"));
    assert!(view.config.binds.is_empty(), "unbind -a 가 안 비웠다");
}

#[test]
fn if_shell_then_runs_a_command_line_with_arguments() {
    // pytmux-572 관문 ② — then 이 인자 있는 명령이다(종전에는 「모르는 명령이다」).
    let (mut view, _tx, sent) = harness();
    view.state.apply(layout_one_pane());
    // 조건은 `exit 0` — `cmd /c` 와 `/bin/sh -c` 양쪽의 내장이다. ⛔ `true` 는 Windows 에서
    // `cmd` 의 명령이 아니라 PATH 의 Git `usr/bin/true.exe` 에 기대므로, Git Bash 밖(PowerShell ·
    // 에이전트 워크트리)에서 돌리면 조건이 실패해 then 이 영영 안 돌았다(pytmux-879).
    view.config = base::Config::parse("bind -n F9 if-shell 'exit 0' 'send-keys foo'");
    view.handle_key(Key::Function(9), Mods::NONE);
    // 조건은 스레드에서 돈다 — 안 기다리면 아무 일도 안 일어난 채로 통과한다.
    let hit = pump_until_shell(&mut view, |_| {
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Input(b) if b == b"foo"))
    });
    assert!(hit, "if-shell 의 then 이 안 돌았다: {:?}", sent.lock().unwrap());
}

#[test]
fn source_file_with_a_path_reads_that_file_and_pushes_the_globals() {
    // pytmux-574 — 경로를 받고, 다시 읽은 뒤 **기동과 같은 적용 함수**를 지난다.
    // ⛔ pytmux-578 — 그 함수는 모호폭을 **안 바꾼다**(정본 `reload_config` 는 그 칸을 안 건드린다).
    let dir = std::env::temp_dir().join(format!("pytmux-gui-source-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("x.conf");
    std::fs::write(&path, "set mouse off\nset ambiguous-width wide\nalias sp split-window -h\n").unwrap();
    let (mut view, _tx, sent) = harness();
    let before = view.ambig_wide;
    // 경로는 **작은따옴표로** 감싼다 — Windows 경로의 `\` 를 명령줄 파서가 이스케이프로 먹어
    // 「그 파일을 안 읽었다」로 떨어졌다(pytmux-773 · CI windows).
    assert!(view.run_command_line(&format!("source-file '{}'", path.display())));
    view.pump_headless();
    assert!(!view.config.mouse, "그 파일을 안 읽었다");
    assert_eq!(view.config.aliases.get("sp"), Some("split-window -h"), "별칭을 다시 안 읽었다");
    // 전역이 아니라 **이 뷰가 정한 값**을 본다 — 전역은 나란히 도는 시험이 뷰를 세울 때마다 덮는다.
    assert_eq!(view.ambig_wide, before, "다시 읽기가 모호폭 판정을 바꿨다(정본은 안 바꾼다)");
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::SetAmbig { .. })),
        "다시 읽기가 set_ambig 를 보냈다: {:?}",
        sent.lock().unwrap()
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn set_ambiguous_width_tells_the_server_even_when_the_value_is_unchanged() {
    // pytmux-578 · 정본 `_apply_ambiguous_wide`(pytmux-507): 클라 값이 이미 같아도 서버에는 언제나
    // `set_ambig` 를 보낸다 — 두 전역이 어긋난 상태를 같은 값으로 다시 세우는 것이 유일한 화해 길이다.
    let (mut view, _tx, sent) = harness();
    view.apply_ambiguous("wide");
    view.apply_ambiguous("wide");
    view.apply_ambiguous("narrow");
    view.pump_headless();
    let got: Vec<bool> = sent
        .lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::SetAmbig { wide } => Some(*wide),
            _ => None,
        })
        .collect();
    assert_eq!(got, vec![true, true, false]);
    assert!(!view.ambig_wide);
    proto::compose::set_ambiguous_wide(false);
}

#[test]
fn set_ambiguous_width_auto_uses_the_value_measured_at_startup() {
    // 정본 `apply_option`: `auto` 는 기동 때 잰 값(`_ambig_auto_wide`) — 다시 재지 않는다.
    let (mut view, _tx, _sent) = harness();
    view.ambig_auto_wide = true;
    view.apply_ambiguous("auto");
    assert!(view.ambig_wide, "auto 가 기동 때 잰 wide 를 안 따랐다");
    view.ambig_auto_wide = false;
    view.apply_ambiguous("auto");
    assert!(!view.ambig_wide);
    // 정본과 같은 알림 글(카탈로그 밖 원문).
    view.apply_ambiguous("double");
    assert!(view.ambig_wide, "정본 별칭 double 이 wide 가 아니다");
    proto::compose::set_ambiguous_wide(false);
}

#[test]
fn first_hello_carries_the_measured_grid_not_80x24() {
    // pytmux-639 G6 — 정본은 처음부터 실제 격자로 hello 한다. 미룬 동안 쌓인 것은 hello 뒤로 간다
    // (서버는 첫 프레임이 hello 가 아니면 연결을 닫는다).
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.ambig_wide = true;
    view.pending.push(Outgoing::Focus { on: true });
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty(), "hello 전에 나간 것이 있다: {:?}", sent.lock().unwrap());
    view.report_grid(132, 41);
    view.pump_headless();
    let sent = sent.lock().unwrap();
    let Some(Outgoing::Hello(hello)) = sent.first() else {
        panic!("첫 프레임이 hello 가 아니다: {sent:?}")
    };
    assert_eq!((hello.cols, hello.rows, hello.ambig), (132, 41, Some("wide")));
    // 80×24 는 어디에도 없다 — 그리고 hello 뒤에 **같은 크기의 resize 하나**가 간다(pytmux-658 ·
    // 정본 `on_resize` — 서버는 resize 를 조작으로 세어 `window-size latest` 의 주인이 이 클라가 된다).
    let resizes: Vec<(u16, u16)> = sent
        .iter()
        .filter_map(|o| match o {
            Outgoing::Resize(r) => Some((r.cols, r.rows)),
            _ => None,
        })
        .collect();
    assert_eq!(resizes, vec![(132, 41)], "hello 뒤 resize 가 정본과 다르다: {sent:?}");
    assert!(sent.iter().any(|o| matches!(o, Outgoing::Focus { on: true })), "붙든 것을 hello 뒤에 안 보냈다");
    proto::compose::set_ambiguous_wide(false);
}

#[test]
fn the_device_cell_size_rides_the_hello_the_resize_and_comes_back_after_a_reconnect() {
    // pytmux-793 S2 — 서버의 kitty 배치 산수 · TIOCSWINSZ 픽셀 · CSI 14t/16t 가 이 값을 쓴다.
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    // 논리 9×18.4 × 배율 1.5 → 장치 14×28(반올림).
    view.note_device_cell(9., 18.4, 1.5);
    view.report_grid(80, 24);
    view.pump_headless();
    let cells = |sent: &[Outgoing]| -> Vec<(&'static str, Option<u16>, Option<u16>)> {
        sent.iter()
            .filter_map(|o| match o {
                Outgoing::Hello(h) => Some(("hello", h.cw, h.ch)),
                Outgoing::Resize(r) => Some(("resize", r.cw, r.ch)),
                _ => None,
            })
            .collect()
    };
    assert_eq!(
        cells(&sent.lock().unwrap()),
        vec![("hello", Some(14), Some(28)), ("resize", Some(14), Some(28))],
        "hello·resize 에 칸 크기가 안 실렸다"
    );
    sent.lock().unwrap().clear();
    // 격자는 그대로 · 칸만 바뀐다(글꼴 크기 변경) → resize 가 나간다.
    view.note_device_cell(10., 20., 1.5);
    view.report_grid(80, 24);
    view.pump_headless();
    assert_eq!(cells(&sent.lock().unwrap()), vec![("resize", Some(15), Some(30))], "칸만 바뀐 것을 안 알렸다");
    sent.lock().unwrap().clear();
    // 같은 값 → 아무것도 안 나간다(대조군) · 재접속 뒤 같은 값 → 다시 나간다(재접속 hello 엔 칸이 없다).
    view.report_grid(80, 24);
    view.pump_headless();
    assert!(cells(&sent.lock().unwrap()).is_empty(), "바뀐 것이 없는데 resize 가 나갔다");
    view.apply_lifecycle(Happening::Reconnected);
    view.report_grid(80, 24);
    view.pump_headless();
    assert!(
        cells(&sent.lock().unwrap()).contains(&("resize", Some(15), Some(30))),
        "재접속 뒤 칸 크기를 다시 안 알렸다: {:?}",
        sent.lock().unwrap()
    );
    // 말이 안 되는 값은 안 받는다(전 값을 지킨다).
    view.note_device_cell(0., 20., 1.);
    view.note_device_cell(f32::NAN, 20., 1.);
    view.note_device_cell(400., 20., 2.);
    assert_eq!(view.device_cell.get(), Some((15, 30)));
}

#[test]
fn a_hello_that_never_got_a_layout_still_goes_out_before_the_server_gives_up() {
    // 서버는 hello 를 10초만 기다린다 — 첫 레이아웃이 안 오면 백스톱이 아는 크기로 보낸다.
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.hello_since = std::time::Instant::now() - super::HELLO_DEFER_MAX;
    view.pump_headless();
    let sent = sent.lock().unwrap();
    assert!(matches!(sent.first(), Some(Outgoing::Hello(_))), "백스톱이 hello 를 안 보냈다: {sent:?}");
    assert!(super::HELLO_DEFER_MAX < std::time::Duration::from_secs(10), "서버 상한(10초)보다 길다");
}

#[test]
fn a_typed_set_changes_this_session_only_and_never_the_config_file() {
    // pytmux-649 · 정본 `apply_option`: 명령으로 **친** `set` 은 이번 판의 값만 바꾼다(파일을 안 쓴다 —
    // 파일에 남기는 입구는 설정 판 하나). 사물함 파일을 다른 시험도 쓰므로 **이 시험만 쓰는 값**으로 잰다.
    let (mut view, _tx, _sent) = harness();
    let sink = std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id()));
    assert!(view.run_command_line("set claude-command PYTMUX-649-ORACLE"));
    assert!(view.run_command_line("set mouse off"));
    assert_eq!(view.config.claude_command, "PYTMUX-649-ORACLE", "이번 판의 값이 안 바뀌었다");
    assert!(!view.config.mouse, "이번 판의 값이 안 바뀌었다");
    let written = std::fs::read_to_string(&sink).unwrap_or_default();
    assert!(!written.contains("PYTMUX-649-ORACLE"), "친 set 이 설정 파일에 남았다:\n{written}");
}

#[test]
fn a_bell_fires_its_own_hook() {
    let out = sent_after_hook(
        "alert-bell next-tab",
        vec![layout_one_pane(), status_with(1, false), status_with(1, true)],
    );
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "벨이 울렸는데 훅이 안 돌았다: {out:?}"
    );
}

#[test]
fn attaching_fires_its_own_hook() {
    // `client-attached` 는 **첫 배치**가 발화점이다(정본과 같다).
    let out = sent_after_hook("client-attached next-tab", vec![layout_one_pane()]);
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "붙었는데 훅이 안 돌았다: {out:?}"
    );
}

#[test]
fn unsetting_a_hook_stops_it() {
    let (mut view, tx, sent) = harness();
    let mut keys: Vec<(Key, Mods)> = Vec::new();
    for line in ["after-new-window next-tab", "-u after-new-window"] {
        keys.push((Key::Escape, Mods::NONE));
        keys.push((Key::Char(':'), Mods::NONE));
        keys.extend("set-hook".chars().map(|c| (Key::Char(c), Mods::NONE)));
        keys.push((Key::Enter, Mods::NONE));
        keys.extend(line.chars().map(|c| (Key::Char(c), Mods::NONE)));
        keys.push((Key::Enter, Mods::NONE));
    }
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    for msg in [layout_one_pane(), status_with(1, false), status_with(2, false)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        !out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "푼 훅이 계속 돈다: {out:?}"
    );
}

/// 서버가 **실제로 보내는 모양**의 Claude 상태(pytmux-588 — `claude` 는 문자열 상태다).
fn claude_state_status(state: Option<&str>, account: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "claude", "active": true}],
        "active_pane": 1,
        "panes_claude": [{"id": 1, "claude": state, "prompt": null,
                          "perm_mode": null, "bypass_ok": false}],
        "claude_account": account,
    }))
    .unwrap()
}

#[test]
fn claude_limit_fires_its_hook_once_per_rising_edge() {
    // pytmux-588 — 종전에는 이름만 들고 발화하지 않았다. 상승 에지마다 **한 번**:
    // limit·limit(유지)·idle·limit → 두 번.
    let out = sent_after_hook(
        "claude-limit next-tab",
        vec![
            layout_one_pane(),
            claude_state_status(Some("limit"), "work"),
            claude_state_status(Some("limit"), "work"),
            claude_state_status(Some("idle"), "work"),
            claude_state_status(Some("limit"), "work"),
        ],
    );
    let fired = out
        .iter()
        .filter(|o| matches!(o, Outgoing::Command(Command::NextWindow)))
        .count();
    assert_eq!(fired, 2, "한도 상승 에지 둘에 훅이 {fired}번 돌았다: {out:?}");
}

#[test]
fn a_limit_on_another_pane_does_not_fire_claude_limit() {
    // 정본은 **활성 패널**의 상태만 본다.
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "claude", "active": true}],
        "active_pane": 1,
        "panes_claude": [{"id": 1, "claude": "idle"}, {"id": 2, "claude": "limit"}],
    }))
    .unwrap();
    let out = sent_after_hook("claude-limit next-tab", vec![layout_one_pane(), msg]);
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Command(Command::NextWindow))),
        "비활성 패널의 한도로 발화했다: {out:?}"
    );
}

#[test]
fn the_claude_limit_hook_shell_sees_the_pytmux_env() {
    // 훅 줄이 띄우는 셸이 `PYTMUX_HOOK_EVENT`·`PYTMUX_ACCOUNT` 를 본다(정본 `_fire_hook` env →
    // `_run_shell` 이 부를 때 떠 가는 환경). 출력은 서버 버퍼로 간다(run-shell 의 정본 길).
    let line = if cfg!(windows) {
        "claude-limit run-shell \"echo %PYTMUX_HOOK_EVENT%/%PYTMUX_ACCOUNT%\""
    } else {
        // 셸 명령은 **한 인자**다(tmux·정본 문법 — 따옴표 없이 쓰면 첫 낱말만 간다).
        "claude-limit run-shell \"echo $PYTMUX_HOOK_EVENT/$PYTMUX_ACCOUNT\""
    };
    let (mut view, tx, sent) = harness();
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("set-hook".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend(line.chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    for msg in [layout_one_pane(), claude_state_status(Some("limit"), "work")] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert_eq!(view.shell_spawns, 1, "한도 상승 한 번에 셸이 한 번 떠야 한다");
    let got = pump_until_shell(&mut view, |_| {
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::SetBuffer { text }) if text.contains("claude-limit/work")
        ))
    });
    assert!(
        got,
        "훅 셸이 PYTMUX_* 를 못 봤다: 셸 출력 {:?} · 알림 {:?}",
        view.state.shell_output(),
        view.state.notices().map(|n| format!("{n:?}")).collect::<Vec<_>>()
    );
    // 훅이 끝나면 환경은 걷힌다 — 사람이 친 run-shell 에는 안 실린다.
    assert!(view.hook_env.is_empty(), "훅 환경이 훅 밖까지 남았다");
}

#[test]
fn a_real_claude_state_string_marks_the_pane_as_claude() {
    // 덤 결함(pytmux-588): 서버는 `"claude": "idle"` 을 보낸다. 종전에는 bool `true` 만 셌다.
    let (mut view, _tx, _sent) = harness();
    view.state.apply(layout_one_pane());
    view.state.apply(claude_state_status(Some("idle"), ""));
    assert!(view.state.is_claude_pane(1), "문자열 상태를 Claude 로 안 셌다");
    view.state.apply(claude_state_status(None, ""));
    assert!(!view.state.is_claude_pane(1), "null 을 Claude 로 셌다");
}

// ── 인자 폼(G8v) — TUI 와 **같은 것**을 GUI 에서도 본다 ──────────────────────

/// 팔레트에서 이름을 골라 폼을 연 뒤 그 안에서 키를 더 먹인다.
/// 인자 폼(`Screen::Options`)을 **액션으로** 연다(메뉴·키맵의 `ShowCommandOptions` 길).
///
/// ⚠ 종전에는 팔레트에 이름을 치고 `Enter` 로 열었다. pytmux-634 부터 그 길은 정본과 같은
/// **선택지 모드**다(이름만 친 줄에서 `Enter` = 바로 실행) — 폼을 재려면 폼을 여는 다른 길을 쓴다.
fn sent_from_option_form(name: &'static str, inside: &[(Key, Mods)]) -> Vec<Outgoing> {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(Action::ShowCommandOptions(name));
    assert_eq!(view.screens.top(), Some(Screen::Options), "{name}: 인자 폼이 안 열렸다");
    for (key, mods) in inside {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    let out = sent.lock().unwrap().clone();
    out
}

/// pytmux-634 — 팔레트에 선택지 명령 이름만 치고 `→` `Enter` 면 정본 `_run_choice` 처럼 **고른 값으로
/// 바로** 나간다(폼을 거치지 않는다) — 그리고 그 길은 폼과 같은 명령을 낸다.
#[test]
fn the_palette_choice_mode_runs_the_picked_value_like_the_form() {
    let keys = |extra: &[(Key, Mods)]| {
        let mut k: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
        k.extend("split-window".chars().map(|c| (Key::Char(c), Mods::NONE)));
        k.extend(extra.iter().copied());
        k
    };
    let first = sent_after(vec![layout_one_pane()], &keys(&[(Key::Enter, Mods::NONE)]));
    assert!(
        first.iter().any(|o| matches!(o, Outgoing::Command(Command::Split { horizontal: true, .. }))),
        "첫 선택지(-h)로 안 나갔다: {first:?}"
    );
    let next = sent_after(
        vec![layout_one_pane()],
        &keys(&[(Key::Right, Mods::NONE), (Key::Tab, Mods::NONE), (Key::Enter, Mods::NONE)]),
    );
    assert!(
        next.iter().any(|o| matches!(o, Outgoing::Command(Command::Split { horizontal: false, .. }))),
        "→ 로 고른 선택지(-v)로 안 나갔다: {next:?}"
    );
}

#[test]
fn the_form_reaches_the_server_from_this_view_too() {
    // ★ 이 오라클이 먼저다 — 폼이 GUI 에서 안 열리면 아래가 공허하게 통과한다.
    let out = sent_from_option_form("split-window", &[(Key::Enter, Mods::NONE)]);
    assert!(
        out.iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::Split {
                horizontal: true,
                ..
            })
        )),
        "폼에서 고른 것이 서버까지 안 갔다: {out:?}"
    );
}

#[test]
fn the_arrow_changes_the_value_in_the_gui_form() {
    let out = sent_from_option_form(
        "split-window",
        &[(Key::Right, Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    assert!(
        out.iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::Split {
                horizontal: false,
                ..
            })
        )),
        "→ 가 값을 안 바꿨다: {out:?}"
    );
}

#[test]
fn on_carries_a_value_out_of_the_gui_form() {
    let frames: Vec<serde_json::Value> = sent_from_option_form(
        "synchronize-panes",
        &[(Key::Right, Mods::NONE), (Key::Enter, Mods::NONE)],
    )
    .iter()
    .filter_map(|o| match o {
        Outgoing::Command(cmd) => Some(cmd.to_frame()),
        _ => None,
    })
    .collect();
    let frame = frames
        .iter()
        .find(|f| f["action"] == "set_sync")
        .expect("set_sync 가 안 나갔다");
    assert_eq!(frame["value"], true, "{frame}");
}

#[test]
fn escape_leaves_the_gui_form_without_doing_anything() {
    let out = sent_from_option_form(
        "synchronize-panes",
        &[(Key::Right, Mods::NONE), (Key::Escape, Mods::NONE)],
    );
    assert!(
        !out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::ToggleSync { .. }))),
        "취소했는데 나갔다: {out:?}"
    );
}

// ── 프롬프트 점프(패리티 `e_jump`) — TUI 와 **같은 것**을 GUI 에서도 본다 ─────

#[test]
fn esc_ctrl_arrows_jump_and_keep_jumping_from_this_view() {
    // 배선은 뷰마다 있다. TUI 오라클이 초록이어도 GUI 가 같은 키를 안 나르면 그 사실은
    // **라이브 스크린샷 전까지 아무도 모른다**(G8p 가 정확히 그랬다).
    let out = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Up, Mods::CTRL),
            (Key::Down, Mods::CTRL),
        ],
    );
    let jumps: Vec<&str> = out
        .iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::JumpPrompt { direction }) => Some(*direction),
            _ => None,
        })
        .collect();
    assert_eq!(jumps, vec!["up", "down"], "실제: {out:?}");
    // 그 키가 패널로도 새면 자식이 커서를 같이 움직인다.
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Input(_))),
        "점프 키가 패널로 샜다: {out:?}"
    );
}

#[test]
fn a_plain_ctrl_up_still_reaches_the_pane_from_this_view() {
    // 수식은 xterm 식으로 실린다(pytmux-608 · 정본도 이제 `CSI 1;5A` — 종전에는 수식 없는 ↑).
    let out = sent_after(vec![layout_one_pane()], &[(Key::Up, Mods::CTRL)]);
    assert_eq!(out, vec![Outgoing::Input(b"\x1b[1;5A".to_vec())], "{out:?}");
}

// ── 여러 줄 작성창(패리티 `e_ins`) — TUI 와 **같은 것**을 GUI 에서도 본다 ─────

fn pasted(out: &[Outgoing]) -> Vec<String> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::Paste { text }) => Some(text.clone()),
            _ => None,
        })
        .collect()
}

#[test]
fn esc_insert_composes_and_enter_sends_one_paste_from_this_view() {
    // GUI 배선은 뷰마다 따로다 — TUI 오라클이 초록이어도 여기가 빠지면 **라이브
    // 스크린샷 전까지 아무도 모른다**(G8p 가 그랬다).
    let out = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('a'), Mods::NONE),
            (Key::ShiftEnter, Mods::NONE),
            (Key::Char('b'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    assert_eq!(pasted(&out), vec!["a\nb".to_owned()], "실제: {out:?}");
    // 작성 중 글자가 패널로 새면 셸에 그대로 찍힌다.
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Input(_))),
        "작성 중 키가 패널로 샜다: {out:?}"
    );
}

#[test]
fn esc_esc_cancels_the_compose_box_without_sending() {
    let out = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('z'), Mods::NONE),
            (Key::Escape, Mods::NONE),
            (Key::Escape, Mods::NONE),
        ],
    );
    assert!(pasted(&out).is_empty(), "취소했는데 나갔다: {out:?}");
}

#[test]
fn the_draft_survives_a_cancel_in_this_view_too() {
    // `Esc` 는 "안 넣겠다"이지 "버리겠다"가 아니다.
    let out = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('z'), Mods::NONE),
            (Key::Escape, Mods::NONE),
            (Key::Escape, Mods::NONE),
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    assert_eq!(pasted(&out), vec!["z".to_owned()], "초안이 사라졌다: {out:?}");
}

#[test]
fn ctrl_a_inside_the_compose_box_selects_instead_of_closing_it() {
    // ★ 순서 함정: "수정키 조합은 화면이 알 바 아니다"를 먼저 보면 편집 중 `Ctrl+A` 가
    // **화면을 닫는다**. 고른 뒤 한 글자를 치면 통째로 바뀌는 것으로 확인한다.
    let out = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('o'), Mods::NONE),
            (Key::Char('l'), Mods::NONE),
            (Key::Char('d'), Mods::NONE),
            (Key::Char('a'), Mods::CTRL),
            (Key::Char('N'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    assert_eq!(pasted(&out), vec!["N".to_owned()], "실제: {out:?}");
}

// ── 정보 팝업(패리티 `InfoTabsScreen`) — GUI 배선 ─────────────────────────────

#[test]
fn the_server_badge_opens_the_info_tabs_and_asks_for_the_version_from_this_view() {
    // 배지 동선은 뷰마다 배선이 따로다. 버전 탭은 서버가 채우므로 **열면서 함께 청해야**
    // 한다 — 안 청하면 그 줄이 영영 "묻는 중"이다.
    //
    // ⚠ 입구가 **상태줄 오른쪽의 `#h` 구간**으로 옮겼다(§10-21ⓑ·ⓑ2) — 왼쪽 `서버`
    //   배지는 없앴다. 뜻(`Badge::Host`)은 그대로이므로 그 클릭 대상으로 잰다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Host));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert_eq!(view.screens.top(), Some(base::screens::Screen::InfoTabs));
    assert!(
        out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::RequestVersion))),
        "버전을 안 청했다: {out:?}"
    );
}

#[test]
fn the_info_tab_content_is_the_same_in_both_views() {
    // ★ 줄을 만드는 것은 `proto` 한 곳이다. 뷰가 각자 지으면 **같은 팝업이 GUI 와 TUI
    // 에서 다른 말을 한다** — 이 저장소가 이미 두 번 만든 갈라짐이다. 여기서는 그 함수가
    // 두 뷰에 같은 것을 준다는 사실을 못박는다(그리는 모양은 각자다).
    let state = proto::SessionState::new();
    let tabs = proto::info::tabs(&state, "/tmp/test.sock", 0.0);
    let titles: Vec<&str> = tabs.iter().map(|(t, _)| *t).collect();
    assert_eq!(titles, vec!["서버", "세션"]);
}

// ── 프롬프트 인계·비우기(패리티 G9c) — GUI 배선 ──────────────────────────────

fn claude_pane_messages() -> Vec<ServerMessage> {
    vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [{"index": 0, "name": "claude", "active": true}],
            // 활성 패널 id 는 status 가 든다 — 없으면 긁을 대상을 못 찾는다.
            "active_pane": 1,
            // 서버가 실제로 싣는 모양 — 문자열 상태(pytmux-588 · 종전 가짜 `true`).
            "panes_claude": [{"id": 1, "claude": "idle"}],
        }))
        .unwrap(),
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["────────", {}]], [["❯ 한글넷", {}]], [["────────", {}]]],
            "cursor": [0, 1], "wrap": [], "top": 0
        }))
        .unwrap(),
    ]
}

/// 단계 비우기(pytmux-861 결함 A)를 끝까지 민다 — 화면이 멎은 시험이라 `STAGE_SETTLE` 마다 다음 단계가
/// 간다(정본 `_prompt_stage_step` 의 «반응 없음» 갈래).
fn drain_prompt_stages(view: &mut SessionView) {
    let mut at = Instant::now();
    for _ in 0..64 {
        if view.prompt_stage.is_none() {
            break;
        }
        at += proto::prompt_replace::STAGE_SETTLE;
        view.tick_prompt_verify(at);
    }
    assert!(view.prompt_stage.is_none(), "단계 비우기가 안 끝났다");
    view.pump_headless();
}

/// 잇닿은 `Input` 을 하나로 — 단계로 나간 비우기를 종전 바이트와 대조한다.
fn merge_inputs(out: Vec<Outgoing>) -> Vec<Outgoing> {
    let mut merged: Vec<Outgoing> = Vec::new();
    for o in out {
        match (merged.last_mut(), o) {
            (Some(Outgoing::Input(prev)), Outgoing::Input(next)) => prev.extend(next),
            (_, o) => merged.push(o),
        }
    }
    merged
}

/// `sent_after` + 단계 비우기를 끝까지 민 뒤 잇닿은 입력을 합친다(작성창 적용 시험용).
fn sent_after_staged(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<Outgoing> {
    let (mut view, tx, sent) = harness();
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for (key, mods) in keys {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    drain_prompt_stages(&mut view);
    let out = sent.lock().unwrap().clone();
    merge_inputs(out)
}

#[test]
fn the_gui_clears_the_prompt_before_pasting_and_counts_characters() {
    // 배선은 뷰마다 따로다. TUI 오라클이 초록이어도 여기가 빠지면 GUI 에서만 글이 **두
    // 번** 들어간다 — 그 사실은 라이브 전까지 아무도 모른다(G8p 가 그랬다).
    let out = sent_after_staged(
        claude_pane_messages(),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('x'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    // 인계된 글은 "한글넷"(3자 · 한 줄) → 통째 대체(pytmux-854)가 **먼저**, 그다음 paste:
    // `End`(`CSI F`)×3(1줄+2) · `Ctrl+U`×3(2·1줄+1) · 백스페이스 3개(글자 수 — 바이트 아님).
    let mut want = b"\x1b[F".repeat(3);
    want.extend([0x15, 0x15, 0x15, 0x7f, 0x7f, 0x7f]);
    assert_eq!(
        out,
        vec![
            Outgoing::Input(want),
            Outgoing::Command(Command::Paste { text: "한글넷x".to_owned() }),
        ],
        "실제: {out:?}"
    );
}

/// 같은 Claude 화면인데 입력칸 글과 **커서 자리**를 고른다(통째 대체 시험용 · pytmux-854).
fn claude_screen(lines: &[&str], cursor_x: u16) -> ServerMessage {
    let mut rows = vec![serde_json::json!([["────────", {}]])];
    for (i, line) in lines.iter().enumerate() {
        let mark = if i == 0 { "❯ " } else { "  " };
        rows.push(serde_json::json!([[format!("{mark}{line}"), {}]]));
    }
    let cursor_y = lines.len();
    rows.push(serde_json::json!([["────────", {}]]));
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": rows,
        "cursor": [cursor_x, cursor_y], "wrap": [], "top": 0
    }))
    .unwrap()
}

fn claude_pane_with(lines: &[&str], cursor_x: u16) -> Vec<ServerMessage> {
    let mut msgs = claude_pane_messages();
    msgs.pop();
    msgs.push(claude_screen(lines, cursor_x));
    msgs
}

/// ★ pytmux-854: 커서를 줄 **가운데**에 둔 채 적용해도 커서 뒤 글이 안 남게 — 버퍼 끝으로
/// 옮기고(`End` 반복 · 실측으로 `Ctrl+E` 는 현재 줄 끝뿐) 지운다. 바이트는 정본과 한 벌
/// (`proto::prompt_replace` · 픽스처 대조).
#[test]
fn a_mid_line_cursor_is_moved_to_the_end_before_clearing() {
    let out = sent_after_staged(
        claude_pane_with(&["hello world"], 5),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('!'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    let mut want = b"\x1b[F".repeat(3);
    want.extend([0x15; 3]);
    want.extend([0x7f; 11]);
    assert_eq!(
        out,
        vec![
            Outgoing::Input(want),
            Outgoing::Command(Command::Paste { text: "hello world!".to_owned() }),
        ],
        "실제: {out:?}"
    );
}

/// 여러 줄 입력은 줄마다 `End` 하나와 `Ctrl+U` 둘이 더 든다 — `End` 는 줄 끝에서 한 번 더
/// 누르면 아랫줄 끝으로 가고, `Ctrl+U` 는 줄 내용과 앞 줄바꿈을 번갈아 지운다(실측).
#[test]
fn a_multiline_prompt_gets_two_kills_per_line() {
    let out = sent_after_staged(
        claude_pane_with(&["ab", "cd"], 3),
        &[(Key::Escape, Mods::NONE), (Key::Insert, Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    let mut want = b"\x1b[F".repeat(4);
    want.extend([0x15; 5]);
    want.extend([0x7f; 5]);
    assert_eq!(out.first(), Some(&Outgoing::Input(want)), "실제: {out:?}");
}

/// 적용한 뒤 **재긁기로 확인**한다 — 화면이 기대 글로 따라오면 조용히 거두고, 기한이 지나도
/// 다르면 한 번 알리고 거둔다(되풀이 없음). 정본 `_prompt_verify_tick` 과 같은 규칙.
#[test]
fn the_apply_is_verified_by_rescraping_and_a_residue_is_reported_once() {
    let (mut view, tx, _sent) = harness();
    for msg in claude_pane_with(&["hello world"], 5) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let apply = |view: &mut SessionView| {
        for key in [Key::Escape, Key::Insert, Key::Char('!'), Key::Enter] {
            view.handle_key(key, Mods::NONE);
            view.pump_headless();
        }
    };
    let failed = t(base::screens::Screen::COMPOSE_VERIFY_FAILED);
    let said = |view: &SessionView| {
        view.state.notices().filter(|n| n.text == failed).count()
    };

    // ① 화면이 아직 옛 글 → 기다린다(단계 비우기를 다 보낸 뒤 · pytmux-861).
    apply(&mut view);
    assert_eq!(view.tick_prompt_verify(Instant::now()), Some(PromptCheck::Pending));
    drain_prompt_stages(&mut view);
    assert_eq!(view.tick_prompt_verify(Instant::now()), Some(PromptCheck::Pending));
    // ② 화면이 기대 글로 따라왔다 → 펌프가 조용히 거둔다.
    tx.send(LinkEvent::Message(Box::new(claude_screen(&["hello world!"], 14)))).unwrap();
    view.pump_headless();
    assert_eq!(view.tick_prompt_verify(Instant::now()), None, "확인을 안 거뒀다");
    assert_eq!(said(&view), 0);

    // ③ 다시 적용 — 이번엔 잔여가 남은 화면이 기한을 넘긴다 → 한 번 알린다.
    apply(&mut view);
    drain_prompt_stages(&mut view);
    tx.send(LinkEvent::Message(Box::new(claude_screen(&["hello world!!", "tail"], 3)))).unwrap();
    view.pump_headless();
    let late = Instant::now() + proto::prompt_replace::VERIFY_DEADLINE + Duration::from_secs(1);
    assert_eq!(view.tick_prompt_verify(late), Some(PromptCheck::Mismatch));
    assert_eq!(said(&view), 1);
    assert_eq!(view.tick_prompt_verify(late), None, "되풀이하면 안 된다");
    assert_eq!(said(&view), 1);
}

/// 적용 직후 사용자가 패널에 친 키(Enter 제출 등)는 확인을 거둔다 — 비워진 입력칸을 «잔여»로
/// 알리는 거짓 경보를 막는다(정본 `_compose_track_input`).
#[test]
fn a_user_key_after_the_apply_withdraws_the_verify() {
    let (mut view, tx, _sent) = harness();
    for msg in claude_pane_with(&["old"], 5) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 글을 바꿔 적용한다 — 안 바꾸면 화면이 이미 기대 글이라 첫 펌프가 «같다»로 거둔다.
    for key in [Key::Escape, Key::Insert, Key::Char('!'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    assert!(view.prompt_verify.is_some(), "확인이 안 걸렸다");
    view.handle_key(Key::Enter, Mods::NONE);
    let late = Instant::now() + Duration::from_secs(60);
    assert_eq!(view.tick_prompt_verify(late), None);
}

/// ★ pytmux-861 결함 A — 비우기는 **단계마다 정착을 기다려** 간다(정본 `_prompt_stage_step` 과 한 규칙).
/// 실 Claude 는 비우기 + 붙여넣기를 한 쓰기로 받으면 66 바이트부터 앞 3글자를 남겼다. 첫 단계만 곧바로 ·
/// 화면이 안 움직이면 `STAGE_SETTLE` 뒤에 다음 · 상자가 비면(안내 글자 `Try "…"` 포함) 남은 단계를 건너뛰고
/// 붙인다.
#[test]
fn the_clear_goes_in_settled_stages_and_skips_once_the_box_is_empty() {
    use proto::prompt_replace as pr;
    let (mut view, tx, sent) = harness();
    for msg in claude_pane_with(&["fix teh bug in parser"], 23) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for key in [Key::Escape, Key::Insert, Key::Char('!'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    let stages = pr::clear_stages("fix teh bug in parser");
    let inputs = |sent: &Sent| -> Vec<Vec<u8>> {
        sent.lock()
            .unwrap()
            .iter()
            .filter_map(|o| match o {
                Outgoing::Input(b) => Some(b.clone()),
                _ => None,
            })
            .collect()
    };
    let pasted = |sent: &Sent| {
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { .. })))
    };
    assert_eq!(inputs(&sent), vec![stages[0].clone()], "첫 단계만 곧바로");
    // 정착 전(화면이 그대로 · 기한 전)에는 다음을 안 보낸다.
    let t0 = Instant::now();
    view.tick_prompt_verify(t0);
    view.pump_headless();
    assert_eq!(inputs(&sent).len(), 1);
    // 반응 없음(`STAGE_SETTLE`) → 다음 단계.
    view.tick_prompt_verify(t0 + pr::STAGE_SETTLE);
    view.pump_headless();
    assert_eq!(inputs(&sent), stages[..2].to_vec());
    // Ctrl+U 단계가 칸을 비웠다 — Claude 는 안내 글자를 그린다. 움직였다가 한 펌프 그대로면 정착이다.
    tx.send(LinkEvent::Message(Box::new(claude_screen(&["Try \"edit <filepath> to…\""], 2)))).unwrap();
    view.pump_headless();
    view.pump_headless();
    assert_eq!(inputs(&sent), stages[..2].to_vec(), "빈 칸인데 남은 DEL 단계를 보냈다");
    assert!(pasted(&sent), "비운 뒤 붙이지 않았다");
    assert!(view.prompt_stage.is_none());
    for s in &stages {
        assert!(s.len() <= pr::STAGE_MAX_BYTES, "한 쓰기가 상한을 넘었다: {}", s.len());
    }
}

/// ★ pytmux-942 × 861 결함 A — Claude 가 접은 프롬프트의 통째 대체는 «**화면 행으로 센 글**을 **단계로**»
/// 보낸다(정본 `_prompt_replace` · 엔진 `_whole` 과 한 규칙). 원 글로 세면 `End`·`Ctrl+U` 가 모자라 커서 뒤
/// 접힌 행이 남고(942), 한 쓰기로 보내면 실 Claude 가 앞 글자를 남긴다(861 A). 구획선 26칸 → 접는 폭 22.
#[test]
fn a_folded_prompt_is_cleared_in_stages_counted_by_screen_rows() {
    use proto::prompt_replace as pr;
    let (mut view, tx, sent) = harness();
    let rule = "─".repeat(26);
    let lines = ["aaaa bbbb cccc dddd", "eeeeee ffff gggg hhhh", "iiii"];
    let mut rows = vec![serde_json::json!([[rule.clone(), {}]])];
    for (i, line) in lines.iter().enumerate() {
        let mark = if i == 0 { "❯ " } else { "  " };
        rows.push(serde_json::json!([[format!("{mark}{line}"), {}]]));
    }
    rows.push(serde_json::json!([[rule, {}]]));
    let mut msgs = claude_pane_messages();
    msgs.pop();
    msgs.push(
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "rows": rows,
            "cursor": [2, 1], "wrap": [], "top": 0
        }))
        .unwrap(),
    );
    for msg in msgs {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let flat = view.state.prompt_text(1).expect("긁기");
    let rows = view.state.prompt_rows_text(1).expect("행 긁기");
    assert_eq!(flat, "aaaa bbbb cccc dddd eeeeee ffff gggg hhhh iiii", "접힌 행은 한 줄로 읽는다");
    assert_eq!(rows, "aaaa bbbb cccc dddd\neeeeee ffff gggg hhhh\niiii", "셈은 화면 행으로");
    assert_ne!(pr::clear_stages(&rows)[0], pr::clear_stages(&flat)[0], "두 셈이 같으면 시험이 안 잰다");
    for key in [Key::Escape, Key::Insert, Key::Char('!'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    let inputs = || -> Vec<Vec<u8>> {
        sent.lock()
            .unwrap()
            .iter()
            .filter_map(|o| match o {
                Outgoing::Input(b) => Some(b.clone()),
                _ => None,
            })
            .collect()
    };
    let stages = pr::clear_stages(&rows);
    assert_eq!(inputs(), vec![stages[0].clone()], "첫 단계만 곧바로 · 화면 행 셈");
    drain_prompt_stages(&mut view);
    assert_eq!(inputs(), stages, "남은 단계도 화면 행 셈 그대로 하나씩");
    assert_eq!(inputs().concat(), pr::clear_bytes(&rows));
}

/// pytmux-861 — 단계 비우기 중에 사용자가 친 키는 **남은 단계와 붙여넣기 뒤에** 간다(앞서 가면 남은 비우기가
/// 그 키까지 지운다). 확인은 거둔다(정본 `_compose_track_input` · `on_key` 의 `_prompt_stage_flush`).
#[test]
fn a_user_key_mid_stage_goes_after_the_remaining_stages() {
    let (mut view, tx, sent) = harness();
    for msg in claude_pane_with(&["hello world"], 13) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for key in [Key::Escape, Key::Insert, Key::Char('!'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    assert!(view.prompt_stage.is_some(), "단계 비우기가 안 걸렸다");
    view.handle_key(Key::Char('z'), Mods::NONE);
    view.pump_headless();
    let out = merge_inputs(sent.lock().unwrap().clone());
    let tail: Vec<&Outgoing> = out
        .iter()
        .filter(|o| matches!(o, Outgoing::Input(_) | Outgoing::Command(Command::Paste { .. })))
        .collect();
    assert_eq!(
        tail,
        vec![
            &Outgoing::Input(proto::prompt_replace::clear_bytes("hello world")),
            &Outgoing::Command(Command::Paste { text: "hello world!".to_owned() }),
            &Outgoing::Input(b"z".to_vec()),
        ],
        "실제: {out:?}"
    );
    assert!(view.prompt_stage.is_none() && view.prompt_verify.is_none());
}

/// pytmux-712: 작성창에서 글을 **다 지우고** Enter 하면 프롬프트를 비운다(붙여넣기는 없다) —
/// 정본 `open_compose` 의 `done` 이 빈 글에도 먼저 백스페이스로 비우는 것과 같다. 종전 GUI 는
/// 알림만 내고 아무것도 안 보내 Claude 의 프롬프트가 그대로 남았다.
#[test]
fn an_emptied_compose_clears_the_prompt_without_pasting() {
    let out = sent_after_staged(
        claude_pane_messages(),
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Backspace, Mods::NONE),
            (Key::Backspace, Mods::NONE),
            (Key::Backspace, Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    // 비우기는 통째 대체 바이트(pytmux-854) — 붙여넣기는 없다.
    let mut want = b"\x1b[F".repeat(3);
    want.extend([0x15, 0x15, 0x15, 0x7f, 0x7f, 0x7f]);
    assert_eq!(out, vec![Outgoing::Input(want)], "실제: {out:?}");
}

// ── 정확 채널(pytmux-857) — 정본 `tests/test_claude_exact.py` 의 작성창 시험과 같은 차례 ──────

/// 서버가 `claude_exact` 를 알고(첫 프레임 광고) 레이아웃이 그 패널에 `exact` 를 적은 Claude 패널.
/// `exact`·`knows` 를 끄면 대조군이 된다.
fn exact_pane_messages(exact: bool, knows: bool) -> Vec<ServerMessage> {
    let mut actions = vec!["paste"];
    if knows {
        actions.push(proto::prompt_replace::EXACT_ACTION);
    }
    let mut msgs: Vec<ServerMessage> = vec![
        serde_json::from_value(serde_json::json!({"t": "server_caps", "actions": actions})).unwrap(),
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 80, "rows": 4, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true,
                       "exact": exact}]
        }))
        .unwrap(),
    ];
    let mut rest = claude_pane_messages();
    rest.remove(0); // 셸 레이아웃 대신 위의 것
    msgs.extend(rest);
    msgs
}

fn exact_reply(req: i64, op: &str, ok: bool, reason: &str, text: Option<&str>) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": proto::prompt_replace::EXACT_MSG, "req": req, "op": op, "pane": 1,
        "ok": ok, "reason": reason, "text": text,
    }))
    .unwrap()
}

fn exact_cmds(sent: &Sent) -> Vec<(&'static str, i64, Option<String>, Option<String>)> {
    sent.lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::ClaudeExact { op, req, text, expect, .. }) => {
                Some((*op, *req, text.clone(), expect.clone()))
            }
            _ => None,
        })
        .collect()
}

/// 무장된 패널: 열기 = 정확한 버퍼를 읽은 **뒤에야** 뜬다(끝 공백·화면 밖 줄 그대로) · 적용 = 키
/// 합성 없이 `write`(기대 = 읽은 글) · ok 면 화면 확인만 건다. 회신은 서버 프레임 펌프로 먹인다
/// (호출부까지 — `ServerMessage::ClaudeExact` 갈래를 지우면 작성창이 안 뜬다).
#[test]
fn compose_reads_the_exact_buffer_and_writes_it_back_whole() {
    let (mut view, tx, sent) = harness();
    for msg in exact_pane_messages(true, true) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for key in [Key::Escape, Key::Insert] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    assert_eq!(exact_cmds(&sent), vec![("read", 1, None, None)]);
    assert_ne!(view.screens.top(), Some(Screen::Compose), "회신 전에 작성창이 떴다");
    // 읽는 중 두 번째 열기는 무시한다.
    for key in [Key::Escape, Key::Insert] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    assert_eq!(exact_cmds(&sent).len(), 1);
    let exact = "hello  \n화면 밖 둘째 줄";
    tx.send(LinkEvent::Message(Box::new(exact_reply(1, "read", true, "ok", Some(exact))))).unwrap();
    view.pump_headless();
    assert_eq!(view.screens.top(), Some(Screen::Compose));
    assert_eq!(view.screens.editor().unwrap().text(), exact);
    sent.lock().unwrap().clear();
    for key in [Key::Char('!'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    let want = format!("{exact}!");
    assert_eq!(
        exact_cmds(&sent),
        vec![("write", 2, Some(want.clone()), Some(exact.to_owned()))]
    );
    let other: Vec<Outgoing> = sent
        .lock()
        .unwrap()
        .iter()
        .filter(|o| !matches!(o, Outgoing::Command(Command::ClaudeExact { .. })))
        .cloned()
        .collect();
    assert!(
        !other.iter().any(|o| matches!(o, Outgoing::Input(_) | Outgoing::Command(Command::Paste { .. }))),
        "키 합성이 섞였다: {other:?}"
    );
    tx.send(LinkEvent::Message(Box::new(exact_reply(2, "write", true, "ok", Some(&want))))).unwrap();
    view.pump_headless();
    assert_eq!(view.prompt_verify.as_ref().map(|v| v.1.as_str()), Some(want.as_str()));
    // 늦은 회신 · 남의 회신은 버린다.
    assert!(!view.on_claude_exact(None));
}

/// read 실패 → 긁기 시드로 열고 적용은 키 합성 · write `changed` → 안 덮고 알림 · write 그 밖의
/// 실패(timeout) → 키 합성 통째 대체로 떨어진다 · 보호 기한이 지나면 스스로 긁기 시드로 연다.
#[test]
fn compose_exact_falls_back_and_stops_on_changed() {
    let (mut view, tx, sent) = harness();
    for msg in exact_pane_messages(true, true) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let open = |view: &mut SessionView| {
        for key in [Key::Escape, Key::Insert] {
            view.handle_key(key, Mods::NONE);
            view.pump_headless();
        }
    };
    let apply = |view: &mut SessionView| {
        for key in [Key::Char('!'), Key::Enter] {
            view.handle_key(key, Mods::NONE);
            view.pump_headless();
        }
    };
    let clear = proto::prompt_replace::clear_bytes("한글넷");
    // ⑴ read not_armed → 긁기 시드 · 적용은 종전 키 합성(write 를 안 보낸다).
    open(&mut view);
    tx.send(LinkEvent::Message(Box::new(exact_reply(1, "read", false, "not_armed", None)))).unwrap();
    view.pump_headless();
    assert_eq!(view.screens.editor().unwrap().text(), "한글넷");
    sent.lock().unwrap().clear();
    apply(&mut view);
    assert!(exact_cmds(&sent).is_empty());
    drain_prompt_stages(&mut view);
    let out = merge_inputs(sent.lock().unwrap().clone());
    assert_eq!(out.first(), Some(&Outgoing::Input(clear.clone())));
    view.prompt_verify = None;
    // ⑵ read ok · write changed → 아무것도 안 보내고 알린다.
    open(&mut view);
    tx.send(LinkEvent::Message(Box::new(exact_reply(2, "read", true, "ok", Some("한글넷"))))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    apply(&mut view);
    assert_eq!(exact_cmds(&sent).len(), 1);
    tx.send(LinkEvent::Message(Box::new(exact_reply(
        3,
        "write",
        false,
        proto::prompt_replace::EXACT_CHANGED,
        Some("남이 바꾼 글"),
    ))))
    .unwrap();
    view.pump_headless();
    let changed = t(Screen::COMPOSE_EXACT_CHANGED);
    assert_eq!(view.state.notices().filter(|n| n.text == changed).count(), 1);
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Input(_) | Outgoing::Command(Command::Paste { .. }))),
        "changed 인데 덮었다"
    );
    assert!(view.prompt_verify.is_none());
    // ⑶ write timeout → 키 합성 폴백.
    open(&mut view);
    tx.send(LinkEvent::Message(Box::new(exact_reply(4, "read", true, "ok", Some("한글넷"))))).unwrap();
    view.pump_headless();
    view.screens.editor().unwrap();
    sent.lock().unwrap().clear();
    apply(&mut view);
    tx.send(LinkEvent::Message(Box::new(exact_reply(5, "write", false, "timeout", None)))).unwrap();
    view.pump_headless();
    drain_prompt_stages(&mut view);
    let out = merge_inputs(sent.lock().unwrap().clone());
    assert!(out.contains(&Outgoing::Input(clear.clone())), "폴백 비우기가 없다: {out:?}");
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { .. }))),
        "폴백 붙여넣기가 없다: {out:?}"
    );
    view.prompt_verify = None;
    // ⑷ 보호 기한(회신 없음) → 긁기 시드로 연다 · 그 뒤의 진짜 회신은 버린다.
    open(&mut view);
    assert_ne!(view.screens.top(), Some(Screen::Compose));
    let late = Instant::now() + proto::prompt_replace::EXACT_GUARD + Duration::from_secs(1);
    assert!(view.tick_exact_guard(late));
    assert_eq!(view.screens.top(), Some(Screen::Compose));
    assert_eq!(view.screens.editor().unwrap().text(), "한글넷");
    assert!(!view.on_claude_exact(Some(proto::message::ClaudeExactReply {
        req: Some(6),
        ok: true,
        text: Some("늦음".into()),
        ..Default::default()
    })));
}

/// 대조군 — 레이아웃에 `exact` 칸이 없거나(기본 off) 서버가 action 을 모르면(옛 서버) 한 번도
/// 묻지 않고 곧바로 연다(종전과 같다).
#[test]
fn compose_without_the_exact_column_or_capability_never_asks() {
    for (exact, knows) in [(false, true), (true, false)] {
        let (mut view, tx, sent) = harness();
        for msg in exact_pane_messages(exact, knows) {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        for key in [Key::Escape, Key::Insert] {
            view.handle_key(key, Mods::NONE);
            view.pump_headless();
        }
        assert_eq!(view.screens.top(), Some(Screen::Compose), "exact={exact} knows={knows}");
        assert!(exact_cmds(&sent).is_empty(), "exact={exact} knows={knows}");
    }
}

#[test]
fn the_gui_does_not_scrape_a_shell_pane() {
    let out = sent_after(
        vec![
            layout_one_pane(),
            serde_json::from_value(serde_json::json!({
                "t": "status",
                "windows": [{"index": 0, "name": "sh", "active": true}],
                "active_pane": 1,
            }))
            .unwrap(),
            serde_json::from_value(serde_json::json!({
                "t": "screen", "pane": 1,
                "rows": [[["────────", {}]], [["❯ ~/dir", {}]], [["────────", {}]]],
                "cursor": [0, 1], "wrap": [], "top": 0
            }))
            .unwrap(),
        ],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Insert, Mods::NONE),
            (Key::Char('z'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    assert_eq!(
        out,
        vec![Outgoing::Command(Command::Paste { text: "z".to_owned() })],
        "셸 패널을 긁었다: {out:?}"
    );
}

// ── 전체 재시작의 드라이런 게이트(패리티 `restart-all`) ───────────────────────
//
// **이 하네스에서만 잴 수 있다.** GUI 큐 오라클은 서버 메시지를 `LinkEvent` 로 밀어 넣어
// 실제 `pump_messages` 를 태우므로 게이트가 진짜로 돈다. TUI 렌더 하네스는 메시지를 상태에
// 직접 넣어(게이트를 안 지나) 이것을 못 본다 — 그 사실을 알고 여기 둔다.

fn restart_check(safe: bool) -> ServerMessage {
    // 실패 쪽은 **재기동은 되는데 다른 점검이 붉은** 서버다 — 그래야 「확인하면 진행」이 뜻을
    // 갖는다. 재기동 자체가 안 되는 서버는 아래 `restart_check_unsupported` 다(pytmux-514).
    serde_json::from_value(serde_json::json!({
        "t": "restart_check",
        "reexec_supported": true,
        "has_sessions": true,
        "serialize_ok": safe,
        "panes": 1,
        "panes_with_fd": 1,
    }))
    .unwrap()
}

/// 재기동 자체를 못 하는 서버(Windows · pty-host 연결 실패 → in-process 폴백).
fn restart_check_unsupported(host_fail: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "restart_check",
        "reexec_supported": false,
        "server_os": "windows",
        "host_fail": host_fail,
        "has_sessions": true,
        "serialize_ok": true,
        "panes": 1,
        "panes_with_fd": 1,
    }))
    .unwrap()
}

/// ★ 게이트 오라클은 **`restart-server` 로** 돈다(`restart-all` 이 아니다).
///
/// `restart-all` 은 통과하면 `restart::relaunch()` 를 부르고, 그것은 **진짜로 프로세스를
/// 띄운다** — 테스트에서 부르면 테스트 이진의 자식이 생겨 스위트가 자기를 다시 돌린다
/// (처음에 그렇게 짜서 실제로 그랬다). 게이트 자체는 두 종류가 **같은 코드**를 지나므로
/// (`begin_restart` → `gate_restart`) 서버 종류로 재도 지키는 것이 같다. `All` 쪽의
/// 다른 점(재기동 판정)은 `base::restart` 단위 테스트가 든다.
///
/// 팔레트로 명령 하나를 실행하는 키 열(`prefix :` → 이름 → Enter).
fn palette(name: &str) -> Vec<(Key, Mods)> {
    let mut keys = vec![(Key::Char('b'), Mods::CTRL), (Key::Char(':'), Mods::NONE)];
    keys.extend(name.chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys
}

/// 키를 먹인 **뒤** 서버 메시지를 밀어 넣고 퍼올린다 — 게이트는 회신이 늦게 오는 자리다.
fn sent_after_then(messages: Vec<ServerMessage>, keys: &[(Key, Mods)], late: Vec<ServerMessage>)
    -> Vec<Outgoing>
{
    let (mut view, tx, sent) = harness();
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for (key, mods) in keys {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    for msg in late {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    out
}

fn has_restart(out: &[Outgoing]) -> bool {
    out.iter()
        .any(|o| matches!(o, Outgoing::Command(Command::RestartServer)))
}

#[test]
fn a_green_dry_run_lets_the_restart_through() {
    // 양성 오라클 — 점검이 통과하면 **확인 없이** 진행한다(파이썬과 같다).
    let out = sent_after_then(
        vec![layout_one_pane()],
        &palette("restart-server"),
        vec![restart_check(true)],
    );
    assert!(has_restart(&out), "통과했는데 재시작이 안 나갔다: {out:?}");
}

#[test]
fn a_server_that_cannot_relaunch_says_why_instead_of_asking() {
    // pytmux-514 — 재기동을 못 하는 서버에 「그래도 할까」를 물으면, 예를 눌러도 서버가 아무
    // 일도 안 하고 끝나 「재시작했다」는 거짓 믿음만 남는다. 묻지 않고 까닭을 말한다.
    let mut keys = palette("restart-server");
    keys.push((Key::Char('y'), Mods::NONE)); // 확인 화면이 떴다면 «예» 가 됐을 키
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    for (key, mods) in &keys[..keys.len() - 1] {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    tx.send(LinkEvent::Message(Box::new(restart_check_unsupported(
        "connect: TimeoutError",
    ))))
    .unwrap();
    view.pump_headless();
    assert!(view.screens.top().is_none(), "확인 화면을 띄웠다 — 예를 눌러도 아무 일도 안 일어난다");
    view.handle_key(Key::Char('y'), Mods::NONE);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(!has_restart(&out), "재기동을 못 하는 서버에 재시작을 보냈다: {out:?}");
    // 상태줄 한 줄(`last_error`)은 다음 키에 걷히므로 **알림 이력**에서 본다.
    assert!(
        view.state
            .notices()
            .any(|n| n.text.contains("connect: TimeoutError")),
        "까닭을 안 말했다"
    );
}

#[test]
fn a_failing_dry_run_blocks_the_restart_until_it_is_confirmed() {
    // 재기동은 되는데 다른 점검(여기서는 직렬화)이 붉은 서버 — 조용히 진행하면 되돌릴 수 없다.
    let out = sent_after_then(
        vec![layout_one_pane()],
        &palette("restart-server"),
        vec![restart_check(false)],
    );
    assert!(!has_restart(&out), "실패했는데 그냥 재시작했다: {out:?}");
}

#[test]
fn confirming_after_a_failed_dry_run_does_restart() {
    // 막는 것으로 끝이 아니다 — 사용자가 실패 항목을 보고 "그래도" 라고 하면 진행한다.
    let mut keys = palette("restart-server");
    keys.push((Key::Char('y'), Mods::NONE)); // 확인 화면의 예
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    for (key, mods) in &keys[..keys.len() - 1] {
        view.handle_key(*key, *mods);
        view.pump_headless();
    }
    tx.send(LinkEvent::Message(Box::new(restart_check(false)))).unwrap();
    view.pump_headless();
    // 여기서 확인 화면이 떠 있어야 `y` 가 뜻을 갖는다.
    view.handle_key(Key::Char('y'), Mods::NONE);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(has_restart(&out), "확인했는데 재시작이 안 나갔다: {out:?}");
}

// ── 탭 드래그(G9w) — 판정·배선 구간(hover 히트는 라이브 몫 — 크롬 클릭과 같은 경계) ──

#[test]
fn a_tab_click_still_switches_after_a_lost_scrollbar_release() {
    // pytmux-676: 스크롤바 끌기의 뗌을 잃으면 `sb_drag` 가 남고, 다음 탭 뗌을
    // `handle_mouse_up` 첫 갈래가 먹어 전환이 안 일어났다. 탭 누름이 묵은 끌기를 버린다.
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.sb_drag = Some(SbDrag { pane: 1, grab_y: 2, top: 10, scroll: 0, h: 4 });
    view.begin_tab_press(1);
    assert!(view.sb_drag.is_none(), "탭 누름이 묵은 스크롤바 끌기를 안 버렸다");
    assert!(view.handle_mouse_up(None));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { .. }))),
        "탭을 눌렀다 뗐는데 전환 명령이 안 나갔다: {out:?}"
    );
}

/// 패널 드롭이 낸 명령(교환 · 다른 탭으로 · 분리)이 있나 — `SelectPaneId` 는 정상 흐름도 낸다.
fn has_pane_drop(out: &[Outgoing]) -> bool {
    out.iter().any(|o| matches!(
        o,
        Outgoing::Command(
            Command::SwapPaneTo { .. } | Command::MovePaneToTab { .. } | Command::BreakPane
        )
    ))
}

#[test]
fn a_tab_drag_still_joins_after_a_lost_pane_header_release() {
    // pytmux-735: 패널 머리줄 끌기의 뗌을 잃으면 `pane_drag` 가 남는다. `handle_mouse_drag`
    // 는 그 갈래를 탭 끌기보다 먼저 봐서 탭 끌기가 패널 갈래로 샜다 — 클릭은 되고 끌기
    // (합치기)는 죽었다. 탭 누름이 묵은 끌기를 버려야 한다.
    let (mut view, sent) = two_boxed_panes(3);
    let at = (78, 5);
    view.pane_drag = Some(PaneDrag { src: 2, press: (60, 1), moved: false, over: None });
    view.begin_tab_press(1);
    assert!(view.pane_drag.is_none(), "탭 누름이 묵은 패널 끌기를 안 버렸다");
    assert!(view.handle_mouse_drag(Some(at)));
    assert_eq!(view.tab_drag_split, Some((2, "lr")), "탭 끌기가 분할 미리보기에 안 닿았다");
    assert!(view.handle_mouse_up(Some(at)));
    view.pump_headless();
    let out = sent.lock().unwrap();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::JoinPane { src: 1, .. }))),
        "탭을 패널 위에 놓았는데 합치기가 안 나갔다: {out:?}"
    );
    assert!(!has_pane_drop(&out), "묵은 패널 끌기가 드롭으로 새어 나갔다: {out:?}");
}

#[test]
fn a_canvas_press_drops_a_stale_tab_or_pane_drag() {
    // pytmux-735: 뗌을 잃은 탭·패널 끌기가 남은 채 캔버스를 눌러 끌면, 그 끌기가 묵은
    // 갈래로 새고 뗌이 엉뚱한 드롭(합치기 · 교환)을 낸다. 새 왼쪽 누름은 새 제스처다.
    let (mut view, sent) = two_boxed_panes(3);
    view.tab_drag = Some(1);
    view.tab_drag_over = Some(0);
    view.pane_drag = Some(PaneDrag { src: 2, press: (60, 1), moved: true, over: None });
    view.handle_mouse_down((45, 6), false);
    assert!(view.tab_drag.is_none(), "캔버스 누름이 묵은 탭 끌기를 안 버렸다");
    assert!(view.tab_drag_over.is_none());
    assert!(view.pane_drag.is_none(), "캔버스 누름이 묵은 패널 끌기를 안 버렸다");
    view.handle_mouse_drag(Some((70, 6)));
    view.handle_mouse_up(Some((70, 6)));
    view.pump_headless();
    let out = sent.lock().unwrap();
    assert!(
        !has_pane_drop(&out)
            && !out.iter().any(|o| matches!(
                o,
                Outgoing::Command(Command::JoinPane { .. } | Command::MoveWindow { .. })
            )),
        "묵은 끌기가 캔버스 끌기의 뗌에서 드롭으로 나갔다: {out:?}"
    );
}

#[test]
fn a_tab_drag_dropped_on_the_canvas_joins_into_that_pane() {
    for (at, orient, rect) in [
        ((78, 5), "lr", (60., 1., 19., 8.)),
        ((60, 8), "tb", (41., 5., 38., 4.)),
    ] {
        let (mut view, sent) = two_boxed_panes(3);
        view.begin_tab_press(1);
        view.tab_drag_over = Some(0);
        assert!(view.handle_mouse_drag(Some(at)));
        assert_eq!(view.tab_drag_split, Some((2, orient)));
        assert_eq!(view.tab_split_rect(2, orient), Some(rect));
        assert_eq!(view.tab_drag_over, None);

        assert!(view.handle_mouse_up(Some(at)));
        assert_eq!(view.tab_drag_split, None);
        view.pump_headless();
        let out = sent.lock().unwrap();
        let commands: Vec<_> = out.iter().filter(|o| matches!(o, Outgoing::Command(_))).collect();
        assert_eq!(
            commands,
            vec![
                &Outgoing::Command(Command::SelectPaneId { id: 2 }),
                &Outgoing::Command(Command::JoinPane { src: 1, horizontal: orient == "lr" }),
            ],
            "대상 패널 활성화와 합치기가 순서대로 나가야 한다"
        );
    }
}

#[test]
fn an_active_tab_dragged_onto_its_own_pane_does_not_join() {
    let (mut view, sent) = two_boxed_panes(3);
    let at = Some((78, 5));
    view.begin_tab_press(0);
    view.handle_mouse_drag(at);
    assert_eq!(view.tab_drag_split, None);
    assert!(view.handle_mouse_up(at));
    view.pump_headless();
    let out = sent.lock().unwrap();
    assert!(!out.iter().any(|o| matches!(
        o,
        Outgoing::Command(Command::SelectPaneId { .. } | Command::JoinPane { .. })
    )));
}

#[test]
fn a_tab_drop_without_a_split_preview_falls_back_to_select() {
    let (mut view, sent) = two_boxed_panes(3);
    view.begin_tab_press(1);
    assert!(view.handle_mouse_up(Some((78, 5))));
    view.pump_headless();
    let out = sent.lock().unwrap();
    let commands: Vec<_> = out.iter().filter(|o| matches!(o, Outgoing::Command(_))).collect();
    assert_eq!(commands, vec![&Outgoing::Command(Command::SelectWindow { index: 1, wid: None })]);
}

#[test]
fn a_tab_drag_released_nowhere_falls_back_to_select() {
    // 캔버스도 탭도 아닌 자리(상태줄·창 밖)에서 놓으면 클릭과 같은 뜻 — 전환.
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.tab_drag = Some(2);
    assert!(view.handle_mouse_up(None));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::SelectWindow { index: 2, .. })
        )),
        "전환이 안 나갔다: {out:?}"
    );
    assert!(
        !out.iter()
            .any(|o| matches!(o, Outgoing::Command(Command::MoveTab { .. } | Command::JoinPane { .. }))),
        "빈 자리 드롭이 재정렬/합치기로 샜다: {out:?}"
    );
}

// ── 패널 헤더 끌기(pick-up · pytmux-580 · 정본 `on_mouse_down/move/up` 의 `_pickup`) ──

/// 좌우 두 패널(상자 있음) · 오른쪽(2)이 활성 · 탭 셋(0 활성).
fn two_boxed_panes(threshold: u16) -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 2,
        "panes": [
            {"id": 1, "x": 1, "y": 1, "w": 38, "h": 8, "box": [0, 0, 40, 10], "title": "a"},
            {"id": 2, "x": 41, "y": 1, "w": 38, "h": 8, "box": [40, 0, 40, 10], "title": "b",
             "active": true}
        ]
    }))
    .unwrap();
    let status: ServerMessage = serde_json::from_value(serde_json::json!({"t": "status", "windows": [
        {"index": 0, "name": "하나", "active": true},
        {"index": 1, "name": "둘"},
    ]}))
    .unwrap();
    for msg in [layout, status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    view.config.mouse_drag_threshold = threshold;
    (view, sent)
}

fn pane_commands(out: &[Outgoing]) -> Vec<Command> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Command(
                c @ (Command::SwapPaneTo { .. }
                | Command::MovePaneToTab { .. }
                | Command::BreakPane
                | Command::SelectPaneId { .. }),
            ) => Some(c.clone()),
            _ => None,
        })
        .collect()
}

#[test]
fn dragging_a_pane_header_onto_another_pane_swaps_them() {
    // 관문 ① 갈래 ⓐ — 헤더(상자 윗변) → 다른 패널 위에서 뗌 = `swap_pane_to{id, to_id}`.
    let (mut view, sent) = two_boxed_panes(3);
    assert!(view.handle_mouse_down((10, 0), false), "헤더 누름을 안 먹었다");
    assert!(view.selection.is_none() && view.press.is_none(), "헤더 누름이 선택으로 샜다");
    view.handle_mouse_drag(Some((50, 4)));
    assert_eq!(view.pane_drag.and_then(|d| d.over), Some(2), "드롭 대상이 안 섰다(강조 재료)");
    view.handle_mouse_up(Some((50, 4)));
    view.pump_headless();
    assert_eq!(
        pane_commands(&sent.lock().unwrap()),
        vec![Command::SwapPaneTo { id: 1, to_id: 2 }],
        "헤더를 다른 패널에 놓았는데 맞바꾸기가 아니다"
    );
}

#[test]
fn a_header_wobble_inside_its_own_pane_is_a_click_that_only_focuses() {
    // 관문 ② — 정본 `_pickup_moved` 규칙: **다른 패널 위에 와야** 끌기다(임계는 안 쓴다).
    // 제 패널 안에서 멀리 흔들고 떼도 클릭 = `select_pane_id(src)`.
    let (mut view, sent) = two_boxed_panes(3);
    view.handle_mouse_down((10, 0), false);
    view.handle_mouse_drag(Some((30, 6))); // 20칸 — 그래도 제 패널 안이다
    assert_eq!(view.pane_drag.map(|d| d.moved), Some(false), "제 패널 안인데 움직인 것으로 쳤다");
    view.handle_mouse_up(Some((30, 6)));
    view.pump_headless();
    assert_eq!(
        pane_commands(&sent.lock().unwrap()),
        vec![Command::SelectPaneId { id: 1 }],
        "헤더 클릭은 그 패널 포커스여야 한다(정본 `select_pane_id(src)`)"
    );
}

#[test]
fn one_cell_onto_another_pane_is_already_a_drag_like_the_canon() {
    // 정본은 이 경로에 `mouse-drag-threshold` 를 안 건다 — 한 칸이라도 다른 패널 위면 끌기다.
    let (mut view, sent) = two_boxed_panes(3);
    view.handle_mouse_down((39, 0), false);
    view.handle_mouse_drag(Some((40, 1)));
    assert_eq!(view.pane_drag.and_then(|d| d.over), Some(2), "다른 패널 위인데 대상을 안 밝혔다");
    view.handle_mouse_up(Some((40, 1)));
    view.pump_headless();
    assert_eq!(pane_commands(&sent.lock().unwrap()), vec![Command::SwapPaneTo { id: 1, to_id: 2 }]);
}

#[test]
fn clicking_the_header_of_the_active_pane_still_sends_select_pane_id() {
    // 정본은 클릭 갈래에서 `select_pane_id(src)` 를 **거르지 않는다**(이미 활성이어도).
    let (mut view, sent) = two_boxed_panes(3);
    view.handle_mouse_down((50, 0), false); // 오른쪽(2) = 활성 패널의 헤더
    view.handle_mouse_up(Some((50, 0)));
    view.pump_headless();
    assert_eq!(pane_commands(&sent.lock().unwrap()), vec![Command::SelectPaneId { id: 2 }]);
}

#[test]
fn a_header_dropped_back_on_itself_does_not_swap() {
    let (mut view, sent) = two_boxed_panes(3);
    view.handle_mouse_down((10, 0), false);
    view.handle_mouse_drag(Some((20, 5)));
    view.handle_mouse_up(Some((20, 5)));
    view.pump_headless();
    let out = pane_commands(&sent.lock().unwrap());
    assert_eq!(out, vec![Command::SelectPaneId { id: 1 }], "제자리에 놓으면 정본처럼 포커스만");
}

#[test]
fn pane_drop_commands_follow_the_canon_table() {
    // 관문 ① 셋을 순수 판정으로 — 정본 `on_mouse_up` 의 pick-up 갈래 그대로.
    use super::PaneDropAt as At;
    let f = SessionView::pane_drop_commands;
    assert_eq!(
        f(3, true, At::Tab(1), Some(0)),
        vec![Command::SelectPaneId { id: 3 }, Command::MovePaneToTab { id: 3, to: 1 }],
        "다른 탭 = 그 탭으로 옮기기(포커스 먼저)"
    );
    assert_eq!(f(3, true, At::Tab(0), Some(0)), vec![], "지금 탭 위 = 아무 일 없음");
    assert_eq!(
        f(3, true, At::New, Some(0)),
        vec![Command::SelectPaneId { id: 3 }, Command::BreakPane],
        "[+] = 새 탭으로 떼기(포커스 먼저 — break_pane 은 활성 패널에 걸린다)"
    );
    assert_eq!(f(3, true, At::OffCanvas, Some(0)), vec![], "탭바 빈 곳 = 아무 일 없음");
    assert_eq!(f(3, true, At::Canvas(Some(4)), Some(0)), vec![Command::SwapPaneTo { id: 3, to_id: 4 }]);
    let focus = vec![Command::SelectPaneId { id: 3 }];
    assert_eq!(f(3, false, At::Canvas(Some(4)), Some(0)), focus, "안 끌었으면 맞바꾸지 않고 포커스");
    assert_eq!(f(3, true, At::Canvas(Some(3)), Some(0)), focus);
    assert_eq!(f(3, true, At::Canvas(None), Some(0)), focus);
}

#[test]
fn a_chrome_drop_with_an_empty_hover_falls_back_to_the_last_highlighted_spot() {
    // pytmux-661 실기(Windows): 뗌 시점의 탭바 hover 가 비어 «그 밖» 으로 판정돼 탭·[+] 에
    // 놓아도 아무 일이 없었다. 끄는 동안 본 자리가 탭·[+] 면 그것으로 놓는다.
    use super::PaneDropAt as At;
    let f = SessionView::chrome_drop_or_seen;
    assert_eq!(f(At::OffCanvas, Some(At::Tab(1))), At::Tab(1));
    assert_eq!(f(At::OffCanvas, Some(At::New)), At::New);
    assert_eq!(f(At::OffCanvas, Some(At::OffCanvas)), At::OffCanvas);
    assert_eq!(f(At::OffCanvas, None), At::OffCanvas, "끄는 동안 탭바를 안 지났으면 그대로");
    assert_eq!(f(At::Tab(0), Some(At::New)), At::Tab(0), "살아 있는 판정이 있으면 그것이 이긴다");
}

#[test]
fn a_tab_drop_with_an_empty_hover_reorders_onto_the_highlighted_tab() {
    // pytmux-661: 탭 끌기 — 강조(`tab_drag_over`)가 선 탭에 놓았는데 뗌 시점 hover 가 비면
    // 종전에는 `Select(src)` 로 떨어졌다. 이제 강조된 탭으로 재정렬한다.
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.tab_drag = Some(2);
    view.tab_drag_over = Some(0);
    assert!(view.handle_mouse_up(None));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::MoveTab { index: 2, to: 0 }))),
        "강조된 탭(0)에 놓았으면 재정렬이 나가야 한다: {out:?}"
    );
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { .. }))),
        "빈 자리로 판정돼 전환으로 샜다: {out:?}"
    );
}

#[test]
fn the_header_hit_is_the_box_top_row_or_the_border_status_title_row() {
    // 정본 `_header_pane_at` — 상자 윗변 한 행 전체 · 상자가 없으면 border-status 제목줄.
    let (view, _sent) = two_boxed_panes(3);
    assert_eq!(view.header_pane_at(0, 0), Some(1));
    assert_eq!(view.header_pane_at(39, 0), Some(1));
    assert_eq!(view.header_pane_at(40, 0), Some(2));
    assert_eq!(view.header_pane_at(10, 1), None, "내용 첫 줄은 헤더가 아니다");
    let (mut view, tx, _sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 1, "border_status": true,
        "panes": [{"id": 7, "x": 0, "y": 1, "w": 80, "h": 9, "title": "sh", "active": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    assert_eq!(view.header_pane_at(5, 0), Some(7), "border-status 제목줄이 손잡이가 아니다");
    assert_eq!(view.header_pane_at(5, 1), None);
}

// ── 그리기 오라클 — "화면에 무엇이 보이나"를 Scene 에서 기계로 잰다 (G8s 의 남은 빚) ──
//
// # 무엇이 새로 가능해졌나
//
// 큐 오라클은 "서버로 무엇이 나갔나"만 본다. 그리기 배선(상태 → render_* → 엘리먼트)이
// 빠지면 워크스페이스 전부가 초록인 채 화면만 비는데(G8p 류), 그것을 잡는 것은 지금까지
// **라이브 스크린샷뿐**이었다. Scene 의 글리프는 glyph_id 라 글자로 못 되돌린다 — 그래서
// 글자를 그리는 엘리먼트가 **원문을 Scene 에 같이 기록**하게 했고(`Scene::record_text`),
// 이 절이 그 기록을 단언한다.
//
// # 무엇을 안 지나나 (정직하게)
//
// 시험 폰트(`platform::test::FontDB`)는 **빈 Line** 을 돌려준다 — 글자 폭이 전부 0 이라
// 가로 배치·잘림·픽셀 좌표는 여기서 재지 못한다(그건 여전히 frame-dump 라이브 몫).
// 여기서 재는 것은 **존재와 순서**다: 어떤 글자가 그려지는 프레임에 실렸는가.

/// 서버 메시지(와 키)를 먹인 뷰의 한 프레임을 헤드리스로 그려, 그려진 글자들을 돌려준다.
///
/// `App::test` + `Presenter::build_scene` — `clipped_tests` 가 쓰는 그 헤드리스 GUI
/// 파이프라인이라, 레이아웃·페인트·레이어 스택을 실제와 같은 코드로 지난다.
fn painted_after(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<String> {
    painted_after_setup(messages, keys, |_| {})
}

/// 위와 같지만 **글자마다 색을 함께** 돌려준다(`(글자, 색)`).
///
/// # 왜 색이 따로 필요한가
///
/// 이 절의 머리말이 재는 것을 "존재와 순서"로 적어 두었는데, pytmux 의 크롬에는 **색만으로
/// 말하는 자리**가 여럿이다 — 작업이 끝난 탭(pytmux-376)·모드 표식(pytmux-380)·흐린 꼬리줄.
/// 글자만 재는 오라클은 "그려졌지만 엉뚱한 색"과 "제대로 그려졌다"를 못 가른다. 그래서
/// `Scene::record_text` 가 색을 같이 기록하고 여기서 그것을 읽는다.
fn painted_colors(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<(String, ColorU)> {
    painted_scene(messages, keys, |scene| {
        scene
            .painted_texts()
            .map(|t| (t.text.clone(), t.color))
            .collect()
    })
}

/// 위와 같지만 그리기 **직전에** 뷰를 한 번 더 만진다.
///
/// 왜 필요한가: 끊김(`ended`)처럼 **서버 메시지가 아니라 이벤트 루프가** 세우는 상태가
/// 있다. 그 상태의 그림은 메시지만 먹여서는 세울 수 없다.
fn painted_after_setup(
    messages: Vec<ServerMessage>,
    keys: &[(Key, Mods)],
    setup: impl FnOnce(&mut SessionView) + 'static,
) -> Vec<String> {
    painted_scene_setup(messages, keys, setup, |scene| {
        scene.painted_texts().map(|t| t.text.clone()).collect()
    })
}

/// 한 프레임을 헤드리스로 그려 **그 `Scene` 에서 재고 싶은 것만** 뽑는다.
///
/// 위 함수들과 아래 `painted_fills` 가 재는 것은 다르지만(글자 / 글자+세로 자리 / 면),
/// **그리는 절차는 하나**다 — 창을 만들고 뷰를 얹고 한 프레임을 세우는 그 스물몇 줄.
/// 그것을 함수마다 베끼면 파이프라인이 바뀔 때 한쪽만 고쳐지고, 그때 갈리는 것은 코드가
/// 아니라 **오라클끼리의 판정**이다(이 저장소가 「구현 하나」를 못 박는 그 이유다).
fn painted_scene<T: 'static>(
    messages: Vec<ServerMessage>,
    keys: &[(Key, Mods)],
    take: impl FnOnce(&warpui_core::Scene) -> T + 'static,
) -> T {
    painted_scene_setup(messages, keys, |_| {}, take)
}

/// 위와 같지만 그리기 **직전에** 뷰를 한 번 더 만진다(`painted_after_setup` 의 그 자리).
fn painted_scene_setup<T: 'static>(
    messages: Vec<ServerMessage>,
    keys: &[(Key, Mods)],
    setup: impl FnOnce(&mut SessionView) + 'static,
    take: impl FnOnce(&warpui_core::Scene) -> T + 'static,
) -> T {
    painted_scene_with_link(messages, keys, |view, _| setup(view), take)
}

fn painted_scene_with_link<T: 'static>(
    messages: Vec<ServerMessage>,
    keys: &[(Key, Mods)],
    setup: impl FnOnce(&mut SessionView, &std::sync::mpsc::Sender<LinkEvent>) + 'static,
    take: impl FnOnce(&warpui_core::Scene) -> T + 'static,
) -> T {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    let keys = keys.to_vec();
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in messages {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        for (key, mods) in keys {
            view.handle_key(key, mods);
            view.pump_headless();
        }
        setup(&mut view, &tx);
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            take(&scene)
        })
    })
}

/// 위와 같지만 **세로 자리까지** 돌려준다 — 판이 화면 어디에 섰나를 재는 자리용.
///
/// ⚠ 시험 폰트는 글자 **폭**이 0이라 가로는 못 잰다(위 절 머리말). 세로는 줄 높이가
/// 살아 있어 잴 수 있다 — 그 사실 자체를 `the_bounds_oracle_sees_vertical_positions`
/// 가 먼저 확인한다(빈 오라클로 배치를 단언하면 아무것도 안 재고 통과한다).
fn painted_boxes(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<(String, f32)> {
    painted_scene(messages, keys, |scene| {
        scene
            .painted_texts()
            .map(|t| (t.text.clone(), t.bounds.origin().y()))
            .collect()
    })
}

/// 그 글자가 그려진 세로 자리(여럿이면 첫 것). 이웃한 두 조각에 걸친 글도 찾는다
/// ([`piece_position`] 과 같은 까닭).
fn painted_y(boxes: &[(String, f32)], needle: &str) -> Option<f32> {
    let texts: Vec<String> = boxes.iter().map(|(t, _)| t.clone()).collect();
    piece_position(&texts, needle).map(|i| boxes[i].1)
}

fn painted_contains(painted: &[String], needle: &str) -> bool {
    piece_position(painted, needle).is_some()
}

/// 그 글이 **시작하는 조각**의 번호(여럿이면 첫 것) — 한 조각 안이거나 **이웃한 두 조각에
/// 걸쳐** 있어도 찾는다.
///
/// 왜 걸친 것까지 보나: 캔버스의 첫 인쇄 가능 ASCII 글자(칸 자리표)는 **제 조각으로 떨어져**
/// 그려진다(pytmux-792 — 리가처가 자리표를 못 먹게). 그래서 첫 줄 `HELLO-ORACLE` 은 프레임에
/// `"H"`·`"ELLO-ORACLE…"` 두 조각으로 온다. 한 조각만 보면 「캔버스가 없다」로 오독한다.
fn piece_position(painted: &[String], needle: &str) -> Option<usize> {
    (0..painted.len()).find(|&i| {
        painted[i].contains(needle)
            || painted
                .get(i + 1)
                .is_some_and(|next| !next.contains(needle) && format!("{}{next}", painted[i]).contains(needle))
    })
}

/// **상태줄이 그려진 자리**를 짚는 표식 — 날짜 run(`%Y-%m-%d`)이다.
///
/// ⚠ 배지 하나에 매달리지 않는다. 종전에는 `시계` 배지였다가(§10-21ⓑ 로 사라졌다)
/// `⇕`(터치 스크롤) 배지였는데 그것도 걷었다(pytmux-377) — 두 번 다 표식이 사라지면서
/// 이 오라클들이 함께 무너졌다. 날짜는 상태줄 **기본 형식**(`status-right` =
/// `#h %H:%M %Y-%m-%d`)이 늘 싣고, 머신 이름·시각과 달리 **모양이 고정**이라 어디서
/// 언제 돌려도 같은 방법으로 찾힌다.
fn looks_like_a_date(text: &str) -> bool {
    let t = text.trim().as_bytes();
    t.len() == 10
        && t[4] == b'-'
        && t[7] == b'-'
        && [0, 1, 2, 3, 5, 6, 8, 9].iter().all(|&i| t[i].is_ascii_digit())
}

#[test]
fn the_oracle_itself_sees_a_painted_frame() {
    // ★ 이 오라클이 먼저다 — 기록이 통째로 안 되면 아래 전부가 "없다" 단언만 남아
    // 공허하게 통과한다(부정 단언만 있는 오라클 금지 규칙과 같은 뿌리).
    let painted = painted_after(vec![], &[]);
    assert!(
        painted_contains(&painted, "첫 화면을 기다리는 중"),
        "빈 상태의 대기 문구조차 안 그려졌다 — 기록 장치가 죽었다: {painted:?}"
    );
}

#[test]
fn the_pane_screen_text_is_painted() {
    // G8p 류(상태는 쌓이는데 그리기 배선이 빠짐)를 잡는 양성 오라클.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen], &[]);
    assert!(
        painted_contains(&painted, "HELLO-ORACLE"),
        "패널 화면 글자가 프레임에 없다: {painted:?}"
    );
}

/// 배율을 세운 채 한 프레임 그리고, 그 글자가 차지한 **높이**를 돌려준다.
///
/// 왜 높이인가: 시험 폰트는 글자 **폭**이 0이라 가로는 못 잰다(위 절 머리말) — 줄
/// 높이는 살아 있고 글자 크기를 따라간다. 그래서 "캔버스가 실제로 커졌나"를 잴 수
/// 있는 유일한 축이다.
fn painted_height_at_scale(scale: f32, needle: &str) -> Option<f32> {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    let needle = needle.to_owned();
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in [layout_one_pane(), screen] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.config.font_scale = scale;
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            scene
                .painted_texts()
                // 첫 줄의 첫 ASCII 글자(칸 자리표)는 제 조각이다(pytmux-792) — 그 조각도 같은 줄이다.
                .find(|t| t.text.contains(&needle) || (!t.text.is_empty() && needle.starts_with(t.text.as_str())))
                .map(|t| t.bounds.height())
        })
    })
}

#[test]
fn the_canvas_rows_grow_with_the_scale() {
    // ★ `scaled()` 만 재면 **캔버스가 그것을 안 쓰는** 변이가 살아남는다(`render_row`
    //   의 `13.` 을 안 곱해도 크롬은 커지므로 다른 오라클이 다 통과한다). 그래서 실제로
    //   그려진 캔버스 글자의 높이를 잰다 — 제보의 "앱 전체"에서 캔버스가 그 몫이다.
    let one = painted_height_at_scale(1.0, "HELLO-ORACLE").expect("캔버스 글자가 안 그려졌다");
    let two = painted_height_at_scale(2.0, "HELLO-ORACLE").expect("캔버스 글자가 안 그려졌다");
    assert!(
        two > one,
        "배율을 두 배로 했는데 캔버스 줄 높이가 그대로다 — render_row 가 배율을 안 탄다: {one} → {two}"
    );
}

#[test]
fn monitor_badges_sit_in_the_bottom_status_bar_not_the_tab_bar() {
    // 사용자 요청(2026-07-30): 감시류 표식([벨감시]·[활동감시])은 파이썬 정본의 시스템
    // 배지 자리인 **하단 상태줄**이다. 프레임은 위에서 아래로 그려지므로, 탭바에
    // 남아 있으면 캔버스(HELLO-ORACLE)보다 먼저, 상태줄로 갔으면 나중에 그려진다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    // ⚠ 표본을 **활동 감시**로 바꿨다 — 벨 감시는 화면에서 감췄다(§10-21ⓜ). 그 표식으로
    //   자리를 재면 이제 "없다"가 되어 오라클이 뜻을 잃는다.
    let flags: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "하나", "active": true}],
        "monitor_activity": true, "monitor_bell": true
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen, flags], &[]);
    let bell_at = painted.iter().position(|t| t.contains("[활동감시]"));
    let canvas_at = piece_position(&painted, "HELLO-ORACLE");
    assert!(bell_at.is_some(), "[활동감시] 표식이 프레임에 없다: {painted:?}");
    assert!(canvas_at.is_some(), "캔버스가 없다: {painted:?}");
    assert!(
        bell_at > canvas_at,
        "[활동감시] 가 캔버스보다 먼저(=탭바에) 그려졌다 — 하단 상태줄이 자리다: {painted:?}"
    );
    // ★ 벨 감시는 켜져 있어도 **안 그린다**(pytmux-709 · 사용자 요청 2026-12-01 — 늘 켜 두는
    //   값이라 «켜져 있다»는 정보가 아니다. pytmux-642 의 «보인다»를 바꿨다). 같은 프레임에
    //   활동 감시는 서 있으니(위 대조군) 표식 그리기가 통째로 죽은 것과 구별된다.
    assert!(
        !painted.iter().any(|t| t.contains("[벨감시]") || t.contains("[bell]")),
        "벨 감시 표식이 다시 그려졌다(pytmux-709): {painted:?}"
    );
}

#[test]
fn set_status_two_draws_the_format_line_just_above_the_main_status() {
    // pytmux-575 관문 ① — `set status 2` + `set status-format 1 "…"` → 상태줄이 두 줄이고 위 줄이
    // 그 포맷이다(정본 `render_line`: 줄 1 = 바닥 바로 위). 자리는 그리기 순서로 잰다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let paint = |lines: &'static str| {
        painted_after_setup(vec![layout_one_pane(), screen.clone()], &[], move |v| {
            v.config.status_left = "MAIN-ORACLE".to_owned();
            v.apply_set_line(&format!("status {lines}"));
            v.apply_set_line("status-format 1 EXTRA-ORACLE");
        })
    };
    let two = paint("2");
    let at = |p: &[String], s: &str| piece_position(p, s);
    let (canvas, extra, main) = (at(&two, "HELLO-ORACLE"), at(&two, "EXTRA-ORACLE"), at(&two, "MAIN-ORACLE"));
    assert!(extra.is_some() && main.is_some() && canvas.is_some(), "두 줄이 다 안 그려졌다: {two:?}");
    assert!(canvas < extra && extra < main, "줄 1 은 캔버스 아래 · 주 상태 위다: {two:?}");
    // 한 줄이면 보조 줄은 없다(종전 그림) · `off` 면 상태줄 자체가 없다.
    let one = paint("1");
    assert!(at(&one, "EXTRA-ORACLE").is_none() && at(&one, "MAIN-ORACLE").is_some(), "{one:?}");
    let off = paint("off");
    assert!(at(&off, "MAIN-ORACLE").is_none() && at(&off, "HELLO-ORACLE").is_some(), "{off:?}");
}

#[test]
fn the_status_line_count_is_what_the_grid_gives_up() {
    // pytmux-575 — 줄 수만큼 캔버스 아래 몫이 늘고 준다(정본 `_content_size` 의 `- status.lines`).
    // 그 몫이 `report_size` 의 `footer_px` 이고, 격자가 바뀌면 그 크기가 서버에 보고된다.
    let (mut view, _tx, _sent) = harness();
    assert_eq!(view.footer_lines(), 2, "기본 = 상태줄 한 줄 + 메시지 줄");
    view.apply_set_line("status 3");
    assert_eq!(view.footer_lines(), 4);
    view.apply_set_line("status off");
    assert_eq!(view.footer_lines(), 1, "`off` 면 상태줄 몫이 없다");
    // pytmux-630 — 위(`status-position top`)에 선 상태줄은 탭바 위에 쌓이고 캔버스 자리표가
    // 이미 빼 준다: 아래 몫은 메시지 줄 하나뿐이다(몇 줄이든). 종전에는 바닥에 빈 줄 하나를
    // 더 버렸다. 정본은 이 조합에서 상태줄이 탭바를 덮는다 — 그 결함은 따르지 않는다.
    view.config.status_position = "top".to_owned();
    for n in ["1", "3", "5"] {
        view.apply_set_line(&format!("status {n}"));
        assert_eq!(view.footer_lines(), 1, "위 상태줄 {n} 줄이 아래 몫을 먹었다");
    }
    view.config.status_position = "bottom".to_owned();
    assert_eq!(view.footer_lines(), 6, "아래로 돌아오면 다시 N+1");
    // 런타임 값이라 설정 파일을 안 고친다(정본도 안 남긴다).
    assert!(
        !base::Config::path()
            .and_then(|p| std::fs::read_to_string(p).ok())
            .is_some_and(|t| t.lines().any(|l| l.starts_with("set status "))),
        "`set status` 가 설정 파일에 남았다"
    );
}

#[test]
fn mouse_debug_writes_one_canon_shaped_line_per_click() {
    // pytmux-575 관문 ③ — `set mouse-debug on` 뒤 클릭 하나가 로그 한 줄을 남긴다.
    let dir = std::env::temp_dir().join(format!("pytmux-gui-mouselog-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("default.sock.mouse.log");
    let _ = std::fs::remove_file(&path);
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.set_mouse_log_path_for_test(path.clone());
    view.handle_mouse_down((3, 2), false);
    assert!(!path.exists(), "꺼져 있는데 로그를 썼다");
    view.apply_set_line("mouse-debug on");
    view.handle_mouse_down((3, 2), false);
    let text = std::fs::read_to_string(&path).expect("로그가 없다");
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!(lines.len(), 1, "클릭 하나 = 한 줄: {text:?}");
    assert!(lines[0].ends_with(" down x=3 y=2 b=1 mode=normal "), "정본 `_log_mouse` 모양이 아니다: {text:?}");
    view.apply_set_line("mouse-log off");
    view.handle_mouse_down((3, 2), false);
    assert_eq!(std::fs::read_to_string(&path).unwrap().lines().count(), 1, "끈 뒤에도 썼다");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn the_disconnect_message_sits_below_the_status_bar_and_opens_the_notice_history() {
    // 사용자 요청(2026-07-30): 종전 자리는 **탭바 바로 밑**이었다 — 줄이 생기는 순간
    // 캔버스를 아래로 밀고 사라질 때 되밀어, 끊겼다 붙는 동안 화면이 출썩였다.
    // 프레임은 위에서 아래로 그려지므로 자리는 **순서로** 잰다(감시 배지 오라클과 같은 식).
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after_setup(vec![layout_one_pane(), screen], &[], |view| {
        view.ended = Some("서버가 닫았다".into())
    });
    let msg_at = painted.iter().position(|t| t.contains("연결 종료"));
    let canvas_at = piece_position(&painted, "HELLO-ORACLE");
    // 상태줄이 그려진 자리는 **날짜 run** 이 짚는다(`looks_like_a_date` 문서).
    let status_at = painted.iter().position(|t| looks_like_a_date(t));
    assert!(msg_at.is_some(), "끊김 메시지가 프레임에 없다: {painted:?}");
    assert!(
        painted_contains(&painted, "서버가 닫았다"),
        "사유가 프레임에 없다: {painted:?}"
    );
    assert!(canvas_at.is_some() && status_at.is_some(), "캔버스/상태줄이 없다: {painted:?}");
    assert!(
        msg_at > canvas_at,
        "메시지가 캔버스보다 먼저 그려졌다(=위쪽 자리 그대로다): {painted:?}"
    );
    assert!(
        msg_at > status_at,
        "메시지가 상태줄보다 먼저 그려졌다 — 자리는 상태줄 **아래**다: {painted:?}"
    );
}

#[test]
fn clicking_the_disconnect_message_opens_the_notice_history() {
    // 그 줄이 감싸는 클릭 대상이 실제로 알림 이력을 연다(자리는 위 오라클이 잰다).
    // 지나간 메시지는 이 한 줄에 남지 않으니, 눌러 본 사람이 이력에 닿아야 한다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.ended = Some("서버가 닫았다".into());
    view.chrome_click(base::chrome::ClickTarget::Badge(
        base::Badge::Notices,
    ));
    assert_eq!(
        view.screens.top(),
        Some(base::screens::Screen::Notices),
        "알림 이력이 안 열렸다"
    );
}

#[test]
fn the_head_line_names_the_socket_like_the_tui() {
    // 머리줄은 TUI 와 같은 배치(맨 위 한 줄) — 어느 서버에 붙었는지가 화면에 있어야
    // 하고, 복사 결과가 붙는 자리이기도 하다(아래 요약 구역은 비면 안 그려진다).
    // ★ `pytmux-1` 이후 이 줄은 **이 창의 타이틀바**이기도 하다 — 그래도 적히는 글자는
    //   그대로다(제보가 자리를 옮겼지 이름을 바꾸지 않았다).
    let painted = painted_after(vec![], &[]);
    assert!(
        painted_contains(&painted, "pytmux-gui · "),
        "머리줄(소켓)이 프레임에 없다: {painted:?}"
    );
}

#[test]
fn the_head_line_carries_the_window_buttons_now() {
    // ★ `pytmux-1` — OS 타이틀바를 없앴으므로 창 버튼은 **이 줄에** 있어야 한다.
    //   ⛔ 없으면 사용자는 마우스로 창을 닫을 자리를 잃는다(장식이 없는 창이다).
    //   맥만 예외이고 그 이유는 `titlebar` 모듈 머리말의 표에 있다 — 신호등이 OS 것이다.
    let painted = painted_after(vec![], &[]);
    if crate::titlebar::BUTTONS.is_empty() {
        // 맥 — 우리가 그리면 신호등과 합쳐 여섯 개가 된다. 대신 **그 자리를 비웠나**를
        // 양성으로 잰다(부정 단언만 두면 머리줄이 통째로 안 그려져도 통과한다).
        assert!(
            crate::titlebar::reserved_width_for(0) >= crate::titlebar::MAC_LIGHTS_W,
            "신호등 자리를 안 비우면 제목과 겹친다"
        );
        assert!(painted_contains(&painted, "pytmux-gui · "));
    } else {
        for button in crate::titlebar::BUTTONS {
            assert!(
                painted_contains(&painted, button.glyph()),
                "창 버튼 {}이 머리줄에 없다: {painted:?}",
                button.glyph()
            );
        }
    }
}

#[test]
fn the_title_row_sits_above_everything_else() {
    // 타이틀바는 **창 맨 위 한 줄**이다 — 그 자리라야 상류가 "위에서 띠 높이 안"으로
    // 판정하는 창 끌기·더블클릭 최대화가 이 줄에 걸린다(`titlebar` 모듈 머리말).
    // ⚠ 시험 글꼴은 글자 폭이 0이라 가로는 못 잰다 — 세로만 잰다.
    let boxes = painted_boxes(three_tabs(), &[]);
    let head = painted_y(&boxes, "pytmux-gui · ").expect("머리줄이 안 그려졌다");
    let tab = painted_y(&boxes, "하나").expect("탭바가 안 그려졌다");
    assert!(
        head < tab,
        "머리줄이 탭바보다 아래에 있다 — 타이틀바가 아니다: {boxes:?}"
    );
    // 그리고 창 꼭대기에 붙어 있다: 이 줄 위에는 아무 글자도 없다.
    let above = boxes.iter().filter(|(_, y)| *y < head).count();
    assert_eq!(above, 0, "머리줄 위에 그려진 글자가 있다: {boxes:?}");
}

/// 그 자리의 왼쪽 누름을 이 뷰가 **먹었다고 하나**.
///
/// ★ 이 한 값이 곧 "창이 끌리나"다. 상류(winit `event_loop` · 맥 `host_view.m`)는
/// **앱이 안 먹은** 누름만 창 끌기·더블클릭 최대화로 돌리기 때문이다. 그래서 자리를
/// 재는 것이 아니라 **`handled` 를 잰다** — 화면에는 아무 차이가 없는 축이라, 이 오라클이
/// 없으면 `PropagateToParent` 한 줄을 지워도 프레임은 그대로고 아무도 안 운다
/// (이 크레이트가 이미 두 번 밟은 "배선이 통째로 빠짐"의 자리다).
fn mouse_down_handled_at(y: f32, messages: Vec<ServerMessage>) -> bool {
    mouse_down_handled_xy(WIN_W / 2., y, messages)
}

/// 헤드리스 창의 크기 — 아래 오라클들이 **같은 값을 본다**(x 를 오른쪽 끝에서 재려면 필요하다).
const WIN_W: f32 = 800.;
const WIN_H: f32 = 600.;

/// ☠ **종전에는 x 를 한 번도 안 쟀다** — `mouse_down_handled_at` 이 x 를 창 가운데(400)로
/// 박아 두고 y 만 움직였다. 그래서 **머리줄의 오른쪽 끝**(우리가 그린 창 버튼 셋이 앉는 자리)이
/// 이 크레이트에서 한 번도 측정되지 않았다.
///
/// ⚠ 그 구멍은 맥에서는 안 보인다 — `titlebar::BUTTONS` 가 맥에서 **빈 배열**이라 그 상자에서는
/// 잴 것 자체가 없다(그 상수의 주석이 같은 이유로 `reserved_width_for` 를 인자받게 만들었다).
/// ⇒ pytmux/pytmux-155(Windows 에서 창이 안 끌린다)를 맥에서 조사한 회차가 「머리줄 누름을
/// 안 먹는다」를 x=400 하나로 재고 넘어간 자리가 정확히 여기다.
fn mouse_down_handled_xy(x: f32, y: f32, messages: Vec<ServerMessage>) -> bool {
    mouse_down_handled_in(x, y, (WIN_W, WIN_H), 1., messages)
}

/// `mouse_down_handled_xy` 와 같은 것을 **창 크기와 배율까지 인자로** 받아 잰다.
///
/// ☠ **종전에는 그 둘이 박혀 있었다** — 800x600 · 배율 1.0 한 점. 그런데 이 값을 실제로
/// 쓰는 판정(`cell_from_event` → `cell_at`)은 **그 프레임의 캔버스 자리표**를 읽어 셀을
/// 되짚는다. 곧 「머리줄 누름을 안 먹는다」는 성질이 **창 기하에 걸려 있는데** 그 축을
/// 한 번도 안 쟀다. pytmux/pytmux-365 가 후보 ②로 세운 것이 정확히 그 축이다
/// (「왕복 뒤 캔버스 기하가 낡으면 머리줄 좌표가 셀로 되짚힌다」).
///
/// ⚠ 배율(`build_scene` 의 셋째 인자)은 **장치 배율**이고 머리줄 띠를 정하는
/// `config.font_scale` 과 다른 값이다 — 둘 다 움직여야 판이 덮인다.
fn mouse_down_handled_in(
    x: f32,
    y: f32,
    win: (f32, f32),
    scale: f32,
    messages: Vec<ServerMessage>,
) -> bool {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::{Event, ModifiersState};
    warpui::App::test((), move |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in messages {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let _ = presenter.build_scene(vec2f(win.0, win.1), scale, None, ctx);
            presenter
                .dispatch_event(
                    Event::LeftMouseDown {
                        position: vec2f(x, y),
                        modifiers: ModifiersState::default(),
                        click_count: 1,
                        is_first_mouse: false,
                    },
                    ctx,
                )
                .handled
        })
    })
}

#[test]
fn the_titlebar_band_is_re_asserted_from_what_the_window_reports() {
    // 제보(pytmux-365): 전체 화면에 갔다 돌아오면 머리줄을 끌어도 창이 안 움직인다.
    // 그 이슈가 후보 ①로 세운 자리가 여기다 — 종전 `refresh_titlebar_band` 는
    // **우리가 마지막으로 말한 값**을 기억해 그 값이 바뀔 때만 창을 두드렸다:
    //
    //     if self.titlebar_band == Some(band) { return; }   // ← 창이 «잊었을» 때를 못 본다
    //
    // 곧 창이 그 값을 잊는 경로가 하나라도 있으면 그 뒤로 **영영 다시 안 말한다**.
    // 가정을 관측으로 바꿨는지 잰다.
    let body = source_after("fn refresh_titlebar_band(", 1400);
    assert!(
        body.contains("window.titlebar_height()"),
        "창에게 안 물어본다 — 「한 번 말하면 안 잊는다」를 다시 가정하고 있다: {body}"
    );
    assert!(
        !body.contains("if self.titlebar_band == Some(band)"),
        "우리 기억만 보고 일찍 돌아간다 — 창이 잊으면 영영 안 말한다: {body}"
    );
    // ⛔ 그리고 **인형이 그 값을 버리면** 이 축을 영영 못 잰다. 종전 테스트 창은
    //    `fn set_titlebar_height(&self, _height: f64) {}` 였다 — 말한 것이 어디에도
    //    안 남으니 물어볼 자리가 없었고, 그래서 이 결함이 기계 검증 밖에 있었다.
    let doll = std::fs::read_to_string(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../warpui_core/src/platform/test/delegate.rs"
    ))
    .expect("테스트 창 소스를 못 읽었다");
    assert!(
        doll.contains("self.titlebar_height.set(height)"),
        "테스트 창이 띠를 다시 버린다 — 이 축이 기계 검증 밖으로 나간다"
    );
}

#[test]
fn a_press_on_the_title_row_is_left_for_the_window_to_drag() {
    // ⛔ 이 크레이트의 루트 `EventHandler` 는 **모든** 왼쪽 누름을 삼키고 있었다. 그대로
    //    두면 머리줄을 아무리 그려도 창은 한 픽셀도 안 움직인다 — 상류의 창 끌기 갈래에
    //    영영 안 닿기 때문이다(`titlebar` 모듈 머리말).
    let band = crate::titlebar::band_height(1.);
    assert!(
        !mouse_down_handled_at(band / 2., vec![]),
        "머리줄 누름을 뷰가 먹었다 — 창이 안 끌린다"
    );
    // 그 아래는 종전대로 우리 것이다. 양성 짝이 없으면 "전부 안 먹는다"로 고쳐도 통과한다
    // (그러면 판 클릭·선택이 통째로 죽는다).
    assert!(
        mouse_down_handled_at(band + 40., vec![layout_one_pane()]),
        "캔버스 누름까지 창에게 넘겼다 — 판 클릭·드래그 선택이 죽는다"
    );
}

/// 머리줄을 **x 로 훑는다** — 끌 수 있는 자리와 창 버튼 자리를 갈라 잰다 (pytmux/pytmux-155).
///
/// ☠ 위 시험은 x=400 **한 점**만 잰다. 그래서 「머리줄이 안 끌린다」의 두 갈래
/// ⑴ 띠 전체를 우리가 먹는다 ⑵ 버튼 자리만 먹는다(설계대로) 를 **구별하지 못한다.**
/// 이 시험이 그 둘을 가른다.
///
/// ⚠ **갈래가 OS 마다 다르고, 이 시험은 도는 상자의 갈래만 잰다** — 맥은
/// `titlebar::BUTTONS` 가 비어 있어 버튼 자리가 없고, Windows·Linux 는 오른쪽 끝에 셋이 앉는다.
/// 그래서 단언을 `BUTTONS.is_empty()` 로 갈라 적는다(상수를 읽되 **그 갈래에서만** 단언한다).
#[test]
fn the_titlebar_is_draggable_across_its_width_except_on_our_window_buttons() {
    let band = crate::titlebar::band_height(1.);
    let y = band / 2.;
    let lane = crate::titlebar::reserved_width_for(crate::titlebar::BUTTONS.len());

    // ⑴ **왼쪽 여백과 가운데 제목은 창의 것이다.** 여기가 참이면 창이 한 픽셀도 안 움직인다.
    for x in [2., 20., WIN_W / 4., WIN_W / 2., WIN_W - lane - 4.] {
        assert!(
            !mouse_down_handled_xy(x, y, vec![]),
            "머리줄 x={x} 누름을 뷰가 먹었다 — 그 자리에서 창이 안 끌린다 (버튼 자리 폭 {lane})"
        );
    }

    // ⑵ **창 버튼 자리는 우리 것이다** — 먹어야 그 자리가 드래그 영역에서 빠진다
    //    (`render_titlebar` 의 ★: `on_click` 이라야 하는 이유가 그것이다).
    if !crate::titlebar::BUTTONS.is_empty() {
        let mid_of_last_slot = WIN_W - crate::titlebar::SLOT_W / 2.;
        assert!(
            mouse_down_handled_xy(mid_of_last_slot, y, vec![]),
            "창 버튼(닫기) 자리의 누름을 뷰가 안 먹었다 — 누르면 창이 끌리고 버튼은 안 먹힌다"
        );
    }
}

/// 머리줄이 **창 기하가 움직여도** 계속 창의 것인가 — pytmux/pytmux-365 후보 ②.
///
/// ☠ 위 두 시험은 800x600 · 배율 1.0 **한 판**만 재고, x 훑기는 **패널 없이**(`vec![]`) 돈다.
/// 그런데 머리줄 누름을 삼킬 수 있는 유일한 자는 `cell_from_event` 이고, 그것은 **패널이
/// 있을 때만** 그리는 캔버스 자리표를 읽는다. 곧 「삼킬 수 있는 판」이 그 훑기에 한 번도
/// 안 들어와 있었다.
///
/// 이 시험이 재는 것: **창 크기 · 장치 배율 · 캔버스 유무**를 곱해 머리줄 띠 안을 훑고,
/// 그 전부에서 뷰가 누름을 **안 먹는지** 본다. 하나라도 먹으면 그 판에서 창이 안 끌린다.
///
/// ⚠ 실기 재현(마우스로 실제로 끌기)을 대신하지 않는다 — 이것은 「그럴 수 있는 판」을
/// 좁히는 자다. 실기는 Windows 상자 + 사람 손이 필요하다(그 이슈의 벽).
#[test]
fn the_titlebar_stays_the_windows_across_sizes_scales_and_canvas() {
    let band = crate::titlebar::band_height(1.);
    let lane = crate::titlebar::reserved_width_for(crate::titlebar::BUTTONS.len());

    // 창 크기: 작은 판 · 기본 판 · 전체화면만 한 판(이 상자 2560x1440 · 맥 레티나 판).
    let sizes = [(640., 400.), (WIN_W, WIN_H), (2560., 1392.), (3024., 1890.)];
    // 장치 배율: 1.0 · 1.25 · 1.5(이 Windows 상자) · 2.0(레티나).
    let scales = [1., 1.25, 1.5, 2.];

    for (w, h) in sizes {
        for scale in scales {
            for canvas in [false, true] {
                let msgs = if canvas { vec![layout_one_pane()] } else { vec![] };
                // 띠 안을 위·가운데·아래로 훑는다. 아래 끝(band - 1)이 제일 위험하다 —
                // 캔버스 원점이 한 픽셀이라도 올라오면 그 줄부터 셀로 되짚힌다.
                for y in [1., band / 2., band - 1.] {
                    for x in [2., 20., w / 4., w / 2., w - lane - 4.] {
                        assert!(
                            !mouse_down_handled_in(x, y, (w, h), scale, msgs.clone()),
                            "머리줄 누름을 뷰가 먹었다 — 그 판에서 창이 안 끌린다 (창 {w}x{h} · 배율 {scale} · 캔버스 {canvas} · x {x} · y {y} · 띠 {band})"
                        );
                    }
                }
            }
        }
    }

    // 양성 짝 — 띠 아래는 캔버스가 있을 때 우리 것이어야 한다. 없으면 위 단언은
    // "전부 안 먹는다"로 고쳐도 통과한다(판 클릭이 통째로 죽은 채로).
    for (w, h) in sizes {
        assert!(
            mouse_down_handled_in(w / 2., band + 40., (w, h), 1.5, vec![layout_one_pane()]),
            "캔버스 누름까지 창에게 넘겼다 — 그 판에서 판 클릭·드래그 선택이 죽는다 (창 {w}x{h})"
        );
    }
}

#[test]
fn each_window_button_does_its_own_thing() {
    // ★ 셋이 같은 일을 하거나 하나가 아무 일도 안 하는 회귀는 **화면으로 안 보인다** —
    //   눌러 봐야 알고, 그건 라이브뿐이다. 그래서 뜻을 창 없는 판에서 잰다.
    use crate::titlebar::Button;

    let (mut view, _tx, _sent) = harness();
    assert!(!view.press_window_button(Button::Minimize));
    assert_eq!(view.window_op_for_test(), Some(Button::Minimize));
    assert!(!view.quit_requested(), "최소화가 종료로 샜다");

    let (mut view, _tx, _sent) = harness();
    view.press_window_button(Button::Maximize);
    assert_eq!(view.window_op_for_test(), Some(Button::Maximize));
    assert!(!view.quit_requested(), "최대화가 종료로 샜다");

    // 닫기(×)는 창 조작 표식으로 가서 꼬리의 다중 창 판정(`multi_window::close_from_view`)을
    // 지난다(pytmux-794 S2) — 마지막 창이면 거기서 `quit_now`, 다른 창이 남았으면 이 창만 닫는다.
    // `quit_requested` 로 접으면 창이 둘일 때 × 하나로 **둘 다** 사라진다.
    let (mut view, _tx, _sent) = harness();
    view.press_window_button(Button::Close);
    assert_eq!(view.window_op_for_test(), Some(Button::Close), "× 가 다중 창 판정 길로 안 갔다");
    assert!(
        !view.quit_requested(),
        "× 가 창 수를 안 보는 종료 길을 함께 탔다(두 길을 다 타면 다른 창까지 끝난다)"
    );
}

#[test]
fn the_quick_window_close_button_hides_instead_of_quitting() {
    // pytmux-790: 퀵 창의 × 는 숨김이다 — 창 조작 표식으로 가고, 꼬리
    // (`quick_window::close_requested`)가 Alt+F4 와 같은 판정으로 숨긴다.
    // 뮤테이션: `press_window_button` 의 `if !self.close_hides` 가드를 지우면 떨어진다.
    use crate::titlebar::Button;

    let (view, _tx, _sent) = harness();
    let mut view = view.with_close_hides();
    view.press_window_button(Button::Close);
    assert!(!view.quit_requested(), "퀵 창의 × 가 프로세스를 끝내는 길로 샜다");
    assert_eq!(view.window_op_for_test(), Some(Button::Close), "× 가 숨김 길로 안 갔다");

    // 대조군: 보통 창의 × 도 같은 표식으로 가지만 꼬리에서 **다중 창 판정**을 지난다
    // (pytmux-794 S2 — 창이 하나면 거기서 종전대로 `quit_now` · pytmux-163). 갈래는 꼬리의
    // `close_hides` 하나이고, 그 원문은 `quick_window` 시험(`the_drawn_close_button_reaches_this_module`)
    // 이 잰다.
    let (mut view, _tx, _sent) = harness();
    view.press_window_button(Button::Close);
    assert_eq!(view.window_op_for_test(), Some(Button::Close));
    assert!(!view.quit_requested());
}

/// pytmux-794 S2 — 다중 창의 새 창은 붙자마자(hello 직후) **같은 세션의 새 탭**을 연다(사용자
/// 결정). 키로 여는 새 탭과 같은 명령(`new_window`)이고, 한 번만 간다(재접속의 hello 는 안 연다).
/// 대조군: 첫 창(`with_new_tab` 없음)은 서버의 지금 탭에 붙기만 한다.
/// 뮤테이션: `send_deferred_hello` 의 `apply_action(Action::NewTab)` 호출을 지우면 떨어진다.
#[test]
fn a_new_window_opens_a_new_tab_right_after_its_hello() {
    let new_tabs = |sent: &[Outgoing]| {
        sent.iter()
            .filter(|o| matches!(o, Outgoing::Command(Command::NewWindow { .. })))
            .count()
    };

    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0)).with_new_tab();
    view.pump_headless();
    assert_eq!(new_tabs(&sent.lock().unwrap()), 0, "hello 전에 새 탭을 보냈다 — 서버는 아직 이 클라를 모른다");
    view.report_grid(100, 30);
    view.pump_headless();
    {
        let sent = sent.lock().unwrap();
        assert!(matches!(sent.first(), Some(Outgoing::Hello(_))), "첫 프레임이 hello 가 아니다: {sent:?}");
        assert_eq!(new_tabs(&sent), 1, "새 창이 새 탭을 안 열었다: {sent:?}");
        let hello_at = sent.iter().position(|o| matches!(o, Outgoing::Hello(_))).unwrap();
        let tab_at = sent
            .iter()
            .position(|o| matches!(o, Outgoing::Command(Command::NewWindow { .. })))
            .unwrap();
        assert!(hello_at < tab_at, "새 탭이 hello 보다 먼저 나갔다: {sent:?}");
    }
    // 한 번뿐이다 — 격자가 다시 바뀌어도(리사이즈) 새 탭을 또 열지 않는다.
    view.report_grid(120, 40);
    view.pump_headless();
    assert_eq!(new_tabs(&sent.lock().unwrap()), 1, "새 탭이 두 번 열렸다");

    // 대조군: 첫 창은 지금 탭에 붙기만 한다.
    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.report_grid(100, 30);
    view.pump_headless();
    let sent = sent.lock().unwrap();
    assert!(matches!(sent.first(), Some(Outgoing::Hello(_))));
    assert_eq!(new_tabs(&sent), 0, "첫 창이 새 탭을 열었다: {sent:?}");
}

#[test]
fn the_tab_chrome_and_status_line_are_painted() {
    let painted = painted_after(three_tabs(), &[]);
    // 네이티브 탭바(N1): `[+]`·`[x]` 가 + 버튼과 활성 탭 안 × 로 바뀌었다.
    for needle in ["하나", "둘", "셋", "+", "×"] {
        assert!(painted_contains(&painted, needle), "{needle} 가 탭바에 없다: {painted:?}");
    }
    // ★ §10-21ⓑ — `서버`·`시계`·`달력` 배지는 **없어야 한다**(오른쪽 글자와 중복이라는
    //   제보). 부정 단언만 두면 상태줄이 통째로 안 그려져도 통과하므로, **그 동작이 옮겨
    //   간 자리**를 함께 양성으로 잰다.
    for gone in ["서버", "시계", "달력"] {
        assert!(
            !painted_contains(&painted, gone),
            "{gone} 배지가 아직 상태줄에 있다(ⓑ): {painted:?}"
        );
    }
    // 오른쪽 구간 셋이 그 동작을 갖는다(ⓑ2 로 라이브 확인) — 시각·날짜는 형식 문자열이
    // 만든다. `%H:%M` 은 시각이라 글자를 못 박으므로 `:` 를 낀 구간이 있는지로 본다.
    assert!(
        painted.iter().any(|t| t.contains("2026-")),
        "오른쪽 날짜 구간(달력 입구)이 없다: {painted:?}"
    );
    assert!(
        painted.iter().any(|t| t.len() == 5 && t.contains(':')),
        "오른쪽 시각 구간(시계 입구)이 없다: {painted:?}"
    );
}

// ── ⓑ2 — 안 먹는 것을 눌리는 것처럼 그리지 않는다 ────────────────────────────
//
// 제보는 "hover 효과만 나고 눌러도 아무 일이 없다"였고, 라이브에서 그 증상을 **정확히**
// 만드는 것은 `set mouse off` 였다(기능 자체는 멀쩡하다 — 제보자가 쓴 릴리스 이진에서도
// 시계·달력이 떴다). 즉 결함은 클릭이 아니라 **강조**다.

#[test]
fn nothing_is_highlighted_when_the_mouse_is_off() {
    // 진리표 넷 — **양성이 먼저**다(마우스가 켜져 있고 그 자리에 있으면 강조가 뜬다).
    // 그것이 없으면 아래 부정 단언은 "늘 false" 로도 통과한다.
    assert!(SessionView::hover_shown(true, true), "켜져 있으면 강조가 떠야 한다");
    assert!(
        !SessionView::hover_shown(false, true),
        "마우스를 껐는데 강조가 뜬다 — 눌러도 아무 일이 없는 것을 눌리는 것처럼 그린다(ⓑ2)"
    );
    assert!(!SessionView::hover_shown(true, false));
    assert!(!SessionView::hover_shown(false, false));
}

#[test]
fn the_click_and_the_highlight_agree_about_the_mouse_setting() {
    // 배선 확인 — 판정을 순수 함수로 빼도 **부르는 자리가 빠지면** 뜻이 없다.
    // 클릭이 거절되는 그 설정에서 강조도 함께 죽는지 본다(둘이 갈리면 그것이 ⓑ2 다).
    let (mut view, _tx, _sent) = harness();
    view.config.mouse = false;
    assert!(!view.chrome_hovered(0));
    assert!(!view.panel_hovered(0));
    assert!(
        !view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Clock)),
        "마우스를 끈 판에서 크롬 클릭이 먹었다"
    );
}

#[test]
fn the_popup_box_is_painted_over_the_canvas() {
    let popup: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "sh"}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8, "title": "ORACLE-POP"}
    }))
    .unwrap();
    let painted = painted_after(vec![popup], &[]);
    assert!(
        painted_contains(&painted, "ORACLE-POP"),
        "팝업 제목이 프레임에 없다: {painted:?}"
    );
}

#[test]
fn a_screen_floats_over_the_canvas_in_the_frame() {
    // N2: 화면(팔레트)은 캔버스를 **대체하지 않고 위에 뜬다** — 캔버스·제목·힌트·목록이
    // 한 프레임에 같이 있고, 판(제목)이 캔버스보다 **나중에**(=위에) 그려져야 한다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(
        vec![layout_one_pane(), screen],
        &[(Key::Char('b'), Mods::CTRL), (Key::Char(':'), Mods::NONE)],
    );
    let canvas_at = piece_position(&painted, "HELLO-ORACLE");
    let title_at = painted.iter().position(|t| t.contains("명령"));
    assert!(canvas_at.is_some(), "캔버스가 팝업 밑에서 사라졌다: {painted:?}");
    assert!(title_at.is_some(), "팔레트 제목이 없다: {painted:?}");
    assert!(
        title_at > canvas_at,
        "판이 캔버스보다 먼저 그려졌다(위아래가 뒤집혔다): {painted:?}"
    );
    // 내용도 판과 함께 떠야 한다 — 틀만 있고 목록 배선이 빠지는 결함을 잡는 양성 단언.
    assert!(
        painted_contains(&painted, "> _"),
        "팔레트 필터 줄이 없다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "split-window"),
        "팔레트 목록이 없다: {painted:?}"
    );
}

// ── 패널 테두리를 **실제 선**으로(2026-07-31 사용자 지시) ──────────────────────

/// 테두리 사각형 하나짜리 배치와, 그것을 합성한 캔버스.
fn framed_canvas() -> (proto::canvas::Canvas, proto::message::Layout) {
    use proto::canvas::Canvas;
    use proto::message::{Layout, PaneLayout};
    let mut canvas = Canvas::new(10, 5);
    canvas.draw_box(0, 0, 10, 5, CellStyle::default());
    // 패널 **안**에 앱이 그린 선문자 하나 — 이건 우리 크롬이 아니다.
    canvas.put_text(3, 2, "┌", CellStyle::default());
    let layout = Layout {
        cols: 10,
        rows: 5,
        panes: vec![PaneLayout {
            id: 1,
            x: 1,
            y: 1,
            w: 8,
            h: 3,
            boxrect: Some([0, 0, 10, 5]),
            ..Default::default()
        }],
        active: 1,
        ..Default::default()
    };
    (canvas, layout)
}

#[test]
fn the_pane_frame_becomes_real_line_segments() {
    // 양성 오라클: 네 모서리가 **뻗는 방향까지** 옳아야 한다. 비트를 잘못 옮기면 모서리가
    // 바깥으로 삐져나가거나 안쪽이 뚫려 보인다 — 눈으로는 한참 봐야 보이는 종류다.
    let (canvas, layout) = framed_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    let at = |x: u16, y: u16| segs.iter().find(|s| s.x == x && s.y == y).map(|s| s.bits);
    assert_eq!(at(0, 0), Some(0b0101), "┌ 는 아래·오른쪽으로만 뻗는다");
    assert_eq!(at(9, 0), Some(0b0110), "┐ 는 아래·왼쪽");
    assert_eq!(at(0, 4), Some(0b1001), "└ 는 위·오른쪽");
    assert_eq!(at(9, 4), Some(0b1010), "┘ 는 위·왼쪽");
    assert_eq!(at(5, 0), Some(0b0011), "위 변은 좌우로");
    assert_eq!(at(0, 2), Some(0b1100), "왼 변은 상하로");
}

#[test]
fn the_pane_frame_is_not_drawn_over_a_popup() {
    // pytmux-664: 팝업은 맨 위 층이다. 뒤 패널의 테두리 자리라도 팝업 상자 안이면 선으로
    // 안 바꾼다 — 바꾸면 팝업 위로 분할선·테두리가 지나가고 만나는 자리에 `+` 가 선다.
    //
    // pytmux-938 뒤로 팝업 **고리**는 팝업 자신의 선(팝업 색)으로 그린다 — 그래서 상자 안에
    // 있는 선은 «고리 위 · 팝업 색» 뿐이어야 한다. 캔버스에는 세션이 하는 그대로 팝업 상자를
    // 덮어 그린다(`draw_box_over`).
    let (mut canvas, mut layout) = framed_canvas();
    let pane_color = colors(&CellStyle::default()).0;
    let before = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    assert!(
        before.iter().any(|s| s.x == 5 && s.y == 0 && s.color == pane_color),
        "대조군: 위 변이 패널 선이어야 한다"
    );
    let popup_style = CellStyle {
        fg: Some(proto::style::Color::Named(proto::style::NamedColor::BrightCyan)),
        ..Default::default()
    };
    let popup_color = colors(&popup_style).0;
    assert_ne!(popup_color, pane_color, "시험 판이 틀렸다 — 두 색이 같으면 가를 수 없다");
    canvas.draw_box_over(3, 0, 5, 3, popup_style);
    layout.popup = Some(proto::message::PopupLayout {
        id: 99, x: 3, y: 0, w: 5, h: 3, ..Default::default()
    });
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    let inside: Vec<_> =
        segs.iter().filter(|s| (3..8).contains(&s.x) && (0..3).contains(&s.y)).collect();
    let at: Vec<(u16, u16)> = inside.iter().map(|s| (s.x, s.y)).collect();
    assert!(
        inside.iter().all(|s| s.color == popup_color),
        "팝업 상자 안에 뒤 패널의 선이 지나간다: {at:?}"
    );
    assert!(
        !inside.iter().any(|s| (4..7).contains(&s.x) && s.y == 1),
        "팝업 상자 내용 칸을 선으로 그렸다: {at:?}"
    );
    assert!(segs.iter().any(|s| s.x == 0 && s.y == 0), "팝업 밖 테두리까지 지웠다");
}

/// pytmux-938(맥 실측 · 664 코멘트 251169): 팝업 세로 변이 **칸마다 끊긴 점선**으로 보였다 —
/// 패널 테두리는 픽셀 선분으로 그리는데 팝업 테두리만 폰트 글리프 `│` 로 남아, 그 글리프가
/// 줄 높이를 다 못 채웠다. 진짜 프레임(서버 배치 → 합성 캔버스 → 그리는 자리가 쓰는
/// `live_frame_segments`·`frame_cells`)으로 잰다: 팝업 왼·오른 변의 **모든 칸**이 위아래로
/// 뻗는 선분이고(→ `seg_rects` 가 칸 꼭대기부터 바닥까지 이어 그린다) 그 칸의 글리프는
/// 비운다(선과 글자가 겹치지 않는다).
#[test]
fn the_popup_side_borders_are_continuous_lines_not_glyphs() {
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 30, "rows": 12, "active": 1,
        "panes": [
            {"id": 1, "x": 1, "y": 1, "w": 28, "h": 4, "box": [0, 0, 30, 6], "active": true},
            {"id": 2, "x": 1, "y": 6, "w": 28, "h": 5, "box": [0, 5, 30, 7], "active": false}
        ],
        // 위·아래 분할선(y=5)을 가로지르는 팝업 — 실측 판과 같은 모양이다.
        "popup": {"id": 99, "x": 6, "y": 2, "w": 16, "h": 7,
                  "cx": 7, "cy": 3, "cw": 14, "ch": 5, "title": "sleep 300"}
    }))
    .unwrap();
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    let segs = view.live_frame_segments(&canvas, base::tint::BorderTint::Local);
    let frame = SessionView::frame_cells(&segs);
    // 위·아래 비트(`canvas::box_bits('│')`).
    let up_down: u8 = 0b1100;
    let popup_color = canvas.cell(6, 4).map(|c| colors(&c.style).0).expect("팝업 왼 변 칸");
    for x in [6u16, 21] {
        for y in 3u16..8 {
            let seg = segs.iter().find(|s| s.x == x && s.y == y).map(|s| (s.bits, s.color));
            assert!(
                seg.is_some_and(|(bits, color)| bits & up_down == up_down && color == popup_color),
                "팝업 세로 변 ({x},{y}) 이 위아래로 이어지는 팝업 색 선분이 아니다: {seg:?}\n{}",
                canvas.text()
            );
            assert!(frame.contains(&(x, y)), "({x},{y}) 글리프를 안 비웠다 — 선과 `│` 가 겹친다");
        }
    }
    // 모서리도 선이다 — 세로 변이 모서리에서 끊기지 않는다.
    for (x, y) in [(6u16, 2u16), (21, 2), (6, 8), (21, 8)] {
        assert!(segs.iter().any(|s| s.x == x && s.y == y), "모서리 ({x},{y}) 가 선이 아니다");
    }
    // 분할선(y=5)과 만나는 칸은 `│` 그대로 — 팝업이 위 층이다(pytmux-664).
    let cross = segs.iter().find(|s| s.x == 6 && s.y == 5).expect("교차 칸");
    assert_eq!(cross.bits, up_down, "분할선과 만나는 칸이 합성됐다");
    // 제목 글자는 선이 아니다 — 글자로 남는다.
    let title_y = 2usize;
    let title_cells: Vec<u16> = (0..30u16)
        .filter(|&x| canvas.cell(x as usize, title_y).is_some_and(|c| c.ch.is_ascii_alphanumeric()))
        .collect();
    assert!(!title_cells.is_empty(), "제목이 안 그려졌다:\n{}", canvas.text());
    assert!(
        title_cells.iter().all(|x| !frame.contains(&(*x, title_y as u16))),
        "제목 글자 칸을 선으로 비웠다"
    );
}

/// 명령 줄(`esc :` → 글 → `Enter`)로 `line` 을 실행한다 — 사용자가 실제로 치는 길이다.
fn run_typed_line(view: &mut SessionView, line: &str) {
    let mut keys: Vec<(Key, Mods)> = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend(line.chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
        view.pump_headless();
    }
}

#[test]
fn display_popup_without_a_command_shows_usage_instead_of_asking() {
    // pytmux-664 ②: 정본은 인자 없는 `display-popup` 에 사용법을 **InfoScreen 모달**로 띄운다
    // (`clientcmd.py` · title="popup"). 종전 GUI 는 «비우면 셸» 이라고 묻다가(①) 알림 이력에만
    // 쌓았다(②) — 실기에서는 상태줄에 «Notices 1» 만 떴다. 액션을 직접 부르지 않고 **치는 길**로
    // 잰다: 종전 시험은 `apply_action_for_test` 라 명령 줄 경로를 안 거쳤다.
    // 두 입구 — 명령이 없는 줄(액션 갈래)과 `-w` 만 있는 줄(대답 읽기의 Usage 갈래).
    for line in ["display-popup", "display-popup -w 40"] {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        sent.lock().unwrap().clear();
        run_typed_line(&mut view, line);
        assert_eq!(view.screens.top(), Some(Screen::ShellOutput), "{line}: 사용법 판이 안 섰다");
        assert_eq!(
            view.screens.panel_title(Screen::ShellOutput, 0),
            "popup",
            "{line}: 정본 제목(title=\"popup\")이 아니다"
        );
        assert_eq!(
            view.state.shell_output(),
            ["display-popup [-w N] [-h N] <command>", "display-popup -C   (close)"],
            "{line}: 정본 두 줄이 아니다"
        );
        assert!(
            !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(_))),
            "{line}: 명령이 나갔다"
        );
        // 읽는 판의 손 — 아무 키나 닫는다(정본 InfoScreen).
        view.handle_key(Key::Char('q'), Mods::NONE);
        view.pump_headless();
        assert!(view.screens.top().is_none(), "{line}: 아무 키로 안 닫혔다");
    }
    // 셸 결과로 다시 열면 제목이 «셸 결과» 로 돌아온다 — 지난 안내 제목이 남으면 안 된다.
    let mut screens = base::screens::Screens::new();
    screens.open_output_titled("popup");
    screens.close_top();
    screens.open(Screen::ShellOutput);
    assert_eq!(screens.panel_title(Screen::ShellOutput, 0), Screen::ShellOutput.title());
}

#[test]
fn a_box_character_inside_a_pane_is_left_alone() {
    // ★ 테두리를 네이티브로 그리는 것이지 **남의 화면을 고쳐 그리는 것이 아니다.**
    //   캔버스를 통째로 훑으면 패널 안 앱(`htop` 등)이 그린 선문자까지 선으로 바뀐다.
    let (canvas, layout) = framed_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    assert!(
        !segs.iter().any(|s| s.x == 3 && s.y == 2),
        "패널 안의 선문자를 크롬으로 잡았다"
    );
}

#[test]
fn the_cells_we_draw_as_lines_are_exactly_the_cells_we_blank() {
    // 한쪽만 바뀌면 선이 두 겹으로 보이거나(글자가 남음) 테두리가 통째로 사라진다.
    let (canvas, layout) = framed_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    let cells = SessionView::frame_cells(&segs);
    assert!(!cells.is_empty(), "빈 목록은 통과가 아니라 고장이다");
    assert_eq!(cells.len(), segs.len());
    for seg in &segs {
        assert!(cells.contains(&(seg.x, seg.y)), "({},{}) 가 비우는 목록에 없다", seg.x, seg.y);
    }
}

#[test]
fn a_divider_cell_is_left_to_the_splitter_bar() {
    // 경계 칸에 선까지 그리면 잡는 자리가 두 겹으로 보인다 — 바가 자기 그림을 그린다.
    use proto::message::Divider;
    let (canvas, mut layout) = framed_canvas();
    layout.dividers = vec![Divider {
        split_id: 7,
        orient: "lr".into(),
        x: 0,
        y: 2,
        w: 1,
        h: 1,
        ..Default::default()
    }];
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    assert!(
        !segs.iter().any(|s| s.x == 0 && s.y == 2),
        "스플리터 바가 있는 칸에 테두리 선까지 그렸다"
    );
}

/// 좌우로 쪼갠 배치 — 경계 열이 위·아래 테두리와 만나 `┬`·`┴` 를 만든다.
///
/// 서버가 주는 경계 사각형은 노드 rect **전체 높이**를 덮으므로 그 양 끝이 곧 이음새다.
fn split_canvas() -> (proto::canvas::Canvas, proto::message::Layout) {
    use proto::canvas::Canvas;
    use proto::message::{Divider, Layout, PaneLayout};
    let mut canvas = Canvas::new(10, 5);
    canvas.draw_box(0, 0, 5, 5, CellStyle::default());
    canvas.draw_box(4, 0, 6, 5, CellStyle::default());
    // 첫 패널이 **활성**이다 — 테두리 색이 두 단인 것을 재려면 그 갈림이 있어야 한다.
    let pane = |id, x| PaneLayout {
        id,
        x: x + 1,
        y: 1,
        w: 3,
        h: 3,
        boxrect: Some([x, 0, if x == 0 { 5 } else { 6 }, 5]),
        active: id == 1,
        ..Default::default()
    };
    let layout = Layout {
        cols: 10,
        rows: 5,
        panes: vec![pane(1, 0), pane(2, 4)],
        dividers: vec![Divider {
            split_id: 7,
            orient: "lr".into(),
            x: 4,
            y: 0,
            w: 1,
            h: 5,
            ..Default::default()
        }],
        active: 1,
        ..Default::default()
    };
    (canvas, layout)
}

/// ★ §10-21ⓟ — **이음새는 테두리가 그린다.**
///
/// 이 칸까지 바에게 주면 가로 테두리가 거기서 끊긴 채 세로선만 지나가, 세로 스플리터가
/// 패널 위 테두리를 **넘어 위로 뻗은 것**처럼 보인다(제보의 스크린샷). 곧은 칸은 종전대로
/// 바의 것이다 — 그 자리에 선을 겹쳐 그리면 잡는 자리가 두 겹으로 보인다.
#[test]
fn the_junction_cells_of_a_divider_stay_with_the_frame() {
    let (canvas, layout) = split_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    let at = |x: u16, y: u16| segs.iter().find(|s| s.x == x && s.y == y).map(|s| s.bits);
    assert_eq!(at(4, 0), Some(0b0111), "┬ 는 좌·우·아래 — 가로 테두리가 이어져야 한다");
    assert_eq!(at(4, 4), Some(0b1011), "┴ 는 좌·우·위");
    // 그 사이의 곧은 칸은 종전대로 바의 것이다.
    assert_eq!(at(4, 2), None, "곧은 경계 칸까지 테두리가 그리면 선이 두 겹이다");
}

/// 그리고 바는 **그 칸을 건너뛴다** — 안 건너뛰면 방금 그린 이음새를 바탕색으로 덮는다.
///
/// 판정이 한 곳(`frame_cells`)이라 둘이 갈릴 수 없다는 것까지 여기서 잰다.
#[test]
fn the_bar_skips_the_cells_the_frame_owns() {
    let (canvas, layout) = split_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), base::tint::BorderTint::Local);
    let frame = SessionView::frame_cells(&segs);
    let divider = &layout.dividers[0];
    let bar = crate::splitter::Bar {
        vertical: true,
        x: divider.x,
        y: divider.y,
        w: divider.w,
        h: divider.h,
        active: false,
        tint: None,
        skip: frame
            .iter()
            .copied()
            .filter(|(fx, fy)| {
                *fx >= divider.x
                    && *fx < divider.x + divider.w
                    && *fy >= divider.y
                    && *fy < divider.y + divider.h
            })
            .collect(),
    };
    assert_eq!(bar.skip.len(), 2, "이음새 둘(┬·┴)을 못 찾았다: {:?}", bar.skip);
    // 위·아래 이음새를 뺀 **가운데 세 칸**만 한 구간으로 칠한다.
    assert_eq!(bar.runs(), vec![(1, 3)], "바가 이음새를 덮는다");
}

/// 이음새가 없으면(경계가 테두리에 안 닿는 배치) 종전처럼 **통짜 한 구간**이다 —
/// 구간으로 자른 것이 평상시 그림을 바꾸지 않았음을 못박는다.
#[test]
fn a_divider_without_junctions_is_still_painted_in_one_piece() {
    let bar = crate::splitter::Bar {
        vertical: true,
        x: 4,
        y: 0,
        w: 1,
        h: 5,
        active: false,
        tint: None,
        skip: Default::default(),
    };
    assert_eq!(bar.runs(), vec![(0, 5)]);
    // 가로 바는 x 축으로 센다(축을 헷갈리면 세로 바만 맞고 가로가 조용히 틀린다).
    let across = crate::splitter::Bar {
        vertical: false,
        x: 2,
        y: 3,
        w: 4,
        h: 1,
        active: false,
        tint: None,
        skip: [(3, 3)].into_iter().collect(),
    };
    assert_eq!(across.runs(), vec![(2, 1), (4, 2)]);
}

// ── 테두리가 **상태를 말한다**(§10-21ⓩ) ───────────────────────────────────────

/// ★ 원격 탭이면 테두리도 분홍이다 — 탭 라벨만 분홍이고 테두리는 파랗던 자리다.
///
/// 그리고 **활성/비활성이 두 단**이라야 원격 탭 안에서 어느 패널이 키를 받는지가 남는다.
#[test]
fn a_remote_tab_paints_the_frame_pink_in_two_shades() {
    use base::tint::BorderTint;
    let (canvas, layout) = split_canvas();
    // `split_canvas` 의 첫 패널이 활성이다(id 1 · layout.active = 1).
    let segs = SessionView::frame_segments(&canvas, Some(&layout), BorderTint::Remote);
    let at = |x: u16, y: u16| segs.iter().find(|s| s.x == x && s.y == y).map(|s| s.color);
    assert_eq!(at(0, 2), Some(REMOTE_PINK), "활성 패널 왼 변이 밝은 분홍이 아니다");
    assert_eq!(at(9, 2), Some(REMOTE_PINK_DIM), "비활성 패널 오른 변이 어두운 분홍이 아니다");
    // 두 색이 실제로 달라야 두 단인 뜻이 산다(같은 상수를 두 번 쓰면 오라클이 공허하다).
    assert_ne!(REMOTE_PINK, REMOTE_PINK_DIM);
}

/// degraded 는 **원격보다 먼저**이고 활성·비활성이 같은 빨강이다.
///
/// 그 순간 중요한 것은 "어느 패널이 활성인가"가 아니라 "끊기고 있다"는 사실이다.
#[test]
fn a_degraded_link_paints_every_frame_red() {
    use base::tint::BorderTint;
    let (canvas, layout) = split_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), BorderTint::Degraded);
    assert!(!segs.is_empty(), "빈 목록은 통과가 아니라 고장이다");
    assert!(
        segs.iter().all(|s| s.color == theme::ERROR),
        "빨갛지 않은 칸이 있다: {:?}",
        segs.iter().find(|s| s.color != theme::ERROR).map(|s| (s.x, s.y))
    );
}

/// 평소에는 **캔버스 색을 그대로** 둔다 — 서버의 활성/비활성 판정이 그 색에 들어 있다.
#[test]
fn a_local_tab_leaves_the_canvas_colours_alone() {
    use base::tint::BorderTint;
    let (canvas, layout) = split_canvas();
    let segs = SessionView::frame_segments(&canvas, Some(&layout), BorderTint::Local);
    assert!(!segs.is_empty());
    assert!(
        segs.iter().all(|s| s.color != REMOTE_PINK && s.color != theme::ERROR),
        "평소인데 상태색을 칠했다"
    );
}

/// pytmux-635 — 명령 대상 패널은 `WARN`(정본 `flash_box` = theme warning)이고, 그 색은
/// 원격 분홍보다 **앞선다**(정본 `_draw_box` 의 갈래 차례). 대상 아닌 패널은 그대로다.
#[test]
fn the_command_target_frame_wins_over_the_remote_tint() {
    use base::tint::BorderTint;
    let (canvas, layout) = split_canvas();
    let segs = SessionView::frame_segments_lit(&canvas, Some(&layout), BorderTint::Remote, Some(1));
    let at = |x: u16, y: u16| segs.iter().find(|s| s.x == x && s.y == y).map(|s| s.color);
    assert_eq!(at(0, 2), Some(theme::WARN), "대상 패널 왼 변이 WARN 이 아니다");
    assert_eq!(at(9, 2), Some(REMOTE_PINK_DIM), "대상 아닌 패널까지 칠했다");
    // 대조군 — 대상이 없으면 종전 그림 그대로다.
    let plain = SessionView::frame_segments_lit(&canvas, Some(&layout), BorderTint::Remote, None);
    assert!(plain.iter().all(|s| s.color != theme::WARN), "대상 없이 WARN 이 섰다");
}

/// pytmux-635 — `:` 에 패널 대상 명령을 치는 동안만 활성 패널 테두리가 밝다(정본
/// `PromptScreen.on_input_changed` → `_set_cmd_target` · 닫히면 `on_unmount` 가 끈다).
/// 그리는 자리가 쓰는 함수(`live_frame_segments`)를 그대로 잰다.
#[test]
fn the_active_frame_lights_while_typing_a_pane_command() {
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 20, "rows": 6, "active": 2,
        "panes": [
            {"id": 1, "x": 1, "y": 1, "w": 8, "h": 4, "box": [0, 0, 10, 6], "active": false},
            {"id": 2, "x": 11, "y": 1, "w": 8, "h": 4, "box": [10, 0, 10, 6], "active": true}
        ]
    }))
    .unwrap();
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    let lit = |view: &SessionView| {
        let canvas = view.composite_for_paint().expect("캔버스가 없다");
        let segs = view.live_frame_segments(&canvas, base::tint::BorderTint::Local);
        assert!(!segs.is_empty(), "테두리 선이 하나도 없다 — 시험 판이 틀렸다");
        segs.iter().filter(|s| s.color == theme::WARN).map(|s| s.x).collect::<Vec<u16>>()
    };
    assert!(lit(&view).is_empty(), "팔레트도 안 열었는데 밝다");
    for (key, mods) in colon_typed("rename-pane") {
        view.handle_key(key, mods);
    }
    let on = lit(&view);
    assert!(!on.is_empty(), "rename-pane 을 치는데 대상 테두리가 안 밝다");
    assert!(on.iter().all(|x| *x >= 10), "활성(오른쪽) 패널 밖을 칠했다: {on:?}");
    // 대상 아닌 명령으로 바뀌면 꺼진다.
    for _ in 0.."rename-pane".len() {
        view.handle_key(Key::Backspace, Mods::NONE);
    }
    for c in "rename-tab".chars() {
        view.handle_key(Key::Char(c), Mods::NONE);
    }
    assert!(lit(&view).is_empty(), "rename-tab 인데 밝다");
    view.handle_key(Key::Escape, Mods::NONE);
    assert!(lit(&view).is_empty(), "팔레트를 닫았는데 밝다");
}

#[test]
fn without_a_layout_nothing_is_converted() {
    // 첫 프레임(배치 없음)에 크롬을 지어내면 없는 테두리가 잠깐 번쩍인다.
    let (canvas, _) = framed_canvas();
    assert!(SessionView::frame_segments(&canvas, None, base::tint::BorderTint::Local).is_empty());
}

// ── 탭 라벨이 «바뀌었다»를 색으로 말하나 (pytmux-376) ────────────────────────
//
// 제보: 같은 탭이 정본에서는 주황 글자인데 GUI 는 다른 탭과 같은 색이었다(첨부 2장).
// 글리프(`!`)는 이미 둘 다 그리고 있었으므로 **빠진 것은 색 하나**였다.

/// 시험용 탭 하나 — 필요한 칸만 세운다.
fn tab_for_colour(f: impl FnOnce(&mut proto::Tab)) -> proto::Tab {
    let mut t = proto::Tab {
        index: 1,
        name: "구현".into(),
        ..Default::default()
    };
    f(&mut t);
    t
}

/// WCAG 상대휘도 대비(pytmux-372 가 쓴 그 방법) — 1.0 ~ 21.0.
fn contrast_ratio(a: ColorU, b: ColorU) -> f32 {
    fn lum(c: ColorU) -> f32 {
        let ch = |v: u8| {
            let v = v as f32 / 255.;
            if v <= 0.03928 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) }
        };
        0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b)
    }
    let (x, y) = (lum(a), lum(b));
    let (hi, lo) = if x > y { (x, y) } else { (y, x) };
    (hi + 0.05) / (lo + 0.05)
}

/// ★ 비활성 탭에서 Claude 가 끝났으면 **글자가 주황**이다 — 정본 `done_st` 그대로.
#[test]
fn a_finished_claude_tab_says_so_in_amber() {
    let done = tab_for_colour(|t| t.claude_done = true);
    let plain = tab_for_colour(|_| {});
    assert_eq!(SessionView::tab_label_color(&done), CLAUDE_DONE_AMBER);
    // 대조군이 없으면 "전부 주황"도 통과한다 — 그러면 오라클이 공허하다.
    assert_eq!(SessionView::tab_label_color(&plain), palette::FG);
    assert_ne!(CLAUDE_DONE_AMBER, palette::FG, "알림색이 기본색과 같으면 알림이 아니다");
}

/// 활성 탭은 안 물들인다 — 정본도 `active` 갈래가 `claude_done` 보다 앞이다.
///
/// 지금 보고 있는 탭에 "바뀌었다"를 칠하면, 그 색이 뜻하는 «봐야 할 다른 탭»이 흐려진다.
#[test]
fn the_tab_you_are_looking_at_keeps_its_label_colour() {
    let t = tab_for_colour(|t| {
        t.active = true;
        t.claude_done = true;
    });
    assert_eq!(SessionView::tab_label_color(&t), palette::FG);
}

/// 원격이면서 Claude 가 끝난 탭은 **주황**이다(정본 갈래 순서: `claude_done` → `remote`).
///
/// 뒤집으면 원격 탭에서만 완료 알림이 조용해지고, 그 침묵은 눈으로 못 찾는다.
#[test]
fn a_finished_claude_beats_the_remote_pink() {
    let t = tab_for_colour(|t| {
        t.remote = true;
        t.claude_done = true;
    });
    assert_eq!(SessionView::tab_label_color(&t), CLAUDE_DONE_AMBER);
    // 원격만이면 그대로 분홍이라야 §1.7-a 가 산다.
    let remote = tab_for_colour(|t| t.remote = true);
    assert_eq!(SessionView::tab_label_color(&remote), REMOTE_PINK);
}

/// ⛔ 벨·활동은 **탭 라벨 색을 안 바꾼다 — 정본이 안 바꾼다**(pytmux-376 의 남은 절반).
///
/// 제보 화면의 주황은 벨이 아니라 `claude_done` 이었다(정본 `TabBar.render_line` 에는
/// `bell`·`activity` 갈래가 아예 없다 — 그 둘을 색으로 가르는 것은 **하단 상태줄의 창
/// 목록**이다). 여기에만 색을 더하면 갈림을 **새로 만드는** 것이라, 이 오라클이 그
/// 판정을 못박는다. 탭바에서도 벨/활동을 색으로 말하게 하려면 **두 클라를 함께** 고친다.
#[test]
fn a_bell_or_activity_does_not_repaint_the_tab_label() {
    let bell = tab_for_colour(|t| t.bell = true);
    let activity = tab_for_colour(|t| t.activity = true);
    assert_eq!(SessionView::tab_label_color(&bell), palette::FG);
    assert_eq!(SessionView::tab_label_color(&activity), palette::FG);
    // 다만 **글자로는** 이미 말한다 — 그 표식까지 사라지면 이건 침묵이 맞다.
    assert!(bell.label(2, proto::tabs::FULL_TITLE).ends_with('!'));
    assert!(activity.label(2, proto::tabs::FULL_TITLE).ends_with('#'));
}

/// 고른 색이 **그 바탕에서** 읽히나 — 탭바는 캔버스가 아니라 `SURFACE` 위다.
///
/// pytmux-372 가 이 앱의 대비가 빠듯하다는 것을 재 놓았다. 비활성 탭은 배경을 안 칠하므로
/// 바탕이 곧 띠 색이다.
#[test]
fn an_amber_tab_label_is_readable_on_the_tab_strip() {
    let ratio = contrast_ratio(CLAUDE_DONE_AMBER, theme::SURFACE);
    assert!(ratio >= 4.5, "탭 띠 위에서 안 읽힌다: {ratio:.2}:1");
    // 이미 뜻이 박힌 색과 겹치면 두 뜻이 한 그림이 된다(theme.rs 가 갈라 둔 이유).
    assert_ne!(CLAUDE_DONE_AMBER, theme::FOCUS, "'고르는 중'과 '바뀌었다'가 같은 색이다");
    assert_ne!(CLAUDE_DONE_AMBER, theme::INVERT_BG, "'켜짐'과 '바뀌었다'가 같은 색이다");
    assert_ne!(CLAUDE_DONE_AMBER, REMOTE_PINK, "'원격'과 '바뀌었다'가 같은 색이다");
}

// ★ 위 다섯은 **순수 함수**를 직접 부른다(그 함수 문서가 적은 이유 — 종전에는 헤드리스
// 프레임에 색이 안 남아 그리는 자리에 두면 아무도 못 쟀다). 그 전제는 2026-08-24 에
// 사라졌다: `Scene::record_text` 가 색을 함께 기록하므로(`PROVENANCE.md` §47) **부르는
// 줄까지** 잴 수 있다 — 순수 함수만 재면 `render_tabs` 에서 그 함수를 부르는 줄을 지워도
// 통과한다(루트 CLAUDE.md §표시 기능은 호출부까지 단언 — 이 저장소가 두 번 물린 부류).
/// ★ **호출부까지 잰다.** 위 넷은 순수 함수를 재므로, `render_tabs` 에서 그 함수를 부르는
/// 줄을 지워도 통과한다(이 저장소가 「공허 통과」로 두 번 물린 부류 — 루트 CLAUDE.md
/// §표시 기능은 호출부까지 단언). 그래서 프레임에서 그 색을 실제로 찾는다.
#[test]
fn the_frame_really_paints_a_finished_tab_amber() {
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [
            {"index": 0, "name": "하나", "active": true},
            {"index": 1, "name": "구현", "claude_done": true},
        ]
    }))
    .unwrap();
    let painted = painted_colors(vec![layout_one_pane(), status], &[]);
    let done = painted
        .iter()
        .find(|(text, _)| text.contains("구현"))
        .unwrap_or_else(|| panic!("완료 탭이 프레임에 없다: {painted:?}"));
    assert_eq!(done.1, CLAUDE_DONE_AMBER, "완료 탭이 호박색이 아니다: {:?}", done);
    // 조용한 탭은 그대로 기본색이다 — 안 그러면 "전부 호박색"으로도 이 시험이 통과한다.
    let quiet = painted
        .iter()
        .find(|(text, _)| text.contains("하나"))
        .expect("조용한 탭이 없다");
    assert_eq!(quiet.1, palette::FG, "조용한 탭까지 물들였다");
}

/// 같은 이유의 호출부 오라클 — 모드 표식 칩의 **바탕색**이 정본의 호박색인가(pytmux-380).
#[test]
fn the_command_mode_chip_is_painted_in_the_canon_accent() {
    let fills = painted_fills(vec![layout_one_pane()], &[(Key::Escape, Mods::NONE)]);
    assert!(
        fills.iter().any(|(c, _, _)| *c == CLAUDE_DONE_AMBER),
        "esc 모드 칩이 정본 색으로 안 칠해졌다: {fills:?}"
    );
    // 대조군: 평소 모드에는 그 색이 없어야 한다(있으면 위 단언이 공허하다).
    let quiet = painted_fills(vec![layout_one_pane()], &[]);
    assert!(
        !quiet.iter().any(|(c, _, _)| *c == CLAUDE_DONE_AMBER),
        "모드가 아닌데 그 색이 이미 있다 — 위 단언이 공허해진다"
    );
}

// ── 검색이 «다 못 봤다» 를 말한다 (pytmux-404) ────────────────────────────────────

#[test]
fn a_host_that_answered_but_held_some_back_still_says_so() {
    // ⛔ 종전에는 `state != "ok"` 인 상류만 훑어서, **답했는데 일부를 못 실은** 경우가
    //    통째로 사라졌다. 그건 문구가 아니라 판정이다 — 「없다」와 「안 봤다」를 가른다.
    let sr: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "search_results", "query": "x", "items": [],
        "hosts": [
            {"host": "boxA", "state": "ok", "n": 3, "hidden": 2},
            {"host": "boxB", "state": "ok", "n": 1, "dropped": 7},
            {"host": "boxC", "state": "ok", "n": 5},
        ]
    }))
    .unwrap();
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(sr))).unwrap();
    view.pump_headless();
    let notes = view.state.search_results().expect("회신이 안 담겼다").notes();
    assert!(notes.contains("boxA"), "숨긴 탭을 안 적었다: {notes}");
    assert!(notes.contains("2"), "숨긴 수를 안 적었다: {notes}");
    assert!(notes.contains("boxB"), "못 실은 것을 안 적었다: {notes}");
    assert!(notes.contains('7'), "못 실은 수를 안 적었다: {notes}");
    // ⛔ 대조군: 전수로 답한 곳은 «빠진 곳» 에 들지 않는다(그러면 경고가 잡음이 된다).
    assert!(!notes.contains("boxC"), "멀쩡한 상류를 빠진 곳으로 적었다: {notes}");
}

// ── 정본 토큰 팝업의 판 (pytmux-371 · 그 칸들은 pytmux-885 에서 걷혔다) ─────────────

/// 정본 토큰 팝업의 **글자 키**를 실은 스펙(pytmux-371 · 서버 `screenspec._hub_keys`).
///
/// 가르는 것: `keys` 에 탭으로 가는 글자 다섯이 있다. 정본이 «소비만 하고 무동작»으로
/// 둔 글자들(`h`·`d`·`w`·`m`·`r`)은 **여기 안 싣는다** — 이 클라는 표에 없는 글자에
/// 이미 아무 일도 안 하므로(`a_letter_the_spec_does_not_declare_is_ignored_not_a_close`),
/// 실으면 아무 일도 안 하는 왕복만 서버에 한 번 더 가게 된다.
fn machines_spec_with_letter_keys() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-machines", "kind": "table",
        "title": "토큰 사용량 · 머신별",
        "hint": "↑↓ 이동 · Esc 닫기 · p세션 · l한도 · o머신 · s시나리오 · u/usage",
        "rows": [
            {"key": "이 머신", "label": "이 머신", "cols": ["1,200"], "bar": 1000},
            {"key": "goto:limits", "label": "한도(/usage) 보기 →", "cols": []},
        ],
        "text": "", "note": "", "selected": 0,
        "keys": {"p": "goto:sessions", "l": "goto:limits", "o": "goto:period",
                 "s": "goto:settings", "u": "refresh-usage"}
    }))
    .unwrap()
}

#[test]
fn a_letter_key_on_a_token_panel_sends_the_action_the_canonical_popup_would() {
    // ⛔ **여기가 «있다» 와 «같게 군다» 가 갈리는 자리다**(루트 CLAUDE.md ★★). 잇는 줄은
    //    이미 있었지만, 정본을 손에 익힌 사람은 줄을 고르지 않고 `l` 을 친다
    //    (`plugins/claude-code/screens.py::TokenLogScreen.on_key`).
    //
    // 재는 것은 **나가는 것**이다 — 그리는 것이 아니라. 스펙이 키를 실어도 그 키가
    // 액션이 안 되면 판만 예쁘고 아무 일도 안 난다(부정 단언만 있는 오라클이 놓치는 것).
    let sent = sent_after(
        vec![layout_one_pane(), machines_spec_with_letter_keys()],
        &[(Key::Char('l'), Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("`l` 이 액션이 안 됐다: {frames:?}"));
    assert_eq!(action["id"], "claude-token-machines");
    assert_eq!(action["do"], "goto:limits", "`l` 이 한도 판으로 안 간다: {action:?}");
}

/// 한도 판 — 줄 하나가 **옛 서버의 리셋 시각**(`until`)을 싣는다. 그 칸과 GUI 카운트다운은
/// pytmux-881(토큰 은퇴 B2)에서 걷혔다 — 혼합 버전에서 그 칸이 와도 무시되는지를 재는 데 쓴다.
fn limits_spec_with_deadline(until: i64) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-usage-panel", "kind": "table",
        "title": "Claude 사용 한도 (/usage)", "hint": "↑↓ 스크롤 · Esc 닫기",
        "rows": [
            {"key": "세션", "label": "세션", "cols": ["42% 사용"], "bar": 420,
             "until": until},
            {"key": "acct", "label": "계정 me@example.com", "cols": []}
        ],
        "text": "", "note": "", "selected": 0, "keys": {}
    }))
    .unwrap()
}

#[test]
fn an_old_servers_reset_deadline_draws_no_countdown() {
    // pytmux-881(토큰 은퇴 B2): GUI 리셋 카운트다운을 걷었다. 정본은 `until` 을 더 싣지 않지만
    // 옛 서버(혼합 버전)는 실어 올 수 있다 — 그래도 «남은 시간» 글자가 생기면 안 된다.
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64;
    let painted = painted_after(
        vec![layout_one_pane(), limits_spec_with_deadline(now + 3661)],
        &[],
    );
    assert!(
        !painted.iter().any(|t| t.starts_with("1:0")),
        "은퇴한 리셋 카운트다운이 그려진다: {painted:?}"
    );
    // 대조군 — 판 자체는 그대로 뜬다(아무것도 안 그려서 지나가는 것을 막는다).
    assert!(painted.iter().any(|t| t.contains("42% 사용")), "{painted:?}");
}

#[test]
fn the_clock_never_repaints_for_a_reset_deadline() {
    // 종전 `tick_countdown` 은 판에 `until` 줄이 떠 있으면 초마다 화면 **전체**를 다시
    // 그렸다(pytmux-371 ④). 그 틱은 pytmux-881 에서 걷혔다 — 옛 서버가 시각을 실어 와도
    // `tick_clock` 이 그 이유로 dirty 가 되지 않는다(틱 0).
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64;
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(!view.tick_clock(), "판이 안 떴는데 초마다 다시 그린다");
    tx.send(LinkEvent::Message(Box::new(limits_spec_with_deadline(now + 3661)))).unwrap();
    view.pump_headless();
    assert_eq!(view.screens.top(), Some(Screen::SpecView), "판이 안 떴다 — 이 시험이 아무것도 안 잰다");
    assert!(!view.tick_clock(), "리셋 시각 때문에 초마다 화면 전체를 다시 그린다");
}

/// 옛 서버(혼합 버전)가 정본 토큰 팝업에만 싣던 줄 칸 셋 — 막대 비율(`bar`) · 고르개
/// 힌트(`w`) · 칸마다의 뜻(`coltags`). pytmux-885(토큰 은퇴 B6)에서 그 칸을 그리던 자리를
/// 걷었다.
fn old_token_row_hints_spec() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-usage-panel", "kind": "table",
        "title": "t", "hint": "h",
        "rows": [
            {"key": "mc:model", "label": "모델", "cols": ["opus-5"], "w": "choose"},
            {"key": "세션", "label": "세션", "cols": ["42% 사용", "94%"], "bar": 420,
             "coltags": ["", "crit"]}
        ],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap()
}

#[test]
fn an_old_servers_token_row_hints_draw_nothing_extra() {
    // 막대 면·◀ ▶·칸 색이 하나라도 생기면 걷은 그림이 남은 것이다.
    let fills = painted_fills(vec![layout_one_pane(), old_token_row_hints_spec()], &[]);
    assert!(
        !fills.iter().any(|(c, _, _)| *c == theme::INVERT_BG),
        "걷은 비율 막대를 그렸다: {fills:?}"
    );
    let painted = painted_colors(vec![layout_one_pane(), old_token_row_hints_spec()], &[]);
    assert!(
        !painted.iter().any(|(t, _)| t == "◀" || t == "▶"),
        "걷은 고르개 화살표를 그렸다: {painted:?}"
    );
    let of = |needle: &str| -> Vec<ColorU> {
        painted.iter().filter(|(t, _)| t == needle).map(|(_, c)| *c).collect()
    };
    assert_eq!(of("94%"), vec![palette::DIM], "걷은 칸 색(`coltags`)을 칠했다: {painted:?}");
    // 대조군 — 판 자체는 그대로 뜬다(아무것도 안 그려서 지나가는 것을 막는다).
    assert_eq!(of("opus-5"), vec![palette::DIM], "판의 칸이 안 그려졌다: {painted:?}");
}

/// 정본 토큰 팝업의 `[기간]` 탭이 내려오는 모양 — **계층 트리를 실은 `table`**.
///
/// 서버(`screenspec._tree_rows`)는 줄마다 `depth`(월→주→일→시각)와 `expand`
/// (`open`/`shut`/빈 것 = 잎)를 **싣는다**. 잎에 화살표를 안 붙이는 것도 서버의 뜻이다.
fn period_tree_spec() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-period", "kind": "table",
        "title": "토큰 사용량(추정) · 기간별", "hint": "↑↓ 이동 · Enter/←→ 펼침·접힘 · Esc 닫기",
        "rows": [
            {"key": "month:2026-08", "label": "2026-08", "cols": ["4,167"],
             "depth": 0, "expand": "open"},
            {"key": "day:2026-08-31", "label": "08-31(월)", "cols": ["608"],
             "depth": 1, "expand": "open", "bar": 1000},
            {"key": "", "label": "23시", "cols": ["39"], "depth": 2, "expand": "",
             "bar": 400},
            {"key": "day:2026-08-30", "label": "08-30(일)", "cols": ["376"],
             "depth": 1, "expand": "shut", "bar": 600},
        ],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap()
}

#[test]
fn a_table_that_carries_a_tree_is_drawn_as_a_tree_not_flat() {
    // ★ pytmux-419 ③ — 정본 `[기간]` 탭은 월→주→일→시각을 **한 트리**로 보인다.
    //   서버는 `depth`·`expand` 를 싣고 있는데 `"table"` 갈래가 그 둘을 **안 읽어서**
    //   판이 통째로 평면이었다. 같은 자료를 받는 `"list"` 갈래는 오래전부터 읽는다
    //   (pytmux-11 B) — 갈래 하나가 뒤처진 것이지 계약이 없던 것이 아니다.
    //
    //   ⛔ 들여쓰기를 서버가 글자로 넣지 않는 이유는 `"list"` 와 같다: 그러면 `label` 이
    //      더는 자료가 아니게 되고 찾기·복사가 그 공백을 물고 간다.
    let painted = painted_after(vec![layout_one_pane(), period_tree_spec()], &[]);
    let joined = painted.join("\n");
    assert!(
        joined.contains('▾'),
        "펼친 줄에 여는 화살표가 없다 — 표가 트리를 평면으로 그렸다:\n{joined}"
    );
    assert!(
        joined.contains('▸'),
        "접힌 줄에 닫힌 화살표가 없다:\n{joined}"
    );
    // 깊이가 다른 두 줄은 **들여쓰기가 다르다**(그래야 계층이 읽힌다).
    // 월(0) = `"▾ "` · 일(1) = `"  ▾ "` — 앞의 공백 수가 곧 깊이다.
    let prefixes: Vec<&String> = painted
        .iter()
        .filter(|t| t.ends_with("▾ ") || t.ends_with("▸ "))
        .collect();
    assert_eq!(prefixes.len(), 3, "펼침 표시가 셋이 아니다: {painted:?}");
    let indents: Vec<usize> = prefixes
        .iter()
        .map(|t| t.len() - t.trim_start_matches(' ').len())
        .collect();
    assert!(
        indents.contains(&0) && indents.contains(&2),
        "깊이가 들여쓰기로 안 나온다(전부 같은 자리에 붙었다): {prefixes:?}"
    );
    // 시각 행(깊이 2 · 잎)은 화살표가 없어도 **그만큼 들여써져** 있다 — 안 그러면
    // 잎이 부모와 같은 열에 서서 계층이 끊긴다.
    assert!(
        painted.iter().any(|t| t == "    "),
        "잎이 깊이만큼 안 들여써졌다: {painted:?}"
    );
}

#[test]
fn a_leaf_row_in_a_table_gets_no_arrow_that_would_lie() {
    // ⛔ 대조군 — 잎(시각 행)은 눌러도 안 열린다. 거기에 화살표를 붙이면 그 화살표가
    //    거짓말이고, 화살표를 **늘** 붙이면 위 시험은 아무 일도 안 해도 통과한다.
    let plain: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "x", "kind": "table", "title": "t", "hint": "h",
        "rows": [{"key": "a", "label": "leafrow", "cols": ["1"], "depth": 0,
                  "expand": ""}],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), plain], &[]);
    let joined = painted.join("\n");
    assert!(
        !joined.contains('▾') && !joined.contains('▸'),
        "잎에 화살표를 붙였다 — 눌러도 안 열리는 줄이 열리는 것처럼 보인다:\n{joined}"
    );
}

#[test]
fn a_column_without_a_meaning_stays_the_plain_colour() {
    // 표의 칸은 흐리게 그린다(mdir·세션 목록 …). 비율처럼 보이는 글자라고 색을 짐작해
    // 칠하지 않는다 — 칸마다의 뜻(`coltags`)은 pytmux-885 에서 걷었다.
    let plain: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "x", "kind": "table", "title": "t", "hint": "h",
        "rows": [{"key": "a", "label": "row", "cols": ["9%", "63%", "94%"],
                  "depth": 0, "expand": ""}],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap();
    let painted = painted_colors(vec![layout_one_pane(), plain], &[]);
    for needle in ["9%", "63%", "94%"] {
        let got: Vec<ColorU> =
            painted.iter().filter(|(t, _)| t == needle).map(|(_, c)| *c).collect();
        assert_eq!(
            got,
            vec![palette::DIM],
            "뜻을 안 실은 칸에 색을 짐작해 칠했다({needle}): {painted:?}"
        );
    }
}

#[test]
fn a_panel_head_is_drawn_above_the_rows_and_costs_a_row_of_budget() {
    // ★ pytmux-419 ② — 정본 토큰 팝업은 다섯 탭이 **머리줄 두 줄을 공유**한다
    //   (`5h 29% · wk 22% · Σ… · 91ddca94 85% · this machine 15% · unattributed 45%`).
    //   GUI 는 판이 여럿이라 판마다 같은 줄이 `spec.head` 로 실려 온다. 종전에는
    //   `"table"` 갈래가 그 칸을 아예 안 읽어서 **그 값이 화면에 없었다**.
    let with_head: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-period", "kind": "table",
        "title": "토큰 사용량", "hint": "h",
        "head": "5h 29% · 주 22% · Σ22641.9M 실측 · 이 머신 15%",
        "rows": [{"key": "a", "label": "행하나", "cols": ["1"]}],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), with_head], &[]).join("\n");
    assert!(
        painted.contains("5h 29%") && painted.contains("이 머신 15%"),
        "머리줄이 안 그려졌다:\n{painted}"
    );

    // ⛔ 대조군 — `head` 가 비면 **아무 줄도 안 는다**. 늘 그리면 위 단언은 아무 일도 안
    //    해도 통과하고, 종전 화면(mdir·ncd)에 없던 줄이 생기는 것은 회귀다.
    let no_head: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "x", "kind": "table", "title": "t", "hint": "h",
        "rows": [{"key": "a", "label": "행하나", "cols": ["1"]}],
        "text": "", "note": "", "selected": 0
    }))
    .unwrap();
    let bare = painted_after(vec![layout_one_pane(), no_head], &[]);
    let headed = painted_after(vec![layout_one_pane(), {
        let m: ServerMessage = serde_json::from_value(serde_json::json!({
            "t": "plugin_screen", "id": "x", "kind": "table", "title": "t", "hint": "h",
            "head": "머리줄",
            "rows": [{"key": "a", "label": "행하나", "cols": ["1"]}],
            "text": "", "note": "", "selected": 0
        }))
        .unwrap();
        m
    }], &[]);
    assert!(
        !bare.iter().any(|t| t.contains("머리줄")),
        "머리줄이 없는 판에 무언가를 그렸다: {bare:?}"
    );
    assert_eq!(
        headed.len(),
        bare.len() + 1,
        "머리줄이 정확히 한 줄이 아니다 — bare={bare:?} headed={headed:?}"
    );

    // ⛔ 그리고 그 한 줄은 **예산을 먹는다**. 안 떼면 목록이 그만큼 아래로 넘친다 —
    //    줄이 예산보다 적으면 이 차이가 안 드러나므로(실측: 한 줄짜리 판으로는 뮤테이션이
    //    안 물렸다) 예산을 확실히 넘기는 판으로 잰다.
    let many = |head: &str| -> ServerMessage {
        let rows: Vec<_> = (0..200)
            .map(|i| serde_json::json!({"key": format!("k{i}"),
                                        "label": format!("행{i:03}"), "cols": []}))
            .collect();
        serde_json::from_value(serde_json::json!({
            "t": "plugin_screen", "id": "x", "kind": "table", "title": "t", "hint": "h",
            "head": head, "rows": rows, "text": "", "note": "", "selected": 0
        }))
        .unwrap()
    };
    let long_bare = painted_after(vec![layout_one_pane(), many("")], &[]).len();
    let long_head = painted_after(vec![layout_one_pane(), many("머리줄")], &[]).len();
    assert_eq!(
        long_head, long_bare,
        "머리줄이 예산을 안 먹었다 — 목록이 그만큼 아래로 넘친다 \
         (머리줄 없음 {long_bare}줄 · 있음 {long_head}줄)"
    );
}

// ── 빈 목록도 말을 한다 (pytmux-405) ──────────────────────────────────────────────
//
// 정본은 목록이 비면 그 사실을 적는다(`(버퍼 없음)`·`(검색 결과 없음)`·`(지나간 알림 없음)`).
// 아무 말도 없는 빈 상자는 사용자에게 **「고장」과 구별되지 않는다.**
//
// ⛔ 문구를 정본에서 옮기는 것이 목적이 아니다(문구는 GUI 것으로 짓는다) — 재는 것은
//    **「빈 판이 침묵하지 않는다」** 하나다. 그래서 판마다 문구를 박지 않고 전수로 훑는다.

#[test]
fn no_panel_stays_silent_when_it_has_nothing_to_show() {
    // 재료를 하나도 안 준 상태로 판을 전부 열어 본다. 머리줄·꼬리줄은 늘 있으므로
    // 그 둘을 빼고 **본문에 글자가 있나**를 본다.
    let mut silent: Vec<String> = Vec::new();
    for screen in base::screens::Screen::all().iter().copied() {
        // 메뉴 막대는 실제로 그린 프레임을 따로 잰다.
        if screen == Screen::Menu {
            continue;
        }
        // 목록형이 아닌 판(읽는 판·입력 판)은 대상이 아니다 — 비어 있을 수가 없다.
        if !base::screens::Screens::is_list(screen) && screen != base::screens::Screen::Notices {
            continue;
        }
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.screens.open(screen);
        let Some(panel) = view.render_screen_panel(screen).debug_text_content() else {
            silent.push(format!("{screen:?}(글자 0)"));
            continue;
        };
        let title = screen.title();
        let hint = screen.hint();
        let body: Vec<&str> = panel
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty() && *l != title && *l != hint && !hint.contains(*l))
            .collect();
        if body.is_empty() {
            silent.push(format!("{screen:?}"));
        }
    }
    assert!(
        silent.is_empty(),
        "재료가 없을 때 **아무 말도 안 하는** 판이 있다 — 빈 상자는 고장과 구별되지 않는다:
  {}",
        silent.join("
  ")
    );
}

// ── 레터박스 (pytmux-381) ─────────────────────────────────────────────────────────

#[test]
fn a_window_bigger_than_the_shared_grid_gets_a_matte_band() {
    // 제보의 그림 — 두 클라가 같은 탭을 볼 때 GUI 오른쪽·아래에 창 바탕이 드러났다.
    // 정본은 그 자리를 무광으로 칠한다(`clientio.py::_composite` 의 matte 띠).
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    // 공유 격자는 80x4(`layout_one_pane`)인데 내 창은 그보다 크다고 알린다.
    view.size.update(100, 10);
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    let matte = view.letterbox(&canvas).expect("레터박스가 안 섰다");
    assert_eq!((matte.live_cols, matte.live_rows), (80, 4), "라이브 경계가 격자와 다르다");
    assert_eq!((matte.cols, matte.rows), (100, 10), "띠가 내 창을 안 덮는다");
    assert_eq!(matte.color, theme::MATTE);
}

#[test]
fn the_usual_single_client_gets_no_band() {
    // ⛔ 대조군. 단일 클라(정상 경로)에서 발동하면 평소 그림이 바뀐다 — 정본도 그때는
    //    두 값이 같아 안 칠한다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.size.update(80, 4);
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert!(view.letterbox(&canvas).is_none(), "격자와 같은 크기인데 띠를 세웠다");
    // 더 작은 창(공유 격자가 나보다 크다)에서도 안 칠한다 — 그때는 잘리는 쪽이다.
    view.size.update(40, 2);
    assert!(view.letterbox(&canvas).is_none(), "내가 더 작은데 띠를 세웠다");
}

// ── 고정(핀) 구역 (pytmux-62) ─────────────────────────────────────────────────────

fn tabs_with_a_pinned_one() -> ServerMessage {
    serde_json::from_value(serde_json::json!({"t": "status", "windows": [
        {"index": 0, "name": "고정", "pinned": true},
        {"index": 1, "name": "하나", "active": true},
        {"index": 2, "name": "둘"},
    ]}))
    .unwrap()
}

#[test]
fn pinned_tabs_gather_behind_a_separator() {
    // 제보(2026-08-24): 정본은 고정 탭을 뒤 구역으로 모으는데 GUI 는 제자리에 두어
    // 「핀이 반영되지 않는다」로 보였다. `*` 글리프는 오고 있었다 — 없던 것은 **자리**다.
    let painted = painted_after(vec![layout_one_pane(), tabs_with_a_pinned_one()], &[]);
    let at = |needle: &str| {
        painted
            .iter()
            .position(|t| t.contains(needle))
            .unwrap_or_else(|| panic!("프레임에 {needle:?} 가 없다: {painted:?}"))
    };
    assert!(at("하나") < at("‖"), "비고정 탭이 구분자 뒤로 갔다: {painted:?}");
    assert!(at("둘") < at("‖"), "비고정 탭이 구분자 뒤로 갔다: {painted:?}");
    assert!(at("‖") < at("고정"), "고정 탭이 구분자 앞에 남았다: {painted:?}");
    // `+` 는 정본 차례대로 **고정 구역 앞**이다.
    assert!(at("+") < at("‖"), "새 탭 단추가 고정 구역 뒤로 갔다: {painted:?}");
}

#[test]
fn pinned_tabs_sit_at_the_right_end_of_the_strip() {
    // pytmux-672 제보(2026-11-30): 고정 탭이 `‖` 바로 뒤에 왼쪽 정렬로 붙고 그 오른쪽이
    // 비었다. 정본은 `[+]` 뒤 남는 폭(`rgap`)을 비워 고정 구역을 오른쪽 끝에 붙인다.
    // ⚠ 시험 폰트는 글자 폭이 0 이라 가로 자리는 칩의 **여백**만큼만 벌어진다 — 그래서
    //   절대값이 아니라 «창(800) 오른쪽 절반에 있나 / 왼쪽에 남았나»로 잰다.
    let xs: Vec<(String, f32)> =
        painted_scene(vec![layout_one_pane(), tabs_with_a_pinned_one()], &[], |scene| {
            scene
                .painted_texts()
                .map(|t| (t.text.clone(), t.bounds.origin().x()))
                .collect()
        });
    let x = |needle: &str| {
        xs.iter()
            .find(|(t, _)| t.contains(needle))
            .map(|(_, x)| *x)
            .unwrap_or_else(|| panic!("프레임에 {needle:?} 가 없다: {xs:?}"))
    };
    assert!(x("고정") > 600., "고정 탭이 오른쪽 끝에 안 붙었다: {xs:?}");
    assert!(x("‖") > 500., "구분자가 고정 구역과 함께 안 갔다: {xs:?}");
    assert!(x("+") < 300., "새 탭 단추가 비고정 탭 곁을 떠났다: {xs:?}");
    assert!(x("둘") < 300., "비고정 탭이 오른쪽으로 끌려갔다: {xs:?}");
}

#[test]
fn without_a_pinned_tab_there_is_no_separator() {
    // 대조군 — 구분자가 늘 있으면 위 시험은 아무 일도 안 해도 통과한다.
    let painted = painted_after(three_tabs(), &[]);
    assert!(
        !painted.iter().any(|t| t.contains('‖')),
        "고정 탭이 없는데 구분자를 그렸다: {painted:?}"
    );
    // 그리고 `+` 는 그때도 그려진다(정본 탭바도 늘 달고 있다).
    assert!(painted.iter().any(|t| t.contains('+')), "새 탭 단추가 사라졌다: {painted:?}");
}

// ── 탭 닫기 `[x]` · 입력 상태 `[EN]` — 포인터 없이 (pytmux-594) ─────────────────────

#[test]
fn the_tab_close_button_is_painted_without_a_pointer() {
    // 정본 `_draw_tab_close` 는 늘 그린다. 우리는 활성 탭 칩 안의 `×` 다(자리 갈림 —
    // `close_button` 의 DIVERGE 선언). hover 가 없어도 프레임에 있어야 한다 — 덤프에
    // 포인터가 없어 「hover 전용인가」를 못 가르던 것이 이 이슈의 출발점이다.
    let painted = painted_after(three_tabs(), &[]);
    assert!(
        painted.iter().any(|t| t.contains('×')),
        "포인터 없는 프레임에 탭 닫기 단추가 없다: {painted:?}"
    );
}

#[test]
fn the_tab_close_click_takes_the_canon_confirm_branch() {
    // 정본 `confirm_kill_tab` 의 로컬 세 갈래 — 보통 · 마지막 탭(pytmux 종료) · 고정 탭.
    // (원격 갈래는 `closing_a_remote_tab_detaches_that_one_tab_on_every_road` 가 잰다.)
    use base::chrome::ClickTarget;
    use base::TabSpot;
    let one_tab: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "하나", "active": true}]
    }))
    .unwrap();
    let pinned_active: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [
            {"index": 0, "name": "고정", "pinned": true, "active": true},
            {"index": 1, "name": "하나"},
        ]
    }))
    .unwrap();
    let cases: [(&str, Vec<ServerMessage>, base::Prompt); 3] = [
        ("보통", three_tabs(), base::Prompt::KillTab),
        ("마지막", vec![layout_one_pane(), one_tab], base::Prompt::KillTabLast),
        ("고정", vec![layout_one_pane(), pinned_active], base::Prompt::KillTabPinned),
    ];
    for (name, messages, want) in cases {
        let (mut view, tx, sent) = harness();
        for msg in messages {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.chrome_click(ClickTarget::Spot(TabSpot::Close));
        view.pump_headless();
        assert_eq!(view.screens.asking(), Some(want), "{name}: 다른 확인 갈래");
        assert!(
            !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::KillWindow))),
            "{name}: 확인 없이 나갔다"
        );
        view.handle_key(Key::Char('y'), Mods::NONE);
        view.pump_headless();
        assert!(
            sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::KillWindow))),
            "{name}: 확인했는데 kill_window 가 안 나갔다"
        );
    }
}

/// 커서를 숨긴 화면 한 장(서버는 숨은 커서를 `null` 로 싣는다).
fn pane_screen_hidden_cursor(pane: i64) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": pane,
        "rows": [[["HELLO", {}]]], "cursor": null, "wrap": [], "top": 0
    }))
    .unwrap()
}

#[test]
fn the_ime_badge_stays_on_the_cursor_row_while_the_cursor_blinks_hidden() {
    // pytmux-848 — Windows GUI 제보(2026-12-09): 특정 탭(Claude Code 처럼 다시 그릴 때마다
    // 커서를 숨겼다 보이는 탭)에서 배지가 깜빡이며 윗줄·아랫줄을 오갔다. 정본 `badge_row`
    // 의 둘째 갈래(숨으면 같은 활성 패널의 직전 커서 줄)가 GUI 에 없어 숨은 프레임마다
    // 패널 마지막 줄로 뛰었다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_two_panes_active_right()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(pane_screen_with_cursor(2, 3, 5)))).unwrap();
    view.pump_headless();
    view.report_ime(Some("한"));
    let row_now = |v: &SessionView| {
        let canvas = v.composite_for_paint().expect("캔버스가 없다");
        v.ime_overlay(&canvas).expect("배지가 없다").y
    };
    assert_eq!(row_now(&view), 5, "보이는 커서 줄이 아니다");
    for frame in 0..4 {
        let msg = if frame % 2 == 0 { pane_screen_hidden_cursor(2) } else { pane_screen_with_cursor(2, 3, 5) };
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        view.pump_headless();
        assert_eq!(row_now(&view), 5, "프레임 {frame}: 커서가 숨자 배지가 줄을 떠났다(깜빡임)");
    }
    // 대조군 — 기억은 **그 패널의 것**이다. 다른 패널이 활성이 되고 그 패널 커서가 숨어
    // 있으면 남의 줄을 쓰지 않고 셋째 갈래(마지막 줄)로 간다.
    tx.send(LinkEvent::Message(Box::new(pane_screen_hidden_cursor(2)))).unwrap();
    tx.send(LinkEvent::Message(Box::new(pane_screen_hidden_cursor(1)))).unwrap();
    let mut left: serde_json::Value = serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "title": "sh", "active": true},
            {"id": 2, "x": 41, "y": 0, "w": 39, "h": 24, "title": "sh", "active": false}
        ]
    });
    let left: ServerMessage = serde_json::from_value(left.take()).unwrap();
    tx.send(LinkEvent::Message(Box::new(left))).unwrap();
    view.pump_headless();
    assert_eq!(row_now(&view), 23, "다른 패널의 직전 커서 줄을 빌려 썼다");
}

#[test]
fn the_ime_badge_follows_the_cursor_row_while_scrolled() {
    // pytmux-1017 — 스크롤해 올리면 서버는 커서를 `null` 로, 올린 행수를 `scr` 로 싣는다.
    // 종전에는 그 `null` 이 «숨은 커서» 갈래로 들어가 배지가 스크롤 전 화면 줄에 남았다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_two_panes_active_right()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(pane_screen_with_cursor(2, 3, 5)))).unwrap();
    view.pump_headless();
    view.report_ime(Some("한"));
    let row_now = |v: &SessionView| {
        let canvas = v.composite_for_paint().expect("캔버스가 없다");
        v.ime_overlay(&canvas).map(|badge| badge.y)
    };
    assert_eq!(row_now(&view), Some(5), "라이브에서 커서 줄이 아니다");
    // 패널은 24줄(0~23)이고 커서는 5번째 줄 — 18줄까지는 보기 안이다.
    for (scroll, want) in [(4, Some(9)), (18, Some(23)), (19, None), (100_000, None), (0, Some(5))] {
        let msg: ServerMessage = serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 2, "rows": [[["HELLO", {}]]], "cursor": null, "wrap": [],
            "top": 100_000 - scroll, "scr": scroll
        }))
        .unwrap();
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        view.pump_headless();
        assert_eq!(row_now(&view), want, "{scroll}줄 올린 화면의 배지 줄");
    }
}

#[test]
fn the_input_state_badge_needs_no_pointer() {
    // `[EN]` 은 **정보**다 — 포인터 없이도 서야 한다. 한/영이라는 사실만 있으면(맥·리눅스는
    // pytmux-590 이 그 사실을 OS 에서 읽는다) 판이 없는 평상시 캔버스에 알약이 선다.
    let view = view_with_ime(Some("EN"));
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    let pill = view.ime_overlay(&canvas).expect("포인터 없는 평상시에 입력 상태 배지가 없다");
    assert!(!pill.left, "EN 인데 한글 쪽 손잡이다");
    // 대조군 — 사실이 없으면(모르는 OS) 안 그린다(모르는 것을 영문이라고 단정하지 않는다).
    let none = view_with_ime(None);
    let canvas = none.composite_for_paint().expect("캔버스가 없다");
    assert!(none.ime_overlay(&canvas).is_none(), "모르는데 그렸다");
}

// ── 프롬프트 바(고정 · `:` 미리보기 · 클릭) (pytmux-587) ───────────────────────────

fn ph_screen(scroll: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["claude output", {}]], [["more", {}]], [["", {}]], [["", {}]]],
        "cursor": null, "wrap": [], "top": 10, "scr": scroll
    }))
    .unwrap()
}

/// 서버 `status_fields` 가 싣는 모양 그대로(`ph_panes` · `ph_max_lines` · 플러그인 표면의 `pane_scoped`).
fn ph_status(hist: Option<&[&str]>, remote: bool) -> ServerMessage {
    serde_json::from_value(ph_status_json(hist, remote)).unwrap()
}

fn ph_status_json(hist: Option<&[&str]>, remote: bool) -> serde_json::Value {
    let mut windows = vec![serde_json::json!({"index": 0, "name": "claude", "active": !remote})];
    if remote {
        windows.push(serde_json::json!({"index": 1, "name": "⇄box:c", "active": true, "remote": true}));
    }
    let mut msg = serde_json::json!({
        "t": "status", "windows": windows, "active_pane": 1, "ph_max_lines": 3,
        "plugin_surface": {"commands": [], "noarg": [], "menu_items": [], "settings": [],
                           "setting_cats": [], "pane_scoped": ["ph", "prompt-history", "prompts"]},
    });
    if let Some(h) = hist {
        msg["ph_panes"] = serde_json::json!([{"id": 1, "h": h}]);
    }
    msg
}

fn colon_typed(line: &str) -> Vec<(Key, Mods)> {
    let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend(line.chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys
}

#[test]
fn the_pinned_prompt_bar_stands_on_a_pane_from_ph_panes() {
    // ★ 양성 오라클 — 프레임에 **실제로 그려진** 글을 본다(배선이 빠지면 운다).
    let painted = painted_after_setup(
        vec![layout_one_pane(), ph_screen(0), ph_status(Some(&["fix the bug"]), false)],
        &[],
        measured,
    );
    assert!(
        painted.iter().any(|t| t.contains("❯ fix the bug")),
        "ph_panes 가 온 패널에 고정 바가 없다: {painted:?}"
    );
    // 대조군 — 이력이 안 온 패널에는 없다.
    let painted =
        painted_after_setup(vec![layout_one_pane(), ph_screen(0), ph_status(None, false)], &[], measured);
    assert!(!painted.iter().any(|t| t.contains('❯')), "이력 없이 바가 섰다: {painted:?}");
}

#[test]
fn the_pinned_bar_stays_off_when_the_server_option_is_off() {
    // pytmux-801 — `prompt-history-bar off` 면 status 가 `prompt_history_bar: false` 를 싣고
    // 고정 바가 안 선다(정본 `draw_pinned` 과 같은 규칙). `:` 미리보기는 그 옵션과 무관하다.
    let off = || {
        let mut s = ph_status_json(Some(&["fix the bug"]), false);
        s["prompt_history_bar"] = serde_json::json!(false);
        serde_json::from_value::<ServerMessage>(s).unwrap()
    };
    let painted = painted_after_setup(vec![layout_one_pane(), ph_screen(0), off()], &[], measured);
    assert!(!painted.iter().any(|t| t.contains("❯ fix the bug")), "옵션을 껐는데 고정 바가 섰다");
    let painted = painted_after_setup(vec![layout_one_pane(), ph_screen(0), off()], &colon_typed("ph"), measured);
    assert!(
        painted.iter().any(|t| t.contains("▷ fix the bug")),
        "고정 바 옵션이 미리보기까지 껐다: {painted:?}"
    );
}

#[test]
fn the_pinned_bar_yields_while_scrolled() {
    // 굴린 동안은 블록 스티키 바의 자리다(정본 ②) — 둘이 같은 첫 줄을 다투지 않는다.
    let painted = painted_after_setup(
        vec![layout_one_pane(), ph_screen(3), ph_status(Some(&["fix the bug"]), false)],
        &[],
        measured,
    );
    // 대조군(같은 판 · 스크롤 0)은 바로 위 시험이 선다는 것을 잰다.
    assert!(!painted.iter().any(|t| t.contains("❯ fix the bug")), "굴렸는데 고정 바가 남았다");
}

#[test]
fn the_preview_shows_while_typing_a_pane_scoped_command() {
    let msgs = || vec![layout_one_pane(), ph_screen(0), ph_status(Some(&["fix the bug"]), false)];
    // 플러그인 표(`ph`)도 코어 표(`rename-pane`)도 같은 판정이다.
    for line in ["ph", "rename-pane x"] {
        let painted = painted_after_setup(msgs(), &colon_typed(line), measured);
        assert!(
            painted.iter().any(|t| t.contains("▷ fix the bug")),
            "`:{line}` 를 치는데 미리보기가 없다: {painted:?}"
        );
        // 미리보기가 서면 그 패널의 고정 바는 비킨다(정본 ①).
        assert!(!painted.iter().any(|t| t.contains("❯ fix the bug")), "두 바가 겹쳤다");
    }
    // 대조군 — 패널 대상이 아닌 명령에서는 없다.
    let painted = painted_after_setup(msgs(), &colon_typed("new-tab"), measured);
    assert!(!painted.iter().any(|t| t.contains('▷')), "대상 아닌 명령에 미리보기가 섰다");
    // 닫으면 사라진다.
    let mut keys = colon_typed("ph");
    keys.push((Key::Escape, Mods::NONE));
    let painted = painted_after_setup(msgs(), &keys, measured);
    assert!(!painted.iter().any(|t| t.contains('▷')), "판을 닫았는데 미리보기가 남았다");
}

#[test]
fn clicking_the_pinned_bar_opens_the_turn_list_for_that_pane() {
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), ph_screen(0), ph_status(Some(&["fix the bug"]), false)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    let spots = view.prompt_bar_spots(&canvas);
    assert_eq!(spots.len(), 1, "{spots:?}");
    assert!(view.handle_mouse_down((5, 0), false), "바 위 누름을 안 받았다");
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::PluginOpen { name, args })
                if name == "claude-turns" && args == &vec!["pane=1".to_owned()]
        )),
        "바를 눌렀는데 그 패널의 턴 목록 판을 안 청했다(pytmux-705 · 결정 Q1): {:?}",
        sent.lock().unwrap()
    );
}

#[test]
fn the_remote_view_does_not_inherit_local_prompt_history() {
    // pytmux-587 ② — 두 서버의 패널 id 가 겹친다. 원격 탭으로 넘어가며 상류가 `ph_panes` 를
    // 안 실어도(플러그인 없는 상류) 로컬 프롬프트가 원격 패널 위에 서면 안 된다.
    let (mut view, _tx, _sent) = harness();
    view.state.apply(layout_one_pane());
    view.state.apply(ph_status(Some(&["local secret"]), false));
    assert_eq!(view.state.prompt_history(1), ["local secret".to_owned()]);
    view.state.apply(ph_status(None, true));
    assert!(view.state.prompt_history(1).is_empty(), "원격 보기에 로컬 이력이 남았다");
}

// ── esc 모드 표식 (pytmux-380) ────────────────────────────────────────────────────

#[test]
fn the_command_mode_badge_says_what_it_can_do() {
    // `[esc]` 네 글자는 "무언가 모드에 들어와 있다"까지만 말한다. 정본은 같은 자리에서
    // 나가는 길·쓰는 길을 광고한다.
    let badge = InputMode::Command.badge().expect("표식이 없다");
    assert!(badge.contains('←') && badge.contains(':'), "할 일을 안 적었다: {badge}");
    assert_ne!(badge, "[esc]");
}

#[test]
fn the_command_mode_badge_is_translated() {
    // 종전 `[esc]` 는 기호라 카탈로그에 줄이 없었고 en 로케일에서도 그대로 나왔다.
    let badge = InputMode::Command.badge().unwrap();
    let en = base::i18n::with_locale("en", || base::i18n::t(badge));
    assert_ne!(en, badge, "en 카탈로그에 줄이 없다");
    assert!(en.contains("cmd"), "정본 en 문구와 다르다: {en}");
}

// ── 판이 서는 자리 — 정본 앵커(`Screen::anchor`)를 뷰가 실제로 따르나 ────────────
//
// core 가 앵커를 들고 있어도 뷰가 그것을 **안 보면** 아무 일도 안 일어난다. 적합성
// 테스트(`screen_anchor_conformance.rs`)는 core 의 표만 재므로, 그리는 자리는 여기서
// 잰다 — 이 저장소가 두 번 밟은 "값은 맞는데 붙이는 호출이 없다" 부류다.

/// ★ 이 오라클이 먼저다 — 세로 좌표가 안 살아 있으면 아래 배치 단언이 전부 공허하다.
#[test]
fn the_bounds_oracle_sees_vertical_positions() {
    let boxes = painted_boxes(vec![], &[]);
    assert!(!boxes.is_empty(), "그려진 글자가 없다 — 기록 장치가 죽었다");
    let ys: Vec<f32> = boxes.iter().map(|(_, y)| *y).collect();
    assert!(
        ys.iter().any(|y| *y > 0.0),
        "세로 좌표가 전부 0이다 — 이 오라클로는 배치를 못 잰다: {boxes:?}"
    );
}

/// `esc :` 프롬프트는 **바닥**이다(정본 `PromptScreen { align: center bottom }`).
///
/// 손과 눈이 방금 `:` 를 친 화면 아래에 있는데 판이 가운데 뜨면 시선이 한 번 튄다 —
/// 사용자가 두 달을 쓰며 굳힌 자리다(지시 2026-08-01).
#[test]
fn the_command_prompt_sits_at_the_bottom() {
    let boxes = painted_boxes(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)],
    );
    let y = painted_y(&boxes, ">").unwrap_or_else(|| panic!("입력 줄이 안 그려졌다: {boxes:?}"));
    assert!(
        y > 300.0,
        "프롬프트가 화면 위쪽(y={y})에 떴다 — 정본은 바닥이다: {boxes:?}"
    );
}

/// 읽는 판(버전)은 **위**다(정본 `InfoScreen { align: center top }`).
///
/// 긴 글이라 첫 줄이 늘 같은 자리라야 훑을 수 있다. 프롬프트(바닥)와 **같은 프레임 크기
/// 에서** 재야 뜻이 있다 — 그래서 두 y 를 서로 비교한다(절대 좌표가 아니라 **차이**가
/// 배치를 말한다).
#[test]
fn a_reading_screen_starts_above_a_typing_screen() {
    let version = painted_boxes(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)],
    );
    let prompt_y = painted_y(&version, ">").unwrap_or_else(|| panic!("입력 줄이 없다: {version:?}"));
    // 읽는 판은 `esc ?`(키 도움말 — 정본이 InfoScreen 으로 띄우는 그 부류)로 연다.
    let keys = painted_boxes(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char('?'), Mods::NONE)],
    );
    let keys_y = painted_y(&keys, t("키 도움말"))
        .unwrap_or_else(|| panic!("키 도움말 제목이 안 그려졌다: {keys:?}"));
    assert!(
        keys_y < prompt_y,
        "읽는 판(y={keys_y})이 치는 판(y={prompt_y})보다 아래에 떴다"
    );
}

/// `esc :` 판의 **입력 줄이 목록 아래**다 — 곧 화면 맨 밑이다.
///
/// 사용자 지시(2026-08-01): "터미널에서 프롬프트가 보통 화면 하단에 있어 시선이 하단에
/// 가 있기 때문"에 정본은 입력 박스를 바닥에 뒀다. 우리 팔레트는 정본의 `:` 입력과
/// 명령 목록 **둘의 역할을 겸하므로** 판 안에서 같은 기하를 만들어야 한다.
#[test]
fn the_command_input_sits_below_the_list() {
    let boxes = painted_boxes(
        vec![layout_one_pane()],
        &[(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)],
    );
    let input_y = painted_y(&boxes, ">").unwrap_or_else(|| panic!("입력 줄이 없다: {boxes:?}"));
    let list_y = painted_y(&boxes, "split-window")
        .unwrap_or_else(|| panic!("명령 목록이 없다: {boxes:?}"));
    assert!(
        input_y > list_y,
        "입력(y={input_y})이 목록(y={list_y})보다 위에 있다 — 프롬프트는 아래다: {boxes:?}"
    );
}

// ── 플러그인 표면(Tier A) — 서버가 준 기여가 실제로 화면에 뜨나 ──────────────────
//
// 설계 = docs/internal/PLUGIN_COMPAT_TEXTUAL_GUI_2026-08-01.md §4.1.
// 상태에 값이 들어오는 것만 재면 **그리는 호출을 지워도 통과한다**(이 저장소가 두 번
// 밟은 공허 통과) — 그래서 그려진 글자로 잰다.

fn status_with_plugin_surface() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [{"name": "mdir", "desc": "파일 관리자", "cat": "설정/기타"}],
            "noarg": ["mdir"],
            "menu_items": [{"key": "mdir", "label": "파일 관리자 ▤"}],
            "settings": [],
            "setting_cats": []
        }
    }))
    .unwrap()
}

#[test]
fn plugin_commands_show_up_in_the_palette() {
    // 이 명령은 코어 표(`base::PALETTE`)에 **없다** — 서버가 준 것이라야 뜬다.
    assert!(
        !base::PALETTE.iter().any(|e| e.name == "mdir"),
        "코어 표에 mdir 이 있으면 이 오라클은 아무것도 안 잰다"
    );
    // 이름을 쳐서 좁힌다 — 코어 명령이 87개라 안 좁히면 판 높이 예산에 밀려 안 보인다
    // (그건 이 오라클이 재려는 것이 아니다).
    let painted = painted_after(
        vec![layout_one_pane(), status_with_plugin_surface()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Char(':'), Mods::NONE),
            (Key::Char('m'), Mods::NONE),
            (Key::Char('d'), Mods::NONE),
            (Key::Char('i'), Mods::NONE),
            (Key::Char('r'), Mods::NONE),
        ],
    );
    assert!(
        painted_contains(&painted, "mdir"),
        "플러그인 명령이 팔레트에 안 떴다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "파일 관리자"),
        "설명이 서버가 준 글과 다르다: {painted:?}"
    );
}

#[test]
fn a_server_tool_description_is_english_in_the_english_palette() {
    // pytmux-971 — 서버는 한국어 설명을 보낸다. 영어 화면에 그 글이 그대로 나오면 안 된다.
    let _en = base::i18n::locale_guard("en");
    let mut keys = vec![(Key::Escape, Mods::NONE)];
    keys.extend(":mdir".chars().map(|c| (Key::Char(c), Mods::NONE)));
    let painted = painted_after(vec![layout_one_pane(), status_with_plugin_surface()], &keys);
    assert!(painted_contains(&painted, "style file manager"), "{painted:?}");
    assert!(!painted_contains(&painted, "파일 관리자"), "{painted:?}");
}

/// 영어 팔레트의 설명과 탭 이름에 한글이 남지 않는다(pytmux-971).
#[test]
fn the_english_palette_has_no_korean_left() {
    let hangul = |s: &str| s.chars().any(|c| ('가'..='힣').contains(&c));
    let fixture: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/categories.json")).unwrap();
    let tools = fixture["plugin_commands"].as_array().unwrap();
    assert!(base::PALETTE.len() > 100 && tools.len() > 10, "잴 것이 없다");
    let _en = base::i18n::locale_guard("en");
    let mut left: Vec<String> = base::PALETTE
        .iter()
        .map(|e| (e.name, core_palette_desc(e.name, e)))
        .filter(|(_, d)| hangul(d))
        .map(|(n, d)| format!("{n}: {d}"))
        .collect();
    let cats = tools.iter().map(|c| c["cat"].as_str().unwrap()).chain(base::PALETTE.iter().map(|e| e.cat));
    for cat in cats.collect::<std::collections::BTreeSet<_>>() {
        if hangul(tc("cat", cat)) {
            left.push(format!("탭 {cat}"));
        }
    }
    assert!(left.is_empty(), "영어가 없다: {left:#?}");
}

#[test]
fn server_tool_descriptions_follow_the_palette_locale() {
    let fixture: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/categories.json")).unwrap();
    let commands = fixture["plugin_commands"].as_array().unwrap();
    for (name, english_start, description_query) in [
        ("ncd", "Directory tree", "norton"),
        ("mdir", "Mdir III style file manager", "multi-column"),
        ("ime-autoswitch", "IME auto-switch", "keyboard"),
        ("custom-tool", "서버의 사용자 도구", "custom-tool"),
    ] {
        let command = commands
            .iter()
            .find(|command| command["name"] == name)
            .cloned()
            .unwrap_or_else(|| {
                assert_eq!(name, "custom-tool", "픽스처에 도구가 없다");
                serde_json::json!({"name": name, "desc": "서버의 사용자 도구", "cat": "탐색"})
            });
        let korean = command["desc"].as_str().unwrap();
        let paint = |locale, query: &str| {
            let status = serde_json::from_value(serde_json::json!({
                "t": "status",
                "windows": [{"index": 0, "name": "하나", "active": true}],
                "plugin_surface": {"commands": [command]}
            }))
            .unwrap();
            let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
            keys.extend(query.chars().map(|c| (Key::Char(c), Mods::NONE)));
            base::i18n::with_locale(locale, || painted_after(vec![layout_one_pane(), status], &keys))
        };

        for query in [name, description_query] {
            let painted = paint("en", query);
            assert!(
                painted_contains(&painted, english_start),
                "{name} ({query}): 영어 설명이 팔레트에 없다: {painted:?}"
            );
        }
        let painted = paint("ko", name);
        assert!(
            painted_contains(&painted, korean.split(" — ").next().unwrap()),
            "{name}: 서버가 보낸 한국어 설명이 팔레트에 없다: {painted:?}"
        );
    }
}

/// 옛 서버(토큰 은퇴 B1 이전 · git e8b56693)가 부는 기능 표면의 모양 — `tooltable` 그 판의 줄을
/// 옮겼다(은퇴한 이름 + 산 이름 대조군). 이 서버는 은퇴한 이름을 **아직 안다**.
fn status_from_an_old_server() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [
                {"name": "claude-token-log", "desc": "Claude 토큰 사용량 팝업 — 기간(시/일/주/월)", "cat": "Claude"},
                {"name": "claude-token-sync", "desc": "여러 머신 간 Claude 토큰 사용량 동기화 — status", "cat": "Claude"},
                {"name": "model", "desc": "모델·컨텍스트 변경 팝업", "cat": "Claude"},
                {"name": "auto-retry", "desc": "전송 에러 시 1분 뒤 '계속' 자동 주입", "cat": "Claude"},
                {"name": "usage-view", "desc": "Claude 사용 한도 + 다음 리셋 카운트다운 화면", "cat": "Claude"},
                {"name": "claude-detail", "desc": "Claude 플랜 전문·거부 사유 판", "cat": "Claude"},
                {"name": "capture-output", "desc": "패널 출력 캡처 토글 [on|off]", "cat": "모니터"},
                {"name": "mdir", "desc": "파일 관리자", "cat": "탐색"}
            ],
            "noarg": ["claude-token-log", "claude-detail", "capture-output", "usage-view", "mdir"],
            "menu_items": [{"key": "clock-mode", "label": "시계 모드 토글"}],
            "settings": [
                {"key": "claude-settings", "cat": "Claude", "type": "link", "link": "claude-settings"},
                {"key": "model", "cat": "Claude", "type": "link", "link": "model"},
                {"key": "claude-token-log", "cat": "Claude", "type": "link", "link": "claude-token-log"}
            ],
            "setting_cats": ["Claude"],
            "pane_scoped": ["usage-view", "clock-mode"],
            "command_options": [
                {"name": "auto-retry", "choices": [["토글", ""], ["켜기", "on"], ["끄기", "off"]], "state": "claude_auto_retry"},
                {"name": "capture-output", "choices": [["토글", ""], ["켜기", "on"], ["끄기", "off"]], "state": ""},
                {"name": "claude-auto-yes", "choices": [["토글", ""], ["켜기", "on"], ["끄기", "off"]], "state": "claude_auto_yes"}
            ]
        }
    }))
    .unwrap()
}

/// 입력 세 경로에서 토큰 명령은 미등록이고 REC는 로컬 안내를 표시한다.
#[test]
fn removed_token_names_and_rec_keep_their_command_line_behavior() {
    type Road = fn(&mut SessionView, &str);
    let roads: [(&str, Road); 3] = [
        ("팔레트에 친 줄", |v, line| {
            v.handle_key(Key::Escape, Mods::NONE);
            v.pump_headless();
            v.handle_key(Key::Char(':'), Mods::NONE);
            v.pump_headless();
            for c in line.chars() {
                v.handle_key(Key::Char(c), Mods::NONE);
                v.pump_headless();
            }
            v.handle_key(Key::Enter, Mods::NONE);
        }),
        ("명령 줄", |v, line| {
            assert_eq!(v.run_command_line(line), line == "capture-output on");
        }),
        ("bind F8", |v, line| {
            v.config.binds = base::Config::parse(&format!("bind -n F8 {line}")).binds;
            v.handle_key(Key::Function(8), Mods::NONE);
        }),
    ];
    let cases = [
        ("claude-token-log", None),
        ("claude-token-sync status", None),
        ("capture-output on", Some(base::cmdline::RETIRED_REC_NOTICE)),
        ("model", None),
    ];
    for (road_name, road) in roads {
        for (line, notice) in cases {
            let (mut view, tx, sent) = harness();
            for msg in [layout_one_pane(), status_from_an_old_server()] {
                tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
            }
            view.pump_headless();
            sent.lock().unwrap().clear();
            let before = view.state.notices().len();
            road(&mut view, line);
            view.pump_headless();
            let out = sent.lock().unwrap().clone();
            let to_server: Vec<&Outgoing> = out
                .iter()
                .filter(|o| {
                    matches!(o, Outgoing::Command(_) | Outgoing::Input(_) | Outgoing::InputToPane { .. })
                })
                // 풀리지 않는 줄을 묶은 키는 안 묶은 키와 같다 — F8 그 자체가 패널로 간다.
                .filter(|o| {
                    !(road_name == "bind F8"
                        && notice.is_none()
                        && matches!(o, Outgoing::Input(b) if b.as_slice() == b"\x1b[19~"))
                })
                .collect();
            assert!(
                to_server.is_empty(),
                "[{road_name}] {line}: 은퇴한 명령이 서버로 나갔다(옛 서버는 그 기능을 돌린다): {to_server:?}"
            );
            let new: Vec<String> =
                view.state.notices().skip(before).map(|n| n.text.clone()).collect();
            assert_eq!(
                new,
                notice.into_iter().map(|text| t(text).to_owned()).collect::<Vec<_>>(),
                "[{road_name}] {line}: 정본 은퇴 안내가 한 줄 떠야 한다"
            );
        }
    }
}

/// 옛 서버가 기능 표면에 실은 은퇴한 이름은 **팔레트·선택지·`:settings` 링크에서 빠진다**
/// (pytmux-934) — 정본 클라는 제 판의 기능 표를 읽으니 옛 서버에 붙어도 그 줄을 안 싣는다.
/// 양성 대조군: 같은 표면의 산 이름(`claude-detail`·`mdir`·`claude-auto-yes`)은 남는다.
///
/// 뮤테이션: `session.rs` 의 `drop_retired` 를 건너뛰면(원표면 그대로) 떨어진다.
#[test]
fn an_old_server_s_retired_feature_commands_leave_the_palette() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), status_from_an_old_server()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let surface = view.state.plugin_surface();
    let names: Vec<&str> = surface.commands.iter().map(|c| c.name.as_str()).collect();
    assert_eq!(names, ["claude-detail", "mdir"], "팔레트에 남는 기능 명령");
    assert_eq!(surface.noarg, ["claude-detail", "mdir"]);
    let options: Vec<&str> = surface.command_options.iter().map(|o| o.name.as_str()).collect();
    assert_eq!(options, ["claude-auto-yes"], "선택지 명령");
    assert!(surface.settings.is_empty(), "은퇴한 화면으로 가는 링크 줄: {:?}", surface.settings);
    assert!(surface.setting_cats.is_empty(), "줄이 다 빠진 분류는 빈 세로탭이 된다");
    assert_eq!(surface.menu_items.len(), 1, "은퇴와 무관한 메뉴 줄은 그대로");
    assert_eq!(view.state.plugin_pane_scoped(), ["clock-mode"]);

    // 그린 팔레트로도 잰다 — 이름을 쳐서 좁힌다.
    let shown = |typed: &str| {
        let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
        keys.extend(typed.chars().map(|c| (Key::Char(c), Mods::NONE)));
        painted_after(vec![layout_one_pane(), status_from_an_old_server()], &keys)
    };
    let painted = shown("claude-token");
    assert!(!painted_contains(&painted, "claude-token-sync"), "{painted:?}");
    assert!(!painted_contains(&painted, "여러 머신 간"), "옛 설명문이 떴다: {painted:?}");
    let painted = shown("claude-de");
    assert!(painted_contains(&painted, "claude-detail"), "대조군이 안 떴다: {painted:?}");
}

/// 서버가 준 메뉴 줄이 **메뉴 계층 안에** 뜨나(설계 P2).
///
/// 종전에는 이 두 줄이 정적 표에 손으로 적혀 있었다 — 그러면 서버가 그 플러그인을 안
/// 실어도 화면에 남고(delete-to-disable 이 우리 쪽에서만 거짓), 새 플러그인이 낸 줄은
/// 영영 안 뜬다.
#[test]
fn f10_paints_the_menu_bar_and_opens_the_selected_dropdown() {
    let f10 = [(Key::Function(10), Mods::NONE)];
    let split = "패널 분할 │ (좌우)";
    let closed = painted_after(vec![layout_one_pane()], &f10);
    for label in ["패널", "레이아웃", "탭", "pytmux"] {
        assert!(closed.iter().any(|text| text == label), "{label}: {closed:?}");
    }
    assert!(!painted_contains(&closed, split), "F10 에 목록까지 열렸다");

    let mut keys = f10.to_vec();
    keys.push((Key::Down, Mods::NONE));
    painted_scene(vec![layout_one_pane()], &keys, move |scene| {
        let bounds = |label| scene.painted_texts().find(|text| text.text == label).unwrap().bounds;
        let pane = bounds("패널");
        let pytmux = bounds("pytmux");
        let row = bounds(split);
        assert!(pane.origin_y() < 26. && pytmux.origin_y() < 26.);
        assert!(row.origin_y() >= 26. && row.origin_x() < pane.origin_x());
        assert!(pane.origin_x() < pytmux.origin_x());
        let rects: Vec<_> = scene.layers().flat_map(|layer| layer.rects.iter()).collect();
        use warpui::elements::Fill;
        assert!(rects.iter().any(|r| matches!(r.background, Fill::Solid(c) if c == theme::ELEV)
            && r.bounds.origin_y() == 0. && r.bounds.width() == 800.));
        assert!(!rects.iter().any(|r| matches!(r.background, Fill::Solid(c) if c == theme::DIM_SCRIM)));
    });

    keys.push((Key::Right, Mods::NONE));
    painted_scene(vec![layout_one_pane()], &keys, |scene| {
        let bounds = |label| scene.painted_texts().find(|text| text.text == label).unwrap().bounds;
        let layout = bounds("레이아웃").center();
        let pane = bounds("패널").center();
        let is_selected = |point| scene.layers().flat_map(|layer| layer.rects.iter()).any(|r| {
            matches!(r.background, warpui::elements::Fill::Solid(c) if c == palette::SELECTED_BG)
                && r.bounds.contains_point(point)
        });
        assert!(is_selected(layout) && !is_selected(pane));
        let row = bounds("레이아웃 프리셋…");
        assert!(row.origin_x() > pane.x() && row.origin_y() >= 26.);
    });
}

#[test]
fn the_menu_routes_clicks_and_hover_and_scrolls_in_a_short_window() {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::{Event, ModifiersState};
    use warpui_core::presenter::DispatchedActionKind;

    warpui::App::test((), move |mut app| async move {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.config.mouse = true;
        view.handle_key(Key::Function(10), Mods::NONE);
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            let size = vec2f(300., 110.);
            let paint = |presenter: &mut Presenter, ctx: &mut AppContext| {
                presenter.invalidate(invalidation.clone(), ctx);
                presenter.build_scene(size, 1., None, ctx)
            };
            let down = |position| Event::LeftMouseDown {
                position,
                modifiers: ModifiersState::default(),
                click_count: 1,
                is_first_mouse: false,
            };
            let dispatch = |presenter: &mut Presenter, ctx: &mut AppContext, event| {
                let result = presenter.dispatch_event(event, ctx);
                assert!(result.handled);
                for action in &result.actions {
                    if let DispatchedActionKind::Typed(action) = &action.kind {
                        let action = action.as_ref().as_any().downcast_ref::<ViewAction>().unwrap();
                        handle.update(ctx, |view, vc| view.handle_action(action, vc));
                    }
                }
            };

            let scene = paint(&mut presenter, ctx);
            let label_at = |scene: &warpui_core::Scene, label| {
                scene.painted_texts().find(|text| text.text == label).unwrap().bounds.center()
            };
            let pane = label_at(&scene, "패널");
            dispatch(&mut presenter, ctx, down(pane));
            dispatch(&mut presenter, ctx, Event::LeftMouseUp {
                position: pane,
                modifiers: ModifiersState::default(),
            });
            handle.update(ctx, |view, _| assert!(view.screens.menu_list_open()));

            let scene = paint(&mut presenter, ctx);
            let pytmux = label_at(&scene, "pytmux");
            let move_to = |position| Event::MouseMoved {
                position,
                cmd: false,
                shift: false,
                is_synthetic: false,
            };
            let row = label_at(&scene, "패널 분할 │ (좌우)");
            dispatch(&mut presenter, ctx, move_to(row));
            dispatch(&mut presenter, ctx, move_to(pytmux));
            handle.update(ctx, |view, _| {
                assert_eq!(view.screens.menu_bar_index(), 3);
                assert!(view.screens.menu_list_open());
            });
            let scene = paint(&mut presenter, ctx);
            let dropdown = scene.layers().flat_map(|layer| layer.rects.iter())
                .find(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == theme::ELEV)
                    && r.bounds.origin_y() == 26.)
                .expect("풀다운 상자가 안 그려졌다").bounds;
            assert!((dropdown.max_x() - size.x()).abs() < 1.);
            assert!(dropdown.origin_x() < pytmux.x() && dropdown.max_y() <= size.y());
            let last = "서버 종료 (모든 탭/셸 종료)";
            assert!(!scene.painted_texts().any(|text| text.text == last));

            handle.update(ctx, |view, _| { view.handle_key(Key::End, Mods::NONE); });
            let scene = paint(&mut presenter, ctx);
            assert!(dropdown.contains_point(label_at(&scene, last)));

            let outside = vec2f(2., 100.);
            dispatch(&mut presenter, ctx, down(outside));
            handle.update(ctx, |view, _| {
                assert_eq!(view.screens.top(), Some(Screen::Menu));
                assert!(!view.screens.menu_list_open());
            });
            let _ = paint(&mut presenter, ctx);
            dispatch(&mut presenter, ctx, down(outside));
            handle.update(ctx, |view, _| assert_eq!(view.screens.top(), None));
        });
    });
}

#[test]
fn enter_runs_the_painted_menu_item() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    for key in [Key::Function(10), Key::Down, Key::Enter] {
        view.handle_key(key, Mods::NONE);
    }
    view.pump_headless();
    assert_eq!(view.screens.top(), None);
    let out = sent.lock().unwrap();
    assert!(out.iter().any(|o| matches!(
        o, Outgoing::Command(Command::Split { horizontal: true, .. })
    )), "{out:?}");
}

#[test]
fn colon_menu_opens_the_menu_bar() {
    let mut keys = colon_typed("menu");
    keys.push((Key::Enter, Mods::NONE));
    let painted = painted_after_setup(vec![layout_one_pane()], &keys, |view| {
        assert_eq!(view.screens.top(), Some(Screen::Menu));
        assert!(!view.screens.menu_list_open());
    });
    assert!(painted.iter().any(|text| text == "pytmux"));
}

#[test]
fn plugin_menu_rows_come_from_the_server() {
    // prefix Enter 로도 같은 막대를 연다.
    let mut keys = vec![(Key::Char('b'), Mods::CTRL), (Key::Enter, Mods::NONE)];
    let messages = || vec![layout_one_pane(), status_with_plugin_surface()];
    let painted = painted_after(messages(), &keys);
    assert!(painted.iter().any(|text| text == "도구"), "{painted:?}");
    assert!(!painted_contains(&painted, "파일 관리자 ▤"));

    // 패널 → 레이아웃 → 탭 → 도구(옛 «플러그인» · D6). 목록을 펴면 서버가 준 문구가 보인다.
    keys.extend([(Key::Right, Mods::NONE); 3]);
    keys.push((Key::Down, Mods::NONE));
    let inside = painted_after(messages(), &keys);
    assert!(painted_contains(&inside, "파일 관리자 ▤"), "{inside:?}");

    let (mut view, tx, sent) = harness();
    for msg in messages() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    for (key, mods) in keys.into_iter().chain([(Key::Enter, Mods::NONE)]) {
        view.handle_key(key, mods);
    }
    view.pump_headless();
    assert_eq!(view.screens.top(), None);
    assert!(sent.lock().unwrap().iter().any(|o| matches!(
        o, Outgoing::Command(Command::PluginOpen { name, args }) if name == "mdir" && args.is_empty()
    )));
}

/// 기여가 없으면 **그룹 자체가 없다**(delete-to-disable 이 화면에서도 먹는다).
#[test]
fn no_plugin_contributions_means_no_plugin_group() {
    let painted = painted_after(vec![layout_one_pane()], &[(Key::Function(10), Mods::NONE)]);
    assert!(!painted.iter().any(|text| text == "도구"), "{painted:?}");
    assert!(painted.iter().any(|text| text == "탭"), "{painted:?}");
}

/// 서버가 준 설정 줄과 **그 분류 탭**이 설정 화면에 서나(설계 P2).
#[test]
fn plugin_settings_show_up_with_their_own_sidebar_tab() {
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [],
            "noarg": [],
            "menu_items": [],
            // (종전 예였던 `claude-settings` 링크는 pytmux-882 에서 걷었다 — 그 팝업에서 남은
            //  토글 하나가 제 줄로 선다.)
            "settings": [{"key": "claude-auto-yes", "cat": "Claude", "type": "bool"}],
            "setting_cats": ["Claude"]
        }
    }))
    .unwrap();
    // 설정 화면은 팔레트로 연다(전용 키가 없다). 그 뒤 **마지막 분류**로 간다 —
    // 코어 다섯 뒤가 플러그인 분류다.
    let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("settings".chars().map(|c| (Key::Char(c), Mods::NONE)));
    keys.push((Key::Enter, Mods::NONE));
    keys.extend(std::iter::repeat_n((Key::Tab, Mods::NONE), 5));
    let painted = painted_after(vec![layout_one_pane(), status], &keys);
    assert!(
        painted_contains(&painted, "Claude"),
        "플러그인 분류 탭이 사이드바에 없다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "auto 모드에서 yes/no 자동 «예»"),
        "플러그인 설정 줄이 화면에 없다: {painted:?}"
    );
}

/// 우리가 **네이티브로 든 이름**은 팔레트에 두 번 서지 않는다(P1 이 두 줄로 만들었다).
#[test]
fn a_natively_handled_plugin_command_is_not_listed_twice() {
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [{"name": "clock-mode", "desc": "서버가 준 설명", "cat": "설정/기타"}],
            "noarg": ["clock-mode"], "menu_items": [], "settings": [], "setting_cats": []
        }
    }))
    .unwrap();
    let painted = painted_after(
        vec![layout_one_pane(), status],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Char(':'), Mods::NONE),
            (Key::Char('c'), Mods::NONE),
            (Key::Char('l'), Mods::NONE),
            (Key::Char('o'), Mods::NONE),
            (Key::Char('c'), Mods::NONE),
            (Key::Char('k'), Mods::NONE),
        ],
    );
    // ⚠ 한 줄이 **세 칸**으로 갈려 그려진다(§10-21ⓞ) — 이름 칸은 그 이름 하나뿐이다.
    //   종전처럼 `"clock-mode "` 로 시작하는 **한 덩이**를 찾으면 이제 아무것도 안 걸려
    //   단언이 뜻을 잃는다(칸을 나눈 CL 에서 여기가 먼저 울었다).
    let rows = painted.iter().filter(|piece| piece.as_str() == "clock-mode").count();
    assert_eq!(rows, 1, "같은 이름이 팔레트에 두 줄 섰다: {painted:?}");
}

#[test]
fn a_frame_without_the_surface_keeps_the_previous_one() {
    // 델타에는 이 키가 없다. 그때 목록을 지우면 플러그인 기여가 **매 틱 깜빡인다**.
    let mut state = SessionState::new();
    state.apply(status_with_plugin_surface());
    assert_eq!(state.plugin_surface().commands.len(), 1);
    let delta: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "하나", "active": true}]
    }))
    .unwrap();
    state.apply(delta);
    assert_eq!(
        state.plugin_surface().commands.len(),
        1,
        "델타 한 장에 플러그인 기여가 사라졌다"
    );
}

// ── G1 측정 — 이 **뷰**가 액션마다 실제로 무엇을 하나 ────────────────────────────
//
// 왜 이 오라클이 필요한가(`CLIENT_PRODUCT_SET_2026-08-01.md` §4-G1):
//
// 패리티 래칫의 칸은 2026-08-01 에 **GUI 하나**가 됐는데, 값은 *정본 대 Rust 쪽 아무 뷰*
// 시절 것을 물려받았다 — 즉 지워진 TUI 에만 있던 `Done` 이 섞여 있을 수 있고, 그 상태로는
// 표의 숫자가 "GUI 가 다 된다"는 **거짓말**이 된다. 표를 눈으로 다시 훑는 것은 189줄짜리
// 손번역이라 같은 부류의 부채를 하나 더 만든다.
//
// 그래서 기계로 잰다: **액션 전수**(`base::keymap::all_actions`)를 이 뷰에 먹이고, 뷰가
// 아무 일도 안 하는 것을 센다. `apply_action` 은 화면을 열거나 명령을 밀면 `true` 이고,
// 둘 다 아니면 `false` 다 — 그 `false` 가 곧 "이 클라에서는 없는 기능"이다.
//
// 예외 목록이 이 측정의 **결과**다. 목록이 이유와 함께 정확·정렬이라야 하므로, 새로 죽는
// 액션이 생기면 같은 CL 에서 여기 적히거나 고쳐진다.

/// 뷰가 **아무 일도 안 하는** 액션과 그 이유.
///
/// 셋 다 "GUI 가 못 한다"가 아니라 **다른 입구로만 뜻이 생긴다**는 뜻이다. 그래도 목록에
/// 두는 이유는 하나다: 여기 없으면 조용히 죽은 액션이 늘어난다.
static NO_OP_ACTIONS: &[(&str, &str)] = &[
    ("EnterScroll", "액션이 아니라 **모드 전이**로 처리된다(`KeyOutcome::ModeChanged`) — \
     서버 명령으로 옮기면 뷰마다 다르게 해석할 여지가 생긴다(`keys.rs` 주석)"),
    ("ToggleExpand", "블록 목록 데모 뷰의 것 — 세션 뷰에는 펼칠 목록이 없다"),
];

#[test]
fn every_action_does_something_in_this_view() {
    let mut dead: Vec<String> = Vec::new();
    for action in base::keymap::all_actions() {
        // 탭 셋짜리 세션으로 세운다 — `SelectTab(3)` 처럼 **대상이 있어야** 명령이 나는
        // 액션을 하네스 빈곤 때문에 "죽었다"로 세지 않으려는 것이다.
        let (mut view, tx, _sent) = harness();
        for msg in three_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        if !view.apply_action_for_test(action) {
            // 이름만 견준다 — `SelectTab(3)` 처럼 값을 든 액션은 값이 뜻이 아니다.
            dead.push(format!("{action:?}").split('(').next().unwrap_or("?").to_owned());
        }
    }
    dead.sort();
    dead.dedup();
    let known: Vec<String> =
        NO_OP_ACTIONS.iter().map(|(name, _)| (*name).to_owned()).collect();
    let mut sorted = known.clone();
    sorted.sort();
    assert_eq!(known, sorted, "NO_OP_ACTIONS 는 이름순이라야 한다");
    assert_eq!(
        dead, sorted,
        "이 뷰가 아무 일도 안 하는 액션이 달라졌다.\n\
         늘었다면 그 액션은 **이 클라에서 없는 기능**이다 — 배선하거나, 왜 다른 입구로만\n\
         뜻이 생기는지를 NO_OP_ACTIONS 에 적을 것(패리티 표의 Done 도 함께 볼 것)."
    );
}

// ── 화면 축 측정(2026-08-02p) — 액션 축(G1)을 **화면**으로 넓힌다 ────────────────
//
// 패리티 표의 화면 칸은 17줄인데 그 값도 손번역이었다(`parity.rs` Item 주석의 *"설정
// 36·화면 17 축은 아직 같은 강도로 안 쟀다"*). 여기서 재는 것은 액션 축과 같은 질문의
// 화면판이다: **이 화면을 열 길이 있나.**
//
// 그리기는 안 잰다 — `render_screen_panel` 이 와일드카드 없는 `match` 라 변형이 늘면
// 컴파일러가 먼저 운다. 반면 "여는 길"은 아무도 안 지킨다: 화면 하나를 enum 에 남긴 채
// 그것을 여는 액션만 지우면 표의 수는 그대로이고 사용자는 그 화면을 영영 못 본다.

/// 액션으로는 못 여는 화면과 **무엇이 여는가**.
///
/// 전부 "GUI 에 없다"가 아니라 **서버 회신이나 다른 화면이 연다**는 뜻이다. 목록에
/// 두는 이유는 액션 축과 같다: 여기 없으면 조용히 못 여는 화면이 늘어난다.
/// ⚠ 이 셋은 **잰 값이다.** 처음에는 여덟을 적었는데(물음·확인·인자 화면 따위) 재
/// 보니 다섯은 액션이 이미 연다 — 손으로 적은 목록이 그만큼 틀렸다는 뜻이고, 이 축을
/// 기계로 재는 이유가 그것이다.
static NOT_OPENED_BY_AN_ACTION: &[(&str, &str)] = &[
    ("MergeRemote", "원격 탭 **목록이 와야** 고를 것이 있다(서버 회신이 연다)"),
    (
        "SavedLayouts",
        "`Action::LoadTabLayout` 은 `list_layouts` 를 **묻기만** 한다 — 판은 `layouts` 회신이 \
         오고 그것을 기다리고 있을 때만 연다(pytmux-623 · 정본 `_want_layouts` 와 같은 게이트)",
    ),
    (
        "SearchResults",
        "`Action::SearchAll` 은 **물음**(`Prompt::SearchAll`)만 연다 — 결과 판은 \
         `search_results` 회신이 오고 그 회신을 기다리고 있을 때만 연다(pytmux-27, \
         정본 `_want_search_all` 과 같은 게이트)",
    ),
    // `ShellOutput` 은 이제 액션이 연다 — 인자 없는 `display-popup` 의 사용법 판(pytmux-664 ②).
    // `run-shell` 결과도 같은 판이다(결과가 온 뒤에 연다).
    ("SpecView", "서버가 준 화면 스펙(와이어 `plugin_screen`)이 연다"),
];

#[test]
fn every_screen_has_a_way_to_open_it() {
    // 액션 전수를 먹여 **열린 화면의 집합**을 모은다(G1 과 같은 하네스·같은 세션).
    let mut opened: Vec<String> = Vec::new();
    for action in base::keymap::all_actions() {
        let (mut view, tx, _sent) = harness();
        for msg in three_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.apply_action_for_test(action);
        if let Some(screen) = view.screens.top() {
            opened.push(format!("{screen:?}"));
        }
    }
    let mut unreachable: Vec<String> = base::screens::Screen::all()
        .iter()
        .map(|s| format!("{s:?}"))
        .filter(|name| !opened.contains(name))
        .collect();
    unreachable.sort();
    let mut known: Vec<String> =
        NOT_OPENED_BY_AN_ACTION.iter().map(|(n, _)| (*n).to_owned()).collect();
    known.sort();
    assert_eq!(
        known,
        NOT_OPENED_BY_AN_ACTION.iter().map(|(n, _)| (*n).to_owned()).collect::<Vec<_>>(),
        "NOT_OPENED_BY_AN_ACTION 은 이름순이라야 한다"
    );
    assert_eq!(
        unreachable, known,
        "액션으로 열리는 화면이 달라졌다.\n\
         늘었다면 그 화면은 **이 클라에서 열 길이 없다** — 액션을 배선하거나, 무엇이 여는지를\n\
         NOT_OPENED_BY_AN_ACTION 에 적을 것(패리티 표의 화면 칸도 함께 볼 것)."
    );
    // 빈 결과가 통과로 보이지 않게 — 아무 화면도 안 열렸다면 위 비교는 공허하다.
    assert!(opened.len() > 5, "액션이 연 화면이 너무 적다: {opened:?}");
}

// ── 플러그인 화면(Tier C · P4) — 스펙이 판이 되고, 고른 줄이 서버로 돌아간다 ────────

fn plugin_list_screen() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4changes", "kind": "list",
        "title": "Perforce submitted changelists",
        "hint": "(↑↓ 이동 · Enter 상세 · Esc 닫기)",
        "rows": [
            {"key": "68995", "label": "68995  플러그인 호환 P2", "cols": ["woojinkim", "08/01"]},
            {"key": "68997", "label": "68997  열린 항목 둘", "cols": ["woojinkim", "08/01"]}
        ],
        "selected": 0, "note": "", "keys": {"enter": "describe"}
    }))
    .unwrap()
}

#[test]
fn a_plugin_screen_spec_becomes_a_panel() {
    let painted = painted_after(vec![layout_one_pane(), plugin_list_screen()], &[]);
    assert!(
        painted_contains(&painted, "68995  플러그인 호환 P2"),
        "서버가 준 목록이 안 그려졌다: {painted:?}"
    );
    // 부가 칸도 그린다(정본 목록 화면과 같은 짜임).
    assert!(painted_contains(&painted, "woojinkim"), "부가 칸이 없다: {painted:?}");
}

/// 판의 **제목과 안내는 스펙의 것**이다 — 어느 판을 열었는지 화면이 말해야 한다.
///
/// P4~P6 동안 여기가 빠져 있어 `mdir`·`ncd`·`p4changes` 가 전부 `플러그인 화면` 이라는
/// 한 제목으로 떴다(`base::screens` 주석은 "뷰가 스펙으로 덮어 그린다"고 적어 뒀는데
/// 그 덮는 자리가 없었다 — 2026-08-02 라이브에서 드러났다).
#[test]
fn the_spec_names_the_panel_not_us() {
    let painted = painted_after(vec![layout_one_pane(), plugin_list_screen()], &[]);
    assert!(
        painted_contains(&painted, "Perforce submitted changelists"),
        "스펙 제목이 안 보인다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "Enter 상세"),
        "스펙 안내가 안 보인다: {painted:?}"
    );
    assert!(
        !painted_contains(&painted, "서버 화면"),
        "폴백 제목이 스펙을 덮었다: {painted:?}"
    );
}

#[test]
fn choosing_a_row_sends_back_its_key_not_its_position() {
    // 자리(번호)만 보내면 목록이 바뀔 때 엉뚱한 줄이 열린다 — 그 줄의 **뜻**을 보낸다.
    let sent = sent_after(
        vec![layout_one_pane(), plugin_list_screen()],
        &[(Key::Down, Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("plugin_action 이 안 나갔다: {frames:?}"));
    assert_eq!(action["id"], "p4changes");
    // 액션 이름의 칸은 `do` 다 — `action` 은 명령 디스패처의 것이다.
    assert_eq!(action["do"], "describe");
    assert_eq!(action["input"], "68997", "고른 줄의 key 가 아니다: {action:?}");
}

#[test]
fn a_plugin_command_goes_to_the_server_by_name_not_by_our_guess() {
    // ★ 계약이 바뀌었다(pytmux-35). P1~P2 에서는 알림만 남았고, 그 뒤로는 **전부**
    //   `plugin_open`("화면을 다오")이었다 — 그래서 상태를 바꾸는 명령이 통째로 죽어
    //   있었다(팔레트에 보이는데 안 먹는 줄 열여덟).
    //
    //   이제 **이름만 보낸다**(`plugin_cmd`). 어느 갈래인지는 플러그인이 알고, 그 표를
    //   우리가 들면 서버와 갈린다 — 갈린 순간 명령은 조용히 죽는다.
    //   화면인 이름(`mdir`)도 같은 길로 간다: 서버가 화면 경로로 넘어간다.
    let sent = sent_after(
        vec![layout_one_pane(), status_with_plugin_surface()],
        &[
            (Key::Escape, Mods::NONE),
            (Key::Char(':'), Mods::NONE),
            (Key::Char('m'), Mods::NONE),
            (Key::Char('d'), Mods::NONE),
            (Key::Char('i'), Mods::NONE),
            (Key::Char('r'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let open = frames
        .iter()
        .find(|f| f["action"] == "plugin_cmd")
        .unwrap_or_else(|| panic!("plugin_cmd 가 안 나갔다: {frames:?}"));
    assert_eq!(open["name"], "mdir");
    // ⚠ **우리가 갈래를 정하지 않는다**는 것이 이 오라클의 요점이다 — 화면인 이름에도
    //    `plugin_open` 을 직접 치지 않는다(치면 상태형 이름에서 다시 죽는다).
    assert!(
        !frames.iter().any(|f| f["action"] == "plugin_open"),
        "갈래를 클라가 정했다: {frames:?}"
    );
}

#[test]
fn esc_from_the_detail_goes_back_to_the_list_without_asking_the_server() {
    // 상세에서 한 판 물러나면 **방금 보던 목록**이 그대로 있어야 한다(서버에 다시 물으면
    // p4 를 또 부르고 그 사이 목록이 달라진다).
    let detail: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4changes", "kind": "text",
        "title": "CL 68995", "hint": "(↑↓ 스크롤 · Esc 목록으로)",
        "text": "Change 68995 by woojinkim\n\t플러그인 호환 P2", "note": "", "keys": {}
    }))
    .unwrap();
    let painted = painted_after(
        vec![layout_one_pane(), plugin_list_screen(), detail],
        &[(Key::Escape, Mods::NONE)],
    );
    assert!(
        painted_contains(&painted, "68995  플러그인 호환 P2"),
        "Esc 뒤 목록으로 안 돌아왔다: {painted:?}"
    );
}

/// 끊김 사유를 받아 적는 로거 — 아래 한 시험만 쓴다(pytmux-390).
///
/// `log` 의 전역 로거는 **프로세스에 하나뿐**이라 걸기는 한 번뿐이다. 그래서 받아 적기만
/// 하고 판정은 시험이 한다 — 다른 시험이 뱉은 줄이 섞여도 사유 글로 골라내면 된다.
static ENDED_RECORDS: std::sync::Mutex<Vec<(log::Level, String)>> =
    std::sync::Mutex::new(Vec::new());

struct CaptureLog;

impl log::Log for CaptureLog {
    fn enabled(&self, _meta: &log::Metadata) -> bool {
        true
    }
    fn log(&self, record: &log::Record) {
        if let Ok(mut out) = ENDED_RECORDS.lock() {
            out.push((record.level(), record.args().to_string()));
        }
    }
    fn flush(&self) {}
}

#[test]
fn the_reason_a_link_ended_reaches_the_log_not_just_the_screen() {
    // ⛔ 이 자가 없으면 리팩터가 `log::error!` 를 지우거나 `debug!` 로 내려도 **아무 시험이
    //    안 운다**(pytmux-390). 그러면 증상은 오류가 아니라 **침묵으로 되돌아가는 것**이라,
    //    다음 사람은 「로그가 없네」를 「안 끊겼네」로 읽는다 — 이 저장소가 pytmux-171 에서
    //    한 번 치른 값이다(제보자는 `--frame-dump` 그림에서 눈으로 보고서야 알았다).
    //
    // 재는 것 셋: ⑴ 레코드가 났나 ⑵ 수준이 `Error` 인가(기본 로그 수준에서도 보여야
    // 한다) ⑶ **사유 문자열이 실렸나**(사유 없는 "끊겼다"는 진단이 아니다).
    static CAPTURE: CaptureLog = CaptureLog;
    log::set_logger(&CAPTURE)
        .expect("전역 로거를 못 걸었다 — 이 자는 «못 쟀다»이지 통과가 아니다");
    log::set_max_level(log::LevelFilter::Trace);

    let (mut view, tx, _sent) = harness();
    // 실제로 났던 사유 그대로(pytmux-171 의 길이 프레임 오독).
    let reason = "Frame too large: 1684217948 bytes (limit 67108864)";
    tx.send(LinkEvent::Ended(reason.into())).unwrap();
    view.pump_headless();

    let records = ENDED_RECORDS.lock().unwrap().clone();
    let hit = records
        .iter()
        .find(|(_, msg)| msg.contains("1684217948"))
        .unwrap_or_else(|| {
            panic!("끊김 사유가 로그에 안 남았다 — 화면 밖에는 자취가 없다: {records:?}")
        });
    assert_eq!(
        hit.0,
        log::Level::Error,
        "끊김이 기본 로그 수준 아래로 내려갔다 — `RUST_LOG` 를 미리 켠 사람만 본다: {hit:?}"
    );
}

#[test]
fn the_text_panel_stops_scrolling_at_the_end_instead_of_running_away() {
    // 제보(pytmux-184 ⑵ · 스크린샷 3장): `/usage` 팝업에서 아래 방향키를 계속 누르면
    // 내용이 사라지고 빈 칸만 남았다. 그리는 쪽이 `min(max_scroll)` 을 매기면서
    // **판이 비는 것**은 멎었지만, core 의 `scroll` 은 그대로 자란다 — 그러면 끝에서
    // 더 누른 만큼 `↑` 가 헛돈다(그림은 그대로인데 키가 안 먹는 것으로 보인다).
    //
    // ⛔ 재는 것은 「끝에서 ↑ 한 번이 곧바로 한 줄을 되돌리나」다. 값을 안 보고 **그림**을
    //    보는 이유: 자르는 자리가 어디든(뷰든 core 든) 사용자가 겪는 것은 이 한 가지다.
    let body: String = (1..=40).map(|n| format!("L{n:02}
")).collect();
    let long: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-usage-view", "kind": "text",
        "title": "Claude usage limit (/usage)", "hint": "(↑↓ 스크롤 · Esc 닫기)",
        "text": body, "note": "", "keys": {}
    }))
    .unwrap();
    // 끝을 한참 넘겨 내려간다(PgDn 한 번이 10줄 · 판 예산은 그보다 작다).
    let deep: Vec<(Key, Mods)> = std::iter::repeat_n((Key::PageDown, Mods::NONE), 10).collect();
    let mut deep_then_up = deep.clone();
    deep_then_up.push((Key::Up, Mods::NONE));

    let at_end = painted_after(vec![layout_one_pane(), long.clone()], &deep);
    let after_up = painted_after(vec![layout_one_pane(), long], &deep_then_up);

    assert!(
        at_end.iter().any(|t| t.contains("L40")),
        "끝까지 내려갔는데 마지막 줄이 안 보인다 — 판이 비었거나 상한이 틀렸다: {at_end:?}"
    );
    assert_ne!(
        at_end, after_up,
        "끝에서 `↑` 가 헛돌았다 — 넘긴 만큼 눌러야 움직인다(pytmux-184 ⑵)"
    );
}

#[test]
fn a_text_panel_that_fits_does_not_move_when_you_press_down() {
    // ⛔ **제보의 화면은 이것이었다**(pytmux-184 ⑵ · 스크린샷 3장): *"내용이 화면 안에 다
    //    들어가 스크롤이 필요 없는데도 아래 방향키를 누르면 스크롤되어 내용이 사라지고
    //    빈 칸만 남는다."* 형제 오라클
    //    (`the_text_panel_stops_scrolling_at_the_end_instead_of_running_away`)은 **긴 글**로
    //    「끝에서 ↑ 가 헛도나」를 재는데, 그것은 제보의 화면이 아니다 — 그 판은 애초에
    //    끝이 없다(다 보인다). 상한이 `lines - budget` 이라 그 값이 0 으로 포화되는지는
    //    **짧은 글로만** 재진다.
    //
    // ⛔ 값이 아니라 **그림**을 본다(형제와 같은 이유): 자르는 자리가 뷰든 core 든
    //    사용자가 겪는 것은 「눌렀는데 화면이 달아나나」 하나다.
    let body: String = (1..=4).map(|n| format!("줄{n}\n")).collect();
    let short: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-usage-view", "kind": "text",
        "title": "Claude usage limit (/usage)", "hint": "(↑↓ 스크롤 · Esc 닫기)",
        "text": body, "note": "", "keys": {}
    }))
    .unwrap();

    let rest = painted_after(vec![layout_one_pane(), short.clone()], &[]);
    let downs: Vec<(Key, Mods)> = std::iter::repeat_n((Key::Down, Mods::NONE), 12)
        .chain(std::iter::repeat_n((Key::PageDown, Mods::NONE), 3))
        .collect();
    let after = painted_after(vec![layout_one_pane(), short], &downs);

    assert!(
        rest.iter().any(|t| t.contains("줄4")),
        "이 오라클의 전제가 깨졌다 — 짧은 글이 판 안에 다 안 들어간다: {rest:?}"
    );
    assert_eq!(
        rest, after,
        "다 보이는 판이 ↓·PgDn 에 움직였다 — 제보의 그 화면이다(pytmux-184 ⑵)"
    );
}

#[test]
fn opening_debug_stats_asks_the_server_for_its_half() {
    // pytmux-382 — 서버 절반은 **물어야 온다**. 판을 여는 것이 곧 `debug_stats` 명령이다.
    // 이 오라클이 없으면 「판은 뜨는데 서버 줄이 영영 안 온다」가 조용히 통과한다
    // (호출부 오라클 — 값 만드는 함수만 재면 '호출 제거' 변이에 공허 통과한다).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(view.apply_action_for_test(Action::ShowDebugStats));
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::DebugStats))),
        "판을 열었는데 서버에 안 물었다: {out:?}"
    );
    assert_eq!(view.screens.top(), Some(Screen::DebugStats));
}

#[test]
fn the_debug_stats_reply_lands_in_the_view_and_the_panel_shows_it() {
    // 회신이 오기 전에는 「아직 답하지 않았다」 한 줄이고(0 이나 빈 표가 아니다), 오면
    // 서버 줄이 클라 줄 **아래**에 붙는다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(Action::ShowDebugStats);
    let before = view.debug_stats_lines();
    assert!(
        before.iter().any(|l| l.contains("서버가 아직 답하지 않았다")),
        "회신 전인데 기다린다는 말이 없다: {before:?}"
    );
    assert!(!before.iter().any(|l| l.contains("pid 4242")));
    let reply: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "debug_stats",
        "stats": {"pid": 4242, "python": "3.13.0", "uptime_s": 90000.0, "clients": 2,
                  "sessions": 1, "windows": 3, "panes": 4, "fds": 77,
                  "usage_probe": {"boot": 14.0, "panel": 10.1, "total": 37.0, "ok": true}}
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(reply))).unwrap();
    view.pump_headless();
    let after = view.debug_stats_lines();
    for rows in [&before, &after] {
        let tail = &rows[rows.len() - 7..];
        assert!(tail[0].contains("GUI 프레임 단계"));
        for (row, label) in tail[1..].iter().zip(["뷰 생성", "배치·페인트", "표면 획득", "GPU 명령·제출", "present 호출", "키→present"]) {
            assert!(row.trim_start().starts_with(label), "{row}");
            assert!(row.contains("아직 표본이 없습니다"), "{row}");
        }
    }
    let joined = after.join("\n");
    assert!(joined.contains("pid 4242"), "{joined}");
    assert!(joined.contains("1d 1h"), "기동 뒤 시간이 안 적혔다: {joined}");
    assert!(joined.contains("boot 14.0s"), "프로브 회차가 안 적혔다: {joined}");
    assert!(!joined.contains("서버가 아직 답하지 않았다"), "{joined}");
    // 클라 절반이 먼저다 — 서버 줄은 그 아래.
    let mine = after.iter().position(|l| l.starts_with("pid ")).unwrap();
    let theirs = after.iter().position(|l| l.contains("pid 4242")).unwrap();
    assert!(mine < theirs, "{after:?}");

    let timing = std::rc::Rc::new(warpui::frame_timing::FrameTimings::default());
    let end = warpui::frame_timing::Instant::now();
    let ms = std::time::Duration::from_millis;
    timing.key_received(end - ms(12));
    timing.presented(warpui::frame_timing::GpuFrame {
        acquire: ms(1), submit: ms(2), present: ms(3), end,
    });
    view.frame_timings = Some(timing);
    let live = view.debug_stats_lines();
    let key = live.last().unwrap();
    assert!(key.contains("키→present") && key.contains("p95 12.000"), "{key}");
}

#[test]
fn reopening_debug_stats_forgets_the_old_reply() {
    // 지난 회신을 두면 「지금」이 아니라 「그때」를 본다 — 열 때마다 비우고 다시 묻는다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(Action::ShowDebugStats);
    let reply: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "debug_stats", "stats": {"pid": 9}})).unwrap();
    tx.send(LinkEvent::Message(Box::new(reply))).unwrap();
    view.pump_headless();
    assert!(view.server_stats.is_some());
    view.handle_key(Key::Escape, Mods::NONE);
    view.apply_action_for_test(Action::ShowDebugStats);
    assert!(view.server_stats.is_none(), "다시 열었는데 옛 회신이 남아 있다");
}

/// pytmux-638 ③ — 위에 쌓인 판을 `Esc` 로 걷으면 **연 판·그 커서**로 돌아오고, 한 번 더 `Esc`
/// 면 닫힌다. 커서는 키를 먹는 순간 아래 판에 적혀야 한다(`hold_plugin_selection`).
/// (종전 예였던 토큰 팝업의 탭 띠 판은 pytmux-885 · 토큰 은퇴 B6 에서 걷혔다.)
#[test]
fn a_stacked_panel_closes_back_onto_the_panel_it_was_opened_from() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let list: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4-changes", "kind": "list", "title": "변경 목록",
        "hint": "Esc 닫기", "keys": {"enter": "apply"},
        "rows": [
            {"key": "1", "label": "하나", "cols": []},
            {"key": "2", "label": "둘", "cols": []},
            {"key": "3", "label": "셋", "cols": []}
        ],
        "text": "", "note": ""
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(list))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.screens.selected(), 1);
    // 위에 판을 쌓는 키(종전 시험의 `s` 와 같은 자리 — 표에 없는 글자라 core 를 지난다).
    // 그 판이 온다 — 그 안에서 커서를 옮겨 둔다.
    view.handle_key(Key::Char('s'), Mods::NONE);
    let detail: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4-describe", "kind": "form", "title": "상세",
        "hint": "Esc 닫기", "keys": {"enter": "toggle"},
        "rows": [
            {"key": "a", "label": "하나", "cols": ["●"]},
            {"key": "b", "label": "둘", "cols": ["●"]},
            {"key": "c", "label": "셋", "cols": ["●"]}
        ],
        "text": "", "note": ""
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(detail))).unwrap();
    view.pump_headless();
    assert_eq!(view.state.plugin_screen().map(|s| s.id.as_str()), Some("p4-describe"));
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    // 첫 Esc — 위 판만 걷히고 아래 판이 그 커서로 돌아온다.
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(
        view.state.plugin_screen().map(|s| s.id.as_str()),
        Some("p4-changes"),
        "위 판을 닫았는데 연 판으로 안 돌아왔다"
    );
    assert_eq!(view.screens.top(), Some(Screen::SpecView), "판이 통째로 닫혔다");
    assert_eq!(view.screens.selected(), 1, "아래 판의 커서가 걷힌 판의 것으로 덮였다");
    // 둘째 Esc — 닫힌다.
    view.handle_key(Key::Escape, Mods::NONE);
    assert_ne!(view.screens.top(), Some(Screen::SpecView), "판이 하나 더 남았다");
}

/// pytmux-929 — 위 시험의 짝. 판을 쌓는 키가 **스펙 `keys` 표에 있는** 글자이면 그 키는
/// 화면 키 처리 앞의 스펙 갈래에서 `PluginAction` 을 내고 바로 돌아간다. 그 갈래도 아래 판의
/// 커서를 적어야 한다 — 안 적으면 위 판을 걷을 때 커서가 판을 연 때의 자리(0)로 돌아간다
/// (정본은 아래 화면 인스턴스가 제 커서를 그대로 든다).
#[test]
fn a_panel_stacked_by_a_spec_key_closes_back_onto_the_cursor_it_was_opened_from() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let list: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4-changes", "kind": "list", "title": "변경 목록",
        "hint": "Esc 닫기", "keys": {"enter": "apply", "s": "describe"},
        "rows": [
            {"key": "1", "label": "하나", "cols": []},
            {"key": "2", "label": "둘", "cols": []},
            {"key": "3", "label": "셋", "cols": []}
        ],
        "text": "", "note": ""
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(list))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.screens.selected(), 2);
    // 표에 있는 글자 — 스펙 갈래가 먹는다(양성 대조: 그 액션이 실제로 나간다).
    view.handle_key(Key::Char('s'), Mods::NONE);
    view.pump_headless();
    let picked = sent.lock().unwrap().iter().find_map(|o| match o {
        Outgoing::Command(Command::PluginAction { act, row, input, .. }) => {
            Some((act.clone(), *row, input.clone()))
        }
        _ => None,
    });
    assert_eq!(
        picked,
        Some(("describe".to_owned(), 2, Some("3".to_owned()))),
        "스펙 키가 고른 줄로 액션을 안 냈다"
    );
    let detail: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "p4-describe", "kind": "form", "title": "상세",
        "hint": "Esc 닫기", "keys": {"enter": "toggle"},
        "rows": [
            {"key": "a", "label": "하나", "cols": ["●"]},
            {"key": "b", "label": "둘", "cols": ["●"]}
        ],
        "text": "", "note": ""
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(detail))).unwrap();
    view.pump_headless();
    assert_eq!(view.state.plugin_screen().map(|s| s.id.as_str()), Some("p4-describe"));
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.state.plugin_screen().map(|s| s.id.as_str()), Some("p4-changes"));
    assert_eq!(view.screens.selected(), 2, "스펙 키로 쌓은 판을 걷었는데 아래 판의 커서를 잃었다");
}

#[test]
fn a_tab_drag_back_to_the_tab_bar_clears_the_split_preview_and_reorders() {
    // pytmux-471 — 「배선이었나 합성 마우스였나」의 **배선 절반**을 기계로 가른다.
    // 진짜 이벤트(누름 → 버튼 든 채 이동)를 요소 트리에 흘려 드롭 대상이 서는지 본다.
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::{Event, ModifiersState};
    let (over, lit_before, lit_after, commands) = warpui::App::test((), move |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in three_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation.clone(), ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let at = |needle: &str| {
                let t = scene
                    .painted_texts()
                    .find(|t| t.text.contains(needle))
                    .unwrap_or_else(|| panic!("탭 {needle} 이 안 그려졌다"));
                // ⚠ 시험 글꼴은 글자 폭이 0 — 가로는 여백만큼만 갈린다(하네스 머리말).
                vec2f(t.bounds.origin().x() + 1., t.bounds.origin().y() + t.bounds.height() / 2.)
            };
            let (a, b) = (at("둘"), at("하나"));
            let lit = |scene: &warpui_core::Scene| {
                scene
                    .layers()
                    .flat_map(|l| l.rects.iter())
                    .filter(|r| matches!(r.border.color, warpui::elements::Fill::Solid(c) if c == theme::FOCUS))
                    .count()
            };
            let lit_before = lit(&scene);
            presenter.dispatch_event(
                Event::LeftMouseDown { position: a, modifiers: ModifiersState::default(), click_count: 1, is_first_mouse: false },
                ctx,
            );
            // ⚠ 헤드리스 프레젠터는 요소가 쏜 **액션**(`dispatch_typed_action`)을 뷰까지
            //   안 나른다(상류 비공개 — 메모리 「클릭 주입 하네스는 거짓 오라클」). 그래서
            //   누름의 뜻(`TabPress` → `tab_drag`)은 뷰에 직접 세우고, 여기서 재는 것은
            //   **버튼 든 채 이동이 hover 를 갱신하나**(상류 07-31 수정) + 그것을 읽는
            //   `handle_mouse_drag` 의 배선이다.
            let pressed = handle.read(&*ctx, |v, _| v.tab_drag);
            handle.update(ctx, |v, _| {
                if pressed.is_none() {
                    v.begin_tab_press(1);
                }
                assert!(v.handle_mouse_drag(Some((79, 2))));
                assert_eq!(v.tab_drag_split, Some((1, "lr")));
            });
            presenter.dispatch_event(
                Event::LeftMouseDragged { position: b, modifiers: ModifiersState::default() },
                ctx,
            );
            let over = handle.update(ctx, |v, _| {
                assert!(v.handle_mouse_drag(None));
                assert_eq!(v.tab_drag_split, None);
                v.tab_drag_over
            });
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let commands = handle.update(ctx, |v, _| {
                v.pending.clear();
                assert!(v.handle_mouse_up(None));
                v.pending.iter().filter_map(|o| match o {
                    Outgoing::Command(command) => Some(command.clone()),
                    _ => None,
                }).collect::<Vec<_>>()
            });
            (over, lit_before, lit(&scene), commands)
        })
    });
    assert_eq!(over, Some(0), "탭바로 돌아왔는데 첫째 탭이 드롭 대상으로 안 섰다");
    assert_eq!(commands, vec![Command::MoveTab { index: 1, to: 0 }]);
    assert!(
        lit_after > lit_before,
        "드롭 대상은 섰는데 강조 테두리가 안 늘었다(전 {lit_before} · 후 {lit_after})"
    );
}

#[test]
fn a_pane_header_dropped_on_a_tab_or_on_plus_sends_the_canon_commands() {
    // pytmux-580 관문 ① 갈래 ⓑⓒ — **호출부** 오라클. 탭 끌기와 같은 hover 장치(진짜 이벤트를
    // 요소 트리에 흘린다)로 «어느 탭/`[+]` 위인가»를 세우고, `handle_mouse_up(None)` 이 큐에
    // 무엇을 싣는지 잰다. 누름의 뜻(헤더 pick-up)은 뷰에 직접 세운다 — 헤더 판정·임계는
    // 위 캔버스 시험들이 잰다(헤드리스 프레젠터는 액션을 안 나른다 · 위 시험 주석).
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::{Event, ModifiersState};
    let (to_tab, lit, to_plus) = warpui::App::test((), move |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in three_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.config.mouse = true;
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            presenter.invalidate(invalidation.clone(), ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let at = |exact: bool, needle: &str| {
                let t = scene
                    .painted_texts()
                    .find(|t| if exact { t.text == needle } else { t.text.contains(needle) })
                    .unwrap_or_else(|| panic!("{needle} 이 안 그려졌다"));
                vec2f(t.bounds.origin().x() + 1., t.bounds.origin().y() + t.bounds.height() / 2.)
            };
            let (a, b, plus) = (at(false, "하나"), at(false, "둘"), at(true, "+"));
            let mut results = Vec::new();
            for (from, to) in [(a, b), (b, plus)] {
                presenter.dispatch_event(
                    Event::LeftMouseDown { position: from, modifiers: ModifiersState::default(), click_count: 1, is_first_mouse: false },
                    ctx,
                );
                handle.update(ctx, |v, _| {
                    v.pending.clear();
                    v.pane_drag = Some(PaneDrag { src: 1, press: (0, 0), moved: true, over: None });
                });
                presenter.dispatch_event(
                    Event::LeftMouseDragged { position: to, modifiers: ModifiersState::default() },
                    ctx,
                );
                results.push(handle.update(ctx, |v, _| {
                    v.handle_mouse_drag(None);
                    let lit = v.tab_drag_over;
                    v.handle_mouse_up(None);
                    let out: Vec<Command> = v
                        .pending
                        .iter()
                        .filter_map(|o| match o {
                            Outgoing::Command(c) => Some(c.clone()),
                            _ => None,
                        })
                        .collect();
                    (out, lit)
                }));
            }
            let (to_plus, _) = results.pop().unwrap();
            let (to_tab, lit) = results.pop().unwrap();
            (to_tab, lit, to_plus)
        })
    });
    assert_eq!(lit, Some(1), "헤더를 끌고 둘째 탭 위로 갔는데 그 탭이 드롭 대상으로 안 밝았다");
    assert_eq!(
        to_tab,
        vec![Command::SelectPaneId { id: 1 }, Command::MovePaneToTab { id: 1, to: 1 }],
        "탭 위에 놓았는데 move_pane_to_tab 이 아니다"
    );
    assert_eq!(
        to_plus,
        vec![Command::SelectPaneId { id: 1 }, Command::BreakPane],
        "[+] 위에 놓았는데 break_pane 이 아니다"
    );
}

/// 8×8 진짜 PNG 한 장(pytmux-472 오라클용).
fn tiny_png() -> String {
    let path = std::env::temp_dir().join(format!("pytmux-gui-test-thumb-{}.png", std::process::id()));
    image::RgbaImage::from_pixel(8, 8, image::Rgba([200, 40, 40, 255]))
        .save(&path)
        .expect("시험용 PNG 를 못 썼다");
    path.to_string_lossy().into_owned()
}

#[test]
fn a_pasted_image_shows_a_thumbnail_in_the_corner_for_a_while() {
    // pytmux-472 — 자리 결정 ⓑ: 캔버스 우하단의 뜬 그림. 양성 오라클 — **면이 는다**
    // (그림이 아직 안 읽혔으면 그 자리의 글이 선다 — 빈 상자는 「안 붙었다」로 읽힌다).
    let path = tiny_png();
    let (images, texts, before) = painted_scene_setup(
        vec![layout_one_pane()],
        &[],
        move |v| v.note_pasted_thumb(&path),
        |scene| {
            (
                scene.layers().flat_map(|l| l.images.iter()).count(),
                scene.painted_texts().map(|t| t.text.clone()).collect::<Vec<_>>(),
                0usize,
            )
        },
    );
    let _ = before;
    assert!(
        images >= 1 || texts.iter().any(|t| t.contains("그림 읽는 중")),
        "붙여넣은 그림이 어디에도 안 보인다(그림 {images} · 글 {texts:?})"
    );
}

#[test]
fn the_thumbnail_goes_away_after_its_ttl_and_never_pushes_the_notice() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.state.note_error("이미지 원격 전송 실패(scp 오류)".to_owned());
    view.pasted_thumb = Some(PastedThumb {
        path: "/nonexistent.png".to_owned(),
        since: Instant::now() - THUMB_TTL - Duration::from_secs(1),
    });
    assert!(view.pasted_thumb_element().is_none(), "수명이 지난 썸네일이 아직 그려진다");
    assert!(view.tick_thumb(), "지난 썸네일을 걷었으면 다시 그려야 한다");
    assert!(view.pasted_thumb.is_none());
    assert!(!view.tick_thumb(), "걷은 뒤에는 조용해야 한다");
    // 경고는 그대로다 — 썸네일은 알림 자리를 밀어내지 않는다.
    assert!(
        view.state.notices().any(|n| n.text.contains("scp 오류")),
        "썸네일이 알림을 밀어냈다"
    );
}

#[test]
fn a_text_panel_that_fits_does_not_advertise_scrolling() {
    // pytmux-478 ⑵ — 다 들어가는 판이 꼬리줄에서 「↑↓ 스크롤」이라고 말하면, 사용자는
    // 눌러 보고 **아무 일도 안 일어나는 것**을 본다. 할 수 없는 조작을 광고하는 것이다.
    //
    // ⛔ 그 판정은 서버가 못 한다 — 스크롤이 필요한지는 뷰포트가 정하고, 뷰포트를 아는
    //    것은 이 클라뿐이다. 그래서 서버는 두 토막을 따로 싣고 붙일지는 우리가 정한다.
    //
    // ⚠ **양쪽을 다 잰다.** 안 붙이기만 재면 「넘치는 판에서도 안 뜨는」 반쪽 수정이
    //    통과한다(부정 단언만 있는 오라클의 함정 — 이 저장소가 두 번 겪었다).
    let spec = |lines: usize| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "plugin_screen", "id": "mdir", "kind": "text", "title": "파일",
            "hint": "Esc 닫기", "scroll_hint": "↑↓ 스크롤",
            "text": (1..=lines).map(|n| format!("줄{n}\n")).collect::<String>(),
            "note": "", "keys": {}
        }))
        .unwrap()
    };
    let fits = painted_after(vec![layout_one_pane(), spec(3)], &[]);
    assert!(
        fits.iter().any(|t| t.contains("Esc 닫기")),
        "늘 붙는 토막이 아예 안 그려졌다: {fits:?}"
    );
    assert!(
        !fits.iter().any(|t| t.contains("↑↓ 스크롤")),
        "다 들어가는 판이 스크롤을 광고한다 — 제보의 그 꼬리줄이다: {fits:?}"
    );

    let overflows = painted_after(vec![layout_one_pane(), spec(400)], &[]);
    let hint = overflows
        .iter()
        .find(|t| t.contains("Esc 닫기"))
        .unwrap_or_else(|| panic!("넘치는 판에 꼬리줄이 없다: {overflows:?}"));
    assert!(
        hint.contains("↑↓ 스크롤"),
        "넘치는 판이 스크롤을 안 알린다: {hint:?}"
    );
    // ⚠ **뒤에 붙는다.** 가운데에 끼우면 토막이 나타나고 사라질 때마다 `Esc 닫기` 가
    //    좌우로 움직인다 — 같은 판을 두 번 열었을 뿐인데 꼬리줄이 딴 데 있어 보인다.
    assert!(
        hint.starts_with("Esc 닫기"),
        "늘 붙는 토막이 앞자리를 안 지켰다: {hint:?}"
    );
}

#[test]
fn a_spec_without_the_scroll_piece_keeps_its_whole_hint() {
    // 점진 채택 — 칸을 모르는 판은 종전대로 힌트를 통째로 늘 붙인다. 스펙을 내는
    // 플러그인 전부를 한 CL 에 고치지 않아도 되게 하는 자리다(pytmux-478 ⑵ §관문).
    let spec: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "x", "kind": "text", "title": "판",
        "hint": "↑↓ 스크롤 · Esc 닫기",
        "text": "한 줄\n", "note": "", "keys": {}
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), spec], &[]);
    assert!(
        painted.iter().any(|t| t == "↑↓ 스크롤 · Esc 닫기"),
        "칸이 없는 스펙의 꼬리줄이 달라졌다: {painted:?}"
    );
}

#[test]
fn the_list_panel_cursor_comes_back_from_the_end_in_one_press() {
    // 제보(pytmux-432 · 실 GUI 로 잰 것): `:usage-panel` 에서 `End` 를 누른 뒤 `↑` 를
    // **세 번** 눌러도 커서가 마지막 줄에 그대로 있었다.
    //
    // 까닭은 `press_list` 의 `End` 가 `usize::MAX` 를 두기 때문이다 — *"끝이 몇 번째인지는
    // 뷰가 안다"* 는 규약 위에 선 값인데(pytmux-417 ①) **그 뷰가 없었다**: 형제 셋
    // (`settle_info_tabs`·`settle_settings_cursor`·`settle_spec_scroll`) 중 어느 것도
    // `Screen::SpecView` 의 «목록»을 안 봤다. 되돌리려면 10^19 번을 눌러야 한다.
    //
    // ⛔ 값이 아니라 **그림**을 본다(형제 오라클과 같은 이유) — 자르는 자리가 어디든
    //    사용자가 겪는 것은 「한 번 눌러 한 줄 올라가나」 하나다.
    let rows: Vec<serde_json::Value> = (1..=8)
        .map(|n| serde_json::json!({"key": format!("k{n}"), "cols": [format!("행{n:02}")]}))
        .collect();
    let list: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-usage-view", "kind": "list",
        "title": "Claude usage limit (/usage)", "hint": "", "rows": rows,
        "text": "", "note": "", "keys": {}
    }))
    .unwrap();

    let end = vec![(Key::End, Mods::NONE)];
    let mut end_up = end.clone();
    end_up.push((Key::Up, Mods::NONE));

    let at_end = painted_after(vec![layout_one_pane(), list.clone()], &end);
    let after_up = painted_after(vec![layout_one_pane(), list], &end_up);

    assert!(
        at_end.iter().any(|t| t.contains("행08")),
        "End 를 눌렀는데 마지막 줄이 안 보인다 — 이 오라클의 전제가 깨졌다: {at_end:?}"
    );
    assert_ne!(
        at_end, after_up,
        "`End` 뒤 `↑` 한 번이 아무것도 안 바꿨다 — 커서가 목록 밖으로 달아났다(pytmux-432)"
    );
}

#[test]
fn a_kind_we_cannot_draw_says_so_instead_of_showing_an_empty_panel() {
    // 조용한 누락이 이 저장소의 상습 결함이다(설계 §8-5).
    //
    // ⚠ 2026-08-01 P5 에서 이 오라클의 표본을 바꿨다: 종전에는 `form` 을 썼는데 P5 가
    //   그 모양을 그리게 되면서 **오라클이 스스로 낡았다**(적색으로 그 사실을 알렸다).
    //   지금은 스펙에 없는 모양(`tree`)으로 잰다 — 재는 것은 특정 모양이 아니라
    //   "모르는 모양을 말하는가"다.
    let unknown: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "tree",
        "title": "트리", "hint": "", "rows": [], "text": "", "note": "", "keys": {}
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), unknown], &[]);
    assert!(
        painted.iter().any(|line| line.contains("아직 못 그립니다")),
        "못 그리는 모양인데 아무 말도 없다: {painted:?}"
    );
}

// ── P5 — 나머지 모양 넷과 **스펙이 정하는 글자 키** ────────────────────────────────

fn ncd_list_screen() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "ncd", "kind": "list",
        "title": "디렉터리 — /home/me", "hint": "(↑↓ · Enter 들어가기 · c 여기로 cd)",
        "rows": [
            {"key": "/home", "label": "..", "cols": []},
            {"key": "/home/me/src", "label": "src", "cols": []}
        ],
        "selected": 0, "note": "", "keys": {"enter": "into", "c": "cd"}
    }))
    .unwrap()
}

#[test]
fn a_letter_key_the_spec_declares_becomes_that_plugin_action() {
    // 스펙이 자기 키를 정한다 — 목록 화면에서 글자는 원래 "닫기"라, 이 배선이 없으면
    // 우리 키가 그 판을 먼저 닫는다.
    let sent = sent_after(
        vec![layout_one_pane(), ncd_list_screen()],
        &[(Key::Down, Mods::NONE), (Key::Char('c'), Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("글자 키가 액션이 안 됐다: {frames:?}"));
    assert_eq!(action["do"], "cd");
    assert_eq!(action["input"], "/home/me/src", "고른 줄의 뜻이 안 실렸다: {action:?}");
}

/// 진짜 `ncd` 가 내려 주는 모양의 **트리** 스펙(`plugins/ncd/__init__.py::_tree_spec`).
///
/// 위 `ncd_list_screen` 과 가르는 것: `depth`·`expand` 가 실리고 키 표에 `right`/`left`
/// (펼치기·접기)가 있다. 제보(pytmux-173)가 가리키는 화면이 이쪽이다.
fn ncd_tree_screen() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "ncd", "kind": "list",
        "title": "디렉터리 — /home/me", "hint": "(↑↓ · Enter 여기로 cd · ←→ 접고 펴기)",
        "rows": [
            {"key": "/home", "label": "home", "cols": [], "depth": 0, "expand": "open"},
            {"key": "/home/me", "label": "me", "cols": [], "depth": 1, "expand": "open",
             "tag": "cwd"},
            {"key": "/home/me/src", "label": "src", "cols": [], "depth": 2, "expand": "shut"}
        ],
        "selected": 1, "note": "",
        "keys": {"enter": "into", "c": "cd", "right": "expand", "left": "collapse"}
    }))
    .unwrap()
}

#[test]
fn enter_on_an_ncd_row_sends_the_into_action_with_that_path() {
    // ⛔ **이 자리에 양성 오라클이 없었다**(pytmux-173 「참고」). 글자 키(`c`)는 위에서
    //    잠겨 있었지만 `Enter` 는 아니었고, 제보가 가리킨 것이 바로 `Enter` 다.
    //
    // 재는 것: 커서를 한 칸 내리고 `Enter` → **그 줄의 경로**를 실은 `into` 가 나간다.
    // 서버(`plugins/ncd/__init__.py`)의 `do == "into"` 는 `input` 이 비면 아무것도 안
    // 보내고 화면만 닫는다 — 곧 `input` 이 빠지는 것이 제보의 증상과 똑같이 생겼다.
    let sent = sent_after(
        vec![layout_one_pane(), ncd_tree_screen()],
        &[(Key::Down, Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("Enter 가 액션이 안 됐다: {frames:?}"));
    assert_eq!(action["id"], "ncd");
    assert_eq!(action["do"], "into", "Enter 가 `into` 로 안 갔다: {action:?}");
    assert_eq!(
        action["input"], "/home/me/src",
        "고른 줄의 **경로**가 안 실렸다 — 서버는 input 이 비면 조용히 아무것도 안 한다: {action:?}"
    );
}

#[test]
fn enter_without_moving_uses_the_row_the_spec_preselected() {
    // ncd 는 커서를 **셸이 서 있는 줄**에 두고 연다(`_tree_spec` 의 `selected`) — 그래야
    // 「열자마자 Enter 한 번」이 뜻을 갖는다. 그 자리를 안 쓰면 늘 첫 줄로 cd 한다.
    let sent = sent_after(
        vec![layout_one_pane(), ncd_tree_screen()],
        &[(Key::Enter, Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("Enter 가 액션이 안 됐다: {frames:?}"));
    assert_eq!(action["input"], "/home/me", "스펙이 고른 줄(selected=1)이 안 쓰였다");
}

#[test]
fn the_arrow_keys_fold_and_unfold_instead_of_moving_the_cursor() {
    // 트리에서 `←→` 는 **접고 펴기**다(스펙이 정한다) — 그 배선이 죽으면 트리가 목록으로
    // 되돌아가고, `Enter` 로 갈 수 있는 줄이 그만큼 줄어든다(제보의 「확인하면 좁혀질 것」).
    let sent = sent_after(
        vec![layout_one_pane(), ncd_tree_screen()],
        &[(Key::Right, Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("→ 가 액션이 안 됐다: {frames:?}"));
    assert_eq!(action["do"], "expand");
    assert_eq!(action["input"], "/home/me");
}

fn claude_settings_form_screen() -> ServerMessage {
    // 서버가 켬/끔을 로케일 불문 고정 기호로 낸다(`screenspec.py` `pscreen.spec_on_mark`
    // /`_off_mark` = "●"/"○") — 순환값(예: 반복 알림 초)은 숫자 그대로 남는다.
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-settings", "kind": "form",
        "title": "Claude settings", "hint": "",
        "rows": [
            {"key": "autoresume", "label": "자동재개", "cols": ["●"]},
            {"key": "prompt_clear", "label": "프롬프트 자동비움", "cols": ["○"]},
            {"key": "repeat_alert", "label": "반복 알림", "cols": ["5"]}
        ],
        "selected": 0, "note": "", "keys": {"enter": "toggle"}
    }))
    .unwrap()
}

#[test]
fn on_off_form_values_draw_as_a_native_toggle_not_the_raw_glyph() {
    // pytmux-182 ⑵ — 값이 그냥 글자로 찍히던 자리를 네이티브 토글 그림으로 바꿨다.
    // 켜짐/꺼짐 둘 다 "●"/"○" 원문 글자로는 더 이상 안 그려져야 한다(그림으로 바뀌었다는
    // 뜻) — 반면 순환값("5")은 종전대로 글자로 남는다.
    let painted = painted_after(vec![layout_one_pane(), claude_settings_form_screen()], &[]);
    assert!(painted_contains(&painted, "자동재개"), "이름조차 안 그려졌다: {painted:?}");
    assert!(
        !painted_contains(&painted, "●") && !painted_contains(&painted, "○"),
        "켬/끔이 그림이 아니라 아직 글자로 그려진다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "5"),
        "순환값(글자여야 한다)이 사라졌다: {painted:?}"
    );
}

#[test]
fn a_letter_the_spec_does_not_declare_is_ignored_not_a_close() {
    // ⚠ 종전엔 표에 없는 글자가 판을 닫았다(`press_list` 의 `_ => close_top()`) — 정본
    // 목록 화면(Textual ListView/OptionList)은 모르는 키에 아무 일도 안 하고 `Esc` 만
    // 닫는다(pytmux-181·273). 판이 그대로 있는지를 본다.
    let painted = painted_after(
        vec![layout_one_pane(), ncd_list_screen()],
        &[(Key::Char('q'), Mods::NONE)],
    );
    assert!(
        painted_contains(&painted, "디렉터리 — /home/me"),
        "표에 없는 글자가 판을 닫았다: {painted:?}"
    );
}

#[test]
fn a_table_spec_draws_its_columns() {
    let table: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "x", "kind": "table", "title": "표", "hint": "",
        "rows": [{"key": "a", "label": "이름", "cols": ["10KB", "2026/08/01"]}],
        "text": "", "note": "", "selected": 0, "keys": {}
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), table], &[]);
    assert!(painted_contains(&painted, "이름"), "{painted:?}");
    assert!(painted_contains(&painted, "10KB"), "칸이 안 그려졌다: {painted:?}");
}

/// 줄의 **칸**은 우리 로케일로 그린다 — 이름은 그대로 둔다(2026-08-02p).
///
/// `mdir` 을 카탈로그로 옮기고 나서도 여기가 빠져 있으면 영어 사용자에게 `<상위>` 가
/// 한국어로 뜬다: 서버는 **자기** 로케일로 스펙을 짓기 때문이다(`title`·`hint`·`note`
/// 만 `say_*` 를 거치고 있었다). 배선을 되돌리는 변이(`say_cols()` → `cols`)를 이
/// 오라클이 잡는다.
#[test]
fn a_rows_columns_are_drawn_in_our_locale_but_its_name_is_not() {
    let table: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "table",
        "title": "표", "hint": "",
        // 이름이 하필 카탈로그의 말과 같아도 그대로 그린다 — 그런 이름의 파일이 있다.
        "rows": [{"key": "..", "label": "빈 디렉터리입니다", "cols": ["<상위>"]}],
        "text": "", "note": "", "selected": 0, "keys": {}
    }))
    .unwrap();
    let painted = base::i18n::with_locale("en", || {
        painted_after(vec![layout_one_pane(), table], &[])
    });
    assert!(
        painted_contains(&painted, "<UP>"),
        "칸이 서버 로케일 그대로 그려졌다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "빈 디렉터리입니다"),
        "이름을 번역했다 — 그건 자료다: {painted:?}"
    );
}

#[test]
fn a_prompt_spec_uses_the_native_ask_and_sends_the_typed_answer() {
    // 물음은 이 클라가 이미 잘하는 일이다 — 플러그인이 물었다고 화면을 한 벌 더 만들면
    // 되돌릴 수 없는 것 앞의 규칙이 두 곳에 생긴다.
    // ⚠ `text` 는 **입력칸 초기값**이다(아래 오라클) — 빈 칸에서 시작하는 물음이라
    //    여기서는 비워 둔다.
    let ask: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "prompt",
        "title": "새 이름", "hint": "", "rows": [], "text": "", "note": "",
        "selected": 0, "keys": {"enter": "rename"}
    }))
    .unwrap();
    let sent = sent_after(
        vec![layout_one_pane(), ask],
        &[
            (Key::Char('h'), Mods::NONE),
            (Key::Char('i'), Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("답이 안 돌아갔다: {frames:?}"));
    assert_eq!(action["do"], "rename");
    assert_eq!(action["input"], "hi");
}

#[test]
fn a_prompt_spec_seeds_the_input_with_what_the_plugin_sent() {
    // pytmux-35: **고치는 화면**의 물음은 지금 값에서 시작해야 한다. 안 그러면 규칙
    // 하나를 손보려고 전체를 다시 쳐야 하고, 그건 '편집'이 아니라 '덮어쓰기'다
    // (`namesync` 의 경로·키워드가 그 부류다).
    let ask: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "namesync", "kind": "prompt",
        "title": "이름 동기화", "hint": "", "rows": [],
        "text": "한국어로 답할 것", "note": "", "selected": 0,
        "keys": {"enter": "save"}
    }))
    .unwrap();
    // 초기값 뒤에 한 글자를 더 치고 확정한다 — 초기값이 안 실렸으면 답은 `!` 뿐이다.
    let sent = sent_after(
        vec![layout_one_pane(), ask],
        &[(Key::Char('!'), Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("답이 안 돌아갔다: {frames:?}"));
    assert_eq!(action["do"], "save");
    assert_eq!(action["input"], "한국어로 답할 것!");
}

// ── P3 — 오버레이는 클라만 아는 사실이고, 그림은 서버가 준다 ────────────────────

/// 달력이 켜진 한 판 — 서버가 그림 대신 **누를 자리와 키 표**까지 실어 준 프레임.
fn calendar_cells() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [1],
        "runs": [{"x": 10, "y": 1, "text": "‹ 2026-08 ›", "style": {"bo": 1},
                  "theme": {"f": "success"}}],
        "zones": [{"x": 10, "y": 1, "w": 2, "h": 1, "pane": 1,
                   "name": "calendar", "do": "prev"},
                  {"x": 19, "y": 1, "w": 2, "h": 1, "pane": 1,
                   "name": "calendar", "do": "next"}],
        "keys": [{"key": "left", "pane": 1, "name": "calendar", "do": "prev"},
                 {"key": "home", "pane": 1, "name": "calendar", "do": "today"}]
    }))
    .unwrap()
}

#[test]
fn clicking_the_arrow_sends_back_the_name_the_server_gave_us() {
    // 화살표를 그려 놓고 클릭이 안 먹으면 그 화살표가 **거짓말**이 된다. 우리는 뜻을
    // 모른 채 이름만 되돌려 보낸다(설계 §4.4).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(calendar_cells()))).unwrap();
    view.pump_headless();
    view.handle_mouse_down((19, 1), false);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let act = frames
        .iter()
        .find(|f| f["action"] == "plugin_overlay_action")
        .unwrap_or_else(|| panic!("클릭이 안 올라갔다: {frames:?}"));
    assert_eq!(act["name"], "calendar");
    assert_eq!(act["do"], "next");
    assert_eq!(act["pane"], 1);
}

#[test]
fn the_overlay_takes_the_keys_the_spec_declared_and_the_pane_gets_nothing() {
    // 패널이 이미 달력에 덮여 있으니 이 키를 가져가도 셸 입력을 가리지 않는다
    // (정본 `client_overlay_key` 와 같은 규칙). **표에 있는 키만** 가져간다 —
    // 안 그러면 오버레이가 떠 있는 동안 셸이 먹통이 된다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(calendar_cells()))).unwrap();
    view.pump_headless();
    for (key, mods) in [
        (Key::Left, Mods::NONE),
        (Key::Home, Mods::NONE),
        (Key::Right, Mods::NONE),
    ] {
        view.handle_key(key, mods);
        view.pump_headless();
    }
    let out = sent.lock().unwrap().clone();
    let frames: Vec<serde_json::Value> = out.iter().map(|o| o.to_frame()).collect();
    let acts: Vec<&str> = frames
        .iter()
        .filter(|f| f["action"] == "plugin_overlay_action")
        .map(|f| f["do"].as_str().unwrap())
        .collect();
    assert_eq!(acts, ["prev", "today"], "스펙이 정한 키를 안 가져갔다: {frames:?}");
    // 표에 없는 →(right)는 그대로 패널로 간다.
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Input(_))),
        "표에 없는 키까지 삼켰다: {out:?}"
    );
}

#[test]
fn toggling_the_calendar_tells_the_server_and_closes_the_clock_there() {
    // 한 패널엔 오버레이 하나(정본 규칙). 밀려난 시계의 **끔까지** 올려야 서버가 두
    // 그림을 겹쳐 보내지 않는다.
    // 달력에는 기본 키가 없다(팔레트·메뉴의 `calendar-mode`) — 그 두 길이 결국 부르는
    // 액션을 그대로 태운다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.apply_action(base::Action::ToggleClock);
    view.apply_action(base::Action::ToggleCalendar);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let overlays: Vec<(&str, bool)> = frames
        .iter()
        .filter(|f| f["action"] == "plugin_overlay")
        .map(|f| (f["name"].as_str().unwrap(), f["on"].as_bool().unwrap()))
        .collect();
    assert_eq!(
        overlays,
        [("clock", true), ("clock", false), ("calendar", true)],
        "달력을 켜며 시계를 안 껐다: {frames:?}"
    );
}

#[test]
fn toggling_the_clock_tells_the_server_which_pane() {
    // 시계를 서버가 그리려면 **어느 패널에 켰나**를 들어야 한다(설계 §4.4). 그 사실을
    // 안 올리면 서버는 아무것도 안 그리고, 화면에서는 "키가 안 먹었다"로 보인다.
    let sent = sent_after(
        vec![layout_one_pane()],
        &[(Key::Char('b'), Mods::CTRL), (Key::Char('t'), Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let on = frames
        .iter()
        .find(|f| f["action"] == "plugin_overlay")
        .unwrap_or_else(|| panic!("오버레이 사실이 안 올라갔다: {frames:?}"));
    assert_eq!(on["name"], "clock");
    assert_eq!(on["on"], true, "켰는데 껐다고 보냈다: {on:?}");

    // 한 번 더 누르면 **껐다고** 보낸다 — 안 보내면 서버가 영영 그린다.
    let sent = sent_after(
        vec![layout_one_pane()],
        &[
            (Key::Char('b'), Mods::CTRL),
            (Key::Char('t'), Mods::NONE),
            (Key::Char('b'), Mods::CTRL),
            (Key::Char('t'), Mods::NONE),
        ],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let offs: Vec<_> = frames
        .iter()
        .filter(|f| f["action"] == "plugin_overlay" && f["on"] == false)
        .collect();
    assert_eq!(offs.len(), 1, "끈 사실이 안 올라갔다: {frames:?}");
}

// ── pytmux-156 — 오버레이가 덮은 판은 아무 데나 눌러도 닫힌다 ──────────────────
//
// 정본 `clientwidgets.py:544`("[x] 버튼 폐지")의 그 갈래가 GUI 에는 통째로 없었다.
// 그래서 닫는 길이 상태줄의 작은 시각/날짜 표식 **하나뿐**이었다.

/// 서버가 이름을 실은 오버레이 프레임만 차례대로 — `(이름, 켬)`.
fn overlay_frames(sent: &Sent) -> Vec<(String, bool)> {
    sent.lock()
        .unwrap()
        .iter()
        .map(|o| o.to_frame())
        .filter(|f| f["action"] == "plugin_overlay")
        .map(|f| {
            (f["name"].as_str().unwrap().to_owned(), f["on"].as_bool().unwrap())
        })
        .collect()
}

#[test]
fn clicking_the_panel_the_overlay_covers_closes_it() {
    // pytmux-156 그대로 재현한다: 상태줄 시각을 눌러 시계를 띄우고 **판 안**을 누른다.
    // 종전에는 여기서 아무 일도 안 났고, 사람은 그 작은 표식을 다시 찾아 눌러야 했다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Clock));
    view.handle_mouse_down((40, 2), false);
    view.pump_headless();
    assert_eq!(
        overlay_frames(&sent),
        [("clock".to_owned(), true), ("clock".to_owned(), false)],
        "판을 눌렀는데 끔이 서버로 안 갔다"
    );
}

#[test]
fn a_click_on_a_bare_panel_is_not_a_close() {
    // ⛔ 끄기를 멱등으로 흉내 내면 **오버레이가 없는 판**을 누른 것까지 닫기가 되어
    //    그 클릭을 삼킨다 — 선택·포커스가 통째로 죽는다. 양성 오라클과 짝이다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.handle_mouse_down((40, 2), false);
    view.pump_headless();
    assert!(overlay_frames(&sent).is_empty(), "안 켜진 판을 눌렀는데 끔이 나갔다");
}

#[test]
fn the_calendar_arrow_still_wins_over_the_close() {
    // ☠ 순서가 뒤집히면 달력 판의 클릭이 곧 닫기라 `‹`/`›` 를 **누를 길이 아예 없다**
    //   (정본이 화살표 갈래에 그 이유를 적어 둔 자리다). 달력을 실제로 켜 놓고 잰다 —
    //   안 켜면 닫기 갈래가 애초에 안 지나가 이 오라클이 공허해진다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(calendar_cells()))).unwrap();
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Calendar));
    view.handle_mouse_down((19, 1), false);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let act = frames
        .iter()
        .find(|f| f["action"] == "plugin_overlay_action")
        .unwrap_or_else(|| panic!("화살표가 안 올라갔다 — 닫기가 먹었다: {frames:?}"));
    assert_eq!((&act["name"], &act["do"]), (&"calendar".into(), &"next".into()));
    assert_eq!(
        overlay_frames(&sent),
        [("calendar".to_owned(), true)],
        "화살표를 눌렀는데 달력이 닫혔다: {frames:?}"
    );
}

#[test]
fn the_close_beats_the_claude_zone_hiding_under_the_overlay() {
    // ☠ Claude 클릭존은 **오버레이 밑**이라 사람 눈에 안 보인다. 닫기를 그 뒤에 두면
    //   시계를 닫으려던 클릭이 권한모드 판을 연다 — 정본은 이 순서를 반대로 적어 뒀다
    //   (`clientwidgets.py`: 닫기 544 → interrupt/perm 존은 그 아래).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [{"x": 10, "y": 1, "w": 15, "h": 1, "pane": 1,
                   "name": "claude-code", "do": "perm",
                   "opens": "claude-perm-mode"}],
        "keys": []
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(cells))).unwrap();
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Clock));
    view.handle_mouse_down((12, 1), false);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    assert!(
        !frames.iter().any(|f| f["action"] == "plugin_open"),
        "시계를 닫으려던 클릭이 권한모드 판을 열었다: {frames:?}"
    );
    assert_eq!(
        overlay_frames(&sent),
        [("clock".to_owned(), true), ("clock".to_owned(), false)],
        "Claude 존이 닫기를 먹었다: {frames:?}"
    );
}

#[test]
fn the_status_badge_still_toggles_after_the_panel_can_close_it() {
    // 회귀: 상태줄 표식은 **패널이 아니라서** `pane_at` 이 `None` 이고, 그래서 새 갈래를
    // 안 지난다. 그 사실이 깨지면 표식이 열자마자 닫는 판이 된다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Clock));
    view.chrome_click(base::chrome::ClickTarget::Badge(base::Badge::Clock));
    view.pump_headless();
    assert_eq!(
        overlay_frames(&sent),
        [("clock".to_owned(), true), ("clock".to_owned(), false)],
        "표식 두 번이 켜고 끄지 않는다"
    );
}

// ── P6 — 스펙이 물음 문구와 커서 자리를 정한다 ──────────────────────────────────

fn mdir_table_screen(selected: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "table",
        "title": "파일 관리자 — /tmp/x", "hint": "(Enter 열기)",
        "rows": [
            {"key": "/tmp", "label": "   ..", "cols": ["<상위>"]},
            {"key": "/tmp/x/sub", "label": "  sub/", "cols": ["<DIR>", "2026/08/02 01:00"]},
            {"key": "/tmp/x/a.txt", "label": "  a.txt", "cols": ["9B", "2026/08/02 01:00"]}
        ],
        "text": "", "note": "", "selected": selected,
        "keys": {"enter": "into", "d": "delete", "t": "tag"}
    }))
    .unwrap()
}

#[test]
fn a_plugin_ask_shows_the_question_the_plugin_wrote() {
    // 되돌릴 수 없는 것 앞에서 "플러그인이 물었다:" 한 줄만 보이면, 사람은 **무엇이
    // 사라지는지 모른 채** 누른다. 문구의 주인은 스펙이다(`title` → 물음 · `note` → 상세).
    let ask: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "confirm",
        "title": "2개를 지웁니다 — 되돌릴 수 없습니다", "hint": "", "rows": [],
        "text": "", "note": "a.txt, b.txt", "selected": 0, "keys": {"enter": "apply"}
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), ask], &[]);
    assert!(
        painted_contains(&painted, "되돌릴 수 없습니다"),
        "플러그인이 쓴 물음이 안 보인다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "a.txt, b.txt"),
        "무엇이 사라지는지가 안 보인다: {painted:?}"
    );
    assert!(
        !painted_contains(&painted, "서버의 물음"),
        "폴백 문구가 플러그인의 물음을 덮었다: {painted:?}"
    );
}

#[test]
fn a_plugin_screen_puts_the_cursor_where_the_spec_says() {
    // 목록을 갈아 끼우는 것은 늘 사용자의 손짓에 대한 답이다(디렉터리 이동·태그) —
    // 어디에 커서를 놓아야 하는지는 **만든 쪽**이 알고, 그 칸이 `selected` 다.
    // 이 배선이 없던 동안 그 칸은 아무도 안 읽는 죽은 칸이었다.
    let sent = sent_after(
        vec![layout_one_pane(), mdir_table_screen(2)],
        &[(Key::Char('t'), Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action")
        .unwrap_or_else(|| panic!("액션이 안 나갔다: {frames:?}"));
    assert_eq!(
        action["input"], "/tmp/x/a.txt",
        "스펙이 고른 줄이 아니라 다른 줄이 실렸다: {action:?}"
    );
    assert_eq!(action["row"], 2, "{action:?}");
}

#[test]
fn a_detail_screen_does_not_steal_the_place_you_were_at() {
    // 글 화면(상세)은 고르는 화면이 아니다 — 거기서 커서를 건드리면 `Esc` 로 목록에
    // 돌아왔을 때 자리를 잃는다(`selected` 를 무턱대고 따르면 생기는 반대쪽 결함).
    let detail: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "text",
        "title": "a.txt", "hint": "", "rows": [], "text": "가나다",
        "note": "", "selected": 0, "keys": {}
    }))
    .unwrap();
    let sent = sent_after(
        vec![layout_one_pane(), mdir_table_screen(2), detail],
        &[(Key::Escape, Mods::NONE), (Key::Char('d'), Mods::NONE)],
    );
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let action = frames
        .iter()
        .find(|f| f["action"] == "plugin_action" && f["do"] == "delete")
        .unwrap_or_else(|| panic!("목록으로 못 돌아왔다: {frames:?}"));
    assert_eq!(
        action["input"], "/tmp/x/a.txt",
        "상세를 보고 왔더니 커서가 옮겨져 있었다: {action:?}"
    );
}

#[test]
fn cancelling_a_plugin_confirm_does_nothing_at_all() {
    // 기본이 '아니오'인 화면이다 — 취소가 곧 "아무 일도 안 일어남"이라야 한다.
    let ask: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "confirm",
        "title": "삭제", "hint": "", "rows": [], "text": "정말 지울까?", "note": "",
        "selected": 0, "keys": {"enter": "delete"}
    }))
    .unwrap();
    let sent = sent_after(vec![layout_one_pane(), ask], &[(Key::Escape, Mods::NONE)]);
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    assert!(
        !frames.iter().any(|f| f["action"] == "plugin_action"),
        "취소했는데 액션이 나갔다: {frames:?}"
    );
}

/// 서버가 «앱이 도는 패널을 닫을까» 를 묻는 판(pytmux-1006 · 화면 id `close-busy`).
fn close_busy_ask() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "close-busy", "kind": "confirm",
        "title": "이 패널에서 python 이(가) 실행 중입니다. 정말 닫을까요?", "hint": "",
        "rows": [], "text": "", "note": "", "selected": 0, "keys": {"enter": "apply"},
        "i18n": {"title": {"fmt": "이 패널에서 {procs} 이(가) 실행 중입니다. 정말 닫을까요?",
                           "args": {"procs": "python"}}}
    }))
    .unwrap()
}

#[test]
fn a_busy_close_ask_from_the_server_is_shown_and_yes_answers_apply() {
    // pytmux-1006 — 친 kill-pane 에 서버가 확인 판을 보낸다. 요청 없이 와도 뜨고(앱 이름이
    // 보인다), `y` 는 그 판의 `apply` 를 `input: "y"` 로 돌려준다 — 서버가 대상을 닫는다.
    let painted = painted_after(vec![layout_one_pane(), close_busy_ask()], &[]);
    assert!(painted_contains(&painted, "python"), "무엇이 도는지가 안 보인다: {painted:?}");
    let sent = sent_after(vec![layout_one_pane(), close_busy_ask()], &[(Key::Char('y'), Mods::NONE)]);
    let frames: Vec<serde_json::Value> = sent.iter().map(|o| o.to_frame()).collect();
    let answers: Vec<&serde_json::Value> =
        frames.iter().filter(|f| f["action"] == "plugin_action").collect();
    assert_eq!(answers.len(), 1, "답이 한 번 나가야 한다: {frames:?}");
    assert_eq!(
        (answers[0]["id"].as_str(), answers[0]["do"].as_str(), answers[0]["input"].as_str()),
        (Some("close-busy"), Some("apply"), Some("y")),
        "{frames:?}"
    );
    // Enter 는 기본 '아니오' — 아무것도 안 나간다(되돌릴 수 없는 판의 규칙).
    let sent = sent_after(vec![layout_one_pane(), close_busy_ask()], &[(Key::Enter, Mods::NONE)]);
    assert!(
        !sent.iter().map(|o| o.to_frame()).any(|f| f["action"] == "plugin_action"),
        "Enter(기본 아니오)로 닫기가 나갔다"
    );
}

#[test]
fn the_input_method_state_goes_up_as_a_fact_not_a_drawing() {
    // ★ 이 배선은 오래 **라이브 스크린샷으로만** 잡혔다(GUI 에 큐 오라클이 없다던 그
    // 자리). 한/영을 묻는 일만 OS 에 남기고 올리는 일을 갈라 두니 여기서 잴 수 있다.
    //
    // 우리가 보내는 것은 **사실뿐**이다 — 어디에 무슨 색으로 그릴지는 플러그인이
    // 정한다(설계 Tier D · §4.4). 종전에는 우리가 그림까지 들고 있었고 자리가 정본과
    // 갈려 있었다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();

    assert!(view.report_ime(Some("한")), "바뀐 것을 안 알렸다");
    view.pump_headless();          // 모아 둔 것을 실제로 보낸다
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let fact = frames
        .iter()
        .find(|f| f["action"] == "client_fact")
        .unwrap_or_else(|| panic!("사실이 안 올라갔다: {frames:?}"));
    assert_eq!(fact["name"], "ime");
    assert_eq!(fact["value"], "한");

    // 같은 값은 다시 안 올린다 — 0.3초마다 같은 말을 하면 서버가 매번 다시 그린다.
    assert!(!view.report_ime(Some("한")), "안 바뀌었는데 또 올렸다");

    // 끄는 것도 사실이다: 값이 비면 서버가 그 사실을 지운다(배지가 사라진다).
    assert!(view.report_ime(None));
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let last = frames
        .iter()
        .filter(|f| f["action"] == "client_fact")
        .next_back()
        .unwrap();
    assert!(last["value"].is_null(), "끔이 안 올라갔다: {last}");
}

// ── 셀 격자(§10-21ⓙ) · 블록 문자(§10-21ⓘ) ──────────────────────────────────
//
// 제보 둘의 뿌리가 하나다: **가로 자리를 글꼴이 정하고 있었다.** 캔버스가 한 줄을 런
// 통짜로 셰이퍼에 넘기면, 폴백 글꼴에서 오는 글자(한글·블록)의 진폭이 칸너비의 정수배가
// 아닐 때 그 뒤가 전부 밀린다.
//
// 그래서 격자를 클라가 잡는다. 아래 오라클은 그 **나누기 규칙**을 글꼴 없이 잰다 —
// 시험 폰트는 폭이 0이라 픽셀은 못 재지만(이 파일 머리말), 규칙은 순수 함수다.

#[test]
fn a_pure_ascii_run_stays_one_piece() {
    // 화면의 대부분이 여기다. 한 칸에 하나씩 만들면 80x24 에 1,920 조각이 생긴다.
    let segs = SessionView::grid_segments("hello world");
    assert_eq!(segs.len(), 1, "ASCII 를 쪼갰다: {segs:?}");
    assert_eq!(segs[0], ("hello world".to_owned(), 11));
}

#[test]
fn each_hangul_char_gets_its_own_cell_box() {
    // ★ 이것이 ⓙ 의 처방이다. 한글을 이어 붙이면 그 안에서 밀린 만큼 뒤가 밀린다.
    let segs = SessionView::grid_segments("가나다");
    assert_eq!(segs.len(), 3, "한글을 한 덩이로 뒀다: {segs:?}");
    for seg in &segs {
        assert_eq!(seg.1, 2, "한글은 두 칸이다: {seg:?}");
    }
}

#[test]
fn ascii_and_hangul_alternate_without_losing_a_character() {
    // 나누기가 글자를 먹으면 화면에서 조용히 사라진다.
    let segs = SessionView::grid_segments("ab가cd나");
    let joined: String = segs.iter().map(|(s, _)| s.as_str()).collect();
    assert_eq!(joined, "ab가cd나", "나누며 글자가 바뀌었다: {segs:?}");
    assert_eq!(
        segs.iter().map(|(_, c)| *c).collect::<Vec<_>>(),
        vec![2, 2, 2, 2],
        "칸 수가 틀리면 그 뒤가 통째로 밀린다: {segs:?}"
    );
}

#[test]
fn the_cell_count_of_a_row_is_what_the_server_counted() {
    // ★ 이 합이 곧 그 줄의 폭이다. 여기가 어긋나면 우리가 잡은 격자가 서버의 격자와
    //   다른 뜻이 되어, 마우스 셀 산수·테두리·커서가 한꺼번에 어긋난다.
    for text in ["hello", "가나다", "a가b나c", "─│┌", ""] {
        let ours: usize = SessionView::grid_segments(text).iter().map(|(_, c)| c).sum();
        let server: usize = text
            .chars()
            .map(|c| proto::compose::char_cells(c).max(1))
            .sum();
        assert_eq!(ours, server, "{text:?} 의 칸 수가 서버와 다르다");
    }
}

#[test]
fn an_empty_run_makes_no_pieces() {
    assert!(SessionView::grid_segments("").is_empty());
}

/// 블록 문자가 든 캔버스 하나.
fn canvas_with(text: &str) -> proto::canvas::Canvas {
    let mut canvas = proto::canvas::Canvas::new(text.chars().count().max(4), 1);
    canvas.put_text(0, 0, text, CellStyle::default());
    canvas
}

#[test]
fn block_characters_become_rectangles_at_their_own_cells() {
    // 자리(칸 좌표)가 틀리면 그림이 통째로 어긋난다 — 마스코트 제보가 그것이다.
    let blocks = SessionView::block_cells(&canvas_with("a█b▀"));
    assert_eq!(blocks.len(), 2, "블록 둘을 못 찾았다");
    assert_eq!((blocks[0].x, blocks[0].y), (1, 0));
    assert_eq!((blocks[1].x, blocks[1].y), (3, 0));
    assert_eq!(blocks[1].fill, proto::canvas::block_fills('▀').unwrap()[0]);
}

#[test]
fn a_canvas_without_blocks_asks_for_no_rectangles() {
    // 빈 목록이라야 오버레이가 그 프레임에 아무 일도 안 한다.
    assert!(SessionView::block_cells(&canvas_with("hello")).is_empty());
}

#[test]
fn the_blanked_set_and_the_rectangles_come_from_the_same_judgement() {
    // ★ 둘이 갈리면 글리프와 사각형이 겹쳐 보이거나(칸을 안 비움) 그림이 통째로
    //   사라진다(사각형을 안 그림). 테두리 쪽에서 이미 굳은 규율이다.
    let canvas = canvas_with("░▒a▓");
    let from_rects: std::collections::BTreeSet<(u16, u16)> = SessionView::block_cells(&canvas)
        .into_iter()
        .map(|b| (b.x, b.y))
        .collect();
    assert_eq!(from_rects, SessionView::block_cell_set(&canvas));
    assert_eq!(from_rects.len(), 3);
}

#[test]
fn a_block_cell_is_not_painted_as_a_glyph() {
    // ★ **그려진 프레임**에서 잰다(순수 함수 둘이 맞아도 render_row 가 안 비우면
    //   글리프와 사각형이 겹친다 — 그 배선이 이 오라클의 대상이다).
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["AA█BB", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let painted = painted_after(vec![layout_one_pane(), screen], &[]);
    // ⚠ **프레임 전체**를 봐야 한다. 줄이 조각으로 나뉘므로("AA" · "█" · "BB") "AA" 가
    //   든 조각만 보면 거기엔 애초에 블록이 없어 **무엇을 해도 통과한다** — 변이를 심어
    //   그 사실을 알았다(판 기하 슬라이스와 같은 종류의 공허함).
    assert!(
        painted_contains(&painted, "AA"),
        "캔버스가 프레임에 없다 — 단언이 공허해진다: {painted:?}"
    );
    assert!(
        painted_contains(&painted, "BB"),
        "블록을 비우며 뒤 글자까지 지웠다: {painted:?}"
    );
    assert!(
        !painted.iter().any(|t| t.contains('█')),
        "블록이 글자로도 그려졌다(사각형과 두 겹이 된다): {painted:?}"
    );
}

#[test]
fn a_measured_cell_size_is_kept_but_a_nonsense_one_is_not() {
    // 0 이나 무한대를 받으면 격자가 한 점으로 접히고, 증상은 "캔버스가 통째로 비었다"다.
    let (link, _tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    assert_eq!(view.cell_px.get(), None, "재기 전에는 없다");
    view.note_cell_size(8., 16.);
    assert_eq!(view.cell_px.get(), Some((8., 16.)));
    view.note_cell_size(0., 16.);
    view.note_cell_size(f32::INFINITY, 16.);
    assert_eq!(view.cell_px.get(), Some((8., 16.)), "말이 안 되는 값을 받았다");
}

/// 그려진 글자를 **가로 자리와 함께** 돌려준다 — 격자가 잡혔나를 재는 자리용.
///
/// # 왜 이것만은 폭을 잴 수 있나
///
/// 시험 폰트는 글자 폭이 0이라 셰이퍼가 놓는 자리는 못 잰다(위 절 머리말). 그런데
/// §10-21ⓙ 의 처방이 바로 **자리를 셰이퍼에서 뺏는 것**이다 — 못박은 조각의 가로 자리는
/// 우리가 준 칸너비가 정하므로 글꼴과 무관하다. 그래서 이 오라클은 **고친 뒤에야
/// 성립한다**: 종전 코드에서는 전부 0에 겹쳐 나온다.
fn painted_x(
    messages: Vec<ServerMessage>,
    cell: (f32, f32),
) -> Vec<(String, f32)> {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), move |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in messages {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        // 실행 경로에서는 `report_size` 가 자리표에서 재어 남긴다. 헤드리스에는 창이
        // 없으니 같은 값을 직접 놓는다 — 재는 자리가 아니라 **쓰는 자리**를 시험한다.
        view.note_cell_size(cell.0, cell.1);
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            scene
                .painted_texts()
                .map(|t| (t.text.clone(), t.bounds.origin().x()))
                .collect()
        })
    })
}

fn hangul_screen(text: &str) -> Vec<ServerMessage> {
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[[text, {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    vec![layout_one_pane(), screen]
}

#[test]
fn each_wide_glyph_lands_on_its_own_cell_boundary() {
    // ★ ⓙ 의 본체다. 한글 셋을 그리면 자리가 0·2칸·4칸이어야 한다 — 셰이퍼가 놓으면
    //   (시험 폰트에서) 전부 0 에 겹치고, 실제 글꼴에서는 진폭만큼 밀린다.
    let boxes = painted_x(hangul_screen("가나다"), (10., 20.));
    let xs: Vec<f32> = ["가", "나", "다"]
        .iter()
        .map(|ch| {
            boxes
                .iter()
                .find(|(t, _)| t == ch)
                .unwrap_or_else(|| panic!("{ch} 가 프레임에 없다: {boxes:?}"))
                .1
        })
        .collect();
    // 창 왼쪽 여백만큼 통째로 밀려 있으므로 **첫 글자를 기준**으로 잰다.
    assert_eq!(xs[1] - xs[0], 20., "둘째 글자가 두 칸 뒤가 아니다: {xs:?}");
    assert_eq!(xs[2] - xs[1], 20., "셋째 글자가 두 칸 뒤가 아니다: {xs:?}");
}

#[test]
fn a_wide_glyph_after_ascii_still_lands_on_the_grid() {
    // ASCII 는 고정폭 글꼴이 놓는다(시험 폰트에서는 폭 0). 그 **뒤에** 오는 한글이
    // 서로 두 칸씩 벌어지는지를 본다 — 조각 하나라도 안 못박히면 여기가 무너진다.
    let boxes = painted_x(hangul_screen("ab가나"), (10., 20.));
    let ga = boxes.iter().find(|(t, _)| t == "가").expect("가 없다").1;
    let na = boxes.iter().find(|(t, _)| t == "나").expect("나 없다").1;
    assert_eq!(na - ga, 20., "한글 사이가 두 칸이 아니다: {boxes:?}");
}

#[test]
fn the_grid_follows_the_measured_cell_width() {
    // 칸너비가 배율로 바뀌면(§10-21ⓐ) 격자도 따라와야 한다 — 상수를 박아 두면 배율을
    // 바꾼 순간 조용히 어긋난다.
    let wide = painted_x(hangul_screen("가나"), (20., 40.));
    let ga = wide.iter().find(|(t, _)| t == "가").unwrap().1;
    let na = wide.iter().find(|(t, _)| t == "나").unwrap().1;
    assert_eq!(na - ga, 40., "칸너비 20 이면 두 칸은 40 이다: {wide:?}");
}

// ── 팔레트 세 칸 · 설명 접기(§10-21ⓞ·ⓗ⑶) ───────────────────────────────────

fn palette_pieces(filter: &str) -> Vec<String> {
    let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend(filter.chars().map(|c| (Key::Char(c), Mods::NONE)));
    painted_after(three_tabs(), &keys)
}

#[test]
fn a_palette_row_is_drawn_as_three_separate_pieces() {
    // ★ 제보의 요구가 "색으로 구분"이라 **조각이 갈려 있어야** 한다 — 한 덩이면 색이
    //   하나뿐이다. 이름과 옵션이 따로 그려지는지가 그 증거다.
    let pieces = palette_pieces("split-window");
    assert!(
        pieces.iter().any(|p| p == "split-window"),
        "이름 칸이 따로 안 그려졌다: {pieces:?}"
    );
    assert!(
        pieces.iter().any(|p| p == "-h"),
        "옵션 칸이 따로 안 그려졌다(이름에 붙어 있다): {pieces:?}"
    );
    assert!(
        !pieces.iter().any(|p| p.starts_with("split-window -h ")),
        "이름·옵션·설명이 아직 한 덩이다: {pieces:?}"
    );
}

#[test]
fn the_split_rule_is_the_core_one() {
    // 뷰가 자기 규칙으로 자르면 두 클라가 갈린다 — core 의 것을 쓰는지 값으로 확인한다.
    assert_eq!(proto::palette::split_name("split-window -h"), ("split-window", "-h"));
    let pieces = palette_pieces("select-pane");
    assert!(
        pieces.iter().any(|p| p == "-t next"),
        "여러 낱말 옵션이 한 덩이로 안 그려졌다: {pieces:?}"
    );
}

#[test]
fn a_long_description_wraps_instead_of_pushing_the_panel() {
    // ⓗ⑶ — 접어서 **보이고**, 판은 그대로. 접힌 줄은 설명 칸 아래에 이어 붙는다.
    //
    // ⚠ 설명은 서버가 준 것으로 넣는다. 코어 표의 설명은 이 폭에서 안 접히고, 접히지
    //   않는 표본으로는 이 오라클이 아무것도 안 잰다(공허해진다).
    let cols = SessionView::PANEL_COLS
        - (SessionView::PAL_NAME_COLS + SessionView::PAL_OPTS_COLS + 2);
    let long = "가나다라마바사 ".repeat(12);
    let lines = proto::palette::wrap(long.trim(), cols);
    assert!(lines.len() > 1, "이 설명은 접혀야 한다 — 오라클이 뜻을 잃는다");

    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [{"name": "verbose-thing", "desc": long.trim(), "cat": "설정/기타"}],
            "noarg": [], "menu_items": [], "settings": [], "setting_cats": []
        }
    }))
    .unwrap();
    let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("verbose".chars().map(|c| (Key::Char(c), Mods::NONE)));
    let pieces = painted_after(vec![layout_one_pane(), status], &keys);
    for chunk in &lines {
        assert!(
            pieces.iter().any(|p| p == chunk),
            "접힌 줄이 안 그려졌다: {chunk:?} / {pieces:?}"
        );
    }
}

/// 그려진 **면**(배경 사각형)을 색과 세로 구간으로 돌려준다 — `(색, 위, 아래)`.
///
/// 왜 글자 오라클로 안 되나: 하이라이트가 한 덩이인지 줄마다 끊겼는지는 **면**의 성질이고,
/// 글자 기록(`painted_texts`)에는 그 정보가 없다. 끊긴 하이라이트는 글자로 재면 언제나
/// 초록이다(글자는 어느 쪽이든 다 그려진다 — pytmux-157 이 그렇게 안 잡혔다).
fn painted_fills(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<(ColorU, f32, f32)> {
    painted_scene(messages, keys, |scene| {
        scene
            .layers()
            .flat_map(|layer| layer.rects.iter())
            .filter_map(|r| match r.background {
                warpui::elements::Fill::Solid(c) => {
                    Some((c, r.bounds.origin().y(), r.bounds.lower_left().y()))
                }
                _ => None,
            })
            .collect()
    })
}

/// 고른 줄 배경(`SELECTED_BG`)으로 칠한 면들만.
///
/// ⚠ **이 색은 활성 탭도 쓴다**(`theme::ACTIVE` 와 같은 값 — `theme.rs` 머리말). 그래서
/// 목록의 하이라이트를 재려면 색만으로 좁히면 안 되고 **그 줄을 덮는 면**을 골라야 한다
/// (`fills_covering`) — 색으로만 세면 탭바까지 세어 단언이 조용히 어긋난다(실측 3조각).
fn selected_fills(messages: Vec<ServerMessage>, keys: &[(Key, Mods)]) -> Vec<(f32, f32)> {
    painted_fills(messages, keys)
        .into_iter()
        .filter(|(c, _, _)| *c == palette::SELECTED_BG)
        .map(|(_, top, bottom)| (top, bottom))
        .collect()
}

/// 그 세로 자리들 중 하나라도 덮는 면들.
fn fills_covering(fills: &[(f32, f32)], ys: &[f32]) -> Vec<(f32, f32)> {
    fills
        .iter()
        .copied()
        .filter(|(top, bottom)| ys.iter().any(|y| *y >= *top && *y < *bottom))
        .collect()
}

/// 접히는 설명 표본 — 낱말이 **전부 다르다**.
///
/// ⛔ 같은 낱말을 반복해서 만들면 안 된다. 접힌 조각끼리 같은 글이 되거나 한쪽이 다른
/// 쪽의 부분 문자열이 되어, 조각의 세로 자리를 찾을 때 **전부 첫 줄로 접힌다** — 그러면
/// "줄마다 배경" 변이를 넣어도 오라클이 통과한다(실측으로 그렇게 통과했다).
fn wrapping_desc() -> String {
    (1..=40).map(|i| format!("낱말{i:02}")).collect::<Vec<_>>().join(" ")
}

/// 그 글자가 **그대로**(부분 일치가 아니라) 그려진 세로 자리. 두 번 그려졌으면 실패다 —
/// 어느 쪽을 잰 것인지 모르는 값으로 기하를 단언하면 안 된다.
fn painted_y_exact(boxes: &[(String, f32)], needle: &str) -> f32 {
    let hits: Vec<f32> = boxes.iter().filter(|(t, _)| t == needle).map(|(_, y)| *y).collect();
    assert_eq!(hits.len(), 1, "{needle:?} 가 {}번 그려졌다: {boxes:?}", hits.len());
    hits[0]
}

#[test]
fn the_fill_oracle_itself_sees_the_selected_row() {
    // ★ 이 오라클이 먼저다 — 면 기록이 안 잡히면 아래 "한 덩이" 단언은 0 개를 보고도
    //   조용히 통과한다(부정 단언만 남는 오라클 금지).
    let fills = selected_fills(
        three_tabs(),
        &[(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)],
    );
    assert!(
        !fills.is_empty(),
        "고른 줄 배경이 한 면도 안 잡혔다 — 오라클이 죽었다"
    );
    assert!(
        fills.iter().all(|(top, bottom)| bottom > top),
        "높이가 0 인 면이 있다: {fills:?}"
    );
}

#[test]
fn a_wrapped_palette_row_is_one_unbroken_highlight() {
    // pytmux-157 — 접힌 설명이 **줄마다 따로** 칠해져 한 항목이 두 항목처럼 읽혔다.
    // 판의 열은 줄 사이에 `PANEL_ROW_SPACING` 을 두므로, 줄마다 배경을 깔면 그 간격에
    // 판 배경이 드러나 하이라이트가 끊긴다(실측 3px).
    let cols = SessionView::PANEL_COLS
        - (SessionView::PAL_NAME_COLS + SessionView::PAL_OPTS_COLS + 2);
    let long = wrapping_desc();
    let lines = proto::palette::wrap(&long, cols);
    assert!(lines.len() > 1, "이 설명은 접혀야 한다 — 오라클이 뜻을 잃는다");

    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [{"name": "verbose-thing", "desc": long, "cat": "설정/기타"}],
            "noarg": [], "menu_items": [], "settings": [], "setting_cats": []
        }
    }))
    .unwrap();
    let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
    keys.extend("verbose".chars().map(|c| (Key::Char(c), Mods::NONE)));
    let msgs = vec![layout_one_pane(), status];

    // 필터가 하나만 남기므로 그 항목이 곧 고른 줄이다(단언의 전제).
    let pieces = painted_after(msgs.clone(), &keys);
    assert!(
        pieces.iter().filter(|p| *p == "verbose-thing").count() == 1,
        "이 필터가 한 항목만 남기지 않았다 — 단언이 뜻을 잃는다: {pieces:?}"
    );

    // 접힌 줄들이 실제로 그려진 세로 자리 — 하이라이트는 **이 자리들을** 덮어야 한다.
    let boxes = painted_boxes(msgs.clone(), &keys);
    let ys: Vec<f32> = lines.iter().map(|chunk| painted_y_exact(&boxes, chunk)).collect();
    assert!(
        ys.windows(2).all(|w| w[0] < w[1]),
        "접힌 줄들이 다른 자리에 안 그려졌다 — 단언이 뜻을 잃는다: {ys:?}"
    );

    let fills = selected_fills(msgs, &keys);
    let covering = fills_covering(&fills, &ys);
    assert_eq!(
        covering.len(),
        1,
        "접힌 항목의 하이라이트가 {}조각으로 갈렸다(줄마다 배경): {covering:?} / 줄 {ys:?}",
        covering.len()
    );

    // 그리고 그 한 면이 접힌 줄 **전부**를 덮어야 한다 — 첫 줄만 덮으면 여전히 두 개로
    // 읽힌다(조각 수만 세면 그 변이가 살아남는다).
    let (top, bottom) = covering[0];
    for (chunk, y) in lines.iter().zip(&ys) {
        assert!(
            *y >= top && *y < bottom,
            "접힌 줄이 하이라이트 밖에 있다: {chunk:?} y={y} / 면=({top}, {bottom})"
        );
    }
}

#[test]
fn a_wrapped_row_does_not_change_the_row_pitch() {
    // 한 덩이로 묶으면서 안쪽 행간을 판의 것과 다르게 두면, 접힌 항목만 높이가 어긋나
    // 「예산 = 줄 수」 셈과 실제 픽셀이 갈린다 — 그래서 상수가 한 벌이어야 한다.
    let cols = SessionView::PANEL_COLS
        - (SessionView::PAL_NAME_COLS + SessionView::PAL_OPTS_COLS + 2);
    let long = wrapping_desc();
    let lines = proto::palette::wrap(&long, cols);
    assert!(lines.len() >= 2, "이 표본은 접혀야 한다: {lines:?}");
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [
                {"name": "verbose-thing", "desc": long, "cat": "설정/기타"},
                {"name": "brief-thing", "desc": "짧다", "cat": "설정/기타"}
            ],
            "noarg": [], "menu_items": [], "settings": [], "setting_cats": []
        }
    }))
    .unwrap();
    let msgs = vec![layout_one_pane(), status];
    // 그 항목의 하이라이트 높이 — 고른 줄에 실제로 그려진 글자 자리로 면을 고른다
    // (색만으로 좁히면 활성 탭이 섞인다 · `selected_fills` 머리말).
    let height = |filter: &str, rows: &[String]| {
        let mut keys = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
        keys.extend(filter.chars().map(|c| (Key::Char(c), Mods::NONE)));
        let boxes = painted_boxes(msgs.clone(), &keys);
        let ys: Vec<f32> = rows.iter().map(|row| painted_y_exact(&boxes, row)).collect();
        let fills = selected_fills(msgs.clone(), &keys);
        let covering = fills_covering(&fills, &ys);
        assert_eq!(
            covering.len(),
            1,
            "{filter}: 하이라이트가 한 면이 아니다: {covering:?} / 줄 {ys:?}"
        );
        covering[0].1 - covering[0].0
    };
    let one = height("brief", &["짧다".to_owned()]);
    let many = height("verbose", &lines);
    // 접힌 항목의 높이 = 한 줄 높이 × 줄 수 + 행간 × (줄 수 − 1). 종전 그림(줄마다 상자)과
    // 같은 값이라, 이 CL 은 **짬을 무엇이 칠하는가**만 바꿨다는 뜻이다.
    let rows = lines.len() as f32;
    let expected = one * rows + SessionView::PANEL_ROW_SPACING * (rows - 1.);
    assert!(
        (many - expected).abs() < 0.5,
        "접힌 항목의 높이가 판의 행간과 어긋난다: 한 줄 {one} · {rows}줄 {many} · 기대 {expected}"
    );
}

#[test]
fn wrapping_never_spends_more_rows_than_the_panel_has() {
    // 접히는 만큼 줄이 늘므로, 예산을 안 지키면 **접기 때문에** 판이 넘친다.
    let boxes = painted_boxes(three_tabs(), &[(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)]);
    let mut ys: Vec<i64> = boxes.iter().map(|(_, y)| y.round() as i64).collect();
    ys.sort_unstable();
    ys.dedup();
    // 창 600px · 줄 높이가 폰트에서 오므로 절대값은 못 박는다 — **넘치지 않음**만 본다.
    let bottom = ys.last().copied().unwrap_or(0);
    assert!(bottom <= 600, "판이 창 밖으로 나갔다(맨 아래 줄 y={bottom})");
}

#[test]
fn ctrl_tab_moves_the_panel_tab_while_a_panel_is_open() {
    // ⓗ⑷ — ⓕ 가 `Ctrl+Tab` 을 세션 전역으로 가져갔으므로 우선순위를 정해야 했다.
    // 판이 위에 있으면 판이 이긴다(화면이 떠 있으면 모든 키가 그 화면의 것 — core 규칙).
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Char(':'), Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Commands), "팔레트가 안 열렸다");
    let before = view.screens.palette_tab();
    view.alt_tab_step_for_test(true);
    assert_eq!(
        view.screens.palette_tab(),
        before + 1,
        "판이 떠 있는데 Ctrl+Tab 이 분류 탭을 안 옮겼다"
    );
    // 그리고 **세션 탭 스위처를 열지 않았다** — 그것이 이 우선순위의 요점이다.
    assert_eq!(view.screens.top(), Some(Screen::Commands), "판이 스위처로 바뀌었다");
}

#[test]
fn ctrl_tab_still_switches_session_tabs_when_no_panel_is_open() {
    // 반대쪽도 지킨다 — 판이 없으면 ⓕ 의 동선 그대로다(이 단언이 없으면 위 우선순위가
    // 세션 탭 전환을 통째로 죽여도 통과한다).
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert_eq!(view.screens.top(), None, "판이 없어야 한다");
    view.alt_tab_step_for_test(true);
    assert_eq!(view.screens.top(), Some(Screen::Tabs), "스위처가 안 열렸다");
}

// ── 작성창 빈 줄(§10-21ⓒ2) ──────────────────────────────────────────────────

/// 작성창을 `seed` 로 열고 **그려진 줄의 세로 자리들**을 돌려준다.
fn compose_rows(seed: &str) -> Vec<f32> {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    let seed = seed.to_owned();
    warpui::App::test((), move |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.screens.open_compose(&seed);
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let mut ys: Vec<f32> = scene.painted_texts().map(|t| t.bounds.origin().y()).collect();
            ys.sort_by(|a, b| a.partial_cmp(b).unwrap());
            ys.dedup();
            ys
        })
    })
}

#[test]
fn consecutive_blank_lines_each_take_a_row() {
    // ★ 제보 그대로 — 빈 줄을 연달아 넣으면 그만큼 줄이 있어야 한다. 종전에는 자식이
    //   없는 행 상자의 높이가 0 이라 **커서가 놓인 빈 줄 하나만** 보였다.
    let one = compose_rows("a\nb").len();
    let three = compose_rows("a\n\n\n\nb").len();
    assert_eq!(
        three,
        one + 3,
        "빈 줄 셋이 자리를 안 차지했다(줄 자리: {one} → {three})"
    );
}

#[test]
fn compose_ctrl_c_copies_and_ctrl_v_reads_the_os_clipboard() {
    // pytmux-711: 작성창의 Ctrl+C/X/V 가 Ctrl 조합 «삼킴»에 걸려 아무 일도 안 했다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.screens.open_compose("hello world");
    for _ in 0..5 {
        view.handle_key(Key::ShiftLeft, Mods::NONE);
    }
    view.handle_key(Key::Char('c'), Mods::CTRL);
    assert_eq!(view.copied_for_test.as_deref(), Some("world"), "Ctrl+C 가 고른 글을 안 복사했다");
    assert_eq!(view.screens.top(), Some(Screen::Compose), "복사가 작성창을 닫았다");
    view.handle_key(Key::Char('x'), Mods::CTRL);
    assert_eq!(view.screens.editor().unwrap().text(), "hello ", "Ctrl+X 가 안 잘랐다");
    assert!(!view.paste_requested_for_test());
    view.handle_key(Key::Char('v'), Mods::CTRL);
    assert!(view.paste_requested_for_test(), "Ctrl+V 가 클립보드 읽기를 청하지 않았다");
    assert_eq!(view.screens.top(), Some(Screen::Compose));
}

#[test]
fn a_blank_line_does_not_leak_into_the_text() {
    // ⚠ 그림으로 놓은 공백이 **내용**에 새면 보낸 글이 달라진다. 작성창의 글은
    //   `editor.lines()` 가 쥐고 있고 그림은 거기서 나오므로, 그 목록을 직접 본다.
    let (link, _tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.screens.open_compose("a\n\nb");
    let lines: Vec<String> = view
        .screens
        .editor()
        .expect("작성창이 안 열렸다")
        .lines()
        .to_vec();
    assert_eq!(lines, vec!["a".to_owned(), String::new(), "b".to_owned()]);
}


// ── 대문자 바인딩(§10-21ⓒ3) ─────────────────────────────────────────────────
//
// 제보는 "탭 고정이 GUI 에서 안 된다"였고, 핸드오프의 유력 가설은 **shift+글자가 대문자로
// 안 접힌다**(그래서 표의 `shift-P` 와 안 맞는다)였다. 그 가설은 **틀렸다** — 상류
// `get_input_key` 가 이미 접는다(`warpui/.../key_events.rs`: *"If the key is a character
// AND shift is pressed, we force the key to uppercase"*). 아래가 그 사실을 못박는다.

#[test]
fn esc_shift_p_sends_the_pin_command() {
    // ★ 제보의 동선 그대로 — 이 줄이 초록이면 **클라 쪽은 끝까지 간다**(라이브 컷도 같다).
    let out = sent_after(
        three_tabs(),
        &[(Key::Escape, Mods::NONE), (Key::Char('P'), Mods::NONE)],
    );
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(Command::TogglePin { .. }))),
        "esc Shift+P 가 고정 명령을 안 보냈다: {out:?}"
    );
    // ★ **자리를 실어야 원격 탭에도 걸린다**(§10-21ⓒ3 — 사용자 답: "원격 탭이 핀이
    //   안 됨"). 서버의 기본값(`sess.active_index`)은 로컬 탭의 자리라 원격에서 어긋난다.
    let idx = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::TogglePin { index }) => Some(*index),
        _ => None,
    });
    assert_eq!(idx, Some(Some(0)), "활성 탭의 자리를 안 실었다: {out:?}");
}

#[test]
fn every_uppercase_binding_is_reachable_from_a_shifted_keystroke() {
    // 이것은 **부류**다: 표의 `shift-<대문자>` 가 여덟이고, 키 변환이 한 자리에서
    // 어긋나면 여덟이 한꺼번에 죽는다(그리고 조용하다). 상류가 주는 모양
    // (`key: "P"` + `shift: true`)을 그대로 넣어 표까지 닿는지 본다.
    for (name, ch) in [
        ("shift-G", 'G'),
        ("shift-H", 'H'),
        ("shift-J", 'J'),
        ("shift-K", 'K'),
        ("shift-L", 'L'),
        ("shift-P", 'P'),
        ("shift-R", 'R'),
        ("shift-T", 'T'),
    ] {
        let ks = ks(&ch.to_string(), false, false, true);
        let (key, mods) =
            SessionView::key_from_keystroke(&ks).unwrap_or_else(|| panic!("{name}: 키를 못 만들었다"));
        assert_eq!(key, Key::Char(ch), "{name}: 대문자로 안 접혔다");
        assert_eq!(
            base::keys::binding_name_with(key, mods).as_deref(),
            Some(name),
            "{name}: 표 이름으로 안 돌아간다"
        );
    }
}

/// 로컬 1 + 원격 2(같은 호스트) · 원격 `#2` 가 활성 — pytmux-601 의 자리.
fn remote_tab_active() -> Vec<ServerMessage> {
    vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [
                {"index": 0, "name": "로컬"},
                {"index": 1, "name": "⇄box:하나", "remote": true},
                {"index": 2, "name": "⇄box:둘", "remote": true, "active": true},
            ]
        }))
        .unwrap(),
    ]
}

#[test]
fn closing_a_remote_tab_detaches_that_one_tab_on_every_road() {
    // ★ pytmux-601 · 정본 `confirm_kill_tab` 첫 갈래와 `clientcmd` 의 `kill-tab` 갈래:
    // 활성 탭이 원격이면 `kill_window`(서버가 «원격 탭에서는 사용할 수 없는 명령입니다» 로
    // 거절한다) 대신 `remote_detach(host, index=<병합 전역 index>)` 로 **그 탭 하나만** 뗀다.
    //
    // 확인 판을 거치는 길 둘을 잰다 — `[x]` 클릭 · 키(`Action::KillTab` = prefix `&`·탭바 `x`).
    // 둘 다 같은 확인 판을 거쳐 같은 명령이 나가야 한다. **친** `kill-tab`(팔레트 · 명령 줄)은
    // 정본처럼 확인 없이 나간다 — 바로 아래 시험이 잰다(pytmux-624).
    use base::chrome::ClickTarget;
    use base::TabSpot;
    type Road = fn(&mut SessionView);
    let roads: [(&str, Road); 2] = [
        ("[x] 클릭", |v| {
            v.chrome_click(ClickTarget::Spot(TabSpot::Close));
        }),
        ("키(KillTab)", |v| {
            v.apply_action_for_test(base::Action::KillTab);
        }),
    ];
    for (name, road) in roads {
        let (mut view, tx, sent) = harness();
        for msg in remote_tab_active() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        road(&mut view);
        view.pump_headless();
        // 확인 판의 제목이 «pytmux 종료» 가 아니다(로컬 탭이 하나뿐인데도) — 닫히는 것은 원격 탭이다.
        assert_eq!(
            view.screens.confirm_title(),
            Some("원격 탭 분리"),
            "{name}: 확인 판이 원격 분리가 아니다"
        );
        assert!(
            view.screens.confirm_question().contains("box"),
            "{name}: 물음에 호스트가 없다: {:?}",
            view.screens.confirm_question()
        );
        // 확인 전에는 아무것도 안 나간다.
        assert!(
            !sent.lock().unwrap().iter().any(|o| matches!(
                o,
                Outgoing::Command(Command::RemoteDetach { .. } | Command::KillWindow)
            )),
            "{name}: 확인 없이 나갔다"
        );
        view.handle_key(Key::Char('y'), Mods::NONE);
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        let detach: Vec<_> = out
            .iter()
            .filter_map(|o| match o {
                Outgoing::Command(Command::RemoteDetach { host, index }) => {
                    Some((host.clone(), *index))
                }
                _ => None,
            })
            .collect();
        assert_eq!(
            detach,
            vec![("box".to_owned(), Some(2))],
            "{name}: 활성 원격 탭 하나를 떼는 명령이 아니다: {out:?}"
        );
        assert!(
            !out.iter().any(|o| matches!(o, Outgoing::Command(Command::KillWindow))),
            "{name}: 원격 탭에 kill_window 가 나갔다(서버가 거절한다): {out:?}"
        );
    }
}

#[test]
fn a_typed_kill_tab_goes_out_without_the_confirm_board_on_every_typed_road() {
    // pytmux-624 — 정본 `_run_command` 의 `kill-tab` 갈래는 **클라가** 묻지 않는다(확인 판은 `[x]`·
    // `esc x` 의 몫이다). 친 길 셋(팔레트 · 명령 줄 실행기 · `bind`)과 판의 둘(로컬 · 활성 원격)을 잰다.
    // pytmux-1006 — 로컬 탭은 `ask: true` 를 실어 보낸다(탭 안에서 앱이 돌면 **서버가** 묻는다).
    type Road = fn(&mut SessionView);
    let roads: [(&str, Road); 3] = [
        ("팔레트 kill-tab", |v| {
            v.handle_key(Key::Escape, Mods::NONE);
            v.pump_headless();
            v.handle_key(Key::Char(':'), Mods::NONE);
            v.pump_headless();
            for c in "kill-tab".chars() {
                v.handle_key(Key::Char(c), Mods::NONE);
                v.pump_headless();
            }
            v.handle_key(Key::Enter, Mods::NONE);
        }),
        ("명령 줄 killw", |v| {
            assert!(v.run_command_line("killw"));
        }),
        ("bind F8 kill-tab", |v| {
            v.config.binds = base::Config::parse("bind -n F8 kill-tab").binds;
            v.handle_key(Key::Function(8), Mods::NONE);
        }),
    ];
    let local: Vec<ServerMessage> = vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [{"index": 0, "name": "하나", "active": true}, {"index": 1, "name": "둘"}]
        }))
        .unwrap(),
    ];
    for (name, road) in roads {
        for (board, messages, want) in [
            ("로컬", local.clone(), Command::AskClose(proto::command::CloseVerb::KillWindow)),
            ("원격", remote_tab_active(), Command::RemoteDetach { host: "box".into(), index: Some(2) }),
        ] {
            let (mut view, tx, sent) = harness();
            for msg in messages {
                tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
            }
            view.pump_headless();
            road(&mut view);
            view.pump_headless();
            assert_eq!(view.screens.confirm_title(), None, "{name}·{board}: 확인 판이 떴다");
            let kills: Vec<Command> = sent
                .lock()
                .unwrap()
                .iter()
                .filter_map(|o| match o {
                    Outgoing::Command(
                        c @ (Command::KillWindow | Command::AskClose(_) | Command::RemoteDetach { .. }),
                    ) => Some(c.clone()),
                    _ => None,
                })
                .collect();
            assert_eq!(kills, vec![want], "{name}·{board}: 나간 것이 정본과 다르다");
        }
    }
}

#[test]
fn a_typed_close_tab_sends_close_window_on_every_typed_road_local_and_remote() {
    // pytmux-722 — 정본 `_run_command` 의 `close-tab` 갈래는 클라가 묻지 않고 `close_window` 를 보낸다
    // (pytmux-1006 — `ask: true` 를 싣는다: 앱이 돌면 서버가 묻는다).
    // 원격 탭이어도 `remote_detach` 로 갈음하지 않는다(그건 원격 앱을 남긴다) — 거부는 서버 몫이다.
    type Road = fn(&mut SessionView);
    let roads: [(&str, Road); 3] = [
        ("팔레트 close-tab", |v| {
            v.handle_key(Key::Escape, Mods::NONE);
            v.pump_headless();
            v.handle_key(Key::Char(':'), Mods::NONE);
            v.pump_headless();
            for c in "close-tab".chars() {
                v.handle_key(Key::Char(c), Mods::NONE);
                v.pump_headless();
            }
            v.handle_key(Key::Enter, Mods::NONE);
        }),
        ("명령 줄 close-tab", |v| {
            assert!(v.run_command_line("close-tab"));
        }),
        ("bind F8 close-tab", |v| {
            v.config.binds = base::Config::parse("bind -n F8 close-tab").binds;
            v.handle_key(Key::Function(8), Mods::NONE);
        }),
    ];
    let local: Vec<ServerMessage> = vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [{"index": 0, "name": "하나", "active": true}, {"index": 1, "name": "둘"}]
        }))
        .unwrap(),
    ];
    for (name, road) in roads {
        for (board, messages) in [("로컬", local.clone()), ("원격", remote_tab_active())] {
            let (mut view, tx, sent) = harness();
            for msg in messages {
                tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
            }
            view.pump_headless();
            road(&mut view);
            view.pump_headless();
            assert_eq!(view.screens.confirm_title(), None, "{name}·{board}: 확인 판이 떴다");
            let closes: Vec<Command> = sent
                .lock()
                .unwrap()
                .iter()
                .filter_map(|o| match o {
                    Outgoing::Command(
                        c @ (Command::CloseWindow
                        | Command::KillWindow
                        | Command::AskClose(_)
                        | Command::RemoteDetach { .. }),
                    ) => Some(c.clone()),
                    _ => None,
                })
                .collect();
            assert_eq!(
                closes,
                vec![Command::AskClose(proto::command::CloseVerb::CloseWindow)],
                "{name}·{board}: 나간 것이 정본과 다르다"
            );
        }
    }
}
#[test]
fn the_confirm_board_stands_exactly_where_the_core_gate_says() {
    // pytmux-624 — 키·클릭 입구의 확인 판은 `base::cmdline::confirm_gate` 한 표다(적합성 자가 그 표로
    // 정본과 견준다). 뷰의 `apply_action` 이 그 표대로 구는지 액션 전수로 잰다.
    for action in base::keymap::all_actions() {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.apply_action_for_test(action);
        let confirmed = view.screens.top() == Some(Screen::Confirm);
        assert_eq!(confirmed, base::cmdline::confirm_gate(action), "{action:?}: 확인 판이 표와 다르다");
        if confirmed {
            view.pump_headless();
            assert!(
                !sent.lock().unwrap().iter().any(|o| matches!(
                    o,
                    Outgoing::Command(Command::KillWindow | Command::KillPane | Command::KillServer)
                )),
                "{action:?}: 확인 전에 나갔다"
            );
        }
    }
}

#[test]
fn cold_restart_confirmation_saves_placement_before_starting_helper_without_quitting() {
    let (mut view, _tx, _sent) = harness();
    view.apply_action_for_test(Action::RestartCold);
    assert_eq!(view.screens.top(), Some(Screen::Confirm));

    let mut called = false;
    let saved = std::cell::Cell::new(false);
    view.do_restart_cold(|| saved.set(true), |endpoint, token| {
        assert!(saved.get());
        assert_eq!(endpoint, "/tmp/test.sock");
        assert_eq!(token, "test-token");
        called = true;
        Ok(())
    });

    assert!(called);
    assert!(view.restart_cold_target.is_none());
    assert!(!view.quit_requested());
}

#[test]
fn closing_a_local_tab_next_to_remote_ones_still_kills_the_window() {
    // 대조군: 활성이 **로컬** 탭이면 정본은 네 갈래(여기선 마지막 로컬 + 원격 열림)로
    // 가고 `kill_window` 를 보낸다 — 원격 갈래가 로컬 탭까지 삼키면 안 된다.
    let (mut view, tx, sent) = harness();
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [
            {"index": 0, "name": "로컬", "active": true},
            {"index": 1, "name": "⇄box:하나", "remote": true},
        ]
    }))
    .unwrap();
    for msg in [layout_one_pane(), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::KillTab);
    view.pump_headless();
    assert_eq!(view.screens.confirm_title(), Some("pytmux 종료"));
    view.handle_key(Key::Char('y'), Mods::NONE);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(out.iter().any(|o| matches!(o, Outgoing::Command(Command::KillWindow))), "{out:?}");
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Command(Command::RemoteDetach { .. }))),
        "{out:?}"
    );
}

#[test]
fn pinning_a_remote_tab_carries_that_tabs_merged_index() {
    // ★ **제보의 자리다**(§10-21ⓒ3 · 사용자 답 2026-08-03: "원격 탭이 핀이 안 됨").
    //
    // 서버는 자리를 안 실으면 `sess.active_index` 로 접는데 그것은 **로컬 탭**의 자리다.
    // 원격(병합) 탭이 활성이면 그 값은 보고 있는 탭이 아니라서 토글이 엉뚱한 로컬 탭에
    // 걸린다 — 화면에서는 "원격 탭만 핀이 안 된다"로 보인다. 정본은 그래서 활성 탭의
    // **병합 index** 를 명시해 보낸다(`clientcmd.py` 의 주석이 그 함정을 적어 뒀다).
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [
            {"index": 0, "name": "로컬"},
            {"index": 1, "name": "⇄box:원격", "remote": true, "active": true},
        ]
    }))
    .unwrap();
    let out = sent_after(
        vec![layout_one_pane(), status],
        &[(Key::Escape, Mods::NONE), (Key::Char('P'), Mods::NONE)],
    );
    let idx = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::TogglePin { index }) => Some(*index),
        _ => None,
    });
    assert_eq!(
        idx,
        Some(Some(1)),
        "원격 탭이 활성인데 그 자리를 안 실었다 — 서버가 로컬 탭을 고정한다: {out:?}"
    );
}


// ── 영어 화면에 한국어가 안 남는가(§10-21ⓖ2) ────────────────────────────────
//
// 제보: *"영어를 골랐는데 화면에 한국어가 섞인다"*(확인 판의 버튼 `취소` · 안내줄).
// 원인은 번역 누락이었고, 핸드오프의 판정은 **게이트가 없다**였다 — 로케일 래칫은
// "소켓을 건너는 한국어"를 세지 **우리가 그리는 글**을 안 센다.
//
// 여기서는 **그려진 프레임**을 잰다. 어떤 경로로 그 글이 왔든(정적 표·`t()`·서버가 준
// 글) 화면에 한글이 남으면 잡힌다 — 사용자가 보는 것과 같은 자리에서 재는 것이 요점이다.

fn hangul(text: &str) -> bool {
    text.chars().any(|c| ('\u{ac00}'..='\u{d7a3}').contains(&c))
}

/// 탭 이름이 **ASCII** 인 상태 — 사용자 자료(탭 이름·패널 글)는 번역 대상이 아니라서
/// 표본에 한글을 두면 이 오라클이 자기 자료에 걸린다.
fn ascii_tabs() -> Vec<ServerMessage> {
    vec![
        layout_one_pane(),
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "one", "active": true},
            {"index": 1, "name": "two"},
        ]}))
        .unwrap(),
    ]
}

/// 그 화면을 **영어로** 열어 그려진 조각 중 한글이 든 것을 돌려준다.
fn english_hangul(keys: &[(Key, Mods)]) -> Vec<String> {
    base::i18n::with_locale("en", || {
        painted_after(ascii_tabs(), keys)
            .into_iter()
            .filter(|t| hangul(t))
            .collect()
    })
}

fn typed(text: &str) -> Vec<(Key, Mods)> {
    text.chars().map(|c| (Key::Char(c), Mods::NONE)).collect()
}

#[test]
fn the_english_locale_actually_switches_something() {
    // ★ 공허 방지 — 로케일이 안 바뀌면 아래가 전부 "한글투성이"로 붉거나(그건 낫다)
    //   반대로 표본이 비어 조용히 통과할 수 있다. 먼저 스위치가 도는지 본다.
    let ko = base::i18n::with_locale("ko", || base::Action::Quit.label().to_owned());
    let en = base::i18n::with_locale("en", || base::Action::Quit.label().to_owned());
    assert!(hangul(&ko), "ko 라벨이 한국어가 아니다: {ko}");
    assert!(!hangul(&en), "en 으로 안 바뀌었다: {en}");
}

#[test]
fn no_korean_survives_on_the_confirm_screen() {
    // ★ **제보의 그 화면**이다(`Kill tab` 판). 되돌릴 수 없는 것 앞의 화면이라
    //   어느 쪽이 "아니오"인지 못 읽으면 그 화면의 취지가 무너진다.
    let left = english_hangul(&[(Key::Char('b'), Mods::CTRL), (Key::Char('&'), Mods::NONE)]);
    assert!(left.is_empty(), "확인 판에 한국어가 남았다: {left:?}");
}

#[test]
fn no_korean_survives_on_the_common_screens() {
    let screens: &[(&str, Vec<(Key, Mods)>)] = &[
        ("키 도움말", vec![(Key::Escape, Mods::NONE), (Key::Char('?'), Mods::NONE)]),
        ("탭 스위처", vec![(Key::Escape, Mods::NONE), (Key::Tab, Mods::NONE)]),
        ("트리", vec![(Key::Char('b'), Mods::CTRL), (Key::Char('w'), Mods::NONE)]),
        ("메뉴", vec![(Key::Char('b'), Mods::CTRL), (Key::Enter, Mods::NONE)]),
        ("팔레트", vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)]),
        ("설정", {
            let mut k = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
            k.extend(typed("settings"));
            k.push((Key::Enter, Mods::NONE));
            k
        }),
        ("알림 이력", {
            let mut k = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
            k.extend(typed("notice-history"));
            k.push((Key::Enter, Mods::NONE));
            k
        }),
        ("버퍼", {
            let mut k = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
            k.extend(typed("choose-buffer"));
            k.push((Key::Enter, Mods::NONE));
            k
        }),
        ("키 바인딩 목록", {
            let mut k = vec![(Key::Escape, Mods::NONE), (Key::Char(':'), Mods::NONE)];
            k.extend(typed("list-keys"));
            k.push((Key::Enter, Mods::NONE));
            k
        }),
    ];
    let mut bad = Vec::new();
    for (name, keys) in screens {
        let left = english_hangul(keys);
        if !left.is_empty() {
            bad.push(format!("{name}: {left:?}"));
        }
    }
    assert!(
        bad.is_empty(),
        "영어 로케일인데 한국어가 남은 화면:\n  {}\n\
         카탈로그(`base/src/i18n/en_*.rs`)에 그 원문의 영어 짝을 더할 것.",
        bad.join("\n  ")
    );
}

// ── 조합 중인 글자(preedit) · §10-21ⓞ2 ⑵ ─────────────────────────────────────
//
// 확정만 받으면 사람이 `ㅎ`→`하`→`한` 을 만드는 동안 **화면이 비어 있다**. 상류는 그
// 상태를 이미 주고 있었고(winit `Ime::Preedit` → `SetMarkedText`) 받는 자리가 없었다.
// 라이브로도 확인했지만 조합은 1초 안에 확정돼 캡처 타이밍에 걸리므로, 판정은 여기서 한다.

/// 조합 중인 글자를 얹은 캔버스. 그림이 아니라 **칸의 내용**을 본다.
///
/// ⚠ `overlay_preedit` 를 직접 부르지 않는다 — **`render` 가 쓰는 길과 같은 길**로 얻어야
/// "얹는 호출을 지웠다"가 여기서 죽는다(그 뮤테이션이 종전엔 전부 초록이었다).
fn canvas_with_preedit(preedit: &str, cursor: (u16, u16)) -> proto::canvas::Canvas {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(cursor.0, cursor.1)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_preedit(preedit);
    view.composite_for_paint().expect("합성이 없다")
}

#[test]
fn the_composing_text_is_drawn_at_the_cursor() {
    let canvas = canvas_with_preedit("한", (3, 2));
    let cell = canvas.cell(3, 2).expect("칸이 없다");
    assert_eq!(cell.ch, '한', "조합 중인 글자가 커서 자리에 없다 — 사람은 자기가 무엇을 치는지 못 본다");
    // ⚠ 표시는 **이 클라가 실제로 그리는 것**이라야 한다. 밑줄이 자연스러운 선택이지만
    //    `colors()` 는 fg·bg·reverse 만 본다 — 밑줄만 세우면 조합 글자가 확정 글자와
    //    똑같이 보이고, 오라클은 초록인데 화면은 아무 말도 안 하는 상태가 된다.
    assert!(cell.style.reverse, "그려지는 표시가 없으면 확정된 글자와 구분되지 않는다");
    // 넓은 글자의 뒤 칸은 연속 셀이라야 한다(pytmux-17 과 같은 규칙 — 안 그러면 런이 끊긴다).
    assert!(canvas.cell(4, 2).is_some_and(|c| c.continuation), "뒤 칸을 안 잡았다");
}

#[test]
fn clearing_the_composition_removes_it_from_the_screen() {
    // 확정·취소되면 상류가 빈 문자열로 부른다. 안 지우면 **조합 잔상**이 화면에 남는다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_with_cursor(3, 2)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.handle_preedit("한"), "첫 조합이 상태를 안 세웠다");
    assert!(view.handle_preedit(""), "지우기가 상태를 안 바꿨다");
    let canvas = view.composite_for_paint().unwrap();
    assert_ne!(canvas.cell(3, 2).map(|c| c.ch), Some('한'), "조합 잔상이 남았다");
}

#[test]
fn the_composing_text_never_reaches_the_pane() {
    // ⛔ 이것이 이 기능의 안전 조건이다. 조합 중 문자열을 흘리면 셸이 **자모를** 받아
    //    `치명ㄷ` 부류가 된다(`ime.rs` 머리말의 사고). 그릴 뿐 보내지 않는다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    for step in ["ㅎ", "하", "한"] {
        view.handle_preedit(step);
        view.pump_headless();
    }
    assert!(sent.lock().unwrap().is_empty(), "조합 중인 글자가 서버로 샜다: {:?}", sent.lock().unwrap());
}

#[test]
fn the_same_composition_twice_does_not_redraw() {
    // 조합은 자판마다 **같은 문자열**로 여러 번 온다(실측: 한 음절에 3회). 매번 다시
    // 그리면 프레임이 헛돈다.
    let (mut view, _tx, _sent) = harness();
    assert!(view.handle_preedit("한"));
    assert!(!view.handle_preedit("한"), "같은 조합인데 다시 그린다고 했다");
}

#[test]
fn the_composition_is_clipped_at_the_panes_right_edge() {
    // 좌우 분할에서 넘겨 쓰면 **옆 패널을 침범한다**. 경계는 화면 폭이 아니라 그 패널의 것이다.
    let (mut view, tx, _sent) = harness();
    let split = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 4, "title": "sh", "active": true},
                  {"id": 2, "x": 10, "y": 0, "w": 70, "h": 4, "title": "sh2"}]
    })).unwrap();
    for msg in [split, screen_with_cursor(8, 0)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_preedit("한글");
    let canvas = view.composite_for_paint().unwrap();
    assert_eq!(canvas.cell(8, 0).map(|c| c.ch), Some('한'), "첫 글자는 들어가야 한다");
    assert_ne!(canvas.cell(10, 0).map(|c| c.ch), Some('글'), "패널 경계를 넘어 그렸다");
}

// ── 상태줄 표식을 누르면 그 판이 열린다 · pytmux-20 ──────────────────────────
//
// 종전에는 이 칩들이 **그리기만** 했다(누르는 자리는 Tier C 화면이 와야 생긴다고 적혀
// 있었다). 한도 판이 그 화면을 내면서 조건이 섰다. ⚠ 우리는 **무엇이 열리는지 모른다** —
// 표식이 실어 온 이름을 그대로 되돌려 보낸다. 그 무지가 이 설계의 요점이다.

/// 상태줄 표식 둘을 실은 status — 하나는 누를 수 있고(`do`) 하나는 아니다.
fn status_with_plugin_badges() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "plugin_badges": [
            {"name": "claude-code", "kind": "warn", "text": "⚠ 1:23", "theme": {"b": "error"}},
            {"name": "claude-code", "kind": "pending", "text": "판",
             "theme": {"b": "secondary"}, "do": "claude-detail"}
        ]
    }))
    .unwrap()
}

#[test]
fn clicking_a_plugin_badge_asks_the_server_for_the_screen_it_named() {
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), status_with_plugin_badges()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert_eq!(view.state.plugin_badges().len(), 2, "표식이 안 들어왔다(전제 실패)");
    view.chrome_click(base::chrome::ClickTarget::ServerMark(1));
    view.pump_headless();
    let asked: Vec<String> = sent
        .lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::PluginOpen { name, .. }) => Some(name.clone()),
            _ => None,
        })
        .collect();
    assert_eq!(asked, vec!["claude-detail".to_owned()], "표식이 실어 온 이름으로 안 물었다");
}

/// pytmux-884(시나리오 §13 Q2): 서버는 사용량 표식에 `do: "claude-usage"` 를 싣는다 — 우리 `:` 줄이
/// 아는 이름이라 `chrome_click` 이 서버에 묻지 않고 `FeatureDo refresh_usage`(OAuth 사용량 API 를
/// 지금 다시 부른다)로 돈다. 화면은 안 연다 — 종전 목적지(토큰 팝업)는 은퇴했다.
#[test]
fn clicking_the_usage_badge_refreshes_usage_instead_of_opening_a_screen() {
    let (mut view, tx, sent) = harness();
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "plugin_badges": [
            {"name": "claude-code", "kind": "model", "text": "opus-5", "theme": {"b": "secondary"}},
            {"name": "claude-code", "kind": "usage", "text": "12%/5h 사용",
             "theme": {"b": "secondary"}, "do": "claude-usage", "nav": true}
        ]
    }))
    .unwrap();
    for msg in [layout_one_pane(), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    // 모델 칩은 `do` 가 없다 — 눌러도 아무것도 안 나간다(열던 고르개를 걷었다 · §13 Q3).
    view.chrome_click(base::chrome::ClickTarget::ServerMark(0));
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty(), "모델 칩을 누르니 무언가 나갔다");
    view.chrome_click(base::chrome::ClickTarget::ServerMark(1));
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    assert!(
        frames.iter().any(|f| f["action"] == "refresh_usage"),
        "사용량 칩이 사용량을 다시 안 불렀다: {frames:?}"
    );
    assert!(
        !frames.iter().any(|f| f["action"] == "plugin_open"),
        "사용량 칩이 화면을 열려 했다: {frames:?}"
    );
}

#[test]
fn a_badge_without_a_screen_is_not_a_button() {
    // ⚠ `do` 가 없는 표식(경고 등)을 눌러도 아무 일이 없어야 한다 — 눌리는
    //   것처럼 보이고 아무 일도 안 나는 칸을 안 만드는 것이 이 규약의 절반이다.
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), status_with_plugin_badges()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::ServerMark(0));
    view.pump_headless();
    assert!(
        !sent
            .lock()
            .unwrap()
            .iter()
            .any(|o| matches!(o, Outgoing::Command(Command::PluginOpen { .. }))),
        "화면이 없는 표식을 눌렀는데 서버에 물었다"
    );
}

#[test]
fn a_stale_badge_index_does_nothing_instead_of_opening_the_wrong_thing() {
    // 프레임 사이에 목록이 바뀌면 낡은 자리를 누를 수 있다. 그때 **짐작하지 않는다** —
    // 엉뚱한 판이 열리는 것은 아무 일도 안 일어나는 것보다 나쁘다.
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), status_with_plugin_badges()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.chrome_click(base::chrome::ClickTarget::ServerMark(99));
    view.pump_headless();
    assert!(
        !sent
            .lock()
            .unwrap()
            .iter()
            .any(|o| matches!(o, Outgoing::Command(Command::PluginOpen { .. }))),
        "없는 자리를 눌렀는데 무언가를 열었다"
    );
}

#[test]
fn a_badge_naming_a_client_command_runs_it_here_without_asking_the_server() {
    // ★ pytmux-589 — 표식의 `do` 가 **이 클라의 명령**이면 `:` 줄과 같은 해석기로 여기서
    //   돈다(서버에 화면을 묻지 않는다). 그 길을 처음 낸 REC 배지(`do: "status"`)는
    //   pytmux-930 에서 은퇴했지만 길은 남는다 — 여기서는 경고 갈래에 그 이름을 실어 잰다.
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "plugin_badges": [
            {"name": "claude-code", "kind": "warn", "text": "⚠",
             "theme": {"b": "error"}, "do": "status"}
        ]
    }))
    .unwrap();
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    assert_eq!(view.state.plugin_badges().len(), 1, "표식이 안 들어왔다(전제 실패)");
    assert!(view.chrome_click(base::chrome::ClickTarget::ServerMark(0)), "표식을 눌렀는데 아무 일도 없다");
    view.pump_headless();
    assert_eq!(view.screens.top(), Some(Screen::InfoTabs), "정보 판이 안 열렸다");
    assert!(
        !sent
            .lock()
            .unwrap()
            .iter()
            .any(|o| matches!(o, Outgoing::Command(Command::PluginOpen { .. }))),
        "클라 판인데 서버에 화면을 물었다"
    );
}

#[test]
fn an_old_servers_rec_badge_is_neither_drawn_nor_clickable() {
    // pytmux-930 — 출력 캡처(REC)는 은퇴했다. 옛 서버가 실제로 내던 모양 그대로(`rec.plugin_badges`
    // + 레지스트리 `name` + `capture*` 칸)를 실어 보내도 칩이 안 서고, 누를 자리도 정보 판 탭도 없다.
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "capture": true, "capture_path": "/tmp/rec/pane-1.log", "capture_size": 2048,
        "plugin_badges": [
            {"name": "rec", "kind": "rec", "text": " REC ",
             "style": {"bo": 1, "f": "white"}, "theme": {"b": "error"}, "do": "status", "nav": true}
        ]
    }))
    .unwrap();
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    assert!(view.state.plugin_badges().is_empty(), "옛 서버의 REC 배지를 받았다");
    assert!(
        !view.chrome_click(base::chrome::ClickTarget::ServerMark(0)),
        "없어야 할 REC 자리가 눌렸다"
    );
    assert!(
        !view.nav_badges().iter().any(|b| matches!(b, base::Badge::ServerMark(_))),
        "esc 하단 동선에 REC 정거장이 남았다: {:?}",
        view.nav_badges()
    );
    let tabs = proto::info::tabs(&view.state, "", 0.0);
    assert!(tabs.iter().all(|(t, _)| !t.contains("REC")), "정보 판에 REC 탭이 섰다");
    view.pump_headless();
    assert!(sent.lock().unwrap().iter().all(|o| !matches!(o, Outgoing::Command(Command::PluginOpen { .. }))));
}

#[test]
fn the_limit_bars_are_pinned_to_the_cell_grid_too() {
    // 한도 막대(`█▏▎…░`)도 글자 그림이다 — 밀리면 **값을 잘못 읽게 만든다**(pytmux-9 ⑵
    // 와 같은 규칙이 이 판에도 걸려야 한다).
    let segs = SessionView::grid_segments("Session 5h ███░░  42%");
    let boxed: Vec<&str> = segs
        .iter()
        .filter(|(p, _)| p.chars().any(|c| !c.is_ascii()))
        .map(|(p, _)| p.as_str())
        .collect();
    assert_eq!(boxed, vec!["█", "█", "█", "░", "░"], "막대 칸을 못 골랐다: {segs:?}");
}

// ── 팔레트 입력줄이 인자를 먹는다 · pytmux-7 ─────────────────────────────────
//
// 제보: *"명령 인자는 정본 TUI 처럼 그 줄에서 이어 친다 — 별도 입력 팝업을 띄우지 않는다."*
// 실패가 조용한 자리 둘: ⑴ 인자를 쳤는데 필터가 통째로 걸려 목록이 비면 아무것도 못 고른다
// ⑵ 이어 쳤는데도 판이 뜨면 사용자는 자기가 친 인자를 **다시 친다**.

/// 팔레트를 열고 `line` 을 친 뒤 `Enter` 까지 — 키 경로 그대로.
fn palette_typed(view: &mut SessionView, line: &str) {
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Char(':'), Mods::NONE);
    for c in line.chars() {
        view.handle_key(Key::Char(c), Mods::NONE);
    }
    view.pump_headless();
}

#[test]
fn palette_tab_completes_the_highlighted_close_command() {
    for (moves, expected) in [
        (&[][..], "close-tab"),
        (&[Key::Down][..], "close-clock"),
        (&[Key::Down, Key::BackTab][..], "close-tab"),
    ] {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        palette_typed(&mut view, "clos");
        for &key in moves {
            assert!(view.handle_key(key, Mods::NONE));
        }
        let outgoing_before = sent.lock().unwrap().len();
        let hits = view.palette_hits(view.screens.palette_cat(), "clos");
        let picked = hits[view.screens.selected()];
        assert_eq!(picked.name(view.screens.surface()), expected);
        for _ in 0..2 {
            assert!(view.handle_key(Key::Tab, Mods::NONE));
            assert_eq!(view.screens.typed(), format!("{expected} "));
            assert_eq!(view.screens.top(), Some(Screen::Commands));
            let hits = view.palette_hits(view.screens.palette_cat(), view.screens.typed_filter());
            assert_eq!(hits[view.screens.selected()], picked);
        }
        view.pump_headless();
        assert_eq!(sent.lock().unwrap().len(), outgoing_before);
    }
}

#[test]
fn palette_tab_completes_a_rendered_server_command_in_its_category() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(status_with_plugin_surface()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "mdi");
    let category = "설정/기타";
    let cat = view.screens.surface().palette_cats().iter().position(|&cat| cat == category).unwrap();
    for _ in 0..=cat {
        view.handle_key(Key::Right, Mods::NONE);
    }
    assert_eq!(view.screens.palette_cat(), Some(category));
    assert!(panel_text(&view, Screen::Commands).contains("mdir"));
    let hits = view.palette_hits(Some(category), "mdi");
    let highlighted = hits[view.screens.selected()];
    assert!(matches!(highlighted, PaletteHit::Feature(_)));
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "mdir ");
    assert_eq!(view.screens.palette_cat(), Some(category));
    assert!(panel_text(&view, Screen::Commands).contains("> mdir _"));
    let hits = view.palette_hits(Some(category), "mdir");
    assert_eq!(hits[view.screens.selected()], highlighted);
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(sent.lock().unwrap().iter().any(|o| {
        matches!(o, Outgoing::Command(Command::PluginCmd { name, args }) if name == "mdir" && args.is_empty())
    }));
}

#[test]
fn palette_tab_leaves_an_empty_result_alone() {
    let (mut view, _tx, _sent) = harness();
    palette_typed(&mut view, "qxzqxz-no-such-command");
    assert!(view.palette_hits(view.screens.palette_cat(), view.screens.typed_filter()).is_empty());
    let before = (view.screens.typed().to_owned(), view.screens.selected(), view.screens.palette_tab());
    assert!(view.handle_key(Key::Tab, Mods::NONE));
    assert_eq!(view.screens.top(), Some(Screen::Commands));
    assert_eq!((view.screens.typed().to_owned(), view.screens.selected(), view.screens.palette_tab()), before);
}

#[test]
fn palette_tab_preserves_the_displayed_option_suffix() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "split-w");
    let hits = view.palette_hits(view.screens.palette_cat(), view.screens.typed_filter());
    let row = hits.iter().position(|hit| hit.name(view.screens.surface()) == "split-window -v").unwrap();
    for _ in 0..row {
        view.handle_key(Key::Down, Mods::NONE);
    }
    assert_eq!(view.screens.selected(), row);
    assert!(panel_text(&view, Screen::Commands).contains("-v"));
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "split-window -v ");
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed_filter(), "split-window -v");
    assert_eq!(view.screens.typed_arg(), "");
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(sent.lock().unwrap().iter().any(|o| {
        matches!(o, Outgoing::Command(Command::Split { horizontal: false, .. }))
    }));
}

#[test]
fn typing_an_argument_does_not_narrow_the_list_away() {
    // ★ 인자까지 걸러 버리면 `remote-attach box1` 을 치는 순간 목록이 **빈다**.
    //   자르는 자리는 core 한 벌(`split_first_space`)이고, 목록은 이름 쪽만 본다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "remote-attach box1");
    assert_eq!(view.screens.typed_filter(), "remote-attach");
    assert_eq!(view.screens.typed_arg(), "box1");
    let hits = view.palette_hits(view.screens.palette_cat(), view.screens.typed_filter());
    assert!(!hits.is_empty(), "인자를 쳤더니 목록이 비었다 — 고를 것이 사라진다");
}

#[test]
fn an_inline_argument_runs_the_command_without_opening_a_prompt() {
    // ★ 이 오라클이 제보 그 자체다. 이어 쳤는데 판이 뜨면 사용자는 인자를 두 번 친다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "rename-tab 작업");
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert_eq!(view.screens.top(), None, "인자를 이어 쳤는데 판이 떴다");
    let renamed = sent.lock().unwrap().iter().any(|o| {
        matches!(o, Outgoing::Command(Command::RenameWindow { name, .. }) if name == "작업")
    });
    assert!(renamed, "친 인자가 서버로 안 갔다: {:?}", sent.lock().unwrap());
}

#[test]
fn picking_without_an_argument_still_opens_the_prompt() {
    // ⚠ 이어 치는 길은 **더하는 것**이지 다른 길을 없애는 것이 아니다 — 인자 이력이
    //   그 판에 붙어 있다(`arghist`). 없애면 지난 값을 꺼낼 자리가 사라진다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "rename-tab");
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert_eq!(
        view.screens.top(),
        Some(base::screens::Screen::Prompt),
        "인자 없이 골랐는데 물음 판이 안 떴다"
    );
}

#[test]
fn the_argument_hint_rides_the_panel_footer() {
    // ⑶ "입력을 방해하지 않는 선에서 도움말" — 판이 안 늘어나는 자리는 안내줄뿐이다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    palette_typed(&mut view, "rename-tab");
    let panel = view
        .render_screen_panel(base::screens::Screen::Commands)
        .debug_text_content()
        .expect("팔레트 판에 글자가 없다");
    assert!(
        panel.contains("이어서 치기"),
        "인자를 받는 명령을 골랐는데 안내가 없다:\n{panel}"
    );
}

// ── Status 판 · pytmux-9 ⑵ 정렬 ⑶ 진짜 탭 ────────────────────────────────────
//
// 두 제보의 뿌리가 하나다: 이 판은 **글자 그림**을 그대로 찍고 있었다. 그래프도 글자고
// (그래서 폴백 글꼴의 진폭에 밀린다) 탭도 글자였다(그래서 탭처럼 안 보인다).

#[test]
fn the_status_tabs_are_real_tabs_not_boxed_text() {
    // ★ 판정은 "탭줄이 **클릭되는 표적**을 갖는가"다. 글자에 배경만 씌운 종전 판은
    //   눌러도 아무 일이 없었다 — 알약처럼 보이게만 고치면 그건 또 다른 거짓말이다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.screens.open_info_tabs();
    let before = view.screens.info_tab();
    // 둘째 탭을 누른다(첫 탭이 이미 골라져 있으니 바뀌어야 보인다).
    view.screens.panel_click(base::PanelTarget::InfoTab(before + 1));
    assert_eq!(
        view.screens.info_tab(),
        before + 1,
        "Status 탭을 눌러도 안 바뀐다 — 탭처럼 보이기만 하는 것은 고친 것이 아니다"
    );
}

#[test]
fn switching_status_tabs_does_not_carry_the_old_cursor() {
    // 탭마다 줄 수가 다르다 — 커서 자리를 물려받으면 짧은 탭에서 **없는 줄**을 가리킨다.
    //
    // ⚠ 종전에는 이 판의 `↑↓` 가 글 굴리기라 `scroll` 을 쟀다. 이제는 **항목 커서**다
    //   (pytmux-373 ⑶ · 정본 `ListView` 와 같다) — 굴리기는 그 커서의 부수 효과이고,
    //   탭을 바꿀 때 되돌려야 하는 것도 그 커서다.
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_tall_pane()))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(base::Action::ShowInfoTabs);
    let opened = view.screens.info_row();
    for _ in 0..3 {
        view.handle_key(Key::Down, Mods::NONE);
    }
    assert_ne!(view.screens.info_row(), opened, "전제 실패 — 커서가 안 내려갔다");
    view.panel_click(base::PanelTarget::InfoTab(1));
    assert_eq!(view.screens.scroll(), 0, "다른 탭의 스크롤 자리를 물려받았다");
    assert_eq!(
        view.screens.info_row(),
        0,
        "다른 탭의 커서 자리를 물려받았다 — 그 탭에 동작 줄이 없으면 첫 줄이라야 한다"
    );
}

#[test]
fn the_status_lines_are_pinned_to_the_cell_grid() {
    // ★ pytmux-9 ⑵. RTT 그래프는 세로 막대(`▁▂▃…`)와 축(`┤┄─`)이 섞인 **글자 그림**
    //   이라, 줄을 통짜로 셰이퍼에 넘기면 폴백 글꼴의 진폭에 밀려 축과 어긋난다.
    //   `mono_row` 가 비 ASCII 조각마다 칸을 못박는지를 **조각 나누기**로 잰다
    //   (그림은 못 보지만, 못박을 대상을 고르는 판정은 잴 수 있다).
    let segs = SessionView::grid_segments("  12 ┤▁▂█ ");
    // ASCII 는 한 덩이로 이어지고, 비 ASCII 는 **낱개**로 갈려 각자 칸을 받는다.
    let boxed: Vec<&str> = segs
        .iter()
        .filter(|(p, _)| p.chars().any(|c| !c.is_ascii()))
        .map(|(p, _)| p.as_str())
        .collect();
    assert_eq!(boxed, vec!["┤", "▁", "▂", "█"], "못박을 조각을 못 골랐다: {segs:?}");
}

// ── Status 판의 «정돈» · pytmux-373 ⑵⑶⑷ ──────────────────────────────────────
//
// 제보의 표가 다섯 줄로 갈랐다: 닫기 없음 · 동작 막대 없음 · `[c]`/`[o]` 가 고를 수 없음 ·
// 꼬리줄이 `↑↓ 스크롤` 이라고 말함 · 아래가 통째로 빔. 아래는 그 다섯을 각각 잰다.

/// **옛** 서버가 REC 를 돌리며 싣던 status(`capture*` 칸). pytmux-930 에서 REC 가 은퇴해 이
/// 칸은 무시된다 — 판이 그것 때문에 탭·동작 줄을 세우지 않는지를 함께 잰다.
fn rec_running() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [],
        "capture": true, "capture_path": "/tmp/rec/pane1.log", "capture_size": 2048
    }))
    .unwrap()
}

/// Status 판을 첫 탭으로 펴 놓은 뷰와, 그 뷰가 **서버로 보낸 것**.
fn view_with_status_panel() -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    for msg in [layout_tall_pane(), rec_running()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::ShowInfoTabs);
    view.pump_headless();
    (view, sent)
}

/// Status 판이 담은 글을 **줄 단위**로. 자리를 재려면 줄이 필요하다(어느 줄에 있나).
fn status_panel_lines(view: &SessionView) -> Vec<String> {
    view.render_screen_panel(base::screens::Screen::InfoTabs)
        .debug_text_content()
        .expect("Status 판에 글자가 없다")
        .lines()
        .map(str::to_owned)
        .collect()
}

#[test]
fn the_status_panel_has_a_close_button_and_a_close_bar() {
    // ⑷ 오른쪽 위 `[x]` 와 ⑵ 바닥 「닫기」 막대 — 정본 `#itclose`·`#itclosebtn`.
    //    둘 다 **없었다**: 마우스로 닫는 길이 하나도 없었고, 아래는 통째로 비어 있었다.
    //
    // ☠ **판 전체에서 글자를 찾으면 안 된다** — 꼬리줄이 이미
    //    `(←→ 탭·닫기[x] · …)` 라 `"[x]"` 도 `"닫기"` 도 **거기서** 걸린다. 실제로
    //    처음에 그렇게 적었더니 `[x]` 를 통째로 지운 변이가 초록으로 통과했다.
    //    그래서 재는 것은 **자리**다: `[x]` 는 탭줄 오른쪽 끝, 「닫기」는 제 줄 하나.
    let (view, _sent) = view_with_status_panel();
    let lines = status_panel_lines(&view);
    let tabs = proto::info::tabs(&view.state, view.link.socket(), 0.0);
    let tabbar = lines
        .iter()
        .find(|l| tabs.iter().all(|(title, _)| l.contains(title)))
        .unwrap_or_else(|| panic!("탭줄을 못 찾았다:\n{}", lines.join("\n")));
    assert!(
        tabbar.contains("[x]"),
        "오른쪽 위 닫기가 탭줄에 없다: {tabbar:?}"
    );
    assert!(
        tabbar.trim_end().ends_with("[x]"),
        "닫기가 오른쪽 **끝**이 아니다(정본 `#itgap` 이 미는 자리다): {tabbar:?}"
    );
    let close_bar = lines.iter().position(|l| l.trim() == "닫기");
    let bar = close_bar.unwrap_or_else(|| panic!("바닥 닫기 막대가 없다:\n{}", lines.join("\n")));
    // 막대는 **본문 아래**다(정본은 목록 다음 줄에 둔다) — 위로 올라가면 목록을 자른다.
    let last_line = tabs[view.screens.info_tab()].1.last().expect("본문이 없다").trim().to_owned();
    let last_body = lines
        .iter()
        .rposition(|l| l.trim() == "" || l.contains(&last_line))
        .expect("본문이 없다");
    assert!(bar > last_body, "닫기 막대가 본문 위에 있다: {bar} <= {last_body}");
}

#[test]
fn the_close_button_actually_closes_by_key_and_by_click() {
    // ⛔ 그려지기만 하고 안 눌리면 그것은 **또 다른 거짓말**이다(pytmux-9 ⑶ 이 같은
    //    자리에서 배운 것). 키 동선(`←` 로 `[x]` → `Enter`)과 클릭 둘 다 잰다.
    let (mut view, sent) = view_with_status_panel();
    view.handle_key(Key::Left, Mods::NONE);       // 첫 탭에서 왼쪽 = `[x]`
    assert!(view.screens.info_close_focused(), "←→ 로 `[x]` 에 못 간다");
    view.handle_key(Key::Enter, Mods::NONE);
    assert_eq!(view.screens.top(), None, "`[x]` 에서 Enter 를 눌렀는데 안 닫혔다");
    // 클릭도 **같은 표적**을 지난다(클릭에만 있는 지름길을 안 만든다).
    let (mut view, sent) = view_with_status_panel();
    view.panel_click(base::PanelTarget::InfoClose);
    assert_eq!(view.screens.top(), None, "닫기를 눌렀는데 안 닫혔다");
}

#[test]
fn an_old_servers_capture_fields_put_no_rec_rows_in_the_status_panel() {
    // pytmux-930 — 종전 REC 탭의 `[c]` 캡처 토글 · `[o]` 기록 폴더 열기는 은퇴했다. 옛 서버가
    // `capture*` 칸을 실어 보내도 판에 그 동작 줄이 안 서고, 그 핫키를 쳐도 서버에 아무것도 안 간다.
    let (mut view, sent) = view_with_status_panel();
    let panel = view
        .render_screen_panel(base::screens::Screen::InfoTabs)
        .debug_text_content()
        .expect("Status 판에 글자가 없다");
    for gone in ["[c]", "[o]", "REC", "캡처"] {
        assert!(!panel.contains(gone), "은퇴한 REC 의 {gone:?} 가 판에 남았다:\n{panel}");
    }
    assert_eq!(view.screens.info_row(), 0, "동작 줄이 없는데 커서가 첫 줄에서 시작하지 않는다");
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.handle_key(Key::Char('c'), Mods::NONE);
    view.handle_key(Key::Char('o'), Mods::NONE);
    view.pump_headless();
    let out: Vec<serde_json::Value> = sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    assert!(
        !out.iter().any(|f| f["action"] == "set_capture"),
        "은퇴한 캡처 토글이 나갔다: {out:?}"
    );
}

#[test]
fn picking_a_plain_line_closes_the_status_panel() {
    // 정본과 같은 손 — 동작이 아닌 줄에서 `Enter` 는 닫기다(`InfoScreen` 계열의 가벼운 닫힘).
    let (mut view, sent) = view_with_status_panel();
    view.handle_key(Key::Down, Mods::NONE);   // 내용 줄
    view.handle_key(Key::Enter, Mods::NONE);
    assert_eq!(view.screens.top(), None, "내용 줄에서 Enter 가 안 닫는다");
}

#[test]
fn the_hint_line_says_items_because_that_is_what_up_down_does_now() {
    // ⑵ 의 넷째 줄 — 꼬리줄이 `↑↓ 스크롤` 이라 적혀 있었고 그것이 **정본과 갈린 자리**였다.
    //    문구만 고치면 그건 또 다른 거짓말이라, 문구와 **동작을 같이** 잰다.
    let hint = base::screens::Screen::InfoTabs.hint();
    assert!(hint.contains("↑↓ 항목"), "꼬리줄이 아직 굴리기라고 말한다: {hint}");
    assert!(hint.contains("닫기[x]"), "꼬리줄이 `[x]` 동선을 안 말한다: {hint}");
    let (mut view, sent) = view_with_status_panel();
    let before = view.screens.info_row();
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.screens.info_row(), before + 1, "↑↓ 가 항목을 안 옮긴다");
    assert_eq!(view.screens.scroll(), 0, "굴리기가 커서와 따로 논다");
}

// ── Status 판의 **높이**는 탭을 바꿔도 안 변한다 · pytmux-373 ⑴ ───────────────
//
// ☠ **종전 오라클은 줄 수만 쟀다**(`panel_budget_for_test`·`pad_rows_count_for_test`).
//    이 결함은 **줄 수가 맞는데 픽셀이 안 맞는** 부류라 그 둘로는 전건 통과했다 — 루트
//    `CLAUDE.md` 의 *"값을 만드는 헬퍼만 테스트하면 그 값을 붙이는 호출을 지워도 통과한다"*
//    가 정확히 이 자리다. 그래서 여기서는 **판이 실제로 칠한 면**을 잰다.
//
// ⚠ 시험 폰트는 글자 폭이 0이라 가로는 못 잰다 — 세로는 살아 있다(§`painted_boxes` 머리말).
//    이 판이 재는 것도 세로 하나다.

/// 캔버스가 **판 예산을 뜻있게 만들 만큼** 큰 배치. `layout_one_pane`(4행)으로는
/// 예산이 최소값(5)까지 접혀 탭마다 그리는 줄 수가 똑같아지고, 그러면 아래 단언이
/// 아무것도 안 잰다.
fn layout_tall_pane() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 40, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 40, "title": "sh", "active": true}]
    }))
    .unwrap()
}

/// 정보 팝업을 `tab` 탭으로 펴 놓고 한 프레임 그려 **판 배경면의 높이**를 준다.
///
/// 판 배경은 `theme::ELEV` 한 색이고 그 색을 쓰는 자리는 판 하나뿐이다 — 그래서 색으로
/// 좁혀도 남의 면을 안 센다(다른 색이었다면 `fills_covering` 처럼 자리로 좁혀야 한다).
fn info_tabs_panel_height(tab: usize) -> f32 {
    painted_scene_setup(
        // 옛 서버의 `capture*` 칸까지 싣는다 — 종전에는 그것이 동작 줄이 있는 REC 탭을
        // 세웠다(pytmux-373 ⑶). REC 은퇴(pytmux-930) 뒤에는 그 칸이 판을 안 바꿔야 한다.
        vec![layout_tall_pane(), rec_running()],
        &[],
        move |view| {
            view.apply_action_for_test(base::Action::ShowInfoTabs);
            view.panel_click(base::PanelTarget::InfoTab(tab));
        },
        |scene| {
            let mut hits: Vec<f32> = scene
                .layers()
                .flat_map(|layer| layer.rects.iter())
                .filter_map(|r| match r.background {
                    warpui::elements::Fill::Solid(c) if c == theme::ELEV => {
                        Some(r.bounds.lower_left().y() - r.bounds.origin().y())
                    }
                    _ => None,
                })
                .collect();
            hits.sort_by(|a, b| a.partial_cmp(b).unwrap());
            // 없으면 **공허 통과**다 — 아무 면도 못 찾았는데 "높이가 같다"고 말하게 된다.
            hits.pop().expect("판 배경(ELEV)이 한 조각도 안 칠해졌다 — 오라클이 죽었다")
        },
    )
}

#[test]
fn the_status_panel_is_the_same_height_whatever_the_tab() {
    // 제보(pytmux-373 · 첨부 3장): 같은 창·같은 판인데 **탭마다 위·아래 모서리가 움직인다**.
    // 정본(`InfoTabsScreen`)은 짧은 탭을 빈 줄로 채워 한 픽셀도 안 움직인다.
    let mut state = proto::SessionState::new();
    state.apply(rec_running());
    let tabs = proto::info::tabs(&state, "/tmp/test.sock", 0.0);
    // 전제 둘 — 깨지면 아래 단언이 공허하다.
    assert!(tabs.len() >= 2, "탭이 하나뿐이면 잴 것이 없다");
    let counts: Vec<usize> = tabs.iter().map(|(_, lines)| lines.len()).collect();
    assert!(
        counts.iter().any(|n| *n != counts[0]),
        "탭마다 줄 수가 같다 — 이 오라클은 줄 수가 달라야 뜻이 있다: {counts:?}"
    );
    let heights: Vec<f32> = (0..tabs.len()).map(info_tabs_panel_height).collect();
    assert!(heights[0] > 0., "판 높이가 0이다 — 판이 안 떴다: {heights:?}");
    for (i, h) in heights.iter().enumerate() {
        assert!(
            (h - heights[0]).abs() < 0.5,
            "탭 {i}({}) 에서 판 높이가 {h} 다 — 첫 탭은 {}. 줄 수는 예산으로 같으니 \
             갈린 것은 **한 줄의 픽셀**이다(채움 줄만 판의 줄 상자를 쓰고 내용 줄은 안 썼다).\n\
             탭별 줄 수: {counts:?} · 탭별 높이: {heights:?}",
            tabs[i].0,
            heights[0]
        );
    }
}

// ── 입력기 배지는 **글자를 받는 곳**에 붙는다 · pytmux-14 ─────────────────────
//
// 캔버스 쪽 배지(활성 패널 커서 줄)는 서버 플러그인이 그린다. 판이 열리면 커서는 판 안
// 입력줄로 가고 캔버스 배지는 판 **뒤**에 깔린다 — 제보가 본 그림이 그것이다.
// 여기서는 그림 대신 **판이 담은 글자**를 묻는다(`debug_text_content` — `test-util`).

/// 한/영 배지의 **알약 바탕색** — 정본이 정한 의미 이름을 이 클라 표에서 푼 값이다.
fn ime_track(label: &str) -> ColorU {
    let name = if label == "한" { "success" } else { "primary" };
    match proto::session::theme::resolve(name) {
        proto::session::theme::Resolution::Color(c) => to_gui_color(&c),
        other => panic!("의미 색 이름을 못 풀었다: {other:?}"),
    }
}

/// 한 프레임을 그려 **배지 알약의 면**을 센다(pytmux-392).
///
/// # 왜 글자가 아니라 면인가
///
/// 이 배지는 이제 글자가 아니다 — `[한]`·`[EN]` 네 글자를 그리던 자리에 알약과 손잡이를
/// 그린다(사용자 요청 2026-08-24: *"텍스트로 표시하지 말고 그래픽 요소로"*). 그래서
/// 「배지가 있나」를 묻는 오라클도 글자에서 **면**으로 옮긴다 — 안 옮기면 그림이 멀쩡한데
/// 시험이 울고, 그 시험을 지우면 배선이 빠진 것을 아무도 안 잰다.
fn ime_pills(label: &'static str, setup: impl FnOnce(&mut SessionView) + 'static) -> usize {
    let track = ime_track(label);
    painted_scene_setup(
        vec![layout_one_pane()],
        &[],
        move |v| {
            v.report_ime(Some(label));
            setup(v);
        },
        move |scene| {
            scene
                .layers()
                .flat_map(|l| l.rects.iter())
                .filter(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == track))
                .count()
        },
    )
}

/// 배지 상태를 세운 뷰. `report_ime` 를 쓰는 이유는 그것이 OS 를 안 묻는 쪽이라서다
/// (`tick_ime` 은 창 밖 입력기에 물어 테스트가 값을 정할 수 없다).
fn view_with_ime(label: Option<&'static str>) -> SessionView {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.report_ime(label);
    view
}

#[test]
fn the_ime_badge_rides_the_palette_input_line() {
    // 판이 열려 있으면 배지 **알약**이 프레임에 있어야 한다(치는 자리 옆이다).
    //
    // ⚠ 종전에는 판이 담은 **글자**에서 `[한]` 을 찾았다. 배지가 그림이 된 뒤
    //   (pytmux-392) 그 오라클은 그림이 멀쩡해도 운다 — 재는 것을 면으로 옮긴다.
    let pills = ime_pills("한", |v| v.screens.open(base::screens::Screen::Commands));
    assert!(pills >= 1, "입력기 배지가 팔레트 판에 없다 — 사람은 지금 무엇이 찍힐지 모른 채 친다");
}

#[test]
fn the_ime_badge_rides_the_prompt_input_line() {
    // 제보의 그림(인자를 묻는 작은 판)이 이 판이다.
    let pills = ime_pills("EN", |v| v.screens.ask(base::Prompt::RenameTab, ""));
    assert!(pills >= 1, "입력기 배지가 물음 판에 없다");
}

#[test]
fn the_summary_panel_carries_every_block_not_just_the_tail() {
    // pytmux-653 — 정본 `summary_lines` 는 블록 **전부**를 싣는다(굴릴 수 있다). 종전 GUI 는 꼬리 다섯만.
    let blocks: Vec<serde_json::Value> = (0..7)
        .map(|i| serde_json::json!({"cmd": format!("SUMCMD{i}"), "state": "done", "exit": 0}))
        .collect();
    let paint = |downs: usize| {
        painted_after_setup(
            vec![
                layout_one_pane(),
                serde_json::from_value(serde_json::json!({"t": "blocks", "pane": 1, "blocks": blocks.clone()}))
                    .unwrap(),
            ],
            &[],
            move |v| {
                v.screens.open(base::screens::Screen::Summary);
                for _ in 0..downs {
                    v.handle_key(Key::Down, Mods::NONE);
                }
            },
        )
    };
    // 처음엔 **가장 오래된 것**부터(정본 차례) — 종전 꼬리 그림에는 SUMCMD0 이 없었다.
    let first = paint(0);
    assert!(first.iter().any(|t| t == "SUMCMD0"), "요약 판이 첫 블록부터 안 싣는다(꼬리만 그렸다): {first:?}");
    // 굴리면 마지막 블록까지 닿는다 — 판 높이보다 많은 블록도 빠지지 않는다.
    let last = paint(6);
    assert!(last.iter().any(|t| t == "SUMCMD6"), "굴려도 마지막 블록이 안 보인다: {last:?}");
}

#[test]
fn ime_commits_and_pastes_go_to_the_live_popup_like_keys_do() {
    // pytmux-640 — 팝업은 «항상 포커스»: 키뿐 아니라 IME 확정분·붙여넣기도 팝업 PTY 로 가야 한다.
    let layout = |popup: bool| -> ServerMessage {
        let mut v = serde_json::json!({
            "t": "layout", "cols": 80, "rows": 24, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "active": true}]
        });
        if popup {
            v["popup"] = serde_json::json!({"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                                             "cx": 11, "cy": 6, "cw": 38, "ch": 8});
        }
        serde_json::from_value(v).unwrap()
    };
    let frames = |popup: bool| {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout(popup)))).unwrap();
        view.pump_headless();
        view.handle_typed("한");
        view.paste_from_clipboard_as(clipboard("붙일 글", vec![]), PasteEntry::Terminal);
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        out.iter().map(|o| o.to_frame()).collect::<Vec<_>>()
    };
    let with = frames(true);
    let typed = with.iter().find(|f| f["t"] == "input").expect("IME 확정분이 안 나갔다");
    assert_eq!(typed["pane"], 99, "팝업이 떠 있는데 IME 확정분이 팝업으로 안 갔다: {with:?}");
    let paste = with.iter().find(|f| f["action"] == "paste").expect("붙여넣기가 안 나갔다");
    assert_eq!(paste["pane"], 99, "팝업이 떠 있는데 붙여넣기가 팝업으로 안 갔다: {with:?}");
    // 대조군 — 팝업이 없으면 종전 그대로 pane 없이(서버가 활성 패널에 쓴다).
    let without = frames(false);
    let paste = without.iter().find(|f| f["action"] == "paste").expect("붙여넣기가 안 나갔다");
    assert!(paste.get("pane").is_none(), "팝업이 없는데 pane 이 실렸다: {without:?}");
    let typed = without.iter().find(|f| f["t"] == "input").expect("IME 확정분이 안 나갔다");
    assert!(typed.get("pane").map_or(true, |p| p.is_null()), "팝업이 없는데 pane 이 실렸다: {typed}");
}

#[test]
fn the_ime_badge_follows_the_server_ime_show_switch() {
    // pytmux-646 — 정본 `client_input_badge` 는 `ime_show` 가 꺼지면 None. 키가 없는 status 는 직전 값을 지킨다.
    let status = |show: Option<bool>| -> ServerMessage {
        let mut v = serde_json::json!({"t": "status", "windows": [{"index": 0, "name": "a", "active": true}]});
        if let Some(show) = show {
            v["ime_show"] = serde_json::json!(show);
        }
        serde_json::from_value(v).unwrap()
    };
    let pills_after = |msgs: Vec<ServerMessage>| {
        ime_pills("한", move |v| {
            for m in msgs {
                v.state.apply(m);
            }
            v.screens.open(base::screens::Screen::Commands);
        })
    };
    assert!(pills_after(vec![status(Some(true))]) >= 1, "켜져 있는데 배지가 없다");
    assert_eq!(pills_after(vec![status(Some(false))]), 0, "끈 배지가 판 안에 그려졌다");
    assert_eq!(
        pills_after(vec![status(Some(false)), status(None)]),
        0,
        "키가 없는 status 가 끈 배지를 되살렸다(정본은 직전 값을 지킨다)"
    );
}

#[test]
fn in_the_composer_the_badge_rides_the_cursor_row_only() {
    // 작성창은 여러 줄이라 "입력줄"이 곧 **커서 줄**이다 — 캔버스 규칙과 같은 자리다.
    // 알약이 **딱 하나**여야 한다: 줄마다 붙으면 글을 읽을 수 없다.
    let pills = ime_pills("한", |v| v.screens.open_compose("첫줄
둘째줄"));
    assert_eq!(pills, 1, "배지가 커서 줄에만 있어야 한다");
}

#[test]
fn without_an_ime_state_no_badge_is_drawn() {
    // 비 Windows·질의 실패는 `None` 이다. 그때 빈 배지를 그리면 자리만 차지하고 아무
    // 말도 안 한다(정본도 안 올라오면 안 그린다).
    let track = ime_track("한");
    let fills = painted_scene_setup(
        vec![layout_one_pane()],
        &[],
        |v| {
            v.report_ime(None);
            v.screens.open(base::screens::Screen::Commands);
        },
        move |scene| {
            scene
                .layers()
                .flat_map(|l| l.rects.iter())
                .filter(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == track))
                .count()
        },
    );
    assert_eq!(fills, 0, "상태를 모르는데 배지를 그렸다");
}

#[test]
fn no_screen_shows_an_input_line_without_the_badge() {
    // ★ 전수 오라클. 위 셋은 자기 판만 본다 — **새 판**이 입력줄을 갖는 날 아무도 안
    //   운다. 그래서 화면 전부를 열어 보고 "입력줄이 있는데 배지가 없는" 판을 찾는다.
    //   입력줄의 표식은 `> …_` 다(세 판이 공유하는 그림 — 커서를 `_` 로 보인다).
    let mut naked: Vec<String> = Vec::new();
    for screen in base::screens::Screen::all().iter().copied() {
        let mut view = view_with_ime(Some("한"));
        // 판마다 그릴 재료가 다르다 — 없으면 그 판은 비어서 판정 대상이 안 된다.
        match screen {
            base::screens::Screen::Compose => view.screens.open_compose(""),
            base::screens::Screen::Prompt | base::screens::Screen::Confirm => {
                view.screens.ask(base::Prompt::RenameTab, "")
            }
            other => view.screens.open(other),
        }
        let Some(panel) = view.render_screen_panel(screen).debug_text_content() else {
            continue;
        };
        let has_input = panel.lines().any(|l| {
            let t = l.trim_end();
            t.starts_with('>') && t.ends_with('_')
        });
        if !has_input {
            continue;
        }
        // 배지는 이제 그림이라 판의 글자에서는 안 보인다 — 프레임의 면으로 잰다.
        let pills = ime_pills("한", move |v| match screen {
            base::screens::Screen::Compose => v.screens.open_compose(""),
            base::screens::Screen::Prompt | base::screens::Screen::Confirm => {
                v.screens.ask(base::Prompt::RenameTab, "")
            }
            other => v.screens.open(other),
        });
        if pills == 0 {
            naked.push(format!("{screen:?}"));
        }
    }
    assert!(
        naked.is_empty(),
        "글자를 받는 줄인데 입력기 배지가 없다 — `input_line` 을 거칠 것:
  {}",
        naked.join("
  ")
    );
}

// ── 배선 두 끝 — 창 없이 잴 수 없는 자리를 소스로 잰다 ────────────────────────
//
// 조합 그리기의 실패는 **전부 조용하다**: 상류 구독이 빠지면 아무것도 안 오고, 얹는
// 호출이 빠지면 캔버스가 서버 화면 그대로다. 둘 다 화면이 "평소처럼" 보인다.
// 앞끝(구독)은 엘리먼트 이벤트 디스패치가 레이아웃을 요구해 헤드리스로 못 세우므로
// 소스로 잰다 — `tests/test_harness_window_lookup.py` 와 같은 종류의 오라클이다.

/// 이 파일 자신. `render`/구독은 창 없이 못 부르니 **글로 읽어** 배선을 확인한다.
const SESSION_VIEW_SRC: &str = include_str!("session_view.rs");

#[test]
fn the_view_subscribes_to_upstream_composition_events() {
    // ★ 이 구독이 빠지면 사람이 `ㅎ`→`하`→`한` 을 만드는 동안 **화면이 비어 있다**.
    //   상류는 계속 주고 있으므로 오류도 로그도 없다 — 지운 것을 아무도 모른다.
    //   (`warpui_core` 의 `on_marked_text` 자체가 이 기능 때문에 생겼다 — PROVENANCE §1.)
    assert!(
        SESSION_VIEW_SRC.contains(".on_marked_text("),
        "상류 조합 이벤트 구독(`on_marked_text`)이 사라졌다 — 조합 중인 글자가 다시 안 보이게 된다"
    );
    assert!(
        SESSION_VIEW_SRC.contains("ViewAction::Preedit("),
        "구독은 있는데 `ViewAction::Preedit` 로 넘기지 않는다 — 뷰까지 안 닿는다"
    );
}

#[test]
fn render_gets_its_canvas_only_through_composite_for_paint() {
    // ★ `render` 가 `state.composite()` 를 **직접** 부르면 클라가 얹는 것이 통째로
    //   빠진다(종전 결함의 모양 그대로). 캔버스로 가는 문을 하나로 유지한다 —
    //   그래야 위 오라클 다섯이 `render` 의 그림을 실제로 재는 것이 된다.
    let body = SESSION_VIEW_SRC
        .split_once("    fn render(&self, app: &AppContext) -> Box<dyn Element> {")
        .expect("`render` 를 못 찾았다 — 시그니처가 바뀌었으면 이 오라클도 옮길 것")
        .1;
    assert!(
        body.contains("self.composite_for_paint()"),
        "`render` 가 `composite_for_paint` 를 안 쓴다"
    );
    assert!(
        !body.contains("self.state.composite()"),
        "`render` 가 서버 합성을 직접 집었다 — 클라가 얹는 것(조합 중인 글자)이 화면에서 사라진다"
    );
}

#[test]
fn clicking_the_claude_footer_asks_the_server_for_the_screen_it_named() {
    // pytmux-2 · 23: 패널 **안**의 자리가 화면을 여는 첫 사례다. 무엇이 열리는지도,
    // 그 화면이 있는지도 서버가 정한다 — 우리는 이름과 **누른 패널**을 되돌려 보낼
    // 뿐이다. 패널을 안 실으면 비활성 Claude 패널의 footer 를 눌렀을 때 활성 패널의
    // 모드가 바뀐다(증상이 조용한 갈래다: 팝업은 제대로 뜬다).
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [{"x": 10, "y": 1, "w": 15, "h": 1, "pane": 7,
                   "name": "claude-code", "do": "perm",
                   "opens": "claude-perm-mode"}],
        "keys": []
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(cells))).unwrap();
    view.pump_headless();
    view.handle_mouse_down((12, 1), false);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let open = frames
        .iter()
        .find(|f| f["action"] == "plugin_open")
        .unwrap_or_else(|| panic!("footer 를 눌렀는데 아무것도 안 올라갔다: {frames:?}"));
    assert_eq!(open["name"], "claude-perm-mode");
    assert_eq!(open["args"], serde_json::json!(["7"]), "누른 패널을 안 실었다");
    // 이 자리는 오버레이 길로 **가면 안 된다** — 그 이름은 서버에서 사라진다.
    assert!(
        !frames.iter().any(|f| f["action"] == "plugin_overlay_action"),
        "화면을 여는 자리가 오버레이 길로도 나갔다: {frames:?}"
    );
}

#[test]
fn clicking_the_interrupt_footer_types_into_that_pane() {
    // pytmux-2 잔여: `esc to interrupt` 는 화면이 아니라 **그 패널에 치는 것**이다.
    // 무엇을 치는지는 서버가 자리에 실어 보내고(`send`), 우리는 그 패널로 넘긴다 —
    // 사람이 그 자리에서 ESC 를 친 것과 같은 길이다.
    //
    // ★ **양성 오라클**이다(부정 단언만 있으면 배선이 통째로 빠져도 통과한다 —
    //   이 저장소에서 두 번 밟았다). 그래서 프레임이 실제로 무엇을 실었는지 본다.
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [{"x": 10, "y": 1, "w": 16, "h": 1, "pane": 7,
                   "name": "claude-code", "do": "interrupt", "send": "\u{1b}"}],
        "keys": []
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(cells))).unwrap();
    view.pump_headless();
    view.handle_mouse_down((12, 1), false);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let input = frames
        .iter()
        .find(|f| f["t"] == "input")
        .unwrap_or_else(|| panic!("인터럽트 자리를 눌렀는데 아무것도 안 올라갔다: {frames:?}"));
    // ESC 한 바이트의 base64. 값까지 재는 이유: 빈 바이트열도 프레임은 만든다.
    assert_eq!(input["data"], "Gw==", "친 것이 ESC 가 아니다: {frames:?}");
    // ★ **누른 그 패널**이어야 한다(활성 패널 1 이 아니라 7). 여기가 비면 서버가
    //   활성 패널로 흘려, 비활성 Claude 패널을 멈추려던 클릭이 지금 보는 패널을 멈춘다.
    assert_eq!(input["pane"], 7, "누른 패널을 안 실었다: {frames:?}");
    // 화면 길·오버레이 길로는 **가면 안 된다** — 둘 다 이 자리에서는 조용히 사라진다.
    assert!(
        !frames
            .iter()
            .any(|f| f["action"] == "plugin_open" || f["action"] == "plugin_overlay_action"),
        "치는 자리가 화면/오버레이 길로도 나갔다: {frames:?}"
    );
}

// ── 전체 화면(§10-21ⓘ3) ───────────────────────────────────────────────────────

/// `Alt`+`Enter` 만 잡는다 — 넓으면 패널 안 프로그램의 키가 사라지고, 좁으면 안 먹는다.
#[test]
fn only_alt_enter_asks_for_fullscreen() {
    use warpui::keymap::Keystroke;
    let k = |s: &str| Keystroke::parse(s).unwrap();
    assert!(SessionView::is_fullscreen_chord(&k("alt-enter")));
    // 맥의 `cmd` 는 여기서 alt 취급이 아니다(창 조작은 OS 관습이 따로 있다).
    assert!(!SessionView::is_fullscreen_chord(&k("enter")), "맨 Enter 를 먹으면 줄바꿈이 죽는다");
    assert!(!SessionView::is_fullscreen_chord(&k("ctrl-alt-enter")));
    assert!(!SessionView::is_fullscreen_chord(&k("alt-shift-enter")));
    assert!(!SessionView::is_fullscreen_chord(&k("alt-a")));
}

/// 액션은 **요청 한 번**을 남긴다 — 상태를 들지 않는다(진실은 창에 있다).
#[test]
fn the_fullscreen_action_leaves_a_request_not_a_state() {
    let (link, _tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    assert!(!view.fullscreen_requested_for_test());
    assert!(view.apply_action_for_test(base::Action::ToggleFullscreen));
    // ★ 요청 **한 번**이지 상태가 아니다 — 전체 화면인지의 진실은 창에 있다
    //   (`fullscreen_state()`). 사본을 들면 OS 가 바꾼 상태와 갈려 토글이 헛돈다.
    assert!(view.fullscreen_requested_for_test(), "요청이 안 남았다");
}

// ── 새 OS 창(pytmux-794 S4) ────────────────────────────────────────────────────

/// 창 조합키 — 모든 OS `Ctrl+Shift+N`(맥은 `Cmd+N` 도)이 `NewOsWindow` 가 되고, 이웃 조합은 **패널로**
/// 간다(`Ctrl+N` = ^N · `Alt+N`). 판정은 `base::multi_window::is_new_window_chord` 한 곳이다.
/// 뮤테이션: `keydown_action` 의 그 갈래를 지우면 첫 단언이 떨어진다.
#[test]
fn ctrl_shift_n_asks_for_a_new_os_window_and_its_neighbours_reach_the_pane() {
    use warpui::keymap::Keystroke;
    let ks = |key: &str, ctrl: bool, shift: bool, alt: bool, cmd: bool| Keystroke {
        ctrl,
        alt,
        shift,
        cmd,
        meta: false,
        key: key.to_owned(),
    };
    for key in ["N", "n"] {
        assert!(
            matches!(
                SessionView::keydown_action(&ks(key, true, true, false, false), ""),
                Some(ViewAction::Act(base::Action::NewOsWindow))
            ),
            "Ctrl+Shift+{key} 가 새 창이 아니다"
        );
    }
    let cmd_n = SessionView::keydown_action(&ks("n", false, false, false, true), "");
    if cfg!(target_os = "macos") {
        assert!(matches!(cmd_n, Some(ViewAction::Act(base::Action::NewOsWindow))), "맥 Cmd+N 이 새 창이 아니다");
    } else {
        // 맥 밖의 Super+N 은 종전대로 Alt 로 패널에 간다(`cmd-as-alt`).
        assert!(matches!(cmd_n, Some(ViewAction::RawKey(Key::Char('n'), m)) if m.alt), "{cmd_n:?}");
    }
    for (key, ctrl, alt) in [("n", true, false), ("n", false, true), ("N", true, true)] {
        let got = SessionView::keydown_action(&ks(key, ctrl, key == "N", alt, false), "");
        assert!(matches!(got, Some(ViewAction::RawKey(..))), "{key} ctrl={ctrl} alt={alt} 가 패널로 안 갔다: {got:?}");
    }
}

/// 팔레트 `new-os-window` 가 **새 창 요청 한 번**을 남긴다 — 창을 쥔 자리(`handle_action`)가 그 요청을
/// `multi_window::open_new` 로 연다(그 배선은 `multi_window::tests` 의 원문 오라클이 쥔다).
/// 뮤테이션: `apply_action` 의 `NewOsWindow` 갈래를 지우면 떨어진다.
#[test]
fn the_new_os_window_palette_entry_leaves_a_request() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(!view.new_window_requested_for_test());
    let mut keys = colon_typed("new-os-window");
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
    }
    assert!(view.new_window_requested_for_test(), "팔레트에서 골랐는데 새 창 요청이 안 남았다");
}

/// pytmux-790 — 퀵 창에서 새 창을 청하면(맥 `Cmd+N` · `Ctrl+Shift+N` · 팔레트 `new-os-window` · 메뉴 —
/// 입구는 모두 `apply_action` 의 `NewOsWindow`) **열지 않고 까닭을 바닥 줄에** 띄운다. 종전에는 다중
/// 창 길까지 가서 «붙은 서버가 없다(데모)» 로그만 남기고 화면에는 아무 일도 없었다(2026-12-09 맥 실기).
/// 대조군은 위 시험(보통 창은 요청 한 번을 남긴다).
/// 뮤테이션: `NewOsWindow` 갈래의 판정을 지우면(늘 요청) · 거절 줄을 안 띄우면 떨어진다.
#[test]
fn the_quick_window_refuses_a_new_os_window_and_says_why() {
    let (view, tx, _sent) = harness();
    let mut view = view.with_close_hides();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let mut keys = colon_typed("new-os-window");
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
    }
    assert!(
        !view.new_window_requested_for_test(),
        "퀵 창이 새 창을 청했다 — 그 창을 닫는 순간 마지막 창 규칙이 퀵 프로세스까지 끝낸다"
    );
    let (text, severity) = view.live_flash_line_for_test().expect("거절했는데 바닥 줄에 아무 말이 없다");
    assert_eq!(text, base::quick_terminal::new_window_refused_line());
    assert_eq!(severity, proto::session::Severity::Warn);
}

// ── 우클릭은 메뉴를 열지 않는다(pytmux-689 · 사용자 지시 2026-12-01) ─────────────
//
// 종전에는 메뉴로 가는 두 번째 입구였다(§10-21ⓕ3). 지금 메뉴는 F10 · `prefix Enter` 로만 열리고,
// 평소 모드의 우클릭은 마우스를 추적하는 앱이면 그 앱으로 넘어가고 아니면 삼켜진다(정본
// `on_mouse_down` 의 `button == 3` 갈래).

/// 왼쪽 = 추적 안 하는 활성 패널 1, 오른쪽 = 추적하는(SGR) 비활성 패널 2.
fn view_left_plain_right_tracking() -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "title": "sh", "active": true},
                  {"id": 2, "x": 41, "y": 0, "w": 39, "h": 24, "title": "htop", "active": false,
                   "mouse": 1, "mouse_sgr": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    view.config.mouse = true;
    sent.lock().unwrap().clear();
    (view, sent)
}

fn drained(view: &mut SessionView, sent: &Sent) -> Vec<Outgoing> {
    view.pump_headless();
    sent.lock().unwrap().drain(..).collect()
}

#[test]
fn a_right_click_never_opens_the_menu() {
    // 양쪽 패널 다 — 추적 안 하는 패널(종전에 메뉴가 뜨던 자리)도, 추적하는 패널도.
    for at in [(5, 5), (50, 5)] {
        let (mut view, _sent) = view_left_plain_right_tracking();
        view.handle_right_mouse_down(Some(at));
        assert_ne!(view.screens.top(), Some(Screen::Menu), "{at:?} 의 우클릭이 메뉴를 열었다");
    }
}

#[test]
fn a_right_click_where_no_app_listens_is_swallowed_without_moving_focus() {
    // 비활성인데 추적 안 하는 패널이 필요하다 — 활성을 2 로 옮긴 판에서 1 을 누른다.
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 2,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "title": "sh", "active": false},
                  {"id": 2, "x": 41, "y": 0, "w": 39, "h": 24, "title": "sh", "active": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    view.config.mouse = true;
    sent.lock().unwrap().clear();
    view.handle_right_mouse_down(Some((5, 5)));
    view.handle_mouse_up(Some((5, 5)));
    let out = drained(&mut view, &sent);
    assert!(out.is_empty(), "추적 안 하는 패널의 우클릭이 무언가를 보냈다(포커스 이동 포함): {out:?}");
    assert_eq!(view.screens.top(), None);
}

#[test]
fn a_right_click_on_a_tracking_app_focuses_then_forwards_press_and_release() {
    // ★ 양성 오라클 — 삼킴만 재면 «아무것도 안 함» 이 통과한다.
    let (mut view, sent) = view_left_plain_right_tracking();
    view.handle_right_mouse_down(Some((50, 5)));
    view.handle_mouse_up(Some((50, 5)));
    let out = drained(&mut view, &sent);
    let focus = out
        .iter()
        .position(|o| matches!(o, Outgoing::Command(Command::SelectPaneId { id: 2 })));
    let first_report = out.iter().position(|o| matches!(o, Outgoing::Mouse { pane: 2, .. }));
    assert!(focus.is_some(), "비활성 추적 패널로 포커스를 안 옮겼다: {out:?}");
    assert!(focus < first_report, "포커스보다 넘김이 먼저 나갔다: {out:?}");
    // SGR 버튼 3 = 코드 2. 패널 원점 (41,0) → 열 10 행 6. 누름 M · 뗌 m.
    assert_eq!(
        mouse_reports(&out),
        vec!["\u{1b}[<2;10;6M".to_owned(), "\u{1b}[<2;10;6m".to_owned()],
        "우클릭이 추적 앱에 안 갔다"
    );
}

#[test]
fn a_right_click_over_a_popup_never_opens_the_menu() {
    // 팝업 관문(pytmux-633)이 왼쪽과 같이 판정한다 — 팝업 안 + 추적이면 팝업 앱, 밖이면 삼킨다.
    let (mut view, tx, sent) = harness();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "active": true,
                   "mouse": 1, "mouse_sgr": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8,
                  "mouse": 2, "mouse_sgr": true}
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    view.pump_headless();
    view.config.mouse = true;
    sent.lock().unwrap().clear();
    // 팝업 밖(뒤 패널이 추적 중이어도) — 삼킨다.
    view.handle_right_mouse_down(Some((60, 20)));
    view.handle_mouse_up(Some((60, 20)));
    let out = drained(&mut view, &sent);
    assert!(out.is_empty(), "팝업 밖 우클릭이 무언가를 보냈다: {out:?}");
    assert_ne!(view.screens.top(), Some(Screen::Menu));
    // 팝업 안 — 팝업 앱(99)으로.
    view.handle_right_mouse_down(Some((12, 7)));
    view.handle_mouse_up(Some((12, 7)));
    let out = drained(&mut view, &sent);
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Mouse { pane: 99, .. })),
        "팝업 안 우클릭이 팝업 앱에 안 갔다: {out:?}"
    );
    assert_ne!(view.screens.top(), Some(Screen::Menu));
}

#[test]
fn a_right_click_outside_the_canvas_does_nothing() {
    let (mut view, sent) = view_left_plain_right_tracking();
    assert!(!view.handle_right_mouse_down(None));
    assert!(drained(&mut view, &sent).is_empty());
    assert_eq!(view.screens.top(), None);
}

#[test]
fn a_right_click_is_ignored_while_a_panel_is_open() {
    // ⚠ 정본에는 **이미 닫힌 화면에 우클릭이 늦게 닿아 크래시**한 기록이 있다.
    //   우리 쪽 같은 자리는 "판이 떠 있으면 캔버스 마우스가 죽는다"가 막는다.
    let (mut view, sent) = view_left_plain_right_tracking();
    view.screens.open(Screen::Keys);
    assert!(!view.handle_right_mouse_down(Some((50, 5))));
    assert_eq!(view.screens.top(), Some(Screen::Keys), "판이 바뀌었다");
    assert!(drained(&mut view, &sent).is_empty());
}

#[test]
fn a_right_click_does_nothing_when_the_mouse_is_off() {
    // `set mouse off` 는 클라가 마우스를 아예 안 보는 것이다(왼쪽과 같은 판정).
    let (mut view, sent) = view_left_plain_right_tracking();
    view.config.mouse = false;
    assert!(!view.handle_right_mouse_down(Some((50, 5))));
    assert_eq!(view.screens.top(), None);
    assert!(drained(&mut view, &sent).is_empty());
}

// ── 표시용 스크롤바(§10-21ⓨ2) ────────────────────────────────────────────────

fn scrolled_view(top: usize, scroll: usize) -> SessionView {
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    // ⚠ **테두리 상자가 있는** 배치라야 한다 — 막대는 그 열 위에 얹힌다(테두리를 안
    //   그리는 배치에서는 얹을 선이 없어 애초에 안 그린다).
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 1,
        "panes": [{"id": 1, "x": 1, "y": 1, "w": 78, "h": 8, "title": "sh",
                   "active": true, "box": [0, 0, 80, 10]}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": [],
        "top": top, "scr": scroll
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(screen))).unwrap();
    view.pump_headless();
    view
}

/// ★ **위로 올라간 패널에만** 선다 — 늘 그리면 라이브 화면에 늘 꽉 찬 막대가 붙는다.
#[test]
fn the_scroll_hint_appears_only_after_scrolling_up() {
    assert!(scrolled_view(0, 0).scroll_hints_for_test().is_empty(), "라이브인데 막대가 있다");
    let hints = scrolled_view(200, 40).scroll_hints_for_test();
    assert_eq!(hints.len(), 1, "스크롤했는데 막대가 없다");
    let hint = &hints[0];
    assert!(hint.start >= 0.0 && hint.start + hint.len <= 1.0 + 1e-9);
}

/// 2026-11-30 제보 「스크롤바가 실제 현재 상태를 반영하지 않는다」 — 패널 앱이 휠을 가져가면
/// (마우스 추적 · Claude Code 전체 화면) 휠이 pytmux 스크롤백을 안 움직이므로 라이브에서는 막대를
/// 안 그린다(그리면 바닥에 고정된 토막이 된다). 잡히지도 않는다. 평범한 패널은 라이브에서도 바닥에
/// 비례 길이로 선다.
#[test]
fn a_mouse_tracking_pane_at_live_shows_no_frozen_scroll_bar() {
    let make = |mouse: u8, scroll: usize| {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in [
            serde_json::json!({
                "t": "layout", "cols": 80, "rows": 10, "active": 1,
                "panes": [{"id": 1, "x": 1, "y": 1, "w": 78, "h": 8, "title": "claude",
                           "active": true, "box": [0, 0, 80, 10], "mouse": mouse, "mouse_sgr": true}]
            }),
            serde_json::json!({
                "t": "screen", "pane": 1, "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": [],
                "top": 24usize.saturating_sub(scroll), "scr": scroll
            }),
        ] {
            let msg: ServerMessage = serde_json::from_value(msg).unwrap();
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view
    };
    let plain = make(0, 0).scroll_hints_for_test();
    assert_eq!(plain.len(), 1, "평범한 패널은 라이브에서도 막대가 선다");
    assert!((plain[0].len - 8.0 / 32.0).abs() < 1e-9, "길이가 보이는 행 비율이 아니다: {}", plain[0].len);
    assert!((plain[0].start + plain[0].len - 1.0).abs() < 1e-9, "라이브인데 바닥이 아니다");
    let app = make(2, 0);
    assert!(app.scroll_hints_for_test().is_empty(), "휠을 앱이 가져가는데 고정 막대를 그렸다");
    assert!(app.scrollbar_hit_for_test(79, 8).is_none(), "안 보이는 막대가 잡혔다");
    assert_eq!(make(2, 6).scroll_hints_for_test().len(), 1, "pytmux 스크롤백을 올렸는데 막대가 없다");
}

/// 판이 떠 있으면 안 그린다 — 캔버스가 스크림 아래인데 막대만 또렷하면 눈이 그리로 간다.
#[test]
fn a_panel_hides_the_scroll_hint() {
    let mut view = scrolled_view(200, 40);
    assert!(!view.scroll_hints_for_test().is_empty());
    view.screens.open(Screen::Keys);
    assert!(view.scroll_hints_for_test().is_empty());
}

/// 자리는 패널의 **테두리 열**이다 — 내용 칸을 먹으면 서버에 보고하는 폭이 달라진다.
#[test]
fn the_hint_sits_on_the_border_column_not_inside_the_pane() {
    let view = scrolled_view(200, 40);
    let hints = view.scroll_hints_for_test();
    let hint = &hints[0];
    // `layout_one_pane` 의 내용은 (1,1,…) 이고 테두리 상자는 (0,0,w,h) 다.
    let pane = &view.state_for_test().panes()[0];
    let [bx, _, bw, _] = pane.boxrect.expect("테두리 상자");
    assert_eq!(hint.x, bx + bw - 1, "테두리 오른쪽 열이 아니다");
    assert!(hint.x >= pane.x + pane.w, "내용 칸을 먹었다");
}

// ── 설정 판의 목록 이동과 오른쪽 막대(pytmux-374) ─────────────────────────────

fn settings_view() -> SessionView {
    let (link, _tx, _sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.pump_headless();
    // 앱이 여는 길 그대로(«키» 탭 줄을 함께 넣는다 · pytmux-592).
    view.open_settings();
    view
}

/// `End` 는 **창을 끝으로 굴리고 커서는 제자리**다(pytmux-627 ① · 정본 `#sets` 는 맨
/// `ListView` 라 `scroll_end`). 판 높이·줄 수를 core 에 넣는 배선(`sync_list_view`)이 실제로
/// 불리는지는 이 자리에서만 보인다 — 안 불리면 창이 안 움직인다.
#[test]
fn end_scrolls_the_settings_view_and_keeps_the_cursor() {
    let mut view = settings_view();
    let total = view.screens.settings_total();
    let budget = view.panel_budget_for_test();
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::End, Mods::NONE);
    assert_eq!(view.screens.top(), Some(Screen::Settings), "End 가 판을 닫았다");
    assert_eq!(view.screens.selected(), 1, "End 가 커서를 옮겼다");
    assert_eq!(view.screens.list_top(), total - budget, "End 가 창을 끝으로 안 굴렸다");
    // 끝에서 한 번 더 눌러도 넘어가지 않는다.
    view.handle_key(Key::PageDown, Mods::NONE);
    assert_eq!(view.screens.list_top(), total - budget);
    // 커서를 움직이면 창이 커서로 돌아온다(정본 `ListView` 의 강조 줄 끌어오기).
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.screens.selected(), 2);
    assert_eq!(view.screens.list_top(), 2, "↓ 뒤 창이 커서를 안 따라왔다");
}

/// ⑴ 오른쪽 막대는 **넘칠 때만** 서고, 커서를 따라 트랙을 걷는다.
#[test]
fn the_settings_bar_walks_the_track() {
    let mut view = settings_view();
    let (start, len) = view.settings_scroll_for_test().expect("설정은 판보다 길다");
    assert!(start.abs() < 1e-9, "맨 위인데 썸이 위가 아니다: {start}");
    assert!(len > 0.0 && len < 1.0, "썸이 트랙을 다 먹었다: {len}");

    view.handle_key(Key::End, Mods::NONE);
    let (start, len) = view.settings_scroll_for_test().expect("막대가 사라졌다");
    assert!((start + len - 1.0).abs() < 1e-9, "끝인데 썸이 바닥이 아니다: {start} {len}");
}

/// 그릴 것이 없으면 안 그린다 — 판이 목록보다 길면 늘 꽉 찬 막대가 붙는다.
#[test]
fn a_tall_enough_panel_gets_no_settings_bar() {
    let view = settings_view();
    let total = view.screens.surface().settings_len();
    assert_eq!(base::scrollbar::list_fraction(total, total, 0), None);
    // 지금 판(예산 = 캔버스 없이 12줄에서 나온 값)은 그보다 훨씬 짧다.
    assert!(view.panel_budget_for_test() < total, "이 시험이 재는 상황이 아니다");
}

/// ⑵ 제 것 아닌 키가 판을 안 닫는다 — **키 경로 전체**(뷰 배선 포함)에서 잰다.
#[test]
fn a_stray_key_leaves_the_settings_panel_open() {
    let mut view = settings_view();
    for key in [Key::Function(5), Key::Insert] {
        view.handle_key(key, Mods::NONE);
        assert_eq!(view.screens.top(), Some(Screen::Settings), "{key:?} 가 판을 닫았다");
    }
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.screens.top(), None, "Esc 가 안 닫았다");
}

// ── 경로 존의 기준은 **그 패널**이다(§10-21ⓧ2 / pytmux-24) ────────────────────
//
// 종전 GUI 는 `active_cwd()` 로 풀었다 — 활성 패널 하나의 값이라 옆 패널 글에는 남의
// 기준이 걸렸다. 밑줄은 멀쩡히 그어지고 **복사한 값만** 틀리는 조용한 오답이다.

fn two_panes_with_a_relative_path() -> Vec<ServerMessage> {
    let line = "Update(server/test/x.mjs)";
    let mut out = vec![serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 6, "active": 1,
        "panes": [
            {"id": 1, "x": 0,  "y": 0, "w": 40, "h": 5, "active": true},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 5, "active": false}
        ]
    }))
    .unwrap()];
    for pane in [1, 2] {
        out.push(
            serde_json::from_value(serde_json::json!({
                "t": "screen", "pane": pane, "rows": [[[line, {}]]],
                "cursor": [0, 0], "wrap": [], "top": 0
            }))
            .unwrap(),
        );
    }
    out
}

fn cwd_frame(pane: i64, cwd: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({ "t": "cwd", "pane": pane, "cwd": cwd })).unwrap()
}

/// 각 패널의 같은 글이 **자기 cwd** 로 풀린다. cwd 를 모르는 패널에는 존이 안 생긴다.
#[test]
fn a_path_zone_resolves_against_the_pane_it_is_in() {
    let (mut view, tx, _sent) = harness();
    for msg in two_panes_with_a_relative_path() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    // **비활성** 패널만 cwd 를 안다 — active_cwd 로 풀면 여기서 존이 안 생긴다.
    tx.send(LinkEvent::Message(Box::new(cwd_frame(2, "/b/two"))))
        .unwrap();
    view.pump_headless();

    let hit = view.span_at(50, 0).expect("비활성 패널의 경로에 존이 없다");
    assert_eq!(hit.pane, 2);
    assert_eq!(hit.text, "server/test/x.mjs");
    assert_eq!(
        proto::info::resolve_path(view.state.pane_cwd(hit.pane), &hit.text),
        Some(
            std::path::Path::new("/b/two")
                .join("server/test/x.mjs")
                .to_string_lossy()
                .into_owned()
        )
    );
    assert!(
        view.span_at(10, 0).is_none(),
        "cwd 를 모르는 패널에 존이 생겼다 — 눌러도 아무 일이 없는 밑줄은 거짓말이다"
    );
}

/// 반대쪽도 지킨다: 활성 패널만 알 때 **옆 패널**이 그 값을 빌려 쓰면 안 된다.
#[test]
fn a_pane_without_a_cwd_does_not_borrow_the_active_one() {
    let (mut view, tx, _sent) = harness();
    for msg in two_panes_with_a_relative_path() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    tx.send(LinkEvent::Message(Box::new(cwd_frame(1, "/a/one"))))
        .unwrap();
    view.pump_headless();

    assert!(view.span_at(10, 0).is_some(), "아는 패널에는 존이 있어야 한다");
    assert!(
        view.span_at(50, 0).is_none(),
        "옆 패널이 활성 패널의 cwd 를 빌려 풀었다 — 복사한 값이 조용히 틀린다"
    );
}

// ── 글자 선 — 밑줄(SGR 4 · pytmux-123) · 취소선(SGR 9 · pytmux-133) ──────────
//
// 서버는 이 속성들을 정상적으로 싣고 파서도 정상적으로 읽는다. 마지막 한 걸음(칠하기)만
// 없어서 **아무 오라클도 안 울었다** — 스타일 왕복 테스트는 값이 살아 있는지만 본다.
// 그래서 여기서 재는 것은 값이 아니라 **그릴 것이 생기는가**다.

fn underlined(fg: Option<proto::style::Color>) -> CellStyle {
    CellStyle { underline: true, fg, ..Default::default() }
}

fn struck(fg: Option<proto::style::Color>) -> CellStyle {
    CellStyle { strike: true, fg, ..Default::default() }
}

/// 밑줄만 골라 본다 — 취소선이 섞여 들어오면 자리 단언이 조용히 어긋난다.
fn under_only(canvas: &proto::canvas::Canvas) -> Vec<crate::splitter::TextRule> {
    SessionView::text_rules(canvas)
        .into_iter()
        .filter(|r| r.at == crate::splitter::RuleAt::Under)
        .collect()
}

#[test]
fn underlined_cells_become_one_line_per_run() {
    let mut canvas = proto::canvas::Canvas::new(10, 1);
    canvas.put_text(0, 0, "ab", CellStyle::default());
    canvas.put_text(2, 0, "cd", underlined(None));
    canvas.put_text(4, 0, "ef", CellStyle::default());

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 1, "이어진 두 칸이 한 선이 아니다: {}", lines.len());
    assert_eq!((lines[0].y, lines[0].x0, lines[0].x1), (0, 2, 4), "자리가 틀렸다");
}

#[test]
fn underline_kind_and_color_split_the_runs_pytmux_784() {
    use proto::style::UnderlineKind as K;
    let red = Some(proto::style::Color::Rgb { r: 255, g: 0, b: 0 });
    let mut canvas = proto::canvas::Canvas::new(10, 1);
    canvas.put_text(0, 0, "ab", CellStyle { underline: true, ul_kind: K::Curly, ..Default::default() });
    canvas.put_text(2, 0, "cd", CellStyle { underline: true, ul_kind: K::Double, ..Default::default() });
    canvas.put_text(4, 0, "ef", CellStyle { underline: true, ul_color: red, ..Default::default() });
    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 3, "종류·색이 갈리면 구간도 갈려야 한다: {lines:?}");
    assert_eq!(lines[0].kind, K::Curly);
    assert_eq!(lines[1].kind, K::Double);
    assert_eq!(lines[2].kind, K::Single);
    assert_eq!(lines[2].color, ColorU { r: 255, g: 0, b: 0, a: 0xff }, "밑줄 색은 글자색과 따로");
}

/// 관문(pytmux-784) — `printf '\e[4:3mcurly\e[0m \e[58;5;196;4mred\e[0m \e[2mdim\e[0m'` 가
/// GUI 에서 **서로 다르게 그려진다**. 스타일은 손으로 짓지 않고 **정본 서버가 그 SGR 에서 낸
/// 와이어 값**(`styles.json` · `gen_style_fixture.py`)을 그대로 쓰고, 그 끝은 칠하기 직전의
/// 사각형(`rule_geometry`)과 글자색(`colors`)이다 — 이 상자는 `--frame-dump` 가 안 된다.
#[test]
fn gate_printf_curly_red_dim_draw_distinctly_pytmux_784() {
    use crate::splitter::{RuleAt, SplitterOverlay};
    use proto::style::UnderlineKind as K;
    use warpui::geometry::vector::vec2f;
    let fixture: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/styles.json")).unwrap();
    let wire = |seq: &str| -> CellStyle {
        let entry = fixture["sgr"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["seq"] == seq)
            .unwrap_or_else(|| panic!("표본 SGR {seq} 가 픽스처에 없다"));
        CellStyle::from_map(entry["style"].as_object().unwrap())
    };
    let (curly, red, dim) = (wire("4:3"), wire("58;5;196;4"), wire("2"));

    // 화면: "curly red dim" — 칸 0..5 · 6..9 · 10..13
    let mut canvas = proto::canvas::Canvas::new(13, 1);
    canvas.put_text(0, 0, "curly", curly);
    canvas.put_text(5, 0, " ", CellStyle::default());
    canvas.put_text(6, 0, "red", red);
    canvas.put_text(9, 0, " ", CellStyle::default());
    canvas.put_text(10, 0, "dim", dim);

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 2, "밑줄은 curly·red 두 구간이어야 한다(dim 은 밑줄 없음): {lines:?}");
    let (l_curly, l_red) = (&lines[0], &lines[1]);
    assert_eq!((l_curly.x0, l_curly.x1, l_curly.kind), (0, 5, K::Curly));
    assert_eq!((l_red.x0, l_red.x1, l_red.kind), (6, 9, K::Single));
    let plain_fg = colors(&CellStyle::default()).0;
    assert_eq!(l_red.color, ColorU { r: 255, g: 0, b: 0, a: 0xff }, "58;5;196 = 빨간 밑줄");
    assert_ne!(l_red.color, plain_fg, "밑줄 색이 글자색으로 접혔다");
    assert_eq!(l_curly.color, plain_fg, "색 없는 밑줄은 글자색");

    // 칠하기 직전의 모양 — 물결은 칸마다 여러 토막이 위아래로 흔들리고, 단일은 한 막대다.
    let geo = |l: &crate::splitter::TextRule| {
        SplitterOverlay::rule_geometry(vec2f(0., 0.), 10., 20., l.y, l.x0, l.x1, RuleAt::Under, l.kind)
    };
    let (g_curly, g_red) = (geo(l_curly), geo(l_red));
    assert_eq!(g_red.len(), 1, "단일 밑줄은 막대 하나");
    assert!(g_curly.len() > 5, "물결이 막대 하나로 접혔다: {}", g_curly.len());
    let ys: std::collections::BTreeSet<i32> =
        g_curly.iter().map(|r| (r.origin_y() * 10.).round() as i32).collect();
    assert!(ys.len() >= 3, "물결의 높이가 안 흔들린다(평평한 선): {ys:?}");

    // 흐림 — 글자색이 기본과 다르다(밑줄 없이 색으로만 구분된다).
    assert!(dim.dim && !dim.underline);
    assert_ne!(colors(&dim).0, plain_fg, "흐림이 보통 글자와 같은 색으로 그려진다");
}

#[test]
fn dim_blends_the_text_color_toward_the_background_pytmux_784() {
    let plain = colors(&CellStyle::default()).0;
    let dim = colors(&CellStyle { dim: true, ..Default::default() }).0;
    assert_ne!(plain, dim);
    assert!(dim.r < plain.r && dim.g < plain.g, "어두운 배경에선 더 어두워진다");
}

#[test]
fn a_canvas_without_underlines_asks_for_no_lines() {
    let mut canvas = proto::canvas::Canvas::new(6, 1);
    canvas.put_text(0, 0, "hello", CellStyle::default());
    assert!(
        under_only(&canvas).is_empty(),
        "밑줄이 없는 화면에 선을 그리려 한다"
    );
}

/// 색이 갈리면 끊는다 — 다른 색의 밑줄을 한 선으로 이으면 그중 하나가 거짓이 된다.
#[test]
fn runs_break_where_the_colour_changes() {
    let mut canvas = proto::canvas::Canvas::new(8, 1);
    canvas.put_text(0, 0, "ab", underlined(proto::style::Color::parse("red")));
    canvas.put_text(2, 0, "cd", underlined(proto::style::Color::parse("blue")));

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 2, "색이 갈렸는데 한 선으로 이었다");
    assert_eq!((lines[0].x0, lines[0].x1), (0, 2));
    assert_eq!((lines[1].x0, lines[1].x1), (2, 4));
    assert_ne!(lines[0].color, lines[1].color, "선 색이 글자 색을 안 따라간다");
}

/// 줄이 다르면 당연히 다른 선이다(행을 넘어 이어 붙으면 화면 밖으로 선이 뻗는다).
#[test]
fn runs_do_not_wrap_across_rows() {
    let mut canvas = proto::canvas::Canvas::new(4, 2);
    canvas.put_text(2, 0, "ab", underlined(None));
    canvas.put_text(0, 1, "cd", underlined(None));

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 2);
    assert_eq!((lines[0].y, lines[0].x0, lines[0].x1), (0, 2, 4));
    assert_eq!((lines[1].y, lines[1].x0, lines[1].x1), (1, 0, 2));
}

/// 넓은 글자는 **두 칸**을 덮는다 — 뒤 칸(continuation)이 같은 스타일이라 이어진다.
/// 한 칸만 그으면 한글 밑줄이 글자 절반에서 끊긴다.
#[test]
fn a_wide_character_is_underlined_across_both_of_its_cells() {
    let mut canvas = proto::canvas::Canvas::new(6, 1);
    canvas.put_text(0, 0, "한", underlined(None));

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 1);
    assert_eq!((lines[0].x0, lines[0].x1), (0, 2), "넓은 글자의 뒤 칸이 빠졌다");
}

/// 반전된 밑줄은 **보이는 색**을 따라간다 — `colors()` 가 fg·bg 를 바꾸므로 선도 같이
/// 바뀌어야 배경에 묻히지 않는다.
#[test]
fn a_reversed_run_underlines_in_the_colour_the_eye_sees() {
    let mut canvas = proto::canvas::Canvas::new(4, 1);
    let style = CellStyle {
        underline: true,
        reverse: true,
        bg: proto::style::Color::parse("red"),
        ..Default::default()
    };
    canvas.put_text(0, 0, "ab", style);

    let lines = under_only(&canvas);
    assert_eq!(lines.len(), 1);
    let plain = CellStyle { fg: proto::style::Color::parse("red"), ..Default::default() };
    assert_eq!(lines[0].color, colors(&plain).0, "반전을 안 푼 색으로 그었다");
}

/// ★ **배선까지** 본다 — 규칙만 재면 `render` 에서 부르는 줄을 지워도 통과한다.
/// 진짜 서버 프레임(스타일 `un`)을 먹여 그릴 선이 생기는지 끝까지 따라간다.
#[test]
fn an_underlined_cell_from_the_server_reaches_the_overlay() {
    let (mut view, tx, _sent) = harness();
    let msgs: Vec<ServerMessage> = vec![
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 20, "rows": 3, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 20, "h": 3, "active": true}]
        }))
        .unwrap(),
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["ab", {}], ["cd", {"un": true}]]],
            "cursor": null, "wrap": [], "top": 0
        }))
        .unwrap(),
    ];
    for msg in msgs {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();

    let lines = view.rule_marks();
    assert_eq!(
        lines.len(),
        1,
        "서버가 보낸 밑줄이 오버레이까지 못 왔다(칠하는 쪽이 없으면 여기가 빈다)"
    );
    assert_eq!((lines[0].y, lines[0].x0, lines[0].x1), (0, 2, 4));
}

/// 반대쪽: 밑줄 없는 화면은 오버레이에 아무 일도 안 시킨다.
#[test]
fn a_plain_screen_reaches_the_overlay_with_nothing_to_draw() {
    let (mut view, tx, _sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.rule_marks().is_empty());
}

// ── 취소선(SGR 9 · pytmux-133) ───────────────────────────────────────────────

#[test]
fn struck_cells_become_a_line_through_the_run() {
    let mut canvas = proto::canvas::Canvas::new(10, 1);
    canvas.put_text(0, 0, "ab", CellStyle::default());
    canvas.put_text(2, 0, "cd", struck(None));

    let rules = SessionView::text_rules(&canvas);
    assert_eq!(rules.len(), 1, "취소선 한 구간이 안 생겼다: {}", rules.len());
    assert_eq!(rules[0].at, crate::splitter::RuleAt::Through, "밑줄 자리에 그었다");
    assert_eq!((rules[0].y, rules[0].x0, rules[0].x1), (0, 2, 4), "자리가 틀렸다");
}

/// ★ 한 칸이 **둘 다** 가질 수 있다. 속성마다 따로 훑지 않으면 둘이 한 구간으로
/// 뭉개져 선 하나만 남는다(그러면 그중 하나가 화면에서 사라진다).
#[test]
fn a_cell_that_is_both_underlined_and_struck_gets_both_lines() {
    let mut canvas = proto::canvas::Canvas::new(4, 1);
    canvas.put_text(
        0,
        0,
        "ab",
        CellStyle { underline: true, strike: true, ..Default::default() },
    );

    let rules = SessionView::text_rules(&canvas);
    assert_eq!(rules.len(), 2, "선이 둘 다 안 생겼다: {rules:?}");
    let mut at: Vec<_> = rules.iter().map(|r| r.at).collect();
    at.sort_by_key(|a| format!("{a:?}"));
    assert_eq!(
        at,
        vec![crate::splitter::RuleAt::Through, crate::splitter::RuleAt::Under],
        "같은 자리에 같은 선을 두 번 그었다"
    );
}

/// 옆칸이 **다른 속성**이면 이어 붙이지 않는다 — 한 번에 훑으며 "선이 있나"로 묶으면
/// 밑줄 칸과 취소선 칸이 한 구간이 돼 **없던 선**이 생긴다.
#[test]
fn an_underlined_run_does_not_join_a_struck_neighbour() {
    let mut canvas = proto::canvas::Canvas::new(6, 1);
    canvas.put_text(0, 0, "ab", underlined(None));
    canvas.put_text(2, 0, "cd", struck(None));

    let rules = SessionView::text_rules(&canvas);
    assert_eq!(rules.len(), 2, "두 속성이 한 구간으로 뭉갰다: {rules:?}");
    let under = rules.iter().find(|r| r.at == crate::splitter::RuleAt::Under).unwrap();
    let through = rules.iter().find(|r| r.at == crate::splitter::RuleAt::Through).unwrap();
    assert_eq!((under.x0, under.x1), (0, 2), "밑줄이 옆칸까지 뻗었다");
    assert_eq!((through.x0, through.x1), (2, 4), "취소선이 옆칸까지 뻗었다");
}

/// ★ **배선까지** 본다 — 규칙만 재면 `render` 에서 부르는 줄을 지워도 통과한다.
#[test]
fn a_struck_cell_from_the_server_reaches_the_overlay() {
    let (mut view, tx, _sent) = harness();
    let msgs: Vec<ServerMessage> = vec![
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 20, "rows": 3, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 20, "h": 3, "active": true}]
        }))
        .unwrap(),
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["ab", {}], ["cd", {"st": true}]]],
            "cursor": null, "wrap": [], "top": 0
        }))
        .unwrap(),
    ];
    for msg in msgs {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();

    let rules = view.rule_marks();
    assert_eq!(
        rules.len(),
        1,
        "서버가 보낸 취소선이 오버레이까지 못 왔다(칠하는 쪽이 없으면 여기가 빈다)"
    );
    assert_eq!(rules[0].at, crate::splitter::RuleAt::Through);
    assert_eq!((rules[0].y, rules[0].x0, rules[0].x1), (0, 2, 4));
}

// ── 굵게·기울임(SGR 1·3 · pytmux-133) ────────────────────────────────────────
//
// 선이 아니라 **글꼴 변형**이라 오버레이가 아니라 `Text` 가 그린다. 그래서 오라클도
// 다르다 — 여기서는 요구가 옳게 만들어지는지만 재고, 그 요구가 `Text` 까지 가는지는
// 라이브 스크린샷이 잡는다(`client/CLAUDE.md`: GUI 배선 누락은 그것만이 잡는다).

#[test]
fn a_plain_run_asks_for_no_font_variant() {
    let props = font_properties(&CellStyle::default());
    assert_eq!(props, warpui::fonts::Properties::default(), "맨 글자에 변형을 요구했다");
}

#[test]
fn bold_and_italic_each_ask_for_their_own_face() {
    use warpui::fonts::{Style, Weight};

    let bold = font_properties(&CellStyle {
        bold: true,
        ..Default::default()
    });
    assert_eq!(bold.weight, Weight::Bold);
    assert_eq!(bold.style, Style::Normal, "굵게가 기울임까지 켰다");

    let italic = font_properties(&CellStyle {
        italic: true,
        ..Default::default()
    });
    assert_eq!(italic.style, Style::Italic);
    assert_eq!(italic.weight, Weight::Normal, "기울임이 굵기까지 올렸다");

    let both = font_properties(&CellStyle {
        bold: true,
        italic: true,
        ..Default::default()
    });
    assert_eq!((both.weight, both.style), (Weight::Bold, Style::Italic));
}

/// 굵게·기울임은 **오버레이로 새지 않는다** — 선을 긋는 자리와 글꼴을 고르는 자리가
/// 갈려 있다는 것을 못박는다(한쪽이 다른 쪽 일을 하면 굵은 글자마다 줄이 그어진다).
#[test]
fn bold_and_italic_do_not_leak_into_the_overlay() {
    let mut canvas = proto::canvas::Canvas::new(4, 1);
    canvas.put_text(
        0,
        0,
        "ab",
        CellStyle { bold: true, italic: true, ..Default::default() },
    );
    assert!(
        SessionView::text_rules(&canvas).is_empty(),
        "굵게·기울임에 선을 그었다"
    );
}

// ── 호출이 지워지지 않았나 (원문 가드) ───────────────────────────────────────
//
// ★ 위 오라클들은 **값이 옳은가**만 잰다. `render` 가 그 값을 부르는 줄을 지우면 화면은
// 통째로 잃는데 테스트는 전부 통과한다 — 루트 `CLAUDE.md` 가 "뮤테이션에 '호출 제거'
// 를 포함할 것"이라고 적은 그 구멍이고, 밑줄 슬라이스(pytmux-123)가 그대로 남긴 것이다.
//
// 이 크레이트에는 그린 것을 되읽는 하네스가 없다(`Scene` 은 글리프 id 만 들고 있고
// `pump_headless` 는 렌더를 안 돌린다). 그래서 **원문을 읽어** 판정한다 — 저장소에 이미
// 같은 방식의 가드가 있다(`tests/test_harness_window_lookup.py`). 화면을 못 재는 대신
// **배선이 사라지는 것**만은 확실히 잡는다.

/// 원문에서 `head` 가 처음 나오는 자리부터 `len` 글자를 떼어 본다.
fn source_after(head: &str, len: usize) -> String {
    let src = include_str!("session_view.rs");
    let at = src.find(head).unwrap_or_else(|| panic!("원문에서 못 찾았다: {head}"));
    src[at..].chars().take(len).collect()
}

/// 오버레이 호출부 한 덩어리. 인자가 늘면 길어지므로 **넉넉히** 뜬다 —
/// 좁게 잡으면 인자 하나를 더할 때마다 관계없는 가드가 붉어진다(pytmux-18 에서 겪었다).
fn overlay_call() -> String {
    source_after("SplitterOverlay::new(", 600)
}

#[test]
fn the_overlay_is_still_handed_the_text_rules() {
    assert!(
        overlay_call().contains("Self::text_rules(&canvas)"),
        "오버레이에 글자 선을 안 넘긴다 — 밑줄·취소선이 화면에서 통째로 사라진다"
    );
}

#[test]
fn the_overlay_is_still_handed_the_picked_block() {
    assert!(
        overlay_call().contains("self.block_mark()"),
        "오버레이에 고른 블록을 안 넘긴다 — 무엇이 골라졌는지 화면에 안 보인다(pytmux-18)"
    );
}

#[test]
fn the_row_still_asks_for_the_font_variant() {
    // ⚠ 창을 **함수 전체보다 넉넉히** 뜬다(`overlay_call` 과 같은 사정) — 좁게 잡으면
    //   `render_row` 에 줄이 늘 때마다 관계없는 이 가드가 붉어진다. 실제로 커서 모양
    //   설정(`pytmux/pytmux-161`)이 그 자리에 섰다: 함수가 4,302자로 자라 3,000 창
    //   밖으로 `with_style` 이 밀려났다.
    let body = source_after("fn render_row(", 6000);
    assert!(
        body.contains("font_properties(&style)"),
        "런의 글꼴 변형을 안 만든다 — 굵게·기울임이 조용히 사라진다"
    );
    assert!(
        body.contains(".with_style(fallback_safe(props, boxed))"),
        "만든 변형을 Text 에 안 넘긴다 — 값만 살아 있고 화면은 종전 그대로다"
    );
}

/// ★ 라이브가 잡은 것을 오라클로 굳힌다(실측 2026-08-04): 기울임을 보조 글꼴 조각에
/// 걸면 한글이 **두부**가 된다. 안 기울어지는 것은 참을 수 있지만 글자가 사라지는 것은
/// 아니다.
#[test]
fn italic_is_dropped_where_the_fallback_font_would_have_no_face() {
    use warpui::fonts::{Style, Weight};

    let want = font_properties(&CellStyle {
        bold: true,
        italic: true,
        ..Default::default()
    });

    let ascii = fallback_safe(want, false);
    assert_eq!(ascii.style, Style::Italic, "ASCII 조각에서 기울임을 잃었다");
    assert_eq!(ascii.weight, Weight::Bold);

    let boxed = fallback_safe(want, true);
    assert_eq!(boxed.style, Style::Normal, "보조 글꼴 조각에 기울임을 걸었다 — 두부가 된다");
    assert_eq!(
        boxed.weight,
        Weight::Bold,
        "굵게까지 뺐다 — 보조 글꼴에는 굵은 얼굴이 있다(실측)"
    );
}

// ── 캔버스 위 블록 선택(pytmux-18) ───────────────────────────────────────────
//
// 제보: *"warp 처럼 「명령 하나 + 그 출력」을 블록으로 고를 수 있어야 한다"* — ⑴ 고르기
// ⑵ `↑`/`↓` 로 한 블록씩 ⑶ `Ctrl`+`C` 로 그 블록 전체 복사.
//
// 키의 뜻은 core 가 잰다(`base/src/keys_tests.rs`). 여기서 재는 것은 **무엇이 골라져
// 있나 · 어디가 밝아지나 · 무엇이 서버로 나가나** 셋이다.

/// 블록 목록 한 벌. `(시작 행, 끝 행)` — 서버 와이어 이름(`start`/`end`)을 그대로 쓴다.
fn blocks_at(spans: &[(usize, Option<usize>)]) -> ServerMessage {
    let items: Vec<serde_json::Value> = spans
        .iter()
        .map(|(start, end)| match end {
            Some(end) => serde_json::json!({"cmd": "ls", "state": "done", "exit": 0,
                                            "start": start, "end": end}),
            None => serde_json::json!({"cmd": "ls", "state": "running", "start": start}),
        })
        .collect();
    serde_json::from_value(serde_json::json!({"t": "blocks", "pane": 1, "blocks": items})).unwrap()
}

/// 뷰포트가 절대 행 `top` 에서 시작하는 화면(패널 1 · `layout_one_pane` 의 4행).
fn screen_from(top: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["a", {}]], [["b", {}]], [["c", {}]], [["d", {}]]],
        "cursor": null, "wrap": [], "top": top
    }))
    .unwrap()
}

/// 배치 + 화면 + 블록을 먹인 뷰.
fn view_with_blocks(spans: &[(usize, Option<usize>)], top: usize) -> (SessionView, Sent) {
    let (view, tx, sent) = view_with_blocks_tx(spans, top);
    // ⛔ 보내는 쪽을 **살려 둔다**(pytmux-773). 여기서 떨구면 링크가 닫힌 것으로 읽혀 다음 펌프에
    //    「연결 종료 …」 알림이 끼어든다 — 알림 수를 세는 시험(`…only_notifies…`)이 macOS 에서
    //    그렇게 3 ≠ 2 로 떨어졌다. 시험 하나에 채널 하나라 새는 것은 무시할 만하다.
    std::mem::forget(tx);
    (view, sent)
}

/// 같은 것 + **보내는 쪽**까지 — 뒤늦은 서버 메시지를 더 먹여야 하는 시험용.
fn view_with_blocks_tx(
    spans: &[(usize, Option<usize>)],
    top: usize,
) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), screen_from(top), blocks_at(spans)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    (view, tx, sent)
}

/// 블록 경계 띠 시험용 화면. `None` 이면 옛 서버처럼 alt 칸을 아예 안 보낸다.
fn block_band_screen(pane: i64, top: usize, alt: Option<bool>, scroll: usize) -> ServerMessage {
    let mut wire = serde_json::json!({
        "t": "screen", "pane": pane, "top": top, "scr": scroll,
        "rows": [[["a", {}]], [["b", {}]], [["c", {}]], [["d", {}]]]
    });
    if let Some(alt) = alt {
        wire["alt"] = serde_json::Value::Bool(alt);
    }
    serde_json::from_value(wire).unwrap()
}

fn folded_block_screen(map: &[(usize, usize)], folded: &[usize], scroll: usize) -> ServerMessage {
    let mut msg = block_band_screen(1, map[0].0, Some(false), scroll);
    if let ServerMessage::Screen(screen) = &mut msg {
        screen.view = Some(proto::message::FoldView {
            map: map.to_vec(),
            folded: folded.to_vec(),
        });
    }
    msg
}

#[test]
fn block_fold_keys_toggle_and_clear_from_the_server_view() {
    let (mut view, tx, sent) = view_with_blocks_tx(&[(10, Some(13)), (13, Some(18))], 10);
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    for (key, op) in [
        ('z', FoldOp::Set { start: 13, folded: true }),
        ('z', FoldOp::Set { start: 13, folded: false }),
        ('Z', FoldOp::Clear),
    ] {
        assert!(view.handle_key(Key::Char(key), Mods::NONE));
        view.pump_headless();
        let sent_fold = std::mem::take(&mut *sent.lock().unwrap())
            .into_iter()
            .filter_map(|out| match out {
                Outgoing::Command(cmd @ Command::Fold { .. }) => Some(cmd),
                _ => None,
            })
            .collect::<Vec<_>>();
        assert_eq!(sent_fold, vec![Command::Fold { pane: 1, op }]);
        assert_eq!(view.mode.mode(), InputMode::Block);
        if op == (FoldOp::Set { start: 13, folded: true }) {
            let msg = folded_block_screen(&[(10, 10), (11, 11), (12, 12), (13, 17)], &[13], 0);
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
            view.pump_headless();
        }
    }
}

#[test]
fn block_fold_keys_only_notify_on_the_alternate_screen() {
    let (mut view, tx, sent) = view_with_blocks_tx(&[(10, Some(13))], 10);
    tx.send(LinkEvent::Message(Box::new(block_band_screen(1, 10, Some(true), 0)))).unwrap();
    view.pump_headless();
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    for key in ['z', 'Z'] {
        let notices = view.state.notices().len();
        assert!(view.handle_key(Key::Char(key), Mods::NONE));
        view.pump_headless();
        assert!(!sent.lock().unwrap().iter().any(|out| {
            matches!(out, Outgoing::Command(Command::Fold { .. }))
        }));
        assert_eq!(view.state.notices().len(), notices + 1);
    }
}

#[test]
fn dragging_a_fold_summary_copies_its_entire_raw_range() {
    let (mut view, tx, sent) = view_with_blocks_tx(&[(11, Some(15))], 10);
    let msg = folded_block_screen(&[(10, 10), (11, 14), (15, 15), (16, 16)], &[11], 0);
    tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    view.pump_headless();
    view.config.mouse_drag_threshold = 1;

    for (from, to, expected) in [
        ((2, 1), (8, 1), (1, 11, 0, 14, 79)),
        ((2, 1), (8, 2), (1, 11, 0, 15, 8)),
        ((8, 2), (2, 1), (1, 11, 0, 15, 8)),
        ((2, 0), (8, 1), (1, 10, 2, 14, 79)),
        ((8, 1), (2, 0), (1, 10, 2, 14, 79)),
    ] {
        assert!(press_drag_release(&mut view, &sent, from, to).0, "{from:?} → {to:?}");
        assert_eq!(take_block_copies(&sent), vec![expected]);
    }

    view.handle_mouse_down((2, 1), false);
    view.handle_mouse_up(Some((2, 1)));
    view.pump_headless();
    assert_eq!(view.block_pick, Some((1, 0)));
    assert!(take_block_copies(&sent).is_empty());
}

#[test]
fn block_bands_highlight_and_clicks_use_folded_display_rows() {
    use crate::splitter::BlockBand;

    let (mut view, tx, sent) = view_with_blocks_tx(&[(11, Some(15)), (16, None)], 10);
    let msg = folded_block_screen(&[(10, 10), (11, 14), (15, 15), (16, 16)], &[11], 0);
    tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    view.pump_headless();
    assert_eq!(view.block_bands(), [
        BlockBand { x: 0, y: 1, w: 80 },
        BlockBand { x: 0, y: 3, w: 80 },
    ]);
    assert_eq!(view.block_at(4, 1), Some((1, 0)));
    assert_eq!(view.block_at(4, 3), Some((1, 1)));

    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    view.handle_key(Key::Up, Mods::NONE);
    let mark = view.block_mark().unwrap();
    assert_eq!((mark.y, mark.h), (1, 1));
    view.handle_key(Key::Down, Mods::NONE);
    let mark = view.block_mark().unwrap();
    assert_eq!((mark.y, mark.h), (3, 1));
    view.pump_headless();
    assert!(scroll_deltas(&sent).is_empty());
}

#[test]
fn a_fold_summary_on_the_first_row_suppresses_sticky() {
    let (mut view, tx, _) = view_with_blocks_tx(&[(10, Some(17))], 11);
    let unfolded = block_band_screen(1, 11, Some(false), 2);
    tx.send(LinkEvent::Message(Box::new(unfolded))).unwrap();
    view.pump_headless();
    assert!(view.sticky_for(1).is_some());

    // 스크롤 값도 실어 보내 첫 줄 판정을 따로 잰다.
    let folded = folded_block_screen(&[(11, 14), (15, 15), (16, 16), (17, 17)], &[11], 2);
    tx.send(LinkEvent::Message(Box::new(folded))).unwrap();
    view.pump_headless();
    assert!(view.sticky_for(1).is_none());
}

#[test]
fn block_bands_follow_visible_start_rows_only_on_the_main_screen() {
    use crate::splitter::BlockBand;

    let (mut view, tx, _) = harness();
    let mut layout = layout_boxed();
    if let ServerMessage::Layout(layout) = &mut layout {
        layout.panes[0].h = 4;
    }
    for msg in [
        layout,
        blocks_at(&[(8, Some(11)), (11, Some(13)), (13, Some(14)), (14, None)]),
        block_band_screen(1, 10, Some(false), 0),
    ] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let bands = [BlockBand { x: 1, y: 2, w: 78 }, BlockBand { x: 1, y: 4, w: 78 }];
    assert_eq!(view.block_bands(), bands);

    view.mode.enter_scroll();
    assert_eq!(view.block_bands(), bands);
    view.select_block(1, 1);
    assert_eq!(view.block_bands(), bands);

    for alt in [Some(true), None] {
        tx.send(LinkEvent::Message(Box::new(block_band_screen(1, 10, alt, 0)))).unwrap();
        view.pump_headless();
        assert!(view.block_bands().is_empty());
        assert_eq!(view.block_band_at(1, 2), None);
    }
}

#[test]
fn block_bands_stay_hidden_under_prompt_bars_and_popups() {
    let (mut view, tx, _) = harness();
    for msg in [
        layout_boxed(),
        blocks_at(&[(8, Some(11)), (10, Some(12)), (12, None)]),
        block_band_screen(1, 10, Some(false), 4),
    ] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.sticky_for(1).is_some());
    assert_eq!(view.block_band_at(3, 1), None);
    assert_eq!(view.block_band_at(3, 3), Some((1, 2)));
    assert_eq!(view.block_bands().len(), 1);

    tx.send(LinkEvent::Message(Box::new(block_band_screen(1, 10, Some(false), 0)))).unwrap();
    view.pump_headless();
    view.prompt_bar_drawn.borrow_mut().push(PromptBarSpot {
        pane: 1, preview: false, x: 1, y: 1, w: 78, rows: vec!["ls".into()],
    });
    assert_eq!(view.block_band_at(3, 1), None);
    assert_eq!(view.block_bands().len(), 1);

    view.prompt_bar_drawn.borrow_mut().clear();
    assert_eq!(view.block_bands().len(), 2);
    view.screens.open(Screen::Settings);
    assert!(view.block_bands().is_empty());
    view.screens.close_top();

    let mut layout = layout_boxed();
    if let ServerMessage::Layout(layout) = &mut layout {
        layout.popup = Some(proto::message::PopupLayout {
            id: 2, x: 30, y: 5, w: 20, h: 3, ..Default::default()
        });
    }
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    assert!(view.block_bands().is_empty(), "팝업이 덮은 패널의 띠는 감춘다");
    assert_eq!(view.block_band_at(3, 3), None);
}

#[test]
fn a_block_band_suppresses_the_path_underline_on_its_row() {
    let (mut view, tx, _) = harness();
    view.config.mouse = true;
    for msg in two_panes_with_a_relative_path().into_iter().chain([
        cwd_frame(1, "/a/one"),
        blocks_at(&[(0, None)]),
    ]) {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.handle_mouse_move(Some((10, 0))));
    assert_eq!(view.span_marks().len(), 1);

    let delta = serde_json::from_value(serde_json::json!({
        "t": "screen-delta", "pane": 1, "alt": false
    })).unwrap();
    tx.send(LinkEvent::Message(Box::new(delta))).unwrap();
    view.pump_headless();
    assert_eq!(view.block_band_at(10, 0), Some((1, 0)));
    assert!(view.span_at(10, 0).is_none());
    assert!(view.span_marks().is_empty(), "마우스가 그대로 있어도 이전 밑줄을 감춘다");
}

#[test]
fn clicking_a_block_band_selects_its_block_without_scrolling_or_copying() {
    let (mut view, tx, sent) = harness();
    for msg in [
        layout_boxed(),
        blocks_at(&[(10, Some(12)), (12, Some(12)), (12, None)]),
        block_band_screen(1, 10, Some(false), 0),
    ] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.config.mouse = true;
    view.config.mouse_drag_copy = base::config::DragCopy::Off;
    assert_eq!(view.block_bands().len(), 2);
    assert_eq!(view.block_band_at(0, 1), None, "테두리는 띠 밖이다");
    assert_eq!(view.block_band_at(79, 1), None, "테두리는 띠 밖이다");

    assert!(view.handle_mouse_down((3, 2), false));
    view.pump_headless();
    assert_eq!(view.mode.mode(), InputMode::Normal, "띠 없는 행은 종전대로 포커스만");
    assert_eq!(view.block_pick, None);
    assert_eq!(pane_commands(&sent.lock().unwrap()), vec![Command::SelectPaneId { id: 1 }]);
    sent.lock().unwrap().clear();

    assert!(view.handle_mouse_down_with((3, 1), MouseMods { alt: true, ..Default::default() }));
    view.pump_headless();
    assert_eq!(view.block_pick, None, "수정키를 누르면 띠를 고르지 않는다");
    sent.lock().unwrap().clear();

    assert!(view.handle_mouse_down((3, 1), false));
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 0)), "오래된 블록을 누르면 그 자리를 고른다");
    view.handle_mouse_up(Some((3, 1)));
    assert!(view.handle_mouse_down((3, 3), false));
    assert_eq!(view.block_pick, Some((1, 2)), "같은 행이면 목록 끝의 블록을 고른다");
    view.handle_mouse_up(Some((3, 3)));
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty());
}

#[test]
fn an_inactive_block_band_waits_for_the_layout_to_confirm_focus() {
    let (mut view, tx, sent) = harness();
    let mut focused = layout_two_panes_active_right();
    if let ServerMessage::Layout(layout) = &mut focused {
        layout.active = 1;
        layout.panes[0].active = true;
        layout.panes[1].active = false;
    }
    for msg in [
        layout_two_panes_active_right(),
        blocks_at(&[(10, Some(12)), (12, None)]),
        block_band_screen(1, 10, Some(false), 0),
    ] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.config.mouse = true;

    assert!(view.handle_mouse_down((3, 0), false));
    view.handle_mouse_up(Some((3, 0)));
    view.pump_headless();
    assert_eq!(pane_commands(&sent.lock().unwrap()), vec![Command::SelectPaneId { id: 1 }]);
    assert_eq!(view.state.active_pane(), Some(2));
    assert_eq!(view.block_pick, None);
    assert_eq!(view.mode.mode(), InputMode::Normal);

    tx.send(LinkEvent::Message(Box::new(focused))).unwrap();
    view.pump_headless();
    assert_eq!(view.state.active_pane(), Some(1));
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 0)));
}

#[test]
fn a_pending_block_band_pick_is_discarded_if_the_blocks_or_mode_change() {
    for blocks_change in [true, false] {
        let (mut view, tx, _) = harness();
        for msg in [
            layout_two_panes_active_right(),
            blocks_at(&[(0, Some(2)), (2, None)]),
            block_band_screen(1, 0, Some(false), 0),
        ] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.config.mouse = true;
        assert!(view.handle_mouse_down((3, 0), false));
        view.pump_headless();
        assert!(view.pending_block_pick.is_some());

        if blocks_change {
            tx.send(LinkEvent::Message(Box::new(blocks_at(&[(0, None)])))).unwrap();
            view.pump_headless();
        } else {
            view.handle_key(Key::Escape, Mods::NONE);
            assert_ne!(view.mode.mode(), InputMode::Normal);
        }
        assert!(view.pending_block_pick.is_none());
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        assert_eq!(view.state.active_pane(), Some(1));
        assert_eq!(view.block_pick, None);
    }
}

#[test]
fn entering_the_mode_picks_the_newest_block() {
    // 방금 친 명령의 출력을 집으려는 것이 첫 쓰임이다 — 목록의 끝에서 시작한다.
    let (mut view, _sent) = view_with_blocks(&[(0, Some(2)), (2, None)], 0);
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 1)));
}

#[test]
fn a_pane_without_shell_integration_says_so_instead_of_entering() {
    // ⚠ 제보가 먼저 물은 것이다: 셸 통합이 없는 패널(`cmd.exe`)에는 블록이 하나도 없다.
    //   그때 모드에 들어가면 배지만 켜진 채 키가 통째로 죽어 "고장"으로 보인다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), screen_from(0)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.mode.mode(), InputMode::Normal, "빈 목록으로 모드에 들어갔다");
    assert_eq!(view.block_pick, None);
    let flash = view.flash.as_ref().expect("아무 말도 안 했다 — 조용한 무반응이 제일 나쁘다");
    assert!(
        flash.text.contains("OSC 133"),
        "이유(셸 통합)를 안 말한다: {}",
        flash.text
    );
}

// ── 블록 선택 ② Claude 패널의 턴(pytmux-21) ─────────────────────────────────
//
// 제보 그대로다: *"프롬프트 하나와 그 프롬프트가 낸 출력을 한 블록으로"*. ★ 클라에는
// **새 상호작용이 없다** — 서버가 프롬프트 마커로 잡은 경계를 같은 `blocks` 메시지로
// 보내므로, 위의 고르기·강조·복사가 그대로 돈다. 여기서 재는 것은 그 사실 자체와,
// **비었을 때 뭐라고 말하는가** 다(그 한 줄만 패널 종류를 알아야 한다).

/// Claude 패널이라고 서버가 알려 온 상태 메시지(`panes_claude`).
fn claude_status() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "claude", "active": true}],
        "active_pane": 1,
        // 서버가 실제로 싣는 모양 — 문자열 상태(pytmux-588 · 종전 가짜 `true`).
        "panes_claude": [{"id": 1, "claude": "idle"}],
    }))
    .unwrap()
}

/// 서버가 보낸 **턴** 목록(`state: "turn"` · `end` 없음 — 다음 턴의 시작이 곧 끝이다).
fn turns_at(starts: &[usize]) -> ServerMessage {
    let items: Vec<serde_json::Value> = starts
        .iter()
        .map(|start| serde_json::json!({"cmd": "테스트 돌려줘", "state": "turn", "start": start}))
        .collect();
    serde_json::from_value(serde_json::json!({"t": "blocks", "pane": 1, "blocks": items})).unwrap()
}

#[test]
fn a_claude_pane_picks_and_copies_a_whole_turn() {
    // ★ **양성 오라클**이다 — 턴이 들어왔다가 아니라 그 범위가 서버로 나갔나를 잰다.
    //   턴 ⓪은 절대 행 0 에서 시작하고 다음 턴이 2 에서 시작하므로 마지막 줄은 1 이다.
    let (mut view, tx, sent) = harness();
    for msg in [layout_one_pane(), claude_status(), screen_from(0), turns_at(&[0, 2])] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    assert_eq!(view.block_pick, Some((1, 1)), "가장 최근 턴에서 시작한다");
    view.handle_key(Key::Up, Mods::NONE);
    view.handle_key(Key::Char('c'), Mods::CTRL);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let copy = out
        .iter()
        .find_map(|o| match o {
            Outgoing::Command(Command::CopyRange { pane, y0, x0, y1, x1 }) => {
                Some((*pane, *y0, *x0, *y1, *x1))
            }
            _ => None,
        })
        .expect("턴 복사 요청이 안 나갔다");
    assert_eq!(copy, (1, 0, 0, 1, 79), "턴 하나의 줄 전체가 아니다");
}

#[test]
fn an_empty_claude_pane_does_not_blame_shell_integration() {
    // ⛔ 여기서 "셸 통합(OSC 133)을 켜라"고 말하면 **고칠 수 없는 것을 고치라는 안내**다 —
    //   Claude 는 OSC 를 안 보내므로 통합을 아무리 깔아도 턴이 안 생긴다. 이 패널에서
    //   비어 있다는 것은 아직 프롬프트를 한 번도 안 보냈다는 뜻이다.
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), claude_status(), screen_from(10)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.mode.mode(), InputMode::Normal, "빈 목록으로 모드에 들어갔다");
    let flash = view.flash.as_ref().expect("아무 말도 안 했다");
    assert!(!flash.text.contains("OSC 133"), "셸 통합 탓을 했다: {}", flash.text);
    assert!(flash.text.contains("턴"), "무엇이 없는지를 안 말한다: {}", flash.text);
    assert!(!flash.text.contains("transcript"), "{}", flash.text);
}

#[test]
fn empty_claude_without_scrollback_mentions_transcript() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), claude_status(), screen_from(0)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.mode.mode(), InputMode::Normal);
    assert_eq!(view.block_pick, None);
    let flash = view.flash.as_ref().expect("아무 말도 안 했다");
    assert!(flash.text.contains("transcript"), "{}", flash.text);
}

#[test]
fn the_arrows_step_one_block_and_stop_at_the_ends() {
    let (mut view, _sent) = view_with_blocks(&[(0, Some(2)), (2, Some(4)), (4, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.block_pick, Some((1, 2)), "끝에서 시작한다");
    view.handle_key(Key::Up, Mods::NONE);
    view.handle_key(Key::Up, Mods::NONE);
    assert_eq!(view.block_pick, Some((1, 0)));
    // 목록 끝에서 더 눌러도 자리는 그대로다(그리고 다시 그리지 않는다).
    assert!(!view.handle_key(Key::Up, Mods::NONE), "무효 입력에 repaint 를 걸었다");
    assert_eq!(view.block_pick, Some((1, 0)));
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.block_pick, Some((1, 1)));
}

#[test]
fn block_arrows_send_scroll_for_offscreen_prompts_only() {
    let (mut view, tx, sent) =
        view_with_blocks_tx(&[(5, None), (10, None), (13, None), (14, None)], 10);
    tx.send(LinkEvent::Message(Box::new(scrolled_screen(10, 4)))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(base::Action::SelectBlocks);

    view.handle_key(Key::Up, Mods::NONE);
    view.handle_key(Key::Up, Mods::NONE);
    assert_eq!(view.block_pick, Some((1, 1)));
    view.pump_headless();
    assert!(scroll_deltas(&sent).is_empty());

    view.handle_key(Key::Up, Mods::NONE);
    for _ in 0..3 {
        view.handle_key(Key::Down, Mods::NONE);
    }
    assert_eq!(view.block_pick, Some((1, 3)));
    view.pump_headless();
    assert_eq!(scroll_deltas(&sent), vec![(Some(1), Some(5)), (Some(1), Some(-4))]);
}

#[test]
fn scroll_b_selects_the_block_containing_the_top_row() {
    let (mut view, tx, _sent) = view_with_blocks_tx(&[(2, Some(8)), (12, None)], 8);
    view.mode.enter_scroll();
    view.handle_key(Key::Char('b'), Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Scroll);
    assert_eq!(view.block_pick, None);

    tx.send(LinkEvent::Message(Box::new(scrolled_screen(5, 10)))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Char('b'), Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 0)));
}

#[test]
fn leaving_the_mode_drops_the_pick() {
    // 강조가 남아 있으면 "아직 고르는 중"이라고 말하는데 키는 이미 패널로 간다.
    let (mut view, _sent) = view_with_blocks(&[(0, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert!(view.block_pick.is_some());
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Normal);
    assert_eq!(view.block_pick, None);
    assert!(view.block_mark().is_none(), "강조가 화면에 남았다");
}

#[test]
fn an_empty_blocks_message_leaves_the_mode_like_canon() {
    // pytmux-605 — 정본 `handle_message` → `_clamp_pick` 은 빈 `blocks` 가 오면 모드째 나간다.
    // 종전 GUI 는 키 입구에서만 포커스를 봐 `[block]` 에 남아 키를 삼켰다.
    let (mut view, tx, sent) = view_with_blocks_tx(&[(0, Some(2)), (2, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.mode.mode(), InputMode::Block);
    tx.send(LinkEvent::Message(Box::new(blocks_at(&[])))).unwrap();
    view.pump_headless();
    assert_eq!(view.mode.mode(), InputMode::Normal, "빈 목록인데 [block] 에 남았다");
    assert_eq!(view.block_pick, None);
    assert!(view.mode.mode().badge().is_none(), "[block] 배지가 남았다");
    // 모드가 풀렸으니 글자는 다시 패널로 간다(삼키지 않는다).
    sent.lock().unwrap().clear();
    view.handle_key(Key::Char('z'), Mods::NONE);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Input(b) if b == b"z")),
        "모드가 풀렸는데 키가 패널로 안 갔다: {out:?}"
    );
}

#[test]
fn a_shrunk_blocks_message_folds_the_pick_to_the_last_block() {
    // pytmux-605 관문 ② — `index >= count` 면 마지막 블록으로(정본과 같은 값).
    let (mut view, tx, _sent) =
        view_with_blocks_tx(&[(0, Some(2)), (2, Some(4)), (4, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.block_pick, Some((1, 2)));
    tx.send(LinkEvent::Message(Box::new(blocks_at(&[(0, None)])))).unwrap();
    view.pump_headless();
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 0)), "줄어든 목록의 마지막으로 안 접혔다");
}

#[test]
fn ctrl_c_asks_the_server_for_the_whole_block() {
    // ★ **양성 오라클**이다 — 무엇이 안 나갔나가 아니라 무슨 범위가 나갔나를 잰다.
    //   블록 ⓪은 절대 행 0..2 이고 `end` 는 다음 프롬프트 행이라 마지막 줄은 1 이다.
    let (mut view, sent) = view_with_blocks(&[(0, Some(2)), (2, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    view.handle_key(Key::Up, Mods::NONE);
    view.handle_key(Key::Char('c'), Mods::CTRL);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let copy = out
        .iter()
        .find_map(|o| match o {
            Outgoing::Command(Command::CopyRange { pane, y0, x0, y1, x1 }) => {
                Some((*pane, *y0, *x0, *y1, *x1))
            }
            _ => None,
        })
        .expect("복사 요청이 안 나갔다");
    assert_eq!(copy, (1, 0, 0, 1, 79), "줄 전체(0열~폭 끝)가 아니거나 행이 어긋난다");
}

fn take_block_copies(sent: &Sent) -> Vec<(i64, usize, u16, usize, u16)> {
    std::mem::take(&mut *sent.lock().unwrap())
        .into_iter()
        .filter_map(|out| match out {
            Outgoing::Command(Command::CopyRange { pane, y0, x0, y1, x1 }) => {
                Some((pane, y0, x0, y1, x1))
            }
            _ => None,
        })
        .collect()
}

#[test]
fn block_copy_keys_send_whole_prompt_and_response_rows() {
    let (mut view, tx, sent) = harness();
    let blocks = serde_json::from_value(serde_json::json!({
        "t": "blocks", "pane": 1,
        "blocks": [{"cmd": "테스트 돌려줘", "state": "turn", "start": 4, "body": 6, "end": 9}]
    }))
    .unwrap();
    for msg in [layout_one_pane(), claude_status(), screen_from(5), blocks] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    for (key, rows) in [('y', (4, 8)), ('p', (4, 5)), ('r', (6, 8))] {
        assert!(view.handle_key(Key::Char(key), Mods::NONE));
        view.pump_headless();
        assert_eq!(take_block_copies(&sent), vec![(1, rows.0, 0, rows.1, 79)], "{key}");
        assert_eq!(view.mode.mode(), InputMode::Block);
    }
}

#[test]
fn partial_block_copy_without_a_boundary_only_notifies() {
    let (mut view, sent) = view_with_blocks(&[(0, None)], 0);
    assert!(view.apply_action_for_test(base::Action::SelectBlocks));
    for key in ['p', 'r'] {
        let notices = view.state.notices().len();
        assert!(view.handle_key(Key::Char(key), Mods::NONE));
        view.pump_headless();
        assert!(take_block_copies(&sent).is_empty());
        assert_eq!(view.state.notices().len(), notices + 1);
        assert_eq!(
            view.state.notices().next().unwrap().text,
            t("이 블록은 프롬프트와 응답의 경계를 모릅니다")
        );
    }
}

#[test]
fn right_click_on_a_block_body_opens_its_copy_menu() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2)), (2, Some(4))], 0);
    view.config.mouse = true;

    assert!(view.handle_right_mouse_down(Some((79, 1))));
    assert_eq!(view.block_pick, Some((1, 0)));
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert!(view.block_copy_menu.is_some());
    view.handle_mouse_up(Some((79, 1)));
    assert!(view.block_copy_menu.is_some());
    view.pump_headless();
    assert!(take_block_copies(&sent).is_empty());
}

#[test]
fn the_block_menu_routes_clicks_in_the_popup_layer() {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui_core::event::{Event, ModifiersState};
    use warpui_core::presenter::DispatchedActionKind;

    warpui::App::test((), move |mut app| async move {
        let (mut view, sent) = view_with_blocks(&[(0, Some(2))], 0);
        view.config.mouse = true;
        view.note_cell_size(8., 20.);
        view.note_canvas_box_for_test(8., 60., 800., 600.);
        assert!(view.handle_right_mouse_down(Some((10, 0))));
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            let size = vec2f(800., 600.);
            presenter.invalidate(invalidation.clone(), ctx);
            let scene = presenter.build_scene(size, 1., None, ctx);
            for (_, label) in BLOCK_COPY_ITEMS {
                assert!(scene.painted_texts().any(|text| text.text == t(label)), "{label}");
            }
            let whole = BLOCK_COPY_ITEMS.iter()
                .position(|(part, _)| *part == base::block::BlockCopy::Whole)
                .unwrap();
            let item = scene.painted_texts()
                .find(|text| text.text == t(BLOCK_COPY_ITEMS[whole].1))
                .unwrap();
            let item_pos = vec2f(item.bounds.origin_x() + 1., item.bounds.center().y());
            let left_down = |position| Event::LeftMouseDown {
                position,
                modifiers: ModifiersState::default(),
                click_count: 1,
                is_first_mouse: false,
            };
            let down = presenter.dispatch_event(left_down(item_pos), ctx);
            assert!(down.handled && down.actions.is_empty(), "메뉴 밖 누름으로 처리됐다");
            let up = presenter.dispatch_event(
                Event::LeftMouseUp { position: item_pos, modifiers: ModifiersState::default() },
                ctx,
            );
            let [action] = up.actions.as_slice() else { panic!("클릭 액션이 하나가 아니다") };
            let DispatchedActionKind::Typed(action) = &action.kind else { panic!("메뉴 액션이 없다") };
            let action = action.as_ref().as_any().downcast_ref::<ViewAction>().unwrap();
            assert!(matches!(action, ViewAction::PanelClick(base::PanelTarget::Row(row)) if *row == whole));
            handle.update(ctx, |v, vc| {
                v.handle_action(action, vc);
                v.pump_headless();
                assert!(v.block_copy_menu.is_none());
                assert!(v.handle_right_mouse_down(Some((10, 0))));
            });
            assert_eq!(take_block_copies(&sent), vec![(1, 0, 0, 1, 79)]);

            presenter.invalidate(invalidation, ctx);
            let _ = presenter.build_scene(size, 1., None, ctx);
            let outside = presenter.dispatch_event(left_down(vec2f(2., 2.)), ctx);
            let [action] = outside.actions.as_slice() else { panic!("바깥 누름 액션이 하나가 아니다") };
            let DispatchedActionKind::Typed(action) = &action.kind else { panic!("닫기 액션이 없다") };
            let action = action.as_ref().as_any().downcast_ref::<ViewAction>().unwrap();
            assert!(matches!(action, ViewAction::DismissBlockCopyMenu));
            handle.update(ctx, |v, vc| {
                v.handle_action(action, vc);
                v.pump_headless();
                assert!(v.block_copy_menu.is_none());
            });
            assert!(take_block_copies(&sent).is_empty());
        })
    });
}

#[test]
fn the_block_menu_copies_the_response_by_click_or_enter() {
    let (mut view, tx, sent) = harness();
    let blocks = serde_json::from_value(serde_json::json!({
        "t": "blocks", "pane": 1,
        "blocks": [{"cmd": "테스트 돌려줘", "state": "turn", "start": 4, "body": 6, "end": 9}]
    }))
    .unwrap();
    for msg in [layout_one_pane(), claude_status(), screen_from(5), blocks] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    let response = BLOCK_COPY_ITEMS.iter().position(|(part, _)| {
        *part == base::block::BlockCopy::Response
    }).unwrap();

    assert!(view.handle_right_mouse_down(Some((10, 1))));
    assert!(view.panel_click(base::PanelTarget::Row(response)));
    assert!(view.block_copy_menu.is_none());
    view.pump_headless();
    assert_eq!(take_block_copies(&sent), vec![(1, 6, 0, 8, 79)]);

    assert!(view.handle_right_mouse_down(Some((10, 1))));
    for _ in 0..response {
        assert!(view.handle_key(Key::Down, Mods::NONE));
    }
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(view.block_copy_menu.is_none());
    view.pump_headless();
    assert_eq!(take_block_copies(&sent), vec![(1, 6, 0, 8, 79)]);
}

#[test]
fn the_block_menu_only_notifies_for_partial_copy_without_a_boundary() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2))], 0);
    view.config.mouse = true;

    for part in [base::block::BlockCopy::Prompt, base::block::BlockCopy::Response] {
        let row = BLOCK_COPY_ITEMS.iter().position(|(item, _)| *item == part).unwrap();
        let notices = view.state.notices().len();
        assert!(view.handle_right_mouse_down(Some((10, 0))));
        assert!(view.panel_click(base::PanelTarget::Row(row)));
        view.pump_headless();
        assert!(take_block_copies(&sent).is_empty());
        assert_eq!(view.state.notices().len(), notices + 1);
    }
}

#[test]
fn escape_or_an_outside_click_closes_the_block_menu_without_copying() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2))], 0);
    view.config.mouse = true;

    assert!(view.handle_right_mouse_down(Some((10, 0))));
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(view.block_copy_menu.is_none());
    assert_eq!(view.block_pick, Some((1, 0)));

    assert!(view.handle_right_mouse_down(Some((10, 0))));
    assert!(view.handle_mouse_down((10, 3), false));
    assert!(view.block_copy_menu.is_none());
    view.pump_headless();
    assert!(take_block_copies(&sent).is_empty());
}

#[test]
fn right_click_outside_the_block_rows_does_not_open_a_copy_menu() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2))], 0);
    view.config.mouse = true;

    view.handle_right_mouse_down(Some((10, 2)));
    assert!(view.block_copy_menu.is_none());
    assert_eq!(view.block_pick, None);
    view.pump_headless();
    assert!(take_block_copies(&sent).is_empty());
}

/// 상호작용 계약(pytmux-185)의 «제 것 아닌 키» — 블록 복사 메뉴는 `Screen` 이 아니라
/// 뷰의 덧층이라 `proto/tests/interaction.rs` 가 못 잰다. 그래서 여기서 직접 눌러 잰다.
/// 짝은 F10 메뉴의 줄(`Screen::Menu` · `Stays`)이다: 제 것 아닌 키·확정 글자는 메뉴를 안
/// 닫고, 고른 줄을 안 옮기고, **아무 데도 안 간다** — 블록 모드의 `y`·`Ctrl+C` 복사로도,
/// 패널로도 새지 않는다(메뉴가 떠 있는 동안 키는 메뉴 것이다).
#[test]
fn stray_keys_while_the_block_menu_is_open_keep_it_and_leak_nowhere() {
    let (mut view, sent) = view_with_blocks(&[(0, Some(2))], 0);
    view.config.mouse = true;
    assert!(view.handle_right_mouse_down(Some((10, 0))));
    assert!(view.handle_key(Key::Down, Mods::NONE));
    view.pump_headless();
    sent.lock().unwrap().clear();

    for (key, mods) in [
        (Key::Char('a'), Mods::NONE),
        (Key::Char('y'), Mods::NONE),
        (Key::Char('p'), Mods::NONE),
        (Key::Char('c'), Mods::CTRL),
        (Key::Left, Mods::NONE),
        (Key::Tab, Mods::NONE),
        (Key::Function(5), Mods::NONE),
        (Key::Function(10), Mods::NONE),
    ] {
        view.handle_key(key, mods);
        view.pump_headless();
        let menu = view.block_copy_menu.as_ref().unwrap_or_else(|| panic!("{key:?} 가 메뉴를 닫았다"));
        assert_eq!(menu.selected, 1, "{key:?} 가 고른 줄을 옮겼다");
        assert_eq!(view.screens.top(), None, "{key:?} 가 판을 열었다");
        let out = std::mem::take(&mut *sent.lock().unwrap());
        assert!(out.is_empty(), "{key:?} 가 무언가를 보냈다: {out:?}");
    }
    view.handle_typed("가");
    view.pump_headless();
    assert!(view.block_copy_menu.is_some(), "확정 글자가 메뉴를 닫았다");
    let out = std::mem::take(&mut *sent.lock().unwrap());
    assert!(out.is_empty(), "확정 글자가 새어 나갔다: {out:?}");
    assert_eq!(view.mode.mode(), InputMode::Block);
}

#[test]
fn the_block_copy_menu_waits_until_its_pane_is_focused() {
    let (mut view, tx, sent) = harness();
    let mut focused = layout_two_panes_active_right();
    if let ServerMessage::Layout(layout) = &mut focused {
        layout.active = 1;
        layout.panes[0].active = true;
        layout.panes[1].active = false;
    }
    for msg in [
        layout_two_panes_active_right(),
        blocks_at(&[(10, Some(12))]),
        block_band_screen(1, 10, Some(false), 0),
    ] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    sent.lock().unwrap().clear();

    assert!(view.handle_right_mouse_down(Some((3, 1))));
    view.pump_headless();
    assert_eq!(pane_commands(&sent.lock().unwrap()), vec![Command::SelectPaneId { id: 1 }]);
    assert!(view.block_copy_menu.is_none());
    assert_eq!(view.block_pick, None);

    tx.send(LinkEvent::Message(Box::new(focused))).unwrap();
    view.pump_headless();
    assert!(view.block_copy_menu.is_some());
    assert_eq!(view.block_pick, Some((1, 0)));
}

#[test]
fn shifted_block_arrows_select_copy_and_shrink_a_range() {
    let (mut view, sent) =
        view_with_blocks(&[(0, Some(1)), (1, Some(2)), (2, Some(3)), (3, None)], 0);
    assert!(view.select_block(1, 0));
    for _ in 0..2 {
        assert!(view.handle_key(Key::ShiftDown, Mods::NONE));
    }
    assert_eq!(view.block_pick, Some((1, 2)));
    assert_eq!(view.block_selection_indices(2), (0, 2));
    let mark = view.block_mark().unwrap();
    assert_eq!((mark.y, mark.h), (0, 3));

    for (key, mods) in [('y', Mods::NONE), ('c', Mods::CTRL)] {
        assert!(view.handle_key(Key::Char(key), mods));
        view.pump_headless();
        assert_eq!(take_block_copies(&sent), vec![(1, 0, 0, 2, 79)]);
    }
    for key in ['p', 'r'] {
        // 하네스의 링크가 재접속을 포기하면 「연결 종료」 알림이 섞여 들어온다(시각은 경합) —
        // 그래서 전체 개수가 아니라 **이 문구**의 개수를 잰다.
        let range_notices = |v: &SessionView| {
            v.state.notices().filter(|n| n.text == t("범위에서는 전체 복사만 됩니다")).count()
        };
        let notices = range_notices(&view);
        assert!(view.handle_key(Key::Char(key), Mods::NONE));
        view.pump_headless();
        assert!(take_block_copies(&sent).is_empty());
        assert_eq!(range_notices(&view), notices + 1);
    }

    assert!(view.handle_key(Key::ShiftUp, Mods::NONE));
    assert_eq!(view.block_selection_indices(1), (0, 1));
    assert_eq!(view.block_mark().unwrap().h, 2);
    assert!(view.handle_key(Key::Down, Mods::NONE));
    assert_eq!(view.block_pick, Some((1, 2)));
    assert_eq!(view.block_anchor, None);
    assert!(view.handle_key(Key::Char('y'), Mods::NONE));
    view.pump_headless();
    assert_eq!(take_block_copies(&sent), vec![(1, 2, 0, 2, 79)]);

    assert!(view.handle_key(Key::ShiftUp, Mods::NONE));
    let mark = view.block_mark().unwrap();
    assert_eq!((mark.y, mark.h), (1, 2));
    assert!(view.handle_key(Key::Char('y'), Mods::NONE));
    view.pump_headless();
    assert_eq!(take_block_copies(&sent), vec![(1, 1, 0, 2, 79)]);
}

#[test]
fn slash_search_sends_the_selected_block_rows() {
    let (mut view, sent) = view_with_blocks(&[(20, Some(24)), (24, Some(28))], 20);
    for (extend, expected) in [(false, Some((24, 27))), (true, Some((20, 27)))] {
        assert!(view.select_block(1, 1));
        if extend {
            assert!(view.handle_key(Key::ShiftUp, Mods::NONE));
        }
        assert!(view.handle_key(Key::Char('/'), Mods::NONE));
        assert_eq!(view.screens.asking(), Some(Prompt::SearchScrollback));
        assert!(view.handle_typed("needle"));
        assert!(view.handle_key(Key::Enter, Mods::NONE));
        assert_eq!(view.mode.mode(), InputMode::Scroll);
        view.pump_headless();
        let mut out = sent.lock().unwrap();
        let searches: Vec<_> = out.drain(..).filter_map(|outgoing| match outgoing {
            Outgoing::Command(Command::Search { query, down, range }) => Some((query, down, range)),
            _ => None,
        }).collect();
        assert_eq!(searches, vec![(Some("needle".into()), false, expected)]);
    }

    assert!(view.select_block(1, 1));
    assert!(view.handle_key(Key::Char('/'), Mods::NONE));
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(view.handle_key(Key::Char('/'), Mods::NONE));
    assert!(view.handle_typed("pane"));
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    view.pump_headless();
    let out = sent.lock().unwrap();
    let searches: Vec<_> = out.iter().filter_map(|outgoing| match outgoing {
        Outgoing::Command(Command::Search { query, down, range }) => Some((query.as_deref(), *down, *range)),
        _ => None,
    }).collect();
    assert_eq!(searches, vec![(Some("pane"), false, None)]);
}

#[test]
fn ctrl_c_outside_the_mode_still_interrupts_the_pane() {
    // ⛔ 이 줄이 무너지면 패널 안 프로그램을 끊을 길이 사라진다(제보의 ⚠ 그대로).
    //   **양성 오라클**이다 — "블록 복사가 안 나갔다"가 아니라 0x03 이 실제로 나갔나를 잰다.
    let (mut view, sent) = view_with_blocks(&[(0, None)], 0);
    assert_eq!(view.mode.mode(), InputMode::Normal);
    view.handle_key(Key::Char('c'), Mods::CTRL);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Input(b) if b == &vec![0x03])),
        "평소 모드의 Ctrl+C 가 인터럽트로 안 갔다: {out:?}"
    );
}

#[test]
fn the_highlight_covers_the_block_rows_inside_the_viewport() {
    // 블록 ①은 절대 행 2..3, 뷰포트는 0 에서 시작하는 4행이라 캔버스 행 2~3 이다.
    let (mut view, _sent) = view_with_blocks(&[(0, Some(2)), (2, Some(4))], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    let mark = view.block_mark().expect("강조가 없다");
    assert_eq!((mark.x, mark.y, mark.w, mark.h), (0, 2, 80, 2));
}

#[test]
fn a_block_taller_than_the_screen_is_clipped_not_spilled() {
    // 수백 줄짜리 빌드 로그가 흔하다. 안 자르면 강조가 패널 밖·크롬 위에 그려진다.
    let (mut view, _sent) = view_with_blocks(&[(0, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    let mark = view.block_mark().expect("강조가 없다");
    assert_eq!(mark.y, 0);
    assert_eq!(mark.h, 4, "패널 높이(4행)를 넘겼다");
}

#[test]
fn a_block_scrolled_off_the_screen_draws_nothing() {
    // 화면 밖이면 그릴 것이 없다 — 그렇다고 선택이 풀린 것은 아니다.
    let (mut view, _sent) = view_with_blocks(&[(0, Some(2)), (100, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.block_pick, Some((1, 1)), "선택 자체는 살아 있어야 한다");
    assert!(view.block_mark().is_none(), "화면 밖 블록을 그렸다");
}

#[test]
fn an_open_panel_hides_the_highlight() {
    // 판이 떠 있는 동안 키는 그 판의 것이다 — 강조가 남으면 거짓말이 된다
    // (`cursor_cell` 과 같은 규칙).
    let (mut view, _sent) = view_with_blocks(&[(0, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert!(view.block_mark().is_some());
    view.screens.open(Screen::Keys);
    assert!(view.block_mark().is_none());
}

#[test]
fn moving_the_focus_to_another_pane_ends_the_selection() {
    // 블록 목록은 패널마다 따로다 — 모드를 붙잡고 있으면 `↑`/`↓` 가 안 보이는 패널의
    // 블록을 옮기고 `Ctrl+C` 만 엉뚱한 글을 담는다(화면에는 아무 반응이 없다).
    let (mut view, tx, _sent) = view_with_blocks_tx(&[(0, Some(2)), (2, None)], 0);
    view.apply_action_for_test(base::Action::SelectBlocks);
    assert_eq!(view.block_pick, Some((1, 1)));
    // 서버가 다른 패널을 활성으로 알려 온다(분할 뒤 포커스 이동).
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 80, "rows": 4, "active": 2,
            "panes": [
                {"id": 1, "x": 0, "y": 0, "w": 40, "h": 4, "title": "sh", "active": false},
                {"id": 2, "x": 40, "y": 0, "w": 40, "h": 4, "title": "sh", "active": true}
            ]
        }))
        .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    assert!(view.block_mark().is_none(), "안 보는 패널의 강조가 남았다");
    // 다음 키에서 모드가 풀린다(그림은 이미 사실과 맞다).
    view.handle_key(Key::Up, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Normal);
    assert_eq!(view.block_pick, None);
}

// ── 세션 이름 제자리 편집(pytmux-3) ──────────────────────────────────────────
//
// 제보: *"세션 이름을 클릭하면 그 자리에서 바로 글자를 고쳐 리네임할 수 있어야 한다"* —
// **인라인 편집**이지 이름 묻는 판을 띄우라는 것이 아니다.
//
// ⚠ 값을 만드는 헬퍼(`base::SessionEdit`)만 재면 **그 값을 쓰는 배선을 지워도 통과한다**
// (루트 CLAUDE.md 의 «공허 통과»). 그래서 여기서는 넷을 잰다: 자리가 **실제로 그려지는가**
// · 클릭이 **편집을 여는가** · 편집 중 키가 **패널로 안 새는가** · Enter 가
// **`rename_session` 을 큐에 넣는가**.

/// `#S` 가 화면에 있는 뷰 — 기본 `status-left` 는 `" "` 라 그 글자가 **없는 것이 기본**이다.
fn view_with_session_name(name: &str) -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    view.config.status_left = " #S ".to_owned();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(
        serde_json::from_value(serde_json::json!({
            "t": "status", "session": name,
            "windows": [{"index": 0, "name": "하나", "active": true}]
        }))
        .unwrap(),
    )))
    .unwrap();
    view.pump_headless();
    (view, sent)
}

fn click_session_name(view: &mut SessionView) -> bool {
    view.chrome_click(base::chrome::ClickTarget::SessionName)
}

/// 상태줄이 그린 글자 — **여백을 턴다.** 편집칸은 글자마다 자기 엘리먼트를 갖고(누른
/// 자리로 커서를 옮기려고), `debug_text_content` 는 엘리먼트 사이에 칸을 끼운다.
fn status_letters(view: &SessionView) -> String {
    view.render_status()
        .debug_text_content()
        .expect("상태줄이 글자를 안 담았다")
        .split_whitespace()
        .collect()
}

#[test]
fn the_status_bar_actually_draws_the_session_name_it_can_edit() {
    // ★ **그려지는지**부터 잰다. 아래 오라클들은 클릭 대상을 이름으로 부르는데, 그
    //   자리가 화면에 없으면 사람은 누를 수 없다 — 그때도 전부 초록이 된다.
    let (view, _sent) = view_with_session_name("놀이터");
    let drawn = status_letters(&view);
    assert!(drawn.contains("놀이터"), "상태줄에 세션 이름이 없다: {drawn:?}");
}

#[test]
fn clicking_the_session_name_opens_an_edit_box_in_place_not_a_prompt() {
    let (mut view, _sent) = view_with_session_name("놀이터");
    assert!(click_session_name(&mut view), "클릭이 아무 일도 안 했다");
    assert_eq!(
        view.session_edit_for_test(),
        Some(("놀이터".to_owned(), 3)),
        "지금 이름이 안 실렸거나 커서가 끝이 아니다"
    );
    // ⛔ 제보의 핵심 — **판을 안 띄운다.** 이름 묻는 화면이 뜨면 그건 종전의 `RenameTab`
    //    동선이고, 제보는 그것을 하지 말라고 한 것이다.
    assert!(view.screens.top().is_none(), "판이 떴다 — 제자리 편집이 아니다");
    // 편집 중인 글자가 **그 자리에** 그려진다(입력칸이 어디 있는지 보여야 한다).
    view.handle_key(Key::Char('2'), Mods::NONE);
    let drawn = status_letters(&view);
    assert!(drawn.contains("놀이터2"), "편집칸이 친 글자를 안 보인다: {drawn:?}");
}

#[test]
fn keys_typed_while_renaming_never_reach_the_pane() {
    // ⛔ 판을 안 띄우므로 화면 스택이 비어 있다 — 키 라우팅 분기가 빠지면 친 글자가
    //    그대로 셸에 찍힌다(제보자가 보게 되는 것은 "리네임이 안 되고 셸이 어지럽다").
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    for key in [Key::Char('x'), Key::Backspace, Key::Left, Key::Char('y')] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    // `dev` → x(끝에) → Backspace → ←(커서를 `v` 앞으로) → y = `deyv`.
    assert_eq!(
        view.session_edit_for_test(),
        Some(("deyv".to_owned(), 3)),
        "편집이 커서를 안 따라갔다"
    );
    assert!(
        sent.lock().unwrap().is_empty(),
        "편집 중 키가 서버로 샜다: {:?}",
        sent.lock().unwrap()
    );
}

#[test]
fn enter_queues_the_rename_the_server_already_understands() {
    // 커밋은 `rename_session` — 서버에 이미 있던 명령이다(disposition FULL).
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    for key in [Key::Char('2'), Key::Enter] {
        view.handle_key(key, Mods::NONE);
        view.pump_headless();
    }
    assert_eq!(
        *sent.lock().unwrap(),
        vec![Outgoing::Command(Command::RenameSession {
            name: "dev2".to_owned()
        })],
    );
    assert!(view.session_edit_for_test().is_none(), "커밋 뒤에도 편집칸이 남았다");
}

#[test]
fn escape_leaves_the_name_alone() {
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    view.handle_key(Key::Char('2'), Mods::NONE);
    view.handle_key(Key::Escape, Mods::NONE);
    view.pump_headless();
    assert!(view.session_edit_for_test().is_none());
    assert!(sent.lock().unwrap().is_empty(), "취소했는데 무언가 나갔다");
    // 취소한 뒤에는 키가 **다시 패널의 것**이다 — 안 그러면 편집칸이 유령으로 남는다.
    view.handle_key(Key::Char('a'), Mods::NONE);
    view.pump_headless();
    assert_eq!(*sent.lock().unwrap(), vec![Outgoing::Input(b"a".to_vec())]);
}

#[test]
fn the_same_name_is_not_worth_a_round_trip() {
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty(), "안 바뀐 이름을 보냈다");
    // 빈 이름도 마찬가지다(다 지우고 Enter).
    click_session_name(&mut view);
    for _ in 0..3 {
        view.handle_key(Key::Backspace, Mods::NONE);
    }
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty(), "빈 이름을 보냈다");
}

#[test]
fn confirmed_korean_lands_in_the_box_instead_of_the_shell() {
    // ★ 한글은 **키가 아니라 확정 문자열**로 온다(`on_typed_characters`). 그 갈래가
    //   빠지면 영문은 되는데 한글만 셸로 새서, 증상이 "한글로는 리네임이 안 된다"가 된다.
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    assert!(view.handle_typed("놀이터"), "확정 글자를 아무도 안 받았다");
    view.pump_headless();
    assert_eq!(
        view.session_edit_for_test().map(|(t, _)| t),
        Some("dev놀이터".to_owned())
    );
    assert!(sent.lock().unwrap().is_empty(), "확정 글자가 패널로 샜다");
}

#[test]
fn there_is_nothing_to_click_when_the_format_hides_the_session_name() {
    // ⛔ 기본 `status-left` 는 두 클라 모두 `" "` 다 — `#S` 를 넣지 않은 사람에게는
    //    **누를 자리 자체가 없고 아무 일도 안 일어나는 것이 정상**이다(제보의 ⛔).
    let (mut view, _sent) = view_with_session_name("dev");
    view.config.status_left = " ".to_owned();
    assert!(!click_session_name(&mut view), "없는 자리가 편집을 열었다");
    assert!(view.session_edit_for_test().is_none());
}

#[test]
fn an_edit_box_that_lost_its_spot_stops_swallowing_keys() {
    // ⛔ 편집 중에 `#S` 자리가 사라지면(형식이 바뀌었다·세션 이름이 비었다) 보이지도
    //    않는 입력칸이 키를 계속 삼켜 **패널이 먹통**이 된다.
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    view.config.status_left = " ".to_owned();
    view.handle_key(Key::Char('a'), Mods::NONE);
    view.pump_headless();
    assert!(view.session_edit_for_test().is_none(), "유령 입력칸이 남았다");
    assert_eq!(*sent.lock().unwrap(), vec![Outgoing::Input(b"a".to_vec())]);
}

#[test]
fn clicking_a_letter_while_editing_only_moves_the_cursor() {
    let (mut view, _sent) = view_with_session_name("놀이터");
    click_session_name(&mut view);
    assert!(view.chrome_click(base::chrome::ClickTarget::SessionCursor(1)));
    assert_eq!(view.session_edit_for_test(), Some(("놀이터".to_owned(), 1)));
    // 그 자리에 글자를 끼운다 — 커서가 안 옮겨졌으면 끝에 붙는다.
    view.handle_key(Key::Char('x'), Mods::NONE);
    assert_eq!(
        view.session_edit_for_test().map(|(t, _)| t),
        Some("놀x이터".to_owned())
    );
}

#[test]
fn the_session_name_can_be_edited_from_the_right_hand_format_too() {
    // `#S` 를 `status-right` 에 둔 설정도 같은 자리를 얻는다(파이썬과 같다).
    let (mut view, _sent) = view_with_session_name("dev");
    view.config.status_left = " ".to_owned();
    view.config.status_right = " #S ".to_owned();
    assert!(click_session_name(&mut view));
    assert_eq!(view.session_edit_for_test(), Some(("dev".to_owned(), 3)));
    let drawn = status_letters(&view);
    assert!(drawn.contains("dev"), "오른쪽 세션 이름이 안 그려졌다: {drawn:?}");
}

#[test]
fn the_drawn_session_name_is_actually_wrapped_in_a_click_target() {
    // ★ 위 오라클들은 `chrome_click` 을 **직접** 부른다 — 그리기가 그 자리를 클릭
    //   대상으로 안 감싸도 전부 초록이다(마우스 히트테스트는 레이아웃을 요구해 창
    //   없이 못 세운다). 그래서 이 한 자리는 소스로 잰다 — 위 `on_marked_text` 오라클과
    //   같은 종류다.
    let body = SESSION_VIEW_SRC
        .split_once("    fn render_session_run(")
        .expect("`render_session_run` 을 못 찾았다 — 옮겼으면 이 오라클도 옮길 것")
        .1;
    for needle in [
        "ClickTarget::SessionName",
        "ClickTarget::SessionCursor",
        "clickable_status(",
    ] {
        assert!(
            body.contains(needle),
            "세션 이름을 그리면서 `{needle}` 를 안 쓴다 — 화면에 글자는 있는데 눌리지 않는다"
        );
    }
    // 그리고 그 함수를 **부르는 자리**가 양쪽 형식에 다 있어야 한다.
    let left = SESSION_VIEW_SRC
        .split_once("    fn render_status_left(")
        .expect("`render_status_left` 를 못 찾았다")
        .1;
    assert!(
        left.contains("self.render_session_run("),
        "`status-left` 의 `#S` 가 누를 자리로 안 그려진다"
    );
    let status = SESSION_VIEW_SRC
        .split_once("    fn render_status(&self)")
        .expect("`render_status` 를 못 찾았다")
        .1;
    assert!(
        status.contains("self.render_session_run("),
        "`status-right` 의 `#S` 가 누를 자리로 안 그려진다"
    );
}

#[test]
fn a_panel_on_screen_keeps_the_edit_box_from_opening_behind_it() {
    // ⚠ 상태줄은 판 **뒤에서도** 눌린다. 그때 편집칸을 열면 키는 판의 것이라(core 규칙)
    //    글자를 못 받는 입력칸이 남는다 — 사용자에게는 "리네임이 먹통"으로 보인다.
    let (mut view, _sent) = view_with_session_name("dev");
    view.screens.open(base::screens::Screen::Commands);
    assert!(!click_session_name(&mut view), "판 뒤에서 편집칸이 열렸다");
    assert!(view.session_edit_for_test().is_none());
}

#[test]
fn the_canvas_takes_the_leftover_and_the_status_bar_stays_on_the_floor() {
    // ★ `pytmux-162`. 캔버스 격자가 못 채운 아래 빈 높이를 **캔버스가** 받도록 바꿨다
    //   (종전에는 그 자리를 빈 위젯이 먹었고, 그래서 테두리 상자만 그 위에서 끝났다).
    //   ⛔ 그 바꿈이 **상태줄을 밀면** 고친 것보다 나쁘다 — 창 바닥에 그대로 있어야 한다.
    //   ⚠ 선 자체는 여기서 못 잰다(시험 글꼴은 칸 폭이 0이라 오버레이가 안 그린다) —
    //     그 산수는 `splitter_tests.rs` 가, 그림은 라이브 스크린샷이 잡는다.
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap();
    let boxes = painted_boxes(vec![layout_one_pane(), screen], &[]);
    let canvas = painted_y(&boxes, "HELLO-ORACLE").expect("캔버스가 안 그려졌다");
    // 상태줄은 **날짜 run** 이 짚는다 — 머신 이름·시각과 달리 모양이 고정이다
    // (`looks_like_a_date` 문서).
    let status = boxes
        .iter()
        .find(|(t, _)| looks_like_a_date(t))
        .map(|(_, y)| *y)
        .expect("상태줄이 안 그려졌다");
    // 창은 이 하네스에서 600 높이다(`painted_scene_setup`).
    assert!(
        status > canvas + 300.,
        "캔버스와 상태줄 사이에 잴 만한 빈 높이가 없다 — 이 오라클이 공허하다: {boxes:?}"
    );
    assert!(
        (560.0..600.0).contains(&status),
        "상태줄이 창 바닥을 떠났다(밀렸거나 창 밖으로 나갔다): {status} {boxes:?}"
    );
    assert!(
        canvas < 100.,
        "캔버스가 위에서 밀려 내려왔다 — 빈 높이가 위로 갔다: {canvas}"
    );
}

// ── 판 폭은 내용을 안 따라간다 (pytmux-158) ─────────────────────────────────
//
// ⚠ **글자로는 이 결함을 못 잰다.** 시험 폰트는 빈 `Line` 을 돌려줘 글자 폭이 전부 0
// 이다(위 「그리기 오라클」 절 머리말) — `:ncd` 에 아무리 긴 이름을 넣어도 여기서는 판이
// 안 넓어진다. 그런데 결함의 자리는 글자가 아니라 **사슬**이다: 「줄 하나가 판보다 넓으면
// 판이 그만큼 넓어진다」. 그 사슬은 폭을 **아는** 상자로 그대로 세울 수 있다.
//
// 그래서 아래 뷰가 판 안쪽을 같은 모양(가로 `Flex` 한 줄 → 세로 `Flex`)으로 짓고 그 줄에
// 판보다 넓은 상자를 하나 넣은 다음, 바깥을 ⑴ 종전 방식(`ConstrainedBox::with_width`)
// ⑵ 지금 방식(`PanelBox`)으로 각각 감싸 **그려진 면의 가로 폭**을 잰다.

/// 이 오라클이 자기 면을 찾는 표식 — 배경색이 열쇠다(다른 데서 안 쓰는 값).
const PROBE_FILL: ColorU = ColorU { r: 1, g: 2, b: 3, a: 0xff };
/// 판 안쪽 폭. 실제 값(`panel_inner_width`)과 달라도 되는 이유: 재는 것은 「준 폭을
/// 지키나」이지 그 폭이 얼마냐가 아니다.
const PROBE_INNER: f32 = 300.;
/// 줄 하나가 원하는 폭 — 판보다 **넓다**(긴 파일 이름의 자리).
const PROBE_OVERFLOW: f32 = 900.;

struct PanelWidthProbe {
    /// 지금 방식(`PanelBox`)으로 감쌀까. 거짓이면 종전 방식이다.
    pinned: bool,
    /// 판 안의 줄 하나가 원하는 폭.
    row: f32,
}

impl Entity for PanelWidthProbe {
    type Event = ();
}

impl TypedActionView for PanelWidthProbe {
    type Action = ();

    fn handle_action(&mut self, _: &(), _: &mut ViewContext<Self>) {}
}

impl View for PanelWidthProbe {
    fn ui_name() -> &'static str {
        "PanelWidthProbe"
    }

    fn render(&self, _: &AppContext) -> Box<dyn Element> {
        // 판 안의 «한 줄» — 실제 목록 줄과 같은 모양이다. 가로 `Flex` 는 자기 아이에게
        // 가로 한도를 **무한대로** 주므로, 이 상자는 판보다 넓게 눕는다.
        let row = Flex::row()
            .with_main_axis_size(MainAxisSize::Min)
            .with_child(
                ConstrainedBox::new(Empty::new().finish())
                    .with_width(self.row)
                    .with_height(10.)
                    .finish(),
            )
            .finish();
        let column = Flex::column()
            .with_main_axis_size(MainAxisSize::Min)
            .with_child(row)
            .finish();
        let body = if self.pinned {
            Clipped::new(PanelBox::new(column, PROBE_INNER).finish()).finish()
        } else {
            // 종전 방식 — 한도를 **주기만** 하고 크기는 아이가 잰 값을 그대로 돌려준다.
            ConstrainedBox::new(column).with_width(PROBE_INNER).finish()
        };
        // 여백 없는 상자 하나 — 그려진 면의 폭이 곧 안쪽 폭이다.
        Container::new(body).with_background_color(PROBE_FILL).finish()
    }
}

/// 위 뷰를 한 프레임 그려 **표식 면의 가로 폭**을 돌려준다.
///
/// 창을 넉넉히 크게 잡는다 — 창이 좁으면 무엇이 폭을 정했는지(판이냐 창이냐) 갈리지 않는다.
fn probe_panel_width(pinned: bool, row: f32) -> f32 {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), move |mut app| async move {
        let (window_id, _handle) =
            app.add_window(WindowStyle::NotStealFocus, move |_| PanelWidthProbe { pinned, row });
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation {
            updated,
            ..Default::default()
        };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(1600., 600.), 1., None, ctx);
            scene
                .layers()
                .flat_map(|layer| layer.rects.iter())
                .find(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == PROBE_FILL))
                .map(|r| r.bounds.width())
                .expect("표식 면이 안 그려졌다 — 오라클이 아무것도 안 재고 있다")
        })
    })
}

#[test]
fn the_probe_reproduces_the_old_panel_widening() {
    // ★ **결함부터 재현한다.** 이 단언이 붉어지면 아래 단언들은 아무것도 증명하지 않는다
    //   (빈 오라클로 「고쳤다」를 말하는 자리다).
    let width = probe_panel_width(false, PROBE_OVERFLOW);
    assert_eq!(
        width, PROBE_OVERFLOW,
        "종전 방식이 판을 안 넓혔다 — 오라클이 결함을 못 세우고 있다(잰 폭 {width})"
    );
}

#[test]
fn the_old_way_already_held_the_floor_only_the_ceiling_was_open() {
    // ★ 결함의 **모양**을 정확히 적어 둔다. 종전 방식도 아래쪽 한도는 지켰다 — 세로
    //   `Flex` 가 layout 끝에서 `size.x.max(constraint.min.x())` 를 하기 때문이다.
    //   그래서 "짧을 때 좁아진다"가 아니라 **"길 때 넓어진다"** 한쪽만 결함이었다.
    //   (이 줄이 없으면 다음 사람이 `PanelBox` 를 「최소 폭 주는 상자」로 오해한다.)
    let narrow = probe_panel_width(false, PROBE_INNER / 3.);
    assert_eq!(
        narrow, PROBE_INNER,
        "종전 방식이 아래쪽 한도도 안 지켰다 — 결함의 모양이 기록과 다르다(잰 폭 {narrow})"
    );
}

#[test]
fn the_panel_keeps_its_width_whatever_it_holds() {
    // pytmux-158: `:ncd` 에서 긴 이름이 목록에 들어오면 판이 그만큼 넓어졌다. 판 폭은
    // 화면이 정하는 값이고 내용은 못 정한다 — **길든 짧든** 같은 값이라야 한다.
    for row in [PROBE_OVERFLOW, PROBE_INNER / 3.] {
        let width = probe_panel_width(true, row);
        assert_eq!(
            width, PROBE_INNER,
            "판 폭이 내용을 따라갔다 — 목록을 오르내릴 때마다 판이 흔들린다\
             (줄 {row} → 판 {width})"
        );
    }
}

#[test]
fn the_panel_width_is_said_in_exactly_one_place() {
    // 안쪽 폭 = 바깥 폭 − (여백 + 테두리) × 2. 두 값을 각각 글자로 적으면 언젠가 갈린다.
    //
    // ⚠ **2026-08-23 에 메서드가 됐다**(pytmux-368): 팔레트 폭이 이제 캔버스를 따라가므로
    //   뷰 없이는 답할 수 없다. 재는 것(두 값이 한 곳에서 나온다)은 그대로다.
    let (view, _tx, _sent) = harness();
    for screen in [Screen::Tree, Screen::Commands, Screen::Buffers] {
        assert_eq!(
            view.panel_inner_width(screen),
            view.panel_width(screen)
                - 2. * (SessionView::PANEL_PAD + SessionView::PANEL_BORDER),
            "{screen:?} 의 안쪽 폭이 바깥 폭에서 안 나온다"
        );
    }
    assert!(
        view.panel_width(Screen::Commands) > view.panel_width(Screen::Tree),
        "팔레트가 더 넓어야 한다(이름+설명 한 줄을 눈으로 잇는다)"
    );
}

#[test]
fn the_palette_follows_the_canvas_instead_of_a_fixed_width() {
    // 제보(pytmux-368): 정본의 `esc :` 는 **단말 좌우 폭 전체**를 쓰는데 GUI 는 900px
    // 상수라, 캔버스가 넓은 창에서 목록이 가운데 갇히고 설명이 더 일찍 접혔다.
    //
    // ⛔ 그릇은 **창이 아니라 캔버스**다 — 정본이 말하는 「단말 전체」가 곧 캔버스다.
    let (mut view, tx, _sent) = harness();
    let narrow = view.panel_width(Screen::Commands);
    // 넓은 캔버스를 먹인다(80칸 → 400칸).
    let wide: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 400, "rows": 40, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 400, "h": 40, "title": "sh", "active": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(wide))).unwrap();
    view.pump_headless();
    // 셀 폭을 아직 못 재는 헤드리스에서는 상수로 떨어진다 — 그때는 값이 안 움직이는 것이
    // **맞다**(첫 프레임 전에도 판은 떠야 한다). 잴 수 있으면 넓어져야 한다.
    if view.cell_px_for_test().is_some() {
        assert!(
            view.panel_width(Screen::Commands) > narrow,
            "캔버스가 넓어졌는데 팔레트 폭이 그대로다"
        );
    }
    // 어느 쪽이든 **칸 수가 폭에서 나온다**는 성질은 지켜져야 한다 — 상수에 묶여 있으면
    // 판만 넓어지고 설명은 그대로 접힌다(제보가 짚은 그 증상).
    assert!(
        view.palette_cols() >= SessionView::PAL_NAME_COLS + SessionView::PAL_OPTS_COLS + 12,
        "설명 칸이 남지 않는 폭이 나왔다"
    );
}

#[test]
fn the_panel_is_still_handed_to_the_box_that_pins_it() {
    // ★ 위 오라클은 `PanelBox` 가 **제 일을 하나**만 잰다. 판이 그 상자를 안 지나면
    //   화면은 종전대로 흔들리는데 시험은 전부 통과한다(호출 제거 뮤테이션).
    let body = source_after("fn render_screen_panel(", 14000);
    assert!(
        body.contains("PanelBox::new(column.finish(), self.panel_inner_width(screen))"),
        "판이 `PanelBox` 를 안 지난다 — 폭이 다시 내용을 따라간다(pytmux-158)"
    );
    assert!(
        body.contains("Clipped::new("),
        "넘친 줄을 안 자른다 — 판 폭은 고정인데 글자가 판 밖으로 삐져나간다"
    );
}

// ── 다열 판의 한 칸(설계 §4.3 `panel` · pytmux-126) ───────────────────────────

#[test]
fn a_panel_cell_pins_the_extra_column_to_the_right_edge() {
    // 크기를 오른자리에 세우는 것이 요점이다 — 왼쪽에 붙이면 이름 길이에 따라 숫자가
    // 들쭉날쭉해 **열끼리 비교가 안 된다**(정본 `_item_segment` 와 같은 짜임).
    let cell = SessionView::panel_cell("a.txt", "3B", 16);
    assert_eq!(proto::footer::width(&cell), 16, "칸이 폭에 안 맞는다: {cell:?}");
    assert!(cell.starts_with("a.txt"), "{cell:?}");
    assert!(cell.ends_with("3B"), "{cell:?}");
}

#[test]
fn a_panel_cell_cuts_the_name_not_the_number() {
    // 크기를 자르면 그 숫자가 **거짓**이 되지만, 이름은 잘려도 `…` 가 그 사실을 말한다.
    let cell = SessionView::panel_cell("아주아주긴이름.txt", "12.3M", 14);
    assert!(cell.ends_with("12.3M"), "숫자를 잘랐다: {cell:?}");
    assert!(cell.contains('…'), "이름을 자르고도 표식이 없다: {cell:?}");
    assert!(proto::footer::width(&cell) <= 14, "{cell:?}");
}

#[test]
fn a_panel_cell_that_cannot_hold_both_keeps_the_name() {
    // 자리가 없으면 **이름이 남는다** — 골라야 하는 화면에서 이름이 사라지면 그 줄은
    // 아무것도 아니게 된다(크기는 커서 줄의 다른 자리에서도 볼 수 있다).
    let cell = SessionView::panel_cell("a.txt", "1.5G", 5);
    assert!(proto::footer::width(&cell) <= 5, "{cell:?}");
    assert!(!cell.contains("1.5G"), "{cell:?}");
}

#[test]
fn a_panel_cell_without_an_extra_column_is_just_the_name() {
    // `..` 줄처럼 칸이 없는 것도 있다 — 그때 오른쪽에 빈 공백만 남기면 그만이다.
    let cell = SessionView::panel_cell("..", "", 8);
    assert_eq!(proto::footer::width(&cell), 8, "{cell:?}");
    assert!(cell.starts_with(".."), "{cell:?}");
}


/// 판 바닥 안내줄은 **잘리는 대신 접힌다**(pytmux-371 ⓐ).
///
/// # 무엇이 있었나 (실측 2026-08-30 · 1280x800 · 배율 1.5)
///
/// 판 폭은 화면이 정하고(`panel_width` = 760px · pytmux-158) 안쪽은 730px 다. 안내줄은
/// 그 안에 그려지고, 넘친 부분은 `Clipped` 가 **말없이 잘라 냈다**:
///
/// | 화면 | 꼬리줄 | |
/// | --- | --- | --- |
/// | Period | `… · o machine · s scenari` | 잘림 — `u /usage` 가 사라졌다 |
/// | Warn | `… · o machine · s scena` | 잘림 |
/// | Machine · Session · Limit | `… · s scenario · u /usage` | 우연히 들어맞음 |
///
/// ⛔ 미관이 아니다. pytmux-185 계약에서 **꼬리줄이 광고하는 조작이 그 화면의 최소
/// 요건**이고 pytmux-371 은 요건표를 바로 그 줄로 적었다 — 광고가 안 보이면 요건이
/// 사라진다.
///
/// # 왜 `PANEL_COLS` 로는 안 잡혔나
///
/// 줄을 줄이는 자(`footer::elide`)는 `PANEL_COLS = 110` 칸을 쓰는데, 730px 에 실제로
/// 들어가는 것은 **약 100칸**이다(11px 글자의 전진폭 실측 ≈ 7.3px). 그래서 103칸짜리
/// 안내줄은 「자를 필요 없다」로 통과한 뒤 픽셀에서 잘렸다 — 칸 예산과 픽셀 예산이
/// 서로 다른 값을 믿고 있었다.
///
/// # 이 시험이 무는 것
///
/// 고침은 **그 줄만** `soft_wrap` 을 켠 것이다(`Text::new_inline` 은 거짓,
/// [`Text::new`] 는 참이 기본). 접힘 여부는 렌더 결과라 단위 시험이 픽셀로 못 재므로,
/// 여기서는 **그 호출이 살아 있는지**를 문다 — 「호출 제거」 뮤테이션이 이 저장소에서
/// 두 번 공허 통과를 만든 자리다(CLAUDE.md §표시 기능은 호출부까지 단언).
#[test]
fn the_panel_hint_wraps_instead_of_being_clipped() {
    let src = SESSION_VIEW_SRC;
    assert!(
        src.contains("fn hint_text("),
        "안내줄 전용 헬퍼가 사라졌다 — 접힘이 어디서 오는지 말하는 자리가 없다"
    );
    assert!(
        src.contains("Some(h) => self.hint_text(h, self.font, 11., palette::DIM),"),
        "플러그인 판의 안내줄이 다시 안 접히는 글자로 돌아갔다(pytmux-371 ⓐ 재발)"
    );
    assert!(
        src.contains("None => self.hint_text(hint, self.ui_font, 11., palette::DIM),"),
        "정적 화면의 안내줄이 다시 안 접히는 글자로 돌아갔다"
    );
    // ⛔ 대조군 — **나머지 줄은 접히면 안 된다.** 판 안의 표·막대는 칸 격자에 기대고
    //    있어서, 거기까지 접히면 한 줄이 두 줄이 되어 「예산 = 줄 수」가 깨진다
    //    (pytmux-369·373 이 픽셀로 값을 치른 자리다).
    assert!(
        src.contains("Text::new_inline(s.into(), self.font, self.scaled(size))"),
        "본문 글자가 접히는 쪽으로 바뀌었다 — 판의 줄 수 셈이 깨진다"
    );
}


/// 글꼴 설정은 **지금 창**에 먹는다(pytmux-408 ④).
///
/// # 왜 소스로 묻나
///
/// 다시 까는 일에는 `ViewContext` 가 필요해 헤드리스 하네스가 그 경로를 못 탄다(이 뷰의
/// 시험이 `with_fonts` 로 창 없이 서는 이유와 같은 벽이다). 그래서 **결정**이 아니라
/// **배선**을 문다 — 「호출 제거」가 이 저장소에서 두 번 공허 통과를 만든 자리다
/// (CLAUDE.md §표시 기능은 호출부까지 단언).
///
/// 값이 바뀌는 자리는 셋이고(설정 화면의 대답 · `:set` · `source-file`) 전부 `ctx` 가
/// 없다. 그 셋에 각자 글꼴 등록을 넣으면 하나만 빠져도 **어떤 길로 바꿨느냐에 따라 먹기도
/// 안 먹기도** 하므로, 화해는 `pump` 한 곳이다. 이 시험이 그 한 곳을 지킨다.
#[test]
fn changing_the_font_setting_takes_effect_without_a_restart() {
    let src = SESSION_VIEW_SRC;
    assert!(
        src.contains("fn reconcile_font("),
        "글꼴 화해 자리가 사라졌다 — 설정을 바꿔도 다음 기동에나 먹는다"
    );
    assert!(
        src.contains("let font_changed = self.reconcile_font(ctx);"),
        "`pump` 가 글꼴을 더는 안 맞춘다(pytmux-408 ④ 재발) — 함수만 남고 호출이 죽었다"
    );
    // 다시 깔았으면 **다시 그려야** 한다. 안 그러면 다음 입력이 올 때까지 옛 글꼴이다.
    assert!(
        src.contains("let dirty = dirty || font_changed;"),
        "글꼴을 바꾸고 다시 안 그린다 — 다음 입력 전까지 옛 글자가 남는다"
    );
    // 셀 크기는 글꼴을 탄다 — 자리표를 안 버리면 마우스 좌표가 옛 격자로 풀린다.
    assert!(
        src.contains("self.cell_px.set(None);"),
        "글꼴을 바꾸고 셀 자리표를 안 버렸다 — 클릭이 엉뚱한 칸으로 간다"
    );
}

/// 고른 글꼴이 **첫 프레임부터** 먹는다(pytmux-408 ①).
///
/// `with_fonts` 가 설정을 읽는 자리는 글꼴을 까는 자리보다 **뒤**라, 그 차례를 안 고치면
/// `font-family` 는 「적었는데 다음 기동에나 먹는」 값이 된다. `new` 가 설정을 먼저 읽어
/// 그 이름으로 깔고, 깐 이름을 `font_want` 에 적어 위 화해가 헛돌지 않게 한다.
#[test]
fn the_font_setting_is_honoured_on_the_very_first_frame() {
    let src = SESSION_VIEW_SRC;
    assert!(
        src.contains("let want = base::Config::load().font_family;"),
        "첫 프레임 전에 설정을 안 읽는다 — 고른 글꼴이 한 박자 늦게 먹는다"
    );
    assert!(
        src.contains("mono_font::install_preferred(cache, &want)"),
        "`new` 가 고른 글꼴을 안 넘긴다 — 후보 목록만 본다"
    );
    assert!(
        src.contains("view.font_want = want;"),
        "깐 이름을 안 적었다 — 화해가 매 프레임 다시 깔거나 영영 안 깐다"
    );
}

/// `End` 다음 `Enter` 가 **마지막 줄**을 고른다(pytmux-417 ①의 곁가지).
///
/// `End` 는 커서를 `usize::MAX` 로 두고 「자르는 것은 그리는 쪽」이 규약이다
/// (`press_list`·`press_settings`). 그 규약을 `spec_view_chosen` 이 안 지키면
/// `End` 다음 `Enter` 가 **줄 없는 번호**와 `input: None` 을 실어 보내고, 서버는 그것을
/// 조용히 무시한다 — 화면에는 「아무 일도 안 났다」로 보인다.
///
/// ⛔ 이 오라클이 없으면 항해 키를 살린 것이 **새 구멍**을 만든다. 키가 죽어 있던
///    동안에는 커서가 `usize::MAX` 가 될 길이 없었다.
#[test]
fn end_then_enter_picks_the_last_row() {
    let out = sent_after(
        vec![layout_one_pane(), plugin_list_screen()],
        &[(Key::End, Mods::NONE), (Key::Enter, Mods::NONE)],
    );
    let picked = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::PluginAction { row, input, .. }) => {
            Some((*row, input.clone()))
        }
        _ => None,
    });
    assert_eq!(
        picked,
        Some((1, Some("68997".to_owned()))),
        "End 뒤 Enter 가 마지막 줄을 안 골랐다: {out:?}"
    );
}

/// `Home` 다음 `Enter` 는 첫 줄이다 — 반대쪽도 재야 「End 만 맞춘」 구현이 안 지난다.
#[test]
fn home_then_enter_picks_the_first_row() {
    let out = sent_after(
        vec![layout_one_pane(), plugin_list_screen()],
        &[
            (Key::Down, Mods::NONE),
            (Key::Home, Mods::NONE),
            (Key::Enter, Mods::NONE),
        ],
    );
    let picked = out.iter().find_map(|o| match o {
        Outgoing::Command(Command::PluginAction { row, input, .. }) => {
            Some((*row, input.clone()))
        }
        _ => None,
    });
    assert_eq!(picked, Some((0, Some("68995".to_owned()))), "{out:?}");
}

// ── 같은 줄이 두 번 그려지지 않나 (원문 가드 · pytmux-33 ⓖ3) ─────────────────
//
// ☠ **이 부류는 「정본에 있는데 GUI 에 없다」의 반대라 눈으로 안 잡힌다.** 화면은
// 여전히 그 줄을 보이므로 스크린샷 대조도 「있다」로 읽고, 단위 오라클은 값이 옳은지만
// 잰다 — 같은 값을 **두 번** 그리는 것은 둘 다 초록이다.
//
// 실제로 그랬다: `mdir` 판의 볼륨 머리줄을 `"panel"` 갈래가 고정폭·시안으로 그리고
// 있었는데(CL 73249), 토큰 판의 공유 머리줄(pytmux-419 ②)이 **공통 크롬**으로 서면서
// (CL 74528) 그 판정을 안 봐 같은 줄이 UI 글꼴·DIM 으로 한 번 더 떴다. 정본 mdir 은
// 그 줄을 판 안에 한 줄만 그리므로 ⓖ3(전면 1:1 대조)의 갈림이기도 하다.
//
// ⚠ 재는 것은 **배선**이다(이 크레이트에는 그린 것을 되읽는 하네스가 없다 — 위
// §원문 가드의 사정 그대로). 그래서 "같은 스펙 칸을 두 자리가 그리나"까지만 잰다.

/// `render_spec_view` 를 **공통 크롬**과 **모양별 갈래**로 가른다.
///
/// 갈래 몸통은 깊이를 세어 자른다 — 정규식으로 긁으면 안쪽 `match` 의 갈래까지 딸려
/// 온다(`proto/tests/spec_screen_conformance.rs` 가 같은 자리에서 겪은 것).
fn plugin_view_parts() -> (String, Vec<(String, String)>) {
    let src = include_str!("session_view.rs");
    const MATCH: &str = "match spec.kind.as_str() {";
    let at = src
        .find("fn render_spec_view(")
        .expect("원문에서 `render_spec_view` 를 못 찾았다");
    let m = src[at..].find(MATCH).expect("`render_spec_view` 안에서 모양 갈래를 못 찾았다") + at;
    let chrome = src[at..m].to_owned();

    let open = m + MATCH.len();
    let mut depth = 1usize;
    let mut end = src.len();
    for (i, ch) in src[open..].char_indices() {
        match ch {
            '{' => depth += 1,
            '}' => {
                depth -= 1;
                if depth == 0 {
                    end = open + i;
                    break;
                }
            }
            _ => {}
        }
    }
    let body = &src[open..end];

    // 갈래 머리는 **깊이 0** 에서 줄 앞에 오는 `"<이름>" =>` 다.
    let mut heads: Vec<(usize, String)> = Vec::new();
    let mut depth = 0usize;
    let bytes = body.as_bytes();
    for (i, ch) in body.char_indices() {
        match ch {
            '{' => depth += 1,
            '}' => depth = depth.saturating_sub(1),
            '"' if depth == 0 && i > 0 && (bytes[i - 1] == b'\n' || bytes[i - 1] == b' ') => {
                let rest = &body[i + 1..];
                if let Some(q) = rest.find('"') {
                    let name = &rest[..q];
                    if !name.is_empty()
                        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
                        && rest[q + 1..].trim_start().starts_with("=>")
                    {
                        heads.push((i, name.to_owned()));
                    }
                }
            }
            _ => {}
        }
    }
    let arms = heads
        .iter()
        .enumerate()
        .map(|(n, (pos, name))| {
            let till = heads.get(n + 1).map(|(p, _)| *p).unwrap_or(body.len());
            (name.clone(), body[*pos..till].to_owned())
        })
        .collect();
    (chrome, arms)
}

/// 글로 그려지는 스펙 칸들 — `spec.say_<칸>()` 이 그 자리다.
///
/// `say_*` 로 세는 이유: 이 스펙의 글은 **전부** 그것을 지나 우리 로케일로 다시 지어진다
/// (`proto::session` 의 `say_title`·`say_head` …). 원문(`spec.head`)은 "비었나"를 묻는
/// 자리에도 쓰여서 그것으로 세면 판정이 그리는 것과 갈린다.
fn drawn_fields(text: &str) -> std::collections::BTreeSet<String> {
    let mut out = std::collections::BTreeSet::new();
    let mut rest = text;
    while let Some(at) = rest.find("spec.say_") {
        let tail = &rest[at + "spec.say_".len()..];
        let n = tail.find(|c: char| !(c.is_ascii_alphanumeric() || c == '_')).unwrap_or(tail.len());
        if tail[n..].starts_with("()") {
            out.insert(tail[..n].to_owned());
        }
        rest = &tail[n..];
    }
    out
}

#[test]
fn a_shared_chrome_line_is_not_drawn_again_by_a_kind_arm() {
    let (chrome, arms) = plugin_view_parts();
    let shared = drawn_fields(&chrome);
    assert!(
        !shared.is_empty(),
        "공통 크롬이 아무 칸도 안 그린다 — 이 오라클이 재는 자리를 못 찾았다\
         (`render_spec_view` 의 모양 갈래 앞 구간을 봤다)"
    );

    for (kind, body) in &arms {
        for field in drawn_fields(body).intersection(&shared) {
            // 공통 쪽이 **그 모양을 뺐으면** 두 번이 아니다. 판정은 그 칸을 그리는
            // `if` 의 조건 안에 있어야 한다 — 함수 아무 데나 있는 `kind !=` 를 세면
            // 남의 갈래의 판정으로 이 칸이 면제된다.
            let call = format!("spec.say_{field}()");
            let at = chrome.find(&call).expect("방금 센 호출을 못 찾는다");
            let cond = chrome[..at].rfind("if ").map(|i| &chrome[i..at]).unwrap_or("");
            let excused = cond.contains(&format!("spec.kind != \"{kind}\""));
            assert!(
                excused,
                "`{field}` 를 공통 크롬과 `\"{kind}\"` 갈래가 **둘 다** 그린다 — \
                 그 화면에서는 같은 줄이 두 번 뜬다.\n\
                 둘 중 하나를 지우거나, 공통 쪽 조건에 `spec.kind != \"{kind}\"` 를 넣을 것.\n\
                 (갈래가 제 서식으로 그려야 하는 줄이면 공통 쪽이 빠지는 것이 맞다 — \
                 판의 머리줄은 열 폭에 맞춰 고정폭으로 잘라야 격자와 자리가 맞고, \
                 판의 기하는 `panel_grid()` 가 그 줄을 이미 세고 있다.)\n\
                 공통 크롬의 조건: {cond}"
            );
        }
    }
}

/// 위 오라클이 **갈래를 실제로 찾았나** — 못 찾으면 무엇을 견줘도 초록이다.
///
/// ⛔ 빈 목록을 통과로 두지 않는다(저장소 규율: 파싱 실패를 초록으로 위장하지 않는다).
#[test]
fn the_duplicate_line_oracle_actually_sees_the_kind_arms() {
    let (_, arms) = plugin_view_parts();
    let names: Vec<&str> = arms.iter().map(|(k, _)| k.as_str()).collect();
    for want in ["list", "text", "table", "panel", "form"] {
        assert!(
            names.contains(&want),
            "모양 갈래 `{want}` 를 원문에서 못 갈랐다 — 위 오라클이 헛돈다: {names:?}"
        );
    }
    // 갈래 몸통이 **머리만** 잡혔으면(자르기가 깨졌으면) 역시 헛돈다.
    let panel = arms.iter().find(|(k, _)| k == "panel").map(|(_, b)| b.len()).unwrap_or(0);
    assert!(panel > 500, "`\"panel\"` 갈래의 몸통이 {panel}자다 — 자르기가 깨졌다");
}

// ── 띠 없는 판의 **높이**는 줄 수를 따른다 · pytmux-518 ─────────────────────────────
//
// 토큰 팝업의 탭 가족 판(줄 수와 무관하게 예산 높이 — `pad_family_rows`)은 pytmux-885 ·
// 토큰 은퇴 B6 에서 걷혔다. 남는 판(mdir·ncd·p4changes)은 종전대로 내용만큼이다.
//
// 재는 것은 **판이 실제로 칠한 면**의 세로다(pytmux-373 의 오라클과 같은 자 —
// 줄 수만 세면 「줄 수는 같은데 픽셀이 다르다」를 통과시킨다). 가로는 시험 글꼴이 0폭이라
// 못 잰다(`painted_boxes` 머리말).

/// 목록 판 한 장 — 줄 `rows` 개 + 꼬리의 잇는 줄 둘.
fn family_spec(kind: &str, rows: usize) -> ServerMessage {
    let mut data: Vec<serde_json::Value> = (0..rows)
        .map(|i| {
            serde_json::json!({
                "key": format!("r{i}"), "label": format!("줄 {i}"), "cols": ["1,000"],
                "depth": 0, "expand": ""
            })
        })
        .collect();
    data.push(serde_json::json!({"key": "goto:sessions", "label": "세션별 →", "cols": [], "depth": 0, "expand": ""}));
    data.push(serde_json::json!({"key": "goto:settings", "label": "시나리오 설정 →", "cols": [], "depth": 0, "expand": ""}));
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-token-period", "kind": kind, "title": "기간별",
        "hint": "Esc 닫기", "keys": {"enter": "apply"}, "rows": data,
        "text": "", "note": ""
    }))
    .unwrap()
}

/// 그 스펙을 띄워 한 프레임 그리고 **판 배경면(ELEV)의 높이**를 준다(`info_tabs_panel_height`
/// 와 같은 자 — 판 배경색은 판 하나만 쓴다).
fn plugin_panel_height(spec: ServerMessage) -> f32 {
    painted_scene_setup(vec![layout_tall_pane(), spec], &[], |_| {}, |scene| {
        let mut hits: Vec<f32> = scene
            .layers()
            .flat_map(|layer| layer.rects.iter())
            .filter_map(|r| match r.background {
                warpui::elements::Fill::Solid(c) if c == theme::ELEV => {
                    Some(r.bounds.lower_left().y() - r.bounds.origin().y())
                }
                _ => None,
            })
            .collect();
        hits.sort_by(|a, b| a.partial_cmp(b).unwrap());
        hits.pop().expect("판 배경(ELEV)이 한 조각도 안 칠해졌다 — 오라클이 죽었다")
    })
}

#[test]
fn a_panel_without_tabs_still_follows_its_row_count() {
    // 목록 판(mdir·ncd·p4changes)은 내용만큼이다 — 걷은 가족 판의 예산 채움이 남아 있으면
    // 그 판들의 모양이 조용히 바뀐다.
    let tall = plugin_panel_height(family_spec("list", 6));
    let short = plugin_panel_height(family_spec("list", 2));
    assert!(
        tall > short + 0.5,
        "띠 없는 목록 판까지 예산 높이가 됐다 — 가족이 아닌 판은 종전대로 줄 수를 따라야 한다 \
         (줄 6: {tall} · 줄 2: {short})"
    );
}

// ── 스크롤바 끌기·트랙 점프 · pytmux-521 ───────────────────────────────────────
//
// 제보: *"화면 오른쪽 아래 스크롤바를 마우스로 드래그해 화면을 스크롤 할 수 있어야 합니다"*.
// 막대는 표시 전용이었다(`scroll_hints`). 이제 **보일 때만** 잡힌다 — 썸은 끌고(`sb_drag`),
// 트랙은 그 비율로 점프한다. 산수는 core(`base::scrollbar::{drag_delta, jump_delta,
// thumb_rows}`)이고 여기서는 **큐에 무엇이 실리나**를 잰다(마우스 경로 오라클).

/// `scrolled_view` 와 같되 **나간 것**(`sent`)도 돌려준다.
///
/// ⛔ 보내는 쪽(`tx`)도 돌려준다 — 호출자는 `_tx` 로 **쥐고 있어야** 한다(`_` 는 곧장 버린다).
/// 버리면 다음 퍼올리기가 채널 끊김을 읽어 «읽기 스레드가 끝났습니다» → `Ended` → 연결 안 됨 판이
/// 서서 마우스를 다 먹는다. 그 판이 서는 시점이 수명주기 시계에 달려 있어 Linux CI 에서만
/// 띄엄띄엄 떨어졌다(`grabbing_the_thumb…` 의 놓기가 false · 2026-12-12).
fn scrolled_view_with_sent(
    top: usize,
    scroll: usize,
) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (link, tx, sent) = ServerLink::detached("/tmp/test.sock");
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 1,
        "panes": [{"id": 1, "x": 1, "y": 1, "w": 78, "h": 8, "title": "sh",
                   "active": true, "box": [0, 0, 80, 10]}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": [],
        "top": top, "scr": scroll
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(screen))).unwrap();
    view.pump_headless();
    (view, tx, sent)
}

fn scroll_deltas(sent: &Sent) -> Vec<(Option<i64>, Option<i32>)> {
    sent.lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Scroll(s) => Some((s.pane, s.delta)),
            _ => None,
        })
        .collect()
}

#[test]
fn grabbing_the_thumb_then_dragging_sends_a_proportional_scroll() {
    // 트랙 8칸 · top 100 · scroll 50. 썸의 칸은 core 가 정한다 — 그리는 자와 같은 자.
    let (mut view, _tx, sent) = scrolled_view_with_sent(100, 50);
    let (a, _b) = base::scrollbar::thumb_rows(8, 100, 50).expect("막대가 있어야 한다");
    let col = 79u16; // `box` [0,0,80,10] 의 끝 열
    let y = 1 + a as u16;
    assert!(view.handle_mouse_down((col, y), false), "썸을 눌렀는데 안 먹었다");
    assert!(view.sb_drag.is_some(), "썸을 잡았는데 끌기 상태가 안 섰다");
    assert!(view.press.is_none(), "썸 누름이 선택 드래그로 샜다");
    view.pump_headless();
    assert!(scroll_deltas(&sent).is_empty(), "누르기만 했는데 굴렀다");
    // 두 칸 아래로 — 라이브 쪽(-). 값은 core 의 산수 그대로다.
    assert!(view.handle_mouse_drag(Some((col, y + 2))));
    view.pump_headless();
    let want = base::scrollbar::drag_delta(8, 100, 50, 2);
    assert!(want < 0, "아래로 끌었는데 과거 쪽으로 셈했다: {want}");
    assert_eq!(scroll_deltas(&sent), vec![(Some(1), Some(want as i32))]);
    // 놓으면 끝 — 그 뒤의 이동은 끌기가 아니다.
    assert!(view.handle_mouse_up(Some((col, y + 2))));
    assert!(view.sb_drag.is_none());
}

/// ★ pytmux-914 — 스크롤바 열이 **세로 분할 경계**와 겹치면 트랙 누름은 경계 끌기다(맥 실기
/// pytmux-907: 세로 경계를 잡으면 왼쪽 패널이 굴러가고 크기는 안 바뀌었다). 썸 위는 종전대로 막대.
#[test]
fn a_press_on_a_divider_that_is_also_a_scroll_track_drags_the_divider() {
    let (mut view, tx, sent) = harness();
    for msg in [
        serde_json::json!({
            "t": "layout", "cols": 41, "rows": 10, "active": 1,
            "panes": [
                {"id": 1, "x": 1, "y": 1, "w": 19, "h": 8, "title": "sh", "active": true,
                 "box": [0, 0, 21, 10]},
                {"id": 2, "x": 21, "y": 1, "w": 19, "h": 8, "title": "sh", "box": [20, 0, 21, 10]}
            ],
            "dividers": [{"x": 20, "y": 0, "w": 1, "h": 10, "split_id": 7, "orient": "lr",
                          "rect": [0, 0, 41, 10], "ratio": 0.5}]
        }),
        serde_json::json!({
            "t": "screen", "pane": 1, "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": [],
            "top": 100, "scr": 50
        }),
    ] {
        let msg: ServerMessage = serde_json::from_value(msg).unwrap();
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.config.mouse = true;
    let col = 20u16;
    let (a, b) = base::scrollbar::thumb_rows(8, 100, 50).expect("막대가 있어야 한다");
    let track = if a > 0 { 1u16 } else { 1 + b as u16 };
    assert!(view.scrollbar_hit_for_test(col, track).is_some(), "전제: 이 칸은 막대 트랙이다");
    assert!(view.state.divider_at(col, track).is_some(), "전제: 이 칸은 분할 경계다");
    view.handle_mouse_down((col, track), false);
    assert_eq!(view.dragging, Some(7), "경계 위 트랙 누름이 경계 끌기가 안 됐다");
    view.pump_headless();
    assert!(scroll_deltas(&sent).is_empty(), "경계를 잡았는데 트랙 점프로 굴렀다");
    view.handle_mouse_up(Some((col, track)));
    // 썸 위는 막대가 이긴다.
    view.handle_mouse_down((col, 1 + a as u16), false);
    assert!(view.sb_drag.is_some(), "썸 누름이 막대를 안 잡았다");
}

#[test]
fn clicking_the_track_jumps_there_and_a_bare_border_column_is_still_a_border() {
    let (mut view, _tx, sent) = scrolled_view_with_sent(100, 50);
    let (a, b) = base::scrollbar::thumb_rows(8, 100, 50).unwrap();
    // 썸 밖의 트랙 칸 하나 — 맨 위가 썸이면 맨 아래를, 아니면 맨 위를 누른다.
    let rel = if a == 0 { 7 } else { 0 };
    assert!(!(a..b).contains(&rel), "트랙 칸을 못 골랐다");
    assert!(view.handle_mouse_down((79, 1 + rel as u16), false));
    assert!(view.sb_drag.is_none(), "트랙 클릭이 끌기가 됐다");
    view.pump_headless();
    let want = base::scrollbar::jump_delta(8, 100, 50, (rel as f64 + 0.5) / 8.);
    assert_eq!(scroll_deltas(&sent), vec![(Some(1), Some(want as i32))]);
    // 막대가 **없는** 패널(라이브)의 같은 열은 종전대로 테두리다 — 누름이 선택 경로로 간다.
    let (mut live, _tx, sent) = scrolled_view_with_sent(0, 0);
    live.handle_mouse_down((79, 3), false);
    live.pump_headless();
    assert!(live.sb_drag.is_none());
    assert!(scroll_deltas(&sent).is_empty(), "막대 없는 열을 눌렀는데 굴렀다");
}

// ── 스티키 프롬프트 바 · pytmux-520 ────────────────────────────────────────────
//
// 제보: *"위로 스크롤하면 이전 프롬프트가 보이고 클릭하면 그 프롬프트 위치까지 스크롤"*.
// 규칙은 proto 한 자리(`sticky_at` · 정본 `segment.sticky_at` 과 픽스처로 맞댄다)이고,
// 여기서는 **그려지나**(글자 양성)와 **누르면 무엇이 나가나**를 잰다.

fn two_blocks() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "blocks", "pane": 1,
        "blocks": [
            {"cmd": "ls", "state": "done", "exit": 0, "start": 0, "end": 3},
            {"cmd": "make", "state": "running", "start": 4}
        ]
    }))
    .unwrap()
}

fn scrolled_screen(top: usize, scroll: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": [],
        "top": top, "scr": scroll
    }))
    .unwrap()
}

fn layout_boxed() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 10, "active": 1,
        "panes": [{"id": 1, "x": 1, "y": 1, "w": 78, "h": 8, "title": "sh",
                   "active": true, "box": [0, 0, 80, 10]}]
    }))
    .unwrap()
}

#[test]
fn a_scrolled_pane_shows_the_prompt_it_is_inside_as_a_sticky_bar() {
    // 둘째 블록의 답 가운데(top 10)가 첫 줄 → `▲ make`. 라이브에서는 없다.
    let painted = painted_after_setup(
        vec![layout_boxed(), two_blocks(), scrolled_screen(10, 20)],
        &[],
        measured,
    );
    assert!(
        painted.iter().any(|t| t.contains("▲ make")),
        "스크롤했는데 스티키 바가 없다: {painted:?}"
    );
    let live = painted_after_setup(vec![layout_boxed(), two_blocks(), scrolled_screen(0, 0)], &[], measured);
    assert!(!live.iter().any(|t| t.contains("▲ ")), "라이브인데 바가 떴다: {live:?}");
    // 첫 줄이 곧 프롬프트 줄이면 없다 — 두 번 보이지 않게.
    let at_prompt = painted_after_setup(vec![layout_boxed(), two_blocks(), scrolled_screen(4, 26)], &[], measured);
    assert!(!at_prompt.iter().any(|t| t.contains("▲ ")), "프롬프트 줄이 보이는데 바까지 떴다");
}

#[test]
fn clicking_the_sticky_bar_scrolls_to_that_prompt() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_boxed()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(two_blocks()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(scrolled_screen(10, 20)))).unwrap();
    view.pump_headless();
    // 패널 첫 줄(y=1) 아무 칸 — Δ = top − 시작 행 = 10 − 4 = 6(과거 +).
    assert!(view.handle_mouse_down((5, 1), false), "바를 눌렀는데 안 먹었다");
    view.pump_headless();
    assert_eq!(scroll_deltas(&sent), vec![(Some(1), Some(6))]);
    // 둘째 줄은 바가 아니다 — 종전 경로(누름 미결).
    sent.lock().unwrap().clear();
    view.handle_mouse_down((5, 2), false);
    view.pump_headless();
    assert!(scroll_deltas(&sent).is_empty(), "바 밖을 눌렀는데 굴렀다");
}

/// 그린 장면에서 `needle` 글자를 든 층을 찾아, 그 **아래 층**에서 본 세 자리 — 그 겹침 안 ·
/// 그 위쪽 창 머리(탭줄 자리) · 그 왼쪽 — 를 무엇이 덮나 돌려준다(pytmux-921).
fn what_covers_around(
    messages: Vec<ServerMessage>,
    setup: impl FnOnce(&mut SessionView) + 'static,
    needle: &'static str,
) -> (Option<String>, Option<String>, Option<String>) {
    painted_scene_setup(messages, &[], setup, move |scene| {
        use warpui::elements::Point;
        use warpui::scene::ZIndex;
        let (layer, text) = scene
            .layers()
            .enumerate()
            .find_map(|(i, l)| l.texts.iter().find(|t| t.text.contains(needle)).map(|t| (i, t.bounds)))
            .unwrap_or_else(|| panic!("«{needle}» 를 그린 층이 없다 — 오라클이 아무것도 안 잰다"));
        let below = ZIndex::Normal(layer - 1);
        let at = |x: f32, y: f32| scene.covering_hit(Point::new(x, y, below)).map(|(l, r)| format!("{l} {r:?}"));
        let y = text.center().y();
        (at(text.min_x() + 1., y), at(text.min_x() + 1., 5.), at(2., y))
    })
}

#[test]
fn the_sticky_bar_covers_only_its_own_row_not_the_tab_bar_above_it() {
    // office1 실측(pytmux-921): 바가 떠 있는 동안 층 `normal:3` 의 RectF(<0, 0, 1255, 144>) 가
    // 탭 칩을 덮어 마우스 탭 전환이 죽었다 — 바를 안 여백(padding)으로 밀어 그 상자가 창
    // (0,0) 부터 바의 오른쪽 아래까지 히트를 남겼다.
    let (inside, above, left) =
        what_covers_around(vec![layout_boxed(), two_blocks(), scrolled_screen(10, 20)], measured, "▲ make");
    assert!(inside.is_some(), "바 자체가 안 덮는다 — 오라클이 바의 층을 못 짚었다");
    assert_eq!(above, None, "바가 그 위쪽 창 머리(탭줄 자리)까지 덮는다");
    assert_eq!(left, None, "바가 그 왼쪽(패널 밖)까지 덮는다");
}

#[test]
fn the_pasted_thumbnail_covers_only_its_own_box_not_the_whole_window() {
    // 썸네일은 창을 채우는 `Align` 안에 선다 — 그 바깥 상자가 히트를 남기면 떠 있는 몇 초 동안
    // 창 전체(탭줄 포함)의 누름이 «덮였다» 로 거절된다(pytmux-921 과 같은 뿌리).
    let (inside, above, left) = what_covers_around(
        vec![layout_boxed()],
        |view| {
            measured(view);
            view.note_pasted_thumb("Z:/no/such/picture.png");
        },
        "그림",
    );
    assert!(inside.is_some(), "썸네일 자체가 안 덮는다 — 오라클이 그 층을 못 짚었다");
    assert_eq!(above, None, "썸네일이 창 머리(탭줄 자리)까지 덮는다");
    assert_eq!(left, None, "썸네일이 그 왼쪽(창 나머지)까지 덮는다");
}

// ── RTT 실값 차트 · pytmux-519 ──────────────────────────────────────────────────
//
// 제보: *"TUI 에서 가져온 그래프 그대로 … 실제 값을 표현하도록"*. 막대 높이는 이제 픽셀이다
// (`proto::rtt::bar_px` · 단위 시험이 비례를 잰다). 여기서는 **그려지나**를 잰다 — 막대가
// 칸마다 서고, 임계를 넘은 표본은 경고색이며, 임계 점선이 긋힌다.

#[test]
fn the_rtt_chart_paints_a_bar_per_bucket_and_a_dashed_threshold() {
    use std::collections::BTreeSet;
    // 표본 다섯을 서로 다른 버킷(600초 간격)에 — 그중 하나(500ms)가 임계(400ms)를 넘는다.
    let (bars_ok, bars_warn, dashes) = painted_scene_setup(
        vec![layout_tall_pane()],
        &[],
        |view| {
            let now = view.pinger.now();
            for (i, ms) in [12., 500., 8., 90., 30.].iter().enumerate() {
                view.state.rtt_mut().sample(now - i as f64 * 600., ms / 1000.);
            }
            view.apply_action_for_test(base::Action::ShowInfoTabs);
            view.panel_click(base::PanelTarget::InfoTab(0));
        },
        |scene| {
            let rects: Vec<_> = scene.layers().flat_map(|l| l.rects.iter()).collect();
            let xs = |color: ColorU, min_h: f32| -> BTreeSet<i64> {
                rects
                    .iter()
                    .filter(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == color))
                    .filter(|r| r.bounds.height() >= min_h)
                    .map(|r| r.bounds.origin().x().round() as i64)
                    .collect()
            };
            let dashes = rects
                .iter()
                .filter(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == theme::WARN))
                .filter(|r| (r.bounds.height() - 1.).abs() < 0.01 && r.bounds.width() <= 3.01)
                .count();
            (xs(theme::OK, 1.), xs(theme::WARN, 2.), dashes)
        },
    );
    assert_eq!(bars_ok.len(), 4, "임계 아래 표본 넷이 각자 막대라야 한다: {bars_ok:?}");
    assert_eq!(bars_warn.len(), 1, "임계를 넘은 표본 하나가 경고색 막대라야 한다: {bars_warn:?}");
    assert!(dashes >= 4, "임계 점선이 안 긋혔다(토막 {dashes})");
}


// ── 알림 이력 · pytmux-539 — `c` 가 전문을 복사하고 `Enter` 가 펼친다 ─────────────

fn view_with_two_notices() -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.state.note_notice("첫째 알림 — 짧다".to_owned());
    view.state.note_error("둘째 알림 — 아주 긴 오류 문구라 목록에서는 한 줄로 잘리고 Enter 로 펼쳐야 다 보인다".to_owned());
    view.apply_action_for_test(base::Action::ShowNotices);
    (view, sent)
}

#[test]
fn c_copies_the_selected_notice_text_and_the_panel_stays() {
    let (mut view, _sent) = view_with_two_notices();
    // 목록은 **최신이 위**다(정본과 같다 · `push_front`) — `↓` 한 번이면 둘째 줄 = 먼저 난 알림.
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Char('c'), Mods::NONE);
    let copied = view.copied_for_test.clone().expect("c 가 아무것도 안 복사했다");
    assert!(copied.contains("첫째 알림"), "고른 줄이 아니라 다른 글을 복사했다: {copied}");
    assert_eq!(view.screens.top(), Some(Screen::Notices), "c 가 판을 닫았다");
}

#[test]
fn enter_expands_the_selected_notice_to_its_full_text() {
    // 펼치기 전후를 같은 차림에서 잰다 — 펼친 뒤에만 전문 줄이 하나 더 선다. 목록은
    // **최신이 위**라 첫 줄(커서 0)이 긴 오류 알림이다.
    let texts = |keys: &[Key]| -> Vec<String> {
        painted_scene_setup(
            vec![layout_one_pane()],
            &[],
            {
                let keys = keys.to_vec();
                move |v| {
                    v.state.note_notice("첫째 알림 — 짧다".to_owned());
                    v.state.note_error("둘째 알림 — 아주 긴 오류 문구".to_owned());
                    v.apply_action_for_test(base::Action::ShowNotices);
                    for k in &keys {
                        v.handle_key(*k, Mods::NONE);
                    }
                }
            },
            |scene| scene.painted_texts().map(|t| t.text.clone()).collect(),
        )
    };
    let folded = texts(&[]);
    let opened = texts(&[Key::Enter]);
    let count = |v: &[String]| v.iter().filter(|t| t.contains("아주 긴 오류 문구")).count();
    assert_eq!(count(&folded), 1, "접힌 상태에서는 목록 줄 하나뿐이어야: {folded:?}");
    assert_eq!(count(&opened), 2, "Enter 로 펼쳤는데 전문 줄이 안 섰다: {opened:?}");
}

// ── 스크롤백이 빈 패널에서 프롬프트 점프(pytmux-544 · 정본 `jump.no_scrollback`) ──

fn screen_with_top(top: u64) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": [[["X", {}]]],
        "cursor": [0, 0], "wrap": [], "top": top
    }))
    .unwrap()
}

fn jump_after(top: u64) -> (SessionView, Vec<Outgoing>) {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(screen_with_top(top)))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Up, Mods::CTRL);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    (view, out)
}

fn sent_jump(out: &[Outgoing]) -> bool {
    out.iter()
        .any(|o| matches!(o, Outgoing::Command(Command::JumpPrompt { .. })))
}

#[test]
fn a_prompt_jump_on_a_pane_without_scrollback_says_why() {
    // 서버는 대체 화면(Claude fullscreen) 패널의 top·scr 를 0 으로 보낸다. 뛸 곳이 없는데
    // 스크롤 모드에 가두면 키가 갇히고 아무 일도 안 일어난다(종전 거동).
    let (view, out) = jump_after(0);
    assert!(!sent_jump(&out), "뛸 곳이 없는데 보냈다: {out:?}");
    assert_ne!(view.mode.mode(), InputMode::Scroll, "스크롤 모드에 가뒀다");
    assert!(
        view.state.notices().any(|n| n.text.contains("스크롤백")),
        "까닭을 안 말했다"
    );
}

#[test]
fn a_prompt_jump_with_scrollback_still_goes() {
    // 대조군 — 스크롤백이 있으면 종전대로 보내고 스크롤 모드로 들어간다.
    let (view, out) = jump_after(40);
    assert!(sent_jump(&out), "스크롤백이 있는데 안 뛰었다: {out:?}");
    assert_eq!(view.mode.mode(), InputMode::Scroll);
}

// ── AltGr 글자 · 검수 pytmux-34 #4 ────────────────────────────────────────────────
//
// Windows 는 AltGr 를 `Ctrl+Alt` 로 보고한다. 종전에는 그 키를 원시 키(`Ctrl+Alt+@`)로
// 보내 `encode` 가 `None` 을 내고 **아무것도 안 나갔다**(독·불·폴란드 배열의 `@ € { } [ ] \ |`).
//
// 되돌리면 실패해야 하는 오라클:
//   · AltGr 판정을 빼면(원시 키로 보내면)     → an_altgr_character_reaches_the_pane_as_that_character 실패
//   · 글자만 보고 조합키까지 글자로 읽으면    → a_real_ctrl_alt_chord_stays_a_chord 실패

#[test]
fn an_altgr_character_reaches_the_pane_as_that_character() {
    // 키 이름(`key`)과 그 키가 낸 글자(`chars`)가 같다 — 배열이 글자를 낸 경우다.
    for c in ['@', '{', '[', ']', '}', '\\', '|', '€', 'ą', '~'] {
        let s = c.to_string();
        assert_eq!(
            SessionView::keydown_action(&ks(&s, true, true, false), &s),
            Some(ViewAction::RawKey(Key::Char(c), Mods::NONE)),
            "AltGr 로 친 {c:?} 가 그 글자로 안 갔다"
        );
    }
    // 그 글자 키는 수정키 없는 평글자와 **같은 바이트**로 패널에 간다(US 배열의 `Shift+2`).
    let out = sent_after(vec![layout_one_pane()], &[(Key::Char('@'), Mods::NONE)]);
    assert_eq!(out, vec![Outgoing::Input(b"@".to_vec())], "실제: {out:?}");
}

#[test]
fn a_dead_key_pair_from_altgr_goes_as_typed_text() {
    // 데드 키 뒤에 오는 두 글자(배열이 합치지 못한 짝)는 글자열로 간다.
    assert_eq!(
        SessionView::keydown_action(&ks("`", true, true, false), "`e"),
        Some(ViewAction::Typed("`e".to_owned()))
    );
}

#[test]
fn a_real_ctrl_alt_chord_stays_a_chord() {
    // 대조군 — 배열이 아무것도 안 내거나(US 의 `Ctrl+Alt+A`) 제어 문자를 내면 진짜
    // 조합키다. 이것까지 글자로 읽으면 `ESC ^A` 를 쓰는 앱(emacs 등)이 깨진다.
    let chord = Mods { ctrl: true, alt: true };
    assert_eq!(
        SessionView::keydown_action(&ks("a", true, true, false), ""),
        Some(ViewAction::RawKey(Key::Char('a'), chord))
    );
    assert_eq!(
        SessionView::keydown_action(&ks("a", true, true, false), "\u{1}"),
        Some(ViewAction::RawKey(Key::Char('a'), chord))
    );
    // `Ctrl+Alt+Space` 에 공백을 돌려주는 배열이 있다 — 그것은 글자가 아니다.
    assert_eq!(
        SessionView::keydown_action(&ks(" ", true, true, false), " "),
        Some(ViewAction::RawKey(Key::Char(' '), chord))
    );
    // `Ctrl` 만·`Alt` 만은 이 갈래가 아니다(종전 그대로).
    assert_eq!(
        SessionView::keydown_action(&ks("a", true, false, false), "\u{1}"),
        Some(ViewAction::RawKey(Key::Char('a'), Mods::CTRL))
    );
}

// ── OS 클립보드를 UI 스레드에서 안 기다린다 · 검수 pytmux-34 #2 ─────────────────────
//
// 되돌리면 실패해야 하는 오라클:
//   · OSC 52 를 다시 `clip::copy` 로 동기 호출하면 → osc52_goes_to_the_window_clipboard… 실패
//   · 알림 복사를 다시 UI 스레드에서 기다리면    → copying_a_notice_does_not_wait… 실패
//   · 결과를 안 주우면(알림이 안 뜨면)          → copying_a_notice_does_not_wait… 실패

static OSC52_TOOL_CALLS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

fn counting_copier(_text: &str) -> bool {
    OSC52_TOOL_CALLS.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    true
}

#[test]
fn osc52_goes_to_the_window_clipboard_not_to_a_blocking_tool() {
    let (mut view, tx, _sent) = harness();
    view.config.set_clipboard = true;
    view.os_copier = counting_copier;
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    // "붙일 글" 의 base64 — 패널 앱이 OSC 52 로 보낸 것.
    let osc52: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "clipboard", "pane": 1, "data": "67aZ7J28IOq4gA=="
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(osc52))).unwrap();
    view.pump_headless();
    assert_eq!(
        view.window_clip_for_test.as_deref(),
        Some("붙일 글"),
        "OSC 52 가 창 계층 클립보드로 안 갔다"
    );
    assert_eq!(
        OSC52_TOOL_CALLS.load(std::sync::atomic::Ordering::SeqCst),
        0,
        "OSC 52 가 외부 도구(PowerShell)를 불렀다"
    );
}

#[test]
fn a_user_copy_from_a_panel_ignores_set_clipboard_and_fills_the_buffer() {
    // pytmux-706 — 턴 목록 판의 c·p·r 은 서버가 `clipboard` + `src:"user"` 로 보낸다.
    // 사용자 결정 Q2: `set-clipboard off` 는 앱의 OSC 52 만 막는다. 그리고 드래그 복사와
    // 같게 페이스트 버퍼를 채우고 «복사됨» 을 띄운다. 대조군: 같은 글이 src 없이 오면
    // (앱의 OSC 52) off 에서 안 쓴다.
    let (mut view, tx, sent) = harness();
    view.config.set_clipboard = false;
    view.os_copier = counting_copier;
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let app_copy: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "clipboard", "pane": 1, "data": "67aZ7J28IOq4gA=="
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(app_copy))).unwrap();
    view.pump_headless();
    assert_eq!(view.window_clip_for_test, None, "set-clipboard off 인데 앱의 OSC 52 를 썼다");
    let user_copy: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "clipboard", "pane": 0, "data": "67aZ7J28IOq4gA==", "src": "user"
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(user_copy))).unwrap();
    view.pump_headless();
    assert_eq!(view.window_clip_for_test.as_deref(), Some("붙일 글"), "사용자 복사가 막혔다");
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::SetBuffer { .. }))),
        "사용자 복사가 페이스트 버퍼를 안 채웠다: {:?}",
        sent.lock().unwrap()
    );
}

fn slow_copier(_text: &str) -> bool {
    std::thread::sleep(std::time::Duration::from_millis(800));
    true
}

#[test]
fn copying_a_notice_does_not_wait_for_the_clipboard_tool() {
    // ☠ `clip::copy` 는 Windows 에서 PowerShell 을 띄운다(0.5~2초 · 상한 7초). UI 스레드에서
    //   기다리면 그동안 창이 멈춘다 — 느린 가짜를 끼워 `c` 가 바로 돌아오는지 잰다.
    let (mut view, _sent) = view_with_two_notices();
    view.os_copier = slow_copier;
    view.handle_key(Key::Down, Mods::NONE);
    let start = std::time::Instant::now();
    view.handle_key(Key::Char('c'), Mods::NONE);
    let took = start.elapsed();
    assert!(
        took < std::time::Duration::from_millis(400),
        "`c` 가 클립보드 도구를 기다렸다: {took:?}"
    );
    // 결과는 다음 펌프가 줍는다 — 알림이 실제로 떠야 한다(양성 짝).
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
    let mut said = false;
    while std::time::Instant::now() < deadline {
        view.pump_headless();
        if view.state.notices().any(|n| n.text.contains("chars 복사됨")) {
            said = true;
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    assert!(said, "복사가 끝났는데 결과 알림이 안 떴다");
}

fn failing_copier(_text: &str) -> bool {
    false
}

#[test]
fn a_notice_copy_fills_the_server_buffer_even_when_the_clipboard_fails() {
    // pytmux-655 · 정본 `copy_text`: 서버 버퍼(`set_buffer`)에 먼저 넣고 OS 클립보드는 따로 —
    // 클립보드가 안 돼도 「{n} chars 복사됨」(꼬리 「(클립보드)」 없이)이다. 종전 GUI 는 서버 버퍼에
    // 안 넣고 오류 한 줄만 냈다.
    let (mut view, sent) = view_with_two_notices();
    view.os_copier = failing_copier;
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Char('c'), Mods::NONE);
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
    let mut said = None;
    while std::time::Instant::now() < deadline && said.is_none() {
        view.pump_headless();
        said = view.state.notices().find(|n| n.text.contains("chars 복사됨")).map(|n| n.text.clone());
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    let said = said.expect("복사 결과 알림이 안 떴다");
    assert!(!said.contains("클립보드"), "클립보드가 실패했는데 들어갔다고 말했다: {said}");
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::SetBuffer { .. }))),
        "알림 복사가 서버 버퍼에 안 들어갔다: {:?}",
        sent.lock().unwrap()
    );
}

// ── pytmux-581 · 버튼 없는 이동(1003) ─────────────────────────────────────────
//
// 정본은 `on_mouse_move` 끝에서 1003 앱에만 `move`(cb 35)를 넘긴다. 같은 칸 반복이 없는
// 것은 바깥 단말의 성질이라, 픽셀마다 이동을 받는 GUI 는 그 규칙을 스스로 진다.

/// 왼쪽 패널(1)에 `track` 을 켠 앱(SGR), 오른쪽 패널(2)은 마우스를 안 켠 셸.
fn motion_view(track: u8) -> (SessionView, Sent) {
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 41, "rows": 10, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 20, "h": 10, "title": "app", "active": true,
             "mouse": track, "mouse_sgr": true},
            {"id": 2, "x": 21, "y": 0, "w": 20, "h": 10, "title": "sh"}
        ],
        "dividers": [{"x": 20, "y": 0, "w": 1, "h": 10, "split_id": 7, "orient": "lr",
                      "rect": [0, 0, 41, 10], "ratio": 0.5}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    view.config.mouse = true;
    (view, sent)
}

fn moved_through(view: &mut SessionView, sent: &Sent, cells: &[(u16, u16)]) -> Vec<String> {
    for &c in cells {
        view.handle_mouse_move(Some(c));
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    mouse_reports(&out)
}

#[test]
fn motion_reaches_an_any_motion_app_once_per_cell() {
    let (mut view, sent) = motion_view(3);
    // 같은 칸 두 번(픽셀만 움직였다) + 옆 칸 하나 + 마우스 안 켠 패널 위 하나.
    let got = moved_through(&mut view, &sent, &[(3, 3), (3, 3), (4, 3), (25, 3)]);
    assert_eq!(got, vec!["\x1b[<35;4;4M".to_owned(), "\x1b[<35;5;4M".to_owned()]);
}

#[test]
fn leaving_the_cell_and_coming_back_reports_it_again() {
    // 단말은 칸이 바뀔 때마다 보고한다 — 경계로 나갔다 돌아온 같은 칸은 새 보고다.
    let (mut view, sent) = motion_view(3);
    let got = moved_through(&mut view, &sent, &[(3, 3), (20, 3), (3, 3)]);
    assert_eq!(got.len(), 2, "{got:?}");
}

#[test]
fn motion_is_not_sent_to_a_drag_only_app() {
    // 1002 = Windows 에서 `win-mouse-motion off` 일 때 서버가 3 을 낮춰 광고한 값이기도 하다.
    let (mut view, sent) = motion_view(2);
    assert!(moved_through(&mut view, &sent, &[(3, 3), (4, 3)]).is_empty());
}

#[test]
fn motion_is_not_sent_when_the_mouse_is_off_or_outside_normal_mode() {
    let (mut view, sent) = motion_view(3);
    view.config.mouse = false;
    assert!(moved_through(&mut view, &sent, &[(3, 3), (4, 3)]).is_empty(), "mouse off");
    view.config.mouse = true;
    view.mode.enter_scroll();
    assert!(moved_through(&mut view, &sent, &[(5, 3), (6, 3)]).is_empty(), "스크롤 모드");
}

#[test]
fn motion_is_not_sent_while_a_button_is_held_or_a_screen_is_open() {
    let (mut view, sent) = motion_view(3);
    view.handle_mouse_down((3, 3), false);
    assert!(moved_through(&mut view, &sent, &[(7, 3)]).is_empty(), "누른 채");
    view.handle_mouse_up(Some((3, 3)));
    view.pump_headless(); // 뗌이 낸 클릭(앱에 press+release)을 먼저 흘려 보내고 비운다
    sent.lock().unwrap().clear();
    view.screens.open(Screen::Menu);
    assert!(moved_through(&mut view, &sent, &[(8, 3), (9, 3)]).is_empty(), "판이 떠 있다");
}

// ── pytmux-602 · 팝업이 떠 있으면 커서는 팝업 안 ──────────────────────────────
//
// 정본 `clientio._composite` ⑤ 「팝업은 항상 포커스」 — 커서 반전과 IME 하드웨어 커서를
// 팝업 커서로 옮긴다. GUI 커서는 «키가 갈 곳» 하나라 뒤 활성 패널 자리에는 안 그린다.

/// 뒤 패널(1, 커서 (5,2)) + 팝업(99, 안쪽 (11,6) 부터 · 커서 (2,1)).
fn view_with_popup_cursor(popup_open: bool) -> SessionView {
    let (mut view, tx, _sent) = harness();
    let mut layout = serde_json::json!({
        "t": "layout", "cols": 80, "rows": 20, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 20, "title": "sh", "active": true}]
    });
    if popup_open {
        layout["popup"] = serde_json::json!({"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                                             "cx": 11, "cy": 6, "cw": 38, "ch": 8, "title": "pop"});
    }
    let back: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": [[["HELLO", {}]]], "cursor": [5, 2], "wrap": [], "top": 0
    }))
    .unwrap();
    let pop: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 99, "rows": [[["pop", {}]]], "cursor": [2, 1], "wrap": [], "top": 0
    }))
    .unwrap();
    for msg in [serde_json::from_value(layout).unwrap(), back, pop] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view
}

#[test]
fn the_cursor_sits_in_the_popup_while_one_is_open() {
    let view = view_with_popup_cursor(true);
    let cur = view.cursor_cell().expect("팝업이 떠 있는데 커서가 없다");
    assert_eq!((cur.x, cur.y), (11 + 2, 6 + 1), "팝업 안쪽 + 팝업 커서 자리가 아니다");
    assert_ne!((cur.x, cur.y), (5, 2), "뒤 활성 패널 자리에 커서를 그린다");
    // 대조군: 팝업이 없으면 뒤 패널 자리다.
    let view = view_with_popup_cursor(false);
    let cur = view.cursor_cell().expect("팝업이 없을 때 커서가 없다");
    assert_eq!((cur.x, cur.y), (5, 2));
}

#[test]
fn the_composing_text_is_drawn_at_the_popup_cursor() {
    let mut view = view_with_popup_cursor(true);
    view.handle_preedit("한");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(canvas.cell(13, 7).map(|c| c.ch), Some('한'), "조합 글자가 팝업 커서 자리에 없다");
    assert_ne!(canvas.cell(5, 2).map(|c| c.ch), Some('한'), "조합 글자가 뒤 패널 자리에 떴다");
}

// ── pytmux-609 · 붙여넣기의 두 입구 ───────────────────────────────────────────
//
// 정본: 단말 붙여넣기(`on_paste`) = strip 안 함 · 모드 무관 · 모드 유지 /
// `paste-clipboard`(`ctrl+v`·`super+v`) = 평소 모드에서만 · strip · `_pasting` 동안 ESC 외 키 삼킴.

#[test]
fn each_paste_chord_names_the_canon_entrance_it_stands_for() {
    let mac = |k| SessionView::paste_entry(&k, true);
    let other = |k| SessionView::paste_entry(&k, false);
    assert_eq!(mac(ks("v", true, false, false)), Some(PasteEntry::Clipboard), "맥 Ctrl+V");
    assert_eq!(other(ks("v", true, false, false)), Some(PasteEntry::Clipboard), "Ctrl+V");
    assert_eq!(mac(ks_cmd("v", true, false, false)), Some(PasteEntry::Terminal), "맥 Cmd+V");
    assert_eq!(other(ks_cmd("v", false, true, false)), Some(PasteEntry::Clipboard), "비맥 Super+V");
    assert_eq!(other(ks("v", true, false, true)), Some(PasteEntry::Terminal), "Ctrl+Shift+V");
    assert_eq!(other(ks("v", false, false, false)), None, "맨 V 는 글자다");
}

fn pasted_text(view: &mut SessionView, sent: &Sent, text: &str, entry: PasteEntry) -> Vec<String> {
    view.paste_from_clipboard_as(clipboard(text, vec![]), entry);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::Paste { text }) => Some(text.clone()),
            _ => None,
        })
        .collect()
}

#[test]
fn a_terminal_paste_keeps_box_drawing_and_the_clipboard_entrance_strips_it() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.config.strip_box_drawing = true;
    let table = "│ a │";
    let got = pasted_text(&mut view, &sent, table, PasteEntry::Terminal);
    assert_eq!(got, vec![table.to_owned()], "단말 붙여넣기(맥 Cmd+V)가 표를 지웠다");
    sent.lock().unwrap().clear();
    let got = pasted_text(&mut view, &sent, table, PasteEntry::Clipboard);
    assert_eq!(got.len(), 1);
    assert!(!got[0].contains('│'), "paste-clipboard(Ctrl+V)가 박스 문자를 안 지웠다: {got:?}");
}

#[test]
fn ctrl_v_outside_normal_mode_is_a_key_not_a_paste() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert_eq!(view.paste_route(PasteEntry::Clipboard), PasteRoute::Paste, "평소 모드면 붙인다");
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Command, "먼저 esc 모드에 들어가야 뜻이 있다");
    assert_eq!(view.paste_route(PasteEntry::Clipboard), PasteRoute::AsKey);
    // 단말 붙여넣기는 모드를 안 본다(정본 `on_paste`).
    assert_eq!(view.paste_route(PasteEntry::Terminal), PasteRoute::Paste);
    // 키로 흘리면 esc 모드의 모르는 키 — 모드가 풀린다(정본과 같은 표).
    view.handle_key(Key::Char('v'), Mods { ctrl: true, alt: false });
    assert_eq!(view.mode.mode(), InputMode::Normal, "esc 모드의 Ctrl+V 가 모드를 안 풀었다");
}

#[test]
fn a_terminal_paste_in_esc_mode_pastes_and_keeps_the_mode() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Command);
    let got = pasted_text(&mut view, &sent, "hi", PasteEntry::Terminal);
    assert_eq!(got, vec!["hi".to_owned()]);
    assert_eq!(view.mode.mode(), InputMode::Command, "단말 붙여넣기가 모드를 풀었다");
}

#[test]
fn keys_are_swallowed_while_a_remote_image_is_on_its_way() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.pasting = true; // `send_image_to_remote` 가 세우는 그 상태
    view.handle_key(Key::Char('a'), Mods::NONE);
    view.pump_headless();
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Input(_))),
        "scp 대기 중 글자 키가 패널로 갔다"
    );
    assert_eq!(view.paste_route(PasteEntry::Clipboard), PasteRoute::Ignore, "재진입을 안 막았다");
    // ESC 는 통과한다 — 빠져나갈 수단.
    view.handle_key(Key::Escape, Mods::NONE);
    assert_eq!(view.mode.mode(), InputMode::Command, "ESC 까지 삼켰다");
    // 결과가 오면 내려간다(양성 짝).
    *view.paste_result.lock().unwrap() = Some(RemoteImage { path: "/tmp/x.png".into(), ok: true });
    view.pump_headless();
    assert!(!view.pasting, "scp 결과가 왔는데 가드가 안 내려갔다");
}

// ── pytmux-1016 · 화면이 떠 있으면 붙여넣기는 그 화면의 것 ─────────────────────────

/// 한 패널 위에 `setup` 으로 판을 띄운 뷰. 그때까지 나간 것은 비운다.
fn view_under(setup: impl FnOnce(&mut SessionView)) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    setup(&mut view);
    view.pump_headless();
    sent.lock().unwrap().clear();
    (view, tx, sent)
}

/// 패널로 나간 것(붙여넣기·입력 바이트) — 0 이어야 한다.
fn leaked(view: &mut SessionView, sent: &Sent) -> Vec<Outgoing> {
    view.pump_headless();
    sent.lock()
        .unwrap()
        .iter()
        .filter(|o| {
            matches!(o, Outgoing::Input(_) | Outgoing::InputToPane { .. })
                || matches!(o, Outgoing::Command(c) if c.to_frame()["action"] == "paste")
        })
        .cloned()
        .collect()
}

#[test]
fn a_paste_into_the_rename_tab_prompt_fills_the_field_and_never_the_pane() {
    // 제보 그대로 — `rename-tab` 의 «Tab name:» 을 띄우고 붙여넣는다. 두 입구를 다 잰다.
    for entry in [PasteEntry::Clipboard, PasteEntry::Terminal] {
        let (mut view, _tx, sent) = view_under(|v| {
            v.apply_action_for_test(base::Action::RenameTab);
        });
        assert_eq!(view.screens.top(), Some(Screen::Prompt), "물음이 안 떴다 — 아래가 공허하다");
        assert!(view.paste_request(entry, || clipboard("새 이름\n둘째 줄", vec![])));
        assert_eq!(view.screens.typed(), "새 이름", "{entry:?}: 붙인 글이 입력 칸에 없다");
        let out = leaked(&mut view, &sent);
        assert!(out.is_empty(), "{entry:?}: 붙인 글이 뒤 패널로 갔다: {out:?}");
        // 그 이름이 실제로 쓰인다 — 칸에만 보이고 대답이 비면 고친 것이 아니다.
        view.handle_key(Key::Enter, Mods::NONE);
        view.pump_headless();
        let frames: Vec<_> = sent.lock().unwrap().iter().map(|o| o.to_frame().to_string()).collect();
        assert!(frames.iter().any(|f| f.contains("새 이름")), "{entry:?}: 이름이 안 나갔다: {frames:?}");
    }
}

#[test]
fn a_paste_into_the_palette_fills_its_line_and_never_the_pane() {
    let (mut view, _tx, sent) = view_under(|v| v.screens.open_palette());
    assert!(view.paste_request(PasteEntry::Clipboard, || clipboard("rename-tab 한글", vec![])));
    assert_eq!(view.screens.typed(), "rename-tab 한글");
    assert!(leaked(&mut view, &sent).is_empty());
}

#[test]
fn a_paste_over_a_screen_without_a_field_is_dropped_not_leaked() {
    for content in [clipboard("글", vec![]), clipboard("", vec![(b"fake-png-bytes", "image/png")])] {
        let (mut view, _tx, sent) = view_under(|v| v.screens.open(Screen::Keys));
        view.paste_request(PasteEntry::Terminal, || content);
        assert_eq!(view.screens.top(), Some(Screen::Keys), "붙여넣기가 판을 닫았다");
        let out = leaked(&mut view, &sent);
        assert!(out.is_empty(), "글을 안 받는 판 뒤로 샜다: {out:?}");
        assert!(view.pasted_thumb.is_none(), "버린 그림을 붙였다고 보였다");
    }
}

#[test]
fn a_paste_while_editing_the_session_name_goes_into_that_name() {
    let (mut view, sent) = view_with_session_name("dev");
    click_session_name(&mut view);
    assert!(view.paste_request(PasteEntry::Terminal, || clipboard("이름", vec![])));
    assert_eq!(view.session_edit_for_test().map(|(t, _)| t), Some("dev이름".to_owned()));
    // 그림은 이 칸에 뜻이 없다 — 이름도 그대로, 패널로도 안 간다.
    view.paste_request(PasteEntry::Clipboard, || {
        clipboard("", vec![(b"fake-png-bytes", "image/png")])
    });
    assert_eq!(view.session_edit_for_test().map(|(t, _)| t), Some("dev이름".to_owned()));
    assert!(leaked(&mut view, &sent).is_empty());
}

#[test]
fn an_image_pasted_into_a_prompt_becomes_its_path_there() {
    let (mut view, _tx, sent) = view_under(|v| v.screens.ask(base::Prompt::RenameTab, ""));
    view.paste_request(PasteEntry::Clipboard, || {
        clipboard("", vec![(b"fake-png-bytes", "image/png")])
    });
    let path = view.screens.typed().to_owned();
    assert!(path.ends_with(".png"), "그림 경로가 칸에 없다: {path:?}");
    let _ = std::fs::remove_file(&path);
    assert!(leaked(&mut view, &sent).is_empty());
    // 못 떨군 그림의 폴백(`Alt+V`)도 뒤 패널로 가면 안 된다 — 대신 말한다.
    let before = view.state_for_test().notices().count();
    view.paste_request(PasteEntry::Clipboard, || {
        clipboard("", vec![(b"fake-bmp-bytes", "image/bmp")])
    });
    assert!(leaked(&mut view, &sent).is_empty(), "Alt+V 가 뒤 패널로 갔다");
    assert!(view.state_for_test().notices().count() > before, "말없이 버렸다");
}

#[test]
fn a_remote_image_lands_where_the_paste_began() {
    let arrive = |view: &mut SessionView, to_screen: bool| {
        view.pasting = true; // `send_image_to_remote` 가 세우는 그 상태
        view.paste_to_screen = to_screen;
        *view.paste_result.lock().unwrap() = Some(RemoteImage { path: "/tmp/x.png".into(), ok: true });
        view.pump_headless();
    };
    // 물음에서 시작 → 물음으로.
    let (mut view, _tx, sent) = view_under(|v| v.screens.ask(base::Prompt::RenameTab, ""));
    arrive(&mut view, true);
    assert_eq!(view.screens.typed(), "/tmp/x.png");
    assert!(leaked(&mut view, &sent).is_empty());
    // 물음에서 시작했는데 그 사이 닫았다 → 패널로 새지 않는다.
    let (mut view, _tx, sent) = view_under(|_| {});
    arrive(&mut view, true);
    assert!(leaked(&mut view, &sent).is_empty(), "닫힌 물음의 경로가 패널로 갔다");
    // 패널에서 시작했는데 그 사이 물음이 떴다 → 그대로 패널.
    let (mut view, _tx, sent) = view_under(|v| v.screens.ask(base::Prompt::RenameTab, ""));
    arrive(&mut view, false);
    assert_eq!(view.screens.typed(), "", "뒤늦은 경로가 물음에 끼었다");
    assert_eq!(leaked(&mut view, &sent).len(), 1, "패널로 시작한 붙여넣기가 사라졌다");
}

// ── pytmux-569 · 세션 뷰 마우스 적합성 자(정본 시나리오 픽스처) ─────────────────
#[path = "session_view_mouse_conformance_tests.rs"]
mod mouse_conformance;

// ── pytmux-568 · 설정 효과 자(정본 설정 줄마다 관측값이 달라지나) ─────────────────
#[path = "session_view_setting_effect_tests.rs"]
mod setting_effect;

// ── pytmux-608 · 수식 키 격자 — 창 이벤트에서 패널 바이트까지(가로채는 ⓒ 포함) ─────────
#[path = "session_view_key_grid_tests.rs"]
mod key_grid;

// ── pytmux-851 · Claude 프롬프트 편집 키 번역 — 패널로 보내기 직전의 호출부 ─────────────
#[path = "session_view_claude_edit_tests.rs"]
mod claude_edit;

// ── pytmux-853 · Claude 프롬프트 직접 선택 — 키 라우팅 · 취소 · psel 칠하기 ────────────────
#[path = "session_view_prompt_sel_tests.rs"]
mod prompt_sel;

// ── pytmux-858 · 상호작용 계약 «패널 입력 상태» 축 — 정본 답지를 창 이벤트로 눌러 대조 ─────────
#[path = "session_view_pane_input_state_tests.rs"]
mod pane_input_state;

/// pytmux-609 — **IME 확정 글자는 `Input`(마커 없음)으로 간다.** 정본은 Textual 이 확정분을
/// Paste 이벤트로 주는 사정 때문에 `paste` 명령(앱이 2004 를 켰으면 bracketed 마커)으로 간다.
/// 그 갈래는 정본에서도 «진짜 붙여넣기와 IME 를 가를 수 없어서» 생긴 것이라(ⓐ 단말이 못 주는
/// 구분) GUI 는 «사람이 친 글자»로 둔다(사람 결정 2026-11-13). 갈림 대장에 키 입력 축이 서면
/// 그리로 옮긴다.
#[test]
fn an_ime_commit_goes_as_typed_input_not_as_a_paste_known_divergence() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.handle_typed("한글");
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(out.iter().any(|o| matches!(o, Outgoing::Input(b) if b == "한글".as_bytes())), "{out:?}");
    assert!(!out.iter().any(|o| matches!(o, Outgoing::Command(Command::Paste { .. }))), "{out:?}");
}

// ── 플러그인 판의 정본 손(pytmux-611~616) ─────────────────────────────────────────
//
// 공통 뿌리: 스펙의 키 표가 정본 mdir·ncd 의 Space·Insert·Delete·⇧Enter·Ctrl+O·Ctrl+Enter
// 를 **배달받지 못했고**, 표 밖 글자는 `press_list` 가 삼켜 타이핑 찾기가 하나도 없었다.
// 여기서는 창 키 이벤트(`keydown_action`)부터 **서버로 실제 나간 것**까지 잰다.
//
// 되돌리면 실패해야 하는 오라클:
//   · `key_action` 을 종전(글자·←→·F-키·alt-글자만)으로 되돌리면 → plugin_keys_from_the_window_reach_the_plugin
//   · `sync_spec_find` 를 안 부르면(타이핑 찾기 미배선)       → typing_in_a_typeahead_panel_moves_the_cursor_without_a_round_trip
//   · `FindMiss` 갈래를 지우면                                   → a_typeahead_miss_asks_the_server_once_with_the_query
//   · `on_close` 갈래를 지우면                                   → escaping_a_panel_with_on_close_tells_the_server

fn canon_keys_spec() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "mdir", "kind": "list", "title": "파일 관리자",
        "hint": "F10=트리", "text": "", "note": "",
        "keys": {"enter": "into", "space": "tag", "insert": "copy", "delete": "delete",
                 "backspace": "up", "shift-enter": "newpane", "ctrl-o": "newpane",
                 "ctrl-enter": "cd", "alt-c": "copy", "f4": "cd", "\\": "root",
                 "j": "@down", "k": "@up"},
        "typeahead": {"label": "찾기", "reserved": "/", "server": "", "min": 0,
                      "esc_clears": true},
        "rows": [
            {"key": "/p", "label": "   ..", "cols": [], "find": ""},
            {"key": "/p/alpha", "label": "  alpha", "cols": [], "find": "alpha"},
            {"key": "/p/beta", "label": "  beta", "cols": [], "find": "beta"},
            {"key": "/p/gamma", "label": "  gamma", "cols": [], "find": "gamma"}
        ]
    }))
    .unwrap()
}

fn plugin_acts(out: &[Outgoing]) -> Vec<(String, Option<String>)> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::PluginAction { act, input, .. }) => {
                Some((act.clone(), input.clone()))
            }
            _ => None,
        })
        .collect()
}

#[test]
fn plugin_keys_from_the_window_reach_the_plugin() {
    // 창이 주는 키 이름(warpui `Keystroke`)부터 — 정본 mdir 이 쓰는 손 전부.
    let cases: &[(warpui::keymap::Keystroke, &str, &str)] = &[
        (ks("space", false, false, false), " ", "tag"),
        (ks("insert", false, false, false), "", "copy"),
        (ks("delete", false, false, false), "", "delete"),
        (ks("enter", false, false, true), "", "newpane"),
        (ks("o", true, false, false), "", "newpane"),
        (ks("enter", true, false, false), "", "cd"),
        (ks("c", false, true, false), "c", "copy"),
        (ks("f4", false, false, false), "", "cd"),
        (ks("\\", false, false, false), "\\", "root"),
    ];
    for (stroke, chars, want) in cases {
        let (mut view, tx, sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        tx.send(LinkEvent::Message(Box::new(canon_keys_spec()))).unwrap();
        view.pump_headless();
        view.screens.select_row(1);
        let Some(ViewAction::RawKey(key, mods)) = SessionView::keydown_action(stroke, chars) else {
            panic!("{stroke:?}: 창 키가 원시 키로 안 왔다");
        };
        view.handle_key(key, mods);
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        assert_eq!(
            plugin_acts(&out),
            vec![((*want).to_owned(), Some("/p/alpha".to_owned()))],
            "{stroke:?}: 정본 키가 플러그인으로 안 갔다(나간 것: {out:?})"
        );
        assert_eq!(view.screens.top(), Some(Screen::SpecView), "{stroke:?}: 판이 닫혔다");
    }
}

#[test]
fn typing_in_a_typeahead_panel_moves_the_cursor_without_a_round_trip() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(canon_keys_spec()))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Char('g'), Mods::NONE);
    view.pump_headless();
    assert_eq!(view.screens.selected(), 3, "`g` 가 gamma 로 안 뛰었다");
    assert!(sent.lock().unwrap().is_empty(), "찾기 글자가 서버로 나갔다");
    // 찾는 중의 Backspace 는 찾기 몫이다 — 스펙의 `backspace`(상위)가 나가면 안 된다.
    view.handle_key(Key::Backspace, Mods::NONE);
    view.pump_headless();
    assert!(plugin_acts(&sent.lock().unwrap()).is_empty(), "찾는 중 Backspace 가 상위로 갔다");
    // 찾는 중이 아니면 Backspace 는 스펙의 손(정본 mdir = 상위)이다.
    view.handle_key(Key::Backspace, Mods::NONE);
    view.pump_headless();
    assert_eq!(plugin_acts(&sent.lock().unwrap())[0].0, "up");
    // `j`/`k` 같은 클라 로컬 손은 서버에 안 가고 커서를 옮긴다.
    sent.lock().unwrap().clear();
    view.screens.select_row(1);
    view.handle_key(Key::Char('j'), Mods::NONE);
    view.pump_headless();
    assert_eq!(view.screens.selected(), 2, "`@down` 이 커서를 안 옮겼다");
    assert!(plugin_acts(&sent.lock().unwrap()).is_empty(), "클라 로컬 손이 서버로 나갔다");
}

#[test]
fn the_typed_query_shows_on_the_hint_line() {
    let painted = painted_after(
        vec![layout_one_pane(), canon_keys_spec()],
        &[(Key::Char('b'), Mods::NONE)],
    );
    assert!(
        painted.iter().any(|t| t.starts_with("찾기: b")),
        "친 찾기 글자가 꼬리줄에 안 보인다: {painted:?}"
    );
}

#[test]
fn a_typeahead_miss_asks_the_server_once_with_the_query() {
    let mut spec = canon_keys_spec();
    if let ServerMessage::PluginScreen(ref mut s) = spec {
        s.id = "ncd".into();
        let t = s.typeahead.as_mut().unwrap();
        t.server = "find".into();
        t.min = 2;
        t.esc_clears = false;
    }
    let out = sent_after(
        vec![layout_one_pane(), spec],
        &[(Key::Char('z'), Mods::NONE), (Key::Char('q'), Mods::NONE),
          (Key::Backspace, Mods::NONE), (Key::Char('q'), Mods::NONE)],
    );
    assert_eq!(
        plugin_acts(&out),
        vec![("find".to_owned(), Some("zq".to_owned()))],
        "서버 찾기가 한 번, 친 질의로 나가야 한다: {out:?}"
    );
}

#[test]
fn escaping_a_panel_with_on_close_tells_the_server() {
    let spec: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "namesync", "kind": "table", "title": "규칙",
        "hint": "", "text": "", "note": "", "keys": {"enter": "addcwd"},
        "on_close": "save", "rows": [{"key": "0", "label": "a/b", "cols": []}]
    }))
    .unwrap();
    let out = sent_after(vec![layout_one_pane(), spec], &[(Key::Escape, Mods::NONE)]);
    assert_eq!(plugin_acts(&out), vec![("save".to_owned(), Some("0".to_owned()))], "{out:?}");
}

#[test]
fn an_unbound_ctrl_chord_does_not_close_a_plugin_panel() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(canon_keys_spec()))).unwrap();
    view.pump_headless();
    view.handle_key(Key::Char('x'), Mods::CTRL);
    view.pump_headless();
    assert_eq!(view.screens.top(), Some(Screen::SpecView), "Ctrl+X 가 판을 닫았다");
    assert!(sent.lock().unwrap().iter().all(|o| !matches!(o, Outgoing::Input(_))),
            "판이 떠 있는데 키가 패널로 샜다");
}

// ── 코어 판 정본 맞추기(pytmux-591·592·593·620·621·622·623·625·627) ────────────────

/// 판에 **실제로 그려진 글**(`debug_text_content`) — 값을 만드는 함수가 아니라 그림을 잰다.
fn panel_text(view: &SessionView, screen: Screen) -> String {
    view.render_screen_panel(screen).debug_text_content().unwrap_or_default()
}

/// pytmux-625 — `vt-parser` 줄에 정본의 `(재시작 시 발효)`, `alt-scroll` 줄에
/// `(이 앱에서는 효과 없음)` 이 **그려진다**.
#[test]
fn settings_rows_carry_the_restart_and_no_effect_notes() {
    let mut view = settings_view();
    let row_of = |key: &str| {
        base::config::SETTINGS.iter().position(|s| s.key == key).expect("줄")
    };
    assert_eq!(view.setting_note_for_test(row_of("vt-parser")), Some("재시작 시 발효"));
    assert_eq!(view.setting_note_for_test(row_of("alt-scroll")), Some("이 앱에서는 효과 없음"));
    assert_eq!(view.setting_note_for_test(row_of("inactive-dim")), None);
    // 그림 — 그 줄이 창 안에 오게 커서를 옮긴 뒤 판 글에 꼬리말이 있어야 한다.
    for _ in 0..row_of("vt-parser") {
        view.handle_key(Key::Down, Mods::NONE);
    }
    assert!(
        panel_text(&view, Screen::Settings).contains("(재시작 시 발효)"),
        "vt-parser 줄의 꼬리말이 판에 안 그려졌다"
    );
}

/// pytmux-592 — 설정 판 맨 끝에 «키» 탭이 서고, 그 줄은 `list-keys` 와 같은 글이다.
#[test]
fn the_settings_panel_draws_a_keys_tab_at_the_end() {
    let mut view = settings_view();
    assert_eq!(view.screens.settings_cats().last(), Some(&base::config::KEYS_CAT));
    view.handle_key(Key::BackTab, Mods::NONE);
    assert!(view.screens.is_key_row(view.screens.selected()), "Shift+Tab 이 «키» 탭에 안 닿았다");
    let text = panel_text(&view, Screen::Settings);
    let first = &base::keymap::settings_key_lines(&view.config.binds)[0].0;
    assert!(text.contains(first.as_str()), "«키» 탭 첫 줄({first})이 판에 없다");
    // 키 줄에서 Enter·→ 는 아무것도 안 낸다(정본 `keyref`).
    let before = view.config.clone();
    view.handle_key(Key::Enter, Mods::NONE);
    view.handle_key(Key::Right, Mods::NONE);
    assert_eq!(format!("{:?}", view.config), format!("{before:?}"), "키 줄이 설정을 바꿨다");
}

#[test]
fn loading_a_layout_picks_from_the_saved_slots() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.apply_action_for_test(base::Action::LoadTabLayout(true));
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::ListLayouts))),
        "불러오기가 list_layouts 를 안 보냈다"
    );
    let names: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "layouts", "names": ["work", "home"]}))
            .unwrap();
    tx.send(LinkEvent::Message(Box::new(names))).unwrap();
    view.pump_headless();
    assert_eq!(view.screens.top(), Some(Screen::SavedLayouts));
    assert!(panel_text(&view, Screen::SavedLayouts).contains("home"));
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(
            o,
            Outgoing::Command(Command::LoadTabLayout { name, new: true }) if name == "home"
        )),
        "고른 슬롯을 안 불러왔다"
    );
    // 빈 회신.
    sent.lock().unwrap().clear();
    view.apply_action_for_test(base::Action::LoadTabLayout(false));
    view.pump_headless();
    let empty: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "layouts", "names": []})).unwrap();
    tx.send(LinkEvent::Message(Box::new(empty))).unwrap();
    view.pump_headless();
    assert!(panel_text(&view, Screen::SavedLayouts).contains("(저장된 레이아웃 없음)"));
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::LoadTabLayout { .. }))),
        "빈 목록의 Enter 가 불러오기를 보냈다"
    );
}

/// pytmux-621 ② — 이름 바꾸기는 지금 이름을 **흐린 제안**으로 연다(입력값이 아니다).
#[test]
fn renaming_a_tab_opens_with_the_name_as_a_ghost() {
    let (mut view, tx, _sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.apply_action_for_test(base::Action::RenameTab);
    assert_eq!(view.screens.typed(), "", "지금 이름이 입력값으로 들어갔다(치면 덧붙는다)");
    assert_eq!(view.prompt_ghost_tail_for_test().as_deref(), Some("하나"));
    view.handle_key(Key::Char('하'), Mods::NONE);
    assert_eq!(view.prompt_ghost_tail_for_test().as_deref(), Some("나"));
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "하나");
}

/// pytmux-621 ① — 팔레트의 인자 자리에 **최근 인자**가 서고(판에 그려지고), Enter 가 그
/// 줄을 실행하며, 실행한 인자는 이력 앞에 남는다(정본 `_record_arg`).
#[test]
fn the_palette_offers_recent_hosts_at_the_argument_spot() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    // 파일 없는 이력(경로 없음 = 저장 안 함) — 시험이 /tmp 의 공유 이력 파일을 안 건드린다.
    view.arghist = proto::arghist::ArgHist::default();
    view.arghist.record("remote-host", "office9-pytmux-621");
    view.screens.open_palette();
    for c in "remote-att".chars() {
        view.handle_key(Key::Char(c), Mods::NONE);
    }
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "remote-attach ");
    assert!(
        panel_text(&view, Screen::Commands).contains("office9-pytmux-621"),
        "인자 자리 후보가 판에 안 그려졌다"
    );
    view.handle_key(Key::Tab, Mods::NONE);
    assert_eq!(view.screens.typed(), "remote-attach office9-pytmux-621");
}

// ── pytmux-604 · esc 하단 동선 = 정본 `_status_buttons` 의 목록·차례 ─────────────────

/// 정본 동선에 드는 것(`nav`)과 안 드는 것(경고)을 섞은 status + 권한모드 footer 자리.
fn nav_fixture(view_tx: &std::sync::mpsc::Sender<LinkEvent>) {
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "plugin_badges": [
            {"name": "claude-code", "kind": "model", "text": "opus-5",
             "theme": {"b": "secondary"}},
            {"name": "claude-code", "kind": "usage", "text": "12%/5h 사용",
             "theme": {"b": "secondary"}, "do": "claude-usage", "nav": true},
            {"name": "claude-code", "kind": "warn", "text": "⚠ 1:23", "theme": {"b": "error"}},
            // 옛 서버의 REC 정거장 — pytmux-930 에서 은퇴해 받지 않는다(동선에 안 선다).
            {"name": "rec", "kind": "rec", "text": " REC ", "theme": {"b": "error"},
             "do": "status", "nav": true}
        ]
    }))
    .unwrap();
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [{"x": 2, "y": 3, "w": 15, "h": 1, "pane": 1, "name": "claude-code",
                   "do": "perm", "opens": "claude-perm-mode", "nav": true}],
        "keys": []
    }))
    .unwrap();
    for msg in [layout_one_pane(), status, cells] {
        view_tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
}

#[test]
fn the_bottom_chrome_walks_the_canon_buttons_in_the_canon_order() {
    // 정본 차례: usage · notices · host · clock · date · perm. 경고 배지는 정본 동선에
    // 없다(`nav` 가 없다). 모델 배지도 pytmux-884 에서 빠졌다(누르는 자리가 아니다 · §13 Q3).
    // rec 정거장은 pytmux-930 에서 빠졌다 — 옛 서버가 실어 보내도 안 선다.
    // 서버·시계·달력은 우측 구간에 **그려져 있을 때** 든다.
    let (mut view, tx, _sent) = harness();
    nav_fixture(&tx);
    view.pump_headless();
    view.config.status_right = "#h %H:%M %Y-%m-%d".to_owned();
    // 알림이 하나 있으면 `알림` 도 정본 자리(usage 뒤 · host 앞)에 선다.
    view.state.note_notice(String::from("무언가 알림"));
    let nav = view.nav_badges();
    assert_eq!(
        nav,
        vec![base::Badge::ServerMark(1),
             base::Badge::Notices, base::Badge::Host, base::Badge::Clock,
             base::Badge::Calendar, base::Badge::Perm],
        "하단 동선이 정본 `_status_buttons` 와 다르다"
    );
    // 우측 구간에서 서버·시계·달력 토막을 빼면 그 칸도 빠진다(정본: 그려진 것만).
    view.config.status_right = "plain".to_owned();
    assert_eq!(
        view.nav_badges(),
        vec![base::Badge::ServerMark(1),
             base::Badge::Notices, base::Badge::Perm]
    );
}

#[test]
fn enter_on_the_permission_footer_opens_the_permission_panel_for_that_pane() {
    // 정본: `perm` 에서 Enter → `open_perm_mode(act)`. 우리는 그 footer 를 누른 것과 같은 길
    // (`plugin_open claude-perm-mode [패널]`) — **양성** 오라클이다.
    let (mut view, tx, sent) = harness();
    nav_fixture(&tx);
    view.pump_headless();
    view.config.status_right = "plain".to_owned();
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.chrome_picked_for_test(), Some(base::Badge::ServerMark(1)));
    view.handle_key(Key::Left, Mods::NONE);
    assert_eq!(view.chrome_picked_for_test(), Some(base::Badge::Perm));
    assert!(view.perm_focus_marked_for_test(), "perm 포커스인데 footer 강조가 없다");
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    let open = frames
        .iter()
        .find(|f| f["action"] == "plugin_open")
        .unwrap_or_else(|| panic!("perm 에서 Enter 가 아무것도 안 올렸다: {frames:?}"));
    assert_eq!(open["name"], "claude-perm-mode");
    assert_eq!(open["args"], serde_json::json!(["1"]));
    assert_eq!(view.mode.mode(), InputMode::Normal, "Enter 뒤 esc 모드가 남았다");
    assert!(!view.perm_focus_marked_for_test(), "포커스가 풀렸는데 강조가 남았다");
}

/// pytmux-638 ② — 수동으로 닫는 메시지(정본 `error` 등급)가 떠 있으면 하단 동선은 `msg`
/// (+ 알림 배지가 있으면 `notices`)뿐이고, `msg` 에서 `Enter` 가 그 메시지를 닫는다(정본
/// `_status_buttons` 의 첫 갈래 · `_dismiss_message`). 자동으로 사라지는 등급은 그 갈래가 아니다.
#[test]
fn a_dismissable_message_collapses_the_bottom_lane_and_enter_closes_it() {
    let (mut view, tx, _sent) = harness();
    nav_fixture(&tx);
    view.pump_headless();
    view.config.status_right = "plain".to_owned();
    // 등급마다 — 정본 등급표(답지 `notice_levels.json` · pytmux-641 ②)의 «닫는 등급» 일 때만 선다.
    let fx: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/notice_levels.json")).unwrap();
    let levels = fx["levels"].as_array().expect("등급표");
    assert_eq!(levels.len(), 4);
    for level in levels {
        let name = level["name"].as_str().unwrap();
        view.note_flash_for_test(format!("{name} 등급"), Severity::parse(Some(name)));
        assert_eq!(
            view.nav_badges().first() == Some(&base::Badge::Message),
            level["dismissable"].as_bool().unwrap(),
            "{name}: msg 갈래가 정본 등급표와 다르다"
        );
    }
    view.note_flash_for_test("원격 붙기 실패".into(), Severity::Error);
    assert_eq!(view.nav_badges(), vec![base::Badge::Message], "동선이 msg 하나로 안 줄었다");
    view.state.note_notice(String::from("무언가 알림"));
    assert_eq!(view.nav_badges(), vec![base::Badge::Message, base::Badge::Notices]);
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    assert_eq!(view.chrome_picked_for_test(), Some(base::Badge::Message));
    assert!(view.message_has_chrome_focus(), "msg 포커스인데 메시지 칩 강조 판정이 없다");
    view.handle_key(Key::Enter, Mods::NONE);
    assert!(view.live_flash_for_test().is_none(), "msg 에서 Enter 가 메시지를 안 닫았다");
    assert_eq!(view.mode.mode(), InputMode::Normal, "Enter 뒤 esc 모드가 남았다");
    // 닫히면 동선은 정본 목록으로 돌아온다.
    assert_eq!(view.nav_badges()[0], base::Badge::ServerMark(1));
}

#[test]
fn enter_on_a_claude_badge_goes_where_its_click_goes() {
    // 사용량 배지 = 사용량 다시 부르기(정본 `_handle_status_focus` 의 `usage` → `refresh_claude_usage`
    // · pytmux-884) — 표식이 실어 온 이름(`claude-usage`)을 `:` 줄과 같은 해석기로 돈다.
    let (mut view, tx, sent) = harness();
    nav_fixture(&tx);
    view.pump_headless();
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Down, Mods::NONE);
    view.handle_key(Key::Enter, Mods::NONE);
    view.pump_headless();
    let frames: Vec<serde_json::Value> =
        sent.lock().unwrap().iter().map(|o| o.to_frame()).collect();
    assert!(
        frames.iter().any(|f| f["action"] == "refresh_usage"),
        "사용량 배지에서 Enter 가 사용량을 다시 안 불렀다: {frames:?}"
    );
}

// ── pytmux-629 · 없는 번호의 탭 깜빡임 ────────────────────────────────────────────

#[test]
fn a_missing_tab_number_blinks_the_active_tab_and_sends_nothing() {
    let (mut view, tx, sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    // 평소 Alt+9 — 없는 번호.
    view.handle_key(Key::Char('9'), Mods::ALT);
    view.pump_headless();
    assert!(sent.lock().unwrap().is_empty(), "없는 번호에 무엇이 나갔다: {:?}", sent.lock().unwrap());
    assert!(view.tab_blink_on(), "없는 번호인데 탭이 안 깜빡인다");
    // 정본 위상: 0.12초 뒤 꺼짐 · 0.72초 뒤 끝.
    view.age_tab_blink_for_test(130);
    assert!(!view.tab_blink_on(), "둘째 위상이 꺼짐이 아니다");
    view.age_tab_blink_for_test(600);
    assert!(!view.tab_blink_active_for_test(), "0.72초가 지나도 안 끝난다");
    // esc 9 — 없는 번호면 **esc 모드 유지**(정본: 다른 번호로 재시도).
    view.handle_key(Key::Escape, Mods::NONE);
    view.handle_key(Key::Char('9'), Mods::NONE);
    assert!(view.tab_blink_on());
    assert_eq!(view.mode.mode(), InputMode::Command, "없는 번호에 esc 모드가 풀렸다");
    view.handle_key(Key::Char('2'), Mods::NONE);
    view.pump_headless();
    assert!(
        sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Command(Command::SelectWindow { index: 1, .. }))),
        "있는 번호가 안 갔다"
    );
    assert_eq!(view.mode.mode(), InputMode::Normal, "있는 번호 뒤 esc 모드가 남았다");
    assert!(pane_bytes(&sent).is_empty(), "번호 키가 패널로 샜다");
}

#[test]
fn a_prefix_number_does_not_blink_like_the_canon() {
    // ⛔ 대조군 — 정본은 prefix 숫자에서 안 깜빡인다(`_handle_prefix`).
    let (mut view, tx, _sent) = harness();
    for msg in three_tabs() {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.handle_key(Key::Char('b'), Mods::CTRL);
    view.handle_key(Key::Char('9'), Mods::NONE);
    assert!(!view.tab_blink_on(), "prefix 숫자에 깜빡였다");
}

#[test]
fn the_tab_switcher_with_a_single_tab_blinks_instead_of_opening() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let one: ServerMessage = serde_json::from_value(serde_json::json!(
        {"t": "status", "windows": [{"index": 0, "name": "하나", "active": true}]})).unwrap();
    tx.send(LinkEvent::Message(Box::new(one))).unwrap();
    view.pump_headless();
    view.apply_action(base::Action::ShowTabs);
    assert_eq!(view.screens.top(), None);
    assert!(view.tab_blink_on(), "탭 하나에서 스위처가 깜빡임으로 안 알렸다");
}

// ── pytmux-630 · mouse-debug 의 줄 종류 = 정본 전수 ────────────────────────────────

#[test]
fn mouse_debug_logs_navigation_keys_like_the_canon_and_nothing_else() {
    let dir = std::env::temp_dir().join(format!("pytmux-gui-keylog-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("default.sock.mouse.log");
    let _ = std::fs::remove_file(&path);
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    view.set_mouse_log_path_for_test(path.clone());
    view.apply_set_line("mouse-debug on");
    view.handle_key(Key::Char('a'), Mods::NONE);     // 글자 — 남기지 않는다(입력 유출 방지)
    view.handle_key(Key::Up, Mods::NONE);
    view.handle_key(Key::Up, Mods::ALT);             // 수정키가 붙은 것(`alt+up`)은 표 밖
    let text = std::fs::read_to_string(&path).unwrap_or_default();
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!(lines.len(), 1, "내비게이션 키 하나 = 한 줄: {text:?}");
    assert!(lines[0].ends_with(" key up mode=normal"), "정본 `_log_key` 모양이 아니다: {text:?}");
    let _ = std::fs::remove_dir_all(&dir);
}

/// 탭 스위처의 패널 하위행은 `└` 를 **한 번만** 싣는다(pytmux-599 5차 대조).
///
/// 줄 글(`pane_row_label`)이 이미 `└ ` 로 시작하는데 그리는 쪽이 또 붙여 `└ └ [local] zsh`
/// 가 찍혔다 — 정본 `TabSwitcherScreen.add_panes` 는 `└ [local] zsh` 다. 라벨을 재는 자
/// (`tree_switcher_conformance`)는 라벨까지만 봐서 이 겹침을 못 잡았다.
#[test]
fn a_switcher_pane_row_carries_the_tree_glyph_once() {
    let pane = proto::message::TreePane {
        id: 7,
        title: String::new(),
        cmd: "zsh".into(),
        remote: false,
    };
    let row = proto::session::TreeRow {
        depth: 1,
        label: proto::session::pane_row_label(&pane, true),
        window: Some(0),
        pane: Some(7),
        active: false,
    };
    let text = SessionView::switcher_row_text(&row);
    assert_eq!(text.matches('└').count(), 1, "└ 가 겹쳤다: {text:?}");
    assert!(text.ends_with("└ [local] zsh"), "정본 줄 모양이 아니다: {text:?}");
    // 탭 줄(대조군)은 들여쓰기도 └ 도 없다.
    let tab = proto::session::TreeRow { depth: 0, label: "1:zsh".into(), window: Some(0), pane: None, active: true };
    assert_eq!(SessionView::switcher_row_text(&tab), "• 1:zsh");
}


#[test]
fn prompt_history_block_reply_waits_for_focus_then_selects_and_reveals_the_block() {
    let (mut view, tx, sent) = harness();
    let push = |msg| tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    let spec: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "prompt-history", "kind": "list",
        "keys": {"b": "select_block"}, "rows": [
            {"key": "1:h7", "label": "same"}, {"key": "1:h8", "label": "same"}
        ]
    })).unwrap();
    let reply = || ServerMessage::EnterBlockMode { pane: 1, start: 10, history_id: 7 };
    push(layout_two_panes_active_right());
    push(blocks_at(&[(10, Some(20)), (25, None)]));
    push(block_band_screen(1, 25, Some(false), 0));
    push(spec.clone());
    view.pump_headless();

    view.handle_key(Key::Char('b'), Mods::NONE);
    view.handle_key(Key::Escape, Mods::NONE);
    push(reply());
    push(ServerMessage::PluginScreenClose { id: "prompt-history".into() });
    view.pump_headless();
    assert_eq!(view.mode.mode(), InputMode::Normal);
    assert_eq!(view.block_pick, None);
    assert!(!pane_commands(&sent.lock().unwrap()).contains(&Command::SelectPaneId { id: 1 }));
    sent.lock().unwrap().clear();

    push(spec);
    view.pump_headless();
    view.handle_key(Key::Char('b'), Mods::NONE);
    push(reply());
    push(ServerMessage::PluginScreenClose { id: "prompt-history".into() });
    view.pump_headless();
    assert!(view.screens.top().is_none());
    assert!(view.state.plugin_screen().is_none());
    assert_eq!(view.mode.mode(), InputMode::Normal);
    assert_eq!(view.block_pick, None);
    assert!(sent.lock().unwrap().iter().any(|out| matches!(
        out, Outgoing::Command(Command::PluginAction { id, act, row: 0, input })
            if id == "prompt-history" && act == "select_block" && input.as_deref() == Some("1:h7")
    )));
    assert!(pane_commands(&sent.lock().unwrap()).contains(&Command::SelectPaneId { id: 1 }));

    let mut focused = layout_two_panes_active_right();
    if let ServerMessage::Layout(layout) = &mut focused {
        layout.active = 1;
        layout.panes[0].active = true;
        layout.panes[1].active = false;
    }
    push(focused);
    view.pump_headless();
    assert_eq!(view.mode.mode(), InputMode::Block);
    assert_eq!(view.block_pick, Some((1, 0)));
    assert!(sent.lock().unwrap().iter().any(|out| matches!(
        out, Outgoing::Scroll(scroll) if scroll.pane == Some(1) && scroll.delta == Some(15)
    )));
}

#[test]
fn a_tab_switch_with_server_redraw_sends_no_window_redraw() {
    let (mut view, tx, sent) = harness();
    let status = |active, marker_wid| {
        let mut status = serde_json::json!({
            "t": "status",
            "windows": [
                {"index": 0, "wid": 41, "name": "a", "active": active == 0},
                {"index": 1, "wid": 42, "name": "b", "active": active == 1},
            ],
        });
        if let Some(wid) = marker_wid {
            status["switch_redraw"] = serde_json::json!({"id": 1, "wid": wid, "nudged": [7]});
        }
        LinkEvent::Message(Box::new(serde_json::from_value(status).unwrap()))
    };

    tx.send(status(0, None)).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    tx.send(status(1, Some(42))).unwrap();
    view.pump_headless();

    assert_eq!(view.state.tabs().active().and_then(|tab| tab.wid), Some(42));
    let out = sent.lock().unwrap();
    assert!(!out.iter().any(|o| matches!(o, Outgoing::Command(Command::RequestRedrawWindow))),
            "{out:?}");
}

// ── 콘텐츠 탭(pytmux-748) ───────────────────────────────────────────────────
//
// 정본 = `pytmuxlib/clientcontent.py`. 키 표는 정본 생성기의 답지(`content_keys.json`)를 읽고,
// 문서 입력은 `about.json` 의 고정 자료를 쓴다 — 손으로 쓴 기대값이 없다. 열기(`about` 명령)는 ⑧ 이
// 달므로 서버가 보낼 `layout`(+`content` 칸)·`content` 회신을 직접 먹인다.

fn content_keys_fixture() -> serde_json::Value {
    serde_json::from_str(include_str!("../../proto/tests/fixtures/content_keys.json")).unwrap()
}

fn about_data() -> serde_json::Value {
    let f: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/about.json")).unwrap();
    f["data"].clone()
}

/// 80x12 패널 하나가 콘텐츠 패널(`about`)인 배치.
fn content_layout() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 12, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 12, "title": "about", "active": true,
                   "content": {"kind": "about", "args": {}}}]
    }))
    .unwrap()
}

fn content_reply() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "content", "pane": 1, "kind": "about", "data": about_data()
    }))
    .unwrap()
}

/// 서버가 폴백으로 부은 셀(옛 클라는 이것을 읽는다).
fn content_fallback_screen() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["FALLBACK-GLYPHS-XYZ", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap()
}

fn content_view() -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    for m in [content_layout(), content_fallback_screen(), content_reply()] {
        tx.send(LinkEvent::Message(Box::new(m))).unwrap();
    }
    view.pump_headless();
    (view, tx, sent)
}

#[test]
fn a_content_pane_paints_the_five_sections_and_not_the_fallback_cells() {
    let painted = painted_after_setup(
        vec![content_layout(), content_fallback_screen(), content_reply()],
        &[],
        measured,
    );
    // 양성: 절 제목·링크 주소가 그려진다(받은 자료를 그렸다).
    for needle in ["pytmux", "https://pytmux.woojinkim.org/"] {
        assert!(painted.iter().any(|t| t == needle), "{needle:?} 가 안 그려졌다: {painted:?}");
    }
    // 폴백 셀 글자는 화면에 없다.
    assert!(
        !painted_contains(&painted, "FALLBACK"),
        "콘텐츠 패널인데 서버가 부은 폴백 셀이 그려졌다: {painted:?}"
    );
    // 대조군: 콘텐츠 칸이 없는 같은 패널은 셀을 그린다(위 단언이 공허하지 않다).
    let plain = painted_after_setup(
        vec![layout_one_pane(), content_fallback_screen()],
        &[],
        measured,
    );
    assert!(painted_contains(&plain, "FALLBACK"), "{plain:?}");
}

#[test]
fn the_first_view_of_a_content_pane_requests_its_data_once() {
    let (mut view, _tx, sent) = content_view();
    view.pump_headless();
    view.pump_headless();
    let n = sent
        .lock()
        .unwrap()
        .iter()
        .filter(|o| matches!(o, Outgoing::RequestContent { pane: 1 }))
        .count();
    assert_eq!(n, 1, "request_content 가 한 번이 아니다");
}

#[test]
fn the_about_action_sends_open_content_and_not_the_version_request() {
    // ⑧ pytmux-749 — `about` 은 `version` 별칭이 아니라 콘텐츠 탭을 연다.
    let (mut view, _tx, sent) = content_view();
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.apply_action_for_test(base::Action::OpenAbout);
    view.pump_headless();
    let s = sent.lock().unwrap();
    assert!(
        s.iter().any(|o| matches!(o, Outgoing::Command(Command::OpenContent { kind: "about" }))),
        "about 이 open_content 로 안 나갔다"
    );
    assert!(!s.iter().any(|o| matches!(o, Outgoing::Command(Command::RequestVersion))));
}

#[test]
fn the_release_note_palette_entry_sends_open_content_release_note() {
    // pytmux-843 — 팔레트 이름 `release-note` → `OpenContent { kind: "release-note" }`(정본 `:release-note`).
    let entry = base::PALETTE.iter().find(|e| e.name == "release-note").expect("팔레트에 release-note 가 없다");
    assert_eq!(entry.cat, "설정/기타");
    let (mut view, _tx, sent) = content_view();
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.apply_action_for_test(entry.action);
    view.pump_headless();
    let s = sent.lock().unwrap();
    assert!(
        s.iter().any(|o| matches!(o, Outgoing::Command(Command::OpenContent { kind: "release-note" }))),
        "release-note 가 open_content 로 안 나갔다: {s:?}"
    );
}

#[test]
fn a_release_note_pane_paints_the_newest_version_on_top() {
    let f: serde_json::Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/release_notes.json")).unwrap();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 12, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 12, "title": "release-note", "active": true,
                   "content": {"kind": "release-note", "args": {}}}]
    }))
    .unwrap();
    let reply: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "content", "pane": 1, "kind": "release-note", "data": f["data"].clone()
    }))
    .unwrap();
    let painted = painted_after_setup(vec![layout, content_fallback_screen(), reply], &[], measured);
    let newest = piece_position(&painted, "2026-12-07  월요일").expect("가장 최근 판 제목이 안 그려졌다");
    let next = piece_position(&painted, "2026-06-03").expect("둘째 판 제목이 안 그려졌다");
    assert!(newest < next, "최신 판이 위가 아니다: {painted:?}");
    // 첫 항목은 서버가 준 마크다운이다(pytmux-844) — 굵은 «[구조]»·코드 «set x» 가 제 조각으로 서고
    // 표식(`**`·`` ` ``·`\`)은 안 보인다.
    assert!(painted.iter().any(|t| t == "[구조]") && painted.iter().any(|t| t == "set x"), "{painted:?}");
    assert!(!painted.iter().any(|t| t.contains("**") || t.contains('`') || t.contains("\\[")), "{painted:?}");
    assert!(!painted_contains(&painted, "FALLBACK"), "폴백 셀이 그려졌다: {painted:?}");
}

#[test]
fn about_is_no_longer_an_alias_of_version() {
    assert!(base::COMMAND_ALIASES.iter().all(|(a, _)| *a != "about"));
}

#[test]
fn every_key_of_the_canon_table_scrolls_like_the_canon_and_the_rest_are_swallowed() {
    use proto::content::{apply_scroll, key_action};
    let f = content_keys_fixture();
    let (mut view, _tx, sent) = content_view();
    let pane = view.state.layout().unwrap().panes[0].clone();
    let total = view.content_lines(&pane).len();
    let rows = usize::from(pane.h);
    assert!(total > rows * 2, "문서가 짧아 스크롤을 못 잰다: {total}");
    let key_of = |name: &str| match name {
        "up" => Key::Up,
        "down" => Key::Down,
        "pageup" => Key::PageUp,
        "pagedown" => Key::PageDown,
        "home" => Key::Home,
        "end" => Key::End,
        "space" => Key::Char(' '),
        c => Key::Char(c.chars().next().unwrap()),
    };
    let mut scrolled = 0;
    for (name, _) in f["keys"].as_object().unwrap() {
        if name == "q" {
            continue; // 닫기는 아래에서
        }
        // 스크롤을 한가운데로 세워 두고(위·아래 양쪽으로 움직일 수 있게) 누른다.
        let mid = (total - rows) / 2;
        let cur = view.state.content(1).unwrap().scroll;
        view.state.scroll_content(1, mid as i64 - cur as i64, total);
        let k = key_of(name);
        let want = apply_scroll(key_action(k, Mods::NONE).unwrap(), mid, rows, total);
        view.handle_key(k, Mods::NONE);
        assert_eq!(view.state.content(1).unwrap().scroll, want, "정본 키 {name} 의 스크롤 자리");
        if want != mid {
            scrolled += 1;
        }
    }
    assert!(scrolled >= 10, "스크롤이 움직인 키가 너무 적다: {scrolled}");
    // 표 밖 글자 키는 서버로 아무것도 안 나간다(입력 큐 0).
    for c in (0x21u8..0x7f).map(char::from) {
        if f["keys"].get(c.to_string()).is_some() {
            continue;
        }
        view.handle_key(Key::Char(c), Mods::NONE);
        view.pump_headless();
    }
    view.handle_key(Key::Enter, Mods::NONE);
    view.handle_typed("한글");
    view.handle_paste("pasted text");
    view.pump_headless();
    let leaked: Vec<_> = sent
        .lock()
        .unwrap()
        .iter()
        .filter(|o| {
            matches!(o, Outgoing::Input(_) | Outgoing::InputToPane { .. })
                || matches!(o, Outgoing::Command(c) if c.to_frame()["action"] == "paste")
        })
        .cloned()
        .collect();
    assert!(leaked.is_empty(), "콘텐츠 패널 키가 서버 입력으로 샜다: {leaked:?}");
}

#[test]
fn q_closes_the_content_tab_through_the_kill_tab_confirmation() {
    let (mut view, _tx, sent) = content_view();
    assert!(view.screens.top().is_none());
    view.handle_key(Key::Char('q'), Mods::NONE);
    assert!(view.screens.top().is_some(), "q 가 탭 닫기 확인을 안 열었다");
    assert!(!sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Input(_))));
}

#[test]
fn q_on_an_unpinned_content_tab_closes_it_without_asking() {
    // 시나리오 §3.6 · pytmux-750 S5: 셸 없는 탭 — 확인 없이 `kill_window`. 고정이면 묻는다.
    for (pinned, asks) in [(false, false), (true, true)] {
        let msgs = vec![
            content_layout(),
            content_reply(),
            serde_json::from_value(serde_json::json!({"t": "status", "windows": [
                {"index": 0, "name": "sh"},
                {"index": 1, "name": "about", "active": true, "pinned": pinned,
                 "kind": "content", "content": "about"},
            ]}))
            .unwrap(),
        ];
        let (mut view, tx, sent) = harness();
        for m in msgs {
            tx.send(LinkEvent::Message(Box::new(m))).unwrap();
        }
        view.pump_headless();
        view.handle_key(Key::Char('q'), Mods::NONE);
        view.pump_headless();
        let killed = sent
            .lock()
            .unwrap()
            .iter()
            .any(|o| matches!(o, Outgoing::Command(Command::KillWindow)));
        assert_eq!(view.screens.top().is_some(), asks, "pinned={pinned}: 확인 판");
        assert_eq!(killed, !asks, "pinned={pinned}: 바로 닫기");
    }
}

#[test]
fn esc_then_a_digit_still_switches_tabs_from_a_content_tab() {
    let msgs = vec![
        content_layout(),
        content_reply(),
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "sh"},
            {"index": 1, "name": "about", "active": true, "kind": "content", "content": "about"},
        ]}))
        .unwrap(),
    ];
    let out = sent_after(msgs, &[(Key::Escape, Mods::NONE), (Key::Char('1'), Mods::NONE)]);
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::Command(c) if c.to_frame()["action"] == "select_window")),
        "esc 1 이 탭 전환을 안 보냈다: {out:?}"
    );
    assert!(!out.iter().any(|o| matches!(o, Outgoing::Input(_))), "{out:?}");
}

#[test]
fn the_wheel_over_a_content_pane_scrolls_the_document_by_three_lines() {
    let (mut view, _tx, sent) = content_view();
    assert_eq!(view.state.content(1).unwrap().scroll, 0);
    view.handle_wheel(false, Some((5, 5)));
    assert_eq!(view.state.content(1).unwrap().scroll, proto::content::WHEEL_LINES as usize);
    view.handle_wheel(true, Some((5, 5)));
    assert_eq!(view.state.content(1).unwrap().scroll, 0);
    assert!(
        !sent.lock().unwrap().iter().any(|o| matches!(o, Outgoing::Scroll(_))),
        "휠이 서버 스크롤로 샜다"
    );
}

#[test]
fn a_korean_doc_segment_is_one_run_sized_to_its_cells_not_a_box_per_glyph() {
    // pytmux-770: about 탭의 «클 라 이 언 트» — 와이드 글자마다 2칸 상자를 주면 13pt 한글이
    // 상자보다 좁아 벌어졌다. 조각은 한 덩어리로 그리고 조각 전체 폭만 칸에 맞춘다.
    assert_eq!(SessionView::doc_run_cells("클라이언트  "), Some(12));
    assert_eq!(SessionView::doc_run_cells("서버 pid  "), Some(10));
    assert_eq!(SessionView::doc_run_cells("Woojin Kim"), None, "ASCII 는 자연폭 그대로");
    // 호출부: 그려진 조각 목록에 한글 키 조각이 **통째로** 있다(옛 길은 글자마다 따로 그렸다).
    let (view, _tx, _sent) = content_view();
    let pane = view.state.layout().unwrap().panes[0].clone();
    let key = view
        .content_lines(&pane)
        .into_iter()
        .flatten()
        .find(|s| s.role == proto::content::Role::Key && s.text.chars().filter(|c| !c.is_ascii()).count() >= 2)
        .expect("about 표에 비ASCII 키 조각이 없다(언어가 영어로 떴나?)");
    let painted = painted_after_setup(
        vec![content_layout(), content_fallback_screen(), content_reply()],
        &[],
        measured,
    );
    assert!(
        painted.iter().any(|t| t.trim_end() == key.text.trim_end()),
        "{:?} 가 한 덩어리로 안 그려졌다: {painted:?}",
        key.text
    );
}

#[test]
fn a_link_line_answers_with_its_address_at_the_cell_under_the_pointer() {
    let (view, _tx, _sent) = content_view();
    let pane = view.state.layout().unwrap().panes[0].clone();
    let lines = view.content_lines(&pane);
    let (row, col) = lines
        .iter()
        .enumerate()
        .find_map(|(r, l)| {
            let mut at = 0usize;
            for s in l {
                let w: usize = s.text.chars().map(proto::compose::char_advance).sum();
                if s.url.as_deref() == Some("https://pytmux.woojinkim.org/") {
                    return Some((r, at));
                }
                at += w;
            }
            None
        })
        .expect("웹사이트 링크 줄이 없다");
    assert!(row < usize::from(pane.h), "링크 줄이 첫 화면 밖이다: {row}");
    assert_eq!(
        view.content_link_at(1, col as u16 + 1, row as u16).as_deref(),
        Some("https://pytmux.woojinkim.org/")
    );
    assert_eq!(view.content_link_at(1, 79, row as u16), None, "링크 밖 칸이 링크로 답했다");
}

#[test]
fn a_content_tab_wears_the_marker_in_the_tab_strip() {
    let status = |kind: bool| -> ServerMessage {
        let mut about = serde_json::json!({"index": 1, "name": "about", "active": false});
        if kind {
            about["kind"] = serde_json::json!("content");
            about["content"] = serde_json::json!("about");
        }
        serde_json::from_value(serde_json::json!({"t": "status", "windows": [
            {"index": 0, "name": "sh", "active": true}, about
        ]}))
        .unwrap()
    };
    let with = painted_after(vec![layout_one_pane(), status(true)], &[]);
    let without = painted_after(vec![layout_one_pane(), status(false)], &[]);
    assert!(with.iter().any(|t| t == "i"), "콘텐츠 탭 표식이 안 그려졌다: {with:?}");
    assert!(!without.iter().any(|t| t == "i"), "셸 탭에 표식이 붙었다: {without:?}");
}

#[test]
fn the_content_document_sits_on_the_pane_rect_not_centered_in_the_window() {
    // 헤드리스 칸은 9x18 px, 캔버스 위 여백 40 — 패널이 (0,0) 이니 제목 줄은 y=40 에 앉는다.
    let boxes = painted_scene_setup(
        vec![content_layout(), content_reply()],
        &[],
        measured,
        |scene| {
            scene.painted_texts().map(|t| (t.text.clone(), t.bounds.origin().y())).collect::<Vec<_>>()
        },
    );
    let y = boxes.iter().find(|(t, _)| t == "pytmux").map(|(_, y)| *y).expect("제목 줄이 안 그려졌다");
    assert!((y - 40.0).abs() < 1.0, "문서가 패널 사각형 위가 아니다: y={y}");
}

#[test]
fn release_note_markdown_paints_code_in_its_own_color_and_marks_bold_roles() {
    // pytmux-844: 서버가 준 항목 마크다운이 역할로 갈려 그려진다 — `코드` 는 본문과 다른 색,
    // 라이선스 본문 같은 코드 블록 줄(`Pre`)은 본문색, 굵게·표 머리·제목은 굵은 얼굴을 요구한다.
    use proto::content::Role;
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 12, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 12, "title": "release-note", "active": true,
                   "content": {"kind": "release-note", "args": {}}}]
    }))
    .unwrap();
    let reply: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "content", "pane": 1, "kind": "release-note",
        "data": {"versions": [{"date": "2026-12-09", "label": "수요일", "items": [
            {"text": "x", "md": "**굵은말** `set zz` [안내](https://pytmux.woojinkim.org/)", "depth": 0}]}]}
    }))
    .unwrap();
    let painted = painted_scene_setup(vec![layout, reply], &[], measured, |scene| {
        scene.painted_texts().map(|t| (t.text.clone(), t.color)).collect::<Vec<_>>()
    });
    let color_of = |needle: &str| painted.iter().find(|(t, _)| t == needle).map(|(_, c)| *c);
    assert_eq!(color_of("set zz"), Some(theme::TURN), "코드 조각이 제 색으로 안 그려졌다: {painted:?}");
    assert_eq!(color_of("굵은말"), Some(palette::FG), "굵은 조각이 따로 안 그려졌다: {painted:?}");
    assert_eq!(color_of("안내"), Some(theme::INVERT_BG), "링크 조각: {painted:?}");
    for (role, bold) in [(Role::Bold, true), (Role::Th, true), (Role::Heading, true), (Role::Text, false)] {
        assert_eq!(SessionView::content_role_bold(role), bold, "{role:?}");
    }
    let code = SessionView::content_role_color(Role::Code);
    assert!(code != palette::FG && code != theme::INVERT_BG && code != palette::DIM);
    assert_eq!(SessionView::content_role_color(Role::Pre), palette::FG, "코드 블록 줄은 본문색");
    // 문단 줄의 조각은 자연폭으로 이어진다 — 표의 열만 칸 상자(조각 끝에 빈칸이 끼던 결함 · 2026-12-09).
    for (role, cell) in [(Role::Key, true), (Role::Th, true), (Role::Td, true), (Role::Text, false),
                         (Role::Bold, false), (Role::Code, false), (Role::Link, false), (Role::Value, false)] {
        assert_eq!(SessionView::doc_cell_aligned(role), cell, "{role:?}");
    }
}

#[test]
fn release_note_inline_runs_follow_each_other_without_a_gap() {
    // pytmux-844 회귀: 한 줄의 굵게·글 조각마다 «칸 수 × 칸 폭» 상자를 주면 한글 자연폭과의 차이가
    // 조각 끝 빈칸으로 남아 줄 가운데가 벌어졌다(macOS frame-dump). 문단 조각은 자연폭으로 잇는다.
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 12, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 12, "title": "release-note", "active": true,
                   "content": {"kind": "release-note", "args": {}}}]
    }))
    .unwrap();
    let reply: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "content", "pane": 1, "kind": "release-note",
        "data": {"versions": [{"date": "2026-12-09", "label": "", "items": [
            {"text": "x", "md": "**굵은말**뒤글 이어짐", "depth": 0}]}]}
    }))
    .unwrap();
    let painted = painted_scene_setup(vec![layout, reply], &[], measured, |scene| {
        scene.painted_texts().map(|t| (t.text.clone(), t.bounds)).collect::<Vec<_>>()
    });
    let at = |needle: &str| painted.iter().find(|(t, _)| t == needle).map(|(_, b)| *b);
    let (Some(bold), Some(next)) = (at("굵은말"), at("뒤글 이어짐")) else {
        panic!("두 조각이 따로 안 그려졌다: {painted:?}");
    };
    let gap = next.min_x() - bold.max_x();
    assert!(gap.abs() < 1.0, "굵은 조각 뒤에 빈칸이 끼었다({gap}px): {bold:?} → {next:?}");
}

// ── 입력 빠른 길(pytmux-782) ──

fn input_bytes(sent: &Sent) -> Vec<Vec<u8>> {
    sent.lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b.clone()),
            _ => None,
        })
        .collect()
}

#[test]
fn a_handled_key_leaves_for_the_server_without_a_pump_tick() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    // 퍼올리기를 **돌리지 않는다** — 키 처리만으로 프레임이 나가야 한다.
    view.handle_key(Key::Char('a'), Mods::NONE);
    assert_eq!(input_bytes(&sent), vec![b"a".to_vec()], "키가 다음 PUMP 를 기다렸다");
    assert!(view.pending.is_empty(), "보낸 것이 큐에 남았다");
}

/// E2 표식(pytmux-782 설계 §5) — 키 · 그 뒤 화면 · 그 뒤 그림이 **표본 하나**를 닫는다.
/// 세 자리(`handle_key` · 화면 메시지 · `render`)가 다 실제로 부르는지를 잰다 — 셋 중
/// 하나의 호출을 지우면 표본이 0 이다(호출부 오라클).
#[test]
fn a_key_its_echo_and_the_next_paint_close_one_latency_sample() {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.handle_key(Key::Char('a'), Mods::NONE);
        tx.send(LinkEvent::Message(Box::new(screen_with_cursor(3, 2)))).unwrap();
        view.pump_headless();
        assert!(view.runtime_stats().key_ms.is_empty(), "그리기 전에 표본을 닫았다");
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let root = app.root_view_id(window_id).unwrap();
        app.update(move |ctx| {
            let mut updated = EntityIdSet::default();
            updated.insert(root);
            presenter.invalidate(WindowInvalidation { updated, ..Default::default() }, ctx);
            presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let samples = handle.read(&*ctx, |v, _| v.runtime_stats().key_ms);
            assert_eq!(samples.len(), 1, "키·에코·그림이 표본 하나가 아니다: {samples:?}");
        })
    })
}

// ── 확정 글자도 같은 빠른 길(pytmux-924) ──
//
// 되돌리면 실패해야 하는 오라클:
//   · `handle_typed` 의 `send_input_now` 호출을 지우면 → 앞의 둘(다음 PUMP 를 기다린다 · 표본 0)
//   · `send_input_now` 의 E2 표식 줄을 지우면           → a_typed_commit_its_echo_and_the_next_paint_close_one_latency_sample
//     (`a_key_its_echo_…` 도 같이 떨어진다 — 두 길이 한 함수다)

#[test]
fn a_typed_commit_leaves_for_the_server_without_a_pump_tick() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    // 퍼올리기를 **돌리지 않는다** — 확정 글자(IME · VK_PACKET)만으로 프레임이 나가야 한다.
    assert!(view.handle_typed("한"));
    assert_eq!(input_bytes(&sent), vec!["한".as_bytes().to_vec()], "확정 글자가 다음 PUMP 를 기다렸다");
    assert!(view.pending.is_empty(), "보낸 것이 큐에 남았다");
}

/// 팝업이 떠 있으면 확정 글자는 팝업 PTY 로(`InputToPane`) — 그 갈래도 지금 나간다.
#[test]
fn a_typed_commit_into_a_popup_also_leaves_without_a_pump_tick() {
    let (mut view, tx, sent) = harness();
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "active": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10, "cx": 11, "cy": 6, "cw": 38, "ch": 8}
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    assert!(view.handle_typed("한"));
    let out = sent.lock().unwrap().clone();
    assert!(
        out.iter().any(|o| matches!(o, Outgoing::InputToPane { pane: 99, data } if data == "한".as_bytes())),
        "팝업으로 간 확정 글자가 다음 PUMP 를 기다렸다: {out:?}"
    );
}

/// E2 표식 — 확정 글자 · 그 뒤 화면 · 그 뒤 그림이 **표본 하나**를 닫는다. 종전에는 이 길이
/// 시계를 안 열어 판의 «키→화면» 이 한글 입력을 아예 안 셌다(실측 101/200 — BS 몫만).
#[test]
fn a_typed_commit_its_echo_and_the_next_paint_close_one_latency_sample() {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.handle_typed("한");
        tx.send(LinkEvent::Message(Box::new(screen_with_cursor(3, 2)))).unwrap();
        view.pump_headless();
        assert!(view.runtime_stats().key_ms.is_empty(), "그리기 전에 표본을 닫았다");
        let (window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let root = app.root_view_id(window_id).unwrap();
        app.update(move |ctx| {
            let mut updated = EntityIdSet::default();
            updated.insert(root);
            presenter.invalidate(WindowInvalidation { updated, ..Default::default() }, ctx);
            presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            let samples = handle.read(&*ctx, |v, _| v.runtime_stats().key_ms);
            assert_eq!(samples.len(), 1, "확정 글자·에코·그림이 표본 하나가 아니다: {samples:?}");
        })
    })
}

/// IME 차례는 그대로다 — 조합(preedit)은 아무것도 안 보내고, 확정분은 앞뒤 키 사이 제자리에 선다.
/// (빠른 길이 큐를 **쌓인 순서대로** 비우는 한 이 차례는 지켜진다 — 따로 쓰는 길을 두면 운다.)
#[test]
fn key_preedit_commit_key_keep_their_order_on_the_wire() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.handle_key(Key::Char('a'), Mods::NONE);
    view.handle_preedit("ㅎ");
    view.handle_preedit("하");
    assert_eq!(input_bytes(&sent), vec![b"a".to_vec()], "조합 중인 글자가 나갔다");
    view.handle_typed("한");
    view.handle_preedit("");
    view.handle_key(Key::Char(' '), Mods::NONE);
    assert_eq!(
        input_bytes(&sent),
        vec![b"a".to_vec(), "한".as_bytes().to_vec(), b" ".to_vec()],
        "키·확정 글자·키의 차례가 뒤바뀌었다"
    );
}

#[test]
fn key_paste_key_keep_their_order_on_the_wire() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.handle_key(Key::Char('a'), Mods::NONE);
    view.paste_from_clipboard_as(clipboard("PASTE", vec![]), PasteEntry::Terminal);
    view.handle_key(Key::Char('b'), Mods::NONE);
    view.pump_headless();
    let kinds: Vec<String> = sent
        .lock()
        .unwrap()
        .iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(format!("key:{}", String::from_utf8_lossy(b))),
            Outgoing::Command(Command::Paste { text }) => Some(format!("paste:{text}")),
            _ => None,
        })
        .collect();
    assert_eq!(kinds, vec!["key:a", "paste:PASTE", "key:b"], "순서가 뒤바뀌었다");
}

/// pytmux-795 S1 — 탭이 바뀌면 화면 낭독기 방송이 **실제로 나간다**(`pump` 가 부른다).
/// 상류 시험 델리게이트는 방송을 버리므로 뷰가 보낸 문장을 `a11y_log_for_test` 에 남긴다.
/// 뮤테이션: `pump` 의 `announce_changes` 호출을 지우면 이 시험이 떨어진다.
/// ⚠ VoiceOver 가 실제로 읽는지는 여기서 못 잰다(사람 몫).
#[test]
fn a_tab_switch_is_announced_to_the_screen_reader() {
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        for msg in tab_preview_tabs() {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (_window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                view.pump(vctx);
                assert!(view.a11y_log_for_test.is_empty(), "첫 스냅샷을 읽었다");
                let switch = serde_json::from_value(serde_json::json!({"t": "status", "windows": [
                    {"index": 0, "name": "하나", "wid": 10},
                    {"index": 1, "name": "둘", "wid": 20, "active": true},
                    {"index": 2, "name": "셋", "wid": 30},
                    {"index": 3, "name": "원격", "wid": 40, "remote": true},
                    {"index": 4, "name": "옛 서버"},
                ]}))
                .unwrap();
                tx.send(LinkEvent::Message(Box::new(switch))).unwrap();
                view.pump(vctx);
                assert!(
                    view.a11y_log_for_test.iter().any(|l| l.contains("둘")),
                    "탭 전환이 방송되지 않았다: {:?}",
                    view.a11y_log_for_test
                );
            });
        });
    });
}

/// pytmux-795 — 포커스된 요소의 접근성 라벨이 **상류가 실제로 묻는 길**
/// (`AppContext::focused_view_accessibility_data` — macOS 호스트 뷰의 `accessibilityValue`
/// 가 부르는 그 함수)로 나온다. 종전에는 `None` 이라 VoiceOver 가 빈 텍스트 영역을 읽었다.
/// 뮤테이션: `impl View for SessionView` 의 `accessibility_data` 오버라이드를 지우거나 그
/// 안의 `focus_label` 호출을 빈 문자열로 바꾸면 이 시험이 떨어진다.
/// ⚠ VoiceOver 가 실제로 읽는지는 여기서 못 잰다(사람 몫).
#[test]
fn the_focused_view_reports_session_tab_and_pane_to_the_screen_reader() {
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        let status = serde_json::from_value(serde_json::json!({"t": "status", "session": "main",
            "windows": [
                {"index": 0, "name": "하나", "wid": 10},
                {"index": 1, "name": "vim", "wid": 20, "active": true},
            ]}))
        .unwrap();
        tx.send(LinkEvent::Message(Box::new(status))).unwrap();
        view.pump_headless();
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let label = app
            .update(move |ctx| ctx.focused_view_accessibility_data(window_id))
            .map(|d| d.content);
        let label = label.expect("세션 뷰가 접근성 데이터를 안 준다(빈 텍스트 영역으로 읽힌다)");
        // 문구(한/영)는 `base` 표 시험이 잰다 — 여기는 세 조각이 실제로 실려 오는가만.
        assert!(label.contains("main") && label.contains("vim"), "라벨: {label}");
        assert!(label.contains("1/1") || label.contains("1 of 1"), "패널 자리 없음: {label}");
    });
}

/// pytmux-786: 내장 테마표의 첫 줄(기본)은 종전에 박혀 있던 팔레트와 **같은 값**이라야 한다 —
/// 기본을 쓰는 사람의 화면이 말없이 달라지면 안 된다. (전역 테마를 바꾸는 시험은 두지 않는다:
/// 병렬 시험의 색을 흔든다. 바뀐 색은 frame-dump 로 본다.)
#[test]
fn the_default_color_theme_is_the_old_hardcoded_palette() {
    let t = &base::color_theme::COLOR_THEMES[0];
    assert_eq!(t.name, "default");
    assert_eq!(rgb(t.fg), palette::FG);
    assert_eq!(rgb(t.bg), palette::BG);
    let table = [
        (NamedColor::Black, palette::BLACK),
        (NamedColor::Red, palette::RED),
        (NamedColor::Green, palette::GREEN),
        (NamedColor::Yellow, palette::YELLOW),
        (NamedColor::Blue, palette::BLUE),
        (NamedColor::Magenta, palette::MAGENTA),
        (NamedColor::Cyan, palette::CYAN),
        (NamedColor::White, palette::WHITE),
        (NamedColor::BrightBlack, palette::BR_BLACK),
        (NamedColor::BrightRed, palette::BR_RED),
        (NamedColor::BrightGreen, palette::BR_GREEN),
        (NamedColor::BrightYellow, palette::BR_YELLOW),
        (NamedColor::BrightBlue, palette::BR_BLUE),
        (NamedColor::BrightMagenta, palette::BR_MAGENTA),
        (NamedColor::BrightCyan, palette::BR_CYAN),
        (NamedColor::BrightWhite, palette::BR_WHITE),
    ];
    assert_eq!(table.len(), ALL_NAMED.len());
    for (color, want) in table {
        assert_eq!(named(color), want, "{color:?}");
    }
}

/// pytmux-786 2조각: OS 외관 이벤트가 **뷰까지** 닿아 `theme auto` 의 캔버스 팔레트를 바꾼다.
///
/// 헤드리스 플랫폼의 `system_theme()` 은 늘 Light 라(`warpui_core` test delegate), 어두움으로
/// 세워 둔 뒤 **우리 콜백**(`app_callbacks().on_os_appearance_changed`)을 부르면 밝은 테마로
/// 넘어가야 한다 — 콜백이 안 달렸거나 `system_theme()` 을 안 읽거나 전역을 안 갱신하면 운다.
/// 전역을 잠깐 흔들므로 끝에서 반드시 되돌린다(드롭 가드).
#[test]
fn the_os_appearance_event_switches_the_auto_theme_palette() {
    struct Restore;
    impl Drop for Restore {
        fn drop(&mut self) {
            set_active_theme("default");
            set_os_dark(true);
        }
    }
    let _restore = Restore;
    let table = base::color_theme::COLOR_THEMES;
    let dark_bg = rgb(table[base::color_theme::resolve_index("auto", true)].bg);
    let light_bg = rgb(table[base::color_theme::resolve_index("auto", false)].bg);
    assert_ne!(dark_bg, light_bg);

    set_active_theme("auto");
    set_os_dark(true);
    assert_eq!(canvas_bg(), dark_bg, "어두운 OS 의 auto");
    warpui::App::test((), |mut app| async move {
        app.update(|ctx| {
            let mut cb = crate::app_callbacks()
                .on_os_appearance_changed
                .expect("OS 외관 콜백이 달려 있어야 한다");
            cb(ctx);
        });
    });
    assert_eq!(canvas_bg(), light_bg, "이벤트 뒤 밝은 OS 의 auto");

    // 고정 테마는 이벤트를 무시한다.
    set_active_theme("dracula");
    set_os_dark(true);
    warpui::App::test((), |mut app| async move {
        app.update(|ctx| {
            let mut cb = crate::app_callbacks().on_os_appearance_changed.unwrap();
            cb(ctx);
        });
    });
    assert_eq!(canvas_bg(), rgb(table[base::color_theme::index_of("dracula")].bg));
}

// ── 검색 맞은 곳 전체 강조(pytmux-789) ───────────────────────────────────────

#[test]
fn search_match_highlight_style_from_the_server_reaches_the_painted_cells() {
    // 서버가 맞은 곳 글자에 `{"b":"yellow","f":"black"}` 을 얹어 보내면(정본
    // `highlight_segs`) 합성 캔버스의 **그 칸들만** 그 색으로 그려진다 — 한 행에 둘.
    let (mut view, tx, _sent) = harness();
    let hl = serde_json::json!({"b": "yellow", "f": "black"});
    let screen = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1,
        "rows": [[["ab", {}], ["foo", hl], ["cd", {}], ["foo", hl]]],
        "cursor": null, "wrap": [], "top": 0
    }))
    .unwrap();
    for msg in [layout_one_pane(), screen] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let canvas = view.composite_for_paint().expect("합성이 없다");
    let hit = |x: usize| canvas.cell(x, 0).unwrap().style.bg.is_some();
    for x in 0..12 {
        let want = (2..5).contains(&x) || (7..10).contains(&x);
        assert_eq!(hit(x), want, "칸 {x} 의 강조 배경");
    }
}

// ── «서버에 연결되어 있지 않습니다» 판(pytmux-798) ─────────────────────────────
// 판이 서 있는지는 `ended` 가 쥔다. 단추는 서버 시작(0) · 앱 종료(1).

static GONE_START_OK: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
static GONE_START_ERR: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

fn fake_start_ok(_: &str) -> Result<(), String> {
    GONE_START_OK.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    Ok(())
}

fn fake_start_err(_: &str) -> Result<(), String> {
    GONE_START_ERR.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    Err("boom".to_owned())
}

/// 서버가 끝나(`Bye`) 판이 선 뷰. 서버 시작 길은 시험용으로 갈아 끼워 두었다.
fn ended_view() -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Bye))).unwrap();
    view.pump_headless();
    assert!(view.is_ended());
    (view, tx, sent)
}

#[test]
fn server_gone_panel_stands_when_the_server_ended_and_renders() {
    let (view, _tx, _sent) = ended_view();
    assert!(view.ended.is_some(), "ended 에서 판이 안 섰다");
    assert_eq!(view.gone_pick, 0, "처음 고른 단추는 서버 시작이어야 한다");
    assert_eq!(SERVER_GONE_BUTTONS[2], "취소");

    let cancel = [(Key::Escape, Mods::NONE)];
    for (keys, visible) in [(&[][..], true), (cancel.as_slice(), false)] {
        let (painted, dimmed) = painted_scene(
            vec![layout_one_pane(), ServerMessage::Bye],
            keys,
            |scene| {
                let texts = scene.painted_texts().map(|word| word.text.clone()).collect::<Vec<_>>();
                let dimmed = scene.layers().flat_map(|layer| layer.rects.iter()).any(|rect| {
                    matches!(rect.background, warpui::elements::Fill::Solid(c) if c == theme::DIM_SCRIM)
                });
                (texts, dimmed)
            },
        );
        assert_eq!(painted_contains(&painted, t("서버에 연결되어 있지 않습니다")), visible);
        assert_eq!(dimmed, visible);
        if !visible {
            assert!(painted_contains(&painted, t("연결 끊김 · Enter 로 다시 열기")));
        }
    }
}

#[test]
fn server_gone_escape_dismisses_and_enter_reopens() {
    let (mut view, _tx, _sent) = ended_view();
    let reason = view.ended.clone();
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(!view.server_gone_visible());
    assert_eq!(view.ended, reason);
    assert!(view.live_flash().unwrap().text.starts_with(t("연결 끊김 · Enter 로 다시 열기")));
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(view.server_gone_visible());
    assert_eq!(view.gone_pick, 0);
    assert!(!view.server_gone_busy());
}

#[test]
fn server_gone_cancel_button_and_bottom_click() {
    use base::chrome::ClickTarget;

    let (mut view, _tx, _sent) = ended_view();
    assert!(view.handle_key(Key::Left, Mods::NONE));
    assert_eq!(view.gone_pick, 2);
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(!view.server_gone_visible());
    assert!(!view.quit_requested());
    assert!(!view.panel_click(base::PanelTarget::ConfirmButton(1)));

    view.note_flash("transient".into(), Severity::Info);
    assert!(view.chrome_click(ClickTarget::DismissMessage));
    assert!(view.flash.is_none());
    assert!(view.live_flash().is_some());
    assert!(!view.server_gone_visible());

    assert!(view.chrome_click(ClickTarget::ReopenServerGone));
    assert!(view.server_gone_visible());
    assert!(view.panel_click(base::PanelTarget::ConfirmButton(2)));
    assert!(!view.server_gone_visible());
    assert!(view.is_ended());
    assert!(!view.quit_requested());
}

// 런처 스레드와 같은 수신 경로에 결과를 보낸다. 기다리는 동안에는 타이밍에 기대지 않는다.
fn pending_server_start(view: &mut SessionView) -> std::sync::mpsc::Sender<Result<(), String>> {
    let (tx, rx) = std::sync::mpsc::channel();
    view.gone_start = Some(rx);
    view.gone_start_waiting = true;
    tx
}

#[test]
fn server_gone_cancel_ignores_late_start_success() {
    let (mut view, _tx, _sent) = ended_view();
    let result = pending_server_start(&mut view);
    assert!(view.server_gone_busy());
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    result.send(Ok(())).unwrap();
    assert!(!view.poll_server_start());
    assert!(view.gone_start.is_none());
    assert!(!view.supervisor.attempting());
    assert!(!view.server_gone_visible());
    assert!(view.is_ended());
    assert!(view.gone_error.is_none());
}

#[test]
fn server_gone_cancel_ignores_late_start_failure_after_reopening() {
    let (mut view, _tx, _sent) = ended_view();
    let result = pending_server_start(&mut view);
    assert!(view.panel_click(base::PanelTarget::ConfirmButton(2)));
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(!view.server_gone_busy());
    result.send(Err("late failure".into())).unwrap();
    assert!(!view.poll_server_start());
    assert!(view.gone_start.is_none());
    assert!(view.gone_error.is_none());
    assert!(view.server_gone_visible());
}

#[test]
fn server_gone_cancel_drops_reconnect_result_and_old_eof() {
    use std::sync::{Arc, Mutex, mpsc};
    use std::time::Duration;

    let (mut view, old_tx, _sent) = harness();
    let (release, wait) = mpsc::channel();
    let wait = Mutex::new(wait);
    let (started, entered) = mpsc::channel();
    let (fresh, fresh_tx, _) = ServerLink::detached("cancelled reconnect");
    let fresh = Mutex::new(Some(fresh));
    let connector: proto::supervise::Connector = Arc::new(move |_, _, _| {
        started.send(()).unwrap();
        wait.lock().unwrap().recv_timeout(Duration::from_secs(5)).unwrap();
        Ok(fresh.lock().unwrap().take().unwrap())
    });
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connector);
    old_tx.send(LinkEvent::Message(Box::new(ServerMessage::Bye))).unwrap();
    view.pump_headless();
    let reason = view.ended.clone();

    view.reconnect_now();
    entered.recv_timeout(Duration::from_secs(5)).unwrap();
    assert!(view.server_gone_busy());
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(!view.supervisor.attempting());
    assert!(!view.server_gone_busy());

    release.send(()).unwrap();
    old_tx.send(LinkEvent::Ended("old EOF".into())).unwrap();
    // 취소한 재접속은 새 링크를 놓으므로 그 이벤트 채널이 닫힌다.
    pump_until(&mut view, |_| fresh_tx.send(LinkEvent::Ended("late EOF".into())).is_err());
    view.pump_headless();
    assert_eq!(view.ended, reason);
    assert!(!view.server_gone_visible());
    assert!(view.gone_error.is_none());
}

#[test]
fn server_gone_after_cold_restart_can_dismiss_but_cannot_start_or_reconnect() {
    let (mut view, _tx, _sent) = ended_view();
    view.restart_cold_pending = || true;
    assert!(view.server_gone_busy());

    assert!(!view.panel_click(base::PanelTarget::ConfirmButton(0)));
    assert!(view.gone_start.is_none());
    assert!(view.panel_click(base::PanelTarget::ConfirmButton(2)));
    assert!(!view.server_gone_visible());
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    view.handle_key(Key::Enter, Mods::NONE);
    assert!(view.gone_start.is_none());
    assert!(view.server_gone_busy());

    view.reconnect_now();
    assert!(!view.supervisor.attempting());
    assert!(!view.quit_requested());

    assert!(view.handle_key(Key::Escape, Mods::NONE));
    view.restart_cold_pending = || false;
    view.note_restart_cold_error("launcher failed");
    assert!(view.server_gone_visible());
    assert!(!view.server_gone_busy());
    assert!(view.gone_error.as_deref().unwrap().contains("launcher failed"));
}

#[test]
fn server_gone_restart_reuses_the_pending_starter() {
    use std::sync::{Mutex, mpsc};
    use std::time::Duration;

    struct StarterGate {
        entered: mpsc::Sender<()>,
        release: mpsc::Receiver<()>,
    }
    static GATE: Mutex<Option<StarterGate>> = Mutex::new(None);

    let (mut view, _tx, _sent) = ended_view();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    let (entered, started) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    *GATE.lock().unwrap() = Some(StarterGate { entered, release: wait });
    view.server_starter = |_| {
        let gate = GATE.lock().unwrap().take().expect("시작 함수가 겹쳐 불렸다");
        gate.entered.send(()).unwrap();
        gate.release.recv_timeout(Duration::from_secs(5)).map_err(|e| e.to_string())
    };

    assert!(view.handle_key(Key::Enter, Mods::NONE));
    started.recv_timeout(Duration::from_secs(5)).unwrap();
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(view.handle_key(Key::Enter, Mods::NONE));
    assert!(view.server_gone_busy());
    release.send(()).unwrap();
    pump_until(&mut view, |v| !v.server_gone_busy());
    assert!(!view.is_ended());
    assert_eq!(pushers.lock().unwrap().len(), 1);
}

#[test]
fn server_gone_new_ending_resets_dismissal() {
    let (mut view, _tx, _sent) = ended_view();
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(!view.server_gone_visible());
    assert!(view.apply_lifecycle(Happening::Ended("new ending".into())));
    assert!(view.server_gone_visible());
    assert_eq!(view.ended.as_deref(), Some("new ending"));
}

#[test]
fn server_gone_quit_button_requests_quit() {
    let (mut view, _tx, _sent) = ended_view();
    assert!(!view.quit_requested());
    view.handle_key(Key::Right, Mods::NONE);
    assert_eq!(view.gone_pick, 1);
    view.handle_key(Key::Enter, Mods::NONE);
    assert!(view.quit_requested(), "앱 종료가 quit_requested 를 안 세웠다");
    let (mut view, _tx, _sent) = ended_view();
    view.handle_key(Key::Char('q'), Mods::NONE);
    assert!(view.quit_requested(), "q 단축키");
    let (mut view, _tx, _sent) = ended_view();
    assert!(view.panel_click(base::PanelTarget::ConfirmButton(1)));
    assert!(view.quit_requested(), "마우스로 앱 종료");
}

#[test]
fn server_gone_start_button_starts_the_server_and_reconnects() {
    let (mut view, _tx, _sent) = ended_view();
    let (connect, pushers) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    view.server_starter = fake_start_ok;
    let before = GONE_START_OK.load(std::sync::atomic::Ordering::SeqCst);
    view.handle_key(Key::Enter, Mods::NONE); // 처음 고른 것 = 서버 시작
    pump_until(&mut view, |v| !v.is_ended() && v.gone_start.is_none());
    assert!(GONE_START_OK.load(std::sync::atomic::Ordering::SeqCst) > before, "서버 시작 길이 안 불렸다");
    assert_eq!(pushers.lock().unwrap().len(), 1, "다시 붙지 않았다");
    assert!(!view.quit_requested());
}

#[test]
fn server_gone_start_failure_shows_the_reason_and_can_be_retried() {
    let (mut view, _tx, _sent) = ended_view();
    view.server_starter = fake_start_err;
    view.handle_key(Key::Char('s'), Mods::NONE);
    pump_until(&mut view, |v| v.gone_error.is_some());
    assert_eq!(view.gone_error.as_deref(), Some("boom"));
    assert!(view.is_ended(), "실패했는데 판이 걷혔다");
    let _ = view.render_server_gone();
    let n = GONE_START_ERR.load(std::sync::atomic::Ordering::SeqCst);
    view.handle_key(Key::Enter, Mods::NONE); // 다시 고른다
    pump_until(&mut view, |v| GONE_START_ERR.load(std::sync::atomic::Ordering::SeqCst) > n && v.gone_start.is_none());
    assert_eq!(view.gone_error.as_deref(), Some("boom"));
}

#[test]
fn reconnected_lifts_the_server_gone_panel() {
    let (mut view, _tx, _sent) = ended_view();
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    view.gone_error = Some("옛 사유".into());
    view.gone_pick = 1;
    view.apply_lifecycle(Happening::Reconnected);
    assert!(!view.gone_dismissed);
    assert!(view.ended.is_none() && !view.is_ended(), "Reconnected 에 판이 안 걷혔다");
    assert!(view.gone_error.is_none());
    assert_eq!(view.gone_pick, 0);
}

#[test]
fn keys_do_not_reach_the_pane_after_dismissing_the_server_gone_panel() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    tx.send(LinkEvent::Message(Box::new(ServerMessage::Bye))).unwrap();
    view.pump_headless();
    assert!(view.is_ended());
    sent.lock().unwrap().clear();
    assert!(view.handle_key(Key::Escape, Mods::NONE));
    assert!(!view.server_gone_visible());
    for key in [Key::Char('x'), Key::Char('a'), Key::Backspace, Key::Up] {
        view.handle_key(key, Mods::NONE);
    }
    view.handle_typed("한글");
    view.handle_paste("붙임");
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    assert!(
        !out.iter().any(|o| matches!(o, Outgoing::Input(_) | Outgoing::InputToPane { .. })),
        "연결이 끊겼는데 입력이 패널로 갔다: {out:?}"
    );
    assert!(!view.quit_requested(), "단추 밖 키가 앱을 끝냈다");
    assert!(view.is_ended());
    assert!(!view.handle_wheel(true, Some((1, 1))));
    assert!(!view.handle_mouse_down((1, 1), false));
}

// ── pytmux-795 S2 · 패널 본문 낭독 배선 ──────────────────────────────────────────

/// 한 패널(`layout_one_pane`)의 화면 메시지.
fn a11y_screen(rows: &[&str]) -> ServerMessage {
    let rows: Vec<serde_json::Value> =
        rows.iter().map(|r| serde_json::json!([[r, {}]])).collect();
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": rows, "cursor": [0, 0], "wrap": [], "top": 0
    }))
    .unwrap()
}

/// pytmux-795 S2 — 활성 패널에 새로 생긴 글이 **`pump` 를 지나** 화면 낭독기 방송으로 나간다.
/// 첫 화면은 무음이고, 새 줄만 읽는다(이미 있던 프롬프트를 다시 읽지 않는다).
/// 디바운스는 0 으로 둔다 — 박자는 아래 `pane_text_waits_for_quiet…` 가 시각을 넘겨 잰다
/// (고정 sleep 없이).
/// 뮤테이션: `pump` 의 `read_pane_text` 호출을 지우면 이 시험이 떨어진다.
/// ⚠ VoiceOver 가 실제로 읽는지는 여기서 못 잰다(사람 몫).
#[test]
fn new_pane_output_is_read_to_the_screen_reader() {
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        view.a11y_text = base::announce_text::PaneTextReader::new(base::announce_text::TextLimits {
            debounce_ms: 0,
            ..Default::default()
        });
        for msg in [layout_one_pane(), a11y_screen(&["$ "])] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (_window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                view.pump(vctx);
                assert!(view.a11y_log_for_test.is_empty(), "첫 화면을 읽었다: {:?}", view.a11y_log_for_test);
                let out = a11y_screen(&["$ ls", "a.txt  b.txt", "$ "]);
                tx.send(LinkEvent::Message(Box::new(out))).unwrap();
                view.pump(vctx);
                let log = view.a11y_log_for_test.clone();
                assert!(
                    log.iter().any(|l| l.contains("a.txt  b.txt")),
                    "새 출력 줄이 방송되지 않았다: {log:?}"
                );
                assert!(
                    !log.iter().any(|l| l.starts_with("$ ")),
                    "이미 있던 프롬프트 줄을 통째로 다시 읽었다(증분이 아니다): {log:?}"
                );
                // 대조군 — 같은 화면이 또 와도 다시 읽지 않는다.
                let before = view.a11y_log_for_test.len();
                tx.send(LinkEvent::Message(Box::new(a11y_screen(&["$ ls", "a.txt  b.txt", "$ "]))))
                    .unwrap();
                view.pump(vctx);
                assert_eq!(view.a11y_log_for_test.len(), before, "바뀐 것이 없는데 또 읽었다");
            });
        });
    });
}

/// 디바운스·상한·재접속 — 뷰의 창 없는 절반(`pane_text_line`)에 **시각을 넘겨** 잰다.
#[test]
fn pane_text_waits_for_quiet_caps_floods_and_resets_on_reconnect() {
    let (mut view, tx, _sent) = harness();
    for msg in [layout_one_pane(), a11y_screen(&["$ "])] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let limits = view.a11y_text.limits();
    assert_eq!(view.pane_text_line(0), None, "첫 화면을 읽었다");
    // 새 줄이 와도 디바운스가 차기 전에는 안 읽는다.
    tx.send(LinkEvent::Message(Box::new(a11y_screen(&["$ make", "ok"])))).unwrap();
    view.pump_headless();
    assert_eq!(view.pane_text_line(10), None, "디바운스 전에 읽었다");
    let said = view.pane_text_line(10 + limits.debounce_ms).expect("조용해진 뒤에도 안 읽었다");
    assert!(said.contains("ok"), "{said:?}");
    // 폭주 — 상한을 넘는 줄은 요약 한 문장으로.
    let flood: Vec<String> = (0..40).map(|i| format!("line {i}")).collect();
    let flood_refs: Vec<&str> = flood.iter().map(String::as_str).collect();
    tx.send(LinkEvent::Message(Box::new(a11y_screen(&flood_refs)))).unwrap();
    view.pump_headless();
    let t0 = 1_000;
    assert_eq!(view.pane_text_line(t0), None);
    let said = view.pane_text_line(t0 + limits.debounce_ms).expect("폭주를 영영 안 읽었다");
    assert!(said.contains("line 39"), "요약에 마지막 줄이 없다: {said:?}");
    assert!(!said.contains("line 10\n"), "상한을 넘는 줄을 다 읽었다: {said:?}");
    assert!(said.chars().count() <= limits.max_chars + 80, "상한을 넘었다: {said:?}");
    // 재접속 — 다음 화면은 «첫 스냅샷»이라 통째로 읽지 않는다.
    view.a11y_text.reset();
    tx.send(LinkEvent::Message(Box::new(a11y_screen(&["다시 붙은 화면", "전부"])))).unwrap();
    view.pump_headless();
    assert_eq!(view.pane_text_line(5_000), None);
    assert_eq!(view.pane_text_line(5_000 + limits.debounce_ms), None, "재동기 화면을 읽었다");
}

/// 호출부 오라클 — 재접속 갈래가 낭독기를 되감는다(뮤테이션 = 그 줄을 지우면 빨개진다).
#[test]
fn reconnect_resets_the_pane_text_reader() {
    let src = include_str!("session_view.rs");
    let at = src.find("Happening::Reconnected => {").expect("재접속 갈래를 못 찾았다");
    let arm = &src[at..];
    let arm = &arm[..arm.find("\n            }").expect("갈래 끝")];
    let code: String = arm.lines().map(|l| l.split("//").next().unwrap_or("")).collect();
    assert!(code.contains("self.a11y_text.reset()"), "재접속이 낭독기를 되감지 않는다");
}

// ── pytmux-794 · 상태줄 자물쇠 ────────────────────────────────────────────────────

/// 설정 `secure-keyboard-entry` 를 켜면 **하단 상태줄**에 자물쇠 칩이 선다(캔버스 뒤에
/// 그려진다). 끄면 없다(대조군). 이 시험 프로세스에서는 앱 활성 알림이 안 오므로 쥐지
/// 않은 상태다 — 그러면 칩은 **흐린 색**이어야 한다(막지 않는 것을 막는 것처럼 그리지 않는다).
/// 뮤테이션: 상태줄의 `lock_chip` 호출을 지우면 이 시험이 떨어진다.
#[test]
fn secure_keyboard_entry_shows_a_lock_in_the_status_bar() {
    let paint = |on: bool| {
        painted_scene_setup(
            vec![layout_one_pane(), a11y_screen(&["HELLO-ORACLE"])],
            &[],
            move |v| v.config.secure_keyboard_entry = on,
            |scene| {
                scene
                    .painted_texts()
                    .map(|t| (t.text.clone(), t.color))
                    .collect::<Vec<_>>()
            },
        )
    };
    let on = paint(true);
    let lock_at = on.iter().position(|(t, _)| t.contains("보안 입력"));
    let canvas_at = on.iter().position(|(t, _)| t.contains("HELLO-ORACLE"));
    assert!(lock_at.is_some(), "자물쇠 칩이 없다: {on:?}");
    assert!(lock_at > canvas_at, "자물쇠가 상태줄이 아닌 자리에 그려졌다: {on:?}");
    let (label, color) = &on[lock_at.unwrap()];
    let want = base::secure_input::lock_badge(true, crate::secure_input::SUPPORTED, false)
        .expect("켰는데 표식이 없다");
    assert_eq!(label.trim(), want.label(), "표식 글자가 판정과 다르다");
    assert_eq!(*color, palette::DIM, "쥐지 않았는데 강조색이다(거짓 안심)");
    let off = paint(false);
    assert!(
        !off.iter().any(|(t, _)| t.contains("보안 입력")),
        "설정이 꺼졌는데 자물쇠가 섰다: {off:?}"
    );
}

// ── pytmux-794·795 · GUI 만의 메뉴 토글(보안 키보드 입력 · 낭독 일시중지) ─────────────────

/// F10 → «pytmux» 막대(서버 표면 줄이 없으면 넷째 칸) → 목록을 열고 `key` 줄까지 내려 `Enter`.
/// 줄은 **키로** 찾는다(자리를 박지 않는다 — client/CLAUDE.md «키로 찾는다»).
fn choose_menu_row(view: &mut SessionView, key: &str) {
    view.handle_key(Key::Function(10), Mods::NONE);
    let last = view.screens.menu_bar_labels().len() - 1;
    for _ in 0..last {
        view.handle_key(Key::Right, Mods::NONE);
    }
    view.handle_key(Key::Enter, Mods::NONE);
    let rows = view.screens.menu_rows();
    let at = rows
        .iter()
        .position(|r| matches!(r, base::MenuRow::Item(e) if e.key == key))
        .unwrap_or_else(|| panic!("«pytmux» 막대에 {key} 줄이 없다: {rows:?}"));
    while view.screens.menu_cursor() != Some(at) {
        view.handle_key(Key::Down, Mods::NONE);
    }
    view.handle_key(Key::Enter, Mods::NONE);
}

/// pytmux-794 — 메뉴의 «보안 키보드 입력» 줄이 설정 `secure-keyboard-entry` 를 **뒤집고**, 토글이라
/// 메뉴가 안 닫히며, 다시 고르면 되돌아간다(설정 판과 같은 `flip_config` 길 · 쓰기는 하네스의 사물함).
/// 뮤테이션: `apply_action` 의 `flip_config("secure-keyboard-entry")` 호출을 지우면 떨어진다.
#[test]
fn the_menu_toggles_secure_keyboard_entry() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    assert!(!view.config.secure_keyboard_entry, "기본값은 꺼짐이라야 한다");
    choose_menu_row(&mut view, "secure_keyboard_entry");
    assert!(view.config.secure_keyboard_entry, "메뉴에서 골랐는데 설정이 안 켜졌다");
    assert_eq!(view.screens.top(), Some(Screen::Menu), "토글인데 메뉴가 닫혔다");
    view.handle_key(Key::Enter, Mods::NONE);
    assert!(!view.config.secure_keyboard_entry, "다시 골랐는데 안 꺼졌다");
}

/// 메뉴 줄 옆의 ●/○ 가 **지금 값**을 말한다 — 켠 설정이면 «보안 키보드 입력 (macOS)  ●».
/// 뮤테이션: `menu_toggles` 의 `secure_keyboard_entry` 칸을 `false` 로 박으면 떨어진다.
#[test]
fn the_native_menu_toggles_paint_their_state() {
    let mut keys = vec![(Key::Function(10), Mods::NONE)];
    keys.extend(std::iter::repeat_n((Key::Right, Mods::NONE), 3));
    keys.push((Key::Enter, Mods::NONE));
    let on = painted_after_setup(vec![layout_one_pane()], &keys, |v| v.config.secure_keyboard_entry = true);
    assert!(painted_contains(&on, "보안 키보드 입력 (macOS)  ●"), "켰는데 ● 가 아니다: {on:?}");
    assert!(painted_contains(&on, "화면 낭독 일시중지  ○"), "낭독은 안 멈췄는데 ○ 가 아니다: {on:?}");
    let off = painted_after(vec![layout_one_pane()], &keys);
    assert!(painted_contains(&off, "보안 키보드 입력 (macOS)  ○"), "껐는데 ○ 가 아니다: {off:?}");
}

/// pytmux-795 — 팔레트 `screen-reader-pause` 가 낭독을 멈춘다(메뉴 말고 **명령** 입구).
/// 뮤테이션: `PALETTE` 의 그 줄을 지우면 떨어진다.
#[test]
fn the_palette_pauses_pane_reading() {
    let (mut view, tx, _sent) = harness();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    view.pump_headless();
    let mut keys = colon_typed("screen-reader-pause");
    keys.push((Key::Enter, Mods::NONE));
    for (key, mods) in keys {
        view.handle_key(key, mods);
    }
    assert!(view.a11y_text.is_paused(), "팔레트에서 골랐는데 낭독이 안 멈췄다");
}

/// pytmux-795 — 메뉴의 «화면 낭독 일시중지» 가 패널 본문 읽기를 멈추고 **그 사실을 방송**한다. 멈춘 동안의
/// 출력은 안 읽고, 재개할 때도 밀린 것을 한꺼번에 안 읽는다(그것이 곧 폭주다). 재개 뒤 새 출력은 읽는다.
/// 뮤테이션: `ToggleScreenReaderPause` 갈래의 `a11y_queue.push` · `announce_changes` 의 `a11y_queue` 비우기 ·
/// `set_paused` 호출 — 셋 다 지우면 이 시험이 떨어진다. ⚠ VoiceOver 가 실제로 읽는지는 사람 몫이다.
#[test]
fn the_menu_pauses_and_resumes_pane_reading_and_says_so() {
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        view.a11y_text = base::announce_text::PaneTextReader::new(base::announce_text::TextLimits {
            debounce_ms: 0,
            ..Default::default()
        });
        for msg in [layout_one_pane(), a11y_screen(&["$ "])] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (_window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                view.pump(vctx);
                let paused = base::i18n::t("패널 낭독 일시중지").to_owned();
                let resumed = base::i18n::t("패널 낭독 재개").to_owned();
                let close_menu = |view: &mut SessionView| {
                    while view.screens.top().is_some() {
                        view.handle_key(Key::Escape, Mods::NONE);
                    }
                };

                choose_menu_row(view, "screen_reader_pause");
                assert!(view.a11y_text.is_paused(), "메뉴에서 골랐는데 낭독이 안 멈췄다");
                close_menu(view);
                view.pump(vctx);
                assert!(
                    view.a11y_log_for_test.contains(&paused),
                    "멈췄다는 말이 방송되지 않았다: {:?}",
                    view.a11y_log_for_test
                );

                // 멈춘 동안의 출력은 안 읽는다.
                tx.send(LinkEvent::Message(Box::new(a11y_screen(&["$ make", "FLOOD-WHILE-PAUSED"]))))
                    .unwrap();
                view.pump(vctx);
                view.pump(vctx);
                assert!(
                    !view.a11y_log_for_test.iter().any(|l| l.contains("FLOOD-WHILE-PAUSED")),
                    "멈춘 동안 출력을 읽었다: {:?}",
                    view.a11y_log_for_test
                );

                choose_menu_row(view, "screen_reader_pause");
                assert!(!view.a11y_text.is_paused(), "다시 골랐는데 재개되지 않았다");
                close_menu(view);
                view.pump(vctx);
                assert!(
                    view.a11y_log_for_test.contains(&resumed),
                    "재개했다는 말이 방송되지 않았다: {:?}",
                    view.a11y_log_for_test
                );
                assert!(
                    !view.a11y_log_for_test.iter().any(|l| l.contains("FLOOD-WHILE-PAUSED")),
                    "재개하자 밀린 출력을 한꺼번에 읽었다: {:?}",
                    view.a11y_log_for_test
                );

                // 대조군 — 재개 뒤 새 출력은 읽는다(멈춤이 영영 걸린 것이 아니다).
                tx.send(LinkEvent::Message(Box::new(a11y_screen(&[
                    "$ make",
                    "FLOOD-WHILE-PAUSED",
                    "AFTER-RESUME",
                ]))))
                .unwrap();
                view.pump(vctx);
                assert!(
                    view.a11y_log_for_test.iter().any(|l| l.contains("AFTER-RESUME")),
                    "재개 뒤 새 출력을 안 읽었다: {:?}",
                    view.a11y_log_for_test
                );
            });
        });
    });
}

// ── kitty 그림(pytmux-793 S2) ─────────────────────────────────────────────────
//
// 와이어 정본 = `serverio._append_img_frames`·`_handle_img_get`. 헤드리스 하네스는 칸 폭이 0이라
// 실제 그리기는 `splitter_tests` 가 산수로 재고, 여기서는 **무엇을 어디에 그리라고 넘기나**와
// **바이트를 청하나**를 잰다.

fn img_msgs(top: usize, alt: bool, row: i64) -> Vec<ServerMessage> {
    [
        serde_json::json!({"t": "screen", "pane": 1, "alt": alt, "top": top,
                           "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []}),
        serde_json::json!({"t": "img-put", "hash": "h1", "fmt": 24, "w": 1, "h": 1, "size": 3}),
        serde_json::json!({"t": "img-place", "pane": 1, "alt": false, "placements": [
            {"hash": "h1", "row": row, "col": 2, "cols": 4, "rows": 2}]}),
    ]
    .into_iter()
    .map(|v| serde_json::from_value(v).unwrap())
    .collect()
}

/// 배치를 먹이고 → 나간 `img-get` 수 → 바이트(1×1 RGB `[1,2,3]` = `AQID`)를 먹인 뒤의 그림들.
fn img_view(top: usize, alt: bool, row: i64) -> (usize, Vec<crate::images::ImageDraw>) {
    let (mut view, tx, sent) = harness();
    for m in std::iter::once(layout_one_pane()).chain(img_msgs(top, alt, row)) {
        tx.send(LinkEvent::Message(Box::new(m))).unwrap();
    }
    view.pump_headless();
    view.pump_headless();
    let gets = sent
        .lock()
        .unwrap()
        .iter()
        .filter(|o| matches!(o, Outgoing::ImgGet { hash } if hash == "h1"))
        .count();
    let data = serde_json::json!({"t": "img-data", "hash": "h1", "off": 0, "total": 3, "data": "AQID"});
    tx.send(LinkEvent::Message(Box::new(serde_json::from_value(data).unwrap()))).unwrap();
    view.pump_headless();
    (gets, view.image_draws())
}

#[test]
fn a_placed_image_is_requested_once_and_then_drawn_at_row_minus_top() {
    let (gets, draws) = img_view(10, false, 11);
    assert_eq!(gets, 1, "배치가 가리키는 바이트를 한 번 청하지 않았다");
    assert_eq!(draws.len(), 1, "바이트가 다 왔는데 그림이 안 넘어갔다");
    let d = &draws[0];
    // 패널 (0,0) · col 2 · 화면 줄 = row 11 - top 10 = 1.
    assert_eq!((d.x, d.y, d.cols, d.rows, d.clip), (2, 1, 4, 2, [0, 0, 80, 4]));
    assert_eq!((d.asset.width(), d.asset.height()), (1, 1));
}

#[test]
fn an_image_of_the_other_screen_or_scrolled_away_is_not_drawn() {
    // 대조군은 위 시험이다(같은 배치가 그려진다) — 여기는 화면만 바꾼다.
    let (_, alt) = img_view(10, true, 11);
    assert!(alt.is_empty(), "main 화면의 그림이 alt 화면 위에 그려졌다");
    let (_, above) = img_view(10, false, 8);
    assert!(above.is_empty(), "화면 위로 다 흘러간 그림이 그려졌다");
}

/// 팝업(id 99 · 내용 (11,6) 38×8)이 뜬 판에 `msgs` 를 먹이고 바이트까지 먹인 뒤의 그림들.
fn popup_img_layout() -> serde_json::Value {
    serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24, "title": "sh", "active": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8}
    })
}

fn img_view_with(msgs: Vec<serde_json::Value>) -> Vec<crate::images::ImageDraw> {
    img_view_cell(msgs, None)
}

/// `cell` = 우리가 서버에 알린 장치 픽셀 칸(논리 × 배율 1).
fn img_view_cell(msgs: Vec<serde_json::Value>, cell: Option<(f32, f32)>) -> Vec<crate::images::ImageDraw> {
    let (mut view, tx, _sent) = harness();
    if let Some((w, h)) = cell {
        view.note_device_cell(w, h, 1.);
        view.report_grid(80, 24);
    }
    for v in std::iter::once(popup_img_layout()).chain(msgs) {
        tx.send(LinkEvent::Message(Box::new(serde_json::from_value(v).unwrap()))).unwrap();
    }
    view.pump_headless();
    view.pump_headless();
    let data = serde_json::json!({"t": "img-data", "hash": "h1", "off": 0, "total": 3, "data": "AQID"});
    tx.send(LinkEvent::Message(Box::new(serde_json::from_value(data).unwrap()))).unwrap();
    view.pump_headless();
    view.image_draws()
}

fn img_put() -> serde_json::Value {
    serde_json::json!({"t": "img-put", "hash": "h1", "fmt": 24, "w": 1, "h": 1, "size": 3})
}

#[test]
fn an_image_inside_the_popup_is_drawn_in_the_popup_content_rect() {
    // 팝업 화면에는 `alt` 칸이 없다(서버가 안 싣는다) — 그래도 그려져야 한다.
    let draws = img_view_with(vec![
        serde_json::json!({"t": "screen", "pane": 99, "top": 0,
                           "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []}),
        img_put(),
        serde_json::json!({"t": "img-place", "pane": 99, "alt": false, "placements": [
            {"hash": "h1", "row": 1, "col": 2, "cols": 4, "rows": 2}]}),
        // 다음 레이아웃(+ 서버가 뒤이어 다시 보내는 팝업 화면)이 와도 팝업(트리 밖) 패널의 배치는
        // 놓지 않는다 — 서버는 바뀐 것이 없으면 배치 목록을 다시 안 보낸다.
        popup_img_layout(),
        serde_json::json!({"t": "screen", "pane": 99, "top": 0,
                           "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []}),
    ]);
    assert_eq!(draws.len(), 1, "팝업 안 그림이 안 그려졌다");
    let d = &draws[0];
    assert_eq!((d.x, d.y, d.clip), (11 + 2, 6 + 1, [11, 6, 38, 8]), "팝업 내용 자리에 안 앉았다");
}

#[test]
fn a_back_pane_image_under_the_popup_is_hidden_but_beside_it_is_drawn() {
    let place = |col: u16| {
        vec![
            serde_json::json!({"t": "screen", "pane": 1, "alt": false, "top": 0,
                               "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []}),
            img_put(),
            serde_json::json!({"t": "img-place", "pane": 1, "alt": false, "placements": [
                {"hash": "h1", "row": 6, "col": col, "cols": 4, "rows": 2, "z": -3, "x": 5, "y": 7}]}),
        ]
    };
    assert!(img_view_with(place(20)).is_empty(), "팝업 밑의 뒤 패널 그림이 팝업 위로 새어 나왔다");
    let beside = img_view_with(place(60));
    assert_eq!(beside.len(), 1, "팝업과 안 겹치는 뒤 패널 그림까지 지웠다");
    // z·셀 안 오프셋·서버 칸이 그대로 넘어간다(아직 칸 크기를 안 알렸으니 서버 기본 10×20).
    let d = &beside[0];
    assert_eq!((d.z, d.off, d.server_cell), (-3, (5, 7), crate::images::SERVER_DEFAULT_CELL_PX));
    // 칸 크기를 알렸으면 서버는 그 칸으로 셌다 — 오프셋을 옮기는 비도 그 값이다.
    let told = img_view_cell(place(60), Some((14., 28.)));
    assert_eq!(told.first().map(|d| d.server_cell), Some((14., 28.)), "알린 칸 크기를 그림에 안 넘겼다");
}

#[test]
fn an_image_in_a_folded_pane_is_drawn_at_its_display_row() {
    // S3: 접힌 화면도 그린다 — 서버가 줄을 이 클라의 표시 행 좌표(`top` 계열)로 옮겨 보낸다.
    // 표시 행 0..4 = 원본 (10)·(11..14 접힘)·(15)·(16) · top = 10. 원본 15 에 선 그림은 표시 행 2
    // → 서버가 `row = 10 + 2 = 12` 로 보낸다 → 화면 줄 2.
    // 서버 `_screen_frame` 접힘 갈래의 모양 그대로(`view` 칸이 있다).
    let draws = img_view_with(vec![
        serde_json::json!({"t": "screen", "pane": 1, "alt": false, "top": 10,
            "rows": [[["a", {}]], [["b", {}]], [["c", {}]], [["d", {}]]],
            "cursor": null, "wrap": [],
            "view": {"map": [[10, 10], [11, 14], [15, 15], [16, 16]], "folded": [11]}}),
        img_put(),
        serde_json::json!({"t": "img-place", "pane": 1, "alt": false, "placements": [
            {"hash": "h1", "row": 12, "col": 3, "cols": 2, "rows": 1}]}),
    ]);
    assert_eq!(draws.len(), 1, "접힌 패널의 그림을 안 그렸다");
    assert_eq!((draws[0].x, draws[0].y), (3, 2), "표시 행 좌표로 안 앉았다");
}

#[test]
fn the_canvas_overlay_is_handed_the_image_draws() {
    // 헤드리스로는 오버레이의 그리기가 칸 폭 0 가드에서 돌아가 호출을 지워도 위 시험이 초록이다 —
    // 그래서 캔버스를 짓는 자리에 그 넘김이 있는지를 잰다(`splitter_tests` 의 `paint` 쪽과 짝).
    let src = include_str!("session_view.rs");
    let n = src
        .lines()
        .filter(|l| !l.trim_start().starts_with("//"))
        .filter(|l| l.contains(".with_images(self.image_draws())"))
        .count();
    assert_eq!(n, 1, "캔버스 오버레이에 그림을 안 넘긴다");
}

#[test]
fn scrolling_between_recent_crops_reuses_pixels_and_evicts_older_crops() {
    let (mut view, tx, _sent) = harness();
    view.decoded = crate::images::DecodedCache::with_budget(4);
    let feed = |v: serde_json::Value| tx.send(LinkEvent::Message(Box::new(serde_json::from_value(v).unwrap()))).unwrap();
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    let screen = |top| serde_json::json!({"t": "screen", "pane": 1, "alt": false, "top": top,
                                           "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []});
    feed(screen(0));
    feed(serde_json::json!({"t": "img-put", "hash": "h", "fmt": 24, "w": 3, "h": 1, "size": 9}));
    let placements: Vec<_> = (0..3).map(|x| serde_json::json!({
        "hash": "h", "row": x * 4, "col": 0, "cols": 1, "rows": 1, "src": [x, 0, 1, 1],
    })).collect();
    feed(serde_json::json!({"t": "img-place", "pane": 1, "alt": false, "placements": placements}));
    view.pump_headless();
    view.pump_headless();
    feed(serde_json::json!({"t": "img-data", "hash": "h", "off": 0, "total": 9, "data": "AQIDBAUGBwgJ"}));

    let draw_at = |view: &mut SessionView, top, pixel| {
        feed(screen(top));
        view.pump_headless();
        let draws = view.image_draws();
        assert_eq!(draws.len(), 1);
        assert_eq!(draws[0].asset.rgba_bytes()[0], pixel);
    };
    for (top, pixel) in [(0, 1), (4, 4), (8, 7), (4, 4), (8, 7)] {
        draw_at(&mut view, top, pixel);
    }
    assert_eq!(view.decoded.decodes(), 3, "바로 돌아온 조각을 다시 풀었다");
    assert_eq!(view.decoded.unplaced_bytes(), 4, "최근에 안 보이게 된 조각 하나를 쥐어야 한다");

    draw_at(&mut view, 0, 1);
    assert_eq!(view.decoded.decodes(), 4, "예산 밖으로 밀려난 조각을 다시 풀어야 한다");
}

#[test]
fn an_animation_frame_that_comes_back_is_neither_refetched_nor_redecoded() {
    // 서버의 자동 재생 = 배치의 `hash` 만 바뀐 `img-place`(정본 `kittygfx` ★ 자동 재생). 뷰를 끝까지
    // 몰아 h1 → h2 → h1 → h2 로 돌린다 — 두 바퀴째는 바이트도(`proto` LRU) RGBA 도(`DecodedCache`)
    // 다시 만들지 않는다. 프레임 끝의 `retain` 호출을 지우면 배치 잃은 h1 이 LRU 에 안 오른다.
    let (mut view, tx, sent) = harness();
    let feed = |v: serde_json::Value| tx.send(LinkEvent::Message(Box::new(serde_json::from_value(v).unwrap()))).unwrap();
    let place = |h: &str| {
        serde_json::json!({"t": "img-place", "pane": 1, "alt": false, "placements": [
            {"hash": h, "row": 0, "col": 0, "cols": 2, "rows": 1}]})
    };
    tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
    feed(serde_json::json!({"t": "screen", "pane": 1, "alt": false, "top": 0,
                            "rows": [[["x", {}]]], "cursor": [0, 0], "wrap": []}));
    for (h, b64) in [("h1", "AQID"), ("h2", "BAUG")] {
        feed(serde_json::json!({"t": "img-put", "hash": h, "fmt": 24, "w": 1, "h": 1, "size": 3}));
        feed(place(h));
        view.pump_headless();
        view.pump_headless();
        feed(serde_json::json!({"t": "img-data", "hash": h, "off": 0, "total": 3, "data": b64}));
        view.pump_headless();
        assert_eq!(view.image_draws().len(), 1, "{h} 가 안 그려졌다");
    }
    assert_eq!(view.decoded.decodes(), 2);
    assert_eq!(view.decoded.unplaced_bytes(), 4, "배치 잃은 h1 의 RGBA 를 LRU 에 안 쥐었다");
    for (h, px) in [("h1", [1, 2, 3, 255]), ("h2", [4, 5, 6, 255]), ("h1", [1, 2, 3, 255])] {
        feed(place(h));
        view.pump_headless();
        let draws = view.image_draws();
        assert_eq!(draws.len(), 1, "돌아온 {h} 가 안 그려졌다");
        assert_eq!(draws[0].asset.rgba_bytes(), px, "{h} 자리에 다른 프레임 픽셀이 그려졌다");
    }
    assert_eq!(view.decoded.decodes(), 2, "반복 재생이 프레임을 다시 풀었다");
    let gets = sent.lock().unwrap().iter().filter(|o| matches!(o, Outgoing::ImgGet { .. })).count();
    assert_eq!(gets, 2, "돌아온 프레임 바이트를 다시 청했다");
}

// ── pytmux-795 S3 · 맥 텍스트 영역 모형 배선 ─────────────────────────────────────

// 호스트가 없는 OS에서도 모형·통지 시험은 같은 게시 함수를 직접 거친다.
fn pump_with_text_area(view: &mut SessionView, ctx: &mut ViewContext<SessionView>) {
    view.pump(ctx);
    #[cfg(not(target_os = "macos"))]
    view.publish_text_area(ctx);
}

#[test]
fn only_the_mac_host_receives_a_text_area_from_pump() {
    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        for msg in [layout_one_pane(), screen_with_cursor(1, 0)] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        assert!(view.text_area_model().is_some());
        let (_, handle) = app.add_window(warpui::platform::WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                crate::a11y_text_area::clear_for_test();
                view.pump(vctx);
                assert_eq!(crate::a11y_text_area::current_text().is_some(), cfg!(target_os = "macos"));
            });
        });
    });
}

/// pytmux-795 S4 — ★ 호출부 오라클: `pump` 가 글이 바뀌면 낭독기에 값 통지를, 삽입점만
/// 움직이면 선택 통지를 보내고, **같은 화면이면 아무것도** 안 보낸다. 칸 자리
/// (`accessibilityFrameForRange:` 의 재료)도 패널 안쪽 자리에서 싣는다.
/// 시험 판에는 키 창이 없다(`active_window() == None`) — 그때는 각 창이 알린다(`should_publish`).
/// 박자(250ms)는 `a11y_clock` 을 1초씩 뒤로 밀어 넘긴다 — «안 보냈다» 가 박자 탓이 아니게.
/// 뮤테이션: 모형 게시 호출을 지우면 · `text_area_geometry` 가 `None` 을 주면 ·
/// 패널 자리(`pane_rect`)를 빼면 · 변화 비교 없이 늘 알리면 떨어진다.
/// ⚠ AppKit 에 실제로 가는 길(`host_view.m`)과 VoiceOver 청취는 여기서 못 잰다.
#[test]
fn pump_notifies_the_screen_reader_only_when_the_text_area_changes() {
    use warpui::platform::WindowStyle;

    let screen = |rows: serde_json::Value, cursor: [u16; 2]| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "rows": rows, "cursor": cursor, "wrap": [], "top": 0
        }))
        .unwrap()
    };
    // 패널을 (2, 1) 에 둔다 — 칸 자리가 패널 안쪽 자리를 더하는지 보이게.
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 6, "active": 1,
        "panes": [{"id": 1, "x": 2, "y": 1, "w": 70, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap();
    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        crate::a11y_text_area::clear_for_test();
        for msg in [layout, screen(serde_json::json!([[["$ l", {}]]]), [3, 0])] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (_window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                let me = vctx.window_id();
                let both = base::a11y_text::Change { value: true, selection: true };
                pump_with_text_area(view, vctx);
                assert_eq!(
                    crate::a11y_text_area::take_posted(),
                    vec![(me, both)],
                    "첫 모형을 낭독기에 알리지 않았다"
                );
                // 같은 화면 — 박자가 지나도 아무것도 안 보낸다.
                view.note_cell_size(8.0, 16.0);
                view.note_canvas_for_test(4.0, 30.0, 800.0, 600.0);
                view.a11y_clock -= std::time::Duration::from_secs(1);
                pump_with_text_area(view, vctx);
                assert_eq!(crate::a11y_text_area::take_posted(), vec![], "같은 화면인데 또 알렸다");
                // 칸 자리 = 캔버스 자리 + 패널 안쪽 자리(2, 1) × 칸.
                let (cw, ch) = view.cell_px.get().expect("칸 크기");
                let cv = view.canvas_px.get().expect("캔버스 자리");
                assert_eq!(
                    crate::a11y_text_area::current_geometry(),
                    Some(base::a11y_text::CellGeometry {
                        left: f64::from(cv.left + 2.0 * cw),
                        top: f64::from(cv.top + ch),
                        cell_w: f64::from(cw),
                        cell_h: f64::from(ch),
                    }),
                    "칸 자리가 패널 첫 칸이 아니다"
                );
                // 글이 바뀌었다 → 값(과 삽입점).
                tx.send(LinkEvent::Message(Box::new(screen(serde_json::json!([[["$ ls", {}]]]), [4, 0]))))
                    .unwrap();
                view.a11y_clock -= std::time::Duration::from_secs(1);
                pump_with_text_area(view, vctx);
                assert_eq!(
                    crate::a11y_text_area::take_posted(),
                    vec![(me, both)],
                    "글이 바뀌었는데 알리지 않았다"
                );
                // 삽입점만 움직였다 → 선택 통지만.
                tx.send(LinkEvent::Message(Box::new(screen(serde_json::json!([[["$ ls", {}]]]), [1, 0]))))
                    .unwrap();
                view.a11y_clock -= std::time::Duration::from_secs(1);
                pump_with_text_area(view, vctx);
                assert_eq!(
                    crate::a11y_text_area::take_posted(),
                    vec![(me, base::a11y_text::Change { value: false, selection: true })],
                    "삽입점만 움직였는데 값까지 알렸다(또는 안 알렸다)"
                );
            });
        });
    });
}

/// pytmux-795 S3 — `pump` 가 활성 패널의 보이는 글을 텍스트 영역 모형으로 내놓는다(맥 호스트
/// 뷰가 `accessibilityValue`·줄 ↔ 위치를 거기서 답한다). 판이 뜨면 거둬들인다(`None` → 상류 동작).
/// 뮤테이션: 모형 게시 호출을 지우면 · `text_area_model` 의 판 판정을 지우면 · 커서를 안 넘기면 떨어진다.
/// ⚠ ObjC 쪽과 VoiceOver 실제 낭독은 여기서 못 잰다(이 상자는 Windows · 사람 몫).
#[test]
fn pump_publishes_the_active_pane_text_area() {
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        crate::a11y_text_area::clear_for_test();
        // 커서는 (열 0, 행 1) — 삽입점이 글 머리(0)도 끝(19)도 아닌 둘째 줄 머리(5)여야 한다.
        let screen: ServerMessage = serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["$ ls", {}]], [["a.txt  b.txt", {}]], [["$ ", {}]]],
            "cursor": [0, 1], "wrap": [], "top": 0
        }))
        .unwrap();
        for msg in [layout_one_pane(), screen] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        let (_window_id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        app.update(move |ctx| {
            handle.update(ctx, |view, vctx| {
                pump_with_text_area(view, vctx);
                assert_eq!(
                    crate::a11y_text_area::current_text().as_deref(),
                    Some("$ ls\na.txt  b.txt\n$"),
                    "pump 가 활성 패널 글을 텍스트 영역으로 내놓지 않았다"
                );
                assert_eq!(
                    crate::a11y_text_area::current_insertion(),
                    Some(5),
                    "커서(열 0, 행 1)가 삽입점으로 이어지지 않았다"
                );
                // 판이 뜨면 패널 글을 거둔다 — 그때 키와 눈은 판에 있다.
                view.screens.open(base::screens::Screen::Keys);
                pump_with_text_area(view, vctx);
                assert_eq!(
                    crate::a11y_text_area::current_text(),
                    None,
                    "판이 떠 있는데 패널 글을 텍스트 영역으로 내놓았다"
                );
            });
        });
    });
}

// ── 한/영 자동 전환(pytmux-869 · 정본 `tests/test_ime_autoswitch_client.py` 의 짝) ─────────────────
//
// 상태 기계의 답은 `proto/tests/ime_autoswitch_conformance.rs` 가 정본 답지로 잰다. 여기서 재는 것은
// **배선**이다 — 키·확정분이 상태 기계에 닿는가, 나온 일이 실제로 서버로 나가는가, 꺼져 있으면 한
// 바이트도 안 다른가(I5), 피드백이 배지 자리에 서는가(호출부까지).

fn autoswitch_view(mode: &str, knows_fix: bool) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    let actions: Vec<&str> = if knows_fix { vec!["input", "ime-fix"] } else { vec!["input"] };
    let caps: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "server_caps", "actions": actions})).unwrap();
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "a", "active": true}], "ime_autoswitch": mode,
    }))
    .unwrap();
    for msg in [caps, layout_one_pane(), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    (view, tx, sent)
}

fn type_chars(view: &mut SessionView, s: &str) {
    for c in s.chars() {
        view.handle_key(Key::Char(c), Mods::NONE);
    }
}

/// 나간 것 — 평소 입력 바이트는 이어 붙이고, `ime-fix` 는 따로 모은다.
fn autoswitch_out(view: &mut SessionView, sent: &Sent) -> (Vec<u8>, Vec<Command>) {
    view.pump_headless();
    let mut bytes = Vec::new();
    let mut fixes = Vec::new();
    for o in sent.lock().unwrap().drain(..) {
        match o {
            Outgoing::Input(b) => bytes.extend(b),
            Outgoing::Command(c @ Command::ImeFix { .. }) => fixes.push(c),
            _ => {}
        }
    }
    (bytes, fixes)
}

fn bs_bytes() -> Vec<u8> {
    base::keys::encode_kbd(Key::Backspace, Mods::NONE, 0).expect("Backspace 바이트")
}

#[test]
fn cmd_prompt_first_and_later_ime_commits_keep_consecutive_key_sequences() {
    for prior in [None, Some((Key::Enter, Mods::NONE)), Some((Key::Char('c'), Mods { ctrl: true, alt: false }))] {
        let (mut view, _tx, sent) = autoswitch_view("on", true);
        if let Some((key, mods)) = prior {
            type_chars(&mut view, "echo prep words");
            view.handle_key(key, mods);
            autoswitch_out(&mut view, &sent);
        }
        for _ in 0..2 {
            let before = view.autoswitch_seq;
            view.handle_preedit("ㄷ");
            assert_eq!(view.autoswitch_seq, before);
            view.handle_typed("ㄷ");
            assert_eq!(view.autoswitch.word(), "ㄷ");
            let (seq, pane) = view.autoswitch_seen.unwrap();
            assert_eq!((seq, pane), (view.autoswitch_seq, view.state.active_pane()));
            view.handle_preedit("텨");
            view.handle_preedit("턋");
            view.handle_typed("턋");
            view.handle_preedit("");
            assert_eq!(view.autoswitch_seen.unwrap().0, seq + 1);
            assert_eq!(view.autoswitch_seq, seq + 1);
            assert_eq!(view.autoswitch.word(), "ㄷ턋");
            view.handle_key(Key::Char(' '), Mods::NONE);
            let (_, fixes) = autoswitch_out(&mut view, &sent);
            assert!(matches!(fixes.as_slice(), [Command::ImeFix { expect, replace, .. }]
                             if expect == "ㄷ턋" && replace == "exit"), "{fixes:?}");
        }
    }
}

#[test]
fn prompt_command_requires_the_capability_first_word_and_no_claude_pane() {
    for (caps, lacks, claude, prefix, expected) in [
        (vec![], vec![], None, "", false),
        (vec!["ime-fix-check-prompt"], vec!["ime-fix-check-prompt"], None, "", false),
        (vec!["ime-fix-check-prompt"], vec![], Some("idle"), "", false),
        (vec!["ime-fix-check-prompt"], vec![], None, "echo ", false),
        (vec!["ime-fix-check-prompt"], vec![], None, "", true),
    ] {
        // 능력 광고는 연결의 첫 프레임만 받으므로 `autoswitch_view` 뒤에 다시 보낼 수 없다.
        let (mut view, tx, sent) = harness();
        let caps = serde_json::json!({"t": "server_caps", "actions": ["input", "ime-fix"], "caps": caps});
        let status = serde_json::json!({
            "t": "status", "windows": [{"index": 0, "name": "a", "active": true}], "ime_autoswitch": "on",
            "view_lacks": lacks, "panes_claude": [{"id": 1, "claude": claude}],
        });
        for msg in [serde_json::from_value(caps).unwrap(), layout_one_pane(), serde_json::from_value(status).unwrap()] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        type_chars(&mut view, prefix);
        autoswitch_out(&mut view, &sent);
        view.handle_typed("약");
        view.handle_key(Key::Char(' '), Mods::NONE);
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        if expected {
            assert_eq!(bytes, "약".as_bytes());
            assert!(matches!(fixes.as_slice(), [Command::ImeFix { check_prompt: true, replace, .. }] if replace == "dir"));
        } else {
            assert_eq!(bytes, "약 ".as_bytes());
            assert!(fixes.is_empty());
        }
    }
}

#[test]
fn a_space_after_a_wrong_layout_word_sends_ime_fix_not_a_space() {
    let (mut view, _tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud ");
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert_eq!(bytes, b"dkssud", "글자는 평소대로 가고, 스페이스는 평소 입력으로 안 간다");
    assert_eq!(
        fixes,
        vec![Command::ImeFix {
            pane: 1,
            expect: "dkssud".into(),
            replace: "안녕".into(),
            then: " ".into(),
            wait_ms: 150,
            fallback: None,
            id: 1,
            check_left: false,
            check_prompt: false,
        }],
        "스페이스가 `ime-fix` 로 안 나갔다"
    );
}

#[test]
fn a_punctuation_mark_is_a_word_boundary_too_and_rides_as_then() {
    // pytmux-960 · 863 Q3 — 경계는 스페이스 + `. , ? !`. 그 글자가 `then` 에 실리고 평소 입력으로 따로
    // 안 간다(I3) · 되돌리기는 «교정 글 + 그 글자» 를 원문 + 그 글자로. 제안 표시도 그 경계에서 끝난다.
    let (mut view, _tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud.");
    view.handle_key(Key::Backspace, Mods::NONE);
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert_eq!(bytes, b"dkssud", "문장부호가 평소 입력으로 따로 갔다");
    let bs = String::from_utf8(bs_bytes()).unwrap();
    assert_eq!(
        fixes,
        vec![
            Command::ImeFix {
                pane: 1,
                expect: "dkssud".into(),
                replace: "안녕".into(),
                then: ".".into(),
                wait_ms: 150,
                fallback: None,
                id: 1,
                check_left: false,
                check_prompt: false,
            },
            Command::ImeFix {
                pane: 1,
                expect: "안녕.".into(),
                replace: "dkssud".into(),
                then: ".".into(),
                wait_ms: 150,
                fallback: Some(bs),
                id: 2,
                check_left: false,
                check_prompt: false,
            },
        ],
        "문장부호 경계가 교정 · 되돌리기로 안 나갔다"
    );
    let (mut view, _tx, sent) = autoswitch_view("suggest", true);
    type_chars(&mut view, "dkssud ");
    autoswitch_out(&mut view, &sent);
    type_chars(&mut view, "x,");
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert!(view.ime_overlay(&canvas).is_none(), "문장부호 경계가 지났는데 제안이 남았다");
}

#[test]
fn off_is_byte_identical_and_an_old_server_gets_a_plain_space() {
    // I5 — 꺼져 있으면 키마다 종전과 같은 바이트. 켜져 있어도 서버가 `ime-fix` 를 모르면(옛 서버)
    // 스페이스는 평소 입력이다 — 그 갈래의 바이트도 꺼진 것과 **한 바이트도 안 다르다**.
    let keys = "dkssud gksrmf hello ";
    let mut outs = Vec::new();
    for (mode, knows) in [("off", true), ("on", false), ("suggest", true)] {
        let (mut view, _tx, sent) = autoswitch_view(mode, knows);
        type_chars(&mut view, keys);
        view.handle_key(Key::Backspace, Mods::NONE);
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        assert!(fixes.is_empty(), "{mode}/{knows}: 교정이 나갔다 {fixes:?}");
        outs.push(bytes);
    }
    let mut want = keys.as_bytes().to_vec();
    want.extend(bs_bytes());
    for out in &outs {
        assert_eq!(out, &want);
    }
}

/// `claude` 설정(pytmux-962)의 뷰 — 패널 1 의 `panes_claude[].claude` 를 `claude_state` 로 싣는다.
fn autoswitch_view_claude(claude_state: Option<&str>) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = autoswitch_view("claude", true);
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "a", "active": true}],
        "panes_claude": [{"id": 1, "claude": claude_state}],
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(status))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    (view, tx, sent)
}

#[test]
fn claude_setting_corrects_only_in_a_claude_pane_and_is_off_bytes_elsewhere() {
    // pytmux-962 · 정본 `test_ime_autoswitch_claude` 의 짝 — Claude 패널은 `on` 과 같은 교정, 그 밖
    // 패널(`claude` 칸이 null · 패널이 목록에 없다)은 `off` 와 한 바이트도 안 다르고 상태도 0(I5).
    let keys = "dkssud gksrmf hello ";
    let mut want = keys.as_bytes().to_vec();
    want.extend(bs_bytes());
    for state in [None, Some("")] {
        let (mut view, _tx, sent) = autoswitch_view_claude(state);
        type_chars(&mut view, keys);
        view.handle_key(Key::Backspace, Mods::NONE);
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        assert!(fixes.is_empty(), "{state:?}: 셸 패널에서 교정이 나갔다 {fixes:?}");
        assert_eq!(bytes, want, "{state:?}: off 와 바이트가 다르다");
        assert_eq!(view.autoswitch.mode(), base::ime_autoswitch::Mode::Off);
        assert_eq!(view.autoswitch.word(), "", "셸 패널에서 낱말 버퍼가 쌓였다");
    }
    let (mut on, _t1, on_sent) = autoswitch_view("on", true);
    let (mut cl, _t2, cl_sent) = autoswitch_view_claude(Some("idle"));
    for v in [&mut on, &mut cl] {
        type_chars(v, "dkssud ");
        v.handle_key(Key::Backspace, Mods::NONE);
    }
    let on_out = autoswitch_out(&mut on, &on_sent);
    let cl_out = autoswitch_out(&mut cl, &cl_sent);
    assert_eq!(cl_out, on_out, "Claude 패널은 on 과 같게 군다");
    assert_eq!(cl_out.1.len(), 2, "교정 · 되돌리기 {:?}", cl_out.1);
}

#[test]
fn claude_setting_drops_the_word_when_claude_ends_mid_word() {
    let (mut view, tx, sent) = autoswitch_view_claude(Some("idle"));
    type_chars(&mut view, "dkssud");
    let status: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "a", "active": true}], "panes_claude": [],
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(status))).unwrap();
    view.pump_headless();
    type_chars(&mut view, " ");
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert!(fixes.is_empty(), "{fixes:?}");
    assert_eq!(bytes, b"dkssud ".to_vec());
}

#[test]
fn a_remote_view_sends_ime_fix_unless_the_view_lacks_it() {
    // pytmux-961 — 원격(페더레이션) 보기도 `ime-fix` 를 보낸다(서버가 상류로 중계한다). 상류가 옛 판이면
    // 서버가 status 의 `view_lacks` 에 싣고, 그때 스페이스는 평소 입력이다(정본 `server_knows` 와 같다).
    for (lacks, want_fix) in [(vec![], true), (vec!["ime-fix"], false)] {
        let (mut view, tx, sent) = autoswitch_view("on", true);
        let status: ServerMessage = serde_json::from_value(serde_json::json!({
            "t": "status", "windows": [{"index": 0, "name": "⇄h:a", "active": true, "remote": true}],
            "ime_autoswitch": "on", "view_lacks": lacks,
        }))
        .unwrap();
        tx.send(LinkEvent::Message(Box::new(status))).unwrap();
        view.pump_headless();
        sent.lock().unwrap().clear();
        type_chars(&mut view, "dkssud ");
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        if want_fix {
            assert_eq!(bytes, b"dkssud");
            assert!(matches!(&fixes[..], [Command::ImeFix { expect, .. }] if expect == "dkssud"), "{fixes:?}");
        } else {
            assert!(fixes.is_empty(), "상류가 모르는데 교정이 나갔다 {fixes:?}");
            assert_eq!(bytes, b"dkssud ", "스페이스는 평소 입력으로 정확히 한 번");
        }
    }
}

#[test]
fn autoswitch_checks_left_only_if_the_effective_server_supports_it() {
    for (caps, lacks, expected) in [
        (vec![], vec![], false),
        (vec!["ime-fix-check-left"], vec!["ime-fix-check-left"], false),
        (vec!["ime-fix-check-left"], vec![], true),
    ] {
        let (mut view, tx, sent) = harness();
        let advertised = serde_json::from_value(serde_json::json!({
            "t": "server_caps", "actions": ["input", "ime-fix"], "caps": caps,
        }))
        .unwrap();
        let status = serde_json::from_value(serde_json::json!({
            "t": "status", "windows": [{"index": 0, "name": "⇄h:a", "active": true, "remote": true}],
            "ime_autoswitch": "on", "view_lacks": lacks,
        }))
        .unwrap();
        for msg in [advertised, layout_one_pane(), status] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        sent.lock().unwrap().clear();
        for _ in 0..3 {
            view.handle_key(Key::Backspace, Mods::NONE);
        }
        type_chars(&mut view, "gksrmf ");
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        let mut want = bs_bytes().repeat(3);
        want.extend_from_slice(b"gksrmf");
        if expected {
            assert!(matches!(fixes.as_slice(), [Command::ImeFix { check_left: true, .. }]), "{fixes:?}");
        } else {
            want.push(b' ');
            assert!(fixes.is_empty(), "{fixes:?}");
        }
        assert_eq!(bytes, want);
    }
}

#[test]
fn backspace_right_after_a_fix_undoes_it_with_the_backspace_as_fallback() {
    let (mut view, _tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud ");
    view.handle_key(Key::Backspace, Mods::NONE);
    let (_, fixes) = autoswitch_out(&mut view, &sent);
    let bs = String::from_utf8(bs_bytes()).unwrap();
    assert_eq!(
        fixes.last(),
        Some(&Command::ImeFix {
            pane: 1,
            expect: "안녕 ".into(),
            replace: "dkssud".into(),
            then: " ".into(),
            wait_ms: 150,
            fallback: Some(bs),
            id: 2,
            check_left: false,
            check_prompt: false,
        }),
        "되돌리기가 안 나갔다(또는 거절 갈래의 Backspace 가 실리지 않았다)"
    );
    // 다음 Backspace 는 평소대로다 — 창은 «다음 입력 하나» 뿐이다.
    view.handle_key(Key::Backspace, Mods::NONE);
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert!(fixes.is_empty() && bytes == bs_bytes(), "{bytes:?} {fixes:?}");
}

#[test]
fn a_stray_key_in_the_undo_window_passes_through_and_closes_it() {
    for stray in [Key::Left, Key::Char('a'), Key::Enter, Key::Function(5)] {
        let (mut view, _tx, sent) = autoswitch_view("on", true);
        type_chars(&mut view, "dkssud ");
        autoswitch_out(&mut view, &sent);
        view.handle_key(stray, Mods::NONE);
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        let want = base::keys::encode_kbd(stray, Mods::NONE, 0).unwrap_or_default();
        assert!(fixes.is_empty(), "{stray:?}: 엉뚱한 키가 교정을 냈다");
        assert_eq!(bytes, want, "{stray:?}: 창 안의 엉뚱한 키가 평소와 다르게 갔다");
        view.handle_key(Key::Backspace, Mods::NONE);
        let (bytes, fixes) = autoswitch_out(&mut view, &sent);
        assert!(fixes.is_empty(), "{stray:?}: 창이 안 닫혀 Backspace 가 되돌리기가 됐다");
        assert_eq!(bytes, bs_bytes());
    }
}

#[test]
fn ime_commits_feed_the_word_and_a_chunk_splits_at_the_space() {
    let (mut view, _tx, sent) = autoswitch_view("on", true);
    // 한글 자판으로 영어를 쳤다 — 확정분은 `handle_typed` 로 온다(§8.1: 덩어리에 스페이스가 끼면 거기서 가른다).
    view.handle_typed("ㅗ디ㅣㅐ 가");
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert_eq!(String::from_utf8(bytes).unwrap(), "ㅗ디ㅣㅐ가");
    assert!(
        matches!(&fixes[..], [Command::ImeFix { expect, replace, .. }] if expect == "ㅗ디ㅣㅐ" && replace == "hello"),
        "{fixes:?}"
    );
}

#[test]
fn a_space_while_composing_or_after_a_reset_is_a_plain_space() {
    // 조합 중(preedit)의 스페이스는 판정하지 않는다.
    let (mut view, _tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud");
    view.handle_preedit("ㅎ");
    view.handle_key(Key::Char(' '), Mods::NONE);
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert!(fixes.is_empty() && bytes == b"dkssud ", "{bytes:?} {fixes:?}");
    // 마우스 · 붙여넣기 · 판이 먹은 키(키 번호가 끊김)는 버퍼를 비운다(§8.3).
    let resets: [(&str, fn(&mut SessionView)); 3] = [
        ("mouse", |v| {
            v.handle_mouse_down((1, 1), false);
        }),
        ("paste", |v| {
            v.handle_paste("x");
        }),
        ("screen", |v| {
            v.screens.open(base::screens::Screen::Commands);
            v.handle_key(Key::Char('q'), Mods::NONE);
            v.handle_key(Key::Escape, Mods::NONE);
        }),
    ];
    for (name, reset) in resets {
        let (mut view, _tx, sent) = autoswitch_view("on", true);
        type_chars(&mut view, "dkssud");
        reset(&mut view);
        assert!(view.screens.top().is_none(), "{name}: 판이 남았다");
        view.handle_key(Key::Char(' '), Mods::NONE);
        let (_, fixes) = autoswitch_out(&mut view, &sent);
        assert!(fixes.is_empty(), "{name}: 비워야 할 버퍼로 판정했다 {fixes:?}");
    }
}

#[test]
fn a_popup_takes_keys_without_the_word_buffer() {
    let (mut view, tx, sent) = autoswitch_view("on", true);
    let popup: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}],
        "popup": {"id": 99, "x": 10, "y": 1, "w": 40, "h": 3, "cx": 11, "cy": 2, "cw": 38, "ch": 1},
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(popup))).unwrap();
    view.pump_headless();
    sent.lock().unwrap().clear();
    type_chars(&mut view, "dkssud ");
    let (_, fixes) = autoswitch_out(&mut view, &sent);
    assert!(fixes.is_empty(), "팝업 PTY 에 교정을 보냈다 {fixes:?}");
}

#[test]
fn the_fix_reply_paints_feedback_on_the_badge_spot_even_without_a_badge() {
    // §9.3 — 회신이 통과면 `[EN→한]` 이 배지 자리에 선다. 입력기를 몰라도(배지 없음) 선다.
    let (mut view, tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud ");
    autoswitch_out(&mut view, &sent);
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert!(view.ime_overlay(&canvas).is_none(), "회신 전에 피드백이 섰다(입력기도 모른다)");
    let reply: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "ime_fix", "ok": true, "why": "ok", "pane": 1, "id": 1}))
            .unwrap();
    tx.send(LinkEvent::Message(Box::new(reply))).unwrap();
    view.pump_headless();
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    let pill = view.ime_overlay(&canvas).expect("교정 회신 뒤 피드백이 배지 자리에 없다");
    assert_eq!(pill.feedback, Some("EN→한"));
    assert!(pill.left, "한글로 갔는데 손잡이가 영문 쪽이다");
    // 거절 회신은 피드백이 없고 되돌리기 창을 닫는다.
    let (mut view, tx, sent) = autoswitch_view("on", true);
    type_chars(&mut view, "dkssud ");
    let refused: ServerMessage = serde_json::from_value(
        serde_json::json!({"t": "ime_fix", "ok": false, "why": "noecho", "pane": 1, "id": 1}),
    )
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(refused))).unwrap();
    view.pump_headless();
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert!(view.ime_overlay(&canvas).is_none(), "거절인데 피드백이 섰다");
    autoswitch_out(&mut view, &sent);
    view.handle_key(Key::Backspace, Mods::NONE);
    let (bytes, fixes) = autoswitch_out(&mut view, &sent);
    assert!(fixes.is_empty() && bytes == bs_bytes(), "거절된 교정을 되돌리려 했다 {fixes:?}");
}

#[test]
fn a_suggest_verdict_shows_until_the_next_word_boundary() {
    let (mut view, _tx, sent) = autoswitch_view("suggest", true);
    type_chars(&mut view, "dkssud ");
    autoswitch_out(&mut view, &sent);
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert_eq!(view.ime_overlay(&canvas).and_then(|p| p.feedback), Some("한?"));
    type_chars(&mut view, "x ");
    let canvas = view.composite_for_paint().expect("캔버스가 없다");
    assert!(view.ime_overlay(&canvas).is_none(), "다음 낱말 경계가 지났는데 제안이 남았다");
}

// ── pytmux-911 · 맥 F10 메뉴 막대가 신호등을 비켜 선다 ────────────────────────
//
// 맥 실기(pytmux-907)에서 F10 막대의 첫 칸이 OS 신호등 밑에 깔렸다. 창 버튼 수를 필드로
// 받아 **두 갈래를 이 상자에서** 그린다 — 고른 칸(`SELECTED_BG`) 면의 왼쪽 x 를 본다
// (사각형 테두리는 시험 폰트에서도 가로 자리를 갖는다).

fn menu_selected_left(buttons: usize, scale: f32) -> f32 {
    painted_scene_setup(
        vec![layout_one_pane()],
        &[(Key::Function(10), Mods::NONE)],
        move |view| {
            view.titlebar_buttons = buttons;
            view.config.font_scale = scale;
        },
        |scene| {
            scene
                .layers()
                .flat_map(|layer| layer.rects.iter())
                .filter(|r| matches!(r.background, warpui::elements::Fill::Solid(c) if c == palette::SELECTED_BG))
                .map(|r| r.bounds.origin().x())
                .fold(f32::INFINITY, f32::min)
        },
    )
}

#[test]
fn the_f10_bar_starts_right_of_the_mac_traffic_lights() {
    let mac = menu_selected_left(0, 1.);
    assert!(mac.is_finite(), "F10 막대의 고른 칸이 안 그려졌다");
    assert!(
        mac >= titlebar::reserved_width_for(0),
        "맥 갈래: 첫 칸이 신호등 자리({}px) 안에서 시작한다: {mac}",
        titlebar::reserved_width_for(0)
    );
    // 배율을 탄다 — 머리줄 여백과 같은 자.
    let mac2 = menu_selected_left(0, 1.5);
    assert!(mac2 >= titlebar::reserved_width_for(0) * 1.5, "배율 1.5 에서 신호등을 덮는다: {mac2}");
    // 창 버튼을 우리가 그리는 갈래(오른쪽 끝)는 종전대로 왼쪽 끝에서 시작한다.
    let other = menu_selected_left(3, 1.);
    assert!(other < titlebar::reserved_width_for(0), "버튼이 오른쪽인데 왼쪽을 비웠다: {other}");
}

// ── pytmux-912 · 맥 Ctrl+Tab 이 앱에 닿는다 ─────────────────────────────────────
//
// AppKit 은 Ctrl+Tab 을 키 대응(`performKeyEquivalent:`)으로만 보내고 `keyDown:` 에는 안 준다.
// 상류 `window.m` 은 바인딩이 없는 키를 super 로 넘겨, 그 키가 사라졌다(맥 실기 pytmux-907).
// 그 ObjC 는 맥에서만 컴파일되므로 **상류 소스의 글**을 잰다(재임포트 오라클 · PROVENANCE §1).
#[test]
fn mac_window_routes_ctrl_tab_to_the_app_before_appkit_eats_it() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../warpui/src/platform/mac/objc/window.m");
    let src = std::fs::read_to_string(path).expect("window.m 을 못 읽었다").replace("\r\n", "\n");
    let body = src
        .split("- (BOOL)performKeyEquivalent:(NSEvent *)event {")
        .nth(1)
        .and_then(|rest| rest.split("\n}\n").next())
        .expect("performKeyEquivalent: 몸을 못 찾았다");
    let hook = body
        .find("if ([event keyCode] == 48 && ([event modifierFlags] & NSEventModifierFlagControl)) {")
        .expect("Ctrl+Tab 갈래가 없다 — PROVENANCE §1 pytmux-912 를 다시 적용할 것");
    let after = &body[hook..];
    let call = after.find("[self.contentView keyDownImpl:event]").expect("Ctrl+Tab 을 앱에 안 준다");
    assert!(after[..call].lines().count() <= 2, "Ctrl+Tab 갈래 몸이 keyDownImpl 이 아니다");
    // 바인딩 판정(`keystrokeIsAssigned`)보다 **앞**이어야 한다 — 뒤면 super 가 먼저 먹는다.
    let assigned = body.find("warp_app_has_binding_for_keystroke").expect("상류 판정이 사라졌다");
    assert!(hook < assigned, "Ctrl+Tab 갈래가 바인딩 판정 뒤에 있다");
    // 앱 쪽에서 그 키가 스위처가 되는 것은 그대로다(Windows 와 같은 함수).
    assert_eq!(SessionView::tab_switch_chord(&ks("tab", true, false, false)), Some(true));
    assert_eq!(SessionView::tab_switch_chord(&ks("tab", true, false, true)), Some(false));
}


// ── Claude 컨텍스트 배지(pytmux-923) ─────────────────────────────────────────────
//
// 정본은 `ctx:N%` 를 하단 상태줄 왼쪽 무리에 **모델과 한도 사이**에 그린다(실측 2026-12-11 ·
// 100x30 · ` opus-5 · ctx:98% · 75%/주 사용 ` · 모델이 없으면 ` ctx:98% · … `). 그 글은
// 서버 `statusbadges` 가 `ctx` 표식으로 `plugin_badges` 에 싣는다 — 우리는 받은 목록을 그대로
// 칩으로 그린다(갈래로 판단하지 않는다). 아래 자료는 서버가 실제로 내는 모양이다.
//
// ⚠ 시험 폰트는 글자 폭이 0이라 가로 자리는 못 잰다 — **그리는 차례**(왼쪽부터)와 **세로 자리**로 잰다.

fn status_with_claude_badges(ctx: Option<&str>) -> ServerMessage {
    let sec = serde_json::json!({"bo": 1, "f": "white"});
    let mut badges = vec![serde_json::json!({
        "name": "claude-code", "kind": "model", "text": "opus-5", "style": sec,
        "theme": {"b": "secondary"}
    })];
    if let Some(ctx) = ctx {
        badges.push(serde_json::json!({
            "name": "claude-code", "kind": "ctx", "text": ctx, "style": sec,
            "theme": {"b": "secondary"}, "do": "claude-usage"
        }));
    }
    badges.push(serde_json::json!({
        "name": "claude-code", "kind": "usage", "text": "12%/5h 사용", "style": sec,
        "theme": {"b": "secondary"}, "do": "claude-usage", "nav": true
    }));
    serde_json::from_value(serde_json::json!({"t": "status", "plugin_badges": badges})).unwrap()
}

#[test]
fn the_claude_context_badge_is_drawn_between_the_model_and_the_limit_in_the_bottom_bar() {
    let screen = || -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1,
            "rows": [[["HELLO-ORACLE", {}]]], "cursor": [0, 0], "wrap": [], "top": 0
        }))
        .unwrap()
    };
    let boxes = painted_boxes(
        vec![layout_one_pane(), screen(), status_with_claude_badges(Some("ctx:42%"))],
        &[],
    );
    let at = |needle: &str| boxes.iter().position(|(t, _)| t == needle);
    let y = |needle: &str| boxes.iter().find(|(t, _)| t == needle).map(|(_, y)| *y);
    // 캔버스 글은 커서 칸에서 갈려 온다(`H` + `ELLO-ORACLE…`).
    let canvas_at = boxes.iter().position(|(t, _)| t.contains("ELLO-ORACLE"));
    let (Some(model), Some(ctx), Some(canvas)) = (at("opus-5"), at("ctx:42%"), canvas_at)
    else {
        panic!("모델·ctx·캔버스 중 하나가 안 그려졌다: {boxes:?}");
    };
    // 한도 글은 우리 로케일로 다시 지은 글이라 문구 대신 `5h` 로 찾는다.
    let limit = boxes
        .iter()
        .position(|(t, _)| t.contains("5h"))
        .unwrap_or_else(|| panic!("한도 칩이 없다: {boxes:?}"));
    assert!(model < ctx && ctx < limit, "차례가 정본(모델 → ctx → 한도)과 다르다: {boxes:?}");
    assert!(ctx > canvas, "ctx 가 캔버스보다 먼저(=탭바에) 그려졌다 — 하단 상태줄이 자리다");
    let (my, cy, vy) = (y("opus-5").unwrap(), y("ctx:42%").unwrap(), boxes[canvas].1);
    // 막대 칩은 글자를 막대 높이만큼 올려 그린다(실측 2.5px) — 줄 높이(≈15.6px) 안이면 같은 줄이다.
    assert!((cy - my).abs() < 6.0, "ctx 가 모델 칩과 다른 줄에 섰다({cy} vs {my})");
    assert!(cy > vy, "ctx 가 패널 글보다 위에 섰다({cy} vs {vy})");
    // 대조군 — 값이 없으면(서버가 `ctx` 표식을 안 실으면) 안 그린다.
    let without = painted_after(vec![layout_one_pane(), screen(), status_with_claude_badges(None)], &[]);
    assert!(without.iter().any(|t| t == "opus-5"), "대조군 전제 실패: {without:?}");
    assert!(!without.iter().any(|t| t.starts_with("ctx")), "값이 없는데 ctx 를 그렸다: {without:?}");
}

/// 퍼센트로 끝나는 ctx 는 한도 칩처럼 **막대**를 얻는다(GUI 고유 그림 · 허용 갈림 ⓑ) — 글자는 남긴다.
#[test]
fn a_context_percentage_grows_a_bar() {
    let plain = shape_count(vec![layout_one_pane(), status_with_claude_badges(None)]);
    let with = shape_count(vec![layout_one_pane(), status_with_claude_badges(Some("ctx:42%"))]);
    assert!(with > plain, "ctx 칩이 안 생겼다({plain} → {with})");
}

// ── esc «사용량» 포커스가 덮는 묶음(pytmux-928) ─────────────────────────────────────
//
// 정본은 ctx 글과 한도 글을 **한 세그먼트**로 그려 esc 하단 동선의 «사용량» 포커스가 둘을 함께
// 칠한다(`clientstatus.render_segs` 의 `rest`). 우리는 칩 여럿이라 서버가 선언한 `zone` 묶음을
// **한 포커스 테두리 안에** 모은다.
//
// 정본 대조의 사슬은 둘이다: ① 파이썬 `test_claude_statusbadges.
// test_the_declared_zone_is_what_the_canon_lights_up` 가 **정본을 실제로 그려**(focus_btn="usage")
// 강조된 글 = `zone` 이 같은 배지 글임을 잰다(아래 세 경우와 같은 입력). ② 여기서는 서버가 그
// 입력으로 내는 배지 목록(`statusbadges.badges` 그대로 — `zone` 포함)을 먹여 정본이 칠하는 번호가
// **한 테두리** 안에 드는지 잰다. (정본을 부르는 픽스처 생성기는 생성기 정본 의존 래칫
// `test_spec_generator_ratchet` 을 48 → 49 로 올려야 해서 안 세웠다 — 그 래칫은 사람 승인으로만 오른다.)
// 되돌리면 떨어져야 하는 것:
//   · `nav_focus_group` 이 자기 하나만 돌려주면(묶음에서 ctx 제외) → ctx 가 있는 두 경우
//   · 뷰가 묶음을 칩마다 따로 두르면 → 같은 두 경우(테두리 수)
//
// ⚠ 시험 폰트는 글자 폭이 0 — 글 조각의 **시작점**이 테두리 사각형 안에 드나로 잰다(칩마다
//   여백이 있어 이웃 칩의 시작점은 갈린다).

/// (이름 · 서버가 내는 배지 목록 · 정본 «사용량» 포커스가 칠하는 배지 번호).
fn usage_focus_cases() -> Vec<serde_json::Value> {
    let sec = || serde_json::json!({"style": {"bo": 1, "f": "white"}, "theme": {"b": "secondary"}});
    let badge = |kind: &str, text: &str, extra: serde_json::Value| {
        let mut b = sec();
        b["kind"] = serde_json::json!(kind);
        b["text"] = serde_json::json!(text);
        for (k, v) in extra.as_object().unwrap() {
            b[k] = v.clone();
        }
        b
    };
    let model = || badge("model", "opus-5", serde_json::json!({}));
    let ctx = || badge("ctx", "ctx:42%", serde_json::json!({"zone": "usage", "do": "claude-usage"}));
    let limit = || {
        badge(
            "usage",
            "12%/5h 사용",
            serde_json::json!({"nav": true, "zone": "usage", "do": "claude-usage",
                               "i18n": {"text": {"fmt": "{pct}%/5h 사용", "args": {"pct": "12"}}}}),
        )
    };
    vec![
        serde_json::json!({"name": "model_ctx_limit", "badges": [model(), ctx(), limit()], "focused": [1, 2]}),
        serde_json::json!({"name": "model_limit", "badges": [model(), limit()], "focused": [1]}),
        serde_json::json!({"name": "ctx_limit", "badges": [ctx(), limit()], "focused": [0, 1]}),
    ]
}

/// 답지의 배지로 status 를 세우고 esc ↓ 로 «사용량» 에 온 프레임에서, **포커스 테두리 안에 든
/// 배지 번호**와 그 테두리 수(배지를 하나라도 덮는 것만)를 잰다.
fn usage_focus_covered(badges: &[serde_json::Value]) -> (Vec<usize>, usize) {
    let wire: Vec<serde_json::Value> = badges
        .iter()
        .map(|b| {
            let mut b = b.clone();
            b["name"] = serde_json::json!("claude-code");
            b
        })
        .collect();
    let says: Vec<String> = wire
        .iter()
        .map(|b| {
            serde_json::from_value::<proto::session::PluginBadge>(b.clone())
                .unwrap()
                .say()
                .trim()
                .to_owned()
        })
        .collect();
    let status: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "status", "plugin_badges": wire})).unwrap();
    let keys = [(Key::Escape, Mods::NONE), (Key::Down, Mods::NONE)];
    painted_scene_setup(vec![layout_one_pane(), status], &keys, |_| {}, move |scene| {
        let spots: Vec<warpui::geometry::vector::Vector2F> = says
            .iter()
            .map(|s| {
                let t = scene
                    .painted_texts()
                    .find(|t| t.text.contains(s.as_str()))
                    .unwrap_or_else(|| panic!("배지 {s} 가 안 그려졌다"));
                vec2f(t.bounds.origin().x() + 0.5, t.bounds.origin().y() + t.bounds.height() / 2.)
            })
            .collect();
        let rings: Vec<RectF> = scene
            .layers()
            .flat_map(|l| l.rects.iter())
            .filter(|r| {
                matches!(r.border.color, warpui::elements::Fill::Solid(c) if c == theme::FOCUS)
                    && r.border.width > 0.
            })
            .map(|r| r.bounds)
            .filter(|b| spots.iter().any(|p| b.contains_point(*p)))
            .collect();
        let covered = (0..spots.len())
            .filter(|&i| rings.iter().any(|b| b.contains_point(spots[i])))
            .collect();
        (covered, rings.len())
    })
}

#[test]
fn the_usage_focus_covers_the_same_badges_the_canon_highlights() {
    for case in usage_focus_cases() {
        let name = case["name"].as_str().unwrap().to_owned();
        let badges = case["badges"].as_array().unwrap().clone();
        let want: Vec<usize> = case["focused"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_u64().unwrap() as usize)
            .collect();
        let (covered, rings) = usage_focus_covered(&badges);
        assert_eq!(covered, want, "{name}: 포커스가 덮은 배지가 정본 강조와 다르다");
        // 정본은 한 세그먼트다 — 묶음이 칩마다 따로 테두리를 두르면 «한 칸» 으로 안 읽힌다.
        assert_eq!(rings, 1, "{name}: 묶음이 한 테두리가 아니다(테두리 {rings})");
    }
}

/// 대조군 — 서버가 묶음을 선언하지 않으면(옛 서버) 우리는 **갈래로 짐작하지 않는다**: 한도 칩만.
#[test]
fn without_a_declared_zone_the_usage_focus_stays_on_the_limit_chip() {
    let case = usage_focus_cases()
        .into_iter()
        .find(|c| c["badges"].as_array().unwrap().iter().any(|b| b["kind"] == "ctx"))
        .expect("답지에 ctx 경우가 없다");
    let badges: Vec<serde_json::Value> = case["badges"]
        .as_array()
        .unwrap()
        .iter()
        .map(|b| {
            let mut b = b.clone();
            b.as_object_mut().unwrap().remove("zone");
            b
        })
        .collect();
    let nav: Vec<usize> = (0..badges.len()).filter(|&i| badges[i]["nav"] == true).collect();
    let (covered, _) = usage_focus_covered(&badges);
    assert_eq!(covered, nav, "존 없이도 ctx 를 묶었다(갈래로 짐작했다)");
}

fn m3_status(on: bool) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "a", "active": true}],
        "ime_autoswitch_mode": if on { "on" } else { "off" },
    })).unwrap()
}

#[test]
fn autoswitch_m3_switches_once_after_preedit_clears() {
    for (word, target) in [("dkssud", "ko"), ("ㅗ디ㅣㅐ", "en")] {
        let (mut view, tx, sent) = autoswitch_view("on", true);
        view.window_focus = Some(true);
        tx.send(LinkEvent::Message(Box::new(m3_status(true)))).unwrap();
        view.pump_headless();
        view.handle_typed(word);
        type_chars(&mut view, " ");
        let (_, fixes) = autoswitch_out(&mut view, &sent);
        let [Command::ImeFix { id, .. }] = fixes.as_slice() else { panic!("{fixes:?}") };
        view.handle_preedit("ㅎ");
        for _ in 0..2 {
            let reply = serde_json::from_value(serde_json::json!({
                "t": "ime_fix", "id": id, "ok": true, "pane": 1,
            })).unwrap();
            tx.send(LinkEvent::Message(Box::new(reply))).unwrap();
        }
        view.pump_headless();
        view.tick_ime_mode_change(|_| panic!("wrote during preedit"));
        view.handle_preedit("");
        let mut calls = Vec::new();
        view.tick_ime_mode_change(|mode| {
            calls.push(mode.to_owned());
            true
        });
        view.tick_ime_mode_change(|_| panic!("wrote twice"));
        assert_eq!(calls, [target]);
    }
}

#[test]
fn autoswitch_m3_cancels_on_refusal_off_reset_or_expiry() {
    for case in ["refused", "off_before", "off_after", "reset", "expired"] {
        let (mut view, _, sent) = autoswitch_view("on", true);
        view.window_focus = Some(true);
        view.state.apply(m3_status(true));
        type_chars(&mut view, "dkssud ");
        let (_, fixes) = autoswitch_out(&mut view, &sent);
        let [Command::ImeFix { id, .. }] = fixes.as_slice() else { panic!("{fixes:?}") };
        view.handle_preedit("ㅎ");
        if case == "off_before" {
            view.state.apply(m3_status(false));
        }
        view.autoswitch_reply(Some(*id), case != "refused");
        match case {
            "off_after" => { view.state.apply(m3_status(false)); }
            "reset" => view.autoswitch_reset(),
            "expired" => view.advance_ime_clock_for_test(Duration::from_secs(3)),
            _ => {}
        }
        view.handle_preedit("");
        view.tick_ime_mode_change(|_| panic!("wrote after {case}"));
    }
}

#[test]
fn autoswitch_m3_reports_unavailable_once_for_the_same_target() {
    let (mut view, _, sent) = autoswitch_view("on", true);
    view.window_focus = Some(true);
    view.state.apply(m3_status(true));
    for expected_notice in [true, false] {
        type_chars(&mut view, "dkssud ");
        let (_, fixes) = autoswitch_out(&mut view, &sent);
        let [Command::ImeFix { id, .. }] = fixes.as_slice() else { panic!("{fixes:?}") };
        view.autoswitch_reply(Some(*id), true);
        assert_eq!(view.tick_ime_mode_change(|mode| {
            assert_eq!(mode, "ko");
            false
        }), expected_notice);
        if expected_notice {
            assert_eq!(view.autoswitch_feedback_now().unwrap().0, "한!");
        }
    }
}


#[test]
fn cold_restart_disconnect_q_waits_for_result() {
    let (mut view, _tx, _sent) = harness();
    view.apply_lifecycle(Happening::Ended("disconnected".into()));
    view.restart_cold_pending = || true;
    assert!(view.server_gone_key(Key::Char('q'), Mods::NONE));
    assert!(!view.quit_requested());

    view.restart_cold_pending = || false;
    view.note_restart_cold_error("new GUI failed");
    assert!(view.gone_error.as_ref().is_some_and(|error| error.contains("new GUI failed")));
    assert!(view.server_gone_key(Key::Char('q'), Mods::NONE));
    assert!(view.quit_requested());
}


#[test]
fn cold_failure_stays_visible_when_disconnect_arrives_after_the_result() {
    let (mut view, _tx, _sent) = harness();
    view.note_restart_cold_error("replacement did not authenticate");
    view.apply_lifecycle(Happening::Ended("late EOF".into()));
    assert!(view.server_gone_visible());
    assert!(view.gone_error.as_deref().unwrap().contains("replacement did not authenticate"));
}


fn kitty_layout(active: i64, flags: u8) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": active,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "kbd_ext": flags},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 24, "kbd_ext": flags}
        ]
    })).unwrap()
}

fn kitty_key_frames(view: &mut SessionView, sent: &Sent) -> Vec<(Option<i64>, Vec<u8>)> {
    drained(view, sent).into_iter().filter_map(|message| match message {
        Outgoing::Input(data) => Some((None, data)),
        Outgoing::InputToPane { pane, data } | Outgoing::KeyRelease { pane, data, .. } => Some((Some(pane), data)),
        _ => None,
    }).collect()
}

#[test]
fn kitty_native_repeat_and_release_follow_the_forwarded_pane() {
    use warpui_core::event::KeyboardLifecycle;
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(kitty_layout(1, 26)))).unwrap();
    view.pump_headless();
    let mut event = NativeKeyPress {
        physical: 42, repeat: false, modifiers: 0, unshifted: Some('a'), text: "a".into(), keypad: false,
    };
    view.handle_native_key(Key::Char('a'), Mods::NONE, &event);
    event.repeat = true;
    view.handle_native_key(Key::Char('a'), Mods::NONE, &event);
    view.handle_keyboard_lifecycle(KeyboardLifecycle::ModifierPressed {
        physical: 11, code: 57441, modifiers: 1, repeat: false,
    });
    tx.send(LinkEvent::Message(Box::new(kitty_layout(2, 26)))).unwrap();
    view.pump_headless();
    view.handle_native_key(Key::Char('a'), Mods::NONE, &event);
    view.handle_keyboard_lifecycle(KeyboardLifecycle::ModifierPressed {
        physical: 11, code: 57441, modifiers: 1, repeat: true,
    });
    view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 11, modifiers: 0 });
    view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 42, modifiers: 0 });
    let keypad = NativeKeyPress {
        physical: 101, repeat: false, modifiers: 0, unshifted: None, text: "\r".into(), keypad: true,
    };
    view.handle_native_key(Key::Enter, Mods::NONE, &keypad);
    view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 101, modifiers: 0 });
    assert_eq!(kitty_key_frames(&mut view, &sent), [
        (None, b"\x1b[97;;97u".to_vec()),
        (None, b"\x1b[97;1:2;97u".to_vec()),
        (Some(1), b"\x1b[57441;2u".to_vec()),
        (Some(1), b"\x1b[57441;1:3u".to_vec()),
        (Some(1), b"\x1b[97;1:3u".to_vec()),
        (None, b"\x1b[57414u".to_vec()),
        (Some(2), b"\x1b[57414;1:3u".to_vec()),
    ]);
}

#[test]
fn kitty_focus_loss_releases_forwarded_keys_and_discards_late_releases() {
    use warpui_core::event::KeyboardLifecycle;
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(kitty_layout(1, 10)))).unwrap();
    view.pump_headless();
    view.handle_keyboard_lifecycle(KeyboardLifecycle::ModifierPressed {
        physical: 11, code: 57441, modifiers: 1, repeat: false,
    });
    let event = NativeKeyPress {
        physical: 21, repeat: false, modifiers: 1, unshifted: Some('a'), text: "A".into(), keypad: false,
    };
    view.handle_native_key(Key::Char('A'), Mods::NONE, &event);
    view.handle_keyboard_lifecycle(KeyboardLifecycle::FocusLost);
    view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 11, modifiers: 0 });
    view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 21, modifiers: 0 });
    assert_eq!(kitty_key_frames(&mut view, &sent), [
        (Some(1), b"\x1b[57441;2u".to_vec()),
        (None, b"\x1b[97;2u".to_vec()),
        (Some(1), b"\x1b[57441;1:3u".to_vec()),
        (Some(1), b"\x1b[97;1:3u".to_vec()),
    ]);
    for (key, mods) in [(Key::Char('b'), Mods::CTRL), (Key::Escape, Mods::NONE)] {
        view.handle_native_key(key, mods, &event);
        view.handle_keyboard_lifecycle(KeyboardLifecycle::Released { physical: 21, modifiers: 0 });
        view.handle_keyboard_lifecycle(KeyboardLifecycle::FocusLost);
    }
    assert!(kitty_key_frames(&mut view, &sent).is_empty());
}

#[test]
fn kitty_ime_commit_goes_to_the_pane_once() {
    let (mut view, tx, sent) = harness();
    tx.send(LinkEvent::Message(Box::new(kitty_layout(1, 24)))).unwrap();
    view.pump_headless();
    view.handle_typed("한글");
    assert_eq!(kitty_key_frames(&mut view, &sent), [(None, b"\x1b[0;;54620:44544u".to_vec())]);
}


thread_local! {
    pub(super) static PAINT_COMPOSITES: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

#[test]
fn one_paint_composite_per_render() {
    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        assert_eq!(view.canvas_size(), Some((80, 4)));
        app.update(|ctx| {
            for screen in [None, Some(Screen::Keys), Some(Screen::Commands)] {
                if let Some(screen) = screen {
                    view.screens.open(screen);
                }
                PAINT_COMPOSITES.with(|n| n.set(0));
                let _ = view.render(ctx);
                assert_ne!(view.painted_cells.get(), 0);
                assert_eq!(PAINT_COMPOSITES.with(|n| n.get()), 1);
            }
        });
        // 판의 크기를 재려고 카운터를 우회해 직접 합성하는 길도 막는다.
        assert_eq!(include_str!("session_view.rs").matches(".composite()").count(), 1);
    });
}

thread_local! {
    pub(super) static FRAME_SEGMENTS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

#[test]
fn one_frame_segment_pass_per_render() {
    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        app.update(|ctx| {
            FRAME_SEGMENTS.with(|n| n.set(0));
            let _ = view.render(ctx);
            assert_eq!(FRAME_SEGMENTS.with(|n| n.get()), 1);
        });
    });
}

#[test]
fn only_adjacent_unsent_resizes_collapse() {
    let (mut view, _tx, sent) = harness();
    for cols in 101..=112 {
        view.report_grid(cols, 30);
    }
    assert_eq!(view.pending.len(), 1);
    view.pending.push(Outgoing::Input(vec![b'x']));
    view.report_grid(113, 31);
    view.report_grid(114, 32);
    view.pending.push(Outgoing::Focus { on: true });
    view.report_grid(115, 33);
    view.note_device_cell(9., 18., 1.);
    view.report_grid(115, 33);
    view.flush_outgoing();
    view.report_grid(116, 34);
    view.flush_outgoing();
    let sent = sent.lock().unwrap();
    let [Outgoing::Resize(a), Outgoing::Input(key), Outgoing::Resize(b),
        Outgoing::Focus { on: true }, Outgoing::Resize(c), Outgoing::Resize(d)] = sent.as_slice()
    else {
        panic!("크기와 입력 순서가 다르다: {sent:?}");
    };
    assert_eq!((a.cols, a.rows), (112, 30));
    assert_eq!(key, b"x");
    assert_eq!((b.cols, b.rows), (114, 32));
    assert_eq!((c.cols, c.rows, c.cell()), (115, 33, Some((9, 18))));
    assert_eq!((d.cols, d.rows), (116, 34));
}

#[test]
fn first_frame_and_first_reply_wake_only_their_own_pump() {
    let (link, _tx, sent) = ServerLink::detached_awaiting_hello("first");
    let (other, _other_tx, _other_sent) = ServerLink::detached("other");
    let rx = crate::wake_for(&link);
    let other_rx = crate::wake_for(&other);
    let reader = link.waker();
    let frame = crate::first_frame_wake(&link).unwrap();
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    reader.wake();
    assert_eq!(rx.try_recv(), Ok(()));
    view.flush_outgoing();
    assert!(sent.lock().unwrap().is_empty());
    frame();
    assert_eq!(rx.try_recv(), Ok(()));
    view.report_grid(132, 41);
    view.flush_outgoing();
    assert!(crate::first_frame_wake(&view.link).is_none());
    reader.wake();
    assert_eq!(rx.try_recv(), Ok(()));
    assert!(rx.is_empty() && other_rx.is_empty());
    assert!(matches!(sent.lock().unwrap().as_slice(), [Outgoing::Hello(_), Outgoing::Resize(_)]));
    // 헤드리스 Presenter는 OS의 프레임 완료 콜백을 호출하지 않는다.
    let init = source_after("pub fn new(link: ServerLink,", 4000);
    assert!(init.contains("crate::first_frame_wake(&link)") && init.contains("ctx.on_next_frame_drawn(wake)"));
}

#[test]
fn ascii_padding_keeps_all_cells_and_only_splits_long_tails() {
    for (prefix, n, split) in [("abc", 15, false), ("a->b", 16, true), ("", 80, false),
                               ("한글", 18, false), ("abc", 120, true)] {
        let text = format!("{prefix}{}", " ".repeat(n));
        let mut pieces = SessionView::row_pieces(&text, 0, None, true);
        let original = pieces.clone();
        SessionView::split_ascii_padding(&mut pieces);
        if split {
            assert_eq!(pieces, vec![(prefix.into(), prefix.len()), (" ".repeat(n), n)]);
        } else {
            assert_eq!(pieces, original);
        }
    }
}

#[test]
fn scrolling_after_idle_only_lays_out_incoming_rows() {
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, _sent) = harness();
        tx.send(LinkEvent::Message(Box::new(layout_one_pane()))).unwrap();
        view.pump_headless();
        view.cell_px.set(Some((8., 16.)));
        let (id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        let mut presenter = Presenter::new(id);
        app.update(move |ctx| {
            let mut paint = |top: usize| {
                // 자리표와 커서는 고정해 스크롤만 비교한다.
                let lines = ["a", "b", "c", "d", "e"];
                let screen = a11y_screen(&["probe", lines[top], lines[top + 1], lines[top + 2]]);
                tx.send(LinkEvent::Message(Box::new(screen))).unwrap();
                handle.update(ctx, |v, _| { v.pump_headless(); });
                presenter.invalidate(invalidation.clone(), ctx);
                presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
                handle.update(ctx, |v, _| {
                    let cache = v.row_cache.borrow();
                    assert_eq!(cache.layout_counts(), [1; 4]);
                    cache.hits
                })
            };
            for (from, to) in [(0, 1), (1, 0), (0, 2), (2, 0)] {
                paint(from);
                assert_eq!(paint(from), 4);
                assert_eq!(paint(from), 4);
                assert_eq!(paint(to), 4 - from.abs_diff(to));
            }
        });
    });
}

#[test]
fn padding_scene_preserves_positions_colors_and_copied_text() {
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    use warpui::platform::WindowStyle;

    warpui::App::test((), |mut app| async move {
        let (mut view, tx, sent) = harness();
        let line = format!("a->b{}", " ".repeat(76));
        let screen = serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "cursor": [30, 3], "wrap": [], "top": 0,
            "rows": [
                [["probe", {}]],
                [[line, {"fg": "red"}]],
                [[line, {"bg": "blue", "un": true, "st": true}]],
                [[line, {}]]
            ]
        })).unwrap();
        for msg in [layout_one_pane(), screen] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.config.mouse = true;
        view.config.mouse_drag_copy = base::config::DragCopy::On;
        view.config.cursor_style = "block".into();
        view.cell_px.set(Some((8., 16.)));
        let (id, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            let mut paint = |split: bool, policy: &str, select: bool| {
                handle.update(ctx, |v, _| {
                    v.monospace_padding = split;
                    v.config.disable_ligatures = policy.into();
                    if select {
                        v.handle_mouse_down((0, 1), false);
                        v.handle_mouse_drag(Some((21, 1)));
                        assert!(v.selection.is_some());
                    }
                });
                let mut presenter = Presenter::new(id);
                presenter.invalidate(invalidation.clone(), ctx);
                let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
                let texts: Vec<_> = scene.painted_texts().collect();
                let run = texts.iter().find(|t| t.text.starts_with("a->b")).unwrap();
                let y = run.bounds.origin_y();
                // 시험 글꼴의 자연폭은 0이다. GridRun이 잡은 조각 원점부터 칸을 센다.
                let mut cells = Vec::new();
                for t in texts.iter().filter(|t| t.bounds.origin_y() == y) {
                    for (i, ch) in t.text.chars().enumerate() {
                        cells.push((ch, t.bounds.origin_x() + 8. * i as f32, y, t.color));
                    }
                }
                assert_eq!(cells.iter().map(|c| c.0).collect::<String>(), line);
                assert_eq!(run.text.len(), if split && !select { 4 } else if select { 22 } else { 80 });
                let rest: Vec<_> = texts.iter().filter(|t| t.bounds.origin_y() != y)
                    .map(|t| (t.text.clone(), t.bounds, t.color)).collect();
                let rects: Vec<_> = scene.layers().flat_map(|l| &l.rects)
                    .map(|r| (r.bounds, format!("{:?}", r.background))).collect();
                let copied = handle.update(ctx, |v, _| {
                    if !select {
                        v.handle_mouse_down((0, 1), false);
                        v.handle_mouse_drag(Some((21, 1)));
                    }
                    v.handle_mouse_up(Some((21, 1)));
                    v.flush_outgoing();
                    let out = std::mem::take(&mut *sent.lock().unwrap());
                    let (x0, x1) = out.iter().find_map(|o| match o {
                        Outgoing::Command(Command::CopyRange { pane: 1, y0: 1, x0, y1: 1, x1 }) =>
                            Some((*x0 as usize, *x1 as usize)),
                        _ => None,
                    }).expect("복사 범위");
                    let text = v.state.pane_lines(1).unwrap()[1][x0..=x1].to_owned();
                    tx.send(LinkEvent::Message(Box::new(ServerMessage::Selection { text }))).unwrap();
                    let copied = v.pump_messages().1.unwrap();
                    v.flash = None;
                    copied
                });
                assert_eq!(copied, line[..22]);
                (cells, rest, rects, copied)
            };
            for policy in ["cursor", "always", "never"] {
                for select in [false, true] {
                    assert_eq!(paint(false, policy, select), paint(true, policy, select));
                }
            }
        });
    });
}

#[test]
fn minimized_pump_keeps_pending_sends_and_reconnects_fast() {
    let (mut view, tx, _) = harness();
    let slow = std::time::Duration::from_millis(250);
    let rate = |view: &SessionView| crate::pump_rate::interval(true, view.pump_needs_fast_tick());
    assert_eq!(rate(&view), slow);

    view.pending.push(Outgoing::Focus { on: false });
    assert_eq!(rate(&view), crate::pump_rate::PUMP);
    view.flush_outgoing();
    assert_eq!(rate(&view), slow);

    let worker = view.shell_result.clone();
    assert_eq!(rate(&view), crate::pump_rate::PUMP);
    drop(worker);
    assert_eq!(rate(&view), slow);

    let (connect, _) = reattaching_connector();
    view.supervisor = proto::supervise::Supervisor::with_connector(true, connect);
    tx.send(LinkEvent::Ended("드롭".into())).unwrap();
    view.pump_headless();
    assert!(view.supervisor.attempting());
    assert_eq!(rate(&view), crate::pump_rate::PUMP);
    view.supervisor.cancel_reconnect();
}

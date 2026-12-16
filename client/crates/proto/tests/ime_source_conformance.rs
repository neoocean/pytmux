//! 입력 소스 판정 적합성(pytmux-590) — 정본 `ime-indicator/oskbd.py` 의 `is_korean`·
//! `parse_fcitx5`·`parse_ibus` 가 쓴 답지(`scripts/gen_ime_source.py` →
//! `fixtures/ime_source.json`)에 대고 `base::ime_source` 를 잰다.
//!
//! OS 에 묻는 길은 두 클라가 각자다(정본 ctypes · GUI `extern "C"`/`Command`). 같아야 하는
//! 것은 **받은 글을 무슨 뜻으로 읽나**이고, 그것이 여기서 갈리면 같은 입력기에서 한쪽만
//! `[한]` 을 띄운다.

use base::ime_source::{is_korean, parse_fcitx5, parse_ibus, windows_source_id};

#[derive(serde::Deserialize)]
struct Fixture {
    is_korean: Vec<Korean>,
    fcitx5: Vec<Parsed>,
    ibus: Vec<Parsed>,
    win32: Vec<Imm>,
}

#[derive(serde::Deserialize)]
struct Imm {
    open: bool,
    conversion: u32,
    id: String,
}

#[derive(serde::Deserialize)]
struct Korean {
    id: Option<String>,
    korean: bool,
}

#[derive(serde::Deserialize)]
struct Parsed {
    out: String,
    id: Option<String>,
}

fn fixture() -> Fixture {
    serde_json::from_str(include_str!("fixtures/ime_source.json")).expect("ime_source.json")
}

#[test]
fn source_ids_read_the_same_as_the_python_canonical() {
    let fx = fixture();
    assert!(!fx.is_korean.is_empty(), "답지가 비었다");
    for case in &fx.is_korean {
        assert_eq!(is_korean(case.id.as_deref()), case.korean, "{:?}", case.id);
    }
}

#[test]
fn linux_input_method_outputs_parse_the_same() {
    let fx = fixture();
    for case in &fx.fcitx5 {
        assert_eq!(parse_fcitx5(&case.out), case.id, "fcitx5 {:?}", case.out);
    }
    for case in &fx.ibus {
        assert_eq!(parse_ibus(&case.out), case.id, "ibus {:?}", case.out);
    }
}

/// 윈도 IMM 두 값(열림 · 변환모드)을 두 클라가 같은 뜻으로 읽나(pytmux-837). 닫힌 입력기의
/// NATIVE 를 한쪽만 한글로 읽으면 같은 창에서 한쪽만 `[한]` 이 뜬다.
#[test]
fn windows_imm_values_read_the_same() {
    let fx = fixture();
    assert!(
        fx.win32.iter().any(|c| !c.open && c.conversion & 1 != 0),
        "답지에 «닫혔는데 NATIVE» 줄이 없다 — 837 의 바로 그 경우다"
    );
    for case in &fx.win32 {
        assert_eq!(windows_source_id(case.open, case.conversion), case.id, "{}/{:#x}", case.open, case.conversion);
    }
}

#[test]
fn selects_same_source_as_python() {
    use base::ime_source::{SourceSelection, select_source};

    let fixture: serde_json::Value =
        serde_json::from_str(include_str!("fixtures/ime_source.json")).unwrap();
    let cases = fixture["selection"].as_array().unwrap();
    assert!(!cases.is_empty());
    for case in cases {
        let candidates: Vec<_> = case["candidates"].as_array().unwrap()
            .iter().map(|id| id.as_str().unwrap()).collect();
        let actual = select_source(
            case["mode"].as_str().unwrap(),
            case["current"].as_str(),
            case["remembered"].as_str(),
            &candidates,
        );
        let (action, id) = match actual {
            SourceSelection::Already(id) => ("already", Some(id)),
            SourceSelection::Select(id) => ("select", Some(id)),
            SourceSelection::Unavailable => ("unavailable", None),
        };
        assert_eq!((action, id), (case["action"].as_str().unwrap(), case["id"].as_str()), "{case}");
    }
}

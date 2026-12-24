//! **기능 표면 대장 게이트**(pytmux-570 → pytmux-814 S15b) — «GUI 에 안 건너온 기능» 이 조용히 늘지 않게.
//!
//! 대장은 [`common/feature_surface.rs`] 다. 여기서는 정본에서 뽑은 칸 전수(`feature_surface.json` ·
//! `scripts/gen_feature_surface.py`)와 맞대기만 한다:
//!
//! 1. 정본 칸이 전부 분류됐나(정본에 기능 표면 칸이 하나 더 생기면 운다) · 대장에 죽은 줄이 없나 ·
//!    `*` 둘인 줄(축 통째 면제)이 없나.
//! 2. `Declared` 다리 이름이 정본 서버에 실재하나 · `Ported`/`Measured` 자리가 실재하나(파일 + 낱말).
//! 3. `Missing` 은 이슈를 대고, 그 수는 상한을 못 넘는다(R7 의 닫힘 = 0).
//!
//! 모집단은 종전 «정본 플러그인이 구현한 레지스트리 훅 칸»(`plugin_hook_ledger`)이었다. 레지스트리가
//! 플러그인 제거 S13 에서 사라졌으므로 같은 물음을 «기능 표면 칸»(직접 호출 모듈의 함수 × 기능 ·
//! S11 라우팅 표의 줄 · S01 골든의 줄)에 묻는다.

#[path = "common/feature_surface.rs"]
mod feature_surface;

use feature_surface::{Cell, LEDGER, cell_of, row_covers};
use serde_json::Value;
use std::collections::BTreeSet;

/// `Missing` 칸의 상한 — ⛔ **올리지 않는다.** 0 = 요구 R7 이 닫혔다(마지막 칸 `client_status × ime-indicator`
/// 는 pytmux-646 이 옮겼다).
const MISSING_CEILING: usize = 0;

/// 축마다 칸 수의 하한 — «생성기가 그 출처를 통째로 못 읽었다» 를 잡는 자리다(S15b 실측의 약 9할).
const AXIS_FLOOR: &[(&str, usize)] = &[
    ("client", 65),
    // pytmux-884(토큰 은퇴 B5): 토큰 팝업·한도 판·모델 고르개·경고 탭의 입구 다섯이 빠지고
    // 사용량 다시 부르기 하나가 들어 24 — 하한은 «생성기가 헛돌았나» 를 재는 바닥이다.
    // pytmux-930: REC 정보 판의 입구(`show_capture_info`)가 빠져 23.
    // pytmux-1057: 파일 관리자(mdir)의 요청 입구 넷(`request_mdir_list/_op/_view/_arc`)이 빠져 19.
    // pytmux-1056: 이름 동기화 규칙 편집기의 입구(`open_namesync`)가 빠져 18.
    ("entry", 18),
    // pytmux-930: REC 의 수명 칸(종료 때 캡처 닫기 `server_shutdown` 등)이 빠져 32.
    // pytmux-1056: 이름 동기화의 수명 칸 다섯(패널 초기화·직렬화·복원 · 옵션 읽기·쓰기)과 Claude 의
    // `pane_osc`(cc-title 표식 — 이름 동기화만 쓰던 것)가 빠져 28.
    ("life", 28),
    ("io", 33),
    // pytmux-930: 상태줄 배지 표(`featurecalls_screens.BADGES`)에서 rec 가 빠져 13.
    // pytmux-1057: «판이 닫혔다» 를 듣는 길(`plugin_screen_closed` · 듣는 기능이 mdir 하나였다)이 빠져 12.
    ("screens", 12),
    // pytmux-930: 이름/id 라우팅 표(`featurecalls_screens._MODULES`)에서 rec 가 빠져 19.
    // pytmux-1057: mdir 의 판 담당 줄(`SCREEN_OWNERS`)과 `SCREEN_CLOSED` 표가 빠져 17.
    // pytmux-1056: 화면 주인 표(`SCREEN_OWNERS`)에서 이름 동기화가 빠져 16.
    ("route", 16),
    // pytmux-884: 토큰 판 일곱(일별·기간·세션·머신·한도·경고 이력·모델)이 빠져 14.
    // pytmux-1057: mdir 의 판 셋(`mdir`·`mdir-arc`·`mdir-ow`)이 빠져 11.
    // pytmux-1056: 이름 동기화의 판 둘(규칙 표 `namesync` · 규칙 폼 `namesync-form`)이 빠져 9.
    ("screen", 9),
    ("golden", 900),
];

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/feature_surface.json"))
        .expect("feature_surface.json 을 못 읽는다 — python3 scripts/gen_feature_surface.py")
}

fn cells(fx: &Value) -> Vec<(String, String, String)> {
    fx["cells"]
        .as_array()
        .expect("cells")
        .iter()
        .map(|c| {
            let s = |k: &str| c[k].as_str().unwrap().to_owned();
            (s("axis"), s("key"), s("feature"))
        })
        .collect()
}

#[test]
fn every_feature_surface_cell_is_classified() {
    let fx = fixture();
    let all = cells(&fx);
    for (axis, floor) in AXIS_FLOOR {
        let n = all.iter().filter(|(a, _, _)| a == axis).count();
        assert!(n >= *floor, "축 `{axis}` 의 칸이 {n} 개뿐이다(하한 {floor}) — 생성기를 의심할 것");
    }
    let unclassified: Vec<String> = all
        .iter()
        .filter(|(a, k, f)| cell_of(a, k, f).is_none())
        .map(|(a, k, f)| format!("{a} · {k} × {f}"))
        .collect();
    assert!(
        unclassified.is_empty(),
        "정본에 있는데 대장에 없는 기능 표면 칸: {unclassified:?}\n\
         common/feature_surface.rs 에 Declared(다리)·Ported(자리)·Measured(자)·Missing(이슈)·NotClient(사유) 로 적을 것"
    );
}

#[test]
fn no_ledger_row_is_dead_or_blanket() {
    let fx = fixture();
    let all = cells(&fx);
    let mut wrong = Vec::new();
    for row in LEDGER {
        if row.1 == "*" && row.2 == "*" {
            wrong.push(format!("{} · * × *: 축 통째 면제 — 그 축은 무엇이 새로 와도 안 운다", row.0));
        }
        if !all.iter().any(|(a, k, f)| row_covers(row, a, k, f)) {
            wrong.push(format!("{} · {} × {}: 정본이 더는 안 쓰는 줄 — 지울 것", row.0, row.1, row.2));
        }
    }
    let keys: Vec<(&str, &str, &str)> = LEDGER.iter().map(|r| (r.0, r.1, r.2)).collect();
    let unique: BTreeSet<&(&str, &str, &str)> = keys.iter().collect();
    if unique.len() != keys.len() {
        wrong.push("같은 줄이 두 번 있다".to_owned());
    }
    assert!(wrong.is_empty(), "대장의 흠:\n  {}", wrong.join("\n  "));
}

#[test]
fn declared_bridges_exist_and_ported_sites_are_real() {
    let fx = fixture();
    let bridges: BTreeSet<&str> = fx["bridges"].as_array().unwrap().iter().filter_map(Value::as_str).collect();
    assert!(bridges.len() >= 10, "다리가 {} 개뿐이다 — 생성기를 의심할 것", bridges.len());
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("..");
    let mut wrong = Vec::new();
    for (axis, key, feature, cell, why) in LEDGER {
        let at = format!("{axis} · {key} × {feature}");
        if why.is_empty() {
            wrong.push(format!("{at}: 근거가 없다"));
        }
        match cell {
            Cell::Declared(bridge) if !bridges.contains(bridge) => {
                wrong.push(format!("{at}: 다리 `{bridge}` 가 정본 서버에 없다"))
            }
            Cell::Ported(site) | Cell::Measured(site) => {
                let (path, needle) = site.split_once("::").unwrap_or((site, ""));
                match std::fs::read_to_string(root.join(path)) {
                    Err(_) => wrong.push(format!("{at}: `{path}` 가 없다")),
                    Ok(text) if !needle.is_empty() && !text.contains(needle) => {
                        wrong.push(format!("{at}: `{path}` 에 `{needle}` 가 없다(옮긴 자리·재는 자가 사라졌다)"))
                    }
                    Ok(_) => {}
                }
            }
            Cell::Missing(issue) if !issue.starts_with("pytmux-") => wrong.push(format!("{at}: Missing 인데 이슈가 없다")),
            Cell::NotClient(why) if why.is_empty() => wrong.push(format!("{at}: 사유가 없다")),
            _ => {}
        }
    }
    assert!(wrong.is_empty(), "대장의 흠:\n  {}", wrong.join("\n  "));
}

#[test]
fn missing_cells_are_capped() {
    let fx = fixture();
    let missing: Vec<String> = cells(&fx)
        .iter()
        .filter_map(|(a, k, f)| match cell_of(a, k, f) {
            Some((Cell::Missing(issue), _)) => Some(format!("{a} · {k} × {f} ({issue})")),
            _ => None,
        })
        .collect();
    assert!(missing.len() <= MISSING_CEILING, "GUI 에 없는 칸이 상한을 넘었다(올리지 않는다): {missing:?}");
    assert_eq!(missing.len(), MISSING_CEILING, "줄었다({missing:?}) — 상한을 같은 CL 에서 내릴 것");
}

#[test]
fn print_the_feature_surface_ledger() {
    let fx = fixture();
    let (mut d, mut p, mut ms, mut m, mut n) = (0, 0, 0, 0, 0);
    for (a, k, f) in cells(&fx) {
        match cell_of(&a, &k, &f).map(|(c, _)| c) {
            Some(Cell::Declared(_)) => d += 1,
            Some(Cell::Ported(_)) => p += 1,
            Some(Cell::Measured(_)) => ms += 1,
            Some(Cell::Missing(_)) => m += 1,
            Some(Cell::NotClient(_)) => n += 1,
            None => {}
        }
    }
    println!(
        "기능 표면 대장: 기능 {} · 칸 {} = 선언형 {d} · 옮김 {p} · 다른 자 {ms} · 없음 {m} · 클라 아님 {n} (대장 줄 {})",
        fx["features"].as_array().unwrap().len(),
        cells(&fx).len(),
        LEDGER.len()
    );
}

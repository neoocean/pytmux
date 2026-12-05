//! 이진에 실린 서드파티 라이선스 **요약 표**(pytmux-744 · about 탭의 «의존성 별 라이선스»).
//!
//! 표는 `client/scripts/third_party_notices.py --write` 가 `THIRD-PARTY-NOTICES.md` 와 함께 짓는
//! `third_party_table.tsv` 다(`--check` 가 낡았는지 잰다). **전문은 싣지 않는다** — 전문은 이진
//! 옆의 `THIRD-PARTY-NOTICES.md` 에 있다.

/// 표의 한 줄. 서드파티 크레이트 또는 `include_bytes!` 로 박힌 자산(폰트 등).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Crate {
    pub name: &'static str,
    /// 자산은 빈 문자열.
    pub version: &'static str,
    /// 고른 라이선스(듀얼이면 고른 쪽 · 여럿이면 ` OR `).
    pub license: &'static str,
    /// `crates.io` · git 주소 · 자산은 `bundled`.
    pub origin: &'static str,
    pub is_asset: bool,
}

static TABLE: &str = include_str!("third_party_table.tsv");

/// 줄 하나 → 항목. 칸 수가 모자라면 `None`.
fn parse_line(line: &'static str) -> Option<Crate> {
    let mut it = line.split('\t');
    let kind = it.next()?;
    let name = it.next()?;
    let version = it.next()?;
    let license = it.next()?;
    let origin = it.next()?;
    Some(Crate { name, version, license, origin, is_asset: kind == "asset" })
}

/// 이진에 박힌 서드파티 표 전체(크레이트 먼저, 자산은 뒤).
pub fn third_party() -> Vec<Crate> {
    TABLE.lines().filter(|l| !l.is_empty()).filter_map(parse_line).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_line_parses_with_a_license() {
        let n = TABLE.lines().filter(|l| !l.is_empty()).count();
        let t = third_party();
        assert!(n > 100, "표가 비었거나 너무 작다: {n}");
        assert_eq!(t.len(), n, "해석 못 한 줄이 있다");
        for c in &t {
            assert!(!c.name.is_empty() && !c.license.is_empty(), "빈 칸: {c:?}");
        }
    }

    #[test]
    fn rows_match_the_notices_file() {
        // 고지 §2 표의 줄 수 == 표의 크레이트 수. 우리 크레이트는 없다.
        let notices = include_str!("../../../THIRD-PARTY-NOTICES.md");
        let mut inside = false;
        let mut listed = 0;
        for l in notices.lines() {
            if l.starts_with("## ") {
                inside = l.starts_with("## 2. 서드파티 크레이트");
            } else if inside && l.starts_with("| `") {
                listed += 1;
            }
        }
        let crates: Vec<_> = third_party().into_iter().filter(|c| !c.is_asset).collect();
        assert_eq!(crates.len(), listed);
        for ours in ["base", "proto", "gui", "claude", "clip", "warpui", "warpui_core"] {
            assert!(crates.iter().all(|c| c.name != ours), "우리 크레이트 {ours} 가 표에 있다");
        }
    }
}

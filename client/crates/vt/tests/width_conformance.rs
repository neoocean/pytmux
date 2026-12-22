//! 폭·군집·정규화가 정본 함수(`cellwidth`·`nativescreen`·`unicodedata`)와 같나 — 유니코드 전수.
//!
//! 픽스처는 표가 아니라 정본 **함수**를 불러 뽑는다(`scripts/gen_vt_tokens_fixture.py`).

use serde_json::Value;
use vt::width;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/vt_widths.json")).unwrap()
}

fn rows<'a>(fx: &'a Value, key: &str) -> &'a Vec<Value> {
    fx[key].as_array().unwrap()
}

#[test]
fn every_scalar_has_the_canonical_width_and_class() {
    let fx = fixture();
    let mut seen = 0u32;
    let mut bad = Vec::new();
    for row in rows(&fx, "runs") {
        let v: Vec<i64> = row
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_i64().unwrap())
            .collect();
        for o in v[0] as u32..=v[1] as u32 {
            let ch = char::from_u32(o).unwrap();
            seen += 1;
            let got = [
                i64::from(width::grid_width(ch, false)),
                width::char_cells(ch, false) as i64,
                width::char_advance(ch, false) as i64,
                i64::from(width::grid_width(ch, true)),
                width::char_cells(ch, true) as i64,
                width::char_advance(ch, true) as i64,
                i64::from(width::is_ambiguous(ch)),
                i64::from(width::attaches_to_previous(ch)),
                i64::from(width::is_pictographic(ch)),
            ];
            if got != v[2..] {
                bad.push(format!("U+{o:04X}: 우리 {got:?} / 정본 {:?}", &v[2..]));
            }
            assert_eq!(width::wcwidth(ch), width::grid_width(ch, false));
        }
    }
    assert_eq!(seen, 0x110000 - 0x800, "유니코드 전수가 아니다");
    assert!(
        bad.is_empty(),
        "{}곳이 갈린다: {:?}",
        bad.len(),
        &bad[..bad.len().min(10)]
    );
}

#[test]
fn clusters_have_the_canonical_width_in_both_modes() {
    let fx = fixture();
    let cases = rows(&fx, "clusters");
    assert!(cases.len() > 40);
    for row in cases {
        let text = row[0].as_str().unwrap();
        let got = [
            width::cluster_cells(text, false),
            width::line_cells(text, false),
            width::cluster_cells(text, true),
            width::line_cells(text, true),
        ];
        let want: Vec<usize> = (1..5).map(|i| row[i].as_u64().unwrap() as usize).collect();
        assert_eq!(got.as_slice(), want, "{text:?}");
    }
}

#[test]
fn joining_and_widening_follow_the_canon() {
    let fx = fixture();
    let cases = rows(&fx, "pairs");
    assert!(cases.len() > 1000);
    let mut positive = [0; 3];
    for row in cases {
        let prev = row[0].as_str().unwrap();
        let ch = row[1].as_str().unwrap().chars().next().unwrap();
        for (at, wide) in [(2, false), (5, true)] {
            let got = [
                width::joins_previous(prev, ch),
                width::widens(prev, ch, wide),
                width::attaches(prev, ch),
            ];
            for (i, g) in got.into_iter().enumerate() {
                assert_eq!(
                    Some(g),
                    row[at + i].as_bool(),
                    "{prev:?} + {ch:?} 갈래 {i} wide={wide}"
                );
                positive[i] += usize::from(g);
            }
        }
    }
    // 세 판정 모두 참인 사례가 실제로 있었다.
    assert!(positive.iter().all(|&n| n >= 5), "{positive:?}");
}

#[test]
fn nfc_matches_unicodedata() {
    let fx = fixture();
    let cases = rows(&fx, "nfc");
    assert!(cases.len() > 5000);
    let mut changed = 0;
    for row in cases {
        let (from, want) = (row[0].as_str().unwrap(), row[1].as_str().unwrap());
        assert_eq!(
            width::nfc(from),
            want,
            "{:?}",
            from.escape_unicode().to_string()
        );
        changed += usize::from(from != want);
    }
    assert!(changed > 2000);
    // 한글 음절은 표에 없는 산식이다 — 전수로 왕복한다.
    for s in 0xAC00..=0xD7A3u32 {
        let (i, ch) = (s - 0xAC00, char::from_u32(s).unwrap());
        let mut jamo = String::new();
        jamo.extend(char::from_u32(0x1100 + i / 588));
        jamo.extend(char::from_u32(0x1161 + i % 588 / 28));
        if i % 28 > 0 {
            jamo.extend(char::from_u32(0x11A7 + i % 28));
        }
        assert_eq!(width::nfc(&jamo), ch.to_string());
        assert_eq!(width::nfc(&ch.to_string()), ch.to_string());
    }
}

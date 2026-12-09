//! `ime_autoswitch` 의 성질 시험. 정본과의 답 대조는 `proto/tests/ime_autoswitch_conformance.rs`.

use super::*;

/// 결정적 xorshift — 외부 크레이트 없이 입력을 짓는다.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

const KEYS: &str = "qwertyuiopasdfghjklzxcvbnmQWERTOP";

#[test]
fn keys_round_trip_through_hangul() {
    // to_qwerty(to_hangul(k)) == k — k 가 소문자 + QWERTOP 일 때.
    let keys: Vec<char> = KEYS.chars().collect();
    let mut rng = Rng(0x866);
    for _ in 0..20_000 {
        let n = 1 + rng.below(12);
        let k: String = (0..n).map(|_| keys[rng.below(keys.len())]).collect();
        let h = to_hangul(&k, &DUBEOLSIK);
        assert_eq!(to_qwerty(&h, &DUBEOLSIK).as_deref(), Some(k.as_str()), "{k} → {h}");
        // to_hangul(to_qwerty(x)) == x — x 가 IME 가 실제로 내는 글일 때.
        assert_eq!(to_hangul(&k, &DUBEOLSIK), to_hangul(&to_qwerty(&h, &DUBEOLSIK).unwrap(), &DUBEOLSIK));
    }
}

#[test]
fn syllable_strings_round_trip() {
    // 완성형 음절만으로 된 글은 언제나 IME 가 낼 수 있다(음절마다 초성이 있다).
    let mut rng = Rng(0x1234_5678);
    for _ in 0..20_000 {
        let n = 1 + rng.below(6);
        let x: String = (0..n)
            .map(|_| char::from_u32(SYL_FIRST + rng.below(11172) as u32).unwrap())
            .collect();
        let k = to_qwerty(&x, &DUBEOLSIK).unwrap();
        assert_eq!(to_hangul(&k, &DUBEOLSIK), x, "{x} → {k}");
    }
}

#[test]
fn automaton_rules_hold() {
    let h = |k: &str| to_hangul(k, &DUBEOLSIK);
    assert_eq!(h("rtrt"), "ㄱㅅㄱㅅ", "받침 없는 자음 연타는 겹자음으로 안 묶는다");
    assert_eq!(h("dkE"), "아ㄸ", "ㄸ 은 받침이 못 된다");
    assert_eq!(h("rkfrk"), "갈가", "겹받침 도깨비불은 뒤 낱자만 옮긴다");
    assert_eq!(h("hk"), "ㅘ", "초성 없는 겹모음");
    assert_eq!(h("a1b"), "ㅁ1ㅠ", "자판에 없는 글자는 음절을 끊고 지나간다");
    assert_eq!(h("Hello"), "ㅗ디ㅣㅐ", "QWERTOP 밖의 대문자는 소문자 자모");
}

#[test]
fn to_qwerty_refuses_mixed_text_and_restore_passes_it_through() {
    assert_eq!(to_qwerty("vm론트", &DUBEOLSIK), None);
    assert_eq!(to_qwerty("ㄳ", &DUBEOLSIK).as_deref(), Some("rt"));
    assert_eq!(restore_qwerty("ㅏㅑㅣㅣ -9", &DUBEOLSIK), "kill -9");
    assert_eq!(restore_qwerty("ㆍ", &DUBEOLSIK), "ㆍ", "옛 자모는 키가 없다 — 그대로");
}

#[test]
fn builtin_data_loads() {
    let lex = Lexicon::builtin();
    assert_eq!(lex.common_syllables().len(), 2350, "KS X 1001 완성형은 2,350자");
    assert!(lex.e_certain("pytmux") && lex.e_certain("Hello"));
    assert!(!lex.e_certain("a"), "한 글자 낱말은 목록에 안 넣는다");
}

//! 토크나이저가 정본 `VTTokenizer` 와 **같은 핸들러를 같은 인자로 같은 차례에** 부르나.
//!
//! 픽스처는 `scripts/gen_vt_tokens_fixture.py` 가 정본에 기록용 화면을 물려 뽑는다(형식은 그
//! 머리말). 여기서는 같은 바이트를 같은 자리에서 잘라 먹이고 호출 열을 통째로 비교한다.

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use vt::parser::{Handler, KbdOp, OSC52_MAX, Parser};

const LONG: usize = 200;
const REFUSE_DCS: u32 = 99;

fn text_arg(s: &str) -> Value {
    let n = s.chars().count();
    if n <= LONG {
        return json!(s);
    }
    let digest = Sha256::digest(s.as_bytes());
    let hex: String = digest.iter().map(|b| format!("{b:02x}")).collect();
    json!({"n": n, "sha256": hex})
}

/// 부르는 대로 적는다. `join` 이면 이웃한 `draw`·`dcs_feed` 를 하나로 잇는다.
#[derive(Default)]
struct Recorder {
    calls: Vec<Value>,
    join: bool,
    pending: Option<(&'static str, String)>,
}

impl Recorder {
    fn flush(&mut self) {
        if let Some((name, text)) = self.pending.take() {
            self.calls.push(json!([name, text_arg(&text)]));
        }
    }
    fn rec(&mut self, row: Value) {
        self.flush();
        self.calls.push(row);
    }
    fn text(&mut self, name: &'static str, s: &str) {
        if !self.join {
            self.calls.push(json!([name, text_arg(s)]));
            return;
        }
        match &mut self.pending {
            Some((n, buf)) if *n == name => buf.push_str(s),
            _ => {
                self.flush();
                self.pending = Some((name, s.to_owned()));
            }
        }
    }
    fn finish(mut self) -> Vec<Value> {
        self.flush();
        self.calls
    }
}

macro_rules! plain {
    ($($name:ident)*) => { $(fn $name(&mut self) { self.rec(json!([stringify!($name)])); })* };
}
macro_rules! one {
    ($($name:ident)*) => { $(fn $name(&mut self, n: u32) { self.rec(json!([stringify!($name), n])); })* };
}
macro_rules! private_flag {
    ($($name:ident)*) => { $(fn $name(&mut self, n: u32, private: bool) {
        self.rec(json!([stringify!($name), n, private]));
    })* };
}
macro_rules! modes {
    ($($name:ident)*) => { $(fn $name(&mut self, m: &[u32], private: bool) {
        self.rec(json!([stringify!($name), m, private]));
    })* };
}

impl Handler for Recorder {
    plain! { bell backspace tab linefeed carriage_return shift_out shift_in save_cursor
    restore_cursor index newline set_tab_stop reverse_index reset alignment_display }
    one! { insert_characters cursor_up cursor_down cursor_forward cursor_back cursor_down1
    cursor_up1 cursor_to_column cursor_to_line insert_lines delete_lines delete_characters
    erase_characters scroll_up scroll_down clear_tab_stop report_device_status }
    private_flag! { erase_in_display erase_in_line report_device_attributes }
    modes! { set_mode reset_mode }

    fn draw(&mut self, data: &str) {
        self.text("draw", data);
    }
    fn cursor_position(&mut self, line: u32, column: Option<u32>) {
        self.rec(json!(["cursor_position", line, column]));
    }
    fn set_margins(&mut self, top: u32, bottom: Option<u32>) {
        self.rec(json!(["set_margins", top, bottom]));
    }
    fn select_graphic_rendition(&mut self, attrs: &[u32]) {
        self.rec(json!(["select_graphic_rendition", attrs]));
    }
    fn set_title(&mut self, param: &str) {
        self.rec(json!(["set_title", text_arg(param)]));
    }
    fn set_icon_name(&mut self, param: &str) {
        self.rec(json!(["set_icon_name", text_arg(param)]));
    }
    fn set_link(&mut self, url: Option<&str>) {
        self.rec(json!(["set_link", url.map(text_arg)]));
    }
    fn alt_hook(&mut self, enter: bool) {
        self.rec(json!(["alt_hook", enter]));
    }
    fn osc_hook(&mut self, code: &str, param: &str) {
        self.rec(json!(["osc_hook", text_arg(code), text_arg(param)]));
    }
    fn kbd_hook(&mut self, op: KbdOp, args: &[u32]) {
        self.rec(json!(["kbd_hook", op.as_str(), args]));
    }
    fn apc_hook(&mut self, body: &str, cut: bool) {
        self.rec(json!(["apc_hook", text_arg(body), cut]));
    }
    fn winop_hook(&mut self, params: &[u32]) {
        self.rec(json!(["winop_hook", params]));
    }
    fn dcs_hook(&mut self, params: &[u32]) -> bool {
        self.rec(json!(["dcs_hook", params]));
        params.first() != Some(&REFUSE_DCS)
    }
    fn dcs_feed(&mut self, data: &str) {
        self.text("dcs_feed", data);
    }
    fn dcs_finish(&mut self) {
        self.rec(json!(["dcs_finish"]));
    }
}

fn run(data: &[u8], cuts: impl Iterator<Item = usize>, join: bool) -> Vec<Value> {
    let mut rec = Recorder {
        join,
        ..Recorder::default()
    };
    let mut parser = Parser::new();
    let mut prev = 0;
    for at in cuts.chain([data.len()]) {
        parser.feed(&data[prev..at], &mut rec);
        prev = at;
    }
    rec.finish()
}

fn unpack(parts: &Value) -> Vec<u8> {
    let mut out = Vec::new();
    let mut push = |s: &str| out.extend(s.chars().map(|c| u8::try_from(u32::from(c)).unwrap()));
    for part in parts.as_array().unwrap() {
        match part {
            Value::String(s) => push(s),
            other => {
                for _ in 0..other[1].as_u64().unwrap() {
                    push(other[0].as_str().unwrap());
                }
            }
        }
    }
    out
}

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/vt_tokens.json")).unwrap()
}

/// 갈린 첫 자리를 적는다(통째로 찍으면 못 읽는다).
fn compare(label: &str, got: &[Value], want: &Value, bad: &mut Vec<String>) {
    let want = want.as_array().unwrap();
    if got == want.as_slice() {
        return;
    }
    let at = got.iter().zip(want).take_while(|(g, w)| g == w).count();
    bad.push(format!(
        "{label} #{at}: 우리 {:?} / 정본 {:?}",
        got.get(at),
        want.get(at)
    ));
}

/// 이웃한 글 조각을 이은 열 — `same` 폭들의 기대값.
fn whole_joined(data: &[u8]) -> Value {
    Value::Array(run(data, std::iter::empty(), true))
}

#[test]
fn every_case_calls_the_same_handlers_with_the_same_arguments() {
    let fx = fixture();
    let cases = fx["cases"].as_array().unwrap();
    assert!(cases.len() > 2900, "픽스처가 비었다: {}", cases.len());
    let mut bad = Vec::new();
    let mut calls = 0;
    let mut slices = 0;
    for case in cases {
        let name = case["name"].as_str().unwrap();
        let data = unpack(&case["data"]);
        let cuts: Vec<usize> = case["at"]
            .as_array()
            .map(|a| a.iter().map(|v| v.as_u64().unwrap() as usize).collect())
            .unwrap_or_default();
        let got = run(&data, cuts.into_iter(), false);
        calls += got.len();
        compare(name, &got, &case["calls"], &mut bad);

        let step = |w: usize| (w..data.len()).step_by(w);
        if let Some(same) = case["same"].as_array().filter(|s| !s.is_empty()) {
            let want = whole_joined(&data);
            for w in same {
                let w = w.as_u64().unwrap() as usize;
                slices += 1;
                compare(
                    &format!("{name} (폭 {w})"),
                    &run(&data, step(w), true),
                    &want,
                    &mut bad,
                );
            }
        }
        for (w, want) in case["diff"].as_object().into_iter().flatten() {
            let w: usize = w.parse().unwrap();
            slices += 1;
            compare(
                &format!("{name} (폭 {w})"),
                &run(&data, step(w), true),
                want,
                &mut bad,
            );
        }
    }
    assert!(
        calls > 15_000 && slices > 5000,
        "잰 것이 너무 적다: {calls} · {slices}"
    );
    println!("사례 {} · 호출 {calls} · 잘라 먹이기 {slices}", cases.len());
    assert!(
        bad.is_empty(),
        "정본과 {}곳이 갈린다:\n{}",
        bad.len(),
        bad.iter().take(20).cloned().collect::<Vec<_>>().join("\n")
    );
}

/// 씨앗 고정 난수(xorshift64*).
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }
    fn below(&mut self, n: usize) -> usize {
        ((self.next() >> 33) as usize) % n
    }
}

const PIECES: &[&[u8]] = &[
    b"\x1b",
    b"\x1b[",
    b"\x1b]",
    b"\x1bP",
    b"\x1b_G",
    b"\x1b_",
    b"\x1b^",
    b"\x1b\\",
    b"\x1bPq",
    b"\x1bPtmux;",
    b"\x1b\x1b_G",
    b"\x1b\x1b\\",
    b"\xc2\x9b",
    b"\xc2\x9c",
    b"\xc2\x9d",
    b"\x07",
    b"\r\n",
    b"?",
    b">",
    b"<",
    b"=",
    b";",
    b":",
    b"1049",
    b"99999999999",
    b"4:3",
    b"38:2::1:2:3",
    b"m",
    b"H",
    b"h",
    b"l",
    b"u",
    b"t",
    b"r",
    b"8;;http://x",
    b"52;c;",
    b"%@",
    b"%G",
    b"(0",
    b"q",
    b"\xea\xb0\x80",
    b"\xf0\x9f\x98",
    b"\x80",
    b"\xff",
];

fn random_piece(rng: &mut Rng) -> Vec<u8> {
    if rng.below(3) == 0 {
        (0..=rng.below(24)).map(|_| rng.below(256) as u8).collect()
    } else {
        PIECES[rng.below(PIECES.len())].to_vec()
    }
}

/// 임의 바이트로 패닉이 없다. 파서 하나를 계속 쓰므로 상태가 조각을 넘어 쌓인다.
#[test]
fn arbitrary_bytes_never_panic() {
    let mut rng = Rng(0x1028_1028);
    let mut parser = Parser::new();
    let mut rec = Recorder::default();
    let mut calls = 0;
    let mut names = std::collections::BTreeSet::new();
    for i in 0..200_000 {
        parser.feed(&random_piece(&mut rng), &mut rec);
        calls += rec.calls.len();
        names.extend(rec.calls.drain(..).map(|c| c[0].as_str().unwrap().to_owned()));
        if i % 100 == 0 {
            parser = Parser::new(); // 긴 문자열 상태 하나에 갇혀 나머지를 못 재는 일을 막는다
        }
    }
    assert!(calls > 50_000 && names.len() > 40, "거의 아무것도 안 불렸다: {calls} · {names:?}");
    println!("조각 200000 · 호출 {calls} · 핸들러 {}종", names.len());
}

/// 어디서 잘라 먹여도 같은 호출이다(`ESC % @` 는 뺀다 — 정본도 그 조각의 나머지를 옛 방식으로
/// 읽어, 자른 자리에 따라 다르다. 그 경우는 위 픽스처의 `diff` 가 잰다).
#[test]
fn slicing_does_not_change_the_calls() {
    let mut rng = Rng(77);
    let mut checked = 0;
    while checked < 20_000 {
        let mut data = Vec::new();
        for _ in 0..=rng.below(12) {
            data.extend(random_piece(&mut rng));
        }
        if data.windows(2).any(|w| w == b"%@") {
            continue;
        }
        let mut cuts: Vec<usize> = (0..=rng.below(5))
            .map(|_| rng.below(data.len() + 1))
            .collect();
        cuts.sort_unstable();
        let whole = run(&data, std::iter::empty(), true);
        assert_eq!(
            run(&data, cuts.iter().copied(), true),
            whole,
            "{data:?} @ {cuts:?}"
        );
        checked += 1;
    }
}

/// 끝나지 않는 문자열이 메모리를 끝없이 먹지 않는다(호출도 안 나온다).
#[test]
fn unterminated_strings_stay_bounded_and_recover() {
    for intro in [
        &b"\x1b]52;c;"[..],
        b"\x1b]2;",
        b"\x1b_G",
        b"\x1b[",
        b"\x1bPtmux;",
    ] {
        let mut parser = Parser::new();
        let mut rec = Recorder::default();
        parser.feed(intro, &mut rec);
        let chunk = vec![b'1'; 64 * 1024];
        for _ in 0..200 {
            parser.feed(&chunk, &mut rec);
        }
        assert!(rec.calls.is_empty(), "{intro:?}");
        // CSI 는 종결 글자로, 나머지는 ST 로 끝난 뒤 글자가 다시 찍힌다.
        parser.feed(b"A\x1b\\ok", &mut rec);
        let calls = rec.finish();
        assert_eq!(calls.last(), Some(&json!(["draw", "ok"])), "{intro:?}");
        for call in &calls {
            let n = call
                .as_array()
                .unwrap()
                .iter()
                .filter_map(|v| v["n"].as_u64())
                .max();
            assert!(n.unwrap_or(0) as usize <= OSC52_MAX.max(1 << 20), "{call}");
        }
    }
}

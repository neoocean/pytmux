//! VT 토크나이저. 정본 `vtparse.py`·`vtconst.py`.
//!
//! 바이트를 먹고 [`Handler`] 의 메서드를 부른다. 메서드 이름은 정본이 화면에 부르는 핸들러
//! 이름과 같고(`vtconst.BASIC/ESCAPE/SHARP/CSI_TABLE`), 정본의 콜백(`alt_hook`·`osc_hook`·
//! `kbd_hook`·`apc_hook`·`winop_hook`·`dcs_hook`)도 같은 이름의 메서드다.
//!
//! 상태는 [`Parser`] 에 남으므로 시퀀스나 UTF-8 글자가 읽기 경계에서 잘려도 이어진다.
//!
//! # 보존한 비표준 동작
//! - 대체 화면은 **단독** `?47/1047/1049` 만 전환한다(`?1049;25h` 는 `set_mode` 로 간다).
//! - `ESC ( C`·`ESC ) C` 는 소비만 하고 문자셋을 바꾸지 않는다.
//! - `ESC` 뒤의 모르는 글자는 그 글자만 먹는다 — `ESC * B` 의 `B` 는 화면에 찍힌다.
//! - CSI 안의 제어 문자·ESC 는 실행도 취소도 하지 않고 무시한다.
//! - 정본은 핸들러가 `private` 인자를 안 받으면 `TypeError` 를 삼키고 시퀀스를 버린다.
//!   그래서 `CSI ? 5 A`·`CSI ? 6 n`·`CSI ? 1 r` 은 아무 일도 안 하고, `CSI ? 1;2 K` 도 버린다.
//!
//! # 의도한 차이
//! - DCS 머리 매개변수는 `u32` 로 포화한다(정본은 크기 제한이 없는 정수 · 32자리까지).
//! - 정본은 훅이 없으면 부르지 않는다. 여기서는 늘 부르고 기본 구현이 아무 일도 안 한다.

mod utf8;

use utf8::Utf8Decoder;

/// `4:N`(N=1..5) 콜론 밑줄 종류를 SGR 정수에 실을 때 쓰는 내부 코드 기점(10040+N).
/// 평범한 파라미터는 9999 로 잘리므로 바깥 입력과 겹치지 않는다.
pub const UL_KIND_BASE: u32 = 10040;

/// OSC 본문 상한(글자 수).
pub const OSC_MAX: usize = 4096;
/// OSC 52(클립보드)만의 상한(글자 수).
pub const OSC52_MAX: usize = 128 * 1024;
/// OSC 8 링크 주소 상한(글자 수).
pub const OSC8_URI_MAX: usize = 2048;
/// CSI 매개변수 원문 상한.
pub const CSI_RAW_MAX: usize = 4096;
/// APC 본문 상한(글자 수 · 맨 앞의 `G` 포함).
pub const APC_MAX: usize = 1 << 20;
/// DCS 머리(`P1;P2;P3`) 상한.
const DCS_HEAD_MAX: usize = 32;
/// tmux 통과 봉투 본문 상한(글자 수).
pub const PASSTHROUGH_MAX: usize = (4 << 20) + 4096;
const PASSTHROUGH_INTRO: &str = "tmux;";
/// 정수 매개변수 상한.
const PARAM_MAX: u32 = 9999;

/// [`Handler::kbd_hook`] 의 갈래. 정본의 문자열 op 와 하나씩 맞는다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum KbdOp {
    /// `CSI > f u`
    Push,
    /// `CSI < n u`
    Pop,
    /// `CSI = f ; m u`
    Set,
    /// `CSI ? u`(인자 없는 것만)
    Query,
    /// `ESC c` — RIS 는 키보드 모드 스택도 비운다.
    Ris,
    /// `CSI > Pp ; Pv m`(modifyOtherKeys 설정)
    ModKeys,
    /// `CSI ? Pp m`(인자 하나짜리만)
    ModKeysQuery,
}

impl KbdOp {
    /// 정본의 op 이름.
    pub fn as_str(self) -> &'static str {
        match self {
            KbdOp::Push => "push",
            KbdOp::Pop => "pop",
            KbdOp::Set => "set",
            KbdOp::Query => "query",
            KbdOp::Ris => "ris",
            KbdOp::ModKeys => "modkeys",
            KbdOp::ModKeysQuery => "modkeys_query",
        }
    }
}

/// 파서가 부르는 화면·패널의 메서드.
///
/// 정수 인자의 0 은 «안 적었다» 와 같다(정본 `count or 1`). `Option` 인 둘째 인자는 시퀀스에
/// 그 자리가 없었다는 뜻이다. `private` 은 `?` 마커가 붙었다는 뜻이다.
/// 뒤쪽의 기본 구현이 있는 메서드들은 정본의 콜백 자리다.
pub trait Handler {
    // ── 글자와 C0 ──
    fn draw(&mut self, data: &str);
    fn bell(&mut self);
    fn backspace(&mut self);
    fn tab(&mut self);
    /// LF·VT·FF.
    fn linefeed(&mut self);
    fn carriage_return(&mut self);
    /// SO — UTF-8 모드가 아닐 때(`ESC % @` 뒤)만 불린다.
    fn shift_out(&mut self);
    /// SI — UTF-8 모드가 아닐 때만 불린다.
    fn shift_in(&mut self);

    // ── ESC ──
    fn save_cursor(&mut self);
    fn restore_cursor(&mut self);
    fn index(&mut self);
    fn newline(&mut self);
    fn set_tab_stop(&mut self);
    fn reverse_index(&mut self);
    /// RIS. 바로 앞에 `kbd_hook(KbdOp::Ris, &[])` 이 불린다.
    fn reset(&mut self);
    /// `ESC # 8`
    fn alignment_display(&mut self);

    // ── CSI ──
    fn insert_characters(&mut self, count: u32);
    fn cursor_up(&mut self, count: u32);
    fn cursor_down(&mut self, count: u32);
    fn cursor_forward(&mut self, count: u32);
    fn cursor_back(&mut self, count: u32);
    fn cursor_down1(&mut self, count: u32);
    fn cursor_up1(&mut self, count: u32);
    fn cursor_to_column(&mut self, column: u32);
    fn cursor_to_line(&mut self, line: u32);
    fn cursor_position(&mut self, line: u32, column: Option<u32>);
    fn erase_in_display(&mut self, how: u32, private: bool);
    fn erase_in_line(&mut self, how: u32, private: bool);
    fn insert_lines(&mut self, count: u32);
    fn delete_lines(&mut self, count: u32);
    fn delete_characters(&mut self, count: u32);
    fn erase_characters(&mut self, count: u32);
    fn scroll_up(&mut self, count: u32);
    fn scroll_down(&mut self, count: u32);
    fn clear_tab_stop(&mut self, how: u32);
    /// 모드 번호는 원문 그대로다 — `private` 이면 `<< 5` 하는 것은 화면 몫이다.
    fn set_mode(&mut self, modes: &[u32], private: bool);
    fn reset_mode(&mut self, modes: &[u32], private: bool);
    /// 콜론 부매개변수는 이미 풀려 있다(`4:N` → [`UL_KIND_BASE`]`+N`, `4:0` → 24). 비지 않는다.
    fn select_graphic_rendition(&mut self, attrs: &[u32]);
    fn report_device_attributes(&mut self, mode: u32, private: bool);
    fn report_device_status(&mut self, mode: u32);
    /// `bottom == None` 이고 `top == 0` 이면 여백 해제다(`Some(0)` 과 다르다).
    fn set_margins(&mut self, top: u32, bottom: Option<u32>);

    // ── OSC ──
    fn set_title(&mut self, param: &str);
    fn set_icon_name(&mut self, param: &str);
    /// OSC 8. `None` 은 링크 끝(또는 걸 수 없는 주소).
    fn set_link(&mut self, url: Option<&str>);

    // ── 정본의 콜백 ──
    /// 단독 `CSI ? 47/1047/1049 h|l`.
    fn alt_hook(&mut self, _enter: bool) {}
    /// 0/1/2/8 밖의 OSC(7·9·52·133·633·777 …). 상한에서 잘린 52 는 오지 않는다.
    fn osc_hook(&mut self, _code: &str, _param: &str) {}
    fn kbd_hook(&mut self, _op: KbdOp, _args: &[u32]) {}
    /// APC `G …` 의 `G` 뒤 본문. `cut` 은 상한에서 잘렸다는 뜻이다.
    fn apc_hook(&mut self, _body: &str, _cut: bool) {}
    /// 마커 없는 `CSI … t`(XTWINOPS).
    fn winop_hook(&mut self, _params: &[u32]) {}
    /// DCS `[0-9;]* q` 머리(sixel). 참을 돌려주면 본문이 [`Handler::dcs_feed`] 로 흘러오고
    /// ST 에서 [`Handler::dcs_finish`] 가 불린다. 거짓이면 본문을 버린다.
    fn dcs_hook(&mut self, _params: &[u32]) -> bool {
        false
    }
    fn dcs_feed(&mut self, _data: &str) {}
    fn dcs_finish(&mut self) {}
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    Ground,
    Esc,
    Csi,
    Osc,
    String,
    Charset,
    Sharp,
}

/// 상한이 있는 본문 버퍼(글자 수로 센다 — 정본의 `len(str)`).
#[derive(Debug, Default, Clone)]
struct Body {
    text: String,
    chars: usize,
    cut: bool,
}

impl Body {
    /// 상한까지만 이어붙인다. 넘친 몫은 버리고 `cut` 을 세운다.
    fn push_capped(&mut self, s: &str, cap: usize) {
        let room = cap.saturating_sub(self.chars);
        // 글자 수 ≤ 바이트 수라 이 검사로 대개 끝난다.
        let end = if s.len() <= room {
            s.len()
        } else {
            s.char_indices().nth(room).map_or(s.len(), |(i, _)| i)
        };
        let (head, tail) = s.split_at(end);
        self.chars += head.chars().count();
        self.text.push_str(head);
        if !tail.is_empty() {
            self.cut = true;
        }
    }
}

/// DCS/SOS/PM/APC 본문을 어떻게 다루나.
#[derive(Debug, Clone)]
enum StringBody {
    Drop,
    /// APC — `G` 로 시작하는지는 끝에서 본다.
    Apc(Body),
    /// DCS 머리를 모으는 중(매개변수 글자나 `tmux;` 의 앞토막).
    DcsHead(String),
    /// 본문을 `dcs_feed` 로 흘리는 중.
    DcsSink,
    /// `DCS tmux;` 봉투.
    Passthrough(Body),
}

/// 증분 VT 파서.
#[derive(Debug, Clone)]
pub struct Parser {
    state: State,
    use_utf8: bool,
    dec: Utf8Decoder,
    /// CSI 매개변수 원문(`[0-9;:]*`).
    raw: String,
    /// CSI 마커·중간 글자 하나, 또는 charset 갈래(`%`·`(`·`)`).
    marker: Option<char>,
    osc: Body,
    /// OSC 안에서 ESC 를 보고 `\` 를 기다리는 중.
    osc_esc: bool,
    string: StringBody,
    str_esc: bool,
    params: Vec<u32>,
}

impl Default for Parser {
    fn default() -> Self {
        Self::new()
    }
}

/// GROUND 에서 글자 런을 끊는 바이트. C1 둘(U+009B·U+009D)은 두 바이트라 따로 본다.
fn is_special(b: u8) -> bool {
    matches!(b, 0x00 | 0x07..=0x0F | 0x1B | 0x7F)
}

/// `text[from..]` 에서 특수 글자 앞까지의 끝 위치.
fn text_run_end(text: &str, from: usize) -> usize {
    let bytes = text.as_bytes();
    let mut i = from;
    while let Some(&b) = bytes.get(i) {
        if is_special(b) || (b == 0xC2 && matches!(bytes.get(i + 1), Some(0x9B | 0x9D))) {
            break;
        }
        i += 1;
    }
    i
}

/// `text[from..]` 에서 문자열 종결 후보(ESC · C1 ST · (OSC 면) BEL)의 위치와 그 글자.
fn find_terminator(text: &str, from: usize, bel: bool) -> Option<(usize, char)> {
    let bytes = text.as_bytes();
    let mut i = from;
    while let Some(&b) = bytes.get(i) {
        match b {
            0x1B => return Some((i, '\x1b')),
            0x07 if bel => return Some((i, '\x07')),
            0xC2 if bytes.get(i + 1) == Some(&0x9C) => return Some((i, '\u{9c}')),
            _ => i += 1,
        }
    }
    None
}

fn char_at(text: &str, at: usize) -> Option<char> {
    text.get(at..)?.chars().next()
}

fn slice(text: &str, from: usize, to: usize) -> &str {
    text.get(from..to).unwrap_or("")
}

/// 숫자만 든 글 → 정수(빈 글 = 0 · 상한 `max`).
fn number(digits: &str, max: u32) -> u32 {
    digits
        .bytes()
        .filter(u8::is_ascii_digit)
        .fold(0u32, |n, b| {
            n.saturating_mul(10).saturating_add(u32::from(b - b'0'))
        })
        .min(max)
}

/// SGR 이 아닌 CSI 의 매개변수. 콜론 부매개변수는 머리값만 쓴다.
fn int_params(raw: &str, out: &mut Vec<u32>) {
    out.clear();
    out.extend(raw.split(';').map(|p| {
        let head = p.split(':').next().unwrap_or("");
        number(head, PARAM_MAX)
    }));
}

/// SGR 매개변수. 전부 버려졌으면 빈 벡터다(시퀀스 자체를 생략한다).
fn sgr_params(raw: &str, out: &mut Vec<u32>) {
    out.clear();
    for tok in raw.split(';') {
        if !tok.contains(':') {
            out.push(number(tok, PARAM_MAX));
            continue;
        }
        let mut sub = tok.split(':');
        let head = sub.next().unwrap_or("");
        let kind = sub.next().unwrap_or("");
        match head {
            "4" => out.push(match kind {
                "0" | "" => 24,
                "1" | "2" | "3" | "4" | "5" => UL_KIND_BASE + number(kind, 5),
                _ => 4,
            }),
            "38" | "48" | "58" => {
                let nums: Vec<u32> = sub
                    .filter(|p| !p.is_empty())
                    .map(|p| number(p, PARAM_MAX))
                    .collect();
                let head = number(head, PARAM_MAX);
                match (kind, nums.as_slice()) {
                    ("5", [n, ..]) => out.extend([head, 5, *n]),
                    // `38:2:<색공간>:r:g:b` — 색공간이 있어도 비어도 마지막 셋이 r,g,b 다.
                    ("2", [.., r, g, b]) => out.extend([head, 2, *r, *g, *b]),
                    _ => {}
                }
            }
            _ => {}
        }
    }
}

/// OSC 8 본문(`8;` 뒤) → 걸 링크 주소. 끝내거나 못 거는 값이면 `None`(글은 그대로 그려진다).
pub fn osc8_uri(param: &str) -> Option<&str> {
    let (_, uri) = param.split_once(';')?;
    if uri.is_empty() || uri.chars().count() > OSC8_URI_MAX {
        return None;
    }
    if uri
        .chars()
        .any(|c| matches!(c, '\0'..='\x20' | '\x7f'..='\u{9f}'))
    {
        return None;
    }
    let (scheme, _) = uri.split_once(':')?;
    let mut it = scheme.chars();
    let ok = it.next().is_some_and(|c| c.is_ascii_alphabetic())
        && it.all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-'));
    ok.then_some(uri)
}

/// tmux 통과 알맹이의 그림 시퀀스 머리 `ESC _ G` / `ESC P [0-9;]* q` 의 길이.
fn passthrough_intro(s: &str) -> Option<usize> {
    let rest = s.strip_prefix('\x1b')?;
    if rest.starts_with("_G") {
        return Some(3);
    }
    let params = rest.strip_prefix('P')?;
    let n = params
        .bytes()
        .take_while(|b| b.is_ascii_digit() || *b == b';')
        .count();
    (params.as_bytes().get(n) == Some(&b'q')).then_some(n + 3)
}

impl Parser {
    pub fn new() -> Self {
        Parser {
            state: State::Ground,
            use_utf8: true,
            dec: Utf8Decoder::default(),
            raw: String::new(),
            marker: None,
            osc: Body::default(),
            osc_esc: false,
            string: StringBody::Drop,
            str_esc: false,
            params: Vec::new(),
        }
    }

    /// 바이트를 먹인다. 어디서 잘라 먹여도 시퀀스와 글자가 이어진다.
    pub fn feed<H: Handler>(&mut self, data: &[u8], h: &mut H) {
        if self.use_utf8 {
            let text = self.dec.decode(data);
            self.feed_str(&text, h);
        } else {
            let text: String = data.iter().map(|&b| char::from(b)).collect();
            self.feed_str(&text, h);
        }
    }

    fn feed_str<H: Handler>(&mut self, text: &str, h: &mut H) {
        let mut i = 0;
        while i < text.len() {
            i = match self.state {
                State::Ground => self.ground(text, i, h),
                State::Osc => self.consume_osc(text, i, h),
                State::String => self.consume_string(text, i, h),
                State::Csi => self.csi(text, i, h),
                State::Esc | State::Charset | State::Sharp => {
                    let Some(ch) = char_at(text, i) else { return };
                    match self.state {
                        State::Esc => self.on_escape(ch, h),
                        State::Charset => self.on_charset(ch),
                        _ => {
                            self.state = State::Ground;
                            if ch == '8' {
                                h.alignment_display();
                            }
                        }
                    }
                    i + ch.len_utf8()
                }
            };
        }
    }

    /// 글자 런 하나, 또는 특수 글자 하나를 먹고 다음 위치를 돌려준다.
    fn ground<H: Handler>(&mut self, text: &str, i: usize, h: &mut H) -> usize {
        let end = text_run_end(text, i);
        if end > i {
            h.draw(slice(text, i, end));
            return end;
        }
        let Some(ch) = char_at(text, i) else {
            return text.len();
        };
        match ch {
            '\x1b' => self.state = State::Esc,
            '\x07' => h.bell(),
            '\x08' => h.backspace(),
            '\x09' => h.tab(),
            '\x0a'..='\x0c' => h.linefeed(),
            '\x0d' => h.carriage_return(),
            // UTF-8 모드에선 shift 를 무시한다.
            '\x0e' if !self.use_utf8 => h.shift_out(),
            '\x0f' if !self.use_utf8 => h.shift_in(),
            '\u{9b}' => self.enter_csi(),
            '\u{9d}' => self.enter_osc(),
            _ => {} // NUL·DEL
        }
        i + ch.len_utf8()
    }

    fn enter_csi(&mut self) {
        self.state = State::Csi;
        self.raw.clear();
        self.marker = None;
    }

    fn enter_osc(&mut self) {
        self.state = State::Osc;
        self.osc = Body::default();
        self.osc_esc = false;
    }

    fn on_escape<H: Handler>(&mut self, ch: char, h: &mut H) {
        self.state = State::Ground;
        match ch {
            '[' => self.enter_csi(),
            ']' => self.enter_osc(),
            '#' => self.state = State::Sharp,
            '%' | '(' | ')' => {
                self.state = State::Charset;
                self.marker = Some(ch);
            }
            'P' | 'X' | '^' | '_' => {
                self.state = State::String;
                self.str_esc = false;
                self.string = match ch {
                    'P' => StringBody::DcsHead(String::new()),
                    '_' => StringBody::Apc(Body::default()),
                    _ => StringBody::Drop,
                };
            }
            '7' => h.save_cursor(),
            '8' => h.restore_cursor(),
            'D' => h.index(),
            'E' => h.newline(),
            'H' => h.set_tab_stop(),
            'M' => h.reverse_index(),
            'c' => {
                h.kbd_hook(KbdOp::Ris, &[]);
                h.reset();
            }
            _ => {}
        }
    }

    fn on_charset(&mut self, ch: char) {
        if self.marker == Some('%') {
            match ch {
                '@' => {
                    self.use_utf8 = false;
                    self.dec.reset();
                }
                'G' | '8' => self.use_utf8 = true,
                _ => {}
            }
        }
        self.state = State::Ground;
    }

    // ── OSC ─────────────────────────────────────────────────────────────────

    fn osc_append(&mut self, s: &str) {
        // 코드가 52 면 상한이 다르다. 조각이 `5` + `2;…` 로 갈려 와도 맞도록 이어붙인 앞
        // 세 글자를 본다(상수 비용).
        let is_clipboard = self
            .osc
            .text
            .chars()
            .chain(s.chars())
            .take(3)
            .eq("52;".chars());
        let cap = if is_clipboard { OSC52_MAX } else { OSC_MAX };
        self.osc.push_capped(s, cap);
    }

    /// OSC 본문을 종결자(BEL · C1 ST · `ESC \`)까지 먹는다.
    fn consume_osc<H: Handler>(&mut self, text: &str, mut i: usize, h: &mut H) -> usize {
        if self.osc_esc {
            self.osc_esc = false;
            let Some(ch) = char_at(text, i) else {
                return text.len();
            };
            i += ch.len_utf8();
            if ch == '\\' {
                self.finish_osc(h);
                return i;
            }
            // ESC + 다른 글자는 본문이다.
            self.osc_append("\x1b");
            self.osc_append(ch.encode_utf8(&mut [0; 4]));
        }
        let Some((at, term)) = find_terminator(text, i, true) else {
            self.osc_append(slice(text, i, text.len()));
            return text.len();
        };
        self.osc_append(slice(text, i, at));
        if term == '\x1b' {
            self.osc_esc = true;
        } else {
            self.finish_osc(h);
        }
        at + term.len_utf8()
    }

    fn finish_osc<H: Handler>(&mut self, h: &mut H) {
        self.state = State::Ground;
        let osc = std::mem::take(&mut self.osc);
        let (code, param) = osc.text.split_once(';').unwrap_or((&osc.text, ""));
        match code {
            // 잘린 base64 는 반쪽 글이 아니라 쓰레기다 — 버린다.
            "52" if osc.cut => {}
            // 잘린 주소는 링크를 닫는다(이어 그리면 앞 링크가 번진다).
            "8" => h.set_link(if osc.cut { None } else { osc8_uri(param) }),
            "0" => {
                h.set_icon_name(param);
                h.set_title(param);
            }
            "1" => h.set_icon_name(param),
            "2" => h.set_title(param),
            _ => h.osc_hook(code, param),
        }
    }

    // ── DCS · SOS · PM · APC ────────────────────────────────────────────────

    /// 문자열 본문을 ST(`ESC \` · C1 ST)까지 먹는다.
    fn consume_string<H: Handler>(&mut self, text: &str, mut i: usize, h: &mut H) -> usize {
        if self.str_esc {
            self.str_esc = false;
            let Some(ch) = char_at(text, i) else {
                return text.len();
            };
            i += ch.len_utf8();
            if ch == '\\' {
                self.finish_string(h);
                return i;
            }
            let mut pair = String::with_capacity(5);
            pair.push('\x1b');
            pair.push(ch);
            self.string_append(&pair, h);
        }
        let Some((at, term)) = find_terminator(text, i, false) else {
            self.string_append(slice(text, i, text.len()), h);
            return text.len();
        };
        self.string_append(slice(text, i, at), h);
        if term == '\x1b' {
            self.str_esc = true;
        } else {
            self.finish_string(h);
        }
        at + term.len_utf8()
    }

    fn string_append<H: Handler>(&mut self, s: &str, h: &mut H) {
        if s.is_empty() {
            return;
        }
        match &mut self.string {
            StringBody::Drop => {}
            StringBody::Apc(body) => {
                body.push_capped(s, APC_MAX);
                // `G` 로 시작하지 않으면 어차피 버린다 — 더 모으지 않는다.
                if !body.text.starts_with('G') {
                    self.string = StringBody::Drop;
                }
            }
            StringBody::DcsSink => h.dcs_feed(s),
            StringBody::Passthrough(body) => {
                body.push_capped(s, PASSTHROUGH_MAX);
                if body.cut {
                    // 반쪽 그림을 그리지 않는다 — 모은 것도 놓는다.
                    self.string = StringBody::Drop;
                }
            }
            StringBody::DcsHead(head) => {
                let old = std::mem::take(head);
                self.string = Self::dcs_intro(old, s, h);
            }
        }
    }

    /// DCS 머리를 읽는다. `old` 는 앞 조각들이 모은 머리(ASCII), `s` 는 새 조각.
    fn dcs_intro<H: Handler>(old: String, s: &str, h: &mut H) -> StringBody {
        let seen = old.len();
        let mut head = old;
        head.extend(s.chars().take(DCS_HEAD_MAX + 1));
        if head.starts_with('t') {
            if head.len() < PASSTHROUGH_INTRO.len() && PASSTHROUGH_INTRO.starts_with(&head) {
                return StringBody::DcsHead(head); // 아직 `tmux;` 중(조각 경계)
            }
            if !head.starts_with(PASSTHROUGH_INTRO) {
                return StringBody::Drop;
            }
            let mut body = Body::default();
            let from = PASSTHROUGH_INTRO.len().saturating_sub(seen);
            body.push_capped(slice(s, from, s.len()), PASSTHROUGH_MAX);
            return if body.cut {
                StringBody::Drop
            } else {
                StringBody::Passthrough(body)
            };
        }
        let n = head
            .bytes()
            .take_while(|b| b.is_ascii_digit() || *b == b';')
            .count();
        if n > DCS_HEAD_MAX {
            return StringBody::Drop;
        }
        if n == head.len() {
            return StringBody::DcsHead(head); // 아직 머리 중(조각 경계)
        }
        if head.as_bytes().get(n) != Some(&b'q') {
            return StringBody::Drop;
        }
        let params: Vec<u32> = slice(&head, 0, n)
            .split(';')
            .map(|p| number(p, u32::MAX))
            .collect();
        if !h.dcs_hook(&params) {
            return StringBody::Drop;
        }
        // `q` 다음부터가 본문이다. 머리(ASCII)의 `seen` 바이트는 앞 조각 몫이다.
        let rest = slice(s, (n + 1).saturating_sub(seen), s.len());
        if !rest.is_empty() {
            h.dcs_feed(rest);
        }
        StringBody::DcsSink
    }

    fn finish_string<H: Handler>(&mut self, h: &mut H) {
        self.state = State::Ground;
        match std::mem::replace(&mut self.string, StringBody::Drop) {
            StringBody::Drop | StringBody::DcsHead(_) => {}
            StringBody::DcsSink => h.dcs_finish(),
            StringBody::Passthrough(body) => {
                self.passthrough(&body.text.replace("\x1b\x1b", "\x1b"), h);
            }
            StringBody::Apc(body) => {
                if let Some(rest) = body.text.strip_prefix('G') {
                    h.apc_hook(rest, body.cut);
                }
            }
        }
    }

    /// tmux 통과 알맹이를 그림 시퀀스로 잘라 이 파서에 다시 먹인다. 그림(APC `G` · DCS `q`)이
    /// 아닌 것이 하나라도 섞이면 아무것도 안 먹인다. 알맹이는 봉투를 다시 열 수 없다
    /// ([`passthrough_intro`] 가 `tmux;` 를 안 받는다) — 재귀 깊이는 1 이다.
    fn passthrough<H: Handler>(&mut self, inner: &str, h: &mut H) {
        let mut items: Vec<&str> = Vec::new();
        let mut rest = inner;
        while !rest.is_empty() {
            let Some(intro) = passthrough_intro(rest) else {
                return;
            };
            let body = slice(rest, intro, rest.len());
            let (item, next) = match body.find('\x1b') {
                // 마지막 ST 를 안 겹쳐 쓴 앱 — 봉투의 ST 가 겸한다.
                None => (rest, ""),
                Some(p) if slice(body, p, body.len()).starts_with("\x1b\\") => (
                    slice(rest, 0, intro + p),
                    slice(rest, intro + p + 2, rest.len()),
                ),
                Some(_) => return, // 본문 안에 다른 ESC — 그림 시퀀스가 아니다
            };
            if item.contains('\u{9c}') {
                return;
            }
            items.push(item);
            rest = next;
        }
        for item in items {
            self.feed_str(item, h);
            self.feed_str("\x1b\\", h);
        }
    }

    // ── CSI ─────────────────────────────────────────────────────────────────

    fn csi<H: Handler>(&mut self, text: &str, i: usize, h: &mut H) -> usize {
        // 매개변수 글자는 연속 구간을 한 번에 담는다. 상한을 넘는 몫은 버린다.
        let run = slice(text, i, text.len())
            .bytes()
            .take_while(|b| matches!(b, b'0'..=b'9' | b';' | b':'))
            .count();
        if run > 0 {
            let room = CSI_RAW_MAX.saturating_sub(self.raw.len());
            self.raw.push_str(slice(text, i, i + run.min(room)));
            return i + run;
        }
        let Some(ch) = char_at(text, i) else {
            return text.len();
        };
        match ch {
            '\x40'..='\x7e' => {
                self.state = State::Ground;
                let raw = std::mem::take(&mut self.raw);
                let mut params = std::mem::take(&mut self.params);
                self.dispatch_csi(ch, &raw, &mut params, h);
                // 버퍼를 돌려놓아 다음 CSI 가 할당 없이 쓴다.
                self.raw = raw;
                self.params = params;
            }
            '<' | '>' | '=' | '?' if self.raw.is_empty() => self.marker = Some(ch),
            '$' | ' ' | '!' | '"' | '\'' => {
                self.marker.get_or_insert(ch);
            }
            // 그 밖(제어 문자·ESC·매개변수 뒤의 마커)은 무시한다.
            _ => {}
        }
        i + ch.len_utf8()
    }

    fn dispatch_csi<H: Handler>(&mut self, fin: char, raw: &str, params: &mut Vec<u32>, h: &mut H) {
        let marker = self.marker;
        let secondary = matches!(marker, Some('<' | '>' | '=' | '?'));

        // modifyOtherKeys(`>…m` · `?…m`)와 kitty 키보드(`> < = ?` + `u`). SGR 로 떨어뜨리지 않는다.
        if secondary && matches!(fin, 'm' | 'u') {
            if raw.contains(':') {
                return; // 비정상 매개변수 — 통째로 버린다
            }
            params.clear();
            if !raw.is_empty() {
                int_params(raw, params);
            }
            let op = match (fin, marker) {
                ('m', Some('>')) if !params.is_empty() => KbdOp::ModKeys,
                ('m', Some('?')) if params.len() == 1 => KbdOp::ModKeysQuery,
                ('u', Some('>')) => KbdOp::Push,
                ('u', Some('<')) => KbdOp::Pop,
                ('u', Some('=')) => KbdOp::Set,
                // 인자 있는 `CSI ? N u` 는 **답의 모양**이다 — 되묻지 않는다.
                ('u', Some('?')) if params.is_empty() => KbdOp::Query,
                _ => return,
            };
            h.kbd_hook(op, params);
            return;
        }

        if fin == 'm' {
            sgr_params(raw, params);
            if !params.is_empty() {
                h.select_graphic_rendition(params);
            }
            return;
        }

        int_params(raw, params);
        let private = marker == Some('?');
        let first = params.first().copied().unwrap_or(0);
        let second = params.get(1).copied();

        match fin {
            // DA2(`>c`)·DA3(`=c`)는 DA1 이 아니다 — 답하지 않는다.
            'c' if matches!(marker, Some('>' | '=')) => {}
            'c' => h.report_device_attributes(first, private),
            't' if marker.is_none() => h.winop_hook(params),
            'h' | 'l' if private && second.is_none() && matches!(first, 47 | 1047 | 1049) => {
                h.alt_hook(fin == 'h');
            }
            'h' => h.set_mode(params, private),
            'l' => h.reset_mode(params, private),
            'J' => h.erase_in_display(first, private),
            // 정본의 `erase_in_line(how, private)` 는 둘째 자리와 `private=` 가 부딪쳐 버려진다.
            'K' if private && second.is_some() => {}
            'K' => h.erase_in_line(first, private),
            // 아래 핸들러들은 정본에서 `private` 를 받지 않는다 — 마커가 `?` 면 버려진다.
            _ if private => {}
            '@' => h.insert_characters(first),
            'A' => h.cursor_up(first),
            'B' | 'e' => h.cursor_down(first),
            'C' | 'a' => h.cursor_forward(first),
            'D' => h.cursor_back(first),
            'E' => h.cursor_down1(first),
            'F' => h.cursor_up1(first),
            'G' => h.cursor_to_column(first),
            'H' | 'f' => h.cursor_position(first, second),
            'L' => h.insert_lines(first),
            'M' => h.delete_lines(first),
            'P' => h.delete_characters(first),
            'S' => h.scroll_up(first),
            'T' => h.scroll_down(first),
            'X' => h.erase_characters(first),
            'd' => h.cursor_to_line(first),
            'g' => h.clear_tab_stop(first),
            'n' => h.report_device_status(first),
            'r' => h.set_margins(first, second),
            _ => {}
        }
    }
}

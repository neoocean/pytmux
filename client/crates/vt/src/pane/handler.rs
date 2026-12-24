//! 파서 → 화면. 화면이 다루는 것은 그대로 넘기고, 그때마다 화면이 쌓은 사건을 걷는다(정본의 훅과
//! 같은 순서가 되도록).

use super::{Alert, PaneCore, PaneEvent};
use crate::parser::{Handler, KbdOp};
use crate::screen::{Reply, Screen, ScreenEvent};

const ALERT_TITLE_MAX: usize = 128;
const ALERT_BODY_MAX: usize = 512;
const ALERT_MAX_PENDING: usize = 4;

/// 제어 문자를 공백으로 펴고 앞뒤를 깎아 자른다 — 클라가 이 글을 바깥 단말의 OSC 로 다시 쓸 수
/// 있어, 제어 문자가 남으면 임의 시퀀스를 밀어 넣는 길이 된다.
fn alert_text(s: &str, limit: usize) -> String {
    let flat: String = s.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    flat.trim().chars().take(limit).collect()
}

/// OSC 9 / OSC 777 본문 → `(제목, 본문)`. 알림이 아니면 `None`.
pub fn parse_osc_alert(code: &str, param: &str) -> Option<(String, String)> {
    match code {
        "9" => {
            // ConEmu 의 하위 명령(`9;4;…` 진행 표시 등)은 알림이 아니다.
            let digits = param.chars().take_while(char::is_ascii_digit).count();
            if digits > 0 && matches!(param.as_bytes().get(digits), None | Some(b';')) {
                return None;
            }
            let body = alert_text(param, ALERT_BODY_MAX);
            (!body.is_empty()).then(|| (String::new(), body))
        }
        "777" => {
            let rest = match param.split_once(';') {
                Some(("notify", rest)) => rest,
                None if param == "notify" => "",
                _ => return None,
            };
            let (title, body) = rest.split_once(';').unwrap_or((rest, ""));
            let (title, body) = (alert_text(title, ALERT_TITLE_MAX), alert_text(body, ALERT_BODY_MAX));
            (!title.is_empty() || !body.is_empty()).then_some((title, body))
        }
        _ => None,
    }
}

impl PaneCore {
    /// 앱에게 답을 돌려준다. `host_query` = DA1·DSR·CPR(질의를 넘기는 호스트에서는 Windows 도 답한다).
    pub(super) fn reply(&mut self, data: &[u8], host_query: bool) {
        if self.opts.reply_to_child || (host_query && self.host_forwards_queries) {
            self.replies.extend_from_slice(data);
        }
    }

    /// 지금 화면이 쌓은 사건을 걷는다.
    #[inline]
    pub(super) fn settle(&mut self) {
        if self.screen().has_events() {
            let alt = self.alt.is_some();
            let events = self.screen_mut().take_events();
            self.apply_events(events, alt);
        }
    }

    /// 대체 화면이 떠 있어도 본 화면의 것을 걷는다(크기 바꾸기).
    pub(super) fn settle_main(&mut self) {
        if self.main.has_events() {
            let events = self.main.take_events();
            self.apply_events(events, false);
        }
    }

    #[cold]
    fn apply_events(&mut self, events: Vec<ScreenEvent>, alt: bool) {
        for e in events {
            match e {
                ScreenEvent::EraseDisplay { how, .. } => {
                    if !alt {
                        self.sync_dropped_rows();
                        self.events.push(PaneEvent::Erased { history: false });
                    }
                    let s = if alt { self.screen() } else { &self.main };
                    let (scrolled, lines) = (s.scrolled(), s.lines());
                    if how != 0
                        && let Some(g) = &mut self.gfx
                    {
                        g.clear_display(alt, scrolled, lines, how == 3);
                    }
                }
                ScreenEvent::HistoryCleared => self.on_history_cleared(),
                ScreenEvent::Reply(Reply::DeviceAttributes) => {
                    // sixel 은 그릴 클라가 있을 때만 광고한다.
                    let da1: &[u8] = if self.gfx_display_ok { b"\x1b[?62;4c" } else { b"\x1b[?6c" };
                    self.reply(da1, true);
                }
                ScreenEvent::Reply(Reply::StatusOk) => self.reply(b"\x1b[0n", true),
                ScreenEvent::Reply(Reply::CursorPosition { row, column }) => {
                    self.reply(format!("\x1b[{row};{column}R").as_bytes(), true);
                }
                ScreenEvent::ScrollDown { top, bottom, n, scrolled } => {
                    if let Some(g) = &mut self.gfx {
                        g.scroll_down(alt, scrolled, top, bottom, n);
                    }
                }
                ScreenEvent::ScrollUpRegion { top, bottom, n, scrolled } => {
                    if let Some(g) = &mut self.gfx {
                        g.scroll_up_region(alt, scrolled, top, bottom, n);
                    }
                }
                ScreenEvent::RegionScrollUp { top, bottom, scrolled } => {
                    if let Some(g) = &mut self.gfx {
                        g.region_scroll_up(alt, scrolled, top, bottom, 1);
                    }
                }
                ScreenEvent::Overwrite { r0, r1, c0, c1 } => {
                    let left = self
                        .gfx
                        .as_mut()
                        .is_some_and(|g| g.clear_sixel_area(alt, r0, r1, c0, c1));
                    if !left {
                        // 이 화면에 sixel 이 안 남았다 — 뜨거운 길을 되돌린다.
                        let s = if alt { self.screen_mut() } else { &mut self.main };
                        s.watch_overwrite = false;
                    }
                }
            }
        }
    }

    fn push_alert(&mut self, a: Alert) {
        self.alerts.push(a);
        if self.alerts.len() > ALERT_MAX_PENDING {
            self.alerts.remove(0);
        }
    }

    #[inline]
    fn on_screen(&mut self, f: impl FnOnce(&mut Screen)) {
        f(self.screen_mut());
        self.settle();
    }
}

/// 이름과 인자가 화면 메서드와 똑같은 핸들러들.
macro_rules! forward {
    ($($name:ident($($arg:ident: $ty:ty),*);)*) => {$(
        fn $name(&mut self $(, $arg: $ty)*) {
            self.on_screen(|s| s.$name($($arg),*));
        }
    )*};
}

impl Handler for PaneCore {
    forward! {
        draw(data: &str);
        backspace();
        tab();
        linefeed();
        carriage_return();
        shift_out();
        shift_in();
        save_cursor();
        restore_cursor();
        index();
        newline();
        set_tab_stop();
        reverse_index();
        reset();
        alignment_display();
        insert_characters(count: u32);
        cursor_up(count: u32);
        cursor_down(count: u32);
        cursor_forward(count: u32);
        cursor_back(count: u32);
        cursor_down1(count: u32);
        cursor_up1(count: u32);
        cursor_to_column(column: u32);
        cursor_to_line(line: u32);
        insert_lines(count: u32);
        delete_lines(count: u32);
        delete_characters(count: u32);
        erase_characters(count: u32);
        scroll_up(count: u32);
        scroll_down(count: u32);
        clear_tab_stop(how: u32);
        set_mode(modes: &[u32], private: bool);
        reset_mode(modes: &[u32], private: bool);
        select_graphic_rendition(attrs: &[u32]);
        report_device_attributes(mode: u32, private: bool);
        report_device_status(mode: u32);
        set_margins(top: u32, bottom: Option<u32>);
        set_title(param: &str);
        set_icon_name(param: &str);
        set_link(url: Option<&str>);
    }

    fn cursor_position(&mut self, line: u32, column: Option<u32>) {
        self.on_screen(|s| {
            s.sync_host_cursor(line, column.unwrap_or(0));
            s.cursor_position(line, column.unwrap_or(0));
        });
    }

    // DECSED·DECSEL 의 보호 속성은 정본처럼 구분하지 않는다.
    fn erase_in_display(&mut self, how: u32, _private: bool) {
        self.on_screen(|s| s.erase_in_display(how));
    }

    fn erase_in_line(&mut self, how: u32, _private: bool) {
        self.on_screen(|s| s.erase_in_line(how));
    }

    fn bell(&mut self) {
        self.bell = true;
        if !self.alerts.contains(&Alert::Bell) {
            self.push_alert(Alert::Bell);
        }
    }

    fn alt_hook(&mut self, enter: bool) {
        if enter {
            self.enter_alt();
        } else {
            self.leave_alt();
        }
    }

    fn osc_hook(&mut self, code: &str, param: &str) {
        match code {
            "52" => {
                // 쓰기만 받는다. 읽기 요청(`?`)에 답하면 패널 안의 아무 프로그램이나 사용자의
                // 클립보드를 가져간다.
                if let Some((_, data)) = param.split_once(';')
                    && !data.is_empty()
                    && data != "?"
                {
                    self.clipboard = Some(data.to_owned());
                }
            }
            "9" | "777" => {
                if let Some((title, body)) = parse_osc_alert(code, param) {
                    self.push_alert(Alert::Osc { title, body });
                }
            }
            _ => {}
        }
        self.sync_dropped_rows();
        let cur = self.screen().cursor();
        self.events.push(PaneEvent::Osc {
            code: code.to_owned(),
            param: param.to_owned(),
            history_len: self.history_len(),
            cursor_x: cur.x,
            cursor_y: cur.y,
            alt: self.alt_active(),
        });
    }

    fn kbd_hook(&mut self, op: KbdOp, args: &[u32]) {
        self.on_kbd(op, args);
    }

    fn apc_hook(&mut self, body: &str, cut: bool) {
        self.on_apc(body, cut);
    }

    /// `CSI 14 t`(글자 영역 픽셀) · `CSI 16 t`(셀 픽셀). 셀 크기를 모르면 답하지 않는다.
    fn winop_hook(&mut self, params: &[u32]) {
        let (Some((w, h)), Some((aw, ah))) = (self.cell_px, self.winsize_pixels()) else { return };
        match params.first() {
            Some(14) => self.reply(format!("\x1b[4;{ah};{aw}t").as_bytes(), false),
            Some(16) => self.reply(format!("\x1b[6;{h};{w}t").as_bytes(), false),
            _ => {}
        }
    }

    fn dcs_hook(&mut self, params: &[u32]) -> bool {
        self.gfx.as_mut().is_some_and(|g| g.sixel_begin(params))
    }

    fn dcs_feed(&mut self, data: &str) {
        if let Some(g) = &mut self.gfx {
            g.sixel_feed(data);
        }
    }

    fn dcs_finish(&mut self) {
        self.on_sixel_end();
    }
}

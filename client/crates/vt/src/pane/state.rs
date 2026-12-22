//! 세션 유지 재시작의 상태 넘기기. 정본 `Pane.export_state`·`import_state`·`_serialize_line`.
//!
//! 칸 이름과 꼴은 정본과 같다 — 파이썬 서버가 쓴 상태를 읽고, 그 반대도 된다. 화면에 속하지 않는
//! 칸(pid·핸들·프롬프트 큐·`plugin_state` 등)은 부르는 쪽이 같은 객체에 더한다.

use serde_json::{Value, json};

use super::{Pane, PaneCore};
use crate::screen::{CellText, Cursor, RowRef, Screen};

/// 그림에 쓸 수 있는 바이트(패널 하나만 넘길 때).
const GFX_BUDGET: usize = 16 << 20;

/// 행 하나를 SGR·OSC 8 이 든 글로. 마지막 비공백 칸까지만 낸다.
fn serialize_line(row: RowRef<'_>, columns: usize) -> String {
    let mut out = String::new();
    // 공백만 남은 꼬리를 되돌릴 자리 — 마지막 비공백 칸까지의 길이와 그때의 펜.
    let mut keep = (0, false, false);
    let mut seen = None;
    let mut sgr = String::new();
    let mut link: Option<&str> = None;
    for (text, style) in row.cells().take(columns) {
        if text == CellText::Stub {
            continue;
        }
        if seen != Some(style) {
            seen = Some(style);
            let next = row.link(&style).map(|l| &**l);
            if next != link {
                out.push_str("\x1b]8;;");
                out.push_str(next.unwrap_or(""));
                out.push_str("\x1b\\");
                link = next;
            }
            let next = style.sgr();
            if next != sgr {
                out.push_str(if next.is_empty() { "\x1b[0m" } else { &next });
                sgr = next;
            }
        }
        text.push_to(&mut out);
        if !text.is_blank() {
            keep = (out.len(), !sgr.is_empty(), link.is_some());
        }
    }
    let (len, styled, linked) = keep;
    out.truncate(len);
    if styled {
        out.push_str("\x1b[0m");
    }
    if linked {
        out.push_str("\x1b]8;;\x1b\\");
    }
    out
}

fn cursor_json(c: Cursor) -> Value {
    json!({"x": c.x, "y": c.y, "hidden": c.hidden})
}

fn view_json(s: &Screen) -> Value {
    (0..s.lines())
        .filter_map(|y| s.row(y))
        .map(|r| Value::String(serialize_line(r, s.columns())))
        .collect()
}

fn lines_of(v: Option<&Value>) -> impl Iterator<Item = &str> {
    v.and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str)
}

impl PaneCore {
    pub fn export_state(&self) -> Value {
        let mut budget = GFX_BUDGET;
        self.export_state_with(&mut budget)
    }

    /// `gfx_budget` 은 서버 전체가 나눠 쓰는 그림 바이트의 남은 몫이다.
    pub fn export_state_with(&self, gfx_budget: &mut usize) -> Value {
        let main = &self.main;
        let mut history: Vec<String> = main
            .history()
            .into_iter()
            .flat_map(|h| h.iter())
            .map(|r| serialize_line(RowRef::Packed(r), main.columns()))
            .collect();
        while history.last().is_some_and(String::is_empty) {
            history.pop();
        }
        let mouse: Vec<u32> = [1000, 1002, 1003]
            .into_iter()
            .zip(self.modes.mouse)
            .filter_map(|(m, on)| on.then_some(m))
            .collect();
        let mut d = json!({
            "cols": self.cols,
            "rows": self.rows,
            "mouse_modes": mouse,
            "mouse_sgr": self.modes.mouse_sgr,
            "kbd_main": self.kbd_main,
            "kbd_alt": self.kbd_alt,
            "mok": self.mok,
            "history": history,
            "viewport": view_json(main),
            "cursor": cursor_json(main.cursor()),
            "bracketed": self.modes.bracketed,
        });
        if let Some(alt) = &self.alt {
            d["alt_active"] = Value::Bool(true);
            d["alt_viewport"] = view_json(alt);
            d["alt_cursor"] = cursor_json(alt.cursor());
        }
        if let Some(g) = self.gfx_export(gfx_budget) {
            d["gfx"] = g;
        }
        d
    }
}

impl Pane {
    /// [`export_state`](PaneCore::export_state) 의 값을 갓 만든 패널에 되살린다. 모르는 칸·틀린
    /// 꼴은 기본값으로 읽는다. 되살리느라 먹인 글이 낳은 답·사건은 버린다.
    pub fn import_state(&mut self, d: &Value) {
        if let Some(on) = d.get("bracketed").and_then(Value::as_bool) {
            self.modes.bracketed = on;
        }
        let modes = d.get("mouse_modes").and_then(Value::as_array);
        for (i, m) in [1000, 1002, 1003].into_iter().enumerate() {
            self.modes.mouse[i] =
                modes.is_some_and(|v| v.iter().any(|x| x.as_i64() == Some(m)));
        }
        self.modes.mouse_sgr = d.get("mouse_sgr").and_then(Value::as_bool).unwrap_or(false);

        if d.get("viewport").is_some_and(|v| !v.is_null()) {
            // 끝에 개행을 안 붙여야 마지막 줄들이 화면을 정확히 채운다.
            self.feed_lines(lines_of(d.get("history")).chain(lines_of(d.get("viewport"))));
            self.restore_cursor_at(d.get("cursor"));
        } else if d.get("screen").and_then(Value::as_array).is_some_and(|v| !v.is_empty()) {
            // 옛 판이 쓴 파일(화면과 커서가 따로 없다).
            self.feed_lines(lines_of(d.get("screen")));
            self.feed(b"\r\n");
        }
        if d.get("alt_active").and_then(Value::as_bool).unwrap_or(false) {
            self.feed(b"\x1b[?1049h");
            self.feed_lines(lines_of(d.get("alt_viewport")));
            self.restore_cursor_at(d.get("alt_cursor"));
        }
        // 대체 화면 진입이 그 스택을 비우므로 맨 끝에서 넣는다.
        self.kbd_main = PaneCore::clean_kbd_stack(&d["kbd_main"]);
        self.kbd_alt = if self.alt_active() {
            PaneCore::clean_kbd_stack(&d["kbd_alt"])
        } else {
            Vec::new()
        };
        self.mok = match d.get("mok").and_then(Value::as_u64) {
            Some(n @ 1..=2) => n as u32,
            _ => 0,
        };
        if let Some(g) = d.get("gfx") {
            self.gfx_restore(g);
        }
        self.take_replies();
        self.take_events();
        self.take_alerts();
        self.take_bell();
        self.take_clipboard();
    }

    fn feed_lines<'a>(&mut self, lines: impl Iterator<Item = &'a str>) {
        let mut chunk = String::new();
        for (i, line) in lines.enumerate() {
            if i > 0 {
                chunk.push_str("\r\n");
            }
            chunk.push_str(line);
            if chunk.len() > 1 << 16 {
                self.feed(chunk.as_bytes());
                chunk.clear();
            }
        }
        self.feed(chunk.as_bytes());
    }

    fn restore_cursor_at(&mut self, cur: Option<&Value>) {
        let at = |k: &str| {
            let v = cur.and_then(|c| c.get(k)).and_then(Value::as_i64).unwrap_or(0);
            v.clamp(0, 9998) + 1
        };
        self.feed(format!("\x1b[{};{}H", at("y"), at("x")).as_bytes());
        if cur.and_then(|c| c.get("hidden")).and_then(Value::as_bool).unwrap_or(false) {
            self.feed(b"\x1b[?25l");
        }
    }
}

//! 패널마다 제출한 프롬프트의 기록과 그 판(정본 `prompthistory`).
//!
//! 기록마다 제출 번호를 붙인다. 화면의 턴 블록이 같은 번호를 가지므로 판에서 고른 프롬프트를 글이
//! 아니라 번호로 찾는다. 번호 없이 저장된 옛 기록만 스크롤백에서 글을 찾는다.

use base::i18n::t;
use serde_json::{Value, json};

use super::keys::{decode, keep_last};
use super::pytext::{splitlines, strip};
use super::statusbadges::phrase;

pub const NAMES: [&str; 3] = ["prompt-history", "prompts", "ph"];
pub const SCREEN: &str = "prompt-history";
/// 보관 상한.
const KEEP: usize = 200;
/// 상태줄과 판이 다루는 최근 개수.
pub const TAIL: usize = 30;
const TYPED: usize = 4000;
/// 저장하는 개수.
const SAVED: usize = 100;
/// Claude 가 Esc 두 번으로 보는 간격(밀리초).
const DOUBLE_ESC: f64 = 800.0;

#[derive(Debug, Clone, Default)]
pub struct History {
    typed: String,
    esc_at: Option<f64>,
    texts: Vec<String>,
    ids: Vec<i64>,
    next_id: i64,
    /// 이보다 작은 번호는 화면의 블록과 짝이 없는 옛 기록이다.
    pub legacy_before: i64,
}

fn tail<T>(v: &[T], n: usize) -> &[T] {
    &v[v.len().saturating_sub(n)..]
}

impl History {
    /// Claude 패널에 친 바이트.
    pub fn input(&mut self, data: &[u8], now: f64) {
        let text: Vec<char> = decode(data).chars().collect();
        let mut i = 0;
        while let Some(&c) = text.get(i) {
            i += 1;
            match c {
                '\u{1b}' => {
                    if matches!(text.get(i), None | Some('\u{1b}')) {
                        if self.escape(now) {
                            self.typed.clear();
                        }
                        continue;
                    }
                    if text.get(i) == Some(&'[') {
                        i += 1;
                        while text.get(i).is_some_and(|c| !('\u{40}'..='\u{7e}').contains(c)) {
                            i += 1;
                        }
                    }
                    i += 1;
                }
                '\r' => self.submit(),
                '\u{3}' => self.typed.clear(),
                '\u{8}' | '\u{7f}' => drop(self.typed.pop()),
                c if c == '\n' || c >= ' ' => self.typed.push(c),
                _ => {}
            }
        }
        keep_last(&mut self.typed, TYPED);
    }

    /// 맨몸 Esc. 직전 것과 함께 «두 번» 이 되면 true.
    fn escape(&mut self, now: f64) -> bool {
        let ms = |prev: f64| ((now - prev) * 1e6).round() / 1e3;
        if self.esc_at.is_some_and(|p| ms(p) <= DOUBLE_ESC) {
            self.esc_at = None;
            return true;
        }
        self.esc_at = Some(now);
        false
    }

    fn submit(&mut self) {
        let line = strip(&std::mem::take(&mut self.typed)).to_owned();
        if line.is_empty() {
            return;
        }
        let id = self.next_id;
        self.next_id += 1;
        if self.texts.last() == Some(&line)
            && let Some(last) = self.ids.last_mut()
        {
            *last = id;
            return;
        }
        self.texts.push(line);
        self.ids.push(id);
        let extra = self.texts.len().saturating_sub(KEEP);
        self.texts.drain(..extra);
        self.ids.drain(..extra);
    }

    pub fn last(&self) -> Option<&str> {
        self.texts.last().map(String::as_str)
    }

    /// 상태줄에 싣는 최근 것.
    pub fn recent(&self) -> (&[String], &[i64]) {
        (tail(&self.texts, TAIL), tail(&self.ids, TAIL))
    }

    /// `(글, 번호)` 전부. 블록과 짝짓는 재료다.
    pub fn pairs(&self) -> Vec<(String, i64)> {
        self.texts.iter().cloned().zip(self.ids.iter().copied()).collect()
    }

    /// 최근 목록의 `index` 번째 프롬프트에서 찾을 한 줄.
    pub fn needle(&self, index: usize) -> Option<&str> {
        splitlines(self.recent().0.get(index)?).into_iter().map(strip).find(|l| !l.is_empty())
    }

    pub fn to_saved(&self) -> Value {
        json!({
            "_ph_history": tail(&self.texts, SAVED), "_ph_ids": tail(&self.ids, SAVED),
            "_ph_next_id": self.next_id, "_ph_legacy_before": self.legacy_before,
        })
    }

    /// 저장된 것을 되살린다. 번호가 모자란 옛 저장이면 오래된 것부터 채운다.
    pub fn restore(&mut self, saved: &Value) {
        let Some(texts) = saved["_ph_history"].as_array() else { return };
        self.texts = texts.iter().filter_map(|t| Some(t.as_str()?.to_owned())).collect();
        self.next_id = saved["_ph_next_id"].as_i64().unwrap_or(0).max(0);
        self.legacy_before = 0;
        self.ids = saved["_ph_ids"].as_array().into_iter().flatten().filter_map(Value::as_i64).collect();
        let sorted = self.ids.first().is_none_or(|i| *i >= 0) && self.ids.windows(2).all(|w| w[0] < w[1]);
        if !sorted || self.ids.len() != self.texts.len() {
            self.ids.clear();
        } else if let Some(last) = self.ids.last() {
            self.next_id = self.next_id.max(last.saturating_add(1));
            let old = saved["_ph_legacy_before"].as_i64().unwrap_or(0);
            self.legacy_before = old.clamp(0, self.next_id);
        }
        let missing = self.texts.len() - self.ids.len();
        if missing > 0 {
            let end = self.next_id.saturating_add(missing as i64);
            self.ids.extend(self.next_id..end);
            self.next_id = end;
            self.legacy_before = end;
        }
    }
}

// ── 판 ───────────────────────────────────────────────────────────────────

/// 줄의 열쇠. 번호가 있으면 `패널:h번호`, 옛 기록이면 `패널:차례`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Pick {
    pub pane: i64,
    pub index: i64,
    pub id: Option<i64>,
}

pub fn pick(key: &str) -> Option<Pick> {
    let (pane, rest) = key.rsplit_once(':')?;
    let pane = strip(pane).parse().ok()?;
    match rest.strip_prefix('h') {
        Some(id) => Some(Pick { pane, index: -1, id: Some(id.parse().ok()?) }),
        None => Some(Pick { pane, index: rest.parse().ok()?, id: None }),
    }
}

/// 판. `shown` 은 지금 화면에 있는 블록들의 번호다.
pub fn screen(pane: i64, h: &History, shown: &[i64], lines: i64, selected: Option<usize>) -> Value {
    let (texts, ids) = h.recent();
    let lines = lines.clamp(1, 3);
    let rows: Vec<Value> = texts
        .iter()
        .zip(ids)
        .enumerate()
        .map(|(i, (text, id))| row(pane, i, text, *id, h.legacy_before, shown, lines as usize))
        .collect();
    let n = lines.to_string();
    let (hint, carried) = phrase(
        "↑↓ 이동 · Enter 점프 · c 블록 복사 · b 블록 선택 · +/− 미리보기 {n}행 · Esc 닫기",
        &[("n", &n)],
    );
    let last = rows.len().saturating_sub(1);
    let note = if rows.is_empty() {
        t("(저장된 프롬프트가 없습니다 — Claude 에 프롬프트를 입력해 보세요)")
    } else {
        ""
    };
    json!({
        "t": "plugin_screen", "id": SCREEN, "kind": "list", "title": t("프롬프트 히스토리"),
        "hint": hint, "i18n": {"hint": carried}, "rows": rows, "text": "", "note": note,
        "selected": selected.unwrap_or(last).min(last),
        "keys": {
            "enter": "jump", "c": "copy", "b": "select_block",
            "+": "lines+", "=": "lines+", "-": "lines-",
        },
    })
}

fn row(pane: i64, i: usize, text: &str, id: i64, legacy: i64, shown: &[i64], lines: usize) -> Value {
    let all = splitlines(text);
    let first = all.first().copied().unwrap_or_default();
    let mut more: Vec<String> = all.iter().skip(1).take(lines - 1).map(|l| (*l).to_owned()).collect();
    if all.len() > lines
        && let Some(last) = more.last_mut()
    {
        last.push_str(" …");
    }
    let old = id < legacy;
    let key = if old { format!("{pane}:{i}") } else { format!("{pane}:h{id}") };
    let mut out = json!({"key": key, "label": first, "more": more, "cols": [(i + 1).to_string()]});
    if !old && !shown.contains(&id) {
        let (label, carried) = phrase("{prompt} (화면에 없음)", &[("prompt", first)]);
        out["label"] = label.into();
        out["i18n"] = json!({"label": carried});
    }
    out
}

/// 글로 찾기에 실패했을 때의 알림 `(열쇠, 글)`.
pub fn jump_failure(alt: bool) -> (&'static str, &'static str) {
    if alt {
        (
            "ph.jump_alt",
            "fullscreen(대체 화면) 패널에서는 그 위치로 못 뜁니다 — Claude 의 스티키 바나 transcript 모드의 이전·다음 프롬프트 키를 쓰세요",
        )
    } else {
        ("ph.jump_fail", "그 프롬프트가 스크롤백에 없습니다(회전/재시작으로 사라짐)")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_submission_is_one_entry_and_clearing_keys_drop_the_draft() {
        let mut h = History::default();
        h.input("첫 줄\n둘째\r".as_bytes(), 0.0);
        h.input(b"draft\x03real\r", 0.0);
        h.input(b"real\r", 0.0);
        assert_eq!(h.recent().0, ["첫 줄\n둘째", "real"]);
        assert_eq!(h.recent().1, [0, 2], "이어진 같은 글은 한 항목이고 새 번호를 쓴다");
        h.input(b"gone\x1b", 5.0);
        h.input(b"\x1b", 5.8);
        h.input(b"\x1b[Aok\r", 6.0);
        assert_eq!(h.last(), Some("ok"));
        h.input(b"slow\x1b", 7.0);
        h.input(b"\x1b", 7.9);
        h.input(b"\r", 8.0);
        assert_eq!(h.last(), Some("slow"));
        assert_eq!(h.needle(0), Some("첫 줄"));
    }

    #[test]
    fn an_old_save_gets_numbers_and_is_found_by_text() {
        let mut h = History::default();
        h.restore(&json!({"_ph_history": ["a", "b"]}));
        h.input(b"c\r", 0.0);
        assert_eq!((h.recent().1, h.legacy_before), (&[0, 1, 2][..], 2));
        let s = screen(7, &h, &[], 3, None);
        let keys: Vec<_> = s["rows"].as_array().unwrap().iter().map(|r| r["key"].clone()).collect();
        assert_eq!(keys, ["7:0", "7:1", "7:h2"]);
        assert_eq!(s["rows"][2]["label"], "c (화면에 없음)");
        assert_eq!(pick("7:h2"), Some(Pick { pane: 7, index: -1, id: Some(2) }));
        assert_eq!(pick("7:1"), Some(Pick { pane: 7, index: 1, id: None }));
        assert_eq!(pick("x"), None);
        let mut again = History::default();
        again.restore(&h.to_saved());
        assert_eq!(again.pairs(), h.pairs());
    }
}

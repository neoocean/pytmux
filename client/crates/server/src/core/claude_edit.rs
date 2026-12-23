//! Claude 패널로 가는 키와 프롬프트 직접 편집. 정본 `serverio._handle_input` 의 훅 차례와
//! `promptsel.server_prompt_sel`·`promptedit.server_prompt_edit`.
//!
//! 편집 엔진(`promptedit::PromptPane`)은 화면을 받아 할 일([`Act`])만 돌려준다. 여기서 그 일을 한다.

use serde_json::{Map, Value, json};
use vt::pane::Pane;
use vt::screen::attrs::REVERSE;

use super::claude::Claude;
use super::claude_work::snap;
use super::hub::{Hub, strip_paste_markers};
use super::state::Core;
use crate::cmd::ClientId;
use crate::cmd::claude::fallback;
use crate::cmd::search::notice;
use crate::features::claude::input_box::{InputCell, InputMap, InputRow, input_box, input_map};
use crate::features::claude::promptedit::{Act, PromptPane, ViewIn};
use crate::features::claude::{promptedit, promptsel};
use crate::tree::PaneId;

type Msg = Map<String, Value>;
/// 거절하면 대신 보낼 `input`.
type Kept = (ClientId, Msg);

/// 라이브 화면의 칸으로 짓는 입력칸 지도. 줄 글로 다시 셈하면 폭 2 글자에서 어긋난다.
fn composer(p: &Pane) -> InputMap {
    let s = p.screen();
    let last = s.columns().saturating_sub(1);
    let mut wrap = Vec::new();
    let mut texts: Vec<Vec<(String, bool)>> = Vec::with_capacity(s.lines());
    for y in 0..s.lines() {
        let Some(r) = s.row(y) else { break };
        if r.wrapped() && !r.cell(last).0.is_blank() {
            wrap.push(y);
        }
        texts.push((0..=last).map(|x| {
            let (t, style) = r.cell(x);
            (t.to_text(), style.has(REVERSE))
        }).collect());
    }
    let row = |r: &'_ Vec<(String, bool)>| -> Vec<(usize, bool)> {
        r.iter().enumerate().map(|(i, c)| (i, c.1)).collect()
    };
    let rows: Vec<InputRow> = texts
        .iter()
        .map(|r| {
            InputRow::Cells(
                row(r).into_iter().map(|(i, reverse)| InputCell { data: &r[i].0, reverse }).collect(),
            )
        })
        .collect();
    let c = s.cursor();
    input_map(&rows, &wrap, Some(((!c.hidden).then_some(c.x), c.y)), false)
}

impl Hub {
    /// 붙여넣기 바이트를 그대로 쓴다. 입력 훅은 안 지난다.
    fn paste_bytes(&mut self, pane: PaneId, text: &str) -> Option<Vec<u8>> {
        let p = self.panes.get(&pane).filter(|p| !p.content)?;
        let mut data = strip_paste_markers(text.as_bytes());
        if p.io.screen().pane.bracketed_paste() {
            data = [b"\x1b[200~", &data[..], b"\x1b[201~"].concat();
        }
        p.io.write_large(&data);
        Some(data)
    }

    /// 사용자의 붙여넣기. 쓴 뒤에 Claude 쪽이 그 글을 센다.
    pub(super) fn user_paste(&mut self, pane: PaneId, text: &str) {
        let Some(data) = self.paste_bytes(pane, text) else { return };
        let now = self.core.now();
        let c = self.claude.panes.entry(pane).or_default();
        c.t.typed(&data);
        let acts = c.edit.user_input();
        c.bang.paste();
        if c.t.s.claude.is_some() {
            c.hist.input(&data, now);
        }
        if !acts.is_empty() {
            self.effects.push_back(super::hub::Effect::Acts(pane, acts));
        }
    }

    /// 편집이 끝나기를 기다리는 패널이면 붙여넣기를 줄 세운다.
    pub(super) fn paste_held(&mut self, client: ClientId, pane: PaneId, text: &str) -> bool {
        let now = self.core.now();
        let c = self.claude.panes.get_mut(&pane);
        c.is_some_and(|c| c.edit.hold_paste(client.0, text, now))
    }

    /// 입력칸이 비면 `/exit` 를 친다.
    pub(super) fn fire_bang(&mut self, pane: PaneId, epoch: u64) {
        let Some(p) = self.panes.get(&pane).filter(|p| p.io.epoch == epoch) else { return };
        let Some(c) = self.claude.panes.get_mut(&pane) else { return };
        if let Some(b) = c.bang.send(c.t.s.claude.is_some()) {
            p.io.write(b);
        }
        self.claude.poke(self.core.now());
    }
}

impl Core {
    /// 사용자가 친 글을 Claude 쪽 훅에 알리고 `targets` 에 쓴다. `target` 은 친 그 패널이다.
    pub(super) fn type_in(
        &mut self,
        id: ClientId,
        msg: &Msg,
        target: PaneId,
        targets: &[PaneId],
        mut data: Vec<u8>,
        now: f64,
    ) {
        let bang_on = self.options.exit_bang && targets.len() == 1;
        let passing = self.hub.claude.passing;
        let Some(io) = self.hub.panes.get(&target).map(|p| p.io.clone()) else { return };
        let c = self.hub.claude.panes.entry(target).or_default();
        if c.edit.hold_input(id.0, &Value::Object(msg.clone()), now) {
            return self.hub.claude.poke(now);
        }
        let claude = c.t.s.claude.is_some();
        if bang_on && claude {
            let shown = || {
                let s = snap(&io.screen().pane);
                input_box(&s.lines, &s.wrap, Some(s.cursor_y))
            };
            if let Some(clear) = c.bang.filter(&data, &c.t.s.inbuf, shown, now) {
                data = clear;
                self.hub.timers.push(Claude::bang_timer(target, io.epoch, now));
            }
        }
        if data.is_empty() {
            return;
        }
        c.t.typed(&data);
        if let Some(k) = self.hub.keys.get(&target) {
            self.hub.exact.user_input(k, &data);
        }
        let acts = if passing { Vec::new() } else { c.edit.user_input() };
        c.bang.input(&data);
        if claude {
            c.hist.input(&data, now);
        }
        if !acts.is_empty() {
            self.do_acts(target, acts, None);
        }
        for t in targets {
            let Some(p) = self.hub.panes.get(t).filter(|p| !p.content) else { continue };
            p.io.type_keys(&data, now);
            self.typed_by(*t, id);
            self.reset_view(*t, now);
        }
    }

    /// 직접 편집을 할 패널: 활성 탭에 있고 콘텐츠도 팝업도 아니다.
    fn edit_target(&self, id: ClientId, pane: Option<PaneId>) -> Option<PaneId> {
        let s = self.tree.session(self.session_of(id)?)?;
        let pane = pane.filter(|p| s.popup.as_ref().is_none_or(|x| x.pane != *p))?;
        let ours = s.active_window()?.contains(pane) && !self.hub.panes.get(&pane)?.content;
        ours.then_some(pane)
    }

    /// 지금 화면을 엔진에 보인다.
    fn with_view(
        &mut self,
        pane: PaneId,
        f: impl FnOnce(&mut PromptPane, &ViewIn, u64) -> Vec<Act>,
    ) -> Vec<Act> {
        let sync = self.tree.locate(pane).is_some_and(|(s, wid)| {
            let tab = self.tree.session(s).zip(wid).and_then(|(s, w)| s.tab_by_wid(w));
            tab.is_some_and(|t| t.window.sync)
        });
        let Some(slot) = self.hub.panes.get(&pane) else { return Vec::new() };
        let c = self.hub.claude.panes.entry(pane).or_default();
        let (lines, cursor, hidden, mouse, imap) = {
            let s = slot.io.screen();
            let cur = s.pane.screen().cursor();
            let at = ((cur.x, cur.y), cur.hidden);
            let mouse = (s.pane.mouse_track(), s.pane.mouse_sgr());
            (snap(&s.pane).lines, at.0, at.1, mouse, composer(&s.pane))
        };
        let session = c.t.s.session_id.to_string();
        let v = ViewIn {
            lines: &lines,
            cursor,
            cursor_hidden: hidden,
            claude: c.t.s.claude.is_some(),
            sync,
            mouse,
            session_id: Some(&session),
            imap: Some(imap),
        };
        f(&mut c.edit, &v, c.t.feed_seq)
    }

    /// 엔진이 기다리는 것이 있으면 새 화면을 먹인다.
    pub(super) fn edit_tick(&mut self, pane: PaneId, now: f64) {
        let c = self.hub.claude.panes.get(&pane);
        if !c.is_some_and(|c| c.edit.needs_tick(c.t.feed_seq)) {
            return;
        }
        let acts = self.with_view(pane, |e, v, seq| e.tick(v, seq, now));
        let kept = if acts.contains(&Act::Pass) {
            self.hub.claude.panes.get_mut(&pane).and_then(|c| c.fallback.take())
        } else {
            None
        };
        self.do_acts(pane, acts, kept);
    }

    pub(super) fn prompt_sel(&mut self, id: ClientId, msg: &Msg, now: f64) {
        let motion = msg.get("motion").and_then(Value::as_str).unwrap_or_default();
        let gesture = promptsel::GESTURES.contains(&motion);
        if !gesture && !promptsel::valid(motion) {
            return;
        }
        let kept = kept(id, msg);
        let token = self.ask_token(id, msg, motion == "copy");
        let Some(pane) = self.edit_target(id, msg.get("pane").and_then(Value::as_i64)) else {
            if !gesture && !matches!(motion, "clear" | "copy") {
                self.pass(kept);
            }
            return;
        };
        // 스크롤백을 보는 중이면 클라의 행이 라이브 화면의 행이 아니다.
        if gesture && self.hub.panes.get(&pane).is_some_and(|p| p.io.screen().pane.scroll() != 0) {
            return;
        }
        let (cell, from) = (msg.get("cell"), msg.get("from"));
        self.edit_step(pane, kept, |e, v| e.motion(id.0, token, motion, cell, from, v, now));
    }

    pub(super) fn prompt_edit(&mut self, id: ClientId, msg: &Msg, now: f64) {
        let op = msg.get("op").and_then(Value::as_str).unwrap_or_default();
        if !promptedit::OPS.contains(&op) {
            return;
        }
        let kept = kept(id, msg);
        let Some(pane) = self.edit_target(id, msg.get("pane").and_then(Value::as_i64)) else {
            if op != "cut" {
                self.pass(kept);
            }
            return;
        };
        let (token, text) = (self.ask_token(id, msg, op == "cut"), msg.get("text"));
        self.edit_step(pane, kept, |e, v| e.edit(id.0, token, op, text, v, now));
    }

    /// 엔진이 복사에 그대로 돌려줄 `[순번, _req_token]`. 순번은 복사일 때만 매긴다.
    fn ask_token(&mut self, id: ClientId, msg: &Msg, copy: bool) -> Option<Value> {
        let order = copy.then(|| self.copy_order(id));
        Some(json!([order, msg.get("_req_token")]))
    }

    fn edit_step(
        &mut self,
        pane: PaneId,
        kept: Kept,
        f: impl FnOnce(&mut PromptPane, &ViewIn) -> Vec<Act>,
    ) {
        let mut waiting = false;
        let acts = self.with_view(pane, |e, v, seq| {
            waiting = e.needs_tick(seq);
            f(e, v)
        });
        if acts.contains(&Act::Pass) {
            self.do_acts(pane, acts, Some(kept));
        } else {
            // 거절은 화면을 더 본 뒤에 올 수도 있다. 앞 요청이 기다리는 중이면 그쪽 키를 지킨다.
            if let Some(c) = self.hub.claude.panes.get_mut(&pane)
                && (!waiting || c.fallback.is_none())
            {
                c.fallback = Some(kept);
            }
            self.do_acts(pane, acts, None);
        }
        self.hub.claude.poke(self.hub.core.now());
    }

    /// 클라가 실어 보낸 종전 키를 사용자 입력처럼 보낸다.
    fn pass(&mut self, (id, msg): Kept) {
        if msg.get("data").and_then(Value::as_str).is_none_or(str::is_empty) {
            return;
        }
        self.hub.claude.passing = true;
        self.on_input(id, &msg, self.hub.core.now());
        self.hub.claude.passing = false;
        self.remirror(id);
    }

    pub(super) fn do_acts(&mut self, pane: PaneId, acts: Vec<Act>, mut kept: Option<Kept>) {
        let now = self.hub.core.now();
        for a in acts {
            match a {
                Act::Write(b) => {
                    self.reset_view(pane, now);
                    if let Some(p) = self.hub.panes.get(&pane) {
                        p.io.type_keys(&b, now);
                    }
                }
                Act::Paste(text) => {
                    self.reset_view(pane, now);
                    self.hub.paste_bytes(pane, &text);
                }
                Act::Pass => {
                    if let Some(k) = kept.take() {
                        self.pass(k);
                    }
                }
                Act::Cells => {
                    if let Some((s, _)) = self.tree.locate(pane) {
                        self.broadcast(s);
                    }
                }
                Act::Copy { client, token, text } => {
                    let mut m = json!({"t": "selection", "text": text});
                    let [order, token] = token.map_or([Value::Null, Value::Null], |t| [t[0].clone(), t[1].clone()]);
                    if !token.is_null() {
                        m["_req_token"] = token;
                    }
                    self.send_copy(ClientId(client), m, order.as_u64());
                }
                Act::Reply { client, mut msg } => {
                    msg["pane"] = pane.into();
                    if msg["t"] == "clipboard" {
                        self.send_copy(ClientId(client), msg, None);
                    } else {
                        self.hub.send_now(ClientId(client), &msg);
                    }
                }
                Act::Notice { client, key, ko, sev } => {
                    let m = notice(sev, &key, base::i18n::t(&ko), &[]);
                    self.hub.send_now(ClientId(client), &m);
                }
                Act::ReplayInput { client, msg } => {
                    if let Value::Object(m) = msg {
                        self.on_input(ClientId(client), &m, now);
                    }
                }
                Act::ReplayPaste { text, .. } => {
                    self.reset_view(pane, now);
                    self.hub.user_paste(pane, &text);
                }
            }
        }
    }
}

fn kept(id: ClientId, msg: &Msg) -> Kept {
    let mut m = Msg::new();
    m.insert("t".into(), "input".into());
    m.insert("data".into(), fallback(msg).into());
    m.insert("pane".into(), msg.get("pane").cloned().unwrap_or_default());
    (id, m)
}

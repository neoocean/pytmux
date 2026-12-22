//! `layout`·`tree` 메시지의 기하 칸. 정본 `serverio._layout_msg`·`_tree_msg` ·
//! `servertree._popup_layout`.
//!
//! 정본의 `_layout_msg` 는 셈을 하면서 PTY 크기까지 바꾼다. 여기서는 셈만 하고, 바꿀 크기를
//! [`LayoutGeom::resizes`] 로 돌려준다 — 부르는 쪽이 메시지를 보내기 **전에** 적용한다.

use serde_json::{Map, Value, json};

use super::geom::{Rect, content_rect, popup_content_size, popup_rect};
use super::session::{Popup, Session};
use super::window::{Content, Divider, PaneId, Window};

/// 화면에 보이는 패널 하나.
#[derive(Clone, Debug, PartialEq)]
pub struct PaneGeom {
    pub pane: PaneId,
    /// 내용 영역(테두리 안).
    pub rect: Rect,
    pub boxed: Option<Rect>,
    pub active: bool,
    pub content: Option<Content>,
}

/// 패널 제목줄(테두리 없이 `border_status` 만 켠 때).
#[derive(Clone, Debug, PartialEq)]
pub struct TitlebarGeom {
    pub pane: PaneId,
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub active: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PopupGeom {
    pub pane: PaneId,
    pub rect: Rect,
    pub cw: i32,
    pub ch: i32,
    pub title: String,
}

impl PopupGeom {
    pub fn of(p: &Popup, cols: i32, rows: i32) -> Self {
        let rect = popup_rect(cols, rows, p.want_w, p.want_h);
        let (cw, ch) = popup_content_size(rect);
        Self { pane: p.pane, rect, cw, ch, title: p.title.clone() }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct LayoutGeom {
    pub cols: i32,
    pub rows: i32,
    /// a 먼저 순서(왼쪽·위부터). `Window::panes` 의 순서와 다르다.
    pub panes: Vec<PaneGeom>,
    pub dividers: Vec<Divider>,
    pub titlebars: Vec<TitlebarGeom>,
    pub bordered: bool,
    pub border_status: bool,
    pub active: PaneId,
    pub popup: Option<PopupGeom>,
    /// 줌에 가린 패널과 그 내용 크기. 미리 바꿔 두어야 줌을 풀 때 줄이 한꺼번에 접히지 않는다.
    pub hidden: Vec<(PaneId, i32, i32)>,
}

impl LayoutGeom {
    /// PTY 에 적용할 크기를 정본이 바꾸는 순서대로. 값은 0 이하일 수 있다(아주 작은 화면).
    pub fn resizes(&self) -> impl Iterator<Item = (PaneId, i32, i32)> + '_ {
        self.hidden
            .iter()
            .copied()
            .chain(self.panes.iter().map(|p| (p.pane, p.rect.w, p.rect.h)))
            .chain(self.popup.iter().map(|p| (p.pane, p.cw, p.ch)))
    }

    /// `layout` 메시지. `fill` 이 패널마다 `title`·`mouse`·`mouse_sgr`·키보드 칸 따위 — 트리가
    /// 모르는 칸 — 을 채운다(팝업도 같은 함수를 지나며, 팝업의 `title` 은 덮지 말 것).
    pub fn to_msg(&self, fill: &mut dyn FnMut(PaneId, &mut Map<String, Value>)) -> Value {
        let mut titles: Vec<(PaneId, Value)> = Vec::new();
        let panes: Vec<Value> = self
            .panes
            .iter()
            .map(|p| {
                let mut m = Map::new();
                m.insert("id".into(), p.pane.into());
                put_xywh(&mut m, p.rect);
                m.insert("title".into(), "".into());
                m.insert("box".into(), p.boxed.map_or(Value::Null, Rect::to_json));
                m.insert("active".into(), p.active.into());
                if let Some(c) = &p.content {
                    m.insert("content".into(), json!({"kind": c.kind, "args": c.args}));
                }
                fill(p.pane, &mut m);
                titles.push((p.pane, m.get("title").cloned().unwrap_or_default()));
                Value::Object(m)
            })
            .collect();
        let title_of = |pane: PaneId| {
            titles.iter().find(|(p, _)| *p == pane).map(|(_, t)| t.clone()).unwrap_or_default()
        };
        let titlebars: Vec<Value> = self
            .titlebars
            .iter()
            .map(|t| {
                json!({"x": t.x, "y": t.y, "w": t.w, "title": title_of(t.pane), "active": t.active})
            })
            .collect();
        let popup = self.popup.as_ref().map_or(Value::Null, |p| {
            let mut m = Map::new();
            m.insert("id".into(), p.pane.into());
            put_xywh(&mut m, p.rect);
            m.insert("cx".into(), (p.rect.x + 1).into());
            m.insert("cy".into(), (p.rect.y + 1).into());
            m.insert("cw".into(), p.cw.into());
            m.insert("ch".into(), p.ch.into());
            m.insert("title".into(), p.title.clone().into());
            fill(p.pane, &mut m);
            Value::Object(m)
        });
        json!({
            "t": "layout",
            "cols": self.cols, "rows": self.rows,
            "panes": panes,
            "dividers": self.dividers.iter().map(divider_json).collect::<Vec<_>>(),
            "titlebars": titlebars,
            "bordered": self.bordered,
            "border_status": self.border_status,
            "active": self.active,
            "popup": popup,
        })
    }
}

fn put_xywh(m: &mut Map<String, Value>, r: Rect) {
    m.insert("x".into(), r.x.into());
    m.insert("y".into(), r.y.into());
    m.insert("w".into(), r.w.into());
    m.insert("h".into(), r.h.into());
}

fn divider_json(d: &Divider) -> Value {
    json!({
        "split_id": d.split_id, "orient": d.orient.as_str(),
        "x": d.line.x, "y": d.line.y, "w": d.line.w, "h": d.line.h,
        "rect": d.rect.to_json(),
    })
}

/// 창 하나의 배치. 노드마다 자리를 적는다(방향 이동·방향 크기 조정이 그 값을 쓴다).
pub(super) fn window_geom(
    win: &mut Window,
    cols: i32,
    rows: i32,
    single_border: bool,
) -> LayoutGeom {
    let area = Rect::new(0, 0, cols, rows);
    let active = win.active_pane();
    let border_status = win.border_status;
    let mut hidden = Vec::new();
    if win.zoomed {
        let (all, _) = win.layout_full(area);
        let bordered = all.len() >= 2 || single_border;
        for (pane, r) in all {
            if pane != active {
                let c = content_rect(r, bordered, border_status).rect;
                hidden.push((pane, c.w, c.h));
            }
        }
    }
    let (shown, dividers) = win.compute_layout(area);
    let bordered = shown.len() >= 2 || single_border;
    let (mut panes, mut titlebars) = (Vec::new(), Vec::new());
    for (pane, r) in shown {
        let c = content_rect(r, bordered, border_status);
        if c.titled {
            titlebars.push(TitlebarGeom { pane, x: r.x, y: r.y, w: r.w, active: pane == active });
        }
        panes.push(PaneGeom {
            pane,
            rect: c.rect,
            boxed: c.boxed,
            active: pane == active,
            content: win.leaf(pane).and_then(|l| l.content.clone()),
        });
    }
    LayoutGeom {
        cols,
        rows,
        panes,
        dividers,
        titlebars,
        bordered,
        border_status,
        active,
        popup: None,
        hidden,
    }
}

/// `tree` 메시지. `overview` 가 패널 한 건(`id`·`title`·`cmd`·`remote`…)을 만든다.
pub(super) fn tree_msg(sessions: &[Session], overview: &mut dyn FnMut(PaneId) -> Value) -> Value {
    let sessions: Vec<Value> = sessions
        .iter()
        .map(|s| {
            let windows: Vec<Value> = s
                .tabs
                .iter()
                .enumerate()
                .map(|(i, t)| {
                    let panes: Vec<Value> = t.window.panes().into_iter().map(&mut *overview).collect();
                    json!({"index": i, "name": t.name, "active": i == s.active_index,
                           "pinned": t.pinned, "panes": panes})
                })
                .collect();
            // 세션의 active 는 이 계층에 뜻이 없어 늘 false 다(정본과 같다).
            json!({"name": s.name, "active": false, "windows": windows})
        })
        .collect();
    json!({"t": "tree", "current": null, "sessions": sessions})
}

//! 클라마다 마지막으로 보낸 화면과, 거기서 다음 프레임을 짓는 일.
//!
//! `vt::wire::SentRows` 와 같은 규칙이고 두 가지가 다르다(의도한 차이):
//! 기준 화면이 같은 클라끼리 인코딩을 나눠 쓰고, 행·커서·스크롤이 그대로면 프레임을 안 보낸다.

use std::sync::Arc;

use vt::pane::Frame;
use vt::wire::{DELTA_MAX_RATIO, FrameMeta, WireRow, delta_frame, full_frame};

type Rows = Arc<Vec<Arc<WireRow>>>;

/// 그린 화면 한 장. 여러 클라가 함께 쓴다.
#[derive(Clone, Debug)]
pub struct Shot {
    pub pane: i64,
    rows: Rows,
    cursor: Option<(usize, usize)>,
    wrap: Arc<Vec<usize>>,
    top: usize,
    scroll: usize,
    alt: bool,
}

impl Shot {
    pub fn new(pane: i64, f: Frame, scroll: usize, alt: bool) -> Self {
        Self {
            pane,
            rows: Arc::new(f.rows),
            cursor: f.cursor,
            wrap: Arc::new(f.wrap),
            top: f.top,
            scroll,
            alt,
        }
    }

    fn meta<'a>(&'a self, switch: Option<&'a str>) -> FrameMeta<'a> {
        FrameMeta {
            pane: self.pane,
            cursor: self.cursor,
            wrap: &self.wrap,
            top: self.top,
            scroll: self.scroll,
            alt: self.alt,
            switch,
        }
    }

    /// 온 화면(길이 머리 포함).
    pub fn full(&self) -> Arc<[u8]> {
        framed(&full_frame(&self.rows, &self.meta(None)))
    }

    fn same_as(&self, b: &Shot) -> bool {
        (self.cursor, self.top, self.scroll, self.alt) == (b.cursor, b.top, b.scroll, b.alt)
            && self.wrap == b.wrap
            && self.changed(b).is_some_and(|c| c.is_empty())
    }

    /// `b` 와 다른 행. 행 수가 다르면 `None`.
    fn changed(&self, b: &Shot) -> Option<Vec<usize>> {
        (self.rows.len() == b.rows.len()).then(|| {
            let pairs = b.rows.iter().zip(self.rows.iter()).enumerate();
            pairs.filter(|(_, (x, y))| !Arc::ptr_eq(x, y) && x != y).map(|(i, _)| i).collect()
        })
    }
}

/// 메시지 본문에 4바이트 길이를 붙인다.
pub fn framed(body: &str) -> Arc<[u8]> {
    let mut out = Vec::with_capacity(body.len() + 4);
    out.extend_from_slice(&(body.len() as u32).to_be_bytes());
    out.extend_from_slice(body.as_bytes());
    out.into()
}

/// 클라 하나가 마지막으로 받은 한 패널의 화면.
#[derive(Clone, Default, Debug)]
pub struct Baseline(Option<Shot>);

/// 한 번의 render 를 여러 클라에 보낼 때 쓰는 인코딩 창고. 열쇠는 기준 화면이다.
#[derive(Default)]
pub struct Shared(Vec<(Option<Rows>, Encoded)>);

/// 이미 길이를 붙인 프레임. 바뀐 것이 없으면 없다.
type Encoded = Option<Arc<[u8]>>;

impl Baseline {
    /// 온 화면을 따로 보낸 뒤 기준만 세운다.
    pub fn set(&mut self, shot: &Shot) {
        self.0 = Some(shot.clone());
    }

    /// 다음 프레임은 온 화면으로 보낸다.
    pub fn forget(&mut self) {
        self.0 = None;
    }

    /// 보낼 프레임을 짓고 기준을 옮긴다. 바뀐 것이 없으면 `None`.
    ///
    /// `switch`(탭 전환 증거)가 있으면 늘 보내고 나눠 쓰지 않는다.
    pub fn next(
        &mut self,
        shot: &Shot,
        switch: Option<&str>,
        shared: &mut Shared,
    ) -> Option<Arc<[u8]>> {
        let prev = self.0.replace(shot.clone());
        if switch.is_some() {
            return Some(encode(prev.as_ref(), shot, switch));
        }
        let key = prev.as_ref().map(|p| p.rows.clone());
        let same = |k: &Option<Rows>| match (k, &key) {
            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
            (None, None) => true,
            _ => false,
        };
        if let Some((_, hit)) = shared.0.iter().find(|(k, _)| same(k)) {
            return hit.clone();
        }
        let out = match &prev {
            Some(p) if shot.same_as(p) => None,
            p => Some(encode(p.as_ref(), shot, None)),
        };
        shared.0.push((key, out.clone()));
        out
    }
}

fn encode(prev: Option<&Shot>, shot: &Shot, switch: Option<&str>) -> Arc<[u8]> {
    let meta = shot.meta(switch);
    if let Some(p) = prev
        && let Some(changed) = shot.changed(p)
        && changed.len() as f64 <= shot.rows.len() as f64 * DELTA_MAX_RATIO
    {
        return framed(&delta_frame(&shot.rows, &changed, &meta, p.alt != shot.alt));
    }
    framed(&full_frame(&shot.rows, &meta))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;
    use vt::pane::{Pane, PaneOptions};

    fn shot(p: &mut Pane) -> Shot {
        let f = p.render(true);
        Shot::new(7, f, p.scroll(), p.alt_active())
    }

    fn json(b: &[u8]) -> Value {
        assert_eq!(u32::from_be_bytes([b[0], b[1], b[2], b[3]]) as usize, b.len() - 4);
        serde_json::from_slice(&b[4..]).unwrap()
    }

    #[test]
    fn clients_on_the_same_base_share_one_encoding_and_a_newcomer_gets_the_whole_screen() {
        let mut p = Pane::new(20, 5, PaneOptions::default());
        p.feed(b"one");
        let first = shot(&mut p);
        let (mut a, mut b, mut c) = (Baseline::default(), Baseline::default(), Baseline::default());
        a.set(&first);
        b.set(&first);
        p.feed(b" two");
        let s = shot(&mut p);
        let mut sh = Shared::default();
        let (x, y) = (a.next(&s, None, &mut sh).unwrap(), b.next(&s, None, &mut sh).unwrap());
        assert!(Arc::ptr_eq(&x, &y));
        assert_eq!(json(&x)["t"], "screen-delta");
        assert_eq!(json(&c.next(&s, None, &mut sh).unwrap())["t"], "screen");
        assert_eq!(json(&x)["rows"].as_array().unwrap().len(), 1);
    }

    #[test]
    fn an_unchanged_screen_is_not_sent_but_a_moved_cursor_is() {
        let mut p = Pane::new(20, 5, PaneOptions::default());
        p.feed(b"abc");
        let mut a = Baseline::default();
        assert!(a.next(&shot(&mut p), None, &mut Shared::default()).is_some());
        p.set_dirty(true);
        assert!(a.next(&shot(&mut p), None, &mut Shared::default()).is_none());
        p.feed(b"\x1b[3;1H");
        let f = json(&a.next(&shot(&mut p), None, &mut Shared::default()).unwrap());
        assert_eq!(f["cursor"], serde_json::json!([0, 2]));
        assert_eq!(f["rows"], serde_json::json!([]));
        assert!(f.get("alt").is_none());
    }
}
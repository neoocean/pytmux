//! 캔버스 행만 공유한다. 장면 좌표, 클립, 자리표는 페인트할 때마다 달라질 수 있다.

use super::*;
use std::cell::RefCell;
use std::collections::BTreeSet;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::rc::Rc;

#[cfg(test)]
#[path = "row_cache_tests.rs"]
mod tests;

#[derive(PartialEq)]
struct Settings {
    cols: usize,
    ambiguous_wide: bool,
    cell_px: Option<(f32, f32)>,
    font: FamilyId,
    cjk: Option<FamilyId>,
    font_generation: u64,
    font_size: f32,
    features: FeatureSetId,
    flat: FeatureSetId,
    policy: base::font_features::LigaturePolicy,
    padding: bool,
    palette: base::color_theme::Palette,
    cursor_color: ColorU,
}

impl Settings {
    fn new(view: &SessionView, cols: usize, font_generation: u64) -> Self {
        Self {
            cols,
            // 전역 값은 나란히 도는 다른 시험이 바꾼다 — 시험은 이 뷰가 정한 값으로 본다.
            ambiguous_wide: if cfg!(test) { view.ambig_wide } else { proto::compose::ambiguous_wide() },
            cell_px: view.cell_px.get(),
            font: view.font,
            cjk: view.cjk_font,
            font_generation,
            font_size: view.scaled(13.),
            features: view.font_features,
            flat: view.font_features_flat,
            policy: base::font_features::LigaturePolicy::parse(&view.config.disable_ligatures),
            padding: view.monospace_padding,
            palette: theme_state::palette(),
            cursor_color: view.cursor_color().unwrap_or(crate::theme::FOCUS),
        }
    }
}

#[derive(Default, PartialEq)]
pub(super) struct Blanks {
    frame: Vec<u16>,
    blocks: Vec<u16>,
}

impl Blanks {
    pub(super) fn mask<'a>(&self, text: &'a str, cx: &mut usize) -> std::borrow::Cow<'a, str> {
        if self.frame.is_empty() && self.blocks.is_empty() {
            *cx += if SessionView::printable_ascii(text) {
                text.len()
            } else {
                text.chars().map(proto::compose::char_advance).sum()
            };
            return std::borrow::Cow::Borrowed(text);
        }
        let mut masked = String::with_capacity(text.len());
        for ch in text.chars() {
            masked.push(if self.contains(*cx as u16, ch) { ' ' } else { ch });
            *cx += proto::compose::char_advance(ch);
        }
        std::borrow::Cow::Owned(masked)
    }

    fn contains(&self, x: u16, ch: char) -> bool {
        (self.frame.binary_search(&x).is_ok() && proto::canvas::box_bits(ch).is_some())
            || self.blocks.binary_search(&x).is_ok()
    }
}

#[derive(PartialEq)]
struct Key {
    // 화면 전체가 바뀌면 탐색 중에 긴 문자열을 거듭 비교하지 않는다.
    text_hash: u64,
    runs: Vec<(String, CellStyle)>,
    blanks: Blanks,
    cursor: Option<u16>,
    lig_cursor: Option<u16>,
    probed: bool,
}

struct Entry {
    key: Key,
    probed_after: bool,
    row: SharedRow,
}

#[derive(Default)]
pub(super) struct RowCache {
    settings: Option<Settings>,
    entries: Vec<Option<Entry>>,
    prev: Vec<Option<Entry>>,
    shift: isize,
    #[cfg(test)]
    pub(super) hits: usize,
}

impl RowCache {
    #[cfg(test)]
    pub(super) fn layout_counts(&self) -> Vec<usize> {
        self.entries.iter().flatten().map(|entry| entry.row.0.borrow().layouts).collect()
    }

    pub(super) fn begin(
        &mut self,
        view: &SessionView,
        (cols, height): (usize, usize),
        font_generation: u64,
        frame: &BTreeSet<(u16, u16)>,
        blocks: &BTreeSet<(u16, u16)>,
    ) -> Vec<Blanks> {
        let settings = Settings::new(view, cols, font_generation);
        if self.settings.as_ref() != Some(&settings) {
            self.entries.clear();
            self.settings = Some(settings);
        }
        std::mem::swap(&mut self.prev, &mut self.entries);
        self.entries.clear();
        self.shift = 0;
        self.entries.resize_with(height, || None);
        if self.entries.capacity() > height.saturating_mul(2) {
            self.entries.shrink_to_fit();
        }
        #[cfg(test)]
        { self.hits = 0; }
        // (x, y) 정렬이므로 각 행의 x도 정렬돼 있다.
        let mut blanks: Vec<_> = (0..height).map(|_| Blanks::default()).collect();
        for &(x, y) in frame {
            if let Some(row) = blanks.get_mut(y as usize) {
                row.frame.push(x);
            }
        }
        for &(x, y) in blocks {
            if let Some(row) = blanks.get_mut(y as usize) {
                row.blocks.push(x);
            }
        }
        blanks
    }

    pub(super) fn row(
        &mut self,
        view: &SessionView,
        y: usize,
        runs: Vec<(String, CellStyle)>,
        blanks: Blanks,
        cursor: Option<u16>,
        lig_cursor: Option<u16>,
        probed: &mut bool,
    ) -> Box<dyn Element> {
        let mut hash = DefaultHasher::new();
        for (text, _) in &runs {
            text.hash(&mut hash);
        }
        let key = Key { text_hash: hash.finish(), runs, blanks, cursor, lig_cursor, probed: *probed };
        let matches = |slot: &Option<Entry>| slot.as_ref().is_some_and(|entry| entry.key == key);
        let from = [y, y.wrapping_add_signed(self.shift)].into_iter()
            .find(|&i| self.prev.get(i).is_some_and(matches))
            .or_else(|| self.prev.iter().position(matches));
        // 같은 빈 줄이 여럿이어도 한 트리에 같은 행을 두 번 넣지 않는다.
        let hit = from.and_then(|i| {
            self.shift = i as isize - y as isize;
            self.prev[i].take()
        });
        if y + 1 == self.entries.len() {
            self.prev.clear();
        }
        let slot = &mut self.entries[y];
        if let Some(entry) = hit {
            *probed = entry.probed_after;
            #[cfg(test)]
            { self.hits += 1; }
            let row = entry.row.clone();
            *slot = Some(entry);
            return row.finish();
        }
        let child = view.render_row(&key.runs, &key.blanks, cursor, lig_cursor, probed);
        let row = SharedRow(Rc::new(RefCell::new(Row {
            child,
            layout: None,
            #[cfg(test)]
            layouts: 0,
        })));
        *slot = Some(Entry { key, probed_after: *probed, row: row.clone() });
        row.finish()
    }
}

// Presenter는 새 트리를 만든 다음 이전 트리를 놓는다. 두 트리가 겹치는 동안에도
// 실제 배치·페인트·이벤트 전달은 한 UI 스레드에서 차례로 일어난다.
#[derive(Clone)]
struct SharedRow(Rc<RefCell<Row>>);

struct Row {
    child: Flex,
    layout: Option<(SizeConstraint, Vector2F)>,
    #[cfg(test)]
    layouts: usize,
}

fn same_constraints(prev: SizeConstraint, next: SizeConstraint) -> bool {
    prev.min == next.min && prev.max == next.max
}

impl Element for SharedRow {
    fn layout(
        &mut self,
        constraint: SizeConstraint,
        ctx: &mut LayoutContext,
        app: &AppContext,
    ) -> Vector2F {
        let mut row = self.0.borrow_mut();
        if let Some((prev, size)) = row.layout
            && same_constraints(prev, constraint)
        {
            return size;
        }
        let size = row.child.layout(constraint, ctx, app);
        #[cfg(test)]
        { row.layouts += 1; }
        row.layout = Some((constraint, size));
        size
    }

    fn after_layout(&mut self, ctx: &mut AfterLayoutContext, app: &AppContext) {
        self.0.borrow_mut().child.after_layout(ctx, app);
    }

    fn paint(&mut self, origin: Vector2F, ctx: &mut PaintContext, app: &AppContext) {
        self.0.borrow_mut().child.paint(origin, ctx, app);
    }

    fn size(&self) -> Option<Vector2F> {
        self.0.borrow().child.size()
    }

    fn origin(&self) -> Option<Point> {
        self.0.borrow().child.origin()
    }

    fn dispatch_event(
        &mut self,
        event: &DispatchedEvent,
        ctx: &mut EventContext,
        app: &AppContext,
    ) -> bool {
        self.0.borrow_mut().child.dispatch_event(event, ctx, app)
    }

    #[cfg(test)]
    fn debug_text_content(&self) -> Option<String> {
        self.0.borrow().child.debug_text_content()
    }
}

//! 셀(8바이트)과 행. 정본의 희소 dict 를 연속 배열로 바꾼 것이다.
//!
//! 정본의 dict 는 «한 번도 안 쓴 칸»과 «빈칸을 쓴 칸»을 구분하고, 그 구분이 화면에 보인다:
//! ED(`CSI J`)는 **쓰인 칸만** 배경색으로 지운다. 그래서 안 쓴 칸은 [`Cell::EMPTY`] 로 따로 둔다.

use super::attrs::FastMap;

/// 글자 번호(`ch`)의 갈래: 0 = 넓은 글자의 뒤칸, 맨 위 비트 = 군집 표 번호, 그 밖 = 코드포인트.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(C)]
pub(crate) struct Cell {
    pub(crate) ch: u32,
    pub(crate) st: u32,
}

pub(crate) const STUB: u32 = 0;
pub(crate) const CLUSTER: u32 = 0x8000_0000;
const UNWRITTEN: u32 = 0xffff_ffff;
pub(crate) const SPACE: u32 = 0x20;

impl Cell {
    pub(crate) const EMPTY: Cell = Cell { ch: UNWRITTEN, st: 0 };

    #[inline]
    pub(crate) fn is_empty(self) -> bool {
        self.ch == UNWRITTEN
    }
}

/// 칸 하나의 글자.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum CellText<'a> {
    /// 넓은 글자의 뒤칸(정본의 `data == ""`).
    Stub,
    Char(char),
    /// 글자가 둘 이상인 군집.
    Cluster(&'a str),
}

impl CellText<'_> {
    pub fn push_to(&self, out: &mut String) {
        match self {
            CellText::Stub => {}
            CellText::Char(c) => out.push(*c),
            CellText::Cluster(s) => out.push_str(s),
        }
    }

    pub fn first(&self) -> Option<char> {
        match self {
            CellText::Stub => None,
            CellText::Char(c) => Some(*c),
            CellText::Cluster(s) => s.chars().next(),
        }
    }

    pub fn is_blank(&self) -> bool {
        *self == CellText::Char(' ')
    }

    pub fn to_text(&self) -> String {
        let mut s = String::new();
        self.push_to(&mut s);
        s
    }
}

#[derive(Clone)]
pub(crate) struct Row {
    pub(crate) cells: Vec<Cell>,
    /// 이 값부터 뒤는 전부 안 쓴 칸이다(앞쪽에도 안 쓴 칸이 있을 수 있다).
    pub(crate) len: usize,
    /// 이 줄이 자동 줄바꿈으로 다음 줄에 이어진다.
    pub(crate) wrapped: bool,
}

impl Row {
    pub(crate) fn new(cols: usize) -> Row {
        Row { cells: vec![Cell::EMPTY; cols], len: 0, wrapped: false }
    }

    pub(crate) fn clear(&mut self) {
        let n = self.len.min(self.cells.len());
        self.cells[..n].fill(Cell::EMPTY);
        self.len = 0;
        self.wrapped = false;
    }

    #[inline]
    pub(crate) fn get(&self, x: usize) -> Cell {
        self.cells.get(x).copied().unwrap_or(Cell::EMPTY)
    }

    /// 화면 밖 칸에 쓰는 것은 버린다.
    #[inline]
    pub(crate) fn set(&mut self, x: usize, cell: Cell) {
        if let Some(slot) = self.cells.get_mut(x) {
            *slot = cell;
            if x >= self.len {
                self.len = x + 1;
            }
        }
    }

    #[inline]
    pub(crate) fn is_stub(&self, x: usize) -> bool {
        self.get(x).ch == STUB
    }

    pub(crate) fn resize(&mut self, cols: usize) {
        self.cells.resize(cols, Cell::EMPTY);
        self.len = self.len.min(cols);
    }
}

/// 글자 둘 이상짜리 칸의 글 표. 한 글자면 표를 안 쓴다.
#[derive(Default)]
pub(crate) struct ClusterTable {
    texts: Vec<Box<str>>,
    map: FastMap<Box<str>, u32>,
}

impl ClusterTable {
    pub(crate) fn len(&self) -> usize {
        self.texts.len()
    }

    /// 글 → 글자 번호.
    pub(crate) fn intern(&mut self, text: &str) -> u32 {
        let mut it = text.chars();
        match (it.next(), it.next()) {
            (None, _) => STUB,
            (Some(c), None) => c as u32,
            _ => {
                if let Some(&id) = self.map.get(text) {
                    return id | CLUSTER;
                }
                let id = self.texts.len() as u32;
                self.texts.push(text.into());
                self.map.insert(text.into(), id);
                id | CLUSTER
            }
        }
    }

    /// 글자 번호 → 글. 안 쓴 칸은 빈칸으로 읽는다.
    #[inline]
    pub(crate) fn text(&self, ch: u32) -> CellText<'_> {
        if ch == STUB {
            CellText::Stub
        } else if ch == UNWRITTEN {
            CellText::Char(' ')
        } else if ch & CLUSTER != 0 {
            match self.texts.get((ch & !CLUSTER) as usize) {
                Some(s) => CellText::Cluster(s),
                None => CellText::Char(' '),
            }
        } else {
            CellText::Char(char::from_u32(ch).unwrap_or(' '))
        }
    }

    /// 화면에 남은 군집만 남기고 다시 매긴다.
    pub(crate) fn compact(&mut self, rows: &mut [Row]) {
        let old = std::mem::take(self);
        for row in rows {
            for cell in &mut row.cells {
                if cell.ch & CLUSTER != 0
                    && !cell.is_empty()
                    && let Some(s) = old.texts.get((cell.ch & !CLUSTER) as usize)
                {
                    cell.ch = self.intern(s);
                }
            }
        }
    }
}

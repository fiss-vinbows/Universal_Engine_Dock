//! マスの並び。

use std::ops::Range;

use crate::board::{Cell, EMPTY};

/// マスの場所(行, 列)。一番上の行・一番左の列が 0
pub type Pos = (usize, usize);

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Grid {
    pub cols: usize,
    /// 左上から右へ、1行ずつ
    pub cells: Vec<Cell>,
}

impl Grid {
    pub fn empty(cols: usize, rows: usize) -> Self {
        Self { cols, cells: vec![EMPTY; cols * rows] }
    }

    pub fn rows(&self) -> usize {
        self.cells.len() / self.cols
    }

    pub fn row(&self, r: usize) -> &[Cell] {
        &self.cells[r * self.cols..(r + 1) * self.cols]
    }

    pub fn at(&self, (r, c): Pos) -> Cell {
        self.cells[r * self.cols + c]
    }

    pub fn set(&mut self, (r, c): Pos, cell: Cell) {
        self.cells[r * self.cols + c] = cell;
    }

    /// 種類を問わず、ブロックがあるか
    pub fn filled(&self, at: Pos) -> bool {
        self.at(at) != EMPTY
    }

    /// rows の行の中の、全部のマスの場所
    pub fn positions(&self, rows: Range<usize>) -> impl Iterator<Item = Pos> + use<> {
        let cols = self.cols;
        rows.flat_map(move |r| (0..cols).map(move |c| (r, c)))
    }

    /// from から上下左右に、passes のマスをたどって届く場所(from も含む。rows の行の中だけ)。上の行から、左から順に並べて返す。
    pub fn spread(&self, rows: Range<usize>, from: impl IntoIterator<Item = Pos>, passes: impl Fn(Pos) -> bool) -> Vec<Pos> {
        let mut reached = vec![false; self.cells.len()];
        let mut stack: Vec<Pos> = from.into_iter().collect();
        for &(r, c) in &stack {
            reached[r * self.cols + c] = true;
        }
        while let Some((r, c)) = stack.pop() {
            for (nr, nc) in [(r + 1, c), (r.wrapping_sub(1), c), (r, c + 1), (r, c.wrapping_sub(1))] {
                if rows.contains(&nr) && nc < self.cols && !reached[nr * self.cols + nc] && passes((nr, nc)) {
                    reached[nr * self.cols + nc] = true;
                    stack.push((nr, nc));
                }
            }
        }
        self.positions(rows).filter(|&(r, c)| reached[r * self.cols + c]).collect()
    }
}

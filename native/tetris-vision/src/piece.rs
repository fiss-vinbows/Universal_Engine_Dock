//! 読んだマスの並びから、操作中のミノを探す(Python 版は recognition.py の _infer_current_piece。規則の理由もそちらにある)。

use crate::board::{Cell, EMPTY, PIECES};
use crate::grid::{Grid, Pos};
use crate::image::Rgb;

const I: Cell = 0;
const J: Cell = 5;

/// I と J は色が近いので、明るさ(RGB の最大値を 0〜1 にしたもの)で見分ける。これ以上なら I
const I_J_BRIGHTNESS: f64 = 0.82;

/// 出てきた時の向きの形(I O T S Z J L の順)
const SPAWN_SHAPES: [[Pos; 4]; PIECES] = [
    [(1, 0), (1, 1), (1, 2), (1, 3)],
    [(0, 1), (0, 2), (1, 1), (1, 2)],
    [(0, 1), (1, 0), (1, 1), (1, 2)],
    [(0, 1), (0, 2), (1, 0), (1, 1)],
    [(0, 0), (0, 1), (1, 1), (1, 2)],
    [(0, 0), (1, 0), (1, 1), (1, 2)],
    [(0, 2), (1, 0), (1, 1), (1, 2)],
];

#[derive(Debug, PartialEq, Eq)]
pub struct Falling {
    pub piece: Cell,
    /// 占めるマス。上の行から、左から順
    pub cells: Vec<Pos>,
}

impl Falling {
    pub fn min_row(&self) -> usize {
        self.cells[0].0
    }

    /// ブロックか床の上に載っているか
    pub fn is_resting(&self, grid: &Grid) -> bool {
        self.cells.iter().any(|&(r, c)| !self.cells.contains(&(r + 1, c)) && (r + 1 >= grid.rows() || grid.filled((r + 1, c))))
    }
}

/// 操作中のミノを、limit の行より上から探す。colors は、マスごとの一番鮮やかな画素の色。previous は直前のミノの種類。
pub fn find(grid: &Grid, colors: &[Rgb], previous: Option<Cell>, limit: usize) -> Option<Falling> {
    let mut checked = vec![false; grid.cells.len()];
    for at in grid.positions(0..limit) {
        if checked[at.0 * grid.cols + at.1] || !is_piece(grid.at(at)) {
            continue;
        }
        let cells = grid.spread(0..limit, [at], |p| grid.filled(p));
        for &(r, c) in &cells {
            checked[r * grid.cols + c] = true;
        }
        // 3マスは、一部が隠れたミノ。それより小さい塊は読み違い、大きい塊は積みとつながったものなので使わない
        let piece = match cells.len() {
            4 => shape_piece(&cells),
            3 => None,
            _ => continue,
        };
        if let Some(piece) = piece.or_else(|| color_piece(grid, colors, previous, &cells)) {
            return Some(Falling { piece, cells });
        }
    }
    None
}

pub fn is_piece(cell: Cell) -> bool {
    usize::from(cell) < PIECES
}

/// 4マスの形から決める
fn shape_piece(cells: &[Pos]) -> Option<Cell> {
    let target = normalized(cells);
    (0..PIECES).find(|&piece| {
        let mut shape = SPAWN_SHAPES[piece];
        (0..4).any(|_| {
            shape = shape.map(|(r, c)| (c, 3 - r)); // 右へ90度
            normalized(&shape) == target
        })
    }).map(|piece| piece as Cell)
}

/// 左上へ寄せて、上の行から順に並べた形
fn normalized(cells: &[Pos]) -> Vec<Pos> {
    let top = cells.iter().map(|p| p.0).min().unwrap_or(0);
    let left = cells.iter().map(|p| p.1).min().unwrap_or(0);
    let mut shape: Vec<Pos> = cells.iter().map(|&(r, c)| (r - top, c - left)).collect();
    shape.sort_unstable();
    shape
}

/// 形で決められない時: 直前のミノと同じとみなす。直前が無ければ、一番多い色(同じ数なら、上の行・左の列のマスの色)
fn color_piece(grid: &Grid, colors: &[Rgb], previous: Option<Cell>, cells: &[Pos]) -> Option<Cell> {
    let pieces = || cells.iter().map(|&p| grid.at(p)).filter(|&cell| is_piece(cell));
    let (mut best, mut best_count) = (EMPTY, 0);
    for piece in pieces() {
        let count = pieces().filter(|&other| other == piece).count();
        if count > best_count {
            (best, best_count) = (piece, count);
        }
    }
    match best {
        EMPTY => None,
        _ if previous.is_some() => previous,
        I | J => Some(i_or_j(grid, colors, cells)),
        _ => Some(best),
    }
}

/// I か J と読んだマスの明るさの中央値で、どちらかを決める
fn i_or_j(grid: &Grid, colors: &[Rgb], cells: &[Pos]) -> Cell {
    let mut values: Vec<f64> = cells
        .iter()
        .filter(|&&p| matches!(grid.at(p), I | J))
        .map(|&(r, c)| f64::from(colors[r * grid.cols + c].into_iter().max().unwrap_or(0)) / 255.0)
        .collect();
    values.sort_unstable_by(f64::total_cmp);
    let n = values.len();
    let median = if n % 2 == 1 { values[n / 2] } else { (values[n / 2 - 1] + values[n / 2]) / 2.0 };
    if median >= I_J_BRIGHTNESS { I } else { J }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::GARBAGE;

    const BRIGHT: Rgb = [0, 230, 230];

    fn grid(cells: &[(Pos, Cell)]) -> Grid {
        let mut grid = Grid::empty(10, 20);
        for &(at, cell) in cells {
            grid.set(at, cell);
        }
        grid
    }

    #[test]
    fn four_cells_are_read_by_shape() {
        // 色は全部 O と読んでいても、形が T なら T
        let grid = grid(&[((3, 4), 1), ((4, 3), 1), ((4, 4), 1), ((4, 5), 1)]);
        let found = find(&grid, &[BRIGHT; 200], Some(0), 18).unwrap();
        assert_eq!((found.piece, found.min_row()), (2, 3));
    }

    #[test]
    fn every_shape_of_every_piece() {
        for (piece, mut shape) in SPAWN_SHAPES.into_iter().enumerate() {
            for _ in 0..4 {
                assert_eq!(shape_piece(&shape), Some(piece as Cell));
                shape = shape.map(|(r, c)| (c, 3 - r));
            }
        }
    }

    #[test]
    fn three_cells_are_read_by_color() {
        let three = grid(&[((3, 4), 3), ((3, 5), 4), ((3, 6), 4)]);
        assert_eq!(find(&three, &[BRIGHT; 200], None, 18).unwrap().piece, 4); // 多い色
        assert_eq!(find(&three, &[BRIGHT; 200], Some(6), 18).unwrap().piece, 6); // 直前のミノ
        let tie = grid(&[((3, 4), 3), ((3, 5), GARBAGE), ((3, 6), 4)]);
        assert_eq!(find(&tie, &[BRIGHT; 200], None, 18).unwrap().piece, 3); // 同じ数なら左
        let i_or_j = grid(&[((3, 4), J), ((3, 5), J), ((3, 6), J)]);
        assert_eq!(find(&i_or_j, &[BRIGHT; 200], None, 18).unwrap().piece, I);
        assert_eq!(find(&i_or_j, &[[0, 150, 190]; 200], None, 18).unwrap().piece, J);
    }

    #[test]
    fn other_sizes_are_skipped() {
        let mut cells = vec![((0, 0), 2), ((0, 1), 2)]; // 2マス
        cells.extend((3..8).map(|c| ((5, c), 1))); // 5マス
        assert_eq!(find(&grid(&cells), &[BRIGHT; 200], None, 18), None);
        cells.extend([((10, 0), 0), ((11, 0), 0), ((12, 0), 0), ((13, 0), 0)]);
        assert_eq!(find(&grid(&cells), &[BRIGHT; 200], None, 18).unwrap().cells[0], (10, 0));
        assert_eq!(find(&grid(&cells), &[BRIGHT; 200], None, 12), None); // limit より下は見ない
    }
}

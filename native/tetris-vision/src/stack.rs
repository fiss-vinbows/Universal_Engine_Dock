//! 置かれたブロックの範囲と、マスごとの確かめ(Python 版は recognition.py の _settled_top_row ほか。規則の理由もそちらにある)。

use std::ops::Range;

use crate::board::{Cell, EMPTY};
use crate::grid::Grid;

/// 積みの途中にあってよい、空と読まれた行の数(光の演出による読み違い)
const MAX_SKIPPED_ROWS: usize = 1;

/// マスの変化を確かめる時間(秒)。Python 版は persistence.py の CONFIRM_SEC
const CONFIRM_SEC: f64 = 0.04;

/// まだ確かめている途中の値と、それを最初に見た時刻(秒)
pub type Pending = Option<(Cell, f64)>;

/// 置かれたブロックの一番上の行(無ければ行の数)。下に支えのあるマスが1つでもある行を数える
pub fn settled_top(grid: &Grid) -> usize {
    let mut below = vec![false; grid.cols]; // その列の、今の行より下にブロックがあるか
    top_of_stack(grid.rows(), |r| {
        let mut supported = false;
        for (c, below) in below.iter_mut().enumerate() {
            if grid.filled((r, c)) {
                supported |= *below || r + 1 == grid.rows();
                *below = true;
            }
        }
        supported
    })
}

/// 操作中のミノを探す範囲の下限。落ちている途中のミノを含めないように、2マス以上埋まった行だけを積みとみなす
pub fn falling_limit(grid: &Grid) -> usize {
    top_of_stack(grid.rows(), |r| (0..grid.cols).filter(|&c| grid.filled((r, c))).count() >= 2)
}

/// 下の行から、is_stack の行が続く所まで上がる
fn top_of_stack(rows: usize, mut is_stack: impl FnMut(usize) -> bool) -> usize {
    let (mut top, mut skipped) = (rows, 0);
    for r in (0..rows).rev() {
        if is_stack(r) {
            (top, skipped) = (r, 0);
        } else {
            skipped += 1;
            if skipped > MAX_SKIPPED_ROWS {
                break;
            }
        }
    }
    top
}

/// 積みに加わった rows の行が、実は積みのすぐ上を落ちているミノか: 空の行があり、ブロックが4マス以下の1つの塊
pub fn is_falling_piece(grid: &Grid, rows: Range<usize>) -> bool {
    if !rows.clone().any(|r| grid.row(r).iter().all(|&c| c == EMPTY)) {
        return false;
    }
    let filled: Vec<_> = grid.positions(rows.clone()).filter(|&p| grid.filled(p)).collect();
    (1..=4).contains(&filled.len()) && grid.spread(rows, [filled[0]], |p| grid.filled(p)).len() == filled.len()
}

/// anchor の行より上にある、anchor 以降の行のブロックとつながっていないマスを空にする
pub fn drop_unconnected(grid: &mut Grid, anchor: usize) {
    let rows = grid.rows();
    let base: Vec<_> = grid.positions(anchor..rows).filter(|&p| grid.filled(p)).collect();
    let connected = grid.spread(0..rows, base, |p| grid.filled(p));
    let mut kept = Grid::empty(grid.cols, rows);
    for at in connected {
        kept.set(at, grid.at(at));
    }
    *grid = kept;
}

/// top 以降の行のマスの変化を確かめる。返り値は (使う盤面, 確かめている途中の値)。
///
/// 支えのあるブロックが現れた時はすぐに、ほかの変化は同じ値が CONFIRM_SEC 続いた時に受け入れる。
pub fn confirm(read: &Grid, top: usize, confirmed: Option<&Grid>, pending: Option<&[Pending]>, now: f64) -> (Grid, Vec<Pending>) {
    let mut next_pending = vec![None; read.cells.len()];
    let mut next = read.clone();
    let Some(before) = confirmed else { return (next, next_pending) };
    let rows = read.rows();
    let appeared = |p| read.filled(p) && !before.filled(p);
    for at @ (r, c) in read.positions(top..rows) {
        let (value, old) = (read.at(at), before.at(at));
        let supported = || r + 1 >= rows || before.filled((r + 1, c));
        if value == old || (appeared(at) && supported()) {
            continue;
        }
        let i = r * read.cols + c;
        let since = match pending.and_then(|p| p[i]) {
            Some((seen, since)) if seen == value => since,
            _ => now,
        };
        if now - since < CONFIRM_SEC {
            next.set(at, old);
            next_pending[i] = Some((value, since));
        }
    }
    // 受け入れたブロックとつながっているものは、同じミノの一部なので、一緒に受け入れる
    let accepted: Vec<_> = read.positions(top..rows).filter(|&p| appeared(p) && next.filled(p)).collect();
    for at @ (r, c) in read.spread(top..rows, accepted, appeared) {
        next.set(at, read.at(at));
        next_pending[r * read.cols + c] = None;
    }
    (next, next_pending)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::GARBAGE;
    use crate::grid::Pos;

    fn grid(cells: &[(Pos, Cell)]) -> Grid {
        let mut grid = Grid::empty(10, 20);
        for c in 0..10 {
            grid.set((19, c), GARBAGE);
        }
        for &(at, cell) in cells {
            grid.set(at, cell);
        }
        grid
    }

    #[test]
    fn top_rows() {
        let stem = grid(&[((18, 0), 6), ((17, 0), 6)]); // 1マスだけの柱
        assert_eq!((settled_top(&stem), falling_limit(&stem)), (17, 19));
        let gap = grid(&[((17, 3), 2), ((17, 4), 2)]); // 1行空いた上のブロック
        assert_eq!((settled_top(&gap), falling_limit(&gap)), (17, 17));
        let floating = grid(&[((16, 3), 2), ((16, 4), 2)]); // 2行空いている
        assert_eq!((settled_top(&floating), falling_limit(&floating)), (19, 19));
        assert_eq!(settled_top(&Grid::empty(10, 20)), 20);
    }

    #[test]
    fn piece_above_the_stack() {
        let piece = [((17, 3), 2), ((17, 4), 2), ((17, 5), 2), ((16, 4), 2)];
        assert!(is_falling_piece(&grid(&piece), 16..19));
        assert!(!is_falling_piece(&grid(&piece), 16..18)); // 空の行が無い
        assert!(!is_falling_piece(&grid(&[piece[0], piece[2]]), 16..19)); // 2つの塊
        assert!(!is_falling_piece(&grid(&[]), 16..19));
        let five: Vec<_> = piece.into_iter().chain([((17, 6), 2)]).collect();
        assert!(!is_falling_piece(&grid(&five), 16..19)); // ミノより大きい塊
    }

    #[test]
    fn unconnected_cells_are_dropped() {
        let mut board = grid(&[((18, 0), 6), ((17, 0), 6), ((10, 5), 2)]);
        drop_unconnected(&mut board, 19);
        assert_eq!(board, grid(&[((18, 0), 6), ((17, 0), 6)]));
    }

    #[test]
    fn supported_blocks_are_accepted_together() {
        // 左の2マスは下に支えがあり、右の1マスは張り出している
        let read = grid(&[((18, 3), 6), ((17, 3), 6), ((17, 4), 6), ((12, 8), 2)]);
        let (board, pending) = confirm(&read, 12, Some(&grid(&[])), None, 5.0);
        assert_eq!(board, grid(&[((18, 3), 6), ((17, 3), 6), ((17, 4), 6)]));
        assert_eq!(pending.iter().flatten().collect::<Vec<_>>(), [&(2, 5.0)]); // 宙に浮いたマスは確かめる
    }

    #[test]
    fn disappearing_blocks_wait() {
        let before = grid(&[((18, 3), 6)]);
        let (board, pending) = confirm(&grid(&[]), 18, Some(&before), None, 5.0);
        assert_eq!(board, before);
        let (board, pending) = confirm(&grid(&[]), 18, Some(&before), Some(&pending), 5.03);
        assert_eq!((board, pending[183]), (before.clone(), Some((EMPTY, 5.0))));
        let (board, pending) = confirm(&grid(&[]), 18, Some(&before), Some(&pending), 5.05);
        assert_eq!((board, pending[183]), (grid(&[]), None));
    }
}

//! おじゃまのせり上がりを、1枚の読み取りから見つける(Python 版は recognition.py の _find_rise_in_grid)。

use crate::board::{EMPTY, GARBAGE};
use crate::grid::Grid;

/// 1回のせり上がりとして探す最大の行数
const MAX_ROWS: usize = 12;
/// おじゃまの行とみなすのに必要な、おじゃまの色のマスの数
const MIN_GARBAGE_CELLS: usize = 7;
/// 上へずらした前の盤面と比べて、余分にあってよいマスの数(同時に固定したミノと、次のミノの分)
const MAX_EXTRA_CELLS: usize = 8;
/// 同じく、欠けていてよいマスの数
const MAX_MISSING_CELLS: usize = 2;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rise {
    pub rows: usize,
    /// 前の盤面をずらしたものと食い違うマスの数
    pub mismatch: usize,
}

/// now が、reference から何行せり上がったものか
pub fn find(reference: &Grid, now: &Grid) -> Option<Rise> {
    let rows = now.rows();
    let mut best: Option<Rise> = None;
    for rise in 1..=MAX_ROWS.min(rows) {
        if !is_garbage_row(now, rows - rise) {
            break; // 一番下から続くおじゃまの行はここまで
        }
        let (mut missing, mut extra) = (0, 0);
        for (before, after) in reference.cells[rise * reference.cols..].iter().zip(&now.cells) {
            missing += usize::from(*before != EMPTY && *after == EMPTY);
            extra += usize::from(*before == EMPTY && *after != EMPTY);
        }
        let mismatch = missing + extra;
        if missing <= MAX_MISSING_CELLS && extra <= MAX_EXTRA_CELLS && best.is_none_or(|b| mismatch < b.mismatch) {
            best = Some(Rise { rows: rise, mismatch });
        }
    }
    best
}

/// 穴が1つだけのおじゃまの行か(ライン消去の光は、穴が無いので区別できる)
fn is_garbage_row(grid: &Grid, r: usize) -> bool {
    let count = |cell| grid.row(r).iter().filter(|&&c| c == cell).count();
    count(EMPTY) == 1 && count(GARBAGE) >= MIN_GARBAGE_CELLS
}

/// reference を上へずらし、空いた下の行へ now のおじゃまの行を入れた盤面
pub fn shifted(reference: &Grid, now: &Grid, rise: usize) -> Grid {
    let moved = rise * now.cols;
    let cells = [&reference.cells[moved..], &now.cells[now.cells.len() - moved..]].concat();
    Grid { cols: now.cols, cells }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 下の行だけを文字で書いた盤面(. = 空、G = おじゃま、ほかは O)
    fn grid(rows: &[&str]) -> Grid {
        let cells = rows.iter().flat_map(|row| row.bytes()).map(|b| match b {
            b'.' => EMPTY,
            b'G' => GARBAGE,
            _ => 1,
        });
        let mut all = vec![EMPTY; (20 - rows.len()) * 10];
        all.extend(cells);
        Grid { cols: 10, cells: all }
    }

    #[test]
    fn finds_rows_and_shifts() {
        let before = grid(&["OO..OOO.OO", "OOOO.OOOOO"]);
        let after = grid(&["...OOOO...", "OO..OOO.OO", "OOOO.OOOOO", "GGG.GGGGGG", "GGG.GGGGGG"]);
        assert_eq!(find(&before, &after), Some(Rise { rows: 2, mismatch: 4 }));
        let risen = grid(&["OO..OOO.OO", "OOOO.OOOOO", "GGG.GGGGGG", "GGG.GGGGGG"]);
        assert_eq!(shifted(&before, &after, 2), risen);
    }

    #[test]
    fn line_clear_light_is_not_a_rise() {
        let before = grid(&["OO..OOO.OO", "OOOO.OOOOO"]);
        assert_eq!(find(&before, &grid(&["OO..OOO.OO", "OOOO.OOOOO", "GGGGGGGGGG"])), None);
        assert_eq!(find(&before, &before), None);
    }
}

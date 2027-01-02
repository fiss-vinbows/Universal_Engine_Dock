//! 撮った画面1枚 → 盤面・操作中のミノ・HOLD・NEXT(Python 版は recognition.py の recognize。規則の理由もそちらにある)。

use crate::board::{self, Cell, EMPTY, PIECES};
use crate::grid::Grid;
use crate::image::{Image, Patch};
use crate::piece::{self, Falling};
use crate::rise;
use crate::slot::{self, Slot};
use crate::stack::{self, Pending};

/// 画像の中の長方形(左, 上, 幅, 高さ)
pub type Rect = [usize; 4];

/// 読む場所と、色の見本
pub struct Layout<'a> {
    pub cols: usize,
    pub rows: usize,
    pub board: Rect,
    pub hold: Rect,
    pub next: &'a [Rect],
    pub templates: &'a [Patch; PIECES],
    /// 見本ごとの、ミノの本体の色
    pub slot_colors: &'a [[f32; 3]; PIECES],
}

/// 前の読み取りから引き継ぐもの
#[derive(Default)]
pub struct Before<'a> {
    pub piece: Option<Cell>,
    /// Reading::falling_limit
    pub falling_limit: Option<usize>,
    /// Reading::confirmed
    pub confirmed: Option<Grid>,
    /// Reading::pending
    pub pending: Option<&'a [Pending]>,
    /// せり上がりを探す時に、confirmed のほかに基準にする盤面
    pub rise_references: Vec<Grid>,
}

pub struct Reading {
    pub falling: Option<Falling>,
    pub hold: Slot,
    pub next: Vec<Slot>,
    /// 置かれたブロック(上に載っている操作中のミノを含む)
    pub board: Grid,
    /// 置かれたブロック(操作中のミノを含まない)
    pub confirmed: Grid,
    pub pending: Vec<Pending>,
    /// 操作中のミノを探した範囲の下限
    pub falling_limit: usize,
    /// 同じく、前の読み取りと比べて直す前の値
    pub raw_falling_limit: usize,
    /// 見つけたおじゃまのせり上がりの行数
    pub rise: usize,
}

/// 1枚を読む。Ok(None) は対局中の画面ではない時、Err は読む場所が画像に収まらないなどで計算できない時。
pub fn read(image: &Image, layout: &Layout, mut before: Before, now: f64) -> Result<Option<Reading>, Unreadable> {
    let crop = |[left, top, width, height]: Rect| image.crop(top, left, height, width).ok_or(Unreadable);
    let (cells, colors) =
        board::read(&crop(layout.board)?, layout.cols, layout.rows, layout.templates, before.confirmed.as_ref().map(|g| &g.cells[..]))
            .ok_or(Unreadable)?;
    let grid = Grid { cols: layout.cols, cells };

    let rise = follow_rise(&grid, &mut before);
    let top = stack::settled_top(&grid);
    let raw_falling_limit = stack::falling_limit(&grid);
    let falling_limit = match before.falling_limit {
        Some(limit) if raw_falling_limit < limit && stack::is_falling_piece(&grid, raw_falling_limit..limit) => limit,
        _ => raw_falling_limit,
    };
    let falling = piece::find(&grid, &colors, before.piece, falling_limit);

    let read_slot = |rect| Ok(slot::read(&crop(rect)?, layout.slot_colors));
    let hold = read_slot(layout.hold)?;
    let next = layout.next.iter().copied().map(read_slot).collect::<Result<Vec<_>, _>>()?;
    if is_impossible(&next) {
        return Ok(None);
    }

    let mut settled = Grid::empty(grid.cols, grid.rows());
    settled.cells[top * grid.cols..].copy_from_slice(&grid.cells[top * grid.cols..]);
    match &falling {
        Some(falling) => falling.cells.iter().for_each(|&at| settled.set(at, EMPTY)),
        None => stack::drop_unconnected(&mut settled, falling_limit),
    }
    let (confirmed, pending) = stack::confirm(&settled, top, before.confirmed.as_ref(), before.pending, now);

    // 積みに載っているミノは、そのマスに次の手を出さないように、盤面にも入れる
    let mut board = confirmed.clone();
    if let Some(falling) = falling.as_ref().filter(|f| f.is_resting(&grid)) {
        for &at in falling.cells.iter().filter(|at| at.0 >= top && !confirmed.filled(**at)) {
            board.set(at, falling.piece);
        }
    }

    // NEXT の1つ目・HOLD・盤面が全部空なら、対局中の画面ではない
    let is_piece = |slot: Option<&Slot>| matches!(slot, Some(Slot::Piece(_)));
    if !is_piece(next.first()) && !is_piece(Some(&hold)) && board.cells.iter().all(|&c| c == EMPTY) {
        return Ok(None);
    }
    Ok(Some(Reading { falling, hold, next, board, confirmed, pending, falling_limit, raw_falling_limit, rise }))
}

#[derive(Debug)]
pub struct Unreadable;

/// せり上がっていれば、前の読み取りから引き継いだものの方を同じだけ上へずらす。返り値はせり上がった行数
fn follow_rise(grid: &Grid, before: &mut Before) -> usize {
    let Some(confirmed) = &before.confirmed else { return 0 };
    let found = (std::iter::once(confirmed).chain(&before.rise_references))
        .filter_map(|reference| rise::find(reference, grid).map(|rise| (rise, reference)))
        .min_by_key(|(rise, _)| rise.mismatch); // 同じなら先の盤面
    let Some((rise, reference)) = found else { return 0 };
    before.confirmed = Some(rise::shifted(reference, grid, rise.rows));
    before.pending = None;
    before.falling_limit = before.falling_limit.map(|limit| limit.saturating_sub(rise.rows));
    rise.rows
}

/// NEXT に同じミノが3つ以上ある(7種1巡の配り方では起こらないので、読み違い)
fn is_impossible(next: &[Slot]) -> bool {
    (0..PIECES as Cell).any(|piece| next.iter().filter(|&&slot| slot == Slot::Piece(piece)).count() >= 3)
}

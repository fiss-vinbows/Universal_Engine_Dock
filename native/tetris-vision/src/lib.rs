//! テトリスの画面の読み取り。今は Python(uedock/games/tetris/vision/vision_native.py)から ctypes で呼ぶ。
//!
//! 1枚の画面をまとめて読むのは screen。その中で使う、画素の計算は board(盤面)と slot(HOLD・NEXT)、読んだマスの並びから
//! 見分けるのは piece(操作中のミノ)・stack(置かれたブロック)・rise(おじゃまのせり上がり)。Rust の部品からはそのまま
//! 呼べる。このファイルは DLL の口だけ。
//! 返り値は 0 以上 = 答え、-1 = 計算できなかった(呼ぶ側は Python 版で計算する)。

pub mod board;
pub mod grid;
pub mod image;
pub mod piece;
pub mod rise;
pub mod screen;
pub mod slot;
pub mod stack;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice::{from_raw_parts, from_raw_parts_mut};

use board::{Cell, PIECES};
use grid::Grid;
use image::{Image, Patch, Rgb};
use screen::{Before, Layout, Rect};
use slot::Slot;

/// 呼び方や答えの中身を変えたら上げる(vision_native.py の VERSION と同じ値)
const VERSION: u32 = 2;

const SLOT_EMPTY: i32 = 7;
const SLOT_UNREAD: i32 = 8;
/// 確かめている途中の値が無いマス
const NO_PENDING: Cell = 255;

/// DLL の外へ panic を出さない(出すと UED ごと落ちる)
fn guard(run: impl FnOnce() -> i32) -> i32 {
    catch_unwind(AssertUnwindSafe(run)).unwrap_or(-1)
}

/// 画像1枚。data は左上の画素の R、strides は1行下・1列右・次の色までの距離(バイト)
#[repr(C)]
pub struct RawImage {
    data: *const u8,
    strides: [isize; 3],
    width: usize,
    height: usize,
}

impl RawImage {
    /// # Safety
    /// 読める画像を指すこと。
    unsafe fn image(&self) -> Image {
        unsafe { Image::new(self.data, self.strides, self.width, self.height) }
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn tetris_vision_version() -> u32 {
    VERSION
}

/// # Safety
/// どれも読める画像を指すこと。
unsafe fn patches(templates: &[RawImage; PIECES]) -> [Patch; PIECES] {
    std::array::from_fn(|i| {
        let image = unsafe { templates[i].image() };
        image.patch(0, 0, image.height, image.width)
    })
}

fn slot_code(slot: Slot) -> i32 {
    match slot {
        Slot::Piece(piece) => piece.into(),
        Slot::Empty => SLOT_EMPTY,
        Slot::Unread => SLOT_UNREAD,
    }
}

/// 盤面を読む。
///
/// # Safety
/// image は読める画像、templates は見本の画像 7 枚(I O T S Z J L の順)、previous は cols×rows 個のマスの値か null、
/// cells と colors は cols×rows 個ぶんの書き込める場所を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tetris_vision_board(
    image: *const RawImage, cols: usize, rows: usize, templates: *const [RawImage; PIECES], previous: *const Cell, cells: *mut Cell,
    colors: *mut Rgb,
) -> i32 {
    guard(|| unsafe {
        let size = cols * rows;
        let templates = patches(&*templates);
        let previous = (!previous.is_null()).then(|| from_raw_parts(previous, size));
        let Some((found, vivid)) = board::read(&(*image).image(), cols, rows, &templates, previous) else { return -1 };
        from_raw_parts_mut(cells, size).copy_from_slice(&found);
        from_raw_parts_mut(colors, size).copy_from_slice(&vivid);
        0
    })
}

/// HOLD・NEXT の1枠を読む。返り値は 0〜6 = ミノ、7 = 何も出ていない、8 = 読めない。
///
/// # Safety
/// image は読める画像を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tetris_vision_slot(image: *const RawImage, colors: *const [[f32; 3]; PIECES]) -> i32 {
    guard(|| unsafe { slot_code(slot::read(&(*image).image(), &*colors)) })
}

/// 画面1枚を読むのに要るもの。size = cols×rows
#[repr(C)]
pub struct RawRequest {
    image: RawImage,
    /// 盤面・HOLD・NEXT(1つ目から)の場所
    rects: *const Rect,
    rect_count: usize,
    cols: usize,
    rows: usize,
    templates: *const [RawImage; PIECES],
    slot_colors: *const [[f32; 3]; PIECES],
    /// 前の読み取りのミノ。無ければ -1
    piece: i32,
    /// 前の読み取りの、ミノを探した範囲の下限。無ければ -1
    falling_limit: i32,
    /// 前に確かめた盤面。size 個。無ければ null(次の2つも)
    confirmed: *const Cell,
    /// 確かめている途中の値(無いマスは NO_PENDING)と、最初に見た時刻。size 個ずつ
    pending: *const Cell,
    pending_since: *const f64,
    /// せり上がりを探す時の基準の盤面。size 個 × reference_count
    references: *const Cell,
    reference_count: usize,
    now: f64,
}

/// 読んだ結果。配列は呼ぶ側が用意する
#[repr(C)]
pub struct RawReading {
    /// 操作中のミノ。読めなければ -1
    piece: i32,
    min_row: i32,
    hold: i32,
    falling_limit: i32,
    raw_falling_limit: i32,
    rise: i32,
    /// rect_count - 2 個
    next: *mut i32,
    /// ここから下は size 個ずつ
    board: *mut Cell,
    confirmed: *mut Cell,
    pending: *mut Cell,
    pending_since: *mut f64,
}

/// 画面1枚を読む。返り値は 1 = 読めた、0 = 対局中の画面ではない。
///
/// # Safety
/// request と reading の中の場所が、どれも説明のとおりの個数だけ読める・書き込めること。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tetris_vision_screen(request: *const RawRequest, reading: *mut RawReading) -> i32 {
    guard(|| unsafe {
        let (request, out) = (&*request, &mut *reading);
        let size = request.cols * request.rows;
        let [board, hold, next @ ..] = from_raw_parts(request.rects, request.rect_count) else { return -1 };
        let grid = |at: *const Cell| Grid { cols: request.cols, cells: from_raw_parts(at, size).to_vec() };
        let pending: Option<Vec<_>> = (!request.pending.is_null()).then(|| {
            let since = from_raw_parts(request.pending_since, size);
            from_raw_parts(request.pending, size).iter().zip(since).map(|(&cell, &t)| (cell != NO_PENDING).then_some((cell, t))).collect()
        });
        let layout = Layout {
            cols: request.cols,
            rows: request.rows,
            board: *board,
            hold: *hold,
            next,
            templates: &patches(&*request.templates),
            slot_colors: &*request.slot_colors,
        };
        let before = Before {
            piece: Cell::try_from(request.piece).ok(),
            falling_limit: usize::try_from(request.falling_limit).ok().filter(|&limit| limit <= request.rows),
            confirmed: (!request.confirmed.is_null()).then(|| grid(request.confirmed)),
            pending: pending.as_deref(),
            rise_references: (0..request.reference_count).map(|i| grid(request.references.add(i * size))).collect(),
        };
        let found = match screen::read(&request.image.image(), &layout, before, request.now) {
            Ok(Some(found)) => found,
            Ok(None) => return 0,
            Err(_) => return -1,
        };
        out.piece = found.falling.as_ref().map_or(-1, |f| f.piece.into());
        out.min_row = found.falling.as_ref().map_or(0, |f| f.min_row() as i32);
        out.hold = slot_code(found.hold);
        out.falling_limit = found.falling_limit as i32;
        out.raw_falling_limit = found.raw_falling_limit as i32;
        out.rise = found.rise as i32;
        for (i, &slot) in found.next.iter().enumerate() {
            *out.next.add(i) = slot_code(slot);
        }
        from_raw_parts_mut(out.board, size).copy_from_slice(&found.board.cells);
        from_raw_parts_mut(out.confirmed, size).copy_from_slice(&found.confirmed.cells);
        for (i, pending) in found.pending.into_iter().enumerate() {
            let (cell, since) = pending.unwrap_or((NO_PENDING, 0.0));
            (*out.pending.add(i), *out.pending_since.add(i)) = (cell, since);
        }
        1
    })
}

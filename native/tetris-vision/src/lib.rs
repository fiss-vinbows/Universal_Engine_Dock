//! テトリスの画面の読み取り。今は Python(uedock/games/tetris/vision/vision_native.py)から ctypes で呼ぶ。
//!
//! 計算の中身は board(盤面)と slot(HOLD・NEXT)にあり、Rust の部品からはそのまま呼べる。このファイルは DLL の口だけ。
//! 返り値は 0 以上 = 答え、-1 = 計算できなかった(呼ぶ側は Python 版で計算する)。

pub mod board;
pub mod image;
pub mod slot;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice::{from_raw_parts, from_raw_parts_mut};

use board::{Cell, PIECES};
use image::{Image, Patch, Rgb};
use slot::Slot;

/// 呼び方や答えの中身を変えたら上げる(vision_native.py の VERSION と同じ値)
const VERSION: u32 = 1;

const SLOT_EMPTY: i32 = 7;
const SLOT_UNREAD: i32 = 8;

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
        let templates: [Patch; PIECES] = std::array::from_fn(|i| {
            let t = (&(*templates))[i].image();
            t.patch(0, 0, t.height, t.width)
        });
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
    guard(|| unsafe {
        match slot::read(&(*image).image(), &*colors) {
            Slot::Piece(piece) => piece.into(),
            Slot::Empty => SLOT_EMPTY,
            Slot::Unread => SLOT_UNREAD,
        }
    })
}

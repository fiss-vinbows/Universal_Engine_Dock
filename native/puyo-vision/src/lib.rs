//! ぷよぷよの画面の読み取り。Python(uedock/games/puyo/vision/vision_native.py)から ctypes で呼ぶ。
//!
//! 盤面の画像は、1マス 32px・13行×6列の HSV(OpenCV の 8ビット)。マスの値は cell.rs のとおり。
//! 画面からの切り出し・色の変換・「全消し」の文字探しは、呼ぶ側が OpenCV で行う。
//! 返り値は 0 以上 = 答え、-1 = 計算できなかった(呼ぶ側は Python 版で計算する)。

pub mod board;
pub mod cell;
pub mod digits;
pub mod icons;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice::from_raw_parts;

use board::{Background, Image, Labels, Mask, PIXELS};
use cell::{Hsv, Shape};
use icons::{Icon, Template};

/// 呼び方や答えの中身を変えたら上げる(vision_native.py の VERSION と同じ値)
const VERSION: u32 = 1;

/// DLL の外へ panic を出さない(出すと UED ごと落ちる)
fn guard(run: impl FnOnce() -> i32) -> i32 {
    catch_unwind(AssertUnwindSafe(run)).unwrap_or(-1)
}

#[unsafe(no_mangle)]
pub extern "C" fn vision_version() -> u32 {
    VERSION
}

/// # Safety
/// image は盤面の画像、hidden は盤面の大きさのマスクか null、ほかは書き込める場所を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vision_board(
    image: *const Image, hidden: *const Mask, labels: *mut Labels, eyeless: *mut Labels, band_white: *mut [f64; board::COLS],
) -> i32 {
    guard(|| unsafe {
        *labels = board::read(&*image, hidden.as_ref(), &mut *eyeless, &mut *band_white);
        0
    })
}

/// # Safety
/// labels・look・known・still は書き込める場所、ほかは盤面の大きさの配列を指すこと。
/// look が null なら、覚えた見た目を使わない(known・still・before も見ない)。before は null でもよい。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vision_under_banner(
    labels: *mut Labels, image: *const Image, mask: *const Mask, ink: *const Mask, look: *mut [[i16; 3]; PIXELS], known: *mut Labels,
    still: *mut [i32; board::CELLS], before: *const [[i16; 3]; PIXELS],
) -> i32 {
    guard(|| unsafe {
        let background = look.as_mut().map(|look| Background { look, known: &mut *known, still: &mut *still, before: before.as_ref() });
        board::fix_under_banner(&mut *labels, &*image, &*mask, &*ink, background);
        0
    })
}

/// 縦に並んだ2個のぷよ。返り値は 上 + 下×8。
///
/// # Safety
/// image は width×height の HSV 画像を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vision_next(image: *const Hsv, width: usize, height: usize) -> i32 {
    guard(|| {
        let image = unsafe { from_raw_parts(image, width * height) };
        let (top, bottom) = image.split_at(height / 2 * width);
        let read = |cell: &[Hsv]| cell::classify_next(cell, &Shape::new(width, cell.len() / width)) as i32;
        read(top) + read(bottom) * 8
    })
}

/// 見本1つ。画像は 1辺 2*radius
#[repr(C)]
pub struct RawTemplate {
    image: *const [u8; 3],
    filled: *const [u8; 3],
    mask: *const u8,
    radius: u32,
    small: u8,
    block: u8,
}

/// 予告の帯のアイコン。返り値は見つけた数。
///
/// # Safety
/// bgr・hsv は 72×192 の画像、templates は見本 count 個、out は書き込めるアイコン 6 個ぶんを指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vision_icons(
    bgr: *const [u8; 3], hsv: *const Hsv, templates: *const RawTemplate, count: usize, out: *mut [Icon; icons::MAX_ICONS],
) -> i32 {
    guard(|| unsafe {
        let size = icons::BAND_W * icons::BAND_H;
        let templates: Vec<Template> = from_raw_parts(templates, count)
            .iter()
            .map(|t| {
                let n = (t.radius as usize * 2).pow(2);
                Template {
                    radius: t.radius as usize,
                    small: t.small != 0,
                    block: t.block != 0,
                    image: from_raw_parts(t.image, n),
                    filled: from_raw_parts(t.filled, n),
                    mask: from_raw_parts(t.mask, n),
                }
            })
            .collect();
        let found = icons::read(from_raw_parts(bgr, size), from_raw_parts(hsv, size), &templates);
        (&mut *out)[..found.len()].copy_from_slice(&found);
        found.len() as i32
    })
}

/// 点数欄の8マス。
///
/// # Safety
/// strip は 58×348 の白黒画像、samples は見本 count 個、out は書き込める 8 個ぶんを指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vision_digits(strip: *const u8, samples: *const u8, count: usize, out: *mut [i32; digits::CHARS]) -> i32 {
    guard(|| unsafe {
        *out = digits::read(from_raw_parts(strip, digits::STRIP_W * digits::STRIP_H), from_raw_parts(samples, count * digits::SAMPLE));
        0
    })
}

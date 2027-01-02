//! 画面の一部の撮影。今は Python(uedock/capture/dxgi_native.py)から ctypes で呼ぶ。
//!
//! 中身は duplication(DXGI Desktop Duplication)と pixels(画素の並べ替え)にあり、Rust の部品からはそのまま呼べる。
//! このファイルは DLL の口だけ。返り値は 0 = 取れた、それ以外 = Windows のエラー番号(HRESULT)。
//! 取れない時は、呼ぶ側が mss(GDI)で取る。同じ物を2つのスレッドから同時に使わないこと。

pub mod duplication;
pub mod pixels;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::null_mut;

use duplication::{Area, Grabber};
use windows::Win32::Foundation::{E_POINTER, E_UNEXPECTED};
use windows::core::Result;

/// 呼び方や答えの中身を変えたら上げる(dxgi_native.py の VERSION と同じ値)
const VERSION: u32 = 2;

/// DLL の外へ panic を出さない(出すと UED ごと落ちる)
fn guard(run: impl FnOnce() -> Result<()>) -> i32 {
    match catch_unwind(AssertUnwindSafe(run)) {
        Ok(Ok(())) => 0,
        // 成功の番号が付いた失敗(答えが空だった等)を、取れたことにしない
        Ok(Err(e)) if e.code().is_err() => e.code().0,
        _ => E_UNEXPECTED.0,
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn screen_capture_version() -> u32 {
    VERSION
}

/// 範囲を含むディスプレイを使い始め、handle に入れる。使い終わったら screen_capture_close に渡す。
///
/// # Safety
/// handle は書き込める場所を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn screen_capture_open(left: i32, top: i32, width: u32, height: u32, handle: *mut *mut Grabber) -> i32 {
    guard(|| {
        let handle = unsafe { handle.as_mut() }.ok_or(E_POINTER)?;
        *handle = null_mut();
        *handle = Box::into_raw(Box::new(Grabber::open(&Area { left, top, width, height })?));
        Ok(())
    })
}

/// 範囲を target(幅×高さ×3 バイト)へ書く。rgb が 0 なら B G R、それ以外なら R G B の順。
///
/// # Safety
/// handle は screen_capture_open で作ってまだ閉じていない物、target は幅×高さ×3 バイト書き込める場所を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn screen_capture_grab(
    handle: *mut Grabber, left: i32, top: i32, width: u32, height: u32, rgb: i32, target: *mut u8,
) -> i32 {
    guard(|| {
        let grabber = unsafe { handle.as_mut() }.ok_or(E_POINTER)?;
        if target.is_null() {
            return Err(E_POINTER.into());
        }
        let target = unsafe { std::slice::from_raw_parts_mut(target, width as usize * height as usize * 3) };
        grabber.grab(&Area { left, top, width, height }, rgb != 0, target)
    })
}

/// 新しい画面の絵が届いていれば受け取る(待たない)。数は screen_capture_frames で見る。
///
/// # Safety
/// handle は screen_capture_open で作ってまだ閉じていない物を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn screen_capture_update(handle: *mut Grabber) -> i32 {
    guard(|| unsafe { handle.as_mut() }.ok_or(E_POINTER)?.update())
}

/// これまでに届いた新しい画面の絵の数。
///
/// # Safety
/// handle は screen_capture_open で作ってまだ閉じていない物か null。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn screen_capture_frames(handle: *const Grabber) -> u64 {
    unsafe { handle.as_ref() }.map_or(0, Grabber::frames)
}

/// 使い終わる。null なら何もしない。
///
/// # Safety
/// handle は screen_capture_open で作ってまだ閉じていない物か null。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn screen_capture_close(handle: *mut Grabber) {
    if !handle.is_null() {
        guard(|| {
            drop(unsafe { Box::from_raw(handle) });
            Ok(())
        });
    }
}

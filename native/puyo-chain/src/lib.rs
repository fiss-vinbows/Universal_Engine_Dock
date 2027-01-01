//! ぷよぷよの連鎖の点数計算と、盤面・手番・連鎖の追跡。Python(uedock/games/puyo/engine/ の chain_native.py と
//! tracker_native.py)から ctypes で呼ぶ。
//!
//! 盤面は、上の行(13段目)から並べた 78 バイト。マスの値は sim.rs の説明のとおり。
//! 返り値は 1 = 答えあり(真)、0 = 答えなし(偽)、-1 = 計算できなかった(呼ぶ側は Python 版で計算する)。

pub mod grid;
pub mod infer;
pub mod sim;
pub mod state;
pub mod tracker;

use std::panic::catch_unwind;
use std::slice;

use grid::Pair;
use sim::{Board, CELLS, Chain};
use state::{Event, Snap, State};

/// 呼び方や答えの中身を変えたら上げる(chain_native.py の VERSION と同じ値)
const VERSION: u32 = 2;
/// 答えに入る段数の上限
const MAX_STEPS: usize = 64;

#[repr(C)]
pub struct Answer {
    score: i64,
    totals: [i64; MAX_STEPS],
    step_cleared: [u32; MAX_STEPS],
    steps: u32,
    cleared: u32,
    last: Board,
    /// 決め直した発火直前の盤面(chain_infer だけ)
    before: Board,
}

const FAILED: i32 = -1;

/// DLL の外へ panic を出さない(出すと UED ごと落ちる)
fn guard(run: impl FnOnce() -> i32 + std::panic::UnwindSafe) -> i32 {
    catch_unwind(run).unwrap_or(FAILED)
}

/// # Safety
/// items は len 個の値を指すこと(len が 0 なら null でもよい)。
unsafe fn list<'a, T>(items: *const T, len: usize) -> &'a [T] {
    if len == 0 { &[] } else { unsafe { slice::from_raw_parts(items, len) } }
}

/// # Safety
/// out は書き込める Answer を指すこと。
unsafe fn answer(out: *mut Answer, chain: &Chain, before: &Board) -> i32 {
    if chain.steps > MAX_STEPS {
        return FAILED;
    }
    let out = unsafe { &mut *out };
    (out.score, out.steps, out.cleared) = (chain.score, chain.steps as u32, chain.cleared);
    out.totals[..chain.steps].copy_from_slice(&chain.step_totals);
    out.step_cleared[..chain.steps].copy_from_slice(&chain.step_cleared);
    (out.last, out.before) = (chain.last, *before);
    1
}

#[unsafe(no_mangle)]
pub extern "C" fn chain_version() -> u32 {
    VERSION
}

#[unsafe(no_mangle)]
pub extern "C" fn chain_simultaneous_colors(steps: i64, score: i64) -> i32 {
    guard(|| sim::simultaneous_colors(steps, score) as i32)
}

/// # Safety
/// cells は盤面1つ、out は書き込める Answer を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn chain_simulate(cells: *const Board, first_step: u32, out: *mut Answer) -> i32 {
    guard(|| unsafe { answer(out, &sim::simulate(&*cells, first_step as usize), &[0; CELLS]) })
}

/// # Safety
/// before は盤面1つ、seen は盤面 seen_len 個、totals は値 totals_len 個、out は書き込める Answer を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn chain_infer(
    before: *const Board, seen: *const Board, seen_len: usize, totals: *const i64, totals_len: usize, out: *mut Answer,
) -> i32 {
    guard(|| unsafe {
        match infer::infer(&*before, list(seen, seen_len), list(totals, totals_len)) {
            Some((chain, board)) => answer(out, &chain, &board),
            None => 0,
        }
    })
}

/// # Safety
/// seen は盤面 seen_len 個、totals は値 totals_len 個、out は書き込める Answer を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn chain_resume(
    seen: *const Board, seen_len: usize, totals: *const i64, totals_len: usize, out: *mut Answer,
) -> i32 {
    guard(|| unsafe {
        match infer::resume(list(seen, seen_len), list(totals, totals_len)) {
            Some(chain) => answer(out, &chain, &[0; CELLS]),
            None => 0,
        }
    })
}

/// # Safety
/// before は盤面1つ、seen は盤面 seen_len 個を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn chain_hidden_row_settled(before: *const Board, seen: *const Board, seen_len: usize, known: u32) -> i32 {
    guard(|| unsafe { infer::hidden_row_settled(&*before, list(seen, seen_len), known).into() })
}

// ---- 追跡(tracker.rs) ----

/// 状態の写しで run を行い、うまくいった時だけ状態に戻す。途中で止まった時は、呼ぶ前の状態が残る。
///
/// # Safety
/// state は tracker_begin で始めた State、out は書き込める size バイトを指すこと。
unsafe fn track(state: *mut State, out: *mut u8, size: usize, run: impl FnOnce(&mut State) -> Vec<Event> + std::panic::UnwindSafe) -> i32 {
    guard(|| unsafe {
        let mut work = *state;
        let text: String = run(&mut work).iter().map(|e| format!("{}\x1f{}\x1e", e.kind, e.detail)).collect();
        if text.len() > size {
            return FAILED;
        }
        slice::from_raw_parts_mut(out, text.len()).copy_from_slice(text.as_bytes());
        *state = work;
        text.len() as i32
    })
}

/// State と Snap の大きさ。Python 側の表とずれた DLL を使わないため
#[unsafe(no_mangle)]
pub extern "C" fn tracker_sizes() -> u64 {
    ((size_of::<State>() as u64) << 32) | size_of::<Snap>() as u64
}

/// # Safety
/// state は 0 で埋めた State を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tracker_begin(state: *mut State) {
    unsafe { (*state).begin() }
}

/// 1フレーム進める。出来事を「種類 0x1f 説明 0x1e」の並びで out に書き、その長さを返す。
///
/// # Safety
/// track と同じ。snap は Snap を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tracker_update(state: *mut State, snap: *const Snap, out: *mut u8, size: usize) -> i32 {
    unsafe { track(state, out, size, |s| s.update(&*snap)) }
}

/// # Safety
/// tracker_update と同じ。pair は組ぷよ1つを指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tracker_catch_up(state: *mut State, snap: *const Snap, turn: i32, pair: *const Pair, out: *mut u8, size: usize) -> i32 {
    unsafe { track(state, out, size, |s| s.catch_up(&*snap, turn, *pair)) }
}

/// 再現を置き換えたら 1。
///
/// # Safety
/// state は State、totals は値 len 個を指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tracker_refine(state: *mut State, totals: *const i64, len: usize) -> i32 {
    guard(|| unsafe {
        let mut work = *state;
        let changed = work.refine_chain(list(totals, len));
        *state = work;
        changed.into()
    })
}

/// # Safety
/// state は State、board は盤面1つ、out は書き込める盤面1つを指すこと。
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tracker_with_invisible(state: *const State, board: *const Board, out: *mut Board) -> i32 {
    guard(|| unsafe {
        *out = (*state).with_invisible(&*board);
        1
    })
}

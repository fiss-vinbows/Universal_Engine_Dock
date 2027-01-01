//! 追跡の状態。Python(uedock/games/puyo/engine/tracker_native.py)と同じメモリを見る。
//!
//! 項目の順・型は tracker_native.py の表とそろえる。意味は tracker.py の PlayerTracker の同じ名前の項目のとおり。

use crate::grid::{Marks, Pair};
use crate::sim::{Board, CELLS, COLS, Chain, EMPTY};

/// 値か、無し
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Opt<T> {
    some: bool,
    value: T,
}

impl<T: Copy + PartialEq> Opt<T> {
    pub fn get(&self) -> Option<T> {
        self.some.then_some(self.value)
    }

    pub fn set(&mut self, value: T) {
        (self.some, self.value) = (true, value);
    }

    pub fn clear(&mut self) {
        self.some = false;
    }

    pub fn put(&mut self, value: Option<T>) {
        match value {
            Some(value) => self.set(value),
            None => self.clear(),
        }
    }

    pub fn is_none(&self) -> bool {
        !self.some
    }

    pub fn is(&self, value: &T) -> bool {
        self.some && self.value == *value
    }
}

/// N 個までの並び。あふれたら古いものから捨てる
#[repr(C)]
#[derive(Clone, Copy)]
pub struct List<T, const N: usize> {
    len: u32,
    items: [T; N],
}

impl<T: Copy, const N: usize> List<T, N> {
    pub fn all(&self) -> &[T] {
        &self.items[..self.len as usize]
    }

    pub fn all_mut(&mut self) -> &mut [T] {
        &mut self.items[..self.len as usize]
    }

    pub fn push(&mut self, item: T) {
        if self.len as usize == N {
            self.remove(0);
        }
        self.items[self.len as usize] = item;
        self.len += 1;
    }

    pub fn remove(&mut self, index: usize) {
        self.items.copy_within(index + 1..self.len as usize, index);
        self.len -= 1;
    }

    pub fn clear(&mut self) {
        self.len = 0;
    }
}

/// 短い文字列(UTF-8)
pub type Text = List<u8, 96>;

impl Text {
    pub fn write(&mut self, text: &str) {
        self.clear();
        text.bytes().for_each(|b| self.push(b));
    }

    pub fn read(&self) -> &str {
        std::str::from_utf8(self.all()).unwrap_or("")
    }
}

const MAX_STEPS: usize = 64;

/// 再現した連鎖
#[repr(C)]
#[derive(Clone, Copy, PartialEq)]
pub struct Replay {
    pub steps: i32,
    pub score: i64,
    pub cleared: i32,
    pub last: Board,
    step_cleared: [i32; MAX_STEPS],
    step_totals: [i64; MAX_STEPS],
}

impl Replay {
    pub fn step_cleared(&self) -> &[i32] {
        &self.step_cleared[..self.steps as usize]
    }

    pub fn step_totals(&self) -> &[i64] {
        &self.step_totals[..self.steps as usize]
    }
}

impl From<Chain> for Replay {
    fn from(chain: Chain) -> Self {
        let (mut step_cleared, mut step_totals) = ([0; MAX_STEPS], [0; MAX_STEPS]);
        for (to, &from) in step_cleared.iter_mut().zip(&chain.step_cleared) {
            *to = from as i32;
        }
        step_totals[..chain.steps].copy_from_slice(&chain.step_totals);
        Self { steps: chain.steps as i32, score: chain.score, cleared: chain.cleared as i32, last: chain.last, step_cleared, step_totals }
    }
}

macro_rules! records {
    ($($(#[$doc:meta])* $name:ident { $($field:ident: $kind:ty),+ $(,)? })+) => {
        $($(#[$doc])* #[repr(C)] #[derive(Clone, Copy, PartialEq)] pub struct $name { $(pub $field: $kind),+ })+
    };
}

records! {
    /// 連鎖の点数の合計と、読んだ時刻
    Total { score: i64, t: f64 }
    /// 逆算で置き換える前の再現と、発火直前の盤面
    First { chain: Replay, before: Board }
    /// 盤面と、続いたフレーム数
    Held { board: Board, frames: i32 }
    PendingSeen { value: i32, t: f64 }
    NextSeen { first: Pair, second: Pair, frames: i32 }
    BoardAt { board: Board, t: f64 }
    /// 置いた組ぷよが入った盤面・見た時刻・次の組ぷよが見えたフレーム数
    PairWait { board: Board, t: f64, seen: i32 }
    ColorHeld { color: u8, frames: i32 }
    ColorSince { color: u8, t: f64 }
    InitialSeen { colors: Pair, row: i32, col: i32, t: f64 }
    LossSeen { board: Board, frames: i32, t: f64 }
    Placed { row: i32, col: i32, color: u8 }
    Recent { t: f64, board: Board, count: i32 }
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StartHint {
    pub current: Opt<Pair>,
    pub next1: Opt<Pair>,
    pub next2: Opt<Pair>,
}

/// 確定した手の置き場所
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Hint {
    pub pair: Pair,
    pub cells: List<Placed, 4>,
}

/// まだ取り込んでいない13段目のぷよと、その相方
#[repr(C)]
#[derive(Clone, Copy)]
pub struct HiddenPuyo {
    pub col: i32,
    pub color: u8,
    pub mate: Opt<Placed>,
}

impl<T: Copy> Opt<T> {
    pub fn copied(&self) -> Option<T> {
        self.some.then_some(self.value)
    }
}

/// 1フレームぶんの認識結果
#[repr(C)]
pub struct Snap {
    pub t: f64,
    pub cells: Board,
    pub next1: Pair,
    pub next2: Pair,
    pub pending_garbage: i32,
    /// 色だが白い目が無いマス
    pub eyeless: Marks,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct State {
    pub settled: Board,
    pub current_pair: Opt<Pair>,
    pub next1: Opt<Pair>,
    pub next2: Opt<Pair>,
    pub turn: i32,
    pub rival: bool,
    pub chain_scored_t: f64,
    pub chain_active: bool,
    pub all_clear: bool,
    pub chain_steps: i32,
    pub chain_dropped: i32,
    pub chain_bonus: bool,
    pub chain_before: Opt<Board>,
    pub chain_step_drops: List<i32, 64>,
    pub chain_observed: Opt<Board>,
    pub chain_expected: Opt<Replay>,
    pub chain_seen: List<Board, 128>,
    pub chain_seen_prev: Opt<Board>,
    pub chain_total: Opt<Total>,
    pub chain_first: Opt<First>,
    pub refined_with: [i32; 2],
    pub chain_started_t: f64,
    pub chain_score: i64,
    pub chain_last_change_t: f64,
    pub pending_garbage: i32,
    pub settling: bool,
    pub observed: Opt<Board>,
    pub observed_since: f64,
    pub observed_candidate: Opt<Held>,
    pub settled_count: i32,
    pub raised_baseline_poppable: Opt<bool>,
    pub garbage_only_loss_since: Opt<f64>,
    pub last_chain_step_t: f64,
    pub pending_candidate: Opt<PendingSeen>,
    pub next_candidate: Opt<NextSeen>,
    pub expected: Opt<Board>,
    pub next_mismatch_frames: i32,
    pub hidden: [u8; COLS],
    pub incoming_garbage: i32,
    pub incoming_garbage_t: f64,
    pub chain_pending_drop: i32,
    pub chain_pending_drop_t: f64,
    pub settling_since: f64,
    pub last_unknown: bool,
    pub observed_count: i32,
    pub last_garbage_wait: Text,
    pub observed_cells: Opt<Board>,
    pub observed_cells_eyed: Opt<Board>,
    /// 浮いているぷよだけの盤面
    pub floating_now: Board,
    /// 直近の生の認識結果(出現位置を除く)
    pub last_raw: Opt<Board>,
    pub last_poppable: bool,
    pub last_take_in_t: f64,
    pub last_take_in_reason: Text,
    pub poppable_since: Opt<f64>,
    pub last_placed_pair: Opt<Pair>,
    pub next_unknown_since: Opt<f64>,
    pub covered_since: Opt<f64>,
    pub all_clear_pending: bool,
    pub placed_candidate: Opt<BoardAt>,
    pub placed_by_board: bool,
    pub covered_skips: i32,
    pub same_pair_wait: Opt<PairWait>,
    pub same_pair_prev_placed: Opt<Board>,
    pub after_chain_evidence: i32,
    pub spawned_in_chain: bool,
    pub spawned_in_chain_t: f64,
    pub spawn_wait_since: Opt<f64>,
    pub spawn_wait_frames: i32,
    pub spawn_wait_logged: i32,
    pub initial_pair_pending: bool,
    pub prestart_first: Opt<Pair>,
    pub prestart_shifted: bool,
    pub start_confirmed: bool,
    pub prestart_swap_t: Opt<f64>,
    pub prestart_swap_seen_t: Opt<f64>,
    pub next_candidate_t: Opt<f64>,
    pub start_hint: Opt<StartHint>,
    pub start_axis_candidate: Opt<ColorHeld>,
    pub spawn_color_since: Opt<ColorSince>,
    pub initial_candidate: Opt<InitialSeen>,
    pub initial_spawn_t: Opt<f64>,
    pub loss_candidate: Opt<LossSeen>,
    pub await_spawn_after_chain: bool,
    pub trigger_candidate: Opt<BoardAt>,
    pub placement_hint: Opt<Hint>,
    /// placement_hint の13段目を、もう pending_hidden に移した
    pub hint_noted: bool,
    pub pending_hidden: List<HiddenPuyo, 32>,
    pub placement_taught: bool,
    /// 教わった手で13段目に入った色。EMPTY は無し
    pub taught_hidden: [u8; COLS],
    pub taught_board: Opt<Board>,
    pub carry: i64,
    pub target_point: i64,
    pub chain_before_source: Text,
    pub recent_boards: List<Recent, 21>,
}

/// 追跡の出来事。時刻は、どれも受け取ったフレームの時刻
pub struct Event {
    pub kind: &'static str,
    pub detail: String,
}

pub const NO_PUYOS: Board = [EMPTY; CELLS];

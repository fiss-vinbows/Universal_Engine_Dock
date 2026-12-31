//! 6-3積みと中あけ積みの、評価で選ぶ1手。uedock/games/tetris/education/ の six_three.py・ren_stack.py と同じ規則・同じ順番。

use std::collections::HashSet;

use crate::board::{Board, COLS, HIDDEN, ROWS, lock, placements};
use crate::search::Step;

const FULL: u16 = (1 << COLS) - 1;

type Hold = Option<u8>;

/// (置くミノ, HOLD したか, 次の HOLD, 残りの NEXT)の選択肢。
fn options(current: u8, hold: Hold, nexts: &[u8], can_hold: bool) -> impl Iterator<Item = (u8, bool, Hold, &[u8])> {
    let swap = match hold {
        _ if !can_hold => None,
        Some(held) => (held != current).then_some((held, true, Some(current), nexts)),
        None => nexts.split_first().map(|(&next, rest)| (next, true, Some(current), rest)),
    };
    std::iter::once((current, false, hold, nexts)).chain(swap)
}

fn heights(board: &Board) -> [i32; COLS] {
    std::array::from_fn(|c| board.iter().position(|row| row >> c & 1 != 0).map_or(0, |r| (ROWS - r) as i32))
}

/// 穴(上が埋まった空きマス)の数。
fn holes(board: &Board) -> i32 {
    let mut above = 0;
    let mut count = 0;
    for row in board {
        count += (above & !row).count_ones();
        above |= row;
    }
    count as i32
}

fn bumps(heights: &[i32]) -> i32 {
    heights.windows(2).map(|w| (w[0] - w[1]).abs()).sum()
}

mod six_three {
    use super::*;

    const WELL_COL: usize = 6;

    pub fn evaluate(board: &Board) -> i32 {
        let h = heights(board);
        let stack: Vec<i32> = (0..COLS).filter(|&c| c != WELL_COL).map(|c| h[c]).collect();
        let ready = board.iter().filter(|&&row| row == FULL & !(1 << WELL_COL)).count() as i32;
        let blocked = if h[WELL_COL] > 0 { 1000 } else { 0 };
        8 * ready.min(4) - blocked - 60 * holes(board) - 5 * bumps(&stack) - 3 * stack.iter().max().unwrap_or(&0)
    }

    pub fn clear_score(cleared: u32) -> i32 {
        if cleared == 4 { 300 } else { -40 * cleared as i32 }
    }
}

/// 6-3積み: 2手先まで読んで最も評価の高い1手目と、その評価。
pub fn best_six_three(board: &Board, current: u8, hold: Hold, nexts: &[u8], can_hold: bool) -> Option<(Step, i32)> {
    use six_three::{clear_score, evaluate};
    let mut best: Option<(Step, i32)> = None;
    let (mut firsts, mut seconds) = (Vec::new(), Vec::new());
    for (piece, use_hold, held, rest) in options(current, hold, nexts, can_hold) {
        placements(board, piece, HIDDEN, &mut firsts);
        for &cells in &firsts {
            let (after, cleared) = lock(board, cells);
            let mut second: Option<i32> = None;
            if let Some((&next, rest)) = rest.split_first() {
                for (piece2, ..) in options(next, held, rest, true) {
                    placements(&after, piece2, HIDDEN, &mut seconds);
                    for &cells2 in &seconds {
                        let (last, cleared2) = lock(&after, cells2);
                        second = second.max(Some(clear_score(cleared2) + evaluate(&last)));
                    }
                }
            }
            let total = clear_score(cleared) + second.unwrap_or_else(|| evaluate(&after));
            if best.as_ref().is_none_or(|b| total > b.1) {
                best = Some((Step { piece, cells, use_hold }, total));
            }
        }
    }
    best
}

const WELL: u16 = 0b0001111000; // 中央4列
const SEED_CELLS: i32 = 3;
const BURN: i32 = 150;
const BEAM_WIDTH: usize = 4;

fn well_cells(board: &Board) -> i32 {
    board.iter().map(|row| (row & WELL).count_ones() as i32).sum()
}

fn evaluate_ren(board: &Board) -> i32 {
    let h = heights(board);
    let mut score = -1000 * (well_cells(board) - SEED_CELLS).max(0) - 300 * holes(board);
    for side in [&h[0..3], &h[7..10]] {
        score -= 12 * bumps(side);
        for (i, &height) in side.iter().enumerate() {
            let left = i.checked_sub(1).map(|j| side[j]);
            let lowest = left.into_iter().chain(side.get(i + 1).copied()).min().unwrap_or(height);
            if lowest - height >= 2 {
                score -= 40 * (lowest - height);
            }
        }
    }
    score += 10 * board.iter().filter(|&&row| row | WELL == FULL).count() as i32;
    let top = |side: &[i32]| side.iter().copied().max().unwrap_or(0);
    score - 4 * (top(&h[0..3]) - top(&h[7..10])).abs()
}

struct State<'a> {
    score: i32,
    board: Board,
    hold: Hold,
    rest: &'a [u8],
    first: Step,
    burn: i32,
}

/// 評価の高い順に BEAM_WIDTH 個(同じ盤面・HOLD は1つ)。
fn prune(mut states: Vec<State>) -> Vec<State> {
    states.sort_by_key(|s| -s.score);
    let mut seen = HashSet::new();
    states.retain(|s| seen.len() < BEAM_WIDTH && seen.insert((s.board, s.hold)));
    states
}

/// 中あけ積み: 見えているミノを使い切るまで先を読み、最も評価の高い1手目と、その評価。
pub fn best_ren_stack(board: &Board, current: u8, hold: Hold, nexts: &[u8], can_hold: bool) -> Option<(Step, i32)> {
    let seeded = well_cells(board) >= SEED_CELLS;
    let mut spots = Vec::new();
    let mut moves = |b: &Board, piece: u8, burn: i32, visit: &mut dyn FnMut(u32, Board, i32)| {
        placements(b, piece, HIDDEN, &mut spots);
        for &cells in &spots {
            let in_well = crate::board::cells_of(cells).iter().any(|&(_, c)| WELL >> c & 1 != 0);
            if !(seeded && in_well) {
                let (after, cleared) = lock(b, cells);
                visit(cells, after, burn - BURN * cleared as i32);
            }
        }
    };
    let mut next = Vec::new();
    for (piece, use_hold, hold, rest) in options(current, hold, nexts, can_hold) {
        moves(board, piece, 0, &mut |cells, board, burn| {
            let first = Step { piece, cells, use_hold };
            next.push(State { score: burn + evaluate_ren(&board), board, hold, rest, first, burn });
        });
    }
    let mut beam = Vec::new();
    while !next.is_empty() {
        beam = prune(std::mem::take(&mut next));
        for state in &beam {
            let Some((&current, rest)) = state.rest.split_first() else { continue };
            for (piece, _, hold, rest) in options(current, state.hold, rest, true) {
                moves(&state.board, piece, state.burn, &mut |_, board, burn| {
                    next.push(State { score: burn + evaluate_ren(&board), board, hold, rest, first: state.first, burn });
                });
            }
        }
    }
    beam.first().map(|s| (s.first, s.score))
}

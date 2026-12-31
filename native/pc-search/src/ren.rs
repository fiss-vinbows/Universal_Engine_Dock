//! 毎手ラインを消して REN を続ける手順の探索。uedock/games/tetris/education/ren_search.py の find_ren_plan と同じ規則・同じ順番。

use std::collections::HashMap;

use crate::board::{Board, COLS, HIDDEN, ROWS, lock, placements};
use crate::pieces::{O, SHAPES};
use crate::search::Step;

const FULL: u16 = (1 << COLS) - 1;
const WELL: u16 = 0b0001111000; // 中央4列(3〜6列目)
const NONE: u8 = 7; // HOLD が空
const UNKNOWN: u8 = 8; // 見えている範囲の次に来るミノ(種類は分からない)

/// 比べる順: 続く手数、次に続けられる種類の数、積み上がりの低さ
type Score = (u8, u8, i8);

#[derive(Clone, Copy)]
struct Node {
    score: Score,
    step: Option<(Step, Board, u8, u8)>, // 最善の手と、その後の局面(盤面・何個目か・HOLD)
}

struct Search<'a> {
    sequence: &'a [u8],
    memo: HashMap<(Board, u8, u8), Node>,
}

/// 真上から落としてラインを消せる位置があるか。
fn can_clear(board: &Board, piece: u8) -> bool {
    let orients = if piece == O { 1 } else { 4 };
    for shape in &SHAPES[piece as usize][..orients] {
        let min_row = shape.iter().map(|s| s.0).min().unwrap_or(0) as i32;
        let min_col = shape.iter().map(|s| s.1).min().unwrap_or(0) as i32;
        let max_col = shape.iter().map(|s| s.1).max().unwrap_or(0) as i32;
        for col in -min_col..COLS as i32 - max_col {
            let mut masks = [0u16; 4]; // 箱の行ごとのマス
            for &(r, c) in shape {
                masks[r as usize] |= 1 << (col + c as i32);
            }
            let fits = |row: i32| {
                masks.iter().enumerate().all(|(i, &m)| {
                    m == 0 || board.get((row + i as i32) as usize).is_some_and(|b| b & m == 0)
                })
            };
            let mut row = HIDDEN as i32 - min_row;
            if !fits(row) {
                continue;
            }
            while fits(row + 1) {
                row += 1;
            }
            if masks.iter().enumerate().any(|(i, &m)| m != 0 && board[(row + i as i32) as usize] | m == FULL) {
                return true;
            }
        }
    }
    false
}

fn stop_score(board: &Board, held: u8) -> Score {
    let kinds = if held < NONE && can_clear(board, held) {
        7
    } else {
        (0..7).filter(|&p| can_clear(board, p)).count() as u8
    };
    let top = board.iter().position(|r| r & WELL != 0).map_or(0, |r| ROWS - r);
    (0, kinds, -(top as i8))
}

impl Search<'_> {
    fn best(&mut self, board: &Board, index: u8, held: u8, no_hold: bool) -> Node {
        let key = (*board, index, held);
        if let Some(node) = self.memo.get(&key) {
            return *node;
        }
        let i = index as usize;
        let current = self.sequence.get(i).copied();
        let mut options = [None; 2];
        if let Some(piece) = current {
            options[0] = Some((piece, false, index + 1, held));
        }
        if !no_hold {
            if held < NONE && i <= self.sequence.len() {
                if current != Some(held) {
                    options[1] = Some((held, true, index + 1, current.unwrap_or(UNKNOWN)));
                }
            } else if held == NONE && i + 1 < self.sequence.len() {
                options[1] = Some((self.sequence[i + 1], true, index + 2, self.sequence[i]));
            }
        }
        let mut result: Option<Node> = None;
        let mut spots = Vec::new();
        for (piece, use_hold, next_index, next_held) in options.into_iter().flatten() {
            placements(board, piece, HIDDEN, &mut spots);
            for &cells in &spots {
                let (next, cleared) = lock(board, cells);
                if cleared == 0 {
                    continue;
                }
                let (length, kinds, low) = self.best(&next, next_index, next_held, false).score;
                let score = (length + 1, kinds, low);
                if result.is_none_or(|r| score > r.score) {
                    result = Some(Node { score, step: Some((Step { piece, cells, use_hold }, next, next_index, next_held)) });
                }
            }
        }
        // 1手でも続くなら、止まった時の評価は使われない
        let node = result.unwrap_or_else(|| Node { score: stop_score(board, held), step: None });
        self.memo.insert(key, node);
        node
    }
}

/// REN が最も長く続く手順(続かなければ空)。
pub fn find(board: &Board, sequence: &[u8], hold: Option<u8>, can_hold: bool) -> Vec<Step> {
    let mut search = Search { sequence, memo: HashMap::new() };
    let mut node = search.best(board, 0, hold.unwrap_or(NONE), !can_hold);
    let mut steps = Vec::new();
    while let Some((step, next, index, held)) = node.step {
        steps.push(step);
        node = search.memo[&(next, index, held)];
    }
    steps
}

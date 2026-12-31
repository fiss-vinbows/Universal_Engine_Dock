//! ソフトドロップの区間が最も少ない操作手順。uedock/games/tetris/engine/srs_reach.py の find_path_min_soft と同じ順番で探す。

use std::cmp::Reverse;
use std::collections::BinaryHeap;

use crate::board::{Board, COLS, Cells, ROWS};
use crate::pieces::{I, KICKS_I, KICKS_JLSTZ, O, SHAPES};

const OPS: &[u8; 5] = b"LRZXD"; // 左・右・左回転・右回転・ソフトドロップ(試す順)
const DOWN: usize = 4;
const SPAWN_COL: i32 = 3;

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Node {
    orient: u8,
    row: i8,
    col: i8,
    rotated: bool, // 直前の操作が回転か
    soft: bool,    // 直前の操作がソフトドロップか
}

const ROW_SPAN: usize = ROWS + 4; // 箱は盤面の外へ少しはみ出せる
const COL_SPAN: usize = COLS + 4;

impl Node {
    fn index(self) -> usize {
        let place = (self.orient as usize * ROW_SPAN + (self.row + 3) as usize) * COL_SPAN + (self.col + 3) as usize;
        place * 4 + self.rotated as usize * 2 + self.soft as usize
    }
}

fn fits(board: &Board, piece: u8, orient: u8, row: i8, col: i8) -> bool {
    SHAPES[piece as usize][orient as usize].iter().all(|&(dr, dc)| {
        let (r, c) = (row + dr, col + dc);
        (0..ROWS as i8).contains(&r) && (0..COLS as i8).contains(&c) && board[r as usize] >> c & 1 == 0
    })
}

fn cells_at(piece: u8, orient: u8, row: i8, col: i8) -> Cells {
    SHAPES[piece as usize][orient as usize]
        .iter()
        .fold(0, |key, &(dr, dc)| key << 8 | ((row + dr) as u32 * COLS as u32 + (col + dc) as u32))
}

fn step(board: &Board, piece: u8, node: Node, op: usize) -> Option<Node> {
    let Node { orient, row, col, .. } = node;
    let shifted = |dr: i8, dc: i8| {
        fits(board, piece, orient, row + dr, col + dc)
            .then_some(Node { orient, row: row + dr, col: col + dc, rotated: false, soft: op == DOWN })
    };
    match op {
        0 => shifted(0, -1),
        1 => shifted(0, 1),
        DOWN => shifted(1, 0),
        _ if piece == O => Some(Node { rotated: true, soft: false, ..node }), // O は回しても動かない
        _ => {
            let right = op == 3;
            let new = (orient + if right { 1 } else { 3 }) % 4;
            let kicks = if piece == I { &KICKS_I } else { &KICKS_JLSTZ };
            kicks[orient as usize][right as usize]
                .iter()
                .map(|&(dx, dy)| Node { orient: new, row: row - dy, col: col + dx, rotated: true, soft: false })
                .find(|n| fits(board, piece, n.orient, n.row, n.col))
        }
    }
}

/// 操作の並び(OPS の文字)と、ソフトドロップの区間の数。届かなければ None。
pub fn find(board: &Board, piece: u8, goal: Cells, spin_entry: bool) -> Option<(String, u16)> {
    let start = Node { orient: 0, row: 0, col: SPAWN_COL as i8, rotated: false, soft: false };
    if !fits(board, piece, 0, start.row, start.col) {
        return None;
    }
    let size = 4 * ROW_SPAN * COL_SPAN * 4;
    let mut best = vec![(u16::MAX, u16::MAX); size];
    let mut prev: Vec<Option<(Node, u8)>> = vec![None; size];
    best[start.index()] = (0, 0);
    let mut order = 0u32;
    let mut heap = BinaryHeap::from([Reverse((0u16, 0u16, order, start))]);
    while let Some(Reverse((sections, ops, _, node))) = heap.pop() {
        if best[node.index()] != (sections, ops) {
            continue; // もっと良い経路で到達済み
        }
        let mut row = node.row;
        while fits(board, piece, node.orient, row + 1, node.col) {
            row += 1;
        }
        let entered = !spin_entry || node.rotated && row == node.row;
        if entered && cells_at(piece, node.orient, row, node.col) == goal {
            let mut path = Vec::new();
            let mut at = node;
            while let Some((from, op)) = prev[at.index()] {
                path.push(op as char);
                at = from;
            }
            return Some((path.into_iter().rev().collect(), sections));
        }
        for (op, &name) in OPS.iter().enumerate() {
            let Some(next) = step(board, piece, node, op) else { continue };
            let cost = (sections + (next.soft && !node.soft) as u16, ops + 1);
            if cost < best[next.index()] {
                best[next.index()] = cost;
                prev[next.index()] = Some((node, name));
                order += 1;
                heap.push(Reverse((cost.0, cost.1, order, next)));
            }
        }
    }
    None
}

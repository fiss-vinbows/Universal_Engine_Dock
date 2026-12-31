//! 盤面(22行 × 10列)と、出現位置から届く置き場所。行ごとのビットでまとめて計算する。

use crate::pieces::{I, KICKS_I, KICKS_JLSTZ, O, SHAPES};

pub const ROWS: usize = 22;
pub const HIDDEN: usize = 2;
pub const COLS: usize = 10;
const FULL: u16 = (1 << COLS) - 1;
const PAD: i32 = 3; // 箱の左端が盤面の左へはみ出す分
const TOP: i32 = 2; // 箱の上端が盤面の上へはみ出す分
const SPAN: usize = ROWS + TOP as usize + 1;

pub type Board = [u16; ROWS];

/// 置いた4マス。小さい順の「行×10+列」を上の桁から並べた数(大小の順が、Python の座標の組の順と同じ)。
pub type Cells = u32;

pub fn cells_of(key: Cells) -> [(usize, usize); 4] {
    key.to_be_bytes().map(|b| (b as usize / COLS, b as usize % COLS))
}

/// 置いて、そろった行を消した盤面と、消えた行数。
pub fn lock(board: &Board, cells: Cells) -> (Board, u32) {
    let mut out = *board;
    for (r, c) in cells_of(cells) {
        out[r] |= 1 << c;
    }
    let mut write = ROWS;
    for read in (0..ROWS).rev() {
        if out[read] != FULL {
            write -= 1;
            out[write] = out[read];
        }
    }
    out[..write].fill(0);
    (out, write as u32)
}

fn shift(mask: u32, by: i32) -> u32 {
    if by >= 0 { mask << by } else { mask >> -by }
}

/// 向き・行ごとの、箱の左端の列(ビット = 列 + PAD。行は + TOP)。
type Boxes = [[u32; SPAN + 1]; 4];

/// 固定できる置き場所のうち、top の行より上へはみ出さない物を、小さい順に out へ入れる。
pub fn placements(board: &Board, piece: u8, top: usize, out: &mut Vec<Cells>) {
    collect(&landings(board, piece).0, piece, top, out);
}

/// 固定できる置き場所のうち、最後の操作が回転で収まる物(T スピンの入れ方)を、小さい順に out へ入れる。
pub fn spin_placements(board: &Board, piece: u8, out: &mut Vec<Cells>) {
    collect(&landings(board, piece).1, piece, 0, out);
}

/// 出現位置から届いて接地する所と、そのうち最後の操作が回転で収まる所。
#[inline(always)]
fn landings(board: &Board, piece: u8) -> (Boxes, Boxes) {
    let mut spins = [[0u32; SPAN + 1]; 4];
    let shapes = &SHAPES[piece as usize];
    let orients = if piece == O { 1 } else { 4 };
    // fit[向き][行 + TOP]: 箱の左端を置ける列(ビット = 列 + PAD)
    let mut fit = [[0u32; SPAN + 1]; 4];
    for (o, shape) in shapes.iter().enumerate().take(orients) {
        for (i, mask) in fit[o].iter_mut().enumerate().take(SPAN) {
            let row = i as i32 - TOP;
            *mask = shape.iter().fold(u32::MAX, |m, &(dr, dc)| {
                let r = row + dr as i32;
                if !(0..ROWS as i32).contains(&r) {
                    return 0;
                }
                m & (((!board[r as usize] & FULL) as u32) << PAD >> dc)
            });
        }
    }
    let spawn = 1u32 << (3 + PAD);
    if fit[0][TOP as usize] & spawn == 0 {
        return (spins, spins);
    }
    let mut reach = [[0u32; SPAN + 1]; 4];
    let mut dirty = [0u32; 4]; // 調べ直す行(向きごと)
    // 積みより上の空いた所は全部届くので、積みのすぐ上から始める
    let stack = board.iter().position(|&r| r != 0).unwrap_or(ROWS);
    if stack >= 6 {
        let i = stack - 4 + TOP as usize;
        for o in 0..orients {
            reach[o][i] = fit[o][i];
            dirty[o] |= 1 << i;
        }
    } else {
        reach[0][TOP as usize] = spawn;
        dirty[0] |= 1 << TOP;
    }
    let kicks = if piece == I { &KICKS_I } else { &KICKS_JLSTZ };
    while let Some(o) = (0..orients).find(|&o| dirty[o] != 0) {
        let i = dirty[o].trailing_zeros() as usize;
        dirty[o] &= dirty[o] - 1;
        let mut m = reach[o][i];
        loop {
            let wide = (m | m << 1 | m >> 1) & fit[o][i];
            if wide == m {
                break;
            }
            m = wide;
        }
        reach[o][i] = m;
        let down = m & fit[o][i + 1];
        if down & !reach[o][i + 1] != 0 {
            reach[o][i + 1] |= down;
            dirty[o] |= 1 << (i + 1);
        }
        if piece == O {
            continue;
        }
        for (dir, step) in [(0, 3), (1, 1)] {
            let new = (o + step) % 4;
            let mut rest = m;
            for &(dx, dy) in &kicks[o][dir] {
                let j = i as i32 - dy as i32;
                if !(0..SPAN as i32).contains(&j) {
                    continue;
                }
                let j = j as usize;
                let moved = shift(rest, dx as i32) & fit[new][j];
                rest &= !shift(moved, -(dx as i32));
                spins[new][j] |= moved & !fit[new][j + 1];
                if moved & !reach[new][j] != 0 {
                    reach[new][j] |= moved;
                    dirty[new] |= 1 << j;
                }
                if rest == 0 {
                    break;
                }
            }
        }
    }
    for o in 0..orients {
        for i in 0..SPAN {
            reach[o][i] &= !fit[o][i + 1];
        }
    }
    (reach, spins)
}

fn collect(boxes: &Boxes, piece: u8, top: usize, out: &mut Vec<Cells>) {
    out.clear();
    for (shape, rows) in SHAPES[piece as usize].iter().zip(boxes) {
        for (i, &landed) in rows.iter().enumerate().take(SPAN) {
            let mut landed = landed;
            let row = i as i32 - TOP;
            if row + (shape[0].0 as i32) < top as i32 {
                continue; // 形は上の行から並んでいるので、最初のマスが一番上
            }
            while landed != 0 {
                let col = landed.trailing_zeros() as i32 - PAD;
                landed &= landed - 1;
                out.push(shape.iter().fold(0, |key, &(dr, dc)| {
                    key << 8 | ((row + dr as i32) * COLS as i32 + col + dc as i32) as u32
                }));
            }
        }
    }
    out.sort_unstable();
    out.dedup();
}

/// パフェの高さ以下の空きマスが、どれも4の倍数の大きさの塊か。
pub fn regions_ok(board: &Board, height: usize) -> bool {
    let top = ROWS - height;
    let mut empty = [0u16; ROWS];
    for r in top..ROWS {
        empty[r] = !board[r] & FULL;
    }
    for start in top..ROWS {
        while empty[start] != 0 {
            let mut area = [0u16; ROWS];
            area[start] = empty[start] & empty[start].wrapping_neg();
            loop {
                let mut changed = false;
                for r in top..ROWS {
                    let up = if r > top { area[r - 1] } else { 0 };
                    let below = if r + 1 < ROWS { area[r + 1] } else { 0 };
                    let mut m = (area[r] | up | below) & empty[r];
                    loop {
                        let wide = (m | m << 1 | m >> 1) & empty[r];
                        if wide == m {
                            break;
                        }
                        m = wide;
                    }
                    if m != area[r] {
                        area[r] = m;
                        changed = true;
                    }
                }
                if !changed {
                    break;
                }
            }
            let size: u32 = area[top..].iter().map(|m| m.count_ones()).sum();
            if size % 4 != 0 {
                return false;
            }
            for r in top..ROWS {
                empty[r] &= !area[r];
            }
        }
    }
    true
}

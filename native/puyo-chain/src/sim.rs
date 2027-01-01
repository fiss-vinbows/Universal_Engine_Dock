//! 盤面から連鎖を再現する(uedock/games/puyo/engine/chain_sim.py と同じ規則)。
//!
//! 13段目(行 0)のぷよは連結に数えず消えない(落ちるだけ)。おじゃまは、消える組に隣接すると消える。

use std::collections::HashMap;
use std::sync::OnceLock;

pub const COLS: usize = 6;
pub const ROWS: usize = 13;
pub const CELLS: usize = COLS * ROWS;

pub const EMPTY: u8 = 0;
pub const GARBAGE: u8 = 1;
/// 色ぷよは 2〜6。7 は読めないマス。8 からは、中身の分からない13段目のぷよ(8 + 列)
pub const COLORS: std::ops::RangeInclusive<u8> = 2..=6;

/// 上の行から並べたマス
pub type Board = [u8; CELLS];

const COLOR_BONUS: [i64; 6] = [0, 0, 3, 6, 12, 24];
const GROUP_BONUS: [i64; 12] = [0, 0, 0, 0, 0, 2, 3, 4, 5, 6, 7, 10];
const POWER: [i64; 19] = [
    0, 8, 16, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 480, 512,
];
/// 同時消しの色数を点数から割り出す時に考える、1段で消える個数の上限
const MAX_SINGLE_CLEAR: usize = 18;

pub const fn at(r: usize, c: usize) -> usize {
    r * COLS + c
}

/// 1段の点数。count は消えた色ぷよの個数、group_bonus は連結ボーナスの合計。
fn points(count: usize, power: i64, colors: usize, group_bonus: i64) -> i64 {
    count as i64 * 10 * (power + COLOR_BONUS[colors.min(5)] + group_bonus).clamp(1, 999)
}

pub fn drop(cells: &Board) -> Board {
    let mut out = [EMPTY; CELLS];
    for c in 0..COLS {
        let mut to = ROWS;
        for r in (0..ROWS).rev() {
            if cells[at(r, c)] != EMPTY {
                to -= 1;
                out[at(to, c)] = cells[at(r, c)];
            }
        }
    }
    out
}

/// 上下左右のマス(13段目は含めない)
fn neighbors(i: usize) -> impl Iterator<Item = usize> {
    let (r, c) = (i / COLS, i % COLS);
    [
        (r > 1).then(|| i - COLS),
        (r + 1 < ROWS).then(|| i + COLS),
        (c > 0).then(|| i - 1),
        (c + 1 < COLS).then(|| i + 1),
    ]
    .into_iter()
    .flatten()
}

pub struct Step {
    /// 消えて落ちた後の盤面
    pub board: Board,
    pub points: i64,
    /// 消えた個数(おじゃま込み)
    pub cleared: u32,
}

/// 落ち切った盤面を1段だけ進める。消えなければ None。step は何段目か(0 から)。
pub fn pop_step(board: &Board, step: usize) -> Option<Step> {
    let mut seen = [false; CELLS];
    let mut gone = [false; CELLS];
    let (mut popped, mut colors, mut group_bonus) = (0, 0u8, 0);
    let mut group = [0usize; CELLS];
    for start in COLS..CELLS {
        let color = board[start];
        if seen[start] || !COLORS.contains(&color) {
            continue;
        }
        seen[start] = true;
        group[0] = start;
        let (mut size, mut next) = (1, 0);
        while next < size {
            let here = group[next];
            next += 1;
            for n in neighbors(here) {
                if !seen[n] && board[n] == color {
                    seen[n] = true;
                    group[size] = n;
                    size += 1;
                }
            }
        }
        if size >= 4 {
            group[..size].iter().for_each(|&i| gone[i] = true);
            popped += size;
            colors |= 1 << color;
            group_bonus += GROUP_BONUS[size.min(11)];
        }
    }
    if popped == 0 {
        return None;
    }
    let mut after = *board;
    let mut garbage = 0;
    for i in (COLS..CELLS).filter(|&i| gone[i]) {
        after[i] = EMPTY;
        for n in neighbors(i) {
            if after[n] == GARBAGE {
                after[n] = EMPTY;
                garbage += 1;
            }
        }
    }
    let power = POWER[step.min(POWER.len() - 1)];
    Some(Step {
        board: drop(&after),
        // おじゃまは、得点の個数には含めない
        points: points(popped, power, colors.count_ones() as usize, group_bonus),
        cleared: popped as u32 + garbage,
    })
}

#[derive(Clone, Debug, PartialEq)]
pub struct Chain {
    pub steps: usize,
    /// 点数(全消しボーナスは含まない)
    pub score: i64,
    pub cleared: u32,
    /// 連鎖後の盤面
    pub last: Board,
    pub step_cleared: Vec<u32>,
    /// 各段が終わった時点の点数の合計
    pub step_totals: Vec<i64>,
}

/// 盤面を落下させてから連鎖を最後まで進める。first_step は、連鎖の途中の盤面から続ける時の、もう済んだ段数。
/// 返す段数と点数は、ここから先の分だけ。
pub fn simulate(cells: &Board, first_step: usize) -> Chain {
    let mut board = drop(cells);
    let (mut step_cleared, mut step_totals, mut score) = (Vec::new(), Vec::new(), 0);
    while let Some(step) = pop_step(&board, first_step + step_cleared.len()) {
        board = step.board;
        score += step.points;
        step_cleared.push(step.cleared);
        step_totals.push(score);
    }
    Chain {
        steps: step_cleared.len(),
        score,
        cleared: step_cleared.iter().sum(),
        last: board,
        step_cleared,
        step_totals,
    }
}

/// 1連鎖の点数 → その点数になる消し方の色数(ビットの集まり)
fn single_score_colors() -> &'static HashMap<i64, u8> {
    static TABLE: OnceLock<HashMap<i64, u8>> = OnceLock::new();
    fn add(out: &mut HashMap<i64, u8>, from: usize, count: usize, groups: usize, bonus: i64) {
        for size in from..=MAX_SINGLE_CLEAR.saturating_sub(count) {
            let (count, groups, bonus) = (count + size, groups + 1, bonus + GROUP_BONUS[size.min(11)]);
            for colors in 1..=groups {
                *out.entry(points(count, POWER[0], colors, bonus)).or_default() |= 1 << colors;
            }
            add(out, size, count, groups, bonus);
        }
    }
    TABLE.get_or_init(|| {
        let mut out = HashMap::new();
        add(&mut out, 4, 0, 0, 0);
        out
    })
}

/// 1連鎖の点数から、同時に消える色の数(2以上)を割り出す。1色の時・2連鎖以上・点数だけでは決まらない時は 0。
pub fn simultaneous_colors(steps: i64, score: i64) -> u32 {
    let colors = match steps {
        1 => single_score_colors().get(&score).copied().unwrap_or(0),
        _ => 0,
    };
    match (colors.count_ones(), colors.trailing_zeros()) {
        (1, n) if n >= 2 => n,
        _ => 0,
    }
}

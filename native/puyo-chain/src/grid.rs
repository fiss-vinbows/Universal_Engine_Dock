//! 追跡で使う、盤面の見方(uedock/games/puyo/engine/tracker.py の同じ名前の関数と同じ規則)。

use crate::sim::{Board, CELLS, COLORS, COLS, EMPTY, GARBAGE, ROWS, at};

pub const UNKNOWN: u8 = 7;
pub const RED: u8 = 2;
/// 組ぷよの出現位置(13・12段目の3列目)
pub const SPAWN_TOP: usize = at(0, 2);
pub const SPAWN: usize = at(1, 2);
/// 新しい組ぷよが出たとみなす範囲(上から何段か)
const SPAWN_ROWS: usize = 4;
/// 確定盤面に入りうる位置の「目の無い色」がこの数以上なら、演出に覆われている
const COVERED_MIN_EYELESS: usize = 5;

/// (上のぷよ, 軸のぷよ)
pub type Pair = [u8; 2];
/// マスごとの印
pub type Marks = [bool; CELLS];

const NAMES: [&str; 8] = ["empty", "garbage", "red", "yellow", "green", "blue", "purple", "unknown"];
const LETTERS: [char; 8] = ['.', '#', 'R', 'Y', 'G', 'B', 'P', '?'];

pub fn name(cell: u8) -> &'static str {
    NAMES[cell as usize]
}

pub fn is_color(cell: u8) -> bool {
    COLORS.contains(&cell)
}

pub fn pair_known(pair: Pair) -> bool {
    pair.into_iter().all(is_color)
}

/// 色を名前の順に並べる
pub fn sorted_by_name(mut colors: Vec<u8>) -> Vec<u8> {
    colors.sort_by_key(|&c| name(c));
    colors
}

/// 同じ色の集まりか(順番は見ない)
pub fn same_colors(a: &[u8], b: &[u8]) -> bool {
    let sorted = |x: &[u8]| {
        let mut x = x.to_vec();
        x.sort_unstable();
        x
    };
    sorted(a) == sorted(b)
}

/// 1行ずつの文字。indent は行の頭に付ける空白
pub fn text(board: &Board, indent: &str) -> String {
    let line = |row: &[u8]| indent.chars().chain(row.iter().map(|&c| LETTERS[c as usize])).collect::<String>();
    board.chunks(COLS).map(line).collect::<Vec<_>>().join("\n")
}

/// 列 c のマスを、下から
fn column_up(c: usize) -> impl Iterator<Item = usize> {
    (0..ROWS).rev().map(move |r| at(r, c))
}

/// 各列で、いちばん下から続いて埋まっているマス
fn stacked(board: &Board) -> impl Iterator<Item = usize> {
    (0..COLS).flat_map(move |c| column_up(c).take_while(move |&i| board[i] != EMPTY))
}

/// 浮いているぷよを消す
pub fn settle(board: &Board) -> Board {
    let mut out = [EMPTY; CELLS];
    stacked(board).for_each(|i| out[i] = board[i]);
    out
}

pub fn clear_spawn(board: &Board) -> Board {
    let mut out = *board;
    (out[SPAWN_TOP], out[SPAWN]) = (EMPTY, EMPTY);
    out
}

/// 各列の最上部に乗った「白い目の無い色のマス」(演出)を空にする
pub fn drop_top_eyeless(board: &Board, eyeless: &Marks) -> Board {
    let mut out = *board;
    for c in 0..COLS {
        for i in (0..ROWS).map(|r| at(r, c)).filter(|&i| board[i] != EMPTY) {
            if !eyeless[i] {
                break;
            }
            out[i] = EMPTY;
        }
    }
    out
}

fn count(cells: &[u8], keep: impl Fn(u8) -> bool) -> i32 {
    cells.iter().filter(|&&c| keep(c)).count() as i32
}

pub fn count_puyos(cells: &[u8]) -> i32 {
    count(cells, |c| c != EMPTY)
}

pub fn count_colored(cells: &[u8]) -> i32 {
    count(cells, is_color)
}

pub fn count_garbage(cells: &[u8]) -> i32 {
    count(cells, |c| c == GARBAGE)
}

/// 13段目を除いたマス
pub fn visible(board: &Board) -> &[u8] {
    &board[COLS..]
}

pub fn has_unknown(board: &Board) -> bool {
    board.contains(&UNKNOWN)
}

/// 確定盤面に入りうる位置に、読めないマスがあるか
pub fn has_blocking_unknown(board: &Board) -> bool {
    stacked(board).any(|i| board[i] == UNKNOWN)
}

pub fn is_covered(board: &Board, eyeless: &Marks) -> bool {
    stacked(board).filter(|&i| eyeless[i]).count() >= COVERED_MIN_EYELESS
}

/// 盤面のうち、settled に無いぷよだけ
pub fn floating(board: &Board, settled: &Board) -> Board {
    std::array::from_fn(|i| if settled[i] == EMPTY { board[i] } else { EMPTY })
}

/// before で空だったマスに増えた色ぷよの場所(上の行の左から)
pub fn added(before: &Board, after: &Board) -> Vec<usize> {
    (0..CELLS).filter(|&i| is_color(after[i]) && before[i] == EMPTY).collect()
}

/// 13段目を除いて、before にあったぷよが無くなったマスがあるか
pub fn lost_any(before: &Board, after: &Board) -> bool {
    (COLS..CELLS).any(|i| before[i] != EMPTY && after[i] == EMPTY)
}

/// 上の方に色の読めないマスがある(演出が重なっている)か
pub fn effect_over_spawn(board: &Board) -> bool {
    board[..SPAWN_ROWS * COLS].contains(&UNKNOWN)
}

/// 同じ組ぷよが続いて枠が変わらない時に、新しい組ぷよが出たことの証拠が見えるか
pub fn new_pair_seen(board: &Board, settled: &Board, base: &Board, pair: Pair, eyeless: &Marks) -> bool {
    if effect_over_spawn(board) {
        return false;
    }
    let shown = |i: usize| pair.contains(&board[i]) && !eyeless[i];
    // 出現した直後の組ぷよは、出現位置で色に関係なく赤に読めることがある
    (base[SPAWN] == EMPTY && (board[SPAWN] == RED || shown(SPAWN)))
        || (0..SPAWN_ROWS * COLS).any(|i| board[i] != EMPTY && settled[i] == EMPTY && shown(i))
}

/// 同じ色が4個以上つながったマス(13段目もつながりに数える)
pub fn poppable(board: &Board) -> Marks {
    let (mut seen, mut out) = ([false; CELLS], [false; CELLS]);
    for start in 0..CELLS {
        if seen[start] || !is_color(board[start]) {
            continue;
        }
        seen[start] = true;
        let (mut group, mut next) = (vec![start], 0);
        while next < group.len() {
            let i = group[next];
            let (r, c) = (i / COLS, i % COLS);
            next += 1;
            let around = [(r > 0).then(|| i - COLS), (r + 1 < ROWS).then(|| i + COLS), (c > 0).then(|| i - 1), (c + 1 < COLS).then(|| i + 1)];
            for n in around.into_iter().flatten() {
                if !seen[n] && board[n] == board[start] {
                    seen[n] = true;
                    group.push(n);
                }
            }
        }
        if group.len() >= 4 {
            group.into_iter().for_each(|i| out[i] = true);
        }
    }
    out
}

pub fn has_poppable(board: &Board) -> bool {
    poppable(board).contains(&true)
}

/// 積みに触れた操作中の組ぷよを、増えた分から取り除く
pub fn strip_moving_pair(settled: &Board, before: &Board, pair: Option<Pair>) -> Board {
    let mut out = *settled;
    let Some(pair) = pair else { return out };
    let added = added(before, settled);
    // 「設置2個+組ぷよ2個」を超える時は、前の確定盤面が古い(起動直後など)ので触らない
    if !(3..=4).contains(&added.len()) {
        return out;
    }
    for _ in 0..added.len() - 2 {
        let top = |i: usize| i < COLS || out[i - COLS] == EMPTY;
        let Some(&i) = added.iter().find(|&&i| pair.contains(&out[i]) && top(i)) else { break };
        out[i] = EMPTY;
    }
    out
}

/// その手で落とした段数。増えた色ぷよがちょうど2個の時だけ
pub fn drop_rows(before: &Board, after: &Board) -> Option<i64> {
    let added = added(before, after);
    let lowest = added.iter().map(|i| i / COLS).max()?;
    (added.len() == 2).then_some(lowest as i64)
}

//! パーフェクトクリア(パフェ)の探索。標準入力の1行を1つの依頼として読み、答えを1行ずつ返す。
//!
//! 呼び出す側は uedock/games/tetris/education/pc_native.py。
//!
//! 依頼: `pc 上限(ms) HOLDできるか(0/1) HOLD ミノの並び 盤面`(HOLD・並び・盤面は、空なら `-`)
//! 答え: `none`(パフェなし)・`timeout`(時間切れ)・手順。手順は1手ごとに `ミノ` `HOLDを使うか(0/1)` `:` `4マス` を `;` でつなぐ
//!
//! 依頼: `reach ミノ 盤面`(届く置き場所の一覧。試験で使う)
//! 答え: 4マスを `;` でつないだ物
//!
//! マスは22行座標の「行×10+列」で、`,` でつなぐ。読めない依頼の答えは `error`。

mod board;
mod pieces;
mod search;

use std::io::{BufRead, Write};
use std::time::Duration;

use board::{Board, COLS, Cells, ROWS, cells_of};
use pieces::PIECES;
use search::{Outcome, Request, find};

fn pieces(text: &str) -> Option<Vec<u8>> {
    if text == "-" {
        return Some(Vec::new());
    }
    text.bytes().map(|c| PIECES.iter().position(|&p| p == c).map(|i| i as u8)).collect()
}

fn board(text: &str) -> Option<Board> {
    let mut out = [0; ROWS];
    if text != "-" {
        for part in text.split(',') {
            let n: usize = part.parse().ok()?;
            *out.get_mut(n / COLS)? |= 1 << (n % COLS);
        }
    }
    Some(out)
}

fn cells_text(cells: Cells) -> String {
    cells_of(cells).map(|(r, c)| (r * COLS + c).to_string()).join(",")
}

fn answer(line: &str) -> Option<String> {
    let words: Vec<&str> = line.split_whitespace().collect();
    match words[..] {
        ["pc", limit, can_hold, hold, sequence, cells] => {
            let request = Request {
                board: board(cells)?,
                sequence: pieces(sequence)?,
                hold: match pieces(hold)?[..] {
                    [] => None,
                    [p] => Some(p),
                    _ => return None,
                },
                can_hold: can_hold == "1",
                time_limit: Duration::from_millis(limit.parse().ok()?),
            };
            Some(match find(&request) {
                Outcome::Timeout => "timeout".to_owned(),
                Outcome::None => "none".to_owned(),
                Outcome::Found(steps) => {
                    let steps: Vec<String> = steps
                        .iter()
                        .map(|s| format!("{}{}:{}", PIECES[s.piece as usize] as char, s.use_hold as u8, cells_text(s.cells)))
                        .collect();
                    steps.join(";")
                }
            })
        }
        ["reach", p, cells] => {
            let mut out = Vec::new();
            board::placements(&board(cells)?, *pieces(p)?.first()?, 0, &mut out);
            Some(out.into_iter().map(cells_text).collect::<Vec<_>>().join(";"))
        }
        _ => None,
    }
}

fn main() {
    let mut out = std::io::stdout().lock();
    for line in std::io::stdin().lock().lines().map_while(Result::ok) {
        let text = answer(&line).unwrap_or_else(|| "error".to_owned());
        if writeln!(out, "{text}").and_then(|()| out.flush()).is_err() {
            return;
        }
    }
}

//! テトリスの探索(パフェ・REN を続ける手順・6-3積み・中あけ積み・操作手順)。標準入力の1行を1つの依頼として読み、答えを1行ずつ返す。
//!
//! 呼び出す側は uedock/games/tetris/education/ の pc_native.py(パフェ)と native_search.py(それ以外)。
//!
//! 依頼: `pc 上限(ms) HOLDできるか(0/1) HOLD ミノの並び 盤面`(HOLD・並び・盤面は、空なら `-`)
//! 答え: `none`(パフェなし)・`timeout`(時間切れ)・手順。手順は1手ごとに `ミノ` `HOLDを使うか(0/1)` `:` `4マス` を `;` でつなぐ
//!
//! 依頼: `ren HOLDできるか(0/1) HOLD ミノの並び 盤面`(中央4列で、毎手ラインを消して続ける手順)
//! 答え: `none`(1手も続かない)か手順(形は pc と同じ)
//!
//! 依頼: `six_three …`・`ren_stack …`(後ろは ren と同じ。並びの先頭が操作ミノ)
//! 答え: `none`(置けない)か `手 評価`(手の形は手順の1手と同じ)
//!
//! 依頼: `path 最後が回転か(0/1) ミノ 置く4マス 盤面`
//! 答え: `none`(届かない)か `操作の並び ソフトドロップの区間の数`(操作は L 左・R 右・Z 左回転・X 右回転・D 下。操作が無ければ `-`)
//!
//! 依頼: `version`
//! 答え: PROTOCOL(呼び出す側の PROTOCOL と違えば、古い exe なので使わない)
//!
//! 依頼: `reach ミノ 盤面`(届く置き場所の一覧)
//! 答え: `すべて 最後の操作が回転で収まる物`(どちらも4マスを `;` でつないだ物。無ければ `-`)
//!
//! マスは22行座標の「行×10+列」で、`,` でつなぐ。読めない依頼の答えは `error`。

mod board;
mod path;
mod pieces;
mod ren;
mod search;
mod stack;

use std::io::{BufRead, Write};
use std::time::Duration;

use board::{Board, COLS, Cells, ROWS, cells_of};
use pieces::PIECES;
use search::{Outcome, Request, Step, find};

const PROTOCOL: &str = "3"; // 依頼・答えの形や、答えの中身を変えたら上げる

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

fn steps_text(steps: &[Step]) -> String {
    let steps: Vec<String> = steps
        .iter()
        .map(|s| format!("{}{}:{}", PIECES[s.piece as usize] as char, s.use_hold as u8, cells_text(s.cells)))
        .collect();
    steps.join(";")
}

fn hold(text: &str) -> Option<Option<u8>> {
    match pieces(text)?[..] {
        [] => Some(None),
        [p] => Some(Some(p)),
        _ => None,
    }
}

fn answer(line: &str) -> Option<String> {
    let words: Vec<&str> = line.split_whitespace().collect();
    match words[..] {
        ["pc", limit, can_hold, held, sequence, cells] => {
            let request = Request {
                board: board(cells)?,
                sequence: pieces(sequence)?,
                hold: hold(held)?,
                can_hold: can_hold == "1",
                time_limit: Duration::from_millis(limit.parse().ok()?),
            };
            Some(match find(&request) {
                Outcome::Timeout => "timeout".to_owned(),
                Outcome::None => "none".to_owned(),
                Outcome::Found(steps) => steps_text(&steps),
            })
        }
        ["ren", can_hold, held, sequence, cells] => {
            let steps = ren::find(&board(cells)?, &pieces(sequence)?, hold(held)?, can_hold == "1");
            Some(if steps.is_empty() { "none".to_owned() } else { steps_text(&steps) })
        }
        [kind @ ("six_three" | "ren_stack"), can_hold, held, sequence, cells] => {
            let sequence = pieces(sequence)?;
            let (&current, nexts) = sequence.split_first()?;
            let best = if kind == "six_three" { stack::best_six_three } else { stack::best_ren_stack };
            Some(match best(&board(cells)?, current, hold(held)?, nexts, can_hold == "1") {
                Some((step, score)) => format!("{} {score}", steps_text(&[step])),
                None => "none".to_owned(),
            })
        }
        ["path", spin, p, target, cells] => {
            let mut target: Vec<u8> = target.split(',').map(|n| n.parse().ok()).collect::<Option<_>>()?;
            target.sort_unstable();
            let goal = Cells::from_be_bytes(target.try_into().ok()?);
            Some(match path::find(&board(cells)?, *pieces(p)?.first()?, goal, spin == "1") {
                Some((ops, sections)) => format!("{} {sections}", if ops.is_empty() { "-" } else { &ops }),
                None => "none".to_owned(),
            })
        }
        ["version"] => Some(PROTOCOL.to_owned()),
        ["reach", p, cells] => {
            let (board, p) = (board(cells)?, *pieces(p)?.first()?);
            let (mut all, mut spins) = (Vec::new(), Vec::new());
            board::placements(&board, p, 0, &mut all);
            board::spin_placements(&board, p, &mut spins);
            let text = |spots: Vec<Cells>| match spots.is_empty() {
                true => "-".to_owned(),
                false => spots.into_iter().map(cells_text).collect::<Vec<_>>().join(";"),
            };
            Some(format!("{} {}", text(all), text(spins)))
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

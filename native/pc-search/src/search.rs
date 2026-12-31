//! パフェ探索。uedock/games/tetris/education/pc_search.py の find_perfect_clear と同じ順番で探すので、時間切れでなければ
//! 同じ手順を返す。片方の規則・順番を変えたら、もう片方も変える(tests/tetris/test_pc_native.py が突き合わせる)。

use std::collections::HashSet;
use std::hash::{BuildHasherDefault, Hasher};
use std::time::{Duration, Instant};

use crate::board::{Board, COLS, Cells, HIDDEN, ROWS, lock, placements, regions_ok};
use crate::pieces::I;

const UNKNOWN: u8 = 7; // 見えている範囲の次に来るミノ(種類は分からない)

#[derive(Clone, Copy)]
pub struct Step {
    pub piece: u8,
    pub cells: Cells,
    pub use_hold: bool,
}

pub enum Outcome {
    Found(Vec<Step>),
    None,
    Timeout,
}

pub struct Request {
    pub board: Board,
    pub sequence: Vec<u8>,
    pub hold: Option<u8>,
    pub can_hold: bool,
    pub time_limit: Duration,
}

/// 調べて駄目だった局面(盤面は1行10ビットで詰める)。
#[derive(PartialEq, Eq, Hash)]
struct Key([u64; 4], u64);

/// 鍵は自分で作った数だけなので、軽い混ぜ方で足りる。
#[derive(Default)]
struct Mix(u64);

impl Hasher for Mix {
    fn finish(&self) -> u64 {
        self.0 ^ self.0 >> 32
    }
    fn write(&mut self, bytes: &[u8]) {
        for chunk in bytes.chunks(8) {
            let mut word = [0; 8];
            word[..chunk.len()].copy_from_slice(chunk);
            self.write_u64(u64::from_le_bytes(word));
        }
    }
    fn write_u64(&mut self, n: u64) {
        self.0 = (self.0.rotate_left(5) ^ n).wrapping_mul(0x9E37_79B9_7F4A_7C15);
    }
}

struct TimeUp;

struct Search<'a> {
    request: &'a Request,
    deadline: Instant,
    failed: HashSet<Key, BuildHasherDefault<Mix>>,
    pruned: bool,
    need_tetris: bool,
    nodes: u64,
    lists: Vec<Vec<Cells>>, // 手の深さごとの置き場所(作り直しを避ける)
}

#[derive(Clone, Copy)]
struct Node {
    board: Board,
    index: usize,
    held: Option<u8>,
    height: usize,
    left: usize,
    tetris: bool,
}

impl Search<'_> {
    fn key(&self, n: &Node) -> Key {
        let mut rows = [0u64; 4];
        for (r, &bits) in n.board.iter().enumerate() {
            rows[r / 6] |= (bits as u64) << (r % 6 * 10);
        }
        let held = n.held.map_or(8, u64::from);
        Key(rows, n.index as u64 | held << 8 | (n.height as u64) << 16 | (n.left as u64) << 24 | (n.tetris as u64) << 32)
    }

    /// 見つかれば true(手順は steps に、後ろの手から入る)。
    fn dfs(&mut self, n: Node, steps: &mut Vec<Step>) -> Result<bool, TimeUp> {
        if n.left == 0 {
            return Ok(n.board.iter().all(|&r| r == 0) && (n.tetris || !self.need_tetris));
        }
        self.nodes += 1;
        if self.nodes % 256 == 0 && Instant::now() > self.deadline {
            return Err(TimeUp);
        }
        let seq = &self.request.sequence;
        if self.need_tetris && !n.tetris {
            let has_i = n.held == Some(I) || seq.get(n.index..).is_some_and(|rest| rest.contains(&I));
            if n.height < 4 || !has_i {
                return Ok(false); // もうテトリス(4列消し)はできない
            }
        }
        let key = self.key(&n);
        if self.failed.contains(&key) {
            return Ok(false);
        }
        let current = seq.get(n.index).copied();
        let first = current.map(|p| (p, false, n.index + 1, n.held));
        let second = if n.index == 0 && !self.request.can_hold {
            None
        } else {
            match n.held {
                // 見えている範囲の最後でも、次に来るミノと入れ替えて HOLD のミノを置ける。同じ種類の入れ替えは結果が同じなので省く
                Some(h) if h != UNKNOWN && n.index <= seq.len() && current != Some(h) => {
                    Some((h, true, n.index + 1, Some(current.unwrap_or(UNKNOWN))))
                }
                None if n.index + 1 < seq.len() => Some((seq[n.index + 1], true, n.index + 2, current)),
                _ => None,
            }
        };
        let top = ROWS - n.height;
        let mut list = std::mem::take(&mut self.lists[n.left]);
        for (piece, use_hold, index, held) in [first, second].into_iter().flatten() {
            placements(&n.board, piece, top, &mut list);
            for &cells in &list {
                let (board, cleared) = lock(&n.board, cells);
                let height = n.height - cleared as usize;
                if self.pruned && height > 0 && !regions_ok(&board, height) {
                    continue;
                }
                let next = Node { board, index, held, height, left: n.left - 1, tetris: n.tetris || cleared == 4 };
                if self.dfs(next, steps)? {
                    steps.push(Step { piece, cells, use_hold });
                    return Ok(true);
                }
            }
        }
        self.lists[n.left] = list;
        self.failed.insert(key);
        Ok(false)
    }

    fn run(&mut self) -> Result<Option<Vec<Step>>, TimeUp> {
        let r = self.request;
        let filled: usize = r.board.iter().map(|m| m.count_ones() as usize).sum();
        let stack = r.board.iter().position(|&m| m != 0).map_or(0, |i| ROWS - i);
        let available = r.sequence.len() + r.hold.is_some() as usize;
        self.failed.clear();
        for height in stack.max(1)..=ROWS - HIDDEN {
            let empty = (height * COLS).saturating_sub(filled);
            if empty == 0 || empty % 4 != 0 {
                continue;
            }
            let left = empty / 4;
            if left > available {
                break;
            }
            let start = Node { board: r.board, index: 0, held: r.hold, height, left, tetris: false };
            let mut steps = Vec::new();
            if self.dfs(start, &mut steps)? {
                steps.reverse();
                return Ok(Some(steps));
            }
        }
        Ok(None)
    }
}

pub fn find(request: &Request) -> Outcome {
    if request.board[..HIDDEN].iter().any(|&r| r != 0) {
        return Outcome::None;
    }
    let mut search = Search {
        request,
        deadline: Instant::now() + request.time_limit,
        failed: HashSet::default(),
        pruned: true,
        need_tetris: true,
        nodes: 0,
        lists: vec![Vec::new(); request.sequence.len() + 2],
    };
    let tetris_possible = request.hold == Some(I) || request.sequence.contains(&I);
    let mut fallback = None; // テトリスなしのパフェ
    for (pruned, need_tetris) in [(true, true), (true, false), (false, true), (false, false)] {
        if if need_tetris { !tetris_possible } else { fallback.is_some() } {
            continue;
        }
        (search.pruned, search.need_tetris) = (pruned, need_tetris);
        match search.run() {
            Ok(Some(steps)) if need_tetris => return Outcome::Found(steps),
            Ok(Some(steps)) => fallback = Some(steps),
            Ok(None) => {}
            Err(TimeUp) => return fallback.map_or(Outcome::Timeout, Outcome::Found),
        }
    }
    fallback.map_or(Outcome::None, Outcome::Found)
}

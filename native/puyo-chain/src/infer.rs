//! 連鎖の途中で見えた盤面とゲームの点数から、連鎖全体を逆算する(uedock/games/puyo/engine/chain_infer.py と同じ規則・同じ順番)。
//!
//! 13段目のぷよは画面に見えないが、下が消えて落ちてくれば色と列が分かる。そこで13段目を「中身の分からないぷよ」として
//! 連鎖を進め、落ちて見えた時に観測の色を当てはめる。答えが1つに決まらない時は None(推測で表示を変えない)。

use crate::sim::{Board, CELLS, COLORS, COLS, Chain, EMPTY, GARBAGE, at, drop, pop_step, simulate};

/// 全消しの点。最後の段と一緒に合計へ入る
const ALL_CLEAR_SCORE: i64 = 2100;
/// 出現位置(3列目12段目)は、観測では常に空として扱われる
const SPAWN_COL: usize = 2;
const SPAWN: usize = at(1, SPAWN_COL);
/// 観測を逃した段で、一度に候補を試す13段目のぷよの数の上限
const MAX_GUESS: usize = 2;
/// 試す段の数の上限
const MAX_NODES: usize = 150;
/// 途中からの再現に使う、新しい方からの盤面の数
const RESUME_BOARDS: usize = 8;
/// 中身の分からない13段目のぷよ。これに列を足した値
const HIDDEN: u8 = 8;

/// 13段目の1行
type Top = [u8; COLS];

/// ゲームの点数表示で読んだ合計が、すべて再現のどれかの段の合計か(読み逃した段はあってよい)。
pub fn totals_fit(step_totals: &[i64], totals: &[i64]) -> bool {
    let last = step_totals.last().copied().unwrap_or(0);
    totals.iter().all(|t| step_totals.contains(t) || *t == last + ALL_CLEAR_SCORE)
}

/// 見える所(12段目から下、出現位置を除く)が同じか。まだ中身の分からないぷよの所は比べない。
fn same(board: &Board, seen: &Board) -> bool {
    (COLS..CELLS).all(|i| i == SPAWN || board[i] >= HIDDEN || board[i] == seen[i])
}

/// board からの連鎖の各段の後の盤面のうち、観測されたものの数。
fn matches(board: &Board, seen: &[Board]) -> usize {
    let (mut board, mut k, mut n) = (drop(board), 0, 0);
    while let Some(step) = pop_step(&board, k) {
        board = step.board;
        k += 1;
        n += usize::from(seen.iter().any(|s| same(&board, s)));
    }
    n
}

struct Search<'a> {
    seen: &'a [Board],
    totals: &'a [i64],
    /// 今の記憶の13段目
    prior: Top,
    /// 盤面にある色
    colors: Vec<u8>,
    nodes: usize,
    /// 見つけた順の (観測と合った段の数, 13段目)
    found: Vec<(usize, Top)>,
}

impl Search<'_> {
    fn options(&self, board: &Board, fallen: &[usize], fit: Option<&Board>, score: i64) -> Vec<Vec<u8>> {
        if fallen.is_empty() {
            return vec![vec![]];
        }
        let prior = |i: usize| self.prior[(board[i] - HIDDEN) as usize];
        if let Some(fit) = fit {
            let look = |&i: &usize| if i == SPAWN { self.prior[SPAWN_COL] } else { fit[i] };
            return vec![fallen.iter().map(look).collect()];
        }
        // この段より後の点数をもう読んでいる時だけ、候補を全部試す
        if fallen.len() <= MAX_GUESS && self.totals.iter().any(|&t| t > score) {
            return fallen.iter().fold(vec![vec![]], |all: Vec<Vec<u8>>, _| {
                let add = |head: Vec<u8>| self.colors.iter().map(move |&x| [&head[..], &[x]].concat()).collect::<Vec<_>>();
                all.into_iter().flat_map(add).collect()
            });
        }
        vec![fallen.iter().map(|&i| prior(i)).collect()]
    }

    fn walk(&mut self, board: &Board, k: usize, score: i64, matched: usize, top: Top) {
        self.nodes += 1;
        if self.nodes > MAX_NODES {
            return;
        }
        let fallen: Vec<usize> = (COLS..CELLS).filter(|&i| board[i] >= HIDDEN).collect();
        // 落ちる途中の観測では欠けて見えることがあるので、最後に見えたものを使う
        let fit = self.seen.iter().rev().find(|s| k > 0 && same(board, s));
        let matched = matched + usize::from(fit.is_some());
        for values in self.options(board, &fallen, fit, score) {
            let (mut board, mut top) = (*board, top);
            for (&i, value) in fallen.iter().zip(values) {
                top[(board[i] - HIDDEN) as usize] = value;
                board[i] = value;
            }
            let Some(step) = pop_step(&board, k) else {
                if !self.found.contains(&(matched, top)) {
                    self.found.push((matched, top));
                }
                continue;
            };
            let total = score + step.points;
            // 間の値があれば、ゲームの点数がこの段の前後のどちらとも違う
            if !self.totals.iter().any(|&t| score < t && t < total) {
                self.walk(&step.board, k + 1, total, matched, top);
            }
        }
    }
}

/// 発火直前の盤面の13段目を、落ちてきたぷよから決め直した (再現, 発火直前の盤面)。今の再現が観測と合う・決まらない時は None。
/// seen は連鎖中に見えた盤面(古い順)、totals はゲームの点数表示で読んだ、段ごとの連鎖の点数の合計。
pub fn infer(before: &Board, seen: &[Board], totals: &[i64]) -> Option<(Chain, Board)> {
    let start = drop(before);
    let prior: Top = start[..COLS].try_into().unwrap();
    let mut board = start;
    for c in (0..COLS).filter(|&c| start[at(1, c)] != EMPTY) {
        board[c] = HIDDEN + c as u8;
    }
    let colors = [EMPTY, GARBAGE].into_iter().chain(COLORS.filter(|x| start.contains(x))).collect();
    let mut search = Search { seen, totals, prior, colors, nodes: 0, found: Vec::new() };
    search.walk(&board, 0, 0, 0, prior);
    if search.nodes > MAX_NODES {
        return None;
    }
    let fits: Vec<(usize, Top, Chain, Board)> = search
        .found
        .into_iter()
        .filter_map(|(matched, top)| {
            let mut cells = start;
            cells[..COLS].copy_from_slice(&top);
            let chain = simulate(&cells, 0);
            totals_fit(&chain.step_totals, totals).then_some((matched, top, chain, cells))
        })
        .collect();
    let best = fits.iter().map(|f| f.0).max()?;
    if totals_fit(&simulate(&start, 0).step_totals, totals) && best <= matches(&start, seen) {
        return None;
    }
    let mut fits = fits.into_iter().filter(|f| f.0 == best).peekable();
    let (steps, score) = fits.peek().map(|f| (f.2.steps, f.2.score))?;
    let fits: Vec<_> = fits.collect();
    if fits.iter().any(|f| (f.2.steps, f.2.score) != (steps, score)) {
        return None;
    }
    // 点数が同じなら、今の記憶にいちばん近いもの
    let far = |top: &Top| top.iter().zip(&prior).filter(|(a, b)| a != b).count();
    fits.into_iter().min_by_key(|f| far(&f.1)).map(|f| (f.2, f.3))
}

/// 途中で見えた盤面から残りの連鎖を再現する。その後の段の点数が1つ以上合って、答えが1つに決まる時だけ返す。
pub fn resume(seen: &[Board], totals: &[i64]) -> Option<Chain> {
    let mut found: Option<Chain> = None;
    for board in seen.iter().rev().take(RESUME_BOARDS) {
        for done in 1..totals.len() {
            let (past, later) = totals.split_at(done);
            let rest = simulate(board, done);
            let whole: Vec<i64> = rest.step_totals.iter().map(|t| past[done - 1] + t).collect();
            // 読み逃した段があると段数がずれて倍率が合わないので、続く段から順に全部合うものだけを採る
            if whole.len() < later.len() || whole[0] != later[0] || !totals_fit(&whole[..later.len()], later) {
                continue;
            }
            let chain = Chain {
                steps: done + rest.steps,
                score: whole[whole.len() - 1],
                cleared: rest.cleared,
                last: rest.last,
                step_cleared: [vec![0; done], rest.step_cleared].concat(),
                step_totals: [past, &whole].concat(),
            };
            if found.as_ref().is_some_and(|f| (f.steps, f.score) != (chain.steps, chain.score)) {
                return None;
            }
            found = Some(chain);
        }
    }
    found
}

/// 発火直前の盤面 before からの連鎖が、13段目の中身によって変わらないか。known は、13段目の中身が分かっている列(ビットの集まり)。
///
/// 12段目まで埋まった列が消えて落ちてくるまでは、その上の中身が分からない。落ちてきた後の盤面が seen に無い列が残っていれば false。
pub fn hidden_row_settled(before: &Board, seen: &[Board], known: u32) -> bool {
    let mut board = drop(before);
    let height = |b: &Board, c: usize| (0..CELLS).skip(c).step_by(COLS).filter(|&i| b[i] != EMPTY).count();
    let heights: [usize; COLS] = std::array::from_fn(|c| height(&board, c));
    let full = |c: &usize| board[at(1, *c)] != EMPTY && known >> c & 1 == 0;
    let mut unseen: Vec<usize> = (0..COLS).filter(full).collect();
    let mut fell = [false; COLS];
    let mut k = 0;
    while !unseen.is_empty()
        && let Some(step) = pop_step(&board, k)
    {
        board = step.board;
        k += 1;
        for &c in &unseen {
            fell[c] |= height(&board, c) < heights[c];
        }
        if unseen.iter().any(|&c| fell[c]) && seen.iter().any(|s| same(&board, s)) {
            unseen.retain(|&c| !fell[c]);
        }
    }
    !unseen.iter().any(|&c| fell[c])
}

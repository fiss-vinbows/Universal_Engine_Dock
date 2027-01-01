//! 画面の読みの時系列から、片方のプレイヤーの確定盤面・手番・連鎖・予告を追う。
//!
//! uedock/games/puyo/engine/tracker.py の PlayerTracker と同じ規則・同じ順番・同じ記録の文。規則の理由と実測は、そちらの同じ名前の関数にある。

use crate::grid::*;
use crate::infer::{infer, resume, totals_fit};
use crate::sim::{Board, CELLS, COLS, EMPTY, GARBAGE, ROWS, at, simulate};
use crate::state::*;

const SETTLE: f64 = 0.3;
const POPPABLE_MAX_WAIT: f64 = 2.0;
const CHAIN_EXPECTED_MAX_WAIT: f64 = 4.0;
const CHAIN_EXPECTED_PER_STEP: f64 = 2.0;
const SPAWNED_CHAIN_QUIET: f64 = 1.0;
const SPAWNED_CHAIN_FORCE_END: f64 = 0.5;
const SPAWN_AFTER_STEP_MIN: f64 = 0.2;
const NEXT_RESYNC_FRAMES: i32 = 8;
const SAME_PAIR_IN_CHAIN: f64 = 0.5;
const RIVAL_CHAIN_QUIET: f64 = 4.0;
const CHAIN_SCORE_WAIT: f64 = 2.0;
const CHAIN_STEP_MIN: f64 = 0.6;
const FLASH_MAX_MISREAD: usize = 4;
const PENDING_STABLE: f64 = 0.15;
const INCOMING_GARBAGE: f64 = 3.0;
const NEXT_STABLE_FRAMES: i32 = 2;
const OBSERVED_STABLE_FRAMES: i32 = 2;
const CHAIN_MIN_DECREASE: i32 = 3;
const GARBAGE_ONLY_LOSS_MAX: f64 = 1.0;
const CHAIN_STEP_MERGE: f64 = 0.2;
const PLACEMENT_FALLBACK: f64 = 0.3;
const SPAWN_WAIT_DIAG: f64 = 0.6;
const SPAWN_WAIT_DIAG_EVERY: i32 = 3;
const SPAWN_WAIT_DIAG_MAX: i32 = 30;
const SAME_PAIR_FALLBACK: f64 = 0.15;
const SAME_PAIR_EVIDENCE_FRAMES: i32 = 3;
const INITIAL_CANDIDATE_MAX_AGE: f64 = 1.5;
const START_AXIS_FRAMES: i32 = 2;
const START_SWAP_RECENT: f64 = 0.5;
const FAKE_INITIAL_GAP: f64 = 1.0;
const UNANNOUNCED_MIN_LOSS: i32 = 2;
const UNANNOUNCED_MAX_GAP: f64 = 0.2;
const TRIGGER_CANDIDATE_MAX_AGE: f64 = 0.5;
const FLASH_WINDOW: f64 = 0.6;
const FLASH_HISTORY_FRAMES: usize = 20;
const ALL_CLEAR_CUTIN: f64 = 0.5;
const ALL_CLEAR_CUTIN_PUYOS: std::ops::RangeInclusive<i32> = 2..=8;
const ALL_CLEAR_AFTER_MAX_PUYOS: i32 = 2;
const TARGET_POINT: i64 = 70;

type Events = Vec<Event>;

fn note(events: &mut Events, kind: &'static str, detail: String) {
    events.push(Event { kind, detail });
}

// ---- 記録の文(Python の表し方に合わせる) ----

fn pair_text(pair: Pair) -> String {
    format!("('{}', '{}')", name(pair[0]), name(pair[1]))
}

fn or_none<T>(value: Option<T>, text: impl Fn(T) -> String) -> String {
    value.map_or("None".into(), text)
}

fn opt_pair(pair: Option<Pair>) -> String {
    or_none(pair, pair_text)
}

fn names(colors: &[u8]) -> String {
    format!("[{}]", colors.iter().map(|&c| format!("'{}'", name(c))).collect::<Vec<_>>().join(", "))
}

fn yes_no(value: bool) -> &'static str {
    if value { "True" } else { "False" }
}

/// 3桁ごとに「,」を入れる
fn commas(value: i64) -> String {
    let digits = value.unsigned_abs().to_string();
    let mut out = String::from(if value < 0 { "-" } else { "" });
    for (i, d) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(d);
    }
    out
}

/// 手がかりのマス。13段目より上(負の行)は、下から数えた行とみなす(その列は埋まっているので、必ず「置けない」になる)
fn index(cell: &Placed) -> usize {
    at(cell.row.rem_euclid(ROWS as i32) as usize, cell.col as usize)
}

fn row_of(board: &Board, r: usize) -> &[u8] {
    &board[at(r, 0)..at(r, 0) + COLS]
}

/// short が、long から何個か抜いた並びか
fn subsequence(short: &[u8], long: &[u8]) -> bool {
    let mut rest = long.iter();
    short.iter().all(|x| rest.any(|y| y == x))
}

fn hidden_of_hint(cells: &[Placed]) -> Vec<HiddenPuyo> {
    let mut out = Vec::new();
    for (k, cell) in cells.iter().enumerate().filter(|(_, c)| c.row == 0) {
        let mut hidden: HiddenPuyo = unsafe { std::mem::zeroed() }; // SAFETY: 数と真偽だけの構造体で、0 は「相方なし」
        (hidden.col, hidden.color) = (cell.col, cell.color);
        hidden.mate.put(cells.iter().enumerate().find(|(j, m)| *j != k && m.row > 0).map(|(_, m)| *m));
        out.push(hidden);
    }
    out
}

/// 試合開始で3列目の上に見えている初手の2個
fn visible_start_pair(snap: &Snap) -> Option<Pair> {
    let seen = |r: usize| Some(at(r, 2)).filter(|&i| is_color(snap.cells[i]) && !snap.eyeless[i]).map(|i| snap.cells[i]);
    let top = (0..3).find(|&r| seen(r).is_some())?;
    Some([seen(top)?, seen(top + 1)?])
}

impl State {
    /// 0 で埋めた状態を、試合の始めの状態にする
    pub fn begin(&mut self) {
        self.settling = true;
        (self.chain_scored_t, self.chain_last_change_t, self.last_chain_step_t) = (-1.0, -1.0, -1.0);
        self.target_point = TARGET_POINT;
        self.chain_before_source.write("settled_without_trigger");
    }

    pub fn update(&mut self, snap: &Snap) -> Events {
        let mut events = Vec::new();
        if !is_covered(&clear_spawn(&snap.cells), &snap.eyeless) {
            self.update_next(snap, &mut events);
        } else {
            self.covered_skips += 1;
        }
        self.update_board(snap, &mut events);
        self.update_pending(snap, &mut events);
        events
    }

    // ---- 連鎖の始まり ----

    fn watch_unannounced_chain(&mut self, snap: &Snap, observed: &Board) -> bool {
        let baseline = visible(&self.settled);
        let colored_before = count_colored(baseline);
        let colored_now = count_colored(visible(&clear_spawn(&snap.cells)));
        let loss = count_puyos(baseline) - count_puyos(visible(observed));
        if self.last_take_in_reason.read().is_empty()
            || colored_before < 2
            || colored_before - colored_now < UNANNOUNCED_MIN_LOSS
            || loss < UNANNOUNCED_MIN_LOSS
            || count_garbage(observed) > count_garbage(baseline)
        {
            self.loss_candidate.clear();
            return false;
        }
        let gap = |p: &LossSeen| snap.t - p.t;
        let before = self.loss_candidate.get().filter(|p| p.board == *observed && 0.0 < gap(p) && gap(p) <= UNANNOUNCED_MAX_GAP);
        let frames = before.map_or(1, |p| p.frames + 1);
        self.loss_candidate.set(LossSeen { board: *observed, frames, t: snap.t });
        if frames < OBSERVED_STABLE_FRAMES {
            return false;
        }
        self.wait_for_chain(snap.t);
        self.forget_observed(snap.t);
        true
    }

    /// 出現を見ないまま、消去の取り込み待ちに入る
    fn wait_for_chain(&mut self, t: f64) {
        self.settling = true;
        self.settling_since = t;
        self.await_spawn_after_chain = true;
    }

    fn forget_observed(&mut self, t: f64) {
        self.expected.clear();
        self.observed.clear();
        self.observed_candidate.clear();
        self.observed_since = t;
        self.loss_candidate.clear();
    }

    /// 連鎖の数え始め
    fn begin_chain(&mut self, t: f64) {
        self.chain_active = true;
        self.chain_started_t = t;
        self.chain_steps = 0;
        self.chain_dropped = 0;
        self.chain_step_drops.clear();
        self.chain_seen.clear();
        self.chain_seen_prev.clear();
        self.refined_with = [0, 0];
        self.chain_first.clear();
        self.chain_total.clear();
        self.last_chain_step_t = -1.0;
        self.chain_bonus = std::mem::take(&mut self.all_clear); // この連鎖にボーナスが乗り、消費される
        self.chain_last_change_t = t;
        self.recent_boards.clear();
    }

    /// 点滅の後の盤面 settled の、発火直前の盤面(と、その個数)
    fn before_flash(&self, t: f64, settled: &Board) -> Option<(Board, i32)> {
        let count = count_puyos(settled);
        for recent in self.recent_boards.all().iter().rev() {
            if t - recent.t > FLASH_WINDOW {
                break;
            }
            let board = &recent.board;
            if recent.count - count < 4 || (0..CELLS).any(|i| settled[i] != EMPTY && settled[i] != board[i]) {
                continue;
            }
            let groups = poppable(&self.restore_invisible(&self.with_expected_hidden(board)));
            if !groups.contains(&true) {
                continue;
            }
            let missing: Vec<usize> = (0..CELLS).filter(|&i| board[i] != EMPTY && settled[i] == EMPTY).collect();
            // 消える組・おじゃま・消えた組の上で浮いたぷよ
            let explained = |&i: &usize| groups[i] || board[i] == GARBAGE || (i + COLS..CELLS).step_by(COLS).any(|b| groups[b]);
            if missing.iter().all(explained) && missing.iter().any(|&i| groups[i]) {
                return Some((*board, recent.count));
            }
        }
        None
    }

    fn detect_flash(&mut self, snap: &Snap, settled: &Board, events: &mut Events) -> bool {
        let found = if !self.chain_active && !self.current_pair.is_none() { self.before_flash(snap.t, settled) } else { None };
        if let Some((board, n)) = found {
            self.begin_chain(snap.t);
            let before = self.correct_by_placement(&self.restore_invisible(&self.with_expected_hidden(&board)));
            let mut before = self.correct_by_taught(&before, settled);
            let mut replay = Replay::from(simulate(&before, 0));
            if replay.steps == 0 {
                if let Some(with_mate) = self.with_mate_at_spawn(&board, settled) {
                    before = with_mate;
                    replay = Replay::from(simulate(&before, 0));
                }
            }
            self.chain_before.set(before);
            self.chain_before_source.write("flash_frame");
            self.chain_observed.clear();
            self.chain_expected.set(replay);
            self.trigger_candidate.clear();
            self.settled_count = n;
            self.raised_baseline_poppable.clear();
            if !self.settling {
                self.wait_for_chain(snap.t);
            }
            self.forget_observed(snap.t);
            note(events, "chain_start", format!(
                "{}(点滅から発火直前盤面を復元: {n}個→{}個、再現 {}連鎖 {}点)",
                self.bonus_note(), count_puyos(settled), replay.steps, commas(replay.score),
            ));
        }
        // 発火直前の候補には、白い目の無いマス(演出)を入れない
        let mut board = *settled;
        if (0..CELLS).any(|i| snap.eyeless[i] && settled[i] != EMPTY) {
            (0..CELLS).filter(|&i| snap.eyeless[i]).for_each(|i| board[i] = EMPTY);
            board = settle(&board);
        }
        let board = self.with_placed_spawn_cells(snap, &board);
        self.recent_boards.push(Recent { t: snap.t, board, count: count_puyos(&board) });
        if self.recent_boards.all().len() > FLASH_HISTORY_FRAMES {
            self.recent_boards.remove(0);
        }
        found.is_some()
    }

    fn bonus_note(&self) -> &'static str {
        if self.chain_bonus { "(全消しボーナス付き)" } else { "" }
    }

    /// まだ使っていない、今の組ぷよの手がかり
    fn fresh_hint(&self) -> Option<Hint> {
        self.placement_hint.copied().filter(|h| !self.hint_noted && self.current_pair.is(&h.pair))
    }

    fn correct_by_placement(&self, board: &Board) -> Board {
        let Some(hint) = self.fresh_hint().filter(|_| !self.settling) else { return *board };
        let mut placed = self.settled;
        for cell in hint.cells.all() {
            if placed[index(cell)] != EMPTY {
                return *board;
            }
            placed[index(cell)] = cell.color;
        }
        if settle(&placed) != placed || !has_poppable(&placed) {
            return *board;
        }
        let (mut lost, mut extra, mut short, mut cut_only) = (0, 0, 0, true);
        for c in 0..COLS {
            let column = |b: &Board| (1..ROWS).rev().map(|r| b[at(r, c)]).filter(|&x| x != EMPTY).collect::<Vec<u8>>();
            let (seen, want) = (column(board), column(&placed));
            if !(subsequence(&seen, &want) || subsequence(&want, &seen)) {
                return *board;
            }
            lost += want.len().saturating_sub(seen.len());
            extra += seen.len().saturating_sub(want.len());
            if seen.len() < want.len() {
                short += 1;
                cut_only &= want.starts_with(&seen);
            }
        }
        // 読めないマスの上は、浮いているとして全部外れるので、途切れた列は1マスと数える
        let misread = if cut_only && extra == 0 { short } else { lost + extra };
        if (lost > 0 && extra > 0) || misread > FLASH_MAX_MISREAD { *board } else { placed }
    }

    /// 13段目の1個だけを教わった手の相方が、読めない出現位置に入ったとした、発火直前の盤面
    fn with_mate_at_spawn(&self, board: &Board, settled: &Board) -> Option<Board> {
        let hint = self.fresh_hint().filter(|_| !self.settling)?;
        let &[cell] = hint.cells.all() else { return None };
        let mut out = self.settled;
        if cell.row != 0 || out[index(&cell)] != EMPTY || out[SPAWN] != EMPTY {
            return None;
        }
        out[index(&cell)] = cell.color;
        out[SPAWN] = if cell.color == hint.pair[0] { hint.pair[1] } else { hint.pair[0] };
        if settle(&out) != out || simulate(&out, 0).steps == 0 {
            return None;
        }
        let groups = poppable(&out);
        let explained = |i: usize| (i..CELLS).step_by(COLS).any(|b| groups[b]);
        (COLS..CELLS).all(|i| !is_color(board[i]) || settled[i] != EMPTY || explained(i)).then_some(out)
    }

    /// 点滅の直前の盤面から、演出と分かる物(消えるはずのないおじゃま・落ちてくる途中の残像)を除いた写し
    fn without_effects(&self, board: &Board, settled: &Board, taught: &Board) -> Board {
        let hint = self.placement_hint.copied().filter(|h| self.current_pair.is(&h.pair));
        let hand = hint.as_ref().map_or(&[][..], |h| h.cells.all());
        let landed = hand.len() == 2 && hand.iter().all(|c| board[index(c)] == c.color);
        let groups = poppable(taught);
        let mut out = *board;
        for i in (COLS..CELLS).filter(|&i| board[i] != EMPTY && taught[i] == EMPTY && settled[i] == EMPTY) {
            let c = i % COLS;
            let effect = if board[i] == GARBAGE {
                !(groups[i - COLS] || (i + COLS < CELLS && groups[i + COLS]) || (c > 0 && groups[i - 1]) || (c + 1 < COLS && groups[i + 1]))
            } else {
                landed && hand.iter().any(|h| h.col as usize == c && h.color == board[i])
            };
            if effect {
                out[i] = EMPTY;
            }
        }
        out
    }

    fn correct_by_taught(&self, board: &Board, settled: &Board) -> Board {
        if let Some(taught) = self.taught_board.get().filter(has_poppable) {
            let seen = self.without_effects(board, settled, &taught);
            let covers = (COLS..CELLS).all(|i| seen[i] == EMPTY || taught[i] != EMPTY);
            let differs = |c: &usize| (1..ROWS).any(|r| taught[at(r, *c)] != seen[at(r, *c)]);
            if covers && (0..COLS).filter(differs).count() <= FLASH_MAX_MISREAD {
                return taught;
            }
        }
        let mut out = *board;
        for (c, &color) in self.taught_hidden.iter().enumerate() {
            if color != EMPTY && board[c] != color && board[c] != GARBAGE && board[at(1, c)] != EMPTY {
                out[c] = color;
            }
        }
        out
    }

    fn note_placement(&mut self) {
        if let Some(hint) = self.fresh_hint() {
            self.hint_noted = true;
            hidden_of_hint(hint.cells.all()).into_iter().for_each(|h| self.pending_hidden.push(h));
        }
    }

    // ---- 見えないマス ----

    fn with_pending_hidden(&self, board: &Board, current: bool) -> Board {
        let mut pending = self.pending_hidden.all().to_vec();
        if let Some(hint) = self.fresh_hint().filter(|_| current) {
            pending.extend(hidden_of_hint(hint.cells.all()));
        }
        let mut out = *board;
        for p in pending {
            let c = p.col as usize;
            if out[c] == EMPTY && out[at(1, c)] != EMPTY && p.mate.get().is_none_or(|m| out[index(&m)] == m.color) {
                out[c] = p.color;
            }
        }
        out
    }

    fn with_placed_spawn_cells(&self, snap: &Snap, board: &Board) -> Board {
        let mut out = *board;
        let Some(hint) = self.placement_hint.copied().filter(|h| self.current_pair.is(&h.pair)) else { return out };
        for cell in hint.cells.all().iter().filter(|c| (c.row, c.col) == (1, 2)) {
            if board[SPAWN] == EMPTY && snap.cells[SPAWN] == cell.color && board[SPAWN + COLS] != EMPTY {
                out[SPAWN] = cell.color;
            }
        }
        out
    }

    fn remember_trigger(&mut self, snap: &Snap, observed: &Board) {
        if self.chain_active || self.current_pair.is_none() {
            return;
        }
        let observed = self.restore_invisible(&self.with_placed_spawn_cells(snap, observed));
        let mut added = Vec::new();
        for i in (0..CELLS).filter(|&i| self.settled[i] != observed[i]) {
            if self.settled[i] != EMPTY || !is_color(observed[i]) {
                return;
            }
            added.push(observed[i]);
        }
        if self.placed_pair().is_some_and(|p| same_colors(&added, &p)) && has_poppable(&observed) {
            self.trigger_candidate.set(BoardAt { board: observed, t: snap.t });
        }
    }

    /// 最後に置いた(置いているはずの)組ぷよ
    fn placed_pair(&self) -> Option<Pair> {
        if self.settling { self.last_placed_pair.get() } else { self.current_pair.get() }
    }

    fn with_hidden(&self, board: &Board) -> Board {
        let mut out = *board;
        for c in 0..COLS {
            if self.hidden[c] != EMPTY && board[at(1, c)] != EMPTY && board[c] == EMPTY {
                out[c] = self.hidden[c];
            }
        }
        out
    }

    fn with_expected_hidden(&self, board: &Board) -> Board {
        let mut out = *board;
        let Some(expected) = self.expected.get() else { return out };
        for c in 0..COLS {
            let below = at(1, c);
            if board[c] == EMPTY && expected[c] != EMPTY && board[below] != EMPTY && board[below] == expected[below] {
                out[c] = expected[c];
            }
        }
        out
    }

    fn restore_invisible(&self, board: &Board) -> Board {
        let mut out = self.with_pending_hidden(&self.with_hidden(board), true);
        let Some(pair) = self.placed_pair() else { return out };
        let [i] = added(&self.settled, &out)[..] else { return out };
        if !pair.contains(&out[i]) {
            return out;
        }
        let (r, c) = (i / COLS, i % COLS);
        let other = if out[i] == pair[0] { pair[1] } else { pair[0] };
        // 横の列か真上の、着地できる読めないマス
        let mut candidates: Vec<usize> = Vec::new();
        for cc in c.saturating_sub(1)..=(c + 1).min(COLS - 1) {
            let Some(land) = (0..ROWS).rev().find(|&rr| out[at(rr, cc)] == EMPTY) else { continue };
            if (land == 0 || at(land, cc) == SPAWN) && (cc != c || land + 1 == r) {
                candidates.push(at(land, cc));
            }
        }
        let hint = self.placement_hint.copied();
        if candidates.len() != 1 {
            let hinted = hint.filter(|h| h.pair == pair);
            let cells = hinted.iter().flat_map(|h| h.cells.all());
            candidates = cells.filter(|c| c.color == other && c.row >= 0 && candidates.contains(&index(c))).map(index).collect();
            if candidates.len() != 1 {
                return out;
            }
        }
        let hinted = hint.is_some_and(|h| h.cells.all().iter().any(|c| c.row >= 0 && index(c) == candidates[0]));
        if !self.placement_taught || hinted {
            out[candidates[0]] = other;
        }
        out
    }

    fn apply_hidden(&mut self, settled: &Board) -> Board {
        let mut out = *settled;
        for c in 0..COLS {
            if settled[at(1, c)] != EMPTY {
                if self.hidden[c] != EMPTY {
                    out[c] = self.hidden[c];
                }
            } else if self.chain_active {
                self.hidden[c] = EMPTY;
            }
        }
        if self.chain_active { out } else { self.with_pending_hidden(&out, false) }
    }

    fn hidden_placement_cell(&self, settled: &Board) -> Option<(usize, u8)> {
        if self.placement_taught {
            return None;
        }
        let pair = if self.settling || self.current_pair.is_none() { self.last_placed_pair.get() } else { self.current_pair.get() }?;
        let added: Vec<usize> = added(&self.settled, settled).into_iter().filter(|&i| i >= COLS).collect();
        let [i] = added[..] else { return None };
        let c = i % COLS;
        (i / COLS == 1 && settled[c] == EMPTY).then(|| (c, if settled[i] == pair[1] { pair[0] } else { pair[1] }))
    }

    fn infer_hidden_garbage(&mut self, snap: &Snap, settled: &mut Board) -> Vec<usize> {
        if self.incoming_garbage > 0 && snap.t - self.incoming_garbage_t > INCOMING_GARBAGE {
            self.incoming_garbage = 0;
        }
        if self.chain_pending_drop > 0 && snap.t - self.chain_pending_drop_t > INCOMING_GARBAGE {
            self.chain_pending_drop = 0;
        }
        if self.incoming_garbage <= 0 && self.chain_pending_drop <= 0 {
            return vec![];
        }
        let fell = |i: &usize| settled[*i] == GARBAGE && self.settled[*i] != GARBAGE;
        let added: [i32; COLS] = std::array::from_fn(|c| (1..ROWS).map(|r| at(r, c)).filter(fell).count() as i32);
        let seen: i32 = added.iter().sum();
        if seen <= 0 {
            return vec![];
        }
        let mut incoming = self.incoming_garbage;
        if incoming <= 0 && self.chain_pending_drop >= seen && self.pending_garbage == 0 {
            incoming = self.chain_pending_drop;
        }
        (self.incoming_garbage, self.chain_pending_drop) = (0, 0);
        let missing = incoming - seen;
        if missing <= 0 {
            return vec![];
        }
        let open: Vec<usize> = (0..COLS).filter(|&c| settled[at(1, c)] != EMPTY && settled[c] == EMPTY).collect();
        let base = incoming / COLS as i32;
        let mut chosen: Vec<usize> = open.iter().copied().filter(|&c| added[c] < base).collect();
        let rest = missing - chosen.len() as i32;
        // 端数を受け取りうる列
        let extra: Vec<usize> = open.iter().copied().filter(|&c| added[c] == base).collect();
        if rest > 0 && extra.len() as i32 <= rest {
            chosen.extend(extra);
        }
        chosen.sort_unstable();
        for &c in &chosen {
            settled[c] = GARBAGE;
            self.hidden[c] = GARBAGE;
        }
        chosen
    }

    pub fn with_invisible(&self, board: &Board) -> Board {
        let mut out = self.with_pending_hidden(&self.with_hidden(board), true);
        if let Some((c, color)) = self.hidden_placement_cell(&out) {
            out[c] = color;
        }
        out
    }

    // ---- 連鎖の途中 ----

    fn score_not_reached(&self, t: f64) -> bool {
        let (Some(total), Some(expected)) = (self.chain_total.get(), self.chain_expected.get()) else { return false };
        self.chain_active
            && !self.spawned_in_chain
            && total.score < expected.score
            && t - total.t.max(self.chain_last_change_t) < CHAIN_SCORE_WAIT
    }

    fn note_chain_board(&mut self, observed: &Board) {
        if self.chain_seen_prev.is(observed) && !has_unknown(observed) {
            if let Some(k) = self.chain_seen.all().iter().position(|b| b == observed) {
                self.chain_seen.remove(k); // 新しい順を保つ
            }
            self.chain_seen.push(*observed);
        }
        self.chain_seen_prev.set(*observed);
    }

    /// 見えた盤面と点数の合計から、再現が外れていれば逆算し直す。置き換えたら true
    pub fn refine_chain(&mut self, totals: &[i64]) -> bool {
        let key = [self.chain_seen.all().len() as i32, totals.len() as i32];
        if !self.chain_active || key == self.refined_with {
            return false;
        }
        self.refined_with = key;
        if let (Some(expected), Some(before)) = (self.chain_expected.get(), self.chain_before.get()) {
            if let Some((chain, board)) = infer(&before, self.chain_seen.all(), totals) {
                if self.chain_first.is_none() {
                    self.chain_first.set(First { chain: expected, before });
                }
                self.chain_expected.set(chain.into());
                self.chain_before.set(board);
                return true;
            }
            if totals_fit(expected.step_totals(), totals) {
                return false;
            }
            // 読み違えた盤面で置き換えていた時は、最初の再現に戻す
            if let Some(first) = self.chain_first.get().filter(|f| totals_fit(f.chain.step_totals(), totals)) {
                self.chain_expected.set(first.chain);
                self.chain_before.set(first.before);
                self.chain_first.clear();
                return true;
            }
        }
        let resumed = resume(self.chain_seen.all(), totals);
        let found = resumed.is_some();
        if let Some(chain) = resumed {
            self.chain_expected.set(chain.into());
        }
        found
    }

    // ---- ネクスト → 手番 ----

    fn too_early_in_chain(&self, t: f64) -> bool {
        let Some(expected) = self.chain_expected.get().filter(|_| self.chain_active) else { return false };
        // 点滅を見逃した連鎖は、1段目が終わる頃に気づく
        let steps = expected.steps - i32::from(self.chain_before_source.read() != "flash_frame");
        t - self.chain_started_t < CHAIN_STEP_MIN * steps as f64
    }

    fn is_clean_swap(&self, snap: &Snap) -> bool {
        self.turn >= 1 && !self.next1.is_none() && self.next2.is(&snap.next1) && !self.next1.is(&snap.next1) && snap.next2 != snap.next1
    }

    /// 今の枠の読みが続いた時間
    fn next_held(&self, t: f64) -> f64 {
        t - self.next_candidate_t.get().filter(|&x| x != 0.0).unwrap_or(t)
    }

    /// 開始前の枠の入れ替わりを見た
    fn note_prestart_swap(&mut self, t: f64) {
        self.next_mismatch_frames = 0;
        self.prestart_swap_t.set(t);
        self.prestart_swap_seen_t = self.next_candidate_t;
    }

    fn update_next(&mut self, snap: &Snap, events: &mut Events) {
        if !(pair_known(snap.next1) && pair_known(snap.next2)) {
            if self.next_unknown_since.is_none() {
                self.next_unknown_since.set(snap.t);
            }
            return;
        }
        let unknown_for = self.next_unknown_since.get().map_or(0.0, |since| snap.t - since);
        self.next_unknown_since.clear();
        if unknown_for >= 0.5 {
            note(events, "next_recovered", format!("unknown_for={unknown_for:.3}s"));
        }
        if self.next2.is_none() && !self.next1.is_none() {
            // 代替検出で手番を進めた後: ネクネクが読めるようになったので補う
            if self.next1.is(&snap.next1) {
                self.next2.set(snap.next2);
                self.next_candidate.set(NextSeen { first: snap.next1, second: snap.next2, frames: NEXT_STABLE_FRAMES });
            }
            return;
        }
        let same = self.next_candidate.get().filter(|c| (c.first, c.second) == (snap.next1, snap.next2));
        let frames = same.map_or(1, |c| c.frames + 1);
        self.next_candidate.set(NextSeen { first: snap.next1, second: snap.next2, frames });
        if same.is_none() {
            self.next_candidate_t.set(snap.t);
        }
        if frames < NEXT_STABLE_FRAMES && !self.is_clean_swap(snap) {
            return;
        }
        let (n1, n2) = (snap.next1, snap.next2);
        let nothing_placed = || count_puyos(&settle(&snap.cells)) == 0;
        if self.next1.is_none() {
            self.next1.set(n1);
            self.next2.set(n2);
        } else if !self.next1.is(&n1) && self.turn == 0 && nothing_placed() {
            self.prestart_swap(snap, n1, n2, events);
        } else if !self.next1.is(&n1) {
            if self.too_early_in_chain(snap.t) && self.next_held(snap.t) < SAME_PAIR_IN_CHAIN {
                return; // 連鎖の光が枠に重なった読み違いかもしれない
            }
            if !self.next2.is(&n1) {
                self.next_mismatch_frames += 1;
                if self.next_mismatch_frames < NEXT_RESYNC_FRAMES {
                    return;
                }
            }
            self.placed_by_board = false;
            let unknown = if unknown_for >= 0.5 { format!(" (ネクスト不明{unknown_for:.1}s)") } else { String::new() };
            self.advance_by_next(snap.t, n1, n2, &unknown, events);
        } else if !self.next2.is(&n2) && self.next1.get() == self.next2.get() {
            if self.turn == 0 && self.current_pair.is_none() && nothing_placed() {
                // 第1手と第2手が同じ組ぷよだと、開始の入れ替わりでネクネクだけが変わる
                self.note_prestart_swap(snap.t);
                self.prestart_first = self.next1;
                self.prestart_shifted = true;
                self.next2.set(n2);
                note(events, "next_prestart", format!(
                    "first={} next={} nextnext={} (開始前の枠の入れ替わり、同じ組ぷよ)",
                    opt_pair(self.prestart_first.get()), opt_pair(self.next1.get()), pair_text(n2),
                ));
                return;
            }
            if self.placed_by_board && !self.current_pair_placed(snap) {
                // 盤面から出現を検出済み: 枠の表示が追いついただけなので、二重に数えない
                self.next2.set(n2);
                self.placed_by_board = false;
                note(events, "next_sync", format!("nextnext={} (盤面検出済みの手番にネクスト枠が追いついた)", pair_text(n2)));
                return;
            }
            let unfinished = self.chain_active && self.chain_expected.get().is_some_and(|e| self.chain_steps < e.steps);
            if unfinished && self.next_held(snap.t) < SAME_PAIR_IN_CHAIN {
                return;
            }
            self.advance_by_next(snap.t, n1, n2, " (same-pair)", events);
        } else {
            self.next_mismatch_frames = 0;
            // 連鎖中に「次の次」だけが変わることはない(光が重なった読み違い)
            if !self.chain_active || self.next2.is_none() {
                self.next2.set(n2);
            }
        }
    }

    /// 開始前〜第1手の設置前の、枠の入れ替わり
    fn prestart_swap(&mut self, snap: &Snap, n1: Pair, n2: Pair, events: &mut Events) {
        self.note_prestart_swap(snap.t);
        if let (Some(pair), Some(spawned), Some(seen)) = (self.current_pair.get(), self.initial_spawn_t.get(), self.next_candidate_t.get())
            && seen - spawned >= FAKE_INITIAL_GAP
        {
            // 初手のずっと後に開始の入れ替わりが来た: 開始前の画面を初手と読んでいた
            note(events, "initial_reset", format!(
                "{} を初手とした検出({spawned:.2}s)を取り消します(開始の枠の入れ替わりがその{:.1}秒後)", pair_text(pair), seen - spawned,
            ));
            self.current_pair.clear();
            self.initial_pair_pending = false;
            self.initial_candidate.clear();
            self.initial_spawn_t.clear();
        }
        if self.current_pair.is_none() {
            self.prestart_first = self.next1;
            self.prestart_shifted = self.next2.is(&n1);
        }
        self.next1.set(n1);
        self.next2.set(n2);
        note(events, "next_prestart", format!(
            "first={} next={} nextnext={} (開始前の枠の入れ替わり)", opt_pair(self.prestart_first.get()), pair_text(n1), pair_text(n2),
        ));
    }

    /// 枠の入れ替わりで手番を進める
    fn advance_by_next(&mut self, t: f64, n1: Pair, n2: Pair, why: &str, events: &mut Events) {
        self.next_mismatch_frames = 0;
        self.note_placement();
        self.last_placed_pair = self.current_pair;
        self.current_pair = self.next1;
        self.next1.set(n1);
        self.next2.set(n2);
        self.turn += 1;
        self.initial_pair_pending = false;
        self.begin_settling(t);
        let skips = std::mem::take(&mut self.covered_skips);
        let covered = if skips >= 10 { format!(" (演出で未読{skips}フレーム)") } else { String::new() };
        note(events, "spawn", format!("{}{why}{covered}", self.turn_text()));
    }

    fn turn_text(&self) -> String {
        format!(
            "turn={} current={} next={} nextnext={}",
            self.turn, opt_pair(self.current_pair.get()), opt_pair(self.next1.get()), opt_pair(self.next2.get()),
        )
    }

    /// settled が「確定盤面+操作中の組ぷよの2個」か
    fn is_placed(&self, settled: &Board) -> bool {
        let colors: Vec<u8> = added(&self.settled, settled).into_iter().map(|i| settled[i]).collect();
        self.current_pair.get().is_some_and(|p| same_colors(&colors, &p)) && !lost_any(&self.settled, settled)
    }

    fn current_pair_placed(&self, snap: &Snap) -> bool {
        self.is_placed(&settle(&drop_top_eyeless(&clear_spawn(&snap.cells), &snap.eyeless)))
    }

    fn diag_spawn_wait(&mut self, snap: &Snap, settled: &Board, events: &mut Events, watching: bool) {
        if self.chain_active || count_puyos(settled) < count_puyos(&self.settled) + 2 {
            self.spawn_wait_since.clear();
            return;
        }
        if self.spawn_wait_since.is_none() {
            self.spawn_wait_since.set(snap.t);
            (self.spawn_wait_frames, self.spawn_wait_logged) = (0, 0);
        }
        self.spawn_wait_frames += 1;
        let waited = snap.t - self.spawn_wait_since.get().unwrap_or(snap.t);
        if waited < SPAWN_WAIT_DIAG || self.spawn_wait_logged >= SPAWN_WAIT_DIAG_MAX || self.spawn_wait_frames % SPAWN_WAIT_DIAG_EVERY != 0 {
            return;
        }
        self.spawn_wait_logged += 1;
        let added = sorted_by_name(added(&self.settled, settled).into_iter().map(|i| settled[i]).collect());
        let floating = sorted_by_name(floating(&snap.cells, settled).into_iter().filter(|&c| is_color(c)).collect());
        let candidate = |c: NextSeen| format!("({}, {}, {})", pair_text(c.first), pair_text(c.second), c.frames);
        let elapsed = |c: BoardAt| format!("{:?}", format!("{:.2}", snap.t - c.t).parse::<f64>().unwrap_or(0.0));
        note(events, "spawn_wait", format!(
            "#{} 着地から{waited:.2}s 枠の読み={},{} 覚えている現在={} 次={} 次々={} 枠の候補={} 枠不明から={} 演出で覆い={} \
             | 代替検出: 増えた={}(現在の2色={}) 消えた={} 浮いている={} 候補の経過={} 連鎖監視={} 連鎖後の待ち={} 盤面検出済み={}",
            self.spawn_wait_logged, pair_text(snap.next1), pair_text(snap.next2), opt_pair(self.current_pair.get()),
            opt_pair(self.next1.get()), opt_pair(self.next2.get()), or_none(self.next_candidate.get(), candidate),
            or_none(self.next_unknown_since.get(), |t| format!("{t:?}")), yes_no(is_covered(&clear_spawn(&snap.cells), &snap.eyeless)),
            names(&added), or_none(self.current_pair.get(), |p| names(&sorted_by_name(p.to_vec()))), yes_no(lost_any(&self.settled, settled)),
            names(&floating), or_none(self.placed_candidate.get(), elapsed), yes_no(watching), yes_no(self.await_spawn_after_chain),
            yes_no(self.placed_by_board),
        ));
    }

    fn detect_placement_without_next(&mut self, snap: &Snap, settled: &Board, events: &mut Events) {
        let (false, Some(next1)) = (self.current_pair.is_none(), self.next1.get()) else {
            self.placed_candidate.clear();
            return;
        };
        let next_known = self.next_unknown_since.is_none();
        // おじゃまが降っている間と、枠が変われば必ず分かる時は、盤面から判定しない
        if self.garbage_still_falling(snap, settled) || (next_known && !self.next2.is(&next1)) {
            self.placed_candidate.clear();
            self.same_pair_wait.clear();
            self.same_pair_prev_placed.clear();
            return;
        }
        let placed_now = self.is_placed(settled);
        if next_known {
            // 同じ組ぷよが3組以上続く: 置いた組ぷよが入った盤面を起点に、次の組ぷよが見えたフレームを数える
            self.placed_candidate.clear();
            if lost_any(&self.settled, settled) {
                self.same_pair_wait.clear();
                return;
            }
            let seen_before = self.same_pair_prev_placed.is(settled);
            self.same_pair_prev_placed.put(placed_now.then_some(*settled));
            let mut wait = self.same_pair_wait.get();
            if placed_now && seen_before && wait.is_none_or(|w| w.board != *settled) {
                wait = Some(PairWait { board: *settled, t: snap.t, seen: 0 });
            }
            let Some(mut wait) = wait else { return };
            if effect_over_spawn(&snap.cells) {
                wait.seen = 0;
            } else if new_pair_seen(&snap.cells, settled, &wait.board, next1, &snap.eyeless) {
                wait.seen += 1;
            }
            self.same_pair_wait.set(wait);
            if snap.t - wait.t < SAME_PAIR_FALLBACK || wait.seen < SAME_PAIR_EVIDENCE_FRAMES {
                return;
            }
            self.same_pair_wait.clear();
        } else {
            if !placed_now {
                self.placed_candidate.clear();
                return;
            }
            let Some(candidate) = self.placed_candidate.get().filter(|c| c.board == *settled) else {
                self.placed_candidate.set(BoardAt { board: *settled, t: snap.t });
                return;
            };
            if snap.t - candidate.t < PLACEMENT_FALLBACK {
                return;
            }
        }
        self.advance_by_board(snap, events, next_known, "盤面から設置を検出");
    }

    fn garbage_still_falling(&self, snap: &Snap, settled: &Board) -> bool {
        if self.incoming_garbage <= 0 || snap.t - self.incoming_garbage_t > INCOMING_GARBAGE {
            return false;
        }
        let count = |b: &Board| count_garbage(visible(b));
        !(count(settled) > count(&self.settled) && count(&snap.cells) == count(settled))
    }

    fn detect_same_pair_spawn_after_chain(&mut self, snap: &Snap, settled: &Board, events: &mut Events) {
        let same = self.next1.get().filter(|n| self.next2.is(n));
        let waiting = !self.chain_active && !self.current_pair.is_none() && self.next_unknown_since.is_none();
        let seen = waiting && same.is_some_and(|n| new_pair_seen(&snap.cells, settled, &self.settled, n, &snap.eyeless));
        self.after_chain_evidence = if seen { self.after_chain_evidence + 1 } else { 0 };
        if self.after_chain_evidence < SAME_PAIR_EVIDENCE_FRAMES {
            return;
        }
        self.after_chain_evidence = 0;
        self.advance_by_board(snap, events, true, "連鎖の後、同じ組ぷよが続き枠が変わらないので新しい組ぷよが見えたことで検出");
    }

    /// 枠がまだ前の表示のまま手番を進めた時の、ネクストとネクネク
    fn shift_next(&mut self, snap: &Snap) {
        let old = self.next2.get();
        self.next1.put(old);
        self.next2.put(old.filter(|&o| snap.next1 == o && pair_known(snap.next2)).map(|_| snap.next2));
        self.placed_by_board = true;
    }

    fn advance_by_board(&mut self, snap: &Snap, events: &mut Events, next_known: bool, source: &str) {
        self.placed_candidate.clear();
        self.initial_pair_pending = false;
        self.note_placement();
        self.last_placed_pair = self.current_pair;
        self.current_pair = self.next1;
        let why = if next_known {
            self.shift_next(snap);
            format!("ネクスト枠は {},{} のまま", pair_text(snap.next1), pair_text(snap.next2))
        } else {
            self.next1 = self.next2;
            self.next2.clear();
            format!("ネクスト不明{:.1}s", snap.t - self.next_unknown_since.get().unwrap_or(snap.t))
        };
        self.turn += 1;
        self.begin_settling(snap.t);
        let skips = std::mem::take(&mut self.covered_skips);
        let covered = if skips >= 10 { format!(" 演出で未読{skips}フレーム") } else { String::new() };
        note(events, "spawn", format!("{} ({source}: {why}{covered})", self.turn_text()));
    }

    /// 見落としていた出現を補い、turn 手番まで進める
    pub fn catch_up(&mut self, snap: &Snap, turn: i32, pair: Pair) -> Events {
        self.placed_candidate.clear();
        self.initial_pair_pending = false;
        self.note_placement();
        self.last_placed_pair = self.current_pair;
        self.current_pair.set(pair);
        self.next1.set(snap.next1);
        self.next2.set(snap.next2);
        self.next_candidate.set(NextSeen { first: snap.next1, second: snap.next2, frames: NEXT_STABLE_FRAMES });
        self.next_mismatch_frames = 0;
        self.placed_by_board = false;
        let before = std::mem::replace(&mut self.turn, turn);
        self.begin_settling(snap.t);
        vec![Event { kind: "spawn", detail: format!("{} (教わった手で、手番{before} から直した)", self.turn_text()) }]
    }

    fn begin_settling(&mut self, t: f64) {
        self.settling = true;
        self.settling_since = t;
        self.spawn_wait_since.clear();
        self.same_pair_wait.clear();
        self.same_pair_prev_placed.clear();
        self.await_spawn_after_chain = false;
        self.loss_candidate.clear();
        if self.chain_active {
            // 連鎖の途中の出現: 連鎖の状態は消さず、終わりの取り込みで見込みの待ちをしない
            self.spawned_in_chain = true;
            self.spawned_in_chain_t = t;
            return;
        }
        self.trigger_candidate.clear();
        self.chain_bonus = false;
        self.chain_steps = 0;
        self.chain_expected.clear();
        self.last_chain_step_t = -1.0;
        self.observed.clear();
        self.observed_candidate.clear();
        self.observed_since = t;
    }

    // ---- 盤面 ----

    fn update_board(&mut self, snap: &Snap, events: &mut Events) {
        if self.chain_active && self.spawned_in_chain {
            let result = self.chain_expected.get().filter(|e| count_puyos(&e.last) > 0);
            let finished = result.filter(|e| self.chain_steps == e.steps && self.spawned_in_chain_t - self.last_chain_step_t >= SPAWN_AFTER_STEP_MIN);
            let end = if let Some(e) = finished {
                Some((e.last, "chain_result"))
            } else if snap.t - self.spawned_in_chain_t >= SPAWNED_CHAIN_FORCE_END {
                Some((result.map(|e| e.last).or(self.observed_cells.get()).unwrap_or(self.settled), "spawned_in_chain"))
            } else {
                None
            };
            if let Some((board, reason)) = end {
                self.take_in(snap, board, events, reason);
                // 相手の連鎖では、終わりを待つ間に降ったおじゃまを取り込むまで続ける
                self.settling |= self.rival;
                return;
            }
        }
        let mut cells = clear_spawn(&snap.cells);
        let covered = is_covered(&cells, &snap.eyeless);
        self.last_unknown = covered || has_blocking_unknown(&cells);
        self.last_raw.set(cells);
        if covered {
            match self.covered_since.get() {
                None => self.covered_since.set(snap.t),
                Some(since) => {
                    let long = snap.t - since >= ALL_CLEAR_CUTIN;
                    if !self.all_clear && self.turn >= 1 && long && ALL_CLEAR_CUTIN_PUYOS.contains(&self.settled_count) {
                        self.all_clear_pending = true;
                    }
                }
            }
        } else {
            self.covered_since.clear();
        }
        if self.last_unknown {
            self.loss_candidate.clear();
            self.observed_candidate.clear();
            return;
        }
        // 連鎖中は除く: 消える途中のぷよは、泡になって目が無くなる
        if !self.chain_active {
            cells = drop_top_eyeless(&cells, &snap.eyeless);
        }
        let settled = settle(&cells);
        if std::mem::take(&mut self.all_clear_pending) && count_puyos(&settled) <= ALL_CLEAR_AFTER_MAX_PUYOS {
            self.all_clear = true;
            note(events, "all_clear", "(カットインから推定)".into());
        }
        self.observed_count = count_puyos(&settled);
        self.observed_cells.set(settled);
        self.observed_cells_eyed.set(settle(&std::array::from_fn(|i| if snap.eyeless[i] { EMPTY } else { cells[i] })));
        self.floating_now = floating(&cells, &settled);

        if self.current_pair.is_none() && !self.detect_start_by_axis(snap, &settled, events) {
            self.infer_current_pair(snap, &settled, events);
        }
        if self.chain_active {
            self.note_chain_board(&settled);
        }
        self.remember_trigger(snap, &settled);
        if self.detect_flash(snap, &settled, events) {
            return;
        }
        if !self.settling {
            let watching = self.watch_unannounced_chain(snap, &settled);
            self.diag_spawn_wait(snap, &settled, events, watching);
            if !watching {
                if self.await_spawn_after_chain {
                    self.detect_same_pair_spawn_after_chain(snap, &settled, events);
                } else {
                    self.detect_placement_without_next(snap, &settled, events);
                }
                return;
            }
        }

        let settled = strip_moving_pair(&settled, &self.settled, self.current_pair.get());
        let settled = self.apply_hidden(&settled);
        // 先読みが当たった: 1フレームでも一致すれば取り込む
        if let Some(expected) = self.expected.get()
            && !self.chain_active
            && visible(&settled) == visible(&expected)
            && !self.observed_candidate.is_none()
        {
            self.take_in(snap, expected, events, "expected");
            return;
        }
        let frames = self.observed_candidate.get().filter(|c| c.board == settled).map_or(1, |c| c.frames + 1);
        self.observed_candidate.set(Held { board: settled, frames });
        if frames < OBSERVED_STABLE_FRAMES {
            return;
        }
        if self.observed.is(&settled) {
            self.settled_board_held(snap, settled, events);
        } else {
            self.settled_board_changed(snap, &cells, settled, events);
        }
    }

    /// 2フレーム続けて見えた盤面が、前と違う
    fn settled_board_changed(&mut self, snap: &Snap, cells: &Board, settled: Board, events: &mut Events) {
        let count = count_puyos(&settled);
        let min_loss = if self.await_spawn_after_chain && !self.chain_active { UNANNOUNCED_MIN_LOSS } else { CHAIN_MIN_DECREASE };
        let decreased = count <= self.settled_count - min_loss;
        if !self.chain_active && decreased && self.garbage_only_loss(snap, cells, events) {
            self.observed_candidate.clear();
            return;
        }
        self.observed.set(settled);
        self.observed_since = snap.t;
        if decreased && !self.chain_active && self.raised_baseline_poppable.is(&false) && count >= count_puyos(&self.settled) {
            // 一時的な見かけの増加が消えただけなので、基準を戻す
            self.settled_count = count;
            self.raised_baseline_poppable.clear();
            return;
        }
        if decreased {
            if !self.chain_active {
                self.start_chain_by_loss(snap.t, events);
            }
            let dropped = self.settled_count - count;
            self.chain_dropped += dropped;
            if count_puyos(&floating(cells, &settled)) == 0 {
                self.chain_observed.set(settled);
            }
            if snap.t - self.last_chain_step_t > CHAIN_STEP_MERGE {
                self.chain_steps += 1;
                self.chain_step_drops.push(dropped);
            } else if let Some(last) = self.chain_step_drops.all_mut().last_mut() {
                *last += dropped; // 点滅で合流した段
            }
            note(events, "chain_step", format!("chain={} puyos {}->{count}", self.chain_steps, self.settled_count));
            self.last_chain_step_t = snap.t;
            self.chain_last_change_t = snap.t;
            self.settled_count = count;
            return;
        }
        if self.chain_active {
            return;
        }
        let simple = count == self.settled_count + 2
            && count_garbage(&settled) == count_garbage(&self.settled)
            && self.pending_garbage == 0
            && !has_poppable(&settled);
        if simple {
            self.take_in(snap, settled, events, "simple");
        } else if self.garbage_landed_reason(&settled).is_none() {
            self.take_in(snap, settled, events, "garbage");
        } else if count > self.settled_count {
            // 設置後(消去前)の盤面。連鎖の減少は、ここを基準に数える
            self.settled_count = count;
            self.raised_baseline_poppable.set(has_poppable(&settled));
        }
    }

    /// 点滅を見ないまま、ぷよが減ったのを見て連鎖を始める
    fn start_chain_by_loss(&mut self, t: f64, events: &mut Events) {
        self.begin_chain(t);
        let trigger = self.trigger_candidate.get().filter(|c| (0.0..=TRIGGER_CANDIDATE_MAX_AGE).contains(&(t - c.t)));
        let (before, source, whole) = if let Some(taught) = self.taught_board.get().filter(has_poppable) {
            (taught, "taught_placement", true)
        } else if let Some(trigger) = trigger {
            (trigger.board, "observed_trigger_candidate", true)
        } else {
            (self.settled, "settled_without_trigger", has_poppable(&self.settled))
        };
        self.chain_before.set(before);
        self.chain_before_source.write(source);
        self.chain_expected.put(whole.then(|| simulate(&before, 0).into()));
        self.trigger_candidate.clear();
        let mut text = self.bonus_note().to_string();
        if self.await_spawn_after_chain {
            text += "(spawn無しで検出)";
        }
        if let Some(e) = self.chain_expected.get() {
            text += &format!("(引き金込み盤面から再現 {}連鎖 {}点)", e.steps, commas(e.score));
        }
        note(events, "chain_start", text);
    }

    /// 前と同じ盤面が続いている
    fn settled_board_held(&mut self, snap: &Snap, settled: Board, events: &mut Events) {
        let since = snap.t - self.observed_since;
        if !self.chain_active && self.settling && count_garbage(&settled) > count_garbage(&self.settled) {
            match self.garbage_landed_reason(&settled) {
                None => return self.take_in(snap, settled, events, "garbage"),
                Some(why) => self.last_garbage_wait.write(&why),
            }
        }
        if since < SETTLE || self.score_not_reached(snap.t) {
            return;
        }
        if self.rival
            && self.chain_active
            && !self.spawned_in_chain
            && (settled[at(2, 2)] != EMPTY || has_poppable(&settled) || self.fewer_than_chain_result(&settled))
            && snap.t - self.chain_last_change_t.max(self.chain_scored_t) < RIVAL_CHAIN_QUIET
        {
            return;
        }
        self.last_poppable = has_poppable(&settled);
        let spawned = self.chain_active && self.spawned_in_chain && since >= SPAWNED_CHAIN_QUIET;
        if self.last_poppable && !spawned {
            let from = self.poppable_since.get().unwrap_or(self.observed_since);
            self.poppable_since.set(from);
            if since < POPPABLE_MAX_WAIT && snap.t - from < POPPABLE_MAX_WAIT {
                return; // まだ消える
            }
        } else {
            self.poppable_since.clear();
        }
        if let Some(expected) = self.chain_expected.get()
            && self.chain_active
            && !(spawned || (self.rival && self.spawned_in_chain))
            && count_colored(visible(&settled)) > count_colored(visible(&expected.last))
            && !landed_on(&expected.last, &settled)
        {
            let remaining = (expected.steps - self.chain_steps).max(0);
            if snap.t - self.chain_last_change_t < CHAIN_EXPECTED_MAX_WAIT.max(remaining as f64 * CHAIN_EXPECTED_PER_STEP) {
                return; // まだ連鎖の途中
            }
            let indent = " ".repeat(15);
            note(events, "chain_expected_gave_up", format!(
                "再現 {}連鎖 {}点(段ごと {:?}) / 観測 {}段(段ごと {:?}) 由来={}\n           再現の結果:\n{}\n           見えている盤面:\n{}",
                expected.steps, commas(expected.score), expected.step_cleared(), self.chain_steps, self.chain_step_drops.all(),
                self.chain_before_source.read(), text(&expected.last, &indent), text(&settled, &indent),
            ));
            self.chain_expected.clear();
        }
        self.take_in(snap, settled, events, "stable");
    }

    fn fewer_than_chain_result(&self, settled: &Board) -> bool {
        let fewer = |e: Replay| count_colored(visible(settled)) < count_colored(visible(&e.last));
        count_puyos(settled) > 0 && self.chain_expected.get().is_some_and(fewer)
    }

    fn garbage_only_loss(&mut self, snap: &Snap, cells: &Board, events: &mut Events) -> bool {
        let gone: Vec<usize> = (COLS..CELLS).filter(|&i| i != SPAWN && self.settled[i] != EMPTY && cells[i] == EMPTY).collect();
        if gone.is_empty() || gone.iter().any(|&i| self.settled[i] != GARBAGE) {
            self.garbage_only_loss_since.clear();
            return false;
        }
        let since = self.garbage_only_loss_since.get().unwrap_or_else(|| {
            let place = |i: &usize| format!("{}段目{}列目", ROWS - i / COLS, i % COLS + 1);
            let places = gone.iter().take(6).map(place).collect::<Vec<_>>().join("、");
            note(events, "garbage_misread", format!("空に見えたのがおじゃまだけなので連鎖とみなさない({places})"));
            snap.t
        });
        let long = snap.t - since >= GARBAGE_ONLY_LOSS_MAX;
        // 通した後は、同じ状態が続く間、もう止めない
        self.garbage_only_loss_since.set(if long { f64::NEG_INFINITY } else { since });
        !long
    }

    /// 設置の2個とおじゃまが降り終わった盤面なら None。そうでなければ、まだ取り込めない理由
    fn garbage_landed_reason(&self, settled: &Board) -> Option<String> {
        if count_garbage(settled) <= count_garbage(&self.settled) {
            return Some("おじゃまが増えていない".into());
        }
        let more = count_colored(settled) - count_colored(&self.settled);
        if more != 2 {
            return Some(format!("色ぷよが{more:+}個(設置の2個と合わない)"));
        }
        if has_poppable(settled) {
            return Some("消える組がある".into());
        }
        if self.floating_now.contains(&GARBAGE) {
            return Some("落下中のおじゃまがある".into());
        }
        let floating = count_colored(&self.floating_now);
        (floating > 2).then(|| format!("浮いている色が{floating}個"))
    }

    fn take_in(&mut self, snap: &Snap, mut settled: Board, events: &mut Events, reason: &str) {
        let mut reason = reason.to_string();
        self.spawned_in_chain = false;
        if !self.chain_active {
            // 置いた手の13段目のぷよを、おじゃまの推定より先に記憶へ移す
            let base = self.with_hidden(&settled);
            for c in 0..COLS {
                if settled[at(1, c)] == EMPTY {
                    self.hidden[c] = EMPTY;
                }
            }
            settled = self.with_pending_hidden(&base, false);
            for c in 0..COLS {
                if settled[c] != EMPTY {
                    self.hidden[c] = settled[c];
                }
            }
        }
        self.pending_hidden.clear();
        if reason == "expected" {
            // 期待盤面で空の13段目でも、記憶にあるものは残す
            for c in 0..COLS {
                if settled[c] != EMPTY || settled[at(1, c)] == EMPTY {
                    self.hidden[c] = settled[c];
                }
            }
            settled[..COLS].copy_from_slice(&self.hidden);
        } else if !self.chain_active
            && let Some((c, color)) = self.hidden_placement_cell(&settled)
        {
            self.hidden[c] = color;
            settled[c] = color;
        }
        let mut hidden_garbage = vec![];
        if !self.chain_active {
            hidden_garbage = self.infer_hidden_garbage(snap, &mut settled);
        } else if let Some(e) = self.chain_expected.get().filter(|e| e.steps >= self.chain_steps) {
            // 連鎖の終わり: 13段目も落ちたので、再現した連鎖後の盤面の13段目を記憶にする
            self.hidden = std::array::from_fn(|c| if settled[at(1, c)] != EMPTY { e.last[c] } else { EMPTY });
            settled[..COLS].copy_from_slice(&self.hidden);
        }
        let (garbage_before, garbage_after) = (count_garbage(&self.settled), count_garbage(&settled));
        let mut placed_initial = false;
        if let Some(pair) = self.current_pair.get().filter(|_| self.initial_pair_pending) {
            let colors: Vec<u8> = added(&self.settled, &settled).into_iter().map(|i| settled[i]).collect();
            placed_initial = same_colors(&colors, &pair);
            self.initial_pair_pending = false;
        }
        if !self.chain_active {
            self.carry += drop_rows(&self.settled, &settled).unwrap_or(0);
        }
        let before = std::mem::replace(&mut self.settled, settled);
        self.last_take_in_t = snap.t;
        self.last_take_in_reason.write(&reason);
        self.poppable_since.clear();
        self.settled_count = count_puyos(&settled);
        self.raised_baseline_poppable.clear();
        self.recent_boards.clear();
        self.settling = false;
        self.expected.put(self.chain_active.then_some(settled));
        if self.chain_active {
            if let Some(why) = self.end_chain(&before, &settled, events) {
                reason = why;
            }
        }
        if garbage_after > garbage_before {
            let mut text = String::new();
            let wait = self.last_garbage_wait.read();
            if reason == "stable" && !wait.is_empty() {
                text = format!("(安定待ちで取り込み: {wait})");
            }
            if !hidden_garbage.is_empty() {
                let cols = hidden_garbage.iter().map(|c| format!("{}列", c + 1)).collect::<Vec<_>>().join("・");
                text += &format!("(13段目に {} 個と推定: {cols})", hidden_garbage.len());
            }
            note(events, "garbage_rise", format!("garbage {garbage_before}->{garbage_after}{text}"));
        }
        self.last_garbage_wait.clear();
        if placed_initial && !self.next1.is_none() {
            // 開始時に推定した組ぷよが置かれた: 枠が変わっていなくても手番を進める
            self.note_placement();
            self.last_placed_pair = self.current_pair;
            self.current_pair = self.next1;
            self.shift_next(snap);
            self.turn += 1;
            note(events, "spawn", format!(
                "{} (開始時の組ぷよが置かれた: 枠は {},{} のまま)", self.turn_text(), pair_text(snap.next1), pair_text(snap.next2),
            ));
        }
        if !self.current_pair.is_none() && !self.await_spawn_after_chain {
            note(events, "turn_ready", format!("turn={} puyos={} ({reason})", self.turn, self.settled_count));
        }
    }

    /// 連鎖の終わり。盤面が空なのに全消しと決められない時は、その理由
    fn end_chain(&mut self, before: &Board, settled: &Board, events: &mut Events) -> Option<String> {
        self.chain_active = false;
        self.chain_bonus = false;
        let expected = self.chain_expected.get();
        let mut why = None;
        if self.settled_count == 0 {
            // 負けの時も盤面が一気に消えるので、再現の結果も空の時だけ全消しにする
            if expected.is_some_and(|e| e.steps >= 1 && count_puyos(&e.last) == 0) {
                self.all_clear = true;
                note(events, "all_clear", String::new());
            } else {
                let reason = expected.map_or("発火直前盤面を再現できない".into(), |e| format!("再現後に{}個残る", count_puyos(&e.last)));
                note(events, "all_clear_unconfirmed", format!("盤面は空だが全消しにしない({reason}。負け・試合終了の可能性)"));
                why = Some(reason);
            }
        }
        let rows = self.chain_before.get().and_then(|b| drop_rows(before, &b)).unwrap_or(0);
        self.carry = expected.map_or(0, |e| (self.carry + rows + e.score).rem_euclid(self.target_point.max(1)));
        let detail = match expected.filter(|e| e.steps >= self.chain_steps || landed_on(&e.last, settled)) {
            Some(e) => {
                (self.chain_steps, self.chain_score) = (e.steps, e.score);
                format!("chain={} dropped={} score={} (再現)", e.steps, self.chain_dropped, e.score)
            }
            None => {
                self.chain_score = 0;
                format!("chain={} dropped={}", self.chain_steps, self.chain_dropped)
            }
        };
        self.chain_expected.clear();
        note(events, "chain_end", detail);
        why
    }

    // ---- 試合の始まり ----

    fn recent_swap(&self, t: f64) -> bool {
        self.prestart_swap_t.get().is_some_and(|s| t - s <= START_SWAP_RECENT)
    }

    fn detect_start_by_axis(&mut self, snap: &Snap, settled: &Board, events: &mut Events) -> bool {
        if self.turn != 0 || self.next1.is_none() || count_puyos(settled) != 0 {
            return false;
        }
        let shown = (0..3).map(|r| at(r, 2)).find(|&i| is_color(snap.cells[i]) && !snap.eyeless[i]);
        let Some(color) = shown.map(|i| snap.cells[i]) else {
            self.start_axis_candidate.clear();
            self.spawn_color_since.clear();
            return false;
        };
        let since = self.spawn_color_since.get().filter(|s| s.color == color).map_or(snap.t, |s| s.t);
        self.spawn_color_since.set(ColorSince { color, t: since });
        let frames = self.start_axis_candidate.get().filter(|c| c.color == color).map_or(1, |c| c.frames + 1);
        self.start_axis_candidate.set(ColorHeld { color, frames });
        if frames < START_AXIS_FRAMES {
            return false;
        }
        let recent = self.recent_swap(snap.t);
        if let Some(swap) = self.prestart_swap_t.get().filter(|_| recent) {
            let seen = self.prestart_swap_seen_t.get().filter(|&s| s != 0.0).unwrap_or(swap);
            if since < swap.min(seen) - 1e-9 {
                return false; // 入れ替わりより前から見えていた色
            }
        } else if snap.t - since > START_SWAP_RECENT {
            return false;
        }
        let seen = visible_start_pair(snap);
        let (first, next1, next2) = (self.prestart_first.get(), self.next1.get(), self.next2.get());
        // (根拠, 枠の読みか, 初手, ネクスト, ネクネク)
        let mut options: Vec<(&str, bool, Option<Pair>, Option<Pair>, Option<Pair>)> = Vec::new();
        if recent && first.is_some() {
            options.push(("直前の入れ替わりで枠から消えた組", true, first, next1, next2));
        }
        if let Some(h) = self.start_hint.copied() {
            options.push(("相手の初手と同じ", false, h.current.get(), h.next1.get(), h.next2.get()));
        }
        if !recent && seen.is_some() {
            if seen == next1 {
                options.push(("枠の第1手", false, next1, next2, None));
            } else {
                options.push(("見えた2個(枠の第1手は2手目)", false, seen, next1, next2));
            }
        }
        for (source, framed, current, next1, next2) in options {
            let Some(pair) = current else { continue };
            let agrees = seen.map_or(pair[1] == color, |s| pair == s);
            if !agrees && !framed {
                continue;
            }
            let doubt = match seen {
                _ if agrees => String::new(),
                Some(s) => format!("(見えた2個は {})", pair_text(s)),
                None => format!("(出現位置の色の読みは {})", name(color)),
            };
            self.current_pair.set(pair);
            self.next1.put(next1);
            self.next2.put(next2);
            self.start_axis_candidate.clear();
            self.initial_candidate.clear();
            self.prestart_first.clear();
            self.initial_pair_pending = true;
            self.initial_spawn_t.set(snap.t);
            self.settling = false;
            self.settled_count = 0;
            note(events, "spawn", format!("{} (initial: 3列目に軸ぷよが出現、{source}{doubt})", self.turn_text()));
            note(events, "turn_ready", format!("turn={} puyos=0 (initial)", self.turn));
            return true;
        }
        false
    }

    fn infer_current_pair(&mut self, snap: &Snap, settled: &Board, events: &mut Events) {
        let loose = floating(&snap.cells, settled);
        let colored: Vec<usize> = (0..CELLS).filter(|&i| is_color(loose[i]) && !snap.eyeless[i]).collect();
        let [a, b] = colored[..] else { return };
        let ((r1, c1), (r2, c2)) = ((a / COLS, a % COLS), (b / COLS, b % COLS));
        if !((r1 == r2 && c2 - c1 == 1) || (c1 == c2 && r2 - r1 == 1)) {
            return;
        }
        let (k1, k2) = (loose[a], loose[b]);
        let sorted = sorted_by_name(vec![k1, k2]);
        let colors: Pair = [sorted[0], sorted[1]];
        let first = self.prestart_first.get();
        // 直前の入れ替わりで枠から消えた組と1色同じなら、枠の読みを信じる
        let shares = first.is_some_and(|f| f.iter().any(|c| colors.contains(c)));
        let matches = first.is_some_and(|f| same_colors(&f, &colors));
        let framed = matches || (self.recent_swap(snap.t) && shares);
        let confirmed = self.start_confirmed && framed;
        if !confirmed {
            let Some(c) = self.initial_candidate.get().filter(|c| c.colors == colors && snap.t - c.t <= INITIAL_CANDIDATE_MAX_AGE) else {
                self.initial_candidate.set(InitialSeen { colors, row: r1 as i32, col: c1 as i32, t: snap.t });
                return;
            };
            if r1 as i32 <= c.row && c1 as i32 == c.col {
                return; // まだ動いていない
            }
        }
        self.initial_candidate.clear();
        // 縦なら上が子。横なら軸が分からないので、仮に左を軸とする
        let seen: Pair = if c1 == c2 { [k1, k2] } else { [k2, k1] };
        let (pair, mut text) = match first {
            Some(f) if matches => (f, "initial: 開始前の枠の第1手と一致".to_string()),
            Some(f) if framed || (shares && self.prestart_shifted) => (f, format!("initial: 開始前の枠の第1手(出現の読みは {})", pair_text(seen))),
            _ => (seen, "initial".to_string()),
        };
        if confirmed {
            text += "、対戦開始を確認済みなので動くのを待たない";
        }
        self.current_pair.set(pair);
        self.prestart_first.clear();
        self.initial_pair_pending = true;
        self.initial_spawn_t.set(snap.t);
        note(events, "spawn", format!("turn={} current={} ({text})", self.turn, pair_text(pair)));
        if !self.next1.is_none() && count_puyos(settled) == 0 {
            self.settling = false;
            self.settled_count = 0;
            note(events, "turn_ready", format!("turn={} puyos=0 (initial)", self.turn));
        }
    }

    // ---- 予告 ----

    fn update_pending(&mut self, snap: &Snap, events: &mut Events) {
        let (now, before) = (snap.pending_garbage, self.pending_garbage);
        let Some(candidate) = self.pending_candidate.get().filter(|c| c.value == now) else {
            self.pending_candidate.set(PendingSeen { value: now, t: snap.t });
            return;
        };
        if snap.t - candidate.t < PENDING_STABLE || now == before {
            return;
        }
        if now > before {
            // 読みの揺れと見分けられないので、貯めた数は捨てる
            (self.incoming_garbage, self.chain_pending_drop) = (0, 0);
        } else if self.chain_active {
            (self.chain_pending_drop, self.chain_pending_drop_t) = (before - now, snap.t);
        } else {
            (self.incoming_garbage, self.incoming_garbage_t) = (before - now, snap.t);
        }
        self.pending_garbage = now;
        note(events, "pending", format!("pending={now}"));
    }
}

/// 再現した連鎖後の盤面 last の上に、次の組ぷよ(色ぷよ2個まで)やおじゃまが乗っただけか
fn landed_on(last: &Board, settled: &Board) -> bool {
    (1..ROWS).all(|r| row_of(last, r).iter().zip(row_of(settled, r)).all(|(&l, &s)| l == EMPTY || l == s))
        && count_colored(visible(settled)) - count_colored(visible(last)) <= 2
}

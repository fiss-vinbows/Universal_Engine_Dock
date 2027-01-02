//! 盤面の画像 → マスごとの種類(Python 版は vision/board_reader.py と vision/template_matcher.py。値の根拠もそちらにある)。

use crate::image::{Image, MIN_PIECE_CHROMA, Patch, Rgb};

/// マスの値。0〜6 はミノ(I O T S Z J L)
pub type Cell = u8;
pub const PIECES: usize = 7;
pub const GARBAGE: Cell = 7;
/// ブロックはあるが種類が分からない
pub const UNKNOWN: Cell = 8;
pub const EMPTY: Cell = 9;

/// 枠線を避けるために、マスの端から除く割合
const CELL_MARGIN_RATIO: f64 = 0.15;
/// 見本との色の距離の2乗がこれ未満の画素を「一致」とする
const MATCH_DISTANCE_SQ: i32 = 60 * 60;
/// 一致した画素の割合がこれ以上なら、その見本の種類とする
const MATCH_THRESHOLD: f64 = 0.6;
/// おじゃまとみなす、画素の明るさと、その画素の割合
const MIN_GARBAGE_BRIGHTNESS: u8 = 150;
const MIN_GARBAGE_BRIGHT_RATIO: f64 = 0.4;
/// 種類不明のブロックとみなす、代表色の明るさ
const MIN_UNKNOWN_BRIGHTNESS: u32 = 120;
/// 端の列のおじゃまを拾い直す、行のおじゃまの割合
const EDGE_RECOVERY_ROW_RATIO: f64 = 0.7;

/// 盤面を読む。previous は直前に確かめた盤面(無ければ None)。
/// 返り値は (マスの値, 一番鮮やかな画素の色)。画像が小さすぎて、画素の無いマスがある時は None。
pub fn read(image: &Image, cols: usize, rows: usize, templates: &[Patch; PIECES], previous: Option<&[Cell]>) -> Option<(Vec<Cell>, Vec<Rgb>)> {
    if image.width < cols || image.height < rows || cols == 0 || rows == 0 {
        return None;
    }
    let (ys, xs) = (spans(image.height, rows), spans(image.width, cols));
    let mut sized: Vec<SizedTemplates> = Vec::new(); // マスの大きさは1px違うことがあるので、大きさごとに見本を用意する
    let mut cells = Vec::with_capacity(rows * cols);
    let mut colors = Vec::with_capacity(rows * cols);
    let mut empty_edges = Vec::new(); // 空と読んだ、左右の端の列のマス
    for (row, &y) in ys.iter().enumerate() {
        for (col, &x) in xs.iter().enumerate() {
            // 内側が残らないほど小さいマスは全体を使う
            let ((top, height), (left, width)) = match (inner(y), inner(x)) {
                (Some(y), Some(x)) => (y, x),
                _ => ((y.0, y.1 - y.0), (x.0, x.1 - x.0)),
            };
            let patch = image.patch(top, left, height, width);
            let at = sized.iter().position(|t| t.size == (height, width)).unwrap_or_else(|| {
                sized.push(SizedTemplates::new(templates, height, width));
                sized.len() - 1
            });
            let cell = classify(&patch, &sized[at], previous.map_or(EMPTY, |p| p[row * cols + col]));
            cells.push(cell);
            colors.push(most_vivid(&patch));
            if cell == EMPTY && (col == 0 || col == cols - 1) {
                empty_edges.push((row, col, patch));
            }
        }
    }
    recover_edge_garbage(&mut cells, cols, &empty_edges);
    discard_sparse_garbage_rows(&mut cells, cols);
    Some((cells, colors))
}

/// マスの (始まり, 終わり, 端から除く幅)
type Span = (usize, usize, usize);

/// 画像の1辺を count 個のマスに分ける
fn spans(length: usize, count: usize) -> Vec<Span> {
    let size = length as f64 / count as f64;
    let margin = ((size * CELL_MARGIN_RATIO) as usize).max(1);
    (0..count).map(|i| ((i as f64 * size) as usize, ((i + 1) as f64 * size) as usize, margin)).collect()
}

/// 端を除いた (始まり, 長さ)。残らなければ None
fn inner((start, end, margin): Span) -> Option<(usize, usize)> {
    (start + margin * 2 < end).then(|| (start + margin, end - start - margin * 2))
}

/// マスの大きさに合わせた見本
struct SizedTemplates {
    size: (usize, usize),
    plain: Vec<Patch>,
    without_brightness: Vec<Patch>,
}

impl SizedTemplates {
    fn new(templates: &[Patch; PIECES], height: usize, width: usize) -> Self {
        let plain: Vec<Patch> = templates.iter().map(|t| t.resized(height, width)).collect();
        let without_brightness = plain.iter().map(Patch::without_brightness).collect();
        Self { size: (height, width), plain, without_brightness }
    }
}

/// 一番よく一致する見本。どれとも十分に一致しなければ None
fn best_match(patch: &Patch, templates: &[Patch]) -> Option<Cell> {
    let (mut best, mut best_count) = (0, 0);
    for (i, template) in templates.iter().enumerate() {
        let count = matched_pixels(patch, template);
        if count > best_count {
            (best, best_count) = (i, count); // 同じなら先の見本
        }
    }
    (best_count as f64 / patch.len() as f64 >= MATCH_THRESHOLD).then_some(best as Cell)
}

fn matched_pixels(patch: &Patch, template: &Patch) -> u32 {
    let n = patch.len();
    let [r, g, b] = [0, 1, 2].map(|c| &patch.channels[c][..n]);
    let [tr, tg, tb] = [0, 1, 2].map(|c| &template.channels[c][..n]);
    let mut count = 0;
    for i in 0..n {
        let [dr, dg, db] = [r[i] - tr[i], g[i] - tg[i], b[i] - tb[i]].map(i32::from);
        count += u32::from(dr * dr + dg * dg + db * db < MATCH_DISTANCE_SQ);
    }
    count
}

/// previous は直前に確かめた、このマスの値(無ければ EMPTY)
fn classify(patch: &Patch, templates: &SizedTemplates, previous: Cell) -> Cell {
    if let Some(piece) = best_match(patch, &templates.plain) {
        return piece;
    }
    if !patch.max_min().any(|(max, min)| max - min >= MIN_PIECE_CHROMA) {
        // 色の付いた画素が無い: 明るければおじゃま、暗ければ空
        return if bright_enough_for_garbage(patch.max_min().map(|(max, _)| max)) { GARBAGE } else { EMPTY };
    }
    // 光で明るくなったミノは、明るさの差を打ち消すと一致する
    if let Some(piece) = best_match(&patch.without_brightness(), &templates.without_brightness) {
        return piece;
    }
    // 全体が明るい時だけ、直前の種類を保つか、種類不明のブロックとする(着地位置の表示は内側が暗いので、空になる)
    let median = patch.doubled_median(|_| true).expect("画素のあるマスだけを渡す");
    let (max, min) = (median.into_iter().max().unwrap_or(0), median.into_iter().min().unwrap_or(0));
    if max < MIN_UNKNOWN_BRIGHTNESS * 2 {
        EMPTY
    } else if previous != EMPTY && previous != GARBAGE {
        previous
    } else if max - min >= u32::from(MIN_PIECE_CHROMA) * 2 {
        UNKNOWN
    } else {
        EMPTY
    }
}

/// 明るい画素が、おじゃまとみなせる割合あるか
fn bright_enough_for_garbage(brightness: impl Iterator<Item = u8>) -> bool {
    let (mut total, mut bright) = (0u32, 0u32);
    for value in brightness {
        total += 1;
        bright += u32::from(value >= MIN_GARBAGE_BRIGHTNESS);
    }
    f64::from(bright) >= f64::from(total) * MIN_GARBAGE_BRIGHT_RATIO
}

/// 一番鮮やかな画素の色(同じなら先の画素)
fn most_vivid(patch: &Patch) -> Rgb {
    let (mut best, mut best_chroma) = (0, 0);
    for (i, (max, min)) in patch.max_min().enumerate() {
        if max - min > best_chroma {
            (best, best_chroma) = (i, max - min);
        }
    }
    patch.pixel(best)
}

/// 画面の横揺れで外枠の色が入り、空と読まれた端の列のおじゃまを拾い直す
fn recover_edge_garbage(cells: &mut [Cell], cols: usize, empty_edges: &[(usize, usize, Patch)]) {
    // 片方の端を拾ったことで、もう片方の条件が変わらないように、先に数える
    let counts: Vec<usize> = cells.chunks(cols).map(garbage_count).collect();
    for (row, col, patch) in empty_edges {
        if (counts[*row] as f64) < cols as f64 * EDGE_RECOVERY_ROW_RATIO {
            continue;
        }
        if !patch.max_min().any(|(max, min)| max - min >= MIN_PIECE_CHROMA) {
            continue; // 色の付いた画素が無いのに空なのは、暗いから
        }
        // 外枠と反対側の半分
        let half = if *col == 0 { patch.width / 2..patch.width } else { 0..patch.width - patch.width / 2 };
        let inside = || patch.max_min().enumerate().filter(|(i, _)| half.contains(&(i % patch.width))).map(|(_, v)| v);
        if inside().all(|(max, min)| max - min < MIN_PIECE_CHROMA) && bright_enough_for_garbage(inside().map(|(max, _)| max)) {
            cells[row * cols + col] = GARBAGE;
        }
    }
}

fn garbage_count(row: &[Cell]) -> usize {
    row.iter().filter(|&&c| c == GARBAGE).count()
}

/// おじゃまが半分に満たない行のおじゃまは、光の演出とみなして空にする
fn discard_sparse_garbage_rows(cells: &mut [Cell], cols: usize) {
    for row in cells.chunks_mut(cols) {
        if garbage_count(row) < (cols / 2).max(1) {
            row.iter_mut().filter(|c| **c == GARBAGE).for_each(|c| *c = EMPTY);
        }
    }
}

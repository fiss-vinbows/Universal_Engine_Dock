//! 盤面のマスの判定と、「全消し」の文字に重なったマスの直し(Python 版は board_reader.py。しきい値の根拠もそちら)。

use crate::cell::{EMPTY, GARBAGE, Hsv, Shape, UNKNOWN, classify, colored, gray, is_color, white};

pub const ROWS: usize = 13;
pub const COLS: usize = 6;
pub const PX: usize = 32;
pub const CELLS: usize = ROWS * COLS;
pub const WIDTH: usize = COLS * PX;
pub const PIXELS: usize = CELLS * PX * PX;

pub type Labels = [u8; CELLS];
pub type Image = [Hsv; PIXELS];
pub type Mask = [u8; PIXELS];

const CELL_PIXELS: usize = PX * PX;
/// 窒息点(12段目3列目)
const CROSS_MARK: usize = COLS + 2;
/// 予告の帯の上端(盤面の枠の白い縁)を捨てる行数
const BAND_TOP: usize = 4;

const GARBAGE_BG_PX_MIN: usize = 300;
const GARBAGE_GRAY_FRAC_MIN: f64 = 0.6;
const REF_DIFF: u16 = 40;
const REF_CHANGED_FRAC_MIN: f64 = 0.15;
const REF_STILL_FRAMES: i32 = 30;
const REF_STILL_DIFF: f64 = 3.0;
const REF_COLORED_FRAC_MIN: f64 = 0.5;
const REF_GRAY_FRAC_MIN: f64 = 0.4;
const REF_PALE_FRAC_MAX: f64 = 0.3;
const REF_EFFECT_ROWS: usize = 4;

/// マス i の画素の、盤面全体での位置(左上から順)
fn pixels(i: usize) -> impl Iterator<Item = usize> {
    let start = i / COLS * PX * WIDTH + i % COLS * PX;
    (0..PX).flat_map(move |y| start + y * WIDTH..start + y * WIDTH + PX)
}

fn cut(image: &Image, i: usize, hidden: impl Fn(usize) -> bool) -> [Hsv; CELL_PIXELS] {
    let mut cell = [[0; 3]; CELL_PIXELS];
    for (out, at) in cell.iter_mut().zip(pixels(i)) {
        if !hidden(at) {
            *out = image[at];
        }
    }
    cell
}

/// 全部のマスを判定する。hidden の画素(「全消し」の文字)は背景とみなす。eyeless には、色なのに白い目が無いマスを 1 で入れる。
pub fn read(image: &Image, hidden: Option<&Mask>, eyeless: &mut Labels, band_white: &mut [f64; COLS]) -> Labels {
    let shape = Shape::new(PX, PX);
    let is_hidden = |at: usize| hidden.is_some_and(|m| m[at] != 0);
    let mut labels = [EMPTY; CELLS];
    eyeless.fill(0);
    for i in COLS..CELLS {
        labels[i] = classify(&cut(image, i, is_hidden), &shape, i == CROSS_MARK);
        // 目は、文字を除く前の画素で見る
        if is_color(labels[i]) && !shape.has_eyes(&cut(image, i, |_| false)) {
            eyeless[i] = 1;
        }
    }
    for (col, frac) in band_white.iter_mut().enumerate() {
        let band = pixels(col).skip(BAND_TOP * PX);
        *frac = band.filter(|&at| !is_hidden(at) && white(image[at])).count() as f64 / ((PX - BAND_TOP) * PX) as f64;
    }
    labels
}

/// 文字の下が空の時の見た目。中身は Python の BannerBackground が持つ。
pub struct Background<'a> {
    pub look: &'a mut [[i16; 3]; PIXELS],
    pub known: &'a mut Labels,
    pub still: &'a mut [i32; CELLS],
    pub before: Option<&'a [[i16; 3]; PIXELS]>,
}

/// 文字に重なって空と読んだマスを直す。ink は、テンプレートの文字がある画素。
pub fn fix_under_banner(labels: &mut Labels, image: &Image, mask: &Mask, ink: &Mask, background: Option<Background>) {
    let mut covered = [false; CELLS];
    for (i, c) in covered.iter_mut().enumerate().skip(COLS) {
        *c = pixels(i).any(|at| mask[at] != 0);
    }
    let judged = match background {
        Some(bg) => judge_by_background(labels, image, &covered, bg),
        None => [false; CELLS],
    };
    garbage_under_banner(labels, image, ink, &covered, &judged);
}

fn judge_by_background(labels: &mut Labels, image: &Image, covered: &[bool; CELLS], bg: Background) -> [bool; CELLS] {
    let original = *labels;
    let mut judged = [false; CELLS];
    let changed_at = |look: &[[i16; 3]; PIXELS], at: usize| (1..3).any(|c| (image[at][c] as i16).abs_diff(look[at][c]) > REF_DIFF);
    let compared: Vec<(usize, bool)> = (0..CELLS)
        .filter(|&i| covered[i] && bg.known[i] != 0)
        .map(|i| (i, pixels(i).filter(|&at| changed_at(bg.look, at)).count() as f64 / CELL_PIXELS as f64 >= REF_CHANGED_FRAC_MIN))
        .collect();
    let differing = compared.iter().filter(|c| c.1).count();
    let effect = labels[..REF_EFFECT_ROWS * COLS].contains(&UNKNOWN);
    // 文字が消えかけている(覚えたマスのほとんどが違って見える)時と、上の方に攻撃の光が重なっている時は比べない
    if !compared.is_empty() && differing * 2 <= compared.len() && !effect {
        for &(i, differs) in &compared {
            if labels[i] != EMPTY {
                continue;
            }
            if !differs {
                judged[i] = true;
                continue;
            }
            let changed: Vec<Hsv> = pixels(i).filter(|&at| changed_at(bg.look, at)).map(|at| image[at]).collect();
            let frac = |f: fn(Hsv) -> bool| changed.iter().filter(|&&p| f(p)).count() as f64 / changed.len() as f64;
            let (colored_frac, gray_frac) = (frac(colored), frac(gray));
            if colored_frac >= REF_COLORED_FRAC_MIN {
                let label = classify(&cut(image, i, |at| !changed_at(bg.look, at)), &Shape::new(PX, PX), false);
                if is_color(label) {
                    labels[i] = label;
                    judged[i] = true;
                }
            } else if gray_frac >= REF_GRAY_FRAC_MIN && 1.0 - colored_frac - gray_frac <= REF_PALE_FRAC_MAX {
                labels[i] = GARBAGE;
                judged[i] = true;
            }
        }
    }
    // 覚える: 文字より下のいちばん上のマスが空で(重力で、文字の下も空)、見た目が約1秒変わらないマス
    for i in (0..CELLS).filter(|&i| covered[i]) {
        let moved = bg.before.map(|before| {
            let sum: u64 = pixels(i).map(|at| (0..3).map(|c| (image[at][c] as i16).abs_diff(before[at][c]) as u64).sum::<u64>()).sum();
            sum as f64 / (CELL_PIXELS * 3) as f64
        });
        bg.still[i] = if moved.is_some_and(|m| m < REF_STILL_DIFF) { bg.still[i] + 1 } else { 0 };
        let below = (i + COLS..CELLS).step_by(COLS).find(|&b| !covered[b]);
        if below.is_some_and(|b| original[b] == EMPTY) && bg.still[i] >= REF_STILL_FRAMES {
            for at in pixels(i) {
                bg.look[at] = image[at].map(i16::from);
            }
            bg.known[i] = 1;
        }
    }
    judged
}

fn garbage_under_banner(labels: &mut Labels, image: &Image, ink: &Mask, covered: &[bool; CELLS], judged: &[bool; CELLS]) {
    let mut open = [false; CELLS]; // 文字に重なって空と読んだ、まだ決めていないマス
    for i in COLS..CELLS {
        open[i] = labels[i] == EMPTY && covered[i] && !judged[i];
        if !open[i] {
            continue;
        }
        let (mut total, mut grays) = (0usize, 0usize);
        for at in pixels(i).filter(|&at| ink[at] == 0) {
            total += 1;
            grays += usize::from(gray(image[at]));
        }
        if total >= GARBAGE_BG_PX_MIN && grays as f64 / total as f64 >= GARBAGE_GRAY_FRAC_MIN {
            labels[i] = GARBAGE;
        }
    }
    // 色で決められなかったマス: 上がおじゃまで、下が埋まっている(いちばん下を含む)なら、間もおじゃま
    for col in 0..COLS {
        let mut row = 1;
        while row < ROWS {
            let undecided = |labels: &Labels, r: usize| r < ROWS && open[r * COLS + col] && labels[r * COLS + col] == EMPTY;
            if !undecided(labels, row) {
                row += 1;
                continue;
            }
            let mut end = row + 1;
            while undecided(labels, end) {
                end += 1;
            }
            let above = if row > 1 { labels[(row - 1) * COLS + col] } else { EMPTY };
            if above == GARBAGE && (end >= ROWS || labels[end * COLS + col] != EMPTY) {
                (row..end).for_each(|r| labels[r * COLS + col] = GARBAGE);
            }
            row = end;
        }
    }
}

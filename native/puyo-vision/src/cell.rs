//! 1マスぶんの画像から、何が置かれているかを決める(Python 版は cell_classifier.py。しきい値の根拠もそちら)。

pub const EMPTY: u8 = 0;
pub const GARBAGE: u8 = 1;
pub const RED: u8 = 2;
/// 色ぷよは 2〜6(赤・黄・緑・青・紫)
pub const UNKNOWN: u8 = 7;

pub type Hsv = [u8; 3];

const COLORED_FRAC_MIN: f64 = 0.10;
const GARBAGE_WHITE_FRAC_MIN: f64 = 0.30;
const GARBAGE_GRAY_FRAC_MIN: f64 = 0.75;
const ELLIPSE_RATIO: f64 = 0.72;
const RING_OUTER_RATIO: f64 = 0.98;
const GHOST_RING_COLORED_MAX: f64 = 0.04;
const CROSS_MARK_WHITE_FRAC_MAX: f64 = 0.02;
const EYE_WHITE_FRAC_MIN: f64 = 0.05;
const EYE_BORDER_RATIO: f64 = 0.06;
const EYE_BORDER_COLOR_SHARE_MIN: f64 = 0.5;

pub fn is_color(label: u8) -> bool {
    (RED..UNKNOWN).contains(&label)
}

pub fn colored(p: Hsv) -> bool {
    p[1] > 110 && p[2] > 120
}

pub fn white(p: Hsv) -> bool {
    p[1] < 60 && p[2] > 170
}

pub fn gray(p: Hsv) -> bool {
    p[1] < 60 && p[2] >= 85
}

fn hue_to_color(hue: u8) -> u8 {
    match hue {
        165..=179 | 0..=8 => 2,
        9..=36 => 3,
        40..=78 => 4,
        100..=125 => 5,
        128..=160 => 6,
        _ => UNKNOWN,
    }
}

/// マスの大きさごとの、見る範囲(中心の楕円と、その外側の輪)
pub struct Shape {
    pub width: usize,
    pub height: usize,
    inside: Vec<bool>,
    ring: Vec<bool>,
    inside_count: usize,
    ring_count: usize,
}

impl Shape {
    pub fn new(width: usize, height: usize) -> Self {
        let ellipse = |ratio: f64| -> Vec<bool> {
            let (cy, cx) = ((height as f64 - 1.0) / 2.0, (width as f64 - 1.0) / 2.0);
            let (ry, rx) = (height as f64 * ratio / 2.0, width as f64 * ratio / 2.0);
            (0..height * width)
                .map(|i| {
                    let (dy, dx) = (((i / width) as f64 - cy) / ry, ((i % width) as f64 - cx) / rx);
                    dy * dy + dx * dx <= 1.0
                })
                .collect()
        };
        let inside = ellipse(ELLIPSE_RATIO);
        let ring: Vec<bool> = ellipse(RING_OUTER_RATIO).iter().zip(&inside).map(|(&o, &i)| o && !i).collect();
        let count = |m: &[bool]| m.iter().filter(|&&x| x).count();
        let (inside_count, ring_count) = (count(&inside), count(&ring));
        Self { width, height, inside, ring, inside_count, ring_count }
    }

    /// 楕円の中の白い画素の割合が、ぷよの目があると言えるだけあるか
    pub fn has_eyes(&self, cell: &[Hsv]) -> bool {
        let n = cell.iter().zip(&self.inside).filter(|&(&p, &i)| i && white(p)).count();
        n as f64 / self.inside_count as f64 >= EYE_WHITE_FRAC_MIN
    }
}

/// 盤面のマス。cross_mark は「×」の窒息マークがあるマス。
pub fn classify(cell: &[Hsv], shape: &Shape, cross_mark: bool) -> u8 {
    let (mut colored_n, mut white_n, mut gray_n, mut ring_n) = (0usize, 0usize, 0usize, 0usize);
    let mut hues = [0usize; 256];
    for ((&p, &inside), &ring) in cell.iter().zip(&shape.inside).zip(&shape.ring) {
        if inside {
            if colored(p) {
                colored_n += 1;
                hues[p[0] as usize] += 1;
            }
            white_n += usize::from(white(p));
            gray_n += usize::from(gray(p));
        } else if ring {
            ring_n += usize::from(colored(p));
        }
    }
    let total = shape.inside_count as f64;
    let white_frac = white_n as f64 / total;
    if colored_n as f64 / total >= COLORED_FRAC_MIN {
        let color = hue_to_color(median(&hues, colored_n));
        if cross_mark && color == RED && white_frac < CROSS_MARK_WHITE_FRAC_MAX {
            return EMPTY;
        }
        // 操作中の組ぷよの着地予測は、本物より一回り小さい
        if ring_n as f64 / shape.ring_count as f64 <= GHOST_RING_COLORED_MAX {
            return EMPTY;
        }
        return color;
    }
    if white_frac >= GARBAGE_WHITE_FRAC_MIN || gray_n as f64 / total >= GARBAGE_GRAY_FRAC_MIN {
        return GARBAGE;
    }
    EMPTY
}

/// 個数の表から中央値を出す。偶数個なら真ん中の2つの平均(小数は切り捨て)。
fn median(counts: &[usize; 256], total: usize) -> u8 {
    let at = |rank: usize| {
        let mut seen = 0;
        counts.iter().position(|&n| {
            seen += n;
            seen > rank
        })
    };
    let (low, high) = (at((total - 1) / 2).unwrap_or(0), at(total / 2).unwrap_or(0));
    ((low + high) / 2) as u8
}

/// ネクスト枠のぷよ。枠の柄が混ざるので、白い目のすぐ外側の色で決める。
pub fn classify_next(cell: &[Hsv], shape: &Shape) -> u8 {
    let total = shape.inside_count as f64;
    let count = |f: fn(Hsv) -> bool| cell.iter().zip(&shape.inside).filter(|&(&p, &i)| i && f(p)).count() as f64 / total;
    if count(colored) < COLORED_FRAC_MIN {
        return if count(white) >= GARBAGE_WHITE_FRAC_MIN || count(gray) >= GARBAGE_GRAY_FRAC_MIN { GARBAGE } else { EMPTY };
    }
    if count(white) < EYE_WHITE_FRAC_MIN {
        return UNKNOWN;
    }
    color_around_eyes(cell, shape)
}

fn color_around_eyes(cell: &[Hsv], shape: &Shape) -> u8 {
    let (w, h) = (shape.width, shape.height);
    let radius = ((w as f64 * EYE_BORDER_RATIO).round_ties_even() as usize * 2 + 1).max(3) / 2;
    let eye: Vec<bool> = cell.iter().zip(&shape.inside).map(|(&p, &i)| i && white(p)).collect();
    // 目を、OpenCV の楕円の形(MORPH_ELLIPSE)だけ広げる
    let mut near = vec![false; w * h];
    for i in (0..w * h).filter(|&i| eye[i]) {
        let (y, x) = (i / w, i % w);
        for ny in y.saturating_sub(radius)..=(y + radius).min(h - 1) {
            let dy = ny.abs_diff(y);
            let reach = (radius as f64 * (((radius * radius - dy * dy) as f64) * (1.0 / (radius * radius) as f64)).sqrt()).round_ties_even() as usize;
            near[ny * w + x.saturating_sub(reach)..=ny * w + (x + reach).min(w - 1)].fill(true);
        }
    }
    let mut hits = [0usize; 8];
    let mut total = 0usize;
    for i in (0..w * h).filter(|&i| near[i] && !eye[i] && colored(cell[i])) {
        total += 1;
        hits[hue_to_color(cell[i][0]) as usize] += 1;
    }
    let mut best = (UNKNOWN, 0);
    for color in RED..UNKNOWN {
        if hits[color as usize] > best.1 {
            best = (color, hits[color as usize]);
        }
    }
    // 半分以下なら、複数のぷよが混ざっている
    if best.1 as f64 <= total as f64 * EYE_BORDER_COLOR_SHARE_MIN { UNKNOWN } else { best.0 }
}

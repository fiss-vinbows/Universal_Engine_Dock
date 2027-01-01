//! 予告おじゃまのアイコンの読み取り(Python 版は pending_icons.py。しきい値の根拠もそちら)。

use crate::cell::Hsv;

pub const BAND_H: usize = 72;
pub const BAND_W: usize = 192;
pub const MAX_ICONS: usize = 6;
/// 「小」と読んだ時の種類
pub const SMALL: i32 = -1;

const EDGE_PAD: usize = 8;
const PADDED_W: usize = BAND_W + EDGE_PAD * 2;
const CENTER_Y: usize = 47;
const SEARCH: usize = 5;
const REFINE: usize = 2;
const CLASSIFY_SEARCH: usize = 8;
const PEAK_RADIUS: usize = 3;
const MIN_ICON_DISTANCE: usize = 22;
const MAX_POSITIONS: usize = 8;
const SMALL_RADIUS: usize = 11;

const FAST_BIG_MIN: f32 = 0.38;
const FAST_SMALL_MIN: f32 = 0.47;
const FAST_SMALL_RING_MIN: f32 = 0.40;
const BIG_SCORE_MIN: f32 = 0.60;
const SMALL_SCORE_MIN: f32 = 0.66;
const SMALL_SCORE_WITH_RING_MIN: f32 = 0.58;
const SMALL_RING_GREY_MIN: f64 = 0.15;

/// 見本1つ。画像はどれも 1辺 2*radius
pub struct Template<'a> {
    pub radius: usize,
    pub small: bool,
    pub block: bool,
    pub image: &'a [[u8; 3]],
    /// アイコンの外を平均色で塗った見本
    pub filled: &'a [[u8; 3]],
    /// アイコンの画素(0 以外)
    pub mask: &'a [u8],
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Icon {
    pub score: f32,
    /// 見本の番号か SMALL
    pub kind: i32,
    /// 帯の座標での中心の x
    pub center: i32,
}

/// 左右を端の色で広げた帯。1行ごとに、色の並びのまま入れる
struct Band {
    bgr: Vec<[i16; PADDED_W * 3]>,
    hsv: Vec<[Hsv; PADDED_W]>,
}

impl Band {
    fn new(bgr: &[[u8; 3]], hsv: &[Hsv]) -> Self {
        let source = |x: usize| x.saturating_sub(EDGE_PAD).min(BAND_W - 1);
        Self {
            bgr: bgr.chunks_exact(BAND_W).map(|row| std::array::from_fn(|i| row[source(i / 3)][i % 3].into())).collect(),
            hsv: hsv.chunks_exact(BAND_W).map(|row| std::array::from_fn(|x| row[source(x)])).collect(),
        }
    }

    /// 小さいアイコンの外側の輪に当たる画素のうち、灰色の割合
    fn ring_grey(&self, x: usize, y: usize, radius: usize) -> f64 {
        let (r, mut total, mut grey) = (radius as f64, 0usize, 0usize);
        for (dy, dx) in (0..radius * 2).flat_map(|dy| (0..radius * 2).map(move |dx| (dy, dx))) {
            let d = ((dy as f64 - r + 0.5).powi(2) + (dx as f64 - r + 0.5).powi(2)).sqrt();
            if d >= r - 4.0 && d <= r - 1.0 {
                let p = self.hsv[y + dy][x + dx];
                total += 1;
                grey += usize::from(p[1] < 70 && p[2] > 100);
            }
        }
        grey as f64 / total as f64
    }
}

/// 見本1つの、x ごとの一致度のいちばん高い所
struct Profile {
    best: Vec<f32>,
    rows: Vec<usize>,
}

/// 見本を帯の (x, y0+y) に重ねて、掛けて足した値
fn correlate_plain(band: &Band, template: &[i16], size: usize, y0: usize, out: &mut [i32]) {
    let row_len = size * 3;
    for (i, out) in out.iter_mut().enumerate() {
        let (y, x) = (y0 + i / out_width(size), i % out_width(size));
        let rows = band.bgr[y..].iter().zip(template.chunks_exact(row_len));
        *out = rows.flat_map(|(row, t)| row[x * 3..].iter().zip(t)).map(|(&a, &b)| a as i32 * b as i32).sum();
    }
}

/// correlate_plain と同じ計算を、16 個ずつまとめて行う。BLOCKS は、見本の1行(size*3 個)に入る 16 個の組の数。
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn correlate_avx2<const BLOCKS: usize>(band: &Band, template: &[i16], size: usize, y0: usize, out: &mut [i32]) {
    use std::arch::x86_64::*;
    let row_len = size * 3;
    let whole = BLOCKS * 16;
    assert!(whole <= row_len && row_len - whole <= 16 && row_len >= 16);
    assert!(template.len() == size * row_len && y0 + out.len().div_ceil(out_width(size)) + size <= band.bgr.len() + 1);
    // 組からはみ出す分は、行の終わりから 16 個を読み、もう足した分を 0 にした見本を掛ける
    let mut tails = vec![[0i16; 16]; size];
    for (tail, t) in tails.iter_mut().zip(template.chunks_exact(row_len)) {
        tail[16 - (row_len - whole)..].copy_from_slice(&t[whole..]);
    }
    let pixels = band.bgr.as_flattened().as_ptr();
    for (i, out) in out.iter_mut().enumerate() {
        let (y, x) = (y0 + i / out_width(size), i % out_width(size));
        let mut sums = [_mm256_setzero_si256(); 2];
        // SAFETY: y+size は帯の高さ以下、x+size は帯の幅以下(上で確かめた)なので、どの読み込みも帯・見本の中の 16 個
        unsafe {
            let load = |p: *const i16| _mm256_loadu_si256(p.cast());
            for (dy, tail) in tails.iter().enumerate() {
                let row = pixels.add(((y + dy) * PADDED_W + x) * 3);
                let t = template.as_ptr().add(dy * row_len);
                let mut line = _mm256_madd_epi16(load(row.add(row_len - 16)), load(tail.as_ptr()));
                for block in 0..BLOCKS {
                    line = _mm256_add_epi32(line, _mm256_madd_epi16(load(row.add(block * 16)), load(t.add(block * 16))));
                }
                sums[dy % 2] = _mm256_add_epi32(sums[dy % 2], line);
            }
            let mut lanes = [0i32; 8];
            _mm256_storeu_si256(lanes.as_mut_ptr().cast(), _mm256_add_epi32(sums[0], sums[1]));
            *out = lanes.iter().sum();
        }
    }
}

fn out_width(size: usize) -> usize {
    PADDED_W - size + 1
}

fn correlate(band: &Band, template: &[i16], size: usize, y0: usize, ys: usize) -> Vec<i32> {
    let mut out = vec![0; ys * out_width(size)];
    #[cfg(target_arch = "x86_64")]
    if is_x86_feature_detected!("avx2") {
        // SAFETY: AVX2 が使えることを確かめた
        match size * 3 / 16 {
            4 => return unsafe { correlate_avx2::<4>(band, template, size, y0, &mut out); out },
            5 => return unsafe { correlate_avx2::<5>(band, template, size, y0, &mut out); out },
            _ => {}
        }
    }
    correlate_plain(band, template, size, y0, &mut out);
    out
}

/// 見本を置く範囲の上端
fn top(radius: usize) -> usize {
    CENTER_Y - radius - SEARCH
}

/// 見本の大きさの窓を置いた時の、窓の中の 青・緑・赤の合計と、2乗の合計。置く場所の順(上の行の左から)。
fn window_sums(band: &Band, radius: usize) -> Vec<[i32; 4]> {
    let (size, y0) = (radius * 2, top(radius));
    let mut out = Vec::with_capacity((SEARCH * 2 + 1) * out_width(size));
    let mut columns = [[0i32; 4]; PADDED_W]; // 列ごとの、縦 size 画素の合計
    let add = |columns: &mut [[i32; 4]; PADDED_W], y: usize, sign: i32| {
        for (col, p) in columns.iter_mut().zip(band.bgr[y].chunks_exact(3)) {
            let p: [i32; 3] = std::array::from_fn(|c| p[c].into());
            let values = [p[0], p[1], p[2], p[0] * p[0] + p[1] * p[1] + p[2] * p[2]];
            (0..4).for_each(|c| col[c] += sign * values[c]);
        }
    };
    (y0..y0 + size).for_each(|y| add(&mut columns, y, 1));
    for y in y0..=y0 + SEARCH * 2 {
        let mut window = [0i32; 4];
        for col in &columns[..size] {
            (0..4).for_each(|c| window[c] += col[c]);
        }
        out.push(window);
        for (left, right) in columns.iter().zip(&columns[size..]) {
            (0..4).for_each(|c| window[c] += right[c] - left[c]);
            out.push(window);
        }
        if y < y0 + SEARCH * 2 {
            add(&mut columns, y, -1);
            add(&mut columns, y + size, 1);
        }
    }
    out
}

/// マスク無しの正規化した一致度(OpenCV の TM_CCOEFF_NORMED)の、x ごとの最大
fn fast_profile(band: &Band, t: &Template, windows: &[[i32; 4]]) -> Profile {
    let size = t.radius * 2;
    let n = (size * size) as f64;
    let (y0, xs) = (top(t.radius), out_width(size));
    let template: Vec<i16> = t.filled.iter().flatten().map(|&v| v.into()).collect();
    let means: [f64; 3] = std::array::from_fn(|c| t.filled.iter().map(|p| p[c] as f64).sum::<f64>() / n);
    let squares: f64 = template.iter().map(|&v| (v as f64).powi(2)).sum();
    let template_norm = (squares - means.iter().map(|m| m * m * n).sum::<f64>()).max(0.0).sqrt();
    let correlation = correlate(band, &template, size, y0, SEARCH * 2 + 1);
    let mut out = Profile { best: vec![f32::NEG_INFINITY; xs], rows: vec![0; xs] };
    for (i, (&c, window)) in correlation.iter().zip(windows).enumerate() {
        let score = normalized(c as f64, window, &means, n, template_norm);
        if score > out.best[i % xs] {
            (out.best[i % xs], out.rows[i % xs]) = (score, y0 + i / xs);
        }
    }
    out
}

fn normalized(correlation: f64, window: &[i32; 4], means: &[f64; 3], n: f64, template_norm: f64) -> f32 {
    let mut value = correlation;
    let mut mean_squares = 0.0;
    for c in 0..3 {
        value -= window[c] as f64 * means[c];
        mean_squares += (window[c] as f64).powi(2);
    }
    let squares = window[3] as f64;
    let spread = (squares - mean_squares / n).max(0.0);
    let norm = if spread <= (10.0 * f32::EPSILON as f64 * squares).min(0.5) { 0.0 } else { spread.sqrt() * template_norm };
    if value.abs() < norm {
        (value / norm) as f32
    } else if value.abs() < norm * 1.125 {
        value.signum() as f32
    } else {
        0.0
    }
}

/// マスク付きの一致度。(x, y) の周り REFINE 画素で、いちばん高い (一致度, x, y)
fn masked_best(band: &Band, t: &Template, x: usize, y: usize) -> Option<(f32, usize, usize)> {
    let size = t.radius * 2;
    // アイコンの画素の、帯の中での位置(窓の左上から)と色
    let used: Vec<(usize, [i32; 3])> =
        (0..size * size).filter(|&i| t.mask[i] != 0).map(|i| ((i / size * PADDED_W + i % size) * 3, t.image[i].map(i32::from))).collect();
    let n = used.len() as f64;
    let sum = |c: usize| used.iter().map(|u| u.1[c] as f64).sum::<f64>();
    let template_sums = [sum(0), sum(1), sum(2)];
    let template_square = used.iter().flat_map(|u| u.1).map(|v| (v as f64).powi(2)).sum::<f64>() - template_sums.iter().map(|s| s * s / n).sum::<f64>();
    let pixels = band.bgr.as_flattened();
    let mut best: Option<(f32, usize, usize)> = None;
    for wy in y.saturating_sub(REFINE)..=(y + REFINE).min(BAND_H - size) {
        for wx in x.saturating_sub(REFINE)..=(x + REFINE).min(PADDED_W - size) {
            let window = &pixels[(wy * PADDED_W + wx) * 3..];
            let (mut sums, mut products, mut squares) = ([0i32; 3], 0i32, 0i32);
            for &(at, color) in &used {
                let p = &window[at..at + 3];
                for c in 0..3 {
                    let v = p[c] as i32;
                    sums[c] += v;
                    products += v * color[c];
                    squares += v * v;
                }
            }
            let cross: f64 = sums.iter().zip(&template_sums).map(|(&s, t)| s as f64 * t / n).sum();
            let square = squares as f64 - sums.iter().map(|&s| (s as f64).powi(2) / n).sum::<f64>();
            let value = ((products as f64 - cross) / (template_square * square).sqrt()) as f32;
            let score = if value.is_finite() { value } else { -1.0 };
            if best.is_none_or(|b| score > b.0) {
                best = Some((score, wx, wy));
            }
        }
    }
    best
}

/// 帯からアイコンを左から順に読む。
pub fn read(bgr: &[[u8; 3]], hsv: &[Hsv], templates: &[Template]) -> Vec<Icon> {
    let band = Band::new(bgr, hsv);
    let mut windows: Vec<(usize, Vec<[i32; 4]>)> = Vec::new(); // 半径ごと(見本の大きさは2通り)
    for t in templates {
        if !windows.iter().any(|w| w.0 == t.radius) {
            windows.push((t.radius, window_sums(&band, t.radius)));
        }
    }
    let of_size = |t: &Template| windows.iter().find(|w| w.0 == t.radius).map_or(&[][..], |w| &w.1);
    let profiles: Vec<Profile> = templates.iter().map(|t| fast_profile(&band, t, of_size(t))).collect();
    // 1. 位置: 速い一致度の山を、高い順に、近すぎないものだけ残す
    let mut candidates: Vec<(f32, usize)> = Vec::new();
    for (t, p) in templates.iter().zip(&profiles) {
        for x in 0..p.best.len() {
            let score = p.best[x];
            let around = &p.best[x.saturating_sub(PEAK_RADIUS)..(x + PEAK_RADIUS + 1).min(p.best.len())];
            if score < if t.small { FAST_SMALL_RING_MIN } else { FAST_BIG_MIN } || around.iter().any(|&a| a > score) {
                continue;
            }
            if t.small && score < FAST_SMALL_MIN && band.ring_grey(x, p.rows[x], t.radius) < SMALL_RING_GREY_MIN {
                continue;
            }
            candidates.push((score, x + t.radius));
        }
    }
    candidates.sort_by(|a, b| b.0.total_cmp(&a.0).then(b.1.cmp(&a.1)));
    let mut positions: Vec<usize> = Vec::new();
    for (_, cx) in candidates {
        if positions.len() < MAX_POSITIONS && positions.iter().all(|&p| p.abs_diff(cx) >= MIN_ICON_DISTANCE) {
            positions.push(cx);
        }
    }
    // 2. 種類: 残った位置だけ、マスク付きの一致度で決める
    let mut found: Vec<Icon> = positions.iter().filter_map(|&cx| classify_at(&band, templates, &profiles, cx)).collect();
    found.sort_by(|a, b| b.score.total_cmp(&a.score).then(b.center.cmp(&a.center)));
    let mut taken: Vec<Icon> = Vec::new();
    for icon in found {
        if taken.len() < MAX_ICONS && taken.iter().all(|t| t.center.abs_diff(icon.center) as usize >= MIN_ICON_DISTANCE) {
            taken.push(icon);
        }
    }
    taken.sort_by_key(|t| t.center);
    taken.iter_mut().for_each(|t| t.center -= EDGE_PAD as i32);
    taken
}

fn classify_at(band: &Band, templates: &[Template], profiles: &[Profile], cx: usize) -> Option<Icon> {
    // 見本ごとの、速い一致度がいちばん高い所 (見本の番号, 一致度, x, y)
    let near: Vec<(usize, f32, usize, usize)> = templates
        .iter()
        .zip(profiles)
        .enumerate()
        .filter_map(|(k, (t, p))| {
            let low = (cx).saturating_sub(t.radius + CLASSIFY_SEARCH);
            let high = (cx + CLASSIFY_SEARCH + 1).saturating_sub(t.radius).min(p.best.len());
            let x = first_max(low..high, |&x| p.best[x])?;
            Some((k, p.best[x], x, p.rows[x]))
        })
        .collect();
    let top = first_max(near.iter(), |n| n.1)?;
    let families: &[bool] = if templates[top.0].block { &[false, true] } else { &[false] };
    let mut big: Option<Icon> = None;
    let mut small: Option<(f32, usize, usize, usize)> = None; // 一致度, x, y, 半径
    for &block in families {
        for want_small in [false, true] {
            let family = near.iter().filter(|n| templates[n.0].block == block && templates[n.0].small == want_small);
            let Some(&(k, _, x, y)) = first_max(family, |n| n.1) else { continue };
            let Some((score, x, y)) = masked_best(band, &templates[k], x, y) else { continue };
            let radius = templates[k].radius;
            if want_small {
                if score > small.map_or(-1.0, |s| s.0) {
                    small = Some((score, x, y, radius));
                }
            } else if score > big.map_or(-1.0, |b| b.score) {
                big = Some(Icon { score, kind: k as i32, center: (x + radius) as i32 });
            }
        }
    }
    let is_small = small.is_some_and(|(score, x, y, _)| {
        score >= SMALL_SCORE_MIN || (score >= SMALL_SCORE_WITH_RING_MIN && band.ring_grey(x, y, SMALL_RADIUS) >= SMALL_RING_GREY_MIN)
    });
    let small_score = small.map_or(-1.0, |s| s.0);
    if let Some(b) = big.filter(|b| b.score >= BIG_SCORE_MIN && (b.score > small_score || !is_small)) {
        return Some(b);
    }
    small.filter(|_| is_small).map(|(score, x, _, radius)| Icon { score, kind: SMALL, center: (x + radius) as i32 })
}

/// 値がいちばん大きいもの。同じなら先のもの
fn first_max<T>(items: impl Iterator<Item = T>, value: impl Fn(&T) -> f32) -> Option<T> {
    items.reduce(|best, x| if value(&x) > value(&best) { x } else { best })
}

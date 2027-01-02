//! HOLD・NEXT の1枠 → ミノの種類(Python 版は vision/next_hold_reader.py)。

use crate::board::PIECES;
use crate::image::{Image, MIN_PIECE_CHROMA, Patch};

/// 縁取りの枠を避けるために、端から除く割合
const FRAME_MARGIN_RATIO: f64 = 0.20;
/// 一番鮮やかな画素の、この割合以上の鮮やかさの画素をミノの本体とする
const BODY_CHROMA_RATIO: f64 = 0.6;
/// 見本の代表色との距離がこれ未満なら、その種類とする
const MAX_COLOR_DISTANCE: f32 = 80.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slot {
    Piece(u8),
    /// 確かに何も出ていない
    Empty,
    /// 何か出ているが、種類が分からない
    Unread,
}

/// colors は、見本ごとのミノの本体の色
pub fn read(image: &Image, colors: &[[f32; 3]; PIECES]) -> Slot {
    let margin = |length: usize| (length as f64 * FRAME_MARGIN_RATIO) as usize;
    let (y, x) = (margin(image.height), margin(image.width));
    let patch = image.patch(y, x, image.height - y * 2, image.width - x * 2);
    let Some(color) = body_color(&patch) else { return Slot::Empty };
    let (mut best, mut best_distance) = (0, f32::INFINITY);
    for (i, reference) in colors.iter().enumerate() {
        let distance = (0..3).map(|c| (color[c] - reference[c]).powi(2)).sum::<f32>().sqrt();
        if distance < best_distance {
            (best, best_distance) = (i as u8, distance);
        }
    }
    if best_distance < MAX_COLOR_DISTANCE { Slot::Piece(best) } else { Slot::Unread }
}

/// ミノの本体の色(鮮やかな画素の中央値)。色の付いた画素が無ければ None
fn body_color(patch: &Patch) -> Option<[f32; 3]> {
    let chroma: Vec<u8> = patch.max_min().map(|(max, min)| max - min).collect();
    let most = chroma.iter().copied().max().filter(|&c| c >= MIN_PIECE_CHROMA)?;
    let limit = (f64::from(most) * BODY_CHROMA_RATIO) as f32; // numpy と同じく、32ビットに丸めてから比べる
    patch.doubled_median(|i| f32::from(chroma[i]) >= limit).map(|m| m.map(|v| v as f32 / 2.0))
}

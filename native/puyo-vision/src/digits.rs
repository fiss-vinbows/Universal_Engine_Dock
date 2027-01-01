//! 点数欄の数字の読み取り(Python 版は score_reader.py。しきい値の根拠もそちら)。

pub const CHARS: usize = 8;
const CHAR_W: usize = 42;
const MARGIN: usize = 6;
pub const STRIP_W: usize = CHAR_W * CHARS + MARGIN * 2;
pub const STRIP_H: usize = 58;
const HALF_W: usize = STRIP_W / 2;
const HALF_H: usize = STRIP_H / 2;
/// 見本1つの大きさ(縮小後)
pub const SAMPLE_W: usize = CHAR_W / 2;
pub const SAMPLE: usize = SAMPLE_W * HALF_H;
const SHIFT: usize = 2;
const BLANK_MAX: f64 = 0.08;
const MATCH_MAX: f64 = 0.45;

/// 何も書かれていないマス
pub const BLANK: i32 = -1;
/// 読めないマス
pub const UNREAD: i32 = -2;

/// 白い塗り 2・それ以外 1・暗い縁 0
fn level(gray: u8) -> u8 {
    match gray {
        200.. => 2,
        101.. => 1,
        _ => 0,
    }
}

/// 8つのマスを、一番近い見本の番号で読む。samples は、4画素の level を足した値(0〜8)を並べたもの。読めないマスがあれば、そこで止める。
pub fn read(strip: &[u8], samples: &[u8]) -> [i32; CHARS] {
    let levels: Vec<u8> = strip.iter().map(|&g| level(g)).collect();
    let half: Vec<u8> = (0..HALF_W * HALF_H)
        .map(|i| {
            let at = i / HALF_W * 2 * STRIP_W + i % HALF_W * 2;
            levels[at] + levels[at + 1] + levels[at + STRIP_W] + levels[at + STRIP_W + 1]
        })
        .collect();
    let mut out = [UNREAD; CHARS];
    for (k, out) in out.iter_mut().enumerate() {
        let left = MARGIN + k * CHAR_W;
        let whites: usize = levels.chunks_exact(STRIP_W).map(|row| row[left..left + CHAR_W].iter().filter(|&&v| v == 2).count()).sum();
        if (whites as f64 / (CHAR_W * STRIP_H) as f64) < BLANK_MAX {
            *out = BLANK;
            continue;
        }
        let mut best = (u32::MAX, UNREAD); // 違いの合計, 見本の番号
        for x in left / 2 - SHIFT..=left / 2 + SHIFT {
            let mut cell = [0u8; SAMPLE];
            for (to, from) in cell.chunks_exact_mut(SAMPLE_W).zip(half.chunks_exact(HALF_W)) {
                to.copy_from_slice(&from[x..x + SAMPLE_W]);
            }
            for (i, sample) in samples.chunks_exact(SAMPLE).enumerate() {
                let diff = cell.iter().zip(sample).map(|(&a, &b)| a.abs_diff(b) as u32).sum();
                if diff < best.0 {
                    best = (diff, i as i32);
                }
            }
        }
        if best.1 == UNREAD || (best.0 as f32 / 4.0 / SAMPLE as f32) as f64 > MATCH_MAX {
            break;
        }
        *out = best.1;
    }
    out
}

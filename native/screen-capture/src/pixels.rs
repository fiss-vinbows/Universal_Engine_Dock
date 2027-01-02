//! 画素の並べ替え(GPU から受け取った BGRA を、詰めて並んだ RGB か BGR にする)。

/// source は1行が pitch バイトの BGRA、target は幅×高さ×3 バイト。rgb が true なら R G B、false なら B G R の順で書く。
pub fn copy_bgra(source: &[u8], pitch: usize, width: usize, target: &mut [u8], rgb: bool) {
    #[cfg(target_arch = "x86_64")]
    let fast = is_x86_feature_detected!("ssse3");
    for (from, to) in source.chunks(pitch).zip(target.chunks_exact_mut(width * 3)) {
        let from = &from[..width * 4];
        #[cfg(target_arch = "x86_64")]
        let done = if fast { unsafe { copy_row_ssse3(from, to, rgb) } } else { 0 };
        #[cfg(not(target_arch = "x86_64"))]
        let done = 0;
        copy_row(&from[done * 4..], &mut to[done * 3..], rgb);
    }
}

fn copy_row(from: &[u8], to: &mut [u8], rgb: bool) {
    for (&[b, g, r, _], out) in from.as_chunks::<4>().0.iter().zip(to.as_chunks_mut::<3>().0) {
        *out = if rgb { [r, g, b] } else { [b, g, r] };
    }
}

/// 4画素ずつまとめて並べ替え、済んだ画素の数を返す(行の終わりの数画素は残す)。1画素ずつより約1ミリ秒速い(795×962)。
///
/// # Safety
/// SSSE3 が使える CPU で呼ぶこと。
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "ssse3")]
unsafe fn copy_row_ssse3(from: &[u8], to: &mut [u8], rgb: bool) -> usize {
    use std::arch::x86_64::{__m128i, _mm_loadu_si128, _mm_setr_epi8, _mm_shuffle_epi8, _mm_storeu_si128};

    let order = if rgb {
        _mm_setr_epi8(2, 1, 0, 6, 5, 4, 10, 9, 8, 14, 13, 12, -1, -1, -1, -1)
    } else {
        _mm_setr_epi8(0, 1, 2, 4, 5, 6, 8, 9, 10, 12, 13, 14, -1, -1, -1, -1)
    };
    let mut done = 0;
    // 書くのは16バイトずつ(使うのは12バイト。残りは次の回が上書きする)なので、行の中に収まる間だけ
    while done * 4 + 16 <= from.len() && done * 3 + 16 <= to.len() {
        // 上の条件で、読む16バイトも書く16バイトも from と to の中にある
        unsafe {
            let pixels = _mm_loadu_si128(from.as_ptr().add(done * 4).cast::<__m128i>());
            _mm_storeu_si128(to.as_mut_ptr().add(done * 3).cast::<__m128i>(), _mm_shuffle_epi8(pixels, order));
        }
        done += 4;
    }
    done
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_order_and_skips_padding() {
        let (height, pad) = (3, 8); // 行の終わりに、GPU が足す余りがある。最後の行の余りは無いことがある
        for width in 1..40 {
            let pitch = width * 4 + pad;
            let source: Vec<u8> = (0..pitch * height - pad).map(|i| (i * 7 % 251) as u8).collect();
            for (rgb, order) in [(false, [0, 1, 2]), (true, [2, 1, 0])] {
                let mut out = vec![0; width * height * 3];
                copy_bgra(&source, pitch, width, &mut out, rgb);
                let want: Vec<u8> = (0..height)
                    .flat_map(|y| (0..width).flat_map(move |x| order.map(|c| y * pitch + x * 4 + c)))
                    .map(|i| source[i])
                    .collect();
                assert_eq!(out, want, "幅 {width} rgb {rgb}");
            }
        }
    }
}

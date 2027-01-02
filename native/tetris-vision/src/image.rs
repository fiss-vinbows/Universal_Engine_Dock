//! 画像と、そこから切り出した1マス。

/// 画素ごとの色(R, G, B)
pub type Rgb = [u8; 3];

/// 彩度(RGB の最大 - 最小)がこれ以上の画素を「色が付いている」とみなす
pub const MIN_PIECE_CHROMA: u8 = 60;

/// RGB の画像。メモリの並びは呼ぶ側に任せる(BGRA の画面をそのまま RGB として読める)。
pub struct Image {
    /// 左上の画素の R
    data: *const u8,
    /// 1行下・1列右・次の色までの距離(バイト。負でもよい)
    strides: [isize; 3],
    pub width: usize,
    pub height: usize,
}

impl Image {
    /// # Safety
    /// data と strides が、width×height×3 の読める画像を指すこと。使い終わるまで画像を消さないこと。
    pub unsafe fn new(data: *const u8, strides: [isize; 3], width: usize, height: usize) -> Self {
        Self { data, strides, width, height }
    }

    fn pixel(&self, y: usize, x: usize) -> Rgb {
        assert!(y < self.height && x < self.width);
        let at = y as isize * self.strides[0] + x as isize * self.strides[1];
        // 範囲は上で確かめた。並びが正しいことは new を呼ぶ側が守る
        [0, 1, 2].map(|c| unsafe { *self.data.offset(at + c * self.strides[2]) })
    }

    /// 中の長方形。はみ出した分は切る。何も残らなければ None
    pub fn crop(&self, top: usize, left: usize, height: usize, width: usize) -> Option<Image> {
        let (height, width) = (height.min(self.height.checked_sub(top)?), width.min(self.width.checked_sub(left)?));
        let at = top as isize * self.strides[0] + left as isize * self.strides[1];
        // 残った範囲は、元の画像の中にある
        (height > 0 && width > 0).then(|| Image { data: unsafe { self.data.offset(at) }, strides: self.strides, width, height })
    }

    /// 長方形を写し取る
    pub fn patch(&self, top: usize, left: usize, height: usize, width: usize) -> Patch {
        let mut patch = Patch::new(height, width);
        for y in top..top + height {
            for x in left..left + width {
                patch.push(self.pixel(y, x));
            }
        }
        patch
    }
}

/// 小さい画像1枚。まとめて計算しやすいように、色ごとに分けて持つ。
pub struct Patch {
    pub height: usize,
    pub width: usize,
    pub channels: [Vec<i16>; 3],
}

impl Patch {
    fn new(height: usize, width: usize) -> Self {
        Self { height, width, channels: [0; 3].map(|_| Vec::with_capacity(height * width)) }
    }

    fn push(&mut self, pixel: Rgb) {
        for (channel, value) in self.channels.iter_mut().zip(pixel) {
            channel.push(value.into());
        }
    }

    pub fn len(&self) -> usize {
        self.channels[0].len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn pixel(&self, i: usize) -> Rgb {
        [0, 1, 2].map(|c| self.channels[c][i] as u8)
    }

    /// 画素ごとの、RGB の (最大, 最小)
    pub fn max_min(&self) -> impl Iterator<Item = (u8, u8)> + '_ {
        let [r, g, b] = &self.channels;
        r.iter().zip(g).zip(b).map(|((&r, &g), &b)| (r.max(g).max(b) as u8, r.min(g).min(b) as u8))
    }

    /// 一番近い画素を取って大きさを変える(色を混ぜない)
    pub fn resized(&self, height: usize, width: usize) -> Patch {
        let mut out = Patch::new(height, width);
        for y in 0..height {
            for x in 0..width {
                out.push(self.pixel(y * self.height / height * self.width + x * self.width / width));
            }
        }
        out
    }

    /// 明るさの差を打ち消した画像(画素ごとに、RGB の最小値を引く)
    pub fn without_brightness(&self) -> Patch {
        let mut out = Patch::new(self.height, self.width);
        for (i, (_, min)) in self.max_min().enumerate() {
            out.push(self.pixel(i).map(|v| v - min));
        }
        out
    }

    /// 選んだ画素の、色ごとの中央値の2倍(画素が偶数個だと中央値に .5 が付くので、2倍の整数で持つ)。画素が無ければ None。
    pub fn doubled_median(&self, chosen: impl Fn(usize) -> bool) -> Option<[u32; 3]> {
        let mut counts = [[0u32; 256]; 3];
        let mut total = 0;
        for i in (0..self.len()).filter(|&i| chosen(i)) {
            total += 1;
            for (count, value) in counts.iter_mut().zip(self.pixel(i)) {
                count[value as usize] += 1;
            }
        }
        if total == 0 {
            return None;
        }
        Some(counts.map(|count| nth(&count, (total - 1) / 2) + nth(&count, total / 2)))
    }
}

/// 小さい方から n 番目(0 から)の値
fn nth(count: &[u32; 256], n: u32) -> u32 {
    let mut seen = 0;
    for (value, k) in count.iter().enumerate() {
        seen += k;
        if seen > n {
            return value as u32;
        }
    }
    unreachable!("n は画素の数より小さい")
}

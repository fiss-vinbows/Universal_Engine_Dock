//! puyoai-core が使う std::simd(開発版の Rust にしか無い機能)の代わり。build.ps1 が puyoai-core の中へ写す。
//! 使われている4つの型の、使われている操作だけを、普通の配列で用意する。

#![allow(non_camel_case_types)]

use std::arch::x86_64::{__m128i, __m256i};
use std::mem::transmute;
use std::ops::{Index, IndexMut};

macro_rules! vector {
    ($name:ident, $raw:ident, $element:ty, $count:expr) => {
        #[derive(Clone, Copy)]
        pub struct $name([$element; $count]);

        impl $name {
            #[inline(always)]
            pub fn to_array(self) -> [$element; $count] {
                self.0
            }
        }

        impl From<$raw> for $name {
            #[inline(always)]
            fn from(v: $raw) -> $name {
                $name(unsafe { transmute(v) })
            }
        }

        impl From<$name> for $raw {
            #[inline(always)]
            fn from(v: $name) -> $raw {
                unsafe { transmute(v.0) }
            }
        }

        impl Index<usize> for $name {
            type Output = $element;
            #[inline(always)]
            fn index(&self, i: usize) -> &$element {
                &self.0[i]
            }
        }

        impl IndexMut<usize> for $name {
            #[inline(always)]
            fn index_mut(&mut self, i: usize) -> &mut $element {
                &mut self.0[i]
            }
        }
    };
}

vector!(u64x2, __m128i, u64, 2);
vector!(u16x8, __m128i, u16, 8);
vector!(i16x8, __m128i, i16, 8);
vector!(u64x4, __m256i, u64, 4);

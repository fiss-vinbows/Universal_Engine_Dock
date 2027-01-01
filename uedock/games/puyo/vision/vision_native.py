"""画面の読み取りのうち時間のかかる計算を、Rust 製の puyo_vision.dll(native/puyo-vision/)で行う。

マスの判定・「全消し」の文字に重なったマスの直し・ネクスト・予告のアイコン・点数欄の数字。どれも同じ答えを返す Python 版が
board_reader・pending_icons・score_reader にあり、DLL が無い・読み込めない・計算できない時は、ここの関数が None(直しは False)を
返して Python 版で計算させる。規則を変える時は両方を変える(tests/puyo/test_vision_native.py が突き合わせる)。
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from uedock.engine_registry import bundled_engine
from uedock.paths import app_root

from ..engine.puyo_field import COLS, ROWS
from .cell_classifier import EMPTY, GAME_COLORS, GARBAGE, UNKNOWN

# 配布物では engines/puyo-vision/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
VISION_DLL = bundled_engine("puyo-vision/puyo_vision.dll", app_root() / "native" / "puyo-vision" / "target" / "release" / "puyo_vision.dll")
VERSION = 1  # native/puyo-vision/src/lib.rs の VERSION と同じ値。違う(古い)DLL は使わない

_NAMES = (EMPTY, GARBAGE, *GAME_COLORS, UNKNOWN)  # 並びの順が DLL でのマスの値
_CODES = {name: i for i, name in enumerate(_NAMES)}
_CELLS = ROWS * COLS
_BOARD_SHAPE = (ROWS * 32, COLS * 32)
_BAND_SHAPE = (72, COLS * 32, 3)
_STRIP_SHAPE = (58, 348)
_SAMPLE_SIZE = 21 * 29
_MAX_ICONS = 6
_CHARS = 8

BLANK, UNREAD = -1, -2  # 点数欄のマス: 何も書かれていない・読めない

_Labels = ctypes.c_uint8 * _CELLS
_Fracs = ctypes.c_double * COLS
_Chars = ctypes.c_int32 * _CHARS


class _Icon(ctypes.Structure):
    _fields_ = [("score", ctypes.c_float), ("kind", ctypes.c_int32), ("center", ctypes.c_int32)]


class _Template(ctypes.Structure):
    _fields_ = [("image", ctypes.c_void_p), ("filled", ctypes.c_void_p), ("mask", ctypes.c_void_p),
                ("radius", ctypes.c_uint32), ("small", ctypes.c_uint8), ("block", ctypes.c_uint8)]


def load(path: Path) -> ctypes.CDLL | None:
    """DLL を読み込む。無い・読み込めない・版が違う時は None。"""
    try:
        dll = ctypes.CDLL(str(path))
        dll.vision_version.restype = ctypes.c_uint32
        if dll.vision_version() != VERSION:
            return None
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        dll.vision_board.argtypes = [ptr] * 5
        dll.vision_under_banner.argtypes = [ptr] * 8
        dll.vision_next.argtypes = [ptr, size, size]
        dll.vision_icons.argtypes = [ptr, ptr, ptr, size, ptr]
        dll.vision_digits.argtypes = [ptr, ptr, size, ptr]
    except (OSError, AttributeError):
        return None
    return dll


@lru_cache(maxsize=1)
def _dll() -> ctypes.CDLL | None:
    return load(VISION_DLL)


def available() -> bool:
    """Rust 版で読んでいるか。"""
    return _dll() is not None


def _data(array: np.ndarray, dtype: type, shape: tuple[int, ...]) -> np.ndarray:
    """DLL に渡せる(隙間なく並んだ)配列。型か大きさが違えば ValueError。"""
    if array.dtype != dtype or array.shape != shape:
        raise ValueError(f"配列の形が違います: {array.dtype} {array.shape}")
    return np.ascontiguousarray(array)


def read_cells(
    hsv_raw: np.ndarray, banner_mask: np.ndarray | None
) -> tuple[list[list[str]], set[tuple[int, int]], list[float]] | None:
    """全部のマスの判定・色なのに白い目が無いマス・予告帯の列ごとの白割合(board_reader._read_cells)。"""
    dll = _dll()
    if dll is None:
        return None
    try:
        image = _data(hsv_raw, np.uint8, (*_BOARD_SHAPE, 3))
        mask = _data(banner_mask, np.bool_, _BOARD_SHAPE) if banner_mask is not None else None
    except ValueError:
        return None
    labels, eyeless, fracs = _Labels(), _Labels(), _Fracs()
    if dll.vision_board(image.ctypes.data, mask.ctypes.data if mask is not None else None, labels, eyeless, fracs) < 0:
        return None
    names = [_NAMES[x] for x in labels]
    cells = [names[i:i + COLS] for i in range(0, _CELLS, COLS)]
    return cells, {divmod(i, COLS) for i, x in enumerate(eyeless) if x}, list(fracs)


def fix_under_banner(cells: list[list[str]], hsv_raw: np.ndarray, banner_mask: np.ndarray, ink: np.ndarray, bg) -> bool:  # noqa: ANN001
    """「全消し」の文字に重なって空と読んだマスを直す(board_reader._fix_under_banner)。cells と bg(BannerBackground か None)を
    その場で書き換える。計算できなければ、何も変えずに False。"""
    dll = _dll()
    if dll is None:
        return False
    try:
        image = _data(hsv_raw, np.uint8, (*_BOARD_SHAPE, 3))
        mask, letters = _data(banner_mask, np.bool_, _BOARD_SHAPE), _data(ink, np.bool_, _BOARD_SHAPE)
        prev = _data(bg.prev, np.int16, image.shape) if bg is not None and bg.prev is not None else None
        labels = _Labels(*[_CODES[x] for row in cells for x in row])
    except (ValueError, KeyError):
        return False
    memory = [a.ctypes.data for a in (bg.ref, bg.known, bg.still)] if bg is not None else [None] * 3
    if dll.vision_under_banner(labels, image.ctypes.data, mask.ctypes.data, letters.ctypes.data, *memory,
                               prev.ctypes.data if prev is not None else None) < 0:
        return False
    for r, row in enumerate(cells):
        row[:] = [_NAMES[x] for x in labels[r * COLS:(r + 1) * COLS]]
    return True


def read_next(hsv: np.ndarray) -> tuple[str, str] | None:
    """縦に並んだ2個のぷよの (上, 下)(board_reader.read_next の色の判定)。"""
    dll = _dll()
    if dll is None or hsv.shape[0] < 2 or hsv.shape[1] < 2:
        return None
    image = np.ascontiguousarray(hsv)
    found = dll.vision_next(image.ctypes.data, image.shape[1], image.shape[0])
    return (_NAMES[found % 8], _NAMES[found // 8]) if found >= 0 else None


class IconTemplates:
    """予告のアイコンの見本。items は (種類, 見本, アイコンの外を平均色で塗った見本, マスク, 四角いか)。"""

    def __init__(self, items: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, bool]]) -> None:
        self._kinds = [kind for kind, *_ in items]
        self._images = [[np.ascontiguousarray(a) for a in images] for _, *images, _ in items]  # DLL が読む間、残しておく
        self._raw = (_Template * len(items))(*[
            _Template(*[a.ctypes.data for a in images], images[0].shape[0] // 2, kind.startswith("small"), block)
            for (kind, *_, block), images in zip(items, self._images)
        ])

    def read(self, band_bgr: np.ndarray) -> tuple[tuple[str, ...], tuple[int, ...], tuple[float, ...]] | None:
        """帯のアイコンの (種類, 中心の x, 一致度) を左から順に(pending_icons.PendingIconReader.read)。"""
        dll = _dll()
        if dll is None or band_bgr.shape != _BAND_SHAPE:
            return None
        band, out = np.ascontiguousarray(band_bgr), (_Icon * _MAX_ICONS)()
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        found = dll.vision_icons(band.ctypes.data, hsv.ctypes.data, self._raw, len(self._raw), out)
        if found < 0:
            return None
        icons = out[:found]
        return (tuple("small" if i.kind < 0 else self._kinds[i.kind] for i in icons), tuple(i.center for i in icons),
                tuple(i.score for i in icons))


class DigitSamples:
    """点数欄の文字の見本。samples は、3段階(-1・0・+1)の画像を縦横半分にして1行ずつ並べたもの。"""

    def __init__(self, samples: np.ndarray) -> None:
        self._levels = np.round(samples * 4 + 4).astype(np.uint8) if samples.shape[1:] == (_SAMPLE_SIZE,) and len(samples) else None

    def read(self, strip_gray: np.ndarray) -> list[int] | None:
        """8つのマスの、一番近い見本の番号(score_reader.ScoreReader.read_strip)。BLANK は空白、UNREAD は読めない(その後ろは読まない)。"""
        dll = _dll()
        if dll is None or self._levels is None or strip_gray.shape != _STRIP_SHAPE:
            return None
        strip, out = np.ascontiguousarray(strip_gray), _Chars()
        return list(out) if dll.vision_digits(strip.ctypes.data, self._levels.ctypes.data, len(self._levels), out) >= 0 else None

"""テトリスの画面の読み取りのうち、画素の計算を Rust 製の tetris_vision.dll(native/tetris-vision/)で行う。

盤面のマスの判定(board_reader・template_matcher)と、HOLD・NEXT の1枠の判定(next_hold_reader)。どれも同じ答えを返す
Python 版があり、DLL が無い・読み込めない・計算できない時は、ここの関数が None を返して Python 版で計算させる。
規則を変える時は両方を変える(tests/tetris/test_vision_native.py が突き合わせる)。
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path

import numpy as np

from uedock.engine_registry import bundled_engine
from uedock.paths import app_root

from .piece_colors import RGB
from .template_matcher import TEMPLATE_NAMES, get_template_representative_colors, get_templates

# 配布物では engines/tetris-vision/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
VISION_DLL = bundled_engine(
    "tetris-vision/tetris_vision.dll", app_root() / "native" / "tetris-vision" / "target" / "release" / "tetris_vision.dll"
)
VERSION = 1  # native/tetris-vision/src/lib.rs の VERSION と同じ値。違う(古い)DLL は使わない

# 並びの順が DLL でのマスの値(native/tetris-vision/src/board.rs)
_NAMES: tuple[str | None, ...] = (*TEMPLATE_NAMES, "GARBAGE", "UNKNOWN", None)
_CODES = {name: i for i, name in enumerate(_NAMES)}
_SLOT_EMPTY = len(TEMPLATE_NAMES)


class _Image(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("strides", ctypes.c_ssize_t * 3), ("width", ctypes.c_size_t), ("height", ctypes.c_size_t)]


def load(path: Path) -> ctypes.CDLL | None:
    """DLL を読み込む。無い・読み込めない・版が違う時は None。"""
    try:
        dll = ctypes.CDLL(str(path))
        dll.tetris_vision_version.restype = ctypes.c_uint32
        if dll.tetris_vision_version() != VERSION:
            return None
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        dll.tetris_vision_board.argtypes = [ptr, size, size, ptr, ptr, ptr, ptr]
        dll.tetris_vision_slot.argtypes = [ptr, ptr]
    except (OSError, AttributeError):
        return None
    return dll


@lru_cache(maxsize=1)
def _dll() -> ctypes.CDLL | None:
    return load(VISION_DLL)


def available() -> bool:
    """Rust 版で読んでいるか。"""
    return _dll() is not None


def _image(array: np.ndarray) -> _Image | None:
    """DLL に渡す画像。写さずに場所だけを渡すので、使い終わるまで array を残しておくこと。"""
    if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] != 3 or array.size == 0:
        return None
    return _Image(array.ctypes.data, (ctypes.c_ssize_t * 3)(*array.strides), array.shape[1], array.shape[0])


def read_board(
    board_image: np.ndarray, cols: int, rows: int, previous_grid: list[list[str | None]] | None
) -> tuple[list[list[str | None]], list[list[RGB]]] | None:
    """マスごとの種類と、I/J の判定に使う色(board_reader.read_board_grid_with_samples)。"""
    dll = _dll()
    image = _image(board_image)
    templates = get_templates()
    raw_templates = [_image(templates[name]) for name in TEMPLATE_NAMES]
    if dll is None or image is None or None in raw_templates:
        return None
    size = cols * rows
    previous = None
    if previous_grid is not None:
        codes = [_CODES.get(cell, -1) for row in previous_grid for cell in row]
        if len(codes) != size or -1 in codes:
            return None
        previous = (ctypes.c_uint8 * size)(*codes)
    cells, colors = (ctypes.c_uint8 * size)(), (ctypes.c_uint8 * (size * 3))()
    if dll.tetris_vision_board(ctypes.byref(image), cols, rows, (_Image * len(raw_templates))(*raw_templates), previous, cells, colors) < 0:
        return None
    names = [_NAMES[cell] for cell in cells]
    values = iter(colors)
    samples = [RGB(r, g, b) for r, g, b in zip(values, values, values)]
    starts = range(0, size, cols)
    return [names[i:i + cols] for i in starts], [samples[i:i + cols] for i in starts]


def read_slot(patch_image: np.ndarray) -> tuple[str | None, bool] | None:
    """HOLD・NEXT の1枠の (種類, 確かに空欄か)(next_hold_reader.read_patch)。"""
    dll = _dll()
    image = _image(patch_image)
    references = get_template_representative_colors()
    if dll is None or image is None or len(references) != len(TEMPLATE_NAMES):
        return None
    colors = np.array([references[name] for name in TEMPLATE_NAMES], dtype=np.float32)
    found = dll.tetris_vision_slot(ctypes.byref(image), colors.ctypes.data)
    if found < 0:
        return None
    return (_NAMES[found], False) if found < _SLOT_EMPTY else (None, found == _SLOT_EMPTY)

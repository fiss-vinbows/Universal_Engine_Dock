"""テトリスの画面の読み取りを、Rust 製の tetris_vision.dll(native/tetris-vision/)で行う。

read_screen() が、撮った画面1枚をまとめて読む(recognition.py の recognize)。read_board() と read_slot() は、その中の
画素の計算だけをする(board_reader・template_matcher・next_hold_reader)。
どれも同じ答えを返す Python 版があり、DLL が無い・読み込めない・計算できない時は、Python 版で計算させる(read_screen() は
CannotRead を投げ、ほかの2つは None を返す)。
規則を変える時は両方を変える(tests/tetris/test_vision_native.py が突き合わせる)。
"""

from __future__ import annotations

import ctypes
from collections.abc import Sequence
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import NamedTuple

import numpy as np

from uedock.engine_registry import bundled_engine
from uedock.paths import app_root

from .piece_colors import RGB
from .template_matcher import TEMPLATE_NAMES, get_template_representative_colors, get_templates

# 配布物では engines/tetris-vision/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
VISION_DLL = bundled_engine(
    "tetris-vision/tetris_vision.dll", app_root() / "native" / "tetris-vision" / "target" / "release" / "tetris_vision.dll"
)
VERSION = 2  # native/tetris-vision/src/lib.rs の VERSION と同じ値。違う(古い)DLL は使わない

# 並びの順が DLL でのマスの値(native/tetris-vision/src/board.rs)
_NAMES: tuple[str | None, ...] = (*TEMPLATE_NAMES, "GARBAGE", "UNKNOWN", None)
_CODES = {name: i for i, name in enumerate(_NAMES)}
_SLOT_EMPTY = len(TEMPLATE_NAMES)
_NO_PENDING = 255

Grid = Sequence[Sequence[str | None]]
Rect = tuple[int, int, int, int]  # (左, 上, 幅, 高さ)


class _Image(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("strides", ctypes.c_ssize_t * 3), ("width", ctypes.c_size_t), ("height", ctypes.c_size_t)]


class _Request(ctypes.Structure):
    _fields_ = [
        ("image", _Image),
        ("rects", ctypes.c_void_p), ("rect_count", ctypes.c_size_t),
        ("cols", ctypes.c_size_t), ("rows", ctypes.c_size_t),
        ("templates", ctypes.c_void_p), ("slot_colors", ctypes.c_void_p),
        ("piece", ctypes.c_int32), ("falling_limit", ctypes.c_int32),
        ("confirmed", ctypes.c_char_p), ("pending", ctypes.c_char_p), ("pending_since", ctypes.c_void_p),
        ("references", ctypes.c_char_p), ("reference_count", ctypes.c_size_t),
        ("now", ctypes.c_double),
    ]


class _Reading(ctypes.Structure):
    _fields_ = [
        *((name, ctypes.c_int32) for name in ("piece", "min_row", "hold", "falling_limit", "raw_falling_limit", "rise")),
        *((name, ctypes.c_void_p) for name in ("next", "board", "confirmed", "pending", "pending_since")),
    ]


class ScreenReading(NamedTuple):
    """read_screen() の答え。意味は recognition.py の RecognitionResult の同じ項目にある。"""

    current_piece: str | None
    current_piece_min_row: int
    hold_piece: str | None
    hold_known: bool
    next_slots: tuple[str | None, ...]
    board: list[list[str | None]]
    confirmed_grid: list[list[str | None]]
    pending_grid: list[list[tuple[str | None, float] | None]]
    settled_top_row: int
    raw_settled_top_row: int
    garbage_rise: int


class CannotRead(Exception):
    """Rust 版では読めない(DLL が無い・渡せない形の値)。Python 版で読む。"""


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
        dll.tetris_vision_screen.argtypes = [ptr, ptr]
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


def _template_images() -> ctypes.Array | None:
    """DLL に渡す、見本の画像の並び。"""
    images = [_image(get_templates()[name]) for name in TEMPLATE_NAMES]
    return None if None in images else (_Image * len(images))(*images)


def _slot_colors() -> np.ndarray | None:
    """DLL に渡す、見本ごとのミノの本体の色。"""
    references = get_template_representative_colors()
    if len(references) != len(TEMPLATE_NAMES):
        return None
    return np.array([references[name] for name in TEMPLATE_NAMES], dtype=np.float32)


def _encode(grid: Grid, size: int) -> bytes | None:
    """盤面を、DLL でのマスの値の並びにする。大きさが違う・知らない値がある時は None。"""
    try:
        codes = bytes([_CODES[cell] for row in grid for cell in row])
    except KeyError:
        return None
    return codes if len(codes) == size else None


def _decode(codes: Sequence[int], cols: int) -> list[list[str | None]]:
    names = [_NAMES[code] for code in codes]
    return [names[i:i + cols] for i in range(0, len(names), cols)]


def read_screen(
    image: np.ndarray,
    board_rect: Rect,
    hold_rect: Rect,
    next_rects: Sequence[Rect],
    cols: int,
    rows: int,
    now: float,
    piece: str | None = None,
    settled_top_row: int | None = None,
    confirmed_grid: Grid | None = None,
    pending_grid: Sequence[Sequence[tuple[str | None, float] | None]] | None = None,
    rise_references: Sequence[Grid | None] = (),
) -> ScreenReading | None:
    """撮った画面1枚を読む。場所は image の左上から数える。piece から後は、前の読み取りから引き継ぐもの。

    対局中の画面ではない時は None。Rust 版で読めない時は CannotRead を投げる。
    """
    dll, screen, templates, slot_colors = _dll(), _image(image), _template_images(), _slot_colors()
    if dll is None or screen is None or templates is None or slot_colors is None:
        raise CannotRead
    size = cols * rows
    rects = [board_rect, hold_rect, *next_rects]
    if size <= 0 or any(value < 0 for rect in rects for value in rect) or (settled_top_row or 0) > rows:
        raise CannotRead
    rect_values = (ctypes.c_size_t * (4 * len(rects)))(*chain.from_iterable(rects))
    request = _Request(
        image=screen, rects=ctypes.addressof(rect_values), rect_count=len(rects), cols=cols, rows=rows,
        templates=ctypes.addressof(templates), slot_colors=slot_colors.ctypes.data,
        piece=TEMPLATE_NAMES.index(piece) if piece in TEMPLATE_NAMES else -1,
        falling_limit=-1 if settled_top_row is None else settled_top_row, now=now,
    )
    if confirmed_grid is not None:
        grids = [_encode(grid, size) for grid in (confirmed_grid, *rise_references) if grid is not None]
        if None in grids:
            raise CannotRead
        request.confirmed, request.references, request.reference_count = grids[0], b"".join(grids[1:]), len(grids) - 1
        if pending_grid is not None:
            waiting = list(chain.from_iterable(pending_grid))
            if len(waiting) != size:
                raise CannotRead
            request.pending = bytes([_NO_PENDING if cell is None else _CODES[cell[0]] for cell in waiting])
            since = (ctypes.c_double * size)(*[0.0 if cell is None else cell[1] for cell in waiting])
            request.pending_since = ctypes.addressof(since)

    slots, times = (ctypes.c_int32 * len(next_rects))(), (ctypes.c_double * size)()
    board, confirmed, pending = [(ctypes.c_uint8 * size)() for _ in range(3)]
    out = _Reading()
    out.next, out.pending_since = ctypes.addressof(slots), ctypes.addressof(times)
    out.board, out.confirmed, out.pending = (ctypes.addressof(a) for a in (board, confirmed, pending))
    found = dll.tetris_vision_screen(ctypes.byref(request), ctypes.byref(out))
    if found < 0:
        raise CannotRead
    if found == 0:
        return None
    waiting = [None if code == _NO_PENDING else (_NAMES[code], since) for code, since in zip(pending, times)]
    return ScreenReading(
        current_piece=_NAMES[out.piece] if out.piece >= 0 else None,
        current_piece_min_row=out.min_row,
        hold_piece=_NAMES[out.hold] if out.hold < _SLOT_EMPTY else None,
        hold_known=out.hold <= _SLOT_EMPTY,
        next_slots=tuple(_NAMES[slot] if slot < _SLOT_EMPTY else None for slot in slots),
        board=_decode(board, cols),
        confirmed_grid=_decode(confirmed, cols),
        pending_grid=[waiting[i:i + cols] for i in range(0, size, cols)],
        settled_top_row=out.falling_limit,
        raw_settled_top_row=out.raw_falling_limit,
        garbage_rise=out.rise,
    )


def read_board(
    board_image: np.ndarray, cols: int, rows: int, previous_grid: list[list[str | None]] | None
) -> tuple[list[list[str | None]], list[list[RGB]]] | None:
    """マスごとの種類と、I/J の判定に使う色(board_reader.read_board_grid_with_samples)。"""
    dll, image, templates = _dll(), _image(board_image), _template_images()
    if dll is None or image is None or templates is None:
        return None
    size = cols * rows
    previous = None if previous_grid is None else _encode(previous_grid, size)
    if previous_grid is not None and previous is None:
        return None
    cells, colors = (ctypes.c_uint8 * size)(), (ctypes.c_uint8 * (size * 3))()
    if dll.tetris_vision_board(ctypes.byref(image), cols, rows, templates, previous, cells, colors) < 0:
        return None
    values = iter(colors)
    samples = [RGB(r, g, b) for r, g, b in zip(values, values, values)]
    return _decode(cells, cols), [samples[i:i + cols] for i in range(0, size, cols)]


def read_slot(patch_image: np.ndarray) -> tuple[str | None, bool] | None:
    """HOLD・NEXT の1枠の (種類, 確かに空欄か)(next_hold_reader.read_patch)。"""
    dll, image, colors = _dll(), _image(patch_image), _slot_colors()
    if dll is None or image is None or colors is None:
        return None
    found = dll.tetris_vision_slot(ctypes.byref(image), colors.ctypes.data)
    if found < 0:
        return None
    return (_NAMES[found], False) if found < _SLOT_EMPTY else (None, found == _SLOT_EMPTY)

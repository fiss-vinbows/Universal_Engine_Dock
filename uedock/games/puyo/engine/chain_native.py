"""連鎖の点数計算(再現・見えない13段目の逆算・同時消しの色数)を、Rust 製の puyo_chain.dll(native/puyo-chain/)で行う。

Python 版(chain_sim・chain_infer)と同じ名前・同じ引数で、同じ答えを返す。DLL が無い・読み込めない・計算できない時は、
その場で Python 版で計算する。規則を変える時は、Python 版と Rust 版の両方を変える(tests/puyo/test_chain_native.py が突き合わせる)。
"""

from __future__ import annotations

import ctypes
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from uedock.engine_registry import bundled_engine
from uedock.paths import app_root

from ..vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE, UNKNOWN
from . import chain_infer, chain_sim
from .chain_sim import ChainResult
from .puyo_field import COLS, ROWS

# 配布物では engines/puyo-chain/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
CHAIN_DLL = bundled_engine("puyo-chain/puyo_chain.dll", app_root() / "native" / "puyo-chain" / "target" / "release" / "puyo_chain.dll")
VERSION = 2  # native/puyo-chain/src/lib.rs の VERSION と同じ値。違う(古い)DLL は使わない

Board = list[list[str]]

_CELLS = ROWS * COLS
_NAMES = (EMPTY, GARBAGE, *GAME_COLORS, UNKNOWN)  # 並びの順が DLL でのマスの値
_CODES = {name: i for i, name in enumerate(_NAMES)}
_MAX_STEPS = 64


class _Answer(ctypes.Structure):
    """native/puyo-chain/src/lib.rs の Answer。"""

    _fields_ = [
        ("score", ctypes.c_int64), ("totals", ctypes.c_int64 * _MAX_STEPS), ("step_cleared", ctypes.c_uint32 * _MAX_STEPS),
        ("steps", ctypes.c_uint32), ("cleared", ctypes.c_uint32), ("last", ctypes.c_uint8 * _CELLS), ("before", ctypes.c_uint8 * _CELLS),
    ]

    def result(self) -> ChainResult:
        n = self.steps
        return ChainResult(steps=n, score=self.score, cleared=self.cleared, final=_board(self.last),
                           step_cleared=tuple(self.step_cleared[:n]), step_totals=tuple(self.totals[:n]))


class _Unavailable(Exception):
    """DLL で計算できない(Python 版で計算する)。"""


def load(path: Path) -> ctypes.CDLL | None:
    """DLL を読み込む。無い・読み込めない・版が違う時は None。"""
    try:
        dll = ctypes.CDLL(str(path))
        dll.chain_version.restype = ctypes.c_uint32
        if dll.chain_version() != VERSION:
            return None
        cells, totals, size, u32 = ctypes.c_char_p, ctypes.POINTER(ctypes.c_int64), ctypes.c_size_t, ctypes.c_uint32
        out = ctypes.POINTER(_Answer)
        dll.chain_simultaneous_colors.argtypes = [ctypes.c_int64, ctypes.c_int64]
        dll.chain_simulate.argtypes = [cells, u32, out]
        dll.chain_infer.argtypes = [cells, cells, size, totals, size, out]
        dll.chain_resume.argtypes = [cells, size, totals, size, out]
        dll.chain_hidden_row_settled.argtypes = [cells, cells, size, u32]
    except (OSError, AttributeError):
        return None
    return dll


@lru_cache(maxsize=1)
def _dll() -> ctypes.CDLL | None:
    return load(CHAIN_DLL)


def available() -> bool:
    """Rust 版で計算しているか。"""
    return _dll() is not None


def _call(name: str, *args) -> int:  # noqa: ANN002
    dll = _dll()
    if dll is None:
        raise _Unavailable
    found = getattr(dll, name)(*args)
    if found < 0:
        raise _Unavailable
    return found


def _cells(boards: Iterable[Board]) -> bytes:
    """盤面を続けて並べたバイト列。"""
    out = bytearray()
    for board in boards:
        try:
            cells = bytes([_CODES[x] for row in board for x in row])
        except KeyError as exc:  # DLL の知らない値
            raise _Unavailable from exc
        if len(cells) != _CELLS:
            raise _Unavailable
        out += cells
    return bytes(out)


def _board(cells) -> Board:  # noqa: ANN001
    names = [_NAMES[x] for x in cells]
    return [names[i:i + COLS] for i in range(0, _CELLS, COLS)]


def _totals(totals) -> tuple[ctypes.Array, int]:  # noqa: ANN001
    return (ctypes.c_int64 * len(totals))(*totals), len(totals)


def simulate_chain(cells: Board, first_step: int = 0) -> ChainResult:
    """盤面からの連鎖の再現(chain_sim.simulate_chain)。"""
    out = _Answer()
    try:
        _call("chain_simulate", _cells([cells]), first_step, out)
    except _Unavailable:
        return chain_sim.simulate_chain(cells, first_step)
    return out.result()


def simultaneous_colors(steps: int, score: int) -> int:
    """1連鎖の点数から割り出した、同時に消える色の数(chain_sim.simultaneous_colors)。"""
    try:
        return _call("chain_simultaneous_colors", steps, score)
    except _Unavailable:
        return chain_sim.simultaneous_colors(steps, score)


def infer_chain(before: Board, seen: list[Board], totals: list[int]) -> tuple[ChainResult, Board] | None:
    """13段目を決め直した (再現, 発火直前の盤面)(chain_infer.infer_chain)。"""
    out = _Answer()
    try:
        found = _call("chain_infer", _cells([before]), _cells(seen), len(seen), *_totals(totals), out)
    except _Unavailable:
        return chain_infer.infer_chain(before, seen, totals)
    return (out.result(), _board(out.before)) if found else None


def resume_chain(seen: list[Board], totals: list[int]) -> ChainResult | None:
    """途中で見えた盤面からの再現(chain_infer.resume_chain)。"""
    out = _Answer()
    try:
        found = _call("chain_resume", _cells(seen), len(seen), *_totals(totals), out)
    except _Unavailable:
        return chain_infer.resume_chain(seen, totals)
    return out.result() if found else None


def hidden_row_settled(before: Board, seen: list[Board], known: frozenset[int] = frozenset()) -> bool:
    """連鎖が13段目の中身によって変わらないか(chain_infer.hidden_row_settled)。"""
    try:
        return bool(_call("chain_hidden_row_settled", _cells([before]), _cells(seen), len(seen), sum(1 << c for c in known)))
    except _Unavailable:
        return chain_infer.hidden_row_settled(before, seen, known)

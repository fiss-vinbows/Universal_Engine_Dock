"""状態追跡(tracker.PlayerTracker)を、Rust 製の puyo_chain.dll(native/puyo-chain/src/tracker.rs)で行う。

PlayerTracker は Python 版と同じ名前の項目・メソッドを持ち、同じ答えを返す。状態は Rust と同じメモリに置き、項目を読む時に
Python の値へ直す。読んだ盤面などは写しなので、変える時は中身を書き換えずに、項目へ入れ直す。
DLL が使えない時は Python 版の追跡を作り、1回だけ計算できなかった時は、その回を Python 版で計算する。
規則を変える時は、Python 版と Rust 版の両方を変える(tests/puyo/test_tracker_native.py が突き合わせる)。
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from typing import Any

from ..vision.cell_classifier import EMPTY, UNKNOWN
from . import tracker
from .chain_native import _CELLS, _CODES, _MAX_STEPS, _NAMES, CHAIN_DLL, _board, _cells, _totals, _Unavailable, load
from .chain_sim import ChainResult
from .puyo_field import COLS, ROWS
from .tracker import Pair, Snapshot, TrackerEvent

_OUT_SIZE = 1 << 16  # 1回分の出来事の文の上限(バイト)

Board = list[list[str]]


# ---- Rust のメモリと Python の値の対応(形は native/puyo-chain/src/state.rs とそろえる) ----


class _Kind:
    """そのままの値(数・真偽)。"""

    def __init__(self, ctype: Any) -> None:
        self.ctype = ctype

    def read(self, raw: Any) -> Any:
        return raw

    def write(self, value: Any) -> Any:
        return value


class _Color(_Kind):
    def __init__(self) -> None:
        super().__init__(ctypes.c_uint8)

    def read(self, raw: int) -> str:
        return _NAMES[raw]

    def write(self, value: str) -> int:
        return _CODES[value]


class _Array(_Kind):
    """決まった数の並び。make は Python での入れ物。"""

    def __init__(self, item: _Kind, size: int, make: type) -> None:
        super().__init__(item.ctype * size)
        self.item, self.make = item, make

    def read(self, raw: Any) -> Any:
        return self.make(self.item.read(x) for x in raw)

    def write(self, value: Any) -> Any:
        return self.ctype(*(self.item.write(x) for x in value))


class _BoardKind(_Kind):
    def __init__(self) -> None:
        super().__init__(ctypes.c_uint8 * _CELLS)

    def read(self, raw: Any) -> Board:
        return _board(raw)

    def write(self, value: Board) -> Any:
        return self.ctype.from_buffer_copy(_cells([value]))


class _Taught(_Array):
    """列 → 色。色の無い列は EMPTY。"""

    def __init__(self) -> None:
        super().__init__(_COLOR, COLS, list)

    def read(self, raw: Any) -> dict[int, str]:
        return {c: _NAMES[x] for c, x in enumerate(raw) if x}

    def write(self, value: dict[int, str]) -> Any:
        return super().write([value.get(c, EMPTY) for c in range(COLS)])


def _structure(*fields: tuple[str, Any]) -> type[ctypes.Structure]:
    return type("_Struct", (ctypes.Structure,), {"_fields_": list(fields)})


class _Tuple(_Kind):
    def __init__(self, *items: _Kind) -> None:
        self.items = [(f"f{i}", item) for i, item in enumerate(items)]
        super().__init__(_structure(*((name, item.ctype) for name, item in self.items)))

    def read(self, raw: Any) -> tuple:
        return tuple(item.read(getattr(raw, name)) for name, item in self.items)

    def write(self, value: tuple) -> Any:
        return self.ctype(*(item.write(v) for (_, item), v in zip(self.items, value, strict=True)))


class _Opt(_Kind):
    """値か None。"""

    def __init__(self, item: _Kind) -> None:
        super().__init__(_structure(("some", ctypes.c_bool), ("value", item.ctype)))
        self.item = item

    def read(self, raw: Any) -> Any:
        return self.item.read(raw.value) if raw.some else None

    def write(self, value: Any) -> Any:
        return self.ctype() if value is None else self.ctype(True, self.item.write(value))


class _List(_Kind):
    """size 個までの並び。多すぎる時は新しい方を残す。"""

    def __init__(self, item: _Kind, size: int) -> None:
        super().__init__(_structure(("len", ctypes.c_uint32), ("items", item.ctype * size)))
        self.item, self.size = item, size

    def read(self, raw: Any) -> list:
        return [self.item.read(x) for x in raw.items[:raw.len]]

    def write(self, value: list) -> Any:
        out = self.ctype(len=min(len(value), self.size))
        for i, x in enumerate(value[-self.size:]):
            out.items[i] = self.item.write(x)
        return out


class _Text(_List):
    def __init__(self) -> None:
        super().__init__(_Kind(ctypes.c_uint8), 96)

    def read(self, raw: Any) -> str:
        return bytes(raw.items[:raw.len]).decode()

    def write(self, value: str) -> Any:
        return super().write(value.encode())


class _HintCells(_List):
    """(行, 列) → 色。"""

    def __init__(self) -> None:
        super().__init__(_PLACED, 4)

    def read(self, raw: Any) -> dict[tuple[int, int], str]:
        return {(r, c): color for r, c, color in super().read(raw)}

    def write(self, value: dict[tuple[int, int], str]) -> Any:
        if len(value) > self.size or any(r >= ROWS or not 0 <= c < COLS for r, c in value):
            raise _Unavailable
        return super().write([(r, c, color) for (r, c), color in value.items()])


class _Replay(_Kind):
    def __init__(self) -> None:
        super().__init__(_structure(
            ("steps", ctypes.c_int32), ("score", ctypes.c_int64), ("cleared", ctypes.c_int32), ("last", _BOARD.ctype),
            ("step_cleared", ctypes.c_int32 * _MAX_STEPS), ("step_totals", ctypes.c_int64 * _MAX_STEPS),
        ))

    def read(self, raw: Any) -> ChainResult:
        n = raw.steps
        return ChainResult(steps=n, score=raw.score, cleared=raw.cleared, final=_board(raw.last),
                           step_cleared=tuple(raw.step_cleared[:n]), step_totals=tuple(raw.step_totals[:n]))

    def write(self, value: ChainResult) -> Any:
        if value.steps > _MAX_STEPS:
            raise _Unavailable
        out = self.ctype(steps=value.steps, score=value.score, cleared=value.cleared, last=_BOARD.write(value.final))
        for i, (cleared, total) in enumerate(zip(value.step_cleared, value.step_totals, strict=True)):
            out.step_cleared[i], out.step_totals[i] = cleared, total
        return out


_FLAG, _INT, _LONG, _TIME = (_Kind(t) for t in (ctypes.c_bool, ctypes.c_int32, ctypes.c_int64, ctypes.c_double))
_COLOR, _BOARD, _TEXT = _Color(), _BoardKind(), _Text()
_PAIR = _Array(_COLOR, 2, tuple)
_PLACED = _Tuple(_INT, _INT, _COLOR)
_REPLAY = _Replay()
_OPT_FLAG, _OPT_TIME, _OPT_PAIR, _OPT_BOARD = _Opt(_FLAG), _Opt(_TIME), _Opt(_PAIR), _Opt(_BOARD)
_BOARD_AT = _Tuple(_BOARD, _TIME)

# state.rs の State の項目(同じ順)。名前は Python 版の項目の名前
_FIELDS: dict[str, _Kind] = {
    "settled": _BOARD,
    "current_pair": _OPT_PAIR,
    "next1": _OPT_PAIR,
    "next2": _OPT_PAIR,
    "turn": _INT,
    "rival": _FLAG,
    "_chain_scored_t": _TIME,
    "chain_active": _FLAG,
    "all_clear": _FLAG,
    "chain_steps": _INT,
    "chain_dropped": _INT,
    "chain_bonus": _FLAG,
    "chain_before": _OPT_BOARD,
    "chain_step_drops": _List(_INT, 64),
    "chain_observed": _OPT_BOARD,
    "chain_expected": _Opt(_REPLAY),
    "chain_seen": _List(_BOARD, 128),
    "_chain_seen_prev": _OPT_BOARD,
    "_chain_total": _Opt(_Tuple(_LONG, _TIME)),
    "_chain_first": _Opt(_Tuple(_REPLAY, _BOARD)),
    "_refined_with": _Array(_INT, 2, tuple),
    "chain_started_t": _TIME,
    "chain_score": _LONG,
    "_chain_last_change_t": _TIME,
    "pending_garbage": _INT,
    "settling": _FLAG,
    "_observed": _OPT_BOARD,
    "_observed_since": _TIME,
    "_observed_candidate": _Opt(_Tuple(_BOARD, _INT)),
    "_settled_count": _INT,
    "_raised_baseline_poppable": _OPT_FLAG,
    "_garbage_only_loss_since": _OPT_TIME,
    "_last_chain_step_t": _TIME,
    "_pending_candidate": _Opt(_Tuple(_INT, _TIME)),
    "_next_candidate": _Opt(_Tuple(_PAIR, _PAIR, _INT)),
    "_expected": _OPT_BOARD,
    "_next_mismatch_frames": _INT,
    "_hidden": _Array(_COLOR, COLS, list),
    "_incoming_garbage": _INT,
    "_incoming_garbage_t": _TIME,
    "_chain_pending_drop": _INT,
    "_chain_pending_drop_t": _TIME,
    "settling_since": _TIME,
    "last_unknown": _FLAG,
    "observed_count": _INT,
    "last_garbage_wait": _TEXT,
    "observed_cells": _OPT_BOARD,
    "observed_cells_eyed": _OPT_BOARD,
    "_floating": _BOARD,
    "_last_raw": _OPT_BOARD,
    "last_poppable": _FLAG,
    "last_take_in_t": _TIME,
    "last_take_in_reason": _TEXT,
    "_poppable_since": _OPT_TIME,
    "_last_placed_pair": _OPT_PAIR,
    "_next_unknown_since": _OPT_TIME,
    "_covered_since": _OPT_TIME,
    "_all_clear_pending": _FLAG,
    "_placed_candidate": _Opt(_BOARD_AT),
    "_placed_by_board": _FLAG,
    "_covered_skips": _INT,
    "_same_pair_wait": _Opt(_Tuple(_BOARD, _TIME, _INT)),
    "_same_pair_prev_placed": _OPT_BOARD,
    "_after_chain_evidence": _INT,
    "_spawned_in_chain": _FLAG,
    "_spawned_in_chain_t": _TIME,
    "_spawn_wait_since": _OPT_TIME,
    "_spawn_wait_frames": _INT,
    "_spawn_wait_logged": _INT,
    "_initial_pair_pending": _FLAG,
    "_prestart_first": _OPT_PAIR,
    "_prestart_shifted": _FLAG,
    "start_confirmed": _FLAG,
    "_prestart_swap_t": _OPT_TIME,
    "_prestart_swap_seen_t": _OPT_TIME,
    "_next_candidate_t": _OPT_TIME,
    "start_hint": _Opt(_Tuple(_OPT_PAIR, _OPT_PAIR, _OPT_PAIR)),
    "_start_axis_candidate": _Opt(_Tuple(_COLOR, _INT)),
    "_spawn_color_since": _Opt(_Tuple(_COLOR, _TIME)),
    "_initial_candidate": _Opt(_Tuple(_PAIR, _INT, _INT, _TIME)),
    "_initial_spawn_t": _OPT_TIME,
    "_loss_candidate": _Opt(_Tuple(_BOARD, _INT, _TIME)),
    "_await_spawn_after_chain": _FLAG,
    "_trigger_candidate": _Opt(_BOARD_AT),
    "_placement_hint": _Opt(_Tuple(_PAIR, _HintCells())),
    "_hint_noted": _FLAG,
    "_pending_hidden": _List(_Tuple(_INT, _COLOR, _Opt(_PLACED)), 32),
    "placement_taught": _FLAG,
    "taught_hidden": _Taught(),
    "taught_board": _OPT_BOARD,
    "carry": _LONG,
    "target_point": _LONG,
    "chain_before_source": _TEXT,
    "_recent_boards": _List(_Tuple(_TIME, _BOARD, _INT), 21),
}
# Python 版では、別の形で持っている項目
_OWN_FIELDS = {"_floating", "_last_raw", "_hint_noted"}

_State = _structure(*((name, kind.ctype) for name, kind in _FIELDS.items()))
_SNAP = _structure(("t", ctypes.c_double), ("cells", _BOARD.ctype), ("next1", _PAIR.ctype), ("next2", _PAIR.ctype),
                   ("pending_garbage", ctypes.c_int32), ("eyeless", ctypes.c_uint8 * _CELLS))


@lru_cache(maxsize=1)
def _dll() -> ctypes.CDLL | None:
    """追跡に使える DLL。無い・版や表の形が違う時は None。"""
    dll = load(CHAIN_DLL)
    if dll is None:
        return None
    try:
        dll.tracker_sizes.restype = ctypes.c_uint64
        if dll.tracker_sizes() != ctypes.sizeof(_State) << 32 | ctypes.sizeof(_SNAP):
            return None
        state, snap, size = ctypes.POINTER(_State), ctypes.POINTER(_SNAP), ctypes.c_size_t
        dll.tracker_begin.argtypes, dll.tracker_begin.restype = [state], None
        dll.tracker_update.argtypes = [state, snap, ctypes.c_char_p, size]
        dll.tracker_catch_up.argtypes = [state, snap, ctypes.c_int32, ctypes.POINTER(_PAIR.ctype), ctypes.c_char_p, size]
        dll.tracker_refine.argtypes = [state, ctypes.POINTER(ctypes.c_int64), size]
        dll.tracker_with_invisible.argtypes = [state, ctypes.c_char_p, ctypes.POINTER(_BOARD.ctype)]
    except AttributeError:
        return None
    return dll


def available() -> bool:
    """Rust 版で追跡するか。"""
    return _dll() is not None


def _snap(snap: Snapshot) -> Any:
    try:
        out = _SNAP(snap.t, _BOARD.write(snap.cells), _PAIR.write(snap.next1), _PAIR.write(snap.next2), snap.pending_garbage)
    except KeyError as exc:  # DLL の知らない色
        raise _Unavailable from exc
    for r, c in snap.eyeless_cells:
        out.eyeless[r * COLS + c] = 1
    return out


class _Field:
    """状態の項目1つ。中身が変わらない間は、同じ物を返す。"""

    def __init__(self, name: str, kind: _Kind) -> None:
        self.name, self.kind = name, kind
        self.plain = type(kind) is _Kind

    def __get__(self, owner: PlayerTracker | None, _type: type | None = None) -> Any:
        if owner is None:
            return self
        raw = getattr(owner._state, self.name)
        if self.plain:
            return raw
        now = bytes(raw) if not isinstance(raw, int) else raw
        kept = owner._read.get(self.name)
        if kept is None or kept[0] != now:
            kept = owner._read[self.name] = (now, self.kind.read(raw))
        return kept[1]

    def __set__(self, owner: PlayerTracker, value: Any) -> None:
        setattr(owner._state, self.name, self.kind.write(value))


class PlayerTracker:
    """Rust 版の追跡。DLL が使えない時は、Python 版の追跡ができる。"""

    def __new__(cls, rival: bool = False) -> PlayerTracker:
        return super().__new__(cls) if available() else tracker.PlayerTracker(rival=rival)  # type: ignore[return-value]

    def __init__(self, rival: bool = False) -> None:
        self._state, self._read = _State(), {}
        self._out = ctypes.create_string_buffer(_OUT_SIZE)
        self.pair_by_turn: dict[int, Pair] = {}  # 手番ごとの操作中の組ぷよ
        _dll().tracker_begin(self._state)
        self.rival = rival

    # ---- 追跡を進める ----

    def update(self, snap: Snapshot) -> list[TrackerEvent]:
        try:
            events = self._events(snap.t, _dll().tracker_update(self._state, _snap(snap), self._out, _OUT_SIZE))
        except _Unavailable:
            return self._by_python("update", snap)
        pair = self.current_pair
        if pair is not None:
            self.pair_by_turn[self.turn] = pair
        return events

    def catch_up(self, snap: Snapshot, turn: int, pair: Pair) -> list[TrackerEvent]:
        try:
            events = self._events(snap.t, _dll().tracker_catch_up(self._state, _snap(snap), turn, _PAIR.write(pair), self._out, _OUT_SIZE))
        except _Unavailable:
            return self._by_python("catch_up", snap, turn, pair)
        self.pair_by_turn[turn] = pair
        return events

    def refine_chain(self, totals: list[int]) -> bool:
        changed = _dll().tracker_refine(self._state, *_totals(totals))
        return self._by_python("refine_chain", totals) if changed < 0 else bool(changed)

    def _events(self, t: float, size: int) -> list[TrackerEvent]:
        if size < 0:
            raise _Unavailable
        lines = self._out[:size].decode().split("\x1e")[:-1] if size else []
        return [TrackerEvent(kind, t, detail) for kind, detail in (line.split("\x1f") for line in lines)]

    # ---- 外から教わる ----

    def note_chain_total(self, total: int, t: float) -> None:
        if self.chain_active:
            self._chain_total = (total, t)

    def set_placement_hint(self, pair: Pair | None, cells: dict[tuple[int, int], str] | None) -> None:
        try:
            self._placement_hint = (pair, cells) if pair is not None and cells else None
        except (_Unavailable, KeyError):  # 盤面の外や、知らない色の手がかりは使わない
            self._placement_hint = None
        self._hint_noted = False

    def set_expected(self, cells: Board | None) -> None:
        try:
            self._expected = cells
        except _Unavailable:  # 知らない色のある盤面は、見えた盤面と一致しない
            self._expected = None

    # ---- 読む ----

    def pair_history(self) -> list[Pair] | None:
        return tracker.PlayerTracker.pair_history(self)  # type: ignore[arg-type]

    def with_invisible(self, board: Board) -> Board:
        out = _BOARD.ctype()
        try:
            if _dll().tracker_with_invisible(self._state, _cells([board]), out) < 0:
                raise _Unavailable
        except _Unavailable:
            return self.to_python().with_invisible(board)
        return _board(out)

    @property
    def last_raw_text(self) -> str:
        """直近の生の認識結果(診断用)。"""
        raw = self._last_raw
        return "" if raw is None else "\n".join("".join(tracker._SHORT[c] for c in row) for row in raw)

    @property
    def floating_now(self) -> list[tuple[int, int, str]]:
        """直近の観測で浮いているぷよ(行, 列, 色)。"""
        return [(r, c, x) for r, row in enumerate(self._floating) for c, x in enumerate(row) if x != EMPTY]

    # ---- Python 版との行き来 ----

    def to_python(self) -> tracker.PlayerTracker:
        """同じ状態の Python 版の追跡。"""
        out = tracker.PlayerTracker(**{name: getattr(self, name) for name in _FIELDS if name not in _OWN_FIELDS})
        out.pair_by_turn = self.pair_by_turn
        out.floating_now, out.last_raw_text = self.floating_now, self.last_raw_text
        out._noted_hint = out._placement_hint if self._hint_noted else None
        return out

    def copy_from(self, other: tracker.PlayerTracker) -> None:
        """Python 版の追跡と同じ状態にする。"""
        for name in _FIELDS:
            if name not in _OWN_FIELDS:
                setattr(self, name, getattr(other, name))
        self.pair_by_turn = other.pair_by_turn
        floating = [[EMPTY] * COLS for _ in range(ROWS)]
        for r, c, color in other.floating_now:
            floating[r][c] = color
        self._floating = floating
        letters = {short: name for name, short in tracker._SHORT.items()}
        self._last_raw = [[letters.get(x, UNKNOWN) for x in row] for row in other.last_raw_text.split("\n")] if other.last_raw_text else None
        self._hint_noted = other._noted_hint is not None and other._noted_hint is other._placement_hint

    def _by_python(self, method: str, *args: Any) -> Any:
        """Rust で計算できなかった1回を、Python 版で計算する。"""
        other = self.to_python()
        result = getattr(other, method)(*args)
        self.copy_from(other)
        return result


for _name, _kind in _FIELDS.items():
    setattr(PlayerTracker, _name, _Field(_name, _kind))

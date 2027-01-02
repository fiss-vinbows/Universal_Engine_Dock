"""画面1枚の読み取りの Rust 版(vision_native.read_screen・native/tetris-vision の screen.rs)が、recognition.py の Python 版と
同じ答えを返すかのテスト。

画素の計算の突き合わせは test_vision_native.py にある。ここでは、読んだマスの並びから見分ける所(操作中のミノ・せり上がり・
マスの確かめ)を、前の結果を引き継ぎながら比べる。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np

from uedock.games.tetris.capture.calibrate import CalibrationResult
from uedock.games.tetris.engine.piece_defs import PIECE_ROTATION_STATES
from uedock.games.tetris.recognition import RecognitionResult, recognize
from uedock.games.tetris.vision import vision_native
from uedock.games.tetris.vision.board_reader import UNKNOWN_BLOCK
from uedock.games.tetris.vision.template_matcher import TEMPLATE_NAMES, get_templates

from tests.tetris.test_vision_native import in_python, resized

COLS, ROWS, CELL = 10, 20, 10
BACKGROUND = (30, 45, 37)
LAYOUT = CalibrationResult(
    board_origin_x=140,
    board_origin_y=20,
    board_width=COLS * CELL,
    board_height=ROWS * CELL,
    cell_size=CELL,
    board_cols=COLS,
    board_rows=ROWS,
    hold_rect=(100, 30, 30, 20),
    next_rects=[(250, 30 + i * 25, 30, 20) for i in range(5)],
)
Cells = list[list[str | None]]


def paint(area: np.ndarray, kind: str | None) -> None:
    """マスか枠を、kind と読まれる色で塗る。"""
    if kind in TEMPLATE_NAMES:
        area[:] = resized(get_templates()[kind], *area.shape[:2])
    else:
        area[:] = {None: BACKGROUND, "GARBAGE": (200, 200, 200), UNKNOWN_BLOCK: (255, 0, 255)}[kind]


class Screen:
    """盤面などを描いた画面。撮影の代わりに recognize() へ渡す。"""

    def __init__(self, grid: Cells, hold: str | None, next_pieces: list[str | None]) -> None:
        self.image = np.full((240, 400, 3), BACKGROUND, dtype=np.uint8)
        for r, row in enumerate(grid):
            for c, kind in enumerate(row):
                if kind is not None:
                    paint(self._area(140 + c * CELL, 20 + r * CELL, CELL, CELL), kind)
        for rect, kind in zip([LAYOUT.hold_rect, *LAYOUT.next_rects], [hold, *next_pieces]):
            paint(self._area(*rect), kind)

    def _area(self, x: int, y: int, width: int, height: int) -> np.ndarray:
        return self.image[y:y + height, x:x + width]

    def grab(self, region) -> np.ndarray:
        return self._area(region.left, region.top, region.width, region.height)


def read_both(test: unittest.TestCase, screen: Screen, **before) -> RecognitionResult | None:
    """Rust 版と Python 版で読み、同じことを確かめて返す。"""
    with patch.object(vision_native, "read_screen", side_effect=vision_native.CannotRead):
        expected = recognize(LAYOUT, screen, **before)
    with patch("uedock.games.tetris.recognition._recognize_in_python", side_effect=AssertionError("Rust 版で読んでいない")):
        test.assertEqual(recognize(LAYOUT, screen, **before), expected)
    return expected


def carried(result: RecognitionResult) -> dict:
    """次の読み取りへ引き継ぐもの(worker.py と同じ)。"""
    return {
        "previous_piece_hint": result.current_piece,
        "previous_settled_top_row_hint": result.settled_top_row,
        "previous_confirmed_grid_hint": result.confirmed_grid,
        "previous_pending_grid_hint": result.pending_grid,
    }


class Game:
    """対局のように変わっていく画面を作る: 積み・落ちるミノ・せり上がり・光の演出による読み違い。"""

    def __init__(self, rng: np.random.Generator) -> None:
        self.rng = rng
        self.stack: Cells = [[None] * COLS for _ in range(ROWS)]
        for r in range(ROWS - int(rng.integers(0, 9)), ROWS):
            self.stack[r] = [self._piece() if rng.random() < 0.8 else None for _ in range(COLS)]
        self._next_piece()

    def _piece(self) -> str:
        return TEMPLATE_NAMES[self.rng.integers(0, len(TEMPLATE_NAMES))]

    def _next_piece(self) -> None:
        self.piece, self.row = self._piece(), 0
        self.shape = PIECE_ROTATION_STATES[self.piece][self.rng.integers(0, 4)]
        self.left = int(self.rng.integers(0, COLS - max(c for _r, c in self.shape)))
        self.hold = self._piece() if self.rng.random() < 0.8 else None
        self.next_pieces = [str(p) for p in self.rng.permutation(TEMPLATE_NAMES)[:5]]

    def _cells(self, row: int) -> list[tuple[int, int]]:
        return [(row + r, self.left + c) for r, c in self.shape]

    def step(self) -> Screen:
        rng = self.rng
        if all(r + 1 < ROWS and self.stack[r + 1][c] is None for r, c in self._cells(self.row)):
            self.row += 1
        elif rng.random() < 0.5:  # 固定して次へ
            for r, c in self._cells(self.row):
                self.stack[r][c] = self.piece
            self.stack = [row for row in self.stack if None in row]
            self.stack = [[None] * COLS for _ in range(ROWS - len(self.stack))] + self.stack
            self._next_piece()
            if rng.random() < 0.3:
                hole, count = int(rng.integers(0, COLS)), int(rng.integers(1, 5))
                self.stack = self.stack[count:] + [["GARBAGE" if c != hole else None for c in range(COLS)] for _ in range(count)]
        grid = [row[:] for row in self.stack]
        for r, c in self._cells(self.row):
            grid[r][c] = self.piece
        slots = [self.hold, *self.next_pieces]
        if rng.random() < 0.4:  # 読み違い: マスが消える・増える・色が変わる
            for _ in range(int(rng.integers(1, 5))):
                grid[rng.integers(0, ROWS)][rng.integers(0, COLS)] = [None, UNKNOWN_BLOCK, self._piece()][rng.integers(0, 3)]
            r, c = self._cells(self.row)[rng.integers(0, 4)]
            grid[r][c] = [None, UNKNOWN_BLOCK, self._piece()][rng.integers(0, 3)]
            slots[rng.integers(0, 6)] = [None, UNKNOWN_BLOCK, self._piece()][rng.integers(0, 3)]
        if rng.random() < 0.02:  # 対局中でない画面
            grid, slots = [[None] * COLS for _ in range(ROWS)], [None] * 6
        return Screen(grid, slots[0], slots[1:])


@unittest.skipUnless(vision_native.available(), "tetris_vision.dll が未ビルド(native/tetris-vision で cargo build --release)")
class SameAnswerTest(unittest.TestCase):
    def test_games(self) -> None:
        rng = np.random.default_rng(20270102)
        seen = dict.fromkeys(("読めた", "対局中でない", "ミノが無い", "せり上がり", "確かめ中", "載っている", "下限を直した"), 0)
        for _ in range(40):
            game, now, before, references = Game(rng), 100.0, {}, []
            for _ in range(60):
                now += float(rng.uniform(0.005, 0.05))
                result = read_both(self, game.step(), now=now, rise_references_hint=(None, *references[-4:-1]), **before)
                if result is None:
                    seen["対局中でない"] += 1
                    before = {} if rng.random() < 0.5 else before
                    continue
                before = carried(result)
                references.append(result.board_key)
                seen["読めた"] += 1
                seen["ミノが無い"] += result.current_piece is None
                seen["せり上がり"] += result.garbage_rise > 0
                seen["確かめ中"] += any(cell for row in result.pending_grid for cell in row)
                seen["載っている"] += result.board.grid != result.confirmed_grid
                seen["下限を直した"] += result.settled_top_row != result.raw_settled_top_row
        self.assertGreater(min(seen.values()), 10, seen)  # どの場面も比べている

    def test_random_cells(self) -> None:
        """対局ではあまり出ない並びと、ばらばらの引き継ぎ。"""
        rng = np.random.default_rng(1)
        kinds = np.array([None, "GARBAGE", UNKNOWN_BLOCK, *TEMPLATE_NAMES], dtype=object)

        def cells(density: float) -> Cells:
            filled = rng.random((ROWS, COLS)) < density * rng.random((ROWS, 1))
            return np.where(filled, kinds[rng.integers(1, len(kinds), (ROWS, COLS))], None).tolist()

        for _ in range(600):
            density = float(rng.choice([0.1, 0.3, 1.0]))
            slots = [kinds[i] for i in rng.integers(0, len(kinds), 6)]
            before = {
                "previous_piece_hint": kinds[rng.integers(0, len(kinds))],
                "previous_settled_top_row_hint": None if rng.random() < 0.2 else int(rng.integers(0, ROWS + 1)),
                "previous_confirmed_grid_hint": None if rng.random() < 0.1 else cells(density),
                "previous_pending_grid_hint": None if rng.random() < 0.1 else [
                    [None if rng.random() < 0.5 else (cell, float(rng.uniform(4.9, 5))) for cell in row] for row in cells(density)
                ],
                "rise_references_hint": [None, tuple(map(tuple, cells(density)))][:int(rng.integers(0, 3))],
            }
            read_both(self, Screen(cells(density), slots[0], slots[1:]), now=5.0, **before)

    def test_blocks_just_above_the_stack(self) -> None:
        """積みの1行上にある塊は、4マス以下なら落ちているミノ、5マスなら積みの一部。"""
        for cells in (4, 5):
            grid: Cells = [[None] * COLS for _ in range(ROWS)]
            grid[ROWS - 1] = ["GARBAGE"] * 9 + [None]
            grid[ROWS - 3][2:2 + cells] = ["I"] * cells
            with self.subTest(cells):
                result = read_both(self, Screen(grid, None, list("IOTSZ")), now=5.0, previous_settled_top_row_hint=ROWS - 1)
                self.assertEqual(result.settled_top_row, ROWS - 1 if cells == 4 else ROWS - 3)

    def test_three_cells_with_different_colors(self) -> None:
        """一部が隠れたミノの色が割れていて、直前のミノも分からない時は、上の行・左の列のマスの色。"""
        for colors in (("S", "Z", "L"), ("Z", UNKNOWN_BLOCK, "S"), ("T", UNKNOWN_BLOCK, "L"), ("I", "T", "O")):
            grid: Cells = [[None] * COLS for _ in range(ROWS)]
            grid[ROWS - 1] = ["GARBAGE"] * 9 + [None]
            grid[5][4], grid[6][4], grid[6][5] = colors
            with self.subTest(colors):
                result = read_both(self, Screen(grid, None, list("IOTSZ")), now=5.0)
                self.assertEqual(result.current_piece, colors[0])


class FallbackTest(unittest.TestCase):
    """Rust 版で読めない時は、Python 版で読む。"""

    SCREEN = Screen([[None] * COLS for _ in range(ROWS - 1)] + [["GARBAGE"] * 9 + [None]], "T", list("IOTSZ"))

    def test_without_dll(self) -> None:
        with in_python():
            result = recognize(LAYOUT, self.SCREEN, now=5.0)
        self.assertEqual((result.hold_piece, result.next_queue, result.settled_top_row), ("T", tuple("IOTSZ"), ROWS - 1))

    def test_values_unknown_to_rust(self) -> None:
        for before in (
            {"previous_confirmed_grid_hint": [["知らない値"] * COLS] * ROWS},
            {"previous_settled_top_row_hint": ROWS + 1},
        ):
            with self.subTest(list(before)), self.assertRaises(vision_native.CannotRead):
                vision_native.read_screen(
                    self.SCREEN.image, (140, 20, 100, 200), LAYOUT.hold_rect, LAYOUT.next_rects, COLS, ROWS, 5.0,
                    confirmed_grid=before.get("previous_confirmed_grid_hint"), settled_top_row=before.get("previous_settled_top_row_hint"),
                )


if __name__ == "__main__":
    unittest.main()

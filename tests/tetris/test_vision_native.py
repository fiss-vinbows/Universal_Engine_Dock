"""Rust 製の画面の読み取り(vision_native.py・native/tetris-vision)が、Python 版と同じ答えを返すかのテスト。"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from uedock.games.tetris.vision import vision_native
from uedock.games.tetris.vision.board_reader import UNKNOWN_BLOCK, read_board_grid_with_samples
from uedock.games.tetris.vision.next_hold_reader import read_patch
from uedock.games.tetris.vision.template_matcher import TEMPLATE_NAMES, get_templates

COLS, ROWS = 10, 20
LABELS = [None, "GARBAGE", UNKNOWN_BLOCK, *TEMPLATE_NAMES]


def resized(image: np.ndarray, h: int, w: int) -> np.ndarray:
    return image[np.arange(h) * image.shape[0] // h][:, np.arange(w) * image.shape[1] // w]


def painted_board(rng: np.random.Generator) -> np.ndarray:
    """ミノ・光ったミノ・おじゃま・知らない色・着地位置の表示・背景を並べた盤面。大きさはマスの数で割り切れないこともある。"""
    height, width = int(rng.integers(200, 900)), int(rng.integers(100, 450))
    image = np.full((height, width, 3), (30, 45, 37), dtype=np.int16)
    ys = [int(r * height / ROWS) for r in range(ROWS + 1)]
    xs = [int(c * width / COLS) for c in range(COLS + 1)]
    templates = get_templates()
    for r in range(ROWS):
        garbage_row = rng.random() < 0.3
        for c in range(COLS):
            cell = image[ys[r]:ys[r + 1], xs[c]:xs[c + 1]]
            kind = 9 if garbage_row and rng.random() < 0.9 else int(rng.integers(0, 10))
            if kind <= 3:
                cell[:] = resized(templates[TEMPLATE_NAMES[rng.integers(0, 7)]], *cell.shape[:2])
                if kind >= 2:
                    cell += int(rng.integers(20, 90))  # 光の演出
            elif kind == 4:
                cell[:] = rng.integers(0, 256, 3)
            elif kind == 5:
                cell[:max(1, len(cell) // 4)] = (0, 200, 255)  # 縁だけ色が付く
            elif kind in (6, 9):
                cell[:] = int(rng.integers(130, 230))
    image = np.roll(image, int(rng.integers(-3, 4)), axis=1)  # 画面の横揺れ
    if rng.random() < 0.3:
        image[:, :int(rng.integers(1, 12))] = (240, 120, 10)  # 端の列に入った外枠
    return np.clip(image + rng.integers(-8, 9, image.shape), 0, 255).astype(np.uint8)


def in_python():
    """この中では Python 版で計算する。"""
    return patch.object(vision_native, "_dll", lambda: None)


@unittest.skipUnless(vision_native.available(), "tetris_vision.dll が未ビルド(native/tetris-vision で cargo build --release)")
class SameAnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rng = np.random.default_rng(20270102)

    def test_board(self) -> None:
        seen = set()
        for k in range(80):
            image = painted_board(self.rng)
            hint = [[LABELS[i] for i in row] for row in self.rng.integers(0, len(LABELS), (ROWS, COLS))] if k % 2 else None
            with in_python():
                expected = read_board_grid_with_samples(image, COLS, ROWS, hint)
            self.assertEqual(vision_native.read_board(image, COLS, ROWS, hint), expected)
            seen |= {cell for row in expected[0] for cell in row}
        self.assertEqual(seen, set(LABELS))  # どの答えも出る場面で比べている

    def test_screen_memory_order(self) -> None:
        """画面の撮影が返す、BGRA の並びを逆に見た配列でも同じ。"""
        image = painted_board(self.rng)
        bgra = np.dstack([image[:, :, ::-1], np.full(image.shape[:2], 255, np.uint8)])
        self.assertEqual(vision_native.read_board(bgra[:, :, :3][:, :, ::-1], COLS, ROWS, None), vision_native.read_board(image, COLS, ROWS, None))

    def test_slot(self) -> None:
        seen = set()
        templates = get_templates()
        for _ in range(600):
            h, w = (int(x) for x in self.rng.integers(1, 90, 2))
            image = np.full((h, w, 3), (30, 45, 37), dtype=np.int16)
            kind = self.rng.integers(0, 4)
            if kind:
                color = resized(templates[TEMPLATE_NAMES[self.rng.integers(0, 7)]], h, w) if kind < 3 else self.rng.integers(0, 256, 3)
                body = self.rng.random((h, w)) < self.rng.uniform(0.1, 1)
                image[body] = np.broadcast_to(color, image.shape)[body]
            image = np.clip(image + self.rng.integers(-12, 13, image.shape), 0, 255).astype(np.uint8)
            with in_python():
                expected = read_patch(image)
            self.assertEqual(vision_native.read_slot(image), tuple(expected))
            seen.add(expected)
        self.assertEqual(len(seen), len(TEMPLATE_NAMES) + 2)  # 7種類・空欄・読めない


class FallbackTest(unittest.TestCase):
    def test_missing_dll(self) -> None:
        self.assertIsNone(vision_native.load(Path("no_such_folder/tetris_vision.dll")))

    def test_python_answers_without_dll(self) -> None:
        image = np.zeros((400, 200, 3), dtype=np.uint8)
        with in_python():
            self.assertIsNone(vision_native.read_board(image, COLS, ROWS, None))
            self.assertEqual(read_board_grid_with_samples(image, COLS, ROWS)[0], [[None] * COLS for _ in range(ROWS)])
            self.assertTrue(read_patch(image).is_empty)

    def test_unusable_input_goes_to_python(self) -> None:
        image = np.zeros((400, 200, 3), dtype=np.uint8)
        self.assertIsNone(vision_native.read_board(image, COLS, ROWS, [["知らない値"] * COLS] * ROWS))
        self.assertIsNone(vision_native.read_board(image.astype(np.float32), COLS, ROWS, None))
        self.assertIsNone(vision_native.read_slot(image[:0]))


if __name__ == "__main__":
    unittest.main()

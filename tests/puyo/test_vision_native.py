"""Rust 製の画面の読み取り(vision_native.py・native/puyo-vision)が、Python 版と同じ答えを返すかのテスト。"""

import ctypes.util
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from uedock.games.puyo.capture.geometry import BoardGeometry
from uedock.games.puyo.vision import board_reader, pending_icons, score_reader, vision_native
from uedock.games.puyo.vision.banner_detector import AllClearBannerDetector
from uedock.games.puyo.vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE, UNKNOWN

PX = 32
BODY = {"red": 176, "yellow": 25, "green": 52, "blue": 110, "purple": 139}  # ぷよの体の色相
FIXTURES = Path(__file__).parent / "fixtures"


def noisy(hsv: tuple[int, int, int], rng: np.random.Generator, h: int = PX, w: int = PX) -> np.ndarray:
    out = np.array(hsv) + rng.integers(-6, 7, (h, w, 3))
    out[..., 0] %= 180
    return np.clip(out, 0, 255).astype(np.uint8)


def painted_cell(rng: np.random.Generator, h: int = PX, w: int = PX) -> np.ndarray:
    """暗い背景に、ぷよ・着地予測の小さな玉・おじゃま・灰色のブロック・攻撃の光のどれかを描いた HSV 画像。目の無いぷよもある。"""
    cell = noisy((100, 80, 60), rng, h, w)
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.hypot((yy - h / 2 + rng.integers(-2, 3)) / h, (xx - w / 2 + rng.integers(-2, 3)) / w)
    kind = rng.integers(0, 7)
    if kind <= 3:
        body = dist < (0.3 if kind == 3 else 0.5)
        hue = list(BODY.values())[rng.integers(0, 5)] if rng.random() < 0.9 else int(rng.integers(0, 180))
        cell[body] = noisy((hue, 200, 210), rng, h, w)[body]
        if kind and rng.random() < 0.9:
            eyes = (abs(yy / h - 0.45) < 0.12) & (abs(abs(xx / w - 0.5) - 0.17) < rng.uniform(0.02, 0.1))
            cell[eyes] = (0, 10, 245)
    elif kind == 4:
        cell[dist < 0.45] = (0, 15, 225)
    elif kind == 5:
        cell = noisy((0, 35, int(rng.integers(80, 180))), rng, h, w)
    if rng.random() < 0.2:
        cell[(yy + xx) % int(rng.integers(3, 9)) == 0] = (30, int(rng.integers(20, 120)), 240)
    return cell


def painted_board(rng: np.random.Generator) -> np.ndarray:
    return np.vstack([np.hstack([painted_cell(rng) for _ in range(6)]) for _ in range(13)])


def in_python():
    """この中では Python 版で計算する。"""
    return patch.object(vision_native, "_dll", lambda: None)


@unittest.skipUnless(vision_native.available(), "puyo_vision.dll が未ビルド(native/puyo-vision で cargo build --release)")
class SameAnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rng = np.random.default_rng(20261231)

    def test_cells(self) -> None:
        seen = set()
        for k in range(60):
            raw = painted_board(self.rng)
            mask = self.rng.random(raw.shape[:2]) < 0.3 if k % 3 == 0 else None
            hsv = raw.copy()
            if mask is not None:
                hsv[mask] = 0
            expected = board_reader._read_cells(hsv, raw)
            self.assertEqual(vision_native.read_cells(raw, mask), expected)
            seen |= {c for row in expected[0] for c in row} | ({"目なし"} if expected[1] else set())
        self.assertEqual(seen, {EMPTY, GARBAGE, UNKNOWN, *GAME_COLORS, "目なし"})  # どの答えも出る場面で比べている

    def test_next(self) -> None:
        seen = set()
        for _ in range(300):
            w, half = (int(x) for x in self.rng.integers(20, 90, 2))
            pair = [painted_cell(self.rng, half, w) for _ in range(2)] + [noisy((94, 180, 200), self.rng, int(self.rng.integers(0, 2)), w)]
            frame = cv2.cvtColor(np.vstack(pair), cv2.COLOR_HSV2BGR)
            rect = (0, 0, w, frame.shape[0])
            with in_python():
                expected = board_reader.read_next(frame, rect)
            self.assertEqual(board_reader.read_next(frame, rect), expected)
            seen |= set(expected)
        self.assertEqual(seen, {EMPTY, GARBAGE, UNKNOWN, *GAME_COLORS})

    def test_all_clear_banner(self) -> None:
        """文字の下の見た目を覚えて比べる。覚えた中身も同じになる。"""
        geometry = BoardGeometry(((0, 64), (192, 64), (192, 448), (0, 448)))  # 画面の1画素がそのまま盤面の1画素
        detectors = [AllClearBannerDetector() for _ in range(2)]
        banner, ink = detectors[0].template, detectors[0].ink
        ground = np.vstack([np.hstack([noisy((100, 80, 60), self.rng) for _ in range(6)]) for _ in range(14)])
        fixed = learned = 0
        for scene in range(12):
            hsv = ground.copy()
            for _ in range(scene * 2):
                r, c = self.rng.integers(3, 14), self.rng.integers(0, 6)
                hsv[r * PX:(r + 1) * PX, c * PX:(c + 1) * PX] = painted_cell(self.rng)
            frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
            frame[160:160 + banner.shape[0], 10:10 + banner.shape[1]][ink] = banner[ink]
            for _ in range(33 if scene < 2 else 2):
                native = board_reader.read_board(frame, geometry, banner_detector=detectors[0])
                with in_python():
                    expected = board_reader.read_board(frame, geometry, banner_detector=detectors[1])
                self.assertEqual(native, expected)
                memories = [d.background for d in detectors]
                for name in ("ref", "known", "still", "prev"):
                    np.testing.assert_array_equal(*[getattr(m, name) for m in memories])
            learned += int(memories[0].known.sum())
            fixed += expected.banner_score > 0
        self.assertEqual(fixed, 12)
        self.assertGreater(learned, 0)

    def test_pending_icons(self) -> None:
        reader = pending_icons.default_reader()
        seen = set()
        for _ in range(150):
            band = cv2.cvtColor(noisy((100, int(self.rng.integers(30, 160)), int(self.rng.integers(60, 200))), self.rng, 72, 192), cv2.COLOR_HSV2BGR)
            for col in range(self.rng.integers(0, 7)):
                kind = list(reader.templates)[self.rng.integers(0, len(reader.templates))]
                image, inside = reader.templates[kind], reader.masks[kind] > 0
                r = image.shape[0] // 2
                x = int(np.clip(col * PX + 16 - r + self.rng.integers(-6, 7), 0, 192 - 2 * r))
                y = 47 - r + int(self.rng.integers(-3, 4))
                band[y:y + 2 * r, x:x + 2 * r][inside] = image[inside]
            native = reader.read(band)
            with in_python():
                expected = reader.read(band)
            self.assertEqual((native.kinds, native.centers), (expected.kinds, expected.centers))
            np.testing.assert_allclose(native.scores, expected.scores, atol=1e-4)
            seen |= set(expected.kinds)
        self.assertEqual(seen, {"small", *(k for k in reader.templates if not k.startswith("small"))})

    def test_score_digits(self) -> None:
        names = [*"0123456789", "x"]
        glyphs = self.rng.choice([30, 150, 250], (len(names), 15, 11), p=[0.3, 0.3, 0.4]).astype(np.uint8)
        glyphs = [cv2.resize(g, (score_reader.CELL_W, score_reader.CELL_H), interpolation=cv2.INTER_NEAREST) for g in glyphs]
        reader = score_reader.ScoreReader(np.stack([score_reader.ternary(g) for g in glyphs]), names)
        read = 0
        for _ in range(150):
            strip = np.full((score_reader.CELL_H, 348), 150, np.uint8)
            text = f"{self.rng.integers(0, 10 ** 8):08d}" if self.rng.random() < 0.6 else f"{self.rng.integers(1, 999) * 10:>4}x{self.rng.integers(1, 999):>3}"
            for k, ch in enumerate(text):
                x = score_reader.MARGIN + k * score_reader.CELL_W + int(self.rng.integers(-3, 4))
                if ch != " ":
                    strip[:, x:x + score_reader.CELL_W] = glyphs[names.index(ch)]
            strip = np.clip(strip + self.rng.normal(0, self.rng.choice([1, 20, 60]), strip.shape), 0, 255).astype(np.uint8)
            native = reader.read_strip(strip)
            with in_python():
                self.assertEqual(native, reader.read_strip(strip))
            read += native is not None
        self.assertTrue(20 < read < 150, read)  # 読めた場面も、読めない場面もある

    @unittest.skipUnless(list(FIXTURES.glob("pending_band_*.png")), "ゲーム画面の画像が無い")
    def test_real_pending_bands(self) -> None:
        reader = pending_icons.default_reader()
        for path in FIXTURES.glob("pending_band_*.png"):
            band = cv2.imread(str(path))
            native = reader.read(band)
            with in_python():
                expected = reader.read(band)
            self.assertEqual((native.kinds, native.centers), (expected.kinds, expected.centers), path.name)


class FallbackTest(unittest.TestCase):
    """DLL が使えない時は Python 版で計算する。"""

    def test_a_missing_or_broken_file_is_not_used(self) -> None:
        self.assertIsNone(vision_native.load(Path("no_such_folder/puyo_vision.dll")))
        self.assertIsNone(vision_native.load(Path(ctypes.util.find_library("kernel32") or "kernel32.dll")))

    def test_nothing_is_read_without_the_dll(self) -> None:
        image, mask = np.zeros((416, 192, 3), np.uint8), np.zeros((416, 192), bool)
        with in_python():
            self.assertFalse(vision_native.available())
            self.assertIsNone(vision_native.read_cells(image, None))
            self.assertFalse(vision_native.fix_under_banner([[EMPTY] * 6 for _ in range(13)], image, mask, mask, None))
            self.assertIsNone(vision_native.read_next(image))

    def test_an_image_of_another_size_is_left_to_python(self) -> None:
        self.assertIsNone(vision_native.read_cells(np.zeros((400, 192, 3), np.uint8), None))
        self.assertIsNone(vision_native.read_cells(np.zeros((416, 192, 3), np.float32), None))


if __name__ == "__main__":
    unittest.main()

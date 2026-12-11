"""予告おじゃまのアイコンの種類の判定(src/vision/pending_icons.py)のテスト

素材は実機の画像から盤面座標(1マス 32px)で切り出した予告の帯(幅 6 列 × 72px)。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import cv2
import numpy as np

from uedock.games.puyo.vision.pending_icons import BAND_H, CELL_PX, CENTER_Y, KINDS, IconReading, default_reader

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> IconReading:
    band = cv2.imread(str(FIXTURES / f"pending_band_{name}.png"))
    return default_reader().read(band)


class PendingIconTest(unittest.TestCase):
    def test_kinds_and_values(self) -> None:
        # 岩(30) + 大(6)×4 + 小(1) = 55
        r = _read("self_rock_large")
        self.assertEqual(r.kinds, ("rock", "large", "large", "large", "large", "small"))
        self.assertEqual(r.value(), 55)
        # 星(180) + 岩(30)×4 + 小 = 301(相手側の赤い背景)
        r = _read("enemy_star_rock")
        self.assertEqual(r.kinds, ("star", "rock", "rock", "rock", "rock", "small"))
        self.assertEqual(r.value(), 301)
        # 王冠(720) + 岩 + 大×3 + 小 = 769
        r = _read("enemy_crown")
        self.assertEqual(r.kinds, ("crown", "rock", "large", "large", "large", "small"))
        self.assertEqual(r.value(), 769)
        # 自分側の星と、6列目にずれて入ってくる途中の小
        r = _read("self_star_small")
        self.assertEqual(r.kinds, ("star", "large", "large", "large", "small", "small"))

    def test_empty_band_has_no_icons(self) -> None:
        # 枠の白い線と背景(自分側=青、相手側=赤)をアイコンと読まない
        for name in ("self_empty", "enemy_empty"):
            self.assertEqual(_read(name).kinds, (), name)
            self.assertEqual(_read(name).value(), 0)

    def test_values_follow_puyo_rules(self) -> None:
        self.assertEqual({k: v for k, (_, v) in KINDS.items()},
                         {"small_self": 1, "small_enemy": 1, "large": 6, "rock": 30, "star": 180, "moon": 360, "crown": 720,
                          "small_block": 1, "block_large": 6, "block_rock": 30})


def _block_band(icons: list[tuple[str, int]]) -> np.ndarray:
    """異種戦の予告の帯を合成する(自分側の青い背景に、見本の四角いアイコンを中心 x に置く)。"""
    band = np.zeros((BAND_H, 6 * CELL_PX, 3), np.uint8)
    band[:] = (235, 190, 30)  # 青(BGR)
    band[60:] = (40, 45, 35)  # 盤面の上端の暗い帯
    for kind, cx in icons:
        tpl = default_reader().templates[kind]
        r = tpl.shape[0] // 2
        x0, y0 = cx - r, CENTER_Y - r
        sx = max(0, -x0)  # 帯の左端からはみ出す分は切る
        band[y0 : y0 + 2 * r, x0 + sx : x0 + 2 * r] = tpl[:, sx:]
    return band


class BlockIconTest(unittest.TestCase):
    """異種戦(相手がテトリス)の灰色の四角いアイコン"""

    def test_small_and_large_blocks(self) -> None:
        # 大(6) + 小(1)×4 = 10
        r = default_reader().read(_block_band([("block_large", 17), ("small_block", 45), ("small_block", 76),
                                               ("small_block", 107), ("small_block", 138)]))
        self.assertEqual(r.kinds, ("block_large", "small", "small", "small", "small"))
        self.assertEqual(r.value(), 10)

    def test_block_on_left_edge(self) -> None:
        # 位置合わせによっては左端のアイコンが帯の左端にかかる(2026-12-05 の実機)。それでも大と読む
        r = default_reader().read(_block_band([("block_large", 12), ("small_block", 42)]))
        self.assertEqual(r.kinds, ("block_large", "small"))
        self.assertEqual(r.value(), 7)
        self.assertTrue(r.column_has_icon(0))

    def test_rock_blocks(self) -> None:
        # 赤い玉の入った四角は 30。見本が無かった時は 0 と読み、1つにつき 30個少なくエンジンへ渡していた
        r = default_reader().read(_block_band([("block_rock", 16), ("block_large", 47), ("small_block", 76), ("small_block", 106)]))
        self.assertEqual(r.kinds, ("block_rock", "block_large", "small", "small"))
        self.assertEqual(r.value(), 38)
        r = default_reader().read(_block_band([("block_rock", 16), ("block_rock", 47), ("small_block", 76)]))
        self.assertEqual(r.kinds, ("block_rock", "block_rock", "small"))
        self.assertEqual(r.value(), 61)

    def test_empty_blue_band(self) -> None:
        self.assertEqual(default_reader().read(_block_band([])).kinds, ())


if __name__ == "__main__":
    unittest.main()

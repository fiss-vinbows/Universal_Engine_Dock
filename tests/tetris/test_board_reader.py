"""おじゃまブロック(GARBAGE)行の判定ロジックの単体テスト。

実機で「2段のおじゃまブロックが追加された直後に最善手がおかしくなる」
不具合が報告されたため、その原因だった閾値ロジックを検証する。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from uedock.games.tetris.vision.board_reader import (
    RGB,
    UNKNOWN_BLOCK,
    _classify_as_garbage_or_empty,
    _discard_sparse_garbage_rows,
    read_board_grid_with_samples,
)


def make_row(cols: int, garbage_cols: list[int]) -> list[str | None]:
    return ["GARBAGE" if c in garbage_cols else None for c in range(cols)]


class TestReadBoardGridPositions(unittest.TestCase):
    """全マスをまとめて判定しても、各マスの結果がそのマスの位置に入ることの確認。"""

    def test_each_result_lands_on_its_own_cell_even_when_cell_sizes_differ(self) -> None:
        # 幅203・高さ405は10列×20行で割り切れず、マスの大きさが1px違うもの同士が混ざる
        width, height = 203, 405
        cell_w, cell_h = width / 10, height / 20
        background, gray, bright = (30, 45, 37), (200, 200, 200), (0, 200, 255)
        image = np.zeros((height, width, 3), dtype=np.uint8)
        image[:, :] = background

        def paint(row: int, col: int, color: tuple[int, int, int]) -> None:
            image[int(row * cell_h):int((row + 1) * cell_h), int(col * cell_w):int((col + 1) * cell_w)] = color

        for col in range(9):
            paint(19, col, gray)  # おじゃまの行(右端が穴)
        paint(3, 7, bright)  # 種類は分からないが明るいブロック
        paint(10, 2, bright)  # 直前にLと確定していたマス
        hint: list[list[str | None]] = [[None] * 10 for _ in range(20)]
        hint[10][2] = "L"

        grid, samples = read_board_grid_with_samples(image, 10, 20, hint)

        expected: list[list[str | None]] = [[None] * 10 for _ in range(20)]
        expected[19][:9] = ["GARBAGE"] * 9
        expected[3][7] = UNKNOWN_BLOCK
        expected[10][2] = "L"
        self.assertEqual(grid, expected)
        for row in range(20):
            for col in range(10):
                color = {"GARBAGE": gray, UNKNOWN_BLOCK: bright, "L": bright, None: background}[expected[row][col]]
                self.assertEqual(samples[row][col], RGB(*color), f"行{row} 列{col}")


class TestGarbageUnderScreenShake(unittest.TestCase):
    """ゲーム画面が横に揺れて、読む位置が盤面からずれた時のおじゃまの行の読み取り。"""

    CELL = 40
    PAD = 40  # 盤面の左右に描く外枠の幅
    FRAME, BACKGROUND, GRAY = (234, 123, 131), (43, 35, 20), (200, 200, 200)

    def _screen(self, garbage_rows: dict[int, list[int]]) -> np.ndarray:
        """外枠の付いた盤面の画面を作る。garbage_rowsは {行: おじゃまを置く列}。"""
        cell, pad = self.CELL, self.PAD
        screen = np.zeros((cell * 20, cell * 10 + pad * 2, 3), dtype=np.uint8)
        screen[:, :] = self.FRAME
        screen[:, pad : pad + cell * 10] = self.BACKGROUND
        for row, cols in garbage_rows.items():
            for col in cols:
                screen[row * cell : (row + 1) * cell, pad + col * cell : pad + (col + 1) * cell] = self.GRAY
        return screen

    def _read(self, screen: np.ndarray, shake: int) -> list[list[str | None]]:
        """盤面が右へshake(px)揺れた時の読み取り結果(読む位置は動かない)。"""
        left = self.PAD - shake
        grid, _samples = read_board_grid_with_samples(screen[:, left : left + self.CELL * 10], 10, 20)
        return grid

    def test_garbage_rows_read_the_same_however_far_the_screen_shakes(self) -> None:
        # 穴が中ほど・左端・右端の3行
        rows = {row: [c for c in range(10) if c != hole] for row, hole in ((17, 3), (18, 0), (19, 9))}
        screen = self._screen(rows)
        expected: list[list[str | None]] = [[None] * 10 for _ in range(20)]
        for row, cols in rows.items():
            for col in cols:
                expected[row][col] = "GARBAGE"
        for shake in (-16, -12, -10, -8, 0, 8, 10, 12, 16):
            with self.subTest(shake=shake):
                # 端の列が外枠に削られず、隣のおじゃまがはみ出した穴も埋まらない
                self.assertEqual(self._read(screen, shake), expected)

    def test_hole_in_an_edge_column_under_a_light_effect_stays_empty(self) -> None:
        screen = self._screen({19: list(range(1, 10))})  # 左端が穴
        cell, pad = self.CELL, self.PAD
        glow = screen[19 * cell : 20 * cell, pad : pad + cell]
        glow[:, :] = (170, 180, 185)  # 穴に白っぽい光が重なる
        glow[:, 24:30] = (80, 200, 255)  # 光の色の付いた筋
        self.assertEqual(self._read(screen, 0)[19], [None] + ["GARBAGE"] * 9)

    def test_edge_cell_is_not_recovered_unless_most_of_the_row_is_garbage(self) -> None:
        # おじゃまが6マスの行では、外枠の入った左端は拾い直さない
        screen = self._screen({19: list(range(6))})
        self.assertEqual(self._read(screen, 12)[19][0], None)


class TestGarbageRowThreshold(unittest.TestCase):
    def test_almost_full_garbage_row_is_kept(self):
        # 10列中9列GARBAGE、1列だけ穴(典型的なガベージ行)
        grid = [make_row(10, list(range(9)))]
        _discard_sparse_garbage_rows(grid, 10)
        self.assertEqual(sum(1 for c in grid[0] if c == "GARBAGE"), 9)

    def test_half_garbage_row_is_kept(self):
        # 10列中6列だけGARBAGEと判定できたケース（背景ノイズで4マス誤判定）。
        # 以前の実装(閾値9)ではこれを丸ごと消してしまっていた。
        grid = [make_row(10, list(range(6)))]
        _discard_sparse_garbage_rows(grid, 10)
        self.assertEqual(
            sum(1 for c in grid[0] if c == "GARBAGE"), 6,
            "半分以上GARBAGE判定できているのに行ごと消してしまっている",
        )

    def test_sparse_garbage_is_treated_as_noise(self):
        # 10列中2列だけGARBAGE（ライン消去エフェクト等のノイズを想定）
        grid = [make_row(10, [3, 7])]
        _discard_sparse_garbage_rows(grid, 10)
        self.assertEqual(sum(1 for c in grid[0] if c == "GARBAGE"), 0, "ノイズを本物のガベージ行と誤認識している")

    def test_no_garbage_row_is_untouched(self):
        grid = [[None] * 10]
        _discard_sparse_garbage_rows(grid, 10)
        self.assertEqual(grid[0], [None] * 10)


class TestClassifyAsGarbageOrEmpty(unittest.TestCase):
    """GARBAGE(お邪魔ブロック)のフォールバック判定(テンプレートマッチング非対象)の回帰テスト。

    GARBAGEは彩度がほぼゼロの灰色で「特定の色相」を持たないため、7色の
    ミノのようにテンプレート画像との厳密な一致では判定しない。光エフェクトで
    明るさが変わっても、彩度が低く明度が一定以上であれば安定してGARBAGEと
    判定できることを確認する。
    """

    def _solid_patch(self, color: tuple[int, int, int], size: int = 40) -> np.ndarray:
        patch = np.zeros((size, size, 3), dtype=np.uint8)
        patch[:, :] = color
        return patch

    def test_bright_gray_is_classified_as_garbage(self) -> None:
        patch = self._solid_patch((180, 180, 180))
        self.assertEqual(_classify_as_garbage_or_empty(patch), "GARBAGE")

    def test_even_brighter_gray_from_light_effect_is_still_garbage(self) -> None:
        # ライン消去等の光エフェクトで通常より明るくなっても、彩度が低く
        # 明度が閾値以上である限り、安定してGARBAGEと判定できるべき
        # (これがテンプレートマッチングでは崩れていた不具合の回帰確認)。
        patch = self._solid_patch((230, 230, 230))
        self.assertEqual(_classify_as_garbage_or_empty(patch), "GARBAGE")

    def test_dark_gray_below_brightness_threshold_is_empty(self) -> None:
        patch = self._solid_patch((60, 60, 60))
        self.assertIsNone(_classify_as_garbage_or_empty(patch))

    def test_bright_unmatched_color_is_treated_as_an_occupied_cell(self) -> None:
        # セル全体を代表する色が鮮やかで明るい
        # なら、そこにはブロックが存在する。テンプレートに一致しないのは、
        # 光エフェクトで色が変わって種類を特定できないだけである。
        # ここを「空マス」にすると、実在するブロックの上へAIが配置を提案し、
        # 既存ブロックと重なる「干渉」になる。実機で支援が成立しないほど
        # 頻発した(保存済み生画像40枚で、実ブロックの15.3%が空に落ちていた)。
        # 種類が分からなくても、着地済み盤面は占有情報だけあれば足りる。
        patch = self._solid_patch((0, 200, 255))
        self.assertEqual(_classify_as_garbage_or_empty(patch), UNKNOWN_BLOCK)

    def test_dark_saturated_noise_is_still_empty(self) -> None:
        # 背景の透かし模様のように「彩度はあるが暗い」ものは、ブロックとは
        # みなさない(明度の下限で弾く)。ここを緩めると背景がブロックに化ける。
        patch = self._solid_patch((0, 70, 90))
        self.assertIsNone(_classify_as_garbage_or_empty(patch))

    def test_dark_background_is_empty(self) -> None:
        patch = self._solid_patch((30, 45, 37))
        self.assertIsNone(_classify_as_garbage_or_empty(patch))

    def test_bright_unmatched_color_without_previous_label_is_occupied(self) -> None:
        # 直前の判定による救済は「一度ミノとして確定していたセル」にしか
        # 効かない。置いた瞬間から光っているブロックは一度も確定できないため、
        # previous_label=Noneのまま空に落ちていた。実機の
        # 「Iミノを置いた瞬間にJミノが干渉した」はこの経路。
        patch = self._solid_patch((0, 200, 255))
        self.assertEqual(
            _classify_as_garbage_or_empty(patch, previous_label=None), UNKNOWN_BLOCK
        )

    def test_saturated_color_with_previous_label_keeps_previous_label(self) -> None:
        # ライン消去等の光エフェクトでテンプレート不一致になっても、
        # 直前tickで実際にミノが確定していたセルなら、空扱いにせず直前の
        # 判定を維持する(実機動画でLミノの一致率が0.76→0.07へ1フレームで
        # 崩壊する誤読みを確認して追加した対策の回帰テスト)。
        patch = self._solid_patch((0, 200, 255))
        self.assertEqual(_classify_as_garbage_or_empty(patch, previous_label="L"), "L")

    def test_dark_ghost_piece_does_not_keep_the_previous_label(self) -> None:
        # TSD直後、消去前の行に残った/閃光で誤読されたラベルが、消去後に同じ
        # 位置へ来た落下中Iのゴースト(着地位置の表示)の下で12フレーム
        # 「置いたブロック」として生き残り、幻の4マス(行17列3〜6)が
        # AIとテンプレに渡った。ゴーストは内部が暗く縁だけ彩度が高い。
        # 直前判定の維持は、閃光中の本物のブロックのように明るいセルに限ること。
        import numpy as np
        from pathlib import Path

        # ゲーム画面から切り出したマスなので公開しない。手元に無ければ飛ばす
        path = Path(__file__).with_name("fixtures") / "cell_patches_20260915_tsd.npz"
        if not path.exists():
            self.skipTest("テスト用のマスのデータ(fixtures/cell_patches_20260915_tsd.npz)が無い")
        data = np.load(path)
        for name, previous in (("ghost_17_3", "O"), ("ghost_17_4", "I"), ("ghost_17_5", UNKNOWN_BLOCK), ("ghost_17_6", "L")):
            self.assertIsNone(
                _classify_as_garbage_or_empty(data[name], previous_label=previous),
                f"{name}: ゴーストなのに直前の判定{previous}を維持している",
            )
        # 閃光に覆われた本物のブロックは、従来どおり直前の判定を維持する
        for name, previous in (("flash_real_17_3", "O"), ("flash_real_17_6", "L"), ("flash_real_16_3", "O"), ("flash_real_17_9", "I")):
            self.assertEqual(
                _classify_as_garbage_or_empty(data[name], previous_label=previous),
                previous,
                f"{name}: 閃光中の本物のブロックの判定が維持されていない",
            )

    def test_previous_garbage_label_does_not_block_the_occupied_decision(self) -> None:
        # previous_labelがGARBAGEの場合、直前値による救済の対象外である
        # (救済は7色のミノに限定)。それでも、今見えている色が鮮やかで明るい
        # なら「何かある」ことは確かなので、空マスにはしない。
        # ここを空にすると、光っているお邪魔行に穴が空いて干渉の原因になる。
        patch = self._solid_patch((0, 200, 255))
        self.assertEqual(
            _classify_as_garbage_or_empty(patch, previous_label="GARBAGE"), UNKNOWN_BLOCK
        )


if __name__ == "__main__":
    unittest.main()

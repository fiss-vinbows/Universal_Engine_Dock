"""Rust 製の連鎖の点数計算(chain_native.py・native/puyo-chain)が、Python 版と同じ答えを返すかのテスト。"""

import ctypes.util
import random
import unittest
from pathlib import Path
from unittest.mock import patch

from uedock.games.puyo.engine import chain_infer, chain_native, chain_sim
from uedock.games.puyo.vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE, UNKNOWN

ROUNDS = 400


def stacked(rng: random.Random) -> list[list[str]]:
    """連鎖が起きやすいように、近くと同じ色を選びながら積んだ盤面。12段目まで埋まる列も多い。"""
    colors = rng.sample(GAME_COLORS, 4)
    out = [[EMPTY] * 6 for _ in range(13)]
    for c in range(6):
        for r in range(12, 12 - rng.choice((3, 8, 11, 12, 13, 13)), -1):
            near = [out[r][c - 1]] if c and out[r][c - 1] in GAME_COLORS else []
            near += [out[r + 2][c]] if r < 11 and out[r + 2][c] in GAME_COLORS else []
            pick = rng.random()
            out[r][c] = GARBAGE if pick < 0.06 else UNKNOWN if pick < 0.065 else rng.choice(near) if near and pick < 0.5 else rng.choice(colors)
    return out


def seen_after(board: list[list[str]], rng: random.Random) -> list[list[list[str]]]:
    """連鎖の各段の後に見えた盤面。13段目は見えず、見逃した段や、読み違えたマスもある。"""
    board, out, k = chain_sim.drop(board), [], 0
    while (step := chain_sim.pop_step(board, k)) is not None:
        board, k = step[0], k + 1
        if rng.random() < 0.7:
            look = [[EMPTY] * 6] + [row[:] for row in board[1:]]
            if rng.random() < 0.1:
                look[rng.randrange(1, 13)][rng.randrange(6)] = rng.choice((EMPTY, UNKNOWN, *GAME_COLORS))
            out.append(look)
    return out


@unittest.skipUnless(chain_native.available(), "puyo_chain.dll が未ビルド(native/puyo-chain で cargo build --release)")
class SameAnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rng = random.Random(20261231)

    def scenes(self):  # noqa: ANN201
        """(覚えている盤面, 見えた盤面, 点数の合計)。覚えている13段目は、本当の盤面と違うことがある。"""
        for _ in range(ROUNDS):
            truth = stacked(self.rng)
            before = [row[:] for row in truth]
            for c in range(6):
                if self.rng.random() < 0.4:
                    before[0][c] = self.rng.choice((EMPTY, GARBAGE, *GAME_COLORS))
            totals = [t for t in chain_sim.simulate_chain(truth).step_totals if self.rng.random() < 0.85]
            if totals and self.rng.random() < 0.1:
                totals[-1] += self.rng.choice((10, 2100))
            n = self.rng.randint(0, 20)
            yield before, seen_after(truth, self.rng)[:n], totals[:n + self.rng.randint(0, 2)]

    def test_simulate(self) -> None:
        steps = 0
        for _ in range(ROUNDS):
            board, first = stacked(self.rng), self.rng.choice((0, 0, 3, 25))
            expected = chain_sim.simulate_chain(board, first)
            self.assertEqual(chain_native.simulate_chain(board, first), expected)
            steps = max(steps, expected.steps)
        self.assertGreater(steps, 4)

    def test_infer_resume_and_settled(self) -> None:
        inferred = resumed = 0
        settled = set()
        for before, seen, totals in self.scenes():
            expected = chain_infer.infer_chain(before, seen, totals)
            self.assertEqual(chain_native.infer_chain(before, seen, totals), expected)
            inferred += expected is not None
            expected = chain_infer.resume_chain(seen, totals)
            self.assertEqual(chain_native.resume_chain(seen, totals), expected)
            resumed += expected is not None
            known = frozenset(c for c in range(6) if self.rng.random() < 0.3)
            expected = chain_infer.hidden_row_settled(before, seen, known)
            self.assertIs(chain_native.hidden_row_settled(before, seen, known), expected)
            settled.add(expected)
        self.assertGreater(inferred, 20)
        self.assertGreater(resumed, 20)
        self.assertEqual(settled, {True, False})

    def test_simultaneous_colors(self) -> None:
        for steps in (0, 1, 2):
            for score in range(0, 6000, 10):
                self.assertEqual(chain_native.simultaneous_colors(steps, score), chain_sim.simultaneous_colors(steps, score))


class FallbackTest(unittest.TestCase):
    """DLL が使えない時は Python 版で計算する。"""

    BOARD = [[EMPTY] * 6 for _ in range(12)] + [["red"] * 4 + [EMPTY] * 2]

    def test_a_missing_or_broken_file_is_not_used(self) -> None:
        self.assertIsNone(chain_native.load(Path("no_such_folder/puyo_chain.dll")))
        self.assertIsNone(chain_native.load(Path(ctypes.util.find_library("kernel32") or "kernel32.dll")))

    def test_python_answers_without_the_dll(self) -> None:
        with patch.object(chain_native, "_dll", lambda: None):
            self.assertFalse(chain_native.available())
            self.assertEqual(chain_native.simulate_chain(self.BOARD).score, 40)
            self.assertIsNone(chain_native.infer_chain(self.BOARD, [], []))
            self.assertIsNone(chain_native.resume_chain([], []))
            self.assertTrue(chain_native.hidden_row_settled(self.BOARD, []))
            self.assertEqual(chain_native.simultaneous_colors(1, 450), 2)

    def test_an_unknown_cell_is_left_to_python(self) -> None:
        board = [row[:] for row in self.BOARD]
        board[12][5] = "?"
        result = chain_native.simulate_chain(board)
        self.assertEqual((result.score, result.final[12][5]), (40, "?"))


if __name__ == "__main__":
    unittest.main()

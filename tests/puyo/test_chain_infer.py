"""連鎖の途中で見えた盤面とゲームの点数から、連鎖全体を逆算する処理のテスト"""

import unittest

from uedock.games.puyo.engine.chain_infer import infer_chain, resume_chain
from uedock.games.puyo.engine.chain_sim import drop, pop_step, simulate_chain
from uedock.games.puyo.engine.tracker import PlayerTracker
from uedock.games.puyo.vision.cell_classifier import EMPTY, GARBAGE

COLOR = {"R": "red", "G": "green", "B": "blue", "Y": "yellow", "P": "purple", "#": GARBAGE, ".": EMPTY}
# 2026-12 の実機ログの 9連鎖 29,500点(ゲームの点数と一致した盤面)
BOARD = [
    "Y#.Y##", "P#.P##", "#G.GP#", "##BG##", "#BBBP#", "YB##GG", "##PG#Y", "#P#YPY", "GBPYYG", "BYBGPG", "B#G#PP", "Y#PGYG", "#GGYYG",
]


def board(rows: list[str]) -> list[list[str]]:
    return [[COLOR[x] for x in row] for row in rows]


def seen_after(cells: list[list[str]]) -> list[list[list[str]]]:
    """各段が消えて落ち切った後の、画面に見える盤面(13段目は見えない)。"""
    cells, out = drop(cells), []
    while (step := pop_step(cells, len(out))) is not None:
        cells = step[0]
        out.append([[EMPTY] * 6] + [row[:] for row in cells[1:]])
    return out


# 12段まで積まれた1列目の13段目(緑)が、下の赤4個が消えると落ちて2連鎖目になる
TOWER = ["G.....", "G.....", "Y.....", "B.....", "Y.....", "B.....", "Y.....", "B.....", "R.....", "R.....", "R.....", "R.....", "Y....."]
HIDDEN = [row[:] for row in TOWER]
HIDDEN[5] = "BGG..."
HIDDEN[6:] = ["YYB...", "BBY...", "RYB...", "RBY...", "RYB...", "RBY...", "YYB..."]


class ChainInferTest(unittest.TestCase):
    def setUp(self) -> None:
        self.truth_board = board(HIDDEN)
        self.truth = simulate_chain(self.truth_board)
        self.wrong = [row[:] for row in self.truth_board]
        self.wrong[0][0] = GARBAGE
        self.assertEqual((self.truth.steps, simulate_chain(self.wrong).steps), (2, 1), "テストの盤面")

    def test_fallen_puyo_decides_the_whole_chain(self) -> None:
        # 1段目が消えて13段目のぷよが見えた時点で、まだ起きていない段も含めた全体が決まる(点数は読めていない)
        result, before = infer_chain(self.wrong, seen_after(self.truth_board)[:1], [])
        self.assertEqual((result.steps, result.score), (self.truth.steps, self.truth.score))
        self.assertEqual(before[0][0], "green")

    def test_correct_replay_is_not_changed(self) -> None:
        seen = seen_after(self.truth_board)
        for n in range(len(seen) + 1):
            self.assertIsNone(infer_chain(self.truth_board, seen[:n], list(self.truth.step_totals[:n])))

    def test_undecided_is_none(self) -> None:
        self.assertIsNone(infer_chain(self.wrong, [], [40]))

    def test_tracker_replaces_the_replay_once(self) -> None:
        tr = PlayerTracker()
        tr.chain_active, tr.chain_before, tr.chain_expected = True, self.wrong, simulate_chain(self.wrong)
        self.assertFalse(tr.refine_chain([]))
        first = seen_after(self.truth_board)[0]
        tr._note_chain_board(first)
        self.assertEqual(tr.chain_seen, [], "1フレームだけの読みは使わない")
        tr._note_chain_board([row[:] for row in first])
        self.assertTrue(tr.refine_chain([]))
        self.assertEqual(tr.chain_expected.score, self.truth.score)
        self.assertFalse(tr.refine_chain([40]), "決まった後は変えない")

    def test_resume_from_a_board_in_the_middle(self) -> None:
        # 発火直前の盤面が分からない連鎖: 途中の盤面から続け、次の段の点数が合った時だけ採る
        cells = board(BOARD)
        truth, seen = simulate_chain(cells), seen_after(cells)
        self.assertEqual((truth.steps, truth.score), (9, 29_500))
        self.assertIsNone(resume_chain(seen[:1], list(truth.step_totals[:1])))
        result = resume_chain(seen[-4:-2], list(truth.step_totals[:-2]))
        self.assertEqual((result.steps, result.score), (9, 29_500))
        self.assertIsNone(resume_chain(seen[:2], [40, 99_990]), "点数が合わない")


if __name__ == "__main__":
    unittest.main()

"""REN と B2B を盤面の変わり方から数える(uedock/games/tetris/engine/ren_counter.py)。"""

import unittest

from uedock.games.tetris.engine.ren_counter import RenCounter, rows_of

SIDE = "XXX....XXX"
SEED = "XXXXXX.XXX"  # 井戸に3マスの種
SEED2 = "XXX.XXXXXX"  # 井戸に3マスの種
GARBAGE = "XXXXXXXX.X"


def board(*rows: str):
    grid = [[None if c == "." else "X" for c in row] for row in rows]
    return rows_of([[None] * 10] * (20 - len(grid)) + grid)


class TestRenCounter(unittest.TestCase):
    def setUp(self) -> None:
        self.ren = RenCounter()

    def start(self, *rows: str) -> None:
        self.ren.observe(board(*rows), locked=False)

    def lock(self, *rows: str, pieces=("J", "L"), spin: bool = False) -> int:
        self.ren.observe(board(*rows), locked=True, pieces=pieces, spin=spin)
        return self.ren.combo

    def test_counts_clears_and_stops(self) -> None:
        self.start(*[SIDE] * 4, SEED)
        self.assertEqual(self.lock(*[SIDE] * 3, SEED2), 1)  # J を立てて1行消し、3マス残る
        self.assertEqual(self.lock(*[SIDE] * 2, SEED), 2)
        self.assertEqual(self.lock(SIDE, "XXXXXX.XXX", SEED, pieces=("J", "L", "T")), 0)  # 積んだだけ

    def test_rise_seen_before_the_lock_is_not_a_clear(self) -> None:
        # 実機: せり上がりと置いたミノが先に見え、その後に NEXT が進んだ。マスの数は変わらないが、消してはいない
        self.start(*[SIDE] * 4)
        self.start(*[SIDE] * 2, "XXXX...XXX", "XXXXXX.XXX", GARBAGE)
        self.assertEqual(self.lock(*[SIDE] * 2, "XXXX...XXX", "XXXXXX.XXX", GARBAGE), 0)

    def test_garbage_rise_with_a_clear(self) -> None:
        self.start(*[SIDE] * 4, SEED)
        self.assertEqual(self.lock(*[SIDE] * 3, SEED2, GARBAGE, GARBAGE), 1)

    def test_hidden_rows_coming_into_view_still_count_as_a_clear(self) -> None:
        self.start(*[SIDE] * 19, SEED)
        self.assertEqual(self.lock(*[SIDE] * 19, SEED2), 1)

    def test_misread_cells_do_not_break_the_ren(self) -> None:
        # 演出の光で3マス多く読んだ。マスの数では +7-10 だが、壁が1段下がっているので消している
        self.start(*[SIDE] * 6, SEED)
        self.assertEqual(self.lock("..X.X..X..", *[SIDE] * 5, SEED2), 1)
        self.assertEqual(self.lock(*[SIDE] * 4, SEED), 2)

    def test_a_better_reading_in_the_same_turn_corrects_the_count(self) -> None:
        self.start(*[SIDE] * 4, SEED)
        self.lock(*[SIDE] * 4, SEED)  # 消える前の盤面が残って見えた
        self.ren.observe(board(*[SIDE] * 3, SEED2), locked=False)
        self.assertEqual(self.ren.combo, 1)

    def test_back_to_back(self) -> None:
        self.start(*["XXXXXXXXX."] * 4, "XXXXX.XXXX")
        self.lock("XXXXX.XXXX", pieces=("I",))
        self.assertTrue(self.ren.back_to_back)
        self.lock("XXXX......", "XXXXX.XXXX", pieces=("I",))  # 消さない手では切れない
        self.assertTrue(self.ren.back_to_back)

    def test_next_game_resets(self) -> None:
        self.start(*[SIDE] * 14, SEED)
        self.assertEqual(self.lock(*[SIDE] * 13, SEED2), 1)
        self.assertEqual(self.lock("XX........", "XX........", pieces=("O",)), 0)

    def test_unexplained_cells_show_a_board_still_in_the_effect(self) -> None:
        self.start(*[SIDE] * 4, SEED)
        settled, effect = board(*[SIDE] * 3, SEED2), board(*[SIDE] * 2, "XX......XX", "...X..X...")
        self.assertEqual(self.ren.unexplained(settled, ("J",)), 0)
        self.assertEqual(self.ren.unexplained(board(*[SIDE] * 4, SEED), ("J",)), 0)  # 空の HOLD へ入れただけ
        self.assertGreater(self.ren.unexplained(effect, ("J",)), 2)

    def test_own_piece_is_told_from_a_block_that_was_hidden(self) -> None:
        self.start("XXX.......")
        self.assertTrue(self.ren.is_own_piece(board("...XX.....", "XXX.......", ), ("O",)))  # 途中まで読めた O
        self.assertTrue(self.ren.is_own_piece(board("...X......", "XXXXX....."), ("T", "J")))
        self.assertFalse(self.ren.is_own_piece(board("XXX....X.."), ("O",)))  # 1マスだけ見えた
        self.assertFalse(self.ren.is_own_piece(board("XXX.X..X.."), ("O",)))  # O の形ではない


if __name__ == "__main__":
    unittest.main()

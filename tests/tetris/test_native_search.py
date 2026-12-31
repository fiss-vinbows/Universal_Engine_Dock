"""Rust 製のテトリスの探索(native_search.py・native/pc-search)のテスト。

Python 版(ren_search・six_three・ren_stack・srs_reach)と同じ答えになること、exe が使えない時に Python 版で探すこと。
未ビルドの環境では、exe を使うテストは飛ばす。
"""

from __future__ import annotations

import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.tetris.config_isolation  # noqa: F401
from uedock.games.tetris.education import native_search, pc_native, ren_search, ren_stack, six_three
from uedock.games.tetris.education.ren import RenGame
from uedock.games.tetris.education.rules import COLS, GARBAGE, ROWS, GameState
from uedock.games.tetris.engine import srs_reach

WELL = range(3, 7)
PIECES = "IOTSZJL"
SIDES = (0, 1, 2, 7, 8, 9)
BOARD = frozenset((r, c) for r in range(ROWS) for c in SIDES) | {(ROWS - 1, c) for c in (3, 4, 5)}
QUESTION = (BOARD, list("LJTISOZ"), None, True)


def random_question(rng: random.Random):  # noqa: ANN201
    """左右の高さ・欠けと、中央の種がまちまちな盤面。"""
    top = rng.randrange(0, ROWS - 1)
    board = {(r, c) for r in range(top, ROWS) for c in SIDES}
    for _ in range(rng.randrange(0, 4)):
        board.discard((rng.randrange(top, ROWS), rng.choice(SIDES)))
    for r in range(ROWS - rng.randrange(1, 5), ROWS):
        board |= {(r, c) for c in rng.sample(list(WELL), rng.randrange(0, 4))}
    sequence = [rng.choice(PIECES) for _ in range(rng.randrange(1, 7))]
    return frozenset(board), sequence, rng.choice((None, *PIECES)), rng.random() < 0.8


class NativeSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.process = native_search.SearchProcess()
        self.addCleanup(self.process.close)
        patch = mock.patch.object(native_search, "_process", self.process)
        patch.start()
        self.addCleanup(patch.stop)
        self.expected = ren_search.find_ren_plan(*QUESTION, WELL)
        self.assertGreater(len(self.expected.steps), 2, "前提: 続く局面")

    def start(self) -> None:
        """1回目の呼び出しで起動し、使えるようになるまで待つ。"""
        self.assertEqual(native_search.find_ren_plan(*QUESTION, WELL), self.expected, "起動を待つ間は Python 版の答え")
        self.assertTrue(self.process.wait_ready(20))

    def python_must_not_run(self):  # noqa: ANN201
        return mock.patch.object(ren_search, "find_ren_plan", side_effect=AssertionError("Python 版で探している"))


@unittest.skipUnless(pc_native.PC_SEARCH_EXE.exists(), "pc-search.exe が未ビルド(native/pc-search で cargo build --release)")
class TestExe(NativeSearchTest):
    def test_same_as_python(self) -> None:
        self.start()
        rng = random.Random(3)
        questions = [random_question(rng) for _ in range(150)]
        for seed in range(15):  # 無限中あけREN の始めの局面
            state = RenGame(seed).state
            board = frozenset((r, c) for r in range(ROWS) for c in range(COLS) if state.board[r][c] is not None)
            questions.append((board, [state.current, *state.visible_next()], None, True))
        found = 0
        for number, question in enumerate(questions):
            expected = ren_search.find_ren_plan(*question, WELL)
            with self.subTest(number=number), self.python_must_not_run():
                self.assertEqual(native_search.find_ren_plan(*question, WELL), expected)
            found += expected is not None
        self.assertGreater(found, 50, "続く問題が少なく、手順を比べられていない")
        self.assertLess(found, len(questions), "続かない問題が無い")

    def test_stacking_same_as_python(self) -> None:
        self.start()
        rng = random.Random(4)
        for number in range(60):
            if number % 2:
                board, sequence, hold, can_hold = random_question(rng)
            else:  # 積みかけの盤面(穴もある)
                height, fill = rng.randrange(0, 15), rng.uniform(0.6, 1)
                keep = rng.choice(((3, 4, 5, 6), (6,)))  # 空けておく列
                board = frozenset((r, c) for r in range(ROWS - height, ROWS) for c in range(COLS)
                                  if c not in keep and rng.random() < fill)
                sequence, can_hold = rng.sample(PIECES, 6), rng.random() < 0.8
                hold = rng.choice((None, *PIECES))
            args = (board, sequence[0], hold, sequence[1:], can_hold)
            for native, module in ((native_search.best_six_three, six_three), (native_search.best_ren_stack, ren_stack)):
                expected = module.best_move(*args)
                with self.subTest(number=number, module=module.__name__), \
                        mock.patch.object(module, "best_move", side_effect=AssertionError("Python 版で探している")):
                    self.assertEqual(native(*args), expected)

    def test_spots_same_as_python(self) -> None:
        self.start()
        rng = random.Random(6)
        spins = 0
        for number in range(150):
            height, fill = rng.randrange(0, 23), rng.uniform(0.3, 0.9)
            board = frozenset((r, c) for r in range(ROWS - height, ROWS) for c in range(COLS) if rng.random() < fill)
            for piece in PIECES:
                expected = srs_reach.lock_positions(board, piece)
                native_search.lock_positions.cache_clear()
                with self.subTest(number=number, piece=piece), mock.patch.object(
                        srs_reach, "lock_positions", side_effect=AssertionError("Python 版で探している")):
                    self.assertEqual(native_search.lock_positions(board, piece), expected)
                spins += len(expected[1])
        self.assertGreater(spins, 1000)

    def test_path_same_as_python(self) -> None:
        self.start()
        rng = random.Random(5)
        found = missing = 0
        for number in range(40):
            if number % 2:
                board = random_question(rng)[0]
            else:  # 横穴・回転入れの多い盤面
                height = rng.randrange(0, 21)
                board = frozenset((r, c) for r in range(ROWS - height, ROWS) for c in range(COLS) if rng.random() < 0.55)
            state = GameState.new(number)
            state.board = [[GARBAGE if (r, c) in board else None for c in range(COLS)] for r in range(ROWS)]
            for piece in PIECES:
                plain, spin = srs_reach.lock_positions(board, piece)
                cells = sorted(plain | spin)
                targets = rng.sample(cells, min(3, len(cells))) + [tuple((ROWS - 1, c) for c in range(4))]
                for target in targets:
                    for spin_entry in (False, True):
                        expected = srs_reach.find_path_min_soft(state, piece, target, spin_entry=spin_entry)
                        with self.subTest(number=number, piece=piece, target=target, spin=spin_entry), mock.patch.object(
                                srs_reach, "find_path_min_soft", side_effect=AssertionError("Python 版で探している")):
                            self.assertEqual(native_search.find_path_min_soft(state, piece, target, spin_entry=spin_entry), expected)
                        found += expected is not None
                        missing += expected is None
        self.assertGreater(found, 200)
        self.assertGreater(missing, 100)

    def test_one_process_is_reused_and_closed(self) -> None:
        with mock.patch.object(native_search.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.start()
            for _ in range(5):
                native_search.find_ren_plan(*QUESTION, WELL)
            self.assertEqual(popen.call_count, 1)
        proc = self.process._proc
        self.process.close()
        proc.wait(10)

    def test_other_well_uses_python(self) -> None:
        self.start()
        well = range(0, 4)
        self.assertEqual(native_search.find_ren_plan(*QUESTION, well), ren_search.find_ren_plan(*QUESTION, well))


class TestFallback(NativeSearchTest):
    """exe が使えない時は Python 版で探す。"""

    def fake_exe(self, code: str):  # noqa: ANN201
        real = subprocess.Popen
        return mock.patch.object(
            native_search.subprocess, "Popen", side_effect=lambda _command, **kwargs: real([sys.executable, "-c", code], **kwargs)
        )

    def test_every_search_falls_back(self) -> None:
        board, sequence, hold, can_hold = QUESTION
        args = (board, sequence[0], hold, sequence[1:], can_hold)
        state = GameState.new(1)
        target = tuple((ROWS - 1, c) for c in range(4))
        self.process._retry_at = time.monotonic() + 60
        self.assertEqual(native_search.best_six_three(*args), six_three.best_move(*args))
        native_search.lock_positions.cache_clear()
        self.assertEqual(native_search.lock_positions(board, "T"), srs_reach.lock_positions(board, "T"))
        self.assertEqual(native_search.best_ren_stack(*args), ren_stack.best_move(*args))
        self.assertEqual(native_search.find_path_min_soft(state, "I", target), srs_reach.find_path_min_soft(state, "I", target))

    def test_missing_exe_is_not_started_again_for_a_while(self) -> None:
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(pc_native, "PC_SEARCH_EXE", Path(folder) / "none.exe"), \
                mock.patch.object(native_search.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.assertEqual(native_search.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertFalse(self.process.wait_ready(10))
            self.assertEqual(native_search.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertEqual(popen.call_count, 1)
            self.process._retry_at = 0.0
            native_search.find_ren_plan(*QUESTION, WELL)
            self.assertFalse(self.process.wait_ready(10))
            self.assertEqual(popen.call_count, 2, "しばらくしたら、また試す")

    def test_old_exe_is_not_used(self) -> None:
        with self.fake_exe("print(input() and 'error', flush=True); input()"):
            self.assertEqual(native_search.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertFalse(self.process.wait_ready(20))

    def test_exe_that_stops_answering(self) -> None:
        for name, code in (("黙る", "input(); print('3', flush=True); input(); import time; time.sleep(60)"),
                           ("終わる", "input(); print('3', flush=True)"),
                           ("読めない", "input(); print('3', flush=True); input(); print('error', flush=True); input()")):
            with self.subTest(name), self.fake_exe(code):
                self.process._retry_at = 0.0
                self.start()
                proc = self.process._proc
                start = time.monotonic()
                self.assertEqual(native_search.find_ren_plan(*QUESTION, WELL), self.expected)
                self.assertLess(time.monotonic() - start, 5)
                self.assertIsNone(self.process._proc, "動かない exe を使い続けている")
                proc.wait(10)


if __name__ == "__main__":
    unittest.main()

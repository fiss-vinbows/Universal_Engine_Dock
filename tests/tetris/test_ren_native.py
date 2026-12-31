"""Rust 製の REN の手順探し(ren_native.py・native/pc-search)のテスト。

Python 版(ren_search.find_ren_plan)と同じ答えになること、exe が使えない時に Python 版で探すこと。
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
from uedock.games.tetris.education import pc_native, ren_native, ren_search
from uedock.games.tetris.education.ren import RenGame
from uedock.games.tetris.education.rules import COLS, ROWS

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


class RenNativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.process = ren_native.RenProcess()
        self.addCleanup(self.process.close)
        patch = mock.patch.object(ren_native, "_process", self.process)
        patch.start()
        self.addCleanup(patch.stop)
        self.expected = ren_search.find_ren_plan(*QUESTION, WELL)
        self.assertGreater(len(self.expected.steps), 2, "前提: 続く局面")

    def start(self) -> None:
        """1回目の呼び出しで起動し、使えるようになるまで待つ。"""
        self.assertEqual(ren_native.find_ren_plan(*QUESTION, WELL), self.expected, "起動を待つ間は Python 版の答え")
        self.assertTrue(self.process.wait_ready(20))

    def python_must_not_run(self):  # noqa: ANN201
        return mock.patch.object(ren_search, "find_ren_plan", side_effect=AssertionError("Python 版で探している"))


@unittest.skipUnless(pc_native.PC_SEARCH_EXE.exists(), "pc-search.exe が未ビルド(native/pc-search で cargo build --release)")
class TestExe(RenNativeTest):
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
                self.assertEqual(ren_native.find_ren_plan(*question, WELL), expected)
            found += expected is not None
        self.assertGreater(found, 50, "続く問題が少なく、手順を比べられていない")
        self.assertLess(found, len(questions), "続かない問題が無い")

    def test_one_process_is_reused_and_closed(self) -> None:
        with mock.patch.object(ren_native.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.start()
            for _ in range(5):
                ren_native.find_ren_plan(*QUESTION, WELL)
            self.assertEqual(popen.call_count, 1)
        proc = self.process._proc
        self.process.close()
        proc.wait(10)

    def test_other_well_uses_python(self) -> None:
        self.start()
        well = range(0, 4)
        self.assertEqual(ren_native.find_ren_plan(*QUESTION, well), ren_search.find_ren_plan(*QUESTION, well))


class TestFallback(RenNativeTest):
    """exe が使えない時は Python 版で探す。"""

    def fake_exe(self, code: str):  # noqa: ANN201
        real = subprocess.Popen
        return mock.patch.object(
            ren_native.subprocess, "Popen", side_effect=lambda _command, **kwargs: real([sys.executable, "-c", code], **kwargs)
        )

    def test_missing_exe_is_not_started_again_for_a_while(self) -> None:
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(pc_native, "PC_SEARCH_EXE", Path(folder) / "none.exe"), \
                mock.patch.object(ren_native.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.assertEqual(ren_native.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertFalse(self.process.wait_ready(10))
            self.assertEqual(ren_native.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertEqual(popen.call_count, 1)
            self.process._retry_at = 0.0
            ren_native.find_ren_plan(*QUESTION, WELL)
            self.assertFalse(self.process.wait_ready(10))
            self.assertEqual(popen.call_count, 2, "しばらくしたら、また試す")

    def test_old_exe_without_ren(self) -> None:
        with self.fake_exe("print(input() and 'error', flush=True); input()"):
            self.assertEqual(ren_native.find_ren_plan(*QUESTION, WELL), self.expected)
            self.assertFalse(self.process.wait_ready(20))

    def test_exe_that_stops_answering(self) -> None:
        for name, code in (("黙る", "input(); print('none', flush=True); input(); import time; time.sleep(60)"),
                           ("終わる", "input(); print('none', flush=True)"),
                           ("読めない", "input(); print('none', flush=True); input(); print('error', flush=True); input()")):
            with self.subTest(name), self.fake_exe(code):
                self.process._retry_at = 0.0
                self.start()
                proc = self.process._proc
                start = time.monotonic()
                self.assertEqual(ren_native.find_ren_plan(*QUESTION, WELL), self.expected)
                self.assertLess(time.monotonic() - start, 5)
                self.assertIsNone(self.process._proc, "動かない exe を使い続けている")
                proc.wait(10)


if __name__ == "__main__":
    unittest.main()

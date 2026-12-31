"""Rust 製のパフェ探索(pc_native.py・native/pc-search)のテスト。

Python 版(pc_search.find_perfect_clear)と同じ答えになること、打ち切れること、exe が使えない時に Python 版で探すこと。
未ビルドの環境では、exe を使うテストは飛ばす。
"""

from __future__ import annotations

import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import tests.tetris.config_isolation  # noqa: E402,F401
from uedock.games.tetris.education import pc_native, pc_process  # noqa: E402
from uedock.games.tetris.education.pc_search import TIMEOUT, PCStep, _lock, find_perfect_clear, placements  # noqa: E402
from uedock.games.tetris.education.rules import COLS, ROWS  # noqa: E402

PIECES = "IOTSZJL"
# 2段パフェ: 下2段の左6列が埋まり、右4列に I を横に2本で消える
BOARD = frozenset((r, c) for r in (20, 21) for c in range(6))
SEQUENCE = ["I", "I", "O", "T", "S"]

needs_exe = unittest.skipUnless(
    pc_native.PC_SEARCH_EXE.exists(), "pc-search.exe が未ビルド(native/pc-search で cargo build --release)"
)


def bag(rng: random.Random, count: int) -> list[str]:
    out: list[str] = []
    while len(out) < count:
        out += rng.sample(PIECES, 7)
    return out[:count]


def random_board(rng: random.Random, height: int) -> frozenset:
    """すき間のある積み(横穴も含む)。揃った行は作らない。"""
    fill = rng.uniform(0.3, 0.95)
    board = {(ROWS - 1 - h, c) for h in range(height) for c in range(COLS) if rng.random() < fill}
    for r in range(ROWS - height, ROWS):
        if all((r, c) in board for c in range(COLS)):
            board.discard((r, rng.randrange(COLS)))
    return frozenset(board)


def solvable_board(rng: random.Random) -> frozenset:
    """縦に1〜4列空いた4段から何マスか抜いた盤面。パフェになる組が多い。"""
    left, width = rng.randrange(COLS - 3), rng.randint(1, 4)
    board = {(r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS) if not left <= c < left + width}
    for _ in range(-len(board) % 4 + rng.choice((0, 4))):
        board.discard(rng.choice(sorted(board)))
    return frozenset(board)


def tetris_board(rng: random.Random) -> frozenset:
    """右端の1列と、上の2段の O 1個分が空いた4段。O と I でテトリスのパフェになる。"""
    left = rng.randrange(COLS - 2)
    hole = {(r, c) for r in (ROWS - 4, ROWS - 3) for c in (left, left + 1)}
    return frozenset((r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS - 1)) - hole


@needs_exe
class TestSameAsPython(unittest.TestCase):
    def test_placements(self) -> None:
        rng = random.Random(1)
        boards = [random_board(rng, rng.randint(0, 20)) for _ in range(60)]
        lines, expected = [], []
        for board in boards:
            cells = ",".join(str(r * COLS + c) for r, c in sorted(board)) or "-"
            for piece in PIECES:
                lines.append(f"reach {piece} {cells}\n")
                expected.append(";".join(",".join(str(r * COLS + c) for r, c in p) for p in placements(board, piece)) or "-")
        done = subprocess.run([str(pc_native.PC_SEARCH_EXE)], input="".join(lines), capture_output=True, text=True, timeout=60)
        # 後ろの、回転で収まる物は test_native_search.py が比べる
        self.assertEqual([line.split(" ")[0] for line in done.stdout.split("\n")[:-1]], expected)

    def test_search(self) -> None:
        rng = random.Random(2)
        found = tetris = 0
        for number in range(60):
            board = (tetris_board(rng), solvable_board(rng), random_board(rng, rng.randint(1, 3)))[number % 3]
            sequence, hold = bag(rng, 5), rng.choice((None, *PIECES))
            can_hold = rng.random() < 0.8
            start = time.monotonic()
            expected = find_perfect_clear(board, sequence, hold, can_hold=can_hold, time_limit=2.0)
            if time.monotonic() - start >= 2.0:
                continue  # Python 版が探し切れなかった問題は比べられない
            with self.subTest(number=number):
                answer = pc_native.search(board, sequence, hold, can_hold=can_hold, time_limit=10.0)
                self.assertEqual(answer, expected)
            if expected:
                found += 1
                rest, cleared = board, []
                for step in expected:
                    rest, lines = _lock(rest, step.cells)
                    cleared.append(lines)
                tetris += 4 in cleared
        self.assertGreater(found, 5, "パフェのある問題が少なく、手順を比べられていない")
        self.assertGreater(tetris, 0, "テトリスを含む問題が無い")

    def test_hold_only(self) -> None:
        board = BOARD | {(r, c) for r in (20,) for c in range(6, 10)}
        board, _ = _lock(board, ())
        self.assertEqual(
            pc_native.search(board, [], "I", time_limit=3.0), find_perfect_clear(board, [], "I"), "ミノの並びが空でも読める"
        )


@needs_exe
class TestCancel(unittest.TestCase):
    def test_cancel_stops_the_exe(self) -> None:
        cancel = threading.Event()
        cancel.set()
        real, started = subprocess.Popen, []

        def slow(_command, **kwargs):
            started.append(real([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs))
            return started[-1]

        start = time.monotonic()
        with mock.patch.object(pc_native.subprocess, "Popen", slow):
            self.assertEqual(pc_native.search(BOARD, SEQUENCE, None, time_limit=30.0, cancel=cancel), TIMEOUT)
        self.assertLess(time.monotonic() - start, 10)
        self.assertIsNotNone(started[0].poll(), "打ち切った exe が残っている")
        self.assertTrue(pc_native.available(), "打ち切りは、exe が動かなかったことにはしない")


class TestFallback(unittest.TestCase):
    """exe が使えない時は Python 版で探す。"""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.exe = Path(folder.name) / "pc-search.exe"
        for patch in (mock.patch.object(pc_native, "PC_SEARCH_EXE", self.exe), mock.patch.dict(pc_native._retry_at, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.expected = find_perfect_clear(BOARD, SEQUENCE, None)
        self.assertTrue(self.expected, "前提: パフェが見つかる局面")

    def test_missing_exe(self) -> None:
        with self.assertRaises(pc_native.SearchUnavailable):
            pc_native.search(BOARD, SEQUENCE, None, time_limit=3.0)
        self.assertEqual(pc_native.find_pc(BOARD, SEQUENCE, None, time_limit=3.0), self.expected)

    def test_broken_exe_is_not_started_again_for_a_while(self) -> None:
        self.exe.write_bytes(b"not an exe")
        with mock.patch.object(pc_native.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            for _ in range(2):
                self.assertEqual(pc_native.find_pc(BOARD, SEQUENCE, None, time_limit=3.0), self.expected)
            self.assertEqual(popen.call_count, 1)
            pc_native._retry_at[self.exe] = time.monotonic() - 1.0
            pc_native.find_pc(BOARD, SEQUENCE, None, time_limit=3.0)
            self.assertEqual(popen.call_count, 2, "しばらくしたら、また試す")

    def test_no_answer(self) -> None:
        self.exe.write_bytes(b"")
        real = subprocess.Popen
        for code in ("import time; time.sleep(60)", "print('error')", "pass"):
            pc_native._retry_at.clear()
            fake = lambda _command, code=code, **kwargs: real([sys.executable, "-c", code], **kwargs)  # noqa: E731
            with self.subTest(code=code), mock.patch.object(pc_native.subprocess, "Popen", fake), \
                    mock.patch.object(pc_native, "GRACE_SEC", 0.1), self.assertRaises(pc_native.SearchUnavailable):
                pc_native.search(BOARD, SEQUENCE, None, time_limit=0.5)

    def test_simulator_uses_a_child_process(self) -> None:
        process = pc_process.PcSearchProcess()
        self.addCleanup(process.close)
        self.assertEqual(process.submit(BOARD, SEQUENCE, None, True, 3.0).result(timeout=60), self.expected)
        self.assertIsNotNone(process._pool, "Python 版は画面のプロセスの外で動かす")


class TestParse(unittest.TestCase):
    def test_answers(self) -> None:
        self.assertIsNone(pc_native.parse_result("none\n"))
        self.assertEqual(pc_native.parse_result("timeout\n"), TIMEOUT)
        self.assertEqual(
            pc_native.parse_result("I1:216,217,218,219\n"), [PCStep("I", ((21, 6), (21, 7), (21, 8), (21, 9)), True)]
        )
        for text in ("", "error", "I1", "I:1,2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                pc_native.parse_result(text)


if __name__ == "__main__":
    unittest.main()

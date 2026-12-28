"""異種戦(相手がテトリス)で、REN ゲージの見本の画面を保存する(worker.py の _save_ren_evidence)。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PySide6 import QtWidgets


class RenEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from uedock.games.puyo.worker import AssistWorker

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.worker = AssistWorker(calibration=None, client=None, debug_log_path=Path(self.tmp.name) / "log.txt",  # type: ignore[arg-type]
                                   mixed_opponent="tetris")
        self.worker._ren_dir = Path(self.tmp.name) / "ren"
        self.saved: list[str] = []
        self.worker._ren_saver.save = lambda path, frame, params=None: self.saved.append(path.name) or True  # type: ignore[method-assign]
        self.logs: list[str] = []
        self.worker._log = self.logs.append

    def _frames(self, t0: float, t1: float) -> None:
        t = t0
        while t <= t1 + 1e-9:
            self.worker._remember_ren_frame(t, np.zeros((1, 1, 3), np.uint8))
            t += 0.05

    def test_saves_frames_before_and_after_the_increase(self) -> None:
        from uedock.games.puyo.worker import REN_EVIDENCE_BEFORE_FRAMES

        w = self.worker
        self._frames(0.0, 10.0)
        w._save_ren_evidence(10.0, 6)
        before = [n for n in self.saved if "_before_" in n]
        self.assertEqual(len(before), REN_EVIDENCE_BEFORE_FRAMES)
        self.assertTrue(all(n.startswith("ren01_0010.00s_pending0to6") for n in before), before)
        self._frames(10.05, 13.0)
        after = [n for n in self.saved if "_after_" in n]
        self.assertTrue(5 <= len(after) <= 7, after)  # 1.5秒を 0.25秒ごと
        self.assertTrue(any("REN ゲージの見本" in text for text in self.logs), self.logs)

    def test_decrease_does_not_save(self) -> None:
        w = self.worker
        self._frames(0.0, 2.0)
        w._save_ren_evidence(2.0, 6)
        count = len(self.saved)
        w._save_ren_evidence(2.5, 0)  # 相殺・着弾で減った
        w._save_ren_evidence(2.6, 0)
        self.assertEqual(len(self.saved), count)

    def test_not_collected_outside_tetris_mixed_battle(self) -> None:
        w = self.worker
        w.mixed_opponent = ""
        self._frames(0.0, 2.0)
        w._save_ren_evidence(2.0, 6)
        self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main()

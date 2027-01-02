"""画像認識の別プロセス化(src/recognize_process.py)のテスト。

1P と 2P の認識が同じプロセスで取り合いになり、
1回 75ms → 約125ms に遅くなった。1P と 2P を同時に動かす時は、側ごとの子プロセスで撮影と認識をする。
"""

from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.tetris.config_isolation  # noqa: E402,F401
from PySide6 import QtWidgets  # noqa: E402

from tests.tetris.steady_ticks import setUpModule  # noqa: E402,F401
from uedock.games.tetris import worker as app  # noqa: E402
from uedock.games.tetris.capture.window_detect import GameWindow, layout_calibration  # noqa: E402
from tests.tetris.test_assist_worker import _make_calibration, _recognition  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


@unittest.skipUnless(sys.platform == "win32", "Windows だけ")
class TestRecognizerProcess(unittest.TestCase):
    def test_child_process_recognizes_and_closes(self) -> None:
        from uedock.games.tetris.recognize_process import RecognizerProcess

        recognizer = RecognizerProcess()
        try:
            # 実際の画面を撮って認識する(ゲームが映っていなければ None)。子プロセスとのやり取りが通ればよい
            cal = layout_calibration(GameWindow(1, "", 0, 0, 800, 450))
            result = recognizer.recognize(cal, previous_piece_hint=None)
            self.assertTrue(result is None or isinstance(result, app.RecognitionResult))
            recognizer.wait_new_frame()  # 待った後も、依頼と返事がずれない
            result = recognizer.recognize(cal, previous_piece_hint=None)
            self.assertTrue(result is None or isinstance(result, app.RecognitionResult))
            self.assertEqual(len(recognizer.timings), 2, "待っただけの分を、撮影の記録に数えた")
        finally:
            recognizer.close()
        self.assertFalse(recognizer._process.is_alive(), "子プロセスが残った")


class TestWorkerUsesChildProcess(unittest.TestCase):
    def _worker(self):
        worker = app.AssistWorker(_make_calibration(), MagicMock(), None, separate_recognition=True)
        worker.cold_clear.poll_suggestion.return_value = None
        return worker

    def test_recognition_comes_from_the_child(self) -> None:
        worker = self._worker()
        worker._recognizer = MagicMock()
        worker._recognizer.recognize.return_value = _recognition(current_piece="T")
        with patch("uedock.games.tetris.worker.recognize", side_effect=AssertionError("このスレッドで認識した")):
            worker._tick_once(capture=MagicMock())
        worker._recognizer.recognize.assert_called_once()
        self.assertEqual(worker._last_current_piece, "T")

    def test_falls_back_when_the_child_fails(self) -> None:
        worker = self._worker()
        broken = MagicMock()
        broken.recognize.side_effect = TimeoutError("応答なし")
        worker._recognizer = broken
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="L")) as local:
            worker._tick_once(capture=MagicMock())
            worker._tick_once(capture=MagicMock())
        broken.close.assert_called_once()
        self.assertIsNone(worker._recognizer, "動かない子プロセスを使い続けている")
        self.assertEqual(local.call_count, 2, "子プロセスが動かない時に、このスレッドで認識していない")

    def test_rests_in_the_child(self) -> None:
        worker, capture = self._worker(), MagicMock()
        worker._recognizer = recognizer = MagicMock()
        worker._rest(capture)
        recognizer.wait_new_frame.assert_called_once()
        capture.wait_new_frame.assert_not_called()
        # 待つ間に応答が無くなったら、遅れて届く返事を次の依頼の返事と取り違えないよう、もう使わない
        recognizer.wait_new_frame.side_effect = TimeoutError("応答なし")
        worker._rest(capture)
        recognizer.close.assert_called_once()
        worker._rest(capture)
        capture.wait_new_frame.assert_called_once()

    def test_logs_the_capture_method_when_it_changes(self) -> None:
        worker = self._worker()
        worker._debug_log_file = io.StringIO()
        worker._recognizer = MagicMock()
        worker._recognizer.recognize.return_value = None
        for method in ("DXGI(Rust)", "DXGI(Rust)", "mss(理由)"):
            worker._recognizer.capture_method = method
            worker._tick_once(capture=MagicMock())
        lines = [line for line in worker._debug_log_file.getvalue().splitlines() if "画面の撮影=" in line]
        self.assertEqual(lines, ["----- 画面の撮影=DXGI(Rust) -----", "----- 画面の撮影=mss(理由) -----"])


if __name__ == "__main__":
    unittest.main()

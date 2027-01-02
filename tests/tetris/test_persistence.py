"""「続いているか」を時間で数えること(persistence.py)と、読む間隔が変わっても支援モードの判断の時間が変わらないことのテスト。"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from tests.tetris import config_isolation  # noqa: F401
from tests.tetris.test_assist_worker import _make_calibration, _move, _recognition
from uedock.games.tetris.engine.opener_recovery import RecoveryGate
from uedock.games.tetris.persistence import Persistence
from uedock.games.tetris.recognition import _stabilize_settled_grid
from uedock.games.tetris.worker import CONFIRM_SEC, RECOGNITION_FAILURE_RESET_SEC, AssistWorker

# 1回の読み取りの間隔(秒)。Rust 版で記録なし・2026-12-30 と 2027-01-02 の実機・12月前半の実機の遅い時
INTERVALS = (0.02, 0.05, 0.14)
NEXT = ("O", "L", "J", "S", "Z")
AFTER = ("L", "J", "S", "Z", "I")


class PersistenceTest(unittest.TestCase):
    def test_needs_both_time_and_times(self) -> None:
        watch = Persistence(0.1, times=3)
        self.assertEqual([watch.note(t) for t in (1.0, 1.04, 1.08, 1.12)], [False, False, False, True])
        watch.reset()
        self.assertEqual([watch.note(t) for t in (2.0, 2.5, 2.51)], [False, False, True], "離れた2回だけで続いたとみなしている")

    def test_another_value_starts_over(self) -> None:
        watch = Persistence(0.1)
        self.assertEqual([watch.note(t, v) for t, v in ((0.0, "L"), (0.09, "I"), (0.15, "I"), (0.2, "I"))], [False, False, False, True])

    def test_reset_starts_over_even_with_the_same_value(self) -> None:
        watch = Persistence(0.1)
        watch.note(0.0, None)
        watch.reset()
        self.assertFalse(watch.note(5.0, None))
        self.assertEqual(watch.count, 1)


class SameTimeAtAnySpeedTest(unittest.TestCase):
    """読む間隔を変えて支援モードの観測ループを動かす。"""

    def _start(self, interval: float) -> None:
        self.interval = interval
        self.now = 1000.0
        cold_clear = MagicMock()
        cold_clear.poll_suggestion.return_value = _move("O")
        self.worker = AssistWorker(_make_calibration(), cold_clear, debug_log_path=None)
        self._see(0.0, _recognition(current_piece="T", next_queue=NEXT))

    def _see(self, seconds: float, recognition) -> float:  # noqa: ANN001
        """seconds 秒の間、同じ画面を読み続ける(短くても1回は読む)。"""
        end = self.now + seconds
        while True:
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=self.now):
                with patch("uedock.games.tetris.worker.recognize", return_value=recognition):
                    self.worker._tick_once(capture=MagicMock())
            self.now += self.interval
            if self.now > end:
                return end

    def test_placed_piece_read_while_the_new_one_is_hidden(self) -> None:
        # 2027-01-02 の実機: 新しいミノが上端で約0.4秒隠れる間、置いたばかりのミノを操作ミノと読み続けた。読み取りが速くなって
        # 「8回続けて」が0.4秒で満たされ、置いたミノへ合わせ直し、正しい提案を捨てていた
        for interval in INTERVALS:
            with self.subTest(interval=interval):
                self._start(interval)
                self._see(0.45, _recognition(current_piece="T", next_queue=AFTER))  # 新しいミノは O、画像は置いた T のまま
                self.assertEqual(self.worker._last_current_piece, "O")
                self._see(0.1, _recognition(current_piece="O", next_queue=AFTER))
                self._see(0.45, _recognition(current_piece="T", next_queue=AFTER))  # いったん正しく読めたら数え直す
                self.assertEqual(self.worker._last_current_piece, "O")

    def test_lasting_disagreement_is_still_resynced(self) -> None:
        for interval in INTERVALS:
            with self.subTest(interval=interval):
                self._start(interval)
                self._see(AssistWorker.CURRENT_PIECE_DESYNC_SEC + interval * 2, _recognition(current_piece="T", next_queue=AFTER))
                self.assertEqual(self.worker._last_current_piece, "T")

    def test_next_is_anchored_again_after_the_same_time(self) -> None:
        far = ("I", "T", "O", "J", "L")
        for interval in INTERVALS:
            with self.subTest(interval=interval):
                self._start(interval)
                self._see(0.0, _recognition(current_piece="T", next_queue=NEXT))  # 2回目で基準が決まる
                self._see(AssistWorker.NEXT_REANCHOR_SEC - interval * 2, _recognition(current_piece="T", next_queue=far, next_slots_raw=far))
                self.assertEqual(self.worker._confirmed_next_slots, NEXT)
                self._see(interval * 3, _recognition(current_piece="T", next_queue=far, next_slots_raw=far))
                self.assertEqual(self.worker._confirmed_next_slots, far)

    def test_one_slot_is_not_replaced_by_two_looks_at_the_same_flash(self) -> None:
        wrong = ("O", "L", "J", "S", "T")
        self._start(0.02)
        self._see(0.0, _recognition(current_piece="T", next_queue=NEXT))
        self._see(0.02, _recognition(current_piece="T", next_queue=wrong, next_slots_raw=wrong))  # 0.02秒の間に2回
        self.assertEqual(self.worker._confirmed_next_slots, NEXT)
        self._see(CONFIRM_SEC, _recognition(current_piece="T", next_queue=wrong, next_slots_raw=wrong))
        self.assertEqual(self.worker._confirmed_next_slots, wrong)

    def test_failures_reset_the_state_after_the_same_time(self) -> None:
        for interval in (0.02, 0.05):
            with self.subTest(interval=interval):
                self._start(interval)
                self._see(RECOGNITION_FAILURE_RESET_SEC - interval * 2, None)
                self.assertIsNotNone(self.worker._confirmed_next_slots)
                self._see(interval * 3, None)
                self.assertIsNone(self.worker._confirmed_next_slots)

    def test_board_baseline_needs_the_same_board_for_a_while(self) -> None:
        self._start(0.02)
        before = self.worker._last_board_key
        changed = _recognition(current_piece="T", next_queue=NEXT, filled_cells=((19, 0), (19, 1)))
        self._see(0.02, changed)
        self.assertEqual(self.worker._last_board_key, before)
        self._see(CONFIRM_SEC, changed)
        self.assertEqual(self.worker._last_board_key, changed.board_key)


class CellTimeTest(unittest.TestCase):
    """着地済みのマス1つずつの確認(recognition._stabilize_settled_grid)。"""

    def _read(self, interval: float, values: list[str | None], before: str | None = "J") -> list[str | None]:
        """左下のマスを interval 秒ごとに values と読んだ時の、確定した値の並び。"""
        confirmed: list[list[str | None]] = [[None] * 10 for _ in range(20)]
        confirmed[19][0] = before
        pending = None
        out = []
        for i, value in enumerate(values):
            raw: list[list[str | None]] = [[None] * 10 for _ in range(20)]
            raw[19][0] = value
            confirmed, pending = _stabilize_settled_grid(raw, 0, confirmed, pending, now=100.0 + i * interval)
            out.append(confirmed[19][0])
        return out

    def test_short_flash_does_not_open_a_hole(self) -> None:
        # 0.02秒ごとに読むと、0.03秒ほどの演出も2回続けて「空」と読める
        self.assertEqual(self._read(0.02, [None, None, "J"]), ["J", "J", "J"])

    def test_cleared_cell_is_accepted_after_the_time(self) -> None:
        self.assertEqual(self._read(0.021, [None] * 4), ["J", "J", None, None])
        for interval in (0.05, 0.14):  # 今までどおり、2回目の読み取りで確定する
            with self.subTest(interval=interval):
                self.assertEqual(self._read(interval, [None] * 2), ["J", None])

    def test_color_change_follows_the_same_time(self) -> None:
        self.assertEqual(self._read(0.021, ["I"] * 3), ["J", "J", "I"])

    def test_changing_value_starts_over(self) -> None:
        self.assertEqual(self._read(0.021, [None, "I", None, None, None]), ["J", "J", "J", "J", None])
        self.assertEqual(self._read(0.021, [None, "J", None, None]), ["J"] * 4)

    def test_new_block_on_the_floor_is_still_immediate(self) -> None:
        self.assertEqual(self._read(0.021, ["T"], before=None), ["T"])

    def test_worker_hands_the_time_of_the_reading_to_recognize(self) -> None:
        worker = AssistWorker(_make_calibration(), MagicMock(), debug_log_path=None)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1234.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=None) as recognize:
                worker._tick_once(capture=MagicMock())
        self.assertEqual(recognize.call_args.kwargs["now"], 1234.5)


class RecoveryGateTimeTest(unittest.TestCase):
    def test_waits_for_the_time(self) -> None:
        result = MagicMock(status="unique_within_bound", candidates=["候補"])
        gate = RecoveryGate(required_sec=CONFIRM_SEC)
        found = [gate.accept(result, frame_id=i, trustworthy=True, observed_turn="手番", now=10.0 + i * 0.02) for i in range(4)]
        self.assertEqual(found[:2], [None, None])
        self.assertIn("候補", found[2:])


if __name__ == "__main__":
    unittest.main()

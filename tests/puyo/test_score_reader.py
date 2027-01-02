"""ゲームの点数表示(盤面の下の8桁)の読み取り(vision/score_reader.py)と、連鎖の点数の数え方(worker.py)。

ゲームの画面はリポジトリに入れないので、字体の代わりに OpenCV の文字で作った点数欄で確かめる(白い塗り・暗い縁は同じ)。
"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets  # noqa: E402

from uedock.games.puyo.engine.tracker import PlayerTracker  # noqa: E402
from uedock.games.puyo.vision.score_reader import (  # noqa: E402
    CELL_H,
    CELL_W,
    CELLS,
    MARGIN,
    ScoreReader,
    ScoreReading,
    build_exemplars,
)


def _strip(label: str, shift: int = 0, background: int = 150) -> np.ndarray:
    """ゲームの点数欄に似せた帯(白い塗りに暗い縁の文字を、8つのマスの中央に描く)。shift は左右のずれ(px)。"""
    img = np.full((CELL_H, CELL_W * CELLS + 2 * MARGIN), background, np.uint8)
    for k, ch in enumerate(label):
        if ch == " ":
            continue
        x = MARGIN + k * CELL_W + 6 + shift
        cv2.putText(img, ch, (x, CELL_H - 10), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 40, 9, cv2.LINE_AA)
        cv2.putText(img, ch, (x, CELL_H - 10), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 4, cv2.LINE_AA)
    return img


def _reader() -> ScoreReader:
    cells, names = build_exemplars([(_strip("01234567"), "01234567"), (_strip("89  x   "), "89  x   ")])
    return ScoreReader(cells, names)


class ScoreReaderTest(unittest.TestCase):
    def test_reads_the_total(self) -> None:
        self.assertEqual(_reader().read_strip(_strip("00098765")), ScoreReading(total=98765, text="00098765"))

    def test_reads_a_chain_step(self) -> None:
        # 連鎖の段では「40×  8」(消した個数×10 × 倍率)が出る
        reading = _reader().read_strip(_strip("  40x  8"))
        self.assertEqual(reading.step, (40, 8))
        self.assertIsNone(reading.total)

    def test_small_misalignment_is_tolerated(self) -> None:
        self.assertEqual(_reader().read_strip(_strip("00011606", shift=3)).total, 11606)

    def test_unreadable_strip_is_none(self) -> None:
        noise = np.random.default_rng(0).integers(0, 256, (CELL_H, CELL_W * CELLS + 2 * MARGIN)).astype(np.uint8)
        self.assertIsNone(_reader().read_strip(noise))

    def test_missing_digit_names_in_label_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            build_exemplars([(_strip("0123"), "0123")])


class FakeReader:
    """決まった順に読みを返す点数欄の読み取り。盤面(geometry に渡す名前)ごとに別の並びを返す。"""

    def __init__(self, readings: dict[str, list[ScoreReading | None]]) -> None:
        self.readings = {who: list(rs) for who, rs in readings.items()}
        self.names = ["0"]

    def read(self, frame_bgr, geometry, origin):  # noqa: ANN001, ANN201
        rs = self.readings.get(geometry, [])
        return rs.pop(0) if rs else None


PLAYERS = {"self": SimpleNamespace(geometry=lambda: "self"), "enemy": SimpleNamespace(geometry=lambda: "enemy")}


class ChainScoreTest(unittest.TestCase):
    """連鎖の前と後の合計の差を、ゲームの点数として数える(worker.py の _update_score)。"""

    def setUp(self) -> None:
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from uedock.games.puyo.overlay.renderer import OverlayDrawData
        from uedock.games.puyo.worker import AssistWorker

        self.worker = AssistWorker(calibration=None, client=None, debug_log_path=None)  # type: ignore[arg-type]
        self.logs: list[str] = []
        self.worker._log = self.logs.append
        self.shown: list = []
        self.worker.draw_data_ready.connect(self.shown.append)
        self.worker._last_data = OverlayDrawData(axis_cell=(12, 0), child_cell=(11, 0), axis_color="red", child_color="blue", label="build")

    def _feed(self, readings: list[ScoreReading | None], t0: float, who: str = "self") -> float:
        """who の盤面の読みを1つずつ流す(SCORE_READ_EVERY tick に1回読むので、その分 tick を進める)。"""
        from uedock.games.puyo.worker import SCORE_READ_EVERY

        self.worker._score_reader = FakeReader({who: readings})  # type: ignore[assignment]
        t = t0
        for _ in range(len(readings) * SCORE_READ_EVERY):
            t += 0.02
            self.worker._now = t
            self.worker._update_score(t, np.zeros((1, 1, 3), np.uint8), PLAYERS, (0, 0))
        return t

    def test_chain_score_is_the_difference_of_totals(self) -> None:
        # 録画 と同じ並び: 1055 → 40×1 → 1095 → 40×8 → 1415
        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=1055)] * 2, 0.0)
        self.assertEqual(w._scores["self"].total, 1055)
        me.chain_expected = None
        w._on_self_chain_start()  # 再現できなかった連鎖(点数は分からない)
        t = self._feed([ScoreReading(step=(40, 1))] * 2 + [ScoreReading(total=1095)] * 2
                       + [ScoreReading(step=(40, 8))] * 2 + [ScoreReading(total=1415)] * 2, t)
        self.assertEqual(w._self_fire, (2, 360, True), "連鎖中に、ここまでの点数を出していない")
        me.chain_steps, me.chain_score = 2, 0
        w._now = t
        w._on_self_chain_end(me)
        w._on_self_spawn(me)  # 次の組ぷよが出たら確定する
        self.assertEqual(w._self_fire, (2, 360, False))
        self.assertTrue(any("連鎖の点数(ゲームの点数表示): 2連鎖 360点" in text for text in self.logs), self.logs)
        self.assertEqual(self.shown[-1].self_firing, (2, 360, False))

    def test_predicted_score_is_replaced_by_the_game_score(self) -> None:
        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=2000)] * 2, 0.0)
        w._on_self_chain_start()
        w._self_fire = (14, 107_100, True)  # 再現(外れていた)
        # ゲームは段ごとに合計を増やす(14段)
        totals = [2000 + 40] + [2000 + 40 + (101_990 - 2040) * k // 13 for k in range(1, 14)]
        t = self._feed([ScoreReading(step=(40, 1))] * 2 + [ScoreReading(total=v) for v in totals for _ in range(2)], t)
        self.assertEqual(w._self_fire, (14, 107_100, True), "再現できている間は再現の値を出す")
        me.chain_steps, me.chain_score = 14, 107_100
        w._now = t
        w._on_self_chain_end(me)
        from uedock.games.puyo.worker import CHAIN_SCORE_SETTLE_SEC

        self._feed([None] * int(CHAIN_SCORE_SETTLE_SEC / 0.02 + 2), t)  # 時間がたっても確定する
        self.assertEqual(w._self_fire, (14, 99_990, False))
        self.assertTrue(any("差 +7,110点" in text for text in self.logs), self.logs)

    def test_unstable_total_is_not_used(self) -> None:
        # 数字が切り替わる途中のフレーム(1回だけの読み)は採用しない
        w = self.worker
        self._feed([ScoreReading(total=100)] * 2 + [ScoreReading(total=180)] + [ScoreReading(total=100)], 0.0)
        self.assertEqual(w._scores["self"].total, 100)

    def test_chain_split_by_tracker_is_counted_as_one(self) -> None:
        # 8連鎖の途中で追跡が連鎖の終わりとみなし、最後の段を新しい連鎖(再現 1連鎖 40点)として
        # 数えた。次の組ぷよが出る前の発火は同じ連鎖の続きとして数え、連鎖全体(21,260点)を1つの連鎖として確定する
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=231)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=8, score=21_260)
        w._on_self_chain_start()
        # 実機と同じく段ごとに合計が増える(7段目まで)
        t = self._feed([ScoreReading(total=v) for v in (271, 591, 1_231, 2_511, 5_071, 9_971, 15_091) for _ in range(2)], t)
        me.chain_steps, me.chain_score = 8, 21_260
        w._now = t
        w._on_self_chain_end(me)  # 追跡が早めに終わりとみなした
        me.chain_expected = NS(step_totals=(), steps=1, score=40)
        w._on_self_chain_start()  # 最後の段を新しい発火と見た
        self.assertEqual(w._self_fire, (8, 21_260, True), "続きの段だけの再現に戻している")
        t = self._feed([ScoreReading(total=21_491)] * 2, t)
        me.chain_steps, me.chain_score = 1, 40
        w._now = t
        w._on_self_chain_end(me)
        self.assertEqual(w._self_fire, (8, 21_260, False))
        w._on_self_spawn(me)
        self.assertEqual(w._self_fire, (8, 21_260, False))
        finals = [text for text in self.logs if "連鎖の点数(ゲームの点数表示)" in text]
        self.assertEqual(len(finals), 1, finals)
        self.assertIn("8連鎖 21,260点(段の表示 0回) / 再現 8連鎖 21,260点 差 +0点", finals[0])

    def test_chain_split_after_the_replay_adds_the_steps(self) -> None:
        # 2026-12-11: 再現 5連鎖 6,020点(点滅からの復元が外れていた)で連鎖の終わりとみなした後に6段目があり、
        # ゲームの点数は 11,960点だった。続きの段は再現の後の段なので、6連鎖として出す(5連鎖のままにしない)
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=155)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=5, score=6_020)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=v) for v in (195, 695, 1_595, 2_875, 6_175) for _ in range(2)], t)
        me.chain_steps, me.chain_score = 5, 6_020
        w._now = t
        w._on_self_chain_end(me)
        me.chain_expected = NS(step_totals=(), steps=1, score=180)
        w._on_self_chain_start()  # 6段目を新しい発火と見た
        t = self._feed([ScoreReading(total=12_115)] * 2, t)
        me.chain_steps, me.chain_score = 1, 180
        w._now = t
        w._on_self_chain_end(me)
        self.assertEqual(w._self_fire, (6, 11_960, False), "続きの段だけ(1連鎖 180点)か、最初の再現の段数のまま")
        w._on_self_spawn(me)
        self._feed([None] * 10, t)
        self.assertEqual(w._self_fire, (6, 11_960, False))
        finals = [text for text in self.logs if "連鎖の点数(ゲームの点数表示)" in text]
        self.assertEqual(len(finals), 1, finals)
        self.assertIn("続き 1段を足して 6連鎖", finals[0])

    def test_drop_points_after_the_chain_are_not_counted(self) -> None:
        # 2026-12-12: 連鎖の終わりの後に次の組ぷよの下キーの点(+1)が入り、6連鎖 9,180点を 9,181点と数えた
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=7_603)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=6, score=9_180)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=v) for v in (7_643, 7_963, 9_103, 10_383, 12_943, 16_783) for _ in range(2)], t)
        me.chain_steps, me.chain_score = 6, 9_180
        w._now = t
        w._on_self_chain_end(me)
        t = self._feed([ScoreReading(total=16_784)] * 2, t)
        w._on_self_spawn(me)
        self._feed([None] * 10, t)
        self.assertEqual(w._self_fire, (6, 9_180, False))

    def test_chain_count_comes_from_the_score_increases(self) -> None:
        # 2026-12-12: 追跡が7連鎖を8段と数え、点滅からの再現も 6連鎖 8,680点と外れていた。
        # ゲームは段ごとに合計を増やすので、増えた回数(7回)を連鎖数として出す
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=10_216)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=6, score=8_680)
        w._on_self_chain_start()
        totals = (10_256, 10_576, 11_216, 12_496, 15_056, 18_896, 24_016)
        t = self._feed([ScoreReading(total=v) for v in totals for _ in range(2)], t)
        me.chain_steps, me.chain_score = 8, 0
        w._now = t
        w._on_self_chain_end(me)
        w._on_self_spawn(me)
        self._feed([None] * 10, t)
        self.assertEqual(w._self_fire, (7, 13_800, False))

    def test_wrong_replay_switches_to_the_game_score_during_the_chain(self) -> None:
        # 2026-12-12 4戦目: 上の方から撃った7連鎖を「再現 1連鎖 40点」と復元し、連鎖中ずっと 1連鎖 40点、
        # 終わりに「5連鎖(点数は再現できず)」と出していた。ゲームの点数が再現を超えたら点数表示の値に切り替える
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=337)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=1, score=40)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=v) for v in (377, 697, 1_337) for _ in range(2)], t)
        self.assertEqual(w._self_fire, (3, 1_000, True), "外れた再現(1連鎖 40点)を出し続けている")
        me.chain_steps = 2
        w._on_self_chain_step(me)  # 観測の段数で上書きしない
        self.assertEqual(w._self_fire, (3, 1_000, True))
        t = self._feed([ScoreReading(total=v) for v in (3_437, 10_437, 16_377, 22_877) for _ in range(2)], t)
        me.chain_steps, me.chain_score = 5, 0
        w._now = t
        w._on_self_chain_end(me)
        self.assertEqual(w._self_fire, (7, 22_540, False), "連鎖の終わりに追跡の段数(5連鎖)を出している")
        w._on_self_spawn(me)
        self._feed([None] * 10, t)
        self.assertEqual(w._self_fire, (7, 22_540, False))

    def test_too_high_replay_switches_when_a_step_score_differs(self) -> None:
        # 再現の方が多い連鎖も、段ごとの合計が再現と合わなければ、連鎖中に点数表示の値に切り替える
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=0)] * 2, 0.0)
        me.chain_expected = NS(steps=4, score=2_280, step_totals=(40, 360, 1_000, 2_280))
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=40)] * 2, t)
        me.chain_steps = 5
        w._on_self_chain_step(me)  # 1段を2段と数えても、点数表示が再現どおりなら再現のまま
        self.assertEqual(w._self_fire, (4, 2_280, True))
        t = self._feed([ScoreReading(total=540)] * 2, t)
        self.assertEqual(w._self_fire, (4, 2_280, True), "逆算を待たずに値を変えている")
        self._feed([ScoreReading(total=1_440)] * 2, t)  # 2段続けて合わず、逆算でも決まらない
        self.assertEqual(w._self_fire, (3, 1_440, True))

    def test_correct_replay_is_kept_until_the_last_score(self) -> None:
        # 再現が当たっていて、連鎖の終わりの時に最後の段の点がまだ読めていない: 再現の値のまま出す
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=1_000)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=3, score=1_000)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=v) for v in (1_040, 1_360) for _ in range(2)], t)
        self.assertEqual(w._self_fire, (3, 1_000, True))
        me.chain_steps, me.chain_score = 3, 1_000
        w._now = t
        w._on_self_chain_end(me)
        self.assertEqual(w._self_fire, (3, 1_000, False))

    def test_spawn_before_chain_end_closes_the_chain(self) -> None:
        # 次の組ぷよの出現と連鎖の終わりが同じ観測で見え、出現を先に受けた。終わりの時刻が無く確定できず、
        # 次の組ぷよの下キーの点(+8)と次の連鎖(6連鎖)まで前の連鎖(1連鎖 40点)に足していた(2026-12-06)
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=150)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=1, score=40)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=190)] * 2, t)
        # 出現が先。この時の追跡は、前の連鎖の点数と観測の段数を持ったまま(実機: 1連鎖 40点を「再現 2連鎖 10,900点」と比べた)
        me.chain_steps, me.chain_score = 2, 10_900
        w._now = t
        w._on_self_spawn(me)
        t = self._feed([None] * 2, t)
        me.chain_steps, me.chain_score = 1, 40
        w._now = t
        w._on_self_chain_end(me)  # 少し後に連鎖の終わり
        t = self._feed([None] * 5 + [ScoreReading(total=198)] * 2, t)  # 少し後に下キーの点
        me.chain_expected = NS(step_totals=(), steps=6, score=8_740)
        w._now = t
        w._on_self_chain_start()  # 置いた組ぷよで新しい連鎖
        self.assertEqual(w._self_fire, (6, 8_740, True), "前の連鎖の続きにしている")
        t = self._feed([ScoreReading(total=198 + v) for v in (40, 360, 1_000, 2_280, 4_840, 8_740) for _ in range(2)], t)
        me.chain_steps, me.chain_score = 6, 8_740
        w._now = t
        w._on_self_chain_end(me)
        w._on_self_spawn(me)
        finals = [text for text in self.logs if "連鎖の点数(ゲームの点数表示)" in text]
        self.assertEqual(len(finals), 2, finals)
        self.assertIn("1連鎖 40点(段の表示 0回) / 再現 1連鎖 40点 差 +0点", finals[0])
        self.assertIn("6連鎖 8,740点(段の表示 0回) / 再現 6連鎖 8,740点 差 +0点", finals[1])

    def test_all_clear_score_is_added_to_the_replay(self) -> None:
        # 全消しを取った連鎖は、ゲームが全消しの点を合計に足す。再現には入っていないので、比べる時に足す
        from types import SimpleNamespace as NS
        from uedock.games.puyo.worker import ALL_CLEAR_SCORE

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()  # 簡略な再現を入れるので、Python 版の追跡を使う
        t = self._feed([ScoreReading(total=11)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(), steps=1, score=40)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(total=11 + 40 + ALL_CLEAR_SCORE)] * 2, t)
        me.chain_steps, me.chain_score = 1, 40
        w._now = t
        w._note_all_clear_score("self")  # 追跡の all_clear
        self.assertTrue(w._scores["self"].chain.all_clear)
        w._on_self_chain_end(me)
        w._on_self_spawn(me)
        finals = [text for text in self.logs if "連鎖の点数(ゲームの点数表示)" in text]
        self.assertEqual(len(finals), 1, finals)
        self.assertIn(f"再現 1連鎖 40点 + 全消し {ALL_CLEAR_SCORE:,}点 差 +0点", finals[0])

    def _close_before_the_last_total(self, replay: tuple[int, int], all_clear: bool = True) -> list[str]:
        """3段目の「40×16」まで読み、合計が増えるのを読む前に、次の組ぷよが出た。"""
        from types import SimpleNamespace as NS

        w = self.worker
        me = w.trackers["self"] = PlayerTracker()
        t = self._feed([ScoreReading(total=70)] * 2, 0.0)
        me.chain_expected = NS(step_totals=(40, 360, 1000), steps=3, score=1000)
        w._on_self_chain_start()
        t = self._feed([ScoreReading(step=(40, 1))] + [ScoreReading(total=110)] * 2 + [ScoreReading(step=(40, 8))]
                       + [ScoreReading(total=430)] * 2 + [ScoreReading(step=(40, 16))], t)
        me.chain_steps, me.chain_score = replay
        w._now = t
        if all_clear:
            w._note_all_clear_score("self")
        w._on_self_chain_end(me)
        w._on_self_spawn(me)
        return self.logs

    def test_the_last_step_is_counted_before_its_total_is_read(self) -> None:
        # 2027-01-01: 正しい 3連鎖 1,000点と全消しを、2連鎖 360点と確定した
        for all_clear, score in ((True, 3100), (False, 1000)):
            with self.subTest(all_clear=all_clear):
                self.setUp()
                logs = self._close_before_the_last_total((3, 1000), all_clear)
                self.assertEqual(self.worker._self_fire, (3, score, False), logs)

    def test_the_last_step_is_not_counted_when_the_replay_differs(self) -> None:
        self._close_before_the_last_total((4, 2280))
        self.assertEqual(self.worker._self_fire, (2, 360, False))

    def test_enemy_score_is_not_read_by_default(self) -> None:
        # 両方を支援している時(既定)は、相手の点数欄を読まない(相手側の支援が読んだ値をパネルに出す)
        w = self.worker
        self._feed([ScoreReading(total=500)] * 2, 0.0, who="enemy")
        self.assertIsNone(w._scores["enemy"].total)

    def test_enemy_chain_score_when_supporting_one_side(self) -> None:
        # 片側だけを支援している時は、相手の盤面の点数欄も読み、相手の連鎖の点数をパネルの相手の欄に出す
        w = self.worker
        w.enemy_score = True
        en = w.trackers["enemy"]
        t = self._feed([ScoreReading(total=300)] * 2, 0.0, who="enemy")
        self.assertEqual(w._scores["enemy"].total, 300)
        en.chain_expected = None
        w._on_enemy_chain(en, "chain_start")  # 再現できなかった連鎖
        t = self._feed([ScoreReading(step=(40, 1))] * 2 + [ScoreReading(total=340)] * 2
                       + [ScoreReading(step=(40, 8))] * 2 + [ScoreReading(total=660)] * 2, t, who="enemy")
        self.assertEqual(w._enemy_fire, (2, 360, True), "相手の連鎖中に、ここまでの点数を出していない")
        self.assertIsNone(w._self_fire)
        en.chain_steps, en.chain_score = 2, 0
        w._now = t
        w._on_enemy_chain(en, "chain_end")
        from uedock.games.puyo.worker import CHAIN_SCORE_SETTLE_SEC

        self._feed([None] * int(CHAIN_SCORE_SETTLE_SEC / 0.02 + 2), t, who="enemy")
        self.assertEqual(w._enemy_fire, (2, 360, False))
        self.assertTrue(any("相手の連鎖の点数(ゲームの点数表示): 2連鎖 360点" in text for text in self.logs), self.logs)
        self.assertEqual(self.shown[-1].enemy_firing, (2, 360, False))


if __name__ == "__main__":
    unittest.main()

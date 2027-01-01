"""連鎖の途中の読み違いで、連鎖が分かれたり点数が変わったりしないかのテスト。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS

from PySide6 import QtWidgets

from tests.puyo.test_tracker import FPS, B, G, P, R, Y, Feeder, grid
from uedock.games.puyo.engine.chain_sim import simulate_chain
from uedock.games.puyo.engine.tracker import CHAIN_SCORE_WAIT_SECONDS, PlayerTracker, Snapshot, count_puyos
from uedock.games.puyo.worker import AssistWorker, ChainCount

TALL = ["..G...", "..B..."] * 5  # 3列目だけが高い盤面(1段目が消えた後、3列目が11段目まで残る)


class ChainKeptTest(unittest.TestCase):
    def test_a_wrong_replacement_is_undone_by_the_score(self) -> None:
        """2026-12-29 の記録: 正しい 5連鎖 7,460点を、途中で 4連鎖・3連鎖に置き換えて戻らなかった。"""
        right, wrong = grid(["RRRRRY"]), grid(["RRRRYY"])  # 100点と 40点
        tr = PlayerTracker()
        tr.chain_active, tr.chain_before, tr.chain_expected = True, wrong, simulate_chain(wrong)
        tr._chain_first = (simulate_chain(right), right)
        self.assertTrue(tr.refine_chain([100]))
        self.assertEqual((tr.chain_expected.score, tr.chain_before), (100, right))

    def test_a_misread_slot_does_not_cut_a_chain(self) -> None:
        board = grid(["RRRRPY"])
        rp, yp, yy = (R, P), (Y, P), (Y, Y)
        for next1, next2, wrong, after in (
            (rp, yp, (yp, yp), (yp, yy)),  # 「次」を読み違えた
            (yp, rp, (yp, yp), (rp, yy)),  # 「次の次」を読み違えて、次と同じ組に見えた
        ):
            with self.subTest(wrong=wrong, next1=next1):
                tr = PlayerTracker()
                tr.turn, tr.current_pair, tr.next1, tr.next2 = 92, (Y, P), next1, next2
                tr.chain_active, tr.chain_started_t, tr.chain_before_source = True, 1.0, "flash_frame"
                tr.chain_expected = simulate_chain(board)
                spawns = []
                for i in range(45):
                    a, b = wrong if 1 <= i < 10 else after if i >= 30 else (next1, next2)
                    events = []
                    tr._update_next(Snapshot(1.0 + i / FPS, board, a, b, 0), events)
                    spawns += [i for e in events if e.kind == "spawn"]
                self.assertEqual(spawns, [30])
                self.assertEqual((tr.turn, tr.next1, tr.next2), (93, *after))

    def _rival(self, full) -> Feeder:
        """盤面 full で発火した直後の、相手の側の追跡。"""
        fd = Feeder()
        fd.tracker = PlayerTracker(rival=True)
        fd.begin(full, (R, Y), (G, B), (Y, Y))
        fd.tracker.settling = True
        fd.tracker._await_spawn_after_chain = True
        return fd

    def test_a_rival_chain_goes_on_until_the_next_pair(self) -> None:
        """次の段を起こすぷよが出現マス(12段目の3列目)に落ちて読めない時も、1つの連鎖として数える。"""
        full, mid, last = grid(["RRRRBY", "GYBYBY", *TALL]), grid(["GYBYBY", *TALL]), grid([".YBY..", *TALL])
        fd = self._rival(full)
        fd.feed(full, (G, B), (Y, Y), frames=10)
        fd.feed(mid, (G, B), (Y, Y), frames=35)
        fd.feed(last, (G, B), (Y, Y), frames=25)
        fd.feed(last, (Y, Y), (R, G), frames=40)
        kinds = fd.kinds()
        self.assertEqual([kinds.count(k) for k in ("chain_start", "chain_step", "chain_end")], [1, 2, 1])
        self.assertLess(kinds.index("spawn"), kinds.index("chain_end"))
        self.assertEqual(count_puyos(fd.tracker.settled), count_puyos(last))

    def test_a_rival_chain_goes_on_while_a_group_is_seen(self) -> None:
        """消える組が見えていれば、3列目が低くても、段の間が3秒あいても続きとして数える。"""
        full, mid = grid(["BRRRGY", ".BBR..", "...B.."]), grid(["BBBBGY"])
        fd = self._rival(full)
        fd.feed(full, (G, B), (Y, Y), frames=10)
        fd.feed(mid, (G, B), (Y, Y), frames=5)
        self.assertIn("chain_start", fd.kinds())
        fd.tracker.chain_expected = None  # 再現が無い時(あれば、連鎖後の盤面との比べ方でも待つ)
        fd.feed(mid, (G, B), (Y, Y), seconds=3.0)
        self.assertNotIn("chain_end", fd.kinds())
        fd.feed(simulate_chain(full).final, (G, B), (Y, Y), seconds=0.6)
        self.assertEqual([fd.kinds().count(k) for k in ("chain_start", "chain_end")], [1, 1])

    def test_a_rival_chain_goes_on_while_puyos_are_missing(self) -> None:
        """2026-12-30 の記録: 連鎖後は20個のはずが、途中で11個に見えて終わりとみなし、5連鎖が分かれた。"""
        full = grid(["RRRRBY", "GYBYBY"])
        final = simulate_chain(full).final
        fd = self._rival(full)
        fd.feed(full, (G, B), (Y, Y), frames=10)
        fd.feed(grid(["GYB..."]), (G, B), (Y, Y), seconds=1.0)
        self.assertNotIn("chain_end", fd.kinds())
        fd.feed(final, (G, B), (Y, Y), seconds=0.6)
        self.assertEqual([fd.kinds().count(k) for k in ("chain_start", "chain_end")], [1, 1])
        self.assertEqual(count_puyos(fd.tracker.settled), count_puyos(final))

    def test_a_rival_chain_ends_at_once_when_nothing_can_hide(self) -> None:
        """3列目が低ければ読めないぷよは無いので、次の組ぷよを待たずに終わりにする。"""
        full = grid(["RRRRBY", "GYBYBY"])
        fd = self._rival(full)
        fd.feed(full, (G, B), (Y, Y), frames=10)
        fd.feed(simulate_chain(full).final, (G, B), (Y, Y), seconds=0.6)
        self.assertIn("chain_end", fd.kinds())

    def test_a_lost_rival_is_noticed_at_once(self) -> None:
        """相手が負けて盤面が空になった時は待たない(次の試合への切り替えが遅れる)。"""
        fd = Feeder()
        fd.tracker = PlayerTracker(rival=True)
        fd.begin(grid(["RRYYBB", "GGPPRR"]), (R, Y), (G, B), (Y, Y))
        fd.tracker.settling = True
        fd.tracker._await_spawn_after_chain = True
        fd.feed(grid([]), (G, B), (Y, Y), seconds=0.6)
        self.assertIn("all_clear_unconfirmed", fd.kinds())

    def test_garbage_that_fell_on_the_rival_is_taken_in(self) -> None:
        """終わりを待つ間に降ったおじゃまも、次の組ぷよが出た時の相手の盤面に入れる。"""
        full = grid(["RRRRBY", "GYBYBY", *TALL])
        fallen = [row[:] for row in simulate_chain(full).final]
        for c in (0, 1, 3, 4):
            fallen[max(r for r in range(13) if fallen[r][c] == "empty")][c] = "garbage"
        fd = Feeder()
        fd.tracker = PlayerTracker(rival=True)
        fd.begin(full, (R, Y), (G, B), (Y, Y))
        fd.tracker.settling = True
        fd.tracker._await_spawn_after_chain = True
        final = simulate_chain(full).final
        fd.feed(full, (G, B), (Y, Y), pending=4, frames=10)
        fd.feed(final, (G, B), (Y, Y), pending=4, frames=10)
        fd.feed(final, (G, B), (Y, Y), pending=0, frames=10)
        fd.feed(fallen, (G, B), (Y, Y), frames=5)
        self.assertTrue(fd.tracker.chain_active)
        fd.feed(fallen, (Y, Y), (R, G), frames=20)
        self.assertFalse(fd.tracker.chain_active)
        self.assertEqual(fd.tracker.settled[1:], fallen[1:])

    def _split_board(self) -> Feeder:
        """2連鎖の1段目が消えた後、盤面を一瞬空に読んだところまで流す(2026-12-27 の記録と同じ形)。"""
        full = grid(["RRRRBY", "YYYBGP"])
        self.assertEqual(simulate_chain(full).score, 40)
        fd = Feeder()
        fd.begin(full, (R, Y), (G, B), (Y, Y))
        fd.tracker.settling = True
        fd.tracker._await_spawn_after_chain = True
        fd.feed(grid([]), (G, B), (Y, Y), frames=5)
        fd.tracker.chain_expected = NS(score=360, steps=2, final=grid([]), step_totals=(40, 360))
        self.assertTrue(fd.tracker.chain_active)
        return fd

    def test_a_chain_goes_on_until_the_score_reaches_the_replay(self) -> None:
        fd = self._split_board()
        fd.tracker.note_chain_total(40, fd.t)
        fd.feed(grid([]), (G, B), (Y, Y), seconds=1.5)
        self.assertTrue(fd.tracker.chain_active, "点数がまだ届いていないのに終わりにした")
        fd.tracker.note_chain_total(360, fd.t)
        fd.feed(grid([]), (G, B), (Y, Y), frames=2)
        self.assertFalse(fd.tracker.chain_active, "点数が届いたのに終わりにしない")

    def test_a_chain_ends_when_the_score_stops(self) -> None:
        """再現の点数が高すぎた時も、点数が動かなくなれば終わる。点数を読めない時は今までどおり待たない。"""
        fd = self._split_board()
        fd.tracker.note_chain_total(40, fd.t)
        fd.feed(grid([]), (G, B), (Y, Y), seconds=CHAIN_SCORE_WAIT_SECONDS + 0.1)
        self.assertFalse(fd.tracker.chain_active)
        fd = self._split_board()
        fd.feed(grid([]), (G, B), (Y, Y), seconds=0.6)
        self.assertFalse(fd.tracker.chain_active)


class ShownReplayTest(unittest.TestCase):
    """逆算で点数が下がっても、出している値がゲームの点数と合っている間はパネルの値を変えない(worker.py の _refine_chain)。"""

    def setUp(self) -> None:
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.worker = AssistWorker(calibration=None, client=None, debug_log_path=None)  # type: ignore[arg-type]
        self.worker._log = lambda text: None
        self.tr = self.worker.trackers["self"] = PlayerTracker()  # 簡略な再現を直接入れるので、Python 版の追跡を使う
        self.high = NS(steps=8, score=23_440, step_totals=(100, 420, 1_060, 23_440))
        self.low = NS(steps=1, score=100, step_totals=(100,))
        self.tr.chain_active, self.tr.chain_expected = True, self.high
        self.worker._self_fire = (8, 23_440, True)
        self.count = ChainCount(base=0, now=0, why="")
        self.worker._scores["self"].chain = self.count

    def _refine(self, answer, totals: list[int]) -> tuple[int, int, bool]:
        """逆算の答えが answer(None なら変わらない)だった時に、パネルに出る値。"""
        def refine(_totals: list[int]) -> bool:
            if answer is not None:
                self.tr.chain_expected = answer
            return answer is not None

        self.tr.refine_chain = refine
        self.count.totals = totals
        self.worker._refine_chain("self")
        return self.worker._self_fire

    def test_a_lower_answer_is_not_shown_while_the_score_fits(self) -> None:
        self.assertEqual(self._refine(self.low, []), (8, 23_440, True))
        self.assertEqual(self._refine(None, [100]), (8, 23_440, True))
        self.assertEqual(self._refine(self.high, [100, 420]), (8, 23_440, True))
        self.assertIsNone(self.worker._kept_replay["self"])

    def test_the_lower_answer_is_shown_when_the_score_denies_the_old_one(self) -> None:
        low = NS(steps=2, score=360, step_totals=(40, 360))
        self.assertEqual(self._refine(low, []), (8, 23_440, True))
        self.assertEqual(self._refine(None, [40]), (2, 360, True))

    def test_the_first_answer_is_shown_again_at_once(self) -> None:
        """2026-12-30 の記録: 10連鎖 → 誤った 11連鎖 → 10連鎖に戻ったのに、11連鎖を出し続けた。"""
        self.worker._first_replay["self"] = self.high
        higher = NS(steps=9, score=30_000, step_totals=(100, 420, 30_000))
        self.assertEqual(self._refine(higher, [100]), (9, 30_000, True))
        self.assertEqual(self._refine(self.high, [100, 420]), (8, 23_440, True))

    def test_a_lower_score_with_the_same_steps_is_shown_at_once(self) -> None:
        """2026-12-30 の記録: 4連鎖 4,330点を、正しい 4連鎖 3,800点に直すのが 4秒遅れた。"""
        lower = NS(steps=8, score=22_000, step_totals=(100, 420, 22_000))
        self.assertEqual(self._refine(lower, [100]), (8, 22_000, True))

    def test_a_higher_answer_is_shown_at_once(self) -> None:
        higher = NS(steps=9, score=30_000, step_totals=(100, 420, 30_000))
        self.assertEqual(self._refine(higher, [100]), (9, 30_000, True))


if __name__ == "__main__":
    unittest.main()

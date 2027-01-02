"""撃った連鎖の点数を知らせる部品(chain_watch.py)のテスト。

ゲームの画面はリポジトリに入れないので、ぷよ・ネクスト枠・点数欄を同じ位置に描いた画面で確かめる。
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation as isolation  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6 import QtCore, QtWidgets  # noqa: E402

from tests.puyo.test_score_reader import _reader, _strip  # noqa: E402
from tests.puyo.test_tracker import grid  # noqa: E402
from uedock.capture.game_window import GameWindow  # noqa: E402
from uedock.games.puyo import chain_fire, chain_watch, cv_threads  # noqa: E402
from uedock.games.puyo.capture.window_detect import REFERENCE_LAYOUT  # noqa: E402
from uedock.games.puyo.chain_watch import ChainWatch, SideWatch  # noqa: E402
from uedock.games.puyo.engine.chain_sim import ChainResult, pop_step, simulate_chain  # noqa: E402
from uedock.games.puyo.engine.tracker import PlayerTracker, Snapshot, poppable_cells  # noqa: E402
from uedock.games.puyo.vision.score_reader import ScoreReading  # noqa: E402

W, H = 1920, 1080
WINDOW = GameWindow(0, "PuyoPuyoTetris2", 0, 0, W, H)
HUES = {"red": 176, "yellow": 25, "green": 52, "blue": 110, "purple": 139}
FPS = 30
R, G, Y, P = "red", "green", "yellow", "purple"
PAIRS = ((G, R), (Y, P), (P, P), (Y, G))  # (子, 軸)。最初の組が連鎖を起こす
PLAYERS = {"1p": REFERENCE_LAYOUT.self_player, "2p": REFERENCE_LAYOUT.enemy_player}


def _puyo(img: np.ndarray, x0: float, y0: float, x1: float, y1: float, color: str) -> None:
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[HUES[color], 220, 220]]]), cv2.COLOR_HSV2BGR)[0, 0])
    cx, cy, rx, ry = round((x0 + x1) / 2), round((y0 + y1) / 2), round((x1 - x0) * 0.48), round((y1 - y0) * 0.48)
    cv2.ellipse(img, (cx, cy), (rx, ry), 0, 0, 360, bgr, -1)
    for dx in (-0.35, 0.35):
        cv2.circle(img, (cx + round(rx * dx), cy), max(3, round(rx * 0.24)), (255, 255, 255), -1)


def draw(img: np.ndarray, side: str, cells, nexts, score: str) -> None:
    """side の盤面・ネクスト枠・点数欄を描く。"""
    player = PLAYERS[side]
    (x0, y0), _, (x1, y1), _ = player.board_quad
    cv2.rectangle(img, (int(x0), int(y0)), (int(x1) - 1, int(y1) - 1), (45, 40, 40), -1)
    cw, ch = (x1 - x0) / 6, (y1 - y0) / 12
    for row in range(1, 13):
        for col, color in enumerate(cells[row]):
            if color in HUES:
                _puyo(img, x0 + cw * col, y0 + ch * (row - 1), x0 + cw * (col + 1), y0 + ch * row, color)
    for (x, y, w, h), pair in zip(player.next_rects, nexts):
        cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), (45, 40, 40), -1)
        for k, color in enumerate(pair):
            _puyo(img, x, y + h / 2 * k, x + w, y + h / 2 * (k + 1), color)
    strip = cv2.cvtColor(_strip(score), cv2.COLOR_GRAY2BGR)
    left, top = player.score_box()[0] + 1, player.score_box()[1]
    img[top:top + strip.shape[0], left:left + strip.shape[1]] = strip


def blank() -> np.ndarray:
    """盤面の無い画面(メニュー)。"""
    return np.full((H, W, 3), 200, np.uint8)


class Scene:
    """1つのサイドの1連鎖ぶんの画面。at: 連鎖を起こす組ぷよが着地する時刻。
    steps: 盤面の移り変わり (着地した盤面, 1段目の後, …)。scores: 段ごとの (表示, 足した後の合計)。"""

    STEP = 1.0  # 1段の長さ(秒)

    def __init__(self, side: str, at: float, base: list[str], steps: list[list[str]], scores: list[tuple[str, int]]) -> None:
        self.side, self.at, self.scores = side, at, scores
        self.base, self.steps = grid(base), [grid(s) for s in steps]

    @property
    def end(self) -> float:
        return self.at + self.STEP * len(self.scores)

    def draw(self, img: np.ndarray, t: float) -> None:
        cells, pairs, score = self.base, PAIRS[:2], "00000000"
        if self.at - 0.7 <= t < self.at:  # 連鎖を起こす組ぷよが落ちてくる
            pairs = PAIRS[1:3]
            cells = [row[:] for row in self.base]
            top = 1 + int((t - self.at + 0.7) / 0.7 * 7)
            cells[top][4], cells[top + 1][4] = PAIRS[0]
        elif t >= self.at:
            done = min(int((t - self.at) / self.STEP), len(self.scores))
            cells = [row[:] for row in self.steps[done]]
            part = (t - self.at) / self.STEP - done
            if 0.4 < part < 0.9 and int(part * 10) % 2:  # 消える前に点滅する
                for row, col in poppable_cells(cells):
                    cells[row][col] = "empty"
            pairs = PAIRS[2:4] if t >= self.end + 0.5 else PAIRS[1:3]
            if done:
                label, total = self.scores[done - 1]
                score = label if t - self.at - done * self.STEP < 0.4 else f"{total:08d}"
        draw(img, self.side, cells, pairs, score)


def one(at: float) -> Scene:
    """1P: 2連鎖 360点。"""
    return Scene("1p", at, ["YRRR.B", ".YYY.B"], [["YRRRRB", ".YYYGB"], ["YYYYGB", ".....B"], ["....GB", ".....B"]],
                 [("  40x  1", 40), ("  40x  8", 360)])


def two(at: float) -> Scene:
    """2P: 1連鎖 100点(5個消し)。"""
    return Scene("2p", at, ["RRRR.B", "GYBG.."], [["RRRRRB", "GYBGG."], ["GYBGGB"]], [("  50x  2", 100)])


TOWER = "YGBGBGBGBPPP"  # 12段目まで埋まった1列目(下から)。この上の13段目に、画面に見えない紫がある


def hidden(at: float) -> Scene:
    """1P: 3連鎖 1,000点。3連鎖目は、見えない13段目の紫が落ちてきて消える(見える所だけなら 2連鎖 360点)。"""
    def board(tower: str, *rows: str) -> list[str]:
        rows += (".....",) * (len(tower) - len(rows))
        return [a + b for a, b in zip(tower, rows)]

    return Scene("1p", at, board(TOWER, "RRR.B", "YYY.B"),
                 [board(TOWER, "RRRRB", "YYYGB"), board(TOWER, "YYYGB", "....B"), board(TOWER[1:] + "P", "...GB", "....B"),
                  board(TOWER[1:9], "...GB", "....B")],
                 [("  40x  1", 40), ("  40x  8", 360), ("  40x 16", 1000)])


class ToldValueTest(unittest.TestCase):
    """知らせる値の決め方(SideWatch.tell)。追跡と点数欄の状態を直接作り、実機で何度も変わった時の並びを確かめる(2026-12-31)。"""

    def setUp(self) -> None:
        self.w = SideWatch("1p", _reader(), lambda _text: None)
        self.w.begin(0.0)
        self.me = self.w.trackers["self"] = PlayerTracker()  # 簡略な再現を直接入れるので、Python 版の追跡を使う
        self.w._scores["self"].total = 1000
        self.told: list = []

    def replay(self, steps: int, score: int, *totals: int, settled: bool = True) -> None:
        """追跡の再現。totals: 最後より前の段の合計。settled: 13段目の推測によって変わらない。"""
        self.me.chain_expected = ChainResult(steps, score, 0, [], step_totals=(*totals, score))
        self.w._replay_settled = lambda _me: settled

    def start(self) -> None:
        self.me.chain_active = True
        self.w._on_self_chain_start()
        self.tick()

    def tick(self) -> None:
        self.w._now += 0.1
        self.w._drop_shown_fire("self", self.w._now)
        self.w.tell()
        self.told += self.w.take_news()

    def total(self, *totals: int) -> None:
        """ゲームの点数(連鎖の始まりから)が増えた。"""
        counted = self.w._scores["self"].chain
        for value in totals:
            counted.totals.append(value)
            counted.score_steps += 1
            counted.now = counted.base + value
        self.w._show_chain_score("self", counted, final=False)
        self.tick()

    def shown(self, steps: int, score: int) -> None:
        self.w._self_fire = (steps, score, True)
        self.tick()

    def finish(self, steps: int, score: int) -> None:
        """連鎖が終わり、次の組ぷよが出て、ゲームの点数で確定した。"""
        self.me.chain_active, self.me.chain_steps, self.me.chain_score = False, steps, score
        self.w._on_self_chain_end(self.me)
        self.tick()
        self.w._close_chain_score("self", "試験")
        self.tick()

    def test_a_guess_of_the_hidden_row_is_not_told(self) -> None:
        """1P の 14連鎖: 2 → 3 → 4 → 14 → 8 → 14連鎖と知らせていた。"""
        self.replay(2, 360, 40, settled=False)
        self.start()
        self.total(40, 360, 1260)
        self.total(2960)
        self.assertTrue(self.w._scores["self"].chain.live)
        self.w._scores["self"].chain.live = False
        self.replay(14, 89320, 40, 360, 1260, 2960, 6980, settled=False)
        self.shown(14, 89320)
        self.total(6980, 10820, 17320, 25420)
        self.assertEqual(self.told, [(0, 0, True)])
        self.w._scores["self"].chain.live = False
        self.replay(14, 90700, 40, 360, 1260, 2960, 6980, 10820, 17320, 25420, 33100, 42060, 52300, 63820, 76620)
        self.shown(14, 90700)
        self.total(33100, 42060, 52300, 63820, 76620, 90700)
        self.finish(14, 90700)
        self.assertEqual(self.told, [(0, 0, True), (14, 90700, True), (14, 90700, False)])

    def test_missed_score_readings_do_not_change_the_steps(self) -> None:
        self.replay(3, 1000, 40, 360)
        self.start()
        self.total(40)
        self.total(1000)
        self.finish(3, 1000)
        self.assertEqual(self.told, [(3, 1000, True), (3, 1000, False)])

    def test_a_wrong_value_is_withdrawn_once(self) -> None:
        """2P の 5連鎖: 11連鎖 63,240点 → 63,090点 → 5連鎖と知らせ、逆算と食い違った後も4秒間 11連鎖のままだった。"""
        self.replay(11, 63240, 40, 360)
        self.start()
        self.replay(11, 63090, 40, 360, 1500)
        self.shown(11, 63090)
        self.assertEqual(self.told, [(11, 63240, True), (0, 0, True)])
        self.replay(5, 11510, 40, 360, 1500, 5300)
        self.tick()  # 出している値は 11連鎖のまま、追跡の答えだけが変わった
        self.shown(5, 11510)
        self.total(40, 360, 1500, 5300, 11510)
        self.finish(5, 11510)
        self.assertEqual(self.told, [(11, 63240, True), (0, 0, True), (5, 11510, False)])

    def test_the_answer_of_the_tracker_withdraws_a_kept_value(self) -> None:
        """chain_fire.py が前の再現を出し続けていても、追跡の答えと食い違ったら取り下げる。"""
        self.replay(11, 63090, 40, 360)
        self.start()
        self.replay(5, 11510, 40, 360)
        self.tick()
        self.assertEqual(self.told, [(11, 63090, True), (0, 0, True)])

    def test_the_game_score_withdraws_a_value(self) -> None:
        self.replay(1, 40)
        self.start()
        self.total(40, 360)
        self.assertEqual(self.told, [(1, 40, True), (0, 0, True)])

    def test_a_confirmed_score_does_not_go_back_to_zero(self) -> None:
        """確定した後の、点数の分からない連鎖: (1, 40, False) → (1, 0, True) → (1, 0, False) と知らせていた。"""
        self.replay(1, 40)
        self.start()
        self.total(40)
        self.finish(1, 40)
        first = [(1, 40, True), (1, 40, False)]
        self.assertEqual(self.told, first)
        self.me.chain_expected = None
        self.start()
        self.shown(1, 0)
        self.finish(1, 0)
        self.assertEqual(self.told, first)
        for _ in range(30):
            self.tick()
        self.assertEqual(self.told, [*first, None])

    def test_boards_cleared_at_the_end_of_a_match_are_not_a_chain(self) -> None:
        self.start()
        self.shown(1, 0)
        self.finish(1, 0)
        for _ in range(30):
            self.tick()
        self.assertEqual(self.told, [])

    def test_a_chain_without_a_replay_is_told_by_the_game_score(self) -> None:
        self.start()
        self.assertEqual(self.told, [])
        self.total(40)
        self.total(360)
        self.finish(2, 0)
        self.assertEqual(self.told, [(0, 0, True), (2, 360, False)])

    def test_a_result_is_told_before_the_next_chain(self) -> None:
        """確定と同じ回に次の連鎖が始まっても、前の連鎖の結果を飛ばさない。"""
        self.replay(1, 40)
        self.start()
        self.total(40)
        self.w._show_chain_score("self", self.w._scores["self"].take(), final=True)
        self.replay(2, 360, 40)
        self.start()
        self.assertEqual(self.told, [(1, 40, True), (1, 40, False), (2, 360, True)])

    def test_a_value_that_fits_the_game_is_not_computed_again(self) -> None:
        """知らせた値がゲームの点数と合っていれば、途中の盤面で決め直さない(2026-12-31: 12連鎖 73,280点 → 85,040点)。"""
        self.replay(3, 1000, 40, 360)
        self.start()
        calls: list = []
        self.me.refine_chain = lambda totals: calls.append(list(totals)) or False
        self.w._refine_chain("self")
        self.w._scores["self"].chain.totals.append(40)
        self.w._refine_chain("self")
        self.assertEqual(calls, [])
        self.w._scores["self"].chain.totals.append(500)  # 合わなくなった
        self.w._refine_chain("self")
        self.assertEqual(calls, [[40, 500]])

    def test_the_all_clear_bonus_does_not_withdraw_a_value(self) -> None:
        """全消しの2,100点が最後の段と一緒に入っても、連鎖中とだけの知らせに戻さない。"""
        self.replay(1, 40)
        self.start()
        self.total(2140)
        self.finish(1, 40)
        self.assertEqual(self.told, [(1, 40, True), (1, 2140, False)])

    def test_points_of_the_down_key_are_not_a_chain(self) -> None:
        """盤面の読み違いを連鎖と数えた時、下キーの10点を連鎖の点数にしない。"""
        self.start()
        self.w._self_fire = (1, 0, True)
        self.total(10)
        self.finish(1, 0)
        self.assertEqual(self.told, [])

    def boards_logged(self, replayed: int, final: int, *totals: int) -> list[str]:
        """始めの再現が replayed 点、ゲームが final 点の1連鎖で、記録した盤面。"""
        lines: list[str] = []
        self.w._write = lines.append
        before, seen = grid(["RRR..."]), grid(["RRRR.."])
        self.w._settled_before = before
        self.w._recent.extend([(1.0, before), (1.03, seen), (1.07, seen)])
        self.me.chain_before = seen
        self.replay(1, replayed)
        self.start()
        for value in totals:
            self.total(value)
        self.finish(1, final)
        return [x for x in lines if "盤面の記録" in x]

    def test_boards_are_logged_when_the_score_was_wrong(self) -> None:
        """点数が外れた連鎖は、読んだ盤面を1回だけ記録する(2026-12-31: 1連鎖 100点が 40点だった理由が、記録から分からなかった)。"""
        logged = self.boards_logged(100, 40, 40)
        self.assertEqual(len(logged), 1)
        self.assertIn("再現に使った盤面", logged[0])
        self.assertEqual(logged[0].count("に読んだ盤面"), 2)  # 同じ盤面は1回
        self.assertEqual(logged[0].splitlines()[-1].split(), ["RRR...", "RRR...", "RRRR..", "RRRR.."])

    def test_boards_are_not_logged_when_the_score_was_right(self) -> None:
        self.assertEqual(self.boards_logged(40, 40, 40), [])

    def test_boards_are_not_logged_for_the_all_clear_bonus(self) -> None:
        self.assertEqual(self.boards_logged(40, 40, 2140), [])

    def test_hands_in_the_hidden_row_are_logged_with_the_boards(self) -> None:
        lines: list[str] = []
        self.w._hands = {4: {(11, 0): "red", (12, 0): "red"}, 7: {(0, 0): "purple", (1, 0): "purple"}}
        self.boards_logged(100, 40, 40)
        self.w._write = lines.append
        self.w._fired = (0, [("盤面", grid(["RRR..."]))])
        self.w._log_boards("試験")
        self.assertIn("13段目に置いたと教わった手: 手番7 13段目1列目 P、12段目1列目 P", lines[-1])
        self.assertNotIn("手番4", lines[-1])

    def test_a_changed_hand_in_the_hidden_row_is_logged(self) -> None:
        lines: list[str] = []
        self.w._write = lines.append
        for col in (0, 0, 1):  # 同じ手をもう一度教わっても、記録しない
            self.w.learn(33, chain_watch.read_placement([(col, 11, "P"), (col, 12, "P")]))
        self.assertEqual(len(lines), 1)
        self.assertIn("教わった手33 が変わった", lines[0])

    def read_totals(self, *totals: int) -> None:
        """点数欄に合計が出た(同じ値を2回続けて読む)。"""
        for value in totals:
            self.w._score_reader = SimpleNamespace(read=lambda *_a, v=value: ScoreReading(total=v))
            for _ in range(2 * chain_fire.SCORE_READ_EVERY):
                self.w._update_score(self.w._now, None, {"self": SimpleNamespace(geometry=lambda: None)}, (0, 0))
            self.tick()

    LATE = (40, 540, 1180, 2460, 5020, 10960, 16080, 30660, 38340, 49640, 62540)

    def test_first_step_counted_before_the_chain_was_found(self) -> None:
        """1段目が消えた後に連鎖に気づいた(2027-01-01: 正しい 12連鎖 74,060点を取り消し、11連鎖 74,020点と知らせた)。"""
        self.read_totals(1000, 1044)  # 下キーの4点と、1段目の40点
        self.replay(12, 74060, *self.LATE)
        self.start()
        self.read_totals(*(1004 + v for v in (*self.LATE[1:], 74060)))
        self.finish(12, 74060)
        self.assertEqual(self.told, [(12, 74060, True), (12, 74060, False)])

    def test_first_step_is_not_added_without_seeing_it(self) -> None:
        """始まる前に1段目の点が入ったのを見ていなければ、再現が外れたとする。"""
        self.read_totals(1000, 1004)
        self.replay(12, 74060, *self.LATE)
        self.start()
        self.read_totals(1504, 2144)
        self.assertEqual(self.told, [(12, 74060, True), (0, 0, True)])
        self.assertEqual(self.w._scores["self"].chain.totals, [500, 1140])

    def test_first_step_is_not_added_to_a_different_chain(self) -> None:
        self.read_totals(1000, 1044)
        self.replay(12, 74060, *self.LATE)
        self.start()
        self.read_totals(1044 + 320)
        self.assertEqual(self.w._scores["self"].chain.totals, [320])
        self.assertEqual(self.told[-1], (0, 0, True))

    def test_a_chain_that_stopped_is_finished(self) -> None:
        """試合の決着と重なり、次の組ぷよが出ない連鎖(2026-12-31: 1連鎖 40点を約16秒、連鎖中と知らせ続けた)。"""
        self.replay(1, 40)
        self.start()
        self.total(40)
        for _ in range(35):
            self.tick()
        self.assertEqual(self.told, [(1, 40, True)])  # まだ動くかもしれない
        for _ in range(10):
            self.tick()
        self.assertEqual(self.told, [(1, 40, True), (1, 40, False)])
        for _ in range(20):
            self.tick()
        self.assertEqual(self.told, [(1, 40, True), (1, 40, False), None])
        self.finish(1, 40)  # 後から追跡が終わりを見つけても、もう一度は知らせない
        for _ in range(25):
            self.tick()
        self.assertEqual(self.told, [(1, 40, True), (1, 40, False), None])
        self.told.clear()
        self.replay(2, 360, 40)  # 次の連鎖は、いつもどおり知らせる
        self.start()
        self.assertEqual(self.told, [(2, 360, True)])

    def test_a_chain_with_steps_left_is_not_finished(self) -> None:
        """点数欄を読めない間は、途中の点数で終わりにしない。"""
        self.replay(3, 1000, 40, 360)
        self.start()
        self.total(40)
        for _ in range(60):
            self.tick()
        self.assertEqual(self.told, [(3, 1000, True)])

    def test_the_rest_of_a_confirmed_chain_does_not_replace_the_result(self) -> None:
        """追跡が最後の段だけを別の連鎖と見ていても、確定した結果を消さない(2026-12-31: 16連鎖 128,700点 → 1連鎖 40点)。"""
        self.start()
        self.total(40)
        self.total(360)
        self.w._close_chain_score("self", "次の組ぷよが出た")  # 追跡はまだ連鎖中
        self.tick()
        self.me.chain_active, self.me.chain_steps, self.me.chain_score = False, 1, 40
        self.w._on_self_chain_end(self.me)
        for _ in range(30):
            self.tick()
        self.assertEqual(self.told, [(0, 0, True), (2, 360, False), None])

    def test_a_lost_board_is_not_a_result(self) -> None:
        """負けて盤面が消えたのを、連鎖の結果にしない(2026-12-31: 3連鎖・点数なしと知らせた)。"""
        self.start()
        self.shown(2, 0)
        self.me.chain_dropped = 55
        self.w._on_game_over(self.w._now, "self", self.me)
        self.me.chain_active, self.me.chain_steps, self.me.chain_score = False, 3, 0
        self.w._on_self_chain_end(self.me)
        self.tick()
        self.assertEqual(self.told, [])

    def test_steps_without_a_score_are_a_chain_only_when_the_score_is_not_read(self) -> None:
        """決着の演出で盤面が隠れ、2段進んだように見えた(2026-12-31: 決着の後の約5秒、連鎖中と知らせた)。"""
        self.start()
        self.shown(2, 0)
        self.assertEqual(self.told, [])
        self.total(40)  # 本物の連鎖なら、ゲームの点数が動く
        self.assertEqual(self.told, [(0, 0, True)])

    def test_steps_are_enough_when_the_score_cannot_be_read(self) -> None:
        self.w._score_reader = None
        self.start()
        self.shown(2, 0)
        self.assertEqual(self.told, [(0, 0, True)])


class PlacedTest(unittest.TestCase):
    """置いた手を教わった時の値。画像の代わりに、読み取った盤面を直接渡す。"""

    # 置いた順。1列目を13段目まで積み、最後の手で発火する。見えない13段目の紫が3連鎖目になる
    MOVES = (((0, 0, "Y"), (0, 1, "G")), ((0, 2, "B"), (0, 3, "G")), ((0, 4, "B"), (0, 5, "G")), ((0, 6, "B"), (0, 7, "G")),
             ((0, 8, "B"), (0, 9, "P")), ((0, 10, "P"), (0, 11, "P")), ((1, 0, "R"), (0, 12, "P")), ((2, 0, "R"), (1, 1, "Y")),
             ((3, 0, "R"), (2, 1, "Y")), ((5, 0, "B"), (3, 1, "Y")), ((4, 0, "R"), (4, 1, "G")))
    AFTER = (("B", "Y"), ("G", "Y"), ("B", "G"))

    # 2026-12-31 の実機の 14連鎖 121,070点。手番34 で5列目の13段目に青が入る。それを忘れると 117,470点になる
    BIG = ("40Y50Y 51Y52G 53Y54P 00G01P 41G42G 10G20Y 21Y11Y 02P03Y 04B05Y 12P13Y 06Y07Y 30G31P 08B09Y 55G56G 14B15P 16B17B 22G23Y "
           "24B25P 18Y0AP 32B33G 26P27B 57B43P 0BY0CG 34Y35G 58Y59Y 44Y45P 28P36G 29B19Y 37Y38P 46B47G 48B39P 49Y5AB 4AG5BG 5CG "
           "4BG4CB 2AG1AB 1BP1CP 3AG3BP")

    TOLD = [(14, 121070, True), (14, 121070, False)]

    @staticmethod
    def moves(text: str) -> list:
        """「列・段(16進)・色」を並べた手。"""
        return [[(int(m[i]), int(m[i + 1], 16), m[i + 2]) for i in range(0, len(m), 3)] for m in text.split()]

    def play(self, taught, matches: int = 1, moves=MOVES, expected=(3, 1000), spoil=None,
             lost: bool = False, taught_as=None, boards=(), logs=None) -> list:  # noqa: ANN001
        """moves の対局を matches 回続けて流し、最後の対局の連鎖中に知らせた値を返す。taught: 教える手番。
        lost: 発火の時に試合が決着し、盤面が消える。taught_as: 実際と違う所を教える手(手番 → マス)。
        spoil(手番, 点滅で消えて見える時か, 盤面): 読み取った盤面を、演出で読み違えたように変える。
        boards: 組ぷよが出た時の盤面を教える手番。logs: 記録を足すリスト。"""
        screen = SimpleNamespace(cells=grid([]), nexts=(), score=ScoreReading(total=0))
        w = SideWatch("1p", SimpleNamespace(read=lambda *_a: screen.score), (logs if logs is not None else []).append)
        w.begin(0.0)
        player = SimpleNamespace(geometry=lambda: None, next_rects=(0, 1))
        colors = chain_watch.COLOR_LETTERS
        # 1マスだけの手は、もう1個が14段目で消えた手(色は青とする)
        pairs = [(colors[m[1][2]] if len(m) > 1 else "blue", colors[m[0][2]]) for m in moves] + [(colors[a], colors[b]) for a, b in self.AFTER]
        t, told = 0.0, []

        def show(cells, seconds: float, turn: int, falling=None) -> None:  # noqa: ANN001
            nonlocal t
            screen.cells = [["empty"] * 6] + [row[:] for row in cells[1:]]  # 13段目は見えない
            if falling:
                screen.cells[1][2] = falling
            screen.nexts = pairs[turn + 1], pairs[turn + 2]
            for _ in range(round(seconds * FPS)):
                w.read(t, None, player, (0, 0))
                told.extend(w.take_news())
                t += 1 / FPS

        def reading(*_a, **_k) -> SimpleNamespace:
            cells = [row[:] for row in screen.cells]
            if spoil is not None:
                spoil(turn, popping, cells)
            return SimpleNamespace(cells=cells, pending_garbage=0, eyeless_cells=frozenset(), banner_score=0.0)

        turn, popping = -1, False
        with patch.object(chain_watch, "read_board", reading), \
                patch.object(chain_watch, "read_next", lambda _f, rect, _o: screen.nexts[rect]):
            for _match in range(matches):
                board = grid([])
                screen.score = ScoreReading(total=0)
                turn = -1
                show(board, 1.6, -1)  # 盤面が1秒空なら、新しい試合とみなす
                told.clear()
                for turn, cells in enumerate(moves):
                    if turn in boards:
                        w.learn_board(turn, chain_watch.read_columns(self.columns(board)))
                    show(board, 0.1, turn, pairs[turn][1])
                    if turn in taught:
                        w.learn(turn, chain_watch.read_placement((taught_as or {}).get(turn, cells)))
                    show(board, 0.4, turn, pairs[turn][1])
                    for x, y, color in cells:
                        board[12 - y][x] = colors[color]
                    show(board, 0.3, turn)
                total, k = 0, 0
                if lost:
                    show(grid([]), 1.6, turn)
                    return told
                while (step := pop_step(board, k)) is not None:
                    popped = [row[:] for row in board]
                    for r, c in poppable_cells(board):
                        popped[r][c] = "empty"
                    popping = k == 0
                    show(popped, 0.1, turn)
                    show(board, 0.1, turn)
                    screen.score = ScoreReading(step=(40, 1))
                    show(popped, 0.4, turn)
                    popping = False
                    board, k, total = step[0], k + 1, total + step[1]
                    screen.score = ScoreReading(total=total)
                    show(board, 0.4, turn)
        self.assertEqual((k, total), expected)
        return told

    @staticmethod
    def columns(board: list) -> list[str]:
        """board に渡す形(列ごとに、下から)。"""
        return ["".join(chain_watch.BOARD_LETTERS[board[r][c]] for r in range(12, -1, -1) if board[r][c] != "empty") for c in range(6)]

    def test_a_taught_board_needs_no_earlier_hands(self) -> None:
        """盤面を教われば、最後の手だけで、見えない13段目も始めから数えられる。"""
        last = len(self.MOVES) - 1
        self.assertNotEqual(self.play([last])[0], (3, 1000, True))
        self.assertEqual(self.play([last], boards=[last]), [(3, 1000, True)])

    def test_a_taught_board_is_used_when_the_screen_is_misread(self) -> None:
        """連鎖に使うぷよが読めないままで、前の手を教わっていなくても、始めから正しい値を知らせる。"""
        def spoil(turn: int, _popping: bool, cells: list) -> None:
            if turn >= 30:
                for r, c in ((11, 3), (10, 3), (9, 4), (8, 5)):
                    cells[r][c] = "empty"

        moves = self.moves(self.BIG)
        last = [len(moves) - 1]
        self.assertNotEqual(self.play(last, moves=moves, expected=(14, 121070), spoil=spoil), self.TOLD)
        self.assertEqual(self.play(last, moves=moves, expected=(14, 121070), spoil=spoil, boards=last), self.TOLD)

    def test_a_taught_board_is_used_in_the_next_match_too(self) -> None:
        turns = range(len(self.MOVES))
        self.assertEqual(self.play(turns, matches=2, boards=turns), [(3, 1000, True)])

    def test_a_taught_board_is_not_used_for_a_hand_put_elsewhere(self) -> None:
        """教わった所と違う所に落ちた: 教わった盤面を使わず、見えた盤面から数える。"""
        moves = list(self.MOVES)
        moves[6], moves[10] = ((1, 0, "R"), (5, 0, "B")), ((4, 0, "R"), (5, 2, "G"))
        moves[9] = ((5, 1, "B"), (3, 1, "Y"))
        # 本当は (4, 0) の赤で 2連鎖。6列目の上に縦に置いたと教わった手なら、連鎖しない
        logs: list[str] = []
        turns = range(len(moves))
        told = self.play(turns, moves=moves, expected=(2, 360), boards=turns, logs=logs, taught_as={10: ((5, 2, "R"), (5, 3, "G"))})
        self.assertEqual(told[-1], (2, 360, False))
        self.assertTrue([x for x in logs if "教わった盤面は使わない" in x])

    def test_a_board_cleared_by_the_end_of_a_match_is_not_a_chain_with_a_taught_board(self) -> None:
        turns = range(len(self.MOVES))
        self.assertEqual(self.play(turns, boards=turns, lost=True), self.play(turns, lost=True))

    def test_hands_put_elsewhere_are_found(self) -> None:
        start = chain_watch.read_columns(["RRR", "", "", "", "", ""])
        after = [row[:] for row in start]
        after[9][0], after[8][0] = R, G  # 1列目に縦に置いたと教わった
        elsewhere = [row[:] for row in start]
        elsewhere[12][1], elsewhere[11][1] = R, G
        for seen, used in ((after, True), (elsewhere, False)):
            w = SideWatch("1p", _reader(), lambda _text: None)
            w.begin(0.0)
            me = w.trackers["self"]
            me.current_pair, me.chain_before, me.chain_expected = (G, R), seen, None
            self.assertEqual(w._start_from_taught(me, after, start), used)

    def test_a_taught_hidden_puyo_is_counted_from_the_start(self) -> None:
        self.assertEqual(self.play(range(len(self.MOVES)))[0], (3, 1000, True))

    def test_a_hidden_puyo_is_kept_when_the_board_is_misread(self) -> None:
        """13段目に入れた手の相方が、演出で読めないままでも、13段目を忘れない(2026-12-31: 14連鎖 121,070点を 117,470点と出した)。"""
        def spoil(turn: int, _popping: bool, cells: list) -> None:
            if turn >= 34:
                cells[1][4] = "empty"

        moves = self.moves(self.BIG)
        self.assertEqual(self.play(range(len(moves)), moves=moves, expected=(14, 121070), spoil=spoil), self.TOLD)

    def test_a_same_color_pair_taught_one_row_too_high(self) -> None:
        """紫・紫が 11・12段目に入ったのに 12・13段目と教わった(2027-01-01: 12連鎖 82,740点を 84,940点と知らせた)。"""
        moves = list(self.MOVES)
        moves[6], moves[9] = ((1, 0, "R"), (5, 0, "B")), ((5, 1, "B"), (3, 1, "Y"))
        high = {5: ((0, 11, "P"), (0, 12, "P"))}
        told = self.play(range(len(moves)), moves=moves, expected=(2, 360), taught_as=high)
        self.assertEqual(told, [(2, 360, True), (2, 360, False)])

    def lowered(self, board: list[str], cells: list, pair: tuple) -> dict:
        """board で、手番45 の cells を教わった時の、直した後の置き場所。"""
        letters = {v: k for k, v in chain_watch.BOARD_LETTERS.items()}
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        me.turn, me.settling, me.current_pair = 45, False, pair
        me.settled = [[letters[c] for c in row] for row in board]
        w._model = None
        w.learn(45, chain_watch.read_placement(cells))
        w._lower_floating(me)
        return w._placements[45]

    # 2027-01-01 の実機。赤は 11段目に着地し、黄はその上に残った(12連鎖 67,070点を 13連鎖 83,160点と知らせた)
    GAP = ["......", ".R...B", "BYB.RY", "GRBRGY", "BGYRRG", "YGBYYG", "RBBYRG", "RGRRBB", "GGBGRB", "RRRGBY", "YYGYGG", "YBBGYY", "BGGRBB"]

    def test_a_puyo_taught_to_vanish_stays_when_the_hand_is_lowered(self) -> None:
        self.assertEqual(self.lowered(self.GAP, [(3, 12, "R")], ("yellow", "red")), {(2, 3): "red", (1, 3): "yellow"})

    def test_the_other_puyo_is_not_guessed_beside_a_full_column(self) -> None:
        """隣の13段目が埋まっていれば、もう1個は隣の上で消えたのかもしれない。"""
        board = ["..B...", ".RB..B", *self.GAP[2:]]
        self.assertEqual(self.lowered(board, [(3, 12, "R")], ("yellow", "red")), {(2, 3): "red"})

    # 1列目の13段目に緑を置いたと教わったが、2列目で止まっていた(2026-12-31: 正しくは 12連鎖 74,540点)
    STOPPED = "G#.### YBB#Y# YYYYPY PP#BPB YBBYYB PPBPYG PBPGGB YGGYGP YBPGPP YGGPBY PGBPYB PPBPYB GGBGGB"
    # 6列目の13段目に黄を置いたと教わり、そのとおりだった(2027-01-01: 16連鎖 127,260点を22秒間隠した)
    RIGHT = "P...BY B...PY YRRRYB RYYBRY PYBBYR PYPRYR BRPRBP RRYYRP BYPRBY BRBBYP BRYYPR PPRPBY YYRBBR"

    def slip_watch(self, rows: str, full: dict, cells: list) -> SideWatch:
        """rows の盤面で発火した連鎖。cells: 13段目だけに置いた手。full: 12段目まで埋まった列 → その手番。"""
        letters = {v: k for k, v in chain_watch.BOARD_LETTERS.items()}
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        w._scores["self"].total = 0
        me.chain_active = True
        me.chain_before = [[letters[c] for c in row] for row in rows.split()]
        me.chain_expected = simulate_chain(me.chain_before)
        w._known_columns = lambda _me: frozenset(range(6))
        w._on_self_chain_start()
        w._hands, w._full_from = {33: chain_watch.read_placement(cells)}, full
        return w

    def tell(self, w: SideWatch, *totals: int) -> list:
        w._scores["self"].chain.totals.extend(totals)
        w._refine_chain("self")
        w.tell()
        return w.take_news()

    def after_steps(self, board: list, *steps: int) -> list:
        """board からの連鎖の、steps 段目の後の盤面。"""
        out, k = [], 0
        while (step := pop_step(board, k)) is not None:
            board, k = step[0], k + 1
            if k in steps:
                out.append([["empty"] * 6] + [row[:] for row in board[1:]])
        return out

    # 2027-01-01 の 5連鎖 4,840点。確定盤面は3個読めていない。次は、1段目(黄)が消えた後に見えた盤面
    UNREAD = ".....# .....# .....P ...P.P ...#PB ..YYPY ..#YBB ..BG## ..BB## ##GGGY ###### ####BP ####BB"
    SECOND = "...... .....# ....PP ....#P ....PB ...YPY ..BPBB ..BG## ..BB## ##GGGY ###### ####BP ####BB"

    # その組ぷよが出た時の、正しい盤面と、置いた手
    JOIN_START = "...... .....# ...YPP ...P#P ...#PB ..YYPY ..#YBB ..BG## ..BB## ##GGGY ###### ####BP ####BB"
    JOIN_HAND = ((2, 8, "Y"), (2, 9, "B"))

    def join(self, missed_total: bool = False, known: bool = True, taught: bool = False) -> tuple[list, list[str]]:
        """1段目に気づかず、2段目の点滅で見つけた連鎖を最後まで流す。返り値は (知らせた値, 記録)。
        taught: 発火直前の盤面を教わっている。missed_total: 1段目の合計を読めなかった。known: 置いた手を全部教わっていて、13段目の中身が分かる。"""
        letters = {v: k for k, v in chain_watch.BOARD_LETTERS.items()}
        board, second = ([[letters[c] for c in row] for row in rows.split()] for rows in (self.UNREAD, self.SECOND))
        logs: list[str] = []
        screen = SimpleNamespace(cells=board, score=ScoreReading(total=3000))
        w = SideWatch("1p", SimpleNamespace(read=lambda *_a: screen.score), logs.append)
        w.begin(0.0)
        w._known_columns = lambda _me: frozenset(range(6) if known else ())
        me = w.trackers["self"]
        me.settled, me._settled_count, me.turn, me.last_take_in_reason = board, 48, 19, "stable"
        me.current_pair, me.next1, me.next2 = (Y, "blue"), ("blue", Y), (G, P)
        if taught:
            w.learn_board(19, [[letters[c] for c in row] for row in self.JOIN_START.split()])
            w.learn(19, chain_watch.read_placement(self.JOIN_HAND))
        player = SimpleNamespace(geometry=lambda: None, next_rects=(0, 1))
        told, t = [], 0.0

        def show(cells: list, seconds: float, score: ScoreReading) -> None:
            nonlocal t
            screen.cells, screen.score = [["empty"] * 6] + [row[:] for row in cells[1:]], score
            for _ in range(round(seconds * FPS)):
                w.read(t, None, player, (0, 0))
                told.extend(w.take_news())
                t += 1 / FPS

        def reading(*_a, **_k) -> SimpleNamespace:
            return SimpleNamespace(cells=screen.cells, pending_garbage=0, eyeless_cells=frozenset(), banner_score=0.0)

        with patch.object(chain_watch, "read_board", reading), \
                patch.object(chain_watch, "read_next", lambda _f, rect, _o: (me.next1, me.next2)[rect]):
            show(board, 0.3, ScoreReading(total=3000))
            show(board, 0.4, ScoreReading(step=(40, 1)))
            total, cells, k = 3040, second, 1
            if missed_total:
                show(second, 0.3, ScoreReading(step=(40, 1)))
            else:
                show(second, 0.3, ScoreReading(total=total))
            while (step := pop_step(cells, k)) is not None:
                popped = [row[:] for row in cells]
                for r, c in poppable_cells(cells):
                    popped[r][c] = "empty"
                show(cells, 0.2, ScoreReading(step=(40, 4 << k)))
                show(popped, 0.5, ScoreReading(step=(40, 4 << k)))
                cells, k, total = step[0], k + 1, total + step[1]
                show(cells, 0.4, ScoreReading(total=total))
        self.assertEqual((k, total), (5, 7840))
        return told, logs

    def test_a_chain_found_at_the_second_step_counts_the_first(self) -> None:
        told, logs = self.join()
        self.assertEqual(told, [(5, 4840, True), (5, 4840, False)], "\n".join(logs))

    def test_a_chain_found_late_is_replayed_from_the_taught_board(self) -> None:
        """1段目の合計を読めず、画面だけでは 4連鎖 2,280点になる時も、教わった盤面から 5連鎖と数える。"""
        for missed in (False, True):
            told, logs = self.join(missed_total=missed, known=False, taught=True)
            self.assertEqual(told, [(5, 4840, True), (5, 4840, False)], "\n".join(logs))

    def test_a_joined_chain_is_not_computed_again(self) -> None:
        """13段目が分からず、始めは知らせない時も、逆算で 4連鎖 2,280点に戻さない。"""
        told, logs = self.join(known=False)
        self.assertEqual(told, [(0, 0, True), (5, 4840, True), (5, 4840, False)])
        self.assertFalse([x for x in logs if "逆算" in x])

    def test_steps_are_not_added_before_their_total_is_seen(self) -> None:
        """合計をまだ読んでいない段は足さない(1段目の点滅を見つけた、ふつうの連鎖と区別できない)。"""
        told, logs = self.join(missed_total=True)
        self.assertEqual(told[0], (4, 2280, True), "\n".join(logs))

    def test_a_hand_only_in_the_hidden_row_is_told_from_the_start(self) -> None:
        w = self.slip_watch(self.RIGHT, {4: 33, 5: 33}, [(5, 12, "Y")])
        self.assertEqual(len(w._slipped_boards(w.trackers["self"].chain_before)), 1)
        self.assertEqual(self.tell(w), [(16, 127260, True)])
        before = w.trackers["self"].chain_before
        w.trackers["self"].chain_seen = self.after_steps(before, 1, 2, 7, 9)
        totals = simulate_chain(before).step_totals
        for total in totals:
            self.assertEqual(self.tell(w, total), [])  # 最後まで変えない

    def test_a_hand_that_stopped_on_the_way_is_corrected_by_the_score(self) -> None:
        w = self.slip_watch(self.STOPPED, {0: 33, 1: 33}, [(0, 12, "G")])
        self.assertEqual(self.tell(w), [(12, 73750, True)])
        self.assertEqual(self.tell(w, 100, 600, 1240, 2520, 5080), [])  # どちらとも合う
        self.assertEqual(self.tell(w, 8920), [(12, 74540, True)])
        self.assertEqual(self.tell(w, 74540), [])  # もう変えない

    def test_a_hand_that_stopped_on_the_way_is_corrected_by_the_board(self) -> None:
        w = self.slip_watch(self.RIGHT, {4: 33, 5: 33}, [(5, 12, "Y")])
        self.assertEqual(self.tell(w), [(16, 127260, True)])
        me = w.trackers["self"]
        w._hands[34] = chain_watch.read_placement([(4, 12, "B")])  # 後から5列目の13段目に置いた青は、黄が止まっていれば消える
        slipped, = w._slipped_boards(me.chain_before)
        self.assertEqual(slipped[0], ["purple", "empty", "empty", "empty", "yellow", "empty"])
        me.chain_seen = self.after_steps(slipped, 1, 6)
        self.assertEqual(self.tell(w), [])  # 見える所は、まだ同じ
        me.chain_seen = self.after_steps(slipped, 1, 6, 7)
        result = simulate_chain(slipped)
        self.assertEqual(self.tell(w), [(result.steps, result.score, True)])

    def test_a_hand_that_is_seen_is_not_doubted(self) -> None:
        for full, cells in (({0: 33, 1: 33}, [(0, 12, "G"), (1, 11, "B")]), ({0: 33, 1: 34}, [(0, 12, "G")])):  # 2列目に止まれば見えた
            w = self.slip_watch(self.STOPPED, full, cells)
            self.assertEqual(w._slipped_boards(w.trackers["self"].chain_before), [])

    def test_a_hidden_puyo_is_not_guessed_before_the_next_hand_is_taught(self) -> None:
        """次の手が届く前に盤面を取り込んでも、13段目を推測しない(2026-12-31: 無い青を足し、13連鎖を 8連鎖と出した)。
        手番34 は、横向きに置いて片方だけが13段目に入る。"""
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        me.turn, me.settling = 35, True
        w._used = {33, 34}
        seen: list = []
        me.update = lambda _snap: seen.append(me.placement_taught) or []
        board = SimpleNamespace(cells=grid([]), pending_garbage=0, eyeless_cells=frozenset(), banner_score=0.0)
        player = SimpleNamespace(geometry=lambda: None, next_rects=(0, 1))
        with patch.object(chain_watch, "read_board", lambda *_a, **_k: board), \
                patch.object(chain_watch, "read_next", lambda *_a: ("red", "blue")), \
                patch.object(w, "_update_score"), patch.object(w, "_check_new_game"):
            w.read(0.1, None, player, (0, 0))
            me.settling = False  # 取り込んだ後は、今の手(まだ教わっていない)を置くことになる
            w.read(0.2, None, player, (0, 0))
        self.assertEqual(seen, [True, False])

    def test_a_guessed_hidden_puyo_does_not_enter_the_taught_board(self) -> None:
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        w._hands = {n: chain_watch.read_placement([(4, n * 2, "G"), (4, n * 2 + 1, "Y")]) for n in range(6)}
        seen = w._advance(w._model, 6).cells
        seen[0][4] = "blue"
        self.assertEqual(w._merge(seen, 6).cells[0][4], "empty")
        seen[0][4] = "garbage"
        self.assertEqual(w._merge(seen, 6).cells[0][4], "garbage")

    def test_a_board_cleared_by_the_end_of_a_match_is_not_a_chain(self) -> None:
        """発火する手を置いたところで決着し、盤面が消えた(2026-12-31: 3連鎖 1,600点と知らせた)。"""
        self.assertEqual(self.play(range(len(self.MOVES)), lost=True), [])

    def test_a_chain_is_told_when_the_flash_is_not_seen(self) -> None:
        """点滅を読めず、消えた後に気づいた連鎖も、教わった手から値を出す(2026-12-31: 13連鎖の間、連鎖中とだけ知らせた)。"""
        def spoil(turn: int, popping: bool, cells: list) -> None:
            if turn == len(moves) - 1 and popping:  # 点滅の間は、消えるぷよを残し、上の方の色を読み違える
                cells[2][0] = "purple"
                for r, c in poppable_cells(placed):
                    cells[r][c] = placed[r][c]

        moves = self.moves(self.BIG)
        placed = grid([])
        for m in moves:
            for x, y, color in m:
                placed[12 - y][x] = chain_watch.COLOR_LETTERS[color]
        self.assertEqual(self.play(range(len(moves)), moves=moves, expected=(14, 121070), spoil=spoil), self.TOLD)

    def test_a_puyo_lost_in_the_flash_is_restored(self) -> None:
        """点滅の間に2つの列の上が欠けて見えても、教わった手で直す(2026-12-31: 4連鎖 3,080点を 10連鎖 44,720点と出した)。"""
        def spoil(turn: int, _popping: bool, cells: list) -> None:
            if turn >= 36:
                cells[1][1] = cells[2][5] = cells[1][5] = "empty"

        moves = self.moves(self.BIG)
        self.assertEqual(self.play(range(len(moves)), moves=moves, expected=(14, 121070), spoil=spoil), self.TOLD)

    def test_hands_are_used_in_the_next_match_too(self) -> None:
        """前の試合の最後の手番を、次の試合の始めに当てはめない(2026-12-31: 手番0 を手番40 に直し、その試合の手を使えなかった)。"""
        self.assertEqual(self.play(range(len(self.MOVES)), matches=3)[0], (3, 1000, True))

    def test_the_last_hand_of_a_match_does_not_move_the_next_one(self) -> None:
        """前の試合の最後の手と、次の試合の初手が同じ色でも、手番を進めない。試合の切り替わりの前に届いても、後に届いても。"""
        pair, cells = ("yellow", "yellow"), chain_watch.read_placement([(0, 11, "Y"), (0, 12, "Y")])
        for late in (False, True):
            with self.subTest(late=late):
                w = SideWatch("1p", _reader(), lambda _text: None)
                w.begin(0.0)
                if not late:
                    w.learn(40, cells)
                w._reset_game(10.0)
                if late:
                    w.learn(40, cells)
                me = w.trackers["self"]
                me.turn, me.current_pair, me.next1, me.next2 = 0, pair, ("blue", "red"), ("red", "red")
                w._now = 12.0
                self.assertEqual(w._same_turn(me, SimpleNamespace(t=12.0, next1=me.next1, next2=me.next2)), [])
                self.assertEqual(me.turn, 0)
                w.learn(0, chain_watch.read_placement([(0, 0, "Y"), (0, 1, "Y")]))
                w._hint(me)
                self.assertEqual(me._placement_hint, (pair, {(12, 0): "yellow", (11, 0): "yellow"}))

    def test_a_missed_end_of_a_match_is_found_by_the_taught_turn(self) -> None:
        """次の試合に気づかなくても、教わった手番が 0 に戻れば数え直す(全消しを持ったまま試合が終わった時)。"""
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        me.turn, me.current_pair, me.all_clear = 43, ("red", "red"), True
        w.learn(42, chain_watch.read_placement([(0, 0, "R"), (0, 1, "R")]))
        w.learn(0, chain_watch.read_placement([(0, 0, "Y"), (0, 1, "G")]))
        snap = Snapshot(5.0, grid([]), ("blue", "red"), ("red", "red"), 0)
        w._now = 5.0
        self.assertEqual([e.kind for e in w._same_turn(me, snap)], ["spawn"])
        me = w.trackers["self"]
        self.assertEqual((me.turn, sorted(me.current_pair), me.next1, me.all_clear), (0, ["green", "yellow"], snap.next1, False))
        w._hint(me)
        self.assertIsNotNone(me._placement_hint)
        self.assertEqual(w._same_turn(me, snap), [])

    def test_a_missing_hand_leaves_the_value_open(self) -> None:
        """13段目に置いた手や、発火した手を教わっていなければ、分かるまで数字を出さない。"""
        for missing in (6, 10):
            with self.subTest(missing):
                self.assertEqual(self.play(set(range(len(self.MOVES))) - {missing})[0], (0, 0, True))
        self.assertEqual(self.play(())[0], (0, 0, True))

    def test_a_hand_of_other_colors_is_not_used(self) -> None:
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        me.turn, me.current_pair = 0, ("red", "green")
        w.learn(0, chain_watch.read_placement([(0, 0, "B"), (0, 1, "G")]))
        w._hint(me)
        self.assertIsNone(me._placement_hint)
        w.learn(0, chain_watch.read_placement([(0, 0, "R"), (0, 1, "G")]))
        w._hint(me)
        self.assertEqual(me._placement_hint, (("red", "green"), {(12, 0): "red", (11, 0): "green"}))

    def test_a_taught_turn_repairs_a_missed_pair(self) -> None:
        """同じ組ぷよが続いて出現を見落としても、教わった手番に追いつく(2026-12-31: 以後の手を全部使えず「発火中」だけになった)。"""
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        same, last = ("purple", "blue"), ("green", "blue")
        me.turn, me.current_pair, me.next1, me.next2 = 34, same, same, last
        snap = Snapshot(1.0, grid([]), same, last, 0)
        w._now = 1.0
        w.learn(35, chain_watch.read_placement([(0, 0, "B"), (0, 1, "P")]))
        self.assertEqual(w._same_turn(me, snap), [], "ふつうの検出を少し待つ")
        w._now = snap.t = 1.0 + chain_watch.CATCH_UP_SEC + 0.01
        self.assertEqual([e.kind for e in w._same_turn(me, snap)], ["spawn"])
        self.assertEqual((me.turn, me.current_pair, me.next1, me.next2), (35, same, same, last))
        self.assertEqual(w._same_turn(me, snap), [])

    def test_a_turn_counted_twice_is_put_back(self) -> None:
        w = SideWatch("1p", _reader(), lambda _text: None)
        w.begin(0.0)
        me = w.trackers["self"]
        me.turn, me.current_pair = 6, ("green", "blue")
        me.pair_by_turn = {5: ("red", "red"), 6: me.current_pair}
        w.learn(5, chain_watch.read_placement([(0, 0, "B"), (0, 1, "G")]))
        self.assertEqual(w._same_turn(me, SimpleNamespace(t=0.0)), [])
        self.assertEqual(me.turn, 5)

    def test_hands_of_the_last_match_are_dropped(self) -> None:
        w = SideWatch("1p", _reader(), lambda _text: None)
        cells = chain_watch.read_placement([(0, 0, "R"), (0, 1, "G")])
        for turn in (5, 6, 0):
            w.learn(turn, cells)
        self.assertEqual(w._placements, {0: cells})

    def test_rejects_wrong_cells(self) -> None:
        for cells in ([], [(6, 0, "R")], [(0, 13, "R")], [(0, 0, "X")], [(0, 0, "R"), (0, 0, "G")], [(0, 0, "R"), (1, 0, "G"), (2, 0, "B")]):
            with self.subTest(cells), self.assertRaises(ValueError):
                chain_watch.read_placement(cells)

    def test_boards_of_the_last_match_are_dropped(self) -> None:
        w = SideWatch("1p", _reader(), lambda _text: None)
        board = chain_watch.read_columns([""] * 6)
        for turn in range(8):
            w.learn_board(turn, board)
        self.assertEqual(sorted(w._boards), [4, 5, 6, 7])  # 古い物は捨てる
        w.learn_board(0, board)
        w.learn(7, chain_watch.read_placement([(0, 0, "R")]))
        w.learn(0, chain_watch.read_placement([(0, 0, "R")]))  # 盤面が先に届いていても残す
        self.assertEqual(sorted(w._boards), [0])

    def test_columns_are_read_from_the_bottom(self) -> None:
        board = chain_watch.read_columns(["RG#", "", "", "", "", "Y" * 13])
        self.assertEqual([board[r][0] for r in (12, 11, 10, 9)], ["red", "green", "garbage", "empty"])
        self.assertEqual([board[r][5] for r in range(13)], ["yellow"] * 13)
        for columns in ([], [""] * 5, ["R" * 14, *[""] * 5], ["X", *[""] * 5], ["R.G", *[""] * 5]):
            with self.subTest(columns), self.assertRaises(ValueError):
                chain_watch.read_columns(columns)

    def test_the_watch_passes_boards_to_the_side(self) -> None:
        w = ChainWatch(WINDOW, ["2p"], None)
        w.board("1p", 0, ["R", "", "", "", "", ""])  # 読んでいないサイドは無視する
        w.board("2p", 3, ["R", "", "", "", "", ""])
        w._step(0.0, blank())
        self.assertEqual(w._sides["2p"]._boards, {3: chain_watch.read_columns(["R", "", "", "", "", ""])})

    def test_the_watch_passes_hands_to_the_side(self) -> None:
        w = ChainWatch(WINDOW, ["2p"], None)
        w.placed("1p", 0, [(0, 0, "R")])  # 読んでいないサイドは無視する
        w.placed("2p", 3, [(0, 0, "R"), (0, 1, "G")])
        w._step(0.0, blank())
        self.assertEqual(w._sides["2p"]._placements, {3: {(12, 0): "red", (11, 0): "green"}})


class ChainWatchTest(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.patch(chain_watch.ScoreReader, "load", lambda _path: _reader())
        self.told: list[tuple[float, str, object]] = []
        self.t = 0.0

    def patch(self, owner, name: str, value) -> None:  # noqa: ANN001
        p = patch.object(owner, name, value)
        p.start()
        self.addCleanup(p.stop)

    def watch(self, *sides: str, log_path: Path | None = None) -> ChainWatch:
        w = ChainWatch(WINDOW, list(sides), log_path)
        w.changed.connect(lambda side, value: self.told.append((self.t, side, value)), QtCore.Qt.ConnectionType.DirectConnection)
        return w

    def play(self, w: ChainWatch, until: float, *scenes: Scene, menu_until: float = 0.0, extra=None) -> None:  # noqa: ANN001
        """画面を until 秒まで流す。"""
        while self.t < until:
            img = blank()
            if self.t >= menu_until:
                for scene in scenes:
                    scene.draw(img, self.t)
            if extra is not None:
                extra(img)
            r = w._region
            w._step(self.t, img[r.top:r.top + r.height, r.left:r.left + r.width])
            self.t += 1 / FPS

    def values(self, side: str) -> list:
        return [value for _t, s, value in self.told if s == side]

    def assert_chain(self, side: str, scene: Scene, steps: int, score: int) -> None:
        """連鎖中 → 終わり → 2秒後に None の順に届いた。"""
        values = self.values(side)
        self.assertEqual(values[-3:], [(steps, score, True), (steps, score, False), None], self.told)
        self.assertTrue(all(v is not None and v[2] for v in values[:-2]), values)
        (fired, *_), (ended, *_), (gone, *_) = [row for row in self.told if row[1] == side][-3:]
        self.assertLess(fired, scene.end)
        self.assertGreaterEqual(ended, scene.end)
        # 点数表示で確定した時から数えるので、終わりの知らせからは少し長いことがある
        self.assertGreaterEqual(gone - ended, chain_watch.FIRE_RESULT_HOLD_SEC - 0.05)
        self.assertLess(gone - ended, chain_watch.FIRE_RESULT_HOLD_SEC + 1.1)

    def test_a_chain_is_told_until_two_seconds_after_the_end(self) -> None:
        for make, side, steps, score in ((one, "1p", 2, 360), (two, "2p", 1, 100)):
            with self.subTest(side):
                self.told, self.t = [], 0.0
                scene = make(2.5)
                self.play(self.watch(side), scene.end + 4.0, scene)
                self.assert_chain(side, scene, steps, score)
                self.assertEqual({s for _t, s, _v in self.told}, {side})

    def test_a_hidden_puyo_is_not_guessed(self) -> None:
        """見えない13段目で連鎖が伸びる時は、落ちてきて分かるまで連鎖中とだけ知らせる。"""
        scene = hidden(2.5)
        self.play(self.watch("1p"), scene.end + 4.0, scene)
        values = self.values("1p")
        self.assertEqual(values[0], (0, 0, True))
        self.assertEqual([v for v in values if v not in ((0, 0, True), (3, 1000, True))], [(3, 1000, False), None], self.told)
        self.assertLessEqual(len(values), 4)

    def test_two_chains_at_once_are_not_mixed(self) -> None:
        a, b = one(2.5), two(2.8)
        self.play(self.watch("1p", "2p"), a.end + 4.0, a, b)
        self.assert_chain("1p", a, 2, 360)
        self.assert_chain("2p", b, 1, 100)

    def test_starts_before_the_boards_are_on_the_screen(self) -> None:
        w = self.watch("1p", "2p")
        scene = one(9.0)
        self.play(w, 5.0, scene, menu_until=5.0)
        self.assertFalse(w._playing())
        self.assertEqual(w._region, WINDOW.region())
        self.play(w, scene.end + 4.0, scene, menu_until=5.0)
        self.assert_chain("1p", scene, 2, 360)
        self.assertEqual(w._calibration.self_player.board_quad, PLAYERS["1p"].board_quad)
        self.assertLess(w._region.width, W, "対局中は、盤面の周りだけを取る")

    def test_the_position_is_fitted_again_after_the_boards_are_gone(self) -> None:
        """始めの画面で合わせた位置のままにしない(少しずれた所に盤面が出ても、対局ごとに合わせ直す)。"""
        w = self.watch("1p")
        scene = one(60.0)
        self.play(w, 2.0, scene)
        self.assertTrue(w._sides["1p"].placed)
        self.play(w, 7.0, scene, menu_until=7.0)
        self.assertFalse(w._playing(), "盤面が無くなったのに、対局中のまま")
        self.assertEqual((w._region, w._calibration), (WINDOW.region(), w._layout))
        shifted = np.float32([[1, 0, 6], [0, 1, 4]])
        for _ in range(FPS):
            img = blank()
            scene.draw(img, 0.0)
            img = cv2.warpAffine(img, shifted, (W, H), borderValue=(200, 200, 200))
            r = w._region
            w._step(self.t, img[r.top:r.top + r.height, r.left:r.left + r.width])
            self.t += 1 / FPS
        self.assertEqual(w._calibration.self_player.board_quad[0], (278.0, 163.0))
        self.assertEqual(self.told, [])

    def test_a_match_that_ends_during_a_chain_is_cleared(self) -> None:
        w = self.watch("1p")
        scene = one(2.5)
        self.play(w, scene.at + 0.8, scene)
        self.assertEqual(self.values("1p")[-1], (2, 360, True))
        self.play(w, self.t + chain_watch.LOST_IN_CHAIN_SEC + 1.0, scene, menu_until=999.0)
        self.assertIsNone(self.values("1p")[-1])
        self.assertFalse(w._playing())

    def test_pairs_without_a_board_do_not_start_a_match(self) -> None:
        """対局前の「VS」の画面では、設定の青い帯をネクスト枠の組ぷよと読むことがある。"""
        def frames(img: np.ndarray) -> None:
            for x, y, w, h in PLAYERS["1p"].next_rects:
                for k in range(2):
                    _puyo(img, x, y + h / 2 * k, x + w, y + h / 2 * (k + 1), "blue")

        w = self.watch("1p")
        self.play(w, 3.0, menu_until=99.0, extra=frames)
        self.assertFalse(w._playing())

    def test_works_without_the_digit_samples(self) -> None:
        self.patch(chain_watch.ScoreReader, "load", lambda _path: None)
        scene = one(2.5)
        self.play(self.watch("1p"), scene.end + 4.0, scene)
        self.assert_chain("1p", scene, 2, 360)

    def test_rejects_wrong_sides(self) -> None:
        for sides in ([], ["3p"], ["1p", "1p"]):
            with self.subTest(sides), self.assertRaises(ValueError):
                ChainWatch(WINDOW, sides, None)


class FakeCapture:
    """画面の代わり。grab: 取るたびに呼ぶ。"""

    grabs = 0
    image: np.ndarray
    error: Exception | None = None

    dxgi_grabs = mss_grabs = 0

    def close(self) -> None:
        pass

    def __call__(self, area):  # noqa: ANN001, ANN204
        cls = type(self)
        cls.grabs += 1
        if cls.error is not None:
            raise cls.error
        left, top, width, height = area
        return cls.image[top:top + height, left:left + width]


class StopTest(unittest.TestCase):
    """本物のスレッドで、始めて止める。"""

    def setUp(self) -> None:
        isolation.reset()
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "logs" / "chain.txt"
        self.capture = type("Capture", (FakeCapture,), {"image": blank()})
        one(1000.0).draw(self.capture.image, 0.0)
        p = patch.object(chain_watch, "ScreenGrabber", self.capture)
        p.start()
        self.addCleanup(p.stop)
        before = cv2.getNumThreads()
        self.addCleanup(cv2.setNumThreads, before)
        cv2.setNumThreads(6)
        self.told: list = []
        self.failures: list[str] = []

    def make(self) -> ChainWatch:
        w = ChainWatch(WINDOW, ["1p", "2p"], self.log)
        direct = QtCore.Qt.ConnectionType.DirectConnection
        w.changed.connect(lambda *a: self.told.append(a), direct)
        w.failed.connect(self.failures.append, direct)
        self.addCleanup(w.stop)
        return w

    def wait_for(self, done) -> None:  # noqa: ANN001
        limit = time.monotonic() + 10.0
        while not done():
            self.assertLess(time.monotonic(), limit, "待っても起きない")
            time.sleep(0.005)

    def test_stop_before_start(self) -> None:
        w = self.make()
        w.stop()
        w.start()  # 止めた後は始めない
        w.stop()
        self.assertEqual((self.capture.grabs, self.log.exists(), cv2.getNumThreads()), (0, False, 6))

    def test_nothing_happens_after_stop(self) -> None:
        w = self.make()
        step = w._step

        def busy(t: float, frame) -> None:  # noqa: ANN001  毎回知らせて、記録も書く
            step(t, frame)
            w._log("読んだ")
            w.changed.emit("1p", None)

        w._step = busy
        w.start()
        self.wait_for(w._playing)
        self.assertEqual(cv2.getNumThreads(), cv_threads.OPENCV_THREADS)
        w.stop()
        after = (self.capture.grabs, len(self.told), self.log.read_text(encoding="utf-8"))
        self.assertIn("対局の盤面が見えた", after[2])
        self.assertEqual(after[2].count("読んだ"), after[1])
        w._log("止めた後")
        time.sleep(0.2)
        w.stop()
        self.assertEqual((self.capture.grabs, len(self.told), self.log.read_text(encoding="utf-8")), after)
        self.assertEqual((cv2.getNumThreads(), self.failures), (6, []))

    def test_stop_while_reading(self) -> None:
        """1枚を読んでいる途中で止めると、読み終わるまで戻らない。"""
        w = self.make()
        reading, finished = threading.Event(), []

        def slow(_t: float, _frame) -> None:  # noqa: ANN001
            reading.set()
            time.sleep(0.2)
            finished.append(1)

        w._step = slow
        w.start()
        self.assertTrue(reading.wait(5.0))
        w.stop()
        self.assertEqual(len(finished), 1)
        self.assertTrue(w.isFinished())

    def test_a_failure_is_told_and_logged(self) -> None:
        self.capture.error = OSError("画面を取れない")
        w = self.make()
        w.start()
        self.wait_for(lambda: self.failures)
        w.stop()
        self.assertIn("画面を取れない", self.failures[0])
        self.assertIn("Traceback", self.log.read_text(encoding="utf-8"))
        self.assertEqual(cv2.getNumThreads(), 6)

    def test_threads_are_restored_after_the_last_user(self) -> None:
        w = self.make()
        w.start()
        cv_threads.hold()  # 反対側の支援モード
        w.stop()
        self.assertEqual(cv2.getNumThreads(), cv_threads.OPENCV_THREADS)
        cv_threads.release()
        self.assertEqual(cv2.getNumThreads(), 6)


if __name__ == "__main__":
    unittest.main()

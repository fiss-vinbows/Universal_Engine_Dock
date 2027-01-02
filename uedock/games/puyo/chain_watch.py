"""撃った連鎖の連鎖数と点数を知らせる部品。

思考エンジンも支援モードも使わずにゲームの画面を読み、サイドごとの (連鎖数, 点数, 連鎖中か) を changed で知らせる。
値の決め方は支援モードと同じ(chain_fire.py)だが、確かになるまで知らせない(SideWatch.tell)。画面には何も出さない。

- 渡されたサイドを、1つのスレッドで、1回に1枚の画面から読む。どちらのサイドも「自分」として、互いに関わりなく読む。
- 対局の画面より前から始めてよい。盤面とネクスト枠の組ぷよが見えるまで待ち、対局ごとに、見えた盤面の矩形へ位置を合わせ直す。
  対局の外では None のまま知らせない。
- 使う側が置いた手を知っていれば placed で渡せる(渡さなくても動く)。見えない13段目の中身が分かり、連鎖の始めから値を知らせられる。
- 組ぷよが出た時の正しい盤面を知っていれば board で渡せる(渡さなくても動く)。placed と合わせると、発火直前の盤面がそのまま決まり、
  画面の読み違いや読み落としに左右されない。
"""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6 import QtCore

from ...capture.game_window import GameWindow
from ...capture.screen_capture import CaptureRegion
from ...paths import config_dir
from ...recording import ScreenGrabber
from . import cv_threads
from .capture.calibrate import CalibrationResult, PlayerCalibration
from .capture.window_detect import fit_to_image, layout_calibration
from .chain_fire import (
    ALL_CLEAR_BANNER_MIN_SCORE,
    ALL_CLEAR_SCORE,
    FIRE_RESULT_HOLD_SEC,
    GAME_OVER_MIN_DROPPED,
    SCORE_DIGITS_NAME,
    ChainFireMeter,
    Fire,
)
from .chain_score import MIN_STEP_SCORE
from .engine.background import LogWriter
from .engine import chain_native, tracker_native
from .engine.chain_infer import SPAWN_COL, totals_fit
from .engine.chain_native import hidden_row_settled, simulate_chain
from .engine.chain_sim import ChainResult, drop, pop_step
from .engine.perf_meter import TickStats
from .engine.puyo_field import COLS, ROWS
from .engine.tracker import CHAIN_STEP_MIN_SECONDS, Snapshot, TrackerEvent, count_puyos, pair_known
from .engine.tracker_native import PlayerTracker
from .vision import vision_native
from .vision.banner_detector import AllClearBannerDetector
from .vision.board_reader import read_board, read_next
from .vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE
from .vision.score_reader import ScoreReader

API_VERSION = 1  # 約束(名前・渡す物・知らせる値)を変える時に上げる

SIDES = ("1p", "2p")
# 対局中に画面を読む間隔(秒)
TICK_INTERVAL_SEC = 0.033
# 対局を待つ間に画面を見る間隔と、対局中に盤面の矩形を探す間隔(秒)
SEEK_INTERVAL_SEC = 0.2
# ネクスト枠の2組と、盤面の矩形か点数欄が、この回数続けて見えたら、対局が始まったとする
SEEK_FRAMES = 3
# 盤面の矩形は、積みがこれより多いと見つからない。それより後は、計算した位置(か前に合わせた位置)のまま読む
PLACE_MAX_PUYOS = 24
# ネクスト枠の2組がこの秒数見えなければ、対局が終わったとする。連鎖中は、演出で隠れることがあるので長く待つ
LOST_SEC = 3.0
LOST_IN_CHAIN_SEC = 10.0
# 盤面の周りに足す余白(盤面の幅に対する割合)。合わせ直して位置が少し動いても、取る範囲を変えないため
REGION_MARGIN = 0.1
# 次の手番の手を教わってから、この秒数までに出現を見つけられなければ、見落としたとみなす(置くまでは0.3秒以上かかる)
CATCH_UP_SEC = 0.15
# 一度に進める手番の数の上限。これより離れていれば、前の試合の終わりに教わった手とみなす
CATCH_UP_TURNS = 3
# 試合の切り替わりを見つけた時、教わった手番がこれより後なら、前の試合の物として捨てる(次の試合の初手は、先に届いていることがある)
FIRST_TURNS = 2
# 連鎖中に、ゲームの点数も盤面の段も、この秒数動かなければ、連鎖は終わったとする。試合の決着と重なると、次の組ぷよが出ないので
# 追跡は終わりを見つけられない(2026-12-31: 1連鎖 40点を約16秒、連鎖中と知らせ続けた)。実機の段の間隔は、長くて約2.4秒
CHAIN_STILL_SEC = 4.0
# 発火の前に読んだ盤面を、この枚数まで覚えておく(点数が外れた時に記録する)
RECENT_BOARDS = 12
# 記録に書く盤面の文字(ほかは「?」)
BOARD_LETTERS = {EMPTY: ".", GARBAGE: "#", "red": "R", "green": "G", "blue": "B", "yellow": "Y", "purple": "P"}
# placed で渡す色の文字
COLOR_LETTERS = {"R": "red", "G": "green", "B": "blue", "Y": "yellow", "P": "purple"}

# board で渡すおじゃまの文字
GARBAGE_LETTER = "#"
# 教わった盤面を、今の手番からこの数まで前の分だけ覚えておく
KEPT_BOARDS = 3

Placement = dict[tuple[int, int], str]  # 置いたマス (行, 列) → 色。行は上から(0 が13段目)
Board = list[list[str]]


@dataclass(frozen=True)
class BoardModel:
    """教わった手から分かる盤面。sure は、教わった手か再現の結果で色が確かなマス。upto より前の手番の手が入っている。"""

    cells: Board
    sure: set[tuple[int, int]]
    upto: int


def read_placement(cells: Sequence[Sequence]) -> Placement:
    """placed の cells [(列, 段, 色), …] を、追跡で使う形に直す。正しくなければ ValueError。"""
    out: Placement = {}
    for x, y, color in cells:
        if not (0 <= x < COLS and 0 <= y < ROWS) or color not in COLOR_LETTERS:
            raise ValueError(f"置いた手が正しくありません: {cells}")
        out[ROWS - 1 - y, x] = COLOR_LETTERS[color]
    if not 1 <= len(out) <= 2 or len(out) != len(cells):
        raise ValueError(f"置いた手が正しくありません: {cells}")
    return out


def read_columns(columns: Sequence[str]) -> Board:
    """board の columns(列ごとに、下から並べた色の文字)を、追跡で使う盤面に直す。正しくなければ ValueError。"""
    letters = {**COLOR_LETTERS, GARBAGE_LETTER: GARBAGE}
    if len(columns) != COLS or any(len(column) > ROWS or any(x not in letters for x in column) for column in columns):
        raise ValueError(f"盤面が正しくありません: {columns}")
    out: Board = [[EMPTY] * COLS for _ in range(ROWS)]
    for c, column in enumerate(columns):
        for y, x in enumerate(column):
            out[ROWS - 1 - y][c] = letters[x]
    return out


def boards_text(boards: Sequence[tuple[str, list[list[str]]]]) -> str:
    """盤面 (名前, マス) を、横に並べた文字にする。上の行が13段目。"""
    names = "\n".join(f"      {i}: {name}" for i, (name, _cells) in enumerate(boards, 1))
    rows = ["      " + "  ".join(f"{i:<{COLS}}" for i in range(1, len(boards) + 1))]
    rows += ["      " + "  ".join("".join(BOARD_LETTERS.get(c, "?") for c in cells[r]) for _name, cells in boards) for r in range(ROWS)]
    return names + "\n" + "\n".join(rows)


class SideWatch(ChainFireMeter):
    """1つのサイドの追跡と、撃った連鎖の値。時刻はすべて、読み始めてからの秒。

    chain_fire.py の値(_self_fire)は、連鎖の途中で何度も変わることがある。支援モードと違って置いた手を知らないので、
    見えない13段目を推測で補った再現が外れやすい(2026-12-31: 14連鎖を 2 → 3 → 4 → 14 → 8 → 14連鎖と知らせた)。
    そこで、知らせる値は tell で別に決める。1つの連鎖で知らせる連鎖数・点数は、多くても途中に1つと、終わりに1つだけ。"""

    solo = True
    enemy_score = False

    def __init__(self, side: str, score_reader: ScoreReader | None, log: Callable[[str], None], score_tick: int = 0) -> None:
        self.side = side
        self._write = log
        self._now = 0.0
        self.playing = False  # 対局の盤面が見えている
        self.placed = False  # この対局で、見えた盤面の矩形に位置を合わせた
        self.lost_game = False  # 負けて盤面が消えたのを見た(ChainWatch が受け取って戻す)
        self.seen = 0  # 対局を待つ間に、ネクスト枠の2組が続けて見えた回数
        self._last_seen = 0.0
        self._init_chain_fire(score_reader)
        self._score_tick = score_tick  # 2つのサイドの点数欄を、違う回に読む
        self._placements: dict[int, Placement] = {}  # 教わった、置いた手(手番ごと)
        self._last_placed = -1  # 最後に教わった手番
        self._learned_at = 0.0  # その手番を最初に教わった時刻
        self._restarted = False  # 教わった手番が戻った(次の試合が始まった)
        self._boards: dict[int, Board] = {}  # 教わった、組ぷよが出た時の盤面(手番ごと)
        self._last_board = -1  # 最後に盤面を教わった手番
        self._reset_game()

    def _log(self, text: str) -> None:
        self._write(f"{self.side} {text}")

    def _fire_clock(self) -> float:
        return self._now or 0.0

    def _reset_game(self, t: float = 0.0) -> None:
        self._reset_chain_fire()
        self._self_fire_first = None
        self._told: Fire | None = None  # 最後に知らせることにした値
        self._news: list[Fire | None] = []  # まだ渡していない、知らせる値(古い順)
        self._sure: tuple[int, int] | None = None  # 今の連鎖で知らせた (連鎖数, 点数)
        self._doubt = False  # 知らせた値が外れていた。この連鎖は、終わりまで連鎖中とだけ知らせる
        self._moved: tuple | None = None  # 最後に動いた時の (数えている連鎖, 点数の合計, 段数)
        self._moved_at = 0.0
        self._over: int | None = None  # 動かなくなったので終わったとした連鎖の点数
        self._recent: deque[tuple[float, list[list[str]]]] = deque(maxlen=RECENT_BOARDS)  # 最近読んだ盤面
        self._settled_before: list[list[str]] | None = None  # 今の1枚を読む前の、確定盤面
        self._fired: tuple[int, list[tuple[str, list[list[str]]]]] | None = None  # 発火した時の (再現の点数, 盤面)。記録したら None
        self._fired_hands = "なし"  # 発火した時に覚えていた、13段目に置いた手
        self._settled_key: tuple | None = None
        self._settled = False
        self._scored_at = 0.0  # 数えている連鎖の段の合計を、最後に読んだ時刻
        self._joined: tuple[Board, int] | None = None  # 途中の段から見つけた連鎖の (見つけた盤面, それより前に消えた段数)
        self._slip_key: tuple | None = None  # 途中の列で止まったかを、最後に調べた時の盤面と点数
        self._exact: int | None = None  # 今の連鎖を、教わった盤面から再現した時の手番
        if self._last_placed > FIRST_TURNS:
            self._placements.clear()
            self._last_placed = -1
        if self._last_board > FIRST_TURNS:
            self._boards.clear()
            self._last_board = -1
        self._closed = False  # 今の連鎖は、もう結果を知らせた(か、負けで消えた盤面だった)。次の連鎖まで何も知らせない
        self._hinted: tuple[int, Placement] | None = None  # 追跡に渡した手
        self._used: set[int] = set()  # 追跡に手を渡した手番
        self._refused: tuple[int, Placement] | None = None  # 色が違うので使わなかった手
        self._taken_in = -1.0  # 最後に見た、確定盤面を取り込んだ時刻
        self._model: BoardModel | None = BoardModel([[EMPTY] * COLS for _ in range(ROWS)], set(), 0)  # 分かっている盤面
        self._replay: ChainResult | None = None  # 今の連鎖の再現
        self._hands: dict[int, Placement] = {}  # 教わった手のうち、見えた組ぷよの色と合う物(連鎖が起きたら捨てる)
        self._fired_turn = self._chain_turn = -1  # 最後に発火した手番と、連鎖(読み違いを含む)が始まった手番
        self._known_from: int | None = None  # この手番から今までの、置いた手を全部知っている
        self._full_from: dict[int, int] = {}  # 12段目まで埋まった列 → そうなった手番
        self.trackers = {"self": PlayerTracker()}
        self._detector = AllClearBannerDetector()
        self.placed = False

    def _on_self_chain_end(self, me: PlayerTracker) -> None:
        super()._on_self_chain_end(me)
        # 支援モードは次の思考が届くまで出しておく。ここには思考が無いので、点数表示で確定しない時もこの秒数で消す
        self._self_fire_end = self._fire_clock() + FIRE_RESULT_HOLD_SEC

    def _on_game_over(self, t: float, who: str, tr: PlayerTracker) -> None:
        super()._on_game_over(t, who, tr)
        if tr.chain_dropped >= GAME_OVER_MIN_DROPPED:
            self.lost_game = True
            counted = self._scores["self"].chain
            if counted is None or counted.actual <= 0:  # 点数欄が増えていない: 負けて盤面が消えただけ
                self._closed = True
                self._tell(None)

    def begin(self, t: float) -> None:
        """対局の盤面が見えた。"""
        self._reset_game(t)
        self.playing, self.seen, self._last_seen = True, 0, t
        self._log(f"[{t:7.2f}s] 対局の盤面が見えた")

    def end(self, t: float) -> None:
        """対局の画面でなくなった。"""
        self._reset_game(t)
        self.playing = False
        self._log(f"[{t:7.2f}s] 対局の画面でなくなった")

    def score_visible(self, frame_bgr: np.ndarray, player: PlayerCalibration, origin: tuple[int, int]) -> bool:
        """点数欄を読めるか(数字の見本が無ければ False)。"""
        return self._score_reader is not None and self._score_reader.read(frame_bgr, player.geometry(), origin) is not None

    def puyos(self) -> int:
        return count_puyos(self.trackers["self"].settled)

    def take_news(self) -> list[Fire | None]:
        """前に受け取った後に決まった、知らせる値(古い順)。"""
        news, self._news = self._news, []
        return news

    def _on_self_chain_start(self) -> None:
        super()._on_self_chain_start()
        if self._self_fire is self._self_fire_first:  # 追跡が途中で区切った連鎖の続きではない
            self._sure, self._doubt = None, False
            self._keep_boards()
        self._closed, self._over, self._moved = False, None, None
        me = self.trackers["self"]
        if self._placements or self._hinted is not None:
            now = "あり" if self._hinted is not None and self._hinted[0] == me.turn else "なし"
            self._log(f"[{self._now:7.2f}s] 教わった手: 発火した手番{me.turn} は{now}・続けて知っているのは手番{self._known_from} から")

    def _on_fire_changed(self, who: str) -> None:
        # ゲームの点数で確定した値は、すぐ次の連鎖の値に置き換わることがあるので、ここで受け取る
        fire = self._self_fire
        if self._fired is not None and fire is not None and not fire[2] and fire[1] >= MIN_STEP_SCORE:
            if self._fired[0] not in (fire[1], fire[1] - ALL_CLEAR_SCORE):
                self._log_boards(f"始めの再現 {self._fired[0]:,}点が、ゲームの {fire[1]:,}点と違った")
            self._fired = None
        if self._self_fire is not None and self._self_fire[1] == self._over:
            return  # もう知らせた結果
        if self._self_fire is not None and not self._self_fire[2] and self._self_fire[1] >= MIN_STEP_SCORE:
            self._tell(self._self_fire)
            # 確定した後に追跡が見ている残りは、同じ連鎖の最後の段(2026-12-31: 16連鎖 128,700点を、0.2秒で1連鎖 40点に変えた)
            self._closed = self.trackers["self"].chain_active

    # ---- 点数が外れた時の記録 ----

    def _keep_boards(self) -> None:
        """発火した時の盤面を、点数が外れた時に記録できるように覚える。"""
        me = self.trackers["self"]
        boards: list[tuple[str, list[list[str]]]] = []
        if self._settled_before is not None:
            hand = self._hinted[1] if self._hinted is not None and self._hinted[0] == me.turn else {}
            where = "、".join(f"{ROWS - r}段目{c + 1}列目 {BOARD_LETTERS.get(x, '?')}" for (r, c), x in hand.items())
            boards.append((f"発火前の確定盤面(手番{me.turn} 組ぷよ {me.current_pair}・教わった手 {where or 'なし'})", self._settled_before))
        last = None
        for t, cells in self._recent:
            if cells != last:
                boards.append((f"{t:.2f}s に読んだ盤面", cells))
            last = cells
        before = self._joined[0] if self._joined is not None else me.chain_before
        if before is not None:
            boards.append(("再現に使った盤面", [row[:] for row in before]))
        # 13段目は画面に見えないので、どの手から決めたかを残す(2027-01-01: 13段目の紫が、本当は無かった)
        self._fired_hands = "・".join(
            f"手番{turn} " + "、".join(f"{ROWS - r}段目{c + 1}列目 {BOARD_LETTERS.get(x, '?')}" for (r, c), x in cells.items())
            for turn, cells in sorted(self._hands.items()) if any(r == 0 for r, _c in cells) or len(cells) < 2) or "なし"
        self._fired = (me.chain_expected.score if me.chain_expected is not None else 0, boards)

    def _log_boards(self, why: str) -> None:
        """発火した時の盤面を記録する(1つの連鎖で1回だけ)。"""
        if self._fired is None:
            return
        boards, self._fired = self._fired[1], None
        if boards:
            self._log(f"[{self._now:7.2f}s] 盤面の記録: {why}\n{boards_text(boards)}")
            self._log(f"[{self._now:7.2f}s] 13段目に置いたと教わった手: {self._fired_hands}")

    # ---- 置いた手 ----

    def learn(self, turn: int, cells: Placement) -> None:
        """turn 手番(0 から)の組ぷよの置き場所を教わる。同じ手番をもう一度教わったら、後の物を使う。"""
        if turn < self._last_placed:
            self._placements.clear()  # 手番が戻った: 次の試合
            self._restarted = True
        if turn != self._last_placed:
            self._learned_at = self._now
        before = self._placements.get(turn)
        if before is not None and before != cells and any(r == 0 for r, _c in (*before, *cells)):
            def text(hand: Placement) -> str:
                return "、".join(f"{ROWS - r}段目{c + 1}列目" for r, c in hand) or "なし"
            self._log(f"[{self._now:7.2f}s] 教わった手{turn} が変わった: {text(before)} → {text(cells)}")
        self._last_placed = turn
        self._placements[turn] = cells

    def learn_board(self, turn: int, board: Board) -> None:
        """turn 手番(0 から)の組ぷよが出た時の盤面(その組ぷよを置く前)を教わる。"""
        if turn < self._last_board:
            self._boards.clear()  # 手番が戻った: 次の試合
        self._last_board = turn
        self._boards[turn] = board
        for old in [n for n in self._boards if n < turn - KEPT_BOARDS]:
            del self._boards[old]

    def _taught_start(self, me: PlayerTracker) -> Board | None:
        """今の手番の組ぷよが出た時の、教わった盤面。教わっていないか、その手をもう撃ち終わっていれば None。"""
        return self._boards.get(me.turn) if me.turn > self._fired_turn else None

    def _taught_after(self, me: PlayerTracker) -> Board | None:
        """教わった盤面に、教わった今の手を置いた盤面(連鎖するなら発火直前の盤面)。どちらかを教わっていなければ None。"""
        start, hand = self._taught_start(me), self._hands.get(me.turn)
        if start is None or hand is None:
            return None
        board = [row[:] for row in start]
        for (r, c), color in self._landed(start, hand).items():
            board[r][c] = color
        return board

    def _start_from_taught(self, me: PlayerTracker, board: Board | None, start: Board | None) -> bool:
        """追跡が今見つけた連鎖を、教わった盤面 board(今の手を置いた後。start は置く前)からの再現に置き換える。使えなければ False。

        画面からの再現は、読めないぷよ・演出・1段目の見逃しで外れることがある。教わった盤面なら、どの段で気づいても始めから数えられる。"""
        self._exact = None
        if board is None or start is None:
            return False
        replay = simulate_chain(board)
        seen, counted = me.chain_before, self._scores["self"].chain
        why = ""
        if replay.steps == 0:
            why = "連鎖にならない"
        elif seen is not None:
            # 教わった所に今の組ぷよが無く、教わった盤面では空の所にその色があれば、違う所に置いている
            hand = {(r, c): x for r, row in enumerate(board) for c, x in enumerate(row) if r > 0 and x != start[r][c]}
            pair = me.current_pair or ()
            lost = any(seen[r][c] == EMPTY for r, c in hand)
            extra = any(board[r][c] == EMPTY and seen[r][c] in pair for r in range(1, ROWS) for c in range(COLS))
            if lost and extra:
                why = "教わった所と違う所に置いたように見える"
        if why:
            self._log(f"[{self._now:7.2f}s] 教わった盤面は使わない(手番{me.turn}): {why}")
            return False
        exp = me.chain_expected
        by_screen = f"{exp.steps}連鎖 {exp.score:,}点" if exp is not None else "再現できず"
        self._log(f"[{self._now:7.2f}s] 教わった盤面から再現(手番{me.turn}): {replay.steps}連鎖 {replay.score:,}点(画面からは {by_screen})")
        self._exact = me.turn
        me.chain_before, me.chain_expected = board, replay
        if (counted is not None and counted.totals and counted.ended_at is None and not counted.resumed
                and counted.totals[-1] in replay.step_totals):
            done = replay.step_totals.index(counted.totals[-1]) + 1  # もう消えた段
            if done > me.chain_steps:
                me.chain_started_t -= (done - me.chain_steps) * CHAIN_STEP_MIN_SECONDS
                me.chain_steps = done
        return True

    def _same_turn(self, me: PlayerTracker, snap: Snapshot) -> list[TrackerEvent]:
        """教わった手番と、追跡の手番がずれていたら直す。"""
        turn, cells = self._last_placed, self._placements.get(self._last_placed)
        if self._restarted and not me.chain_active:
            self._restarted = False
            if cells is not None and len(cells) == 2 and me.turn > turn + CATCH_UP_TURNS and pair_known(snap.next1) and pair_known(snap.next2):
                # 全消しを持ったまま試合が終わると、次の試合の検出が遅れる(2026-12-31: 前の試合の手番を数え続け、13連鎖の間、値を出せなかった)
                self._log(f"[{self._now:7.2f}s] 教わった手番が {turn} に戻ったので、新しい試合として追跡状態と色の割当をリセット")
                self._reset_game(self._now)
                self._on_new_game_found()
                first, second = cells.values()
                return self.trackers["self"].catch_up(snap, turn, (first, second))
        if cells is None or me.current_pair is None or me.chain_active or turn == me.turn:
            return []
        fits = [p for p in (me.next1, me.current_pair) if p is not None and self._fits(cells, p)]
        if turn > me.turn:
            if turn - me.turn > CATCH_UP_TURNS or not fits or self._now - self._learned_at < CATCH_UP_SEC or not (pair_known(snap.next1) and pair_known(snap.next2)):
                return []
            return me.catch_up(snap, turn, fits[0])
        before = me.pair_by_turn.get(turn)
        if turn == me.turn - 1 and before is not None and not self._fits(cells, before) and self._fits(cells, me.current_pair):
            self._log(f"[{self._now:7.2f}s] 手番{me.turn} は数えすぎ。教わった手番{turn} に直す")
            me.turn = turn
            me.pair_by_turn[turn] = me.current_pair
        return []

    @staticmethod
    def _fits(cells: Placement, pair: tuple[str, str]) -> bool:
        """置いた手の色が、組ぷよの色か。"""
        rest = list(pair)
        for color in cells.values():
            if color not in rest:
                return False
            rest.remove(color)
        return True

    def _hint(self, me: PlayerTracker) -> None:
        """今の手番の置いた手を、追跡に渡す(13段目と、出現位置に置いたぷよを補うのに使われる)。"""
        cells = self._placements.get(me.turn)
        if cells is None or me.current_pair is None or (me.turn, cells) == self._hinted:
            return
        if not self._fits(cells, me.current_pair):
            if self._refused != (me.turn, cells):  # 手番を直せば使えることがあるので、捨てない
                self._refused = (me.turn, cells)
                self._log(f"[{self._now:7.2f}s] 教わった手{me.turn} の色 {'・'.join(cells.values())} が、見えた組ぷよ {me.current_pair} と違うので使わない")
            return
        if self._hinted is None or self._hinted[0] != me.turn - 1 or self._known_from is None:
            if self._hinted is None or self._hinted[0] != me.turn:
                self._known_from = me.turn
        self._hinted = (me.turn, cells)
        self._used.add(me.turn)
        me.set_placement_hint(me.current_pair, cells)

    def _teach_board(self, me: PlayerTracker) -> None:
        """教わった手から分かる、13段目の中身と、今の手を置いた後の盤面を、追跡に渡す。"""
        for turn, cells in self._placements.items():
            pair = me.pair_by_turn.get(turn, me.current_pair if turn == me.turn else None)
            if self._fired_turn < turn <= me.turn and pair is not None and self._fits(cells, pair):
                self._hands[turn] = cells
        if me.chain_active:
            self._replay = me.chain_expected
        hidden: dict[int, str] = {}
        for turn in sorted(self._hands):
            for (r, c), color in self._hands[turn].items():
                if r == 0:
                    hidden.setdefault(c, color)  # 13段目が埋まっていれば、その上のぷよは消える
        start, after = self._taught_start(me), self._taught_after(me)
        if start is not None and not me.chain_active:
            # 教わった盤面がいちばん確か。前の手からの推測や、画面の読みで直した盤面は使わない
            self._model = BoardModel([row[:] for row in start],
                                     {(r, c) for r in range(ROWS) for c in range(COLS) if start[r][c] != EMPTY}, me.turn)
            hidden = {c: x for c, x in enumerate((after or start)[0]) if x in GAME_COLORS}
        me.taught_hidden = hidden
        me.taught_board = (after or self._board_with_hands(me)) if not me.chain_active else None

    def _board_with_hands(self, me: PlayerTracker) -> Board | None:
        """分かっている盤面に、教わった手を今の手番まで順に置いた盤面。分からない手や、置けない手があれば None。"""
        model = self._advance(self._model, me.turn + 1)
        if model is None:
            return None
        board = model.cells
        for c, color in me.taught_hidden.items():
            if board[1][c] != EMPTY and board[0][c] != GARBAGE:
                board[0][c] = color
        return board

    def _advance(self, model: BoardModel | None, upto: int) -> BoardModel | None:
        """model に、upto より前の手番の手を置いた写し。"""
        if model is None:
            return None
        board, sure = [row[:] for row in model.cells], set(model.sure)
        for turn in range(model.upto, upto):
            cells = self._hands.get(turn)
            if cells is None:
                return None
            for (r, c), color in sorted(cells.items(), reverse=True):  # 下のマスから
                if board[r][c] == EMPTY and (r == ROWS - 1 or board[r + 1][c] != EMPTY):
                    board[r][c] = color
                elif board[r][c] != color:
                    if r > 0:
                        return None  # おじゃまが降ったなどで、教わった時と盤面が違う
                    continue
                sure.add((r, c))
        return BoardModel(board, sure, max(model.upto, upto))

    def _merge(self, seen: Board, upto: int) -> BoardModel:
        """確定盤面 seen を、教わった手で作った盤面で直した物。教わった手のマスは、演出で読み違えても変えない。"""
        for n in (upto, upto + 1):  # 今の手が着地した後に取り込むこともある
            model = self._advance(self._model, n)
            if model is None or any(seen[r][c] in GAME_COLORS and model.cells[r][c] == EMPTY for r in range(1, ROWS) for c in range(COLS)):
                continue
            cells = [[model.cells[r][c] if (r, c) in model.sure else seen[r][c] for c in range(COLS)] for r in range(ROWS)]
            for c in range(COLS):  # 13段目は見えない。12段目の手を教わっている列の色ぷよは、教わった物だけ(おじゃまは降ることがある)
                if (1, c) in model.sure and cells[0][c] in GAME_COLORS:
                    cells[0][c] = model.cells[0][c]
            return BoardModel(cells, model.sure, model.upto)
        return BoardModel([row[:] for row in seen], set(), upto)  # 教わった所と違う所に色ぷよがある: 見えたとおりにする

    @staticmethod
    def _landed(before: Board, cells: Placement) -> Placement:
        """before の上に、cells の列へ上下の順のまま置いた時のマス。盤面の上に出る物は入れない。"""
        out: Placement = {}
        for (_r, c), color in sorted(cells.items(), reverse=True):  # 下のマスから
            r = next((r for r in range(ROWS - 1, -1, -1) if before[r][c] == EMPTY and (r, c) not in out), None)
            if r is not None:
                out[r, c] = color
        return out

    def _lower_floating(self, me: PlayerTracker) -> None:
        """今の手が、13段目に入ると教わったのに確定盤面では下が空いていたら、着地する段に直す。

        教わった時の盤面の列が実際より高いと、置く所も高くなる。同じ色の組ぷよは、相方のマスに同じ色が見えるので、
        追跡の確かめ(_with_pending_hidden)を通ってしまう(2027-01-01: 紫・紫が 11・12段目に入ったのに 12・13段目と教わり、
        13段目に無い紫を足して、12連鎖 82,740点を 84,940点と知らせた)。"""
        cells = self._placements.get(me.turn)
        if cells is None or me.settling or me.chain_active or me.turn <= self._fired_turn or not any(r == 0 for r, _c in cells):
            return  # 撃ち終わった手は、置いた列が消えて低くなっている
        start = self._taught_start(me)
        boards = [start if start is not None else me.settled]
        if start is None and self._model is not None:
            known = self._advance(self._model, me.turn)
            if known is None:
                return  # 分かっている盤面と、教わった手が合っていない
            boards.append(known.cells)
        landed = self._landed(boards[0], cells)
        if any(self._landed(board, cells) != landed for board in boards[1:]):
            return
        if len(landed) != len(cells) or any(r == 0 for r, _c in landed):
            return
        if len(landed) == 1 and me.current_pair is not None and self._fits(cells, me.current_pair):
            # もう1個は14段目で消えると教わった。低い所に着地したなら、消えずにその上に残る(2027-01-01: 赤の上の黄を
            # 落として、12連鎖 67,070点を 13連鎖 83,160点と知らせた)。隣の13段目が埋まっていれば、隣の上だったかもしれない
            ((r, c), color), = landed.items()
            if all(board[0][near] == EMPTY for board in boards for near in (c - 1, c + 1) if 0 <= near < COLS):
                first, second = me.current_pair
                landed[r - 1, c] = second if color == first else first
        self._placements[me.turn] = landed
        self._log(f"[{self._now:7.2f}s] 教わった手{me.turn} は下が空いているので、着地する段に直す: "
                  + "、".join(f"{ROWS - r}段目{c + 1}列目 {BOARD_LETTERS.get(x, '?')}" for (r, c), x in landed.items()))

    def _note_take_in(self, me: PlayerTracker, events: list[TrackerEvent]) -> None:
        """確定盤面が新しくなったら、分かっている盤面を進める。連鎖が終わったら、前の手を捨てる。"""
        for ev in events:
            if ev.kind == "chain_start":
                self._chain_turn = me.turn
            elif ev.kind == "chain_end":
                counted, exp = self._scores["self"].chain, self._replay
                if me.chain_score > 0 or (counted is not None and counted.actual >= MIN_STEP_SCORE):
                    # 13段目のぷよも落ちた。以後は、追跡が再現の結果から覚える(読み違いを連鎖と数えただけなら、捨てない)
                    self._fired_turn = self._chain_turn
                    self._hands = {n: h for n, h in self._hands.items() if n > self._fired_turn}
                    self._model = None
                    if exp is not None and exp.score == me.chain_score and totals_fit(exp.step_totals, counted.totals if counted else []):
                        final = [row[:] for row in exp.final]
                        sure = {(r, c) for r in range(ROWS) for c in range(COLS) if final[r][c] in GAME_COLORS}
                        self._model = BoardModel(final, sure, self._fired_turn + 1)
        if me.last_take_in_t != self._taken_in:
            self._taken_in = me.last_take_in_t
            upto = me.turn if any(ev.kind == "turn_ready" for ev in events) else me.turn + 1
            self._model = self._merge(me.settled, upto)

    def _note_full_columns(self, me: PlayerTracker) -> None:
        for c in range(COLS):
            if me.settled[1][c] == EMPTY:
                self._full_from.pop(c, None)
            else:
                self._full_from.setdefault(c, me.turn)
        for turn in [n for n in self._placements if n < me.turn and self._last_placed >= me.turn]:
            del self._placements[turn]

    def _known_columns(self, me: PlayerTracker) -> frozenset[int]:
        """13段目の中身が分かっている列: 12段目まで埋まる手から今の手まで、置いた手を全部教わっている。"""
        if self._known_from is None or self._hinted is None or self._hinted[0] < me.turn:
            return frozenset()
        return frozenset(c for c in range(COLS) if self._known_from < self._full_from.get(c, me.turn))

    def _tell(self, value: Fire | None) -> None:
        if value is not None and not value[2] and self._sure is not None and value[1] == self._sure[1]:
            value = (*self._sure, False)  # 点数が同じなら連鎖数も変えない(点数欄を読み逃した段があると、少なく数える)
        if value != self._told:
            self._told = value
            self._news.append(value)
            if value is not None and not value[2]:
                self._self_fire_end = self._fire_clock() + FIRE_RESULT_HOLD_SEC  # 知らせてから、この秒数は出しておく

    def tell(self) -> None:
        """今の値から、知らせる値を決める。"""
        fire = self._self_fire if self.playing else None
        if fire is None:
            self._tell(None)
            return
        if self._over is not None and self._now >= self._self_fire_end:
            self._tell(None)
        if self._closed:
            return
        if fire[2] and self._stopped():
            return
        steps, score, firing = int(fire[0]), int(fire[1]), bool(fire[2])
        counting = self._scores["self"].chain
        shown_result = self._told is not None and not self._told[2]
        if firing and self.trackers["self"].chain_before_source == "taught_placement" and (
                counting is None or (counting.steps == 0 and counting.actual < MIN_STEP_SCORE)):
            # 点滅を見ていない。試合の決着で盤面が消えただけかもしれないので、ゲームの点数の表示が動くのを待つ
            # (2026-12-31: 決着で消えた盤面を、3連鎖 1,600点と知らせた)
            if not shown_result:
                self._tell(None)
            return
        if firing:
            if self._sure is not None and not self._doubt and (steps, score) == (self._sure[0], self._sure[1] + ALL_CLEAR_SCORE):
                return  # 最後の段と一緒に全消しの点が入った。外れではないので、確定するまで値を変えない
            if self._is_sure(steps, score):
                self._sure = (steps, score)
                self._tell((steps, score, True))
            elif self._has_evidence(steps, score):
                self._tell((0, 0, True))
            elif not shown_result:  # 前の連鎖の結果を出している間は、それを出しておく
                self._tell(None)
        elif counting is not None and not ((steps, score) == self._sure and score == counting.actual):
            pass  # 終わったが、ゲームの点数で確定していない(長くて CHAIN_SCORE_SETTLE_SEC)。今の値のまま待つ
        elif score >= MIN_STEP_SCORE or steps >= 2:
            if not (shown_result and score == 0):  # 確定した点数を、点数の無い値で消さない
                self._tell((steps, score, False))
        elif not shown_result:
            self._tell(None)

    def _stopped(self) -> bool:
        """連鎖中のまま動かなくなっていれば、結果を知らせて True。"""
        counted = self._scores["self"].chain
        if counted is None:
            return False
        now = (id(counted), counted.now, self.trackers["self"].chain_steps)
        if now != self._moved:
            self._moved, self._moved_at = now, self._now
            return False
        score = counted.actual
        if self._now - self._moved_at < CHAIN_STILL_SEC or score < MIN_STEP_SCORE:
            return False
        if self._sure is not None and not self._doubt:
            if score not in (self._sure[1], self._sure[1] + ALL_CLEAR_SCORE):
                return False  # まだ段が残っている(点数欄を読めていない)
            steps = self._sure[0]
        else:
            steps = max(1, counted.score_steps)
        self._log(f"[{self._now:7.2f}s] 連鎖中のまま {CHAIN_STILL_SEC:g}秒動かないので、終わったとする")
        self._tell((steps, score, False))
        self._self_fire_end = self._now + FIRE_RESULT_HOLD_SEC
        self._over, self._closed = score, True
        return True

    def _has_evidence(self, steps: int, score: int) -> bool:
        """本物の連鎖か。試合の終わりに盤面が消えるのも、追跡には再現できない1連鎖に見える。"""
        counted = self._scores["self"].chain
        # 連鎖の点は1段目でも40点ある。それより少ないのは下キーの点
        if score >= MIN_STEP_SCORE or (counted is not None and (counted.steps > 0 or counted.actual >= MIN_STEP_SCORE)):
            return True
        # 段数だけでは、点数の表示を読めない時しか信じない。決着の演出で盤面が隠れると、段が進んだように見える
        # (2026-12-31: 決着の後の約5秒、連鎖中と知らせた)
        return self._score_reader is None and steps >= 2

    def _refine_chain(self, who: str) -> None:
        # 知らせた値がゲームの点数と合っている間は、逆算し直さない。落ちる途中の盤面で13段目を決め直し、正しい値を疑うことがある
        # (2026-12-31: 正しい 12連鎖 73,280点を、2段目の途中で 85,040点に変えた)
        self._correct_slipped(self.trackers[who])
        exp, counted = self.trackers[who].chain_expected, self._scores[who].chain
        # 途中の段から見つけた連鎖も同じ。見えた盤面が何段目の後かを取り違えて、少ない連鎖数に決め直すことがある
        # 教わった盤面からの再現も同じ
        whole = self._joined is not None or self._exact is not None
        kept = whole or (self._sure is not None and not self._doubt)
        if (kept and exp is not None and (whole or (exp.steps, exp.score) == self._sure)
                and totals_fit(exp.step_totals, counted.totals if counted is not None else [])):
            return
        super()._refine_chain(who)

    def _is_sure(self, steps: int, score: int) -> bool:
        """連鎖中の値を知らせてよいか。前に知らせた値が外れていたら、この連鎖ではもう知らせない。"""
        if self._doubt:
            return False
        me = self.trackers["self"]
        exp, counted = me.chain_expected, self._scores["self"].chain
        whole = counted is not None and (counted.resumed or counted.replay is not None)  # 再現は、区切られた続きの分だけ
        agreed = whole or (
            exp is not None and exp.steps > 0 and (exp.steps, exp.score) == (steps, score)
            and (counted is None or (not counted.live and totals_fit(exp.step_totals, counted.totals)))
        )
        if self._sure is not None:
            # 追跡が再現を打ち切っただけ(exp が無い)なら、値はそのまま
            if (steps, score) == self._sure and (agreed or exp is None):
                return True
            self._doubt = True
            self._log(f"[{self._now:7.2f}s] 知らせた {self._sure[0]}連鎖 {self._sure[1]:,}点が外れていた。終わりまで連鎖中とだけ知らせる")
            self._log_boards("知らせた値が外れていた")
            return False
        return agreed and not whole and self._replay_settled(me)

    def _replay_settled(self, me: PlayerTracker) -> bool:
        """再現が、見えない13段目の推測によって変わらないか。"""
        if self._exact is not None and me.chain_expected is not None:
            return True  # 13段目も教わっている
        before, first_step = self._joined if self._joined is not None else (me.chain_before, 0)
        if before is None or me.chain_expected is None:
            return False
        counted = self._scores["self"].chain
        totals = tuple(counted.totals) if counted is not None else ()
        key = (before, me.chain_expected, len(me.chain_seen), totals)
        if key != self._settled_key:
            self._settled_key = key
            expected = (me.chain_expected.steps, me.chain_expected.score)
            known = self._known_columns(me)
            r = self._joined_replay() if self._joined is not None else simulate_chain(before)
            self._settled = r is not None and (r.steps, r.score) == expected and hidden_row_settled(before, me.chain_seen, known)
        return self._settled

    def _join_chain(self, me: PlayerTracker, recent: list[tuple[float, Board, int]]) -> None:
        """追跡が今見つけた連鎖が、もう何段か消えた後の物なら、消えた段も入れた再現にする。recent は、見つける前の点滅検出の履歴。

        読めないぷよがあって1段目に気づかないと、次の段の点滅を発火とみなす。1段目から数えても、途中までの点数は合うことがある
        (2027-01-01: どの段も4個消しの 5連鎖 4,840点を、最後の段まで 4連鎖 2,280点と知らせた)。
        再現に使った盤面を、ゲームが段の合計を出した後に見ていれば、その段はもう消えている。"""
        self._joined = None
        counted, before = self._scores["self"].chain, me.chain_before
        if (me.chain_before_source != "flash_frame" or before is None or counted is None or not counted.totals
                or counted.ended_at is not None or counted.resumed or counted.replay is not None
                or not len(counted.totals) <= counted.steps <= len(counted.totals) + 1):  # 段か合計を読み逃している
            return
        seen_at = max((t for t, _board, n in recent if n == me._settled_count), default=0.0)
        settled = self._settled_before
        if seen_at <= self._scored_at or settled is None or all(
                before[r][c] == settled[r][c] for r in range(1, ROWS) for c in range(COLS) if settled[r][c] != EMPTY):
            return  # 確定盤面のぷよが全部残っているのは、1段目が消える前
        done = len(counted.totals)
        self._joined = before, done
        replay = self._joined_replay()
        if replay is None:
            self._joined = None
            return
        self._log(f"[{self._now:7.2f}s] {done}段が消えた後に見つけた連鎖: {me.chain_expected.steps}連鎖 {me.chain_expected.score:,}点"
                  f" → {replay.steps}連鎖 {replay.score:,}点")
        # 発火直前の盤面ではないので、逆算には使わせない(続きの盤面と点数からの逆算は使える)
        me.chain_before, me.chain_expected, me.chain_steps = None, replay, done
        me.chain_started_t -= done * CHAIN_STEP_MIN_SECONDS

    def _joined_replay(self) -> ChainResult | None:
        """途中の段から見つけた連鎖の、消えた段も入れた再現。"""
        board, done = self._joined
        totals = tuple(self._scores["self"].chain.totals[:done]) if self._scores["self"].chain is not None else ()
        rest = simulate_chain(board, first_step=done)
        if len(totals) < done or rest.steps == 0:
            return None
        step_totals = totals + tuple(totals[-1] + total for total in rest.step_totals)
        return ChainResult(steps=done + rest.steps, score=step_totals[-1], cleared=rest.cleared, final=rest.final,
                           step_cleared=(0,) * done + rest.step_cleared, step_totals=step_totals)

    def _correct_slipped(self, me: PlayerTracker) -> None:
        """13段目だけに置いた手が、途中の列で止まっていたと分かったら、知らせた値を1回だけ直す。

        始めは教わったとおりの値を知らせる。疑いがあるだけで隠すと、正しい値を連鎖の終わりまで出せない
        (2027-01-01: 16連鎖 127,260点を22秒間隠した)。ゲームの点数か、連鎖中に見えた盤面が、途中で止まった時の方とだけ
        合ったら、止まっていたとする。"""
        exp, counted = me.chain_expected, self._scores["self"].chain
        if self._sure is None or self._doubt or me.chain_before is None or exp is None or (exp.steps, exp.score) != self._sure:
            return
        if counted is not None and (counted.resumed or counted.replay is not None):
            return
        totals = tuple(counted.totals) if counted is not None else ()
        key = (me.chain_before, len(me.chain_seen), totals)
        if key == self._slip_key:
            return
        self._slip_key = key
        boards = self._slipped_boards(me.chain_before)
        if not boards:
            return
        seen = me.chain_seen
        fits = totals_fit(exp.step_totals, totals)
        found: dict[tuple[int, int], tuple[Board, ChainResult]] = {}
        for board in boards:
            result = simulate_chain(board)
            if totals_fit(result.step_totals, totals) and (not fits or self._only_second_seen(me.chain_before, board, seen)):
                found[result.steps, result.score] = board, result
        if len(found) != 1:
            return  # どこで止まったか決まらない。点数と合わなければ、外れとして扱う
        (value, (board, result)), = found.items()
        self._log(f"[{self._now:7.2f}s] 13段目に置いた手が途中の列で止まっていた: {self._sure[0]}連鎖 {self._sure[1]:,}点 → {value[0]}連鎖 {value[1]:,}点")
        me.chain_before, me.chain_expected = board, result
        self._sure = value
        self._self_fire = (*value, True)

    @staticmethod
    def _only_second_seen(first: Board, second: Board, seen: list[Board]) -> bool:
        """連鎖中に見えた盤面が、second から始めた時の段の後の盤面とだけ合うか(2つの見える所が違う段で比べる)。"""
        def steps(board: Board) -> list[Board]:
            out: list[Board] = []
            board = drop([row[:] for row in board])
            while (step := pop_step(board, len(out))) is not None:
                board = step[0]
                out.append(board)
            return out

        def visible(board: Board) -> tuple:
            return tuple(x for r in range(1, ROWS) for c, x in enumerate(board[r]) if (r, c) != (1, SPAWN_COL))

        one, two = ({visible(b) for b in steps(b0)} for b0 in (first, second))
        looked = {visible(b) for b in seen}
        return bool(looked & (two - one)) and not looked & (one - two)

    def _slipped_boards(self, before: Board) -> list[Board]:
        """13段目だけに置いた手が、横移動を逃して途中の列で止まっていた時の、発火直前の盤面。画面では見分けられない。
        (2026-12-31: 1列目と教わった緑が2列目にあり、12連鎖 74,540点を 73,750点と知らせた)"""
        out: list[Board] = []
        for turn, cells in self._hands.items():
            if self._exact is not None and turn != self._exact:
                continue  # 前の手の結果は、教わった盤面に入っている
            if len(cells) != 1:  # もう1個が見える手は、置いた所を確かめられる。両方が13段目の手も、教わったとおりとする
                continue
            ((r, c), color), = cells.items()
            if r != 0 or before[0][c] != color:
                continue
            step = 1 if c < SPAWN_COL else -1
            for stop in range(c + step, SPAWN_COL, step):
                if self._full_from.get(stop, turn + 1) > turn:
                    break  # その時は12段目が空いていた: 止まれば落ちて見えたはず
                board = [row[:] for row in before]
                board[0][c] = EMPTY
                later = any(n > turn and (0, stop) in hand for n, hand in self._hands.items())
                if board[0][stop] not in GAME_COLORS or later:  # 13段目は先に置いた方が残り、後のぷよはその上で消える
                    board[0][stop] = color
                out.append(board)
        return out

    def read(self, t: float, frame_bgr: np.ndarray, player: PlayerCalibration, origin: tuple[int, int]) -> None:
        """画面を1枚読んで、値を進める。"""
        self._now = t
        board = read_board(frame_bgr, player.geometry(), origin, banner_detector=self._detector)
        snap = Snapshot(t=t, cells=board.cells, next1=read_next(frame_bgr, player.next_rects[0], origin),
                        next2=read_next(frame_bgr, player.next_rects[1], origin),
                        pending_garbage=board.pending_garbage, eyeless_cells=board.eyeless_cells)
        if pair_known(snap.next1) and pair_known(snap.next2):
            self._last_seen = t
        elif t - self._last_seen > (LOST_IN_CHAIN_SEC if self.trackers["self"].chain_active else LOST_SEC):
            self.end(t)
            return
        self._check_new_game(t, {"self": snap})
        if board.banner_score >= ALL_CLEAR_BANNER_MIN_SCORE:
            self._all_clear_from_banner(t, "self")
        me = self.trackers["self"]
        self._lower_floating(me)
        self._hint(me)
        self._settled_before = [row[:] for row in me.settled]
        self._recent.append((t, snap.cells))
        # 出現の直後は、置いたのは1つ前の手。今の手がまだ届いていなくても、推測しない
        # (2026-12-31: 出現の33ms後に推測し、無い青を13段目に足して、13連鎖 95,740点を 8連鎖 39,960点と出した)
        me.placement_taught = (me.turn - 1 if me.settling else me.turn) in self._used
        self._teach_board(me)
        counted, active = self._scores["self"].chain, me.chain_active
        taught = (self._taught_after(me), self._taught_start(me)) if not active else (None, None)
        recent = list(me._recent_boards) if not active and counted is not None and counted.totals else []
        events = me.update(snap)
        if me.chain_active and not active:
            self._joined = None
            if not self._start_from_taught(me, *taught):
                self._join_chain(me, recent)
        self._note_take_in(me, events)
        events = events + self._same_turn(me, snap)
        me = self.trackers["self"]  # 新しい試合なら作り直している
        for ev in events:
            if ev.kind != "spawn_wait":
                self._log(f"[{t:7.2f}s] {ev.kind:12s} {ev.detail}")
            if ev.kind == "spawn":
                self._score_spawned("self", me)
            self._on_chain_event(t, "self", ev, me)
        self._note_full_columns(me)
        self._refine_chain("self")
        counted = self._scores["self"].chain
        before = (counted, len(counted.totals) if counted is not None else 0)
        self._update_score(t, frame_bgr, {"self": player}, origin)
        counted = self._scores["self"].chain
        if counted is not None and len(counted.totals) > (before[1] if counted is before[0] else 0):
            self._scored_at = t
        self._drop_shown_fire("self", t)
        self.tell()


class ChainWatch(QtCore.QThread):
    """window の画面を読み、sides の撃った連鎖を知らせる。start で始め、stop で止める(止めたら、もう始めない)。"""

    changed = QtCore.Signal(str, object)  # サイド, (連鎖数, 点数, 連鎖中か) か None(撃った連鎖は無い)
    failed = QtCore.Signal(str)  # 続けられなくなった理由

    def __init__(self, window: GameWindow, sides: list[str], log_path: Path | None) -> None:
        super().__init__()
        if not sides or len(set(sides)) != len(sides) or not set(sides) <= set(SIDES):
            raise ValueError(f"読むサイドが正しくありません: {sides}")
        self._window = window
        self._log_path = log_path
        self._writer: LogWriter | None = None
        reader = ScoreReader.load(config_dir() / SCORE_DIGITS_NAME)
        self._reads_score = reader is not None
        self._sides = {side: SideWatch(side, reader, self._log, i) for i, side in enumerate(sides)}
        self._sent: dict[str, Fire | None] = dict.fromkeys(sides)
        self._layout = layout_calibration(window)  # ウィンドウの大きさから計算した位置
        self._calibration = self._layout  # 今使っている位置(左の盤面が self_player)
        self._region = window.region()  # 画面から取る範囲。対局中は、読む盤面の周りだけにする
        self._placed: deque[tuple[str, int, Placement]] = deque()  # placed で受け取り、まだ読むスレッドに渡していない手
        self._boards: deque[tuple[str, int, Board]] = deque()  # board で受け取り、まだ渡していない盤面
        self._seek_at = 0.0
        self._stopping = threading.Event()
        self._begun = False
        self._holding = False

    # ---- 始める・止める ----

    def start(self, *args) -> None:  # noqa: ANN002
        if self._begun or self._stopping.is_set():
            return
        self._begun = True
        if self._log_path is not None:
            self._writer = LogWriter(Path(self._log_path))
        cv_threads.hold()
        self._holding = True
        super().start(*args)

    def stop(self) -> None:
        self._stopping.set()
        if self._begun and QtCore.QThread.currentThread() is not self:
            self.wait()
        if self._writer is not None:
            self._writer.stop()
        if self._holding:
            self._holding = False
            cv_threads.release()

    def placed(self, side: str, turn: int, cells: Sequence[Sequence]) -> None:
        """side が turn 手番(試合の最初の組ぷよが 0)の組ぷよを置く所を教える。着地する前に呼ぶ。どのスレッドから呼んでもよい。

        cells は置いた後のマス [(列, 段, 色), (列, 段, 色)]。列は左から 0〜5、段は下から 0〜12(12 が画面に見えない13段目)、
        色は R・G・B・Y・P。14段目に出て消えるぷよは入れない。置く所を変えた時は、同じ手番でもう一度呼ぶ。"""
        placement = read_placement(cells)
        if side in self._sides:
            self._placed.append((side, int(turn), placement))

    def board(self, side: str, turn: int, columns: Sequence[str]) -> None:
        """side に turn 手番(数え方は placed と同じ)の組ぷよが出た時の盤面を教える。どのスレッドから呼んでもよい。

        その組ぷよを置く前で、前の手の連鎖もおじゃまも終わった盤面を渡す。連鎖の途中の盤面は渡さない。
        columns は左の列から6つの文字列で、それぞれ下から上へ並べる(例: "RGB#")。色は R・G・B・Y・P、おじゃまは #。
        13段目まで入れる(1列は13文字まで)。発火直前の盤面は placed の手を置いて作るので、両方を渡す。"""
        cells = read_columns(columns)
        if side in self._sides:
            self._boards.append((side, int(turn), cells))

    def run(self) -> None:
        try:
            # 録画と同じ取り方(GPU から約2ms。使えなければ GDI)。GDI は 2560×1440 の対局中に 40〜57ms かかり、
            # 読む間隔が 60〜77ms に延びて連鎖を読み違えた(2026-12-31)。画像を写す間も、ほかのスレッドを止めない
            grabber = ScreenGrabber()
            try:
                self._loop(grabber)
            finally:
                grabber.close()
        except Exception as exc:  # noqa: BLE001
            self._log(f"続けられなくなりました:\n{traceback.format_exc()}")
            if not self._stopping.is_set():
                self.failed.emit(f"連鎖の点数を読めなくなりました: {exc}")

    def _loop(self, grabber: ScreenGrabber) -> None:
        w = self._window
        self._log(f"===== 連鎖の点数の読み取り {datetime.now().isoformat(timespec='seconds')} サイド={'・'.join(self._sides)} "
                  f"ウィンドウ=({w.left}, {w.top}) {w.width}×{w.height} 点数表示を読む={self._reads_score} "
                  f"点数の計算={'Rust' if chain_native.available() else 'Python'} "
                  f"画面の読み取り={'Rust' if vision_native.available() else 'Python'} "
                  f"追跡={'Rust' if tracker_native.available() else 'Python'} =====")
        t0 = time.perf_counter()
        stats, cpu_from, wall_from = TickStats(), time.thread_time(), t0
        while not self._stopping.is_set():
            started = time.perf_counter()
            r = self._region
            frame = grabber((r.left, r.top, r.width, r.height))
            grabbed = time.perf_counter()
            if self._stopping.is_set():
                return
            t = grabbed - t0
            self._step(t, frame)
            if not self._playing():
                self._stopping.wait(SEEK_INTERVAL_SEC)
                continue
            elapsed = time.perf_counter() - started
            report = stats.add(t, started, grabbed - started, elapsed)
            if report:
                cpu, wall = time.thread_time(), time.perf_counter()
                self._log(f"[{t:7.2f}s] {report} / このスレッドの CPU {(cpu - cpu_from) / (wall - wall_from):.2f}コア"
                          f" / 取り方 GPU {grabber.dxgi_grabs}回・GDI {grabber.mss_grabs}回")
                cpu_from, wall_from = cpu, wall
            if elapsed < TICK_INTERVAL_SEC:
                time.sleep(TICK_INTERVAL_SEC - elapsed)

    def _log(self, text: str) -> None:
        if self._writer is not None:
            self._writer.write(text)

    # ---- 1枚の画面 ----

    def _playing(self) -> bool:
        return any(s.playing for s in self._sides.values())

    def _player(self, side: str) -> PlayerCalibration:
        return self._calibration.self_player if side == "1p" else self._calibration.enemy_player

    def _step(self, t: float, frame_bgr: np.ndarray) -> None:
        """画面を1枚(self._region の範囲)読み、値が変わったサイドを知らせる。"""
        while self._placed:
            side, turn, cells = self._placed.popleft()
            self._sides[side].learn(turn, cells)
        while self._boards:
            side, turn, cells = self._boards.popleft()
            self._sides[side].learn_board(turn, cells)
        origin = (self._region.left, self._region.top)  # この1枚の範囲(下で次の範囲を変えることがある)
        if t >= self._seek_at and any(not s.playing or (not s.placed and s.puyos() <= PLACE_MAX_PUYOS) for s in self._sides.values()):
            self._seek_at = t + SEEK_INTERVAL_SEC
            self._seek(t, frame_bgr)
        was_playing = self._playing()
        for side, watch in self._sides.items():
            if watch.playing:
                watch.read(t, frame_bgr, self._player(side), origin)
        if any(s.lost_game for s in self._sides.values()):
            # 片方が負けたら試合は終わり。もう片方が全消しを持っていても、次の試合の検出を長く待たせない
            for watch in self._sides.values():
                watch.lost_game = False
                watch.trackers["self"].all_clear = False
        if was_playing and not self._playing():
            self._calibration, self._region = self._layout, self._window.region()
        for side, watch in self._sides.items():
            for value in watch.take_news() if watch.playing else [None]:
                if value != self._sent[side]:
                    self._sent[side] = value
                    self._log(f"{side} [{t:7.2f}s] 知らせる: {value}")
                    self.changed.emit(side, value)

    def _seek(self, t: float, frame_bgr: np.ndarray) -> None:
        """対局の盤面を探す。見つけたサイドは読み始め、対局の始めのうちは、見えた盤面の矩形に位置を合わせる。"""
        origin = (self._region.left, self._region.top)
        before, was_playing = self._calibration, self._playing()
        fitted = fit_to_image(before, frame_bgr, self._region)
        found = {"1p": (before.self_player, fitted.self_player), "2p": (before.enemy_player, fitted.enemy_player)}
        players = {side: old for side, (old, _new) in found.items()}
        for side, watch in self._sides.items():
            old, new = found[side]
            if not watch.playing:
                # 対局前の「VS」の画面では、設定の青い帯を組ぷよと読むことがあるので、ネクスト枠だけでは決めない
                visible = (all(pair_known(read_next(frame_bgr, rect, origin)) for rect in new.next_rects)
                           and (new is not old or watch.score_visible(frame_bgr, new, origin)))
                watch.seen = watch.seen + 1 if visible else 0
                if watch.seen < SEEK_FRAMES:
                    continue
                watch.begin(t)
            elif watch.placed:
                continue
            players[side] = new
            if new is not old:
                watch.placed = True
                (x0, y0), _, (x1, y1), _ = new.board_quad
                self._log(f"{side} [{t:7.2f}s] 盤面の位置を合わせた: x={x0:.0f} y={y0:.0f} 幅={x1 - x0:.0f} 高さ={y1 - y0:.0f}")
        if not self._playing():
            return
        self._calibration = CalibrationResult(self_player=players["1p"], enemy_player=players["2p"])
        if not was_playing:
            # まだ始まっていないサイドも、同じ画像で見えた位置の周りを取っておく
            self._region = self._board_region([new for side, (_old, new) in found.items() if side in self._sides])

    def _board_region(self, players: list[PlayerCalibration]) -> CaptureRegion:
        """players の盤面・ネクスト枠・点数欄を余白付きで含む範囲(ウィンドウの中だけ)。"""
        w = self._window
        boxes = [box for p in players for box in (p.geometry().bounding_box(), *p.next_rects, p.score_box())]
        margin = round(max(p.board_quad[1][0] - p.board_quad[0][0] for p in players) * REGION_MARGIN)
        left = max(w.left, min(b[0] for b in boxes) - margin)
        top = max(w.top, min(b[1] for b in boxes) - margin)
        right = min(w.left + w.width, max(b[0] + b[2] for b in boxes) + margin)
        bottom = min(w.top + w.height, max(b[1] + b[3] for b in boxes) + margin)
        return CaptureRegion(left=left, top=top, width=right - left, height=bottom - top)

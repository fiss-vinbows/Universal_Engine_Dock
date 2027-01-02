"""AssistWorker._tick_once()の状態遷移ロジックのテスト。

ホールド振動防止(disallow_hold)、新規スポーン検知(significant_change)、
ポーリング間隔制御といった、これまで実機でしか検証できていなかった
複雑な状態遷移を、recognize()とColdClearClientをモック化して検証する。
「ホールドを提示する枠問題」「提案が2通り見える」等、過去に実機で
報告された不具合の多くがこのロジックに起因していたため、回帰保護として
重要度が高い。
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6 import QtWidgets

from tests.tetris.steady_ticks import setUpModule, ticks_for  # noqa: E402,F401
from uedock.games.tetris.worker import (
    RECOGNITION_FAILURE_RESET_SEC,
    AssistWorker,
    RecognitionResult,
    _turn_key,
)
from uedock.games.tetris.capture.calibrate import CalibrationResult
from uedock.games.tetris.engine.board_state import BoardState
from uedock.games.tetris.engine.cold_clear_client import ColdClearMove

# PySide6のシグナル/スロット機構にはQCoreApplicationのインスタンスが必要。
_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


def _make_calibration() -> CalibrationResult:
    return CalibrationResult(
        board_origin_x=0,
        board_origin_y=0,
        board_width=580,
        board_height=1160,
        cell_size=58,
        board_cols=10,
        board_rows=20,
        hold_rect=(0, 0, 148, 88),
        next_rects=[(0, 0, 154, 90)] * 5,
    )


def _recognition(
    current_piece: str = "T",
    current_piece_min_row: int = 0,
    hold_piece: str | None = None,
    hold_known: bool = True,
    next_queue: tuple[str, ...] = ("O", "L", "J", "S", "Z"),
    next_slots_raw: tuple[str | None, ...] | None = None,
    filled_cells: tuple[tuple[int, int], ...] = (),
    settled_top_row: int = 20,
    raw_settled_top_row: int | None = None,
    pending_cells: tuple[tuple[int, int], ...] = (),
    pending_color_cells: tuple[tuple[int, int], ...] = (),
) -> RecognitionResult:
    board = BoardState()
    for r, c in filled_cells:
        board.grid[r][c] = "X"
    pending_grid: list[list[tuple[str | None, float] | None]] = [[None] * board.width for _ in range(board.height)]
    for r, c in pending_cells:
        pending_grid[r][c] = (None, 0.0)  # 「空」への変化を確かめている保留状態
    for r, c in pending_color_cells:
        pending_grid[r][c] = ("O", 0.0)  # 別の色への変化を確かめている保留状態(占有は不変)
    if next_slots_raw is None:
        # next_queueをそのまま5枠(欠番はNone)に展開する。認識失敗枠を
        # 意図的に挟みたいテストはnext_slots_rawを明示的に渡すこと。
        next_slots_raw = tuple(next_queue[i] if i < len(next_queue) else None for i in range(5))
    return RecognitionResult(
        current_piece=current_piece,
        current_piece_min_row=current_piece_min_row,
        hold_piece=hold_piece,
        hold_known=hold_known,
        next_queue=next_queue,
        next_slots_raw=next_slots_raw,
        board=board,
        board_key=tuple(tuple(row) for row in board.grid),
        settled_top_row=settled_top_row,
        raw_settled_top_row=raw_settled_top_row if raw_settled_top_row is not None else settled_top_row,
        pending_grid=pending_grid,
    )


def _move(
    piece: str,
    use_hold: bool = False,
    landing_cells: list[tuple[int, int]] | None = None,
) -> ColdClearMove:
    return ColdClearMove(
        use_hold=use_hold,
        piece=piece,
        landing_cells=landing_cells if landing_cells is not None else [(19, 0)],
        nodes=100,
        nps=1000.0,
        placement={"location": {"type": piece, "orientation": "north", "x": 1, "y": 0}, "spin": "none"},
    )


class TestAssistWorkerTickOnce(unittest.TestCase):
    def setUp(self) -> None:
        self.cold_clear = MagicMock()
        self.worker = AssistWorker(_make_calibration(), self.cold_clear, debug_log_path=None)
        self.received_draw_data: list[object] = []
        self.worker.draw_data_ready.connect(self.received_draw_data.append)

    def test_new_spawn_calls_start_thinking_and_emits_suggestion(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        _, kwargs = self.cold_clear.start_thinking.call_args
        self.assertFalse(kwargs.get("disallow_hold", False))
        self.assertEqual(len(self.received_draw_data), 1)
        self.assertEqual(self.received_draw_data[0].piece, "T")

    def test_same_piece_without_poll_interval_elapsed_does_not_call_start_thinking_again(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())  # 1回目: 新規スポーン
            self.cold_clear.start_thinking.reset_mock()
            self.worker._tick_once(capture=MagicMock())  # 2回目: 同じミノ、変化なし

        # 同じミノを操作中は、ミノがスポーンした時にしかstart_thinkingを
        # 呼ばない(継続思考を無駄にリセットしないため)。
        self.cold_clear.start_thinking.assert_not_called()

    def test_hold_right_after_a_hold_operation_disallows_hold_again(self) -> None:
        # シナリオ: ミノAが来てBをホールド(hold_piece: None→A)し、
        # 次にミノBが操作対象になる。この直後のtickではdisallow_hold=Trueに
        # なるべき(ホールドの振動を防ぐため)。
        self.cold_clear.poll_suggestion.return_value = _move("A2")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1", hold_piece=None)):
            self.worker._tick_once(capture=MagicMock())  # 初回: hold_piece=None(UNKNOWNから変化なし)

        self.cold_clear.start_thinking.reset_mock()
        with patch(
            "uedock.games.tetris.worker.recognize",
            # holdが空から埋まる初回のホールドは、通常スポーンと同じく
            # NEXTキューを消費する(ゲームルール上、空のholdへの初回投入だけは
            # 通常スポーンと区別がつかないため)。next_advancedを発火させる
            # ため、next_queueも進める。
            return_value=_recognition(current_piece="B1", hold_piece="A1", next_queue=("L", "J", "S")),
        ):
            self.worker._tick_once(capture=MagicMock())  # ホールド直後: hold_pieceがNone->A1に変化

        _, kwargs = self.cold_clear.start_thinking.call_args
        self.assertTrue(kwargs.get("disallow_hold", False))

    def test_hold_swap_without_next_advance_rethinks_the_swapped_position_immediately(self) -> None:
        # 以前は「ホールド交換はsignificant_
        # changeを発火させず、既存の提案が表示され続けるので正しい」として
        # start_thinkingを呼ばなかった。しかしCold Clear 2は交換前の局面を
        # 考え続けるため、その結果は手番照合で棄却され続け(交換19回に対し
        # 棄却57件=毎回きっかり3件)、3tick連続の食い違いで初めて思考を
        # やり直していた。交換を反映した時点で、交換後の局面(操作ミノ=
        # 元のHOLD、HOLD使用済み)を即座に渡し直すこと。
        same_next_queue = ("Z", "T", "L")
        self.cold_clear.poll_suggestion.return_value = _move("O")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="O", hold_piece="I", next_queue=same_next_queue),
        ):
            self.worker._tick_once(capture=MagicMock())  # 初回: hold=Iで確定

        self.cold_clear.start_thinking.reset_mock()
        with patch(
            "uedock.games.tetris.worker.recognize",
            # 本物のホールド操作でcurrentがI(=直前のhold)に変化。
            # NEXTキューは変化なし(ホールドはキューを消費しないため)。
            return_value=_recognition(current_piece="I", hold_piece="O", next_queue=same_next_queue),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        args, kwargs = self.cold_clear.start_thinking.call_args
        self.assertEqual(args[1], "I", "交換後の操作ミノで要求していない")
        self.assertEqual(args[2], "O", "交換後のHOLDで要求していない")
        self.assertTrue(kwargs.get("disallow_hold"), "交換後はHOLD使用済みのはず")
        # 手番キーも交換後の局面に更新され、以降の結果が棄却されないこと。
        self.assertEqual(self.worker._thinking_turn_key, ("I", "O", same_next_queue))

    def test_new_spawn_without_swap_trusts_fresh_hold_reading(self) -> None:
        # 実機動画(タイムスタンプ付き録画)で確認された不具合の回帰テスト:
        # たまたま同じ形のミノが連続スポーンし(7-bagの袋境界をまたいで
        # 同じ種類が連続することはあり得る)、かつその間に本当にホールドが
        # 使われていた場合、current_pieceの見た目だけでは「新規スポーン」
        # と判定できても「ホールドスワップ」とまでは判定できない
        # (current_pieceがholdの直前の値と一致しないため)。この場合、
        # HOLD欄の画像判定は静止画像でありスワップ直後の切り替え
        # アニメーションのような一時的な乱れがないため、正しく機能して
        # いることを直接確認した。それにも関わらず「スワップと確実に
        # 判定できない場合はholdを前回値のまま変化なしとみなす」実装だと、
        # 正しく読み取れている新しいhold値を誤って古い値で上書きして
        # しまっていた。スワップと確実に判定できるケース以外は、常に
        # HOLD欄の画像判定を信じるべき。
        self.cold_clear.poll_suggestion.return_value = _move("J")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", hold_piece="L", next_queue=("Z", "T", "L")),
        ):
            self.worker._tick_once(capture=MagicMock())  # 初回: hold=Lで確定

        self.cold_clear.start_thinking.reset_mock()
        new_recognition = _recognition(
            # 新規スポーン(next_prefixの変化で検知)だが、たまたま同じ
            # "J"の形が連続。hold欄は本物のホールド操作で正しく"J"に
            # 変化している(この場合、直前のholdがLでcurrentがJなので、
            # current==old_holdではなくスワップとは確実に判定できない)。
            current_piece="J", hold_piece="J", next_queue=("T", "L", "S"),
        )
        # next_prefix_changedは2tick連続確認のデバウンスを
        # 経るようになったため、同じ新しいnext_prefixを2回連続で与える。
        with patch("uedock.games.tetris.worker.recognize", return_value=new_recognition):
            self.worker._tick_once(capture=MagicMock())  # 1tick目: まだ確定しない(保留)
        with patch("uedock.games.tetris.worker.recognize", return_value=new_recognition):
            self.worker._tick_once(capture=MagicMock())  # 2tick連続で確定

        args = self.cold_clear.start_thinking.call_args.args
        self.assertEqual(args[2], "J")  # 前回値"L"ではなく、正しく読み取れた"J"
        self.assertEqual(self.worker._prev_hold_piece, "J")

    def test_hold_piece_noise_during_same_piece_is_ignored(self) -> None:
        # 実機ログで確認された不具合の回帰テスト: ホールドは現在操作中
        # ミノとの入れ替えでしか変化しないというゲームルール上、同じミノを
        # 操作中にHOLD欄の認識結果が変わることはあり得ない。以前はこれを
        # 「認識が一瞬ブレて後から訂正された」とみなしCold Clear 2への
        # 再送信で"訂正"していたが、この前提自体が誤りだった: current
        # picture(操作中ミノ)を確定的な手がかりとして使えるにも関わらず
        # HOLD欄の画像判定を信じ直すと、逆に本物のノイズをそのまま
        # 採用してしまう。同じミノを操作中のHOLD欄の変化は
        # 常にノイズとして無視し、start_thinking自体を呼ばないべき。
        self.cold_clear.poll_suggestion.return_value = _move("A2")
        # 時刻は全tickで固定する。最後のtickだけ1000.0秒に固定していたため、
        # PCの起動から1000秒未満(実時刻<1000)だと最後のtickが「未来」になり、
        # タイムアウト保険が発火してstart_thinkingが呼ばれる(テストの不備)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1", hold_piece=None)):
                self.worker._tick_once(capture=MagicMock())  # 初回: hold=None

            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="B1", hold_piece="A1"),
            ):
                self.worker._tick_once(capture=MagicMock())  # ホールド直後: disallow_hold=Trueで確定

        self.cold_clear.start_thinking.reset_mock()
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                # 同じB1を操作中なのにHOLD欄の認識が一瞬ブレる(ノイズ)
                return_value=_recognition(current_piece="B1", hold_piece="NOISE"),
            ):
                self.worker._tick_once(capture=MagicMock())

        # currentが変わっていない以上、ホールドの変化はゲームルール上
        # あり得ないノイズなので、再送信自体が起きないべき。
        self.cold_clear.start_thinking.assert_not_called()

    def test_next_advance_alone_triggers_significant_change(self) -> None:
        # current_pieceの見た目(落下中のミノの
        # 形状マッチング結果)が変わらなくても、ネクスト欄5枠のうち
        # 認識できている枠が変化していれば、それだけで新規スポーンとして
        # 検知すべき(7-bagで同じミノ種が連続する場合でも確実に検知できる)。
        # 5枠すべてが正しく認識できていれば、1tickの変化で即座に確定する
        # (2tickの確認待ちは不要。ネクストキューは新規スポーン時にしか
        # 動かないというルールを直接の根拠とするため)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("L", "J", "S", "Z", "I")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()

    def test_unrecognized_next_slot_is_pending_and_does_not_block_or_falsely_trigger(self) -> None:
        # ネクスト欄5枠のうち認識できなかった
        # 枠(None)は「保留」として比較対象から除外すべきで、(1)他の枠に
        # 変化がなければ誤って新規スポーン扱いにしてはいけない、(2)後の
        # tickでその枠が認識できるようになれば、変化なしとして確定値に
        # 反映されるべき(退行はせず前進のみ)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        # 1枠目(O)だけが認識失敗(None)。残り4枠は変化なし。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                next_queue=("L", "J", "S", "Z"),
                next_slots_raw=(None, "L", "J", "S", "Z"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        # 保留枠があるだけで、他の枠は変化していないため新規スポーンでは
        # ないと判定されるべき。
        self.cold_clear.start_thinking.assert_not_called()

    def test_next_advance_detected_even_when_one_slot_stays_unrecognized(self) -> None:
        # ネクスト欄5枠のうち1〜2枠が
        # 認識できなくても、残りの枠だけで新規スポーンを正しく検知できる
        # べき(5枠中2枠以上さえ認識できていれば、1つの誤読・認識失敗が
        # そのまま誤判定に直結しない)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        # ("O","L","J","S","Z")が1つ進んで("L","J","S","Z",新規)になった状態。
        # 3枠目と5枠目は認識失敗(None)だが、読めた3枠が「1つ進んだ」で
        # 矛盾なく説明できるので検知できるべき。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                next_queue=("L", "J", "Z"),
                next_slots_raw=("L", "J", None, "Z", None),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()

    def test_single_misread_slot_does_not_advance_the_queue(self) -> None:
        # 実機の回帰テスト: 「読めた枠のどれか1つでも前回と違えば進行」と
        # みなしていたため、1枠の誤読がそのまま1手の進行として記録されて
        # いた。確定値は自分自身を基準に更新されるため、一度ずれると元に
        # 戻らず累積する。実機ではnext_advancedが168回/分(通常の3〜5倍)
        # 発火し、ずれた履歴から求めた操作ミノでAIへ質問→棄却→再同期→
        # 再計算という高速振動になっていた。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())
            # 2回目の観測で基準を確定させる(1回だけの基準は暫定。残課題2-2)。
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        # 3枠目だけが誤読されている(他の4枠は前回と同じ=進んでいない)。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                next_queue=("O", "L", "Z", "S", "Z"),
                next_slots_raw=("O", "L", "Z", "S", "Z"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()
        self.assertEqual(
            self.worker._confirmed_next_slots,
            ("O", "L", "J", "S", "Z"),
            "1枠の誤読で確定値がずれている",
        )

    def test_mid_transition_reading_does_not_start_a_cascade(self) -> None:
        # 実機で起きた高速振動の回帰テスト。ネクスト欄の各枠は同時に更新
        # されるとは限らず、1枠だけ先に新しい値になった「遷移途中」の画像が
        # 撮れることがある。旧規則(1枠でも違えば進行)はこれを進行とみなし、
        # 確定値を1つずらしてしまう。確定値は自分自身を基準に更新されるため
        # 一度ずれると元に戻らず、以降は毎フレーム「違う」と判定されて
        # 進行が連鎖する。実機の録画では、真の進行131回に対して旧規則は
        # 2836回も進行と判定していた。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())
            # 2回目の観測で基準を確定させる(1回だけの基準は暫定。残課題2-2)。
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        # 1枠目だけが次の値("L")に変わり、残りはまだ古いままの遷移途中。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                next_queue=("L", "L", "J", "S", "Z"),
                next_slots_raw=("L", "L", "J", "S", "Z"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()
        self.assertEqual(self.worker._confirmed_next_slots, ("O", "L", "J", "S", "Z"))

        # 全枠が更新された正しい画像が来たら、そこで初めて1つ進んだと判定する。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                next_queue=("L", "J", "S", "Z", "T"),
                next_slots_raw=("L", "J", "S", "Z", "T"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(self.worker._confirmed_next_slots, ("L", "J", "S", "Z", "T"))

    def test_misread_first_frame_is_replaced_instead_of_blocking_progress(self) -> None:
        # 支援モード開始直後の最初の1枚が
        # ('J','O','S','T','L')と読まれたが、実際は('O','S','T','Z','L')
        # だった。以前は最初の1枚を無検証で基準にしていたため、L/Zの1枠の
        # 食い違いでどの移動量でも説明できず、再アンカー(15tick)まで
        # 進行が止まり、2手目の提案が出なかった。1回だけの基準は暫定とし、
        # 整合しない観測が来たら待たずに差し替えること。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        misread = ("J", "O", "S", "T", "L")
        actual = ("O", "S", "T", "Z", "L")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=misread, next_slots_raw=misread),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, misread)

        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=actual, next_slots_raw=actual),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, actual, "誤読した初回の基準が残っている")

        # 差し替えた基準も暫定: 同じ観測がもう一度来て確定する。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=actual, next_slots_raw=actual),
        ):
            self.worker._tick_once(capture=MagicMock())

        # ここでJを置き、NEXTが1つ進む。2手目(O)の提案が待たずに出ること。
        self.cold_clear.start_thinking.reset_mock()
        advanced = ("S", "T", "Z", "L", "I")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece=None, next_queue=advanced, next_slots_raw=advanced),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(self.worker._last_current_piece, "O", "2手目の操作ミノが履歴から決まっていない")
        self.assertEqual(self.worker._confirmed_next_slots, advanced)

    def test_persistent_single_slot_misread_is_corrected_instead_of_blocking_progress(self) -> None:
        # ゲーム開始のカウントダウン
        # 表示がNEXT5枠目に重なり、5枠目が数秒間一貫して「L」と誤読された
        # (実際はT)。同じ誤読が続くため「別の観測との一致」では除外できず、
        # 基準('J','L','S','I','L')が確定してしまう。Jがスポーンして
        # ('L','S','I','T','Z')が観測されると、移動量1でL/Tの1枠だけが
        # 矛盾し、不一致ゼロを要求する推定はどの移動量も返せず、再アンカー
        # まで進行が止まった。1枠だけの矛盾が2tick続いたら基準のその枠を
        # 置き換え、進行を判定すること。
        self.cold_clear.poll_suggestion.return_value = _move("J")
        misread = ("J", "L", "S", "I", "L")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=misread, next_slots_raw=misread),
        ):
            for _ in range(3):  # カウントダウン中: 同じ誤読が続いて確定する
                self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, misread)

        self.cold_clear.start_thinking.reset_mock()
        spawned = ("L", "S", "I", "T", "Z")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece=None, next_queue=spawned, next_slots_raw=spawned),
        ):
            self.worker._tick_once(capture=MagicMock())  # 1回目: 矛盾を控える
            self.assertEqual(self.worker._confirmed_next_slots, misread)
            self.worker._tick_once(capture=MagicMock())  # 2回目: 5枠目を補正して進行

        self.assertEqual(self.worker._confirmed_next_slots, spawned, "5枠目の誤読が補正されていない")
        self.assertEqual(self.worker._last_current_piece, "J", "進行後の操作ミノが履歴から決まっていない")
        self.cold_clear.start_thinking.assert_called_once()

    def test_single_frame_conflict_does_not_rewrite_the_baseline(self) -> None:
        # 矛盾が1tickで消える(遷移途中の画像)場合は基準を書き換えない。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        stable = ("O", "L", "J", "S", "Z")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=stable, next_slots_raw=stable),
        ):
            self.worker._tick_once(capture=MagicMock())
            self.worker._tick_once(capture=MagicMock())

        transitional = ("L", "L", "J", "S", "Z")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=transitional, next_slots_raw=transitional),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, stable)

        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=stable, next_slots_raw=stable),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, stable)
        self.assertEqual(self.worker._next_slot_conflict.count, 0)

    def test_confirmed_baseline_is_not_replaced_by_a_single_inconsistent_frame(self) -> None:
        # 差し替えは暫定の基準に限る。確定済みの基準は、1枚の整合しない
        # 観測(遷移途中の画像など)では動かさない(高速振動の再発防止)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        stable = ("O", "L", "J", "S", "Z")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=stable, next_slots_raw=stable),
        ):
            self.worker._tick_once(capture=MagicMock())
            self.worker._tick_once(capture=MagicMock())  # 確定

        inconsistent = ("I", "T", "O", "J", "L")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=inconsistent, next_slots_raw=inconsistent),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._confirmed_next_slots, stable)

    def test_sustained_undecided_reanchors_the_next_history(self) -> None:
        # 確定値は自分自身を基準に更新されるため、_MAX_NEXT_SHIFTを超えて
        # 進んでしまうと自力では復帰できない。判断できない状態が続いたら、
        # 今読めている並びを新しい基準として取り直すこと。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S", "Z")),
        ):
            self.worker._tick_once(capture=MagicMock())

        # どの移動量でも説明できない並び(=大きくずれた状態)が続く
        far = ("I", "T", "O", "J", "L")
        for _ in range(ticks_for(AssistWorker.NEXT_REANCHOR_SEC)):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", next_queue=far, next_slots_raw=far),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.worker._confirmed_next_slots, far, "NEXT履歴が復帰できていない")
        # 何手進んだか分からないので、操作ミノは履歴から決めない
        self.assertIsNone(self.worker._expected_current_piece)

    def test_first_suggestion_for_a_new_piece_is_committed_immediately(self) -> None:
        # 新規スポーン直後の最初の提案は反応の遅れを避けるため無条件で採用する。
        # ホールド提案なので、提案されるミノはHOLDに実在している必要がある
        # (実在しないミノの提案は_available_pieces検証で棄却されるため)。
        self.cold_clear.poll_suggestion.return_value = _move("A2", use_hold=True)
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="A1", hold_piece="A2"),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 1)
        self.assertTrue(self.received_draw_data[0].use_hold)

    def test_single_hold_reversal_from_shallow_search_is_suppressed(self) -> None:
        # 実機ログで確認された不具合の回帰テスト: 探索が浅い段階でuse_holdの
        # 結論が一時的に覆っても、その1回だけでは切り替えず、確定済みの
        # 提案を維持すべき(ユーザーがその都度追従すると「ホールドを行ったり
        # 来たりする」振動につながるため)。
        self.cold_clear.poll_suggestion.return_value = _move("A1", use_hold=False)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1")):
                self.worker._tick_once(capture=MagicMock())  # 初回確定: use_hold=False

        # 同じミノを操作中、探索が浅い段階でuse_hold=Trueに一時的に覆る
        # (POLL_INTERVAL_SEC=0.1は超えるがSTALE_DRAW_DATA_TIMEOUT_SEC=0.8
        # 未満の現実的な間隔にする)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.15):
            self.cold_clear.poll_suggestion.return_value = _move("B", use_hold=True)
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1")):
                self.worker._tick_once(capture=MagicMock())

        # pollは実際に行われた(単にポーリング間隔で弾かれたのではない)ことを確認した上で、
        # 1回だけの逆転では表示が更新されないはず(受信リストに追加なし)。
        self.cold_clear.poll_suggestion.assert_called()
        self.assertEqual(len(self.received_draw_data), 1)
        self.assertFalse(self.received_draw_data[0].use_hold)

    def test_placement_never_changes_within_the_same_turn(self) -> None:
        # 仕様「提示した配置は、実際にミノを置くまで変更しない」の回帰テスト。
        # 以前は「最初の提案から0.4秒(SUGGESTION_LOCK_SEC)は無視し、以降は
        # 2回連続で同じ新配置が来たら切り替える」という時間ベースの近似
        # だったが、Cold Clear 2の深い探索結果は1秒前後してから届くため、
        # ロックが切れた後に配置が入れ替わる「提案の振動」が実機ログで
        # 確認された(17:47:42、同一局面のまま piece=Z use_hold=True
        # nodes=14188 → piece=S use_hold=False nodes=648201)。手番が
        # 変わるまでは、何回連続で新しい配置が来ても切り替えないこと。
        self.cold_clear.poll_suggestion.return_value = _move("A1", use_hold=False)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1")):
                self.worker._tick_once(capture=MagicMock())  # 初回確定

        # 探索が深まって別の配置が何度届いても、同じ手番の間は無視する。
        self.cold_clear.poll_suggestion.return_value = _move("A1", use_hold=False, landing_cells=[(19, 5)])
        # STALE_DRAW_DATA_TIMEOUT_SECを超えると別の保険が働くため、その範囲内で検証する。
        for elapsed in (0.15, 0.30, 0.55, 0.75):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0 + elapsed):
                with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1")):
                    self.worker._tick_once(capture=MagicMock())

        self.cold_clear.poll_suggestion.assert_called()
        self.assertEqual(len(self.received_draw_data), 1)

    def test_new_turn_allows_a_new_placement(self) -> None:
        # 「置くまで変更しない」は手番の中の話であり、次のミノに進んだら
        # 当然新しい配置を提示できること(永久に固まってしまわないこと)。
        self.cold_clear.poll_suggestion.return_value = _move("A1", use_hold=False)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A1")):
                self.worker._tick_once(capture=MagicMock())

        # ネクストが進んで次の手番になる。新しい操作ミノはNEXTの窓から
        # 出ていった"O"(既定のnext_queueの先頭)になる。
        next_queue = ("L", "J", "S", "Z", "I")
        self.cold_clear.poll_suggestion.return_value = _move("O", use_hold=False, landing_cells=[(19, 5)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="A2", next_queue=next_queue),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 2)
        self.assertEqual(self.received_draw_data[-1].landing_cells, [(19, 5)])

    def test_single_landing_position_change_with_same_use_hold_is_suppressed(self) -> None:
        # 実機ログで確認された不具合の回帰テスト: use_holdは同じ(False)の
        # ままでも、探索が浅い段階と深まった段階とで着地位置(landing_cells)
        # 自体が大きく変わることがあった(例: 同じOミノに対し列8-9→列5-6→
        # また列8-9、という往復)。ユーザーが提示された通りに操作し始めた
        # 直後にこの切り替えが起きると「操作の途中で梯子を外される」体験
        # になるため、use_holdが同じでも着地位置が変わる場合は1回きりの
        # 変化を無視すべき。
        self.cold_clear.poll_suggestion.return_value = _move(
            "O", use_hold=False, landing_cells=[(19, 8), (19, 9), (18, 8), (18, 9)]
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O")):
                self.worker._tick_once(capture=MagicMock())  # 初回確定: 列8-9

        self.received_draw_data.clear()
        # 探索が進み、同じuse_hold=Falseのまま着地位置が列5-6に変わる
        self.cold_clear.poll_suggestion.return_value = _move(
            "O", use_hold=False, landing_cells=[(19, 5), (19, 6), (18, 5), (18, 6)]
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.15):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O")):
                self.worker._tick_once(capture=MagicMock())

        # 1回だけの位置変化では表示が更新されないはず
        self.assertEqual(len(self.received_draw_data), 0)

    def test_landing_position_never_changes_within_the_same_turn(self) -> None:
        # 着地位置についても「置くまで変更しない」こと。探索が深まって
        # 別の列が最善になっても、同じ手番の間は最初の提示を維持する
        # (操作の途中で梯子を外さないため)。
        self.cold_clear.poll_suggestion.return_value = _move(
            "O", use_hold=False, landing_cells=[(19, 8), (19, 9), (18, 8), (18, 9)]
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O")):
                self.worker._tick_once(capture=MagicMock())  # 初回確定: 列8-9

        new_cells = [(19, 5), (19, 6), (18, 5), (18, 6)]
        self.cold_clear.poll_suggestion.return_value = _move("O", use_hold=False, landing_cells=new_cells)
        for elapsed in (0.15, 0.30, 0.55, 0.75):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0 + elapsed):
                with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O")):
                    self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 1)
        self.assertEqual(
            self.received_draw_data[0].landing_cells, [(19, 8), (19, 9), (18, 8), (18, 9)]
        )

    def test_current_piece_is_taken_from_next_history_not_the_spawn_frame_image(self) -> None:
        # 実機ログの回帰テスト: next_advancedが発火するtickでは、直前に固定
        # したミノがまだ着地済み領域に取り込まれておらず、画像認識が
        # それを操作中ミノとして返す(49回中15回で発生、うち87%が直前の手番の
        # ミノだった)。この誤った局面でCold Clear 2に質問すると以降の結果が
        # 全て棄却され、提案が出なくなる。NEXTの窓から出ていったミノを
        # 操作ミノとして使うこと。
        self.cold_clear.poll_suggestion.return_value = _move("O")
        # 初回tickでNEXT履歴の基準を作る(next_queueの既定は("O","L","J","S","Z"))
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        # 次のスポーン。画像は直前のミノ"T"を返し続けるが、NEXTは進んでいる
        # ので、実際の操作ミノは窓から出ていった"O"であるべき。
        self.cold_clear.start_thinking.reset_mock()
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("L", "J", "S", "Z", "I")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        args = self.cold_clear.start_thinking.call_args[0]
        self.assertEqual(args[1], "O", f"画像の'T'ではなくNEXT履歴の'O'を使うべき: {args[1]}")

    def test_persistent_disagreement_resyncs_to_the_image(self) -> None:
        # NEXT履歴を優先しても、履歴側が取りこぼす可能性(ホールドの見落とし
        # 等)は残る。画像と長く食い違い続けたら画面を正として同期し直し、
        # 間違った局面の提案を出し続けないこと。
        self.cold_clear.poll_suggestion.return_value = _move("O")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("L", "J", "S", "Z", "I")),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_current_piece, "O")

        # 画像が"T"だと言い続ける(=履歴側がずれている)
        self.cold_clear.start_thinking.reset_mock()
        for _ in range(ticks_for(AssistWorker.CURRENT_PIECE_DESYNC_SEC)):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", next_queue=("L", "J", "S", "Z", "I")),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.worker._last_current_piece, "T")
        self.cold_clear.start_thinking.assert_called()

    def test_suggestion_for_an_unavailable_piece_is_rejected(self) -> None:
        # 手番の照合をすり抜けた場合の保険: 提案されたミノが操作中でも
        # HOLDでもなければ、その配置は現在の局面では実行できない。
        self.cold_clear.poll_suggestion.return_value = _move("Z", use_hold=True)
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", hold_piece="O", next_queue=("S", "L", "J", "I", "T")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 0)

    def test_storing_into_empty_hold_keeps_the_displayed_placement(self) -> None:
        # 初手で「ホールドしてZを置く」を提示。
        # 利用者がホールドするとHOLDが空→SになりNEXTが1つ進むが、これは
        # 固定ではなく同じ手番の途中である。以前はnext_advancedだけで
        # 提示済み配置を解除していたため、ホールド直後に届いた別の配置へ
        # 差し替わり、初手で提示が振動した。空HOLDへの格納では解除しないこと。
        self.cold_clear.poll_suggestion.return_value = _move("Z", use_hold=True, landing_cells=[(19, 0)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="S", hold_piece=None, next_queue=("Z", "J", "O", "I", "T")),
            ):
                self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.received_draw_data[-1].landing_cells, [(19, 0)])

        # ホールド: HOLD=S、Zが操作ミノに、NEXTが1つ進む。AIは別の配置を返す。
        self.cold_clear.poll_suggestion.return_value = _move("Z", use_hold=False, landing_cells=[(19, 6)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="Z", hold_piece="S", next_queue=("J", "O", "I", "T", "L")),
            ):
                self.worker._tick_once(capture=MagicMock())
        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(shown[-1].landing_cells, [(19, 0)], "空HOLDへの格納で提示が差し替わっている")

    def test_hold_swap_from_empty_hold_uses_the_first_next_piece(self) -> None:
        # HOLDが空の状態でホールドすると、NEXTの先頭が操作ミノになる。
        # そのミノの提案は「実行可能」として扱うこと(過剰に棄却しない)。
        self.cold_clear.poll_suggestion.return_value = _move("S", use_hold=True)
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", hold_piece=None, next_queue=("S", "L", "J", "I", "T")),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 1)
        self.assertEqual(self.received_draw_data[0].piece, "S")

    def test_hold_piece_flip_during_same_piece_does_not_resend(self) -> None:
        # 上のテストと同種の回帰テスト: 同じミノを操作中にHOLD欄の
        # 認識結果だけが変わっても(ゲームルール上あり得ない)、
        # start_thinkingへの再送信は起こさず、直前に確定していたhold値
        # (この場合はZ)を保持し続けるべき。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="Z"),
            ):
                self.worker._tick_once(capture=MagicMock())  # 新規スポーン: hold=Z

        self.cold_clear.start_thinking.reset_mock()
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="L"),
            ):
                self.worker._tick_once(capture=MagicMock())  # 同じミノなのにhold=Lに変化(認識ノイズ)

        self.cold_clear.start_thinking.assert_not_called()
        self.assertEqual(self.worker._prev_hold_piece, "Z")

    def test_persistent_turn_key_mismatch_rethinks_without_waiting_for_the_timeout(self) -> None:
        # 実機ログの回帰テスト: 手番キーが食い違っている間、Cold Clear 2は
        # 古い局面を考え続けるため何を返しても棄却され、以前は
        # MAX_SIGNIFICANT_CHANGE_SILENCE_SECのタイムアウト保険が発火する
        # まで提案が出なかった(「提案が遅い」の直接の原因)。食い違いが
        # 続いたら保険を待たずに現在の局面で思考をやり直すこと。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="Z"),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.reset_mock()
        # HOLDが変わった状態が続く(=要求時の局面と食い違い続ける)
        for i in range(ticks_for(AssistWorker.TURN_KEY_MISMATCH_RETHINK_SEC)):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + i * 0.15):
                with patch(
                    "uedock.games.tetris.worker.recognize",
                    return_value=_recognition(current_piece="T", hold_piece="L"),
                ):
                    self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        # 立て直しでは、既に提示済みの配置を消さない(消すと振動になる)。
        self.assertIsNotNone(self.worker._committed_placement)

    def test_persistent_invalid_suggestion_rethinks_with_current_board(self) -> None:
        # おじゃまで盤面がせり上がった後、AIは前の盤面のまま
        # 考え続け、手が「物理的に成立しない」として捨てられ続けた(6〜20秒、2Pの手が止まった)。
        # 成立しない提案が続いたら、今の盤面で考え直すこと(盤面の読み取りが落ち着くのを待たない)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())

        # せり上がった盤面(AIの手 (19, 0) はブロックと重なる)。盤面の変化による考え直しが済むまで進める
        risen = _recognition(current_piece="T", filled_cells=tuple((19, c) for c in range(9)))
        for i in range(5):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + i * 0.15):
                with patch("uedock.games.tetris.worker.recognize", return_value=risen):
                    self.worker._tick_once(capture=MagicMock())
        self.worker._invalid_suggestion.reset()
        self.cold_clear.start_thinking.reset_mock()
        # 盤面はもう変わらないが、AIは前の盤面の手を返し続ける
        for i in range(ticks_for(AssistWorker.INVALID_SUGGESTION_RETHINK_SEC)):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.75 + i * 0.15):
                with patch("uedock.games.tetris.worker.recognize", return_value=risen):
                    self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        board = self.cold_clear.start_thinking.call_args.args[0]
        self.assertEqual(board.grid[19][0], risen.board.grid[19][0], "せり上がった後の盤面で考え直していない")

    def test_mismatch_rethink_uses_the_same_filled_in_hold_as_the_turn_key(self) -> None:
        # 手番不一致からの再計算だけが生のHOLDを渡しており、
        # HOLDが一瞬読めないと「HOLD空」の局面で考えさせる一方、照合キーは補完済みのHOLDになる。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="Z")):
                self.worker._tick_once(capture=MagicMock())
        # 別要因(要求時と異なるNEXT等)の手番不一致が続き、再計算の直前まで来た状態
        self.worker._thinking_turn_key = ("T", "Z", ("I", "I", "I", "I", "I"))
        for i in range(1, ticks_for(AssistWorker.TURN_KEY_MISMATCH_RETHINK_SEC)):
            self.worker._turn_key_mismatch.note(self.worker._tick_at + i * 0.001)
        self.worker._turn_key_mismatch.seconds = 0.0  # 時間は十分に経ったことにする(次の1回で考え直す)
        self.cold_clear.start_thinking.reset_mock()
        # 再計算のtickでHOLDが読めない(確定済みのHOLDはZ)
        unknown_hold = _recognition(current_piece="T", hold_piece=None, hold_known=False)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=unknown_hold):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(self.cold_clear.start_thinking.call_args.args[2], "Z")
        self.assertEqual(self.worker._thinking_turn_key[1], "Z")

    def test_stale_suggestion_is_cleared_once_its_landing_cells_are_filled(self) -> None:
        # 実機の動画で確認された不具合の回帰テスト: 新しいミノがスポーンして
        # から新しい提案が計算し終わるまでのわずかな間、既に実行済み(盤面に
        # 反映済み)の古い提案がそのまま表示され続け、「もう存在しないはずの
        # ミノの置き場所」を提案しているように見えてしまっていた。表示中の
        # 提案の着地マスが最新の盤面で埋まっていたら、新しい提案を待たず
        # 即座にクリアすべき。
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I")):
            self.worker._tick_once(capture=MagicMock())  # 初回: (19,0)への提案が確定

        self.received_draw_data.clear()
        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            # current_pieceは変わっていない(significant_change=False)が、
            # 提案していたセル(19,0)が既に埋まっている(=実行済み)状態。
            return_value=_recognition(current_piece="I", filled_cells=((19, 0),)),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.received_draw_data, [None])

    def test_stale_clear_and_new_suggestion_in_same_tick_emit_only_once(self) -> None:
        # 実機動画で確認された「ちらつき」の回帰テスト: 新しいミノが
        # スポーンし、かつ古い提案の着地マスが既に埋まっている場合、
        # 同じtick内で「クリア」と「新しい提案」の両方の条件が同時に
        # 成立する。ここでemit(None)とemit(new_data)を両方呼んでしまうと、
        # 1tickの間にオーバーレイが「一瞬消えて、すぐ新しい提案が表示
        # される」という2段階の描画更新が発生し、Windows側の画面合成が
        # 追いつかずちらつく原因になっていた。新しい提案が得られる場合は
        # そちらを優先し、emitは1回だけにすべき。
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I")):
            self.worker._tick_once(capture=MagicMock())  # 初回: (19,0)への提案が確定

        self.received_draw_data.clear()
        self.cold_clear.poll_suggestion.return_value = _move("L", landing_cells=[(19, 5)])
        with patch(
            "uedock.games.tetris.worker.recognize",
            # 新しいミノ(L)がスポーンし、かつ直前の提案していたセル(19,0)は
            # 既に埋まっている(=Iが実行済み)。next_queueも進める(next_advanced
            # がTrueにならないとstart_thinking自体が呼ばれないため)。
            return_value=_recognition(
                current_piece="L", filled_cells=((19, 0), (19, 1), (19, 2), (19, 3)), next_queue=("L", "J", "S", "Z", "I")
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 1)
        self.assertEqual(self.received_draw_data[0].piece, "L")

    def test_stale_suggestion_is_force_cleared_after_timeout_even_if_not_detected_as_filled(self) -> None:
        # 実機動画で確認された不具合の回帰テスト: 着地演出等のエフェクトで
        # 盤面認識が一時的に乱れると、着地マス判定(all埋まっている)が
        # 機能せず、既に実行済みのはずの古い提案が長時間居座り続けることが
        # あった。着地マス判定に頼らず、一定時間(STALE_DRAW_DATA_TIMEOUT_SEC)
        # 更新がなければ強制的にクリアする保険が機能することを確認する。
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=2000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I")):
                self.worker._tick_once(capture=MagicMock())  # 初回確定

        self.received_draw_data.clear()
        self.cold_clear.poll_suggestion.return_value = None
        # 着地マスは埋まっていない(=all判定は不成立)が、タイムアウト
        # 時間を大幅に超過している。
        timeout = AssistWorker.STALE_DRAW_DATA_TIMEOUT_SEC
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=2000.0 + timeout + 0.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I")):
                self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.received_draw_data, [None])

    def test_stale_suggestion_is_not_cleared_when_only_partially_filled(self) -> None:
        # 「1マスでも埋まっていたらクリア」(any)だと、盤面認識のノイズで
        # たった1マスだけ誤って「埋まっている」と判定された瞬間に、まだ
        # 実行されていない正当な提案までクリアしてしまい、それが表示の
        # 点滅につながるおそれがある。本当にそのミノが設置されたので
        # あれば提案の4マス全てが埋まるはずなので、一部だけが埋まっている
        # 場合はノイズとみなしクリアしないべき。
        self.cold_clear.poll_suggestion.return_value = _move(
            "O", landing_cells=[(18, 0), (18, 1), (19, 0), (19, 1)]
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O")):
            self.worker._tick_once(capture=MagicMock())  # 初回: 4マスへの提案が確定

        self.received_draw_data.clear()
        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            # 4マスのうち1マスだけがノイズで誤って埋まっていると認識された状態。
            return_value=_recognition(current_piece="O", filled_cells=((18, 0),)),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.received_draw_data, [])

    def test_physically_invalid_suggestion_is_rejected(self) -> None:
        # 実機動画で確認された不具合の回帰テスト: Cold Clear 2からの提案が
        # 「既に埋まっているマスに重なる」「支えがなく宙に浮いている」等、
        # 認識した盤面上では物理的にありえない配置になっている瞬間が
        # あった。原因を問わず、このような提案はそのtickでは採用せず、
        # 新しい提案が得られなかったものとして扱うべき。
        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(19, 0)])
        with patch(
            "uedock.games.tetris.worker.recognize",
            # 提案先(19,0)が既に埋まっている(=物理的にありえない)。
            return_value=_recognition(current_piece="I", filled_cells=((19, 0),)),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(len(self.received_draw_data), 0)

    def test_recognition_failure_below_threshold_keeps_last_suggestion(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        with patch("uedock.games.tetris.worker.recognize", return_value=None):
            self.worker._tick_once(capture=MagicMock())

        # RECOGNITION_FAILURE_RESET_SEC未満の失敗では、まだ提案を
        # 消すシグナル(None)を送らないはず。
        self.assertNotIn(None, self.received_draw_data)

    def test_retries_poll_suggestion_when_initial_result_is_none_after_spawn(self) -> None:
        # start_thinking直後はCold Clear 2がまだ何も計算できておらずNoneが
        # 返ることがある。その場合、古い提案を表示し続けるより短い間隔で
        # 数回リトライして初期解を待つべき(実機で0.1秒未満でも初期解が
        # 得られることを確認済み)。
        self.cold_clear.poll_suggestion.side_effect = [None, None, _move("T")]
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.cold_clear.poll_suggestion.call_count, 3)
        self.assertEqual(len(self.received_draw_data), 1)
        self.assertEqual(self.received_draw_data[0].piece, "T")

    def test_gives_up_after_max_retries_and_emits_nothing(self) -> None:
        # リトライ上限(6回)に達しても解が得られない場合、無理に古い値を
        # 使わず、単に今回は何もemitしない(前回有効な提案が表示され続ける)。
        self.cold_clear.poll_suggestion.return_value = None
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        # 初回poll + リトライ6回 = 7回呼ばれるはず
        self.assertEqual(self.cold_clear.poll_suggestion.call_count, 7)
        self.assertEqual(len(self.received_draw_data), 0)

    def test_poll_interval_suppresses_repeated_polling_for_same_piece(self) -> None:
        # POLL_INTERVAL_SEC未満の間隔で同じミノに対しpoll_suggestionを
        # 連発しないことを確認する。これは「前後2つの提案が一瞬両方見える」
        # 実機不具合の対策として導入された制御で、IDLE_SLEEP_MSを
        # 20ms→8msに短縮した際にもこの制御自体は独立して機能し続ける
        # べき(IDLE_SLEEP_MSは新規スポーン検知の反応性にのみ影響し、
        # 同一ミノ操作中のポーリング頻度はPOLL_INTERVAL_SECだけで決まる)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())  # 新規スポーン: 必ずpoll

        self.cold_clear.poll_suggestion.reset_mock()
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.05):  # 50ms後(間隔未満)
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.poll_suggestion.assert_not_called()

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.15):  # 150ms後(間隔超過)
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.poll_suggestion.assert_called_once()

    def test_board_key_change_alone_does_not_trigger_significant_change(self) -> None:
        # 「手が進んだ」の検知は
        # ネクスト欄5枠(next_advanced)のみに一本化された。着地済み盤面
        # (board_key)が変化しても、ネクスト・ネクネクが変化していなければ
        # 新規スポーンとして扱ってはいけない(落下中のミノ・盤面認識由来の
        # 変化は無関係、という仕様)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T", current_piece_min_row=0, filled_cells=()
            ),
        ):
            self.worker._tick_once(capture=MagicMock())  # 初回スポーン

        self.cold_clear.start_thinking.reset_mock()
        new_recognition = _recognition(
            current_piece="T", current_piece_min_row=0, filled_cells=((19, 0),)
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=new_recognition):
            self.worker._tick_once(capture=MagicMock())
        with patch("uedock.games.tetris.worker.recognize", return_value=new_recognition):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()

    def test_single_frame_board_noise_does_not_trigger_significant_change(self) -> None:
        # 実機ログで確認された新たな不具合の回帰テスト: board_key変化を
        # 単発(1tick)で即significant_changeとして扱うと、盤面認識の
        # 1フレームだけのノイズ(1マスだけの誤読)を拾って毎tick「新規
        # スポーン」と誤検知し、_committed_placementや探索(start_thinking)
        # が毎tick リセットされ続けて「着地位置が往復する(振動)」
        # 「探索が常に浅いまま(nodes=0付近)」という致命的な不具合を
        # 引き起こしていた。ノイズで1tickだけ変化し、次のtickで元の
        # 状態に戻る場合はsignificant_changeを発火させてはいけない。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        stable_recognition = _recognition(
            current_piece="T", current_piece_min_row=0, next_queue=(), filled_cells=()
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=stable_recognition):
            self.worker._tick_once(capture=MagicMock())  # 初回スポーン

        self.cold_clear.start_thinking.reset_mock()
        noisy_recognition = _recognition(
            current_piece="T", current_piece_min_row=0, next_queue=(), filled_cells=((19, 0),)
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=noisy_recognition):
            self.worker._tick_once(capture=MagicMock())  # ノイズで1tickだけ変化

        with patch("uedock.games.tetris.worker.recognize", return_value=stable_recognition):
            self.worker._tick_once(capture=MagicMock())  # 次のtickで元に戻る

        self.cold_clear.start_thinking.assert_not_called()

    def test_implausible_board_cell_count_drop_blocks_start_thinking(self) -> None:
        # 実機動画で確認された不具合の回帰テスト: T-Spinダブル等の光
        # エフェクト直後、まだ残っているはずの設置済みブロックが列数の
        # 倍数にならない中途半端な数だけ「空」に誤読されるフレームがあり、
        # その誤った盤面のままCold Clear 2に渡されて「既存ブロックと
        # 干渉するように見える提案」「振動」につながっていた。新規スポーン
        # (significant_change)自体は検知できていても、盤面の変化がライン
        # 消去では説明できない不自然な減少の場合はstart_thinkingを
        # 見送るべき。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        stable_recognition = _recognition(
            current_piece="A",
            filled_cells=tuple((19, c) for c in range(10)) + tuple((18, c) for c in range(5)),
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=stable_recognition):
            self.worker._tick_once(capture=MagicMock())  # 初回: 15マス埋まった状態で確定

        self.cold_clear.start_thinking.reset_mock()
        # 新しいミノ(B)がスポーンしたように見えるが、盤面は15マス→1マスと
        # 列数(10)の倍数にならない形で減っている(=エフェクトによる誤読を疑う)。
        # next_queueも進める(next_advancedがTrueにならないとそもそも
        # start_thinkingの検討自体が行われないため)。
        noisy_recognition = _recognition(
            current_piece="B", filled_cells=((19, 0),), next_queue=("L", "J", "S", "Z", "I")
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=noisy_recognition):
            self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()

    def test_plausible_line_clear_cell_count_drop_allows_start_thinking(self) -> None:
        # 上のテストの対比: ライン消去で説明できる減少は正常に受理されるべき。
        self._tick(_recognition(current_piece="I", filled_cells=self.WELL), 1000.0)  # 14マスで確定
        self.cold_clear.start_thinking.reset_mock()
        # 新しいミノ(O)がスポーンし、右端に立てた I で1行消えた(+4 -10)。next_queueも進める。
        self._tick(_recognition(current_piece="O", filled_cells=self.WELL_CLEARED, next_queue=self.NEXT_TURN), 1000.1)
        self.cold_clear.start_thinking.assert_called_once()

    # 右端だけ空いた1行と、その上の5マス。右端に I を立てると1行消えて WELL_CLEARED になる
    WELL = tuple((19, c) for c in range(9)) + tuple((18, c) for c in range(5))
    WELL_CLEARED = tuple((19, c) for c in range(5)) + ((19, 9), (18, 9), (17, 9))
    NEXT_TURN = ("L", "J", "S", "Z", "I")

    def _tick(self, recognition: RecognitionResult, now: float) -> None:
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=now):
            with patch("uedock.games.tetris.worker.recognize", return_value=recognition):
                self.worker._tick_once(capture=MagicMock())

    def test_nothing_is_requested_or_shown_while_lines_are_clearing(self) -> None:
        # 実機: 行が消える約0.6秒の間、置き終わったミノがまだ操作ミノのまま何度も考え直し、
        # その答えのドットがブロックに重なって出ていた
        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(19, 9), (18, 9), (17, 9), (16, 9)])
        self._tick(_recognition(current_piece="I", filled_cells=self.WELL), 1000.0)
        self.assertIsNotNone(self.received_draw_data[-1])
        self.cold_clear.start_thinking.reset_mock()

        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(18, 5), (18, 6), (18, 7), (18, 8)])
        landed = _recognition(current_piece="I", filled_cells=self.WELL + ((19, 9), (18, 9), (17, 9), (16, 9)))
        for i in range(1, 12):
            self._tick(landed, 1000.0 + i * 0.05)
        self.cold_clear.start_thinking.assert_not_called()
        self.assertIsNone(self.received_draw_data[-1])

        self._tick(_recognition(current_piece="O", filled_cells=self.WELL_CLEARED, next_queue=self.NEXT_TURN), 1000.6)
        self.cold_clear.advance_thinking.assert_called_once()  # 提示どおりに置いたので、探索を引き継ぐ
        self.assertEqual(self.worker._ren.combo, 1)

    def test_the_wait_for_clearing_lines_counts_from_when_they_start_to_disappear(self) -> None:
        # 2027-01-02 の実機: 着地から固定まで間があり、揃った行が見えた時から1.2秒を数えると演出の途中で時間切れになった
        timeout, full_limit = AssistWorker.LINE_CLEAR_TIMEOUT_SEC, AssistWorker.FULL_ROWS_TIMEOUT_SEC
        running = self.worker._line_clear_running
        with patch.object(self.worker._full_rows, "note", return_value=True):
            self.assertTrue(running(True, 1000.0))
            self.assertTrue(running(True, 1000.5))  # まだ固定されていない
            self.assertTrue(running(False, 1000.5 + timeout - 0.05), "消え始める前の時間まで数えている")
            self.assertFalse(running(False, 1000.5 + timeout + 0.05), "消えた後も止まり続けている")
            # 揃った行を読み違え続けても、止まり続けない
            self.assertTrue(running(True, 1010.0))
            self.assertTrue(running(True, 1010.0 + full_limit - 0.05))
            self.assertFalse(running(True, 1010.0 + full_limit + 0.05))

    def test_a_new_turn_waits_until_the_board_is_out_of_the_clear_effect(self) -> None:
        # 実機: 次の手番になった直後は、光で8〜14マス読み違えた盤面をAIへ渡していた
        self.cold_clear.poll_suggestion.return_value = _move("I")
        self._tick(_recognition(current_piece="I", filled_cells=self.WELL), 1000.0)
        self.cold_clear.start_thinking.reset_mock()
        glare = _recognition(
            current_piece="O", filled_cells=self.WELL_CLEARED + tuple((12, c) for c in range(8)), next_queue=self.NEXT_TURN
        )
        self._tick(glare, 1000.1)
        self.cold_clear.start_thinking.assert_not_called()
        self._tick(_recognition(current_piece="O", filled_cells=self.WELL_CLEARED, next_queue=self.NEXT_TURN), 1000.2)
        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(self.cold_clear.start_thinking.call_args.kwargs["combo"], 1)

    def test_a_board_that_never_settles_is_used_after_the_time_limit(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("I")
        self._tick(_recognition(current_piece="I", filled_cells=self.WELL), 1000.0)
        self.cold_clear.start_thinking.reset_mock()
        odd = _recognition(
            current_piece="O", filled_cells=self.WELL + tuple((12, c) for c in range(8)), next_queue=self.NEXT_TURN
        )
        self._tick(odd, 1000.1)
        self.cold_clear.start_thinking.assert_not_called()
        self._tick(odd, 1000.1 + AssistWorker.SETTLE_TIMEOUT_SEC)
        self.cold_clear.start_thinking.assert_called_once()

    def test_the_landed_piece_is_not_an_interference(self) -> None:
        # 実機: 提示どおりに置いた瞬間、着地の光で4マスのうち2マスしか読めず「既存ブロックと重なった」とみなし、
        # 置き終わったミノで考え直した別の手を、同じ場所に重ねて出していた。別の場所へ置いた時も次の手番を待つ
        cells = [(19, 5), (19, 6), (18, 5), (18, 6)]
        base = tuple((19, c) for c in range(3))
        for landed in (((19, 5), (18, 5)), tuple(cells), ((19, 6), (19, 7), (18, 6), (18, 7))):
            with self.subTest(landed=landed):
                self.setUp()
                self.cold_clear.poll_suggestion.return_value = _move("O", landing_cells=cells)
                self._tick(_recognition(current_piece="O", filled_cells=base), 1000.0)
                shown = [d for d in self.received_draw_data if d is not None]
                self.cold_clear.start_thinking.reset_mock()
                self.cold_clear.poll_suggestion.return_value = _move("O", landing_cells=[(17, 5), (17, 6), (16, 5), (16, 6)])
                for i in range(1, 6):
                    self._tick(_recognition(current_piece="O", filled_cells=base + landed), 1000.0 + i * 0.05)
                self.cold_clear.start_thinking.assert_not_called()
                self.assertIn(self.received_draw_data[-1], (shown[-1], None))  # 全部読めたら消してよい

    def test_a_piece_sticking_out_above_the_screen_is_still_shown(self) -> None:
        # 実機: 画面いっぱいに積んだ C4W で、I を立てる手の一番上の1マスが画面の外になり、「成立しない」と捨てて
        # 何も出なかった。見えるマスだけを出す
        column = tuple((r, 0) for r in range(3, 20))
        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(-1, 0), (0, 0), (1, 0), (2, 0)])
        self._tick(_recognition(current_piece="I", filled_cells=column), 1000.0)
        self.assertEqual(self.received_draw_data[-1].landing_cells, [(0, 0), (1, 0), (2, 0)])

    def test_i_j_misclassification_flicker_does_not_cause_repeated_resets(self) -> None:
        # 実機ログで確認された不具合の回帰テスト: I/Jは色相が非常に近く
        # (_resolve_i_j参照)、盤面・HOLD・NEXT欄が全tickで完全に同一の
        # まま、current判定だけが"J"→"I"→"J"→"I"...と交互に入れ替わり
        # 続ける現象があった。同じ物理ミノに対する1tickだけの揺らぎで
        # start_thinkingが何度もリセットされる(=提案が振動する)のを
        # 防ぐべき。
        self.cold_clear.poll_suggestion.return_value = _move("J")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=("Z", "T", "L")),
        ):
            self.worker._tick_once(capture=MagicMock())  # 初回スポーン: J

        self.cold_clear.start_thinking.reset_mock()
        # 盤面・HOLD・NEXT欄は一切変化していないのに、current判定だけが
        # I/J間で往復する(色相ゆらぎのシミュレーション)。
        for piece in ("I", "J", "I", "J"):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=piece, next_queue=("Z", "T", "L")),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()

    def test_i_j_change_without_next_advance_never_retriggers(self) -> None:
        # 以前はcurrent_piece(落下中のミノ)の
        # I/J間の変化についても、2tick連続確認で「本物の変化」を検知する
        # 仕組みがあった。しかし「手が進んだ」の検知をnext_advancedのみに
        # 統一したことで、current_pieceが実際にJからIへ変わったとしても
        # (本物の変化であっても)、next_queueが変化しない限りは
        # significant_changeを発火させない。
        self.cold_clear.poll_suggestion.return_value = _move("J")
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="J", next_queue=("Z", "T", "L")),
        ):
            self.worker._tick_once(capture=MagicMock())  # 初回スポーン: J

        self.cold_clear.start_thinking.reset_mock()
        for _ in range(3):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="I", next_queue=("Z", "T", "L")),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()

    def test_last_confirmed_piece_is_passed_to_recognize_as_hint(self) -> None:
        # _infer_current_piece(app.py)のI/J誤判定対策(previous_piece_hint)が
        # 機能するには、AssistWorkerが直前に確定したミノ種を毎tick
        # recognize()へ渡し続ける必要がある。この配線自体を固定化する。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNone(mock_recognize.call_args.kwargs.get("previous_piece_hint"))

        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(mock_recognize.call_args.kwargs.get("previous_piece_hint"), "T")

    def test_last_confirmed_settled_top_row_is_passed_to_recognize_as_hint(self) -> None:
        # 実機ログで確認された不具合の回帰テスト:
        # 操作中ピースが着地済み領域のすぐ近くを落下している時、
        # _settled_top_rowのノイズ許容がピース自身を着地済み領域に
        # 誤って取り込んでしまうことがあった(詳細はrecognize()の
        # previous_settled_top_row_hint参照)。この対策が機能するには、
        # AssistWorkerが直前に信頼したsettled_top_rowを毎tick
        # recognize()へ渡し続ける必要がある。この配線自体を固定化する。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", settled_top_row=18)
        ) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNone(mock_recognize.call_args.kwargs.get("previous_settled_top_row_hint"))

        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", settled_top_row=18)
        ) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(mock_recognize.call_args.kwargs.get("previous_settled_top_row_hint"), 18)

    def test_worker_adopts_recognitions_effective_settled_top_row_unconditionally(self) -> None:
        # 「操作中ミノが着地済み領域の一部として誤って橋渡しされるか」の
        # 判定自体はrecognize()側で単一フレームの構造(_bridge_looks_like_
        # falling_piece)を使って完結している。AssistWorker側は
        # recognize()が返した実効値(settled_top_row)をそのまま次tickの
        # ヒントとして引き継ぐだけでよい。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", settled_top_row=18)):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_settled_top_row, 18)

        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", settled_top_row=16)):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_settled_top_row, 16)

        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", settled_top_row=19)):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_settled_top_row, 19)

    def test_displayed_overlay_cells_are_not_passed_to_recognize(self) -> None:
        # 回帰テスト: かつて「表示中のドットの座標を盤面から強制的に空マス
        # 化する」自己汚染対策が入っていたが、これは人間が提案どおりに
        # 置いた直後の4マス(ドットが乗ったまま実際には埋まっているマス)まで
        # 盤面から消してしまっていた。真の原因はSetWindowDisplayAffinityの
        # HWND切り詰めによる除外失敗であり、そちらを修正済みのため、
        # マスク方式は撤去した。復活させないこと。
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 0), (19, 1)])
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())

        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())

        # 提案を表示した次のtickでも、その座標がrecognize()へ渡らないこと。
        self.assertNotIn("own_overlay_cells", mock_recognize.call_args.kwargs)

    def test_next_debug_marks_are_cleared_when_recognition_keeps_failing(self) -> None:
        # 回帰テスト: NEXT欄のデバッグ表示(ドット/×)は認識成功時にしか
        # 更新されず、recognize()がNoneを返し続ける間は「最後に成功した
        # tickの結果」が画面と録画に残り続けていた。そのため、実際には
        # 読めている枠が×のまま表示され、不具合調査で「NEXTが認識でき
        # ていない」証拠だと誤読される原因になっていた。認識に失敗し続け
        # たら、表示も「読めていない」状態へ更新すること。
        received: list[object] = []
        self.worker.next_debug_ready.connect(received.append)

        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        self.assertTrue(any(x is not None for x in received[-1]))

        with patch("uedock.games.tetris.worker.recognize", return_value=None):
            for _ in range(ticks_for(RECOGNITION_FAILURE_RESET_SEC)):
                self.worker._tick_once(capture=MagicMock())

        self.assertTrue(
            all(x is None for x in received[-1]),
            f"認識失敗が続いても古い表示が残っている: {received[-1]}",
        )

    def test_record_video_frame_throttles_to_target_fps_and_creates_writer_once(self) -> None:
        # 画面録画(暫定機能)の回帰テスト: VIDEO_RECORD_FPSより短い間隔で
        # 呼ばれた場合は書き込みをスキップし、VideoWriterは1回だけ生成
        # されるべき(呼ぶたびに新規作成すると録画が壊れる)。
        import numpy as np

        from uedock.games.tetris import worker as app_module

        dummy_frame = np.zeros((10, 10, 3), dtype=np.uint8)
        interval = 1.0 / app_module.VIDEO_RECORD_FPS
        worker = AssistWorker(_make_calibration(), self.cold_clear, debug_log_path=None, record_video=True)
        with (
            patch("uedock.games.tetris.worker._grab_calibrated_region", return_value=dummy_frame),
            patch("cv2.VideoWriter") as mock_writer_cls,
            patch("cv2.VideoWriter_fourcc", return_value=0),
            patch(
                "uedock.games.tetris.worker.time.monotonic",
                side_effect=[1000.0, 1000.0 + interval / 2, 1000.0 + interval * 1.5],
            ),
        ):
            worker._record_video_frame(MagicMock())  # 1回目: 書き込む(初回)
            worker._record_video_frame(MagicMock())  # 2回目: 間隔未満なのでスキップ
            worker._record_video_frame(MagicMock())  # 3回目: 間隔超過なので書き込む

        mock_writer_cls.assert_called_once()
        self.assertEqual(mock_writer_cls.return_value.write.call_count, 2)

    def test_board_trust_timeout_forces_acceptance_after_prolonged_implausibility(self) -> None:
        # 実機動画で確認された致命的な不具合の回帰テスト: 激しい連続コンボ
        # (REN)等で盤面が断続的に大きく変化し続けると、board_data_
        # trustworthyの基準値が2tick連続で安定する瞬間が長時間訪れず、
        # 「あり得ない変化」の判定が延々と続いてstart_thinkingが一切
        # 呼ばれなくなり、39秒間まったく提案が更新されないままトップ
        # アウトする事態が実機で発生した。BOARD_TRUST_TIMEOUT_SEC以上
        # 信頼できる読み取りが得られない場合は、汚れている可能性を承知の
        # 上でその時点の盤面を強制的に受け入れるべき。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        stable_recognition = _recognition(
            current_piece="A",
            filled_cells=tuple((19, c) for c in range(10)) + tuple((18, c) for c in range(5)),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=stable_recognition):
                self.worker._tick_once(capture=MagicMock())  # 初回: 15マス埋まった状態で確定

        self.cold_clear.start_thinking.reset_mock()
        # next_advancedはboard_data_trustworthyの結果に関わらず(next_queueが
        # 動けば)確定するため、各tickでnext_queueをそれぞれ1つ分進めて
        # 「その時点で本物の新規スポーンがあった」状態を保つ。
        timeout = AssistWorker.BOARD_TRUST_TIMEOUT_SEC
        noisy_recognition_1 = _recognition(
            current_piece="B", filled_cells=((19, 0),), next_queue=("L", "J", "S", "Z", "I")
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + timeout / 2):
            with patch("uedock.games.tetris.worker.recognize", return_value=noisy_recognition_1):
                self.worker._tick_once(capture=MagicMock())  # タイムアウト未満: まだ拒否される

        self.cold_clear.start_thinking.assert_not_called()

        noisy_recognition_2 = _recognition(
            current_piece="B", filled_cells=((19, 0),), next_queue=("J", "S", "Z", "I", "O")
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + timeout + 0.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=noisy_recognition_2):
                self.worker._tick_once(capture=MagicMock())  # タイムアウト超過: 強制受理される

        self.cold_clear.start_thinking.assert_called_once()

    def test_forced_acceptance_aligns_board_key_with_the_cleaned_board(self) -> None:
        # 強制受理で確定待ちのマスを空にしたとき、盤面本体だけを
        # 差し替え、比較用の基準値(_last_board_key)は清掃前のままだった。次tickの消去予測・
        # 妥当性判定が存在しないマスを基準にしてしまう。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        stable = _recognition(
            current_piece="A",
            filled_cells=tuple((19, c) for c in range(10)) + tuple((18, c) for c in range(5)),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=stable):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.reset_mock()

        noisy = _recognition(
            current_piece="B",
            filled_cells=((19, 0), (19, 1)),
            pending_cells=((19, 1),),
            next_queue=("L", "J", "S", "Z", "I"),
        )
        timeout = AssistWorker.BOARD_TRUST_TIMEOUT_SEC
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + timeout + 0.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=noisy):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        board = self.cold_clear.start_thinking.call_args.args[0]
        self.assertIsNone(board.grid[19][1])
        self.assertEqual(self.worker._last_board_key, tuple(tuple(row) for row in board.grid))

    def test_request_skipped_for_untrustworthy_board_is_retried_next_tick(self) -> None:
        # next_advancedのtickで盤面が信用
        # できないと要求を見送るが、next_advancedはそのtickで消費済み
        # (_confirmed_next_slotsが進む)のため、以前はこの手番の要求が二度と
        # 起きず、1.5秒のタイムアウト保険まで提案が出なかった(約110秒で
        # 41回発火)。盤面を信用できる次のtickで改めて要求すること。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        stable_recognition = _recognition(
            current_piece="A",
            filled_cells=tuple((19, c) for c in range(9)) + tuple((18, c) for c in range(5)),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=stable_recognition):
                self.worker._tick_once(capture=MagicMock())  # 初回: 14マスで確定
        self.cold_clear.start_thinking.reset_mock()

        # 新規スポーン(next_queueが進む)と同時に、ライン消去では説明できない
        # 減少(14→1)が観測された: 要求は見送られる。
        noisy = _recognition(current_piece="B", filled_cells=((19, 0),), next_queue=("L", "J", "S", "Z", "I"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.05):
            with patch("uedock.games.tetris.worker.recognize", return_value=noisy):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_not_called()

        # 次のtickで盤面が元どおり信用できる値に戻った(next_queueは進まない)。
        # タイムアウト保険(1.5秒)も盤面信頼タイムアウト(0.3秒)も経過していない
        # が、見送った要求はここで出るべき。
        recovered = _recognition(
            current_piece="B",
            filled_cells=tuple((19, c) for c in range(9)) + tuple((18, c) for c in range(5)),
            next_queue=("L", "J", "S", "Z", "I"),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=recovered):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()

    def test_spawn_while_cleared_rows_are_still_pending_waits_for_the_board_to_settle(self) -> None:
        # ライン消去では行が消えるのと同じ
        # フレームで次のミノがスポーンするが、「ブロック→空」の確定には
        # 2tickかかるため、スポーン検知のtickの盤面には消えた行が残っている。
        # その盤面で要求すると、消えた行の上に提案が出て空中に提示されるか、
        # 消去後の盤面で物理的に成立せず黙って捨てられて何も表示されない
        # まま1.5秒の保険を待っていた。確定待ちのマスがある間は要求を
        # 保留し、確定した次のtickで要求すること。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        bottom_rows = tuple((r, c) for r in (18, 19) for c in range(10))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A", filled_cells=bottom_rows)):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.reset_mock()

        # スポーン(next_queueが進む)。2行消えたが、盤面ではまだ保留中
        # (前回の値が維持されている)。
        settling = _recognition(
            current_piece="B",
            filled_cells=bottom_rows,
            pending_cells=bottom_rows,
            next_queue=("L", "J", "S", "Z", "I"),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=settling):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_not_called()

        # 次のtickで確定(2行が消えた盤面)。ここで要求されること。
        settled = _recognition(current_piece="B", filled_cells=(), next_queue=("L", "J", "S", "Z", "I"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
            with patch("uedock.games.tetris.worker.recognize", return_value=settled):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        board = self.cold_clear.start_thinking.call_args.args[0]
        self.assertTrue(
            all(cell is None for row in board.grid for cell in row), "消えた行が残った盤面で要求している"
        )

    def test_deferred_spawn_still_lets_the_new_piece_be_displayed(self) -> None:
        # 要求を見送ったtickでは提示済み配置の
        # 解除も行われず、再試行のtickではnext_advancedが消費済みで解除
        # されない。新しいミノの結果がすべて「提示済み」として黙って捨て
        # られ、次のミノまで何も表示されなかった(132手番中提示28回)。
        self.cold_clear.poll_suggestion.return_value = _move("A", landing_cells=[(17, 0)])
        bottom_rows = tuple((r, c) for r in (18, 19) for c in range(10))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A", filled_cells=bottom_rows)):
                self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.received_draw_data[-1].landing_cells, [(17, 0)])

        settling = _recognition(
            current_piece="B", filled_cells=bottom_rows, pending_cells=bottom_rows,
            next_queue=("L", "J", "S", "Z", "I"),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=settling):
                self.worker._tick_once(capture=MagicMock())  # 見送り

        self.cold_clear.poll_suggestion.return_value = _move("O", landing_cells=[(19, 5)])  # 履歴上の新しい操作ミノはO
        settled = _recognition(current_piece="B", filled_cells=(), next_queue=("L", "J", "S", "Z", "I"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
            with patch("uedock.games.tetris.worker.recognize", return_value=settled):
                self.worker._tick_once(capture=MagicMock())  # 再試行して要求
        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(shown[-1].piece, "O", "新しいミノの提案が表示されていない")
        self.assertEqual(shown[-1].landing_cells, [(19, 5)])

    def test_color_only_pending_cells_do_not_defer_the_request(self) -> None:
        # 置いた直後のミノはUNKNOWN→本来の色と読みが変わるが占有は同じ。
        # 色の保留で要求を止めると、ほぼ毎手番で盤面信頼タイムアウト(0.3秒)
        # まで待つことになる。
        self.cold_clear.poll_suggestion.return_value = _move("A")
        bottom = tuple((19, c) for c in range(9))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="A", filled_cells=bottom)):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.reset_mock()

        rec = _recognition(
            current_piece="B", filled_cells=bottom + ((18, 0), (18, 1), (17, 0), (17, 1)),
            pending_color_cells=((18, 0), (18, 1)), next_queue=("L", "J", "S", "Z", "I"),
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()

    def test_prolonged_silence_forces_refresh_even_when_no_signal_changes(self) -> None:
        # 実機動画(タイムスタンプ付き録画で正確に確認)で発見された致命的な
        # 不具合の回帰テスト: HOLD欄の色が動画上で複数回変化しており
        # 実際には何度もミノが入れ替わっていたにも関わらず、piece_changed・
        # respawned_same_piece・next_prefix_changed・board_key_changedの
        # 4条件が約20秒間すべて同時に成立せず、その間ずっと提案が更新
        # されないままトップアウトした。個々の検知条件の対策を重ねる
        # のではなく、「4条件が何であれ、MAX_SIGNIFICANT_CHANGE_SILENCE_SEC
        # 以上経過したら強制的に最新の認識結果で思考をやり直す」という
        # 無条件の保険が機能することを確認する。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        # NEXTが1枠読めていない状態で始め、探索木の引き継ぎ(引き継ぎ中は
        # 盤面が一致していれば渡し直さない)を無効にしておく。
        partial = ("O", "L", "J", "S", None)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S"), next_slots_raw=partial),
            ):
                self.worker._tick_once(capture=MagicMock())  # 初回スポーン

        self.cold_clear.start_thinking.reset_mock()
        silence = AssistWorker.MAX_SIGNIFICANT_CHANGE_SILENCE_SEC
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + silence / 2):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S"), next_slots_raw=partial),
            ):
                self.worker._tick_once(capture=MagicMock())  # 沈黙時間未満: まだ何も起きない

        self.cold_clear.start_thinking.assert_not_called()

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + silence + 0.1):
            # current/hold/next/盤面すべて前回と全く同じに見えても、
            # 沈黙時間を超えたら強制的にリフレッシュされるべき。
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S"), next_slots_raw=partial),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()

    # ---- 探索木の引き継ぎ(play) ----
    _T_CELLS = [(19, 0), (19, 1), (19, 2), (18, 1)]

    def _spawn_t_with_suggestion(self) -> None:
        """初手T、NEXT5枠すべて読めている状態で提案(T)を確定させる。"""
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=list(self._T_CELLS))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
                self.worker._tick_once(capture=MagicMock())  # NEXT基準を確定
        self.assertIsNotNone(self.worker._cc_continuation, "引き継ぎ元が作られていない")
        self.cold_clear.start_thinking.reset_mock()

    def test_following_the_suggestion_advances_the_search_tree_instead_of_restarting(self) -> None:
        # 利用者が提示どおりに置いた: startで渡し直さず、play(提示した手)と
        # new_piece(新しく見えたNEXT)で探索木を引き継ぐこと。
        self._spawn_t_with_suggestion()
        self.cold_clear.poll_suggestion.return_value = _move("O", landing_cells=[(19, 8), (19, 9), (18, 8), (18, 9)])
        advanced = ("L", "J", "S", "Z", "I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece=None, filled_cells=tuple(self._T_CELLS),
                    next_queue=advanced, next_slots_raw=advanced,
                ),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_not_called()
        self.cold_clear.advance_thinking.assert_called_once()
        placement = self.cold_clear.advance_thinking.call_args.args[0]
        self.assertEqual(placement["location"]["type"], "T")
        self.cold_clear.add_new_pieces.assert_called_once_with(["I"])
        self.assertEqual(self.worker._cc_continuation.queue, ["L", "J", "S", "Z", "I"])
        # 新しいミノ(O)の提案は通常どおり表示される。
        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(shown[-1].piece, "O")

    def test_storing_into_empty_hold_keeps_the_continuation_in_sync(self) -> None:
        # startでholdなし(操作ミノがreserve)の後に空HOLDへ
        # 格納すると、内部=[NEXT...]と実際=[操作ミノ, NEXT...]がずれて
        # 引き継ぎを中止していた(15回)。内部のreserveを追跡して一致させること。
        self._spawn_t_with_suggestion()
        # ホールド: HOLD=T、操作ミノ=O(NEXT先頭)、NEXTが1つ進む。
        advanced = ("L", "J", "S", "Z", "I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.3):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="O", hold_piece="T", next_queue=advanced, next_slots_raw=advanced),
            ):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.worker._cc_continuation, "空HOLDへの格納で引き継ぎが中止されている")
        self.cold_clear.add_new_pieces.assert_called_once_with(["I"])
        self.assertEqual(self.worker._cc_continuation.queue, ["O", "L", "J", "S", "Z", "I"])

    def test_hold_shown_before_next_advances_does_not_break_the_continuation(self) -> None:
        # 空HOLDへ格納した瞬間、HOLD欄は新しい値(T)なのに
        # NEXTはまだ進んでいない遷移途中のtickがある。以前はこれを
        # 内部=[NEXT...] 実際=[T, NEXT...] の不一致とみなして引き継ぎを
        # 中止していた(15回)。どちらの解釈でも整合すれば続けること。
        self._spawn_t_with_suggestion()
        stale_next = ("O", "L", "J", "S", "Z")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.3):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="T", next_queue=stale_next, next_slots_raw=stale_next),
            ):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.worker._cc_continuation, "遷移途中のtickで引き継ぎが中止されている")

    def test_placing_elsewhere_restarts_the_search(self) -> None:
        # 提示と違う場所に置いた: 盤面が内部局面と一致しないのでstartでやり直す。
        self._spawn_t_with_suggestion()
        self.cold_clear.poll_suggestion.return_value = _move("O")
        advanced = ("L", "J", "S", "Z", "I")
        elsewhere = ((19, 7), (19, 8), (19, 9), (18, 8))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece=None, filled_cells=elsewhere, next_queue=advanced, next_slots_raw=advanced
                ),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.advance_thinking.assert_not_called()
        self.cold_clear.start_thinking.assert_called_once()

    def test_restart_during_a_ren_tells_the_engine_the_combo(self) -> None:
        # 提示と違う所に置いて局面を渡し直す時、続いている REN を 0 と伝えると、AI は C4W を撃つのをやめて積んでいた。
        almost = tuple((19, c) for c in range(9)) + tuple((18, c) for c in range(9))
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(17, 0), (17, 1), (17, 2), (16, 1)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", filled_cells=almost)):
                self.worker._tick_once(capture=MagicMock())
                self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.cold_clear.start_thinking.call_args.kwargs["combo"], 0)
        self.cold_clear.start_thinking.reset_mock()
        # 18マス + 4マス - 10マス(1行消えた)
        after = tuple((19, c) for c in range(9)) + ((18, 9), (18, 8), (17, 9))
        advanced = ("L", "J", "S", "Z", "I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=after, next_queue=advanced, next_slots_raw=advanced),
            ):
                self.worker._tick_once(capture=MagicMock())
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(self.cold_clear.start_thinking.call_args.kwargs["combo"], 1)

    def test_timeout_refresh_keeps_the_tree_when_the_board_matches(self) -> None:
        # タイムアウト保険: 引き継ぎ中で盤面が内部局面と一致していれば
        # 渡し直さない(渡し直すと深めた探索が捨てられる)。
        self._spawn_t_with_suggestion()
        silence = AssistWorker.MAX_SIGNIFICANT_CHANGE_SILENCE_SEC
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + silence + 0.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_not_called()
        self.assertIsNotNone(self.worker._cc_continuation)

    def test_timeout_refresh_restarts_when_the_board_differs(self) -> None:
        # 盤面が内部局面と食い違っている(固定を取りこぼした等)なら渡し直す。
        self._spawn_t_with_suggestion()
        silence = AssistWorker.MAX_SIGNIFICANT_CHANGE_SILENCE_SEC
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + silence + 0.1):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", filled_cells=((19, 5), (19, 6))),
            ):
                self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()

    def test_continuation_is_not_started_when_a_next_slot_is_unreadable(self) -> None:
        # NEXTが欠けたまま引き継ぎを始めると、以後どのNEXTを渡したか対応が
        # 取れなくなる。5枠すべて読めている時だけ引き継ぎ元を作ること。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        partial = ("O", "L", "J", "S", None)
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("O", "L", "J", "S"), next_slots_raw=partial),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNone(self.worker._cc_continuation)

    def test_plan_steps_are_frozen_with_the_first_move(self) -> None:
        # 読み筋(2手目以降)も1手目と一緒に固定する。探索が深まって2手目だけ
        # 変わった結果が届いても、表示中の読み筋を揺らさないこと。
        from uedock.games.tetris.engine.cold_clear_client import ColdClearMove

        def move_with_plan(second_cells):
            return ColdClearMove(
                use_hold=False, piece="T", landing_cells=[(19, 0), (19, 1), (19, 2), (18, 1)],
                nodes=0, nps=0.0, placement={"location": {}, "spin": "none"},
                plan=[("O", second_cells)],
            )

        self.cold_clear.poll_suggestion.return_value = move_with_plan([(19, 8), (19, 9), (18, 8), (18, 9)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        first = self.received_draw_data[-1]
        self.assertEqual(first.plan_steps[0].cells, [(19, 8), (19, 9), (18, 8), (18, 9)])

        self.cold_clear.poll_suggestion.return_value = move_with_plan([(19, 5), (19, 6), (18, 5), (18, 6)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(shown[-1].plan_steps[0].cells, [(19, 8), (19, 9), (18, 8), (18, 9)], "読み筋が途中で変わっている")

    # ---- 開幕テンプレ ----
    def _opener_worker(self):
        worker = AssistWorker(_make_calibration(), self.cold_clear, debug_log_path=None, opener_enabled=True)
        received: list[object] = []
        worker.draw_data_ready.connect(received.append)
        # これらのテストは「はちみつ砲」の図を前提に書いているので、テンプレの
        # 優先順(迷走砲が先頭)に左右されないよう、はちみつ砲だけに絞る。
        from uedock.games.tetris.engine import openers

        honey = next(t for t in openers.OPENER_TEMPLATES if t.name_ja == "はちみつ砲")
        patcher = patch.object(openers, "OPENER_TEMPLATES", (honey,))
        patcher.start()
        self.addCleanup(patcher.stop)
        return worker, received

    # DPCを組める条件のときに限りDPCを提示する
    def _dpc_tick(self, worker, locks: int | None, filled_cells=()) -> None:
        worker._opener_locks = locks
        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(19, 5), (19, 6), (19, 7), (19, 8)])
        # パフェ直後: 盤面が空、HOLDに前の袋のT、操作ミノIが袋の先頭
        recognition = _recognition(
            current_piece="I", hold_piece="T", next_queue=("O", "T", "S", "Z", "J"), filled_cells=filled_cells
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=recognition):
                worker._tick_once(capture=MagicMock())

    def test_dpc_starts_right_after_a_template_perfect_clear(self) -> None:
        worker, _received = self._opener_worker()
        self._dpc_tick(worker, locks=20)  # 8ラインパフェ(20個)の後
        self.assertIsNotNone(worker._opener)
        self.assertEqual(worker._opener.template.name_ja, "DPC")
        from uedock.games.tetris.engine.openers import carried_pieces

        self.assertIn("T", carried_pieces(worker._opener.form))  # 繰り越したTに合う図

    def test_dpc_is_not_offered_when_the_bag_position_is_unknown_or_misaligned(self) -> None:
        for locks in (None, 21, 19):
            worker, _received = self._opener_worker()
            self._dpc_tick(worker, locks=locks)
            self.assertIsNone(worker._opener, f"置いた数={locks}")

    def _ai_turns(self, worker, queues, locks: int) -> None:
        """テンプレ外(AI提示)の手番を進める。最初の観測で基準を作ってから置いた数を与える。"""
        self.cold_clear.poll_suggestion.return_value = _move("A")
        for i, (current, queue) in enumerate(queues):
            rec = _recognition(current_piece=current, next_queue=queue, filled_cells=((19, 0),))
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + i):
                with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                    worker._tick_once(capture=MagicMock())
            if i == 0:
                worker._opener_locks = locks

    def test_pieces_placed_by_the_ai_are_counted_for_the_dpc(self) -> None:
        # テンプレが砲のみで終わり、パフェを
        # AIの提示で組んだらDPCへ移らなかった。テンプレ外の固定も数え続けること。
        worker, _received = self._opener_worker()
        self._ai_turns(worker, [("A", ("L", "S", "T", "Z", "O")), ("L", ("S", "T", "Z", "O", "J"))], locks=18)
        self.assertEqual(worker._opener_locks, 19)

    def test_missed_lock_forgets_the_bag_position(self) -> None:
        # NEXTが一度に2つ進んだ: 固定を取りこぼした疑いがあるので袋の位置は不明にする
        worker, _received = self._opener_worker()
        self._ai_turns(worker, [("A", ("L", "S", "T", "Z", "O")), ("S", ("T", "Z", "O", "J", "I"))], locks=18)
        self.assertIsNone(worker._opener_locks)

    def test_recognition_gap_outside_a_template_forgets_the_bag_position(self) -> None:
        # テンプレ外では手順から復元できないので、認識が途切れたら袋の位置は不明にする

        worker, _received = self._opener_worker()
        self._ai_turns(worker, [("A", ("L", "S", "T", "Z", "O"))], locks=18)
        for _ in range(ticks_for(RECOGNITION_FAILURE_RESET_SEC)):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                worker._tick_once(capture=MagicMock())
        self.assertIsNone(worker._opener_locks)

    def test_lock_and_hold_swap_seen_in_the_same_tick_is_a_lock(self) -> None:
        # Jを固定した直後に
        # 出てきたLをすぐHOLDし、NEXTの進行とHOLD欄の変化(O→L)が同じtickに見えた。
        # 空のHOLDへの格納と誤認して固定を検知せず、テンプレの手順が止まって中断した。
        worker, _received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("A")
        before = _recognition(current_piece="J", hold_piece="O", next_queue=("L", "S", "Z", "I", "T"))
        after = _recognition(
            current_piece=None, hold_piece="L", next_queue=("S", "Z", "I", "T", "J"), filled_cells=((18, 0), (19, 0), (19, 1), (19, 2))
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=before):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        worker._opener_locks = 10
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1001.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after):
                worker._tick_once(capture=MagicMock())
        self.assertEqual(worker._opener_locks, 11, "固定として数えていない")
        self.assertEqual(worker._last_current_piece, "O", "操作ミノが交換後のミノになっていない")
        self.assertTrue(worker._disallow_hold_active, "この手番のHOLDは使用済み")

    def test_storing_into_an_empty_hold_is_still_not_a_lock(self) -> None:
        # 空のHOLDへの格納ではNEXTが進むが固定ではない(従来どおり)
        worker, _received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("A")
        before = _recognition(current_piece="J", hold_piece=None, next_queue=("L", "S", "Z", "I", "T"), filled_cells=((19, 0),))
        after = _recognition(current_piece="L", hold_piece="J", next_queue=("S", "Z", "I", "T", "O"), filled_cells=((19, 0),))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=before):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        worker._opener_locks = 10
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1001.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after):
                worker._tick_once(capture=MagicMock())
        self.assertEqual(worker._opener_locks, 10)
        self.assertEqual(worker._last_current_piece, "L")

    def test_perfect_clear_is_searched_when_no_third_bag_form_fits(self) -> None:
        # 迷走砲2巡目(TST)の後、ミノ順
        # L O J I T Z・HOLD S では3巡目の図が組めずAIの提示に戻り、パフェが出なかった。
        # 同じ局面でパフェ探索はパフェを見つけるので、それをテンプレと同じ形で提示すること。
        from uedock.games.tetris.engine import openers
        from uedock.games.tetris.engine.board_state import BoardState
        from uedock.games.tetris.engine.openers import apply_step

        meiso = next(t for t in openers.OPENER_TEMPLATES if t.name_ja == "迷走砲")
        worker, _received = self._opener_worker()
        rows = ["......OOJI", "S..Z..OOJI", "SSZZ...JJI", "ILLST.JJOO"]
        board = tuple((16 + i, c) for i, row in enumerate(rows) for c, ch in enumerate(row) if ch != ".")
        rec = _recognition(current_piece="L", hold_piece="S", next_queue=("O", "J", "I", "T", "Z"), filled_cells=board)
        self.cold_clear.poll_suggestion.return_value = _move("A")
        clock = iter(1000.0 + 0.2 * i for i in range(10))
        with patch("uedock.games.tetris.worker.time.monotonic", side_effect=lambda: current_time[0]):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                current_time = [next(clock)]
                worker._tick_once(capture=MagicMock())
                worker._opener_continuing = meiso
                worker._opener_finished_section = "理想形 > 2巡目"
                current_time[0] = next(clock)
                worker._tick_once(capture=MagicMock())  # 探索開始(見つかるまではAI提示)
                self.assertIsNone(worker._opener)
                self.assertIsNotNone(worker._pc_search)
                self.assertTrue(worker._pc_search.done.wait(10))
                current_time[0] = next(clock)
                worker._tick_once(capture=MagicMock())
        run = worker._opener
        self.assertIsNotNone(run, "パフェの手順を提示していない")
        self.assertEqual(run.template.name_ja, "パフェ")
        self.assertFalse(run.shift_on_clear, "探索の手順は実際の座標なので消去でずらさない")
        # 手順は置く時点の盤面の座標: 順に置けて、最後に盤面が空になる
        cells = set(board)
        for step in run.steps:
            grid = BoardState()
            for r, c in cells:
                grid.grid[r][c] = "X"
            self.assertTrue(grid.is_placement_physically_valid(list(step.cells)), step)
            cells = apply_step(cells, step.cells)
        self.assertEqual(cells, set())

    def test_perfect_clear_is_not_searched_after_the_first_bag(self) -> None:
        # パフェ探索は2巡目(TST)を置き終えた後だけ。1巡目の後は従来どおり次の図を探す
        from uedock.games.tetris.engine import openers

        meiso = next(t for t in openers.OPENER_TEMPLATES if t.name_ja == "迷走砲")
        worker, _received = self._opener_worker()
        rec = _recognition(current_piece="L", hold_piece="S", next_queue=("O", "J", "I", "T", "Z"), filled_cells=((19, 0),))
        self.cold_clear.poll_suggestion.return_value = _move("A")
        with patch("uedock.games.tetris.worker.recognize", return_value=rec):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
                worker._tick_once(capture=MagicMock())
            worker._opener_continuing = meiso
            worker._opener_finished_section = "1巡目とミノ順"
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
                worker._tick_once(capture=MagicMock())
        self.assertIsNone(worker._pc_search)

    def _reorder_setup(self, placed_cells, current, hold, next_queue):
        """迷走砲1巡目(I L S T Z O J)をI・Lまで置いた状態から、次の固定を確認させる。"""
        from uedock.games.tetris.worker import _OpenerRun
        from uedock.games.tetris.engine.openers import apply_step, choose_opener

        template, form, steps = choose_opener(list("ILSTZOJ"))
        if isinstance(placed_cells, int):
            placed_cells = steps[placed_cells].cells  # 図の手番号で指定
        worker, _received = self._opener_worker()
        board: set = set()
        for st in steps[:2]:
            board = apply_step(board, st.cells)
        worker._opener = _OpenerRun(template=template, form=form, steps=list(steps), board=set(board), index=2)
        worker._opener_locks = 2
        rec = _recognition(
            current_piece=current, hold_piece=hold, next_queue=next_queue, filled_cells=tuple(board | set(placed_cells))
        )
        self.cold_clear.poll_suggestion.return_value = _move("A")
        for i in range(3):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + 0.2 * i):
                with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                    if worker._opener is not None and worker._opener.index == 2:
                        worker._opener.awaiting_since = 1000.0
                    worker._tick_once(capture=MagicMock())
        return worker, steps

    def test_placing_a_later_step_first_keeps_the_template(self) -> None:
        # 手順を入れ替えても図は
        # 変わらないのに、提示の順番どおりでないと中断していた。Sの代わりにSをHOLDして次の手の
        # Tを図の位置に置いた場合も、残り(S Z O J)を組み直して続けること。
        worker, steps = self._reorder_setup(3, "Z", "S", ("O", "J", "L", "T", "I"))
        self.assertIsNotNone(worker._opener, "手順の前後で中断した")
        self.assertEqual(worker._opener.index, 3)
        self.assertEqual(worker._opener_locks, 3)
        remaining = sorted(st.piece for st in worker._opener.steps[3:])
        self.assertEqual(remaining, sorted("SOJZ"))

    # 右に2列ぶんの穴がある盤面。T を穴に入れると下の1行が消え、残りの Z は1行下がる
    CLEAR_BOARD = frozenset({(19, c) for c in range(10) if c not in (7, 8, 9)} | {(18, 0), (18, 1)})
    CLEAR_T = ((18, 8), (19, 7), (19, 8), (19, 9))
    CLEAR_Z = ((17, 2), (17, 3), (18, 3), (18, 4))

    def _clearing_reorder(self, *, garbage=0, after=None, next_queue=("S", "J", "L", "O", "I"), current="Z", ticks=3, step=0.1, pieces=()):
        """Z→T の手順で、先に T を置いて1行消した盤面を見せる。"""
        from uedock.games.tetris.worker import _OpenerRun
        from uedock.games.tetris.engine.openers import FormItem, OpenerForm, OpenerStep, apply_step, choose_opener

        template, _form, _steps = choose_opener(list("ILSTZOJ"))
        worker, received = self._opener_worker()
        up = lambda cells: {(r - garbage, c) for r, c in cells}  # noqa: E731
        t, z = tuple(sorted(up(self.CLEAR_T))), tuple(sorted(up(self.CLEAR_Z)))
        form = OpenerForm("試験の図", frozenset(up(self.CLEAR_BOARD)), (FormItem("Z", z), FormItem("T", t)), "")
        worker._opener = _OpenerRun(
            template=template, form=form, steps=[OpenerStep("Z", z, False, False), OpenerStep("T", t, False, True)], board=up(self.CLEAR_BOARD)
        )
        worker._opener.awaiting_since = 1000.0
        worker._opener.awaiting_pieces = pieces
        worker._opener_locks = 9
        cells = apply_step(up(self.CLEAR_BOARD), t) if after is None else after
        rec = _recognition(current_piece=current, next_queue=next_queue, filled_cells=tuple(cells))
        for r in range(20 - garbage, 20):
            for c in range(9):
                rec.board.grid[r][c] = "GARBAGE"
        rec = replace(rec, board_key=tuple(tuple(row) for row in rec.board.grid))
        self.cold_clear.poll_suggestion.return_value = None
        logs: list[str] = []
        worker._log_opener = logs.append
        for i in range(ticks):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + step * i):
                with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                    worker._tick_once(capture=MagicMock())
        return worker, received, logs

    def test_placing_a_later_clearing_step_first_keeps_the_template(self) -> None:
        # 2027-01-02 の実機: Z の前に T で2行消すと、1.6秒の間、消える前の高さに Z の提示が残ってから中断した
        worker, received, logs = self._clearing_reorder()
        self.assertIsNotNone(worker._opener, logs)
        self.assertEqual(worker._opener.index, 1)
        self.assertEqual(worker._opener_locks, 10)
        lowered = sorted((r + 1, c) for r, c in self.CLEAR_Z)
        self.assertEqual(sorted(worker._opener.current_step().cells), lowered, "消えた行のぶん下がっていない")
        self.assertEqual(sorted(received[-1].landing_cells), lowered)

    def test_a_later_clearing_step_that_cannot_be_continued_is_given_up_at_once(self) -> None:
        # 残りの Z がどこにも見えないので組めない
        worker, _received, logs = self._clearing_reorder(current="O", next_queue=("S", "J", "L", "O", "I"))
        self.assertIsNone(worker._opener, "組めないのに待ち続けている")
        self.assertTrue(any("中断" in x for x in logs), logs)

    def test_a_later_spin_with_garbage_ends_the_template(self) -> None:
        # おじゃまがあれば、Tスピンの後は AI の提示にする(手順どおりに置いた時と同じ)
        worker, _received, logs = self._clearing_reorder(garbage=2)
        self.assertIsNone(worker._opener)
        self.assertTrue(worker._opener_spun_with_garbage)
        self.assertTrue(any("図を置き終えた" in x for x in logs), logs)

    def test_another_piece_clearing_the_same_rows_is_not_taken_for_the_later_step(self) -> None:
        # 11:26 の録画の再生: 図に無い T で2行消したのを、同じ穴を埋める L を先に置いたと取り違えた
        worker, _received, _logs = self._clearing_reorder(pieces=("T", "S", "S"))
        self.assertEqual(worker._opener.index, 1, "置いたミノと合うのに受け入れていない")
        worker, _received, logs = self._clearing_reorder(pieces=("L", "S", "S"))
        self.assertFalse(any("先に置いた" in x for x in logs), logs)

    def test_a_partly_read_board_is_not_taken_for_a_later_clearing_step(self) -> None:
        from uedock.games.tetris.engine.openers import apply_step

        after = sorted(apply_step(set(self.CLEAR_BOARD), self.CLEAR_T))[1:]  # 1マス読めていない
        worker, _received, logs = self._clearing_reorder(after=after)
        self.assertIsNotNone(worker._opener, logs)
        self.assertEqual(worker._opener.index, 0)

    def test_placing_a_piece_off_the_form_still_abandons_the_template(self) -> None:
        # 図に無い位置に置いたら従来どおり中断する
        worker, _steps = self._reorder_setup(((16, 4), (17, 4), (17, 5), (18, 4)), "Z", "S", ("O", "J", "L", "T", "I"))
        self.assertIsNone(worker._opener)

    def test_dpc_fills_in_the_seventh_piece_from_the_bag_head(self) -> None:
        # 操作ミノO・NEXT J L I T S・HOLD Z
        # (前の袋の繰り越し)で、7個目(Z)を補えず「DPC該当なし」になった。袋の先頭は操作ミノ。
        from uedock.games.tetris.engine.openers import choose_dpc

        self.assertIsNone(choose_dpc(list("OJLITS"), "Z"), "前提: 6個ではDPCの図が見つからない")
        worker, _received = self._opener_worker()
        worker._opener_locks = 20
        self.cold_clear.poll_suggestion.return_value = _move("A")
        rec = _recognition(current_piece="O", hold_piece="Z", next_queue=("J", "L", "I", "T", "S"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "DPCが始まっていない")
        self.assertEqual(worker._opener.template.name_ja, "DPC")

    def test_dpc_starts_after_holding_right_after_the_perfect_clear(self) -> None:
        # パフェ直後にHOLDして、操作ミノS(繰り越し)・HOLD T(袋の先頭)に
        # 入れ替わった手番でも、組めるDPCを案内すること(この手番はHOLD済みなのでHOLDしない手順)
        worker, _received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("A")
        rec = _recognition(current_piece="S", hold_piece="T", next_queue=("I", "L", "O", "Z", "S"))
        with patch("uedock.games.tetris.worker.recognize", return_value=rec):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
                worker._tick_once(capture=MagicMock())
            worker._opener_locks = 20
            worker._disallow_hold_active = True
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "DPCが始まっていない")
        self.assertEqual(worker._opener.template.name_ja, "DPC")
        self.assertEqual(worker._opener.steps[0].piece, "S")
        self.assertFalse(worker._opener.steps[0].use_hold)

    def test_perfect_clear_is_searched_after_a_cannon_only_third_bag(self) -> None:
        # 3巡目が砲のみ(TSDだけ)に
        # 縮小されて終わった後も、続きの図が無ければパフェを探すこと
        from uedock.games.tetris.engine import openers

        meiso = next(t for t in openers.OPENER_TEMPLATES if t.name_ja == "迷走砲")
        worker, _received = self._opener_worker()
        rows = ["......OOJI", "S..Z..OOJI", "SSZZ...JJI", "ILLST.JJOO"]
        board = tuple((16 + i, c) for i, row in enumerate(rows) for c, ch in enumerate(row) if ch != ".")
        rec = _recognition(current_piece="L", hold_piece="S", next_queue=("O", "J", "I", "T", "Z"), filled_cells=board)
        self.cold_clear.poll_suggestion.return_value = _move("A")
        with patch("uedock.games.tetris.worker.recognize", return_value=rec):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
                worker._tick_once(capture=MagicMock())
            worker._opener_continuing = meiso
            worker._opener_finished_section = "理想形 > 3巡目 - パフェ狙い"
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._pc_search)
        worker._pc_search.cancel.set()

    def test_opener_overrides_the_ai_suggestion_at_game_start(self) -> None:
        # 盤面・HOLDが空で1巡目のミノ順が分かる手番では、組めるテンプレの
        # 手をAIの提案の代わりに出し、テンプレ名をラベルに載せること。
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I", landing_cells=[(19, 5), (19, 6), (19, 7), (19, 8)])
        # I L S T Z O J → はちみつ砲(左)が組める(Iを最下段左に置く)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertEqual(worker._opener.template.name_ja, "はちみつ砲")
        shown = received[-1]
        self.assertEqual(shown.piece, "I")
        self.assertEqual(sorted(shown.landing_cells), [(19, 0), (19, 1), (19, 2), (19, 3)])
        self.assertIn("はちみつ砲", shown.label)
        self.assertTrue(shown.plan_steps, "テンプレの残り手順が読み筋として出ていない")

    def test_opener_advances_when_the_piece_is_placed_as_shown(self) -> None:
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        first_cells = tuple(worker._opener.steps[0].cells)
        # 提示どおりIを置いた: NEXTが進み、盤面にIの4マス。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "手順どおりなのにテンプレが中断された")
        self.assertEqual(worker._opener.index, 1)
        self.assertEqual(received[-1].piece, worker._opener.steps[1].piece)

    def test_opener_is_abandoned_when_the_piece_is_placed_elsewhere(self) -> None:
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("L", landing_cells=[(19, 0), (19, 1), (19, 2), (18, 2)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece=None, filled_cells=((19, 6), (19, 7), (19, 8), (19, 9)), next_queue=("S", "T", "Z", "O", "J")
                ),
            ):
                worker._tick_once(capture=MagicMock())
                self.assertIsNotNone(worker._opener, "未確認の盤面(1tick目)で即中断している")
                with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.7):
                    worker._tick_once(capture=MagicMock())  # 盤面を確認(2tick目)
        self.assertIsNone(worker._opener, "手順と違う置き方なのにテンプレが続いている")
        shown = [d for d in received if d is not None]
        self.assertEqual(shown[-1].piece, "L", "AIの提案に戻っていない")
        self.assertIsNone(shown[-1].label)

    def _place_first_opener_piece(self, cells, seconds: float):
        """はちみつ砲の1手目(横の I を (19, 0)〜(19, 3))の所に cells を置き、seconds 秒見続ける。"""
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("L", landing_cells=[(19, 7), (19, 8), (19, 9), (18, 9)])
        before = _recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))
        after = _recognition(current_piece=None, filled_cells=cells, next_queue=("S", "T", "Z", "O", "J"))
        for now, recognition in [(1000.0, before), (1000.05, before)] + [(1000.5 + i * 0.05, after) for i in range(round(seconds / 0.05) + 1)]:
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=now):
                with patch("uedock.games.tetris.worker.recognize", return_value=recognition):
                    worker._tick_once(capture=MagicMock())
        return worker, [d for d in received if d is not None]

    def test_opener_placement_overlapping_the_shown_one_is_noticed_at_once(self) -> None:
        # 2027-01-02 の実機: 縦の I の提示に対して横に置くと1マス重なり、はみ出しが3マスなので「違う置き方」と
        # みなされず、1.5秒の時間切れまで次の手の提示が出なかった
        for name, cells in (("1マス重なる", ((19, 3), (19, 4), (19, 5), (19, 6))), ("縦に置いた", ((16, 0), (17, 0), (18, 0), (19, 0)))):
            with self.subTest(name):
                worker, shown = self._place_first_opener_piece(cells, 0.2)
                # 縦に置いた盤面からは、別のテンプレに合流できる
                self.assertFalse(
                    worker._opener is not None and worker._opener.template.name_ja == "はちみつ砲",
                    "違う置き方なのにテンプレの手順を待ち続けている",
                )
                self.assertEqual(shown[-1].piece, "L", "次の手の提示が出ていない")

    def test_opener_keeps_waiting_while_the_new_cells_are_not_one_piece(self) -> None:
        # 着地の光で一部しか読めない時・余計なマスが付いた時は、置き方が違うとは言えない
        for cells in (((19, 0), (19, 1), (19, 2)), ((19, 0), (19, 1), (19, 2), (17, 2))):
            with self.subTest(cells):
                worker, _shown = self._place_first_opener_piece(cells, 0.3)
                self.assertIsNotNone(worker._opener)
                self.assertEqual(worker._opener.index, 0)

    def _clear_with_opener(self, frames):
        """1手目の I で一番下の行がそろうテンプレの途中を作り、(時刻, 埋まったマス, NEXT) を順に見せて、毎回の提示を返す。"""
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = None
        first = ("L", "S", "T", "Z", "O")
        for now in (1000.0, 1000.05):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=now):
                with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=first)):
                    worker._tick_once(capture=MagicMock())
        worker._opener.board = set(self.ROW_REST) | set(self.ABOVE)
        out = []
        for now, cells, queue in frames:
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=now):
                with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece=None, filled_cells=cells, next_queue=queue)):
                    worker._tick_once(capture=MagicMock())
            shown = received[-1]
            out.append(None if shown is None else tuple(sorted(shown.landing_cells)))
        return worker, out

    I_CELLS = ((19, 0), (19, 1), (19, 2), (19, 3))
    ROW_REST = tuple((19, c) for c in range(4, 10))  # I を置くとそろう
    ABOVE = ((18, 8), (18, 9))  # 消えた後に残る
    ABOVE_FALLEN = ((19, 8), (19, 9))

    def test_placed_opener_step_is_not_shown_again_while_rows_are_clearing(self) -> None:
        first, second = ("L", "S", "T", "Z", "O"), ("S", "T", "Z", "O", "J")
        before = self.ROW_REST + self.ABOVE
        t = 1000.2
        frames = [(t, before, first), (t + 0.1, before, first)]
        frames += [(t + 0.2 + i * 0.05, before + self.I_CELLS, first) for i in range(4)]  # 置いた
        frames += [(t + 0.5 + i * 0.05, self.ABOVE, first) for i in range(8)]  # 行が消え、置いた所がまた空いた
        frames += [(t + 1.0 + i * 0.05, self.ABOVE_FALLEN, second) for i in range(4)]
        worker, shown = self._clear_with_opener(frames)
        self.assertEqual(shown[1], self.I_CELLS, "前提: 置く前は1手目を出している")
        self.assertNotIn(self.I_CELLS, shown[4:], "置き終わった手をもう一度出している")
        self.assertEqual(worker._opener.index, 1, "消去の後に手順が進んでいない")
        self.assertIsNotNone(shown[-1], "次の手番になったのに提示が出ていない")

    def test_next_opener_step_is_shown_as_soon_as_rows_disappear_when_next_moves_first(self) -> None:
        # パフェの時は、そろった行が消える前にネクストが進む。その行を今の手番の消去と数えると、消えた後も提示が止まる
        first, second = ("L", "S", "T", "Z", "O"), ("S", "T", "Z", "O", "J")
        before = self.ROW_REST + self.ABOVE
        t = 1000.2
        frames = [(t, before, first), (t + 0.1, before, first)]
        frames += [(t + 0.2 + i * 0.05, before + self.I_CELLS, second) for i in range(8)]
        frames += [(t + 0.6 + i * 0.05, self.ABOVE_FALLEN, second) for i in range(4)]
        worker, shown = self._clear_with_opener(frames)
        self.assertEqual(worker._opener.index, 1)
        self.assertIsNotNone(shown[-1], "行が消えた後も提示が止まっている")
        self.assertNotEqual(shown[-1], self.I_CELLS)

    def test_opener_waits_for_a_partially_read_piece_instead_of_aborting(self) -> None:
        # 固定を検知したtickでは置いたばかりのミノが光って
        # 一部しか読めないことがある。厳密一致で即断すると手順どおりなのに
        # テンプレが中断した。期待するマスが揃うまで待って進めること。
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        first_cells = tuple(worker._opener.steps[0].cells)
        partial = first_cells[:2]
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=partial, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "一部しか読めていない段階で中断している")
        self.assertEqual(worker._opener.index, 0)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.6):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertEqual(worker._opener.index, 1)

    def test_plan_depth_limits_the_number_of_shown_steps(self) -> None:
        from uedock.games.tetris.engine.cold_clear_client import ColdClearMove

        worker = AssistWorker(_make_calibration(), self.cold_clear, debug_log_path=None, plan_depth=2)
        received: list[object] = []
        worker.draw_data_ready.connect(received.append)
        self.cold_clear.poll_suggestion.return_value = ColdClearMove(
            use_hold=False, piece="T", landing_cells=[(19, 0), (19, 1), (19, 2), (18, 1)], nodes=0, nps=0.0,
            placement={"location": {}, "spin": "none"},
            plan=[("O", [(19, 8), (19, 9), (18, 8), (18, 9)]), ("I", [(19, 4), (19, 5), (19, 6), (19, 7)])],
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            worker._tick_once(capture=MagicMock())
        self.assertEqual(len(received[-1].plan_steps), 1, "表示手数2なら読み筋は1手だけ")

    def test_opener_tracks_the_bag_position_from_the_first_turn(self) -> None:
        # 7個目のミノは「袋の位置」が分かるときだけ
        # 確定する。開幕(盤面空・HOLD空)を袋の先頭として固定数を数え、テンプレを
        # 中断したら位置不明(None)に戻すこと。
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertEqual(worker._opener_locks, 0, "開幕は袋の先頭")
        first_cells = tuple(worker._opener.steps[0].cells)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())  # 盤面を確定
        self.assertEqual(worker._opener.index, 1)
        self.assertEqual(worker._opener_locks, 1, "固定を確認するたびに数える")
        # 手順と異なる場所に1ミノ置いた → 中断。以後もAI提示の手として
        # 数え続ける(DPCの判定に使う)ので、中断の固定も含めて2個
        wrong = first_cells + ((17, 6), (17, 7), (16, 6), (16, 7))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1001.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=wrong, next_queue=("T", "Z", "O", "J", "L")),
            ):
                worker._tick_once(capture=MagicMock())
                with patch("uedock.games.tetris.worker.time.monotonic", return_value=1001.2):
                    worker._tick_once(capture=MagicMock())  # 盤面を確認
        self.assertIsNone(worker._opener, "手順と異なる盤面で中断していない")
        self.assertEqual(worker._opener_locks, 2, "中断した固定も数える")

    def test_reduced_opener_form_is_labeled_as_cannon_only(self) -> None:
        # 「パフェ狙い」の図なのにパフェにならない手が出た。
        # 必須ミノ(砲)だけに縮小した手順では、ラベルとログに縮小を明示する。
        from uedock.games.tetris.worker import _OpenerRun
        from uedock.games.tetris.engine.openers import OPENER_TEMPLATES

        meiso = next(t for t in OPENER_TEMPLATES if t.name_ja == "迷走砲")
        form = next(f for f in meiso.forms if "パフェ" in f.section)
        run = _OpenerRun(template=meiso, form=form, steps=[], board=set())
        run.steps = [object()] * (len(form.items) - 1)
        self.assertTrue(run.is_reduced())
        self.assertIn("砲のみ", run.label_section())
        run.steps = [object()] * len(form.items)
        self.assertFalse(run.is_reduced())
        self.assertNotIn("砲のみ", run.label_section())

    def _opener_after_first_lock(self):
        """はちみつ砲(I L S T Z O J)を開始し、Iを置いて手順1まで進めた状態を作る。"""

        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        steps = list(worker._opener.steps)
        first_cells = tuple(steps[0].cells)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertEqual(worker._opener.index, 1)
        self.assertIsNotNone(worker._opener.recovery_snapshot, "手順を進めた時点の状態が保存されていない")
        # 演出で盤面が読めない(recognize()がNone)tickが続き、認識状態がリセットされる
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1001.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                for _ in range(ticks_for(RECOGNITION_FAILURE_RESET_SEC)):
                    worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "認識欠落だけでテンプレを捨てている")
        self.assertTrue(worker._opener.recovery_pending)
        return worker, received, steps

    def test_opener_recovers_steps_placed_during_a_recognition_gap(self) -> None:
        # ライン消去の演出で盤面が読めない間にL・Sの2手が進み、
        # 演出明けの盤面が「次の1手(L)の期待盤面」と4マス以上ずれて即中断していた。
        # 最後に確定した状態から2手進んだ候補が盤面・手番に一致するので、
        # そこから手順を再開すること(別のキャプチャで2回一致してから確定)。
        worker, received, steps = self._opener_after_first_lock()
        placed = tuple(cell for st in steps[:3] for cell in st.cells)  # I, L, S
        after_gap = _recognition(current_piece="T", filled_cells=placed, next_queue=("Z", "O", "J", "I", "L"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
                self.assertTrue(worker._opener.recovery_pending, "1回の観測だけで確定している")
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "復元できずにテンプレを捨てている")
        self.assertFalse(worker._opener.recovery_pending)
        self.assertEqual(worker._opener.index, 3, "L・Sの2手ぶん進んでいない")
        self.assertEqual(worker._opener_locks, 3, "袋位置の固定数が復元ぶん進んでいない")
        shown = received[-1]
        self.assertEqual(shown.piece, steps[3].piece, "復元後の手(Z)が表示されていない")
        self.assertEqual(sorted(shown.landing_cells), sorted(steps[3].cells))

    def test_opener_recovers_three_steps_including_a_hold_during_the_gap(self) -> None:
        # 演出中にL・S、さらに「TをHOLDしてZを置く」まで進んだ(探索上限の3手)。
        # HOLDの中身とNEXTの消費(空のHOLDへの格納で1つ余分に進む)まで一致すること。
        worker, received, steps = self._opener_after_first_lock()
        placed = tuple(cell for st in steps[:4] for cell in st.cells)  # I, L, S, Z
        after_gap = _recognition(current_piece="O", hold_piece="T", filled_cells=placed, next_queue=("J", "I", "L", "S", "Z"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertFalse(worker._opener.recovery_pending)
        self.assertEqual(worker._opener.index, 4)
        self.assertEqual(received[-1].piece, "O")

    def test_recovery_timeout_counts_only_trustworthy_observation_time(self) -> None:
        # 有効観測1回→長い認識失敗→復帰、で
        # 認識できなかった時間を理由に中断しない(有効観測の累計で判定する)。
        worker, received, steps = self._opener_after_first_lock()
        wrong = tuple(steps[0].cells) + ((17, 6), (17, 7), (16, 6), (16, 7))
        bad = _recognition(current_piece="S", filled_cells=wrong, next_queue=("T", "Z", "O", "J", "I"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1003.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                for _ in range(3):
                    worker._tick_once(capture=MagicMock())
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1010.0):  # 実時間は8秒経過
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "認識できなかった時間を復元待ち時間に含めて中断している")
        self.assertEqual(worker._opener.recovery_observed_sec, 0.0)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1011.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
        self.assertAlmostEqual(worker._opener.recovery_observed_sec, 1.0)
        self.assertIsNotNone(worker._opener)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1013.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
        self.assertIsNone(worker._opener, "有効観測が累計3秒続いても中断していない")

    def test_recovery_confirmation_requires_consecutive_trustworthy_frames(self) -> None:
        # 候補A一致→無効観測(認識失敗)→候補A一致
        # では確定せず、改めて連続2回の一致を要求する。
        worker, received, steps = self._opener_after_first_lock()
        placed = tuple(cell for st in steps[:3] for cell in st.cells)
        after_gap = _recognition(current_piece="T", filled_cells=placed, next_queue=("Z", "O", "J", "I", "L"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                worker._tick_once(capture=MagicMock())
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
            self.assertTrue(worker._opener.recovery_pending, "無効観測を挟んだ一致で確定している")
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
        self.assertFalse(worker._opener.recovery_pending)
        self.assertEqual(worker._opener.index, 3)

    def test_recovery_log_reports_the_observed_wait(self) -> None:
        # 成功ログの待ち時間が常に0秒になっていた。
        worker, received, steps = self._opener_after_first_lock()
        logs: list[str] = []
        worker._log_opener = logs.append
        placed = tuple(cell for st in steps[:3] for cell in st.cells)
        after_gap = _recognition(current_piece="T", filled_cells=placed, next_queue=("Z", "O", "J", "I", "L"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.4):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
        self.assertFalse(worker._opener.recovery_pending)
        self.assertTrue(any("復元 2手進行" in t and "有効観測0.4秒" in t for t in logs), logs)

    def test_opener_recovers_when_nothing_was_placed_during_the_gap(self) -> None:
        # 演出中に手が進んでいなければ、同じ位置から続ける(誤って中断しない)。
        worker, received, steps = self._opener_after_first_lock()
        same = _recognition(current_piece="L", filled_cells=tuple(steps[0].cells), next_queue=("S", "T", "Z", "O", "J"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=same):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertFalse(worker._opener.recovery_pending)
        self.assertEqual(worker._opener.index, 1)
        self.assertEqual(received[-1].piece, "L")

    def test_opener_gives_up_after_a_gap_when_the_board_does_not_match_any_candidate(self) -> None:
        # 演出中に手順と違う場所へ置いた: どの候補にも一致しない。即断せず、
        # 信頼できる観測が一定時間続いてから中断する。
        worker, received, steps = self._opener_after_first_lock()
        wrong = tuple(steps[0].cells) + ((17, 6), (17, 7), (16, 6), (16, 7))
        bad = _recognition(current_piece="S", filled_cells=wrong, next_queue=("T", "Z", "O", "J", "I"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "不一致を1〜2回見ただけで中断している")
        self.assertTrue(worker._opener.recovery_pending)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0 + worker.OPENER_RECOVERY_TIMEOUT_SEC):
            with patch("uedock.games.tetris.worker.recognize", return_value=bad):
                worker._tick_once(capture=MagicMock())
        self.assertIsNone(worker._opener, "復元できないまま時間が過ぎても中断していない")
        self.assertIsNone(worker._opener_locks)

    def test_stale_template_move_is_not_shown_while_recovery_is_pending(self) -> None:
        # 復元待ち(手順位置が不明)に入った時点で
        # 表示中のドットを消し、復元が確定するまで新しい手も出さない。
        worker, received, steps = self._opener_after_first_lock()
        self.assertIsNone(received[-1], "復元待ちに入ったのに古い手(L)を表示したままにしている")
        placed = tuple(cell for st in steps[:3] for cell in st.cells)
        after_gap = _recognition(current_piece="T", filled_cells=placed, next_queue=("Z", "O", "J", "I", "L"))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=after_gap):
                worker._tick_once(capture=MagicMock())
        self.assertTrue(worker._opener.recovery_pending)
        self.assertIsNone(received[-1], "復元が確定する前に手を出している")

    def test_opener_start_ignores_tolerated_extra_cells_in_its_base_board(self) -> None:
        # 図を選ぶときに許容した余分なマス
        # (TSD直後の光っている残像など、色不明のブロック3つ)を基準の盤面に
        # 取り込んでいたため、手順どおりに置いても期待盤面(幻のマス入り)と
        # 一致せず中断した。基準は図の既存セルにし、余分なマスは期待外として扱う。
        from uedock.games.tetris.engine.openers import apply_step, choose_opener

        worker, received = self._opener_worker()
        tpl, form, steps = choose_opener(list("ILSTZOJ"))
        board: set = set()
        for step in steps:
            board = apply_step(board, step.cells)
        worker._opener_continuing = tpl
        worker._opener_locks = len(steps)
        phantom = {(10, 4), (10, 5), (11, 3)}  # 図に無い余分なマス(3つまで許容)
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(11, 0), (11, 1), (11, 2), (10, 1)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece="T", hold_piece="J", filled_cells=tuple(board | phantom), next_queue=("O", "S", "Z", "I", "J")
                ),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "余分なマス3つで2巡目の図が見つからない")
        self.assertEqual(worker._opener.board, board, "基準の盤面に幻のマスが混入している")
        # 提案どおりに1手目を置いた(幻のマスは消えた) → 手順が進む(中断しない)
        first = worker._opener.steps[0]
        after = apply_step(board, first.cells)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, hold_piece="J", filled_cells=tuple(after), next_queue=("S", "Z", "I", "J", "L")),
            ):
                worker._tick_once(capture=MagicMock())
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.7):
                with patch(
                    "uedock.games.tetris.worker.recognize",
                    return_value=_recognition(current_piece=None, hold_piece="J", filled_cells=tuple(after), next_queue=("S", "Z", "I", "J", "L")),
                ):
                    worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "手順どおりに置いたのに中断した")
        self.assertEqual(worker._opener.index, 1)

    def test_opener_is_not_abandoned_on_the_first_tick_of_a_garbage_rise(self) -> None:
        # 確認待ち中におじゃまが1段せり上がると、
        # 座標をずらす前(未確認の1tick目)に期待外4マス以上で即中断していた。
        # 未確認の盤面では即中断せず、確認後にずらしてから手順を進めること。
        from dataclasses import replace

        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        steps = list(worker._opener.steps)
        first_cells = tuple(steps[0].cells)  # I: (19,0)〜(19,3)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())  # 盤面を確定
        self.assertEqual(worker._opener.index, 1)
        third_before = worker._opener.steps[2].cells
        # Lを提案どおりに置いた瞬間に1段せり上がった盤面が観測される(行19はGARBAGE)
        placed = first_cells + tuple(steps[1].cells)
        risen = _recognition(
            current_piece=None, filled_cells=tuple((r - 1, c) for r, c in placed), next_queue=("T", "Z", "O", "J", "L")
        )
        for c in range(10):
            if c != 4:
                risen.board.grid[19][c] = "GARBAGE"
        risen = replace(risen, board_key=tuple(tuple(row) for row in risen.board.grid))
        # 固定+せり上がりは「あり得ない変化」として盤面の信頼判定に弾かれ、
        # BOARD_TRUST_TIMEOUT_SEC(1秒)後に強制受理される。
        with patch("uedock.games.tetris.worker.recognize", return_value=risen):
            for t in (1001.0, 1001.2, 1002.1, 1002.3):
                with patch("uedock.games.tetris.worker.time.monotonic", return_value=t):
                    worker._tick_once(capture=MagicMock())
                self.assertIsNotNone(worker._opener, f"せり上がり後 t={t} で中断している")
        self.assertEqual(worker._opener.index, 2, "せり上がり後に手順が進んでいない")
        self.assertEqual(sorted(worker._opener.steps[2].cells), sorted((r - 1, c) for r, c in third_before), "手順が上へずれていない")

    def test_recovery_gives_up_immediately_when_a_new_game_starts(self) -> None:
        # 復元待ち中にメニューを挟んで新しい対局が
        # 始まった(盤面空・HOLD空)。3秒待たずに諦め、同じtickで新しいテンプレを始める。
        worker, received, steps = self._opener_after_first_lock()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1002.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener)
        self.assertFalse(worker._opener.recovery_pending, "新しい対局なのに復元待ちのまま")
        self.assertEqual(worker._opener.index, 0, "新しいテンプレが始まっていない")
        self.assertEqual(worker._opener_locks, 0)

    def test_opener_continues_after_a_garbage_rise_by_shifting_the_steps_up(self) -> None:
        # おじゃまがせり上がってもテンプレの形は
        # その上に載るので続行する。手順の座標をせり上がった行数ぶん上へずらす。
        worker, received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        first_cells = tuple(worker._opener.steps[0].cells)  # I: (19,0)〜(19,3)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, filled_cells=first_cells, next_queue=("S", "T", "Z", "O", "J")),
            ):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())  # 盤面を確定
        self.assertEqual(worker._opener.index, 1)
        second_before = worker._opener.steps[1].cells

        # おじゃま2行: Iが2行上へ、最下2行はGARBAGE(1列だけ穴)
        risen = _recognition(
            current_piece="L", filled_cells=tuple((r - 2, c) for r, c in first_cells), next_queue=("S", "T", "Z", "O", "J")
        )
        for r in (18, 19):
            for c in range(10):
                if c != 4:
                    risen.board.grid[r][c] = "GARBAGE"
        from dataclasses import replace
        risen = replace(risen, board_key=tuple(tuple(row) for row in risen.board.grid))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.8):
            with patch("uedock.games.tetris.worker.recognize", return_value=risen):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "おじゃまでテンプレが中断されている")
        self.assertEqual(
            sorted(worker._opener.steps[1].cells), sorted((r - 2, c) for r, c in second_before), "手順が上へずれていない"
        )

    def test_opener_continues_into_the_second_bag_with_a_matching_form(self) -> None:
        # 1巡目を置き終えると通常のAI提案に戻り、2巡目が
        # テンプレと別物になっていた。置き終えた盤面に既存ブロックが一致する
        # 次の図(2巡目)を同じテンプレから探して続けること。
        from uedock.games.tetris.engine.openers import OPENER_TEMPLATES, apply_step, choose_opener

        worker, received = self._opener_worker()
        tpl, form, steps = choose_opener(list("ILSTZOJ"))
        board: set = set()
        for step in steps:
            board = apply_step(board, step.cells)
        # 1巡目を置き終えた直後の状態を作る: 続きを探すテンプレと、盤面・HOLD=J、
        # 1巡目で固定した数(HOLDのJと合わせて袋1個ぶん=7個を配り終えた)。
        worker._opener_continuing = tpl
        worker._opener_locks = len(steps)
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(11, 0), (11, 1), (11, 2), (10, 1)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece="T", hold_piece="J", filled_cells=tuple(board), next_queue=("O", "S", "Z", "I", "J")
                ),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "2巡目の図が始まっていない")
        self.assertIn("2巡目", worker._opener.form.section)
        shown = received[-1]
        self.assertIn("2巡目", shown.label)
        self.assertEqual(shown.piece, worker._opener.steps[0].piece)

    def test_next_form_is_found_even_with_garbage_rows_under_the_stack(self) -> None:
        # TST/TSDまでは妨害にかかわらず積む。
        # おじゃま行の上に載った1巡目の形からでも、2巡目の図を見つけること。
        from uedock.games.tetris.engine.openers import apply_step, choose_opener

        worker, received = self._opener_worker()
        tpl, form, steps = choose_opener(list("ILSTZOJ"))
        board: set = set()
        for step in steps:
            board = apply_step(board, step.cells)
        risen = {(r - 2, c) for r, c in board}  # おじゃま2行ぶん上へ
        worker._opener_continuing = tpl
        worker._opener_locks = len(steps)
        rec = _recognition(current_piece="T", hold_piece="J", filled_cells=tuple(risen), next_queue=("O", "S", "Z", "I", "J"))
        for r in (18, 19):
            for c in range(10):
                if c != 3:
                    rec.board.grid[r][c] = "GARBAGE"
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(9, 0), (9, 1), (9, 2), (8, 1)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "おじゃまがあると2巡目の図が見つからない")
        self.assertIn("2巡目", worker._opener.form.section)
        # 手順の座標はおじゃま2行ぶん上にずれている(最下段のマスは行17以下)。
        self.assertTrue(all(r <= 17 for st in worker._opener.steps for r, _c in st.cells))

    def test_search_for_the_next_form_keeps_going_until_the_board_is_readable(self) -> None:
        # 図を置き終えた直後は最後のミノが読み切れていないことがある。1回
        # 見つからなくても諦めず、読めた時点で次の図を始めること。
        from uedock.games.tetris.engine.openers import apply_step, choose_opener

        # 局面は test_opener_continues_into_the_second_bag_with_a_matching_form と同じ
        # (以前は1巡目SLIOJZT・HOLD=Lだったが、その局面は袋2の7種がすべて判明
        # 済みで、旧known_sequenceが根拠なく足していた架空のLがないと組めない)。
        worker, received = self._opener_worker()
        tpl, form, steps = choose_opener(list("ILSTZOJ"))
        board: set = set()
        for step in steps:
            board = apply_step(board, step.cells)
        worker._opener_continuing = tpl
        worker._opener_locks = len(steps)
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(11, 0), (11, 1), (11, 2), (10, 1)])
        missing = set(board) - set(steps[-1].cells)  # 最後に置いたミノがまだ読めていない
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="J", filled_cells=tuple(missing), next_queue=("O", "S", "Z", "I", "J")),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNone(worker._opener)
        self.assertIsNotNone(worker._opener_continuing, "1回見つからないだけで諦めている")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.3):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece="J", filled_cells=tuple(board), next_queue=("O", "S", "Z", "I", "J")),
            ):
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "盤面が読めた後も2巡目が始まらない")
        self.assertIn("2巡目", worker._opener.form.section)

    def test_remaining_opener_steps_shift_down_after_a_line_clear(self) -> None:
        # パフェ狙いの図はTSDのTとその後に置くミノが「消える前」
        # の座標で描かれている。TSDで2行消えた後、次の手(L)の座標をずらさずに
        # いたため、宙に浮いた位置になり提案が捨てられて何も表示されなかった。
        from uedock.games.tetris.worker import _OpenerRun
        from uedock.games.tetris.engine.openers import OPENER_TEMPLATES, OpenerStep

        worker, received = self._opener_worker()
        # 盤面: 18・19行目が col 4〜6 の穴を除いて埋まっている(TSDのスロット)。
        board = {(r, c) for r in (18, 19) for c in range(10) if c not in (4, 5, 6)} | {(19, 4), (19, 6)}
        tsd = ((18, 4), (18, 5), (18, 6), (19, 5))
        next_l = ((15, 4), (15, 5), (16, 5), (17, 5))
        tpl = OPENER_TEMPLATES[0]
        worker._opener = _OpenerRun(
            template=tpl, form=tpl.forms[0], steps=[OpenerStep("T", tsd, False), OpenerStep("L", next_l, False)], board=set(board)
        )
        worker._opener.awaiting_since = 999.0
        # TSDを打った後の盤面: 18・19行目が消え、残り(なし)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            worker._check_opener_progress(_recognition(current_piece="L", filled_cells=()))
        self.assertIsNotNone(worker._opener)
        self.assertEqual(worker._opener.index, 1)
        self.assertEqual(
            sorted(worker._opener.steps[1].cells), sorted((r + 2, c) for r, c in next_l), "消去後に残りの手がずれていない"
        )

    def test_opener_is_not_started_when_disabled(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNone(self.worker._opener)

    def test_recognition_failure_does_not_clear_the_suggestion(self) -> None:
        # 仕様「提示した配置は、実際にミノを置くまで変更しない」の回帰テスト。
        # 認識できないことは「置いた」ことを意味しないので、提案を消す理由に
        # ならない。以前は認識失敗が5tick続くと提案をクリアしていたため、
        # 実機の録画解析で、提案が表示されていない時間が稼働時間の46%
        # (76.2秒/167秒)に達し、その合計が認識失敗の合計時間(78.7秒)と
        # ほぼ一致していた。特に積みが高いほど認識失敗が長引くため
        # (top<=8で平均1.08秒・最大8.09秒)、支援が最も必要な局面で提案が
        # 消えるという本末転倒な挙動になっていた。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        with patch("uedock.games.tetris.worker.recognize", return_value=None):
            for _ in range(ticks_for(RECOGNITION_FAILURE_RESET_SEC) * 3):
                self.worker._tick_once(capture=MagicMock())

        self.assertIsNotNone(
            self.received_draw_data[-1],
            f"認識失敗で提案が消えた: {self.received_draw_data[-1]}",
        )
        self.assertIsNotNone(self.worker._last_valid_draw_data)

    def test_very_long_recognition_failure_eventually_clears_the_suggestion(self) -> None:
        # 認識失敗中も提案は維持するが、対局終了後の結果画面や映像の途絶では
        # 認識失敗が延々と続き、その間はSTALE_DRAW_DATA_TIMEOUT_SECの判定にも
        # 到達しない(認識に成功したtickでしか評価されないため)。無関係な画面に
        # 提案が残り続けないよう、上限を超えたらクリアすること。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        limit = AssistWorker.SUGGESTION_HOLD_DURING_FAILURE_SEC
        # 認識失敗が始まる(この時刻が起点になる)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                for _ in range(ticks_for(RECOGNITION_FAILURE_RESET_SEC)):
                    self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # 起点から上限手前まではまだ維持される
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1 + limit - 0.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # 上限を超えたらクリアされる
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1 + limit + 0.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=None):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNone(self.received_draw_data[-1])

    def test_lock_is_detected_even_when_the_current_piece_image_is_unreadable(self) -> None:
        # 有識者資料[001]「認識の部分成功を返す」への対応の回帰テスト。
        # 以前は操作ミノが画像から読めないと、正しく読めていた盤面・NEXT・
        # HOLDまで丸ごと捨てて全体を失敗扱いにしていた。実機では認識失敗が
        # 稼働時間の45%を占めており、その間は手番の進行もHOLDの変化も
        # 追えなくなっていた。操作ミノの種類はNEXT履歴からも求められるので、
        # 画像から読めないことは全体の失敗を意味しない。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="Z")):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # 操作ミノは画像から読めない(current_piece=None)が、NEXTは進んでおり
        # HOLDは変わっていない = 通常の固定。これを検出できること。
        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece=None, hold_piece="Z", next_queue=("L", "J", "S", "Z", "I")
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNone(
            self.received_draw_data[-1],
            "操作ミノが読めないだけで固定検出が止まっている",
        )
        # NEXT履歴から新しい操作ミノを決められていること
        self.assertEqual(self.worker._last_current_piece, "O")

    def test_unreadable_current_piece_is_not_counted_as_disagreement(self) -> None:
        # 画像から読めなかっただけの場合を「NEXT履歴との食い違い」として
        # 数えると、認識が苦しい高積み局面ほど誤って画像側へ再同期して
        # しまう(読めていない値を正としてしまう)。
        self.cold_clear.poll_suggestion.return_value = _move("O")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", next_queue=("L", "J", "S", "Z", "I")),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_current_piece, "O")

        for _ in range(ticks_for(AssistWorker.CURRENT_PIECE_DESYNC_SEC) * 2):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece=None, next_queue=("L", "J", "S", "Z", "I")),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertEqual(
            self.worker._last_current_piece, "O", "読めない値へ再同期してしまっている"
        )

    def test_garbage_rise_triggers_a_new_suggestion_within_the_same_turn(self) -> None:
        # 仕様「最善手は、相手からの妨害で段がせりあがる場合を除き、表示を
        # 切り替えない」の“除き”にあたる明示的な例外の回帰テスト。
        # せり上がると着地位置が丸ごとずれるため、同じ手番の途中でも計算し直す。
        # これが無かったため、攻撃を受けても次の固定まで提案が更新されず、
        # 実機で「相手の攻撃に追い付かず、人間の独断で決めてしまう」と
        # 報告された。
        bottom = tuple((19, c) for c in range(10) if c != 3)

        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(18, 0)])
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", filled_cells=bottom)):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(len(self.received_draw_data), 1)

        # 同じ手番のまま(NEXTは進んでいない)、おじゃまが1行せり上がる。
        risen = tuple((18, c) for c in range(10) if c != 3) + tuple(
            (19, c) for c in range(10) if c != 5
        )
        self.cold_clear.start_thinking.reset_mock()
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(17, 0)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", filled_cells=risen),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.start_thinking.assert_called_once()
        self.assertEqual(len(self.received_draw_data), 2, "せり上がり後に提案が更新されていない")
        self.assertEqual(self.received_draw_data[-1].landing_cells, [(17, 0)])

    def test_rise_found_in_the_image_is_thought_about_in_the_same_tick(self) -> None:
        # ミノの固定と同時にせり上がると、盤面の増え方が「あり得ない変化」になる。画像から
        # せり上がりと分かっていれば、基準の更新や保険を待たずに、そのtickで考え直すこと。
        from dataclasses import replace

        bottom = tuple((19, c) for c in range(10) if c != 3)
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(18, 0)])
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", filled_cells=bottom)):
            for _ in range(3):
                self.worker._tick_once(capture=MagicMock())

        placed = tuple((14, c) for c in (0, 1, 2)) + ((13, 1),)
        risen = tuple((15, c) for c in range(10) if c != 3) + tuple(
            (r, c) for r in range(16, 20) for c in range(10) if c != 5
        )
        after = replace(
            _recognition(
                current_piece="O",
                next_queue=("L", "J", "S", "Z", "I"),
                filled_cells=placed + risen,
                # 光で一瞬読めないマスの確定待ちがあっても、要求を止めない
                pending_cells=((13, 1),),
            ),
            garbage_rise=4,
        )
        self.cold_clear.start_thinking.reset_mock()
        self.cold_clear.poll_suggestion.return_value = _move("O", landing_cells=[(13, 4)])
        with patch("uedock.games.tetris.worker.recognize", return_value=after):
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        board = self.cold_clear.start_thinking.call_args.args[0]
        self.assertIsNotNone(board.grid[15][0], "せり上がった後の盤面で考えていない")

        # 次のtickからは普通の盤面として扱い、考え直しを繰り返さない
        self.cold_clear.start_thinking.reset_mock()
        with patch("uedock.games.tetris.worker.recognize", return_value=replace(after, garbage_rise=0)):
            self.worker._tick_once(capture=MagicMock())
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_not_called()

    def test_stable_and_predicted_boards_are_passed_to_recognize_as_rise_references(self) -> None:
        self.cold_clear.poll_suggestion.return_value = _move("T")
        bottom = tuple((19, c) for c in range(10) if c != 3)
        rec = _recognition(current_piece="T", filled_cells=bottom)
        with patch("uedock.games.tetris.worker.recognize", return_value=rec) as mock_recognize:
            self.worker._tick_once(capture=MagicMock())
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(mock_recognize.call_args.kwargs["rise_references_hint"], (rec.board_key, None))

    def test_opener_shifts_once_when_the_rise_is_found_with_the_lock(self) -> None:
        # 固定と同じフレームで画像からせり上がりを見つけても、手順は1回だけ上へずれ、次の手へ進むこと
        from dataclasses import replace

        worker, _received = self._opener_worker()
        self.cold_clear.poll_suggestion.return_value = _move("I")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", next_queue=("L", "S", "T", "Z", "O"))):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        first_cells = tuple(worker._opener.steps[0].cells)
        second_before = worker._opener.steps[1].cells
        risen = _recognition(
            current_piece="L", filled_cells=tuple((r - 2, c) for r, c in first_cells), next_queue=("S", "T", "Z", "O", "J")
        )
        for r in (18, 19):
            for c in range(10):
                if c != 4:
                    risen.board.grid[r][c] = "GARBAGE"
        risen = replace(risen, board_key=tuple(tuple(row) for row in risen.board.grid))
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=replace(risen, garbage_rise=2)):
                worker._tick_once(capture=MagicMock())
            with patch("uedock.games.tetris.worker.recognize", return_value=risen):
                worker._tick_once(capture=MagicMock())
                worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(worker._opener, "せり上がりでテンプレが中断されている")
        self.assertEqual(worker._opener.index, 1, "置いた手が進んでいない")
        self.assertEqual(sorted(worker._opener.steps[1].cells), sorted((r - 2, c) for r, c in second_before))

    def test_garbage_rise_preserves_whether_hold_was_already_used(self) -> None:
        # せり上がりでの再計算は新しいミノの出現ではないので、この手番で
        # HOLDを使用済みかどうかの判定を作り直してはいけない。
        # 作り直すとFalseに戻り、既に使ったHOLDを前提とする提案を採用しうる。
        bottom = tuple((19, c) for c in range(10) if c != 3)
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(18, 0)])
        # 新規スポーン時にHOLDが変化している = この手番でHOLDを使った
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece="T", hold_piece="Z", filled_cells=bottom),
        ):
            self.worker._tick_once(capture=MagicMock())
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="T",
                hold_piece="I",
                next_queue=("L", "J", "S", "Z", "I"),
                filled_cells=bottom,
            ),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertTrue(self.worker._disallow_hold_active)

        risen = tuple((18, c) for c in range(10) if c != 3) + tuple(
            (19, c) for c in range(10) if c != 5
        )
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.5):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(
                    current_piece="T",
                    hold_piece="I",
                    next_queue=("L", "J", "S", "Z", "I"),
                    filled_cells=risen,
                ),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertTrue(
            self.worker._disallow_hold_active, "せり上がりでHOLD使用済みの判定が消えている"
        )

    def test_latency_report_is_written_once_enough_samples_are_collected(self) -> None:
        # 「提示が遅い」に対して、どの区間が遅いのかを推測ではなく実測で
        # 示すための計測(有識者資料[084][085])。十分な件数が貯まったら
        # 中央値・95百分位・最大値をログへ出し、貯めた分は捨てること
        # (貯め続けるとメモリを圧迫し、古い区間の値が混ざる)。
        written: list[str] = []
        log = MagicMock()
        log.write.side_effect = written.append
        self.worker._debug_log_file = log

        for i in range(AssistWorker.LATENCY_REPORT_SAMPLES):
            self.worker._record_latency("tick全体", 0.05)
            self.worker._record_latency("画像取得と認識", 0.03)
        self.worker._report_latency_if_ready()

        text = "".join(written)
        self.assertIn("処理時間の統計", text)
        self.assertIn("画像取得と認識", text)
        self.assertEqual(self.worker._latency_samples, {})

    def test_latency_report_is_not_written_before_enough_samples(self) -> None:
        log = MagicMock()
        self.worker._debug_log_file = log
        self.worker._record_latency("tick全体", 0.05)
        self.worker._report_latency_if_ready()
        log.write.assert_not_called()

    def test_cold_clear_timeout_does_not_stop_the_worker_loop(self) -> None:
        # 実機の回帰テスト。
        # Cold Clear 2が5秒間応答しなくなり、その例外がワーカースレッドの外まで
        # 伝播してループが停止した。認識も表示も同じスレッドなので、NEXTの表示が
        # 最後の値のまま固まり、提示も出なくなった。AIの不調は認識・表示まで
        # 巻き込んで止める理由にならない(有識者資料[114])。
        self.cold_clear.poll_suggestion.side_effect = TimeoutError(
            "Cold Clear 2から5.0秒間応答がありませんでした"
        )
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())  # 例外が外へ出ないこと

        self.assertTrue(self.worker._cold_clear_broken)
        self.cold_clear.close.assert_called_once()

        # 壊れている間は問い合わせを繰り返さない(1回あたり応答待ちの時間を
        # 丸ごと浪費し、認識まで止まるため)。
        self.cold_clear.poll_suggestion.reset_mock()
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.poll_suggestion.assert_not_called()

    def test_cold_clear_is_recreated_after_the_cooldown(self) -> None:
        # 壊れたら作り直して復帰できること。連打しても復帰しないので間隔を空ける。
        self.cold_clear.poll_suggestion.side_effect = TimeoutError("応答なし")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.assertTrue(self.worker._cold_clear_broken)

        cooldown = AssistWorker.COLD_CLEAR_RESTART_COOLDOWN_SEC
        new_client = MagicMock()
        # 待ち時間が明けたら、次のsignificant_changeで作り直される
        with patch("uedock.games.tetris.worker.ColdClearClient", return_value=new_client):
            with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + cooldown + 0.1):
                with patch(
                    "uedock.games.tetris.worker.recognize",
                    return_value=_recognition(
                        current_piece="O", next_queue=("L", "J", "S", "Z", "I")
                    ),
                ):
                    self.worker._tick_once(capture=MagicMock())

        self.assertFalse(self.worker._cold_clear_broken)
        self.assertIs(self.worker.cold_clear, new_client)
        new_client.start_thinking.assert_called_once()

    def test_broken_cold_clear_clears_the_displayed_suggestion(self) -> None:
        # 壊れる前の要求に対する答えはもう来ない。表示中の提案も根拠を失うので消す。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # POLL_INTERVAL_SECを超えた時刻にしないと、そもそも問い合わせが行われない。
        self.cold_clear.poll_suggestion.side_effect = OSError(22, "Invalid argument")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.assertIsNone(self.received_draw_data[-1])

    def test_timeout_insurance_does_not_change_the_displayed_placement(self) -> None:
        # 実機の回帰テスト。significant_changeはnext_advanced以外に、一定時間
        # 更新が無い場合の保険(MAX_SIGNIFICANT_CHANGE_SILENCE_SEC=1.5秒)でも
        # 発火する。ここで確定状態まで解除していたため、1手に1.5秒以上かけると
        # 同じ手番の途中で提案が別の配置へ差し替わっていた。実機ログでは
        # 1手あたり0.7回(90回/129手)発火しており、「少なくとも1回は提示が
        # 変わってどこに置けばよいか分からなくなる」という報告に一致する。
        # 初心者が1手に1.5秒以上かけるのは普通であり、仕様「提示した配置は、
        # 実際にミノを置くまで変更しない」に反する。
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 0)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())
        self.assertEqual(len(self.received_draw_data), 1)

        # 探索が深まって別の配置が返るようになる
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 5)])
        # タイムアウト保険が発火する時刻(ネクストは進んでいない)
        elapsed = AssistWorker.MAX_SIGNIFICANT_CHANGE_SILENCE_SEC + 0.1
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0 + elapsed):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())

        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(
            shown[-1].landing_cells, [(19, 0)], "タイムアウト保険で提示が差し替わっている"
        )

    def test_does_not_poll_before_any_position_was_sent(self) -> None:
        # 実機の回帰テスト。支援モードに入った直後、操作ミノがまだ読めないと
        # 局面を渡せない。それでも問い合わせていたため、考える対象が無い
        # Cold Clear 2から応答が返らず、応答待ちのタイムアウト(既定5秒)を
        # 丸ごと浪費していた(「開始してから5秒程度何も表示されない」)。
        rec = _recognition(current_piece=None, next_slots_raw=(None,) * 5)
        # 1tick目は局面を渡せずに戻る(ここでは問い合わせに到達しない)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                self.worker._tick_once(capture=MagicMock())

        # 2tick目はポーリング間隔を超えており、抑止が無ければ問い合わせてしまう。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=rec):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.poll_suggestion.assert_not_called()

    def test_poll_is_skipped_while_no_position_has_been_sent(self) -> None:
        # 二重の保険。局面を渡していない状態(_thinking_turn_keyがNone)では、
        # Cold Clear 2に考える対象が無いため応答が返らず、応答待ちの
        # タイムアウト(既定5秒)を丸ごと浪費する。通常は
        # _needs_start_thinkingにより先に要求へ進むが、その経路を通らずに
        # 問い合わせへ到達しても浪費しないことを保証する。
        self.worker._needs_start_thinking = False
        self.worker._thinking_turn_key = None
        self.worker._last_current_piece = "T"
        self.worker._confirmed_next_slots = ("O", "L", "J", "S", "Z")
        # タイムアウト保険が先に発火すると、その場でstart_thinkingが走って
        # しまい、この経路を検証できない。直前に発火した状態にしておく。
        self.worker._last_significant_change_time = 1000.4

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.5):
            with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
                self.worker._tick_once(capture=MagicMock())

        self.cold_clear.poll_suggestion.assert_not_called()

    def test_retries_start_thinking_every_tick_until_the_piece_is_known(self) -> None:
        # 渡せるようになったら即座に出せるよう、次の手やタイムアウト保険を
        # 待たずに毎tick試すこと。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(current_piece=None, next_slots_raw=(None,) * 5),
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertTrue(self.worker._needs_start_thinking)
        self.cold_clear.start_thinking.assert_not_called()

        # 次のtickで操作ミノが読めたら、ネクストが進んでいなくても要求する。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T")):
            self.worker._tick_once(capture=MagicMock())
        self.cold_clear.start_thinking.assert_called_once()
        self.assertFalse(self.worker._needs_start_thinking)

    def test_hold_swap_updates_the_current_piece_immediately(self) -> None:
        # 実機の回帰テスト。既存HOLDとの交換ではネクストが進まないため、
        # NEXT履歴から決めている操作ミノが古いまま残る。画像とは食い違い
        # 続け、8tick後の再同期で初めて入れ替わり、そのとき提示済みの配置まで
        # 解除されて手番の途中で提案が別のミノの配置へ差し替わっていた
        # (「Lミノ提示の後にIミノを提示する振動」)。交換を即座に反映して
        # 食い違い自体を起こさないこと(有識者資料[037])。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="I")
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_current_piece, "T")
        self.assertEqual(self.worker._prev_hold_piece, "I")

        # ホールド交換: 操作ミノTがHOLDへ入り、HOLDにあったIが操作ミノになる。
        # ネクストは進まない。
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", hold_piece="T")
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(self.worker._last_current_piece, "I", "HOLD交換が反映されていない")
        self.assertEqual(self.worker._prev_hold_piece, "T")
        self.assertTrue(self.worker._disallow_hold_active, "HOLD使用済みになっていない")

    def test_first_store_into_empty_hold_is_not_a_swap(self) -> None:
        # 実機の回帰テスト。HOLDが空の状態でホールドすると、操作中のミノは
        # HOLDへ入るが、代わりに出てくるミノはHOLDではなくNEXTの先頭である。
        # これを交換として扱うと、操作ミノに「空だったHOLDの中身」=Noneを
        # 入れてしまい、以降の局面がすべて壊れる。実機では2手目以降ずっと
        # 干渉が続く重大な不具合になった
        # (ログ:「HOLD交換を検出: 操作ミノ I -> None」)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece=None)
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_current_piece, "T")
        self.assertIsNone(self.worker._prev_hold_piece)

        # HOLDが空→Tへ。NEXTの進行はまだ観測できていない(同じ並びのまま)。
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="O", hold_piece="T")
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNotNone(
            self.worker._last_current_piece, "空HOLDへの初回格納を交換と誤認している"
        )

    def test_swap_is_not_declared_while_the_next_shift_is_undecided(self) -> None:
        # NEXTの移動量を判断できなかったtickを「進んでいない」とみなすと、
        # NEXTの進行が確定する前にHOLD欄の変化だけが先に見えた瞬間を
        # 交換と誤認する。確実に0と分かった場合だけ扱うこと。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="I")
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._last_current_piece, "T")

        # NEXTが全枠読めず移動量が判断できない状態で、HOLDだけが変化する。
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="I", hold_piece="T", next_slots_raw=(None,) * 5
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(
            self.worker._last_current_piece, "T", "移動量が不明なのに交換と断定している"
        )

    def test_hold_swap_does_not_change_the_displayed_placement(self) -> None:
        # 仕様「人間の置きミス、不要なHOLDも途中で変更しない」。
        # 交換の反映は内部の追跡だけで、表示中の配置には触れないこと。
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 0)])
        with patch(
            "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="I")
        ):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(len(self.received_draw_data), 1)

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=999.5):
            with patch(
                "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="I", hold_piece="T")
            ):
                self.worker._tick_once(capture=MagicMock())

        shown = [d for d in self.received_draw_data if d is not None]
        self.assertEqual(shown[-1].landing_cells, [(19, 0)], "HOLD交換で提示が変わっている")

    def test_unreadable_hold_does_not_discard_every_ai_result(self) -> None:
        # 要求時はHOLDが読めなければ直前の確定値を使う。照合側だけが生の値を
        # 使うと、HOLDが一瞬読めなくなっただけで必ず食い違い、その間の
        # AI結果がすべて棄却されて提示が遅れる。基準を揃えること。
        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 0)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            with patch(
                "uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="I")
            ):
                self.worker._tick_once(capture=MagicMock())
        self.received_draw_data.clear()

        # HOLDが読めないtick。「古い手番の結果」として棄却されてはいけない。
        written: list[str] = []
        log = MagicMock()
        log.write.side_effect = written.append
        self.worker._debug_log_file = log

        self.cold_clear.poll_suggestion.return_value = _move("T", landing_cells=[(19, 5)])
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.2):
            with patch(
                "uedock.games.tetris.worker.recognize",
                return_value=_recognition(current_piece="T", hold_piece=None, hold_known=False),
            ):
                self.worker._tick_once(capture=MagicMock())

        self.assertNotIn(
            "古い手番のAI結果を破棄",
            "".join(written),
            "HOLDが読めないだけでAI結果が棄却されている",
        )

    def test_lock_clears_the_executed_suggestion(self) -> None:
        # 固定を検出したら、役目を終えた提案を消すこと(置いたミノの上に
        # ドットが残り続けるのを防ぐ)。固定=NEXTが進み、かつHOLDが
        # 変わっていないこと(_detect_lock参照)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="Z")):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # NEXTが進み、HOLDは変わらない = 通常の固定。
        # このtickでは新しい提案が得られない状況にして、クリアだけを見る。
        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="O", hold_piece="Z", next_queue=("L", "J", "S", "Z", "I")
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNone(self.received_draw_data[-1])

    def test_unreadable_hold_does_not_overwrite_the_known_hold_state(self) -> None:
        # 有識者資料[035]への対応の回帰テスト。HOLD欄が読めなかっただけの
        # 状態を「空欄」と解釈すると、次に読めた時に「HOLDが変化した」と
        # 誤判定し、固定の検出を誤る(空HOLDへの初回格納は固定なしで
        # NEXTを消費するため)。読めない間は直前の確定値を維持すること。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="Z")):
            self.worker._tick_once(capture=MagicMock())
        self.assertEqual(self.worker._prev_hold_piece, "Z")

        # HOLD欄が読めない(空欄なのか不明なのか分からない)tick
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="O",
                hold_piece=None,
                hold_known=False,
                next_queue=("L", "J", "S", "Z", "I"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertEqual(
            self.worker._prev_hold_piece, "Z", "読めなかっただけのHOLDで確定値を上書きしている"
        )

    def test_lock_is_not_declared_while_the_hold_state_is_unknown(self) -> None:
        # HOLDの変化の有無が分からない間は、固定と断定しない
        # (誤って実行前の提案を消さない方へ倒す)。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece="Z")):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="O",
                hold_piece=None,
                hold_known=False,
                next_queue=("L", "J", "S", "Z", "I"),
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNotNone(
            self.received_draw_data[-1], "HOLDが不明なのに固定と断定して提案を消している"
        )

    def test_first_hold_from_empty_is_not_treated_as_a_lock(self) -> None:
        # HOLDが空の状態でホールドすると、固定していないのにNEXTが1つ進む。
        # これを固定とみなすと、まだ置いていない提案を消してしまう。
        self.cold_clear.poll_suggestion.return_value = _move("T")
        with patch("uedock.games.tetris.worker.recognize", return_value=_recognition(current_piece="T", hold_piece=None)):
            self.worker._tick_once(capture=MagicMock())
        self.assertIsNotNone(self.received_draw_data[-1])

        # NEXTが進み、かつHOLDが空から埋まった = 初回のホールド(固定なし)
        self.cold_clear.poll_suggestion.return_value = None
        with patch(
            "uedock.games.tetris.worker.recognize",
            return_value=_recognition(
                current_piece="O", hold_piece="T", next_queue=("L", "J", "S", "Z", "I")
            ),
        ):
            self.worker._tick_once(capture=MagicMock())

        self.assertIsNotNone(
            self.received_draw_data[-1],
            "初回のホールドを固定と誤判定して提案を消している",
        )

    def test_stabilize_recognition_uses_raw_value_before_anything_has_ever_stabilized(self) -> None:
        # Tetris99のAI「ジェフ」の「安定した画像が得られるまで待機してから
        # 状態を読み取る」設計を参考にした_stabilize_recognitionの回帰テスト。
        # アプリ起動直後、まだ一度も安定した認識結果が得られていない場合は、
        # 反応の遅れを避けるため生の値をそのまま使うべき。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            result = self.worker._stabilize_recognition(_recognition(current_piece="A"))
        self.assertEqual(result.current_piece, "A")

    def test_stabilize_recognition_passes_through_with_the_default_setting(self) -> None:
        # 既定値では待たずに最新の認識結果をそのまま使うこと。
        # 実機の計測で、この待機が「提示が遅い」の主因(足止め中央値4tick、
        # 1tick約80msなので約320ms、95百分位で1.2〜1.4秒)と判明したため、
        # 項目ごとの個別対策に役割を譲って通り抜けるようにした。
        self.assertEqual(AssistWorker.RECOGNITION_STABILITY_TICKS, 1)
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            first = self.worker._stabilize_recognition(_recognition(current_piece="A"))
        self.assertEqual(first.current_piece, "A")
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.01):
            second = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(second.current_piece, "B", "既定値なのに待機している")

    def test_stabilize_recognition_ignores_single_tick_noise(self) -> None:
        # 既定値は1(=この層を通り抜ける)なので、機構そのものを検証するために
        # 明示的に3へ差し替える。値を戻したくなったときの保険として残す。
        self.worker.RECOGNITION_STABILITY_TICKS = 3
        # 意味のある変化(current_piece等)が1〜2tickだけ観測されても、
        # RECOGNITION_STABILITY_TICKS回連続で確認できるまでは、直前に
        # 安定していた結果を使い続けるべき(1枚の画像だけで即断しない)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            for _ in range(self.worker.RECOGNITION_STABILITY_TICKS):
                stable = self.worker._stabilize_recognition(_recognition(current_piece="A"))
        self.assertEqual(stable.current_piece, "A")  # ここでAとして確定済み

        # ノイズで1tickだけ別の値(B)が観測される。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.01):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "A")  # まだAのまま維持される

        # 次のtickで元のAに戻る。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.02):
            result = self.worker._stabilize_recognition(_recognition(current_piece="A"))
        self.assertEqual(result.current_piece, "A")

    def test_stabilize_recognition_confirms_after_enough_consecutive_ticks(self) -> None:
        # 既定値は1(=この層を通り抜ける)なので、機構そのものを検証するために
        # 明示的に3へ差し替える。値を戻したくなったときの保険として残す。
        self.worker.RECOGNITION_STABILITY_TICKS = 3
        # RECOGNITION_STABILITY_TICKS回連続で同じ新しい内容が観測されたら、
        # 本物の変化として確定し、以降の提案生成に反映されるべき。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            for _ in range(self.worker.RECOGNITION_STABILITY_TICKS):
                self.worker._stabilize_recognition(_recognition(current_piece="A"))

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.1):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "A")  # 1回目: まだ確定しない

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.11):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "A")  # 2回目: まだ確定しない

        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.12):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "B")  # 3回目連続で確定

    def test_stabilize_recognition_forces_adoption_after_timeout(self) -> None:
        # 既定値は1(=この層を通り抜ける)なので、機構そのものを検証するために
        # 明示的に3へ差し替える。値を戻したくなったときの保険として残す。
        self.worker.RECOGNITION_STABILITY_TICKS = 3
        # 新しい値がRECOGNITION_STABILITY_TICKS回連続では確認できなくても、
        # その値が観測され始めてからRECOGNITION_STABILITY_TIMEOUT_SEC以上
        # 経過したら、汚れている可能性を承知の上で強制的に採用すべき
        # (安定待ちの導入によって「いつまでも提案が更新されない」事態を
        # 新たに生まないための保険)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.0):
            for _ in range(self.worker.RECOGNITION_STABILITY_TICKS):
                self.worker._stabilize_recognition(_recognition(current_piece="A"))

        timeout = AssistWorker.RECOGNITION_STABILITY_TIMEOUT_SEC
        # 新しい値Bが観測され始める(まだRECOGNITION_STABILITY_TICKS回には届かない)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.001):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "A")  # まだタイムアウト前

        # Bが観測され始めた時刻からtimeout以上経過(2回目の観測のまま)。
        with patch("uedock.games.tetris.worker.time.monotonic", return_value=1000.001 + timeout + 0.1):
            result = self.worker._stabilize_recognition(_recognition(current_piece="B"))
        self.assertEqual(result.current_piece, "B")  # タイムアウト超過で強制採用


if __name__ == "__main__":
    unittest.main()


class TestGarbageRowCount(unittest.TestCase):
    """消去演出で灰色に読まれた全埋まり行はおじゃまではない。"""

    def test_fully_filled_gray_rows_are_not_garbage(self) -> None:
        from uedock.games.tetris.worker import _garbage_row_count

        board = BoardState()
        for r in (18, 19):
            for c in range(10):
                board.grid[r][c] = "GARBAGE"
        self.assertEqual(_garbage_row_count(board), 0)

    def test_garbage_rows_with_a_hole_are_counted(self) -> None:
        from uedock.games.tetris.worker import _garbage_row_count

        board = BoardState()
        for r in (18, 19):
            for c in range(10):
                board.grid[r][c] = None if c == 3 else "GARBAGE"
        self.assertEqual(_garbage_row_count(board), 2)

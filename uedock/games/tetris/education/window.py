"""教育モードの練習ウィンドウ(PySide6)。

UED のメイン画面の中(1280×720)に収まるように並べる:
- 上に1行の状態、左にHOLD・候補・消した役、中央に盤面とNEXT5
- 右に推奨の文、「読み筋」「表示する候補」「設定」のタブ、戻す/リセット

ゲームの規則と状態はrules.GameStateが持ち、ここは描画と入力だけを担当する。
推奨手の表示(第2段階)はこのウィンドウに重ねる想定で、描画の関数を分けている。

盤面エディタ、1〜3巡目のツモ順設定(ドラッグで並べ替え)、
HOLD下の候補欄(ボタン・F2・コントローラーで循環切替、難度◎○△)、スクリーンショット。
"""

from __future__ import annotations

import functools
import random
import uuid
from datetime import datetime
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from uedock import i18n
from uedock.games.tetris.education import gamepad, keybindings
from uedock.games.tetris.education.advisor import (
    AI_ID,
    AI_LABEL,
    EXCLUDED_TEMPLATES,
    PC_ID,
    PC_ODDS_ID,
    REN_ID,
    REN_STACK_ID,
    SIX_THREE_ID,
    TDTD_ID,
    Advisor,
    Recommendation,
    candidate_templates,
    practice_engine,
)
from uedock.games.tetris.engine.openers import TD_TEMPLATE_NAMES
from uedock.games.tetris.education.reading import LineStep, Reading, place_text, stack_height
from uedock.games.tetris.education.six_three import WELL_COL
from uedock.games.tetris.education.rules import (
    COLS,
    GARBAGE,
    HIDDEN_ROWS,
    PIECES,
    ROWS,
    GameState,
    piece_cells,
    validate_bags,
)
from uedock.games.tetris.engine.srs_reach import difficulty_mark
from uedock.paths import app_root
from uedock.games.tetris.vision.piece_colors import PIECE_COLORS

SCREENSHOT_DIR = app_root() / "screenshots"
CANDIDATE_HEIGHT = 22  # 候補1つの高さ(いちばん多い14個でも HOLD の下に収まるように)
CANDIDATE_WIDTH = 170  # 候補欄の幅(テンプレ名と難度が1行に収まるように)

CELL = 28  # 1マスの描画サイズ(px)
REC_MIN_HEIGHT = 88  # 推奨手の説明の高さ(手順の長さで下の欄が上下しないように先に取っておく)
MINI_CELL = 7  # 読み筋の小さな盤面の1マス(px)
MINI_MIN_ROWS = 8  # 読み筋の小さな盤面に出す段数の下限
NEXT_CELL = 24  # NEXTの枠の1マス(px)
RIGHT_MIN_WIDTH = 600  # 右の欄の幅の下限(読み筋の文の行数を抑える)
READING_TAB, FILTER_TAB, SETTINGS_TAB = range(3)
HIDDEN_TEXT = "推奨を隠しています。「推奨」を表示にすると出ます。"
GHOST_ALPHA = 70
GUIDE_ALPHA = 56  # テンプレの図・パフェの手順の薄い表示(ブラウザー版と同じ濃さ 0.22)
# 押しっぱなしで連続入力する操作(方向キー・十字キー)。
REPEATABLE_ACTIONS = frozenset({"move_left", "move_right", "soft_drop"})
PAD_POLL_MS = 16  # コントローラーの読み取りと、押しっぱなしの連続入力の判定の間隔


class RepeatTracker:
    """押しっぱなしの連続入力(独自のキーリピート)。

    押された瞬間に1回、REPEATABLE_ACTIONSだけは delay_ms 後から interval_ms
    間隔で繰り返す(interval_ms=0なら止まるまで一気に動かす)。
    OSのキーリピートは使わない(単押しで2マス動いた)。
    """

    def __init__(self) -> None:
        self.pressed: set[str] = set()
        self.repeat_at: dict[str, float] = {}

    def update(
        self,
        actions: set[str],
        now_ms: float,
        perform,
        delay_ms: int,
        interval_ms: int,
        soft_interval_ms: int = 20,
        soft_delay_ms: int | None = None,
    ) -> None:
        for action in actions - self.pressed:
            perform(action)
            # ソフトドロップは左右移動と別のリピート開始(省略時は自分の間隔ですぐ降り続ける)
            soft_delay = soft_interval_ms if soft_delay_ms is None else soft_delay_ms
            self.repeat_at[action] = now_ms + (soft_delay if action == "soft_drop" else delay_ms)
        for action in actions & self.pressed:
            if action in REPEATABLE_ACTIONS and now_ms >= self.repeat_at.get(action, now_ms):
                interval = soft_interval_ms if action == "soft_drop" else interval_ms
                if interval <= 0:
                    for _ in range(ROWS):
                        if not perform(action):
                            break
                    self.repeat_at[action] = now_ms
                    continue
                # 次の時刻を「判定した時刻+間隔」
                # にしていたため、16msごとの判定では18msの設定が約31msに丸められ、裏の計算(パフェ探索)で判定が
                # 遅れるとさらに遅くなった。予定の時刻を間隔ずつ積み上げ、遅れた分はまとめて行う(上限は盤面の段数)。
                due = self.repeat_at.get(action, now_ms)
                for _ in range(ROWS):
                    if now_ms < due:
                        break
                    if not perform(action):
                        due = now_ms + interval  # 壁・床で止まった: 遅れを持ち越さない
                        break
                    due += interval
                self.repeat_at[action] = max(due, now_ms - interval)
        self.pressed = set(actions)

    def clear(self) -> None:
        self.pressed.clear()


def _color(piece: str | None, alpha: int = 255) -> QtGui.QColor:
    if piece is None or piece not in PIECE_COLORS:
        return QtGui.QColor(110, 110, 110, alpha)
    rgb = PIECE_COLORS[piece]
    return QtGui.QColor(rgb.r, rgb.g, rgb.b, alpha)


class BoardView(QtWidgets.QWidget):
    """盤面(非表示2行を薄く含む)・操作ミノ・落下位置のゴーストを描く。"""

    def __init__(self, state: GameState, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.recommendation: Recommendation | None = None
        self.reading: Reading | None = None  # 読み筋(あれば、各手の位置を番号つきで薄く示す)
        self.well_col: int | None = None  # 6-3積みの井戸の列(選んでいる間だけ薄く示す)
        self.setFixedSize(COLS * CELL + 2, ROWS * CELL + 2)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(20, 20, 24))
        state = self.state

        def cell_rect(r: int, c: int) -> QtCore.QRect:
            return QtCore.QRect(1 + c * CELL, 1 + r * CELL, CELL - 1, CELL - 1)

        # 固定ブロックと格子
        for r in range(ROWS):
            for c in range(COLS):
                piece = state.board[r][c]
                if piece is not None:
                    painter.fillRect(cell_rect(r, c), _color(piece))
                else:
                    painter.fillRect(cell_rect(r, c), QtGui.QColor(34, 34, 40) if r >= HIDDEN_ROWS else QtGui.QColor(26, 26, 30))
        # 6-3積みの井戸(空けておく列)を薄く示す
        if self.well_col is not None:
            painter.fillRect(
                QtCore.QRect(1 + self.well_col * CELL, 1 + HIDDEN_ROWS * CELL, CELL - 1, (ROWS - HIDDEN_ROWS) * CELL - 1),
                QtGui.QColor(90, 160, 255, 40),
            )
        # テンプレの図・パフェの手順で置く予定のミノを薄く示す(空いているマスだけ。ブラウザー版と同じ)
        rec = self.recommendation
        reading = self.reading if rec is not None and not state.game_over else None
        if rec is not None and not state.game_over:
            guide = reading.guide if reading is not None else getattr(rec, "guide", ())  # 中あけRENの手(RenStep)はガイドを持たない
            for piece, cells in guide:
                for r, c in cells:
                    if 0 <= r < ROWS and state.board[r][c] is None:
                        painter.fillRect(cell_rect(r, c), _color(piece, GUIDE_ALPHA))
        # 非表示行との境界線
        painter.setPen(QtGui.QPen(QtGui.QColor(200, 200, 200, 120), 1, QtCore.Qt.PenStyle.DashLine))
        y = 1 + HIDDEN_ROWS * CELL
        painter.drawLine(0, y, self.width(), y)
        if state.game_over:
            painter.setPen(QtGui.QColor(255, 80, 80))
            painter.setFont(QtGui.QFont("", 16, QtGui.QFont.Weight.Bold))
            painter.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, i18n.tr("積み上がりました\n(一手戻す / リセット)"))
            return
        # 落下位置のゴースト(輪郭だけ。推奨配置と区別できるよう塗りつぶさない)
        ghost_row = state.ghost_row()
        painter.setPen(QtGui.QPen(_color(state.current, 200), 2))
        for r, c in piece_cells(state.current, state.orient, ghost_row, state.col):
            painter.fillRect(cell_rect(r, c), _color(state.current, GHOST_ALPHA))
            painter.drawRect(cell_rect(r, c).adjusted(1, 1, -1, -1))
        # 推奨配置: 斜線の模様と白い破線の枠(塗りつぶしのゴーストと色以外でも区別できるように)
        rec = self.recommendation
        if rec is not None:
            painter.setBrush(QtGui.QBrush(_color(rec.piece, 230), QtCore.Qt.BrushStyle.BDiagPattern))
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 230), 2, QtCore.Qt.PenStyle.DashLine))
            for r, c in rec.cells:
                painter.drawRect(cell_rect(r, c).adjusted(2, 2, -2, -2))
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        if reading is not None:
            self._paint_numbers(painter, reading)
        # 操作ミノ
        for r, c in state.current_cells():
            painter.fillRect(cell_rect(r, c), _color(state.current))
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 200), 1))
            painter.drawRect(cell_rect(r, c))


    @staticmethod
    def _paint_numbers(painter: QtGui.QPainter, reading: Reading) -> None:
        """読み筋の各手を輪郭で囲み、何手目かの番号を付ける。"""
        painter.setFont(QtGui.QFont("", 10, QtGui.QFont.Weight.Bold))
        for number, (piece, cells) in enumerate(reading.guide, 1):
            if not cells:
                continue  # 今の盤面より上に置く手
            painter.setPen(QtGui.QPen(_color(piece, 190), 2))
            for r, c in cells:
                x, y = 1 + c * CELL, 1 + r * CELL
                for dr, dc, line in (
                    (-1, 0, (x, y, x + CELL - 1, y)),
                    (1, 0, (x, y + CELL - 1, x + CELL - 1, y + CELL - 1)),
                    (0, -1, (x, y, x, y + CELL - 1)),
                    (0, 1, (x + CELL - 1, y, x + CELL - 1, y + CELL - 1)),
                ):
                    if (r + dr, c + dc) not in cells:
                        painter.drawLine(*line)
            # 番号は、ミノの真ん中に一番近いマスに書く
            mid_r, mid_c = sum(r for r, _c in cells) / len(cells), sum(c for _r, c in cells) / len(cells)
            r, c = min(cells, key=lambda cell: (abs(cell[0] - mid_r) + abs(cell[1] - mid_c), cell))
            rect = QtCore.QRect(1 + c * CELL, 1 + r * CELL, CELL - 1, CELL - 1)
            painter.setPen(QtGui.QColor(0, 0, 0))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                painter.drawText(rect.translated(dx, dy), QtCore.Qt.AlignmentFlag.AlignCenter, str(number))
            painter.setPen(QtGui.QColor(255, 255, 255))
            painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, str(number))


class LineBoardView(QtWidgets.QWidget):
    """読み筋の1手を描く小さな盤面。置く直前のブロックを薄く、置くミノを濃く、消える段を線で示す。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.step: LineStep | None = None
        self.shown = range(ROWS - MINI_MIN_ROWS, ROWS)  # 描く行

    def set_step(self, step: LineStep, shown: range) -> None:
        self.step, self.shown = step, shown
        self.setFixedSize(COLS * MINI_CELL + 2, len(shown) * MINI_CELL + 2)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(20, 20, 24))
        if self.step is None:
            return
        top = self.shown.start

        def cell_rect(r: int, c: int) -> QtCore.QRect:
            return QtCore.QRect(1 + c * MINI_CELL, 1 + (r - top) * MINI_CELL, MINI_CELL - 1, MINI_CELL - 1)

        for r in self.shown:
            for c in range(COLS):
                piece = self.step.before[r][c]
                painter.fillRect(cell_rect(r, c), QtGui.QColor(34, 34, 40) if piece is None else _color(piece, 90))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255), 1))
        for r, c in self.step.cells:
            painter.fillRect(cell_rect(r, c), _color(self.step.piece))
            painter.drawRect(cell_rect(r, c))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 235, 120), 2))
        for r in self.step.cleared:
            y = 1 + (r - top) * MINI_CELL + MINI_CELL // 2
            painter.drawLine(1, y, self.width() - 2, y)
        if self.shown.stop == ROWS:  # 床(下の段を省いた時は描かない)
            painter.setPen(QtGui.QPen(QtGui.QColor(150, 150, 150), 1))
            painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)


class ReadingPanel(QtWidgets.QWidget):
    """読み筋: 狙いとその根拠、1手目から最終手までの盤面と理由を縦に並べる。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown: tuple | None = None
        self.summary = self._label()
        self.rows: list[tuple[QtWidgets.QWidget, LineBoardView, QtWidgets.QLabel]] = []
        body = QtWidgets.QWidget()
        self._list = QtWidgets.QVBoxLayout(body)
        self._list.setContentsMargins(0, 0, 6, 0)
        self._list.addWidget(self.summary)
        self._list.addStretch(1)
        # 手数や文の長さで窓の高さが変わらないように、欄の中でスクロールする
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)  # 盤面のキー操作を奪わない
        self.scroll.setWidget(body)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 0, 0)
        layout.addWidget(self.scroll)

    @staticmethod
    def _label() -> QtWidgets.QLabel:
        label = QtWidgets.QLabel()
        label.setWordWrap(True)
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        return label

    def show_reading(self, reading: Reading | None, message: str, ai_label: str) -> None:
        """読み筋を出す。無ければ message だけを出す。"""
        shown = (reading, message, i18n.language())
        if shown == self._shown:
            return
        self._shown = shown
        steps = reading.steps if reading is not None else ()
        while len(self.rows) < len(steps):
            self._add_row()
        for i, (row, _board, _text) in enumerate(self.rows):
            row.setVisible(i < len(steps))
        # 文は1文ずつ訳してから並べる(つなげた文は、別の文の形に合って訳がくずれることがある)
        space = " " if i18n.word_break() else ""
        if reading is None:
            self.summary.setText(i18n.Raw(i18n.tr(message)))
            return
        lines = [f"<b>{space.join(i18n.tr(s) for s in reading.aim)}</b>"]
        lines += [f"・{i18n.tr(s)}" for s in reading.basis]
        if reading.engine_aim:
            lines.append(f"<span style='color:gray'>{i18n.tr(f'{ai_label}が返した狙い: {reading.engine_aim}')}</span>")
        if reading.pending:
            lines.append(f"<span style='color:gray'>{i18n.tr('続きを読んでいます…')}</span>")
        self.summary.setText(i18n.Raw("<br>".join(lines)))
        # 描く行はどの手も同じ: いちばん高い所の1つ上から、ミノを置くいちばん低い段まで
        height = max(max(stack_height(s.before), ROWS - min(r for r, _c in s.cells)) for s in steps)
        top = max(0, ROWS - max(height + 1, MINI_MIN_ROWS))
        shown = range(top, max(top + MINI_MIN_ROWS, 1 + max(r for s in steps for r, _c in s.cells)))
        for step, reason, (_row, board, text) in zip(steps, reading.reasons, self.rows):
            board.set_step(step, shown)
            last = step.number == len(steps) and not reading.pending
            piece = f"{'ホールドして ' if step.use_hold else ''}{step.piece}"
            title = f"{step.number}手目(最終手): {piece}" if last else f"{step.number}手目: {piece}"
            place = i18n.tr(place_text(step.cells))
            text.setText(i18n.Raw(f"<b>{i18n.tr(title)}</b>  {place}<br>{space.join(i18n.tr(s) for s in reason)}"))

    def _add_row(self) -> None:
        row = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        board, text = LineBoardView(), self._label()
        layout.addWidget(board, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        layout.addWidget(text, 1)
        self._list.insertWidget(self._list.count() - 1, row)
        self.rows.append((row, board, text))


class PieceView(QtWidgets.QWidget):
    """HOLD・NEXTの1枠にミノを描く。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None, cell: int = CELL) -> None:
        super().__init__(parent)
        self.cell = cell  # 1マスの大きさ(px)
        self.piece: str | None = None
        self.highlighted = False
        self.setFixedSize(4 * cell, 3 * cell)

    def set_piece(self, piece: str | None, highlighted: bool = False) -> None:
        self.piece = piece
        self.highlighted = highlighted
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(30, 30, 36))
        if self.highlighted:
            # この手番でホールドした(もう使えない)ことを黄色の枠で示す
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 220, 0), 4))
            painter.drawRect(self.rect().adjusted(2, 2, -2, -2))
        if self.piece is None:
            return
        size = self.cell
        cells = piece_cells(self.piece, 0, 0, 0)
        min_c = min(c for _r, c in cells)
        max_c = max(c for _r, c in cells)
        min_r = min(r for r, _c in cells)
        max_r = max(r for r, _c in cells)
        offset_x = (4 - (max_c - min_c + 1)) * size // 2
        offset_y = (3 - (max_r - min_r + 1)) * size // 2
        for r, c in cells:
            rect = QtCore.QRect(offset_x + (c - min_c) * size, offset_y + (r - min_r) * size, size - 1, size - 1)
            painter.fillRect(rect, _color(self.piece))


class ToggleSwitch(QtWidgets.QAbstractButton):
    """左右にスライドするトグルスイッチ。1行目に項目名、2行目に「オフ側 [スイッチ] オン側」。

    ボタンではどちらに切り替わっているか分かりにくかった。
    選ばれている側の文字を太字・明るい色にし、つまみをその側へ寄せる。
    """

    TRACK_W = 40
    TRACK_H = 20

    def __init__(self, title: str, off_text: str, on_text: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.title = title
        self.off_text = off_text
        self.on_text = on_text
        self.setCheckable(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)  # 盤面のキー操作を奪わない
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(4 * CELL + 40, 46)
        self.toggled.connect(lambda _v: self.update())

    def set_title(self, title: str) -> None:
        if title != self.title:
            self.title = title
            self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.35)  # 操作できないとき(優先がAIのときの候補の設定など)
        text_color = self.palette().color(QtGui.QPalette.ColorRole.WindowText)
        dim = QtGui.QColor(text_color)
        dim.setAlpha(110)
        painter.setPen(text_color)
        painter.drawText(QtCore.QRect(0, 0, self.width(), 20), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, i18n.tr(self.title))
        on = self.isChecked()
        bold = QtGui.QFont(self.font())
        bold.setBold(True)
        normal = QtGui.QFont(self.font())
        metrics = QtGui.QFontMetrics(bold)
        off_w = metrics.horizontalAdvance(i18n.tr(self.off_text))
        y = 22
        # オフ側の文字
        painter.setFont(normal if on else bold)
        painter.setPen(dim if on else text_color)
        painter.drawText(QtCore.QRect(0, y, off_w, self.TRACK_H), QtCore.Qt.AlignmentFlag.AlignVCenter, i18n.tr(self.off_text))
        # スイッチ本体
        track = QtCore.QRectF(off_w + 6, y, self.TRACK_W, self.TRACK_H)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(70, 170, 255) if on else QtGui.QColor(110, 110, 120))
        painter.drawRoundedRect(track, self.TRACK_H / 2, self.TRACK_H / 2)
        knob_x = track.right() - self.TRACK_H + 2 if on else track.left() + 2
        painter.setBrush(QtGui.QColor(255, 255, 255))
        painter.drawEllipse(QtCore.QRectF(knob_x, y + 2, self.TRACK_H - 4, self.TRACK_H - 4))
        # オン側の文字
        painter.setFont(bold if on else normal)
        painter.setPen(text_color if on else dim)
        left = int(track.right()) + 6
        painter.drawText(QtCore.QRect(left, y, self.width() - left, self.TRACK_H), QtCore.Qt.AlignmentFlag.AlignVCenter, i18n.tr(self.on_text))


class MiniSwitch(QtWidgets.QAbstractButton):
    """文字の無い小さなトグルスイッチ(名前の右に置く)。

    候補の設定欄は「表示/非表示」の文字をなくし、テンプレ名の右に
    直接スイッチを置く。オンでつまみが右・青、オフで左・灰色。操作できないときは薄く描く。
    """

    TRACK_W = 36
    TRACK_H = 18

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)  # 盤面のキー操作を奪わない
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.TRACK_W, self.TRACK_H)
        self.toggled.connect(lambda _v: self.update())

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.35)
        on = self.isChecked()
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(70, 170, 255) if on else QtGui.QColor(110, 110, 120))
        h = self.TRACK_H
        painter.drawRoundedRect(QtCore.QRectF(0, 0, self.TRACK_W, h), h / 2, h / 2)
        knob_x = self.TRACK_W - h + 2 if on else 2
        painter.setBrush(QtGui.QColor(255, 255, 255))
        painter.drawEllipse(QtCore.QRectF(knob_x, 2, h - 4, h - 4))


class PracticeWindow(QtWidgets.QWidget):
    """教育モードの練習画面。キー入力をrules.GameStateの操作へ変換する。

    メイン画面の中に入れて使う(1つの窓としても開ける)。中に入れた時は「戻る」ボタンが back_requested を出す。
    """

    back_requested = QtCore.Signal()

    def __init__(
        self, seed: int | None = None, parent: QtWidgets.QWidget | None = None, advisor: Advisor | None = None
    ) -> None:
        super().__init__(parent, QtCore.Qt.WindowType.Window)
        self._placed = False  # 最初に表示したときだけ位置を画面内へ直す
        self.setWindowTitle("テトリスのシミュレーター")  # 旧名「教育モード(練習)」
        self.bindings = keybindings.load_bindings()
        self.state = GameState.new(seed) if seed is not None else GameState.new(0).reset_new_sequence()

        self.board_view = BoardView(self.state)
        self.hold_view = PieceView()
        self.next_views = [PieceView(cell=NEXT_CELL) for _ in range(5)]
        self.status = QtWidgets.QLabel()

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(self._build_top_row())
        center = QtWidgets.QHBoxLayout()
        center.addLayout(self._build_left_column())
        center.addWidget(self.board_view, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        next_box = QtWidgets.QVBoxLayout()
        next_box.addWidget(QtWidgets.QLabel("NEXT"))
        for view in self.next_views:
            next_box.addWidget(view)
        next_box.addStretch(1)
        center.addLayout(next_box)
        center.addLayout(self._build_right_column(), 1)
        layout.addLayout(center, 1)
        self.notice = QtWidgets.QLabel()  # 画像の保存結果・編集の適用結果などの通知
        self.notice.setWordWrap(True)
        self.notice.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.notice)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.screenshot_dir = SCREENSHOT_DIR
        # 編集画面などを閉じた時点で押されていたコントローラーの操作。離すまで無視する
        # (押しっぱなしの入力が閉じた直後の盤面へ持ち越されないように)。
        self._pad_blocked: set[str] = set()

        # USBコントローラー: 認識している場合だけ割り当てボタンを出す
        self.pad = gamepad.Gamepad()
        self.pad_bindings = gamepad.load_pad_bindings()
        self.pad_dialog: PadMappingDialog | None = None
        self.repeat = keybindings.load_repeat()
        self._pad_tracker = RepeatTracker()
        self._key_tracker = RepeatTracker()
        self._held_key_actions: set[str] = set()
        self._pad_find_countdown = 0
        self._clock = QtCore.QElapsedTimer()
        self._clock.start()
        # 画面ではパフェ探索を別スレッドで行い、ホールド等の操作で画面を止めない
        self.advisor = advisor if advisor is not None else Advisor(pc_async=True)
        self.view_path = keybindings.VIEW_PATH
        self.view = keybindings.load_view(self.view_path)
        self.advisor.prefer_ai = self.view["prefer_ai"]
        self._own_engine = advisor is None  # テストで渡したAdvisor(FakeEngine等)のエンジンはそのまま使う
        self._engine_choice: dict | None = None  # 今のAIの指定(practice_engine の引数)
        self._apply_filters()
        self.show_reading_check.setChecked(self.view["show_reading"])
        self._last_advisor_status = ""
        self._last_pc_pending = (False, False, False)  # (パフェ探索中, 6-3積み計算中, 継続パフェ計算中)
        self._last_reading: Reading | None = None
        self.pad_timer = QtCore.QTimer(self)
        self.pad_timer.timeout.connect(self._on_tick)
        self.pad_timer.start(PAD_POLL_MS)
        self.refresh()

    # ---- 画面の組み立て ----
    @staticmethod
    def _button(text: str, on_click) -> QtWidgets.QPushButton:  # noqa: ANN001
        """盤面のキー操作を奪わないボタン。"""
        btn = QtWidgets.QPushButton(text)
        btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        btn.clicked.connect(lambda _checked=False: on_click())
        return btn

    def _build_top_row(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.back_btn = self._button("← 戻る", self.back_requested.emit)
        self.back_btn.hide()  # 1つの窓として開いた時は、戻る先が無い
        row.addWidget(self.back_btn)
        title = QtWidgets.QLabel("テトリスのシミュレーター")
        title.setStyleSheet("font-weight: bold;")
        row.addWidget(title)
        row.addStretch(1)
        row.addWidget(self.status)
        return row

    def _build_left_column(self) -> QtWidgets.QVBoxLayout:
        """HOLD、成立するテンプレとAIの候補、BtoB・REN・直前に消した役。"""
        box = QtWidgets.QVBoxLayout()
        box.addWidget(QtWidgets.QLabel("HOLD"))
        box.addWidget(self.hold_view)
        # 行をクリックで直接選択、「次の候補」ボタン・ホットキー・コントローラーで循環。
        self.candidate_title = QtWidgets.QLabel()
        self.candidate_box = QtWidgets.QVBoxLayout()
        self.candidate_box.setSpacing(2)
        self.candidate_buttons: list[QtWidgets.QPushButton] = []
        self._candidate_sig: tuple | None = None
        self.cycle_btn = self._button("次の候補", lambda: self.perform("cycle_candidate"))
        self.candidate_scope = QtWidgets.QLabel()
        self.candidate_scope.setWordWrap(True)
        self.candidate_scope.setStyleSheet("color: gray; font-size: 11px;")
        for widget in (self.candidate_title, self.cycle_btn, self.candidate_scope):
            widget.setFixedWidth(CANDIDATE_WIDTH)
        box.addWidget(self.candidate_title)
        box.addLayout(self.candidate_box)
        box.addWidget(self.cycle_btn)
        box.addWidget(self.candidate_scope)
        # 出たり消えたりするので、候補の位置が動かないように下に置く
        self.clear_label = QtWidgets.QLabel()
        self.clear_label.setWordWrap(True)
        self.clear_label.setFixedWidth(CANDIDATE_WIDTH)
        self.clear_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.clear_label.setStyleSheet("font-weight: bold; font-size: 13px;")
        box.addWidget(self.clear_label)
        box.addStretch(1)
        return box

    def _build_right_column(self) -> QtWidgets.QVBoxLayout:
        """推奨の表示の切り替えと文、その下に「読み筋」「表示する候補」「設定」のタブと、戻す・リセット。"""
        # トグル: 推奨(盤面の置き場所・文・読み筋・候補)の表示/非表示、
        # テンプレ優先/AI優先。ホットキー・コントローラーにも割り当てられる。
        self.hints_btn = ToggleSwitch("推奨", "非表示", "表示")
        self.priority_btn = ToggleSwitch("優先", "テンプレ", "AI")
        self.hints_btn.clicked.connect(lambda _c=False: self.perform("toggle_hints"))
        self.priority_btn.clicked.connect(lambda _c=False: self.perform("toggle_priority"))
        # 推奨手の説明(提案元・操作手順)
        self.rec_label = QtWidgets.QLabel()
        self.rec_label.setWordWrap(True)
        self.rec_label.setMinimumHeight(REC_MIN_HEIGHT)
        self.rec_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        head = QtWidgets.QHBoxLayout()
        for toggle in (self.hints_btn, self.priority_btn):
            head.addWidget(toggle, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        head.addWidget(self.rec_label, 1)

        self.reading_panel = ReadingPanel()
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setMinimumWidth(RIGHT_MIN_WIDTH)
        self.tabs.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.tabs.tabBar().setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)  # 盤面のキー操作を奪わない
        self.tabs.addTab(self.reading_panel, "読み筋")
        self.tabs.addTab(self._build_filter_tab(), "表示する候補")
        self.tabs.addTab(self._build_settings_tab(), "設定")
        box = QtWidgets.QVBoxLayout()
        box.addLayout(head)
        box.addWidget(self.tabs, 1)
        self.undo_btn = self._button("一手戻す", lambda: self.perform("undo"))
        self.reset_same_btn = self._button("同一配列でリセット", lambda: self.perform("reset_same"))
        self.reset_new_btn = self._button("別配列でリセット", lambda: self.perform("reset_new"))
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.undo_btn)
        buttons.addWidget(self.reset_same_btn)
        buttons.addStretch(1)  # 同一配列と別配列のリセットは誤操作しにくいよう間を空ける(仕様書14-2)
        buttons.addWidget(self.reset_new_btn)
        box.addLayout(buttons)
        return box

    def _build_filter_tab(self) -> QtWidgets.QWidget:
        """候補が多すぎるので、左の候補欄に出すものを選べるようにする。"""
        page = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(page)
        box.addWidget(self._build_filter_panel())
        box.addStretch(1)
        return page

    def _build_settings_tab(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(page)

        def add_row(*widgets: QtWidgets.QWidget) -> None:
            row = QtWidgets.QHBoxLayout()
            for widget in widgets:
                row.addWidget(widget)
            row.addStretch(1)
            box.addLayout(row)

        self.show_steps_check = ToggleSwitch("操作手順", "非表示", "表示")
        self.show_steps_check.setChecked(True)
        self.show_steps_check.toggled.connect(lambda _v: self.refresh())
        # 読み筋(1手目から最終手までの手順と狙いの根拠)。表示は次回も同じ状態で開く
        self.show_reading_check = ToggleSwitch("読み筋", "非表示", "表示")
        self.show_reading_check.clicked.connect(lambda _c=False: self._toggle_reading())
        add_row(self.show_steps_check, self.show_reading_check)
        # 盤面エディタ・ツモ順設定・スクリーンショット
        self.edit_board_btn = self._button("盤面編集", self._open_board_editor)
        self.edit_bags_btn = self._button("ツモ順設定", self._open_bag_editor)
        self.screenshot_btn = self._button("画像を保存", lambda: self.perform("screenshot"))
        add_row(self.edit_board_btn, self.edit_bags_btn, self.screenshot_btn)
        # おじゃまブロックのせり上げ(1〜5段、穴の位置・直列/バラはランダム)
        self.garbage_spin = QtWidgets.QSpinBox()
        self.garbage_spin.setRange(1, 5)
        self.garbage_spin.setSuffix(" 段")
        self.garbage_spin.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self.garbage_btn = self._button("おじゃまをせり上げる", self._add_garbage)
        add_row(self.garbage_spin, self.garbage_btn)
        self.keys_btn = self._button("キーボードの割り当て", self._open_key_dialog)
        self.pad_btn = self._button("コントローラーの割り当て", self._open_pad_dialog)
        self.speed_btn = self._button("速度の設定", self._open_speed_dialog)
        add_row(self.keys_btn, self.pad_btn, self.speed_btn)
        self.keys_label = QtWidgets.QLabel()  # 今のキーの割り当て
        self.keys_label.setWordWrap(True)
        self.keys_label.setStyleSheet("color: gray;")
        box.addWidget(self.keys_label)
        box.addStretch(1)
        return page

    # ---- 操作 ----
    def perform(self, action: str) -> bool:
        """操作を1回行う。動けた(状態が変わった)ならTrue。"""
        state = self.state
        moved = True
        if action == "undo":
            moved = state.undo()
        elif action == "reset_same":
            self._replace_state(state.reset_same_sequence())
        elif action == "reset_new":
            self._replace_state(state.reset_new_sequence())
        elif action == "move_left":
            moved = state.move_left()
        elif action == "move_right":
            moved = state.move_right()
        elif action == "rotate_ccw":
            moved = state.rotate_ccw()
        elif action == "rotate_cw":
            moved = state.rotate_cw()
        elif action == "soft_drop":
            moved = state.soft_drop()
        elif action == "hard_drop":
            state.hard_drop()
        elif action == "hold":
            moved = state.use_hold()
        elif action == "cycle_candidate":
            # 推奨表示だけを切り替える(盤面・操作ミノ・HOLD・履歴は進めない)
            moved = self.advisor.cycle()
        elif action == "toggle_hints":
            self.view["show_hints"] = not self.view["show_hints"]
            keybindings.save_view(self.view, self.view_path)
        elif action == "toggle_priority":
            self.view["prefer_ai"] = not self.view["prefer_ai"]
            self.advisor.set_prefer_ai(self.view["prefer_ai"])
            keybindings.save_view(self.view, self.view_path)
        elif action == "screenshot":
            # 押した処理が終わり、描画が更新された後に撮る
            QtCore.QTimer.singleShot(0, self, self.save_screenshot)
        self.refresh()
        return moved

    def _replace_state(self, state: GameState) -> None:
        self.state = state
        self.board_view.state = state

    # ---- トグル ----
    # ---- AIのエンジン ----
    def _apply_engine(self, hidden: set[str]) -> None:
        """シミュレーターのAIは常に同梱の KasugAI(別のエンジンへの切り替えは設けない)。

        開幕TDをすべて外していればAIも定跡を目指さず、RENをすべて外していればAIも C4W を組まない。
        エンジンには起動する時にしか伝えられないので、変わった時だけ起動し直す。
        """
        shown = {group for group, source_id, _label in self._filter_items() if source_id not in hidden}
        choice = {"templates": "開幕TD" in shown, "c4w": "REN" in shown}
        if self._own_engine and choice != self._engine_choice:
            self._engine_choice = choice
            self.advisor.set_engine(functools.partial(practice_engine, **choice), AI_LABEL)

    def _refresh_toggles(self, show: bool) -> None:
        keys = self.bindings
        self.hints_btn.setChecked(show)
        self.hints_btn.set_title(f"推奨 ({keys.get('toggle_hints', '')})")
        prefer_ai = self.view["prefer_ai"]
        self.priority_btn.setChecked(prefer_ai)
        self.priority_btn.set_title(f"優先 ({keys.get('toggle_priority', '')})")
        # 非表示のときは盤面の置き場所・文・読み筋・候補をまとめて隠す(自力で練習する用)
        widgets = [self.priority_btn, self.rec_label, self.candidate_title, self.cycle_btn, *self.candidate_buttons]
        for widget in widgets:
            widget.setVisible(show)
        if not show:
            self.candidate_scope.setText(HIDDEN_TEXT)
        # 優先がAIのときは、候補(テンプレ等)の表示の設定を操作できない
        for check in [*getattr(self, "filter_checks", {}).values(), *getattr(self, "filter_buttons", [])]:
            check.setEnabled(not prefer_ai)

    # ---- 読み筋 ----
    def _toggle_reading(self) -> None:
        self.view["show_reading"] = self.show_reading_check.isChecked()
        keybindings.save_view(self.view, self.view_path)
        self.refresh()

    def _refresh_reading(self, show: bool) -> None:
        """読み筋の欄を今の推奨に合わせる。出していない間は計算もしない。"""
        reading_on = show and self.view["show_reading"]
        self.advisor.reading_enabled = reading_on
        reading = self.advisor.reading(self.state) if reading_on else None
        self._last_reading = reading
        self.board_view.reading = reading
        if not show:
            message = HIDDEN_TEXT
        elif not reading_on:
            message = "読み筋を隠しています。「設定」の「読み筋」を表示にすると出ます。"
        elif self.advisor.active_id in (AI_ID, PC_ID, PC_ODDS_ID):
            message = self.advisor.status or "読み筋を計算しています…"
        else:
            message = "読み筋は、AIかパフェを提示している時に出ます。「優先」をAIに切り替えるか、候補からAIを選んでください。"
        self.reading_panel.show_reading(reading, message, self.advisor.ai_label)

    # ---- 表示する候補の設定欄 ----
    def _filter_items(self) -> list[tuple[str, str, str]]:
        """(見出し, 候補のID, 表示名)。テンプレはテンプレ名がID。"""
        groups = [("開幕TD", t.name_ja, t.name_ja) for t in candidate_templates()
                  if t.name_ja in TD_TEMPLATE_NAMES and t.name_ja not in EXCLUDED_TEMPLATES]
        groups += [
            ("パフェ後", "DPC", "DPC"),
            ("パフェ後", TDTD_ID, "TDTD"),
            ("パフェ", "開幕パフェ積み", "開幕パフェ積み"),
            ("パフェ", PC_ODDS_ID, "継続パフェ"),
            ("REN", "中開け4列REN(種3)", "中開け4列REN(種3)"),
            ("REN", REN_STACK_ID, "中あけ積み(積み増し)"),
            ("REN", REN_ID, "中あけREN(消す)"),
            ("その他", SIX_THREE_ID, "6-3積み"),
        ]
        return groups

    def _build_filter_panel(self) -> QtWidgets.QWidget:
        """開幕TDを左、ほかを右の列に並べる(スクロールせずに全部見えるように)。"""
        panel = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(panel)
        columns = QtWidgets.QHBoxLayout()
        columns.setSpacing(24)
        outer.addLayout(columns)
        boxes = [QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()]
        for box in boxes:
            box.setSpacing(3)
            columns.addLayout(box, 1)
        self.filter_checks: dict[str, MiniSwitch] = {}
        heading = None
        for group, source_id, label in self._filter_items():
            box = boxes[0] if group == "開幕TD" else boxes[1]
            if group != heading:
                if box.count():
                    box.addSpacing(6)
                heading = group
                box.addWidget(QtWidgets.QLabel(f"<b>{group}</b>"))
            # 候補はトグルスイッチ。文字は付けず、テンプレ名の右に直接置く
            row = QtWidgets.QHBoxLayout()
            row.setContentsMargins(8, 0, 0, 0)
            row.addWidget(QtWidgets.QLabel(label))
            row.addStretch(1)
            check = MiniSwitch()
            check.toggled.connect(lambda _on, s=source_id: self._on_filter_toggled(s))
            row.addWidget(check)
            box.addLayout(row)
            self.filter_checks[source_id] = check
        for box in boxes:
            box.addStretch(1)
        buttons = QtWidgets.QHBoxLayout()
        self.filter_buttons: list[QtWidgets.QPushButton] = []
        for text, value in (("すべて表示", True), ("TDを全部外す", False)):
            btn = QtWidgets.QPushButton(text)
            btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _c=False, v=value: self._set_all_filters(v))
            buttons.addWidget(btn)
            self.filter_buttons.append(btn)
        outer.addLayout(buttons)
        return panel

    def _set_all_filters(self, value: bool) -> None:
        for group, source_id, _label in self._filter_items():
            if value or group == "開幕TD":
                self.view[keybindings.SHOW_PREFIX + source_id] = value
        keybindings.save_view(self.view, self.view_path)
        self._apply_filters()
        self.refresh()

    def _on_filter_toggled(self, source_id: str) -> None:
        if getattr(self, "_syncing_filters", False):
            return
        self.view[keybindings.SHOW_PREFIX + source_id] = self.filter_checks[source_id].isChecked()
        keybindings.save_view(self.view, self.view_path)
        self._apply_filters()
        self.refresh()

    def _apply_filters(self) -> None:
        """設定欄のチェックと推奨手の計算(Advisor.hidden)を、保存した表示設定に合わせる。"""
        hidden = {s for _g, s, _l in self._filter_items() if not self.view.get(keybindings.SHOW_PREFIX + s, True)}
        self._syncing_filters = True
        for source_id, check in self.filter_checks.items():
            check.setChecked(source_id not in hidden)
        self._syncing_filters = False
        self.advisor.set_hidden(hidden)
        self._apply_engine(hidden)

    # ---- 候補欄 ----
    def _choose_candidate(self, source_id: str) -> None:
        self.advisor.choose(source_id)
        self.refresh()

    def _refresh_candidates(self) -> None:
        candidates = self.advisor.candidates()
        active = self.advisor.active_id
        sig = tuple((c.source_id, c.mark) for c in candidates) + (active, self.advisor.pc_pending, self.advisor.odds_pending)
        if sig != self._candidate_sig:
            self._candidate_sig = sig
            for btn in self.candidate_buttons:
                self.candidate_box.removeWidget(btn)
                btn.deleteLater()
            self.candidate_buttons = []
            for number, cand in enumerate(candidates, 1):
                mark = f"  {cand.mark}" if cand.mark else ""
                btn = QtWidgets.QPushButton(f"{'▶' if cand.source_id == active else '  '} {number} {cand.label}{mark}")
                btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
                btn.setFixedSize(CANDIDATE_WIDTH, CANDIDATE_HEIGHT)
                btn.setStyleSheet("text-align: left; padding: 0 2px;" + (" font-weight: bold;" if cand.source_id == active else ""))
                btn.clicked.connect(lambda _c=False, s=cand.source_id: self._choose_candidate(s))
                self.candidate_box.addWidget(btn)
                self.candidate_buttons.append(btn)
        key = self.bindings.get("cycle_candidate", "")
        self.candidate_title.setText(f"候補 ({key}で切替)" if key else "候補")
        # 成立候補がAIだけなら切り替える先が無い
        self.cycle_btn.setEnabled(len(candidates) >= 2)
        preferred = self.advisor.preferred_id
        scope = next((c.scope for c in candidates if c.source_id == active), "")
        lines = []
        if scope:
            lines.append(f"難度の範囲: {scope}")
        lines.append("◎=ソフトドロップなし ○=1回 △=2回以上")
        if self.advisor.pc_pending:
            lines.append("パフェ探索中…")
        if self.advisor.odds_pending:
            lines.append("継続パフェの成功率を計算中…")
        if preferred is not None and preferred != active:
            lines.append(f"({preferred}が組めない間はAIで提示)")
        self.candidate_scope.setText("<br>".join(lines))

    # ---- スクリーンショット ----
    def save_screenshot(self) -> Path | None:
        """教育モードのウィンドウ全体をPNGで保存する。失敗は画面に通知する。"""
        target = self.screenshot_dir / (
            f"practice_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.png"
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            pixmap = self.grab()
            if pixmap.isNull():
                raise OSError("画面の画像を取得できませんでした")
            if not pixmap.save(str(target), "PNG"):
                raise OSError("画像ファイルを書き込めませんでした")
        except OSError as exc:
            self.notice.setText(f"画像の保存に失敗しました: {exc}")
            return None
        self.notice.setText(f"画像を保存しました: {target}")
        return target

    # ---- 盤面エディタ・ツモ順設定 ----
    def _open_board_editor(self) -> None:
        dialog = BoardEditDialog(self.state.board, self._start_practice_with_board, self)
        dialog.exec()
        self._after_dialog()

    def _open_bag_editor(self) -> None:
        sequence = self.state.sequence
        dialog = BagEditDialog(sequence.bags or sequence.seed_bags(), sequence.seed_bags(), self._start_practice_with_bags, self)
        dialog.exec()
        self._after_dialog()

    def _start_practice_with_board(self, board, keep_queue: bool = False) -> str | None:
        """編集した盤面を開始盤面として新しい練習を始める。不正なら理由を返す(状態は変えない)。

        通常はツモを今の配列(指定したツモ順を含む)の先頭から、
        HOLDは空で始める。keep_queue=Trueなら今の操作ミノ・HOLD・ツモ位置を保ったまま
        盤面だけ変える(同一配列リセットではこの途中局面に戻る)。
        """
        state = self.state
        position = (state.current, state.hold, state.sequence_index) if keep_queue else None
        what = "盤面(ツモ・HOLDはそのまま)" if keep_queue else "盤面"
        return self._start_practice(lambda: GameState.new(state.sequence.seed, state.sequence.bags, board, position), what)

    def _start_practice_with_bags(self, bags) -> str | None:
        """1〜3巡目のツモ順を指定して新しい練習を始める(開始盤面はそのまま)。"""
        if tuple(map(tuple, bags)) == self.state.sequence.seed_bags():
            bags = None  # シードどおりの並びなら指定なしと同じ
        return self._start_practice(lambda: GameState.new(self.state.sequence.seed, bags, self.state.start_board), "ツモ順")

    def _start_practice(self, build, what: str) -> str | None:
        try:
            state = build()
        except ValueError as exc:
            return str(exc)
        self._replace_state(state)
        self.notice.setText(f"編集した{what}で練習を始めました(同一配列リセットでこの開始状態に戻ります)")
        self.refresh()
        return None

    def _after_dialog(self) -> None:
        """ダイアログを閉じた後: 押しっぱなしの入力を持ち越さず、盤面へ操作を戻す。"""
        self._held_key_actions.clear()
        self._key_tracker.clear()
        self._pad_tracker.clear()
        if self.pad.connected():
            self._pad_blocked = gamepad.actions_for_inputs(self.pad_bindings, self.pad.poll())
        self.setFocus()

    def _add_garbage(self) -> None:
        self.state.add_garbage(self.garbage_spin.value())
        self.refresh()
        self.setFocus()

    def _open_speed_dialog(self) -> None:
        SpeedDialog(self.repeat, self._set_repeat, self).exec()
        self._after_dialog()

    def _set_repeat(self, repeat: dict[str, int]) -> None:
        self.repeat = repeat
        keybindings.save_repeat(repeat)

    def _key_action(self, event: QtGui.QKeyEvent) -> str | None:
        name = keybindings.key_event_name(event)
        return keybindings.action_for(self.bindings, name) if name else None

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        action = self._key_action(event)
        if action is None:
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat():
            return  # OSのキーリピートは使わない(連続入力は_on_tickで独自に行う)
        self._held_key_actions.add(action)
        self._key_tracker.update(self._held_key_actions, self._clock.elapsed(), self.perform, **self.repeat)

    def keyReleaseEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.isAutoRepeat():
            return
        action = self._key_action(event)
        if action is None:
            super().keyReleaseEvent(event)
            return
        self._held_key_actions.discard(action)
        self._key_tracker.update(self._held_key_actions, self._clock.elapsed(), self.perform, **self.repeat)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        self._held_key_actions.clear()  # フォーカスを失ったら押しっぱなしを残さない
        self._key_tracker.clear()
        super().focusOutEvent(event)

    def _update_recommendation(self) -> None:
        rec = self.advisor.update(self.state)
        pending = (self.advisor.pc_pending, self.advisor.s63_pending, self.advisor.odds_pending)
        if (
            rec != self.board_view.recommendation
            or self.advisor.status != self._last_advisor_status
            or pending != self._last_pc_pending  # パフェ探索が終わった(候補欄に分岐が出る)
            or self.advisor.reading(self.state) is not self._last_reading  # 読み筋の続きが読めた
        ):
            self._last_advisor_status = self.advisor.status
            self._last_pc_pending = pending
            self.refresh()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.pad_timer.stop()
        self.advisor.close()  # CC2のプロセスを残さない
        super().closeEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        """タブで表示していない間は思考しない。

        定期処理を止め、AI(CC2)・パフェ探索・継続パフェ・先読みを止める(Advisor.close。次に要るとき作り直す)。
        """
        self.pad_timer.stop()
        self._held_key_actions.clear()
        self._key_tracker.clear()
        self.advisor.close()
        super().hideEvent(event)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if not self._placed and self.isWindow():  # メイン画面の中に入れた時は動かさない
            self._placed = True
            # 枠(タイトルバー)の大きさは表示した後に決まるので、次のイベント処理で位置を直す
            QtCore.QTimer.singleShot(0, self, self._keep_on_screen)
        if not self.pad_timer.isActive():
            self.advisor._turn_key = None  # 止めていた計算を今の局面でやり直す
            self.pad_timer.start(PAD_POLL_MS)
            self.refresh()

    def _keep_on_screen(self) -> None:
        """OSが決めた最初の位置で画面の下や右にはみ出すときは、作業領域の内側へずらす。"""
        screen = self.screen()
        if screen is None or self.isMaximized():
            return
        area, frame = screen.availableGeometry(), self.frameGeometry()
        x = max(area.left(), min(frame.left(), area.right() + 1 - frame.width()))
        y = max(area.top(), min(frame.top(), area.bottom() + 1 - frame.height()))
        if (x, y) != (frame.left(), frame.top()):
            self.move(x, y)

    def _on_tick(self) -> None:
        self._update_recommendation()
        if self._held_key_actions:
            if not self.isActiveWindow():
                self._held_key_actions.clear()
            self._key_tracker.update(self._held_key_actions, self._clock.elapsed(), self.perform, **self.repeat)
        self._poll_pad()

    # ---- コントローラー ----
    def _poll_pad(self) -> None:
        if not self.pad.connected():
            self._pad_tracker.clear()
            self._pad_find_countdown -= 1
            if self._pad_find_countdown <= 0:  # 抜き差しに備えて約2秒ごとに探し直す
                self._pad_find_countdown = 2000 // PAD_POLL_MS
                if self.pad.find():
                    self.refresh()
            return
        inputs = self.pad.poll()
        if not self.pad.connected():
            self.refresh()  # 切断された: ボタン表示を更新(押下状態は次回クリア)
            return
        if self.pad_dialog is not None and self.pad_dialog.isVisible():
            self.pad_dialog.feed(inputs)
            self._pad_tracker.clear()
            return
        if not self.isActiveWindow():
            self._pad_tracker.clear()  # フォーカスを失ったら押下状態を残さない
            return
        self._handle_pad_actions(gamepad.actions_for_inputs(self.pad_bindings, inputs), self._clock.elapsed())

    def _handle_pad_actions(self, actions: set[str], now_ms: float) -> None:
        """押された瞬間に1回。方向の操作は押しっぱなしで連続入力する。"""
        self._pad_blocked &= actions  # 離したら通常どおり受け付ける
        self._pad_tracker.update(actions - self._pad_blocked, now_ms, self.perform, **self.repeat)

    def _open_key_dialog(self) -> None:
        dialog = KeyMappingDialog(self.bindings, self)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.bindings = dialog.bindings
            keybindings.save_bindings(self.bindings)
            self.refresh()
        self._after_dialog()

    def _open_pad_dialog(self) -> None:
        self.pad_dialog = PadMappingDialog(self.pad_bindings, self)
        if self.pad_dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.pad_bindings = self.pad_dialog.bindings
            gamepad.save_pad_bindings(self.pad_bindings)
        self.pad_dialog = None
        self._pad_tracker.clear()
        self.setFocus()

    # ---- 表示 ----
    def _refresh_keys(self) -> None:
        """今のキーの割り当てを、ボタンの横と「設定」に出す。"""
        for btn, text, action in (
            (self.undo_btn, "一手戻す", "undo"),
            (self.reset_same_btn, "同一配列でリセット", "reset_same"),
            (self.reset_new_btn, "別配列でリセット", "reset_new"),
        ):
            btn.setText(f"{text} ({self.bindings[action]})")
        self.keys_label.setText("  ".join(f"{keybindings.ACTIONS[a].split('(')[0]}:{self.bindings[a]}" for a in keybindings.ACTIONS))

    def refresh(self) -> None:
        state = self.state
        rec = self.advisor.update(state) if hasattr(self, "advisor") else None
        show = not hasattr(self, "view") or self.view["show_hints"]
        self.board_view.recommendation = rec if show else None
        six_three = show and hasattr(self, "advisor") and self.advisor.active_id == SIX_THREE_ID
        self.board_view.well_col = WELL_COL if six_three else None
        if hasattr(self, "view"):
            self._refresh_toggles(show)
            self._refresh_reading(show)
        lines = []
        if rec is not None:
            lines.append(f"<b>推奨: {'ホールドして ' if rec.use_hold else ''}{rec.piece}</b>")
            lines.append(f"<span style='color:gray'>{rec.source}</span>")
            if rec.scope:
                lines.append(f"難度: {difficulty_mark(rec.soft_sections)}({rec.scope})")
            if self.show_steps_check.isChecked():
                if rec.steps is None:
                    lines.append("操作手順: 出現位置から届く手順が見つかりません")
                else:
                    lines.append("操作手順: " + " → ".join(rec.steps))
        elif hasattr(self, "advisor") and self.advisor.status:
            lines.append(self.advisor.status)
        self.rec_label.setText("<br>".join(lines))
        if hasattr(self, "advisor") and show:
            self._refresh_candidates()
        self.hold_view.set_piece(state.hold, highlighted=state.hold_used)
        lines = []
        if state.back_to_back >= 1:
            lines.append(f'<span style="color:#e0a000">BtoB ×{state.back_to_back}</span>')
        if state.last_clear:
            lines.append(state.last_clear)
        if state.combo >= 1:
            lines.append(f"{state.combo} REN")
        self.clear_label.setText("<br>".join(lines))
        self.pad_btn.setVisible(self.pad.connected())
        for view, piece in zip(self.next_views, state.visible_next()):
            view.set_piece(piece)
        self.board_view.update()
        if hasattr(self, "tabs"):
            self._refresh_keys()
        self.status.setText(
            f"操作ミノ: {state.current}   消去: {state.lines_cleared}行   手数: {len(state.history)}   "
            f"配列: #{state.sequence.seed}{'(ツモ順指定)' if state.sequence.bags else ''}"
            f"{'  開始盤面: 編集あり' if state.start_board else ''}   コントローラー: {'接続中' if self.pad.connected() else 'なし'}"
        )
        self.undo_btn.setEnabled(bool(state.history))


class SpeedDialog(QtWidgets.QDialog):
    """押しっぱなしの連続入力の速さ(キーボード・コントローラー共通)。変えた値はすぐ反映して保存する。"""

    def __init__(self, repeat: dict[str, int], apply, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("速度の設定")
        self._apply = apply
        self.spins: dict[str, QtWidgets.QSpinBox] = {}
        grid = QtWidgets.QGridLayout()
        for col, text in enumerate(("リピート開始", "間隔"), 1):
            grid.addWidget(QtWidgets.QLabel(text), 0, col)
        for row, (title, items) in enumerate((
            ("左右移動", (
                ("delay_ms", "左右移動: 押しっぱなしで連続入力が始まるまでの時間"),
                ("interval_ms", "左右移動: 連続入力の間隔(0にすると壁まで一気に動く)"),
            )),
            ("ソフトドロップ", (
                ("soft_delay_ms", "ソフトドロップ: 押しっぱなしで降り続けるまでの時間"),
                ("soft_interval_ms", "ソフトドロップ: 押しっぱなしで降りる間隔(0にすると床まで一気に落ちる。固定はしない)"),
            )),
        ), 1):
            grid.addWidget(QtWidgets.QLabel(title), row, 0)
            for col, (key, tip) in enumerate(items, 1):
                spin = QtWidgets.QSpinBox()
                spin.setRange(*keybindings.REPEAT_LIMITS[key])
                spin.setValue(repeat[key])
                spin.setSuffix(" ms")
                spin.setToolTip(tip)
                spin.valueChanged.connect(lambda _v: self._on_changed())
                grid.addWidget(spin, row, col)
                self.spins[key] = spin
        close_btn = QtWidgets.QPushButton("閉じる")
        close_btn.clicked.connect(self.accept)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(close_btn, alignment=QtCore.Qt.AlignmentFlag.AlignRight)

    def _on_changed(self) -> None:
        self._apply({key: spin.value() for key, spin in self.spins.items()})


class KeyMappingDialog(QtWidgets.QDialog):
    """キーボードの割り当て画面。「設定」を押してからキーを押すと、その操作に割り当てる。

    1つのキーは1つの操作にだけ割り当てる。別の操作で使っているキーを押したら、
    2つの操作の割り当てを入れ替えて通知する(どちらの操作も空にならないように)。
    この画面を開いている間は盤面は動かない。Escで待機を取り消す。
    """

    def __init__(self, bindings: dict[str, str], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("キーボードの割り当て")
        self.bindings = dict(bindings)
        self.waiting_for: str | None = None
        self.labels: dict[str, QtWidgets.QLabel] = {}
        grid = QtWidgets.QGridLayout()
        for row, (action, text) in enumerate(keybindings.ACTIONS.items()):
            grid.addWidget(QtWidgets.QLabel(text), row, 0)
            label = QtWidgets.QLabel()
            self.labels[action] = label
            grid.addWidget(label, row, 1)
            set_btn = QtWidgets.QPushButton("設定")
            set_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)  # キー入力をこの画面で受け取る
            set_btn.clicked.connect(lambda _c=False, a=action: self.start_waiting(a))
            grid.addWidget(set_btn, row, 2)
        self.message = QtWidgets.QLabel("「設定」を押してから、割り当てたいキーを押してください。")
        defaults_btn = QtWidgets.QPushButton("初期値に戻す")
        defaults_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        defaults_btn.clicked.connect(self._reset_defaults)
        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        for button in box.buttons():
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(self.message)
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(defaults_btn)
        bottom.addStretch(1)
        bottom.addWidget(box)
        layout.addLayout(bottom)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self._refresh()

    def _refresh(self) -> None:
        for action, label in self.labels.items():
            text = self.bindings.get(action, "") or "(なし)"
            if action == self.waiting_for:
                text = "▶ キーを押してください…"
            label.setText(text)

    def start_waiting(self, action: str) -> None:
        self.waiting_for = action
        self.setFocus()
        self._refresh()

    def _reset_defaults(self) -> None:
        self.bindings = dict(keybindings.DEFAULT_BINDINGS)
        self.waiting_for = None
        self._refresh()

    def assign(self, name: str) -> None:
        """待機中の操作にキー名を割り当てる(重複したら入れ替える)。"""
        action = self.waiting_for
        if action is None:
            return
        note = ""
        other = keybindings.action_for(self.bindings, name)
        if other is not None and other != action:
            self.bindings[other] = self.bindings.get(action, "")
            note = f"(「{keybindings.ACTIONS[other]}」は {self.bindings[other] or 'なし'} に入れ替えました)"
        self.bindings[action] = name
        self.message.setText(f"{name} を「{keybindings.ACTIONS[action]}」に割り当てました{note}")
        self.waiting_for = None
        self._refresh()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if self.waiting_for is None:
            super().keyPressEvent(event)
            return
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.waiting_for = None
            self.message.setText("割り当てを取り消しました。")
            self._refresh()
            return
        name = keybindings.key_event_name(event)
        if name is not None:  # 修飾キー単独は待ち続ける
            self.assign(name)


class PadMappingDialog(QtWidgets.QDialog):
    """コントローラーのボタン割り当て画面。

    「設定」を押してからコントローラーのボタン(十字キー・スティックも可)を押すと、
    その操作に割り当てる。1つの入力は1つの操作にだけ割り当てる(重複したら
    前の操作から外して通知する)。この画面を開いている間は盤面は動かない。
    """

    def __init__(self, bindings: dict[str, list[str]], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("コントローラーの割り当て")
        self.bindings = {action: list(inputs) for action, inputs in bindings.items()}
        self.waiting_for: str | None = None
        self._previous: set[str] = set()
        self.labels: dict[str, QtWidgets.QLabel] = {}
        grid = QtWidgets.QGridLayout()
        for row, (action, text) in enumerate(keybindings.ACTIONS.items()):
            grid.addWidget(QtWidgets.QLabel(text), row, 0)
            label = QtWidgets.QLabel()
            self.labels[action] = label
            grid.addWidget(label, row, 1)
            set_btn = QtWidgets.QPushButton("設定")
            set_btn.clicked.connect(lambda _c=False, a=action: self.start_waiting(a))
            clear_btn = QtWidgets.QPushButton("クリア")
            clear_btn.clicked.connect(lambda _c=False, a=action: self._clear(a))
            grid.addWidget(set_btn, row, 2)
            grid.addWidget(clear_btn, row, 3)
        self.message = QtWidgets.QLabel("「設定」を押してから、割り当てたいボタンを押してください。")
        defaults_btn = QtWidgets.QPushButton("初期値に戻す")
        defaults_btn.clicked.connect(self._reset_defaults)
        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(self.message)
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(defaults_btn)
        bottom.addStretch(1)
        bottom.addWidget(box)
        layout.addLayout(bottom)
        self._refresh()

    def _refresh(self) -> None:
        for action, label in self.labels.items():
            names = self.bindings.get(action, [])
            text = ", ".join(names) if names else "(なし)"
            if action == self.waiting_for:
                text = "▶ ボタンを押してください…"
            label.setText(text)

    def start_waiting(self, action: str) -> None:
        self.waiting_for = action
        self._refresh()

    def _clear(self, action: str) -> None:
        self.bindings[action] = []
        self._refresh()

    def _reset_defaults(self) -> None:
        self.bindings = {action: list(inputs) for action, inputs in gamepad.DEFAULT_PAD_BINDINGS.items()}
        self.waiting_for = None
        self._refresh()

    def feed(self, inputs: set[str]) -> None:
        """コントローラーの今の入力。待機中なら新しく押された入力を割り当てる。"""
        pressed = inputs - self._previous
        self._previous = set(inputs)
        if self.waiting_for is None or not pressed:
            return
        name = sorted(pressed)[0]
        note = ""
        for action, names in self.bindings.items():
            if name in names and action != self.waiting_for:
                names.remove(name)
                note = f"(「{keybindings.ACTIONS[action]}」から外しました)"
        self.bindings[self.waiting_for] = [name]
        self.message.setText(f"{name} を「{keybindings.ACTIONS[self.waiting_for]}」に割り当てました{note}")
        self.waiting_for = None
        self._refresh()


# ---- 盤面エディタ ----
def stroke_cells(first: tuple[int, int], last: tuple[int, int]):
    """マウスの前回位置から今回位置までに通ったセル(速く動かしても塗り飛ばさない)。"""
    r0, c0 = first
    r1, c1 = last
    dc, dr = abs(c1 - c0), -abs(r1 - r0)
    sc, sr = (1 if c0 < c1 else -1), (1 if r0 < r1 else -1)
    error = dc + dr
    while True:
        yield r0, c0
        if (r0, c0) == (r1, c1):
            return
        twice = 2 * error
        if twice >= dr:
            error += dr
            c0 += sc
        if twice <= dc:
            error += dc
            r0 += sr


class BoardDraft:
    """編集中の盤面の下書き(練習中の盤面とは別)。1回のドラッグを1回の取り消し単位にする。"""

    def __init__(self, board) -> None:
        self.cells = [list(row) for row in board]
        self.history: list[tuple] = []
        self._before: tuple | None = None

    def frozen(self) -> tuple:
        return tuple(tuple(row) for row in self.cells)

    def begin_stroke(self) -> None:
        self.finish_stroke()
        self._before = self.frozen()

    def paint(self, row: int, col: int, value: str | None) -> None:
        # 押したままなぞったセルは同じ値に塗る(反転方式だと往復で消えるため)
        if 0 <= row < ROWS and 0 <= col < COLS:
            self.cells[row][col] = value

    def finish_stroke(self) -> None:
        if self._before is not None and self._before != self.frozen():
            self.history.append(self._before)
        self._before = None

    def undo(self) -> bool:
        self.finish_stroke()
        if not self.history:
            return False
        self.cells = [list(row) for row in self.history.pop()]
        return True

    def clear(self) -> None:
        self.begin_stroke()
        self.cells = [[None] * COLS for _ in range(ROWS)]
        self.finish_stroke()


class BoardEditor(QtWidgets.QWidget):
    """下書きの盤面を描き、左ドラッグで塗る・右ドラッグで消す。"""

    def __init__(self, draft: BoardDraft, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.draft = draft
        self.brush: str | None = GARBAGE
        self._stroke_value: str | None = None
        self._previous: tuple[int, int] | None = None
        self.setFixedSize(COLS * CELL + 2, ROWS * CELL + 2)

    def _cell_at(self, event: QtGui.QMouseEvent) -> tuple[int, int]:
        pos = event.position()
        return int((pos.y() - 1) // CELL), int((pos.x() - 1) // CELL)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        button = event.button()
        if button not in (QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.RightButton):
            return
        self.draft.begin_stroke()
        self._stroke_value = None if button == QtCore.Qt.MouseButton.RightButton else self.brush
        self._previous = self._cell_at(event)
        self.draft.paint(*self._previous, self._stroke_value)
        self.update()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._previous is None:
            return
        current = self._cell_at(event)
        for row, col in stroke_cells(self._previous, current):
            self.draft.paint(row, col, self._stroke_value)
        self._previous = current
        self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._previous is None:
            return
        self.mouseMoveEvent(event)
        self.draft.finish_stroke()
        self._previous = None

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(20, 20, 24))
        for r, line in enumerate(self.draft.cells):
            for c, value in enumerate(line):
                rect = QtCore.QRect(1 + c * CELL, 1 + r * CELL, CELL - 1, CELL - 1)
                if value is not None:
                    painter.fillRect(rect, _color(value))
                else:
                    # 上端の非表示2行はブロックを置けない(練習開始時に拒否する)ので色を変える
                    painter.fillRect(rect, QtGui.QColor(60, 34, 34) if r < HIDDEN_ROWS else QtGui.QColor(34, 34, 40))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 200, 60), 2))
        y = 1 + HIDDEN_ROWS * CELL
        painter.drawLine(0, y, self.width(), y)


class BoardEditDialog(QtWidgets.QDialog):
    """盤面エディタ。「この盤面から練習」で新しい練習を始める(キャンセルなら何も変えない)。

    apply(board, keep_queue)は開始に失敗したら理由の文字列を返す。その場合は画面を閉じずに理由を出す。
    """

    def __init__(self, board, apply, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("盤面編集")
        self.apply = apply
        self.draft = BoardDraft(board)
        self.editor = BoardEditor(self.draft)
        palette = QtWidgets.QVBoxLayout()
        palette.addWidget(QtWidgets.QLabel("塗る色(右ドラッグで消す)"))
        self.brush_group = QtWidgets.QButtonGroup(self)
        for value, text in [(GARBAGE, "おじゃま"), *[(p, p) for p in PIECES], (None, "消しゴム")]:
            radio = QtWidgets.QRadioButton(text)
            if value is not None and value != GARBAGE:
                radio.setStyleSheet(f"color: {_color(value).name()}; font-weight: bold;")
            radio.toggled.connect(lambda on, v=value: on and setattr(self.editor, "brush", v))
            self.brush_group.addButton(radio)
            palette.addWidget(radio)
            if value == GARBAGE:
                radio.setChecked(True)
        undo_btn = QtWidgets.QPushButton("1つ戻す")
        undo_btn.clicked.connect(self._undo)
        clear_btn = QtWidgets.QPushButton("全消去")
        clear_btn.clicked.connect(self._clear)
        palette.addSpacing(8)
        palette.addWidget(undo_btn)
        palette.addWidget(clear_btn)
        palette.addStretch(1)
        self.message = QtWidgets.QLabel(
            "左ドラッグで塗る・右ドラッグで消す。赤い上端2行には置けません。\n"
            "「この盤面から練習」はツモの先頭(HOLD空)から、\n"
            "「盤面だけ変更」は今の操作ミノ・HOLD・NEXTのまま続けます。"
        )
        self.message.setWordWrap(True)
        box = QtWidgets.QDialogButtonBox()
        start_btn = box.addButton("この盤面から練習", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        # ツモ状況を保ったまま盤面だけ編集する
        keep_btn = box.addButton("盤面だけ変更(ツモ・HOLDはそのまま)", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        keep_btn.clicked.connect(lambda: self._apply(keep_queue=True))
        box.addButton("キャンセル", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        start_btn.setDefault(True)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.editor)
        top.addLayout(palette)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.message)
        layout.addWidget(box)

    def _undo(self) -> None:
        self.draft.undo()
        self.editor.update()

    def _clear(self) -> None:
        self.draft.clear()
        self.editor.update()

    def accept(self) -> None:
        self._apply(keep_queue=False)

    def _apply(self, keep_queue: bool) -> None:
        self.draft.finish_stroke()
        error = self.apply(self.draft.frozen(), keep_queue)
        if error:
            self.message.setText(f"<span style='color:#ff6060'>開始できません: {error}</span>")
            return
        super().accept()


# ---- 1〜3巡目のツモ順設定 ----
def move_in_bag(bag, source: int, destination: int) -> tuple[str, ...]:
    """巡の中の挿入移動(交換ではない): source番目をdestination番目へ移し、間を詰める。"""
    if not (0 <= source < len(bag) and 0 <= destination < len(bag)):
        raise ValueError("巡の外へは移動できません")
    result = list(bag)
    result.insert(destination, result.pop(source))
    return tuple(result)


class BagRow(QtWidgets.QListWidget):
    """1巡分(7枚)のカード。同じ行の中だけドラッグで並べ替える(別の巡へは移せない)。"""

    def __init__(self, pieces, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFlow(QtWidgets.QListView.Flow.LeftToRight)
        self.setWrapping(False)
        self.setSpacing(3)
        self.setFixedHeight(66)
        self.setMinimumWidth(7 * 58 + 12)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(True)
        self.set_pieces(pieces)

    def set_pieces(self, pieces) -> None:
        self.clear()
        font = QtGui.QFont()
        font.setBold(True)
        font.setPointSize(14)
        for piece in pieces:
            item = QtWidgets.QListWidgetItem(piece)
            item.setSizeHint(QtCore.QSize(52, 52))
            item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            item.setBackground(_color(piece))
            item.setForeground(QtGui.QColor(20, 20, 20))
            item.setFont(font)
            self.addItem(item)

    def pieces(self) -> tuple[str, ...]:
        return tuple(self.item(i).text() for i in range(self.count()))

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return
        super().dropEvent(event)


class BagEditDialog(QtWidgets.QDialog):
    """1〜3巡目のツモ順(横7枚×3段)。各巡は7種類を1個ずつ、行の中でドラッグして並べ替える。

    4巡目以降は同じシードの配列のまま。apply(bags)は失敗したら理由の文字列を返す。
    """

    def __init__(self, bags, seed_bags, apply, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ツモ順設定(1〜3巡目)")
        self.apply = apply
        self.seed_bags = seed_bags
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel("カードをドラッグして、各巡の中で順番を入れ替えます(左が先に出ます)。"))
        self.rows: list[BagRow] = []
        for number, bag in enumerate(bags, 1):
            layout.addWidget(QtWidgets.QLabel(f"{number}巡目({number * 7 - 6}〜{number * 7}個目)"))
            row = BagRow(bag)
            self.rows.append(row)
            layout.addWidget(row)
        tools = QtWidgets.QHBoxLayout()
        seed_btn = QtWidgets.QPushButton("元の並びに戻す")
        seed_btn.clicked.connect(lambda: self._set(self.seed_bags))
        shuffle_btn = QtWidgets.QPushButton("ランダムに並べる")
        shuffle_btn.clicked.connect(lambda: self._set([random.sample(PIECES, len(PIECES)) for _ in self.rows]))
        tools.addWidget(seed_btn)
        tools.addWidget(shuffle_btn)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.message = QtWidgets.QLabel("適用すると、このツモ順で最初から練習を始めます(開始盤面はそのまま)。")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        box = QtWidgets.QDialogButtonBox()
        box.addButton("このツモ順で練習", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton("キャンセル", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _set(self, bags) -> None:
        for row, bag in zip(self.rows, bags):
            row.set_pieces(bag)

    def value(self) -> tuple[tuple[str, ...], ...]:
        return validate_bags(row.pieces() for row in self.rows)

    def accept(self) -> None:
        try:
            error = self.apply(self.value())
        except ValueError as exc:
            error = str(exc)
        if error:
            self.message.setText(f"<span style='color:#ff6060'>開始できません: {error}</span>")
            return
        super().accept()

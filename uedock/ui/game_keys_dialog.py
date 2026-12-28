"""「ゲームのキー設定」画面: プラグインがゲームへ操作を送る時に使う、操作ごとのキー・ボタン(uedock/game_keys.py)。

7行(操作)× 2列(1P・2P)の表。同じ側で同じキーを2つ以上の操作に割り当てたら赤字で知らせる(保存は止めない)。
「保存して閉じる」で config/game_keys.json に保存する。「保存せずに閉じる」なら元のまま。
"""

from __future__ import annotations

from PySide6 import QtWidgets

from .. import game_keys as gk

SIDE_TEXT = {"1p": "1P", "2p": "2P"}
WARNING_STYLE = "color: #d00; font-weight: bold;"


class GameKeysDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ゲームのキー設定")
        self.settings = gk.load()
        self.saved = gk.load()  # 開いた時の設定(変えたかどうかを比べる)
        self._discarding = False
        root = QtWidgets.QVBoxLayout(self)

        guide = QtWidgets.QLabel(
            "プラグイン(全自動プラグインなど)がゲームへ操作を送る時に押すキー・ボタンです。"
            "ゲーム側のキー設定と同じにしてください(違うと操作が届きません)。"
            "ゲーム側のキー設定を変えていなければ、初期値のままで合っています。")
        guide.setWordWrap(True)
        root.addWidget(guide)
        relay_note = QtWidgets.QLabel(
            "人が手で 2P を操作するための「キーボードからの中継」(「仮想コントローラー…」の画面)とは別の設定です。")
        relay_note.setWordWrap(True)
        relay_note.setStyleSheet("color: gray;")
        root.addWidget(relay_note)

        grid = QtWidgets.QGridLayout()
        grid.addWidget(QtWidgets.QLabel("操作"), 0, 0)
        for col, side in enumerate(gk.SIDES, start=1):
            header = QtWidgets.QLabel(SIDE_TEXT[side])
            header.setStyleSheet("font-weight: bold;")
            grid.addWidget(header, 0, col)
            device = QtWidgets.QLabel(gk.DEVICE_TEXT[self.settings.device(side)])  # 送る先(今は固定)
            device.setStyleSheet("color: gray;")
            grid.addWidget(device, 1, col)
        self.combos: dict[tuple[str, str], QtWidgets.QComboBox] = {}
        for row, action in enumerate(gk.ACTIONS, start=2):
            grid.addWidget(QtWidgets.QLabel(gk.ACTION_TEXT[action]), row, 0)
            for col, side in enumerate(gk.SIDES, start=1):
                combo = QtWidgets.QComboBox()
                device = self.settings.device(side)
                for name in gk.choices(device):
                    combo.addItem(gk.name_text(device, name), name)
                combo.activated.connect(lambda _index, s=side, a=action: self._key_chosen(s, a))
                self.combos[(side, action)] = combo
                grid.addWidget(combo, row, col)
        root.addLayout(grid)

        self.warning_labels: dict[str, QtWidgets.QLabel] = {}
        for side in gk.SIDES:
            label = QtWidgets.QLabel()
            label.setWordWrap(True)
            label.setStyleSheet(WARNING_STYLE)
            self.warning_labels[side] = label
            root.addWidget(label)

        row = QtWidgets.QHBoxLayout()
        reset = QtWidgets.QPushButton("初期値に戻す")
        reset.clicked.connect(self._reset)
        row.addWidget(reset)
        row.addStretch(1)
        root.addLayout(row)

        self.changed_label = QtWidgets.QLabel()
        root.addWidget(self.changed_label)

        actions = QtWidgets.QDialogButtonBox()
        self.save_button = actions.addButton("保存して閉じる", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.discard_button = actions.addButton("保存せずに閉じる", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        actions.accepted.connect(self.accept)
        self.discard_button.clicked.connect(self._discard)
        root.addWidget(actions)

        self._show_all()

    # ---- 表示 ----

    def _show_all(self) -> None:
        for side in gk.SIDES:
            keys = self.settings.keys(side)
            for action in gk.ACTIONS:
                combo = self.combos[(side, action)]
                combo.setCurrentIndex(max(combo.findData(keys[action]), 0))
        self._refresh()

    def warning_text(self, side: str) -> str:
        """その側の重なりの知らせ(無ければ空)。"""
        device = self.settings.device(side)
        parts = [f"{gk.name_text(device, name)} = " + " / ".join(gk.ACTION_TEXT[a] for a in actions)
                 for name, actions in self.settings.duplicates(side).items()]
        if not parts:
            return ""
        return f"{SIDE_TEXT[side]} で同じキーを2つ以上の操作に割り当てています: {'; '.join(parts)}"

    def _refresh(self) -> None:
        for side in gk.SIDES:
            text = self.warning_text(side)
            label = self.warning_labels[side]
            label.setText(text)
            label.setVisible(bool(text))
            duplicated = {a for actions in self.settings.duplicates(side).values() for a in actions}
            for action in gk.ACTIONS:
                self.combos[(side, action)].setStyleSheet(WARNING_STYLE if action in duplicated else "")
        self.changed_label.setText("設定を変えました。「保存して閉じる」で保存します" if self.changed() else "")

    # ---- 操作 ----

    def _key_chosen(self, side: str, action: str) -> None:
        self.settings.set_key(side, action, self.combos[(side, action)].currentData())
        self._refresh()

    def _reset(self) -> None:
        self.settings = gk.GameKeys(devices={side: self.settings.device(side) for side in gk.SIDES},
                                    mapping={side: dict(gk.DEFAULT_KEYS[self.settings.device(side)]) for side in gk.SIDES})
        self._show_all()

    def changed(self) -> bool:
        return self.settings.to_json() != self.saved.to_json()

    def accept(self) -> None:
        """保存して閉じる(重なりがあっても保存する)。"""
        if self.changed():
            try:
                gk.save(self.settings)
            except OSError as exc:
                QtWidgets.QMessageBox.warning(self, "ゲームのキー設定", f"保存できませんでした: {exc}")
                return
        super().accept()

    def _discard(self) -> None:
        self._discarding = True
        self.reject()

    def reject(self) -> None:
        """保存せずに閉じる。× や Esc で閉じる時は、変えた設定があれば確かめる。"""
        if self.changed() and not self._discarding:
            answer = QtWidgets.QMessageBox.question(
                self, "ゲームのキー設定", "変えた設定を保存せずに閉じますか?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        super().reject()

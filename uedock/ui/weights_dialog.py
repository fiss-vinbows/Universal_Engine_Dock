"""「重み…」の画面。エンジンの重みの一覧ファイル(uedock/weights_catalog.py)を並べて、1つ選ぶ。

おすすめ・標準などはいつも見える所に、過去の版は折りたたんで出す。過去の版を使っている時は、開いた状態で始める。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from .. import i18n
from ..weights_catalog import GROUP_MAIN, WeightsItem


def _same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


class WeightsDialog(QtWidgets.QDialog):
    def __init__(self, engine: str, items: list[WeightsItem], current: Path | None,
                 parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"「{engine}」の重み")
        self._current = current
        self.chosen: Path | None = current
        self.buttons: list[tuple[QtWidgets.QRadioButton, WeightsItem | None]] = []
        self._group = QtWidgets.QButtonGroup(self)
        self._folder = items[0].path.parent if items else (current.parent if current else Path())
        layout = QtWidgets.QVBoxLayout(self)

        inner = QtWidgets.QWidget()
        rows = QtWidgets.QVBoxLayout(inner)
        main = [i for i in items if i.group == GROUP_MAIN]
        past = [i for i in items if i.group != GROUP_MAIN]
        for item in main:
            self._add_row(rows, item, current)
        if current is not None and not any(_same_file(i.path, current) for i in items):
            # 自分で選んだファイルや、前の版のフォルダの重みを使っている時
            button = QtWidgets.QRadioButton(f"一覧に無いファイル: {current.name}")
            button.setToolTip(str(current))
            self._register(rows, button, None, True)
        self.past_toggle = QtWidgets.QToolButton()
        self.past_toggle.setText(f"過去の版({len(past)})")
        self.past_toggle.setCheckable(True)
        self.past_toggle.setAutoRaise(True)
        self.past_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.past_toggle.setVisible(bool(past))
        self.past_box = QtWidgets.QWidget()
        past_rows = QtWidgets.QVBoxLayout(self.past_box)
        past_rows.setContentsMargins(20, 0, 0, 0)
        for item in past:
            self._add_row(past_rows, item, current)
        rows.addWidget(self.past_toggle)
        rows.addWidget(self.past_box)
        rows.addStretch(1)
        self.past_toggle.toggled.connect(self._show_past)
        opened = not main or any(b.isChecked() and i in past for b, i in self.buttons)
        self.past_toggle.setChecked(opened)
        self._show_past(opened)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        layout.addWidget(scroll, 1)

        self.description = QtWidgets.QLabel()
        self.description.setTextFormat(QtCore.Qt.TextFormat.PlainText)  # 一覧ファイルの文字を HTML として扱わない
        self.description.setWordWrap(True)
        self.description.setMinimumHeight(self.description.fontMetrics().lineSpacing() * 4)
        self.description.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.description)

        bottom = QtWidgets.QHBoxLayout()
        other = QtWidgets.QPushButton("ほかのファイルを選ぶ…")
        other.setAutoDefault(False)
        other.clicked.connect(self._choose_file)
        bottom.addWidget(other)
        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self.ok_button = box.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        bottom.addWidget(box, 1)
        layout.addLayout(bottom)
        self.resize(480, 420)
        self._show_selected()

    def _add_row(self, rows: QtWidgets.QVBoxLayout, item: WeightsItem, current: Path | None) -> None:
        parts = [item.shown_name(i18n.language()), item.version, i18n.tr("おすすめ") if item.recommended else ""]
        # 名前は一覧ファイルが言語ごとに持つので、画面の側では訳さない
        button = QtWidgets.QRadioButton(i18n.Raw("  ".join(p for p in parts if p).replace("&", "&&")))
        self._register(rows, button, item, current is not None and _same_file(item.path, current))

    def _register(self, rows: QtWidgets.QVBoxLayout, button: QtWidgets.QRadioButton, item: WeightsItem | None,
                  checked: bool) -> None:
        self._group.addButton(button)  # 折りたたみの中と外で、選べるのは1つだけにする
        self.buttons.append((button, item))
        button.setChecked(checked)
        button.toggled.connect(self._show_selected)
        rows.addWidget(button)

    def _show_past(self, opened: bool) -> None:
        self.past_box.setVisible(opened)
        self.past_toggle.setArrowType(QtCore.Qt.ArrowType.DownArrow if opened else QtCore.Qt.ArrowType.RightArrow)

    def _show_selected(self) -> None:
        button, item = next(((b, i) for b, i in self.buttons if b.isChecked()), (None, None))
        self.ok_button.setEnabled(button is not None)
        if item is None:
            self.chosen = self._current
            self.description.setText(i18n.Raw(button.toolTip()) if button is not None else "重みを選んでください")
            return
        self.chosen = item.path
        head = " / ".join(p for p in (item.path.name, item.date) if p)
        self.description.setText(i18n.Raw("\n".join(p for p in (item.shown_description(i18n.language()), head) if p)))

    def _choose_file(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "評価の重み", str(self._folder), "すべて (*)")
        if path:
            self.chosen = Path(path)
            self.accept()

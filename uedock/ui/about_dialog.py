"""「バージョン情報」画面: 使っている版と、GitHub のページへのリンク。

新しい版があるかは調べない(通信しない)。リンクは押した時だけ、いつものブラウザで開く。
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from ..paths import APP_NAME
from ..version import GITHUB_URL, RELEASES_URL, VERSION


class AboutDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("バージョン情報")
        root = QtWidgets.QVBoxLayout(self)
        name = QtWidgets.QLabel(APP_NAME)
        name.setStyleSheet("font-size: 18px; font-weight: bold;")
        root.addWidget(name)
        self.version_label = QtWidgets.QLabel(f"バージョン {VERSION}")
        self.version_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)  # 不具合を知らせる時に写せるように
        root.addWidget(self.version_label)
        self.url_label = QtWidgets.QLabel(f'GitHub: <a href="{GITHUB_URL}">{GITHUB_URL}</a>')
        self.url_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextBrowserInteraction)
        self.url_label.linkActivated.connect(self._open)
        root.addWidget(self.url_label)
        # Qt と PySide6 の行は、LGPL v3 の4条(使っていることと著作権の表示、ライセンス文の場所)のために要る
        note = QtWidgets.QLabel("ライセンス: GPL v3(同梱するもののライセンス文は licenses/ にあります)\n"
                                "画面の部品に Qt と PySide6(LGPL v3)を使っています。Copyright (C) The Qt Company Ltd. and other contributors。"
                                "LGPL v3 と GPL v3 の全文も licenses/ にあります。\n"
                                "非公式のファンツールで、株式会社セガおよび The Tetris Company とは関係ありません。")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        root.addWidget(note)

        row = QtWidgets.QHBoxLayout()
        self.github_btn = QtWidgets.QPushButton("GitHub を開く")
        self.github_btn.clicked.connect(lambda: self._open(GITHUB_URL))
        row.addWidget(self.github_btn)
        self.releases_btn = QtWidgets.QPushButton("新しい版を確かめる")
        self.releases_btn.setToolTip("GitHub のリリースのページをブラウザで開きます")
        self.releases_btn.clicked.connect(lambda: self._open(RELEASES_URL))
        row.addWidget(self.releases_btn)
        row.addStretch(1)
        close = QtWidgets.QPushButton("閉じる")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        root.addLayout(row)

    @staticmethod
    def _open(url: str) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

"""録画の設定(メイン画面の「録画の設定…」)。1秒あたりの枚数・大きさ・画質を選び、1分あたりの大きさの目安を出す。

設定は config/recording.json に保存し、次に録り始めた時から使う(uedock/recording.py の RecordingSettings)。
"""

from __future__ import annotations

from PySide6 import QtWidgets

from ..recording import FPS_CHOICES, HEIGHT_CHOICES, QUALITY_FACTORS, RecordingSettings

FPS_NOTES = {
    15: "15fps(軽い)",
    30: "30fps",
    60: "60fps(なめらか。PC の負荷が増えます)",
}
QUALITY_NOTES = {
    "low": "低め(ファイルが小さい)",
    "standard": "標準",
    "high": "高め(ファイルが大きい)",
}


class RecordingSettingsDialog(QtWidgets.QDialog):
    def __init__(self, settings: RecordingSettings, recording: bool = False,
                 parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("録画の設定")
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()

        self.fps_combo = QtWidgets.QComboBox()
        for fps in FPS_CHOICES:
            self.fps_combo.addItem(FPS_NOTES[fps], fps)
        self.fps_combo.setToolTip("60fps は、画面を GPU で取れない PC では 60 枚に届かないことがあります")
        form.addRow("1秒あたりの枚数:", self.fps_combo)

        self.height_combo = QtWidgets.QComboBox()
        for height in HEIGHT_CHOICES:
            self.height_combo.addItem(f"{height * 16 // 9}×{height}({height}p)", height)
        self.height_combo.setToolTip("ゲームの画面をこの大きさに縮める・広げて録ります")
        form.addRow("大きさ:", self.height_combo)

        self.quality_combo = QtWidgets.QComboBox()
        for key in QUALITY_FACTORS:
            self.quality_combo.addItem(QUALITY_NOTES[key], key)
        form.addRow("画質:", self.quality_combo)
        layout.addLayout(form)

        self.estimate_label = QtWidgets.QLabel()
        layout.addWidget(self.estimate_label)
        note = "変えた設定は、次に録り始めた時から使います。"
        if recording:
            note += "今の録画は、今の設定のまま続けます。"
        self.note_label = QtWidgets.QLabel(note)
        self.note_label.setWordWrap(True)
        layout.addWidget(self.note_label)

        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        self.fps_combo.setCurrentIndex(self.fps_combo.findData(settings.fps))
        self.height_combo.setCurrentIndex(self.height_combo.findData(settings.height))
        self.quality_combo.setCurrentIndex(self.quality_combo.findData(settings.quality))
        for combo in (self.fps_combo, self.height_combo, self.quality_combo):
            combo.currentIndexChanged.connect(self._update_estimate)
        self._update_estimate()

    def settings(self) -> RecordingSettings:
        return RecordingSettings(
            fps=self.fps_combo.currentData(),
            height=self.height_combo.currentData(),
            quality=self.quality_combo.currentData(),
        )

    def _update_estimate(self) -> None:
        settings = self.settings()
        self.estimate_label.setText(
            f"1分あたり 約{settings.mb_per_minute:.0f}MB(データ量 {settings.bitrate / 1_000_000:.1f}Mbps)"
        )


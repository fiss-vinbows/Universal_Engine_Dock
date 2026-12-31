"""追加エンジンのプラグイン(標準): 公開されている思考エンジンを、利用者の PC で組み立てて使えるようにする。

「エンジンの登録」画面に「公開エンジンを組み立てる…」のボタンを足す。押すと、エンジンごとに説明・組み立てた状態・「組み立てる」などの並ぶ画面を開く。
組み立てたエンジンは、起動し直さなくても思考エンジンの一覧に並ぶ(「エンジンの登録」に同じ名前があれば、登録の方を使う)。

配布物にはエンジンの本体と実行ファイルを入れない(手元で組み立てたものは tools/build_exe.py の PLUGIN_IGNORE で除く)。
公開されているエンジンはそのままでは本体と話せないので、エンジンごとに入出力をつなぐプログラム(ブリッジ)を持つ。手の選び方は
配布元のまま変えない。ぷよは本体の規格(docs/ENGINE_SPEC.md)、テトリスは TBP(Tetris Bot Protocol)でつなぐ。

エンジンを足す時は、このフォルダに <エンジンの名前>/ を作って build.bat・README.md(手順)・ブリッジを置き、ENGINES に1つ足す。
組み立てのスクリプトの共通部分は build_common.ps1。英語の訳は catalog_en.py。
"""

from __future__ import annotations

import importlib.util
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from uedock.extension import Extension
from uedock.game_mode import EngineSpec
from uedock.i18n import Catalog
from uedock.plugin_api import Plugin

HERE = Path(__file__).resolve().parent
POLL_MS = 1000  # 組み立ての終わりを見る間隔

BUILT_COLOR, WAITING_COLOR, FAILED_COLOR = "#3fa650", "#c07000", "#d04040"


@dataclass(frozen=True)
class PublishedEngine:
    """公開されている思考エンジン1つ。"""

    game: str  # ゲームモードの ID
    name: str  # 一覧に出す名前。フォルダと実行ファイルも同じ名前
    author: str
    url: str  # 配布元
    needs: str  # 組み立てるのに要るもの
    args: tuple[str, ...] = ()

    @property
    def folder(self) -> Path:
        return HERE / self.name

    @property
    def exe(self) -> Path:
        return self.folder / f"{self.name}.exe"

    def spec(self) -> EngineSpec:
        return EngineSpec(self.name, self.exe, self.args)


NEEDS_GCC = "組み立てに要るもの: C++ のコンパイラ WinLibs(無料。空き容量 1〜2GB)"

ENGINES = (
    # --think-frame は考える量(配布元の切り替えのまま。0〜2 = 軽い、3〜8 = 中、9以上 = 重い。重くても1手 0.2秒ほど)
    PublishedEngine("puyo", "ghoti", "morioprog", "https://github.com/morioprog/ghoti",
                    "組み立てに要るもの: Rust(無料。空き容量 数GB)。AVX2 と BMI2 に対応した CPU でだけ動きます", ("--think-frame", "9")),
    PublishedEngine("puyo", "lys", "citrus610", "https://github.com/citrus610/lys", NEEDS_GCC),
    PublishedEngine("tetris", "lemon-tea-2", "citrus610", "https://github.com/citrus610/lemon-tea-2", NEEDS_GCC),
)
GAME_NAMES = {"puyo": "ぷよ", "tetris": "テトリス"}

# 思考エンジンの一覧に出すもの(Plugin.engines)。組み立てるたびに update_listed() で中身を入れ替える
LISTED: dict[str, tuple[EngineSpec, ...]] = {}


def update_listed() -> bool:
    """組み立ててあるエンジンだけを LISTED に入れる。変わったら True。"""
    found = {game: tuple(e.spec() for e in ENGINES if e.game == game and e.exe.exists()) for game in GAME_NAMES}
    if found == LISTED:
        return False
    LISTED.clear()
    LISTED.update(found)
    return True


def start_build(engine: PublishedEngine) -> subprocess.Popen:
    """そのエンジンの build.bat を、新しい黒い画面で実行する(ダブルクリックした時と同じ)。"""
    # 外側の引用符は cmd の /s が外す。フォルダの名前に空白や & があっても、1つのファイル名として渡る
    command = f'cmd.exe /d /s /c ""{engine.folder / "build.bat"}""'
    return subprocess.Popen(command, cwd=str(engine.folder), creationflags=subprocess.CREATE_NEW_CONSOLE)


class Builds(QtCore.QObject):
    """組み立ての進み具合。画面を閉じても、組み立てが終わるまで見続ける。"""

    changed = QtCore.Signal()

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._running: dict[str, tuple[subprocess.Popen, object]] = {}
        self.failed: set[str] = set()  # 最後の組み立てで、実行ファイルができなかったもの
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self.poll)

    @staticmethod
    def _stamp(engine: PublishedEngine) -> object:
        """実行ファイルが新しくなったかを見るための印。"""
        try:
            info = engine.exe.stat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size

    def is_running(self, engine: PublishedEngine) -> bool:
        return engine.name in self._running

    def start(self, engine: PublishedEngine) -> str | None:
        """組み立て始める。始められなければ理由を返す。"""
        if self.is_running(engine):
            return None
        try:
            self._running[engine.name] = (start_build(engine), self._stamp(engine))
        except OSError as exc:
            return str(exc)
        self.failed.discard(engine.name)
        self._timer.start()
        self.changed.emit()
        return None

    def poll(self) -> None:
        """終わった組み立てを片付ける。"""
        ended = [e for e in ENGINES if e.name in self._running and self._running[e.name][0].poll() is not None]
        for engine in ended:
            _process, before = self._running.pop(engine.name)
            if self._stamp(engine) in (None, before):
                self.failed.add(engine.name)
        if not self._running:
            self._timer.stop()
        if ended:
            self.changed.emit()


class GuideDialog(QtWidgets.QDialog):
    """手順(README.md)を読む画面。"""

    def __init__(self, engine: PublishedEngine, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{engine.name} の手順")
        layout = QtWidgets.QVBoxLayout(self)
        self.text = QtWidgets.QTextBrowser()
        self.text.setOpenExternalLinks(True)
        self.text.setMarkdown((engine.folder / "README.md").read_text(encoding="utf-8"))
        layout.addWidget(self.text)
        close = QtWidgets.QPushButton("閉じる")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        self.resize(760, 640)


class EngineRow(QtWidgets.QWidget):
    """エンジン1つ分の説明とボタン。"""

    def __init__(self, engine: PublishedEngine, builds: Builds, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.builds = builds
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 8)
        row = QtWidgets.QHBoxLayout()
        name = QtWidgets.QLabel(engine.name)
        name.setStyleSheet("font-size: 16px; font-weight: bold;")
        row.addWidget(name)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        layout.addLayout(row)
        about = QtWidgets.QLabel(f"{engine.author} 作、MIT License")
        about.setStyleSheet("color: gray;")
        layout.addWidget(about)
        needs = QtWidgets.QLabel(engine.needs)
        needs.setWordWrap(True)
        needs.setStyleSheet("color: gray;")
        layout.addWidget(needs)
        row = QtWidgets.QHBoxLayout()
        self.build_btn = self._button(row, "組み立てる", self._build)
        self.build_btn.setToolTip("配布元からソースを取得し、この PC で組み立てます(黒い画面が開きます。1〜数分かかります)")
        self.guide_btn = self._button(row, "手順…", lambda: GuideDialog(engine, self).exec())
        self.guide_btn.setToolTip("コンパイラの入れ方と、うまくいかない時の直し方を出します")
        self.folder_btn = self._button(
            row, "フォルダを開く", lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(engine.folder))))
        self.site_btn = self._button(row, "配布元を開く", lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(engine.url)))
        self.site_btn.setToolTip(engine.url)
        row.addStretch(1)
        layout.addLayout(row)
        self.refresh()

    @staticmethod
    def _button(row: QtWidgets.QHBoxLayout, text: str, action) -> QtWidgets.QPushButton:  # noqa: ANN001
        button = QtWidgets.QPushButton(text)
        button.setAutoDefault(False)  # Enter キーで組み立て始めないように
        button.clicked.connect(lambda _checked=False: action())
        row.addWidget(button)
        return button

    def refresh(self) -> None:
        built, running = self.engine.exe.exists(), self.builds.is_running(self.engine)
        if running:
            text, color = "組み立てています。黒い画面の表示を見て、終わったらその画面を閉じてください", WAITING_COLOR
        elif self.engine.name in self.builds.failed:
            text, color = "組み立てられませんでした。「手順…」の「うまくいかない時」を見てください", FAILED_COLOR
            if built:
                text = "組み立て直せませんでした(前に組み立てたものを使います)。「手順…」の「うまくいかない時」を見てください"
        elif built:
            text, color = "使えます", BUILT_COLOR
        else:
            text, color = "まだ組み立てていません", WAITING_COLOR
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};")
        self.build_btn.setText("組み立て直す" if built else "組み立てる")
        self.build_btn.setEnabled(not running)

    def _build(self) -> None:
        error = self.builds.start(self.engine)
        if error is not None:
            QtWidgets.QMessageBox.warning(self, "組み立てられません", error)


class EnginesDialog(QtWidgets.QDialog):
    """公開エンジンの組み立ての画面。"""

    def __init__(self, builds: Builds, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("公開エンジンの組み立て")
        root = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel(
            "公開されている思考エンジンを、この PC で組み立てて使えるようにします。エンジンの本体は同梱していません。\n"
            "組み立てたエンジンは、メイン画面の「思考エンジン」の一覧に並びます。")
        intro.setWordWrap(True)
        root.addWidget(intro)
        body = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        self.rows: dict[str, EngineRow] = {}
        for game, game_name in GAME_NAMES.items():
            box = QtWidgets.QGroupBox(game_name)
            inner = QtWidgets.QVBoxLayout(box)
            for engine in ENGINES:
                if engine.game == game:
                    self.rows[engine.name] = EngineRow(engine, builds)
                    inner.addWidget(self.rows[engine.name])
            column.addWidget(box)
        column.addStretch(1)
        scroll = QtWidgets.QScrollArea()  # エンジンが増えた時・画面が低い時のため
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        row = QtWidgets.QHBoxLayout()
        hint = QtWidgets.QLabel("自分で用意したエンジンは、「思考エンジンの登録」の「追加…」から足せます。")
        hint.setStyleSheet("color: gray;")
        row.addWidget(hint, 1)
        close = QtWidgets.QPushButton("閉じる")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        root.addLayout(row)
        builds.changed.connect(self.refresh)
        self.resize(720, 620)

    def refresh(self) -> None:
        for row in self.rows.values():
            row.refresh()


class EnginesExtension(Extension):
    """「エンジンの登録」画面に「公開エンジンを組み立てる…」のボタンを足し、組み立てたエンジンを一覧に出す。"""

    def install(self, window) -> None:  # noqa: ANN001
        self.window = window
        self.builds = Builds(window)
        self.builds.changed.connect(self._list_engines)

    def engine_dialog(self, window, dialog) -> None:  # noqa: ANN001, ARG002
        button = QtWidgets.QPushButton("公開エンジンを組み立てる…")
        button.setToolTip("公開されている思考エンジン(ghoti・lys・lemon-tea-2)を組み立てて、使えるようにします")
        button.clicked.connect(lambda _checked=False: self._open(dialog))
        dialog.add_tool_widget(button)

    def stopped(self, window) -> None:  # noqa: ANN001
        # 支援モードの間に組み立て終わった分。止め終わってから一覧を作り直す
        QtCore.QTimer.singleShot(0, self.builds, self._list_engines)

    def _open(self, parent: QtWidgets.QWidget) -> None:
        self._list_engines()  # 手で build.bat を実行した分・exe を写した分も、開いた時に見つける
        dialog = EnginesDialog(self.builds, parent)
        dialog.exec()
        dialog.deleteLater()
        self._list_engines()

    def _list_engines(self) -> None:
        if self.window.assist_running():
            return  # 動いている間は、始めた時の設定のままにする
        if update_listed():
            self.window.engines_changed()


def _load_english() -> dict:
    """隣の catalog_en.py の訳(ほかのプラグインにも同じ名前のファイルがあるので、場所を指定して読む)。"""
    spec = importlib.util.spec_from_file_location("_extra_engines_catalog_en", HERE / "catalog_en.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ENTRIES


update_listed()

PLUGIN = Plugin(
    id="extra_engines",
    name="追加エンジン",
    description="公開されている思考エンジン(ぷよの ghoti・lys、テトリスの lemon-tea-2)を使えるようにします。"
                "メイン画面の「エンジンの登録…」にある「公開エンジンを組み立てる…」で組み立てると、思考エンジンの一覧に並びます",
    engines=LISTED,
    translations={"en": Catalog(entries=_load_english())},
    extension=EnginesExtension,
)

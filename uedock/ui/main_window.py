"""メイン画面の枠(ゲームの中身に関わらない部分)。

- ゲームのウィンドウの検出と大きさの調整
- 対戦モード(1P・2P)・一人用モードのタブと、サイドごとの「ゲーム種別 → 思考エンジン → ゲームモードの設定」
- 支援モードの開始・終了(中身は各ゲームモードの start_assist)
- シミュレーターのボタン(各ゲームモードが登録したもの)
- エンジンの登録・プラグイン・バージョン情報
- 新しい版の知らせ(uedock/update_check.py。調べ始めるのは uedock/app.py)
- OBS 出力(OBS 出力プラグインが有効な時だけ。uedock/obs_output.py)
- 録画(録画プラグインが有効な時だけ。uedock/recording.py)
- プラグインの拡張(uedock/extension.py)が足す項目と、支援モードの前後の処理
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .. import character_select, i18n, virtual_controller
from ..assist import build_requests, mixed_note
from ..capture.game_window import (
    CLIENT_SIZE_PRESETS,
    GameWindow,
    find_game_window,
    list_windows,
    load_window_size,
    resize_client,
    save_saved_window,
    save_window_size,
)
from ..engine_registry import Registry, SideSelection, available_engines
from ..game_mode import (
    LAYOUT_SIDES,
    LAYOUT_SOLO,
    LAYOUT_VERSUS,
    NO_GAME,
    NO_GAME_LABEL,
    SIDE_LABELS,
    AssistSession,
    GameMode,
    SimulatorEntry,
    all_modes,
)
from ..obs_output import ObsOutput
from ..paths import APP_TITLE
from ..recording import (
    RECORD_DIR,
    AssistRecorder,
    load_enabled as load_recording,
    load_settings as load_recording_settings,
    save_enabled as save_recording,
    save_settings as save_recording_settings,
)
from ..plugin_api import FEATURE_DEBUG_LOG, FEATURE_OBS_OVERLAY, FEATURE_RECORDING, FEATURE_VIRTUAL_CONTROLLER
from ..plugin_loader import PluginManager, save_disabled, save_extra_dirs, set_current
from ..update_check import UpdateChecker, load_enabled as load_update_check
from ..version import RELEASES_URL, VERSION
from .about_dialog import AboutDialog
from .engine_dialog import EngineRegistryDialog
from .game_keys_dialog import GameKeysDialog
from .obs_dialog import ObsGuideDialog
from .plugin_dialog import PluginDialog
from .recording_dialog import RecordingSettingsDialog
from .toggle_switch import ToggleSwitch
from .window_dialog import WindowPickDialog

MISSING_SUFFIX = "(見つかりません)"
# 検出したウィンドウの題名を出す長さ(文字)。1行で出すので、長いままだとメイン画面が横に伸びる
TITLE_LENGTH = 30
# 検出したゲームのウィンドウでは使えないゲーム種別(例: ぷよぷよeスポーツのテトリス)に付ける印
UNAVAILABLE_SUFFIX = "(このゲームでは使えません)"
# 支援なしにした対戦のサイドで遊ぶゲームの欄(SideBox.played_combo)
PLAYED_LABEL = "このサイドのゲーム:"
PLAYED_UNKNOWN_LABEL = "分からない(相手と同じとみなす)"
# 支援モードが自分で止まった(ゲームのウィンドウが動いた等)のを確かめる間隔
SESSION_POLL_MS = 500
# 新しい版の知らせの文字の色(暗い画面・明るい画面のそれぞれで読める濃さのオレンジ)
UPDATE_COLOR_DARK = "#ffb020"
UPDATE_COLOR_LIGHT = "#b04a00"


class SideBox(QtWidgets.QGroupBox):
    """1つのサイドの枠: ゲーム種別・思考エンジンと、ゲームモードの設定項目。"""

    changed = QtCore.Signal()

    def __init__(self, side: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(SIDE_LABELS[side], parent)
        self.side = side
        self._loading = False
        self._panel: QtWidgets.QWidget | None = None
        self._layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.game_combo = QtWidgets.QComboBox()
        self.game_combo.currentIndexChanged.connect(self._emit)
        form.addRow("ゲーム種別:", self.game_combo)
        self.engine_combo = QtWidgets.QComboBox()
        self.engine_combo.currentIndexChanged.connect(self._emit)
        self.engine_combo.currentIndexChanged.connect(self._tell_engine)
        self.engine_combo.currentIndexChanged.connect(self._load_character)
        # 「キャラ選択」(標準プラグインの仮想コントローラー)で選ぶキャラクター。2P だけ
        self._can_pick_character = False
        self.character_box = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.character_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QtWidgets.QLabel("キャラ:"))
        self.character_combo = QtWidgets.QComboBox()
        self.character_combo.setToolTip("この思考エンジンの時に「キャラ選択」で選ぶキャラクターです(思考エンジンごとに覚えます)")
        self.character_combo.addItem("決めない", None)
        for r in range(character_select.ROWS):
            for c in range(character_select.COLS):
                self.character_combo.addItem(character_select.character_label((r, c)), (r, c))
        self.character_combo.activated.connect(self._save_character)  # 人が選んだ時だけ
        row.addWidget(self.character_combo)
        self.character_box.hide()
        engine_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(engine_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.engine_combo, 1)
        row.addWidget(self.character_box)
        form.addRow("思考エンジン:", engine_row)
        # 支援なしにした対戦のサイドで遊ぶゲーム。異種戦で相手を支援しない時に、支援する側が相手の種類を知るためのもの
        self.played_combo = QtWidgets.QComboBox()
        self.played_combo.setToolTip(
            "支援しないこのサイドで遊ぶゲームです。ぷよ対テトリスのような異種戦で、相手のサイドの支援が\n"
            "このサイドをぷよとして読まないように使います。「分からない」なら、相手と同じゲームとみなします"
        )
        self.played_combo.currentIndexChanged.connect(self._emit)
        form.addRow(PLAYED_LABEL, self.played_combo)
        self._form = form
        self._layout.addLayout(form)
        # 異種戦(相手のサイドが別のゲーム種別)の時の説明(uedock/assist.py の mixed_note)。異種戦でなければ隠す
        self.mixed_label = QtWidgets.QLabel()
        self.mixed_label.setWordWrap(True)
        self.mixed_label.hide()
        self._layout.addWidget(self.mixed_label)
        self._layout.addStretch(1)

    def add_widget(self, widget: QtWidgets.QWidget) -> None:
        """枠の下(ゲームモードの設定項目の後)に項目を足す(プラグインの拡張が使う)。"""
        self._layout.insertWidget(self._layout.count() - 1, widget)

    def set_mixed_note(self, text: str) -> None:
        """異種戦の説明を出す(空なら隠す)。"""
        self.mixed_label.setText(text)
        self.mixed_label.setVisible(bool(text))

    def _emit(self) -> None:
        if not self._loading:
            self.changed.emit()

    def _tell_engine(self) -> None:
        """ゲームモードの設定項目に、今の思考エンジンを伝える(エンジンによって使えない項目を暗転させる用)。"""
        if self._panel is not None and hasattr(self._panel, "set_engine"):
            self._panel.set_engine(self.engine())

    def _load_character(self) -> None:
        """今の思考エンジンで使うキャラクターを出す(2P で、仮想コントローラーが使える時だけ見せる)。"""
        self.character_box.setVisible(self._can_pick_character and bool(self.engine()))
        cell = character_select.character_for(self.game(), self.engine())
        index = next((i for i in range(1, self.character_combo.count()) if tuple(self.character_combo.itemData(i)) == cell), 0)
        self.character_combo.setCurrentIndex(index)

    def _save_character(self) -> None:
        cell = self.character_combo.currentData()
        character_select.save_character(self.game(), self.engine(), None if cell is None else tuple(cell))

    def game(self) -> str:
        return self.game_combo.currentData() or NO_GAME

    def engine(self) -> str:
        return self.engine_combo.currentData() or ""

    def played(self) -> str:
        """支援なしのサイドで遊ぶゲーム(分からない・支援するサイドは NO_GAME)。"""
        if self.game() != NO_GAME or self.side not in LAYOUT_SIDES[LAYOUT_VERSUS]:
            return NO_GAME
        return self.played_combo.currentData() or NO_GAME

    def load(self, modes: dict[str, GameMode], selection: SideSelection, registry: Registry, plugins: PluginManager,
             window: GameWindow | None = None) -> None:
        """選択を画面に出す。ゲーム種別に合うエンジンだけを一覧に並べる。

        window は検出したゲームのウィンドウ。そのウィンドウでは使えないゲーム種別は、暗くして選べなくする
        (選んであったものは選んだまま残し、印を付ける。支援モードは理由を出して始めない)。
        """
        self._loading = True
        try:
            self.game_combo.clear()
            self.game_combo.addItem(NO_GAME_LABEL, NO_GAME)
            for mode in modes.values():
                reason = mode.unavailable_reason(window)
                if reason is None:
                    self.game_combo.addItem(mode.name, mode.id)
                    continue
                self.game_combo.addItem(mode.name + UNAVAILABLE_SUFFIX, mode.id)
                index = self.game_combo.count() - 1
                item = self.game_combo.model().item(index)
                item.setEnabled(False)
                self.game_combo.setItemData(index, i18n.tr(reason), QtCore.Qt.ItemDataRole.ToolTipRole)
            game = selection.game(self.side)
            self.game_combo.setCurrentIndex(max(0, self.game_combo.findData(game)))
            mode = modes.get(self.game())
            self.engine_combo.clear()
            if mode is not None:
                for name, spec in available_engines(mode, registry, plugins).items():
                    self.engine_combo.addItem(name if spec.exists() else name + MISSING_SUFFIX, name)
                wanted = selection.engine_name(self.side, mode)
                index = self.engine_combo.findData(wanted)
                self.engine_combo.setCurrentIndex(index if index >= 0 else max(0, self.engine_combo.findData(mode.default_engine())))
            self.engine_combo.setEnabled(mode is not None)
            self._can_pick_character = (self.side == character_select.SIDE
                                        and plugins.has_feature(FEATURE_VIRTUAL_CONTROLLER))
            self._load_character()
            self._load_played(modes, selection, window)
            self._set_panel(mode)
        finally:
            self._loading = False

    def _load_played(self, modes: dict[str, GameMode], selection: SideSelection, window: GameWindow | None) -> None:
        """「このサイドのゲーム」を出す。対戦のサイドを支援なしにした時だけ見せる。"""
        self.played_combo.clear()
        self.played_combo.addItem(PLAYED_UNKNOWN_LABEL, NO_GAME)
        for mode in modes.values():
            self.played_combo.addItem(mode.name, mode.id)
            if mode.unavailable_reason(window) is not None:  # 例: ぷよぷよeスポーツのテトリス
                self.played_combo.model().item(self.played_combo.count() - 1).setEnabled(False)
        self.played_combo.setCurrentIndex(max(0, self.played_combo.findData(selection.played.get(self.side, NO_GAME))))
        shown = self.side in LAYOUT_SIDES[LAYOUT_VERSUS] and self.game() == NO_GAME
        self._form.setRowVisible(self.played_combo, shown)

    def _set_panel(self, mode: GameMode | None) -> None:
        """ゲームモードの設定項目(定跡・開幕テンプレなど)を入れ替える。"""
        if self._panel is not None:
            self._layout.removeWidget(self._panel)
            self._panel.deleteLater()
            self._panel = None
        if mode is not None and mode.side_panel is not None:
            self._panel = mode.side_panel(self.side, self)
            self._layout.insertWidget(1, self._panel)
            self._tell_engine()


# 起動した時のメイン画面の大きさ
INITIAL_SIZE = (1280, 720)


class MainWindow(QtWidgets.QWidget):
    def __init__(self, plugins: PluginManager | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(*INITIAL_SIZE)
        self.plugins = PluginManager.load() if plugins is None else plugins
        set_current(self.plugins)
        # 表示の言語(言語プラグイン)。画面を作る前に決める(作る時の文言から訳して出す)
        i18n.install()
        self._apply_language(i18n.load_choice())
        self.registry = Registry.load()
        self.selection = SideSelection.load()
        self.modes: dict[str, GameMode] = all_modes(self.plugins)
        self._add_bundled_engines()
        self.sessions: list[AssistSession] = []
        # 検出したゲームのウィンドウ(ゲーム種別の一覧で、使えないものを選べなくする用)
        self.game_window: GameWindow | None = None
        self._simulators: list[QtWidgets.QWidget] = []  # 開いたシミュレーター(閉じるまで参照を持つ)
        self._restarting = False  # 起動し直している途中(新しいものを2つ起動しない)
        # プラグインの拡張(uedock/extension.py)。{プラグインの ID: 拡張}。呼ぶのは有効なプラグインの分だけ
        self.extensions = self.plugins.make_extensions()
        self._locked_widgets: list[QtWidgets.QWidget] = []  # 支援モードの間は触れなくする項目(拡張が足したもの)

        outer = QtWidgets.QVBoxLayout(self)

        # 対戦モード(1P・2P)・一人用モード。その後ろに、シミュレーターのタブが並ぶ(_sync_simulator_tabs)
        self.tabs = QtWidgets.QTabWidget()
        # タブを押しても、シミュレーターのキー操作(矢印キーなど)を奪わない。Ctrl+Tab での切り替えはできる
        self.tabs.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.tabs.tabBar().setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._simulator_tabs: dict[str, tuple[SimulatorEntry, QtWidgets.QWidget]] = {}  # 名前 → (登録, タブの中身を入れる枠)
        self._embedded: dict[str, QtWidgets.QWidget] = {}  # 名前 → 開いたシミュレーター(別のタブに移った後も使い回す)
        self.side_boxes: dict[str, SideBox] = {}
        self._layouts = (LAYOUT_VERSUS, LAYOUT_SOLO)
        for layout_id, title in ((LAYOUT_VERSUS, "対戦モード"), (LAYOUT_SOLO, "一人用モード")):
            page = QtWidgets.QWidget()
            panels = QtWidgets.QHBoxLayout(page)
            for side in LAYOUT_SIDES[layout_id]:
                box = SideBox(side)
                box.changed.connect(lambda s=side: self._on_side_changed(s))
                self.side_boxes[side] = box
                panels.addWidget(box, 1)
            self.tabs.addTab(page, title)
        self.tabs.setCurrentIndex(self._layouts.index(self.selection.layout))
        self.tabs.currentChanged.connect(self._on_tab_changed)
        outer.addWidget(self.tabs, 1)

        # タブの下の部分(支援モードの開始・設定)。シミュレーターのタブでは隠して、盤面を広く出す
        self.bottom_panel = QtWidgets.QWidget()
        root = QtWidgets.QVBoxLayout(self.bottom_panel)
        root.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.bottom_panel)

        # ログの出力は、ログ出力プラグインが有効な時だけ出す
        self.debug_log_switch = ToggleSwitch("認識結果と提案をログに出力する(debug_logs/)")
        root.addWidget(self.debug_log_switch)

        # 録画は、録画プラグインが有効な時だけ出す(振り返り用。支援モードの間だけ録る)
        self.recorder = AssistRecorder(lambda: find_game_window(), parent=self)
        self.recording_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.recording_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.recording_switch = ToggleSwitch("支援モードの間、ゲームの画面を録画する(recordings/)")
        self.recording_switch.setToolTip("情報パネル・ガイドなどの表示も重ねて、mp4 で保存します(振り返り用。音は入りません)")
        self.recording_switch.setChecked(load_recording())
        self.recording_switch.toggled.connect(save_recording)
        row.addWidget(self.recording_switch)
        self.recording_settings_btn = QtWidgets.QPushButton("録画の設定…")
        self.recording_settings_btn.setToolTip("1秒あたりの枚数・大きさ・画質を選びます")
        self.recording_settings_btn.clicked.connect(self._edit_recording_settings)
        row.addWidget(self.recording_settings_btn)
        self.recording_folder_btn = QtWidgets.QPushButton("録画のフォルダを開く")
        self.recording_folder_btn.clicked.connect(self._open_recording_folder)
        row.addWidget(self.recording_folder_btn)
        self.recording_status = QtWidgets.QLabel()
        self.recording_status.setWordWrap(True)
        row.addWidget(self.recording_status, 1)
        root.addWidget(self.recording_row)

        # OBS 出力は、OBS 出力プラグインが有効な時だけ出す。
        # 設定はオン・オフだけ。OBS 側の手順は「OBS の設定のしかた…」にまとめた
        self.obs = ObsOutput(lambda: find_game_window(), parent=self)
        self.obs_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.obs_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.obs_switch = ToggleSwitch("OBS に表示を出す(配信・録画用)")
        self.obs_switch.setToolTip("ドット・情報パネルなどの表示を、OBS の「ブラウザ」ソースに出します。\n"
                                   "Universal Engine Dock の表示は自分の画面の読み取りに写らないようにしているので、OBS の画面の取り込みには写りません")
        self.obs_switch.setChecked(self.obs.enabled)
        self.obs_switch.toggled.connect(self._on_obs_toggled)
        row.addWidget(self.obs_switch)
        self.obs_help_btn = QtWidgets.QPushButton("OBS の設定のしかた…")
        self.obs_help_btn.clicked.connect(self._open_obs_guide)
        row.addWidget(self.obs_help_btn)
        self.obs_status = QtWidgets.QLabel()
        self.obs_status.setWordWrap(True)
        row.addWidget(self.obs_status, 1)
        self.obs.changed.connect(self._refresh_obs_status)
        root.addWidget(self.obs_row)

        self.assist_btn = QtWidgets.QPushButton("支援モード開始")
        self.assist_btn.clicked.connect(self._on_assist_clicked)
        root.addWidget(self.assist_btn)

        # ゲームのウィンドウ(検出・大きさ・キャリブレーション)と表示の言語。よく触るタブを一番上に置くため、下にまとめる
        row = QtWidgets.QHBoxLayout()
        self.status_label = QtWidgets.QLabel()
        row.addWidget(self.status_label, 1)
        self.detect_btn = QtWidgets.QPushButton("ゲームのウィンドウを検出")
        self.detect_btn.setToolTip("Steam 版のゲームのウィンドウを探します。見つからなければ一覧から選べます(選んだものは覚えます)")
        self.detect_btn.clicked.connect(self._on_detect_clicked)
        row.addWidget(self.detect_btn)
        root.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("ゲームのウィンドウの大きさ:"))
        self.window_size_combo = QtWidgets.QComboBox()
        for width, height in CLIENT_SIZE_PRESETS:
            self.window_size_combo.addItem(f"{width}×{height}")
        self.window_size_combo.setCurrentIndex(max(0, self.window_size_combo.findText(load_window_size())))
        self.window_size_combo.currentTextChanged.connect(save_window_size)
        row.addWidget(self.window_size_combo)
        self.resize_window_btn = QtWidgets.QPushButton("この大きさに合わせる")
        self.resize_window_btn.setToolTip("ゲームの描画領域(タイトルバー・枠を除く)をこの大きさ(画面の物理ピクセル)にします")
        self.resize_window_btn.clicked.connect(self._on_resize_window_clicked)
        row.addWidget(self.resize_window_btn)

        # 手動キャリブレーション(キャプチャボード対応)。ボタンは1つで、押すとゲームを選ぶメニューが開く
        # (決める位置と保存先がゲームごとに違うため)。メニューには用意のあるゲームモードだけを出す
        self.calibrate_btn = QtWidgets.QPushButton("キャリブレーション(キャプチャボード対応)")
        self.calibrate_btn.setToolTip("ゲームを選び、画面の案内に沿って盤面などの位置を決めます")
        self.calibrate_menu = QtWidgets.QMenu(self.calibrate_btn)
        self.calibrate_btn.setMenu(self.calibrate_menu)
        row.addWidget(self.calibrate_btn)
        row.addStretch(1)
        # 表示の言語は、言語プラグインが有効な時だけ出す
        self.language_label = QtWidgets.QLabel("表示の言語 (Language):")
        self.language_label.setToolTip("画面の文言と、ゲームの上の表示(情報パネルなど)の言語を切り替えます。ログ・設定ファイルは日本語のままです")
        row.addWidget(self.language_label)
        self.language_combo = QtWidgets.QComboBox()
        self.language_combo.currentIndexChanged.connect(self._on_language_chosen)
        row.addWidget(self.language_combo)
        root.addLayout(row)

        # 別の窓で開くシミュレーター(プラグインのゲームモードが登録したもの)。標準のものはタブに出す
        self.simulator_row = QtWidgets.QWidget()
        self._simulator_layout = QtWidgets.QHBoxLayout(self.simulator_row)
        self._simulator_layout.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.simulator_row)

        row = QtWidgets.QHBoxLayout()
        self.engine_btn = QtWidgets.QPushButton("エンジンの登録…")
        self.engine_btn.clicked.connect(self._open_engines)
        row.addWidget(self.engine_btn)
        self.plugin_btn = QtWidgets.QPushButton("プラグイン…")
        self.plugin_btn.clicked.connect(self._open_plugins)
        row.addWidget(self.plugin_btn)
        self.game_keys_btn = QtWidgets.QPushButton("ゲームのキー設定…")
        self.game_keys_btn.setToolTip("プラグインがゲームへ操作を送る時に押すキー・ボタンを、ゲーム側のキー設定に合わせます")
        self.game_keys_btn.clicked.connect(self._open_game_keys)
        row.addWidget(self.game_keys_btn)
        row.addStretch(1)
        self._tool_layout = row  # プラグインの拡張が足すボタンの置き場(add_tool_widget)
        bottom = QtWidgets.QHBoxLayout()
        bottom.addLayout(row, 1)
        # 新しい版の知らせ。見つかった時だけ出す
        self.update_btn = QtWidgets.QPushButton()
        self.update_btn.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(RELEASES_URL + "/latest")))
        self.update_btn.hide()
        bottom.addWidget(self.update_btn)
        self.update_checker = UpdateChecker(self)
        self.update_checker.found.connect(self._show_update)
        self.about_btn = QtWidgets.QPushButton("バージョン情報…")
        self.about_btn.setToolTip("使っている版の番号と、GitHub のページを出します")
        self.about_btn.clicked.connect(self._open_about)
        bottom.addWidget(self.about_btn)
        root.addLayout(bottom)

        self._poll = QtCore.QTimer(self)
        self._poll.setInterval(SESSION_POLL_MS)
        self._poll.timeout.connect(self._check_sessions)

        for ext in self.extensions.values():
            ext.install(self)
        self._rebuild_mode_buttons()
        # 先にゲームのウィンドウを探す(見つかったゲームで使えないゲーム種別を、選べなくして並べる)
        self.game_window = find_game_window()
        self._refresh_sides()
        self._refresh_window_status()

    # ---- プラグインの拡張が使う窓口 ----

    def add_side_widget(self, side: str, widget: QtWidgets.QWidget) -> None:
        """サイドの枠に項目を足す。支援モードの間は触れなくする。"""
        self.side_boxes[side].add_widget(widget)

    def add_tool_widget(self, widget: QtWidgets.QWidget) -> None:
        """下の行(エンジンの登録・プラグインのボタンの並び)に項目を足す。支援モードの間は触れなくする。"""
        self._tool_layout.insertWidget(self._tool_layout.count() - 1, widget)
        self._locked_widgets.append(widget)

    def engines_changed(self) -> None:
        """プラグインの思考エンジン(Plugin.engines)が増減した時に呼ぶ。サイドの思考エンジンの一覧を出し直す(選択は残る)。"""
        self._refresh_sides()

    def active_extensions(self) -> list:
        """有効なプラグインの拡張。"""
        enabled = {p.id for p in self.plugins.enabled}
        return [ext for plugin_id, ext in self.extensions.items() if plugin_id in enabled]

    # ---- ゲームモードの一覧に合わせて作り直す部分 ----

    @staticmethod
    def _clear(layout: QtWidgets.QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _rebuild_mode_buttons(self) -> None:
        """キャリブレーションのメニューとシミュレーターのタブ・ボタンを、今のゲームモードの一覧から作り直す。"""
        self.calibrate_menu.clear()
        self.calibrate_actions: dict[str, QtGui.QAction] = {}
        for mode in self.modes.values():
            if mode.calibrate is None:
                continue
            action = QtGui.QAction(mode.name, self.calibrate_menu)  # addAction(文字) だと表示の言語に訳されない
            action.triggered.connect(lambda _checked=False, m=mode: m.calibrate(self.selection.layout, self))
            self.calibrate_actions[mode.id] = action
            self.calibrate_menu.addAction(action)
        self.calibrate_btn.setVisible(bool(self.calibrate_actions))

        self._sync_simulator_tabs()
        self._clear(self._simulator_layout)
        self.simulator_buttons: list[QtWidgets.QPushButton] = []
        for mode in self.modes.values():
            for entry in mode.simulators:
                if entry.embedded:
                    continue
                btn = QtWidgets.QPushButton(entry.label)
                btn.clicked.connect(lambda _checked=False, e=entry: self._open_simulator(e))
                self.simulator_buttons.append(btn)
                self._simulator_layout.addWidget(btn)
        self._simulator_layout.addStretch(1)
        self.simulator_row.setVisible(bool(self.simulator_buttons))
        self.debug_log_switch.setVisible(self.plugins.has_feature(FEATURE_DEBUG_LOG))
        self.recording_row.setVisible(self.plugins.has_feature(FEATURE_RECORDING))
        obs_allowed = self.plugins.has_feature(FEATURE_OBS_OVERLAY)
        self.obs_row.setVisible(obs_allowed)
        self.obs.set_allowed(obs_allowed)
        self._refresh_obs_status()
        self._refresh_languages()
        enabled = {p.id for p in self.plugins.enabled}
        for plugin_id, ext in self.extensions.items():
            ext.refresh(self, plugin_id in enabled)
        # 仮想コントローラーのプラグインを無効にしたら、つないだコントローラーを外す
        virtual_controller.hub().sync()

    # ---- 表示の言語 ----

    def _apply_language(self, key: str) -> None:
        """表示の言語を key にする。有効な言語プラグインに無いキーなら日本語。"""
        lang = self.plugins.languages().get(key)
        if lang is None:
            i18n.set_language(i18n.JA)
        else:
            i18n.set_language(key, lang.catalog, lang.word_break)

    def _refresh_languages(self) -> None:
        """言語の一覧を、有効な言語プラグインから作り直す。言語プラグインが無ければ隠し、日本語に戻す。"""
        languages = self.plugins.languages()
        if i18n.language() != i18n.JA and i18n.language() not in languages:
            self._apply_language(i18n.JA)
            i18n.retranslate_all()
        self.language_combo.blockSignals(True)
        self.language_combo.clear()
        self.language_combo.addItem(i18n.Raw("日本語"), i18n.JA)  # 言語の名前は、どの言語でもその言語の書き方で出す
        for key, lang in languages.items():
            self.language_combo.addItem(i18n.Raw(lang.label), key)
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(i18n.language())))
        self.language_combo.blockSignals(False)
        self.language_label.setVisible(bool(languages))
        self.language_combo.setVisible(bool(languages))

    def _on_language_chosen(self, index: int) -> None:
        key = self.language_combo.itemData(index) or i18n.JA
        if key == i18n.language():
            return
        self._apply_language(key)
        i18n.save_choice(key)
        i18n.retranslate_all()
        self._refresh_window_status()
        self._refresh_obs_status()

    def _refresh_sides(self) -> None:
        for box in self.side_boxes.values():
            box.load(self.modes, self.selection, self.registry, self.plugins, self.game_window)
        self._refresh_mixed_notes()

    def _refresh_mixed_notes(self) -> None:
        """サイドの枠に、異種戦の説明を出し直す(どちらかのサイドのゲーム種別・エンジン・画面の配置が変わった時)。"""
        for side, box in self.side_boxes.items():
            box.set_mixed_note(mixed_note(self.selection, side, self.modes, self.registry, self.plugins))

    def _open_simulator(self, entry) -> None:  # noqa: ANN001
        """シミュレーターを別の窓で開く。"""
        window = entry.open(self)
        self._simulators = self._open_simulators()
        self._simulators.append(window)
        window.show()

    def _sync_simulator_tabs(self) -> None:
        """シミュレーターのタブを、今のゲームモードの一覧に合わせる。続けて使えるものは、開いた画面ごと残す。"""
        entries = {e.label: e for mode in self.modes.values() for e in mode.simulators if e.embedded}
        for label, (entry, holder) in list(self._simulator_tabs.items()):
            if entries.get(label) == entry:
                continue
            if self.tabs.currentWidget() is holder:
                self.show_home()
            page = self._embedded.pop(label, None)
            if page is not None:
                page.close()  # 思考エンジンを止める
            self.tabs.removeTab(self.tabs.indexOf(holder))
            holder.deleteLater()
            del self._simulator_tabs[label]
        for label, entry in entries.items():
            if label in self._simulator_tabs:
                continue
            holder = QtWidgets.QWidget()
            QtWidgets.QVBoxLayout(holder).setContentsMargins(0, 0, 0, 0)
            self._fit_holder(holder, False)
            self._simulator_tabs[label] = (entry, holder)
            self.tabs.addTab(holder, label)

    @staticmethod
    def _fit_holder(holder: QtWidgets.QWidget, shown: bool) -> None:
        """見えていないシミュレーターの大きさを、窓の最小の大きさに数えない(下の部分と合わせて窓が伸びるため)。"""
        policy = QtWidgets.QSizePolicy.Policy.Preferred if shown else QtWidgets.QSizePolicy.Policy.Ignored
        holder.setSizePolicy(policy, policy)

    def in_simulator(self) -> bool:
        """シミュレーターのタブを開いているか。"""
        return self.tabs.currentIndex() >= len(self._layouts)

    def _on_tab_changed(self, index: int) -> None:
        current = self.tabs.widget(index)
        for _entry, holder in self._simulator_tabs.values():
            self._fit_holder(holder, holder is current)
        # 下の部分を出す前に、覚えているタブの最小の大きさを捨てる。残っていると、戻った時に
        # シミュレーターの高さと下の部分の高さを足した大きさまで窓が伸びる
        self.tabs.updateGeometry()
        self.bottom_panel.setVisible(not self.in_simulator())
        if not self.in_simulator():
            self._on_layout_changed(index)
            return
        label, entry = next((k, e) for k, (e, holder) in self._simulator_tabs.items() if holder is current)
        page = self._embedded.get(label)
        if page is None:  # 思考エンジンが動き出すので、初めて開いた時に作る
            page = self._embedded[label] = entry.open(self)
            margins = page.layout().contentsMargins()  # タブの枠の余白と重なる分、上下を詰める(窓を縦に伸ばさない)
            page.layout().setContentsMargins(margins.left(), 0, margins.right(), 0)
            current.layout().addWidget(page)
            current.setFocusProxy(page)
        page.show()  # 窓を閉じた時に隠れている
        page.setFocus()

    def show_home(self) -> None:
        """シミュレーターのタブから、最後に選んだ画面の配置(対戦・一人用)のタブに戻る。"""
        if self.in_simulator():
            self.tabs.setCurrentIndex(self._layouts.index(self.selection.layout))

    def _open_simulators(self) -> list[QtWidgets.QWidget]:
        """開いているシミュレーター。閉じると消えるもの(WA_DeleteOnClose)は、Qt 側が消えた後に触ると落ちるので除く。"""
        import shiboken6

        return [w for w in self._simulators if shiboken6.isValid(w) and w.isVisible()]

    # ---- サイドの選択 ----

    def _on_side_changed(self, side: str) -> None:
        box = self.side_boxes[side]
        game_changed = box.game() != self.selection.game(side)
        self.selection.set_game(side, box.game())
        if not game_changed and box.game() != NO_GAME and box.engine():
            self.selection.set_engine(side, box.game(), box.engine())
        if not game_changed and box.game() == NO_GAME:
            self.selection.set_played(side, box.played())
        self.selection.save()
        if game_changed:  # ゲーム種別に合うエンジンと設定項目に入れ替える
            box.load(self.modes, self.selection, self.registry, self.plugins, self.game_window)
        self._refresh_mixed_notes()

    def _on_layout_changed(self, index: int) -> None:
        self.selection.layout = self._layouts[index]
        self.selection.save()
        self._refresh_mixed_notes()

    # ---- ゲームのウィンドウ ----

    def _refresh_window_status(self) -> None:
        window = find_game_window()
        # 見つかったゲームが変わった時(ぷよぷよテトリス2 ⇔ ぷよぷよeスポーツ)は、使えるゲーム種別を出し直す
        if self._unavailable_modes(window) != self._unavailable_modes(self.game_window):
            self.game_window = window
            self._refresh_sides()
        self.game_window = window
        if window is not None:
            title = window.title if len(window.title) <= TITLE_LENGTH else window.title[: TITLE_LENGTH - 1] + "…"
            self.status_label.setToolTip(i18n.Raw(window.title if title != window.title else ""))  # 省いた時は、全体を重ねて見られる
            self.status_label.setText(f"ゲームのウィンドウ: {title}({window.width}×{window.height})")
        else:
            self.status_label.setToolTip("")
            self.status_label.setText("ゲームのウィンドウが見つかりません(ゲームを起動して「ゲームのウィンドウを検出」)")

    def _unavailable_modes(self, window: GameWindow | None) -> set[str]:
        """そのウィンドウでは使えないゲームモードの ID。"""
        return {mode.id for mode in self.modes.values() if mode.unavailable_reason(window) is not None}

    def _on_detect_clicked(self) -> None:
        """ゲームのウィンドウを探す。見つからなければ表示中のウィンドウから選んでもらい、次から探せるよう覚える。"""
        if find_game_window() is None:
            entries = list_windows()
            if not entries:
                QtWidgets.QMessageBox.warning(self, "エラー", "表示中のウィンドウが見つかりません")
                return
            dialog = WindowPickDialog(entries, self)
            if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted or dialog.selected() is None:
                return
            save_saved_window(dialog.selected())
        self._refresh_window_status()

    def _on_resize_window_clicked(self) -> None:
        """ゲームのウィンドウの描画領域を選んだ大きさにする。"""
        window = find_game_window()
        if window is None:
            QtWidgets.QMessageBox.warning(
                self, "エラー", "ゲームのウィンドウが見つかりません。先に「ゲームのウィンドウを検出」を押してください。"
            )
            return
        size = CLIENT_SIZE_PRESETS[max(0, self.window_size_combo.currentIndex())]
        got = resize_client(window.hwnd, size)
        self._refresh_window_status()
        if got is None:
            QtWidgets.QMessageBox.warning(
                self, "エラー", "ウィンドウの大きさを変えられませんでした(全画面表示か、ゲームが管理者として動いている可能性があります)。"
            )
        elif tuple(got) != tuple(size):
            QtWidgets.QMessageBox.information(
                self, "ウィンドウの大きさ",
                f"{size[0]}×{size[1]} にできず、{got[0]}×{got[1]} になりました(画面に収まらないか、ゲームが大きさを決めています)。",
            )

    # ---- 支援モード ----

    def assist_running(self) -> bool:
        return bool(self.sessions)

    def _on_assist_clicked(self) -> None:
        if self.assist_running():
            self.stop_assist()
        else:
            self.start_assist()

    def start_assist(self) -> bool:
        """今の選択で支援モードを始める。始められなければ理由を出して False。"""
        self._refresh_window_status()
        debug_log = self.plugins.has_feature(FEATURE_DEBUG_LOG) and self.debug_log_switch.isChecked()
        extensions = self.active_extensions()
        requests, error = build_requests(
            self.selection, self.modes, self.registry, self.plugins, find_game_window(), debug_log, tuple(extensions)
        )
        for ext in extensions:
            if error is not None:
                break
            error = ext.prepare(self, requests)
        if error is not None:
            QtWidgets.QMessageBox.warning(self, "支援モードを始められません", error)
            return False
        # 1. 思考エンジンの起動(メイン画面は見えたまま、起動中と出す)
        self.status_label.setText("思考エンジンを起動しています(思考時間の計測で数十秒かかることがあります)…")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        QtWidgets.QApplication.processEvents()
        try:
            for mode, request in requests:
                self.sessions.append(mode.start_assist(request))
        except Exception as exc:  # noqa: BLE001  1つのゲームモードの失敗で、始めた分を残さない
            QtWidgets.QApplication.restoreOverrideCursor()
            self.stop_assist()
            self._refresh_window_status()
            QtWidgets.QMessageBox.warning(self, "支援モードを始められません", str(exc) or type(exc).__name__)
            return False
        QtWidgets.QApplication.restoreOverrideCursor()
        self._refresh_window_status()
        # 2. メイン画面を隠してから観測を始める(ゲームに重なったままだと盤面の位置合わせに写り込む)
        self.hide()
        QtWidgets.QApplication.processEvents()
        try:
            for session in self.sessions:
                session.begin()
        except Exception as exc:  # noqa: BLE001
            self.stop_assist()
            QtWidgets.QMessageBox.warning(self, "支援モードを始められません", str(exc) or type(exc).__name__)
            return False
        self._start_recording()
        self._set_running(True)
        for ext in extensions:
            ext.started(self, list(self.sessions))
        return True

    def stop_assist(self, show: bool = True) -> None:
        for ext in self.active_extensions():
            try:
                ext.stopped(self)
            except Exception:  # noqa: BLE001  拡張の不具合で支援モードを止められなくならないように
                pass
        sessions, self.sessions = self.sessions, []
        self._stop_recording()  # 表示が消える前に止める(最後まで表示ごと残す)
        for session in sessions:
            try:
                session.stop()
            except Exception:  # noqa: BLE001  1つが止められなくても残りを止める
                pass
        self._set_running(False)
        if show:
            self.show()  # 支援モードの間は隠している

    def _check_sessions(self) -> None:
        """支援モードが自分で止まっていたら(ゲームのウィンドウが動いた等)、残りも止めて画面を戻す。"""
        if self.sessions and not all(s.is_running() for s in self.sessions):
            self.stop_assist()

    def _set_running(self, running: bool) -> None:
        self.assist_btn.setText("支援モード終了" if running else "支援モード開始")
        # 動いている間は、選択と登録を変えさせない(始めた時の設定とずれる)
        for widget in (self.tabs, self.engine_btn, self.plugin_btn, self.game_keys_btn, self.calibrate_btn, *self._locked_widgets):
            widget.setEnabled(not running)
        if running:
            self._poll.start()
        else:
            self._poll.stop()

    # ---- 録画 ----

    def recording_wanted(self) -> bool:
        return self.plugins.has_feature(FEATURE_RECORDING) and self.recording_switch.isChecked()

    def _start_recording(self) -> None:
        """支援モードを始めた時に録り始める。始められなくても支援モードは続ける(理由は画面に戻った時に出す)。"""
        if not self.recording_wanted():
            return
        error = self.recorder.start()
        self.recording_status.setText(
            f"録画できませんでした: {error}" if error else f"録画しています…({self.recorder.settings.label()})"
        )

    def _stop_recording(self) -> None:
        if not self.recorder.recording:
            return
        thread = self.recorder.thread
        path = self.recorder.stop()
        error = thread.error if thread is not None else ""
        if error:
            self.recording_status.setText(f"録画が途中で止まりました: {error}")
        elif path is not None:
            fps = thread.grabs_per_second() if thread is not None else 0.0
            self.recording_status.setText(
                f"録画を保存しました: {path.name}(1秒あたり約{fps:.0f}枚。設定は {self.recorder.settings.fps}fps)"
            )
        else:
            self.recording_status.setText("録画を保存できませんでした")

    def _edit_recording_settings(self) -> None:
        dialog = RecordingSettingsDialog(load_recording_settings(), recording=self.recorder.recording, parent=self)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            settings = dialog.settings()
            save_recording_settings(settings)
            if not self.recorder.recording:
                self.recording_status.setText(f"録画の設定: {settings.label()}")

    def _open_recording_folder(self) -> None:
        RECORD_DIR.mkdir(parents=True, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(RECORD_DIR)))

    # ---- OBS 出力 ----

    def _on_obs_toggled(self, on: bool) -> None:
        self.obs.set_enabled(on)
        self._refresh_obs_status()
        if on and self.obs.server is not None and not self.obs.connected():
            self._open_obs_guide()  # 初めての人が手順を探さなくてよいように、オンにした時に手順を出す

    def _open_obs_guide(self) -> None:
        ObsGuideDialog(self.obs, self).exec()

    def _refresh_obs_status(self) -> None:
        self.obs_status.setText(self.obs.status_text())

    # ---- 登録・プラグイン ----

    def _add_bundled_engines(self) -> None:
        """同梱のエンジンを登録へ入れる(初めて起動した時と、同梱のエンジンを持つプラグインを有効にした時)。"""
        added = self.registry.add_bundled(self.modes.values())
        fixed = self.registry.fix_missing_weights(self.modes.values())
        if added or fixed:
            try:
                self.registry.save()
            except OSError:
                pass  # 書けない場所に置かれていても、同梱のエンジンは登録に入れる前と同じように選べる

    def _reserved_engine_names(self) -> dict[str, set[str]]:
        """登録に使えない名前(プラグインのエンジンと、登録へまだ入れていない同梱のエンジン)。"""
        return {
            mode.id: {e.name for e in mode.builtin_engines if not self.registry.has_added(mode.id, e.name)}
            | {e.name for e in self.plugins.engines(mode.id)}
            for mode in self.modes.values()
        }

    def _open_engines(self) -> None:
        dialog = EngineRegistryDialog(self.registry, self.modes, self._reserved_engine_names(), self)
        for ext in self.active_extensions():
            ext.engine_dialog(self, dialog)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.registry.engines = dialog.engines
            self.registry.bundled = list(dict.fromkeys(self.registry.bundled + sorted(dialog.restored)))
            self.registry.save()
            self._refresh_sides()

    def _open_about(self) -> None:
        AboutDialog(self).exec()
        if not load_update_check():
            self.update_btn.hide()

    def _show_update(self, version: str) -> None:
        self.update_btn.setText(f"新しい版 v{version} があります")
        self.update_btn.setToolTip(f"使っている版は v{VERSION} です。押すと、GitHub のリリースのページをブラウザで開きます")
        dark = self.palette().color(QtGui.QPalette.ColorRole.Window).lightness() < 128
        self.update_btn.setStyleSheet(f"font-weight: bold; color: {UPDATE_COLOR_DARK if dark else UPDATE_COLOR_LIGHT};")
        self.update_btn.show()

    def _open_game_keys(self) -> None:
        GameKeysDialog(self).exec()

    def _open_plugins(self) -> None:
        dialog = PluginDialog(self.plugins, self)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            save_disabled(dialog.disabled)
            if dialog.extra_dirs_changed():
                save_extra_dirs(dialog.extra_dirs)  # 読み込むのは起動し直した時
            self.plugins.disabled = set(dialog.disabled)
            self.modes = all_modes(self.plugins)  # プラグインのゲームモード・エンジンが増減する
            self._add_bundled_engines()
            self._rebuild_mode_buttons()
            self._refresh_sides()
            if dialog.restart_requested:
                # 「プラグイン」画面を閉じ終えてから、いつもの画面の処理の中で起動し直す
                QtCore.QTimer.singleShot(0, self, self.restart)

    def restart(self) -> bool:
        """Universal Engine Dock を起動し直す(足した・書き換えたプラグインを読み込むため)。起動できなければ理由を出して False。

        新しいものを先に起動し、この画面を閉じる。新しいものは、こちらが終わるのを待ってから始まる。
        """
        from ..app import spawn_restart

        if self._restarting:
            return True  # 続けて呼ばれても、新しいものは1つだけ起動する
        self._restarting = True
        error = spawn_restart()
        if error is not None:
            self._restarting = False
            QtWidgets.QMessageBox.warning(self, "再起動", f"起動し直せませんでした: {error}")
            return False
        self.close()
        QtWidgets.QApplication.quit()
        return True

    def _confirm_close(self) -> bool:
        """シミュレーターを開いたまま閉じようとした時に、閉じてよいかを尋ねる。"""
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Icon.Question)
        box.setWindowTitle("終了の確認")
        box.setText("シミュレーターを開いています。Universal Engine Dock を終了しますか?")
        box.setInformativeText("今の盤面は残りません。")
        close_btn = box.addButton("終了する", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        stay_btn = box.addButton("続ける", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stay_btn)  # うっかり Enter を押しても閉じない
        box.setEscapeButton(stay_btn)
        box.exec()
        return box.clickedButton() is close_btn

    def closeEvent(self, event) -> None:  # noqa: ANN001, N802
        # Windows の終了・サインアウトの時は尋ねない(止めてしまうため)
        if self.in_simulator() and not QtWidgets.QApplication.instance().isSavingSession() and not self._confirm_close():
            event.ignore()
            self.tabs.currentWidget().setFocus()
            return
        self.stop_assist(show=False)
        self.obs.stop()
        for window in [*self._open_simulators(), *self._embedded.values()]:
            window.close()
        self.show_home()
        virtual_controller.hub().disconnect_all()  # 押したままのボタンを離して外す
        super().closeEvent(event)

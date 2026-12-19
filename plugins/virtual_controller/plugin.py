"""仮想コントローラーのプラグイン(標準): 仮想コントローラー(uedock/virtual_controller.py)の画面と、キーボードからの中継。

ゲームからはつながった Xbox 360 コントローラーに見える、仮想のコントローラーを使えるようにする。ゲームはキーボードを
1人にしか割り当てられないので、2人目をこのコントローラーで操作する。ViGEmBus ドライバーが要る(利用者が入れる)。

- メイン画面に「仮想コントローラー…」のボタンを足す。押すと、ドライバーの状態・つなぐ・試しに押す・中継の画面を開く
- 支援モード中は、上のバーに押す側(1P/2P)・十字キー・A・B・「その他」を足す。クリックしている間、仮想コントローラーのボタンを押す。
  「その他」は、ほかのボタンもあるパッドを開く(手元にコントローラーが無くても、メニューの移動・決定・START などを押せる)
  「キャラ選択」は、2P の思考エンジンに合わせたキャラクターと、ぷよぷよ・テトリスを、画面を見ながら選んで決定する(uedock/character_select.py)
- キーボードからの中継(uedock/key_relay.py)を、設定(config/virtual_controller.json)に合わせて動かす
- このプラグインを無効にすると、仮想コントローラーはほかのプラグインからも使えなくなり、つないだものは外れる
"""

from __future__ import annotations

import ctypes
import importlib.util
import sys
import threading
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtWidgets

from uedock import character_select, key_relay, virtual_controller as vc
from uedock.extension import Extension
from uedock.i18n import Catalog
from uedock.plugin_api import FEATURE_VIRTUAL_CONTROLLER, Plugin

TEST_OWNER = "manual_test"  # 試しに押す時の、送る権利の名前
PAD_OWNER = "click_pad"  # 上のバーとパッドから押す時の、送る権利の名前
DELAY_MS = 3000  # 「3秒後に押す」の待ち時間
TAP_MS = 150  # 3秒後に押す時の、押している長さ
REFRESH_MS = 500  # 画面の表示を直す間隔(中継はフックのスレッドで動くので、画面からは定期的に見る)

OWNER_TEXT = {key_relay.OWNER: "キーボードからの中継", TEST_OWNER: "試しに押す", PAD_OWNER: "クリックで押すパッド",
              character_select.OWNER: "キャラ選択"}

# パッドのボタンの並び: (ボタン名, 行, 列)。左に十字キー、右に A・B・X・Y(Xbox の並び)、上に LB・RB、真ん中に BACK・START
PAD_LAYOUT = [
    ("LB", 0, 0), ("RB", 0, 6),
    ("UP", 1, 1), ("BACK", 1, 3), ("START", 1, 4), ("Y", 1, 6),
    ("LEFT", 2, 0), ("RIGHT", 2, 2), ("X", 2, 5), ("B", 2, 7),
    ("DOWN", 3, 1), ("A", 3, 6),
]
PAD_LABEL = {"LEFT": "←", "RIGHT": "→", "UP": "↑", "DOWN": "↓"}  # パッドでは十字キーを矢印で出す
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def _owner_text(name: str | None) -> str:
    if name is None:
        return "なし"
    return OWNER_TEXT.get(name, name)


class ControllerDialog(QtWidgets.QDialog):
    """仮想コントローラーの画面。中継の設定は「保存して閉じる」で保存して反映する。「保存せずに閉じる」なら元のまま
    (間違えて変えた時に戻せるように)。つなぐ・試しに押すは設定ではないので、押した時にすぐ行う。"""

    def __init__(self, service: key_relay.RelayService, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.settings = key_relay.load_settings()
        self.saved = key_relay.load_settings()  # 開いた時の設定(変えたかどうかを比べる)
        self._discarding = False  # 「保存せずに閉じる」を押した(確かめずに閉じる)
        self.setWindowTitle("仮想コントローラー")
        root = QtWidgets.QVBoxLayout(self)

        # ドライバー
        row = QtWidgets.QHBoxLayout()
        self.status_label = QtWidgets.QLabel()
        row.addWidget(self.status_label, 1)
        self.driver_btn = QtWidgets.QPushButton("ドライバーの配布元を開く")
        self.driver_btn.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(vc.DRIVER_URL)))
        row.addWidget(self.driver_btn)
        recheck = QtWidgets.QPushButton("確かめ直す")
        recheck.clicked.connect(self._refresh_status)
        row.addWidget(recheck)
        root.addLayout(row)
        self.driver_note = QtWidgets.QLabel(
            "ViGEmBus ドライバーを入れてください(配布元の ViGEmBus_…_x64.msi など)。入れた後は Universal Engine Dock を起動し直します。"
            "ViGEmBus は開発が終わっていますが、今の Windows でも使えます")
        self.driver_note.setWordWrap(True)
        root.addWidget(self.driver_note)

        guide = QtWidgets.QLabel(
            "ゲームの参加の画面で、その側の START を押すと、仮想コントローラーがその側に割り当てられます。"
            "つないだコントローラーは、閉じるまで外しません(プラグインを無効にした時は外れます。有効に戻したら割り当て直してください)")
        guide.setWordWrap(True)
        root.addWidget(guide)

        self.delay_check = QtWidgets.QCheckBox("3秒後に押す(その間にゲームのウィンドウをクリックしておく)")
        self.delay_check.setChecked(True)
        root.addWidget(self.delay_check)

        sides = QtWidgets.QHBoxLayout()
        self.connect_labels: dict[str, QtWidgets.QLabel] = {}
        self.owner_labels: dict[str, QtWidgets.QLabel] = {}
        self.relay_checks: dict[str, QtWidgets.QCheckBox] = {}
        self.key_combos: dict[tuple[str, str], QtWidgets.QComboBox] = {}
        for side in vc.SIDES:
            sides.addWidget(self._side_box(side))
        root.addLayout(sides)

        self.relay_label = QtWidgets.QLabel()
        self.relay_label.setWordWrap(True)
        root.addWidget(self.relay_label)

        self.changed_label = QtWidgets.QLabel()
        self.changed_label.setWordWrap(True)
        root.addWidget(self.changed_label)

        actions = QtWidgets.QDialogButtonBox()
        self.save_button = actions.addButton("保存して閉じる", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.discard_button = actions.addButton("保存せずに閉じる", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole)
        actions.accepted.connect(self.accept)
        self.discard_button.clicked.connect(self._discard)
        root.addWidget(actions)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._refresh_live)
        self._timer.start()
        self._refresh_status()
        self._refresh_changed()

    # ---- 作る ----

    def _side_box(self, side: str) -> QtWidgets.QGroupBox:
        box = QtWidgets.QGroupBox(side.upper())
        layout = QtWidgets.QVBoxLayout(box)

        row = QtWidgets.QHBoxLayout()
        label = QtWidgets.QLabel()
        self.connect_labels[side] = label
        row.addWidget(label, 1)
        btn = QtWidgets.QPushButton("つなぐ")
        btn.clicked.connect(lambda _checked=False, s=side: self._connect(s))
        row.addWidget(btn)
        layout.addLayout(row)
        owner = QtWidgets.QLabel()
        self.owner_labels[side] = owner
        layout.addWidget(owner)

        layout.addWidget(QtWidgets.QLabel("試しに押す:"))
        grid = QtWidgets.QGridLayout()
        for i, button in enumerate(vc.BUTTONS):
            b = QtWidgets.QPushButton(vc.BUTTON_TEXT[button])
            b.pressed.connect(lambda s=side, n=button: self._test_pressed(s, n))
            b.released.connect(lambda s=side, n=button: self._test_released(s, n))
            grid.addWidget(b, i // 4, i % 4)
        layout.addLayout(grid)

        check = QtWidgets.QCheckBox("キーボードから中継する")
        check.setChecked(self.settings.enabled.get(side, False))
        check.toggled.connect(lambda on, s=side: self._relay_toggled(s, on))
        self.relay_checks[side] = check
        layout.addWidget(check)
        form = QtWidgets.QFormLayout()
        for button in vc.ASSIGNABLE_BUTTONS:
            combo = QtWidgets.QComboBox()
            combo.addItem("(なし)", None)
            for code, name in key_relay.KEY_NAMES.items():
                combo.addItem(name, code)
            self.key_combos[(side, button)] = combo
            self._show_key(side, button)
            combo.activated.connect(lambda _index, s=side, n=button: self._key_chosen(s, n))
            form.addRow(vc.BUTTON_TEXT[button], combo)
        layout.addLayout(form)
        return box

    def _show_key(self, side: str, button: str) -> None:
        combo = self.key_combos[(side, button)]
        index = combo.findData(self.settings.key_for(side, button))
        combo.setCurrentIndex(max(index, 0))

    # ---- 表示 ----

    def _refresh_status(self) -> None:
        status = vc.hub().status()
        self.status_label.setText(f"仮想コントローラー: {vc.STATUS_TEXT.get(status, status)}")
        missing_driver = status == vc.STATUS_NO_DRIVER
        self.driver_btn.setVisible(missing_driver)
        self.driver_note.setVisible(missing_driver)
        self._refresh_live()

    def _refresh_live(self) -> None:
        hub = vc.hub()
        busy = self.service.busy_sides()
        for side in vc.SIDES:
            self.connect_labels[side].setText("つないでいます" if hub.is_connected(side) else "つないでいません")
            text = f"使用中: {_owner_text(hub.owner(side))}"
            if side in busy:
                text += "(中継は止まっています)"
            self.owner_labels[side].setText(text)
        error = self.service.last_error()
        if error:
            self.relay_label.setText(f"中継: {error}")
        elif self.service.running:
            self.relay_label.setText("中継: 動いています(ゲームのウィンドウが前面の時だけ。割り当てたキーはゲームに届きません)")
        else:
            self.relay_label.setText("中継: 止まっています")

    # ---- 操作 ----

    def _connect(self, side: str) -> None:
        try:
            vc.hub().connect(side)
        except vc.VirtualControllerError as exc:
            QtWidgets.QMessageBox.warning(self, "仮想コントローラー", f"つなげませんでした: {exc}")
        self._refresh_live()

    def _test_pressed(self, side: str, button: str) -> None:
        if self.delay_check.isChecked():
            QtCore.QTimer.singleShot(DELAY_MS, lambda: self._tap(side, button))
            return
        self._press(side, button)

    def _test_released(self, side: str, button: str) -> None:
        if self.delay_check.isChecked():
            return
        vc.hub().release_owner(side, TEST_OWNER)  # 離して、権利を返す

    def _tap(self, side: str, button: str) -> None:
        if self._press(side, button):
            QtCore.QTimer.singleShot(TAP_MS, lambda: vc.hub().release_owner(side, TEST_OWNER))

    def _press(self, side: str, button: str) -> bool:
        hub = vc.hub()
        if not hub.acquire(side, TEST_OWNER, interrupt=True):
            self.relay_label.setText(f"{side.upper()} はほかの機能が使用中です({_owner_text(hub.owner(side))})")
            return False
        try:
            hub.press(side, button, TEST_OWNER)
        except vc.VirtualControllerError as exc:
            hub.release_owner(side, TEST_OWNER)
            self.relay_label.setText(f"押せませんでした: {exc}")
            return False
        return True

    def _relay_toggled(self, side: str, on: bool) -> None:
        self.settings.enabled[side] = on
        self._refresh_changed()

    def _key_chosen(self, side: str, button: str) -> None:
        combo = self.key_combos[(side, button)]
        error = self.settings.assign(side, button, combo.currentData())
        if error:
            QtWidgets.QMessageBox.warning(self, "仮想コントローラー", error)
        for b in vc.ASSIGNABLE_BUTTONS:  # 同じ側で付け替えたボタンの表示も直す
            self._show_key(side, b)
        self._refresh_changed()

    def changed(self) -> bool:
        """開いた時から中継の設定を変えたか。"""
        return self.settings != self.saved

    def _refresh_changed(self) -> None:
        if self.changed():
            self.changed_label.setText("中継の設定を変えました。「保存して閉じる」で反映します")
        else:
            self.changed_label.setText("")

    def _save(self) -> None:
        key_relay.save_settings(self.settings)
        self.service.apply(self.settings)

    def accept(self) -> None:
        """保存して閉じる。"""
        if self.changed():
            self._save()
        super().accept()

    def _discard(self) -> None:
        """保存せずに閉じる(押したボタンではっきり選んだので、確かめない)。"""
        self._discarding = True
        self.reject()

    def reject(self) -> None:
        """保存せずに閉じる。× や Esc で閉じる時は、変えた設定があれば確かめる。"""
        if self.changed() and not self._discarding:
            answer = QtWidgets.QMessageBox.question(
                self, "仮想コントローラー", "変えた設定を保存せずに閉じますか?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        super().reject()

    def done(self, result: int) -> None:  # noqa: D401
        self._timer.stop()
        for side in vc.SIDES:
            vc.hub().release_owner(side, TEST_OWNER)
        super().done(result)


def _exclude_from_capture(widget: QtWidgets.QWidget) -> bool:
    """画面の読み取り(盤面の認識・OBS など)に写らないようにする。できたら True。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]  # HWND は64bit。決めないと静かに失敗する
        user32.SetWindowDisplayAffinity.restype = wt.BOOL
        return bool(user32.SetWindowDisplayAffinity(wt.HWND(int(widget.winId())), WDA_EXCLUDEFROMCAPTURE))
    except (OSError, AttributeError):
        return False


class SharedSide(QtCore.QObject):
    """上のバーとパッドで共通の「押す側」(1P / 2P)。"""

    changed = QtCore.pyqtSignal(str)

    def __init__(self, value: str = "2p") -> None:
        super().__init__()
        self.value = value  # 手元のコントローラーが無いのは、たいてい 2P

    def set(self, value: str) -> None:
        if value != self.value:
            self.value = value
            self.changed.emit(value)


class Presser:
    """クリックで仮想コントローラーのボタンを押す・離す(上のバーとパッドで共通)。

    押している間だけ送る権利を取り(PAD_OWNER)、押しているボタンが無くなったら返す(中継は、その間だけ譲る)。
    """

    def __init__(self, side: SharedSide) -> None:
        self.side = side
        self.held: dict[str, str] = {}  # 押しているボタン → 側
        self.listeners: list = []  # 知らせ(送れなかった理由。送れたら空文字)を受け取る関数

    def _tell(self, text: str) -> None:
        for listener in list(self.listeners):
            listener(text)

    def press(self, button: str) -> None:
        side = self.side.value
        hub = vc.hub()
        if not hub.acquire(side, PAD_OWNER, interrupt=True):  # 人が押す時は、自動の操作から一時的に借りる
            self._tell(f"{side.upper()} はほかの機能が使用中です({_owner_text(hub.owner(side))})")
            return
        try:
            hub.press(side, button, PAD_OWNER)
        except vc.VirtualControllerError as exc:
            if not any(s == side for s in self.held.values()):
                hub.release_owner(side, PAD_OWNER)
            self._tell(f"押せませんでした: {exc}")
            return
        self.held[button] = side
        self._tell("")

    def release(self, button: str) -> None:
        side = self.held.pop(button, None)
        if side is None:
            return
        hub = vc.hub()
        try:
            hub.release(side, button, PAD_OWNER)
        except vc.VirtualControllerError:
            pass  # 権利をもう失っている(ボタンは離してある)
        if not any(s == side for s in self.held.values()):
            hub.release_owner(side, PAD_OWNER)  # 押しているボタンが無くなったら権利を返す

    def release_all(self) -> None:
        """押しているボタンを全部離して、権利を返す。"""
        self.held.clear()
        for side in vc.SIDES:
            vc.hub().release_owner(side, PAD_OWNER)


def _press_button(text: str, presser: Presser, button: str) -> QtWidgets.QPushButton:
    """押している間だけ仮想コントローラーのボタンを押す、フォーカスを取らないボタン。"""
    b = QtWidgets.QPushButton(text)
    b.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
    b.pressed.connect(lambda: presser.press(button))
    b.released.connect(lambda: presser.release(button))
    return b


class ClickPad(QtWidgets.QWidget):
    """クリックで仮想コントローラーのボタンを押すパッド(上のバーの「その他」から開く。全部のボタンがある)。

    - クリックしても前面にならない(ゲームが前面のままなので、押したボタンがそのままゲームに届く)
    - 画面の読み取りに写らない(盤面に重ねても認識の邪魔にならない)
    """

    def __init__(self, side: SharedSide | None = None, presser: Presser | None = None) -> None:
        flags = QtCore.Qt.WindowType
        super().__init__(None, flags.Tool | flags.WindowStaysOnTopHint | flags.WindowDoesNotAcceptFocus)
        self.setWindowTitle("仮想コントローラー")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.excluded = False
        self.shared_side = side or SharedSide()
        self.presser = presser or Presser(self.shared_side)
        root = QtWidgets.QVBoxLayout(self)

        row = QtWidgets.QHBoxLayout()
        self.side_buttons: dict[str, QtWidgets.QRadioButton] = {}
        group = QtWidgets.QButtonGroup(self)
        for s in vc.SIDES:
            radio = QtWidgets.QRadioButton(s.upper())
            radio.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            radio.toggled.connect(lambda on, s=s: on and self.shared_side.set(s))
            group.addButton(radio)
            self.side_buttons[s] = radio
            row.addWidget(radio)
        self.side_buttons[self.shared_side.value].setChecked(True)
        self.shared_side.changed.connect(lambda s: self.side_buttons[s].setChecked(True))
        row.addStretch(1)
        root.addLayout(row)

        grid = QtWidgets.QGridLayout()
        for button, r, c in PAD_LAYOUT:
            b = _press_button(PAD_LABEL.get(button, vc.BUTTON_TEXT[button]), self.presser, button)
            b.setMinimumSize(44, 36)
            grid.addWidget(b, r, c)
        root.addLayout(grid)

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.presser.listeners.append(self.status.setText)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.release_all)

    @property
    def held(self) -> dict[str, str]:
        return self.presser.held

    def side(self) -> str:
        return self.shared_side.value

    def _press(self, button: str) -> None:
        self.presser.press(button)

    def _release(self, button: str) -> None:
        self.presser.release(button)

    def release_all(self) -> None:
        self.presser.release_all()

    def show_below(self, anchor: QtWidgets.QWidget) -> None:
        """anchor(上のバーのボタン)の下に出す。"""
        self.adjustSize()
        pos = anchor.mapToGlobal(QtCore.QPoint(0, anchor.height() + 4))
        screen = QtGui.QGuiApplication.screenAt(pos) or QtGui.QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = min(max(pos.x() + anchor.width() // 2 - self.width() // 2, area.left()), area.right() - self.width())
        self.move(x, min(pos.y(), area.bottom() - self.height()))
        self.show()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if not self.excluded:  # ウィンドウができてから外す(作る前は winId が無い)
            self.excluded = _exclude_from_capture(self)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        self.release_all()
        super().hideEvent(event)


# 上のバーに直接並べるボタン(ボタン名, 表示)。メニューの移動と決定に使う十字キーと A
BAR_BUTTONS = [("LEFT", "←"), ("UP", "↑"), ("DOWN", "↓"), ("RIGHT", "→"), ("A", "A"), ("B", "B")]
# バーのボタンの見た目(「支援モードを終了」と同じ黒地。白いタイトルバーに埋もれないように)
BAR_STYLE = ("QPushButton { color: white; background: #111; border: 1px solid #555; padding: 2px 12px; font-weight: bold; }"
             "QPushButton:hover { background: #333; } QPushButton:pressed { background: #556; }")


class CharacterPicker(QtCore.QObject):
    """「キャラ選択」: 2P の思考エンジンに合わせたキャラクターを、別のスレッドで選ぶ。選んでいる間にもう一度押すと中止する。"""

    told = QtCore.pyqtSignal(str)  # 結果の知らせ(別のスレッドから画面へ渡す)

    def __init__(self) -> None:
        super().__init__()
        self.engine: str | None = None  # 2P を支援している思考エンジンの名前
        self.game = ""  # 2P のゲームモードの ID
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def toggle(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._stop.set()
            return
        if self.engine is None:
            self.told.emit("2P を支援していないので、キャラクターを決められません")
            return
        cell = character_select.character_for(self.game, self.engine)
        if cell is None:
            self.told.emit(f"{self.engine} で使うキャラクターが決まっていません(メイン画面の思考エンジンの右で選べます)")
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(cell, self._style(), self._stop), name="character-select", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        """選んでいる途中なら中止する(終わるのは待たない)。"""
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.engine = None

    def _style(self) -> str | None:
        """キャラクターの後に選ぶ方(ぷよぷよ・テトリスのほかのゲームモードでは選ばない)。"""
        return self.game if self.game in character_select.STYLES else None

    def _run(self, cell: character_select.Cell, style: str | None, stop: threading.Event) -> None:
        try:
            character_select.select_character(cell, stop, style)
            text = f"{character_select.character_label(cell)}を選びました"
        except character_select.CharacterSelectError as exc:
            text = str(exc)
        except Exception as exc:  # noqa: BLE001  画面の取り込みの失敗など。理由を画面に出す
            text = f"キャラクターを選べませんでした: {type(exc).__name__}: {exc}"
        self.told.emit(text)


class BarControls(QtWidgets.QWidget):
    """上のバーに並べる部品: 押す側の切り替え・十字キー・A・B・ほかのボタンのパッドを開くボタン。"""

    def __init__(self, side: SharedSide, presser: Presser, open_pad, pick_character=lambda: None,  # noqa: ANN001
                 cancel_pick=lambda: None) -> None:  # noqa: ANN001
        super().__init__()
        self.shared_side = side
        self.presser = presser
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.side_button = QtWidgets.QPushButton()
        self.side_button.setToolTip("押す側(1P / 2P)を切り替えます")
        self.side_button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.side_button.clicked.connect(self._toggle_side)
        layout.addWidget(self.side_button)
        self.buttons: dict[str, QtWidgets.QPushButton] = {}
        for button, text in BAR_BUTTONS:
            b = _press_button(text, presser, button)
            b.setToolTip(f"仮想コントローラーの {vc.BUTTON_TEXT[button]}")
            self.buttons[button] = b
            layout.addWidget(b)
        self.buttons["B"].pressed.connect(cancel_pick)  # 戻る操作なので、自動で選んでいる途中なら止める
        self.more_button = QtWidgets.QPushButton("その他")
        self.more_button.setToolTip("ほかのボタン(X・Y・LB・RB・START・BACK)のパッドを開きます")
        self.more_button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.more_button.clicked.connect(lambda: open_pad(self.more_button))
        layout.addWidget(self.more_button)
        self.character_button = QtWidgets.QPushButton("キャラ選択")
        self.character_button.setToolTip("2P の思考エンジンに合わせたキャラクターと、ぷよぷよ・テトリスを選んで決定します(キャラクターセレクト画面で押す。もう一度押すと中止)")
        self.character_button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.character_button.clicked.connect(lambda: pick_character())
        layout.addWidget(self.character_button)
        for w in (self.side_button, self.more_button, self.character_button, *self.buttons.values()):
            w.setStyleSheet(BAR_STYLE)
        self._show_side(side.value)
        side.changed.connect(self._show_side)
        presser.listeners.append(self._tell)

    def _toggle_side(self) -> None:
        self.presser.release_all()
        self.shared_side.set("1p" if self.shared_side.value == "2p" else "2p")

    def _show_side(self, value: str) -> None:
        self.side_button.setText(value.upper())

    def _tell(self, text: str) -> None:
        """送れなかった理由を、バーの下にツールチップで出す。"""
        if text and self.isVisible():
            QtWidgets.QToolTip.showText(self.mapToGlobal(QtCore.QPoint(0, self.height())), text, self)


class ControllerExtension(Extension):
    """メイン画面にボタンを足し、中継を動かす。"""

    def __init__(self) -> None:
        self.service = key_relay.RelayService()
        self.button: QtWidgets.QPushButton | None = None
        self.window = None
        self.side: SharedSide | None = None  # 上のバーとパッドで共通の押す側(最初に使う時に作る)
        self.presser: Presser | None = None
        self.pad: ClickPad | None = None  # 上のバーの「その他」から開くパッド(最初に開く時に作る)
        self.bar_controls: list[BarControls] = []
        self.picker: CharacterPicker | None = None  # 「キャラ選択」(最初に使う時に作る)

    def install(self, window) -> None:  # noqa: ANN001
        self.window = window
        self.button = QtWidgets.QPushButton("仮想コントローラー…")
        self.button.clicked.connect(self._open)
        window.add_tool_widget(self.button)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.service.stop)

    def refresh(self, window, enabled: bool) -> None:  # noqa: ANN001
        if self.button is not None:
            self.button.setVisible(enabled)
        if enabled:
            self.service.apply(key_relay.load_settings())
        else:
            self.service.stop()
            self._close_pad()

    def _parts(self) -> tuple[SharedSide, Presser]:
        if self.side is None:
            self.side = SharedSide()
            self.presser = Presser(self.side)
            self.picker = CharacterPicker()
            self.picker.told.connect(self.presser._tell)
        return self.side, self.presser

    def session_ready(self, game: str, session) -> None:  # noqa: ANN001
        """上のバーに十字キー・A・B・「その他」を足す(終了ボタンを出す側のバーだけ)。"""
        add = getattr(session, "add_bar_widget", None)
        if add is None:
            return
        side, presser = self._parts()
        # ぷよ対テトリスでは、2P がバーを持たない側のセッションのこともあるので、足せるかどうかに関係なく覚える
        for setup in getattr(getattr(session, "request", None), "sides", ()):
            if setup.side == character_select.SIDE and setup.engine is not None:
                self.picker.engine = setup.engine.name
                self.picker.game = game
        controls = BarControls(side, presser, self._toggle_pad, self.picker.toggle, self.picker.cancel)
        if add(controls):
            self.bar_controls.append(controls)
        else:
            presser.listeners.remove(controls._tell)
            controls.deleteLater()

    def _toggle_pad(self, anchor: QtWidgets.QWidget) -> None:
        if self.pad is None:
            side, presser = self._parts()
            self.pad = ClickPad(side, presser)
        if self.pad.isVisible():
            self.pad.hide()
        else:
            self.pad.show_below(anchor)

    def _close_pad(self) -> None:
        if self.picker is not None:
            self.picker.stop()
        if self.pad is not None:
            self.pad.hide()
        if self.presser is not None:
            self.presser.release_all()
            for controls in self.bar_controls:
                if controls._tell in self.presser.listeners:
                    self.presser.listeners.remove(controls._tell)
        self.bar_controls = []

    def stopped(self, window) -> None:  # noqa: ANN001
        """支援モードを終えたら、パッドを閉じて押しているボタンを離す(上のバーと一緒に消える)。"""
        self._close_pad()

    def _open(self) -> None:
        ControllerDialog(self.service, self.window).exec()


def _load_english() -> dict:
    """隣の catalog_en.py の訳(ほかのプラグインにも同じ名前のファイルがあるので、場所を指定して読む)。"""
    spec = importlib.util.spec_from_file_location("_virtual_controller_catalog_en", Path(__file__).with_name("catalog_en.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ENTRIES


PLUGIN = Plugin(
    id="virtual_controller",
    name="仮想コントローラー",
    description="ゲームからはつながったコントローラーに見える、仮想のコントローラーを使えるようにします"
                "(2人目の操作・キーボードからの中継。ViGEmBus ドライバーが要ります)",
    features=frozenset({FEATURE_VIRTUAL_CONTROLLER}),
    translations={"en": Catalog(entries=_load_english())},
    extension=ControllerExtension,
)

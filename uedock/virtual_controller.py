"""仮想コントローラー: ゲームからはつながった Xbox 360 コントローラーに見える、仮想のコントローラーにボタンの押下を送る。

ゲームはキーボードを1人にしか割り当てられないので、2人目はこのコントローラーで操作する。
ViGEmBus ドライバーの仮想コントローラーを vgamepad で作る。ドライバーはカーネルのもので、利用者が入れる(同梱しない)。

- 画面は標準プラグイン(plugins/virtual_controller)。そのプラグインが有効な時だけ使える(無効なら status() が "disabled")
- 側("1p"/"2p")ごとにコントローラーは1台だけ。2台つながるとゲームのコントローラーの割り当てがずれる
- 最初に使った時(または画面の「つなぐ」)につなぎ、Universal Engine Dock を閉じるまで外さない。途中で外してつなぎ直すと、
  ゲームがそのコントローラーを2人目に割り当てないことがある。標準プラグインを無効にした時だけは外す
- 1つの側に複数の機能が同時に送ると混ざるので、送る前に送る権利を取る(acquire)。弱い権利(weak=True。キーボードからの
  中継など)は、ほかの機能が権利を取ると譲る
- 人がクリックで押す時(interrupt=True)は、ほかの機能が強い権利を持っていても一時的に借りる。借りている間、元の機能は
  送れない(送ると VirtualControllerError)。返すと、元の機能に権利が戻る(自動で操作している間も、メニューなどを人が押せるように)
- 送る処理はキーボードのフックのスレッドからも呼ぶので、ロックで守る

ほかのプラグインは、この部品を import して使う(プラグイン同士で import しない)。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

SIDES = ("1p", "2p")

# ボタン名 → vgamepad の XUSB_BUTTON の名前
BUTTONS: dict[str, str] = {
    "LEFT": "XUSB_GAMEPAD_DPAD_LEFT",
    "RIGHT": "XUSB_GAMEPAD_DPAD_RIGHT",
    "UP": "XUSB_GAMEPAD_DPAD_UP",
    "DOWN": "XUSB_GAMEPAD_DPAD_DOWN",
    "A": "XUSB_GAMEPAD_A",
    "B": "XUSB_GAMEPAD_B",
    "X": "XUSB_GAMEPAD_X",
    "Y": "XUSB_GAMEPAD_Y",
    "LB": "XUSB_GAMEPAD_LEFT_SHOULDER",
    "RB": "XUSB_GAMEPAD_RIGHT_SHOULDER",
    "START": "XUSB_GAMEPAD_START",
    "BACK": "XUSB_GAMEPAD_BACK",
}

# 操作に割り当ててよいボタン。START・BACK はゲームではポーズ・メニューのボタンなので入れない
# (操作に割り当てると、移動・回転のたびにポーズが開く)。参加の画面で押す用途にだけ使う
ASSIGNABLE_BUTTONS: tuple[str, ...] = ("LEFT", "RIGHT", "UP", "DOWN", "A", "B", "X", "Y", "LB", "RB")

# 画面に出す名前
BUTTON_TEXT: dict[str, str] = {
    "LEFT": "十字キー左", "RIGHT": "十字キー右", "UP": "十字キー上", "DOWN": "十字キー下",
    "A": "A", "B": "B", "X": "X", "Y": "Y", "LB": "LB", "RB": "RB", "START": "START", "BACK": "BACK",
}

# 状態
STATUS_OK = "ok"
STATUS_DISABLED = "disabled"  # 標準プラグインが無効
STATUS_NO_PACKAGE = "no_package"  # vgamepad を読み込めない
STATUS_NO_DRIVER = "no_driver"  # ドライバーが無いなどでコントローラーを作れない

STATUS_TEXT: dict[str, str] = {
    STATUS_OK: "使えます",
    STATUS_DISABLED: "仮想コントローラーのプラグインが無効です",
    STATUS_NO_PACKAGE: "部品(vgamepad)を読み込めません",
    STATUS_NO_DRIVER: "ViGEmBus ドライバーが入っていません",
}

# ドライバーの配布元(同梱しない。開発は終わっているが、配布は続いている)
DRIVER_URL = "https://github.com/nefarius/ViGEmBus/releases"


class VirtualControllerError(Exception):
    """仮想コントローラーに送れなかった(理由を文に含める)。"""


@dataclass
class _Owner:
    name: str
    weak: bool
    on_lost: Callable[[], None] | None = None  # 弱い権利を取られた時に呼ぶ


def _default_allowed() -> bool:
    from .plugin_api import FEATURE_VIRTUAL_CONTROLLER
    from .plugin_loader import current

    return current().has_feature(FEATURE_VIRTUAL_CONTROLLER)


def _load_vgamepad() -> Any:
    """vgamepad を読み込む。読み込む時にドライバーにつなぐので、ドライバーが無いと ImportError 以外の例外になる。"""
    import vgamepad

    return vgamepad


class ControllerHub:
    """側ごとの仮想コントローラーと、送る権利を持つ。

    factory: コントローラーを作る関数(テスト用。既定は vgamepad.VX360Gamepad)
    buttons: ボタン名 → vgamepad のボタンの値を返す関数(テスト用)
    allowed: 使ってよいか(既定は標準プラグインが有効か)
    """

    def __init__(self, factory: Callable[[], Any] | None = None, buttons: Callable[[str], Any] | None = None,
                 allowed: Callable[[], bool] | None = None) -> None:
        self._factory = factory
        self._buttons = buttons
        self._allowed = allowed or _default_allowed
        self._pads: dict[str, Any] = {}
        self._down: dict[str, set[str]] = {side: set() for side in SIDES}
        self._owners: dict[str, _Owner] = {}
        self._suspended: dict[str, _Owner] = {}  # 人が一時的に借りている側の、元の権利(返すと戻す)
        self._lock = threading.RLock()
        self._listeners: list[Callable[[], None]] = []

    # ---- 状態 ----

    def allowed(self) -> bool:
        try:
            return bool(self._allowed())
        except Exception:  # noqa: BLE001  確かめられない時は使わせない
            return False

    def status(self) -> str:
        """使えるか(STATUS_*)。確かめるだけではコントローラーをつながない。"""
        if not self.allowed():
            return STATUS_DISABLED
        if self._factory is not None:
            return STATUS_OK
        try:
            _load_vgamepad()
        except ImportError:
            return STATUS_NO_PACKAGE
        except Exception:  # noqa: BLE001  ドライバーにつなげない
            return STATUS_NO_DRIVER
        return STATUS_OK

    def is_connected(self, side: str) -> bool:
        with self._lock:
            return side in self._pads

    def owner(self, side: str) -> str | None:
        """その側に送る権利を持っている機能の名前(誰も持っていなければ None)。"""
        with self._lock:
            held = self._owners.get(side)
            return held.name if held else None

    def pressed(self, side: str) -> frozenset[str]:
        """その側で押しているボタン。"""
        with self._lock:
            return frozenset(self._down[side])

    def add_listener(self, listener: Callable[[], None]) -> None:
        """つないだ・外した・権利が変わった時に呼ぶ(画面の表示を直す用。呼ぶのはその処理をしたスレッド)。"""
        self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001  画面の不具合で送るのを止めない
                pass

    # ---- つなぐ・外す ----

    def connect(self, side: str) -> None:
        """その側のコントローラーをつなぐ(もうつないでいれば何もしない)。つなげなければ VirtualControllerError。"""
        _check_side(side)
        with self._lock:
            if side in self._pads:
                return
            if not self.allowed():
                raise VirtualControllerError(STATUS_TEXT[STATUS_DISABLED])
            try:
                if self._factory is not None:
                    pad = self._factory()
                else:
                    pad = _load_vgamepad().VX360Gamepad()
            except ImportError as exc:
                raise VirtualControllerError(f"{STATUS_TEXT[STATUS_NO_PACKAGE]}: {exc}") from exc
            except Exception as exc:  # noqa: BLE001
                raise VirtualControllerError(f"{STATUS_TEXT[STATUS_NO_DRIVER]}: {type(exc).__name__}: {exc}") from exc
            self._pads[side] = pad
        self._notify()

    def disconnect_all(self) -> None:
        """全部のボタンを離して、つないだコントローラーを全部外す(標準プラグインを無効にした時・閉じる時)。"""
        with self._lock:
            if not self._pads and not self._owners:
                return
            for side in list(self._pads):
                self._reset(side)
            # 外す: vgamepad はコントローラーの部品が消える時(参照が無くなった時)に外す
            self._pads.clear()
            lost = [held for held in self._owners.values() if held.on_lost is not None]
            lost += [held for held in self._suspended.values() if held.on_lost is not None]
            self._owners.clear()
            self._suspended.clear()
        for held in lost:
            _call_quietly(held.on_lost)
        self._notify()

    def sync(self) -> None:
        """使ってよいかを確かめ直す。使えなくなっていれば全部外す(プラグインの有効・無効が変わった後に呼ぶ)。"""
        if not self.allowed():
            self.disconnect_all()

    # ---- 送る権利 ----

    def acquire(self, side: str, owner: str, weak: bool = False, on_lost: Callable[[], None] | None = None,
                interrupt: bool = False) -> bool:
        """その側に送る権利を取る。取れたら True。

        weak=True は弱い権利で、ほかの機能が(強い権利を)取ろうとすると譲る。譲る時はその側のボタンを全部離し、on_lost を呼ぶ。
        同じ owner が取り直すのはよい(weak・on_lost は新しい方にする)。
        interrupt=True は人がクリックで押す時: ほかの機能が強い権利を持っていても一時的に借りる(その側のボタンを全部離す)。
        借りた権利を release_owner で返すと、元の機能に戻る。借りている間に元の機能が取ろうとしても取れない。
        """
        _check_side(side)
        lost = None
        with self._lock:
            held = self._owners.get(side)
            if held is not None and held.name != owner:
                if interrupt and not held.weak and side not in self._suspended:
                    self._reset(side)
                    self._suspended[side] = held  # 元の機能の権利は、返した時に戻す
                elif not held.weak or weak:
                    return False
                else:
                    self._reset(side)
                    lost = held.on_lost
            self._owners[side] = _Owner(owner, weak, on_lost)
        if lost is not None:
            _call_quietly(lost)
        self._notify()
        return True

    def release_owner(self, side: str, owner: str) -> None:
        """その側に送る権利を返す(持っていなければ何もしない)。その側のボタンを全部離す。
        一時的に借りていた権利なら、元の機能に戻す。借りられている元の機能が返した時は、戻す先から消す。"""
        with self._lock:
            suspended = self._suspended.get(side)
            if suspended is not None and suspended.name == owner:
                del self._suspended[side]  # 借りられている間に、元の機能が返した
            else:
                held = self._owners.get(side)
                if held is None or held.name != owner:
                    return
                self._reset(side)
                del self._owners[side]
                restored = self._suspended.pop(side, None)
                if restored is not None:
                    self._owners[side] = restored  # 借りていた権利を、元の機能に戻す
        self._notify()

    def interrupted(self, side: str) -> str | None:
        """人が一時的に借りている時の、元の機能の名前(借りていなければ None)。"""
        with self._lock:
            held = self._suspended.get(side)
            return held.name if held else None

    # ---- 送る ----

    def press(self, side: str, button: str, owner: str) -> None:
        self._send(side, button, owner, True)

    def release(self, side: str, button: str, owner: str) -> None:
        self._send(side, button, owner, False)

    def release_all(self, side: str, owner: str) -> None:
        """その側のボタンを全部離す。局の始まり・止めた時・異常で終わった時に呼ぶ(前に押したままのボタンが残っていると、
        最初の入力が受け取られないことがある)。権利を持っていなければ VirtualControllerError。"""
        with self._lock:
            self._check_owner(side, owner)
            self._reset(side)

    def _send(self, side: str, button: str, owner: str, down: bool) -> None:
        if button not in BUTTONS:
            raise VirtualControllerError(f"ボタンの名前が違います: {button}")
        with self._lock:
            self._check_owner(side, owner)
            if side not in self._pads:
                self.connect(side)
            pad = self._pads[side]
            try:
                value = self._button_value(button)
                (pad.press_button if down else pad.release_button)(button=value)
                pad.update()
            except Exception as exc:  # noqa: BLE001
                raise VirtualControllerError(f"仮想コントローラーに送れません: {type(exc).__name__}: {exc}") from exc
            (self._down[side].add if down else self._down[side].discard)(button)

    def _check_owner(self, side: str, owner: str) -> None:
        _check_side(side)
        if not self.allowed():
            raise VirtualControllerError(STATUS_TEXT[STATUS_DISABLED])
        held = self._owners.get(side)
        if held is None or held.name != owner:
            raise VirtualControllerError(f"{side.upper()} に送る権利がありません(使用中: {held.name if held else 'なし'})")

    def _button_value(self, button: str) -> Any:
        if self._buttons is not None:
            return self._buttons(button)
        return getattr(_load_vgamepad().XUSB_BUTTON, BUTTONS[button])

    def _reset(self, side: str) -> None:
        """その側のボタンを全部離す(ロックの中で呼ぶ)。離せなくても止めない(次に送る時に分かる)。"""
        self._down[side].clear()
        pad = self._pads.get(side)
        if pad is None:
            return
        try:
            pad.reset()
            pad.update()
        except Exception:  # noqa: BLE001
            pass


def _check_side(side: str) -> None:
    if side not in SIDES:
        raise VirtualControllerError(f"側の名前が違います: {side}")


def _call_quietly(func: Callable[[], None]) -> None:
    try:
        func()
    except Exception:  # noqa: BLE001
        pass


# Universal Engine Dock の中で1つだけ使う
_hub: ControllerHub | None = None


def hub() -> ControllerHub:
    """仮想コントローラー(1つだけ)。"""
    global _hub
    if _hub is None:
        _hub = ControllerHub()
    return _hub


def set_hub(new: ControllerHub | None) -> None:
    """差し替える(テスト用)。None で次に使う時に作り直す。"""
    global _hub
    _hub = new


# よく使うものを、ここから直接呼べるようにする
def status() -> str:
    return hub().status()


def connect(side: str) -> None:
    hub().connect(side)


def acquire(side: str, owner: str, weak: bool = False, on_lost: Callable[[], None] | None = None) -> bool:
    return hub().acquire(side, owner, weak, on_lost)


def release_owner(side: str, owner: str) -> None:
    hub().release_owner(side, owner)


def press(side: str, button: str, owner: str) -> None:
    hub().press(side, button, owner)


def release(side: str, button: str, owner: str) -> None:
    hub().release(side, button, owner)


def release_all(side: str, owner: str) -> None:
    hub().release_all(side, owner)

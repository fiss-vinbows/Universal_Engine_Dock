"""ゲームのキー設定: ゲーム(ぷよぷよテトリス2)側のキー設定と同じ割り当てを持つ。

プラグイン(全自動プラグインなど)がゲームへ操作を送る時に、どのキー・ボタンを押せばよいかをここから読む。
ゲーム側のキー設定と違うと、送った操作がゲームに届かない。

- 操作は7つ(ACTIONS)。ぷよとテトリスで同じ割り当てを使う(ゲームごとに分けない)
- 側(1P・2P)ごとに、送る先(キーボードか仮想コントローラーか)と {操作: キーかボタンの名前} を持つ。
  1P はキーボードで固定。2P は画面で選べる(初期値は仮想コントローラー)。ゲームはキーボードを1人にしか割り当てないので、
  2P をキーボードにするのは、1P を人がコントローラーで操作する時
- キーボードのキーはスキャンコードで送る前提で、名前 → (スキャンコード, 拡張キーか) の表を持つ(KEYBOARD_KEYS)
- 仮想コントローラーのボタンは START・BACK を選べない(ゲームのポーズ・メニューのボタン。操作に割り当てると操作のたびにポーズが開く)
- 設定は config/game_keys.json。無い・壊れている・知らない名前の項目は初期値で補う

「キーボードからの中継」(uedock/key_relay.py。人が手で操作するための、キーボードのキー → 仮想コントローラーのボタン)とは別の設定。

プラグインから使う口: load() / save() / GameKeys.keys(side) / GameKeys.device(side) / KEYBOARD_KEYS / PAD_BUTTONS
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import virtual_controller as vc
from .paths import config_dir

SIDES: tuple[str, ...] = vc.SIDES  # ("1p", "2p")

# 操作の名前(並びは画面の行の順)
ACTIONS: tuple[str, ...] = ("move_left", "move_right", "rotate_ccw", "rotate_cw", "soft_drop", "hard_drop", "hold")

# 画面に出す操作の名前
ACTION_TEXT: dict[str, str] = {
    "move_left": "左移動",
    "move_right": "右移動",
    "rotate_ccw": "左回転",
    "rotate_cw": "右回転",
    "soft_drop": "下(ぷよ: 設置 / テトリス: ソフトドロップ)",
    "hard_drop": "上(ぷよ: 使わない / テトリス: ハードドロップ)",
    "hold": "ホールド(テトリスだけ)",
}

# 送る先
DEVICE_KEYBOARD = "keyboard"
DEVICE_PAD = "pad"
DEVICES: tuple[str, ...] = (DEVICE_KEYBOARD, DEVICE_PAD)
DEVICE_TEXT: dict[str, str] = {DEVICE_KEYBOARD: "キーボード", DEVICE_PAD: "仮想コントローラー"}
# 画面で送る先を選べる側(1P はキーボードで固定)
DEVICE_CHOICE_SIDES: tuple[str, ...] = ("2p",)
# 側ごとの送る先の初期値
DEFAULT_DEVICES: dict[str, str] = {"1p": DEVICE_KEYBOARD, "2p": DEVICE_PAD}

# キーボードのキーの名前 → (スキャンコード(セット1), 拡張キー(E0)か)
_LETTER_SCANS = (
    0x1E, 0x30, 0x2E, 0x20, 0x12, 0x21, 0x22, 0x23, 0x17, 0x24, 0x25, 0x26, 0x32,
    0x31, 0x18, 0x19, 0x10, 0x13, 0x1F, 0x14, 0x16, 0x2F, 0x11, 0x2D, 0x15, 0x2C,
)
KEYBOARD_KEYS: dict[str, tuple[int, bool]] = {chr(ord("A") + i): (code, False) for i, code in enumerate(_LETTER_SCANS)}
KEYBOARD_KEYS.update({str((i + 1) % 10): (0x02 + i, False) for i in range(10)})  # 1〜9, 0
KEYBOARD_KEYS.update({
    "Left": (0x4B, True),
    "Right": (0x4D, True),
    "Up": (0x48, True),
    "Down": (0x50, True),
    "Space": (0x39, False),
    "Return": (0x1C, False),
    "Tab": (0x0F, False),
    "Shift": (0x2A, False),
    "Control": (0x1D, False),
    "Alt": (0x38, False),
    "Backspace": (0x0E, False),
    "Insert": (0x52, True),
    "Delete": (0x53, True),
    "Home": (0x47, True),
    "End": (0x4F, True),
    "PageUp": (0x49, True),
    "PageDown": (0x51, True),
    "Comma": (0x33, False),
    "Period": (0x34, False),
    "Slash": (0x35, False),
    "Semicolon": (0x27, False),
    "Minus": (0x0C, False),
})

# 画面に出すキーの名前(無いものは名前のまま)。記号は日本語配列のキーの表記
KEY_TEXT: dict[str, str] = {
    "Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "Return": "Enter", "Control": "Ctrl",
    "PageUp": "Page Up", "PageDown": "Page Down", "Comma": ",", "Period": ".", "Slash": "/", "Semicolon": ";", "Minus": "-",
}

# 仮想コントローラーで選べるボタン(START・BACK は入れない)
PAD_BUTTONS: tuple[str, ...] = vc.ASSIGNABLE_BUTTONS

# 初期値(ゲームの標準のキー配置)
DEFAULT_KEYS: dict[str, dict[str, str]] = {
    DEVICE_KEYBOARD: {
        "move_left": "Left", "move_right": "Right", "rotate_ccw": "Z", "rotate_cw": "X",
        "soft_drop": "Down", "hard_drop": "Space", "hold": "C",
    },
    DEVICE_PAD: {
        "move_left": "LEFT", "move_right": "RIGHT", "rotate_ccw": "A", "rotate_cw": "B",
        "soft_drop": "DOWN", "hard_drop": "UP", "hold": "LB",
    },
}

FILE_VERSION = 1


def settings_path() -> Path:
    return config_dir() / "game_keys.json"


def choices(device: str) -> tuple[str, ...]:
    """その送る先で選べるキー・ボタンの名前。"""
    if device == DEVICE_KEYBOARD:
        return tuple(KEYBOARD_KEYS)
    if device == DEVICE_PAD:
        return PAD_BUTTONS
    raise ValueError(f"知らない送る先: {device}")


def name_text(device: str, name: str) -> str:
    """キー・ボタンの名前を、画面に出す表記にする。"""
    if device == DEVICE_PAD:
        return vc.BUTTON_TEXT.get(name, name)
    return KEY_TEXT.get(name, name)


def _check_side(side: str) -> None:
    if side not in SIDES:
        raise ValueError(f"知らない側: {side}")


@dataclass
class GameKeys:
    """側ごとの送る先と、{操作: キーかボタンの名前}。"""

    devices: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_DEVICES))
    mapping: dict[str, dict[str, str]] = field(
        default_factory=lambda: {side: dict(DEFAULT_KEYS[DEFAULT_DEVICES[side]]) for side in SIDES})

    def device(self, side: str) -> str:
        """その側の送る先("keyboard" か "pad")。"""
        _check_side(side)
        return self.devices.get(side, DEFAULT_DEVICES[side])

    def keys(self, side: str) -> dict[str, str]:
        """その側の {操作の名前: キーかボタンの名前}(7つ全部。写しを返す)。"""
        _check_side(side)
        defaults = DEFAULT_KEYS[self.device(side)]
        current = self.mapping.get(side, {})
        return {action: current.get(action, defaults[action]) for action in ACTIONS}

    def set_device(self, side: str, device: str) -> None:
        """その側の送る先を変える。キーの名前は送る先ごとに違うので、割り当ては新しい送る先の初期値になる。"""
        _check_side(side)
        if device not in DEVICES:
            raise ValueError(f"知らない送る先: {device}")
        if device == self.device(side):
            return
        self.devices[side] = device
        self.mapping[side] = dict(DEFAULT_KEYS[device])

    def set_key(self, side: str, action: str, name: str) -> None:
        """その側の操作にキー・ボタンを割り当てる。選べない名前なら ValueError。"""
        _check_side(side)
        if action not in ACTIONS:
            raise ValueError(f"知らない操作: {action}")
        if name not in choices(self.device(side)):
            raise ValueError(f"選べないキー・ボタン: {name}")
        self.mapping.setdefault(side, {})[action] = name

    def duplicates(self, side: str) -> dict[str, list[str]]:
        """同じ側で2つ以上の操作に割り当てたキー・ボタン → その操作の名前(ACTIONS の順)。重なりが無ければ空。"""
        used: dict[str, list[str]] = {}
        for action, name in self.keys(side).items():
            used.setdefault(name, []).append(action)
        return {name: actions for name, actions in used.items() if len(actions) > 1}

    def to_json(self) -> dict:
        return {"version": FILE_VERSION,
                **{side: {"device": self.device(side), "keys": self.keys(side)} for side in SIDES}}


def _from_json(data: object) -> GameKeys:
    """読んだ JSON から作る。形が違う・知らない名前の項目は初期値で補う。"""
    result = GameKeys()
    if not isinstance(data, dict):
        return result
    for side in SIDES:
        entry = data.get(side)
        if not isinstance(entry, dict):
            continue
        device = entry.get("device")
        if device in DEVICES:
            result.devices[side] = device
        else:
            device = result.devices[side]
        allowed = choices(device)
        keys = dict(DEFAULT_KEYS[device])
        saved = entry.get("keys")
        if isinstance(saved, dict):
            for action in ACTIONS:
                name = saved.get(action)
                if isinstance(name, str) and name in allowed:
                    keys[action] = name
        result.mapping[side] = keys
    return result


def load(path: Path | None = None) -> GameKeys:
    """保存した設定(無い・読めなければ初期値)。"""
    path = path or settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GameKeys()
    return _from_json(data)


def save(game_keys: GameKeys, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(game_keys.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")

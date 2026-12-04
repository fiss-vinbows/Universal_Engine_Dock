"""キーボードからの中継: キーボードの入力を、仮想コントローラー(uedock/virtual_controller.py)のボタンに変えて送る。

2人目を手で操作するための機能。画面は標準プラグイン(plugins/virtual_controller)。

- キーボード全体のフック(低レベルのキーボードフック)で受け取る。フックは専用のスレッドで動かす
- 割り当てたキーはゲームに届かないように止める(1人目のキーボード操作と混ざらないように)
- ほかのプログラムが送ったキー(注入されたキー)は中継しない
- 前面のウィンドウがゲームの時だけ中継する(ほかのウィンドウで入力した文字を奪わないため)。
  ただし中継で押したボタンを離すキーは、前面がどこでも中継する(押したままにしないため)
- 送る権利は弱い権利で取る。ほかの機能が権利を取ると譲り、その間は中継しない(キーはそのまま通す)
- 1つのキーは、どちらか一方の側にだけ割り当てられる
- 設定は config/virtual_controller.json
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import virtual_controller as vc
from .paths import config_dir

OWNER = "keyboard_relay"  # 送る権利の名前

# 割り当てられるキー {仮想キーコード: 表示}
KEY_NAMES: dict[int, str] = {code: chr(code) for code in (*range(0x41, 0x5B), *range(0x30, 0x3A))}
KEY_NAMES.update({0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x20: "Space", 0x0D: "Enter", 0x09: "Tab",
                  0x08: "Backspace", 0xA0: "左Shift", 0xA1: "右Shift", 0xA2: "左Ctrl", 0xA3: "右Ctrl"})
KEY_NAMES.update({0x60 + n: f"テンキー{n}" for n in range(10)})
KEY_NAMES.update({0x6F + n: f"F{n}" for n in range(1, 13)})
# 記号は日本語配列のキーの表記
KEY_NAMES.update({0xBC: ",", 0xBE: ".", 0xBF: "/", 0xBA: ":", 0xBB: ";", 0xC0: "@", 0xDB: "[", 0xDD: "]"})

# 低レベルのフックは Shift・Ctrl を左右別のキーで受け取る(0x10・0x11 は来ない)

# 2P の既定の割り当て(キー → ボタン)。1P は割り当てなし(2P と重ならないように、利用者が決める)
DEFAULT_KEYS: dict[str, dict[int, str]] = {
    "1p": {},
    "2p": {
        ord("W"): "UP", ord("A"): "LEFT", ord("S"): "DOWN", ord("D"): "RIGHT",
        ord("J"): "A", ord("K"): "B", ord("U"): "LB", ord("I"): "RB",
    },
}


def settings_path() -> Path:
    return config_dir() / "virtual_controller.json"


@dataclass
class RelaySettings:
    """側ごとの中継のオン・オフと、キーの割り当て(仮想キーコード → ボタン名)。"""

    enabled: dict[str, bool] = field(default_factory=lambda: {side: False for side in vc.SIDES})
    keys: dict[str, dict[int, str]] = field(default_factory=lambda: {s: dict(k) for s, k in DEFAULT_KEYS.items()})

    def side_of(self, key: int) -> str | None:
        """そのキーを割り当てた側(無ければ None)。"""
        for side in vc.SIDES:
            if key in self.keys.get(side, {}):
                return side
        return None

    def assign(self, side: str, button: str, key: int | None) -> str | None:
        """その側のボタンにキーを割り当てる(None は外す)。割り当てられなければ理由を返す。

        同じ側でほかのボタンに割り当てていたキーは、そのボタンから外して付け替える。もう一方の側で使っているキーは断る。
        """
        if button not in vc.ASSIGNABLE_BUTTONS:
            return f"このボタンは割り当てられません: {button}"
        mapping = self.keys.setdefault(side, {})
        for k, b in list(mapping.items()):
            if b == button:
                del mapping[k]
        if key is None:
            return None
        other = self.side_of(key)
        if other is not None and other != side:
            return f"{KEY_NAMES.get(key, key)} は {other.upper()} で使っています"
        mapping[key] = button
        return None

    def key_for(self, side: str, button: str) -> int | None:
        for k, b in self.keys.get(side, {}).items():
            if b == button:
                return k
        return None


def load_settings(path: Path | None = None) -> RelaySettings:
    """設定を読む。無い・壊れている時は既定の値。"""
    path = path or settings_path()
    settings = RelaySettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    relay = data.get("relay", {}) if isinstance(data, dict) else {}
    entries = {side: relay.get(side) for side in vc.SIDES if isinstance(relay.get(side), dict)}
    # ファイルに割り当てがある側は、既定の割り当てを先に消す(既定のキーと重なると読めないため)
    for side, entry in entries.items():
        if isinstance(entry.get("keys"), dict):
            settings.keys[side] = {}
    for side, entry in entries.items():
        settings.enabled[side] = bool(entry.get("enabled", False))
        keys = entry.get("keys")
        if isinstance(keys, dict):
            for k, b in keys.items():
                try:
                    code = int(k)
                except ValueError:
                    continue
                # 知らないボタン・もう一方の側と重なるキーは読まない(手で書き換えた時)
                if b in vc.ASSIGNABLE_BUTTONS and settings.side_of(code) in (None, side):
                    settings.keys[side][code] = b
    return settings


def save_settings(settings: RelaySettings, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"relay": {side: {"enabled": settings.enabled.get(side, False),
                             "keys": {str(k): b for k, b in sorted(settings.keys.get(side, {}).items())}}
                      for side in vc.SIDES}}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class KeyRelay:
    """キーの出来事を受け取り、仮想コントローラーに送るかを決める(フックから呼ぶ。フックが無くても試せる)。

    hub: 仮想コントローラー
    is_game_foreground: 前面のウィンドウがゲームか
    on_change: 中継の状態(使用中など)が変わった時に呼ぶ(フックのスレッドから呼ぶ)
    """

    def __init__(self, settings: RelaySettings, hub: vc.ControllerHub | None = None,
                 is_game_foreground: Callable[[], bool] | None = None,
                 on_change: Callable[[], None] | None = None) -> None:
        self.settings = settings
        self.hub = hub or vc.hub()
        self.is_game_foreground = is_game_foreground or game_is_foreground
        self.on_change = on_change
        self._lock = threading.Lock()
        self._held: dict[int, tuple[str, str]] = {}  # 中継で押しているキー → (側, ボタン)
        self.busy: set[str] = set()  # ほかの機能が権利を持っていて、中継していない側
        self.error = ""  # 最後に送れなかった理由

    def sides(self) -> list[str]:
        return [side for side in vc.SIDES if self.settings.enabled.get(side) and self.settings.keys.get(side)]

    def start(self) -> None:
        """中継する側の送る権利を(弱い権利で)取る。取れない側は使用中にする。"""
        for side in self.sides():
            self._take(side)

    def stop(self) -> None:
        """押しているボタンを離して、送る権利を返す。"""
        with self._lock:
            self._held.clear()
        for side in vc.SIDES:
            self.hub.release_owner(side, OWNER)
        self.busy.clear()

    def _take(self, side: str) -> bool:
        if self.hub.acquire(side, OWNER, weak=True, on_lost=lambda s=side: self._lost(s)):
            self.busy.discard(side)
            return True
        self.busy.add(side)
        return False

    def _lost(self, side: str) -> None:
        """ほかの機能に権利を譲った(ボタンは仮想コントローラーの方で離している)。"""
        with self._lock:
            for key, (s, _b) in list(self._held.items()):
                if s == side:
                    del self._held[key]
        self.busy.add(side)
        self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    def handle(self, key: int, down: bool, injected: bool) -> bool:
        """キーの出来事を1つ処理する。ゲームに届かないように止める時は True。"""
        if injected:
            return False
        with self._lock:
            held = self._held.get(key)
        if not down and held is not None:
            # 中継で押したボタンは、前面がどこでも離す
            with self._lock:
                self._held.pop(key, None)
            self._send(held[0], held[1], False)
            return True
        side = self.settings.side_of(key)
        if side is None or not self.settings.enabled.get(side):
            return False
        if not self.is_game_foreground():
            return False
        if self.hub.owner(side) != OWNER and not self._take(side):
            self._changed()
            return False  # ほかの機能が使用中。キーはそのまま通す
        button = self.settings.keys[side][key]
        if down:
            if held is not None:
                return True  # 押し続けた時の繰り返し
            if not self._send(side, button, True):
                return False  # 送れなければキーはそのまま通す(効かないキーにしない)
            with self._lock:
                self._held[key] = (side, button)
            return True
        return True  # 中継で押していないキーを離した(前面が変わる前に押したなど)。止めるだけ

    def _send(self, side: str, button: str, down: bool) -> bool:
        try:
            (self.hub.press if down else self.hub.release)(side, button, OWNER)
        except vc.VirtualControllerError as exc:
            self.error = str(exc)
            self._changed()
            return False
        if self.error:
            self.error = ""
            self._changed()
        return True


# ---- 前面のウィンドウ(Windows だけ) ----

_foreground_cache: dict[int, bool] = {}


def game_is_foreground() -> bool:
    """前面のウィンドウがゲームか(ゲームのウィンドウの見つけ方は uedock/capture/game_window.py と同じ)。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    from .capture.game_window import _exe_name, is_game_window, load_saved_window

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    cache_key = hash((int(hwnd), buf.value))
    if cache_key in _foreground_cache:  # フックの中なので、同じウィンドウは調べ直さない
        return _foreground_cache[cache_key]
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        exe = _exe_name(pid.value)
    except OSError:
        exe = ""
    result = is_game_window(buf.value, exe, load_saved_window())
    if len(_foreground_cache) > 64:
        _foreground_cache.clear()
    _foreground_cache[cache_key] = result
    return result


# ---- キーボードのフック(Windows だけ) ----

WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10


class KeyboardHook:
    """低レベルのキーボードフック。専用のスレッドでフックを付け、メッセージを回す。

    handler(仮想キーコード, 押したか, 注入されたか) が True を返したキーは、ゲーム(ほかのプログラム)に届かない。
    """

    def __init__(self, handler: Callable[[int, bool, bool], bool]) -> None:
        self.handler = handler
        self.error = ""
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """フックを付ける。付けられなければ False(理由は error)。"""
        if sys.platform != "win32":
            self.error = "Windows でしか使えません"
            return False
        if self.running:
            return True
        self.error = ""
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="key_relay_hook", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self.running and not self.error

    def stop(self) -> None:
        """フックを外す。"""
        if not self.running:
            return
        import ctypes

        ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(2.0)
        self._thread = None

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hook_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, hook_proc, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self._thread_id = kernel32.GetCurrentThreadId()
        hook = None

        def proc(code, wparam, lparam):  # noqa: ANN001, ANN202
            # 例外を外に出さない(フックが外れたり、キー入力が止まったりしないように)
            try:
                if code == HC_ACTION and wparam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                    info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    if self.handler(int(info.vkCode), down, bool(info.flags & LLKHF_INJECTED)):
                        return 1
            except Exception:  # noqa: BLE001
                pass
            return user32.CallNextHookEx(hook, code, wparam, lparam)

        callback = hook_proc(proc)  # 参照を持ち続ける(消えるとフックの中で落ちる)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, callback, kernel32.GetModuleHandleW(None), 0)
        if not hook:
            self.error = f"キーボードのフックを付けられません(エラー {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(hook)
            del callback


class RelayService:
    """中継を動かす(設定・フック・KeyRelay をまとめる)。中継する側が1つも無ければフックを付けない。"""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.on_change = on_change
        self.relay: KeyRelay | None = None
        self.hook: KeyboardHook | None = None
        self.error = ""

    @property
    def running(self) -> bool:
        return self.relay is not None

    def busy_sides(self) -> set[str]:
        return set(self.relay.busy) if self.relay else set()

    def last_error(self) -> str:
        if self.error:
            return self.error
        return self.relay.error if self.relay else ""

    def apply(self, settings: RelaySettings) -> None:
        """設定に合わせて動かし直す。"""
        self.stop()
        self.error = ""
        relay = KeyRelay(settings, on_change=self.on_change)
        if not relay.sides():
            return
        if vc.hub().status() != vc.STATUS_OK:
            self.error = vc.STATUS_TEXT.get(vc.hub().status(), "")
            return
        hook = KeyboardHook(relay.handle)
        relay.start()
        if not hook.start():
            relay.stop()
            self.error = hook.error
            return
        self.relay, self.hook = relay, hook

    def stop(self) -> None:
        if self.hook is not None:
            self.hook.stop()
            self.hook = None
        if self.relay is not None:
            self.relay.stop()
            self.relay = None

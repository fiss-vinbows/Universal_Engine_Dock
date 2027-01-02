"""画面の一部の撮影(DXGI Desktop Duplication)を Rust 製の screen_capture.dll(native/screen-capture/)で行う。

NativeOutput は dxgi_capture._Output と同じ使い方で、同じ画素を返す。1つのディスプレイには1つのプロセスに1つしか作れないので、
直接は使わず、DesktopDuplicationGrabber(make=NativeOutput) として、録画などと分け合って使う。
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path

import numpy as np

from uedock.engine_registry import bundled_engine
from uedock.paths import app_root

# 配布物では engines/screen-capture/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
CAPTURE_DLL = bundled_engine(
    "screen-capture/screen_capture.dll", app_root() / "native" / "screen-capture" / "target" / "release" / "screen_capture.dll"
)
VERSION = 2  # native/screen-capture/src/lib.rs の VERSION と同じ値。違う(古い)DLL は使わない


def load(path: Path) -> ctypes.CDLL | None:
    """DLL を読み込む。無い・読み込めない・版が違う時は None。"""
    try:
        dll = ctypes.CDLL(str(path))
        dll.screen_capture_version.restype = ctypes.c_uint32
        if dll.screen_capture_version() != VERSION:
            return None
        ptr, area = ctypes.c_void_p, [ctypes.c_int32, ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint32]
        dll.screen_capture_open.argtypes = [*area, ptr]
        dll.screen_capture_grab.argtypes = [ptr, *area, ctypes.c_int32, ptr]
        dll.screen_capture_update.argtypes = [ptr]
        dll.screen_capture_frames.argtypes = [ptr]
        dll.screen_capture_frames.restype = ctypes.c_uint64
        dll.screen_capture_close.argtypes = [ptr]
        dll.screen_capture_close.restype = None
    except (OSError, AttributeError):
        return None
    return dll


@lru_cache(maxsize=1)
def _dll() -> ctypes.CDLL | None:
    return load(CAPTURE_DLL)


def available() -> bool:
    """Rust 版を使えるか。"""
    return _dll() is not None


def _check(code: int) -> None:
    if code:
        raise ctypes.WinError(code)


class NativeOutput:
    """1つのディスプレイの Desktop Duplication(Rust 版)。取れない時は OSError。

    画面の大きさが変わった等で取れなくなった時は、次に取る時に DLL が作り直す。"""

    def __init__(self, _adapter: object, _output: object, rect: tuple[int, int, int, int]) -> None:
        self.rect = rect  # 左, 上, 右, 下
        self._handle = ctypes.c_void_p()
        dll = _dll()
        if dll is None:
            raise OSError("screen_capture.dll を使えません")
        self._library = dll
        left, top, right, bottom = rect
        _check(dll.screen_capture_open(left, top, right - left, bottom - top, ctypes.byref(self._handle)))

    @property
    def new_frames(self) -> int:
        """届いた新しい画面の絵の数。"""
        return self._library.screen_capture_frames(self._handle)

    def update(self) -> None:
        """新しい絵が届いていれば受け取る(待たない)。"""
        _check(self._library.screen_capture_update(self._handle))

    def grab(self, area: tuple[int, int, int, int], rgb: bool = False) -> np.ndarray:
        """area(左, 上, 幅, 高さ。仮想画面の物理ピクセル)を BGR(rgb=True なら RGB)で返す。"""
        left, top, width, height = area
        frame = np.empty((height, width, 3), np.uint8)
        _check(self._library.screen_capture_grab(self._handle, left, top, width, height, rgb, frame.ctypes.data))
        return frame

    def close(self) -> None:
        handle, self._handle = self._handle, ctypes.c_void_p()
        self._library.screen_capture_close(handle)

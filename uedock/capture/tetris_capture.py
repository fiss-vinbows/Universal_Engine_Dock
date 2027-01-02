"""テトリスの読み取り用の画面の撮影。DXGI Desktop Duplication(Rust 版)で取り、取れない時は mss(GDI)で取る。

mss は 2560×1440 の画面のテトリスの範囲で1回約12ミリ秒かかる(ほとんどが待ち)。DXGI なら約1ミリ秒で、画素は同じ。
Direct3D で描く窓の変化に周回が気づくまでの時間は、mss より約6ミリ秒短い(100Hz の画面で、中央 31 → 25ミリ秒)。
"""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from . import dxgi_native
from .dxgi_capture import DesktopDuplicationGrabber
from .screen_capture import CaptureRegion, ScreenCapture

DXGI_RETRY_SEC = 2.0  # DXGI で取れなかった後、mss で取り続ける時間


def _grabber() -> DesktopDuplicationGrabber:
    """Rust 版を使う。DLL が無い時は Python 版。"""
    return DesktopDuplicationGrabber(dxgi_native.NativeOutput if dxgi_native.available() else None)


class TetrisCapture:
    """ScreenCapture と同じ使い方(grab・last_grab_ms・close)。使うスレッドの中で作り、そのスレッドだけで使う。

    mss は最初に作っておく。作るのに1秒以上かかることがあり、対局の途中で DXGI が取れなくなった時に止まらないため。"""

    def __init__(
        self,
        make_grabber: Callable[[], DesktopDuplicationGrabber] = _grabber,
        make_mss: Callable[[], ScreenCapture] = ScreenCapture,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._mss = make_mss()
        self._make_grabber = make_grabber
        self._clock = clock
        self._grabber: DesktopDuplicationGrabber | None = None
        self._retry_at = 0.0
        self.last_grab_ms = 0.0  # 直近の取得にかかった時間(ms)
        self.method = ""  # 直近の取得の方法(記録用)

    def grab(self, region: CaptureRegion) -> np.ndarray:
        """指定領域を RGB 順の numpy 配列 (height, width, 3) で返す。"""
        started = time.perf_counter()
        frame = self._grab_dxgi(region) if self._clock() >= self._retry_at else None
        if frame is None:
            frame = self._mss.grab(region)
        self.last_grab_ms = (time.perf_counter() - started) * 1000
        return frame

    def _grab_dxgi(self, region: CaptureRegion) -> np.ndarray | None:
        try:
            if self._grabber is None:
                self._grabber = self._make_grabber()
            frame = self._grabber.grab_rgb((region.left, region.top, region.width, region.height))
        except Exception as exc:  # noqa: BLE001  DXGI が使えない PC・状態。mss で取る
            self.method = f"mss(DXGI で取れない: {exc})"
            self._retry_at = self._clock() + DXGI_RETRY_SEC
            self._close_grabber()  # ディスプレイの並びが変わっていても、次は探す所からやり直す
            return None
        self.method = "DXGI(Rust)" if self._grabber.uses(dxgi_native.NativeOutput) else "DXGI(Python)"
        return frame

    def _close_grabber(self) -> None:
        if self._grabber is not None:
            self._grabber.close()
            self._grabber = None

    def close(self) -> None:
        self._close_grabber()
        self._mss.close()

    def __enter__(self) -> TetrisCapture:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

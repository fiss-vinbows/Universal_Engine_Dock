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

# 新しい絵を待つ長さの上限。画面が止まっていても、思考エンジンの答えを受け取るために周回は続ける(60fps の1枚分)
NEW_FRAME_TIMEOUT_SEC = 0.016
NEW_FRAME_POLL_SEC = 0.001  # 届いたかを見る間隔
MSS_REST_SEC = 0.008  # mss で取っている時の休み(新しい絵が届いたかは分からない)
DXGI_RETRY_SEC = 2.0  # DXGI で取れなかった後、mss で取り続ける時間


def _grabber() -> DesktopDuplicationGrabber:
    """Rust 版を使う。DLL が無い時は Python 版。"""
    return DesktopDuplicationGrabber(dxgi_native.NativeOutput if dxgi_native.available() else None)


class TetrisCapture:
    """ScreenCapture と同じ使い方(grab・last_grab_ms・close)に、wait_new_frame を足した物。使うスレッドの中で作り、そのスレッドだけで使う。

    mss は最初に作っておく。作るのに1秒以上かかることがあり、対局の途中で DXGI が取れなくなった時に止まらないため。"""

    def __init__(
        self,
        make_grabber: Callable[[], DesktopDuplicationGrabber] = _grabber,
        make_mss: Callable[[], ScreenCapture] = ScreenCapture,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._mss = make_mss()
        self._make_grabber = make_grabber
        self._clock = clock
        self._sleep = sleep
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

    def wait_new_frame(self) -> None:
        """前に撮った後の、画面の新しい絵が届くまで休む。長くても NEW_FRAME_TIMEOUT_SEC。

        決まった長さを休むより早く気づき、同じ絵を2回読まない。待つ間も少しずつ休むので、撮影を分け合っている録画を止めない。"""
        if self._grabber is None:
            self._sleep(MSS_REST_SEC)
            return
        deadline = self._clock() + NEW_FRAME_TIMEOUT_SEC
        try:
            while True:
                self._sleep(NEW_FRAME_POLL_SEC)  # 届いていても1回は休む(ほかのスレッドに譲る)
                if self._grabber.has_new_frame() or self._clock() >= deadline:
                    return
        except OSError:
            return  # 取れなくなった。次の grab が作り直すか、mss に替える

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

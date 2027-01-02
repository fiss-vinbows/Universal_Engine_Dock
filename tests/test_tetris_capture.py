"""テトリスの画面の撮影(tetris_capture.py・dxgi_native.py・native/screen-capture)のテスト。"""

from __future__ import annotations

import ctypes
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from uedock.capture import dxgi_capture, dxgi_native
from uedock.capture.dxgi_capture import DesktopDuplicationGrabber
from uedock.capture.screen_capture import CaptureRegion, ScreenCapture
from uedock.capture.tetris_capture import DXGI_RETRY_SEC, TetrisCapture

REGION = CaptureRegion(10, 20, 4, 2)


class FakeGrabber:
    """撮影の代わり。fail の間は取れない。"""

    def __init__(self) -> None:
        self.fail = False
        self.areas: list[tuple[int, int, int, int]] = []
        self.closed = 0

    def grab_rgb(self, area):  # noqa: ANN001, ANN201
        if self.fail:
            raise OSError("取れない")
        self.areas.append(area)
        return np.full((area[3], area[2], 3), 1, np.uint8)

    def uses(self, _kind) -> bool:  # noqa: ANN001
        return True

    def close(self) -> None:
        self.closed += 1


class FakeMss:
    def __init__(self) -> None:
        self.grabs = 0
        self.closed = False

    def grab(self, region):  # noqa: ANN001, ANN201
        self.grabs += 1
        return np.full((region.height, region.width, 3), 2, np.uint8)

    def close(self) -> None:
        self.closed = True


class TestTetrisCapture(unittest.TestCase):
    def setUp(self) -> None:
        self.grabber, self.mss, self.now = FakeGrabber(), FakeMss(), 100.0
        self.capture = TetrisCapture(lambda: self.grabber, lambda: self.mss, lambda: self.now)

    def test_uses_dxgi(self) -> None:
        frame = self.capture.grab(REGION)
        self.assertEqual((frame.shape, int(frame[0, 0, 0])), ((2, 4, 3), 1))
        self.assertEqual(self.grabber.areas, [(10, 20, 4, 2)])
        self.assertEqual((self.capture.method, self.mss.grabs), ("DXGI(Rust)", 0))

    def test_falls_back_to_mss_and_retries(self) -> None:
        self.grabber.fail = True
        self.assertEqual(int(self.capture.grab(REGION)[0, 0, 0]), 2)
        self.assertIn("mss", self.capture.method)
        self.assertEqual(self.grabber.closed, 1, "取れなくなった物を持ち続けている")
        self.grabber.fail = False
        self.now += DXGI_RETRY_SEC - 0.1
        self.assertEqual(int(self.capture.grab(REGION)[0, 0, 0]), 2, "待たずに DXGI を試した")
        self.now += 0.2
        self.assertEqual(int(self.capture.grab(REGION)[0, 0, 0]), 1, "DXGI に戻らない")
        self.assertEqual(self.capture.method, "DXGI(Rust)")

    def test_close(self) -> None:
        self.capture.grab(REGION)
        self.capture.close()
        self.assertEqual((self.grabber.closed, self.mss.closed), (1, True))


class TestSharing(unittest.TestCase):
    """Rust 版と Python 版は、1つのディスプレイに同時には作れない。先に作られた方を分け合う。"""

    def test_first_one_is_shared(self) -> None:
        rect, made = (0, 0, 100, 100), []

        def maker(name):  # noqa: ANN001, ANN202
            class Output:
                def __init__(self, _adapter, _output, r) -> None:  # noqa: ANN001
                    self.rect = r
                    made.append(name)

                def grab(self, _area, rgb=False):  # noqa: ANN001, ANN201
                    return name, rgb

                def close(self) -> None:
                    pass

            return Output

        python, rust = maker("Python"), maker("Rust")
        null = ctypes.c_void_p()
        with mock.patch.object(dxgi_capture, "_Output", python), \
                mock.patch.object(dxgi_capture, "_outputs", lambda: [(null, null, rect)]):
            recording, tetris = DesktopDuplicationGrabber(), DesktopDuplicationGrabber(rust)
            for first, second, name in ((recording, tetris, "Python"), (tetris, recording, "Rust")):
                made.clear()
                for grabber in (first, second):
                    self.assertEqual(grabber.grab((0, 0, 9, 9)), (name, False))
                self.assertEqual(tetris.grab_rgb((0, 0, 9, 9)), (name, True))
                self.assertEqual(tetris.uses(rust), name == "Rust")
                first.close()
                self.assertEqual(second.grab((0, 0, 9, 9)), (name, False), "先に使い終えた方が、もう一方の分まで片付けた")
                second.close()
                self.assertEqual(made, [name])


class TestNative(unittest.TestCase):
    def test_missing_dll(self) -> None:
        self.assertIsNone(dxgi_native.load(Path("no_such_folder/screen_capture.dll")))

    def _grabber(self, make=None):  # noqa: ANN001, ANN202
        """今の画面を撮れる物。撮れない環境(リモートデスクトップ等)では飛ばす。"""
        try:
            ScreenCapture().close()  # 実際の座標を使うプロセスにする(TetrisCapture も mss を先に作る)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"画面を取得できない: {exc}")
        grabber = DesktopDuplicationGrabber(make)
        self.addCleanup(grabber.close)
        try:
            grabber.grab((0, 0, 8, 8))
        except OSError as exc:
            self.skipTest(f"Desktop Duplication が使えない: {exc}")
        return grabber

    @unittest.skipUnless(dxgi_native.available(), "screen_capture.dll が未ビルド(native/screen-capture で cargo build --release)")
    def test_same_pixels_as_the_python_version(self) -> None:
        area = (3, 5, 321, 181)  # 半端な位置と大きさ(行の終わりの余りを読み違えると崩れる)
        for _ in range(20):  # 画面が止まっている間に、Python → Rust → Python の順に撮れるまで
            shots = []
            for make in (None, dxgi_native.NativeOutput, None):
                grabber = self._grabber(make)
                shots.append(grabber.grab(area))
                if make is not None:
                    self.assertTrue(grabber.uses(dxgi_native.NativeOutput))
                    rgb = grabber.grab_rgb(area)
                grabber.close()
            if np.array_equal(shots[0], shots[2]) and np.array_equal(shots[1], rgb[:, :, ::-1]):
                np.testing.assert_array_equal(shots[1], shots[0])
                return
        self.skipTest("画面が動き続けていて比べられない")

    @unittest.skipUnless(dxgi_native.available(), "screen_capture.dll が未ビルド")
    def test_bad_areas_are_errors(self) -> None:
        grabber = self._grabber(dxgi_native.NativeOutput)
        output = grabber._output
        right, bottom = output.rect[2:]
        for area in ((right - 5, 0, 10, 10), (0, bottom - 5, 10, 10), (output.rect[0] - 5, 0, 10, 10), (0, 0, 0, 10)):
            with self.subTest(area=area), self.assertRaises(OSError):
                output.grab(area)
        self.assertEqual(output.grab((0, 0, 8, 8)).shape, (8, 8, 3), "間違った範囲の後に撮れない")


if __name__ == "__main__":
    unittest.main()

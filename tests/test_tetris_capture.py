"""テトリスの画面の撮影(tetris_capture.py・dxgi_native.py・native/screen-capture)のテスト。"""

from __future__ import annotations

import ctypes
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from uedock.capture import dxgi_capture, dxgi_native
from uedock.capture.dxgi_capture import DesktopDuplicationGrabber
from uedock.capture.screen_capture import CaptureRegion, ScreenCapture
from uedock.capture.tetris_capture import DXGI_RETRY_SEC, MSS_REST_SEC, NEW_FRAME_TIMEOUT_SEC, TetrisCapture

REGION = CaptureRegion(10, 20, 4, 2)


class FakeGrabber:
    """撮影の代わり。fail の間は取れない。"""

    def __init__(self) -> None:
        self.fail = False
        self.areas: list[tuple[int, int, int, int]] = []
        self.closed = 0
        self.new_after = 0  # 何回目に見た時に、新しい絵が届いているか(0 は届かない)
        self.looks = 0

    def has_new_frame(self) -> bool:
        if self.fail:
            raise OSError("取れない")
        self.looks += 1
        return self.looks == self.new_after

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
        self.capture = TetrisCapture(lambda: self.grabber, lambda: self.mss, lambda: self.now, self._sleep)
        self.slept = 0.0

    def _sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds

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

    def test_waits_for_a_new_frame(self) -> None:
        self.capture.grab(REGION)
        self.grabber.new_after = 3
        self.capture.wait_new_frame()
        self.assertEqual(self.grabber.looks, 3, "新しい絵が届いたのに待ち続けた")
        self.assertLess(self.slept, 0.005)

    def test_does_not_wait_forever_on_a_still_screen(self) -> None:
        self.capture.grab(REGION)
        self.capture.wait_new_frame()
        self.assertAlmostEqual(self.slept, NEW_FRAME_TIMEOUT_SEC, delta=0.002)

    def test_rests_a_fixed_time_with_mss(self) -> None:
        self.grabber.fail = True
        self.capture.grab(REGION)
        self.capture.wait_new_frame()
        self.assertEqual((self.slept, self.grabber.looks), (MSS_REST_SEC, 0))

    def test_lost_while_waiting(self) -> None:
        self.capture.grab(REGION)
        self.grabber.fail = True
        self.capture.wait_new_frame()  # 例外を出さず、次の撮影で mss に替わる
        self.assertEqual(int(self.capture.grab(REGION)[0, 0, 0]), 2)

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
                    self.new_frames = 0
                    self.arrived = False
                    made.append(name)

                def update(self) -> None:
                    self.new_frames += self.arrived
                    self.arrived = False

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
                self.assertFalse(tetris.has_new_frame())
                tetris._output.arrived = True
                recording._output.update()  # 録画が先に受け取った絵も、テトリスの側で「届いた」と分かる
                self.assertTrue(tetris.has_new_frame())
                tetris.grab_rgb((0, 0, 9, 9))
                self.assertFalse(tetris.has_new_frame())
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

    def test_counts_new_frames(self) -> None:
        """画面を変えると、届いた絵の数が増える(Rust 版と Python 版の両方)。"""
        import tkinter

        root = tkinter.Tk()
        self.addCleanup(root.destroy)
        root.overrideredirect(True)
        root.geometry("30x30+0+0")
        root.attributes("-topmost", True)
        for make in (None, dxgi_native.NativeOutput) if dxgi_native.available() else (None,):
            with self.subTest(make=make):
                grabber = self._grabber(make)
                grabber.grab_rgb((0, 0, 8, 8))
                seen = False
                for i in range(100):
                    root.configure(bg=("red", "blue")[i % 2])
                    root.update()
                    time.sleep(0.005)
                    seen = seen or grabber.has_new_frame()
                self.assertTrue(seen, "画面が変わったのに気づかない")
                grabber.grab_rgb((0, 0, 8, 8))
                self.assertEqual(grabber._seen, grabber._output.new_frames)
                grabber.close()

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

"""支援モードの録画(uedock/recording.py)のテスト。画面は出さずに動かす。"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation as isolation  # noqa: E402
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from uedock import recording  # noqa: E402
from uedock.capture.game_window import GameWindow  # noqa: E402
from uedock.recording import (  # noqa: E402
    AssistRecorder,
    OverlayLayer,
    RecorderThread,
    ScreenGrabber,
    frames_due,
    RecordingSettings,
    load_enabled,
    load_settings,
    open_writer,
    recording_path,
    save_enabled,
    save_settings,
)

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


class FakeWriter:
    def __init__(self) -> None:
        self.frames: list[np.ndarray] = []  # 続ける数だけ並べた絵
        self.samples = 0  # 書いた回数
        self.released = False

    def write(self, frame: np.ndarray, repeat: int = 1) -> None:
        self.samples += 1
        self.frames.extend([frame.copy()] * repeat)

    def release(self) -> None:
        self.released = True


def overlay_image(size: tuple[int, int], rect: tuple[int, int, int, int], color: QtGui.QColor) -> QtGui.QImage:
    image = QtGui.QImage(size[0], size[1], QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    painter.fillRect(QtCore.QRect(*rect), color)
    painter.end()
    return image


class TestHelpers(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def test_frames_due_follows_the_clock(self) -> None:
        self.assertEqual(frames_due(0.0, 30, 0), 1)
        self.assertEqual(frames_due(0.0, 30, 1), 0)
        self.assertEqual(frames_due(1.0, 30, 1), 30, "遅れた分を続けて書かない")
        self.assertEqual(frames_due(1.0, 30, 40), 0)

    def test_resize_interpolation(self) -> None:
        self.assertEqual(recording.resize_interpolation(2560, 1920), cv2.INTER_LINEAR)
        self.assertEqual(recording.resize_interpolation(2560, 1280), cv2.INTER_LINEAR)
        self.assertEqual(recording.resize_interpolation(3840, 1280), cv2.INTER_AREA, "3分の1に縮める時に線が欠ける")

    def test_recording_path_is_unique(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 11, 28, 9, 30, 5)
            first = recording_path(Path(tmp), now)
            self.assertEqual(first.name, "recording_20261128_093005.mp4")
            first.write_bytes(b"x")
            self.assertEqual(recording_path(Path(tmp), now).name, "recording_20261128_093005_2.mp4")

    def test_enabled_is_saved(self) -> None:
        self.assertFalse(load_enabled())
        save_enabled(True)
        self.assertTrue(load_enabled())
        save_enabled(False)
        self.assertFalse(load_enabled())

    def test_settings_are_saved_with_the_switch(self) -> None:
        self.assertEqual(load_settings(), RecordingSettings(30, 1080, "standard"))
        save_enabled(True)
        save_settings(RecordingSettings(60, 1440, "low"))
        self.assertEqual(load_settings(), RecordingSettings(60, 1440, "low"))
        self.assertTrue(load_enabled(), "設定を保存したら切り替えが消えた")
        save_enabled(False)
        self.assertEqual(load_settings(), RecordingSettings(60, 1440, "low"), "切り替えを保存したら設定が消えた")

    def test_unknown_settings_fall_back(self) -> None:
        settings = RecordingSettings.from_dict({"fps": 144, "height": "big", "quality": "ultra"})
        self.assertEqual(settings, RecordingSettings())
        self.assertEqual(RecordingSettings.from_dict(None), RecordingSettings())

    def test_bitrate_and_size(self) -> None:
        standard = RecordingSettings()
        self.assertEqual((standard.size, standard.bitrate), ((1920, 1080), recording.RECORD_BITRATE))
        self.assertAlmostEqual(standard.mb_per_minute, 45.0)
        self.assertEqual(RecordingSettings(height=720).size, (1280, 720))
        self.assertEqual(RecordingSettings(height=1440).size, (2560, 1440))
        self.assertEqual(RecordingSettings(quality="high").bitrate, 2 * standard.bitrate)
        self.assertLess(RecordingSettings(fps=60).bitrate, 2 * standard.bitrate, "枚数を倍にしてデータ量も倍にした")
        self.assertGreater(RecordingSettings(fps=60).bitrate, standard.bitrate)
        self.assertGreaterEqual(RecordingSettings(15, 720, "low").bitrate, recording.MIN_BITRATE)
        self.assertEqual(RecordingSettings(60, 1440, "high").label(), "1440p・60fps・画質 高め")

    def test_settings_dialog(self) -> None:
        from uedock.ui.recording_dialog import RecordingSettingsDialog

        dialog = RecordingSettingsDialog(RecordingSettings(15, 720, "low"), recording=True)
        self.assertEqual(dialog.settings(), RecordingSettings(15, 720, "low"))
        self.assertIn("今の録画", dialog.note_label.text())
        dialog.fps_combo.setCurrentIndex(dialog.fps_combo.findData(60))
        dialog.quality_combo.setCurrentIndex(dialog.quality_combo.findData("high"))
        expected = RecordingSettings(60, 720, "high")
        self.assertEqual(dialog.settings(), expected)
        self.assertIn(f"約{expected.mb_per_minute:.0f}MB", dialog.estimate_label.text(), "目安が変わらない")


class TestOverlayLayer(unittest.TestCase):
    def test_transparent_image_is_nothing(self) -> None:
        self.assertIsNone(OverlayLayer.from_image(overlay_image((64, 36), (0, 0, 0, 0), QtGui.QColor(0, 0, 0, 0))))

    def test_only_the_drawn_part_is_blended(self) -> None:
        # 半透明の黒(情報パネルの下地)と、不透明の赤(ドット)
        image = overlay_image((64, 36), (10, 5, 20, 10), QtGui.QColor(0, 0, 0, 128))
        painter = QtGui.QPainter(image)
        painter.fillRect(QtCore.QRect(40, 20, 4, 4), QtGui.QColor(255, 0, 0))
        painter.end()
        layer = OverlayLayer.from_image(image)
        self.assertEqual((layer.x, layer.y, layer.alpha.shape), (10, 5, (19, 34)))
        frame = np.full((36, 64, 3), 200, np.uint8)
        layer.blend(frame)
        self.assertEqual(frame[0, 0].tolist(), [200, 200, 200], "表示の無い所が変わった")
        self.assertTrue(all(abs(int(v) - 100) <= 2 for v in frame[8, 15]), f"半透明の黒が混ざらない: {frame[8, 15]}")
        self.assertEqual(frame[21, 41].tolist(), [0, 0, 255], "不透明の赤(BGR)にならない")


class TestRecorderThread(unittest.TestCase):
    def test_writes_frames_at_the_real_pace_with_overlay(self) -> None:
        writer = FakeWriter()
        clock = [0.0]
        grabbed: list[tuple[int, int, int, int]] = []

        def grab_factory():  # noqa: ANN202
            def grab(area):  # noqa: ANN001, ANN202
                grabbed.append(area)
                clock[0] += 0.1  # 1回録るのに 0.1 秒かかる(30fps より遅い)
                return np.full((area[3], area[2], 3), 50, np.uint8)
            return grab

        thread = RecorderThread(writer, (0, 0, 32, 18), fps=30, size=(64, 36), grab_factory=grab_factory,
                                clock=lambda: clock[0])
        thread.set_overlay(OverlayLayer.from_image(overlay_image((64, 36), (0, 0, 8, 8), QtGui.QColor(255, 255, 255))))
        thread.start()
        deadline = time.monotonic() + 5
        while len(writer.frames) < 30 and time.monotonic() < deadline:
            time.sleep(0.01)
        thread.stop()
        self.assertTrue(writer.released)
        self.assertEqual(thread.error, "")
        # 遅れた分は同じ絵を長く出すので、フレームの数は録った回数より多く、時間に合う(0.1 秒で 3 フレーム)
        self.assertEqual(writer.samples, len(grabbed), "同じ絵を何度も書き出した")
        self.assertGreater(len(writer.frames), len(grabbed))
        self.assertLessEqual(abs(len(writer.frames) - round(clock[0] * 30)), 4)
        frame = writer.frames[-1]
        self.assertEqual(frame.shape, (36, 64, 3), "動画の大きさに縮め・広げていない")
        self.assertEqual(frame[2, 2].tolist(), [255, 255, 255], "表示が重なっていない")
        self.assertEqual(frame[30, 60].tolist(), [50, 50, 50])

    def test_failed_grab_keeps_the_last_picture(self) -> None:
        writer = FakeWriter()
        calls = [0]

        def grab_factory():  # noqa: ANN202
            def grab(area):  # noqa: ANN001, ANN202
                calls[0] += 1
                if calls[0] > 1:
                    raise OSError("画面の外")
                return np.full((area[3], area[2], 3), 80, np.uint8)
            return grab

        thread = RecorderThread(writer, (0, 0, 64, 36), fps=30, size=(64, 36), grab_factory=grab_factory)
        thread.start()
        deadline = time.monotonic() + 5
        while len(writer.frames) < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        thread.stop()
        self.assertGreater(thread.failed_grabs, 0)
        self.assertEqual(writer.frames[-1][0, 0].tolist(), [80, 80, 80])


class FakeDxgi:
    def __init__(self, fail: list[bool]) -> None:
        self.fail = fail  # 先頭から順に、その回が失敗するか
        self.closed = False

    def grab(self, area):  # noqa: ANN001, ANN201
        if self.fail and self.fail.pop(0):
            raise OSError("DXGI_ERROR_ACCESS_LOST")
        return np.full((area[3], area[2], 3), 1, np.uint8)

    def close(self) -> None:
        self.closed = True


class TestScreenGrabber(unittest.TestCase):
    def make(self, fail: list[bool], clock: list[float]) -> tuple[ScreenGrabber, FakeDxgi]:
        dxgi = FakeDxgi(fail)
        grabber = ScreenGrabber(dxgi_factory=lambda: dxgi,
                                mss_factory=lambda: (lambda a: np.full((a[3], a[2], 3), 2, np.uint8)),
                                clock=lambda: clock[0])
        return grabber, dxgi

    def test_uses_dxgi_first(self) -> None:
        grabber, dxgi = self.make([], [0.0])
        self.assertEqual(grabber((0, 0, 4, 2))[0, 0, 0], 1)
        self.assertEqual((grabber.dxgi_grabs, grabber.mss_grabs), (1, 0))
        grabber.close()
        self.assertTrue(dxgi.closed)

    def test_falls_back_to_mss_and_retries_later(self) -> None:
        clock = [0.0]
        grabber, _ = self.make([True], clock)
        self.assertEqual(grabber((0, 0, 4, 2))[0, 0, 0], 2, "DXGI が失敗した時に mss で取らない")
        clock[0] = recording.DXGI_RETRY_SEC / 2
        self.assertEqual(grabber((0, 0, 4, 2))[0, 0, 0], 2, "失敗の直後に DXGI を試し続ける")
        clock[0] = recording.DXGI_RETRY_SEC + 0.1
        self.assertEqual(grabber((0, 0, 4, 2))[0, 0, 0], 1, "時間が経っても DXGI に戻らない")
        self.assertEqual((grabber.dxgi_grabs, grabber.mss_grabs), (1, 2))

    def test_without_dxgi(self) -> None:
        grabber = ScreenGrabber(dxgi_factory=None, mss_factory=lambda: (lambda a: np.zeros((a[3], a[2], 3), np.uint8)))
        grabber((0, 0, 4, 2))
        self.assertEqual(grabber.mss_grabs, 1)

    def test_recorder_thread_closes_the_grabber(self) -> None:
        closed = []

        class Grab:
            def __call__(self, area):  # noqa: ANN001, ANN204
                return np.zeros((area[3], area[2], 3), np.uint8)

            def close(self) -> None:
                closed.append(True)

        writer = FakeWriter()
        thread = RecorderThread(writer, (0, 0, 8, 8), fps=30, size=(8, 8), grab_factory=Grab)
        thread.start()
        deadline = time.monotonic() + 5
        while not writer.frames and time.monotonic() < deadline:
            time.sleep(0.01)
        thread.stop()
        self.assertEqual(closed, [True], "DXGI の取得を閉じていない")


class TestAssistRecorder(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def make(self, window: GameWindow | None, **kwargs) -> tuple[AssistRecorder, list]:  # noqa: ANN003
        made: list = []

        def writer_factory(path: Path, fps: int, size: tuple[int, int], bitrate: int):  # noqa: ANN202
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"mp4")
            made.append(FakeWriter())
            made[-1].opened = (fps, size, bitrate)
            return made[-1], "H.264"

        def thread_factory(writer, area, **kwargs):  # noqa: ANN001, ANN003, ANN202
            thread = RecorderThread(writer, area, grab_factory=lambda: (lambda a: np.zeros((a[3], a[2], 3), np.uint8)),
                                    **kwargs)
            made.append(thread)
            return thread

        recorder = AssistRecorder(lambda: window, widgets_provider=lambda: [], folder=Path(self.tmp.name),
                                  writer_factory=writer_factory, thread_factory=thread_factory, **kwargs)
        return recorder, made

    def test_records_the_game_content_area(self) -> None:
        # 黒帯のあるウィンドウ(16:10)なら、黒帯を除いた 16:9 の所を録る
        recorder, made = self.make(GameWindow(1, "PuyoPuyoTetris2", 100, 50, 1920, 1200))
        self.assertEqual(recorder.area(), (100, 110, 1920, 1080))
        self.assertIsNone(recorder.start())
        self.assertTrue(recorder.recording)
        self.assertEqual(made[1]._area, (100, 110, 1920, 1080))
        path = recorder.stop()
        self.assertFalse(recorder.recording)
        self.assertEqual(path.parent, Path(self.tmp.name))
        self.assertTrue(made[0].released, "止めた時に書き終えていない")
        self.assertIsNone(recorder.stop(), "2回止めると壊れる")

    def test_uses_the_saved_settings(self) -> None:
        settings = RecordingSettings(fps=60, height=720, quality="high")
        recorder, made = self.make(GameWindow(1, "x", 0, 0, 1920, 1080), settings_provider=lambda: settings)
        self.assertIsNone(recorder.start())
        self.assertEqual(made[0].opened, (60, (1280, 720), settings.bitrate))
        self.assertEqual((made[1].fps, made[1].size), (60, (1280, 720)))
        self.assertEqual(recorder.settings, settings)
        recorder.stop()

    def test_writer_error_is_reported(self) -> None:
        def broken(*args):  # noqa: ANN002, ANN202
            raise OSError("動画のファイルを作れません")

        recorder = AssistRecorder(lambda: GameWindow(1, "x", 0, 0, 1920, 1080), widgets_provider=lambda: [],
                                  folder=Path(self.tmp.name), writer_factory=broken)
        self.assertIn("作れません", recorder.start())
        self.assertFalse(recorder.recording)

    def test_window_move_changes_the_area(self) -> None:
        window = [GameWindow(1, "x", 0, 0, 1920, 1080)]
        recorder, made = self.make(None)
        recorder.window_provider = lambda: window[0]
        recorder.start()
        window[0] = GameWindow(1, "x", 300, 200, 1280, 720)
        recorder._area_checked = -1e9
        recorder.tick()
        self.assertEqual(made[1]._area, (300, 200, 1280, 720))
        recorder.stop()


@unittest.skipUnless(sys.platform == "win32", "Windows の動画の書き出しを使う")
class TestRealVideo(unittest.TestCase):
    def test_mp4_has_the_bitrate_length_and_picture(self) -> None:
        from uedock.media_writer import MediaFoundationWriter

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.mp4"
            writer, codec = open_writer(path, 30, (320, 180), bitrate=500_000)
            self.assertIsInstance(writer, MediaFoundationWriter, "Media Foundation で開けない")
            self.assertEqual(codec, "H.264")
            rng = np.random.default_rng(0)
            for i in range(30):
                frame = rng.integers(0, 256, (180, 320, 3), np.uint8)  # 圧縮しにくい絵
                frame[:90] = (0, 0, 255)  # 上半分は赤(上下が逆さまでないか・色の並びを見る)
                writer.write(frame, 2 if i % 3 == 0 else 1)
            writer.release()
            self.assertEqual(writer.frames, 40)
            cap = cv2.VideoCapture(str(path))
            try:
                ok, first = cap.read()
                count = 1
                while cap.read()[0]:
                    count += 1
                seconds = count / cap.get(cv2.CAP_PROP_FPS)  # 絵の数 ÷ 平均の fps = 再生の時間
            finally:
                cap.release()
            self.assertTrue(ok)
            # 続ける数は1枚の絵の長さになる(絵は30枚、再生の時間は40フレーム分)
            self.assertEqual(count, 30)
            self.assertAlmostEqual(seconds, 40 / 30, delta=0.05, msg="続ける数の分の長さにならない")
            b, g, r = (int(v) for v in first[20, 160])
            self.assertTrue(r > 200 and g < 60 and b < 60, f"上が赤くない(上下・色の並び): {(b, g, r)}")
            # 0.5Mbps・約1.3秒 → 約 85KB(OpenCV の決めるデータ量なら数 MB になる)
            self.assertLess(path.stat().st_size, 200_000, "データ量の指定が効いていない")

    def test_dxgi_grab_matches_mss(self) -> None:
        import mss

        from uedock.capture.dxgi_capture import DesktopDuplicationGrabber

        with mss.mss() as sct:
            monitor = sct.monitors[1]
            area = (monitor["left"], monitor["top"], 320, 180)
            grabber = DesktopDuplicationGrabber()
            try:
                frame = grabber.grab(area)
            except OSError as exc:  # リモートデスクトップ等、Desktop Duplication が使えない環境
                self.skipTest(f"Desktop Duplication が使えない: {exc}")
            finally:
                grabber.close()
            shot = cv2.cvtColor(np.asarray(sct.grab({"left": area[0], "top": area[1], "width": 320, "height": 180})),
                                cv2.COLOR_BGRA2BGR)
        self.assertEqual(frame.shape, (180, 320, 3))
        # 2回の取得の間に画面が動くことがあるので、ほぼ同じかで見る(位置や色の並びが違えば大きく外れる)
        self.assertLess(float(np.abs(frame.astype(int) - shot.astype(int)).mean()), 8.0)

    def test_dxgi_is_shared_in_the_process(self) -> None:
        """1つのディスプレイに2つは作れないので、録画と連鎖の点数の読み取りが同時に使う時は、1つを分け合う。"""
        from uedock.capture import dxgi_capture

        rect, made, closed = (0, 0, 100, 100), [], []

        class Output:
            def __init__(self, _adapter, _output, r) -> None:  # noqa: ANN001
                self.rect = r
                made.append(r)

            def grab(self, area):  # noqa: ANN001, ANN201
                return area

            def close(self) -> None:
                closed.append(self.rect)

        null = dxgi_capture.ctypes.c_void_p()
        with mock.patch.object(dxgi_capture, "_Output", Output), \
                mock.patch.object(dxgi_capture, "_outputs", lambda: [(null, null, rect)]):
            a, b = dxgi_capture.DesktopDuplicationGrabber(), dxgi_capture.DesktopDuplicationGrabber()
            a.grab((0, 0, 10, 10))
            b.grab((5, 5, 10, 10))
            a.close()
            a.close()
            self.assertEqual((made, closed), ([rect], []))
            self.assertEqual(b.grab((1, 1, 5, 5)), (1, 1, 5, 5))
            b.close()
            self.assertEqual(closed, [rect])
            a.grab((0, 0, 10, 10))
            a.close()
            self.assertEqual((len(made), len(closed)), (2, 2))

    def test_cv2_fallback_repeats_frames(self) -> None:
        from uedock.recording import RepeatingWriter

        inner = FakeWriter()
        writer = RepeatingWriter(inner)
        writer.write(np.zeros((2, 2, 3), np.uint8), 3)
        writer.write(np.zeros((2, 2, 3), np.uint8), 10_000)
        self.assertEqual(inner.samples, 3 + recording.RECORD_FPS * recording.MAX_REPEAT_SEC)


if __name__ == "__main__":
    unittest.main()

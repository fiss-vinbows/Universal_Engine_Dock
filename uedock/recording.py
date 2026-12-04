"""支援モードの録画(録画プラグイン)。振り返り・練習のために、ゲームの画面を情報パネル・ガイドごと動画に残す。

Universal Engine Dock の表示(ドット・情報パネル・ガイドなど)は、自分の表示を盤面として読まないよう画面の取り込みから
外している(WDA_EXCLUDEFROMCAPTURE)ので、画面を録るだけでは写らない。OBS 出力(uedock/obs_output.py)と同じく、
取り込みから外したウィンドウを Qt の描画で透明な画像に写し、録ったゲームの画面に自分で重ねてから書き出す。

- 録る範囲はゲームの描画領域(16:9。黒帯を除く)。ゲームのウィンドウが分からない時(キャプチャボード)は、
  表示のあるディスプレイ全体
- 動画は mp4(H.264。Windows の Media Foundation で書く)。音は入れない。大きさ・1秒あたりの枚数・画質は
  RecordingSettings(メイン画面の「録画の設定…」)で選ぶ。既定は 1080p・30fps・標準
- 画面は DXGI Desktop Duplication(GPU)で取る。使えない時は mss(GDI。2560×1440 で1回約46ミリ秒かかり、
  1秒あたり約15枚になる)で取る
- 表示を画像に写すのは画面のスレッド(OVERLAY_MS ごと)。画面を録る・重ねる・書き出すのは別のスレッドで、
  遅れた時は同じ絵を長く出して、動画の長さを実際の時間に合わせる
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PyQt6 import QtCore, QtGui, QtWidgets

from .obs_output import compose_frame, content_area, hidden_windows
from .paths import app_root, config_dir
from .ui.screen_map import native_rect

if TYPE_CHECKING:
    from .capture.game_window import GameWindow

RECORD_SIZE = (1920, 1080)  # 動画の大きさの既定(ゲームの描画領域をこの大きさに縮める・広げる)
RECORD_FPS = 30  # 1秒あたりの枚数の既定
# 動画のデータ量(ビット毎秒)の基準。1080p・30fps・画質「標準」のゲームの画面で、振り返りに十分な画質(1分 約45MB)
RECORD_BITRATE = 6_000_000
FPS_CHOICES = (15, 30, 60)
HEIGHT_CHOICES = (720, 1080, 1440)  # 動画の高さ(幅は 16:9 で決まる)
# 画質の名前 → 基準のデータ量に掛ける数
QUALITY_FACTORS = {"low": 0.5, "standard": 1.0, "high": 2.0}
QUALITY_LABELS = {"low": "低め", "standard": "標準", "high": "高め"}
# 1秒あたりの枚数を倍にしても、絵どうしの違いが小さくなるので、データ量は倍までは要らない
FPS_FACTORS = {15: 0.6, 30: 1.0, 60: 1.6}
MIN_BITRATE = 1_000_000
OVERLAY_MS = 50  # 表示を画像に写す間隔(画面のスレッドを使うので、動画より粗くする)
AREA_REFRESH_SEC = 1.0  # ゲームのウィンドウの位置を確かめ直す間隔
# OpenCV で書く時に、同じ絵を続けて書く上限の秒数(長く止まった後に、止まった絵を何秒も書き続けない)
MAX_REPEAT_SEC = 2
# 書き出しを待つ絵の数の上限(書き出しが遅れたら、録る方が待つ)
QUEUE_SIZE = 4
DXGI_RETRY_SEC = 2.0  # DXGI で取れなかった後、mss で取り続ける時間
RECORD_DIR = app_root() / "recordings"


# ---- 設定 ----


def config_path() -> Path:
    return config_dir() / "recording.json"


@dataclass(frozen=True)
class RecordingSettings:
    """動画の品質の設定(メイン画面の「録画の設定…」)。録り始める時に読む。"""

    fps: int = RECORD_FPS
    height: int = RECORD_SIZE[1]
    quality: str = "standard"

    @property
    def size(self) -> tuple[int, int]:
        return (self.height * 16 // 9, self.height)

    @property
    def bitrate(self) -> int:
        """データ量(ビット毎秒)。画素の数・1秒あたりの枚数・画質から、基準(1080p・30fps・標準)に比べて決める。"""
        pixels = self.size[0] * self.size[1] / (RECORD_SIZE[0] * RECORD_SIZE[1])
        value = RECORD_BITRATE * pixels * FPS_FACTORS[self.fps] * QUALITY_FACTORS[self.quality]
        return max(MIN_BITRATE, round(value / 100_000) * 100_000)

    @property
    def mb_per_minute(self) -> float:
        """1分あたりのファイルの大きさの目安(MB)。"""
        return self.bitrate * 60 / 8 / 1_000_000

    def label(self) -> str:
        return f"{self.height}p・{self.fps}fps・画質 {QUALITY_LABELS[self.quality]}"

    @classmethod
    def from_dict(cls, data: object) -> "RecordingSettings":
        """設定ファイルの中身から作る。知らない値は既定に戻す。"""
        data = data if isinstance(data, dict) else {}
        default = cls()
        fps = data.get("fps")
        height = data.get("height")
        quality = data.get("quality")
        return cls(
            fps=fps if fps in FPS_CHOICES else default.fps,
            height=height if height in HEIGHT_CHOICES else default.height,
            quality=quality if quality in QUALITY_FACTORS else default.quality,
        )


def _load_config(path: Path | None) -> dict:
    try:
        data = json.loads(Path(path or config_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_config(changes: dict, path: Path | None) -> None:
    """設定ファイルの一部を書き換える(ほかの項目は残す)。"""
    path = Path(path or config_path())
    data = _load_config(path)
    data.update(changes)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_enabled(path: Path | None = None) -> bool:
    """「支援モードの間、録画する」の切り替え(前回のまま)。"""
    return bool(_load_config(path).get("enabled", False))


def save_enabled(enabled: bool, path: Path | None = None) -> None:
    _save_config({"enabled": bool(enabled)}, path)


def load_settings(path: Path | None = None) -> RecordingSettings:
    return RecordingSettings.from_dict(_load_config(path))


def save_settings(settings: RecordingSettings, path: Path | None = None) -> None:
    _save_config({"fps": settings.fps, "height": settings.height, "quality": settings.quality}, path)


def recording_path(folder: Path | None = None, now: datetime | None = None) -> Path:
    """新しい動画の置き場所(recordings/recording_年月日_時分秒.mp4)。同じ名前があれば番号を付ける。"""
    folder = Path(RECORD_DIR if folder is None else folder)
    stem = f"recording_{(now or datetime.now()):%Y%m%d_%H%M%S}"
    path = folder / f"{stem}.mp4"
    n = 2
    while path.exists():
        path = folder / f"{stem}_{n}.mp4"
        n += 1
    return path


# ---- 書き出し ----

# Media Foundation で使えない時に、OpenCV で試す形式(データ量は OpenCV が決めるので、ファイルが大きくなる)
FALLBACK_CODECS = ((cv2.CAP_MSMF, "H264", "H.264"), (cv2.CAP_FFMPEG, "mp4v", "MPEG-4"))


class RepeatingWriter:
    """cv2.VideoWriter を、録画の書き出しの形(write(絵, 続ける数)・release())にしたもの。続ける数だけ同じ絵を書く。"""

    def __init__(self, writer: cv2.VideoWriter, max_repeat: int = RECORD_FPS * MAX_REPEAT_SEC) -> None:
        self.writer = writer
        self.max_repeat = max_repeat

    def write(self, frame: np.ndarray, repeat: int = 1) -> None:
        # 長く止まった後は、止まった絵を何秒も書き続けない(この形式では1枚ごとに書き出しの時間がかかる)
        for _ in range(min(repeat, self.max_repeat)):
            self.writer.write(frame)

    def release(self) -> None:
        self.writer.release()


def open_writer(path: Path, fps: int = RECORD_FPS, size: tuple[int, int] = RECORD_SIZE,
                bitrate: int = RECORD_BITRATE) -> tuple[object, str]:
    """動画を書くもの(write(絵, 続ける数)・release() を持つ)と形式の名前。どの形式でも開けなければ OSError。"""
    from .media_writer import MediaFoundationWriter

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return MediaFoundationWriter(path, fps, size, bitrate), "H.264"
    except OSError:
        pass
    for api, fourcc, label in FALLBACK_CODECS:
        writer = cv2.VideoWriter(str(path), api, cv2.VideoWriter_fourcc(*fourcc), fps, size)
        if writer.isOpened():
            return RepeatingWriter(writer, fps * MAX_REPEAT_SEC), label
        writer.release()
    path.unlink(missing_ok=True)
    raise OSError(f"動画のファイルを作れません: {path}")


def frames_due(elapsed: float, fps: int, written: int) -> int:
    """始めてから elapsed 秒の時点で、書いていなければならない残りのフレーム数(実際の時間に合わせる)。"""
    return max(0, int(elapsed * fps) + 1 - written)


# ---- 表示を重ねる ----


@dataclass(frozen=True)
class OverlayLayer:
    """動画に重ねる表示(透明な所を除いた範囲だけを持つ)。"""

    x: int
    y: int
    bgr: np.ndarray  # (h, w, 3) uint8
    alpha: np.ndarray  # (h, w) float32。0〜1
    inverse: np.ndarray  # 1 - alpha

    @classmethod
    def from_image(cls, image: QtGui.QImage) -> "OverlayLayer | None":
        """透明な画像(compose_frame の結果)から。何も描かれていなければ None。"""
        rgba = image.convertToFormat(QtGui.QImage.Format.Format_RGBA8888)  # 乗算済みでない色
        w, h = rgba.width(), rgba.height()
        ptr = rgba.constBits()
        ptr.setsize(rgba.sizeInBytes())
        pixels = np.frombuffer(ptr, np.uint8).reshape(h, rgba.bytesPerLine() // 4, 4)[:, :w]
        alpha = pixels[:, :, 3]
        rows = np.flatnonzero(alpha.any(axis=1))
        if len(rows) == 0:
            return None
        cols = np.flatnonzero(alpha.any(axis=0))
        y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
        crop = pixels[y0:y1, x0:x1]
        a = crop[:, :, 3].astype(np.float32) / 255
        bgr = np.ascontiguousarray(crop[:, :, 2::-1])
        return cls(int(x0), int(y0), bgr, a, 1 - a)

    def blend(self, frame: np.ndarray) -> np.ndarray:
        """frame(BGR、動画の大きさ)の上に重ねる(frame を書き換えて返す)。画面と同じく色の値のまま混ぜる。"""
        h, w = self.alpha.shape
        target = frame[self.y:self.y + h, self.x:self.x + w]
        if target.shape[:2] != (h, w):  # 大きさの違う絵(念のため)には重ねない
            return frame
        target[:] = cv2.blendLinear(self.bgr, target, self.alpha, self.inverse)
        return frame


def resize_interpolation(source_width: int, target_width: int) -> int:
    """ゲームの画面を動画の大きさにする時の補間。

    INTER_AREA は 2560×1440 → 1920×1080 で1回約12ミリ秒(1スレッド)かかり、60fps に間に合わない。半分までの縮めなら
    INTER_LINEAR(約4ミリ秒)でも差はほぼ無い(実際の画面で PSNR 約49dB。H.264 の圧縮で落ちる分より小さい)。
    それより小さく縮める時は、細い線が欠けないよう INTER_AREA にする。"""
    return cv2.INTER_LINEAR if target_width * 2 >= source_width else cv2.INTER_AREA


def _mss_grab() -> Callable[[tuple[int, int, int, int]], np.ndarray]:
    """mss(GDI)で取る関数。mss はスレッドごとに作るので、録るスレッドの中で呼ぶ。"""
    import mss

    sct = mss.mss()

    def grab(area: tuple[int, int, int, int]) -> np.ndarray:
        left, top, width, height = area
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        return cv2.cvtColor(np.asarray(shot), cv2.COLOR_BGRA2BGR)

    return grab


def _dxgi_grabber():  # noqa: ANN202
    from .capture.dxgi_capture import DesktopDuplicationGrabber

    return DesktopDuplicationGrabber()


class ScreenGrabber:
    """画面の一部 (左, 上, 幅, 高さ。物理ピクセル) を BGR で返す。録るスレッドの中で作り、そのスレッドだけで使う。

    まず DXGI Desktop Duplication(GPU。2560×1440 で約2ミリ秒)で取り、取れない時は mss(GDI。約30〜46ミリ秒)で取る。
    DXGI が取れなかった後は DXGI_RETRY_SEC の間 mss を使い、その後もう一度 DXGI を試す
    (画面の大きさが変わった・ゲームの範囲が2つのディスプレイにまたがった等は、時間が経てば直ることがある)。"""

    def __init__(
        self,
        dxgi_factory: Callable[[], object] | None = _dxgi_grabber,
        mss_factory: Callable[[], Callable[[tuple[int, int, int, int]], np.ndarray]] = _mss_grab,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.dxgi_factory = dxgi_factory
        self.mss_factory = mss_factory
        self.clock = clock
        self.dxgi_grabs = 0
        self.mss_grabs = 0
        self._dxgi = None
        self._mss: Callable[[tuple[int, int, int, int]], np.ndarray] | None = None
        self._retry_at = 0.0

    def __call__(self, area: tuple[int, int, int, int]) -> np.ndarray:
        if self.dxgi_factory is not None and self.clock() >= self._retry_at:
            try:
                if self._dxgi is None:
                    self._dxgi = self.dxgi_factory()
                frame = self._dxgi.grab(area)
            except Exception:  # noqa: BLE001  DXGI が使えない PC・状態。mss で取る
                self._retry_at = self.clock() + DXGI_RETRY_SEC
            else:
                self.dxgi_grabs += 1
                return frame
        if self._mss is None:
            self._mss = self.mss_factory()
        frame = self._mss(area)
        self.mss_grabs += 1
        return frame

    def close(self) -> None:
        if self._dxgi is not None:
            self._dxgi.close()
            self._dxgi = None


class RecorderThread(threading.Thread):
    """ゲームの画面を録り、表示を重ねるスレッド。書き出しはもう1つのスレッドで並行して行う(録る時間と書き出す時間が
    重ならないので、どちらかの時間ごとに1枚録れる)。area・overlay は画面のスレッドが入れ替える。

    実際の時間に合わせるため、録った絵ごとに「何フレームの間その絵を出すか」を決めて渡す(遅れた時は長く出す)。
    絵は録った時より最大1枚分(数十ミリ秒)早く出ることになるが、振り返りには差し支えない。"""

    def __init__(
        self,
        writer,  # noqa: ANN001  write(絵, 続ける数)・release() を持つもの(open_writer の結果)
        area: tuple[int, int, int, int],
        fps: int = RECORD_FPS,
        size: tuple[int, int] = RECORD_SIZE,
        grab_factory: Callable[[], Callable[[tuple[int, int, int, int]], np.ndarray]] = ScreenGrabber,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(name="assist-recorder", daemon=True)
        self.writer = writer
        self.fps = fps
        self.size = size
        self.grab_factory = grab_factory
        self.clock = clock
        self.written = 0  # 書いたフレームの数(遅れて同じ絵を続けて書いた分も数える)
        self.grabs = 0  # 録れたゲームの画面の数(違う絵の数)
        self.failed_grabs = 0
        self.seconds = 0.0  # 録った時間
        self.error = ""
        self._lock = threading.Lock()
        self._area = area
        self._overlay: OverlayLayer | None = None
        self._quit = threading.Event()
        self._queue: queue.Queue = queue.Queue(QUEUE_SIZE)
        self._encoder = threading.Thread(target=self._encode, name="assist-recorder-encode", daemon=True)

    def set_area(self, area: tuple[int, int, int, int]) -> None:
        with self._lock:
            self._area = area

    def set_overlay(self, overlay: OverlayLayer | None) -> None:
        with self._lock:
            self._overlay = overlay

    def grabs_per_second(self) -> float:
        """1秒あたりに録れた違う絵の数(動画のなめらかさの目安)。"""
        return self.grabs / self.seconds if self.seconds > 0 else 0.0

    def stop(self, timeout: float = 10.0) -> None:
        self._quit.set()
        if self.is_alive():
            self.join(timeout)

    def _frame(self, grab, last: np.ndarray | None) -> tuple[np.ndarray, np.ndarray]:  # noqa: ANN001
        """書く絵と、表示を重ねる前のゲームの画面(次に録れなかった時に使う)。"""
        with self._lock:
            area, overlay = self._area, self._overlay
        try:
            shot = grab(area)
        except Exception:  # noqa: BLE001  ウィンドウが画面の外へ出た等。前の絵を続ける
            self.failed_grabs += 1
            shot = last if last is not None else np.zeros((self.size[1], self.size[0], 3), np.uint8)
        else:
            self.grabs += 1
            if (shot.shape[1], shot.shape[0]) != self.size:
                shot = cv2.resize(shot, self.size, interpolation=resize_interpolation(shot.shape[1], self.size[0]))
        if overlay is None:
            return shot, shot
        return overlay.blend(shot.copy()), shot

    def _encode(self) -> None:
        """書き出しのスレッド。None を受け取るまで、受け取った絵を書く。失敗したら、残りは捨てて録る方を止める。"""
        failed = False
        while True:
            item = self._queue.get()
            if item is None:
                return
            if failed:
                continue
            frame, repeat = item
            try:
                self.writer.write(frame, repeat)
            except Exception as exc:  # noqa: BLE001
                self.error = self.error or str(exc) or type(exc).__name__
                failed = True
                self._quit.set()

    def run(self) -> None:
        self._encoder.start()
        grab = None
        try:
            grab = self.grab_factory()
            started = self.clock()
            last: np.ndarray | None = None
            while not self._quit.is_set():
                due = frames_due(self.clock() - started, self.fps, self.written)
                if due == 0:
                    wait = (self.written / self.fps) - (self.clock() - started)
                    self._quit.wait(max(0.001, wait))
                    continue
                # 録った絵を、まだ埋まっていない due フレームの間出す(遅れた分も長く出して、実際の時間に合わせる)
                frame, last = self._frame(grab, last)
                self._queue.put((frame, due))
                self.written += due
                self.seconds = self.clock() - started
        except Exception as exc:  # noqa: BLE001  録画の失敗で支援モードを止めない
            self.error = self.error or str(exc) or type(exc).__name__
        finally:
            close = getattr(grab, "close", None) if grab is not None else None
            if close is not None:
                close()
            self._queue.put(None)
            self._encoder.join()
            self.writer.release()


# ---- メイン画面から使う部品 ----


class AssistRecorder(QtCore.QObject):
    """支援モードの録画の始め・終わりと、表示の写し取りをまとめたもの。メイン画面が1つ持つ。

    window_provider はゲームのウィンドウを返す関数(find_game_window)。"""

    def __init__(
        self,
        window_provider: Callable[[], "GameWindow | None"],
        widgets_provider: Callable[[], list[QtWidgets.QWidget]] = hidden_windows,
        folder: Path | None = None,
        writer_factory: Callable[..., tuple[object, str]] = open_writer,
        thread_factory: Callable[..., RecorderThread] = RecorderThread,
        settings_provider: Callable[[], RecordingSettings] = load_settings,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.window_provider = window_provider
        self.widgets_provider = widgets_provider
        self.folder = folder
        self.writer_factory = writer_factory
        self.thread_factory = thread_factory
        self.settings_provider = settings_provider
        self.settings = RecordingSettings()  # 今の録画(録っていなければ前の録画)の設定
        self.thread: RecorderThread | None = None
        self.path: Path | None = None
        self.codec = ""
        self._area: tuple[int, int, int, int] | None = None
        self._area_checked = -1e9
        self._last: QtGui.QImage | None = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(OVERLAY_MS)
        self._timer.timeout.connect(self.tick)

    @property
    def recording(self) -> bool:
        return self.thread is not None

    def area(self) -> tuple[int, int, int, int] | None:
        """録る範囲 (左, 上, 幅, 高さ。物理ピクセル)。ゲームの描画領域か、表示のあるディスプレイ全体。"""
        try:
            window = self.window_provider()
        except Exception:  # noqa: BLE001  ウィンドウ探しの失敗で録画を止めない
            window = None
        if window is not None:
            rect = content_area((window.left, window.top, window.width, window.height))
        else:
            screen = next((w.screen() for w in self.widgets_provider() if w.screen() is not None), None)
            screen = screen or QtWidgets.QApplication.primaryScreen()
            if screen is None:
                return None
            rect = content_area(native_rect(screen))
        left, top, width, height = (round(v) for v in rect)
        return (left, top, width, height) if width > 0 and height > 0 else None

    def start(self) -> str | None:
        """録り始める。始められなければ理由を返す(支援モードは録画なしで続ける)。"""
        if self.recording:
            return None
        area = self.area()
        if area is None:
            return "録る画面が見つかりません"
        path = recording_path(self.folder)
        settings = self.settings_provider()
        try:
            writer, self.codec = self.writer_factory(path, settings.fps, settings.size, settings.bitrate)
        except OSError as exc:
            return str(exc)
        self.path, self._area, self._area_checked = path, area, time.monotonic()
        self.settings = settings
        self.thread = self.thread_factory(writer, area, fps=settings.fps, size=settings.size)
        self._last = None
        self.tick()  # 最初の絵から表示を重ねる
        self.thread.start()
        self._timer.start()
        return None

    def stop(self) -> Path | None:
        """止めて書き終える。書いた動画の置き場所(録っていなければ None)。"""
        self._timer.stop()
        thread, self.thread = self.thread, None
        if thread is None:
            return None
        thread.stop()
        self._last = None
        path = self.path
        if path is not None and (not path.exists() or path.stat().st_size == 0):
            path.unlink(missing_ok=True)
            return None
        return path

    def tick(self) -> None:
        """表示を画像に写し、録るスレッドへ渡す。ゲームのウィンドウが動いたら録る範囲も直す。"""
        if self.thread is None:
            return
        now = time.monotonic()
        if now - self._area_checked >= AREA_REFRESH_SEC:
            self._area_checked = now
            area = self.area()
            if area is not None and area != self._area:
                self._area = area
                self.thread.set_area(area)
        if self._area is None:
            return
        widgets = list(self.widgets_provider())
        image = compose_frame(self._area, widgets, size=self.settings.size)
        if self._last is not None and image == self._last:
            return
        self._last = image
        self.thread.set_overlay(OverlayLayer.from_image(image))

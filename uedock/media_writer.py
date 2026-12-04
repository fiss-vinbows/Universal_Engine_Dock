"""Windows の Media Foundation(Sink Writer)で、データ量(ビットレート)を決めて H.264 の mp4 を書く(録画用)。

OpenCV の動画の書き出し(cv2.VideoWriter の Media Foundation)は、データ量を大きさと fps から決めてしまい
(1080p・30fps で約 30Mbps = 1分 約220MB)、変えられない。同じ仕組みを ctypes で直接呼び、データ量を指定する。
新しい部品は要らない(Windows 7 以降に入っている mfplat.dll・mfreadwrite.dll を使う)。

使い方は cv2.VideoWriter に近い(write(BGR の絵, 続ける数)・release())。絵は「続ける数 / fps」秒の長さで並べるので、
同じ絵を何枚も書き出さなくてよい(遅れを取り戻す時に、書き出しの時間が増えない)。
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import wintypes
from pathlib import Path

import cv2
import numpy as np

HRESULT = ctypes.HRESULT
_REFGUID = ctypes.c_char_p  # GUID の16バイト(bytes_le)を渡す

MF_VERSION = 0x00020070
MFSTARTUP_FULL = 0
COINIT_MULTITHREADED = 0x0
HNS_PER_SEC = 10_000_000  # Media Foundation の時間の単位(100ナノ秒)


def _guid(text: str) -> bytes:
    return uuid.UUID(text).bytes_le


MF_MT_MAJOR_TYPE = _guid("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
MF_MT_SUBTYPE = _guid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
MF_MT_AVG_BITRATE = _guid("20332624-fb0d-4d9e-bd0d-cbf6786c102e")
MF_MT_INTERLACE_MODE = _guid("e2724bb8-e676-4806-b4b2-a8d6efb44ccd")
MF_MT_FRAME_SIZE = _guid("1652c33d-d6b2-4012-b834-72030849a37d")
MF_MT_FRAME_RATE = _guid("c459a2e8-3d2c-4e44-b132-fee5156c7bb0")
MF_MT_PIXEL_ASPECT_RATIO = _guid("c6376a1e-8d0a-4027-be45-6d9a0ad39bb6")
MF_MT_DEFAULT_STRIDE = _guid("644b4e48-1e02-4516-b0eb-c01ca9d49ac6")
MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS = _guid("a634a91c-822b-41b9-a494-4de4643612b0")
MFMediaType_Video = _guid("73646976-0000-0010-8000-00aa00389b71")
MFVideoFormat_H264 = _guid("34363248-0000-0010-8000-00aa00389b71")
MFVideoFormat_RGB32 = _guid("00000016-0000-0010-8000-00aa00389b71")
MFVideoFormat_NV12 = _guid("3231564e-0000-0010-8000-00aa00389b71")
MFVideoInterlace_Progressive = 2

# COM のメソッドの番号(vtable の順。IUnknown の3つの後に続く)
_RELEASE = 2
# IMFAttributes
_SET_UINT32 = 21
_SET_UINT64 = 22
_SET_GUID = 24
# IMFSample(IMFAttributes の後)
_SET_SAMPLE_TIME = 36
_SET_SAMPLE_DURATION = 38
_ADD_BUFFER = 42
# IMFMediaBuffer
_LOCK = 3
_UNLOCK = 4
_SET_CURRENT_LENGTH = 6
# IMFSinkWriter
_ADD_STREAM = 3
_SET_INPUT_MEDIA_TYPE = 4
_BEGIN_WRITING = 5
_WRITE_SAMPLE = 6
_FINALIZE = 11


def _method(obj: ctypes.c_void_p, index: int, *argtypes):  # noqa: ANN002, ANN202
    """COM のオブジェクト obj の index 番目のメソッド(失敗した HRESULT は OSError になる)。"""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)
    function = prototype(vtable[index])
    return lambda *args: function(obj, *args)


def _release(obj: ctypes.c_void_p | None) -> None:
    if obj:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[_RELEASE])(obj)


class _MF:
    """Media Foundation の関数(初めて使う時に読み込む)。"""

    _loaded: "_MF | None" = None

    def __init__(self) -> None:
        mfplat = ctypes.WinDLL("mfplat")
        mfreadwrite = ctypes.WinDLL("mfreadwrite")
        ole32 = ctypes.WinDLL("ole32")
        self.CoInitializeEx = ole32.CoInitializeEx
        self.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        self.CoInitializeEx.restype = ctypes.c_long  # 既に初期化済み(S_FALSE・RPC_E_CHANGED_MODE)でも続ける
        self.MFStartup = mfplat.MFStartup
        self.MFStartup.argtypes = [wintypes.ULONG, wintypes.DWORD]
        self.MFStartup.restype = HRESULT
        self.MFShutdown = mfplat.MFShutdown
        self.MFShutdown.restype = HRESULT
        self.MFCreateAttributes = mfplat.MFCreateAttributes
        self.MFCreateAttributes.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32]
        self.MFCreateAttributes.restype = HRESULT
        self.MFCreateMediaType = mfplat.MFCreateMediaType
        self.MFCreateMediaType.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self.MFCreateMediaType.restype = HRESULT
        self.MFCreateMemoryBuffer = mfplat.MFCreateMemoryBuffer
        self.MFCreateMemoryBuffer.argtypes = [wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        self.MFCreateMemoryBuffer.restype = HRESULT
        self.MFCreateSample = mfplat.MFCreateSample
        self.MFCreateSample.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self.MFCreateSample.restype = HRESULT
        self.MFCreateSinkWriterFromURL = mfreadwrite.MFCreateSinkWriterFromURL
        self.MFCreateSinkWriterFromURL.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.POINTER(ctypes.c_void_p)]
        self.MFCreateSinkWriterFromURL.restype = HRESULT

    @classmethod
    def get(cls) -> "_MF":
        if cls._loaded is None:
            cls._loaded = cls()
        return cls._loaded


def _set_uint32(attrs: ctypes.c_void_p, key: bytes, value: int) -> None:
    _method(attrs, _SET_UINT32, _REFGUID, ctypes.c_uint32)(key, value)


def _set_uint64(attrs: ctypes.c_void_p, key: bytes, high: int, low: int) -> None:
    _method(attrs, _SET_UINT64, _REFGUID, ctypes.c_uint64)(key, (high << 32) | low)


def _set_guid(attrs: ctypes.c_void_p, key: bytes, value: bytes) -> None:
    _method(attrs, _SET_GUID, _REFGUID, _REFGUID)(key, value)


def _video_type(mf: _MF, subtype: bytes, size: tuple[int, int], fps: int, bitrate: int | None = None) -> ctypes.c_void_p:
    media_type = ctypes.c_void_p()
    mf.MFCreateMediaType(ctypes.byref(media_type))
    try:
        _set_guid(media_type, MF_MT_MAJOR_TYPE, MFMediaType_Video)
        _set_guid(media_type, MF_MT_SUBTYPE, subtype)
        _set_uint32(media_type, MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive)
        _set_uint64(media_type, MF_MT_FRAME_SIZE, size[0], size[1])
        _set_uint64(media_type, MF_MT_FRAME_RATE, fps, 1)
        _set_uint64(media_type, MF_MT_PIXEL_ASPECT_RATIO, 1, 1)
        if bitrate is not None:
            _set_uint32(media_type, MF_MT_AVG_BITRATE, bitrate)
        else:  # 入力の絵は上の行から順に並べる
            _set_uint32(media_type, MF_MT_DEFAULT_STRIDE, size[0])
    except OSError:
        _release(media_type)
        raise
    return media_type


def to_nv12(frame: np.ndarray) -> np.ndarray:
    """BGR の絵を NV12(明るさの面の後に、色の2つの値を交互に並べた半分の大きさの面)にする。幅・高さは偶数。"""
    h, w = frame.shape[:2]
    i420 = cv2.cvtColor(frame, cv2.COLOR_BGR2YUV_I420).reshape(-1)
    y_size, c_size = w * h, (w // 2) * (h // 2)
    out = np.empty(y_size + 2 * c_size, np.uint8)
    out[:y_size] = i420[:y_size]
    out[y_size::2] = i420[y_size:y_size + c_size]
    out[y_size + 1::2] = i420[y_size + c_size:]
    return out


class MediaFoundationWriter:
    """H.264 の mp4 を、決めたデータ量(bitrate、ビット毎秒)で書く。開けなければ OSError。"""

    def __init__(self, path: Path, fps: int, size: tuple[int, int], bitrate: int) -> None:
        if sys.platform != "win32":
            raise OSError("Media Foundation は Windows だけで使えます")
        self.path = Path(path)
        self.fps = fps
        self.size = size
        self.frames = 0  # 並べたフレームの数(続ける数を足したもの)
        self._writer = ctypes.c_void_p()
        self._stream = wintypes.DWORD()
        self._started = False
        mf = self._mf = _MF.get()
        mf.CoInitializeEx(None, COINIT_MULTITHREADED)
        mf.MFStartup(MF_VERSION, MFSTARTUP_FULL)
        self._started = True
        attrs = out_type = in_type = ctypes.c_void_p()
        try:
            attrs = ctypes.c_void_p()
            mf.MFCreateAttributes(ctypes.byref(attrs), 1)
            _set_uint32(attrs, MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, 1)  # GPU の書き出しがあれば使う
            self.path.unlink(missing_ok=True)
            mf.MFCreateSinkWriterFromURL(str(self.path), None, attrs, ctypes.byref(self._writer))
            out_type = _video_type(mf, MFVideoFormat_H264, size, fps, bitrate)
            _method(self._writer, _ADD_STREAM, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))(
                out_type, ctypes.byref(self._stream))
            in_type = _video_type(mf, MFVideoFormat_NV12, size, fps)
            _method(self._writer, _SET_INPUT_MEDIA_TYPE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)(
                self._stream.value, in_type, None)
            _method(self._writer, _BEGIN_WRITING)()
        except OSError:
            self._close(finalize=False)
            raise
        finally:
            for obj in (attrs, out_type, in_type):
                _release(obj)

    def isOpened(self) -> bool:  # noqa: N802  cv2.VideoWriter に合わせた名前
        return bool(self._writer)

    def write(self, frame: np.ndarray, repeat: int = 1) -> None:
        """BGR の絵(size の大きさ)を、repeat フレームの長さで書く。"""
        if not self._writer or repeat <= 0:
            return
        data = to_nv12(frame).tobytes()
        mf = self._mf
        buffer, sample = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            mf.MFCreateMemoryBuffer(len(data), ctypes.byref(buffer))
            pointer = ctypes.POINTER(ctypes.c_ubyte)()
            _method(buffer, _LOCK, ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)), ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.byref(pointer), None, None)
            try:
                ctypes.memmove(pointer, data, len(data))
            finally:
                _method(buffer, _UNLOCK)()
            _method(buffer, _SET_CURRENT_LENGTH, wintypes.DWORD)(len(data))
            mf.MFCreateSample(ctypes.byref(sample))
            _method(sample, _ADD_BUFFER, ctypes.c_void_p)(buffer)
            start = self.frames * HNS_PER_SEC // self.fps
            end = (self.frames + repeat) * HNS_PER_SEC // self.fps
            _method(sample, _SET_SAMPLE_TIME, ctypes.c_longlong)(start)
            _method(sample, _SET_SAMPLE_DURATION, ctypes.c_longlong)(end - start)
            _method(self._writer, _WRITE_SAMPLE, wintypes.DWORD, ctypes.c_void_p)(self._stream.value, sample)
            self.frames += repeat
        finally:
            _release(sample)
            _release(buffer)

    def release(self) -> None:
        """書き終える(mp4 の目次を書く)。何度呼んでもよい。"""
        self._close(finalize=self.frames > 0)

    def _close(self, finalize: bool) -> None:
        writer, self._writer = self._writer, ctypes.c_void_p()
        if writer:
            try:
                if finalize:
                    _method(writer, _FINALIZE)()
            except OSError:
                pass
            finally:
                _release(writer)
        if self._started:
            self._started = False
            self._mf.MFShutdown()

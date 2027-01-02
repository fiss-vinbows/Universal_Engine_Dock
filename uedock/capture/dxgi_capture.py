"""DXGI Desktop Duplication で画面の一部を取る(録画と、連鎖の点数の読み取り用。テトリスの読み取りは dxgi_native.py の Rust 版)。

mss(GDI の BitBlt)は 2560×1440 を1回取るのに約46ミリ秒かかり、録画が1秒あたり約15枚で止まる。
Desktop Duplication は GPU にある画面の絵を、必要な所だけ CPU 側へ写すので数ミリ秒で済む。
新しい部品を入れずに使うため、ctypes で COM のメソッドを番号(vtable の位置)で直接呼ぶ。番号は Windows SDK の
dxgi.h・dxgi1_2.h・d3d11.h の宣言の順に合わせてある。

WDA_EXCLUDEFROMCAPTURE を付けたウィンドウ(支援モードの表示)は、この取り方でも写らない。
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

import cv2
import numpy as np

from uedock.media_writer import _guid, _method, _release

IID_IDXGI_FACTORY1 = _guid("770aae78-f26f-4dba-a829-253c83d1b387")
IID_IDXGI_OUTPUT1 = _guid("00cddea8-939b-4b83-a340-a685226666cc")
IID_ID3D11_TEXTURE2D = _guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

# vtable の番号
_QUERY_INTERFACE = 0
_ADD_REF = 1
_FACTORY_ENUM_ADAPTERS1 = 12  # IDXGIFactory1
_ADAPTER_ENUM_OUTPUTS = 7  # IDXGIAdapter
_OUTPUT_GET_DESC = 7  # IDXGIOutput
_OUTPUT_DUPLICATE_OUTPUT = 22  # IDXGIOutput1
_DUPL_ACQUIRE_NEXT_FRAME = 8  # IDXGIOutputDuplication
_DUPL_RELEASE_FRAME = 14
_DEVICE_CREATE_TEXTURE2D = 5  # ID3D11Device
_CONTEXT_MAP = 14  # ID3D11DeviceContext
_CONTEXT_UNMAP = 15
_CONTEXT_COPY_SUBRESOURCE_REGION = 46
_CONTEXT_COPY_RESOURCE = 47
_TEXTURE2D_GET_DESC = 10  # ID3D11Texture2D

D3D_DRIVER_TYPE_UNKNOWN = 0  # アダプターを指定する時はこれ
D3D11_SDK_VERSION = 7
DXGI_FORMAT_B8G8R8A8_UNORM = 87
D3D11_USAGE_DEFAULT = 0
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
DXGI_MODE_ROTATION_IDENTITY = 1

DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_ACCESS_LOST = 0x887A0026  # 画面の大きさが変わった・UAC の画面になった等。作り直す
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027  # 前に取ってから画面が変わっていない

FIRST_FRAME_TIMEOUT_MS = 500  # 作った直後の1枚目は画面が変わらなくても届くが、少し待つことがある


class _OutputDesc(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wintypes.WCHAR * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", ctypes.c_uint),
        ("Monitor", wintypes.HMONITOR),
    ]


class _FrameInfo(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_longlong),
        ("LastMouseUpdateTime", ctypes.c_longlong),
        ("AccumulatedFrames", ctypes.c_uint),
        ("RectsCoalesced", wintypes.BOOL),
        ("ProtectedContentMaskedOut", wintypes.BOOL),
        ("PointerPosition", ctypes.c_byte * 12),  # POINT と BOOL(使わない)
        ("TotalMetadataBufferSize", ctypes.c_uint),
        ("PointerShapeBufferSize", ctypes.c_uint),
    ]


class _Texture2DDesc(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("SampleCount", ctypes.c_uint),
        ("SampleQuality", ctypes.c_uint),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


class _MappedSubresource(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint), ("DepthPitch", ctypes.c_uint)]


class _Box(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint) for name in ("left", "top", "front", "right", "bottom", "back")]


def _void_method(obj: ctypes.c_void_p, index: int, *argtypes):  # noqa: ANN002, ANN202
    """戻り値の無い COM のメソッド(ID3D11DeviceContext の Unmap・CopySubresourceRegion)。"""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, *argtypes)(vtable[index])
    return lambda *args: function(obj, *args)


def _add_ref(obj: ctypes.c_void_p) -> None:
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[_ADD_REF])(obj)


def _hresult(error: OSError) -> int:
    return (error.winerror or 0) & 0xFFFFFFFF


def _query(obj: ctypes.c_void_p, iid: bytes) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    _method(obj, _QUERY_INTERFACE, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(iid, ctypes.byref(out))
    return out


def _contains(outer: tuple[int, int, int, int], area: tuple[int, int, int, int]) -> bool:
    """outer(左, 上, 右, 下)が area(左, 上, 幅, 高さ)をすべて含むか。"""
    left, top, width, height = area
    return outer[0] <= left and outer[1] <= top and left + width <= outer[2] and top + height <= outer[3]


class _Output:
    """1つのディスプレイの Desktop Duplication。

    新しい画面の絵が届いたら、GPU の中で desktop(手元の写し)へ写しておく。録る時は desktop から範囲だけを
    staging(CPU から読めるテクスチャ)へ写して読む。画面が変わっていない時(待ちの時間切れ)も desktop から読めるので、
    範囲が変わっても取り直せる。"""

    def __init__(self, adapter: ctypes.c_void_p, output: ctypes.c_void_p, rect: tuple[int, int, int, int]) -> None:
        self.rect = rect
        self.device = ctypes.c_void_p()
        self.context = ctypes.c_void_p()
        self.output1 = ctypes.c_void_p()
        self.duplication = ctypes.c_void_p()
        self.desktop = ctypes.c_void_p()
        self.staging = ctypes.c_void_p()
        self.staging_size = (0, 0)
        self.new_frames = 0  # 届いた新しい画面の絵の数
        try:
            d3d11 = ctypes.WinDLL("d3d11")
            create = d3d11.D3D11CreateDevice
            create.restype = ctypes.HRESULT
            create.argtypes = [
                ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            ]
            create(adapter, D3D_DRIVER_TYPE_UNKNOWN, None, 0, None, 0, D3D11_SDK_VERSION,
                   ctypes.byref(self.device), None, ctypes.byref(self.context))
            self.output1 = _query(output, IID_IDXGI_OUTPUT1)
            self._duplicate()
        except BaseException:
            self.close()
            raise

    def _duplicate(self) -> None:
        _release(self.duplication)
        self.duplication = ctypes.c_void_p()
        _method(self.output1, _OUTPUT_DUPLICATE_OUTPUT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            self.device, ctypes.byref(self.duplication))

    def _texture(self, desc: _Texture2DDesc) -> ctypes.c_void_p:
        texture = ctypes.c_void_p()
        _method(self.device, _DEVICE_CREATE_TEXTURE2D, ctypes.POINTER(_Texture2DDesc), ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(desc), None, ctypes.byref(texture))
        return texture

    def _staging_for(self, width: int, height: int) -> ctypes.c_void_p:
        if self.staging_size != (width, height):
            _release(self.staging)
            self.staging = ctypes.c_void_p()
            self.staging = self._texture(_Texture2DDesc(width, height, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, 1, 0,
                                                        D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0))
            self.staging_size = (width, height)
        return self.staging

    def update(self) -> None:
        """新しい画面の絵が届いていれば desktop へ写す。まだ1枚も写していない時は、届くまで少し待つ。

        作った直後は、マウスの動きだけの知らせ(LastPresentTime が 0。テクスチャはまだ黒い)が先に届くことがあるので、
        画面の絵が入った知らせだけを写す。"""
        if self.duplication.value is None:
            self._duplicate()
        deadline = time.monotonic() + FIRST_FRAME_TIMEOUT_MS / 1000
        while True:
            timeout = 0 if self.desktop.value else max(0, int((deadline - time.monotonic()) * 1000))
            info = _FrameInfo()
            resource = ctypes.c_void_p()
            try:
                _method(self.duplication, _DUPL_ACQUIRE_NEXT_FRAME, ctypes.c_uint, ctypes.POINTER(_FrameInfo),
                        ctypes.POINTER(ctypes.c_void_p))(timeout, ctypes.byref(info), ctypes.byref(resource))
            except OSError as error:
                code = _hresult(error)
                if code == DXGI_ERROR_WAIT_TIMEOUT and self.desktop.value:
                    return  # 画面が変わっていない。手元の写しを使う
                if code == DXGI_ERROR_ACCESS_LOST:  # 画面の大きさが変わった等。次に呼ばれた時に作り直す
                    for name in ("duplication", "desktop"):
                        _release(getattr(self, name))
                        setattr(self, name, ctypes.c_void_p())
                raise
            texture = ctypes.c_void_p()
            try:
                if info.LastPresentTime:
                    texture = _query(resource, IID_ID3D11_TEXTURE2D)
                    if not self.desktop.value:
                        desc = _Texture2DDesc()
                        _void_method(texture, _TEXTURE2D_GET_DESC, ctypes.POINTER(_Texture2DDesc))(ctypes.byref(desc))
                        self.desktop = self._texture(_Texture2DDesc(desc.Width, desc.Height, 1, 1, desc.Format, 1, 0,
                                                                    D3D11_USAGE_DEFAULT, 0, 0, 0))
                    _void_method(self.context, _CONTEXT_COPY_RESOURCE, ctypes.c_void_p, ctypes.c_void_p)(
                        self.desktop, texture)
                    self.new_frames += 1
            finally:
                _release(texture)
                _release(resource)
                _method(self.duplication, _DUPL_RELEASE_FRAME)()
            if self.desktop.value:
                return
            if time.monotonic() >= deadline:
                raise OSError("Desktop Duplication から画面の絵が届きません")

    def grab(self, area: tuple[int, int, int, int], rgb: bool = False) -> np.ndarray:
        """area(左, 上, 幅, 高さ。仮想画面の物理ピクセル)を BGR(rgb=True なら RGB)で返す。"""
        left, top, width, height = area
        self.update()
        staging = self._staging_for(width, height)
        x, y = left - self.rect[0], top - self.rect[1]
        box = _Box(x, y, 0, x + width, y + height, 1)
        _void_method(self.context, _CONTEXT_COPY_SUBRESOURCE_REGION, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                     ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(_Box))(
            staging, 0, 0, 0, 0, self.desktop, 0, ctypes.byref(box))
        mapped = _MappedSubresource()
        _method(self.context, _CONTEXT_MAP, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                ctypes.POINTER(_MappedSubresource))(staging, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped))
        try:
            pitch = mapped.RowPitch
            raw = (ctypes.c_ubyte * (pitch * height)).from_address(mapped.pData)
            bgra = np.frombuffer(raw, np.uint8).reshape(height, pitch)[:, :width * 4].reshape(height, width, 4)
            return cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB if rgb else cv2.COLOR_BGRA2BGR)  # ここで写すので、Unmap の後も使える
        finally:
            _void_method(self.context, _CONTEXT_UNMAP, ctypes.c_void_p, ctypes.c_uint)(staging, 0)

    def close(self) -> None:
        for name in ("staging", "desktop", "duplication", "output1", "context", "device"):
            _release(getattr(self, name))
            setattr(self, name, ctypes.c_void_p())


def _outputs() -> list[tuple[ctypes.c_void_p, ctypes.c_void_p, tuple[int, int, int, int]]]:
    """(アダプター, ディスプレイ, 範囲(左, 上, 右, 下)) の一覧。呼んだ側がアダプターとディスプレイを Release する。"""
    dxgi = ctypes.WinDLL("dxgi")
    create = dxgi.CreateDXGIFactory1
    create.restype = ctypes.HRESULT
    create.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    factory = ctypes.c_void_p()
    create(IID_IDXGI_FACTORY1, ctypes.byref(factory))
    found = []
    try:
        index = 0
        while True:
            adapter = ctypes.c_void_p()
            try:
                _method(factory, _FACTORY_ENUM_ADAPTERS1, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                    index, ctypes.byref(adapter))
            except OSError as error:
                if _hresult(error) == DXGI_ERROR_NOT_FOUND:
                    break
                raise
            index += 1
            out_index = 0
            while True:
                output = ctypes.c_void_p()
                try:
                    _method(adapter, _ADAPTER_ENUM_OUTPUTS, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                        out_index, ctypes.byref(output))
                except OSError as error:
                    if _hresult(error) == DXGI_ERROR_NOT_FOUND:
                        break
                    raise
                out_index += 1
                desc = _OutputDesc()
                _method(output, _OUTPUT_GET_DESC, ctypes.POINTER(_OutputDesc))(ctypes.byref(desc))
                r = desc.DesktopCoordinates
                if desc.AttachedToDesktop and desc.Rotation in (0, DXGI_MODE_ROTATION_IDENTITY):
                    _add_ref(adapter)  # ディスプレイごとにアダプターを持たせる(下で1回 Release する)
                    found.append((adapter, output, (r.left, r.top, r.right, r.bottom)))
                else:  # 縦置き(回転)のディスプレイは mss に任せる
                    _release(output)
            _release(adapter)
    finally:
        _release(factory)
    return found


# 1つのディスプレイの Desktop Duplication は、1つのプロセスに1つしか作れない。録画・連鎖の点数の読み取り(chain_watch.py)・
# テトリスの読み取り(tetris_capture.py)が同時に使えるように、ディスプレイの範囲ごとに1つを分け合う(Rust 版と Python 版も
# 同時には作れないので、先に作られた方を使う)。D3D11 の命令は1度に1つのスレッドからしか出せないので、順番に使う
_lock = threading.Lock()
_shared: dict[tuple[int, int, int, int], object] = {}
_users: dict[tuple[int, int, int, int], int] = {}


class DesktopDuplicationGrabber:
    """area を含むディスプレイの Desktop Duplication で取る。作れない・範囲が2つのディスプレイにまたがる時は OSError。

    録るスレッドの中で作り、そのスレッドだけで使う。別のスレッドが同時に自分の物を使ってもよい。
    make は、まだ誰も使っていないディスプレイの Desktop Duplication を作る関数((アダプター, ディスプレイ, 範囲) を受け取る)。
    省くと Python 版(_Output)。"""

    def __init__(self, make: Callable[..., object] | None = None) -> None:
        self._make = make
        self._output = None  # _Output か、同じ使い方の物(dxgi_native.NativeOutput)
        self._seen = 0  # 前に撮った時の、届いた絵の数

    def _output_for(self, area: tuple[int, int, int, int]):  # noqa: ANN202
        if self._output is not None and _contains(self._output.rect, area):
            return self._output
        self._leave()
        candidates = _outputs()
        try:
            for adapter, output, rect in candidates:
                if _contains(rect, area):
                    if rect not in _shared:
                        _shared[rect] = (self._make or _Output)(adapter, output, rect)
                        _users[rect] = 0
                    _users[rect] += 1
                    self._output = _shared[rect]
                    return self._output
        finally:
            for adapter, output, _rect in candidates:
                _release(output)
                _release(adapter)
        raise OSError("録る範囲を含むディスプレイがありません(2つのディスプレイにまたがっている等)")

    def _leave(self) -> None:
        """使うのをやめる。最後の1人なら片付ける。"""
        output, self._output = self._output, None
        if output is None:
            return
        _users[output.rect] -= 1
        if not _users[output.rect]:
            del _users[output.rect], _shared[output.rect]
            output.close()

    def grab(self, area: tuple[int, int, int, int]) -> np.ndarray:
        with _lock:
            return self._output_for(area).grab(area)

    def grab_rgb(self, area: tuple[int, int, int, int]) -> np.ndarray:
        """grab と同じ範囲を RGB で返す。"""
        with _lock:
            output = self._output_for(area)
            frame = output.grab(area, rgb=True)
            self._seen = output.new_frames
            return frame

    def has_new_frame(self) -> bool:
        """前の grab_rgb の後に、画面の新しい絵が届いたか(待たない)。

        絵の数で見るので、分け合っている録画などが先に受け取った絵も見逃さない。"""
        with _lock:
            if self._output is None:
                return False
            self._output.update()
            return self._output.new_frames != self._seen

    def uses(self, kind: type) -> bool:
        """今使っている物が kind か(ほかの人が先に作った物を分けてもらっていることがある)。"""
        return isinstance(self._output, kind)

    def close(self) -> None:
        with _lock:
            self._leave()

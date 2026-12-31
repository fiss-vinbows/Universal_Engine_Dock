"""CPU 使用率と観測の FPS を測る。

CPU は PC 全体の使用率(Windows の GetSystemTimes。追加のライブラリは使わない)。FPS はこのツールが画面を取り込んで読む回数で、
ゲーム自体の FPS ではない(外からは測れない)。
"""

from __future__ import annotations

import ctypes
import sys

# 観測の間隔・処理時間をまとめてログに出す周期(秒)
TICK_STATS_SECONDS = 60.0


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    def value(self) -> int:
        return (self.high << 32) | self.low


def _system_times() -> tuple[int, int, int] | None:
    """(待機, カーネル, ユーザー) の累計時間。カーネルには待機を含む。Windows 以外・失敗時は None"""
    if sys.platform != "win32":
        return None
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    try:
        ok = ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    except (OSError, AttributeError):
        return None
    return (idle.value(), kernel.value(), user.value()) if ok else None


class CpuMeter:
    """前回の sample からの PC 全体の CPU 使用率(%)。初回と測れない時は None"""

    def __init__(self, read=_system_times) -> None:
        self._read = read
        self._last = read()

    def sample(self) -> float | None:
        now = self._read()
        last, self._last = self._last, now
        if now is None or last is None:
            return None
        idle = now[0] - last[0]
        total = (now[1] - last[1]) + (now[2] - last[2])
        if total <= 0:
            return None
        return max(0.0, min(100.0, (total - idle) * 100.0 / total))


# 観測の FPS は上のバー(uedock/ui/status_labels.py)と共通の部品
from uedock.ui.status_labels import FpsMeter  # noqa: E402,F401


def vision_text(fps: float) -> str:
    """盤面の上に出す1行"""
    return f"観測 {fps:.0f}fps"


def perf_text(cpu: float | None, fps: float) -> str:
    """オーバーレイに出す1行"""
    return f"CPU {'--' if cpu is None else f'{cpu:.0f}'}% / 観測 {fps:.0f}fps"


class TickStats:
    """観測ループの診断: 観測の間隔・画面取得の待ち・1回の処理時間を TICK_STATS_SECONDS ごとにまとめてログに出す
。"""

    def __init__(self) -> None:
        self.since: float | None = None
        self.last_start: float | None = None
        self.intervals: list[float] = []
        self.grabs: list[float] = []
        self.works: list[float] = []
        self.cpu: list[float] = []  # その間の PC 全体の CPU 使用率(%、1秒ごと)

    def add(self, t: float, tick_start: float, grab: float, elapsed: float) -> str:
        if self.last_start is not None:
            self.intervals.append(tick_start - self.last_start)
        self.last_start = tick_start
        self.grabs.append(grab)
        self.works.append(elapsed)
        if self.since is None:
            self.since = t
        if t - self.since < TICK_STATS_SECONDS or not self.intervals:
            return ""

        def ms(v: list[float]) -> str:
            v = sorted(v)
            return f"中央 {v[len(v) // 2] * 1000:.0f}ms・90% {v[len(v) * 9 // 10] * 1000:.0f}ms"

        text = (f"観測の統計({len(self.works)}回): 間隔 {ms(self.intervals)} / 画面取得の待ち {ms(self.grabs)}"
                f" / 1回の処理(取得込み) {ms(self.works)}")
        if self.cpu:
            cpu = sorted(self.cpu)
            text += f" / CPU 中央 {cpu[len(cpu) // 2]:.0f}%・最大 {cpu[-1]:.0f}%"
        self.__init__()
        self.last_start = tick_start
        return text

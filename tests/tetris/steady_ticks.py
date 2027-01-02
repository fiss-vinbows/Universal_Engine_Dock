"""テストの中だけ、観測ループの1回の読み取りごとに約50ms 進む時計を使う。

支援モードの「続いているか」の条件は秒で決める(uedock/games/tetris/persistence.py)。テストは待たずに続けて読ませるので、
本当の時計のままでは時間がほとんど進まず、どれだけ繰り返しても条件が満たされない。

使い方: テストのファイルに `from tests.tetris.steady_ticks import setUpModule  # noqa: F401` と書く。
"""

from __future__ import annotations

import itertools
import math
import unittest
from unittest.mock import patch

from uedock.games.tetris.worker import AssistWorker

TICK_SEC = 0.051  # 50ms ちょうどだと、境目の秒数(0.2秒など)が小数の誤差で満たされないことがある


def ticks_for(seconds: float) -> int:
    """同じことが seconds 秒続くまでの、読み取りの回数(最初の1回も数える)。"""
    return math.ceil(seconds / TICK_SEC) + 1


def setUpModule() -> None:
    serial = itertools.count(1)
    patcher = patch.object(AssistWorker, "_observed_at", lambda _self: next(serial) * TICK_SEC)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)

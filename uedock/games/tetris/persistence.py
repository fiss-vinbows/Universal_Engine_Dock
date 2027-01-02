"""「同じことが続いているか」を、読み取りの回数ではなく時間で数える。

画面を読む間隔は、読み取りの速さ・画面の大きさ・記録を取るかどうかで変わる(実測で1回 30〜140ms)。回数で数えると、読み取りを
速くしただけで待つ時間が縮み、演出で一瞬そう見えただけのことまで「続いている」とみなしてしまう。
"""

from __future__ import annotations

# 1回だけの読み違い(光の演出・画面が切り替わる途中)かどうかを、もう一度見て確かめる時に空ける最短の時間
CONFIRM_SEC = 0.04


class Persistence:
    """同じ観測が seconds 秒以上、times 回以上続いたかを数える。

    回数も見るのは、処理が一瞬止まった時に、離れた1〜2回の観測だけで「続いた」としないため。
    """

    def __init__(self, seconds: float, times: int = 2) -> None:
        self.seconds = seconds
        self.times = times
        self.count = 0  # 続けて見た回数
        self.elapsed = 0.0  # 最初に見てからの時間(秒)
        self._value: object = None
        self._since = 0.0

    def note(self, now: float, value: object = True) -> bool:
        """value を見たことを数え、十分に続いていればTrue。前と違う value なら数え直す。"""
        if self.count == 0 or value != self._value:
            self.count, self._value, self._since = 0, value, now
        self.count += 1
        self.elapsed = now - self._since
        return self.count >= self.times and self.elapsed >= self.seconds

    def reset(self) -> None:
        """途切れた(次に見た時に最初から数える)。"""
        self.count, self.elapsed, self._value = 0, 0.0, None

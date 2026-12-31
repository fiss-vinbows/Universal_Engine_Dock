"""画面を読む間だけ、OpenCV のスレッド数を減らす。

既定では全コア(24)を使うが、ぷよの画像は小さく、スレッドを起こして待ち合わせる手間の方が大きい。実機の画面(1314×805)で、
1P・2P が同時に撮って読む1回の CPU は 35.7ms → 14.6ms に減り、かかる時間(約31ms)は変わらなかった。
OpenCV のスレッド数はプロセス全体の設定なので、使う物(支援モード・連鎖の点数を知らせる部品)が全部終わったら元の値に戻す。
"""

from __future__ import annotations

import threading

import cv2

OPENCV_THREADS = 1

_lock = threading.Lock()
_users = 0
_before = 0


def hold() -> None:
    """読み始める。最初の1つが、元の値を覚えて減らす。終わったら release を1回呼ぶ。"""
    global _users, _before
    with _lock:
        if _users == 0:
            _before = cv2.getNumThreads()
            cv2.setNumThreads(OPENCV_THREADS)
        _users += 1


def release() -> None:
    """読み終えた。最後の1つが、元の値に戻す。"""
    global _users
    with _lock:
        _users -= 1
        if _users == 0:
            cv2.setNumThreads(_before)

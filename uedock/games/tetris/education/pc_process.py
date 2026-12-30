"""パフェ探索を、画面を止めずに裏で動かす。

ふだんは Rust 製の pc-search.exe(pc_native)で探す。exe が使えない時は、Python 版(pc_search.find_perfect_clear)を
別のプロセスで動かす。Python は同時に1つのスレッドしか計算を進められない(GIL)ため、Python 版を裏のスレッドで動かすと、
探索の間(最大3秒)はキー入力・リピート・画面の更新が待たされる。

打ち切り: 番号(世代)を親が進め、探索は自分の依頼の番号と違えば打ち切る(threading.Event と同じ is_set() を持つ
_GenerationCancel を渡す)。番号は共有メモリに置き、子プロセスからも見る。
"""

from __future__ import annotations

import multiprocessing
import threading
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor

from uedock.games.tetris.education import pc_native
from uedock.games.tetris.education.pc_search import TIMEOUT, find_perfect_clear

_shared = None  # 子プロセス側: 親と共有する世代の番号(_init で受け取る)


class _GenerationCancel:
    """依頼した後に世代が進んだら(新しい依頼・打ち切り)立つ合図。"""

    def __init__(self, shared, generation: int) -> None:
        self.shared = shared
        self.generation = generation

    def is_set(self) -> bool:
        return self.shared.value != self.generation


def _init(shared) -> None:
    global _shared
    _shared = shared


def _search(generation: int, board, sequence, hold, can_hold: bool, time_limit: float):
    return find_perfect_clear(
        board, sequence, hold, can_hold=can_hold, time_limit=time_limit, cancel=_GenerationCancel(_shared, generation)
    )


class PcSearchProcess:
    """パフェ探索を1つずつ順に行う。新しい依頼を出すと前の探索は打ち切る。"""

    def __init__(self) -> None:
        self._context = multiprocessing.get_context("spawn")
        self._shared = self._context.Value("i", 0, lock=False)
        self._thread: ThreadPoolExecutor | None = None  # exe の答えを待つスレッド
        self._pool: ProcessPoolExecutor | None = None  # Python 版を動かす子プロセス(exe が使えない時だけ)
        self._pool_lock = threading.Lock()

    def submit(self, board, sequence, hold, can_hold: bool, time_limit: float) -> Future:
        self.cancel()  # 前の探索を打ち切る(すぐ次の依頼に移る)
        args = (self._shared.value, frozenset(board), list(sequence), hold, can_hold, time_limit)
        if self._thread is None:
            self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pc_search")
        return self._thread.submit(self._run, *args)

    def _run(self, generation: int, board, sequence, hold, can_hold: bool, time_limit: float):
        cancel = _GenerationCancel(self._shared, generation)
        if cancel.is_set():
            return TIMEOUT
        try:
            return pc_native.search(board, sequence, hold, can_hold=can_hold, time_limit=time_limit, cancel=cancel)
        except pc_native.SearchUnavailable:
            pass
        with self._pool_lock:
            if cancel.is_set():  # 閉じた後に子プロセスを作らない
                return TIMEOUT
            if self._pool is None:
                # 子プロセスは初めて要る時に起動し、以後は使い回す
                self._pool = ProcessPoolExecutor(
                    max_workers=1, mp_context=self._context, initializer=_init, initargs=(self._shared,)
                )
            future = self._pool.submit(_search, generation, board, sequence, hold, can_hold, time_limit)
        return future.result()

    def cancel(self) -> None:
        self._shared.value += 1

    def close(self) -> None:
        self.cancel()
        if self._thread is not None:
            self._thread.shutdown(wait=False, cancel_futures=True)
            self._thread = None
        with self._pool_lock:
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
                self._pool = None

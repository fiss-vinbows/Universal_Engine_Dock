"""REN を続ける手順の探索を、Rust 製の pc-search.exe(native/pc-search/)で行う。

ren_search.find_ren_plan と同じ規則・同じ順番で探すので、同じ手順を返す。Python 版は1回に数十ms、盤面によっては
1秒を超え、画面のスレッドで計算する無限中あけREN・シミュレーターでは、その間画面が止まる。

- 1回の計算より exe の起動の方が長いので、起動したまま使い回す。UED が終わると標準入力が閉じ、exe も終わる。
- 起動は裏のスレッドで行う。使えるようになるまで(最初の1回など)と、exe が無い・答えない時は、その場で Python 版で探す。
  動かなかった時は、しばらく(RETRY_SEC)してからまた試す(pc_native.py と同じ)。
"""

from __future__ import annotations

import atexit
import queue
import subprocess
import threading
import time

from uedock.games.tetris.education import pc_native, ren_search
from uedock.games.tetris.education.pc_native import RETRY_SEC, SearchUnavailable
from uedock.games.tetris.education.ren_search import RenPlan, RenStep
from uedock.games.tetris.education.rules import COLS

WELL = range(3, 7)  # exe が扱うのは中央4列だけ
ANSWER_SEC = 0.5  # 答えを待つ上限(ふだんは1ms未満)。画面を止めないように短くする
_PROBE = "ren 1 - I -\n"  # 起動の確かめ。答えは none(REN の探索が無い古い exe は error を返す)


def request_text(board, sequence, hold: str | None, can_hold: bool) -> str:
    """pc-search.exe に渡す1行(native/pc-search/src/main.rs の先頭の説明参照)。"""
    cells = ",".join(str(r * COLS + c) for r, c in sorted(board)) or "-"
    return f"ren {int(can_hold)} {hold or '-'} {''.join(sequence) or '-'} {cells}\n"


class RenProcess:
    """起動したまま使う exe。どのスレッドから呼んでもよい(1つずつ順に答える)。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None  # 使える exe(起動の途中は None)
        self._answers: queue.Queue[str] = queue.Queue()
        self._starting: threading.Thread | None = None
        self._retry_at = 0.0

    def ask(self, request: str) -> str:
        """答えの1行。exe が使えなければ SearchUnavailable(起動していなければ、裏で起動を始める)。"""
        with self._lock:
            if self._proc is None:
                if self._starting is None and time.monotonic() >= self._retry_at:
                    self._starting = threading.Thread(target=self._run, name="ren_search", daemon=True)
                    self._starting.start()
                raise SearchUnavailable("まだ使えない")
            try:
                self._proc.stdin.write(request)
                self._proc.stdin.flush()
                return self._answers.get(timeout=ANSWER_SEC)
            except (OSError, ValueError, queue.Empty) as exc:
                self._stop()  # 遅れて届いた答えを、次の依頼の答えと取り違えないように止める
                raise SearchUnavailable("答えが無い") from exc

    def reject(self) -> None:
        """答えが読めなかった時に呼ぶ。しばらく Python 版を使う。"""
        with self._lock:
            self._stop()

    def close(self) -> None:
        with self._lock:
            self._stop()

    def wait_ready(self, timeout: float) -> bool:
        """起動を待つ(試験用)。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if self._proc is not None:
                    return True
                if self._starting is None:
                    return False
            time.sleep(0.01)
        return False

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        self._retry_at = time.monotonic() + RETRY_SEC
        if proc is not None:
            proc.kill()

    def _run(self) -> None:
        """起動して、答えを読み続ける(裏のスレッド)。"""
        proc = None
        answers: queue.Queue[str] = queue.Queue()
        try:
            proc = subprocess.Popen(
                [str(pc_native.PC_SEARCH_EXE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, creationflags=pc_native._WINDOW_FLAGS,
            )
            proc.stdin.write(_PROBE)
            proc.stdin.flush()
            ready = proc.stdout.readline().strip() == "none"
        except (OSError, ValueError):
            ready = False
        with self._lock:
            self._starting = None
            if ready:
                self._proc, self._answers = proc, answers
            else:
                self._retry_at = time.monotonic() + RETRY_SEC
        if proc is None:
            return
        with proc:  # 抜ける時に、標準入出力を閉じて終わりを待つ
            try:
                while ready and (line := proc.stdout.readline()):
                    answers.put(line)
            except (OSError, ValueError):
                pass
            proc.kill()


_process = RenProcess()
atexit.register(_process.close)


def find_ren_plan(board, sequence: list[str], hold: str | None, can_hold: bool, well: range) -> RenPlan | None:
    """RENが最も長く続く手順。exe で探し、使えなければその場で Python 版で探す。引数と答えは ren_search.find_ren_plan と同じ。"""
    if well == WELL:
        try:
            text = _process.ask(request_text(board, sequence, hold, can_hold))
            try:
                steps = pc_native.parse_result(text)
            except ValueError as exc:
                _process.reject()
                raise SearchUnavailable(text) from exc
            if steps is None:
                return None
            visible = len(sequence) + (1 if hold is not None else 0)
            return RenPlan(tuple(RenStep(s.piece, s.cells, s.use_hold) for s in steps), visible)
        except SearchUnavailable:
            pass
    return ren_search.find_ren_plan(board, sequence, hold, can_hold, well)

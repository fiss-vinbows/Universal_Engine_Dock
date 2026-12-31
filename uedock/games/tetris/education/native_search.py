"""テトリスの探索(REN を続ける手順・6-3積み・中あけ積み・操作手順・置ける場所)を、Rust 製の pc-search.exe(native/pc-search/)で行う。

Python 版(ren_search・six_three・ren_stack・srs_reach)と同じ規則・同じ順番で探すので、同じ答えを返す。Python 版は1回に
数ms〜数百msかかり、画面のスレッドで計算する所では、その間画面が止まる。規則を変える時は、Python 版と Rust 版の両方を変える
(tests/tetris/test_native_search.py が突き合わせる)。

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
from functools import lru_cache

from uedock.games.tetris.education import pc_native, ren_search, ren_stack, six_three
from uedock.games.tetris.education.pc_native import RETRY_SEC, SearchUnavailable
from uedock.games.tetris.education.ren_search import RenPlan, RenStep
from uedock.games.tetris.education.ren_stack import RenStackMove
from uedock.games.tetris.education.rules import COLS, ROWS, GameState
from uedock.games.tetris.education.six_three import SixThreeMove
from uedock.games.tetris.engine import srs_reach

WELL = range(3, 7)  # REN の手順で exe が扱うのは中央4列だけ
ANSWER_SEC = 0.5  # 答えを待つ上限(ふだんは1ms未満)。画面を止めないように短くする
PROTOCOL = "3"  # native/pc-search/src/main.rs の PROTOCOL と同じ値。違う(古い)exe は使わない


def _cells_text(cells) -> str:
    return ",".join(str(r * COLS + c) for r, c in sorted(cells)) or "-"


def request_text(kind: str, board, sequence, hold: str | None, can_hold: bool) -> str:
    """pc-search.exe に渡す1行(native/pc-search/src/main.rs の先頭の説明参照)。"""
    return f"{kind} {int(can_hold)} {hold or '-'} {''.join(sequence) or '-'} {_cells_text(board)}\n"


class SearchProcess:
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
                    self._starting = threading.Thread(target=self._run, name="native_search", daemon=True)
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
            proc.stdin.write("version\n")
            proc.stdin.flush()
            ready = proc.stdout.readline().strip() == PROTOCOL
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


_process = SearchProcess()
atexit.register(_process.close)


def _ask(request: str, parse):  # noqa: ANN001, ANN202
    """exe の答えを parse で読んだもの(none なら None)。exe が使えない・答えが読めなければ SearchUnavailable。"""
    text = _process.ask(request).strip()
    if text == "none":
        return None
    try:
        return parse(text)
    except (ValueError, KeyError) as exc:
        _process.reject()
        raise SearchUnavailable(text) from exc


def find_ren_plan(board, sequence: list[str], hold: str | None, can_hold: bool, well: range) -> RenPlan | None:
    """RENが最も長く続く手順(ren_search.find_ren_plan)。"""

    def parse(text: str) -> RenPlan:
        steps = tuple(RenStep(s.piece, s.cells, s.use_hold) for s in pc_native.parse_result(text))
        return RenPlan(steps, len(sequence) + (1 if hold is not None else 0))

    if well == WELL:
        try:
            return _ask(request_text("ren", board, sequence, hold, can_hold), parse)
        except SearchUnavailable:
            pass
    return ren_search.find_ren_plan(board, sequence, hold, can_hold, well)


def _best_move(kind: str, module, move_type, board, current: str, hold: str | None, nexts: list[str], can_hold: bool):  # noqa: ANN001, ANN202
    def parse(text: str):  # noqa: ANN202
        move, score = text.split(" ")
        (step,) = pc_native.parse_result(move)
        return move_type(step.piece, step.cells, step.use_hold, float(score))

    try:
        return _ask(request_text(kind, board, [current, *nexts], hold, can_hold), parse)
    except SearchUnavailable:
        return module.best_move(board, current, hold, nexts, can_hold)


def best_six_three(board, current: str, hold: str | None, nexts: list[str], can_hold: bool = True) -> SixThreeMove | None:
    """6-3積みの1手(six_three.best_move)。"""
    return _best_move("six_three", six_three, SixThreeMove, board, current, hold, nexts, can_hold)


def best_ren_stack(board, current: str, hold: str | None, nexts: list[str], can_hold: bool = True) -> RenStackMove | None:
    """中あけ積みの1手(ren_stack.best_move)。"""
    return _best_move("ren_stack", ren_stack, RenStackMove, board, current, hold, nexts, can_hold)


def _spots(text: str) -> frozenset:
    if text == "-":
        return frozenset()
    # exe はマスを座標の小さい順に並べて返す(srs_reach の組と同じ順)
    return frozenset(tuple(divmod(int(n), COLS) for n in spot.split(",")) for spot in text.split(";"))


@lru_cache(maxsize=4096)
def lock_positions(board: frozenset, piece: str) -> tuple[frozenset, frozenset]:
    """届く置き場所と、そのうち最後の操作が回転で収まる物(srs_reach.lock_positions)。"""

    def parse(text: str) -> tuple[frozenset, frozenset]:
        plain, spin = text.split(" ")
        return _spots(plain), _spots(spin)

    try:
        return _ask(f"reach {piece} {_cells_text(board)}\n", parse)
    except SearchUnavailable:
        return srs_reach.lock_positions(board, piece)


_OPS = {"L": "←", "R": "→", "Z": "左回転", "X": "右回転", "D": "↓"}


def find_path_min_soft(state: GameState, piece: str, target, *, spin_entry: bool = False) -> tuple[tuple[str, ...], int] | None:
    """ソフトドロップの区間数が最も少ない操作手順と、その区間数(srs_reach.find_path_min_soft)。"""

    def parse(text: str) -> tuple[tuple[str, ...], int]:
        ops, sections = text.split(" ")
        path = [] if ops == "-" else [_OPS[op] for op in ops]
        return srs_reach._compress([*path, "ハードドロップ"]), int(sections)

    goal = set(target)
    if len(goal) == 4 and all(0 <= r < ROWS and 0 <= c < COLS for r, c in goal):
        cells = _cells_text((r, c) for r, row in enumerate(state.board) for c, cell in enumerate(row) if cell is not None)
        try:
            return _ask(f"path {int(spin_entry)} {piece} {_cells_text(goal)} {cells}\n", parse)
        except SearchUnavailable:
            pass
    return srs_reach.find_path_min_soft(state, piece, target, spin_entry=spin_entry)

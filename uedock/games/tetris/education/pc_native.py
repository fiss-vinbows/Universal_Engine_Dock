"""パーフェクトクリア(パフェ)の探索を、Rust 製の pc-search.exe(native/pc-search/)で行う。

pc_search.find_perfect_clear と同じ規則・同じ順番で探すので、時間切れでなければ同じ手順を返す。Python 版は空の盤面で
1〜3秒かかり、時間切れでパフェを見逃すことがあった。

- 1回の探索ごとに exe を起動する(起動は数十ms)。打ち切る時は exe を止めるだけで済み、使わない間は何も残らない。
- exe が無い・起動できない・答えない時は SearchUnavailable。呼び出す側は Python 版で探す。セキュリティソフトが調べている間だけ
  動かないことがあるので、しばらく(RETRY_SEC)してからまた試す。
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from uedock.engine_registry import bundled_engine
from uedock.games.tetris.education.pc_search import TIMEOUT, PCStep, find_perfect_clear
from uedock.games.tetris.education.rules import COLS
from uedock.paths import app_root

# 配布物では engines/pc-search/ に置く。ソースから起動した時に engines/ に無ければ、native/ のビルド結果を使う
PC_SEARCH_EXE = bundled_engine(
    "pc-search/pc-search.exe", app_root() / "native" / "pc-search" / "target" / "release" / "pc-search.exe"
)

RETRY_SEC = 60.0  # exe が動かなかった後、また試すまでの時間
GRACE_SEC = 2.0  # 時間の上限を過ぎてから、答えが無いとみなすまでの時間
_POLL_SEC = 0.02  # 打ち切りの合図を見る間隔
_WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # 黒い窓を出さない

_retry_at: dict[Path, float] = {}  # 動かなかった exe と、また試す時刻


class SearchUnavailable(Exception):
    """exe で探せなかった(パフェが無いのとは別)。"""


def available(exe: Path | None = None) -> bool:
    exe = exe or PC_SEARCH_EXE
    return time.monotonic() >= _retry_at.get(exe, 0.0) and exe.exists()


def request_text(board, sequence, hold: str | None, can_hold: bool, time_limit: float) -> str:
    """pc-search.exe に渡す1行(native/pc-search/src/main.rs の先頭の説明参照)。"""
    cells = ",".join(str(r * COLS + c) for r, c in sorted(board)) or "-"
    limit = max(int(time_limit * 1000), 1)
    return f"pc {limit} {int(can_hold)} {hold or '-'} {''.join(sequence) or '-'} {cells}\n"


def parse_result(text: str):
    """pc-search.exe の答え。find_perfect_clear と同じ形(手順のリスト・None・TIMEOUT)。読めなければ ValueError。"""
    text = text.strip()
    if text == "none":
        return None
    if text == "timeout":
        return TIMEOUT
    steps = []
    for part in text.split(";"):
        head, cells = part.split(":")
        piece, hold = head
        steps.append(PCStep(piece, tuple(divmod(int(n), COLS) for n in cells.split(",")), hold == "1"))
    return steps


def search(board, sequence, hold: str | None, *, can_hold: bool = True, time_limit: float, cancel=None, exe: Path | None = None):
    """exe でパフェを探す。答えは find_perfect_clear と同じ形。探せなければ SearchUnavailable。

    cancel: 打ち切りの合図(is_set() を持つもの)。立ったら exe を止めて TIMEOUT を返す。
    """
    exe = exe or PC_SEARCH_EXE
    if not available(exe):
        raise SearchUnavailable(str(exe))
    try:
        proc = subprocess.Popen(
            [str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            creationflags=_WINDOW_FLAGS,
        )
        request: str | None = request_text(board, sequence, hold, can_hold, time_limit)
        give_up = time.monotonic() + time_limit + GRACE_SEC
        while True:
            try:
                return parse_result(proc.communicate(request, timeout=_POLL_SEC)[0])
            except subprocess.TimeoutExpired:
                request = None  # 依頼を渡すのは最初の1回だけ
            cancelled = cancel is not None and cancel.is_set()
            if cancelled or time.monotonic() > give_up:
                proc.kill()
                proc.communicate()
                if cancelled:
                    return TIMEOUT
                raise SearchUnavailable("答えが無い")
    except (OSError, ValueError, SearchUnavailable) as exc:
        _retry_at[exe] = time.monotonic() + RETRY_SEC
        raise SearchUnavailable(str(exc)) from exc


def find_pc(board, sequence, hold: str | None, *, can_hold: bool = True, time_limit: float, cancel=None):
    """パフェの手順。exe で探し、使えなければその場で Python 版で探す(別スレッドから呼ぶ)。"""
    try:
        return search(board, sequence, hold, can_hold=can_hold, time_limit=time_limit, cancel=cancel)
    except SearchUnavailable:
        return find_perfect_clear(board, sequence, hold, can_hold=can_hold, time_limit=time_limit, cancel=cancel)

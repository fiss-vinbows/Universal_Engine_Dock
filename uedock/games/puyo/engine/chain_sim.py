"""盤面から連鎖を再現する(ぷよぷよテトリス2 のルール・得点、ama の core/chain.h と同じ表)

用途: 点滅から復元した発火直前の盤面(引き金込み)から、連鎖数・点数・終了後の盤面を先に求める。
14連鎖(63個→1個)が、段の間の落下で盤面が0.3秒安定するたびに「連鎖終了」と
判定されて 3+3+3+2+1 の5つに割れた。再現した終了後の盤面が観測されるまで連鎖を終えないようにする。

ルール: 13段目(row=0)のぷよは連結に数えず消えない(落ちるだけ)。おじゃまは消える組に隣接すると消える。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations_with_replacement

from ..vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE
from .puyo_field import COLS, ROWS

COLOR_BONUS = (0, 0, 3, 6, 12, 24)
GROUP_BONUS = (0, 0, 0, 0, 0, 2, 3, 4, 5, 6, 7, 10)
POWER = (0, 8, 16, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 480, 512)

# 同時消しの色数を点数から割り出す時に考える、1段で消える個数の上限
MAX_SINGLE_CLEAR = 18


@dataclass(frozen=True)
class ChainResult:
    steps: int  # 連鎖数
    score: int  # 点数(全消しボーナスは含まない)
    cleared: int  # 消えた個数(おじゃま込み)
    final: list[list[str]]  # 連鎖後の盤面
    step_cleared: tuple[int, ...] = ()  # 段ごとに消えた個数(おじゃま込み)
    step_totals: tuple[int, ...] = ()  # 各段が終わった時点の点数の合計(ゲームの点数表示と段ごとに比べる)


def _points(count: int, power: int, colors: int, group_bonus: int) -> int:
    """1段の点数。count は消えた色ぷよの個数、group_bonus は連結ボーナスの合計。"""
    return count * 10 * max(1, min(999, power + COLOR_BONUS[min(colors, 5)] + group_bonus))


@lru_cache(maxsize=1)
def _single_score_colors() -> dict[int, set[int]]:
    """1連鎖の点数 → その点数になる消し方の色数(すべて)。"""
    out: dict[int, set[int]] = {}
    for groups in range(1, MAX_SINGLE_CLEAR // 4 + 1):
        for sizes in combinations_with_replacement(range(4, MAX_SINGLE_CLEAR + 1), groups):
            if sum(sizes) > MAX_SINGLE_CLEAR:
                continue
            bonus = sum(GROUP_BONUS[min(11, n)] for n in sizes)
            for colors in range(1, groups + 1):
                out.setdefault(_points(sum(sizes), POWER[0], colors, bonus), set()).add(colors)
    return out


def simultaneous_colors(steps: int, score: int) -> int:
    """1連鎖の点数から、同時に消える色の数(2以上)を割り出す。1色の時・2連鎖以上・点数だけでは決まらない時は 0。
    エンジンの応答には連鎖数と点数しか無いので、点数の規則から逆に求める(例: 450点 = 9個×10×(2色 3 + 5個の連結 2))。"""
    colors = _single_score_colors().get(score, set()) if steps == 1 else set()
    return max(colors) if len(colors) == 1 and max(colors) >= 2 else 0


def _groups(cells: list[list[str]]) -> list[list[tuple[int, int]]]:
    """同色4個以上の連結(13段目は含めない)。"""
    seen = [[False] * COLS for _ in range(ROWS)]
    groups: list[list[tuple[int, int]]] = []
    for r in range(1, ROWS):
        for c in range(COLS):
            color = cells[r][c]
            if color not in GAME_COLORS or seen[r][c]:
                continue
            seen[r][c] = True
            stack = [(r, c)]
            group: list[tuple[int, int]] = []
            while stack:
                y, x = stack.pop()
                group.append((y, x))
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 1 <= ny < ROWS and 0 <= nx < COLS and not seen[ny][nx] and cells[ny][nx] == color:
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            if len(group) >= 4:
                groups.append(group)
    return groups


def drop(cells: list[list[str]]) -> list[list[str]]:
    out = [[EMPTY] * COLS for _ in range(ROWS)]
    for c in range(COLS):
        w = ROWS - 1
        for r in range(ROWS - 1, -1, -1):
            if cells[r][c] != EMPTY:
                out[w][c] = cells[r][c]
                w -= 1
    return out


def pop_step(board: list[list[str]], step: int) -> tuple[list[list[str]], int, int] | None:
    """落ち切った盤面を1段だけ進める。返り値は (消えて落ちた後の盤面, その段の点数, 消えた個数(おじゃま込み))。消えなければ None。
    step は何段目か(0から)。"""
    groups = _groups(board)
    if not groups:
        return None
    pop: set[tuple[int, int]] = set()
    colors: set[str] = set()
    group_bonus = 0
    for g in groups:
        pop.update(g)
        colors.add(board[g[0][0]][g[0][1]])
        group_bonus += GROUP_BONUS[min(11, len(g))]
    # 隣接するおじゃまも消える(得点の個数には含めない: ama と同じ)
    garbage: set[tuple[int, int]] = set()
    for y, x in pop:
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 1 <= ny < ROWS and 0 <= nx < COLS and board[ny][nx] == GARBAGE:
                garbage.add((ny, nx))
    power = POWER[min(step, len(POWER) - 1)]
    points = _points(len(pop), power, len(colors), group_bonus)
    after = [row[:] for row in board]
    for y, x in pop | garbage:
        after[y][x] = EMPTY
    return drop(after), points, len(pop) + len(garbage)


def simulate_chain(cells: list[list[str]], first_step: int = 0) -> ChainResult:
    """盤面を落下させてから連鎖を最後まで進める。first_step は、連鎖の途中の盤面から続ける時の、もう済んだ段数(倍率が変わる)。
    返す段数と点数は、ここから先の分だけ。"""
    board = drop(cells)
    score = 0
    per_step: list[int] = []
    totals: list[int] = []
    while (step := pop_step(board, first_step + len(per_step))) is not None:
        board, points, cleared = step
        score += points
        per_step.append(cleared)
        totals.append(score)
    return ChainResult(steps=len(per_step), score=score, cleared=sum(per_step), final=board, step_cleared=tuple(per_step), step_totals=tuple(totals))

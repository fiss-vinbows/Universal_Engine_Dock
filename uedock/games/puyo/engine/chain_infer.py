"""連鎖の途中で見えた盤面とゲームの点数から、連鎖全体(連鎖数・点数)を逆算する。

13段目のぷよは画面に見えないが、下が消えて落ちてくれば色と列が分かる。そこで13段目を「中身の分からないぷよ」として連鎖を進め、
落ちて見えた時に観測の色を当てはめる。観測を逃した段は候補を全部試し、ゲームの段ごとの合計と合うものを残す。
発火直前の盤面そのもの(見える所)が違っていた時は、途中の盤面から残りの連鎖を再現し、その後の段の点数で確かめる。
答えが1つに決まらない時は None を返す(推測で表示を変えない)。
"""

from __future__ import annotations

from itertools import product

from ..vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE
from .chain_sim import ChainResult, drop, pop_step, simulate_chain
from .puyo_field import COLS, ROWS

Board = list[list[str]]

ALL_CLEAR_SCORE = 2100  # 全消しの点。最後の段と一緒に合計へ入る
SPAWN_COL = 2  # 出現位置(3列目12段目)は、観測では常に空として扱われる
MAX_GUESS = 2  # 観測を逃した段で、一度に候補を試す13段目のぷよの数の上限
MAX_NODES = 150  # 試す段の数の上限(1フレームの処理を長くしない)
RESUME_BOARDS = 8  # 途中からの再現に使う、新しい方からの盤面の数


def totals_fit(step_totals: tuple[int, ...], totals: list[int]) -> bool:
    """ゲームの点数表示で読んだ合計が、すべて再現のどれかの段の合計か(読み逃した段はあってよい)。"""
    last = step_totals[-1] if step_totals else 0
    return all(t in step_totals or t == last + ALL_CLEAR_SCORE for t in totals)


def _same(board: Board, seen: Board, skip: set[tuple[int, int]] = frozenset()) -> bool:
    """見える所(12段目から下、出現位置を除く)が同じか。"""
    return all(
        board[r][c] == seen[r][c]
        for r in range(ROWS - 1, 0, -1) for c in range(COLS)
        if (r, c) not in skip and (r, c) != (1, SPAWN_COL)
    )


def _matches(board: Board, seen: list[Board]) -> int:
    """board からの連鎖の各段の後の盤面のうち、観測されたものの数。"""
    board = drop(board)
    n = k = 0
    while (step := pop_step(board, k)) is not None:
        board = step[0]
        k += 1
        n += any(_same(board, s) for s in seen)
    return n


def infer_chain(before: Board, seen: list[Board], totals: list[int]) -> tuple[ChainResult, Board] | None:
    """発火直前の盤面の13段目を、落ちてきたぷよから決め直した (再現, 発火直前の盤面)。今の再現が観測と合う・決まらない時は None。
    seen は連鎖中に見えた盤面(古い順)、totals はゲームの点数表示で読んだ、段ごとの連鎖の点数の合計。"""
    start = drop([row[:] for row in before])
    now = simulate_chain(start)
    now_key = (totals_fit(now.step_totals, totals), _matches(start, seen))
    prior = {c: start[0][c] for c in range(COLS) if start[1][c] != EMPTY}
    token = {f"?{c}": c for c in prior}
    board = [row[:] for row in start]
    for name, c in token.items():
        board[0][c] = name
    colors = [x for x in GAME_COLORS if any(x in row for row in start)]
    found: dict[tuple, tuple[int, dict[int, str]]] = {}
    nodes = 0

    def walk(board: Board, k: int, score: int, matched: int, known: dict[int, str]) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_NODES:
            return
        fallen = [(r, c) for r in range(1, ROWS) for c in range(COLS) if board[r][c] in token]
        fits = [s for s in seen if _same(board, s, set(fallen))] if k else []
        matched += bool(fits)
        past = any(t > score for t in totals)  # この段より後の点数をもう読んでいる
        options: list[tuple[str, ...]]
        if not fallen:
            options = [()]
        elif fits:
            # 落ちる途中の観測では欠けて見えることがあるので、最後に見えたものを使う
            options = [tuple(fits[-1][r][c] if (r, c) != (1, SPAWN_COL) else prior[SPAWN_COL] for r, c in fallen)]
        elif past and len(fallen) <= MAX_GUESS:
            options = list(product([EMPTY, GARBAGE, *colors], repeat=len(fallen)))
        else:
            options = [tuple(prior[token[board[r][c]]] for r, c in fallen)]
        for values in options:
            b, got = [row[:] for row in board], dict(known)
            for (r, c), v in zip(fallen, values):
                got[token[board[r][c]]] = v
                b[r][c] = v
            step = pop_step(b, k)
            if step is None:
                cells = [row[:] for row in start]
                for c, v in got.items():
                    cells[0][c] = v
                key = (matched, tuple(cells[0]))
                found[key] = (matched, got)
                continue
            total = score + step[1]
            if any(score < t < total for t in totals):
                continue  # ゲームの点数がこの段の前後のどちらとも違う
            walk(step[0], k + 1, total, matched, got)

    walk(board, 0, 0, 0, {})
    if nodes > MAX_NODES:
        return None
    best: list[tuple[ChainResult, Board]] = []
    best_matched = -1
    for matched, got in found.values():
        cells = [row[:] for row in start]
        for c, v in got.items():
            cells[0][c] = v
        result = simulate_chain(cells)
        if not totals_fit(result.step_totals, totals) or matched < best_matched:
            continue
        if matched > best_matched:
            best, best_matched = [], matched
        best.append((result, cells))
    if not best or (True, best_matched) <= now_key or len({(r.steps, r.score) for r, _ in best}) != 1:
        return None
    # 点数が同じなら、今の記憶にいちばん近いもの
    return min(best, key=lambda x: sum(x[1][0][c] != start[0][c] for c in range(COLS)))


def resume_chain(seen: list[Board], totals: list[int]) -> ChainResult | None:
    """途中で見えた盤面から残りの連鎖を再現する。その後の段の点数が1つ以上合って、答えが1つに決まる時だけ返す。"""
    found: dict[tuple[int, int], ChainResult] = {}
    for board in reversed(seen[-RESUME_BOARDS:]):
        for j in range(len(totals) - 1):
            rest = simulate_chain(board, first_step=j + 1)
            whole = tuple(totals[j] + t for t in rest.step_totals)
            # 読み逃した段があると段数がずれて倍率が合わないので、続く段から順に全部合うものだけを採る
            later = totals[j + 1:]
            if rest.steps < len(later) or not totals_fit(whole[:len(later)], later) or whole[0] != later[0]:
                continue
            result = ChainResult(
                steps=j + 1 + rest.steps, score=whole[-1], cleared=rest.cleared, final=rest.final,
                step_cleared=(0,) * (j + 1) + rest.step_cleared, step_totals=tuple(totals[:j + 1]) + whole,
            )
            found[(result.steps, result.score)] = result
    return next(iter(found.values())) if len(found) == 1 else None


def hidden_row_settled(before: Board, seen: list[Board], known: frozenset[int] = frozenset()) -> bool:
    """発火直前の盤面 before からの連鎖が、13段目の中身によって変わらないか。
    12段目まで埋まった列の上には、見えないぷよがあるかもしれない(before の13段目は推測)。その列が消えて落ちてくるまでは中身が
    分からないので、落ちてきた後の盤面が seen(連鎖中に見えた盤面)に無い列が残っていれば False。落ちてこない列は結果に関わらない。
    known は、置いた手を教わっていて13段目の中身が分かっている列。"""
    board = drop(before)
    heights = {c: sum(row[c] != EMPTY for row in board) for c in range(COLS) if board[1][c] != EMPTY}
    unseen: set[int] = set(heights) - known
    fell: set[int] = set()
    k = 0
    while unseen and (step := pop_step(board, k)) is not None:
        board = step[0]
        k += 1
        fell |= {c for c in unseen if sum(row[c] != EMPTY for row in board) < heights[c]}
        if fell & unseen and any(_same(board, s) for s in seen):
            unseen -= fell
    return not (fell & unseen)

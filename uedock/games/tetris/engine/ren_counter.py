"""支援モードで、今続いている REN と B2B を盤面の変わり方から数える。

思考エンジンは、局面を渡し直すたびに REN と B2B も受け取らないと「続いていない」とみなす。C4W を撃っている途中で
0 と伝えると、まだ積み込み中と考えて、消さずに積む手を返した(高さ8の C4W で、消す手は 0/12 回。正しく伝えると 12/12 回)。

【数え方】前の手番の盤面に「ミノを置く → 揃った行を消す → おじゃまがせり上がる」を全部当てはめ、今の盤面と一番合うものを
採る。最初はマスの数の増減だけで数えていたが、実機の C4W では、せり上がりと設置が別々に見えた時・画面の上に隠れていた
行が下りてきた時・演出の光で数マス読み違えた時に、消したかどうかを取り違えた(12/30 の実機ログ)。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from uedock.games.tetris.education.rules import _SHAPES

COLS = 10
FULL = (1 << COLS) - 1
MAX_LINES = 4  # 1手で消える行の上限
MAX_RISE = 10  # 1手番の間のせり上がりの上限
UNREADABLE = 14  # これより多く合わなければ、1手での変化ではない(読めない間に何手も進んだ、次の対局が始まった)

Rows = tuple[int, ...]  # 盤面の各行(上から)を、埋まった列のビットで表したもの


def _orientations(piece: str) -> list[tuple[tuple[int, int], ...]]:
    seen = set()
    for shape in _SHAPES[piece]:
        top, left = min(r for r, _ in shape), min(c for _, c in shape)
        seen.add(tuple(sorted((r - top, c - left) for r, c in shape)))
    return sorted(seen)


_ORIENTATIONS = {piece: _orientations(piece) for piece in _SHAPES}


def rows_of(grid: Sequence[Sequence[str | None]]) -> Rows:
    return tuple(sum(1 << c for c, cell in enumerate(row) if cell is not None) for row in grid)


def _placements(base: Rows, pieces: Iterable[str], *, floating: bool = False) -> Iterator[Rows]:
    """baseにミノを1つ置いた盤面(揃った行は消さない)を全部返す。floating: 接地していない途中の位置も含める。"""
    height = len(base)
    for piece in pieces:
        for shape in _ORIENTATIONS[piece]:
            for left in range(COLS - max(c for _, c in shape)):
                masks: dict[int, int] = {}
                for r, c in shape:
                    masks[r] = masks.get(r, 0) | 1 << (left + c)
                fitted = False
                # 上から下へ見て、置けなくなる1つ手前が接地した位置。全部が画面の外になる置き方は負けなので見ない
                for top in range(-max(masks), height + 1):
                    fits = all(top + r < height and (top + r < 0 or not base[top + r] & m) for r, m in masks.items())
                    if fitted and (floating or not fits):
                        placed = list(base)
                        for r, m in masks.items():
                            if top - 1 + r >= 0:
                                placed[top - 1 + r] |= m
                        yield tuple(placed)
                    fitted = fits


def _outcomes(base: Rows, pieces: Iterable[str]) -> dict[tuple[Rows, int], None]:
    """baseにミノを1つ置いて揃った行を消した盤面と、消えた行数。上から下りてきた行(中身は分からない)は -1。"""
    # 一番上の行まで積まれていれば、消えた分だけ画面の外のブロックが下りてくる
    from_above = -1 if base[0] else 0
    found: dict[tuple[Rows, int], None] = {}
    for placed in _placements(base, pieces):
        kept = tuple(row for row in placed if row != FULL)
        lines = len(base) - len(kept)
        found[(from_above,) * lines + kept, lines] = None
    return found


@dataclass(frozen=True)
class _Match:
    cost: int  # 今の盤面と合わないマスの数
    lines: int  # 消えた行数
    board: Rows  # 当てはめた盤面(読み違いを除いた、今の盤面の見込み)


def match_turn(base: Rows, now: Rows, pieces: Iterable[str], *, may_hold: bool = False) -> _Match | None:
    """baseから1手でnowになったとみて、一番合う置き方・消えた行数・せり上がりを求める。

    may_hold: 何も置かれていない(空の HOLD へ入れただけ)場合も含める。
    """
    height = len(now)
    garbage = 0  # せり上がったおじゃまは穴が1つなので、下から9マス以上の行が続く
    for row in reversed(now):
        if row.bit_count() < COLS - 1:
            break
        garbage += 1
    best: _Match | None = None
    outcomes = _outcomes(base, pieces)
    if may_hold:
        outcomes[base, 0] = None
    for board, lines in outcomes:
        for rise in range(min(garbage, MAX_RISE) + 1):
            limit = best.cost if best is not None else COLS * height
            cost = 0
            for row, seen in zip(board[rise:], now):
                if row >= 0:
                    cost += (row ^ seen).bit_count()
                    if cost >= limit:
                        break
            if cost < limit:
                top = tuple(seen if row < 0 else row for row, seen in zip(board[rise:], now))
                best = _Match(cost, lines, top + now[height - rise :])
    return best


class RenCounter:
    def __init__(self) -> None:
        self.combo = 0  # 続けて消した回数(TBP の combo と同じ数え方。1回目の消去で 1)
        self.back_to_back = False
        self._bases: tuple[Rows, ...] = ()  # 今の手番の始めの盤面(読んだままと、見込み)
        # 今の手番の始めの判定。演出が収まって読み直せた時に、よりよく合えば直す
        self._before: tuple[tuple[Rows, ...], int, bool, tuple[str, ...], bool] | None = None
        self._cost = 0

    @property
    def started(self) -> bool:
        """比べる盤面(手番の始めの盤面)があるか。"""
        return bool(self._bases)

    def reset(self) -> None:
        self.__init__()

    def observe(self, rows: Rows, *, locked: bool, pieces: Iterable[str | None] = (), spin: bool = False) -> None:
        """今の盤面(揃った行は除いておく)を伝える。

        locked: 前のミノが置かれて次の手番になったか。pieces: 置かれたかもしれないミノ(分からなければ全種類とみる)。
        spin: 置いた手が T スピンだと分かっているか。
        """
        if locked and self._bases:
            known = tuple(dict.fromkeys(p for p in pieces if p in _SHAPES)) or tuple(_SHAPES)
            self._before = (self._bases, self.combo, self.back_to_back, known, spin)
            self._cost = COLS * len(rows)
            self._judge(rows, first=True)
        elif not self._bases:
            self._bases = (rows,)
        elif self._before is not None and self._cost > 0:
            self._judge(rows, first=False)

    def unexplained(self, rows: Rows, pieces: Iterable[str | None]) -> int:
        """今の盤面が、手番の始めの盤面から1手で説明できないマスの数。演出で乱れた読み取りを見分けるのに使う。"""
        known = tuple(dict.fromkeys(p for p in pieces if p in _SHAPES)) or tuple(_SHAPES)
        costs = [m.cost for base in self._bases if (m := match_turn(base, rows, known, may_hold=True)) is not None]
        return min(costs, default=0)

    def is_own_piece(self, rows: Rows, pieces: Iterable[str | None]) -> bool:
        """手番の始めの盤面から増えたマスが、下りてきた(置いた)piecesのどれかの一部か。

        着地の光で全部は読めないことがあり、ソフトドロップで積み上がりの間を通る途中を読むこともある。
        """
        known = tuple(dict.fromkeys(p for p in pieces if p in _SHAPES))
        return any(
            sum(now.bit_count() - was.bit_count() for was, now in zip(base, rows)) >= 2  # 1マスだけなら、隠れていたブロックかもしれない
            and all(not was & ~now for was, now in zip(base, rows))
            and any(all(not now & ~put for now, put in zip(rows, placed)) for placed in _placements(base, known, floating=True))
            for base in self._bases
        )

    def _judge(self, rows: Rows, *, first: bool) -> None:
        bases, combo, back_to_back, pieces, spin = self._before
        found = [m for base in bases if (m := match_turn(base, rows, pieces)) is not None]
        best = min(found, key=lambda m: m.cost, default=None)
        if best is None or best.cost > UNREADABLE:
            if first:  # 1手での変化ではない。続いているとは言えない
                self.combo, self.back_to_back, self._bases = 0, False, (rows,)
            return
        if best.cost >= self._cost:
            return
        self._cost = best.cost
        self._bases = (rows,) if best.board == rows else (rows, best.board)
        if best.lines:
            self.combo = combo + 1
            self.back_to_back = best.lines == MAX_LINES or spin
        else:
            self.combo, self.back_to_back = 0, back_to_back

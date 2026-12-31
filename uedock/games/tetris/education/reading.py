"""シミュレーターの読み筋: 見えているミノで置く手順を1手目から最終手まで並べ、狙いの根拠を文章にする。

- 手順は、思考エンジンの読み筋(TBP の拡張 "plan")やパフェ探索の手順。シミュレーターのルールで1手ずつ盤面に置き、
  そのミノを持っているか・出現位置から届くかを確かめる(LineReplay)。確かめられない手から先は使わない。
- 根拠の文章は、手順を置いた盤面から数えられる事実だけで書く(どの手で置いたマスが何手目に消えるか、Tスピンの屋根を
  どの手が作るか、穴や段差が増えたか)。エンジンは手の評価値や理由を返さないので、エンジンの考えとしては書かない。
- 文は1文ずつを1つの f-string にし、つなげずに持つ(表示の言語の訳は1文ごとに探すため)。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache

from uedock.games.tetris.education.native_search import find_path_min_soft
from uedock.games.tetris.education.rules import COLS, PIECES, ROWS, Cell, GameState
from uedock.games.tetris.engine.srs_reach import lock_positions, perform_path

UNKNOWN = "?"  # まだ見えていないミノ(パフェの最後の手で、HOLDと入れ替えることがある)
Grid = tuple[tuple[str | None, ...], ...]

# 大きな消しの火力(送るおじゃまの段数。ぷよぷよテトリス2)。BtoB が続いていれば、パフェ以外は1段増える
PERFECT = "パーフェクトクリア"
ATTACK = {"TSS": 2, "TSD": 4, "TST": 6, "テトリス": 4, PERFECT: 10}


@dataclass(frozen=True)
class PlannedMove:
    """読み筋の1手(確かめる前)。cells はその手を置く直前の盤面の座標(22行)。"""

    piece: str
    cells: tuple[Cell, ...]
    spin: bool = False  # Tスピンで入れる手


@dataclass(frozen=True)
class LineStep:
    """盤面に置いて確かめた1手。"""

    number: int  # 何手目か(1から)
    piece: str
    use_hold: bool
    cells: tuple[Cell, ...]
    path: tuple[str, ...]  # 操作手順
    before: Grid
    after: Grid
    cleared: tuple[int, ...]  # 消えた行(消える前の行番号)
    clear_name: str | None  # 消した役の名前(消さなければ None)
    combo: int
    back_to_back: int
    hold: str | None  # 置いた後の HOLD

    @property
    def big(self) -> str | None:
        """大きな消し(Tスピン・テトリス・パフェ)の短い名前。ほかは None。"""
        name = self.clear_name or ""
        if PERFECT in name:
            return PERFECT
        return next((key for key in ("TST", "TSD", "TSS", "テトリス") if name.startswith(key)), None)

    @property
    def t_spin(self) -> bool:
        """Tスピンで消した手か。"""
        return (self.big or "").startswith("TS")

    @property
    def attack(self) -> int:
        """大きな消しの火力(BtoB と REN の上乗せを除く)。"""
        return ATTACK.get(self.big or "", 0)


@dataclass(frozen=True)
class Reading:
    """画面に出す読み筋。"""

    steps: tuple[LineStep, ...]
    reasons: tuple[tuple[str, ...], ...]  # 各手の理由(steps と同じ順。1文ずつ)
    aim: tuple[str, ...]  # 狙い(1文ずつ)
    basis: tuple[str, ...]  # 狙いの根拠(1文ずつ)
    guide: tuple[tuple[str, tuple[Cell, ...]], ...] = ()  # 各手の位置を今の盤面の座標に直したもの(steps と同じ順)
    engine_aim: str = ""  # エンジンが返した狙いの文
    pending: bool = False  # 続きを読んでいる途中


@dataclass
class LineReplay:
    """見えているミノだけを使って、読み筋を1手ずつ置いて確かめる。

    state は変えない。queue は先頭が操作ミノの、分かっているミノ順。
    """

    state: GameState
    queue: list[str]
    steps: list[LineStep] = field(default_factory=list)
    sim: GameState = field(init=False)

    def __post_init__(self) -> None:
        source = self.state
        self.queue = list(self.queue)
        self.sim = GameState(sequence=source.sequence)  # 次のミノは配らないので、列は読まない
        self.sim.board = [list(row) for row in source.board]
        self.sim.overflow = [list(row) for row in source.overflow]
        self.sim.hold, self.sim.hold_used = source.hold, source.hold_used
        self.sim.combo, self.sim.back_to_back = source.combo, source.back_to_back

    @property
    def finished(self) -> bool:
        """見えているミノを使い切ったか(HOLD に残る1個は除く)。"""
        return not self.queue or self.queue[0] == UNKNOWN

    def play(self, move: PlannedMove, prefer_hold: bool = False) -> bool:
        """1手置く。持っていないミノ・届かない場所なら、何も変えずに False。

        prefer_hold: 操作ミノと HOLD が同じ種類の時に、HOLD の方を置く。
        """
        taken = self._take(move.piece, prefer_hold)
        if taken is None:
            return False
        use_hold, hold, rest = taken
        sim = self.sim
        found = None
        if move.spin and move.piece == "T":
            found = find_path_min_soft(sim, move.piece, move.cells, spin_entry=True)
        if found is None:
            found = find_path_min_soft(sim, move.piece, move.cells)
        if found is None:
            return False
        before = _grid(sim)
        sim._spawn(move.piece)
        perform_path(sim, found[0])
        cleared = sim.lock_current()
        sim.hold, sim.hold_used, self.queue = hold, False, rest
        self.steps.append(
            LineStep(
                number=len(self.steps) + 1,
                piece=move.piece,
                use_hold=use_hold,
                cells=tuple(sorted(move.cells)),
                path=(("ホールド",) if use_hold else ()) + found[0],
                before=before,
                after=_grid(sim),
                cleared=cleared,
                clear_name=sim.last_clear if cleared else None,
                combo=sim.combo,
                back_to_back=sim.back_to_back,
                hold=hold,
            )
        )
        return True

    def _take(self, piece: str, prefer_hold: bool) -> tuple[bool, str | None, list[str]] | None:
        """piece を手に入れる方法。(HOLD するか, 置いた後の HOLD, 残りのミノ順)。持っていなければ None。"""
        if not self.queue or piece == UNKNOWN:
            return None
        current, rest = self.queue[0], self.queue[1:]
        hold, can_hold = self.sim.hold, not self.sim.hold_used
        if can_hold and hold == piece and (prefer_hold or current != piece):
            return True, current, rest
        if current == piece:
            return False, hold, rest
        if can_hold and hold is None and rest and rest[0] == piece:
            return True, current, rest[1:]
        return None


def _grid(state: GameState) -> Grid:
    return tuple(tuple(row) for row in state.board)


# ---- 盤面の形を数える ----
def stack_height(grid: Grid) -> int:
    """いちばん高い所の段数。"""
    return max(_heights(grid))


def _heights(grid: Grid) -> list[int]:
    return [next((ROWS - r for r in range(ROWS) if grid[r][c] is not None), 0) for c in range(COLS)]


def bumps(grid: Grid) -> int:
    """隣り合う列の高さの差の合計。"""
    heights = _heights(grid)
    return sum(abs(a - b) for a, b in zip(heights, heights[1:]))


@lru_cache(maxsize=256)
def _open_cells(grid: Grid) -> frozenset[Cell]:
    """盤面の上とつながっている空きマス。"""
    stack = [(0, c) for c in range(COLS) if grid[0][c] is None]
    seen = set(stack)
    while stack:
        r, c = stack.pop()
        for cell in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
            if 0 <= cell[0] < ROWS and 0 <= cell[1] < COLS and cell not in seen and grid[cell[0]][cell[1]] is None:
                seen.add(cell)
                stack.append(cell)
    return frozenset(seen)


def holes(grid: Grid) -> int:
    """穴(周りがふさがり、上とつながっていない空きマス)の数。Tスピンの屋根の下など、横から入れるマスは数えない。"""
    return sum(row.count(None) for row in grid) - len(_open_cells(grid))


def overhangs(grid: Grid) -> int:
    """張り出しの下(すぐ上はふさがっているが、横から入れる空きマス)の数。"""
    heights = _heights(grid)
    return sum(1 for r, c in _open_cells(grid) if ROWS - r < heights[c])


def well(grid: Grid) -> tuple[int, int]:
    """1列だけ空けて埋まっている段が、いちばん長く続く井戸の(列, 段数)。"""
    best = (0, 0)
    for c, height in enumerate(_heights(grid)):
        rows = 0
        while rows < ROWS - height and grid[ROWS - 1 - height - rows].count(None) == 1:
            rows += 1
        if rows > best[1]:
            best = (c, rows)
    return best


def t_corners(cells: Iterable[Cell]) -> tuple[Cell, tuple[Cell, ...], tuple[Cell, ...]] | None:
    """Tの4マスから(中心, 四隅, 出っ張りの側の2隅)。Tの形でなければ None。"""
    cells = set(cells)
    for r, c in cells:
        arms = [(dr, dc) for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)) if (r + dr, c + dc) in cells]
        if len(arms) == 3:
            # 出っ張りは、反対側に腕が無い向き
            dr, dc = next(arm for arm in arms if (-arm[0], -arm[1]) not in arms)
            front = tuple((r + (dr or side), c + (dc or side)) for side in (-1, 1))
            return (r, c), tuple((r + a, c + b) for a in (-1, 1) for b in (-1, 1)), front
    return None


def _filled(grid: Grid) -> frozenset[Cell]:
    return frozenset((r, c) for r in range(ROWS) for c in range(COLS) if grid[r][c] is not None)


@dataclass(frozen=True)
class Goal:
    """大きな消し。number は撃つ手の番号(future なら、読み筋の中では撃たず、最終手の後に撃てる形が残るだけ)。"""

    number: int
    name: str
    piece: str
    cells: tuple[Cell, ...]
    rows: tuple[int, ...]  # 消える行(その手を置く直前の盤面の行番号)
    future: bool = False

    @property
    def label(self) -> str:
        return f"この後の{self.name}" if self.future else f"{self.number}手目の{self.name}"


@lru_cache(maxsize=256)
def ready_clears(grid: Grid) -> tuple[Goal, ...]:
    """その盤面ですぐ撃てる大きな消し。Tスピンは回転で入る2ライン以上のもの(消す段の多い1つ)、次にテトリス。"""
    filled = _filled(grid)
    out: list[Goal] = []
    best: tuple[int, tuple[Cell, ...], tuple[int, ...]] | None = None
    for cells in sorted(lock_positions(filled, "T")[1], reverse=True):  # 同じ段数なら低い所
        rows = tuple(r for r in sorted({r for r, _c in cells}) if all((r, c) in filled or (r, c) in cells for c in range(COLS)))
        if len(rows) < 2 or (best is not None and len(rows) <= best[0]):
            continue
        _center, corners, front = t_corners(cells)
        solid = {(r, c) for r, c in corners if not (0 <= r < ROWS and 0 <= c < COLS) or (r, c) in filled}
        # 3隅以上が埋まり、出っ張りの側の2隅も埋まっていれば正式なTスピン(3ラインは補正で入るので正式)
        if len(solid) >= 3 and (len(rows) == 3 or solid.issuperset(front)):
            best = (len(rows), cells, rows)
    if best is not None:
        out.append(Goal(0, "TST" if best[0] == 3 else "TSD", "T", best[1], best[2], future=True))
    col, depth = well(grid)
    if depth >= 4:
        bottom = ROWS - 1 - _heights(grid)[col]
        rows = tuple(range(bottom - 3, bottom + 1))
        out.append(Goal(0, "テトリス", "I", tuple((r, col) for r in rows), rows, future=True))
    return tuple(out)


def safe_pieces(grid: Grid) -> tuple[str, ...]:
    """穴も張り出しも作らずに置ける所のあるミノの種類。"""
    filled = _filled(grid)

    def flat(cells: tuple[Cell, ...]) -> bool:
        return all(r + 1 == ROWS or (r + 1, c) in filled or (r + 1, c) in cells for r, c in cells)

    return tuple(piece for piece in PIECES if any(flat(cells) for cells in lock_positions(filled, piece)[0]))


# ---- どの手のマスが、どの消しに使われるか ----
@dataclass
class _Trace:
    """手の番号(1から。0 は今の盤面のブロック)ごとの役割。キーは消す手(base は置く手)の番号。"""

    used: dict[int, Counter] = field(default_factory=dict)  # 消える段にある、各手のマスの数
    roof: dict[int, set[int]] = field(default_factory=dict)  # Tの腕の真上をふさぐ手(回転で引っかける屋根)
    wall: dict[int, set[int]] = field(default_factory=dict)  # そのほかのTの四隅を埋める手
    base: dict[int, set[int]] = field(default_factory=dict)  # 真下のマスを置いた手(土台)

    def add_goal(self, goal: Goal, owner: list[list[int | None]]) -> None:
        """大きな消しを置く直前の盤面(各マスを置いた手の番号)から、役割を数える。"""
        if goal.piece == "T" and goal.name != PERFECT:
            _center, corners, _front = t_corners(goal.cells)
            roof, wall = self.roof.setdefault(goal.number, set()), self.wall.setdefault(goal.number, set())
            for r, c in corners:
                if 0 <= r < ROWS and 0 <= c < COLS and owner[r][c] is not None:
                    (roof if (r + 1, c) in goal.cells else wall).add(owner[r][c])
        if goal.future:
            self.used[goal.number] = Counter(owner[r][c] for r in goal.rows for c in range(COLS) if owner[r][c] is not None)


def _goals(steps: Sequence[LineStep]) -> list[Goal]:
    """読み筋の中で撃つ大きな消し。1つも無ければ、最終手の後に撃てる形が残るもの。"""
    goals = [Goal(s.number, s.big, s.piece, s.cells, s.cleared) for s in steps if s.big]
    return goals or [replace(goal, number=steps[-1].number + 1) for goal in ready_clears(steps[-1].after)]


def _trace(steps: Sequence[LineStep], goals: Sequence[Goal]) -> _Trace:
    trace = _Trace()
    by_number = {goal.number: goal for goal in goals if not goal.future}
    owner: list[list[int | None]] = [[None if cell is None else 0 for cell in row] for row in steps[0].before]
    for step in steps:
        if step.number in by_number:
            trace.add_goal(by_number[step.number], owner)
        below = {owner[r + 1][c] for r, c in step.cells if r + 1 < ROWS and (r + 1, c) not in step.cells}
        trace.base[step.number] = {who for who in below if who}
        for r, c in step.cells:
            owner[r][c] = step.number
        for r in step.cleared:
            trace.used.setdefault(step.number, Counter()).update(who or 0 for who in owner[r])
            del owner[r]
            owner.insert(0, [None] * COLS)
    for goal in goals:
        if goal.future:
            trace.add_goal(goal, owner)
    return trace


# ---- 文章 ----
def place_text(cells: Iterable[Cell]) -> str:
    """置く列(「左から3〜5列目」)。"""
    cols = sorted({c + 1 for _r, c in cells})
    return f"左から{cols[0]}列目" if len(cols) == 1 else f"左から{cols[0]}〜{cols[-1]}列目"


def _numbers(numbers: Iterable[int]) -> str:
    return "・".join(str(n) for n in sorted(numbers))


def _empty(grid: Grid) -> bool:
    return all(cell is None for row in grid for cell in row)


def _aim(steps: Sequence[LineStep], goals: Sequence[Goal], trace: _Trace) -> tuple[str, ...]:
    """狙い(1文ずつ)。"""
    run = _ren_run(steps)
    if goals and not goals[0].future:
        out = []
        for goal in goals:
            if goal.name == PERFECT:
                out.append(f"{goal.number}手目の{goal.piece}で{PERFECT}を取るのが狙いです(火力{ATTACK[PERFECT]}段)。")
            elif not out:
                out.append(f"{goal.number}手目の{goal.piece}で{goal.name}を撃つのが狙いです(火力{ATTACK[goal.name]}段)。")
            else:
                out.append(f"続けて{goal.number}手目の{goal.piece}で{goal.name}を撃ちます(火力{ATTACK[goal.name]}段)。")
        if run is not None:
            out.append(f"{run[0].number}手目から{run[-1].number}手目まで続けて消すので、{run[-1].combo}RENにもなります。")
        return tuple(out)
    if run is not None:
        return (f"{run[0].number}手目から{run[-1].number}手目まで続けて消し、{run[-1].combo}RENまでつなぐのが狙いです。",)
    if goals:
        goal = goals[0]
        built = any(trace.used[goal.number].keys() - {0}) or any(trace.roof.get(goal.number, ()))  # 読み筋の手で作る形か
        if not built and any(old.name == goal.name for old in ready_clears(steps[0].before)):
            return (f"{goal.piece}で{goal.name}を撃てる形を残したまま、周りを積む手順です(撃てば火力{ATTACK[goal.name]}段)。",)
        return (f"{goal.piece}で{goal.name}を撃てる形を作るのが狙いです(撃てば火力{ATTACK[goal.name]}段)。",)
    lines = sum(len(step.cleared) for step in steps)
    if lines:
        return (f"大きな消しは撃たず、{lines}段を消しながら形を整える手順です。",)
    return ("大きな消しは撃たず、次の消しに向けて土台を積む手順です。",)


def _ren_run(steps: Sequence[LineStep]) -> list[LineStep] | None:
    """2REN 以上になる、続けて消す手の並び。無ければ None。"""
    best: list[LineStep] = []
    run: list[LineStep] = []
    for step in steps:
        run = [*run, step] if step.cleared else []
        if len(run) > len(best):
            best = run
    return best if len(best) >= 2 and best[-1].combo >= 2 else None


def _basis(steps: Sequence[LineStep], goals: Sequence[Goal], trace: _Trace) -> tuple[str, ...]:
    """狙いの根拠(1文ずつ)。"""
    out: list[str] = []
    last = steps[-1]
    if goals and goals[0].name == PERFECT:
        rows = sum(len(step.cleared) for step in steps[: goals[0].number])
        out.append(f"{goals[0].number}手で{rows}段分の空きマスをちょうど埋め切り、盤面に何も残りません。")
    elif goals:
        out += _goal_basis(steps, goals[0], trace)
    if _empty(last.after):
        return tuple(out)
    for goal in ready_clears(last.after):
        if last.hold == goal.piece:
            out.append(f"最終手の後は、HOLDの{goal.piece}で{goal.name}を撃てます。")
        else:
            out.append(f"最終手の後は、次に{goal.piece}が来れば{goal.name}を撃てます。")
    col, rows = well(last.after)
    if 2 <= rows < 4:
        out.append(f"左から{col + 1}列目だけを空けて{rows}段がそろい、あと{4 - rows}段積めばIでテトリスを撃てます。")
    height = stack_height(last.after)
    was, now = holes(steps[0].before), holes(last.after)
    if was == now == 0:
        out.append(f"最終手まで穴を1つも作らず、いちばん高い所は{height}段です。")
    elif now == was:
        out.append(f"穴は{was}個のまま増やさず、いちばん高い所は{height}段です。")
    elif now < was:
        out.append(f"穴は{was}個から{now}個に減り、いちばん高い所は{height}段です。")
    else:
        out.append(f"穴は{was}個から{now}個に増え、いちばん高い所は{height}段です。")
    safe = safe_pieces(last.after)
    if len(safe) == len(PIECES):
        out.append("最終手の後も、7種類のどのミノでも穴を作らずに置けます。")
    elif len(safe) >= 4:
        out.append(f"最終手の後も、{'・'.join(p for p in PIECES if p not in safe)}以外のミノは穴を作らずに置けます。")
    elif safe:
        out.append(f"最終手の後に穴を作らずに置けるミノは、{'・'.join(safe)}だけです。")
    return tuple(out)


def _goal_basis(steps: Sequence[LineStep], goal: Goal, trace: _Trace) -> list[str]:
    """Tスピン・テトリスの形を、今の盤面とどの手で作るか。"""
    out = []
    used = trace.used[goal.number]
    helpers = [n for n in used if 0 < n < goal.number]
    rows = len(goal.rows)
    if helpers and used[0]:
        out.append(f"{goal.label}で消す{rows}段のうち{used[0]}マスは今の盤面で埋まっていて、足りない所を{_numbers(helpers)}手目で埋めます。")
    elif helpers:
        out.append(f"{goal.label}で消す{rows}段は、{_numbers(helpers)}手目で埋めます。")
    else:
        dug = [s.number for s in steps if s.cleared and s.number < goal.number]
        if dug and all(old.name != goal.name for old in ready_clears(steps[0].before)):
            out.append(f"{goal.label}で消す{rows}段はもうそろっていて、上をふさぐブロックを{_numbers(dug)}手目で消して{goal.piece}の通り道を開けます。")
        else:
            out.append(f"{goal.label}で消す{rows}段は、今の盤面で{goal.piece}が入ればそろう形になっています。")
    roof = trace.roof.get(goal.number, set())
    if any(roof):
        out.append(f"Tを回転で引っかける屋根は{_numbers(n for n in roof if n)}手目で作ります。")
    elif roof:
        out.append("Tを回転で引っかける屋根は、今の盤面にもうあります。")
    return out


def _reason(steps: Sequence[LineStep], index: int, goals: Sequence[Goal], trace: _Trace) -> tuple[str, ...]:
    """1手の理由。"""
    step = steps[index]
    later = steps[index + 1 :]
    out = _clear_reason(step) if step.cleared else []
    if not step.big:
        out += _role_reason(steps, step, later, goals, trace)
        if len(out) < 2 and not step.cleared:
            out += _shape_reason(step, later, trace)[: 2 - len(out)]
        if not out:
            out.append("穴を作らずに置ける所です。" if holes(step.after) <= holes(step.before) else "ほかの手順を進めるための手です。")
    holes_before, holes_after = holes(step.before), holes(step.after)
    if holes_after < holes_before and not _empty(step.after):
        out.append(f"穴が{holes_before}個から{holes_after}個に減ります。")
    elif holes_after > holes_before:
        solved = next((s.number for s in later if holes(s.after) <= holes_before), None)
        if solved is None:
            out.append(f"穴が{holes_after - holes_before}個できます。")
        else:
            out.append(f"穴が{holes_after - holes_before}個できますが、{solved}手目までに無くなります。")
    if step.use_hold:
        out.append(_hold_reason(step, later))
    return tuple(out)


def _clear_reason(step: LineStep) -> list[str]:
    """消す手の理由。"""
    rows = len(step.cleared)
    if step.big == PERFECT:
        out = [f"残りの{rows}段を消して{PERFECT}です(火力{step.attack}段)。"]
    elif step.big in ("TSS", "TSD", "TST"):
        out = [f"Tを回転で入れ、{step.clear_name}で{rows}段を消します(火力{step.attack}段)。"]
    elif step.big:
        out = [f"{step.piece}を縦に入れ、{step.clear_name}で{rows}段を消します(火力{step.attack}段)。"]
    else:
        before, after = stack_height(step.before), stack_height(step.after)
        if after < before:
            out = [f"{rows}段を消して、いちばん高い所を{before}段から{after}段に下げます。"]
        else:
            out = [f"{rows}段を消します。"]
    if step.back_to_back >= 1 and step.big != PERFECT:
        out.append("BtoBが続くので火力が1段増えます。")
    if step.combo >= 1:
        out.append(f"続けて消して{step.combo}RENになります。")
    return out


def _role_reason(
    steps: Sequence[LineStep], step: LineStep, later: Sequence[LineStep], goals: Sequence[Goal], trace: _Trace
) -> list[str]:
    """後の消しのための役割。"""
    out: list[str] = []
    clears = [s.number for s in later if trace.used.get(s.number, Counter())[step.number]]  # このミノのマスが消える手
    for goal in goals:
        if goal.number <= step.number:
            continue
        if goal.name == PERFECT:
            rows = sum(len(s.cleared) for s in steps[: goal.number])
            out.append(f"{_numbers(clears)}手目で消す段を埋め、パフェで消し切る{rows}段の枠に収まります。")
            break
        cells = trace.used[goal.number][step.number]
        if step.number in trace.roof.get(goal.number, ()):
            out.append(f"{goal.label}で、Tを回転で引っかける屋根を作ります。")
        if cells:
            out.append(f"{goal.label}で消す段を{cells}マス埋めます。")
        elif not out and step.number in trace.wall.get(goal.number, ()):
            out.append(f"{goal.label}で、Tを入れる溝の壁を作ります。")
        if out:
            break
    old = {goal.name for goal in ready_clears(step.before)}
    fired = {goal.name for goal in goals if not goal.future and goal.number > step.number}
    out += [f"これで、{new.piece}が入れば{new.name}を撃てる形になります。" for new in ready_clears(step.after) if new.name not in old | fired]
    if not out and clears:
        out.append(f"{_numbers(clears)}手目で消す段を埋めます。")
    return out


def _shape_reason(step: LineStep, later: Sequence[LineStep], trace: _Trace) -> list[str]:
    """地形から見た理由(大事な順)。"""
    out: list[str] = []
    heights = _heights(step.before)
    cols = {c for _r, c in step.cells}
    if not any(heights) and (0 in cols or COLS - 1 in cols):
        out.append(f"端につけて置き、残りの{COLS - len(cols)}列をひと続きで空けておきます。")
    elif any(heights) and any((ROWS - 1 - heights[c], c) in step.cells for c in cols if heights[c] == min(heights)):
        out.append("いちばん低い所を埋めます。")
    if _in_groove(step):
        out.append("両側をはさまれた溝に、すき間なく入ります。")
    before, after = bumps(step.before), bumps(step.after)
    if after < before:
        out.append(f"段差の合計が{before}段から{after}段に減り、次のミノを置きやすくなります。")
    left, row = min((step.after[r].count(None), -r) for r in {r for r, _c in step.cells}) if not step.cleared else (COLS, 0)
    if left <= 3:
        out.append(f"下から{ROWS + row}段目が、あと{left}マスでそろいます。")
    users = [s.number for s in later if step.number in trace.base[s.number]]
    if users:
        out.append(f"{_numbers(users)}手目のミノを置く土台になります。")
    grown = overhangs(step.after) - overhangs(step.before)
    if grown > 0:
        out.insert(0, f"横から入れる張り出しが{grown}マスできます。")
    return out


def _in_groove(step: LineStep) -> bool:
    """ミノのどの段も、左右の隣が壁かブロックか。"""
    for r in {r for r, _c in step.cells}:
        cols = [c for row, c in step.cells if row == r]
        for c in (min(cols) - 1, max(cols) + 1):
            if 0 <= c < COLS and step.before[r][c] is None:
                return False
    return True


def _hold_reason(step: LineStep, later: Sequence[LineStep]) -> str:
    """HOLD に入れたミノの使い道。"""
    stored = step.hold
    if stored == UNKNOWN:
        return "まだ見えていない次のミノと入れ替えて、HOLDのミノを使います。"
    use = next((s for s in later if s.use_hold), None)  # 次に HOLD を使う手で、入れたミノが出てくる
    if use is None:
        return f"{stored}はHOLDに残します。"
    if use.big:
        return f"{stored}は{use.number}手目の{use.big}に使うので、HOLDに取っておきます。"
    return f"{stored}は{use.number}手目で使うので、HOLDに入れます。"


def build_reading(steps: Sequence[LineStep], guide=(), engine_aim: str = "", pending: bool = False) -> Reading | None:
    """確かめた手順から、画面に出す読み筋を作る。手が無ければ None。"""
    if not steps:
        return None
    goals = _goals(steps)
    trace = _trace(steps, goals)
    return Reading(
        steps=tuple(steps),
        reasons=tuple(_reason(steps, i, goals, trace) for i in range(len(steps))),
        aim=_aim(steps, goals, trace),
        basis=_basis(steps, goals, trace),
        guide=tuple(guide),
        engine_aim=" / ".join(line.strip() for line in engine_aim.splitlines() if line.strip()),
        pending=pending,
    )

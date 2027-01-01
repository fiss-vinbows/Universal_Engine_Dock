"""追跡の Rust 版(tracker_native)が、Python 版(tracker)と同じ答えを返すことのテスト。"""

from __future__ import annotations

import random
import unittest
from contextlib import nullcontext
from unittest import mock

from tests.puyo import test_chain_infer, test_chain_kept, test_tracker, test_tracker_early_chain
from uedock.games.puyo.engine import tracker, tracker_native
from uedock.games.puyo.engine.chain_sim import ChainResult, drop, pop_step, simulate_chain
from uedock.games.puyo.engine.puyo_field import COLS, ROWS
from uedock.games.puyo.engine.tracker import Snapshot
from uedock.games.puyo.vision.cell_classifier import EMPTY, GAME_COLORS, GARBAGE, UNKNOWN

# Rust 版が持たない項目(使われていない診断用の文と、同じ物かだけを見る印)
SKIP = {"last_observed_text", "_noted_hint"}


def state(tr: tracker.PlayerTracker) -> dict:
    noted = tr._placement_hint is not None and tr._noted_hint is tr._placement_hint
    return {k: v for k, v in vars(tr).items() if k not in SKIP} | {"noted": noted}


class Mirror(tracker.PlayerTracker):
    """Python 版で進めながら、同じ状態から Rust 版でも進めて、答えと全部の項目を比べる。"""

    compared = 0

    def _both(self, method: str, *args):  # noqa: ANN002, ANN202
        exp = self.chain_expected
        same_rules = tracker.NEXT_EARLY_SWAP and "_detect_start_by_axis" not in vars(self)
        if not same_rules or not (exp is None or isinstance(exp, ChainResult)):  # 試験が中身を差し替えている
            return getattr(tracker.PlayerTracker, method)(self, *args)
        native = tracker_native.PlayerTracker()
        native.copy_from(self)
        native.pair_by_turn = dict(self.pair_by_turn)
        with mock.patch.object(native, "_by_python", side_effect=AssertionError("Rust で計算できなかった")):
            got = getattr(native, method)(*args)
        want = getattr(tracker.PlayerTracker, method)(self, *args)
        assert got == want, f"{method} の答えが違う\nRust:   {got}\nPython: {want}"
        ours, theirs = state(native.to_python()), state(self)
        wrong = {k: (ours[k], v) for k, v in theirs.items() if k in ours and ours[k] != v}
        assert not wrong, f"{method} の後の状態が違う (Rust, Python): {wrong}"
        Mirror.compared += 1
        return want

    def update(self, snap):  # noqa: ANN001, ANN201
        return self._both("update", snap)

    def catch_up(self, snap, turn, pair):  # noqa: ANN001, ANN201
        return self._both("catch_up", snap, turn, pair)

    def refine_chain(self, totals):  # noqa: ANN001, ANN201
        return self._both("refine_chain", totals)

    def with_invisible(self, board):  # noqa: ANN001, ANN201
        return self._both("with_invisible", board)


class Game:
    """読み違いの混ざった画面を、1フレームずつ作る。"""

    def __init__(self, seed: int, noise: float) -> None:
        self.rng, self.noise = random.Random(seed), noise
        self.t = 0.0
        self.colors = self.rng.sample(GAME_COLORS, self.rng.choice((2, 3, 4)))
        self.board = [[EMPTY] * COLS for _ in range(ROWS)]
        self.pairs = [self.pair() for _ in range(3)]
        self.pending = 0
        self.totals: list[int] = []

    def pair(self) -> tuple[str, str]:
        return self.rng.choice(self.colors), self.rng.choice(self.colors)

    def snap(self, extra: dict | None = None, hide: frozenset = frozenset()) -> Snapshot:
        rng = self.rng
        self.t += rng.uniform(0.02, 0.05)
        cells = [row[:] for row in self.board]
        cells[0] = [EMPTY] * COLS
        for (r, c), color in (extra or {}).items():
            cells[r][c] = color
        for r, c in hide:
            cells[r][c] = EMPTY
        eyeless = set()
        if rng.random() < self.noise:
            for _ in range(rng.choice((1, 1, 2, 12))):
                r, c = rng.randrange(1, ROWS), rng.randrange(COLS)
                cells[r][c] = rng.choice((EMPTY, GARBAGE, UNKNOWN, *self.colors))
                if cells[r][c] in GAME_COLORS and rng.random() < 0.6:
                    eyeless.add((r, c))
        shown = [p if rng.random() >= self.noise / 3 else rng.choice(((UNKNOWN, UNKNOWN), self.pair())) for p in self.pairs[1:]]
        pending = self.pending if rng.random() >= self.noise / 3 else rng.randrange(40)
        return Snapshot(self.t, cells, shown[0], shown[1], pending, frozenset(eyeless))

    def frames(self, tr: tracker.PlayerTracker):  # noqa: ANN201
        """1手ぶんの画面。"""
        rng = self.rng
        child, axis = self.pairs[0]
        for r in range(1, rng.randrange(3, 8)):
            yield self.snap({(r, 2): child, (r + 1, 2): axis})
        if tr.turn == 0 and rng.random() < 0.5:
            tr.start_confirmed = True
        col, turned = rng.randrange(COLS), rng.random() < 0.5
        cols = (col, col) if turned else (col, max(0, col - 1) if col == COLS - 1 else col + 1)
        placed = {}
        for c, color in zip(cols, (axis, child)):
            rows = [r for r in range(ROWS) if self.board[r][c] == EMPTY and (r, c) != (0, 2)]
            if rows:
                self.board[rows[-1]][c] = color
                placed[(rows[-1], c)] = color
        if rng.random() < 0.5:
            tr.set_placement_hint(tr.current_pair, placed)
        tr.placement_taught = rng.random() < 0.3
        if tr.placement_taught:
            tr.taught_hidden = {c: color for (r, c), color in placed.items() if r == 0}
            tr.taught_board = [row[:] for row in self.board] if rng.random() < 0.7 else None
        elif rng.random() < 0.3:
            tr.set_expected([row[:] for row in self.board])
        for _ in range(rng.randrange(0, 12)):
            yield self.snap()
        self.pairs = [*self.pairs[1:], self.pairs[-1] if rng.random() < 0.3 else self.pair()]
        yield from self.chain(tr)
        if self.pending and rng.random() < 0.6:
            self.fall(self.pending)
            self.pending = 0
        elif rng.random() < 0.2:
            self.pending = rng.choice((1, 3, 6, 8, 13, 30))
        for _ in range(rng.randrange(0, 25)):
            yield self.snap()

    def chain(self, tr: tracker.PlayerTracker):  # noqa: ANN201
        self.totals, step = [], 0
        while (popped := pop_step(self.board, step)) is not None:
            group = frozenset(tracker.poppable_cells(self.board))
            for k in range(self.rng.randrange(2, 10)):
                yield self.snap(hide=group if k % 2 else frozenset())
            self.board = popped[0]
            step += 1
            self.totals.append((self.totals[-1] if self.totals else 0) + popped[1])
            tr.note_chain_total(self.totals[-1], self.t)
            for _ in range(self.rng.randrange(4, 22)):
                yield self.snap()
            tr.refine_chain(self.totals if self.rng.random() < 0.9 else [40])
        self.board = drop(self.board)

    def fall(self, count: int) -> None:
        for i in range(count):
            rows = [r for r in range(ROWS) if self.board[r][i % COLS] == EMPTY]
            if rows and (rows[-1], i % COLS) != (1, 2):
                self.board[rows[-1]][i % COLS] = GARBAGE


def shake(tr: tracker.PlayerTracker, game: Game) -> None:
    """ふつうの試合ではめったに起きない状態にする(項目をいくつか、でたらめな値に変える)。"""
    rng, t = game.rng, game.t

    def color() -> str:
        return rng.choice(game.colors)

    def board(rate: float = 0.7) -> list[list[str]]:
        """今の盤面を少し変えた盤面か、でたらめに積んだ盤面。"""
        if rng.random() < rate:
            out = [row[:] for row in rng.choice((game.board, tr.settled))]
            for _ in range(rng.randrange(4)):
                out[rng.randrange(ROWS)][rng.randrange(COLS)] = rng.choice((EMPTY, color(), color(), GARBAGE))
            return out if rng.random() < 0.3 else tracker.settle_cells(out)
        tops = [rng.randrange(ROWS + 1) for _ in range(COLS)]
        return [[EMPTY if r < tops[c] else rng.choice((color(), color(), color(), GARBAGE)) for c in range(COLS)] for r in range(ROWS)]

    def cell() -> tuple[int, int]:
        c = rng.randrange(COLS)
        return max((r for r in range(ROWS) if tr.settled[r][c] == EMPTY), default=-1) if rng.random() < 0.8 else rng.randrange(-1, ROWS), c

    def pair() -> tuple[str, str] | None:
        return rng.choice((tr.current_pair, tr.next1, game.pair()))

    def placed() -> dict:
        hand = tr.current_pair or game.pair()
        return dict(zip((cell(), cell()), hand if rng.random() < 0.8 else hand[::-1]))

    def expected() -> ChainResult | None:
        return simulate_chain(rng.choice((board(), board(0), tr.settled)))

    def recent() -> float:
        return t - rng.choice((0.0, 0.05, 0.15, 0.4, 0.8, 1.5, 3.0, 5.0))

    def maybe(value):  # noqa: ANN001, ANN202
        return value if rng.random() < 0.75 else None

    changes = {
        "settled": board, "current_pair": lambda: maybe(pair()), "next1": lambda: maybe(pair()), "next2": lambda: maybe(pair()),
        "turn": lambda: rng.choice((0, 0, tr.turn, 5)), "chain_before": lambda: maybe(board()), "chain_expected": lambda: maybe(expected()),
        "chain_steps": lambda: rng.randrange(4), "all_clear": lambda: rng.random() < 0.5, "settling": lambda: rng.random() < 0.5,
        "chain_seen": lambda: [board() for _ in range(rng.randrange(4))], "_chain_total": lambda: maybe((rng.choice((40, 360, 5000)), recent())),
        "_chain_first": lambda: maybe((expected(), board())), "_observed": lambda: maybe(board()), "_observed_since": recent,
        "_settled_count": lambda: max(0, tracker.count_puyos(tr.settled) + rng.randrange(-2, 6)), "_last_chain_step_t": recent,
        "_raised_baseline_poppable": lambda: rng.choice((None, True, False)), "_expected": lambda: maybe(board()),
        "_hidden": lambda: [rng.choice((EMPTY, EMPTY, GARBAGE, color())) for _ in range(COLS)], "_incoming_garbage": lambda: rng.randrange(14),
        "_incoming_garbage_t": recent, "_chain_pending_drop": lambda: rng.randrange(14), "_chain_pending_drop_t": recent,
        "_poppable_since": lambda: maybe(recent()), "_last_placed_pair": lambda: maybe(pair()), "_next_unknown_since": lambda: maybe(recent()),
        "_covered_since": lambda: maybe(recent()), "_all_clear_pending": lambda: rng.random() < 0.5, "_placed_by_board": lambda: rng.random() < 0.5,
        "_covered_skips": lambda: rng.randrange(20), "_spawned_in_chain": lambda: rng.random() < 0.5, "_spawned_in_chain_t": recent,
        "_initial_pair_pending": lambda: rng.random() < 0.5, "_prestart_first": lambda: maybe(pair()), "_prestart_shifted": lambda: rng.random() < 0.5,
        "start_confirmed": lambda: rng.random() < 0.5, "_prestart_swap_t": lambda: maybe(recent()), "_prestart_swap_seen_t": lambda: maybe(recent()),
        "_next_candidate_t": recent, "start_hint": lambda: maybe((maybe(pair()), maybe(pair()), maybe(pair()))),
        "_spawn_color_since": lambda: maybe((color(), recent())), "_initial_spawn_t": lambda: maybe(recent()),
        "_await_spawn_after_chain": lambda: rng.random() < 0.5, "_trigger_candidate": lambda: maybe((board(), recent())),
        "_placement_hint": lambda: maybe((tr.current_pair or game.pair(), placed())), "placement_taught": lambda: rng.random() < 0.5,
        "_pending_hidden": lambda: [(rng.randrange(COLS), color(), maybe((*cell(), color())))], "pending_garbage": lambda: rng.randrange(9),
        "taught_hidden": lambda: {rng.randrange(COLS): color() for _ in range(3)}, "taught_board": lambda: maybe(board()),
        "chain_started_t": recent, "_chain_last_change_t": recent, "_chain_scored_t": recent, "last_garbage_wait": lambda: rng.choice(("", "おじゃま")),
        "_recent_boards": lambda: [(recent(), b, tracker.count_puyos(b)) for b in (board(), board(), board(0))],
        "target_point": lambda: rng.choice((70, 35, 1, 0)),
    }
    if rng.random() < 0.5:
        tr.chain_active = not tr.chain_active
    tr.chain_step_drops = tr.chain_step_drops or [4]
    for name in rng.sample(sorted(changes), rng.randrange(1, 9)):
        setattr(tr, name, changes[name]())
    if rng.random() < 0.4:  # 確定盤面どおりの画面にして、見えた盤面と記憶の比べ方を通す
        game.board = [row[:] for row in tr.settled]
    if rng.random() < 0.1:
        game.board = [[EMPTY] * COLS for _ in range(ROWS)]


def play(seed: int, noise: float, turns: int, make=Mirror, shaken: float = 0.0):  # noqa: ANN001, ANN201
    """1試合ぶん進めて、出来事の一覧を返す。shaken は、1フレームごとに状態をでたらめに変える割合。"""
    game, tr = Game(seed, noise), make(rival=seed % 2 == 1)
    if seed % 3 == 0:
        tr.start_hint = tuple(game.pairs)
    game.pairs.insert(0, game.pair())
    events = [ev for _ in range(4) for ev in tr.update(game.snap())]
    game.pairs.pop(0)
    for _ in range(turns):
        if sum(x != EMPTY for x in game.board[3]) > 2:
            game.board = [[EMPTY] * COLS for _ in range(ROWS)]
        for snap in game.frames(tr):
            if game.rng.random() < shaken:
                shake(tr, game)
            events += tr.update(snap)
            if game.rng.random() < 0.02:
                tr.with_invisible(snap.cells)
            if game.rng.random() < 0.002:
                events += tr.catch_up(snap, tr.turn + 1, game.pairs[0])
    return events


@unittest.skipUnless(tracker_native.available(), "puyo_chain.dll がない")
class TrackerNativeTests(unittest.TestCase):
    def test_same_answers_in_every_tracker_test(self) -> None:
        """追跡の試験を全部、Python 版と Rust 版を並べて流す。"""
        for module in (test_tracker, test_tracker_early_chain, test_chain_kept, test_chain_infer):
            with self.subTest(module.__name__), mock.patch.object(module, "PlayerTracker", Mirror):
                before, result = Mirror.compared, unittest.TestResult()
                unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
                self.assertEqual([text for _, text in result.failures + result.errors], [])
                self.assertGreater(Mirror.compared, before)

    def test_same_answers_with_misread_screens(self) -> None:
        for seed in range(12):
            with self.subTest(seed=seed):
                play(seed, (0.0, 0.05, 0.2, 0.4)[seed % 4], 12)

    def test_same_answers_from_rare_states(self) -> None:
        for seed in range(12):
            with self.subTest(seed=seed):
                play(seed, 0.1, 10, shaken=0.3)

    def test_same_answers_in_corner_cases(self) -> None:
        """無作為の試合ではほとんど通らない分かれ道を、1つずつ通す。"""
        r, y, g, b, e, o = "red", "yellow", "green", "blue", EMPTY, GARBAGE

        def columns(*cols: str) -> list[list[str]]:
            """列ごとに、下から並べた盤面。"""
            m = {"R": r, "Y": y, "G": g, "B": b, "#": o, "?": UNKNOWN}
            out = [[e] * COLS for _ in range(ROWS)]
            for c, text in enumerate(cols):
                for i, x in enumerate(text):
                    out[ROWS - 1 - i][c] = m[x]
            return out

        def run(before: dict, *screens, eyeless: frozenset = frozenset(), n1=(g, g), n2=(b, b)) -> Mirror:  # noqa: ANN001, ANN002
            tr = Mirror()
            tr.next1, tr.next2, tr.turn, tr.current_pair = n1, n2, 1, (r, y)
            tr.settling, tr.last_take_in_reason = False, "stable"
            for name, value in before.items():
                setattr(tr, name, value)
            for i, cells in enumerate(screens):
                tr.update(Snapshot(10.0 + i * 0.033, cells, n1, n2, 0, eyeless))
            return tr

        full = "RYGBRYGBRYGB"
        # おじゃまの後の盤面に、消える組・浮いている色が残っている
        settled = columns("RR", "", "", "", "", "")
        popping = columns("RRRR#", "", "", "", "", "")
        self.assertEqual(run({"settling": True, "settled": settled, "_settled_count": 2}, *[popping] * 3).last_garbage_wait, "消える組がある")
        loose = columns("RRRY#", "", "", "", "", "")
        for c in (1, 3, 5):
            loose[4][c] = g
        self.assertEqual(run({"settling": True, "settled": settled, "_settled_count": 2}, *[loose] * 3).last_garbage_wait, "浮いている色が3個")
        # おじゃまだけが消えたように見える(点滅ではない)
        before = columns("RRRR", "####", "", "", "", "")
        run({"settled": before, "_settled_count": 8}, *[before] * 3, *[columns("RRRR", "", "", "", "", "")] * 3)
        # 見えた盤面の列が、置いた手の盤面と並びも違う
        hint = ((r, y), {(ROWS - 4, 0): r, (ROWS - 1, 5): y})
        seen = columns("RRRR", "GY", "", "", "", "Y")
        run({"settled": columns("RRR", "BG", "", "", "", ""), "_settled_count": 5, "_placement_hint": hint}, *[seen] * 3, columns("", "GY", "", "", "", "Y"))
        # 出現位置に置いた手と、そうでないマスの手がかり
        spawn = columns("", "", full, "", "", "")
        run({"settled": columns("", "", full[:11], "", "", ""), "_placement_hint": ((r, y), {(1, 2): spawn[1][2], (ROWS - 1, 3): y})}, *[spawn] * 2)
        spawn[2][2] = e  # 出現位置の下が空いている
        run({"_placement_hint": ((r, y), {(1, 2): spawn[1][2], (ROWS - 1, 3): y})}, *[spawn] * 2)
        # 見えない1個の置き場所が2つあり、手がかりで決める
        high = columns(full, full[:11], full, "", "", "")
        high[1][2] = e
        placed = [row[:] for row in high]
        placed[1][1] = r
        for taught, other in ((False, (0, 0)), (True, (0, 0)), (False, (1, 2)), (True, (1, 2)), (True, (5, 5))):
            hint = ((r, y), {(1, 1): r, other: y})
            run({"settled": high, "_placement_hint": hint, "placement_taught": taught, "_settled_count": 34}, *[placed] * 3)
        # 先読みの盤面では13段目が空だが、記憶にはある
        tr = run({"settling": True, "settled": high, "_hidden": [o, e, e, e, e, e], "_expected": placed, "current_pair": (r, y)}, *[placed] * 3)
        self.assertEqual(tr._hidden[0], o)
        # 試合の始まり: 3列目の上に見えた色の扱い
        start = {"turn": 0, "current_pair": None}
        top = columns("", "", "", "", "", "")
        top[1][2] = y
        pair = [row[:] for row in top]
        pair[2][2] = r
        run(start | {"_spawn_color_since": (y, 5.0)}, *[top] * 3)
        for swap in (None, 9.9):
            for first in (None, (g, b), (r, y)):
                for hinted in (None, ((b, b), (g, g), None), ((r, y), (g, g), None)):
                    for n1 in ((g, g), (y, r)):
                        case = start | {"_prestart_swap_t": swap, "_prestart_first": first, "start_hint": hinted}
                        run(case, *[top] * 3, n1=n1)
                        run(case, *[pair] * 3, n1=n1)
                        run(case, *[pair] * 3, n1=n1, eyeless=frozenset({(2, 2)}))

    def test_same_events_without_going_back_to_python(self) -> None:
        """状態を Rust に置いたまま、1試合を通しても同じ。"""
        for seed in range(12):
            with self.subTest(seed=seed), mock.patch.object(tracker_native.PlayerTracker, "_by_python", side_effect=AssertionError):
                got = play(seed, 0.1, 15, tracker_native.PlayerTracker)
                self.assertEqual(got, play(seed, 0.1, 15, tracker.PlayerTracker))

    def test_python_takes_over_one_failed_frame(self) -> None:
        native, python = tracker_native.PlayerTracker(), tracker.PlayerTracker()
        game = Game(3, 0.0)
        for i in range(20):
            snap = game.snap()
            broken = mock.patch.object(tracker_native, "_snap", side_effect=tracker_native._Unavailable) if i % 3 == 0 else nullcontext()
            with broken:
                self.assertEqual(native.update(snap), python.update(snap))
        self.assertEqual(native.settled, python.settled)
        self.assertEqual(native.next1, python.next1)

    def test_python_version_without_dll(self) -> None:
        with mock.patch.object(tracker_native, "_dll", return_value=None):
            tr = tracker_native.PlayerTracker(rival=True)
        self.assertIs(type(tr), tracker.PlayerTracker)
        self.assertTrue(tr.rival)

    def test_value_is_kept_while_unchanged(self) -> None:
        tr = tracker_native.PlayerTracker()
        self.assertIs(tr.settled, tr.settled)
        tr.settled = [["red"] * COLS for _ in range(ROWS)]
        self.assertEqual(tr.settled[0][0], "red")


if __name__ == "__main__":
    unittest.main()

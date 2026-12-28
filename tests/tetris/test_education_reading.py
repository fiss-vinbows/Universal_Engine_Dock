"""シミュレーターの読み筋(1手目から最終手まで)と狙いの根拠のテスト。思考エンジンは偽物で置き換える。"""

from __future__ import annotations

import ast
import os
import random
import re
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

import tests.tetris.config_isolation  # noqa: E402,F401  本番の設定ファイルを使わない
from tests.test_i18n import load_english  # noqa: E402
from uedock import i18n  # noqa: E402
from uedock.games.tetris.education import keybindings  # noqa: E402
from uedock.games.tetris.education import reading as R  # noqa: E402,N812
from uedock.games.tetris.education.advisor import AI_ID, Advisor  # noqa: E402
from uedock.games.tetris.education.rules import COLS, HIDDEN_ROWS, ROWS, GameState  # noqa: E402
from uedock.games.tetris.education.window import READING_WIDTH, PracticeWindow  # noqa: E402
from uedock.games.tetris.engine.cold_clear_client import ColdClearMove  # noqa: E402
from uedock.games.tetris.engine.srs_reach import lock_positions  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
ROOT = Path(__file__).resolve().parents[2]
B = ROWS - 1  # 一番下の行


class NoPeek:
    """ミノ列を読んだら失敗にする(読み筋は、渡されたミノ順だけを使う)。"""

    def peek(self, index: int) -> str:
        raise AssertionError(f"{index}番のミノを読んだ")


def _state(rows: list[str], current: str = "T", hold: str | None = None) -> GameState:
    """下の段を rows(上から順。. は空き)にした局面。"""
    state = GameState(sequence=NoPeek())
    for i, row in enumerate(rows):
        state.board[ROWS - len(rows) + i] = [None if ch == "." else "GARBAGE" for ch in row]
    state.current, state.hold = current, hold
    return state


def _flat(piece: str, left: int, row: int = B) -> R.PlannedMove:
    """I・O を平らに置く手。"""
    cells = [(row, left + i) for i in range(4)] if piece == "I" else [(row - r, left + c) for r in (0, 1) for c in (0, 1)]
    return R.PlannedMove(piece, tuple(sorted(cells)))


# T を (下から2段目の4〜6列目, 1段目の5列目) に回転で入れると TSD になる形。屋根は3段目の4列目
TSD_SLOT = ["###.......", "###...####", "####.#####"]
TSD_T = R.PlannedMove("T", ((B - 1, 3), (B - 1, 4), (B - 1, 5), (B, 4)), spin=True)


class ShapeTest(unittest.TestCase):
    def test_hole_and_overhang_are_told_apart(self) -> None:
        # 左: 完全にふさがった穴1つ / 右: 横から入れる張り出しの下が1マス
        grid = R._grid(_state(["##......##", "#.#.....#.", "###.....#."]))
        self.assertEqual(R.holes(grid), 3, "左の1マスと、右端のふたの下の2マス")
        grid = R._grid(_state(["##........", "#.........", "#........."]))
        self.assertEqual((R.holes(grid), R.overhangs(grid)), (0, 2))

    def test_well_and_tetris(self) -> None:
        self.assertEqual(R.well(R._grid(_state(["#########."] * 3))), (9, 3))
        ready = R.ready_clears(R._grid(_state(["#########."] * 4)))
        self.assertEqual([(g.name, g.piece) for g in ready], [("テトリス", "I")])
        self.assertEqual(R.ready_clears(R._grid(_state(["#########."] * 3))), ())
        # 井戸の上がふさがっていれば撃てない
        self.assertEqual(R.ready_clears(R._grid(_state([".........#"] + ["#########."] * 4))), ())

    def test_tsd_needs_the_roof(self) -> None:
        ready = R.ready_clears(R._grid(_state(["####......", *TSD_SLOT[1:]])))
        self.assertEqual([(g.name, set(g.cells)) for g in ready], [("TSD", set(TSD_T.cells))])
        self.assertEqual(R.ready_clears(R._grid(_state(TSD_SLOT))), (), "屋根が無いのに撃てると数えた")

    def test_safe_pieces(self) -> None:
        self.assertEqual(set(R.safe_pieces(R._grid(_state([])))), set("IOTLJ"), "空の盤面では S・Z は張り出しができる")


class LineReplayTest(unittest.TestCase):
    def test_hold_is_followed(self) -> None:
        replay = R.LineReplay(_state([], "O"), ["O", "I", "I", "O"])
        self.assertTrue(replay.play(_flat("I", 0)), "HOLD が空なら、操作ミノをしまって次のミノを使える")
        self.assertEqual((replay.steps[0].use_hold, replay.steps[0].hold, replay.queue), (True, "O", ["I", "O"]))
        self.assertTrue(replay.play(_flat("O", 4)), "HOLD と入れ替えて使える")
        self.assertEqual((replay.steps[1].use_hold, replay.steps[1].hold, replay.queue), (True, "I", ["O"]))
        self.assertEqual(replay.steps[1].path[0], "ホールド")
        self.assertTrue(replay.play(_flat("O", 6)))
        self.assertTrue(replay.finished)
        self.assertEqual([s.number for s in replay.steps], [1, 2, 3])

    def test_pieces_not_owned_or_unreachable_are_rejected(self) -> None:
        state = _state(["##########"[:9] + ".", ".#########"], "O")
        replay = R.LineReplay(state, ["O", "I", "T"])
        self.assertFalse(replay.play(_flat("O", 0)), "ブロックと重なる")
        self.assertFalse(replay.play(R.PlannedMove("T", ((B - 2, 0), (B - 2, 1), (B - 2, 2), (B - 3, 1)))), "まだ来ていない T を使った")
        self.assertEqual((replay.steps, replay.queue), ([], ["O", "I", "T"]))
        used = _state([], "O", hold="I")
        used.hold_used = True
        self.assertFalse(R.LineReplay(used, ["O", "T"]).play(_flat("I", 0)), "HOLD 済みなのに HOLD を使った")

    def test_the_game_state_is_untouched(self) -> None:
        state = _state(["#########."] * 4, "I")
        before = [list(row) for row in state.board]
        move = R.PlannedMove("I", tuple((r, 9) for r in range(B - 3, B + 1)))
        replay = R.LineReplay(state, ["I", "O"])
        self.assertTrue(replay.play(move))
        self.assertEqual((replay.steps[0].cleared, replay.steps[0].clear_name), (tuple(range(B - 3, B + 1)), "テトリス + パーフェクトクリア"))
        self.assertEqual((state.board, state.current, state.lines_cleared, state.history), (before, "I", 0, []))

    def test_last_held_piece_can_swap_with_an_unseen_piece(self) -> None:
        replay = R.LineReplay(_state([], "O", hold="I"), ["O", R.UNKNOWN])
        self.assertTrue(replay.play(_flat("O", 0)))
        self.assertTrue(replay.finished)
        self.assertTrue(replay.play(_flat("I", 4)))
        self.assertEqual(replay.steps[1].hold, R.UNKNOWN)
        self.assertIn("まだ見えていない次のミノと入れ替えて", "".join(R.build_reading(replay.steps).reasons[1]))


class ReasonTest(unittest.TestCase):
    def test_tsd_line_explains_fill_and_roof(self) -> None:
        # I を寝かせて屋根(3段目の4列目)を作ってから、T を回転で入れる
        state = _state(["##........", "###...####", "####.#####"], "O")
        roof = R.PlannedMove("O", ((B - 3, 2), (B - 3, 3), (B - 2, 2), (B - 2, 3)))
        replay = R.LineReplay(state, ["O", "T"])
        self.assertTrue(replay.play(roof))
        self.assertTrue(replay.play(TSD_T))
        self.assertEqual(replay.steps[1].clear_name, "TSD(Tスピンダブル)", "回転で入れる手順になっていない")
        reading = R.build_reading(replay.steps)
        self.assertEqual(reading.aim, ("2手目のTでTSDを撃つのが狙いです(火力4段)。",))
        self.assertIn("2手目のTSDで消す2段は、今の盤面でTが入ればそろう形になっています。", reading.basis)
        self.assertIn("Tを回転で引っかける屋根は1手目で作ります。", reading.basis)
        self.assertIn("2手目のTSDで、Tを回転で引っかける屋根を作ります。", reading.reasons[0])
        self.assertIn("Tを回転で入れ、TSD(Tスピンダブル)で2段を消します(火力4段)。", reading.reasons[1])

    def test_shape_left_after_the_last_move_is_the_aim(self) -> None:
        state = _state(["#########."] * 3 + ["#########."], "I")
        state.board[B - 3] = ["GARBAGE"] * 5 + [None] * 5  # 4段目は右の5マスが空き
        replay = R.LineReplay(state, ["I", "O"])
        self.assertTrue(replay.play(_flat("I", 5, B - 3)))
        reading = R.build_reading(replay.steps)
        self.assertEqual(reading.aim, ("Iでテトリスを撃てる形を作るのが狙いです(撃てば火力4段)。",))
        self.assertIn("この後のテトリスで消す4段のうち32マスは今の盤面で埋まっていて、足りない所を1手目で埋めます。", reading.basis)
        self.assertIn("最終手の後は、次にIが来ればテトリスを撃てます。", reading.basis)
        self.assertIn("この後のテトリスで消す段を4マス埋めます。", reading.reasons[0])
        self.assertIn("これで、Iが入ればテトリスを撃てる形になります。", reading.reasons[0])

    def test_perfect_clear_and_ren(self) -> None:
        # 2段を2手で消し切る(I → 1段消し、I → 残りを消してパフェ)
        state = _state(["######....", "######...."], "I")
        replay = R.LineReplay(state, ["I", "I"])
        self.assertTrue(replay.play(_flat("I", 6)))
        self.assertTrue(replay.play(_flat("I", 6)))
        reading = R.build_reading(replay.steps)
        self.assertEqual(reading.aim, ("2手目のIでパーフェクトクリアを取るのが狙いです(火力10段)。",))
        self.assertIn("2手で2段分の空きマスをちょうど埋め切り、盤面に何も残りません。", reading.basis)
        self.assertIn("続けて消して1RENになります。", reading.reasons[1])

    def test_ren_is_the_aim(self) -> None:
        state = _state(["######...."] * 3 + ["#.########"], "I")
        replay = R.LineReplay(state, ["I", "I", "I"])
        for _ in range(3):
            self.assertTrue(replay.play(_flat("I", 6, B - 1)))
        self.assertEqual(R.build_reading(replay.steps).aim, ("1手目から3手目まで続けて消し、2RENまでつなぐのが狙いです。",))

    def test_facts_agree_with_the_board_on_random_lines(self) -> None:
        """でたらめに置いた手順でも、数えたマスの合計が消えた段と合い、どの手にも理由がある。英語でも日本語が残らない。"""
        plugin = load_english().languages["en"]
        self.addCleanup(i18n.set_language, i18n.JA)
        japanese = re.compile(r"[぀-ヿ㐀-鿿]")
        left_over: set[str] = set()
        clears = 0
        for steps in _random_lines(60):
            goals = R._goals(steps)
            trace = R._trace(steps, goals)
            for step in steps:
                self.assertEqual(sum(trace.used.get(step.number, {}).values()), len(step.cleared) * COLS)
                clears += len(step.cleared)
            reading = R.build_reading(steps)
            self.assertEqual(len(reading.reasons), len(steps))
            sentences = [*reading.aim, *reading.basis, *(s for reason in reading.reasons for s in reason)]
            self.assertTrue(all(reading.reasons) and reading.aim)
            i18n.set_language("en", plugin.catalog, plugin.word_break)
            left_over |= {s for s in [*sentences, *(R.place_text(s.cells) for s in steps)] if japanese.search(i18n.tr(s))}
            i18n.set_language(i18n.JA)
        self.assertGreater(clears, 20, "消す手がほとんど無く、確かめたことにならない")
        self.assertEqual(left_over, set())

    def test_translations_match_the_source(self) -> None:
        source: set[str] = set()
        for name in ("reading.py", "window.py"):
            for node in ast.walk(ast.parse((ROOT / "uedock/games/tetris/education" / name).read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    source.add(node.value)
                elif isinstance(node, ast.JoinedStr):
                    source.add("".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values))
        catalog = (ROOT / "plugins/english/catalog_en.py").read_text(encoding="utf-8")
        section = catalog.split("# テトリスのシミュレーターの読み筋", 1)[1]
        keys = re.findall(r"^    '(.+?)': ['\"]", section, re.MULTILINE)
        self.assertGreater(len(keys), 40)
        self.assertEqual([k for k in keys if k not in source], [], "ソースに無い文言の訳")


def _random_lines(count: int) -> list[list[R.LineStep]]:
    """低い所を優先してでたらめに置いた手順(おじゃま入りの盤面から6手)。"""
    rng = random.Random(7)
    lines = []
    for _ in range(count):
        rows = []
        for _row in range(rng.randint(0, 6)):
            gap = rng.randrange(COLS)
            width = rng.choice((1, 1, 2, 4))
            rows.append("".join("." if gap <= c < gap + width else "#" for c in range(COLS)))
        queue = [rng.choice("IOTLJSZ") for _ in range(6)]
        replay = R.LineReplay(_state(rows, queue[0]), queue)
        while not replay.finished:
            grid = R._grid(replay.sim)
            plain, spin = lock_positions(R._filled(grid), replay.queue[0])
            options = sorted(plain, key=lambda cells: (-sum(r for r, _c in cells) - rng.random() * 4))
            clearing = [cells for cells in options if any(all(grid[r][c] is not None or (r, c) in cells for c in range(COLS)) for r in {r for r, _c in cells})]
            cells = (clearing or options)[0]
            if not replay.play(R.PlannedMove(replay.queue[0], cells, spin=cells in spin)):
                break
        if replay.steps:
            lines.append(replay.steps)
    return lines


class ScriptedEngine:
    """尋ねられた局面ごとに、決めておいた答えを順に返す。

    line: 読み筋用にもう1つ起動した時(twin)に、そのエンジンが返す答え。None なら起動できない。
    """

    def __init__(self, *answers: ColdClearMove | None, line: list[ColdClearMove | None] | None = None) -> None:
        self.answers = list(answers)
        self.line = line
        self.started: list[tuple] = []
        self.boards: list[int] = []  # 渡された盤面のマスの数
        self.twins: list[ScriptedEngine] = []
        self.replayed = 0  # twin が最初に受け取るはずの、これまでの局面の数
        self.closed = False

    def twin(self) -> ScriptedEngine:
        if self.line is None:
            raise FileNotFoundError("起動できない")
        self.twins.append(ScriptedEngine(*self.line))
        self.twins[-1].replayed = len(self.started)
        return self.twins[-1]

    def start_thinking(self, board, current, hold, next_queue, disallow_hold=False) -> None:
        self.started.append((current, hold, tuple(next_queue), disallow_hold))
        self.boards.append(sum(cell is not None for row in board.grid for cell in row))

    def poll_suggestion(self, _current):
        index = len(self.started) - self.replayed - 1
        return self.answers[index] if index < len(self.answers) else None

    def close(self) -> None:
        self.closed = True


def _move(*moves: tuple[str, int, int], use_hold: bool = False, aim: str | None = None) -> ColdClearMove:
    """(I か O, 左端の列, 下からの段)の並びを、エンジンの応答にする(可視20行の座標)。"""
    cells = [[(r - HIDDEN_ROWS, c) for r, c in _flat(piece, left, B - up).cells] for piece, left, up in moves]
    return ColdClearMove(
        use_hold=use_hold, piece=moves[0][0], landing_cells=cells[0], nodes=0, nps=0.0,
        plan=[(piece, c) for (piece, _l, _u), c in zip(moves[1:], cells[1:])], plan_spins=(False,) * (len(moves) - 1), aim=aim,
    )


class FixedSequence:
    seed, bags = 0, None

    def __init__(self, pieces: str) -> None:
        self.pieces = pieces

    def peek(self, index: int) -> str:
        return self.pieces[index]


def _practice(pieces: str) -> GameState:
    """操作ミノと NEXT5 が pieces の練習。それより先を読むと IndexError になる。"""
    state = GameState(sequence=FixedSequence(pieces), practice_id=-1)
    state._begin_turn(state._take_next())
    return state


def _run(advisor: Advisor, state: GameState, start: float = 0.0) -> list[R.Reading | None]:
    """0.1秒ごとに更新し、その時々の読み筋を返す。"""
    out = []
    for i in range(80):
        advisor.update(state, now=start + i * 0.1)
        out.append(advisor.reading(state))
    return out


class AdvisorReadingTest(unittest.TestCase):
    def _advisor(self, engine: ScriptedEngine) -> Advisor:
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False)
        advisor.reading_enabled = True
        return advisor

    def test_each_move_is_asked_on_another_engine(self) -> None:
        # 1手目の応答に付いてくる先の手(O を上に積む仮の置き方)は使わず、1手置くごとに尋ねた答えでつなぐ
        state = _practice("OOOOOI")
        line = [_move(("O", 2, 0), ("O", 0, 4)), _move(("O", 4, 0)), _move(("O", 6, 0)), _move(("O", 0, 2)), _move(("I", 4, 2))]
        engine = ScriptedEngine(_move(("O", 0, 0), ("O", 0, 2), ("O", 0, 4), aim="積み込み\n形を整える"), line=line)
        advisor = self._advisor(engine)
        readings = _run(advisor, state)
        self.assertEqual(engine.started, [("O", None, ("O", "O", "O", "O", "I"), False)], "提示に使うエンジンに仮の局面を渡した")
        (reader,) = engine.twins
        self.assertEqual(reader.started[0], engine.started[0], "これまでの局面を渡していない")
        self.assertEqual([(q[0], *q[2]) for q in reader.started[1:]], [tuple("OOOOI"[i:]) for i in range(5)])
        self.assertEqual(reader.boards, [0, 4, 8, 12, 16, 20])
        self.assertTrue(reader.closed, "読み終えたのに動かし続けている")
        self.assertFalse(engine.closed)
        shown = [(len(r.steps), r.pending) for r in readings if r is not None]
        self.assertEqual(sorted(set(shown)), [(n, n < 6) for n in range(1, 7)], "1手ずつ増えていない")
        last = readings[-1]
        self.assertEqual([s.cells for s in last.steps][:4], [_flat("O", c).cells for c in (0, 2, 4, 6)])
        self.assertEqual(last.engine_aim, "積み込み / 形を整える")
        rec = advisor.update(state, now=9.0)
        self.assertEqual((rec.cells, rec.steps), (last.steps[0].cells, last.steps[0].path), "1手目が提示と違う")
        self.assertEqual(len(last.guide), 6)

    def test_shown_moves_do_not_change_while_reading(self) -> None:
        line = [_move(("O", c, 0)) for c in (2, 4, 6)] + [_move(("O", 0, 2)), _move(("I", 4, 2))]
        readings = [r for r in _run(self._advisor(ScriptedEngine(_move(("O", 0, 0)), line=line)), _practice("OOOOOI")) if r is not None]
        for before, after in zip(readings, readings[1:]):
            self.assertEqual(after.steps[: len(before.steps)], before.steps)

    def test_after_hold_the_rest_is_asked_with_the_real_hold(self) -> None:
        # HOLD 済みの局面では、エンジンの窓口が HOLD を操作ミノに差し替える。2手目からは本物の HOLD で尋ねる
        state = _practice("IOOOOOO")
        state.use_hold()
        self.assertEqual((state.current, state.hold), ("O", "I"))
        engine = ScriptedEngine(_move(("O", 0, 0), ("O", 2, 0)), line=[_move(("I", 2, 0)), _move(("O", 6, 0))])
        last = _run(self._advisor(engine), state)[-1]
        self.assertEqual(engine.started, [("O", "I", ("O",) * 5, True)])
        self.assertEqual(engine.twins[0].started[1], ("O", "I", ("O",) * 4, False), "本物の HOLD で尋ねていない")
        self.assertEqual([(s.piece, s.use_hold) for s in last.steps][:2], [("O", False), ("I", True)])

    def test_unplayable_or_missing_answer_ends_the_line(self) -> None:
        for answer in (_move(("O", 0, 0)), None):  # 置けない場所 / 答えが来ない
            engine = ScriptedEngine(_move(("O", 0, 0)), line=[answer])
            last = _run(self._advisor(engine), _practice("OOOOOI"))[-1]
            self.assertEqual((len(last.steps), last.pending, len(engine.twins)), (1, False, 1))
            self.assertTrue(engine.twins[0].closed)

    def test_late_answer_is_waited_for(self) -> None:
        engine = ScriptedEngine(_move(("O", 0, 0)), line=[None])
        advisor, state = self._advisor(engine), _practice("OOOOOI")
        _run(advisor, state)
        advisor._reset_line()
        for i in range(12):
            advisor.update(state, now=20 + i * 0.1)
        self.assertTrue(advisor.reading(state).pending, "答えが遅いだけで終えている")
        engine.twins[-1].answers = [_move(("O", 2, 0))]
        for i in range(12, 15):
            advisor.update(state, now=20 + i * 0.1)
        self.assertEqual(len(advisor.reading(state).steps), 2)

    def test_without_another_engine_the_answer_is_used(self) -> None:
        # もう1つ起動できない時は、1手目の応答に付いてきた先の手で代える(提示は止めない)
        engine = ScriptedEngine(_move(("O", 0, 0), ("O", 2, 0), ("O", 4, 0)))
        advisor, state = self._advisor(engine), _practice("OOOOOI")
        last = _run(advisor, state)[-1]
        self.assertEqual((len(last.steps), last.pending), (3, False))
        self.assertIsNotNone(advisor.update(state, now=9.0))
        self.assertEqual((advisor.status, engine.closed), ("", False))

    def test_new_sequence_restarts_the_engine(self) -> None:
        # 1手も置かずに配列を替えると盤面は空のままで、エンジンは前の配列で選んだ定跡を続けてしまう
        engines: list[ScriptedEngine] = []

        def start() -> ScriptedEngine:
            engines.append(ScriptedEngine(_move(("O", 0, 0)), _move(("O", 2, 0)), line=[]))
            return engines[-1]

        advisor = Advisor(engine_factory=start, opener_enabled=False)
        first = GameState.new(55)
        advisor.update(first, now=0.0)
        first.hard_drop()
        advisor.update(first, now=1.0)
        self.assertEqual((len(engines), len(engines[0].started)), (1, 2), "同じ練習の間は起動し直さない")
        second = first.reset_new_sequence(56)
        advisor.update(second, now=2.0)
        self.assertEqual(([e.closed for e in engines], len(engines[1].started)), ([True, False], 1))
        advisor.update(second.reset_same_sequence(), now=3.0)
        self.assertEqual([e.closed for e in engines], [True, True, False])

    def test_undo_replays_the_remaining_turns(self) -> None:
        # ブロックの減った盤面をそのまま渡すと、エンジンは図から外れたとみなして定跡をやめる
        state = _practice("OIOIOIOIOI")
        engine = ScriptedEngine(line=[])
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False)
        for i in range(3):
            advisor.update(state, now=float(i))
            state.hard_drop()
        advisor.update(state, now=3.0)
        self.assertEqual((engine.boards, engine.twins), ([0, 4, 8, 12], []), "進む間は起動し直さない")
        state.undo()
        state.undo()
        advisor.update(state, now=4.0)
        (again,) = engine.twins
        self.assertEqual((engine.closed, again.boards), (True, [0, 4, 4]))
        self.assertIs(advisor._engine, again)
        # 戻した直後に別の場所へ置いた(間に更新が無く、手番の数は同じ)場合も、置き直した方の局面だけを渡す
        again.line = []
        state.hard_drop()
        advisor.update(state, now=5.0)
        state.undo()
        state.move_left()
        state.hard_drop()
        advisor.update(state, now=6.0)
        self.assertEqual(again.twins[0].boards, [0, 4, 4, 8])

    def test_undo_without_another_engine_keeps_the_current_one(self) -> None:
        state = _practice("OIOIOIOI")
        engine = ScriptedEngine()  # もう1つ起動できない
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False)
        advisor.update(state, now=0.0)
        state.hard_drop()
        advisor.update(state, now=1.0)
        state.undo()
        advisor.update(state, now=2.0)
        self.assertEqual((engine.boards, engine.closed, advisor.status), ([0, 4, 0], False, "AIが考えています…"))

    def test_both_engines_aim_at_the_same_opening(self) -> None:
        from unittest.mock import patch

        from uedock.games.tetris.education.advisor import practice_engine
        from uedock.games.tetris.engine import cold_clear_client

        class Client(cold_clear_client.ColdClearClient):
            def __init__(self, engine=None, opening=None, extra_args=None) -> None:
                self.engine, self.opening, self.extra_args = engine, opening, list(extra_args or [])

        with patch.object(cold_clear_client, "ColdClearClient", Client):
            started = [practice_engine() for _ in range(60)]
        self.assertEqual({e.opening for e in started}, {"td", "plain"})
        for e in started:
            self.assertEqual((e.twin().engine, e.twin().opening, e.twin().extra_args), (e.engine, e.opening, e.extra_args))

    def test_disabled_reading_asks_nothing_more(self) -> None:
        engine = ScriptedEngine(_move(("O", 0, 0)), line=[_move(("O", 2, 0))])
        advisor, state = self._advisor(engine), _practice("OOOOOI")
        advisor.reading_enabled = False
        self.assertEqual(set(_run(advisor, state)), {None})
        self.assertEqual((len(engine.started), engine.twins), (1, []))
        # 読んでいる途中で隠したら止め、また出したら同じ手番でも最初から読む
        advisor.reading_enabled = True
        for i in range(4):
            advisor.update(state, now=20 + i * 0.1)
        advisor.reading_enabled = False
        advisor.update(state, now=21.0)
        self.assertEqual([t.closed for t in engine.twins], [True])
        advisor.reading_enabled = True
        self.assertEqual(len(_run(advisor, state, 30.0)[-1].steps), 2)

    def test_next_turn_starts_over(self) -> None:
        state = _practice("OOOOOIO")
        engine = ScriptedEngine(_move(("O", 0, 0)), _move(("O", 0, 0)), line=[_move(("O", 2, 0))])
        advisor = self._advisor(engine)
        self.assertIsNotNone(_run(advisor, state)[-1])
        state.hard_drop()
        advisor.update(state, now=10.0)
        self.assertIsNone(advisor.reading(state), "前の手番の読み筋が残っている")
        _run(advisor, state, 11.0)
        self.assertEqual(engine.twins[1].started[:2], engine.started, "次の手番では、置いた手までの局面を渡し直す")


class ReadingWindowTest(unittest.TestCase):
    def _window(self, engine) -> PracticeWindow:
        window = PracticeWindow(seed=5, advisor=Advisor(engine_factory=lambda: engine, opener_enabled=False))
        window.pad = type("P", (), {"find": lambda s: False, "connected": lambda s: False, "poll": lambda s: set()})()
        window.pad_timer.stop()
        self.addCleanup(window.close)
        return window

    def _show(self, window: PracticeWindow, state: GameState) -> None:
        window._replace_state(state)
        for i in range(80):
            window.advisor.update(state, now=1000.0 + i * 0.1)
        window.refresh()

    def test_panel_lists_every_move_and_the_reasons(self) -> None:
        line = [_move(("O", c, up)) for c, up in ((2, 0), (4, 0), (6, 0), (0, 2))] + [_move(("I", 4, 2))]
        engine = ScriptedEngine(_move(("O", 0, 0)), line=line)
        window = self._window(engine)
        engine.started.clear()
        self._show(window, _practice("OOOOOI"))
        rows = [text.text() for row, _board, text in window.reading_panel.rows if not row.isHidden()]
        self.assertEqual(len(rows), 6)
        self.assertIn("1手目: O", rows[0])
        self.assertIn("左から1〜2列目", rows[0])
        self.assertIn("6手目(最終手): I", rows[5])
        self.assertIn("土台を積む手順です。", window.reading_panel.summary.text())
        self.assertIs(window.board_view.reading, window._last_reading)
        self.assertFalse(window.grab().isNull(), "番号つきの盤面を描けない")

    def test_toggle_hides_the_panel_and_is_remembered(self) -> None:
        window = self._window(ScriptedEngine())
        self.assertFalse(window.reading_panel.isHidden())
        window.show_reading_check.click()
        self.addCleanup(keybindings.save_view, dict(keybindings.DEFAULT_VIEW), window.view_path)
        self.assertTrue(window.reading_panel.isHidden())
        self.assertFalse(window.advisor.reading_enabled, "隠しているのに計算している")
        self.assertFalse(keybindings.load_view(window.view_path)["show_reading"])
        window.show_reading_check.click()
        self.assertFalse(window.reading_panel.isHidden())
        window.perform("toggle_hints")
        self.assertTrue(window.reading_panel.isHidden(), "提示を隠しても読み筋が残っている")

    def test_window_width_follows_the_panel(self) -> None:
        window = self._window(ScriptedEngine())
        window.setAttribute(QtCore.Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.show()
        self.addCleanup(keybindings.save_view, dict(keybindings.DEFAULT_VIEW), window.view_path)
        window.resize(window.width() + 60, window.height())  # 利用者が広げた分は残す
        wide = window.width()
        for hide in (window.show_reading_check.click, lambda: window.perform("toggle_hints")):
            hide()
            _app.processEvents()
            self.assertEqual(window.width(), wide - READING_WIDTH - window.center_row.spacing(), "隠した後に空きが残っている")
            hide()
            _app.processEvents()
            self.assertEqual(window.width(), wide)

    def test_other_sources_explain_how_to_see_the_line(self) -> None:
        window = self._window(ScriptedEngine())
        self.assertEqual(window.advisor.active_id, AI_ID)
        window.advisor.active_id = "はちみつ砲"
        window._refresh_reading(True)
        self.assertIn("「優先」をAIに切り替える", window.reading_panel.summary.text())


if __name__ == "__main__":
    unittest.main()

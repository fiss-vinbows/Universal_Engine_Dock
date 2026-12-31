"""シミュレーターの読み筋(1手目から最終手まで)と狙いの根拠のテスト。思考エンジンは偽物で置き換える。"""

from __future__ import annotations

import ast
import os
import random
import re
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

import tests.tetris.config_isolation  # noqa: E402,F401  本番の設定ファイルを使わない
from tests.test_i18n import load_english  # noqa: E402
from uedock import i18n  # noqa: E402
from uedock.games.tetris.education import keybindings  # noqa: E402
from uedock.games.tetris.education import reading as R  # noqa: E402,N812
from uedock.games.tetris.education.advisor import AI_ID, MAX_THINK_SEC, Advisor, _Settle  # noqa: E402
from uedock.games.tetris.education.rules import COLS, HIDDEN_ROWS, ROWS, GameState  # noqa: E402
from uedock.games.tetris.education.window import FILTER_TAB, READING_TAB, SETTINGS_TAB, PracticeWindow  # noqa: E402
from uedock.games.tetris.engine.cold_clear_client import ColdClearMove  # noqa: E402
from uedock.games.tetris.engine.srs_reach import lock_positions, perform_path  # noqa: E402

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
        return self.answers[index] if 0 <= index < len(self.answers) else None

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
        self.assertEqual(shown[-1], (6, False))
        self.assertEqual(shown, sorted(shown), "読めた所までの表示が、途中で減っている")
        self.assertGreater(shown[0][0], 1, "すぐ読み終わるはずなのに、1手ずつ出している")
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
            no_td = {practice_engine(templates=False).opening for _ in range(60)}
            no_c4w = {practice_engine(c4w=False).opening for _ in range(60)}
        self.assertEqual({e.opening for e in started}, {"td", "plain"})
        self.assertEqual(no_td, {"plain"}, "定跡を使わない指定なのに、目指すことがある")
        self.assertEqual(no_c4w, {"td+no_mid_c4w", "plain+no_mid_c4w"})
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


class SlowStartEngine(ScriptedEngine):
    """gate が立つまで、twin の起動が終わらないエンジン。"""

    def __init__(self, *answers, **kwargs) -> None:
        super().__init__(*answers, **kwargs)
        self.gate = threading.Event()

    def twin(self) -> ScriptedEngine:
        self.gate.wait(20)
        return super().twin()


class ReaderStartTest(unittest.TestCase):
    """画面で使う時(pc_async)は、読み筋用のエンジンを裏で起動し、その間も更新を止めない。"""

    def _start(self, line, pieces: str = "OOOOOIO") -> tuple[SlowStartEngine, Advisor, GameState]:
        engine = SlowStartEngine(_move(("O", 0, 0), ("O", 2, 0)), _move(("O", 4, 0)), line=line)
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, reading_enabled=True, pc_async=True, prefetch_enabled=False)
        self.addCleanup(advisor.close)
        self.addCleanup(engine.gate.set)
        state = _practice(pieces)
        began = time.monotonic()
        readings = _run(advisor, state)
        self.assertLess(time.monotonic() - began, 10, "起動を待って止まった")
        self.assertEqual((len(readings[-1].steps), readings[-1].pending), (1, True), "起動を待つ間は、読めた所までを出す")
        self.assertIsNotNone(advisor._reader_start)
        return engine, advisor, state

    def test_line_continues_after_the_engine_started(self) -> None:
        engine, advisor, state = self._start([_move(("O", 2, 0)), _move(("O", 4, 0))])
        engine.gate.set()
        self.assertTrue(advisor._reader_start.done.wait(20))
        last = _run(advisor, state, 10.0)[-1]
        self.assertEqual((len(last.steps), last.pending), (3, False))
        (reader,) = engine.twins
        self.assertEqual(reader.started[0], engine.started[0], "これまでの局面を渡していない")
        self.assertTrue(reader.closed)

    def test_engine_started_too_late_is_closed_and_not_used(self) -> None:
        for close in (False, True):  # 起動の途中で次の手を置いた / 画面を閉じた
            with self.subTest(close=close):
                engine, advisor, state = self._start([_move(("O", 2, 0))])
                old = advisor._reader_start
                if close:
                    advisor.close()
                else:
                    state.hard_drop()
                    advisor.update(state, now=10.0)
                    self.assertIsNone(advisor.reading(state), "前の手番の読み筋が残っている")
                self.assertIsNone(advisor._reader_start)
                engine.gate.set()
                self.assertTrue(old.done.wait(20))
                self.assertEqual([t.closed for t in engine.twins], [True], "要らなくなったエンジンが残っている")

    def test_finished_but_unused_engine_is_closed(self) -> None:
        engine, advisor, _state = self._start([_move(("O", 2, 0))])
        engine.gate.set()
        self.assertTrue(advisor._reader_start.done.wait(20))
        advisor.close()
        self.assertEqual([t.closed for t in engine.twins], [True])

    def test_failed_start_uses_the_first_answer(self) -> None:
        engine, advisor, state = self._start(None)
        engine.gate.set()
        self.assertTrue(advisor._reader_start.done.wait(20))
        last = _run(advisor, state, 10.0)[-1]
        self.assertEqual((len(last.steps), last.pending), (2, False), "1手目の応答に付いてきた先の手で代えていない")


class UndoRestartTest(unittest.TestCase):
    """画面で使う時(pc_async)は、一手戻した時のエンジンの起動し直しも裏で行う。"""

    def _start(self, line=()) -> tuple[SlowStartEngine, Advisor, GameState]:
        """3手置いて2手戻し、替えのエンジンの起動を待っている所。"""
        engine = SlowStartEngine(line=line if line is None else list(line))
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, pc_async=True, prefetch_enabled=False)
        self.addCleanup(advisor.close)
        self.addCleanup(engine.gate.set)
        state = _practice("OIOIOIOIOIOI")
        for i in range(3):
            advisor.update(state, now=float(i))
            state.hard_drop()
        advisor.update(state, now=3.0)
        state.undo()
        state.undo()
        began = time.monotonic()
        advisor.update(state, now=4.0)
        self.assertLess(time.monotonic() - began, 10, "起動を待って止まった")
        self.assertIsNotNone(advisor._restart)
        return engine, advisor, state

    def _finish(self, engine: SlowStartEngine, advisor: Advisor, state: GameState, now: float) -> None:
        start = advisor._restart
        engine.gate.set()
        self.assertTrue(start.done.wait(20))
        advisor.update(state, now=now)
        self.assertIsNone(advisor._restart)

    def test_engine_is_replaced_after_it_started(self) -> None:
        engine, advisor, state = self._start()
        engine.answers = [_move(("O", 0, 0))] * 9
        for i in range(5):
            self.assertIsNone(advisor.update(state, now=5.0 + i), "戻す前のエンジンの答えを出している")
        self.assertEqual(engine.boards, [0, 4, 8, 12], "戻した盤面を、前のエンジンに渡している")
        self._finish(engine, advisor, state, 10.0)
        (again,) = engine.twins
        self.assertIs(advisor._engine, again)
        self.assertEqual((engine.closed, again.boards), (True, [0, 4, 4]))
        self.assertEqual(advisor.status, "AIが考えています…")
        again.replayed, again.answers = 0, [None, None, _move(("I", 0, 0))]
        advisor.update(state, now=11.0)
        rec = advisor.update(state, now=12.0)
        self.assertEqual(rec.piece, "I", "替えた後に答えが出ない")

    def test_turns_played_while_starting_are_given_afterwards(self) -> None:
        engine, advisor, state = self._start()
        for i in range(2):
            state.hard_drop()
            advisor.update(state, now=5.0 + i)
        self._finish(engine, advisor, state, 10.0)
        self.assertEqual([t.boards for t in engine.twins], [[0, 4, 4, 8, 12]], "起動している間の手番が抜けた")

    def test_undo_again_while_starting(self) -> None:
        engine, advisor, state = self._start()
        first = advisor._restart
        state.hard_drop()
        advisor.update(state, now=5.0)
        state.undo()  # 起動を始めた後の手番だけを戻す: 同じエンジンを待つ
        advisor.update(state, now=6.0)
        self.assertIs(advisor._restart, first)
        state.undo()  # 渡してある手番まで戻す: 起動し直す
        advisor.update(state, now=7.0)
        self.assertIsNot(advisor._restart, first)
        self._finish(engine, advisor, state, 10.0)
        self.assertTrue(first.done.wait(20))
        self.assertEqual(sorted((t.closed, t.boards) for t in engine.twins), [(False, [0, 0]), (True, [0, 4])])
        self.assertEqual(advisor._engine.boards, [0, 0])

    def test_failed_start_keeps_the_current_engine(self) -> None:
        engine, advisor, state = self._start(line=None)
        self._finish(engine, advisor, state, 10.0)
        self.assertIs(advisor._engine, engine)
        self.assertEqual((engine.closed, engine.boards), (False, [0, 4, 8, 12, 4]))

    def test_closing_while_starting_leaves_no_engine(self) -> None:
        engine, advisor, _state = self._start()
        start = advisor._restart
        advisor.close()
        engine.gate.set()
        self.assertTrue(start.done.wait(20))
        self.assertEqual(([t.closed for t in engine.twins], engine.closed), ([True], True))


class FollowLineTest(unittest.TestCase):
    """大きな消し(TSD など)のある読み筋は、撃ち終えるまで、そのとおりに置いている間は出し続ける。"""

    ROOF = _flat("O", 2, B - 2)
    SIDE = _flat("O", 8, B - 2)

    def _start(self, pieces: str = "OOTIOIOIOI", first: R.PlannedMove | None = None) -> tuple[GameState, ScriptedEngine, Advisor]:
        """O を右端に置き、O で屋根を作り、T で TSD を撃つ読み筋を読み終えた所。"""
        state = GameState(sequence=FixedSequence(pieces), practice_id=-1)
        for i, row in enumerate(["##........", "###...####", "####.#####"]):
            state.board[ROWS - 3 + i] = [None if ch == "." else "GARBAGE" for ch in row]
        state._begin_turn(state._take_next())
        engine = ScriptedEngine(self._answer(first or self.SIDE), line=[self._answer(self.ROOF), self._answer(TSD_T)])
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, reading_enabled=True)
        steps = _run(advisor, state)[-1].steps
        self.assertEqual([s.big for s in steps], [None, None, "TSD"], "前提: 3手目が TSD の読み筋")
        return state, engine, advisor

    @staticmethod
    def _answer(move: R.PlannedMove) -> ColdClearMove:
        return ColdClearMove(
            use_hold=False, piece=move.piece, landing_cells=[(r - HIDDEN_ROWS, c) for r, c in move.cells], nodes=0, nps=0.0,
            placement={"spin": "full" if move.spin else "none"},
        )

    @staticmethod
    def _place(state: GameState, step: R.LineStep) -> None:
        if step.use_hold and not state.hold_used:
            state.use_hold()
        perform_path(state, tuple(op for op in step.path if op != "ホールド"))
        state.hard_drop()

    def test_the_rest_is_shown_at_once_until_the_tsd(self) -> None:
        state, engine, advisor = self._start()
        steps = advisor.reading(state).steps
        for turn in (1, 2):
            self._place(state, steps[turn - 1])
            rec = advisor.update(state, now=10.0 * turn)  # 置いた後の最初の更新で、もう出ている
            shown = advisor.reading(state)
            self.assertEqual([(s.piece, s.cells, s.path) for s in shown.steps], [(s.piece, s.cells, s.path) for s in steps[turn:]])
            self.assertEqual((shown.pending, shown.steps[0].number), (False, 1))
            self.assertEqual((rec.piece, rec.cells, rec.steps), (steps[turn].piece, steps[turn].cells, steps[turn].path))
            self.assertEqual((rec.source, advisor.status), (f"AI({advisor.ai_label}) TSDまであと{3 - turn}手", ""))
            _run(advisor, state, 10.0 * turn)
            self.assertIs(advisor.reading(state), shown, "続きを出した後に作り直している")
        self.assertEqual(len(engine.twins), 1, "読み筋どおりなのに尋ね直した")
        self.assertEqual(len(engine.started), 3, "定跡の進み具合を数えるエンジンには、どの手番の局面も渡す")
        self._place(state, steps[2])
        self.assertEqual(state.last_clear, "TSD(Tスピンダブル)")
        advisor.update(state, now=40.0)
        self.assertIsNone(advisor.reading(state), "撃ち終えたら考え直す")
        self.assertEqual((len(engine.started), advisor.status), (4, "AIが考えています…"))

    def test_another_place_is_thought_again_and_undo_returns(self) -> None:
        state, _engine, advisor = self._start()
        steps = advisor.reading(state).steps
        state.hard_drop()  # 読み筋と違う場所(出現位置の真下)
        advisor.update(state, now=10.0)
        self.assertIsNone(advisor.reading(state))
        self.assertEqual(advisor.status, "AIが考えています…")
        state.undo()
        advisor.update(state, now=11.0)
        self.assertEqual([s.cells for s in advisor.reading(state).steps], [s.cells for s in steps])
        # 戻した直後に別の場所へ置いた(間に更新が無く、手番の数は同じ)場合も、前の続きを出さない
        self._place(state, steps[0])
        advisor.update(state, now=12.0)
        self.assertIsNotNone(advisor.reading(state))
        state.undo()
        state.hard_drop()
        advisor.update(state, now=13.0)
        self.assertIsNone(advisor.reading(state))

    def test_garbage_ends_the_line(self) -> None:
        state, _engine, advisor = self._start()
        self._place(state, advisor.reading(state).steps[0])
        advisor.update(state, now=10.0)
        self.assertIsNotNone(advisor.reading(state))
        state.add_garbage(1, random.Random(0))
        advisor.update(state, now=11.0)
        self.assertIsNone(advisor.reading(state), "盤面が変わったのに、前の座標で続けている")

    def test_hold_in_the_line(self) -> None:
        # T を HOLD して O を2つ置き、HOLD の T で撃つ。HOLD した所でも、HOLD の T を撃つ所でも作り直さない
        state, engine, advisor = self._start("TOOIOIOIOI")
        steps = advisor.reading(state).steps
        self.assertEqual([s.use_hold for s in steps], [True, False, True])
        state.use_hold()
        rec = advisor.update(state, now=10.0)
        self.assertEqual((rec.use_hold, rec.cells), (False, steps[0].cells))
        for turn, step in enumerate(steps):
            shown = advisor.reading(state)
            self.assertEqual([s.cells for s in shown.steps], [s.cells for s in steps[turn:]])
            self._place(state, shown.steps[0])
            advisor.update(state, now=20.0 + turn)
        self.assertEqual(state.last_clear, "TSD(Tスピンダブル)")
        self.assertEqual(len(engine.twins), 1)

    def test_another_hold_is_thought_again(self) -> None:
        state, _engine, advisor = self._start("OOTIOIOIOI")
        self._place(state, advisor.reading(state).steps[0])
        advisor.update(state, now=10.0)
        state.use_hold()  # 屋根の O を HOLD して T を持った: 読み筋の順には置けない
        advisor.update(state, now=11.0)
        self.assertIsNone(advisor.reading(state))

    def test_hiding_and_changing_the_engine(self) -> None:
        state, _engine, advisor = self._start()
        self._place(state, advisor.reading(state).steps[0])
        advisor.update(state, now=10.0)
        advisor.reading_enabled = False
        self.assertIsNotNone(advisor.update(state, now=11.0))
        self.assertIsNone(advisor.reading(state))
        advisor.reading_enabled = True
        advisor.update(state, now=12.0)
        self.assertEqual(len(advisor.reading(state).steps), 2, "隠して出し直しても続きのまま")
        advisor.set_engine(lambda: ScriptedEngine(line=[]), "別のエンジン")
        advisor.update(state, now=13.0)
        self.assertIsNone(advisor.reading(state), "前のエンジンの読み筋を、別のエンジンの物として出している")

    def test_source_is_translated(self) -> None:
        plugin = load_english().languages["en"]
        self.addCleanup(i18n.set_language, i18n.JA)
        i18n.set_language("en", plugin.catalog, plugin.word_break)
        self.assertEqual(i18n.tr("AI(KasugAI) TSDまであと2手"), "AI (KasugAI): TSD in 2 move(s)")
        self.assertEqual(i18n.tr("AI(KasugAI) テトリスまであと1手"), "AI (KasugAI): Tetris in 1 move(s)")


class SettleTest(unittest.TestCase):
    def test_decided_when_the_answer_stays_or_time_is_up(self) -> None:
        a, b = _move(("O", 0, 0)), _move(("O", 2, 0))
        settle = _Settle(0.0, 0.1)
        self.assertFalse(settle.feed(0.05, None))
        self.assertFalse(settle.feed(0.06, a))
        self.assertFalse(settle.feed(0.12, b), "答えが変わったのに決めた")
        self.assertFalse(settle.feed(0.2, b))
        self.assertTrue(settle.feed(0.23, b))
        self.assertIs(settle.move, b)
        settle = _Settle(0.0, 0.1)
        for i in range(1, 100):  # 変わり続けても、上限で決める
            if settle.feed(i * 0.05, (a, b)[i % 2]):
                break
        self.assertAlmostEqual(i * 0.05, MAX_THINK_SEC)
        self.assertFalse(_Settle(0.0, 0.1).feed(5.0, None), "答えが無いのに決めた")


class RuleEngine:
    """渡された操作ミノを、届く所のうち一番低い所(同じなら左)に置くエンジン。HOLD は使わない。"""

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.gate = gate  # あれば、立つまで答えない(twin だけ)
        self.asked: list[tuple] = []  # 尋ねられた(操作ミノ, NEXT...)
        self.twins: list[RuleEngine] = []
        self.closed = False
        self.waits = False

    def twin(self) -> RuleEngine:
        engine = RuleEngine(self.gate)
        engine.waits = self.gate is not None
        self.twins.append(engine)
        return engine

    def start_thinking(self, board, current, hold, next_queue, disallow_hold=False) -> None:
        self.asked.append((current, *next_queue))
        self.cells = frozenset((r + HIDDEN_ROWS, c) for r, row in enumerate(board.grid) for c, v in enumerate(row) if v is not None)

    def poll_suggestion(self, current):
        if self.waits and not self.gate.is_set():
            return None
        spots = lock_positions(self.cells, current)[0]
        cells = max(spots, key=lambda p: (sum(r for r, _c in p), -sum(c for _r, c in p)))
        return ColdClearMove(use_hold=False, piece=current, landing_cells=[(r - HIDDEN_ROWS, c) for r, c in cells], nodes=0, nps=0.0,
                             placement=None)

    def close(self) -> None:
        self.closed = True


class ReadAheadTest(unittest.TestCase):
    """推奨どおりに置いた後の読み筋を、次に来うるミノごとに先に読んでおく。"""

    def _start(self, engine: RuleEngine, seed: int = 3) -> tuple[Advisor, GameState]:
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, reading_enabled=True, prefetch_enabled=True)
        self.addCleanup(advisor.close)
        state = GameState.new(seed)
        self.assertEqual(len(_run(advisor, state)[-1].steps), 6)
        return advisor, state

    @staticmethod
    def _wait(advisor: Advisor) -> None:
        limit = time.monotonic() + 20
        while not all(line.done.is_set() for line in list(advisor._ahead.values())) and time.monotonic() < limit:
            time.sleep(0.01)

    def test_the_next_line_is_ready_when_the_piece_is_placed(self) -> None:
        engine = RuleEngine()
        advisor, state = self._start(engine)
        for turn in range(1, 5):
            self._wait(advisor)
            started = len(engine.twins)
            FollowLineTest._place(state, advisor.reading(state).steps[0])
            advisor.update(state, now=100.0 * turn)  # 置いた後の最初の更新
            shown = advisor.reading(state)
            self.assertEqual((len(shown.steps), shown.pending, advisor.status), (6, False, ""))
            fresh = Advisor(engine_factory=RuleEngine, opener_enabled=False, reading_enabled=True)
            self.assertEqual([s.cells for s in _run(fresh, state)[-1].steps], [s.cells for s in shown.steps], "普通に読んだ時と違う")
            _run(advisor, state, 100.0 * turn)
            self.assertIs(advisor.reading(state), shown)
            self._wait(advisor)
            self.assertLessEqual(len(engine.twins) - started, 7, "もう読んである手番を、また読んでいる")
        self.assertTrue(all(t.closed for t in engine.twins), "読み終えたエンジンが残っている")

    def test_only_pieces_that_can_come_are_read(self) -> None:
        # 7種1巡の2個目までしか見えていない時は、残りの種類だけを読む。実際に来るミノは見ない
        peeked: list[int] = []

        class Recorded(FixedSequence):
            def peek(self, index: int) -> str:
                peeked.append(index)
                return super().peek(index)

        engine = RuleEngine()
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, reading_enabled=True, prefetch_enabled=True)
        self.addCleanup(advisor.close)
        state = GameState(sequence=Recorded("IOTSZJLIOTSZJL"), practice_id=-1)
        state._begin_turn(state._take_next())
        FollowLineTest._place(state, _run(advisor, state)[-1].steps[0])
        state.hard_drop()
        state.hard_drop()  # 操作ミノは S、見えているのは次の袋の IO まで
        _run(advisor, state, 100.0)
        self._wait(advisor)
        self.assertEqual({key[2][-1] for key in advisor._ahead}, set("TSZJL"))
        self.assertLessEqual(max(peeked), 8, "まだ見えていないミノを見た")

    def test_unfinished_line_is_waited_for(self) -> None:
        gate = threading.Event()
        gate.set()
        engine = RuleEngine(gate)
        advisor, state = self._start(engine)
        self._wait(advisor)
        FollowLineTest._place(state, advisor.reading(state).steps[0])
        gate.clear()  # ここからの先読みは終わらない
        advisor.update(state, now=100.0)
        FollowLineTest._place(state, advisor.reading(state).steps[0])
        advisor.update(state, now=101.0)
        self.assertIsNone(advisor.reading(state))
        self.assertEqual(len(advisor._ahead), 1, "来なかったミノの分も読み続けている")
        gate.set()
        self._wait(advisor)
        advisor.update(state, now=101.1)
        self.assertEqual(len(advisor.reading(state).steps), 6)
        self.assertEqual(advisor.status, "")

    def test_another_place_cancels_the_reading_ahead(self) -> None:
        gate = threading.Event()
        gate.set()
        engine = RuleEngine(gate)
        advisor, state = self._start(engine)
        self._wait(advisor)
        lines = list(advisor._ahead.values())
        state.hard_drop()  # 出現位置の真下(読み筋は左端)
        advisor.update(state, now=100.0)
        self.assertIsNone(advisor.reading(state), "違う場所に置いたのに、先読みを出した")
        self.assertTrue(lines and all(line.cancel.is_set() for line in lines))
        advisor.close()
        self.assertEqual(advisor._ahead, {})

    def test_failed_reading_ahead_falls_back(self) -> None:
        engine = RuleEngine()
        advisor, state = self._start(engine)
        self._wait(advisor)
        for line in advisor._ahead.values():
            line.steps = ()  # 起動できなかった時など
        FollowLineTest._place(state, advisor.reading(state).steps[0])
        self.assertEqual(len(_run(advisor, state, 100.0)[-1].steps), 6, "先読みに失敗したら、置いた後に普通に読む")

    def test_hold_keeps_what_was_read(self) -> None:
        engine = RuleEngine()
        advisor, state = self._start(engine)
        self._wait(advisor)
        keys = set(advisor._ahead)
        state.use_hold()
        advisor.update(state, now=100.0)
        self.assertEqual(set(advisor._ahead), keys, "まだ置いていないのに、先読みを捨てた")

    def test_not_used_when_off(self) -> None:
        engine = RuleEngine()
        advisor = Advisor(engine_factory=lambda: engine, opener_enabled=False, reading_enabled=True)
        _run(advisor, GameState.new(3))
        self.assertEqual((advisor._ahead, len(engine.twins)), ({}, 1))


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

    def test_switch_hides_the_line_and_is_remembered(self) -> None:
        window = self._window(ScriptedEngine(_move(("O", 0, 0)), line=[_move(("O", 2, 0))]))
        self.addCleanup(keybindings.save_view, dict(keybindings.DEFAULT_VIEW), window.view_path)
        for tab in (FILTER_TAB, SETTINGS_TAB, READING_TAB):
            window.tabs.setCurrentIndex(tab)
            self.assertTrue(window.advisor.reading_enabled, "タブを替えただけで読み筋が止まった")
        window.show_reading_check.click()
        self.assertFalse(window.advisor.reading_enabled, "隠しているのに計算している")
        self.assertIsNone(window.board_view.reading)
        self.assertIn("読み筋を隠しています", window.reading_panel.summary.text())
        self.assertFalse(keybindings.load_view(window.view_path)["show_reading"])
        window.show_reading_check.click()
        self.assertTrue(window.advisor.reading_enabled)

    def test_hiding_suggestions_hides_everything(self) -> None:
        engine = ScriptedEngine(_move(("O", 0, 0)), line=[_move(("O", 2, 0))])
        window = self._window(engine)
        engine.started.clear()
        self.addCleanup(keybindings.save_view, dict(keybindings.DEFAULT_VIEW), window.view_path)
        self._show(window, _practice("OOOOOI"))
        self.assertIsNotNone(window.board_view.recommendation)
        window.perform("toggle_hints")
        self.assertFalse(window.advisor.reading_enabled)
        self.assertIsNone(window.board_view.recommendation)
        self.assertIsNone(window.board_view.reading)
        self.assertTrue(window.rec_label.isHidden())
        self.assertTrue(all(b.isHidden() for b in window.candidate_buttons))
        for text in (window.reading_panel.summary.text(), window.candidate_scope.text()):
            self.assertIn("推奨を隠しています", text)
        window.perform("toggle_hints")
        self.assertIsNotNone(window.board_view.recommendation)
        self.assertNotIn("推奨を隠しています", window.reading_panel.summary.text() + window.candidate_scope.text())

    def test_everything_fits_in_the_main_window(self) -> None:
        # 候補がいちばん多い時(テンプレを全部出した1手目)に、下の文と消した役まで出ていても収まる
        window = PracticeWindow(seed=40, advisor=Advisor(engine_factory=ScriptedEngine))
        self.addCleanup(window.close)
        window.pad_timer.stop()
        self.assertGreaterEqual(len(window.candidate_buttons), 13)
        window.candidate_scope.setText("<br>".join(["難度の範囲"] * 5))
        window.clear_label.setText("BtoB ×1<br>T-Spin Double<br>3 REN")
        window.layout().activate()
        size = window.minimumSizeHint()
        self.assertTrue(size.width() <= 1280 and size.height() <= 720, size)

    def test_other_sources_explain_how_to_see_the_line(self) -> None:
        window = self._window(ScriptedEngine())
        self.assertEqual(window.advisor.active_id, AI_ID)
        window.advisor.active_id = "はちみつ砲"
        window._refresh_reading(True)
        self.assertIn("「優先」をAIに切り替える", window.reading_panel.summary.text())


if __name__ == "__main__":
    unittest.main()

"""状態追跡(tracker)のテスト。合成した認識結果の時系列で検証する。"""

from __future__ import annotations

import unittest

from uedock.games.puyo.engine.puyo_field import COLS, ROWS
from uedock.games.puyo.engine.tracker import (
    poppable_cells,
    NEXT_STABLE_FRAMES,
    OBSERVED_STABLE_FRAMES,
    PLACEMENT_FALLBACK_SECONDS,
    POPPABLE_MAX_WAIT_SECONDS,
    SETTLE_SECONDS,
    PlayerTracker,
    count_puyos,
    drop_top_eyeless,
    Snapshot,
    settle_cells,
)

E = "empty"
R, Y, G, P, B = "red", "yellow", "green", "purple", "blue"
GB = "garbage"
FPS = 30.0


def grid(rows_text: list[str]) -> list[list[str]]:
    """'R.YG#.' 形式の下からの行(足りない上側は空)を cells に変換する。"""
    m = {"R": R, "Y": Y, "G": G, "P": P, "B": B, "#": GB, ".": E}
    cells = [[E] * COLS for _ in range(ROWS)]
    for i, text in enumerate(rows_text):
        row = ROWS - 1 - i
        cells[row] = [m[c] for c in text]
    return cells


class Feeder:
    """同じ認識結果を指定フレーム数(または秒数)流し込むヘルパー。"""

    def __init__(self) -> None:
        self.tracker = PlayerTracker()
        self.t = 0.0
        self.events = []

    def feed(self, cells, next1, next2, pending=0, frames=1, seconds=None):
        n = frames if seconds is None else int(seconds * FPS) + 1
        for _ in range(n):
            self.t += 1 / FPS
            evs = self.tracker.update(Snapshot(self.t, cells, next1, next2, pending))
            self.events.extend(evs)
        return [e.kind for e in self.events]

    def kinds(self):
        return [e.kind for e in self.events]

    def begin(self, base, current, next1, next2):
        """盤面 base を取り込んだ直後(操作中)の状態にする(開始時の推定を経ずに途中の局面から始める)。"""
        tr = self.tracker
        tr.settled = [row[:] for row in base]
        tr._settled_count = count_puyos(base)
        tr.settling = False
        tr.current_pair, tr.next1, tr.next2 = current, next1, next2
        tr.turn = 1
        tr.last_take_in_reason = "stable"

    def falling(self, cells, pair, next1, next2, frames=1):
        """開始前の枠の入れ替わりでは spawn を出さないので、第1手が落ちてくるフレームを流して
        開始(spawn)させる。pair=(子, 軸) を3列目の 11〜10段目、次のフレームで 10〜9段目(落下)に置く。"""
        for top in (2, 3):
            c = [row[:] for row in cells]
            c[top][2], c[top + 1][2] = pair[0], pair[1]
            kinds = self.feed(c, next1, next2, frames=frames)
        return kinds


class HiddenRowUnannouncedChainTest(unittest.TestCase):
    def test_hidden_row_is_not_counted_as_loss(self) -> None:
        # 確定盤面の13段目(画面に見えない)に2個あると、観測では毎フレーム「2個減った」に見え、
        # 予告なしの消去の疑いで取り込み待ちに入り、思考の手を送らずに窒息した。13段目は比べない
        rows = ["....PP", "....GY", "PGGBGY", "PPBPYP", "YGGGYP", "YPBPBB", "YBBYBP", "GPYGGP", "PPYGYY", "GBYPPY", "GYGGYG",
                "GYBBGY", "BBYYGP"]
        base = grid(list(reversed(rows)))
        f = Feeder()
        f.begin(base, (G, G), (P, B), (B, Y))
        seen = [row[:] for row in base]
        seen[0] = [E] * COLS
        kinds = f.feed(seen, (P, B), (B, Y), frames=10)
        self.assertFalse(f.tracker.settling)
        self.assertNotIn("chain_start", kinds)


class SettleCellsTest(unittest.TestCase):
    def test_floating_removed(self) -> None:
        cells = grid(["RR....", "......", "..G...", "..G..."])  # 3列目の2個は浮いている
        settled = settle_cells(cells)
        self.assertEqual(settled[ROWS - 1][0], R)
        self.assertEqual(settled[ROWS - 3][2], E)

    def test_drop_top_eyeless_keeps_cells_below_eyed_puyo(self) -> None:
        cells = grid(["RG#...", "Y.Y...", "P.B...", "..G..."])
        # 1列目の最上部の紫・2列目のおじゃまの上には何も無い・3列目は目のある緑の下の青が目なし
        eyeless = frozenset({(ROWS - 3, 0), (ROWS - 2, 0), (ROWS - 3, 2)})
        out = drop_top_eyeless(cells, eyeless)
        self.assertEqual(out[ROWS - 3][0], E)  # 最上部の目なしは消す
        self.assertEqual(out[ROWS - 2][0], E)  # その下も目なしが続く限り消す
        self.assertEqual(out[ROWS - 1][0], R)
        self.assertEqual(out[ROWS - 3][2], B)  # 目のあるぷよの下(連鎖の文字の下など)は残す
        self.assertIs(drop_top_eyeless(cells, frozenset()), cells)


class ObservedCountTest(unittest.TestCase):
    """observed_count: 着地を素早く知るための、毎フレーム更新の観測個数。"""

    def test_updates_every_frame_including_before_take_in(self) -> None:
        f = Feeder()
        f.begin(grid(["RRGG.."]), (R, Y), (G, G), (P, R))
        f.feed(grid(["RRGG.."]), (G, G), (P, R), frames=1)
        self.assertEqual(f.tracker.observed_count, 4)
        # 着地した瞬間(まだ確定盤面には取り込まれていない)に +2 される
        f.feed(grid(["RRGGRY"]), (G, G), (P, R), frames=1)
        self.assertEqual(f.tracker.observed_count, 6)
        # 浮いている(落下中の)組ぷよは数えない
        falling = grid(["RRGG.."])
        falling[2][2], falling[3][2] = R, Y
        f.feed(falling, (G, G), (P, R), frames=1)
        self.assertEqual(f.tracker.observed_count, 4)


class TrackerFlowTest(unittest.TestCase):
    def test_spawn_then_turn_ready_after_settle(self) -> None:
        f = Feeder()
        # 開始: 盤面空、ネクスト安定
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        # 操作中の組ぷよが見える(浮いていて、落ちてくる) → 初回の current 推定
        cells = grid([])
        cells[1][2], cells[2][2] = P, P
        f.feed(cells, (R, Y), (G, G), frames=1)
        self.assertIsNone(f.tracker.current_pair)  # 1フレームでは確定しない(開始前の飾りの誤認防止)
        cells = grid([])
        cells[2][2], cells[3][2] = P, P
        f.feed(cells, (R, Y), (G, G), frames=1)
        self.assertEqual(f.tracker.current_pair, (P, P))
        self.assertIn("turn_ready", f.kinds())  # 第1手の手番がすぐ始まる
        self.assertIn("spawn", f.kinds())
        # 設置 → 枠が入れ替わる(spawn) → 盤面が安定し取り込まれる
        placed = grid(["..P...", "..P..."])
        f.feed(placed, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertFalse(f.tracker.settling)
        self.assertEqual(f.tracker.settled, placed)
        self.assertEqual(f.tracker.current_pair, (R, Y))

    def test_next_change_is_spawn_and_current_is_previous_next(self) -> None:
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        # 開始前の枠の入れ替わりだけでは spawn にしない
        self.assertNotIn("spawn", f.kinds())
        self.assertIn("next_prestart", f.kinds())
        self.assertIsNone(f.tracker.current_pair)
        # 第1手(旧ネクスト)が落ちてきたら開始。向きは枠どおり(子, 軸)
        f.falling(grid([]), (R, Y), (G, G), (P, R))
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1)
        self.assertIn("開始前の枠の第1手と一致", spawns[0].detail)
        self.assertEqual(f.tracker.current_pair, (R, Y))
        self.assertEqual(f.tracker.next1, (G, G))

    def test_clean_swap_is_a_spawn_on_the_first_read(self) -> None:
        # 手番1以降で、新しいネクストが以前のネクネクと
        # 同じ(筋の通った入れ替わり)なら、1回の読みで spawn にする(以前は2回の一致を待ち、約35ms遅れた)
        f = Feeder()
        f.begin(grid([]), (R, Y), (G, G), (P, R))
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.events.clear()
        f.feed(grid([]), (P, R), (B, B), frames=1)
        self.assertEqual(f.kinds().count("spawn"), 1, "1回の読みで spawn にしていない")
        self.assertEqual((f.tracker.current_pair, f.tracker.next1, f.tracker.next2), ((G, G), (P, R), (B, B)))
        # 以前のネクネクと合わない読み(ちらつき)は、従来どおり1回では受け入れない
        f.events.clear()
        f.feed(grid([]), (Y, Y), (B, B), frames=1)
        self.assertNotIn("spawn", f.kinds())

    # turn=29 の盤面(下から)。3列目は11段、2列目は12段まで埋まっている
    TOP_FIRE_BASE = [
        "RRGRRP", "YYGRGR", "GYPYPP", "GGPGPY", "YYPGRY", "YPYGPG", "GGRPY.", "GRPYP.", "RRYR..", "YPPY..", ".RPY..", ".G....",
    ]

    def test_hidden_puyo_is_placed_by_the_committed_move(self) -> None:
        # 3列目の12段(軸・紫)・13段(子・赤)に
        # 縦に置いた。見えるのは12段の紫だけで、13段のぷよは2列目の13段とも3列目の13段とも取れ、補えなかった。
        # 確定した手の置き場所を手がかりにして決める
        f = Feeder()
        base = grid(self.TOP_FIRE_BASE)
        f.begin(base, (R, P), (R, R), (Y, Y))
        observed = [row[:] for row in base]
        observed[1][2] = P
        self.assertEqual(f.tracker._restore_invisible(observed)[0][2], E, "手がかりが無いのに決めた")
        f.tracker.set_placement_hint((R, P), {(1, 2): P, (0, 2): R})
        restored = f.tracker._restore_invisible(observed)
        self.assertEqual((restored[0][2], restored[0][1]), (R, E))
        # 違う組ぷよの手がかりは使わない
        f.tracker.set_placement_hint((Y, Y), {(1, 2): Y, (0, 2): Y})
        self.assertEqual(f.tracker._restore_invisible(observed)[0][2], E)

    def test_top_fire_chain_is_reproduced_with_score(self) -> None:
        # 置いた直後の盤面(13段目を補ったもの)を引き金込みの盤面として覚え、消え始めたらそこから点数を再現する
        from uedock.games.puyo.engine.chain_sim import drop as _drop, simulate_chain

        f = Feeder()
        base = grid(self.TOP_FIRE_BASE)
        f.begin(base, (R, P), (R, R), (Y, Y))
        f.tracker.set_placement_hint((R, P), {(1, 2): P, (0, 2): R})
        placed = [row[:] for row in base]
        placed[1][2] = P
        f.feed(placed, (R, R), (Y, Y), frames=2)
        full = [row[:] for row in placed]
        full[0][2] = R
        want = simulate_chain(full)
        self.assertGreater(want.steps, 1)
        popped = [row[:] for row in full]
        for r, c in poppable_cells([[E] * COLS] + full[1:]):
            popped[r][c] = E
        popped[0] = [E] * COLS  # 13段目は画面に見えない
        f.feed(_drop(popped), (R, R), (Y, Y), frames=3)  # 消えた観測が3回続いたら連鎖とみなす
        starts = [e for e in f.events if e.kind == "chain_start"]
        self.assertEqual(len(starts), 1, f.kinds())
        self.assertIn(f"再現 {want.steps}連鎖 {want.score:,}点", starts[0].detail)

    def test_mid_scroll_same_pair_read_is_not_taken_on_the_first_read(self) -> None:
        # 本当の並びは 緑紫 → 紫紫 → 青赤。入れ替わりの途中でネクネクを前の紫紫のまま読み、
        # 1回の読みで受け入れると、ネクストとネクネクが同じに見えて、次にネクネクが青赤になったのを出現と取り違えた
        f = Feeder()
        f.begin(grid([]), (Y, Y), (G, P), (P, P))
        f.feed(grid([]), (G, P), (P, P), frames=NEXT_STABLE_FRAMES)
        f.events.clear()
        f.feed(grid([]), (P, P), (P, P), frames=1)  # 入れ替わりの途中(ネクネクは前のまま)
        f.feed(grid([]), (P, P), (B, R), frames=NEXT_STABLE_FRAMES + 2)
        self.assertEqual(f.kinds().count("spawn"), 1, f.kinds())
        self.assertEqual((f.tracker.current_pair, f.tracker.next1, f.tracker.next2), ((G, P), (P, P), (B, R)))

    def test_start_trusts_the_frame_when_the_spawn_color_is_misread(self) -> None:
        # 開始の直後は、出現した初手の軸ぷよの色を別の色に読むことがある
        # 入れ替わりの直後に空の盤面の出現位置へ現れたのは初手なので、
        # 色が合うのを待たず、枠から消えた組を初手にする。組ぷよは入れ替わりの受け入れ(2回の一致)より前に見えることもある
        f = Feeder()
        f.feed(grid([]), (Y, Y), (P, P), frames=NEXT_STABLE_FRAMES)
        cells = grid([])
        cells[1][2] = R  # 軸(本当は黄)を赤と読んだ。入れ替わりの最初の読みと同じフレームに現れた
        f.feed(cells, (P, P), (R, Y), frames=NEXT_STABLE_FRAMES + 1)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1, f.kinds())
        self.assertEqual(f.tracker.current_pair, (Y, Y))
        self.assertIn("出現位置の色の読みは", spawns[0].detail)
        # 入れ替わりより前から見えていた色(窒息の位置の×印を色と読んだものなど)は、従来どおり初手にしない
        f = Feeder()
        cells = grid([])
        cells[1][2] = R
        f.feed(cells, (Y, Y), (P, P), frames=NEXT_STABLE_FRAMES + 2)
        f.feed(cells, (P, P), (R, Y), frames=NEXT_STABLE_FRAMES + 1)
        self.assertNotIn("spawn", f.kinds())

    def test_confirmed_start_does_not_wait_for_movement(self) -> None:
        # 対戦の開始を確認済み(相手の初手を検出)なら、第1手と同じ色の2個が見えた最初のフレームで確定する
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)  # 開始: 第1手 (R, Y) は枠から消える
        f.tracker.start_confirmed = True
        cells = grid([])
        cells[1][2], cells[2][2] = R, Y  # 出現位置に座ったまま(まだ動いていない)
        f.feed(cells, (G, G), (P, R), frames=1)
        self.assertEqual(f.tracker.current_pair, (R, Y))
        self.assertIn("turn_ready", f.kinds())
        # 色が第1手と違えば(前の試合の残り・飾り)、確認済みでも従来どおり動くのを待つ
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.tracker.start_confirmed = True
        cells = grid([])
        cells[1][2], cells[2][2] = B, B
        f.feed(cells, (G, G), (P, R), frames=1)
        self.assertIsNone(f.tracker.current_pair)

    def test_start_detected_by_axis_puyo(self) -> None:
        # 盤面が空の試合開始で、3列目12段目に初手の軸ぷよ(枠の第1手の軸の色)が1個現れたら、その時点で開始とする
        # ただし入れ替わりを見ていない時は、枠の第1手が出現したのか
        # (同じフレームで出現と入れ替わり)、もう2手目なのか(リセットの後・検出の遅れ)を軸だけでは区別できないので、
        # 2個が見えるまで待つ。枠がまだ入れ替わっていなければネクネクは未読
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        cells = grid([])
        cells[1][2] = Y  # (子, 軸) = (赤, 黄) の軸が12段目に出た(子は13段目で見えない)
        f.feed(cells, (R, Y), (G, G), frames=2)
        self.assertNotIn("spawn", f.kinds())
        cells = grid([])
        cells[1][2], cells[2][2] = R, Y  # 子が12段目に下りて2個とも見えた
        f.feed(cells, (R, Y), (G, G), frames=2)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1)
        self.assertIn("軸ぷよ", spawns[0].detail)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((R, Y), (G, G), None))
        self.assertIn("turn_ready", f.kinds())
        # 枠が入れ替わったらネクネクを補う(spawn は増えない)
        f.feed(cells, (G, G), (P, P), frames=NEXT_STABLE_FRAMES)
        self.assertEqual(tr.next2, (P, P))
        self.assertEqual(f.kinds().count("spawn"), 1)

    def test_start_by_axis_after_frame_swap(self) -> None:
        # 直前の入れ替わりが開始だった(第1手は枠から消えた組、枠は第2・3手)
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)  # 開始の入れ替わり
        cells = grid([])
        cells[1][2] = Y
        f.feed(cells, (G, G), (P, R), frames=2)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((R, Y), (G, G), (P, R)))

    def test_start_trusts_frame_first_over_misread_spawn(self) -> None:
        # 初手 (紫, 黄) の出現の瞬間を黄黄と読み、相手の初手も黄黄だった。直前の入れ替わりで枠から消えた組と
        # 1色でも同じなら枠の読みを信じる(先読みと合わず初手が約0.95秒遅れ、黄黄で考えた手を置いた)
        f = Feeder()
        f.feed(grid([]), (P, Y), (R, R), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (R, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # 開始の入れ替わり(第1手は紫黄)
        f.tracker.start_hint = ((Y, Y), (R, R), (Y, Y))  # 相手の初手の読み違い
        cells = grid([])
        cells[1][2], cells[2][2] = Y, Y  # 子も黄と読んだ
        f.feed(cells, (R, R), (Y, Y), frames=2)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1)
        self.assertIn("枠から消えた組", spawns[0].detail)
        self.assertEqual((f.tracker.current_pair, f.tracker.next1, f.tracker.next2), ((P, Y), (R, R), (Y, Y)))
        # 2個が見えて決める側(相手)も、枠から消えた組と1色同じなら枠の読みにする
        f = Feeder()
        f.feed(grid([]), (B, Y), (R, R), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (R, R), (Y, Y), frames=NEXT_STABLE_FRAMES)
        tr = f.tracker
        tr.start_confirmed = True
        tr._detect_start_by_axis = lambda *a: False  # type: ignore[method-assign]  # 2個で決める側だけを試す
        f.feed(cells, (R, R), (Y, Y), frames=1)
        cand = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(tr.current_pair, (B, Y))
        self.assertIn("出現の読みは", cand[0].detail)

    def _late_start(self, old: tuple, new: tuple, seen: tuple) -> Feeder:
        """枠が old から new へ入れ替わり、1秒近くたってから、落ちてくる2個を seen と読んだ時。old・new は (ネクスト, ネクネク)。"""
        f = Feeder()
        f.feed(grid([]), *old, frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), *new, frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), *new, seconds=0.9)
        f.tracker.start_confirmed = True
        for top in (5, 7):
            cells = grid([])
            cells[top][0], cells[top + 1][0] = seen
            self.assertIsNone(f.tracker.current_pair)  # 入れ替わりから時間が経っていれば、動くのを待つ
            f.feed(cells, *new, frames=1)
        return f

    def test_late_start_trusts_the_frame_after_a_real_shift(self) -> None:
        # 3列目の上に出た所を見逃し、気づくのが遅れて、初手 (紫, 赤) を紫紫と読んだ。枠が1つずれたのを見ているので、
        # 時間が経っていても枠から消えた組を初手にする
        f = self._late_start(((P, R), (P, Y)), ((P, Y), (Y, R)), (P, P))
        self.assertEqual((f.tracker.current_pair, f.tracker.next1, f.tracker.next2), ((P, R), (P, Y), (Y, R)))
        self.assertIn("出現の読みは", [e for e in f.events if e.kind == "spawn"][0].detail)
        # 第1手と第2手が同じ組ぷよで、ネクネクだけが変わった入れ替わりも同じ
        f = self._late_start(((P, R), (P, R)), ((P, R), (Y, R)), (P, P))
        self.assertEqual(f.tracker.current_pair, (P, R))

    def test_late_start_uses_the_visible_pair_without_a_shift(self) -> None:
        # 枠が1つずれていない(前の試合の残りからの入れ替わりかもしれない)なら、時間が経った後は見えた2個にする
        f = self._late_start(((P, R), (G, G)), ((P, Y), (Y, R)), (P, P))
        self.assertEqual(f.tracker.current_pair, (P, P))
        # 1つずれていても、色が1つも合わなければ見えた2個にする
        f = self._late_start(((P, R), (P, Y)), ((P, Y), (Y, R)), (G, G))
        self.assertEqual(f.tracker.current_pair, (G, G))

    def test_start_after_reset_uses_visible_pair(self) -> None:
        # 開始の入れ替わりの直後に新しい試合のリセットが入り、作り直した追跡は入れ替わり後の枠
        # (第2・3手)しか見ていない。軸の色が枠の第1手(実は2手目)の軸と同じでも、見えた2個が違えば見えた2個を初手にする
        f = Feeder()
        f.feed(grid([]), (P, B), (Y, P), frames=NEXT_STABLE_FRAMES)  # 第1手 (青, 紫) は既に枠から消えている
        cells = grid([])
        cells[1][2] = P
        f.feed(cells, (P, B), (Y, P), frames=2)
        self.assertNotIn("spawn", f.kinds())  # 軸だけでは決めない(以前は枠の第1手 (紫, 青) で開始した)
        cells = grid([])
        cells[1][2], cells[2][2] = B, P
        f.feed(cells, (P, B), (Y, P), frames=2)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1)
        self.assertIn("見えた2個", spawns[0].detail)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((B, P), (P, B), (Y, P)))

    def test_start_detected_late_after_swap_uses_visible_pair(self) -> None:
        # 入れ替わりから0.51秒後に検出し(窓は0.5秒)、見えている一番上(子の紫)を軸として
        # 枠の第1手(実は2手目)の紫紫で開始した。初手 (紫, 赤) を置いた後、2手目の紫紫が出ても枠が変わらず自由落下した
        f = Feeder()
        f.feed(grid([]), (P, R), (P, P), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (P, P), (B, R), frames=NEXT_STABLE_FRAMES)  # 開始の入れ替わり(第1手は紫赤)
        f.feed(grid([]), (P, P), (B, R), seconds=0.6)
        cells = grid([])
        cells[1][2], cells[2][2] = P, R
        f.feed(cells, (P, P), (B, R), frames=2)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((P, R), (P, P), (B, R)))
        # 相手の初手が分かっていれば、子が見えていても2個で照合して相手の初手で開始する
        f = Feeder()
        f.feed(grid([]), (P, P), (B, R), frames=NEXT_STABLE_FRAMES)
        f.tracker.start_hint = ((P, R), (P, P), (B, R))
        f.feed(cells, (P, P), (B, R), frames=2)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertIn("相手の初手と同じ", spawns[0].detail)
        self.assertEqual(f.tracker.current_pair, (P, R))

    def _fake_falling_pair(self, f: Feeder, eyeless: bool) -> None:
        """開始前の暗い画面で、盤面の背景の絵が5列目を落ちる黄黄に見えたフレームを流す。"""
        for top in (5, 6, 7):
            cells = grid([])
            cells[top][4] = cells[top + 1][4] = Y
            marks = frozenset({(top, 4), (top + 1, 4)}) if eyeless else frozenset()
            for _ in range(2):
                f.t += 1 / FPS
                f.events.extend(f.tracker.update(Snapshot(f.t, cells, (R, Y), (G, G), 0, eyeless_cells=marks)))

    def test_eyeless_falling_colors_are_not_the_first_pair(self) -> None:
        # 目の無い色(背景の絵)が落ちて見えても初手にしない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        self._fake_falling_pair(f, eyeless=True)
        self.assertNotIn("spawn", f.kinds())
        self.assertIsNone(f.tracker.current_pair)

    def test_fake_first_pair_is_cancelled_by_the_start_swap(self) -> None:
        # 開始前の画面で初手を誤検出しても、ずっと後に来た開始の枠の入れ替わりで取り消し、
        # 本当の初手を検出し直す(取り消さないと手番0を使い切り、本当の初手が自由落下した)
        from uedock.games.puyo.engine.tracker import FAKE_INITIAL_GAP_SECONDS

        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        self._fake_falling_pair(f, eyeless=False)
        self.assertEqual(f.kinds().count("spawn"), 1)  # 誤検出(目のある色が落ちて見えた)
        f.feed(grid([]), (R, Y), (G, G), seconds=FAKE_INITIAL_GAP_SECONDS + 0.5)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)  # 本当の開始の入れ替わり
        self.assertIn("initial_reset", f.kinds())
        tr = f.tracker
        self.assertIsNone(tr.current_pair)
        cells = grid([])
        cells[1][2] = Y  # 本当の初手(赤, 黄)の軸が出た
        f.feed(cells, (G, G), (P, R), frames=2)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual((tr.turn, tr.current_pair, tr.next1, tr.next2), (0, (R, Y), (G, G), (P, R)))

    def test_real_start_is_not_cancelled(self) -> None:
        # 本当の開始(入れ替わりの直後に初手を検出)は取り消さない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        cells = grid([])
        cells[1][2] = Y
        f.feed(cells, (G, G), (P, R), frames=2)
        self.assertNotIn("initial_reset", f.kinds())
        self.assertEqual(f.tracker.current_pair, (R, Y))

    def test_start_not_detected_from_eyeless_mark(self) -> None:
        # 窒息の位置の×印・演出(色だが目が無い)は軸ぷよとみなさない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        cells = grid([])
        cells[1][2] = Y
        for _ in range(4):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, cells, (R, Y), (G, G), 0, eyeless_cells=frozenset({(1, 2)}))))
        self.assertNotIn("spawn", f.kinds())
        self.assertIsNone(f.tracker.current_pair)

    def test_start_uses_enemy_first_pair_hint(self) -> None:
        # 相手の初手(両者のツモは同じ)を候補にする: 枠の読みと違っても、軸の色が合えば相手の初手で開始する
        f = Feeder()
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.tracker.start_hint = ((R, Y), (G, G), (P, R))
        cells = grid([])
        cells[1][2] = Y
        f.feed(cells, (G, G), (P, R), frames=2)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((R, Y), (G, G), (P, R)))

    def test_aa_aa_start_is_turn_zero(self) -> None:
        # 開始で第1手と第2手が同じ組ぷよ(AA-AA)だと、開始の入れ替わりでネクスト枠は変わらずネクネクだけが変わる。
        # 手番を進めず開始前の入れ替わりとし、軸ぷよの出現で初手(turn 0)を始める
        f = Feeder()
        f.feed(grid([]), (G, G), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, Y), frames=NEXT_STABLE_FRAMES)  # 開始: 第1手 (緑緑) が出て、枠は (緑緑, 紫黄)
        self.assertNotIn("spawn", f.kinds())
        cells = grid([])
        cells[1][2] = G
        f.feed(cells, (G, G), (P, Y), frames=2)
        spawns = [e for e in f.events if e.kind == "spawn"]
        self.assertEqual(len(spawns), 1)
        self.assertIn("turn=0", spawns[0].detail)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((G, G), (G, G), (P, Y)))

    def test_start_ignores_color_seen_before_swap(self) -> None:
        # 入れ替わりより前から3列目12段目に見えている色(窒息の位置の×印を色ぷよと読んだもの)は軸ぷよとみなさない
        f = Feeder()
        mark = grid([])
        mark[1][2] = R
        f.feed(mark, (Y, Y), (R, R), frames=NEXT_STABLE_FRAMES + 2)  # 開始前から赤い印が見えている
        f.feed(mark, (R, R), (G, Y), frames=NEXT_STABLE_FRAMES + 2)  # 開始の入れ替わり(第1手は黄黄)
        self.assertNotIn("spawn", f.kinds())
        self.assertIsNone(f.tracker.current_pair)
        # 黄黄の軸が現れたら黄黄で開始する
        cells = grid([])
        cells[1][2] = Y
        f.feed(cells, (R, R), (G, Y), frames=2)
        tr = f.tracker
        self.assertEqual((tr.current_pair, tr.next1, tr.next2), ((Y, Y), (R, R), (G, Y)))

    def test_same_pair_twice_in_a_row_is_still_a_spawn(self) -> None:
        f = Feeder()
        # 試合中(手番あり): ネクスト=ネクネク=(黄,黄)。設置後もネクスト枠は(黄,黄)のままでネクネクだけ変わる
        f.begin(grid(["R....."]), (B, B), (Y, Y), (Y, Y))
        f.tracker.turn = 3
        f.feed(grid(["R....."]), (Y, Y), (Y, Y), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (Y, Y), (R, G), frames=NEXT_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("spawn"), 1)
        self.assertEqual(f.tracker.current_pair, (Y, Y))
        self.assertEqual(f.tracker.next1, (Y, Y))
        self.assertEqual(f.tracker.next2, (R, G))
        # 次の設置ではネクストが(赤,緑)に変わる通常の spawn
        f.feed(grid([]), (R, G), (P, P), frames=NEXT_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (Y, Y))

    def test_next_flicker_is_ignored(self) -> None:
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        # 1〜2フレームだけ別の色に見える(枠の色の混入)
        f.feed(grid([]), (R, R), (G, G), frames=NEXT_STABLE_FRAMES - 1)
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        self.assertNotIn("spawn", f.kinds())

    def test_moving_pair_during_play_does_not_change_settled(self) -> None:
        f = Feeder()
        base = grid(["RRGG..", "YY...."])
        f.feed(base, (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)  # spawn → 取り込み
        self.assertEqual(f.tracker.settled, base)
        self.assertFalse(f.tracker.settling)
        # 操作中: 組ぷよが柱の上に乗って「下に空きが無い」ように見える
        moving = grid(["RRGG..", "YYY...", "..Y..."])
        f.feed(moving, (G, G), (P, R), seconds=1.0)
        self.assertEqual(f.tracker.settled, base)
        self.assertNotIn("chain_start", f.kinds())

    def test_chain_detected_and_turn_ready_after_chain(self) -> None:
        f = Feeder()
        base = grid(["RRRGGG", "GGG..."])
        f.begin(base, (R, Y), (G, G), (P, R))
        # 次の設置 → spawn → 消去アニメで盤面が減る → 落下 → 安定
        f.feed(grid(["RRRGGG", "GGGR..", "...R.."]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("spawn"), 1)
        f.feed(grid(["...GGG", "GGG..."]), (P, R), (Y, Y), seconds=0.25)  # 1段目の消去(連鎖の1段は0.2s超)
        self.assertTrue(f.tracker.chain_active)
        f.feed(grid(["GGGGGG"]), (P, R), (Y, Y), seconds=0.25)  # 2段目
        f.feed(grid([]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        kinds = f.kinds()
        self.assertIn("chain_end", kinds)
        self.assertEqual(f.tracker.chain_steps, 2)
        self.assertEqual(kinds.count("turn_ready"), 1)  # begin() は取り込みを経ないので連鎖後の1回だけ
        self.assertFalse(f.tracker.chain_active)

    def test_next_turn_after_chain_is_taken_in_without_waiting(self) -> None:
        # 自分の連鎖が終わった後、次の組ぷよが出ても盤面は連鎖の終わりと同じなのに、
        # 安定待ち(0.34秒)をしてから取り込んでいた。連鎖の終わりの盤面を次の手番の予想盤面にして即取り込む
        f = Feeder()
        base = grid(["RRRGGG", "GGG..."])
        f.begin(base, (R, Y), (G, G), (P, R))
        f.feed(grid(["RRRGGG", "GGGR..", "...R.."]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # 設置 → spawn
        f.feed(grid(["...GGG", "GGG..."]), (P, R), (Y, Y), seconds=0.25)
        f.feed(grid(["GGGGGG"]), (P, R), (Y, Y), seconds=0.25)
        f.feed(grid(["B....."]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)  # 連鎖の終わり(1個残る)
        self.assertIn("chain_end", f.kinds())
        n_ready = f.kinds().count("turn_ready")
        # 次の組ぷよ(P,R)が出る(枠が入れ替わる)。盤面は連鎖の終わりのまま
        f.feed(grid(["B....."]), (Y, Y), (G, R), frames=NEXT_STABLE_FRAMES + 2)
        self.assertEqual(f.kinds().count("turn_ready"), n_ready + 1)
        self.assertIn("(expected)", [e.detail for e in f.events if e.kind == "turn_ready"][-1])

    def test_simple_placement_is_taken_in_without_waiting(self) -> None:
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)  # 開始時の盤面を取り込む
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        # 設置(+2個、連鎖なし、予告なし) → 観測が2フレーム一致した時点で turn_ready
        f.feed(grid(["RRGGRY"]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("(simple)", f.events[-1].detail)

    def test_placement_with_landed_garbage_is_taken_in_without_waiting(self) -> None:
        # おじゃまの後の手番は出現から取り込みまで中央0.37秒(安定待ち)で、組ぷよが自由落下した。
        # ゲームはおじゃまが降り終わってから次の組ぷよを出すので、浮いているのが操作中の組ぷよだけなら即取り込む
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        landed = grid(["RRGGRY", "######"])  # 設置の2個 + 降り終わったおじゃま1段
        moving = [row[:] for row in landed]
        moving[1][2], moving[2][2] = G, G  # 出現した組ぷよ(浮いている)
        f.feed(moving, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("(garbage)", f.events[-1].detail)
        self.assertEqual(f.tracker.settled, landed)

    def test_garbage_landing_rechecked_every_frame(self) -> None:
        # 盤面の読みが変わった瞬間に浮いているもの(演出・落下中のおじゃま)が見えていると、
        # その後に消えても読みが変わらないので安定待ちの0.3秒を待ち、高い積みで組ぷよが自由落下した。毎フレーム見直す
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        landed = grid(["RRGGRY", "######"])
        with_effect = [row[:] for row in landed]
        with_effect[3][0] = GB  # 宙に浮いたおじゃま(演出・落下中)
        f.feed(with_effect, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 1)  # 浮いているおじゃまがある間は取り込まない
        t0 = f.t
        f.feed(landed, (P, R), (Y, Y), frames=3)  # 浮いていたものが消えた(確定盤面の読みは同じ)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("(garbage)", [e for e in f.events if e.kind == "turn_ready"][-1].detail)
        self.assertLess(f.t - t0, SETTLE_SECONDS)

    def test_falling_garbage_is_not_taken_in(self) -> None:
        # おじゃまがまだ落ちている(浮いている)間は即取り込みしない
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), pending=1, seconds=SETTLE_SECONDS + 0.1)  # 予告が見えている
        falling = grid(["RRGGRY", "......", "######"])
        f.feed(falling, (P, R), (Y, Y), pending=1, frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 1)

    def test_spawned_pair_on_tall_third_column_is_not_taken_in(self) -> None:
        # 3列目が11段目まで積まれていると、スポーン直後の組ぷよ(12・13段目の
        # 3列目)が積みに接触して浮いていないように見え、+2個の簡易取り込みで12段目3列目に
        # 混入した。ルール上そのマスが埋まると負けなので、確定盤面では常に空として扱う
        f = Feeder()
        col3 = ["..R...", "..G...", "..R...", "..G...", "..R...", "..G...", "..R...", "..G...", "..R...", "..G...", "..R..."]
        base = grid(col3)  # 3列目が11段目まで
        f.feed(base, (P, P), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (Y, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        # 前の組ぷよ(P,P)を4列目に縦置き(+2個)。同時に新しい組ぷよ(Y,Y)が3列目の12・13段目に出現し、
        # 12段目の1個が積みの真上に接触して見える
        observed = grid(["..RP..", "..GP.."] + col3[2:] + ["..Y..."])
        f.feed(observed, (G, G), (R, R), frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("(simple)", f.events[-1].detail)
        self.assertEqual(f.tracker.settled[1][2], E)  # 12段目3列目は空のまま
        self.assertEqual(f.tracker.settled[0][2], E)
        self.assertEqual(f.tracker.settled[ROWS - 1][3], P)  # 設置した2個は取り込まれている
        self.assertEqual(f.tracker.settled[ROWS - 2][3], P)

    def test_placement_that_pops_waits_for_chain(self) -> None:
        f = Feeder()
        base = grid(["RRR..."])
        f.feed(base, (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        # 赤4個がそろう設置 → 消える前の盤面では取り込まない
        f.feed(grid(["RRRR..", "...Y.."]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + OBSERVED_STABLE_FRAMES)
        self.assertEqual(f.kinds().count("turn_ready"), 1)
        f.feed(grid(["...Y.."]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("chain_end", f.kinds())

    def test_expected_board_is_taken_in_immediately(self) -> None:
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        expected = grid(["RRGG..", "RY...."])
        f.tracker.set_expected(expected)
        # 設置後に連鎖が起きる盤面でも、期待通りなら1フレームで取り込む
        f.feed(expected, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertIn("(expected)", f.events[-1].detail)
        self.assertEqual(f.tracker.settled, expected)

    def test_garbage_rise_event(self) -> None:
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(grid([]), (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["RRGGRY", "######"]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1 + NEXT_STABLE_FRAMES / FPS)
        self.assertIn("garbage_rise", f.kinds())

    def test_spawned_pair_touching_stack_is_stripped(self) -> None:
        from uedock.games.puyo.engine.tracker import strip_moving_pair

        prev = grid(["RRGG..", "RR....", "YY...."])
        # 設置した黄2個(4列目)に加え、3列目に高く積まれた上でスポーンした組ぷよ(緑・紫)が接触して見える
        observed = grid(["RRGG..", "RR.Y..", "YYGY..", "..P..."])
        stripped = strip_moving_pair(observed, prev, (P, G))
        self.assertEqual(stripped, grid(["RRGG..", "RR.Y..", "YY.Y.."]))
        # 増分が大きすぎる(起動直後など)場合は触らない
        many = grid(["RRGG..", "RRYY..", "YYGGPP"])
        self.assertEqual(strip_moving_pair(many, grid([]), (P, G)), many)

    def test_waits_while_poppable_group_remains(self) -> None:
        # 連鎖の段間: 消えて落下した後の盤面に次に消える4連結が残っていれば取り込まない
        f = Feeder()
        base = grid(["RRRGGG", ".GG..."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["RRRGGG", "RGG...", "Y....."]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # 赤4個
        mid = grid(["YGGGGG"])  # 赤が消えて落下した直後(緑5連結が次に消える)
        f.feed(mid, (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.2)
        self.assertEqual(f.kinds().count("turn_ready"), 1)
        f.feed(grid(["Y....."]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("turn_ready"), 2)

    def test_persistent_fake_poppable_group_does_not_block_forever(self) -> None:
        # 誤認識で「消えるはずの4連結」が見え続ける(全消し後の「ぜんけし」表示等)と、
        # spawn のたびに待ち時間がリセットされて永遠に取り込めなかった。
        # 4連結が見え続けている時間は spawn をまたいで数え、上限を超えたら取り込む。
        # 入れ替わりの1回の読みでの受け入れを使うと3回目の spawn が上限の時刻と同じフレームに来て、取り込みが
        # その spawn の後に回る(この試験の作りの偶然)ので、ここでは従来どおり2回の一致で受け入れる
        from unittest import mock

        from uedock.games.puyo.engine import tracker as tracker_module

        patcher = mock.patch.object(tracker_module, "NEXT_EARLY_SWAP", False)
        patcher.start()
        self.addCleanup(patcher.stop)
        f = Feeder()
        base = grid(["RRGG.."])
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        # 偽の4連結(YYYY)が見える盤面で、手番が1秒ごとに進む
        fake = grid(["YYYY..", "RRGG.."])
        f.feed(fake, (G, G), (P, R), seconds=1.0)  # spawn 1
        f.feed(fake, (P, R), (Y, Y), seconds=1.0)  # spawn 2
        f.feed(fake, (Y, Y), (R, R), seconds=1.0)  # spawn 3
        # 4連結が見え始めてから POPPABLE_MAX_WAIT_SECONDS 経過した時点で取り込まれる
        ready = [e.t for e in f.events if e.kind == "turn_ready"]
        self.assertEqual(len(ready), 1)
        self.assertLess(ready[0], 0.5 + POPPABLE_MAX_WAIT_SECONDS + 0.2)

    def test_all_clear_flag(self) -> None:
        # 連鎖で盤面が空になったら全消しボーナス持ち。次の連鎖で消費される
        f = Feeder()
        f.feed(grid([]), (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY.."]), (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY..", "..YY.."]), (G, P), (R, R), frames=3)
        f.feed(grid([]), (G, P), (R, R), seconds=SETTLE_SECONDS + 0.1)
        self.assertIn("all_clear", f.kinds())
        self.assertTrue(f.tracker.all_clear)
        f.feed(grid(["GRRR.."]), (R, R), (G, G), seconds=SETTLE_SECONDS + 0.1)
        self.assertTrue(f.tracker.all_clear)  # 設置しただけでは消えない
        f.feed(grid(["GRRRRG"]), (G, G), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["G....G"]), (Y, Y), (R, R), seconds=SETTLE_SECONDS + 0.1)  # 設置(spawn)→消去
        self.assertFalse(f.tracker.all_clear)  # 連鎖で消費

    def test_chain_bonus_kept_while_chain_runs(self) -> None:
        # 全消しボーナス持ちの連鎖: chain_start で all_clear は落ちるが、その連鎖に+30個が乗ることは
        # chain_bonus で保持し、chain_end で消える。発火直前の盤面も残す
        f = Feeder()
        f.feed(grid([]), (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY.."]), (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY..", "..YY.."]), (G, P), (R, R), frames=3)
        f.feed(grid([]), (G, P), (R, R), seconds=SETTLE_SECONDS + 0.1)
        self.assertTrue(f.tracker.all_clear)
        self.assertFalse(f.tracker.chain_bonus)
        before = grid(["GRRR.."])
        f.feed(before, (R, R), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["GRRRRG"]), (G, G), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["G....G"]), (Y, Y), (R, R), seconds=0.25)  # 消去中
        self.assertTrue(f.tracker.chain_active)
        self.assertFalse(f.tracker.all_clear)
        self.assertTrue(f.tracker.chain_bonus)
        self.assertIsNotNone(f.tracker.chain_before)
        self.assertGreaterEqual(count_puyos(f.tracker.chain_before), count_puyos(before))  # 消える前の確定盤面
        self.assertIn("(全消しボーナス付き)", [e.detail for e in f.events if e.kind == "chain_start"][-1])
        f.feed(grid(["G....G"]), (Y, Y), (R, R), seconds=SETTLE_SECONDS + 0.1)
        self.assertIn("chain_end", f.kinds())
        self.assertFalse(f.tracker.chain_bonus)
        self.assertEqual(f.tracker.last_take_in_reason, "stable")

    def test_observed_cells_eyed_drops_eyeless_color(self) -> None:
        # 着地予測の点・攻撃が当たる演出(白い目の無い色)を空にした観測盤面も残す
        f = Feeder()
        cells = grid(["RY...."])
        cells[ROWS - 2][0] = P  # 赤の上に、目の無い紫(演出)が積まれているように見えた
        f.t += 1 / FPS
        f.tracker.update(Snapshot(f.t, cells, (R, Y), (G, G), 0, eyeless_cells=frozenset({(ROWS - 2, 0)})))
        # 列の最上部に乗った目なしは観測盤面からも除く
        self.assertEqual(count_puyos(f.tracker.observed_cells), 2)
        self.assertEqual(f.tracker.observed_cells_eyed, grid(["RY...."]))
        f.t += 1 / FPS
        f.tracker.update(Snapshot(f.t, grid(["RY...."]), (R, Y), (G, G), 0))
        self.assertIs(f.tracker.observed_cells_eyed, f.tracker.observed_cells)  # 目の無い色が無ければ同じ盤面

    def test_effect_on_top_of_stack_is_not_taken_in(self) -> None:
        # 攻撃の光(白い目の無い色)が積みの最上部に重なると浮いていないと判定され、偽の色ぷよとして確定盤面に入った
        # 最上部の目なしは盤面に入れない
        f = Feeder()
        stack = ["Y.....", "G.....", "Y.....", "G.....", "Y.....", "G.....", "Y.....", "G.....", "Y.....", "G....."]
        f.begin(grid(stack), (B, P), (G, G), (Y, Y))
        placed = grid([s[:4] + "BP" if i == 0 else s for i, s in enumerate(stack)])
        observed = [row[:] for row in placed]
        observed[ROWS - 11][0] = R  # 11段目1列目に光(目なし)
        eyeless = frozenset({(ROWS - 11, 0)})
        for _ in range(NEXT_STABLE_FRAMES + int((SETTLE_SECONDS + 0.1) * FPS)):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, observed, (Y, Y), (P, P), 0, eyeless_cells=eyeless)))
        self.assertIn("turn_ready", f.kinds())
        self.assertEqual(f.tracker.settled, placed)  # 光の赤は入らない
        self.assertEqual(f.tracker.last_take_in_reason, "simple")  # +2個の単純な設置として即取り込める

    def test_eyeless_top_kept_during_chain(self) -> None:
        # 連鎖中は消える途中のぷよ(泡で目が無い)を先に消さない
        f = Feeder()
        f.begin(grid(["YG....", "YG....", "GY...."]), (B, P), (G, G), (Y, Y))
        f.tracker.chain_active = True
        cells = grid(["YG....", "YG....", "GY...."])
        f.t += 1 / FPS
        f.tracker.update(Snapshot(f.t, cells, (G, G), (Y, Y), 0, eyeless_cells=frozenset({(ROWS - 3, 0)})))
        self.assertEqual(f.tracker.observed_count, 6)

    def test_covered_frame_is_ignored(self) -> None:
        # 全消し直後のキャラクターのカットインが盤面を覆い、顔や服が色ぷよとして読まれた。
        # 確定盤面に入りうる位置に「目の無い色セル」が多いフレームは盤面更新に使わない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["RY...."]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)  # GG は 13段目に?(+0)…ここでは spawn だけ
        fake = grid(["RYRYRY", "YRYRYR", "GGGGGG", "RRRRRR"])  # カットインが色ぷよとして読まれた盤面
        eyeless = frozenset((r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS))
        for _ in range(int(2.5 * FPS)):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, fake, (P, R), (Y, Y), 0, eyeless_cells=eyeless)))
        self.assertTrue(f.tracker.last_unknown)
        self.assertEqual(count_puyos(f.tracker.settled), 2)  # 偽の盤面は取り込まれない
        self.assertNotIn("chain_start", f.kinds())
        # カットイン中に読めたネクスト(偽の色)も採用しない
        f.t += 1 / FPS
        f.tracker.update(Snapshot(f.t, fake, ("green", "green"), ("green", "green"), 0, eyeless_cells=eyeless))
        self.assertEqual(f.tracker.next1, (P, R))

    def test_all_clear_inferred_from_cutin(self) -> None:
        # 全消しの瞬間はカットインで盤面が覆われ「0個」を見逃す。
        # 小さい盤面からカットインが0.5秒以上続いたら全消しとみなす
        f = Feeder()
        f.feed(grid([]), (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY.."]), (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)
        fake = grid(["RYRYRY", "YRYRYR", "GGGGGG", "RRRRRR"])
        eyeless = frozenset((r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS))
        for _ in range(int(0.7 * FPS)):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, fake, (G, P), (R, R), 0, eyeless_cells=eyeless)))
        self.assertFalse(f.tracker.all_clear)  # カットイン中はまだ確定しない
        f.feed(grid([]), (G, P), (R, R), frames=1)  # カットインが終わって盤面が空
        self.assertIn("all_clear", f.kinds())
        self.assertTrue(f.tracker.all_clear)

    def test_cutin_at_game_start_is_not_all_clear(self) -> None:
        # 試合開始の演出(空の盤面からのカットイン)を全消しと誤判定しない
        f = Feeder()
        fake = grid(["RYRYRY", "YRYRYR", "GGGGGG", "RRRRRR"])
        eyeless = frozenset((r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS))
        for _ in range(int(1.0 * FPS)):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, fake, (G, P), (R, R), 0, eyeless_cells=eyeless)))
        f.feed(grid([]), (G, P), (R, R), frames=3)
        self.assertFalse(f.tracker.all_clear)
        self.assertNotIn("all_clear", f.kinds())

    def test_cutin_on_big_board_is_not_all_clear(self) -> None:
        f = Feeder()
        base = grid(["RRGGPP", "GGPPRR", "PPRRGG"])
        f.feed(base, (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)
        fake = grid(["RYRYRY", "YRYRYR", "GGGGGG", "RRRRRR"])
        eyeless = frozenset((r, c) for r in range(ROWS - 4, ROWS) for c in range(COLS))
        for _ in range(int(0.7 * FPS)):
            f.t += 1 / FPS
            f.events.extend(f.tracker.update(Snapshot(f.t, fake, (G, P), (R, R), 0, eyeless_cells=eyeless)))
        f.feed(grid([]), (G, P), (R, R), frames=3)
        self.assertFalse(f.tracker.all_clear)  # 18個の盤面からのカットインは全消しではない(大連鎖の演出等)

    def test_all_clear_survives_spawn_before_chain_end(self) -> None:
        # 連鎖で盤面が空になった直後に次の spawn が来ても全消しボーナスを記録する
        f = Feeder()
        f.feed(grid([]), (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY.."]), (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY..", "..YY.."]), (G, P), (R, R), frames=3)
        f.feed(grid([]), (G, P), (R, R), frames=3)  # 消えた直後(まだ chain_end 前)
        f.feed(grid([]), (R, R), (G, G), seconds=SETTLE_SECONDS + 0.1)  # 次の spawn
        self.assertTrue(f.tracker.all_clear)

    def test_all_clear_banner_does_not_block_board_update(self) -> None:
        # 全消し後に盤面上部へ重なる「全消し」バナーは黄・おじゃま・不明として読まれる。浮いているので確定盤面には影響させず、下の設置は取り込む
        f = Feeder()
        f.feed(grid([]), (Y, Y), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid(["..YY.."]), (Y, Y), (G, P), seconds=SETTLE_SECONDS + 0.1)  # turn 1
        banner = [[E] * COLS for _ in range(ROWS)]
        for row, text in ((1, "....G."), (2, ".YYYG."), (3, ".??#Y."), (4, "..??..")):
            banner[row] = [{"G": G, "Y": Y, "#": "garbage", "?": "unknown", ".": E}[c] for c in text]
        banner[ROWS - 1] = [E, E, Y, Y, E, E]
        banner[ROWS - 2] = [E, E, G, P, E, E]
        f.feed(banner, (G, P), (R, R), seconds=SETTLE_SECONDS + 0.1)  # turn 2: GP を横に乗せた
        self.assertEqual(f.kinds().count("turn_ready"), 2)
        self.assertEqual(count_puyos(f.tracker.settled), 4)  # バナーは取り込まれない

    def test_placement_detected_from_board_while_next_is_unknown(self) -> None:
        # 演出でネクストが読めない間に設置しても手番が進むこと
        U = "unknown"
        B = "blue"
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))  # spawn 1: 操作中 RY
        f.feed(grid(["RY...."]), (P, R), (B, B), seconds=SETTLE_SECONDS + 0.1)  # RY 設置 → spawn 2: 操作中 GG
        self.assertEqual(f.tracker.current_pair, (G, G))
        self.assertEqual(f.kinds().count("spawn"), 2)
        # ネクストが読めなくなり、その間に GG を置いた
        f.feed(grid(["RY...."]), (U, U), (U, U), seconds=0.2)
        f.feed(grid(["RYGG.."]), (U, U), (U, U), seconds=PLACEMENT_FALLBACK_SECONDS + SETTLE_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("spawn"), 3)
        self.assertEqual(f.tracker.current_pair, (P, R))  # 旧ネクストが操作中に
        self.assertEqual(f.tracker.next1, (B, B))
        self.assertIsNone(f.tracker.next2)
        self.assertEqual(count_puyos(f.tracker.settled), 4)  # 設置は取り込まれる
        # ネクストが読めるようになったらネクネクを補う(spawn は増えない)
        f.feed(grid(["RYGG.."]), (B, B), (Y, Y), frames=3)
        self.assertEqual(f.tracker.next2, (Y, Y))
        self.assertEqual(f.kinds().count("spawn"), 3)

    def test_no_fallback_while_next_is_readable(self) -> None:
        # ネクストが読めている時は盤面だけで手番を進めない(操作中の組ぷよが積みに触れても誤検出しない)
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))  # spawn 1: 操作中 RY
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=1.0)  # ネクストは変わらないまま盤面だけ +2
        self.assertEqual(f.kinds().count("spawn"), 1)

    def test_spawn_wait_diagnostic_when_next_does_not_change(self) -> None:
        # 診断: 着地後に枠が変わらず spawn を検出できない状態が続いたら spawn_wait を記録する。
        # 手番の判定は変えない(spawn は増えない)
        from uedock.games.puyo.engine.tracker import SPAWN_WAIT_DIAG_MAX, SPAWN_WAIT_DIAG_SECONDS

        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))  # spawn 1: 操作中 RY
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=SPAWN_WAIT_DIAG_SECONDS + 1.0)
        waits = [e for e in f.events if e.kind == "spawn_wait"]
        self.assertTrue(waits)
        self.assertLessEqual(len(waits), SPAWN_WAIT_DIAG_MAX)
        self.assertIn("枠の読み=", waits[0].detail)
        self.assertIn("増えた=", waits[0].detail)
        self.assertEqual(f.kinds().count("spawn"), 1)

    def test_no_spawn_wait_when_spawn_is_detected(self) -> None:
        # ふつうに枠が入れ替わって spawn を検出した時は記録しない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))  # spawn 1: 操作中 RY
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=0.2)  # 着地
        f.feed(grid(["RY...."]), (P, R), (B, B), seconds=1.0)  # 枠が入れ替わる = spawn 2
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertNotIn("spawn_wait", f.kinds())

    def test_three_identical_pairs_advance_while_falling_flickers(self) -> None:
        # 緑赤が3組続き、自由落下中の組ぷよの見え方がマスの境目で揺れて(緑赤 → 緑 → 緑緑赤)
        # 「浮いているのが2色ちょうど」の条件では0.3秒続かず、3.5秒以上手番を進められなかった。
        # 浮いているぷよがどれも次の組ぷよの色なら、見え方が揺れても盤面検出で手番が進む
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, R), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, R), (G, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, R), (G, R))  # spawn 1: 操作中 RY、枠は GR,GR
        f.feed(grid(["RY...."]), (G, R), (G, R), seconds=SETTLE_SECONDS + 0.1)  # RY 設置 → 枠は変わらず
        self.assertEqual(f.kinds().count("spawn"), 1)
        looks = []
        for top in (3, 4, 5, 6, 7, 8):
            a = grid(["RY...."])
            a[top][2], a[top + 1][2] = G, R  # 2マスに見える
            b = grid(["RY...."])
            b[top][2] = G  # 境目にかかって1マスだけ見える
            c = grid(["RY...."])
            c[top][2], c[top + 1][2], c[top - 1][2] = G, R, G  # 3マスに見える
            looks += [a, b, c]
        for cells in looks:
            f.feed(cells, (G, R), (G, R), frames=2)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (G, R))
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_three_identical_pairs_advance_despite_noise_frames(self) -> None:
        # 紫紫が3組続き、相手の攻撃の演出が紫に見える・関係ない赤が浮いて見える・落下中の組ぷよが
        # 積みに触れて「増えた」が4個に見えるフレームのたびに計測がやり直しになり、自由落下した。雑音では計測をやり直さない
        f = Feeder()
        f.feed(grid([]), (R, Y), (P, P), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (P, P), (P, P), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (P, P), (P, P))  # spawn 1: 操作中 RY、枠は PP,PP
        f.feed(grid(["RY...."]), (P, P), (P, P), frames=2)  # RY 設置(枠は変わらない)
        frames = []
        for top in (2, 3, 4, 5, 6, 7):
            a = grid(["RY...."])
            a[top][2], a[top + 1][2] = P, P  # 次の組ぷよ PP が落ちてくる
            noise_red = grid(["RY...."])
            noise_red[top][2], noise_red[0][5] = P, R  # 関係ない赤が浮いて見える
            touching = grid(["RY....", "PP...."])  # 落下中の組ぷよが積みに触れて見える(増えた4個)
            frames += [a, noise_red, touching]
        for cells in frames:
            f.feed(cells, (P, P), (P, P), frames=1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (P, P))
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_three_identical_pairs_advance_by_board(self) -> None:
        # 同一ツモが3組続く(A,A,A): 2組目を置いても両枠は A,A のまま変わらない。盤面に A の2個が固定され、
        # 新しい組ぷよ(A)が浮いて見えたら設置とみなして手番を進める。後から枠が変わっても二重に数えない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (G, G), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (G, G))  # spawn 1: 操作中 RY、枠は GG,GG
        f.feed(grid(["RY...."]), (G, G), (G, G), seconds=SETTLE_SECONDS + 0.1)  # RY 設置 → 枠は変わらず(GG,GG)
        # 通常の検出は動かない(枠が同じ)。まだ次の組ぷよが見えていないので進めない
        self.assertEqual(f.kinds().count("spawn"), 1)
        # 次の組ぷよ GG が出現(浮いている)。盤面は RY のまま → 盤面検出で手番が進む
        with_pair = grid(["RY...."])
        with_pair[0][2], with_pair[1][2] = G, G
        f.feed(with_pair, (G, G), (G, G), seconds=PLACEMENT_FALLBACK_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (G, G))
        self.assertEqual((f.tracker.next1, f.tracker.next2), ((G, G), (G, G)))
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])
        # 確定盤面には RY だけが取り込まれ、浮いている GG は入らない
        self.assertEqual(f.tracker.settled, grid(["RY...."]))
        # 枠が後から (GG, PR) に変わる = 3組目が出た時の表示。既に進めた手番なので spawn を二重に数えない
        f.feed(with_pair, (G, G), (P, R), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertIn("next_sync", f.kinds())
        self.assertEqual(f.tracker.next2, (P, R))
        # 2組目の GG を置き、3組目 GG が出現 → 枠は (PR, BB) に変わるので通常の検出
        f.feed(grid(["RY....", "GG...."]), (P, R), (B, B), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("spawn"), 3)
        self.assertEqual(f.tracker.current_pair, (G, G))

    def test_three_identical_pairs_advance_when_spawn_reads_red(self) -> None:
        # 紫青が3組続き、出現した組ぷよが出現の演出で赤に見えていた。ネクストの色だけを
        # 証拠にしていたので数えられず、検出が 0.4秒ほど遅れた。出現位置(12段目の3列目)の赤も新しい組ぷよの証拠にする
        f = Feeder()
        f.feed(grid([]), (R, Y), (P, B), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (P, B), (P, B), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (P, B), (P, B))  # spawn 1: 操作中 RY、枠は PB,PB
        f.feed(grid(["RY...."]), (P, B), (P, B), seconds=0.2)  # RY 設置(枠は変わらない)
        self.assertEqual(f.kinds().count("spawn"), 1)
        flash = grid(["RY...."])
        flash[1][2] = R  # 新しい組ぷよの軸が出現位置で赤に見える(子は13段目で見えない)
        f.feed(flash, (P, B), (P, B), frames=5)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (P, B))
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_same_pair_waits_while_garbage_falls(self) -> None:
        # 枠が同じ組ぷよの並び(PB,PB)の時に、置いた後でおじゃまが降ってきた。ゲームはおじゃまを降らせ終わってから次の組ぷよを
        # 出すのに、降ってくるブロックが出現位置の「×」に重なって赤に見えたのを出現の証拠として数え、約1秒早く手番を進めた(2026-12-06)
        f = Feeder()
        f.feed(grid([]), (R, Y), (P, B), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (P, B), (P, B), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (P, B), (P, B), frames=1)  # spawn 1: 操作中 RY、枠は PB,PB
        f.feed(grid([]), (P, B), (P, B), pending=6, seconds=SETTLE_SECONDS + 0.1)  # 予告 6
        f.feed(grid(["RY...."]), (P, B), (P, B), pending=6, seconds=0.2)  # RY 設置(枠は変わらない)
        self.assertEqual(f.kinds().count("spawn"), 1)
        # 予告が 0 になり、おじゃまが降り始める(実機では予告が消えてから約0.2秒後にブロックが×に重なった)
        f.feed(grid(["RY...."]), (P, B), (P, B), pending=0, seconds=0.3)
        self.assertEqual(f.kinds().count("spawn"), 1)
        # 上の方に浮いたブロックと、出現位置の赤(×に重なったブロック)
        falling = grid(["RY...."])
        falling[3] = [GB] * COLS
        falling[1][2] = R
        f.feed(falling, (P, B), (P, B), pending=0, seconds=0.5)
        self.assertEqual(f.kinds().count("spawn"), 1, "おじゃまが降っている間に手番を進めた")
        # おじゃまが積みに乗った(浮いているブロックが無い)後に、新しい組ぷよの証拠が見えれば進める
        landed = grid(["RY####", "######"])
        landed[1][2] = R
        f.feed(landed, (P, B), (P, B), pending=0, frames=8)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_same_pair_attack_effect_is_not_evidence(self) -> None:
        # 枠が同じ組ぷよの並び(YP,YP)の時に、相手の攻撃の光が盤面の上の方に重なった。光は読めないマスになり、時々ネクストの色
        # (紫・黄)に読める。それを足し合わせて、組ぷよが出る約0.2秒前に手番を進め、送ったキーが1つ効かなかった(2026-12-06)
        f = Feeder()
        f.feed(grid([]), (R, B), (Y, P), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (Y, P), (Y, P), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, B), (Y, P), (Y, P), frames=1)  # spawn 1: 操作中 RB、枠は YP,YP
        f.feed(grid(["RB...."]), (Y, P), (Y, P), frames=2)  # RB 設置(枠は変わらない)
        self.assertEqual(f.kinds().count("spawn"), 1)
        # 光が重なった画面(読めないマス)と、光が紫・黄に読めた画面が入れ替わりに来る
        light = grid(["RB...."])
        light[1][3] = light[3][2] = "unknown"
        purple = grid(["RB...."])
        purple[2][4] = P
        yellow = grid(["RB...."])
        yellow[1][2] = Y
        for _ in range(6):
            for cells in (light, purple, light, yellow):
                f.feed(cells, (Y, P), (Y, P), frames=1)
        self.assertEqual(f.kinds().count("spawn"), 1, "攻撃の光を組ぷよの出現と読んで手番を進めた")
        # 光が去り、本物の組ぷよが上に見え続ければ進める
        real = grid(["RB...."])
        real[1][2], real[0][2] = P, Y
        f.feed(real, (Y, P), (Y, P), frames=4)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertIn("盤面から設置を検出", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_three_identical_pairs_red_outside_spawn_cell_is_not_evidence(self) -> None:
        # 赤を数えるのは出現位置の1マスだけ。上の方の別の列に赤が見えても(攻撃の演出など)、ネクストに赤が無ければ進めない
        f = Feeder()
        f.feed(grid([]), (R, Y), (P, B), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (P, B), (P, B), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (P, B), (P, B))
        f.feed(grid(["RY...."]), (P, B), (P, B), seconds=0.2)
        noise = grid(["RY...."])
        noise[1][4] = R
        f.feed(noise, (P, B), (P, B), frames=10)
        self.assertEqual(f.kinds().count("spawn"), 1)

    def test_same_pair_spawn_after_chain_reads_red(self) -> None:
        # 連鎖の後の出現待ちでも、出現位置が赤に見えたら新しい組ぷよとみなす
        f = Feeder()
        f.begin(grid(["BB...R"]), (B, B), (G, G), (G, G))
        f.feed(grid(["BBBB.R"]), (G, G), (G, G), frames=4)  # 3・4列目に横置き → 4個つながる
        f.feed(grid([".....R"]), (G, G), (G, G), seconds=SETTLE_SECONDS + 0.2)  # 消えて連鎖の終わり
        self.assertIn("chain_end", f.kinds())
        n_spawn = f.kinds().count("spawn")
        flash = grid([".....R"])
        flash[1][2] = R
        f.feed(flash, (G, G), (G, G), frames=5)
        self.assertEqual(f.kinds().count("spawn"), n_spawn + 1)
        self.assertIn("連鎖の後、同じ組ぷよが続き", [e.detail for e in f.events if e.kind == "spawn"][-1])

    def test_same_pair_spawn_after_chain_floating(self) -> None:
        # 同じ組ぷよが続くとネクスト枠の表示が変わらない。連鎖の後の出現待ちでは盤面からの
        # 検出が止まっていて、出現を一度も検出できずに窒息した。新しい組ぷよが浮いて見えたら出現とみなす
        f = Feeder()
        f.begin(grid(["BB...R"]), (B, B), (B, B), (B, B))
        f.feed(grid(["BBBB.R"]), (B, B), (B, B), frames=4)  # 3・4列目に横置き → 4個つながる
        f.feed(grid([".....R"]), (B, B), (B, B), seconds=SETTLE_SECONDS + 0.2)  # 消えて連鎖の終わり
        self.assertIn("chain_end", f.kinds())
        n_spawn, n_ready = f.kinds().count("spawn"), f.kinds().count("turn_ready")
        appear = grid([".....R"])
        appear[0][2], appear[1][2] = B, B  # 次の組ぷよ(同じ BB)が出現位置に浮いて見える。枠は BB,BB のまま
        f.feed(appear, (B, B), (B, B), frames=5)
        self.assertEqual(f.kinds().count("spawn"), n_spawn + 1)
        self.assertIn("連鎖の後、同じ組ぷよが続き", [e.detail for e in f.events if e.kind == "spawn"][-1])
        self.assertEqual(f.kinds().count("turn_ready"), n_ready + 1)

    def test_same_pair_spawn_after_chain_resting_on_stack(self) -> None:
        # 3列目が11段なら、新しい組ぷよは出現位置(12段目)で積みに乗り、浮いて見えない。出現位置に確定盤面には無いネクストの色が
        # 見えたことでも出現とみなす
        col = [R, Y] * 6
        rows = ["".join("." if c != 2 else ("R" if col[i] == R else "Y") for c in range(COLS)) for i in range(11)]
        base = grid(rows)
        f = Feeder()
        f.begin(base, (G, G), (G, G), (G, G))
        tr = f.tracker
        tr._await_spawn_after_chain = True  # 連鎖の終わりを取り込んだ直後の出現待ち
        seen = [row[:] for row in base]
        seen[1][2] = G  # 新しい組ぷよの軸が12段目に乗って見える(子は13段目で見えない)
        f.feed(seen, (G, G), (G, G), frames=5)
        self.assertEqual(f.kinds().count("spawn"), 1)
        self.assertEqual(tr.turn, 2)

    def test_spawn_during_chain_ends_chain_without_expected_wait(self) -> None:
        # 点滅から再現した連鎖は3連鎖、実際は2連鎖で終わった。見込みの3段目を最大4秒待つ間に
        # 組ぷよが2つ出て、1つは自由落下した。連鎖中に出現を検出したら、盤面が SPAWNED_CHAIN_QUIET_SECONDS 変わらなければ終える
        from uedock.games.puyo.engine.chain_sim import simulate_chain
        from uedock.games.puyo.engine.tracker import CHAIN_EXPECTED_MAX_WAIT_SECONDS, SPAWNED_CHAIN_QUIET_SECONDS

        f = Feeder()
        rest = grid(["RYGB.."])
        f.begin(rest, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RRRR.."]))  # 見込みでは全部消える(実際は4個残る)
        tr._settled_count = count_puyos(rest)
        tr._chain_last_change_t = f.t
        f.feed(rest, (G, G), (P, R), seconds=1.2)
        self.assertNotIn("chain_end", f.kinds())  # 出現が無ければ見込みを待つ
        f.feed(rest, (P, R), (B, B), frames=NEXT_STABLE_FRAMES + 2)  # 次の組ぷよが出現(枠が入れ替わる)
        self.assertIn("spawn", f.kinds())
        self.assertIn("chain_end", f.kinds())
        self.assertIn("turn_ready", f.kinds())
        self.assertLess(f.t, CHAIN_EXPECTED_MAX_WAIT_SECONDS)
        self.assertFalse(tr.chain_active)

        # 盤面が変わった直後の出現(枠の読み違いで連鎖の途中に出現を検出した場合)は、すぐには終えない
        g = Feeder()
        g.begin(rest, (R, Y), (G, G), (P, R))
        tr = g.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RRRR.."]))
        tr._settled_count = count_puyos(rest) + 4
        g.feed(grid(["RYGB..", "RRRR.."]), (G, G), (P, R), seconds=0.5)
        g.feed(rest, (P, R), (B, B), frames=NEXT_STABLE_FRAMES + 2)  # 盤面が変わったのと同時に出現
        self.assertNotIn("chain_end", g.kinds())
        g.feed(rest, (P, R), (B, B), seconds=SPAWNED_CHAIN_QUIET_SECONDS + 0.1)
        self.assertIn("chain_end", g.kinds())

    def test_spawn_after_reproduced_chain_takes_in_result_without_stable_board(self) -> None:
        # 高い積みの1連鎖の後、消えた位置に重なる「1れんさ!」の文字と×印をぷよと読み、
        # 盤面の読みが毎フレーム揺れて連鎖の終わりを取り込めず、次の組ぷよを連鎖中として操作しないまま窒息した。
        # 再現した連鎖の段数まで消えたのを見た後に出現を検出したら、盤面が落ち着くのを待たずに再現した連鎖後の盤面で取り込む
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        f = Feeder()
        rest = grid(["RYGB.."])
        f.begin(rest, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RYGB..", "PPPP.."]))  # 紫4個が消えて1連鎖
        tr.chain_steps = 1  # 1段目が消えたのは見た
        tr._last_chain_step_t = f.t
        tr._settled_count = count_puyos(rest)
        text1 = grid(["RYGB..", "Y....."])  # 文字をぷよと読んだ(毎フレーム変わる)
        text2 = grid(["RYGB..", "YY...."])
        for i in range(8):  # 段が消えてから0.2秒以上たって出現する
            f.feed(text1 if i % 2 else text2, (G, G), (P, R), frames=1)
        self.assertNotIn("chain_end", f.kinds())  # 出現が無ければ従来どおり盤面を待つ
        for i in range(NEXT_STABLE_FRAMES + 2):
            f.feed(text1 if i % 2 else text2, (P, R), (B, B), frames=1)  # 次の組ぷよが出現(盤面は揺れたまま)
        self.assertIn("spawn", f.kinds())
        self.assertIn("chain_end", f.kinds())
        self.assertIn("turn_ready", f.kinds())
        self.assertFalse(tr.chain_active)
        self.assertEqual(tr.settled[1:], rest[1:])  # 文字を読んだ黄ではなく、再現した連鎖後の盤面

        # 再現した段数まで見ていない時(連鎖の途中で出現を読み違えた可能性)は、従来どおり盤面が落ち着くのを待つ
        g = Feeder()
        g.begin(rest, (R, Y), (G, G), (P, R))
        tr = g.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RYGB..", "PPPP.."]))
        tr.chain_steps = 0
        tr._last_chain_step_t = g.t - 1.0
        tr._settled_count = count_puyos(rest)
        for i in range(NEXT_STABLE_FRAMES + 2):
            g.feed(text1 if i % 2 else text2, (P, R), (B, B), frames=1)
        self.assertIn("spawn", g.kinds())
        self.assertNotIn("chain_end", g.kinds())

    def test_reproduced_chain_waits_for_remaining_steps(self) -> None:
        # 再現は12連鎖、6段目の後に盤面の減少が5秒見えず、4秒で打ち切って「6連鎖」と確定した。
        # 再現した段数が残っている間は、残りの段数 × CHAIN_EXPECTED_SECONDS_PER_STEP まで待つ
        import types

        from uedock.games.puyo.engine.tracker import CHAIN_EXPECTED_MAX_WAIT_SECONDS

        f = Feeder()
        rest = grid(["RYGB..", "RYGB.."])
        f.begin(rest, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = types.SimpleNamespace(steps=12, final=grid(["R....."]), score=73230)
        tr.chain_steps = 6
        tr._settled_count = count_puyos(rest)
        tr._chain_last_change_t = f.t
        f.feed(rest, (G, G), (P, R), seconds=CHAIN_EXPECTED_MAX_WAIT_SECONDS + 1.0)
        self.assertNotIn("chain_end", f.kinds())  # 残り6段なので4秒では打ち切らない
        self.assertTrue(tr.chain_active)

    def test_spawn_during_chain_forces_end_when_board_never_settles(self) -> None:
        # 1連鎖の段を観測で数えられず(chain_steps=0)、相手の攻撃の演出で盤面も
        # 揺れ続け、出現から2.6秒「連鎖中」のまま組ぷよが自由落下した。出現から SPAWNED_CHAIN_FORCE_END_SECONDS たてば
        # 盤面を待たずに再現した連鎖後の盤面で取り込む
        from uedock.games.puyo.engine.chain_sim import simulate_chain
        from uedock.games.puyo.engine.tracker import SPAWNED_CHAIN_FORCE_END_SECONDS

        f = Feeder()
        rest = grid(["RYGB.."])
        f.begin(rest, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RYGB..", "PPPP.."]))
        tr.chain_steps = 0  # 段を数えられていない
        tr._last_chain_step_t = f.t - 1.0
        tr._settled_count = count_puyos(rest)
        tr._chain_last_change_t = f.t
        flicker = [grid(["RYGB..", "Y....."]), grid(["RYGB..", "YY...."])]  # 演出を色と読んで毎フレーム揺れる
        for i in range(NEXT_STABLE_FRAMES + 2):
            f.feed(flicker[i % 2], (P, R), (B, B), frames=1)  # 次の組ぷよが出現
        self.assertIn("spawn", f.kinds())
        self.assertNotIn("chain_end", f.kinds())  # 出現の直後はまだ終えない(枠の読み違いへの備え)
        spawn_t = next(e.t for e in f.events if e.kind == "spawn")
        while f.t - spawn_t < SPAWNED_CHAIN_FORCE_END_SECONDS + 0.05:
            f.feed(flicker[int(f.t * 30) % 2], (P, R), (B, B), frames=1)
        self.assertIn("chain_end", f.kinds())
        self.assertIn("turn_ready", f.kinds())
        self.assertFalse(tr.chain_active)
        self.assertEqual(tr.settled[1:], rest[1:])  # 揺れた読みではなく再現した連鎖後の盤面
        end_t = next(e.t for e in f.events if e.kind == "chain_end")
        self.assertLess(end_t - spawn_t, SPAWNED_CHAIN_FORCE_END_SECONDS + 0.1)

    def test_no_board_spawn_when_next_frames_differ(self) -> None:
        # ネクスト枠の2つが違う組ぷよなら、出現すれば表示が必ず変わる。表示が変わらない間は、上の方に次の組ぷよの色が
        # 浮いて見えても(相手の攻撃の光の演出)盤面からは出現と判定しない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))  # spawn 1: 操作中 RY、枠は GG,PR
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)  # RY 設置、次の組ぷよはまだ出ない
        effect = grid(["RY...."])
        effect[0][2], effect[1][2] = G, G  # 演出が上の方で緑に見えた
        f.feed(effect, (G, G), (P, R), seconds=PLACEMENT_FALLBACK_SECONDS + 0.3)
        self.assertEqual(f.kinds().count("spawn"), 1)
        # 本当に出現すれば枠が変わり、通常の検出で手番が進む
        f.feed(effect, (P, R), (B, B), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (G, G))

    def test_four_identical_pairs_then_frame_change_is_real_spawn(self) -> None:
        # A,A,A,A,X: 盤面検出で2組目に進んだ後、2組目を置いて3組目が出た時に枠が (A,A)→(A,X) と変わる。
        # これは「枠が追いついた」のではなく本物の spawn(操作中の組ぷよは既に置かれている)
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (G, G), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (G, G), frames=1)  # spawn 1: 操作中 RY、枠 GG,GG
        f.feed(grid(["RY...."]), (G, G), (G, G), seconds=SETTLE_SECONDS + 0.1)
        with_pair = grid(["RY...."])
        with_pair[0][2], with_pair[1][2] = G, G
        f.feed(with_pair, (G, G), (G, G), seconds=PLACEMENT_FALLBACK_SECONDS + 0.1)  # 盤面検出: turn 2 (GG)
        self.assertEqual(f.kinds().count("spawn"), 2)
        f.feed(grid(["RY....", "GG...."]), (G, G), (G, G), frames=2)  # 2組目 GG を設置
        # 3組目 GG が出現、枠は (GG, PR) に変わる → 本物の spawn(turn 3)
        f.feed(grid(["RY....", "GG...."]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("spawn"), 3)
        self.assertNotIn("next_sync", f.kinds())
        self.assertEqual(f.tracker.current_pair, (G, G))
        self.assertEqual((f.tracker.next1, f.tracker.next2), ((G, G), (P, R)))

    def test_initial_pair_placed_advances_turn_even_if_next_unchanged(self) -> None:
        # 試合開始: 落ちてくる赤赤から操作中を推定(initial)。ネクスト枠は (黄紫, 黄紫)。
        # 赤赤が置かれても枠は変わらない(2組目と3組目が同じ)ので、取り込んだ時点で手番を進める
        f = Feeder()
        f.feed(grid([]), (Y, P), (Y, P), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, R), (Y, P), (Y, P))  # 3列目を落下中(浮いていて段が下がる)
        self.assertEqual(f.tracker.current_pair, (R, R))
        # 赤赤が着地し、次の黄紫が落ちてくる(枠は変わらないので、次の組ぷよの出現を設置の証拠にする)
        f.falling(grid([".RR..."]), (Y, P), (Y, P), (Y, P), frames=int(PLACEMENT_FALLBACK_SECONDS * FPS) + 2)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (Y, P))
        self.assertEqual((f.tracker.next1, f.tracker.next2), ((Y, P), (Y, P)))
        self.assertIn("turn_ready", f.kinds())
        # 枠が (黄紫, 青青) に変わる = 3組目が見えた。操作中の黄紫は未設置なので枠の追いつき(二重計上しない)
        f.feed(grid([".RR..."]), (Y, P), (B, B), frames=NEXT_STABLE_FRAMES + 1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.next2, (B, B))

    def test_initial_pair_with_changing_next_is_not_double_counted(self) -> None:
        # 開始時の推定の後、枠が普通に変わる場合は通常の spawn だけ(取り込み側で二重に進めない)
        f = Feeder()
        f.feed(grid([]), (Y, P), (G, G), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, R), (Y, P), (G, G))
        f.feed(grid([".RR..."]), (G, G), (B, B), frames=NEXT_STABLE_FRAMES + 1)  # 着地と同時に枠が変わる
        f.feed(grid([".RR..."]), (G, G), (B, B), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.kinds().count("spawn"), 2)
        self.assertEqual(f.tracker.current_pair, (Y, P))

    def test_transient_overcount_is_not_a_chain(self) -> None:
        # 設置の瞬間に落下中のおじゃまと操作中の組ぷよが重なって多く見え、次のフレームで本当の個数に戻る。
        # 消える組が無い盤面からの「減少」は消去ではない
        f = Feeder()
        base = grid(["RRGG..", "YYPP.."])
        f.feed(base, (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)  # spawn → 取り込み(8個)
        self.assertFalse(f.tracker.settling)
        f.feed(base, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # 設置 → spawn(取り込み待ち)
        placed = grid(["RRGGRY", "YYPP.."])  # 本当の設置後(10個、消える組なし)
        overcount = grid(["RRGGRY", "YYPP..", "..GG..", "..##.."])  # 一瞬: 操作中の組ぷよ+落下中のおじゃまが重なる(14個)
        f.feed(overcount, (P, R), (Y, Y), frames=2)
        f.feed(placed, (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        self.assertNotIn("chain_start", f.kinds())
        self.assertIn("turn_ready", f.kinds()[-3:])
        self.assertEqual(f.tracker.settled, placed)

    def test_real_chain_after_placement_is_still_detected(self) -> None:
        # 設置で4連結ができた(消える組がある)盤面からの減少は従来どおり連鎖
        f = Feeder()
        base = grid(["RRR...", "YYPP.."])
        f.feed(base, (R, Y), (G, G), frames=NEXT_STABLE_FRAMES)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # 操作中 GG → 設置 → spawn
        f.feed(grid(["RRRR..", "YYPPG."]), (P, R), (Y, Y), frames=2)  # 赤4連結(消える前)
        f.feed(grid(["....G.", "YYPPG."]), (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        self.assertIn("chain_start", f.kinds())

    def test_touching_pair_without_new_pair_is_not_placement(self) -> None:
        # 枠が読めていて変わらず、操作中の組ぷよが積みに触れて「固定されたように」見えても、
        # 次の組ぷよが浮いて見えなければ設置とみなさない
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(grid([]), (G, G), (P, R), frames=NEXT_STABLE_FRAMES)
        f.falling(grid([]), (R, Y), (G, G), (P, R))
        f.feed(grid(["RY...."]), (G, G), (P, R), seconds=1.0)
        self.assertEqual(f.kinds().count("spawn"), 1)

    def test_hidden_row_inferred_from_single_visible_puyo(self) -> None:
        # 2列目が11段まで積まれた状態で(赤,黄)を縦置き → 黄は12段目に見え、赤は13段目で見えない
        f = Feeder()
        base = grid(["." * COLS] * 0)
        rows = ["......"] * 11
        rows = [".Y...." if i % 2 == 0 else ".G...." for i in range(11)]
        base = grid(rows)
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)  # spawn: current=(R,Y)
        f.feed(base, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES)  # spawn: (R,Y) を設置
        placed = grid(rows + [".Y...."])  # 12段目に黄だけ見える
        f.feed(placed, (P, R), (Y, Y), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.tracker.settled[0][1], R)  # 13段目に赤があると推定
        self.assertEqual(f.tracker.settled[1][1], Y)
        # 12段目が空いたら記憶は消える
        f.feed(grid(rows), (Y, Y), (G, R), frames=NEXT_STABLE_FRAMES)
        f.feed(grid(rows), (Y, Y), (G, R), seconds=SETTLE_SECONDS + 0.1)
        self.assertEqual(f.tracker.settled[0][1], E)

    def test_expected_with_hidden_row_matches_visible_part(self) -> None:
        f = Feeder()
        rows = [".Y...." if i % 2 == 0 else ".G...." for i in range(11)]
        base = grid(rows)
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        expected = grid(rows + [".Y....", ".R...."])  # 13段目に赤(amaの置いた後の盤面)
        f.tracker.set_expected(expected)
        f.feed(grid(rows + [".Y...."]), (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + 1)
        self.assertIn("(expected)", f.events[-1].detail)
        self.assertEqual(f.tracker.settled, expected)

    def test_expected_keeps_remembered_hidden_garbage(self) -> None:
        # 13段目に推定したおじゃま(記憶)は、期待盤面の13段目が空でも次の取り込みで残す
        f = Feeder()
        rows = [".Y...#" if i % 2 == 0 else ".G...#" for i in range(12)]  # 6列目は12段目まで埋まっている
        base = grid(rows)
        f.feed(base, (R, Y), (G, G), seconds=SETTLE_SECONDS + 0.1)
        f.feed(base, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.1)
        f.tracker._hidden[5] = GB  # 前の手番で推定した13段目のおじゃま
        f.tracker._hidden[1] = GB  # 2列目は12段目が空なので、落ちたはず(残さない)
        expected = grid(rows[:11] + [".Y...#"])  # エンジンの期待盤面(13段目は空)
        expected[1][1] = E
        observed = grid(rows[:11] + [".Y...#"])
        observed[1][1] = E
        f.tracker.set_expected(expected)
        f.feed(observed, (P, R), (Y, Y), frames=NEXT_STABLE_FRAMES + 1)
        self.assertIn("(expected)", f.events[-1].detail)
        self.assertEqual(f.tracker.settled[0][5], GB)
        self.assertEqual(f.tracker._hidden[5], GB)
        self.assertEqual(f.tracker.settled[0][1], E)
        self.assertEqual(f.tracker._hidden[1], E)

    def test_pending_garbage_requires_stability(self) -> None:
        f = Feeder()
        f.feed(grid([]), (R, Y), (G, G), pending=0, frames=NEXT_STABLE_FRAMES)
        f.feed(grid([]), (R, Y), (G, G), pending=4, frames=1)
        self.assertEqual(f.tracker.pending_garbage, 0)
        f.feed(grid([]), (R, Y), (G, G), pending=4, seconds=0.3)
        self.assertEqual(f.tracker.pending_garbage, 4)
        self.assertIn("pending", f.kinds())




class WithInvisibleTest(unittest.TestCase):
    """取り込み前の観測盤面に13段目を補う(with_invisible)。"""

    def test_hidden_half_of_the_last_pair_is_added(self) -> None:
        # 4列目が11段の上に(青, 赤)を縦に置き、赤が12段目・青が13段目に乗った。画面には赤しか見えない
        tr = PlayerTracker()
        tr.settled = grid(["...R.."] * 11)
        tr._last_placed_pair = (B, R)  # (子, 軸)
        seen = grid(["...R.."] * 12)
        out = tr.with_invisible(seen)
        self.assertEqual(out[0][3], B)
        self.assertEqual(seen[0][3], E, "渡した盤面を書き換えた")
        self.assertEqual(tr._hidden[3], E, "記憶を書き換えた")

    def test_remembered_hidden_row_is_added(self) -> None:
        tr = PlayerTracker()
        tr.settled = grid(["Y....."] * 12)
        tr._hidden[0] = G
        out = tr.with_invisible(grid(["Y....."] * 12))
        self.assertEqual(out[0][0], G)


def top_down(rows_text: list[str]) -> list[list[str]]:
    """ログの要求と同じ、上(13段目)から並べた13行を cells に変換する。"""
    return grid(list(reversed(rows_text)))


class HiddenGarbageTest(unittest.TestCase):
    """降ったおじゃまの一部が13段目に入って見えない時の推定(異種戦の実機ログの盤面)。"""

    def _tracker(self, before: list[str], incoming: int) -> PlayerTracker:
        tr = PlayerTracker()
        tr.settled = top_down(before)
        tr._incoming_garbage = incoming
        tr._incoming_garbage_t = 10.0
        return tr

    def _snap(self, cells, t: float = 11.0) -> Snapshot:
        return Snapshot(t, cells, (R, Y), (G, G), 0)

    def test_two_full_columns_get_hidden_garbage(self) -> None:
        # 予告 8 → 見えたのは 6。5・6列目は組ぷよ(緑緑)で12段目まで埋まり、配られる1個ずつが13段目に入った
        before = ["......", "......", "...BY#", "...Y##", "..YBBY", "RR##B#", "Y###YY",
                  "##BR#B", "BGBGGB", "GGRGYG", "####YG", "BBBRRR", "RRYYGG"]
        after = ["......", "...#GG", "..#BY#", ".##Y##", "##YBBY", "RR##B#", "Y###YY",
                 "##BR#B", "BGBGGB", "GGRGYG", "####YG", "BBBRRR", "RRYYGG"]
        tr = self._tracker(before, 8)
        out, cols = tr._infer_hidden_garbage(self._snap(top_down(after)), top_down(after))
        self.assertEqual(cols, [4, 5])
        self.assertEqual(out[0], [E, E, E, E, GB, GB])
        self.assertEqual(tr._hidden, [E, E, E, E, GB, GB])
        self.assertEqual(tr._incoming_garbage, 0)

    def test_only_the_certain_column_when_the_remainder_is_ambiguous(self) -> None:
        # 予告 7 → 見えたのは 5。6列目は配られる1個が見えないので13段目。端数の1個は4・5列目のどちらか
        # (または14段目)で決められないので足さない
        before = ["......", ".....R", "...RRY", "...G#Y", "BRRBR#", "BGGRBY", "RG##B#",
                  "R#RRYG", "R##RBB", "YGGGBY", "#RR##B", "##RGGB", "GGGRRG"]
        after = ["......", "...##R", ".##RRY", "#YGG#Y", "BRRBR#", "BGGRBY", "RG##B#",
                 "R#RRYG", "R##RBB", "YGGGBY", "#RR##B", "##RGGB", "GGGRRG"]
        tr = self._tracker(before, 7)
        out, cols = tr._infer_hidden_garbage(self._snap(top_down(after)), top_down(after))
        self.assertEqual(cols, [5])
        self.assertEqual(out[0], [E, E, E, E, E, GB])

    def test_nothing_when_all_garbage_is_visible(self) -> None:
        before = ["......"] * 11 + ["RR....", "GG...."]
        after = ["......"] * 10 + ["######", "RR....", "GG...."]
        tr = self._tracker(before, 6)
        out, cols = tr._infer_hidden_garbage(self._snap(top_down(after)), top_down(after))
        self.assertEqual(cols, [])
        self.assertEqual(out, top_down(after))
        self.assertEqual(tr._incoming_garbage, 0)

    def test_column_with_remembered_hidden_puyo_is_skipped(self) -> None:
        # 6列目の13段目には色ぷよの記憶がある: その列のおじゃまは14段目に行って消えるので足さない
        before = ["......", ".....R"] + ["RGBYRG"] * 11
        after = ["......", "#####R"] + ["RGBYRG"] * 11
        tr = self._tracker(before, 6)
        seen = top_down(after)
        seen[0][5] = Y  # _apply_hidden が重ねた13段目の色ぷよ
        out, cols = tr._infer_hidden_garbage(self._snap(seen), seen)
        self.assertEqual(cols, [])

    def test_old_incoming_is_not_used(self) -> None:
        before = ["......", ".....R"] + [".....R"] * 11
        after = ["......", "#####R"] + [".....R"] * 11
        tr = self._tracker(before, 6)
        snap = self._snap(top_down(after), t=10.0 + 5.0)
        out, cols = tr._infer_hidden_garbage(snap, top_down(after))
        self.assertEqual(cols, [])
        self.assertEqual(tr._incoming_garbage, 0)

    # 5・6列目は11段目まで、1〜4列目は低い。8 個降って 1 個ずつ見え(6 個)、端数の 2 個は5・6列目の13段目に入った
    CHAIN_BEFORE = ["......", "......", "....RB"] + ["....GY"] * 5 + ["RGBYRB"] * 5
    CHAIN_AFTER = ["......", "....##", "....RB"] + ["....GY"] * 4 + ["####GY"] + ["RGBYRB"] * 5

    def test_pending_cleared_just_before_chain_end_is_used(self) -> None:
        # 連鎖の終わりの検出の直前に予告が 8 → 0。連鎖の後に降ってきたので、相殺ではなく降った分として使う
        tr = PlayerTracker()
        tr.settled = top_down(self.CHAIN_BEFORE)
        tr._chain_pending_drop, tr._chain_pending_drop_t = 8, 10.0
        after = top_down(self.CHAIN_AFTER)
        out, cols = tr._infer_hidden_garbage(self._snap(after), after)
        self.assertEqual(cols, [4, 5])
        self.assertEqual(tr._chain_pending_drop, 0)

    def test_chain_drop_smaller_than_visible_is_not_used(self) -> None:
        # 連鎖中の減少(相殺)が見えた数より少なければ、別のおじゃまなので使わない
        tr = PlayerTracker()
        tr.settled = top_down(self.CHAIN_BEFORE)
        tr._chain_pending_drop, tr._chain_pending_drop_t = 3, 10.0
        after = top_down(self.CHAIN_AFTER)
        out, cols = tr._infer_hidden_garbage(self._snap(after), after)
        self.assertEqual(cols, [])

    def test_old_chain_drop_is_not_used(self) -> None:
        # 連鎖中に相殺で減ってから時間がたって降ってきたおじゃまには使わない
        tr = PlayerTracker()
        tr.settled = top_down(self.CHAIN_BEFORE)
        tr._chain_pending_drop, tr._chain_pending_drop_t = 8, 10.0
        after = top_down(self.CHAIN_AFTER)
        out, cols = tr._infer_hidden_garbage(self._snap(after, t=10.0 + 5.0), after)
        self.assertEqual(cols, [])
        self.assertEqual(tr._chain_pending_drop, 0)

    def test_chain_drop_is_not_used_while_pending_remains(self) -> None:
        # 連鎖中に 12 → 4。予告がまだ 4 残っている間に降ってきたのは、候補とは別のおじゃまかもしれないので使わない
        tr = PlayerTracker()
        tr.settled = top_down(self.CHAIN_BEFORE)
        tr._chain_pending_drop, tr._chain_pending_drop_t = 8, 10.0
        tr.pending_garbage = 4
        after = top_down(self.CHAIN_AFTER)
        out, cols = tr._infer_hidden_garbage(self._snap(after), after)
        self.assertEqual(cols, [])

    def _pending(self, tr: PlayerTracker, t: float, value: int) -> None:
        for k in range(10):
            tr._update_pending(Snapshot(t + k * 0.03, grid([]), (R, Y), (G, G), value), [])

    def test_pending_decrease_outside_chain_is_counted(self) -> None:
        tr = PlayerTracker()
        self._pending(tr, 1.0, 8)
        self._pending(tr, 2.0, 0)
        self.assertEqual(tr._incoming_garbage, 8)

    def test_only_the_last_decrease_is_used(self) -> None:
        # 連鎖の終わりの直後に記録された相殺(8 → 5)と、降った分(5 → 0)を足さない
        tr = PlayerTracker()
        self._pending(tr, 1.0, 8)
        self._pending(tr, 2.0, 5)
        self._pending(tr, 2.5, 0)
        self.assertEqual(tr._incoming_garbage, 5)

    def test_pending_increase_discards_incoming(self) -> None:
        # 予告の読みが 4 → 0 → 5 と揺れた: 4+5 と貯めずに、増えた時点で捨てる(降った 5 は 5 → 0 で数える)
        tr = PlayerTracker()
        self._pending(tr, 1.0, 4)
        self._pending(tr, 2.0, 0)
        self.assertEqual(tr._incoming_garbage, 4)
        self._pending(tr, 3.0, 5)
        self.assertEqual(tr._incoming_garbage, 0)
        self._pending(tr, 4.0, 0)
        self.assertEqual(tr._incoming_garbage, 5)

    def test_pending_decrease_during_own_chain_is_offset(self) -> None:
        # 8 → 5 は自分の連鎖で相殺、5 → 0 が降った分
        tr = PlayerTracker()
        self._pending(tr, 1.0, 8)
        tr.chain_active = True
        self._pending(tr, 2.0, 5)
        tr.chain_active = False
        self._pending(tr, 3.0, 0)
        self.assertEqual(tr._incoming_garbage, 5)
        self.assertEqual(tr._chain_pending_drop, 3)  # 連鎖中の減少は候補として覚えるだけ


class HiddenRowChainTest(unittest.TestCase):
    """連鎖の再現に13段目(画面に見えない)の記憶を入れる"""

    def test_flash_board_includes_hidden_row(self) -> None:
        # turn=39: 13段目(2列目)に黄がある盤面で、引き金の(黄, 青)の黄を3列目12段目(出現位置で読めない)に置いた。
        # 点滅から作り直した盤面に両方の黄が入らず再現は3連鎖、実際は2連鎖で終わり、見込みの3段目を待つ間に組ぷよが自由落下した
        from uedock.games.puyo.engine.chain_sim import _groups, simulate_chain

        base = grid(list(reversed(["RR....", "YBY.GG", "RBB.YB", "GRRBGB", "RYYYGB", "RRBRBR", "GYRGRY", "GBBRBB", "GRGRYB", "RBYGYG", "RBBYBY", "GGGBBY"])))
        base[0][1] = Y  # 13段目の黄
        f = Feeder()
        f.begin(base, (B, Y), (Y, G), (R, B))
        tr = f.tracker
        tr._hidden = list(base[0])
        placed = [row[:] for row in base]
        placed[1][2], placed[3][3] = Y, B  # (黄, 青)を3・4列目に横置き
        seen = [row[:] for row in placed]
        seen[0] = [E] * COLS  # 画面には13段目が見えない
        seen[1][2] = E  # 出現位置も読まない
        popped = [row[:] for row in seen]
        for g in _groups(seen):
            for r, c in g:
                popped[r][c] = E
        f.feed(seen, (Y, G), (R, B), frames=3)
        f.feed(settle_cells(popped), (Y, G), (R, B), frames=1)
        self.assertIn("chain_start", f.kinds())
        self.assertEqual(tr.chain_before, placed)
        self.assertEqual(tr.chain_expected.steps, 2)  # 読めないマスを補わないと3連鎖
        self.assertEqual(simulate_chain(seen).steps, 3)

    def test_flash_board_uses_hidden_row_of_expected(self) -> None:
        # 2026-12-14: 13段目にはみ出した黄を置いた次の手で、取り込みを待たずに発火した(記憶の13段目は空)。
        # 先読みの期待盤面にある13段目の黄を補って再現する(補わないと段数・点数が外れる)
        from uedock.games.puyo.engine.chain_sim import _groups

        base = grid(list(reversed(["RR....", "YBY.GG", "RBB.YB", "GRRBGB", "RYYYGB", "RRBRBR", "GYRGRY", "GBBRBB", "GRGRYB", "RBYGYG", "RBBYBY", "GGGBBY"])))
        base[0][1] = Y  # 13段目の黄(記憶には無い)
        f = Feeder()
        f.begin(base, (B, Y), (Y, G), (R, B))
        tr = f.tracker
        tr._hidden = [E] * COLS
        tr.set_expected([row[:] for row in base])
        placed = [row[:] for row in base]
        placed[1][2], placed[3][3] = Y, B
        seen = [row[:] for row in placed]
        seen[0] = [E] * COLS
        seen[1][2] = E
        popped = [row[:] for row in seen]
        for g in _groups(seen):
            for r, c in g:
                popped[r][c] = E
        f.feed(seen, (Y, G), (R, B), frames=3)
        f.feed(settle_cells(popped), (Y, G), (R, B), frames=1)
        self.assertIn("chain_start", f.kinds())
        self.assertEqual(tr.chain_before, placed)
        self.assertEqual(tr.chain_expected.steps, 2)

    def test_hidden_row_after_chain_follows_replay(self) -> None:
        # 1列目の一番下の1個だけが消えると、13段目の赤は12段目に落ちて見える。記憶の13段目に赤を残すと2個に増える
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        col = ["R"] + ["G" if i % 2 else "Y" for i in range(11)]
        rows = [col[i] + ("RRR.." if i == 0 else ".....") for i in range(12)]
        before = grid(rows)
        before[0][0] = R  # 13段目の赤
        exp = simulate_chain(before)
        self.assertEqual(exp.steps, 1)
        after = [row[:] for row in exp.final]
        self.assertEqual((after[0][0], after[1][0]), (E, R))
        f = Feeder()
        f.begin(before, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr._hidden = list(before[0])
        tr.chain_active, tr.settling = True, True
        tr.chain_expected, tr.chain_steps = exp, 1
        tr._settled_count = count_puyos(after)
        tr._chain_last_change_t = f.t
        f.feed(after, (G, G), (P, R), seconds=SETTLE_SECONDS + 0.2)
        self.assertIn("chain_end", f.kinds())
        self.assertEqual(tr.settled, after)
        self.assertEqual(tr._hidden, [E] * COLS)


class HiddenPlacementTest(unittest.TestCase):
    """2026-12-19 の実機ログ(debug_log_20261219_163355・160652)で、幽霊連鎖の点数・連鎖数を誤った場面"""

    def _snap(self, board: list[list[str]], t: float = 20.0) -> Snapshot:
        return Snapshot(t, board, (R, B), (R, G), 0)

    def test_hidden_puyo_is_not_taken_for_garbage(self) -> None:
        # turn=17: (紫, 赤)を5列目の12・13段目に置き、同時におじゃまが降った。13段目の赤をおじゃまと推定していた
        before = top_down(["......", ".....#", "....##", "....BR", ".#..GG", ".#..PR", ".B..P#", ".B.#PR", "#B#P#R", "BRPBGG", "RR##RG", "##BGGR", "BRBBGR"])
        after = top_down(["......", "....P#", "....##", ".#..BR", ".#..GG", ".#..PR", ".B.#P#", "#B##PR", "#B#P#R", "BRPBGG", "RR##RG", "##BGGR", "BRBBGR"])
        tr = PlayerTracker()
        tr.settled, tr.current_pair = before, (P, R)
        tr.set_placement_hint((P, R), {(0, 4): R, (1, 4): P})
        self.assertEqual(tr.with_invisible(after)[0][4], R, "取り込み前の盤面")
        tr._note_placement()
        tr._last_placed_pair, tr.current_pair, tr.settling = (P, R), (R, B), True
        tr._incoming_garbage, tr._incoming_garbage_t = 8, 20.0
        tr._take_in(self._snap(after), [row[:] for row in after], [], "expected")
        self.assertEqual(tr.settled[0][4], R)
        self.assertEqual(tr._hidden[4], R)

    def test_hidden_puyo_survives_until_a_late_take_in(self) -> None:
        # 160652 turn=39: (赤, 紫)の紫が13段目に入り、取り込む前に次の(青, 青)まで置かれた
        base = grid(["...RG."] * 10 + ["...RR."])
        after = [row[:] for row in base]
        after[1][4], after[12][0], after[11][0] = R, B, B
        tr = PlayerTracker()
        tr.settled, tr.current_pair = base, (R, P)
        tr.set_placement_hint((R, P), {(0, 4): P, (1, 4): R})
        tr._note_placement()
        tr.current_pair = (B, B)
        tr._note_placement()  # 古い手がかりは使わない
        self.assertEqual(len(tr._pending_hidden), 1)
        tr._last_placed_pair, tr.settling = (B, B), True
        tr._take_in(self._snap(after), [row[:] for row in after], [], "stable")
        self.assertEqual(tr.settled[0][4], P)
        self.assertEqual(tr._pending_hidden, [])

    def test_hint_is_ignored_when_the_pair_went_elsewhere(self) -> None:
        base = grid(["....G."] * 11)
        tr = PlayerTracker()
        tr.settled, tr.current_pair = base, (R, P)
        tr.set_placement_hint((R, P), {(0, 4): P, (1, 4): R})
        seen = [row[:] for row in base]
        seen[1][4], seen[12][0] = P, R  # 別の置き方(5列目の12段目は紫)
        self.assertEqual(tr.with_invisible(seen)[0][4], E)

    def test_one_unreadable_frame_does_not_erase_the_memory(self) -> None:
        board = grid(["...G.."] * 12)
        tr = PlayerTracker()
        tr.settled, tr._hidden[3] = board, B
        blank = [row[:] for row in board]
        blank[1][3] = E
        tr._apply_hidden(blank)
        self.assertEqual(tr._apply_hidden(board)[0][3], B)
        tr.chain_active = True  # 連鎖中は本当に落ちる
        tr._apply_hidden(blank)
        self.assertEqual(tr._hidden[3], E)

    def test_flash_board_is_corrected_by_the_placement(self) -> None:
        # turn=15: 点滅の直前の盤面で3個読み落とし、3連鎖 1,180点を 1連鎖 40点と再現した
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        tr = PlayerTracker()
        tr.settled = top_down(["......", "....Y.", "....B.", "....##", "....GP", "....GY", "...BGY", "..YYBB", "..##B#", "GG#PGG", "P#G#GB", "###YYB", "##BPPB"])
        tr.current_pair, tr.settling = (P, G), False
        tr.set_placement_hint((P, G), {(5, 3): G, (4, 3): P})
        placed = [row[:] for row in tr.settled]
        placed[5][3], placed[4][3] = G, P
        seen = [row[:] for row in placed]
        seen[1][4] = seen[2][4] = seen[4][5] = E
        self.assertEqual(tr._correct_by_placement(seen), placed)
        exp = simulate_chain(placed)
        self.assertEqual((exp.steps, exp.score, exp.step_totals), (3, 1180, (40, 540, 1180)))  # ゲームの点数表示と同じ
        # 別の列に置いた時(足りない列と余る列がある)は直さない
        other = [row[:] for row in tr.settled]
        other[8][0], other[7][0] = G, P
        self.assertIs(tr._correct_by_placement(other), other)

    def test_next2_misread_during_a_chain_is_not_a_spawn(self) -> None:
        # turn=25: 再現6連鎖の2段目の後、ネクネクの(紫, 赤)を一瞬(紫, 黄)と読んで出現とし、連鎖を 2連鎖 360点で区切った
        from types import SimpleNamespace

        tr = PlayerTracker()
        tr.turn, tr.current_pair, tr.next1, tr.next2 = 25, (G, R), (P, R), (P, R)
        tr.chain_active, tr.chain_steps, tr.chain_expected = True, 1, SimpleNamespace(steps=6)
        board = grid([])
        t = 10.0
        for n2, seconds in (((P, Y), 0.2), ((P, R), 0.2)):
            for _ in range(int(seconds / 0.03)):
                t += 0.03
                tr._update_next(Snapshot(t, board, (P, R), n2, 0), [])
        self.assertEqual(tr.turn, 25)
        for _ in range(25):  # 続けて見えれば出現にする
            t += 0.03
            tr._update_next(Snapshot(t, board, (P, R), (P, Y), 0), [])
        self.assertEqual(tr.turn, 26)

    def test_one_unread_cell_does_not_cut_the_column(self) -> None:
        # 2026-12-24 turn=53: 消える赤5個の隣のおじゃま1マスが読めず、その上の5個も浮いているとして外れて 41個が35個になった。
        # 6連鎖を 1連鎖 100点と再現した
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        tr = PlayerTracker()
        tr.settled = top_down(["......", "....PB", "....YY", "....BR", "....R#", "..R.##", "..PR#P", "..PYRP", "..RBYY", "..PP#P", "..P#BB", "..R#YB", "..RRBP"])
        tr.current_pair, tr.settling = (R, R), False
        tr.set_placement_hint((R, R), {(12, 1): R, (11, 1): R})
        placed = [row[:] for row in tr.settled]
        placed[12][1] = placed[11][1] = R
        seen = [row[:] for row in placed]
        seen[11][3] = E
        seen = settle_cells(seen)
        self.assertEqual((count_puyos(placed), count_puyos(seen)), (41, 35))
        self.assertEqual(simulate_chain(seen).score, 100)
        self.assertEqual(tr._correct_by_placement(seen), placed)
        self.assertEqual(simulate_chain(placed).step_totals, (100, 420, 1060, 2340, 5640, 10540))
        # 5列とも途切れている時は、読み落としとはみなさない
        floor = [[E] * COLS for _ in range(ROWS - 1)] + [placed[12][:]]
        self.assertIs(tr._correct_by_placement(floor), floor)

    def test_hidden_puyo_is_remembered_after_the_take_in(self) -> None:
        # 2026-12-24 turn=47〜49: (青, 青)の上の青が13段目に入った。取り込んだ盤面には入ったが記憶に入らず、次の手で消えた
        base = top_down(["......", "......", ".....Y", ".....R", ".....#", "....##", "....#P", "...YRP", "...BYY", "...P#P", "..P#BB", "..R#YB", "..RRBP"])
        f = Feeder()
        f.begin(base, (B, B), (B, R), (P, R))
        f.feed(base, (B, R), (P, R), frames=3)
        f.tracker.set_placement_hint((B, B), {(1, 5): B, (0, 5): B})
        board = [row[:] for row in base]
        board[1][5] = B  # 13段目の青は画面に見えない
        f.feed(board, (B, R), (P, R), frames=3)
        f.feed(board, (P, R), (P, P), frames=6)
        self.assertEqual(f.tracker.settled[0][5], B)
        self.assertEqual(f.tracker._hidden[5], B)
        f.tracker.set_placement_hint((B, R), {(4, 4): R, (3, 4): B})
        board[4][4], board[3][4] = R, B
        f.feed(board, (P, R), (P, P), frames=3)
        f.feed(board, (P, P), (R, R), frames=20)
        self.assertEqual(f.tracker.settled[0][5], B, "次の手の取り込みで13段目の青を忘れた")
        self.assertIn("puyos=32 (simple)", [e.detail for e in f.events if e.kind == "turn_ready"][-1])


class TestCarry(unittest.TestCase):
    """攻撃の端数点"""

    def test_drop_rows(self) -> None:
        from uedock.games.puyo.engine.tracker import placement_drop_rows

        empty = grid([])
        # 空の盤面の1列目に縦置き: 12段落ちる
        self.assertEqual(placement_drop_rows(empty, grid(["R.....", "R....."])), 12)
        # 2段の列(1列目)と1段の列(2列目)にまたがる横置き: 低い方(2列目、段1)に着地して 11段
        before = grid(["RY....", "R....."])
        self.assertEqual(placement_drop_rows(before, grid(["RY....", "RGG..."])), 11)
        # おじゃまだけ増えた・色ぷよが2個でない時は数えない
        self.assertIsNone(placement_drop_rows(before, grid(["RY....", "R#...."])))
        self.assertIsNone(placement_drop_rows(empty, grid(["RRR..."])))

    def test_carry_after_chain(self) -> None:
        from uedock.games.puyo.engine.tracker import carry_after_chain

        # 端数 50点 + 引き金の落下 10段 + 連鎖 1440点 = 1500点 → 21個、余り 30点
        self.assertEqual(carry_after_chain(50, 10, 1440), 30)
        # 連鎖の点が分からない時は 0
        self.assertEqual(carry_after_chain(50, 10, None), 0)
        # マージンタイムで1個 25点の時は 25点の余り(1500点 → 60個、余り 0点)
        self.assertEqual(carry_after_chain(50, 10, 1440, 25), 0)

    def test_margin_target_point(self) -> None:
        from uedock.games.puyo.engine.margin_time import margin_target_point

        self.assertEqual([margin_target_point(s) for s in (0, 95.9, 96, 111, 112, 128, 255, 256, 400)], [70, 70, 52, 52, 34, 25, 2, 1, 1])


class ChainScoreTest(unittest.TestCase):
    """連鎖の終わりの点数の確定。"""

    def _end_chain(self, observed_steps: int, after: list[list[str]]):
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        f = Feeder()
        before = grid(["RRRR..", "YGBY.."])  # 赤4個の1連鎖(その上の4個が落ちる。grid は下の段から)
        f.begin(before, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_before = before
        tr.chain_expected = simulate_chain(before)
        tr.chain_steps = observed_steps
        events: list = []
        tr._take_in(Snapshot(f.t, after, (G, G), (P, R), 0), after, events, "stable")
        return tr, next(e for e in events if e.kind == "chain_end")

    def test_reproduction_kept_when_board_matches_despite_extra_observed_step(self) -> None:
        # 再現は1連鎖で連鎖後の盤面も一致したが、消えた組の上で浮いたぷよの落下中に数が減って見え、
        # 観測が2段と数えて点数を捨てていた。盤面が再現どおりなら観測の段数より再現を採る
        tr, end = self._end_chain(observed_steps=2, after=grid(["YGBY.."]))
        self.assertEqual(tr.chain_steps, 1)
        self.assertEqual(tr.chain_score, 40)
        self.assertIn("(再現)", end.detail)
        # 次の組ぷよが乗っていても同じ
        tr, end = self._end_chain(observed_steps=2, after=grid(["YGBY..", "G....."]))
        self.assertEqual(tr.chain_score, 40)

    def test_gave_up_event_records_expected_and_seen_boards(self) -> None:
        # 型B の調査用: 再現を待ち切って捨てる時に、再現の結果と見えている盤面を残す
        from uedock.games.puyo.engine.chain_sim import simulate_chain

        f = Feeder()
        rest = grid(["RYGB.."])  # 再現どおりなら全部消えるはずだが、減らないまま
        f.begin(rest, (R, Y), (G, G), (P, R))
        tr = f.tracker
        tr.chain_active, tr.settling = True, True
        tr.chain_expected = simulate_chain(grid(["RRRR.."]))
        tr._settled_count = count_puyos(rest)
        tr._chain_last_change_t = f.t
        f.feed(rest, (G, G), (P, R), seconds=4.5)
        event = next(e for e in f.events if e.kind == "chain_expected_gave_up")
        self.assertIn("再現 1連鎖 40点", event.detail)
        self.assertIn("見えている盤面", event.detail)
        self.assertIsNone(tr.chain_expected)

    def test_reproduction_dropped_when_board_differs(self) -> None:
        # 連鎖後の盤面が再現と違い、観測の段数の方が多い(本当に続きの連鎖があった)時は、これまでどおり点数を出さない
        tr, end = self._end_chain(observed_steps=2, after=grid(["Y.BY.."]))
        self.assertEqual(tr.chain_score, 0)
        self.assertEqual(tr.chain_steps, 2)
        self.assertNotIn("(再現)", end.detail)


class TaughtFlashTest(unittest.TestCase):
    """教わった手がある時の、点滅から復元する発火直前の盤面。盤面はどれも 2027-01-01 の実機の物。"""

    def fire(self, before: list[str], hand: dict, pair: tuple, seen: list[list[str]], taught: bool = True) -> PlayerTracker:
        """before(下の段から)に hand を置いた後、seen の順に盤面を読む。"""
        f = Feeder()
        f.begin(grid(before), pair, (B, P), (Y, B))
        tr = f.tracker
        tr.set_placement_hint(pair, hand)
        tr.placement_taught = True
        tr.taught_hidden = {c: color for (r, c), color in hand.items() if r == 0}
        if taught:
            board = grid(before)
            for (r, c), color in hand.items():
                board[r][c] = color
            tr.taught_board = board
        for rows in seen:
            f.feed(grid(rows), (B, P), (Y, B))
        self.assertIn("chain_start", f.kinds())
        return tr

    LOW = ["BB.YYY", "...RRR", "...PPB", "...BRR", "...YPR", "...RYP", "...BYP", "...BRP", "...YYR", "...Y.."]
    LOW_HAND = {(12, 2): R, (11, 2): R}

    def low(self, falling: list[str], after: list[str]) -> PlayerTracker:
        return self.fire(self.LOW, self.LOW_HAND, (R, R), [falling, after])

    def test_a_trail_of_the_falling_pair_is_not_counted(self) -> None:
        """落ちる途中の赤の残像と、降っていないおじゃまを、発火直前の盤面に入れない(1連鎖 100点を 180点と出した)。"""
        rest = self.LOW[3:8]
        falling = ["BBRYYY", "..RRRR", "..RPPB", *rest, "...##R", "...##.", "...##."]
        tr = self.low(falling, ["BBRYYY", "..RRRR", "...PPB", *rest, ".....R"])
        self.assertEqual((tr.chain_expected.steps, tr.chain_expected.score), (1, 100))

    def test_garbage_next_to_the_group_is_kept(self) -> None:
        """消える組の隣のおじゃまは、本当に消えたのかもしれないので、演出とみなさない。離れたおじゃまは演出とみなす。"""
        tr = PlayerTracker()
        taught = grid(["BBRYYY", "..RRRR", *self.LOW[2:]])
        board = grid(["BBRYYY", "..RRRR", "..#PPB", *self.LOW[3:9], "#..Y.."])
        seen = tr._without_effects(board, grid(["BB.YYY"]), taught)
        self.assertEqual((seen[10][2], seen[3][0]), (GB, E))

    HIGH = ["BBBRRR", "YYRBPP", "BBRBRY", "RYRYRP", "RYPYYP", "RBPRBR", "PPYRBR", "RPRBRB", "BYYPPB", "BPYRRB", "YYBPBP", "RB.BBR", "BY..PR"]

    def test_the_mate_of_a_hidden_puyo_is_in_the_spawn_cell(self) -> None:
        """13段目の青だけを教わった。もう1個は読めない出現位置に入り、6個消えた(0連鎖と再現し、180点を出せなかった)。"""
        # 演出で、1列目の一番上がおじゃまに読め、消えた6個のうち2列目の青がまだ見えている
        visible = [*self.HIGH[:11], "#B.BBR"]
        popped = [*self.HIGH[:10], "YYBP.P", ".B...R"]
        tr = self.fire(self.HIGH, {(0, 3): B}, (B, B), [visible, popped])
        self.assertEqual((tr.chain_expected.steps, tr.chain_expected.score), (1, 180))


if __name__ == "__main__":
    unittest.main()

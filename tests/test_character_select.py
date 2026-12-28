"""キャラクターセレクト画面の 2P のカーソルの読み取りと、キャラクターの選択(uedock/character_select.py)のテスト。"""

from __future__ import annotations

import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import tests.config_isolation as isolation
from tests.test_virtual_controller import Env
from uedock import character_select as cs
from uedock import virtual_controller as vc

YELLOW, RED, WHITE, BLUE = (60, 225, 255), (70, 30, 200), (255, 255, 255), (200, 110, 10)


def draw(p2=None, p1=None, size=(1920, 1080)) -> np.ndarray:  # noqa: ANN001
    """カーソルの枠と札だけを描いた画面。"""
    img = np.full((1080, 1920, 3), (120, 200, 160), np.uint8)
    for cell, label_x, color in ((p1, 4, BLUE), (p2, 40, RED)):
        if cell is None:
            continue
        x = round(cs.ORIGIN[0] + cs.PITCH[0] * cell[1])
        y = round(cs.ORIGIN[1] + cs.PITCH[1] * cell[0])
        cv2.rectangle(img, (x, y), (x + 160, y + 87), YELLOW, 8)  # 下の辺は実機で約83〜91
    for cell, label_x, color in ((p1, 4, BLUE), (p2, 40, RED)):
        if cell is None:
            continue
        x = round(cs.ORIGIN[0] + cs.PITCH[0] * cell[1]) + label_x
        y = round(cs.ORIGIN[1] + cs.PITCH[1] * cell[0])
        cv2.rectangle(img, (x, y - 11), (x + 40, y + 16), color, -1)
        cv2.rectangle(img, (x + 8, y - 5), (x + 30, y + 10), WHITE, -1)
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


class TestFindCursor(unittest.TestCase):
    def test_every_cell(self) -> None:
        for row in range(cs.ROWS):
            for col in range(cs.COLS):
                self.assertEqual(cs.find_cursor(draw((row, col), (1, 7))), (row, col))

    def test_sizes(self) -> None:
        for size in ((1280, 720), (2560, 1440), (3840, 2160)):
            self.assertEqual(cs.find_cursor(draw((1, 3), (0, 0), size)), (1, 3), size)

    def test_none(self) -> None:
        self.assertIsNone(cs.find_cursor(draw(None, (1, 7))))  # 1P だけ
        self.assertIsNone(cs.find_cursor(draw()))
        self.assertIsNone(cs.find_cursor(np.zeros((1080, 1920, 3), np.uint8)))

    def test_pale_frame(self) -> None:
        """2P の枠が光って白に近い瞬間の、実機の画面。2P はゼット。"""
        path = Path(__file__).parent / "fixtures" / "zed_normal.png"
        if not path.exists():
            self.skipTest("実機の画像が無い")
        self.assertEqual(cs.find_cursor(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)), cs.CHARACTERS["ゼット"])

    def test_real_screen(self) -> None:
        """実機の画面(リポジトリには入れない)。1P はレムレス、2P はティ。"""
        path = Path(__file__).parent / "fixtures" / "character_select.png"
        if not path.exists():
            self.skipTest("実機の画像が無い")
        self.assertEqual(cs.find_cursor(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)), (0, 5))


def draw_style(style: str | None, glow=YELLOW, size=(1920, 1080)) -> np.ndarray:  # noqa: ANN001
    """ぷよぷよ・テトリスの選択だけを描いた画面。style は黄色い縁を付ける方。"""
    img = draw((1, 3), (0, 6))
    cv2.rectangle(img, (975, 228), (1820, 570), (100, 100, 100), -1)
    if style == cs.STYLE_PUYO:
        cv2.circle(img, (1233, 347), 68, glow, -1)
    cv2.circle(img, (1233, 347), 58, (20, 210, 40), -1)
    if style == cs.STYLE_TETRIS:
        cv2.rectangle(img, (1478, 290), (1632, 405), glow, -1)
    cv2.rectangle(img, (1486, 298), (1624, 397), (230, 80, 170), -1)
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


class TestFindStyle(unittest.TestCase):
    def test_art_over_the_corner(self) -> None:
        """キャラクターの絵が枠の左上に重なっていても読める。1か所が明るくてもよい(マウスの矢印など)。"""
        img = draw_style("tetris")
        cv2.rectangle(img, (985, 240), (1060, 400), (20, 50, 95), -1)
        self.assertEqual(cs.find_style(img), "tetris")
        cv2.rectangle(img, (1700, 370), (1760, 420), WHITE, -1)
        self.assertEqual(cs.find_style(img), "tetris")

    def test_both(self) -> None:
        for style in cs.STYLES:
            for size in ((1280, 720), (1920, 1080), (2560, 1440)):
                for glow in (YELLOW, (190, 244, 255)):  # 光って薄くなった黄色も
                    self.assertEqual(cs.find_style(draw_style(style, glow, size)), style)

    def test_none(self) -> None:
        self.assertIsNone(cs.find_style(draw((1, 3), (1, 7))))
        self.assertIsNone(cs.find_style(draw_style(None)))
        self.assertIsNone(cs.find_style(np.zeros((1080, 1920, 3), np.uint8)))

    def test_real_screen(self) -> None:
        folder = Path(__file__).parent / "fixtures"
        for name, want in (("style_select_puyo.png", "puyo"), ("character_select.png", None)):
            if not (folder / name).exists():
                self.skipTest("実機の画像が無い")
            img = cv2.imdecode(np.fromfile(folder / name, np.uint8), cv2.IMREAD_COLOR)
            for h in (720, 1080, 2160):
                self.assertEqual(cs.find_style(cv2.resize(img, (h * 16 // 9, h))), want, (name, h))


class TestFindControl(unittest.TestCase):
    def test_real_screens(self) -> None:
        """実機の3つの画面を、互いに取り違えない。"""
        folder = Path(__file__).parent / "fixtures"
        # zed_*.png はゼット(腕が枠の左上に重なる)。style・control は実機の画面を暗くしてアイコンを重ねたもの
        for name, style, control in (("control_select.png", None, True), ("style_select_puyo.png", "puyo", None),
                                     ("character_select.png", None, None), ("zed_normal.png", None, None),
                                     ("zed_style.png", "puyo", None), ("zed_control.png", None, True)):
            if not (folder / name).exists():
                self.skipTest("実機の画像が無い")
            img = cv2.imdecode(np.fromfile(folder / name, np.uint8), cv2.IMREAD_COLOR)
            for h in (720, 1080, 1440, 2160):
                sized = cv2.resize(img, (h * 16 // 9, h))
                self.assertEqual((cs.find_style(sized), cs.find_control(sized)), (style, control), (name, h))

    def test_drawn(self) -> None:
        img = draw_style("puyo")
        self.assertIsNone(cs.find_control(img))
        cv2.rectangle(img, (1184, 362), (1606, 419), (40, 150, 250), -1)
        self.assertTrue(cs.find_control(img))


class FakeGame:
    """十字キーで動くカーソル。drop 回だけ入力を取りこぼす。"""

    def __init__(self, cell, drop: int = 0) -> None:  # noqa: ANN001
        self.cell, self.drop, self.taps, self.now = cell, drop, [], 0.0
        self.decided = None
        self.style = None  # 選択が出ている時の、選ばれている方
        self.last_style = "puyo"  # 前回の選択
        self.style_decided = None
        self.stuck = False  # 決定しても選択が消えない
        self.control = None  # 操作方法の選択が出ているか
        self.control_taps: list[str] = []

    def tap(self, button: str) -> None:
        self.taps.append(button)
        if self.drop:
            self.drop -= 1
            return
        if self.control:
            self.control_taps.append(button)
            self.control = None
            return
        if self.style is not None:
            if button == "A":
                self.style_decided = self.style
                self.style = self.style if self.stuck else None
                self.control = None if self.stuck else True
            else:
                self.style = {"LEFT": "puyo", "RIGHT": "tetris"}[button]
            return
        if button == "A":
            self.decided = self.cell
            self.style = self.last_style
            return
        dr, dc = {"UP": (-1, 0), "DOWN": (1, 0), "LEFT": (0, -1), "RIGHT": (0, 1)}[button]
        self.cell = (self.cell[0] + dr, self.cell[1] + dc)

    def run(self, target, **kw) -> None:  # noqa: ANN001, ANN003
        def sleep(s: float) -> None:
            self.now += s

        cs.move_and_decide(target, lambda: self.cell, self.tap, sleep=sleep, clock=lambda: self.now,
                           read_style=lambda: self.style, read_control=lambda: self.control, **kw)


class TestMove(unittest.TestCase):
    def test_from_tee_to_witch(self) -> None:
        game = FakeGame((0, 5))
        game.run(cs.CHARACTERS["ウィッチ"])
        self.assertEqual(sorted(game.taps), ["A", "DOWN", "LEFT", "LEFT"])
        self.assertEqual(game.decided, (1, 3))

    def test_from_anywhere_with_drop(self) -> None:
        for start in ((0, 0), (3, 9), (1, 3)):
            game = FakeGame(start, drop=0 if start == (1, 3) else 2)
            game.run((1, 3))
            self.assertEqual(game.decided, (1, 3))
            self.assertEqual(game.taps.count("A"), 1)

    def test_stops_without_deciding(self) -> None:
        game = FakeGame((0, 5), drop=99)  # 動かない
        with self.assertRaises(cs.CharacterSelectError):
            game.run((1, 3))
        self.assertEqual(len(game.taps), cs.MAX_MISSES)
        self.assertNotIn("A", game.taps)
        for game, kw in ((FakeGame(None), {}), (FakeGame((1, 3)), {"cancelled": lambda: True})):  # 読めない・中止
            with self.assertRaises(cs.CharacterSelectError):
                game.run((1, 3), **kw)
            self.assertEqual(game.taps, [])

    def test_style(self) -> None:
        """前回どちらを選んでいても、目的の方で決定する。"""
        for last in cs.STYLES:
            for want in cs.STYLES:
                game = FakeGame((0, 5))
                game.last_style = last
                game.run((1, 3), style=want)
                self.assertEqual((game.decided, game.style_decided), ((1, 3), want))
                self.assertEqual(game.taps.count("A"), 3)
                self.assertEqual(game.control_taps, ["A"])  # 操作方法は変えない

    def test_style_already_shown(self) -> None:
        game = FakeGame((1, 3))
        game.style = "puyo"
        game.run((1, 3), style="tetris")
        self.assertEqual(game.taps, ["RIGHT", "A", "A"])

    def test_control_already_shown(self) -> None:
        game = FakeGame((1, 3))
        game.control = True
        game.run((1, 3), style="tetris")
        self.assertEqual(game.taps, ["A"])

    def test_style_not_shown_or_stuck(self) -> None:
        game = FakeGame((1, 3))
        game.last_style = None  # 選択が出ない
        with self.assertRaises(cs.CharacterSelectError):
            game.run((1, 3), style="tetris")
        self.assertEqual(game.taps, ["A"])
        game = FakeGame((1, 3))
        game.stuck = True
        with self.assertRaises(cs.CharacterSelectError):
            game.run((1, 3), style="puyo")
        self.assertEqual(game.taps, ["A", "A"])  # 押し直さない


class TestEngines(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def test_default_character(self) -> None:
        for name, want in (("KasugAI", "レムレス"), ("YamaNEKO", "レムレス"), ("cold-clear-2", "ウィッチ"),
                           ("Cold Clear 2", "ウィッチ"), ("CC2", "ウィッチ"), ("ama", None), ("", None)):
            self.assertEqual(cs.default_character(name), want, name)

    def test_labels(self) -> None:
        """全部のマスに名前が1つずつある。"""
        self.assertEqual(len(set(cs.CHARACTERS.values())), len(cs.CHARACTERS))
        every = {(r, c) for r in range(cs.ROWS) for c in range(cs.COLS)}
        self.assertEqual(set(cs.CHARACTERS.values()), every)
        self.assertEqual(cs.character_label((3, 9)), "ローザッテ(4-10)")
        self.assertEqual(cs.character_label((2, 1)), "マール(3-2)")

    def test_saved_per_engine(self) -> None:
        self.assertEqual(cs.character_for("tetris", "cold-clear-2"), (1, 3))  # 既定
        cs.save_character("tetris", "cold-clear-2", (3, 9))
        cs.save_character("puyo", "ama", (0, 1))
        cs.save_character("tetris", "KasugAI", None)  # 「決めない」は既定に戻さない
        self.assertEqual(cs.character_for("tetris", "cold-clear-2"), (3, 9))
        self.assertEqual(cs.character_for("puyo", "ama"), (0, 1))
        self.assertIsNone(cs.character_for("tetris", "KasugAI"))
        cs.settings_path().write_text('{"tetris/cold-clear-2": [9, 9]}', encoding="utf-8")  # 壊れた値は既定
        self.assertEqual(cs.character_for("tetris", "cold-clear-2"), (1, 3))

    def test_side_box(self) -> None:
        """2P の思考エンジンの右で選べて、思考エンジンごとに残る。"""
        from PySide6 import QtWidgets

        from uedock.game_mode import all_modes
        from uedock.engine_registry import EngineEntry, Registry, SideSelection
        from uedock.plugin_loader import PluginManager
        from uedock.ui.main_window import SideBox

        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        plugins = PluginManager.load(Path(__file__).resolve().parent.parent / "plugins")
        registry = Registry([EngineEntry("tetris", "cold-clear-2", "a.exe"), EngineEntry("tetris", "other", "b.exe")])
        selection = SideSelection(games={"1p": "tetris", "2p": "tetris"}, engines={"2p": {"tetris": "cold-clear-2"}})
        box = SideBox("2p")
        box.load(all_modes(plugins), selection, registry, plugins)
        self.assertFalse(box.character_box.isHidden())
        self.assertIn("ウィッチ", box.character_combo.currentText())
        box.engine_combo.setCurrentIndex(box.engine_combo.findData("other"))
        self.assertEqual(box.character_combo.currentIndex(), 0)
        box.character_combo.setCurrentIndex(2)
        box.character_combo.activated.emit(2)
        self.assertEqual(cs.character_for("tetris", "other"), (0, 1))
        box.engine_combo.setCurrentIndex(box.engine_combo.findData("cold-clear-2"))
        self.assertIn("ウィッチ", box.character_combo.currentText())
        for side, manager in (("1p", plugins), ("2p", PluginManager())):  # 1P・仮想コントローラーが無効
            box = SideBox(side)
            box.load(all_modes(plugins), selection, registry, manager)
            self.assertTrue(box.character_box.isHidden())


class TestBar(unittest.TestCase):
    def setUp(self) -> None:
        import sys

        isolation.reset()
        from PySide6 import QtWidgets

        from uedock.plugin_loader import PluginManager

        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        manager = PluginManager.load(Path(__file__).resolve().parent.parent / "plugins")
        self.ext = next(p for p in manager.plugins if p.id == "virtual_controller").extension()
        self.module = sys.modules["uedock_plugin_virtual_controller"]
        self.env = Env()
        vc.set_hub(self.env.hub)
        self.addCleanup(vc.set_hub, None)

    def _session(self, side: str, engine: str, primary: bool = True):  # noqa: ANN202
        setup = SimpleNamespace(side=side, engine=SimpleNamespace(name=engine))
        return SimpleNamespace(request=SimpleNamespace(sides=(setup,)), add_bar_widget=lambda widget: primary)

    def test_uses_2p_engine(self) -> None:
        self.ext.session_ready("puyo", self._session("1p", "YamaNEKO"))
        self.ext.session_ready("tetris", self._session("2p", "cold-clear-2", primary=False))
        called = []
        with mock.patch.object(cs, "select_character", lambda cell, stop, style: called.append((cell, style))):
            self.ext.bar_controls[0].character_button.click()
            self.ext.picker._thread.join(5)
        self.assertEqual(called, [((1, 3), "tetris")])
        self.ext.stopped(None)
        self.assertIsNone(self.ext.picker.engine)

    def test_b_cancels_and_is_sent(self) -> None:
        """選んでいる途中に B を押すと、選択を中止して、B はゲームへ送る。"""
        self.ext.session_ready("tetris", self._session("2p", "cold-clear-2"))
        controls = self.ext.bar_controls[0]
        told = []
        self.ext.picker.told.connect(told.append)
        capture = mock.MagicMock()
        capture.return_value.__enter__.return_value.grab_bgr.return_value = draw((0, 5))  # 動かないカーソル
        window = SimpleNamespace(region=lambda: None)
        with mock.patch.object(cs, "ScreenCapture", capture), mock.patch.object(cs, "find_game_window", lambda: window):
            controls.character_button.click()
            controls.buttons["B"].pressed.emit()
            self.assertEqual(self.env.pads[0].pressed, {"B"})
            self.ext.picker._thread.join(5)
            self.assertFalse(self.ext.picker._thread.is_alive())
            self.assertEqual(self.env.pads[0].pressed, {"B"})  # 中止しても、押している B は離さない
            controls.buttons["B"].released.emit()
        self.app.processEvents()
        self.assertEqual(told, ["キャラクターの選択を中止しました"])
        self.assertEqual(self.env.pads[0].pressed, set())
        self.assertIsNone(self.env.hub.owner("2p"))
        self.ext.stopped(None)

    def test_unknown_engine_tells(self) -> None:
        self.ext.session_ready("puyo", self._session("2p", "ama"))
        told = []
        self.ext.picker.told.connect(told.append)
        self.ext.bar_controls[0].character_button.click()
        self.assertEqual(len(told), 1)
        self.assertIsNone(self.ext.picker._thread)
        self.ext.stopped(None)

    def test_select_returns_owner(self) -> None:
        """終わったら、借りた権利を元の機能に返す。"""
        self.env.hub.acquire("2p", "other")
        window = SimpleNamespace(region=lambda: None)
        capture = mock.MagicMock()
        capture.return_value.__enter__.return_value.grab_bgr.return_value = draw((1, 3))
        with mock.patch.object(cs, "ScreenCapture", capture), mock.patch.object(cs, "find_game_window", lambda: window):
            cs.select_character((1, 3), threading.Event())
        self.assertEqual(self.env.hub.owner("2p"), "other")
        self.assertEqual(self.env.pads[0].pressed, set())


if __name__ == "__main__":
    unittest.main()

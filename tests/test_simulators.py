"""シミュレーターの登録(移植の段階4)のテスト。ぷよ・テトリス・無限中あけRENを、メイン画面の中で開いて戻る。"""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation  # noqa: E402, F401
from PySide6 import QtCore, QtWidgets  # noqa: E402

from uedock.games import puyo, tetris  # noqa: E402
from uedock.games.puyo.engine.registry import BUILTIN_BOOK, Registry  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)




class RegistrationTest(unittest.TestCase):
    def test_buttons(self) -> None:
        self.assertEqual([e.label for e in puyo.MODE.simulators], ["ぷよのシミュレーター"])
        self.assertEqual([e.label for e in tetris.MODE.simulators], ["テトリスのシミュレーター", "無限中あけREN"])


class EmbeddedTest(unittest.TestCase):
    """どのシミュレーターも、メイン画面の中に切り替えて出す。戻っている間は止まり、開き直すと続きから。"""

    def _main_window(self):  # noqa: ANN202
        from uedock.plugin_loader import PluginManager
        from uedock.ui.main_window import MainWindow

        window = MainWindow(PluginManager([]))
        window._confirm_close = lambda: True  # 確認の窓は出さない(出すかどうかは別の試験で見る)
        self.addCleanup(window.close)
        window.setAttribute(QtCore.Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.show()
        return window

    def _open(self, window, label: str) -> QtWidgets.QWidget:  # noqa: ANN001
        next(b for b in window.simulator_buttons if b.text() == label).click()
        return window.pages.currentWidget()

    def test_every_simulator_opens_inside_and_keeps_the_size(self) -> None:
        from uedock.ui.main_window import INITIAL_SIZE

        window = self._main_window()
        labels = [b.text() for b in window.simulator_buttons]
        self.assertEqual(set(labels), {"ぷよのシミュレーター", "テトリスのシミュレーター", "無限中あけREN"})
        for label in labels:
            with self.subTest(label):
                page = self._open(window, label)
                self.assertIs(page.window(), window, "別の窓で開いている")
                self.assertFalse(page.back_btn.isHidden())
                _app.processEvents()
                self.assertEqual((window.width(), window.height()), INITIAL_SIZE, "窓の大きさが変わった")
                page.back_btn.click()
                self.assertIs(window.pages.currentWidget(), window.home_page)
                self.assertIs(self._open(window, label), page, "作り直している")
                page.back_btn.click()

    def test_asks_before_closing_only_in_a_simulator(self) -> None:
        window = self._main_window()
        page = self._open(window, "テトリスのシミュレーター")
        asked: list[bool] = []

        def answer(value: bool):  # noqa: ANN202
            return lambda: asked.append(value) or value

        window._confirm_close = answer(False)
        self.assertFalse(window.close(), "続けると答えたのに閉じた")
        self.assertEqual(asked, [False])
        self.assertTrue(window.isVisible() and page.isVisible() and page.pad_timer.isActive())
        page.back_btn.click()
        self.assertTrue(window.close())
        self.assertEqual(asked, [False], "メイン画面では尋ねない")
        window.show()
        self._open(window, "テトリスのシミュレーター")
        window._confirm_close = answer(True)
        self.assertTrue(window.close())
        self.assertEqual(asked, [False, True])

    def test_close_question_defaults_to_staying(self) -> None:
        window = self._main_window()
        del window._confirm_close
        seen: list[str] = []

        def press(role):  # noqa: ANN001, ANN202
            def run() -> None:
                box = QtWidgets.QApplication.activeModalWidget()
                seen.append(box.defaultButton().text())
                next(b for b in box.buttons() if box.buttonRole(b) == role).click()
            return run

        for role, expected in ((QtWidgets.QMessageBox.ButtonRole.RejectRole, False),
                               (QtWidgets.QMessageBox.ButtonRole.AcceptRole, True)):
            QtCore.QTimer.singleShot(0, press(role))
            self.assertIs(window._confirm_close(), expected)
        self.assertEqual(seen, ["続ける", "続ける"])

    def test_tetris_pauses_and_continues(self) -> None:
        window = self._main_window()
        page = self._open(window, "テトリスのシミュレーター")
        page.state.hard_drop()
        page.back_btn.click()
        self.assertFalse(page.pad_timer.isActive(), "見ていない間も考えている")
        self.assertIsNone(page.advisor._engine)
        self._open(window, "テトリスのシミュレーター")
        self.assertEqual(len(page.state.history), 1, "開き直したら続きが消えた")
        self.assertTrue(page.pad_timer.isActive())
        window.close()
        self.assertFalse(page.pad_timer.isActive())
        self.assertIsNone(page.advisor._engine, "閉じた後にエンジンが残っている")

    def test_ren_pauses_and_continues(self) -> None:
        window = self._main_window()
        page = self._open(window, "無限中あけREN")
        game = page.game
        page.back_btn.click()
        self.assertFalse(page.timer.isActive())
        self._open(window, "無限中あけREN")
        self.assertIs(page.game, game)
        self.assertTrue(page.timer.isActive())
        window.close()
        self.assertFalse(page.timer.isActive())

    def test_puyo_pauses_and_continues(self) -> None:
        window = self._main_window()
        page = self._open(window, "ぷよのシミュレーター")
        page._perform("drop")
        turn, threads = page.state.turn, list(page.advisors.values())
        self.assertEqual(turn, 1)
        page.back_btn.click()
        self.assertFalse(page._poll_timer.isActive(), "見ていない間もコントローラーを読んでいる")
        self.assertTrue(threads and all(t.isFinished() for t in threads), "見ていない間もエンジンが残っている")
        self._open(window, "ぷよのシミュレーター")
        self.assertEqual(page.state.turn, turn)
        self.assertTrue(page._poll_timer.isActive())
        threads = list(page.advisors.values())
        self.assertTrue(threads and all(t.isRunning() for t in threads))
        window.close()
        self.assertTrue(all(t.isFinished() for t in threads))


class PuyoBookTest(unittest.TestCase):
    """ぷよのシミュレーターの定跡は、1P で選んだ定跡を最初に選んでおく。ここで切り替えられる。"""

    def _window(self, side_books: dict[str, str]):  # noqa: ANN202
        from uedock.games.puyo.simulator.window import SimulatorWindow

        Registry(side_books=side_books).save()
        window = SimulatorWindow()
        self.addCleanup(window.close)
        return window

    def test_follows_1p(self) -> None:
        window = self._window({"1p": BUILTIN_BOOK, "2p": ""})
        self.assertEqual(window.book_combo.currentData(), BUILTIN_BOOK)
        self.assertIsNotNone(window.opening_book)

    def test_none_when_1p_unset(self) -> None:
        window = self._window({"2p": BUILTIN_BOOK})
        self.assertEqual(window.book_combo.currentData(), "")
        self.assertIsNone(window.opening_book)
        self.assertIsNone(window._book_move())

    def test_switch_and_unreadable(self) -> None:
        window = self._window({})
        window.book_combo.setCurrentIndex(window.book_combo.findData(BUILTIN_BOOK))
        self.assertIsNotNone(window.opening_book)
        with patch("uedock.games.puyo.simulator.window._load_book_by_name", return_value=None):
            window.book_combo.setCurrentIndex(0)
            window.book_combo.setCurrentIndex(window.book_combo.findData(BUILTIN_BOOK))
        self.assertIsNone(window.opening_book)
        self.assertFalse(window.book_error.isHidden())


if __name__ == "__main__":
    unittest.main()

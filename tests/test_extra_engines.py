"""「追加エンジン」プラグイン(plugins/extra_engines)のテスト。組み立ては始めた印だけを確かめ、本物の build.bat は動かさない。"""

from __future__ import annotations

import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation as isolation  # noqa: E402
from PySide6 import QtWidgets  # noqa: E402

from uedock import i18n  # noqa: E402
from uedock.engine_registry import SideSelection  # noqa: E402
from uedock.plugin_loader import PluginManager, plugin_dir, save_disabled  # noqa: E402
from uedock.ui import main_window  # noqa: E402
from uedock.ui.main_window import MainWindow  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
SOURCE = Path(__file__).resolve().parent.parent / "plugins" / "extra_engines"
NAMES = {"puyo": ["ghoti", "lys"], "tetris": ["lemon-tea-2"]}


class FakeProcess:
    """build.bat を実行している黒い画面の代わり。"""

    def __init__(self) -> None:
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code


class ExtraEnginesTest(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()
        self.folder = plugin_dir() / "extra_engines"
        # 組み立てる前の姿(配布物と同じ)で始める
        shutil.copytree(SOURCE, self.folder, ignore=shutil.ignore_patterns("upstream", "*.exe", "__pycache__"))
        patcher = patch.object(main_window, "find_game_window", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def exe(self, name: str) -> Path:
        return self.folder / name / f"{name}.exe"

    def make(self):  # noqa: ANN201
        manager = PluginManager.load()
        self.assertEqual(manager.errors, {})
        window = MainWindow(manager)
        self.addCleanup(window.close)
        self.module = sys.modules["uedock_plugin_extra_engines"]
        self.processes: list[FakeProcess] = []

        def start(_engine):  # noqa: ANN001, ANN202
            self.processes.append(FakeProcess())
            return self.processes[-1]

        self.real_start_build = self.module.start_build
        patcher = patch.object(self.module, "start_build", side_effect=start)
        self.start_build = patcher.start()
        self.addCleanup(patcher.stop)
        return window, window.extensions["extra_engines"]

    def dialog(self, ext):  # noqa: ANN001, ANN201
        dialog = self.module.EnginesDialog(ext.builds)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def registry_buttons(self, window) -> list[QtWidgets.QPushButton]:  # noqa: ANN001
        """「エンジンの登録…」を押して開いた画面のうち、組み立ての画面を開くボタン。"""
        found: list[QtWidgets.QPushButton] = []

        def run(dialog) -> int:  # noqa: ANN001
            self.addCleanup(dialog.deleteLater)
            found.extend(b for b in dialog.findChildren(QtWidgets.QPushButton) if b.text() == "公開エンジンを組み立てる…")
            return 0

        with patch.object(main_window.EngineRegistryDialog, "exec", run):
            window.engine_btn.click()
        return found

    @staticmethod
    def listed(window, side: str = "1p") -> list[str]:  # noqa: ANN001
        combo = window.side_boxes[side].engine_combo
        return [combo.itemData(i) for i in range(combo.count())]

    def test_only_built_engines_are_listed(self) -> None:
        manager = PluginManager.load()
        self.assertEqual([p.id for p in manager.plugins], ["extra_engines"])
        self.assertTrue(manager.plugins[0].distributable, "標準プラグインなのに配布物に入らない")
        self.assertEqual((manager.engines("puyo"), manager.engines("tetris")), ([], []))
        for names in NAMES.values():
            for name in names:
                self.exe(name).write_bytes(b"x")
        manager = PluginManager.load()
        self.assertEqual({game: [e.name for e in manager.engines(game)] for game in NAMES}, NAMES)
        self.assertEqual(manager.engines("puyo")[0].args, ("--think-frame", "9"))
        self.assertEqual(manager.engines("puyo")[0].exe, self.exe("ghoti").resolve())

    def test_every_engine_has_its_files(self) -> None:
        self.make()
        for engine in self.module.ENGINES:
            for name in ("build.bat", "build.ps1", "README.md", "LICENSE"):
                self.assertTrue((engine.folder / name).is_file(), f"{engine.name} に {name} が無い")
            guide = self.module.GuideDialog(engine)
            self.addCleanup(guide.deleteLater)
            self.assertIn("組み立てる", guide.text.toPlainText())

    def test_opened_from_the_registry_dialog(self) -> None:
        window, _ext = self.make()
        shown = [b.text() for b in window.findChildren(QtWidgets.QPushButton)]
        self.assertNotIn("追加エンジン…", shown, "メイン画面にも入口が残っている")
        (button,) = self.registry_buttons(window)
        self.exe("lys").write_bytes(b"x")
        opened: list = []
        with patch.object(self.module.EnginesDialog, "exec", lambda dialog: opened.append(dialog.parent())):
            button.click()
        self.assertEqual(opened, [button.window()])
        self.assertIn("lys", self.listed(window), "開いた時に、組み立ててあるエンジンを見つけていない")

    def test_build_from_dialog_lists_engine_without_restart(self) -> None:
        window, ext = self.make()
        self.assertNotIn("lys", self.listed(window))
        dialog = self.dialog(ext)
        row = dialog.rows["lys"]
        self.assertEqual((row.status.text(), row.build_btn.text()), ("まだ組み立てていません", "組み立てる"))
        row.build_btn.click()
        self.start_build.assert_called_once_with(row.engine)
        self.assertFalse(row.build_btn.isEnabled(), "組み立てている間に、もう一度押せる")
        self.assertIn("組み立てています", row.status.text())
        self.assertTrue(dialog.rows["ghoti"].build_btn.isEnabled())
        ext.builds.poll()
        self.assertTrue(ext.builds.is_running(row.engine), "終わっていないのに終わったとみなした")
        # 組み立て終わって、黒い画面を閉じた
        self.exe("lys").write_bytes(b"x")
        self.processes[0].code = 0
        ext.builds.poll()
        self.assertEqual((row.status.text(), row.build_btn.text(), row.build_btn.isEnabled()), ("使えます", "組み立て直す", True))
        self.assertIn("lys", self.listed(window))
        self.assertEqual(window.side_boxes["1p"].engine(), "YamaNEKO", "選んでいたエンジンが変わった")

    def test_failed_build_says_so(self) -> None:
        window, ext = self.make()
        dialog = self.dialog(ext)
        row = dialog.rows["ghoti"]
        row.build_btn.click()
        self.processes[0].code = 0  # 黒い画面は、失敗しても最後のキー待ちの後にふつうに終わる
        ext.builds.poll()
        self.assertIn("組み立てられませんでした", row.status.text())
        self.assertNotIn("ghoti", self.listed(window))
        # もう一度押すと、失敗の表示は消える
        row.build_btn.click()
        self.assertIn("組み立てています", row.status.text())

    def test_failed_rebuild_keeps_old_engine(self) -> None:
        self.exe("lys").write_bytes(b"x")
        window, ext = self.make()
        dialog = self.dialog(ext)
        dialog.rows["lys"].build_btn.click()
        self.processes[0].code = 0
        ext.builds.poll()
        self.assertIn("前に組み立てたものを使います", dialog.rows["lys"].status.text())
        self.assertIn("lys", self.listed(window))

    def test_build_that_cannot_start(self) -> None:
        _window, ext = self.make()
        self.start_build.side_effect = OSError("起動できない")
        dialog = self.dialog(ext)
        with patch.object(QtWidgets.QMessageBox, "warning") as warning:
            dialog.rows["lys"].build_btn.click()
        self.assertEqual(warning.call_args.args[2], "起動できない")
        self.assertTrue(dialog.rows["lys"].build_btn.isEnabled())

    def test_list_waits_until_assist_stops(self) -> None:
        window, ext = self.make()
        self.exe("lys").write_bytes(b"x")
        with patch.object(window, "assist_running", return_value=True):
            ext._list_engines()
            self.assertNotIn("lys", self.listed(window), "支援モードの間に一覧を作り直した")
        ext.stopped(window)
        QtWidgets.QApplication.processEvents()
        self.assertIn("lys", self.listed(window))

    def test_selected_engine_comes_back(self) -> None:
        """前の版で選んでいたエンジンは、組み立て直すまで同梱のものになり、組み立てると選んだものに戻る。"""
        selection = SideSelection(games={"1p": "puyo"})
        selection.set_engine("1p", "puyo", "lys")
        selection.save()
        window, ext = self.make()
        self.assertEqual(window.side_boxes["1p"].engine(), "YamaNEKO")
        self.exe("lys").write_bytes(b"x")
        ext._list_engines()
        self.assertEqual(window.side_boxes["1p"].engine(), "lys")

    def test_disabled_plugin_hides_button_and_engines(self) -> None:
        self.exe("lys").write_bytes(b"x")
        save_disabled({"extra_engines"})
        window, _ext = self.make()
        self.assertEqual(self.registry_buttons(window), [])
        self.assertNotIn("lys", self.listed(window))

    def test_build_command_keeps_odd_folder_names(self) -> None:
        """空白や & の入ったフォルダでも、その build.bat を実行する。"""
        self.make()
        folder = isolation.ROOT / "a & b (c)" / "bot"
        folder.mkdir(parents=True)
        (folder / "build.bat").write_text("@echo off\r\necho ok> made.txt\r\n", encoding="ascii")

        class Engine:
            pass

        engine = Engine()
        engine.folder = folder
        with patch.object(self.module.subprocess, "CREATE_NEW_CONSOLE", self.module.subprocess.CREATE_NO_WINDOW):
            self.assertEqual(self.real_start_build(engine).wait(20), 0)
        self.assertTrue((folder / "made.txt").exists(), "build.bat が動いていない")

    def test_english_covers_every_text(self) -> None:
        """画面の文言に、訳し忘れが無い。"""
        window, ext = self.make()
        (button,) = self.registry_buttons(window)
        shutil.copytree(SOURCE.parent / "english", plugin_dir() / "english", ignore=shutil.ignore_patterns("__pycache__"))
        catalog = PluginManager.load().languages()["en"].catalog
        self.addCleanup(i18n.set_language, i18n.JA)
        texts = [button.text(), button.toolTip(), "組み立てられません", *(p.name for p in PluginManager.load().plugins[1:])]
        dialog = self.dialog(ext)
        for names in NAMES.values():
            dialog.rows[names[0]].build_btn.click()
            self.exe(names[0]).write_bytes(b"x")
            texts.append(dialog.rows[names[0]].status.text())
        for process in self.processes:
            process.code = 0
        ext.builds.poll()
        texts.append(dialog.windowTitle())
        for widget in dialog.findChildren(QtWidgets.QWidget):
            for getter in ("text", "title", "toolTip"):
                if hasattr(widget, getter):
                    texts.append(getattr(widget, getter)())
        texts += [p.description for p in PluginManager.load().plugins]
        i18n.set_language("en", catalog, True)
        japanese = {t for t in texts if i18n._JAPANESE.search(i18n.tr(t))}
        self.assertEqual(japanese, set())


if __name__ == "__main__":
    unittest.main()

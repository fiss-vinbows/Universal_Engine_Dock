"""新しい版の確認(uedock/update_check.py)と、その表示のテスト。通信はしない。"""

from __future__ import annotations

import io
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation as isolation  # noqa: E402
from PySide6 import QtWidgets  # noqa: E402

from uedock import update_check  # noqa: E402
from uedock.plugin_loader import PluginManager  # noqa: E402
from uedock.ui import about_dialog, main_window  # noqa: E402
from uedock.version import RELEASES_URL, VERSION  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


class UpdateCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def run_checker(self, fetch) -> list[str]:  # noqa: ANN001
        checker = update_check.UpdateChecker(fetch=fetch)
        found: list[str] = []
        checker.found.connect(found.append)
        checker.start()
        if checker._thread is not None:
            checker._thread.join(5)
        _app.processEvents()
        return found

    def test_compare(self) -> None:
        self.assertEqual(update_check.newer_version("v0.10.0", "0.9.9"), "0.10.0")  # 文字の順ではなく数で比べる
        for latest in ("v0.2.0", "v0.1.9", "latest", "", None, "v1.0.0<b>"):
            self.assertIsNone(update_check.newer_version(latest, "0.2.0"), latest)

    def test_fetch_reads_the_tag(self) -> None:
        with patch.object(update_check.urllib.request, "urlopen", return_value=io.BytesIO(b'{"tag_name": "v1.2.3"}')) as opened:
            self.assertEqual(update_check.fetch_latest(), "v1.2.3")
        self.assertEqual(opened.call_args.args[0].full_url,
                         "https://api.github.com/repos/fiss-vinbows/Universal_Engine_Dock/releases/latest")
        with patch.object(update_check.urllib.request, "urlopen", return_value=io.BytesIO(b'{"tag_name": "nightly"}')):
            self.assertRaises(ValueError, update_check.fetch_latest)

    def test_found_and_once_a_day(self) -> None:
        calls: list[int] = []

        def fetch() -> str:
            calls.append(1)
            return "v999.0.0"

        self.assertEqual(self.run_checker(fetch), ["999.0.0"])
        self.assertEqual(self.run_checker(fetch), ["999.0.0"], "同じ日の2回目の起動で知らせが消えた")
        self.assertEqual(len(calls), 1, "1日に2回通信した")
        path = update_check.settings_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        for checked in (time.time() - update_check.CHECK_INTERVAL_S - 1, time.time() + 9999, "x"):
            path.write_text(json.dumps(data | {"checked_at": checked}), encoding="utf-8")
            calls.clear()
            self.run_checker(fetch)
            self.assertEqual(len(calls), 1, checked)

    def test_same_version_is_silent(self) -> None:
        self.assertEqual(self.run_checker(lambda: f"v{VERSION}"), [])

    def test_failure_is_silent_and_retried(self) -> None:
        def fail() -> str:
            raise OSError("つながらない")

        self.assertEqual(self.run_checker(fail), [])
        self.assertEqual(self.run_checker(lambda: "v999.0.0"), ["999.0.0"])

    def test_off_does_not_connect(self) -> None:
        update_check.save_enabled(False)
        self.assertEqual(self.run_checker(lambda: self.fail("オフなのに通信した")), [])
        self.assertFalse(update_check.settings_path().read_text(encoding="utf-8").count("checked_at"))

    def test_turned_off_while_checking(self) -> None:
        def fetch() -> str:
            update_check.save_enabled(False)
            return "v999.0.0"

        self.assertEqual(self.run_checker(fetch), [])
        self.assertFalse(update_check.load_enabled(), "調べた結果の保存で、オフの設定が消えた")

    def test_main_window_shows_the_notice(self) -> None:
        with patch.object(main_window, "find_game_window", return_value=None), \
                patch.object(update_check, "fetch_latest", return_value="v999.0.0") as fetch:
            window = main_window.MainWindow(PluginManager())
            self.addCleanup(window.close)
            fetch.assert_not_called()  # 画面を作っただけでは通信しない
            self.assertTrue(window.update_btn.isHidden())
            window.update_checker.start()
            window.update_checker._thread.join(5)
            _app.processEvents()
        self.assertFalse(window.update_btn.isHidden())
        self.assertIn("999.0.0", window.update_btn.text())
        self.assertIn(VERSION, window.update_btn.toolTip())
        with patch.object(main_window.QtGui.QDesktopServices, "openUrl") as opened:
            window.update_btn.click()
        self.assertEqual(opened.call_args.args[0].toString(), RELEASES_URL)
        self.assertTrue(RELEASES_URL.endswith("/releases/latest"))
        # 「バージョン情報」でオフにすると、出ている知らせも消える
        with patch.object(about_dialog.AboutDialog, "exec", lambda dialog: dialog.update_switch.setChecked(False)):
            window.about_btn.click()
        self.assertTrue(window.update_btn.isHidden())
        self.assertFalse(update_check.load_enabled())

    def test_about_switch_remembers(self) -> None:
        dialog = about_dialog.AboutDialog()
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.update_switch.isChecked())
        dialog.update_switch.setChecked(False)
        again = about_dialog.AboutDialog()
        self.addCleanup(again.deleteLater)
        self.assertFalse(again.update_switch.isChecked())


if __name__ == "__main__":
    unittest.main()

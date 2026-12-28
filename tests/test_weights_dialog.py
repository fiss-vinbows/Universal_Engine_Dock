"""重みの一覧ファイル(uedock/weights_catalog.py)と「重み…」の画面(uedock/ui/weights_dialog.py)のテスト。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.config_isolation  # noqa: E402,F401
from PySide6 import QtWidgets  # noqa: E402

from uedock.engine_registry import EngineEntry, Registry  # noqa: E402
from uedock.game_mode import GameMode  # noqa: E402
from uedock.ui.engine_dialog import EngineRegistryDialog  # noqa: E402
from uedock.ui.weights_dialog import WeightsDialog  # noqa: E402
from uedock.weights_catalog import find_catalog, load_catalog  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

ITEMS = [
    {"file": "alice.toml", "name": "Alice", "version": "v1.3.1", "group": "main", "recommended": True, "description": "説明A"},
    {"file": "run16.toml", "name": "標準", "name_en": "Standard", "group": "main"},
    {"file": "fenrir.toml", "name": "Fenrir", "version": "v1.3.0", "group": "past"},
    {"file": "birds.toml"},
]


class WeightsTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for item in ITEMS:
            (self.folder / item["file"]).write_text("x = 1\n", encoding="utf-8")
        self.write(ITEMS)

    def write(self, items: list, **extra: object) -> None:
        (self.folder / "weights.json").write_text(json.dumps({"format": 1, "weights": items, **extra}), encoding="utf-8")

    def test_load_keeps_order_and_skips_bad_items(self) -> None:
        self.write([{"file": "missing.toml"}, {"file": "../x.toml"}, "x", {"name": "ファイル無し"}, *ITEMS])
        items = load_catalog(self.folder)
        self.assertEqual([i.name for i in items], ["Alice", "標準", "Fenrir", "birds"])
        self.assertEqual([i.group for i in items], ["main", "main", "past", "past"])
        self.assertEqual((items[1].shown_name("ja"), items[1].shown_name("en"), items[0].shown_name("en")), ("標準", "Standard", "Alice"))

    def test_missing_broken_or_unknown_format_is_empty(self) -> None:
        self.write(ITEMS, format=2)
        self.assertEqual(load_catalog(self.folder), [])
        (self.folder / "weights.json").write_text("{", encoding="utf-8")
        self.assertEqual(load_catalog(self.folder), [])
        self.assertEqual(load_catalog(self.folder / "無い"), [])

    def test_find_prefers_the_folder_of_the_executable(self) -> None:
        old = self.folder / "old"
        old.mkdir()
        (old / "run16.toml").write_text("", encoding="utf-8")
        (old / "weights.json").write_text(json.dumps({"format": 1, "weights": [{"file": "run16.toml", "name": "前の版"}]}), encoding="utf-8")
        self.assertEqual(find_catalog(self.folder / "bot.exe", old / "run16.toml")[0].name, "Alice")
        self.assertEqual(find_catalog(self.folder / "none" / "bot.exe", old / "run16.toml")[0].name, "前の版")

    def dialog(self, current: str | None) -> WeightsDialog:
        path = self.folder / current if current else None
        dialog = WeightsDialog("KasugAI", load_catalog(self.folder), path)
        self.addCleanup(dialog.close)
        return dialog

    def checked(self, dialog: WeightsDialog) -> list[str]:
        return [b.text() for b, _ in dialog.buttons if b.isChecked()]

    def test_past_versions_are_folded_unless_in_use(self) -> None:
        dialog = self.dialog("run16.toml")
        self.assertEqual(self.checked(dialog), ["標準"])
        self.assertTrue(dialog.past_box.isHidden())
        self.assertEqual(dialog.past_toggle.text(), "過去の版(2)")
        dialog.past_toggle.click()
        self.assertFalse(dialog.past_box.isHidden())
        self.assertFalse(self.dialog("fenrir.toml").past_box.isHidden(), "使っている過去の版が隠れている")

    def test_choice_is_single_across_the_fold(self) -> None:
        dialog = self.dialog("fenrir.toml")
        dialog.buttons[0][0].click()
        self.assertEqual(self.checked(dialog), ["Alice  v1.3.1  おすすめ"])
        self.assertEqual(dialog.chosen, self.folder / "alice.toml")
        self.assertIn("説明A", dialog.description.text())

    def test_unlisted_and_no_weights(self) -> None:
        (self.folder / "mine.toml").write_text("", encoding="utf-8")
        dialog = self.dialog("mine.toml")
        self.assertEqual(self.checked(dialog), ["一覧に無いファイル: mine.toml"])
        dialog.buttons[0][0].click()
        dialog.buttons[2][0].click()  # 一覧に無いファイルへ選び直す
        self.assertEqual(dialog.chosen, self.folder / "mine.toml")
        empty = self.dialog(None)
        self.assertFalse(empty.ok_button.isEnabled())

    def test_registry_dialog_changes_only_the_weights(self) -> None:
        exe = self.folder / "bot.exe"
        exe.write_text("", encoding="utf-8")
        entry = EngineEntry("tetris", "KasugAI", str(exe), ["--x"], str(self.folder / "run16.toml"))
        dialog = EngineRegistryDialog(Registry([entry]), {"tetris": GameMode("tetris", "テトリス")})
        self.addCleanup(dialog.close)
        dialog.list.setCurrentRow(0)

        def choose(picker: WeightsDialog) -> int:
            picker.buttons[0][0].click()
            return QtWidgets.QDialog.DialogCode.Accepted

        with patch.object(WeightsDialog, "exec", lambda picker: QtWidgets.QDialog.DialogCode.Rejected):
            dialog.weights_button.click()
        self.assertTrue(dialog.engines[0].weights.endswith("run16.toml"))
        with patch.object(WeightsDialog, "exec", choose):
            dialog.weights_button.click()
        changed = dialog.engines[0]
        self.assertEqual((changed.exe, changed.args, Path(changed.weights).name), (str(exe), ["--x"], "alice.toml"))

    def test_build_checks_the_list_against_bundled_weights(self) -> None:
        from tools.build_exe import check_weights_list

        files = [(self.folder / n, f"kasugai/{n}") for n in ["weights.json", "styles.toml", *(i["file"] for i in ITEMS)]]
        check_weights_list(files)
        with self.assertRaises(SystemExit):
            check_weights_list([*files, (self.folder / "trial.toml", "kasugai/trial.toml")])


if __name__ == "__main__":
    unittest.main()

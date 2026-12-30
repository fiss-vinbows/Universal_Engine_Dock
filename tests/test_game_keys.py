"""ゲームのキー設定(uedock/game_keys.py)と、その画面(uedock/ui/game_keys_dialog.py)のテスト。"""

from __future__ import annotations

import json
import unittest

import tests.config_isolation as isolation
from uedock import game_keys as gk
from uedock import i18n


class DefaultsTest(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def test_defaults_match_the_game(self) -> None:
        keys = gk.load()  # ファイルが無ければ初期値
        self.assertEqual(keys.device("1p"), "keyboard")
        self.assertEqual(keys.device("2p"), "pad")
        self.assertEqual(keys.keys("1p"), {
            "move_left": "Left", "move_right": "Right", "rotate_ccw": "Z", "rotate_cw": "X",
            "soft_drop": "Down", "hard_drop": "Space", "hold": "C"})
        self.assertEqual(keys.keys("2p"), {
            "move_left": "LEFT", "move_right": "RIGHT", "rotate_ccw": "A", "rotate_cw": "B",
            "soft_drop": "DOWN", "hard_drop": "UP", "hold": "LB"})

    def test_keyboard_keys_are_scan_codes(self) -> None:
        self.assertEqual(len(gk.KEYBOARD_KEYS), 58)
        self.assertEqual(gk.KEYBOARD_KEYS["Z"], (0x2C, False))
        self.assertEqual(gk.KEYBOARD_KEYS["1"], (0x02, False))
        self.assertEqual(gk.KEYBOARD_KEYS["0"], (0x0B, False))
        self.assertEqual(gk.KEYBOARD_KEYS["Left"], (0x4B, True))
        self.assertEqual(gk.KEYBOARD_KEYS["Space"], (0x39, False))
        for side in gk.SIDES:  # 初期値はどれも選べるキー
            for name in gk.load().keys(side).values():
                self.assertIn(name, gk.choices(gk.load().device(side)))

    def test_start_and_back_cannot_be_chosen(self) -> None:
        self.assertNotIn("START", gk.PAD_BUTTONS)
        self.assertNotIn("BACK", gk.PAD_BUTTONS)
        keys = gk.GameKeys()
        for name in ("START", "BACK"):
            with self.assertRaises(ValueError):
                keys.set_key("2p", "hold", name)
        with self.assertRaises(ValueError):
            keys.set_key("1p", "hold", "LB")  # キーボードの側にボタンは割り当てられない
        with self.assertRaises(ValueError):
            keys.keys("3p")


class SaveLoadTest(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def test_round_trip(self) -> None:
        keys = gk.GameKeys()
        keys.set_key("1p", "hold", "Shift")
        keys.set_key("2p", "hard_drop", "Y")
        gk.save(keys)
        loaded = gk.load()
        self.assertEqual(loaded.keys("1p")["hold"], "Shift")
        self.assertEqual(loaded.keys("2p")["hard_drop"], "Y")
        self.assertEqual(loaded.to_json(), keys.to_json())
        data = json.loads(gk.settings_path().read_text(encoding="utf-8"))
        self.assertEqual(data["1p"]["device"], "keyboard")
        self.assertEqual(data["2p"]["keys"]["hard_drop"], "Y")

    def test_broken_file_gives_defaults(self) -> None:
        path = gk.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        for text in ("{ こわれた", "[]", '"x"', "null"):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(gk.load().to_json(), gk.GameKeys().to_json(), text)

    def test_unknown_names_are_filled_with_defaults(self) -> None:
        path = gk.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "1p": {"device": "mouse", "keys": {"move_left": "A", "hold": "F13", "rotate_cw": 5, "jump": "J"}},
            "2p": {"keys": {"hold": "START", "rotate_ccw": "BACK", "rotate_cw": "X"}},
            "3p": {"keys": {}},
        }), encoding="utf-8")
        loaded = gk.load()
        self.assertEqual(loaded.device("1p"), "keyboard")  # 知らない送る先は初期値
        one = loaded.keys("1p")
        self.assertEqual(one["move_left"], "A")
        self.assertEqual(one["hold"], "C")  # 知らないキー
        self.assertEqual(one["rotate_cw"], "X")  # 文字でない
        self.assertNotIn("jump", one)
        two = loaded.keys("2p")
        self.assertEqual(two["hold"], "LB")  # START は選べない
        self.assertEqual(two["rotate_ccw"], "A")  # BACK は選べない
        self.assertEqual(two["rotate_cw"], "X")

    def test_device_is_kept_in_the_file(self) -> None:
        # 1P は画面で選べないが、1P を仮想コントローラーにしたファイルも読める(将来のための形)
        path = gk.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"1p": {"device": "pad", "keys": {"hold": "RB", "move_left": "Left"}}}), encoding="utf-8")
        loaded = gk.load()
        self.assertEqual(loaded.device("1p"), "pad")
        self.assertEqual(loaded.keys("1p")["hold"], "RB")
        self.assertEqual(loaded.keys("1p")["move_left"], "LEFT")  # キーボードの名前は仮想コントローラーでは使えない
        self.assertEqual(loaded.device("2p"), "pad")


class DuplicateTest(unittest.TestCase):
    def test_duplicates(self) -> None:
        keys = gk.GameKeys()
        self.assertEqual(keys.duplicates("1p"), {})
        keys.set_key("1p", "hold", "Z")
        self.assertEqual(keys.duplicates("1p"), {"Z": ["rotate_ccw", "hold"]})
        self.assertEqual(keys.duplicates("2p"), {})  # もう一方の側とは比べない


class DialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6 import QtWidgets

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self) -> None:
        isolation.reset()

    def tearDown(self) -> None:
        i18n.set_language(i18n.JA)

    def _choose(self, dialog, side: str, action: str, name: str) -> None:  # noqa: ANN001
        combo = dialog.combos[(side, action)]
        combo.setCurrentIndex(combo.findData(name))
        combo.activated.emit(combo.currentIndex())

    def test_table_and_warning(self) -> None:
        from uedock.ui.game_keys_dialog import GameKeysDialog

        dialog = GameKeysDialog()
        self.assertEqual(len(dialog.combos), 14)
        pad_items = [dialog.combos[("2p", "hold")].itemData(i) for i in range(dialog.combos[("2p", "hold")].count())]
        self.assertNotIn("START", pad_items)
        self.assertNotIn("BACK", pad_items)
        self.assertEqual(dialog.combos[("1p", "rotate_ccw")].currentData(), "Z")
        self.assertEqual(dialog.warning_text("1p"), "")

        self._choose(dialog, "1p", "hold", "Z")
        self.assertIn("同じキー", dialog.warning_text("1p"))
        self.assertIn("左回転", dialog.warning_text("1p"))
        self.assertFalse(dialog.warning_labels["1p"].isHidden())
        self.assertTrue(dialog.warning_labels["2p"].isHidden())
        self.assertTrue(dialog.changed())

        dialog.accept()  # 重なりがあっても保存する
        self.assertEqual(gk.load().keys("1p")["hold"], "Z")

    def _choose_device(self, dialog, device: str) -> None:  # noqa: ANN001
        combo = dialog.device_combos["2p"]
        combo.setCurrentIndex(combo.findData(device))
        combo.activated.emit(combo.currentIndex())

    def test_2p_can_use_the_keyboard(self) -> None:
        from uedock.ui.game_keys_dialog import GameKeysDialog

        dialog = GameKeysDialog()
        self.assertEqual(list(dialog.device_combos), ["2p"])  # 1P は固定
        self.assertTrue(dialog.keyboard_2p_note.isHidden())
        self._choose(dialog, "2p", "hold", "RB")

        self._choose_device(dialog, "keyboard")
        hold = dialog.combos[("2p", "hold")]
        self.assertEqual(hold.currentData(), "C")
        self.assertEqual(hold.count(), len(gk.KEYBOARD_KEYS))
        self.assertFalse(dialog.keyboard_2p_note.isHidden())
        self.assertTrue(dialog.changed())
        self._choose(dialog, "2p", "hold", "Shift")

        self._choose_device(dialog, "pad")  # 戻すと、前の割り当てに戻る
        self.assertEqual(hold.currentData(), "RB")
        self._choose_device(dialog, "keyboard")
        self.assertEqual(hold.currentData(), "Shift")

        dialog.accept()
        self.assertEqual(gk.load().device("2p"), "keyboard")
        self.assertEqual(gk.load().keys("2p")["hold"], "Shift")
        self.assertEqual(gk.load().keys("2p")["move_left"], "Left")
        again = GameKeysDialog()  # 開き直しても、保存した送る先とキーが出る
        self.assertEqual(again.device_combos["2p"].currentData(), "keyboard")
        self.assertEqual(again.combos[("2p", "hold")].currentData(), "Shift")
        again._reset()  # 送る先はそのまま、キーだけ初期値
        self.assertEqual(again.device_combos["2p"].currentData(), "keyboard")
        self.assertEqual(again.combos[("2p", "hold")].currentData(), "C")

    def test_discard_keeps_file(self) -> None:
        from uedock.ui.game_keys_dialog import GameKeysDialog

        dialog = GameKeysDialog()
        self._choose(dialog, "2p", "hold", "RB")
        dialog._discard()
        self.assertFalse(gk.settings_path().exists())

    def test_reset_to_defaults(self) -> None:
        from uedock.ui.game_keys_dialog import GameKeysDialog

        keys = gk.GameKeys()
        keys.set_key("1p", "hold", "V")
        gk.save(keys)
        dialog = GameKeysDialog()
        self.assertEqual(dialog.combos[("1p", "hold")].currentData(), "V")
        dialog._reset()
        self.assertEqual(dialog.combos[("1p", "hold")].currentData(), "C")
        self.assertTrue(dialog.changed())

    def test_english(self) -> None:
        from tests.test_i18n import load_english

        lang = load_english().languages["en"]
        i18n.set_language("en", lang.catalog, lang.word_break)
        self.assertEqual(i18n.tr("ゲームのキー設定…"), "Game key settings…")
        from uedock.ui.game_keys_dialog import KEYBOARD_2P_NOTE

        self.assertTrue(i18n.tr(KEYBOARD_2P_NOTE).startswith("Set 2P to Keyboard"))
        self.assertEqual(i18n.tr("下(ぷよ: 設置 / テトリス: ソフトドロップ)"), "Down (Puyo: place / Tetris: soft drop)")
        keys = gk.GameKeys()
        keys.set_key("1p", "hold", "Z")
        from uedock.ui.game_keys_dialog import GameKeysDialog

        dialog = GameKeysDialog()
        dialog.settings = keys
        text = i18n.tr(dialog.warning_text("1p"))
        self.assertEqual(text, "1P: the same key is assigned to two or more actions: Z = Rotate left / Hold (Tetris only)")


if __name__ == "__main__":
    unittest.main()

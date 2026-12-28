"""仮想コントローラー(uedock/virtual_controller.py)と、キーボードからの中継(uedock/key_relay.py)のテスト。"""

from __future__ import annotations

import json
import unittest

import tests.config_isolation as isolation
from uedock import key_relay
from uedock import virtual_controller as vc


class FakePad:
    """vgamepad.VX360Gamepad の代わり。"""

    def __init__(self) -> None:
        self.pressed: set[str] = set()
        self.updates = 0
        self.resets = 0

    def press_button(self, button) -> None:  # noqa: ANN001
        self.pressed.add(button)

    def release_button(self, button) -> None:  # noqa: ANN001
        self.pressed.discard(button)

    def reset(self) -> None:
        self.pressed.clear()
        self.resets += 1

    def update(self) -> None:
        self.updates += 1


class Env:
    """偽物のコントローラーを作る hub と、使ってよいかの切り替え。"""

    def __init__(self) -> None:
        self.pads: list[FakePad] = []
        self.allow = True
        self.hub = vc.ControllerHub(factory=self._make, buttons=lambda name: name, allowed=lambda: self.allow)

    def _make(self) -> FakePad:
        pad = FakePad()
        self.pads.append(pad)
        return pad


class TestControllerHub(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()
        self.hub = self.env.hub

    def test_status(self) -> None:
        self.assertEqual(self.hub.status(), vc.STATUS_OK)
        self.env.allow = False
        self.assertEqual(self.hub.status(), vc.STATUS_DISABLED)

    def test_one_pad_per_side(self) -> None:
        self.hub.connect("2p")
        self.hub.connect("2p")
        self.assertEqual(len(self.env.pads), 1)
        self.hub.connect("1p")
        self.assertEqual(len(self.env.pads), 2)

    def test_status_does_not_connect(self) -> None:
        self.hub.status()
        self.assertEqual(self.env.pads, [])

    def test_press_needs_owner(self) -> None:
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.press("2p", "A", "me")
        self.assertTrue(self.hub.acquire("2p", "me"))
        self.hub.press("2p", "A", "me")  # つないでいなければつなぐ
        self.assertEqual(self.env.pads[0].pressed, {"A"})
        self.assertEqual(self.hub.pressed("2p"), {"A"})
        self.hub.release("2p", "A", "me")
        self.assertEqual(self.env.pads[0].pressed, set())

    def test_unknown_button_and_side(self) -> None:
        self.hub.acquire("2p", "me")
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.press("2p", "Z", "me")
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.connect("3p")

    def test_strong_owner_blocks_others(self) -> None:
        self.assertTrue(self.hub.acquire("2p", "a"))
        self.assertFalse(self.hub.acquire("2p", "b"))
        self.assertFalse(self.hub.acquire("2p", "b", weak=True))
        self.assertTrue(self.hub.acquire("2p", "a"))  # 取り直しはよい
        self.assertTrue(self.hub.acquire("1p", "b"))  # 側が違えばよい

    def test_weak_owner_yields(self) -> None:
        lost = []
        self.hub.acquire("2p", "relay", weak=True, on_lost=lambda: lost.append(1))
        self.hub.press("2p", "LEFT", "relay")
        self.assertTrue(self.hub.acquire("2p", "auto"))
        self.assertEqual(lost, [1])
        self.assertEqual(self.hub.owner("2p"), "auto")
        self.assertEqual(self.env.pads[0].pressed, set())  # 譲る時に離す
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.press("2p", "A", "relay")

    def test_interrupt_borrows_and_restores(self) -> None:
        self.hub.acquire("2p", "auto")
        self.hub.press("2p", "DOWN", "auto")
        self.assertFalse(self.hub.acquire("2p", "click"))  # 普通には取れない
        self.assertTrue(self.hub.acquire("2p", "click", interrupt=True))
        self.assertEqual(self.env.pads[0].pressed, set())  # 借りる時に離す
        self.assertEqual(self.hub.owner("2p"), "click")
        self.assertEqual(self.hub.interrupted("2p"), "auto")
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.press("2p", "A", "auto")  # 借りられている間は送れない
        self.assertFalse(self.hub.acquire("2p", "auto"))  # 取り返せない
        self.hub.press("2p", "A", "click")
        self.assertTrue(self.hub.acquire("2p", "click", interrupt=True))  # 同じ機能の取り直しはよい
        self.hub.release_owner("2p", "click")
        self.assertEqual(self.hub.owner("2p"), "auto")  # 元に戻る
        self.assertIsNone(self.hub.interrupted("2p"))
        self.assertEqual(self.env.pads[0].pressed, set())
        self.hub.press("2p", "B", "auto")

    def test_interrupt_takes_weak_like_strong(self) -> None:
        lost = []
        self.hub.acquire("2p", "relay", weak=True, on_lost=lambda: lost.append(1))
        self.assertTrue(self.hub.acquire("2p", "click", interrupt=True))
        self.assertEqual(lost, [1])  # 弱い権利は今までどおり譲る(戻さない)
        self.hub.release_owner("2p", "click")
        self.assertIsNone(self.hub.owner("2p"))

    def test_owner_releases_while_interrupted(self) -> None:
        self.hub.acquire("2p", "auto")
        self.hub.acquire("2p", "click", interrupt=True)
        self.hub.release_owner("2p", "auto")  # 借りられている間に、自動の操作が終わった
        self.assertEqual(self.hub.owner("2p"), "click")
        self.hub.release_owner("2p", "click")
        self.assertIsNone(self.hub.owner("2p"))  # 戻す先は無い

    def test_disconnect_clears_interrupt(self) -> None:
        self.hub.acquire("2p", "auto")
        self.hub.acquire("2p", "click", interrupt=True)
        self.hub.disconnect_all()
        self.assertIsNone(self.hub.owner("2p"))
        self.assertIsNone(self.hub.interrupted("2p"))

    def test_release_owner_releases_buttons(self) -> None:
        self.hub.acquire("2p", "me")
        self.hub.press("2p", "B", "me")
        self.hub.release_owner("2p", "other")  # 持っていない機能が返しても何もしない
        self.assertEqual(self.env.pads[0].pressed, {"B"})
        self.hub.release_owner("2p", "me")
        self.assertIsNone(self.hub.owner("2p"))
        self.assertEqual(self.env.pads[0].pressed, set())

    def test_release_all(self) -> None:
        self.hub.acquire("2p", "me")
        self.hub.press("2p", "A", "me")
        self.hub.press("2p", "DOWN", "me")
        self.hub.release_all("2p", "me")
        self.assertEqual(self.env.pads[0].pressed, set())
        self.assertEqual(self.hub.pressed("2p"), frozenset())

    def test_disabled_refuses_and_sync_disconnects(self) -> None:
        lost = []
        self.hub.acquire("2p", "relay", weak=True, on_lost=lambda: lost.append(1))
        self.hub.press("2p", "A", "relay")
        self.env.allow = False
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.press("2p", "B", "relay")
        self.hub.sync()
        self.assertFalse(self.hub.is_connected("2p"))
        self.assertIsNone(self.hub.owner("2p"))
        self.assertEqual(self.env.pads[0].pressed, set())
        self.assertEqual(lost, [1])
        with self.assertRaises(vc.VirtualControllerError):
            self.hub.connect("2p")

    def test_sync_keeps_when_allowed(self) -> None:
        self.hub.connect("2p")
        self.hub.sync()
        self.assertTrue(self.hub.is_connected("2p"))

    def test_listeners(self) -> None:
        calls = []
        self.hub.add_listener(lambda: calls.append(1))
        self.hub.connect("2p")
        self.hub.acquire("2p", "me")
        self.assertEqual(len(calls), 2)

    def test_start_back_not_assignable(self) -> None:
        self.assertNotIn("START", vc.ASSIGNABLE_BUTTONS)
        self.assertNotIn("BACK", vc.ASSIGNABLE_BUTTONS)
        self.assertTrue(set(vc.ASSIGNABLE_BUTTONS) <= set(vc.BUTTONS))


class TestRelaySettings(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()

    def test_defaults(self) -> None:
        s = key_relay.RelaySettings()
        self.assertEqual(s.keys["1p"], {})
        self.assertEqual(s.keys["2p"][ord("W")], "UP")
        self.assertEqual(s.keys["2p"][ord("J")], "A")
        self.assertFalse(s.enabled["2p"])

    def test_assign_rejects_other_side(self) -> None:
        s = key_relay.RelaySettings()
        error = s.assign("1p", "A", ord("J"))
        self.assertIn("2P", error)
        self.assertNotIn(ord("J"), s.keys["1p"])

    def test_assign_moves_within_side(self) -> None:
        s = key_relay.RelaySettings()
        self.assertIsNone(s.assign("2p", "B", ord("J")))  # A に割り当てていた J を B へ
        self.assertEqual(s.keys["2p"][ord("J")], "B")
        self.assertIsNone(s.key_for("2p", "A"))
        self.assertNotIn(ord("K"), s.keys["2p"])  # B の前のキーは外れる

    def test_assign_none_and_bad_button(self) -> None:
        s = key_relay.RelaySettings()
        self.assertIsNone(s.assign("2p", "UP", None))
        self.assertIsNone(s.key_for("2p", "UP"))
        self.assertIsNotNone(s.assign("2p", "START", ord("P")))

    def test_save_and_load(self) -> None:
        s = key_relay.RelaySettings()
        s.enabled["1p"] = True
        s.assign("1p", "A", ord("Z"))
        key_relay.save_settings(s)
        loaded = key_relay.load_settings()
        self.assertTrue(loaded.enabled["1p"])
        self.assertEqual(loaded.keys["1p"], {ord("Z"): "A"})
        self.assertEqual(loaded.keys["2p"], s.keys["2p"])

    def test_load_missing_or_broken(self) -> None:
        self.assertEqual(key_relay.load_settings().keys, key_relay.RelaySettings().keys)
        key_relay.settings_path().parent.mkdir(parents=True, exist_ok=True)
        key_relay.settings_path().write_text("{壊れた", encoding="utf-8")
        self.assertEqual(key_relay.load_settings().keys, key_relay.RelaySettings().keys)

    def test_load_drops_conflicts(self) -> None:
        path = key_relay.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"relay": {"1p": {"enabled": True, "keys": {str(ord("W")): "A", "x": "B", str(ord("Q")): "START"}},
                          "2p": {"enabled": True, "keys": {str(ord("W")): "UP"}}}}
        path.write_text(json.dumps(data), encoding="utf-8")
        loaded = key_relay.load_settings()
        self.assertEqual(loaded.keys["1p"], {ord("W"): "A"})  # 先に読んだ 1P が使う
        self.assertEqual(loaded.keys["2p"], {})


class TestKeyRelay(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()
        self.foreground = True
        self.settings = key_relay.RelaySettings()
        self.settings.enabled["2p"] = True
        self.relay = key_relay.KeyRelay(self.settings, self.env.hub, lambda: self.foreground)
        self.relay.start()

    def pad(self) -> FakePad:
        return self.env.pads[0]

    def test_relays_and_swallows(self) -> None:
        self.assertTrue(self.relay.handle(ord("A"), True, False))
        self.assertEqual(self.pad().pressed, {"LEFT"})
        self.assertTrue(self.relay.handle(ord("A"), True, False))  # 繰り返し
        self.assertTrue(self.relay.handle(ord("A"), False, False))
        self.assertEqual(self.pad().pressed, set())

    def test_unassigned_key_passes(self) -> None:
        self.assertFalse(self.relay.handle(ord("Q"), True, False))
        self.assertEqual(self.env.pads, [])

    def test_injected_key_passes(self) -> None:
        self.assertFalse(self.relay.handle(ord("A"), True, True))
        self.assertEqual(self.env.pads, [])

    def test_disabled_side_passes(self) -> None:
        self.settings.enabled["2p"] = False
        self.assertFalse(self.relay.handle(ord("A"), True, False))

    def test_not_foreground_passes(self) -> None:
        self.foreground = False
        self.assertFalse(self.relay.handle(ord("A"), True, False))
        self.assertEqual(self.env.pads, [])

    def test_release_after_focus_change(self) -> None:
        self.relay.handle(ord("D"), True, False)
        self.foreground = False
        self.assertTrue(self.relay.handle(ord("D"), False, False))  # 前面が変わっても離す
        self.assertEqual(self.pad().pressed, set())

    def test_yields_to_other_owner(self) -> None:
        self.relay.handle(ord("A"), True, False)
        self.assertTrue(self.env.hub.acquire("2p", "auto"))
        self.assertIn("2p", self.relay.busy)
        self.assertFalse(self.relay.handle(ord("J"), True, False))  # 使用中はキーを通す
        self.assertEqual(self.pad().pressed, set())
        self.env.hub.release_owner("2p", "auto")
        self.assertTrue(self.relay.handle(ord("J"), True, False))  # 空いたら取り直す
        self.assertEqual(self.pad().pressed, {"A"})
        self.assertNotIn("2p", self.relay.busy)

    def test_start_marks_busy(self) -> None:
        self.relay.stop()
        self.env.hub.acquire("2p", "auto")
        relay = key_relay.KeyRelay(self.settings, self.env.hub, lambda: True)
        relay.start()
        self.assertEqual(relay.busy, {"2p"})

    def test_stop_returns_owner(self) -> None:
        self.relay.handle(ord("W"), True, False)
        self.relay.stop()
        self.assertIsNone(self.env.hub.owner("2p"))
        self.assertEqual(self.pad().pressed, set())

    def test_send_failure_is_reported(self) -> None:
        self.env.allow = False
        self.assertFalse(self.relay.handle(ord("A"), True, False))  # 送れなければ通す
        self.assertIn("無効", self.relay.error)

    def test_sides(self) -> None:
        self.assertEqual(self.relay.sides(), ["2p"])
        self.settings.enabled["1p"] = True  # 1P は割り当てが無いので中継しない
        self.assertEqual(self.relay.sides(), ["2p"])


class TestControllerDialog(unittest.TestCase):
    """仮想コントローラーの設定画面: 保存して閉じる・保存せずに閉じる。"""

    @classmethod
    def setUpClass(cls) -> None:
        import sys
        from pathlib import Path

        from PySide6 import QtWidgets

        from uedock.plugin_loader import PluginManager

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        PluginManager.load(Path(__file__).resolve().parent.parent / "plugins")
        cls.module = sys.modules["uedock_plugin_virtual_controller"]

    def setUp(self) -> None:
        isolation.reset()
        self.env = Env()
        vc.set_hub(self.env.hub)
        self.addCleanup(vc.set_hub, None)
        self.applied = []

        class Service:
            running = False

            def busy_sides(self):  # noqa: ANN202
                return set()

            def last_error(self) -> str:
                return ""

            def apply(inner, settings) -> None:  # noqa: ANN001, N805
                self.applied.append(settings)

        self.dialog = self.module.ControllerDialog(Service())

    def change(self) -> None:
        self.dialog.relay_checks["2p"].setChecked(True)

    def test_save_and_close(self) -> None:
        self.change()
        self.assertTrue(self.dialog.changed())
        self.assertFalse(key_relay.settings_path().exists())  # 変えただけでは保存しない
        self.dialog.save_button.click()
        self.assertTrue(key_relay.load_settings().enabled["2p"])
        self.assertEqual(len(self.applied), 1)

    def test_close_without_saving(self) -> None:
        self.change()
        self.dialog.discard_button.click()
        self.assertFalse(key_relay.settings_path().exists())
        self.assertEqual(self.applied, [])
        self.assertEqual(self.dialog.result(), 0)

    def test_escape_asks_when_changed(self) -> None:
        from unittest import mock

        from PySide6 import QtWidgets

        self.change()
        no = QtWidgets.QMessageBox.StandardButton.No
        with mock.patch.object(QtWidgets.QMessageBox, "question", return_value=no) as ask:
            self.dialog.show()
            self.dialog.reject()
        ask.assert_called_once()
        self.assertTrue(self.dialog.isVisible())  # 「いいえ」なら閉じない
        yes = QtWidgets.QMessageBox.StandardButton.Yes
        with mock.patch.object(QtWidgets.QMessageBox, "question", return_value=yes):
            self.dialog.reject()
        self.assertFalse(self.dialog.isVisible())
        self.assertFalse(key_relay.settings_path().exists())

    def test_escape_without_changes_does_not_ask(self) -> None:
        from unittest import mock

        from PySide6 import QtWidgets

        with mock.patch.object(QtWidgets.QMessageBox, "question") as ask:
            self.dialog.reject()
        ask.assert_not_called()

    def test_key_change_marks_changed(self) -> None:
        combo = self.dialog.key_combos[("2p", "A")]
        combo.setCurrentIndex(combo.findData(ord("Z")))
        self.dialog._key_chosen("2p", "A")
        self.assertTrue(self.dialog.changed())
        self.assertIn("保存して閉じる", self.dialog.changed_label.text())


class TestClickPad(unittest.TestCase):
    """上のバーから開くパッド(plugins/virtual_controller)。"""

    @classmethod
    def setUpClass(cls) -> None:
        from pathlib import Path

        from PySide6 import QtWidgets

        from uedock.plugin_loader import PluginManager

        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        root = Path(__file__).resolve().parent.parent / "plugins"
        manager = PluginManager.load(root)
        cls.plugin = next(p for p in manager.plugins if p.id == "virtual_controller")
        import sys

        cls.module = sys.modules["uedock_plugin_virtual_controller"]

    def setUp(self) -> None:
        self.env = Env()
        vc.set_hub(self.env.hub)
        self.addCleanup(vc.set_hub, None)

    def test_press_and_release(self) -> None:
        pad = self.module.ClickPad()
        pad._press("START")
        self.assertEqual(self.env.pads[0].pressed, {"START"})  # 既定は 2P
        self.assertEqual(self.env.hub.owner("2p"), self.module.PAD_OWNER)
        pad._release("START")
        self.assertEqual(self.env.pads[0].pressed, set())
        self.assertIsNone(self.env.hub.owner("2p"))  # 離したら権利を返す

    def test_bar_controls_fit_in_shown_bar(self) -> None:
        """表示中の上のバーに足しても、ボタンが潰れて重ならない(バーの幅に足した部品の分も入る)。"""
        from PySide6 import QtCore, QtWidgets

        from uedock.games.puyo.worker import ControlBadge

        side = self.module.SharedSide()
        presser = self.module.Presser(side)
        badge = ControlBadge(lambda: None, QtCore.QRect(100, 100, 1200, 30))
        self.addCleanup(badge.close)
        badge.show()
        self.app.processEvents()
        controls = self.module.BarControls(side, presser, lambda anchor: None)
        badge.add_widget(controls)
        self.app.processEvents()
        buttons = controls.findChildren(QtWidgets.QPushButton)
        for b in buttons:
            self.assertGreaterEqual(b.width(), b.minimumSizeHint().width(), b.text())
        lefts = sorted(buttons, key=lambda b: b.x())
        for a, b in zip(lefts, lefts[1:]):
            self.assertLessEqual(a.geometry().right(), b.x(), (a.text(), b.text()))

    def test_side_switch(self) -> None:
        pad = self.module.ClickPad()
        pad.side_buttons["1p"].setChecked(True)
        pad._press("A")
        self.assertEqual(self.env.hub.owner("1p"), self.module.PAD_OWNER)
        pad.release_all()
        self.assertIsNone(self.env.hub.owner("1p"))

    def test_interrupts_strong_owner(self) -> None:
        """自動の操作が権利を持っていても、クリックで押せる。離すと元に戻る。"""
        self.env.hub.acquire("2p", "auto")
        pad = self.module.ClickPad()
        pad._press("A")
        self.assertEqual(self.env.pads[0].pressed, {"A"})
        self.assertEqual(self.env.hub.interrupted("2p"), "auto")
        pad._release("A")
        self.assertEqual(self.env.hub.owner("2p"), "auto")
        self.assertEqual(pad.status.text(), "")

    def test_takes_over_relay_while_pressed(self) -> None:
        lost = []
        self.env.hub.acquire("2p", key_relay.OWNER, weak=True, on_lost=lambda: lost.append(1))
        pad = self.module.ClickPad()
        pad._press("B")
        self.assertEqual(lost, [1])
        pad._release("B")
        self.assertIsNone(self.env.hub.owner("2p"))

    def test_session_ready_adds_bar_button(self) -> None:
        added = []

        class Session:
            def add_bar_widget(self, widget):  # noqa: ANN001, ANN202
                added.append(widget)
                return True

        ext = self.plugin.extension()
        ext.session_ready("puyo", Session())
        self.assertEqual(len(added), 1)
        ext.session_ready("puyo", object())  # 口の無いセッションでは何もしない
        self.assertEqual(len(added), 1)

        controls = added[0]
        self.assertEqual(set(controls.buttons), {"LEFT", "UP", "DOWN", "RIGHT", "A", "B"})  # 十字キーと A・B をバーに直接
        controls.buttons["A"].pressed.emit()
        self.assertEqual(self.env.pads[0].pressed, {"A"})
        self.assertEqual(self.env.hub.owner("2p"), self.module.PAD_OWNER)
        controls.buttons["A"].released.emit()
        self.assertEqual(self.env.pads[0].pressed, set())
        self.assertIsNone(self.env.hub.owner("2p"))

        controls.side_button.click()  # 2P → 1P
        self.assertEqual(controls.side_button.text(), "1P")
        controls.buttons["LEFT"].pressed.emit()
        self.assertEqual(self.env.hub.owner("1p"), self.module.PAD_OWNER)
        ext.stopped(None)  # 支援モードを終えたら離す
        self.assertIsNone(self.env.hub.owner("1p"))

    def test_bar_and_pad_share_side(self) -> None:
        class Session:
            def add_bar_widget(self, widget):  # noqa: ANN001, ANN202
                self.widget = widget
                return True

        ext = self.plugin.extension()
        session = Session()
        ext.session_ready("tetris", session)
        controls = session.widget
        ext._toggle_pad(controls.more_button)
        controls.side_button.click()
        self.assertTrue(ext.pad.side_buttons["1p"].isChecked())
        ext.pad.side_buttons["2p"].setChecked(True)
        self.assertEqual(controls.side_button.text(), "2P")
        ext.stopped(None)
        self.assertFalse(ext.pad.isVisible())

    def test_not_primary_session(self) -> None:
        class Session:
            def add_bar_widget(self, widget):  # noqa: ANN001, ANN202
                return False

        ext = self.plugin.extension()
        ext.session_ready("tetris", Session())
        self.assertEqual(ext.bar_controls, [])
        self.assertEqual(ext.presser.listeners, [])


if __name__ == "__main__":
    unittest.main()

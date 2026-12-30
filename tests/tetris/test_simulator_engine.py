"""シミュレーターのAIのテスト。AIは常に同梱の KasugAI(切り替えのスイッチは設けない)。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.tetris.config_isolation  # noqa: E402,F401  本番の設定ファイル・プラグインを使わない
from PySide6 import QtWidgets  # noqa: E402

from uedock import plugin_loader  # noqa: E402
from uedock.games.tetris.education import keybindings  # noqa: E402
from uedock.games.tetris.education.advisor import AI_ID, Advisor  # noqa: E402
from uedock.games.tetris.education.rules import GameState  # noqa: E402
from uedock import engine_registry  # noqa: E402
from uedock.games.tetris.engine import cold_clear_client  # noqa: E402
from tests import config_isolation as isolation  # noqa: E402
from tests.tetris.test_education_advisor import FakeEngine  # noqa: E402

_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

ENGINE_PLUGIN = '''
from pathlib import Path
from uedock.game_mode import EngineSpec
from uedock.plugin_api import Plugin

PLUGIN = Plugin(id="test_engine", name="試験用エンジン", engines={"tetris": (EngineSpec("試験AI", Path(r"{exe}")),)})
'''


class _FakeClient(FakeEngine):
    """ColdClearClientの代わり。どのエンジンで起動されたかを記録する。"""

    created: list = []
    openings: list = []

    def __init__(self, engine=None, opening=None) -> None:
        super().__init__()
        _FakeClient.created.append(engine)
        _FakeClient.openings.append(opening)


class TestAdvisorSetEngine(unittest.TestCase):
    def test_switch_closes_the_old_engine_and_relabels(self) -> None:
        old = FakeEngine()
        advisor = Advisor(engine_factory=lambda: old, odds_search=lambda *a, **k: None)
        advisor.preferred_id = AI_ID
        state = GameState.new(3)
        advisor.update(state, now=0.0)
        self.assertIs(advisor._engine, old)
        new = FakeEngine()
        advisor.set_engine(lambda: new, "試験AI")
        self.assertTrue(old.closed, "前のエンジンを終了していない")
        advisor.update(state, now=0.0)
        self.assertIs(advisor._engine, new, "今の局面を新しいエンジンで考え直していない")
        self.assertIn("試験AI", [c.label for c in advisor.candidates()])


class TestSimulatorEngineSwitch(unittest.TestCase):
    def setUp(self) -> None:
        isolation.reset()
        plugin_loader._current = None  # プラグインを読み直させる
        _FakeClient.created, _FakeClient.openings = [], []
        self.patcher = patch.object(cold_clear_client, "ColdClearClient", _FakeClient)
        self.patcher.start()

    def tearDown(self) -> None:
        self.patcher.stop()
        isolation.reset()
        plugin_loader._current = None

    def _add_engine_plugin(self) -> Path:
        exe = Path(sys.executable)
        folder = plugin_loader.plugin_dir() / "test_engine"
        folder.mkdir(parents=True)
        (folder / "plugin.py").write_text(ENGINE_PLUGIN.replace("{exe}", str(exe)), encoding="utf-8")
        return exe

    def _window(self):
        from uedock.games.tetris.education.window import PracticeWindow

        window = PracticeWindow(seed=3)
        window.advisor.preferred_id = AI_ID
        window.advisor._turn_key = None  # AIを選んだ状態で考え直す(AIのエンジンを起動させる)
        window.refresh()
        return window

    def test_without_other_engine_only_kasugai(self) -> None:
        window = self._window()
        try:
            self.assertFalse(hasattr(window, "engine_btn"), "AIの切り替えスイッチは設けない")
            self.assertEqual(window.advisor.ai_label, "KasugAI")
            window.advisor.update(window.state)
            self.assertIsNone(_FakeClient.created[-1], "エンジンを指定せず、同梱の KasugAI で起動する")
        finally:
            window.close()

    def test_kasugai_even_with_other_engines(self) -> None:
        # プラグインやメイン画面で別のエンジンを選んでいても、シミュレーターは KasugAI を使う
        self._add_engine_plugin()
        exe = Path(sys.executable)
        engine_registry.Registry([engine_registry.EngineEntry("tetris", "登録AI", str(exe))]).save()
        selection = engine_registry.SideSelection()
        selection.set_engine("1p", "tetris", "登録AI")
        selection.save()
        # 以前の版で保存された切り替えの設定が残っていても無視する
        keybindings.save_view(dict(keybindings.DEFAULT_VIEW, use_plugin_engine=True))
        window = self._window()
        try:
            self.assertEqual(window.advisor.ai_label, "KasugAI")
            window.advisor.update(window.state)
            self.assertIsNone(_FakeClient.created[-1], "別のエンジンで起動している")
        finally:
            window.close()

    def test_ai_follows_the_candidate_settings(self) -> None:
        # 開幕TDをすべて外せばAIも定跡を目指さず、RENをすべて外せばAIも C4W を組まない
        window = self._window()
        groups: dict[str, list[str]] = {}
        for group, source_id, _label in window._filter_items():
            groups.setdefault(group, []).append(source_id)
        try:
            self.assertIn(_FakeClient.openings[-1], ("td", "plain"))
            first, *rest = groups["開幕TD"]
            engine = window.advisor._engine
            window.filter_checks[first].setChecked(False)
            self.assertIs(window.advisor._engine, engine, "まだ使うテンプレがあるのに、エンジンを起動し直した")
            for source_id in rest:
                window.filter_checks[source_id].setChecked(False)
            self.assertTrue(engine.closed)
            self.assertIsNot(window.advisor._engine, engine)
            self.assertEqual(_FakeClient.openings[-1], "plain")
            for source_id in groups["REN"]:
                window.filter_checks[source_id].setChecked(False)
            self.assertEqual(_FakeClient.openings[-1], "plain+no_mid_c4w")
            for _ in range(20):  # 配列を替えて起動し直しても同じ
                window.perform("reset_new")
            self.assertEqual(set(_FakeClient.openings[-20:]), {"plain+no_mid_c4w"})
        finally:
            window.close()
        # 次に開いた時も、保存した設定に合わせて起動する
        _FakeClient.openings = []
        again = self._window()
        try:
            self.assertEqual(set(_FakeClient.openings), {"plain+no_mid_c4w"})
            again._set_all_filters(True)
            self.assertIn(_FakeClient.openings[-1], ("td", "plain"))
        finally:
            again.close()


if __name__ == "__main__":
    unittest.main()

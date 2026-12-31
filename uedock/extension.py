"""プラグインが、メイン画面と支援モードに処理を足すための窓口(拡張)。

プラグインは Plugin.extension(uedock/plugin_api.py)に Extension を作る関数を書く。メイン画面は読み込んだプラグインの
Extension を1つずつ作り、有効なものだけを次の時に呼ぶ。どれも既定は何もしない。

メイン画面(uedock/ui/main_window.py):
- install(window): メイン画面を作った後。window.add_side_widget(side, widget)・window.add_tool_widget(widget) で項目を足せる。
  プラグインの思考エンジン(Plugin.engines)の中身を変えた時は window.engines_changed() を呼ぶ(一覧を出し直す)
- refresh(window, enabled): プラグインの有効・無効が変わった後(足した項目の見せ方を変える)
- engine_dialog(window, dialog): 「エンジンの登録」画面を開く直前。dialog.add_tool_widget(widget) で、画面に項目を足せる(開くたびに作る)
- prepare(window, requests): 支援モードを始める直前。始められない理由を返すと始めない。始めるものの一覧を差し替えてもよい(下の説明)
- started(window, sessions) / stopped(window): 支援モードを始めた後・終えた後

支援モード(ゲームモード)は、AssistRequest.extensions で同じ Extension を受け取り、次の時に呼ぶ。
- client_options(game, side): 思考エンジンを起動する時に足す設定
- create_worker(game, side, context): 観測ループを作る時。作ったものを返すと、そのサイドはそれで動く(None なら標準)
- session_ready(game, session): 観測ループを作り終えて、動かす直前。session.show_nameplates() を呼ぶと、プレイヤー名の帯に
  エンジン名の札を出す(標準の支援モードでは出さない)。session.add_bar_widget(widget) で、上のバー(「支援モードを終了」の
  並び)に部品を足せる(足せたら True。ぷよ対テトリスのように2つのゲームモードが動く時は、終了ボタンを出す側だけが足す)

支援モードの差し替え: prepare は、受け取った一覧 requests をその場で書き換えてよい(requests[:] = 新しい一覧)。メイン画面は、書き換えた後の
一覧のとおりに始める。サイドを標準の支援モードから外し、そのサイドを自前の支援モードで動かす時に使う。この約束は変えない
(tests/test_main_window.py の ExtensionTest で確かめている)。
- 一覧の1つは (GameMode, AssistRequest)。外したサイドでは、思考エンジンも観測も起動しない。思考エンジンを起動する前に呼ぶ
- どちらも書き換えられないので、dataclasses.replace で作り直す。サイドを外すのは replace(request, sides=残すサイド)。サイドが残らない
  ものは一覧から外す
- 自前の支援モードは、start_assist を持つ GameMode と AssistRequest の組にして足す。start_assist が返すものは、標準の支援モードと同じ約束
  (uedock/game_mode.py の AssistSession)を守る。始められなければ例外を出す(メイン画面が理由を出し、始めた分も止める)
- 一覧の順に始める。終了ボタンを出す印(AssistRequest.primary)は、最初の1つだけを True にする(標準の一覧もそうなっている)。
  自前の支援モードが最初の1つになる時は、終了ボタンも自分で出す
- 一覧を空にしない(始めるものが無い時は、理由を返して断る)
- 拡張が2つ以上ある時は順に呼び、後の拡張は前の拡張が書き換えた一覧を受け取る
- started の sessions には、自前の支援モードも一覧の順に入る
"""

from __future__ import annotations

from typing import Any


class Extension:
    """プラグインがメイン画面と支援モードに足す処理。必要なものだけを上書きする。"""

    # ---- メイン画面 ----

    def install(self, window: Any) -> None:
        """メイン画面を作った後に1回呼ぶ。"""

    def refresh(self, window: Any, enabled: bool) -> None:
        """プラグインの有効・無効が変わった後に呼ぶ(enabled はこのプラグインが有効か)。"""

    def engine_dialog(self, window: Any, dialog: Any) -> None:
        """「エンジンの登録」画面(uedock/ui/engine_dialog.py)を開く直前に呼ぶ。"""

    def prepare(self, window: Any, requests: list) -> str | None:
        """支援モードを始める直前(思考エンジンの起動より前)。requests は [(GameMode, AssistRequest)]。始められない理由を返すと始めない。

        requests をその場で書き換えると、書き換えた後の一覧で始める(このファイルの初めの「支援モードの差し替え」)。"""
        return None

    def started(self, window: Any, sessions: list) -> None:
        """支援モードを始めた後(sessions は AssistSession の一覧)。"""

    def stopped(self, window: Any) -> None:
        """支援モードを終えた後。"""

    # ---- 支援モード ----

    def client_options(self, game: str, side: str) -> dict:
        """思考エンジンを起動する時に足す設定(ゲームモードごとに意味が決まっている)。"""
        return {}

    def create_worker(self, game: str, side: str, context: dict) -> Any | None:
        """そのサイドの観測ループを作る。None なら標準のものを使う。context はゲームモードが渡す材料。"""
        return None

    def session_ready(self, game: str, session: Any) -> None:
        """支援モードが観測ループを作り終えて、動かす直前。"""

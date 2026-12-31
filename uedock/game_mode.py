"""ゲームモードの登録口。

Universal Engine Dock は「ぷよ」「テトリス」を同じ形のゲームモードとして扱う。標準の2つは uedock/games/ にあり、
プラグインも同じ GameMode を登録できる(スワップ・フュージョンは、この口を使うプラグインとして後から足す)。

1つのゲームモードが持つもの:
- 名前と、同梱する思考エンジン
- 支援モード(認識 → 追跡 → 思考 → オーバーレイ)の始め方
- サイドごとの設定項目(定跡・開幕テンプレなど)の画面
- シミュレーター(練習画面)

共通の枠(メイン画面・ウィンドウ検出・エンジン登録)は、ゲームモードの中身を知らずにこの口だけを使う。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from PySide6 import QtWidgets

    from .capture.game_window import GameWindow
    from .plugin_loader import PluginManager

# サイド(枠)。対戦は 1P・2P、一人用(とことん等)は画面の配置が違うので別の枠にする
SIDES = ("1p", "2p", "solo")
SIDE_LABELS = {"1p": "1P", "2p": "2P", "solo": "一人用"}
# 画面の配置
LAYOUT_VERSUS = "versus"
LAYOUT_SOLO = "solo"
LAYOUT_SIDES = {LAYOUT_VERSUS: ("1p", "2p"), LAYOUT_SOLO: ("solo",)}
# ゲーム種別の「支援なし」
NO_GAME = ""
NO_GAME_LABEL = "支援なし"


@dataclass(frozen=True)
class EngineSpec:
    """思考エンジン1つ。"""

    name: str  # 一覧に出す名前
    exe: Path
    args: tuple[str, ...] = ()  # 起動引数
    weights: Path | None = None  # 評価の重みのファイル(渡し方はゲームモードが決める)
    # 異種戦(対戦の相手が別のゲーム種別。ぷよ対テトリスなど)に対応しているか。登録の時に利用者が決める(既定は対応していない)。
    # 対応していないエンジンは、相手が別種の時は相手を見ずに支援する(一人用と同じ考え方)。対応しているエンジンにだけ、
    # 異種戦の相手の情報を渡す(渡す中身はゲームモードが決める。docs/ENGINE_SPEC.md の「異種戦」)
    mixed: bool = False

    def exists(self) -> bool:
        return self.exe.exists()


@dataclass(frozen=True)
class SimulatorEntry:
    """メイン画面に出すシミュレーター1つ(タブか、別の窓を開くボタン)。"""

    label: str  # タブ・ボタンの文字(「ぷよのシミュレーター」など)
    open: Callable[["QtWidgets.QWidget | None"], "QtWidgets.QWidget"]  # 画面を作って返す(表示は呼んだ側)
    # メイン画面のタブに出すか(オフなら、ボタンを押すと別の窓で開く)。open は初めてタブを開いた時に1回だけ呼び、画面は使い回す。
    # 画面は、隠れている間(hideEvent)は思考エンジンなどを止めること
    embedded: bool = False


@dataclass(frozen=True)
class SideSetup:
    """支援モードを始める時の、1つのサイドの設定。"""

    side: str  # "1p" / "2p" / "solo"
    engine: EngineSpec | None  # 選んだ思考エンジン(見つからなければ None)


@dataclass(frozen=True)
class AssistRequest:
    """支援モードを始める時にゲームモードへ渡すもの。sides はそのゲームモードを選んだサイドだけ。

    opponents は、対戦で相手のサイドが遊んでいるゲームモードの ID。相手を支援しない時は、メイン画面の「このサイドのゲーム」で
    決めたもの(決めていなければ NO_GAME)。相手が別種の時(異種戦)は、
    そのサイドのエンジンが異種戦に対応している時だけ(EngineSpec.mixed)、相手の情報を渡してよい(mixed_battle)。
    """

    layout: str  # LAYOUT_VERSUS / LAYOUT_SOLO
    sides: tuple[SideSetup, ...]
    game_window: "GameWindow | None"  # 見つかったゲームのウィンドウ(無ければ手動キャリブレーションを使う)
    plugins: "PluginManager"
    opponents: Mapping[str, str] = field(default_factory=dict)  # {サイド: 相手のゲームモードの ID}
    debug_log: bool = False  # 認識結果と提案をログに出力する(ログ出力プラグインが有効で、利用者がオンにした時)
    # 同時に始める支援モードのうち最初の1つか。1P がぷよ・2P がテトリスのように2つのゲームモードが同時に動く時、
    # ゲームのタイトルバーに置く終了ボタンは最初の1つだけが出す(重ならないように)。どれか1つが止まれば、
    # メイン画面が残りも止める
    primary: bool = True
    # 有効なプラグインの拡張(uedock/extension.py)。観測ループを作る時などに呼ぶ
    extensions: tuple = ()
    # このリクエストを受け取るゲームモードの ID(異種戦の判定に使う。空なら異種戦とはみなさない)
    game: str = ""

    def setup(self, side: str) -> SideSetup | None:
        """そのサイドの設定。このゲームモードが受け持たないサイドなら None。"""
        return next((s for s in self.sides if s.side == side), None)

    def mixed_opponent(self, side: str) -> str:
        """そのサイドの相手が別のゲーム種別なら、その ID。同じ種別・支援なし・一人用は NO_GAME。

        相手の種別が分からない時(支援なしで「このサイドのゲーム」を決めていない。NO_GAME)は、異種戦とはみなさない。
        """
        if self.layout == LAYOUT_SOLO or not self.game:
            return NO_GAME
        opponent = self.opponents.get(side, NO_GAME)
        return NO_GAME if opponent in (NO_GAME, self.game) else opponent

    def mixed_battle(self, side: str) -> bool:
        """そのサイドが異種戦で、エンジンが異種戦に対応しているか(相手の情報をエンジンへ渡してよいか)。"""
        setup = self.setup(side)
        return bool(self.mixed_opponent(side)) and setup is not None and setup.engine is not None and setup.engine.mixed


class AssistSession(Protocol):
    """支援モード1つ(1つのゲームモードが受け持つサイドの分)。始めるのは2段階:

    1. GameMode.start_assist(request) が思考エンジンを起動して AssistSession を返す。時間がかかることがあり、
       この間メイン画面は見えている(起動中の表示を出している)。始められなければ例外を出す
    2. メイン画面を隠した後で begin() を呼ぶ。ここで画面を読み、オーバーレイを出し、観測を始める
       (メイン画面がゲームに重なったままだと、盤面の位置合わせに写り込む)

    その後、メイン画面は止めることと、動いているかを聞くことだけをする。利用者が終了バッジで止めた時や、
    ゲームのウィンドウが動いて自分で止まった時は、is_running() が False になる。
    """

    def begin(self) -> None: ...

    def stop(self) -> None: ...

    def is_running(self) -> bool: ...


@dataclass(frozen=True)
class GameMode:
    id: str  # "puyo" / "tetris"。設定ファイルに残すので変えない
    name: str  # 画面に出す名前
    # 登録できる思考エンジンの説明(「エンジンの登録」画面に出す。例: 「TBP 互換」)
    engine_protocol: str = ""
    # 同梱する思考エンジン(先頭が既定)。実行ファイルが無いものは一覧に「(見つかりません)」と出す
    builtin_engines: tuple[EngineSpec, ...] = ()
    # 登録にある評価の重み(EngineSpec.weights)をエンジンへ渡すか。渡さないなら「重み…」を押せなくする
    uses_weights: bool = True
    # 支援モードを始める。None はまだ用意が無い(メイン画面は始められない理由を出す)
    start_assist: Callable[[AssistRequest], AssistSession] | None = None
    # サイドごとの設定項目(定跡・開幕テンプレなど)の画面を作る。引数はサイドと親。
    # 画面が set_engine(名前) を持っていれば、そのサイドの思考エンジンが変わるたびにメイン画面が呼ぶ
    # (エンジンによって使えない項目を暗転させる用)。設定はゲームモードが自分で保存し、start_assist で読む
    side_panel: Callable[[str, "QtWidgets.QWidget | None"], "QtWidgets.QWidget"] | None = None
    # 手動キャリブレーション(Switch のキャプチャボード用)を開く。引数は画面の配置(LAYOUT_*)と親。
    # ゲームのウィンドウが見つからない時は、これで決めた位置を使う
    calibrate: Callable[[str, "QtWidgets.QWidget | None"], None] | None = None
    simulators: tuple[SimulatorEntry, ...] = ()
    # 検出したゲームのウィンドウで、このゲームモードを使えるか(例: ぷよぷよeスポーツにテトリスは無い)。
    # 使えない時は、その理由(画面に出す文)を返す。None・空文字は使える。窓口が None なら、どのウィンドウでも使える
    unsupported_reason: Callable[["GameWindow"], str | None] | None = None
    # 異種戦で、相手の情報をエンジンへ渡せる相手のゲームモードの ID(例: ぷよは ("tetris",))。
    # エンジンが異種戦に対応している時(EngineSpec.mixed)だけ渡す。ここに無い相手には、相手を見ずに支援する
    mixed_opponents: tuple[str, ...] = ()

    def default_engine(self) -> str:
        return self.builtin_engines[0].name if self.builtin_engines else ""

    def unavailable_reason(self, window: "GameWindow | None") -> str | None:
        """このウィンドウでは使えない理由。使える時・ウィンドウが見つからない時(キャプチャボード)は None。"""
        if window is None or self.unsupported_reason is None:
            return None
        return self.unsupported_reason(window) or None


def builtin_modes() -> list[GameMode]:
    """標準のゲームモード(ぷよ・テトリス)。"""
    from .games import puyo, tetris

    return [puyo.MODE, tetris.MODE]


def all_modes(plugins: "PluginManager | None" = None) -> dict[str, GameMode]:
    """選べるゲームモード {ID: GameMode}。標準のもの、続いて有効なプラグインが足したもの(同じ ID は標準が優先)。"""
    out = {mode.id: mode for mode in builtin_modes()}
    if plugins is not None:
        for mode in plugins.game_modes():
            out.setdefault(mode.id, mode)
    return out

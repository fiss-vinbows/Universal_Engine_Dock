"""支援モードを始める時の段取り(画面を持たない部分)。

サイドごとの選択(ゲーム種別・思考エンジン)を、ゲームモードごとの AssistRequest にまとめる。
1P がぷよ・2P がテトリスなら、ぷよのゲームモードに 1P だけ、テトリスのゲームモードに 2P だけを渡す。

1P と 2P が別のゲーム種別の対戦を、異種戦と呼ぶ。異種戦の相手の情報は、エンジンが異種戦に対応している時だけ渡す
(EngineSpec.mixed。対応していなければ、相手を見ずに支援する)。メイン画面は mixed_note() の説明をサイドの枠に出す。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .engine_registry import Registry, SideSelection
from .game_mode import LAYOUT_SIDES, LAYOUT_VERSUS, NO_GAME, SIDE_LABELS, AssistRequest, GameMode, SideSetup

if TYPE_CHECKING:
    from .capture.game_window import GameWindow
    from .plugin_loader import PluginManager


def build_requests(
    selection: SideSelection, modes: dict[str, GameMode], registry: Registry, plugins: "PluginManager",
    game_window: "GameWindow | None", debug_log: bool = False, extensions: tuple = (),
) -> tuple[list[tuple[GameMode, AssistRequest]], str | None]:
    """今の選択で始める支援モード [(ゲームモード, 渡すもの)] と、始められない理由(始められるなら None)。

    extensions は有効なプラグインの拡張(uedock/extension.py)。そのまま支援モードへ渡す。
    """
    sides = LAYOUT_SIDES[selection.layout]
    grouped: dict[str, list[SideSetup]] = {}
    for side in sides:
        mode, engine = selection.resolve(side, modes, registry, plugins)
        if mode is None:
            continue
        label = SIDE_LABELS[side]
        if mode.start_assist is None:
            return [], f"{mode.name}の支援モードは、まだ用意されていません({label})"
        reason = mode.unavailable_reason(game_window)
        if reason is not None:
            return [], f"{reason}({label})。ゲーム種別を選び直してください"
        if engine is None:
            return [], f"{label} の思考エンジンが選ばれていません"
        if not engine.exists():
            return [], f"{label} の思考エンジン「{engine.name}」の実行ファイルが見つかりません: {engine.exe}"
        grouped.setdefault(mode.id, []).append(SideSetup(side, engine))
    if not grouped:
        return [], "支援するサイドがありません。ゲーム種別を選んでください"
    opponents: dict[str, str] = {}
    if selection.layout == LAYOUT_VERSUS:
        # 相手を支援しない時も、「このサイドのゲーム」で決めてあれば、その種類を渡す
        opponents = {"1p": selection.played_game("2p"), "2p": selection.played_game("1p")}
    out = []
    for game, setups in grouped.items():
        request = AssistRequest(
            layout=selection.layout,
            sides=tuple(setups),
            game_window=game_window,
            plugins=plugins,
            opponents={s.side: opponents[s.side] for s in setups if s.side in opponents},
            debug_log=debug_log,
            primary=not out,
            extensions=tuple(extensions),
            game=game,
        )
        out.append((modes[game], request))
    return out, None


def mixed_note(selection: SideSelection, side: str, modes: dict[str, GameMode], registry: Registry,
               plugins: "PluginManager | None" = None) -> str:
    """そのサイドが異種戦(対戦で、相手のサイドが別のゲーム種別)なら、メイン画面に出す説明。異種戦でなければ空。

    相手が支援なしの時は、そのサイドの「このサイドのゲーム」を相手の種別とする。決めていなければ、相手の種別が分からないので
    異種戦とはみなさない(AssistRequest.mixed_opponent と同じ)。
    """
    if selection.layout != LAYOUT_VERSUS or side not in LAYOUT_SIDES[LAYOUT_VERSUS]:
        return ""
    other = next(s for s in LAYOUT_SIDES[LAYOUT_VERSUS] if s != side)
    mine, theirs = selection.game(side), selection.played_game(other)
    if NO_GAME in (mine, theirs) or mine == theirs or mine not in modes or theirs not in modes:
        return ""
    _, engine = selection.resolve(side, modes, registry, plugins)
    if engine is None:
        return ""
    opponent = modes[theirs].name
    if engine.mixed and theirs in modes[mine].mixed_opponents:
        return (f"異種戦: 相手は{opponent}です。{engine.name} は異種戦に対応しているので、"
                f"相手が{opponent}であることと自分への予告をエンジンへ伝えます(相手の盤面は読みません)")
    if engine.mixed:
        return (f"異種戦: 相手は{opponent}です。{engine.name} は異種戦に対応していますが、"
                f"{opponent}が相手の時にエンジンへ渡す中身はまだありません。相手の盤面を見ずに支援します")
    return f"異種戦: 相手は{opponent}です。{engine.name} は異種戦に対応していないので、相手の盤面を見ずに支援します"

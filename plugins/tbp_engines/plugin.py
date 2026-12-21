"""TBP エンジンプラグイン: TBP(Tetris Bot Protocol)で動くテトリスの思考エンジンを、思考エンジンの一覧に足す。

本体はもともと TBP のエンジンを動かせるので、このプラグインはエンジンを入れておくだけで、本体の動きは変えない。
有効にすると、中のエンジンがまとめて一覧に並ぶ(「エンジンの登録」に同じ名前があれば、登録の方を使う)。

標準プラグインとして配布物に入れる。ただしエンジンの本体と実行ファイルは入れず、利用者が自分の PC で組み立てる
(手順は <エンジンの名前>/README.md。手元で組み立てたものは tools/build_exe.py の PLUGIN_IGNORE で除く)。
エンジンを足す時は、このフォルダに <エンジンの名前>/ を作って手順書と組み立てのスクリプトを置き、ENGINES に1行足す。
TBP 以外の規格のエンジンは、変換プログラムと一緒に別のプラグインにする。
"""

from pathlib import Path

from uedock.game_mode import EngineSpec
from uedock.i18n import Catalog
from uedock.plugin_api import Plugin

HERE = Path(__file__).resolve().parent

ENGINES = (
    EngineSpec("lemon-tea-2", HERE / "lemon-tea-2" / "lemon-tea-2.exe"),
)

NAME = "TBP エンジン"
ABOUT = "TBP(Tetris Bot Protocol)で動くテトリスの思考エンジンを足します(lemon-tea-2: citrus610 作、MIT License)。"
# 組み立てるまで一覧に何も増えないので、何をすればよいかを「プラグイン」画面に出す
NOT_BUILT = ABOUT + "まだ組み立てていないので、一覧に出ません。手順: plugins/tbp_engines/lemon-tea-2/README.md"

BUILT = tuple(e for e in ENGINES if e.exists())

PLUGIN = Plugin(
    id="tbp_engines",
    name=NAME,
    description=ABOUT if BUILT else NOT_BUILT,
    engines={"tetris": BUILT},
    translations={"en": Catalog({
        NAME: "TBP engines",
        ABOUT: "Adds Tetris engines that speak TBP (Tetris Bot Protocol) (lemon-tea-2 by citrus610, MIT License).",
        NOT_BUILT: "Adds Tetris engines that speak TBP (Tetris Bot Protocol) (lemon-tea-2 by citrus610, MIT License). "
                   "Not built yet, so it is not in the list. Steps: plugins/tbp_engines/lemon-tea-2/README.md (Japanese)",
    })},
)

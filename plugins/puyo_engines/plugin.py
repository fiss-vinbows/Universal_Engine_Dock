"""ぷよエンジンプラグイン: 公開されているぷよぷよの思考エンジンを、本体のぷよの規格につないで一覧に足す。

本体のぷよの規格(docs/ENGINE_SPEC.md の「4. ぷよの規格」)は独自のもので、公開されているエンジンはそのままでは話せない。
このプラグインは、エンジンごとに入出力をつなぐプログラム(ブリッジ)を持つ。手の選び方は配布元のまま変えない。
有効にすると、組み立てたエンジンが一覧に並ぶ(「エンジンの登録」に同じ名前があれば、登録の方を使う)。

標準プラグインとして配布物に入れる。ただしエンジンの本体と実行ファイルは入れず、利用者が自分の PC で組み立てる
(手順は <エンジンの名前>/README.md。手元で組み立てたものは tools/build_exe.py の PLUGIN_IGNORE で除く)。
エンジンを足す時は、このフォルダに <エンジンの名前>/ を作ってブリッジ・手順書・組み立てのスクリプトを置き、ENGINES に1行足す。
組み立てのスクリプトの共通部分は build_common.ps1。
"""

from pathlib import Path

from uedock.game_mode import EngineSpec
from uedock.i18n import Catalog
from uedock.plugin_api import Plugin

HERE = Path(__file__).resolve().parent

ENGINES = (
    # --think-frame は考える量(配布元の切り替えのまま。0〜2 = 軽い、3〜8 = 中、9以上 = 重い。重くても1手 0.2秒ほど)
    EngineSpec("ghoti", HERE / "ghoti" / "ghoti.exe", ("--think-frame", "9")),
    EngineSpec("lys", HERE / "lys" / "lys.exe"),
)

NAME = "ぷよエンジン"
ABOUT = "公開されているぷよぷよの思考エンジンを足します(ghoti: morioprog 作、lys: citrus610 作、どちらも MIT License)。"
ABOUT_EN = "Adds published Puyo Puyo engines (ghoti by morioprog and lys by citrus610, both MIT License)."

BUILT = tuple(e for e in ENGINES if e.exists())
# 組み立てるまで一覧に出ないので、何をすればよいかを「プラグイン」画面に出す
_missing = [e.name for e in ENGINES if e not in BUILT]
DESCRIPTION, DESCRIPTION_EN = ABOUT, ABOUT_EN
if _missing:
    _guides = " / ".join(f"plugins/puyo_engines/{name}/README.md" for name in _missing)
    DESCRIPTION += f"まだ組み立てていないもの: {'、'.join(_missing)}。手順: {_guides}"
    DESCRIPTION_EN += f" Not built yet: {', '.join(_missing)}. Steps: {_guides} (Japanese)"

PLUGIN = Plugin(
    id="puyo_engines",
    name=NAME,
    description=DESCRIPTION,
    engines={"puyo": BUILT},
    translations={"en": Catalog({NAME: "Puyo engines", DESCRIPTION: DESCRIPTION_EN})},
)

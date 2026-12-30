"""ぷよのサイドごとの設定(パネルの表記・定跡・優先度・配ぷよ読みなど)の保存。

設定項目の画面(side_panel.py)が変わるたびに
config/puyo_sides.json へ保存し、支援モードを始める時(session.py)に読む。画面と支援モードが直接つながらないので、
共通のメイン画面はぷよの設定の中身を知らなくてよい。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ...paths import config_dir


def options_path() -> Path:
    return config_dir() / "puyo_sides.json"


@dataclass
class SideOptions:
    language: str = "ja"  # 情報パネルの表記("ja" / "en" / 言語プラグインのキー)
    book: str = ""  # 使う定跡の名前(使わないなら "")
    low_priority: bool = False  # 思考エンジンの優先度を下げる
    haipuyo: bool = False  # 配ぷよ読み(YamaNEKO だけ)
    peek: bool = False  # 相手のツモを覗く(YamaNEKO だけ)
    # 相手の盤面を見る(凝視)。相手がテトリスなど別のゲームの時は切る
    gaze: bool = True

    def search_threads(self, auto: int | None) -> int | None:
        """YamaNEKO に渡す探索スレッド数。いつも自動の値(auto)のまま(None ならエンジンの既定 = 全コア)。

        以前は「CPU の使用」で減らせたが、減らすと思考が次の組ぷよに間に合わず手が遅くなるため、選択をなくした
        (両側とも YamaNEKO の実機で、遅れた手が 12スレッド 4〜11%・6スレッド 39%)。
        保存してある古い値(cpu_use)は読まない。公開済みの全自動プラグインが呼ぶので、この関数は残す。"""
        return auto


def load_all(path: Path | None = None) -> dict[str, SideOptions]:
    """保存してあるサイドごとの設定 {サイド: SideOptions}。読めない項目は既定のまま。"""
    path = options_path() if path is None else path
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, SideOptions] = {}
    if not isinstance(data, dict):
        return out
    kinds = {f.name: f.type for f in fields(SideOptions)}
    for side, item in data.items():
        if not isinstance(item, dict):
            continue
        options = SideOptions()
        for name, value in item.items():
            if name in kinds and isinstance(value, type(getattr(options, name))):
                setattr(options, name, value)
        out[str(side)] = options
    return out


def load(side: str, path: Path | None = None) -> SideOptions:
    return load_all(path).get(side, SideOptions())


def save(side: str, options: SideOptions, path: Path | None = None) -> None:
    path = Path(options_path() if path is None else path)
    everything = load_all(path)
    everything[side] = options
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {s: asdict(o) for s, o in everything.items()}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

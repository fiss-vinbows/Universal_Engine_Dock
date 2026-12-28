"""評価の重みの一覧ファイル(weights.json)。

エンジンが、重みのファイルと同じフォルダに置く。表示名・版・説明などが書いてあり、「エンジンの登録」の「重み…」の画面が
これを読んで並べる(書き方は docs/ENGINE_SPEC.md の「重みの一覧ファイル」)。無いエンジンは、重みをファイルから選ぶ。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

FILE_NAME = "weights.json"
FORMAT = 1
GROUP_MAIN = "main"  # いつも見える所に出す
GROUP_PAST = "past"  # 「過去の版」に折りたたむ


@dataclass(frozen=True)
class WeightsItem:
    """一覧にある重み1つ。"""

    path: Path
    name: str
    version: str = ""
    date: str = ""
    group: str = GROUP_PAST
    recommended: bool = False
    description: str = ""
    name_en: str = ""
    description_en: str = ""

    def shown_name(self, language: str) -> str:
        return self.name if language == "ja" else self.name_en or self.name

    def shown_description(self, language: str) -> str:
        return self.description if language == "ja" else self.description_en or self.description


def load_catalog(folder: Path) -> list[WeightsItem]:
    """フォルダの一覧ファイルを、書いてある順に読む。無い時・読めない時・知らない形式の時は空。

    ファイルが実在しない項目と、フォルダの外を指す項目は飛ばす。
    """
    try:
        data = json.loads((folder / FILE_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("weights"), list):
        return []
    items = []
    for raw in data["weights"]:
        if not isinstance(raw, dict):
            continue

        def text(key: str, source: dict = raw) -> str:
            value = source.get(key)
            return value.strip() if isinstance(value, str) else ""

        file = text("file")
        if not file or any(c in file for c in "/\\:") or not (folder / file).is_file():
            continue
        items.append(WeightsItem(
            folder / file, text("name") or Path(file).stem, text("version"), text("date"),
            GROUP_MAIN if raw.get("group") == GROUP_MAIN else GROUP_PAST, raw.get("recommended") is True,
            text("description"), text("name_en"), text("description_en"),
        ))
    return items


def find_catalog(exe: Path, weights: Path | None) -> list[WeightsItem]:
    """エンジンの重みの一覧。実行ファイルのフォルダ、今の重みのフォルダの順に探す(新しい版の実行ファイルに差し替えた時は、
    その版の一覧を出すため、実行ファイルのフォルダが先)。"""
    for folder in dict.fromkeys([exe.parent, *([weights.parent] if weights is not None else [])]):
        items = load_catalog(folder)
        if items:
            return items
    return []

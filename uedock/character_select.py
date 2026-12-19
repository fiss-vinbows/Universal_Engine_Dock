"""キャラクターセレクト画面で、2P のキャラクターと、ぷよぷよ・テトリスのどちらで遊ぶかを仮想コントローラーで選ぶ(ぷよぷよテトリス2)。

2P のカーソルの位置を画面から読み、1マス動かすたびに読み直して、目的のマスに止まったことを確かめてから A を押す。
決まった回数を送るだけだと、開始位置が違う時(前に選んだキャラクターが残っている時など)や入力を取りこぼした時に、
違うキャラクターで決定してしまうため。読めない時・動かない時は、A を押さずに止めて理由を返す。

カーソルの見分け方: 選んでいるマスは黄色い太枠で囲まれ、枠の上に「1P」「2P」の札が付く。札の横の位置は 1P と 2P で違うので、
2P の札の場所に赤と白があるマスを 2P のカーソルとする。

キャラクターを決定すると、2P の枠が暗くなって「どっちのスタイルであそぶかえらんでね」と、ぷよ(左)とテトリミノ(右)が出る。
最初にどちらが選ばれているかは前回の選択で変わりうるので、黄色い縁の付いた方を読んでから動かす。

続けて「そうさほうほうをえらんでね」と、操作方法(ノーマルA など)のオレンジの帯が出る。操作方法は変えずに、そのまま決定する。
"""

from __future__ import annotations

import json
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import virtual_controller as vc
from .capture.game_window import content_rect, find_game_window
from .capture.screen_capture import ScreenCapture
from .paths import config_dir

OWNER = "character_select"  # 送る権利の名前
SIDE = "2p"

Cell = tuple[int, int]  # (行, 列)。左上が (0, 0)

# キャラクターの名前 → マス(3段目の2〜4番目と7〜9番目は、ゲームで開放するまで選べない)
CHARACTERS: dict[str, Cell] = {
    "りんご": (0, 0), "アルル": (0, 1), "アミティ": (0, 2), "まぐろ": (0, 3), "カーバンクル": (0, 4),
    "ティ": (0, 5), "オー": (0, 6), "エス": (0, 7), "アイ": (0, 8), "ジェイ&エル": (0, 9),
    "シグ": (1, 0), "りすくませんぱい": (1, 1), "すけとうだら": (1, 2), "ウィッチ": (1, 3),
    "ドラコケンタウロス": (1, 4), "ゼット": (1, 5), "クルーク": (1, 6), "レムレス": (1, 7),
    "ラフィーナ": (1, 8), "ルルー": (1, 9),
    "シェゾ": (2, 0), "マール": (2, 1), "エコロ": (2, 2), "アリィ": (2, 3), "ソニック": (2, 4), "フェーリ": (2, 5),
    "サタン": (2, 6), "エックス": (2, 7), "スクエアス": (2, 8), "アコール先生": (2, 9),
    "リデル": (3, 0), "セリリ": (3, 1), "ユウちゃん&レイくん": (3, 2), "ハーピー": (3, 3), "レガムント": (3, 4),
    "さかな王子": (3, 5), "ラフィソル": (3, 6), "あやしいクルーク": (3, 7), "ラグナス": (3, 8), "ローザッテ": (3, 9),
}

# 利用者が決めていない時に使う、思考エンジンの名前の先頭(記号と大文字・小文字を無視) → キャラクター
ENGINE_CHARACTERS: dict[str, str] = {
    "kasugai": "レムレス",
    "yamaneko": "レムレス",
    "coldclear2": "ウィッチ",
    "cc2": "ウィッチ",
}

# マスの配置(描画領域が 1920×1080 の時。実機の画面で測った)
REFERENCE = (1920, 1080)
ROWS, COLS = 4, 10
ORIGIN = (106.7, 602.0)  # 左上のマスの左上
PITCH = (171.9, 101.9)
# マスの左上から見た範囲 (左, 上, 右, 下)
FRAME_BOX = (20, 85, 140, 89)  # 黄色い枠の下の辺
LABEL_BOX = (40, -11, 81, 16)  # 「2P」の札
MIN_YELLOW = 0.7
MIN_RED = 0.2
MIN_WHITE = 0.1

# ぷよぷよ・テトリスの選択(値はゲームモードの ID と同じ)
STYLE_PUYO, STYLE_TETRIS = "puyo", "tetris"
STYLES = (STYLE_PUYO, STYLE_TETRIS)
# 描画領域(1920×1080)での範囲 (左, 上, 右, 下)
PUYO_BOX = (1150, 270, 1315, 425)
TETRIS_BOX = (1470, 270, 1640, 425)
# 2P の枠の中で、選択のアイコン・帯・文字が重ならない所。選択が出ている間は暗くなる
DIM_BOXES = ((985, 240, 1110, 430), (1330, 240, 1460, 350), (1690, 360, 1805, 430), (985, 500, 1110, 540))
MAX_DIM = 135  # 暗い時の明るさの上限(白が 100 くらいになる)
CONTROL_BOX = (1195, 366, 1595, 415)  # 操作方法の名前が出るオレンジの帯
MIN_ORANGE = 0.5
MIN_ICON = 0.08  # ぷよの緑・テトリミノの紫の割合
MIN_RING = 0.03  # 選ばれている方の黄色い縁の割合

TAP_S = 0.08  # 押している長さ
POLL_S = 0.05
MOVE_TIMEOUT_S = 0.6  # 押した後、カーソルが動くのを待つ長さ
READ_TIMEOUT_S = 1.5  # カーソルが読めるのを待つ長さ
STYLE_TIMEOUT_S = 4.0  # キャラクターを決定してから、ぷよぷよ・テトリスの選択が出るのを待つ長さ
STYLE_CLOSE_S = 2.0  # 決定してから、選択が消えるのを待つ長さ
MAX_MISSES = 3  # 続けてこの回数押しても動かなければ止める
MAX_TAPS = 30


class CharacterSelectError(Exception):
    """キャラクターを選べなかった(理由を文に含める)。"""


def character_label(cell: Cell) -> str:
    """画面に出すキャラクターの名前と位置(名前が分からなければ位置だけ)。"""
    place = f"{cell[0] + 1}-{cell[1] + 1}"  # 段-左からの番号
    name = next((n for n, c in CHARACTERS.items() if c == cell), None)
    return place if name is None else f"{name}({place})"


def settings_path() -> Path:
    return config_dir() / "characters.json"


def _load_settings(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_character(game: str, engine: str, cell: Cell | None, path: Path | None = None) -> None:
    """その思考エンジンで使うキャラクターのマスを覚える(None は「決めない」)。"""
    path = settings_path() if path is None else path
    data = _load_settings(path)
    data[f"{game}/{engine}"] = None if cell is None else list(cell)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def character_for(game: str, engine: str, path: Path | None = None) -> Cell | None:
    """その思考エンジンで使うキャラクターのマス。利用者が決めたもの、無ければ既定(どちらも無ければ None)。"""
    data = _load_settings(settings_path() if path is None else path)
    key = f"{game}/{engine}"
    if key in data:
        value = data[key]
        if value is None:
            return None
        if (isinstance(value, list) and len(value) == 2 and all(type(v) is int for v in value)
                and 0 <= value[0] < ROWS and 0 <= value[1] < COLS):
            return value[0], value[1]
    name = default_character(engine)
    return None if name is None else CHARACTERS[name]


def default_character(name: str) -> str | None:
    """その思考エンジンの既定のキャラクターの名前(無ければ None)。"""
    norm = "".join(c for c in unicodedata.normalize("NFKC", name).lower() if c.isalnum())
    return next((chara for key, chara in ENGINE_CHARACTERS.items() if norm.startswith(key)), None)


def find_cursor(frame: np.ndarray) -> Cell | None:
    """ゲームのクライアント領域の画像(BGR)から、2P のカーソルのマスを読む。

    キャラクターセレクト画面でない時・1つに決まらない時は None。
    """
    height, width = frame.shape[:2]
    left, top, scale = content_rect(width, height, REFERENCE)

    def crop(row: int, col: int, box: tuple[int, int, int, int]) -> np.ndarray:
        x = ORIGIN[0] + PITCH[0] * col
        y = ORIGIN[1] + PITCH[1] * row
        x0, x1 = (round(left + (x + v) * scale) for v in (box[0], box[2]))
        y0, y1 = (round(top + (y + v) * scale) for v in (box[1], box[3]))
        return frame[y0:max(y1, y0 + 1), x0:max(x1, x0 + 1)].reshape(-1, 3).astype(np.int16)

    found = []
    for row in range(ROWS):
        for col in range(COLS):
            b, g, r = crop(row, col, FRAME_BOX).T  # 枠は光って、黄色から白の間で変わる
            if not b.size or np.mean((r > 220) & (g > 190)) < MIN_YELLOW:
                continue
            b, g, r = crop(row, col, LABEL_BOX).T
            red = np.mean((r > 150) & (g < 90) & (b < 130))
            white = np.mean((r > 225) & (g > 215) & (b > 215))
            if red >= MIN_RED and white >= MIN_WHITE:
                found.append((row, col))
    return found[0] if len(found) == 1 else None


def _cropper(frame: np.ndarray) -> Callable[[tuple[int, int, int, int]], np.ndarray]:
    """1920×1080 の範囲を渡すと、その中の画素(N×3、BGR)を返す関数。"""
    height, width = frame.shape[:2]
    left, top, scale = content_rect(width, height, REFERENCE)

    def crop(box: tuple[int, int, int, int]) -> np.ndarray:
        x0, y0, x1, y1 = box
        area = frame[round(top + y0 * scale):round(top + y1 * scale), round(left + x0 * scale):round(left + x1 * scale)]
        return area.reshape(-1, 3).astype(np.int16)

    return crop


def _dimmed(crop: Callable[[tuple[int, int, int, int]], np.ndarray]) -> bool:
    """2P の枠が、選択が出ている時の暗さか。

    キャラクターの絵は枠のどこにでも重なる(ゼットの腕は左上の「2P」に重なる)ので、1か所の色では決めない。
    選択が出ている間は絵も背景も暗くなるので、明るい画素がほとんど無い場所を数える。1か所はマウスの矢印などが重なってもよい。
    """
    areas = [crop(box) for box in DIM_BOXES]
    return sum(bool(a.size) and np.mean(a.max(1) > MAX_DIM) < 0.05 for a in areas) >= len(areas) - 1


def find_control(frame: np.ndarray) -> bool | None:
    """2P の操作方法の選択が出ていれば True、出ていなければ None。"""
    crop = _cropper(frame)
    if not _dimmed(crop):
        return None
    b, g, r = crop(CONTROL_BOX).T
    return True if np.mean((r > 225) & (g > 90) & (g < 215) & (b < 130)) >= MIN_ORANGE else None


def find_style(frame: np.ndarray) -> str | None:
    """2P のぷよぷよ・テトリスの選択で、今選ばれている方(STYLE_*)。選択が出ていない時・読めない時は None。"""
    crop = _cropper(frame)
    if not _dimmed(crop):
        return None
    puyo, tetris = crop(PUYO_BOX), crop(TETRIS_BOX)
    b, g, r = puyo.T
    if np.mean((g > 170) & (r < 130) & (b < 90)) < MIN_ICON:
        return None
    b, g, r = tetris.T
    if np.mean((r > 120) & (g < 110) & (b > 170)) < MIN_ICON:
        return None

    def ring(area: np.ndarray) -> float:
        b, g, r = area.T
        return float(np.mean((r > 220) & (g > 200) & (r - b > 50)))  # 縁が光って薄い黄色になっても数える

    on_puyo, on_tetris = ring(puyo), ring(tetris)
    if max(on_puyo, on_tetris) < MIN_RING or min(on_puyo, on_tetris) > max(on_puyo, on_tetris) / 3:
        return None
    return STYLE_PUYO if on_puyo > on_tetris else STYLE_TETRIS


def next_button(now: Cell, target: Cell) -> str:
    """目的のマスへ近づく十字キー。縦を先に合わせる(選べないマスのある段を、横に通らないように)。"""
    if now[0] != target[0]:
        return "DOWN" if now[0] < target[0] else "UP"
    return "RIGHT" if now[1] < target[1] else "LEFT"


class _Runner:
    def __init__(self, read: Callable[[], Cell | None], read_style: Callable[[], str | None],
                 read_control: Callable[[], bool | None], tap: Callable[[str], None], cancelled: Callable[[], bool], sleep: Callable[[float], None], clock: Callable[[], float]) -> None:
        self.read, self.read_style, self.read_control, self.tap = read, read_style, read_control, tap
        self.cancelled, self.sleep, self.clock = cancelled, sleep, clock

    def _check(self) -> None:
        if self.cancelled():
            raise CharacterSelectError("キャラクターの選択を中止しました")

    def _stable(self, read: Callable[[], Any], timeout: float, error: str) -> Any:
        """続けて2回同じに読めた値。読めなければ error の理由で止める。"""
        end = self.clock() + timeout
        last = None
        while True:
            self._check()
            value = read()
            if value is not None and value == last:
                return value
            last = value
            if self.clock() >= end:
                raise CharacterSelectError(error)
            self.sleep(POLL_S)

    def _wait(self, done: Callable[[], bool], timeout: float) -> bool:
        end = self.clock() + timeout
        while self.clock() < end:
            self._check()
            if done():
                return True
            self.sleep(POLL_S)
        return False

    def _go(self, read: Callable[[], Any], target: Any, button: Callable[[Any], str], timeout: float, lost: str) -> None:
        """読み直しながら target まで動かし、着いたことを確かめて A を押す。"""
        now = self._stable(read, timeout, lost)
        misses = 0
        for _ in range(MAX_TAPS):
            if now == target:
                self._check()
                self.tap("A")
                return
            self.tap(button(now))
            misses = 0 if self._wait(lambda before=now: read() not in (None, before), MOVE_TIMEOUT_S) else misses + 1
            if misses >= MAX_MISSES:
                raise CharacterSelectError("2P のカーソルが動きません(仮想コントローラーが 2P に割り当てられているか確かめてください)")
            now = self._stable(read, READ_TIMEOUT_S, lost)
        raise CharacterSelectError("目的のキャラクターにたどり着けませんでした")

    def run(self, target: Cell, style: str | None) -> None:
        # もう後の選択が出ていれば、そこから始める(マスのカーソルも見えたままなので、後の画面から先に確かめる)
        if style is not None and self.read_control() is not None:
            self._decide_control()
            return
        if self.read_style() is None:
            self._go(self.read, target, lambda now: next_button(now, target), READ_TIMEOUT_S,
                     "2P のカーソルが見つかりません(キャラクターセレクト画面で押してください)")
        if style is None:
            return
        self._go(self.read_style, style, lambda now: "RIGHT" if style == STYLE_TETRIS else "LEFT", STYLE_TIMEOUT_S,
                 "ぷよぷよ・テトリスの選択画面を読めません")
        # 決定できたら選択画面が消える。消えなくても押し直さない(遅れて消えた時に、次の画面へ A を送ってしまうため)
        if not self._wait(lambda: self.read_style() is None, STYLE_CLOSE_S):
            raise CharacterSelectError("ぷよぷよ・テトリスの決定を確かめられませんでした")
        self._decide_control()

    def _decide_control(self) -> None:
        """操作方法の選択が出たら、変えずにそのまま決定する。"""
        self._stable(self.read_control, STYLE_TIMEOUT_S, "操作方法の選択画面を読めません")
        self._check()
        self.tap("A")
        if not self._wait(lambda: self.read_control() is None, STYLE_CLOSE_S):
            raise CharacterSelectError("操作方法の決定を確かめられませんでした")


def move_and_decide(target: Cell, read: Callable[[], Cell | None], tap: Callable[[str], None],
                    cancelled: Callable[[], bool] = lambda: False, sleep: Callable[[float], None] = time.sleep,
                    clock: Callable[[], float] = time.monotonic, style: str | None = None,
                    read_style: Callable[[], str | None] = lambda: None,
                    read_control: Callable[[], bool | None] = lambda: None) -> None:
    """カーソルを target へ動かして決定し、style があればぷよぷよ・テトリスを選び、操作方法もそのまま決定する。

    着いたことを確かめてから A を押す。できなければ CharacterSelectError。
    """
    _Runner(read, read_style, read_control, tap, cancelled, sleep, clock).run(target, style)


def select_character(target: Cell, stop: threading.Event, style: str | None = None) -> None:
    """ゲームの画面を読みながら、2P のキャラクター(target のマス)と style(STYLE_*。None なら選ばない)を選んで決定する。

    終わるまで戻らないので、別のスレッドで呼ぶ。
    """
    hub = vc.hub()
    # 人がボタンを押して始めるので、ほかの機能が使っていても一時的に借りる
    if not hub.acquire(SIDE, OWNER, interrupt=True):
        raise CharacterSelectError("2P の仮想コントローラーは、ほかの機能が使用中です")

    def tap(button: str) -> None:
        hub.press(SIDE, button, OWNER)
        time.sleep(TAP_S)
        hub.release(SIDE, button, OWNER)

    try:
        with ScreenCapture() as capture:
            def frame() -> np.ndarray:
                window = find_game_window()
                if window is None:
                    raise CharacterSelectError("ゲームのウィンドウが見つかりません")
                return capture.grab_bgr(window.region())

            move_and_decide(target, lambda: find_cursor(frame()), tap, stop.is_set, style=style,
                            read_style=lambda: find_style(frame()), read_control=lambda: find_control(frame()))
    except vc.VirtualControllerError as exc:
        if stop.is_set():  # 中止と同時に、人がほかのボタンを押して権利を借りた
            raise CharacterSelectError("キャラクターの選択を中止しました") from exc
        raise CharacterSelectError(f"押せませんでした: {exc}") from exc
    finally:
        hub.release_owner(SIDE, OWNER)

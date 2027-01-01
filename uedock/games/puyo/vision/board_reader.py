"""盤面・予告おじゃま・ネクストの読み取り

キャプチャ画像と BoardGeometry から、
  - 13段×6列の各マスの内容(ゲーム上の色名 / garbage / empty)
  - 盤面上部の帯に表示される予告おじゃまの個数
  - ネクスト枠の組ぷよ(子, 軸)
を読み取る。ここで返すのは「画面に見えているもの」そのままで、落下中の
組ぷよの除外や連鎖中の判定は呼び出し側(app)が時系列を見て行う。

13段目(row=0)について: ゲーム画面では隠し段でぷよは描かれず、その位置には
予告おじゃまが表示される。この段は盤面としては常に空として扱う。
12段目3列目には赤い「×」の窒息マークが常に描かれており赤ぷよと誤認しうる
ため、そのマスだけ cell_classifier の×マーク判定(白い目が無ければ空)を使う。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ..capture.geometry import BoardGeometry
from ..engine.puyo_field import COLS, ROWS
from . import vision_native
from .banner_detector import AllClearBannerDetector, BannerBackground, BannerMatch, default_detector
from .cell_classifier import (
    COLORED_S_MIN,
    COLORED_V_MIN,
    EMPTY,
    EYE_WHITE_FRAC_MIN,
    GAME_COLORS,
    GARBAGE,
    GRAY_S_MAX,
    GRAY_V_MIN,
    UNKNOWN,
    classify_cell_hsv,
    eye_white_fraction,
    white_fraction,
)
from .pending_icons import BAND_H as ICON_BAND_H
from .pending_icons import default_reader as default_icon_reader

# 窒息点(12段目3列目)。row=1 が12段目
CROSS_MARK_CELL = (1, 2)

WARP_CELL_PX = 32  # pending_icons.CELL_PX と同じ(予告アイコンの帯を盤面と同じ切り出しから取る)
# 予告おじゃま帯(=13段目の位置)を含めて上に1段ぶん切り出す(row 0 = 予告帯/13段目, row 1.. = 12段目..)
ROWS_ABOVE = 1
# 予告帯の上端には盤面枠の白い縁が入るため、この比率ぶん上を捨てる
BAND_TOP_TRIM_RATIO = 0.15

# 予告おじゃまは13段目の位置の帯に、列にそろえて横一列に並ぶ(半透明のものもある)。
# アイコンの種類(小=1・大=6・岩=30・星=180・王冠=720)は pending_icons が見本との一致で見分けて個数に換算する
# 見分けられなかった列(月・彗星など見本の無いもの、強い演出の下)は
# 従来どおり白画素の割合がこの閾値以上なら1個とみなす。
PENDING_GARBAGE_WHITE_FRAC_MIN = 0.30

# 「全消し」の文字に重なった灰色のブロック(ぷよ対テトリスのおじゃま)。ブロックは半透明で、文字が透けて見えるので、
# 文字の画素として除かれて空と読まれ、上に積んだブロックも浮いているとして確定盤面から外れた(2026-12-06、
# 4列目の9〜12段目のブロックが見えず、塞がった列の向こうへ動かそうとして置きミスした)。
# 文字の背景(テンプレートでインクの無い所)の画素は、ブロックが重なると灰色になる(実測: ブロックあり 0.81〜0.86、
# ブロックなし 0.18 以下)。背景の画素が少ないマス(10段目など文字でほぼ埋まるマス)は色で決められないので、
# 上がおじゃまで下が埋まっている(またはいちばん下)なら、浮いたブロックは無いのでおじゃまとする
BANNER_GARBAGE_BG_PX_MIN = 300  # 背景の画素がこれ以上あるマスだけ色で決める(1マス 32×32=1024px)
BANNER_GARBAGE_GRAY_FRAC_MIN = 0.6
# 文字の下が空の時の見た目を覚えて比べる(BannerBackground)。背景の画素が少ないマス(「消」の字の下の 4列目10段目など)は
# 色で決められず、2026-12-06 19:39 の実機で 4列目の 9・10段目のブロックを空と読み、塞がった4列目の向こうへ動かそうとして
# 置きミスした。空のマスは毎回画素まで同じに見え(違い 0)、ブロック・ぷよのあるマスは画素の 23% 以上が違った(隣のブロックの
# ふちのはみ出しは 6%)
BANNER_REF_DIFF = 40  # 明るさか鮮やかさがこれより違う画素を「違う」とする
BANNER_REF_CHANGED_FRAC_MIN = 0.15  # 違う画素がこれ以上なら、そのマスに何かある
BANNER_REF_STILL_FRAMES = 30  # 見た目が変わらずこのフレーム数(約1秒)続いたマスだけ覚える(落ちている組ぷよを覚えない)
BANNER_REF_STILL_DIFF = 3.0  # 前のフレームとの違いの平均がこれ未満なら「変わらない」
BANNER_REF_ANCHOR_MOVE_MAX = 3  # 文字の位置がこれより動いたら覚え直す(同じ文字でも位置の推定は 1〜2px 揺れる)
BANNER_REF_COLORED_FRAC_MIN = 0.5  # 違う画素のうち色の付いた画素がこれ以上なら色ぷよ
BANNER_REF_GRAY_FRAC_MIN = 0.4  # 違う画素のうち灰色の画素がこれ以上で、
BANNER_REF_PALE_FRAC_MAX = 0.3  # 淡い色(灰色でも色ぷよの色でもない)の画素がこれ以下ならおじゃま。
# 実測: ブロックは灰色 0.46〜1.00・淡い色 0.18 以下。相手の攻撃の光は灰色 0.09〜0.12・淡い色 0.49〜0.79。どちらでもないマスは
# 覚えた見た目では決めず、これまでの判定に任せる。上の方に読めないマスがある(攻撃の光が重なっている)フレームでは比べない
# (光が重なった黄ぷよは灰色 0.40・淡い色 0.19 でブロックと見分けられなかった)
BANNER_REF_EFFECT_ROWS = 4

# 盤面を覆う演出(全消し直後のキャラクターのカットイン等)は、顔や服が色ぷよとして読まれる。
# 本物のぷよには必ず白い目があるので、「色と判定されたが白い目が無いセル」の位置を返し、
# tracker 側で「確定盤面に入りうる位置」にあるものを数える


@dataclass
class BoardReading:
    cells: list[list[str]]  # [row][col]。row=0 が13段目(常に empty)
    pending_garbage: int  # 予告おじゃまの個数(小ぷよ換算。アイコンの種類ごとの個数の合計)
    garbage_white_fracs: list[float] = field(default_factory=list)  # 予告帯の列ごとの白割合
    pending_icons: tuple[str, ...] = ()  # 予告帯で見分けたアイコンの種類(左から順)
    eyeless_cells: frozenset[tuple[int, int]] = frozenset()  # 色と判定されたが白い目が無いセル (row, col)
    banner_score: float = 0.0  # 「全消し」の文字の一致度(0 なら文字なし)。文字の画素は分類から除いてある


def _count_pending_garbage(band_hsv: np.ndarray, cell_px: int) -> tuple[int, list[float]]:
    """予告帯を列ごとに見て、白いぷよがある列を数える。列ごとの白割合も返す(デバッグ用)。"""
    fracs = [white_fraction(band_hsv[:, col * cell_px : (col + 1) * cell_px]) for col in range(COLS)]
    return sum(1 for f in fracs if f >= PENDING_GARBAGE_WHITE_FRAC_MIN), fracs


def read_board(
    frame_bgr: np.ndarray, geometry: BoardGeometry, origin: tuple[int, int] = (0, 0),
    banner_detector: AllClearBannerDetector | None = None,
) -> BoardReading:
    """キャプチャ画像から盤面を読む。origin は frame の左上の画面座標。

    banner_detector を渡すと「全消し」の文字を盤面ごとに追跡する(隠れても位置を覚える)。
    省略時は状態を持たない共有の検出器を使う。"""
    # 予告アイコンは13段目の帯の上にはみ出すので、もう1段上まで1回で切り出し、盤面はその下を使う
    # (段の整数倍の平行移動なので、rows_above=ROWS_ABOVE で切り出した画像と画素まで同じ)
    warped_tall = geometry.warp(frame_bgr, cell_px=WARP_CELL_PX, rows_above=ROWS_ABOVE + 1, origin=origin)
    warped = warped_tall[WARP_CELL_PX:]
    hsv = cv2.cvtColor(warped, cv2.COLOR_BGR2HSV)
    # 「全消し」の文字が見えていれば、その画素を背景(彩度0・明度0)にして分類から除く。
    # 文字はぷよより奥に描かれるので、残った画素だけで手前のぷよを通常どおり読める
    if banner_detector is not None:
        banner_mask, banner_score = banner_detector.observe(warped)
    else:
        found = default_detector().find(warped)
        banner_mask = default_detector().pixel_mask(warped, found) if found is not None else None
        banner_score = found.score if found is not None else 0.0
    hsv_raw = hsv
    if banner_mask is not None:
        hsv = hsv.copy()
        hsv[banner_mask] = 0
    match = banner_detector.active if banner_detector is not None else found

    cells, eyeless, fracs = vision_native.read_cells(hsv_raw, banner_mask) or _read_cells(hsv, hsv_raw)
    if banner_mask is not None and match is not None:
        detector = banner_detector if banner_detector is not None else default_detector()
        # 盤面ごとの検出器があれば、文字の下が空の時の見た目と比べる(状態を持たない共有の検出器では覚えない)
        background = banner_detector.background if banner_detector is not None else None
        _fix_under_banner(cells, hsv_raw, banner_mask, detector.ink_area(hsv_raw.shape, match), background, match)
    elif banner_detector is not None:
        banner_detector.background.prev = None  # 文字が無い間は「止まっている」の数えをやめる(覚えた見た目は残す)

    icon_band = warped_tall[:ICON_BAND_H]
    icons = default_icon_reader().read(icon_band)
    pending = icons.value() + sum(
        1 for col, frac in enumerate(fracs) if frac >= PENDING_GARBAGE_WHITE_FRAC_MIN and not icons.column_has_icon(col)
    )
    return BoardReading(
        cells=cells, pending_garbage=pending, garbage_white_fracs=fracs, eyeless_cells=frozenset(eyeless),
        banner_score=banner_score, pending_icons=icons.kinds,
    )


def _read_cells(hsv: np.ndarray, hsv_raw: np.ndarray) -> tuple[list[list[str]], set[tuple[int, int]], list[float]]:
    """全部のマスの判定・色なのに白い目が無いマス・予告帯の列ごとの白割合。hsv は「全消し」の文字を除いた画素、hsv_raw は除く前。
    vision_native.read_cells の Python 版(規則を変える時は両方を変える)。"""
    cells: list[list[str]] = []
    eyeless: set[tuple[int, int]] = set()
    for row in range(ROWS):
        line: list[str] = []
        for col in range(COLS):
            if row == 0:
                line.append(EMPTY)
                continue
            r0 = row * WARP_CELL_PX
            c0 = col * WARP_CELL_PX
            cell = hsv[r0 : r0 + WARP_CELL_PX, c0 : c0 + WARP_CELL_PX]
            label = classify_cell_hsv(cell, cross_mark=(row, col) == CROSS_MARK_CELL)
            # 目の有無は文字を除く前の画素で見る(文字の白と重なった目を除くと本物のぷよが目なしになる)
            if label in GAME_COLORS and eye_white_fraction(hsv_raw[r0 : r0 + WARP_CELL_PX, c0 : c0 + WARP_CELL_PX]) < EYE_WHITE_FRAC_MIN:
                eyeless.add((row, col))
            line.append(label)
        cells.append(line)
    band = hsv[int(WARP_CELL_PX * BAND_TOP_TRIM_RATIO) : WARP_CELL_PX, :]
    _, fracs = _count_pending_garbage(band, WARP_CELL_PX)
    return cells, eyeless, fracs


def _fix_under_banner(
    cells: list[list[str]], hsv_raw: np.ndarray, banner_mask: np.ndarray, ink: np.ndarray, bg: BannerBackground | None, match: BannerMatch
) -> None:
    """「全消し」の文字に重なって空と読んだマスを直す(cells をその場で書き換える)。bg があれば、空の時の見た目と比べ、今の見た目を覚える。"""
    if bg is not None:
        _prepare_background(bg, hsv_raw, (match.x, match.y))
    now = hsv_raw.astype(np.int16)
    if not vision_native.fix_under_banner(cells, hsv_raw, banner_mask, ink, bg):
        judged = _judge_by_background(cells, hsv_raw, now, banner_mask, bg) if bg is not None else set()
        _garbage_under_banner(cells, hsv_raw, banner_mask, ink, skip=judged)
    if bg is not None:
        bg.prev = now


def _prepare_background(bg: BannerBackground, hsv_raw: np.ndarray, anchor: tuple[int, int]) -> None:
    """文字の位置が大きく動いたら忘れ、覚える場所が無ければ作る。"""
    if bg.anchor is not None and max(abs(anchor[0] - bg.anchor[0]), abs(anchor[1] - bg.anchor[1])) > BANNER_REF_ANCHOR_MOVE_MAX:
        bg.reset()
    if bg.ref is None or bg.ref.shape != hsv_raw.shape:
        bg.reset()
        bg.anchor = anchor
        bg.ref = np.zeros(hsv_raw.shape, dtype=np.int16)
        bg.known = np.zeros((ROWS, COLS), dtype=bool)
        bg.still = np.zeros((ROWS, COLS), dtype=np.int32)


def _covered_cells(banner_mask: np.ndarray) -> list[tuple[int, int]]:
    """文字が少しでも重なるマス(13段目を除く)。"""
    px = WARP_CELL_PX
    return [
        (row, col)
        for row in range(1, ROWS)
        for col in range(COLS)
        if banner_mask[row * px : row * px + px, col * px : col * px + px].any()
    ]


def _judge_by_background(
    cells: list[list[str]], hsv_raw: np.ndarray, now: np.ndarray, banner_mask: np.ndarray, bg: BannerBackground
) -> set[tuple[int, int]]:
    """文字に重なって空と読んだマスを、覚えた「空の時の見た目」と比べて直す(cells をその場で書き換える)。
    違う画素が多ければ、色の付いた画素が多いなら色ぷよ、灰色が多いならおじゃま。覚えた見た目で決めたマス(空のままも含む)を返す。
    あわせて、今のフレームから空の見た目を覚える。now は hsv_raw を int16 にしたもの。"""
    px = WARP_CELL_PX
    covered = _covered_cells(banner_mask)
    original = [row[:] for row in cells]

    # 比べる。文字が消えかけている(覚えたマスのほとんどが違って見える)時は使わない
    changed: dict[tuple[int, int], np.ndarray] = {}
    for row, col in covered:
        if not bg.known[row, col]:
            continue
        sl = (slice(row * px, row * px + px), slice(col * px, col * px + px))
        d = np.abs(now[sl] - bg.ref[sl])
        changed[(row, col)] = (d[..., 2] > BANNER_REF_DIFF) | (d[..., 1] > BANNER_REF_DIFF)
    judged: set[tuple[int, int]] = set()
    differing = [rc for rc, ch in changed.items() if float(ch.mean()) >= BANNER_REF_CHANGED_FRAC_MIN]
    effect = any(c == UNKNOWN for line in cells[:BANNER_REF_EFFECT_ROWS] for c in line)
    if changed and len(differing) * 2 <= len(changed) and not effect:
        for (row, col), ch in changed.items():
            if cells[row][col] != EMPTY:
                continue
            if (row, col) not in differing:
                judged.add((row, col))  # 空の時と同じ見た目: 空のまま
                continue
            sl = (slice(row * px, row * px + px), slice(col * px, col * px + px))
            cell = hsv_raw[sl]
            n = float(ch.sum())
            colored = float(((cell[..., 1] > COLORED_S_MIN) & (cell[..., 2] > COLORED_V_MIN) & ch).sum()) / n
            gray = float(((cell[..., 1] < GRAY_S_MAX) & (cell[..., 2] >= GRAY_V_MIN) & ch).sum()) / n
            if colored >= BANNER_REF_COLORED_FRAC_MIN:
                patch = cell.copy()
                patch[~ch] = 0
                label = classify_cell_hsv(patch)
                if label in GAME_COLORS:
                    cells[row][col] = label
                    judged.add((row, col))
            elif gray >= BANNER_REF_GRAY_FRAC_MIN and 1.0 - colored - gray <= BANNER_REF_PALE_FRAC_MAX:
                cells[row][col] = GARBAGE
                judged.add((row, col))

    # 覚える: その列で文字より下のいちばん上のマスが空(=重力で、文字の下のマスも空)で、見た目が約1秒変わらないマス
    covered_set = set(covered)
    for row, col in covered:
        sl = (slice(row * px, row * px + px), slice(col * px, col * px + px))
        if bg.prev is not None and float(np.abs(now[sl] - bg.prev[sl]).mean()) < BANNER_REF_STILL_DIFF:
            bg.still[row, col] += 1
        else:
            bg.still[row, col] = 0
        below = row + 1
        while below < ROWS and (below, col) in covered_set:
            below += 1
        below_empty = below >= ROWS or original[below][col] == EMPTY
        if below < ROWS and below_empty and bg.still[row, col] >= BANNER_REF_STILL_FRAMES:
            bg.ref[sl] = now[sl]
            bg.known[row, col] = True
    return judged


def _garbage_under_banner(
    cells: list[list[str]], hsv_raw: np.ndarray, banner_mask: np.ndarray, ink: np.ndarray, skip: set[tuple[int, int]] = frozenset()
) -> None:
    """「全消し」の文字に重なって空と読んだ灰色のブロックを、おじゃまに直す(cells をその場で書き換える)。
    skip のマスは、覚えた見た目と比べて決めたので触らない。"""
    px = WARP_CELL_PX
    gray_all = (hsv_raw[..., 1] < GRAY_S_MAX) & (hsv_raw[..., 2] >= GRAY_V_MIN)
    covered: set[tuple[int, int]] = set()
    for row in range(1, ROWS):
        for col in range(COLS):
            if cells[row][col] != EMPTY:
                continue
            sl = (slice(row * px, row * px + px), slice(col * px, col * px + px))
            if not banner_mask[sl].any() or (row, col) in skip:
                continue
            covered.add((row, col))
            bg = ~ink[sl]
            if int(bg.sum()) >= BANNER_GARBAGE_BG_PX_MIN and float(gray_all[sl][bg].mean()) >= BANNER_GARBAGE_GRAY_FRAC_MIN:
                cells[row][col] = GARBAGE
    # 色で決められなかったマス: 上がおじゃまで、下が埋まっている(いちばん下を含む)なら、間もおじゃま
    for col in range(COLS):
        row = 1
        while row < ROWS:
            if (row, col) not in covered or cells[row][col] != EMPTY:
                row += 1
                continue
            end = row
            while end + 1 < ROWS and (end + 1, col) in covered and cells[end + 1][col] == EMPTY:
                end += 1
            above = cells[row - 1][col] if row - 1 >= 1 else EMPTY
            below_filled = end + 1 >= ROWS or cells[end + 1][col] != EMPTY
            if above == GARBAGE and below_filled:
                for r in range(row, end + 1):
                    cells[r][col] = GARBAGE
            row = end + 1


def read_next(frame_bgr: np.ndarray, rect: tuple[int, int, int, int], origin: tuple[int, int] = (0, 0)) -> tuple[str, str]:
    """ネクスト枠(縦2ぷよ)から (子ぷよの色, 軸ぷよの色) を読む。上が子、下が軸。"""
    x, y, w, h = rect
    x -= origin[0]
    y -= origin[1]
    crop = frame_bgr[y : y + h, x : x + w]
    if crop.size == 0 or h < 2:
        # 枠がキャプチャ範囲の外か大きさが不正(キャリブレーション不良)。落とさず unknown を返す
        return UNKNOWN, UNKNOWN
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    pair = vision_native.read_next(hsv)
    if pair is not None:
        return pair
    half = h // 2
    child = classify_cell_hsv(hsv[:half], require_eyes=True, reject_ghost=False)
    axis = classify_cell_hsv(hsv[half:], require_eyes=True, reject_ghost=False)
    return child, axis


def cells_to_text(cells: list[list[str]]) -> str:
    """デバッグ表示用: 1文字表記で行ごとに並べる。"""
    short = {"red": "R", "yellow": "Y", "green": "G", "blue": "B", "purple": "P", "garbage": "#", "empty": ".", "unknown": "?"}
    return "\n".join("".join(short.get(c, "?") for c in row) for row in cells)

"""テトリスの画面の読み取り(1枚の画面 → 盤面・操作中のミノ・HOLD・NEXT)。

支援モードの観測ループ(worker.py)と、撮影と読み取りだけをする子プロセス(recognize_process.py)が recognize() を使う。
画面の部品(PySide6)は読み込まない。何回分もの読み取りを比べる判断(固定の検出・ライン消去の予測など)は worker.py にある。

読み取りは、Rust 製の tetris_vision.dll(native/tetris-vision/。窓口は vision/vision_native.py)で行う。ここにある Python 版は、
DLL が使えない時の代わりと、突き合わせの基準。規則を変える時は両方を変える(tests/tetris/test_recognize_native.py)。
Python 版の画素の計算は vision/ にあり、ここは読んだマスの並びから、置かれたブロックと操作中のミノを見分ける。
"""

from __future__ import annotations

import colorsys
import statistics
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np

from uedock.capture.screen_capture import CaptureRegion
from uedock.capture.tetris_capture import TetrisCapture
from uedock.games.tetris.capture.calibrate import CalibrationResult
from uedock.games.tetris.engine.board_state import BoardState
from uedock.games.tetris.persistence import CONFIRM_SEC
from uedock.games.tetris.vision import vision_native
from uedock.games.tetris.vision.board_reader import RGB, read_board_grid_with_samples
from uedock.games.tetris.vision.next_hold_reader import read_patch, read_piece_from_patch
from uedock.games.tetris.vision.piece_colors import ALL_PIECE_NAMES, I_J_VALUE_THRESHOLD
from uedock.games.tetris.vision.shape_matcher import match_piece_shape


def _settled_top_row(grid: list[list[str | None]]) -> int:
    """着地済みブロックの最上段の行インデックスを返す。

    盤面の一番下から上に向かって「ある程度埋まっている行」が連続する限り遡り、
    それ未満の行が現れたところで打ち切る。着地済みブロックの上端を求めることで、
    それより下を「着地済み領域」、上を「操作中ピースが存在しうる領域」として区別する。
    全行が空ならlen(grid)を返す。

    「1マスでもブロックがあれば非空行」という判定だと、盤面中腹の1マスだけの
    ノイズ誤検出（透かし絵柄等）がそのままsettled_top_rowを大きく狂わせてしまう
    （そこから最下段まで「連続した非空行」とみなされてしまうため）。

    これを「2マス以上埋まっている行だけを非空とみなす」で回避していたが、
    縦向きミノの先端のように実際に1マスだけ積み上がっている行まで除外して
    しまい、_build_settled_boardがその行を丸ごと捨てるため、AIにも
    is_placement_physically_validにも既存ブロックが見えなくなっていた。
    実機で、既に置かれているJミノの上にZミノの提案ドットが重なる不具合として
    確認された(18:22:48、settled_top_row=18で行17の青ブロックが盤面から欠落)。

    そこでマスの数ではなく「支えの有無」で判定する。テトリスの重力の性質上、
    宙に浮いた孤立マスは存在しえないため、最下段にあるか真下にブロックが
    あるマスだけを実在とみなせば、ノイズ除去の目的を保ったまま、1マスしか
    積まれていない実在の行を消さずに済む。

    さらに、最下段付近の1行だけがノイズ（ライン消去エフェクトの閃光等で
    一時的に色判定が乱れる）で「空」扱いになると、そこで即座に打ち切られて
    しまい、実際にはまだ大量のブロックが残っている盤面全体を「空」と誤認識
    してしまう重大な問題が実機ログで確認された（着地済み領域はテトリスの
    重力の性質上「下の行が空なのに上の行が埋まっている」ことは物理的に
    ありえないため、1行だけの空判定はほぼ確実にノイズである）。そのため、
    空行が_SETTLED_ROW_MAX_SKIP行以内であれば無視してさらに上まで遡り、
    それを超えて連続したら本当に空領域とみなして打ち切る。
    """
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    top = rows
    consecutive_empty = 0
    for r in range(rows - 1, -1, -1):
        supported = 0
        for c in range(cols):
            if grid[r][c] is None:
                continue
            # 最下段、または同じ列の下方にブロックがあるマスだけを
            # 「支えのある実在のブロック」とみなす。真下1マスではなく
            # 下方全体を見るのは、_SETTLED_ROW_MAX_SKIPで許容している
            # 「ノイズで1行だけ空に見える行」を挟んでも支えを見失わない
            # ようにするため。宙に浮いた孤立マス(透かし絵柄等の誤検出)は
            # 下に何も無いため、従来どおり除外される。
            if r == rows - 1 or any(grid[rr][c] is not None for rr in range(r + 1, rows)):
                supported += 1
        if supported >= 1:
            top = r
            consecutive_empty = 0
        else:
            consecutive_empty += 1
            if consecutive_empty > _SETTLED_ROW_MAX_SKIP:
                break
    return top


def _falling_piece_search_limit(grid: list[list[str | None]]) -> int:
    """操作中ミノを探す範囲の下限（この行より上を探索する）を返す。

    【_settled_top_rowと別の規則を使う理由】
    以前はこの2つを同じ1つの行インデックスで兼ねていた。しかし両者が
    求めるものは正反対である。

      ・着地済み盤面(_settled_top_row)  : 実在するブロックを取りこぼさない
                                          よう、できるだけ多くの行を含めたい
      ・操作ミノの探索範囲(この関数)     : 落下中のミノを見落とさないよう、
                                          できるだけ広い範囲を残したい

    1つの値で分割している限り、片方を広げれば必ずもう片方が狭まる。
    実際、着地済み判定を「支えの有無」に変えて包含的にしたところ、高積み時に
    落下中のミノが着地済み領域へ取り込まれ、操作ミノの検出失敗率が
    実測で77%→81%に悪化した(空中のミノも同じ列の下方にブロックがあるため、
    支えがあると判定されてしまう)。

    そこで探索範囲側は保守的な規則を使う。「2マス以上埋まっている行」だけを
    着地済みとみなすため、1〜4マスしかない落下中のミノを取り込みにくい。
    その分、探索範囲と着地済み盤面は重なりうるが、重なった領域で検出した
    操作ミノのセルはrecognize()が盤面から個別に取り除く。
    """
    rows = len(grid)
    top = rows
    consecutive_empty = 0
    for r in range(rows - 1, -1, -1):
        if sum(1 for cell in grid[r] if cell is not None) >= 2:
            top = r
            consecutive_empty = 0
        else:
            consecutive_empty += 1
            if consecutive_empty > _SETTLED_ROW_MAX_SKIP:
                break
    return top


# _settled_top_row参照。ライン消去エフェクト等による1行だけの一時的な
# 認識ノイズを許容するための、連続空行の許容枚数。
_SETTLED_ROW_MAX_SKIP = 1


def _connected_component(
    grid: list[list[str | None]], start_r: int, start_c: int, row_limit: int
) -> set[tuple[int, int]]:
    """(start_r, start_c)から色を問わず非Noneセルが4方向連結している集合を返す(row_limit行目までに限定)。

    色ではなく「何かブロックがあるかどうか」だけで連結判定することで、
    盤面認識のノイズで一部セルの色判定がわずかにブレても塊として拾える。
    """
    cols = len(grid[0])
    visited: set[tuple[int, int]] = set()
    stack = [(start_r, start_c)]
    while stack:
        r, c = stack.pop()
        if (r, c) in visited:
            continue
        if r < 0 or r >= row_limit or c < 0 or c >= cols:
            continue
        if grid[r][c] is None:
            continue
        visited.add((r, c))
        stack.extend([(r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)])
    return visited


def _resolve_i_j(
    component: set[tuple[int, int]],
    grid: list[list[str | None]],
    samples: list[list[RGB]],
) -> str:
    """I/Jは色相が近く、セルごとに独立してclassify_colorすると（グロス効果による
    明度ムラのせいで）セルによってI/J判定がバラバラになり、多数決の結果が
    不安定になることが実機で確認された。そのため、連結成分内でI/Jと判定された
    セルの生サンプルを集め、明度の中央値でI/Jを1回だけ判定し直す。
    """
    values = [
        colorsys.rgb_to_hsv(samples[rr][cc].r / 255, samples[rr][cc].g / 255, samples[rr][cc].b / 255)[2]
        for rr, cc in component
        if grid[rr][cc] in ("I", "J")
    ]
    if not values:
        return "J"
    median_v = statistics.median(values)
    return "I" if median_v >= I_J_VALUE_THRESHOLD else "J"


class CurrentPieceDetection(NamedTuple):
    """操作中ミノの検出結果。

    cells: そのミノが占めるセル座標。探索範囲と着地済み盤面が重なりうる
    設計(_falling_piece_search_limit参照)になったため、着地済み盤面から
    操作ミノを取り除くには「どの行より上か」ではなく実際のセルが要る。
    """

    piece: str
    min_row: int
    cells: frozenset[tuple[int, int]]


def _is_resting_on_stack(grid: list[list[str | None]], cells: frozenset[tuple[int, int]]) -> bool:
    """推定した操作ミノが、着地済みブロックか床の上に載っているか。

    ミノのいずれかのマスの真下(自分のマスを除く)が最下段の外かブロックなら
    「載っている」。落下中のミノは真下が空いている。

    置いたばかりの縦向きIミノが、積みの
    上端より4段突き出しているため、次のミノがスポーンしたtickでも「落下中の
    操作ミノ」と推定され、そのセルが着地済み盤面から除外されてAIへ渡って
    いた。AIはそのIの上にZを提案し、既存ブロックと重なる「干渉」になった。
    9/10の対策は操作ミノの「種類」をNEXT履歴に切り替えたが、セルの除外は
    画像の推定のまま残っていた。載っているミノは(操作中であれ置いた直後で
    あれ)そのマスに配置できないので、盤面に含めておく方が安全である。
    """
    rows = len(grid)
    for r, c in cells:
        if (r + 1, c) in cells:
            continue
        if r + 1 >= rows or grid[r + 1][c] is not None:
            return True
    return False


def _infer_current_piece(
    grid: list[list[str | None]],
    samples: list[list[RGB]],
    previous_piece_hint: str | None = None,
    search_limit: int | None = None,
) -> CurrentPieceDetection | None:
    """操作中ピースを推定する。

    操作中のピースはスポーン直後の盤面最上部だけでなく、ソフトドロップ/ハードドロップで
    素早く下まで移動することも多く、盤面のどこにあってもおかしくない。そのため、
    「着地済みブロックの上端(_settled_top_row)より上」という判定だけを使い、
    固定の行数(盤面上端何行、等)には制限しない
    （以前は上端4行にしか探索範囲を限定しておらず、ミノが少し下に降りただけで
    検出できなくなる欠陥があった）。

    相手からの攻撃でGARBAGE(おじゃまブロック)が上部までせり上がっている場合があるため、
    実ミノ7種(ALL_PIECE_NAMES)以外は対象から除外する。

    さらに、透かし絵柄等のノイズで1マスだけ誤判定されるケースに対応するため、
    テトリミノが4マスの塊であることを利用する。判定は色ではなく、まず形状
    （4マスの相対配置）で行う。テトリミノは7種・全回転状態を通じて形状が
    完全に一意（重複なしを事前検証済み）なため、色ベースの判定（グロス効果に
    よる明度ムラ、I/Jの色相が非常に近い等で実機で誤判定が頻発した）より
    ずっと頑健。4マスきちんと検出できた場合は形状マッチングのみで判定し、
    3マスしか見えない（一部が隠れている等）場合のみ、色の多数決にフォールバックする。
    5マス以上の大きな塊(着地済みブロックとの誤結合等)は信頼しない。

    previous_piece_hint: 直前に確定していた操作中ミノ種(呼び出し側が保持する
    状態)。色の多数決フォールバックが使われるのは「4マスの形状マッチングが
    使えない(3マスしか見えない、または未知の形になっている)」場合に限られ、
    これはミノが下まで移動して既存ブロックと部分的に重なって見える最中に
    ほぼ限られる(新規スポーン直後は常に4マスとも視界良好なため)ため、
    直前と同じミノである可能性が極めて高い。そのため、色の多数決フォール
    バックに入った時点で、previous_piece_hintが使えるなら常にそちらを
    優先する。
    ヒントが使えない場合のみ、I/J限定の明度中央値判定(_resolve_i_j)に
    フォールバックする。本当に新しいミノがスポーンした場合は、スポーン
    直後は4マスとも視界良好なので上の形状マッチングで正しく判定される
    ため、この優先付けによる実害はない。

    search_limit: 探索対象を「この行より上」に限定する境界。呼び出し側が
    省略した場合は_settled_top_row(grid)をそのまま使うが、recognize()は
    ピースの誤混入対策のデバウンスを適用した実効値を明示的に渡す
    (詳細はrecognize()のコメント参照)。
    """
    if search_limit is None:
        search_limit = _settled_top_row(grid)
    checked: set[tuple[int, int]] = set()
    for r in range(search_limit):
        for c, cell in enumerate(grid[r]):
            if (r, c) in checked or cell not in ALL_PIECE_NAMES:
                continue
            component = _connected_component(grid, r, c, search_limit)
            checked |= component
            min_row = min(rr for rr, _cc in component)
            if len(component) == 4:
                shape_result = match_piece_shape(component)
                if shape_result is not None:
                    return CurrentPieceDetection(shape_result, min_row, frozenset(component))
            if 3 <= len(component) <= 4:
                # 形状が一致しなかった(4マス揃っているのに未知の形、通常は
                # 認識ノイズで実際は他のブロックと誤結合している等)場合や、
                # 3マスしか見えない場合は、色の多数決にフォールバックする。
                # 同じ数の時は、上の行・左の列のマスの色にする。
                colors = Counter(
                    grid[rr][cc] for rr, cc in sorted(component) if grid[rr][cc] in ALL_PIECE_NAMES
                )
                if colors:
                    best_color = colors.most_common(1)[0][0]
                    if previous_piece_hint in ALL_PIECE_NAMES:
                        # 実機ログで、I/J以外の組み合わせ(例: Z↔I)でも、
                        # 盤面・HOLD・NEXT欄が一切変わっていないのに
                        # current判定だけが往復する不具合が確認された。
                        # 4マスの形状マッチングが使えない(=3マスしか
                        # 見えていない、または未知の形になっている)時点で、
                        # 色の多数決による判定自体がこの関数の中で最も
                        # 信頼性が低い経路であり、I/J以外の組み合わせでも
                        # 同種の誤判定が起こり得ることが判明したため、
                        # 対象をI/Jに限定せず、直前の確定値が使える場合は
                        # 常にそちらを優先する(本当に新しいミノがスポーン
                        # した場合は、スポーン直後は4マスとも視界良好なので
                        # 上の形状マッチングで正しく判定されるため実害はない)。
                        best_color = previous_piece_hint
                    elif best_color in ("I", "J"):
                        best_color = _resolve_i_j(component, grid, samples)
                    return CurrentPieceDetection(best_color, min_row, frozenset(component))
    return None


def _bridge_looks_like_falling_piece(bridge_rows: list[list[str | None]]) -> bool:
    """空行を1行分だけ許容して橋渡しされた行(_settled_top_row参照)の中身が、
    操作中ミノそのものである可能性が高いかどうかを判定する。

    実機ログで、操作中ミノ(current_pieceは変化していない)が
    着地済み領域のすぐ上を落下している間、そのミノ自身の行が着地済み
    領域として誤って橋渡しされ続ける不具合が確認された。当初は「2tick
    連続で同じ値になったら確定する」という他のデバウンスと同じ手法を
    試みたが、テトリスの重力が緩やかな場面ではミノが何十tickも同じ行に
    静止し続けることがあり、何tick待っても
    「本物の設置」と区別がつかず時間ベースのデバウンスでは原理的に解決
    できないと判明した。

    そこで単一フレームの情報だけで判定できる2つの構造的な手がかりを使う。

    (1) 橋渡し区間の中に「1マスも埋まっていない完全な空行」が実在するか。
    本物の設置(ミノが着地済み地形に直接隣接している)であれば、ミノは
    必ずどこかの行で着地済み地形と接しているため、橋渡し区間の中に
    完全な空行が入り込む余地はない(L/J/T等は着地時でも1マスしか埋まって
    いない行が自然にあるが、それは「疎ら」であって「完全に空」ではない
    ため誤検知しない)。逆に、まだ宙に浮いているミノと着地済み地形の間には
    必ず本物の隙間(完全な空行)が存在する。この完全な空行の有無だけが、
    「疎らな行を含む本物の設置」と「宙に浮いているミノ」を単一フレームで
    確実に区別できる手がかりになる。

    (2) 完全な空行が存在する場合に限り、空行を除いた非空マスの合計が
    4マス以下(一部が隠れていれば3マス以下)のひとかたまりであるかも
    確認する。操作中ミノは常にちょうど4マスなので、これに一致しない
    (5マス以上、または複数の塊に分かれている)場合は、たまたま盤面の
    奥深くに完全な空行のノイズが生じただけの別の状況である可能性が高く、
    ここでは踏み込んで棄却しない。
    """
    if not any(all(cell is None for cell in row) for row in bridge_rows):
        return False
    filled = [
        (r, c) for r, row in enumerate(bridge_rows) for c, cell in enumerate(row) if cell is not None
    ]
    if not filled or len(filled) > 4:
        return False
    cols = len(bridge_rows[0]) if bridge_rows else 0
    visited: set[tuple[int, int]] = set()
    stack = [filled[0]]
    while stack:
        r, c = stack.pop()
        if (r, c) in visited:
            continue
        visited.add((r, c))
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r + dr, c + dc
            if 0 <= nr < len(bridge_rows) and 0 <= nc < cols and bridge_rows[nr][nc] is not None:
                stack.append((nr, nc))
    return visited == set(filled)


# 1回のせり上がりとして探す最大行数(画像の読み取りから探す場合)。
_MAX_RISE_IN_IMAGE = 12

# おじゃま行とみなすのに必要な「おじゃまの色」のマス数。9マスのうち一部は光で種類不明になる。
_MIN_GARBAGE_COLORED_CELLS = 7

# 上へずらした基準盤面に対して、今の読み取りに余分にあってよいマス数。せり上がりはミノの固定と
# 同時に起きるので、固定したミノと次のミノの分を見込む。
_MAX_RISE_EXTRA_CELLS = 8

# 同じく、今の読み取りで欠けていてよいマス数(光で一瞬空と読まれるマス)。
_MAX_RISE_MISSING_CELLS = 2


def _is_garbage_row(row: Sequence[str | None]) -> bool:
    """穴が1つだけ空いたおじゃま行か。ライン消去の閃光は全マスが埋まって見えるので区別できる。"""
    return sum(cell is None for cell in row) == 1 and sum(cell == "GARBAGE" for cell in row) >= _MIN_GARBAGE_COLORED_CELLS


def _find_rise_in_grid(
    reference: Sequence[Sequence[str | None]], grid: Sequence[Sequence[str | None]]
) -> tuple[int, int] | None:
    """1枚の読み取りgridが、基準盤面referenceから何行せり上がったものかを返す。(行数, 食い違うマス数)。

    _detect_garbage_riseは全マスが同じ内容で上へずれることを求めるため、ミノの固定と同時の
    せり上がり(対戦ではこれが普通)を検出できない。ここでは占有だけを比べ、固定したミノ・次のミノの
    分の余分なマスを許す。その代わり、下端に現れた行が穴1つのおじゃま行であることを厳しく求める。
    """
    rows = len(reference)
    if rows == 0 or len(grid) != rows:
        return None
    best: tuple[int, int] | None = None
    for rise in range(1, min(_MAX_RISE_IN_IMAGE, rows) + 1):
        if not _is_garbage_row(grid[rows - rise]):
            break  # 下端から続くおじゃま行はここまで
        missing = extra = 0
        for r in range(rows - rise):
            for before, now in zip(reference[r + rise], grid[r]):
                if before is not None and now is None:
                    missing += 1
                elif before is None and now is not None:
                    extra += 1
        if missing > _MAX_RISE_MISSING_CELLS or extra > _MAX_RISE_EXTRA_CELLS:
            continue
        if best is None or missing + extra < best[1]:
            best = (rise, missing + extra)
    return best


def _shift_up_for_rise(
    reference: Sequence[Sequence[str | None]], grid: Sequence[Sequence[str | None]], rise: int
) -> list[list[str | None]]:
    """基準盤面をrise行上へずらし、下端へ今の読み取りのおじゃま行を入れた盤面。"""
    return [list(row) for row in reference[rise:]] + [list(row) for row in grid[len(grid) - rise :]]


def _is_next_queue_impossible(next_queue: tuple[str, ...]) -> bool:
    """7-bag方式では起こり得ないネクストキューのパターンを検知する。

    1つの袋の中に同じミノ種類は1つしか入らない。ネクスト5枠は最大2つの
    袋にまたがりうるため同じ種類が2つ出現することはあり得るが、3つ以上
    出現することは理論上ありえない。実機ログで、画面演出等のノイズにより
    1tickだけnext欄の認識が支離滅裂になり(例: ['I','I','O','S','I'])、
    存在しないはずのミノを使った提案が出る不具合が確認されたため、この
    ようなフレームは呼び出し側で棄却できるようにする。
    """
    return any(count >= 3 for count in Counter(next_queue).values())


def _drop_cells_not_connected_to(grid: list[list[str | None]], anchor_row: int) -> None:
    """anchor_rowより上のマスのうち、anchor_row以降の領域に4近傍で連結していないものを空にする。"""
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    keep: set[tuple[int, int]] = set()
    stack = [(r, c) for r in range(anchor_row, rows) for c in range(cols) if grid[r][c] is not None]
    keep.update(stack)
    while stack:
        r, c = stack.pop()
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and (nr, nc) not in keep and grid[nr][nc] is not None:
                keep.add((nr, nc))
                stack.append((nr, nc))
    for r in range(min(anchor_row, rows)):
        for c in range(cols):
            if grid[r][c] is not None and (r, c) not in keep:
                grid[r][c] = None


def _build_settled_board(
    grid: list[list[str | None]],
    cols: int,
    rows: int,
    exclude_rows: int | None = None,
) -> BoardState:
    if exclude_rows is None:
        exclude_rows = _settled_top_row(grid)
    board = BoardState(width=cols, height=rows)
    for r in range(exclude_rows, rows):
        for c in range(cols):
            board.grid[r][c] = grid[r][c]
    return board


def _stabilize_settled_grid(
    raw_grid: list[list[str | None]],
    exclude_rows: int,
    previous_confirmed_grid: list[list[str | None]] | None,
    previous_pending_grid: list[list[tuple[str | None, float] | None]] | None,
    now: float,
) -> tuple[list[list[str | None]], list[list[tuple[str | None, float] | None]]]:
    """着地済み領域(exclude_rows以降)の各マスの変化を、方向によって扱いを変えて確定する。

    ・空 → ブロック : 待たずに即座に採用する(真下に支えがある場合。
                       宙に浮いた出現は光の粒等のノイズなので確かめる)
    ・ブロック → 空、ブロック → 別のブロック : 同じ観測がCONFIRM_SEC続くまで待つ

    以前は「2回続けて同じ」で確定していたが、読み取りが速くなると、同じ演出を2回見ただけで確定してしまう。
    now は今の読み取りの時刻(秒)で、最初に見た時刻を保留の値と一緒に次の読み取りへ渡す。

    誤りの害が非対称であることに基づく。「無いブロックがある」と誤っても
    AIは別の場所へ置くだけだが、「あるブロックが無い」と誤ると必ずその
    マスへ配置が提案され、干渉になる。

    実機ログで、既に着地して完全に静止しているはずの1マスの色が、他の
    条件(操作中ミノの位置、着地したばかりかどうか)に一切関係なく、
    フレームごとにI→J→Iのように勝手に入れ替わる現象が確認された
。盤面の色判定(classify_color)は毎フレーム独立して
    セル内の彩度最大点をサンプリングしているだけで、前後のフレームとの
    整合性を確認する仕組みが一切なかったことが原因と考えられる。操作中
    ミノの判定(_resolve_i_j)や盤面全体の変化検知(board_key_changed)には
    それぞれ個別の安定化があったが、着地済みマス1つ1つの色そのものには
    抜けていた。

    exclude_rows未満の行(操作中ミノが存在しうる領域)は、ミノの移動に
    伴って毎tick変化するのが正常なので、安定化の対象から外し常に生の
    値をそのまま使う。

    戻り値: (今回採用するgrid, 次tickへ引き継ぐpending_grid)
    """
    rows = len(raw_grid)
    cols = len(raw_grid[0]) if rows else 0
    if previous_confirmed_grid is None:
        # 初回は比較対象がないため、生の値をそのまま信頼するしかない。
        return raw_grid, [[None] * cols for _ in range(rows)]

    confirmed = [row[:] for row in raw_grid]
    next_pending: list[list[tuple[str | None, float] | None]] = [[None] * cols for _ in range(rows)]
    for c in range(cols):
        # 下から上へ処理する。「支え」の判定(下記)で、同じtickに支えありとして
        # 採用したばかりの真下のマス(confirmed[r+1][c])を参照するため。
        for r in range(rows - 1, exclude_rows - 1, -1):
            raw = raw_grid[r][c]
            prev_confirmed = previous_confirmed_grid[r][c]
            if raw == prev_confirmed:
                continue
            if prev_confirmed is None and raw is not None:
                # 【ブロックが「現れた」変化は待たずに採用する】
                # 誤りの害が非対称であるため、増える方向と減る方向で扱いを
                # 変える。「無いブロックがある」と誤ってもAIは別の場所へ置く
                # だけだが、「あるブロックが無い」と誤ると必ずそのマスへ
                # 配置が提案され、干渉になる。
                # 実機で、着地したばかりのミノがこの待機のせいで1tick
                # (約100ms)盤面に入らず、その同じtickで固定を検出して
                # AIへ質問するため、「今置いたミノがまだ無い盤面」を渡して
                # いた。保存済み履歴では、提案マスの24.6%が実際にはブロックの
                # 上にあり、その全件で読み取り自体は正しく占有と読めていた
                # (=盤面が古いことが原因)。「Iミノを置いた瞬間にJミノが
                # 干渉した」という報告に一致する。
                # ミノの着地やおじゃまの上昇でブロックが現れるのは正常な
                # 事象であり、待つ理由がない。
                # ただし「支えのないマス」は
                # 例外とする。ライン消去やコンボの光の粒(スパークル)が1フレーム
                # だけブロックと読まれると、即採用で幻のブロックが盤面に入り、
                # 消えるまで2tick「空になる確定待ち」が続く。粒は動き続ける
                # ので確定待ちが途切れず、スポーン時の要求が盤面信頼の
                # タイムアウト(0.3秒)まで止まっていた(約2分で66回)。着地した
                # ミノやおじゃまは必ず床か既存ブロックの上に載っているので、
                # 真下が空いている出現だけを待たせても取りこぼさない。
                # 支えは「確定済みのマス」(前回の確定値)か床に限る。生の値だけを
                # 支えにすると、ライン消去の「TETRIS」文字や閃光のように数行に
                # またがるエフェクトが、下の行を上の行の支えにして塊ごと即採用
                # され、幻のブロックとして残る。
                # ただし「真下」だけを見ると、
                # 置いたミノのうち張り出した部分(J/L/S/Zの真下が空いているマス)
                # が2tick待たされ、その間にAIがそこへ配置を提案して干渉した
                # (保存画像023: Jの張り出しマスが盤面から欠けていた)。ミノは
                # 4マスがつながった塊なので、「確定済みマスか床に接する出現」
                # とそれに連結した出現をまとめて採用する(下の後処理)。ここでは
                # まず床・確定済みマスに直接接するものだけ採用しておく。
                supported = r + 1 >= rows or previous_confirmed_grid[r + 1][c] is not None
                if supported:
                    confirmed[r][c] = raw
                    continue
            prev_pending = previous_pending_grid[r][c] if previous_pending_grid is not None else None
            # 【保留値は(値, 最初に見た時刻)のタプルで包む】
            # 以前は保留値をそのまま入れ、「保留なし」もNoneで表していた。
            # 空マスもNoneなので、ブロックが空マスへ変わる誤読では
            # 「保留なし(None) == 観測値(None)」が成立してしまい、2tick待たずに
            # 1tickで即座に採用されていた。盤面に一瞬の穴が空き、そこへ
            # 重なる配置がAIから提案される「干渉」の直接原因になっていた。
            # 包んでおけば、空マスの保留は(None, 時刻)、保留なしはNoneとなり
            # 区別できる。
            since = prev_pending[1] if prev_pending is not None and prev_pending[0] == raw else now
            if now - since >= CONFIRM_SEC:
                confirmed[r][c] = raw  # 同じ新しい値が続いたので確定する
            else:
                # 確かめている途中。まだ確定させず前回の値を維持する。
                confirmed[r][c] = prev_confirmed
                next_pending[r][c] = (raw, since)

    # 【出現の塊をまとめて採用する後処理】上で採用した(支えのある)出現に
    # 4近傍で連結している「まだ保留中の出現」は、同じミノの一部なので
    # 一緒に採用する。床にも確定済みマスにも接していない塊(宙に浮いた
    # エフェクト)は保留のまま残る。
    def _is_new_appearance(rr: int, cc: int) -> bool:
        return raw_grid[rr][cc] is not None and previous_confirmed_grid[rr][cc] is None

    stack = [
        (rr, cc)
        for rr in range(exclude_rows, rows)
        for cc in range(cols)
        if _is_new_appearance(rr, cc) and confirmed[rr][cc] is not None
    ]
    while stack:
        rr, cc = stack.pop()
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = rr + dr, cc + dc
            if not (exclude_rows <= nr < rows and 0 <= nc < cols):
                continue
            if _is_new_appearance(nr, nc) and confirmed[nr][nc] is None:
                confirmed[nr][nc] = raw_grid[nr][nc]
                next_pending[nr][nc] = None
                stack.append((nr, nc))
    return confirmed, next_pending


def _region_bounds(calibration: CalibrationResult) -> tuple[int, int, int, int]:
    """盤面+HOLD+NEXT欄すべてを含む最小矩形を返す (min_x, min_y, max_x, max_y)"""
    board_w = calibration.board_width
    board_h = calibration.board_height

    rects = [
        (calibration.board_origin_x, calibration.board_origin_y, board_w, board_h),
        calibration.hold_rect,
        *calibration.next_rects,
    ]
    min_x = min(x for x, _y, _w, _h in rects)
    min_y = min(y for _x, y, _w, _h in rects)
    max_x = max(x + w for x, _y, w, _h in rects)
    max_y = max(y + h for _x, y, _w, h in rects)
    return min_x, min_y, max_x, max_y


@dataclass(frozen=True)
class RecognitionResult:
    # 画像から読み取れた操作中ミノ。読めなかった場合はNone(部分成功)。
    # 種類はNEXT履歴からも求められるため、Noneでも他の観測は利用できる。
    current_piece: str | None
    # 操作中ミノが占める最小行。盤面最上部に近いほどスポーン直後の可能性が高い。
    current_piece_min_row: int
    hold_piece: str | None
    # HOLD欄の状態を確定できたか。Falseなら「空欄なのか読めなかったのか
    # 分からない」状態で、hold_pieceのNoneを空欄と解釈してはいけない。
    hold_known: bool
    next_queue: tuple[str, ...]
    # NEXT欄5枠それぞれの生の読み取り結果を、位置を保ったまま(認識失敗枠は
    # None)保持する。next_queueは認識失敗枠を詰めて除外してしまうため
    # (1箇所の誤読が後続すべての位置をズラしてしまう)、新規スポーン検知
    # (AssistWorker._compute_next_advanced参照)にはこちらを使う。
    next_slots_raw: tuple[str | None, ...]
    board: BoardState
    # 盤面グリッドをタプル化したキャッシュキー。BoardStateはミュータブルで
    # 等価比較・ハッシュができないため、認識結果の変化検知に別途これを使う。
    board_key: tuple[tuple[str | None, ...], ...]
    # 着地済みブロックの最上段行（_settled_top_row参照。デバウンス適用後の実効値）。
    settled_top_row: int
    # デバウンス適用前の生のsettled_top_row。呼び出し側(AssistWorker)が
    # 次tickへ渡す信頼値を更新するかどうかの判定に使う。
    raw_settled_top_row: int
    # 着地済み領域で、まだ確かめている途中の新しい値と、それを最初に見た時刻
    # (_stabilize_settled_grid参照)。次tickにそのままヒントとして渡すことで、
    # 同じ値がCONFIRM_SEC続いた時だけ確定させる。
    pending_grid: list[list[tuple[str | None, float] | None]]
    # デバウンス済みの着地済み盤面(載っている操作ミノを重ねる前)。呼び出し側が
    # 次tickのprevious_confirmed_grid_hintに使う。boardは AI入力用にこれへ
    # 載っているミノを重ねたもの(recognize参照)。
    confirmed_grid: list[list[str | None]] | None = None
    # このフレームで見つけたおじゃまのせり上がりの行数(_find_rise_in_grid参照)。無ければ0。
    garbage_rise: int = 0


def recognize(
    calibration: CalibrationResult,
    capture: TetrisCapture,
    debug_save_dir: Path | None = None,
    previous_piece_hint: str | None = None,
    previous_settled_top_row_hint: int | None = None,
    previous_confirmed_grid_hint: list[list[str | None]] | None = None,
    previous_pending_grid_hint: list[list[tuple[str | None, float] | None]] | None = None,
    rise_references_hint: Sequence[tuple[tuple[str | None, ...], ...] | None] = (),
    now: float | None = None,
) -> RecognitionResult | None:
    """1フレーム分のキャプチャ→盤面認識を行う。操作中ピースが検出できない場合はNone。

    debug_save_dirを指定すると、実際にキャリブレーション座標で切り出した
    盤面・ホールド・ネクストの生画像をそこへ保存する（直近1回分を上書き）。
    「HOLD欄の座標が実際の画面とズレている」ような認識結果とキャプチャ画像の
    食い違いを、テキストログだけでなく画像で直接確認できるようにするため。

    previous_piece_hint: _infer_current_piece参照。I/Jが部分的に隠れて
    形状だけでは判定できない場合に、直前の確定値を優先するためのヒント。

    previous_settled_top_row_hint: 直前tickで信頼していたsettled_top_row。
    操作中ピースが着地済みブロックのすぐ上(1行の隙間以内)を落下している
    瞬間、_settled_top_rowのノイズ許容(_SETTLED_ROW_MAX_SKIP)がピース自身の
    行を「着地済み領域の一部」として誤って取り込んでしまうことが実機ログで
    確認された(current_pieceは正しく検出されたまま、着地済み盤面に
    存在しないはずのピースの断片が現れては消えるノイズとなり、Cold Clear 2
    への入力が毎回微妙に異なるため「提案が暴れる」「盤面が高くなるほど
    ピースが着地済み領域に近づく機会が増え悪化する(中盤以降ほど提案が
    出なくなる)」という報告に直結していた)。生のsettled_top_rowが前回の
    信頼値より小さく(=より多くの行を着地済みとみなす方向へ)なった場合、
    橋渡し候補の行が操作中ピース自身らしいか(_bridge_looks_like_falling_
    piece参照)を単一フレームの構造で判定し、そうであれば前回の信頼値の
    ままにする。

    previous_confirmed_grid_hint, previous_pending_grid_hint:
    _stabilize_settled_grid参照。着地済み領域の色判定を1枚の画像だけで
    即断せず、同じ新しい色がCONFIRM_SEC続いて初めて確定するための
    状態。呼び出し側(AssistWorker)が前回のRecognitionResult.board.gridと
    pending_gridをそのまま次tickへ渡し続ける。previous_confirmed_gridは
    board_reader.read_board_grid_with_samplesにもそのまま渡され、光
    エフェクトで一時的にテンプレート不一致になったセルを直前の確定値で
    救済するためにも使われる(board_reader._classify_as_garbage_or_empty参照)。

    rise_references_hint: せり上がりを探す時に、直前の確定値のほかに基準とする盤面(しばらく同じだった
    盤面と、ライン消去の直後に予測した盤面)。演出で直前の確定値が新旧の混ざった盤面になっていても、
    これを基準にすればせり上がりを見つけられる。

    now: この読み取りの時刻(秒。time.monotonic() と同じもの)。省くと今の時刻を使う。録画を読む時は、
    録画の中の時刻を渡す(渡さないと、マスの確認が実際の処理の速さで進む)。
    """
    # 盤面・ホールド・ネクスト5枠を個別にgrab()すると、mssの呼び出し回数分
    # オーバーヘッドが積み重なる（実測で7回個別=約72ms、全体を1回にまとめると
    # 約20msと3.6倍の差があった）。全部を含む最小矩形を1回だけキャプチャし、
    # 各領域はその中から切り出す方が大幅に高速。
    min_x, min_y, max_x, max_y = _region_bounds(calibration)
    full_img = capture.grab(CaptureRegion(min_x, min_y, max_x - min_x, max_y - min_y))
    board_rect, hold_rect, *next_rects = [
        (x - min_x, y - min_y, w, h)
        for x, y, w, h in (
            (calibration.board_origin_x, calibration.board_origin_y, calibration.board_width, calibration.board_height),
            calibration.hold_rect,
            *calibration.next_rects,
        )
    ]
    if debug_save_dir is not None:
        _save_debug_images(debug_save_dir, full_img, board_rect, hold_rect, next_rects)
    if now is None:
        now = time.monotonic()

    try:
        found = vision_native.read_screen(
            full_img, board_rect, hold_rect, next_rects, calibration.board_cols, calibration.board_rows, now,
            piece=previous_piece_hint,
            settled_top_row=previous_settled_top_row_hint,
            confirmed_grid=previous_confirmed_grid_hint,
            pending_grid=previous_pending_grid_hint,
            rise_references=rise_references_hint,
        )
    except vision_native.CannotRead:
        return _recognize_in_python(
            full_img, board_rect, hold_rect, next_rects, calibration.board_cols, calibration.board_rows, now,
            previous_piece_hint=previous_piece_hint,
            previous_settled_top_row_hint=previous_settled_top_row_hint,
            previous_confirmed_grid_hint=previous_confirmed_grid_hint,
            previous_pending_grid_hint=previous_pending_grid_hint,
            rise_references_hint=rise_references_hint,
        )
    if found is None:
        return None
    return RecognitionResult(
        current_piece=found.current_piece,
        current_piece_min_row=found.current_piece_min_row,
        hold_piece=found.hold_piece,
        hold_known=found.hold_known,
        next_queue=tuple(piece for piece in found.next_slots if piece is not None),
        next_slots_raw=found.next_slots,
        board=BoardState(calibration.board_cols, calibration.board_rows, found.board),
        board_key=tuple(map(tuple, found.confirmed_grid)),
        settled_top_row=found.settled_top_row,
        raw_settled_top_row=found.raw_settled_top_row,
        pending_grid=found.pending_grid,
        confirmed_grid=found.confirmed_grid,
        garbage_rise=found.garbage_rise,
    )


def _crop(image: np.ndarray, rect: vision_native.Rect) -> np.ndarray:
    x, y, width, height = rect
    return image[y : y + height, x : x + width]


def _save_debug_images(
    folder: Path,
    image: np.ndarray,
    board_rect: vision_native.Rect,
    hold_rect: vision_native.Rect,
    next_rects: Sequence[vision_native.Rect],
) -> None:
    import cv2

    folder.mkdir(parents=True, exist_ok=True)
    named = {"board": board_rect, "hold": hold_rect, **{f"next{i}": rect for i, rect in enumerate(next_rects)}}
    for name, rect in named.items():
        cv2.imwrite(str(folder / f"{name}.png"), _crop(image, rect)[:, :, ::-1])


def _recognize_in_python(
    image: np.ndarray,
    board_rect: vision_native.Rect,
    hold_rect: vision_native.Rect,
    next_rects: Sequence[vision_native.Rect],
    cols: int,
    rows: int,
    now: float,
    previous_piece_hint: str | None,
    previous_settled_top_row_hint: int | None,
    previous_confirmed_grid_hint: list[list[str | None]] | None,
    previous_pending_grid_hint: list[list[tuple[str | None, float] | None]] | None,
    rise_references_hint: Sequence[tuple[tuple[str | None, ...], ...] | None],
) -> RecognitionResult | None:
    """撮った画面1枚を Python で読む(vision_native.read_screen と同じ規則。ヒントの意味は recognize 参照)。"""
    grid, samples = read_board_grid_with_samples(
        _crop(image, board_rect),
        cols=cols,
        rows=rows,
        previous_grid_hint=previous_confirmed_grid_hint,
    )
    # おじゃまのせり上がりでは全行が一度にずれる。マスごとの確定待ちに任せると、新旧の混ざった盤面が
    # 数tick続いてAIへ渡せず、提案が遅れる。1枚の画像からせり上がりと分かれば、直前までの状態の方を
    # 同じだけ上へずらし、以後の確定待ちは本当に変わったマスだけにする。
    garbage_rise = 0
    if previous_confirmed_grid_hint is not None:
        candidates = [
            (found[1], found[0], reference)
            for reference in (previous_confirmed_grid_hint, *rise_references_hint)
            if reference is not None and (found := _find_rise_in_grid(reference, grid)) is not None
        ]
        if candidates:
            _mismatch, garbage_rise, reference = min(candidates, key=lambda item: item[0])
            previous_confirmed_grid_hint = _shift_up_for_rise(reference, grid, garbage_rise)
            previous_pending_grid_hint = None
            if previous_settled_top_row_hint is not None:
                previous_settled_top_row_hint = max(0, previous_settled_top_row_hint - garbage_rise)
    # 着地済み盤面に含める行の上端(包含的。1マスでも支えがあれば実在とみなす)。
    settled_board_top_row = _settled_top_row(grid)
    # 操作ミノを探す範囲の上限(保守的。落下中のミノを取り込みにくい)。
    # 両者は別々の規則で求める(理由は_falling_piece_search_limit参照)。
    raw_settled_top_row = _falling_piece_search_limit(grid)
    if previous_settled_top_row_hint is not None and raw_settled_top_row < previous_settled_top_row_hint:
        # 生の値が前回の信頼値より「より多くの行を着地済みとみなす」方向に
        # 動いた場合、新たに橋渡しされた行(bridge_rows)の中身が操作中ミノ
        # 自身(合計4マス以下のひとかたまり)である可能性を構造的にチェックする。
        # 当初は「2tick連続で同じ値になったら確定」という時間ベースの
        # デバウンスを試みたが、緩やかな重力の下でミノが何十tickも同じ行に
        # 静止し続けることがあり、時間経過では原理的に区別できないと
        # 実機ログで判明したため、単一フレームの構造的判定に切り替えた
        # (詳細は_bridge_looks_like_falling_pieceのdocstring参照)。
        bridge_rows = grid[raw_settled_top_row:previous_settled_top_row_hint]
        if _bridge_looks_like_falling_piece(bridge_rows):
            effective_settled_top_row = previous_settled_top_row_hint
        else:
            effective_settled_top_row = raw_settled_top_row
    else:
        effective_settled_top_row = raw_settled_top_row
    # 【操作ミノが読めなくても、他の観測は捨てない】
    # 以前はここでNoneを返し、正しく読めていた盤面・NEXT・HOLDまで丸ごと
    # 破棄していた。実機では認識失敗が稼働時間の45%を占めており、その間
    # 手番の進行もHOLDの変化も追えなくなっていた。操作ミノの種類は
    # NEXT履歴からも求められる(_expected_current_piece参照)ため、
    # 画像から読めないことは全体の失敗を意味しない。
    inferred = _infer_current_piece(
        grid, samples, previous_piece_hint=previous_piece_hint, search_limit=effective_settled_top_row
    )

    hold_reading = read_patch(_crop(image, hold_rect))
    hold_piece = hold_reading.piece if hold_reading.piece in ALL_PIECE_NAMES else None
    # 「空欄」と「読めなかった」を区別する。読めなかっただけの状態を空欄と
    # 解釈すると、空HOLDへの初回格納(固定なしでNEXTを消費する)と取り違え、
    # 固定の検出を誤る(有識者資料[035])。
    hold_known = hold_piece is not None or hold_reading.is_empty
    next_pieces_raw = [read_piece_from_patch(_crop(image, rect)) for rect in next_rects]
    next_queue = tuple(p for p in next_pieces_raw if p in ALL_PIECE_NAMES)
    # next_queueは認識失敗枠を詰めて除外するため、位置情報を保った生の
    # 5枠版も別途保持する(next_slots_rawのdocstring参照)。
    next_slots_raw = tuple(p if p in ALL_PIECE_NAMES else None for p in next_pieces_raw)

    if _is_next_queue_impossible(next_queue):
        return None

    if inferred is not None:
        # 操作ミノのセルが分かっているので、着地済み盤面は包含的に切り出し、
        # そのセルだけを個別に取り除く。行単位で切り落とす旧方式と違い、
        # 同じ行にある実在のブロックを巻き添えにしない。
        board_top_row = settled_board_top_row
        board = _build_settled_board(grid, cols, rows, exclude_rows=board_top_row)
        for r, c in inferred.cells:
            if r >= board_top_row:
                board.grid[r][c] = None
    else:
        # 操作ミノがどこにあるか分からない。包含的に切り出すと、盤面に紛れた
        # 操作ミノをそのまま着地済みとしてAIへ渡す恐れがあるため、保守的な
        # 上限より上は「その領域に4近傍で連結しているマス」だけ採用する。
        # 以前は保守的な上限より上を丸ごと
        # 切り落としていたため、置いたばかりの縦向きLの柱(1マスしかない行)が
        # 光って操作ミノとして読めない瞬間に盤面から消え、AIがその上に
        # Oを提案して2手目から干渉した。積みに連結しているマスは着地済み
        # ブロック(か積みに載っている操作ミノ)であり、宙に浮いた操作ミノ
        # だけが切り落とされる。
        board_top_row = settled_board_top_row
        board = _build_settled_board(grid, cols, rows, exclude_rows=board_top_row)
        _drop_cells_not_connected_to(board.grid, effective_settled_top_row)
    # 【デバウンスの範囲は盤面の範囲と必ず一致させる】
    # 以前はここに保守的な値(effective_settled_top_row)を渡していたため、
    # 盤面には含まれるのにマスごとの確認が掛からない行が生じて
    # いた。それは積みの上端という最もノイズが多い領域であり、そこの一瞬の
    # 誤読がそのままAIへ渡って、既存ブロックと重なる提案(干渉)の原因に
    # なっていた。包括的な安定化(_stabilize_recognition)を通り抜けるように
    # した際に表面化した。
    board.grid, pending_grid = _stabilize_settled_grid(
        board.grid, board_top_row, previous_confirmed_grid_hint, previous_pending_grid_hint, now=now
    )
    board_key = tuple(tuple(row) for row in board.grid)
    # 呼び出し側が次tickのデバウンスのヒントに使う「確定した着地済み盤面」。
    # 下で載っているミノを重ねる前の値を保持する。
    confirmed_grid = [row[:] for row in board.grid]

    # 積みの上に載っているミノ(置いた直後の縦Iなど。
    # _is_resting_on_stack参照)は、AIへ渡す盤面にだけ重ねる。当初は着地済み
    # 盤面から除外しない方式にしたが、そのマスが「空→占有は即採用」で
    # 確定盤面に残り、ミノを横に動かした後も2tick幻のブロックとして残って
    # AIへ渡り、幻の上に提案が出て空中に浮く不具合になった(5回目の実機
    # 画像036)。確定盤面(board_key・次tickのヒント)には含めず、このtickの
    # AI入力と配置の物理検査にだけ反映する。
    if inferred is not None and _is_resting_on_stack(grid, inferred.cells):
        for r, c in inferred.cells:
            if r >= board_top_row and board.grid[r][c] is None:
                board.grid[r][c] = inferred.piece

    # ゲームプレイ中でない画面（ポーズ・ゲームオーバー等）を、待ち時間なしで
    # その場のtickだけで弾く。ネクスト2手目以降はライン消去エフェクトや
    # 文字表示で隠れることがあり信頼できないため見ない。ネクスト1手目・
    # ホールド・盤面の3つが同時に「何もない」場合だけを対象にする
    # （通常プレイ中はこの3つが同時に空になることはまずないため誤検知しない）。
    next_piece_1_ok = bool(next_pieces_raw) and next_pieces_raw[0] in ALL_PIECE_NAMES
    board_is_empty = all(cell is None for row in board.grid for cell in row)
    if not next_piece_1_ok and hold_piece is None and board_is_empty:
        return None

    return RecognitionResult(
        current_piece=inferred.piece if inferred is not None else None,
        current_piece_min_row=inferred.min_row if inferred is not None else 0,
        hold_piece=hold_piece,
        hold_known=hold_known,
        next_queue=next_queue,
        next_slots_raw=next_slots_raw,
        board=board,
        board_key=board_key,
        settled_top_row=effective_settled_top_row,
        raw_settled_top_row=raw_settled_top_row,
        pending_grid=pending_grid,
        confirmed_grid=confirmed_grid,
        garbage_rise=garbage_rise,
    )

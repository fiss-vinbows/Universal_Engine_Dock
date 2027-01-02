"""盤面画像 → 論理盤面(ミノ種類の2次元配列) への変換"""

from __future__ import annotations

import numpy as np

from uedock.games.tetris.vision import vision_native
from uedock.games.tetris.vision.piece_colors import RGB
from uedock.games.tetris.vision.template_matcher import channel_max_min, get_templates, match_cell_templates

# セル境界の枠線を避けるため、セル画像から内側だけを切り出す際のマージン比率。
_CELL_MARGIN_RATIO = 0.15

# セル内最大chroma(色の鮮やかさ)がこの値未満なら「彩度のある通常ミノではない」とみなす。
# 空セルの背景（透かし模様のノイズ含む）はchroma～20程度、通常ミノは100以上あるため
# 十分な安全マージンを取っている。GARBAGEのフォールバック判定に使う
# (テンプレートマッチングでGARBAGEを扱わない理由はtemplate_matcher.pyのdocstring参照)。
_MIN_PIECE_CHROMA = 60.0

# chromaが低くても、明度がこの値以上の画素が多ければ「ガベージブロック(白灰色)」とみなす。
# 空セル背景の明度は～55程度、ガベージブロックは～200以上あるため十分なマージンがある。
_MIN_GARBAGE_BRIGHTNESS = 150.0

# おじゃまとみなすのに必要な、セル内の明るい画素の割合。実機の画像を横へ16pxまでずらして測ると、
# おじゃまのマスは43%以上、隣がはみ出した穴のマスは31%以下だったので、その間に置く。
_MIN_GARBAGE_BRIGHT_RATIO = 0.4

# 端の列で空と読まれたマスをおじゃまとして拾い直すのに必要な、その行のおじゃまのマスの割合
# (_recover_edge_garbage参照)。
_EDGE_RECOVERY_ROW_RATIO = 0.7

# セル全体の代表色(中央値)がこの明度以上かつ彩度が十分なら、テンプレートに
# 一致しなくても「ブロックが存在する(種類は不明)」とみなす
# (_classify_as_garbage_or_empty参照)。背景の暗い透かし模様を誤って
# ブロックにしないため、明度に下限を設ける。実測では、実ブロックの
# 明度中央値は120以上、背景は80未満だった。
_MIN_UNKNOWN_BLOCK_BRIGHTNESS = 120.0

# 「ブロックは存在するが種類を特定できない」セルを表す値。
# GARBAGEと区別する理由: GARBAGEには「まばらな行は演出ノイズとして打ち消す」
# という専用処理(_discard_sparse_garbage_rows)があり、そこへ混ぜると
# 種類不明のブロックまで一緒に消されてしまう。実際、最初はGARBAGEを
# 流用したところ、この処理に消されて誤判定が50件残った。
# 1つの値に2つの意味を持たせない。
UNKNOWN_BLOCK = "UNKNOWN"

def read_board_grid(
    board_image: np.ndarray,
    cols: int,
    rows: int,
    previous_grid_hint: list[list[str | None]] | None = None,
) -> list[list[str | None]]:
    """盤面領域のRGB画像から、各セルのミノ種類を判定して2次元配列で返す。

    board_image: (height, width, 3) のRGB配列。盤面全体（枠を含まない内側）を想定。
    previous_grid_hint: read_board_grid_with_samples参照。
    戻り値: grid[row][col] = ピース名 ("I","O","T","S","Z","J","L","GARBAGE") または None(空)
    """
    grid, _samples = read_board_grid_with_samples(board_image, cols, rows, previous_grid_hint)
    return grid


def read_board_grid_with_samples(
    board_image: np.ndarray,
    cols: int,
    rows: int,
    previous_grid_hint: list[list[str | None]] | None = None,
) -> tuple[list[list[str | None]], list[list[RGB]]]:
    """read_board_gridと同じ結果に加えて、各セルの生RGBサンプルも返す。

    生サンプルは、I/Jのように色相が非常に近いミノを、盤面上の1マスだけでなく
    複数マス(連結成分全体)から再判定する際に使う（呼び出し側でHue/明度を集計するため）。

    7色のミノは、あらかじめ用意したテンプレート画像とのピクセル一致率で
    判定する(詳細はtemplate_matcher.pyのモジュールdocstring参照)。GARBAGE
    (お邪魔ブロック)はテンプレートマッチングの対象に含めず、彩度・明度の
    閾値による従来通りの判定にフォールバックする。

    previous_grid_hint: _classify_as_garbage_or_empty参照。直前tickで確定
    していたgrid(呼び出し側のRecognitionResult.board.grid)。彩度は高い
    ものの7色のどのテンプレートにも一致しなかった曖昧なセルで、直前に
    実際にミノが確定していた場合、空扱いにせず直前の判定を維持するために使う。

    Rust 版(vision_native.py)が使えればそれで読む。下の Python 版は、使えない時の代わりと、突き合わせの基準。
    """
    found = vision_native.read_board(board_image, cols, rows, previous_grid_hint)
    if found is not None:
        return found
    templates = get_templates()
    grid: list[list[str | None]] = [[None] * cols for _ in range(rows)]
    samples: list[list[RGB]] = [[RGB(0, 0, 0)] * cols for _ in range(rows)]
    empty_edge_patches: dict[tuple[int, int], np.ndarray] = {}  # 空と読んだ、左右の端の列のマス
    for cells, patches in _extract_cell_patches(board_image, cols, rows):
        labels = match_cell_templates(patches, templates)
        unmatched = [i for i, label in enumerate(labels) if label is None]
        if unmatched:
            previous_labels = [
                previous_grid_hint[cells[i][0]][cells[i][1]] if previous_grid_hint is not None else None
                for i in unmatched
            ]
            for i, label in zip(unmatched, _classify_unmatched_cells(patches[unmatched], previous_labels)):
                labels[i] = label
        for (row, col), label, color, patch in zip(cells, labels, _representative_colors(patches), patches):
            grid[row][col] = label
            samples[row][col] = color
            if label is None and col in (0, cols - 1):
                empty_edge_patches[(row, col)] = patch

    _recover_edge_garbage(grid, cols, empty_edge_patches)
    _discard_sparse_garbage_rows(grid, cols)
    return grid, samples


def _extract_cell_patches(
    image: np.ndarray, cols: int, rows: int
) -> list[tuple[list[tuple[int, int]], np.ndarray]]:
    """全セルの画像を、境界の枠線を避けて内側だけ切り出し、同じ大きさのセルごとにまとめる。

    戻り値: [(セルの(row, col)の一覧, それぞれの画像を重ねた(N, h, w, 3)の配列)]。
    盤面の幅や高さがマス数で割り切れない時は、セルの大きさが1px違うことがあるので、まとまりは複数になる。
    """
    cell_w = image.shape[1] / cols
    cell_h = image.shape[0] / rows
    margin_x = max(1, int(cell_w * _CELL_MARGIN_RATIO))
    margin_y = max(1, int(cell_h * _CELL_MARGIN_RATIO))

    # (高さ, 幅) → [(row, col, 上端, 左端)]
    groups: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
    for row in range(rows):
        y0, y1 = int(row * cell_h), int((row + 1) * cell_h)
        for col in range(cols):
            x0, x1 = int(col * cell_w), int((col + 1) * cell_w)
            top, bottom, left, right = y0 + margin_y, y1 - margin_y, x0 + margin_x, x1 - margin_x
            if bottom <= top or right <= left:  # 内側が残らないほど小さいセルは全体を使う
                top, bottom, left, right = y0, y1, x0, x1
            groups.setdefault((bottom - top, right - left), []).append((row, col, top, left))

    result = []
    for (height, width), members in groups.items():
        row_index = np.array([top for _row, _col, top, _left in members])[:, None] + np.arange(height)
        col_index = np.array([left for _row, _col, _top, left in members])[:, None] + np.arange(width)
        patches = image[row_index[:, :, None], col_index[:, None, :]]
        result.append(([(row, col) for row, col, _top, _left in members], patches))
    return result


def _classify_unmatched_cells(patches: np.ndarray, previous_labels: list[str | None]) -> list[str | None]:
    """テンプレートに一致しなかったセル(N, h, w, 3)を、彩度・明度の閾値でGARBAGEか空マスか判定する。

    GARBAGE(お邪魔ブロック)は彩度がほぼゼロの灰色で「特定の色相」を持たない
    ため、7色のミノのようにテンプレートとの厳密な色一致では判定しない
    (詳細はtemplate_matcher.pyのモジュールdocstring参照)。彩度が低く、かつ
    明度が一定以上あれば、多少の明るさのブレを許容してGARBAGEとみなす。
    明るい画素が少しあるだけではおじゃまとしない(_bright_enough_for_garbage参照)。

    previous_labels: 直前tickでそれぞれのセルに確定していたミノ種類(read_board_grid_
    with_samples参照)。patchesと同じ順に並べる。

    ライン消去("TETRIS")等の
    光エフェクトが盤面を覆う瞬間、実際には設置済みのミノがあるセルでも、その
    彩度の高いピクセル色がどの7色テンプレートとも十分近くなくなり(エフェクトの
    色が混ざるため)、この関数に「彩度は高いが未知の色」として渡ってくることが
    実測で確認された(Lミノの一致率が0.76→0.07へ1フレームで崩壊)。このエフェクトは
    複数tickにまたがって持続するため、単発ノイズ用の2tickデバウンス(呼び出し側の
    _stabilize_settled_grid)では「2tick連続で同じ間違った値(空)」が観測されて
    しまい素通りしてしまう。彩度が高い=本物の未知の色ノイズという前提自体は
    正しいが、直前tickで実際にミノが確定していたセルに限っては、エフェクトによる
    一時的な色のブレである可能性の方が高いため、空扱いにせず直前の判定を維持する。
    """
    max_c, min_c = channel_max_min(patches)
    vivid = (max_c - min_c).max(axis=(1, 2)) >= _MIN_PIECE_CHROMA
    bright = _bright_enough_for_garbage(max_c)
    # 彩度の高いピクセルが無いセルは、明るければGARBAGE、暗ければ空マス
    labels: list[str | None] = ["GARBAGE" if b and not v else None for v, b in zip(vivid, bright)]

    # 彩度の高いピクセルがあれば、7色のどれにも一致しなかっただけで
    # GARBAGEでもない(未知の色・ノイズ)ので、空マス扱いにする。ただし
    # 直前に実際にミノが確定していたセルは、光エフェクトによる一時的な
    # 誤読の可能性が高いため、空扱いにせず直前の判定を維持する。
    vivid_cells = np.flatnonzero(vivid)
    medians = []
    if vivid_cells.size:
        pixels = patches[vivid_cells].reshape(vivid_cells.size, -1, 3).astype(np.float32)  # (N, 画素数, 3)
        medians = np.median(pixels, axis=1)
    for i, median in zip(vivid_cells, medians):
        previous_label = previous_labels[i]
        if (
            previous_label is not None
            and previous_label != "GARBAGE"
            and float(median.max()) >= _MIN_UNKNOWN_BLOCK_BRIGHTNESS
        ):
            # 維持するのはセル全体が明るい場合
            # だけ。閃光中の本物のブロックは中央値の明るさが250前後あるのに
            # 対し、落下中ミノのゴースト(着地位置の表示)は内部が暗く(75前後)
            # 縁のピクセルだけ彩度が高い。ゴーストにもこの救済が効いていた
            # ため、ライン消去の閃光で誤読された/消去前の行に残った古い
            # ラベルが、消去後に同じ位置へ来たゴーストの下で10フレーム以上
            # 「置いたブロック」として生き残り、AIと開幕テンプレの両方に
            # 幻の4マス入りの盤面が渡っていた(TSD直後の中断の直接原因)。
            labels[i] = previous_label
        # 【種類は分からないが「何かある」ことは分かる場合】
        # セル全体を代表する色(中央値)が鮮やかで明るいなら、そこには
        # ブロックが存在する。テンプレートに一致しないのは、光エフェクトで
        # 色が変わって種類を特定できないだけである。
        #
        # ここを「空マス」にすると、実在するブロックの上へAIが配置を提案し、
        # 既存ブロックと重なる「干渉」になる。実機で支援が成立しないほど
        # 頻発した。直前の判定による救済(上の分岐)は、置いた瞬間から光って
        # いて一度も確定できなかったブロックには効かない。
        #
        # 種類が分からないままAIへ渡せるのは、着地済み盤面については
        # 占有情報だけあれば足りるため(GARBAGEはTBPでも「何かある」を
        # 表す)。分からないものを「空」と決めつけない、という方針に沿う。
        elif float(median.max() - median.min()) >= _MIN_PIECE_CHROMA and float(
            median.max()
        ) >= _MIN_UNKNOWN_BLOCK_BRIGHTNESS:
            labels[i] = UNKNOWN_BLOCK
    return labels


def _classify_as_garbage_or_empty(patch: np.ndarray, previous_label: str | None = None) -> str | None:
    """セル1つ分(h, w, 3)の _classify_unmatched_cells。"""
    return _classify_unmatched_cells(patch[None], [previous_label])[0]


def _bright_enough_for_garbage(max_c: np.ndarray) -> np.ndarray:
    """各セル(N, h, w)で、おじゃまの明るさ以上の画素がおじゃまとみなせる割合あるか。max_cは画素ごとのRGBの最大値。

    「明るい画素が1つでもあれば」にすると、画面が横に揺れて隣のおじゃまが穴のマスへ
    少しはみ出しただけで、穴が埋まっていると読んでしまう。
    """
    bright = np.count_nonzero(max_c >= _MIN_GARBAGE_BRIGHTNESS, axis=(1, 2))
    return bright >= max_c.shape[1] * max_c.shape[2] * _MIN_GARBAGE_BRIGHT_RATIO


def _recover_edge_garbage(
    grid: list[list[str | None]], cols: int, empty_edge_patches: dict[tuple[int, int], np.ndarray]
) -> None:
    """画面の横揺れで空と読まれた、左右の端の列のおじゃまを拾い直す。

    盤面を読む位置は固定なので、ゲーム画面が横に揺れると、端の列に外枠の色の付いた画素が
    入る。すると灰色ではないと判定されて、おじゃまの端の列が丸ごと空になる。

    行のほとんどがおじゃまで、色の付いた画素があるために空と読まれたマスのうち、外枠と反対側の
    半分が、色の付いた画素の無い明るい灰色なら、おじゃまとする。本当の穴に光の演出が重なった時は
    内側にも色が付くので、拾い直さない(セル全体の代表色だけで判定すると、実機の画像で、光の重なった
    穴を埋めてしまった)。

    empty_edge_patches: 空と読んだ端の列のマス {(row, col): (h, w, 3)の画像}。
    """
    # 拾い直す前の数で行を判断する(片方の端を拾ったことで、もう片方の条件が変わらないようにする)
    garbage_counts = [row.count("GARBAGE") for row in grid]
    for (row, col), patch in empty_edge_patches.items():
        if garbage_counts[row] < cols * _EDGE_RECOVERY_ROW_RATIO:
            continue
        max_c, min_c = channel_max_min(patch[None])
        chroma = max_c - min_c
        if chroma.max() < _MIN_PIECE_CHROMA:  # 色の付いた画素が無いのに空なのは暗いから。拾い直さない
            continue
        width = patch.shape[1]
        inner_half = slice(width // 2, None) if col == 0 else slice(0, width - width // 2)
        if chroma[:, :, inner_half].max() < _MIN_PIECE_CHROMA and _bright_enough_for_garbage(max_c[:, :, inner_half])[0]:
            grid[row][col] = "GARBAGE"


def _representative_colors(patches: np.ndarray) -> list[RGB]:
    """各セル(N, h, w, 3)内で最も彩度が高いピクセルの色を、I/J再判定用の生サンプルとして返す。

    ぷよぷよテトリスのミノ描画はグロス（光沢）効果でセル中心が暗く落ち込むため、
    中心付近の平均色を使うと暗い色に引っ張られて誤判定しやすい。
    ミノの縁は彩度が高く、盤面の暗い背景（低彩度）とは明確に区別できるため、
    彩度最大点を採用することでグロス効果の影響を避ける。
    """
    max_c, min_c = channel_max_min(patches)
    best = (max_c - min_c).reshape(len(patches), -1).argmax(axis=1)  # 同じ彩度なら先の画素
    picked = patches.reshape(len(patches), -1, 3)[np.arange(len(patches)), best]
    return [RGB(int(r), int(g), int(b)) for r, g, b in picked]


def _discard_sparse_garbage_rows(grid: list[list[str | None]], cols: int) -> None:
    """GARBAGE判定が疎らな行は演出エフェクト等のノイズとみなし、その行のGARBAGE判定を取り消す。

    ライン消去演出などの明るい閃光エフェクトは、色空間上でガベージブロック(白灰色)と
    ほぼ区別がつかず、色ベースの判定だけでは避けられない。しかし本物のガベージラインは
    （穴を除いて）ほぼ全列が埋まっているという構造上の性質があるため、
    GARBAGE判定されたセル数が極端に少ない行は信頼しない（Noneに戻す）ことで、
    エフェクトによる散発的な誤検出を弾く。

    以前は閾値を「cols-1（10列中9列）」としていたが、これでは背景の透かし模様の
    ノイズ等でたった1マスGARBAGE判定に失敗しただけで、本物のガベージ行（実際には
    9〜10マス埋まっている）が丸ごと「空」に化けてしまい、盤面の高さ・穴の計算が
    根本から狂うという重大な問題があった（実機で、2段のガベージ行が追加された
    直後に最善手が明らかにおかしくなる不具合として確認された）。ガベージ行は
    「ほぼ全列が埋まっている」という構造的な特徴があれば十分本物と判断できるため、
    半分以上のマスがGARBAGEと判定できていれば行を保持するよう閾値を緩和する。
    エフェクトの誤検出は通常1〜2マス程度にしか出ないため、これでも弾ける。
    """
    min_garbage_count = max(1, cols // 2)
    for row in grid:
        garbage_count = sum(1 for cell in row if cell == "GARBAGE")
        if 0 < garbage_count < min_garbage_count:
            for i, cell in enumerate(row):
                if cell == "GARBAGE":
                    row[i] = None

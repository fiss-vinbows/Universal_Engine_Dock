"""画面認識の時系列から、片方のプレイヤーのゲーム状態を追跡する

board_reader が返すのは「そのフレームに見えているもの」で、落下中の組ぷよ・
回転の残像・落下中のおじゃま・連鎖の消去アニメなどが混ざる。ここでは連続した
フレームの認識結果を受け取り、以下を導く(画面キャプチャに依存しない純粋な
ロジックで、動画のリプレイや単体テストで検証できる):

  - settled: 確定盤面
  - 現在操作中の組ぷよ / ネクスト / ネクネク
  - 手番の切り替わり(spawn)と、思考してよいタイミング(turn_ready)
  - 連鎖中(chain_active)と連鎖数の推定
  - 予告おじゃま個数(時間的に安定した値)

【盤面の取り込み方針】
ぷよぷよでは、組ぷよを設置した直後にネクスト枠が入れ替わり(=spawn)、その後に
「ちぎりの落下 → 連鎖 → おじゃまの落下」がすべて起きてから操作が始まる。
つまり盤面が本当に変わるのは spawn 直後の一定期間に限られる。一方、操作中は
組ぷよが柱の上を通過したり回転の残像が出たりして、「下に空きが無い」だけでは
落下中のぷよを除外できない。そこで:

  1. spawn を検出したら「取り込み待ち」状態に入る
  2. 観測盤面(各列の下から連続して埋まっている部分)が一定時間変化しなくなったら、
     それを確定盤面として取り込み、turn_ready を出して「操作中」状態へ移る
  3. 操作中は観測盤面を無視する(確定盤面は次の spawn まで変えない)

取り込み待ちの間に観測のぷよ数が減れば連鎖中とみなし、減少の回数で連鎖数を
推定する。

【提示を速くするための早期取り込み】(実機で「盤面が高いと提案が間に合わない」ため)
  - 先読み: 呼び出し側は提案を出した後、「提案通りに置いた後の盤面」を
    set_expected() で渡しておく。spawn 後の観測がそれと一致したら安定待ちなしで
    即取り込む(提案に従って置いている限り、遅延は spawn 検出分だけになる)
  - 連鎖もおじゃま落下も起きない設置(観測 = 確定盤面+2個、同色4連結なし、
    予告おじゃまなし)は安定待ちなしで取り込む

連鎖演出のテキストに隠れたセルが空と誤判定されると列の上側がまとめて欠けるため、
観測は同じ結果が連続フレームで一致した時だけ採用する。

【13段目のぷよ】
13段目に置かれたぷよは画面に描かれないため、認識では常に空に見える。だが思考には
影響する(実機で、13段目に置いた赤が抜けた盤面で計算し「9連鎖」と表示したが実際は
14連鎖だった)。そこで13段目の内容を別に記憶する(_hidden):
  - 先読みが一致した時は、期待盤面(amaの置いた後の盤面。13段目を含む)の13段目を引き継ぐ
  - それ以外でも、設置で色ぷよが1個しか増えず、その列が12段目まで埋まっていれば、
    残りの1個(設置した組ぷよのもう一方の色)が13段目にあると推定する
  - その列の12段目が空になったら(落ちてきて見えるようになる)記憶を消す
  - おじゃまも13段目に入る。予告が消えた(降り始めた)数より見えて増えた数が少なければ、
    12段目まで埋まっていて、配られるはずの分(降った数 ÷ 6 個)が見えていない列の13段目に
    おじゃまがあると推定する(実機の異種戦で、予告 7 → 見えたのは 5、予告 8 → 6 があった)。
    端数がどの列に配られたか決められない時は、決まる列だけ足す

色は board_reader のゲーム色名のまま扱う(ama のスロットへの写像は呼び出し側)。

ふだん動くのは、同じ規則の Rust 版(tracker_native)。この Python 版は、DLL が使えない時の代わりと、突き合わせの基準になる。
規則を変える時は両方を変える(tests/puyo/test_tracker_native.py が突き合わせる)。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .chain_infer import SPAWN_COL, totals_fit
from .chain_native import infer_chain, resume_chain, simulate_chain
from .chain_sim import ChainResult
from .puyo_field import COLS, ROWS
from ..vision.cell_classifier import EMPTY, GARBAGE, GAME_COLORS, RED, UNKNOWN

Pair = tuple[str, str]  # (子, 軸)

# spawn 後、観測盤面がこの秒数変化しなければ取り込んで turn_ready を出す。
# ちぎりの落下はこれより短い
SETTLE_SECONDS = 0.3
# 連鎖の各段の間: 消えるぷよは点滅(フレームごとに現れたり消えたり)するので観測は
# 安定しないが、消えて落下した後〜次の点滅までに約0.3秒の安定した隙間がある。
# その隙間では次に消える同色4連結が盤面に残っているので、4連結がある間は取り込まない
# (実機で11連鎖の途中を「連鎖終了」と誤判定し、連鎖前の盤面で思考してしまった)。
# ただし認識ミスで4連結に見え続ける場合に備え、この秒数を超えたら取り込む
POPPABLE_MAX_WAIT_SECONDS = 2.0
# 発火直前の盤面(引き金込み)を復元できた連鎖は、再現した連鎖後の盤面より色ぷよが多い観測を
# 「連鎖終了」としない。
# ただし復元が間違っていた時のため、減少が無いままこの秒数を超えたら取り込む
CHAIN_EXPECTED_MAX_WAIT_SECONDS = 4.0
# 再現した連鎖の段数が残っている間は、残りの段数 × この秒数まで待つ(上の4秒より長ければ)。相手の大連鎖と同時の時などに
# 盤面の減少が5秒見えず、4秒で打ち切って12連鎖を「6連鎖」と確定し、続きを別の連鎖として数えた。
# 連鎖が本当に終わっていれば次の組ぷよが出て SPAWNED_CHAIN_FORCE_END_SECONDS で終えるので、長く待っても自由落下しない
CHAIN_EXPECTED_SECONDS_PER_STEP = 2.0
# 連鎖中に次の組ぷよの出現を検出した後は、盤面がこの秒数変わらなければ再現の見込み・消せる形を待たずに連鎖の終わりとする
SPAWNED_CHAIN_QUIET_SECONDS = 1.0
# 再現した連鎖の段数まで消えたのを見た後、最後の段からこの秒数以上たって出現を検出したら、再現した連鎖後の盤面ですぐ取り込む
# 連鎖中に出現を検出してからこの秒数たっても連鎖が終わらなければ、盤面の安定を待たずに取り込む
SPAWNED_CHAIN_FORCE_END_SECONDS = 0.5
SPAWN_AFTER_STEP_MIN_SECONDS = 0.2
# ネクストが変わった時、新しいネクストが以前のネクネクと一致しなくても、
# このフレーム数続けば(認識の食い違いが定常化したとみなして)spawn として受け入れる
NEXT_RESYNC_FRAMES = 8
# 再現した連鎖の段がまだ残っている間は、ネクネクだけの変化(同じ組ぷよが続く時の出現の証拠)がこの秒数続くまで出現にしない。
# 2026-12-19: 6連鎖の2段目の後にネクネクの (紫, 赤) を一瞬 (紫, 黄) と読み、連鎖を 2連鎖 360点で区切った
SAME_PAIR_IN_CHAIN_SECONDS = 0.5
# 相手の連鎖は、読めないぷよが出現マスにあるかもしれない間と、消える組が見えている間と、連鎖後の予想より少なく見える間は、
# 次の組ぷよが出るか、この秒数動かなくなるまで終わりにしない
RIVAL_CHAIN_QUIET_SECONDS = 4.0
# ゲームの点数が再現の点数に届いていない間は、点数も盤面もこの秒数動かなくなるまで連鎖を終わりにしない
# (2026-12-27: 1段を2段と数えた・盤面が一瞬空に読めた時に、最後の段の前で終わりにした。その時の点数の間隔は最大 1.5秒)
CHAIN_SCORE_WAIT_SECONDS = 2.0
# 連鎖の1段にかかる最短の時間(秒)。再現した段数×この時間がたつまでは、連鎖は終わらない
CHAIN_STEP_MIN_SECONDS = 0.6
# 点滅から作り直した盤面と、確定盤面に置いた手を足した盤面の個数の差が、これ以下なら読み落とし・読み足しとみなす
FLASH_MAX_MISREAD = 4
# 予告おじゃまはこの秒数同じ値が続いたら採用する(落下中のおじゃまが帯を横切る誤検出を除く)
PENDING_STABLE_SECONDS = 0.15
# 予告が減って(降り始めて)から、この秒数のうちに取り込んだおじゃまの増加を、その予告の分とみなす。
# 実機では予告が 0 になって約 0.9 秒後に降り終わる
INCOMING_GARBAGE_SECONDS = 3.0
# ネクストは同じ値がこのフレーム数続いたら採用する(枠のぷよが移動中は別の色に見える)
NEXT_STABLE_FRAMES = 2
# ネクスト枠の入れ替わりが筋の通った読み(新しいネクスト = 以前のネクネク)なら、1回の読みで受け入れる
NEXT_EARLY_SWAP = True
# 観測盤面は同じ結果がこのフレーム数続いたら採用する
OBSERVED_STABLE_FRAMES = 2
# 連鎖では最低4個消える。これ未満の減少は認識の揺れとみなす
CHAIN_MIN_DECREASE = 3
# 確定盤面から空に変わったマスがおじゃまだけの減少は、消去ではなく読み違いとみなして連鎖を始めない
# (おじゃまは隣の色ぷよが消える時にしか消えない)。異種戦の灰色ブロックは、攻撃の演出(画面の明るさ・揺れ・
# 光の筋)で空と読まれ、その上の列が浮いているとみなされて消え、偽の連鎖開始になった(2026-12-05 の実機、
# 68 秒・105 秒)。読みが本当に変わった時に止まり続けないよう、この秒数続いたら通す
GARBAGE_ONLY_LOSS_MAX_SECONDS = 1.0
# 連鎖の各段の消去は、減少がこの秒数以内に連続していれば同じ段とみなす
CHAIN_STEP_MERGE_SECONDS = 0.2
# ネクストが読めない(演出がネクスト枠を覆う等)間の設置検出: 操作中に確定盤面より
# 操作中の組ぷよの色2個だけ増えた観測がこの秒数続いたら設置(spawn)とみなす。
# 演出中にネクストが読めず、3手置いても手番が進まなかった(5〜7秒の遅れ)
PLACEMENT_FALLBACK_SECONDS = 0.3
# 診断: 操作中の組ぷよが着地した(観測が確定盤面より2個以上増えた)のに、この秒数たっても次の spawn を
# 検出できない時、数フレームおきにネクスト枠の読み取りと代替検出の条件を spawn_wait として記録する
SPAWN_WAIT_DIAG_SECONDS = 0.6
# 同一ツモが3組以上続いてネクスト枠が変わらない時の設置検出: 置いた組ぷよが確定盤面に入ってからこの秒数が過ぎ、
# 次の組ぷよの色が浮いて見えたフレームがこの回数あれば設置とみなす(新しい組ぷよが見えたことが証拠なので短くてよい)
SAME_PAIR_FALLBACK_SECONDS = 0.15
SAME_PAIR_EVIDENCE_FRAMES = 3
SAME_PAIR_SPAWN_ROWS = 4  # 新しい組ぷよが出たとみなす範囲(上から何段か。row=0 が13段目)
# 出現した直後の組ぷよは、出現位置(12段目の3列目)で色に関係なく赤に読めることがある(出現の演出。試合開始の検出の記録では
# 読み違えた83回がすべて赤)。同じ組ぷよが続いてネクスト枠が変わらない時の出現の証拠に、出現位置の赤も数える
SPAWN_FLASH_COLOR = RED
SPAWN_WAIT_DIAG_EVERY = 3  # 何フレームおきに記録するか
SPAWN_WAIT_DIAG_MAX = 30  # 1回の待ちで記録する上限
# 開始時の組ぷよの推定: 浮いている2個が同じ色のまま段が下がる(または列が変わる)のをこの秒数以内に見たら確定
INITIAL_CANDIDATE_MAX_AGE_SECONDS = 1.5
# 開始を軸ぷよ1個で判定する時: 同じ色が続けて見えるフレーム数と、「直前の入れ替わり」とみなす秒数
START_AXIS_FRAMES = 2
START_SWAP_RECENT_SECONDS = 0.5
# 開始前の枠の入れ替わり(本当の試合開始)の、この秒数以上前に初手を検出していたら、それは開始前の画面の誤検出として取り消す
FAKE_INITIAL_GAP_SECONDS = 1.0
# spawn(ネクスト入替)無しの消去検出。
# 確定盤面より減った観測が連続 OBSERVED_STABLE_FRAMES フレーム(間隔 UNANNOUNCED_MAX_GAP_SECONDS 以内)
# 続いたら消去の疑いとして取り込み待ち(settling)に入り、通常の連鎖検出に渡す。
# 引き金の組ぷよ2個が未取込だと4個消しでも純減は2個なので UNANNOUNCED_MIN_LOSS=2
UNANNOUNCED_MIN_LOSS = 2
UNANNOUNCED_MAX_GAP_SECONDS = 0.2
# 引き金込みの盤面候補(設置直後に「操作中の組ぷよの色2個だけ増え、4連結がある」観測)の有効期間
TRIGGER_CANDIDATE_MAX_AGE_SECONDS = 0.5
# 点滅フレームからの発火直前盤面の復元: 消えるぷよは約0.3秒間
# 「見える/消える」を交互に繰り返し、見えるフレームでは目のある通常のぷよとして読める。
# 直近 FLASH_WINDOW_SECONDS の観測に「今の盤面を含み、差分がちょうど4連結以上の組(+隣のおじゃま)」の
# 盤面があれば、それが引き金込みの発火直前盤面。そこから全連鎖を正確に再現できる
FLASH_WINDOW_SECONDS = 0.6
FLASH_HISTORY_FRAMES = 20
# 演出(全消し直後のキャラクターのカットイン等)が盤面を覆うと、顔や服が色ぷよとして読まれる。
# 本物のぷよには白い目があるので、確定盤面に入りうる位置(各列の最下段から連続して埋まっている
# 部分)にある「目の無い色セル」がこの数以上なら、そのフレームは信用しない
COVERED_MIN_EYELESS = 5
# カットインがこの秒数以上続き、直前の確定盤面がこの個数以下なら「全消し」とみなす。
# 全消しの瞬間はカットインで盤面が覆われて「0個になった」フレームを見逃すので、カットイン自体を証拠にする
ALL_CLEAR_CUTIN_SECONDS = 0.5
ALL_CLEAR_CUTIN_MAX_PUYOS = 8
# ただし試合開始の演出もカットインとして読まれるので、直前の盤面にぷよがあり(この個数以上)、
# カットインが終わった後の盤面が空(新しい組ぷよの2個以下)であることを確認する
ALL_CLEAR_CUTIN_MIN_PUYOS = 2
ALL_CLEAR_AFTER_MAX_PUYOS = 2


@dataclass
class Snapshot:
    """1フレームぶんの認識結果。"""

    t: float  # 秒
    cells: list[list[str]]  # [row][col]、row=0 が13段目
    next1: Pair
    next2: Pair
    pending_garbage: int
    eyeless_cells: frozenset[tuple[int, int]] = frozenset()  # 色だが白い目が無いセル(演出の判定用)


@dataclass
class TrackerEvent:
    kind: str  # "spawn" / "turn_ready" / "chain_start" / "chain_step" / "chain_end" / "all_clear" / "garbage_rise" / "pending"
    t: float
    detail: str = ""


def _board_text(cells: list[list[str]]) -> str:
    return "\n".join("               " + "".join(_SHORT.get(c, "?") for c in row) for row in cells)


def settle_cells(cells: list[list[str]]) -> list[list[str]]:
    """各列で最下段から連続して埋まっている部分だけを残し、浮いているぷよを消す。"""
    out = [[EMPTY] * COLS for _ in range(ROWS)]
    for col in range(COLS):
        for row in range(ROWS - 1, -1, -1):
            c = cells[row][col]
            if c == EMPTY:
                break
            out[row][col] = c
    return out


# 組ぷよは13段目・12段目の3列目(row=0,1 / col=2)に出現する。ルール上、12段目3列目が
# 埋まった時点で負けなので、生きている試合の確定盤面でこの2マスが埋まることはない。
# 3列目が11段目まで積まれていると、スポーン直後の組ぷよが積みに接触して settle_cells で
# 「浮いていない」と判定され確定盤面に混入したので、
# 確定盤面の候補ではこの2マスを常に空として扱う。
SPAWN_CELLS = ((0, 2), (1, 2))


def clear_spawn_cells(cells: list[list[str]]) -> list[list[str]]:
    """組ぷよの出現位置(13・12段目の3列目)を空にした盤面を返す。"""
    if all(cells[r][c] == EMPTY for r, c in SPAWN_CELLS):
        return cells
    out = [row[:] for row in cells]
    for r, c in SPAWN_CELLS:
        out[r][c] = EMPTY
    return out


def drop_top_eyeless(cells: list[list[str]], eyeless: frozenset[tuple[int, int]]) -> list[list[str]]:
    """各列の最上部に乗った「白い目の無い色のマス」(攻撃の光などの演出)を空にした盤面を返す。

    演出は盤面の上部(11〜12段目)に出るので、積みが高いと settle_cells で浮いていないと判定され、
    偽の色ぷよとして確定盤面・観測個数に入った。評価データ(vision_eval、36枚)では本物のぷよ1789マスに
    目なしは0、演出を色と読んだ91マスのうち82が目なし。列を上から見て、目のある色ぷよ・おじゃまより
    下は消さない(連鎖中の文字や消える泡の下にある本物のぷよで連鎖の個数を狂わせないため)。"""
    if not eyeless:
        return cells
    out = None
    for col in range(COLS):
        for row in range(ROWS):
            c = cells[row][col]
            if c == EMPTY:
                continue
            if (row, col) not in eyeless:
                break
            if out is None:
                out = [line[:] for line in cells]
            out[row][col] = EMPTY
    return cells if out is None else out


def count_puyos(cells: list[list[str]]) -> int:
    return sum(1 for row in cells for c in row if c != EMPTY)


def free_cells(cells: list[list[str]]) -> int:
    """可視12段の空きマス数(13段目は数えない)。"""
    return sum(1 for row in cells[1:] for c in row if c == EMPTY)


def contains_board(observed: list[list[str]], base: list[list[str]]) -> bool:
    """base のぷよが全て同じ位置・同じ色で observed にあるか(増えた分は後から置いた組ぷよ・おじゃま)。"""
    return all(observed[r][c] == base[r][c] for r in range(ROWS) for c in range(COLS) if base[r][c] != EMPTY)


def count_colored(cells: list[list[str]]) -> int:
    return sum(1 for row in cells for c in row if c in GAME_COLORS)


def count_garbage(cells: list[list[str]]) -> int:
    return sum(1 for row in cells for c in row if c == GARBAGE)


# 攻撃の端数点: おじゃまは (連鎖の点 + 端数点) ÷ 70 個で、余りは次へ持ち越す。
# 実機は下キーを押しっぱなしで落とすので、落とした段数×1点(落下ボーナス)も端数点に入る
TARGET_POINT = 70


def placement_drop_rows(before: list[list[str]], after: list[list[str]]) -> int | None:
    """置く前と置いた後の盤面から、その手の落下ボーナス(落とした段数)を求める。

    増えた色ぷよがちょうど2個の時だけ数え、それ以外(おじゃまだけ増えた・見逃した手が混ざった)は None。
    段数は YamaNEKO のシミュレーターと同じく、出現位置(13段目)から低い方の着地点まで = 12 − 着地の段(下から0)。
    """
    added = [(r, c) for r in range(ROWS) for c in range(COLS) if after[r][c] in GAME_COLORS and before[r][c] == EMPTY]
    if len(added) != 2:
        return None
    land = min(ROWS - 1 - r for r, _ in added)
    return max(0, 12 - land)


def carry_after_chain(carry: int, drop_rows: int | None, score: int | None, target_point: int = TARGET_POINT) -> int:
    """連鎖が終わった後の端数点。連鎖の点が分からない(引き金を捉えられなかった)時は 0 とみなす。
    target_point はおじゃま1個に必要な点(マージンタイムで下がる)。"""
    if score is None:
        return 0
    return (carry + (drop_rows or 0) + score) % max(1, target_point)


def floating_puyos(cells: list[list[str]], settled: list[list[str]]) -> list[tuple[int, int, str]]:
    """確定盤面に含まれないぷよ (row, col, color)。"""
    return [
        (r, c, cells[r][c])
        for r in range(ROWS)
        for c in range(COLS)
        if cells[r][c] != EMPTY and settled[r][c] == EMPTY
    ]


def effect_over_spawn_area(cells: list[list[str]]) -> bool:
    """上から SAME_PAIR_SPAWN_ROWS 段以内に、色の読めないマスがあるか(=相手の攻撃の光などの演出が重なっている)。
    本物の組ぷよの出現では上の方に読めないマスは出ない。光が重なった画面では、光がネクストの色に読めることがある。"""
    return any(c == UNKNOWN for row in cells[:SAME_PAIR_SPAWN_ROWS] for c in row)


def new_pair_seen(
    cells: list[list[str]],
    settled: list[list[str]],
    base: list[list[str]],
    pair: tuple[str, str],
    eyeless: frozenset[tuple[int, int]] = frozenset(),
) -> bool:
    """同じ組ぷよが続いてネクスト枠が変わらない時に、新しい組ぷよ(pair)が出たことの証拠が見えるか。

    - 上から SAME_PAIR_SPAWN_ROWS 段以内に、pair の色が目つきで浮いて見える
    - 出現位置(12段目の3列目)に、base(置いた後の盤面)には無い pair の色が目つきで見えるか、出現の演出の色(SPAWN_FLASH_COLOR)が見える
      (3列目が11段なら組ぷよは出現位置で積みに乗り、浮いて見えない)
    出現の演出の色は出現位置の1マスだけで数える(上の方を通る攻撃の演出などを、組ぷよと読まないため)。
    演出が重なった画面(effect_over_spawn_area)は証拠にしない。目の無い色(eyeless)は演出かもしれないので、組ぷよの色としては数えない。"""
    if effect_over_spawn_area(cells):
        return False
    r, c = SPAWN_CELLS[1]
    if base[r][c] == EMPTY and (cells[r][c] == SPAWN_FLASH_COLOR or (cells[r][c] in pair and (r, c) not in eyeless)):
        return True
    return any(
        row < SAME_PAIR_SPAWN_ROWS and color in pair and (row, col) not in eyeless
        for row, col, color in floating_puyos(cells, settled)
    )


def has_poppable_group(cells: list[list[str]]) -> bool:
    """同色4個以上の連結があるか(=この盤面は消去が起きる)。"""
    seen = [[False] * COLS for _ in range(ROWS)]
    for r in range(ROWS):
        for c in range(COLS):
            color = cells[r][c]
            if color not in GAME_COLORS or seen[r][c]:
                continue
            stack = [(r, c)]
            seen[r][c] = True
            size = 0
            while stack:
                y, x = stack.pop()
                size += 1
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 0 <= ny < ROWS and 0 <= nx < COLS and not seen[ny][nx] and cells[ny][nx] == color:
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            if size >= 4:
                return True
    return False


def poppable_cells(cells: list[list[str]]) -> set[tuple[int, int]]:
    """同色4個以上の連結に属するマスの集合(=次に消えるマス)。"""
    seen = [[False] * COLS for _ in range(ROWS)]
    out: set[tuple[int, int]] = set()
    for r in range(ROWS):
        for c in range(COLS):
            color = cells[r][c]
            if color not in GAME_COLORS or seen[r][c]:
                continue
            stack = [(r, c)]
            seen[r][c] = True
            group = []
            while stack:
                y, x = stack.pop()
                group.append((y, x))
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 0 <= ny < ROWS and 0 <= nx < COLS and not seen[ny][nx] and cells[ny][nx] == color:
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            if len(group) >= 4:
                out.update(group)
    return out


def strip_moving_pair(settled: list[list[str]], prev: list[list[str]], pair: Pair | None) -> list[list[str]]:
    """盤面が高い時、スポーン直後の組ぷよが積みに接触して「浮いていない」ように見える
    (12段目3列目にスポーンし、その列が11段まで積まれている等)。前回の確定盤面より
    色ぷよが「設置の2個」より多く増えていれば、増えた分のうち操作中の組ぷよの色と
    一致する列の最上部のセル(最大2個)を取り除く。"""
    if pair is None:
        return settled
    added = [
        (r, c)
        for r in range(ROWS)
        for c in range(COLS)
        if settled[r][c] in GAME_COLORS and prev[r][c] == EMPTY
    ]
    extra = len(added) - 2
    # 増分が「設置2個+組ぷよ2個」を超える場合は前回の確定盤面が古い(起動直後など)ので触らない
    if extra <= 0 or extra > 2:
        return settled
    colors = set(pair)
    out = [row[:] for row in settled]
    # 列の最上部にあり、色が操作中の組ぷよと一致するセルを上から順に取り除く
    # (縦向きの組ぷよは1個取り除くと次のセルが最上部になる)
    for _ in range(min(extra, 2)):
        candidates = [
            (r, c)
            for r, c in sorted(added)
            if out[r][c] in colors and (r == 0 or out[r - 1][c] == EMPTY)
        ]
        if not candidates:
            break
        r, c = candidates[0]
        out[r][c] = EMPTY
    return out


_SHORT = {"red": "R", "yellow": "Y", "green": "G", "blue": "B", "purple": "P", GARBAGE: "#", EMPTY: ".", UNKNOWN: "?"}


def has_unknown(cells: list[list[str]]) -> bool:
    return any(c == UNKNOWN for row in cells for c in row)


def has_blocking_unknown(cells: list[list[str]]) -> bool:
    """確定盤面に入りうる位置(各列の最下段から連続して埋まっている部分)に unknown があるか。

    空マスの上に浮いている unknown は無視する: 全消し後に盤面上部へ重なる「全消し」バナーが
    黄・おじゃま・不明として読まれ、盤面更新が次の連鎖まで止まった。
    浮いているものは settle_cells でも落とされるので、確定盤面には影響しない。
    """
    for col in range(COLS):
        for row in range(ROWS - 1, -1, -1):
            c = cells[row][col]
            if c == EMPTY:
                break
            if c == UNKNOWN:
                return True
    return False


def is_covered(cells: list[list[str]], eyeless: frozenset[tuple[int, int]]) -> bool:
    """盤面が演出に覆われているか(確定盤面に入りうる位置に目の無い色セルが多い)。"""
    if len(eyeless) < COVERED_MIN_EYELESS:
        return False
    n = 0
    for col in range(COLS):
        for row in range(ROWS - 1, -1, -1):
            if cells[row][col] == EMPTY:
                break
            if (row, col) in eyeless:
                n += 1
    return n >= COVERED_MIN_EYELESS


def pair_known(pair: Pair) -> bool:
    return all(c in GAME_COLORS for c in pair)


@dataclass
class PlayerTracker:
    settled: list[list[str]] = field(default_factory=lambda: [[EMPTY] * COLS for _ in range(ROWS)])
    current_pair: Pair | None = None
    next1: Pair | None = None
    next2: Pair | None = None
    turn: int = 0  # spawn のたびに増える
    # 配ぷよ読み用: 手番ごとの操作中の組ぷよ(画面の色)。試合ごとに追跡を作り直すので試合の最初からの履歴になる
    pair_by_turn: dict = field(default_factory=dict)
    rival: bool = False  # 相手の側か(13段目のぷよの色を、自分の手から知ることができない)
    _chain_scored_t: float = -1.0  # 点数表示で連鎖の段が進んだのを最後に見た時刻
    chain_active: bool = False
    all_clear: bool = False  # 全消しボーナスを持っている(連鎖で盤面が空になった〜次の連鎖まで)
    chain_steps: int = 0  # 進行中(または直前)の連鎖の連鎖数の推定(点滅で段が合流するため過小になりがち)
    chain_dropped: int = 0  # 進行中の連鎖で消えたぷよの個数(連鎖の大きさの目安。4個=1連鎖)
    # 進行中の連鎖が全消しボーナスを消費した(=その連鎖に+30個が乗る)。all_clear は chain_start で
    # 落とすため、連鎖中の見積もりでボーナス分を取り落としていた
    chain_bonus: bool = False
    chain_before: list[list[str]] | None = None  # 進行中(または直前)の連鎖の直前の確定盤面(攻撃の再現・記録用)
    # 進行中の連鎖の観測: 段ごとに消えた個数と、直近の観測盤面(消えた後)。残りの連鎖はこの盤面を消して
    # 見積もる
    chain_step_drops: list[int] = field(default_factory=list)
    chain_observed: list[list[str]] | None = None
    chain_expected: ChainResult | None = None  # 発火直前盤面から再現した連鎖(復元できた時だけ)
    # 進行中の連鎖で2フレーム続けて見えた盤面(古い順・同じものは1回)。落ちてきた13段目のぷよから連鎖全体を逆算する(refine_chain)
    chain_seen: list[list[list[str]]] = field(default_factory=list)
    _chain_seen_prev: list[list[str]] | None = None
    _chain_total: tuple[int, float] | None = None  # 進行中の連鎖で、点数表示から数えた (ここまでの点数, 読んだ時刻)
    _chain_first: tuple[ChainResult, list[list[str]]] | None = None  # 逆算で置き換える前の、最初の再現と発火直前盤面
    _refined_with: tuple[int, int] = (0, 0)  # 最後に逆算した時の (見えた盤面の数, 読んだ合計の数)
    chain_started_t: float = 0.0  # 連鎖の開始を検出した時刻(相手の連鎖の残り時間の見積もり用)
    chain_score: int = 0  # 直前に終わった連鎖の点数(再現できた時。できなければ 0)
    _chain_last_change_t: float = -1.0  # 連鎖の開始・段の減少を最後に見た時刻
    pending_garbage: int = 0
    settling: bool = True  # spawn 後の取り込み待ち(True) / 操作中(False)
    _observed: list[list[str]] | None = None  # 連続フレームで一致した最新の観測盤面
    _observed_since: float = 0.0  # _observed がその内容になった時刻
    _observed_candidate: tuple[list[list[str]], int] | None = None  # (盤面, 連続フレーム数)
    _settled_count: int = 0
    # _settled_count を「設置後(消去前)の観測」で引き上げた時、その観測に消える4連結があったか。
    # 無ければその後の減少は消去ではない。確定盤面が基準の時(None)は従来どおり
    # 減少をそのまま消去とみなす(相手の引き金の組ぷよは盤面に無いことが多い)
    _raised_baseline_poppable: bool | None = None
    _garbage_only_loss_since: float | None = None  # 「空に変わったのがおじゃまだけ」の減少を見始めた時刻
    _last_chain_step_t: float = -1.0
    _pending_candidate: tuple[int, float] | None = None  # (値, 最初に見た時刻)
    _next_candidate: tuple[Pair, Pair, int] | None = None  # (next1, next2, 連続フレーム数)
    _expected: list[list[str]] | None = None  # 先読み用: 次の設置後に期待する盤面
    _next_mismatch_frames: int = 0  # 新ネクスト≠旧ネクネク が続いているフレーム数
    _hidden: list[str] = field(default_factory=lambda: [EMPTY] * COLS)  # 13段目(画面に見えない)の記憶
    # 降り始めたおじゃまの数(自分の連鎖中でない時に予告が減った分)と、最後に減った時刻。
    # 13段目に入ったおじゃまの推定に使う
    _incoming_garbage: int = 0
    _incoming_garbage_t: float = 0.0
    # 自分の連鎖中に予告が最後に減った分と、その時刻。相殺のことも、連鎖の終わりの検出より少し早く降り始めたことも
    # あるので、連鎖の後すぐにおじゃまが降ってきた時だけ、降った数として使う
    _chain_pending_drop: int = 0
    _chain_pending_drop_t: float = 0.0
    settling_since: float = 0.0  # 取り込み待ちに入った時刻(診断用)
    last_unknown: bool = False  # 直近の観測に unknown セルがあったか(診断用)
    last_observed_text: str = ""  # 直近の観測盤面(診断用)
    # 直近の観測で「積まれている」と見えたぷよの数(浮いているものは除く)。確定盤面と違い毎フレーム更新する。
    # 「組ぷよが着地したか」を素早く知るために使う(手番の進行を待つと着地の0.7秒後になる)
    observed_count: int = 0
    last_garbage_wait: str = ""  # おじゃまの後の取り込みを安定待ちにした理由(ログ用)
    observed_cells: list[list[str]] | None = None  # 直近の観測盤面(浮いているものを除く。着地の判定用)
    # 直近の観測盤面から、白い目の無い色のマス(着地予測の点・攻撃の演出)を空にしてから落とした盤面。目の無い色が無ければ
    # observed_cells と同じ。出現時点の先読みの盤面の比較に使う
    observed_cells_eyed: list[list[str]] | None = None
    floating_now: list[tuple[int, int, str]] = field(default_factory=list)  # 直近の観測で浮いているぷよ(行, 列, 色)
    last_raw_text: str = ""  # 直近の生の認識結果(unknown を含む。診断用)
    last_poppable: bool = False  # 直近の観測盤面に消えるはずの4連結があったか(診断用)
    last_take_in_t: float = 0.0  # 最後に確定盤面を取り込んだ時刻(診断用)
    # 確定盤面の由来: "stable"(観測が安定) / "simple"(単純な設置) / "garbage"(設置+降り終わったおじゃま) / "expected"(先読みの期待盤面と一致)。
    # expected は予測由来なので、それに一致した先読みは独立した観測の裏付けではない
    last_take_in_reason: str = ""
    # 消えるはずの4連結が見え続けている期間の開始時刻。spawn ではリセットしない:
    # 誤認識(全消し後の「ぜんけし」表示等)で偽の4連結が見え続けると、spawn のたびに
    # 待ち時間がリセットされて永遠に取り込めなくなる
    _poppable_since: float | None = None
    _last_placed_pair: Pair | None = None  # 直前の spawn で設置された組ぷよ(子, 軸)
    _next_unknown_since: float | None = None  # ネクストが読めなくなった時刻(診断・代替検出用)
    _covered_since: float | None = None  # カットインに覆われ始めた時刻(全消しの推定用)
    _all_clear_pending: bool = False  # カットインを見た。終わった後の盤面が空なら全消しと確定する
    _placed_candidate: tuple[list[list[str]], float] | None = None  # 代替検出の候補(盤面, 最初に見た時刻)
    # 盤面から設置を検出して手番を進めた後、ネクスト枠の表示がまだ追いついていない(同一ツモの連続で
    # 枠が変わらない、演出で読めない等)。枠が後から変わっても同じ手番を二重に数えない
    _placed_by_board: bool = False
    _covered_skips: int = 0  # 直近の spawn 以降、演出で覆われてネクストを読まなかったフレーム数(診断用)
    # 同一ツモの連続で枠が変わらない時の設置検出の状態(置いた組ぷよが入った確定盤面, 最初に見た時刻, 次の組ぷよが見えたフレーム数)
    _same_pair_wait: tuple[list[list[str]], float, int] | None = None
    _same_pair_prev_placed: list[list[str]] | None = None  # 直前のフレームで「置いた組ぷよが入った」と見えた盤面
    _after_chain_evidence: int = 0  # 連鎖の後、同じ組ぷよが続く時に新しい組ぷよが見えたフレーム数
    # 連鎖中に次の組ぷよの出現を検出した。組ぷよは連鎖が終わってから出るので、連鎖は終わっている
    _spawned_in_chain: bool = False
    _spawned_in_chain_t: float = 0.0  # その出現を検出した時刻
    _spawn_wait_since: float | None = None  # 着地を見てから spawn を待っている時刻(診断用、spawn でリセット)
    _spawn_wait_frames: int = 0
    _spawn_wait_logged: int = 0
    # 試合開始時に「浮いている2個」から推定した操作中の組ぷよが、まだ設置されていない。
    # この2個が確定盤面に取り込まれた時点で手番を進める
    _initial_pair_pending: bool = False
    # 開始前(手番も設置も無い)にネクスト枠が入れ替わった時の「これから出現する第1手」(旧 next1)。
    # 開始前の枠の入れ替わり(前の試合の残り→カウントダウンの第1・2手、カウントダウン→開始)を spawn に
    # すると、出現しない組ぷよの手番ができて提案がずれた
    _prestart_first: Pair | None = None
    # その入れ替わりで、枠が1つずれたか(旧ネクネクが新しいネクストになった)。前の試合の残りからの入れ替わりではなく、
    # 本当の開始だった証拠になる
    _prestart_shifted: bool = False
    # 対戦が始まった別の証拠(相手の初手を検出した)がある。あれば自分の初手は「動いた」のを待たずに確定する
    start_confirmed: bool = False
    # 開始を軸ぷよ1個で判定する: 開始前の枠の入れ替わりの時刻、相手の初手から分かった自分の
    # (現在, ネクスト, ネクネク)(両者のツモは同じ。app が入れる)、3列目の上で見えた軸ぷよの候補 (色, 連続フレーム数)
    _prestart_swap_t: float | None = None
    # 開始前の枠の入れ替わりの読みを最初に見た時刻(受け入れは2回の一致の後なので、それより早い)。初手の軸ぷよが入れ替わりの
    # 後に現れたかを比べる
    _prestart_swap_seen_t: float | None = None
    _next_candidate_t: float | None = None  # 今のネクスト枠の読みの候補を最初に見た時刻
    start_hint: tuple[Pair, Pair | None, Pair | None] | None = None
    _start_axis_candidate: tuple[str, int] | None = None
    _spawn_color_since: tuple[str, float] | None = None  # 3列目の上に見えている色と、見え始めた時刻
    # 開始時の組ぷよの推定候補 (色(整列), 上端の段, 列, 時刻)。動いている(段が下がる/列が変わる)のを見てから
    # 確定する
    _initial_candidate: tuple[tuple[str, str], int, int, float] | None = None
    _initial_spawn_t: float | None = None  # 初手(手番0)を検出した時刻(開始前の誤検出の取り消しに使う)
    # spawn 無しの消去検出: (減った観測盤面, 連続フレーム数, 時刻)
    _loss_candidate: tuple[list[list[str]], int, float] | None = None
    # spawn 無しで検出した連鎖の後、次の spawn を待っている(消費済みの current_pair で turn_ready を出さない)
    _await_spawn_after_chain: bool = False
    # 引き金込みの盤面候補(観測盤面, 時刻)。落下中の接触や残像でも成立しうるので「候補」
    _trigger_candidate: tuple[list[list[str]], float] | None = None
    # 確定した手の置き場所 (組ぷよ (子, 軸), {(行, 列): 色})。読めないマス(13段目)に着地したぷよの位置を決めるのに使う
    _placement_hint: tuple[Pair, dict[tuple[int, int], str]] | None = None
    # まだ盤面に取り込んでいない、13段目に置いたはずのぷよ (列, 色, 相方の (行, 列, 色))。出現を見た時に置き場所の手がかりから
    # 覚え、次の取り込みで13段目の記憶に移す。取り込みの前に次の手が置かれても失わない
    _pending_hidden: list[tuple[int, str, tuple[int, int, str] | None]] = field(default_factory=list)
    _noted_hint: object = None  # _pending_hidden に移した手がかり(同じものを二度使わない)
    # 今と1つ前の手番の置いた手を、本当に置いた物として教わっている(提案ではない)。13段目に入ったかを推測しない
    placement_taught: bool = False
    # 置いた手を教わっている時だけ使う(支援モードでは空のまま): 教わった手で13段目に入った色(列 → 色)と、
    # 確定盤面に教わった手を今の手番まで順に置いた盤面。発火の時に演出で画面を読み違えても、発火直前の盤面が分かる
    taught_hidden: dict[int, str] = field(default_factory=dict)
    taught_board: list[list[str]] | None = None
    carry: int = 0  # 攻撃の端数点
    # おじゃま1個に必要な点。端数点の余りに使う。
    # 正しくは連鎖を起こした時点の値だが、連鎖の終わりの値で計算する(連鎖の途中で区切りをまたいだ時だけ数点ずれる)
    target_point: int = TARGET_POINT
    chain_before_source: str = "settled_without_trigger"  # chain_before の由来(flash_frame / observed_trigger_candidate / settled_without_trigger)
    _recent_boards: list[tuple[float, list[list[str]], int]] = field(default_factory=list)  # 点滅検出用の直近の観測(時刻, 盤面, 個数)

    def _watch_unannounced_chain(self, snap: Snapshot, observed: list[list[str]]) -> bool:
        """操作中(settling=False)に確定盤面より減った観測が続いたら、消去の疑いとして取り込み待ちに入る。
        True を返したら settling=True になっている(以後は通常の連鎖検出が減少を chain_start にする)。
        おじゃまだけが減った・浮いたぷよの落下で一時的に欠けた・色ぷよが減っていない、は除外する。
        13段目は画面に見えないので比べない。"""
        baseline = self.settled[1:]
        colored_before = sum(c in GAME_COLORS for row in baseline for c in row)
        raw = clear_spawn_cells(snap.cells)[1:]
        colored_now = sum(c in GAME_COLORS for row in raw for c in row)  # 浮いているぷよも含む生観測
        loss = count_puyos(baseline) - count_puyos(observed[1:])
        if (
            not self.last_take_in_reason  # 初回の取り込み前は基準が無い
            or colored_before < 2
            or colored_before - colored_now < UNANNOUNCED_MIN_LOSS
            or loss < UNANNOUNCED_MIN_LOSS
            or count_garbage(observed) > count_garbage(baseline)
        ):
            self._loss_candidate = None
            return False
        prev = self._loss_candidate
        continuous = prev is not None and prev[0] == observed and 0.0 < snap.t - prev[2] <= UNANNOUNCED_MAX_GAP_SECONDS
        n = prev[1] + 1 if continuous else 1
        self._loss_candidate = ([row[:] for row in observed], n, snap.t)
        if n < OBSERVED_STABLE_FRAMES:
            return False
        self.settling = True
        self.settling_since = snap.t
        self._await_spawn_after_chain = True
        self._expected = None  # 連鎖の途中を先読み一致で確定しない
        self._observed = None
        self._observed_candidate = None
        self._observed_since = snap.t
        self._loss_candidate = None
        return True

    def _detect_flash(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent]) -> bool:
        """消去の点滅から発火直前の盤面(引き金込み)を復元して連鎖を開始する。

        今の観測 B に対し、直近の観測 A で「B のぷよは全て A にもあり、A にだけあるマスがちょうど
        A の4連結の組(と隣接するおじゃま)」なら、A が発火直前の盤面、B は消えた瞬間。
        検出したら chain_active にして A を chain_before(由来 flash_frame)に保存し、通常の段の数え方に渡す。
        """
        count = count_puyos(settled)
        # 履歴を更新(今の観測を含める前に判定する)
        history = self._recent_boards
        detected = False
        if not self.chain_active and self.current_pair is not None:
            for t0, board, n in reversed(history):
                if snap.t - t0 > FLASH_WINDOW_SECONDS:
                    break
                if n - count < 4:
                    continue
                if any(settled[r][c] != EMPTY and settled[r][c] != board[r][c] for r in range(ROWS) for c in range(COLS)):
                    continue  # B は A の部分集合でない
                missing = [(r, c) for r in range(ROWS) for c in range(COLS) if board[r][c] != EMPTY and settled[r][c] == EMPTY]
                # 4連結は読めないマス(13段目)を補った盤面で探す。引き金のぷよが13段目にあると、見える盤面には4連結が無い
                groups = poppable_cells(self._restore_invisible(self._with_expected_hidden(board)))
                if not groups:
                    continue
                # 消えたマスは「4連結の組」「その隣のおじゃま」「消えた組の上に乗っていて浮いた(settle_cells が
                # 落とした)ぷよ」のどれかでなければならない
                def explained(r: int, c: int) -> bool:
                    if (r, c) in groups or board[r][c] == GARBAGE:
                        return True
                    return any((r2, c) in groups for r2 in range(r + 1, ROWS))
                if not all(explained(r, c) for r, c in missing):
                    continue
                if not any((r, c) in groups for r, c in missing):
                    continue
                # A が発火直前の盤面
                self.chain_active = True
                self.chain_started_t = snap.t
                self.chain_steps = 0
                self.chain_dropped = 0
                self.chain_step_drops = []
                self._clear_chain_seen()
                self._last_chain_step_t = -1.0
                self.chain_bonus = self.all_clear
                self.all_clear = False
                # 読めないマス(13段目・出現位置)のぷよを補う
                self.chain_before = self._correct_by_taught(
                    self._correct_by_placement(self._restore_invisible(self._with_expected_hidden(board))), settled)
                self.chain_expected = simulate_chain(self.chain_before)
                if self.chain_expected.steps == 0:
                    with_mate = self._with_mate_at_spawn(board, settled)
                    if with_mate is not None:
                        self.chain_before, self.chain_expected = with_mate, simulate_chain(with_mate)
                self.chain_before_source = "flash_frame"
                self.chain_observed = None
                self._chain_last_change_t = snap.t
                self._trigger_candidate = None
                self._settled_count = n  # 段の減少はこの盤面を基準に数える
                self._raised_baseline_poppable = None
                if not self.settling:
                    self.settling = True
                    self.settling_since = snap.t
                    self._await_spawn_after_chain = True
                self._expected = None
                self._observed = None
                self._observed_candidate = None
                self._observed_since = snap.t
                self._loss_candidate = None
                history.clear()
                note = "(全消しボーナス付き)" if self.chain_bonus else ""
                exp = self.chain_expected
                events.append(TrackerEvent("chain_start", snap.t, f"{note}(点滅から発火直前盤面を復元: {n}個→{count}個、再現 {exp.steps}連鎖 {exp.score:,}点)"))
                detected = True
                break
        # 発火直前の候補(A)には、白い目の無いマス(演出)を入れない。本物のぷよは点滅の見えるフレームで
        # 目がある。相手の攻撃の紫の円形の演出が盤面上部で紫ぷよに読まれ、本物の紫とつながって4連結に見え、
        # 演出が消えた次のフレームで「4個消えた」と誤検出した
        board = settled
        if any(settled[r][c] != EMPTY for r, c in snap.eyeless_cells):
            board = [row[:] for row in settled]
            for r, c in snap.eyeless_cells:
                board[r][c] = EMPTY
            board = settle_cells(board)
        board = self._with_placed_spawn_cells(snap, board)  # 出現位置に置いた引き金も発火直前の候補に入れる
        history.append((snap.t, [row[:] for row in board], count_puyos(board)))
        if len(history) > FLASH_HISTORY_FRAMES:
            del history[0]
        return detected

    def _correct_by_placement(self, board: list[list[str]]) -> list[list[str]]:
        """点滅の直前の盤面(13段目を補ったもの)に読み落とし・読み足しがあれば、確定盤面に確定した手を置いた盤面に直す。

        2026-12-19 の実機: 置いた直後の演出で2〜3個が読めず、8連鎖 23,280点を5連鎖 4,840点、3連鎖 1,180点を1連鎖 40点と
        再現した(確定盤面+置いた手の再現は、どちらもゲームの点数と一致した)。
        手を違う場所に置いた時は、足りない列と余る列の両方ができるので直さない。"""
        hint = self._placement_hint
        if self.settling or hint is None or hint is self._noted_hint or hint[0] != self.current_pair:
            return board
        placed = [row[:] for row in self.settled]
        for (r, c), color in hint[1].items():
            if placed[r][c] != EMPTY:
                return board
            placed[r][c] = color
        if settle_cells(placed) != placed or not poppable_cells(placed):
            return board

        def subsequence(short: list[str], long: list[str]) -> bool:
            rest = iter(long)
            return all(x in rest for x in short)

        lost = extra = short = 0
        cut_only = True  # 欠けた列がどれも、下から続いた所で途切れているか
        for c in range(COLS):
            seen = [board[r][c] for r in range(ROWS - 1, 0, -1) if board[r][c] != EMPTY]
            want = [placed[r][c] for r in range(ROWS - 1, 0, -1) if placed[r][c] != EMPTY]
            if not (subsequence(seen, want) or subsequence(want, seen)):
                return board
            lost += max(0, len(want) - len(seen))
            extra += max(0, len(seen) - len(want))
            if len(seen) < len(want):
                short += 1
                cut_only = cut_only and want[:len(seen)] == seen
        # 読めないマスが1つあると、その上のぷよも「浮いている」として全部外れる(settle_cells)ので、途切れた列は1マスと数える
        misread = short if cut_only and not extra else lost + extra
        if (lost and extra) or misread > FLASH_MAX_MISREAD:
            return board
        return placed

    def _with_mate_at_spawn(self, board: list[list[str]], settled: list[list[str]]) -> list[list[str]] | None:
        """消えるのを見たのに何も消えない盤面しか作れない時の、発火直前の盤面。13段目の1個だけを教わった手の相方が、
        読めない出現位置(3列目12段目)に入ったとして、消えたマスを説明できればそれを返す。
        2027-01-01: 青・青の片方が出現位置に入って6個消えたのに、0連鎖と再現し、1連鎖 180点を約0.7秒出せなかった。"""
        hint = self._placement_hint
        if self.settling or hint is None or hint is self._noted_hint or hint[0] != self.current_pair or len(hint[1]) != 1:
            return None
        ((r, c), color), = hint[1].items()
        row, col = SPAWN_CELLS[1]
        out = [line[:] for line in self.settled]
        if r != 0 or out[r][c] != EMPTY or out[row][col] != EMPTY:
            return None
        out[r][c] = color
        out[row][col] = hint[0][1] if color == hint[0][0] else hint[0][0]
        if settle_cells(out) != out or simulate_chain(out).steps == 0:
            return None
        groups = poppable_cells(out)
        for r in range(1, ROWS):
            for c in range(COLS):
                if board[r][c] in GAME_COLORS and settled[r][c] == EMPTY and not any((r2, c) in groups for r2 in range(r, ROWS)):
                    return None
        return out

    def _without_effects(self, board: list[list[str]], settled: list[list[str]], taught: list[list[str]]) -> list[list[str]]:
        """点滅の直前の盤面から、教わった盤面に無く、点滅の後(settled)にも無い物のうち、演出と分かる物を除いた写し。
        - おじゃま: 消える組の隣でなければ、消えるはずがない
        - 今の組ぷよの色: 教わった所に2個とも見えていれば、同じ列の余りは落ちてくる途中の残像
        2027-01-01: 落ちる途中の赤を1個多く数え、1連鎖 100点を 180点と知らせた。"""
        hint = self._placement_hint
        hand = hint[1] if hint is not None and hint[0] == self.current_pair else {}
        landed = len(hand) == 2 and all(board[r][c] == color for (r, c), color in hand.items())
        groups = poppable_cells(taught)
        out = [row[:] for row in board]
        for r in range(1, ROWS):
            for c in range(COLS):
                if board[r][c] == EMPTY or taught[r][c] != EMPTY or settled[r][c] != EMPTY:
                    continue
                if board[r][c] == GARBAGE:
                    effect = not any(near in groups for near in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)))
                else:
                    effect = landed and any(c == c2 and board[r][c] == color for (_r2, c2), color in hand.items())
                if effect:
                    out[r][c] = EMPTY
        return out

    def _correct_by_taught(self, board: list[list[str]], settled: list[list[str]]) -> list[list[str]]:
        """点滅の直前の盤面を、教わった手で作った盤面(taught_board)に直す。教わっていなければ、そのまま返す。
        見えたぷよの所に、作った盤面でも必ずぷよがあり、違う列が FLASH_MAX_MISREAD までの時だけ直す(おじゃまが降った後や、
        教わった所と違う所に置いた時は、余るマスができるので直さない)。
        2026-12-31: 演出で2個欠けた盤面から、4連鎖 3,080点を 10連鎖 44,720点と再現した。"""
        taught = self.taught_board
        if taught is not None and poppable_cells(taught):
            seen = self._without_effects(board, settled, taught)
            if all(taught[r][c] != EMPTY for r in range(1, ROWS) for c in range(COLS) if seen[r][c] != EMPTY):
                if sum(any(taught[r][c] != seen[r][c] for r in range(1, ROWS)) for c in range(COLS)) <= FLASH_MAX_MISREAD:
                    return [row[:] for row in taught]
        missing = [c for c, color in self.taught_hidden.items() if board[0][c] not in (color, GARBAGE) and board[1][c] != EMPTY]
        if missing:
            board = [row[:] for row in board]
            for c in missing:
                board[0][c] = self.taught_hidden[c]
        return board

    def _note_placement(self) -> None:
        """操作中の組ぷよが置かれた(出現を見た): 確定した手の置き場所に13段目があれば、取り込みまで覚える。"""
        hint = self._placement_hint
        if hint is None or hint is self._noted_hint or hint[0] != self.current_pair:
            return
        self._noted_hint = hint
        self._pending_hidden += self._hidden_of_hint(hint[1])

    @staticmethod
    def _hidden_of_hint(cells: dict[tuple[int, int], str]) -> list[tuple[int, str, tuple[int, int, str] | None]]:
        out = []
        for (r, c), color in cells.items():
            if r == 0:
                mate = next(((r2, c2, x) for (r2, c2), x in cells.items() if (r2, c2) != (r, c) and r2 > 0), None)
                out.append((c, color, mate))
        return out

    def _with_pending_hidden(self, board: list[list[str]], current: bool = False) -> list[list[str]]:
        """まだ取り込んでいない13段目のぷよを重ねた写し。相方が置いたとおりに見え、その列の12段目が埋まっている時だけ重ねる
        (13段目が既に埋まっていれば、その上に置いたぷよは消えるので重ねない)。current なら操作中の組ぷよの手も使う。"""
        pending = list(self._pending_hidden)
        hint = self._placement_hint
        if current and hint is not None and hint is not self._noted_hint and hint[0] == self.current_pair:
            pending += self._hidden_of_hint(hint[1])
        out = board
        for c, color, mate in pending:
            if out[0][c] != EMPTY or out[1][c] == EMPTY or (mate is not None and out[mate[0]][mate[1]] != mate[2]):
                continue
            if out is board:
                out = [row[:] for row in board]
            out[0][c] = color
        return out

    def _with_placed_spawn_cells(self, snap: Snapshot, board: list[list[str]]) -> list[list[str]]:
        """出現位置(3列目12段目)へ置くと確定した手なら、そのマスのぷよを盤面に入れる。

        確定盤面の候補では出現位置を常に空として扱う(出現した組ぷよが座っているので。clear_spawn_cells)が、最上段で発火する手は
        引き金を出現位置に置く(連鎖で消えれば窒息にならない)。空として扱うと引き金が見えず、発火直前の盤面を再現できなかった
        置いた手の組ぷよが操作中の組ぷよと同じ・画面のそのマスが同じ色・下のマスが埋まっている時だけ入れる。"""
        hint = self._placement_hint
        if hint is None or hint[0] != self.current_pair:
            return board
        out = board
        for (r, c), color in hint[1].items():
            if (r, c) not in SPAWN_CELLS or r == 0 or board[r][c] != EMPTY or snap.cells[r][c] != color:
                continue
            if r + 1 < ROWS and board[r + 1][c] == EMPTY:
                continue
            if out is board:
                out = [row[:] for row in board]
            out[r][c] = color
        return out

    def _remember_trigger(self, snap: Snapshot, observed: list[list[str]]) -> None:
        """設置直後の「確定盤面に操作中の組ぷよの色2個だけが加わり、4連結がある」観測を、
        引き金込みの盤面候補として覚える(chain_start 時に chain_before に使う)。"""
        if self.chain_active or self.current_pair is None:
            return
        observed = self._restore_invisible(self._with_placed_spawn_cells(snap, observed))  # 確定盤面には記憶の13段目が入っているので、観測にも補って比べる
        added = []
        for r in range(ROWS):
            for c in range(COLS):
                before, after = self.settled[r][c], observed[r][c]
                if before == after:
                    continue
                if before != EMPTY or after not in GAME_COLORS:
                    return  # 既存セルが変わっている(消去・落下中)
                added.append(after)
        pair = self._last_placed_pair if self.settling else self.current_pair
        if pair is not None and sorted(added) == sorted(pair) and has_poppable_group(observed):
            self._trigger_candidate = ([row[:] for row in observed], snap.t)

    def _clear_chain_seen(self) -> None:
        self.chain_seen = []
        self._chain_seen_prev = None
        self._refined_with = (0, 0)
        self._chain_first = None
        self._chain_total = None

    def note_chain_total(self, total: int, t: float) -> None:
        """点数表示で連鎖の点数が増えた。total は連鎖の始まりからここまでの点数。"""
        if self.chain_active:
            self._chain_total = (total, t)

    def _score_not_reached(self, t: float) -> bool:
        """ゲームの点数が再現の点数にまだ届いていない(連鎖が続いている)か。点数を読めない連鎖・次の組ぷよが出た後は False。"""
        if self._chain_total is None or self.chain_expected is None or not self.chain_active or self._spawned_in_chain:
            return False
        total, read_t = self._chain_total
        return total < self.chain_expected.score and t - max(read_t, self._chain_last_change_t) < CHAIN_SCORE_WAIT_SECONDS

    def _note_chain_board(self, observed: list[list[str]]) -> None:
        """連鎖中に見えた盤面を覚える。落ちている途中・消えかけの1フレームだけの読みは入れない。"""
        if self._chain_seen_prev == observed and not has_unknown(observed):
            if observed in self.chain_seen:
                self.chain_seen.remove(observed)  # 新しい順を保つ
                self.chain_seen.append(observed)
            else:
                self.chain_seen.append([row[:] for row in observed])
        self._chain_seen_prev = observed

    def refine_chain(self, totals: list[int]) -> bool:
        """連鎖中に見えた盤面とゲームの段ごとの点数の合計(totals。読めなければ空)から、再現が外れていれば連鎖全体を逆算し直す。
        答えが1つに決まって再現を置き換えたら True。"""
        key = (len(self.chain_seen), len(totals))
        if not self.chain_active or key == self._refined_with:
            return False
        self._refined_with = key
        if self.chain_expected is not None and self.chain_before is not None:
            found = infer_chain(self.chain_before, self.chain_seen, totals)
            if found is not None:
                if self._chain_first is None:
                    self._chain_first = (self.chain_expected, self.chain_before)
                self.chain_expected, self.chain_before = found
                return True
            if totals_fit(self.chain_expected.step_totals, totals):
                return False
            # 読み違えた盤面で置き換えてしまい、点数と合わなくなった。最初の再現が合うなら戻す
            if self._chain_first is not None and totals_fit(self._chain_first[0].step_totals, totals):
                self.chain_expected, self.chain_before = self._chain_first
                self._chain_first = None
                return True
        resumed = resume_chain(self.chain_seen, totals)
        if resumed is None:
            return False
        self.chain_expected = resumed
        return True

    def set_placement_hint(self, pair: Pair | None, cells: dict[tuple[int, int], str] | None) -> None:
        """確定した手の置き場所(組ぷよと、2マスの (行, 列) → 色)。13段目のように画面で読めないマスに着地したぷよを
        補う時に、候補が1つに絞れなければこれを使う。"""
        self._placement_hint = (pair, dict(cells)) if pair is not None and cells else None

    def set_expected(self, cells: list[list[str]] | None) -> None:
        """次の spawn 後にこの盤面が観測されたら即取り込む(先読み用)。"""
        self._expected = cells

    def update(self, snap: Snapshot) -> list[TrackerEvent]:
        events: list[TrackerEvent] = []
        # 演出(カットイン)が盤面を覆っている間はネクスト枠も覆われている。偽の色が組ぷよとして
        # 登録され、次の試合の序盤で5色目エラーになったので、ネクストも更新しない
        if not is_covered(clear_spawn_cells(snap.cells), snap.eyeless_cells):
            self._update_next(snap, events)
        else:
            self._covered_skips += 1
        self._update_board(snap, events)
        self._update_pending(snap, events)
        if self.current_pair is not None:
            self.pair_by_turn[self.turn] = self.current_pair
        return events

    def pair_history(self) -> list | None:
        """試合の最初からこれまでに置いた組ぷよ(手番 0〜turn-1、画面の色)。途中の手番が抜けていれば None
        (配ぷよ読みは途中が欠けると照合できないので送らない)。"""
        hist = [self.pair_by_turn.get(t) for t in range(self.turn)]
        return None if any(p is None for p in hist) else hist

    # ---- ネクスト → 手番の切り替わり ----

    def _too_early_in_chain(self, t: float) -> bool:
        """再現した連鎖が、まだ終わっているはずのない時刻か。"""
        exp = self.chain_expected
        if not self.chain_active or exp is None:
            return False
        # 点滅を見逃した連鎖は、1段目が終わる頃に気づく
        steps = exp.steps - (self.chain_before_source != "flash_frame")
        return t - self.chain_started_t < CHAIN_STEP_MIN_SECONDS * steps

    def _is_clean_swap(self, snap: Snapshot) -> bool:
        """ネクスト枠の入れ替わりとして筋の通った読み(新しいネクスト = 以前のネクネク)か。そうなら1回の読みで受け入れる。

        入れ替わりを2回の読みの一致(約35ms×2)で
        受け入れていたので、手番の始まりが組ぷよの出現から遅れていた。読み違いのちらつきなら以前のネクネクと一致しない
        ことが多い(一致しない読みは従来どおり2回の一致・NEXT_RESYNC_FRAMES で受け入れる)。開始前(手番0)は枠が数秒ごとに
        入れ替わることがあるので使わない。
        読みのネクストとネクネクが同じ組ぷよの時も使わない。"""
        return (
            NEXT_EARLY_SWAP and self.turn >= 1 and self.next1 is not None and self.next2 is not None
            and snap.next1 == self.next2 and snap.next1 != self.next1 and snap.next2 != snap.next1
        )

    def _update_next(self, snap: Snapshot, events: list[TrackerEvent]) -> None:
        if not (pair_known(snap.next1) and pair_known(snap.next2)):
            if self._next_unknown_since is None:
                self._next_unknown_since = snap.t
            return
        unknown_for = 0.0 if self._next_unknown_since is None else snap.t - self._next_unknown_since
        self._next_unknown_since = None
        # 「ネクスト不明N秒」は spawn の注記だと安定待ちの間に 0 に戻ってしまうので、解消した時点で出す
        if unknown_for >= 0.5:
            events.append(TrackerEvent("next_recovered", snap.t, f"unknown_for={unknown_for:.3f}s"))
        if self.next2 is None and self.next1 is not None:
            # 代替検出で手番を進めた後: ネクネクが読めるようになったので補う
            if snap.next1 == self.next1:
                self.next2 = snap.next2
                self._next_candidate = (snap.next1, snap.next2, NEXT_STABLE_FRAMES)
            return
        cand = self._next_candidate
        if cand is not None and cand[0] == snap.next1 and cand[1] == snap.next2:
            self._next_candidate = (cand[0], cand[1], cand[2] + 1)
        else:
            self._next_candidate = (snap.next1, snap.next2, 1)
            self._next_candidate_t = snap.t
        if self._next_candidate[2] < NEXT_STABLE_FRAMES and not self._is_clean_swap(snap):
            return
        n1, n2, _ = self._next_candidate
        if self.next1 is None:
            self.next1, self.next2 = n1, n2
        elif n1 != self.next1 and self.turn == 0 and count_puyos(settle_cells(snap.cells)) == 0:
            # 開始前〜第1手の設置前(何も置かれていない)の枠の入れ替わり: spawn にしない。
            # 操作中の組ぷよが未知なら旧 next1 が出現するはずの第1手なので覚えておき、落ちてきた2個と照合する
            self._next_mismatch_frames = 0
            self._prestart_swap_t = snap.t
            self._prestart_swap_seen_t = self._next_candidate_t
            if (
                self.current_pair is not None and self._initial_spawn_t is not None
                and self._next_candidate_t - self._initial_spawn_t >= FAKE_INITIAL_GAP_SECONDS
            ):
                # 初手を検出してから、ずっと後に開始の入れ替わりが来た: 開始前の画面(暗い盤面の背景の絵など)を初手と読んでいた
                events.append(TrackerEvent("initial_reset", snap.t, f"{self.current_pair} を初手とした検出({self._initial_spawn_t:.2f}s)を取り消します"
                                           f"(開始の枠の入れ替わりがその{self._next_candidate_t - self._initial_spawn_t:.1f}秒後)"))
                self.current_pair = None
                self._initial_pair_pending = False
                self._initial_candidate = None
                self._initial_spawn_t = None
            if self.current_pair is None:
                self._prestart_first = self.next1
                self._prestart_shifted = n1 == self.next2
            self.next1, self.next2 = n1, n2
            events.append(TrackerEvent("next_prestart", snap.t, f"first={self._prestart_first} next={n1} nextnext={n2} (開始前の枠の入れ替わり)"))
        elif n1 != self.next1:
            # ネクスト枠が入れ替わった = 組ぷよを設置し、新しい組ぷよが出た。
            # 本物の入れ替わりでは「新しいネクスト = 以前のネクネク」になるはず。
            # そうでなければ認識のちらつき(実機で spawn が3連発した)の可能性が高いので、
            # しばらく続いた場合だけ受け入れる
            if self._too_early_in_chain(snap.t) and snap.t - (self._next_candidate_t or snap.t) < SAME_PAIR_IN_CHAIN_SECONDS:
                return  # 連鎖の光が枠に重なった読み違いかもしれないので、続くのを待つ
            if n1 != self.next2:
                self._next_mismatch_frames += 1
                if self._next_mismatch_frames < NEXT_RESYNC_FRAMES:
                    return
            self._next_mismatch_frames = 0
            # 操作中の組ぷよは以前のネクスト
            self._note_placement()
            self._last_placed_pair = self.current_pair
            self.current_pair = self.next1
            self.next1, self.next2 = n1, n2
            self.turn += 1
            self._placed_by_board = False
            self._initial_pair_pending = False
            self._begin_settling(snap.t)
            unknown_note = f" (ネクスト不明{unknown_for:.1f}s)" if unknown_for >= 0.5 else ""
            covered_note = f" (演出で未読{self._covered_skips}フレーム)" if self._covered_skips >= 10 else ""
            self._covered_skips = 0
            events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={self.current_pair} next={self.next1} nextnext={self.next2}{unknown_note}{covered_note}"))
        elif n2 != self.next2 and self.next1 == self.next2:
            if self.turn == 0 and self.current_pair is None and count_puyos(settle_cells(snap.cells)) == 0:
                # 開始前〜開始: 第1手と第2手が同じ組ぷよ(AA-AA など)だと、開始の入れ替わりでネクスト枠の表示が変わらず
                # ネクネクだけが変わる。手番を進めず開始前の入れ替わりとして扱う
                self._next_mismatch_frames = 0
                self._prestart_swap_t = snap.t
                self._prestart_swap_seen_t = self._next_candidate_t
                self._prestart_first = self.next1
                self._prestart_shifted = True  # ネクストとネクネクが同じ組なので、表示が変わらなくても1つずれている
                self.next2 = n2
                events.append(TrackerEvent("next_prestart", snap.t, f"first={self._prestart_first} next={self.next1} nextnext={n2} (開始前の枠の入れ替わり、同じ組ぷよ)"))
                return
            if self._placed_by_board and not self._current_pair_placed(snap):
                # 盤面から設置を検出して既に手番を進めており、操作中の組ぷよはまだ置かれていない:
                # 枠の表示が追いついただけなので二重に数えない(置かれていれば本物の次の spawn)
                self.next2 = n2
                self._placed_by_board = False
                events.append(TrackerEvent("next_sync", snap.t, f"nextnext={n2} (盤面検出済みの手番にネクスト枠が追いついた)"))
                return
            # ネクストとネクネクが同じ組ぷよ(例: 黄黄・黄黄)だと、設置してもネクスト枠の
            # 表示が変わらず spawn を見落とす(実機で「同じ色が2手連続」の時に提案がズレた)。
            # この場合はネクネクの変化で spawn を検出する(new next1 = 旧 next2 = 旧 next1 なので整合)
            exp = self.chain_expected
            if (
                self.chain_active and exp is not None and self.chain_steps < exp.steps
                and snap.t - (self._next_candidate_t or snap.t) < SAME_PAIR_IN_CHAIN_SECONDS
            ):
                return  # 再現した連鎖の途中: 読み違いかもしれないので、続くのを待つ
            self._next_mismatch_frames = 0
            self._note_placement()
            self._last_placed_pair = self.current_pair
            self.current_pair = self.next1
            self.next2 = n2
            self.turn += 1
            self._initial_pair_pending = False
            self._begin_settling(snap.t)
            covered_note = f" (演出で未読{self._covered_skips}フレーム)" if self._covered_skips >= 10 else ""
            self._covered_skips = 0
            events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={self.current_pair} next={self.next1} nextnext={self.next2} (same-pair){covered_note}"))
        else:
            self._next_mismatch_frames = 0
            # 連鎖中に「次の次」だけが変わることはない(光が重なった読み違い)
            if n2 != self.next2 and (not self.chain_active or self.next2 is None):
                self.next2 = n2

    def _current_pair_placed(self, snap: Snapshot) -> bool:
        """観測盤面が「確定盤面+操作中の組ぷよの2個」になっている(=操作中の組ぷよが置かれた)か。"""
        if self.current_pair is None:
            return False
        settled = settle_cells(drop_top_eyeless(clear_spawn_cells(snap.cells), snap.eyeless_cells))
        added = [settled[r][c] for r in range(ROWS) for c in range(COLS) if settled[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY]
        removed = any(self.settled[r][c] != EMPTY and settled[r][c] == EMPTY for r in range(1, ROWS) for c in range(COLS))
        return len(added) == 2 and sorted(added) == sorted(self.current_pair) and not removed

    def _diag_spawn_wait(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent], watching: bool) -> None:
        """診断: 操作中の組ぷよが着地したのに次の spawn を検出できない状態が続いたら、ネクスト枠の読み取りと
        代替検出(_detect_placement_without_next)の各条件を spawn_wait として記録する(手番の判定は変えない)。"""
        if self.chain_active or count_puyos(settled) < count_puyos(self.settled) + 2:
            self._spawn_wait_since = None
            return
        if self._spawn_wait_since is None:
            self._spawn_wait_since = snap.t
            self._spawn_wait_frames = 0
            self._spawn_wait_logged = 0
        self._spawn_wait_frames += 1
        waited = snap.t - self._spawn_wait_since
        if waited < SPAWN_WAIT_DIAG_SECONDS or self._spawn_wait_logged >= SPAWN_WAIT_DIAG_MAX:
            return
        if self._spawn_wait_frames % SPAWN_WAIT_DIAG_EVERY != 0:
            return
        self._spawn_wait_logged += 1
        added = sorted(settled[r][c] for r in range(ROWS) for c in range(COLS) if settled[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY)
        removed = any(self.settled[r][c] != EMPTY and settled[r][c] == EMPTY for r in range(1, ROWS) for c in range(COLS))
        floating = sorted(f[2] for f in floating_puyos(snap.cells, settled) if f[2] in GAME_COLORS)
        cand = self._next_candidate
        placed = None if self._placed_candidate is None else round(snap.t - self._placed_candidate[1], 2)
        covered = is_covered(clear_spawn_cells(snap.cells), snap.eyeless_cells)
        events.append(TrackerEvent(
            "spawn_wait", snap.t,
            f"#{self._spawn_wait_logged} 着地から{waited:.2f}s 枠の読み={snap.next1},{snap.next2} 覚えている現在={self.current_pair} "
            f"次={self.next1} 次々={self.next2} 枠の候補={cand} 枠不明から={self._next_unknown_since} 演出で覆い={covered} "
            f"| 代替検出: 増えた={added}(現在の2色={sorted(self.current_pair) if self.current_pair else None}) 消えた={removed} "
            f"浮いている={floating} 候補の経過={placed} 連鎖監視={watching} 連鎖後の待ち={self._await_spawn_after_chain} "
            f"盤面検出済み={self._placed_by_board}"
        ))

    def _detect_placement_without_next(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent]) -> None:
        """ネクスト枠の変化に頼らない設置検出。操作中に、確定盤面より「操作中の組ぷよの色2個」だけ増えた
        観測が PLACEMENT_FALLBACK_SECONDS 続いたら設置とみなし、ネクスト変化と同じように手番を進める。

        - ネクストが読めない間(演出で枠が隠れる)は従来どおり盤面だけで判定する。
        - ネクストが読めていても枠が変わらない場合がある。この場合は「新しい組ぷよ(next1 の2色)が浮いて見える」
          ことを出現の証拠として要求し、接地中でまだ固定されていない2個を設置と誤認しないようにする。
        通常の検出(枠の変化、2フレーム)の方が速いので、枠が変われば通常の検出が先に手番を進める。"""
        if self.current_pair is None or self.next1 is None:
            self._placed_candidate = None
            return
        if self._garbage_still_falling(snap, settled):
            # ゲームはおじゃまを降らせ終わってから次の組ぷよを出すので、降っている間は盤面から出現を判定しない。
            # 降ってくる半透明の灰色のブロックが出現位置の「×」に重なると赤ぷよに見え、出現の証拠として数えて、
            # 組ぷよが出る約1秒前に手番を進めた(2026-12-06。送ったキーが効かず、組ぷよは約6秒かけて自然落下した)
            self._placed_candidate = None
            self._same_pair_wait = None
            self._same_pair_prev_placed = None
            return
        added = [settled[r][c] for r in range(ROWS) for c in range(COLS) if settled[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY]
        removed = any(self.settled[r][c] != EMPTY and settled[r][c] == EMPTY for r in range(1, ROWS) for c in range(COLS))
        placed_now = len(added) == 2 and sorted(added) == sorted(self.current_pair) and not removed
        next_known = self._next_unknown_since is None
        if next_known and self.next1 != self.next2:
            # 枠が読めていて2つが違う組ぷよなら、出現すれば1つ目の枠に2つ目の組ぷよが入るので表示が必ず変わる。表示が変わらないのは
            # まだ出現していないということなので、盤面からは判定しない
            self._placed_candidate = None
            self._same_pair_wait = None
            self._same_pair_prev_placed = None
            return
        if next_known:
            # 枠が読めているのに変わらない(同一ツモが3組以上続く): 置いた組ぷよが確定盤面に入った状態を一度見たら、
            # そこから時間を測り、次の組ぷよ(next1 の色)が浮いて見えるフレームが SAME_PAIR_EVIDENCE_FRAMES 回あれば設置とみなす。
            # 雑音のフレーム(相手の攻撃の演出が紫に見える、関係ない色が混ざる、落下中の組ぷよが積みに触れて「増えた」が4個に
            # 見える)では計測をやり直さない
            self._placed_candidate = None
            if removed:
                self._same_pair_wait = None
                return
            # 起点は「置いた組ぷよが入った盤面」が2フレーム続けて見えた時(1フレームだけの雑音では始めない)。
            # 証拠は「上から SAME_PAIR_SPAWN_ROWS 段以内に浮いている next1 の色」だけ数える(新しい組ぷよは上に出る。
            # 同一ツモでは今落ちている組ぷよも同じ色なので、盤面の中ほどを落ちているぷよを証拠にすると手番を二重に進める)
            st = self._same_pair_wait
            prev_placed = self._same_pair_prev_placed
            self._same_pair_prev_placed = settled if placed_now else None
            if placed_now and prev_placed == settled and (st is None or st[0] != settled):
                st = (settled, snap.t, 0)
            if st is None:
                return
            # 出現位置(3列目の12段目)に、置いた組ぷよが入った盤面には無いネクストの色が見えるのも証拠にする。出現の演出で出現位置が赤に見えるのも証拠にする。
            # 上の方に演出(相手の攻撃の光)が重なった画面が来たら、それまでの証拠を数え直す。光が時々ネクストの色に読めたのを
            # 足し合わせ、組ぷよが出る約0.2秒前に手番を進めた(2026-12-06)。演出の無い雑音のフレームでは数え直さない
            if effect_over_spawn_area(snap.cells):
                st = (st[0], st[1], 0)
            elif new_pair_seen(snap.cells, settled, st[0], self.next1, snap.eyeless_cells):
                st = (st[0], st[1], st[2] + 1)
            self._same_pair_wait = st
            if snap.t - st[1] < SAME_PAIR_FALLBACK_SECONDS or st[2] < SAME_PAIR_EVIDENCE_FRAMES:
                return
            self._same_pair_wait = None
        else:
            if not placed_now:
                self._placed_candidate = None
                return
            cand = self._placed_candidate
            if cand is None or cand[0] != settled:
                self._placed_candidate = (settled, snap.t)
                return
            if snap.t - cand[1] < PLACEMENT_FALLBACK_SECONDS:
                return
        self._advance_by_board(snap, events, next_known, "盤面から設置を検出")

    def _garbage_still_falling(self, snap: Snapshot, settled: list[list[str]]) -> bool:
        """自分への予告が減って(おじゃまが降り始めて)から INCOMING_GARBAGE_SECONDS 以内で、まだ降り終わっていないか。
        降り終わった = 盤面のおじゃまが確定盤面より増え、浮いているおじゃまが無い(見えているおじゃまがすべて積みに乗っている)。"""
        if self._incoming_garbage <= 0 or snap.t - self._incoming_garbage_t > INCOMING_GARBAGE_SECONDS:
            return False
        before = sum(1 for r in range(1, ROWS) for c in range(COLS) if self.settled[r][c] == GARBAGE)
        landed = sum(1 for r in range(1, ROWS) for c in range(COLS) if settled[r][c] == GARBAGE)
        seen = sum(1 for r in range(1, ROWS) for c in range(COLS) if snap.cells[r][c] == GARBAGE)
        return not (landed > before and seen == landed)

    def _detect_same_pair_spawn_after_chain(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent]) -> None:
        """連鎖の後の出現待ちで、ネクストとネクネクが同じ組ぷよ(出現してもネクスト枠の表示が変わらない)なら、新しい組ぷよが
        見えたことで出現とみなす。
        証拠は「上から SAME_PAIR_SPAWN_ROWS 段以内に浮いているネクストの色」か「出現位置(3列目の12段目)に、確定盤面には無い
        ネクストの色」(3列目が11段なら組ぷよは出現位置で積みに乗り、浮いて見えない)。SAME_PAIR_EVIDENCE_FRAMES 回で進める。"""
        if (
            self.chain_active
            or self.current_pair is None
            or self.next1 is None
            or self._next_unknown_since is not None
            or self.next1 != self.next2
        ):
            self._after_chain_evidence = 0
            return
        # ここは元から続けて見えた時だけ数える(演出が重なった画面は new_pair_seen が証拠にしない)
        seen = new_pair_seen(snap.cells, settled, self.settled, self.next1, snap.eyeless_cells)
        self._after_chain_evidence = self._after_chain_evidence + 1 if seen else 0
        if self._after_chain_evidence < SAME_PAIR_EVIDENCE_FRAMES:
            return
        self._after_chain_evidence = 0
        self._advance_by_board(snap, events, True, "連鎖の後、同じ組ぷよが続き枠が変わらないので新しい組ぷよが見えたことで検出")

    def _advance_by_board(self, snap: Snapshot, events: list[TrackerEvent], next_known: bool, source: str) -> None:
        """ネクスト枠の変化を使わずに手番を進める(盤面から設置・出現を検出した時)"""
        self._placed_candidate = None
        self._initial_pair_pending = False
        self._note_placement()
        self._last_placed_pair = self.current_pair
        self.current_pair = self.next1
        if next_known:
            # 枠はまだ旧表示のまま: ネクネクは「旧 next2」、その先は枠の2つ目が旧 next2 と同じ表示なら
            # (同一ツモの連続)その値、違えば不明
            old_next2 = self.next2
            self.next1 = old_next2
            self.next2 = snap.next2 if (old_next2 is not None and snap.next1 == old_next2 and pair_known(snap.next2)) else None
            self._placed_by_board = True
            why = f"ネクスト枠は {snap.next1},{snap.next2} のまま"
        else:
            self.next1, self.next2 = self.next2, None
            why = f"ネクスト不明{snap.t - self._next_unknown_since:.1f}s"
        self.turn += 1
        self._begin_settling(snap.t)
        covered_note = f" 演出で未読{self._covered_skips}フレーム" if self._covered_skips >= 10 else ""
        self._covered_skips = 0
        events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={self.current_pair} next={self.next1} nextnext={self.next2} ({source}: {why}{covered_note})"))

    def catch_up(self, snap: Snapshot, turn: int, pair: Pair) -> list[TrackerEvent]:
        """置いた手を教わっている時: 見落としていた出現を補い、turn 手番まで進める。pair は今の組ぷよ。枠の表示はもう turn 手番の物とする。
        同じ組ぷよが3回続くと枠が変わらず、出現を見落とす(2026-12-31: 以後の手番が1つずれ、教わった手を全部使えなくなった)。"""
        self._placed_candidate = None
        self._initial_pair_pending = False
        self._note_placement()
        self._last_placed_pair = self.current_pair
        self.current_pair, self.next1, self.next2 = pair, snap.next1, snap.next2
        self._next_candidate = (snap.next1, snap.next2, NEXT_STABLE_FRAMES)
        self._next_mismatch_frames = 0
        self._placed_by_board = False
        before, self.turn = self.turn, turn
        self.pair_by_turn[turn] = pair
        self._begin_settling(snap.t)
        return [TrackerEvent("spawn", snap.t, f"turn={turn} current={pair} next={self.next1} nextnext={self.next2} (教わった手で、手番{before} から直した)")]

    def _begin_settling(self, t: float) -> None:
        self.settling = True
        self.settling_since = t
        self._spawn_wait_since = None
        self._same_pair_wait = None
        self._same_pair_prev_placed = None
        self._await_spawn_after_chain = False
        self._loss_candidate = None
        if self.chain_active:
            # spawn 無しで検出した連鎖の途中(または終了直前)に spawn が来た: 連鎖の状態(chain_before・
            # chain_bonus・消えた個数)を消さない。all_clear・chain_end は _take_in で一度だけ確定する
            # 出現は連鎖が終わった証拠なので、盤面が落ち着いていれば連鎖の終わりの取り込みで見込みの待ちをしない(_spawned_in_chain)
            self._spawned_in_chain = True
            self._spawned_in_chain_t = t
            return
        self._trigger_candidate = None
        # 連鎖で盤面が空になった直後に次の spawn が来ると chain_end の前に連鎖状態が消える。
        # その場合も全消しボーナスは記録する
        if self.chain_active and self._settled_count == 0:
            self.all_clear = True
        self.chain_active = False
        self.chain_bonus = False
        self.chain_steps = 0
        self.chain_expected = None
        self._last_chain_step_t = -1.0
        # 取り込み待ちは「spawn 後に観測された盤面」から数える
        self._observed = None
        self._observed_candidate = None
        self._observed_since = t

    # ---- 盤面 ----

    def _update_board(self, snap: Snapshot, events: list[TrackerEvent]) -> None:
        # 再現した連鎖の段数まで消えたのを見た後に次の組ぷよが出た: 連鎖は終わっているので、盤面が落ち着くのを待たずに
        # 再現した連鎖後の盤面で取り込む。
        # 段が消えたのと同時の出現(SPAWN_AFTER_STEP_MIN_SECONDS 未満。段の途中・ネクスト枠の読み違いのことがある)と、
        # 再現が全消しの時(偽の全消しを避けるため、空の盤面を見て確定する)は従来どおり盤面を待つ
        exp = self.chain_expected
        if (
            self.chain_active and self._spawned_in_chain and exp is not None and self.chain_steps == exp.steps
            and self._spawned_in_chain_t - self._last_chain_step_t >= SPAWN_AFTER_STEP_MIN_SECONDS and count_puyos(exp.final) > 0
        ):
            self._take_in(snap, [row[:] for row in exp.final], events, "chain_result")
            self._keep_watching_rival()
            return
        if self.chain_active and self._spawned_in_chain and snap.t - self._spawned_in_chain_t >= SPAWNED_CHAIN_FORCE_END_SECONDS:
            # 再現した連鎖後の盤面があればそれを(全消しの再現は偽の全消しを避けるため使わない)、無ければ直近の観測を取り込む
            if exp is not None and count_puyos(exp.final) > 0:
                board = exp.final
            else:
                board = self.observed_cells if self.observed_cells is not None else self.settled
            self._take_in(snap, [row[:] for row in board], events, "spawned_in_chain")
            self._keep_watching_rival()
            return
        # 出現位置の組ぷよは確定盤面に関係ないので、そこが unknown でも盤面更新を止めない
        cells = clear_spawn_cells(snap.cells)
        # 演出に覆われているフレームは unknown と同じく盤面更新に使わない
        covered = is_covered(cells, snap.eyeless_cells)
        self.last_unknown = covered or has_blocking_unknown(cells)
        self.last_raw_text = "\n".join("".join(_SHORT.get(c, "?") for c in row) for row in cells)
        if covered:
            if self._covered_since is None:
                self._covered_since = snap.t
            elif (
                not self.all_clear
                and self.turn >= 1
                and snap.t - self._covered_since >= ALL_CLEAR_CUTIN_SECONDS
                and ALL_CLEAR_CUTIN_MIN_PUYOS <= self._settled_count <= ALL_CLEAR_CUTIN_MAX_PUYOS
            ):
                self._all_clear_pending = True
        else:
            self._covered_since = None
        if self.last_unknown:
            self._loss_candidate = None
            self._observed_candidate = None  # 遮蔽・不明の前後を連続フレームと数えない
            return
        # 積みの最上部に乗った演出(目の無い色)は盤面に入れない(drop_top_eyeless)。連鎖中は除く: 消える途中のぷよは
        # 泡になって目が無くなり、最上部のものを先に消すと段が割れて数えられ、再現の点数が採用されなかった
        if not self.chain_active:
            cells = drop_top_eyeless(cells, snap.eyeless_cells)
        if self._all_clear_pending:
            self._all_clear_pending = False
            if count_puyos(settle_cells(cells)) <= ALL_CLEAR_AFTER_MAX_PUYOS:
                self.all_clear = True
                events.append(TrackerEvent("all_clear", snap.t, "(カットインから推定)"))
        settled = settle_cells(cells)
        self.last_observed_text = "\n".join("".join(c[0].upper() if c != EMPTY else "." for c in row) for row in settled)
        self.observed_count = count_puyos(settled)
        self.observed_cells = settled
        eyeless = [(r, c) for r, c in snap.eyeless_cells if cells[r][c] != EMPTY]
        if eyeless:
            eyed = [row[:] for row in cells]
            for r, c in eyeless:
                eyed[r][c] = EMPTY
            self.observed_cells_eyed = settle_cells(eyed)
        else:
            self.observed_cells_eyed = settled
        self.floating_now = floating_puyos(cells, settled)

        # 操作中の組ぷよが未知(開始直後)なら、まず3列目の上に現れた軸ぷよ1個で開始を判定し、だめなら浮いている2個から読む
        if self.current_pair is None and not self._detect_start_by_axis(snap, settled, events):
            self._infer_current_pair(snap, settled, events)

        if self.chain_active:
            self._note_chain_board(settled)
        self._remember_trigger(snap, settled)
        if self._detect_flash(snap, settled, events):
            return
        if not self.settling:
            watching = self._watch_unannounced_chain(snap, settled)
            self._diag_spawn_wait(snap, settled, events, watching)
            if not watching:
                # 連鎖終了後に旧 current_pair で手番を進めない(次の spawn を待つ)
                if not self._await_spawn_after_chain:
                    self._detect_placement_without_next(snap, settled, events)
                else:
                    self._detect_same_pair_spawn_after_chain(snap, settled, events)
                return

        settled = strip_moving_pair(settled, self.settled, self.current_pair)
        settled = self._apply_hidden(settled)

        # 先読みが当たった: 1フレームでも一致すれば即取り込む(13段目は見えないので比較から除く)
        if not self.chain_active and self._expected is not None and settled[1:] == self._expected[1:] and self._observed_candidate is not None:
            self._take_in(snap, [row[:] for row in self._expected], events, "expected")
            return

        cand = self._observed_candidate
        if cand is not None and cand[0] == settled:
            self._observed_candidate = (cand[0], cand[1] + 1)
        else:
            self._observed_candidate = (settled, 1)
        if self._observed_candidate[1] < OBSERVED_STABLE_FRAMES:
            return

        if settled != self._observed:
            count = count_puyos(settled)
            min_loss = UNANNOUNCED_MIN_LOSS if self._await_spawn_after_chain and not self.chain_active else CHAIN_MIN_DECREASE
            if not self.chain_active and count <= self._settled_count - min_loss and self._garbage_only_loss(snap, cells, events):
                self._observed_candidate = None  # 読み違いの観測は安定した観測として数えない
                return
            self._observed = settled
            self._observed_since = snap.t
            if (
                count <= self._settled_count - min_loss
                and not self.chain_active
                and self._raised_baseline_poppable is False
                and count >= count_puyos(self.settled)
            ):
                # 引き上げた基準の観測には消える組が無く、確定盤面のぷよも減っていない = 一時的な見かけの
                # 増加(落下中のおじゃま・操作中の組ぷよの重なり)が消えただけ。消去ではないので基準を戻す
                # (本物の消去なら確定盤面のぷよが巻き込まれて確定個数を下回る)
                self._settled_count = count
                self._raised_baseline_poppable = None
                return
            if count <= self._settled_count - min_loss:
                # 確定盤面より減った = 消去が起きた
                if not self.chain_active:
                    self.chain_active = True
                    self.chain_started_t = snap.t
                    self.chain_steps = 0
                    self.chain_dropped = 0
                    self.chain_step_drops = []
                    self._clear_chain_seen()
                    self._last_chain_step_t = -1.0
                    self.chain_bonus = self.all_clear  # この連鎖にボーナスが乗る
                    self.all_clear = False  # 連鎖で全消しボーナスは消費される
                    self._recent_boards.clear()
                    trigger = self._trigger_candidate
                    if self.taught_board is not None and poppable_cells(self.taught_board):
                        self.chain_before = [row[:] for row in self.taught_board]
                        self.chain_before_source = "taught_placement"
                        self.chain_expected = simulate_chain(self.chain_before)
                    elif trigger is not None and 0.0 <= snap.t - trigger[1] <= TRIGGER_CANDIDATE_MAX_AGE_SECONDS:
                        self.chain_before = [row[:] for row in trigger[0]]
                        self.chain_before_source = "observed_trigger_candidate"
                        self.chain_expected = simulate_chain(self.chain_before)
                    else:
                        self.chain_before = [row[:] for row in self.settled]
                        self.chain_before_source = "settled_without_trigger"
                        # 引き金が無い盤面では再現できない。置いた手まで取り込んだ後に消え始めた時は、確定盤面に4連結があるので再現できる
                        self.chain_expected = simulate_chain(self.settled) if has_poppable_group(self.settled) else None
                    self._chain_last_change_t = snap.t
                    self._trigger_candidate = None
                    note = "(全消しボーナス付き)" if self.chain_bonus else ""
                    if self._await_spawn_after_chain:
                        note += "(spawn無しで検出)"
                    if self.chain_expected is not None:
                        note += f"(引き金込み盤面から再現 {self.chain_expected.steps}連鎖 {self.chain_expected.score:,}点)"
                    events.append(TrackerEvent("chain_start", snap.t, note))
                dropped_now = self._settled_count - count
                self.chain_dropped += dropped_now
                # 残りの連鎖の見積もりに使う途中盤面は、浮いているぷよ(落下中)が無い観測だけ
                # (落下中の上部が欠けた盤面を消すと実際には起きない連鎖を数え、見込みが数倍揺れた)
                if not floating_puyos(cells, settled):
                    self.chain_observed = [row[:] for row in settled]
                if snap.t - self._last_chain_step_t > CHAIN_STEP_MERGE_SECONDS:
                    self.chain_steps += 1
                    self.chain_step_drops.append(dropped_now)
                else:
                    self.chain_step_drops[-1] += dropped_now  # 点滅で段が合流した分は同じ段に足す
                # 通知は段が分かれた場合も合流した場合も出す
                events.append(TrackerEvent("chain_step", snap.t, f"chain={self.chain_steps} puyos {self._settled_count}->{count}"))
                self._last_chain_step_t = snap.t
                self._chain_last_change_t = snap.t
                self._settled_count = count
                return
            # 連鎖もおじゃま落下も起きない単純な設置なら安定待ちなしで取り込む
            if (
                not self.chain_active
                and count == self._settled_count + 2
                and count_garbage(settled) == count_garbage(self.settled)
                and self.pending_garbage == 0
                and not has_poppable_group(settled)
            ):
                self._take_in(snap, settled, events, "simple")
            elif not self.chain_active and self._garbage_landed_reason(settled) is None:
                # 設置の2個に加えておじゃまが降り終わった盤面: ゲームはおじゃまが降り終わってから次の組ぷよを出すので、
                # 出現した時点で浮いているのが操作中の組ぷよだけなら盤面は確定している。安定待ち(0.3秒)をしない
                self._take_in(snap, settled, events, "garbage")
            elif count > self._settled_count and not self.chain_active:
                # 設置後(消去前)の盤面。連鎖の減少はここを基準に数える
                self._settled_count = count
                self._raised_baseline_poppable = has_poppable_group(settled)
            return

        since = snap.t - self._observed_since
        if not self.chain_active and self.settling and count_garbage(settled) > count_garbage(self.settled):
            # 盤面の読みが変わらなくても、浮いているもの(落下中のおじゃま・演出)は毎フレーム変わるので、おじゃまが降り終わったかを
            # 毎フレーム見直す
            why = self._garbage_landed_reason(settled)
            if why is None:
                self._take_in(snap, settled, events, "garbage")
                return
            self.last_garbage_wait = why
        if since < SETTLE_SECONDS:
            return
        if self._score_not_reached(snap.t):
            return
        if (
            self.rival and self.chain_active and not self._spawned_in_chain
            and (settled[2][SPAWN_COL] != EMPTY or has_poppable_group(settled) or self._fewer_than_chain_result(settled))
            and snap.t - max(self._chain_last_change_t, self._chain_scored_t) < RIVAL_CHAIN_QUIET_SECONDS
        ):
            # 3列目の13段目から出現マス(12段目)に落ちたぷよは読めない。止まって見えても、まだ続くかもしれない。
            # 消える組が見えている時も、下の2秒では足りないことがある(2026-12-25: 両側の大連鎖が重なった時、段の間が3秒あいて
            # 9連鎖が3つに分かれた)。再現した連鎖後の盤面より色ぷよが少なく見える時は、演出などで一部が読めていない
            # (2026-12-30: 20個残るはずが11個に見えて終わりとみなし、5連鎖が分かれた)。どれでもなければ待たない
            # (2026-12-30: いつも待つと、連鎖の後におじゃまが
            # 降る時に終わりに気づくのが 1.5秒遅れ、連鎖前の相手の盤面で提案を出した)
            return
        self.last_poppable = has_poppable_group(settled)
        # 連鎖中に次の組ぷよが出た(連鎖は終わっているはず)なら、盤面が SPAWNED_CHAIN_QUIET_SECONDS 変わらなければ待たない
        # (ネクスト枠の読み違いで連鎖の途中に出現を検出することもあるので、すぐには終えない。段の間の点滅は約0.5秒)
        spawned = self.chain_active and self._spawned_in_chain and since >= SPAWNED_CHAIN_QUIET_SECONDS
        if self.last_poppable and not spawned:
            if self._poppable_since is None:
                self._poppable_since = self._observed_since
            if since < POPPABLE_MAX_WAIT_SECONDS and snap.t - self._poppable_since < POPPABLE_MAX_WAIT_SECONDS:
                return  # まだ消える(連鎖が続く)
        else:
            self._poppable_since = None
        # 再現した連鎖の見込みより早く終わっても、次の組ぷよが出ていれば待たない
        if (
            self.chain_active
            and not (spawned or (self.rival and self._spawned_in_chain))
            and self.chain_expected is not None
            and count_colored(settled[1:]) > count_colored(self.chain_expected.final[1:])
            and not self._landed_on_chain_result(settled)
        ):
            remaining = max(0, self.chain_expected.steps - self.chain_steps)
            wait = max(CHAIN_EXPECTED_MAX_WAIT_SECONDS, remaining * CHAIN_EXPECTED_SECONDS_PER_STEP)
            if snap.t - self._chain_last_change_t < wait:
                return  # 再現した連鎖後の盤面より色ぷよが多い = まだ連鎖の途中(段の間の落下で安定して見えただけ)
            # 診断: 再現を捨てる理由を調べるため、再現の結果と見えている盤面を残す(app が画面の画像も保存する)
            exp = self.chain_expected
            events.append(TrackerEvent(
                "chain_expected_gave_up", snap.t,
                f"再現 {exp.steps}連鎖 {exp.score:,}点(段ごと {list(exp.step_cleared)}) / 観測 {self.chain_steps}段(段ごと {self.chain_step_drops})"
                f" 由来={self.chain_before_source}\n           再現の結果:\n{_board_text(exp.final)}\n           見えている盤面:\n{_board_text(settled)}",
            ))
            self.chain_expected = None  # 減少が無いまま待ち切った: 再現が間違っていたので観測の段数で確定する

        # 観測が安定した: 確定盤面として取り込む
        self._take_in(snap, settled, events, "stable")

    def _fewer_than_chain_result(self, settled: list[list[str]]) -> bool:
        """色ぷよが、再現した連鎖後の盤面より少なく見える(空の盤面は負けか全消しなので除く)。"""
        exp = self.chain_expected
        return exp is not None and 0 < count_puyos(settled) and count_colored(settled[1:]) < count_colored(exp.final[1:])

    def _garbage_only_loss(self, snap: Snapshot, cells: list[list[str]], events: list[TrackerEvent]) -> bool:
        """確定盤面から空に変わったマス(13段目・出現位置を除く)がおじゃまだけで、連鎖の始まりとみなさない時 True。
        同じ状態が GARBAGE_ONLY_LOSS_MAX_SECONDS 続いたら False(読みが本当に変わったとみなして通す)。"""
        vanished = [
            (r, c)
            for r in range(1, ROWS)
            for c in range(COLS)
            if (r, c) not in SPAWN_CELLS and self.settled[r][c] != EMPTY and cells[r][c] == EMPTY
        ]
        if not vanished or any(self.settled[r][c] != GARBAGE for r, c in vanished):
            self._garbage_only_loss_since = None
            return False
        if self._garbage_only_loss_since is None:
            self._garbage_only_loss_since = snap.t
            where = "、".join(f"{ROWS - r}段目{c + 1}列目" for r, c in vanished[:6])
            events.append(TrackerEvent("garbage_misread", snap.t, f"空に見えたのがおじゃまだけなので連鎖とみなさない({where})"))
        if snap.t - self._garbage_only_loss_since >= GARBAGE_ONLY_LOSS_MAX_SECONDS:
            # 通す。同じ状態が続く間は、もう止めない(記録も出さない)
            self._garbage_only_loss_since = float("-inf")
            return False
        return True

    def _garbage_landed_reason(self, settled: list[list[str]]) -> str | None:
        """設置の2個とおじゃまが降り終わった盤面なら None。そうでなければ、まだ取り込めない理由(ログ用)。"""
        if count_garbage(settled) <= count_garbage(self.settled):
            return "おじゃまが増えていない"
        if count_colored(settled) != count_colored(self.settled) + 2:
            return f"色ぷよが{count_colored(settled) - count_colored(self.settled):+d}個(設置の2個と合わない)"
        if has_poppable_group(settled):
            return "消える組がある"
        if any(color == GARBAGE for _, _, color in self.floating_now):
            return "落下中のおじゃまがある"
        floating = sum(1 for _, _, color in self.floating_now if color in GAME_COLORS)
        if floating > 2:
            return f"浮いている色が{floating}個"
        return None

    def _with_hidden(self, board: list[list[str]]) -> list[list[str]]:
        """記憶している13段目のぷよを盤面に重ねた写し(記憶は変えない)。列の12段目が空なら重ねない(落ちたはず)。"""
        cols = [c for c in range(COLS) if self._hidden[c] != EMPTY and board[1][c] != EMPTY and board[0][c] == EMPTY]
        if not cols:
            return board
        out = [row[:] for row in board]
        for c in cols:
            out[0][c] = self._hidden[c]
        return out

    def _with_expected_hidden(self, board: list[list[str]]) -> list[list[str]]:
        """先読みの期待盤面(エンジンが置いた後の盤面。13段目を含む)の13段目を、記憶に無い列へ重ねた写し(記憶は変えない)。
        12段目が期待盤面と同じ色で埋まっている列だけに重ねる。
        2026-12-14 の実機: 13段目に半分はみ出した組ぷよ(黄)を置いた次の手で、取り込みを待たずに発火した。13段目の黄が
        記憶に入らないまま点滅から盤面を作り直し、再現は 7連鎖 14,040点、ゲームは最後の段で黄が1個多く 15,420点だった
        (幽霊連鎖)。"""
        exp = self._expected
        if exp is None:
            return board
        cols = [
            c for c in range(COLS)
            if board[0][c] == EMPTY and exp[0][c] != EMPTY and board[1][c] != EMPTY and board[1][c] == exp[1][c]
        ]
        if not cols:
            return board
        out = [row[:] for row in board]
        for c in cols:
            out[0][c] = exp[0][c]
        return out

    def _restore_invisible(self, board: list[list[str]]) -> list[list[str]]:
        """引き金を置いた盤面(点滅の直前・引き金の候補)に、読めないマス(13段目・3列目12段目の出現位置)のぷよを補う。
        13段目は記憶から重ねる。引き金の組ぷよが1個しか見えなければ、もう1個は読めないマスに着地したと推定する
        (横の列か真上で、着地できる読めないマスが1つに絞れる時だけ)。記憶は変えない。"""
        out = self._with_pending_hidden(self._with_hidden(board), current=True)
        pair = self._last_placed_pair if self.settling else self.current_pair
        if pair is None:
            return out
        added = [(r, c) for r in range(ROWS) for c in range(COLS) if out[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY]
        if len(added) != 1 or out[added[0][0]][added[0][1]] not in pair:
            return out
        r, c = added[0]
        other = pair[1] if out[r][c] == pair[0] else pair[0]
        hidden_cells = [(0, cc) for cc in range(COLS)] + [SPAWN_CELLS[1]]
        cands = []
        for cc in (c - 1, c, c + 1):
            if not 0 <= cc < COLS:
                continue
            land = max((rr for rr in range(ROWS) if out[rr][cc] == EMPTY), default=-1)  # 列の一番下の空きマス
            if land >= 0 and (land, cc) in hidden_cells and (cc != c or land == r - 1):
                cands.append((land, cc))
        if len(cands) != 1:
            # 候補が複数(隣の列も12段目まで埋まっている時など): 確定した手の置き場所で決める
            hint = self._placement_hint
            chosen = [cell for cell, color in hint[1].items() if cell in cands and color == other] if hint and hint[0] == pair else []
            if len(chosen) != 1:
                return out
            cands = chosen
        if self.placement_taught and not (self._placement_hint and cands[0] in self._placement_hint[1]):
            return out
        out = [row[:] for row in out]
        out[cands[0][0]][cands[0][1]] = other
        return out

    def _apply_hidden(self, settled: list[list[str]]) -> list[list[str]]:
        """記憶している13段目のぷよを観測盤面に重ねる。連鎖中に列の12段目が空になったら(落ちたので)記憶を消す。
        連鎖中でなければ重ねないだけで、消すのは取り込む時(_take_in)にする: 13段目のぷよは連鎖でしか落ちず、演出で12段目が
        1回読めなかっただけで記憶を失った(2026-12-19: 13段目の青を失い、5連鎖 5,640点を 2連鎖 420点と再現した)。"""
        out = None
        for col in range(COLS):
            if self._hidden[col] == EMPTY:
                continue
            if settled[1][col] == EMPTY:
                if self.chain_active:
                    self._hidden[col] = EMPTY
                continue
            if out is None:
                out = [row[:] for row in settled]
            out[0][col] = self._hidden[col]
        out = out if out is not None else settled
        return out if self.chain_active else self._with_pending_hidden(out)

    def _hidden_placement_cell(self, settled: list[list[str]]) -> tuple[int, str] | None:
        """設置で色ぷよが1個しか増えず、その列が12段目まで埋まっていれば、組ぷよのもう一方がある13段目の (列, 色)。
        推定できなければ None。"""
        if self.placement_taught:
            return None
        # 出現を見る前は、置いたのは操作中の組ぷよ
        pair = self._last_placed_pair if self.settling or self.current_pair is None else self.current_pair
        if pair is None:
            return None
        added = [
            (r, c)
            for r in range(1, ROWS)
            for c in range(COLS)
            if settled[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY
        ]
        if len(added) != 1:
            return None
        r, c = added[0]
        if r != 1 or settled[0][c] != EMPTY:
            return None
        child, axis = pair
        visible = settled[r][c]
        # 回転なしの縦置きなら下が軸・上が子。見えている方と違う色を13段目とみなす
        # (同色なら同じ色)
        return c, (child if visible == axis else axis)

    def _infer_hidden_placement(self, settled: list[list[str]]) -> list[list[str]]:
        """設置で色ぷよが1個しか増えず、その列が12段目まで埋まっていれば、
        組ぷよのもう一方が13段目にあると推定して盤面に加える(記憶にも残す)。"""
        cell = self._hidden_placement_cell(settled)
        if cell is None:
            return settled
        c, hidden_color = cell
        self._hidden[c] = hidden_color
        out = [row[:] for row in settled]
        out[0][c] = hidden_color
        return out

    def _infer_hidden_garbage(self, snap: Snapshot, settled: list[list[str]]) -> tuple[list[list[str]], list[int]]:
        """降ったおじゃまの一部が13段目に入って見えない時、その列の13段目におじゃまを足す(記憶にも残す)。

        おじゃまは各列に (降った数 ÷ 6) 個ずつ配られ、端数は列を選んで1個ずつ配られる。
        12段目まで埋まっていて、増えたおじゃまが配られるはずの数より少ない列は、13段目に入ったと決まる。
        それでも足りない分(端数)は、入りうる列の数と同じ時だけ足す(どの列か決められない時は足さない)。
        返り値は (盤面, 13段目に足した列)。"""
        if self._incoming_garbage > 0 and snap.t - self._incoming_garbage_t > INCOMING_GARBAGE_SECONDS:
            self._incoming_garbage = 0
        if self._chain_pending_drop > 0 and snap.t - self._chain_pending_drop_t > INCOMING_GARBAGE_SECONDS:
            self._chain_pending_drop = 0
        if self._incoming_garbage <= 0 and self._chain_pending_drop <= 0:
            return settled, []
        added = [
            sum(1 for r in range(1, ROWS) if settled[r][c] == GARBAGE and self.settled[r][c] != GARBAGE)
            for c in range(COLS)
        ]
        visible = sum(added)
        if visible <= 0:
            return settled, []
        incoming = self._incoming_garbage
        if incoming <= 0 and self._chain_pending_drop >= visible and self.pending_garbage == 0:
            # 予告がまだ残っている時は、候補とは別のおじゃま(残りの一部)が降ってきたかもしれないので使わない
            # 連鎖の終わりの検出より少し前に予告が消えて、連鎖の後におじゃまが降ってきた(相殺ではなかった)。
            # 実機では連鎖の終わりの 0.08 秒前に予告が 8 → 0 になり、6 個見えて 2 個が13段目に入っていた
            incoming = self._chain_pending_drop
        # このおじゃまの分は使い切った(残りがあっても、次の予告の分と混ぜない)
        self._incoming_garbage = 0
        self._chain_pending_drop = 0
        missing = incoming - visible
        if missing <= 0:
            return settled, []
        # 13段目に入りうる列: 12段目まで埋まっていて、13段目が空(色ぷよの記憶も無い)
        open_cols = [c for c in range(COLS) if settled[1][c] != EMPTY and settled[0][c] == EMPTY]
        base = incoming // COLS
        chosen = [c for c in open_cols if added[c] < base]
        rest = missing - len(chosen)
        if rest > 0:
            # 端数を受け取りうる列(配られる数ちょうどまで見えている、12段目まで埋まった列)
            extra = [c for c in open_cols if c not in chosen and added[c] == base]
            if 0 < len(extra) <= rest:
                chosen += extra
        if not chosen:
            return settled, []
        chosen.sort()
        out = [row[:] for row in settled]
        for c in chosen:
            out[0][c] = GARBAGE
            self._hidden[c] = GARBAGE
        return out, chosen

    def with_invisible(self, board: list[list[str]]) -> list[list[str]]:
        """取り込み前の観測盤面に、読めない13段目のぷよを補った写し(記憶は変えない)。記憶している13段目と、直前に置いた
        組ぷよの片方だけが12段目に見える時の13段目を足す(取り込みの _apply_hidden・_infer_hidden_placement と同じ推定)。
        取り込みを待たずに考える時に使う。"""
        out = self._with_pending_hidden(self._with_hidden(board), current=True)
        cell = self._hidden_placement_cell(out)
        if cell is None:
            return out
        out = [row[:] for row in out] if out is board else out
        out[0][cell[0]] = cell[1]
        return out

    def _landed_on_chain_result(self, settled: list[list[str]]) -> bool:
        """再現した連鎖後の盤面の上に、次の組ぷよ(色ぷよ2個まで)やおじゃまが乗っただけの観測か。

        連鎖が終わると次の組ぷよが出て着地し、色ぷよが再現後より増える。個数だけで判定すると
        4秒待ち切るまで連鎖中のままになり、その間の組ぷよが思考されず自由落下した
。連鎖の途中なら次に消える4個以上が
        余分に残っているので、増えた色ぷよが2個以下なら連鎖は終わっている。"""
        final = self.chain_expected.final
        # 13段目は見えない(再現では13段目に残っても、記憶とずれることがある)ので12段目まで比べる
        same = all(settled[r][c] == final[r][c] for r in range(1, ROWS) for c in range(COLS) if final[r][c] != EMPTY)
        return same and count_colored(settled[1:]) - count_colored(final[1:]) <= 2

    def _keep_watching_rival(self) -> None:
        """相手の連鎖を次の組ぷよの出現で終わりにした後、終わりを待つ間に降ったおじゃまを取り込むまで、取り込み待ちを続ける。
        再現した盤面にはおじゃまが入っていない(2026-12-30: 録画で、次の手番まで相手のおじゃま 4〜10個が抜けた)。"""
        if self.rival:
            self.settling = True

    def _take_in(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent], reason: str) -> None:
        self._spawned_in_chain = False
        if not self.chain_active:
            # 置いた手の13段目のぷよを記憶に移す。おじゃまの推定(_infer_hidden_garbage)より先に入れる
            # (2026-12-19: おじゃまと一緒に取り込んだ時、13段目の赤をおじゃまと推定し、8連鎖 24,600点を 23,540点と再現した)
            base = self._with_hidden(settled)
            for c in range(COLS):
                if settled[1][c] == EMPTY:
                    self._hidden[c] = EMPTY
            full = self._with_pending_hidden(base)
            for c in range(COLS):
                # 観測には _apply_hidden がもう重ねていることがあるので、「まだ空なら」ではなく、あるものをそのまま覚える
                if full[0][c] != EMPTY:
                    self._hidden[c] = full[0][c]
            settled = full
        self._pending_hidden = []
        if reason == "expected":
            # 期待盤面には13段目が含まれているので、その内容を記憶に引き継ぐ。
            # ただし期待盤面で空の13段目でも、記憶にあるもの(推定した13段目のおじゃまなど)は残す。設置で13段目のものは
            # 消えないので、空なのはエンジンに渡した盤面に無かっただけ(2026-12-05 の実機で、推定した13段目のおじゃまが
            # 次の手番の取り込みで消えた)。12段目が空の列は落ちたはずなので残さない
            hidden = [
                settled[0][c] if settled[0][c] != EMPTY or settled[1][c] == EMPTY else self._hidden[c]
                for c in range(COLS)
            ]
            self._hidden = hidden
            if hidden != settled[0]:
                settled = [list(hidden)] + [row[:] for row in settled[1:]]
        elif not self.chain_active:
            settled = self._infer_hidden_placement(settled)
        hidden_garbage_cols: list[int] = []
        if not self.chain_active:
            settled, hidden_garbage_cols = self._infer_hidden_garbage(snap, settled)
        elif self.chain_expected is not None and self.chain_expected.steps >= self.chain_steps:
            # 連鎖の終わり: 下が消えると13段目のぷよも落ちるので、再現した連鎖後の盤面の13段目を記憶にする
            # (12段目が空の列は、見えている盤面と再現がずれているので記憶しない)
            final = self.chain_expected.final
            self._hidden = [final[0][c] if settled[1][c] != EMPTY else EMPTY for c in range(COLS)]
            settled = [list(self._hidden)] + [row[:] for row in settled[1:]]
        garbage_before = count_garbage(self.settled)
        garbage_after = count_garbage(settled)
        placed_initial = False
        if self._initial_pair_pending and self.current_pair is not None:
            added = sorted(settled[r][c] for r in range(ROWS) for c in range(COLS) if settled[r][c] in GAME_COLORS and self.settled[r][c] == EMPTY)
            placed_initial = added == sorted(self.current_pair)
            self._initial_pair_pending = False
        # 攻撃の端数点: 連鎖なしで置いた手は落とした段数を足す(連鎖の手は連鎖の終わりで数える)
        if not self.chain_active:
            rows = placement_drop_rows(self.settled, settled)
            if rows is not None:
                self.carry += rows
        prev_settled = self.settled
        self.settled = settled
        self.last_take_in_t = snap.t
        self.last_take_in_reason = reason
        self._poppable_since = None
        self._settled_count = count_puyos(settled)
        self._raised_baseline_poppable = None
        self._recent_boards.clear()  # 点滅検出の履歴は確定盤面より後の観測だけ
        self.settling = False
        # 自分の連鎖の終わりの取り込みなら、その盤面を次の手番の予想盤面にする
        self._expected = [row[:] for row in settled] if self.chain_active else None
        if self.chain_active:
            self.chain_active = False
            self.chain_bonus = False
            exp = self.chain_expected
            if self._settled_count == 0:
                # 全消しは「発火直前盤面から再現した連鎖の結果が空」で、実画面も空の時だけ確定する。
                # 負けの時も盤面が(点滅なしで)一気に消えて連鎖として扱われるので、空盤面だけで確定すると
                # 次の試合を全消しボーナス持ちとして戦い、新しい試合の検出も止まった
                if exp is not None and exp.steps >= 1 and count_puyos(exp.final) == 0:
                    self.all_clear = True
                    events.append(TrackerEvent("all_clear", snap.t))
                else:
                    reason = "発火直前盤面を再現できない" if exp is None else f"再現後に{count_puyos(exp.final)}個残る"
                    events.append(TrackerEvent("all_clear_unconfirmed", snap.t, f"盤面は空だが全消しにしない({reason}。負け・試合終了の可能性)"))
            # 攻撃の端数点: 引き金の手の落下ボーナス(置く前の確定盤面 → 発火直前の盤面)と連鎖の点を足した余り
            trigger_rows = placement_drop_rows(prev_settled, self.chain_before) if self.chain_before is not None else None
            self.carry = carry_after_chain(self.carry, trigger_rows, exp.score if exp is not None else None, self.target_point)
            # 観測の段数が再現より多くても、連鎖後の盤面が再現の結果どおりなら再現が正しい
            if exp is not None and (exp.steps >= self.chain_steps or self._landed_on_chain_result(settled)):
                # 復元した盤面から再現した連鎖数・点数を確定値にする(観測の段数は点滅の合流・落下の安定で不正確)
                self.chain_steps = exp.steps
                self.chain_score = exp.score
                detail = f"chain={exp.steps} dropped={self.chain_dropped} score={exp.score} (再現)"
            else:
                self.chain_score = 0
                detail = f"chain={self.chain_steps} dropped={self.chain_dropped}"
            self.chain_expected = None
            events.append(TrackerEvent("chain_end", snap.t, detail))
        if garbage_after > garbage_before:
            note = f"(安定待ちで取り込み: {self.last_garbage_wait})" if reason == "stable" and self.last_garbage_wait else ""
            if hidden_garbage_cols:
                cols = "・".join(f"{c + 1}列" for c in hidden_garbage_cols)
                note += f"(13段目に {len(hidden_garbage_cols)} 個と推定: {cols})"
            events.append(TrackerEvent("garbage_rise", snap.t, f"garbage {garbage_before}->{garbage_after}{note}"))
        self.last_garbage_wait = ""
        if placed_initial and self.next1 is not None:
            # 開始時に推定した組ぷよが置かれた: ネクスト枠が変わっていなくても手番を進める
            # (枠が変わっていれば _update_next が先に進めているので、ここには来ない)
            self._note_placement()
            self._last_placed_pair = self.current_pair
            self.current_pair = self.next1
            old_next2 = self.next2
            self.next1 = old_next2
            self.next2 = snap.next2 if (old_next2 is not None and snap.next1 == old_next2 and pair_known(snap.next2)) else None
            self.turn += 1
            self._placed_by_board = True
            events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={self.current_pair} next={self.next1} nextnext={self.next2} (開始時の組ぷよが置かれた: 枠は {snap.next1},{snap.next2} のまま)"))
        if self.current_pair is not None and not self._await_spawn_after_chain:
            events.append(TrackerEvent("turn_ready", snap.t, f"turn={self.turn} puyos={self._settled_count} ({reason})"))

    def _detect_start_by_axis(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent]) -> bool:
        """盤面が空の試合開始で、3列目の上(13〜11段目)に初手の軸ぷよの色が現れたら、その時点で開始とする。開始したら True。

        初手の組ぷよは軸が12段目(見える)・子が13段目(見えない)に出る。2個が見えるまで待つと、開始直後のゆっくりした落下で
        子が12段目に下りるまで約0.3秒かかり、さらに相手の初手の検出を待つので、初手が本当の開始から約0.45秒遅れた
。開始前の画面ではこのマスにぷよは出ない。窒息の位置の×印・演出は目が無いので除く。
        初手の候補は、相手の初手(start_hint)・直前の入れ替わりで枠から消えた組(_prestart_first)・枠の第1手(next1)。"""
        if self.turn != 0 or self.next1 is None or count_puyos(settled) != 0:
            return False
        color = None
        for r in range(0, 3):
            c = snap.cells[r][2]
            if c in GAME_COLORS and (r, 2) not in snap.eyeless_cells:
                color = c
                break
        if color is None:
            self._start_axis_candidate = None
            self._spawn_color_since = None
            return False
        # その色がいつから見えているか。開始より前から見えている色(窒息の位置の×印などを色ぷよと読んだもの)は軸ぷよではない
        since = self._spawn_color_since
        if since is None or since[0] != color:
            self._spawn_color_since = since = (color, snap.t)
        cand = self._start_axis_candidate
        frames = cand[1] + 1 if cand is not None and cand[0] == color else 1
        self._start_axis_candidate = (color, frames)
        if frames < START_AXIS_FRAMES:
            return False
        recent_swap = self._prestart_swap_t is not None and snap.t - self._prestart_swap_t <= START_SWAP_RECENT_SECONDS
        if recent_swap:
            swap_seen = min(self._prestart_swap_t, self._prestart_swap_seen_t or self._prestart_swap_t)
            if since[1] < swap_seen - 1e-9:
                return False  # 入れ替わりより前から見えていた色
        elif snap.t - since[1] > START_SWAP_RECENT_SECONDS:
            return False  # 入れ替わりが無いのに前から見えている色
        # 子も見えていれば(出現位置で12段目に下りた・検出が遅れた)2個で照合する。見えている一番上は子なので軸の色では照合できない
        seen = self._visible_start_pair(snap)
        options: list[tuple[str, Pair | None, Pair | None, Pair | None]] = []
        # 直前の入れ替わりで枠から消えた組を、相手の初手より先に試す。出現の瞬間の色の読みは外れやすく(軸が黄色だと子も黄色と
        # 読む)、相手の初手もその読み違いのことがある。枠の読みは大きく安定している
        if recent_swap and self._prestart_first is not None:
            options.append(("直前の入れ替わりで枠から消えた組", self._prestart_first, self.next1, self.next2))
        if self.start_hint is not None:
            options.append(("相手の初手と同じ", *self.start_hint))
        if not recent_swap and seen is not None:
            # 入れ替わりを見ていない: 同じフレームで出現と入れ替わりが起きたなら枠の第1手が出現した(ネクストは枠の第2手、
            # ネクネクは未読)。ただし入れ替わりの後に追跡を作り直した(新しい試合のリセット)時や、検出が遅れて入れ替わりから
            # 時間が経った時は、枠の第1手はもう2手目で、取り違えると2手目が出ても枠が変わらず出現を検出できない。軸だけでは区別できないので2個が見えるまで待ち、
            # 見えた2個が枠の第1手と違えば見えた2個を初手にする(ネクスト・ネクネクは枠の第1・2手)
            # 向きまで比べる(07:08 は初手 (青, 紫)・2手目 (紫, 青) で色の組は同じだった)
            if seen == self.next1:
                options.append(("枠の第1手", self.next1, self.next2, None))
            else:
                options.append(("見えた2個(枠の第1手は2手目)", seen, self.next1, self.next2))
        for source, cur, n1, n2 in options:
            if cur is None:
                continue
            # 直前の入れ替わりで枠から消えた組は、出現位置の色の読みが違っても信じる。開始の直後は出現した組ぷよの色を別の色に読むことがあり、色が合うまで待って初手が遅れた。入れ替わりの直後に
            # 空の盤面の出現位置へ現れるのは初手の組ぷよだけ(入れ替わりより前から見えている色・目の無い印は上で除いている)
            framed = source == "直前の入れ替わりで枠から消えた組"
            if seen is not None:
                if cur != seen and not framed:
                    continue
                if cur != seen:
                    source += f"(見えた2個は {seen})"
            elif cur[1] != color and not framed:  # Pair は (子, 軸)
                continue
            elif cur[1] != color:
                source += f"(出現位置の色の読みは {color})"
            self.current_pair, self.next1, self.next2 = cur, n1, n2
            self._start_axis_candidate = None
            self._initial_candidate = None
            self._prestart_first = None
            self._initial_pair_pending = True
            self._initial_spawn_t = snap.t
            self.settling = False
            self._settled_count = 0
            events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={cur} next={n1} nextnext={n2} (initial: 3列目に軸ぷよが出現、{source})"))
            events.append(TrackerEvent("turn_ready", snap.t, f"turn={self.turn} puyos=0 (initial)"))
            return True
        return False

    @staticmethod
    def _visible_start_pair(snap: Snapshot) -> Pair | None:
        """試合開始で3列目の上に見えている初手の2個 (子, 軸)。出現時は子が軸の真上。一番上の色ぷよの真下も色ぷよの時だけ返す"""
        for r in range(0, 3):
            c = snap.cells[r][2]
            if c in GAME_COLORS and (r, 2) not in snap.eyeless_cells:
                below = snap.cells[r + 1][2]
                if below in GAME_COLORS and (r + 1, 2) not in snap.eyeless_cells:
                    return (c, below)
                return None
        return None

    def _infer_current_pair(self, snap: Snapshot, settled: list[list[str]], events: list[TrackerEvent]) -> None:
        floating = floating_puyos(snap.cells, settled)
        # 目のある色ぷよだけを見る。開始前の暗い画面では、盤面の背景の絵(2P のキャラクターの黄色い髪など)が浮いた色ぷよに読めた
        colored = [f for f in floating if f[2] in GAME_COLORS and (f[0], f[1]) not in snap.eyeless_cells]
        if len(colored) != 2:
            return
        (r1, c1, k1), (r2, c2, k2) = sorted(colored)
        if (r1 == r2 and abs(c1 - c2) == 1) or (c1 == c2 and r2 - r1 == 1):
            colors = tuple(sorted((k1, k2)))
            first = self._prestart_first
            # 対戦の開始を確認済み(相手の初手を検出)で、2個が開始前の枠の第1手と同じ色なら、動くのを待たずに
            # 確定する。動くのを待つと自然落下で1段下がるまで
            # (0.7〜1.3秒)初手が遅れ、相手に数手の差をつけられた
            # 直前の入れ替わりで枠から消えた組と1色同じなら、枠の読みを信じる。出現した組ぷよの色の読みは外れやすい
            shares = first is not None and bool(set(first) & set(colors))
            recent_swap = self._prestart_swap_t is not None and snap.t - self._prestart_swap_t <= START_SWAP_RECENT_SECONDS
            framed = first is not None and (tuple(sorted(first)) == colors or (recent_swap and shares))
            confirmed_start = self.start_confirmed and framed
            if not confirmed_start:
                cand = self._initial_candidate
                if cand is None or cand[0] != colors or snap.t - cand[3] > INITIAL_CANDIDATE_MAX_AGE_SECONDS:
                    self._initial_candidate = (colors, r1, c1, snap.t)
                    return
                if r1 <= cand[1] and c1 == cand[2]:
                    return  # まだ動いていない(落ちてくる組ぷよなら段が下がるか列が変わる)
            self._initial_candidate = None
            # 縦なら上が子、横なら位置だけでは軸が分からないので仮に左を軸とする
            self.current_pair = (k1, k2) if c1 == c2 else (k2, k1)
            note = "initial"
            if first is not None and sorted(first) == sorted((k1, k2)):
                self.current_pair = first  # 開始前の枠で見えていた第1手(子・軸の向きも枠どおり)
                note = "initial: 開始前の枠の第1手と一致"
            elif framed or (shares and self._prestart_shifted):
                # 気づくのが遅れて入れ替わりから時間が経っていても、枠が1つずれたのを見ていれば、消えた組が初手だと分かる
                note = f"initial: 開始前の枠の第1手(出現の読みは {self.current_pair})"
                self.current_pair = first
            if confirmed_start:
                note += "、対戦開始を確認済みなので動くのを待たない"
            self._prestart_first = None
            self._initial_pair_pending = True
            self._initial_spawn_t = snap.t
            events.append(TrackerEvent("spawn", snap.t, f"turn={self.turn} current={self.current_pair} ({note})"))
            # 盤面が空(試合開始)なら取り込むものが無いので、この組ぷよの手番をすぐ始める
            # (以前は turn_ready が出ず、第1手には提案が無かった)。途中起動で盤面があれば通常の取り込みに任せる
            if self.next1 is not None and count_puyos(settled) == 0:
                self.settling = False
                self._settled_count = 0
                events.append(TrackerEvent("turn_ready", snap.t, f"turn={self.turn} puyos=0 (initial)"))

    # ---- 予告おじゃま(安定した値だけ採用) ----

    def _update_pending(self, snap: Snapshot, events: list[TrackerEvent]) -> None:
        if self._pending_candidate is None or self._pending_candidate[0] != snap.pending_garbage:
            self._pending_candidate = (snap.pending_garbage, snap.t)
        elif snap.t - self._pending_candidate[1] >= PENDING_STABLE_SECONDS and snap.pending_garbage != self.pending_garbage:
            # 自分の連鎖中でない時に予告が減ったら、その分が降り始めた(連鎖中の減少はふつうは相殺)。
            # 足し合わせずに最後に減った分だけを使う: 連鎖の終わりの直後に記録された相殺(8 → 5)と、そのあと
            # 降った分(5 → 0)を足して 8 と数えた(実際は 5)。少なく数えても13段目の推定が働かないだけで安全
            if snap.pending_garbage < self.pending_garbage and not self.chain_active:
                self._incoming_garbage = self.pending_garbage - snap.pending_garbage
                self._incoming_garbage_t = snap.t
            elif snap.pending_garbage < self.pending_garbage:
                # 連鎖中の減少は、最後の1回だけ覚える(連鎖の後すぐに降ってきた時の候補)
                self._chain_pending_drop = self.pending_garbage - snap.pending_garbage
                self._chain_pending_drop_t = snap.t
            elif snap.pending_garbage > self.pending_garbage:
                # 予告が増えた: 貯めた「降り始めた数」は、読みの揺れ(4 → 0 → 5 と読んで 4+5 と数えた)と見分けられない
                # ので捨てる。数えないと13段目の推定が働かないだけで、ありもしないおじゃまを足すよりは安全
                self._incoming_garbage = 0
                self._chain_pending_drop = 0
            self.pending_garbage = snap.pending_garbage
            events.append(TrackerEvent("pending", snap.t, f"pending={self.pending_garbage}"))

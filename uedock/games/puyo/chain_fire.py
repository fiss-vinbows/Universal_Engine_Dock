"""撃った(撃っている)連鎖の連鎖数と点数を決める処理。支援モード(worker.py)と、点数を知らせる部品(chain_watch.py)で共用する。

追跡(engine/tracker.py)が点滅から再現した連鎖・観測の段数と、ゲームの点数表示から数えた点数(chain_score.py)を合わせて、
パネルに出す (連鎖数, 点数, 連鎖中か) を1つに決める。新しい試合の検出もここにある。
表示・知らせ方は使う側が決める(_on_fire_changed などを上書きする)。
"""

from __future__ import annotations

import numpy as np

from .chain_score import ChainCount, ChainScoreCounter
from .engine.chain_infer import totals_fit
from .engine.chain_sim import ChainResult
from .engine.tracker import PlayerTracker, Snapshot, TrackerEvent, count_puyos, is_covered, settle_cells
from .vision.score_reader import ScoreReader

# ゲームの点数表示(盤面の下の8桁)を読む。
# 数字の見本(ゲームの画面から作るので公開しない)。tools/make_puyo_score_digits.py で作る。無ければ読まない
SCORE_DIGITS_NAME = "puyo_score_digits.npz"
# 何 tick に1回読むか(1回 約4.5ms。連鎖の段の「40×8」は 0.1秒以上出ている)
SCORE_READ_EVERY = 2
# 連鎖が終わってから、この秒数まで(か次の組ぷよが出るまで)合計の増加を連鎖の点数に数える
CHAIN_SCORE_SETTLE_SEC = 1.0
# 全消しを取った時にゲームが合計に足す点(実測 2026-12-12: 1連鎖 40点で全消し → 2,140点、2連鎖 360点で全消し → 2,460点)。
# 再現の点数には入っていないので、比べる時だけ足す。2026-12-06 の実測(2,112点)は次の組ぷよの下キーの点を含んでいた
ALL_CLEAR_SCORE = 2_100
# 次の組ぷよが出たら、この秒数後に連鎖の点数を確定する(合計は出現より前に増え、次の組ぷよの下キーの点は出現の 0.3〜0.6 秒後に入る)
CHAIN_SCORE_SPAWN_GRACE_SEC = 0.15
# 連鎖が終わった後、ゲームの点数表示で確かめた連鎖の点数をパネルに出しておく秒数(その後は思考の解析に戻る)
FIRE_RESULT_HOLD_SEC = 2.0
# 盤面の積みが(この個数以上あった状態から)0になり、それが NEW_GAME_EMPTY_SECONDS 以上
# 続いたら「新しい試合」とみなし、追跡状態と色の割当をリセットする(試合ごとに使われる
# 4色が変わるため、前の試合の割当のままだと5色目エラーになる)。対戦では両盤面、
# 一人用モードでは自分の盤面だけで判定する。画面効果で一瞬だけ盤面が空に見える
# ことがある(一人用モードで実機確認)ため、継続時間を要求する
NEW_GAME_MIN_PUYOS = 8
NEW_GAME_EMPTY_SECONDS = 1.0
# 全消し直後は次の組ぷよを置くまで盤面が空のままになる。ボーナス持ちの間はこの秒数まで待つ
NEW_GAME_EMPTY_SECONDS_AFTER_ALL_CLEAR = 10.0
# 負けは3列目が12段目まで埋まった時なので、盤面が一気に消える時は必ず12個以上消える。これ以上消えて全消しにならなかった
# (all_clear_unconfirmed)ら試合終了とみなす(試合中に点滅を見逃した小さな全消しで相手のボーナスを消さないための下限)
GAME_OVER_MIN_DROPPED = 12
# 「全消し」の文字がこの一致度以上で見えたら、そのプレイヤーは全消しを持っているとする
ALL_CLEAR_BANNER_MIN_SCORE = 0.9

Fire = tuple[int, int, bool]  # (連鎖数, 点数, 連鎖中か)


class ChainFireMeter:
    """盤面ごとの撃った連鎖の値を決める。盤面は "self"(自分)と "enemy"(相手)で呼ぶ。

    使う側が持つ物: solo(相手を見ない)・enemy_score(相手の点数欄も読む)・trackers(盤面ごとの追跡)・_now(今の観測の時刻)。
    毎回の観測で、_check_new_game → 追跡の出来事ごとに _on_chain_event → _refine_chain → _update_score の順に呼ぶ。"""

    solo: bool
    enemy_score: bool
    trackers: dict[str, PlayerTracker]
    _now: float | None

    def _init_chain_fire(self, score_reader: ScoreReader | None) -> None:
        self._enemy_fire: tuple[int, int, bool] | None = None  # 相手が撃っている(撃った)連鎖。パネルの相手の欄に出す
        self._enemy_fire_end = 0.0  # 相手の連鎖が終わった時刻(perf_counter)
        # 自分が撃っている(撃った)連鎖 (連鎖数, 点数, 連鎖中か)。パネルの自分の欄に出す
        self._self_fire: tuple[int, int, bool] | None = None
        self._self_fire_end = 0.0
        self._self_fire_first: tuple[int, int, bool] | None = None
        # 逆算で点数が下がったが、ゲームの点数とまだ合っているのでパネルに出し続けている再現(_refine_chain)
        self._kept_replay: dict[str, ChainResult | None] = {"self": None, "enemy": None}
        self._first_replay: dict[str, ChainResult | None] = {"self": None, "enemy": None}  # 連鎖の始めの再現
        # ゲームの点数表示(盤面の下)。見本が無ければ読まない(_update_score)。盤面ごとに連鎖の点数を数える
        self._score_reader: ScoreReader | None = score_reader
        self._score_tick = 0
        self._scores: dict[str, ChainScoreCounter] = {"self": ChainScoreCounter(), "enemy": ChainScoreCounter()}
        self._max_seen = {"self": 0, "enemy": 0}  # 現在の試合で観測した積みの最大個数
        self._empty_since: float | None = None  # 判定対象の盤面がすべて空になった時刻

    def _reset_chain_fire(self) -> None:
        """新しい試合: 前の試合の値を捨てる。"""
        for counter in self._scores.values():
            counter.reset()
        self._enemy_fire = None
        self._enemy_fire_end = 0.0
        self._self_fire = None
        self._self_fire_end = 0.0
        self._kept_replay = {"self": None, "enemy": None}
        self._max_seen = {"self": 0, "enemy": 0}
        self._empty_since = None

    # ---- 使う側が上書きする処理 ----

    def _log(self, text: str) -> None:
        """記録に1行書く。"""

    def _fire_clock(self) -> float:
        """撃った連鎖を出しておく時間を測る時計。"""
        raise NotImplementedError

    def _on_fire_changed(self, who: str) -> None:
        """who の撃った連鎖の値(_self_fire・_enemy_fire)を、連鎖の途中か確定で変えた。"""

    def _reset_game(self, t: float = 0.0) -> None:
        """新しい試合が始まった: 追跡を作り直す(_reset_chain_fire も呼ぶ)。"""
        raise NotImplementedError

    def _on_new_game_found(self) -> None:
        """新しい試合を見つけて _reset_game を済ませた。"""

    # ---- 追跡の出来事 ----

    def _on_chain_event(self, t: float, who: str, ev: TrackerEvent, tr: PlayerTracker) -> None:
        """追跡の出来事のうち、連鎖と全消しの物を受け取る(次の組ぷよの出現は _score_spawned)。"""
        if who == "self" and ev.kind == "chain_start":
            self._on_self_chain_start()
        elif who == "self" and ev.kind == "chain_step":
            self._on_self_chain_step(tr)
        elif ev.kind == "all_clear":
            self._note_all_clear_score(who)
        elif who == "self" and ev.kind == "chain_end":
            self._on_self_chain_end(tr)
        elif ev.kind == "all_clear_unconfirmed":
            self._on_game_over(t, who, tr)

    def _on_self_chain_start(self) -> None:
        self._begin_self_fire()

    def _on_self_chain_end(self, me: PlayerTracker) -> None:
        self._end_self_fire(me)

    def _begin_self_fire(self) -> None:
        """自分の発火を検出した: 撃っている連鎖の値を決める。"""
        me = self.trackers["self"]
        self._kept_replay["self"], self._first_replay["self"] = None, me.chain_expected
        pending = self._scores["self"].chain
        # 終わりを見た連鎖の続き(次の組ぷよがまだ出ていない)。出た後なら新しい連鎖(ChainScoreCounter.open も続きにしない)
        resumed = pending is not None and pending.ended_at is not None and pending.close_at is None
        self._open_chain_score("自分の発火を検出")
        exp = me.chain_expected
        if resumed and self._self_fire is not None and self._self_fire[0] > 0:
            # 追跡が連鎖を途中で区切った: 続きの段だけの再現(1連鎖 40点など)に戻さず、連鎖全体の値を連鎖中として出し続ける
            self._self_fire = (self._self_fire[0], self._self_fire[1], True)
        else:
            # 撃っている連鎖(点滅から再現した連鎖数・点数)を自分の欄に出す。再現できなければ段数を観測で数えて出す(_on_self_chain_step)
            self._self_fire = (exp.steps, exp.score, True) if exp is not None else (0, 0, True)
            self._self_fire_first = self._self_fire  # 連鎖の始めに出した値(終わりに訂正したかを比べる)

    def _on_self_chain_step(self, me: PlayerTracker) -> None:
        """自分の連鎖の段が消えた: 再現が外れていたら(再現を打ち切った・観測の段数が再現より多い)、出している連鎖を訂正する。"""
        fire = self._self_fire
        if fire is None or not fire[2]:
            return
        counted = self._scores["self"].chain
        if counted is not None and (counted.live or fire[1] > 0):
            # 点数表示で数えている: 再現が外れていれば点数表示と逆算の側で分かるので、観測の段数で上書きしない
            # (観測は1段を2段と数えることがある。2026-12-19: 1連鎖 100点を連鎖中に「2連鎖」と出した)
            return
        exp = me.chain_expected
        if exp is not None and me.chain_steps <= exp.steps:
            return  # 再現どおりに進んでいる
        corrected = (me.chain_steps, 0, True)  # 観測で数えた段数(点数は分からない)
        if corrected == fire:
            return
        self._self_fire = corrected
        self._on_fire_changed("self")

    def _end_self_fire(self, me: PlayerTracker) -> Fire | None:
        """自分の連鎖が終わった: 放った連鎖数・点数(発火直前盤面から再現できた時)に決める。連鎖の始めに出した値を返す。"""
        shown_fire = self._self_fire_first
        self._self_fire_first = None
        self._self_fire_end = self._fire_clock()
        self._scores["self"].end(self._now or 0.0, (me.chain_steps, me.chain_score))
        self._self_fire = (me.chain_steps, me.chain_score, False) if me.chain_steps > 0 else None
        counted = self._scores["self"].chain
        whole = self._whole_chain(counted)
        if whole is not None:
            # 途中で区切られた連鎖の続きが終わった: 続きの段だけでなく、連鎖全体の値を出す
            self._self_fire = whole
        if (counted is not None and counted.score_steps > 0
                and (counted.live or me.chain_score <= 0 or counted.actual > me.chain_score)):
            # 再現が無い・外れていた: 点数表示で数えた段数と点数を出す(追跡の段数は数え違えることがある)。
            # 再現が当たっていて最後の段の点がまだ読めていない時は、再現の値のまま(確定する時に点数表示の値に置き換える)
            self._self_fire = (counted.score_steps, counted.actual, False)
        return shown_fire

    @staticmethod
    def _whole_chain(counted: ChainCount | None) -> tuple[int, int, bool] | None:
        """追跡が途中で区切った連鎖の続きが終わった時の、連鎖全体の (連鎖数, 点数, False)。区切っていなければ None。
        点数は最初の再現と、ここまでに点数表示で数えた点数の多い方(確定する時に点数表示の値に置き換える)。"""
        if counted is None or counted.replay is None or not counted.cont_steps:
            return None
        return (counted.replay_steps, max(counted.replay[1], counted.actual), False)

    def _drop_shown_fire(self, who: str, at: float) -> None:
        """終わった連鎖を出しておく時間が at までに過ぎていれば、値を消す(連鎖の途中は消さない)。"""
        fire, end = (self._self_fire, self._self_fire_end) if who == "self" else (self._enemy_fire, self._enemy_fire_end)
        if fire is None or fire[2] or self.trackers[who].chain_active or at < end:
            return
        if who == "self":
            self._self_fire = None
        else:
            self._enemy_fire = None

    # ---- 試合の切り替わりと全消し ----

    def _check_new_game(self, t: float, snaps: dict[str, Snapshot]) -> None:
        targets = ["self"] if self.solo else ["self", "enemy"]
        if any(is_covered(snaps[who].cells, snaps[who].eyeless_cells) for who in targets):
            return  # 演出に覆われている間は判定しない
        counts = {who: count_puyos(settle_cells(snaps[who].cells)) for who in targets}
        for who, c in counts.items():
            self._max_seen[who] = max(self._max_seen[who], c)
        if all(c == 0 for c in counts.values()) and all(self._max_seen[w] >= NEW_GAME_MIN_PUYOS for w in targets):
            # 全消しボーナスを持っている間は、全消し直後の空盤面(次の手を置くまで続く)と区別できないので長く待つ
            wait = NEW_GAME_EMPTY_SECONDS_AFTER_ALL_CLEAR if any(self.trackers[w].all_clear for w in targets) else NEW_GAME_EMPTY_SECONDS
            if self._empty_since is None:
                self._empty_since = t
            elif t - self._empty_since >= wait:
                self._log(f"[{t:7.2f}s] 盤面の積みが消えたまま{wait:.0f}秒: 新しい試合として追跡状態と色の割当をリセット")
                self._reset_game(t)
                self._on_new_game_found()
        else:
            self._empty_since = None

    def _on_game_over(self, t: float, who: str, tr: PlayerTracker) -> None:
        """盤面が一気に空になり全消しにならなかった(負け)時、両者の全消しボーナスの記録を消す。

        ボーナス持ちの間は新しい試合の検出を10秒待つ(NEW_GAME_EMPTY_SECONDS_AFTER_ALL_CLEAR)ので、全消しの直後に
        試合が終わると次の試合が始まってもリセットされず、前の試合の組ぷよが残って5色目で約2秒思考できず、次の試合を
        全消しボーナス持ちとして戦った。試合が終われば
        ボーナスは無意味なので消して、通常の1秒待ちでリセットさせる。"""
        if tr.chain_dropped < GAME_OVER_MIN_DROPPED:
            return
        for w, other in self.trackers.items():
            if other.all_clear:
                other.all_clear = False
                self._log(f"[{t:7.2f}s] {who}の盤面が一気に消えた({tr.chain_dropped}個、負け): 試合終了として{w}の全消しボーナスを消します")

    def _all_clear_from_banner(self, t: float, who: str) -> None:
        """「全消し」の文字がはっきり見えたら、そのプレイヤーは全消しを持っているとする。連鎖の終わりの盤面を読み違えて(1個残った等)
        全消しを記録できず、双方が全消しの時の構えが働かなかった"""
        tr = self.trackers[who]
        if not tr.all_clear:
            tr.all_clear = True
            self._log(f"[{t:7.2f}s] {who:5s} 全消しの文字から全消しを持っているとします")

    def _note_all_clear_score(self, who: str) -> None:
        """who が全消しを取った: 数えている連鎖に印を付ける(点数を比べる時に全消しの点を足す)。"""
        chain = self._scores[who].chain
        if chain is not None:
            chain.all_clear = True

    def _score_spawned(self, who: str, tr: PlayerTracker) -> None:
        """who の次の組ぷよが出た: 数えていた連鎖の点数を、終わりを見ていればすぐ、まだなら少し後(CHAIN_SCORE_SPAWN_GRACE_SEC)に確定する。"""
        now = self._now or 0.0
        scores = self._scores[who]
        if scores.settled(now, 0.0):
            self._close_chain_score(who, "次の組ぷよが出た")
            return
        scores.spawned(now, CHAIN_SCORE_SPAWN_GRACE_SEC)

    # ---- ゲームの点数表示 ----

    def _open_chain_score(self, why: str, who: str = "self") -> None:
        """who の盤面の連鎖の点数を数え始める(始まる前の合計が分かっている時だけ)。前に数えていた連鎖は確定する。"""
        if self._score_reader is None:
            return
        prev = self._scores[who].open(why)
        if prev is not None:
            self._finish_chain_score(who, prev, "次の連鎖が始まった")

    def _score_sides(self) -> tuple[str, ...]:
        return ("self", "enemy") if self.enemy_score else ("self",)

    def _update_score(self, t: float, frame_bgr: np.ndarray, players: dict, origin: tuple[int, int]) -> None:
        """盤面の下の点数表示を読み、連鎖の点数(始まる前と後の合計の差)を数える。自分の盤面と、片側だけを支援している時は
        相手の盤面も読む(相手の点数はパネルの相手の欄に出す)。"""
        if self._score_reader is None:
            return
        self._score_tick += 1
        sides = self._score_sides()
        for who in sides:
            if self._scores[who].settled(t, CHAIN_SCORE_SETTLE_SEC):
                spawned = self._scores[who].chain is not None and self._scores[who].chain.close_at is not None
                self._close_chain_score(who, "次の組ぷよが出た" if spawned else "連鎖の終わりから時間がたった")
        if self._score_tick % SCORE_READ_EVERY:
            return
        for who in sides:
            player = players.get(who)
            if player is None:
                continue
            reading = self._score_reader.read(frame_bgr, player.geometry(), origin)
            if reading is None:
                continue
            event, cs, prev = self._scores[who].feed(reading)
            if prev is not None:
                self._finish_chain_score(who, prev, "次の連鎖が始まった")
            label = "点数表示" if who == "self" else "相手の点数表示"
            if event and who == "enemy":
                self.trackers[who]._chain_scored_t = t
            if event == "step" and cs is not None and reading.step is not None:
                a, b = reading.step
                self._log(f"[{t:7.2f}s] {label}: {cs.steps}段目 {a}×{b}")
            elif event == "total" and cs is not None:
                exp = self.trackers[who].chain_expected
                missed = cs.add_missed_first_step(exp.step_totals) if exp is not None else 0
                if missed:
                    self._log(f"[{t:7.2f}s] {label}: 数え始める前に入っていた1段目の {missed}点を、連鎖の点数に戻す")
                self._log(f"[{t:7.2f}s] {label}: 合計 {reading.total:,}(連鎖の点数 ここまで {cs.actual:,}点・{cs.steps}段)")
                if who == "self":
                    self.trackers[who].note_chain_total(cs.actual, t)
                self._refine_chain(who)  # 先に逆算する(決まれば「ここまで」の点数に切り替えない)
                self._show_chain_score(who, cs, final=False)

    def _show_chain_score(self, who: str, cs: ChainCount, final: bool) -> None:
        """数えた連鎖の点数をパネルの who の欄に出す。連鎖中に再現を打ち切っていれば(点数が分からない)ここまでの点数を出す。
        終わったら(final)ゲームの点数表示の値に置き換え、FIRE_RESULT_HOLD_SEC の間出しておく。"""
        fire = self._self_fire if who == "self" else self._enemy_fire
        if fire is None:
            if not final:
                return
            fire = (cs.steps, 0, False)  # 段を観測で数えられなかった連鎖も、点数表示で確かめた点数は出す
        actual = cs.actual
        if final:
            # 段数は、合計が増えた回数(ゲームが段ごとに足す)。読めていなければ、観測・点数表示で数えた段と再現の多い方
            # (2026-12-12: 追跡が7連鎖を8段、6連鎖を5段と数えた)
            steps = cs.score_steps or max(fire[0], cs.steps, cs.replay_steps)
            fire = (steps, actual, False)
            end = self._fire_clock() + FIRE_RESULT_HOLD_SEC
            if who == "self":
                self._self_fire_end = end
            else:
                self._enemy_fire_end = end
        elif fire[2] and actual > 0 and (
            fire[1] == 0 or cs.live or actual > fire[1] or cs.score_steps > fire[0] or self._replay_missed(who, cs)
        ):
            # 再現が無い・打ち切った・外れていた(ゲームの点数か段数が再現を超えた)連鎖: 点数表示で数えた「ここまで」の
            # 点数と段数を出し、以後も点数表示で更新する(2026-12-12: 再現 1連鎖 40点の連鎖が7連鎖だった)
            cs.live = True
            fire = (cs.score_steps or max(fire[0], cs.steps), actual, True)
        else:
            return
        if who == "self":
            self._self_fire = fire
        else:
            self._enemy_fire = fire
        self._on_fire_changed(who)

    def _replay_missed(self, who: str, cs: ChainCount) -> bool:
        """ゲームの点数が、再現した連鎖のどの段の合計とも合わないことが2段続いたか(再現が外れていて、逆算でも決まらない)。
        1段目の食い違いでは変えない: 次の段までに逆算(_refine_chain)で決まることが多く、値が何度も変わるのを避ける。
        途中で区切られた連鎖の続きは、再現が続きの段だけなので比べない。"""
        exp = self.trackers[who].chain_expected
        if exp is None or not exp.step_totals or cs.resumed or cs.replay is not None:
            return False
        return len(cs.totals) >= 2 and not any(totals_fit(exp.step_totals, [t]) for t in cs.totals[-2:])

    def _refine_chain(self, who: str) -> None:
        """連鎖中に見えた盤面とゲームの点数から連鎖全体を逆算し、決まったら最後までの連鎖数・点数を出す。
        出している再現がゲームの点数と合っている間は、連鎖数を減らさない(2026-12-26: 正しい 8連鎖 23,440点を、途中で
        1連鎖 100点と出してから戻した)。追跡の再現は置き換わっているので、合わなくなったらそれを出す。
        連鎖数が同じまま点数が下がる時と、始めの再現に戻る時は、すぐに出す(過去の記録では、元の値の方が正しかった例は無い。
        2026-12-30: 正しい 10連鎖に戻ったのに、誤った 11連鎖を約10秒出し続けた)。"""
        tr = self.trackers[who]
        cs = self._scores[who].chain
        fire = self._self_fire if who == "self" else self._enemy_fire
        if not tr.chain_active or fire is None or not fire[2]:
            return
        if cs is not None and (cs.resumed or cs.replay is not None):
            return  # 途中で区切られた連鎖の続き・終わりを見た連鎖の値は、連鎖全体の値を別に持っている
        totals = list(cs.totals) if cs is not None else []
        shown = self._kept_replay[who] or tr.chain_expected
        changed = tr.refine_chain(totals)
        exp = tr.chain_expected
        if exp is None or not (changed or self._kept_replay[who] is not None):
            return
        first = self._first_replay[who]
        back = first is not None and (exp.steps, exp.score) == (first.steps, first.score)
        keep = (shown is not None and exp.steps < shown.steps and not back and shown.score == fire[1] and not (cs is not None and cs.live)
                and totals_fit(shown.step_totals, totals))
        self._kept_replay[who] = shown if keep else None
        if keep:
            if changed:
                self._log(f"[{self._now or 0.0:7.2f}s] {who:5s} 逆算は {exp.steps}連鎖 {exp.score:,}点"
                          f"(表示は点数と合っている {fire[0]}連鎖 {fire[1]:,}点のまま)")
            return
        if not changed and not totals_fit(exp.step_totals, totals):
            return  # 逆算の答えもゲームの点数と合わない。「ここまで」の点数への切り替え(_replay_missed)に任せる
        self._log(f"[{self._now or 0.0:7.2f}s] {who:5s} 連鎖を逆算: {fire[0]}連鎖 {fire[1]:,}点 → {exp.steps}連鎖 {exp.score:,}点"
                  f"(見えた盤面 {len(tr.chain_seen)}枚・点数 {len(cs.totals) if cs is not None else 0}段)")
        if cs is not None:
            cs.live = False  # 「ここまで」の点数をやめて、決まった値を出す
        fixed = (exp.steps, exp.score, True)
        if fixed == fire:
            return
        if who == "self":
            self._self_fire = fixed
        else:
            self._enemy_fire = fixed
        self._on_fire_changed(who)

    def _close_chain_score(self, who: str, why: str) -> None:
        """who の盤面で数えていた連鎖の点数を確定してログとパネルに出す。"""
        cs = self._scores[who].take()
        if cs is not None:
            self._finish_chain_score(who, cs, why)

    def _finish_chain_score(self, who: str, cs: ChainCount, why: str) -> None:
        unread = cs.add_unread_last_step()
        actual = cs.actual
        if actual <= 0:
            return
        tr = self.trackers[who]
        # 再現は連鎖の終わりを最初に見た時の値(確定する時には追跡が次の連鎖に移っていることがある)
        steps, score = cs.replay if cs.replay is not None else (tr.chain_steps, tr.chain_score)
        replay = f"{steps}連鎖 {score:,}点" if score > 0 else f"{steps}連鎖(点数は再現できず)"
        if cs.all_clear and score > 0:
            score += ALL_CLEAR_SCORE
            replay += f" + 全消し {ALL_CLEAR_SCORE:,}点"
        if cs.replay is not None and cs.replay_steps != cs.replay[0]:
            replay += f"(再現の後の続き {cs.cont_steps}段を足して {cs.replay_steps}連鎖)"
        label = "連鎖の点数" if who == "self" else "相手の連鎖の点数"
        self._log(f"           {label}(ゲームの点数表示): {cs.score_steps}連鎖 {actual:,}点(段の表示 {cs.steps}回) / 再現 {replay}"
                  + (f" 差 {score - actual:+,}点" if score > 0 else "") + ("・最後の段の合計を読む前なので、段の表示の点を足した" if unread else "") + f"(確定: {why})")
        self._show_chain_score(who, cs, final=True)

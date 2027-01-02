"""1つの盤面の点数欄の読みから、連鎖の点数(始まる前と後の合計の差)を数える。

ゲームの点数表示(盤面の下の8桁。vision/score_reader.py)は、ふだんは合計を出し、連鎖の各段では「消した個数×10 × 倍率」
(例: 40×8)を出したあと合計が増える。連鎖が始まる前と終わった後の合計の差が、そのまま連鎖の点数になる。

自分の盤面と相手の盤面で同じ数え方をするので、盤面ごとに1つ作る(worker.py)。表示とログは呼び出し側が行う。
片側だけを支援している時は、相手の盤面の点数欄も読む。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .engine.chain_infer import ALL_CLEAR_SCORE
from .vision.score_reader import ScoreReading

# 合計は2回続けて同じ値を読んだら採用する(数字が切り替わる途中のフレームを読まない)
SCORE_STABLE_READS = 2
# 連鎖の1段で入るいちばん小さい点(4個×10点×倍率1)。これ未満の増加(下キーの点)は段に数えない
MIN_STEP_SCORE = 40


@dataclass
class ChainCount:
    """数えている連鎖。base は始まる前の合計、now は今の合計、steps は「a×b」の表示の回数、ended_at は連鎖が終わった時刻。"""

    base: int
    now: int
    why: str
    steps: int = 0
    ended_at: float | None = None
    live: bool = False  # 再現が無い連鎖で、点数表示で数えた「ここまで」の点数を出している
    # 連鎖の終わりを最初に見た時の再現 (連鎖数, 点数)。追跡が連鎖を途中で区切って続きを別の連鎖として数えても、最初の値を残す
    replay: tuple[int, int] | None = None
    # 次の組ぷよが出た後に確定する時刻。出現は連鎖が終わった証拠なので、この後に始まる連鎖は続きにしない
    close_at: float | None = None
    all_clear: bool = False  # この連鎖で全消しを取った(ゲームは全消しの点を合計に足す。再現の点数には入っていない)
    resumed: bool = False  # 終わりを見た後に続きとして数え直している(続きの終わりで cont_steps に段数を足す)
    cont_steps: int = 0  # 追跡が区切った続きの連鎖で数えた段数の合計
    # 合計が MIN_STEP_SCORE 以上増えた回数。ゲームは連鎖の1段ごとに1回合計を増やすので、これが連鎖数になる
    # (全消しの点は最後の段と一緒に入る)。過去の試合の 492 連鎖で再現が当たっていた連鎖数とすべて一致した(2026-12-12)
    score_steps: int = 0
    totals: list[int] = field(default_factory=list)  # 段ごとの、連鎖の点数の合計(合計が増えるたびに1つ)
    shown_gain: int = 0  # 「a×b」を出した後、まだ合計に入ったのを読んでいない段の点
    gain_before: int = 0  # 数え始める前に、合計が最後に増えた点。始まりに気づくのが遅れると、1段目の点が入っている

    @property
    def actual(self) -> int:
        """連鎖の点数。連鎖の点は10点単位なので、1の位(終わった後に入った次の組ぷよの下キーの点など)は数えない
        (2026-12-12: 6連鎖 9,180点を 9,181点と数えた)。"""
        diff = self.now - self.base
        return diff - diff % 10

    @property
    def replay_steps(self) -> int:
        """連鎖全体の段数(再現から)。追跡が連鎖を途中で区切った時、ゲームの点数が最初の再現の点数を超えていれば、
        続きの段は再現の後の段なので足す(2026-12-11: 再現 5連鎖 6,020点の後に6段目があり、11,960点だった)。
        超えていなければ続きは再現に入っている段(2026-11-23: 再現 8連鎖 21,260点の8段目を区切った)。"""
        if self.replay is None:
            return 0
        steps, score = self.replay
        if self.cont_steps and score > 0 and self.actual > score:
            return steps + self.cont_steps
        return steps

    def add_unread_last_step(self) -> bool:
        """最後の段の「a×b」を読んだのに、合計が増えるのを読む前に確定する時、その段の点を足す。足したら True。
        再現の連鎖数・点数と、足した後がちょうど合う時だけ足す。
        (2027-01-01: 正しい 3連鎖 1,000点と全消しを、次の組ぷよが出た時に 2連鎖 360点と確定した)"""
        if self.replay is None or self.cont_steps or not self.shown_gain:
            return False
        if self.replay != (self.score_steps + 1, self.actual + self.shown_gain):
            return False
        self.now += self.shown_gain + (ALL_CLEAR_SCORE if self.all_clear else 0)
        self.shown_gain = 0
        self.score_steps += 1
        self.totals.append(self.actual)
        return True

    def add_missed_first_step(self, step_totals: tuple[int, ...]) -> int:
        """1段目の点が「始まる前の合計」に入っていたら、連鎖の点数に戻す。戻した点を返す(戻さなければ 0)。

        step_totals は再現の段ごとの合計。1段目が消えた後に連鎖に気づくと、どの段の合計も1段目の点だけ少なくなる
        (2027-01-01: 正しい 12連鎖 74,060点を外れとし、11連鎖 74,020点と数えた)。最初に読んだ合計が再現の2段目とちょうど
        合い、数え始める前に1段目の点が合計に入ったのを見ている時だけ直す。"""
        if len(self.totals) != 1 or len(step_totals) < 2 or self.resumed or self.replay is not None:
            return 0
        first, seen = step_totals[0], self.totals[0]
        if seen in step_totals or seen + first not in (step_totals[1], step_totals[1] + (ALL_CLEAR_SCORE if len(step_totals) == 2 else 0)):
            return 0
        if not first <= self.gain_before < first + MIN_STEP_SCORE:  # 前の手の下キーの点と一緒に入ることがある
            return 0
        self.base -= first
        self.totals = [first, seen + first]
        self.score_steps += 1
        return first


class ChainScoreCounter:
    """1つの盤面の点数欄の読みを受け取り、合計と、数えている連鎖の点数を持つ。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.total: int | None = None  # 採用した合計(SCORE_STABLE_READS 回続けて同じ値を読んだもの)
        self._candidate: tuple[int, int] | None = None  # (読んだ合計, 続けて読んだ回数)
        self._gain = 0  # 合計が最後に増えた点
        self._last_step: tuple[int, int] | None = None  # 直前に読んだ連鎖の段の「a×b」(同じ表示を何度も数えない)
        self.chain: ChainCount | None = None

    @property
    def counting(self) -> bool:
        """連鎖の途中(終わりをまだ見ていない)を数えているか。"""
        return self.chain is not None and self.chain.ended_at is None

    def open(self, why: str) -> ChainCount | None:
        """連鎖を数え始める(始まる前の合計が分かっている時だけ)。前に数えていた連鎖があれば、それを返す(呼び出し側が確定する)。

        連鎖の終わりを見た後、まだ確定していない(次の組ぷよが出ていない・時間もたっていない)連鎖があれば、新しくは数えず
        その続きとして数える。新しい連鎖は組ぷよを置かないと始まらない。次の組ぷよが出た後(spawned)なら続きにしない。"""
        if self.chain is not None and self.chain.ended_at is not None and self.chain.close_at is None:
            self.chain.ended_at = None
            self.chain.resumed = True
            return None
        if self.total is None or self.counting:
            return None
        prev = self.take()
        self.chain = ChainCount(base=self.total, now=self.total, why=why, gain_before=self._gain)
        return prev

    def end(self, t: float, replay: tuple[int, int] | None = None) -> None:
        """連鎖の終わりを見た。この後も少しの間は合計の増加を数える(settled で確定する)。replay は追跡の再現 (連鎖数, 点数)。
        次の組ぷよの出現で先に終わりにしていても(spawned)、再現はここで受け取る。"""
        if self.chain is None:
            return
        if self.chain.ended_at is None:
            self.chain.ended_at = t
        if self.chain.replay is None and replay is not None:
            self.chain.replay = replay
        elif self.chain.resumed and replay is not None:
            # 続きの連鎖の終わり: 続きで数えた段数を足しておく(replay_steps)
            self.chain.cont_steps += replay[0]
            self.chain.resumed = False

    def spawned(self, t: float, grace_sec: float) -> None:
        """次の組ぷよが出た: 数えていた連鎖は終わっている。grace_sec 後に確定する(settled が真になる)。
        連鎖の終わりと次の組ぷよの出現は同じ観測で見えることがあり、出現を先に受けると終わりの時刻が無く確定できなかった。
        その間に次の組ぷよの下キーの点や次の連鎖を、前の連鎖に足していた(2026-12-06)。
        合計は出現より前に増え、下キーの点は出現の 0.3〜0.6 秒後に入る(実測)ので、grace_sec はその間に取る。
        再現 (連鎖数, 点数) はここでは受け取らない: 連鎖の終わりの前の追跡は、前の連鎖の点数を持ったままのことがある
        (2026-12-06: 1連鎖 40点を「再現 2連鎖 10,900点」と比べた)。連鎖の終わり(end)で受け取る。"""
        if self.chain is None:
            return
        self.end(t)
        if self.chain.close_at is None:
            self.chain.close_at = t + grace_sec

    def settled(self, t: float, settle_sec: float) -> bool:
        """連鎖の終わりから settle_sec たったか(次の組ぷよが出ていれば、確定する時刻を過ぎて、追跡の再現を受け取ったか)。"""
        if self.chain is None or self.chain.ended_at is None:
            return False
        if self.chain.close_at is not None and t >= self.chain.close_at and self.chain.replay is not None:
            return True
        return t - self.chain.ended_at >= settle_sec

    def take(self) -> ChainCount | None:
        """数えていた連鎖を取り出す(以後は数えない)。"""
        chain, self.chain = self.chain, None
        return chain

    def feed(self, reading: ScoreReading) -> tuple[str, ChainCount | None, ChainCount | None]:
        """読みを1つ受け取る。返り値は (何が起きたか, 数えている連鎖, 新しく数え始めたので取り出した前の連鎖)。何が起きたか:
        - "step": 連鎖の段を1つ数えた(数えていなければ、ここで数え始める)
        - "total": 数えている連鎖の合計が増えた
        - "": 何も変わらない"""
        if reading.step is not None:
            if reading.step == self._last_step:
                return "", self.chain, None
            self._last_step = reading.step
            # 数えていなければ数え始める(終わりを見た後の段の表示は、同じ連鎖の続きとして数える)
            prev = self.open("点数表示に連鎖の段が出た") if not self.counting else None
            if self.chain is None:
                return "", None, prev
            self.chain.steps += 1
            self.chain.shown_gain = reading.step[0] * reading.step[1]
            return "step", self.chain, prev
        self._last_step = None
        cand = self._candidate
        self._candidate = (reading.total, cand[1] + 1) if cand is not None and cand[0] == reading.total else (reading.total, 1)
        if self._candidate[1] < SCORE_STABLE_READS or reading.total == self.total:
            return "", self.chain, None
        self._gain = reading.total - self.total if self.total is not None else 0
        self.total = reading.total
        if self.chain is not None and reading.total >= self.chain.now:
            if reading.total - self.chain.now >= MIN_STEP_SCORE:
                self.chain.score_steps += 1
                self.chain.shown_gain = 0
                self.chain.now = reading.total
                self.chain.totals.append(self.chain.actual)
            self.chain.now = reading.total
            return "total", self.chain, None
        return "", self.chain, None

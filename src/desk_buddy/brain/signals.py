"""desk-buddy Brain 層: 活動シグナル計算。

Windows の `GetLastInputInfo` は「最後の入力からの経過ミリ秒」しか返さないため、
呼び出し側（センサー層）が2秒ポーリングで「経過 < 2000ms か」を判定し、
2秒バケットの「入力あり/なし」二値系列としてこのモジュールに渡す想定である。
キー入力の内容（何を打ったか）は一切扱わない。

このモジュールはネットワーク通信を一切行わない（LLM 呼び出し禁止の対象外だが、
念のため他の依存も持たない純粋なローカル計算のみ）。

閾値はすべて仮置きであり、後から実測で調整する前提で `Thresholds` に集約している。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Thresholds:
    """状態判定・スコア計算に使う閾値・定数。

    すべて仮置き。実測データが溜まったらここだけを調整すればよい
    （判定式本体にマジックナンバーを埋め込まないこと）。
    """

    #: FLOW と判定する flow_score の下限
    flow_score_min: float = 0.45
    #: STUCK と判定する active_ratio の下限（この値以上）
    stuck_active_ratio_min: float = 0.25
    #: STUCK と判定する active_ratio の上限（この値以下）
    stuck_active_ratio_max: float = 0.7
    #: STUCK と判定する switches の下限（この値以上）
    stuck_switches_min: int = 6
    #: IDLE と判定する active_ratio の上限（この値未満）
    idle_active_ratio_max: float = 0.05
    #: 状態判定を行うために最低限必要なバケット数（未満なら NORMAL 固定）
    min_buckets_for_state: int = 10
    #: flow_score 計算式における switches の除数（switches / この値）
    flow_switches_divisor: float = 3.0


@dataclass(frozen=True)
class Signals:
    """ある時点における直近5分窓の活動シグナルのスナップショット。"""

    ts: int
    active_ratio: float
    switches: int
    saves: int
    flow_score: float
    state: str  # "FLOW" | "STUCK" | "IDLE" | "NORMAL"


@dataclass(frozen=True)
class _Bucket:
    """2秒バケット1個分の観測。"""

    ts: float
    had_input: bool
    app_changed: bool
    saved: bool


class SignalWindow:
    """直近 `window_s` 秒を `bucket_s` 秒粒度のバケット列として保持し、
    活動シグナル（`Signals`）を算出するスライディングウィンドウ。

    バケットは `deque(maxlen=...)` で保持してメモリの上限を決めるが、
    **窓に入るかどうかは件数ではなく時刻で判定する**。件数だけで判定すると、
    ノートPCをスリープして数時間後に復帰したとき、スリープ前のバケットが
    「直近 5 分」として扱われ、閉じる直前の状態（例: STUCK）のまま声をかけてしまう。
    """

    def __init__(
        self,
        bucket_s: float = 2.0,
        window_s: float = 300.0,
        thresholds: Thresholds | None = None,
    ) -> None:
        self._bucket_s = bucket_s
        self._window_s = window_s
        self._thresholds = thresholds if thresholds is not None else Thresholds()

        max_buckets = max(1, round(window_s / bucket_s))
        self._buckets: deque[_Bucket] = deque(maxlen=max_buckets)

    @property
    def thresholds(self) -> Thresholds:
        """現在適用中の閾値セット。"""
        return self._thresholds

    def add(self, ts: float, *, had_input: bool, app_changed: bool, saved: bool) -> None:
        """1バケット分の観測を追加する。`ts`（unix 秒）は窓の判定に使う。"""
        self._buckets.append(
            _Bucket(ts=float(ts), had_input=had_input, app_changed=app_changed, saved=saved)
        )

    def snapshot(self, ts: float) -> Signals:
        """`ts` から見て直近 `window_s` 秒以内のバケットだけで `Signals` を計算する。

        起動直後でバケットが窓（150個）を満たしていない場合、
        `active_ratio` の分母は窓内に実際にあるバケット数を使う
        （150 固定にすると起動直後が必ず低く出て IDLE 誤判定になるため）。
        ただしバケット数が `thresholds.min_buckets_for_state` 未満のときは
        判定材料が足りないため `state` は "NORMAL" に固定する。
        スリープ明けで窓内にバケットが無い場合も、これにより "NORMAL" になる。
        """
        th = self._thresholds
        horizon = ts - self._window_s
        recent = [b for b in self._buckets if b.ts >= horizon]
        n = len(recent)

        if n == 0:
            return Signals(
                ts=int(ts),
                active_ratio=0.0,
                switches=0,
                saves=0,
                flow_score=0.0,
                state="NORMAL",
            )

        active_count = sum(1 for b in recent if b.had_input)
        switches = sum(1 for b in recent if b.app_changed)
        saves = sum(1 for b in recent if b.saved)

        active_ratio = active_count / n
        flow_score = active_ratio * (1.0 / (1.0 + switches / th.flow_switches_divisor))

        state = self._decide_state(
            n=n, active_ratio=active_ratio, switches=switches, saves=saves,
            flow_score=flow_score, th=th,
        )

        return Signals(
            ts=int(ts),
            active_ratio=active_ratio,
            switches=switches,
            saves=saves,
            flow_score=flow_score,
            state=state,
        )

    @staticmethod
    def _decide_state(
        *,
        n: int,
        active_ratio: float,
        switches: int,
        saves: int,
        flow_score: float,
        th: Thresholds,
    ) -> str:
        """状態を判定する。優先順位は IDLE > FLOW > STUCK > NORMAL。"""
        if n < th.min_buckets_for_state:
            return "NORMAL"
        if active_ratio < th.idle_active_ratio_max:
            return "IDLE"
        if flow_score >= th.flow_score_min:
            return "FLOW"
        if (
            th.stuck_active_ratio_min <= active_ratio <= th.stuck_active_ratio_max
            and switches >= th.stuck_switches_min
            and saves == 0
        ):
            return "STUCK"
        return "NORMAL"

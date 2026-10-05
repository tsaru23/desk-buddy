"""Presence 層の状態機械。

優先度付きの状態遷移を扱う。状態は「基底状態」(base) と「一時状態」(temp) の
2 種類に分かれる。

- 基底状態: `blind` / `sleeping` / `focus` / `idle`。外部から明示的に更新するまで
  維持される、いわば「いま何をしているか」の土台。
- 一時状態: `talking` / `thinking` / `alert` / `happy`。TTL (生存時間) 付きで
  積まれ、期限切れになると自動的に消える一時的な演出状態。

実効状態 (`current` / `tick()` の戻り値) は、そのとき成立している基底状態と
一時状態すべての中から **優先度が最大のもの** を選んで決まる。優先度が同値に
なることはない (下表参照) ため、同時成立時の勝敗は一意に定まる。

| 状態        | 優先度 | 種別   |
|-------------|--------|--------|
| blind       | 100    | 基底   |
| sleeping    | 80     | 基底   |
| talking     | 70     | 一時   |
| thinking    | 60     | 一時   |
| alert       | 55     | 一時   |
| happy       | 50     | 一時   |
| focus       | 30     | 基底   |
| idle        | 10     | 基底   |

一時状態が TTL 切れで消えたときに戻る先は、**積んだ時点の基底状態ではなく
その時点で成立している基底状態** である。`set_base()` を挟んで基底を変えて
いれば、TTL 切れ後は新しい基底に戻る。
"""

from __future__ import annotations

import random
import time
from typing import Callable, Dict, Optional

__all__ = [
    "StateMachine",
    "BASE_STATES",
    "TEMP_STATES",
    "PRIORITY",
    "WALK_INTERVAL_MIN_S",
    "WALK_INTERVAL_MAX_S",
]

# 優先度テーブル (数値が大きいほど勝つ)。
PRIORITY: Dict[str, int] = {
    "blind": 100,
    "sleeping": 80,
    "talking": 70,
    "thinking": 60,
    "alert": 55,
    "happy": 50,
    "focus": 30,
    "idle": 10,
}

BASE_STATES = frozenset({"blind", "sleeping", "focus", "idle"})
TEMP_STATES = frozenset({"talking", "thinking", "alert", "happy"})

# idle のサブ挙動 `walking` の発火間隔 (秒)。30〜120 秒に一度、ランダムに歩く。
WALK_INTERVAL_MIN_S = 30.0
WALK_INTERVAL_MAX_S = 120.0

_DEFAULT_BASE = "idle"


class StateMachine:
    """優先度付き状態機械。

    Parameters
    ----------
    clock:
        現在時刻(秒)を返す呼び出し可能オブジェクト。`push_temp()` は TTL の
        起点としてこれを使う。既定は `time.monotonic`。テストで時刻を制御
        したい場合にのみ差し替える。
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None) -> None:
        self._clock: Callable[[], float] = clock or time.monotonic
        self._base: str = _DEFAULT_BASE
        # state -> 失効時刻 (self._clock() の単位系)
        self._temps: Dict[str, float] = {}
        self._current: str = self._base

        now = self._clock()
        self._last_walk_at: float = now
        self._next_walk_interval: float = self._random_walk_interval()

    # -- 基底状態 ---------------------------------------------------
    def set_base(self, state: str) -> None:
        """基底状態を更新する。

        `state` が基底状態のカタログに含まれない場合(一時状態名を渡した
        場合を含む)は `ValueError` を送出する。
        """
        if state not in BASE_STATES:
            raise ValueError(
                f"'{state}' は基底状態ではありません。"
                f"基底状態として渡せるのは {sorted(BASE_STATES)} のいずれかです。"
            )
        self._base = state

    # -- 一時状態 ---------------------------------------------------
    def push_temp(self, state: str, ttl_s: float) -> None:
        """一時状態を積む。

        `state` が一時状態のカタログに含まれない場合(基底状態名を渡した
        場合を含む)は `ValueError` を送出する。同じ状態を再度積んだ場合は
        TTL を上書きする(延長/短縮どちらもあり得る)。
        """
        if state not in TEMP_STATES:
            raise ValueError(
                f"'{state}' は一時状態ではありません。"
                f"一時状態として渡せるのは {sorted(TEMP_STATES)} のいずれかです。"
            )
        if ttl_s <= 0:
            raise ValueError("ttl_s は正の値である必要があります。")
        self._temps[state] = self._clock() + ttl_s

    # -- 実効状態の算出 -----------------------------------------------
    def _effective(self, now: float) -> str:
        # 期限切れの一時状態を掃除する。
        expired = [s for s, expire_at in self._temps.items() if expire_at <= now]
        for s in expired:
            del self._temps[s]

        candidates = [self._base, *self._temps.keys()]
        return max(candidates, key=lambda s: PRIORITY[s])

    def tick(self, now: float) -> str:
        """TTL 切れの一時状態を掃除し、現在の実効状態を返す。"""
        self._current = self._effective(now)
        return self._current

    @property
    def current(self) -> str:
        """直近の `tick()` (または初期値)時点の実効状態。"""
        return self._current

    @property
    def base(self) -> str:
        """現在の基底状態。"""
        return self._base

    # -- walking サブ挙動 ---------------------------------------------
    def _random_walk_interval(self) -> float:
        return random.uniform(WALK_INTERVAL_MIN_S, WALK_INTERVAL_MAX_S)

    def should_walk(self, now: float) -> bool:
        """いま「歩く」べきタイミングかどうかを判定する。

        実効状態が `idle` のときだけ真になり得る。前回歩いてから
        30〜120 秒(ランダム)経過するたびに一度だけ真を返す。
        """
        if self._effective(now) != "idle":
            return False
        if now - self._last_walk_at >= self._next_walk_interval:
            self._last_walk_at = now
            self._next_walk_interval = self._random_walk_interval()
            return True
        return False

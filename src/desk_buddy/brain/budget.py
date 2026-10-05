"""うるささ制御の土台: 1日あたりの割り込み予算。

このモジュールが担うのは「発火してよいか」の判断材料であって、
個々のトリガー条件の評価は `brain.triggers` 側が行う。

設計方針（DESIGN.md 参照）:
- 割り込み予算は 1 日あたりの上限を優先度別に食い分ける。P0 は「自分が
  待たせている通知」なので予算を消費しない。P2 は残数に余裕があるときだけ
  発火させ、P1 に予算を残す。
- クールダウンはトリガーごとの基準値（`TriggerDef.base_cd_s`）で固定。
  利用者の方針として「反応が無いことを無視とは捉えない」ため、無反応に
  よるクールダウンの延長や自動無効化は行わない（このモジュールにも
  そのロジックは存在しない）。
"""

from __future__ import annotations

import time
from typing import Callable

#: 優先度ごとの割り込み予算の消費有無・下限を判定するための定数。
_P2_MIN_REMAINING = 3


class InterruptBudget:
    """1 日あたりの割り込み回数を優先度別のルールで管理する。

    - P0: 予算を消費せず、常に発火可能（自分が待たせている通知のため）
    - P1: 残っている限り発火可能
    - P2: 残り `_P2_MIN_REMAINING`（既定 3）以上のときだけ発火可能
    - ローカル時刻の 0:00 を跨ぐと自動的にリセットされる
    """

    def __init__(self, per_day: int = 8, clock: Callable[[], float] = time.time) -> None:
        self._per_day = per_day
        self._clock = clock
        self._used = 0
        self._day_key = self._current_day_key()

    def _current_day_key(self) -> tuple[int, int, int]:
        """`clock()` が返す unix time をローカル時刻の年月日に変換する。"""
        lt = time.localtime(self._clock())
        return (lt.tm_year, lt.tm_mon, lt.tm_mday)

    def _maybe_reset(self) -> None:
        today = self._current_day_key()
        if today != self._day_key:
            self._day_key = today
            self._used = 0

    def can_fire(self, priority: str) -> bool:
        """この優先度のナッジが今、予算的に発火してよいかを判定する。"""
        self._maybe_reset()
        if priority == "P0":
            return True
        remaining = self._per_day - self._used
        if priority == "P2":
            return remaining >= _P2_MIN_REMAINING
        # P1（およびその他未知の優先度は安全側で P1 相当に倒す）
        return remaining > 0

    def consume(self, priority: str) -> None:
        """発火を予算に計上する。P0 は消費しない。"""
        self._maybe_reset()
        if priority == "P0":
            return
        self._used += 1

    def remaining(self) -> int:
        """当日の残り予算数を返す（負にはならない）。"""
        self._maybe_reset()
        return max(0, self._per_day - self._used)

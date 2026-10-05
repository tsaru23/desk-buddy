"""brain.budget の単体テスト。"""

from __future__ import annotations

import time

from desk_buddy.brain.budget import InterruptBudget

# ----------------------------------------------------------------------
# InterruptBudget
# ----------------------------------------------------------------------


def test_p0_never_consumes_budget() -> None:
    clock = _FakeClock(1_700_000_000.0)
    budget = InterruptBudget(per_day=8, clock=clock)
    for _ in range(20):
        assert budget.can_fire("P0") is True
        budget.consume("P0")
    assert budget.remaining() == 8


def test_p2_requires_remaining_at_least_three() -> None:
    clock = _FakeClock(1_700_000_000.0)
    budget = InterruptBudget(per_day=8, clock=clock)
    # 残り8 -> 5回消費して残り3にする
    for _ in range(5):
        assert budget.can_fire("P1") is True
        budget.consume("P1")
    assert budget.remaining() == 3
    assert budget.can_fire("P2") is True  # 残り3はOK

    budget.consume("P1")
    assert budget.remaining() == 2
    assert budget.can_fire("P2") is False  # 残り2はNG


def test_p1_fires_with_one_remaining() -> None:
    clock = _FakeClock(1_700_000_000.0)
    budget = InterruptBudget(per_day=8, clock=clock)
    for _ in range(7):
        budget.consume("P1")
    assert budget.remaining() == 1
    assert budget.can_fire("P1") is True


def test_p1_exhausted_when_zero_remaining() -> None:
    clock = _FakeClock(1_700_000_000.0)
    budget = InterruptBudget(per_day=8, clock=clock)
    for _ in range(8):
        budget.consume("P1")
    assert budget.remaining() == 0
    assert budget.can_fire("P1") is False


def test_budget_resets_at_local_midnight() -> None:
    # 23:59:00 と 00:01:00（翌日）になるように、ローカルの真夜中を跨ぐ時刻を作る。
    today = time.localtime(time.time())
    before_midnight = time.mktime(
        (today.tm_year, today.tm_mon, today.tm_mday, 23, 59, 0, 0, 0, -1)
    )
    clock = _FakeClock(before_midnight)
    budget = InterruptBudget(per_day=8, clock=clock)
    for _ in range(8):
        budget.consume("P1")
    assert budget.remaining() == 0

    clock.value = before_midnight + 120  # 2分後 = 日付が変わっている
    assert budget.remaining() == 8
    assert budget.can_fire("P1") is True


class _FakeClock:
    """`time.time` 互換の差し替え可能クロック。"""

    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

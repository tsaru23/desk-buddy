"""brain.triggers（NudgeEngine / TriggerDef / Context）の単体テスト。"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from desk_buddy.brain.budget import InterruptBudget
from desk_buddy.brain.triggers import DEFAULT_TRIGGERS, Context, NudgeEngine
from desk_buddy.store import Store

#: 実行環境のタイムゾーンに関わらず、side_job_time(19:00±10分)・
#: late_night(0時台)の条件に偶然引っかからないよう、ローカル時刻の
#: 構成要素から明示的に「安全な平日昼間」の時刻を作る。
_SAFE_NOW: float = time.mktime((2030, 6, 15, 10, 0, 0, 0, 0, -1))


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(db_path=tmp_path / "desk-buddy.db")
    yield s
    s.close()


def _base_ctx(now: float, **overrides: object) -> Context:
    defaults: dict[str, object] = {
        "now": now,
        "signals": None,
        "blind": False,
        "observation_level": "META",
        "muted_until": 0.0,
        "quiet_hours": [],
        "stuck_since": None,
        "work_since": None,
        "idle_returned_from_s": None,
        "cc_permission_pending": False,
        "cc_idle_since": None,
        "test_fail_streak": 0,
        "resumed_project": None,
    }
    defaults.update(overrides)
    return Context(**defaults)  # type: ignore[arg-type]


def _make_engine(store: Store, per_day: int = 8) -> NudgeEngine:
    budget = InterruptBudget(per_day=per_day, clock=lambda: _SAFE_NOW)
    return NudgeEngine(store=store, budget=budget)


# ----------------------------------------------------------------------
# FLOW / blind の全停止
# ----------------------------------------------------------------------


def test_flow_blocks_p1_and_p2(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(
        now,
        signals=SimpleNamespace(state="FLOW"),
        stuck_since=now - 700,  # stuck_loop(P1) の条件は満たしている
    )
    assert engine.evaluate(ctx) is None


def test_flow_does_not_block_p0(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(
        now,
        signals=SimpleNamespace(state="FLOW"),
        cc_permission_pending=True,
    )
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "cc_permission"


def test_blind_blocks_p1_and_p2(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, blind=True, stuck_since=now - 700)
    assert engine.evaluate(ctx) is None


def test_blind_does_not_block_p0(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, blind=True, cc_permission_pending=True)
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "cc_permission"


def test_p0_fires_even_with_zero_budget(store: Store) -> None:
    engine = _make_engine(store, per_day=0)
    now = _SAFE_NOW
    ctx = _base_ctx(now, cc_permission_pending=True)
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "cc_permission"


def test_p1_suppressed_when_budget_exhausted(store: Store) -> None:
    engine = _make_engine(store, per_day=0)
    now = _SAFE_NOW
    ctx = _base_ctx(now, stuck_since=now - 700)
    assert engine.evaluate(ctx) is None


# ----------------------------------------------------------------------
# 同時成立: 優先度の高いものだけが1つ
# ----------------------------------------------------------------------


def test_only_highest_priority_fires_when_multiple_conditions_met(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    # stuck_loop(P1) と idle_return(P2) の条件を同時に満たす
    ctx = _base_ctx(
        now,
        stuck_since=now - 700,
        idle_returned_from_s=2000,
    )
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "stuck_loop"


def test_same_priority_tie_break_by_longer_base_cooldown(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    # stuck_loop(P1, cd=2700) と test_fail_streak(P1, cd=1800) の条件を同時に満たす
    ctx = _base_ctx(
        now,
        stuck_since=now - 700,
        test_fail_streak=5,
    )
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "stuck_loop"  # base_cd_s がより長い方


def test_only_one_nudge_returned_per_tick(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(
        now,
        stuck_since=now - 700,
        idle_returned_from_s=2000,
    )
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    # 選ばれなかった残りは DB に一切書かれない（見送った発火はログしない方針）。
    with store._lock:  # type: ignore[attr-defined]
        rows = store._conn.execute(  # type: ignore[attr-defined]
            "SELECT reaction FROM nudges ORDER BY id"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] is None  # 発火した1件（reaction は記録しないので NULL）


# ----------------------------------------------------------------------
# クールダウン・観測レベル・enabled ゲート
# ----------------------------------------------------------------------


def test_disabled_trigger_never_fires(store: Store) -> None:
    engine = _make_engine(store)
    store.upsert_trigger_state("stuck_loop", enabled=False)
    now = _SAFE_NOW
    ctx = _base_ctx(now, stuck_since=now - 700)
    assert engine.evaluate(ctx) is None


def test_observation_level_below_requirement_blocks_trigger(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, observation_level="OFF", stuck_since=now - 700)
    assert engine.evaluate(ctx) is None


def test_cooldown_blocks_immediate_refire(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, stuck_since=now - 700)
    first = engine.evaluate(ctx)
    assert first is not None

    # 直後にもう一度同じ条件で評価しても、クールダウン中なので発火しない
    ctx2 = _base_ctx(now + 1, stuck_since=now - 700)
    assert engine.evaluate(ctx2) is None


def test_quiet_hours_suppresses_p1_p2(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    lt = time.localtime(now)
    ctx = _base_ctx(
        now,
        quiet_hours=[(f"{lt.tm_hour:02d}:00", f"{(lt.tm_hour + 1) % 24:02d}:00")],
        stuck_since=now - 700,
    )
    assert engine.evaluate(ctx) is None


# ----------------------------------------------------------------------
# 見送った発火は DB に一切書かない
# ----------------------------------------------------------------------


def test_flow_suppression_over_many_ticks_writes_nothing_to_db(store: Store) -> None:
    """FLOW 中は何度評価しても nudges テーブルに1行も増えないこと。

    以前の `_record_suppressed` は見送るたびに1行書いており、
    実データで4.9日・267,232行にまで膨らんで DB を壊した原因になった。
    """
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(
        now,
        signals=SimpleNamespace(state="FLOW"),
        stuck_since=now - 700,
        idle_returned_from_s=2000,
        test_fail_streak=5,
    )
    for _ in range(100):
        assert engine.evaluate(ctx) is None

    with store._lock:  # type: ignore[attr-defined]
        count = store._conn.execute(  # type: ignore[attr-defined]
            "SELECT COUNT(*) FROM nudges"
        ).fetchone()[0]
    assert count == 0


def test_cooldown_over_many_ticks_keeps_only_the_fired_row(store: Store) -> None:
    """クールダウン中に何度評価しても、発火した1行以外は増えないこと。"""
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, stuck_since=now - 700)
    first = engine.evaluate(ctx)
    assert first is not None

    for i in range(100):
        ctx_i = _base_ctx(now + i + 1, stuck_since=now - 700)
        assert engine.evaluate(ctx_i) is None  # base_cd_s=2700 でまだクールダウン中

    with store._lock:  # type: ignore[attr-defined]
        count = store._conn.execute(  # type: ignore[attr-defined]
            "SELECT COUNT(*) FROM nudges"
        ).fetchone()[0]
    assert count == 1


# ----------------------------------------------------------------------
# 個人的なトリガーの削除
# ----------------------------------------------------------------------


def test_side_job_time_removed_from_default_triggers() -> None:
    ids = {t.id for t in DEFAULT_TRIGGERS}
    assert "side_job_time" not in ids


# ----------------------------------------------------------------------
# 休憩の声かけ（work_break）: FLOW 中でも出し、予算に数えない
# ----------------------------------------------------------------------


def test_work_break_fires_after_one_hour(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    nudge = engine.evaluate(_base_ctx(now, work_since=now - 3600))
    assert nudge is not None
    assert nudge.trigger_id == "work_break"


def test_work_break_waits_until_one_hour(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    assert engine.evaluate(_base_ctx(now, work_since=now - 3599)) is None


def test_work_break_passes_flow_gate(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    ctx = _base_ctx(now, signals=SimpleNamespace(state="FLOW"), work_since=now - 4000)
    nudge = engine.evaluate(ctx)
    assert nudge is not None
    assert nudge.trigger_id == "work_break"


def test_work_break_ignores_and_does_not_consume_budget(store: Store) -> None:
    budget = InterruptBudget(per_day=1, clock=lambda: _SAFE_NOW)
    engine = NudgeEngine(store=store, budget=budget)
    now = _SAFE_NOW
    assert engine.evaluate(_base_ctx(now, work_since=now - 4000)) is not None
    # 休憩の声かけで予算は減らないので、ほかの声かけはまだ出せる
    nudge = engine.evaluate(_base_ctx(now + 1, stuck_since=now - 700))
    assert nudge is not None
    assert nudge.trigger_id == "stuck_loop"


def test_work_break_still_respects_blind_and_quiet_hours(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    assert engine.evaluate(_base_ctx(now, blind=True, work_since=now - 4000)) is None
    lt = time.localtime(now)
    quiet = [(f"{lt.tm_hour:02d}:00", f"{(lt.tm_hour + 1) % 24:02d}:00")]
    assert engine.evaluate(_base_ctx(now, quiet_hours=quiet, work_since=now - 4000)) is None


def test_work_break_repeats_hourly_while_work_continues(store: Store) -> None:
    engine = _make_engine(store)
    now = _SAFE_NOW
    start = now - 3600
    assert engine.evaluate(_base_ctx(now, work_since=start)) is not None
    assert engine.evaluate(_base_ctx(now + 1800, work_since=start)) is None
    assert engine.evaluate(_base_ctx(now + 3600, work_since=start)) is not None

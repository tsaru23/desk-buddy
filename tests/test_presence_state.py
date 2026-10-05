"""presence.state.StateMachine のユニットテスト。

tkinter / Pillow を一切使わないので、GUI 環境が無くても pytest 単体で実行できる。
"""

from __future__ import annotations

import pytest

from desk_buddy.presence.state import BASE_STATES, PRIORITY, TEMP_STATES, StateMachine


def make_clock(start: float = 0.0):
    """テスト用の可変クロック。`clock.now` を書き換えて時刻を進める。"""

    class _Clock:
        def __init__(self, now: float) -> None:
            self.now = now

        def __call__(self) -> float:
            return self.now

    return _Clock(start)


# -- 基本の優先度確認 -----------------------------------------------------
def test_priority_table_matches_spec():
    assert PRIORITY == {
        "blind": 100,
        "sleeping": 80,
        "talking": 70,
        "thinking": 60,
        "alert": 55,
        "happy": 50,
        "focus": 30,
        "idle": 10,
    }
    assert BASE_STATES == frozenset({"blind", "sleeping", "focus", "idle"})
    assert TEMP_STATES == frozenset({"talking", "thinking", "alert", "happy"})


def test_default_state_is_idle():
    sm = StateMachine()
    assert sm.current == "idle"
    assert sm.base == "idle"


# -- 基底/一時の取り違えはエラー ------------------------------------------
def test_set_base_rejects_temp_state_name():
    sm = StateMachine()
    with pytest.raises(ValueError):
        sm.set_base("talking")


def test_set_base_rejects_unknown_state_name():
    sm = StateMachine()
    with pytest.raises(ValueError):
        sm.set_base("nonexistent")


def test_push_temp_rejects_base_state_name():
    sm = StateMachine()
    with pytest.raises(ValueError):
        sm.push_temp("idle", ttl_s=1.0)


def test_push_temp_rejects_unknown_state_name():
    sm = StateMachine()
    with pytest.raises(ValueError):
        sm.push_temp("nonexistent", ttl_s=1.0)


def test_push_temp_rejects_non_positive_ttl():
    sm = StateMachine()
    with pytest.raises(ValueError):
        sm.push_temp("happy", ttl_s=0)
    with pytest.raises(ValueError):
        sm.push_temp("happy", ttl_s=-1.0)


# -- 優先度どおりに実効状態が決まる ----------------------------------------
def test_priority_order_base_vs_base():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)

    sm.set_base("focus")
    assert sm.tick(clock.now) == "focus"

    sm.set_base("sleeping")
    assert sm.tick(clock.now) == "sleeping"

    sm.set_base("idle")
    assert sm.tick(clock.now) == "idle"


def test_priority_order_temp_beats_lower_base_and_temp():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("idle")

    sm.push_temp("happy", ttl_s=10.0)
    assert sm.tick(clock.now) == "happy"  # happy(50) > idle(10)

    sm.push_temp("alert", ttl_s=10.0)
    assert sm.tick(clock.now) == "alert"  # alert(55) > happy(50)

    sm.push_temp("thinking", ttl_s=10.0)
    assert sm.tick(clock.now) == "thinking"  # thinking(60) > alert(55)

    sm.push_temp("talking", ttl_s=10.0)
    assert sm.tick(clock.now) == "talking"  # talking(70) > thinking(60)


def test_blind_beats_everything_even_sleeping_base():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("sleeping")
    sm.push_temp("talking", ttl_s=10.0)
    assert sm.tick(clock.now) == "sleeping"  # sleeping(80) > talking(70)

    sm.set_base("blind")
    assert sm.tick(clock.now) == "blind"  # blind(100) は全一時状態より強い


def test_full_priority_order_blind_gt_sleeping_gt_talking_gt_thinking_gt_alert_gt_happy_gt_focus_gt_idle():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("focus")
    for temp in ("happy", "alert", "thinking", "talking"):
        sm.push_temp(temp, ttl_s=100.0)
    assert sm.tick(clock.now) == "talking"

    sm.set_base("sleeping")
    assert sm.tick(clock.now) == "sleeping"  # sleeping(80) > talking(70)

    sm.set_base("blind")
    assert sm.tick(clock.now) == "blind"  # blind(100) が最強


# -- TTL 切れ後は「積んだ時点」ではなく「現在」の基底状態に戻る ----------------
def test_temp_state_reverts_to_current_base_not_base_at_push_time():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)

    sm.set_base("idle")
    sm.push_temp("talking", ttl_s=5.0)
    assert sm.tick(clock.now) == "talking"

    # talking がまだ有効な間に基底を変える。
    sm.set_base("focus")
    clock.now = 1.0
    assert sm.tick(clock.now) == "talking"  # まだ TTL 内なので talking のまま

    # TTL 切れ後は、積んだ時点の idle ではなく「いまの」focus に戻るべき。
    clock.now = 6.0
    assert sm.tick(clock.now) == "focus"


def test_temp_state_reverts_to_current_base_after_multiple_base_changes():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)

    sm.set_base("focus")
    sm.push_temp("happy", ttl_s=2.0)
    assert sm.tick(clock.now) == "happy"

    sm.set_base("sleeping")
    sm.set_base("idle")  # 何度変えても、最後に確定した基底が使われる

    clock.now = 3.0  # happy の TTL 切れ後
    assert sm.tick(clock.now) == "idle"


def test_multiple_temp_states_expire_independently():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("idle")

    sm.push_temp("talking", ttl_s=3.0)
    sm.push_temp("thinking", ttl_s=10.0)
    assert sm.tick(clock.now) == "talking"  # talking(70) > thinking(60)

    clock.now = 4.0  # talking だけ失効
    assert sm.tick(clock.now) == "thinking"

    clock.now = 11.0  # thinking も失効
    assert sm.tick(clock.now) == "idle"


def test_push_temp_again_overwrites_ttl():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("idle")

    sm.push_temp("happy", ttl_s=2.0)
    clock.now = 1.0
    sm.push_temp("happy", ttl_s=5.0)  # ここで再度 5 秒延長される (起点は now=1.0)

    clock.now = 3.0  # 最初の TTL (2.0) なら切れているはずの時刻
    assert sm.tick(clock.now) == "happy"  # 延長されているのでまだ有効

    clock.now = 6.5  # 1.0 + 5.0 を過ぎた
    assert sm.tick(clock.now) == "idle"


# -- walking サブ挙動 -----------------------------------------------------
def test_should_walk_false_when_not_idle():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("focus")
    sm.tick(clock.now)
    clock.now = 1000.0
    assert sm.should_walk(clock.now) is False


def test_should_walk_true_after_interval_when_idle():
    clock = make_clock(0.0)
    sm = StateMachine(clock=clock)
    sm.set_base("idle")
    sm.tick(clock.now)

    # 30 秒未満では歩かない。
    clock.now = 29.0
    assert sm.should_walk(clock.now) is False

    # 120 秒経てば、ランダム間隔がどうであれ必ず歩く。
    clock.now = 121.0
    assert sm.should_walk(clock.now) is True

    # 直後にもう一度呼んでも、間隔が再抽選されるのですぐには歩かない。
    assert sm.should_walk(clock.now) is False

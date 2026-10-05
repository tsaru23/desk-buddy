"""brain/signals.py のテスト。"""

from __future__ import annotations

import pytest

from desk_buddy.brain.signals import SignalWindow, Signals, Thresholds


def _fill(window: SignalWindow, n: int, *, had_input: bool, app_changed: bool = False, saved: bool = False) -> None:
    """同じ条件のバケットを n 個追加するヘルパー。"""
    for i in range(n):
        window.add(float(i), had_input=had_input, app_changed=app_changed, saved=saved)


def test_flow_score_matches_formula() -> None:
    """flow_score = active_ratio * 1 / (1 + switches / 3) が手計算どおりであること。"""
    window = SignalWindow(bucket_s=1.0, window_s=20.0)
    for i in range(20):
        had_input = i < 15  # 20個中15個が入力あり -> active_ratio = 0.75
        app_changed = i < 4  # 20個中4個がウィンドウ変化 -> switches = 4
        window.add(float(i), had_input=had_input, app_changed=app_changed, saved=False)

    sig = window.snapshot(ts=20.0)  # バケットは 0〜19 秒。窓は直近 20 秒

    assert sig.active_ratio == pytest.approx(0.75)
    assert sig.switches == 4
    expected_flow = 0.75 * (1.0 / (1.0 + 4 / 3))
    assert sig.flow_score == pytest.approx(expected_flow)


def test_more_switches_lowers_flow_score() -> None:
    """active_ratio が同じでも switches が多いほど flow_score は下がる。"""
    low_switch = SignalWindow(bucket_s=1.0, window_s=20.0)
    high_switch = SignalWindow(bucket_s=1.0, window_s=20.0)

    for i in range(20):
        had_input = i < 16  # active_ratio = 0.8 で共通
        low_switch.add(float(i), had_input=had_input, app_changed=i < 2, saved=False)
        high_switch.add(float(i), had_input=had_input, app_changed=i < 10, saved=False)

    sig_low = low_switch.snapshot(ts=20.0)   # バケットは 0〜19 秒。窓は直近 20 秒
    sig_high = high_switch.snapshot(ts=20.0)

    assert sig_low.active_ratio == pytest.approx(sig_high.active_ratio)
    assert sig_high.switches > sig_low.switches
    assert sig_high.flow_score < sig_low.flow_score


def test_stuck_requires_all_three_conditions() -> None:
    """STUCK は active_ratio 範囲・switches>=6・saves==0 が全部揃った時だけ成立する。
    1つでも欠けると NORMAL になる。"""
    # 条件が全部揃うケース: active_ratio=0.5, switches=8, saves=0
    window = SignalWindow(bucket_s=1.0, window_s=20.0)
    for i in range(20):
        window.add(float(i), had_input=i < 10, app_changed=i < 8, saved=False)
    assert window.snapshot(ts=1.0).state == "STUCK"

    # active_ratio が範囲外 (0.9) -> NORMAL
    window_ratio_out = SignalWindow(bucket_s=1.0, window_s=20.0)
    for i in range(20):
        window_ratio_out.add(float(i), had_input=i < 18, app_changed=i < 8, saved=False)
    assert window_ratio_out.snapshot(ts=1.0).state == "NORMAL"

    # switches が閾値未満 (2) -> NORMAL
    window_switch_low = SignalWindow(bucket_s=1.0, window_s=20.0)
    for i in range(20):
        window_switch_low.add(float(i), had_input=i < 10, app_changed=i < 2, saved=False)
    assert window_switch_low.snapshot(ts=1.0).state == "NORMAL"

    # 保存が発生している (saves>0) -> NORMAL
    window_has_save = SignalWindow(bucket_s=1.0, window_s=20.0)
    for i in range(20):
        window_has_save.add(
            float(i), had_input=i < 10, app_changed=i < 8, saved=(i == 0)
        )
    assert window_has_save.snapshot(ts=1.0).state == "NORMAL"


def test_idle_takes_priority_while_away() -> None:
    """離席中（active_ratio が非常に低い）は FLOW にならず IDLE になる。"""
    window = SignalWindow(bucket_s=1.0, window_s=20.0)
    _fill(window, 20, had_input=False, app_changed=False, saved=False)

    sig = window.snapshot(ts=1.0)

    assert sig.active_ratio < Thresholds().idle_active_ratio_max
    assert sig.state == "IDLE"


def test_normal_when_fewer_than_min_buckets() -> None:
    """バケット数が10個未満なら、条件的には FLOW でも state は NORMAL に固定される。"""
    window = SignalWindow(bucket_s=1.0, window_s=20.0)
    # 5個だけ追加（全部 入力あり・切替なし = 本来なら flow_score = 1.0 で FLOW 相当）
    _fill(window, 5, had_input=True, app_changed=False, saved=False)

    sig = window.snapshot(ts=1.0)

    assert sig.flow_score >= Thresholds().flow_score_min
    assert sig.state == "NORMAL"


def test_old_buckets_outside_window_are_dropped() -> None:
    """窓（maxlen）を超えた古いバケットは捨てられる。"""
    window = SignalWindow(bucket_s=1.0, window_s=20.0)  # 最大20バケット

    # まず窓を「入力なし」で満杯にする
    _fill(window, 20, had_input=False, app_changed=False, saved=False)
    assert window.snapshot(ts=1.0).active_ratio == pytest.approx(0.0)

    # 窓と同じ数だけ「入力あり」を追加すると、古い分は完全に押し出されるはず
    _fill(window, 20, had_input=True, app_changed=False, saved=False)
    sig = window.snapshot(ts=2.0)

    assert sig.active_ratio == pytest.approx(1.0)


def test_custom_thresholds_are_used() -> None:
    """Thresholds を差し替えると判定に反映されること（マジックナンバー埋め込みでないことの確認）。"""
    strict = Thresholds(flow_score_min=1.5)  # flow_score の理論上限(1.0)より高く設定
    window = SignalWindow(bucket_s=1.0, window_s=20.0, thresholds=strict)
    _fill(window, 20, had_input=True, app_changed=False, saved=False)

    sig = window.snapshot(ts=1.0)

    # 通常の閾値なら FLOW になる状況（flow_score=1.0）でも、
    # flow_score_min=1.5 では届かず NORMAL になる
    assert sig.flow_score == pytest.approx(1.0)
    assert sig.state == "NORMAL"


def test_signals_is_frozen_dataclass() -> None:
    """Signals は不変のデータクラスであること。"""
    window = SignalWindow(bucket_s=1.0, window_s=20.0)
    _fill(window, 20, had_input=True, app_changed=False, saved=False)
    sig = window.snapshot(ts=1.0)

    assert isinstance(sig, Signals)
    with pytest.raises(Exception):
        sig.state = "FLOW"  # type: ignore[misc]


def test_buckets_from_before_a_sleep_gap_are_ignored() -> None:
    """スリープ明けに、スリープ前のバケットを「直近」として扱わないこと.

    以前は件数だけで窓を管理していたため、ノートPCを閉じて数時間後に
    開くと、閉じる前の状態（例: STUCK）がそのまま現在の判定になり、
    復帰した瞬間に前夜の状態で声をかけてしまっていた。
    """
    w = SignalWindow()
    # 閉じる前の 5 分: 入力 50%・切替 8 回・保存 0 回 = STUCK の材料
    for i in range(150):
        w.add(1_000_000 + i * 2.0, had_input=(i % 2 == 0), app_changed=(i < 8), saved=False)
    assert w.snapshot(1_000_300.0).state == "STUCK"

    # 7 時間後に復帰。新しいバケットはまだ届いていない
    s = w.snapshot(1_000_300.0 + 7 * 3600)
    assert s.state == "NORMAL"
    assert s.active_ratio == 0.0


def test_only_buckets_inside_the_time_window_count() -> None:
    """窓は件数ではなく時刻で決まること."""
    w = SignalWindow(bucket_s=2.0, window_s=300.0)
    for i in range(100):                                  # 古い 100 個（無入力）
        w.add(i * 2.0, had_input=False, app_changed=False, saved=False)
    for i in range(20):                                   # 10 分後の新しい 20 個（入力あり）
        w.add(900.0 + i * 2.0, had_input=True, app_changed=False, saved=False)
    assert w.snapshot(940.0).active_ratio == pytest.approx(1.0)

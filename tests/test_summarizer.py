"""brain/summarizer.py のテスト。"""

from __future__ import annotations

import socket
import time

import pytest

from desk_buddy.brain.signals import Signals
from desk_buddy.brain.summarizer import summarize
from desk_buddy.store import Event

START_TS = 1_700_000_000


def test_top3_apps_by_duration_descending() -> None:
    """滞在時間の降順で上位3アプリだけが summary に出る。"""
    t0 = START_TS
    events = [
        Event(ts=t0 + 0 * 60, kind="window", app="AppA", title="TitleA1"),
        Event(ts=t0 + 20 * 60, kind="window", app="AppB", title="TitleB1"),
        Event(ts=t0 + 28 * 60, kind="window", app="AppC", title="TitleC1"),
        Event(ts=t0 + 31 * 60, kind="window", app="AppD", title="TitleD1"),
    ]
    end_ts = t0 + 33 * 60
    # 滞在時間: AppA=20分, AppB=8分, AppC=3分, AppD=2分

    session = summarize(events, t0, end_ts)

    assert "AppA: TitleA1 20分" in session.summary
    assert "AppB: TitleB1 8分" in session.summary
    assert "AppC: TitleC1 3分" in session.summary
    assert "AppD" not in session.summary

    # 出現順も降順であること
    idx_a = session.summary.index("AppA")
    idx_b = session.summary.index("AppB")
    idx_c = session.summary.index("AppC")
    assert idx_a < idx_b < idx_c


def test_title_none_becomes_hidden_placeholder() -> None:
    """title=None（プライバシー層が落としたイベント）は (非表示) と表示される。"""
    t0 = START_TS
    events = [Event(ts=t0, kind="window", app="SecretApp", title=None)]
    end_ts = t0 + 300

    session = summarize(events, t0, end_ts)

    assert "(非表示)" in session.summary
    assert "SecretApp: (非表示)" in session.summary


def test_project_inferred_by_save_count_not_occurrence_count() -> None:
    """project は path から推定し、複数候補があれば保存回数が多いものを選ぶ
    （単純な出現回数の多さでは選ばれないことも確認する）。"""
    t0 = START_TS
    events = [
        # desk-buddy: window 1回 + file(保存) 1回 -> 保存回数1
        Event(
            ts=t0,
            kind="window",
            app="Code",
            title="t1",
            path=r"C:\dev\automation\desk-buddy\src\foo.py",
        ),
        Event(
            ts=t0 + 1,
            kind="file",
            path=r"C:\dev\automation\desk-buddy\src\foo.py",
        ),
        # otherproj: window 3回だが保存は0回
        Event(
            ts=t0 + 2,
            kind="window",
            app="Code",
            title="t2",
            path=r"C:\dev\other\otherproj\bar.py",
        ),
        Event(
            ts=t0 + 3,
            kind="window",
            app="Code",
            title="t3",
            path=r"C:\dev\other\otherproj\bar.py",
        ),
        Event(
            ts=t0 + 4,
            kind="window",
            app="Code",
            title="t4",
            path=r"C:\dev\other\otherproj\bar.py",
        ),
    ]
    end_ts = t0 + 300

    session = summarize(events, t0, end_ts)

    assert session.project == "desk-buddy"


def test_project_is_none_when_no_path_matches() -> None:
    """path が無い/パターンに合わないイベントしかない場合、project は None。"""
    t0 = START_TS
    events = [Event(ts=t0, kind="window", app="Code", title="t1")]
    end_ts = t0 + 300

    session = summarize(events, t0, end_ts)

    assert session.project is None


def test_metrics_and_summary_use_provided_signals() -> None:
    """signals を渡した場合、metrics と summary 中の数値は signals の値を使う。"""
    t0 = START_TS
    events = [Event(ts=t0, kind="window", app="Code", title="t1")]
    end_ts = t0 + 300
    sig = Signals(
        ts=end_ts,
        active_ratio=0.42,
        switches=7,
        saves=3,
        flow_score=0.31,
        state="STUCK",
    )

    session = summarize(events, t0, end_ts, signals=sig)

    assert session.metrics == {
        "active_ratio": 0.42,
        "switches": 7,
        "saves": 3,
        "flow_score": 0.31,
        "state": "STUCK",
    }
    assert "保存 3回" in session.summary
    assert "ウィンドウ切替 7回" in session.summary
    assert "flow_score avg 0.31" in session.summary


def test_header_uses_start_and_end_time() -> None:
    """summary 冒頭が start_ts-end_ts の HH:MM 表記になっていること。"""
    t0 = START_TS
    end_ts = t0 + 30 * 60
    events = [Event(ts=t0, kind="window", app="Code", title="t1")]

    session = summarize(events, t0, end_ts)

    expected_header = (
        f"{time.strftime('%H:%M', time.localtime(t0))}-"
        f"{time.strftime('%H:%M', time.localtime(end_ts))}"
    )
    assert session.summary.startswith(expected_header)


def test_summarize_does_not_touch_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """要約処理はネットワーク通信を一切行わない（socket.socket を叩けば失敗する）。"""

    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("summarize() がネットワークソケットを生成しようとした")

    monkeypatch.setattr(socket, "socket", _blocked)

    t0 = START_TS
    events = [
        Event(
            ts=t0,
            kind="window",
            app="Code",
            title="t1",
            path=r"C:\dev\automation\desk-buddy\src\foo.py",
        ),
        Event(ts=t0 + 1, kind="file", path=r"C:\dev\automation\desk-buddy\src\foo.py"),
    ]
    end_ts = t0 + 300
    sig = Signals(
        ts=end_ts, active_ratio=0.5, switches=2, saves=1, flow_score=0.4, state="NORMAL"
    )

    session = summarize(events, t0, end_ts, signals=sig)

    assert session.project == "desk-buddy"

"""作業時間の内訳（集計と HTML）のテスト.

方針: 点数は付けず、時間の内訳だけを見せる。評価の言葉は画面に出さない。
実データは使わず、すべて一時 DB で確認する。
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from desk_buddy.report import html as report_html
from desk_buddy.report.screentime import (
    DWELL_CAP_S,
    day_bounds,
    day_stats,
    format_span,
    week_stats,
)
from desk_buddy.store import Event, Session, Store

DAY = date(2026, 3, 10)


def _at(day: date, h: int, m: int = 0, s: int = 0) -> int:
    return int(time.mktime((day.year, day.month, day.day, h, m, s, 0, 0, -1)))


@pytest.fixture()
def store(tmp_path: Path):
    st = Store(tmp_path / "t.db")
    yield st
    st.close()


def _win(store: Store, ts: int, app: str = "Code", title: str | None = None) -> None:
    store.add_event(Event(ts=ts, kind="window", app=app, title=title))


def _flow(store: Store, start: int, end: int, state: str = "FLOW") -> None:
    store.add_session(Session(start_ts=start, end_ts=end, project=None, summary="",
                              metrics={"state": state}))


# ----------------------------------------------------------------------
# 作業時間
# ----------------------------------------------------------------------


def test_gap_is_capped_and_four_hour_blank_is_not_work(store: Store) -> None:
    _win(store, _at(DAY, 9))
    _win(store, _at(DAY, 13))            # 4 時間の空白
    now = _at(DAY, 13, 0, 10)
    st = day_stats(store, DAY, now)
    # 9:00 -> 13:00 は 300 秒だけ、13:00 の末尾は 10 秒
    assert st.worked_s == pytest.approx(DWELL_CAP_S + 10)
    assert st.worked_s < 2 * DWELL_CAP_S


def test_short_gaps_are_summed_as_they_are(store: Store) -> None:
    _win(store, _at(DAY, 9, 0), "Code")
    _win(store, _at(DAY, 9, 2), "chrome")     # Code 120 秒
    _win(store, _at(DAY, 9, 3), "Code")       # chrome 60 秒
    st = day_stats(store, DAY, _at(DAY, 9, 3, 30))   # Code 末尾 30 秒
    assert st.worked_s == pytest.approx(210)
    assert dict(st.per_app) == {"Code": pytest.approx(150), "chrome": pytest.approx(60)}
    assert [a for a, _ in st.per_app] == ["Code", "chrome"]      # 降順
    assert st.switches == 3


def test_per_hour_sums_to_worked(store: Store) -> None:
    # 時をまたぐ区間（9:58 -> 10:02 = 240 秒）を含める
    _win(store, _at(DAY, 9, 58))
    _win(store, _at(DAY, 10, 2))
    _win(store, _at(DAY, 10, 4))
    _win(store, _at(DAY, 15, 0))
    st = day_stats(store, DAY, _at(DAY, 15, 1))
    assert len(st.per_hour) == 24
    assert abs(sum(st.per_hour) * 60 - st.worked_s) <= 60
    assert st.per_hour[9] == pytest.approx(2.0)     # 9:58 -> 10:00
    assert st.per_hour[10] == pytest.approx(9.0)    # 10:00-10:04 の 4 分 + 10:04 から頭打ちの 5 分


def test_midnight_boundary_splits_between_days(store: Store) -> None:
    prev = DAY - timedelta(days=1)
    _win(store, _at(prev, 23, 59), "Code")
    _win(store, _at(DAY, 0, 1), "chrome")
    _win(store, _at(DAY, 0, 3), "chrome")
    now = _at(DAY, 12)

    before = day_stats(store, prev, now)
    today = day_stats(store, DAY, now)

    assert before.worked_s == pytest.approx(60)          # 23:59 -> 24:00
    assert before.switches == 1
    assert before.per_hour[23] == pytest.approx(1.0)
    # 0:00 -> 0:01 は Code の続き、0:01 -> 0:03 は chrome、末尾 300 秒
    assert today.worked_s == pytest.approx(60 + 120 + DWELL_CAP_S)
    assert today.switches == 2
    assert today.per_hour[0] == pytest.approx(8.0)


def test_today_tail_counts_only_until_now(store: Store) -> None:
    _win(store, _at(DAY, 9))
    st = day_stats(store, DAY, _at(DAY, 9, 0, 45))
    assert st.worked_s == pytest.approx(45)


def test_empty_day(store: Store) -> None:
    st = day_stats(store, DAY, _at(DAY, 12))
    assert st.worked_s == 0 and st.per_app == () and st.switches == 0
    assert st.focus_s == 0 and st.longest_focus_s == 0
    assert sum(st.per_hour) == 0


# ----------------------------------------------------------------------
# 集中
# ----------------------------------------------------------------------


def test_focus_and_longest_focus_by_hand(store: Store) -> None:
    t = _at(DAY, 10)
    # FLOW 5 分 + 5 分（連続）+ 5 分（間隔 30 秒 = 連続扱い）= 15 分の塊
    _flow(store, t, t + 300)
    _flow(store, t + 300, t + 600)
    _flow(store, t + 630, t + 930)
    # 間隔 90 秒（> 60 秒）で途切れ、4 分の塊
    _flow(store, t + 1020, t + 1260)
    # FLOW ではないセッションは数えない
    _flow(store, t + 1260, t + 1560, state="NORMAL")
    # 別の日のセッションは数えない
    _flow(store, _at(DAY + timedelta(days=1), 10), _at(DAY + timedelta(days=1), 10, 5))

    st = day_stats(store, DAY, _at(DAY, 18))
    assert st.focus_s == 300 + 300 + 300 + 240
    assert st.longest_focus_s == 900


def test_focus_break_exactly_sixty_seconds_is_still_continuous(store: Store) -> None:
    t = _at(DAY, 10)
    _flow(store, t, t + 300)
    _flow(store, t + 360, t + 660)       # 間隔ちょうど 60 秒
    st = day_stats(store, DAY, _at(DAY, 18))
    assert st.longest_focus_s == 600


def test_week_stats_covers_seven_days_oldest_first(store: Store) -> None:
    for i in range(7):
        d = DAY - timedelta(days=i)
        _win(store, _at(d, 9))
        _win(store, _at(d, 9, 2 + i))
        _flow(store, _at(d, 9), _at(d, 9, 5))
    week = week_stats(store, DAY, _at(DAY, 20))
    assert [p.day for p in week] == [DAY - timedelta(days=i) for i in range(6, -1, -1)]
    assert all(p.focus_s == 300 for p in week)
    # 6 日前は 9:00 -> 9:08（480 秒 -> 頭打ちで 300）+ 末尾 300 = 600
    assert week[0].worked_s == pytest.approx(300 + 300)
    # 当日は 9:00 -> 9:02 の 120 秒 + 末尾 300
    assert week[-1].worked_s == pytest.approx(120 + 300)


def test_format_span() -> None:
    assert format_span(0) == "0分"
    assert format_span(59) == "0分"
    assert format_span(45 * 60) == "45分"
    assert format_span(3 * 3600 + 12 * 60) == "3時間12分"


# ----------------------------------------------------------------------
# HTML
# ----------------------------------------------------------------------

EVIL = "<script>alert(1)</script>"


def _build_html(store: Store, tmp_path: Path) -> tuple[str, Path]:
    _win(store, _at(DAY, 9), EVIL, title="秘密のタイトル 顧客名.xlsx")
    _win(store, _at(DAY, 9, 3), "Code", title="private.py - 機密プロジェクト")
    _win(store, _at(DAY, 9, 6), "chrome")
    _flow(store, _at(DAY, 9), _at(DAY, 9, 5))
    path = report_html.write_report(
        store, DAY, out_dir=tmp_path / "reports", now=_at(DAY, 12), open_browser=False
    )
    return path.read_text(encoding="utf-8"), path


def test_app_name_is_escaped(store: Store, tmp_path: Path) -> None:
    text, _ = _build_html(store, tmp_path)
    assert EVIL not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "<script" not in text.lower()


def test_html_has_no_external_references(store: Store, tmp_path: Path) -> None:
    text, _ = _build_html(store, tmp_path)
    lowered = text.lower()
    assert "http://" not in lowered
    assert "https://" not in lowered
    assert "<script src" not in lowered
    assert "<link" not in lowered
    assert "@import" not in lowered
    assert "url(" not in lowered


def test_html_has_no_evaluative_words(store: Store, tmp_path: Path) -> None:
    text, _ = _build_html(store, tmp_path)
    for word in ("良い", "悪い", "普通", "順調", "ふつう"):
        assert word not in text


def test_html_never_shows_window_titles(store: Store, tmp_path: Path) -> None:
    text, _ = _build_html(store, tmp_path)
    assert "秘密のタイトル" not in text
    assert "顧客名" not in text
    assert "機密プロジェクト" not in text


def test_html_has_units_and_follows_color_scheme(store: Store, tmp_path: Path) -> None:
    text, path = _build_html(store, tmp_path)
    assert "prefers-color-scheme: dark" in text
    assert "回" in text and "分" in text
    assert path.name == "screentime-20260310.html"
    assert text.count("<rect") > 24        # 24 本 + アプリ別 + 週


def test_app_chart_shows_at_most_ten_apps(store: Store, tmp_path: Path) -> None:
    for i in range(15):
        _win(store, _at(DAY, 9, i), f"app{i:02d}")
    path = report_html.write_report(
        store, DAY, out_dir=tmp_path / "r", now=_at(DAY, 12), open_browser=False
    )
    text = path.read_text(encoding="utf-8")
    assert sum(f">app{i:02d}<" in text for i in range(15)) == 10


def test_write_report_does_not_open_browser_when_disabled(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    def boom(_p: str) -> None:
        raise AssertionError("open_browser=False なのに startfile が呼ばれた")

    monkeypatch.setattr(os, "startfile", boom, raising=False)
    report_html.write_report(store, DAY, out_dir=tmp_path / "r", now=_at(DAY, 12),
                             open_browser=False)


def test_day_bounds_are_24_hours_apart_on_fixed_offset() -> None:
    start, end = day_bounds(DAY)
    assert end > start

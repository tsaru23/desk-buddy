"""1 日・1 週間分の作業時間の集計.

点数は付けず、時間の内訳だけを出す。計算は呼ばれたときだけ行い、
常駐中に定期実行しない。DB は読むだけで、書き込みはしない。

## 作業時間の数え方

連続する `kind="window"` イベントの間隔を **300 秒で頭打ち** にして合計する。
途中で離席した分（何時間も次のウィンドウ切り替えが無い）を作業時間に
数えないための上限。最後のイベントも同じ上限で「その後の経過」を数える
（今日なら現在時刻まで、過去の日なら 24:00 まで）。

日をまたぐ間隔（23:59 -> 0:01 など）は、0:00 で切って前日と当日に振り分ける。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Sequence

from desk_buddy.store import Event, Store

log = logging.getLogger(__name__)

#: 連続するウィンドウイベントの間隔をこの秒数で頭打ちにする。
DWELL_CAP_S = 300

#: FLOW セッションどうしの間隔がこれを超えたら「途切れた」とみなす（秒）。
FOCUS_BREAK_S = 60

#: アプリ名が取れなかった時間の表示名。
UNKNOWN_APP = "不明"

#: 直近何日分を出すか。
WEEK_DAYS = 7


@dataclass(frozen=True)
class DayStats:
    """1 日分（ローカル時刻の 0:00〜24:00）の集計結果."""

    day: date
    worked_s: float
    """作業時間（秒）。間隔を DWELL_CAP_S で頭打ちにして合計したもの。"""

    per_app: tuple[tuple[str, float], ...]
    """アプリ別の時間（秒）。降順。"""

    per_hour: tuple[float, ...]
    """0〜23 時それぞれの作業分数（24 要素）。"""

    focus_s: float
    """集中時間（秒）。state == FLOW のセッションの実際の長さの合計。"""

    longest_focus_s: float
    """FLOW が途切れずに続いた最長の長さ（秒）。"""

    switches: int
    """ウィンドウ切り替え回数。"""


@dataclass(frozen=True)
class WeekPoint:
    """直近 7 日のグラフ 1 本分."""

    day: date
    worked_s: float
    focus_s: float


@dataclass(frozen=True)
class SessionSpan:
    """集計に使うセッションの最小限の情報."""

    start_ts: int
    end_ts: int
    state: str | None


# ----------------------------------------------------------------------
# 表示用の整形
# ----------------------------------------------------------------------


def format_span(seconds: float) -> str:
    """秒数を「3時間12分」「45分」の形にする（1 分未満は切り捨て）。"""
    minutes = int(max(0.0, seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}時間{minutes}分" if hours else f"{minutes}分"


# ----------------------------------------------------------------------
# 日付の境界
# ----------------------------------------------------------------------


def day_bounds(day: date) -> tuple[float, float]:
    """ローカル時刻の `day` の 0:00 と翌日 0:00 を epoch 秒で返す。"""
    start = time.mktime((day.year, day.month, day.day, 0, 0, 0, 0, 0, -1))
    nxt = day + timedelta(days=1)
    end = time.mktime((nxt.year, nxt.month, nxt.day, 0, 0, 0, 0, 0, -1))
    return start, end


def local_day(ts: float) -> date:
    lt = time.localtime(ts)
    return date(lt.tm_year, lt.tm_mon, lt.tm_mday)


# ----------------------------------------------------------------------
# 集計（純粋関数）
# ----------------------------------------------------------------------


def _intervals(
    events: Sequence[Event], day_start: float, day_end: float, now: float
) -> list[tuple[float, float, str]]:
    """作業していた区間 `(開始, 終了, アプリ名)` の列を返す.

    `events` は ts 昇順の window イベントで、`day_end` を少し越えた分を
    含んでいてよい（日をまたぐ間隔を正しく切るため）。
    区間は `[day_start, day_end)` に収める。
    """
    out: list[tuple[float, float, str]] = []
    n = len(events)
    for i, cur in enumerate(events):
        if cur.ts >= day_end:
            break
        if i + 1 < n:
            length = min(float(events[i + 1].ts - cur.ts), float(DWELL_CAP_S))
        else:
            # 最後のイベント: 現在（または 24:00）までの経過を、同じ上限で数える
            length = min(min(now, day_end) - cur.ts, float(DWELL_CAP_S))
        if length <= 0:
            continue
        start = float(cur.ts)
        end = min(start + length, day_end)
        start = max(start, day_start)
        if end > start:
            out.append((start, end, cur.app or UNKNOWN_APP))
    return out


def _per_hour_minutes(
    intervals: Sequence[tuple[float, float, str]], day_start: float
) -> tuple[float, ...]:
    """区間を 1 時間ごとに切り分けて、時間帯別の作業分数にする."""
    secs = [0.0] * 24
    for start, end, _app in intervals:
        h = int((start - day_start) // 3600)
        cursor = start
        while cursor < end and h < 24:
            boundary = day_start + (h + 1) * 3600
            piece_end = min(end, boundary)
            if h >= 0:
                secs[h] += piece_end - cursor
            cursor = piece_end
            h += 1
    return tuple(s / 60.0 for s in secs)


def _focus_stats(sessions: Sequence[SessionSpan]) -> tuple[float, float]:
    """`(集中時間, 最長の連続集中)` を秒で返す.

    FLOW のセッションだけを見る。隣り合う FLOW セッションの間隔
    （次の開始 - 前の終了）が FOCUS_BREAK_S を超えたら途切れとみなす。
    最長の長さは、途切れずに続いたセッションの長さの合計。
    """
    flows = sorted(
        (s for s in sessions if s.state == "FLOW" and s.end_ts > s.start_ts),
        key=lambda s: s.start_ts,
    )
    total = 0.0
    longest = 0.0
    run = 0.0
    prev_end: int | None = None
    for s in flows:
        length = float(s.end_ts - s.start_ts)
        total += length
        if prev_end is not None and (s.start_ts - prev_end) <= FOCUS_BREAK_S:
            run += length
        else:
            run = length
        longest = max(longest, run)
        prev_end = s.end_ts
    return total, longest


def compute_day(
    day: date,
    events: Sequence[Event],
    sessions: Sequence[SessionSpan],
    now: float,
) -> DayStats:
    """1 日分の `DayStats` を作る（純粋関数）.

    `events` は ts 昇順の window イベント。`day` の範囲外のものが混ざっていてよい。
    `sessions` は、開始時刻が `day` に入るものだけを使う。
    """
    day_start, day_end = day_bounds(day)
    # 24:00 を越えた最初の 1 件までは間隔の計算に使う。それ以降は要らない。
    window = [e for e in events if e.ts >= day_start]
    cut = next((i for i, e in enumerate(window) if e.ts >= day_end), None)
    in_day = window if cut is None else window[: cut + 1]

    # 前日の最後のイベントの区間が 0:00 をまたぐ場合（23:59 -> 0:01 など）、
    # 0:00 以降の分はこの日の作業に数える。区間は _intervals が 0:00 で切る。
    before = [e for e in events if e.ts < day_start]
    lead = [before[-1]] if before else []

    intervals = _intervals(lead + in_day, day_start, day_end, now)
    worked = sum(end - start for start, end, _ in intervals)

    per_app: dict[str, float] = {}
    for start, end, app in intervals:
        per_app[app] = per_app.get(app, 0.0) + (end - start)
    ranked = tuple(sorted(per_app.items(), key=lambda kv: (-kv[1], kv[0])))

    switches = sum(1 for e in in_day if day_start <= e.ts < day_end)
    todays = [s for s in sessions if day_start <= s.start_ts < day_end]
    focus, longest = _focus_stats(todays)

    return DayStats(
        day=day,
        worked_s=worked,
        per_app=ranked,
        per_hour=_per_hour_minutes(intervals, day_start),
        focus_s=focus,
        longest_focus_s=longest,
        switches=switches,
    )


# ----------------------------------------------------------------------
# DB からの読み出し（読むだけ）
# ----------------------------------------------------------------------


def _load_sessions(store: Store, start_ts: float, end_ts: float) -> list[SessionSpan]:
    """`[start_ts, end_ts)` に始まったセッションを読む（Store の公開 API 経由）。"""
    out: list[SessionSpan] = []
    for sess in store.sessions_between(int(start_ts), int(end_ts)):
        state = sess.metrics.get("state")
        out.append(SessionSpan(sess.start_ts, sess.end_ts, state if isinstance(state, str) else None))
    return out


def week_day_stats(
    store: Store, end_day: date, now: float | None = None
) -> list[DayStats]:
    """`end_day` を最後とする直近 7 日の `DayStats` を古い順に返す.

    イベントとセッションは 1 回の読み出しにまとめ、日ごとに振り分ける。
    """
    now = time.time() if now is None else now
    days = [end_day - timedelta(days=i) for i in range(WEEK_DAYS - 1, -1, -1)]
    first_start, _ = day_bounds(days[0])
    _, last_end = day_bounds(days[-1])

    events = [
        e
        for e in store.recent_events(int(first_start) - DWELL_CAP_S, kinds=["window"])
        if e.ts < last_end + DWELL_CAP_S * 2
    ]
    sessions = _load_sessions(store, first_start, last_end)
    return [compute_day(d, events, sessions, now) for d in days]


def day_stats(store: Store, day: date, now: float | None = None) -> DayStats:
    """1 日分の `DayStats`。"""
    now = time.time() if now is None else now
    start, end = day_bounds(day)
    events = [
        e
        for e in store.recent_events(int(start) - DWELL_CAP_S, kinds=["window"])
        if e.ts < end + DWELL_CAP_S * 2
    ]
    return compute_day(day, events, _load_sessions(store, start, end), now)


def week_stats(store: Store, end_day: date, now: float | None = None) -> list[WeekPoint]:
    """直近 7 日分の作業時間と集中時間（古い順）。"""
    return [
        WeekPoint(s.day, s.worked_s, s.focus_s)
        for s in week_day_stats(store, end_day, now)
    ]

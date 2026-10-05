"""desk-buddy Brain 層: ローカル要約（LLM 不使用）。

5分ごとの要約を LLM で作ると 288回/日呼ぶことになり、それだけで desk-buddy 全体の
コストの大半を占めてしまう。そのため要約はウィンドウタイトルの集計と滞在時間の
テンプレート整形だけで組み立てる。**このモジュールはネットワーク通信を一切行わない。**

タイトルは呼び出し側（PrivacyGuard）で既にマスキング済みの前提であり、
ここで再加工・復元は行わない。
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Any

from desk_buddy.brain.signals import Signals
from desk_buddy.store import Event, Session

#: title が None（プライバシー層が落とした）イベントの表示用プレースホルダ
_HIDDEN_TITLE = "(非表示)"

#: 要約に載せるアプリの最大数
_MAX_APPS_IN_SUMMARY = 3

#: "...\dev\<category>\<project>\..." から <project> を取り出す
#: （区切り文字は \ と / のどちらでも許容する）
_PROJECT_PATH_RE = re.compile(
    r"[/\\]dev[/\\][^/\\]+[/\\]([^/\\]+)[/\\]", re.IGNORECASE
)


def summarize(
    events: list[Event],
    start_ts: int,
    end_ts: int,
    signals: Signals | None = None,
) -> Session:
    """5分間の `Event` 列から `Session`（ローカル要約）を組み立てる。

    - summary: アプリ別滞在時間の上位3つ + 保存回数/ウィンドウ切替回数/flow_score
    - project: `path` から推定したプロジェクト名（推定できなければ None）
    - metrics: active_ratio / switches / saves / flow_score / state

    LLM は一切呼び出さない。ネットワーク通信も行わない。
    """
    window_events = [e for e in events if e.kind == "window" and e.app is not None]

    app_stats = _compute_app_stats(window_events, end_ts)
    ranked = sorted(
        app_stats.items(), key=lambda kv: kv[1]["duration"], reverse=True
    )[:_MAX_APPS_IN_SUMMARY]

    apps_line = _format_apps_line(ranked)

    computed_saves = _count_saves(events)
    computed_switches = _count_switches(window_events)

    if signals is not None:
        metrics: dict[str, Any] = {
            "active_ratio": signals.active_ratio,
            "switches": signals.switches,
            "saves": signals.saves,
            "flow_score": signals.flow_score,
            "state": signals.state,
        }
        line_saves = signals.saves
        line_switches = signals.switches
        flow_score_text = f"{signals.flow_score:.2f}"
    else:
        # signals が渡されない場合、保存回数・切替回数はイベントから直接数えられるが、
        # active_ratio / flow_score / state は 2秒バケットの入力有無がないと
        # 算出できないため、判定材料なし扱いの既定値を入れる。
        metrics = {
            "active_ratio": 0.0,
            "switches": computed_switches,
            "saves": computed_saves,
            "flow_score": 0.0,
            "state": "NORMAL",
        }
        line_saves = computed_saves
        line_switches = computed_switches
        flow_score_text = "0.00"

    header = f"{_fmt_hm(start_ts)}-{_fmt_hm(end_ts)}"
    indent = " " * (len(header) + 1)
    summary = (
        f"{header} | {apps_line}\n"
        f"{indent}| 保存 {line_saves}回 / ウィンドウ切替 {line_switches}回 "
        f"/ flow_score avg {flow_score_text}"
    )

    project = _infer_project(events)

    return Session(
        start_ts=start_ts,
        end_ts=end_ts,
        project=project,
        summary=summary,
        metrics=metrics,
    )


def _fmt_hm(ts: int) -> str:
    """unix epoch 秒 -> "HH:MM"（ローカル時刻）。"""
    return time.strftime("%H:%M", time.localtime(ts))


def _compute_app_stats(
    window_events: list[Event], end_ts: int
) -> dict[str, dict[str, Any]]:
    """app ごとの滞在時間合計とタイトル別滞在時間を計算する。

    滞在時間は「連続する同一 app の window イベント間の時間差」から算出する。
    最後のイベントの滞在時間は `end_ts` までとみなす。
    """
    events_sorted = sorted(window_events, key=lambda e: e.ts)
    stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"duration": 0.0, "titles": defaultdict(float)}
    )

    n = len(events_sorted)
    for i, ev in enumerate(events_sorted):
        assert ev.app is not None  # window_events は app is not None のみ
        next_ts = events_sorted[i + 1].ts if i + 1 < n else end_ts
        duration = max(0, next_ts - ev.ts)

        title_key = ev.title if ev.title is not None else _HIDDEN_TITLE
        entry = stats[ev.app]
        entry["duration"] += duration
        entry["titles"][title_key] += duration

    return stats


def _format_apps_line(ranked: list[tuple[str, dict[str, Any]]]) -> str:
    """上位アプリのリストを "app: title 分" 形式の1行に整形する。"""
    if not ranked:
        return "(活動なし)"

    parts: list[str] = []
    for app, data in ranked:
        titles: dict[str, float] = data["titles"]
        top_title = (
            max(titles.items(), key=lambda kv: kv[1])[0] if titles else _HIDDEN_TITLE
        )
        minutes = round(data["duration"] / 60)
        parts.append(f"{app}: {top_title} {minutes}分")
    return " / ".join(parts)


def _count_saves(events: list[Event]) -> int:
    """保存イベント（kind == "file"）の件数。"""
    return sum(1 for e in events if e.kind == "file")


def _count_switches(window_events: list[Event]) -> int:
    """ウィンドウ切替回数。連続する window イベント間で app または title が
    変化した回数を数える。"""
    events_sorted = sorted(window_events, key=lambda e: e.ts)
    switches = 0
    for prev, cur in zip(events_sorted, events_sorted[1:]):
        if (prev.app, prev.title) != (cur.app, cur.title):
            switches += 1
    return switches


def _extract_project(path: str) -> str | None:
    """`path` から "C:\\dev\\<category>\\<project>\\..." の <project> を取り出す。"""
    m = _PROJECT_PATH_RE.search(path)
    if m is None:
        return None
    return m.group(1)


def _infer_project(events: list[Event]) -> str | None:
    """イベント列からプロジェクト名を推定する。

    候補が複数ある場合は、その候補の中で保存回数（kind == "file"）が
    最も多いものを選ぶ。保存回数で決められない場合は出現回数で決める。
    候補が1つも取れなければ None。
    """
    save_counts: dict[str, int] = defaultdict(int)
    any_counts: dict[str, int] = defaultdict(int)

    for ev in events:
        if not ev.path:
            continue
        project = _extract_project(ev.path)
        if project is None:
            continue
        any_counts[project] += 1
        if ev.kind == "file":
            save_counts[project] += 1

    if not any_counts:
        return None
    if len(any_counts) == 1:
        return next(iter(any_counts))

    if save_counts:
        return max(save_counts, key=lambda p: save_counts[p])
    return max(any_counts, key=lambda p: any_counts[p])

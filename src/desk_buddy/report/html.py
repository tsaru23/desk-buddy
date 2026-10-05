"""作業時間レポートの HTML 生成.

1 つの HTML ファイルで完結させる。CSS もグラフ（インライン SVG）も埋め込み、
外部の JS・CSS・フォント・画像・ネットワーク接続は一切使わない。
オフラインで開けて、外部には何も送らない。

- 表示するのはアプリ名まで。ウィンドウタイトルは出さない（プライバシー）
- 観測したデータ（アプリ名）はすべて `html.escape` する
- 点数や評価の言葉は使わない。時間の内訳だけを見せる
"""

from __future__ import annotations

import html as _html
import logging
import os
import time
from datetime import date
from pathlib import Path
from typing import Sequence

from desk_buddy.config import Config
from desk_buddy.report.screentime import (
    DayStats,
    WeekPoint,
    format_span,
    week_day_stats,
)
from desk_buddy.store import Store

log = logging.getLogger(__name__)

TOP_APPS = 10

_WEEKDAYS = "月火水木金土日"

# 外部の資源を一切読ませないための CSP。埋め込みのスクリプトも許可しない。
_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"

_CSS = """
:root {
  --bg: #f6f7f9; --card: #ffffff; --fg: #1f2933; --sub: #616e7c;
  --line: #e4e7eb; --bar: #3b82c4; --bar2: #e08a2c; --grid: #d9dee3;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #14181d; --card: #1d232a; --fg: #e6eaee; --sub: #9aa5b1;
    --line: #2c343d; --bar: #5aa2e0; --bar2: #f0a04b; --grid: #333c46;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 24px 16px 48px; background: var(--bg); color: var(--fg);
  font-family: "Yu Gothic UI", "Meiryo", system-ui, sans-serif; line-height: 1.6;
}
main { max-width: 860px; margin: 0 auto; }
h1 { font-size: 1.4rem; margin: 0 0 4px; }
h2 { font-size: 1.05rem; margin: 0 0 12px; }
.date { color: var(--sub); margin: 0 0 20px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 20px; }
.card, section {
  background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px;
}
section { margin-bottom: 20px; }
.card .label { color: var(--sub); font-size: 0.85rem; }
.card .value { font-size: 1.5rem; font-weight: 600; margin-top: 2px; }
svg { width: 100%; height: auto; display: block; }
svg text { fill: var(--sub); font-size: 11px; font-family: inherit; }
svg text.name { fill: var(--fg); font-size: 12px; }
svg .grid { stroke: var(--grid); stroke-width: 1; }
svg .b1 { fill: var(--bar); }
svg .b2 { fill: var(--bar2); }
.legend { color: var(--sub); font-size: 0.85rem; margin: 0 0 8px; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin: 0 4px 0 12px; }
.legend i:first-child { margin-left: 0; }
.empty { color: var(--sub); margin: 0; }
"""


def _e(value: object) -> str:
    """観測したデータは必ずここを通してから HTML に入れる。"""
    return _html.escape(str(value), quote=True)


def _day_label(d: date) -> str:
    return f"{d.year}年{d.month}月{d.day}日（{_WEEKDAYS[d.weekday()]}）"


def _short_day(d: date) -> str:
    return f"{d.month}/{d.day}（{_WEEKDAYS[d.weekday()]}）"


def _card(label: str, value: str) -> str:
    return (
        f'<div class="card"><div class="label">{_e(label)}</div>'
        f'<div class="value">{_e(value)}</div></div>'
    )


_MINUTE_STEPS = (1, 2, 5, 10, 15, 30, 60)
_HOUR_STEPS = (1, 2, 4, 6, 8, 12, 16, 24)


def _nice_max(value: float, steps: Sequence[int] = _MINUTE_STEPS) -> float:
    """グラフの縦軸の上端。候補の中で `value` 以上の最小値（0 のときは最小）。"""
    for step in steps:
        if value <= step:
            return float(step)
    return float(steps[-1])


def _hour_chart(per_hour: Sequence[float]) -> str:
    """時間帯別の棒グラフ（24 本）。縦軸は分。"""
    w, h = 720, 210
    left, right, top, bottom = 40, 8, 12, 26
    top_v = _nice_max(max(per_hour) if per_hour else 0.0)
    plot_w, plot_h = w - left - right, h - top - bottom
    slot = plot_w / 24
    bar_w = slot * 0.7

    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="時間帯別の作業時間（分）">']
    for frac in (0.0, 0.5, 1.0):
        y = top + plot_h * (1 - frac)
        parts.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>')
        parts.append(
            f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{top_v * frac:g}分</text>'
        )
    for i, minutes in enumerate(per_hour):
        bh = plot_h * (minutes / top_v)
        x = left + slot * i + (slot - bar_w) / 2
        y = top + plot_h - bh
        parts.append(
            f'<rect class="b1" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2">'
            f"<title>{i}時台 {minutes:.0f}分</title></rect>"
        )
        if i % 3 == 0:
            parts.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{h - 8}" text-anchor="middle">{i}時</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def _truncate(name: str, limit: int = 22) -> str:
    return name if len(name) <= limit else name[: limit - 1] + "…"


def _app_chart(per_app: Sequence[tuple[str, float]]) -> str:
    """アプリ別の時間の横棒グラフ（上位 TOP_APPS）。"""
    rows = list(per_app[:TOP_APPS])
    if not rows:
        return '<p class="empty">この日の記録はありません。</p>'
    row_h = 28
    label_w, value_w = 190, 80
    w = 720
    h = row_h * len(rows) + 4
    plot_w = w - label_w - value_w
    biggest = max(sec for _, sec in rows) or 1.0

    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="アプリ別の時間">']
    for i, (name, sec) in enumerate(rows):
        y = 2 + row_h * i
        bw = max(1.0, plot_w * sec / biggest)
        parts.append(
            f'<text class="name" x="0" y="{y + 17}"><title>{_e(name)}</title>{_e(_truncate(name))}</text>'
        )
        parts.append(
            f'<rect class="b1" x="{label_w}" y="{y + 4}" width="{bw:.1f}" height="{row_h - 10}" rx="2"/>'
        )
        parts.append(
            f'<text x="{label_w + bw + 8:.1f}" y="{y + 17}">{_e(format_span(sec))}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _week_chart(points: Sequence[WeekPoint]) -> str:
    """直近 7 日の作業時間と集中時間の棒グラフ。縦軸は時間。"""
    w, h = 720, 230
    left, right, top, bottom = 44, 8, 12, 30
    plot_w, plot_h = w - left - right, h - top - bottom
    top_h = _nice_max(
        max((max(p.worked_s, p.focus_s) for p in points), default=0.0) / 3600, _HOUR_STEPS
    )
    slot = plot_w / max(1, len(points))
    bar_w = slot * 0.3

    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="直近7日の作業時間と集中時間">']
    for frac in (0.0, 0.5, 1.0):
        y = top + plot_h * (1 - frac)
        parts.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>')
        parts.append(
            f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{top_h * frac:g}時間</text>'
        )
    for i, p in enumerate(points):
        cx = left + slot * i + slot / 2
        for k, (cls, sec, tag) in enumerate((("b1", p.worked_s, "作業"), ("b2", p.focus_s, "集中"))):
            bh = plot_h * (sec / 3600 / top_h)
            x = cx - bar_w - 1 if k == 0 else cx + 1
            parts.append(
                f'<rect class="{cls}" x="{x:.1f}" y="{top + plot_h - bh:.1f}" '
                f'width="{bar_w:.1f}" height="{bh:.1f}" rx="2">'
                f"<title>{_e(_short_day(p.day))} {tag} {_e(format_span(sec))}</title></rect>"
            )
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 10}" text-anchor="middle">{_e(_short_day(p.day))}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def render_html(stats: DayStats, week: Sequence[WeekPoint]) -> str:
    """集計結果から 1 枚の HTML 文字列を作る（副作用なし）。"""
    title = f"作業時間の内訳 {_day_label(stats.day)}"
    cards = "".join(
        [
            _card("作業時間", format_span(stats.worked_s)),
            _card("集中時間", format_span(stats.focus_s)),
            _card("最長の連続集中", format_span(stats.longest_focus_s)),
            _card("ウィンドウの切り替え", f"{stats.switches}回"),
        ]
    )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<title>{_e(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<main>
<h1>作業時間の内訳</h1>
<p class="date">{_e(_day_label(stats.day))}</p>
<div class="cards">{cards}</div>
<section>
<h2>時間帯別の作業時間</h2>
{_hour_chart(stats.per_hour)}
</section>
<section>
<h2>アプリ別の時間（上位{TOP_APPS}件）</h2>
{_app_chart(stats.per_app)}
</section>
<section>
<h2>直近7日の作業時間と集中時間</h2>
<p class="legend"><i class="b1" style="background:var(--bar)"></i>作業時間<i style="background:var(--bar2)"></i>集中時間</p>
{_week_chart(week)}
</section>
</main>
</body>
</html>
"""


def report_path(day: date, out_dir: Path | None = None) -> Path:
    base = out_dir if out_dir is not None else Config.data_dir() / "reports"
    return base / f"screentime-{day:%Y%m%d}.html"


def write_report(
    store: Store,
    day: date,
    out_dir: Path | None = None,
    now: float | None = None,
    open_browser: bool = True,
) -> Path:
    """集計して HTML を書き出し、必要なら既定のブラウザで開く。

    `open_browser=False` のときは `os.startfile` を呼ばない（テスト・確認用）。
    """
    now = time.time() if now is None else now
    days = week_day_stats(store, day, now)
    stats = days[-1]
    week = [WeekPoint(s.day, s.worked_s, s.focus_s) for s in days]

    path = report_path(day, out_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(stats, week), encoding="utf-8")
    log.info("スクリーンタイムのレポートを書き出しました: %s", path)

    if open_browser:
        os.startfile(str(path))  # type: ignore[attr-defined]  # Windows 専用
    return path

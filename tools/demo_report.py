#!/usr/bin/env python3
"""公開用スクショのために、架空のデータでスクリーンタイムの HTML を作る。

    python tools/demo_report.py           HTML を作ってパスを表示する
    python tools/demo_report.py --open    作ったあと、既定のブラウザで開く

本物のデータフォルダ（%USERPROFILE%\\.desk-buddy）には一切触れない。
`DESK_BUDDY_HOME` を一時フォルダに向けてから desk_buddy を読み込み、
架空の 1 週間分のデータを一時 DB に入れて、本体と同じ関数でレポートを作る。
アプリ名は一般的なものだけで、ウィンドウタイトルは入れていない。
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

# desk_buddy を読み込む前に、データフォルダを一時フォルダへ向ける。
_WORK = Path(tempfile.gettempdir()) / "desk-buddy-demo"
_HOME = _WORK / "home"
_HOME.mkdir(parents=True, exist_ok=True)
os.environ["DESK_BUDDY_HOME"] = str(_HOME)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from desk_buddy.report.html import write_report  # noqa: E402
from desk_buddy.store import Event, Session, Store  # noqa: E402

# (開始時刻 時, 分, 長さ 分, 集中か, [(アプリ, 重み), ...])
_CODE = [("Code", 6), ("Terminal", 2), ("chrome", 2)]
_DOCS = [("chrome", 5), ("Slack", 2), ("Code", 1)]
_DESIGN = [("Figma", 6), ("chrome", 2), ("Slack", 1)]
_CHAT = [("Slack", 5), ("chrome", 3)]

_WEEKDAY = [
    (9, 10, 95, True, _CODE),
    (11, 0, 50, False, _DOCS),
    (13, 30, 80, True, _CODE),
    (15, 20, 60, False, _CHAT),
    (16, 30, 70, True, _DESIGN),
    (20, 0, 60, True, _CODE),
]
_WEEKEND = [
    (10, 30, 70, True, _CODE),
    (14, 0, 45, False, _DOCS),
    (21, 0, 40, False, _DESIGN),
]


def _pick(rng: random.Random, choices: list[tuple[str, int]]) -> str:
    apps, weights = zip(*choices)
    return rng.choices(apps, weights=weights, k=1)[0]


def _fill_day(store: Store, day: date, rng: random.Random) -> None:
    blocks = _WEEKEND if day.weekday() >= 5 else _WEEKDAY
    for hour, minute, length_min, focus, choices in blocks:
        # 日ごとに少しだけずらして、毎日同じ形にならないようにする。
        shift = rng.randint(-10, 10)
        length_min = max(20, length_min + rng.randint(-15, 15))
        start = datetime(day.year, day.month, day.day, hour, minute) + timedelta(minutes=shift)
        end = start + timedelta(minutes=length_min)

        t = start
        while t < end:
            store.add_event(Event(ts=int(t.timestamp()), kind="window", app=_pick(rng, choices)))
            # 集中しているブロックは切り替えが少ない。
            t += timedelta(seconds=rng.randint(240, 420) if focus else rng.randint(60, 200))

        state = "FLOW" if focus else "NORMAL"
        store.add_session(
            Session(
                start_ts=int(start.timestamp()),
                end_ts=int(end.timestamp()),
                project=None,
                summary="架空のセッション",
                metrics={"state": state},
            )
        )


def build_demo_report(open_browser: bool = False) -> Path:
    """架空の 1 週間分を一時 DB に入れ、今日を最終日とするレポートを書き出す。"""
    db_path = _WORK / "demo.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)

    rng = random.Random(20260401)  # 固定シード。何度作っても同じ絵になる。
    today = date.today()
    # 「今」は今日の 23:59 にそろえる。今日の分も最後まで表示するため。
    now = datetime(today.year, today.month, today.day, 23, 59).timestamp()

    with Store(db_path=db_path) as store:
        for offset in range(6, -1, -1):
            _fill_day(store, today - timedelta(days=offset), rng)
        path = write_report(
            store,
            today,
            out_dir=_WORK / "reports",
            now=now,
            open_browser=open_browser,
        )
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="架空のデータでスクリーンタイムの HTML を作る")
    parser.add_argument("--open", action="store_true", help="作ったあと、ブラウザで開く")
    args = parser.parse_args()

    path = build_demo_report(open_browser=args.open)
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

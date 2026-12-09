"""声かけトリガーの動作デモ.

90 分や 7 日を待たずにトリガーを確認するための道具。条件そのものを注入して、
**本物の NudgeEngine に本物の判定をさせ、本物の吹き出しを出す**。
文面をハードコードして見せるようなことはしない。

2 部構成:

1. 8 つのトリガーが順に発火するのを、マスコットの吹き出しで見せる
2. 「出てはいけない場面で出ない」ことを確認する（こちらが設計の本体）

センサースレッドは動かさない（`app.start()` を呼ばない）。動かすと
実際の入力や離席で `work_since`（連続作業の開始時刻）が動いてしまい、
「1 時間続けて作業」の条件を保てないため。

    python tools/demo_triggers.py
    python tools/demo_triggers.py --no-gui     吹き出しを出さず結果だけ
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from desk_buddy.app import DeskBuddyApp
from desk_buddy.brain.triggers import Context
from desk_buddy.config import DEFAULTS
from desk_buddy.privacy import PrivacyGuard
from desk_buddy.store import Store

HOLD_S = 6.0
ROOT = Path(__file__).resolve().parents[1]

#: デモでは予算切れで後半が出なくなるのを避けるため多めにする。
#: 予算そのものの効き目は第 2 部で別に確認する。
DEMO_BUDGET = 50


# ----------------------------------------------------------------------
# 条件の注入
# ----------------------------------------------------------------------

def _write_hook(app: DeskBuddyApp, **fields: object) -> None:
    """フックが書き込むのと同じ 1 行を JSONL に追記する.

    つまり実際のフック経路をそのまま通しており、判定はアプリ側が行う。
    """
    path: Path = app._cc_reader._path  # type: ignore[attr-defined]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": int(time.time()), **fields}) + "\n")


def _at_local(hour: int, minute: int, days: int = 0) -> float:
    """今日（または days 日後）のローカル時刻 hh:mm を unix 時刻で返す."""
    d = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (d + timedelta(days=days)).timestamp()


def _feed_stuck_signals(app: DeskBuddyApp, now: float) -> None:
    """STUCK 判定になる 2 秒バケット列を流し込む.

    入力はそこそこある(50%)、ウィンドウ往復が多い(8回)、しかし保存が 0。
    「書いては消している」状態。
    """
    for i in range(150):
        app._offer(("signal", {
            "ts": now - (150 - i) * 2.0,
            "had_input": i % 2 == 0,
            "app_changed": i < 8,
            "saved": False,
        }))


def arm_cc_permission(app: DeskBuddyApp, now: float) -> None:
    _write_hook(app, event="Notification")


def arm_stuck_loop(app: DeskBuddyApp, now: float) -> None:
    _feed_stuck_signals(app, now)
    app.tick(now)                      # ここで STUCK に入り、開始時刻が記録される
    app._stuck_since = now - 11 * 60   # その開始を 11 分前に見立てる


def arm_test_fail_streak(app: DeskBuddyApp, now: float) -> None:
    for _ in range(3):
        _write_hook(app, event="PostToolUse", tool_name="Bash", ok=False)


def arm_project_resume(app: DeskBuddyApp, now: float) -> None:
    # 8 日前に最後に触った、という記録を facts に置いてから本物の判定を通す
    app.store.set_fact("project_last_seen:desk-buddy", str(int(now - 8 * 86400)))
    app._detect_project_resume(now, "desk-buddy")


def arm_cc_session_idle(app: DeskBuddyApp, now: float) -> None:
    _write_hook(app, event="Stop")
    app.tick(now)                                   # Stop を取り込ませる
    app._cc_state._stopped_at -= 200                # 応答から 200 秒経ったことにする


def arm_work_break(app: DeskBuddyApp, now: float) -> None:
    app._work_since = now - 61 * 60


def arm_idle_return(app: DeskBuddyApp, now: float) -> None:
    app._idle_returned_from_s = 32 * 60


def arm_late_night(app: DeskBuddyApp, now: float) -> None:
    # 判定時刻を翌日 0:30 に飛ばすので、その間は休んでいた扱いにする
    # （実際には観測の空白で連続作業の計測が 0 に戻る）。
    app._work_since = None


#: (見出し, 期待するトリガー, 仕込み, 判定に使う時刻)
SCENARIOS: list[tuple[str, str, Callable[[DeskBuddyApp, float], None], Callable[[], float]]] = [
    ("Claude Code の確認待ち",      "cc_permission",    arm_cc_permission,    time.time),
    ("10 分以上手が止まっている",   "stuck_loop",       arm_stuck_loop,       time.time),
    ("テストが 3 回続けて失敗",     "test_fail_streak", arm_test_fail_streak, time.time),
    ("7 日ぶりのプロジェクト",      "project_resume",   arm_project_resume,   time.time),
    ("Claude Code の返事を 3 分放置", "cc_session_idle", arm_cc_session_idle,  time.time),
    ("1 時間続けて作業",            "work_break",       arm_work_break,       time.time),
    ("30 分以上の離席から復帰",     "idle_return",      arm_idle_return,      time.time),
    ("0 時を回った",                "late_night",       arm_late_night,       lambda: _at_local(0, 30, days=1)),
]


def make_app(tmp: Path, budget: int = DEMO_BUDGET) -> tuple[DeskBuddyApp, Store]:
    cc = tmp / "cc_events.jsonl"
    cc.touch()
    cfg = dict(DEFAULTS)
    cfg["nudge_budget_per_day"] = budget
    store = Store(tmp / f"demo-{tmp.name}.db")
    app = DeskBuddyApp(config=cfg, store=store, guard=PrivacyGuard(cfg), cc_events_path=cc)
    app._cc_reader.poll()
    return app, store


# ----------------------------------------------------------------------
# 第 1 部: 発火する
# ----------------------------------------------------------------------

def run_firing(gui: bool) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="db-demo-fire-"))
    app, store = make_app(tmp)

    window = machine = None
    if gui:
        from desk_buddy.presence.sprite import SpriteSet
        from desk_buddy.presence.state import StateMachine
        from desk_buddy.presence.window import MascotWindow
        window = MascotWindow(SpriteSet(ROOT / "assets"), app.config)
        machine = StateMachine()

    results: list[tuple[str, str, str, str]] = []
    st = {"i": 0, "phase": "arm", "until": 0.0}

    def advance() -> bool:
        """1 シナリオ進める。全部終わったら False を返す。"""
        i = st["i"]
        if i >= len(SCENARIOS):
            return False
        label, expect, arm, now_fn = SCENARIOS[i]
        now = now_fn()

        if st["phase"] == "arm":
            arm(app, now)
            st["phase"] = "wait"

        intent = app.tick(now)
        if machine is not None:
            machine.set_base(intent.base_state)

        if st["phase"] == "wait" and intent.nudge is not None:
            got = intent.nudge.trigger_id
            results.append((label, expect, got, intent.nudge.message))
            mark = "OK " if got == expect else "!! "
            print(f"  {mark}{label:28} -> {got:18} 「{intent.nudge.message}」")
            if window is not None and machine is not None:
                machine.push_temp("talking", HOLD_S)
                window.say(intent.nudge.message, ttl_s=HOLD_S)
                st["until"] = time.time() + HOLD_S
                st["phase"] = "hold"
            else:
                # 次のシナリオへ進めるため、表示中扱い（次の発火を止める時刻）を解除する。
                app._bubble_until = 0.0  # type: ignore[attr-defined]
                st["i"] += 1
                st["phase"] = "arm"
        elif st["phase"] == "wait":
            results.append((label, expect, "(発火せず)", ""))
            print(f"  !! {label:28} -> 発火せず")
            st["i"] += 1
            st["phase"] = "arm"
        elif st["phase"] == "hold" and time.time() >= st["until"]:
            app._bubble_until = 0.0  # type: ignore[attr-defined]
            st["i"] += 1
            st["phase"] = "arm"

        if machine is not None and window is not None:
            window.set_state(machine.tick(time.time()))
        return True

    print("\n【第 1 部】8 つのトリガーが発火するか")
    print("-" * 74)

    if gui and window is not None:
        def step() -> None:
            if not advance():
                window.stop()
                return
            window.root.after(400, step)
        window.root.after(500, step)
        window.run()
    else:
        while advance():
            pass

    store.close()
    ok = sum(1 for _, e, g, _ in results if e == g)
    print("-" * 74)
    print(f"  {ok} / {len(SCENARIOS)} 一致")
    return len(SCENARIOS) - ok


# ----------------------------------------------------------------------
# 第 2 部: 出てはいけない場面で出ない
# ----------------------------------------------------------------------

def _ctx(now: float, **over: object) -> Context:
    base = dict(
        now=now, signals=None, blind=False, observation_level="META",
        muted_until=0.0, quiet_hours=[], stuck_since=None, work_since=None,
        idle_returned_from_s=None, cc_permission_pending=False, cc_idle_since=None,
        test_fail_streak=0, resumed_project=None,
    )
    base.update(over)
    return Context(**base)  # type: ignore[arg-type]


def run_suppression() -> int:
    from desk_buddy.brain.signals import Signals

    print("\n【第 2 部】出てはいけない場面で出ないか")
    print("-" * 74)

    flow = Signals(ts=0, active_ratio=0.9, switches=0, saves=3, flow_score=0.9, state="FLOW")
    now = time.time()
    fails = 0

    cases = [
        ("集中中(FLOW)は P2 を出さない", True,
         dict(signals=flow, idle_returned_from_s=32 * 60)),
        ("集中中(FLOW)でも P0 は出す", False,
         dict(signals=flow, cc_permission_pending=True)),
        ("blind 中は P2 を出さない", True,
         dict(blind=True, idle_returned_from_s=32 * 60)),
        ("blind 中でも P0 は出す", False,
         dict(blind=True, cc_permission_pending=True)),
        ("ミュート中は P2 を出さない", True,
         dict(muted_until=now + 600, idle_returned_from_s=32 * 60)),
        ("静音時間帯は P2 を出さない", True,
         dict(quiet_hours=[("00:00", "23:59")], idle_returned_from_s=32 * 60)),
    ]

    for label, want_silent, over in cases:
        tmp = Path(tempfile.mkdtemp(prefix="db-demo-sup-"))
        app, store = make_app(tmp)
        got = app._engine.evaluate(_ctx(now, **over))
        silent = got is None
        ok = silent == want_silent
        fails += 0 if ok else 1
        state = "出ない" if silent else f"出た({got.trigger_id})"
        print(f"  {'OK ' if ok else '!! '}{label:32} -> {state}")
        store.close()

    # 予算切れ: P2 は残り 3 未満で出なくなり、P0 は貫通する
    tmp = Path(tempfile.mkdtemp(prefix="db-demo-bud-"))
    app, store = make_app(tmp, budget=2)
    got_p2 = app._engine.evaluate(_ctx(now, idle_returned_from_s=32 * 60))
    got_p0 = app._engine.evaluate(_ctx(now, cc_permission_pending=True))
    for label, got, want_silent in (
        ("予算残 2 では P2 を出さない", got_p2, True),
        ("予算残 2 でも P0 は出す", got_p0, False),
    ):
        silent = got is None
        ok = silent == want_silent
        fails += 0 if ok else 1
        state = "出ない" if silent else f"出た({got.trigger_id})"
        print(f"  {'OK ' if ok else '!! '}{label:32} -> {state}")
    store.close()

    print("-" * 74)
    print(f"  {8 - fails} / 8 期待どおり")
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-gui", action="store_true", help="吹き出しを出さず結果だけ表示する")
    args = ap.parse_args()

    print("=" * 74)
    print(" 声かけトリガーのデモ  （一時 DB を使うので実データは汚れません）")
    print("=" * 74)

    fails = run_firing(gui=not args.no_gui)
    fails += run_suppression()

    print()
    print("すべて期待どおり" if fails == 0 else f"期待と違う結果: {fails} 件")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())

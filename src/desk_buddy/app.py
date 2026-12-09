"""アプリ本体の配線.

Sensor / Brain / Presence を1本に繋ぐ層。

## スレッド境界

ここが配線で唯一むずかしい所なので、方針を明示しておく。

- `SensorHub` は **専用スレッド** で回り、`on_signal` / `on_blind_change` を
  そのスレッドから呼ぶ
- tkinter は **メインスレッドからしか触ってはならない**
- したがってセンサー側のコールバックは `queue.Queue` に積むだけにして、
  メインスレッド（GUI の `after` ループ、またはロガーモードの while ループ）が
  それを引き取る

`DeskBuddyApp.tick()` は **GUI に一切依存しない**。返した `UiIntent` を
どう表示するかは呼び出し側の責任で、そのおかげで頭脳部分をヘッドレスに
テストできる。

## Brain を別スレッドにしない理由

ルール評価も 5 分要約も、小さなデータに対する純粋な Python 処理でしかない。
スレッドを増やすと Context の共有に必ずロックが要るようになり、
得られるものより失うもののほうが大きい。`tick()` の中で同期的に回す。
"""

from __future__ import annotations

import logging
import queue
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from desk_buddy.brain.budget import InterruptBudget
from desk_buddy.brain.signals import SignalWindow, Signals
from desk_buddy.brain.summarizer import summarize
from desk_buddy.brain.triggers import Context, FiredNudge, NudgeEngine, in_quiet_hours
from desk_buddy.config import Config
from desk_buddy.integrations.cc_hooks import CCEventReader, CCState
from desk_buddy.privacy import ObservationLevel, PrivacyGuard
from desk_buddy.report.screentime import DayStats, day_stats, format_span, local_day
from desk_buddy.sensors.hub import SensorHub
from desk_buddy.store import Store

log = logging.getLogger(__name__)

#: セッション要約を畳む間隔（秒）。LLM は使わないので短くても費用は増えない。
SUMMARY_INTERVAL_S = 300.0

#: 「久しぶりに触った」と判定する日数。
PROJECT_RESUME_DAYS = 7

#: 30 分以上離れていたら「離席から復帰」とみなす。
IDLE_RETURN_MIN_S = 30 * 60

#: 連続失敗を声かけに使う閾値（triggers.py の test_fail_streak と揃える）。
FAIL_STREAK_THRESHOLD = 3

#: 入力がこれだけ途切れたら「休憩を取った」とみなし、連続作業の計測を 0 に戻す。
#: 観測の間隔がこれ以上空いた（スリープなど）ときも同じ扱いにする。
BREAK_RESET_S = 5 * 60

#: 連続作業がこれだけ続くたびに、目を休める仕草を見せる（20-20-20 ルールの 20 分）。
EYE_REST_INTERVAL_S = 20 * 60

#: 目を休める仕草（目を閉じる）を見せる長さ。遠くを 20 秒見る目安に合わせる。
EYE_REST_GESTURE_S = 20.0

#: stuck_loop（10分以上手が止まっている）の吹き出しは長めに表示する。
STUCK_LOOP_DISPLAY_S = 600.0

#: stuck_loop の吹き出しを早めに閉じてよくなるまでの最短表示時間（秒）。
#: これより短い時間では、状態が STUCK でなくなってもまだ引っ込めない。
STUCK_LOOP_MIN_DISPLAY_S = 60.0


def display_seconds(text: str) -> float:
    """文章量から吹き出しの表示秒数を決める（純粋関数）。

    日本語は1秒あたり約4文字読める想定（1文字 = 0.25秒）。短い一言が
    一瞬で消えたり、長い文章が読み切る前に消えたりしないよう、
    8〜30 秒の範囲に収める。
    """
    return min(30.0, max(8.0, 4.0 + 0.25 * len(text)))


@dataclass(frozen=True)
class UiIntent:
    """`tick()` の結果。呼び出し側が表示に反映する."""

    base_state: str
    """Presence の基底状態: blind|sleeping|focus|idle"""

    nudge: FiredNudge | None = None
    """発火した吹き出し（無ければ None）."""

    signals: Signals | None = None

    display_s: float = 0.0
    """`nudge` が発火したティックでの吹き出し表示秒数。`nudge` が None なら 0.0。"""

    hide_bubble: bool = False
    """True なら、表示中の吹き出しを早めに閉じるべき（stuck_loop の早期クローズ用）。"""

    eye_rest: bool = False
    """True なら、目を休める仕草（目を閉じる）を `EYE_REST_GESTURE_S` 秒見せる。
    吹き出しは出さず、DB にも書かず、割り込み予算にも数えない。"""


class DeskBuddyApp:
    """センサー・頭脳・表示をまとめる本体."""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        store: Store | None = None,
        guard: PrivacyGuard | None = None,
        cc_events_path: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._config = config if config is not None else asdict(Config.load())

        self._store = store if store is not None else Store()
        self._owns_store = store is None
        self._guard = guard if guard is not None else PrivacyGuard(self._config)

        # センサースレッド -> メインスレッドの唯一の受け渡し口。
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=10_000)
        self._hub = SensorHub(self._store, self._guard, self._config)
        self._hub.on_signal(lambda sig: self._offer(("signal", sig)))
        self._hub.on_blind_change(lambda blind, reason: self._offer(("blind", (blind, reason))))

        self._signals = SignalWindow(
            bucket_s=float(self._config.get("poll_interval_s", 2.0))
        )
        self._budget = InterruptBudget(
            per_day=int(self._config.get("nudge_budget_per_day", 8)), clock=clock
        )
        self._engine = NudgeEngine(self._store, self._budget)

        self._cc_reader = CCEventReader(cc_events_path)
        self._cc_state = CCState()

        # --- Context を組み立てるための追跡状態 -------------------------
        now = clock()
        self._blind = False
        self._blind_reason: str | None = None
        self._last_signals: Signals | None = None
        self._stuck_since: float | None = None
        self._work_since: float | None = None
        self._eye_since: float | None = None
        self._last_signal_ts: float | None = None
        self._idle_returned_from_s: float | None = None
        self._prev_idle_s: float = 0.0
        self._resumed_project: str | None = None
        self._cc_permission_reported = False
        self._fail_streak_reported = False
        self._muted_until: float = 0.0
        self._last_summary_at: float = now
        self._summary_start: float = now
        # 表示中の吹き出しがある間は次の発火をしない、という挙動を時刻だけで管理する。
        self._bubble_until: float = 0.0
        self._bubble_trigger_id: str | None = None
        self._bubble_shown_at: float = 0.0

    # ------------------------------------------------------------------
    # ライフサイクル
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._cc_reader.poll()  # 起動前の履歴は流し込まない
        self._hub.start()
        log.info("desk-buddy を開始しました（観測レベル: %s）", self._guard.describe())

    def close(self) -> None:
        try:
            self._hub.stop()
        finally:
            if self._owns_store:
                self._store.close()
        log.info("desk-buddy を停止しました")

    def __enter__(self) -> "DeskBuddyApp":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # センサースレッドからの受け取り
    # ------------------------------------------------------------------

    def _offer(self, item: tuple[str, Any]) -> None:
        """センサースレッドから呼ばれる。**ここでブロックしてはならない。**

        キューが溢れるのは表示側が止まっているときで、そのとき古い観測を
        待つ意味はない。捨ててセンサーを回し続けるほうが正しい。
        """
        try:
            self._events.put_nowait(item)
        except queue.Full:
            log.warning("イベントキューが一杯です。1件破棄しました")

    def _drain(self, now: float) -> None:
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                return

            if kind == "blind":
                self._blind, self._blind_reason = payload
            elif kind == "signal":
                self._apply_signal(now, payload)

    def _apply_signal(self, now: float, sig: dict[str, Any]) -> None:
        had_input = bool(sig.get("had_input"))
        app_changed = bool(sig.get("app_changed"))
        saved = bool(sig.get("saved"))
        idle_s = float(sig.get("idle_s", 0.0))
        ts = float(sig.get("ts", now))

        self._signals.add(
            ts,
            had_input=had_input,
            app_changed=app_changed,
            saved=saved,
        )

        # 連続作業の計測。アプリを切り替えても続け、5 分以上の離席
        # （またはスリープなどで観測が途切れた）ときだけ 0 に戻す。
        gap = ts - self._last_signal_ts if self._last_signal_ts is not None else 0.0
        self._last_signal_ts = ts
        if idle_s >= BREAK_RESET_S or gap >= BREAK_RESET_S:
            self._work_since = None
            self._eye_since = None
        if had_input and idle_s < BREAK_RESET_S:
            if self._work_since is None:
                self._work_since = ts
            if self._eye_since is None:
                self._eye_since = ts

        # 長く離席していた状態から入力が戻った瞬間を一度だけ拾う
        if had_input and self._prev_idle_s >= IDLE_RETURN_MIN_S:
            self._idle_returned_from_s = self._prev_idle_s
        self._prev_idle_s = idle_s

    # ------------------------------------------------------------------
    # 5 分ごとの要約（LLM は使わない）
    # ------------------------------------------------------------------

    def _maybe_summarize(self, now: float, signals: Signals | None) -> None:
        if now - self._last_summary_at < SUMMARY_INTERVAL_S:
            return

        start, end = int(self._summary_start), int(now)
        try:
            events = self._store.recent_events(start)
            session = summarize(events, start, end, signals)
            self._store.add_session(session)
            self._detect_project_resume(now, session.project)
        except Exception:  # noqa: BLE001 — 要約の失敗で常駐を止めない
            log.exception("セッション要約に失敗しました")
        finally:
            self._last_summary_at = now
            self._summary_start = now

    def _detect_project_resume(self, now: float, project: str | None) -> None:
        """久しぶりに触ったプロジェクトを検出する.

        最終接触時刻は `facts` テーブルに持たせる。ここは 5 分に 1 回しか
        走らないので、DB を引く程度の重さは問題にならない。
        """
        if not project:
            return
        key = f"project_last_seen:{project}"
        try:
            previous = self._store.get_fact(key)
            if previous is not None:
                gap_days = (now - float(previous)) / 86400.0
                if gap_days >= PROJECT_RESUME_DAYS:
                    self._resumed_project = project
            self._store.set_fact(key, str(int(now)))
        except (ValueError, TypeError):
            # 壊れた値は上書きして復旧させる
            self._store.set_fact(key, str(int(now)))

    # ------------------------------------------------------------------
    # 1 ティック
    # ------------------------------------------------------------------

    def tick(self, now: float | None = None) -> UiIntent:
        """観測を取り込み、必要なら吹き出しを1つ返す。GUI には依存しない。"""
        now = self._clock() if now is None else now

        self._drain(now)

        for ev in self._cc_reader.poll():
            self._cc_state.apply(ev)

        signals = self._signals.snapshot(now)
        self._last_signals = signals

        # STUCK が始まった時刻を保持する（継続時間をトリガーが見る）
        if signals.state == "STUCK":
            if self._stuck_since is None:
                self._stuck_since = now
        else:
            self._stuck_since = None

        self._maybe_summarize(now, signals)

        # stuck_loop の吹き出しだけは、状態が STUCK でなくなり、かつ最短表示時間
        # (STUCK_LOOP_MIN_DISPLAY_S) を過ぎていれば、600 秒待たずに早めに閉じる。
        hide_bubble = (
            self._bubble_trigger_id == "stuck_loop"
            and now < self._bubble_until
            and (now - self._bubble_shown_at) >= STUCK_LOOP_MIN_DISPLAY_S
            and signals.state != "STUCK"
        )

        nudge = None
        display_s = 0.0
        if hide_bubble:
            # このティックでは早期クローズだけ行う。新規発火は次のティックから。
            self._bubble_until = now
            self._bubble_trigger_id = None
        elif now >= self._bubble_until:
            nudge = self._evaluate(now, signals)
            if nudge is not None:
                display_s = (
                    STUCK_LOOP_DISPLAY_S
                    if nudge.trigger_id == "stuck_loop"
                    else display_seconds(nudge.message)
                )
                self._bubble_until = now + display_s
                self._bubble_trigger_id = nudge.trigger_id
                self._bubble_shown_at = now
                # 一度使った一過性の材料はここで消費する
                self._idle_returned_from_s = None
                self._resumed_project = None
                if nudge.trigger_id == "cc_permission":
                    self._cc_permission_reported = True
                elif nudge.trigger_id == "test_fail_streak":
                    self._fail_streak_reported = True

        return UiIntent(
            base_state=self._derive_base_state(signals),
            nudge=nudge,
            signals=signals,
            display_s=display_s,
            hide_bubble=hide_bubble,
            eye_rest=nudge is None and self._eye_rest_due(now),
        )

    def _eye_rest_due(self, now: float) -> bool:
        """目を休める仕草を見せる時刻になったか。なったら次の 20 分を数え始める。

        仕草だけで声はかけないので、FLOW 中でも出す。観測していないとき、
        ミュート・静音時間帯、吹き出しを出している間は出さない（次のティックへ回す）。
        """
        if self._eye_since is None or (now - self._eye_since) < EYE_REST_INTERVAL_S:
            return False
        if self._blind or self._guard.level is ObservationLevel.OFF:
            return False
        if now < self._muted_until or now < self._bubble_until:
            return False
        quiet = [tuple(q) for q in self._config.get("quiet_hours", [])]
        if in_quiet_hours(now, quiet):
            return False
        self._eye_since = now
        return True

    def _evaluate(self, now: float, signals: Signals) -> FiredNudge | None:
        cc_idle_elapsed = self._cc_state.idle_since

        # 許可待ちは「立ち上がり」で 1 回だけ知らせる。
        # cc_permission は P0 でクールダウンを飛ばすため、pending が続く限り
        # 毎ティック発火してしまう（吹き出しが 30 秒ごとに出続ける）。
        # 解決するまで待つのは利用者なので、催促を繰り返しても意味がない。
        pending = self._cc_state.permission_pending
        if not pending:
            self._cc_permission_reported = False
        announce_permission = pending and not self._cc_permission_reported

        # 連続失敗も同じく、その連続について知らせるのは 1 回だけ。
        # 連続回数は成功するまで下がらないため、放置すると席を外して
        # 何時間経ってもクールダウンが明けるたびに同じ声かけを繰り返す。
        streak = self._cc_state.test_fail_streak
        if streak < FAIL_STREAK_THRESHOLD:
            self._fail_streak_reported = False
        announce_streak = streak if not self._fail_streak_reported else 0

        ctx = Context(
            now=now,
            signals=signals,
            blind=self._blind,
            observation_level=self._guard.level.value,
            muted_until=self._muted_until,
            quiet_hours=[tuple(q) for q in self._config.get("quiet_hours", [])],
            stuck_since=self._stuck_since,
            work_since=self._work_since,
            idle_returned_from_s=self._idle_returned_from_s,
            cc_permission_pending=announce_permission,
            # CCState は「Stop からの経過秒」を返すが Context は時刻を期待するので変換する
            cc_idle_since=(now - cc_idle_elapsed) if cc_idle_elapsed is not None else None,
            test_fail_streak=announce_streak,
            resumed_project=self._resumed_project,
        )
        try:
            return self._engine.evaluate(ctx)
        except Exception:  # noqa: BLE001 — 判定の失敗で常駐を止めない
            log.exception("トリガー判定に失敗しました")
            return None

    def _derive_base_state(self, signals: Signals) -> str:
        if self._blind or self._guard.level.value == "OFF":
            return "blind"
        if signals.state == "IDLE":
            return "sleeping"
        if signals.state == "FLOW":
            return "focus"
        return "idle"

    # ------------------------------------------------------------------
    # クリックされたときの一言
    # ------------------------------------------------------------------

    def status_text(self, now: float | None = None) -> str:
        """マスコットをクリックしたときに返す一言。

        ローカルに溜めたものだけで作る。ネットワークも LLM も使わないので、
        押した瞬間に返る。観測していないときは、中身を一切明かさない。

        点数や評価は付けない。状態の一言は FLOW / STUCK / IDLE のときだけで、
        NORMAL のときは出さない。続けて今日の積み上げ（作業時間と集中時間）を
        事実として伝える。
        """
        now = self._clock() if now is None else now

        if self._blind or self._guard.level is ObservationLevel.OFF:
            return "今は見てないよ"

        parts: list[str] = []
        sig = self._last_signals
        if sig is not None:
            state_line = {
                "FLOW": "集中してるね",
                "STUCK": "ちょっと詰まってる？",
                "IDLE": "ひと休み中かな",
            }.get(sig.state)
            if state_line:
                parts.append(state_line)

        totals = self._today_stats(now)
        if totals is not None and totals.worked_s >= 60:
            line = f"今日は {format_span(totals.worked_s)}"
            if totals.focus_s >= 60:
                line += f"、うち集中 {format_span(totals.focus_s)}"
            parts.append(line)

        parts.append(f"声かけの残りは {self.budget_remaining} 回")
        return "。".join(parts)

    def _today_stats(self, now: float) -> DayStats | None:
        """今日の集計。クリックされたときにだけ計算する（定期集計はしない）。"""
        try:
            return day_stats(self._store, local_day(now), now)
        except Exception:  # noqa: BLE001 — 表示のためだけに常駐を止めない
            log.exception("今日の集計に失敗しました")
            return None

    def mute_for(self, seconds: float) -> None:
        """一定時間だけ黙らせる（トレイの「30分黙る」用）."""
        self._muted_until = self._clock() + seconds
        log.info("%.0f 秒間ミュートしました", seconds)

    # ------------------------------------------------------------------
    # 参照用
    # ------------------------------------------------------------------

    @property
    def store(self) -> Store:
        return self._store

    @property
    def guard(self) -> PrivacyGuard:
        return self._guard

    @property
    def config(self) -> dict[str, Any]:
        return self._config

    @property
    def budget_remaining(self) -> int:
        return self._budget.remaining()

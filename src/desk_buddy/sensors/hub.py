"""全センサーをまとめて回すハブ.

**Store への書き込みはこのモジュールだけが行う。** window / idle / files の
各センサーは PrivacyGuard を通した安全な値だけを扱い、Store には直接触れない。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from desk_buddy.config import DEFAULTS
from desk_buddy.privacy import PrivacyGuard, WindowObservation
from desk_buddy.sensors.files import FileWatcher
from desk_buddy.sensors.idle import IdleTracker
from desk_buddy.sensors.window import read_foreground_window
from desk_buddy.store import Event, Store

log = logging.getLogger(__name__)

#: 活動率の算出に使う履歴窓の長さ（秒）
_IDLE_WINDOW_S: float = 300.0


class SensorHub:
    """window / idle / files センサーを束ねて回すループ.

    専用スレッドで ``poll_interval_s`` ごとにポーリングし、ウィンドウが
    *変わったとき* だけ Store に書き込む。ファイル保存イベントは
    ``FileWatcher`` から非同期にコールバックされるが、Store への書き込みは
    このクラス（の ``_on_file_event``）を経由するため、書き込み口は一つに
    保たれる。
    """

    def __init__(self, store: Store, guard: PrivacyGuard, config: dict) -> None:
        self._store = store
        self._guard = guard
        self._config = config

        self._poll_interval_s: float = float(
            config.get("poll_interval_s", DEFAULTS["poll_interval_s"])
        )
        self._idle = IdleTracker(bucket_s=self._poll_interval_s, window_s=_IDLE_WINDOW_S)

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._blind_cbs: list[Callable[[bool, str | None], None]] = []
        self._signal_cbs: list[Callable[[dict], None]] = []

        self._last_blind: bool | None = None
        self._last_window_key: tuple[str | None, str | None] | None = None

        self._saved_lock = threading.Lock()
        self._saved_since_last_tick = False

        self._files = FileWatcher(config, guard, sink=self._on_file_event)

    # --- 購読 -----------------------------------------------------------

    def on_blind_change(self, cb: Callable[[bool, str | None], None]) -> None:
        """blind 状態が変わったとき ``(blind, reason)`` で呼ばれるコールバックを登録する."""
        self._blind_cbs.append(cb)

    def on_signal(self, cb: Callable[[dict], None]) -> None:
        """毎ティックの生シグナルを受け取るコールバックを登録する."""
        self._signal_cbs.append(cb)

    # --- ライフサイクル ----------------------------------------------------

    def start(self) -> None:
        """ファイル監視を起動し、ポーリング用の専用スレッドを開始する."""
        if self._files.available:
            self._files.start()
        else:
            log.warning("watchdog が利用できないため、ファイル監視を無効化します")

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="desk-buddy-sensor-hub", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """スレッドを協調的に終了させ、Store を flush する.

        ``kill`` はしない。``threading.Event`` で停止を通知し、実行中の
        ティックが終わるのを待つ。
        """
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=self._poll_interval_s * 3 + 5.0)
            self._thread = None
        self._files.stop()
        self._store.flush()

    # --- ポーリングループ ---------------------------------------------------

    def _run(self) -> None:
        while not self._stop_event.wait(self._poll_interval_s):
            try:
                self._tick()
            except Exception:  # noqa: BLE001 — 常駐スレッドを例外で落とさない
                log.exception("センサーのポーリングに失敗しました")

    def _tick(self) -> None:
        """1 回分のポーリングを実行する（テストからも直接呼べる）."""
        now = time.time()
        ts = int(now)

        had_input = self._idle.tick(now)

        app_changed = False
        raw = read_foreground_window()
        if raw is not None:
            obs = self._guard.inspect_window(ts, raw.app, raw.title, path=None)
            app_changed = self._handle_window_observation(obs)

        with self._saved_lock:
            saved = self._saved_since_last_tick
            self._saved_since_last_tick = False

        signal: dict[str, Any] = {
            "ts": ts,
            "had_input": had_input,
            "app_changed": app_changed,
            "saved": saved,
            "idle_s": self._idle.idle_seconds(),
        }
        for cb in self._signal_cbs:
            self._safe_call(cb, signal)

    def _handle_window_observation(self, obs: WindowObservation) -> bool:
        """観測結果を処理し、Store に書くべきなら書く. 変化があったかを返す."""
        if obs.blind != self._last_blind:
            self._last_blind = obs.blind
            for cb in self._blind_cbs:
                self._safe_call(cb, obs.blind, obs.reason)

        if not obs.should_store:
            # blind な観測は Store にもコールバック（on_signal 以外）にも渡さない
            return False

        key = (obs.app, obs.title)
        changed = key != self._last_window_key
        if changed:
            self._last_window_key = key
            self._store.add_event(
                Event(
                    ts=obs.ts,
                    kind="window",
                    app=obs.app,
                    title=obs.title,
                    path=obs.path,
                    meta={"title_suppressed": obs.title_suppressed},
                )
            )
        return changed

    def _on_file_event(self, ev: Event) -> None:
        """``FileWatcher`` からのコールバック. Store に書く唯一の経路を通す."""
        with self._saved_lock:
            self._saved_since_last_tick = True
        self._store.add_event(ev)

    @staticmethod
    def _safe_call(cb: Callable[..., None], *args: object) -> None:
        try:
            cb(*args)
        except Exception:  # noqa: BLE001 — 購読者側の例外でハブを落とさない
            log.exception("コールバックの実行に失敗しました")

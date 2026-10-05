"""Sensor 層のテスト.

この層は「キー入力の内容を取らない」「Store には PrivacyGuard を通した
ものしか書かない」という不変条件が壊れると事故になるため、正常系より
遮断・ラップ吸収・除外判定を重点的にテストする。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from desk_buddy.config import DEFAULTS
from desk_buddy.privacy import PrivacyGuard
from desk_buddy.sensors.files import FileWatcher, is_excluded
from desk_buddy.sensors.hub import SensorHub
from desk_buddy.sensors.idle import IdleTracker, idle_ms_since_last_input
from desk_buddy.sensors.window import RawWindow, read_foreground_window
from desk_buddy.store.db import Store

# --- idle: GetTickCount のラップ ----------------------------------------------


def test_idle_ms_wrap_does_not_go_negative() -> None:
    """32bit tick カウンタがラップした直後でも、経過時間は非負の小さい値になる.

    シナリオ: 最後の入力は「ラップ直前」(dwTime = 0xFFFFFFF0, つまり残り16ms
    でラップする直前)。その後 100ms 経過して現在時刻はラップ後の 84
    (=100-16) 相当。素朴な符号あり引き算だと (84 - 0xFFFFFFF0) は巨大な
    負の値になってしまうが、32bit 符号なし演算で吸収すれば 100ms 前後の
    正しい正の値になるはずである。
    """
    last_dwtime = 0xFFFFFFF0  # ラップ16ms前
    now64_after_wrap = 0x1_0000_0000 + 84  # ラップして84ms経過した64bit tick

    idle_ms = idle_ms_since_last_input(
        get_tick64=lambda: now64_after_wrap,
        get_last_input=lambda: last_dwtime,
    )

    assert idle_ms >= 0
    assert idle_ms == 100  # 16ms(ラップまで) + 84ms(ラップ後)


def test_idle_ms_wrap_far_future_still_non_negative() -> None:
    """now64 の下位32bitが last_dwtime よりずっと小さい値でも負にならない."""
    last_dwtime = 4_000_000_000  # 32bit範囲内の大きな値
    now64 = 0x2_0000_0032  # 下位32bitは 50 (ラップを2回跨いだ想定)

    idle_ms = idle_ms_since_last_input(
        get_tick64=lambda: now64,
        get_last_input=lambda: last_dwtime,
    )

    assert idle_ms >= 0


def test_idle_tracker_tick_uses_injected_provider_across_wrap() -> None:
    """IdleTracker.tick がラップ跨ぎの idle_ms でも例外を出さず bool を返す."""
    calls = iter([0xFFFFFFF0, 50])  # 1回目: ほぼラップ直前, 2回目: ラップ後わずか

    def provider() -> int:
        try:
            return next(calls)
        except StopIteration:
            return 50

    tracker = IdleTracker(bucket_s=2.0, window_s=10.0, idle_ms_provider=provider)
    # 1回目は idle_ms が非常に大きい(=入力なし)
    assert tracker.tick(0.0) is False
    # 2回目はラップ後で idle_ms が小さい(=入力あり)
    assert tracker.tick(2.0) is True
    assert tracker.idle_seconds() >= 0


# --- idle: active_ratio が古いバケットを保持しない -----------------------------


def test_active_ratio_drops_buckets_older_than_window() -> None:
    """window_s を超えた古いバケットは active_ratio の計算に残らない."""
    state = {"had_input": True}

    def provider() -> int:
        return 0 if state["had_input"] else 999_999

    bucket_s = 1.0
    window_s = 3.0  # maxlen = 3
    tracker = IdleTracker(bucket_s=bucket_s, window_s=window_s, idle_ms_provider=provider)

    # 最初の5バケットは「入力あり」
    for i in range(5):
        tracker.tick(float(i))

    # 直近3バケット分は「入力なし」に切り替える
    state["had_input"] = False
    for i in range(5, 10):
        tracker.tick(float(i))

    # 窓は直近3バケットしか保持しないので、比率は 0.0 になるはず
    # （古い「入力あり」バケットが混ざっていたら 0.0 にならない）
    assert tracker.active_ratio() == 0.0


def test_active_ratio_empty_history_is_zero() -> None:
    tracker = IdleTracker(bucket_s=1.0, window_s=5.0)
    assert tracker.active_ratio() == 0.0


def test_bucket_s_must_be_positive() -> None:
    with pytest.raises(ValueError):
        IdleTracker(bucket_s=0.0)


# --- files: 除外判定 -----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        r"C:\dev\web\node_modules\pkg\index.js",
        r"C:\dev\web\node_modules\.bin\tsc",
        r"C:\dev\repo\.git\objects\ab\cd1234",
        r"C:\dev\repo\__pycache__\mod.cpython-312.pyc",
        r"C:\dev\repo\.venv\Lib\site-packages\foo.py",
        r"C:\dev\repo\dist\bundle.js",
    ],
)
def test_excluded_paths_are_rejected(path: str) -> None:
    assert is_excluded(path, DEFAULTS["watch_excludes"]) is True


@pytest.mark.parametrize(
    "path",
    [
        r"C:\dev\web\src\App.tsx",
        r"C:\dev\repo\README.md",
        r"C:\dev\automation\desk-buddy\src\desk_buddy\sensors\hub.py",
    ],
)
def test_normal_paths_are_not_excluded(path: str) -> None:
    assert is_excluded(path, DEFAULTS["watch_excludes"]) is False


def test_file_watcher_reports_availability() -> None:
    guard = PrivacyGuard()
    watcher = FileWatcher({"watch_roots": [], "watch_excludes": []}, guard, sink=lambda ev: None)
    # watchdog がインストール済みの開発環境ではこのプロパティは True になる
    assert isinstance(watcher.available, bool)


# --- hub: blind な観測を Store に書かない --------------------------------------


def test_hub_does_not_store_blind_observation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(db_path=tmp_path / "desk-buddy.db")
    try:
        guard = PrivacyGuard({"observation_level": "OFF"})
        hub = SensorHub(
            store,
            guard,
            {"poll_interval_s": 2.0, "watch_roots": [], "watch_excludes": []},
        )

        raw = RawWindow(hwnd=1, pid=1234, app="chrome", title="ふつうのページ", exe_path=None)
        monkeypatch.setattr("desk_buddy.sensors.hub.read_foreground_window", lambda: raw)

        hub._tick()

        events = store.recent_events(0)
        assert events == []
    finally:
        store.close()


def test_hub_stores_window_change_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(db_path=tmp_path / "desk-buddy.db")
    try:
        guard = PrivacyGuard()  # META（既定）
        hub = SensorHub(
            store,
            guard,
            {"poll_interval_s": 2.0, "watch_roots": [], "watch_excludes": []},
        )

        raw = RawWindow(hwnd=1, pid=1234, app="chrome", title="ふつうのページ", exe_path=None)
        monkeypatch.setattr("desk_buddy.sensors.hub.read_foreground_window", lambda: raw)

        hub._tick()
        hub._tick()  # 同じウィンドウ: 追加で書かれないはず

        events = [e for e in store.recent_events(0) if e.kind == "window"]
        assert len(events) == 1
        assert events[0].app == "chrome"
    finally:
        store.close()


def test_hub_notifies_blind_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(db_path=tmp_path / "desk-buddy.db")
    try:
        guard = PrivacyGuard()
        hub = SensorHub(
            store,
            guard,
            {"poll_interval_s": 2.0, "watch_roots": [], "watch_excludes": []},
        )

        seen: list[tuple[bool, str | None]] = []
        hub.on_blind_change(lambda blind, reason: seen.append((blind, reason)))

        # HARD 遮断されるアプリ（パスワードマネージャ）
        raw = RawWindow(hwnd=1, pid=1, app="1password", title="Vault", exe_path=None)
        monkeypatch.setattr("desk_buddy.sensors.hub.read_foreground_window", lambda: raw)
        hub._tick()

        assert seen == [(True, "hard_app")]

        events = [e for e in store.recent_events(0) if e.kind == "window"]
        assert events == []
    finally:
        store.close()


def test_hub_emits_signal_every_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(db_path=tmp_path / "desk-buddy.db")
    try:
        guard = PrivacyGuard()
        hub = SensorHub(
            store,
            guard,
            {"poll_interval_s": 2.0, "watch_roots": [], "watch_excludes": []},
        )

        signals: list[dict] = []
        hub.on_signal(signals.append)

        monkeypatch.setattr("desk_buddy.sensors.hub.read_foreground_window", lambda: None)
        hub._tick()

        assert len(signals) == 1
        sig = signals[0]
        assert set(sig) == {"ts", "had_input", "app_changed", "saved", "idle_s"}
    finally:
        store.close()


# --- window: 実機テスト（Windows限定） -----------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows専用のWin32 API")
def test_read_foreground_window_returns_something_on_real_machine() -> None:
    result = read_foreground_window()
    assert result is not None
    assert isinstance(result.hwnd, int)
    assert isinstance(result.pid, int)

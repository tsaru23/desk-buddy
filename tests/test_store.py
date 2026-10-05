"""store 層（Store / Config）の単体テスト。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from desk_buddy.config import DEFAULTS, Config
from desk_buddy.store.db import Store
from desk_buddy.store.models import Event, Session


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(db_path=tmp_path / "desk-buddy.db")
    yield s
    s.close()


def test_schema_created(tmp_path: Path) -> None:
    db_path = tmp_path / "desk-buddy.db"
    with Store(db_path=db_path):
        pass

    conn = sqlite3.connect(str(db_path))
    try:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()

    expected = {
        "events",
        "sessions",
        "nudges",
        "trigger_state",
        "facts",
        "config",
        "schema_version",
    }
    assert expected.issubset(names)


def test_add_event_flush_and_recent_events(store: Store) -> None:
    base_ts = int(time.time()) - 1000
    for i in range(100):
        store.add_event(Event(ts=base_ts + i, kind="test", app="notepad.exe"))
    store.flush()

    events = store.recent_events(since_ts=base_ts)
    assert len(events) == 100
    assert all(ev.kind == "test" for ev in events)
    # ts 昇順で入っていること
    assert [ev.ts for ev in events] == sorted(ev.ts for ev in events)


def test_meta_json_roundtrip(store: Store) -> None:
    now = int(time.time())
    meta = {"key": "value", "count": 3, "nested": {"a": [1, 2, 3]}}
    store.add_event(Event(ts=now, kind="test", meta=meta))
    store.flush()

    events = store.recent_events(since_ts=now)
    assert len(events) == 1
    assert events[0].meta == meta


def test_purge_only_deletes_old_events(store: Store) -> None:
    now = int(time.time())
    old_ts = now - 40 * 86400
    recent_ts = now - 1 * 86400

    store.add_event(Event(ts=old_ts, kind="test"))
    store.add_event(Event(ts=recent_ts, kind="test"))
    store.flush()

    store.add_session(
        Session(
            start_ts=old_ts,
            end_ts=old_ts + 100,
            project="desk-buddy",
            summary="old session",
            metrics={},
        )
    )

    deleted = store.purge(older_than_days=30)
    assert deleted == 1

    remaining = store.recent_events(since_ts=0)
    assert len(remaining) == 1
    assert remaining[0].ts == recent_ts

    # sessions は purge の対象外
    with sqlite3.connect(str(store._db_path)) as conn:  # type: ignore[attr-defined]
        (count,) = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()
    assert count == 1


def test_facts_and_trigger_state(store: Store) -> None:
    assert store.get_fact("nonexistent") is None
    store.set_fact("greeting", "hello")
    assert store.get_fact("greeting") == "hello"

    assert store.get_trigger_state("break_reminder") is None
    store.upsert_trigger_state("break_reminder", base_cd_s=1800)
    state = store.get_trigger_state("break_reminder")
    assert state is not None
    assert state["base_cd_s"] == 1800
    assert state["enabled"] is True
    assert state["consecutive_no_engage"] == 0

    store.upsert_trigger_state("break_reminder", consecutive_no_engage=2)
    state = store.get_trigger_state("break_reminder")
    assert state is not None
    assert state["base_cd_s"] == 1800  # 既存値が保持される
    assert state["consecutive_no_engage"] == 2


def test_upsert_trigger_state_rejects_unknown_field(store: Store) -> None:
    with pytest.raises(ValueError):
        store.upsert_trigger_state("t", not_a_real_field=1)


def test_context_manager_flushes_on_exit(tmp_path: Path) -> None:
    db_path = tmp_path / "desk-buddy.db"
    now = int(time.time())
    with Store(db_path=db_path) as s:
        s.add_event(Event(ts=now, kind="test"))
        # flush_every(既定50) 未満なのでバッファに残ったまま close() を迎える

    with Store(db_path=db_path) as s2:
        events = s2.recent_events(since_ts=now)
        assert len(events) == 1


def test_config_created_with_defaults_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    config_path = tmp_path / ".desk-buddy" / "config.json"
    assert not config_path.exists()

    cfg = Config.load()

    assert config_path.exists()
    assert cfg.observation_level == DEFAULTS["observation_level"]
    assert cfg.poll_interval_s == DEFAULTS["poll_interval_s"]
    assert cfg.watch_roots == DEFAULTS["watch_roots"]
    assert cfg.nudge_budget_per_day == DEFAULTS["nudge_budget_per_day"]


def test_config_unknown_key_ignored_and_bad_type_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    data_dir = tmp_path / ".desk-buddy"
    data_dir.mkdir(parents=True)
    config_path = data_dir / "config.json"
    config_path.write_text(
        '{"unknown_key": 123, "idle_threshold_s": "not-an-int", '
        '"nudge_budget_per_day": 3}',
        encoding="utf-8",
    )

    cfg = Config.load()

    # 型不一致 -> 既定値にフォールバック
    assert cfg.idle_threshold_s == DEFAULTS["idle_threshold_s"]
    # 正常な値は反映される
    assert cfg.nudge_budget_per_day == 3


def test_data_dir_and_db_path_are_under_userprofile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert Config.data_dir() == tmp_path / ".desk-buddy"
    assert Config.db_path() == tmp_path / ".desk-buddy" / "desk-buddy.db"


def test_data_dir_ignores_localappdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """%LOCALAPPDATA% を変えてもデータフォルダは変わらないこと.

    Claude デスクトップ（MSIX）の配下から %LOCALAPPDATA% に書くと振り替えられ、
    常駐している本体から見えなくなる。実際に DB が 2 つに分裂して壊れた。
    """
    monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "a"))
    first = Config.data_dir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "b"))
    assert Config.data_dir() == first == tmp_path / "home" / ".desk-buddy"


def test_desk_buddy_home_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESK_BUDDY_HOME", str(tmp_path / "custom"))
    assert Config.data_dir() == tmp_path / "custom"

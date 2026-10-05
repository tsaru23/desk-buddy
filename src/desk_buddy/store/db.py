"""desk-buddy のデータストア（SQLite）。

セキュリティ上の要点:
- DB ファイルは常に `Config.db_path()`（`%LOCALAPPDATA%\\desk-buddy\\`）配下に置く。
- すべての SQL はプレースホルダ（`?`）によるパラメータバインドで組み立てる。
  値を文字列連結で SQL に埋め込むことはしない（IN 句のプレースホルダの「個数」は
  リストの長さから決まるが、値そのものは常にバインドパラメータとして渡す）。
- 例外メッセージにはファイルの中身や設定値・イベント内容を含めない。

バッファリング方針:
    2秒間隔で発生するイベントを毎回ディスクに書き込む（fsync する）と、SSD の
    書き込み回数と CPU を無駄に消費する。そのため `add_event` はメモリ上の
    バッファに溜め、件数（`flush_every`）または経過時間（`flush_interval_s`）の
    どちらかが閾値を超えた時点でまとめて1トランザクションとして書き出す。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from desk_buddy.config import Config
from desk_buddy.store.models import Event, Nudge, Session

logger = logging.getLogger(__name__)

#: スキーマのバージョン。マイグレーションを追加する際はここを上げ、
#: `Store._init_schema` 内でバージョンごとの移行処理を行うこと。
SCHEMA_VERSION = 1

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        ts INTEGER NOT NULL,
        kind TEXT NOT NULL,
        app TEXT,
        title TEXT,
        path TEXT,
        meta_json TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)",
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY,
        start_ts INTEGER NOT NULL,
        end_ts INTEGER NOT NULL,
        project TEXT,
        summary TEXT NOT NULL,
        metrics_json TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_start ON sessions(start_ts)",
    """
    CREATE TABLE IF NOT EXISTS nudges (
        id INTEGER PRIMARY KEY,
        ts INTEGER NOT NULL,
        trigger_id TEXT NOT NULL,
        message TEXT NOT NULL,
        reaction TEXT,
        latency_ms INTEGER
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_nudges_trigger ON nudges(trigger_id, ts)",
    """
    CREATE TABLE IF NOT EXISTS trigger_state (
        trigger_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 1,
        base_cd_s INTEGER NOT NULL,
        consecutive_no_engage INTEGER NOT NULL DEFAULT 0,
        last_fired_ts INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS facts (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS config (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER NOT NULL
    )
    """,
)

#: upsert_trigger_state で受け付けるキーワード引数の名前
_TRIGGER_STATE_FIELDS = frozenset(
    {"enabled", "base_cd_s", "consecutive_no_engage", "last_fired_ts"}
)


class Store:
    """イベント・セッション・ナッジ等を保持する SQLite ストア。

    スレッドセーフ: `check_same_thread=False` の接続を内部ロック（RLock）で
    保護することで、複数スレッドから安全に呼び出せるようにしている。
    """

    def __init__(
        self,
        db_path: Path | None = None,
        flush_every: int = 50,
        flush_interval_s: float = 30.0,
    ) -> None:
        self._db_path: Path = db_path if db_path is not None else Config.db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._flush_every = flush_every
        self._flush_interval_s = flush_interval_s

        self._lock = threading.RLock()
        self._buffer: list[Event] = []
        self._last_flush_monotonic = time.monotonic()

        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    # ------------------------------------------------------------------
    # スキーマ初期化
    # ------------------------------------------------------------------

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            for stmt in _SCHEMA_STATEMENTS:
                cur.execute(stmt)
            cur.execute("SELECT COUNT(*) FROM schema_version")
            row = cur.fetchone()
            if row is None or row[0] == 0:
                cur.execute(
                    "INSERT INTO schema_version(version) VALUES (?)",
                    (SCHEMA_VERSION,),
                )
            self._conn.commit()

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------

    def add_event(self, ev: Event) -> None:
        """イベントをメモリバッファに追加する。

        件数が `flush_every` に達するか、前回 flush からの経過時間が
        `flush_interval_s` を超えた場合に自動で `flush()` する。
        """
        with self._lock:
            self._buffer.append(ev)
            elapsed = time.monotonic() - self._last_flush_monotonic
            if len(self._buffer) >= self._flush_every or elapsed >= self._flush_interval_s:
                self._flush_locked()

    def flush(self) -> None:
        """バッファに溜まったイベントを1トランザクションで書き出す。"""
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        """`self._lock` 取得済みの状態で呼ぶこと。"""
        if not self._buffer:
            self._last_flush_monotonic = time.monotonic()
            return

        rows: list[tuple[int, str, str | None, str | None, str | None, str]] = []
        for ev in self._buffer:
            try:
                meta_json = json.dumps(ev.meta, ensure_ascii=False)
            except (TypeError, ValueError):
                # meta が JSON 直列化不可能な場合は当該イベントのみ捨てる。
                # 値の中身はログに出さない。
                logger.warning(
                    "イベントの meta を JSON 化できなかったため1件スキップします (kind=%s)",
                    ev.kind,
                )
                continue
            rows.append((ev.ts, ev.kind, ev.app, ev.title, ev.path, meta_json))

        try:
            with self._conn:
                self._conn.executemany(
                    "INSERT INTO events(ts, kind, app, title, path, meta_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
        except sqlite3.Error:
            # バッファは下の finally で必ず捨てる（溜め続けてメモリを食うほうが害が大きい）。
            # ただし黙って消すと「記録されているつもりで穴が空く」ので、必ず件数を残す。
            logger.exception("イベント %d 件の書き込みに失敗したため破棄します", len(rows))
            raise
        finally:
            self._buffer.clear()
            self._last_flush_monotonic = time.monotonic()

    def recent_events(
        self, since_ts: int, kinds: list[str] | None = None
    ) -> list[Event]:
        """`since_ts` 以降のイベントを ts 昇順で返す。

        呼び出し前にバッファを flush するため、直近に `add_event` した
        イベントも取得できる。
        """
        with self._lock:
            self._flush_locked()
            if kinds:
                placeholders = ",".join("?" for _ in kinds)
                query = (
                    "SELECT ts, kind, app, title, path, meta_json FROM events "
                    f"WHERE ts >= ? AND kind IN ({placeholders}) ORDER BY ts ASC"
                )
                params: list[Any] = [since_ts, *kinds]
            else:
                query = (
                    "SELECT ts, kind, app, title, path, meta_json FROM events "
                    "WHERE ts >= ? ORDER BY ts ASC"
                )
                params = [since_ts]
            rows = self._conn.execute(query, params).fetchall()

        events: list[Event] = []
        for ts, kind, app, title, path, meta_json in rows:
            meta: dict[str, Any] = {}
            if meta_json:
                try:
                    meta = json.loads(meta_json)
                except json.JSONDecodeError:
                    meta = {}
            events.append(
                Event(ts=ts, kind=kind, app=app, title=title, path=path, meta=meta)
            )
        return events

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------

    def sessions_between(self, start_ts: int, end_ts: int) -> list[Session]:
        """`[start_ts, end_ts)` に始まったセッションを start_ts 昇順で返す。

        スクリーンタイムの集計用。呼び出し側に接続やロックを直接触らせないための
        公開経路（常駐中はセンサースレッドと GUI スレッドが同じ Store を使う）。
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT start_ts, end_ts, project, summary, metrics_json FROM sessions "
                "WHERE start_ts >= ? AND start_ts < ? ORDER BY start_ts ASC",
                (int(start_ts), int(end_ts)),
            ).fetchall()
        out: list[Session] = []
        for s, e, project, summary, metrics_json in rows:
            metrics: dict[str, Any] = {}
            if metrics_json:
                try:
                    loaded = json.loads(metrics_json)
                    if isinstance(loaded, dict):
                        metrics = loaded
                except json.JSONDecodeError:
                    metrics = {}
            out.append(Session(start_ts=int(s), end_ts=int(e), project=project,
                               summary=summary or "", metrics=metrics))
        return out

    def add_session(self, s: Session) -> None:
        """セッションを1件追加する（即時書き込み）。"""
        metrics_json = json.dumps(s.metrics, ensure_ascii=False)
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO sessions(start_ts, end_ts, project, summary, metrics_json) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (s.start_ts, s.end_ts, s.project, s.summary, metrics_json),
                )

    # ------------------------------------------------------------------
    # nudges
    # ------------------------------------------------------------------

    def add_nudge(self, n: Nudge) -> int:
        """ナッジを1件追加し、rowid を返す。"""
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO nudges(ts, trigger_id, message, reaction, latency_ms) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (n.ts, n.trigger_id, n.message, n.reaction, n.latency_ms),
                )
                rowid = cur.lastrowid
        if rowid is None:  # pragma: no cover - sqlite3 の仕様上通常発生しない
            raise RuntimeError("ナッジの rowid を取得できませんでした")
        return rowid

    # ------------------------------------------------------------------
    # trigger_state
    # ------------------------------------------------------------------

    def get_trigger_state(self, trigger_id: str) -> dict[str, Any] | None:
        """トリガーの状態を取得する。存在しなければ None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT trigger_id, enabled, base_cd_s, consecutive_no_engage, "
                "last_fired_ts FROM trigger_state WHERE trigger_id = ?",
                (trigger_id,),
            ).fetchone()
        if row is None:
            return None
        trigger_id_, enabled, base_cd_s, consecutive_no_engage, last_fired_ts = row
        return {
            "trigger_id": trigger_id_,
            "enabled": bool(enabled),
            "base_cd_s": base_cd_s,
            "consecutive_no_engage": consecutive_no_engage,
            "last_fired_ts": last_fired_ts,
        }

    def upsert_trigger_state(self, trigger_id: str, **fields: Any) -> None:
        """トリガー状態を作成または更新する。

        未指定のフィールドは、既存行があればその値を、無ければ
        (enabled=True, base_cd_s=0, consecutive_no_engage=0, last_fired_ts=None)
        を既定値として使う。
        """
        unknown = set(fields) - _TRIGGER_STATE_FIELDS
        if unknown:
            raise ValueError(f"未知の trigger_state フィールドです: {sorted(unknown)}")

        with self._lock:
            current = self.get_trigger_state(trigger_id)
            merged: dict[str, Any] = {
                "enabled": True,
                "base_cd_s": 0,
                "consecutive_no_engage": 0,
                "last_fired_ts": None,
            }
            if current is not None:
                merged.update({k: current[k] for k in _TRIGGER_STATE_FIELDS})
            merged.update(fields)

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO trigger_state
                        (trigger_id, enabled, base_cd_s, consecutive_no_engage, last_fired_ts)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(trigger_id) DO UPDATE SET
                        enabled = excluded.enabled,
                        base_cd_s = excluded.base_cd_s,
                        consecutive_no_engage = excluded.consecutive_no_engage,
                        last_fired_ts = excluded.last_fired_ts
                    """,
                    (
                        trigger_id,
                        int(bool(merged["enabled"])),
                        merged["base_cd_s"],
                        merged["consecutive_no_engage"],
                        merged["last_fired_ts"],
                    ),
                )

    # ------------------------------------------------------------------
    # facts
    # ------------------------------------------------------------------

    def get_fact(self, key: str) -> str | None:
        """facts テーブルから値を取得する。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM facts WHERE key = ?", (key,)
            ).fetchone()
        return row[0] if row is not None else None

    def set_fact(self, key: str, value: str) -> None:
        """facts テーブルに値を書き込む（既存キーは上書き）。"""
        now = int(time.time())
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO facts(key, value, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, now),
                )

    # ------------------------------------------------------------------
    # メンテナンス
    # ------------------------------------------------------------------

    def purge(self, older_than_days: int = 30) -> int:
        """`older_than_days` より古い events のみ削除し、削除件数を返す。

        sessions / nudges / facts 等は対象外。
        """
        cutoff = int(time.time()) - older_than_days * 86400
        with self._lock:
            self._flush_locked()
            with self._conn:
                cur = self._conn.execute(
                    "DELETE FROM events WHERE ts < ?", (cutoff,)
                )
                return cur.rowcount

    def close(self) -> None:
        """バッファを flush してから接続を閉じる。"""
        with self._lock:
            self._flush_locked()
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

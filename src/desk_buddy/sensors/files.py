"""ファイル監視センサー.

「保存されたか」だけを拾う。ファイルの中身は一切読まない。
``watchdog`` が利用できない環境（未インストール等）でも常駐アプリの起動を
止めないよう、インポート失敗は ``ImportError`` で吸収して ``available`` を
False にするだけに留める。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable

from desk_buddy.config import DEFAULTS
from desk_buddy.privacy import ObservationLevel, PrivacyGuard, redact_path
from desk_buddy.store import Event

log = logging.getLogger(__name__)

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    _WATCHDOG_AVAILABLE = True
except ImportError:  # pragma: no cover - watchdog 未インストール環境
    FileSystemEventHandler = object  # type: ignore[assignment,misc]
    Observer = None  # type: ignore[assignment]
    _WATCHDOG_AVAILABLE = False

#: 同一パスの連続イベントをこの秒数まとめて 1 件に畳む
_DEBOUNCE_S: float = 1.0

#: デバウンス表が際限なく肥大化しないための上限（超えたら古いものを間引く）
_DEBOUNCE_TABLE_MAX: int = 10_000

_PATH_SEP_RE = re.compile(r"[\\/]+")


def is_excluded(path: str, excludes: "list[str] | tuple[str, ...] | frozenset[str]") -> bool:
    """パスの構成要素のいずれかが除外リストに含まれるか判定する.

    ``C:\\dev\\web\\node_modules\\pkg\\index.js`` のように、パスの途中に
    ``node_modules`` が含まれていれば弾く（末尾一致ではなく構成要素一致）。
    """
    if not path:
        return False
    names = excludes if isinstance(excludes, frozenset) else frozenset(excludes)
    parts = _PATH_SEP_RE.split(path)
    return any(part in names for part in parts)


class _DebouncedHandler(FileSystemEventHandler):  # type: ignore[misc]
    """保存イベントをデバウンスし、PrivacyGuard 経由で sink に渡すハンドラ."""

    def __init__(
        self,
        excludes: frozenset[str],
        guard: PrivacyGuard,
        sink: Callable[[Event], None],
    ) -> None:
        super().__init__()
        self._excludes = excludes
        self._guard = guard
        self._sink = sink
        self._lock = threading.Lock()
        self._last_emit: dict[str, float] = {}

    def on_created(self, event: object) -> None:
        self._handle(event)

    def on_modified(self, event: object) -> None:
        self._handle(event)

    def _handle(self, event: object) -> None:
        try:
            if getattr(event, "is_directory", False):
                return
            path = getattr(event, "src_path", None)
            if not path:
                return
            path = str(path)

            if is_excluded(path, self._excludes):
                return

            if not self._should_emit(path):
                return

            # 観測レベルが OFF なら、Sensor はそもそも何も流さない
            # （Store どころか Queue にすら乗せない）。
            if self._guard.level is ObservationLevel.OFF:
                return

            safe_path = redact_path(path) or None
            ev = Event(
                ts=int(time.time()),
                kind="file",
                app=None,
                title=None,
                path=safe_path,
                meta={},
            )
            self._sink(ev)
        except Exception:  # noqa: BLE001 — ウォッチャースレッドを落とさない
            log.exception("ファイルイベントの処理に失敗しました")

    def _should_emit(self, path: str) -> bool:
        """同一パスの連続イベントを ``_DEBOUNCE_S`` 秒でまとめる."""
        now_mono = time.monotonic()
        with self._lock:
            last = self._last_emit.get(path)
            if last is not None and (now_mono - last) < _DEBOUNCE_S:
                return False
            self._last_emit[path] = now_mono
            if len(self._last_emit) > _DEBOUNCE_TABLE_MAX:
                cutoff = now_mono - _DEBOUNCE_S
                self._last_emit = {
                    p: t for p, t in self._last_emit.items() if t >= cutoff
                }
            return True


class FileWatcher:
    """設定された監視対象ディレクトリの保存イベントを拾うセンサー."""

    def __init__(
        self,
        config: dict,
        guard: PrivacyGuard,
        sink: Callable[[Event], None],
    ) -> None:
        self._config = config
        self._guard = guard
        self._sink = sink

        roots = config.get("watch_roots", DEFAULTS["watch_roots"])
        self._roots: list[str] = list(roots) if isinstance(roots, (list, tuple)) else []

        excludes = config.get("watch_excludes", DEFAULTS["watch_excludes"])
        self._excludes: frozenset[str] = frozenset(
            excludes if isinstance(excludes, (list, tuple)) else DEFAULTS["watch_excludes"]
        )

        self._observer: object | None = None
        self._started = False

    @property
    def available(self) -> bool:
        """``watchdog`` が利用可能か."""
        return _WATCHDOG_AVAILABLE

    def start(self) -> None:
        """監視を開始する. ``watchdog`` が無ければ何もせず戻る."""
        if not self.available:
            log.warning("watchdog が利用できないため、ファイル監視を無効化します")
            return
        if self._started:
            return

        handler = _DebouncedHandler(self._excludes, self._guard, self._sink)
        observer = Observer()
        scheduled = 0
        for root in self._roots:
            try:
                observer.schedule(handler, root, recursive=True)
                scheduled += 1
            except OSError:
                # 存在しないディレクトリ等。1件失敗しても他の監視対象は続ける
                log.warning("監視対象ディレクトリの登録に失敗しました（1件スキップ）")

        if scheduled == 0:
            log.warning("有効な監視対象ディレクトリがないため、ファイル監視は開始しません")
            return

        observer.start()
        self._observer = observer
        self._started = True

    def stop(self) -> None:
        """監視を停止する（協調的に終了。既に停止済みなら何もしない）."""
        if self._observer is None:
            return
        try:
            self._observer.stop()  # type: ignore[attr-defined]
            self._observer.join(timeout=5.0)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — 終了処理で常駐アプリを落とさない
            log.exception("ファイル監視の停止に失敗しました")
        finally:
            self._observer = None
            self._started = False

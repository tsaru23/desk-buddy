"""desk-buddy のデータストアで扱うレコード型。

いずれもイミュータブルな dataclass とし、DB との往復（永続化・復元）に
使う値オブジェクトとして扱う。`meta` / `metrics` に入れる値は必ず JSON に
直列化可能なものに限定すること（関数・ファイルハンドル等は不可）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Event:
    """観測イベント1件分。"""

    ts: int  # unix epoch 秒
    kind: str  # "window"|"idle"|"file"|"cc_hook"|"test"
    app: str | None = None
    title: str | None = None
    path: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)  # JSON 直列化可能なもののみ


@dataclass(frozen=True)
class Session:
    """作業セッション1件分。"""

    start_ts: int
    end_ts: int
    project: str | None
    summary: str
    metrics: dict[str, Any]


@dataclass(frozen=True)
class Nudge:
    """ナッジ（声かけ）1件分。"""

    ts: int
    trigger_id: str
    message: str
    reaction: str | None = None  # 反応は記録しない方針のため常に None（列は DB 互換のため残す）
    latency_ms: int | None = None

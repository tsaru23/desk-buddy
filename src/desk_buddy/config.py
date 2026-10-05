"""desk-buddy の設定管理。

設定ファイルは `%USERPROFILE%\\.desk-buddy\\config.json` に固定する
（`DESK_BUDDY_HOME` が設定されていればそちらを優先。詳細は `data_dir()` を
参照）。読み込みは `json.load` のみを使用し、`pickle` / `eval` /
`yaml.unsafe_load` のような任意コード実行につながる手段は一切使わない。

未知のキーは無視し、型が期待と異なる値は既定値にフォールバックしたうえで
警告をログに出す。ただし例外メッセージやログに設定値そのもの（中身）は
含めない。
"""

from __future__ import annotations

import copy
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_DATA_DIR_NAME = ".desk-buddy"
_CONFIG_FILE_NAME = "config.json"
_DB_FILE_NAME = "desk-buddy.db"

#: 既定値。`Config.load()` が参照する唯一の真実源。
#: キーの集合がそのまま「既知のキー」の定義になる。
DEFAULTS: dict[str, Any] = {
    "observation_level": "META",  # OFF|META|DEEP
    "poll_interval_s": 2.0,
    "nudge_budget_per_day": 8,
    "watch_roots": [],  # 空なら監視しない
    "watch_excludes": [
        "node_modules",
        ".git",
        "__pycache__",
        ".next",
        "venv",
        ".venv",
        "dist",
        "build",
        ".wrangler",
    ],
    "excluded_apps": [],  # プロセス名（小文字）
    "excluded_title_patterns": [],  # 正規表現
    "quiet_hours": [],  # [["01:00","07:00"], ...]
    "idle_threshold_s": 600,
    "animation_fps_idle": 4,
    "animation_fps_active": 12,
    "battery_saver": True,
    "mascot_position": "bottom_right",  # bottom_right/bottom_left/top_right/top_left/remember
    "mascot_saved_x": -1,  # -1 は「未保存」を表すセンチネル値
    "mascot_saved_y": -1,
}


def _default_kwargs() -> dict[str, Any]:
    """DEFAULTS のディープコピーを返す（可変値の共有汚染を避ける）。"""
    return copy.deepcopy(DEFAULTS)


def _type_matches(value: Any, expected: Any) -> bool:
    """value の型が expected（DEFAULTS 内の見本値）の型と一致するか判定する。

    bool は int のサブクラスなので、bool 同士 / int 同士を混同しないよう
    明示的に順序立てて判定する。
    """
    if isinstance(expected, bool):
        return isinstance(value, bool)
    if isinstance(value, bool):
        # expected が bool でないのに value が bool は型不一致とみなす
        return False
    if isinstance(expected, float):
        return isinstance(value, (int, float))
    if isinstance(expected, int):
        return isinstance(value, int)
    if isinstance(expected, str):
        return isinstance(value, str)
    if isinstance(expected, list):
        return isinstance(value, list)
    if isinstance(expected, dict):
        return isinstance(value, dict)
    return isinstance(value, type(expected))


@dataclass(frozen=True)
class Config:
    """desk-buddy のランタイム設定。"""

    observation_level: str = "META"
    poll_interval_s: float = 2.0
    nudge_budget_per_day: int = 8
    watch_roots: list[str] = field(default_factory=lambda: list(DEFAULTS["watch_roots"]))
    watch_excludes: list[str] = field(
        default_factory=lambda: list(DEFAULTS["watch_excludes"])
    )
    excluded_apps: list[str] = field(default_factory=list)
    excluded_title_patterns: list[str] = field(default_factory=list)
    quiet_hours: list[list[str]] = field(default_factory=list)
    idle_threshold_s: int = 600
    animation_fps_idle: int = 4
    animation_fps_active: int = 12
    battery_saver: bool = True
    mascot_position: str = "bottom_right"
    mascot_saved_x: int = -1
    mascot_saved_y: int = -1

    @staticmethod
    def data_dir() -> Path:
        """データフォルダを返す。無ければ作成する。

        優先順位:
        1. 環境変数 `DESK_BUDDY_HOME`（明示的な上書き。テストや手動確認用）
        2. `%USERPROFILE%\\.desk-buddy`（`USERPROFILE` が無い環境では
           `Path.home() / ".desk-buddy"`）

        `%LOCALAPPDATA%` は使わない。Claude デスクトップアプリは MSIX
        パッケージで動いており、その配下から起動したプロセス（Claude Code の
        ツールやフック経由で desk-buddy が呼ばれた場合を含む）が
        `%LOCALAPPDATA%` に書き込むと、Windows によってパッケージ専用の
        隔離領域（`...\\Packages\\Claude_...\\LocalCache\\Local\\`）へ
        振り替えられてしまう。エクスプローラーやログオン時の自動起動から
        立ち上げた desk-buddy 本体からはその振り替え先が見えず、DB や
        イベントファイルが分裂・破損する（実測で確認済み）。
        `%USERPROFILE%` 配下は振り替えの対象にならないため、こちらに固定する。

        DB・設定ファイルは常にこの固定パス配下に置き、他の場所（特に
        クラウド同期フォルダ）には一切書き込まない。
        """
        override = os.environ.get("DESK_BUDDY_HOME")
        if override:
            # DESK_BUDDY_HOME はデータフォルダそのものを指す（`.desk-buddy` を
            # 追加で連結しない）。テストや手動確認で一時ディレクトリに
            # 差し替える際に、そのディレクトリ自体をそのまま使うため。
            d = Path(override)
        else:
            base = os.environ.get("USERPROFILE")
            home = Path(base) if base else Path.home()
            d = home / _DATA_DIR_NAME
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def config_path() -> Path:
        """設定ファイルの固定パスを返す。"""
        return Config.data_dir() / _CONFIG_FILE_NAME

    @staticmethod
    def db_path() -> Path:
        """SQLite DB の固定パスを返す。"""
        return Config.data_dir() / _DB_FILE_NAME

    @classmethod
    def load(cls) -> "Config":
        """設定ファイルを読み込む。存在しなければ既定値で新規作成する。

        - 読み込みは `json.load` のみ（pickle / eval / yaml.unsafe_load は禁止）
        - 未知のキーは無視する
        - 型が既定値と異なるキーは既定値にフォールバックし、警告ログを出す
          （値そのものはログに含めない）
        - JSON として壊れている場合も既定値にフォールバックする（既存ファイルは
          上書きしない。破損原因の調査は利用者に委ねる）
        """
        path = cls.config_path()
        if not path.exists():
            kwargs = _default_kwargs()
            cls._write(path, kwargs)
            return cls(**kwargs)

        kwargs = _default_kwargs()
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except OSError:
            logger.warning("設定ファイルを読み込めなかったため既定値を使用します")
            return cls(**kwargs)
        except json.JSONDecodeError:
            logger.warning(
                "設定ファイルの JSON 形式が不正なため既定値を使用します"
            )
            return cls(**kwargs)

        if not isinstance(data, dict):
            logger.warning(
                "設定ファイルの内容がオブジェクトではないため既定値を使用します"
            )
            return cls(**kwargs)

        for key, value in data.items():
            if key not in DEFAULTS:
                # 未知のキーは無視する
                continue
            if not _type_matches(value, DEFAULTS[key]):
                logger.warning(
                    "設定キー '%s' の型が不正なため既定値にフォールバックします",
                    key,
                )
                continue
            kwargs[key] = value

        return cls(**kwargs)

    @staticmethod
    def _write(path: Path, kwargs: dict[str, Any]) -> None:
        """設定を JSON として書き出す（内部用）。"""
        try:
            with path.open("w", encoding="utf-8") as f:
                json.dump(kwargs, f, ensure_ascii=False, indent=2)
                f.write("\n")
        except OSError:
            logger.warning("設定ファイルの新規作成に失敗しました")

    def save(self) -> None:
        """現在の設定をファイルに書き出す。"""
        from dataclasses import asdict

        self._write(self.config_path(), asdict(self))

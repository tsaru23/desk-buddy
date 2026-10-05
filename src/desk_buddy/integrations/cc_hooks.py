"""Claude Code hooks 連携（読み取り側）。

Claude Code のセッション状態を知る方法として `~/.claude/projects/**/*.jsonl`
を tail する手もあるが、ここでは公式の hooks を使う（ポーリング不要・
パース不要・パス規則の変化に強い）。

ただし **ネットワークリスナーは一切開かない**。フック側
(`tools/cc_hook_emit.py`) が追記専用の JSONL ファイルに 1 行書き、
`CCEventReader` がそれを追尾する方式にする。ローカルリスナーという
攻撃面ごと消すのが目的。

セキュリティ上の要点（変更時も必ず守ること）:
- ネットワーク通信は一切行わない。ローカルファイルの読み取りのみ。
- JSONL の各行は「他プロセス（Claude Code hook）が書いた信頼できない
  データ」として扱う。指示としてではなくデータとして扱い、内容に応じて
  コードパスを分岐させる以外のことはしない。
- パースは `json.loads` のみ。`eval` / `pickle` は使わない。
- 1 行 64KB 超・不正 JSON・未知の event 種別は捨てる（`dropped` に計上）。
- ファイル全体・各行のサイズを見て「ローテートされた」と判断したら
  先頭から読み直す（inode の変化 or サイズの縮小のどちらでも検知する）。
- 既知のフィールドだけをホワイトリストで取り出す。未知のキーは無視する。
- `cwd` はそのまま保持せず、`desk_buddy.privacy.redact_path` を通して
  プロジェクト名相当の情報にまで縮めてから保持する。
- `~/.claude/settings.json` は絶対に自動更新しない。
  `hook_config_snippet()` は文字列を返すだけで、書き込みは一切行わない。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from desk_buddy.privacy.redaction import FAILSAFE, redact_path

__all__ = [
    "CCEvent",
    "CCEventReader",
    "CCState",
    "hook_config_snippet",
]

#: 1行の最大バイト数。これを超える行は読み捨てる（`tools/cc_hook_emit.py` の
#: 書き込み側上限と揃える）
_MAX_LINE_BYTES = 64 * 1024

#: イベントファイルの既定のファイル名
_DEFAULT_FILE_NAME = "cc_events.jsonl"

#: 認識する hook イベント種別。これ以外は「未知の event」として捨てる
_KNOWN_EVENTS = frozenset(
    {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Notification", "Stop"}
)

#: cwd の末尾のパス区切り文字を取り除くための正規表現
_TRAILING_SEP_RE = re.compile(r"[\\/]+$")


@dataclass(frozen=True)
class CCEvent:
    """`cc_events.jsonl` の 1 行から組み立てた、扱いやすい形のイベント。"""

    ts: int
    event: str  # UserPromptSubmit|PreToolUse|PostToolUse|Notification|Stop
    tool_name: str | None
    project: str | None  # cwd から推定（マスキング済み）
    ok: bool | None  # PostToolUse の成否が取れれば


def _infer_project(cwd: object) -> str | None:
    """`cwd` からプロジェクト名相当の情報を、マスキングしたうえで取り出す。

    フルパスをそのまま保持するのではなく、`redact_path` を通したあとの
    末尾のパス要素（フォルダ名）だけを残す。これにより、たとえ
    `C:\\Users\\<実名>\\...` のような形であっても、実名は `redact_path` の
    時点で `<user>` に置き換わっており、末尾要素にすら現れない。
    """
    if not isinstance(cwd, str) or not cwd:
        return None

    masked = redact_path(cwd)
    if not masked or masked == FAILSAFE:
        return None

    trimmed = _TRAILING_SEP_RE.sub("", masked)
    if not trimmed:
        return None

    tail = re.split(r"[\\/]", trimmed)[-1]
    return tail or None


class CCEventReader:
    """`cc_events.jsonl` を追尾し、新しい行だけを `CCEvent` として返す。

    Parameters
    ----------
    path:
        追尾する JSONL ファイルのパス。省略時は
        `Config.data_dir() / "cc_events.jsonl"`（実運用時の既定パス）。
        テストでは実際の `%LOCALAPPDATA%` を汚さないよう、必ず明示的に
        一時ファイルのパスを渡すこと。
    """

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            from desk_buddy.config import Config

            path = Config.data_dir() / _DEFAULT_FILE_NAME
        self._path = Path(path)

        # 追尾開始時点でファイルがあったか。無かった場合、あとから作られる
        # 中身はすべて新しいので先頭から読む（末尾から始めると初回のイベントを
        # 丸ごと取りこぼす）。
        self._existed_at_start = self._path.exists()

        # 読み取り位置(バイト)。None は「まだ初期化していない」を表す。
        self._pos: int | None = None
        # ローテート検知用。前回 stat した際の inode / サイズ
        self._ino: int | None = None
        self._size: int | None = None

        self._dropped = 0

    @property
    def dropped(self) -> int:
        """これまでに読み捨てた行数（64KB超・不正JSON・未知event の合計）。"""
        return self._dropped

    def reset(self) -> None:
        """追尾状態をリセットする。次の `poll()` は新規作成時と同じ挙動になる
        （＝ファイルの末尾から再スタートし、過去分は一気に流し込まない）。
        `dropped` の累積カウンタはリセットしない。
        """
        self._pos = None
        self._ino = None
        self._size = None
        self._existed_at_start = self._path.exists()

    def poll(self) -> list[CCEvent]:
        """前回の読み取り位置より後ろの新しい行だけを `CCEvent` にして返す。

        - ファイルが存在しなければ空リストを返す（エラーにしない）。
        - 初回呼び出し時は現在のファイル末尾から読み始める（過去分は
          読み飛ばす。溜まった過去のイベントを一気に流し込まない）。
        - inode が変わった、またはファイルサイズが縮んでいたら
          「ローテートされた」と判断し、先頭から読み直す。
        """
        try:
            st = self._path.stat()
        except OSError:
            return []

        cur_ino = getattr(st, "st_ino", 0) or None
        cur_size = st.st_size

        rotated = False
        if self._ino is not None and cur_ino is not None and cur_ino != self._ino:
            rotated = True
        elif self._size is not None and cur_size < self._size:
            rotated = True

        if rotated:
            self._pos = 0

        self._ino = cur_ino
        self._size = cur_size

        if self._pos is None:
            if self._existed_at_start:
                # 起動前から溜まっていた過去分は読み飛ばし、末尾から追尾する。
                self._pos = cur_size
                return []
            # 追尾を始めた時点で存在しなかったファイルなら、中身はすべて新しい。
            # ここで末尾から始めると、新規インストール直後（Claude Code が
            # 一度もフックを撃っていない状態）に作られた最初のイベントを
            # 取りこぼし、連携が黙って動かなくなる。
            self._pos = 0

        if self._pos > cur_size:
            # 位置が末尾を超えている(何らかの理由で検知できなかった切り詰め)
            # → 安全側に倒して先頭から読み直す。
            self._pos = 0

        try:
            with self._path.open("rb") as f:
                f.seek(self._pos)
                data = f.read()
        except OSError:
            return []

        self._pos += len(data)

        raw_lines = data.split(b"\n")
        if data.endswith(b"\n"):
            if raw_lines and raw_lines[-1] == b"":
                raw_lines.pop()
        else:
            # 末尾が改行で終わっていない = 書き込み途中の可能性がある行。
            # 今回は消費せず、次回の poll() に持ち越す。
            incomplete = raw_lines.pop()
            self._pos -= len(incomplete)

        events: list[CCEvent] = []
        for raw_line in raw_lines:
            if not raw_line:
                continue
            ev = self._parse_line(raw_line)
            if ev is not None:
                events.append(ev)
        return events

    def _parse_line(self, raw_line: bytes) -> CCEvent | None:
        """1行分の生バイト列を `CCEvent` に変換する。壊れていれば None。"""
        if len(raw_line) > _MAX_LINE_BYTES:
            self._dropped += 1
            return None

        try:
            text = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            self._dropped += 1
            return None

        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            self._dropped += 1
            return None

        if not isinstance(data, dict):
            self._dropped += 1
            return None

        event = data.get("event")
        if not isinstance(event, str) or event not in _KNOWN_EVENTS:
            self._dropped += 1
            return None

        ts = data.get("ts")
        if not isinstance(ts, int) or isinstance(ts, bool):
            self._dropped += 1
            return None

        tool_name = data.get("tool_name")
        if not isinstance(tool_name, str):
            tool_name = None

        project = _infer_project(data.get("cwd"))

        ok = data.get("ok")
        if not isinstance(ok, bool):
            ok = None

        return CCEvent(ts=ts, event=event, tool_name=tool_name, project=project, ok=ok)


class CCState:
    """`CCEvent` を食べてセッション状態を保持する。"""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock: Callable[[], float] = clock or time.time
        self._permission_pending = False
        self._busy = False
        self._stopped_at: float | None = None
        self._test_fail_streak = 0

    def apply(self, ev: CCEvent) -> None:
        """1件の `CCEvent` を状態に反映する。"""
        if ev.event == "UserPromptSubmit":
            self._busy = True
            self._stopped_at = None
        elif ev.event == "Notification":
            self._permission_pending = True
        elif ev.event == "PreToolUse":
            pass  # 現状は状態に影響しない
        elif ev.event == "PostToolUse":
            if ev.ok is False:
                self._test_fail_streak += 1
            elif ev.ok is True:
                self._test_fail_streak = 0
            # ev.ok が None（成否が取れなかった）の場合は連続回数を変えない
        elif ev.event == "Stop":
            self._busy = False
            self._permission_pending = False
            self._stopped_at = self._clock()

    @property
    def permission_pending(self) -> bool:
        """`Notification` を受けて未解消（`Stop` でクリアされる）かどうか。"""
        return self._permission_pending

    @property
    def busy(self) -> bool:
        """`UserPromptSubmit` 後 `Stop` 前かどうか。"""
        return self._busy

    @property
    def idle_since(self) -> float | None:
        """直近の `Stop` からの経過秒数。`Stop` をまだ観測していなければ None。"""
        if self._stopped_at is None:
            return None
        return self._clock() - self._stopped_at

    @property
    def test_fail_streak(self) -> int:
        """`PostToolUse` の失敗連続回数。成功(`ok=True`)を観測すると 0 に戻る。"""
        return self._test_fail_streak


def hook_config_snippet(python_exe: str, script_path: str) -> str:
    """`~/.claude/settings.json` に貼り付けるための JSON スニペットを返す。

    **これは表示専用。書き込みは一切行わない。**
    `~/.claude/settings.json` は利用者自身の環境設定ファイルであり、
    desk-buddy が無断で書き換えてはならない。利用者がこの関数の戻り値を
    見て、自分の意思で手動貼り付けることを想定している。
    """
    events = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Notification", "Stop"]
    tool_events = {"PreToolUse", "PostToolUse"}

    hooks: dict[str, list[dict]] = {}
    for event in events:
        command = f'"{python_exe}" "{script_path}" {event}'
        matcher_entry: dict = {"hooks": [{"type": "command", "command": command}]}
        if event in tool_events:
            matcher_entry["matcher"] = "*"
        hooks[event] = [matcher_entry]

    snippet = {"hooks": hooks}
    return json.dumps(snippet, ensure_ascii=False, indent=2)

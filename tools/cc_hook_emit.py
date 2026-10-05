#!/usr/bin/env python3
"""Claude Code hooks から呼ばれる側のスクリプト。

Claude Code はイベント発生のたびに、このスクリプトを新しいプロセスとして
起動し、イベント内容を JSON で stdin に流し込む。ここでの役割はただ一つ、
「ホワイトリストのフィールドだけを取り出して JSONL に 1 行追記し、即座に
終了する」こと。

設計上の絶対要件（変更時も必ず守ること）:
- 標準ライブラリ以外は import しない。Claude Code の応答を遅らせないため、
  起動が重くなる import（このプロジェクト自身のパッケージも含む）は禁止。
- ネットワーク通信・リスナーは一切開かない。
- ファイルロックは使わない。追記 (`open(..., "a")` + write + flush) は
  行単位でほぼアトミックであり、多少の取りこぼしは許容する。ここで
  ロック待ちをして Claude Code 本体を遅くするほうが害が大きい。
- 例外は握りつぶす。`DESK_BUDDY_HOOK_DEBUG=1` のときだけ stderr に出す。
- **常に終了コード 0 で終わる。** このフックが失敗して Claude Code の
  動作を妨げてはならない。

出力先は環境変数 `DESK_BUDDY_CC_EVENTS_PATH` で差し替えられる。
テストや手動確認では必ずこれを使い、実際の `%LOCALAPPDATA%` を汚さない
こと。未設定時の既定値は `%LOCALAPPDATA%\\desk-buddy\\cc_events.jsonl`。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

#: 1行の最大バイト数。これを超える行はディスクに書かない
#: （読み取り側 `CCEventReader` の 64KB 上限と揃える）
_MAX_LINE_BYTES = 64 * 1024

#: ファイル全体がこのサイズを超えたらローテートする
_MAX_FILE_BYTES = 8 * 1024 * 1024

_DEFAULT_DIR_NAME = ".desk-buddy"  # 本体の Config.data_dir() と同じ
_DEFAULT_FILE_NAME = "cc_events.jsonl"


def _debug(msg: str) -> None:
    """`DESK_BUDDY_HOOK_DEBUG=1` のときだけ stderr に出す。"""
    if os.environ.get("DESK_BUDDY_HOOK_DEBUG") == "1":
        try:
            print(f"[cc_hook_emit] {msg}", file=sys.stderr)
        except Exception:
            # デバッグ出力自体が失敗しても握りつぶす
            pass


def output_path() -> str:
    """イベントファイルの出力先を返す。

    本体の `desk_buddy.config.Config.data_dir()` と同じ規則で決める
    （このスクリプトはパッケージを import できないので、規則を書き写している）。

    1. `DESK_BUDDY_CC_EVENTS_PATH`（ファイルそのものの上書き。テスト用）
    2. `DESK_BUDDY_HOME`（データフォルダの上書き）
    3. `%USERPROFILE%\\.desk-buddy`

    `%LOCALAPPDATA%` は使わない。このフックは Claude デスクトップ（MSIX）の
    配下で起動されることがあり、そこから `%LOCALAPPDATA%` に書くと
    パッケージ専用の場所に振り替えられて、常駐している本体から見えなくなる。
    """
    override = os.environ.get("DESK_BUDDY_CC_EVENTS_PATH")
    if override:
        return override
    home = os.environ.get("DESK_BUDDY_HOME")
    if home:
        return os.path.join(home, _DEFAULT_FILE_NAME)
    base = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(base, _DEFAULT_DIR_NAME, _DEFAULT_FILE_NAME)


def _read_stdin_payload() -> dict:
    """stdin から JSON を読む。空・不正な場合は空 dict を返す（例外にしない）。"""
    try:
        raw = sys.stdin.read()
    except Exception as exc:
        _debug(f"stdin の読み取りに失敗: {exc}")
        return {}

    if not raw or not raw.strip():
        return {}

    try:
        data = json.loads(raw)
    except Exception as exc:
        _debug(f"stdin の JSON 解析に失敗: {exc}")
        return {}

    if not isinstance(data, dict):
        return {}
    return data


def _extract_ok(payload: dict) -> bool | None:
    """PostToolUse の成否を可能なら拾う（best-effort。取れなければ None）。

    Claude Code の `tool_response` の形はツールごとに異なり、成否を示す
    フィールドが必ずあるとは限らない。既知のキーだけを覗き、それ以外は
    一切解釈しない。
    """
    tool_response = payload.get("tool_response")
    if not isinstance(tool_response, dict):
        return None

    success = tool_response.get("success")
    if isinstance(success, bool):
        return success

    is_error = tool_response.get("is_error")
    if isinstance(is_error, bool):
        return not is_error

    return None


#: ユーザーディレクトリのアカウント名。個人情報としてディスクに残さない。
_USER_DIR_WIN = re.compile(r"(?i)([A-Z]:\\Users\\)([^\\/:*?\"<>|]{1,64})")
_USER_DIR_POSIX = re.compile(r"(?i)(/(?:home|Users)/)([^/]{1,64})")


def _scrub_user(path: str) -> str:
    """パス中のアカウント名を ``<user>`` に置き換える。"""
    try:
        out = _USER_DIR_WIN.sub(r"\1<user>", path)
        return _USER_DIR_POSIX.sub(r"\1<user>", out)
    except Exception:
        # 置き換えに失敗したら原文ではなく伏字を返す（fail-closed）
        return "<scrub-failed>"


def build_record(event_type: str, payload: dict) -> dict:
    """ホワイトリストのフィールドだけを取り出してレコードを組み立てる。

    stdin が空・不正でも `event_type` だけは常に記録される。
    """
    record: dict = {
        "ts": int(time.time()),
        "event": event_type,
    }

    # session_id は相関用の識別子でしかないので、頭 8 文字だけあれば足りる。
    session_id = payload.get("session_id")
    if isinstance(session_id, str):
        record["session_id"] = session_id[:8]

    # cwd には Windows のアカウント名がそのまま入る。ディスクに書く前に落とす。
    # `desk_buddy.privacy.redact_path` は使えない — このスクリプトは Claude Code の
    # フックとして毎回起動されるため、パッケージを import すると起動が遅くなる。
    # 標準ライブラリだけで同じ置き換えを行う。
    cwd = payload.get("cwd")
    if isinstance(cwd, str):
        record["cwd"] = _scrub_user(cwd)

    tool_name = payload.get("tool_name")
    if isinstance(tool_name, str):
        record["tool_name"] = tool_name

    hook_event_name = payload.get("hook_event_name")
    if isinstance(hook_event_name, str):
        record["hook_event_name"] = hook_event_name

    if event_type == "PostToolUse":
        ok = _extract_ok(payload)
        if ok is not None:
            record["ok"] = ok

    return record


def _rotate_if_needed(path: str) -> None:
    """ファイルが 8MB を超えていたら `.1` にリネームしてローテートする。"""
    try:
        if not os.path.exists(path):
            return
        if os.path.getsize(path) < _MAX_FILE_BYTES:
            return
        rotated = path + ".1"
        try:
            if os.path.exists(rotated):
                os.remove(rotated)
        except OSError:
            pass
        os.replace(path, rotated)
    except OSError as exc:
        _debug(f"ローテートに失敗: {exc}")


def append_line(path: str, record: dict) -> None:
    """レコードを JSONL として 1 行追記する。"""
    line = json.dumps(record, ensure_ascii=False)
    encoded = line.encode("utf-8")
    if len(encoded) > _MAX_LINE_BYTES:
        _debug("行が64KBを超えたため書き込みを中止")
        return

    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)

    _rotate_if_needed(path)

    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()


def main(argv: list[str]) -> int:
    """エントリポイント。常に 0 を返す。"""
    event_type = argv[1] if len(argv) > 1 else "Unknown"
    try:
        payload = _read_stdin_payload()
        record = build_record(event_type, payload)
        append_line(output_path(), record)
    except Exception as exc:  # noqa: BLE001 — フックが Claude Code を止めてはいけない
        _debug(f"想定外のエラー: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

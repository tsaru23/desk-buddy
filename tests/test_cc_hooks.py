"""Claude Code hooks 連携（integrations.cc_hooks / tools/cc_hook_emit.py）のテスト.

このモジュールが扱うのは「他プロセス（Claude Code hook）が書いた、
信頼できない JSONL ファイル」なので、正常系より **壊れた入力を安全に
読み飛ばせるか** を厚くテストする。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from desk_buddy.integrations.cc_hooks import (
    CCEvent,
    CCEventReader,
    CCState,
    hook_config_snippet,
)

_EMIT_SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "cc_hook_emit.py"


def _write_lines(path: Path, records: list[dict]) -> None:
    """テスト用に JSONL ファイルへレコードを書き込む（追記）。"""
    with path.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()


def _rec(event: str, ts: int = 1_700_000_000, **extra: object) -> dict:
    rec: dict = {"ts": ts, "event": event}
    rec.update(extra)
    return rec


# --- CCEventReader: 正常系 ------------------------------------------------


def test_poll_returns_events_from_valid_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")  # ファイルを先に作っておく

    reader = CCEventReader(path)
    # 初回 poll() は「起動時点の末尾」を基準にするだけで、何も返さない
    assert reader.poll() == []

    _write_lines(
        path,
        [
            _rec("UserPromptSubmit", cwd="C:\\dev\\automation\\desk-buddy"),
            _rec("PostToolUse", tool_name="Bash", ok=True),
        ],
    )

    events = reader.poll()
    assert len(events) == 2
    assert events[0].event == "UserPromptSubmit"
    assert events[0].project == "desk-buddy"
    assert events[1].event == "PostToolUse"
    assert events[1].tool_name == "Bash"
    assert events[1].ok is True
    assert reader.dropped == 0


def test_poll_does_not_replay_past_events_on_startup(tmp_path: Path) -> None:
    """起動時は末尾から開始し、過去分を一気に流し込まない。"""
    path = tmp_path / "cc_events.jsonl"
    _write_lines(path, [_rec("Stop")])

    reader = CCEventReader(path)
    assert reader.poll() == []  # 起動前に書かれた分は無視

    _write_lines(path, [_rec("Notification")])
    events = reader.poll()
    assert [e.event for e in events] == ["Notification"]


def test_poll_returns_empty_list_when_file_missing(tmp_path: Path) -> None:
    reader = CCEventReader(tmp_path / "does_not_exist.jsonl")
    assert reader.poll() == []
    assert reader.dropped == 0


# --- CCEventReader: 壊れた入力 ---------------------------------------------


def test_invalid_json_line_is_dropped_but_following_lines_are_read(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    with path.open("a", encoding="utf-8") as f:
        f.write("{not valid json\n")
        f.write(json.dumps(_rec("Stop")) + "\n")
        f.flush()

    events = reader.poll()
    assert [e.event for e in events] == ["Stop"]
    assert reader.dropped == 1


def test_unknown_event_type_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    _write_lines(
        path,
        [_rec("SomeFutureEventType"), _rec("Stop")],
    )
    events = reader.poll()
    assert [e.event for e in events] == ["Stop"]
    assert reader.dropped == 1


def test_line_exceeding_64kb_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    huge_tool_name = "x" * (70 * 1024)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(_rec("PreToolUse", tool_name=huge_tool_name)) + "\n")
        f.write(json.dumps(_rec("Stop")) + "\n")
        f.flush()

    events = reader.poll()
    assert [e.event for e in events] == ["Stop"]
    assert reader.dropped == 1


def test_non_dict_json_line_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps([1, 2, 3]) + "\n")
        f.write(json.dumps(_rec("Stop")) + "\n")
        f.flush()

    events = reader.poll()
    assert [e.event for e in events] == ["Stop"]
    assert reader.dropped == 1


# --- CCEventReader: ローテート ---------------------------------------------


def test_poll_rereads_from_start_after_rotation(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    _write_lines(path, [_rec("UserPromptSubmit")] * 5)

    reader = CCEventReader(path)
    assert reader.poll() == []  # 末尾から開始

    _write_lines(path, [_rec("Notification")])
    assert len(reader.poll()) == 1

    # ローテート: 短い内容で新規ファイルとして書き直す(サイズが縮む)
    path.write_text(json.dumps(_rec("Stop")) + "\n", encoding="utf-8")

    events = reader.poll()
    assert [e.event for e in events] == ["Stop"]


def test_reset_makes_next_poll_start_from_end_again(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    _write_lines(path, [_rec("Stop")])

    reader = CCEventReader(path)
    reader.poll()  # 起動時点の末尾を記録

    reader.reset()
    # reset 後、ファイルはそのまま(追記なし)でも先頭から読み直すのではなく、
    # 「現時点の末尾」を新たな起点として扱う(＝何も返らない)
    assert reader.poll() == []


# --- プライバシー: cwd のユーザー名がプロジェクト名に残らない ---------------


def test_windows_username_does_not_leak_into_project(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    _write_lines(
        path,
        [_rec("UserPromptSubmit", cwd="C:\\Users\\tanaka-taro\\dev\\myproj")],
    )
    events = reader.poll()
    assert len(events) == 1
    assert events[0].project is not None
    assert "tanaka-taro" not in events[0].project


def test_username_only_cwd_does_not_leak(tmp_path: Path) -> None:
    """cwd がユーザーディレクトリそのものでも実名は残らない。"""
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    _write_lines(path, [_rec("Stop", cwd="C:\\Users\\tanaka-taro")])
    events = reader.poll()
    assert len(events) == 1
    assert "tanaka-taro" not in (events[0].project or "")


def test_missing_cwd_yields_no_project(tmp_path: Path) -> None:
    path = tmp_path / "cc_events.jsonl"
    path.write_text("", encoding="utf-8")
    reader = CCEventReader(path)
    assert reader.poll() == []

    _write_lines(path, [_rec("Stop")])
    events = reader.poll()
    assert events[0].project is None


# --- CCState ---------------------------------------------------------------


def test_state_notification_sets_and_stop_clears_permission_pending() -> None:
    state = CCState()
    assert state.permission_pending is False

    state.apply(CCEvent(ts=1, event="Notification", tool_name=None, project=None, ok=None))
    assert state.permission_pending is True

    state.apply(CCEvent(ts=2, event="Stop", tool_name=None, project=None, ok=None))
    assert state.permission_pending is False


def test_state_busy_between_prompt_submit_and_stop() -> None:
    state = CCState()
    assert state.busy is False

    state.apply(
        CCEvent(ts=1, event="UserPromptSubmit", tool_name=None, project=None, ok=None)
    )
    assert state.busy is True

    state.apply(CCEvent(ts=2, event="Stop", tool_name=None, project=None, ok=None))
    assert state.busy is False


def test_state_idle_since_none_before_first_stop() -> None:
    state = CCState()
    assert state.idle_since is None


def test_state_idle_since_measures_elapsed_time_since_stop() -> None:
    now = [100.0]
    state = CCState(clock=lambda: now[0])

    state.apply(CCEvent(ts=1, event="Stop", tool_name=None, project=None, ok=None))
    assert state.idle_since == 0.0

    now[0] = 130.0
    assert state.idle_since == 30.0


def test_state_test_fail_streak_increments_and_resets() -> None:
    state = CCState()
    assert state.test_fail_streak == 0

    fail = CCEvent(ts=1, event="PostToolUse", tool_name="Bash", project=None, ok=False)
    state.apply(fail)
    state.apply(fail)
    assert state.test_fail_streak == 2

    success = CCEvent(ts=2, event="PostToolUse", tool_name="Bash", project=None, ok=True)
    state.apply(success)
    assert state.test_fail_streak == 0


def test_state_test_fail_streak_unaffected_when_ok_unknown() -> None:
    """成否が取れなかった(ok=None)場合は連続回数を変えない。"""
    state = CCState()
    fail = CCEvent(ts=1, event="PostToolUse", tool_name="Bash", project=None, ok=False)
    unknown = CCEvent(ts=2, event="PostToolUse", tool_name="Read", project=None, ok=None)

    state.apply(fail)
    state.apply(unknown)
    assert state.test_fail_streak == 1


# --- hook_config_snippet ----------------------------------------------------


def test_hook_config_snippet_returns_valid_json() -> None:
    snippet = hook_config_snippet("C:\\Python312\\python.exe", "C:\\dev\\tools\\cc_hook_emit.py")
    data = json.loads(snippet)  # 妥当な JSON であること
    assert "hooks" in data
    for event in (
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Notification",
        "Stop",
    ):
        assert event in data["hooks"]


def test_hook_config_snippet_never_writes_settings_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """`~/.claude/settings.json` を絶対に自動更新しないことの確認。

    `Path.write_text` を monkeypatch し、呼ばれたら即座に失敗させる。
    """

    def _forbidden_write_text(self: Path, *args: object, **kwargs: object) -> None:
        raise AssertionError(
            f"hook_config_snippet() がファイルへの書き込みを行おうとした: {self}"
        )

    monkeypatch.setattr(Path, "write_text", _forbidden_write_text)

    snippet = hook_config_snippet("python", "cc_hook_emit.py")
    assert isinstance(snippet, str)
    json.loads(snippet)  # 例外が出ないこと


# --- tools/cc_hook_emit.py（サブプロセスとして実際に起動する） -------------


def _run_emit(event: str, stdin_text: str, env_path: Path) -> subprocess.CompletedProcess:
    import os

    env = dict(os.environ)
    env["DESK_BUDDY_CC_EVENTS_PATH"] = str(env_path)
    env.pop("DESK_BUDDY_HOOK_DEBUG", None)
    return subprocess.run(
        [sys.executable, str(_EMIT_SCRIPT), event],
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def test_emit_appends_line_to_env_overridden_path(tmp_path: Path) -> None:
    out_path = tmp_path / "cc_events.jsonl"
    payload = json.dumps({"session_id": "x", "cwd": "C:\\dev\\foo"})

    result = _run_emit("Stop", payload, out_path)

    assert result.returncode == 0
    assert out_path.exists()
    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "Stop"
    assert record["cwd"] == "C:\\dev\\foo"
    assert record["session_id"] == "x"
    assert "ts" in record


def test_emit_exits_zero_on_empty_stdin(tmp_path: Path) -> None:
    out_path = tmp_path / "cc_events.jsonl"
    result = _run_emit("Notification", "", out_path)
    assert result.returncode == 0
    # イベント種別だけは記録される
    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "Notification"


def test_emit_exits_zero_on_broken_stdin(tmp_path: Path) -> None:
    out_path = tmp_path / "cc_events.jsonl"
    result = _run_emit("PreToolUse", "{this is not json at all", out_path)
    assert result.returncode == 0
    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "PreToolUse"


def test_emit_never_writes_to_real_localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """環境変数を指定した場合、実際の %LOCALAPPDATA% には一切触れないことの確認。"""
    fake_localappdata = tmp_path / "fake_localappdata"
    out_path = tmp_path / "override" / "cc_events.jsonl"

    import os

    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(fake_localappdata)
    env["DESK_BUDDY_CC_EVENTS_PATH"] = str(out_path)

    result = subprocess.run(
        [sys.executable, str(_EMIT_SCRIPT), "Stop"],
        input=json.dumps({"cwd": "C:\\dev\\foo"}),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert result.returncode == 0
    assert out_path.exists()
    # DESK_BUDDY_CC_EVENTS_PATH を指定した以上、fake_localappdata 配下には
    # 何も作られない。
    assert not fake_localappdata.exists()


def test_file_created_after_reader_is_read_from_the_start(tmp_path) -> None:
    """追尾開始時に存在しなかったファイルは、先頭から読むこと.

    新規インストール直後は Claude Code が一度もフックを撃っておらず
    `cc_events.jsonl` が無い。以前はこの状態で作られたリーダーが
    「初回は末尾から」の規則を後から適用してしまい、最初のイベントを
    丸ごと取りこぼして連携が黙って動かなくなっていた。
    """
    import json
    from desk_buddy.integrations.cc_hooks import CCEventReader

    p = tmp_path / "cc.jsonl"
    r = CCEventReader(p)          # この時点ではファイルが無い
    assert r.poll() == []

    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": 1, "event": "Notification"}) + "\n")

    evs = r.poll()
    assert [e.event for e in evs] == ["Notification"]


def test_pre_existing_history_is_still_skipped(tmp_path) -> None:
    """逆に、起動前から溜まっていた過去分は流し込まないこと."""
    import json
    from desk_buddy.integrations.cc_hooks import CCEventReader

    p = tmp_path / "cc.jsonl"
    with p.open("w", encoding="utf-8") as f:
        for _ in range(5):
            f.write(json.dumps({"ts": 1, "event": "Stop"}) + "\n")

    r = CCEventReader(p)          # 既にファイルがある
    assert r.poll() == []         # 過去 5 件は読まない

    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": 2, "event": "Notification"}) + "\n")
    assert [e.event for e in r.poll()] == ["Notification"]


def test_hook_and_reader_agree_on_default_path(tmp_path, monkeypatch) -> None:
    """フックの出力先と本体の読み取り先が、既定の規則で一致すること.

    ずれていると、Claude Code のイベントが本体に一度も届かない（実際に起きた）。
    """
    import importlib.util
    from pathlib import Path

    from desk_buddy.integrations.cc_hooks import CCEventReader

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("cc_hook_emit", root / "tools" / "cc_hook_emit.py")
    emit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(emit)

    monkeypatch.delenv("DESK_BUDDY_CC_EVENTS_PATH", raising=False)
    for env in ({"USERPROFILE": str(tmp_path / "home")},
                {"USERPROFILE": str(tmp_path / "home"), "DESK_BUDDY_HOME": str(tmp_path / "custom")}):
        monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "should-not-be-used"))
        assert Path(emit.output_path()) == CCEventReader()._path   # type: ignore[attr-defined]
        assert "should-not-be-used" not in emit.output_path()

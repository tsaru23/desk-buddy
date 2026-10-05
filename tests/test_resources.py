"""実行ファイル化まわり（resources / hook_emit / --stop / --replace）のテスト.

`sys.frozen` を模して、開発時と PyInstaller で固めたときの両方の解決結果を確かめる。
実機のプロセスは一切止めない（`--stop` / `--replace` は関数を差し替えて確かめる）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from desk_buddy import __main__ as entry
from desk_buddy import resources

_REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """固めた状態を模す。戻り値はインストール先."""
    install = tmp_path / "Programs" / "desk-buddy"
    (install / "_internal").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(install / "_internal"), raising=False)
    monkeypatch.setattr(sys, "executable", str(install / "desk-buddy.exe"))
    return install


class TestAssetsDir:
    def test_開発時はリポジトリのassets(self) -> None:
        assert resources.assets_dir() == _REPO / "assets"
        assert (resources.assets_dir() / "sprites" / "idle.png").exists()

    def test_固めたときはMEIPASS配下(self, frozen: Path) -> None:
        assert resources.assets_dir() == frozen / "_internal" / "assets"

    def test_MEIPASSが無ければ実行ファイルの隣(
        self, frozen: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delattr(sys, "_MEIPASS")
        assert resources.assets_dir() == frozen / "assets"


class TestHookCommand:
    def test_開発時はpythonでスクリプトを呼ぶ(self) -> None:
        script = _REPO / "tools" / "cc_hook_emit.py"
        assert resources.hook_command("Stop") == f'"{sys.executable}" "{script}" Stop'

    def test_固めたときはhook_exeを呼ぶ(self, frozen: Path) -> None:
        expected = f'"{frozen / "desk-buddy-hook.exe"}" PostToolUse'
        assert resources.hook_command("PostToolUse") == expected


class TestHookSnippet:
    def test_固めたときは全イベントがhook_exe(self, frozen: Path) -> None:
        from desk_buddy.integrations.cc_hooks import hook_config_snippet

        snippet = json.loads(entry._hook_snippet(hook_config_snippet))
        assert set(snippet["hooks"]) == {
            "UserPromptSubmit", "PreToolUse", "PostToolUse", "Notification", "Stop",
        }
        for event, entries in snippet["hooks"].items():
            assert entries[0]["hooks"][0]["command"] == resources.hook_command(event)
        # matcher など骨組みは hook_config_snippet のまま
        assert snippet["hooks"]["PreToolUse"][0]["matcher"] == "*"

    def test_開発時は従来と同じコマンド(self) -> None:
        from desk_buddy.integrations.cc_hooks import hook_config_snippet

        script = _REPO / "tools" / "cc_hook_emit.py"
        old = hook_config_snippet(sys.executable, str(script))
        assert json.loads(entry._hook_snippet(hook_config_snippet)) == json.loads(old)


class TestHookEmitEntry:
    def test_重いモジュールをimportしない(self) -> None:
        """フックは Claude Code から毎回起動される。import が増えたら気づけるようにする."""
        code = (
            "import sys; import desk_buddy.hook_emit as h; h._load_emit();"
            "bad = [m for m in ('tkinter','PIL','sqlite3','desk_buddy.store','desk_buddy.app',"
            "'desk_buddy.presence') if m in sys.modules];"
            "print(','.join(bad))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, cwd=_REPO
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == ""

    def test_stdinのJSONを1行追記して0で終わる(self, tmp_path: Path) -> None:
        events = tmp_path / "ev.jsonl"
        env = {"DESK_BUDDY_CC_EVENTS_PATH": str(events), "PATH": ""}
        proc = subprocess.run(
            [sys.executable, "-m", "desk_buddy.hook_emit", "Stop"],
            input="{}", capture_output=True, text=True, env=env, cwd=_REPO,
        )
        assert proc.returncode == 0, proc.stderr
        lines = events.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0])["event"] == "Stop"


class TestSelectInstances:
    procs = [
        {"ProcessId": 10, "Name": "desk-buddy.exe", "CommandLine": '"C:\\x\\desk-buddy.exe" --logger-only'},
        {"ProcessId": 11, "Name": "pythonw.exe", "CommandLine": '"pythonw.exe" -m desk_buddy --logger-only'},
        {"ProcessId": 12, "Name": "python.exe", "CommandLine": "python C:\\r\\src\\desk_buddy\\__main__.py"},
        {"ProcessId": 13, "Name": "desk-buddy-hook.exe", "CommandLine": "desk-buddy-hook.exe Stop"},
        {"ProcessId": 14, "Name": "python.exe", "CommandLine": "python -m pytest tests/"},
        {"ProcessId": 15, "Name": "desk-buddy.exe", "CommandLine": "desk-buddy.exe --report"},
        {"ProcessId": 16, "Name": "notepad.exe", "CommandLine": "notepad desk_buddy.txt"},
        {"ProcessId": 17, "Name": "desk-buddy.exe", "CommandLine": None},
    ]

    def test_exeとpython_mの両方を選ぶ(self) -> None:
        assert entry.select_instances(self.procs, set()) == [10, 11, 12, 17]

    def test_自分と親は除く(self) -> None:
        assert entry.select_instances(self.procs, {10, 12}) == [11, 17]

    def test_祖先をたどる(self) -> None:
        procs = [
            {"ProcessId": 1, "ParentProcessId": 0},
            {"ProcessId": 2, "ParentProcessId": 1},
            {"ProcessId": 3, "ParentProcessId": 2},
        ]
        assert entry._ancestors(procs, 3) == {1, 2, 3}


class TestStopAndReplace:
    def test_stopは対象を止めて件数を返す(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(entry, "_list_processes", lambda: [
            {"ProcessId": 100, "ParentProcessId": 1, "Name": "desk-buddy.exe", "CommandLine": "desk-buddy.exe"},
            {"ProcessId": 101, "ParentProcessId": 1, "Name": "explorer.exe", "CommandLine": "explorer.exe"},
        ])
        killed: list[int] = []
        monkeypatch.setattr(entry.os, "kill", lambda pid, sig: killed.append(pid))
        monkeypatch.setattr(entry, "_wait_exit", lambda pid, t: True)
        assert entry.stop_running() == 1
        assert killed == [100]

    def test_一覧が取れなくても例外にしない(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom() -> list:
            raise RuntimeError("x")

        monkeypatch.setattr(entry, "_list_processes", boom)
        assert entry.stop_running() == 0

    def test_stopオプションは終了コード0(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(entry, "stop_running", lambda: 2)
        assert entry.main(["--stop"]) == 0
        assert "2" in capsys.readouterr().out

    def test_replaceは止めてからロックを取り起動する(self, monkeypatch: pytest.MonkeyPatch) -> None:
        order: list[str] = []

        class FakeGuard:
            def __init__(self, name: str) -> None:
                order.append("guard")

            def acquire(self) -> None:
                order.append("acquire")

            def release(self) -> None:
                order.append("release")

        class FakeApp:
            config = None

            def __enter__(self) -> "FakeApp":
                return self

            def __exit__(self, *a: object) -> None:
                return None

        monkeypatch.setattr(entry, "stop_running", lambda: order.append("stop") or 1)
        monkeypatch.setattr(entry, "SingleInstance", FakeGuard)
        monkeypatch.setattr(entry, "DeskBuddyApp", FakeApp)
        monkeypatch.setattr(entry, "_setup_logging", lambda v: None)
        monkeypatch.setattr(entry, "run_gui", lambda app, d: order.append("gui") or 0)
        assert entry.main(["--replace"]) == 0
        assert order == ["stop", "guard", "acquire", "gui", "release"]

    def test_stopとreplaceは同時に指定できない(self) -> None:
        with pytest.raises(SystemExit):
            entry.main(["--stop", "--replace"])


class TestMutexName:
    def test_既定は共通名(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("DESK_BUDDY_HOME", raising=False)
        assert entry._mutex_name() == entry.MUTEX_NAME

    def test_HOMEを分けたら別のロック(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("DESK_BUDDY_HOME", str(tmp_path))
        assert entry._mutex_name() != entry.MUTEX_NAME
        assert entry._mutex_name().startswith(entry.MUTEX_NAME)

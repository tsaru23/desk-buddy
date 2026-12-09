"""エントリポイント.

    python -m desk_buddy                  マスコットを表示して常駐
    python -m desk_buddy --logger-only    GUI なしで観測だけ行う
    python -m desk_buddy --print-hook-config   Claude Code 用の設定を表示
    python -m desk_buddy --replace        動いている desk-buddy を止めてから、マスコットとして起動
    python -m desk_buddy --stop           動いている desk-buddy を止めて終了
    python -m desk_buddy --report [--date YYYY-MM-DD]   作業時間の内訳を開いて終了

`--logger-only` は閾値の実測用。DESIGN.md § A の `flow_score >= 0.45` などは
すべて仮置きの値で、2 週間ほどログを溜めてから調整する前提になっている。
GUI を出さないぶん常駐は軽く、先にこれだけ走らせておける。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from datetime import date
from typing import Any

from desk_buddy import resources
from desk_buddy.app import EYE_REST_GESTURE_S, DeskBuddyApp, display_seconds
from desk_buddy.single_instance import MUTEX_NAME, AlreadyRunningError, SingleInstance

log = logging.getLogger("desk_buddy")

#: GUI モードで `tick()` を回す間隔（ミリ秒）。
#: アニメーションは MascotWindow が別に回しているので、頭脳側は 1 秒で足りる。
TICK_INTERVAL_MS = 1000


def _setup_logging(verbose: bool) -> None:
    """ログの出力先を決める。

    `pythonw.exe` で起動されると `sys.stderr` が `None` になる。
    自動起動はコンソールを出さないためにこれを使うので、その場合は
    ファイルに逃がす。ここを黙って壊れたままにすると、
    自動起動したときだけ何も分からなくなる。
    """
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

    if sys.stderr is not None:
        logging.basicConfig(level=level, format=fmt, stream=sys.stderr)
        return

    from logging.handlers import RotatingFileHandler

    from desk_buddy.config import Config

    log_path = Config.data_dir() / "desk-buddy.log"
    handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(fmt))
    logging.basicConfig(level=level, handlers=[handler])
    logging.getLogger("desk_buddy").info("ログの出力先: %s", log_path)


def run_logger_only(app: DeskBuddyApp, duration_s: float | None) -> int:
    """GUI を出さず、観測とルール評価だけを回す。"""
    stop = {"now": False}

    def _handle(_sig: int, _frm: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGINT, _handle)
    try:
        signal.signal(signal.SIGTERM, _handle)
    except (AttributeError, ValueError):
        pass  # Windows では SIGTERM を扱えない場合がある

    started = time.time()
    log.info("ロガーモードで開始しました（Ctrl+C で終了）")
    while not stop["now"]:
        intent = app.tick()
        if intent.nudge is not None:
            # GUI が無いので表示はしない。反応は記録しない方針のためログのみ。
            log.info("[nudge] %s", intent.nudge.message)
        if duration_s is not None and (time.time() - started) >= duration_s:
            break
        time.sleep(1.0)
    return 0


def run_gui(app: DeskBuddyApp, duration_s: float | None) -> int:
    """マスコットを表示して常駐する。"""
    from desk_buddy.presence.sprite import PillowNotAvailableError, SpriteSet
    from desk_buddy.presence.state import StateMachine
    from desk_buddy.presence.window import MascotWindow

    try:
        sprites = SpriteSet(resources.assets_dir())
    except PillowNotAvailableError:
        log.error(
            "Pillow が入っていないためマスコットを表示できません。"
            'pip install -e ".[gui]" を実行するか --logger-only を使ってください'
        )
        return 2

    window = MascotWindow(sprites, app.config)
    machine = StateMachine()

    # `walking` は状態機械の一時状態ではなく `idle` のサブ挙動なので、
    # push_temp には渡さず表示側で扱う（渡すと ValueError になる）。
    walk_until = {"t": 0.0}
    WALK_DURATION_S = 3.0
    eye_rest_until = {"t": 0.0}

    def on_tick() -> None:
        now = time.time()
        intent = app.tick(now)
        machine.set_base(intent.base_state)

        if intent.nudge is not None:
            machine.push_temp("talking", intent.display_s)
            window.say(intent.nudge.message, ttl_s=intent.display_s)
        elif intent.hide_bubble:
            # stuck_loop の吹き出しを、状態が戻ったので早めに閉じる。
            window.hide_bubble()
        elif intent.eye_rest:
            # 目を休める合図。声はかけず、しばらく目を閉じて見せるだけ。
            eye_rest_until["t"] = now + EYE_REST_GESTURE_S
        elif machine.base == "idle" and machine.should_walk(now):
            walk_until["t"] = now + WALK_DURATION_S

        display = machine.tick(now)
        if display in ("idle", "focus") and now < eye_rest_until["t"]:
            display = "sleeping"
        elif display == "idle" and now < walk_until["t"]:
            display = "walking"
        window.set_state(display)
        window.root.after(TICK_INTERVAL_MS, on_tick)

    def on_mascot_click(_e: object = None) -> None:
        """クリックされたら、今の状況をその場で返す。

        ローカルのデータだけで作るので、押した瞬間に出る。
        """
        text = app.status_text()
        ttl = display_seconds(text)
        machine.push_temp("talking", ttl)
        window.say(text, ttl_s=ttl)

    def on_open_report() -> None:
        """右クリックメニューから、今日のスクリーンタイムを既定のブラウザで開く。"""
        from desk_buddy.report.html import write_report

        try:
            write_report(app.store, date.today())
        except Exception:  # noqa: BLE001 — レポートの失敗で常駐を止めない
            log.exception("スクリーンタイムを開けませんでした")

    window.on_click(on_mascot_click)
    window.add_menu_command("スクリーンタイムを開く", on_open_report)
    window.on_double_click(lambda _e=None: app.mute_for(30 * 60))
    window.root.after(TICK_INTERVAL_MS, on_tick)

    if duration_s is not None:
        window.root.after(int(duration_s * 1000), window.stop)

    log.info("マスコットを起動しました")
    try:
        window.run()
    except KeyboardInterrupt:
        window.stop()
    return 0


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"YYYY-MM-DD の形式で指定してください: {value}")


def run_report(day: date | None) -> int:
    """作業時間の内訳を生成して開き、終了する。

    常駐とは独立で、単一インスタンスのロックは取らない（DB は読むだけ）。
    """
    from desk_buddy.report.html import write_report
    from desk_buddy.store import Store

    with Store() as store:
        path = write_report(store, day or date.today())
    print(path)
    return 0


def _hook_snippet(make_snippet: Any) -> str:
    """`--print-hook-config` の出力を作る.

    JSON の骨組み（イベント一覧・matcher）は `hook_config_snippet` に任せ、
    コマンド行だけを `resources.hook_command` で差し替える。開発時は
    `python "…\\cc_hook_emit.py" <event>`、固めたときは
    `"…\\desk-buddy-hook.exe" <event>` になる。
    """
    snippet = json.loads(make_snippet(sys.executable, ""))
    for event, entries in snippet["hooks"].items():
        for entry in entries:
            for hook in entry["hooks"]:
                hook["command"] = resources.hook_command(event)
    return json.dumps(snippet, ensure_ascii=False, indent=2)


def _mutex_name() -> str:
    """単一インスタンスのロック名.

    `DESK_BUDDY_HOME` でデータの置き場所を分けているときは、別の desk-buddy として
    扱う（同じ DB に書かないので二重記録にならない）。動作確認を常駐中の本物を
    止めずに行うための口でもある。
    """
    home = os.environ.get("DESK_BUDDY_HOME")
    if not home:
        return MUTEX_NAME
    digest = hashlib.sha1(home.lower().encode("utf-8")).hexdigest()[:12]
    return f"{MUTEX_NAME}-{digest}"


def _acquire(guard: SingleInstance, retry: bool, timeout_s: float = 5.0) -> None:
    """ロックを取る。`retry` のときは、止めた側が解放するのを少し待つ。"""
    deadline = time.time() + timeout_s
    while True:
        try:
            guard.acquire()
            return
        except AlreadyRunningError:
            if not retry or time.time() >= deadline:
                raise
            time.sleep(0.2)


#: 止める対象にしない起動（すぐ終わる用事のもの）
_SHORT_LIVED_FLAGS = ("--report", "--print-hook-config", "--stop")

#: `python -m desk_buddy` / `python …\\desk_buddy\\__main__.py` の形
_PY_MODULE_RE = re.compile(r"-m\s+desk_buddy(\s|$)|desk_buddy[\\/]__main__\.py", re.IGNORECASE)


def select_instances(
    processes: list[dict[str, Any]], exclude_pids: set[int]
) -> list[int]:
    """プロセス一覧から、止める対象の PID を選ぶ（純粋関数）.

    `desk-buddy.exe` と、`python -m desk_buddy` の両方を対象にする。
    フック用の `desk-buddy-hook.exe` や、`--report` などすぐ終わる起動は含めない。
    """
    pids: list[int] = []
    for proc in processes:
        pid = int(proc.get("ProcessId") or 0)
        if not pid or pid in exclude_pids:
            continue
        name = str(proc.get("Name") or "").lower()
        cmd = str(proc.get("CommandLine") or "")
        if any(flag in cmd for flag in _SHORT_LIVED_FLAGS):
            continue
        if name == "desk-buddy.exe":
            pids.append(pid)
        elif name in ("python.exe", "pythonw.exe") and _PY_MODULE_RE.search(cmd):
            pids.append(pid)
    return pids


def _list_processes() -> list[dict[str, Any]]:
    """Win32_Process の一覧（PID・親 PID・名前・コマンドライン）を取る."""
    ps = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
        "ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError("プロセス一覧を取得できませんでした")
    data = json.loads(result.stdout)
    return data if isinstance(data, list) else [data]


def _ancestors(processes: list[dict[str, Any]], pid: int) -> set[int]:
    """自分とその親をたどった PID の集合（venv のランチャーを巻き込まないため）."""
    parents = {int(p["ProcessId"]): int(p.get("ParentProcessId") or 0) for p in processes}
    seen: set[int] = set()
    while pid and pid not in seen:
        seen.add(pid)
        pid = parents.get(pid, 0)
    return seen


def _wait_exit(pid: int, timeout_s: float) -> bool:
    """プロセスが終わるのを待つ。終わっていれば True."""
    import ctypes

    kernel32 = ctypes.windll.kernel32
    SYNCHRONIZE = 0x00100000
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return True  # もう存在しない
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout_s * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


def stop_running() -> int:
    """動いている desk-buddy を止めて、止めた数を返す.

    強制終了だが、ミューテックスは OS が解放し、SQLite は WAL なので壊れない
    （`stop.bat` と同じ扱い）。終わるまで待ってから戻る。
    """
    try:
        processes = _list_processes()
    except Exception:  # noqa: BLE001 — 一覧が取れなくても起動側は続ける
        log.exception("動いている desk-buddy を探せませんでした")
        return 0

    targets = select_instances(processes, _ancestors(processes, os.getpid()))
    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)  # Windows では TerminateProcess
            log.info("desk-buddy を止めました (PID %d)", pid)
        except OSError:
            log.warning("PID %d を止められませんでした", pid)
    for pid in targets:
        _wait_exit(pid, 5.0)
    return len(targets)


def run_stop() -> int:
    """`--stop`: 動いている desk-buddy を止めて終了する."""
    count = stop_running()
    print(f"{count} 件のプロセスを止めました" if count else "desk-buddy は動いていません")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="desk_buddy", description="デスクトップ常駐アシスタント")
    parser.add_argument("--logger-only", action="store_true", help="GUI を出さず観測だけ行う")
    parser.add_argument("--print-hook-config", action="store_true",
                        help="Claude Code 用のフック設定を表示する（書き込みはしない）")
    parser.add_argument("--report", action="store_true",
                        help="作業時間の内訳を HTML にして開き、終了する（常駐しない）")
    parser.add_argument("--date", type=_parse_date, default=None, metavar="YYYY-MM-DD",
                        help="--report で対象にする日（既定: 今日）")
    parser.add_argument("--replace", action="store_true",
                        help="動いている desk-buddy を止めてから、マスコットとして起動する")
    parser.add_argument("--stop", action="store_true",
                        help="動いている desk-buddy を止めて終了する")
    parser.add_argument("--duration", type=float, default=None,
                        help="指定秒数で自動終了する（動作確認用）")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)

    if args.date is not None and not args.report:
        parser.error("--date は --report と一緒に指定してください")

    if args.stop and args.replace:
        parser.error("--stop と --replace は一緒に指定できません")

    if args.stop:
        return run_stop()

    if args.report:
        return run_report(args.date)

    if args.print_hook_config:
        from desk_buddy.integrations.cc_hooks import hook_config_snippet

        print("以下を ~/.claude/settings.json に手で追記してください:\n")
        print(_hook_snippet(hook_config_snippet))
        return 0

    # 自動起動のロガーが常駐したままマスコットを起動すると、2 つの SensorHub が
    # 同じ DB に書き込んでイベントが二重記録される。先に弾く。
    if args.replace:
        stop_running()

    try:
        guard = SingleInstance(_mutex_name())
        _acquire(guard, retry=args.replace)
    except AlreadyRunningError as exc:
        log.error("%s", exc)
        return 1

    try:
        with DeskBuddyApp() as app:
            if args.logger_only:
                return run_logger_only(app, args.duration)
            return run_gui(app, args.duration)
    finally:
        guard.release()


if __name__ == "__main__":
    sys.exit(main())

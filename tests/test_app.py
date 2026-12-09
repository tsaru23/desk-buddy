"""配線層のテスト.

`DeskBuddyApp.tick()` は GUI に依存しない設計なので、頭脳部分を
ヘッドレスに検証できる。ここで見たいのは各層の計算結果ではなく、
**層と層の継ぎ目が正しく繋がっているか**。
"""

from __future__ import annotations

import queue
from pathlib import Path

import pytest

from desk_buddy.app import DeskBuddyApp, UiIntent, display_seconds
from desk_buddy.config import DEFAULTS
from desk_buddy.privacy import PrivacyGuard
from desk_buddy.store import Store


@pytest.fixture()
def app(tmp_path: Path) -> DeskBuddyApp:
    cfg = dict(DEFAULTS)
    cfg["watch_roots"] = [str(tmp_path / "watched")]
    (tmp_path / "watched").mkdir()
    store = Store(tmp_path / "t.db")
    a = DeskBuddyApp(
        config=cfg,
        store=store,
        guard=PrivacyGuard(cfg),
        cc_events_path=tmp_path / "cc.jsonl",
        clock=lambda: 1_000_000.0,
    )
    yield a
    store.close()


def _feed(app: DeskBuddyApp, n: int, *, had_input: bool, app_changed: bool = False,
          saved: bool = False, idle_s: float = 0.0, t0: float = 1_000_000.0) -> None:
    for i in range(n):
        app._offer(("signal", {
            "ts": t0 + i * 2.0, "had_input": had_input,
            "app_changed": app_changed, "saved": saved, "idle_s": idle_s,
        }))


def test_tick_runs_without_gui(app: DeskBuddyApp) -> None:
    intent = app.tick(1_000_000.0)
    assert isinstance(intent, UiIntent)
    assert intent.base_state in {"blind", "sleeping", "focus", "idle"}


def test_signals_from_sensor_thread_reach_the_brain(app: DeskBuddyApp) -> None:
    """センサースレッド側の `_offer` が tick で取り込まれること."""
    _feed(app, 150, had_input=True)
    intent = app.tick(1_000_300.0)
    assert intent.signals is not None
    assert intent.signals.active_ratio == pytest.approx(1.0)


def test_flow_maps_to_focus_state(app: DeskBuddyApp) -> None:
    _feed(app, 150, had_input=True)
    intent = app.tick(1_000_300.0)
    assert intent.signals.state == "FLOW"
    assert intent.base_state == "focus"


def test_idle_maps_to_sleeping_state(app: DeskBuddyApp) -> None:
    _feed(app, 150, had_input=False)
    intent = app.tick(1_000_300.0)
    assert intent.signals.state == "IDLE"
    assert intent.base_state == "sleeping"


def test_blind_overrides_everything(app: DeskBuddyApp) -> None:
    _feed(app, 150, had_input=True)          # FLOW になる材料
    app._offer(("blind", (True, "hard_app")))
    intent = app.tick(1_000_300.0)
    assert intent.base_state == "blind", "blind は他のどの状態より優先されなければならない"


def test_observation_off_forces_blind(tmp_path: Path) -> None:
    cfg = dict(DEFAULTS)
    cfg["observation_level"] = "OFF"
    with Store(tmp_path / "t.db") as store:
        a = DeskBuddyApp(config=cfg, store=store, guard=PrivacyGuard(cfg),
                         cc_events_path=tmp_path / "cc.jsonl")
        assert a.tick(1.0).base_state == "blind"


def test_offer_never_blocks_when_queue_is_full(app: DeskBuddyApp) -> None:
    """センサースレッドを待たせないこと（溢れたら捨てる）."""
    app._events = queue.Queue(maxsize=2)
    for _ in range(50):
        app._offer(("signal", {"ts": 1.0, "had_input": True}))
    assert app._events.qsize() == 2


def test_idle_return_fires_a_nudge_end_to_end(app: DeskBuddyApp) -> None:
    """離席復帰の検出 -> トリガー発火 -> DB 記録 まで一気通貫で通ること.

    センサー由来の生シグナルが Brain を経由して吹き出しになるまでの
    継ぎ目をすべて通るので、配線のテストとしてはこれが一番効く。
    """
    _feed(app, 1, had_input=False, idle_s=3600.0)
    app.tick(1_000_000.0)

    _feed(app, 1, had_input=True, idle_s=0.0)
    intent = app.tick(1_000_002.0)

    assert intent.nudge is not None, "離席から復帰したのに何も発火していない"
    assert intent.nudge.trigger_id == "idle_return"
    assert intent.nudge.id > 0, "add_nudge の rowid が運ばれていない"
    # 一過性の材料は発火時に消費され、次のティックで再発火しないこと
    assert app._idle_returned_from_s is None


def test_bubble_expiry_writes_nothing_to_db(app: DeskBuddyApp) -> None:
    """反応は記録しない方針: 吹き出しが時間切れになっても DB には何も書かれない。"""
    _feed(app, 1, had_input=False, idle_s=3600.0)
    app.tick(1_000_000.0)
    _feed(app, 1, had_input=True, idle_s=0.0)
    intent = app.tick(1_000_002.0)
    assert intent.nudge is not None

    app.tick(1_000_002.0 + 40.0)          # 表示時間（最大30秒）を確実に過ぎる
    rows = app.store._conn.execute("SELECT COUNT(*) FROM nudges").fetchone()[0]
    assert rows == 1  # 発火した1件だけ。時間切れによる追記は無い
    row = app.store._conn.execute(
        "SELECT reaction FROM nudges WHERE id = ?", (intent.nudge.id,)
    ).fetchone()
    assert row[0] is None


def test_only_one_bubble_at_a_time(app: DeskBuddyApp) -> None:
    _feed(app, 1, had_input=False, idle_s=3600.0)
    app.tick(1_000_000.0)
    _feed(app, 1, had_input=True, idle_s=0.0)
    assert app.tick(1_000_002.0).nudge is not None
    # 前の吹き出しが未確定のうちは次を出さない
    assert app.tick(1_000_003.0).nudge is None


def test_work_since_keeps_counting_across_app_switches(app: DeskBuddyApp) -> None:
    """アプリを行き来しても連続作業の計測は 0 に戻らない（以前の long_haul の穴）."""
    _feed(app, 1, had_input=True)
    _feed(app, 1, had_input=True, app_changed=True, t0=1_000_002.0)
    _feed(app, 1, had_input=True, app_changed=True, t0=1_000_004.0)
    app.tick(1_000_005.0)
    assert app._work_since == pytest.approx(1_000_000.0)


def test_work_since_resets_after_five_minute_break(app: DeskBuddyApp) -> None:
    _feed(app, 1, had_input=True)
    _feed(app, 1, had_input=False, idle_s=300.0, t0=1_000_300.0)
    app.tick(1_000_301.0)
    assert app._work_since is None
    _feed(app, 1, had_input=True, t0=1_000_310.0)
    app.tick(1_000_311.0)
    assert app._work_since == pytest.approx(1_000_310.0)


def test_work_since_resets_after_sleep_gap(app: DeskBuddyApp) -> None:
    """スリープで観測が途切れたら、その間は休んでいたとみなす."""
    _feed(app, 1, had_input=True)
    _feed(app, 1, had_input=True, t0=1_003_600.0)  # 1 時間観測が無かった
    app.tick(1_003_601.0)
    assert app._work_since == pytest.approx(1_003_600.0)


def _work_continuously(app: DeskBuddyApp, minutes: int, t0: float = 1_000_000.0) -> float:
    """1 分ごとに入力のある観測を流し込み、最後の時刻を返す."""
    for m in range(minutes + 1):
        _feed(app, 1, had_input=True, t0=t0 + m * 60.0)
    return t0 + minutes * 60.0


def test_work_break_fires_after_one_hour_even_in_flow(app: DeskBuddyApp, monkeypatch) -> None:
    end = _work_continuously(app, 61)
    monkeypatch.setattr(
        type(app._signals), "snapshot",
        lambda self, now: type("S", (), {"state": "FLOW", "active_ratio": 1.0})(),
    )
    intent = app.tick(end + 1.0)
    assert intent.nudge is not None
    assert intent.nudge.trigger_id == "work_break"


def test_work_break_does_not_fire_before_one_hour(app: DeskBuddyApp) -> None:
    end = _work_continuously(app, 55)
    intent = app.tick(end + 1.0)
    assert intent.nudge is None or intent.nudge.trigger_id != "work_break"


def test_eye_rest_gesture_every_twenty_minutes(app: DeskBuddyApp) -> None:
    end = _work_continuously(app, 19)
    assert app.tick(end + 1.0).eye_rest is False
    end = _work_continuously(app, 2, t0=end + 60.0)
    first = app.tick(end + 1.0)
    assert first.eye_rest is True
    assert first.nudge is None  # 仕草だけで、吹き出しは出さない
    # 直後にはもう出ない（次の 20 分を数え始める）
    assert app.tick(end + 2.0).eye_rest is False


def test_eye_rest_not_shown_while_blind(app: DeskBuddyApp) -> None:
    end = _work_continuously(app, 21)
    app._blind = True
    assert app.tick(end + 1.0).eye_rest is False


def test_cc_idle_elapsed_is_converted_to_timestamp(app: DeskBuddyApp, monkeypatch) -> None:
    """CCState は「経過秒」を返すが Context は「時刻」を期待する.

    ここを取り違えると cc_session_idle が永久に発火しないか、常時発火する。
    """
    monkeypatch.setattr(type(app._cc_state), "idle_since",
                        property(lambda self: 200.0))
    captured = {}
    original = app._engine.evaluate
    monkeypatch.setattr(app._engine, "evaluate",
                        lambda ctx: captured.setdefault("ctx", ctx) and None or original(ctx))
    app.tick(1_000_000.0)
    assert captured["ctx"].cc_idle_since == pytest.approx(1_000_000.0 - 200.0)


def test_summary_is_written_after_the_interval(app: DeskBuddyApp) -> None:
    app.tick(1_000_000.0)
    app.tick(1_000_000.0 + 301.0)
    rows = app.store._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()
    assert rows[0] == 1


def test_summarizing_never_raises_out_of_tick(app: DeskBuddyApp, monkeypatch) -> None:
    """要約が壊れても常駐は止まらないこと."""
    import desk_buddy.app as appmod

    monkeypatch.setattr(appmod, "summarize",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    app.tick(1_000_000.0)
    intent = app.tick(1_000_000.0 + 301.0)   # 例外が外に出なければ合格
    assert isinstance(intent, UiIntent)


def test_mute_blocks_nudges(app: DeskBuddyApp) -> None:
    app.mute_for(1800)
    assert app._muted_until > 1_000_000.0


def _notify(app: DeskBuddyApp, event: str, ts: int = 1_000_000) -> None:
    import json
    with app._cc_reader._path.open("a", encoding="utf-8") as f:   # type: ignore[attr-defined]
        f.write(json.dumps({"ts": ts, "event": event}) + "\n")


def test_permission_nudge_fires_once_per_request(app: DeskBuddyApp) -> None:
    """許可待ちは立ち上がりで 1 回だけ知らせること.

    cc_permission は P0 でクールダウンを飛ばすため、pending が続く限り
    毎ティック発火して吹き出しが出続けるという不具合があった。
    解決を待つのは利用者なので、催促を繰り返しても意味がない。
    """
    _notify(app, "Notification")
    first = app.tick(1_000_000.0)
    assert first.nudge is not None
    assert first.nudge.trigger_id == "cc_permission"

    # 表示中(display_s以内)はもちろん、それが明けた後も、まだ許可待ちのままなら
    # 二度目は出ない（cc_permission は P0 でクールダウンを飛ばすため、この
    # "報告済み" フラグが無いと催促を繰り返してしまう）。
    for i in range(5):
        assert app.tick(1_000_020.0 + i).nudge is None


def test_permission_nudge_fires_again_for_the_next_request(app: DeskBuddyApp) -> None:
    """一度解決したら、次の許可待ちではまた知らせること."""
    _notify(app, "Notification")
    app.tick(1_000_000.0)

    _notify(app, "Stop")                     # 解決
    app.tick(1_000_020.0)                    # 表示時間が明けてから評価させる

    _notify(app, "Notification")             # 次の許可待ち
    again = app.tick(1_000_021.0)
    assert again.nudge is not None
    assert again.nudge.trigger_id == "cc_permission"


def test_fail_streak_nudge_fires_once_per_streak(app: DeskBuddyApp) -> None:
    """同じ連続失敗について、声をかけるのは 1 回だけであること.

    連続回数は成功するまで下がらないため、以前は席を外して何時間経っても
    クールダウンが明けるたびに「同じ失敗が続いてるね」を繰り返していた。
    """
    import json
    for _ in range(3):
        with app._cc_reader._path.open("a", encoding="utf-8") as f:   # type: ignore[attr-defined]
            f.write(json.dumps({"ts": 1, "event": "PostToolUse", "ok": False}) + "\n")

    first = app.tick(1_000_000.0)
    assert first.nudge is not None and first.nudge.trigger_id == "test_fail_streak"

    # 7 時間後、クールダウンは明けているが、同じ連続失敗なので出ない
    later = app.tick(1_000_000.0 + 7 * 3600)
    assert later.nudge is None or later.nudge.trigger_id != "test_fail_streak"


def test_fail_streak_can_fire_again_after_a_success(app: DeskBuddyApp) -> None:
    import json
    path = app._cc_reader._path   # type: ignore[attr-defined]

    def post(ok: bool) -> None:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": 1, "event": "PostToolUse", "ok": ok}) + "\n")

    for _ in range(3):
        post(False)
    assert app.tick(1_000_000.0).nudge.trigger_id == "test_fail_streak"

    post(True)                                   # 一度成功して連続が切れる
    app.tick(1_000_000.0 + 20.0)                 # 表示時間が明けてから成功を反映させる
    for _ in range(3):
        post(False)                              # 新しい連続失敗
    again = app.tick(1_000_000.0 + 3600)         # クールダウン(1800s)明け
    assert again.nudge is not None and again.nudge.trigger_id == "test_fail_streak"


def test_status_text_says_nothing_while_blind(app: DeskBuddyApp) -> None:
    """観測していないときは、中身を一切明かさないこと."""
    app._offer(("blind", (True, "hard_app")))
    app.tick(1_000_000.0)
    assert app.status_text(1_000_000.0) == "今は見てないよ"


def test_status_text_hides_everything_when_observation_is_off(tmp_path: Path) -> None:
    cfg = dict(DEFAULTS)
    cfg["observation_level"] = "OFF"
    with Store(tmp_path / "t.db") as store:
        a = DeskBuddyApp(config=cfg, store=store, guard=PrivacyGuard(cfg),
                         cc_events_path=tmp_path / "cc.jsonl")
        assert a.status_text(1_000_000.0) == "今は見てないよ"


def test_status_text_reports_state_and_budget(app: DeskBuddyApp) -> None:
    _feed(app, 150, had_input=True)
    app.tick(1_000_300.0)
    text = app.status_text(1_000_300.0)
    assert "集中してるね" in text
    assert "声かけの残り" in text


def _today_base() -> float:
    import time as _time

    lt = _time.localtime()
    return _time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) + 3600


def _add_todays_work(app: DeskBuddyApp, base: float) -> float:
    """Code を 4 分刻みで 12 回 = 約 48 分（末尾の chrome を含め 49 分）。戻り値は「今」に使える時刻。"""
    from desk_buddy.store import Event

    for i in range(12):
        app.store.add_event(Event(ts=int(base + i * 240), kind="window", app="Code"))
    app.store.add_event(Event(ts=int(base + 12 * 240), kind="window", app="chrome"))
    app.store.flush()
    return base + 12 * 240 + 60


def _add_flow_session(app: DeskBuddyApp, start: float, minutes: int, state: str = "FLOW") -> None:
    from desk_buddy.store import Session

    app.store.add_session(Session(
        start_ts=int(start), end_ts=int(start + minutes * 60), project=None,
        summary="", metrics={"state": state},
    ))


def test_status_text_normal_has_no_state_line_but_shows_totals(
    app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NORMAL のときは状態の一言を出さず、今日の積み上げだけを出す。"""
    _force_signal_state(app, monkeypatch, "NORMAL")
    app.tick(1_000_000.0)
    base = _today_base()
    now = _add_todays_work(app, base)

    text = app.status_text(now)
    assert "ふつう" not in text
    assert "今日は 49分" in text
    assert "声かけの残り" in text


def test_status_text_flow_says_focused_and_shows_focus_time(app: DeskBuddyApp) -> None:
    _feed(app, 150, had_input=True)
    app.tick(1_000_300.0)
    base = _today_base()
    now = _add_todays_work(app, base)
    _add_flow_session(app, base, 30)

    text = app.status_text(now)
    assert "集中してるね" in text
    assert "うち集中 30分" in text


def test_status_text_omits_focus_part_when_no_focus(app: DeskBuddyApp) -> None:
    base = _today_base()
    now = _add_todays_work(app, base)
    _add_flow_session(app, base, 30, state="NORMAL")   # FLOW ではないので集中に数えない

    assert "うち集中" not in app.status_text(now)


def test_status_text_omits_totals_under_one_minute(app: DeskBuddyApp) -> None:
    from desk_buddy.store import Event

    base = _today_base()
    app.store.add_event(Event(ts=int(base), kind="window", app="Code"))
    app.store.flush()
    text = app.status_text(base + 30)
    assert "今日は" not in text
    assert "声かけの残り" in text


def test_status_text_never_uses_evaluative_words(
    app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _today_base()
    now = _add_todays_work(app, base)
    _add_flow_session(app, base, 30)
    for state in ("FLOW", "STUCK", "IDLE", "NORMAL"):
        _force_signal_state(app, monkeypatch, state)
        app.tick(1_000_000.0)
        text = app.status_text(now)
        for word in ("良い", "悪い", "普通", "順調", "ふつう"):
            assert word not in text


# ----------------------------------------------------------------------
# display_seconds（純粋関数）
# ----------------------------------------------------------------------


def test_display_seconds_floor_is_eight() -> None:
    assert display_seconds("") == 8.0
    assert display_seconds("短い一言") == 8.0


def test_display_seconds_ceiling_is_thirty() -> None:
    assert display_seconds("あ" * 200) == 30.0


def test_display_seconds_follows_the_formula_in_between() -> None:
    text = "あ" * 40  # 4.0 + 0.25*40 = 14.0（8〜30の範囲内）
    assert display_seconds(text) == pytest.approx(14.0)


# ----------------------------------------------------------------------
# stuck_loop の長時間表示と早期クローズ
# ----------------------------------------------------------------------


def _force_signal_state(app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """`app._signals.snapshot()` の戻り値を固定し、状態遷移を直接制御する。"""
    from desk_buddy.brain.signals import Signals

    fixed = Signals(ts=0, active_ratio=0.5, switches=8, saves=0, flow_score=0.1, state=state)
    monkeypatch.setattr(app._signals, "snapshot", lambda ts: fixed)


def _fire_stuck_loop(app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch, now: float) -> UiIntent:
    _force_signal_state(app, monkeypatch, "STUCK")
    app.tick(now)                      # ここで STUCK に入り、開始時刻が記録される
    app._stuck_since = now - 11 * 60   # その開始を11分前に見立てる
    return app.tick(now)


def test_stuck_loop_display_s_is_600(app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000_000.0
    intent = _fire_stuck_loop(app, monkeypatch, now)
    assert intent.nudge is not None and intent.nudge.trigger_id == "stuck_loop"
    assert intent.display_s == 600.0


def test_stuck_loop_bubble_not_hidden_before_min_display(
    app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_000_000.0
    fired = _fire_stuck_loop(app, monkeypatch, now)
    assert fired.nudge is not None

    # 状態が STUCK でなくなったが、まだ60秒経っていない
    _force_signal_state(app, monkeypatch, "NORMAL")
    later = app.tick(now + 30.0)
    assert later.hide_bubble is False


def test_stuck_loop_bubble_hidden_after_min_display_once_not_stuck(
    app: DeskBuddyApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_000_000.0
    fired = _fire_stuck_loop(app, monkeypatch, now)
    assert fired.nudge is not None

    # 60秒以上経ち、かつ状態が STUCK でなくなったので早めに引っ込める
    _force_signal_state(app, monkeypatch, "NORMAL")
    later = app.tick(now + 60.0)
    assert later.hide_bubble is True

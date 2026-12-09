"""トリガー判定: 「いつ喋ってよいか」を1本のゲートに集約する。

Clippy的な鬱陶しさを避けるための要点は、機能を増やすことではなく
**発火の手前に必ず同じ順序のゲートを置くこと**。個々のトリガーは
「発火したい理由」を Context から判定するだけで、実際に発火してよいかは
すべてこのモジュールの共通ゲートが決める。

共通ゲート（P0 以外は上から順に全部通す。P0 は 1・2 のみ）:
    1. トリガーが enabled か
    2. 観測レベルが要求レベル以上か
    3. blind 中でないか
    4. FLOW 状態でないか（`TriggerDef.wellbeing` のトリガーは通す）
    5. 静音時間帯 / 手動ミュート中でないか
    6. 個別クールダウンが明けているか（`TriggerDef.base_cd_s` 固定）
    7. 割り込み予算が残っているか（`TriggerDef.wellbeing` のトリガーは数えない）

見送った発火（ゲート3〜7で弾かれたもの）は DB に一切書かない。利用者の方針として
「反応が無いことを無視とは捉えない」ため、反応率の記録・自動無効化の類も行わない。

LLM は呼ばない。文面はすべて定型文（str.format は使わず固定文字列）。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from desk_buddy.brain.budget import InterruptBudget
from desk_buddy.store import Nudge, Store

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    # brain.signals はまだ存在しない（他モジュールの担当）。型検査用のみ。
    from desk_buddy.brain.signals import Signals

#: 観測レベルの順序。数値が大きいほど詳しく見ている。
_LEVEL_ORDER: dict[str, int] = {"OFF": 0, "META": 1, "DEEP": 2}

#: 優先度の順序。数値が小さいほど優先度が高い。
_PRIORITY_ORDER: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}

#: 「入れ違い」と判定するための各種しきい値（秒）。
_STUCK_MIN_S = 10 * 60
_CC_IDLE_MIN_S = 3 * 60
#: 連続作業がこれを超えたら休憩を勧める。厚生労働省「情報機器作業における
#: 労働衛生管理のためのガイドライン」の「連続作業は1時間を超えない」に合わせる。
WORK_BREAK_MIN_S = 60 * 60
_IDLE_RETURN_MIN_S = 30 * 60
_TEST_FAIL_MIN_STREAK = 3


@dataclass(frozen=True)
class TriggerDef:
    """1つのトリガーの静的定義。条件判定は `Context` を見て別途行う。"""

    id: str
    priority: str  # "P0"|"P1"|"P2"
    base_cd_s: int
    template: str  # 定型文。str.format は使わない固定文字列
    min_level: str = "META"
    wellbeing: bool = False
    """体を守るための声かけ。FLOW 中でも出し、割り込み予算にも数えない。
    熱中しているときほど休憩を忘れるので、集中を理由に黙ってはいけない。
    blind・静音時間帯・ミュート・クールダウンには従う。"""


@dataclass
class Context:
    """1ティック分の観測結果のスナップショット。"""

    now: float
    signals: "Signals | None"
    blind: bool
    observation_level: str
    muted_until: float
    quiet_hours: list[tuple[str, str]]
    stuck_since: float | None
    work_since: float | None
    """連続作業の開始時刻。5 分以上の離席で None に戻る。アプリの切り替えでは戻らない。"""
    idle_returned_from_s: float | None
    cc_permission_pending: bool
    cc_idle_since: float | None
    test_fail_streak: int
    resumed_project: str | None


# ----------------------------------------------------------------------
# トリガーごとの「発火したい理由」があるかどうかの判定
# ----------------------------------------------------------------------


def _wants_cc_permission(ctx: Context) -> bool:
    return ctx.cc_permission_pending


def _wants_stuck_loop(ctx: Context) -> bool:
    return ctx.stuck_since is not None and (ctx.now - ctx.stuck_since) >= _STUCK_MIN_S


def _wants_test_fail_streak(ctx: Context) -> bool:
    return ctx.test_fail_streak >= _TEST_FAIL_MIN_STREAK


def _wants_project_resume(ctx: Context) -> bool:
    return ctx.resumed_project is not None


def _wants_cc_session_idle(ctx: Context) -> bool:
    return ctx.cc_idle_since is not None and (ctx.now - ctx.cc_idle_since) >= _CC_IDLE_MIN_S


def _wants_work_break(ctx: Context) -> bool:
    return ctx.work_since is not None and (ctx.now - ctx.work_since) >= WORK_BREAK_MIN_S


def _wants_idle_return(ctx: Context) -> bool:
    return (
        ctx.idle_returned_from_s is not None
        and ctx.idle_returned_from_s >= _IDLE_RETURN_MIN_S
    )


def _wants_late_night(ctx: Context) -> bool:
    # 「24:00 到来」= ローカル時刻が 0 時台に入った瞬間。
    # 「稼働中」の判定材料は Context に別途無いため、blind/FLOW ゲート
    # （このあとの共通ゲートで弾かれる）に判断を委ねる。
    return time.localtime(ctx.now).tm_hour == 0


_CONDITIONS: dict[str, Callable[[Context], bool]] = {
    "cc_permission": _wants_cc_permission,
    "stuck_loop": _wants_stuck_loop,
    "test_fail_streak": _wants_test_fail_streak,
    "project_resume": _wants_project_resume,
    "cc_session_idle": _wants_cc_session_idle,
    "work_break": _wants_work_break,
    "idle_return": _wants_idle_return,
    "late_night": _wants_late_night,
}


#: 既定のトリガー定義一覧（DESIGN.md § B 抜粋）。
DEFAULT_TRIGGERS: list[TriggerDef] = [
    TriggerDef(
        id="cc_permission",
        priority="P0",
        base_cd_s=0,
        template="Claude Code が確認待ちだよ",
    ),
    TriggerDef(
        id="stuck_loop",
        priority="P1",
        base_cd_s=2700,
        template="行き詰まってる？ 少し離れてみる手もあるよ",
    ),
    TriggerDef(
        id="test_fail_streak",
        priority="P1",
        base_cd_s=1800,
        template="同じ失敗が続いてるね、視点を変えてみる？",
    ),
    TriggerDef(
        id="project_resume",
        priority="P1",
        base_cd_s=86400,
        template="しばらく触ってなかったプロジェクトだね",
    ),
    TriggerDef(
        id="cc_session_idle",
        priority="P2",
        base_cd_s=900,
        template="Claude Code の返事、届いてるよ",
    ),
    TriggerDef(
        id="work_break",
        priority="P1",
        # 休まずに続けている間は、1 時間ごとにもう一度だけ勧める
        base_cd_s=3600,
        template="1時間以上続けてるよ。10分くらい離れよう",
        wellbeing=True,
    ),
    TriggerDef(
        id="idle_return",
        priority="P2",
        base_cd_s=3600,
        template="おかえり、続きから始めよう",
    ),
    TriggerDef(
        id="late_night",
        priority="P2",
        base_cd_s=86400,
        template="日付が変わったよ、そろそろ区切りどき？",
    ),
]


def _parse_hhmm(value: str) -> int:
    """`"HH:MM"` を 0 時からの経過分に変換する。"""
    hh, mm = value.split(":")
    return int(hh) * 60 + int(mm)


def in_quiet_hours(now: float, quiet_hours: list[tuple[str, str]]) -> bool:
    """`now`（unix time）がローカル時刻で静音時間帯に入っているかを判定する。

    開始 > 終了 の場合は日をまたぐ範囲（例: "23:00"-"02:00"）として扱う。
    """
    if not quiet_hours:
        return False
    lt = time.localtime(now)
    minutes_now = lt.tm_hour * 60 + lt.tm_min
    for start_str, end_str in quiet_hours:
        start = _parse_hhmm(start_str)
        end = _parse_hhmm(end_str)
        if start <= end:
            if start <= minutes_now < end:
                return True
        else:
            if minutes_now >= start or minutes_now < end:
                return True
    return False


class _Missing:
    """`getattr` の既定値に使う番兵。`None` と「属性が無い」を区別するため."""


_MISSING = _Missing()


@dataclass(frozen=True)
class FiredNudge:
    """発火した吹き出し。`Store.add_nudge` が返した rowid を保持する。

    `store.models.Nudge` は id を持たない（採番は DB 側の責務）ため、
    呼び出し側が発火したナッジを識別できるようにここで id を運ぶ。
    `trigger_id` / `message` / `ts` は `Nudge` にそのまま委譲するので、
    呼び出し側は Nudge と同じ感覚で属性を読める。
    """

    id: int
    nudge: Nudge

    @property
    def ts(self) -> int:
        return self.nudge.ts

    @property
    def trigger_id(self) -> str:
        return self.nudge.trigger_id

    @property
    def message(self) -> str:
        return self.nudge.message


class NudgeEngine:
    """トリガーを評価し、発火してよいものが1つあればそれだけを返す。"""

    def __init__(
        self,
        store: Store,
        budget: InterruptBudget,
        triggers: list[TriggerDef] | None = None,
    ) -> None:
        self._store = store
        self._budget = budget
        self._triggers = list(triggers) if triggers is not None else list(DEFAULT_TRIGGERS)

    def _trigger_state(self, trigger_id: str) -> dict[str, object]:
        state = self._store.get_trigger_state(trigger_id)
        if state is not None:
            return state
        return {
            "trigger_id": trigger_id,
            "enabled": True,
            "base_cd_s": 0,
            "consecutive_no_engage": 0,
            "last_fired_ts": None,
        }

    def _cooldown_ready(self, trigger: TriggerDef, state: dict[str, object], now: float) -> bool:
        last_fired_ts = state["last_fired_ts"]
        if last_fired_ts is None:
            return True
        # クールダウンはトリガーごとの基準値で固定。無反応による自動延長は行わない
        # （利用者の方針: 反応が無いことを「無視」とは捉えない）。
        return (now - float(last_fired_ts)) >= trigger.base_cd_s

    def evaluate(self, ctx: Context) -> FiredNudge | None:
        """このティックで発火すべきナッジがあれば1件だけ返す。無ければ None。"""
        fireable: list[TriggerDef] = []

        for trigger in self._triggers:
            if trigger.id not in _CONDITIONS:
                continue
            if not _CONDITIONS[trigger.id](ctx):
                continue  # そもそも発火したい理由が無い

            state = self._trigger_state(trigger.id)
            is_p0 = trigger.priority == "P0"

            # ゲート1: enabled
            if not bool(state["enabled"]):
                continue  # 無効化中はログすら残さない

            # ゲート2: 観測レベル
            if _LEVEL_ORDER.get(ctx.observation_level, 0) < _LEVEL_ORDER.get(
                trigger.min_level, 0
            ):
                continue

            if is_p0:
                fireable.append(trigger)
                continue

            # ゲート3: blind
            if ctx.blind:
                continue

            # ゲート4: FLOW
            #
            # フロー中に割り込まないことは、このエンジンで最も重要な保証。
            # `getattr(..., None)` で既定値に落とすと、Signals 側の変更で属性が
            # 読めなくなったときに「FLOW ではない」と判断してしまい、
            # フロー保護が黙って外れる。契約違反は抑止側に倒す（fail-closed）。
            if ctx.signals is not None:
                signal_state = getattr(ctx.signals, "state", _MISSING)
                if signal_state is _MISSING:
                    log.error(
                        "Signals に state 属性がありません。"
                        "フロー保護を維持するため発火を抑止します"
                    )
                    continue
                if signal_state == "FLOW" and not trigger.wellbeing:
                    continue

            # ゲート5: 静音時間帯 / 手動ミュート
            if ctx.now < ctx.muted_until or in_quiet_hours(ctx.now, ctx.quiet_hours):
                continue

            # ゲート6: 個別クールダウン
            if not self._cooldown_ready(trigger, state, ctx.now):
                continue

            # ゲート7: 割り込み予算
            if not trigger.wellbeing and not self._budget.can_fire(trigger.priority):
                continue

            fireable.append(trigger)

        if not fireable:
            return None

        # 優先度が高い順、同優先度なら基準クールダウンが長い順に1つだけ選ぶ。
        # 選ばれなかった残りは単に捨てる（見送った発火は DB に一切書かない）。
        fireable.sort(key=lambda t: (_PRIORITY_ORDER.get(t.priority, 99), -t.base_cd_s))
        chosen = fireable[0]

        if not chosen.wellbeing:
            self._budget.consume(chosen.priority)
        state = self._trigger_state(chosen.id)
        self._store.upsert_trigger_state(
            chosen.id,
            base_cd_s=chosen.base_cd_s,
            last_fired_ts=int(ctx.now),
        )

        nudge = Nudge(ts=int(ctx.now), trigger_id=chosen.id, message=chosen.template)
        nudge_id = self._store.add_nudge(nudge)
        return FiredNudge(id=nudge_id, nudge=nudge)

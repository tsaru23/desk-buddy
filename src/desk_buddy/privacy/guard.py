"""観測の可否判定.

Sensor 層が拾った生の情報は、必ず :class:`PrivacyGuard` を通してから
Store / Brain / Presence へ渡す。Sensor が Store に直接書く経路を作ってはならない。

## 二段構えの遮断

単一のブラックリストにすると「除外に引っかかったら何も記録しない」しかできず、
``login.tsx`` を編集しているだけで観測が止まって時間記録が穴だらけになる。
そこで遮断を 2 段階に分ける。

``HARD``
    パスワードマネージャ、Windows の資格情報 UI、シークレットウィンドウ。
    **イベントを生成しない。** マスコットは `blind` 状態になり、見ていないことを表示する。

``SOFT``
    認証・銀行・決済を思わせるタイトル。
    **アプリ名は残し、タイトルだけ落とす。** ブラウザで銀行を見ていた事実は
    「chrome を 10 分」として残るが、どの口座かは残らない。開発中に
    ``login.tsx`` を触っても時間記録は途切れない。

## fail-closed

判定中に例外が出たら、観測を通すのではなく `blind` に倒す。
「壊れたら記録しない」が正しい方向で、その逆は事故になる。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Final

from desk_buddy.privacy.redaction import redact, redact_path

log = logging.getLogger(__name__)

#: 正規表現を当てる前に生タイトルを切り詰める長さ。
#: 利用者が設定した正規表現による ReDoS の被害を有限にする。
_RAW_CAP: Final = 512


class ObservationLevel(str, Enum):
    """観測レベル. トレイからいつでも切り替えられる."""

    OFF = "OFF"
    """何も観測しない."""

    META = "META"
    """アプリ名・ウィンドウタイトル・パスのみ（既定）."""

    DEEP = "DEEP"
    """META に加え、画面キャプチャや UI Automation を許可する.

    注意: DEEP が増やすのは *取る項目* であって、マスキングの強度は一切変わらない。
    """

    @classmethod
    def parse(cls, value: object) -> "ObservationLevel":
        """不正な値は最も安全な OFF ではなく既定の META に倒す.

        OFF に倒すと設定ミスでアプリが黙って無機能になり、気付けない。
        META は既定値であり、かつマスキングが全面適用されるので安全側に十分ある。
        """
        try:
            return cls(str(value).strip().upper())
        except (ValueError, AttributeError):
            log.warning("observation_level の値が不正です。META を使用します")
            return cls.META


# --- 組み込みの遮断リスト -----------------------------------------------------
# 利用者の設定はこれらに *追加* するだけで、削除はできない。
# 「設定ファイルを壊したらパスワードマネージャが記録され始めた」を作らないため。

#: HARD 遮断するプロセス名（小文字・拡張子なし）
_HARD_APPS: Final[frozenset[str]] = frozenset(
    {
        # パスワードマネージャ
        "1password", "1passwordgui", "1password-gui",
        "bitwarden", "bitwarden-desktop",
        "keepass", "keepass2", "keepassxc",
        "lastpass", "dashlane", "enpass", "keeper", "roboform",
        "nordpass", "protonpass", "authy", "winauth",
        # Windows の資格情報・セキュリティ UI
        "logonui", "consent", "credentialuibroker", "lsass", "wininit",
        "securityhealthhost", "systemsettingsadminflows",
    }
)

#: HARD 遮断するタイトル（シークレット/プライベートウィンドウ）
_HARD_TITLE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bInPrivate\b",
        r"\bIncognito\b",
        r"シークレット\s*(?:ウィンドウ|モード|タブ)?",
        r"プライベート\s*(?:ブラウズ|ウィンドウ)",
        r"Private\s+Browsing",
    )
)

#: SOFT 遮断（アプリ名は残し、タイトルのみ落とす）
_SOFT_TITLE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # 認証
        r"\bsign[\s\-]?in\b", r"\bsign[\s\-]?up\b", r"\blog[\s\-]?in\b",
        r"ログイン", r"サインイン", r"新規登録",
        r"\bpassword\b", r"パスワード",
        r"two[\s\-]?factor", r"2\s*段階認証", r"多要素認証",
        r"one[\s\-]?time\s*(?:password|code)", r"ワンタイム",
        r"verification\s+code", r"認証コード", r"確認コード",
        r"\bOTP\b", r"\bMFA\b",
        # 銀行・決済
        r"net\s*bank", r"ネットバンキング", r"オンラインバンキング",
        r"振込", r"振替", r"残高照会", r"入出金明細",
        r"credit\s*card", r"クレジットカード",
        r"\bcheckout\b", r"お支払い", r"決済", r"請求先",
        # 医療・その他の機微情報
        r"カルテ", r"診療明細",
    )
)


@dataclass(frozen=True, slots=True)
class WindowObservation:
    """観測結果. Sensor 層はこれを受け取って Event を組み立てる."""

    ts: int
    blind: bool
    """True のとき、この観測は記録してはならない（マスコットは blind 表示）."""

    app: str | None = None
    title: str | None = None
    path: str | None = None

    title_suppressed: bool = False
    """SOFT 遮断でタイトルだけ落とした場合に True."""

    reason: str | None = None
    """遮断の理由. 固定の識別子のみで、利用者のデータは含まない.

    ``level_off`` / ``hard_app`` / ``hard_title`` / ``soft_title`` / ``error``
    """

    @property
    def should_store(self) -> bool:
        """Store に書いてよいか."""
        return not self.blind


class PrivacyGuard:
    """観測の可否を判定し、記録してよい形に落とす."""

    def __init__(self, config: dict | None = None) -> None:
        cfg = config or {}
        self._level = ObservationLevel.parse(cfg.get("observation_level", "META"))
        self._extra_apps = self._load_extra_apps(cfg.get("excluded_apps", []))
        self._extra_titles = self._compile_user_patterns(
            cfg.get("excluded_title_patterns", [])
        )

    # --- 設定の取り込み -------------------------------------------------

    @staticmethod
    def _load_extra_apps(values: object) -> frozenset[str]:
        if not isinstance(values, (list, tuple)):
            log.warning("excluded_apps がリストではありません。無視します")
            return frozenset()
        out = set()
        for v in values:
            if isinstance(v, str) and v.strip():
                out.add(v.strip().lower().removesuffix(".exe"))
        return frozenset(out)

    @staticmethod
    def _compile_user_patterns(values: object) -> tuple[re.Pattern[str], ...]:
        """利用者の正規表現を取り込む. 壊れたものは落として続行する.

        設定ファイルの 1 行のミスでアプリが起動しなくなるのは、
        「遮断リストを無効にしたくなる」動機を作るので避ける。
        """
        if not isinstance(values, (list, tuple)):
            log.warning("excluded_title_patterns がリストではありません。無視します")
            return ()
        out: list[re.Pattern[str]] = []
        for v in values:
            if not isinstance(v, str) or not v.strip():
                continue
            try:
                out.append(re.compile(v, re.IGNORECASE))
            except re.error:
                # 正規表現の中身はログに出さない（利用者が何を除外したいかも情報になる）
                log.warning("excluded_title_patterns に不正な正規表現があります。1 件無視しました")
        return tuple(out)

    # --- レベル ---------------------------------------------------------

    @property
    def level(self) -> ObservationLevel:
        return self._level

    def set_level(self, level: ObservationLevel | str) -> ObservationLevel:
        """観測レベルを変更し、確定した値を返す."""
        self._level = (
            level if isinstance(level, ObservationLevel) else ObservationLevel.parse(level)
        )
        log.info("観測レベルを %s に変更しました", self._level.value)
        return self._level

    @property
    def allows_capture(self) -> bool:
        """画面キャプチャ・UI Automation を行ってよいか."""
        return self._level is ObservationLevel.DEEP

    # --- 判定 -----------------------------------------------------------

    def is_hard_blocked(self, app: str | None, title: str | None) -> str | None:
        """HARD 遮断に該当すれば理由を、しなければ None を返す."""
        name = (app or "").strip().lower().removesuffix(".exe")
        if name and name in _HARD_APPS:
            return "hard_app"
        if name and name in self._extra_apps:
            return "hard_app"

        raw = (title or "")[:_RAW_CAP]
        if raw:
            for pat in _HARD_TITLE_PATTERNS:
                if pat.search(raw):
                    return "hard_title"
            for pat in self._extra_titles:
                if pat.search(raw):
                    return "hard_title"
        return None

    def is_soft_blocked(self, title: str | None) -> bool:
        """SOFT 遮断（タイトルのみ落とす）に該当するか."""
        raw = (title or "")[:_RAW_CAP]
        if not raw:
            return False
        return any(pat.search(raw) for pat in _SOFT_TITLE_PATTERNS)

    # --- 本体 -----------------------------------------------------------

    def inspect_window(
        self,
        ts: int,
        app: str | None,
        title: str | None,
        path: str | None = None,
    ) -> WindowObservation:
        """アクティブウィンドウの観測結果を、記録してよい形にして返す.

        戻り値の :attr:`WindowObservation.should_store` が False のときは、
        Store にもログにも一切書いてはならない。
        """
        try:
            if self._level is ObservationLevel.OFF:
                return WindowObservation(ts=ts, blind=True, reason="level_off")

            hard = self.is_hard_blocked(app, title)
            if hard is not None:
                # app も title も載せない。遮断した事実だけを返す
                return WindowObservation(ts=ts, blind=True, reason=hard)

            safe_app = redact(app, max_len=64) or None

            if self.is_soft_blocked(title):
                return WindowObservation(
                    ts=ts,
                    blind=False,
                    app=safe_app,
                    title=None,
                    path=None,  # パスにも口座名などが載りうるので落とす
                    title_suppressed=True,
                    reason="soft_title",
                )

            return WindowObservation(
                ts=ts,
                blind=False,
                app=safe_app,
                title=redact(title) or None,
                path=redact_path(path) or None if path else None,
            )
        except Exception:  # noqa: BLE001 — 判定が壊れたら記録しない側に倒す
            log.exception("観測の判定に失敗しました。この観測は破棄します")
            return WindowObservation(ts=ts, blind=True, reason="error")

    def describe(self) -> str:
        """トレイメニュー用の短い説明."""
        labels = {
            ObservationLevel.OFF: "観測オフ",
            ObservationLevel.META: "アプリ名とタイトルのみ",
            ObservationLevel.DEEP: "画面の内容も見る",
        }
        return labels[self._level]

"""層をまたぐ設定キーの契約テスト.

各層が独自の `DEFAULT_CONFIG` を持つのは構わないが、`desk_buddy.config.DEFAULTS`
にも存在するキーは **名前と既定値が一致していなければならない**。

これが必要な理由:
実装中に Presence 層が `fps_idle` を読む一方で Config が `animation_fps_idle` を
定義しており、利用者の fps 設定が黙って無視される状態になっていた。
待機時 4fps (実測 CPU 0.31%) のはずが常時 12fps (同 2.19%) で回り続けるという、
このマシンで最も効く設定が効かなくなる不具合だった。

型エラーにも実行時エラーにもならず、テストも通ってしまうので、
契約として明示的に検査する。
"""

from __future__ import annotations

import pytest

from desk_buddy.config import DEFAULTS

#: 層をまたいで必ず共有されるキー。どちらか一方でリネームされたら落ちる。
SHARED_KEYS = [
    "animation_fps_idle",
    "animation_fps_active",
    "battery_saver",
    "observation_level",
    "poll_interval_s",
    "nudge_budget_per_day",
]


@pytest.mark.parametrize("key", SHARED_KEYS)
def test_shared_key_exists_in_central_defaults(key: str) -> None:
    assert key in DEFAULTS, f"{key} が config.DEFAULTS にありません"


def test_presence_defaults_agree_with_central_defaults() -> None:
    """Presence 層の既定値が中央の DEFAULTS と食い違っていないこと."""
    from desk_buddy.presence.window import DEFAULT_CONFIG

    mismatched: list[str] = []
    for key, value in DEFAULT_CONFIG.items():
        if key in DEFAULTS and DEFAULTS[key] != value:
            mismatched.append(f"{key}: presence={value!r} config={DEFAULTS[key]!r}")
    assert not mismatched, "既定値が食い違っています: " + ", ".join(mismatched)


def test_presence_reads_the_canonical_fps_keys() -> None:
    """Presence が中央の名前で fps を読んでいること（旧名が残っていないこと）."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "desk_buddy" / "presence" / "window.py"
    text = src.read_text(encoding="utf-8")
    for legacy in ('"fps_idle"', '"fps_active"'):
        assert legacy not in text, f"旧いキー名 {legacy} が残っています"
    assert '"animation_fps_idle"' in text
    assert '"animation_fps_active"' in text

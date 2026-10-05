"""Presence 層 — デスクトップマスコットの見た目と対話。

- `state`: 優先度付き状態機械 (`StateMachine`)
- `sprite`: スプライトシートの読み込み・拡大 (`SpriteSet`)
- `window`: 透過・最前面ウィンドウ (`MascotWindow`)
- `bubble`: 吹き出し (`Bubble`)

この層は表示専用であり、ネットワーク通信・ファイル書き込みは一切行わない。
"""

from .bubble import Bubble
from .sprite import PillowNotAvailableError, SpriteSet
from .state import PRIORITY, StateMachine
from .window import DEFAULT_CONFIG, MascotWindow

__all__ = [
    "StateMachine",
    "PRIORITY",
    "SpriteSet",
    "PillowNotAvailableError",
    "MascotWindow",
    "DEFAULT_CONFIG",
    "Bubble",
]

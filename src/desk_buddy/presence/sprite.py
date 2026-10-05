"""スプライトシートの読み込みとフレーム管理。

セキュリティ要件:
- 読み込みパスは `Path.resolve()` した上で `is_relative_to()` により、
  指定されたアセットディレクトリ配下に収まることを必ず検証する
  (パストラバーサル対策)。`state` 名は英数字とアンダースコアのみ許可する。
- Pillow が未インストールの環境でも **import 自体は失敗しない**。実際に
  画像を読もうとした時点で `PillowNotAvailableError` を明示的に送出する。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Set

logger = logging.getLogger(__name__)

try:
    from PIL import Image, ImageTk

    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 環境依存
    Image = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]
    _PIL_AVAILABLE = False

if TYPE_CHECKING:  # pragma: no cover
    import tkinter as tk

__all__ = [
    "SpriteSet",
    "PillowNotAvailableError",
    "FRAME_SIZE",
    "SCALE",
    "SCALED_SIZE",
    "FALLBACK_STATE",
    "PIL_AVAILABLE",
]

FRAME_SIZE = 32
SCALE = 3
SCALED_SIZE = FRAME_SIZE * SCALE  # 96
FALLBACK_STATE = "idle"

PIL_AVAILABLE = _PIL_AVAILABLE


class PillowNotAvailableError(RuntimeError):
    """Pillow (PIL) がインストールされていないときに送出する例外。"""


def _require_pillow() -> None:
    if not _PIL_AVAILABLE:
        raise PillowNotAvailableError(
            "Pillow がインストールされていないため、スプライト画像を読み込めません。"
            " `pip install Pillow` または `pip install desk-buddy[gui]` を実行してください。"
        )


def _validate_state_name(state: str) -> None:
    if not state or not all(c.isalnum() or c == "_" for c in state):
        raise ValueError(f"不正な state 名です: {state!r}")


class SpriteSet:
    """`{assets_dir}/sprites/{state}.png` からフレームを読み込み、保持するクラス。

    横並びの複数フレームからなるスプライトシート(1 フレーム 32x32px)を、
    最近傍補間 (`PIL.Image.NEAREST`) で 3 倍 (96x96px) に拡大して保持する。
    """

    def __init__(self, assets_dir: "Path | str", tk_master: "tk.Misc | None" = None) -> None:
        self._assets_dir: Path = Path(assets_dir).resolve()
        self._tk_master = tk_master
        self._frames: Dict[str, List["ImageTk.PhotoImage"]] = {}
        self._warned_missing: Set[str] = set()

    # -- パス検証 -----------------------------------------------------
    def _safe_sprite_path(self, state: str) -> Path:
        """state 名からスプライト画像パスを組み立て、アセットディレクトリ
        配下に収まることを検証する。収まらない場合は `ValueError`。
        """
        _validate_state_name(state)
        candidate = (self._assets_dir / "sprites" / f"{state}.png").resolve()
        if not candidate.is_relative_to(self._assets_dir):
            raise ValueError(
                f"アセットディレクトリ外へのパスは許可されません: {candidate}"
            )
        return candidate

    # -- 読み込み -----------------------------------------------------
    def _make_dummy_frame(self) -> "ImageTk.PhotoImage":
        # idle 自体が存在しない最悪ケース用の、完全透過の 1x1 相当ダミー。
        frame = Image.new("RGBA", (SCALED_SIZE, SCALED_SIZE), (255, 0, 255, 0))
        return ImageTk.PhotoImage(frame, master=self._tk_master)

    def _load_state(self, state: str) -> List["ImageTk.PhotoImage"]:
        _require_pillow()
        path = self._safe_sprite_path(state)

        if not path.is_file():
            if state not in self._warned_missing:
                logger.warning(
                    "スプライト画像が見つかりません: %s ('%s' にフォールバックします)",
                    path,
                    FALLBACK_STATE,
                )
                self._warned_missing.add(state)
            if state == FALLBACK_STATE:
                # フォールバック先すら存在しない場合はダミーフレームを生成する。
                return [self._make_dummy_frame()]
            return self._load_state(FALLBACK_STATE)

        sheet = Image.open(path).convert("RGBA")
        width, height = sheet.size
        if height != FRAME_SIZE or width % FRAME_SIZE != 0:
            logger.warning(
                "スプライトシートのサイズが想定外です: %s (%dx%d)。"
                "32px 単位のフレームとして扱います。",
                path,
                width,
                height,
            )
        frame_count = max(1, width // FRAME_SIZE)

        frames: List["ImageTk.PhotoImage"] = []
        for i in range(frame_count):
            box = (i * FRAME_SIZE, 0, i * FRAME_SIZE + FRAME_SIZE, FRAME_SIZE)
            frame = sheet.crop(box)
            frame = frame.resize((SCALED_SIZE, SCALED_SIZE), Image.NEAREST)
            frames.append(ImageTk.PhotoImage(frame, master=self._tk_master))
        return frames

    def _ensure_loaded(self, state: str) -> List["ImageTk.PhotoImage"]:
        if state not in self._frames:
            self._frames[state] = self._load_state(state)
        return self._frames[state]

    # -- 公開 API -------------------------------------------------------
    def frame(self, state: str, index: int) -> "ImageTk.PhotoImage":
        """`state` の `index` 番目のフレームを返す(範囲外は循環)。"""
        frames = self._ensure_loaded(state)
        return frames[index % len(frames)]

    def frame_count(self, state: str) -> int:
        """`state` のフレーム総数を返す。"""
        return len(self._ensure_loaded(state))

    def inject_frames(self, state: str, frames: List["ImageTk.PhotoImage"]) -> None:
        """ディスクを介さずフレーム列を直接登録する(デモ/テスト用)。

        `tools/demo_mascot.py` がアセット無しでも動くように、その場で
        生成したダミーフレームを流し込むためのフック。通常の実行経路では
        使わない。
        """
        if not frames:
            raise ValueError("frames は 1 個以上必要です。")
        self._frames[state] = list(frames)

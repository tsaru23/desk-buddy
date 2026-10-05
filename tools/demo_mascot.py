#!/usr/bin/env python3
"""Presence 層の目視確認用デモ。

`assets/sprites/` が無くても動作するよう、その場で単色矩形のダミーフレームを
生成してマスコットを表示する。既定では 5 秒ごとに `state.py` の状態を
順番に巡回する。

使い方::

    python tools/demo_mascot.py
    python tools/demo_mascot.py --cycle-seconds 2 --auto-exit-seconds 12

`--auto-exit-seconds` を指定すると、その秒数が経過した時点で自動的に
ウィンドウを閉じてプロセスを終了する(自動確認・CI 用)。指定しなければ
右クリックで終了するまで動き続ける。

このスクリプトはネットワーク通信・ファイル書き込みを一切行わない
(ダミーフレームはすべてメモリ上で生成する)。
"""

from __future__ import annotations

import argparse
import itertools
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

# `src` レイアウトのパッケージが editable install されていない環境でも
# 動くよう、念のため src/ を sys.path に足しておく。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

try:
    from PIL import Image, ImageTk
except ImportError:
    print(
        "エラー: このデモには Pillow が必要です。"
        " `pip install Pillow` または `pip install -e .[gui]` を実行してください。",
        file=sys.stderr,
    )
    sys.exit(1)

from desk_buddy.presence.sprite import SCALED_SIZE, SpriteSet
from desk_buddy.presence.window import MascotWindow

# state.py の状態名を、見た目にわかりやすい巡回順で並べる。
STATE_ORDER: List[str] = [
    "idle",
    "walking",
    "focus",
    "thinking",
    "talking",
    "alert",
    "happy",
    "sleeping",
    "blind",
]

# 状態ごとの基調色 (state.py の意味合いに寄せた配色)。
STATE_COLORS: Dict[str, Tuple[int, int, int]] = {
    "idle": (110, 170, 140),
    "walking": (110, 150, 200),
    "focus": (90, 120, 200),
    "thinking": (220, 200, 100),
    "talking": (230, 170, 90),
    "alert": (210, 80, 80),
    "happy": (240, 210, 60),
    "sleeping": (100, 100, 140),
    "blind": (120, 120, 120),
}


def _make_dummy_frames(
    color: Tuple[int, int, int], frame_count: int, master: object
) -> List["ImageTk.PhotoImage"]:
    """単色矩形のダミーフレームをその場で生成する(ディスク I/O なし)。

    フレームごとに明度を交互に変えることで、静止画でも「動いている」ことが
    目視で分かるようにしている。
    """
    frames: List["ImageTk.PhotoImage"] = []
    for i in range(frame_count):
        factor = 1.0 if i % 2 == 0 else 0.65
        shaded = tuple(min(255, max(0, int(c * factor))) for c in color)
        image = Image.new("RGBA", (SCALED_SIZE, SCALED_SIZE), (*shaded, 255))
        frames.append(ImageTk.PhotoImage(image, master=master))
    return frames


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cycle-seconds",
        type=float,
        default=5.0,
        help="状態を切り替える間隔(秒)。既定 5 秒。",
    )
    parser.add_argument(
        "--auto-exit-seconds",
        type=float,
        default=None,
        help="指定秒数が経過したら自動終了する(未指定なら右クリックで終了するまで動作)。",
    )
    parser.add_argument("--fps-idle", type=int, default=4, help="待機系状態の fps(既定 4)。")
    parser.add_argument("--fps-active", type=int, default=12, help="動作系状態の fps(既定 12)。")
    parser.add_argument(
        "--battery-saver",
        action="store_true",
        help="バッテリー駆動中に fps を半分にする設定を有効化する。",
    )
    return parser


def main() -> None:
    args = _build_arg_parser().parse_args()

    # SpriteSet 自体はディスク読み込み用だが、このデモではフレームを
    # inject_frames() で直接差し込むため、実ファイルには一切触れない。
    assets_dir = _PROJECT_ROOT / "assets"
    sprites = SpriteSet(assets_dir)

    config = {
        "fps_idle": args.fps_idle,
        "fps_active": args.fps_active,
        "battery_saver": args.battery_saver,
        "initial_x": 300,
        "initial_y": 300,
    }
    window = MascotWindow(sprites, config)

    # MascotWindow の Tk root がここで生成済みなので、これを master にして
    # ダミーフレームを PhotoImage 化し、SpriteSet に直接注入する。
    for state in STATE_ORDER:
        color = STATE_COLORS[state]
        frame_count = 3 if state == "idle" else 2
        frames = _make_dummy_frames(color, frame_count, window.root)
        sprites.inject_frames(state, frames)

    def _on_click() -> None:
        print("[demo] 左クリックされました")

    def _on_double_click() -> None:
        print("[demo] ダブルクリックされました -> 吹き出し表示")
        window.say("こんにちは、desk-buddy です。", ttl_s=5.0)

    def _on_right_click(x: int, y: int) -> None:
        print(f"[demo] 右クリックされました ({x}, {y}) -> 終了します")
        window.stop()

    window.on_click(_on_click)
    window.on_double_click(_on_double_click)
    window.on_right_click(_on_right_click)

    state_cycle = itertools.cycle(STATE_ORDER)

    def _advance_state() -> None:
        state = next(state_cycle)
        print(f"[demo] state -> {state}")
        window.set_state(state)
        if state == "talking":
            window.say("いま talking 状態です。", ttl_s=min(3.0, args.cycle_seconds))
        window.root.after(max(1, int(args.cycle_seconds * 1000)), _advance_state)

    window.root.after(0, _advance_state)

    if args.auto_exit_seconds is not None:
        window.root.after(max(1, int(args.auto_exit_seconds * 1000)), window.stop)
        print(f"[demo] {args.auto_exit_seconds:.1f} 秒後に自動終了します。")
    else:
        print("[demo] 右クリックで終了します。")

    start = time.monotonic()
    window.run()
    elapsed = time.monotonic() - start
    print(f"[demo] 終了しました。経過時間: {elapsed:.1f} 秒")


if __name__ == "__main__":
    main()

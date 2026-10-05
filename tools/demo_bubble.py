#!/usr/bin/env python3
"""Bubble(吹き出し)の折り返し目視確認用デモ。

`DeskBuddyApp` 本体は一切起動せず、一時的な `tk.Tk()` ルートと `Bubble` だけを
使って、長めの日本語コメントを 3 種類、順番に吹き出しで表示する。実際の
`tkinter.font` による文字幅で折り返しが自然な位置になっているかを目視で
確認するためのスクリプト。

使い方::

    python tools/demo_bubble.py

各コメントを 5 秒ずつ表示したあと、自動的にウィンドウを閉じて終了する
(目視確認・CI 用)。ネットワーク通信・ファイル書き込みは一切行わない。
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from typing import List, Tuple

# `src` レイアウトのパッケージが editable install されていない環境でも
# 動くよう、念のため src/ を sys.path に足しておく。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from desk_buddy.presence.bubble import Bubble

# 目視確認用の長めの日本語コメント例(禁則・句読点の折り返しを確認する狙い)。
COMMENTS: List[str] = [
    "コメントの表示時間が、文章量に対して短いので、少し延長しておいてください。"
    "また、改行も適切にしておいてください。",
    "おはようございます、今日もよろしくお願いします。天気が良いので、"
    "少し散歩でもしてから作業を始めるのはいかがでしょうか。",
    "このタスクの見積もりですが、思ったより複雑だったので、"
    "明日の午前中までお時間をいただけますでしょうか。ご確認よろしくお願いいたします。",
]

_DISPLAY_SECONDS = 5.0
# デモ用のダミーのマスコット位置(画面中央あたりに固定した矩形)。
_ANCHOR_RECT: Tuple[int, int, int, int] = (600, 400, 64, 64)


def main() -> None:
    root = tk.Tk()
    root.withdraw()  # ルート自体は表示しない。吹き出し(Toplevel)だけを見せる。

    def _anchor_provider() -> Tuple[int, int, int, int]:
        return _ANCHOR_RECT

    bubble = Bubble(root, _anchor_provider)

    def _show_next(index: int) -> None:
        if index >= len(COMMENTS):
            print("[demo] 全コメントの表示が終わりました。終了します。")
            bubble.hide()
            root.destroy()
            return
        comment = COMMENTS[index]
        print(f"[demo] ({index + 1}/{len(COMMENTS)}) 表示: {comment}")
        bubble.show(comment, ttl_s=_DISPLAY_SECONDS)
        root.after(int(_DISPLAY_SECONDS * 1000), _show_next, index + 1)

    root.after(0, _show_next, 0)
    root.mainloop()
    print("[demo] 終了しました。")


if __name__ == "__main__":
    main()

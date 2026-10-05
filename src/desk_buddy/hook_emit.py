"""フック用 exe（`desk-buddy-hook.exe`）の入口.

処理の本体は `tools/cc_hook_emit.py` にある。ここはそれを呼ぶだけの薄い
入口で、ロジックは二重に持たない。

**Claude Code から毎回起動されるので、重いモジュールは import しないこと。**
このモジュールが import してよいのは標準ライブラリと `cc_hook_emit` だけ
（`desk_buddy` パッケージの `__init__` は何も import しない）。
tkinter・Pillow・sqlite3 などを足すと、フックのたびに起動が遅くなる。

`cc_hook_emit` の見つけ方:
- 固めたとき: spec の hiddenimports で exe に同梱してあるので普通に import できる
- 開発時: リポジトリの `tools/` を sys.path に足してから import する
"""

from __future__ import annotations

import sys
from pathlib import Path


def _load_emit():  # noqa: ANN202 — 戻り値はモジュール
    try:
        import cc_hook_emit
    except ImportError:
        tools = Path(__file__).resolve().parents[2] / "tools"
        sys.path.insert(0, str(tools))
        import cc_hook_emit
    return cc_hook_emit


def main(argv: list[str] | None = None) -> int:
    """`cc_hook_emit.main` を呼ぶ。常に 0 を返す（フックが Claude Code を止めない）。"""
    try:
        return _load_emit().main(list(sys.argv if argv is None else argv))
    except Exception:  # noqa: BLE001 — import の失敗でも Claude Code を止めない
        return 0


if __name__ == "__main__":
    sys.exit(main())

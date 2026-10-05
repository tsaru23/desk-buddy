"""同梱ファイルの場所と、フックのコマンドの解決.

開発時（`python -m desk_buddy`）と、PyInstaller で固めた実行ファイル
（`desk-buddy.exe`）では、アセットやフック用スクリプトの置き場所が違う。
その違いをこのモジュールだけに閉じ込める。

- 開発時: リポジトリの `assets/` と `tools/cc_hook_emit.py`
- 固めたとき: `sys._MEIPASS` 配下の `assets/`（onedir では `_internal`）と、
  インストール先に並んでいる `desk-buddy-hook.exe`

標準ライブラリだけで動く。フック用 exe からも import される可能性があるので、
重いモジュールは import しないこと。
"""

from __future__ import annotations

import sys
from pathlib import Path

__all__ = ["assets_dir", "hook_command", "install_dir", "is_frozen", "repo_root"]

#: フック用 exe のファイル名（インストーラー・ドキュメントと共有している名前）
HOOK_EXE_NAME = "desk-buddy-hook.exe"


def is_frozen() -> bool:
    """PyInstaller などで固めた実行ファイルとして動いているか."""
    return bool(getattr(sys, "frozen", False))


def repo_root() -> Path:
    """開発時のリポジトリのルート（`src/desk_buddy/resources.py` の 2 つ上）."""
    return Path(__file__).resolve().parents[2]


def install_dir() -> Path:
    """固めたときのインストール先（`desk-buddy.exe` があるフォルダ）."""
    return Path(sys.executable).resolve().parent


def assets_dir() -> Path:
    """スプライトなどのアセットのフォルダを返す."""
    if is_frozen():
        # onedir では `_MEIPASS` が `<インストール先>\_internal` を指す。
        # 無い環境（別の固め方）では実行ファイルの隣を見る。
        base = getattr(sys, "_MEIPASS", None)
        return (Path(base) if base else install_dir()) / "assets"
    return repo_root() / "assets"


def hook_command(event: str) -> str:
    """Claude Code の hooks に登録するコマンド行を返す.

    開発時は `"<python>" "<repo>\\tools\\cc_hook_emit.py" <event>`、
    固めたときは `"<インストール先>\\desk-buddy-hook.exe" <event>`。
    """
    if is_frozen():
        return f'"{install_dir() / HOOK_EXE_NAME}" {event}'
    script = repo_root() / "tools" / "cc_hook_emit.py"
    return f'"{sys.executable}" "{script}" {event}'

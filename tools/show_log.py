"""直近の作業ログを見るための小さなビューア.

`show-log.bat` から呼ばれる。バッチファイルに Python を1行で埋め込むと
`%` のエスケープと文字コードで壊れるので、スクリプトとして分けている。
"""

from __future__ import annotations

import sys
import time

from desk_buddy.config import Config
from desk_buddy.store import Store


def main(limit: int = 30) -> int:
    db = Config.db_path()
    if not db.exists():
        print("まだログがありません。start-logger.bat か start-mascot.bat を動かしてください。")
        return 0

    store = Store(db)
    try:
        rows = store.recent_events(0)[-limit:]
        print(f"--- 直近 {len(rows)} 件  ({db}) ---")
        for e in rows:
            stamp = time.strftime("%H:%M:%S", time.localtime(e.ts))
            label = e.title or e.path or "-"
            print(f"{stamp}  {e.kind:7} {(e.app or '-'):16} {label[:60]}")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    sys.exit(main(n))

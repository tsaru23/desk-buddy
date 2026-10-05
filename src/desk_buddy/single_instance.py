"""多重起動の防止.

自動起動でロガーが常駐している状態でマスコットを起動すると、
**2 つのプロセスがそれぞれ SensorHub を回して同じ SQLite に書き込む**。
イベントが二重に記録され、割り込み予算も別々に数えられてしまう。

名前付きミューテックス（`CreateMutexW`）で防ぐ。ファイルロックと違い、
プロセスが異常終了しても OS が確実に解放するので、ロックファイルが
残って次回起動できなくなる事故が起きない。
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from types import TracebackType

log = logging.getLogger(__name__)

_ERROR_ALREADY_EXISTS = 183

#: ログオンセッション内で一意な名前。`Local\` 接頭辞でセッションごとに分離する。
MUTEX_NAME = r"Local\desk-buddy-single-instance"


class AlreadyRunningError(RuntimeError):
    """既に別のインスタンスが動いている."""


class SingleInstance:
    """多重起動を防ぐコンテキストマネージャ.

    >>> with SingleInstance():
    ...     ...  # ここは 1 プロセスしか通らない
    """

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self._name = name
        self._handle: int | None = None

    def acquire(self) -> None:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE

        handle = kernel32.CreateMutexW(None, True, self._name)
        last_error = kernel32.GetLastError()

        if not handle:
            # ミューテックスを作れないなら、止めるより起動を優先する。
            # 二重起動の害より、起動できない害のほうが大きい。
            log.warning("多重起動チェックを初期化できませんでした。チェックなしで続行します")
            return

        if last_error == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            raise AlreadyRunningError(
                "desk-buddy は既に起動しています。"
                "stop.bat で止めてから起動し直してください"
            )

        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        kernel32 = ctypes.windll.kernel32
        try:
            kernel32.ReleaseMutex(self._handle)
        finally:
            kernel32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> "SingleInstance":
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()

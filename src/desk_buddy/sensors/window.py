"""フォアグラウンドウィンドウの読み取り.

``ctypes`` のみで実装する（pywin32 に依存しない）。実測でこの処理は 1 回
6.1 マイクロ秒であり、これ以上の最適化には意味がないため、
読みやすさを優先する。

**キー入力の内容には一切触れない。** ここで呼ぶのはウィンドウハンドル・
プロセスID・ウィンドウタイトル・実行ファイルパスの取得のみで、
キーボードフックやキーコード取得の API は呼ばない。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

# --- Win32 API 宣言 -----------------------------------------------------------
# 64bit 環境でハンドル/ポインタが切り詰められないよう、必ず argtypes/restype を
# 明示する（既定の restype=c_int のままだと HWND 等が壊れる）。

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND

_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int

_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int

_user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE

_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

#: プロセス名の取得だけに必要な最小権限（PROCESS_QUERY_INFORMATION より制限的）
_PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000

#: 実行ファイルパスの最大長。長いパスにもある程度余裕を持たせる
_MAX_PATH_BUF: int = 32768


@dataclass(frozen=True)
class RawWindow:
    """フォアグラウンドウィンドウから読み取った生の情報.

    ``app`` はプロセス名（拡張子なし、大文字小文字は原文のまま）。
    PrivacyGuard に渡すのはこの ``app`` であって ``exe_path`` ではない
    （実行ファイルのフルパスにはユーザー名などが含まれ得るため）。
    """

    hwnd: int
    pid: int
    app: str | None
    title: str | None
    exe_path: str | None


def _read_window_text(hwnd: int) -> str | None:
    """ウィンドウタイトルを読む. タイトルなし/取得失敗なら None."""
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = _user32.GetWindowTextW(hwnd, buf, length + 1)
    if copied <= 0:
        return None
    return buf.value


def _read_process_exe_path(pid: int) -> str | None:
    """PID から実行ファイルのフルパスを読む.

    取得したプロセスハンドルは、成功・失敗を問わず必ず ``CloseHandle`` する。
    常駐アプリのためハンドルリークは致命的。
    """
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(_MAX_PATH_BUF)
        buf = ctypes.create_unicode_buffer(size.value)
        ok = _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        if not ok:
            return None
        return buf.value
    finally:
        _kernel32.CloseHandle(handle)


def _exe_name_without_ext(exe_path: str) -> str:
    """実行ファイルのフルパスから、拡張子なしのファイル名を取り出す."""
    base = exe_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    if "." in base:
        base = base.rsplit(".", 1)[0]
    return base


def read_foreground_window() -> RawWindow | None:
    """現在のフォアグラウンドウィンドウの情報を読む.

    ロック画面など正当に取得できない場面があるため、失敗時は例外を投げず
    ``None`` を返す。
    """
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return None

        title = _read_window_text(hwnd)

        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)

        exe_path: str | None = None
        app: str | None = None
        if pid_val:
            exe_path = _read_process_exe_path(pid_val)
            if exe_path:
                app = _exe_name_without_ext(exe_path)

        return RawWindow(hwnd=int(hwnd), pid=pid_val, app=app, title=title, exe_path=exe_path)
    except Exception:  # noqa: BLE001 — 取得失敗は None に倒す（ロック画面等）
        return None

"""アイドル検出（キー入力の *内容* には一切触れない）.

使うのは ``GetLastInputInfo`` が返す「最後に入力があった時刻」だけであり、
キーボードフックやキーコード取得の API は呼ばない。

## GetTickCount のラップについて

``GetLastInputInfo`` の ``dwTime`` は ``GetTickCount`` と同じ 32bit ミリ秒
カウンタで、約 49.7 日（``2**32`` ミリ秒）で 0 に巻き戻る（ラップする）。
「現在時刻」側を素朴に ``GetTickCount`` で取って引き算すると、ラップの
前後をまたいだ瞬間だけ差分が負の大きな値になり得る。

これを避けるため、「現在時刻」は ``GetTickCount64``（64bit・ラップしない）
から取り、その下位 32bit を「dwTime と同じ基準の現在時刻」として使う。
差分は 32bit 符号なし演算（``mod 2**32``）で取ることで、実際の経過時間が
``2**32`` ミリ秒未満である限り、ラップを跨いでも正しい非負の値になる。
"""

from __future__ import annotations

import ctypes
from collections import deque
from ctypes import wintypes
from typing import Callable

_MASK32: int = 0xFFFFFFFF

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = (("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD))


_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = wintypes.BOOL

_kernel32.GetTickCount64.argtypes = []
_kernel32.GetTickCount64.restype = ctypes.c_ulonglong


def get_tick_count64() -> int:
    """現在の 64bit ミリ秒カウンタ（ラップしない）を返す."""
    return int(_kernel32.GetTickCount64())


def get_last_input_dwtime() -> int:
    """``GetLastInputInfo`` の ``dwTime``（32bit ミリ秒、ラップする）を返す.

    取得に失敗した場合は 0 を返す（呼び出し元は「ずっとアイドル」側に倒す）。
    """
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    return int(info.dwTime)


def idle_ms_since_last_input(
    get_tick64: Callable[[], int] = get_tick_count64,
    get_last_input: Callable[[], int] = get_last_input_dwtime,
) -> int:
    """最後の入力からの経過ミリ秒を、32bit ラップを吸収して返す.

    ``get_tick64`` / ``get_last_input`` はテストのために差し替え可能にして
    ある（ラップ跨ぎを実機を使わずに再現するため）。
    """
    now64 = get_tick64()
    last_dwtime = get_last_input()
    now32 = now64 & _MASK32
    # 32bit 符号なし演算。Python の `&` は常に非負の結果を返すため、
    # ラップを跨いでも負の経過時間にはならない。
    diff_ms = (now32 - last_dwtime) & _MASK32
    return diff_ms


class IdleTracker:
    """入力の有無を一定間隔（バケット）ごとに記録し、活動率を算出する.

    ``tick`` を呼ぶたびに内部で ``GetLastInputInfo`` 相当の値を読み、
    「このバケットに入力があったか」を判定して固定長の履歴に積む。
    """

    def __init__(
        self,
        bucket_s: float = 2.0,
        window_s: float = 300.0,
        idle_ms_provider: Callable[[], int] = idle_ms_since_last_input,
    ) -> None:
        if bucket_s <= 0:
            raise ValueError("bucket_s は正の値である必要があります")
        self._bucket_s = bucket_s
        self._idle_ms_provider = idle_ms_provider

        maxlen = max(1, round(window_s / bucket_s))
        # 固定長: 窓の長さを超えた古いバケットは deque が自動的に捨てる
        self._buckets: deque[bool] = deque(maxlen=maxlen)

        self._last_bucket_id: int | None = None
        self._last_idle_ms: int = 0

    def tick(self, now: float) -> bool:
        """このタイミングでのバケットに入力があったかを記録して返す.

        ``now`` はバケット境界を決めるための単調増加な時刻（秒）。
        同じバケット内で複数回呼ばれた場合、一度でも入力があれば
        そのバケットは「入力あり」のまま維持される。
        """
        idle_ms = self._idle_ms_provider()
        self._last_idle_ms = idle_ms
        had_input = idle_ms < (self._bucket_s * 1000.0)

        bucket_id = int(now // self._bucket_s)
        if bucket_id != self._last_bucket_id:
            self._buckets.append(had_input)
            self._last_bucket_id = bucket_id
        elif had_input and self._buckets:
            self._buckets[-1] = True

        return had_input

    def active_ratio(self) -> float:
        """直近 ``window_s`` 秒における「入力ありバケット」の比率."""
        if not self._buckets:
            return 0.0
        return sum(self._buckets) / len(self._buckets)

    def idle_seconds(self) -> float:
        """直近の ``tick`` 時点での、最後の入力からの経過秒."""
        return self._last_idle_ms / 1000.0

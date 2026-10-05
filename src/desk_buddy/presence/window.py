"""透過・最前面のマスコットウィンドウ (tkinter)。

セキュリティ要件:
- この層はスプライト画像の表示と、あらかじめ用意されたプレーンテキストの
  吹き出し表示のみを行う。ネットワーク通信・ファイル書き込みは一切しない。

パフォーマンス要件 (実測値に基づく):
- 待機系状態 (`idle`/`focus`/`sleeping`/`blind`) は 4fps、
  動作系状態 (`walking`/`talking`/`thinking`/`alert`/`happy`) は 12fps。
- フレームが変化しないときは `PhotoImage` の差し替えを行わない。
- `after()` ベースのループのみを使う。`while True` + `update()` は使わない。
"""

from __future__ import annotations

import sys
import tkinter as tk
from typing import Callable, Dict, Optional, Tuple

from .bubble import Bubble
from .sprite import SCALED_SIZE, SpriteSet

__all__ = ["MascotWindow", "DEFAULT_CONFIG"]

# 待機系 (4fps 群) / 動作系 (12fps 群)。state.py の状態名と対応する。
IDLE_LIKE_STATES = frozenset({"idle", "focus", "sleeping", "blind"})
ACTIVE_STATES = frozenset({"walking", "talking", "thinking", "alert", "happy"})

DEFAULT_CONFIG: Dict[str, object] = {
    # キー名は desk_buddy.config.DEFAULTS と一致させること。
    # ここがずれると利用者の設定が黙って無視され、待機時 4fps (CPU 0.31%) のはずが
    # 常時 12fps (CPU 2.19%) で回り続ける — この機体で一番効く設定なので致命的。
    "animation_fps_idle": 4,
    "animation_fps_active": 12,
    "battery_saver": True,
    "transparent_key": "#FF00FF",
    "mascot_position": "bottom_right",  # bottom_right/bottom_left/top_right/top_left/remember
    "mascot_saved_x": -1,  # -1 は「未保存」を表すセンチネル値
    "mascot_saved_y": -1,
    "edge_margin": 0,
    "hidden_poll_ms": 1000,
    "click_delay_ms": 200,
    "drag_threshold_px": 4,
}

# 右クリックメニューの「表示位置」に並べる項目 (プリセット名 -> 表示ラベル)。
# 並び順はメニューの表示順そのもの。
_POSITION_LABELS: Dict[str, str] = {
    "bottom_right": "右下",
    "bottom_left": "左下",
    "top_right": "右上",
    "top_left": "左上",
    "remember": "置いた場所を覚える",
}

ClickCallback = Callable[[], None]
RightClickCallback = Callable[[int, int], None]
SettingChangedCallback = Callable[[str, object], None]


# -- Win32 ヘルパー (バッテリー状態 / 被覆判定) ---------------------------------
_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:  # pragma: no cover - Windows 専用
    import ctypes
    from ctypes import wintypes

    class _SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("Reserved1", ctypes.c_byte),
            ("BatteryLifeTime", ctypes.c_ulong),
            ("BatteryFullLifeTime", ctypes.c_ulong),
        ]


def _on_battery_power() -> bool:
    """バッテリー駆動中なら True。取得に失敗した場合は False (安全側)。"""
    if not _IS_WINDOWS:
        return False
    try:
        status = _SYSTEM_POWER_STATUS()
        ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
        if not ok:
            return False
        # ACLineStatus: 0=バッテリー駆動 / 1=AC電源 / 255=不明
        return status.ACLineStatus == 0
    except Exception:
        return False


def _is_window_fully_covered(root: tk.Misc) -> bool:
    """自ウィンドウが他ウィンドウに完全に隠れているかどうかの簡易判定。

    `GetForegroundWindow` の矩形が自ウィンドウの矩形を完全に包含していれば
    「隠れている」とみなす。判定に失敗した場合は安全側 (False = 隠れていない
    ものとして扱い、アニメーションは継続) に倒す。
    """
    if not _IS_WINDOWS:
        return False
    try:
        user32 = ctypes.windll.user32
        fg_hwnd = user32.GetForegroundWindow()
        if not fg_hwnd:
            return False
        my_hwnd = root.winfo_id()
        if int(fg_hwnd) == int(my_hwnd):
            return False

        root.update_idletasks()
        mx1 = root.winfo_rootx()
        my1 = root.winfo_rooty()
        mx2 = mx1 + root.winfo_width()
        my2 = my1 + root.winfo_height()

        rect = wintypes.RECT()
        if not user32.GetWindowRect(fg_hwnd, ctypes.byref(rect)):
            return False
        return (
            rect.left <= mx1
            and rect.top <= my1
            and rect.right >= mx2
            and rect.bottom >= my2
        )
    except Exception:
        return False


def _get_work_area(root: tk.Misc) -> Tuple[int, int, int, int]:
    """主モニタの作業領域 `(left, top, right, bottom)` を返す。

    タスクバーなどを除いた領域を Win32 API `SystemParametersInfoW`
    (`SPI_GETWORKAREA`) で取得する。取得に失敗した場合・非 Windows 環境では
    画面全体 (`winfo_screenwidth`/`winfo_screenheight`) にフォールバックする
    (安全側)。
    """
    if _IS_WINDOWS:
        try:
            SPI_GETWORKAREA = 0x0030
            rect = wintypes.RECT()
            ok = ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
            )
            if ok:
                return (rect.left, rect.top, rect.right, rect.bottom)
        except Exception:
            pass
    return (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())


def compute_position(
    preset: str,
    work_area: tuple[int, int, int, int],
    win_w: int,
    win_h: int,
    margin: int = 0,
    saved: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """表示位置プリセットから配置座標を計算する純粋関数。

    `work_area` は `(left, top, right, bottom)`。tkinter/ctypes には
    一切依存しない(テストから直接呼べるようにするため)。
    未知の `preset` は `bottom_right` と同じ計算にフォールバックする(安全側)。
    """
    left, top, right, bottom = work_area

    if preset == "bottom_left":
        return (left + margin, bottom - win_h - margin)
    if preset == "top_right":
        return (right - win_w - margin, top + margin)
    if preset == "top_left":
        return (left + margin, top + margin)
    if preset == "remember":
        if saved is None:
            return (right - win_w - margin, bottom - win_h - margin)
        x, y = saved
        x = max(left, min(x, max(left, right - win_w)))
        y = max(top, min(y, max(top, bottom - win_h)))
        return (x, y)
    # "bottom_right" および未知のプリセットはここに落ちる。
    return (right - win_w - margin, bottom - win_h - margin)


def compute_snap_position(
    x: int,
    y: int,
    w: int,
    h: int,
    work_area: tuple[int, int, int, int],
    margin: int = 0,
) -> tuple[int, int]:
    """端への吸着後の座標を計算する純粋関数(作業領域基準)。

    4 辺のうち一番近い辺だけを `margin` 位置へ寄せ、他方の座標はそのまま
    保つ。結果は必ず作業領域内 (`[left, right-w] x [top, bottom-h]`) に
    クランプする。
    """
    left, top, right, bottom = work_area

    dist_left = max(0, x - left)
    dist_right = max(0, right - (x + w))
    dist_top = max(0, y - top)
    dist_bottom = max(0, bottom - (y + h))
    min_dist = min(dist_left, dist_right, dist_top, dist_bottom)

    new_x, new_y = x, y
    if min_dist == dist_left:
        new_x = left + margin
    elif min_dist == dist_right:
        new_x = right - w - margin
    elif min_dist == dist_top:
        new_y = top + margin
    else:
        new_y = bottom - h - margin

    new_x = max(left, min(new_x, max(left, right - w)))
    new_y = max(top, min(new_y, max(top, bottom - h)))
    return (new_x, new_y)


class MascotWindow:
    """透過・最前面のマスコットウィンドウ。

    Parameters
    ----------
    sprites:
        フレーム画像を提供する `SpriteSet`。
    config:
        `DEFAULT_CONFIG` を基底としてマージされる設定辞書。
    """

    def __init__(self, sprites: SpriteSet, config: Optional[Dict[str, object]] = None) -> None:
        self._sprites = sprites
        self._config: Dict[str, object] = {**DEFAULT_CONFIG, **(config or {})}

        self._state = "idle"
        self._frame_index = 0
        self._last_drawn: Optional[Tuple[str, int]] = None
        self._after_id: Optional[str] = None
        self._pending_click_id: Optional[str] = None
        self._running = False

        self._dragging = False
        self._drag_start: Optional[Tuple[int, int, int, int]] = None

        self._on_click_cb: Optional[ClickCallback] = None
        self._on_double_click_cb: Optional[ClickCallback] = None
        self._on_right_click_cb: Optional[RightClickCallback] = None
        self._on_setting_changed_cb: Optional[SettingChangedCallback] = None
        self._position_var: Optional[tk.StringVar] = None
        self._menu_commands: list[Tuple[str, Callable[[], None]]] = []

        transparent_key = str(self._config["transparent_key"])

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=transparent_key)
        try:
            self.root.attributes("-transparentcolor", transparent_key)
        except tk.TclError:
            pass  # transparentcolor 非対応環境向けフォールバック

        self._label = tk.Label(self.root, bg=transparent_key, bd=0, highlightthickness=0)
        self._label.pack()

        # スプライトがまだ描画されておらずウィンドウの実サイズが不定なため、
        # 初期配置には SCALED_SIZE (マスコットの表示サイズ) を仮の幅・高さとして使う。
        work_area = _get_work_area(self.root)
        margin = int(self._config["edge_margin"])
        position = str(self._config["mascot_position"])
        x, y = compute_position(
            position, work_area, SCALED_SIZE, SCALED_SIZE, margin, self._saved_from_config()
        )
        self.root.geometry(f"+{x}+{y}")

        self._bubble = Bubble(self.root, self._geometry_provider, transparent_key)

        self._bind_events()

    # -- 座標提供 (Bubble 用) ------------------------------------------------
    def _geometry_provider(self) -> Tuple[int, int, int, int]:
        self.root.update_idletasks()
        return (
            self.root.winfo_rootx(),
            self.root.winfo_rooty(),
            self.root.winfo_width(),
            self.root.winfo_height(),
        )

    # -- イベント登録 ---------------------------------------------------------
    def _bind_events(self) -> None:
        self._label.bind("<ButtonPress-1>", self._on_press)
        self._label.bind("<B1-Motion>", self._on_motion)
        self._label.bind("<ButtonRelease-1>", self._on_release)
        self._label.bind("<Double-Button-1>", self._on_double)
        self._label.bind("<Button-3>", self._on_right)

    def on_click(self, cb: ClickCallback) -> None:
        """左クリック(ドラッグでもダブルクリックでもない)時のコールバックを登録する。"""
        self._on_click_cb = cb

    def on_double_click(self, cb: ClickCallback) -> None:
        """ダブルクリック時のコールバックを登録する。"""
        self._on_double_click_cb = cb

    def on_right_click(self, cb: RightClickCallback) -> None:
        """右クリック時のコールバックを登録する。`cb(x_root, y_root)` の形で
        スクリーン座標を渡すので、呼び出し側でその位置にコンテキストメニューを
        出す。
        """
        self._on_right_click_cb = cb

    def on_setting_changed(self, cb: Callable[[str, object], None]) -> None:
        """設定変更時のコールバックを登録する。

        位置選択メニューでプリセットを選んだときは
        `cb("mascot_position", "<選んだ値>")` を、`mascot_position` が
        `"remember"` の状態でドラッグ操作が完了したときは
        `cb("mascot_saved_x", x)` / `cb("mascot_saved_y", y)` を呼ぶ。
        未登録なら何も呼ばない(保存しない)。
        """
        self._on_setting_changed_cb = cb

    def add_menu_command(self, label: str, callback: Callable[[], None]) -> None:
        """右クリックメニューに項目を足す。「表示位置」の上に、足した順で並ぶ。

        `callback` は引数なしで呼ばれる。メインスレッド（tkinter のイベント）から
        呼ばれるので、重い処理や例外の扱いは呼び出し側で責任を持つこと。
        """
        self._menu_commands.append((label, callback))

    def _saved_from_config(self) -> Optional[Tuple[int, int]]:
        """`mascot_saved_x`/`mascot_saved_y` のセンチネル値 (`-1`) を
        `Optional[Tuple[int, int]]` に変換する。どちらか一方でも `-1` なら
        「未保存」として `None` を返す。
        """
        sx = int(self._config["mascot_saved_x"])
        sy = int(self._config["mascot_saved_y"])
        if sx == -1 or sy == -1:
            return None
        return (sx, sy)

    # -- ドラッグ移動 / 端への吸着 -------------------------------------------
    def _on_press(self, event: "tk.Event") -> None:
        self._dragging = False
        self._drag_start = (
            event.x_root,
            event.y_root,
            self.root.winfo_x(),
            self.root.winfo_y(),
        )

    def _on_motion(self, event: "tk.Event") -> None:
        if self._drag_start is None:
            return
        start_mx, start_my, start_wx, start_wy = self._drag_start
        dx = event.x_root - start_mx
        dy = event.y_root - start_my
        threshold = int(self._config["drag_threshold_px"])
        if not self._dragging and (abs(dx) > threshold or abs(dy) > threshold):
            self._dragging = True
        if self._dragging:
            self.root.geometry(f"+{start_wx + dx}+{start_wy + dy}")

    def _on_release(self, _event: "tk.Event") -> None:
        was_dragging = self._dragging
        self._dragging = False
        self._drag_start = None
        if was_dragging:
            x, y = self._snap_to_edge()
            if self._config.get("mascot_position") == "remember":
                # 「置いた場所を覚える」中はドラッグ確定のたびに座標を保存する。
                self._config["mascot_saved_x"] = x
                self._config["mascot_saved_y"] = y
                if self._on_setting_changed_cb is not None:
                    self._on_setting_changed_cb("mascot_saved_x", x)
                    self._on_setting_changed_cb("mascot_saved_y", y)
            return

        # シングルクリックとダブルクリックを区別するため、少し待って発火する。
        if self._pending_click_id is not None:
            self.root.after_cancel(self._pending_click_id)
        delay = int(self._config["click_delay_ms"])
        self._pending_click_id = self.root.after(delay, self._fire_click)

    def _fire_click(self) -> None:
        self._pending_click_id = None
        if self._on_click_cb is not None:
            self._on_click_cb()

    def _on_double(self, _event: "tk.Event") -> None:
        if self._pending_click_id is not None:
            self.root.after_cancel(self._pending_click_id)
            self._pending_click_id = None
        if self._on_double_click_cb is not None:
            self._on_double_click_cb()

    def _on_right(self, event: "tk.Event") -> None:
        self._show_position_menu(event.x_root, event.y_root)
        if self._on_right_click_cb is not None:
            self._on_right_click_cb(event.x_root, event.y_root)

    def _snap_to_edge(self) -> Tuple[int, int]:
        """ウィンドウを一番近い作業領域の辺へ吸着させ、吸着後の座標を返す。"""
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        margin = int(self._config["edge_margin"])
        work_area = _get_work_area(self.root)

        new_x, new_y = compute_snap_position(x, y, w, h, work_area, margin)
        self.root.geometry(f"+{new_x}+{new_y}")
        return (new_x, new_y)

    # -- 表示位置メニュー -----------------------------------------------------
    def _show_position_menu(self, x_root: int, y_root: int) -> None:
        """右クリック位置に「表示位置」カスケードメニューを表示する。"""
        if self._position_var is None:
            self._position_var = tk.StringVar(self.root)
        self._position_var.set(str(self._config["mascot_position"]))

        menu = tk.Menu(self.root, tearoff=0)
        for label, callback in self._menu_commands:
            menu.add_command(label=label, command=callback)
        if self._menu_commands:
            menu.add_separator()
        position_menu = tk.Menu(menu, tearoff=0)
        for preset, label in _POSITION_LABELS.items():
            position_menu.add_radiobutton(
                label=label,
                value=preset,
                variable=self._position_var,
                command=lambda p=preset: self._on_position_selected(p),
            )
        menu.add_cascade(label="表示位置", menu=position_menu)
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    def _on_position_selected(self, preset: str) -> None:
        """メニューで位置プリセットが選ばれたときの処理。即座に移動する。"""
        self._config["mascot_position"] = preset
        if self._on_setting_changed_cb is not None:
            self._on_setting_changed_cb("mascot_position", preset)
        self._move_to_preset(preset)

    def _move_to_preset(self, preset: str) -> None:
        """指定した位置プリセットへウィンドウを即座に移動する。"""
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if w <= 1 or h <= 1:
            # まだ描画前でウィンドウの実サイズが取れない場合のフォールバック。
            w = h = SCALED_SIZE
        margin = int(self._config["edge_margin"])
        work_area = _get_work_area(self.root)
        x, y = compute_position(preset, work_area, w, h, margin, self._saved_from_config())
        self.root.geometry(f"+{x}+{y}")

    # -- 状態 / 吹き出し -------------------------------------------------------
    def set_state(self, state: str) -> None:
        """表示するアニメーション状態を切り替える。"""
        if state != self._state:
            self._state = state
            self._frame_index = 0
        self._redraw()

    def hide_bubble(self) -> None:
        """表示中の吹き出しを閉じる。表示されていなければ何もしない。

        「10 分以上手が止まっている」の吹き出しは長く出しておき、作業が
        再開したら早めに引っ込める。その「引っ込める」ための公開経路。
        呼び出し側に `_bubble` を直接触らせないために用意している。
        """
        self._bubble.hide()

    def say(self, text: str, ttl_s: float = 12.0) -> None:
        """吹き出しでテキストを表示する。`text` は常にプレーンテキストとして扱う。"""
        self._bubble.show(str(text), ttl_s)

    def say_with_reactions(
        self,
        text: str,
        ttl_s: float = 12.0,
        on_engage: Optional[Callable[[], None]] = None,
        on_dismiss: Optional[Callable[[], None]] = None,
        on_ignore: Optional[Callable[[], None]] = None,
    ) -> None:
        """反応を受け取れる吹き出しを出す。

        `say` との違いはコールバックの有無だけ。上位層が `Bubble` を直接
        触らずに engaged / dismissed / ignored を記録できるようにするための
        公開経路で、これが無いと呼び出し側が `_bubble` に手を伸ばすことになる。
        """
        self._bubble.show(
            str(text),
            ttl_s,
            on_engage=on_engage,
            on_dismiss=on_dismiss,
            on_ignore=on_ignore,
        )

    # -- 描画 -------------------------------------------------------------
    def _effective_fps(self) -> int:
        idle_fps = int(self._config["animation_fps_idle"])
        active_fps = int(self._config["animation_fps_active"])
        fps = idle_fps if self._state in IDLE_LIKE_STATES else active_fps
        if self._config.get("battery_saver") and _on_battery_power():
            fps = max(1, fps // 2)
        return max(1, fps)

    def _redraw(self, force: bool = False) -> None:
        frame_count = max(1, self._sprites.frame_count(self._state))
        idx = self._frame_index % frame_count
        key = (self._state, idx)
        if not force and key == self._last_drawn:
            return  # フレームが変化していないので再描画をスキップ
        image = self._sprites.frame(self._state, idx)
        self._label.configure(image=image)
        self._label.image = image  # type: ignore[attr-defined]  # GC 対策の参照保持
        self._last_drawn = key

    # -- メインループ (after ベース) -------------------------------------------
    def _tick(self) -> None:
        if _is_window_fully_covered(self.root):
            # 完全に隠れている間はアニメーションを止め、低頻度ポーリングのみ行う。
            poll_ms = int(self._config["hidden_poll_ms"])
            self._after_id = self.root.after(poll_ms, self._tick)
            return

        fps = self._effective_fps()
        frame_count = max(1, self._sprites.frame_count(self._state))
        self._frame_index = (self._frame_index + 1) % frame_count
        self._redraw()

        interval_ms = max(1, round(1000 / fps))
        self._after_id = self.root.after(interval_ms, self._tick)

    def run(self) -> None:
        """メインループを開始する。呼び出しはブロックする。"""
        self._running = True
        self._redraw(force=True)
        self._tick()
        self.root.mainloop()

    def stop(self) -> None:
        """メインループを停止し、ウィンドウを破棄する。"""
        self._running = False
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._pending_click_id is not None:
            try:
                self.root.after_cancel(self._pending_click_id)
            except tk.TclError:
                pass
            self._pending_click_id = None
        self._bubble.hide()
        try:
            self.root.quit()
        except tk.TclError:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

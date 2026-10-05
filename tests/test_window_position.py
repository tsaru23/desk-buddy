"""presence.window の位置計算に関するユニットテスト。

`compute_position` / `compute_snap_position` は tkinter / ctypes に一切
依存しない純粋関数なので、GUI 環境が無くても pytest 単体で実行できる。
"""

from __future__ import annotations

from desk_buddy.presence.window import compute_position, compute_snap_position

# 実機相当の作業領域 (タスクバーが下にある想定)。
WORK_AREA = (0, 0, 1536, 976)
WIN_W = 96
WIN_H = 96


# -- compute_position: 4 プリセット ---------------------------------------
def test_compute_position_bottom_right():
    assert compute_position("bottom_right", WORK_AREA, WIN_W, WIN_H, margin=0) == (1440, 880)


def test_compute_position_bottom_left():
    assert compute_position("bottom_left", WORK_AREA, WIN_W, WIN_H, margin=0) == (0, 880)


def test_compute_position_top_right():
    assert compute_position("top_right", WORK_AREA, WIN_W, WIN_H, margin=0) == (1440, 0)


def test_compute_position_top_left():
    assert compute_position("top_left", WORK_AREA, WIN_W, WIN_H, margin=0) == (0, 0)


def test_compute_position_bottom_left_with_left_taskbar():
    """タスクバーが左にある場合、work_area.left がそのまま x 座標に反映される。"""
    work_area = (48, 0, 1536, 1024)
    x, _y = compute_position("bottom_left", work_area, WIN_W, WIN_H, margin=0)
    assert x == 48


def test_compute_position_unknown_preset_falls_back_to_bottom_right():
    unknown = compute_position("nonexistent", WORK_AREA, WIN_W, WIN_H, margin=0)
    bottom_right = compute_position("bottom_right", WORK_AREA, WIN_W, WIN_H, margin=0)
    assert unknown == bottom_right


# -- compute_position: remember --------------------------------------------
def test_compute_position_remember_without_saved_matches_bottom_right():
    remembered = compute_position("remember", WORK_AREA, WIN_W, WIN_H, margin=0, saved=None)
    bottom_right = compute_position("bottom_right", WORK_AREA, WIN_W, WIN_H, margin=0)
    assert remembered == bottom_right


def test_compute_position_remember_with_saved_inside_work_area():
    saved = (500, 400)
    assert compute_position("remember", WORK_AREA, WIN_W, WIN_H, margin=0, saved=saved) == saved


def test_compute_position_remember_clamps_saved_outside_work_area():
    # 作業領域の外(右・下にはみ出す座標)を渡した場合、内側にクランプされる。
    saved = (99999, 99999)
    x, y = compute_position("remember", WORK_AREA, WIN_W, WIN_H, margin=0, saved=saved)
    left, top, right, bottom = WORK_AREA
    assert left <= x <= right - WIN_W
    assert top <= y <= bottom - WIN_H


def test_compute_position_remember_clamps_negative_saved():
    saved = (-500, -500)
    x, y = compute_position("remember", WORK_AREA, WIN_W, WIN_H, margin=0, saved=saved)
    left, top, right, bottom = WORK_AREA
    assert left <= x <= right - WIN_W
    assert top <= y <= bottom - WIN_H


# -- compute_snap_position ---------------------------------------------------
def test_compute_snap_position_snaps_to_nearest_bottom_edge():
    # 下端にごく近い位置にいるので、下端へ吸着する。
    x, y = compute_snap_position(500, 870, WIN_W, WIN_H, WORK_AREA, margin=0)
    left, top, right, bottom = WORK_AREA
    assert y == bottom - WIN_H
    assert x == 500  # 吸着した辺以外の座標は変化しない


def test_compute_snap_position_snaps_to_nearest_right_edge():
    x, y = compute_snap_position(1400, 500, WIN_W, WIN_H, WORK_AREA, margin=0)
    left, top, right, bottom = WORK_AREA
    assert x == right - WIN_W
    assert y == 500


def test_compute_snap_position_never_exceeds_work_area_bounds():
    """境界近傍・境界外のケースを含め、結果が常に work_area 内に収まること。"""
    left, top, right, bottom = WORK_AREA
    cases = [
        (0, 0),
        (right - WIN_W, bottom - WIN_H),
        (right - WIN_W - 1, bottom - WIN_H - 1),
        (-50, -50),
        (right + 500, bottom + 500),
        (left, bottom - WIN_H),
    ]
    for x, y in cases:
        new_x, new_y = compute_snap_position(x, y, WIN_W, WIN_H, WORK_AREA, margin=0)
        assert left <= new_x <= right - WIN_W
        assert top <= new_y <= bottom - WIN_H


def test_compute_snap_position_respects_margin():
    x, y = compute_snap_position(1400, 500, WIN_W, WIN_H, WORK_AREA, margin=10)
    left, top, right, bottom = WORK_AREA
    assert x == right - WIN_W - 10


def test_compute_snap_position_uses_work_area_not_full_screen():
    """タスクバー分だけ作業領域が狭い場合でも、work_area の下端で吸着すること
    (画面全体基準に戻ってタスクバーの裏に隠れるバグの再発防止)。
    """
    work_area = (0, 0, 1536, 900)  # 画面全体は 1536x976 だがタスクバー分だけ狭い
    x, y = compute_snap_position(500, 850, WIN_W, WIN_H, work_area, margin=0)
    assert y == 900 - WIN_H

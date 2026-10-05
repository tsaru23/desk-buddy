#!/usr/bin/env python3
"""
仮スプライトシート生成スクリプト

シンプルな幾何学図形（丸い体 + 目 + 足）でドット絵を生成します。
透過色はマゼンタ（#FF00FF）を使用し、colorkey 透過方式に対応します。
"""

import argparse
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:
    print("エラー: Pillow が必要です。", file=sys.stderr)
    print("pip install Pillow", file=sys.stderr)
    sys.exit(1)


# スプライト定義
SPRITES = {
    "idle": {"frames": 6, "description": "待機状態（瞬きアニメ）"},
    "walking": {"frames": 4, "description": "移動中（足の上下）"},
    "focus": {"frames": 2, "description": "集中している（目を凝らす）"},
    "thinking": {"frames": 2, "description": "考え中（頭上に点）"},
    "talking": {"frames": 2, "description": "話しかけている（口パク）"},
    "alert": {"frames": 2, "description": "警告（赤くなる）"},
    "happy": {"frames": 2, "description": "喜び（跳ねる）"},
    "sleeping": {"frames": 2, "description": "寝ている（目を閉じた線）"},
    "blind": {"frames": 2, "description": "目隠し（目の位置を手で覆う）"},
}

# 色定義
MAGENTA = (255, 0, 255)  # 透過色（colorkey）
BODY_COLOR = (91, 140, 110)  # くすんだ緑
DARK_GREEN = (61, 100, 80)  # 濃い緑
WHITE = (255, 255, 255)  # 白（目）
BLACK = (0, 0, 0)  # 黒（目の瞳孔）
RED = (200, 80, 80)  # 赤（alert 用）
YELLOW = (220, 200, 100)  # 黄（thinking の点用）


def draw_body(draw, cx, cy, color=BODY_COLOR):
    """体を描画（円形）"""
    r = 8
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color, outline=BLACK)


def draw_feet(draw, cx, cy, offset_y=0):
    """足を描画（2つの小さな円）"""
    foot_y = cy + 10 + offset_y
    draw.ellipse([cx - 5, foot_y, cx - 2, foot_y + 4], fill=BODY_COLOR, outline=BLACK)
    draw.ellipse([cx + 2, foot_y, cx + 5, foot_y + 4], fill=BODY_COLOR, outline=BLACK)


def draw_eyes(draw, cx, cy, closed=False, wide=False):
    """目を描画"""
    eye_y = cy - 4
    eye_left_x = cx - 3
    eye_right_x = cx + 3

    if closed:
        # 寝ている / 瞑り状態：横線
        draw.line([eye_left_x - 2, eye_y, eye_left_x + 2, eye_y], fill=BLACK, width=1)
        draw.line([eye_right_x - 2, eye_y, eye_right_x + 2, eye_y], fill=BLACK, width=1)
    elif wide:
        # 驚いた / 集中：大きな目
        draw.ellipse([eye_left_x - 3, eye_y - 3, eye_left_x + 3, eye_y + 3], fill=WHITE, outline=BLACK)
        draw.ellipse([eye_right_x - 3, eye_y - 3, eye_right_x + 3, eye_y + 3], fill=WHITE, outline=BLACK)
        # 瞳孔（小さい）
        draw.ellipse([eye_left_x - 1, eye_y - 1, eye_left_x + 1, eye_y + 1], fill=BLACK)
        draw.ellipse([eye_right_x - 1, eye_y - 1, eye_right_x + 1, eye_y + 1], fill=BLACK)
    else:
        # 通常：通常の目
        draw.ellipse([eye_left_x - 2, eye_y - 2, eye_left_x + 2, eye_y + 2], fill=WHITE, outline=BLACK)
        draw.ellipse([eye_right_x - 2, eye_y - 2, eye_right_x + 2, eye_y + 2], fill=WHITE, outline=BLACK)
        # 瞳孔
        draw.ellipse([eye_left_x - 1, eye_y - 1, eye_left_x + 1, eye_y + 1], fill=BLACK)
        draw.ellipse([eye_right_x - 1, eye_y - 1, eye_right_x + 1, eye_y + 1], fill=BLACK)


def draw_hand_covering_eyes(draw, cx, cy):
    """手で目を覆った表現"""
    # 手（簡易的な四角形）
    hand_y = cy - 3
    draw.rectangle([cx - 8, hand_y - 2, cx + 8, hand_y + 6], fill=BODY_COLOR, outline=BLACK)
    # 指の表現（小さな線）
    draw.line([cx - 7, hand_y - 3, cx - 7, hand_y - 1], fill=BLACK, width=1)
    draw.line([cx - 3, hand_y - 3, cx - 3, hand_y - 1], fill=BLACK, width=1)
    draw.line([cx + 1, hand_y - 3, cx + 1, hand_y - 1], fill=BLACK, width=1)
    draw.line([cx + 5, hand_y - 3, cx + 5, hand_y - 1], fill=BLACK, width=1)


def draw_mouth(draw, cx, cy, open=False):
    """口を描画"""
    mouth_y = cy + 5
    if open:
        # 開いた口（弧）
        draw.arc([cx - 3, mouth_y, cx + 3, mouth_y + 3], 0, 180, fill=BLACK, width=1)
    else:
        # 閉じた口（横線）
        draw.line([cx - 3, mouth_y, cx + 3, mouth_y], fill=BLACK, width=1)


def generate_sprite(state_name, frame_count, output_path):
    """指定された state のスプライトシートを生成"""
    frame_width = 32
    frame_height = 32
    sheet_width = frame_width * frame_count
    sheet_height = frame_height

    # 背景（マゼンタ）のシートを作成
    sheet = Image.new("RGB", (sheet_width, sheet_height), MAGENTA)
    draw = ImageDraw.Draw(sheet)

    # フレームごとの描画ロジック
    for frame_idx in range(frame_count):
        x_offset = frame_idx * frame_width
        cx = x_offset + frame_width // 2
        cy = frame_height // 2

        if state_name == "idle":
            # 瞬きアニメ（frame_idx が奇数フレームで目を閉じる）
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy)
            draw_mouth(draw, cx, cy)
            is_closed = (frame_idx % 2 == 1)
            draw_eyes(draw, cx, cy, closed=is_closed)

        elif state_name == "walking":
            # 足の上下アニメ
            foot_offset = 2 if frame_idx % 2 == 0 else -2
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy, offset_y=foot_offset)
            draw_eyes(draw, cx, cy)
            draw_mouth(draw, cx, cy)

        elif state_name == "focus":
            # 集中して目を凝らす
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy)
            draw_eyes(draw, cx, cy, wide=True)
            draw_mouth(draw, cx, cy)

        elif state_name == "thinking":
            # 頭上に点（考え中）
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy)
            draw_eyes(draw, cx, cy)
            draw_mouth(draw, cx, cy)
            # 頭上の点
            point_y = cy - 14
            draw.ellipse([cx - 1, point_y, cx + 1, point_y + 2], fill=YELLOW)

        elif state_name == "talking":
            # 口パク（口が開く/閉じる）
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy)
            draw_eyes(draw, cx, cy)
            is_open = (frame_idx % 2 == 0)
            draw_mouth(draw, cx, cy, open=is_open)

        elif state_name == "alert":
            # 赤くなる（alert の演出）
            alert_color = RED if frame_idx % 2 == 0 else BODY_COLOR
            draw_body(draw, cx, cy, color=alert_color)
            draw_feet(draw, cx, cy)
            draw_eyes(draw, cx, cy, wide=True)
            draw_mouth(draw, cx, cy)

        elif state_name == "happy":
            # 跳ねる（y 座標をずらす）
            jump_offset = -3 if frame_idx % 2 == 0 else 0
            draw_body(draw, cx, cy + jump_offset)
            draw_feet(draw, cx, cy + jump_offset)
            draw_eyes(draw, cx, cy + jump_offset)
            # 笑った口（弧を上向きに）
            mouth_y = (cy + jump_offset) + 5
            draw.arc([cx - 3, mouth_y, cx + 3, mouth_y + 3], 0, 180, fill=BLACK, width=1)

        elif state_name == "sleeping":
            # 寝ている（目を閉じた線、y オフセット）
            draw_body(draw, cx, cy + 2)
            draw_feet(draw, cx, cy + 2)
            draw_eyes(draw, cx, cy + 2, closed=True)
            # 寝ている口（小さな弧を下向きに）
            mouth_y = (cy + 2) + 5
            draw.arc([cx - 2, mouth_y - 2, cx + 2, mouth_y + 2], 180, 360, fill=BLACK, width=1)

        elif state_name == "blind":
            # 目隠し（手で目を覆った表現）
            draw_body(draw, cx, cy)
            draw_feet(draw, cx, cy)
            draw_hand_covering_eyes(draw, cx, cy)
            draw_mouth(draw, cx, cy)

    # PNG で保存
    sheet.save(output_path)


def main():
    parser = argparse.ArgumentParser(
        description="仮スプライトシート生成スクリプト"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="既存ファイルを上書きする"
    )
    parser.add_argument(
        "--output-dir",
        default="assets/sprites",
        help="出力ディレクトリ（既定: assets/sprites）"
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    generated_files = []

    for state_name, spec in SPRITES.items():
        output_path = output_dir / f"{state_name}.png"

        # 既存ファイルチェック
        if output_path.exists() and not args.force:
            print(
                f"警告: {output_path} は既に存在します。"
                f"上書きするには --force を指定してください。",
                file=sys.stderr
            )
            continue

        # スプライト生成
        generate_sprite(state_name, spec["frames"], output_path)
        generated_files.append((state_name, output_path))
        print(f"生成: {state_name:12} ({spec['frames']}フレーム) → {output_path}")

    # 生成結果の要約
    print("\n" + "=" * 60)
    print(f"生成完了: {len(generated_files)} 個の PNG")
    for state_name, output_path in generated_files:
        frame_count = SPRITES[state_name]["frames"]
        width = 32 * frame_count
        height = 32
        print(f"  {state_name:12} → {output_path.name:20} ({width}×{height}px)")
    print("=" * 60)


if __name__ == "__main__":
    main()

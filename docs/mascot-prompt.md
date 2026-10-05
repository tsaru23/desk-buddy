# マスコット用スプライトを画像生成 AI に作らせるプロンプト

desk-buddy のマスコットは、32×32 px のコマを横に並べた PNG 9 枚でできています。仕様は [CUSTOMIZE_MASCOT.md](CUSTOMIZE_MASCOT.md) にあります。このページのプロンプトは、そのまま貼って使えます。

使い方は次のとおりです。

1. 下のプロンプトの `【キャラクター】` の部分を、好きな見た目の説明に書き換えます。
2. 画像生成 AI に貼ります。1 回で 9 状態が揃わないことが多いので、状態ごとに 1 枚ずつ頼んでも構いません。
3. 出てきた画像を、ペイントソフトで 32 px 単位に整え、マゼンタ背景の PNG として保存します。
4. [CUSTOMIZE_MASCOT.md](CUSTOMIZE_MASCOT.md) のスクリプトで仕様を確かめます。

画像生成 AI は、ドット絵の格子や色数を正確には守れません。生成された絵を「下絵」にして、ドット絵を扱えるソフト（Aseprite、Pixelorama、ブラウザのドット絵エディタなど）で 32×32 に描き直すと、確実にきれいに仕上がります。

## 日本語版

```
ドット絵のスプライトシートを作ってください。ゲームではなく、デスクトップ常駐アプリの小さなマスコットに使います。

【キャラクター】
（ここを書き換える。例: 紫色の小さな猫のような生き物。丸い体、大きな三角の耳、しっぽが短い。白い目）

【仕様】
- 1 コマは 32×32 ピクセルの正方形。コマを横一列に並べた 1 枚の画像にする。
- 背景は純色のマゼンタ（#FF00FF、R255 G0 B255）で塗りつぶす。グラデーションや影は付けない。
- アンチエイリアスは使わない。輪郭はぼかさず、1 ピクセル単位でくっきりさせる。半透明も使わない。
- 使う色は 10 色以内に抑える。輪郭線は濃い 1 色で、体の外側をぐるりと囲む。
- どのコマでも、キャラクターは同じ位置・同じ大きさで、コマの中央下に立たせる。はみ出さない。
- 最終的に 3 倍に拡大して表示するので、小さくても表情が読み取れるようにする。
- 文字、枠線、背景の飾りは入れない。

【作る状態（1 状態につき 1 枚の横長画像）】
1. idle（6 コマ）: 何もしていない。ゆっくり呼吸し、途中で 1 回瞬きする。
2. walking（4 コマ）: 横向きに歩く。足を交互に出す。
3. focus（2 コマ）: 静かに集中している。落ち着いた表情で、少しだけ動く。
4. thinking（2 コマ）: 考えている。頭の上に小さな点か吹き出し。
5. talking（2 コマ）: 話している。口を開ける、閉じる。
6. alert（2 コマ）: 気づいてほしい。目を見開き、体が少し跳ねる。驚かせすぎない。
7. happy（2 コマ）: うれしい。目を細め、小さく跳ねる。
8. sleeping（2 コマ）: 寝ている。目を閉じ、体がわずかに上下する。
9. blind（2 コマ）: 両手（前足）で自分の目を覆っている。「いまは見ていない」と一目で分かること。sleeping と見間違えないよう、目を閉じるのではなく手で覆う。

サイズの目安は、idle が 192×32、walking が 128×32、それ以外が 64×32 ピクセル。
```

## English

```
Create pixel-art sprite sheets for a small desktop mascot (not a game).

[Character]
(Replace this. Example: a small purple cat-like creature with a round body, large triangular ears, a short tail, and white eyes.)

[Specification]
- Each frame is exactly 32x32 pixels. Place the frames side by side in one horizontal strip.
- Fill the background with pure magenta (#FF00FF, RGB 255,0,255). No gradients, no shadows.
- No anti-aliasing. Keep the outline hard-edged and crisp at the single-pixel level. No semi-transparent pixels.
- Use at most 10 colors. Draw a dark one-pixel outline around the whole character.
- In every frame, keep the character at the same position and scale, standing at the bottom center. Do not let it touch or cross the frame edge.
- The image will be shown at 3x with nearest-neighbor scaling, so the expression must stay readable when tiny.
- No text, no borders, no background decoration.

[States to create (one horizontal strip per state)]
1. idle (6 frames): doing nothing. Breathes slowly and blinks once.
2. walking (4 frames): walks sideways, alternating feet.
3. focus (2 frames): quietly concentrating, calm face, slight movement.
4. thinking (2 frames): thinking, with a small dot or bubble above the head.
5. talking (2 frames): speaking, mouth opens and closes.
6. alert (2 frames): wants attention, eyes wide, a small jump. Not too startling.
7. happy (2 frames): happy, eyes narrowed, a small hop.
8. sleeping (2 frames): asleep, eyes closed, body rising and falling slightly.
9. blind (2 frames): covering its own eyes with both paws, so it is instantly clear that "it is not looking right now". Cover the eyes with hands rather than closing them, so it cannot be mistaken for sleeping.

Target sizes: idle 192x32, walking 128x32, all others 64x32 pixels.
```

## 1 状態ずつ頼むとき

上のプロンプトの `【作る状態】` を、作りたい 1 つに絞ります。同じキャラクターにそろえるため、2 枚目以降は「1 枚目の画像と同じキャラクターで」と添え、1 枚目を参考画像として渡してください。

## 出来上がりの確かめかた

`tools/gen_placeholder_sprites.py` と同じ仕様（コマ 32×32、`idle` 6・`walking` 4・そのほか 2、背景はマゼンタ）になっているかを、次のスクリプトで確かめます。Pillow が要ります。

```python
from pathlib import Path
from PIL import Image

STATES = {"idle": 6, "walking": 4, "focus": 2, "thinking": 2,
          "talking": 2, "alert": 2, "happy": 2, "sleeping": 2, "blind": 2}

folder = Path("assets/sprites")  # 確かめたいフォルダに変える
for name, frames in STATES.items():
    path = folder / f"{name}.png"
    if not path.is_file():
        print(f"{name}: ファイルがありません")
        continue
    img = Image.open(path).convert("RGBA")
    w, h = img.size
    pixels = list(img.getdata())
    has_magenta = any((r, g, b) == (255, 0, 255) for r, g, b, _ in pixels)
    ok = (w, h) == (32 * frames, 32)
    print(f"{name}: {w}x{h} {'OK' if ok else 'NG 期待 %dx32' % (32 * frames)}, "
          f"マゼンタ{'あり' if has_magenta else 'なし（背景が抜けません）'}")
```

大きさが `NG` のときは、ペイントソフトで 32 px 単位に切り直してください。マゼンタが「なし」のときは、背景が別の色になっています。縁にピンクが残るときの直しかたは、[CUSTOMIZE_MASCOT.md](CUSTOMIZE_MASCOT.md) にあります。

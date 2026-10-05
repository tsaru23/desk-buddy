# マスコットを自分の絵に差し替える

desk-buddy のマスコットは、9 枚の PNG で決まります。同じ名前、同じ大きさの PNG を用意して置き換えれば、自分の絵に替えられます。プログラムの書き換えは要りません。

先に画像の仕様を確かめたい人は「仕様」から、生成 AI に作らせたい人は [mascot-prompt.md](mascot-prompt.md) から読んでください。

## 仕様

- 1 コマは 32×32 px です。これを横に並べた 1 枚の PNG にします。高さは 32 px、幅は 32 × コマ数 px です。
- 透けさせたい部分は、マゼンタ `#FF00FF`（R255 G0 B255）で塗ります。表示のときにこの色が抜けます。
- 半透明は使えません。PNG のアルファ値ではなく、この 1 色で透過を決める方式（colorkey）だからです。アンチエイリアスで輪郭をぼかすと、縁にマゼンタが混ざった色が残り、ピンクの縁取りに見えます。輪郭はぼかさず、くっきりさせてください。
- 実際の画面には 3 倍に拡大し（96×96 px）、最近傍法で表示します。ドットは崩れずに大きくなります。
- 1 コマの中で、キャラクターはマゼンタの背景に収まるように描きます。コマの外にはみ出した部分は切れます。

### 9 つの状態

ファイル名は `<状態名>.png` です。コマ数が違っても動きますが、下の数を基準にしてください。

| ファイル | コマ数 | 画像の大きさ | いつ出るか、何を描くか |
|---|---|---|---|
| `idle.png` | 6 | 192×32 | 何もないときの姿。ゆっくり呼吸する、瞬きをするなど。いちばん長く目にする絵です |
| `walking.png` | 4 | 128×32 | 待機中に、ときどき画面の上を歩くとき。足を交互に出す |
| `focus.png` | 2 | 64×32 | ユーザーが集中しているとき。邪魔をしない、静かな表情 |
| `thinking.png` | 2 | 64×32 | 考え中。頭の上に点や吹き出しなど |
| `talking.png` | 2 | 64×32 | 声をかけているとき。口の開閉 |
| `alert.png` | 2 | 64×32 | Claude Code の確認待ちなど、気づいてほしいとき。目立たせつつ、驚かせすぎない |
| `happy.png` | 2 | 64×32 | うれしいとき。小さく跳ねる、目を細める |
| `sleeping.png` | 2 | 64×32 | 寝ているとき。目を閉じ、体がわずかに上下する |
| `blind.png` | 2 | 64×32 | 今は見ていないとき。目を両手やまぶたで覆う |

`blind` だけは、絵の意味に約束があります。パスワードマネージャやシークレットウィンドウなど、見てはいけない画面の間は、この姿になります。利用者が一目で「いまは見ていない」と分かる絵にしてください。目を手で隠す、目隠しをかける、後ろを向くなどです。ほかの状態とシルエットが似すぎないようにします。`sleeping` と見分けがつかないと、約束が伝わりません。

状態が重なったときの優先順位は、`blind`、`sleeping`、`talking`、`thinking`、`alert`、`happy`、`focus`、`idle` の順です。`walking` は `idle` の中の動きとして出ます。

足りない状態のファイルがあっても、起動はします。その状態のときは `idle` の絵が代わりに出ます。ログには警告が残ります。

## 手順（ソースから動かしている場合）

1. 9 枚の PNG を用意します。
2. リポジトリの `assets/sprites/` に、同じ名前で置きます（上書きします）。元の絵を残したいときは、先にフォルダごとコピーしておいてください。
3. `python -m desk_buddy` で起動して確かめます。

仮の絵を作る `tools/gen_placeholder_sprites.py` は、同じ仕様で 9 枚を作ります。作り方の参考になります。既にあるファイルは、`--force` を付けないと上書きしません。

```powershell
python tools/gen_placeholder_sprites.py
```

## 手順（インストーラーで入れた場合）

`%LOCALAPPDATA%\Programs\desk-buddy\_internal\assets\sprites\` に、9 枚の PNG を同じ名前で置き、desk-buddy を止めてから起動し直します。

## 仕様どおりか確かめる

画像を置く前に、次のスクリプトで大きさと透過色を確認できます。Pillow が要ります（`pip install Pillow`）。

```python
from pathlib import Path
from PIL import Image

STATES = {"idle": 6, "walking": 4, "focus": 2, "thinking": 2,
          "talking": 2, "alert": 2, "happy": 2, "sleeping": 2, "blind": 2}
MAGENTA = (255, 0, 255)

folder = Path("assets/sprites")  # 確かめたいフォルダに変える
for name, frames in STATES.items():
    path = folder / f"{name}.png"
    if not path.is_file():
        print(f"{name}: ファイルがありません")
        continue
    img = Image.open(path).convert("RGBA")
    w, h = img.size
    px = list(img.getdata())
    magenta = sum(1 for r, g, b, a in px if (r, g, b) == MAGENTA)
    near = sum(1 for r, g, b, a in px
               if (r, g, b) != MAGENTA and r > 200 and b > 200 and g < 80)
    ok_size = (h == 32 and w == 32 * frames)
    print(f"{name}: {w}x{h} {'OK' if ok_size else f'NG（期待 {32 * frames}x32）'}"
          f" / マゼンタ {'あり' if magenta else 'なし'}"
          f" / 縁のにじみ {'あり' if near else 'なし'}")
```

「縁のにじみ」が「あり」のときは、アンチエイリアスで、マゼンタに近い色が混ざっています。画像生成 AI の出力に多く見られます。ドット絵として描き直すか、ペイントソフトの「鉛筆」ツール（アンチエイリアスなし）で縁を直してください。

## 見た目を確かめる

`python -m desk_buddy` で起動し、実際の大きさで見てください。見るところは 3 つです。

- 縁にピンクが残っていないか。暗い壁紙と明るい壁紙の両方で確かめます。
- 3 倍に拡大しても、`blind` が「目を隠している」と分かるか。
- クリックで `talking`、ダブルクリックで黙る、などの操作をしたときに、絵が切り替わるか。

状態を順番に見たいだけなら、`python tools/demo_mascot.py` が使えます。ただしこれは仮の四角を出す確認用で、`assets/sprites/` の絵は読みません。


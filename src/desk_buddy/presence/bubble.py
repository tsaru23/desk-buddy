"""マスコットの上に出る吹き出し (Toplevel)。

セキュリティ要件:
- 吹き出しに表示するテキストは常にプレーンテキストとして扱う。`tk.Canvas` の
  `create_text` にそのまま渡すだけで、`eval`/`exec` やフォーマット文字列に
  外部入力を混ぜることは一切しない。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
import unicodedata
from typing import Callable, List, Optional, Tuple

__all__ = ["Bubble", "wrap_japanese"]

_DEFAULT_TRANSPARENT_KEY = "#FF00FF"
_MAX_WIDTH = 240
_PADDING = 12
_CLOSE_BUTTON_SIZE = 16
_BG_COLOR = "#FFF6D8"
_BORDER_COLOR = "#7A6A3C"
_TEXT_COLOR = "#2A2411"
_FONT_FAMILY = "Meiryo UI"
_FONT_SIZE = 9
# tkinter.font が使えない(ルート未生成など)場合だけ使うフォールバック行高。
_LINE_HEIGHT_FALLBACK = 18

AnchorProvider = Callable[[], Tuple[int, int, int, int]]

# -- 日本語の折り返し(禁則処理付き) ------------------------------------------
#
# 行頭に置いてはいけない文字(句読点・閉じ括弧類・長音記号・小書き仮名)。
_LEADING_PROHIBITED = set(
    "、。，．）」』】〕〉》！？!?ー～…‥"
    "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮ"
)
# 行末に置いてはいけない文字(開き括弧類)。
_TRAILING_PROHIBITED = set("（「『【〔〈《")
# 改行位置としての優先度(高いほど優先):
#   句点類 > 読点 > 空白 > 助詞境界(次が漢字/カタカナ相当) > ひらがな→漢字/カタカナ境界。
_SENTENCE_END_CHARS = set("。！？")
_TOUTEN_CHARS = set("、")
# 「お」「ご」は単体ではひらがなだが、直後に漢字/カタカナが続く場合は
# 「お時間」「ご確認」のように 1 語の接頭辞として扱いたいので、これ自身を
# ひらがな→漢字境界の起点にはしない(直前の位置を代わりの候補にする)。
_HONORIFIC_PREFIXES = ("お", "ご")
# 文節の切れ目とみなす、ひらがなの助詞。
_PARTICLES = ("から", "まで", "より", "は", "が", "を", "に", "で", "と", "も", "へ", "や")


def _is_hiragana(ch: str) -> bool:
    return "぀" <= ch <= "ゟ"


def _is_katakana(ch: str) -> bool:
    return "゠" <= ch <= "ヿ"


def _is_kanji(ch: str) -> bool:
    return "一" <= ch <= "鿿"


def _starts_kanji_like(text: str, pos: int) -> bool:
    """`pos` から始まる文字が、改行判定上「漢字/カタカナ相当」とみなせるか。

    「お」「ご」は単体ではひらがなだが、直後が漢字/カタカナなら(例:「お時間」
    「ご確認」)、その接頭辞ごと 1 語として扱うため、ここでは漢字/カタカナ相当
    として扱う。
    """
    if pos >= len(text):
        return False
    ch = text[pos]
    if _is_kanji(ch) or _is_katakana(ch):
        return True
    if ch in _HONORIFIC_PREFIXES and pos + 1 < len(text):
        nxt = text[pos + 1]
        return _is_kanji(nxt) or _is_katakana(nxt)
    return False


def _ends_with_particle(text: str, pos: int) -> bool:
    """`pos` の直前が、文節を区切るひらがなの助詞で終わっているかどうか。

    単純な文字列一致による簡易ヒューリスティック(品詞解析は行わない)。
    """
    for particle in _PARTICLES:
        start = pos - len(particle)
        if start >= 0 and text[start:pos] == particle:
            return True
    return False


def _break_priority(text: str, pos: int) -> int:
    """`text[:pos]` と `text[pos:]` の境界で改行することの「望ましさ」を返す。

    数値が大きいほど改行位置として好ましい。0 は「良い位置が見つからない
    場合のフォールバック(文字境界での機械的な分割)」を意味する。
    """
    prev_char = text[pos - 1]

    if prev_char in _SENTENCE_END_CHARS:
        return 5
    if prev_char in _TOUTEN_CHARS:
        return 4
    if prev_char.isspace():
        return 3
    # 助詞(「まで」「を」等)の直後で、続く語が漢字/カタカナ(または「お/ご」+
    # 漢字)なら、文節の切れ目として、ひらがな→漢字境界より優先する。
    if _ends_with_particle(text, pos) and _starts_kanji_like(text, pos):
        return 2
    # 「お」「ご」自身は、直後が漢字/カタカナでも起点にしない
    # (「お時間」「ご確認」を分割しないため)。
    if (
        _is_hiragana(prev_char)
        and prev_char not in _HONORIFIC_PREFIXES
        and _starts_kanji_like(text, pos)
    ):
        return 1
    return 0


def _fix_kinsoku(text: str, start: int, break_pos: int) -> int:
    """禁則処理: 行頭・行末に置いてはいけない文字を避けるよう `break_pos` を調整する。

    行末が開き括弧なら 1 文字前倒しして次行に送り(追い出し)、次行の先頭が
    禁則文字なら現在行に追い込む。「お」「ご」+ 漢字/カタカナ(「お時間」
    「ご確認」等)も分割しない。結果として `max_width_px` を多少超えても、
    不自然な改行より読みやすさを優先する。

    `_break_priority` による優先度付けだけでは、1 文字行回避の押し込み
    (`_wrap_line` の手順 3)が「お」「ご」の直後に割り込むケースを防げない
    ため、ここでも同じ規則を最終チェックとして適用する。
    """
    n = len(text)
    if break_pos >= n:
        return break_pos

    # 無限ループを避けるための安全策(実運用では数回で収束する)。
    for _ in range(n + 1):
        moved = False

        while break_pos - 1 > start and text[break_pos - 1] in _TRAILING_PROHIBITED:
            break_pos -= 1
            moved = True

        while break_pos < n and text[break_pos] in _LEADING_PROHIBITED:
            break_pos += 1
            moved = True

        while (
            break_pos < n
            and break_pos - 1 >= start
            and text[break_pos - 1] in _HONORIFIC_PREFIXES
            and (_is_kanji(text[break_pos]) or _is_katakana(text[break_pos]))
        ):
            break_pos += 1
            moved = True

        if not moved:
            break

    return min(break_pos, n)


def _wrap_line(text: str, max_width_px: int, measure: Callable[[str], int]) -> List[str]:
    """改行を含まない 1 行分のテキストを折り返す(内部ヘルパー)。"""
    if text == "":
        return [""]

    n = len(text)
    lines: List[str] = []
    start = 0

    while start < n:
        # 1. 幅に収まる最大範囲を貪欲に求める。
        end = start
        while end < n and measure(text[start:end + 1]) <= max_width_px:
            end += 1
        if end == start:
            # 1 文字も収まらないほど狭い幅でも、無限ループを避けるため
            # 最低 1 文字は進める。
            end = start + 1

        if end >= n:
            lines.append(text[start:n])
            break

        # 2. [start, end] の範囲内で、最も優先度の高い改行位置を探す。
        #    優先度が同じ場合は、より幅を使い切れる(pos が大きい)方を選ぶ。
        best_pos = end
        best_priority = -1
        for pos in range(start + 1, end + 1):
            priority = _break_priority(text, pos)
            if priority >= best_priority:
                best_priority = priority
                best_pos = pos

        break_pos = best_pos if best_priority > 0 else end

        # 3. 1 文字だけの行を作らないよう、必要なら 1 文字分押し込む。
        if break_pos - start <= 1 and break_pos < n:
            break_pos += 1

        # 4. 禁則処理。
        break_pos = _fix_kinsoku(text, start, break_pos)
        if break_pos <= start:
            break_pos = start + 1  # 安全策(理論上到達しないはず)。

        lines.append(text[start:break_pos])
        start = break_pos

    # 末尾が 1 文字だけの行になってしまった場合は、直前の行に吸収する。
    if len(lines) >= 2 and len(lines[-1]) == 1:
        lines[-2] += lines[-1]
        lines.pop()

    return lines


def wrap_japanese(text: str, max_width_px: int, measure: Callable[[str], int]) -> List[str]:
    """日本語向けの折り返し処理(禁則処理・句読点優先の改行つき)。

    `measure` は文字列の描画幅(px)を返す呼び出し可能オブジェクト。本番では
    `tkinter.font.Font(...).measure` を渡し、テストでは偽の実装を渡せる
    (Tk なしで純粋関数としてテストできる)。

    明示的な `\\n` は必ず改行として尊重する。改行したい位置の優先順は、
    「。」「！」「？」の直後 ＞ 「、」の直後 ＞ 空白の直後 ＞
    助詞(は・が・を・に・で・と・も・へ・や・から・まで・より)の直後で次が
    漢字/カタカナ相当 ＞ ひらがな→漢字/カタカナの切り替わり ＞ 文字境界、の順。
    「お」「ご」は直後に漢字/カタカナが続く場合、「お時間」「ご確認」のように
    1 語の接頭辞として扱い、その内部では改行しない。
    """
    max_width_px = max(1, int(max_width_px))
    result: List[str] = []
    for segment in text.split("\n"):
        result.extend(_wrap_line(segment, max_width_px, measure))
    return result


def _fallback_measure(text: str) -> int:
    """`tkinter.font` が使えない場合のフォールバック幅見積もり(全角 15px・半角 8px)。"""
    width = 0
    for ch in text:
        width += 15 if unicodedata.east_asian_width(ch) in ("W", "F") else 8
    return width


def _rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, radius: float, **kwargs: object) -> int:
    points = [
        x1 + radius, y1,
        x2 - radius, y1,
        x2, y1,
        x2, y1 + radius,
        x2, y2 - radius,
        x2, y2,
        x2 - radius, y2,
        x1 + radius, y2,
        x1, y2,
        x1, y2 - radius,
        x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)  # type: ignore[arg-type]


class Bubble:
    """マスコットの上に出す、角丸風背景 + 折り返しテキストの吹き出し。

    Parameters
    ----------
    master:
        親となる tkinter ウィジェット(通常はマスコット窓の `root`)。
    anchor_provider:
        `(x, y, width, height)` のスクリーン座標を返す呼び出し可能オブジェクト。
        マスコット窓の現在位置を教えてもらい、その真上に吹き出しを出す。
    transparent_key:
        colorkey 透過に使う色。マスコット窓と同じ値を渡すこと。
    """

    def __init__(
        self,
        master: tk.Misc,
        anchor_provider: AnchorProvider,
        transparent_key: str = _DEFAULT_TRANSPARENT_KEY,
    ) -> None:
        self._master = master
        self._anchor_provider = anchor_provider
        self._transparent_key = transparent_key

        self._top: Optional[tk.Toplevel] = None
        self._canvas: Optional[tk.Canvas] = None
        self._timeout_id: Optional[str] = None
        self._resolved = False  # engaged/dismissed/ignored のいずれかが確定したか

        self._on_engage: Optional[Callable[[], None]] = None
        self._on_dismiss: Optional[Callable[[], None]] = None
        self._on_ignore: Optional[Callable[[], None]] = None

    # -- 内部ヘルパー ---------------------------------------------------
    def _measure_and_line_height(self) -> Tuple[Callable[[str], int], int]:
        """(measure, 行高) を返す。`tkinter.font` が使えなければフォールバックする。"""
        try:
            font = tkfont.Font(root=self._master, family=_FONT_FAMILY, size=_FONT_SIZE)
            return font.measure, font.metrics("linespace")
        except tk.TclError:
            # ルートがまだ無い等、tkinter.font が使えない環境向けのフォールバック。
            return _fallback_measure, _LINE_HEIGHT_FALLBACK

    def _wrap_text(self, text: str) -> Tuple[str, int, int]:
        """実測フォント幅で折り返し、吹き出しの幅・高さを求める。"""
        measure, line_height = self._measure_and_line_height()
        max_text_width = max(1, _MAX_WIDTH - _PADDING * 2)
        lines = wrap_japanese(text, max_text_width, measure)

        content_width = max((measure(l) for l in lines), default=0) + _PADDING * 2
        content_height = len(lines) * line_height + _PADDING * 2
        return "\n".join(lines), content_width, content_height

    def _finish(self, reaction: Optional[Callable[[], None]]) -> None:
        if self._resolved:
            return
        self._resolved = True
        if self._timeout_id is not None and self._top is not None:
            try:
                self._top.after_cancel(self._timeout_id)
            except tk.TclError:
                pass
            self._timeout_id = None
        if reaction is not None:
            reaction()
        self.hide()

    def _on_body_click(self, _event: object = None) -> None:
        self._finish(self._on_engage)

    def _on_close_click(self, _event: object = None) -> None:
        self._finish(self._on_dismiss)

    def _on_timeout(self) -> None:
        self._timeout_id = None
        self._finish(self._on_ignore)

    def _clamp_to_screen(self, x: int, y: int, width: int, height: int) -> Tuple[int, int]:
        screen_w = self._master.winfo_screenwidth()
        screen_h = self._master.winfo_screenheight()
        x = max(0, min(x, screen_w - width))
        y = max(0, min(y, screen_h - height))
        return x, y

    # -- 公開 API -------------------------------------------------------
    def show(
        self,
        text: str,
        ttl_s: float,
        on_engage: Optional[Callable[[], None]] = None,
        on_dismiss: Optional[Callable[[], None]] = None,
        on_ignore: Optional[Callable[[], None]] = None,
    ) -> None:
        """吹き出しを表示する。プレーンテキストとしてのみ扱う。"""
        # 表示中の吹き出しがあれば、未確定のまま黙って消す(無視扱いにはしない)。
        self.hide()
        self._resolved = False
        self._on_engage = on_engage
        self._on_dismiss = on_dismiss
        self._on_ignore = on_ignore

        wrapped, content_w, content_h = self._wrap_text(str(text))
        width = content_w
        height = content_h + _CLOSE_BUTTON_SIZE

        anchor_x, anchor_y, anchor_w, _anchor_h = self._anchor_provider()
        x = anchor_x + anchor_w // 2 - width // 2
        y = anchor_y - height - 8
        x, y = self._clamp_to_screen(x, y, width, height)

        top = tk.Toplevel(self._master)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        try:
            top.attributes("-transparentcolor", self._transparent_key)
        except tk.TclError:
            pass  # transparentcolor 非対応環境ではフォールバックして不透明表示
        top.configure(bg=self._transparent_key)
        top.geometry(f"{width}x{height}+{x}+{y}")

        canvas = tk.Canvas(
            top,
            width=width,
            height=height,
            bg=self._transparent_key,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack(fill="both", expand=True)

        _rounded_rect(
            canvas,
            1,
            1,
            width - 1,
            height - 1,
            radius=12,
            fill=_BG_COLOR,
            outline=_BORDER_COLOR,
            width=1.5,
            tags=("body",),
        )
        canvas.create_text(
            width / 2,
            (height - _CLOSE_BUTTON_SIZE) / 2 + 2,
            text=wrapped,  # プレーンテキストのみ。eval/exec/書式化には一切使わない
            fill=_TEXT_COLOR,
            font=(_FONT_FAMILY, _FONT_SIZE),
            width=width - _PADDING,
            justify="center",
            tags=("body",),
        )
        close_x = width - _CLOSE_BUTTON_SIZE
        close_y = 2
        canvas.create_text(
            close_x + _CLOSE_BUTTON_SIZE / 2,
            close_y + _CLOSE_BUTTON_SIZE / 2,
            text="×",
            fill=_BORDER_COLOR,
            font=("Meiryo UI", 10, "bold"),
            tags=("close",),
        )

        # "close" タグの当たり判定が "body" より優先されるよう、close 用の
        # バインドだけを個別に張る(canvas はクリック位置の最前面アイテムに
        # 紐づくタグのハンドラのみを呼ぶため、重なっていても二重発火しない)。
        canvas.tag_bind("body", "<Button-1>", self._on_body_click)
        canvas.tag_bind("close", "<Button-1>", self._on_close_click)

        self._top = top
        self._canvas = canvas
        self._timeout_id = top.after(max(1, int(ttl_s * 1000)), self._on_timeout)

    def hide(self) -> None:
        """吹き出しを閉じる(コールバックは呼ばない)。"""
        if self._timeout_id is not None and self._top is not None:
            try:
                self._top.after_cancel(self._timeout_id)
            except tk.TclError:
                pass
            self._timeout_id = None
        if self._top is not None:
            try:
                self._top.destroy()
            except tk.TclError:
                pass
            self._top = None
            self._canvas = None

"""presence.bubble.wrap_japanese のユニットテスト。

`tkinter.font` を一切使わない偽の `measure`(全角 15px・半角 8px)で検証するため、
GUI 環境(ディスプレイ)が無くても pytest 単体で実行できる。
"""

from __future__ import annotations

import unicodedata

from desk_buddy.presence.bubble import wrap_japanese

# 行頭・行末に置いてはいけない文字(設計仕様の禁則リストと一致させる)。
_LEADING_PROHIBITED = set(
    "、。，．）」』】〕〉》！？!?ー～…‥"
    "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮ"
)
_TRAILING_PROHIBITED = set("（「『【〔〈《")


def fake_measure(text: str) -> int:
    """テスト用の偽 measure: 全角 15px・半角 8px として幅を見積もる。"""
    width = 0
    for ch in text:
        width += 15 if unicodedata.east_asian_width(ch) in ("W", "F") else 8
    return width


# -- 句読点直後が優先的に改行位置に選ばれる --------------------------------
def test_prefers_break_after_touten_over_raw_width_fill():
    text = "おはようございます、今日もよろしくお願いします。"
    # 12 文字(180px)までは幅的に収まるが、「、」の直後(10 文字目)が
    # より優先度の高い改行位置なので、そちらが優先される。
    lines = wrap_japanese(text, 180, fake_measure)
    assert lines[0] == "おはようございます、"


def test_prefers_break_after_kuten():
    text = "少し延長しておいてください。また、改行も適切にしておいてください。"
    lines = wrap_japanese(text, 240, fake_measure)
    assert lines[0] == "少し延長しておいてください。"


# -- 禁則処理: 行頭に置いてはいけない文字 -----------------------------------
def test_kinsoku_forbids_leading_punctuation_and_small_kana():
    base = "あいうえおかきくけこ{}さしすせそ"
    for ch in ("、", "。", "ー", "っ"):
        text = base.format(ch)
        lines = wrap_japanese(text, 150, fake_measure)
        assert len(lines) >= 2, f"ch={ch!r} lines={lines!r}"
        assert not lines[1].startswith(ch), f"ch={ch!r} lines={lines!r}"
        assert lines[0].endswith(ch), f"ch={ch!r} lines={lines!r}"
        for line in lines:
            assert line[0] not in _LEADING_PROHIBITED, f"ch={ch!r} lines={lines!r}"


# -- 禁則処理: 行末に置いてはいけない文字 -----------------------------------
def test_kinsoku_forbids_trailing_opening_bracket():
    base = "あいうえおかきくけ{}こさしすせそ"
    for ch in ("「", "（"):
        text = base.format(ch)
        lines = wrap_japanese(text, 150, fake_measure)
        assert len(lines) >= 2, f"ch={ch!r} lines={lines!r}"
        assert not lines[0].endswith(ch), f"ch={ch!r} lines={lines!r}"
        assert lines[1].startswith(ch), f"ch={ch!r} lines={lines!r}"
        for line in lines:
            assert line[-1] not in _TRAILING_PROHIBITED, f"ch={ch!r} lines={lines!r}"


# -- 明示的な改行の保持 -----------------------------------------------------
def test_explicit_newline_is_preserved():
    text = "行1\n行2\n\n行4"
    lines = wrap_japanese(text, 200, fake_measure)
    assert lines == ["行1", "行2", "", "行4"]


# -- 1 文字だけの行を作らない ------------------------------------------------
def test_no_single_character_line_at_end():
    text = "あ" * 21
    lines = wrap_japanese(text, 150, fake_measure)  # 150px / 15px = 10 文字/行
    assert all(len(line) != 1 for line in lines)
    assert "".join(lines) == text


# -- 空白のない長い英数字列(URL 相当)は文字境界で切られる --------------------
def test_long_alnum_run_breaks_at_character_boundary():
    text = "abcdefghijklmnopqrstuvwxyzABCDEFG"  # 33 文字、区切りなし
    lines = wrap_japanese(text, 80, fake_measure)  # 80px / 8px = 10 文字/行
    assert "".join(lines) == text
    assert all(len(line) <= 10 for line in lines)
    assert len(lines) == 4  # 10 + 10 + 10 + 3


# -- 実際のコメント例が自然な位置で折り返される -------------------------------
def test_real_comment_example_wraps_naturally():
    text = (
        "コメントの表示時間が、文章量に対して短いので、少し延長しておいてください。"
        "また、改行も適切にしておいてください。"
    )
    lines = wrap_japanese(text, 240, fake_measure)

    assert "".join(lines) == text
    for line in lines:
        assert len(line) != 1
        # どの行も「、」「。」の直後、または禁則によるやむを得ない位置で終わる。
        assert line[-1] in ("、", "。"), f"unexpected line ending: {line!r}"


def _line_boundaries(lines):
    """隣接する行どうしの (前の行の最終文字, 次の行の先頭文字) を列挙する。"""
    return [
        (lines[i][-1], lines[i + 1][0])
        for i in range(len(lines) - 1)
        if lines[i] and lines[i + 1]
    ]


# -- 「お」「ご」は直後の漢字/カタカナと分割しない(レビュー指摘の再現・修正確認) --
def test_example3_does_not_split_o_from_following_kanji():
    text = (
        "このタスクの見積もりですが、思ったより複雑だったので、"
        "明日の午前中までお時間をいただけますでしょうか。"
        "ご確認よろしくお願いいたします。"
    )
    lines = wrap_japanese(text, 240, fake_measure)

    assert "".join(lines) == text
    boundaries = _line_boundaries(lines)
    assert ("お", "時") not in boundaries, f"lines={lines!r}"
    assert ("ご", "確") not in boundaries, f"lines={lines!r}"
    # 「お願い」の内部でも分割されないこと。
    assert ("お", "願") not in boundaries, f"lines={lines!r}"


def test_go_kakunin_is_not_split():
    text = "ご確認よろしくお願いいたします。"
    lines = wrap_japanese(text, 90, fake_measure)  # 狭い幅でも分割されないこと
    boundaries = _line_boundaries(lines)
    assert ("ご", "確") not in boundaries, f"lines={lines!r}"
    assert ("お", "願") not in boundaries, f"lines={lines!r}"
    assert "".join(lines) == text


# -- 助詞境界は「ひらがな→漢字/カタカナ境界」より優先される -------------------
def test_particle_boundary_outranks_plain_hiragana_kanji_transition():
    # 「を山」(助詞+漢字、優先度高)が「り田」(非助詞のひらがな+漢字、優先度中)
    # より手前にあるにもかかわらず、より幅を使い切れる「り田」ではなく
    # 「を山」の直後が選ばれることを確認する。
    text = "あいうえおかきくけこを山さしすせそたちつてとり田なにぬねの"
    lines = wrap_japanese(text, 24 * 15, fake_measure)  # 24 文字ぶんの幅
    assert lines[0] == "あいうえおかきくけこを"

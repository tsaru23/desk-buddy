"""機密文字列のマスキング.

ウィンドウタイトルやファイルパスは、Store に書く前に必ずここを通す。

設計上の原則:

1. **観測レベルによらず常に適用する。** DEEP が増やすのは「取る項目」であって、
   「マスキングを緩めること」ではない。
2. **fail-closed。** マスキング中に例外が出たら、原文ではなく固定の伏字を返す。
   例外を握りつぶして原文を通すのが最悪の挙動。
3. **誤検知は許容し、見逃しは許容しない。** タイトルが少し読めなくなっても実害はないが、
   API キーが SQLite に平文で残るのは実害がある。

正規表現はすべてモジュール読み込み時にコンパイルし、入れ子の量指定子を避けて
ReDoS を作らないこと。
"""

from __future__ import annotations

import re
from typing import Final

#: 伏字。何が伏せられたか分かるようにラベルを付ける
_MASK: Final = "<{}:redacted>"

#: マスキング後にタイトルを切り詰める長さ。漏洩量とメモリの両方を抑える
MAX_TITLE_LEN: Final = 200

#: 例外時に返す固定文字列（原文は絶対に返さない）
FAILSAFE: Final = "<redaction-failed>"


def _luhn_ok(digits: str) -> bool:
    """Luhn チェックサム。クレジットカード番号の誤検知を減らすために使う."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _mask_card(m: re.Match[str]) -> str:
    raw = m.group(0)
    digits = re.sub(r"\D", "", raw)
    if 13 <= len(digits) <= 19 and _luhn_ok(digits):
        return _MASK.format("card")
    return raw


# --- パターン定義 -------------------------------------------------------------
# 順序に意味がある。より具体的なものを先に置く（sk-ant- は sk- より先）。
# 各要素は (ラベル, コンパイル済み正規表現, 置換関数 or None)

_RULES: Final[list[tuple[str, re.Pattern[str]]]] = [
    # 秘密鍵ブロックの見出し
    ("private-key", re.compile(r"-----BEGIN[A-Z ]{0,40}PRIVATE KEY-----")),
    # Anthropic
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}")),
    # OpenAI 系（sk-ant- の後に置く）
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    # GitHub
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    # AWS アクセスキー ID
    ("aws-key", re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])")),
    # Google
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    # Slack
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}")),
    # JWT（3 セグメント）
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    ),
    # Authorization ヘッダ風
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}")),
    # メールアドレス
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+\b"),
    ),
]

#: URL のクエリ文字列。トークンがクエリに乗ることがあるので丸ごと落とす
_URL_QUERY: Final = re.compile(r"(https?://[^\s?#]{1,512})\?[^\s#]{0,2048}")

#: カード番号候補（Luhn で最終判定）
_CARD_CANDIDATE: Final = re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")

#: 高エントロピーの塊。ハッシュやトークンの残りを拾う
_HEX_BLOB: Final = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")
_B64_BLOB: Final = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])")

#: Windows のユーザーディレクトリ。アカウント名は個人情報として扱う
_USER_DIR: Final = re.compile(r"(?i)([A-Z]:\\Users\\)([^\\/:*?\"<>|]{1,64})")
_USER_DIR_POSIX: Final = re.compile(r"(?i)(/(?:home|Users)/)([^/]{1,64})")


def redact(text: str | None, *, max_len: int = MAX_TITLE_LEN) -> str:
    """テキストから機密らしき部分を伏字に置き換え、長さを制限する.

    例外が出た場合は原文ではなく :data:`FAILSAFE` を返す（fail-closed）。
    """
    if text is None:
        return ""
    try:
        out = str(text)

        # URL のクエリは中身を見ずに丸ごと落とす
        out = _URL_QUERY.sub(lambda m: f"{m.group(1)}?<redacted>", out)

        for label, pattern in _RULES:
            out = pattern.sub(_MASK.format(label), out)

        # カード番号は Luhn を通ったものだけ伏せる
        out = _CARD_CANDIDATE.sub(_mask_card, out)

        # 残った高エントロピーの塊
        out = _HEX_BLOB.sub(_MASK.format("hex"), out)
        out = _B64_BLOB.sub(_MASK.format("blob"), out)

        # 制御文字を落とす（ログや UI を壊さないため）
        out = "".join(ch for ch in out if ch == "\t" or ch >= " ")
        out = out.strip()

        if len(out) > max_len:
            out = out[: max_len - 1] + "…"
        return out
    except Exception:  # noqa: BLE001 — ここで握って原文を通すことは絶対にしない
        return FAILSAFE


def redact_path(path: str | None, *, max_len: int = MAX_TITLE_LEN) -> str:
    """ファイルパスを伏字化する.

    ユーザーディレクトリのアカウント名を ``<user>`` に置き換えてから
    :func:`redact` を適用する。
    """
    if path is None:
        return ""
    try:
        out = str(path)
        out = _USER_DIR.sub(r"\1<user>", out)
        out = _USER_DIR_POSIX.sub(r"\1<user>", out)
        return redact(out, max_len=max_len)
    except Exception:  # noqa: BLE001
        return FAILSAFE

"""プライバシー / セキュリティ層のテスト.

この層は「壊れても静かに動き続ける」ことが最悪の失敗になるため、
正常系より **遮断されるべきものが確実に遮断されるか** を厚くテストする。
"""

from __future__ import annotations

import pytest

from desk_buddy.privacy.guard import ObservationLevel, PrivacyGuard
from desk_buddy.privacy.redaction import FAILSAFE, MAX_TITLE_LEN, redact, redact_path

# --- redaction ---------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
        "sk-proj0123456789abcdefghijklmnop",
        "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        "github_pat_11ABCDEFG0aBcDeFgHiJkLmNoPqRsTuVwXyZ",
        "AKIA" + "IOSFODNN7EXAMPLE",
        "AIzaSyA1234567890abcdefghijklmnopqrstuvw",
        # 実在トークンの検出器に誤検知されないよう、実行時に組み立てる
        "xox" + "b-" + "123456789012-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk",
        "Bearer abcdefghijklmnopqrstuvwxyz012345",
        "-----BEGIN RSA PRIVATE KEY-----",
        "alice.example@gmail.com",
    ],
)
def test_secrets_are_masked(raw: str) -> None:
    """機密文字列は原文が残ってはならない."""
    out = redact(f"作業中 {raw} を編集")
    assert raw not in out, f"伏字化されていない: {raw}"
    assert "redacted" in out


def test_card_number_with_valid_luhn_is_masked() -> None:
    # Luhn を通る番号（テスト用のダミー）
    out = redact("支払い 4242 4242 4242 4242 の確認")
    assert "4242" not in out
    assert "card:redacted" in out


def test_digit_run_failing_luhn_is_kept() -> None:
    """Luhn を通らない長い数字列（ID やタイムスタンプ）は伏せない.

    誤検知でタイトルが全部潰れると、時間記録として使えなくなる。
    """
    out = redact("build 1234567890123456 完了")
    assert "1234567890123456" in out


def test_url_query_is_stripped() -> None:
    out = redact("https://example.com/callback?code=SECRET&state=abc")
    assert "SECRET" not in out
    assert "https://example.com/callback?<redacted>" in out


def test_hex_blob_is_masked() -> None:
    out = redact("hash " + "a1b2c3d4" * 5)
    assert "hex:redacted" in out


def test_title_is_truncated() -> None:
    out = redact("あ" * 1000)
    assert len(out) <= MAX_TITLE_LEN


def test_control_characters_are_stripped() -> None:
    out = redact("行1\x00\x1b[31m行2")
    assert "\x00" not in out
    assert "\x1b" not in out


def test_none_becomes_empty_string() -> None:
    assert redact(None) == ""
    assert redact_path(None) == ""


def test_windows_username_is_replaced() -> None:
    out = redact_path(r"C:\Users\alice\AppData\Local\secret.txt")
    assert "alice" not in out
    assert "<user>" in out


def test_redaction_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """マスキング中に例外が出ても原文を返してはならない."""
    import desk_buddy.privacy.redaction as r

    class _Boom:
        # re.Pattern の属性は読み取り専用なので、モジュール側の名前ごと差し替える
        def sub(self, *_a: object, **_k: object) -> str:
            raise RuntimeError("boom")

    monkeypatch.setattr(r, "_URL_QUERY", _Boom())
    out = r.redact("sk-ant-api03-SUPERSECRETVALUE0123456789")
    assert out == FAILSAFE
    assert "SUPERSECRET" not in out


# --- ObservationLevel --------------------------------------------------------


def test_invalid_level_falls_back_to_meta() -> None:
    assert ObservationLevel.parse("nonsense") is ObservationLevel.META
    assert ObservationLevel.parse(None) is ObservationLevel.META
    assert ObservationLevel.parse("deep") is ObservationLevel.DEEP


# --- PrivacyGuard: HARD 遮断 --------------------------------------------------


def test_level_off_blinds_everything() -> None:
    g = PrivacyGuard({"observation_level": "OFF"})
    obs = g.inspect_window(1, "chrome", "ふつうのページ")
    assert obs.blind
    assert obs.reason == "level_off"
    assert obs.app is None and obs.title is None


@pytest.mark.parametrize("app", ["1Password.exe", "bitwarden", "KeePassXC.exe", "LogonUI.exe"])
def test_password_managers_are_hard_blocked(app: str) -> None:
    g = PrivacyGuard()
    obs = g.inspect_window(1, app, "Vault - 個人用")
    assert obs.blind
    assert obs.reason == "hard_app"
    # 遮断したときは app も title も持ち出さない
    assert obs.app is None and obs.title is None
    assert not obs.should_store


@pytest.mark.parametrize(
    "title",
    [
        "InPrivate - Microsoft Edge",
        "Google - Chrome (シークレット モード)",
        "Private Browsing — Firefox",
    ],
)
def test_incognito_windows_are_hard_blocked(title: str) -> None:
    g = PrivacyGuard()
    obs = g.inspect_window(1, "chrome", title)
    assert obs.blind
    assert obs.reason == "hard_title"
    assert obs.title is None


def test_builtin_blocklist_cannot_be_disabled_by_config() -> None:
    """設定を空にしても組み込みの遮断は外れない.

    これがこの層の最重要の性質。設定ファイルの事故で
    パスワードマネージャが記録され始めることがあってはならない。
    """
    g = PrivacyGuard({"excluded_apps": [], "excluded_title_patterns": []})
    assert g.inspect_window(1, "1password", "Vault").blind


def test_user_can_add_exclusions() -> None:
    g = PrivacyGuard({"excluded_apps": ["MyDiary.exe"]})
    assert g.inspect_window(1, "mydiary", "今日の日記").blind


def test_invalid_user_regex_does_not_crash() -> None:
    g = PrivacyGuard({"excluded_title_patterns": ["([unclosed", "有効なパターン"]})
    # 壊れた 1 件は捨てられ、有効な 1 件は生きている
    assert g.inspect_window(1, "chrome", "これは有効なパターンです").blind
    assert not g.inspect_window(1, "chrome", "ふつうのページ").blind


# --- PrivacyGuard: SOFT 遮断 --------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "ログイン | みずほ銀行",
        "Sign in - GitHub",
        "2 段階認証の確認",
        "Checkout - Amazon",
        "残高照会",
    ],
)
def test_auth_and_banking_titles_drop_title_only(title: str) -> None:
    """SOFT 遮断ではアプリ名は残り、タイトルだけ消える."""
    g = PrivacyGuard()
    obs = g.inspect_window(1, "chrome", title)
    assert not obs.blind, "SOFT 遮断で観測ごと止めてはいけない"
    assert obs.should_store
    assert obs.app == "chrome"
    assert obs.title is None
    assert obs.title_suppressed
    assert obs.reason == "soft_title"


def test_soft_block_also_drops_path() -> None:
    g = PrivacyGuard()
    obs = g.inspect_window(1, "code", "login.tsx", path=r"C:\dev\web\app\login.tsx")
    assert obs.path is None


def test_dev_work_on_login_file_still_records_app() -> None:
    """login.tsx を編集していても時間記録が途切れないこと."""
    g = PrivacyGuard()
    obs = g.inspect_window(1, "Code.exe", "login.tsx - myapp - Visual Studio Code")
    assert obs.should_store
    assert obs.app is not None


# --- PrivacyGuard: 通常系 ------------------------------------------------------


def test_normal_window_is_recorded_with_redaction() -> None:
    g = PrivacyGuard()
    obs = g.inspect_window(
        1,
        "Code.exe",
        "main.py - desk-buddy - Visual Studio Code",
        path=r"C:\Users\alice\dev\main.py",
    )
    assert obs.should_store
    assert obs.title is not None and "desk-buddy" in obs.title
    assert obs.path is not None and "alice" not in obs.path


def test_secret_in_title_is_redacted_but_window_still_recorded() -> None:
    g = PrivacyGuard()
    obs = g.inspect_window(1, "code", ".env - sk-ant-api03-LEAKED0123456789abcdef")
    assert obs.should_store
    assert obs.title is not None
    assert "LEAKED" not in obs.title


def test_guard_fails_closed_on_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """判定が壊れたら観測を通さず blind に倒すこと."""
    g = PrivacyGuard()
    monkeypatch.setattr(
        g, "is_hard_blocked", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    obs = g.inspect_window(1, "chrome", "秘密のページ")
    assert obs.blind
    assert obs.reason == "error"
    assert obs.title is None


def test_deep_level_does_not_weaken_redaction() -> None:
    """DEEP は取る項目を増やすだけで、マスキングは緩まない."""
    g = PrivacyGuard({"observation_level": "DEEP"})
    obs = g.inspect_window(1, "code", "token ghp_AbCdEfGhIjKlMnOpQrStUvWxYz012345")
    assert obs.title is not None
    assert "ghp_" not in obs.title
    assert g.allows_capture is True


def test_meta_level_forbids_capture() -> None:
    assert PrivacyGuard({"observation_level": "META"}).allows_capture is False

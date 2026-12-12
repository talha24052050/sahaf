from __future__ import annotations

from pathlib import Path

import pytest

from sahaf_ai.config import load_settings

ENV_KEYS = [
    "SAHAF_DATA_DIR", "CONFIDENCE_THRESHOLD", "SAHAF_ORCHESTRATOR_MODEL", "SAHAF_WORKER_MODEL",
    "SAHAF_MAX_BUDGET_USD", "ANTHROPIC_API_KEY", "GOOGLE_BOOKS_API_KEY", "WHATSAPP_TOKEN",
    "WHATSAPP_PHONE_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET", "SAHAF_ALLOWED_SENDERS",
    "SAHAF_DEV_INSECURE_WEBHOOK",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = load_settings(None)
    assert s.data_dir.is_absolute()
    assert s.data_dir == (tmp_path / "data").resolve()
    assert s.db_path == s.data_dir / "sahaf.db"
    assert s.media_dir == s.data_dir / "media"
    assert s.export_dir == s.data_dir / "exports"
    assert s.confidence_threshold == 0.85
    assert s.orchestrator_model == "opus"
    assert s.worker_model == "sonnet"
    assert s.max_budget_usd == 5.0
    assert s.whatsapp_app_secret is None
    assert s.allowed_senders == ()
    assert s.dev_insecure_webhook is False
    assert s.auth_mode() == "claude_code_login"


def test_missing_env_file_ok(tmp_path):
    assert load_settings(tmp_path / "yok.env").confidence_threshold == 0.85


def test_env_file_loaded_and_env_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        f"SAHAF_DATA_DIR={tmp_path / 'd'}\nANTHROPIC_API_KEY=abc\nCONFIDENCE_THRESHOLD=0.5\n"
        "SAHAF_MAX_BUDGET_USD=2.5\n"
    )
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", "0.7")  # override=False: ortam kazanır
    s = load_settings(env)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert s.confidence_threshold == 0.7
    assert s.anthropic_api_key == "abc"
    assert s.auth_mode() == "api_key"
    assert s.max_budget_usd == 2.5
    assert s.data_dir == (tmp_path / "d").resolve()


def test_empty_strings_are_none(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("WHATSAPP_TOKEN", "  ")
    monkeypatch.setenv("SAHAF_MAX_BUDGET_USD", "")
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", "")
    s = load_settings(None)
    assert s.anthropic_api_key is None
    assert s.whatsapp_token is None
    assert s.max_budget_usd == 5.0
    assert s.confidence_threshold == 0.85
    assert s.auth_mode() == "claude_code_login"


@pytest.mark.parametrize("value", ["1.5", "-0.1", "abc"])
def test_invalid_threshold(monkeypatch, value):
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", value)
    with pytest.raises(ValueError):
        load_settings(None)


def test_invalid_budget(monkeypatch):
    monkeypatch.setenv("SAHAF_MAX_BUDGET_USD", "çok")
    with pytest.raises(ValueError):
        load_settings(None)


def test_ensure_dirs(settings):
    settings.ensure_dirs()
    assert settings.media_dir.is_dir() and settings.export_dir.is_dir()
    assert isinstance(settings.db_path, Path)


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_budget_must_be_positive_finite(monkeypatch, value):
    monkeypatch.setenv("SAHAF_MAX_BUDGET_USD", value)
    with pytest.raises(ValueError):
        load_settings(None)


def test_threshold_nan_rejected(monkeypatch):
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", "nan")
    with pytest.raises(ValueError):
        load_settings(None)


def test_webhook_security_settings(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "sec")
    monkeypatch.setenv("SAHAF_ALLOWED_SENDERS", "+90 555 111 22 33, 905552223344,,")
    monkeypatch.setenv("SAHAF_DEV_INSECURE_WEBHOOK", "1")
    s = load_settings(None)
    assert s.whatsapp_app_secret == "sec"
    assert s.allowed_senders == ("905551112233", "905552223344")
    assert s.dev_insecure_webhook is True

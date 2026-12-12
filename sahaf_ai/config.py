"""Sahaf AI yapılandırması: ortam değişkenleri ve .env dosyasından ayarlar."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# SAHAF_MAX_BUDGET_USD verilmezse uygulanan varsayılan bütçe sınırı (USD).
DEFAULT_MAX_BUDGET_USD = 5.0


@dataclass(frozen=True)
class Settings:
    """Uygulama ayarları (değiştirilemez)."""

    data_dir: Path
    db_path: Path
    media_dir: Path
    export_dir: Path
    confidence_threshold: float = 0.85
    orchestrator_model: str = "opus"
    worker_model: str = "sonnet"
    max_budget_usd: float | None = None
    anthropic_api_key: str | None = None
    google_books_api_key: str | None = None
    whatsapp_token: str | None = None
    whatsapp_phone_id: str | None = None
    whatsapp_verify_token: str | None = None
    whatsapp_app_secret: str | None = None
    # Boşsa herkes kabul edilir (imza doğrulaması yine zorunludur); doluysa yalnızca bu numaralar.
    allowed_senders: tuple[str, ...] = ()
    dev_insecure_webhook: bool = False

    def auth_mode(self) -> Literal["api_key", "claude_code_login"]:
        """API anahtarı varsa "api_key", yoksa Claude Code oturumu kullanılır."""
        return "api_key" if self.anthropic_api_key else "claude_code_login"

    def ensure_dirs(self) -> None:
        """Veri, medya ve dışa aktarma klasörlerini (yoksa) oluşturur."""
        for directory in (self.data_dir, self.media_dir, self.export_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)


def _env(name: str) -> str | None:
    """Ortam değişkenini okur; boş veya yalnızca boşluk ise None döner."""
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    """Ayarları yükler. `.env` dosyası varsa okunur; mevcut ortam değişkenleri ezilmez."""
    if env_file is not None and Path(env_file).is_file():
        load_dotenv(env_file, override=False)
        logger.debug("Ortam dosyası yüklendi: %s", env_file)

    data_dir = Path(_env("SAHAF_DATA_DIR") or "data").expanduser().resolve()

    raw_threshold = _env("CONFIDENCE_THRESHOLD")
    try:
        threshold = float(raw_threshold) if raw_threshold is not None else 0.85
    except ValueError as exc:
        raise ValueError(
            f"CONFIDENCE_THRESHOLD sayı olmalı, bulunan: {raw_threshold!r}"
        ) from exc
    if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
        raise ValueError(
            f"CONFIDENCE_THRESHOLD 0 ile 1 arasında olmalı, bulunan: {threshold}"
        )

    raw_budget = _env("SAHAF_MAX_BUDGET_USD")
    try:
        budget = float(raw_budget) if raw_budget is not None else DEFAULT_MAX_BUDGET_USD
    except ValueError as exc:
        raise ValueError(
            f"SAHAF_MAX_BUDGET_USD sayı olmalı, bulunan: {raw_budget!r}"
        ) from exc
    if not math.isfinite(budget) or budget <= 0:
        raise ValueError(
            f"SAHAF_MAX_BUDGET_USD sonlu ve 0'dan büyük olmalı, bulunan: {budget}"
        )

    allowed_senders = tuple(
        dict.fromkeys(
            digits
            for part in (_env("SAHAF_ALLOWED_SENDERS") or "").split(",")
            if (digits := "".join(ch for ch in part if ch.isdigit()))
        )
    )

    return Settings(
        data_dir=data_dir,
        db_path=data_dir / "sahaf.db",
        media_dir=data_dir / "media",
        export_dir=data_dir / "exports",
        confidence_threshold=threshold,
        orchestrator_model=_env("SAHAF_ORCHESTRATOR_MODEL") or "opus",
        worker_model=_env("SAHAF_WORKER_MODEL") or "sonnet",
        max_budget_usd=budget,
        anthropic_api_key=_env("ANTHROPIC_API_KEY"),
        google_books_api_key=_env("GOOGLE_BOOKS_API_KEY"),
        whatsapp_token=_env("WHATSAPP_TOKEN"),
        whatsapp_phone_id=_env("WHATSAPP_PHONE_ID"),
        whatsapp_verify_token=_env("WHATSAPP_VERIFY_TOKEN"),
        whatsapp_app_secret=_env("WHATSAPP_APP_SECRET"),
        allowed_senders=allowed_senders,
        dev_insecure_webhook=_env("SAHAF_DEV_INSECURE_WEBHOOK") == "1",
    )

"""Medya depolama: görselleri içeriğe göre adreslenen şekilde kopyalar."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
from pathlib import Path

from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)


def _safe_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", value.strip())
    return cleaned or "default"


def store_image(src_path: str | Path, media_dir: Path, shop_id: str) -> dict:
    """Görseli `media_dir/<shop_id>/<media_id><uzantı>` olarak kopyalar.

    `media_id` içeriğin SHA-256 özetinin ilk 16 karakteridir; aynı içerik ikinci kez
    kopyalanmaz. Görsel olmayan dosyalar için ValueError fırlatır.
    """
    src = Path(src_path)
    if not src.is_file():
        raise ValueError(f"Dosya bulunamadı: {src}")
    try:
        with Image.open(src) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValueError(f"Geçerli bir görsel dosyası değil: {src.name}") from exc

    digest = hashlib.sha256()
    with src.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    media_id = digest.hexdigest()[:16]

    ext = src.suffix.lower() or ".jpg"
    dest_dir = Path(media_dir) / _safe_part(shop_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = (dest_dir / f"{media_id}{ext}").resolve()
    if dest.exists():
        logger.debug("Görsel zaten kayıtlı: %s", dest)
    else:
        shutil.copyfile(src, dest)
    return {"media_id": media_id, "path": str(dest), "url": dest.as_uri()}

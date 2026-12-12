"""nadirkitap.com ilan hazırlama ve dışa aktarma araçları."""

from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path

from sahaf_ai.models import BookRecord, Listing

logger = logging.getLogger(__name__)

CSV_COLUMNS = [
    "SKU", "Kitap Adı", "Yazar", "Yayınevi", "Basım Yılı", "ISBN",
    "Fiyat (TL)", "Durum", "Kategori", "Açıklama", "Görsel",
]


def _build_description(record: BookRecord) -> str:
    parts = [record.title]
    if record.author:
        parts[0] = f"{record.author} - {record.title}"
    details: list[str] = []
    if record.publisher:
        details.append(f"Yayınevi: {record.publisher}")
    if record.year:
        details.append(f"Basım yılı: {record.year}")
    if record.isbn:
        details.append(f"ISBN: {record.isbn}")
    details.append(f"Durum: {record.condition}")
    if record.sku:
        details.append(f"Stok kodu: {record.sku}")
    return parts[0] + ". " + ", ".join(details) + "."


def build_listing(record: BookRecord, image_path: str | None = None) -> Listing:
    """Kayıttan nadirkitap ilanı üretir. SKU ve fiyat zorunludur."""
    if not record.sku:
        raise ValueError("İlan için SKU gerekli; kitap envantere eklenmemiş.")
    if record.price is None:
        raise ValueError(f"{record.sku}: İlan için fiyat gerekli; önce fiyat önerisi alın.")
    return Listing(
        sku=record.sku,
        title=record.title,
        author=record.author,
        publisher=record.publisher,
        year=record.year,
        isbn=record.isbn,
        price_try=record.price.amount_try,
        condition=record.condition,
        description=_build_description(record),
        image_path=image_path or record.crop_path,
    )


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: object) -> object:
    """CSV formül enjeksiyonuna karşı: tehlikeli karakterle başlayan metne ' ekler."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w\-.]+", "_", name.strip(), flags=re.UNICODE).strip("._")
    return cleaned or "batch"


def export_listings(listings: list[Listing], export_dir: Path, batch_name: str) -> dict:
    """İlanları JSON ve CSV (UTF-8 BOM, Excel uyumlu) olarak dışa aktarır."""
    export_dir = Path(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    name = _safe_name(batch_name)
    json_path = export_dir / f"{name}.json"
    csv_path = export_dir / f"{name}.csv"

    json_path.write_text(
        json.dumps([l.model_dump() for l in listings], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for l in listings:
            row = [
                l.sku, l.title, l.author or "", l.publisher or "", l.year or "",
                l.isbn or "", f"{l.price_try:g}", l.condition, l.category,
                l.description, l.image_path or "",
            ]
            writer.writerow([_csv_safe(c) if i != 6 else c for i, c in enumerate(row)])
    logger.info("%d ilan dışa aktarıldı: %s", len(listings), csv_path)
    return {"json_path": str(json_path), "csv_path": str(csv_path)}


def publish_listings(
    listings: list[Listing],
    *,
    dry_run: bool = True,
    export_dir: Path,
    batch_name: str,
) -> list[dict]:
    """İlanları yayına hazırlar. Gerçek yayın desteklenmez (resmi API yok)."""
    if not dry_run:
        raise NotImplementedError(
            "nadirkitap.com'un resmi bir API'si olmadığı için otomatik yayın desteklenmiyor. "
            "Dışa aktarılan CSV/JSON dosyasını nadirkitap panelinden toplu yükleyin."
        )
    paths = export_listings(listings, export_dir, batch_name)
    return [{"sku": l.sku, "status": "exported", **paths} for l in listings]

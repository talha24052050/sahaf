"""Komut satırı kanalı (yerel demo).

Kullanım:
    python -m sahaf_ai.channels.cli samples/raf.jpg --shop demo --shelf A1
    python -m sahaf_ai.channels.cli --make-sample
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from sahaf_ai.config import Settings, load_settings
from sahaf_ai.models import BatchResult

SAMPLE_BOOKS = [
    {"title": "Tutunamayanlar", "author": "Oğuz Atay", "publisher": "İletişim"},
    {"title": "İnce Memed", "author": "Yaşar Kemal", "publisher": "Yapı Kredi"},
    {"title": "Saatleri Ayarlama Enstitüsü", "author": "Ahmet Hamdi Tanpınar", "publisher": "Dergâh"},
    {"title": "Kürk Mantolu Madonna", "author": "Sabahattin Ali", "publisher": "YKY"},
    {"title": "Huzur", "author": "Ahmet Hamdi Tanpınar", "publisher": "Dergâh"},
    {"title": "Aylak Adam", "author": "Yusuf Atılgan", "publisher": "Everest"},
    {"title": "Çalıkuşu", "author": "Reşat Nuri Güntekin", "publisher": "İnkılâp"},
    {"title": "Beyaz Kale", "author": "Orhan Pamuk", "publisher": "İletişim"},
]


def make_sample(out_path: str | Path = "samples/raf.jpg") -> Path:
    from sahaf_ai.tools.image_ops import make_synthetic_shelf

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    make_synthetic_shelf(out, SAMPLE_BOOKS)
    return out.resolve()


def _clip(text: object, width: int) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= width else s[: width - 1] + "…"


def format_table(batch: BatchResult) -> str:
    """Kitapları düz metin tablo olarak biçimler (yalnızca standart kütüphane)."""
    headers = ["#", "Başlık", "Yazar", "Yayınevi", "Yıl", "ISBN", "Güven", "Durum", "Fiyat", "SKU"]
    widths = [3, 28, 20, 14, 5, 13, 6, 12, 8, 22]
    rows = []
    for b in batch.books:
        rows.append(
            [
                b.index,
                b.title,
                b.author,
                b.publisher,
                b.year or "",
                b.isbn or "",
                f"{b.confidence:.2f}",
                b.status,
                f"{b.price.amount_try:.0f} TL" if b.price else "",
                b.sku or "",
            ]
        )
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    out = [line, "-" * len(line)]
    for r in rows:
        out.append("  ".join(_clip(c, w).ljust(w) for c, w in zip(r, widths)))
    for b in batch.books:
        for issue in b.issues:
            out.append(f"  ! #{b.index} {b.title}: {issue}")
    return "\n".join(out)


def _print_auth(settings: Settings) -> None:
    if settings.auth_mode() == "api_key":
        print("Kimlik doğrulama: ANTHROPIC_API_KEY (API anahtarı)")
    else:
        print("Kimlik doğrulama: yerel Claude Code oturumu (abonelik girişi)")
        print(
            "UYARI: Abonelik girişi yalnızca ekibin kendi yerel demosu içindir. Sahaflara sunulan "
            "üründe API anahtarı kullanılmalıdır."
        )


def _confirm() -> bool:
    try:
        answer = input("Onaylıyor musun? [e/h] ").strip().lower()
    except EOFError:
        return False
    return answer in ("e", "evet", "y", "yes")


async def _main_async(args: argparse.Namespace, settings: Settings) -> int:
    from sahaf_ai.orchestrator import OrchestratorError, publish_batch, run_batch

    _print_auth(settings)
    print(f"{len(args.photos)} fotoğraf analiz ediliyor, bu birkaç dakika sürebilir...\n")
    try:
        batch = await run_batch(args.photos, shop_id=args.shop, shelf=args.shelf, settings=settings)
    except (OrchestratorError, FileNotFoundError) as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2

    print(format_table(batch))
    print(
        f"\nToplam {len(batch.books)} kitap: "
        f"{batch.count('ready')} hazır, {batch.count('needs_review')} kontrol bekliyor, "
        f"{batch.count('duplicate')} mükerrer."
    )
    print("\n--- WhatsApp mesajı ---")
    print(batch.summary_message)
    print("-----------------------\n")

    ready = [b.sku for b in batch.books if b.status == "ready" and b.sku]
    if not ready:
        print("Yayına hazır SKU yok; çıkılıyor.")
        return 0
    if not (args.yes or _confirm()):
        print("Onay verilmedi, yayın yapılmadı.")
        return 0

    try:
        results = await publish_batch(batch, approved_skus=ready, phone=args.phone, settings=settings)
    except OrchestratorError as exc:
        print(f"Yayın hatası: {exc}", file=sys.stderr)
        return 3
    print("Yayın sonucu:")
    for r in results:
        print("  " + "  ".join(f"{k}={v}" for k, v in r.items()))
    print(f"Dışa aktarım klasörü: {settings.export_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sahaf_ai.channels.cli", description="Sahaf AI komut satırı demosu")
    parser.add_argument("photos", nargs="*", help="Raf fotoğrafları")
    parser.add_argument("--shop", default="demo", help="Sahaf/mağaza kodu")
    parser.add_argument("--shelf", default="A1", help="Raf kodu (SKU için)")
    parser.add_argument("--phone", default=None, help="Bilgi mesajı için WhatsApp numarası (90555...)")
    parser.add_argument("--yes", action="store_true", help="Onayı otomatik ver")
    parser.add_argument("--make-sample", action="store_true", help="samples/raf.jpg örnek görselini üret ve çık")
    parser.add_argument("-v", "--verbose", action="store_true", help="Agent etkinliğini göster")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.make_sample:
        print(f"Örnek görsel oluşturuldu: {make_sample()}")
        return 0
    if not args.photos:
        parser.error("En az bir fotoğraf verin (ya da --make-sample kullanın).")

    settings = load_settings()
    settings.ensure_dirs()
    return asyncio.run(_main_async(args, settings))


if __name__ == "__main__":
    sys.exit(main())

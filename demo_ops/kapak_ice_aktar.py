"""Elle indirilen kapak resimlerini mağazaya aktarır.

Kullanım:  python -m demo_ops.kapak_ice_aktar [--yedek data/magaza-yedek-3.db]

`data/kapak_yukle/` içindeki her resmin dosya adı kitap adıyla eşleştirilir (Türkçe
karakter/büyük-küçük harf farkı önemsiz). Resim 600 px JPEG'e çevrilip
`data/kapaklar/` içine kaydedilir; kitabın `kapak` alanı `/kapaklar/<ad>.jpg` olur.
Kitap mağazada yoksa ve `--yedek` verilmişse yedekten geri eklenir.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from PIL import Image, ImageOps

from sahaf_ai.tools.catalog import _fold

DATA = Path("data")
UPLOAD = DATA / "kapak_yukle"
COVERS = DATA / "kapaklar"
DB = DATA / "magaza.db"
EXTS = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".bmp"}


def slug(text: str) -> str:
    return _fold(text).replace(" ", "-") or "kapak"


def match(stem: str, titles: list[str]) -> str | None:
    f = _fold(stem)
    exact = [t for t in titles if _fold(t) == f]
    if exact:
        return exact[0]
    near = [t for t in titles if _fold(t) and (_fold(t) in f or f in _fold(t))]
    return max(near, key=lambda t: len(_fold(t))) if near else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yedek", type=Path, help="Mağazada olmayan kitapların alınacağı yedek veritabanı")
    args = ap.parse_args()

    COVERS.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB)
    cols = [r[1] for r in db.execute("PRAGMA table_info(listings)") if r[1] != "id"]
    live = {r[0] for r in db.execute("SELECT baslik FROM listings")}
    backup = {}
    if args.yedek:
        bk = sqlite3.connect(args.yedek)
        bk.row_factory = sqlite3.Row
        backup = {r["baslik"]: dict(r) for r in bk.execute("SELECT * FROM listings")}
    titles = sorted(live | set(backup))

    files = [p for p in sorted(UPLOAD.iterdir()) if p.suffix.lower() in EXTS] if UPLOAD.is_dir() else []
    if not files:
        print(f"{UPLOAD} içinde resim yok.")
        return 1
    done = 0
    for p in files:
        title = match(p.stem, titles)
        if not title:
            print(f"  ? eşleşmedi: {p.name}")
            continue
        try:
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((600, 900))
                name = f"{slug(title)}.jpg"
                im.save(COVERS / name, "JPEG", quality=88, optimize=True)
        except Exception as exc:
            print(f"  ! açılamadı: {p.name} ({exc})")
            continue
        url = f"/kapaklar/{name}"
        if title not in live:
            if title not in backup:
                print(f"  ? mağazada da yedekte de yok: {title}")
                continue
            row = {k: backup[title].get(k) for k in cols}
            row["kapak"] = url
            db.execute(f"INSERT INTO listings ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [row[k] for k in cols])
            live.add(title)
            print(f"  + geri eklendi: {title}  <- {p.name}")
        else:
            db.execute("UPDATE listings SET kapak=? WHERE baslik=?", (url, title))
            print(f"  ✓ kapak güncellendi: {title}  <- {p.name}")
        done += 1
    db.commit()
    print(f"{done}/{len(files)} resim aktarıldı.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

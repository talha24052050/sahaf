"""Demo mağaza deposu (SQLite) ve CSV dışa aktarımı."""

from __future__ import annotations

import csv
import sqlite3
import time
from pathlib import Path

from sahaf_ai.tools import catalog

from .editions import Book

CSV_COLUMNS = ["baslik", "yazar", "yayinevi", "yil", "isbn", "guven", "katalogda"]


def write_csv(books: list[Book], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for b in books:
            w.writerow([b.baslik, b.yazar, b.yayinevi, b.yil or "", b.isbn or "", f"{b.guven:.2f}", "evet" if b.katalogda else "hayir"])
    return path


class Store:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS listings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shop TEXT NOT NULL, baslik TEXT NOT NULL, yazar TEXT, yayinevi TEXT,
                    yil INTEGER, isbn TEXT, key TEXT NOT NULL, created_at REAL NOT NULL)"""
            )
            cols = {r[1] for r in c.execute("PRAGMA table_info(listings)")}
            if "kapak" not in cols:  # eski veritabanları için
                c.execute("ALTER TABLE listings ADD COLUMN kapak TEXT")
            for col, typ in (("fiyat", "REAL"), ("fiyat_yeni", "REAL"), ("fiyat_kaynak", "TEXT"), ("fiyat_url", "TEXT"), ("fiyat_durum", "TEXT")):
                if col not in cols:
                    c.execute(f"ALTER TABLE listings ADD COLUMN {col} {typ}")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def key(b: Book) -> str:
        if b.isbn:
            return f"isbn:{b.isbn}"
        return f"t:{catalog._fold(b.baslik)}|{catalog._fold(b.yazar)}"

    def exists(self, shop: str, b: Book) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT 1 FROM listings WHERE shop=? AND key=?", (shop, self.key(b))).fetchone()
        return row is not None

    def add_many(self, shop: str, books: list[Book]) -> tuple[int, int]:
        """Kitapları ekler; mağazada zaten olanları atlar. (eklenen, atlanan) döner."""
        added = skipped = 0
        now = time.time()
        with self._conn() as c:
            for b in books:
                k = self.key(b)
                if c.execute("SELECT 1 FROM listings WHERE shop=? AND key=?", (shop, k)).fetchone():
                    skipped += 1
                    continue
                c.execute(
                    "INSERT INTO listings (shop, baslik, yazar, yayinevi, yil, isbn, key, created_at, kapak) VALUES (?,?,?,?,?,?,?,?,?)",
                    (shop, b.baslik, b.yazar, b.yayinevi, b.yil, b.isbn, k, now, b.kapak),
                )
                added += 1
        return added, skipped

    def list(self, limit: int = 500) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM listings ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- fiyatlar
    def pending_prices(self, limit: int = 3) -> list[dict]:
        """Fiyatı henüz araştırılmamış kitaplar (en yeniler önce)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, baslik, yazar, yayinevi FROM listings WHERE fiyat_durum IS NULL ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_price(self, listing_id: int, result) -> None:
        """`result` PriceResult ya da None (bulunamadı)."""
        with self._conn() as c:
            if result is None:
                c.execute("UPDATE listings SET fiyat_durum='yok' WHERE id=?", (listing_id,))
            else:
                c.execute(
                    "UPDATE listings SET fiyat=?, fiyat_yeni=?, fiyat_kaynak=?, fiyat_url=?, fiyat_durum='ok' WHERE id=?",
                    (result.onerilen_try, result.yeni_fiyat_try, result.kaynak_ad, result.kaynak_url, listing_id),
                )

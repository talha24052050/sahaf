"""Envanter: SQLite tabanlı kitap kaydı, tekrar kontrolü ve günlük SKU üretimi."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from typing import Iterator

from sahaf_ai.models import BookRecord, BookStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    sku TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT,
    publisher TEXT,
    year INTEGER,
    isbn TEXT,
    status TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_books_isbn ON books(isbn);
CREATE TABLE IF NOT EXISTS sku_counters (
    shelf TEXT NOT NULL,
    day TEXT NOT NULL,
    last INTEGER NOT NULL,
    PRIMARY KEY (shelf, day)
);
"""

_FOLD = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u"})


def normalize_text(value: str | None) -> str:
    """Türkçe'ye duyarlı normalizasyon: küçük harf, ç/ğ/ı/ö/ş/ü katlama, noktalama silme."""
    if not value:
        return ""
    # Python'un lower() işlemi İ -> "i̇" (birleşik nokta) üretir; önce elle çevir.
    text = value.replace("İ", "i").replace("I", "ı").lower()
    text = text.translate(_FOLD)
    text = re.sub(r"[^\w\s]|_", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_isbn(value: str | None) -> str:
    return re.sub(r"[^0-9Xx]", "", value or "").upper()


class Inventory:
    """Sahafın kitap envanteri (SQLite)."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Kısa ömürlü bağlantı; başarıda commit, hatada rollback."""
        with closing(sqlite3.connect(self.db_path, timeout=30)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys() if k != "data_json"}

    def find_duplicate(
        self,
        title: str,
        author: str | None = None,
        isbn: str | None = None,
        shop_id: str | None = None,
    ) -> dict | None:
        """ISBN eşleşmesi (öncelikli) ya da normalize başlık+yazar eşleşmesi arar.

        `shop_id` verilirse yalnızca o sahafın kayıtlarına bakılır.
        Kurallar (yanlış pozitiften kaçınmak için temkinli):
        - İki tarafta da ISBN varsa ve farklıysa mükerrer değildir.
        - Başlık eşleşmesinde yazar iki tarafta da varsa eşit olmalı; iki tarafta da yoksa
          yalnızca başlık yeter; yalnızca birinde varsa mükerrer sayılmaz
          (doğrulama agentı needs_review ile işaretleyebilir).
        """
        where = " WHERE shop_id = ?" if shop_id is not None else ""
        params: tuple = (shop_id,) if shop_id is not None else ()
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM books{where} ORDER BY created_at, sku", params
            ).fetchall()
        wanted_isbn = _normalize_isbn(isbn)
        if wanted_isbn:
            for row in rows:
                if _normalize_isbn(row["isbn"]) == wanted_isbn:
                    return self._row_to_dict(row)
        wanted_title = normalize_text(title)
        if not wanted_title:
            return None
        wanted_author = normalize_text(author)
        for row in rows:
            if normalize_text(row["title"]) != wanted_title:
                continue
            stored_isbn = _normalize_isbn(row["isbn"])
            if wanted_isbn and stored_isbn and wanted_isbn != stored_isbn:
                continue
            stored_author = normalize_text(row["author"])
            if bool(wanted_author) != bool(stored_author):
                continue
            if wanted_author and wanted_author != stored_author:
                continue
            return self._row_to_dict(row)
        return None

    def next_sku(self, shelf: str, on: date | None = None) -> str:
        """Günlük artan SKU üretir: "SHF-<RAF>-<YYYYMMDD>-<NNN>"."""
        shelf_code = re.sub(r"[^A-Za-z0-9]", "", shelf.replace("İ", "I").replace("ı", "I")).upper()
        shelf_code = shelf_code or "GENEL"
        day = (on or date.today()).strftime("%Y%m%d")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO sku_counters(shelf, day, last) VALUES (?, ?, 1) "
                "ON CONFLICT(shelf, day) DO UPDATE SET last = last + 1",
                (shelf_code, day),
            )
            last = conn.execute(
                "SELECT last FROM sku_counters WHERE shelf = ? AND day = ?", (shelf_code, day)
            ).fetchone()["last"]
        return f"SHF-{shelf_code}-{day}-{last:03d}"

    def get_shop_id(self, sku: str) -> str | None:
        """SKU'nun ait olduğu sahaf kimliği; kayıt yoksa None."""
        with self._connect() as conn:
            row = conn.execute("SELECT shop_id FROM books WHERE sku = ?", (sku,)).fetchone()
        return row["shop_id"] if row else None

    def set_crop_path(self, sku: str, path: str) -> None:
        """Kitabın görsel yolunu günceller; SKU yoksa KeyError fırlatır."""
        book = self.get_book(sku)
        if book is None:
            raise KeyError(f"SKU bulunamadı: {sku}")
        updated = book.model_copy(update={"crop_path": path})
        with self._connect() as conn:
            conn.execute("UPDATE books SET data_json = ? WHERE sku = ?", (updated.model_dump_json(), sku))

    def add_book(self, record: BookRecord, shop_id: str, shelf: str = "GENEL") -> BookRecord:
        """Kaydı ekler (veya aynı SKU aynı sahafa aitse günceller). SKU yoksa raf koduyla üretir.

        SKU başka bir sahafa aitse ValueError fırlatır.
        """
        sku = record.sku or self.next_sku(shelf or "GENEL")
        saved = record.model_copy(update={"sku": sku})
        with self._connect() as conn:
            existing = conn.execute("SELECT shop_id FROM books WHERE sku = ?", (sku,)).fetchone()
            if existing and existing["shop_id"] != shop_id:
                raise ValueError(f"{sku} kodlu kayıt başka bir sahafa ait; üzerine yazılamaz.")
            if existing:
                conn.execute(
                    "UPDATE books SET shop_id=?, title=?, author=?, publisher=?, year=?, isbn=?, "
                    "status=?, data_json=? WHERE sku=?",
                    (shop_id, saved.title, saved.author, saved.publisher, saved.year, saved.isbn,
                     saved.status, saved.model_dump_json(), sku),
                )
            else:
                conn.execute(
                    "INSERT INTO books(sku, shop_id, title, author, publisher, year, isbn, status, "
                    "data_json, created_at) VALUES (?,?,?,?,?,?,?,?,?, strftime('%Y-%m-%dT%H:%M:%f','now'))",
                    (sku, shop_id, saved.title, saved.author, saved.publisher, saved.year,
                     saved.isbn, saved.status, saved.model_dump_json()),
                )
        return saved

    def set_status(self, sku: str, status: BookStatus) -> None:
        """Kitabın durumunu günceller; SKU yoksa KeyError fırlatır."""
        book = self.get_book(sku)
        if book is None:
            raise KeyError(f"SKU bulunamadı: {sku}")
        updated = book.model_copy(update={"status": status})
        with self._connect() as conn:
            conn.execute(
                "UPDATE books SET status = ?, data_json = ? WHERE sku = ?",
                (status, updated.model_dump_json(), sku),
            )

    def get_book(self, sku: str) -> BookRecord | None:
        """SKU ile kitabı getirir; yoksa None."""
        with self._connect() as conn:
            row = conn.execute("SELECT data_json FROM books WHERE sku = ?", (sku,)).fetchone()
        return BookRecord.model_validate_json(row["data_json"]) if row else None

    def list_books(self, status: BookStatus | None = None) -> list[BookRecord]:
        """Kitapları ekleme sırasına göre listeler; isteğe bağlı duruma göre süzer."""
        query = "SELECT data_json FROM books"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY created_at, rowid"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [BookRecord.model_validate_json(r["data_json"]) for r in rows]

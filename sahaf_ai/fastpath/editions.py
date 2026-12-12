"""Okunan kitabı katalogda arar; birden fazla baskı varsa sahafa sorulacak seçenekleri çıkarır."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field

from sahaf_ai.models import BookCandidate
from sahaf_ai.tools import catalog

from .vision import SpineRead

MAX_OPTIONS = 4


@dataclass
class Book:
    """Sahafa gösterilen ve mağazaya eklenen kitap."""

    baslik: str
    yazar: str = ""
    yayinevi: str = ""
    yil: int | None = None
    isbn: str | None = None
    guven: float = 0.5
    katalogda: bool = False
    options: list[BookCandidate] = field(default_factory=list)  # boş değilse sahafa sorulacak
    teyitli: bool = False  # sahaf okumayı onayladı/düzeltti

    @property
    def needs_choice(self) -> bool:
        return len(self.options) > 1

    def apply(self, c: BookCandidate) -> None:
        self.baslik = c.title or self.baslik
        self.yazar = ", ".join(c.authors) or self.yazar
        self.yayinevi = c.publisher or self.yayinevi
        self.yil = c.year
        self.isbn = c.isbn
        self.katalogda = True
        self.options = []


def _fold(text: str | None) -> str:
    return catalog._fold(text or "")


def edition_options(candidates: list[BookCandidate], read: SpineRead) -> list[BookCandidate]:
    """Aynı esere ait farklı baskıları (yayınevi + yıl) tekilleştirir.

    Sırtta yayınevi okunduysa ve eşleşen baskılar varsa yalnızca onlar kalır.
    """
    if read.yayinevi:
        pub = _fold(read.yayinevi)
        same_pub = [c for c in candidates if c.publisher and pub and pub in _fold(c.publisher)]
        if same_pub:
            candidates = same_pub
    seen: set[tuple[str, int | None]] = set()
    out: list[BookCandidate] = []
    for c in candidates:
        key = (_fold(c.publisher), c.year)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out[:MAX_OPTIONS]


async def resolve(read: SpineRead, *, search=catalog.search_books) -> Book:
    book = Book(baslik=read.baslik, yazar=read.yazar, yayinevi=read.yayinevi, guven=read.guven)
    try:
        candidates = await search(read.baslik, read.yazar or None, read.yayinevi or None)
    except Exception:  # katalog hatası akışı durdurmasın
        candidates = []
    options = edition_options(candidates, read)
    if len(options) == 1:
        book.apply(options[0])
    elif len(options) > 1:
        book.options = options
    return book


def catalog_enabled() -> bool:
    """Katalog araması varsayılan olarak kapalı (Türkçe ikinci el kitaplarda alakasız baskılar getiriyor)."""
    return os.environ.get("SAHAF_CATALOG", "0") == "1"


async def resolve_all(reads: list[SpineRead], *, search=None, concurrency: int = 5) -> list[Book]:
    if search is None:
        if not catalog_enabled():
            return [Book(baslik=r.baslik, yazar=r.yazar, yayinevi=r.yayinevi, guven=r.guven) for r in reads]
        search = catalog.search_books
    sem = asyncio.Semaphore(concurrency)

    async def one(r: SpineRead) -> Book:
        async with sem:
            return await resolve(r, search=search)

    return list(await asyncio.gather(*(one(r) for r in reads)))

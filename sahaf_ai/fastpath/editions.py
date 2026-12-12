"""Okunan kitabı katalogda arar; birden fazla baskı varsa sahafa sorulacak seçenekleri çıkarır."""

from __future__ import annotations

import asyncio
import os
import logging
from dataclasses import dataclass, field

from sahaf_ai.models import BookCandidate
from sahaf_ai.tools import catalog

from .vision import SpineRead

logger = logging.getLogger(__name__)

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
    kapak: str | None = None  # internetten bulunan kapak resmi adresi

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
            books = [Book(baslik=r.baslik, yazar=r.yazar, yayinevi=r.yayinevi, guven=r.guven) for r in reads]
            await attach_covers(books)
            return books
        search = catalog.search_books
    sem = asyncio.Semaphore(concurrency)

    async def one(r: SpineRead) -> Book:
        async with sem:
            return await resolve(r, search=search)

    return list(await asyncio.gather(*(one(r) for r in reads)))


# ---------------------------------------------------------------- kapak resimleri
OL_SEARCH = "https://openlibrary.org/search.json"
OL_COVER = "https://covers.openlibrary.org/b/id/{}-M.jpg"


async def find_cover(client, baslik: str, yazar: str = "") -> str | None:
    """Open Library'de başlık (+yazar) ile arar, ilk kapaklı kaydın kapak adresini döndürür."""
    params = {"title": baslik, "limit": "5", "fields": "cover_i"}
    if yazar:
        params["author"] = yazar
    r = await client.get(OL_SEARCH, params=params)
    r.raise_for_status()
    for doc in r.json().get("docs", []):
        if doc.get("cover_i"):
            return OL_COVER.format(doc["cover_i"])
    if yazar:  # yazar adı farklı yazılmış olabilir; sadece başlıkla bir kez daha dene
        return await find_cover(client, baslik)
    return None


async def attach_covers(books: list[Book], *, finder=find_cover, timeout: float = 12.0) -> None:
    """Kitaplara kapak resmi ekler. Hata/zaman aşımında kapaksız devam eder (sohbeti bekletmez).

    SAHAF_COVERS=0 ile kapatılır.
    """
    if os.environ.get("SAHAF_COVERS", "1") == "0" or not books:
        return
    import httpx

    sem = asyncio.Semaphore(5)

    async def one(client, b: Book) -> None:
        async with sem:
            try:
                b.kapak = b.kapak or await finder(client, b.baslik, b.yazar)
            except Exception as exc:  # ağ hatası kapaksız devam etmeli
                logger.warning("Kapak bulunamadı (%s): %s", b.baslik, exc)

    async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "SahafDemo/0.1"}) as client:
        try:
            await asyncio.wait_for(asyncio.gather(*(one(client, b) for b in books)), timeout)
        except asyncio.TimeoutError:
            logger.warning("Kapak araması zaman aşımı; bulunanlarla devam ediliyor")

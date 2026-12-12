"""Okunan kitabı katalogda arar; birden fazla baskı varsa sahafa sorulacak seçenekleri çıkarır."""

from __future__ import annotations

import asyncio
import os
import logging
import re
from pathlib import Path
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


_PUB_ALIASES = {"yky": "yapi kredi", "is bankasi": "turkiye is bankasi", "iletisim": "iletisim"}
_PUB_STOP = {
    "yayinlari", "yayinevi", "yayincilik", "yayin", "kitabevi", "kitaplari", "kultur", "turkiye", "ve", "the", "press",
    # dizi adları yayınevi değildir; başka yayınevleriyle yanlış eşleşmesin
    "hasan", "ali", "yucel", "klasikler", "klasik", "dizisi", "modern", "seri", "serisi",
}


def _pub_tokens(name: str) -> set[str]:
    f = catalog._fold(re.sub(r"\(.*?\)", " ", name or ""))  # "(… Dizisi)" gibi parantezleri at
    for k, v in _PUB_ALIASES.items():
        if k in f.split() or f == k:
            f = f"{f} {v}"
    return {t for t in f.split() if len(t) >= 3 and t not in _PUB_STOP}


def publisher_matches(read: str, candidates: list[str]) -> bool:
    """Sırttan okunan yayınevi, adaylardan biriyle anlamlı bir kelime paylaşıyor mu?"""
    want = _pub_tokens(read)
    return bool(want) and any(want & _pub_tokens(c) for c in candidates or [])


async def _google_cover(client, baslik: str, yazar: str, yayinevi: str, key: str) -> str | None:
    q = f'intitle:"{baslik}"' + (f' inauthor:"{yazar}"' if yazar else "") + (f' inpublisher:"{yayinevi}"' if yayinevi else "")
    r = await client.get(
        "https://www.googleapis.com/books/v1/volumes",
        params={"q": q, "maxResults": "10", "langRestrict": "tr", "key": key},
    )
    r.raise_for_status()
    for item in r.json().get("items", []):
        info = item.get("volumeInfo", {})
        url = (info.get("imageLinks") or {}).get("thumbnail")
        if url and (not yayinevi or publisher_matches(yayinevi, [info.get("publisher", "")])):
            return url.replace("http://", "https://")
    return None


async def _openlibrary_cover(client, baslik: str, yazar: str, yayinevi: str) -> str | None:
    params = {"title": baslik, "limit": "1", "fields": "key"}
    if yazar:
        params["author"] = yazar
    r = await client.get(OL_SEARCH, params=params)
    r.raise_for_status()
    docs = r.json().get("docs", [])
    if not docs:
        return None
    r = await client.get(f"https://openlibrary.org{docs[0]['key']}/editions.json", params={"limit": "200"})
    r.raise_for_status()
    for e in r.json().get("entries", []):
        covers = [c for c in e.get("covers") or [] if c and c > 0]
        if not covers:
            continue
        if yayinevi:
            ok = publisher_matches(yayinevi, e.get("publishers", []))
        else:  # yayınevi okunamadıysa en azından Türkçe baskı olsun
            ok = any(l.get("key", "").endswith("/tur") for l in e.get("languages", []))
        if ok:
            return OL_COVER.format(covers[0])
    return None


async def find_cover(client, baslik: str, yazar: str = "", yayinevi: str = "") -> str | None:
    """Kitabın elimizdeki baskısının kapağı. Yayınevi uyan baskı yoksa None (yanlış baskı kapağı göstermeyiz)."""
    key = os.environ.get("GOOGLE_BOOKS_API_KEY", "").strip()
    if key:
        try:
            url = await _google_cover(client, baslik, yazar, yayinevi, key)
            if url:
                return url
        except Exception as exc:
            logger.warning("Google Books kapak araması başarısız: %s", exc)
    return await _openlibrary_cover(client, baslik, yazar, yayinevi)


def cover_dir() -> Path:
    return Path(os.environ.get("SAHAF_DATA_DIR", "data")).expanduser().resolve() / "kapaklar"


def local_cover(baslik: str, directory: Path | None = None) -> str | None:
    """`data/kapaklar/<başlık-slug>.jpg` varsa onun adresi (`/kapaklar/...`).

    Önce birebir ad, sonra okunan başlığın içinde tam kelimelerle geçen en uzun ad (ör. alt başlıklı okuma) aranır.
    """
    d = directory or cover_dir()
    want = _fold(baslik)
    if not want or not d.is_dir():
        return None
    names = {p.stem: p.name for p in d.glob("*.jpg")}
    folded = {_fold(stem.replace("-", " ")): name for stem, name in names.items()}
    if want in folded:
        return f"/kapaklar/{folded[want]}"
    near = [f for f in folded if len(f) >= 5 and f" {f} " in f" {want} "]  # kapak adı okunan başlığın içinde
    return f"/kapaklar/{folded[max(near, key=len)]}" if near else None


async def attach_covers(books: list[Book], *, finder=find_cover, timeout: float = 12.0) -> None:
    """Kitaplara kapak resmi ekler. Hata/zaman aşımında kapaksız devam eder (sohbeti bekletmez).

    SAHAF_COVERS=0 ile kapatılır.
    """
    for b in books:  # önce elimizdeki gerçek kapaklar (doğru yayınevi baskısı)
        b.kapak = b.kapak or local_cover(b.baslik)
    books = [b for b in books if not b.kapak]
    if os.environ.get("SAHAF_COVERS", "1") == "0" or not books:
        return
    import httpx

    sem = asyncio.Semaphore(5)

    async def one(client, b: Book) -> None:
        async with sem:
            try:
                b.kapak = b.kapak or await finder(client, b.baslik, b.yazar, b.yayinevi)
            except Exception as exc:  # ağ hatası kapaksız devam etmeli
                logger.warning("Kapak bulunamadı (%s): %s", b.baslik, exc)

    async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "SahafDemo/0.1"}) as client:
        try:
            await asyncio.wait_for(asyncio.gather(*(one(client, b) for b in books)), timeout)
        except asyncio.TimeoutError:
            logger.warning("Kapak araması zaman aşımı; bulunanlarla devam ediliyor")

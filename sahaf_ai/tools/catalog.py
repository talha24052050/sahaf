"""Kitap kataloğu araçları: Google Books ve Open Library araması, ISBN doğrulama."""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from typing import Any

import httpx

from sahaf_ai.models import BookCandidate

logger = logging.getLogger(__name__)

GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
OPEN_LIBRARY_SEARCH_URL = "https://openlibrary.org/search.json"
OPEN_LIBRARY_ISBN_URL = "https://openlibrary.org/isbn/{isbn}.json"
TIMEOUT_SECONDS = 10.0
USER_AGENT = "sahaf-ai/0.1"


# --------------------------------------------------------------------------- ISBN


def _clean_isbn(value: str) -> str:
    return re.sub(r"[\s\-]", "", value or "").upper()


def _isbn10_valid(s: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", s):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s))
    return total % 11 == 0


def _isbn13_valid(s: str) -> bool:
    if not re.fullmatch(r"\d{13}", s):
        return False
    total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s[:12]))
    return (10 - total % 10) % 10 == int(s[12])


def _isbn10_to_13(s: str) -> str:
    body = "978" + s[:9]
    total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(body))
    return body + str((10 - total % 10) % 10)


def normalize_isbn(value: str) -> str | None:
    """ISBN'i doğrular ve ISBN-13'e çevirir; tire/boşlukları atar. Geçersizse None."""
    s = _clean_isbn(value)
    if _isbn13_valid(s):
        return s
    if _isbn10_valid(s):
        return _isbn10_to_13(s)
    return None


def _best_isbn(values: list[str]) -> str | None:
    """Önce geçerli ISBN-13, yoksa ISBN-10'dan çevrilmiş ilk geçerli değer."""
    cleaned = [_clean_isbn(v) for v in values]
    for c in cleaned:
        if _isbn13_valid(c):
            return c
    for c in cleaned:
        if _isbn10_valid(c):
            return _isbn10_to_13(c)
    return None


# ----------------------------------------------------------------------- Normalizasyon


def _parse_year(value: Any) -> int | None:
    m = re.match(r"\s*(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


def _fold(text: str) -> str:
    text = text.replace("İ", "i").replace("I", "ı").lower()
    text = text.replace("ı", "i")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _dedupe_key(c: BookCandidate) -> str:
    first = c.authors[0] if c.authors else ""
    return f"{_fold(c.title)}|{_fold(first)}"


def _google_item_to_candidate(item: dict[str, Any]) -> BookCandidate | None:
    info = item.get("volumeInfo") or {}
    title = info.get("title")
    if not title:
        return None
    if info.get("subtitle"):
        title = f"{title}: {info['subtitle']}"
    ids = info.get("industryIdentifiers") or []
    isbn13 = [i.get("identifier", "") for i in ids if i.get("type") == "ISBN_13"]
    isbn10 = [i.get("identifier", "") for i in ids if i.get("type") == "ISBN_10"]
    return BookCandidate(
        title=title,
        authors=list(info.get("authors") or []),
        publisher=info.get("publisher"),
        year=_parse_year(info.get("publishedDate")),
        isbn=_best_isbn(isbn13 + isbn10),
        language=info.get("language"),
        source="google_books",
        source_id=item.get("id"),
    )


def _ol_doc_to_candidate(doc: dict[str, Any]) -> BookCandidate | None:
    title = doc.get("title")
    if not title:
        return None
    publishers = doc.get("publisher") or []
    languages = doc.get("language") or []
    return BookCandidate(
        title=title,
        authors=list(doc.get("author_name") or []),
        publisher=publishers[0] if publishers else None,
        year=_parse_year(doc.get("first_publish_year")),
        isbn=_best_isbn(list(doc.get("isbn") or [])),
        language=languages[0] if languages else None,
        source="open_library",
        source_id=doc.get("key"),
    )


def _dedupe(candidates: list[BookCandidate]) -> list[BookCandidate]:
    seen_isbn: set[str] = set()
    seen_key: set[str] = set()
    result: list[BookCandidate] = []
    for c in candidates:
        key = _dedupe_key(c)
        if c.isbn and c.isbn in seen_isbn:
            continue
        if key in seen_key:
            continue
        if c.isbn:
            seen_isbn.add(c.isbn)
        seen_key.add(key)
        result.append(c)
    return result


# ----------------------------------------------------------------------------- HTTP


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT})


_HEADERS = {"User-Agent": USER_AGENT}


async def _get_json(client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None) -> Any:
    resp = await client.get(url, params=params, headers=_HEADERS, timeout=TIMEOUT_SECONDS)
    resp.raise_for_status()
    return resp.json()


async def _search_google(
    client: httpx.AsyncClient, title: str, author: str | None, limit: int, api_key: str | None
) -> list[BookCandidate]:
    q = f'intitle:"{title}"'
    if author:
        q += f' inauthor:"{author}"'
    params: dict[str, Any] = {"q": q, "maxResults": limit}
    if api_key:
        params["key"] = api_key
    data = await _get_json(client, GOOGLE_BOOKS_URL, params)
    out = [_google_item_to_candidate(i) for i in data.get("items") or []]
    return [c for c in out if c]


async def _search_open_library(
    client: httpx.AsyncClient, title: str, author: str | None, limit: int
) -> list[BookCandidate]:
    params: dict[str, Any] = {
        "title": title,
        "limit": limit,
        "fields": "key,title,author_name,publisher,first_publish_year,isbn,language",
    }
    if author:
        params["author"] = author
    data = await _get_json(client, OPEN_LIBRARY_SEARCH_URL, params)
    out = [_ol_doc_to_candidate(d) for d in data.get("docs") or []]
    return [c for c in out if c]


async def search_books(
    title: str,
    author: str | None = None,
    publisher: str | None = None,
    *,
    client: httpx.AsyncClient | None = None,
    google_api_key: str | None = None,
    limit: int = 5,
) -> list[BookCandidate]:
    """Google Books ve Open Library'de paralel arama yapar; tekilleştirilmiş adayları döner.

    `publisher` verilirse yayınevi eşleşen adaylar öne alınır. Bir kaynak hata verirse
    o kaynak atlanır (log'lanır).
    """
    own = client is None
    http = client or _new_client()
    try:
        results = await asyncio.gather(
            _search_google(http, title, author, limit, google_api_key),
            _search_open_library(http, title, author, limit),
            return_exceptions=True,
        )
    finally:
        if own:
            await http.aclose()
    candidates: list[BookCandidate] = []
    for name, res in zip(("Google Books", "Open Library"), results):
        if isinstance(res, BaseException):
            logger.warning("%s araması başarısız: %s", name, res)
            continue
        candidates.extend(res)
    deduped = _dedupe(candidates)
    if publisher:
        pub = _fold(publisher)
        deduped.sort(key=lambda c: 0 if c.publisher and pub in _fold(c.publisher) else 1)
    return deduped


async def lookup_isbn(
    isbn: str,
    *,
    client: httpx.AsyncClient | None = None,
    google_api_key: str | None = None,
) -> BookCandidate | None:
    """ISBN ile kitabı arar: önce Google Books, sonra Open Library. Bulunamazsa None."""
    norm = normalize_isbn(isbn)
    if norm is None:
        return None
    own = client is None
    http = client or _new_client()
    try:
        try:
            params: dict[str, Any] = {"q": f"isbn:{norm}", "maxResults": 1}
            if google_api_key:
                params["key"] = google_api_key
            data = await _get_json(http, GOOGLE_BOOKS_URL, params)
            for item in data.get("items") or []:
                cand = _google_item_to_candidate(item)
                if cand:
                    cand.isbn = cand.isbn or norm
                    return cand
        except httpx.HTTPError as exc:
            logger.warning("Google Books ISBN sorgusu başarısız: %s", exc)

        try:
            resp = await http.get(
                OPEN_LIBRARY_ISBN_URL.format(isbn=norm), headers=_HEADERS, timeout=TIMEOUT_SECONDS,
                follow_redirects=True,
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("Open Library ISBN sorgusu başarısız: %s", exc)
            return None
        title = data.get("title")
        if not title:
            return None
        publishers = data.get("publishers") or []
        langs = data.get("languages") or []
        lang = None
        if langs and isinstance(langs[0], dict):
            lang = str(langs[0].get("key", "")).rsplit("/", 1)[-1] or None
        return BookCandidate(
            title=title,
            authors=[],
            publisher=publishers[0] if publishers else None,
            year=_parse_year(data.get("publish_date")) if data.get("publish_date") else None,
            isbn=norm,
            language=lang,
            source="open_library",
            source_id=data.get("key"),
        )
    finally:
        if own:
            await http.aclose()

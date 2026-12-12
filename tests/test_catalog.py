from __future__ import annotations

import httpx
import pytest

from sahaf_ai.tools.catalog import lookup_isbn, normalize_isbn, search_books

GOOGLE = {
    "items": [
        {
            "id": "g1",
            "volumeInfo": {
                "title": "Tutunamayanlar",
                "authors": ["Oğuz Atay"],
                "publisher": "İletişim",
                "publishedDate": "2003-05-01",
                "language": "tr",
                "industryIdentifiers": [
                    {"type": "ISBN_10", "identifier": "9754700117"},
                    {"type": "ISBN_13", "identifier": "9789754700114"},
                ],
            },
        }
    ]
}
OL = {
    "docs": [
        {
            "key": "/works/OL1W",
            "title": "Tutunamayanlar",
            "author_name": ["Oğuz Atay"],
            "publisher": ["İletişim"],
            "first_publish_year": 1971,
            "isbn": ["bad", "9754700117"],
            "language": ["tur"],
        },
        {
            "key": "/works/OL2W",
            "title": "Tehlikeli Oyunlar",
            "author_name": ["Oğuz Atay"],
            "first_publish_year": 1973,
        },
    ]
}


def make_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_normalize_isbn():
    assert normalize_isbn("978-975-470-011-4") == "9789754700114"
    assert normalize_isbn("975 470 011 7") == "9789754700114"
    assert normalize_isbn("9789754700115") is None
    assert normalize_isbn("0-8044-2957-X") == "9780804429573"
    assert normalize_isbn("abc") is None


async def test_search_dedupes_google_first():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if "googleapis" in req.url.host:
            assert req.headers["user-agent"] == "sahaf-ai/0.1"
            assert req.url.params["key"] == "K"
            return httpx.Response(200, json=GOOGLE)
        return httpx.Response(200, json=OL)

    async with make_client(handler) as c:
        res = await search_books("Tutunamayanlar", "Oğuz Atay", client=c, google_api_key="K")
    assert [r.title for r in res] == ["Tutunamayanlar", "Tehlikeli Oyunlar"]
    assert res[0].source == "google_books"
    assert res[0].isbn == "9789754700114"
    assert res[0].year == 2003
    assert res[1].source == "open_library"
    assert len(seen) == 2


async def test_search_dedupes_by_title_author_without_isbn():
    g = {"items": [{"id": "x", "volumeInfo": {"title": "Şu Çılgın Türkler", "authors": ["Turgut Özakman"]}}]}
    o = {"docs": [{"key": "k", "title": "SU CILGIN TURKLER", "author_name": ["turgut ozakman"]}]}

    def handler(req):
        return httpx.Response(200, json=g if "googleapis" in req.url.host else o)

    async with make_client(handler) as c:
        res = await search_books("Şu Çılgın Türkler", client=c)
    assert len(res) == 1


async def test_search_one_source_fails():
    def handler(req):
        if "googleapis" in req.url.host:
            return httpx.Response(500)
        return httpx.Response(200, json=OL)

    async with make_client(handler) as c:
        res = await search_books("x", client=c)
    assert {r.source for r in res} == {"open_library"}


async def test_search_all_fail_returns_empty():
    def handler(req):
        raise httpx.ConnectError("down")

    async with make_client(handler) as c:
        assert await search_books("x", client=c) == []


async def test_lookup_isbn_google():
    def handler(req):
        assert req.url.params["q"] == "isbn:9789754700114"
        return httpx.Response(200, json=GOOGLE)

    async with make_client(handler) as c:
        cand = await lookup_isbn("975-470-011-7", client=c)
    assert cand and cand.title == "Tutunamayanlar"


async def test_lookup_isbn_fallback_open_library_and_404():
    def handler(req):
        if "googleapis" in req.url.host:
            return httpx.Response(200, json={"totalItems": 0})
        if req.url.path.endswith("9789754700114.json"):
            return httpx.Response(200, json={"title": "Tutunamayanlar", "publishers": ["İletişim"],
                                             "publish_date": "2003", "key": "/books/OL1M"})
        return httpx.Response(404)

    async with make_client(handler) as c:
        cand = await lookup_isbn("9789754700114", client=c)
        assert cand and cand.source == "open_library" and cand.year == 2003
        assert await lookup_isbn("9780804429573", client=c) is None
        assert await lookup_isbn("invalid", client=c) is None


async def test_google_query_uses_spaces_and_quotes():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        if "googleapis" in req.url.host:
            seen.append(req.url.params["q"])
            return httpx.Response(200, json=GOOGLE)
        return httpx.Response(200, json={"docs": []})

    async with make_client(handler) as c:
        await search_books("Tutunamayanlar", "Oğuz Atay", client=c)
    assert seen == ['intitle:"Tutunamayanlar" inauthor:"Oğuz Atay"']
    assert "+" not in seen[0]

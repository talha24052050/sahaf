"""Hızlı yol testleri: vision ayrıştırma, baskı seçenekleri, sohbet akışı, Twilio uç noktası."""

from __future__ import annotations

import importlib

import pytest

from sahaf_ai.fastpath import editions
from sahaf_ai.fastpath.conversation import Conversation
from sahaf_ai.fastpath.store import Store
from sahaf_ai.fastpath.vision import SpineRead, parse_response
from sahaf_ai.models import BookCandidate


def cand(title, pub, year, isbn=None):
    return BookCandidate(title=title, authors=["Sabahattin Ali"], publisher=pub, year=year, isbn=isbn, source="google_books")


def test_parse_response_extracts_json():
    text = 'İşte liste:\n[{"baslik": "Kürk Mantolu Madonna", "yazar": "Sabahattin Ali", "guven": 0.92}, {"baslik": ""}]'
    out = parse_response(text)
    assert len(out) == 1 and out[0].baslik == "Kürk Mantolu Madonna" and out[0].guven == pytest.approx(0.92)
    assert parse_response("bozuk") == []


def test_edition_options_dedupes_and_filters_publisher():
    cands = [cand("KMM", "YKY", 2015, "1"), cand("KMM", "YKY", 2015, "2"), cand("KMM", "YKY", 2018, "3"), cand("KMM", "Can", 2020, "4")]
    opts = editions.edition_options(cands, SpineRead("KMM", yayinevi="YKY"))
    assert [(c.publisher, c.year) for c in opts] == [("YKY", 2015), ("YKY", 2018)]


async def test_resolve_single_and_multiple():
    async def one(*a):
        return [cand("İçimizdeki Şeytan", "YKY", 2010, "9789750800000")]

    async def many(*a):
        return [cand("KMM", "YKY", 2015), cand("KMM", "YKY", 2018)]

    b1 = await editions.resolve(SpineRead("içimizdeki şeytan"), search=one)
    assert b1.katalogda and b1.isbn == "9789750800000" and not b1.needs_choice
    b2 = await editions.resolve(SpineRead("KMM"), search=many)
    assert b2.needs_choice and len(b2.options) == 2


@pytest.fixture
def convo(tmp_path):
    async def reader(image, media_type):
        return [SpineRead("Kürk Mantolu Madonna", "Sabahattin Ali", guven=0.9), SpineRead("Tutunamayanlar", "Oğuz Atay", guven=0.4)]

    async def search(title, author=None, publisher=None):
        if title.startswith("Kürk"):
            return [cand(title, "YKY", 2015, "9789753638029"), cand(title, "YKY", 2019, "9789753638036")]
        return []

    async def resolver(reads):
        return await editions.resolve_all(reads, search=search)

    return Conversation(Store(tmp_path / "m.db"), tmp_path / "exp", "https://demo.test", "Demo Sahaf", reader=reader, resolver=resolver)


async def test_full_flow(convo):
    outs = await convo.on_image("whatsapp:+90", b"img", "image/jpeg")
    assert "2 kitap" in outs[0].text and "Birden fazla baskı" in outs[1].text

    outs = await convo.on_text("whatsapp:+90", "9")
    assert "arasında bir numara" in outs[0].text

    outs = await convo.on_text("whatsapp:+90", "2")
    summary = outs[0]
    assert "Liste hazır" in summary.text and "2019" in summary.text and "emin değilim" in summary.text
    assert summary.media_url.startswith("https://demo.test/exports/") and summary.media_url.endswith(".csv")

    outs = await convo.on_text("whatsapp:+90", "çıkar 2")
    assert "Tutunamayanlar" in outs[0].text

    outs = await convo.on_text("whatsapp:+90", "evet")
    assert "1 kitap mağazaya eklendi" in outs[0].text
    rows = convo.store.list()
    assert len(rows) == 1 and rows[0]["isbn"] == "9789753638036"

    # aynı kitap tekrar gelirse atlanır
    await convo.on_image("whatsapp:+90", b"img", "image/jpeg")
    await convo.on_text("whatsapp:+90", "2")
    outs = await convo.on_text("whatsapp:+90", "evet")
    assert "zaten mağazadaydı" in outs[0].text


async def test_no_books_and_help(convo):
    async def empty(*a):
        return []

    convo.reader = empty
    outs = await convo.on_image("x", b"", "image/jpeg")
    assert "bulamadım" in outs[0].text
    outs = await convo.on_text("x", "merhaba")
    assert "fotoğrafını" in outs[0].text


def test_twilio_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("SAHAF_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "secret")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://demo.test")
    monkeypatch.delenv("SAHAF_DEV_INSECURE_WEBHOOK", raising=False)
    mod = importlib.reload(importlib.import_module("sahaf_ai.channels.twilio_app"))
    handled = []

    async def fake_handle(sender, params):
        handled.append((sender, params))

    monkeypatch.setattr(mod, "handle", fake_handle)
    client = TestClient(mod.app)
    params = {"From": "whatsapp:+905551112233", "Body": "merhaba", "NumMedia": "0"}

    assert client.post("/twilio/whatsapp", data=params, headers={"X-Twilio-Signature": "yanlis"}).status_code == 403

    sig = mod.twilio_signature("https://demo.test/twilio/whatsapp", params, "secret")
    r = client.post("/twilio/whatsapp", data=params, headers={"X-Twilio-Signature": sig})
    assert r.status_code == 200 and "<Response>" in r.text
    assert handled and handled[0][0] == "whatsapp:+905551112233"

    assert client.get("/magaza").status_code == 200
    assert client.get("/api/kitaplar").json() == []
    assert client.get("/exports/../x.csv").status_code == 404


def test_split_body():
    from sahaf_ai.channels.twilio_app import split_body

    text = "\n".join(f"satır {i} " + "x" * 50 for i in range(100))
    chunks = split_body(text, 500)
    assert all(len(c) <= 500 for c in chunks) and "\n".join(chunks) == text

"""Hızlı yol testleri: vision ayrıştırma, baskı seçenekleri, sohbet akışı, Twilio uç noktası."""

from __future__ import annotations

import asyncio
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
    assert "tam okuyamadım" in outs[0].text and "Tutunamayanlar" in outs[0].text
    outs = await convo.on_text("whatsapp:+90", "evet")
    summary = outs[0]
    assert "Liste hazır" in summary.text and "2019" in summary.text and "emin değilim" not in summary.text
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
    await convo.on_text("whatsapp:+90", "çıkar")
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


async def test_telegram_bot_flow(convo, tmp_path):
    import json

    import httpx

    from sahaf_ai.channels.telegram_bot import TelegramBot

    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "photos/a.jpg"}})
        if "/file/bot" in url:
            return httpx.Response(200, content=b"jpegbytes")
        if url.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 7, "message": {"chat": {"id": 42}, "text": "merhaba"}}]})
        sent.append((url.rsplit("/", 1)[-1], request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = TelegramBot("TOKEN", convo, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await bot.handle({"chat": {"id": 42}, "photo": [{"file_id": "small"}, {"file_id": "big"}]})
    names = [n for n, _ in sent]
    assert names.count("sendMessage") >= 2  # "aldım" + okundu/baskı sorusu
    await bot.handle({"chat": {"id": 42}, "text": "2"})
    await bot.handle({"chat": {"id": 42}, "text": "evet"})  # düşük güvenli okuma teyidi
    assert "sendDocument" in [n for n, _ in sent]  # özetle birlikte CSV gider
    assert all(b"*" not in body for n, body in sent if n == "sendMessage")

    assert await bot.poll_once(timeout=0) == 1 and bot.offset == 8
    await asyncio.sleep(0)

    blocked = TelegramBot("TOKEN", convo, allowed={"1"}, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    before = len(sent)
    await blocked.handle({"chat": {"id": 42}, "text": "x"})
    assert len(sent) == before


async def test_read_shelf_uses_agent_sdk_without_key(monkeypatch):
    from sahaf_ai.fastpath import vision

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    async def fake(image, media_type):
        return [vision.SpineRead("X")]

    monkeypatch.setattr(vision, "read_shelf_agent_sdk", fake)
    assert (await vision.read_shelf(b"i"))[0].baslik == "X"


async def test_catalog_off_low_confidence_correction(tmp_path, monkeypatch):
    monkeypatch.delenv("SAHAF_CATALOG", raising=False)

    async def reader(image, media_type):
        return [SpineRead("Kürk Mantolu Madonna", "Sabahattin Ali", guven=0.95), SpineRead("Tutnamaylr", "", guven=0.3)]

    c = Conversation(Store(tmp_path / "m.db"), tmp_path / "e", "https://d.t", "S", reader=reader)
    outs = await c.on_image("u", b"i", "image/jpeg")
    assert "2 kitap" in outs[0].text and "2. kitabı tam okuyamadım" in outs[1].text  # katalog sorusu yok
    outs = await c.on_text("u", "Tutunamayanlar - Oğuz Atay")
    assert "Liste hazır" in outs[0].text and "*Tutunamayanlar* — Oğuz Atay" in outs[0].text
    outs = await c.on_text("u", "evet")
    assert "2 kitap mağazaya eklendi" in outs[0].text


# ---------------------------------------------------------------------------
# Büyük telefon fotoğrafı: Agent SDK 1 MB arabelleğini aşmasın diye küçültülür
# ---------------------------------------------------------------------------

def _jpeg(w, h):
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (w, h), (120, 80, 40)).save(buf, "JPEG")
    return buf.getvalue()


def test_shrink_image_downscales_large_photo():
    from io import BytesIO

    from PIL import Image

    from sahaf_ai.fastpath.vision import MAX_SIDE, shrink_image

    out, mt = shrink_image(_jpeg(4032, 3024), "image/jpeg")
    assert mt == "image/jpeg"
    with Image.open(BytesIO(out)) as im:
        assert max(im.size) == MAX_SIDE


def test_shrink_image_keeps_small_and_invalid():
    from sahaf_ai.fastpath.vision import shrink_image

    small = _jpeg(800, 600)
    assert shrink_image(small, "image/jpeg") == (small, "image/jpeg")
    assert shrink_image(b"not an image", "image/png") == (b"not an image", "image/png")


# ---------------------------------------------------------------------------
# Kapak resimleri (Open Library) — testlerde ağ çağrısı yapılmaz
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _no_cover_network(monkeypatch):
    monkeypatch.setenv("SAHAF_COVERS", "0")


async def test_attach_covers_sets_url_and_survives_errors(monkeypatch):
    monkeypatch.setenv("SAHAF_COVERS", "1")
    books = [editions.Book(baslik="Huzur", yazar="Tanpınar"), editions.Book(baslik="Bozuk")]

    async def finder(client, baslik, yazar="", yayinevi=""):
        if baslik == "Bozuk":
            raise RuntimeError("ağ hatası")
        return "https://covers.openlibrary.org/b/id/1-M.jpg"

    await editions.attach_covers(books, finder=finder)
    assert books[0].kapak == "https://covers.openlibrary.org/b/id/1-M.jpg"
    assert books[1].kapak is None


async def test_attach_covers_disabled_by_env(monkeypatch):
    books = [editions.Book(baslik="Huzur")]

    async def finder(*a, **k):
        raise AssertionError("çağrılmamalı")

    await editions.attach_covers(books, finder=finder)
    assert books[0].kapak is None


def test_store_saves_cover(tmp_path):
    st = Store(tmp_path / "m.db")
    st.add_many("S", [editions.Book(baslik="Huzur", kapak="https://x/1.jpg")])
    assert st.list()[0]["kapak"] == "https://x/1.jpg"


def test_publisher_matches():
    assert editions.publisher_matches("Türkiye İş Bankası Kültür Yayınları", ["İş Bankası Kültür Yayınları"])
    assert editions.publisher_matches("YKY", ["Yapı Kredi Yayınları"])
    assert editions.publisher_matches("İletişim", ["Iletişim"])
    assert not editions.publisher_matches("Türkiye İş Bankası Kültür Yayınları", ["Maynard, Merrill & Co."])
    assert not editions.publisher_matches("", ["Can Yayınları"])


async def test_openlibrary_cover_skips_wrong_publisher():
    class R:
        def __init__(self, d): self.d = d
        def raise_for_status(self): pass
        def json(self): return self.d

    class C:
        async def get(self, url, params=None):
            if url.endswith("search.json"):
                return R({"docs": [{"key": "/works/OL1W"}]})
            return R({"entries": [
                {"publishers": ["Maynard, Merrill & Co."], "covers": [111]},
                {"publishers": ["İş Bankası Kültür Yayınları"], "covers": [222]},
            ]})

    url = await editions._openlibrary_cover(C(), "Silas Marner", "George Eliot", "Türkiye İş Bankası Kültür Yayınları")
    assert url.endswith("/222-M.jpg")
    assert await editions._openlibrary_cover(C(), "Silas Marner", "", "Dodo Press") is None


def test_cover_route_serves_only_local_jpgs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from sahaf_ai.channels import twilio_app

    monkeypatch.setattr(twilio_app, "COVER_DIR", tmp_path)
    (tmp_path / "huzur.jpg").write_bytes(b"\xff\xd8jpeg")
    c = TestClient(twilio_app.app)
    r = c.get("/kapaklar/huzur.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert c.get("/kapaklar/yok.jpg").status_code == 404
    assert c.get("/kapaklar/..%2F.env").status_code == 404


# ---------------------------------------------------------------------------
# Telegram: geçici bağlantı hataları fotoğraf işlemeyi düşürmemeli
# ---------------------------------------------------------------------------

async def test_telegram_retries_connect_errors(monkeypatch):
    import httpx

    from sahaf_ai.channels import telegram_bot

    monkeypatch.setattr(telegram_bot, "RETRY_DELAY", 0)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("tls")
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = telegram_bot.TelegramBot("t", conversation=None, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await bot.call("sendMessage", data={"chat_id": "1", "text": "x"}))["ok"]
    assert calls["n"] == 3


async def test_telegram_photo_survives_failed_ack(monkeypatch):
    import httpx

    from sahaf_ai.channels import telegram_bot
    from sahaf_ai.fastpath.conversation import Out

    monkeypatch.setattr(telegram_bot, "RETRY_DELAY", 0)
    sent = []

    def handler(request):
        if request.url.path.endswith("/sendMessage"):
            body = request.content.decode()
            if "okuyorum" in httpx.QueryParams(body).get("text", ""):
                raise httpx.ConnectError("tls")  # bilgi mesajı hep düşsün
            sent.append(httpx.QueryParams(body)["text"])
            return httpx.Response(200, json={"ok": True, "result": {}})
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "p.jpg"}})
        return httpx.Response(200, content=b"img")

    class Conv:
        async def on_image(self, chat, image, mt):
            return [Out("📖 3 kitap okudum.")]

    bot = telegram_bot.TelegramBot("t", Conv(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await bot.handle({"chat": {"id": 1}, "photo": [{"file_id": "f"}]})
    assert sent == ["📖 3 kitap okudum."]


# ---------------------------------------------------------------------------
# Fiyat araştırması (web araması) — SDK taklit edilir, ağ yok
# ---------------------------------------------------------------------------

from sahaf_ai.fastpath import prices as _prices


def _fake_result(text):
    from claude_agent_sdk import ResultMessage

    return ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s", result=text)


def test_parse_price_validates():
    r = _prices.parse_price('Sonuç: {"yeni_fiyat_try": 220, "onerilen_try": 120, "kaynak_ad": "İş Kültür", "kaynak_url": "https://www.iskultur.com.tr/x"}')
    assert (r.onerilen_try, r.yeni_fiyat_try, r.kaynak_url) == (120.0, 220.0, "https://www.iskultur.com.tr/x")
    assert _prices.parse_price('{"yeni_fiyat_try": null}') is None
    assert _prices.parse_price('{"yeni_fiyat_try": 999999}') is None
    assert _prices.parse_price("bulamadım") is None
    r = _prices.parse_price('{"yeni_fiyat_try": 100, "kaynak_url": "https://www.nadirkitap.com/a"}')
    assert r.onerilen_try == 55 and r.kaynak_url == ""  # öneri hesaplandı, engelli kaynak atıldı
    assert _prices.parse_price('{"yeni_fiyat_try": 100, "kaynak_url": "javascript:alert(1)"}').kaynak_url == ""


async def test_research_price_uses_only_websearch():
    seen = {}

    async def fake_query(*, prompt, options):
        seen["o"], seen["p"] = options, prompt
        yield _fake_result('{"yeni_fiyat_try": 200, "onerilen_try": 110, "kaynak_ad": "D&R", "kaynak_url": "https://www.dr.com.tr/x"}')

    r = await _prices.research_price("Huzur", "Tanpınar", "YKY", sdk_query=fake_query)
    assert r.onerilen_try == 110
    o = seen["o"]
    assert o.tools == ["WebSearch"] and o.allowed_tools == ["WebSearch"] and o.setting_sources == []
    assert "nadirkitap.com" in seen["p"] and "Huzur" in seen["p"]


async def test_price_worker_fills_store(tmp_path):
    st = Store(tmp_path / "m.db")
    st.add_many("S", [editions.Book(baslik="Huzur"), editions.Book(baslik="Bulunmaz"), editions.Book(baslik="Bozuk")])

    async def research(baslik, yazar, yayinevi):
        if baslik == "Bozuk":
            raise RuntimeError("ağ")
        return _prices.PriceResult(85, 160, "Kitapyurdu", "https://www.kitapyurdu.com/x") if baslik == "Huzur" else None

    await _prices.price_worker(st, research=research, idle=0, once=True)
    rows = {r["baslik"]: r for r in st.list()}
    assert rows["Huzur"]["fiyat"] == 85 and rows["Huzur"]["fiyat_durum"] == "ok"
    # bulunamayan ve iki kez hata veren kitap da fiyatsız kalmaz: tahmini fiyat
    for t in ("Bulunmaz", "Bozuk"):
        assert rows[t]["fiyat_durum"] == "ok" and rows[t]["fiyat"] > 0 and rows[t]["fiyat_kaynak"] == "Tahmini"
        assert rows[t]["fiyat_yeni"] is None


async def test_price_worker_retries_without_publisher(tmp_path):
    st = Store(tmp_path / "m.db")
    st.add_many("S", [editions.Book(baslik="Huzur", yayinevi="Nadir Yayınevi")])
    calls = []

    async def research(baslik, yazar, yayinevi):
        calls.append(yayinevi)
        return _prices.PriceResult(90, 170, "D&R", "") if not yayinevi else None

    await _prices.price_worker(st, research=research, idle=0, once=True)
    assert calls == ["Nadir Yayınevi", ""]
    assert st.list()[0]["fiyat"] == 90


def test_local_cover_matches_title(tmp_path):
    (tmp_path / "eugenie-grandet.jpg").write_bytes(b"x")
    (tmp_path / "vadideki-zambak.jpg").write_bytes(b"x")
    assert editions.local_cover("Eugénie Grandet", tmp_path) == "/kapaklar/eugenie-grandet.jpg"
    assert editions.local_cover("EUGENIE GRANDET (Roman)", tmp_path) == "/kapaklar/eugenie-grandet.jpg"
    assert editions.local_cover("Zambak", tmp_path) is None  # kısmi başka kitaba kapak vermez
    assert editions.local_cover("Huzur", tmp_path) is None


async def test_attach_covers_prefers_local(tmp_path, monkeypatch):
    (tmp_path / "kapaklar").mkdir()
    (tmp_path / "kapaklar" / "pierrette.jpg").write_bytes(b"x")
    monkeypatch.setenv("SAHAF_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAHAF_COVERS", "1")
    asked = []

    async def finder(client, baslik, yazar, yayinevi):
        asked.append(baslik)
        return None

    books = [editions.Book(baslik="Pierrette"), editions.Book(baslik="Huzur")]
    await editions.attach_covers(books, finder=finder)
    assert books[0].kapak == "/kapaklar/pierrette.jpg" and asked == ["Huzur"]


def test_publisher_series_words_do_not_match():
    assert not editions.publisher_matches("İş Bankası Kültür Yayınları (Hasan Âli Yücel Klasikler Dizisi)", ["Can Klasikler Dizisi"])
    assert editions.publisher_matches("İş Bankası Kültür Yayınları (Hasan Âli Yücel Klasikler Dizisi)", ["Türkiye İş Bankası Kültür Yayınları"])

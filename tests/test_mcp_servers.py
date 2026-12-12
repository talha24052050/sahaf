from __future__ import annotations

import json

import httpx
import pytest

from sahaf_ai.config import Settings
from sahaf_ai.tools.inventory import Inventory
from sahaf_ai.mcp_servers import (
    SERVER_TOOLS,
    allowed_tool_names,
    build_mcp_servers,
    build_tool_registry,
    tool_name,
)


@pytest.fixture
def settings(tmp_path) -> Settings:
    d = tmp_path / "data"
    return Settings(data_dir=d, db_path=d / "sahaf.db", media_dir=d / "media", export_dir=d / "exports")


@pytest.fixture
def reg(settings):
    settings.ensure_dirs()
    return build_tool_registry(settings, allowed_dirs=[settings.data_dir.parent])


def payload(result: dict):
    return json.loads(result["content"][0]["text"])


def test_names():
    assert tool_name("katalog", "search_books") == "mcp__katalog__search_books"
    names = allowed_tool_names()
    assert len(names) == sum(len(v) for v in SERVER_TOOLS.values()) == 13
    assert allowed_tool_names(["piyasa"]) == ["mcp__piyasa__suggest_price"]
    with pytest.raises(KeyError):
        allowed_tool_names(["yok"])


def test_build_servers(settings):
    servers = build_mcp_servers(settings)
    assert set(servers) == set(SERVER_TOOLS)
    assert servers["katalog"]["type"] == "sdk"


def test_registry_complete(reg):
    assert set(reg) == set(allowed_tool_names())
    for t in reg.values():
        assert t.input_schema["type"] == "object" and t.description


async def test_suggest_price(reg):
    out = await reg["mcp__piyasa__suggest_price"].handler({"year": 1950, "condition": "İyi"})
    assert "is_error" not in out
    assert payload(out)["amount_try"] > 60


async def test_inventory_and_listing_flow(reg, settings):
    price = payload(await reg["mcp__piyasa__suggest_price"].handler({"year": 1970}))
    record = {"index": 0, "title": "Tutunamayanlar", "author": "Oğuz Atay", "confidence": 0.9,
              "status": "ready", "price": price}
    added = payload(await reg["mcp__envanter__add_book"].handler(
        {"record": record, "shop_id": "s1", "shelf": "A1"}))
    sku = added["sku"]
    assert sku.startswith("SHF-A1-")
    dup = payload(await reg["mcp__envanter__find_duplicate"].handler(
        {"title": "Tutunamayanlar", "author": "Oğuz Atay", "shop_id": "s1"}))
    assert dup is not None
    reg = build_tool_registry(settings, approved_skus=[sku])
    listing = payload(await reg["mcp__nadirkitap__build_listing"].handler({"sku": sku}))
    assert listing["price_try"] == price["amount_try"]
    pub = payload(await reg["mcp__nadirkitap__publish_listings"].handler(
        {"skus": [sku], "batch_name": "t1"}))
    assert pub[0]["status"] == "exported"
    assert (settings.export_dir / "t1.csv").exists()
    books = payload(await reg["mcp__envanter__list_books"].handler({"status": "published"}))
    assert [b["sku"] for b in books] == [sku]


async def test_errors_are_is_error(reg):
    out = await reg["mcp__nadirkitap__build_listing"].handler({"sku": "YOK"})
    assert out["is_error"] is True and "YOK" in out["content"][0]["text"]
    out = await reg["mcp__goruntu__image_info"].handler({"image_path": "/nonexistent/x.jpg"})
    assert out["is_error"] is True


async def test_catalog_via_mock_http(settings):
    def handler(req: httpx.Request):
        if "googleapis" in req.url.host:
            return httpx.Response(200, json={"items": [{"id": "1", "volumeInfo": {"title": "Kürk Mantolu Madonna",
                                                                                  "authors": ["Sabahattin Ali"]}}]})
        return httpx.Response(200, json={"docs": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        reg = build_tool_registry(settings, http_client=c)
        out = await reg["mcp__katalog__search_books"].handler({"title": "Kürk Mantolu Madonna"})
    assert payload(out)[0]["title"] == "Kürk Mantolu Madonna"


async def test_whatsapp_console(settings):
    reg = build_tool_registry(settings, allowed_recipient="+90555")
    out = payload(await reg["mcp__whatsapp__send_message"].handler({"to": "90555", "text": "hi"}))
    assert out["status"] == "console"


async def test_store_image_and_crop(reg, settings, tmp_path):
    from PIL import Image
    src = tmp_path / "shelf.jpg"
    Image.new("RGB", (200, 100), "red").save(src)
    stored = payload(await reg["mcp__medya__store_image"].handler({"src_path": str(src), "shop_id": "s1"}))
    assert stored["media_id"]
    info = payload(await reg["mcp__goruntu__image_info"].handler({"image_path": str(src)}))
    assert info["width"] == 200
    crops = payload(await reg["mcp__goruntu__crop_spines"].handler(
        {"image_path": str(src), "boxes": [{"index": 0, "x": 0, "y": 0, "w": 0.5, "h": 1}]}))
    assert crops[0]["crop_path"].startswith(str(settings.media_dir / "crops"))


# ---------------------------------------------------------------- güvenlik kapıları

async def _seed(reg, title="Huzur", status="ready", shop="s1", sku=None, **extra):
    price = payload(await reg["mcp__piyasa__suggest_price"].handler({"year": 1970}))
    record = {"index": 0, "title": title, "confidence": 0.9, "status": status, "price": price, **extra}
    if sku:
        record["sku"] = sku
    return payload(await reg["mcp__envanter__add_book"].handler({"record": record, "shop_id": shop}))["sku"]


async def test_publish_refused_when_no_approved_set(reg):
    sku = await _seed(reg)
    out = await reg["mcp__nadirkitap__publish_listings"].handler({"skus": [sku], "batch_name": "b"})
    assert out["is_error"] is True


async def test_publish_rejects_unapproved_and_not_ready(settings):
    seed = build_tool_registry(settings)
    ok = await _seed(seed, "Ready Kitap")
    other = await _seed(seed, "Başka Kitap")
    review = await _seed(seed, "İncelenecek", status="needs_review")
    reg = build_tool_registry(settings, approved_skus=[ok, review])

    out = await reg["mcp__nadirkitap__publish_listings"].handler(
        {"skus": [ok, other, review], "batch_name": "bad"})
    assert out["is_error"] is True
    text = out["content"][0]["text"]
    assert other in text and review in text
    assert not (settings.export_dir / "bad.csv").exists()  # hiçbiri dışa aktarılmadı
    assert Inventory(settings.db_path).get_book(ok).status == "ready"

    out = await reg["mcp__nadirkitap__publish_listings"].handler({"skus": [ok], "batch_name": "good"})
    assert "is_error" not in out
    assert payload(out)[0]["sku"] == ok
    assert Inventory(settings.db_path).get_book(ok).status == "published"
    assert Inventory(settings.db_path).get_book(other).status == "ready"
    # yayınlanmış kitap tekrar yayınlanamaz (ready değil)
    again = await reg["mcp__nadirkitap__publish_listings"].handler({"skus": [ok], "batch_name": "g2"})
    assert again["is_error"] is True


async def test_send_message_recipient_gate(settings):
    none_reg = build_tool_registry(settings)
    out = await none_reg["mcp__whatsapp__send_message"].handler({"to": "90555", "text": "x"})
    assert out["is_error"] is True
    reg = build_tool_registry(settings, allowed_recipient="905551112233")
    bad = await reg["mcp__whatsapp__send_message"].handler({"to": "905559998877", "text": "x"})
    assert bad["is_error"] is True
    good = await reg["mcp__whatsapp__send_message"].handler({"to": "+90 555 111 22 33", "text": "x"})
    assert "is_error" not in good and payload(good)["to"] == "905551112233"


async def test_find_duplicate_requires_and_scopes_shop(reg):
    await _seed(reg, "Tutunamayanlar", shop="s1", author="Oğuz Atay")
    q = {"title": "Tutunamayanlar", "author": "Oğuz Atay"}
    assert payload(await reg["mcp__envanter__find_duplicate"].handler({**q, "shop_id": "s1"})) is not None
    assert payload(await reg["mcp__envanter__find_duplicate"].handler({**q, "shop_id": "s2"})) is None
    schema = reg["mcp__envanter__find_duplicate"].input_schema
    assert "shop_id" in schema["required"]


async def test_add_book_strips_llm_sku(reg, settings):
    first = await _seed(reg, "A", shop="s1")
    # uydurma SKU yok sayılır, yeni SKU üretilir
    forged = await _seed(reg, "B", shop="s1", sku="HACK-1")
    assert forged != "HACK-1" and forged.startswith("SHF-")
    # başka sahafın SKU'su ele geçirilemez
    stolen = await _seed(reg, "C", shop="s2", sku=first)
    assert stolen != first
    assert Inventory(settings.db_path).get_book(first).title == "A"
    # aynı sahafta mevcut SKU güncelleme olarak korunur
    same = await _seed(reg, "A2", shop="s1", sku=first)
    assert same == first and Inventory(settings.db_path).get_book(first).title == "A2"


async def test_path_tools_confined(settings, tmp_path):
    from PIL import Image
    outside = tmp_path / "outside"
    outside.mkdir()
    img = outside / "x.jpg"
    Image.new("RGB", (50, 50), "red").save(img)
    reg = build_tool_registry(settings)  # allowed_dirs yok: yalnızca data_dir
    for name, args in [
        ("mcp__goruntu__image_info", {"image_path": str(img)}),
        ("mcp__goruntu__crop_spines", {"image_path": str(img), "boxes": [{"index": 0, "x": 0, "y": 0, "w": 1, "h": 1}]}),
        ("mcp__medya__store_image", {"src_path": str(img), "shop_id": "s"}),
    ]:
        out = await reg[name].handler(args)
        assert out["is_error"] is True and "izinli" in out["content"][0]["text"], name
    # ../ ile kaçış da engellenir
    sneaky = str(settings.data_dir / ".." / "outside" / "x.jpg")
    assert (await reg["mcp__goruntu__image_info"].handler({"image_path": sneaky}))["is_error"] is True
    allowed = build_tool_registry(settings, allowed_dirs=[outside])
    assert payload(await allowed["mcp__goruntu__image_info"].handler({"image_path": str(img)}))["width"] == 50


async def test_suggest_price_comparable_prices(reg):
    out = payload(await reg["mcp__piyasa__suggest_price"].handler(
        {"year": 1950, "comparable_prices": [100, 200, 300]}))
    assert out["amount_try"] == 200
    assert "comparable_prices" in reg["mcp__piyasa__suggest_price"].input_schema["properties"]


async def test_build_listing_persists_image_path(settings, tmp_path):
    from PIL import Image
    img = settings.media_dir / "s1" / "abc.jpg"
    img.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (10, 10)).save(img)
    reg = build_tool_registry(settings)
    sku = await _seed(reg)
    listing = payload(await reg["mcp__nadirkitap__build_listing"].handler({"sku": sku, "image_path": str(img)}))
    assert listing["image_path"] == str(img.resolve())
    # sonradan görsel verilmeden de kalıcıdır (yayın aşaması envanterden kurar)
    again = payload(await reg["mcp__nadirkitap__build_listing"].handler({"sku": sku}))
    assert again["image_path"] == str(img.resolve())
    out = await reg["mcp__nadirkitap__build_listing"].handler({"sku": sku, "image_path": "/etc/passwd"})
    assert out["is_error"] is True

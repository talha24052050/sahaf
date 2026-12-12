from __future__ import annotations

import json

import httpx
import pytest

from sahaf_ai.config import Settings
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
    return build_tool_registry(settings)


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
    sku = payload(await reg["mcp__envanter__next_sku"].handler({"shelf": "A1"}))["sku"]
    price = payload(await reg["mcp__piyasa__suggest_price"].handler({"year": 1970}))
    record = {"index": 0, "title": "Tutunamayanlar", "author": "Oğuz Atay", "confidence": 0.9,
              "status": "ready", "sku": sku, "price": price}
    added = payload(await reg["mcp__envanter__add_book"].handler({"record": record, "shop_id": "s1"}))
    assert added["sku"] == sku
    dup = payload(await reg["mcp__envanter__find_duplicate"].handler({"title": "tutunamayanlar"}))
    assert dup is not None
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


async def test_whatsapp_console(reg):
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

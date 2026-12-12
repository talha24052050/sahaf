from types import SimpleNamespace

import pytest

from dataclasses import replace

from sahaf_ai.models import BatchResult
from sahaf_ai.orchestrator import (
    OrchestratorError,
    build_options,
    inline_refs,
    parse_batch_result,
    parse_publish_result,
)

BATCH = {
    "shop_id": "demo",
    "image_paths": ["/x/raf.jpg"],
    "books": [{"index": 0, "title": "Huzur", "confidence": 0.9, "status": "ready"}],
    "summary_message": "1 kitap bulundu. Onaylıyor musun?",
}


def msg(**kw):
    base = dict(subtype="success", is_error=False, errors=None, result=None, structured_output=None)
    base.update(kw)
    return SimpleNamespace(**base)


def contains_key(obj, key):
    if isinstance(obj, dict):
        return key in obj or any(contains_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_key(v, key) for v in obj)
    return False


def test_inline_refs_removes_refs():
    raw = BatchResult.model_json_schema()
    assert contains_key(raw, "$ref")
    flat = inline_refs(raw)
    assert not contains_key(flat, "$ref")
    assert not contains_key(flat, "$defs")
    assert "title" in flat["properties"]["books"]["items"]["properties"]


def test_inline_refs_simple():
    s = {"$defs": {"A": {"type": "string"}}, "properties": {"a": {"$ref": "#/$defs/A", "description": "d"}}}
    assert inline_refs(s) == {"properties": {"a": {"type": "string", "description": "d"}}}


def test_build_options_analyze(settings):
    o = build_options(settings, phase="analyze")
    assert o.setting_sources == []
    assert o.permission_mode == "dontAsk"
    assert o.model == settings.orchestrator_model
    assert o.cwd == str(settings.data_dir)
    assert not contains_key(o.output_format["schema"], "$ref")
    # Read havuzda olmalı (alt agentlar için), ama yalın izin verilmez
    assert "Read" in o.tools and "Agent" in o.tools and "Task" in o.tools
    assert "Read" not in o.allowed_tools  # yalın Read yok; yola kapsamlı kurallar var
    reads = [t for t in o.allowed_tools if t.startswith("Read(")]
    assert reads and len(reads) == len(o.add_dirs)
    for d, rule in zip(o.add_dirs, reads):
        assert rule == f"Read(/{d}/**)" and rule.startswith("Read(//")
    assert "mcp__nadirkitap__publish_listings" not in o.allowed_tools
    assert set(o.agents) == {"goruntu", "vision", "eslestirme", "dogrulama", "fiyat", "ilan"}
    assert o.env == {}


def test_build_options_publish(settings):
    o = build_options(settings, phase="publish")
    assert set(o.agents) == {"yayin", "iletisim"}
    assert "mcp__nadirkitap__publish_listings" in o.allowed_tools
    assert "Read" not in o.tools
    assert not any(t.startswith("Read") for t in o.allowed_tools)
    assert o.tools == ["Agent", "Task"]


def test_env_api_key(settings):
    assert "ANTHROPIC_API_KEY" not in build_options(settings, phase="analyze").env
    s = replace(settings, anthropic_api_key="sk-test")
    assert build_options(s, phase="analyze").env == {"ANTHROPIC_API_KEY": "sk-test"}


def test_budget_passthrough(settings):
    s = replace(settings, max_budget_usd=1.5)
    assert build_options(s, phase="analyze").max_budget_usd == 1.5


def test_parse_structured_output():
    assert parse_batch_result(msg(structured_output=BATCH)).books[0].title == "Huzur"


def test_parse_fenced_text():
    import json

    text = "İşte sonuç:\n```json\n" + json.dumps(BATCH) + "\n```"
    assert parse_batch_result(msg(result=text)).shop_id == "demo"


def test_parse_garbage():
    with pytest.raises(OrchestratorError, match="success"):
        parse_batch_result(msg(result="bilmiyorum"))
    with pytest.raises(OrchestratorError):
        parse_batch_result(msg(structured_output={"foo": 1}))
    with pytest.raises(OrchestratorError):
        parse_batch_result(msg(is_error=True, subtype="error_max_turns", errors=["x"]))


def test_parse_publish():
    r = parse_publish_result(msg(structured_output={"results": [{"sku": "A", "status": "exported"}]}))
    assert r[0]["sku"] == "A"


async def test_publish_options_close_over_gate(settings):
    """Yayın aşaması MCP sunucuları onay kümesi ve alıcı ile kurulur (kodla uygulanan kapı)."""
    from unittest.mock import patch

    from sahaf_ai import orchestrator as orch

    seen = {}

    def fake_build(settings, **kw):
        seen.update(kw)
        return {}

    with patch.object(orch, "build_mcp_servers", fake_build):
        build_options(settings, phase="publish", approved_skus=["A"], allowed_recipient="90555")
        assert seen["approved_skus"] == ["A"] and seen["allowed_recipient"] == "90555"
        seen.clear()
        build_options(settings, phase="analyze")
        assert seen["approved_skus"] is None and seen["allowed_recipient"] is None


async def test_publish_batch_passes_gate_and_unique_batch_name(settings, monkeypatch):
    from sahaf_ai import orchestrator as orch

    captured = []

    async def fake_run(prompt, options, label):
        captured.append(prompt)
        return msg(structured_output={"results": [{"sku": "S1", "status": "exported"}]})

    seen = []
    real = orch.build_options

    def spy(settings, **kw):
        seen.append(kw)
        return real(settings, **kw)

    monkeypatch.setattr(orch, "_run", fake_run)
    monkeypatch.setattr(orch, "build_options", spy)
    batch = BatchResult(
        shop_id="demo", image_paths=[], summary_message="x",
        books=[{"index": 0, "title": "A", "confidence": 0.9, "status": "ready", "sku": "S1"}],
    )
    await orch.publish_batch(batch, approved_skus=["S1", "BILINMEYEN"], phone="905551112233", settings=settings)
    await orch.publish_batch(batch, approved_skus=["S1"], phone=None, settings=settings)
    assert seen[0]["approved_skus"] == ["S1"] and seen[0]["allowed_recipient"] == "905551112233"
    assert seen[1]["allowed_recipient"] is None
    import re
    names = [re.search(r'"batch_name": "([^"]+)"', p).group(1) for p in captured]
    assert names[0] != names[1]


def _fake_inventory(settings):
    from sahaf_ai.models import BookRecord, PriceSuggestion
    from sahaf_ai.tools.inventory import Inventory

    inv = Inventory(settings.db_path)
    price = PriceSuggestion(amount_try=100, low_try=80, high_try=120, rationale="x")
    good = inv.add_book(BookRecord(index=0, title="Huzur", confidence=0.9, status="ready", price=price), "demo")
    foreign = inv.add_book(BookRecord(index=1, title="Yabancı", confidence=0.9, status="ready"), "baska")
    return inv, good, foreign


def test_reconcile_batch(settings):
    from sahaf_ai.models import PriceSuggestion
    from sahaf_ai.orchestrator import reconcile_batch

    inv, good, foreign = _fake_inventory(settings)
    fake_price = PriceSuggestion(amount_try=9999, low_try=1, high_try=2, rationale="uydurma")
    batch = BatchResult(
        shop_id="demo", image_paths=[], summary_message="x",
        books=[
            {"index": 0, "title": "Huzur", "confidence": 0.9, "status": "needs_review",
             "sku": good.sku, "price": fake_price.model_dump()},
            {"index": 1, "title": "Yabancı", "confidence": 0.9, "status": "ready", "sku": foreign.sku},
            {"index": 2, "title": "Hayali", "confidence": 0.9, "status": "ready", "sku": "SHF-UYDURMA-1"},
            {"index": 3, "title": "SKUsuz", "confidence": 0.9, "status": "duplicate"},
        ],
    )
    reconcile_batch(batch, inv)
    a, b, c, d = batch.books
    assert a.sku == good.sku and a.price.amount_try == 100 and a.status == "ready"
    for bad in (b, c):
        assert bad.sku is None and bad.status == "needs_review"
        assert "Envanter kaydı bulunamadı" in bad.issues
    assert d.status == "duplicate" and d.sku is None and d.issues == []


async def test_run_batch_reconciles(settings, monkeypatch, tmp_path):
    from PIL import Image

    from sahaf_ai import orchestrator as orch

    inv, good, _ = _fake_inventory(settings)
    img = tmp_path / "raf.jpg"
    Image.new("RGB", (10, 10)).save(img)
    payload_ = {
        "shop_id": "demo", "image_paths": [], "summary_message": "x",
        "books": [{"index": 0, "title": "Huzur", "confidence": 0.9, "status": "ready", "sku": "YOK-1"}],
    }

    async def fake_run(prompt, options, label):
        return msg(structured_output=payload_)

    monkeypatch.setattr(orch, "_run", fake_run)
    batch = await orch.run_batch([img], shop_id="demo", settings=settings)
    assert batch.books[0].sku is None and batch.books[0].status == "needs_review"

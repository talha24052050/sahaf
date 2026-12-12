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
    assert "Read" in o.tools and "Agent" in o.tools and "Task" in o.tools
    assert "mcp__nadirkitap__publish_listings" not in o.allowed_tools
    assert set(o.agents) == {"goruntu", "vision", "eslestirme", "dogrulama", "fiyat", "ilan"}
    assert o.env == {}


def test_build_options_publish(settings):
    o = build_options(settings, phase="publish")
    assert set(o.agents) == {"yayin", "iletisim"}
    assert "mcp__nadirkitap__publish_listings" in o.allowed_tools
    assert "Read" not in o.tools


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

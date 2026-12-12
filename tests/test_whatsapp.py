from __future__ import annotations

import json

import httpx
import pytest

from sahaf_ai.tools.whatsapp import WhatsAppClient, WhatsAppError, parse_webhook


def mk(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_send_text():
    def handler(req: httpx.Request):
        assert str(req.url) == "https://graph.facebook.com/v21.0/PID/messages"
        assert req.headers["authorization"] == "Bearer TOK"
        assert json.loads(req.content) == {
            "messaging_product": "whatsapp", "to": "90555", "type": "text", "text": {"body": "selam"}}
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})

    async with mk(handler) as c:
        out = await WhatsAppClient("TOK", "PID", client=c).send_text("90555", "selam")
    assert out["messages"][0]["id"] == "wamid.1"


async def test_send_text_error():
    async with mk(lambda r: httpx.Response(401, json={"error": "bad"})) as c:
        with pytest.raises(WhatsAppError, match="401"):
            await WhatsAppClient("TOK", "PID", client=c).send_text("1", "x")


async def test_console_fallback(caplog):
    client = WhatsAppClient(None, None)
    assert not client.enabled
    with caplog.at_level("INFO"):
        out = await client.send_text("90555", "merhaba")
    assert out == {"status": "console", "to": "90555", "text": "merhaba"}
    assert "merhaba" in caplog.text


async def test_download_media(tmp_path):
    def handler(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer TOK"
        if req.url.host == "graph.facebook.com":
            assert req.url.path == "/v21.0/M1"
            return httpx.Response(200, json={"url": "https://lookaside.example/dl", "mime_type": "image/jpeg"})
        return httpx.Response(200, content=b"\xff\xd8data")

    async with mk(handler) as c:
        p = await WhatsAppClient("TOK", "PID", client=c).download_media("M1", tmp_path / "in")
    assert p.name == "M1.jpg" and p.read_bytes() == b"\xff\xd8data"


def test_parse_webhook():
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "90555", "id": "a", "type": "text", "text": {"body": "merhaba"}},
        {"from": "90555", "id": "b", "type": "image", "image": {"id": "M9", "caption": "raf 1"}},
        {"from": "90555", "id": "c", "type": "audio", "audio": {"id": "Z"}},
    ]}}, {"value": {"statuses": [{"id": "s", "status": "read"}]}}]}]}
    msgs = parse_webhook(payload)
    assert [(m.type, m.text, m.media_id) for m in msgs] == [
        ("text", "merhaba", None), ("image", "raf 1", "M9")]
    assert parse_webhook({}) == []


@pytest.mark.parametrize("bad", ["../evil", "a/b", "a b", "", "x\\y", "..", "m.jpg"])
async def test_download_media_rejects_bad_id(tmp_path, bad):
    async with mk(lambda r: httpx.Response(200, json={})) as c:
        with pytest.raises(ValueError):
            await WhatsAppClient("TOK", "PID", client=c).download_media(bad, tmp_path)


async def test_download_media_ext_allow_list(tmp_path):
    def handler(req: httpx.Request):
        if req.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": "https://x.example/d", "mime_type": "image/../../etc"})
        return httpx.Response(200, content=b"d")

    async with mk(handler) as c:
        p = await WhatsAppClient("TOK", "PID", client=c).download_media("M1", tmp_path)
    assert p.name == "M1.bin" and p.parent == tmp_path.resolve()

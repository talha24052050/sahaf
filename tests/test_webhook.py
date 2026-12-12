from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from sahaf_ai.channels import whatsapp_webhook as wh
from sahaf_ai.config import Settings
from sahaf_ai.models import BatchResult


@pytest.fixture
def client(monkeypatch, tmp_path):
    data = tmp_path / "data"
    s = Settings(
        data_dir=data, db_path=data / "sahaf.db", media_dir=data / "media",
        export_dir=data / "exports", whatsapp_verify_token="gizli", dev_insecure_webhook=True,
    )
    holder = {"s": s}
    monkeypatch.setattr(wh, "_settings", lambda: holder["s"])
    wh.TEST_HOLDER = holder
    wh.PENDING.clear()
    wh._SEEN.clear()
    return TestClient(wh.app)


def payload(text="evet", mid="m1"):
    return {"entry": [{"changes": [{"value": {
        "messages": [{"from": "905551112233", "id": mid, "type": "text", "text": {"body": text}}]
    }}]}]}


def test_verify_ok(client):
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "gizli", "hub.challenge": "123"})
    assert r.status_code == 200 and r.text == "123"


def test_verify_bad_token(client):
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "yanlis", "hub.challenge": "1"})
    assert r.status_code == 403


def test_post_text_publishes_pending(client, monkeypatch):
    sent, published = [], []

    async def fake_publish(batch, *, approved_skus, phone=None, settings=None):
        published.append(approved_skus)
        return [{"sku": s, "status": "exported"} for s in approved_skus]

    async def fake_send(self, to, text):
        sent.append((to, text))
        return {"status": "console"}

    monkeypatch.setattr(wh, "publish_batch", fake_publish)
    monkeypatch.setattr(wh.WhatsAppClient, "send_text", fake_send)
    wh.PENDING["905551112233"] = BatchResult(
        shop_id="demo", image_paths=[], summary_message="x",
        books=[{"index": 0, "title": "Huzur", "confidence": 0.9, "status": "ready", "sku": "SKU1"},
               {"index": 1, "title": "Aylak Adam", "confidence": 0.5, "status": "needs_review", "sku": "SKU2"}],
    )
    r = client.post("/webhook", json=payload("Evet"))
    assert r.status_code == 200
    assert published == [["SKU1"]]
    assert sent and sent[0][0] == "905551112233"


def test_post_signature_required_when_secret_set(client, monkeypatch):
    wh.TEST_HOLDER["s"] = replace(wh.TEST_HOLDER["s"], whatsapp_app_secret="s3", dev_insecure_webhook=False)
    assert client.post("/webhook", json=payload()).status_code == 403
    import hashlib, hmac, json
    body = json.dumps(payload(mid="m2")).encode()
    sig = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    assert r.status_code == 200


def _stub_send(monkeypatch):
    sent = []

    async def fake_send(self, to, text):
        sent.append((to, text))
        return {"status": "console"}

    monkeypatch.setattr(wh.WhatsAppClient, "send_text", fake_send)
    return sent


def _pending(sku="SKU1"):
    return BatchResult(
        shop_id="demo", image_paths=[], summary_message="x",
        books=[{"index": 0, "title": "Huzur", "confidence": 0.9, "status": "ready", "sku": sku}],
    )


def test_no_secret_returns_503(client):
    wh.TEST_HOLDER["s"] = replace(wh.TEST_HOLDER["s"], whatsapp_app_secret=None, dev_insecure_webhook=False)
    assert client.post("/webhook", json=payload()).status_code == 503


def test_dev_flag_allows_unsigned(client, monkeypatch):
    _stub_send(monkeypatch)
    assert client.post("/webhook", json=payload()).status_code == 200


def test_allowed_senders_filter(client, monkeypatch):
    _stub_send(monkeypatch)
    wh.TEST_HOLDER["s"] = replace(wh.TEST_HOLDER["s"], allowed_senders=("905559998877",))
    r = client.post("/webhook", json=payload())
    assert r.json()["accepted"] == 0
    wh.TEST_HOLDER["s"] = replace(wh.TEST_HOLDER["s"], allowed_senders=("+90 555 111 22 33",))
    assert client.post("/webhook", json=payload(mid="m9")).json()["accepted"] == 1


def test_seen_is_bounded():
    wh._SEEN.clear()
    for i in range(wh.SEEN_MAX + 50):
        assert wh._mark_seen(f"id{i}") is True
    assert len(wh._SEEN) == wh.SEEN_MAX
    assert wh._mark_seen(f"id{wh.SEEN_MAX + 49}") is False  # yeni olan hâlâ hatırlanır
    assert wh._mark_seen("id0") is True  # en eski unutuldu


@pytest.mark.parametrize("text", ["Evet!", "evet.", " EVET?? ", "Tamam,", "e."])
def test_yes_with_punctuation(client, monkeypatch, text):
    _stub_send(monkeypatch)
    published = []

    async def fake_publish(batch, *, approved_skus, phone=None, settings=None):
        published.append(approved_skus)
        return [{"sku": s} for s in approved_skus]

    monkeypatch.setattr(wh, "publish_batch", fake_publish)
    wh.PENDING["905551112233"] = _pending()
    client.post("/webhook", json=payload(text))
    assert published == [["SKU1"]]


def test_pending_popped_before_publish_and_restored_on_failure(client, monkeypatch):
    sent = _stub_send(monkeypatch)
    seen_during = []

    async def failing_publish(batch, *, approved_skus, phone=None, settings=None):
        seen_during.append("905551112233" in wh.PENDING)
        raise RuntimeError("boom")

    monkeypatch.setattr(wh, "publish_batch", failing_publish)
    wh.PENDING["905551112233"] = _pending()
    client.post("/webhook", json=payload("evet"))
    assert seen_during == [False]
    assert "905551112233" in wh.PENDING
    assert "sorun" in sent[-1][1]


def test_second_photo_replaces_pending_and_notifies(monkeypatch, tmp_path):
    import asyncio
    from sahaf_ai.tools.whatsapp import IncomingMessage

    data = tmp_path / "data"
    s = Settings(data_dir=data, db_path=data / "sahaf.db", media_dir=data / "media", export_dir=data / "exports")
    monkeypatch.setattr(wh, "_settings", lambda: s)
    sent = _stub_send(monkeypatch)

    async def fake_dl(self, media_id, out_dir):
        return tmp_path / "x.jpg"

    async def fake_run(paths, *, shop_id, settings=None, **kw):
        return _pending("NEW")

    monkeypatch.setattr(wh.WhatsAppClient, "download_media", fake_dl)
    monkeypatch.setattr(wh, "run_batch", fake_run)
    wh.PENDING.clear()
    wh.PENDING["905551112233"] = _pending("OLD")
    asyncio.run(wh.process_image(IncomingMessage("905551112233", "i1", "image", None, "M1")))
    assert wh.PENDING["905551112233"].books[0].sku == "NEW"
    assert any("iptal" in t for _, t in sent)


def test_error_path_send_failure_is_contained(monkeypatch, tmp_path):
    import asyncio
    from sahaf_ai.tools.whatsapp import IncomingMessage

    data = tmp_path / "data"
    s = Settings(data_dir=data, db_path=data / "sahaf.db", media_dir=data / "media", export_dir=data / "exports")
    monkeypatch.setattr(wh, "_settings", lambda: s)

    async def boom_send(self, to, text):
        raise RuntimeError("ağ yok")

    async def boom_dl(self, media_id, out_dir):
        raise RuntimeError("indirilemedi")

    monkeypatch.setattr(wh.WhatsAppClient, "send_text", boom_send)
    monkeypatch.setattr(wh.WhatsAppClient, "download_media", boom_dl)
    asyncio.run(wh.process_image(IncomingMessage("905551112233", "i1", "image", None, "M1")))  # fırlatmamalı

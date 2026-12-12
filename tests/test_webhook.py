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
        export_dir=data / "exports", whatsapp_verify_token="gizli",
    )
    monkeypatch.setattr(wh, "_settings", lambda: s)
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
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
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "s3")
    assert client.post("/webhook", json=payload()).status_code == 403
    import hashlib, hmac, json
    body = json.dumps(payload(mid="m2")).encode()
    sig = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    assert r.status_code == 200

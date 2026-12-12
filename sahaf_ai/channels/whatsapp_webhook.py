"""WhatsApp Cloud API webhook'u (FastAPI).

Çalıştırma:  uvicorn sahaf_ai.channels.whatsapp_webhook:app --port 8000

Akış: sahaf raf fotoğrafı gönderir -> arka planda analiz -> özet mesaj gider ->
sahaf "evet/onay/e" derse hazır SKU'lar yayına alınır; "hayır" derse düzeltme istenir.

ÜRETİM İÇİN NOTLAR (bu dosya bir demo iskeletidir):
- Bekleyen partiler `PENDING` sözlüğünde bellekte tutulur; süreç yeniden başlayınca kaybolur.
  Üretimde kalıcı bir depo (SQLite/Redis) ve iş kuyruğu gerekir.
- İmza doğrulaması ZORUNLUDUR: WHATSAPP_APP_SECRET ile her POST isteğinin X-Hub-Signature-256
  başlığı HMAC-SHA256 ile doğrulanır. Secret tanımsızsa istek 503 ile reddedilir; yalnızca yerel
  geliştirmede SAHAF_DEV_INSECURE_WEBHOOK=1 ile doğrulama atlanabilir.
- SAHAF_ALLOWED_SENDERS (virgülle ayrılmış numaralar) doluysa yalnızca bu numaralar işlenir.
- Mesaj tekrarları (Meta aynı olayı yeniden gönderebilir) sınırlı boyutlu `_SEEN` ile elenir.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections import OrderedDict

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response

from sahaf_ai.config import load_settings
from sahaf_ai.models import BatchResult
from sahaf_ai.orchestrator import publish_batch, run_batch
from sahaf_ai.tools.whatsapp import IncomingMessage, WhatsAppClient, parse_webhook

logger = logging.getLogger(__name__)

app = FastAPI(title="Sahaf AI WhatsApp webhook")

# gönderen numara -> bekleyen BatchResult (bellek içi; bkz. üretim notları)
PENDING: dict[str, BatchResult] = {}
_SEEN: OrderedDict[str, None] = OrderedDict()
SEEN_MAX = 1000

YES_WORDS = {"evet", "onay", "onaylıyorum", "onayliyorum", "e", "tamam"}
NO_WORDS = {"hayır", "hayir", "h", "yok"}


def _mark_seen(message_id: str) -> bool:
    """Mesajı görüldü olarak işaretler; daha önce görüldüyse False döner. Boyut SEEN_MAX ile sınırlı."""
    if message_id in _SEEN:
        return False
    _SEEN[message_id] = None
    while len(_SEEN) > SEEN_MAX:
        _SEEN.popitem(last=False)
    return True


def _normalize_reply(text: str | None) -> str:
    """Evet/hayır eşleştirmesi için: küçük harf, kenar boşlukları ve .!?, işaretleri silinir."""
    cleaned = re.sub(r"[.!?,]", "", (text or "").replace("İ", "i").replace("I", "ı"))
    return cleaned.strip().lower()


def _settings():
    return load_settings()


def _client(settings) -> WhatsAppClient:
    return WhatsAppClient(settings.whatsapp_token, settings.whatsapp_phone_id)


def verify_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


@app.get("/webhook")
async def verify(request: Request) -> Response:
    """Meta webhook doğrulaması."""
    q = request.query_params
    token = _settings().whatsapp_verify_token
    if q.get("hub.mode") == "subscribe" and token and q.get("hub.verify_token") == token:
        return Response(content=q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(status_code=403, detail="Doğrulama başarısız")


async def process_image(msg: IncomingMessage) -> None:
    """Fotoğrafı indirir, analiz eder, özeti gönderir ve partiyi bekletir."""
    settings = _settings()
    client = _client(settings)
    try:
        settings.ensure_dirs()
        path = await client.download_media(msg.media_id, settings.data_dir / "inbox")
        batch = await run_batch([path], shop_id=msg.sender, settings=settings)
        replaced = msg.sender in PENDING
        PENDING[msg.sender] = batch
        if replaced:
            await client.send_text(
                msg.sender, "Önceki bekleyen liste iptal edildi; yeni fotoğrafın listesi onay bekliyor."
            )
        await client.send_text(msg.sender, batch.summary_message)
    except Exception:
        logger.exception("Fotoğraf işlenemedi (gönderen=%s)", msg.sender)
        try:
            await client.send_text(
                msg.sender, "Fotoğrafı işlerken bir sorun oluştu. Biraz sonra tekrar dener misin?"
            )
        except Exception:
            logger.exception("Hata mesajı gönderilemedi (gönderen=%s)", msg.sender)


async def process_text(msg: IncomingMessage) -> None:
    settings = _settings()
    client = _client(settings)
    text = _normalize_reply(msg.text)
    batch = PENDING.get(msg.sender)
    if text in YES_WORDS:
        if not batch:
            await client.send_text(msg.sender, "Onaylanacak bekleyen bir liste yok. Bir raf fotoğrafı gönderebilirsin.")
            return
        ready = [b.sku for b in batch.books if b.status == "ready" and b.sku]
        if not ready:
            await client.send_text(msg.sender, "Yayına hazır kitap yok; önce kontrol bekleyenleri netleştirelim.")
            return
        # Çift onayı önlemek için yayından önce çıkar; başarısızsa geri koy.
        PENDING.pop(msg.sender, None)
        try:
            results = await publish_batch(batch, approved_skus=ready, phone=None, settings=settings)
        except Exception:
            logger.exception("Yayın başarısız (gönderen=%s)", msg.sender)
            PENDING.setdefault(msg.sender, batch)
            await client.send_text(msg.sender, "İlanları hazırlarken bir sorun oluştu, lütfen tekrar dener misin?")
            return
        await client.send_text(msg.sender, f"{len(results)} ilan hazırlandı. Teşekkürler!")
    elif text in NO_WORDS:
        # TODO: düzeltme diyaloğu: hangi kitabın neresi yanlış, tek tek sor ve kaydı güncelle.
        await client.send_text(
            msg.sender, "Anlaşıldı. Hangi kitapta düzeltme gerekiyor? Kitabın adını ve doğru bilgiyi yazabilirsin."
        )
    else:
        await client.send_text(msg.sender, "Raf fotoğrafı gönderebilir ya da onay için \"evet\", ret için \"hayır\" yazabilirsin.")


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks) -> dict:
    """Mesajları alır, hemen 200 döner; ağır işi arka plana bırakır."""
    body = await request.body()
    settings = _settings()
    secret = settings.whatsapp_app_secret
    if not secret and not settings.dev_insecure_webhook:
        raise HTTPException(
            status_code=503,
            detail="WHATSAPP_APP_SECRET tanımlı değil; webhook imza doğrulaması olmadan çalışmaz.",
        )
    if secret and not verify_signature(body, request.headers.get("X-Hub-Signature-256"), secret):
        raise HTTPException(status_code=403, detail="Geçersiz imza")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Geçersiz JSON")

    accepted = 0
    allowed = {re.sub(r"\D", "", n) for n in settings.allowed_senders}
    for msg in parse_webhook(payload):
        if allowed and re.sub(r"\D", "", msg.sender) not in allowed:
            logger.warning("İzinsiz gönderenden mesaj yok sayıldı: %s", msg.sender)
            continue
        if not _mark_seen(msg.message_id):
            continue
        if msg.type == "image" and msg.media_id:
            background.add_task(process_image, msg)
            accepted += 1
        elif msg.type == "text":
            background.add_task(process_text, msg)
            accepted += 1
    return {"status": "ok", "accepted": accepted}

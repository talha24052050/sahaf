"""Telegram botu (long polling): herkese açık adres ya da tünel gerekmez.

Tek başına:
    TELEGRAM_BOT_TOKEN=... python -m sahaf_ai.channels.telegram_bot
Mağaza sayfasıyla birlikte (önerilen; /magaza aynı süreçte):
    TELEGRAM_BOT_TOKEN=... uvicorn sahaf_ai.channels.twilio_app:app --port 8000

Ortam: TELEGRAM_BOT_TOKEN (zorunlu), TELEGRAM_ALLOWED_CHATS (isteğe bağlı, virgülle chat id'leri),
ANTHROPIC_API_KEY (yoksa yerel Claude Code girişi kullanılır), SAHAF_SHOP_NAME, SAHAF_DATA_DIR.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import httpx

from sahaf_ai.fastpath.conversation import Conversation, Out

logger = logging.getLogger(__name__)
MAX_TEXT = 4000  # Telegram sınırı 4096


def _split(text: str, limit: int = MAX_TEXT) -> list[str]:
    from sahaf_ai.channels.twilio_app import split_body

    return split_body(text, limit)


# İstek sunucuya ulaşmadan oluşan hatalar: yeniden denemek mesajı iki kez göndermez.
RETRYABLE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
RETRY_DELAY = 1.0


class TelegramBot:
    def __init__(self, token: str, conversation: Conversation, *, allowed: set[str] | None = None, client: httpx.AsyncClient | None = None):
        self.api = f"https://api.telegram.org/bot{token}"
        self.file_api = f"https://api.telegram.org/file/bot{token}"
        self.conversation = conversation
        self.allowed = allowed or set()
        self.client = client or httpx.AsyncClient(timeout=60)
        self.offset = 0
        self.locks: dict[str, asyncio.Lock] = {}

    async def _retry(self, fn, what: str, attempts: int = 3):
        """Bağlantı kurulamadığında (istek gitmeden) kısa aralıklarla yeniden dener."""
        for i in range(attempts):
            try:
                return await fn()
            except RETRYABLE as exc:
                if i == attempts - 1:
                    raise
                logger.warning("Telegram %s bağlantı hatası (%s), %d. deneme…", what, type(exc).__name__, i + 2)
                await asyncio.sleep(RETRY_DELAY * (i + 1))

    async def call(self, method: str, **kw) -> dict:
        r = await self._retry(lambda: self.client.post(f"{self.api}/{method}", **kw), method)
        data = r.json()
        if not data.get("ok"):
            logger.error("Telegram %s hatası: %s", method, data)
        return data

    async def send(self, chat_id: str, out: Out) -> None:
        text = out.text.replace("*", "")  # WhatsApp kalın biçimini sadeleştir
        for chunk in _split(text):
            await self.call("sendMessage", data={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": "true"})
        if out.file_path and Path(out.file_path).is_file():
            with open(out.file_path, "rb") as f:
                await self.call("sendDocument", data={"chat_id": chat_id, "caption": "Liste (CSV)"}, files={"document": (Path(out.file_path).name, f, "text/csv")})

    async def download(self, file_id: str) -> bytes:
        info = await self.call("getFile", data={"file_id": file_id})
        path = info["result"]["file_path"]
        r = await self._retry(lambda: self.client.get(f"{self.file_api}/{path}"), "dosya indirme")
        r.raise_for_status()
        return r.content

    async def handle(self, msg: dict) -> None:
        chat_id = str(msg["chat"]["id"])
        if self.allowed and chat_id not in self.allowed:
            return
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                photo = msg.get("photo")
                doc = msg.get("document") if (msg.get("document") or {}).get("mime_type", "").startswith("image/") else None
                if photo or doc:
                    try:  # bilgi mesajı gidemese de okumaya devam et
                        await self.send(chat_id, Out("📷 Fotoğrafı aldım, kitapları okuyorum… (yaklaşık 20-40 sn)"))
                    except Exception:
                        logger.warning("Bilgi mesajı gönderilemedi", exc_info=True)
                    file_id = photo[-1]["file_id"] if photo else doc["file_id"]
                    media_type = "image/jpeg" if photo else doc.get("mime_type", "image/jpeg")
                    outs = await self.conversation.on_image(chat_id, await self.download(file_id), media_type)
                else:
                    outs = await self.conversation.on_text(chat_id, msg.get("text", "") if not msg.get("text", "").startswith("/start") else "")
            except Exception:
                logger.exception("Mesaj işlenemedi")
                outs = [Out("Bir hata oldu, lütfen tekrar dener misiniz? 🙏")]
            for out in outs:
                try:
                    await self.send(chat_id, out)
                except Exception:
                    logger.exception("Cevap gönderilemedi")

    async def poll_once(self, timeout: int = 30) -> int:
        data = await self.call("getUpdates", data={"offset": self.offset, "timeout": timeout, "allowed_updates": '["message"]'})
        updates = data.get("result") or []
        for u in updates:
            self.offset = max(self.offset, u["update_id"] + 1)
            if "message" in u:
                asyncio.create_task(self.handle(u["message"]))
        return len(updates)

    async def run(self) -> None:
        logger.info("Telegram botu başladı")
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Polling hatası, 3 sn sonra tekrar")
                await asyncio.sleep(3)


def from_env(conversation: Conversation) -> TelegramBot | None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return None
    allowed = {x.strip() for x in os.environ.get("TELEGRAM_ALLOWED_CHATS", "").split(",") if x.strip()}
    return TelegramBot(token, conversation, allowed=allowed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from sahaf_ai.channels.twilio_app import conversation

    bot = from_env(conversation)
    if not bot:
        raise SystemExit("TELEGRAM_BOT_TOKEN tanımlı değil")
    asyncio.run(bot.run())

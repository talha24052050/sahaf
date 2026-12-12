"""WhatsApp Cloud API istemcisi (Graph API v21.0) ve webhook ayrıştırıcı."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.facebook.com/v21.0"
TIMEOUT_SECONDS = 20.0

_MIME_EXT = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


_MEDIA_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class WhatsAppError(RuntimeError):
    """WhatsApp Cloud API çağrısı başarısız oldu."""


@dataclass
class IncomingMessage:
    sender: str
    message_id: str
    type: Literal["text", "image"]
    text: str | None
    media_id: str | None


class WhatsAppClient:
    """WhatsApp Cloud API istemcisi. Token yoksa mesajlar konsola yazılır."""

    def __init__(
        self,
        token: str | None,
        phone_id: str | None,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._phone_id = phone_id
        self._client = client

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._phone_id)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "User-Agent": "sahaf-ai/0.1"}

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        try:
            resp = await http.request(method, url, headers=self._headers(), **kwargs)
            resp.raise_for_status()
            return resp
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:300]
            raise WhatsAppError(
                f"WhatsApp API hatası ({exc.response.status_code}): {detail}"
            ) from exc
        except httpx.HTTPError as exc:
            raise WhatsAppError(f"WhatsApp API'ye ulaşılamadı: {exc}") from exc
        finally:
            if own:
                await http.aclose()

    async def send_text(self, to: str, text: str) -> dict:
        """Metin mesajı gönderir. Devre dışıysa konsola yazar ve {"status": "console"} döner."""
        if not self.enabled:
            logger.info("[WhatsApp konsol] -> %s: %s", to, text)
            return {"status": "console", "to": to, "text": text}
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": text},
        }
        resp = await self._request("POST", f"{GRAPH_BASE}/{self._phone_id}/messages", json=payload)
        return resp.json()

    async def download_media(self, media_id: str, out_dir: Path) -> Path:
        """Medyayı indirir ve out_dir/<media_id>.<uzantı> olarak kaydeder."""
        if not isinstance(media_id, str) or not _MEDIA_ID_RE.fullmatch(media_id):
            raise ValueError(f"Geçersiz medya kimliği: {media_id!r}")
        if not self._token:
            raise WhatsAppError("Medya indirmek için WhatsApp token'ı gerekli.")
        meta = (await self._request("GET", f"{GRAPH_BASE}/{media_id}")).json()
        url = meta.get("url")
        if not url:
            raise WhatsAppError(f"Medya adresi alınamadı: {media_id}")
        mime = str(meta.get("mime_type", "")).split(";")[0].strip().lower()
        ext = _MIME_EXT.get(mime, "bin")
        data = (await self._request("GET", url)).content
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = (out_dir / f"{media_id}.{ext}").resolve()
        if not path.is_relative_to(out_dir.resolve()):
            raise ValueError(f"Medya yolu hedef klasörün dışına çıkıyor: {media_id!r}")
        path.write_bytes(data)
        return path


def parse_webhook(payload: dict) -> list[IncomingMessage]:
    """Webhook gövdesinden metin ve görsel mesajlarını çıkarır; durum bildirimlerini yok sayar."""
    result: list[IncomingMessage] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for msg in value.get("messages") or []:
                mtype = msg.get("type")
                sender = str(msg.get("from", ""))
                mid = str(msg.get("id", ""))
                if mtype == "text":
                    result.append(IncomingMessage(
                        sender, mid, "text", (msg.get("text") or {}).get("body"), None))
                elif mtype == "image":
                    image = msg.get("image") or {}
                    result.append(IncomingMessage(
                        sender, mid, "image", image.get("caption"), image.get("id")))
    return result

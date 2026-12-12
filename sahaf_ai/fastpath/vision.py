"""Raf fotoğrafını tek bir vision çağrısıyla okur."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-5"

PROMPT = """Bu fotoğraf bir sahaf rafı ya da kitap yığını. Sırtı veya kapağı görünen HER kitabı soldan sağa, yukarıdan aşağıya sırayla listele.

Her kitap için:
- baslik: kitabın adı (sırtta yazdığı gibi, Türkçe karakterleri koru)
- yazar: yazar adı, okunamıyorsa boş bırak
- yayinevi: sırttaki yayınevi adı/logosu, okunamıyorsa boş bırak
- guven: 0 ile 1 arası, okumana ne kadar güveniyorsun (yarısı okunuyorsa 0.5 gibi)

Kitap olmayan nesneleri atla. Uydurma yapma; emin olmadığın yeri boş bırak ve guven'i düşür.
SADECE şu biçimde JSON dizisi döndür, başka hiçbir şey yazma:
[{"baslik": "...", "yazar": "...", "yayinevi": "...", "guven": 0.9}]"""


@dataclass
class SpineRead:
    baslik: str
    yazar: str = ""
    yayinevi: str = ""
    guven: float = 0.5


def parse_response(text: str) -> list[SpineRead]:
    """Modelin cevabından JSON dizisini çıkarır; bozuk girdide boş liste döner."""
    match = re.search(r"\[.*\]", text or "", re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        logger.warning("Vision cevabı JSON değil: %.200s", text)
        return []
    out: list[SpineRead] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("baslik") or "").strip()
        if not title:
            continue
        try:
            conf = float(item.get("guven", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        out.append(
            SpineRead(
                baslik=title,
                yazar=str(item.get("yazar") or "").strip(),
                yayinevi=str(item.get("yayinevi") or "").strip(),
                guven=max(0.0, min(1.0, conf)),
            )
        )
    return out


async def read_shelf(image: bytes, media_type: str = "image/jpeg", *, client=None) -> list[SpineRead]:
    """Fotoğraftaki kitapları okur. `client` testler için enjekte edilebilir (AsyncAnthropic benzeri)."""
    if client is None:
        from anthropic import AsyncAnthropic

        client = AsyncAnthropic()
    if media_type not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        media_type = "image/jpeg"
    resp = await client.messages.create(
        model=os.environ.get("SAHAF_FAST_MODEL", DEFAULT_MODEL),
        max_tokens=4000,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": base64.b64encode(image).decode(),
                        },
                    },
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
    )
    text = "".join(getattr(block, "text", "") for block in resp.content)
    return parse_response(text)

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


MAX_SIDE = 1568  # Claude'un görüntüyü küçültmeden işlediği en uzun kenar


def shrink_image(image: bytes, media_type: str = "image/jpeg", max_side: int = MAX_SIDE) -> tuple[bytes, str]:
    """Telefon fotoğrafını uzun kenarı `max_side` olacak şekilde JPEG'e küçültür.

    Agent SDK, Read aracının döndürdüğü görüntüyü tek JSON mesajında taşır; büyük fotoğraflar
    1 MB'lık arabelleği aşıyordu. Açılamayan görüntüde orijinali döndürür.
    """
    try:
        from io import BytesIO

        from PIL import Image, ImageOps

        with Image.open(BytesIO(image)) as im:
            im = ImageOps.exif_transpose(im)
            if max(im.size) <= max_side and len(image) <= 700_000:
                return image, media_type
            im.thumbnail((max_side, max_side))
            out = BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=85, optimize=True)
            return out.getvalue(), "image/jpeg"
    except Exception:
        logger.warning("Görüntü küçültülemedi, orijinali kullanılıyor", exc_info=True)
        return image, media_type


async def read_shelf_agent_sdk(image: bytes, media_type: str = "image/jpeg") -> list[SpineRead]:
    """API anahtarı yokken: yerel Claude Code girişiyle (Agent SDK) görüntüyü Read aracıyla okutur.

    Yalnızca ekibin kendi yerel demosu içindir; ürün API anahtarı ile çalışmalıdır.
    """
    import tempfile
    from pathlib import Path

    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query

    image, media_type = shrink_image(image, media_type)
    ext = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(media_type, ".jpg")
    with tempfile.TemporaryDirectory(prefix="sahaf_") as tmp:
        path = Path(tmp) / f"raf{ext}"
        path.write_bytes(image)
        options = ClaudeAgentOptions(
            allowed_tools=["Read"],
            permission_mode="default",
            cwd=tmp,
            max_turns=3,
            max_buffer_size=16 * 1024 * 1024,
            model=os.environ.get("SAHAF_AGENT_MODEL") or None,
        )
        prompt = f"{path} dosyasındaki görüntüyü Read aracıyla aç.\n\n{PROMPT}"
        texts: list[str] = []
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, ResultMessage) and getattr(msg, "result", None):
                texts.append(msg.result)
            elif isinstance(msg, AssistantMessage):
                texts.extend(getattr(b, "text", "") for b in msg.content)
    for text in reversed(texts):
        reads = parse_response(text)
        if reads:
            return reads
    return []


async def read_shelf(image: bytes, media_type: str = "image/jpeg", *, client=None) -> list[SpineRead]:
    """Fotoğraftaki kitapları okur. `client` testler için enjekte edilebilir (AsyncAnthropic benzeri).

    ANTHROPIC_API_KEY yoksa yerel Claude Code girişi (Agent SDK) kullanılır.
    """
    if client is None and not os.environ.get("ANTHROPIC_API_KEY"):
        return await read_shelf_agent_sdk(image, media_type)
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

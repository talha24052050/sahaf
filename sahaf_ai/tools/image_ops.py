"""Görsel işleme: sırt kırpma ve sentetik raf görseli üretimi."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from sahaf_ai.models import SpineBox

logger = logging.getLogger(__name__)

_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "DejaVuSans.ttf",
    "Arial.ttf",
)


def _load_image(image_path: str | Path) -> Image.Image:
    try:
        with Image.open(image_path) as raw:
            img = ImageOps.exif_transpose(raw)
            img.load()
    except FileNotFoundError as exc:
        raise ValueError(f"Görsel bulunamadı: {image_path}") from exc
    except OSError as exc:
        raise ValueError(f"Görsel açılamadı: {image_path}") from exc
    return img


def image_info(image_path: str) -> dict:
    """Görselin genişlik, yükseklik ve biçimini döndürür (EXIF yönü uygulanmış)."""
    try:
        with Image.open(image_path) as raw:
            fmt = raw.format
            oriented = ImageOps.exif_transpose(raw)
            width, height = oriented.size
    except FileNotFoundError as exc:
        raise ValueError(f"Görsel bulunamadı: {image_path}") from exc
    except OSError as exc:
        raise ValueError(f"Görsel açılamadı: {image_path}") from exc
    return {"width": width, "height": height, "format": fmt}


def crop_spines(image_path: str, boxes: list[SpineBox], out_dir: str | Path) -> list[SpineBox]:
    """Normalize sırt kutularını piksele çevirip kırpar ve `crop_path` dolu kopyaları döner.

    Kutular görsel sınırlarına kırpılır, alanı sıfır olanlar için ValueError fırlatılır.
    Kontrast otomatik düzeltilir; yüksek ve dar sırtlar (h > 1.5*w) 90° döndürülür.
    """
    img = _load_image(image_path).convert("RGB")
    width, height = img.size
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{Path(image_path).stem}_{hashlib.sha1(str(Path(image_path).resolve()).encode()).hexdigest()[:8]}"

    result: list[SpineBox] = []
    for box in boxes:
        left = max(0, min(width, round(box.x * width)))
        top = max(0, min(height, round(box.y * height)))
        right = max(0, min(width, round((box.x + box.w) * width)))
        bottom = max(0, min(height, round((box.y + box.h) * height)))
        if right <= left or bottom <= top:
            raise ValueError(
                f"Sırt kutusu {box.index} geçersiz: kırpma alanı sıfır "
                f"(görsel sınırları dışında veya çok küçük)."
            )
        crop = ImageOps.autocontrast(img.crop((left, top, right, bottom)))
        cw, ch = crop.size
        if ch > 1.5 * cw:
            crop = crop.rotate(90, expand=True)
        path = out / f"{stem}_spine_{box.index}.jpg"
        crop.save(path, "JPEG", quality=90)
        result.append(box.model_copy(update={"crop_path": str(path)}))
    return result


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    logger.warning("TrueType yazı tipi bulunamadı; varsayılan yazı tipi kullanılıyor.")
    return ImageFont.load_default(size=size)


_PALETTE = (
    ((120, 30, 40), (245, 235, 210)),
    ((25, 55, 100), (240, 240, 240)),
    ((35, 85, 55), (250, 240, 200)),
    ((200, 160, 60), (30, 30, 30)),
    ((60, 40, 30), (235, 215, 170)),
    ((230, 225, 210), (40, 40, 60)),
    ((90, 30, 90), (245, 230, 245)),
    ((170, 80, 40), (255, 250, 240)),
    ((30, 30, 35), (230, 200, 90)),
    ((20, 100, 110), (245, 245, 235)),
)


def _draw_rotated_text(
    canvas: Image.Image,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int],
    center: tuple[int, int],
) -> None:
    """Metni 90° döndürülmüş (aşağıdan yukarı okunur) olarak merkeze yerleştirir."""
    probe = ImageDraw.Draw(canvas)
    left, top, right, bottom = probe.textbbox((0, 0), text, font=font)
    layer = Image.new("RGBA", (right - left + 4, bottom - top + 4), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((2 - left, 2 - top), text, font=font, fill=fill + (255,))
    rotated = layer.rotate(90, expand=True)
    canvas.paste(rotated, (center[0] - rotated.width // 2, center[1] - rotated.height // 2), rotated)


def _fit_text(text: str, max_len: int, size: int) -> tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    """Metin `max_len` pikselden uzunsa yazı boyutunu küçültür."""
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    while size > 10:
        font = _load_font(size)
        l, _, r, _ = probe.textbbox((0, 0), text, font=font)
        if r - l <= max_len:
            return text, font
        size -= 2
    return text, _load_font(10)


def make_synthetic_shelf(out_path: str | Path, books: list[dict]) -> str:
    """Demo/test için dikey, renkli sırtlardan oluşan sentetik bir raf görseli üretir.

    `books`: [{"title", "author", "publisher"}]. Başlık ve yazar 90° döndürülmüş çizilir.
    """
    width, height = 1600, 1000
    canvas = Image.new("RGB", (width, height), (150, 105, 65))
    draw = ImageDraw.Draw(canvas)
    # Ahşap dokusu: hafif yatay çizgiler
    for y in range(0, height, 7):
        shade = 8 * ((y // 7) % 3)
        draw.line([(0, y), (width, y)], fill=(150 - shade, 105 - shade, 65 - shade), width=2)

    shelf_top, shelf_bottom = 120, 880
    count = max(1, len(books))
    margin = 40
    gap = 6
    avail = width - 2 * margin - gap * (count - 1)
    unit = avail / count
    x = float(margin)
    for i, book in enumerate(books):
        if x >= width - margin:
            logger.warning("Raf dolu; %d kitap çizilmedi.", len(books) - i)
            break
        # 0.8 - 1.2 arası değişken genişlik (deterministik)
        factor = 0.8 + 0.4 * (((i * 37) % 11) / 10)
        bw = int(max(40, min(unit * factor, 160)))
        bh = shelf_bottom - shelf_top - 20 * ((i * 53) % 5) // 2
        top = shelf_bottom - bh
        bg, fg = _PALETTE[i % len(_PALETTE)]
        draw.rectangle([x, top, x + bw, shelf_bottom], fill=bg, outline=(20, 15, 10), width=2)
        draw.rectangle([x, top + 14, x + bw, top + 20], fill=fg)
        draw.rectangle([x, shelf_bottom - 20, x + bw, shelf_bottom - 14], fill=fg)

        cx = int(x + bw / 2)
        title = str(book.get("title", ""))
        author = str(book.get("author", "") or "")
        avail_len = bh - 70
        if bw >= 70 and author:
            t_text, t_font = _fit_text(title, avail_len, max(14, int(bw * 0.28)))
            a_text, a_font = _fit_text(author, avail_len, max(12, int(bw * 0.20)))
            mid = top + bh // 2
            _draw_rotated_text(canvas, t_text, t_font, fg, (cx - bw // 6, mid))
            _draw_rotated_text(canvas, a_text, a_font, fg, (cx + bw // 5, mid))
        else:
            t_text, t_font = _fit_text(
                f"{title} - {author}" if author else title, avail_len, max(12, int(bw * 0.3))
            )
            _draw_rotated_text(canvas, t_text, t_font, fg, (cx, top + bh // 2))
        x += bw + gap

    draw.rectangle([0, shelf_bottom, width, shelf_bottom + 40], fill=(100, 65, 35))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "JPEG", quality=92)
    return str(out)

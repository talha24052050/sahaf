"""Sahaf AI veri modelleri.

Tüm katmanlar (araçlar, MCP sunucuları, agentlar, kanallar) bu modelleri paylaşır.
Şef agentın nihai çıktısı `BatchResult` şemasına uyar.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BookStatus = Literal["ready", "needs_review", "duplicate", "rejected", "published"]


class SpineBox(BaseModel):
    """Raf fotoğrafındaki bir kitap sırtının kutusu. Koordinatlar 0-1 arası oranlardır."""

    index: int = Field(description="Soldan sağa sıra numarası, 0'dan başlar")
    x: float = Field(ge=0, le=1, description="Sol kenar / görsel genişliği")
    y: float = Field(ge=0, le=1, description="Üst kenar / görsel yüksekliği")
    w: float = Field(gt=0, le=1, description="Genişlik / görsel genişliği")
    h: float = Field(gt=0, le=1, description="Yükseklik / görsel yüksekliği")
    crop_path: str | None = Field(default=None, description="Kırpılmış sırt görselinin yolu")


class SpineReading(BaseModel):
    """Bir sırttan okunan ham bilgiler."""

    index: int
    raw_text: str = Field(description="Sırtta okunan tüm metin")
    title: str | None = None
    author: str | None = None
    publisher: str | None = None
    confidence: float = Field(ge=0, le=1, description="Okuma güveni")


class BookCandidate(BaseModel):
    """Katalogdan gelen eşleşme adayı."""

    title: str
    authors: list[str] = Field(default_factory=list)
    publisher: str | None = None
    year: int | None = None
    isbn: str | None = Field(default=None, description="Tercihen ISBN-13")
    language: str | None = None
    source: Literal["google_books", "open_library", "manual"]
    source_id: str | None = None


class PriceSuggestion(BaseModel):
    amount_try: float = Field(ge=0, description="Önerilen satış fiyatı (TL)")
    low_try: float = Field(ge=0)
    high_try: float = Field(ge=0)
    rationale: str = Field(description="Fiyatın kısa gerekçesi")


class BookRecord(BaseModel):
    """Bir kitabın işlenmiş, ilana hazır hali."""

    index: int
    title: str
    author: str | None = None
    publisher: str | None = None
    year: int | None = None
    isbn: str | None = None
    confidence: float = Field(ge=0, le=1, description="Okuma + eşleşme birleşik güveni")
    status: BookStatus = "needs_review"
    issues: list[str] = Field(default_factory=list, description="Sahafa sorulacak belirsizlikler")
    sku: str | None = Field(default=None, description="Sahafa özel ürün kodu")
    price: PriceSuggestion | None = None
    condition: str = Field(default="İyi", description="Kitabın durumu")
    crop_path: str | None = None


class Listing(BaseModel):
    """nadirkitap.com ilan alanları."""

    sku: str
    title: str
    author: str | None = None
    publisher: str | None = None
    year: int | None = None
    isbn: str | None = None
    price_try: float
    condition: str = "İyi"
    category: str = "Kitap"
    description: str
    image_path: str | None = None


class BatchResult(BaseModel):
    """Bir raf fotoğrafı (veya fotoğraf grubu) için şef agentın nihai çıktısı."""

    shop_id: str
    image_paths: list[str]
    books: list[BookRecord]
    summary_message: str = Field(
        description="Sahafa WhatsApp'tan gönderilecek kısa özet, ör. '12 kitap bulundu, 2 tanesi kontrol bekliyor. Onaylıyor musun?'"
    )

    def count(self, status: BookStatus) -> int:
        return sum(1 for b in self.books if b.status == status)

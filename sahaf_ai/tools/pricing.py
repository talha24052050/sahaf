"""Deterministik fiyat önerisi (TL). TODO: nadirkitap.com benzer ilan taraması."""

from __future__ import annotations

import statistics

from sahaf_ai.models import PriceSuggestion

BASE_PRICE_TRY = 60.0
FIRST_EDITION_MULTIPLIER = 1.8

CONDITION_MULTIPLIERS: dict[str, float] = {
    "yeni gibi": 1.3,
    "çok iyi": 1.15,
    "iyi": 1.0,
    "orta": 0.7,
    "yıpranmış": 0.45,
}


def _tr_lower(text: str) -> str:
    return text.replace("İ", "i").replace("I", "ı").lower()


def _age_multiplier(year: int | None) -> tuple[float, str | None]:
    if year is None:
        return 1.0, None
    if year < 1928:
        return 8.0, "Osmanlı dönemi/Harf Devrimi öncesi baskı"
    if year < 1960:
        return 4.0, "1960 öncesi eski baskı"
    if year < 1990:
        return 1.8, "1990 öncesi baskı"
    return 1.0, None


def _round5(value: float) -> float:
    return float(round(value / 5.0) * 5)


def _percentile(sorted_values: list[float], p: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def suggest_price(
    *,
    year: int | None,
    condition: str = "İyi",
    publisher: str | None = None,
    is_first_edition: bool = False,
    comparable_prices: list[float] | None = None,
) -> PriceSuggestion:
    """Yaş, durum ve ilk baskı bilgisinden sezgisel fiyat önerir.

    `comparable_prices` verilirse medyan tabanlı çalışır (alt/üst: 25./75. yüzdelik).
    Her zaman low <= amount <= high garanti edilir.
    """
    cond_key = _tr_lower(condition.strip())
    cond_mult = CONDITION_MULTIPLIERS.get(cond_key, 1.0)
    cond_known = cond_key in CONDITION_MULTIPLIERS

    prices = sorted(p for p in (comparable_prices or []) if p is not None and p > 0)
    if prices:
        amount = _round5(statistics.median(prices))
        low = _round5(_percentile(prices, 0.25))
        high = _round5(_percentile(prices, 0.75))
        rationale = (
            f"{len(prices)} benzer ilanın medyan fiyatı esas alındı "
            f"(alt/üst sınır 25.-75. yüzdelik)."
        )
    else:
        age_mult, age_note = _age_multiplier(year)
        raw = BASE_PRICE_TRY * age_mult * cond_mult
        parts = [f"Taban fiyat {BASE_PRICE_TRY:.0f} TL"]
        if age_note:
            parts.append(f"{age_note} (x{age_mult:g})")
        parts.append(
            f"durum: {condition} (x{cond_mult:g})" if cond_known
            else f"durum: {condition} (tanınmadı, x1)"
        )
        if is_first_edition:
            raw *= FIRST_EDITION_MULTIPLIER
            parts.append(f"ilk baskı (x{FIRST_EDITION_MULTIPLIER:g})")
        amount = _round5(raw)
        low = _round5(raw * 0.75)
        high = _round5(raw * 1.35)
        rationale = "; ".join(parts) + ". Benzer ilan verisi yok, sezgisel tahmin."

    if amount < 5:
        amount = 5.0
    low = max(0.0, min(low, amount))
    high = max(high, amount)
    return PriceSuggestion(amount_try=amount, low_try=low, high_try=high, rationale=rationale)

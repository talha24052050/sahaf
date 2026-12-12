from __future__ import annotations

import pytest

from sahaf_ai.tools.pricing import suggest_price


def test_base_modern_good():
    p = suggest_price(year=2015)
    assert p.amount_try == 60
    assert p.low_try <= p.amount_try <= p.high_try
    assert "TL" in p.rationale


def test_age_ordering():
    modern = suggest_price(year=2010).amount_try
    old = suggest_price(year=1980).amount_try
    older = suggest_price(year=1950).amount_try
    ottoman = suggest_price(year=1920).amount_try
    assert modern < old < older < ottoman


def test_condition_ordering():
    labels = ["Yıpranmış", "Orta", "İyi", "Çok iyi", "Yeni gibi"]
    prices = [suggest_price(year=2000, condition=c).amount_try for c in labels]
    assert prices == sorted(prices) and len(set(prices)) == 5


def test_first_edition_and_rounding():
    base = suggest_price(year=2000)
    first = suggest_price(year=2000, is_first_edition=True)
    assert first.amount_try == 110
    assert first.amount_try > base.amount_try


@pytest.mark.parametrize("year", [None, 1900, 1930, 1975, 2020])
@pytest.mark.parametrize("cond", ["Yıpranmış", "İyi", "bilinmeyen", "YENİ GİBİ"])
def test_invariants(year, cond):
    p = suggest_price(year=year, condition=cond, is_first_edition=True)
    assert p.low_try <= p.amount_try <= p.high_try
    assert p.amount_try % 5 == 0


def test_comparables_median():
    p = suggest_price(year=2000, comparable_prices=[100, 120, 140, 160, 400])
    assert p.amount_try == 140
    assert p.low_try == 120 and p.high_try == 160
    assert "medyan" in p.rationale
    single = suggest_price(year=2000, comparable_prices=[87])
    assert single.low_try <= single.amount_try <= single.high_try

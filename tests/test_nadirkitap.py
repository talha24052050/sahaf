from __future__ import annotations

import csv
import json

import pytest

from sahaf_ai.models import BookRecord, PriceSuggestion
from sahaf_ai.tools.nadirkitap import build_listing, export_listings, publish_listings


def record(**kw) -> BookRecord:
    base = dict(
        index=0, title="Tutunamayanlar", author="Oğuz Atay", publisher="İletişim", year=2003,
        isbn="9789754700114", confidence=0.95, sku="SHF-A1-20260101-001", condition="Çok iyi",
        price=PriceSuggestion(amount_try=120, low_try=90, high_try=150, rationale="x"),
    )
    base.update(kw)
    return BookRecord(**base)


def test_build_listing():
    l = build_listing(record(), image_path="/tmp/a.jpg")
    assert l.price_try == 120 and l.image_path == "/tmp/a.jpg"
    for needle in ("Oğuz Atay", "Tutunamayanlar", "İletişim", "2003", "9789754700114", "Çok iyi", "SHF-A1-20260101-001"):
        assert needle in l.description


def test_build_listing_requires_sku_and_price():
    with pytest.raises(ValueError):
        build_listing(record(sku=None))
    with pytest.raises(ValueError):
        build_listing(record(price=None))


def test_export(tmp_path):
    l = build_listing(record())
    out = export_listings([l], tmp_path / "ex", "Rafa/1 Eylül*")
    assert "/" not in out["csv_path"].split("ex/")[1]
    raw = open(out["csv_path"], "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert rows[0] == ["SKU", "Kitap Adı", "Yazar", "Yayınevi", "Basım Yılı", "ISBN",
                       "Fiyat (TL)", "Durum", "Kategori", "Açıklama", "Görsel"]
    assert rows[1][1] == "Tutunamayanlar" and rows[1][6] == "120"
    text = open(out["json_path"], encoding="utf-8").read()
    assert "Oğuz" in text and "\n  " in text
    assert json.loads(text)[0]["sku"] == "SHF-A1-20260101-001"


def test_publish_dry_run_and_real(tmp_path):
    l = build_listing(record())
    res = publish_listings([l], export_dir=tmp_path, batch_name="b1")
    assert res[0]["sku"] == l.sku and res[0]["status"] == "exported"
    with pytest.raises(NotImplementedError, match="API"):
        publish_listings([l], dry_run=False, export_dir=tmp_path, batch_name="b1")


@pytest.mark.parametrize("bad", ["=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd"])
def test_csv_formula_injection_neutralized(tmp_path, bad):
    l = build_listing(record(title=bad, author=bad, publisher=bad))
    out = export_listings([l], tmp_path, "inj")
    rows = list(csv.reader(open(out["csv_path"], encoding="utf-8-sig", newline="")))
    assert rows[1][1] == "'" + bad and rows[1][2] == "'" + bad and rows[1][3] == "'" + bad
    # normal metin ve fiyat değişmez
    assert rows[1][6] == "120" and rows[1][0] == "SHF-A1-20260101-001"

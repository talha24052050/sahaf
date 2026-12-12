from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from sahaf_ai.models import BookRecord
from sahaf_ai.tools.inventory import Inventory, normalize_text


@pytest.fixture
def inv(tmp_path):
    return Inventory(tmp_path / "sub" / "sahaf.db")


def rec(title="Çalıkuşu", author="Reşat Nuri Güntekin", **kw):
    return BookRecord(index=0, title=title, author=author, confidence=0.9, **kw)


def test_normalize_text():
    assert normalize_text("İSTANBUL'da ŞİİR, Öykü!") == "istanbul da siir oykü".replace("ü", "u")
    assert normalize_text("ÇALIKUŞU") == normalize_text("calikusu") == "calikusu"
    assert normalize_text("  Iğdır   ışık ") == "igdir isik"
    assert normalize_text(None) == ""


def test_next_sku_daily_increment(inv):
    d = date(2026, 3, 5)
    assert inv.next_sku("a-1 ", d) == "SHF-A1-20260305-001"
    assert inv.next_sku("A1", d) == "SHF-A1-20260305-002"
    assert inv.next_sku("A1", date(2026, 3, 6)) == "SHF-A1-20260306-001"
    assert inv.next_sku("B", d) == "SHF-B-20260305-001"


def test_next_sku_threaded_unique(inv):
    d = date(2026, 1, 1)
    with ThreadPoolExecutor(8) as ex:
        skus = list(ex.map(lambda _: inv.next_sku("T", d), range(40)))
    assert len(set(skus)) == 40


def test_add_get_list_status(inv):
    saved = inv.add_book(rec(), "shop")
    assert saved.sku and saved.sku.startswith("SHF-")
    assert inv.get_book(saved.sku) == saved
    assert inv.get_book("yok") is None

    kept = inv.add_book(rec(title="Kendi SKU", sku="MY-1"), "shop")
    assert kept.sku == "MY-1"

    inv.set_status("MY-1", "ready")
    assert inv.get_book("MY-1").status == "ready"
    assert [b.sku for b in inv.list_books("ready")] == ["MY-1"]
    assert len(inv.list_books()) == 2
    assert [b.sku for b in inv.list_books("needs_review")] == [saved.sku]
    with pytest.raises(KeyError):
        inv.set_status("yok", "ready")


def test_add_same_sku_updates(inv):
    inv.add_book(rec(sku="X"), "s")
    inv.add_book(rec(title="Yeni", sku="X"), "s")
    assert len(inv.list_books()) == 1
    assert inv.get_book("X").title == "Yeni"


def test_find_duplicate_by_isbn_precedence(inv):
    a = inv.add_book(rec(title="Başka Ad", isbn="9786053609445"), "s")
    inv.add_book(rec(title="Çalıkuşu", isbn="9780000000002"), "s")
    hit = inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin", isbn="978-605-360-944-5")
    assert hit["sku"] == a.sku


def test_find_duplicate_by_title_author(inv):
    saved = inv.add_book(rec(), "s")
    assert inv.find_duplicate("ÇALIKUŞU!", "reşat nuri güntekin")["sku"] == saved.sku
    assert inv.find_duplicate("calikusu", "RESAT NURI GUNTEKIN")["sku"] == saved.sku
    # yazar yalnızca bir tarafta varsa mükerrer sayılmaz (temkinli)
    assert inv.find_duplicate("Çalıkuşu", None) is None
    assert inv.find_duplicate("Çalıkuşu", "Başka Yazar") is None
    assert inv.find_duplicate("Yeşil Gece") is None
    assert inv.find_duplicate("") is None


def test_find_duplicate_empty_db(inv):
    assert inv.find_duplicate("x", isbn="123") is None


def test_find_duplicate_both_without_author(inv):
    saved = inv.add_book(rec(author=None), "s")
    assert inv.find_duplicate("Çalıkuşu", None)["sku"] == saved.sku
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin") is None


def test_find_duplicate_different_isbn_is_not_duplicate(inv):
    inv.add_book(rec(isbn="9786053609445"), "s")
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin", isbn="9780000000002") is None
    # birinde ISBN yoksa başlık+yazar yine eşleşir
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin") is not None


def test_find_duplicate_scoped_by_shop(inv):
    saved = inv.add_book(rec(isbn="9786053609445"), "s1")
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin", shop_id="s2") is None
    assert inv.find_duplicate("x", isbn="9786053609445", shop_id="s2") is None
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin", shop_id="s1")["sku"] == saved.sku
    assert inv.find_duplicate("Çalıkuşu", "Reşat Nuri Güntekin")["sku"] == saved.sku


def test_add_book_other_shop_sku_rejected(inv):
    inv.add_book(rec(sku="X1"), "s1")
    with pytest.raises(ValueError):
        inv.add_book(rec(title="Ele geçirme", sku="X1"), "s2")
    assert inv.get_book("X1").title == "Çalıkuşu"
    assert inv.get_shop_id("X1") == "s1"


def test_add_book_shelf_in_sku(inv):
    saved = inv.add_book(rec(), "s", shelf="B2")
    assert saved.sku.startswith("SHF-B2-")
    assert inv.add_book(rec(title="Başka"), "s").sku.startswith("SHF-GENEL-")

from __future__ import annotations

import pytest
from PIL import Image

from sahaf_ai.tools.media import store_image


@pytest.fixture
def img(tmp_path):
    p = tmp_path / "a.png"
    Image.new("RGB", (20, 20), (1, 2, 3)).save(p)
    return p


def test_store_and_dedupe(img, tmp_path):
    media = tmp_path / "media"
    r1 = store_image(img, media, "shop1")
    assert len(r1["media_id"]) == 16
    assert r1["path"] == str(media / "shop1" / f"{r1['media_id']}.png")
    assert r1["url"].startswith("file://")
    mtime = (media / "shop1" / f"{r1['media_id']}.png").stat().st_mtime_ns
    r2 = store_image(str(img), media, "shop1")
    assert r2 == r1
    assert (media / "shop1" / f"{r1['media_id']}.png").stat().st_mtime_ns == mtime
    assert len(list((media / "shop1").iterdir())) == 1


def test_different_shops_separate(img, tmp_path):
    media = tmp_path / "media"
    a = store_image(img, media, "a")
    b = store_image(img, media, "b")
    assert a["media_id"] == b["media_id"] and a["path"] != b["path"]


def test_rejects_non_image(tmp_path):
    f = tmp_path / "x.jpg"
    f.write_text("görsel değil")
    with pytest.raises(ValueError):
        store_image(f, tmp_path / "m", "s")
    assert not (tmp_path / "m").exists() or not any((tmp_path / "m").rglob("*.jpg"))


def test_missing_file(tmp_path):
    with pytest.raises(ValueError):
        store_image(tmp_path / "yok.png", tmp_path / "m", "s")

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PIL import Image

from sahaf_ai.models import SpineBox
from sahaf_ai.tools.image_ops import crop_spines, image_info, make_synthetic_shelf

BOOKS = [
    {"title": f"Çalıkuşu Şiirler {i}", "author": "Reşat Nuri Güntekin", "publisher": "İnkılâp"}
    for i in range(14)
]


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "raf.jpg"
    Image.new("RGB", (400, 200), (120, 100, 80)).save(path)
    return str(path)


def test_image_info(photo):
    assert image_info(photo) == {"width": 400, "height": 200, "format": "JPEG"}


def test_image_info_missing(tmp_path):
    with pytest.raises(ValueError):
        image_info(str(tmp_path / "yok.jpg"))


def test_crop_basic_and_rotation(photo, tmp_path):
    boxes = [
        SpineBox(index=0, x=0.0, y=0.0, w=0.5, h=0.5),  # 200x100: yatay kalır
        SpineBox(index=1, x=0.5, y=0.0, w=0.1, h=1.0),  # 40x200: döner -> 200x40
    ]
    out = tmp_path / "out" / "nested"
    result = crop_spines(photo, boxes, out)
    assert [b.index for b in result] == [0, 1]
    assert boxes[0].crop_path is None  # orijinal değişmedi
    name = Path(result[0].crop_path).name
    assert Path(result[0].crop_path).parent == out
    assert re.fullmatch(r"raf_[0-9a-f]{8}_spine_0\.jpg", name)
    # aynı ada sahip farklı kaynak dosyalar çakışmaz
    other = tmp_path / "baska"
    other.mkdir()
    Image.new("RGB", (400, 200), (1, 2, 3)).save(other / "raf.jpg")
    again = crop_spines(str(other / "raf.jpg"), boxes[:1], out)
    assert again[0].crop_path != result[0].crop_path
    with Image.open(result[0].crop_path) as im:
        assert im.size == (200, 100)
    with Image.open(result[1].crop_path) as im:
        assert im.size == (200, 40)
        assert im.format == "JPEG"


def test_crop_clamps_to_bounds(photo, tmp_path):
    box = SpineBox(index=0, x=0.9, y=0.9, w=0.5, h=0.5)  # taşıyor
    result = crop_spines(photo, [box], tmp_path / "o")
    with Image.open(result[0].crop_path) as im:
        assert im.size == (40, 20)


def test_crop_zero_area_raises(photo, tmp_path):
    box = SpineBox(index=3, x=1.0, y=0.0, w=0.1, h=0.5)  # tamamen dışarıda
    with pytest.raises(ValueError, match="3"):
        crop_spines(photo, [box], tmp_path / "o")


def test_crop_exif_orientation(tmp_path):
    img = Image.new("RGB", (400, 200), (200, 50, 50))
    exif = Image.Exif()
    exif[0x0112] = 6  # 90 derece döndür -> 200x400
    path = tmp_path / "exif.jpg"
    img.save(path, exif=exif)
    assert image_info(str(path))["width"] == 200
    result = crop_spines(str(path), [SpineBox(index=0, x=0, y=0, w=1, h=0.25)], tmp_path / "o")
    with Image.open(result[0].crop_path) as im:
        assert im.size == (200, 100)


def test_synthetic_shelf(tmp_path):
    out = make_synthetic_shelf(tmp_path / "sub" / "raf.jpg", BOOKS)
    assert isinstance(out, str)
    with Image.open(out) as im:
        assert im.size == (1600, 1000)
        # Düz bir görsel olmamalı
        assert len(im.resize((40, 25)).getcolors(maxcolors=1000)) > 20


def test_synthetic_shelf_few_and_many(tmp_path):
    assert make_synthetic_shelf(tmp_path / "a.jpg", [{"title": "Tek", "author": "X"}])
    assert make_synthetic_shelf(tmp_path / "b.jpg", BOOKS * 3)
    assert make_synthetic_shelf(tmp_path / "c.jpg", [])

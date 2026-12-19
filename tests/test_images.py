from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QImage

from empremote import images
from empremote.cache import Cache


@pytest.mark.parametrize(
    "width,height,expected",
    [(1200, 800, "Landscape"), (800, 800, "Landscape"), (800, 1200, "Portrait")],
)
def test_cover_orientation(width, height, expected):
    cover = QImage(width, height, QImage.Format_RGB32)
    assert images.cover_orientation(cover) == expected


@pytest.mark.parametrize(
    "preset, edge",
    [("Best", 2560), ("High", 1920), ("Medium", 1280), ("Low", 832), ("Smallest", 512)],
)
def test_cache_quality(monkeypatch, preset, edge):
    cache = Cache(":memory:", image_quality=preset)
    original = b"P6\n1500 3000\n255\n" + b"abc" * (1500 * 3000)
    request = Mock(return_value=nullcontext(Mock(status=200, read=lambda: original)))
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    data, hit = images.image(cache, "cover", 1, 0, 1, report=Mock())
    assert not hit
    assert data[8:12] == b"WEBP"
    assert len(data) < len(original)
    decoded = QImage.fromData(data)
    assert (decoded.width(), decoded.height()) == (edge // 2, edge)
    assert images.image(cache, "cover", 1, 0, 1, report=Mock()) == (data, True)
    request.assert_called_once()


def test_small_images_keep_dimensions_and_alpha():
    source = QImage(48, 24, QImage.Format_ARGB32)
    source.fill(0x80112233)
    decoded = QImage.fromData(images.encode_image(source, "Medium"))
    assert decoded.size() == source.size()
    assert decoded.pixelColor(0, 0).alpha() == 128

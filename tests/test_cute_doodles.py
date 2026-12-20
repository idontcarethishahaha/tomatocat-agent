import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QPainter

import cute_doodles as cd


@pytest.fixture(scope="module")
def app():
    return QGuiApplication.instance() or QGuiApplication([])


def _canvas(width=96, height=96) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    return image


def _paint(image: QImage, callback) -> QImage:
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    try:
        callback(painter)
    finally:
        painter.end()
    return image


def _opaque_pixels(image: QImage) -> int:
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 0:
                total += 1
    return total


@pytest.mark.parametrize("kind", cd.DOODLE_KINDS)
def test_each_doodle_draws_something(app, kind):
    image = _paint(_canvas(), lambda p: cd.draw_doodle(p, kind, 48, 48, 30))
    assert _opaque_pixels(image) > 100


def test_doodle_seed_is_deterministic(app):
    first = _paint(_canvas(), lambda p: cd.draw_doodle(p, "star", 48, 48, 30, seed=7))
    second = _paint(_canvas(), lambda p: cd.draw_doodle(p, "star", 48, 48, 30, seed=7))

    samples = [(x, y) for x in range(8, 90, 9) for y in range(8, 90, 9)]
    assert [first.pixelColor(x, y).rgba() for x, y in samples] == [
        second.pixelColor(x, y).rgba() for x, y in samples
    ]


def test_unknown_doodle_raises(app):
    with pytest.raises(ValueError, match="未知贴纸"):
        _paint(_canvas(), lambda p: cd.draw_doodle(p, "dragon", 48, 48, 20))


@pytest.mark.parametrize("kind", cd.PATTERN_KINDS)
def test_pattern_fills_rect(app, kind):
    image = _paint(
        _canvas(64, 64),
        lambda p: cd.draw_pattern(p, QRectF(0, 0, 64, 64), kind, cell=12),
    )

    colors = {
        image.pixelColor(x, y).name()
        for x in range(0, 64, 3)
        for y in range(0, 64, 3)
    }
    assert image.pixelColor(0, 0).alpha() == 255
    assert len(colors) > 1


def test_stitches_and_wobbly_rect(app):
    image = _paint(
        _canvas(),
        lambda p: (
            cd.draw_wobbly_rect(p, QRectF(12, 12, 72, 72), seed=1),
            cd.draw_stitches(p, 12, 48, 84, 48, seed=2),
        ),
    )
    assert _opaque_pixels(image) > 50


def test_doodle_pixmap_is_transparent_and_sized(app):
    pixmap = cd.doodle_pixmap("flower", size=40, scale=2)
    assert not pixmap.isNull()
    assert pixmap.width() == 80 and pixmap.height() == 80

    image = pixmap.toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert _opaque_pixels(image) > 100


@pytest.mark.parametrize("kind", cd.STAMP_KINDS)
def test_stamp_pixmap_draws_ink(app, kind):
    pixmap = cd.stamp_pixmap(kind, size=60, scale=2)
    assert not pixmap.isNull()
    assert pixmap.width() == 120 and pixmap.height() == 120

    image = pixmap.toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert _opaque_pixels(image) > 200


def test_unknown_stamp_raises(app):
    with pytest.raises(ValueError, match="未知印章"):
        _paint(_canvas(), lambda p: cd.draw_stamp(p, "cat", 48, 48, 30))

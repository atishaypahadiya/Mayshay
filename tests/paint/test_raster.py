"""Rasterization: the display list turned into pixels.

`paint.raster` consumes a flat list and knows nothing about boxes, styles
or the DOM, so every fixture here is a hand-built list. That is the payoff
of the display-list split: these tests need no HTML, no cascade and no
layout, and they read a pixel to check a pixel.

The font seam has its own file (`test_font_agreement.py`) and it is where
the verification discipline in this phase lives. What is left here is
checkable by eye in a PNG, which is why it is checked cheaply.
"""

from __future__ import annotations

from collections import Counter

import pytest

from mayshay.layout.geometry import Rect
from mayshay.paint.displaylist import Background, Border, Text
from mayshay.paint.raster import (
    CANVAS,
    MAX_CANVAS_HEIGHT,
    Canvas,
    canvas_for,
    draw,
    glyph_positions,
)

OPAQUE_RED = (255, 0, 0, 1.0)
OPAQUE_BLUE = (0, 0, 255, 1.0)
OPAQUE_BLACK = (0, 0, 0, 1.0)
NONE4 = (0.0, 0.0, 0.0, 0.0)
TRANSPARENT4 = ((0, 0, 0, 0.0),) * 4


def test_an_empty_list_gives_a_white_canvas():
    image = draw([], Canvas(10, 10))
    assert image.getpixel((5, 5)) == CANVAS


def test_a_background_fills_its_rect_and_nothing_beyond_it():
    items = [Background(Rect(10.0, 20.0, 30.0, 40.0), OPAQUE_RED)]
    image = draw(items, Canvas(100, 100))
    assert image.getpixel((10, 20)) == (255, 0, 0)
    assert image.getpixel((39, 59)) == (255, 0, 0)
    assert image.getpixel((9, 20)) == CANVAS
    assert image.getpixel((40, 20)) == CANVAS
    assert image.getpixel((10, 60)) == CANVAS


def test_later_items_paint_over_earlier_ones():
    """The list is drawn in the order it is given. `raster` does not sort,
    filter or reason about it -- ordering was decided in `displaylist`."""
    rect = Rect(0.0, 0.0, 10.0, 10.0)
    image = draw([Background(rect, OPAQUE_RED), Background(rect, OPAQUE_BLUE)], Canvas(20, 20))
    assert image.getpixel((5, 5)) == (0, 0, 255)


def test_borders_are_mitred_at_the_corner():
    """Two overlapping rectangles are not a mitre.

    With a 20px red top and a 20px blue left, CSS 2.1 section 8.5.1 splits
    the corner on the diagonal: the pixel just above the diagonal is the
    top's colour and the one just below it is the left's. Rectangles would
    paint whichever went last over the whole 20x20 square, so this fixture
    distinguishes the two and a thin-border fixture would not.
    """
    item = Border(
        Rect(0.0, 0.0, 100.0, 100.0),
        (20.0, 0.0, 0.0, 20.0),
        (OPAQUE_RED, NONE4, NONE4, OPAQUE_BLUE),
    )
    image = draw([item], Canvas(100, 100))
    assert image.getpixel((14, 5)) == (255, 0, 0)
    assert image.getpixel((5, 14)) == (0, 0, 255)


def test_a_zero_width_edge_draws_nothing():
    item = Border(
        Rect(0.0, 0.0, 50.0, 50.0), (0.0, 0.0, 0.0, 0.0), (OPAQUE_RED,) * 4
    )
    image = draw([item], Canvas(50, 50))
    assert image.getbbox() is None or image.getpixel((25, 25)) == CANVAS


def test_text_puts_ink_above_its_baseline_and_none_below_the_descender():
    item = Text(x=10.0, baseline=50.0, text="Hxm", font_size=16.0, color=OPAQUE_BLACK)
    image = draw([item], Canvas(200, 100)).convert("L")
    box = image.point(lambda v: 255 - v).getbbox()
    assert box is not None
    left, top, right, bottom = box
    # `H` starts at the pen; ink cannot begin left of it.
    assert left >= 9
    # Cap height is under the ascent, and no glyph here descends.
    assert top > 50 - 16.0
    assert bottom <= 51


def test_the_canvas_is_the_viewport_wide_and_the_document_tall():
    items = [Background(Rect(0.0, 0.0, 100.0, 640.0), OPAQUE_RED)]
    metrics: Counter[str] = Counter()
    canvas = canvas_for(items, 1280.0, metrics=metrics)
    assert (canvas.width, canvas.height) == (1280, 640)
    assert metrics["paint_document_height"] == 640
    assert metrics["paint_canvas_clipped"] == 0


def test_a_taller_document_is_clipped_and_says_so():
    """A short image and a short page are different findings."""
    tall = float(MAX_CANVAS_HEIGHT + 500)
    items = [Background(Rect(0.0, 0.0, 100.0, tall), OPAQUE_RED)]
    metrics: Counter[str] = Counter()
    canvas = canvas_for(items, 1280.0, metrics=metrics)
    assert canvas.height == MAX_CANVAS_HEIGHT
    assert metrics["paint_document_height"] == MAX_CANVAS_HEIGHT + 500
    assert metrics["paint_canvas_clipped"] == 1


def test_items_past_the_bottom_of_the_canvas_are_counted_not_drawn():
    items = [
        Background(Rect(0.0, 0.0, 10.0, 10.0), OPAQUE_RED),
        Background(Rect(0.0, 500.0, 10.0, 10.0), OPAQUE_BLUE),
    ]
    metrics: Counter[str] = Counter()
    draw(items, Canvas(100, 100), metrics=metrics)
    assert metrics["paint_items_drawn"] == 1
    assert metrics["paint_items_offscreen"] == 1


def test_glyph_positions_advance_by_the_fonts_own_units():
    """`docs/fonts.md`'s spot-check advances, at 16px, through the pen.

    `x` is 1024 units and `0` is 1139, so the second glyph of `x0` starts
    exactly 8px along and the third position is 8 + 8.8984375.
    """
    positions = glyph_positions("x0", 0.0, 16.0)
    assert [pen for _, pen in positions] == pytest.approx([0.0, 8.0])
    assert glyph_positions("x0|", 0.0, 16.0)[2][1] == pytest.approx(16.8984375)


def test_a_missing_glyph_advances_by_notdef_exactly_as_layout_charged_it():
    """U+4E2D has no glyph in Liberation Sans 2.1.5.

    Written as an escape, per CLAUDE.md. `.notdef` is 1536 units, 12.0px at
    16px, which is what `layout.text` charged the same character -- so a
    line layout thought fitted still fits, and a missing glyph does not
    silently pull the rest of the run left.
    """
    positions = glyph_positions("\u4e2d|", 0.0, 16.0)
    assert positions[1][1] == pytest.approx(12.0)

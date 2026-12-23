"""Rasterization: a display list in, a PNG out.

This module knows nothing about boxes, styles or the DOM. It consumes the
flat list `paint.displaylist` produced and draws it with Pillow, which
`CLAUDE.md` permits in `paint/` **for rasterization only**.

## Pillow is never asked how wide text is

`docs/measurement-hazards.md` instance two, and it is not hypothetical
here: Pillow hints every glyph to a whole-pixel advance, so it lays
`"Hello world"` out in 81.0px at 16px where the font's own `hmtx` table
says 79.1406. That is 2.3% over eleven glyphs, and it compounds -- a run
handed to `ImageDraw.text` as a string would drift steadily right of the
box `layout` measured for it and overflow.

So this module **places every glyph itself**, at the cumulative advance
`layout.text` computes, accumulating in integer font units exactly as
`layout.text.advance_units` does and converting once. The pen position at
glyph *n* is therefore bit-for-bit the number `measure()` would return for
the first *n* characters. Pillow is left with one job -- turn one
character into one bitmap at one sub-pixel offset -- and no arithmetic.

The cost is one `ImageDraw.text` call per character instead of per run,
measured at 13.3us against 11.0us -- 20% slower per character. Whole-page
cost, measured on the three largest corpus pages at a 1280x8000 canvas:
0.56s for RFC 9110, 0.50s for `docs.python.org/3/library/stdtypes.html`,
0.33s for the PostgreSQL string-functions page. The 79-page run is 95s
end to end including parse, cascade and layout.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

from mayshay.layout.text import FONT_PATH, font_metrics
from mayshay.paint.displaylist import Background, Border, PaintItem, Text

#: The initial containing block's background. CSS 2.1 section 14.2 makes
#: the canvas transparent and leaves its colour to the UA; every browser
#: paints white, and a PNG has to be *something*.
CANVAS: tuple[int, int, int] = (255, 255, 255)

#: A rendered page taller than this is drawn to this height and the rest is
#: dropped. 79 pages at a full document height would be gigabytes of PNG
#: for content nobody looks at; the top of a page is what makes it
#: recognizable. Counted in `paint_canvas_clipped`, with the true document
#: height alongside it in `paint_document_height`, so the clip is a number
#: rather than a silently short image.
MAX_CANVAS_HEIGHT = 8000

COUNTER_NAMES: tuple[str, ...] = (
    "paint_canvas_width",
    "paint_canvas_height",
    "paint_document_height",
    "paint_canvas_clipped",
    "paint_items_drawn",
    "paint_items_offscreen",
    "paint_text_below_one_pixel",
    "paint_rect_degenerate",
)

_FONTS: dict[int, ImageFont.FreeTypeFont] = {}


#: FreeType raises `OSError: invalid ppem value` outside this range, and
#: the corpus reaches the bottom of it: `standardebooks.org` cascades a
#: `font-size: 0` onto a real element, and 17 other pages carry boxes whose
#: used width or height is zero. Both ends are clamped and counted rather
#: than allowed to raise -- a page that does not rasterize is a page nobody
#: can look at, and the merge gate is about termination.
MIN_RASTER_FONT_PX = 1.0
MAX_RASTER_FONT_PX = 1600.0


def _font(font_size: float) -> ImageFont.FreeTypeFont:
    """The pinned font at one size, cached.

    Keyed on the size quantised to 1/16px. Pillow's FreeType wrapper takes
    a size in whole 1/64 units internally and building a face is not free,
    so a page with 400 nominally distinct fractional sizes would otherwise
    build 400 faces to draw glyphs that differ by nothing visible. The
    quantisation affects **only the bitmap**: every pen position still
    comes from `layout.text`'s exact fractional advance.
    """
    key = round(min(max(font_size, MIN_RASTER_FONT_PX), MAX_RASTER_FONT_PX) * 16)
    font = _FONTS.get(key)
    if font is None:
        font = ImageFont.truetype(str(FONT_PATH), key / 16)
        _FONTS[key] = font
    return font


@dataclass(frozen=True)
class Canvas:
    width: int
    height: int


def canvas_for(
    items: list[PaintItem], viewport_width: float, *, metrics: Counter[str] | None = None
) -> Canvas:
    """The image size for a display list.

    Width is the viewport's -- the initial containing block is what layout
    laid the page out against, and a page that overflows it horizontally is
    overflowing, not wider. Height is the document's: the lowest edge any
    item reaches, which is the box tree's own answer and not a guess.
    """
    counters = metrics if metrics is not None else Counter()
    bottom = 0.0
    for item in items:
        if isinstance(item, (Background, Border)):
            bottom = max(bottom, item.rect.bottom)
        else:
            bottom = max(bottom, item.baseline + item.font_size)
    width = max(1, int(round(viewport_width)))
    document_height = max(1, int(round(bottom)))
    height = min(document_height, MAX_CANVAS_HEIGHT)
    counters["paint_canvas_width"] = width
    counters["paint_canvas_height"] = height
    counters["paint_document_height"] = document_height
    counters["paint_canvas_clipped"] = 1 if document_height > height else 0
    return Canvas(width, height)


def draw(
    items: list[PaintItem],
    canvas: Canvas,
    *,
    metrics: Counter[str] | None = None,
) -> Image.Image:
    """Draw a display list, in the order it is given, onto a white canvas.

    The list is already in paint order. This function does not sort it,
    filter it or reason about it; the whole point of the display list layer
    is that ordering is decided before any pixel exists.
    """
    counters = metrics if metrics is not None else Counter()
    for name in (
        "paint_items_drawn",
        "paint_items_offscreen",
        "paint_text_below_one_pixel",
        "paint_rect_degenerate",
    ):
        counters.setdefault(name, 0)
    image = Image.new("RGB", (canvas.width, canvas.height), CANVAS)
    surface = ImageDraw.Draw(image, "RGBA")
    for item in items:
        if isinstance(item, (Background, Border)):
            if _offscreen_rect(item.rect, canvas, counters):
                continue
            if item.rect.width <= 0.0 or item.rect.height <= 0.0:
                # A zero-area border box. It has no pixels by definition,
                # and Pillow raises rather than drawing nothing, so this is
                # counted here instead of being discovered by a traceback
                # on 17 of the 79 corpus pages.
                counters["paint_rect_degenerate"] += 1
                continue
            if isinstance(item, Background):
                _draw_background(surface, item)
            else:
                _draw_border(surface, item)
        else:
            if item.baseline < -item.font_size * 2 or item.baseline > canvas.height + (
                item.font_size * 2
            ):
                counters["paint_items_offscreen"] += 1
                continue
            if item.font_size < MIN_RASTER_FONT_PX:
                # `font-size: 0` is real -- `standardebooks.org` cascades
                # one onto a live element -- and FreeType will not build a
                # face below 1ppem. Nothing is visible at that size either
                # way; the divergence is that Chrome would draw nothing and
                # so do we, which is the one case where clamping and
                # correctness agree.
                counters["paint_text_below_one_pixel"] += 1
                continue
            _draw_text(surface, item)
        counters["paint_items_drawn"] += 1
    return image


def _offscreen_rect(rect, canvas: Canvas, metrics: Counter[str]) -> bool:
    if rect.bottom < 0 or rect.y > canvas.height or rect.right < 0 or rect.x > canvas.width:
        metrics["paint_items_offscreen"] += 1
        return True
    return False


def _rgba(color) -> tuple[int, int, int, int]:
    r, g, b, a = color
    return (int(r), int(g), int(b), max(0, min(255, int(round(a * 255)))))


def _draw_background(surface: ImageDraw.ImageDraw, item: Background) -> None:
    """A filled border box.

    Pillow's `rectangle` is inclusive of both corners, so the second one is
    a pixel back from the box's right and bottom edges. `max()` keeps that
    from inverting on a box narrower or shorter than one pixel -- a 0.4px
    hairline rule is common and must still put ink somewhere.
    """
    rect = item.rect
    surface.rectangle(
        (
            rect.x,
            rect.y,
            max(rect.x, rect.right - 1),
            max(rect.y, rect.bottom - 1),
        ),
        fill=_rgba(item.color),
    )


def _draw_border(surface: ImageDraw.ImageDraw, item: Border) -> None:
    """Four mitred edges.

    Polygons rather than rectangles, because CSS 2.1 section 8.5.1 mitres
    adjacent borders at the corner and two overlapping rectangles do not:
    with a 20px red top and a 20px blue left, the corner is a diagonal
    split, and drawing rectangles paints whichever went last over the whole
    square. Cheap to get right, and visible on any page with thick coloured
    borders.
    """
    rect = item.rect
    top, right, bottom, left = item.widths
    x0, y0 = rect.x, rect.y
    x1, y1 = rect.right, rect.bottom
    ix0, iy0 = x0 + left, y0 + top
    ix1, iy1 = x1 - right, y1 - bottom
    colors = item.colors
    if top > 0:
        surface.polygon(
            [(x0, y0), (x1, y0), (ix1, iy0), (ix0, iy0)], fill=_rgba(colors[0])
        )
    if right > 0:
        surface.polygon(
            [(x1, y0), (x1, y1), (ix1, iy1), (ix1, iy0)], fill=_rgba(colors[1])
        )
    if bottom > 0:
        surface.polygon(
            [(x1, y1), (x0, y1), (ix0, iy1), (ix1, iy1)], fill=_rgba(colors[2])
        )
    if left > 0:
        surface.polygon(
            [(x0, y1), (x0, y0), (ix0, iy0), (ix0, iy1)], fill=_rgba(colors[3])
        )


def glyph_positions(text: str, x: float, font_size: float) -> list[tuple[str, float]]:
    """`(character, pen x)` for every glyph in `text`.

    The pen advances by the font's own `hmtx` advance, accumulated in
    integer font units and converted once, which is exactly what
    `layout.text.advance_units` does. Two consequences worth stating: the
    position of the *n*-th glyph equals `x + measure(text[:n])` to the last
    bit, and no Pillow number enters the arithmetic at any point.

    Characters with no glyph in this font advance by `.notdef`'s width --
    the same 1536 units layout charged them -- so a missing glyph moves the
    rest of the run by the same amount in both stages, and a line that
    layout thought fit still fits.
    """
    font = font_metrics()
    scale = font_size / font.units_per_em
    out: list[tuple[str, float]] = []
    units = 0
    for ch in text:
        out.append((ch, x + units * scale))
        advance, _ = font.advance(ord(ch))
        units += advance
    return out


def _draw_text(surface: ImageDraw.ImageDraw, item: Text) -> None:
    font = _font(item.font_size)
    fill = _rgba(item.color)
    for ch, pen in glyph_positions(item.text, item.x, item.font_size):
        if ch.isspace():
            continue
        surface.text((pen, item.baseline), ch, font=font, fill=fill, anchor="ls")

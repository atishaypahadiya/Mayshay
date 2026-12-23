"""The paint stage: a laid-out box tree in, a PNG out.

    layout box tree  ->  paint.displaylist  ->  [PaintItem]  ->  paint.raster  ->  PNG

Two modules and one seam. `displaylist` decides **what** and **in what
order**, touching no pixels and importing no Pillow. `raster` decides
**how**, knowing nothing about boxes, styles or the DOM. Paint order is
therefore an assertion about a list rather than an inspection of an image.

`render()` is the whole stage in one call. It returns the image and this
stage's counters; writing them is a driver's job, per the note at the top
of `mayshay/metrics.py`.
"""

from __future__ import annotations

from collections import Counter
from typing import Iterable

from mayshay.paint import displaylist as displaylist_module
from mayshay.paint import raster as raster_module
from mayshay.paint.displaylist import (
    Background,
    Border,
    PaintItem,
    Text,
    build,
    count_ignored_properties,
    paint_order_key,
)
from mayshay.paint.raster import Canvas, canvas_for, draw

COUNTER_NAMES: tuple[str, ...] = (
    displaylist_module.COUNTER_NAMES + raster_module.COUNTER_NAMES
)

__all__ = [
    "Background",
    "Border",
    "Canvas",
    "PaintItem",
    "Text",
    "build",
    "canvas_for",
    "count_ignored_properties",
    "draw",
    "paint_order_key",
    "render",
    "COUNTER_NAMES",
]


def render(
    root,
    viewport,
    *,
    document=None,
    css_sources: Iterable[str] = (),
):
    """Paint a laid-out box tree. Returns `(image, metrics)`.

    `document` and `css_sources` are optional and feed only the
    out-of-scope property counters -- see `count_ignored_properties` for
    why those are declaration counts rather than box counts, and why the
    plan's sentence about them was wrong.
    """
    metrics: Counter[str] = Counter()
    for name in COUNTER_NAMES:
        metrics[name] = 0
    items = build(root, metrics=metrics)
    count_ignored_properties(document, css_sources, metrics=metrics)
    canvas = canvas_for(items, viewport.width_px, metrics=metrics)
    image = draw(items, canvas, metrics=metrics)
    return image, metrics

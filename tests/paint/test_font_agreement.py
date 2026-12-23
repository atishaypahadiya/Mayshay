"""The font seam: paint's glyph positions against `layout.text.measure()`.

**This is the one place in Phase 4 that carries verification discipline**,
and the plan says why: text that is 0.7% too wide looks fine in a PNG and
overflows a table cell forty lines down. Everything else this phase
produces is checkable by eye; this is not.

It has already gone wrong once on this project. `docs/measurement-hazards.md`
instance two is `PIL.getlength`'s integer advances, and the same divergence
is still there in Pillow 12.3.0 with FreeType 2.14.3 -- measured, not
recalled:

    "Hello world" at 16px    hmtx 79.1406    Pillow 81.0     +2.35%
    "0"                      hmtx  8.8984    Pillow  9.0
    "M"                      hmtx 13.3281    Pillow 13.0

So `paint.raster` never hands Pillow a string. It places every glyph at the
pen position `layout.text` computes and leaves Pillow one job: turn one
character into one bitmap at one sub-pixel offset.

## The two measurements, and where each tolerance comes from

Both are taken off **rendered pixels**, never off a returned number, so
neither is the same arithmetic checking itself.

### 1. Accumulation -- `test_the_pen_lands_where_measure_says`

Render `S` with `raster.glyph_positions`, and separately render only `S`'s
**last character** at `x + measure(S[:-1])` -- `measure()` called directly,
which is layout's own function and a different arithmetic path from the
rasterizer's integer-unit accumulator. Compare the two images' right-most
inked column. Identical placement means an identical bitmap and therefore
an identical column, so any accumulation drift shows up whole.

**Tolerance: 1 pixel, derived as follows.** Pillow quantises a glyph
origin's fractional part to 1/64 px. Two pen positions land in the same
1/64 bucket -- and so produce byte-identical bitmaps -- unless they differ
by at least 1/64 = 0.015625 px, which is twelve orders of magnitude above
the ~1e-13 float error separating these two paths. A one-bucket
disagreement can move the last inked column by at most one pixel. So one
pixel is the largest residual a *correct* implementation can produce, and
anything larger is a real divergence.

**Measured: exactly 0 on all 540 probes** (9 strings x 10 font sizes x 6
fractional pen origins). An exactly-clean result is a claim about the
instrument until a probe proves otherwise -- CLAUDE.md -- so
`test_the_probe_can_see_a_divergence` is the negative control: the same
comparison with the string handed to Pillow in one call exceeds the
tolerance on 53% of those probes and reaches 13 px.

### 2. Absolute placement -- `test_ink_lands_where_the_outline_says`

The pen being right is not the same as the ink being right. This one
compares the rendered right-most inked column against the right edge
predicted from the font's **`glyf`** outlines -- `hmtx` advances for all
but the last glyph, plus that glyph's `xMax` -- which is a different table
from the one paint measures with.

**Tolerance: 1.5 px, derived from measurement.** The residual here is the
rasterizer's own ink-versus-outline error: hinting moves a stem, and
antialiasing spills into the pixel that contains the outline edge. Measured
over **1,617 single-glyph probes** (21 glyphs x 11 font sizes x 7
fractional pen origins), where no accumulation is possible and the residual
is therefore purely rasterization: minimum -0.2969 px, maximum +1.4922 px,
mean +0.6114. 1.5 is that maximum rounded up to the next half pixel.

The derivation matters more than the number. Both are measured over a
population that *cannot contain the defect being tested for*, and then
applied to one that can -- so widening either one later is a visible claim
that the rasterizer changed, not a quiet way to make a failure go away
(`docs/measurement-hazards.md` instance 26).
"""

from __future__ import annotations

import pytest
from PIL import Image, ImageDraw, ImageFont

from mayshay.cssparse.cascade import ComputedStyle
from mayshay.cssparse.values import Length
from mayshay.layout.text import FONT_PATH, font_metrics, measure
from mayshay.paint import raster

#: See the module docstring, section 1. One 1/64-px sub-pixel bucket.
ACCUMULATION_TOLERANCE_PX = 1

#: See the module docstring, section 2. Measured max +1.4922 over 1,617
#: single-glyph probes, rounded up to the next half pixel.
INK_TOLERANCE_PX = 1.5

STRINGS = (
    "Hello world",
    "The quick brown fox jumps over the lazy dog",
    "Wikipedia",
    "AV",
    "To",
    "mmmmmmmmmmmmmmmmmmmm",
    "iiiiiiiiiiiiiiiiiiiiiiiiiiiiii",
    "Example Domain",
    "algorithms interviews: theory vs. practice",
)

SIZES = (8, 10, 12, 13, 16, 17, 20, 24, 32, 48)

#: Fractional origins on purpose. A pen that only ever starts on a whole
#: pixel cannot tell an exact placement from one that rounds, and every
#: real line box on the corpus starts at a fraction.
ORIGINS = (0.0, 0.25, 0.5, 0.75, 3.1416, 100.6)

_CANVAS = (6000, 300)
_BASELINE = 200


def _style(size: float) -> ComputedStyle:
    style = ComputedStyle()
    style.font_size = Length(size, "px")
    return style


def _ink_right(pairs, size: float) -> int | None:
    """The column one past the right-most inked pixel, or None for blank."""
    image = Image.new("L", _CANVAS, 0)
    surface = ImageDraw.Draw(image)
    font = raster._font(size)
    for ch, pen in pairs:
        if ch.isspace():
            continue
        surface.text((pen, _BASELINE), ch, font=font, fill=255, anchor="ls")
    box = image.getbbox()
    return None if box is None else box[2]


def _ink_right_of_pillow_string(text: str, x: float, size: float) -> int | None:
    """The same measurement with the whole string handed to Pillow.

    The negative control, and nothing in `src/mayshay/` may do this.
    """
    image = Image.new("L", _CANVAS, 0)
    surface = ImageDraw.Draw(image)
    # Pinned: Pillow picks RAQM where fribidi is installed (GitHub's Linux
    # runners), and RAQM drifts far less than the BASIC layout this control
    # is about, so the default made the result depend on the machine.
    font = raster._font(size).font_variant(layout_engine=ImageFont.Layout.BASIC)
    surface.text((x, _BASELINE), text, font=font, fill=255, anchor="ls")
    box = image.getbbox()
    return None if box is None else box[2]


def _probes():
    for size in SIZES:
        for origin in ORIGINS:
            for text in STRINGS:
                yield text, origin, size


def test_the_pen_lands_where_measure_says():
    """Accumulated glyph placement equals `measure()`, measured in pixels.

    See the module docstring, section 1, for the tolerance's derivation.
    """
    worst = []
    for text, origin, size in _probes():
        ours = _ink_right(raster.glyph_positions(text, origin, size), size)
        reference = _ink_right(
            [(text[-1], origin + measure(text[:-1], _style(size)))], size
        )
        assert ours is not None and reference is not None
        worst.append((abs(ours - reference), size, origin, text))
    worst.sort()
    assert worst, "the probe set is empty"
    assert worst[-1][0] <= ACCUMULATION_TOLERANCE_PX, (
        f"{sum(1 for w in worst if w[0] > ACCUMULATION_TOLERANCE_PX)} of "
        f"{len(worst)} probes drift more than {ACCUMULATION_TOLERANCE_PX}px "
        f"from measure(); worst {worst[-1]}"
    )


def test_the_probe_can_see_a_divergence():
    """The negative control for the test above.

    `test_the_pen_lands_where_measure_says` reads exactly 0 on every probe,
    and CLAUDE.md treats an exactly-clean result as a claim about the
    instrument until something proves otherwise. This is that proof: swap
    the one line -- hand Pillow the string instead of placing the glyphs --
    and the same probe set breaks the same tolerance on a large share of
    its members. If this test ever stops failing to find divergence, the
    measurement above has stopped measuring anything.
    """
    exceeding = 0
    worst = 0
    total = 0
    for text, origin, size in _probes():
        total += 1
        pillow = _ink_right_of_pillow_string(text, origin, size)
        reference = _ink_right(
            [(text[-1], origin + measure(text[:-1], _style(size)))], size
        )
        drift = abs(pillow - reference)
        worst = max(worst, drift)
        if drift > ACCUMULATION_TOLERANCE_PX:
            exceeding += 1
    assert total == len(STRINGS) * len(SIZES) * len(ORIGINS)
    assert exceeding > total // 4, (
        "Pillow's own string layout no longer diverges from measure() on "
        f"this probe set ({exceeding} of {total} exceed "
        f"{ACCUMULATION_TOLERANCE_PX}px, worst {worst}px), so the "
        "accumulation test above proves nothing"
    )


def test_ink_lands_where_the_outline_says():
    """Rendered ink against the `glyf` table, a different source from `hmtx`.

    See the module docstring, section 2, for the tolerance's derivation.
    """
    from fontTools.ttLib import TTFont

    font = TTFont(str(FONT_PATH))
    glyf = font["glyf"]
    cmap = font.getBestCmap()
    metrics = font_metrics()

    worst = []
    for text, origin, size in _probes():
        glyph = glyf[cmap[ord(text[-1])]]
        expected = (
            origin
            + measure(text[:-1], _style(size))
            + glyph.xMax * size / metrics.units_per_em
        )
        ours = _ink_right(raster.glyph_positions(text, origin, size), size)
        worst.append((abs(ours - expected), size, origin, text))
    font.close()
    worst.sort()
    assert worst, "the probe set is empty"
    assert worst[-1][0] <= INK_TOLERANCE_PX, (
        f"ink lands {worst[-1][0]:.4f}px from the outline the font's glyf "
        f"table predicts, over the tolerance {INK_TOLERANCE_PX}px derived "
        f"from single-glyph probes; worst {worst[-1]}"
    )


@pytest.mark.parametrize(
    "text,expected_units",
    [("Hello world", 10130), ("Wikipedia", 8878), ("x", 1024), ("M", 1706)],
)
def test_paint_measures_in_the_same_units_layout_does(text, expected_units):
    """`docs/fonts.md`'s sample advances, reached through paint's pen.

    A fixture in the strict sense: if these move, the font file changed,
    and `CLAUDE.md` says every layout number on this project changes with
    it. Paint's pen positions are asserted rather than `measure()`'s
    return, so this fails if paint ever stops using the font's own units.
    """
    metrics = font_metrics()
    positions = raster.glyph_positions(text + "|", 0.0, 16.0)
    assert positions[-1][1] == pytest.approx(
        expected_units * 16.0 / metrics.units_per_em
    )
    assert positions[-1][1] == pytest.approx(measure(text, _style(16.0)))

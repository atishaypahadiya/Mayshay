"""The display list: a flat, ordered, immutable description of what to draw.

    layout box tree  ->  paint.displaylist  ->  [PaintItem]  ->  paint.raster  ->  PNG

This module walks a laid-out box tree and emits `PaintItem`s. **It touches
no pixels and imports no Pillow**, which is the point of the split:

* Paint order becomes an assertion about a list, which is a cheaper and
  sharper test than looking at a PNG for it.
* Stacking contexts, if they are ever implemented, land in exactly one
  place -- here, in `paint_order_key`.
* The out-of-scope list (`border-radius`, `box-shadow`, gradients, images,
  `opacity`, transforms) becomes additive: a new item type and a new draw
  case, not a change to how the walk works.

Colours leave here as plain `(r, g, b, a)` integer/float tuples and
rectangles as `layout.geometry.Rect`, so `paint.raster` never sees a
`ComputedStyle`, a `Box` or a DOM `Node`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from mayshay.cssparse.values import Color, Keyword
from mayshay.dom.node import Element, Node
from mayshay.layout.boxtree import Box
from mayshay.layout.geometry import Rect
from mayshay.layout.text import font_metrics, line_metrics
from mayshay.layout.used import style_of, text_style_of

RGBA = tuple[int, int, int, float]

TRANSPARENT: RGBA = (0, 0, 0, 0.0)

#: CSS 2.1 section 17.6.2 / Backgrounds 3: `none` and `hidden` draw nothing.
_INVISIBLE_BORDER_STYLES = frozenset({"none", "hidden"})

#: Everything else this engine draws as `solid`, and counts.
_SOLID = "solid"

#: Replaced elements whose content this engine does not load. Their boxes
#: are laid out (usually at zero intrinsic size) and their content is
#: absent from the raster; counted so a missing logo is attributable.
REPLACED_TAGS = frozenset({
    "img", "svg", "canvas", "video", "audio", "iframe", "embed", "object",
    "picture", "input", "textarea", "select", "button",
})

#: Property name -> the counter it feeds, for declarations paint does not
#: act on. Mostly the plan's out-of-scope list; the last two entries are
#: not out of scope and say so where they are declared. See
#: `count_ignored_properties` for why these are declaration counts and not
#: box counts.
_IGNORED_PROPERTIES: dict[str, str] = {
    "border-radius": "paint_border_radius_ignored",
    "border-top-left-radius": "paint_border_radius_ignored",
    "border-top-right-radius": "paint_border_radius_ignored",
    "border-bottom-left-radius": "paint_border_radius_ignored",
    "border-bottom-right-radius": "paint_border_radius_ignored",
    "box-shadow": "paint_box_shadow_ignored",
    "text-shadow": "paint_box_shadow_ignored",
    "opacity": "paint_opacity_ignored",
    "transform": "paint_transform_ignored",
    "-webkit-transform": "paint_transform_ignored",
    # Not out of scope -- `background-color` IS in scope and this is how
    # most of the web writes it. `cssparse` does not parse the `background`
    # shorthand, so every one of these is a colour paint would have drawn
    # and never sees. Counted here because paint is where the consequence
    # lands, and because "only 3,888 backgrounds on 79 pages" needs a
    # cause attached to it.
    "background": "paint_background_shorthand_unavailable",
    "background-image": "paint_image_not_loaded_css",
}

_GRADIENT_FUNCTIONS = frozenset({
    "linear-gradient", "radial-gradient", "conic-gradient",
    "repeating-linear-gradient", "repeating-radial-gradient",
    "repeating-conic-gradient",
    "-webkit-linear-gradient", "-webkit-radial-gradient",
    "-moz-linear-gradient", "-o-linear-gradient",
})

COUNTER_NAMES: tuple[str, ...] = (
    "paint_items_background",
    "paint_items_border",
    "paint_items_text",
    "paint_border_style_approximated",
    "paint_order_flattened",
    "paint_order_positioned_flattened",
    "paint_glyph_total",
    "paint_glyph_missing",
    "paint_boxes_visited",
    "paint_boxes_without_geometry",
    "paint_border_radius_ignored",
    "paint_box_shadow_ignored",
    "paint_gradient_ignored",
    "paint_image_not_loaded",
    "paint_opacity_ignored",
    "paint_transform_ignored",
    "paint_background_shorthand_unavailable",
    "paint_image_not_loaded_css",
)


# --------------------------------------------------------------------------
# The items
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Background:
    """A solid fill of `rect`, which is the box's **border box** -- CSS
    2.1 section 14.2: a background paints under the border, not merely
    inside it."""

    rect: Rect
    color: RGBA


@dataclass(frozen=True)
class Border:
    """Up to four solid edges around `rect`, the border box.

    Widths and colours are in top/right/bottom/left order, which is the
    order CSS writes them in and the order every four-sided shorthand in
    `cssparse` already produces. A zero width draws nothing.
    """

    rect: Rect
    widths: tuple[float, float, float, float]
    colors: tuple[RGBA, RGBA, RGBA, RGBA]


@dataclass(frozen=True)
class Text:
    """One run of glyphs, at the position `layout.linebox` computed.

    `x` is the left edge of the run and `baseline` is its baseline, both in
    absolute document coordinates. Nothing downstream re-decides either:
    they come straight off an `InlineFragment`, and `font_size` is what
    `layout.text.measure()` was given for the same run.
    """

    x: float
    baseline: float
    text: str
    font_size: float
    color: RGBA


PaintItem = Background | Border | Text


# --------------------------------------------------------------------------
# Paint order
# --------------------------------------------------------------------------


def paint_order_key(box: Box) -> int:
    """Which of CSS 2.1 Appendix E's steps `box` belongs to. Constant today.

    Appendix E paints a stacking context in seven steps:

    1. the background and borders of the element forming the context;
    2. child stacking contexts with negative `z-index`;
    3. in-flow, non-inline-level, non-positioned descendants;
    4. non-positioned floats;
    5. in-flow, inline-level, non-positioned descendants;
    6. positioned descendants with `z-index: auto` or `0`;
    7. child stacking contexts with positive `z-index`.

    This engine collapses all seven to document order. The collapse is
    correct *given what layout produces* for two of the three cases that
    could break it, and **not for the third**:

    * Floats are deferred indefinitely (`docs/plans/2026-08-29-phase-3-
      task-i-floats.md`), so step 4 has no members by construction. Checked,
      not assumed: 36 placed boxes on the corpus declare a `float`, and
      every one is a flex item, where Flexbox 1 section 4 says `float` does
      not apply. Step 4 is genuinely empty.
    * Absolutely positioned subtrees are not laid out either, so steps 2
      and 7 have no members and no `position: absolute` or `fixed` box
      reaches a rectangle. Also checked: 2,832 declared, 0 placed.
    * **Step 6 is not empty, and the plan assumed it was.** A
      `position: relative` box is a positioned descendant, so Appendix E
      paints it after every in-flow sibling in its stacking context. This
      engine lays it out (unoffset, `layout_position_relative_unoffset`)
      and paints it in tree order. 6,234 relative and 57 `sticky` boxes are
      placed on the corpus, so this flattening is real today.

    Two counters, therefore, and they say different things.
    `paint_order_flattened` covers the two deferrals and **must read 0**;
    the day either is picked up, this function grows a body and the number
    moves, which is the alarm. `paint_order_positioned_flattened` covers
    step 6 and reads 6,291 -- a divergence that exists, is named, and is
    not allowed to hide inside a counter whose job is to read zero.

    Implementing the sort now is still the `clear` trap Task C caught: with
    no `z-index` support and nothing in steps 2, 4 or 7, sorting step 6
    after step 3 would change the order of 6,291 boxes to agree with a
    browser on the overlaps -- of which this corpus, laying out relative
    boxes unoffset, has essentially none.
    """
    return 0


def _paints_anything(box: Box) -> bool:
    """Whether this box occupies any rectangle at all.

    A box layout declined to place has `geometry is None` and no fragments,
    so it contributes no item and its position in the list is
    unobservable. That distinction is what makes `paint_order_flattened`
    an alarm rather than a census: an unplaced float is not a paint-order
    divergence, it is an absence.
    """
    return box.geometry is not None or bool(box.fragments)


FLEX_CONTAINER_DISPLAYS = frozenset({"flex", "inline-flex"})


def _count_flattening(box: Box, metrics: Counter[str], *, is_flex_item: bool) -> None:
    """The Appendix E residuals, and there are two of them.

    **`paint_order_flattened` -- the plan's counter, and it reads 0.**
    Appendix E's step 4 is non-positioned floats and steps 2, 6 and 7 are
    stacking contexts and positioned descendants. Layout places no float
    and no absolutely positioned box, so nothing in those steps reaches a
    rectangle, and this counts the boxes that would prove otherwise.

    The zero is checked rather than assumed, and the check found something.
    1,004 boxes on the corpus declare a `float` and **36 of them are
    placed** -- every one a flex item. That is not a leak in the deferral:
    Flexbox 1 section 4 says `float` has no effect on a flex item, layout
    already counts it in `flex_item_float_ignored`, and a flex item is not
    a float, so Appendix E puts it in step 3 where tree order already has
    it. Hence the `float_ != "none"` test is not enough on its own and the
    box must also be one layout treated as out of flow.

    **`paint_order_positioned_flattened` -- and it does not read 0.** The
    plan named two deferrals and there is a third case it did not consider:
    `position: relative`. A relatively positioned box **is** a positioned
    descendant, so Appendix E puts it in step 6, after every in-flow
    sibling in the same stacking context -- and this engine lays it out
    (unoffset, counted in `layout_position_relative_unoffset`) and paints
    it in tree order. 6,234 relative boxes and 57 `sticky` ones are placed
    on this corpus, so the flattening is real and its residual is 6,291,
    not 0.

    It is separated rather than folded in because the two say different
    things. The first is "a deferral still holds"; the second is "here is a
    divergence from Appendix E that this engine has, today, on real pages".
    Merging them would let a real divergence hide inside a number whose
    whole job is to read zero.
    """
    if not _paints_anything(box):
        return
    style = style_of(box)
    if style.position in ("absolute", "fixed"):
        metrics["paint_order_flattened"] += 1
    elif style.float_ != "none" and not is_flex_item:
        metrics["paint_order_flattened"] += 1
    elif style.position in ("relative", "sticky"):
        metrics["paint_order_positioned_flattened"] += 1


# --------------------------------------------------------------------------
# Colour
# --------------------------------------------------------------------------


def _rgba(value: object, *, current: RGBA) -> RGBA:
    """A computed colour as `(r, g, b, a)`.

    `currentcolor` survives the cascade unresolved on a handful of paths
    (`cssparse` resolves it for the properties it knows about); resolving
    it here against the element's own `color` is what CSS Color 3 asks for
    and costs one branch.
    """
    if isinstance(value, Color):
        return (value.r, value.g, value.b, float(value.a))
    if isinstance(value, Keyword) and value.name == "currentcolor":
        return current
    return TRANSPARENT


def _color_of(style) -> RGBA:
    value = style.color
    if isinstance(value, Color):
        return (value.r, value.g, value.b, float(value.a))
    return (0, 0, 0, 1.0)


# --------------------------------------------------------------------------
# The walk
# --------------------------------------------------------------------------


def build(root: Box | None, *, metrics: Counter[str] | None = None) -> list[PaintItem]:
    """The display list for a laid-out box tree, in paint order.

    Per box, depth first in document order: background, borders, its own
    line boxes' text, then children -- Appendix E collapsed to the case
    where every box is in the same stacking context, which in this engine
    every box is. See `paint_order_key`.

    The one refinement on that sentence is inline decoration. An inline
    box's background and border live on its *fragments*, one per line, and
    a naive "children last" walk would paint a link's background over the
    text that link contains. So a box that establishes an inline formatting
    context emits its inline descendants' fragment decorations **before**
    the line boxes' text, and the decorations are not emitted a second time
    when the walk reaches those boxes. Nothing else changes order.
    """
    counters = metrics if metrics is not None else Counter()
    for name in COUNTER_NAMES:
        counters.setdefault(name, 0)
    items: list[PaintItem] = []
    if root is None:
        return items
    _emit_box(root, items, counters, decorated=set(), is_flex_item=False)
    return items


def _emit_box(
    box: Box,
    items: list[PaintItem],
    metrics: Counter[str],
    decorated: set[int],
    *,
    is_flex_item: bool,
) -> None:
    metrics["paint_boxes_visited"] += 1
    _count_flattening(box, metrics, is_flex_item=is_flex_item)
    if box.geometry is None and not box.fragments:
        metrics["paint_boxes_without_geometry"] += 1
    if box.origin == "element" and box.node is not None:
        tag = getattr(box.node, "tag_name", None)
        if tag in REPLACED_TAGS:
            metrics["paint_image_not_loaded"] += 1

    if id(box) not in decorated:
        _emit_decorations(box, items, metrics)
        decorated.add(id(box))

    line_boxes = box.line_boxes or []
    if line_boxes:
        # Inline descendants' backgrounds and borders first, so a link's
        # background does not land on top of the link's own text.
        for child in box.children:
            _emit_inline_decorations(child, items, metrics, decorated)
        for line in line_boxes:
            for fragment in line.fragments:
                if fragment.text:
                    _emit_text(fragment, items, metrics)

    children_are_flex_items = box.display in FLEX_CONTAINER_DISPLAYS
    for child in box.children:
        _emit_box(
            child, items, metrics, decorated, is_flex_item=children_are_flex_items
        )


def _emit_inline_decorations(
    box: Box, items: list[PaintItem], metrics: Counter[str], decorated: set[int]
) -> None:
    """Pre-emit the fragment decorations of an inline subtree.

    Stops at any box with its own `geometry` -- an atomic inline
    (`inline-block`, a table, a flex container) is a block container that
    happens to sit on a line, and it paints as a whole in the ordinary walk
    rather than being unpacked here.
    """
    if box.geometry is not None:
        return
    if id(box) not in decorated:
        _emit_decorations(box, items, metrics)
        decorated.add(id(box))
    for child in box.children:
        _emit_inline_decorations(child, items, metrics, decorated)


def _emit_decorations(box: Box, items: list[PaintItem], metrics: Counter[str]) -> None:
    """Background then border, for every rectangle this box occupies.

    A block-level box has one `BoxGeometry`; an inline box that wrapped has
    one per line and no `geometry` at all, because the union of its
    fragments is not a box (`docs/measurement-hazards.md` instance 3). Both
    shapes are handled by asking for the list of rectangles rather than for
    "the" rectangle.
    """
    if box.origin == "text":
        # A text box has no background or border of its own; its decoration
        # belongs to the inline box around it.
        return
    style = style_of(box)
    current = _color_of(style)

    background = _rgba(style.background_color, current=current)
    widths, colors, drawn = _border_edges(style, current, metrics)

    for geometry in _geometries(box):
        rect = geometry.border
        if rect.width <= 0.0 and rect.height <= 0.0:
            continue
        if background[3] > 0.0:
            items.append(Background(rect, background))
            metrics["paint_items_background"] += 1
        if drawn:
            items.append(Border(rect, widths, colors))
            metrics["paint_items_border"] += 1


def _geometries(box: Box) -> list:
    if box.geometry is not None:
        return [box.geometry]
    return [fragment.geometry for fragment in box.fragments]


def _border_edges(
    style, current: RGBA, metrics: Counter[str]
) -> tuple[tuple[float, float, float, float], tuple[RGBA, RGBA, RGBA, RGBA], bool]:
    """`(widths, colors, anything_to_draw)` for one box's four edges.

    Every style but `solid`, `none` and `hidden` is drawn as `solid` and
    counted: `dotted`, `dashed`, `double`, `groove`, `ridge`, `inset` and
    `outset` are all a rectangle of approximately the right colour in
    approximately the right place, which is what "recognizable" needs and
    is honest as long as the approximation is a number.
    """
    widths: list[float] = []
    colors: list[RGBA] = []
    drawn = False
    for side in ("top", "right", "bottom", "left"):
        border_style = getattr(style, f"border_{side}_style")
        width = getattr(style, f"border_{side}_width")
        used = _length_px(width)
        color = _rgba(getattr(style, f"border_{side}_color"), current=current)
        if border_style in _INVISIBLE_BORDER_STYLES or used <= 0.0 or color[3] <= 0.0:
            widths.append(0.0)
            colors.append(TRANSPARENT)
            continue
        if border_style != _SOLID:
            metrics["paint_border_style_approximated"] += 1
        widths.append(used)
        colors.append(color)
        drawn = True
    return (
        (widths[0], widths[1], widths[2], widths[3]),
        (colors[0], colors[1], colors[2], colors[3]),
        drawn,
    )


def _length_px(value: object) -> float:
    """A computed border width in pixels.

    `cssparse` computes `border-*-width` to a `Length` in px or to zero;
    anything else (a percentage, which is invalid for a border width, or an
    unresolved viewport unit) draws nothing rather than a guessed number.
    """
    unit = getattr(value, "unit", None)
    if unit == "px":
        return float(value.value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _emit_text(fragment, items: list[PaintItem], metrics: Counter[str]) -> None:
    """One `InlineFragment` of text, at the coordinates layout gave it.

    The baseline is derived from the fragment's own content box rather than
    from the line box's, so a `vertical-align`ed run lands where layout put
    it: the content area's top plus the font's ascent at this run's font
    size, which is exactly how `layout.linebox` placed the content area in
    the first place.
    """
    style = text_style_of(fragment.box)
    font = line_metrics(style)
    content = fragment.geometry.content
    baseline = content.y + font.ascent
    color = _color_of(style)
    _count_glyphs(fragment.text, metrics)
    if color[3] <= 0.0:
        return
    items.append(
        Text(
            x=content.x,
            baseline=baseline,
            text=fragment.text,
            font_size=style.font_size_px,
            color=color,
        )
    )
    metrics["paint_items_text"] += 1


def _count_glyphs(text: str, metrics: Counter[str]) -> None:
    """Glyph coverage, as the numerator and denominator of a rate.

    `paint_glyph_missing / paint_glyph_total` is "the share of the
    characters this corpus asks us to draw that Liberation Sans 2.1.5 has
    no glyph for". White space is excluded from both: a space has an
    advance and no ink, and counting it would dilute the rate with
    characters nobody could see either way.

    Report it **per stratum**. Liberation Sans covers none of CJK, Arabic,
    Hebrew, Devanagari or Thai, so the six non-Latin pages dominate the
    numerator and the aggregate describes no stratum.
    """
    coverage = font_metrics()
    for ch in text:
        if ch.isspace():
            continue
        metrics["paint_glyph_total"] += 1
        _, missing = coverage.advance(ord(ch))
        if missing:
            metrics["paint_glyph_missing"] += 1


# --------------------------------------------------------------------------
# The out-of-scope properties
# --------------------------------------------------------------------------


def count_ignored_properties(
    document: Node | None,
    css_sources: Iterable[str] = (),
    *,
    metrics: Counter[str] | None = None,
) -> Counter[str]:
    """How often an out-of-scope property was declared and ignored.

    **These are declaration counts, not box counts, and the plan asked for
    box counts.** The plan's sentence -- "the property is already cascaded,
    paint ignores it" -- is true of `clear`, which Task C counted this way,
    and false of all five of these: `border-radius`, `box-shadow`,
    `opacity`, `transform` and the gradient functions are not in
    `values.py`'s table, so `cssparse` drops them at *rule parse time*,
    before any element is matched, and no `ComputedStyle` carries them.
    There is therefore no per-box number to emit without first cascading
    five properties -- which would move every `declarations_dropped_
    unsupported_property` figure this project has already published.

    So the number that exists is the one counted here: declarations in the
    stylesheets that reached the cascade, plus inline `style` attributes.
    It answers "how much of this corpus's styling does paint drop on the
    floor", which is what the counter is for; it does not answer "how many
    boxes would have looked different", which is the larger number.

    `paint_image_not_loaded` is the exception and is genuinely per box --
    it is counted in the walk, from the box tree, because a replaced
    element *is* a box.
    """
    counters = metrics if metrics is not None else Counter()
    for name in (
        "paint_border_radius_ignored",
        "paint_box_shadow_ignored",
        "paint_gradient_ignored",
        "paint_opacity_ignored",
        "paint_transform_ignored",
        "paint_background_shorthand_unavailable",
        "paint_image_not_loaded_css",
    ):
        counters.setdefault(name, 0)

    for source in css_sources:
        _scan_css(source, counters)
    if document is not None:
        for node in _walk(document):
            if not isinstance(node, Element):
                continue
            if node.tag_name == "style":
                for child in node.children:
                    text = getattr(child, "data", None)
                    if text:
                        _scan_css(text, counters)
            inline = node.attrs.get("style")
            if inline:
                _scan_css(inline, counters)
    return counters


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _scan_css(source: str, metrics: Counter[str]) -> None:
    """Count out-of-scope declarations in one stylesheet.

    A token scan rather than a parse, and deliberately: the properties are
    dropped before `parse_declarations` ever sees them, and nesting
    (`@media`, `@supports`, `@layer`) would otherwise need the parser's
    private rule-list consumer. An IDENT followed by a COLON is a
    declaration name everywhere CSS allows one, which is all this needs to
    be right about.
    """
    from mayshay.cssparse import tokenizer as css_tokenizer  # noqa: PLC0415

    tokens = list(css_tokenizer.CssTokenizer(source).tokenize())
    for index, token in enumerate(tokens):
        if isinstance(token, css_tokenizer.Function):
            if token.value.lower() in _GRADIENT_FUNCTIONS:
                metrics["paint_gradient_ignored"] += 1
            continue
        if not isinstance(token, css_tokenizer.Ident):
            continue
        key = _IGNORED_PROPERTIES.get(token.value.lower())
        if key is None:
            continue
        for following in tokens[index + 1:]:
            if isinstance(following, css_tokenizer.Whitespace):
                continue
            if isinstance(following, css_tokenizer.Colon):
                metrics[key] += 1
            break

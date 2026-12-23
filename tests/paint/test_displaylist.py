"""The display list, which is where paint order is decided.

The split between `paint.displaylist` and `paint.raster` exists so that
"backgrounds before borders before text, in tree order" is an assertion
about a list rather than an inspection of a PNG. These are those
assertions.

**Every ordering fixture here is at least three levels deep with siblings
at more than one level**, per CLAUDE.md. Task B numbered document ordinals
level-by-level instead of in document order and 7,058 tests did not notice,
because every fixture that exercised the code was one `<div>` deep -- a
shape where the two orders coincide. A one-level fixture cannot tell
document order from breadth-first order, and it cannot tell "children after
text" from "children before text" either.
"""

from __future__ import annotations

from collections import Counter

import pytest

from mayshay.cssparse.cascade import style_document
from mayshay.cssparse.media import Viewport
from mayshay.htmlparse.treebuilder import parse
from mayshay.layout.block import layout_document
from mayshay.layout.boxtree import build_box_tree
from mayshay.paint import displaylist
from mayshay.paint.displaylist import Background, Border, Text, build, paint_order_key

VIEWPORT = Viewport(1280, 1024)
RESET = "html,body{margin:0;padding:0}"


def painted(body, css="", viewport=VIEWPORT):
    """`(items, metrics)` for one synthetic fixture."""
    document = parse(f"<style>{RESET}{css}</style>{body}")
    style_document(document, [], viewport=viewport)
    root, _ = build_box_tree(document)
    layout_document(root, viewport)
    metrics: Counter[str] = Counter()
    return build(root, metrics=metrics), metrics


def kinds(items):
    return [type(item).__name__ for item in items]


def texts(items):
    return [item.text for item in items if isinstance(item, Text)]


# --------------------------------------------------------------------------
# Order
# --------------------------------------------------------------------------

#: Three levels below `body`, siblings at two of them, and every box both
#: painted and textual so the two orders can actually disagree.
NESTED = (
    "<div id=outer>"
    "<p id=a>alpha</p>"
    "<div id=mid><p id=b>beta</p><p id=c>gamma</p></div>"
    "<p id=d>delta</p>"
    "</div>"
)

NESTED_CSS = (
    "#outer{background-color:#eee}"
    "#a{background-color:#f00}#mid{background-color:#0f0}"
    "#b{background-color:#00f}#c{background-color:#ff0}#d{background-color:#0ff}"
)


def test_backgrounds_and_text_come_out_in_document_order():
    """Not breadth-first, and not level-by-level.

    `alpha`, `beta`, `gamma`, `delta` is document order. Level-by-level
    would give `alpha delta beta gamma`, and the two coincide on any
    fixture one level deep -- which is the shape that hid Task B's defect.
    """
    items, _ = painted(NESTED, NESTED_CSS)
    assert texts(items) == ["alpha", "beta", "gamma", "delta"]


def test_a_box_paints_its_background_before_its_own_text():
    items, _ = painted(NESTED, NESTED_CSS)
    first_background = next(
        i for i, item in enumerate(items) if isinstance(item, Background)
    )
    first_text = next(i for i, item in enumerate(items) if isinstance(item, Text))
    assert first_background < first_text


def test_a_child_background_paints_over_its_parents():
    """Tree order puts the descendant later, so it wins the pixels.

    Three levels: `#outer` before `#mid` before `#b`. A walk that emitted
    ancestors last would invert every nested background on every page and
    a two-level fixture would only catch half of it.
    """
    items, _ = painted(NESTED, NESTED_CSS)
    backgrounds = [item.color for item in items if isinstance(item, Background)]
    outer = backgrounds.index((0xEE, 0xEE, 0xEE, 1.0))
    mid = backgrounds.index((0x00, 0xFF, 0x00, 1.0))
    inner = backgrounds.index((0x00, 0x00, 0xFF, 1.0))
    assert outer < mid < inner


def test_a_border_paints_over_its_own_background():
    """CSS 2.1 section 14.2: the background extends under the border."""
    items, _ = painted(
        "<div id=outer><div id=mid><p id=b>beta</p></div></div>",
        "#outer,#mid,#b{background-color:#eee;border:4px solid #000}",
    )
    for index, item in enumerate(items):
        if isinstance(item, Border):
            assert isinstance(items[index - 1], Background)
            assert items[index - 1].rect == item.rect


def test_an_inline_background_paints_under_the_text_it_contains():
    """A link with a background must not be a coloured rectangle.

    An inline box's decoration lives on its fragments and the plain
    "children last" order would put it after the line boxes' text. Three
    levels again: `p > em > a`, with a sibling text run at two of them.
    """
    items, _ = painted(
        "<p>before <em>middle <a href=#>link</a> after</em> end</p>",
        "a{background-color:#ff0}em{background-color:#0ff}",
    )
    link_background = next(
        i
        for i, item in enumerate(items)
        if isinstance(item, Background) and item.color == (0xFF, 0xFF, 0x00, 1.0)
    )
    link_text = next(
        i for i, item in enumerate(items) if isinstance(item, Text) and item.text == "link"
    )
    assert link_background < link_text


def test_the_inline_ancestor_background_paints_under_the_descendants():
    items, _ = painted(
        "<p>before <em>middle <a href=#>link</a> after</em> end</p>",
        "a{background-color:#ff0}em{background-color:#0ff}",
    )
    backgrounds = [
        (i, item.color) for i, item in enumerate(items) if isinstance(item, Background)
    ]
    em = next(i for i, color in backgrounds if color == (0x00, 0xFF, 0xFF, 1.0))
    link = next(i for i, color in backgrounds if color == (0xFF, 0xFF, 0x00, 1.0))
    assert em < link


# --------------------------------------------------------------------------
# Appendix E, and the residual that has to read zero
# --------------------------------------------------------------------------


def test_paint_order_key_is_a_constant_today():
    """It is a named function with the seven steps in its docstring, not a
    sort. Implementing the sort with nothing to sort is the `clear` trap."""
    items, _ = painted(NESTED, NESTED_CSS)
    document = parse(f"<style>{RESET}</style>{NESTED}")
    style_document(document, [], viewport=VIEWPORT)
    root, _ = build_box_tree(document)
    layout_document(root, VIEWPORT)
    assert {paint_order_key(box) for box in root.walk()} == {0}


def test_paint_order_flattened_reads_zero_for_ordinary_content():
    _, metrics = painted(NESTED, NESTED_CSS)
    assert metrics["paint_order_flattened"] == 0


def test_a_declared_but_unplaced_float_is_not_a_paint_order_divergence():
    """An unplaced box is an absence, not a mis-ordering.

    Layout declines to place floats and absolutely positioned boxes, so
    they carry no geometry and no fragments, contribute no item, and their
    position in the list is unobservable. Counting them would make the
    residual a census of declarations -- 3,887 on this corpus -- and a
    number that large cannot be read as an alarm.
    """
    _, metrics = painted(
        "<div id=outer><div id=mid><i id=f>x</i><b id=p>y</b></div></div>",
        "#f{float:left}#p{position:absolute}",
    )
    assert metrics["paint_order_flattened"] == 0


def test_paint_order_flattened_is_not_hardwired_to_zero():
    """The residual is an alarm only if it can go off.

    A counter that reads zero because nothing increments it says nothing,
    and nothing in this engine can place a float today -- which is exactly
    the claim under test and therefore cannot also be the test. So the
    probe simulates the day the deferral is picked up: lay a page out
    normally, then declare `float` and `position: absolute` on two boxes
    that *were* placed, and rebuild the list. Both must be counted.
    """
    document = parse(f"<style>{RESET}</style>{NESTED}")
    style_document(document, [], viewport=VIEWPORT)
    root, _ = build_box_tree(document)
    layout_document(root, VIEWPORT)

    placed = [
        box
        for box in root.walk()
        if box.geometry is not None and box.origin == "element"
    ]
    assert len(placed) >= 4, "the fixture must be at least three levels deep"
    placed[-1].node.computed_style.float_ = "left"
    placed[-2].node.computed_style.position = "absolute"

    metrics: Counter[str] = Counter()
    build(root, metrics=metrics)
    assert metrics["paint_order_flattened"] == 2


def test_a_floated_flex_item_is_not_a_float():
    """Flexbox 1 section 4: `float` has no effect on a flex item.

    36 boxes on the corpus declare a `float` and are placed, and every one
    is a flex item. Appendix E puts them in step 3, which is where tree
    order already has them, so counting them as flattened would make the
    residual read 36 for boxes that are not out of order at all.
    """
    document = parse(
        f"<style>{RESET}#mid{{display:flex}}#b{{float:left}}</style>"
        "<div id=outer><div id=mid><p id=b>beta</p><p id=c>gamma</p></div></div>"
    )
    style_document(document, [], viewport=VIEWPORT)
    root, _ = build_box_tree(document)
    layout_document(root, VIEWPORT)
    item = next(box for box in root.walk() if box.path and box.path.endswith("/p[1]"))
    assert item.geometry is not None, "the flex item must have been placed"

    metrics: Counter[str] = Counter()
    build(root, metrics=metrics)
    assert metrics["paint_order_flattened"] == 0


def test_relatively_positioned_boxes_are_a_separate_residual():
    """Appendix E step 6, and the plan did not account for it.

    A `position: relative` box IS a positioned descendant, so Appendix E
    paints it after every in-flow sibling in the same stacking context.
    This engine lays it out (unoffset) and paints it in tree order, so the
    flattening is real -- 6,291 boxes on the corpus. It gets its own
    counter rather than being folded into `paint_order_flattened`, whose
    whole job is to read zero: a real divergence must not be able to hide
    inside an alarm.
    """
    _, metrics = painted(
        "<div id=outer><div id=mid><p id=b>beta</p><p id=c>gamma</p></div></div>",
        "#b{position:relative}",
    )
    assert metrics["paint_order_flattened"] == 0
    assert metrics["paint_order_positioned_flattened"] == 1


# --------------------------------------------------------------------------
# What the items carry
# --------------------------------------------------------------------------


def test_a_background_covers_the_border_box_not_the_padding_box():
    items, _ = painted(
        "<div id=outer><div id=mid><p id=b>beta</p></div></div>",
        "#b{background-color:#f00;border:10px solid #000;padding:5px;width:100px}",
    )
    background = next(
        item
        for item in items
        if isinstance(item, Background) and item.color == (0xFF, 0x00, 0x00, 1.0)
    )
    # 100 content + 10 padding + 20 border.
    assert background.rect.width == pytest.approx(130.0)


def test_border_widths_and_colours_are_in_css_side_order():
    items, _ = painted(
        "<div id=outer><div id=mid><p id=b>beta</p></div></div>",
        "#b{border-style:solid;border-top-width:1px;border-right-width:2px;"
        "border-bottom-width:3px;border-left-width:4px;"
        "border-top-color:#100000;border-right-color:#200000;"
        "border-bottom-color:#300000;border-left-color:#400000}",
    )
    border = next(item for item in items if isinstance(item, Border))
    assert border.widths == (1.0, 2.0, 3.0, 4.0)
    assert [color[0] for color in border.colors] == [0x10, 0x20, 0x30, 0x40]


def test_a_transparent_background_emits_nothing():
    items, metrics = painted("<div id=outer><div id=mid><p>x</p></div></div>")
    assert not [item for item in items if isinstance(item, Background)]
    assert metrics["paint_items_background"] == 0


def test_a_none_border_emits_nothing():
    items, metrics = painted(
        "<div id=outer><div id=mid><p id=b>x</p></div></div>",
        "#b{border:4px none #000}",
    )
    assert not [item for item in items if isinstance(item, Border)]
    assert metrics["paint_items_border"] == 0


def test_a_dashed_border_is_drawn_solid_and_counted():
    items, metrics = painted(
        "<div id=outer><div id=mid><p id=b>x</p></div></div>",
        "#b{border:4px dashed #000}",
    )
    assert len([item for item in items if isinstance(item, Border)]) == 1
    # Four sides, four approximations.
    assert metrics["paint_border_style_approximated"] == 4


def test_text_takes_its_colour_from_the_element_containing_it():
    """A text box has no style of its own.

    `layout.used.style_of` answers `ANONYMOUS_STYLE` for one, which is
    black at 16px -- so paint reading it would render every coloured link
    and every heading in the wrong colour and the wrong size, on every
    page, and the PNG would still look like a page.
    """
    items, _ = painted(
        "<div id=outer><p id=a>plain <span id=s>tinted</span></p></div>",
        "#s{color:#3366cc;font-size:24px}",
    )
    tinted = next(item for item in items if item.text == "tinted")
    plain = next(item for item in items if item.text == "plain ")
    assert tinted.color == (0x33, 0x66, 0xCC, 1.0)
    assert tinted.font_size == pytest.approx(24.0)
    assert plain.color == (0, 0, 0, 1.0)
    assert plain.font_size == pytest.approx(16.0)


def test_a_text_baseline_is_the_content_top_plus_the_ascent():
    """Not the line box's baseline, which differs the moment anything on
    the line is `vertical-align`ed away from it."""
    from mayshay.layout.text import font_metrics

    document = parse(f"<style>{RESET}</style><div><p>alpha</p></div>")
    style_document(document, [], viewport=VIEWPORT)
    root, _ = build_box_tree(document)
    layout_document(root, VIEWPORT)
    items = build(root)
    paragraph = next(
        box for box in root.walk() if box.line_boxes and box.line_boxes[0].fragments
    )
    fragment = paragraph.line_boxes[0].fragments[0]
    metrics = font_metrics()
    ascent = metrics.ascent * 16.0 / metrics.units_per_em
    text = next(item for item in items if isinstance(item, Text))
    assert text.baseline == pytest.approx(fragment.geometry.content.y + ascent)


def test_glyph_coverage_is_a_rate_with_both_of_its_terms():
    r"""`paint_glyph_missing / paint_glyph_total`.

    Both non-ASCII characters are escapes, per CLAUDE.md, and the rule
    earned itself while this test was being written: the first draft typed
    what looked like `KK` and had in fact written ASCII `K` followed by
    U+212A KELVIN SIGN, which are indistinguishable in a terminal and
    differ here -- Liberation Sans 2.1.5 has a glyph for `K` and, in its
    best cmap, **none for U+212A**. The test read 2 missing where the
    author had reasoned 1, and reading the file was no help.

    So: `K` covered, U+212A missing, U+4E2D (CJK) missing. 3 drawn, 2
    absent.
    """
    _, metrics = painted(
        "<div id=outer><div id=mid><p>K\u212a\u4e2d</p></div></div>"
    )
    assert metrics["paint_glyph_total"] == 3
    assert metrics["paint_glyph_missing"] == 2


def test_white_space_is_outside_the_glyph_coverage_rate():
    """A space has an advance and no ink; counting it would dilute the
    rate with characters nobody could see either way."""
    _, metrics = painted("<div id=outer><div id=mid><p>a b</p></div></div>")
    assert metrics["paint_glyph_total"] == 2


# --------------------------------------------------------------------------
# The out-of-scope properties
# --------------------------------------------------------------------------


def test_out_of_scope_declarations_are_counted():
    """Declarations, not boxes -- see `count_ignored_properties`'s
    docstring for why the plan's box-count is not available."""
    metrics = displaylist.count_ignored_properties(
        None,
        [
            "a{border-radius:4px;box-shadow:0 0 2px #000}"
            "b{opacity:.5;transform:rotate(3deg)}"
            "c{background-image:linear-gradient(#fff,#000)}"
            "@media (min-width:1px){d{border-top-left-radius:2px}}"
        ],
    )
    assert metrics["paint_border_radius_ignored"] == 2
    assert metrics["paint_box_shadow_ignored"] == 1
    assert metrics["paint_opacity_ignored"] == 1
    assert metrics["paint_transform_ignored"] == 1
    assert metrics["paint_gradient_ignored"] == 1


def test_a_property_name_used_as_a_value_is_not_a_declaration():
    """`transition: opacity .2s` declares a transition, not an opacity."""
    metrics = displaylist.count_ignored_properties(
        None, ["a{transition:opacity .2s;will-change:transform}"]
    )
    assert metrics["paint_opacity_ignored"] == 0
    assert metrics["paint_transform_ignored"] == 0


def test_replaced_elements_are_counted_per_box():
    """The one out-of-scope counter that is genuinely per box, because a
    replaced element *is* a box."""
    _, metrics = painted(
        "<div id=outer><div id=mid><p><img src=a.png><img src=b.png></p></div></div>"
    )
    assert metrics["paint_image_not_loaded"] == 2

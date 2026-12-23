#!/usr/bin/env python3
"""Rasterize the corpus and emit the `paint` stage.

    .venv/bin/python scripts/paint_report.py --collection 2026-08-29-survey
    .venv/bin/python scripts/paint_report.py --collection 2026-08-29-survey \
        --pngs data/renders --dry-run

A driver, in the shape of `layout_report.py`: `paint.render` returns a
`Counter` and this script is the only thing that turns it into rows. See
the note at the top of `mayshay/metrics.py`.

**The PNGs are the deliverable and looking at them is the success
condition.** Phase 4's plan says so explicitly: a PNG for every one of the
79 collected pages that a person can recognize as the page. There is no
test for that, and there deliberately is not one -- where the output is an
image, look at the image.

What this script adds beyond the images is the three per-stratum numbers
the report needs, none of which the aggregate can stand in for:

* **Glyph coverage**, as a rate. `paint_glyph_missing / paint_glyph_total`
  is "the share of the characters this corpus asks us to draw that
  Liberation Sans 2.1.5 has no glyph for". The six non-Latin pages dominate
  the numerator, so the aggregate describes no stratum -- exactly as the
  float median did in Phase 3.
* **What the float deferral costs the rendering**, per stratum. Floats are
  deferred indefinitely and a float's whole subtree is never laid out, so
  it never reaches paint. A page missing a third of its content is a layout
  gap arriving in the raster and not a paint bug, and this is the number
  that says so.
* **The background gap.** `cssparse` parses `background-color` and not the
  `background` shorthand, which is how much of the web writes it, so those
  colours never reach paint at all. `paint_background_shorthand_unavailable`
  is the number, and it is the reason 79 pages yield under four thousand
  background items. It is an upstream gap, not a paint decision.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "scripts")]

from corpus import describe, load_pages  # noqa: E402
from mayshay import metrics as metrics_module  # noqa: E402
from mayshay.cssparse.cascade import style_document  # noqa: E402
from mayshay.cssparse.media import Viewport  # noqa: E402
from mayshay.htmlparse.treebuilder import TreeBuilder  # noqa: E402
from mayshay.layout.block import layout_document  # noqa: E402
from mayshay.layout.boxtree import build_box_tree  # noqa: E402
from mayshay.paint import raster  # noqa: E402
from mayshay.paint import render  # noqa: E402

DEFAULT_OUT = ROOT / "data" / "metrics" / "stages.csv"
DEFAULT_PNGS = ROOT / "data" / "renders"

HEADLINE = (
    ("paint_boxes_visited", "boxes walked"),
    ("paint_items_background", "background items"),
    ("paint_items_border", "border items"),
    ("paint_items_text", "text items"),
    ("paint_items_drawn", "items drawn"),
    ("paint_items_offscreen", "items past the canvas: counted, not drawn"),
    ("paint_border_style_approximated", "non-solid border edges drawn solid"),
    ("paint_order_flattened", "Appendix E step 4/2/6/7, placed: must be 0"),
    ("paint_order_positioned_flattened", "...relative/sticky, placed: NOT 0"),
    ("paint_glyph_total", "codepoints drawn (white space excluded)"),
    ("paint_glyph_missing", "...with no glyph in Liberation Sans 2.1.5"),
    ("paint_text_below_one_pixel", "text runs under 1px: FreeType floor"),
    ("paint_rect_degenerate", "zero-area border boxes"),
    ("paint_document_height", "document height, px"),
    ("paint_canvas_clipped", "clipped to the canvas cap"),
)

IGNORED = (
    ("paint_image_not_loaded", "replaced elements: content not loaded (BOXES)"),
    ("paint_border_radius_ignored", "border-radius (DECLARATIONS)"),
    ("paint_box_shadow_ignored", "box/text-shadow (DECLARATIONS)"),
    ("paint_gradient_ignored", "gradient functions (DECLARATIONS)"),
    ("paint_opacity_ignored", "opacity (DECLARATIONS)"),
    ("paint_transform_ignored", "transform (DECLARATIONS)"),
    ("paint_background_shorthand_unavailable",
     "`background:` shorthand cssparse drops -- IN SCOPE, unreachable"),
    ("paint_image_not_loaded_css", "background-image (DECLARATIONS)"),
)

#: Layout counters this report carries forward so a missing third of a
#: government page is attributed to the stage that dropped it.
UPSTREAM = (
    ("layout_boxes_seen", "boxes layout saw"),
    ("layout_float_skipped", "floats not laid out"),
    ("layout_absolute_skipped", "absolute/fixed not laid out"),
    ("layout_boxes_deferred_subtree", "boxes inside those subtrees"),
    ("layout_viewport_unit_unresolved", "vw/vh the cascade left symbolic"),
)


def _rate(numerator: int, denominator: int) -> str:
    if not denominator:
        return "     n/a"
    return f"{100.0 * numerator / denominator:7.3f}%"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pages", nargs="*", help="page slugs; default all")
    ap.add_argument(
        "--collection",
        required=True,
        help="which data/corpus/<collection>/ to rasterize, or 'all'. "
        "REQUIRED and with no default, for the reason layout_report.py "
        "states: two fetches on two dates are two populations",
    )
    ap.add_argument("--viewport", default="1280x1024")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--pngs", type=Path, default=DEFAULT_PNGS)
    ap.add_argument("--no-pngs", action="store_true", help="metrics only")
    ap.add_argument(
        "--max-height",
        type=int,
        default=None,
        help="canvas height cap in px (default 8000). Every item below it is "
        "counted in paint_items_offscreen and the true height stays in "
        "paint_document_height, so raising this changes what is drawn and "
        "not what is measured",
    )
    ap.add_argument("--dry-run", action="store_true", help="write no metrics")
    args = ap.parse_args(argv)

    width, _, height = args.viewport.lower().partition("x")
    viewport = Viewport(float(width), float(height))

    if args.max_height is not None:
        raster.MAX_CANVAS_HEIGHT = args.max_height

    pages = load_pages(args.collection)
    if args.pages:
        pages = [p for p in pages if p.slug in set(args.pages)]
    if not pages:
        print(
            "no collected pages -- run scripts/collect.py (see docs/corpus.md)",
            file=sys.stderr,
        )
        return 1

    if not args.no_pngs:
        args.pngs.mkdir(parents=True, exist_ok=True)

    run_id = metrics_module.new_run_id()
    print(describe(args.collection))
    print(f"run_id {run_id}   viewport {args.viewport}\n")

    rows = 0
    totals: Counter[str] = Counter()
    by_stratum: dict[str, Counter[str]] = defaultdict(Counter)
    pages_by_stratum: Counter[str] = Counter()
    failures: list[str] = []

    for page in pages:
        counters: Counter[str] = Counter()
        try:
            document = TreeBuilder(page.html()).build()
            counters.update(
                style_document(document, [], viewport, external_css=page.external_css())
            )
            root, box_counters = build_box_tree(document)
            counters.update(box_counters)
            counters.update(layout_document(root, viewport))
            image, paint_counters = render(
                root,
                viewport,
                document=document,
                css_sources=list(page.external_css().values()),
            )
        except Exception as exc:  # noqa: BLE001 -- the smoke run's whole point
            failures.append(f"{page.slug}: {type(exc).__name__}: {exc}")
            print(f"{page.slug}   FAILED  {type(exc).__name__}: {exc}")
            continue

        counters.update(paint_counters)
        if not args.no_pngs:
            image.save(args.pngs / f"{page.slug}.png")

        print(f"{page.slug}   [{page.stratum}]   {image.size[0]}x{image.size[1]}")
        for key, population in HEADLINE:
            print(f"    {counters.get(key, 0):>9,}  {population}")
        print("  out of scope, counted")
        for key, population in IGNORED:
            print(f"    {counters.get(key, 0):>9,}  {population}")
        print("  upstream, for attribution")
        for key, population in UPSTREAM:
            print(f"    {counters.get(key, 0):>9,}  {population}")
        print(
            "    "
            + _rate(counters.get("paint_glyph_missing", 0),
                    counters.get("paint_glyph_total", 0))
            + "  of drawn codepoints have no glyph"
        )
        print()

        totals.update(counters)
        by_stratum[page.stratum].update(counters)
        pages_by_stratum[page.stratum] += 1

        if not args.dry_run:
            rows += metrics_module.emit(
                "paint",
                Counter({k: v for k, v in counters.items() if k.startswith("paint_")}),
                source=str(page.html_path.relative_to(ROOT)),
                run_id=run_id,
                path=args.out,
            )

    print("=" * 78)
    print(f"all pages: {len(pages) - len(failures)} of {len(pages)} rasterized")
    for key, population in HEADLINE + IGNORED + UPSTREAM:
        print(f"    {totals.get(key, 0):>11,}  {population}")

    print()
    print("GLYPH COVERAGE, PER STRATUM")
    print("  Liberation Sans 2.1.5 covers none of CJK, Arabic, Hebrew,")
    print("  Devanagari or Thai. This is a recorded limit, not a defect.")
    print(f"  {'stratum':<12} {'pages':>5} {'drawn':>10} {'missing':>9} {'miss rate':>10}")
    for stratum in sorted(by_stratum, key=lambda s: -_miss_rate(by_stratum[s])):
        counters = by_stratum[stratum]
        print(
            f"  {stratum:<12} {pages_by_stratum[stratum]:>5} "
            f"{counters['paint_glyph_total']:>10,} "
            f"{counters['paint_glyph_missing']:>9,} "
            f"{_rate(counters['paint_glyph_missing'], counters['paint_glyph_total'])}"
        )
    print(
        f"  {'ALL':<12} {sum(pages_by_stratum.values()):>5} "
        f"{totals['paint_glyph_total']:>10,} {totals['paint_glyph_missing']:>9,} "
        f"{_rate(totals['paint_glyph_missing'], totals['paint_glyph_total'])}"
    )

    print()
    print("WHAT THE FLOAT DEFERRAL COSTS THE RENDERING, PER STRATUM")
    print("  A float is not laid out and neither is its subtree, so none of")
    print("  it reaches paint. Content missing from these PNGs is a LAYOUT")
    print("  gap arriving in the raster; it is not a paint defect.")
    print(
        f"  {'stratum':<12} {'pages':>5} {'boxes':>9} {'floats':>7} "
        f"{'in subtrees':>12} {'abs':>6} {'unpainted':>10}"
    )
    for stratum in sorted(
        by_stratum, key=lambda s: -_deferred_rate(by_stratum[s])
    ):
        counters = by_stratum[stratum]
        print(
            f"  {stratum:<12} {pages_by_stratum[stratum]:>5} "
            f"{counters['layout_boxes_seen']:>9,} "
            f"{counters['layout_float_skipped']:>7,} "
            f"{counters['layout_boxes_deferred_subtree']:>12,} "
            f"{counters['layout_absolute_skipped']:>6,} "
            f"{_rate(_deferred(counters), counters['layout_boxes_seen'])}"
        )
    print(
        f"  {'ALL':<12} {sum(pages_by_stratum.values()):>5} "
        f"{totals['layout_boxes_seen']:>9,} {totals['layout_float_skipped']:>7,} "
        f"{totals['layout_boxes_deferred_subtree']:>12,} "
        f"{totals['layout_absolute_skipped']:>6,} "
        f"{_rate(_deferred(totals), totals['layout_boxes_seen'])}"
    )

    if failures:
        print()
        print(f"{len(failures)} FAILED")
        for line in failures:
            print(f"  {line}")

    if not args.dry_run:
        print(f"\n{rows} rows -> {args.out}")
    if not args.no_pngs:
        print(f"PNGs -> {args.pngs}")
    return 1 if failures else 0


def _deferred(counters: Counter[str]) -> int:
    return (
        counters["layout_float_skipped"]
        + counters["layout_absolute_skipped"]
        + counters["layout_boxes_deferred_subtree"]
    )


def _deferred_rate(counters: Counter[str]) -> float:
    seen = counters["layout_boxes_seen"]
    return 0.0 if not seen else _deferred(counters) / seen


def _miss_rate(counters: Counter[str]) -> float:
    total = counters["paint_glyph_total"]
    return 0.0 if not total else counters["paint_glyph_missing"] / total


if __name__ == "__main__":
    raise SystemExit(main())
